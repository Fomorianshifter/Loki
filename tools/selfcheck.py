#!/usr/bin/env python3
"""Read-only self-check for the Loki capture stack and A2C-brain reward.

Run it on the Pi (or anywhere the repo is checked out) before trusting the
reward the A2C brain shows on screen:

    python3 tools/selfcheck.py            # short tables on stdout
    python3 tools/selfcheck.py --json     # the same report as JSON on stdout
    python3 tools/selfcheck.py -q         # one summary line
    python3 tools/selfcheck.py --config /path/to/config.toml
    python3 tools/selfcheck.py --action idle   # action for the simulated tick

What it prints, without starting/stopping anything, writing inside the repo
or touching the network:

* every engine of plugins/capture_engines.py: is its binary on PATH, does a
  daemon appear in the process table, and is the Python stand-in what serves
  it (stand-in named by the supervisor, or a stand-in marker file on disk);
* the resolved handshakes/bettercap.pcap path (parsed back out of the
  bettercap command the supervisor builds) and whether its directory is
  writable — proven with a transient .selfcheck-* probe file in that
  directory, removed before the check returns;
* the UI knobs from config.toml: [plugins.display] scene, rotate_seconds,
  start_page and pages (scene -> brain -> tools -> krawl, with loki_ui's
  aliases stats/a2c -> brain, map/crawl -> krawl, game -> scene and the
  legacy three-page upgrade) and [plugins.a2c_brain] reward_clip / learning;
* a simulated reward tick through the real A2CBrainPlugin: the live stack
  (engines the supervisor's summary.running counts, cracks already in the
  potfiles) plus one engine coming up (when one is down) and one new crack,
  with _compute_reward broken into its terms, the no-change ("steady") floor
  and the value the real on_tick() would publish — so a 0 reward is
  immediately traceable to the input that was zero.  When the brain publishes
  its own term breakdown (state["reward_terms"] or a reward_terms() method)
  that is used instead; anything _compute_reward pays outside the known
  terms shows up as an "unattributed" residual instead of being hidden.  The
  Flipper terms ("flipper" per new event id / type, "curiosity" per new
  Flipper/AP event kind at its decaying level) and the idle-with-targets
  penalty are explained the same way, even when they are 0 this tick.

Exit code: 0 when no hard problem is found — engines without a native binary
are only warnings, they have Python stand-ins — and 1 on a hard problem:
config.toml missing/unparseable/missing a required key (broken config), a
non-zero rotate_seconds (the screen would auto-cycle), or a missing/unwritable
handshakes directory.  argparse usage errors exit 2.  No sudo needed; run it
as the same user as Loki so "writable" means what the service sees.
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "config.toml"
REPORT_VERSION = 1

# Mirrors loki_ui.SCENES / PAGE_NAMES / DEFAULT_PAGES / PAGE_ALIASES (asserted
# by the tests, and _normalize_pages is compared with loki_ui's own function).
VALID_SCENES = ("theme", "dragon", "both", "rotate")
PAGE_NAMES = ("scene", "brain", "tools", "krawl")
DEFAULT_PAGES = ("scene", "brain", "tools", "krawl")
PAGE_ALIASES = {
    "stats": "brain",
    "a2c": "brain",
    "game": "scene",
    "map": "krawl",
    "crawl": "krawl",
}

# Weights of plugins/a2c_brain.py::_compute_reward, used for the per-term
# breakdown when the plugin does not publish its own terms.  The reward block
# always carries a residual so a formula change in a2c_brain.py shows up as an
# "unattributed" term instead of silently mis-attributing the tick.
W_AP_GAIN = 0.3
W_CLIENT_GAIN = 0.15
W_ERROR_PENALTY = 0.25
W_ERROR_RECOVERY = 0.15
W_NEW_CRACK = 3.0
W_ENGINE_UP = 0.5
W_RUNNING_DRIP = 0.05
W_PASSIVE = 0.15
W_PASSIVE_STREAK = 0.15
W_HTTP_ERROR = 0.08
W_FOCUS_AP = 0.15
W_HOP_AP = 0.06
W_HOP_EMPTY = 0.06
W_REPEAT = 0.15

SIM_SSID = "loki-selfcheck-sim"
SIM_PASSWD = "simulated-handshake"

_TERM_STATE_KEYS = (
    "reward_terms",
    "last_reward_terms",
    "reward_breakdown",
    "last_reward_breakdown",
    "reward_components",
    "terms",
    "breakdown",
)
_TERM_ATTR_NAMES = (
    "reward_terms",
    "_reward_terms",
    "compute_reward_terms",
    "_compute_reward_terms",
    "explain_reward",
    "_explain_reward",
)


# ----------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------

def _problem(code: str, severity: str, detail: str) -> dict:
    return {"code": code, "severity": severity, "detail": detail}


def _table(data, *keys):
    node = data
    for key in keys:
        if not isinstance(node, dict):
            return {}
        node = node.get(key)
    return node if isinstance(node, dict) else {}


def _as_number(value):
    """Return int/float for a finite number (bool excluded), else None."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return int(number) if isinstance(value, int) else number


def _as_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _fmt_num(value):
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _fmt_tri(value):
    if value is None:
        return "-"
    return "yes" if value else "no"


# ----------------------------------------------------------------------
# Config: load and validate the UI / reward knobs
# ----------------------------------------------------------------------

def load_config(path=None) -> dict:
    """Read config.toml; never raises.  Missing file / bad TOML -> "error"."""
    if path:
        cfg_path = Path(path).expanduser()
    else:
        cfg_path = Path(os.environ.get("LOKI_CONFIG_PATH") or DEFAULT_CONFIG).expanduser()
    info = {"path": str(cfg_path), "exists": cfg_path.is_file(), "error": "", "data": {}}
    if not info["exists"]:
        info["error"] = f"config.toml not found: {cfg_path}"
        return info
    try:
        import tomllib

        with open(cfg_path, "rb") as handle:
            data = tomllib.load(handle)
    except Exception as exc:  # corrupt TOML must be reported, not raised
        info["error"] = f"{type(exc).__name__}: {exc}"
        return info
    if not isinstance(data, dict):
        info["error"] = "config.toml did not parse to a table"
        return info
    info["data"] = data
    return info


def _canonical_page(value):
    """Resolve a page name (or legacy alias such as "stats") to PAGE_NAMES."""
    name = str(value or "").strip().lower()
    name = PAGE_ALIASES.get(name, name)
    return name if name in PAGE_NAMES else None


def _normalize_pages(value) -> list[str]:
    """Same normalisation as loki_ui._normalize_pages (aliases + legacy upgrade)."""
    raw: list[str] = []
    if isinstance(value, str):
        raw = [part.strip().lower() for part in value.replace(",", " ").split()]
    elif isinstance(value, (list, tuple)):
        raw = [str(item).strip().lower() for item in value if str(item).strip()]
    pages: list[str] = []
    for item in raw:
        name = _canonical_page(item)
        if name is not None and name not in pages:
            pages.append(name)
    if not pages:
        return list(DEFAULT_PAGES)
    # Ship the krawl page to configs still carrying the old three-page default.
    if "stats" in raw and pages == ["scene", "brain", "tools"]:
        pages.append("krawl")
    return pages


def _parse_start_page(value, pages: list[str]):
    """Index of the configured start page, or None when it names no page."""
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not pages:
        return None
    if isinstance(value, int):
        return value % len(pages)
    name = _canonical_page(value)
    if name in pages:
        return pages.index(name)
    if value.strip().isdigit():
        return int(value.strip()) % len(pages)
    return None


def check_config(config_info: dict):
    """Validate [plugins.display] / [plugins.a2c_brain]; return (ui, problems)."""
    problems: list[dict] = []
    ui = {
        "scene": None,
        "rotate_seconds": None,
        "rotate_seconds_zero": None,
        "start_page": None,
        "start_page_index": None,
        "pages": list(DEFAULT_PAGES),
        "reward_clip": None,
        "learning": None,
        "decision_interval": None,
        "ai_enabled": None,
    }
    if not config_info["exists"]:
        problems.append(_problem("config_broken", "hard", config_info["error"]))
        return ui, problems
    if config_info["error"]:
        problems.append(_problem("config_broken", "hard", f"config.toml cannot be parsed: {config_info['error']}"))
        return ui, problems

    data = config_info["data"]
    display = _table(data, "plugins", "display")
    brain = _table(data, "plugins", "a2c_brain")
    capture = _table(data, "plugins", "capture_engines")
    if not display:
        problems.append(_problem(
            "config_broken", "hard",
            "missing [plugins.display] table (scene, rotate_seconds, start_page and pages are read from it)",
        ))
    if not brain:
        problems.append(_problem(
            "config_broken", "hard",
            "missing [plugins.a2c_brain] table (reward_clip and learning are read from it)",
        ))
    if not capture:
        problems.append(_problem(
            "config_engines_missing", "warn",
            "no [plugins.capture_engines] table - supervisor defaults apply (iface wlan1, run_dir ~/.local/share/loki/captures)",
        ))

    if display:
        pages = _normalize_pages(display.get("pages"))
        ui["pages"] = pages

        scene_raw = display.get("scene")
        if not isinstance(scene_raw, str) or not scene_raw.strip():
            problems.append(_problem("config_broken", "hard", "[plugins.display] scene is missing or not a string"))
        else:
            scene = scene_raw.strip().lower()
            ui["scene"] = scene
            if scene not in VALID_SCENES:
                problems.append(_problem(
                    "config_broken", "hard",
                    f"[plugins.display] scene = {scene_raw!r} is not one of {', '.join(VALID_SCENES)}"
                    " (loki_ui would silently fall back to 'theme')",
                ))
            elif scene == "theme":
                problems.append(_problem(
                    "scene_no_dragon", "warn",
                    "scene = 'theme' - the dragon is not drawn on the scene page (use 'both' or 'dragon')",
                ))
            elif scene == "rotate":
                problems.append(_problem(
                    "scene_rotate", "warn",
                    "scene = 'rotate' cycles the backdrop every rotate_seconds; it stays on the theme backdrop while rotate_seconds is 0",
                ))

        if "rotate_seconds" in display:
            rotate = _as_number(display.get("rotate_seconds"))
            if rotate is None:
                problems.append(_problem(
                    "config_broken", "hard",
                    f"[plugins.display] rotate_seconds = {display.get('rotate_seconds')!r} is not a number",
                ))
            else:
                ui["rotate_seconds"] = rotate
                ui["rotate_seconds_zero"] = rotate == 0
                if rotate != 0:
                    problems.append(_problem(
                        "rotate_seconds_nonzero", "hard",
                        f"[plugins.display] rotate_seconds = {rotate} - the screen auto-cycles pages/scenes; set rotate_seconds = 0",
                    ))
        else:
            problems.append(_problem(
                "config_broken", "hard",
                "[plugins.display] rotate_seconds is missing (set rotate_seconds = 0 so the screen never ticks)",
            ))

        if "start_page" in display:
            raw = display.get("start_page")
            if isinstance(raw, (str, int)) and not isinstance(raw, bool):
                ui["start_page"] = raw.strip() if isinstance(raw, str) else raw
            index = _parse_start_page(raw, pages)
            if index is None:
                problems.append(_problem(
                    "config_broken", "hard",
                    f"[plugins.display] start_page = {raw!r} does not name a page in {pages}",
                ))
            else:
                ui["start_page_index"] = index
                if pages[index] != "scene":
                    problems.append(_problem(
                        "start_page_not_scene", "warn",
                        f"start_page resolves to '{pages[index]}' - boot lands there instead of the dragon page 'scene'",
                    ))
        else:
            problems.append(_problem(
                "config_broken", "hard",
                "[plugins.display] start_page is missing (set start_page = \"scene\")",
            ))

    if brain:
        if "reward_clip" not in brain:
            problems.append(_problem(
                "config_broken", "hard",
                "[plugins.a2c_brain] reward_clip is missing (set reward_clip = 10.0)",
            ))
        else:
            clip = _as_number(brain.get("reward_clip"))
            if clip is None or clip <= 0:
                problems.append(_problem(
                    "config_broken", "hard",
                    f"[plugins.a2c_brain] reward_clip = {brain.get('reward_clip')!r} must be a positive number",
                ))
            else:
                ui["reward_clip"] = clip
        ui["ai_enabled"] = _as_bool(brain.get("enabled", True), True)
        if ui["ai_enabled"] is False:
            problems.append(_problem("ai_disabled", "warn", "[plugins.a2c_brain] enabled = false - the brain is not running"))
        ui["learning"] = _as_bool(brain.get("learning", False), False)
        if ui["learning"] is False and ui["ai_enabled"]:
            problems.append(_problem(
                "learning_disabled", "warn",
                "[plugins.a2c_brain] learning = false - the brain picks actions but never updates its weights",
            ))
        ui["decision_interval"] = _as_number(brain.get("decision_interval"))

    return ui, problems


# ----------------------------------------------------------------------
# Handshakes path + writability
# ----------------------------------------------------------------------

def probe_writable(path) -> bool:
    """True when a file can really be created in *path* (probe removed at once)."""
    try:
        directory = Path(path)
        if not directory.is_dir():
            return False
        if not os.access(directory, os.W_OK | os.X_OK):
            return False
        fd, probe = tempfile.mkstemp(prefix=".selfcheck-", dir=str(directory))
        try:
            os.close(fd)
        finally:
            try:
                os.unlink(probe)
            except OSError:
                pass
        return True
    except OSError:
        return False


def bettercap_pcap_path(capture_engines, paths: dict, ce_cfg: dict, which=shutil.which) -> Path:
    """The pcap file the supervisor's bettercap command tells bettercap to write."""
    default = Path(paths["handshakes"]) / "bettercap.pcap"
    try:
        spec = next(
            (s for s in getattr(capture_engines, "ENGINES", ()) if getattr(s, "name", "") == "bettercap"),
            None,
        )
        if spec is None or getattr(spec, "build", None) is None:
            return default
        eng_cfg = _table(ce_cfg, "engines", "bettercap")
        env = {
            "binary": which("bettercap") or "bettercap",
            "iface": str(ce_cfg.get("iface") or getattr(capture_engines, "DEFAULT_IFACE", "wlan1")),
            "wordlist": str(ce_cfg.get("wordlist") or ""),
            "paths": paths,
            "run_dir": str(paths["run_dir"]),
            "config": eng_cfg,
            "uploaded": set(),
            "store": {},
            "name": "bettercap",
        }
        cmd = spec.build(eng_cfg, env) or []
        text = " ".join(str(part) for part in cmd)
        match = re.search(r"wifi\.handshakes\.file\s+([^;\s]+)", text)
        if not match:
            return default
        pcap = Path(match.group(1).strip().strip('"')).expanduser()
        if not pcap.is_absolute():
            pcap = Path(paths["run_dir"]) / pcap
        return pcap
    except Exception:
        return default


def check_handshakes(capture_engines, ce_cfg: dict, which=shutil.which, writable=probe_writable) -> dict:
    """Resolve the bettercap pcap path and check its directory is writable."""
    paths = capture_engines.resolve_paths(ce_cfg)
    pcap = bettercap_pcap_path(capture_engines, paths, ce_cfg, which=which)
    directory = Path(pcap).parent
    exists = directory.is_dir()
    ok = bool(writable(directory)) if exists else False
    status = "ok" if ok else ("missing" if not exists else "unwritable")
    return {
        "dir": str(directory),
        "pcap": str(pcap),
        "exists": exists,
        "writable": ok,
        "status": status,
        "handshakes_dir": str(paths["handshakes"]),
        "run_dir": str(paths["run_dir"]),
    }


def handshake_problems(handshakes: dict | None) -> list[dict]:
    if not handshakes:
        return []
    if handshakes["status"] == "missing":
        return [_problem(
            "handshakes_missing", "hard",
            f"handshakes directory {handshakes['dir']} does not exist - bettercap would write "
            f"{handshakes['pcap']} there and fail; create it: mkdir -p \"{handshakes['dir']}\"",
        )]
    if handshakes["status"] == "unwritable":
        return [_problem(
            "handshakes_unwritable", "hard",
            f"handshakes directory {handshakes['dir']} exists but no file can be created in it - "
            "fix its owner/mode for the user Loki runs as (chown -R loki:loki or chmod u+rwx)",
        )]
    return []


# ----------------------------------------------------------------------
# Process table and engine probe
# ----------------------------------------------------------------------

def scan_processes(proc_root=None):
    """Best-effort process list: ([(pid, argv), ...], method).

    method is "proc" on Linux (/proc/<pid>/cmdline, full argv), "tasklist" on
    Windows (image name only) or "none" when neither is readable.  *proc_root*
    overrides /proc so the Linux parser can be exercised on any OS (it never
    falls back to tasklist when given).
    """
    injected = proc_root is not None
    root = Path(proc_root) if injected else Path("/proc")
    procs: list[tuple[int, list[str]]] = []
    if root.is_dir():
        try:
            entries = list(root.iterdir())
        except OSError:
            entries = []
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                raw = (entry / "cmdline").read_bytes()
            except OSError:
                continue
            if not raw:
                continue
            argv = [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]
            if argv:
                procs.append((int(entry.name), argv))
    procs.sort(key=lambda item: item[0])
    if injected:
        return procs, ("proc" if procs else "none")
    if procs:
        return procs, "proc"
    if os.name == "nt":
        try:
            no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            proc = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, timeout=5, check=False,
                creationflags=no_window,
            )
        except Exception:
            return [], "none"
        for line in (proc.stdout or "").splitlines():
            parts = [part.strip().strip('"') for part in line.split('","')]
            if len(parts) >= 2 and parts[1].isdigit():
                procs.append((int(parts[1]), [parts[0].strip('"')]))
        return procs, ("tasklist" if procs else "none")
    return [], "none"


def _norm_name(token) -> str:
    text = str(token or "").strip().strip('"')
    name = text.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if name.endswith(".exe"):
        name = name[:-4]
    return name


def match_processes(procs, names) -> list[int]:
    """PIDs whose argv has a token named like any of *names* (basename)."""
    wanted = {_norm_name(name) for name in names or () if str(name or "").strip()}
    wanted.discard("")
    hits: list[int] = []
    if not wanted:
        return hits
    for pid, argv in procs or ():
        for token in argv or ():
            if _norm_name(token) in wanted:
                hits.append(int(pid))
                break
    return hits


def default_iface_available(iface, sysfs_root=None):
    """True/False from /sys/class/net on Linux; None (= unknown) elsewhere.

    *sysfs_root* overrides /sys/class/net so tests can exercise the Linux
    decision on another OS.
    """
    sysfs = Path(sysfs_root) if sysfs_root is not None else Path("/sys/class/net")
    if sysfs_root is None and os.name != "posix":
        return None
    if not sysfs.is_dir():
        return None
    return bool(iface) and (sysfs / str(iface)).exists()


def default_hardware_present(port) -> bool:
    """Mirror CaptureEngineSupervisor._hardware_present for hardware-only engines."""
    if port and os.path.exists(port):
        return True
    if os.name == "posix":
        return bool(glob.glob("/dev/ttyUSB*") or glob.glob("/dev/ttyACM*"))
    try:
        from serial.tools import list_ports  # type: ignore

        return bool(list(list_ports.comports()))
    except Exception:
        return bool(glob.glob("COM*"))


def _engine_section(engines_cfg, name: str) -> dict:
    section = engines_cfg.get(name) if isinstance(engines_cfg, dict) else None
    return section if isinstance(section, dict) else {}


def _standin_markers(name: str, paths: dict) -> list[Path]:
    """Files the Python stand-ins leave behind (read-only evidence)."""
    markers: list[Path] = []
    if name == "bettercap":
        markers.append(Path(paths["handshakes"]) / "bettercap-standin.pcap")
    elif name == "mimikatz":
        markers.append(Path(paths["run_dir"]) / "mimikatz-standin.json")
    elif name == "h4x_tools":
        markers.append(Path(paths["run_dir"]) / "h4x-standin.json")
    markers.append(Path(paths["run_dir"]) / f"scan-{name}.json")
    return markers


def probe_engines(
    capture_engines,
    data: dict,
    procs=None,
    which=shutil.which,
    iface_available=None,
    hardware_present=None,
    paths=None,
) -> list[dict]:
    """Classify every engine of plugins/capture_engines.py without running it."""
    ce_cfg = _table(data, "plugins", "capture_engines")
    engines_cfg = ce_cfg.get("engines") if isinstance(ce_cfg.get("engines"), dict) else {}
    globally_enabled = ce_cfg.get("enabled", True) is not False
    if paths is None:
        paths = capture_engines.resolve_paths(ce_cfg)
    iface_available = iface_available or default_iface_available
    hardware_present = hardware_present or default_hardware_present
    default_iface = str(getattr(capture_engines, "DEFAULT_IFACE", "wlan1"))

    rows: list[dict] = []
    for spec in getattr(capture_engines, "ENGINES", ()) or ():
        name = str(getattr(spec, "name", ""))
        ecfg = _engine_section(engines_cfg, name)
        enabled = bool(globally_enabled and ecfg.get("enabled", True) is not False)
        mode = str(getattr(spec, "mode", "daemon") or "daemon")
        kind = str(getattr(spec, "kind", "native") or "native")
        binaries = tuple(str(b) for b in (getattr(spec, "binaries", ()) or ()))
        has_standin = getattr(spec, "standin", None) is not None
        needs_iface = bool(getattr(spec, "needs_iface", False))
        hardware_only = bool(getattr(spec, "hardware_only", False))

        explicit = ecfg.get("bin")
        binary = ""
        discovered = False
        if explicit:
            binary = str(explicit)
            on_path = Path(binary).is_file() or bool(which(binary)) if which else Path(binary).is_file()
        elif binaries:
            for candidate in binaries:
                found = which(candidate) if which else None
                if found:
                    binary = str(found)
                    break
            if not binary:
                discover = getattr(spec, "discover", None)
                if callable(discover):
                    try:
                        binary = str(discover(ecfg) or "")
                    except Exception:
                        binary = ""
                    if binary:
                        discovered = True
            on_path = bool(binary)
        else:
            on_path = None  # built-in helper: no external binary

        names = list(binaries) + ([binary] if binary else [])
        pids = match_processes(procs, names) if names else []
        daemon_up = bool(pids) if names else None

        iface = str(ecfg.get("iface") or ce_cfg.get("iface") or default_iface)
        iface_ok = iface_available(iface) if needs_iface else None
        port = str(ecfg.get("port") or "/dev/ttyUSB0")
        hw_ok = bool(hardware_present(port)) if hardware_only else True

        markers: list[str] = []
        if has_standin:
            markers = [str(m) for m in _standin_markers(name, paths) if Path(m).exists()]

        standin = False
        if not enabled:
            status, detail = "disabled", "disabled in config.toml"
        elif mode == "helper":
            status, detail = "helper", "built-in helper (runs inside Loki; no external binary)"
        elif hardware_only and not hw_ok:
            status, detail = "hardware", f"hardware not attached (expected at {port})"
        elif iface_ok is False:
            if has_standin:
                status, standin = "standin", True
                detail = f"iface {iface} not present - Python stand-in"
            else:
                status, detail = "degraded", f"iface {iface} not present and no stand-in"
        elif daemon_up:
            status = "up"
            detail = f"pid {pids[0]} ({_norm_name(binary or binaries[0])})"
        elif not on_path:
            if has_standin:
                status, standin = "standin", True
                detail = "binary not on PATH - supervisor runs the Python stand-in"
                if markers:
                    detail += f" (marker: {Path(markers[0]).name})"
            else:
                status, detail = "missing", "binary not on PATH and no stand-in"
        elif markers:
            status, standin = "standin", True
            detail = f"binary on PATH but no process found; stand-in marker present ({Path(markers[0]).name})"
        else:
            status = "on-path"
            detail = (
                "clone binary, no process found" if discovered
                else "binary on PATH, no process found"
            )
            detail += " (periodic job)" if mode == "periodic" else " - is Loki running?"

        # Same rule as CaptureEngineSupervisor.state["summary"]["running"]:
        # running / ok / idle / waiting all count; degraded stand-ins do not.
        if not enabled:
            counted_running = False
        elif mode == "helper":
            counted_running = True
        elif hardware_only and not hw_ok:
            counted_running = False
        elif iface_ok is False:
            counted_running = False
        else:
            counted_running = bool(on_path)

        rows.append({
            "name": name,
            "mode": mode,
            "kind": kind,
            "enabled": enabled,
            "binary": binary,
            "binaries": list(binaries),
            "on_path": on_path,
            "daemon_up": daemon_up,
            "pids": pids,
            "standin": standin,
            "standin_available": has_standin,
            "standin_markers": [Path(m).name for m in markers],
            "iface": iface if needs_iface else "",
            "iface_present": iface_ok,
            "hardware_required": hardware_only,
            "hardware_present": hw_ok if hardware_only else None,
            "status": status,
            "counted_running": counted_running,
            "detail": detail,
            "fix_cmd": str(getattr(spec, "fix_cmd", "") or ""),
        })
    return rows


def summarize_engines(rows: list[dict]) -> dict:
    statuses: dict[str, int] = {}
    for row in rows:
        statuses[row["status"]] = statuses.get(row["status"], 0) + 1
    return {
        "total": len(rows),
        "enabled": sum(1 for r in rows if r["enabled"]),
        "on_path": sum(1 for r in rows if r["on_path"]),
        "daemon_up": sum(1 for r in rows if r["daemon_up"]),
        "standin": sum(1 for r in rows if r["standin"]),
        "helpers": sum(1 for r in rows if r["mode"] == "helper"),
        "counted_running": sum(1 for r in rows if r["counted_running"]),
        "statuses": statuses,
    }


def engine_problems(rows: list[dict]) -> list[dict]:
    problems: list[dict] = []
    standins = [r["name"] for r in rows if r["standin"]]
    if standins:
        problems.append(_problem(
            "engines_standin", "warn",
            f"{len(standins)} engine(s) have no native binary on PATH and run as Python stand-ins: "
            f"{', '.join(standins)} (install: bash tools/install_capture_engines.sh)",
        ))
    missing = [r["name"] for r in rows if r["status"] == "missing"]
    if missing:
        problems.append(_problem(
            "engines_missing", "warn",
            f"{len(missing)} engine(s) have neither a binary nor a stand-in: {', '.join(missing)}",
        ))
    hw_absent = [r["name"] for r in rows if r["status"] == "hardware"]
    if hw_absent:
        problems.append(_problem(
            "hardware_absent", "warn",
            f"hardware-only engine(s) with no device attached: {', '.join(hw_absent)}",
        ))
    ifaces = sorted({r["iface"] for r in rows if r["iface"] and r["iface_present"] is False})
    if ifaces:
        problems.append(_problem(
            "iface_missing", "warn",
            f"interface(s) not present: {', '.join(ifaces)} - engines that need them fall back to stand-ins",
        ))
    return problems


# ----------------------------------------------------------------------
# Reward tick simulation
# ----------------------------------------------------------------------

def _sim_snapshot(running: int, cracks: list[dict]) -> dict:
    """A shared_state shaped exactly like what the capture plugin publishes."""
    return {
        "capture_engines": {
            "summary": {
                "running": max(0, int(running)),
                "error": 0,
                "failed": 0,
            },
            "cracks": [dict(c) for c in cracks],
        }
    }


def _unique_sim_crack(cracks: list[dict]) -> dict:
    existing = {
        (str(c.get("ssid", "")), str(c.get("passwd", "")))
        for c in cracks
        if isinstance(c, dict)
    }
    ssid = SIM_SSID
    suffix = 2
    while (ssid, SIM_PASSWD) in existing:
        ssid = f"{SIM_SSID}-{suffix}"
        suffix += 1
    return {"ssid": ssid, "passwd": SIM_PASSWD, "source": "selfcheck"}


def _sim_plugin_config(ai_cfg: dict | None, state_path: Path) -> dict:
    cfg = dict(ai_cfg or {})
    cfg.update({
        "enabled": True,
        "learning": False,          # never train, never save
        "decision_interval": 0,
        "deterministic": True,      # fresh weights -> argmax -> first active action
        "seed": 0,
        "state_path": str(state_path),  # nonexistent: never reads the real weights
    })
    return cfg


def builtin_reward_terms(prev: dict, cur: dict, action: str, passive_actions) -> list[dict]:
    """The terms of plugins/a2c_brain.py::_compute_reward, one row each."""
    terms: list[dict] = []

    def add(name: str, value: float, detail: str) -> None:
        value = float(value)
        terms.append({"name": name, "value": round(0.0 if value == 0 else value, 6), "detail": detail})

    d_ap = max(0, int(cur.get("ap_count", 0)) - int(prev.get("ap_count", 0)))
    add("ap_gain", W_AP_GAIN * d_ap, f"+{W_AP_GAIN:g} x {d_ap} new AP(s)")
    d_clients = max(0, int(cur.get("client_count", 0)) - int(prev.get("client_count", 0)))
    add("client_gain", W_CLIENT_GAIN * d_clients, f"+{W_CLIENT_GAIN:g} x {d_clients} new client(s)")
    d_errors = max(0, int(cur.get("error_count", 0)) - int(prev.get("error_count", 0)))
    add("error_penalty", -W_ERROR_PENALTY * d_errors, f"-{W_ERROR_PENALTY:g} x {d_errors} new engine error(s)")
    d_fixed = max(0, int(prev.get("error_count", 0)) - int(cur.get("error_count", 0)))
    add("error_recovery", W_ERROR_RECOVERY * d_fixed, f"+{W_ERROR_RECOVERY:g} x {d_fixed} cleared error(s)")
    d_cracks = max(0, int(cur.get("delta_cracks", 0) or 0))
    add("new_crack", W_NEW_CRACK * d_cracks, f"+{W_NEW_CRACK:g} x {d_cracks} new crack(s)")
    r_prev = int(prev.get("running_count", 0) or 0)
    r_cur = int(cur.get("running_count", 0) or 0)
    up = max(0, r_cur - r_prev)
    add("engine_up", W_ENGINE_UP * up, f"+{W_ENGINE_UP:g} x {up} engine(s) coming up")
    add("running_drip", W_RUNNING_DRIP * max(0, r_cur), f"+{W_RUNNING_DRIP:g} x {max(0, r_cur)} running engine(s)")
    if action == "idle":
        add("passive_penalty", -W_PASSIVE, f"-{W_PASSIVE:g} for passive action 'idle'")
    elif action == "cooldown":
        add("passive_penalty", 0.0, "cooldown backoff is free (0.00)")
    else:
        add("passive_penalty", 0.0, f"action '{action}' is active (no penalty)")
    http_status = int(cur.get("http_status", 0) or 0)
    http_penalty = -W_HTTP_ERROR if http_status >= 400 else 0.0
    add("http_error", http_penalty, f"HTTP {http_status}" if http_status else "no HTTP error")
    return terms


def _coerce_terms(value):
    """Normalise {name: number}, {name: {"value": n}}, [{name, value}] or {terms: ...}."""
    if isinstance(value, dict) and isinstance(value.get("terms"), (dict, list)):
        inner = _coerce_terms(value["terms"])
        if inner:
            return inner
    if isinstance(value, dict):
        terms: dict[str, float] = {}
        for key, item in value.items():
            if isinstance(item, dict):
                item = item.get("value", item.get("amount", item.get("reward")))
            number = _as_number(item)
            if number is None:
                return None
            terms[str(key)] = float(number)
        return terms or None
    if isinstance(value, (list, tuple)):
        terms = {}
        for item in value:
            if not isinstance(item, dict):
                return None
            name = item.get("name") or item.get("term") or item.get("key")
            number = _as_number(item.get("value", item.get("amount", item.get("reward"))))
            if not name or number is None:
                return None
            terms[str(name)] = float(number)
        return terms or None
    return None


def plugin_reward_terms(plugin, state, prev_metrics, cur_metrics, action):
    """A per-term breakdown published by the brain itself: (terms, source).

    source is "method" when a reward_terms()/_reward_terms() method returned
    the terms for *action* (so they are valid even when on_tick chose another
    action), "state" when they came from the state published by on_tick (only
    valid for the action the tick actually took), or "" when there is none.
    """
    for attr in _TERM_ATTR_NAMES:
        try:
            value = getattr(plugin, attr, None)
        except Exception:
            continue
        if value is None:
            continue
        if callable(value):
            try:
                value = value(prev_metrics, cur_metrics, action)
            except Exception:
                continue
        terms = _coerce_terms(value)
        if terms:
            return terms, "method"
    if isinstance(state, dict):
        for key in _TERM_STATE_KEYS:
            terms = _coerce_terms(state.get(key))
            if terms:
                return terms, "state"
        nested = state.get("reward")
        if isinstance(nested, dict):
            for key in _TERM_STATE_KEYS:
                terms = _coerce_terms(nested.get(key))
                if terms:
                    return terms, "state"
    return None, ""


def plugin_breakdown_meta(state) -> dict:
    """pre_clamp / capped / total from a brain-published breakdown, if any.

    A brain that clamps the tick (reward_clip) publishes the sum of its terms
    as pre_clamp while last_reward is the clamped value; the terms must be
    compared with pre_clamp so clamping is not mistaken for a residual.
    """
    meta = {"pre_clamp": None, "capped": None, "total": None}
    if not isinstance(state, dict):
        return meta
    candidates = []
    for key in ("reward_breakdown", "last_reward_breakdown", "breakdown"):
        value = state.get(key)
        if isinstance(value, dict):
            candidates.append(value)
    nested = state.get("reward")
    if isinstance(nested, dict) and isinstance(nested.get("breakdown"), dict):
        candidates.append(nested["breakdown"])
    for breakdown in candidates:
        pre = _as_number(breakdown.get("pre_clamp"))
        if pre is None:
            pre = _as_number(breakdown.get("raw_total"))
        if pre is not None:
            meta["pre_clamp"] = float(pre)
        capped = breakdown.get("capped")
        if isinstance(capped, bool):
            meta["capped"] = capped
        total = _as_number(breakdown.get("total"))
        if total is not None:
            meta["total"] = float(total)
        if meta["pre_clamp"] is not None or meta["capped"] is not None:
            break
    return meta


_PLUGIN_WEIGHT_DEFAULTS = {
    "reward_crack": W_NEW_CRACK,
    "reward_engine_up": W_ENGINE_UP,
    "reward_engine_running": W_RUNNING_DRIP,
    "reward_new_ap": W_AP_GAIN,
    "reward_new_client": W_CLIENT_GAIN,
    "penalty_new_error": W_ERROR_PENALTY,
    "reward_error_recovery": W_ERROR_RECOVERY,
    "penalty_passive": W_PASSIVE,
    "penalty_passive_streak": W_PASSIVE_STREAK,
    "penalty_http_error": W_HTTP_ERROR,
    "reward_focus_ap": W_FOCUS_AP,
    "reward_hop_ap": W_HOP_AP,
    "penalty_hop_empty": W_HOP_EMPTY,
    "penalty_repeat": W_REPEAT,
    "reward_pet_fed": 0.5,
    "reward_pet_plays": 0.1,
    "reward_companion": 0.3,
    "reward_flipper_event": 2.0,
    "reward_flipper_new_type": 0.5,
    "reward_curiosity": 0.02,
    "penalty_idle_with_targets": 0.05,
    "reward_mimikatz_cred": 1.5,
    "reward_krawl_hit": 0.2,
    "reward_krawl_cred": 0.5,
    "reward_tools_ready": 0.75,
    "tools_ready_threshold": 3,
}


def _brain_weights(plugin) -> dict:
    """Reward weights the brain actually uses (falls back to a2c_brain.py defaults)."""
    weights = dict(_PLUGIN_WEIGHT_DEFAULTS)
    if plugin is not None:
        for key in weights:
            value = _as_number(getattr(plugin, key, None))
            if value is not None:
                weights[key] = float(value)
    return weights


def _metric_int(metrics, key: str) -> int:
    value = _as_number((metrics or {}).get(key)) if isinstance(metrics, dict) else None
    return 0 if value is None else int(value)


def plugin_term_details(prev: dict, cur: dict, action: str, passive_actions, weights: dict | None = None) -> dict:
    """One-line "why" per term name, so a 0 in the brain's own terms is traceable."""
    w = dict(_PLUGIN_WEIGHT_DEFAULTS)
    for key, value in (weights or {}).items():
        number = _as_number(value)
        if number is not None and key in w:
            w[key] = float(number)
    prev = prev if isinstance(prev, dict) else {}
    cur = cur if isinstance(cur, dict) else {}

    d_ap = max(0, _metric_int(cur, "ap_count") - _metric_int(prev, "ap_count"))
    d_clients = max(0, _metric_int(cur, "client_count") - _metric_int(prev, "client_count"))
    d_errors = _metric_int(cur, "error_count") - _metric_int(prev, "error_count")
    new_errors, cleared = max(0, d_errors), max(0, -d_errors)
    d_cracks = max(0, _metric_int(cur, "delta_cracks"))
    running_prev = max(0, _metric_int(prev, "running_count"))
    running_cur = max(0, _metric_int(cur, "running_count"))
    up = max(0, running_cur - running_prev)
    d_pet_fed = max(0, _metric_int(cur, "delta_pet_fed"))
    d_pet_plays = max(0, _metric_int(cur, "delta_pet_plays"))
    http_status = _metric_int(cur, "http_status")
    ap_count = _metric_int(cur, "ap_count")
    client_count = _metric_int(cur, "client_count")
    new_flipper_ids = cur.get("new_flipper_ids")
    d_flipper_ids = (
        len(new_flipper_ids) if isinstance(new_flipper_ids, (list, tuple))
        else max(0, _metric_int(cur, "delta_flipper_events"))
    )
    new_flipper_types = cur.get("new_flipper_types")
    d_flipper_types = (
        len(new_flipper_types) if isinstance(new_flipper_types, (list, tuple))
        else max(0, _metric_int(cur, "flipper_new_types"))
    )
    new_event_kinds = cur.get("new_event_kinds")
    d_new_kinds = (
        len(new_event_kinds) if isinstance(new_event_kinds, (list, tuple))
        else max(0, _metric_int(cur, "new_event_kinds"))
    )
    curiosity_level = _as_number(cur.get("curiosity_level"))
    if curiosity_level is None:
        curiosity_level = _as_number(cur.get("curiosity"))
    if curiosity_level is None:
        curiosity_level = 1.0
    curiosity_level = max(0.0, min(1.0, float(curiosity_level)))
    targets_present = bool(cur.get("targets_present"))
    new_mimikatz_ids = cur.get("new_mimikatz_ids")
    d_mimikatz = (
        len(new_mimikatz_ids) if isinstance(new_mimikatz_ids, (list, tuple))
        else max(0, _metric_int(cur, "delta_mimikatz_creds"))
    )
    d_krawl_hits = max(0, _metric_int(cur, "delta_krawl_hits"))
    d_krawl_creds = max(0, _metric_int(cur, "delta_krawl_creds"))
    ready_now = bool(cur.get("tools_ready"))
    was_ready = bool(prev.get("tools_ready"))
    ready_threshold = w.get("tools_ready_threshold", 3)
    source = str(cur.get("source") or prev.get("source") or "")
    if source != "bettercap":
        targeting_why = "no bettercap AP/client feed this tick (capture_engines source)"
    elif action == "focus_ap":
        targeting_why = (
            f"+{w['reward_focus_ap']:g} focus_ap on AP with {client_count} client(s)"
            if client_count > 0
            else "focus_ap with no clients seen (0)"
        )
    elif action == "channel_hop":
        targeting_why = (
            f"+{w['reward_hop_ap']:g} channel_hop with {ap_count} AP(s)"
            if ap_count > 0
            else f"-{w['penalty_hop_empty']:g} channel_hop with no APs seen"
        )
    else:
        targeting_why = f"action '{action}' has no AP targeting reward"

    return {
        "cracks": (
            f"+{w['reward_crack']:g} x {d_cracks} new crack(s)" if d_cracks
            else f"no new crack this tick (+{w['reward_crack']:g} each)"
        ),
        "engines_up": (
            f"+{w['reward_engine_up']:g} x {up} engine(s) coming up ({running_prev} -> {running_cur})"
            if up else f"no engine came up ({running_prev} -> {running_cur})"
        ),
        "engines_running": f"+{w['reward_engine_running']:g} x {running_cur} running engine(s)",
        "discovery": (
            f"+{w['reward_new_ap']:g} x {d_ap} new AP(s), "
            f"+{w['reward_new_client']:g} x {d_clients} new client(s)"
        ),
        "errors": (
            f"-{w['penalty_new_error']:g} x {new_errors} new error(s), "
            f"+{w['reward_error_recovery']:g} x {cleared} cleared, HTTP {http_status}"
        ),
        "passive": (
            (
                f"-{w['penalty_passive']:g} for passive action 'idle'"
                + (
                    f", -{w['penalty_idle_with_targets']:g} idle with targets present"
                    if targets_present else ""
                )
            )
            if action == "idle"
            else (
                "cooldown backoff is free (0.00)"
                if action == "cooldown"
                else f"action '{action}' is active (no penalty)"
            )
        ),
        "flipper": (
            f"+{w['reward_flipper_event']:g} x {d_flipper_ids} new Flipper event id(s), "
            f"+{w['reward_flipper_new_type']:g} x {d_flipper_types} new type(s)"
            if (d_flipper_ids or d_flipper_types)
            else (
                f"no new Flipper event this tick (+{w['reward_flipper_event']:g} each id, "
                f"+{w['reward_flipper_new_type']:g} each new type)"
            )
        ),
        "curiosity": (
            f"+{w['reward_curiosity']:g} x {d_new_kinds} new Flipper/AP event kind(s) "
            f"x {curiosity_level:.2f} decay level"
            if d_new_kinds
            else (
                f"no new Flipper/AP event kind this tick "
                f"(+{w['reward_curiosity']:g} x decay level {curiosity_level:.2f})"
            )
        ),
        "mimikatz": (
            f"+{w['reward_mimikatz_cred']:g} x {d_mimikatz} new mimikatz credential(s)"
            if d_mimikatz
            else f"no new mimikatz credential this tick (+{w['reward_mimikatz_cred']:g} each)"
        ),
        "krawl": (
            f"+{w['reward_krawl_hit']:g} x {d_krawl_hits} Krawl hit(s), "
            f"+{w['reward_krawl_cred']:g} x {d_krawl_creds} Krawl credential(s)"
        ),
        "tools_ready": (
            f"+{w['reward_tools_ready']:g} engines newly reached {ready_threshold:g}+ running"
            if (ready_now and not was_ready)
            else (
                f"engines already at/above {ready_threshold:g} running before this tick"
                if ready_now
                else f"engines below {ready_threshold:g} running ({running_cur})"
            )
        ),
        "repeat": (
            f"-{w['penalty_repeat']:g} every repeat_no_result same-action ticks with no result"
            " (0 this tick unless the streak landed)"
        ),
        "targeting": targeting_why,
        "pet": (
            f"+{w['reward_pet_fed']:g} x {d_pet_fed} feed(s), "
            f"+{w['reward_pet_plays']:g} x {d_pet_plays} play(s)"
        ),
    }


def simulate_reward_tick(
    a2c_brain,
    ai_cfg: dict | None,
    running: int,
    cracks: list[dict] | None,
    new_engines: int = 1,
    action: str | None = None,
    state_dir=None,
) -> dict:
    """Drive the real A2CBrainPlugin through two synthetic ticks; break the reward down.

    Scenario: the live stack (running engines, cracks already in the potfiles)
    plus *new_engines* engine(s) coming up and one new crack.  The steady
    total (no events at all) is reported next to it.

    The scratch plugin gets its own throw-away state file in a temporary
    directory (removed before returning) so it never reads the real weights
    or the real paid-crack memory, and never leaves a file behind.
    """
    if state_dir is None:
        with tempfile.TemporaryDirectory(prefix="loki-selfcheck-a2c-") as tmp:
            return _simulate_reward_tick(
                a2c_brain, ai_cfg, running, cracks, new_engines, action,
                Path(tmp) / "a2c_state.json",
            )
    return _simulate_reward_tick(
        a2c_brain, ai_cfg, running, cracks, new_engines, action,
        Path(state_dir) / f"loki-selfcheck-a2c-{os.getpid()}.json",
    )


def _simulate_reward_tick(a2c_brain, ai_cfg, running, cracks, new_engines, action, state_path) -> dict:
    plugin_cls = getattr(a2c_brain, "A2CBrainPlugin", None)
    if plugin_cls is None:
        return {"available": False, "error": "plugins.a2c_brain has no A2CBrainPlugin", "terms": []}

    actions = [str(a) for a in (getattr(plugin_cls, "ACTIONS", ()) or ())]
    passive = tuple(str(a) for a in (getattr(plugin_cls, "PASSIVE_ACTIONS", ()) or ()))
    if action is None:
        action = next((a for a in actions if a not in passive), actions[0] if actions else "scan")

    clip = _as_number((ai_cfg or {}).get("reward_clip"))
    if clip is None or clip <= 0:
        clip = 10.0

    cracks = [c for c in (cracks or []) if isinstance(c, dict)]
    running = max(0, int(running))
    new_engines = max(0, int(new_engines))
    prev_cracks = list(cracks)
    cur_cracks = prev_cracks + [_unique_sim_crack(prev_cracks)]
    prev_shared = _sim_snapshot(running, prev_cracks)
    cur_shared = _sim_snapshot(running + new_engines, cur_cracks)

    cfg = _sim_plugin_config(ai_cfg, state_path)

    # 1) metrics through the real observation builder (telemetry -> features)
    probe = plugin_cls(dict(cfg))
    probe.on_start(None)
    _, m_prev = probe._build_observation(prev_shared)
    m_prev["delta_cracks"] = 0  # a steady previous tick had no new crack either
    probe._last_metrics = m_prev
    _, m_cur = probe._build_observation(cur_shared)
    raw_total = _as_number(probe._compute_reward(m_prev, m_cur, action))
    if raw_total is None:
        raw_total = 0.0
    steady_total = _as_number(probe._compute_reward(m_prev, m_prev, action))
    if steady_total is None:
        steady_total = 0.0

    # 2) the real on_tick path: what the brain would publish in shared_state
    tick_total = None
    tick_action = None
    tick_error = ""
    plugin_terms = None
    terms_source = ""
    breakdown_meta = {"pre_clamp": None, "capped": None, "total": None}
    tick = None
    try:
        tick = plugin_cls(dict(cfg))
        tick.on_start(None)
        tick.on_tick(_sim_snapshot(running, prev_cracks))
        tick.on_tick(_sim_snapshot(running + new_engines, cur_cracks))
        state = tick.state if isinstance(getattr(tick, "state", None), dict) else {}
        tick_total = _as_number(state.get("last_reward"))
        tick_action = state.get("current_action")
        plugin_terms, terms_source = plugin_reward_terms(tick, state, m_prev, m_cur, action)
        breakdown_meta = plugin_breakdown_meta(state)
    except Exception as exc:
        tick_error = f"{type(exc).__name__}: {exc}"

    # 3) per-term breakdown that sums to the total the brain pays
    breakdown_source = "builtin"
    terms: list[dict] | None = None
    tick_matches = tick_action == action or tick_total is None
    if plugin_terms and (tick_matches or terms_source == "method"):
        why = plugin_term_details(
            m_prev, m_cur, action, passive, weights=_brain_weights(tick or probe)
        )
        running_after = max(0, _metric_int(m_cur, "running_count"))
        msf_value = float(plugin_terms.get("metasploit_actions", 0.0) or 0.0)
        for name, value in plugin_terms.items():
            if name == "floor":
                if float(value) > 0:
                    why["floor"] = "healthy-stack floor: lifted the sum to the running-engine drip"
                elif running_after == 0:
                    why["floor"] = "floor not applied: no engine running (stack unhealthy)"
                else:
                    why["floor"] = "floor not needed: sum already at/above the running-engine drip"
            elif name == "metasploit_actions":
                why["metasploit_actions"] = (
                    f"metasploit_auto.drain() paid {msf_value:+g}" if msf_value
                    else "metasploit_auto.drain() paid 0 (module absent, disabled or idle)"
                )
        terms = [
            {"name": name, "value": round(value, 6),
             "detail": why.get(name) or "from the brain's own breakdown"}
            for name, value in plugin_terms.items()
        ]
        breakdown_source = "plugin"
    if terms is None:
        terms = builtin_reward_terms(m_prev, m_cur, action, passive)
        terms_source = "builtin"
    if breakdown_source == "plugin" and tick_matches:
        # terms describe the same tick on_tick() ran: compare with its
        # pre-clamp total when the brain publishes one (clamping is not drift)
        if breakdown_meta["pre_clamp"] is not None:
            reference_total = breakdown_meta["pre_clamp"]
        elif tick_total is not None:
            reference_total = tick_total
        else:
            reference_total = raw_total
    else:
        reference_total = raw_total
    residual = round(reference_total - sum(t["value"] for t in terms), 6)
    breakdown_matches = abs(residual) < 0.005
    if not breakdown_matches:
        terms.append({
            "name": "unattributed",
            "value": residual,
            "detail": "_compute_reward() paid this outside the known terms - a2c_brain.py's formula changed; "
                      "expose state['reward_terms'] or update selfcheck's builtin terms",
        })
    total = round(sum(t["value"] for t in terms), 6)
    clipped_total = round(max(-clip, min(clip, total)), 6)

    hint = ""
    if total <= 0:
        hint = (
            f"simulated tick pays {total:g}: running={running}, new engine(s)={new_engines}, "
            f"new crack=1 - see which term is 0 above"
        )
    elif steady_total <= 0:
        hint = (
            f"a no-change tick pays {steady_total:g} (running={running}): only events pay - "
            f"+{W_NEW_CRACK:g} per new crack, +{W_ENGINE_UP:g} per engine coming up, "
            f"+{W_RUNNING_DRIP:g} per running engine per tick"
        )

    return {
        "available": True,
        "error": "",
        "class": plugin_cls.__name__,
        "action": action,
        "actions": actions,
        "passive_actions": list(passive),
        "clip": clip,
        "scenario": {
            "running_before": running,
            "running_after": running + new_engines,
            "new_engines": new_engines,
            "existing_cracks": len(prev_cracks),
            "new_cracks": 1,
            "steady_total": round(steady_total, 6),
            "steady_clipped": round(max(-clip, min(clip, steady_total)), 6),
        },
        "terms": terms,
        "total": total,
        "clipped": bool(abs(total) > clip),
        "clipped_total": clipped_total,
        "breakdown_source": breakdown_source,
        "terms_source": terms_source,
        "pre_clamp": breakdown_meta["pre_clamp"] if breakdown_source == "plugin" else None,
        "residual": residual,
        "breakdown_matches": bool(breakdown_matches),
        "tick_total": None if tick_total is None else round(tick_total, 6),
        "tick_action": tick_action,
        "tick_error": tick_error,
        "hint": hint,
    }


# ----------------------------------------------------------------------
# Collect everything
# ----------------------------------------------------------------------

def load_plugins(root=None):
    """Import plugins.capture_engines and plugins.a2c_brain from *root*.

    Returns (capture_engines, a2c_brain, errors); never raises.
    """
    root_path = Path(root).resolve() if root else REPO_ROOT
    root_str = str(root_path)
    added = False
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
        added = True
    errors: list[str] = []
    capture_engines = None
    a2c_brain = None
    try:
        try:
            import plugins.capture_engines as capture_engines  # type: ignore[no-redef]
        except Exception as exc:
            errors.append(f"plugins.capture_engines: {type(exc).__name__}: {exc}")
        try:
            import plugins.a2c_brain as a2c_brain  # type: ignore[no-redef]
        except Exception as exc:
            errors.append(f"plugins.a2c_brain: {type(exc).__name__}: {exc}")
    finally:
        if added:
            try:
                sys.path.remove(root_str)
            except ValueError:
                pass
    return capture_engines, a2c_brain, errors


def collect(
    config_path=None,
    *,
    root=None,
    which=shutil.which,
    procs=None,
    process_method=None,
    writable=probe_writable,
    iface_available=None,
    hardware_present=None,
    action=None,
    capture_engines=None,
    a2c_brain=None,
    now=None,
) -> dict:
    """Run every check read-only and return the JSON-serialisable report."""
    root_path = Path(root).resolve() if root else REPO_ROOT
    config_info = load_config(config_path)
    data = config_info["data"] if isinstance(config_info["data"], dict) else {}
    problems: list[dict] = []
    ui, ui_problems = check_config(config_info)
    problems.extend(ui_problems)

    if procs is None:
        procs, method = scan_processes()
    else:
        method = process_method or "injected"
    procs = list(procs or [])
    loki_running = None
    if method in ("proc", "injected"):
        loki_running = any(
            _norm_name(token) == "main.py" for _, argv in procs for token in (argv or ())
        )
        if loki_running is False and method == "proc":
            problems.append(_problem(
                "loki_not_running", "warn",
                "no main.py process found - Loki is not running, so the UP column is what runs right now (nothing)",
            ))

    ce_mod, ai_mod = capture_engines, a2c_brain
    load_errors: list[str] = []
    if ce_mod is None or ai_mod is None:
        loaded_ce, loaded_ai, load_errors = load_plugins(root_path)
        ce_mod = ce_mod if ce_mod is not None else loaded_ce
        ai_mod = ai_mod if ai_mod is not None else loaded_ai
    if ce_mod is None:
        problems.append(_problem(
            "plugins_unavailable", "hard",
            "plugins.capture_engines could not be imported: " + ("; ".join(load_errors) or "not found"),
        ))
    if ai_mod is None:
        problems.append(_problem(
            "plugins_unavailable", "hard",
            "plugins.a2c_brain could not be imported: " + ("; ".join(load_errors) or "not found"),
        ))

    rows: list[dict] = []
    summary = summarize_engines(rows)
    handshakes: dict | None = None
    paths: dict | None = None
    ce_cfg = _table(data, "plugins", "capture_engines")
    if ce_mod is not None:
        try:
            paths = ce_mod.resolve_paths(ce_cfg)
        except Exception as exc:
            problems.append(_problem("selfcheck_error", "hard", f"resolve_paths failed: {type(exc).__name__}: {exc}"))
        if paths is not None:
            try:
                rows = probe_engines(
                    ce_mod, data, procs=procs, which=which,
                    iface_available=iface_available, hardware_present=hardware_present, paths=paths,
                )
                summary = summarize_engines(rows)
                problems.extend(engine_problems(rows))
            except Exception as exc:
                problems.append(_problem("selfcheck_error", "hard", f"engine probe failed: {type(exc).__name__}: {exc}"))
            try:
                handshakes = check_handshakes(ce_mod, ce_cfg, which=which, writable=writable)
                problems.extend(handshake_problems(handshakes))
            except Exception as exc:
                problems.append(_problem("selfcheck_error", "hard", f"handshake check failed: {type(exc).__name__}: {exc}"))

    reward: dict = {"available": False, "error": "", "terms": []}
    if ce_mod is not None and ai_mod is not None and paths is not None:
        try:
            cracks = ce_mod.parse_potfiles(paths, limit=8)
            if not isinstance(cracks, list):
                cracks = []
        except Exception:
            cracks = []
        down = [
            r for r in rows
            if r["enabled"] and r["mode"] != "helper" and not r["counted_running"]
            and not (r["hardware_required"] and r["hardware_present"] is False)
        ]
        try:
            reward = simulate_reward_tick(
                ai_mod, _table(data, "plugins", "a2c_brain"), summary["counted_running"], cracks,
                new_engines=1 if down else 0, action=action,
            )
        except Exception as exc:
            reward = {"available": False, "error": f"{type(exc).__name__}: {exc}", "terms": []}
        if not reward.get("available"):
            problems.append(_problem(
                "selfcheck_error", "hard",
                f"reward simulation failed: {reward.get('error') or 'unknown error'}",
            ))
    elif ai_mod is None:
        reward = {"available": False, "error": "plugins.a2c_brain is not importable", "terms": []}

    # hard problems first, warnings after (stable within each group)
    problems.sort(key=lambda p: 0 if p["severity"] == "hard" else 1)
    hard_failures = list(dict.fromkeys(p["code"] for p in problems if p["severity"] == "hard"))
    warnings = list(dict.fromkeys(p["code"] for p in problems if p["severity"] == "warn"))
    stamp = time.time() if now is None else float(now)
    return {
        "version": REPORT_VERSION,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp)),
        "repo": str(root_path),
        "process_scan": {"method": method, "count": len(procs)},
        "loki_running": loki_running,
        "config": {
            "path": config_info["path"],
            "exists": config_info["exists"],
            "error": config_info["error"],
            "ui": ui,
            "handshakes": handshakes,
        },
        "engines": rows,
        "engines_summary": summary,
        "reward": reward,
        "problems": problems,
        "hard_failures": hard_failures,
        "warnings": warnings,
        "ok": not hard_failures,
        "exit_code": 1 if hard_failures else 0,
    }


# ----------------------------------------------------------------------
# Text output
# ----------------------------------------------------------------------

def _format_engines(report: dict) -> list[str]:
    rows = report.get("engines") or []
    summary = report.get("engines_summary") or {}
    if not rows:
        return ["ENGINES: none (plugins.capture_engines did not load)"]
    lines = [
        "ENGINES ({total} configured: {on} on PATH, {up} up now, {standin} stand-in, {helpers} helper)".format(
            total=summary.get("total", len(rows)), on=summary.get("on_path", 0),
            up=summary.get("daemon_up", 0), standin=summary.get("standin", 0),
            helpers=summary.get("helpers", 0),
        )
    ]
    headers = ("ENGINE", "MODE", "ON PATH", "UP", "STAND-IN", "DETAIL")
    table = [
        (
            r.get("name", ""), r.get("mode", ""), _fmt_tri(r.get("on_path")),
            _fmt_tri(r.get("daemon_up")), "yes" if r.get("standin") else "no", r.get("detail", ""),
        )
        for r in rows
    ]
    widths = [max(len(headers[i]), max(len(str(row[i])) for row in table)) for i in range(5)]
    lines.append("  ".join(f"{headers[i]:<{widths[i]}}" for i in range(5)) + "  " + headers[5])
    for row in table:
        lines.append("  ".join(f"{str(row[i]):<{widths[i]}}" for i in range(5)) + "  " + str(row[5]))
    return lines


def _format_config(report: dict) -> list[str]:
    cfg = report.get("config") or {}
    ui = cfg.get("ui") or {}
    hs = cfg.get("handshakes") or {}
    lines = ["UI CONFIG  " + str(cfg.get("path") or "-")]
    if cfg.get("error"):
        lines.append(f"  ERROR  {cfg['error']}")

    scene = ui.get("scene")
    if scene is None:
        scene_note = "-"
    elif scene in ("both", "dragon"):
        scene_note = "ok (dragon page)"
    elif scene == "theme":
        scene_note = "warn: no dragon drawn"
    elif scene == "rotate":
        scene_note = "warn: rotates backdrop"
    else:
        scene_note = "broken"
    lines.append(f"  {'scene':<16}{_fmt_num(scene):<14}{scene_note}")

    rotate = ui.get("rotate_seconds")
    if rotate is None:
        rotate_note = "-"
    elif ui.get("rotate_seconds_zero"):
        rotate_note = "ok (never auto-ticks)"
    else:
        rotate_note = "HARD: non-zero, the screen auto-ticks - set 0"
    lines.append(f"  {'rotate_seconds':<16}{_fmt_num(rotate):<14}{rotate_note}")

    start = ui.get("start_page")
    index = ui.get("start_page_index")
    pages = ui.get("pages") or []
    if index is None:
        start_note = "-"
    elif 0 <= index < len(pages) and pages[index] == "scene":
        start_note = f"ok (page {index + 1}/{len(pages)}: {' -> '.join(pages)})"
    else:
        start_note = f"warn: lands on '{pages[index] if 0 <= index < len(pages) else '?'}'"
    lines.append(f"  {'start_page':<16}{_fmt_num(start):<14}{start_note}")
    if pages:
        lines.append(f"  {'pages':<16}{' -> '.join(pages)}")

    clip = ui.get("reward_clip")
    lines.append(f"  {'reward_clip':<16}{_fmt_num(clip):<14}{'ok' if clip else 'broken'}")

    learning = ui.get("learning")
    if learning is None:
        learning_note = "-"
    elif learning:
        learning_note = "ok (learning on)"
    else:
        learning_note = "warn: learning off"
    lines.append(f"  {'learning':<16}{_fmt_num(learning):<14}{learning_note}")

    if hs:
        status = hs.get("status")
        hs_note = {"ok": "ok (writable)", "missing": "HARD: missing", "unwritable": "HARD: not writable"}.get(
            str(status), str(status)
        )
        lines.append(f"  {'handshakes dir':<16}{hs.get('dir', '-')}  [{hs_note}]")
        lines.append(f"  {'bettercap.pcap':<16}{hs.get('pcap', '-')}")
    else:
        lines.append(f"  {'handshakes dir':<16}{'-':<14}not resolved")
    return lines


def _format_reward(report: dict) -> list[str]:
    reward = report.get("reward") or {}
    if not reward.get("available"):
        return ["SIMULATED REWARD TICK  unavailable: " + str(reward.get("error") or "no reward block")]
    scenario = reward.get("scenario") or {}
    lines = [
        "SIMULATED REWARD TICK  action={action}  running {before} -> {after} (+{up} engine), +{nc} new crack, "
        "clip {clip:g}  ({source} breakdown)".format(
            action=reward.get("action"), before=scenario.get("running_before", 0),
            after=scenario.get("running_after", 0), up=scenario.get("new_engines", 0),
            nc=scenario.get("new_cracks", 0), clip=reward.get("clip", 0),
            source=reward.get("breakdown_source", "builtin"),
        )
    ]
    terms = reward.get("terms") or []
    name_w = max([len("TERM")] + [len(str(t.get("name", ""))) for t in terms])
    if terms:
        lines.append(f"  {'TERM':<{name_w}}  {'VALUE':>9}  WHY")
        for term in terms:
            lines.append(
                f"  {str(term.get('name', '')):<{name_w}}  {float(term.get('value', 0.0)):+9.3f}  {term.get('detail', '')}"
            )
    total = float(reward.get("total", 0.0))
    clip = float(reward.get("clip", 0.0) or 0.0)
    steady = float(scenario.get("steady_total", 0.0))
    tail = f"steady (no-change) tick {steady:+.3f}"
    if reward.get("clipped"):
        tail += f", CLIPPED to {float(reward.get('clipped_total', 0.0)):+.3f} (clip {clip:g})"
    else:
        tail += f", within clip {clip:g}"
    if not reward.get("breakdown_matches", True):
        tail += f", residual {float(reward.get('residual', 0.0)):+.3f} unattributed"
    lines.append(f"  {'TOTAL':<{name_w}}  {total:+9.3f}  {tail}")
    tick_total = reward.get("tick_total")
    if tick_total is not None:
        same = reward.get("tick_action") == reward.get("action")
        note = "state['last_reward'] the brain would publish" + ("" if same else f" (tick chose '{reward.get('tick_action')}')")
        lines.append(f"  {'on_tick()':<{name_w}}  {float(tick_total):+9.3f}  {note}")
    elif reward.get("tick_error"):
        lines.append(f"  on_tick() error: {reward['tick_error']}")
    if reward.get("hint"):
        lines.append(f"  hint: {reward['hint']}")
    return lines


def format_report(report: dict) -> str:
    lines: list[str] = [
        "Loki selfcheck - read-only (no network, no repo writes, no engine starts)",
        f"repo:   {report.get('repo', '-')}",
        "",
    ]
    lines.extend(_format_engines(report))
    lines.append("")
    lines.extend(_format_config(report))
    lines.append("")
    lines.extend(_format_reward(report))
    lines.append("")
    problems = report.get("problems") or []
    if problems:
        lines.append("PROBLEMS")
        for problem in problems:
            tag = "HARD" if problem.get("severity") == "hard" else "WARN"
            lines.append(f"  [{tag}] {problem.get('code')}: {problem.get('detail')}")
    else:
        lines.append("PROBLEMS: none")
    lines.append("")
    lines.append(result_line(report))
    return "\n".join(lines)


def result_line(report: dict) -> str:
    hard = report.get("hard_failures") or []
    warns = report.get("warnings") or []
    if hard:
        bits = f"{len(hard)} hard problem(s): {', '.join(hard)}"
        if warns:
            bits += f"; {len(warns)} warning(s)"
        return f"RESULT: FAIL - {bits} (exit 1)"
    if warns:
        return f"RESULT: OK - no hard problems, {len(warns)} warning(s) (exit 0)"
    return "RESULT: OK - no hard problems, no warnings (exit 0)"


def summary_line(report: dict) -> str:
    """One-line verdict for logs and -q."""
    summary = report.get("engines_summary") or {}
    ui = (report.get("config") or {}).get("ui") or {}
    hs = (report.get("config") or {}).get("handshakes") or {}
    reward = report.get("reward") or {}
    parts = []
    if summary:
        parts.append(
            f"engines {summary.get('on_path', 0)}/{summary.get('total', 0)} on PATH, "
            f"{summary.get('daemon_up', 0)} up, {summary.get('standin', 0)} stand-in, "
            f"{summary.get('counted_running', 0)} counted running"
        )
    parts.append(f"scene={ui.get('scene') or '-'} rotate={_fmt_num(ui.get('rotate_seconds'))} start={ui.get('start_page') or '-'}")
    parts.append(f"handshakes={hs.get('status', 'unknown')}")
    if reward.get("available"):
        steady = (reward.get("scenario") or {}).get("steady_total", 0.0)
        parts.append(f"reward tick {float(reward.get('total', 0.0)):+.3f} (steady {float(steady):+.3f})")
    else:
        parts.append(f"reward unavailable: {reward.get('error') or 'not computed'}")
    hard = report.get("hard_failures") or []
    warns = report.get("warnings") or []
    verdict = f"FAIL hard={','.join(hard)}" if hard else "OK"
    tail = f" [{len(warns)} warn: {','.join(warns)}]" if warns else ""
    return f"selfcheck: {verdict} - " + "; ".join(parts) + tail


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="selfcheck.py",
        description=(
            "Read-only check of the Loki capture engines, UI config and A2C-brain reward. "
            "Prints engines (binary on PATH / daemon up / stand-in), the bettercap pcap "
            "path + writability, scene/rotate_seconds/start_page/reward_clip, and a "
            "simulated reward tick with its per-term breakdown."
        ),
        epilog=(
            "exit codes: 0 = no hard problem (missing optional engines are warnings), "
            "1 = hard problem (broken config.toml, rotate_seconds != 0, missing or "
            "unwritable handshakes directory), 2 = usage error. "
            "No network, no writes to the repo, no engine is started or stopped."
        ),
    )
    parser.add_argument("--json", action="store_true", help="print the JSON report on stdout")
    parser.add_argument("-q", "--quiet", action="store_true", help="print only the one-line summary")
    parser.add_argument(
        "--config", default=None, metavar="PATH",
        help="config.toml to read (default: $LOKI_CONFIG_PATH or <repo>/config.toml)",
    )
    parser.add_argument(
        "--action", default=None, metavar="NAME",
        help="action name for the simulated reward tick (default: the first active action, 'scan')",
    )
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    report = collect(config_path=args.config, action=args.action)
    if args.json:
        print(json.dumps(report, indent=2))
    elif args.quiet:
        print(summary_line(report))
    else:
        print(format_report(report))
    return int(report.get("exit_code", 0))


if __name__ == "__main__":
    sys.exit(main())
