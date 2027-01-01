"""memtemp: CPU temperature/load + RAM/swap readout for Loki's shared screen.

The pwnagotchi memtemp plugin read `/sys/class/thermal/thermal_zone0/temp`,
`/proc/meminfo` and the load average and drew them as a UI element.  Loki has
no pwnagotchi UI layer for it, so this built-in version does the same reads
and publishes them where the screen tiles and the dashboard can draw them:

* `shared_state["memtemp"]` — snapshot dict (`cpu_temp` °C, `cpu_temp_f`,
  `scale`, `cpu_load` %, `ram_pct`, `ram` "190 / 460 MB", `temp_line`,
  `ram_line`, `line`, `chip`, `ip`, `ips`, `hostname`).
* `shared_state["system"]["ip" | "ips" | "hostname"]` — filled in place so
  the tools-page IP tile and any other reader get the Pi's wlan address.
* Top-right dock chips: `CPU 47.2C 12% · RAM 41%` and `IP 10.0.0.42`.

Config (`[plugins.memtemp]`, all optional — the plugin is ON by default):

    enabled          true          # set false here to switch it off
    scale            "celsius"     # or "fahrenheit"
    chip             true          # show the dock chip
    ip               true          # also show the IP chip
    update_interval  1.0           # seconds between sysfs/proc reads
    ip_interval      15.0          # seconds between address lookups

The legacy `[main.plugins.memtemp]` table in config.toml (the pwnagotchi
compatibility catalog, where it ships `enabled = false`) only contributes
`scale` / `orientation`; it is not a kill switch — `[plugins.memtemp]`
decides whether Loki's built-in memtemp runs (main.instantiate_plugins skips a
plugin only when `[plugins.<name>] enabled = false`).

Works on a Windows dev box too: without the Linux sysfs/proc files the
temperature shows `--` while load and (where Python can read them) RAM still
fill in, and the snapshot never raises.
"""

from __future__ import annotations

import glob
import logging
import os
import socket
import sys
import time

logger = logging.getLogger("loki.memtemp")

try:
    from plugins.base import Plugin
except Exception:
    class Plugin:  # type: ignore[no-redef]
        def __init__(self, config=None):
            self.config = config

        def on_start(self, loki):
            pass

        def on_tick(self, state):
            pass

        def on_stop(self):
            pass

THERMAL_ZONE_PATH = "/sys/class/thermal/thermal_zone0/temp"
THERMAL_GLOBS = (
    "/sys/class/thermal/thermal_zone*/temp",
    "/sys/class/hwmon/hwmon*/temp1_input",
)
MEMINFO_PATH = "/proc/meminfo"
DEFAULT_SCALE = "celsius"


# ---------------------------------------------------------------------------
# Readers (pure helpers, injectable for tests)


def normalize_scale(value, default=DEFAULT_SCALE):
    """Return "celsius" or "fahrenheit" for any spelling; *default* if junk."""
    text = str(value or "").strip().lower()
    if text.startswith("f"):
        return "fahrenheit"
    if text.startswith("c") or text.startswith("k"):
        return "celsius"
    return default


def format_temp(celsius, scale=DEFAULT_SCALE):
    """Format a Celsius reading as "47.2C" / "117F" / "--"."""
    if celsius is None or isinstance(celsius, bool):
        return "--"
    try:
        value = float(celsius)
    except (TypeError, ValueError):
        return "--"
    if normalize_scale(scale) == "fahrenheit":
        return f"{value * 9.0 / 5.0 + 32.0:.0f}F"
    return f"{value:.1f}C"


def read_cpu_temp_c(paths=None):
    """Read the first valid thermal sensor as degrees Celsius, or None.

    *paths* overrides the default candidate list (tests pass fake files).
    Values above 1000 are millidegrees (the kernel's thermal_zone format).
    """
    candidates = list(paths) if paths is not None else []
    if paths is None:
        candidates.append(THERMAL_ZONE_PATH)
        for pattern in THERMAL_GLOBS:
            try:
                candidates.extend(sorted(glob.glob(pattern)))
            except Exception:
                pass
    seen = set()
    for path in candidates:
        if not path or path in seen:
            continue
        seen.add(path)
        try:
            with open(path, encoding="ascii", errors="ignore") as handle:
                raw = handle.read().strip().split()[0]
            value = float(raw)
        except (OSError, ValueError, IndexError):
            continue
        if value > 1000.0:
            value /= 1000.0
        if -50.0 <= value <= 200.0:
            return round(value, 1)
    return None


def _windows_meminfo():
    """RAM/swap from GlobalMemoryStatusEx (Windows dev boxes); {} elsewhere."""
    if not sys.platform.startswith("win"):
        return {}
    try:
        import ctypes

        class _MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(_MemoryStatusEx)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return {}
        total_mb = int(status.ullTotalPhys // (1024 * 1024))
        avail_mb = int(status.ullAvailPhys // (1024 * 1024))
        if total_mb <= 0:
            return {}
        used_mb = max(0, total_mb - avail_mb)
        mem = {
            "total_mb": total_mb,
            "used_mb": used_mb,
            "available_mb": avail_mb,
            "ram_pct": round(100.0 * used_mb / total_mb, 1),
        }
        total_page = int(status.ullTotalPageFile // (1024 * 1024))
        avail_page = int(status.ullAvailPageFile // (1024 * 1024))
        swap_total = total_page - total_mb
        if swap_total > 0:
            swap_free = max(0, avail_page - avail_mb)
            swap_used = max(0, swap_total - swap_free)
            mem["swap_total_mb"] = swap_total
            mem["swap_used_mb"] = swap_used
            mem["swap_pct"] = round(100.0 * swap_used / swap_total, 1)
        return mem
    except Exception:
        return {}


def read_meminfo(path=MEMINFO_PATH):
    """Parse /proc/meminfo into MB / percent fields; {} when unavailable.

    Falls back to GlobalMemoryStatusEx on Windows (no /proc/meminfo there).
    """
    values = {}
    try:
        with open(path, encoding="ascii", errors="ignore") as handle:
            for line in handle:
                key, sep, rest = line.partition(":")
                if not sep:
                    continue
                parts = rest.split()
                if not parts:
                    continue
                try:
                    values[key.strip()] = int(parts[0])
                except ValueError:
                    continue
    except OSError:
        return _windows_meminfo() if path == MEMINFO_PATH else {}
    total_kb = values.get("MemTotal", 0)
    if total_kb <= 0:
        return {}
    if "MemAvailable" in values:
        available_kb = values["MemAvailable"]
    else:
        available_kb = (
            values.get("MemFree", 0) + values.get("Buffers", 0) + values.get("Cached", 0)
        )
    available_kb = max(0, min(total_kb, available_kb))
    used_kb = max(0, total_kb - available_kb)
    mem = {
        "total_mb": int(round(total_kb / 1024.0)),
        "used_mb": int(round(used_kb / 1024.0)),
        "available_mb": int(round(available_kb / 1024.0)),
        "ram_pct": round(100.0 * used_kb / total_kb, 1),
    }
    swap_total = values.get("SwapTotal", 0)
    if swap_total > 0:
        swap_free = values.get("SwapFree", 0)
        swap_used = max(0, swap_total - swap_free)
        mem["swap_total_mb"] = int(round(swap_total / 1024.0))
        mem["swap_used_mb"] = int(round(swap_used / 1024.0))
        mem["swap_pct"] = round(100.0 * swap_used / swap_total, 1)
    return mem


def cpu_load_percent(loadavg=None, cpus=None):
    """1-minute load average as a percentage of the CPU count, or None."""
    if loadavg is None:
        try:
            loadavg = os.getloadavg()
        except (OSError, AttributeError):
            try:  # Windows: no load average; psutil is optional
                import psutil

                return round(float(psutil.cpu_percent(interval=None)), 1)
            except Exception:
                return None
    try:
        load1 = float(loadavg[0])
        count = int(cpus if cpus is not None else (os.cpu_count() or 1))
    except (TypeError, ValueError, IndexError):
        return None
    if count <= 0:
        return None
    return round(max(0.0, 100.0 * load1 / count), 1)


def _linux_iface_ips():
    """{"wlan0": "10.0.0.42", ...} via SIOCGIFADDR on Linux; {} elsewhere."""
    if not sys.platform.startswith("linux"):
        return {}
    result = {}
    sock = None
    try:
        import fcntl
        import struct

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for _index, name in socket.if_nameindex():
            if name == "lo":
                continue
            try:
                packed = struct.pack("256s", name[:15].encode("utf-8"))
                raw = fcntl.ioctl(sock.fileno(), 0x8915, packed)[20:24]
                addr = socket.inet_ntoa(raw)
            except Exception:
                continue
            if addr and not addr.startswith("127.") and addr != "0.0.0.0":
                result[str(name)] = addr
    except Exception:
        return {}
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
    return result


def _fallback_ips():
    """Local IPv4 addresses without Linux ioctls (getaddrinfo + UDP probe)."""
    ips = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addr = str(info[4][0])
            if addr and not addr.startswith("127.") and addr not in ips:
                ips.append(addr)
    except Exception:
        pass
    if not ips:
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(0.2)
            sock.connect(("10.255.255.255", 1))
            addr = sock.getsockname()[0]
            if addr and not addr.startswith("127."):
                ips.append(addr)
        except Exception:
            pass
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
    return ips


def collect_host_info():
    """Resolve hostname + the primary non-loopback IPv4 address."""
    try:
        hostname = socket.gethostname() or ""
    except Exception:
        hostname = ""
    ips = {}
    try:
        ips.update(_linux_iface_ips())
    except Exception:
        ips = {}
    if not ips:
        for addr in _fallback_ips():
            ips[""] = addr
            break
    ip = ""
    iface = ""
    for name, addr in ips.items():
        if addr and not str(addr).startswith("127.") and str(addr) != "0.0.0.0":
            ip, iface = str(addr), str(name)
            break
    if not ip:
        for name, addr in ips.items():
            if addr:
                ip, iface = str(addr), str(name)
                break
    return {"hostname": hostname, "ip": ip, "iface": iface, "ips": ips}


def build_snapshot(
    options=None,
    *,
    scale=None,
    temp_c=None,
    load_pct=None,
    mem=None,
    host=None,
):
    """Build the JSON-safe memtemp snapshot published into shared_state."""
    opts = options if isinstance(options, dict) else {}
    chosen = normalize_scale(scale or opts.get("scale") or DEFAULT_SCALE)
    mem = mem if isinstance(mem, dict) else {}
    host = host if isinstance(host, dict) else {}
    ips = dict(host.get("ips") or {}) if isinstance(host.get("ips"), dict) else {}
    temp_f = round(temp_c * 9.0 / 5.0 + 32.0, 1) if temp_c is not None else None
    temp_text = format_temp(temp_c, chosen)
    load_val = round(float(load_pct), 1) if load_pct is not None else None
    ram_pct = mem.get("ram_pct")
    ram_text = ""
    if mem.get("total_mb") is not None and mem.get("used_mb") is not None:
        ram_text = f"{mem['used_mb']} / {mem['total_mb']} MB"
    temp_line = "CPU " + temp_text
    if load_val is not None:
        temp_line += f" {load_val:.0f}%"
    ram_line = "RAM " + (f"{ram_pct:.0f}%" if ram_pct is not None else "--")
    if ram_text:
        ram_line += f" {ram_text}"
    chip_bits = []
    if temp_c is not None or load_val is not None:
        chip_bits.append(temp_line)
    if ram_pct is not None:
        chip_bits.append(f"RAM {ram_pct:.0f}%")
    return {
        "enabled": True,
        "scale": chosen,
        "cpu_temp": round(temp_c, 1) if temp_c is not None else None,
        "cpu_temp_f": temp_f,
        "cpu_load": load_val,
        "ram_pct": round(ram_pct, 1) if ram_pct is not None else None,
        "ram": ram_text,
        "ram_used_mb": mem.get("used_mb"),
        "ram_total_mb": mem.get("total_mb"),
        "swap_pct": mem.get("swap_pct"),
        "temp_line": temp_line,
        "ram_line": ram_line,
        "line": f"{temp_line} · {ram_line}",
        "chip": " · ".join(chip_bits),
        "ip": str(host.get("ip") or ""),
        "iface": str(host.get("iface") or ""),
        "ips": ips,
        "hostname": str(host.get("hostname") or ""),
    }


class MemTemp(Plugin):
    """Publishes CPU temp/load + RAM + host IP for the screen tiles and dock."""

    def __init__(self, config=None):
        super().__init__(config)
        cfg = config if isinstance(config, dict) else {}
        self.config = cfg
        self.options = dict(cfg)
        self.scale = normalize_scale(cfg.get("scale", cfg.get("temperature_scale", DEFAULT_SCALE)))
        self.show_chip = bool(cfg.get("chip", True))
        self.show_ip = bool(cfg.get("ip", True))
        try:
            self.update_interval = max(0.0, float(cfg.get("update_interval", 1.0)))
        except (TypeError, ValueError):
            self.update_interval = 1.0
        try:
            self.ip_interval = max(0.0, float(cfg.get("ip_interval", 15.0)))
        except (TypeError, ValueError):
            self.ip_interval = 15.0
        self._ui = None
        self._host = {"hostname": "", "ip": "", "iface": "", "ips": {}}
        self._last_ips = float("-inf")
        self._last = float("-inf")
        self._chips = {}
        self._snapshot = build_snapshot(self.options, scale=self.scale)

    # lifecycle

    def on_start(self, loki):
        config = getattr(loki, "config", None) if loki is not None else None
        legacy = {}
        if isinstance(config, dict):
            main = config.get("main")
            main_plugins = main.get("plugins") if isinstance(main, dict) else None
            if isinstance(main_plugins, dict) and isinstance(main_plugins.get("memtemp"), dict):
                legacy = main_plugins["memtemp"]
        if legacy:
            # pwnagotchi-compat options only; [plugins.memtemp] wins.
            if "scale" not in self.options and legacy.get("scale") not in (None, ""):
                self.scale = normalize_scale(legacy.get("scale"), default=self.scale)
            if "orientation" not in self.options and legacy.get("orientation") not in (None, ""):
                self.options["orientation"] = legacy.get("orientation")
        ui = getattr(loki, "ui", None) if loki is not None else None
        self._ui = ui
        self._last_ips = float("-inf")
        self._refresh()
        self._publish_chips()
        logger.info("[MemTemp] %s", self._snapshot.get("line", ""))

    def on_tick(self, shared_state):
        now = time.monotonic()
        if self._last == float("-inf") or now - self._last >= self.update_interval:
            self._refresh(now=now)
        snapshot = dict(self._snapshot)
        if isinstance(shared_state, dict):
            try:
                shared_state["memtemp"] = snapshot
                system = shared_state.get("system")
                if not isinstance(system, dict):
                    system = {}
                    shared_state["system"] = system
                if snapshot.get("ip"):
                    system["ip"] = snapshot["ip"]
                    system.setdefault("iface", snapshot.get("iface", ""))
                if snapshot.get("ips"):
                    system["ips"] = dict(snapshot["ips"])
                if snapshot.get("hostname"):
                    system["hostname"] = snapshot["hostname"]
                for key in ("cpu_temp", "cpu_load", "ram", "ram_pct"):
                    if system.get(key) in (None, "") and snapshot.get(key) not in (None, ""):
                        system[key] = snapshot[key]
            except Exception:
                logger.debug("[MemTemp] publishing shared state failed", exc_info=True)
        self._publish_chips(snapshot)

    def on_stop(self):
        ui, self._ui = self._ui, None
        remove_chip = getattr(ui, "remove_chip", None) if ui is not None else None
        if callable(remove_chip):
            for name in ("memtemp", "ip"):
                try:
                    remove_chip(name)
                except Exception:
                    logger.debug("[MemTemp] chip cleanup failed", exc_info=True)
        self._chips = {}

    @property
    def state(self):
        return dict(self._snapshot)

    # internals

    def _refresh(self, now=None):
        now_mono = time.monotonic() if now is None else float(now)
        if now_mono - self._last_ips >= self.ip_interval or not self._host.get("ips"):
            try:
                self._host = collect_host_info()
            except Exception:
                logger.debug("[MemTemp] host lookup failed", exc_info=True)
            self._last_ips = now_mono
        try:
            temp_c = read_cpu_temp_c()
        except Exception:
            temp_c = None
        try:
            mem = read_meminfo()
        except Exception:
            mem = {}
        try:
            load = cpu_load_percent()
        except Exception:
            load = None
        self._snapshot = build_snapshot(
            self.options,
            scale=self.scale,
            temp_c=temp_c,
            load_pct=load,
            mem=mem,
            host=self._host,
        )
        self._last = now_mono

    def _publish_chips(self, snapshot=None):
        ui = self._ui
        set_chip = getattr(ui, "set_chip", None) if ui is not None else None
        if not callable(set_chip):
            return
        snap = snapshot if isinstance(snapshot, dict) else self._snapshot
        wanted = {}
        if self.show_chip and snap.get("chip"):
            wanted["memtemp"] = snap["chip"]
        if self.show_ip and snap.get("ip"):
            wanted["ip"] = f"IP {snap['ip']}"
        for name, text in wanted.items():
            if self._chips.get(name) == text:
                continue
            self._chips[name] = text
            color = (120, 235, 255) if name == "memtemp" else (150, 210, 255)
            try:
                set_chip(name, text, color=color)
            except Exception:
                logger.debug("[MemTemp] chip update failed", exc_info=True)


Plugin = MemTemp  # type: ignore[misc]

__all__ = [
    "DEFAULT_SCALE",
    "MemTemp",
    "Plugin",
    "build_snapshot",
    "collect_host_info",
    "cpu_load_percent",
    "format_temp",
    "normalize_scale",
    "read_cpu_temp_c",
    "read_meminfo",
]
