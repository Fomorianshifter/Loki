"""Screen tiles: one coordinate-tagged tile per plugin on Loki's tools page.

Every enabled plugin gets a tile even when it has nothing to report yet (the
tile says so instead of disappearing):

    display-password  cracked SSID:password (or "waiting for cracks")
    memtemp           CPU temperature/load + RAM (published by plugins/memtemp.py)
    network (IP)      hostname + IP address (shared_state["system"]["ip"])
    capture_engines   engine run/fb/opt/hw counts + newest crack
    a2c_brain          chosen action, confidence, steps, last reward
    krawl_honeypot    online/offline, hits, captured creds
    themes            active theme name/label
    loki_animation    dragon stage, level, mood, XP
    badusb            safety switch (SAFE/ARMED), backend HID/sim, running
                      payload, queue depth, library size (tap opens the browser)
    flipper           connection/battery/event count/last event; RUN when the
                      Flipper is connected, FB for mock/standby, OPT when
                      disabled (tap opens the SCAN/SUBGHZ/NFC/IR/RFID/FEED/
                      PLAY/SYNC controls)
    h4x-tools         H4X-Tools clone / build / tool count, deps, last action
                      result (shared_state["h4x_tools"])
    <any other>       first lines of shared_state[name] (every loaded plugin)

The tools page calls `render_tiles(...)` and keeps the returned list as
`ui._tiles` / `ui.state["tiles"]`, so every tile's coordinates are visible to
the dashboard and to touch hit-testing (`tile_at`):

    frame, tiles = render_tiles(shared, width, height,
                                renderer_names=renderer_names,
                                top=dock_height, bottom=bar_height)
    # each tile: {id, title, tag, color, lines, text, x, y, w, h,
    #             col, row, cols, rows, page}

Shared-state keys read (all optional; nothing here raises on odd input):

    shared["display-password"]  {active, waiting, ssid, passwd, rssi, line, cracked}
    shared["memtemp"]           {cpu_temp, cpu_temp_f, scale, cpu_load, ram, ram_pct}
    shared["system"]            {cpu_temp, cpu_load, ram, ram_pct, ip, ips, hostname}
    shared["capture_engines"], ["a2c_brain"], ["krawl_honeypot"], ["themes"],
    shared["loki_animation"], ["badusb"], ["flipper"], ["flipper_events"],
    ["pet"], shared["plugins"]
"""

from __future__ import annotations

import re
import socket
import time
from typing import Any

try:  # Pillow is optional on headless installs (same guard as loki_ui)
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # pragma: no cover - exercised only without Pillow
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]

TILE_PAGE = "tools"
MARGIN = 4
GAP = 4
MIN_TILE_HEIGHT = 26
BACKGROUND = (10, 14, 24)
PANEL = (17, 24, 40)
LINE_COLOR = (214, 226, 242)

TAG_COLORS = {
    "RUN": (90, 235, 140),
    "FB": (255, 190, 80),
    "OPT": (130, 190, 255),
    "HW": (200, 150, 255),
}

# Plugin-specific accents so the password/memtemp/IP tiles stand out even
# when several tiles share the RUN tag.
ACCENTS = {
    "display-password": (255, 210, 120),
    "memtemp": (120, 235, 255),
    "network": (150, 210, 255),
    "loki_animation": (255, 150, 200),
    "badusb": (255, 140, 90),
    "flipper": (255, 170, 60),
    "h4x-tools": (90, 230, 190),
}

# Same vocabulary as loki_ui._TAG_ALIASES; mirrored so this module can be
# imported on its own (web/CLI previews) without pulling in the compositor.
TAG_ALIASES = {
    "run": "RUN",
    "running": "RUN",
    "ok": "RUN",
    "active": "RUN",
    "online": "RUN",
    "idle": "RUN",
    "fb": "FB",
    "fallback": "FB",
    "degraded": "FB",
    "stand-in": "FB",
    "standin": "FB",
    "warn": "FB",
    "warning": "FB",
    "restarting": "FB",
    "waiting": "FB",
    "error": "FB",
    "failed": "FB",
    "exited": "FB",
    "stopped": "FB",
    "pending": "FB",
    "missing": "FB",
    "opt": "OPT",
    "optional": "OPT",
    "unconfigured": "OPT",
    "disabled": "OPT",
    "cloud-optional": "OPT",
    "cloud_optional": "OPT",
    "skipped": "OPT",
    "hw": "HW",
    "hardware": "HW",
    "hardware-only": "HW",
    "hardware_only": "HW",
}

KNOWN_TILE_IDS = (
    "display-password",
    "memtemp",
    "network",
    "capture_engines",
    "a2c_brain",
    "krawl_honeypot",
    "themes",
    "loki_animation",
    "badusb",
    "flipper",
    "h4x-tools",
)

# Plugin names that already own one of the tiles above (plus state-only keys
# that are never plugins of their own).
_COVERED_PLUGIN_NAMES = {
    "display-password",
    "memtemp",
    "capture_engines",
    "a2c_brain",
    "krawl_honeypot",
    "krawl",
    "themes",
    "loki_animation",
    "loki",
    "dragon",
    "badusb",
    "flipper",
    "h4x_tools",
    "h4x-tools",
    "ui",
    "system",
    "logs",
    "tools",
    "scene",
    "plugins",
}

_FONT_CACHE: dict[tuple[int, bool], Any] = {}
_IP_CACHE = {"ts": 0.0, "ips": []}
_IP_CACHE_TTL = 15.0


# ---------------------------------------------------------------------------
# Small text/number helpers


def _oneline(value: Any) -> str:
    return " ".join(str(value).split())


def _sanitize(text: Any) -> str:
    value = "" if text is None else str(text)
    value = re.sub(r"\bmissing\b", "fb", value, flags=re.IGNORECASE)
    value = re.sub(r"\bunconfigured\b", "opt", value, flags=re.IGNORECASE)
    return value


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _classify(record: Any, name: str = "") -> str:
    """Return RUN / FB / OPT / HW for one state record."""
    rec = record if isinstance(record, dict) else {}
    raw = ""
    tag = None
    for key in ("tag", "bucket", "state", "status", "kind"):
        value = rec.get(key)
        if isinstance(value, str) and value.strip():
            tag = TAG_ALIASES.get(value.strip().lower())
            if tag is not None:
                raw = value.strip().lower()
                break
    if tag is None:
        return "FB"
    hardware_only = (
        bool(rec.get("hardware_only") or rec.get("requires_hardware"))
        or str(name or "").strip().lower() == "marauder"
        or str(rec.get("mode", "")).strip().lower() == "hardware"
    )
    if raw == "missing" and hardware_only:
        return "HW"
    return tag


def _tile(tile_id: str, title: str, tag: str, lines: list[Any], *, accent: Any = None,
          source: str | None = None) -> dict:
    tag = tag if tag in TAG_COLORS else "FB"
    clean: list[str] = []
    for line in lines:
        text = _sanitize(_oneline(line))
        if text:
            clean.append(text)
    if not clean:
        clean = ["standby"]
    clean = clean[:3]
    color = tuple(accent) if accent else tuple(ACCENTS.get(tile_id, TAG_COLORS[tag]))
    return {
        "id": str(tile_id),
        "title": str(title),
        "tag": tag,
        "color": color,
        "lines": clean,
        "text": " | ".join(clean),
        "source": source or str(tile_id),
        "page": TILE_PAGE,
    }


def _cracks(shared: dict) -> list[dict]:
    cap = shared.get("capture_engines")
    if isinstance(cap, dict):
        cracks = cap.get("cracks")
        if isinstance(cracks, list):
            return [item for item in cracks if isinstance(item, dict)]
    return []


# ---------------------------------------------------------------------------
# One builder per tile


def _tile_display_password(shared: dict) -> dict:
    state = shared.get("display-password")
    state = state if isinstance(state, dict) else {}
    ssid = str(state.get("ssid", "") or "").strip()
    passwd = str(state.get("passwd", "") or "").strip()
    rssi = state.get("rssi", "")
    cracked = state.get("cracked")
    if not ssid:
        cracks = _cracks(shared)
        if cracks:
            first = cracks[0]
            ssid = str(first.get("ssid", "") or "").strip()
            passwd = str(first.get("passwd", "") or "").strip()
            rssi = first.get("rssi", first.get("source", ""))
            if cracked is None:
                cracked = len(cracks)
    if not ssid:
        # Legacy widget value (ui.set('display-password', 'SSID: passwd')):
        # the plugin state carries it as 'line' when no ssid/passwd pair is
        # published yet.
        legacy = str(state.get("line", "") or "").strip()
        if legacy:
            return _tile("display-password", "PASSWORD", "RUN", [legacy], source="display-password")
        return _tile(
            "display-password", "PASSWORD", "OPT",
            ["waiting for cracks", "watching potfiles"],
            source="display-password",
        )
    line1 = f"{ssid}: {passwd}" if passwd else ssid
    bits: list[str] = []
    if rssi not in (None, ""):
        bits.append(f"rssi {rssi}")
    try:
        count = int(cracked)
    except (TypeError, ValueError):
        count = 1
    if count > 1:
        bits.append(f"{count} cracked")
    line2 = " · ".join(bits) or "cracked — tap to show QR"
    return _tile(
        "display-password", "PASSWORD", "RUN", [line1, line2],
        source="display-password",
    )


def _tile_memtemp(shared: dict) -> dict:
    mt = shared.get("memtemp") if isinstance(shared.get("memtemp"), dict) else {}
    system = shared.get("system") if isinstance(shared.get("system"), dict) else {}
    cpu_c = _num(mt.get("cpu_temp"))
    if cpu_c is None:
        cpu_c = _num(system.get("cpu_temp"))
    scale = str(mt.get("scale") or mt.get("units") or "celsius").strip().lower()
    load = _num(mt.get("cpu_load"))
    if load is None:
        load = _num(system.get("cpu_load"))
    ram_pct = _num(mt.get("ram_pct"))
    if ram_pct is None:
        ram_pct = _num(system.get("ram_pct"))
    ram = str(mt.get("ram") or system.get("ram") or "").strip()
    if cpu_c is None and load is None and ram_pct is None and not ram:
        return _tile(
            "memtemp", "MEMTEMP", "FB",
            ["waiting for stats", "no CPU/RAM yet"],
            source="memtemp",
        )
    if cpu_c is None:
        temp_text = "--"
    elif scale.startswith("f"):
        temp_text = f"{cpu_c * 9.0 / 5.0 + 32.0:.0f}F"
    else:
        temp_text = f"{cpu_c:.1f}C"
    cpu_line = f"CPU {temp_text}"
    if load is not None:
        cpu_line += f" {load:.0f}%"
    ram_line = "RAM " + (f"{ram_pct:.0f}%" if ram_pct is not None else "--")
    if ram:
        ram_line += f" {ram}"
    return _tile("memtemp", "MEMTEMP", "RUN", [cpu_line, ram_line], source="memtemp")


def _socket_ips(now: float | None = None) -> list[str]:
    """Best-effort local IPv4 addresses (cached for a few seconds)."""
    now = time.time() if now is None else float(now)
    if _IP_CACHE["ips"] and now - _IP_CACHE["ts"] < _IP_CACHE_TTL:
        return list(_IP_CACHE["ips"])
    ips: list[str] = []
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
    _IP_CACHE["ts"] = now
    _IP_CACHE["ips"] = ips
    return list(ips)


def _host_pairs(shared: dict) -> list[tuple[str, str]]:
    """[(iface, ip)] from shared system/hostinfo/network/memtemp, else socket."""
    sources: list[dict] = []
    if isinstance(shared.get("system"), dict):
        sources.append(shared["system"])
    for key in ("hostinfo", "network"):
        if isinstance(shared.get(key), dict):
            sources.append(shared[key])
    if isinstance(shared.get("memtemp"), dict):
        sources.append(shared["memtemp"])
    pairs: list[tuple[str, str]] = []
    for src in sources:
        ips = src.get("ips")
        if isinstance(ips, dict):
            for iface, addr in ips.items():
                if isinstance(addr, str) and addr.strip():
                    item = (str(iface), addr.strip())
                    if item not in pairs:
                        pairs.append(item)
        elif isinstance(ips, list):
            for entry in ips:
                if isinstance(entry, str) and entry.strip():
                    item = ("", entry.strip())
                    if item not in pairs:
                        pairs.append(item)
                elif isinstance(entry, dict):
                    addr = str(entry.get("ip") or entry.get("address") or "").strip()
                    iface = str(entry.get("iface") or entry.get("name") or "").strip()
                    if addr and (iface, addr) not in pairs:
                        pairs.append((iface, addr))
        for key in ("ip", "ip_address", "address"):
            addr = src.get(key)
            if isinstance(addr, str) and addr.strip() and addr.strip() not in [p[1] for p in pairs]:
                pairs.append(("", addr.strip()))
        if pairs:
            break
    if not pairs:
        for addr in _socket_ips():
            pairs.append(("", addr))
    return pairs


def _tile_network(shared: dict) -> dict:
    pairs = _host_pairs(shared)
    system = shared.get("system") if isinstance(shared.get("system"), dict) else {}
    hostname = str(system.get("hostname") or shared.get("hostname") or "").strip()
    if not hostname:
        try:
            hostname = socket.gethostname() or ""
        except Exception:
            hostname = ""
    if not pairs:
        return _tile("network", "IP", "FB", [hostname or "host", "no address yet"], source="system")
    iface, addr = pairs[0]
    first = f"{iface} {addr}".strip()
    extra = [f"{i} {a}".strip() for i, a in pairs[1:]]
    tail = " · ".join([hostname] + extra) if (hostname or extra) else "host"
    return _tile("network", "IP", "RUN", [first, tail], source="system")


def _engine_counts(shared: dict) -> dict:
    counts = {"run": 0, "fb": 0, "opt": 0, "hw": 0, "total": 0}
    cap = shared.get("capture_engines")
    if not isinstance(cap, dict):
        return counts
    engines = cap.get("engines")
    if isinstance(engines, dict) and engines:
        for name, record in engines.items():
            counts[_classify(record, name).lower()] += 1
        counts["total"] = counts["run"] + counts["fb"] + counts["opt"] + counts["hw"]
        return counts
    summary = cap.get("summary")
    if isinstance(summary, dict):
        def num(key: str) -> int:
            try:
                return max(0, int(float(summary.get(key, 0) or 0)))
            except (TypeError, ValueError):
                return 0

        counts["run"] = num("running") + num("run") + num("ok")
        counts["fb"] = num("degraded") + num("fallback") + num("fb") + num("missing") + num("error") + num("failed")
        counts["opt"] = num("optional") + num("opt") + num("unconfigured") + num("disabled")
        counts["hw"] = num("hardware") + num("hw")
        counts["total"] = sum(counts[key] for key in ("run", "fb", "opt", "hw")) or num("total")
    return counts


def _tile_capture_engines(shared: dict) -> dict:
    counts = _engine_counts(shared)
    cap = shared.get("capture_engines") if isinstance(shared.get("capture_engines"), dict) else {}
    if not cap or not counts["total"]:
        return _tile(
            "capture_engines", "ENGINES", "FB",
            ["supervisor idle", "enable [plugins.capture_engines]"],
            source="capture_engines",
        )
    line1 = f"{counts['run']}/{counts['total']} run"
    extras = [f"{counts[key]} {key}" for key in ("fb", "opt", "hw") if counts.get(key)]
    if extras:
        line1 += " · " + " ".join(extras)
    cracks = _cracks(shared)
    if cracks:
        crack = cracks[0]
        line2 = f"crack {crack.get('ssid', '?')}: {crack.get('passwd', '?')}"
    else:
        notrun: list[str] = []
        engines = cap.get("engines")
        if isinstance(engines, dict):
            for name, record in engines.items():
                tag = _classify(record, name)
                if tag in ("FB", "HW"):
                    notrun.append(f"{name} {tag}")
                    if len(notrun) == 2:
                        break
        line2 = " · ".join(notrun) if notrun else "all engines up"
    tag = "RUN" if counts["fb"] == 0 and counts["hw"] == 0 else "FB"
    return _tile("capture_engines", "ENGINES", tag, [line1, line2], source="capture_engines")


def _tile_a2c_brain(shared: dict) -> dict:
    a2c = shared.get("a2c_brain")
    if not isinstance(a2c, dict) or a2c.get("enabled") is False:
        return _tile(
            "a2c_brain", "A2C BRAIN", "OPT",
            ["brain not reporting", "enable [plugins.a2c_brain]"],
            source="a2c_brain",
        )
    action = str(a2c.get("current_action", "idle") or "idle")
    try:
        pct = int(round(float(a2c.get("confidence", 0.0) or 0.0) * 100))
    except (TypeError, ValueError):
        pct = 0
    steps = a2c.get("steps", 0)
    source = str(a2c.get("source", "none") or "none")
    if source == "capture_engines":
        source = "capture"
    reward = _num(a2c.get("last_reward"))
    if reward is None:
        reward = _num(a2c.get("reward"))
    line1 = f"{action} {pct}% · {steps} steps"
    line2 = f"reward {reward:+.2f} · src {source}" if reward is not None else f"src {source}"
    return _tile("a2c_brain", "A2C BRAIN", "RUN", [line1, line2], source="a2c_brain")


def _tile_krawl(shared: dict) -> dict:
    krawl = shared.get("krawl_honeypot")
    if not isinstance(krawl, dict):
        krawl = shared.get("krawl")
    if not isinstance(krawl, dict):
        return _tile(
            "krawl_honeypot", "KRAWL", "FB",
            ["honeypot not reporting", "start krawl on :5000"],
            source="krawl_honeypot",
        )
    if krawl.get("online"):
        hits = krawl.get("honeypot_triggers", 0)
        creds = krawl.get("credentials_captured", 0)
        return _tile(
            "krawl_honeypot", "KRAWL", "RUN",
            [f"online · {hits} hits", f"{creds} creds captured"],
            source="krawl_honeypot",
        )
    return _tile(
        "krawl_honeypot", "KRAWL", "FB",
        ["honeypot offline", "start krawl on :5000"],
        source="krawl_honeypot",
    )


def _tile_themes(shared: dict) -> dict:
    themes = shared.get("themes")
    if isinstance(themes, dict) and themes.get("active"):
        active = str(themes.get("active"))
        label = str(themes.get("label") or "")
        line1 = label if label else active
        line2 = active if label and label.lower() != active.lower() else "pick a theme in dashboard"
        return _tile("themes", "THEME", "RUN", [line1, line2], source="themes")
    return _tile("themes", "THEME", "OPT", ["no active theme", "enable [plugins.themes]"], source="themes")


def _tile_dragon(shared: dict) -> dict:
    state = shared.get("loki_animation")
    if not isinstance(state, dict):
        state = shared.get("dragon")
    if isinstance(state, dict) and state.get("stage"):
        mood = "alert" if (state.get("scared") or state.get("alert")) else str(state.get("mood") or "calm")
        line1 = f"{state.get('stage')} · L{state.get('level', 1)} · {mood}"
        alert = str(state.get("alert") or "").strip()
        if alert:
            line2 = alert
        elif state.get("xp_next") not in (None, ""):
            line2 = f"XP {state.get('xp', 0)}/{state.get('xp_next')}"
        else:
            line2 = f"XP {state.get('xp', 0)}"
        return _tile("loki_animation", "LOKI", "RUN", [line1, line2], source="loki_animation")
    return _tile(
        "loki_animation", "LOKI", "OPT",
        ["dragon idle", "enable [plugins.loki_animation]"],
        source="loki_animation",
    )


def _plugin_names(shared: dict, renderer_names: Any = ()) -> list[str]:
    names: list[str] = []
    plugins = shared.get("plugins")
    if isinstance(plugins, list):
        for entry in plugins:
            if isinstance(entry, dict) and entry.get("name"):
                names.append(str(entry["name"]))
            elif isinstance(entry, str) and entry:
                names.append(entry)
    elif isinstance(plugins, dict):
        for key in plugins:
            names.append(str(key))
    for name in renderer_names or ():
        if name and str(name) not in names:
            names.append(str(name))
    return names


def _tile_badusb(shared: dict) -> dict:
    """BadUSB tile: switch (SAFE/ARMED), backend, running payload, queue."""
    state = shared.get("badusb")
    if not isinstance(state, dict) or not state:
        return _tile(
            "badusb", "BADUSB", "OPT",
            ["plugin not reporting", "payloads await"],
            source="badusb",
        )
    if state.get("enabled") is False:
        return _tile(
            "badusb", "BADUSB", "OPT",
            ["disabled in config", "enable [plugins.badusb]"],
            source="badusb",
        )
    payloads = state.get("payloads") if isinstance(state.get("payloads"), list) else []
    total = state.get("total_payloads")
    if isinstance(total, bool) or not isinstance(total, int):
        total = len(payloads)
    categories = state.get("categories") if isinstance(state.get("categories"), list) else []
    named_cats = sum(
        1 for entry in categories
        if isinstance(entry, dict)
        and str(entry.get("name") or "").strip().lower() not in ("", "general")
    )
    queue = state.get("queue") if isinstance(state.get("queue"), list) else []
    queue_len = state.get("queue_len")
    if isinstance(queue_len, bool) or not isinstance(queue_len, int):
        queue_len = len(queue)
    backend = str(state.get("backend") or "simulation").strip().lower()
    backend_label = "HID" if backend == "hid" else "sim"
    library_line = f"{total} scripts"
    library_line += f" · {named_cats} cats" if named_cats else " · tap to browse"
    current = state.get("current") if isinstance(state.get("current"), dict) else None
    if state.get("running") and current:
        name = str(current.get("name") or current.get("id") or "payload").strip()[:12]
        sent = current.get("sent", 0)
        keys = current.get("total", 0)
        line1 = f"RUN {name} {sent}/{keys}"
        if state.get("queue_active") and queue_len:
            line2 = f"queue {queue_len} auto · {backend_label}"
        else:
            line2 = library_line
        return _tile("badusb", "BADUSB", "RUN", [line1, line2], source="badusb")
    if state.get("armed"):
        try:
            remaining = max(0, int(round(float(state.get("arm_remaining", 0) or 0))))
        except (TypeError, ValueError):
            remaining = 0
        line2 = f"queue {queue_len} · tap to run" if queue_len else library_line
        return _tile("badusb", "BADUSB", "RUN", [f"ARMED {remaining}s", line2], source="badusb")
    line2 = f"queue {queue_len} · tap to browse" if queue_len else library_line
    tag = "RUN" if backend == "hid" else "FB"
    return _tile("badusb", "BADUSB", tag, [f"SAFE · {backend_label}", line2], source="badusb")


_FLIPPER_MOCK_WORDS = ("mock", "simulated", "simulation", "standby", "demo", "fake", "loopback")
_FLIPPER_OFFLINE_WORDS = ("offline", "disconnected", "not connected", "absent", "down")
_FLIPPER_TRANSPORT_LABELS = {
    "usb": "USB",
    "serial": "serial",
    "uart": "serial",
    "ble": "BLE",
    "bluetooth": "BLE",
    "wifi": "WiFi",
    "mock": "mock",
    "simulated": "mock",
    "simulation": "mock",
    "standby": "mock",
    "loopback": "mock",
    "fake": "mock",
}


def _flipper_event_text(entry: Any) -> str:
    """One short line for a flipper event (plain string or dict)."""
    if isinstance(entry, str):
        return _oneline(entry)[:40]
    if isinstance(entry, dict):
        for key in ("text", "summary", "label", "title", "name", "action", "type", "kind", "event"):
            value = entry.get(key)
            if isinstance(value, str) and value.strip():
                return _oneline(value)[:40]
    return ""


def _flipper_battery(state: dict) -> str:
    raw = state.get("battery")
    if isinstance(raw, dict):
        raw = raw.get("level", raw.get("pct", raw.get("percent", raw.get("charge"))))
    if raw is None:
        raw = state.get("battery_pct", state.get("battery_level", state.get("batt")))
    if isinstance(raw, bool) or raw is None:
        return ""
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return ""
        try:
            raw = float(text.rstrip("%"))
        except ValueError:
            return text[:12]
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return ""
    if value < 0:
        return ""
    return f"{int(round(value))}%"


def _tile_flipper(shared: dict) -> dict:
    """Flipper Zero tile: RUN connected, FB mock/standby, OPT disabled."""
    state = shared.get("flipper")
    raw_events = shared.get("flipper_events")
    event_list = (
        [item for item in raw_events if item not in (None, "")]
        if isinstance(raw_events, (list, tuple))
        else []
    )
    if not isinstance(state, dict) or not state:
        return _tile(
            "flipper", "FLIPPER", "OPT",
            ["not reporting", "tap for controls"],
            source="flipper",
        )
    if state.get("enabled") is False:
        return _tile(
            "flipper", "FLIPPER", "OPT",
            ["disabled in config", "enable [plugins.flipper]"],
            source="flipper",
        )
    transport = ""
    for key in ("transport", "connection", "link", "interface", "bus"):
        value = state.get(key)
        if isinstance(value, str) and value.strip():
            transport = value.strip().lower()
            break
    if not transport:
        port = state.get("port") or state.get("device")
        if isinstance(port, str) and port.strip():
            low = port.strip().lower()
            transport = "usb" if ("tty" in low or low.startswith("com") or "usb" in low) else low[:12]
    status = ""
    for key in ("status", "state", "mode", "link_state"):
        value = state.get(key)
        if isinstance(value, str) and value.strip():
            status = value.strip().lower()
            break
    mock = bool(state.get("mock") or state.get("simulated") or state.get("standby"))
    mock = mock or any(word in transport for word in _FLIPPER_MOCK_WORDS)
    mock = mock or any(word in status for word in _FLIPPER_MOCK_WORDS)
    offline = any(word in status for word in _FLIPPER_OFFLINE_WORDS)
    offline = offline or any(word in transport for word in _FLIPPER_OFFLINE_WORDS)
    if state.get("connected") is not None:
        connected = bool(state.get("connected"))
    elif state.get("online") is not None:
        connected = bool(state.get("online"))
    else:
        connected = bool(transport or status) and not offline and not mock
    connected = connected and not mock and not offline
    label = _FLIPPER_TRANSPORT_LABELS.get(transport, transport.upper()[:7] if transport else "")
    battery = _flipper_battery(state)
    events_value: int | None = None
    events_field = state.get("events")
    if isinstance(events_field, (list, tuple)):
        events_value = len(events_field)
    elif isinstance(events_field, (int, float)) and not isinstance(events_field, bool):
        events_value = int(events_field)
    for key in ("event_count", "events_count", "events_total"):
        if events_value is None:
            value = state.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                events_value = int(value)
    if events_value is None and event_list:
        events_value = len(event_list)
    last = ""
    for key in ("last_event", "latest_event", "last"):
        last = _flipper_event_text(state.get(key))
        if last:
            break
    if not last and event_list:
        last = _flipper_event_text(event_list[-1])

    if connected:
        tag = "RUN"
        link = f"{label} connected" if label else "connected"
    else:
        tag = "FB"
        if mock or label == "mock":
            link = "mock · standby"
        elif label:
            link = f"{label} standby"
        else:
            link = "standby"
    line1 = f"{link} · {battery}" if battery else link
    count_text = f"{events_value} ev" if events_value is not None else ""
    if last:
        line2 = f"{count_text} · {last}" if count_text else last
    elif count_text:
        line2 = f"{count_text} · idle"
    else:
        line2 = "tap for controls"
    return _tile("flipper", "FLIPPER", tag, [line1, line2], source="flipper")
def _tile_h4x_tools(shared: dict) -> dict:
    """H4X-TOOLS tile: clone build + tool count, deps, last action result."""
    state = shared.get("h4x_tools")
    if not isinstance(state, dict) or not state:
        return _tile(
            "h4x-tools", "H4X-TOOLS", "OPT",
            ["plugin not reporting", "OSINT kit · ip whois port"],
            source="h4x_tools",
        )
    if state.get("enabled") is False:
        return _tile(
            "h4x-tools", "H4X-TOOLS", "OPT",
            ["disabled in config", "enable [plugins.h4x_tools]"],
            source="h4x_tools",
        )
    version = str(state.get("version") or "").strip()
    try:
        tools_n = int(state.get("tools") or 0)
    except (TypeError, ValueError):
        tools_n = 0
    path = str(state.get("path") or "").replace("\\", "/").rstrip("/")
    path_name = path.rsplit("/", 1)[-1] if path else ""
    last_action = state.get("last_action") if isinstance(state.get("last_action"), dict) else None
    action_line = ""
    if last_action:
        act = str(last_action.get("action") or "run")
        msg = str(last_action.get("message") or "").strip()
        action_line = f"last {act}: {msg}" if msg else f"last {act}"
    if state.get("available"):
        head = " · ".join(part for part in (
            f"build {version}" if version else "",
            f"{tools_n} tools" if tools_n else "clone",
            path_name,
        ) if part)
        if state.get("deps") is False:
            return _tile(
                "h4x-tools", "H4X-TOOLS", "FB",
                [head, "deps missing — pip install -r requirements.txt"],
                source="h4x_tools",
            )
        result = action_line or str(state.get("last_result") or "").strip()
        return _tile(
            "h4x-tools", "H4X-TOOLS", "RUN",
            [head, result or "ready · ip whois port wifi", "ip · whois · port · wifi · users"],
            source="h4x_tools",
        )
    if state.get("found"):
        return _tile(
            "h4x-tools", "H4X-TOOLS", "FB",
            [f"clone {path_name or 'found'} needs python3/.venv",
             "fix: bash tools/install_capture_engines.sh"],
            source="h4x_tools",
        )
    return _tile(
        "h4x-tools", "H4X-TOOLS", "FB",
        ["stand-in · no clone found", "git clone vil/H4X-Tools → /opt/loki/h4x-tools"],
        source="h4x_tools",
    )


def _tile_extra(name: str, shared: dict) -> dict:
    """Tile for any other enabled plugin (pet_actions, metasploit_auto, ...)."""
    title = str(name).replace("_", " ").replace("-", " ").upper()[:18] or "PLUGIN"
    record = shared.get(name)
    is_pet = name in ("pet_actions", "pet")
    pet = shared.get("pet") if is_pet and isinstance(shared.get("pet"), dict) else {}
    if is_pet and not isinstance(record, dict):
        record = pet or None
    if isinstance(record, dict) and is_pet and isinstance(pet, dict):
        record = dict(record)
        for key in ("fed", "plays", "mood", "xp", "level"):
            if key in pet and key not in record:
                record[key] = pet[key]
    if isinstance(record, dict):
        if record.get("enabled") is False:
            return _tile(
                name, title, "OPT",
                ["disabled in config", f"enable [plugins.{name}]"],
                source=name,
            )
        lines: list[str] = []
        for key in ("line", "summary", "current_action", "reason", "detail"):
            value = record.get(key)
            if isinstance(value, str) and value.strip():
                lines.append(value.strip())
                break
        if is_pet and ("fed" in record or "plays" in record):
            pet_line = f"fed {record.get('fed', 0)} · plays {record.get('plays', 0)}"
            mood = record.get("mood")
            xp = record.get("xp")
            tail = " · ".join(
                str(bit) for bit in (
                    mood.strip() if isinstance(mood, str) and mood.strip() else "",
                    f"{xp} XP" if xp not in (None, "") else "",
                ) if bit
            )
            lines = [pet_line] + ([tail] if tail else []) + lines
        if not lines:
            bits: list[str] = []
            for key, value in record.items():
                if isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value).strip():
                    bits.append(f"{key} {value}".strip())
                if len(bits) >= 2:
                    break
            lines = bits or ["loaded · no state yet"]
        tag = "RUN"
        for key in ("tag", "state", "status"):
            value = record.get(key)
            if isinstance(value, str) and value.strip():
                tag = _classify({key: value})
                break
        return _tile(name, title, tag, lines[:2], source=name)
    return _tile(name, title, "RUN", ["loaded · state pending"], source=name)


def collect_tiles(shared: Any, renderer_names: Any = ()) -> list[dict]:
    """Build the tile specs (no coordinates yet) for every enabled plugin.

    Order is fixed: display-password, memtemp, network, capture_engines,
    a2c_brain, krawl_honeypot, themes, loki_animation, badusb, flipper, then
    one tile per extra enabled plugin found in shared["plugins"] / registered
    renderer names.
    """
    data = shared if isinstance(shared, dict) else {}
    tiles = [
        _tile_display_password(data),
        _tile_memtemp(data),
        _tile_network(data),
        _tile_capture_engines(data),
        _tile_a2c_brain(data),
        _tile_krawl(data),
        _tile_themes(data),
        _tile_dragon(data),
        _tile_badusb(data),
        _tile_flipper(data),
        _tile_h4x_tools(data),
    ]
    seen = {tile["id"] for tile in tiles}
    for raw in _plugin_names(data, renderer_names):
        name = str(raw).strip()
        if not name or name.lower() in _COVERED_PLUGIN_NAMES or name in seen or name.lower() == "pet":
            continue
        tiles.append(_tile_extra(name, data))
        seen.add(name)
    return tiles


# ---------------------------------------------------------------------------
# Layout + drawing


def layout_tiles(
    tiles: list[dict],
    width: int = 480,
    height: int = 320,
    *,
    top: int = 0,
    bottom: int = 0,
    right: int = 0,
    columns: int | None = None,
    margin: int = MARGIN,
    gap: int = GAP,
) -> list[dict]:
    """Place tiles on a non-overlapping grid inside (top .. height - bottom).

    Two columns up to 8 tiles, three past that, widening to four when rows
    would get shorter than MIN_TILE_HEIGHT.  'right' reserves that many
    pixels on the right edge (the top-right chip dock) so the grid can use
    the full height instead of starting below the whole dock strip.
    Returns copies with x/y/w/h.
    """
    items = [tile for tile in (tiles or []) if isinstance(tile, dict)]
    n = len(items)
    if n == 0:
        return []
    width = max(1, int(width))
    height = max(1, int(height))
    top = max(0, int(top))
    bottom = max(0, int(bottom))
    right = max(0, int(right))
    margin = max(0, int(margin))
    gap = max(0, int(gap))
    if columns is None:
        columns = 2 if n <= 8 else 3
    columns = max(1, min(int(columns), n))
    avail_w = max(1, width - 2 * margin - right)
    avail_h = max(1, height - top - bottom - 2 * margin)
    while columns < min(4, n):
        rows = (n + columns - 1) // columns
        if (avail_h - (rows - 1) * gap) // max(1, rows) >= MIN_TILE_HEIGHT:
            break
        columns += 1
    rows = (n + columns - 1) // columns
    row_h = max(1, (avail_h - (rows - 1) * gap) // rows)
    col_w = max(1, (avail_w - (columns - 1) * gap) // columns)
    placed: list[dict] = []
    for index, tile in enumerate(items):
        row, col = divmod(index, columns)
        x = margin + col * (col_w + gap)
        y = top + margin + row * (row_h + gap)
        entry = dict(tile)
        entry.update({
            "x": int(x), "y": int(y), "w": int(col_w), "h": int(row_h),
            "col": col, "row": row, "cols": columns, "rows": rows,
            "page": tile.get("page", TILE_PAGE),
        })
        placed.append(entry)
    return placed


def _font(size: int, bold: bool = False) -> Any:
    size = max(6, int(size))
    key = (size, bool(bold))
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    loaded = None
    if ImageFont is not None:
        names = ("DejaVuSans-Bold.ttf", "DejaVuSans.ttf") if bold else ("DejaVuSans.ttf",)
        for name in names:
            try:
                loaded = ImageFont.truetype(name, size)
                break
            except Exception:
                continue
        if loaded is None:
            try:
                loaded = ImageFont.load_default(size=size)
            except TypeError:
                try:
                    loaded = ImageFont.load_default()
                except Exception:
                    loaded = None
            except Exception:
                loaded = None
    _FONT_CACHE[key] = loaded
    return loaded


def _text_length(draw: Any, text: str, font: Any) -> int:
    try:
        return int(draw.textlength(str(text), font=font))
    except Exception:
        return 6 * len(str(text))


def _fit(draw: Any, text: str, font: Any, max_px: int) -> str:
    text = str(text)
    if max_px <= 0:
        return ""
    if _text_length(draw, text, font) <= max_px:
        return text
    cut = text
    while cut and _text_length(draw, cut + "…", font) > max_px:
        cut = cut[:-1]
    return (cut + "…") if cut else "…"


def _draw_text(draw: Any, xy: tuple[int, int], text: str, font: Any, fill: Any) -> None:
    try:
        draw.text(xy, text, font=font, fill=fill)
    except Exception:
        try:
            draw.text(xy, str(text).encode("ascii", "replace").decode("ascii"), font=font, fill=fill)
        except Exception:
            pass


def draw_tiles(image: Any, tiles: list[dict]) -> Any:
    """Draw every placed tile (rounded panel, accent bar, title, tag, lines)."""
    if image is None or ImageDraw is None:
        return image
    try:
        draw = ImageDraw.Draw(image)
    except Exception:
        return image
    for tile in tiles or []:
        if not isinstance(tile, dict):
            continue
        try:
            x, y, w, h = int(tile["x"]), int(tile["y"]), int(tile["w"]), int(tile["h"])
        except (KeyError, TypeError, ValueError):
            continue
        if w < 4 or h < 4:
            continue
        accent = tuple(tile.get("color") or TAG_COLORS["RUN"])
        outline = tuple(max(0, int(c) // 2) for c in accent[:3])
        try:
            draw.rounded_rectangle((x, y, x + w - 1, y + h - 1), radius=4, fill=PANEL, outline=outline)
        except Exception:
            try:
                draw.rectangle((x, y, x + w - 1, y + h - 1), fill=PANEL)
            except Exception:
                continue
        try:
            draw.rectangle((x, y + 2, x + 2, y + h - 3), fill=accent)
        except Exception:
            pass
        title_font = _font(10 if h >= 30 else 8, bold=True)
        tag_font = _font(8)
        body_font = _font(9 if h < 56 else 10)
        title = str(tile.get("title") or tile.get("id") or "")
        tag = str(tile.get("tag") or "")
        tag_w = _text_length(draw, tag, tag_font)
        inner_x = x + 7
        title_max = max(8, w - 12 - tag_w - 4)
        _draw_text(draw, (inner_x, y + 2), _fit(draw, title, title_font, title_max), title_font, accent)
        if tag:
            _draw_text(draw, (x + w - tag_w - 4, y + 3), tag, tag_font, accent)
        line_h = 11 if h >= 56 else 10
        ty = y + (15 if h >= 30 else 12)
        for index, line in enumerate(tile.get("lines") or []):
            if ty + line_h > y + h - 1:
                break
            fitted = _fit(draw, str(line), body_font, max(8, w - 12))
            color = (255, 255, 255) if index == 0 else LINE_COLOR
            _draw_text(draw, (inner_x, ty), fitted, body_font, color)
            ty += line_h
    return image


def render_tiles(
    shared: Any,
    width: int = 480,
    height: int = 320,
    *,
    renderer_names: Any = (),
    top: int = 0,
    bottom: int = 0,
    right: int = 0,
    columns: int | None = None,
    frame: Any = None,
    background: Any = BACKGROUND,
    margin: int = MARGIN,
    gap: int = GAP,
) -> tuple[Any, list[dict]]:
    """Compose the tools-page tile grid. Returns (frame, placed tiles)."""
    specs = collect_tiles(shared, renderer_names)
    placed = layout_tiles(
        specs, width, height,
        top=top, bottom=bottom, right=right, columns=columns, margin=margin, gap=gap,
    )
    if Image is None:
        return frame, placed
    if frame is None:
        frame = Image.new("RGB", (max(1, int(width)), max(1, int(height))), tuple(background))
    draw_tiles(frame, placed)
    return frame, placed


def render_tools_page(ui: Any, shared: Any, chips: Any = None) -> tuple[Any, list[dict]]:
    """One-call tools-page composer for LokiUI._render_tools_page.

    Reads width/height and the registered renderer names straight off *ui*,
    reserves the bottom strip (page arrows + status bar), and keeps the tile
    grid clear of the top-right chip dock: when the UI can measure the dock
    (`ui._dock_width(chips)`) the grid starts at the top and stops that many
    pixels short of the right edge; otherwise it falls back to reserving the
    whole dock-height strip at the top (`ui._dock_offset(chips)`).  The page
    only needs:

        frame, self._tiles = render_tools_page(self, shared, chips)
        self._page_lines["tools"] = tiles_to_lines(self._tiles)
        return frame
    """
    width = int(getattr(ui, "width", 480) or 480)
    height = int(getattr(ui, "height", 320) or 320)
    top = 0
    right = 0
    dock_width = getattr(ui, "_dock_width", None)
    if callable(dock_width):
        try:
            right = int(dock_width(chips or []))
        except Exception:
            right = 0
    if right <= 0:
        dock_offset = getattr(ui, "_dock_offset", None)
        if callable(dock_offset):
            try:
                top = int(dock_offset(chips or []))
            except Exception:
                top = 0
    pages = getattr(ui, "pages", None) or ()
    bottom = 18 if len(pages) > 1 else 4
    if getattr(ui, "_show_status", False) and getattr(ui, "_status", ""):
        bottom += 16
    renderers = getattr(ui, "_renderers", None) or {}
    names = list(renderers.keys()) if isinstance(renderers, dict) else list(renderers)
    return render_tiles(
        shared, width, height, renderer_names=names, top=top, bottom=bottom,
        right=right,
    )


def tiles_to_lines(tiles: list[dict]) -> list[str]:
    """Readable text lines (one per tile) for ui.page_lines()/tests/debug."""
    lines: list[str] = []
    for tile in tiles or []:
        if not isinstance(tile, dict):
            continue
        body = " | ".join(str(item) for item in (tile.get("lines") or []))
        lines.append(f"{tile.get('tag', 'FB')} {str(tile.get('id', 'tile')):<16} {body}".rstrip())
    return lines


def tile_records(tiles: list[dict]) -> list[dict]:
    """JSON-friendly copy of placed tiles for ui.state["tiles"]."""
    records: list[dict] = []
    for tile in tiles or []:
        if not isinstance(tile, dict):
            continue
        records.append({
            "id": tile.get("id"),
            "title": tile.get("title"),
            "tag": tile.get("tag"),
            "color": list(tile.get("color") or ()),
            "lines": list(tile.get("lines") or []),
            "text": tile.get("text", ""),
            "x": tile.get("x"),
            "y": tile.get("y"),
            "w": tile.get("w"),
            "h": tile.get("h"),
            "col": tile.get("col"),
            "row": tile.get("row"),
            "cols": tile.get("cols"),
            "rows": tile.get("rows"),
            "page": tile.get("page", TILE_PAGE),
        })
    return records


def tile_at(tiles: list[dict], x: Any, y: Any) -> dict | None:
    """Return the tile containing screen point (x, y), or None."""
    try:
        px, py = float(x), float(y)
    except (TypeError, ValueError):
        return None
    for tile in tiles or []:
        if not isinstance(tile, dict):
            continue
        try:
            tx, ty, tw, th = float(tile["x"]), float(tile["y"]), float(tile["w"]), float(tile["h"])
        except (KeyError, TypeError, ValueError):
            continue
        if tx <= px < tx + tw and ty <= py < ty + th:
            return tile
    return None


__all__ = [
    "ACCENTS",
    "BACKGROUND",
    "GAP",
    "KNOWN_TILE_IDS",
    "MARGIN",
    "TAG_COLORS",
    "TILE_PAGE",
    "collect_tiles",
    "draw_tiles",
    "layout_tiles",
    "render_tiles",
    "render_tools_page",
    "tile_at",
    "tile_records",
    "tiles_to_lines",
]
