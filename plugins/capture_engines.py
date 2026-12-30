"""Capture engine registry and auto-start supervisor for Loki.

Every capture engine from the Loki / pwnagotchi stack is registered here:

    daemons   bettercap, hcxdumptool, kismet, wifite, airgeddon, marauder, gps
    periodic  hcxtools (pcapng -> 22000), hashcat (22000 -> potfile)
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
absent) and publishes a unified `shared_state["tools"]` list (13 engines plus
every loaded plugin, each with state, reason and one-step fix) for the web
stats/tools pages and the TFT pages.
"""

from __future__ import annotations

import glob
import json
import logging
import os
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


# Paths and command builders

def resolve_paths(cfg: dict) -> dict[str, Path]:
    run_dir = Path(str(cfg.get("run_dir") or DEFAULT_RUN_DIR)).expanduser()
    handshakes = Path(str(cfg.get("handshake_dir") or (run_dir / "handshakes"))).expanduser()
    return {
        "run_dir": run_dir,
        "handshakes": handshakes,
        "pcapng": handshakes / "hcxdump.pcapng",
        "pmkid": handshakes / "handshakes.22000",
        "hashcat_potfile": handshakes / "hashcat.potfile",
        "gps_track": run_dir / "gps-track.json",
        "map_dir": run_dir / "webgpsmap",
        "queue_dir": run_dir / "queue",
    }


def _iface(cfg: dict, env: dict) -> str:
    return str(cfg.get("iface") or env.get("iface") or DEFAULT_IFACE)


def _wordlist(cfg: dict, env: dict) -> str:
    return str(cfg.get("wordlist") or env.get("wordlist") or DEFAULT_WORDLIST)


def build_bettercap(cfg: dict, env: dict) -> list[str]:
    iface = _iface(cfg, env)
    run_dir = env["paths"]["run_dir"]
    script = cfg.get("eval") or (
        f"set wifi.handshakes.file {run_dir}/handshakes; "
        "wifi.recon on; net.probe on; events.stream off; ticker on"
    )
    return [env["binary"], "-iface", iface, "-eval", script]


def build_hcxdumptool(cfg: dict, env: dict) -> list[str]:
    return [
        env["binary"],
        "-i", _iface(cfg, env),
        "-o", str(env["paths"]["pcapng"]),
        "--enable_status=3",
    ]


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


def build_wifite(cfg: dict, env: dict) -> list[str]:
    return [
        env["binary"],
        "--interface", _iface(cfg, env),
        "--kill",
        "--no-crack",
    ]


def build_airgeddon(cfg: dict, env: dict) -> list[str]:
    return [env["binary"], "--interface", _iface(cfg, env)]


def build_marauder(cfg: dict, env: dict) -> list[str]:
    port = str(cfg.get("port") or "/dev/ttyUSB0")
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
            "mac": parts[-4],
            "client": parts[-3],
            "source": source,
            "raw": line,
        }
    if len(parts) == 3:
        return {
            "ssid": parts[1],
            "passwd": parts[2],
            "mac": parts[0],
            "client": "",
            "source": source,
            "raw": line,
        }
    if len(parts) == 2:
        return {
            "ssid": parts[0],
            "passwd": parts[1],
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


def _standin_hcxdumptool(cfg: dict, env: dict) -> dict:
    return _standin_sniffer(cfg, env, "hcxdump-standin.pcap")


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


def _make_scan_standin(name: str):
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
            return {"detail": f"Python scan ({stats['source']}): {stats['count']} SSID(s) seen"}
        return {"detail": f"Python scan: {stats['error'] or 'starting'}"}
    return handler


class _SerialWriter:
    """Best-effort command writer for an attached ESP32 Marauder devboard."""

    def __init__(self, port: str, command: str):
        self.port = port
        self.command = command
        self.sent = False
        self.error = ""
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
    port = str(cfg.get("port") or "/dev/ttyUSB0")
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


ENGINES: tuple[EngineSpec, ...] = (
    EngineSpec(
        "bettercap", "WiFi recon + handshake capture (API engine)",
        ("bettercap",), "daemon",
        install="apt install bettercap", build=build_bettercap, needs_iface=True,
        standin=_standin_bettercap, standin_interval=10.0,
        fix_cmd="sudo apt-get install -y bettercap",
    ),
    EngineSpec(
        "hcxdumptool", "PMKID + handshake dumper",
        ("hcxdumptool",), "daemon",
        install="apt install hcxdumptool", build=build_hcxdumptool, needs_iface=True,
        standin=_standin_hcxdumptool, standin_interval=10.0,
        fix_cmd="sudo apt-get install -y hcxdumptool",
    ),
    EngineSpec(
        "kismet", "Passive sniffer + GPS wardriving",
        ("kismet",), "daemon",
        install="apt install kismet", build=build_kismet, needs_iface=True,
        standin=_make_scan_standin("kismet"), standin_interval=15.0,
        fix_cmd="sudo apt-get install -y kismet",
    ),
    EngineSpec(
        "wifite", "Automated Wifite2 attack loop",
        ("wifite", "wifite2"), "daemon",
        install="pip install wifite or git clone wifite2", build=build_wifite, needs_iface=True,
        standin=_make_scan_standin("wifite"), standin_interval=15.0,
        fix_cmd="sudo apt-get install -y wifite || git clone https://github.com/derv82/wifite2 /opt/wifite2",
    ),
    EngineSpec(
        "airgeddon", "Airgeddon attack menu engine",
        ("airgeddon", "airgeddon.sh"), "daemon",
        install="git clone https://github.com/v1s1t0r1sh3r3/airgeddon", build=build_airgeddon, needs_iface=True,
        standin=_make_scan_standin("airgeddon"), standin_interval=15.0,
        fix_cmd="git clone https://github.com/v1s1t0r1sh3r3/airgeddon /opt/airgeddon && sudo ln -sf /opt/airgeddon/airgeddon.sh /usr/local/bin/airgeddon",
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
    ) -> None:
        self.config = dict(config or {})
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
            "hardware_only": bool(spec.hardware_only),
        }

    def _engine_cfg(self, name: str) -> dict:
        engines = self.config.get("engines")
        if isinstance(engines, dict):
            section = engines.get(name)
            if isinstance(section, dict):
                return section
        return {}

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
        for candidate in spec.binaries:
            found = self._which(candidate)
            if found:
                return found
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
        if os.name == "posix":
            return bool(glob.glob("/dev/ttyUSB*") or glob.glob("/dev/ttyACM*"))
        try:
            from serial.tools import list_ports  # type: ignore
            return bool(list(list_ports.comports()))
        except Exception:
            return bool(glob.glob("COM*"))

    # lifecycle

    def start(self, now: float | None = None) -> None:
        now = self._clock() if now is None else now
        self._started = True
        missing_binaries: list[str] = []
        with self._lock:
            for spec in self.specs:
                st = self._status[spec.name]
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
        self._maybe_self_heal(missing_binaries)

    def _retry_delay(self, spec: EngineSpec, cfg: dict) -> float:
        try:
            return float(cfg.get("retry_interval", self.config.get("retry_interval", 15.0)))
        except (TypeError, ValueError):
            return 15.0

    def tick(self, now: float | None = None) -> None:
        now = self._clock() if now is None else now
        with self._lock:
            for spec in self.specs:
                st = self._status[spec.name]
                if st["status"] in ("disabled", "stopped"):
                    continue
                cfg = self._engine_cfg(spec.name)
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
                                self._activate_standin(spec, cfg, st, now)
                        elif spec.standin is not None:
                            self._activate_standin(spec, cfg, st, now)
                        else:
                            st["next_run"] = now + spec.standin_interval
                    continue
                due = st.get("next_run")
                if due is not None and now >= due and st["status"] in ("restarting", "idle", "waiting"):
                    binary = st.get("binary") or self._resolve_binary(spec, cfg)
                    if not binary:
                        if spec.standin is not None:
                            self._activate_standin(spec, cfg, st, now)
                        else:
                            st["status"] = "degraded"
                            st["next_run"] = now + spec.standin_interval
                        continue
                    launched = self._launch(spec, cfg, binary, now)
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

    # launching

    def _launch(self, spec: EngineSpec, cfg: dict, binary: str, now: float | None = None) -> bool:
        now = self._clock() if now is None else now
        st = self._status[spec.name]
        self._stop_standin(spec.name)
        st["standin"] = False
        env = self._env(spec, cfg, binary)
        try:
            cmd = spec.build(cfg, env) if spec.build is not None else None
        except Exception as exc:
            st["status"] = "error"
            st["last_error"] = f"{type(exc).__name__}: {exc}"
            return False
        if not cmd:
            st["status"] = "waiting"
            st["last_result"] = f"waiting for capture input ({spec.name})"
            st["command"] = []
            return False

        log_path = self.run_dir / "logs" / f"{spec.name}.log"
        log_handle = None
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            self.paths["handshakes"].mkdir(parents=True, exist_ok=True)
            log_handle = open(log_path, "ab", buffering=0)
            proc = self._proc_factory(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                cwd=str(self.run_dir),
            )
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
            if rc not in (0, None):
                st["last_error"] = f"exit code {rc}"
            allow_restart = bool(cfg.get("restart", self.config.get("restart", True)))
            max_restarts = int(cfg.get("max_restarts", self.config.get("max_restarts", 5)))
            if allow_restart and st["restarts"] < max_restarts and self._auto_start(spec, cfg):
                backoff = float(cfg.get("restart_backoff", self.config.get("restart_backoff", 5)))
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
        interval = float(cfg.get("interval", spec.interval or 60))
        st["next_run"] = now + interval if interval > 0 else None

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
        st["last_result"] = detail or f"Python stand-in active for {spec.name}"
        st["next_run"] = now + float(cfg.get("standin_interval", spec.standin_interval))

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
        pip_fallbacks = {"wifite": ["wifite"]}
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
            if not reason.startswith("Python") and "after native" not in reason and "fallback" not in reason:
                reason = "Python stand-in: " + reason
            fix = f"install the native binary: {fix_cmd}" if fix_cmd else "none — Python stand-in running"
            if st.get("iface_missing"):
                missing = st["iface_missing"]
                reason = f"iface {missing} not present — attach the adapter or set [plugins.capture_engines] iface; {reason}"
                fix = f"attach the monitor-mode adapter for {missing} or set [plugins.capture_engines] iface to an existing interface"
                fix_cmd = "ls /sys/class/net"
        elif status == "restarting":
            err = str(st.get("last_error") or "exited").strip()
            attempt = int(st.get("restarts", 0) or 0)
            limit = int(cfg.get("max_restarts", self.config.get("max_restarts", 5)) or 5)
            reason = f"restarting after {err} (attempt {attempt}/{limit}); falls back to the Python stand-in after the last try"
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

    @property
    def state(self) -> dict:
        with self._lock:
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
            heal_pending = bool(self._heal_thread is not None and self._heal_thread.is_alive())
            return {
                "summary": summary,
                "engines": engines,
                "run_dir": str(self.run_dir),
                "iface": self.iface,
                "cracks": self.cracks(limit=8),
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
            ("ai_brain", "ai_brain"), ("capture_engines", "capture_engines"),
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
        if name == "ai_brain":
            brain = shared.get("ai_brain")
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
                        "AI brain loaded but has no telemetry yet",
                        "enable capture_engines or bettercap so the brain has observations",
                    ))
                else:
                    rows.append(_plugin_row(
                        name, "running", "RUN",
                        f"A2C action {action} ({conf:.0%}), {steps} steps, telemetry source {source}",
                        "none — learning" if learning else "optional: set learning = true in [plugins.ai_brain]",
                    ))
            else:
                rows.append(_plugin_row(
                    name, "degraded", "DEGR",
                    "AI brain plugin is loaded but has not published state yet",
                    "check [plugins.ai_brain] enabled = true and restart Loki",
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
        else:
            rows.append(_plugin_row(name, "ok", "RUN", f"{name} plugin loaded", "none — running"))
    return rows


def build_tools_snapshot(shared_state: dict | None = None, capture_state: dict | None = None) -> dict:
    """Unified tools view: 13 engines + every plugin, each with state/reason/fix."""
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
    "CaptureEngineSupervisor",
    "CaptureEnginesPlugin",
    "EngineSpec",
    "build_tools_snapshot",
    "parse_potfile_line",
    "parse_potfiles",
    "plugin_tool_rows",
    "resolve_paths",
]
