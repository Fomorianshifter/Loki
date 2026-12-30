#!/usr/bin/env python3
"""Boot-time preflight for every Loki capture engine and radio.

Run by the systemd unit (ExecStartPre) on every start, or by hand:

    python3 tools/preflight.py            # one line per engine + checks
    python3 tools/preflight.py --json     # full JSON report on stdout
    python3 tools/preflight.py --quiet    # summary line only

Every engine from plugins/capture_engines.py is checked with shutil.which
(the same lookup as "command -v"). Missing tools are recorded together with
the fallback that keeps working, the JSON report is written to
~/.local/share/loki/preflight.json (override: --report, LOKI_PREFLIGHT_REPORT
or LOKI_STATE_DIR) and the exit code stays 0 even when tools are absent.
--strict turns missing / unconfigured engines into exit code 1 for CI.

The report also covers the Wi-Fi monitor interface, gpsd reachability and
the ESP32 Marauder serial port so "why is the panel empty?" has one answer.
"""

from __future__ import annotations

import argparse
import glob
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "config.toml"
REPORT_VERSION = 1

# Engine registry mirror. plugins/capture_engines.py is the source of truth
# when it imports; this table keeps preflight working without it (and carries
# the fallback text every absent tool is recorded with).
ENGINE_TABLE = (
    {
        "name": "bettercap",
        "mode": "daemon",
        "binaries": ("bettercap",),
        "install": "apt install bettercap",
        "fallback": "hcxdumptool + kismet still capture; install bettercap with apt",
    },
    {
        "name": "hcxdumptool",
        "mode": "daemon",
        "binaries": ("hcxdumptool",),
        "install": "apt install hcxdumptool",
        "fallback": "bettercap still captures handshakes; install hcxdumptool with apt",
    },
    {
        "name": "kismet",
        "mode": "daemon",
        "binaries": ("kismet",),
        "install": "apt install kismet",
        "fallback": "bettercap + hcxdumptool capture instead; install kismet with apt",
    },
    {
        "name": "wifite",
        "mode": "daemon",
        "binaries": ("wifite", "wifite2"),
        "install": "git clone wifite2 to /opt/wifite2 or apt install wifite",
        "fallback": "airgeddon covers the attack menu; provision_engines.sh clones wifite2",
    },
    {
        "name": "airgeddon",
        "mode": "daemon",
        "binaries": ("airgeddon", "airgeddon.sh"),
        "install": "git clone airgeddon to /opt/airgeddon",
        "fallback": "wifite covers the attack menu; provision_engines.sh clones airgeddon",
    },
    {
        "name": "marauder",
        "mode": "daemon",
        "binaries": ("marauder",),
        "install": "flash ESP32 Marauder firmware on the Flipper devboard (/dev/ttyUSB0)",
        "fallback": "marauder idles until an ESP32 is on the serial port; Wi-Fi engines still run",
    },
    {
        "name": "gps",
        "mode": "daemon",
        "binaries": ("gpspipe",),
        "install": "apt install gpsd gpsd-clients",
        "fallback": "webgpsmap still renders captures without a GPS fix; install gpsd gpsd-clients",
    },
    {
        "name": "hcxtools",
        "mode": "periodic",
        "binaries": ("hcxpcapngtool",),
        "install": "apt install hcxtools",
        "fallback": "captures stay as .pcapng; install hcxtools with apt",
    },
    {
        "name": "hashcat",
        "mode": "periodic",
        "binaries": ("hashcat",),
        "install": "apt install hashcat",
        "fallback": "captures stay queued, no local cracking until hashcat is installed",
    },
    {
        "name": "wpa_sec",
        "mode": "helper",
        "binaries": (),
        "install": "built-in helper (needs requests + api_key)",
        "fallback": "set [plugins.capture_engines.engines.wpa_sec] api_key or LOKI_WPA_SEC_API_KEY",
    },
    {
        "name": "onlinehashcrack",
        "mode": "helper",
        "binaries": (),
        "install": "built-in helper (needs requests + email)",
        "fallback": "set [plugins.capture_engines.engines.onlinehashcrack] email to enable uploads",
    },
    {
        "name": "webgpsmap",
        "mode": "helper",
        "binaries": (),
        "install": "built-in helper (stdlib only)",
        "fallback": "built-in helper: writes captures.json + index.html even with no GPS",
    },
    {
        "name": "wigle",
        "mode": "helper",
        "binaries": (),
        "install": "built-in helper (stdlib only; api_name + api_token enable uploads)",
        "fallback": "built-in helper: exports wigle.csv; upload needs api_name + api_token",
    },
)

# Extra binaries worth listing under "tools" even though no single engine owns them.
EXTRA_TOOLS = (
    "hcxdumptool",
    "hcxpcapngtool",
    "kismet",
    "gpsd",
    "gpspipe",
    "iw",
    "aircrack-ng",
    "airmon-ng",
    "reaver",
    "pixiewps",
)
PYTHON_DEPS = (
    ("qrcode", "qrcode"),
    ("dpkt", "dpkt"),
    ("requests", "requests"),
    ("PIL", "Pillow"),
)


# Config

def default_report_path() -> Path:
    override = os.environ.get("LOKI_PREFLIGHT_REPORT")
    if override:
        return Path(override).expanduser()
    state_dir = os.environ.get("LOKI_STATE_DIR") or "~/.local/share/loki"
    return Path(state_dir).expanduser() / "preflight.json"


def _table(data, *keys):
    node = data
    for key in keys:
        if not isinstance(node, dict):
            return {}
        node = node.get(key)
    return node if isinstance(node, dict) else {}


def load_config(path=None) -> dict:
    """Read the capture-engine knobs from config.toml; tolerate a missing file."""
    cfg_path = Path(path).expanduser() if path else Path(
        os.environ.get("LOKI_CONFIG_PATH") or DEFAULT_CONFIG
    ).expanduser()
    data = {}
    if cfg_path.is_file():
        try:
            import tomllib

            with open(cfg_path, "rb") as handle:
                data = tomllib.load(handle)
        except Exception as exc:  # corrupt toml must never block boot
            print(f"preflight: could not read {cfg_path}: {exc}", file=sys.stderr)
            data = {}
    section = _table(data, "plugins", "capture_engines")
    engines = section.get("engines") if isinstance(section.get("engines"), dict) else {}
    iface = str(section.get("iface") or "wlan1")
    kismet_iface = str(_table(engines, "kismet").get("iface") or iface)
    gpsd_host = str(
        section.get("gpsd_host") or os.environ.get("LOKI_GPSD_HOST") or "127.0.0.1"
    )
    try:
        gpsd_port = int(section.get("gpsd_port") or os.environ.get("LOKI_GPSD_PORT") or 2947)
    except (TypeError, ValueError):
        gpsd_port = 2947
    return {
        "path": str(cfg_path),
        "exists": cfg_path.is_file(),
        "enabled": section.get("enabled", True) is not False,
        "iface": iface,
        "kismet_iface": kismet_iface,
        "gpsd_host": gpsd_host,
        "gpsd_port": gpsd_port,
        "marauder_port": str(_table(engines, "marauder").get("port") or "/dev/ttyUSB0"),
        "wpa_sec_api_key": str(
            _table(engines, "wpa_sec").get("api_key")
            or os.environ.get("LOKI_WPA_SEC_API_KEY")
            or ""
        ),
        "onlinehashcrack_email": str(_table(engines, "onlinehashcrack").get("email") or ""),
        "wigle_api_name": str(_table(engines, "wigle").get("api_name") or ""),
        "wigle_api_token": str(_table(engines, "wigle").get("api_token") or ""),
        "engines": engines,
    }


# Radio checks

def _run_cmd(args, timeout=3.0):
    """Run a short command and return (returncode, combined output)."""
    try:
        proc = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
        return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, str(exc)


def _net_interfaces(sysfs_path) -> list:
    """Interface names present in /sys/class/net (empty when unreadable)."""
    try:
        return sorted(p.name for p in Path(sysfs_path).iterdir())
    except OSError:
        return []


def check_interface(iface, which=shutil.which, run=_run_cmd, sysfs=None) -> dict:
    """Check that <iface> exists and is in monitor mode (via iw)."""
    entry = {
        "name": iface,
        "status": "unknown",
        "detail": "",
        "present": [],
        "fallback": "engines stay idle until the interface is in monitor mode",
    }
    sysfs_path = Path(sysfs) if sysfs is not None else Path("/sys/class/net")
    present = _net_interfaces(sysfs_path)
    entry["present"] = present
    suffix = f"; present: {', '.join(present)}" if present else ""
    iw = which("iw") if which else None
    if iw:
        rc, out = run([iw, "dev", iface, "info"])
        text = out or ""
        if rc == 0:
            if "type monitor" in text:
                entry["status"] = "ok"
                entry["detail"] = f"{iface} is in monitor mode"
            else:
                match = re.search(r"type\s+(\w+)", text)
                mode = match.group(1) if match else "unknown"
                entry["status"] = "not-monitor" if mode != "unknown" else "unknown"
                entry["detail"] = (
                    f"{iface} is {mode}, not monitor; run: sudo ip link set {iface} down"
                    f" && sudo iw dev {iface} set type monitor && sudo ip link set {iface} up"
                )
        elif (sysfs_path / iface).exists():
            entry["status"] = "present"
            entry["detail"] = f"{iface} exists but iw could not read it: {text or 'iw failed'}"
        else:
            entry["status"] = "absent"
            entry["detail"] = f"no {iface} interface ({text or 'iw could not read it'}){suffix}"
    elif (sysfs_path / iface).exists():
        entry["status"] = "present"
        entry["detail"] = f"{iface} exists; iw is not installed so monitor mode is unverified"
    else:
        entry["status"] = "absent"
        entry["detail"] = f"no {iface} interface and iw is not installed{suffix}"
    return entry


def check_gpsd(host, port, connect=socket.create_connection, timeout=0.5) -> dict:
    """Check that gpsd is accepting connections on host:port."""
    entry = {
        "host": host,
        "port": int(port),
        "status": "unreachable",
        "detail": "",
        "fallback": "webgpsmap keeps rendering captures without live GPS",
    }
    try:
        conn = connect((host, int(port)), timeout=timeout)
    except OSError as exc:
        entry["detail"] = f"gpsd not reachable at {host}:{port} ({exc})"
        return entry
    try:
        close = getattr(conn, "close", None)
        if close:
            close()
    except Exception:
        pass
    entry["status"] = "ok"
    entry["detail"] = f"gpsd reachable at {host}:{port}"
    return entry


def check_esp32(port, exists=os.path.exists, globber=glob.glob) -> dict:
    """Check the ESP32 Marauder serial port and any ttyUSB/ttyACM device."""
    entry = {
        "port": port,
        "status": "absent",
        "detail": "",
        "devices": [],
        "fallback": "marauder stays idle; Wi-Fi engines still run",
    }
    if exists(port):
        entry["status"] = "ok"
        entry["devices"] = [port]
        entry["detail"] = f"ESP32 serial port {port} present"
        return entry
    devices = []
    for pattern in ("/dev/ttyUSB*", "/dev/ttyACM*"):
        devices.extend(globber(pattern) or [])
    devices = sorted(set(devices))
    entry["devices"] = devices
    if devices:
        entry["status"] = "ok"
        entry["detail"] = f"{port} absent; serial device(s) found: {', '.join(devices)}"
    else:
        entry["detail"] = f"no ESP32 serial device at {port} (/dev/ttyUSB*, /dev/ttyACM* empty)"
    return entry


# Engines

def plugin_engine_specs(root=None) -> dict:
    """Return {name: EngineSpec} from plugins/capture_engines.py when importable."""
    repo = Path(root) if root else REPO_ROOT
    if not (repo / "plugins" / "capture_engines.py").is_file():
        return {}
    root_str = str(repo)
    added = False
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
        added = True
    try:
        import plugins.capture_engines as capture_engines

        return {spec.name: spec for spec in getattr(capture_engines, "ENGINES", ())}
    except Exception:
        return {}
    finally:
        if added:
            try:
                sys.path.remove(root_str)
            except ValueError:
                pass


def _engine_table() -> list:
    """Merge the static table with the live plugin registry."""
    specs = plugin_engine_specs()
    table = []
    seen = set()
    for meta in ENGINE_TABLE:
        entry = dict(meta)
        spec = specs.get(entry["name"])
        if spec is not None:
            entry["binaries"] = tuple(getattr(spec, "binaries", entry["binaries"]) or ())
            entry["mode"] = str(getattr(spec, "mode", entry["mode"]) or entry["mode"])
            install = str(getattr(spec, "install", "") or "")
            if install:
                entry["install"] = install
            summary = str(getattr(spec, "summary", "") or "")
            if summary:
                entry["summary"] = summary
            fix = str(getattr(spec, "fix_cmd", "") or "")
            if fix:
                entry["fix_cmd"] = fix
        seen.add(entry["name"])
        table.append(entry)
    for name, spec in specs.items():
        if name in seen:
            continue
        mode = str(getattr(spec, "mode", "helper") or "helper")
        install = str(getattr(spec, "install", "") or "")
        entry = {
            "name": name,
            "mode": mode,
            "binaries": tuple(getattr(spec, "binaries", ()) or ()),
            "install": install or "built-in helper",
            "fallback": (
                "built-in helper: no external tool needed"
                if mode == "helper"
                else f"install with: {install or 'see capture_engines.py'}"
            ),
        }
        summary = str(getattr(spec, "summary", "") or "")
        if summary:
            entry["summary"] = summary
        fix = str(getattr(spec, "fix_cmd", "") or "")
        if fix:
            entry["fix_cmd"] = fix
        table.append(entry)
    return table


def python_deps() -> dict:
    deps = {}
    for module, label in PYTHON_DEPS:
        try:
            deps[label] = importlib.util.find_spec(module) is not None
        except (ImportError, ValueError):
            deps[label] = False
    return deps


def check_engines(which, config, esp32, deps, table=None) -> list:
    engines = []
    for meta in (table if table is not None else _engine_table()):
        name = meta["name"]
        entry = {
            "name": name,
            "mode": meta["mode"],
            "status": "ok",
            "binary": "",
            "path": "",
            "install": meta["install"],
            "fallback": meta["fallback"],
            "detail": "",
        }
        if "summary" in meta:
            entry["summary"] = meta["summary"]
        if meta.get("fix_cmd"):
            entry["fix_cmd"] = meta["fix_cmd"]
        eng_cfg = config["engines"].get(name)
        if not config["enabled"] or (
            isinstance(eng_cfg, dict) and eng_cfg.get("enabled") is False
        ):
            entry["status"] = "disabled"
            entry["detail"] = "disabled in config.toml"
            engines.append(entry)
            continue
        binaries = tuple(meta.get("binaries") or ())
        if binaries:
            found = ""
            for candidate in binaries:
                found = (which(candidate) or "") if which else ""
                if found:
                    entry["binary"] = candidate
                    break
            if found:
                entry["path"] = found
                entry["detail"] = found
            elif name == "marauder":
                entry["status"] = "firmware"
                entry["detail"] = esp32.get("detail") or "no ESP32 serial device"
            else:
                entry["status"] = "missing"
                entry["detail"] = meta["fallback"]
        elif name == "wpa_sec":
            if not config["wpa_sec_api_key"]:
                entry["status"] = "unconfigured"
                entry["detail"] = meta["fallback"]
            else:
                entry["detail"] = "api_key set; uploads captures to wpa-sec"
                if not deps.get("requests"):
                    entry["detail"] += " (requests not importable by this interpreter)"
        elif name == "onlinehashcrack":
            if not config["onlinehashcrack_email"]:
                entry["status"] = "unconfigured"
                entry["detail"] = meta["fallback"]
            else:
                entry["detail"] = "email set; uploads captures to onlinehashcrack"
                if not deps.get("requests"):
                    entry["detail"] += " (requests not importable by this interpreter)"
        elif name == "wigle":
            if config["wigle_api_name"] and config["wigle_api_token"]:
                entry["detail"] = "wigle.csv export + API upload enabled"
            else:
                entry["status"] = "ok"
                entry["detail"] = "exports wigle.csv; upload needs api_name + api_token"
        else:
            entry["detail"] = meta["fallback"] or "built-in helper"
        engines.append(entry)
    return engines


# Report

def collect(
    config_path=None,
    which=shutil.which,
    run=_run_cmd,
    connect=socket.create_connection,
    exists=os.path.exists,
    globber=glob.glob,
    sysfs=None,
    now=None,
) -> dict:
    """Run every check and return the JSON-serialisable report."""
    config = load_config(config_path)
    checks = {
        "interface": check_interface(config["iface"], which=which, run=run, sysfs=sysfs),
        "gpsd": check_gpsd(config["gpsd_host"], config["gpsd_port"], connect=connect),
        "esp32": check_esp32(config["marauder_port"], exists=exists, globber=globber),
    }
    if config["kismet_iface"] != config["iface"]:
        checks["kismet_interface"] = check_interface(
            config["kismet_iface"], which=which, run=run, sysfs=sysfs
        )
    deps = python_deps()
    table = _engine_table()
    engines = check_engines(which, config, checks["esp32"], deps, table=table)
    counts = {"ok": 0, "missing": 0, "unconfigured": 0, "firmware": 0, "disabled": 0}
    for entry in engines:
        counts[entry["status"]] = counts.get(entry["status"], 0) + 1
    names = [entry["name"] for entry in engines]
    # One entry per engine (first candidate binary, resolved through any alias)
    # plus the standalone radio/diagnostic tools.
    tools = {}
    for meta in table:
        binaries = tuple(meta.get("binaries") or ())
        if not binaries or binaries[0] in tools:
            continue
        found = None
        for binary in binaries:
            found = (which(binary) if which else None) or None
            if found:
                break
        tools[binaries[0]] = found
    for name in EXTRA_TOOLS:
        if name not in tools:
            tools[name] = (which(name) if which else None) or None
    stamp = time.time() if now is None else float(now)
    missing = [e["name"] for e in engines if e["status"] == "missing"]
    unconfigured = [e["name"] for e in engines if e["status"] == "unconfigured"]
    report = {
        "version": REPORT_VERSION,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp)),
        "hostname": socket.gethostname(),
        "interpreter": sys.executable,
        "config": config["path"],
        "config_found": config["exists"],
        "ok": not missing and not unconfigured,
        "summary": {
            "engines": len(engines),
            "ok": counts["ok"],
            "missing": counts["missing"],
            "unconfigured": counts["unconfigured"],
            "firmware": counts["firmware"],
            "disabled": counts["disabled"],
            "checks": {key: value["status"] for key, value in checks.items()},
        },
        "engines": engines,
        "checks": checks,
        "tools": tools,
        "tools_missing": [name for name, path in tools.items() if not path],
        "python": deps,
        "missing": missing,
        "unconfigured": unconfigured,
        "engine_names": names,
    }
    return report


def write_report(report: dict, path) -> Path:
    """Write the report atomically (temp file + os.replace) and return its path."""
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return target


def summary_line(report: dict) -> str:
    s = report["summary"]
    parts = [f"{s['ok']}/{s['engines']} engines ready"]
    for key in ("missing", "unconfigured", "firmware", "disabled"):
        names = [e["name"] for e in report["engines"] if e["status"] == key]
        if names:
            parts.append(f"{s[key]} {key} ({', '.join(names)})")
    checks = report.get("checks", {})
    check_bits = []
    for key, label in (
        ("interface", "iface"),
        ("kismet_interface", "kismet-iface"),
        ("gpsd", "gpsd"),
        ("esp32", "esp32"),
    ):
        check = checks.get(key)
        if check:
            check_bits.append(f"{label}={check['status']}")
    if check_bits:
        parts.append(" ".join(check_bits))
    return "preflight: " + ", ".join(parts)


def format_table(report: dict) -> str:
    lines = []
    rows = []
    for entry in report["engines"]:
        if entry["status"] == "ok":
            detail = entry["path"] or entry["detail"] or "-"
        else:
            detail = entry["detail"] or entry["fallback"] or "-"
        rows.append((entry["name"], entry["status"], detail))
    name_w = max([len("ENGINE")] + [len(row[0]) for row in rows])
    status_w = max([len("STATUS")] + [len(row[1]) for row in rows])
    lines.append(f"{'ENGINE':<{name_w}}  {'STATUS':<{status_w}}  DETAIL / FALLBACK")
    for name, status, detail in rows:
        lines.append(f"{name:<{name_w}}  {status:<{status_w}}  {detail}")
    checks = report.get("checks", {})
    if checks:
        lines.append("")
        check_rows = []
        for key, label in (
            ("interface", "interface"),
            ("kismet_interface", "kismet-iface"),
            ("gpsd", "gpsd"),
            ("esp32", "esp32"),
        ):
            check = checks.get(key)
            if not check:
                continue
            if key == "gpsd":
                target = f"{check.get('host')}:{check.get('port')}"
            elif key == "esp32":
                target = str(check.get("port"))
            else:
                target = str(check.get("name"))
            detail = check.get("detail") or check.get("fallback") or "-"
            if check["status"] != "ok" and check.get("fallback") and check["fallback"] not in detail:
                detail = f"{detail} ({check['fallback']})"
            check_rows.append((label, target, check["status"], detail))
        if check_rows:
            label_w = max(len(row[0]) for row in check_rows)
            target_w = max(len(row[1]) for row in check_rows)
            status_w = max(len(row[2]) for row in check_rows)
            lines.append(f"{'CHECK':<{label_w}}  {'TARGET':<{target_w}}  {'STATUS':<{status_w}}  DETAIL")
            for label, target, status, detail in check_rows:
                lines.append(
                    f"{label:<{label_w}}  {target:<{target_w}}  {status:<{status_w}}  {detail}"
                )
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Check every Loki capture engine, radio and serial device."
    )
    parser.add_argument("--json", action="store_true", help="print the JSON report")
    parser.add_argument("-q", "--quiet", action="store_true", help="print only the summary line")
    parser.add_argument("--report", default=None, help="JSON report path")
    parser.add_argument("--no-report", action="store_true", help="do not write the report file")
    parser.add_argument("--config", default=None, help="config.toml to read")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="exit 1 when any engine is missing or unconfigured",
    )
    args = parser.parse_args(argv)

    report = collect(config_path=args.config)
    report_path = Path(
        args.report or os.environ.get("LOKI_PREFLIGHT_REPORT") or default_report_path()
    ).expanduser()
    if args.no_report:
        report["report_path"] = ""
    else:
        report["report_path"] = str(report_path)
        try:
            write_report(report, report_path)
        except OSError as exc:
            report["report_path"] = ""
            report["report_error"] = str(exc)
            print(f"preflight: could not write report to {report_path}: {exc}", file=sys.stderr)

    if args.json:
        print(json.dumps(report, indent=2))
    elif args.quiet:
        print(summary_line(report))
    else:
        print(format_table(report))
        print("")
        print(summary_line(report))
        if report.get("report_path"):
            print(f"report: {report['report_path']}")
    if args.strict and not report["ok"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
