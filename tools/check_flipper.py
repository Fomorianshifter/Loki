#!/usr/bin/env python3
"""Static contract check for Loki's Flipper Zero support.

Reads the checkout and verifies that every piece of the Flipper stack is in
place and wired the way the rest of Loki expects:

    assets   flipper_uart.c / flipper_uart.h still present
    fap      flipper/loki_companion/application.fam + C source using the
             LOKI|HELLO / LOKI|EVENT / LOKI|CMD / LOKI|ACK / LOKI|STATUS strings
    build    tools/build_fap.sh present, executable and bash -n clean
    plugin   plugins/flipper.py defines lib_flipper_action + flipper_action and
             publishes shared_state["flipper"] / ["flipper_action"]
    mock     tools/flipper_mock.py --help exits 0 and the module imports
    tiles    loki_tiles.KNOWN_TILE_IDS has "flipper" and collect_tiles yields it
    ui       LokiUI.state["flipper"] exists and exposes action controls
    web      web_ui routes /api/flipper + /api/flipper/action and passes
             "flipper" through /api/status
    brain    a2c_brain REWARD_TERMS has "flipper" and "curiosity", the reward
             weights exist as plugin attributes and in config.example.toml
    replay   plugins/experience_replay.py exposes record / replay / checkpoint helpers
    docs     docs/FLIPPER.md + links from README/SETUP and
             docs/flipper-inventory.md listing restored assets
    roster   the 16th engine h4x_tools: plugins/h4x_tools.py + docs/H4X_TOOLS.md
             and plugins/capture_engines.py ENGINES in sync with
             tools/engine_ids.txt (tolerant while the entry is absent)
    release  no functional references to the retired hcx-dump engine outside
             negative assertions, mimikatz clone auto-start on boot, the legal
             docs linked from README.md, game-only install mode in
             tools/loki_setup.py, a clean tree (no config.toml, *.pcap,
             *.potfile or state json files), a repo_audit-clean release set
             (no secret/state/config findings, no config.toml) and
             docs/REBUILD.md naming the setup commands

Usage:
    python3 tools/check_flipper.py              # full check, exit 0 or 1
    python3 tools/check_flipper.py --json       # same report as JSON
    python3 tools/check_flipper.py -q           # one summary line
    python3 tools/check_flipper.py --only fap,build
    python3 tools/check_flipper.py --list-checks
    python3 tools/check_flipper.py --root /path/to/checkout

Exit codes: 0 every check passed, 1 one or more checks failed, 2 usage error.
The check is read-only: it starts no service, needs no Flipper attached and
creates nothing inside the checkout.
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python < 3.11
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ImportError:
        tomllib = None  # type: ignore[assignment]

REPO_ROOT = Path(__file__).resolve().parent.parent
VERSION = "1.0"

FAP_DIR = Path("flipper") / "loki_companion"
FAP_FAM = FAP_DIR / "application.fam"
FAP_SOURCE_SUFFIXES = (".c", ".h", ".cpp", ".hpp")
PROTOCOL_TOKENS = ("LOKI|HELLO", "LOKI|EVENT", "LOKI|CMD", "LOKI|ACK", "LOKI|STATUS")

PLUGIN_PATH = Path("plugins") / "flipper.py"
MOCK_PATH = Path("tools") / "flipper_mock.py"
BUILD_PATH = Path("tools") / "build_fap.sh"
TILES_PATH = Path("loki_tiles.py")
UI_PATH = Path("loki_ui.py")
WEB_PATH = Path("web_ui.py")
BRAIN_PATH = Path("plugins") / "a2c_brain.py"
REPLAY_PATH = Path("plugins") / "experience_replay.py"
CONFIG_EXAMPLE = Path("config.example.toml")
DOCS_FLIPPER = Path("docs") / "FLIPPER.md"
DOCS_SETUP = Path("docs") / "SETUP.md"
DOCS_INVENTORY = Path("docs") / "flipper-inventory.md"
README_PATH = Path("README.md")
UART_FILES = (Path("flipper_uart.c"), Path("flipper_uart.h"))

# Roster checks (16th engine: H4X-Tools).
H4X_PLUGIN_PATH = Path("plugins") / "h4x_tools.py"
H4X_DOCS_PATH = Path("docs") / "H4X_TOOLS.md"
H4X_ENGINE_ID = "h4x_tools"
ENGINE_MANIFEST = Path("tools") / "engine_ids.txt"
REPO_AUDIT_PATH = Path("tools") / "repo_audit.py"
REBUILD_DOC = Path("docs") / "REBUILD.md"
REBUILD_COMMAND_TERMS = (
    "--game-only",
    "loki-setup tools",
    "badusb",
    "krawl",
    "config.example.toml",
    "install_capture_engines",
    "provision_engines",
    "loki_setup.py",
    "engine_ids",
    "preflight",
    "selfcheck",
)

# Release checks.
LEGACY_TOOL_NAME = "hcx" + "dump" + "tool"
LEGACY_KEY_NAME = "hcx" + "dump"
LEGACY_REF_RE = re.compile("hcx" + "dump" + r"(?:tool)?", re.I)
NEGATIVE_REF_RE = re.compile(
    r"assertNotIn|assertFalse|assertNotEqual|assertNotRegex|assertIsNone|assertNotContains|"
    r"\bnot\s+in\b|\bnot\s+any\b|!=|\bis\s+None\b|\bno\s+longer\b|\bremoved\b|"
    r"\babsent\b|\bnot\s+found\b",
    re.I,
)
LEGAL_DOCS = ("LICENSE", "NOTICE.md", "docs/LEGAL.md", "docs/CASELAW.md", "docs/KRAWL.md")
SETUP_TOOL_PATH = Path("tools") / "loki_setup.py"
CAPTURE_PATH = Path("plugins") / "capture_engines.py"
CAPTURE_SUFFIXES = (".pcap", ".pcapng", ".potfile")
STATE_JSON_NAMES = frozenset((
    "a2c_state.json",
    "pet_state.json",
    "companions.json",
    "companion_brain.json",
    "experience_replay.json",
    "experience_replay.jsonl",
    "seen_cracks.json",
    "state.json",
))
STATE_JSON_SUFFIXES = ("_state.json", ".state.json", ".best.json", ".best.prev.json", ".prev.json")
SKIP_WALK_DIRS = frozenset((
    ".git",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
))

FLIPPER_TILE_ID = "flipper"
WEB_ROUTE_STATUS = "/api/flipper"
WEB_ROUTE_ACTION = "/api/flipper/action"
BRAIN_TERMS = ("flipper", "curiosity")
BRAIN_CONFIG_NEEDLES = ("flipper", "curio")

AREAS = ("assets", "fap", "build", "plugin", "mock", "tiles", "ui", "web", "brain", "replay", "docs", "roster", "release")
PROBE_MARKER = "<<LOKI_FLIPPER_PROBE>>"
PROBE_TIMEOUT = 120


# ---------------------------------------------------------------------------
# Loading helpers


class _Context:
    """One checkout plus cached probe results and config data."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self._probe = None
        self._probe_done = False
        self._config = None
        self._config_loaded = False
        self._config_error = None

    def path(self, rel: Path) -> Path:
        return self.root / rel

    def exists(self, rel: Path) -> bool:
        return self.path(rel).is_file()

    def text(self, rel: Path):
        target = self.path(rel)
        if not target.is_file():
            return None
        try:
            return target.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    def config_example(self):
        """Return (data, error) for config.example.toml parsed with tomllib."""
        if self._config_loaded:
            return self._config, self._config_error
        self._config_loaded = True
        self._config_error = None
        self._config = None
        target = self.path(CONFIG_EXAMPLE)
        if not target.is_file():
            self._config_error = "missing file: config.example.toml"
            return self._config, self._config_error
        if tomllib is None:
            self._config_error = "tomllib/tomli unavailable; cannot parse config.example.toml"
            return self._config, self._config_error
        try:
            self._config = tomllib.loads(target.read_text(encoding="utf-8"))
        except Exception as exc:
            self._config_error = "config.example.toml is not valid TOML: %s: %s" % (type(exc).__name__, exc)
        return self._config, self._config_error

    def a2c_brain_config(self):
        data, error = self.config_example()
        if error:
            return None, error
        plugins = data.get("plugins") if isinstance(data, dict) else None
        table = plugins.get("a2c_brain") if isinstance(plugins, dict) else None
        if not isinstance(table, dict):
            return None, "config.example.toml has no [plugins.a2c_brain] table"
        return table, None

    def probe(self):
        if self._probe_done:
            return self._probe
        self._probe_done = True
        wanted = []
        table, _error = self.a2c_brain_config()
        if isinstance(table, dict):
            for key in table:
                low = str(key).lower()
                if any(needle in low for needle in BRAIN_CONFIG_NEEDLES):
                    wanted.append(str(key))
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        try:
            proc = subprocess.run(
                [sys.executable, "-B", "-c", _PROBE_SOURCE, str(self.root), json.dumps(wanted)],
                cwd=str(self.root),
                capture_output=True,
                text=True,
                timeout=PROBE_TIMEOUT,
                env=env,
            )
        except Exception as exc:
            self._probe = {"__error__": "probe could not start: %s: %s" % (type(exc).__name__, exc)}
            return self._probe
        stdout = proc.stdout or ""
        line = None
        for candidate in stdout.splitlines():
            if candidate.startswith(PROBE_MARKER):
                line = candidate[len(PROBE_MARKER):]
        if line is None:
            tail = ((proc.stderr or "") + "\n" + stdout).strip()[-500:]
            self._probe = {"__error__": "probe produced no result (rc=%s): %s" % (proc.returncode, tail)}
            return self._probe
        try:
            self._probe = json.loads(line)
        except Exception as exc:
            self._probe = {"__error__": "probe output was not JSON: %s: %s" % (type(exc).__name__, exc)}
        return self._probe


_PROBE_SOURCE = r'''
import importlib
import importlib.util
import json
import os
import sys
import tempfile
import traceback

root = sys.argv[1]
wanted_keys = json.loads(sys.argv[2]) if len(sys.argv) > 2 else []
sys.path.insert(0, root)
out = {}

FLIPPER_SAMPLE = {
    "connected": True,
    "transport": "usb",
    "port": "/dev/ttyACM0",
    "firmware": "1.0",
    "battery": 92,
    "app": "loki_companion",
    "state": "idle",
    "line": "USB idle",
    "last_event": "HELLO",
    "events_count": 3,
    "event_types": ["HELLO", "STATUS"],
    "queue_len": 0,
    "actions": [
        {"id": "scan", "label": "SCAN", "enabled": True},
        {"id": "ir", "label": "IR", "enabled": True},
        {"id": "nfc", "label": "NFC", "enabled": True},
        {"id": "subghz", "label": "SUB", "enabled": True},
    ],
    "last_action": None,
    "error": None,
}


def safe(value, depth=0):
    if depth > 6:
        return str(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(k): safe(v, depth + 1) for k, v in list(value.items())[:80]}
    if isinstance(value, (list, tuple, set)):
        return [safe(v, depth + 1) for v in list(value)[:80]]
    return str(value)


def probe(fn):
    try:
        return {"ok": True, "data": safe(fn())}
    except BaseException as exc:
        return {
            "ok": False,
            "error": "%s: %s" % (type(exc).__name__, exc),
            "trace": traceback.format_exc(limit=4)[-1200:],
        }


def p_tiles():
    import loki_tiles
    ids = [str(x) for x in (getattr(loki_tiles, "KNOWN_TILE_IDS", ()) or ())]
    shared = {"flipper": dict(FLIPPER_SAMPLE)}
    try:
        tiles = loki_tiles.collect_tiles(shared)
    except TypeError:
        tiles = loki_tiles.collect_tiles(shared, ())
    flipper = None
    for tile in tiles or ():
        if isinstance(tile, dict) and tile.get("id") == "flipper":
            flipper = tile
            break
    ids_out = [t.get("id") for t in (tiles or ()) if isinstance(t, dict)]
    return {"known_ids": ids, "tile": flipper, "tile_ids": ids_out}


def p_ui():
    import loki_ui

    class _Display:
        available = True
        fb = object()

        def draw_frame(self, image):
            return True

        def close(self):
            pass

    cfg = {"plugins": {"display": {"scene": "both", "pages": ["scene", "brain", "tools", "krawl"], "start_page": "scene"}}}
    ui = loki_ui.LokiUI(_Display(), config=cfg, width=480, height=320)
    shared = {"flipper": dict(FLIPPER_SAMPLE), "plugins": [{"name": "flipper", "status": "active"}]}
    ui.set_shared_state(shared)
    try:
        ui.set_page("scene")
    except Exception:
        pass
    try:
        rendered = bool(ui.render())
    except BaseException as exc:
        rendered = "render error: %s: %s" % (type(exc).__name__, exc)
    state = ui.state
    keys = sorted(str(k) for k in state.keys()) if isinstance(state, dict) else []
    flipper = state.get("flipper") if isinstance(state, dict) else None
    extra = {}
    if isinstance(state, dict):
        for key in ("flipper_buttons", "flipper_controls", "flipper_actions", "flipper_action"):
            if key in state:
                extra[key] = state.get(key)
    return {
        "state_keys": keys,
        "has_flipper_key": isinstance(state, dict) and "flipper" in state,
        "flipper": flipper,
        "extra": extra,
        "rendered": rendered,
    }


def p_web():
    import web_ui
    shared = {"flipper": dict(FLIPPER_SAMPLE), "plugins": [{"name": "flipper", "status": "active"}]}
    ui = web_ui.ConfigWebUI("config.toml", shared_state=shared)
    snap = ui._status_snapshot()
    return {
        "has_flipper": isinstance(snap, dict) and "flipper" in snap,
        "flipper": snap.get("flipper") if isinstance(snap, dict) else None,
        "keys": sorted(str(k) for k in snap.keys()) if isinstance(snap, dict) else [],
    }


def p_brain():
    mod = importlib.import_module("plugins.a2c_brain")
    cls = None
    for name in dir(mod):
        obj = getattr(mod, name)
        if isinstance(obj, type) and hasattr(obj, "REWARD_TERMS"):
            cls = obj
            break
    if cls is None:
        raise RuntimeError("no class with REWARD_TERMS in plugins.a2c_brain")
    terms = [str(t) for t in (getattr(cls, "REWARD_TERMS", ()) or ())]
    weights = getattr(cls, "DEFAULT_REWARD_WEIGHTS", {}) or {}
    weight_keys = [str(k) for k in weights]
    tmp = tempfile.mkdtemp(prefix="loki-flipper-probe-")
    try:
        try:
            instance = cls({"state_path": os.path.join(tmp, "a2c_state.json")})
        except TypeError:
            instance = cls()
        has_attr = {str(k): bool(hasattr(instance, k)) for k in wanted_keys}
        inst_attrs = sorted(
            str(k) for k in vars(instance)
            if ("flipper" in str(k).lower() or "curio" in str(k).lower())
        )
    finally:
        try:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass
    return {"terms": terms, "weight_keys": weight_keys, "has_attr": has_attr, "instance_attrs": inst_attrs}


def p_replay():
    path = os.path.join(root, "plugins", "experience_replay.py")
    if not os.path.isfile(path):
        raise FileNotFoundError("missing file: plugins/experience_replay.py")
    spec = importlib.util.spec_from_file_location("loki_check_experience_replay", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["loki_check_experience_replay"] = mod
    spec.loader.exec_module(mod)
    names = set()
    for name, obj in vars(mod).items():
        if name.startswith("_"):
            continue
        if isinstance(obj, type):
            for mname, mobj in vars(obj).items():
                if not mname.startswith("_") and callable(mobj):
                    names.add(name + "." + mname)
        elif callable(obj):
            names.add(name)
    return {"callables": sorted(names)}


def p_mock():
    path = os.path.join(root, "tools", "flipper_mock.py")
    if not os.path.isfile(path):
        raise FileNotFoundError("missing file: tools/flipper_mock.py")
    spec = importlib.util.spec_from_file_location("loki_check_flipper_mock", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["loki_check_flipper_mock"] = mod
    spec.loader.exec_module(mod)
    names = []
    for name, obj in vars(mod).items():
        if name.startswith("_"):
            continue
        if callable(obj):
            names.append(name)
    return {"callables": sorted(names)}


def p_mimikatz():
    from plugins import capture_engines as ce
    tmp = tempfile.mkdtemp(prefix="loki-mimikatz-probe-")
    try:
        root = os.path.join(tmp, "loki")
        os.makedirs(root)
        clone = os.path.join(root, "mimikatz")
        os.makedirs(os.path.join(clone, "mimikatz"))
        os.makedirs(os.path.join(clone, ".git"))
        with open(os.path.join(clone, "mimikatz.sln"), "w") as handle:
            handle.write("sln")
        with open(os.path.join(clone, "mimikatz", "mimikatz.c"), "w") as handle:
            handle.write("src")
        with open(os.path.join(clone, ".git", "config"), "w") as handle:
            handle.write('[remote "origin"]\n\turl = https://github.com/gentilkiwi/mimikatz.git\n')
        exe = os.path.join(clone, "x64", "mimikatz.exe")
        os.makedirs(os.path.dirname(exe))
        with open(exe, "wb") as handle:
            handle.write(b"MZ")
        run = os.path.join(tmp, "run")
        loot = os.path.join(run, "loot")
        os.makedirs(loot)
        with open(os.path.join(loot, "lsass.dmp"), "wb") as handle:
            handle.write(b"MDMP")
        cfg = {"clone_dir": root}
        if os.name != "nt":
            cfg["wine"] = "/usr/bin/wine64"
        spec = None
        for candidate in getattr(ce, "ENGINES", ()) or ():
            if getattr(candidate, "name", "") == "mimikatz":
                spec = candidate
                break
        if spec is None:
            raise RuntimeError("no mimikatz EngineSpec in plugins/capture_engines.py")

        class _Proc:
            def __init__(self, cmd, **kwargs):
                self.cmd = list(cmd) if isinstance(cmd, (list, tuple)) else [str(cmd)]
                self.pid = 4242
                self.returncode = None
                self.kwargs = kwargs

            def poll(self):
                return self.returncode

        procs = []

        def factory(cmd, **kwargs):
            proc = _Proc(cmd, **kwargs)
            procs.append(proc)
            return proc

        clock = {"now": 100.0}
        sup = ce.CaptureEngineSupervisor(
            {"run_dir": run, "engines": {"mimikatz": cfg}},
            specs=[spec],
            proc_factory=factory,
            which=lambda name: None,
            clock=lambda: clock["now"],
        )
        sup.start()
        state = sup.state
        engine = dict(state["engines"]["mimikatz"])
        clone_state = dict(state.get("mimikatz_clone") or {})
        result = {
            "clone_found": bool(clone_state.get("found")),
            "boot_binary": str(engine.get("binary") or ""),
            "boot_binary_source": str(engine.get("binary_source") or ""),
            "boot_status": str(engine.get("status") or ""),
            "launched": len(procs),
            "launched_cmd": list(procs[0].cmd[:3]) if procs else [],
            "expected_exe": exe,
        }
        try:
            sup.stop()
        except Exception:
            pass
        return result
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def p_registry():
    from plugins import capture_engines as ce
    ids = []
    for spec in getattr(ce, "ENGINES", ()) or ():
        name = getattr(spec, "name", None)
        if name is None and isinstance(spec, dict):
            name = spec.get("name")
        ids.append(str(name or ""))
    return {"engine_ids": ids, "engine_count": len(ids)}


out["tiles"] = probe(p_tiles)
out["ui"] = probe(p_ui)
out["web"] = probe(p_web)
out["brain"] = probe(p_brain)
out["replay"] = probe(p_replay)
out["mock"] = probe(p_mock)
out["mimikatz"] = probe(p_mimikatz)
out["registry"] = probe(p_registry)
print("<<LOKI_FLIPPER_PROBE>>" + json.dumps(out))
'''


def _probe_part(ctx: _Context, name: str):
    """Return (data, error) for one probe section."""
    probe = ctx.probe()
    if isinstance(probe, dict) and probe.get("__error__"):
        return None, str(probe["__error__"])
    part = probe.get(name) if isinstance(probe, dict) else None
    if not isinstance(part, dict):
        return None, "probe section %r missing" % name
    if not part.get("ok"):
        return None, str(part.get("error") or "probe failed")
    data = part.get("data")
    return (data if isinstance(data, dict) else {}), None


# ---------------------------------------------------------------------------
# Small static helpers


def _py_names(source: str):
    """Names defined by source: functions, classes and simple assignments."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def _assigns_key(source: str, key: str) -> bool:
    quoted = re.escape(key)
    patterns = (
        r"\[\s*['\"]%s['\"]\s*\]\s*=" % quoted,
        r"\.setdefault\(\s*['\"]%s['\"]" % quoted,
        r"\bsetdefault\(\s*['\"]%s['\"]" % quoted,
        r"\.update\(\s*\{[^}]*['\"]%s['\"]\s*:" % quoted,
    )
    return any(re.search(pattern, source) for pattern in patterns)


def _function_source(source: str, name: str):
    """Source segment of the first function called *name* (module or class)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            try:
                return ast.get_source_segment(source, node)
            except Exception:
                return None
    return None


def _first_line(text: str) -> str:
    return text.splitlines()[0].strip() if text and text.splitlines() else ""


def _git_index_mode(root: Path, rel: Path):
    git = shutil.which("git")
    if not git or not (root / ".git").exists():
        return None
    try:
        proc = subprocess.run(
            [git, "-C", str(root), "ls-files", "--stage", "--", rel.as_posix()],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except Exception:
        return None
    line = (proc.stdout or "").strip().splitlines()
    if not line:
        return None
    token = line[0].split()[0] if line[0].split() else ""
    return token if token in ("100644", "100755", "100664") else None


def _shell_syntax(path: Path, root: Path):
    bash = shutil.which("bash")
    if not bash:
        return True, "bash not found on PATH - syntax check skipped"
    try:
        proc = subprocess.run(
            [bash, "-n", str(path)],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=30,
        )
    except Exception as exc:
        return False, "bash -n could not run: %s: %s" % (type(exc).__name__, exc)
    if proc.returncode == 0:
        return True, "bash -n clean"
    detail = ((proc.stderr or "") + (proc.stdout or "")).strip().splitlines()
    tail = detail[-1] if detail else "no output"
    return False, "bash -n failed (rc=%s): %s" % (proc.returncode, tail)


def _markdown_links(text: str):
    """Yield raw link targets from [text](target) markdown links (code spans skipped)."""
    tick = chr(96)
    cleaned = re.sub(tick * 3 + r".*?" + tick * 3, "", text, flags=re.S)
    cleaned = re.sub(tick + r"[^" + tick + r"\n]*" + tick, "", cleaned)
    for match in re.finditer(r"\[[^\]\n]*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)", cleaned):
        yield match.group(1)


def _resolve_markdown_target(root: Path, doc: Path, target: str):
    """Return True when a relative markdown link resolves to something on disk."""
    if not target:
        return True
    low = target.lower()
    if low.startswith(("http://", "https://", "mailto:", "tel:", "data:", "#")):
        return True
    clean = target.split("#", 1)[0].split("?", 1)[0].strip()
    if not clean:
        return True
    base = (root / doc).parent
    if (base / clean).exists():
        return True
    if (root / clean).exists():
        return True
    return False


# ---------------------------------------------------------------------------
# Checks: each returns (ok, message)


def chk_assets_uart(ctx: _Context):
    missing = [rel.as_posix() for rel in UART_FILES if not ctx.exists(rel) or ctx.path(rel).stat().st_size == 0]
    if missing:
        return False, "missing/empty restored UART files: %s" % ", ".join(missing)
    return True, "flipper_uart.c + flipper_uart.h present"


def chk_fap_fam(ctx: _Context):
    text = ctx.text(FAP_FAM)
    if text is None:
        return False, "missing file: %s" % FAP_FAM.as_posix()
    if not text.strip():
        return False, "%s is empty" % FAP_FAM.as_posix()
    if "App(" not in text:
        return False, "%s has no App(...) manifest block" % FAP_FAM.as_posix()
    if "loki_companion" not in text and "appid" not in text:
        return False, "%s does not name loki_companion (appid=...)" % FAP_FAM.as_posix()
    appid = ""
    match = re.search(r"appid\s*=\s*[\"']([^\"']+)[\"']", text)
    if match:
        appid = match.group(1)
    return True, "%s present (appid %s)" % (FAP_FAM.as_posix(), appid or "loki_companion")


def chk_fap_source(ctx: _Context):
    folder = ctx.path(FAP_DIR)
    if not folder.is_dir():
        return False, "missing directory: %s" % FAP_DIR.as_posix()
    sources = sorted(
        path for path in folder.rglob("*")
        if path.is_file() and path.suffix.lower() in FAP_SOURCE_SUFFIXES
        and not any(part in (".git", "build", "dist") for part in path.relative_to(folder).parts)
    )
    c_files = [path for path in sources if path.suffix.lower() == ".c"]
    if not c_files:
        return False, "no C source (*.c) under %s" % FAP_DIR.as_posix()
    total = sum(path.stat().st_size for path in sources)
    if total < 200:
        return False, "Flipper C source under %s is too small (%d bytes across %d file(s))" % (
            FAP_DIR.as_posix(), total, len(sources),
        )
    return True, "%d source file(s) (%s), %d bytes" % (
        len(sources), ", ".join(path.name for path in sources[:4]), total,
    )


def chk_fap_protocol(ctx: _Context):
    folder = ctx.path(FAP_DIR)
    if not folder.is_dir():
        return False, "missing directory: %s" % FAP_DIR.as_posix()
    sources = sorted(
        path for path in folder.rglob("*")
        if path.is_file() and path.suffix.lower() in FAP_SOURCE_SUFFIXES
        and not any(part in (".git", "build", "dist") for part in path.relative_to(folder).parts)
    )
    if not sources:
        return False, "no C source under %s" % FAP_DIR.as_posix()
    blob = "\n".join(path.read_text(encoding="utf-8", errors="replace") for path in sources)
    prefix = "LOKI|" in blob
    missing = []
    for token in PROTOCOL_TOKENS:
        kind = token.split("|", 1)[1]
        found = token in blob
        if not found and prefix:
            found = re.search(r"(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])" % re.escape(kind), blob) is not None
        if not found:
            missing.append(token)
    if missing:
        return False, "%s missing protocol string(s): %s" % (FAP_DIR.as_posix(), ", ".join(missing))
    return True, "all protocol strings present: %s" % ", ".join(PROTOCOL_TOKENS)


def chk_build_exists(ctx: _Context):
    if not ctx.exists(BUILD_PATH):
        return False, "missing file: %s" % BUILD_PATH.as_posix()
    if ctx.path(BUILD_PATH).stat().st_size == 0:
        return False, "%s is empty" % BUILD_PATH.as_posix()
    return True, "%s present" % BUILD_PATH.as_posix()


def chk_build_executable(ctx: _Context):
    target = ctx.path(BUILD_PATH)
    if not target.is_file():
        return False, "missing file: %s" % BUILD_PATH.as_posix()
    text = target.read_text(encoding="utf-8", errors="replace")
    shebang = text.startswith("#!")
    mode = _git_index_mode(ctx.root, BUILD_PATH)
    if os.name != "nt":
        if os.access(target, os.X_OK):
            return True, "executable (x bit set)"
        if mode == "100755":
            return True, "executable in git index (100755); checkout bit missing here"
        return False, "%s is not executable: chmod +x %s (or stage it with mode 100755)" % (
            BUILD_PATH.as_posix(), BUILD_PATH.as_posix(),
        )
    if mode == "100755":
        return True, "executable in git index (mode 100755)"
    if shebang:
        return True, "executable via shebang (%s)" % _first_line(text)
    return False, "%s is not executable: add a #! line or stage it with mode 100755" % BUILD_PATH.as_posix()


def chk_build_syntax(ctx: _Context):
    target = ctx.path(BUILD_PATH)
    if not target.is_file():
        return False, "missing file: %s" % BUILD_PATH.as_posix()
    ok, message = _shell_syntax(target, ctx.root)
    return ok, message


def chk_build_targets(ctx: _Context):
    text = ctx.text(BUILD_PATH)
    if text is None:
        return False, "missing file: %s" % BUILD_PATH.as_posix()
    needles = ("loki_companion", "application.fam", "fbt", "ufbt", ".fap")
    if not any(needle in text for needle in needles):
        return False, "%s does not reference the Flipper app (loki_companion / application.fam / fbt / .fap)" % BUILD_PATH.as_posix()
    return True, "build script targets the Loki Companion FAP"


def chk_plugin_exists(ctx: _Context):
    text = ctx.text(PLUGIN_PATH)
    if text is None:
        return False, "missing file: %s" % PLUGIN_PATH.as_posix()
    if not text.strip():
        return False, "%s is empty" % PLUGIN_PATH.as_posix()
    try:
        compile(text, PLUGIN_PATH.as_posix(), "exec")
    except SyntaxError as exc:
        return False, "%s does not compile: %s" % (PLUGIN_PATH.as_posix(), exc)
    return True, "%s present and compiles" % PLUGIN_PATH.as_posix()


def _plugin_source_or_error(ctx: _Context):
    text = ctx.text(PLUGIN_PATH)
    if text is None:
        return None, "missing file: %s" % PLUGIN_PATH.as_posix()
    return text, None


def chk_plugin_lib_action(ctx: _Context):
    text, error = _plugin_source_or_error(ctx)
    if error:
        return False, error
    names = _py_names(text)
    if "lib_flipper_action" in names or re.search(r"\blib_flipper_action\b", text):
        return True, "lib_flipper_action defined"
    return False, "%s does not define lib_flipper_action" % PLUGIN_PATH.as_posix()


def chk_plugin_action(ctx: _Context):
    text, error = _plugin_source_or_error(ctx)
    if error:
        return False, error
    names = _py_names(text)
    if "flipper_action" in names:
        return True, "flipper_action defined"
    return False, "%s does not define flipper_action" % PLUGIN_PATH.as_posix()


def chk_plugin_shared_flipper(ctx: _Context):
    text, error = _plugin_source_or_error(ctx)
    if error:
        return False, error
    if _assigns_key(text, "flipper"):
        return True, 'publishes the "flipper" shared_state key'
    return False, '%s never assigns shared_state["flipper"] (expected ["flipper"] = ...)' % PLUGIN_PATH.as_posix()


def chk_plugin_shared_action(ctx: _Context):
    text, error = _plugin_source_or_error(ctx)
    if error:
        return False, error
    if _assigns_key(text, "flipper_action"):
        return True, 'publishes the "flipper_action" shared_state key'
    return False, '%s never assigns shared_state["flipper_action"] (expected a callable hook)' % PLUGIN_PATH.as_posix()


def chk_plugin_shared_queue(ctx: _Context):
    text, error = _plugin_source_or_error(ctx)
    if error:
        return False, error
    found = [key for key in ("flipper_events", "flipper_queue") if key in text]
    if found:
        return True, "shared_state extras referenced: %s" % ", ".join(found)
    return False, "%s has no flipper_events / flipper_queue shared_state key" % PLUGIN_PATH.as_posix()


def chk_mock_exists(ctx: _Context):
    text = ctx.text(MOCK_PATH)
    if text is None:
        return False, "missing file: %s" % MOCK_PATH.as_posix()
    if not text.strip():
        return False, "%s is empty" % MOCK_PATH.as_posix()
    try:
        compile(text, MOCK_PATH.as_posix(), "exec")
    except SyntaxError as exc:
        return False, "%s does not compile: %s" % (MOCK_PATH.as_posix(), exc)
    return True, "%s present and compiles" % MOCK_PATH.as_posix()


def chk_mock_help(ctx: _Context):
    target = ctx.path(MOCK_PATH)
    if not target.is_file():
        return False, "missing file: %s" % MOCK_PATH.as_posix()
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        proc = subprocess.run(
            [sys.executable, "-B", str(target), "--help"],
            cwd=str(ctx.root),
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
    except Exception as exc:
        return False, "could not run %s --help: %s: %s" % (MOCK_PATH.as_posix(), type(exc).__name__, exc)
    output = ((proc.stdout or "") + "\n" + (proc.stderr or "")).lower()
    if proc.returncode != 0:
        tail = ((proc.stderr or proc.stdout or "").strip().splitlines() or ["no output"])[-1]
        return False, "%s --help exited %s: %s" % (MOCK_PATH.as_posix(), proc.returncode, tail)
    if "flipper" not in output and "usage" not in output:
        return False, "%s --help printed no usage text" % MOCK_PATH.as_posix()
    return True, "%s --help exits 0" % MOCK_PATH.as_posix()


def chk_mock_import(ctx: _Context):
    data, error = _probe_part(ctx, "mock")
    if error:
        return False, "%s could not be imported: %s" % (MOCK_PATH.as_posix(), error)
    callables = data.get("callables") if isinstance(data, dict) else None
    if not callables:
        return False, "%s imports but exposes no public callables" % MOCK_PATH.as_posix()
    return True, "imports cleanly; exposes %s" % ", ".join(callables[:8])


def chk_tiles_known(ctx: _Context):
    data, error = _probe_part(ctx, "tiles")
    if error:
        return False, "loki_tiles probe failed: %s" % error
    known = [str(item) for item in (data.get("known_ids") or [])]
    if FLIPPER_TILE_ID in known:
        return True, 'KNOWN_TILE_IDS includes "%s"' % FLIPPER_TILE_ID
    return False, 'loki_tiles.KNOWN_TILE_IDS has no "%s" (known: %s)' % (
        FLIPPER_TILE_ID, ", ".join(known) or "none",
    )


def chk_tiles_collect(ctx: _Context):
    data, error = _probe_part(ctx, "tiles")
    if error:
        return False, "loki_tiles probe failed: %s" % error
    tile = data.get("tile")
    if not isinstance(tile, dict):
        ids = [str(item) for item in (data.get("tile_ids") or [])]
        return False, 'collect_tiles(...) returned no tile with id "%s" (got: %s)' % (
            FLIPPER_TILE_ID, ", ".join(ids) or "none",
        )
    title = str(tile.get("title") or "")
    lines = tile.get("lines") if isinstance(tile.get("lines"), list) else []
    text = str(tile.get("text") or "")
    if not (title or text or lines):
        return False, 'tile "%s" is empty (no title, text or lines)' % FLIPPER_TILE_ID
    return True, 'collect_tiles(...) yields tile "%s" (%s, %d line(s))' % (
        FLIPPER_TILE_ID, title or text[:24] or "untitled", len(lines),
    )


def chk_ui_state(ctx: _Context):
    data, error = _probe_part(ctx, "ui")
    if error:
        return False, "loki_ui probe failed: %s" % error
    flipper = data.get("flipper")
    if not data.get("has_flipper_key"):
        keys = [str(k) for k in (data.get("state_keys") or [])]
        return False, 'LokiUI.state has no "flipper" key (keys: %s)' % ", ".join(keys[:24])
    if not isinstance(flipper, dict):
        return False, 'LokiUI.state["flipper"] is not a dict (got %s)' % type(flipper).__name__
    return True, 'LokiUI.state["flipper"] present (keys: %s)' % ", ".join(sorted(flipper.keys())[:10])


def _control_summary(flipper, extra):
    """Describe where the action controls live, or return None."""
    if isinstance(flipper, dict):
        for key in ("actions", "buttons", "controls"):
            value = flipper.get(key)
            if isinstance(value, (list, tuple, dict)) and len(value) > 0:
                return 'state["flipper"]["%s"] (%d)' % (key, len(value))
    if isinstance(extra, dict):
        for key in ("flipper_buttons", "flipper_controls", "flipper_actions"):
            value = extra.get(key)
            if isinstance(value, (list, tuple, dict)) and len(value) > 0:
                return 'state["%s"] (%d)' % (key, len(value))
    return None


def chk_ui_controls(ctx: _Context):
    data, error = _probe_part(ctx, "ui")
    if error:
        return False, "loki_ui probe failed: %s" % error
    flipper = data.get("flipper")
    extra = data.get("extra") if isinstance(data.get("extra"), dict) else {}
    where = _control_summary(flipper, extra)
    if where:
        return True, "action controls via %s" % where
    keys = sorted(flipper.keys()) if isinstance(flipper, dict) else []
    return False, 'ui.state["flipper"] exposes no action controls (expected "actions" list or "buttons" map; keys: %s)' % (
        ", ".join(keys) or "none",
    )


def _route_literal(source: str, route: str) -> bool:
    quoted = r"['\"]%s['\"]" % re.escape(route)
    if re.search(quoted, source):
        return True
    startswith = r"startswith\(\s*['\"]%s['\"]" % re.escape(route)
    return re.search(startswith, source) is not None


def chk_web_route_status(ctx: _Context):
    text = ctx.text(WEB_PATH)
    if text is None:
        return False, "missing file: %s" % WEB_PATH.as_posix()
    if _route_literal(text, WEB_ROUTE_STATUS):
        return True, "route %s present" % WEB_ROUTE_STATUS
    return False, "%s has no %s route" % (WEB_PATH.as_posix(), WEB_ROUTE_STATUS)


def chk_web_route_action(ctx: _Context):
    text = ctx.text(WEB_PATH)
    if text is None:
        return False, "missing file: %s" % WEB_PATH.as_posix()
    if _route_literal(text, WEB_ROUTE_ACTION):
        return True, "route %s present" % WEB_ROUTE_ACTION
    if re.search(r"startswith\(\s*['\"]/api/flipper/['\"]\s*\)", text) and re.search(r"['\"]action['\"]", text):
        return True, "route %s handled via /api/flipper/ prefix" % WEB_ROUTE_ACTION
    return False, "%s has no %s route" % (WEB_PATH.as_posix(), WEB_ROUTE_ACTION)


def chk_web_status(ctx: _Context):
    data, error = _probe_part(ctx, "web")
    if error:
        return False, "web_ui probe failed: %s" % error
    if not data.get("has_flipper"):
        return False, '_status_snapshot() (served by /api/status) has no "flipper" key (keys: %s)' % (
            ", ".join(str(k) for k in (data.get("keys") or [])[:24]),
        )
    if not isinstance(data.get("flipper"), dict):
        return False, '_status_snapshot()["flipper"] is not a dict'
    return True, "/api/status snapshot carries the flipper block"


def chk_brain_terms(ctx: _Context):
    data, error = _probe_part(ctx, "brain")
    if error:
        return False, "a2c_brain probe failed: %s" % error
    terms = [str(t) for t in (data.get("terms") or [])]
    missing = [name for name in BRAIN_TERMS if name not in terms]
    if missing:
        return False, "REWARD_TERMS missing %s (has: %s)" % (", ".join(missing), ", ".join(terms))
    return True, "REWARD_TERMS includes flipper + curiosity"


def chk_brain_weights(ctx: _Context):
    data, error = _probe_part(ctx, "brain")
    if error:
        return False, "a2c_brain probe failed: %s" % error
    keys = [str(k) for k in (data.get("weight_keys") or [])]
    found = {}
    for needle in BRAIN_CONFIG_NEEDLES:
        found[needle] = [key for key in keys if needle in key.lower()]
    missing = [needle for needle in BRAIN_CONFIG_NEEDLES if not found[needle]]
    if missing:
        return False, "DEFAULT_REWARD_WEIGHTS has no key matching %s (weights: %s)" % (
            ", ".join(missing), ", ".join(keys),
        )
    parts = ["%s: %s" % (needle, ", ".join(found[needle])) for needle in BRAIN_CONFIG_NEEDLES]
    return True, "reward weights present (%s)" % "; ".join(parts)


def chk_brain_source(ctx: _Context):
    text = ctx.text(BRAIN_PATH)
    if text is None:
        return False, "missing file: %s" % BRAIN_PATH.as_posix()
    segment = _function_source(text, "_reward_terms")
    if segment is None:
        return False, "%s has no _reward_terms() function" % BRAIN_PATH.as_posix()
    missing = [name for name in BRAIN_TERMS if ('"%s"' % name) not in segment and ("'%s'" % name) not in segment]
    if missing:
        return False, "_reward_terms() never touches the %s term(s)" % ", ".join(missing)
    return True, "_reward_terms() assigns the flipper and curiosity terms"


def chk_brain_config(ctx: _Context):
    table, error = ctx.a2c_brain_config()
    if error:
        return False, error
    found = {}
    for needle in BRAIN_CONFIG_NEEDLES:
        found[needle] = [str(key) for key in table if needle in str(key).lower()]
    missing = [needle for needle in BRAIN_CONFIG_NEEDLES if not found[needle]]
    if missing:
        return False, "[plugins.a2c_brain] in config.example.toml has no key matching %s" % ", ".join(missing)
    wanted = sorted({key for keys in found.values() for key in keys})
    data, probe_error = _probe_part(ctx, "brain")
    if probe_error:
        return False, "cannot verify the plugin reads %s: %s" % (", ".join(wanted), probe_error)
    has_attr = data.get("has_attr") if isinstance(data.get("has_attr"), dict) else {}
    unknown = [key for key in wanted if not has_attr.get(key)]
    if unknown:
        return False, "[plugins.a2c_brain] key(s) not read by the plugin: %s" % ", ".join(unknown)
    return True, "config.example.toml [plugins.a2c_brain] keys present and read: %s" % ", ".join(wanted)


def _replay_callables(ctx: _Context):
    data, error = _probe_part(ctx, "replay")
    if error:
        return None, "%s: %s" % (REPLAY_PATH.as_posix(), error)
    names = [str(name) for name in (data.get("callables") or [])]
    return names, None


def chk_replay_module(ctx: _Context):
    names, error = _replay_callables(ctx)
    if error:
        return False, error
    if not names:
        return False, "%s imports but exposes no public callables" % REPLAY_PATH.as_posix()
    return True, "%s imports cleanly; %d public callable(s)" % (REPLAY_PATH.as_posix(), len(names))


def _replay_attr(name: str) -> str:
    """Attribute part of a callable name: Class.method -> method, func -> func."""
    return str(name).rsplit(".", 1)[-1].lower()


def _replay_matches(ctx: _Context, needles, label):
    names, error = _replay_callables(ctx)
    if error:
        return False, error
    lowered = [(name, _replay_attr(name)) for name in names]
    hits = [name for name, low in lowered if any(needle in low for needle in needles)]
    if hits:
        return True, "%s helpers: %s" % (label, ", ".join(hits[:6]))
    return False, "%s exposes no %s helper (public callables: %s)" % (
        REPLAY_PATH.as_posix(), label, ", ".join(names) or "none",
    )


def chk_replay_record(ctx: _Context):
    return _replay_matches(ctx, ("record",), "record")


def chk_replay_replay(ctx: _Context):
    return _replay_matches(ctx, ("replay", "sample", "priorit"), "replay")


def chk_replay_checkpoint(ctx: _Context):
    names, error = _replay_callables(ctx)
    if error:
        return False, error
    hits = [
        name for name in names
        if "checkpoint" in _replay_attr(name) or ("best" in _replay_attr(name) and "brain" in _replay_attr(name))
    ]
    if hits:
        return True, "checkpoint helpers: %s" % ", ".join(hits[:6])
    return False, "%s exposes no checkpoint helper (public callables: %s)" % (
        REPLAY_PATH.as_posix(), ", ".join(names) or "none",
    )


def chk_docs_flipper(ctx: _Context):
    text = ctx.text(DOCS_FLIPPER)
    if text is None:
        return False, "missing file: %s" % DOCS_FLIPPER.as_posix()
    if len(text.strip()) < 400:
        return False, "%s is too short (%d chars) to be a connect/use guide" % (DOCS_FLIPPER.as_posix(), len(text.strip()))
    low = text.lower()
    connect = [word for word in ("usb", "uart", "serial", "gpio", "wire", "cable", "bluetooth", "adb") if word in low]
    if not connect:
        return False, "%s never says how to connect the Flipper (expected usb/uart/serial/gpio wiring)" % DOCS_FLIPPER.as_posix()
    return True, "%s present (%d chars; connect terms: %s)" % (
        DOCS_FLIPPER.as_posix(), len(text.strip()), ", ".join(connect[:4]),
    )


def chk_docs_refs(ctx: _Context):
    text = ctx.text(DOCS_FLIPPER)
    if text is None:
        return False, "missing file: %s" % DOCS_FLIPPER.as_posix()
    needles = ("build_fap.sh", "flipper_mock.py", "flipper.py", "/api/flipper")
    missing = [needle for needle in needles if needle not in text]
    if missing:
        return False, "%s does not mention: %s" % (DOCS_FLIPPER.as_posix(), ", ".join(missing))
    return True, "%s names the build script, mock, plugin and /api/flipper" % DOCS_FLIPPER.as_posix()


def broken_flipper_links(ctx: _Context):
    """Relative links in docs/FLIPPER.md that do not resolve (None when the file is missing)."""
    text = ctx.text(DOCS_FLIPPER)
    if text is None:
        return None
    return sorted({
        target for target in _markdown_links(text)
        if not _resolve_markdown_target(ctx.root, DOCS_FLIPPER, target)
    })


def chk_docs_links(ctx: _Context):
    broken = broken_flipper_links(ctx)
    if broken is None:
        return False, "missing file: %s" % DOCS_FLIPPER.as_posix()
    if broken:
        return False, "%s has broken relative link(s): %s" % (DOCS_FLIPPER.as_posix(), ", ".join(broken[:6]))
    return True, "%s relative links resolve" % DOCS_FLIPPER.as_posix()


def chk_docs_readme_link(ctx: _Context):
    text = ctx.text(README_PATH)
    if text is None:
        return False, "missing file: %s" % README_PATH.as_posix()
    if "FLIPPER.md" not in text:
        return False, "%s does not link docs/FLIPPER.md" % README_PATH.as_posix()
    return True, "README.md links docs/FLIPPER.md"


def chk_docs_setup_link(ctx: _Context):
    text = ctx.text(DOCS_SETUP)
    if text is None:
        return False, "missing file: %s" % DOCS_SETUP.as_posix()
    if "FLIPPER.md" not in text:
        return False, "%s does not link docs/FLIPPER.md" % DOCS_SETUP.as_posix()
    return True, "docs/SETUP.md links docs/FLIPPER.md"


def chk_docs_inventory(ctx: _Context):
    text = ctx.text(DOCS_INVENTORY)
    if text is None:
        return False, "missing file: %s" % DOCS_INVENTORY.as_posix()
    if "restor" not in text.lower():
        return False, "%s never mentions restored assets" % DOCS_INVENTORY.as_posix()
    if "flipper_uart" not in text:
        return False, "%s does not list the restored flipper_uart.c / flipper_uart.h" % DOCS_INVENTORY.as_posix()
    tick = chr(96)
    spans = {match.group(1).strip() for match in re.finditer(tick + r"([^" + tick + r"\n]+)" + tick, text)}
    existing = sorted(
        token for token in spans
        if token and (ctx.root / token.lstrip("./")).exists() and (ctx.root / token.lstrip("./")).is_file()
    )
    if len(existing) < 2:
        return False, "%s lists fewer than two existing asset paths (found: %s)" % (
            DOCS_INVENTORY.as_posix(), ", ".join(existing) or "none",
        )
    return True, "%s lists restored assets: %s" % (DOCS_INVENTORY.as_posix(), ", ".join(existing[:6]))


# ---------------------------------------------------------------------------
# Roster checks (16th engine: h4x_tools)


def _engine_manifest_ids(ctx: _Context):
    """Return (ids, error) parsed from tools/engine_ids.txt."""
    text = ctx.text(ENGINE_MANIFEST)
    if text is None:
        return None, "missing file: tools/engine_ids.txt"
    ids = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        first = stripped.split("\t", 1)[0] if "\t" in stripped else stripped.split()[0]
        first = first.strip()
        if first:
            ids.append(first)
    if not ids:
        return None, "tools/engine_ids.txt lists no engine ids"
    return ids, None


def chk_roster_registry_sync(ctx: _Context):
    data, error = _probe_part(ctx, "registry")
    if error:
        return False, "capture_engines probe failed: %s" % error
    live = [str(name) for name in (data.get("engine_ids") or []) if str(name)]
    if not live:
        return False, "plugins/capture_engines.py ENGINES is empty or has no names"
    manifest, manifest_error = _engine_manifest_ids(ctx)
    if manifest_error:
        return False, manifest_error
    live_set = set(live)
    manifest_set = set(manifest)
    if len(live) != len(manifest) or live_set != manifest_set:
        missing = sorted(live_set - manifest_set)
        extra = sorted(manifest_set - live_set)
        detail = []
        if missing:
            detail.append("missing from tools/engine_ids.txt: " + ", ".join(missing))
        if extra:
            detail.append("not in ENGINES: " + ", ".join(extra))
        if not detail:
            detail.append("duplicate engine ids")
        return False, (
            "engine registry has %d engine(s) but tools/engine_ids.txt lists %d (%s) - "
            "run python tools/engine_ids.py --write" % (len(live), len(manifest), "; ".join(detail))
        )
    shown = ", ".join(live[:5]) + (" ..." if len(live) > 5 else "")
    return True, "engine registry has %d engines in sync with tools/engine_ids.txt (%s)" % (len(live), shown)


def chk_roster_h4x_tools(ctx: _Context):
    have_plugin = ctx.path(H4X_PLUGIN_PATH).is_file()
    have_docs = ctx.path(H4X_DOCS_PATH).is_file()
    data, error = _probe_part(ctx, "registry")
    in_registry = False
    count = 0
    if error is None and isinstance(data, dict):
        ids = [str(name) for name in (data.get("engine_ids") or [])]
        count = len(ids)
        in_registry = H4X_ENGINE_ID in ids
    if not (have_plugin or have_docs or in_registry):
        return True, "h4x_tools roster entry not in this checkout yet (optional 16th engine; checked once it lands)"
    missing = []
    if not have_plugin:
        missing.append(H4X_PLUGIN_PATH.as_posix())
    if not have_docs:
        missing.append(H4X_DOCS_PATH.as_posix())
    if missing:
        return False, "h4x_tools roster entry is incomplete - missing: " + ", ".join(missing)
    plugin_text = ctx.text(H4X_PLUGIN_PATH) or ""
    if not plugin_text.strip():
        return False, "%s is empty" % H4X_PLUGIN_PATH.as_posix()
    try:
        compile(plugin_text, H4X_PLUGIN_PATH.as_posix(), "exec")
    except SyntaxError as exc:
        return False, "%s does not compile: %s" % (H4X_PLUGIN_PATH.as_posix(), exc)
    docs_text = (ctx.text(H4X_DOCS_PATH) or "").strip()
    if len(docs_text) < 40:
        return False, "%s is too short (%d chars) to document the H4X-Tools engine" % (
            H4X_DOCS_PATH.as_posix(), len(docs_text),
        )
    if error is not None:
        return True, "%s (compiles) + %s present (engine registry probe unavailable: %s)" % (
            H4X_PLUGIN_PATH.as_posix(), H4X_DOCS_PATH.as_posix(), error,
        )
    if not in_registry:
        return False, "%s + %s are present but engine id %r is not in plugins/capture_engines.py ENGINES / tools/engine_ids.txt" % (
            H4X_PLUGIN_PATH.as_posix(), H4X_DOCS_PATH.as_posix(), H4X_ENGINE_ID,
        )
    return True, "%s (compiles) + %s present; %r is registered (%d engines)" % (
        H4X_PLUGIN_PATH.as_posix(), H4X_DOCS_PATH.as_posix(), H4X_ENGINE_ID, count,
    )


# ---------------------------------------------------------------------------
# Release checks


def _walk_files(root: Path):
    """Every file under *root* except tool caches and .git."""
    files = []
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_WALK_DIRS)
        for name in sorted(filenames):
            files.append(Path(dirpath) / name)
    return files


def _release_paths(root: Path):
    """Paths of the release tree: git candidates, or every file outside git."""
    root = Path(root)
    git = shutil.which("git")
    if git and (root / ".git").exists():
        try:
            proc = subprocess.run(
                [git, "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                capture_output=True,
                timeout=30,
            )
        except Exception:
            proc = None
        if proc is not None and proc.returncode == 0:
            rels = set()
            for chunk in proc.stdout.split(b"\0"):
                if not chunk:
                    continue
                rel = chunk.decode("utf-8", errors="replace")
                if (root / rel).is_file():
                    rels.add(rel)
            return sorted(rels)
    rels = []
    for path in _walk_files(root):
        try:
            rels.append(path.relative_to(root).as_posix())
        except ValueError:
            continue
    return sorted(rels)


def _forbidden_release_file(rel: str) -> str:
    name = rel.rsplit("/", 1)[-1]
    low = name.lower()
    if low == "config.toml":
        return "config.toml"
    if low.endswith(CAPTURE_SUFFIXES):
        return "capture/potfile"
    if low in STATE_JSON_NAMES or low.endswith(STATE_JSON_SUFFIXES):
        return "state json"
    return ""


def chk_release_no_legacy_refs(ctx: _Context):
    hits = []
    allowed = 0
    for path in _walk_files(ctx.root):
        try:
            if path.stat().st_size == 0 or path.stat().st_size > 4_000_000:
                continue
            raw = path.read_bytes()
        except OSError:
            continue
        if b"\0" in raw[:4096]:
            continue
        text = raw.decode("utf-8", errors="replace")
        if not LEGACY_REF_RE.search(text):
            continue
        rel = path.relative_to(ctx.root).as_posix()
        lines = text.splitlines()
        for index, line in enumerate(lines):
            if not LEGACY_REF_RE.search(line):
                continue
            window = "\n".join(lines[max(0, index - 2): index + 1])
            if NEGATIVE_REF_RE.search(window):
                allowed += 1
                continue
            hits.append("%s:%d: %s" % (rel, index + 1, line.strip()[:90]))
    if hits:
        preview = "; ".join(hits[:6])
        if len(hits) > 6:
            preview += " (+%d more)" % (len(hits) - 6)
        return False, "%d functional %s/%s reference(s) outside negative assertions: %s" % (
            len(hits), LEGACY_TOOL_NAME, LEGACY_KEY_NAME, preview,
        )
    return True, "no functional %s/%s references outside negative assertions (%d negative-assertion mention(s))" % (
        LEGACY_TOOL_NAME, LEGACY_KEY_NAME, allowed,
    )


def _enginespec_call(source: str, name: str):
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "EngineSpec"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == name
        ):
            return node
    return None


def _call_keyword(node, key: str):
    for keyword in node.keywords:
        if keyword.arg == key:
            return keyword.value
    return None


def chk_release_mimikatz_boot(ctx: _Context):
    text = ctx.text(CAPTURE_PATH)
    if text is None:
        return False, "missing file: %s" % CAPTURE_PATH.as_posix()
    problems = []
    spec = _enginespec_call(text, "mimikatz")
    if spec is None:
        problems.append('no EngineSpec("mimikatz", ...) call')
    else:
        mode_node = _call_keyword(spec, "mode")
        if mode_node is None and len(spec.args) >= 4:
            mode_node = spec.args[3]
        mode = mode_node.value if isinstance(mode_node, ast.Constant) else ""
        discover_node = _call_keyword(spec, "discover")
        discover_name = discover_node.id if isinstance(discover_node, ast.Name) else ""
        if discover_name != "mimikatz_clone_binary":
            problems.append("mimikatz EngineSpec lacks discover=mimikatz_clone_binary")
        if mode != "periodic":
            problems.append("mimikatz EngineSpec mode is %r, expected periodic" % (mode,))
    names = _py_names(text)
    for fn_name in ("mimikatz_clone_binary", "mimikatz_clone_roots", "find_mimikatz_clone"):
        if fn_name not in names:
            problems.append("missing function %s()" % fn_name)
    resolve_src = _function_source(text, "_resolve_binary") or ""
    if not re.search(r"spec\.discover\(\s*cfg\s*\)", resolve_src):
        problems.append("_resolve_binary() does not call spec.discover(cfg)")
    auto_src = _function_source(text, "_auto_start") or ""
    if "auto_start" not in auto_src or "True" not in auto_src:
        problems.append("_auto_start() does not default auto_start to True")
    start_src = _function_source(text, "start") or ""
    if "self._resolve_binary(" not in start_src or "self._launch(" not in start_src:
        problems.append("supervisor start() does not resolve binaries and launch them")
    on_start_src = _function_source(text, "on_start") or ""
    if not re.search(r"supervisor\.start\(", on_start_src):
        problems.append("plugin on_start() does not call supervisor.start()")
    roots_src = _function_source(text, "mimikatz_clone_roots") or ""
    if "/opt/loki" not in roots_src:
        problems.append("mimikatz_clone_roots() does not search /opt/loki")
    data, error = _probe_part(ctx, "mimikatz")
    if error:
        problems.append("boot probe failed: %s" % error)
    else:
        exe = str(data.get("expected_exe") or "")
        if not data.get("clone_found"):
            problems.append("boot probe: the clone was not discovered")
        if str(data.get("boot_binary_source") or "") != "clone":
            problems.append("boot probe: mimikatz binary source %r (expected clone)" % (data.get("boot_binary_source"),))
        if str(data.get("boot_status") or "") != "running":
            problems.append("boot probe: mimikatz status %r right after start() (expected running)" % (data.get("boot_status"),))
        if int(data.get("launched") or 0) < 1:
            problems.append("boot probe: supervisor.start() launched nothing")
        else:
            cmd = data.get("launched_cmd") if isinstance(data.get("launched_cmd"), list) else []
            head = [str(part) for part in cmd[:2]]
            if exe and exe not in head:
                problems.append("boot probe: launched command %s does not run the clone exe" % head)
    if problems:
        return False, "mimikatz clone boot auto-start has gaps: " + "; ".join(problems)
    return True, "mimikatz clone auto-starts on boot (discover=mimikatz_clone_binary -> supervisor.start() launches it)"


def chk_release_legal_docs(ctx: _Context):
    readme = ctx.text(README_PATH) or ""
    targets = set()
    for target in _markdown_links(readme):
        clean = target.split("#", 1)[0].split("?", 1)[0].strip().lstrip("./")
        targets.add(clean)
    missing, unlinked = [], []
    for rel in LEGAL_DOCS:
        path = ctx.root / rel
        if not path.is_file() or path.stat().st_size == 0:
            missing.append(rel)
            continue
        base = rel.rsplit("/", 1)[-1]
        linked = rel in targets or base in targets or rel in readme
        if not linked:
            unlinked.append(rel)
    if missing or unlinked:
        parts = []
        if missing:
            parts.append("missing: " + ", ".join(missing))
        if unlinked:
            parts.append("not linked from README.md: " + ", ".join(unlinked))
        return False, "; ".join(parts)
    return True, "legal docs present and linked from README.md: " + ", ".join(LEGAL_DOCS)


def chk_release_game_only(ctx: _Context):
    text = ctx.text(SETUP_TOOL_PATH)
    if text is None:
        return False, "missing file: %s" % SETUP_TOOL_PATH.as_posix()
    match = re.search(r"--game[-_ ]?only\b|\bgame[-_ ]only\b|\bgame_only\b|--game\b", text, re.I)
    if match:
        return True, "game-only install mode present (%s)" % match.group(0)
    if re.search(r"""['"]id['"]\s*:\s*['"]game['"]|Step\(\s*['"]game['"]|STEPS[^\n]*['"]game['"]""", text, re.I):
        return True, "game-only install mode present (game step in STEPS)"
    return False, "%s has no game-only install mode (expected a --game-only flag or a game step)" % SETUP_TOOL_PATH.as_posix()


def chk_release_clean_tree(ctx: _Context):
    found = []
    for rel in _release_paths(ctx.root):
        kind = _forbidden_release_file(rel)
        if kind:
            found.append("%s (%s)" % (rel, kind))
    if found:
        return False, "release tree still carries %d forbidden file(s): %s" % (
            len(found), ", ".join(found[:8]) + (" (+%d more)" % (len(found) - 8) if len(found) > 8 else ""),
        )
    return True, "release tree has no config.toml, *.pcap, *.potfile or state json files"


def _load_repo_audit(ctx: _Context):
    """Import tools/repo_audit.py from the checkout under test."""
    path = ctx.path(REPO_AUDIT_PATH)
    if not path.is_file():
        return None, "missing file: tools/repo_audit.py (needed for the release hygiene rules)"
    try:
        spec = importlib.util.spec_from_file_location("loki_check_repo_audit", str(path))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception as exc:
        return None, "tools/repo_audit.py could not be imported: %s: %s" % (type(exc).__name__, exc)
    if not callable(getattr(module, "audit_tree", None)):
        return None, "tools/repo_audit.py has no audit_tree()"
    return module, None


def chk_release_hygiene_and_rebuild(ctx: _Context):
    problems = []
    audit_bits = "repo_audit: 0 secret, 0 state, 0 config"
    module, error = _load_repo_audit(ctx)
    if error:
        problems.append(error)
    else:
        try:
            report = module.audit_tree(str(ctx.root))
        except Exception as exc:
            report = None
            problems.append("repo_audit.audit_tree failed: %s: %s" % (type(exc).__name__, exc))
        if isinstance(report, dict):
            counts = report.get("counts") if isinstance(report.get("counts"), dict) else {}
            findings = report.get("findings") if isinstance(report.get("findings"), list) else []
            bad = [
                item for item in findings
                if isinstance(item, dict) and item.get("kind") in ("secret", "state", "config")
            ]
            for kind in ("secret", "state", "config"):
                value = counts.get(kind)
                if isinstance(value, int) and value > 0 and not any(item.get("kind") == kind for item in bad):
                    problems.append("repo_audit %s finding(s) in the release set: %d" % (kind, value))
            if bad:
                shown = []
                for item in bad[:6]:
                    where = str(item.get("path") or "?")
                    if item.get("line"):
                        where = "%s:%s" % (where, item.get("line"))
                    shown.append("%s [%s %s]" % (where, item.get("kind"), item.get("rule") or ""))
                problems.append(
                    "release set carries %d key/state/config finding(s) from repo_audit rules: %s" % (
                        len(bad), "; ".join(shown) + (" ..." if len(bad) > 6 else ""),
                    )
                )
            elif report.get("ok") is False and not any(k in counts for k in ("secret", "state", "config")):
                problems.append("repo_audit reports the release set is not clean")
            provenance = counts.get("provenance")
            if isinstance(provenance, int) and provenance > 0:
                audit_bits += " (%d provenance noted separately)" % provenance
    forbidden = [
        rel for rel in _release_paths(ctx.root)
        if rel.rsplit("/", 1)[-1] in ("config.toml", "config.local.toml")
    ]
    if forbidden:
        problems.append("release set carries key-holding config file(s): " + ", ".join(sorted(forbidden)[:4]))
    rebuild = ctx.text(REBUILD_DOC)
    terms = []
    if rebuild is None:
        problems.append("missing file: docs/REBUILD.md (rebuild guide naming the setup commands)")
    else:
        stripped = rebuild.strip()
        low = rebuild.lower()
        terms = [term for term in REBUILD_COMMAND_TERMS if term in low]
        if len(stripped) < 200:
            problems.append("docs/REBUILD.md is too short (%d chars) to describe the rebuild command chain" % len(stripped))
        if "loki-setup" not in low and "loki_setup.py" not in low:
            problems.append("docs/REBUILD.md never names ./loki-setup (the setup command)")
        if len(terms) < 2:
            problems.append(
                "docs/REBUILD.md names fewer than two setup steps "
                "(expected e.g. --game-only, loki-setup tools, badusb, krawl, config.example.toml)"
            )
    if problems:
        return False, "; ".join(problems)
    return True, "%s; no config.toml/config.local.toml in the release set; docs/REBUILD.md names the setup commands (%s)" % (
        audit_bits, ", ".join(terms[:6]),
    )


# ---------------------------------------------------------------------------
# Registry + runner


CHECKS = (
    ("assets.flipper_uart", "assets", chk_assets_uart),
    ("fap.application_fam", "fap", chk_fap_fam),
    ("fap.c_source", "fap", chk_fap_source),
    ("fap.protocol_strings", "fap", chk_fap_protocol),
    ("build.script_exists", "build", chk_build_exists),
    ("build.script_executable", "build", chk_build_executable),
    ("build.script_syntax", "build", chk_build_syntax),
    ("build.script_targets_fap", "build", chk_build_targets),
    ("plugin.exists", "plugin", chk_plugin_exists),
    ("plugin.lib_flipper_action", "plugin", chk_plugin_lib_action),
    ("plugin.flipper_action", "plugin", chk_plugin_action),
    ("plugin.shared_state_flipper", "plugin", chk_plugin_shared_flipper),
    ("plugin.shared_state_flipper_action", "plugin", chk_plugin_shared_action),
    ("plugin.shared_state_queue", "plugin", chk_plugin_shared_queue),
    ("mock.exists", "mock", chk_mock_exists),
    ("mock.help", "mock", chk_mock_help),
    ("mock.importable", "mock", chk_mock_import),
    ("tiles.known_id", "tiles", chk_tiles_known),
    ("tiles.collect", "tiles", chk_tiles_collect),
    ("ui.state_flipper", "ui", chk_ui_state),
    ("ui.action_controls", "ui", chk_ui_controls),
    ("web.route_status", "web", chk_web_route_status),
    ("web.route_action", "web", chk_web_route_action),
    ("web.status_passthrough", "web", chk_web_status),
    ("brain.reward_terms", "brain", chk_brain_terms),
    ("brain.weight_keys", "brain", chk_brain_weights),
    ("brain.reward_source", "brain", chk_brain_source),
    ("brain.config_keys", "brain", chk_brain_config),
    ("replay.module", "replay", chk_replay_module),
    ("replay.record", "replay", chk_replay_record),
    ("replay.replay", "replay", chk_replay_replay),
    ("replay.checkpoint", "replay", chk_replay_checkpoint),
    ("docs.flipper_md", "docs", chk_docs_flipper),
    ("docs.flipper_md_refs", "docs", chk_docs_refs),
    ("docs.flipper_md_links", "docs", chk_docs_links),
    ("docs.readme_link", "docs", chk_docs_readme_link),
    ("docs.setup_link", "docs", chk_docs_setup_link),
    ("docs.inventory", "docs", chk_docs_inventory),
    ("roster.engine_registry_sync", "roster", chk_roster_registry_sync),
    ("roster.h4x_tools", "roster", chk_roster_h4x_tools),
    ("release.no_legacy_engine_refs", "release", chk_release_no_legacy_refs),
    ("release.mimikatz_clone_boot", "release", chk_release_mimikatz_boot),
    ("release.legal_docs", "release", chk_release_legal_docs),
    ("release.game_only_setup", "release", chk_release_game_only),
    ("release.clean_tree", "release", chk_release_clean_tree),
    ("release.hygiene_and_rebuild", "release", chk_release_hygiene_and_rebuild),
)

CHECK_IDS = tuple(item[0] for item in CHECKS)


def select_checks(only=None):
    """Filter CHECKS by comma-separated area names, check ids or id prefixes."""
    if not only:
        return list(CHECKS)
    selectors = [part.strip() for part in str(only).split(",") if part.strip()]
    if not selectors:
        return list(CHECKS)
    selected = []
    for check_id, area, func in CHECKS:
        for selector in selectors:
            if selector == area or selector == check_id or check_id.startswith(selector):
                selected.append((check_id, area, func))
                break
    return selected


def unknown_selectors(only):
    """Return selectors that match no area and no check id."""
    if not only:
        return []
    bad = []
    for selector in [part.strip() for part in str(only).split(",") if part.strip()]:
        if selector in AREAS:
            continue
        if any(check_id == selector or check_id.startswith(selector) for check_id in CHECK_IDS):
            continue
        bad.append(selector)
    return bad


def run_checks(root=REPO_ROOT, only=None):
    """Run the selected checks against *root* and return the report dict."""
    root_path = Path(root)
    ctx = _Context(root_path)
    selected = select_checks(only)
    results = []
    for check_id, area, func in selected:
        try:
            ok, message = func(ctx)
        except Exception as exc:  # a broken check is a failed check, not a crash
            ok, message = False, "check error: %s: %s" % (type(exc).__name__, exc)
        results.append({
            "id": check_id,
            "area": area,
            "ok": bool(ok),
            "message": str(message),
        })
    total = len(results)
    passed = sum(1 for item in results if item["ok"])
    failed = total - passed
    areas = {}
    for item in results:
        bucket = areas.setdefault(item["area"], {"total": 0, "passed": 0, "failed": 0})
        bucket["total"] += 1
        bucket["passed" if item["ok"] else "failed"] += 1
    failed_ids = [item["id"] for item in results if not item["ok"]]
    if failed == 0:
        summary = "flipper check: OK - %d/%d checks passed" % (passed, total)
    else:
        preview = ", ".join(failed_ids[:6]) + (" ..." if len(failed_ids) > 6 else "")
        summary = "flipper check: FAIL - %d of %d checks failed (%s)" % (failed, total, preview)
    return {
        "version": VERSION,
        "root": str(root_path),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "ok": failed == 0,
        "total": total,
        "passed": passed,
        "failed": failed,
        "areas": areas,
        "checks": results,
        "failed_ids": failed_ids,
        "summary": summary,
    }


def format_text(report, quiet=False):
    lines = []
    if not quiet:
        for item in report["checks"]:
            lines.append("[%s] %s: %s" % ("PASS" if item["ok"] else "FAIL", item["id"], item["message"]))
    lines.append(report["summary"])
    return "\n".join(lines)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="check_flipper.py",
        description="Static contract check for Loki's Flipper Zero support (FAP, bridge, mock, UI, web, brain, replay, docs) and release gates (legacy engine refs, mimikatz clone boot, legal docs, game-only setup, clean tree).",
        epilog="Exit codes: 0 every check passed, 1 one or more checks failed, 2 usage error.",
    )
    parser.add_argument("--root", metavar="DIR", default=None, help="checkout to check (default: this repo)")
    parser.add_argument("--json", action="store_true", help="print the full report as JSON")
    parser.add_argument("-q", "--quiet", action="store_true", help="one summary line only")
    parser.add_argument("--only", metavar="LIST", help="comma-separated areas or check ids (e.g. fap,build,plugin)")
    parser.add_argument("--list-checks", action="store_true", help="print every check id and exit")
    parser.add_argument("--version", action="version", version="check_flipper %s" % VERSION)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.list_checks:
        for check_id, area, _func in CHECKS:
            print("%-34s %s" % (check_id, area))
        return 0
    root = Path(args.root) if args.root else REPO_ROOT
    if not root.is_dir():
        parser.error("--root is not a directory: %s" % args.root)
    if args.only:
        bad = unknown_selectors(args.only)
        if bad:
            parser.error("--only matches no area or check id: %s" % ", ".join(bad))
        if not select_checks(args.only):
            parser.error("--only matched no checks: %s" % args.only)
    try:
        report = run_checks(root, only=args.only)
    except Exception as exc:  # pragma: no cover - run_checks already catches per check
        print("flipper check: ERROR - %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(format_text(report, quiet=args.quiet))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
