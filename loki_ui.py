"""Shared Loki screen compositor and pwnagotchi-compatible UI shim.

Loki plugins previously had no common place to draw: the dragon plugin opened
its own display, while pwnagotchi-style plugins (e.g. `display-password.py`)
expected a `ui` object with `set`/`add_element`/`update` and never got one.
`LokiUI` gives every plugin one shared screen:

* renderers register `fn(width, height) -> PIL.Image | None` with a priority;
  the highest-priority renderer that returns an image owns the frame,
* pwnagotchi-style widgets (`ui.add_element`, `ui.set`, `ui.update`) are
  drawn on top of that frame,
* a one-line status bar can be set by any plugin (`ui.set_status`).

On top of that the compositor manages a small page layer and a scene switch:

* scene (`[plugins.display] scene`): "theme" (default, theme backdrop only),
  "dragon" (dragon over black, no theme), "both" (theme + transparent dragon),
  or "rotate" (cycles theme -> dragon -> both every rotate_seconds).  The
  dashboard Scene picker (`POST /api/scene` -> `set_scene`) switches it live;
  `config.toml` holds the value the compositor boots with.
* pages (`pages`, `start_page`, `touch_swipe`): "scene" (dragon + FEED/PLAY
  buttons), "brain" (A2C reward breakdown + pet + chips), "tools" (plugin
  tiles: display-password, memtemp, IP, engines, A2C, Krawl, theme, dragon,
  BadUSB and Flipper + every engine/plugin with its RUN / FB / OPT / HW
  state, reason and one-step fix; tapping the FLIPPER tile opens the Flipper
  controls overlay) and "krawl" (attacker world map + recent entries).  The old
  "stats" page name is accepted as an alias for "brain".  Touch swipe
  left/right and tap advance pages; tapping a scene button feeds/plays with
  Loki, and pages auto-rotate only when rotate_seconds > 0.
* the cracked-AP card and one-shot dragon alerts are temporary interrupts on
  top of the chosen page, and the top-right chip dock stays visible everywhere.

Frames are pushed into the shared `LokiDisplay` (framebuffer or Tk preview
window).  Everything degrades to a no-op when Pillow or the display is absent.
"""

from __future__ import annotations

import inspect
import logging
import os
import re
import sys
import threading
import time
from typing import Any, Callable

logger = logging.getLogger("loki.ui")

try:  # Pillow is optional on headless installs
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # pragma: no cover - exercised only without Pillow
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]

BLACK = 0

SCENES = ("theme", "dragon", "both", "rotate")
PAGE_NAMES = ("scene", "brain", "tools", "krawl")
DEFAULT_PAGES = ("scene", "brain", "tools", "krawl")
PAGE_ALIASES = {
    "stats": "brain",
    "a2c": "brain",
    "game": "scene",
    "map": "krawl",
    "crawl": "krawl",
}
PANEL_RENDERERS = ("capture_engines", "a2c_brain")
HARDWARE_ONLY_ENGINES = ("marauder",)
SCENE_BUTTONS = ("feed", "play")
BUTTON_LABELS = {"feed": "FEED", "play": "PLAY"}
# Flipper Zero tools-page overlay: action ids (sent to shared_state
# ["flipper_action"]) and their button labels, left to right before X.
FLIPPER_ACTIONS = ("scan", "subghz", "nfc", "ir", "rfid", "feed", "play", "sync")
FLIPPER_LABELS = {
    "scan": "SCAN",
    "subghz": "SUBGHZ",
    "nfc": "NFC",
    "ir": "IR",
    "rfid": "RFID",
    "feed": "FEED",
    "play": "PLAY",
    "sync": "SYNC",
}
FLIPPER_ACCENT = (255, 170, 60)
FLIPPER_FILL = (26, 20, 12)
FLIPPER_BUTTON_FILL = (34, 26, 16)
FLIPPER_BUTTON_EDGE = (128, 92, 44)
BUTTON_FILL = (18, 28, 44)
BUTTON_EDGE = (120, 225, 165)
PAGE_STRIP_COLOR = (150, 180, 220)
TAG_COLORS = {
    "RUN": (90, 235, 140),
    "FB": (255, 190, 80),
    "OPT": (130, 190, 255),
    "HW": (200, 150, 255),
}

# Touchscreen input codes (linux/input-event-codes.h, ADS7846/XPT2046).
EV_KEY = 0x01
EV_ABS = 0x03
BTN_TOUCH = 0x14A
ABS_X = 0x00
ABS_Y = 0x01
ABS_PRESSURE = 0x18


class _DefaultFont:
    """Small Pillow font wrapper with a pwnagotchi-like `getbbox` method."""

    def __init__(self, size: int = 12) -> None:
        self.size = int(size)
        self._font = None
        if ImageFont is not None:
            try:
                self._font = ImageFont.load_default(size=self.size)
            except TypeError:
                try:
                    self._font = ImageFont.load_default()
                except Exception:  # pragma: no cover
                    self._font = None
            except Exception:  # pragma: no cover
                self._font = None

    def getbbox(self, text: Any) -> tuple[int, int, int, int]:
        if self._font is not None:
            try:
                return tuple(self._font.getbbox(str(text)))  # type: ignore[return-value]
            except Exception:
                pass
        return (0, 0, max(1, len(str(text))) * 6, self.size)


class _FontsNamespace:
    """Stand-in for `pwnagotchi.ui.fonts`."""

    def __init__(self) -> None:
        self.Small = _DefaultFont(11)
        self.Medium = _DefaultFont(14)
        self.Bold = _DefaultFont(14)
        self.Huge = _DefaultFont(20)


fonts = _FontsNamespace()


class Widget:
    """Minimal pwnagotchi `Widget` replacement."""

    def __init__(self, color: Any = BLACK) -> None:
        self.color = color
        self.xy = (0, 0, 1, 1)
        self.state = True
        self.value: Any = None
        self.image: Any = None
        self.event_handler: str | None = None
        self.click_url: str | None = None

    def draw(self, canvas: Any, drawer: Any) -> None:  # pragma: no cover - overridden
        """Draw this widget onto *canvas* using *drawer*."""

    def set_click_url(self, url: str) -> None:
        self.click_url = url


class Text(Widget):
    """Minimal pwnagotchi `Text` replacement."""

    def __init__(
        self,
        color: Any = BLACK,
        value: str = "",
        position: tuple[int, int] = (0, 0),
        font: Any = None,
    ) -> None:
        super().__init__(color)
        self.value = value
        self.position = position
        self.xy = position
        self.font = font if font is not None else fonts.Small

    def draw(self, canvas: Any, drawer: Any) -> None:
        if not self.value or Image is None:
            return
        font = getattr(self.font, "_font", None)
        try:
            drawer.text(
                tuple(self.position),
                str(self.value),
                font=font,
                fill=(255, 255, 255),
            )
        except Exception:
            # A default font may reject exotic glyphs; fall back to ASCII.
            try:
                drawer.text(
                    tuple(self.position),
                    str(self.value).encode("ascii", "replace").decode("ascii"),
                    font=font,
                    fill=(255, 255, 255),
                )
            except Exception:
                logger.debug("Text widget draw failed", exc_info=True)


def _display_config(config: Any) -> dict:
    """Merge `[display]`, `[ui.display]` and `[plugins.display]` sections."""
    merged: dict = {}
    if not isinstance(config, dict):
        return merged
    ui = config.get("ui")
    plugins_section = config.get("plugins")
    for section in (
        config.get("display"),
        ui.get("display") if isinstance(ui, dict) else None,
        plugins_section.get("display") if isinstance(plugins_section, dict) else None,
    ):
        if isinstance(section, dict):
            merged.update(section)
    return merged


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off", ""):
            return False
    return default


def _normalize_scene(value: Any) -> str:
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in SCENES:
            return lowered
    return "theme"


def _canonical_page(value: Any) -> str | None:
    """Resolve a page name (or legacy alias such as "stats") to PAGE_NAMES."""
    name = str(value or "").strip().lower()
    name = PAGE_ALIASES.get(name, name)
    return name if name in PAGE_NAMES else None


def _normalize_pages(value: Any) -> list[str]:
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


def _parse_start_page(value: Any, pages: list[str]) -> int:
    if isinstance(value, bool) or not pages:
        return 0
    if isinstance(value, int):
        return value % len(pages)
    if isinstance(value, str):
        name = _canonical_page(value)
        if name in pages:
            return pages.index(name)
        if value.strip().isdigit():
            return int(value.strip()) % len(pages)
    return 0


# State/status vocabulary shared by the TFT pages and the chip dock.

_TAG_ALIASES = {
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


def sanitize_terms(text: Any) -> str:
    """Drop the words "missing"/"unconfigured" from on-screen text."""
    value = "" if text is None else str(text)
    value = re.sub(r"\bmissing\b", "fb", value, flags=re.IGNORECASE)
    value = re.sub(r"\bunconfigured\b", "opt", value, flags=re.IGNORECASE)
    return value


def _classify_state(value: Any) -> str | None:
    if isinstance(value, str):
        return _TAG_ALIASES.get(value.strip().lower())
    return None


def _first_text(record: dict, keys: tuple[str, ...]) -> str:
    for key in keys:
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def classify_engine(name: Any, record: Any) -> tuple[str, str, str]:
    """Return (tag, reason, fix) for one capture-engine record.

    Tag is one of RUN / FB / OPT / HW and never blank; reason is always a
    short non-blank line; fix is the one-step command/action (blank for RUN).
    Works with the new shared_state shape (state/reason/fix, summary keys
    running/degraded/optional/hardware) and the older status/install shape.
    """
    rec = record if isinstance(record, dict) else {}
    engine = str(name or rec.get("name") or "engine").strip() or "engine"
    raw_state = ""
    tag = None
    for key in ("tag", "bucket", "state", "status", "kind"):
        value = rec.get(key)
        if isinstance(value, str) and value.strip():
            candidate = _classify_state(value)
            if candidate is not None:
                raw_state = value.strip().lower()
                tag = candidate
                break
    hardware_only = (
        bool(rec.get("hardware_only") or rec.get("requires_hardware"))
        or engine.lower() in HARDWARE_ONLY_ENGINES
        or str(rec.get("mode", "")).strip().lower() == "hardware"
    )
    if raw_state == "missing" and hardware_only:
        tag = "HW"
    if tag is None:
        tag = "FB"

    reason = sanitize_terms(
        _first_text(rec, ("reason", "detail", "message", "last_result", "last_error"))
    )
    if not reason:
        if tag == "RUN":
            pid = rec.get("pid")
            if pid not in (None, ""):
                reason = f"pid {pid}"
            elif raw_state == "idle":
                reason = "scheduled"
            else:
                reason = "running"
        elif tag == "FB":
            if raw_state == "missing":
                reason = "needs install"
            elif raw_state in ("restarting", "waiting"):
                reason = f"{raw_state} — retrying"
            elif raw_state in ("error", "failed"):
                reason = "last run failed"
            else:
                reason = "standby"
        elif tag == "OPT":
            if raw_state == "disabled":
                reason = "disabled in config"
            else:
                reason = "local mode; cloud optional"
        else:
            reason = "ESP32 not attached" if hardware_only else "hardware not attached"

    fix = sanitize_terms(_first_text(rec, ("fix", "fix_command", "hint")))
    if not fix and tag != "RUN":
        install = sanitize_terms(_first_text(rec, ("install",)))
        if tag == "FB":
            fix = install or "bash tools/install_capture_engines.sh"
        elif tag == "OPT":
            if engine == "wpa_sec":
                fix = "set [plugins.capture_engines.engines.wpa_sec] api_key"
            elif engine == "onlinehashcrack":
                fix = "set [plugins.capture_engines.engines.onlinehashcrack] email"
            else:
                fix = f"set enabled = true in [plugins.capture_engines.engines.{engine}]"
        elif tag == "HW":
            port = rec.get("port") or rec.get("device") or "/dev/ttyUSB0"
            fix = f"attach ESP32 on {port}" if engine == "marauder" else "attach hardware"
    return tag, reason, fix


def _engine_items(shared: Any) -> list[tuple[str, dict]]:
    if not isinstance(shared, dict):
        return []
    state = shared.get("capture_engines")
    items: list[tuple[str, dict]] = []
    if isinstance(state, dict):
        engines = state.get("engines")
        if isinstance(engines, dict):
            for name, record in engines.items():
                items.append((str(name), record if isinstance(record, dict) else {}))
    return items


def capture_counts(shared: Any) -> dict:
    """Count engines as run / fb / opt / hw — never a missing bucket."""
    counts = {"run": 0, "fb": 0, "opt": 0, "hw": 0, "total": 0}
    if not isinstance(shared, dict):
        return counts
    state = shared.get("capture_engines")
    if not isinstance(state, dict):
        return counts
    engines = state.get("engines")
    if isinstance(engines, dict) and engines:
        for name, record in engines.items():
            tag, _reason, _fix = classify_engine(name, record)
            counts[tag.lower()] += 1
        counts["total"] = sum(counts[key] for key in ("run", "fb", "opt", "hw"))
        return counts
    summary = state.get("summary")
    if isinstance(summary, dict):
        def _num(key: str) -> int:
            try:
                return max(0, int(float(summary.get(key, 0) or 0)))
            except (TypeError, ValueError):
                return 0

        counts["run"] = _num("running") + _num("run") + _num("ok")
        counts["fb"] = (
            _num("degraded") + _num("fallback") + _num("fb") + _num("missing")
            + _num("error") + _num("failed")
        )
        counts["opt"] = _num("optional") + _num("opt") + _num("unconfigured") + _num("disabled")
        counts["hw"] = _num("hardware") + _num("hw")
        counts["total"] = sum(counts[key] for key in ("run", "fb", "opt", "hw")) or _num("total")
    return counts


def count_text(counts: dict) -> str:
    """Compact count phrase such as `12 run 1 opt` (never a missing count)."""
    parts = [f"{int(counts.get('run', 0))} run"]
    for key in ("fb", "opt", "hw"):
        value = int(counts.get(key, 0) or 0)
        if value:
            parts.append(f"{value} {key}")
    return " ".join(parts)


def _plugin_items(shared: Any, renderer_names: Any = ()) -> list[tuple[str, str, str, str]]:
    if not isinstance(shared, dict):
        return []
    names: list[str] = []
    plugins = shared.get("plugins")
    if isinstance(plugins, list):
        for entry in plugins:
            if isinstance(entry, dict):
                name = entry.get("name")
                if name:
                    names.append(str(name))
            elif isinstance(entry, str) and entry:
                names.append(entry)
    elif isinstance(plugins, dict):
        for key in plugins:
            names.append(str(key))
    known = ("a2c_brain", "capture_engines", "display-password", "krawl_honeypot", "loki_animation", "themes", "flipper")
    for key in known:
        if key not in names and (key in shared or key in renderer_names):
            names.append(key)
    rows: list[tuple[str, str, str, str]] = []
    seen: set[str] = set()
    for name in names:
        lowered = name.strip().lower()
        if not lowered or lowered in seen or lowered in ("ui", "system", "logs", "krawl", "dragon"):
            continue
        seen.add(lowered)
        tag, reason, fix = _plugin_row(name, shared)
        rows.append((name, tag, reason, fix))
    return rows


def _plugin_row(name: str, shared: dict) -> tuple[str, str, str]:
    state = shared.get(name)
    if name == "krawl_honeypot" and not isinstance(state, dict):
        state = shared.get("krawl")
    if name == "themes":
        if isinstance(state, dict) and state.get("active"):
            return "RUN", f"theme {state['active']}", ""
        return "OPT", "themes plugin idle", "enable [plugins.themes]"
    if name == "a2c_brain":
        if not isinstance(state, dict):
            return "OPT", "brain not reporting", "set [plugins.a2c_brain] enabled = true"
        if state.get("enabled") is False:
            return "OPT", "disabled in config", "set [plugins.a2c_brain] enabled = true"
        action = str(state.get("current_action", "idle") or "idle")
        try:
            pct = int(round(float(state.get("confidence", 0.0) or 0.0) * 100))
        except (TypeError, ValueError):
            pct = 0
        steps = state.get("steps", 0)
        source = state.get("source", "none")
        return "RUN", f"{action} {pct}% · {steps} steps · src {source}", ""
    if name == "krawl_honeypot":
        if isinstance(state, dict) and state.get("online"):
            return (
                "RUN",
                f"online · {state.get('honeypot_triggers', 0)} hits · {state.get('credentials_captured', 0)} creds",
                "",
            )
        return "FB", "honeypot offline", "start krawl on http://127.0.0.1:5000"
    if name == "loki_animation":
        if isinstance(state, dict) and state.get("stage"):
            mood = "alert" if (state.get("scared") or state.get("alert")) else str(state.get("mood") or "calm")
            return "RUN", f"stage {state.get('stage')} · L{state.get('level', 1)} · {mood}", ""
        return "OPT", "dragon idle or disabled", "set [plugins.loki_animation] enabled = true"
    if name == "capture_engines":
        if isinstance(state, dict) and capture_counts(shared).get("total"):
            counts = capture_counts(shared)
            tag = "RUN" if (counts["fb"] == 0 and counts["hw"] == 0) else "FB"
            return tag, count_text(counts), "see engines above"
        return "OPT", "capture supervisor idle", "enable [plugins.capture_engines]"
    if name == "display-password":
        return "RUN", "watching potfiles for cracks", ""
    if name == "flipper":
        view = flipper_snapshot(shared)
        if not view["present"]:
            return "OPT", "flipper not reporting", "enable [plugins.flipper]"
        if not view["enabled"]:
            return "OPT", "disabled in config", "set [plugins.flipper] enabled = true"
        reason = f"{view['line']} · {view['event_line']}".strip(" ·")
        return view["tag"], reason, ""
    return "RUN", "loaded", ""


def _has_page_data(shared: Any) -> bool:
    if not isinstance(shared, dict):
        return False
    for key in (
        "capture_engines", "a2c_brain", "krawl_honeypot", "krawl", "themes",
        "loki_animation", "plugins", "tools", "krawl_map", "pet", "system",
        "display-password", "memtemp", "tiles", "badusb", "flipper",
        "flipper_events",
    ):
        value = shared.get(key)
        if isinstance(value, dict) and value:
            return True
        if isinstance(value, list) and value:
            return True
    return False


def _points(value: Any) -> float | None:
    """Numeric points from one reward term; None for booleans, junk or text."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if number == number else None  # drop NaN
    if isinstance(value, dict):
        for key in ("value", "points", "amount", "score", "reward", "delta"):
            if key in value:
                return _points(value.get(key))
    return None


def _reward_terms(state: Any) -> list[tuple[str, float]]:
    """Return (term, points) rows from an a2c_brain reward breakdown snapshot.

    Reads the first breakdown container present: reward_breakdown, breakdown,
    reward_terms, terms, last_breakdown or reward.  Accepts either a mapping
    {term: points} (optionally wrapped as {"terms": ...}) or a list of
    {"name"/"term"/"key": ..., "value"/"points"/"amount": ...} dicts, so the
    brain can rename its keys without blanking the BRAIN page.
    """
    if not isinstance(state, dict):
        return []
    for key in ("reward_breakdown", "breakdown", "reward_terms", "terms", "last_breakdown", "reward"):
        container = state.get(key)
        if isinstance(container, dict):
            inner = container.get("terms")
            source = inner if isinstance(inner, (dict, list, tuple)) else container
            if isinstance(source, dict):
                terms: list[tuple[str, float]] = []
                for name, value in source.items():
                    label = str(name).strip()
                    if not label or label.lower() in ("total", "sum", "reward", "clip", "reward_clip", "ts"):
                        continue
                    points = _points(value)
                    if points is not None:
                        terms.append((label, points))
                if terms:
                    return terms
            elif isinstance(source, (list, tuple)):
                terms = _reward_term_list(source)
                if terms:
                    return terms
        elif isinstance(container, (list, tuple)):
            terms = _reward_term_list(container)
            if terms:
                return terms
    return []


def _reward_term_list(entries: Any) -> list[tuple[str, float]]:
    terms: list[tuple[str, float]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        label = _first_text(entry, ("name", "term", "key", "label", "source", "id"))
        points = _points(
            entry.get(
                "value",
                entry.get("points", entry.get("amount", entry.get("reward", entry.get("score")))),
            )
        )
        if label and points is not None:
            terms.append((label, points))
    return terms


_LOCAL_IP_CACHE: dict = {"at": None, "ips": []}
_LOCAL_IP_TTL = 30.0


def local_ips(now: float | None = None) -> list[str]:
    """Best-effort non-loopback IPv4 addresses of this host (cached 30 s).

    The UDP connect picks the outbound interface without sending a packet;
    getaddrinfo adds any other addresses for the hostname.  Never raises.
    """
    import socket

    now = time.monotonic() if now is None else float(now)
    cached_at = _LOCAL_IP_CACHE.get("at")
    if cached_at is not None and cached_at <= now and (now - cached_at) < _LOCAL_IP_TTL:
        return list(_LOCAL_IP_CACHE.get("ips") or [])
    ips: list[str] = []
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("10.255.255.255", 1))
            address = sock.getsockname()[0]
            if address and not address.startswith("127.") and address not in ips:
                ips.append(address)
        finally:
            sock.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = info[4][0]
            if address and not address.startswith("127.") and address not in ips:
                ips.append(address)
    except OSError:
        pass
    _LOCAL_IP_CACHE["at"] = now
    _LOCAL_IP_CACHE["ips"] = ips
    return list(ips)


def host_ip_text(shared: Any, now: float | None = None) -> str:
    """IP address line for the IP tile: system['ip'/'ips'] then a local probe."""
    system = shared.get("system") if isinstance(shared, dict) else None
    ips: list[str] = []
    if isinstance(system, dict):
        raw_ips = system.get("ips")
        if isinstance(raw_ips, (list, tuple)):
            ips.extend(str(item) for item in raw_ips if str(item).strip())
        primary = system.get("ip")
        if isinstance(primary, str) and primary.strip() and primary.strip() not in ips:
            ips.insert(0, primary.strip())
    if not ips:
        ips = local_ips(now)
    if not ips:
        return "no ip"
    text = ips[0]
    if len(ips) > 1:
        text += f" +{len(ips) - 1}"
    return text


# Scene companion + live control overlay (nameplate, status bubble, actor bots)

COMPANION_PANEL_FILL = (12, 18, 30)
COMPANION_PANEL_EDGE = (120, 225, 165)
COMPANION_BUBBLE_FILL = (18, 26, 42)
COMPANION_TEXT = (238, 246, 255)
COMPANION_MUTED = (156, 178, 204)
COMPANION_BRAIN_TEXT = (150, 205, 255)
CONTROL_PILL_FILL = (14, 22, 36)
CONTROL_PILL_EDGE = (120, 225, 165)
CONTROL_PILL_TEXT = (225, 250, 235)
CONTROL_PILL_ACTIVE_FILL = (56, 170, 110)
CONTROL_PILL_ACTIVE_EDGE = (200, 255, 222)
CONTROL_PILL_ACTIVE_TEXT = (8, 16, 24)
CONTROL_PILL_OFF_EDGE = (74, 86, 104)
CONTROL_PILL_OFF_TEXT = (118, 130, 150)
ACTOR_DOT_COLORS = (
    (120, 225, 165),
    (130, 190, 255),
    (255, 190, 80),
    (200, 150, 255),
)
CONTROL_PILL_MIN_W = 30
CONTROL_PILL_H = 18
MAX_ACTOR_DOTS = 4
MAX_CONTROL_PILLS = 4
COMPANION_REACTION_SECONDS = 3.0


def _num_int(value: Any) -> int | None:
    """Coerce a shared_state value to int; None for junk, bools and NaN."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value.strip()))
        except (TypeError, ValueError):
            return None
    return None


def _num_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if out != out or out in (float("inf"), float("-inf")):
        return None
    return out


def _plain_text(value: Any, limit: int = 24) -> str:
    """Single-line, sanitized, length-capped on-screen text."""
    if not isinstance(value, str):
        return ""
    text = sanitize_terms(" ".join(value.split())).strip()
    if len(text) > limit:
        text = text[: max(1, limit - 1)].rstrip() + "…"
    return text


_FLIPPER_MOCK_WORDS = ("mock", "simulated", "simulation", "standby", "demo", "fake", "loopback")
_FLIPPER_OFFLINE_WORDS = ("offline", "disconnected", "not connected", "absent", "down")
_FLIPPER_LABELS_BY_TRANSPORT = {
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


def _flipper_event_text(entry: Any, limit: int = 42) -> str:
    """One short line for a flipper event (plain string or dict)."""
    if isinstance(entry, str):
        return _plain_text(entry, limit)
    if isinstance(entry, dict):
        for key in ("text", "summary", "label", "title", "name", "action", "type", "kind", "event"):
            value = entry.get(key)
            if isinstance(value, str) and value.strip():
                return _plain_text(value, limit)
    return ""


def _flipper_battery_text(state: dict) -> str:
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
            return _plain_text(text, 12)
    value = _num_float(raw)
    if value is None or value < 0:
        return ""
    return f"{int(round(value))}%"


def flipper_snapshot(shared: Any) -> dict:
    """Normalise shared_state["flipper"] + ["flipper_events"] for the screen.

    Tolerant of every shape the bridge plugin may publish: returns
    {present, enabled, connected, mock, transport, label, battery, events,
     last_event, tag, line, event_line, events_list}.  tag is RUN when the
    Flipper is connected, FB for mock/standby, OPT when disabled or when no
    plugin is reporting.
    """
    data = shared if isinstance(shared, dict) else {}
    state = data.get("flipper") if isinstance(data.get("flipper"), dict) else {}
    raw_events = data.get("flipper_events")
    events_list: list[str] = []
    if isinstance(raw_events, (list, tuple)):
        for entry in raw_events[-24:]:
            text = _flipper_event_text(entry)
            if text:
                events_list.append(text)
    events_field = state.get("events") if state else None
    if isinstance(events_field, (list, tuple)):
        for entry in events_field[-24:]:
            text = _flipper_event_text(entry)
            if text and text not in events_list:
                events_list.append(text)
    base = {
        "present": bool(state),
        "enabled": state.get("enabled") is not False if state else False,
        "connected": False,
        "mock": False,
        "transport": "",
        "label": "",
        "battery": "",
        "events": None,
        "last_event": "",
        "tag": "OPT",
        "line": "not reporting",
        "event_line": "tap for controls",
        "events_list": events_list[-8:],
    }
    if not state:
        return base
    if state.get("enabled") is False:
        base["line"] = "disabled in config"
        base["event_line"] = "enable [plugins.flipper]"
        return base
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
    label = _FLIPPER_LABELS_BY_TRANSPORT.get(transport, transport.upper()[:7] if transport else "")
    battery = _flipper_battery_text(state)
    events_value: int | None = None
    if isinstance(events_field, (list, tuple)):
        events_value = len(events_field)
    elif isinstance(events_field, (int, float)) and not isinstance(events_field, bool):
        events_value = int(events_field)
    for key in ("event_count", "events_count", "events_total"):
        if events_value is None:
            value = state.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                events_value = int(value)
    if events_value is None and events_list:
        events_value = len(events_list)
    last = ""
    for key in ("last_event", "latest_event", "last"):
        last = _flipper_event_text(state.get(key))
        if last:
            break
    if not last and events_list:
        last = events_list[-1]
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
    line = f"{link} · {battery}" if battery else link
    count_text = f"{events_value} ev" if events_value is not None else ""
    if last:
        event_line = f"{count_text} · {last}" if count_text else last
    elif count_text:
        event_line = f"{count_text} · idle"
    else:
        event_line = "tap for controls"
    base.update({
        "enabled": True,
        "connected": connected,
        "mock": mock,
        "transport": transport,
        "label": label,
        "battery": battery,
        "events": events_value,
        "last_event": last,
        "tag": tag,
        "line": line,
        "event_line": event_line,
    })
    return base


def _scene_brain(brain: Any, companion_brain: Any) -> dict | None:
    """Compact {"actor","updates","value","best"} from companion.brain or
    shared_state["companion_brain"]; None when neither carries usable data."""
    cb = companion_brain if isinstance(companion_brain, dict) else {}
    source = brain if isinstance(brain, dict) else {}
    actors = cb.get("actors") if isinstance(cb.get("actors"), list) else []
    out: dict = {}
    actor = source.get("actor")
    if isinstance(actor, str) and actor.strip():
        out["actor"] = _plain_text(actor, 16)
    updates = _num_int(source.get("updates"))
    if updates is None:
        updates = _num_int(cb.get("updates"))
    if updates is not None and updates >= 0:
        out["updates"] = updates
    value = _num_float(source.get("value"))
    if value is None:
        value = _num_float(cb.get("value"))
    if value is not None:
        out["value"] = round(value, 4)
    best = source.get("best")
    if best is None:
        best = cb.get("best")
    if isinstance(best, bool):
        best = None
    if isinstance(best, str) and best.strip():
        out["best"] = _plain_text(best, 16)
    elif isinstance(best, (int, float)):
        out["best"] = round(float(best), 4) if isinstance(best, float) else best
    if "actor" not in out and actors:
        top_weight = None
        top_id = ""
        for index, entry in enumerate(actors):
            if not isinstance(entry, dict):
                continue
            weight = _num_float(entry.get("weight"))
            if weight is None:
                continue
            if top_weight is None or weight > top_weight:
                top_weight = weight
                raw_id = entry.get("id")
                top_id = (
                    _plain_text(raw_id, 16)
                    if isinstance(raw_id, str) and raw_id.strip()
                    else f"a{index}"
                )
        if top_id:
            out["actor"] = top_id
    return out or None


def _scene_actors(companion_brain: Any, limit: int = MAX_ACTOR_DOTS) -> tuple[list[dict], int]:
    """Compact actor-bot list (up to *limit*) + total actor count.

    Reads shared_state["companion_brain"]["actors"] entries shaped
    {id, name, weight, tries, last_action, suggestion, ...}; the highest
    weight actor gets "top": True so the scene can highlight its dot.
    """
    if not isinstance(companion_brain, dict):
        return [], 0
    raw = companion_brain.get("actors")
    if not isinstance(raw, list):
        return [], 0
    compact: list[dict] = []
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            continue
        raw_id = entry.get("id")
        aid = (
            _plain_text(raw_id, 12)
            if isinstance(raw_id, str) and raw_id.strip()
            else f"a{index}"
        )
        raw_name = entry.get("name")
        name = _plain_text(raw_name, 16) if isinstance(raw_name, str) and raw_name.strip() else aid
        weight = _num_float(entry.get("weight"))
        if weight is None:
            probs = entry.get("probs")
            if isinstance(probs, list):
                for prob in probs:
                    weight = _num_float(prob)
                    if weight is not None:
                        break
        if weight is None:
            weight = 0.0
        tries = _num_int(entry.get("tries"))
        compact.append(
            {
                "id": aid,
                "name": name,
                "weight": round(weight, 4),
                "tries": max(0, tries or 0),
                "last_action": _plain_text(entry.get("last_action"), 12),
            }
        )
        if len(compact) >= limit:
            break
    if not compact:
        return [], 0
    top_index = 0
    for index, item in enumerate(compact):
        if item["weight"] > compact[top_index]["weight"]:
            top_index = index
    for index, item in enumerate(compact):
        item["top"] = index == top_index
    return compact, len(raw)


def scene_companion(shared: Any) -> dict | None:
    """Compact companion + brain + actor-bot view from shared_state.

    Reads shared_state["companion"] ({id, name, theme, useful, acts, level,
    mood, line, brain: {actor, updates, value, best}}) and
    shared_state["companion_brain"] ({"actors": [{id, name, weight, tries,
    last_action, suggestion}], "updates", "value", "best"}).  Returns None
    when neither carries usable data, so the scene renders exactly as it did
    before this overlay existed.
    """
    if not isinstance(shared, dict):
        return None
    raw = shared.get("companion")
    companion: dict = {}
    if isinstance(raw, str):
        name = _plain_text(raw, 20)
        if name:
            companion["name"] = name
    elif isinstance(raw, dict):
        for key, limit in (
            ("id", 16),
            ("name", 20),
            ("role", 22),
            ("tagline", 44),
            ("theme", 24),
            ("mood", 16),
            ("voice", 16),
            ("doing", 22),
            ("line", 44),
        ):
            text = _plain_text(raw.get(key), limit)
            if text:
                companion[key] = text
        level = _num_int(raw.get("level"))
        if level is not None and level >= 0:
            companion["level"] = level
        useful = _num_int(raw.get("useful"))
        if useful is not None:
            companion["useful"] = max(0, useful)
        acts = raw.get("acts")
        acts_count = len(acts) if isinstance(acts, (list, tuple)) else _num_int(acts)
        if acts_count is not None:
            companion["acts"] = max(0, acts_count)
        color = raw.get("color")
        if isinstance(color, (list, tuple)) and len(color) >= 3:
            rgb = [_num_int(channel) for channel in color[:3]]
            if all(channel is not None and 0 <= channel <= 255 for channel in rgb):
                companion["color"] = [int(channel) for channel in rgb]  # type: ignore[arg-type]
        for key in ("xp", "xp_next"):
            num = _num_int(raw.get(key))
            if num is not None and num >= 0:
                companion[key] = num
        mood_score = _num_int(raw.get("mood_score"))
        if mood_score is not None:
            companion["mood_score"] = max(0, min(100, mood_score))
        if isinstance(raw.get("speaking"), bool):
            companion["speaking"] = bool(raw.get("speaking"))
    brain = _scene_brain(
        raw.get("brain") if isinstance(raw, dict) else None,
        shared.get("companion_brain"),
    )
    actors, actor_count = _scene_actors(shared.get("companion_brain"))
    if not companion and brain is None and not actors:
        return None
    themes_state = shared.get("themes")
    theme_name = ""
    theme_label = ""
    if isinstance(themes_state, dict):
        active = themes_state.get("active")
        if isinstance(active, str) and active.strip():
            theme_name = _plain_text(active, 24)
        label = themes_state.get("label")
        if isinstance(label, str) and label.strip():
            theme_label = _plain_text(label, 20)
    if not companion.get("theme") and theme_name:
        companion["theme"] = theme_name
    if not companion.get("name"):
        companion["name"] = theme_label or theme_name.upper() or "LOKI"
    if "useful" not in companion:
        companion["useful"] = 0
    if "acts" not in companion:
        companion["acts"] = 0
    companion["brain"] = brain
    companion["actors"] = actors
    companion["actor_count"] = actor_count
    return companion


def _companion_line(shared: Any) -> str:
    """shared_state["companion"]["line"] (the companion's current quip)."""
    block = shared.get("companion") if isinstance(shared, dict) else None
    if isinstance(block, dict):
        line = block.get("line")
        if isinstance(line, str) and line.strip():
            return _plain_text(line, 46)
    return ""


def _scene_brain_text(brain: Any) -> str:
    """Small nameplate text for the A3C learner: "A3C upd 12"."""
    if not isinstance(brain, dict):
        return ""
    updates = brain.get("updates")
    if isinstance(updates, int) and not isinstance(updates, bool) and updates >= 0:
        return f"A3C upd {updates}"
    actor = brain.get("actor")
    if isinstance(actor, str) and actor.strip():
        return _plain_text(f"A3C {actor}", 16)
    return "A3C"


def scene_controls(shared: Any) -> tuple[list[dict], dict]:
    """(actions, live) compactly parsed from shared_state["loki_controls"].

    shared_state["loki_controls"] = {"actions": [{"id", "label", "short",
    "enabled", "active"}], "live": {"doing", "engines_running",
    "engines_total", "reward", "cracks", "ip", "temp", "last_event"}}.
    Malformed entries are dropped; missing/wrong-typed keys yield [] / {}.
    """
    raw = shared.get("loki_controls") if isinstance(shared, dict) else None
    if not isinstance(raw, dict):
        return [], {}
    actions: list[dict] = []
    raw_actions = raw.get("actions")
    if isinstance(raw_actions, list):
        for entry in raw_actions:
            if not isinstance(entry, dict):
                continue
            aid = entry.get("id")
            if not isinstance(aid, str) or not aid.strip():
                continue
            aid = " ".join(aid.split())[:24]
            if any(item["id"] == aid for item in actions):
                continue
            label_raw = entry.get("label")
            short_raw = entry.get("short")
            label = _plain_text(label_raw, 16) if isinstance(label_raw, str) else ""
            short = _plain_text(short_raw, 8) if isinstance(short_raw, str) else ""
            if not short:
                short = label[:8] if label else aid.upper()[:8]
            if not label:
                label = short or aid
            actions.append(
                {
                    "id": aid,
                    "label": label,
                    "short": short.upper(),
                    "enabled": bool(entry.get("enabled", True)),
                    "active": bool(entry.get("active", False)),
                }
            )
            if len(actions) >= 8:
                break
    live: dict = {}
    raw_live = raw.get("live")
    if isinstance(raw_live, dict):
        doing = _plain_text(raw_live.get("doing"), 22)
        if doing:
            live["doing"] = doing
        running = _num_int(raw_live.get("engines_running"))
        total = _num_int(raw_live.get("engines_total"))
        if running is not None and total is not None and total > 0:
            live["engines_running"] = max(0, running)
            live["engines_total"] = total
        reward = _num_float(raw_live.get("reward"))
        if reward is not None:
            live["reward"] = round(reward, 2)
        cracks = _num_int(raw_live.get("cracks"))
        if cracks is not None and cracks >= 0:
            live["cracks"] = cracks
        for key, limit in (("ip", 24), ("last_event", 28)):
            text = _plain_text(raw_live.get(key), limit)
            if text:
                live[key] = text
        temp = _num_float(raw_live.get("temp"))
        if temp is not None:
            live["temp"] = round(temp, 1)
    return actions, live


def scene_live_text(live: Any) -> str:
    """One-line live status: "scanning · 5/15 engines · +3.85"."""
    if not isinstance(live, dict):
        return ""
    parts: list[str] = []
    doing = live.get("doing")
    if isinstance(doing, str) and doing.strip():
        parts.append(_plain_text(doing, 22))
    running = live.get("engines_running")
    total = live.get("engines_total")
    if isinstance(running, int) and isinstance(total, int) and total > 0:
        parts.append(f"{max(0, running)}/{total} engines")
    reward = live.get("reward")
    if isinstance(reward, (int, float)) and not isinstance(reward, bool):
        parts.append(f"{reward:+.2f}")
    cracks = live.get("cracks")
    if isinstance(cracks, int) and cracks > 0:
        parts.append(f"{cracks} cracks")
    return " · ".join(part for part in parts if part)[:72]


def _copy_companion_state(value: Any) -> dict | None:
    """JSON-safe copy of the last scene companion state (None when absent)."""
    if not isinstance(value, dict):
        return None
    out = dict(value)
    out["brain"] = dict(value["brain"]) if isinstance(value.get("brain"), dict) else None
    out["actors"] = [dict(actor) for actor in value.get("actors", []) if isinstance(actor, dict)]
    out["dots"] = [dict(dot) for dot in value.get("dots", []) if isinstance(dot, dict)]
    out["color"] = list(value["color"]) if isinstance(value.get("color"), (list, tuple)) else None
    for key in ("nameplate", "bubble", "dragon_bbox"):
        out[key] = list(value[key]) if isinstance(value.get(key), (list, tuple)) else None
    return out


def _rects_overlap(a: Any, b: Any) -> bool:
    try:
        ax0, ay0, ax1, ay1 = (float(v) for v in a[:4])
        bx0, by0, bx1, by1 = (float(v) for v in b[:4])
    except (TypeError, ValueError):
        return False
    return ax0 < bx1 and ax1 > bx0 and ay0 < by1 and ay1 > by0


def _rect_from_value(value: Any) -> tuple[int, int, int, int] | None:
    """Parse [x0,y0,x1,y1] / {x0,y0,x1,y1} / {x,y,w,h} / nested bbox."""
    if isinstance(value, (list, tuple)) and len(value) >= 4:
        nums = [_num_float(item) for item in value[:4]]
        if all(num is not None for num in nums):
            x0, y0, x1, y1 = (int(num) for num in nums)  # type: ignore[arg-type]
            if x1 > x0 and y1 > y0:
                return (x0, y0, x1, y1)
        return None
    if isinstance(value, dict):
        if all(key in value for key in ("x0", "y0", "x1", "y1")):
            nums = [_num_float(value.get(key)) for key in ("x0", "y0", "x1", "y1")]
            if all(num is not None for num in nums):
                x0, y0, x1, y1 = (int(num) for num in nums)  # type: ignore[arg-type]
                if x1 > x0 and y1 > y0:
                    return (x0, y0, x1, y1)
        if all(key in value for key in ("x", "y", "w", "h")):
            nums = [_num_float(value.get(key)) for key in ("x", "y", "w", "h")]
            if all(num is not None for num in nums):
                x, y, w, h = (num for num in nums)  # type: ignore[misc]
                if w > 0 and h > 0:
                    return (int(x), int(y), int(x + w), int(y + h))
        for key in ("bbox", "bounds", "rect", "sprite_bbox", "body_bbox", "body", "sprite", "hitbox"):
            if key in value:
                inner = _rect_from_value(value.get(key))
                if inner is not None:
                    return inner
    return None


def scene_dragon_rect(shared: Any) -> tuple[int, int, int, int] | None:
    """Best-effort dragon bounding box from shared_state, None when absent.

    The dragon renderer (plugins/loki_animation.py) may publish its sprite
    box in shared_state["loki_animation"] (also mirrored as shared_state
    ["dragon"]): "bbox"/"bounds"/"rect" as [x0,y0,x1,y1] or {x,y,w,h}, or
    flat x/y/w/h fields, or a nested anim dict.  Every lookup is .get based
    so a dragon without a box keeps the overlay where it always was.
    """
    if not isinstance(shared, dict):
        return None
    for holder_key in ("loki_animation", "dragon"):
        state = shared.get(holder_key)
        if not isinstance(state, dict):
            continue
        for field in ("bbox", "bounds", "rect", "sprite_bbox", "body_bbox", "box", "sprite", "hitbox"):
            rect = _rect_from_value(state.get(field))
            if rect is not None:
                return rect
        for flat in (("x", "y", "w", "h"), ("x0", "y0", "x1", "y1")):
            if all(key in state for key in flat):
                rect = _rect_from_value({key: state.get(key) for key in flat})
                if rect is not None:
                    return rect
        for anim_key in ("anim", "animation"):
            anim = state.get(anim_key)
            if isinstance(anim, dict):
                for field in ("bbox", "bounds", "rect"):
                    rect = _rect_from_value(anim.get(field))
                    if rect is not None:
                        return rect
    return None


def scene_dragon_anim(shared: Any) -> str:
    """Current dragon animation name from shared_state ('' when absent)."""
    if not isinstance(shared, dict):
        return ""
    for holder_key in ("loki_animation", "dragon"):
        state = shared.get(holder_key)
        if not isinstance(state, dict):
            continue
        anim = state.get("anim", state.get("current_anim", state.get("animation")))
        if isinstance(anim, str) and anim.strip():
            return _plain_text(anim, 16)
        if isinstance(anim, dict):
            name = anim.get("name") or anim.get("state") or anim.get("action") or anim.get("current")
            if isinstance(name, str) and name.strip():
                return _plain_text(name, 16)
    return ""


def _avoid_rect(rect: Any, avoid: Any, min_x: int = 4, min_y: int = 2) -> tuple[int, int, int, int] | None:
    """Move *rect* clear of *avoid*: same row to its left, else above it."""
    if not avoid or not _rects_overlap(rect, avoid):
        return (int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
    x0, y0, x1, y1 = (int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
    ax0, ay0 = int(avoid[0]), int(avoid[1])
    w = x1 - x0
    h = y1 - y0
    nx1 = min(x1, ax0 - 3)
    nx0 = nx1 - w
    if nx0 >= min_x and not _rects_overlap((nx0, y0, nx1, y1), avoid):
        return (nx0, y0, nx1, y1)
    ny1 = min(y1, ay0 - 3)
    ny0 = ny1 - h
    if ny0 >= min_y and not _rects_overlap((x0, ny0, x1, ny1), avoid):
        return (x0, ny0, x1, ny1)
    return None


def _avoid_rects(
    rect: Any, avoids: Any, min_x: int = 4, min_y: int = 2
) -> tuple[int, int, int, int] | None:
    """Move *rect* clear of every box in *avoids* (left, else above, per box).

    Two passes so sliding clear of a later box (the chip dock) that lands
    back on an earlier one (the dragon) is retried; None when no clear spot
    was found.  Falsy avoids are skipped.
    """
    out = (int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
    boxes = [box for box in avoids if box]
    for _pass in range(2):
        moved = False
        for box in boxes:
            if _rects_overlap(out, box):
                placed = _avoid_rect(out, box, min_x=min_x, min_y=min_y)
                if placed is None:
                    return None
                out = placed
                moved = True
        if not moved:
            return out
    for box in boxes:
        if _rects_overlap(out, box):
            return None
    return out


class TouchGesture:
    """Turn raw touchscreen events into tap / swipe gestures.

    `feed(events)` takes (type, code, value) tuples (same shape as
    `dragon.touch.parse_events`) and returns a list of ("tap",) or
    ("swipe", "left"|"right") tuples, one per completed touch.
    """

    def __init__(self, swipe_min_px: int = 40) -> None:
        self.swipe_min_px = max(1, int(swipe_min_px))
        self.down = False
        self.start: tuple[float, float] | None = None
        self.last: tuple[float, float] | None = None
        self.x: float | None = None
        self.y: float | None = None

    def _track(self) -> None:
        point = (self.x if self.x is not None else 0.0, self.y if self.y is not None else 0.0)
        if self.start is None:
            self.start = point
        self.last = point

    def feed(self, events: Any) -> list[tuple[str, ...]]:
        gestures: list[tuple[str, ...]] = []
        for etype, code, value in events:
            if etype == EV_ABS and code == ABS_X:
                self.x = float(value)
                if self.down:
                    self._track()
                continue
            if etype == EV_ABS and code == ABS_Y:
                self.y = float(value)
                if self.down:
                    self._track()
                continue
            pressed = None
            if etype == EV_KEY and code == BTN_TOUCH:
                pressed = value != 0
            elif etype == EV_ABS and code == ABS_PRESSURE:
                pressed = value > 0
            if pressed is None:
                continue
            if pressed and not self.down:
                self.down = True
                # Touch controllers usually report ABS_X/ABS_Y just before
                # BTN_TOUCH, so seed the start point from the last position.
                if self.x is not None and self.y is not None:
                    self.start = (self.x, self.y)
                    self.last = self.start
                else:
                    self.start = None
                    self.last = None
            elif not pressed and self.down:
                self.down = False
                if self.start is None or self.last is None:
                    gesture: tuple[str, ...] = ("tap",)
                else:
                    dx = self.last[0] - self.start[0]
                    dy = self.last[1] - self.start[1]
                    if abs(dx) >= self.swipe_min_px and abs(dx) >= abs(dy):
                        gesture = ("swipe", "left" if dx < 0 else "right")
                    else:
                        gesture = (
                            "tap",
                            int(round(self.last[0])),
                            int(round(self.last[1])),
                        )
                self.start = None
                self.last = None
                gestures.append(gesture)
        return gestures


class TouchPageReader:
    """Background touchscreen reader that forwards taps/swipes to callbacks."""

    def __init__(
        self,
        on_tap: Callable[[], Any] | None = None,
        on_swipe: Callable[[str], Any] | None = None,
        device: str | None = "auto",
        swipe_min_px: int = 40,
        retry_seconds: float = 30.0,
    ) -> None:
        self.on_tap = on_tap
        self.on_swipe = on_swipe
        self.device_setting = device
        self.swipe_min_px = max(1, int(swipe_min_px))
        self.retry_seconds = max(1.0, float(retry_seconds))
        self.device_path: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._reported_missing = False

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="loki-pages-touch")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _dispatch(self, gestures: list[tuple[str, ...]]) -> None:
        for gesture in gestures:
            try:
                if gesture[0] == "swipe" and callable(self.on_swipe):
                    self.on_swipe(gesture[1])
                elif gesture[0] == "tap" and callable(self.on_tap):
                    if len(gesture) >= 3:
                        try:
                            self.on_tap(gesture[1], gesture[2])
                        except TypeError:
                            # Callback only accepts the no-coordinate form.
                            self.on_tap()
                    else:
                        self.on_tap()
            except Exception:
                logger.exception("Touch page handler failed")

    def _run(self) -> None:
        try:
            from dragon.touch import EVENT_SIZE, find_touch_device, parse_events
        except Exception:
            logger.debug("Touch page reader unavailable: dragon.touch missing", exc_info=True)
            return
        while not self._stop.is_set():
            path = find_touch_device(self.device_setting)
            if path is None:
                if not self._reported_missing:
                    logger.info("[LokiUI] no touchscreen found for page swipes; pages still swipe-free")
                    self._reported_missing = True
                self._stop.wait(self.retry_seconds)
                continue
            try:
                flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
                fd = os.open(path, flags)
            except OSError as exc:
                if not self._reported_missing:
                    logger.warning("[LokiUI] cannot open touch device %s: %s", path, exc)
                    self._reported_missing = True
                self._stop.wait(self.retry_seconds)
                continue
            self.device_path = path
            self._reported_missing = False
            logger.info("[LokiUI] touch pages listening on %s", path)
            gesture = TouchGesture(self.swipe_min_px)
            try:
                while not self._stop.is_set():
                    try:
                        data = os.read(fd, EVENT_SIZE * 64)
                    except BlockingIOError:
                        self._stop.wait(0.03)
                        continue
                    except OSError as exc:
                        logger.warning("[LokiUI] touch read failed on %s: %s", path, exc)
                        break
                    if not data:
                        break
                    self._dispatch(gesture.feed(parse_events(data)))
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass
                self.device_path = None
            self._stop.wait(1.0)


class LokiUI:
    """Single shared screen that composites every plugin's output."""

    def __init__(
        self,
        display: Any = None,
        config: Any = None,
        width: int | None = None,
        height: int | None = None,
        fps: float | None = None,
    ) -> None:
        self.display = display
        self.config = config if isinstance(config, dict) else {}
        display_cfg = _display_config(self.config)
        self._display_cfg = display_cfg
        self.width = max(1, int(width or display_cfg.get("width", 480)))
        self.height = max(1, int(height or display_cfg.get("height", 320)))
        self.mode = "RGB"

        ui_cfg = self.config.get("ui")
        configured_fps = fps
        if configured_fps is None:
            configured_fps = display_cfg.get("fps")
        if configured_fps is None and isinstance(ui_cfg, dict):
            configured_fps = ui_cfg.get("fps")
        try:
            configured_fps = float(configured_fps)
        except (TypeError, ValueError):
            configured_fps = 10.0
        # `ui.fps = 0` historically meant "uncapped"; cap it at a sane 10 FPS
        # for the compositor so the Python loop stays light on a Pi.
        self.fps = configured_fps if configured_fps > 0 else 10.0

        self._lock = threading.RLock()
        self._elements: dict[str, Any] = {}
        self._values: dict[str, Any] = {}
        self._renderers: dict[str, dict] = {}
        self._background: Callable[[int, int], Any] | None = None
        self._seq = 0
        self._status = ""
        self._show_status = bool(display_cfg.get("status_bar", True))
        # Top-right info dock: one auto-stacked chip per plugin, no overlap.
        self._show_dock = bool(display_cfg.get("dock", True))
        try:
            configured_rotate = float(display_cfg.get("rotate_seconds", 0) or 0)
        except (TypeError, ValueError):
            configured_rotate = 0.0
        self.rotate_seconds = configured_rotate if configured_rotate > 0 else 0.0
        # Scene switch and page layer.
        self.scene = _normalize_scene(display_cfg.get("scene"))
        self.pages = _normalize_pages(display_cfg.get("pages"))
        self.start_page = _parse_start_page(display_cfg.get("start_page"), self.pages)
        self._page_index = self.start_page
        self._page_anchor: float | None = None
        self.touch_swipe = _as_bool(display_cfg.get("touch_swipe", True), True)
        self._shared_state: dict = {}
        self._active_scene = "theme" if self.scene == "rotate" else self.scene
        self._active_page = self.pages[self._page_index] if self.pages else "scene"
        self._page_lines: dict[str, list[str]] = {}
        self._page_arrows: dict[str, list[tuple[int, int]]] = {}
        self._buttons: dict[str, tuple[int, int, int, int]] = {}
        # Scene companion overlay + live control pills (scene page only).
        self._control_buttons: dict[str, tuple[int, int, int, int]] = {}
        self._controls_state: list[dict] = []
        self._companion_state: dict | None = None
        self._scene_reaction: dict | None = None
        self._toast: dict | None = None
        self._krawl_basemap: Any = None
        self._krawl_basemap_key: Any = None
        self._tiles: list[dict] = []
        self._tiles_to_lines_fn: Any = None
        self.last_pet_action: dict | None = None
        self.last_control_action: dict | None = None
        # BadUSB payload browser overlay (tools page; tap the BADUSB tile).
        self._badusb_open = False
        self._badusb_index = 0
        self._badusb_category = ""
        self._badusb_buttons: dict[str, tuple[int, int, int, int]] = {}
        self._badusb_rows: list[dict] = []
        self._badusb_message = ""
        self._badusb_message_until = 0.0
        self.last_badusb_action: dict | None = None
        # Flipper Zero controls overlay (tools page; tap the FLIPPER tile).
        self._flipper_open = False
        self._flipper_buttons: dict[str, tuple[int, int, int, int]] = {}
        self._flipper_message = ""
        self._flipper_message_until = 0.0
        self.last_flipper_action: dict | None = None
        self._fonts: dict[int, Any] = {}
        self._touch_reader: TouchPageReader | None = None
        self._chips: dict[str, dict] = {}
        self._chip_seq = 0
        self.active_renderer: str | None = None
        self._last_render = float("-inf")
        self.render_count = 0
        self.last_error: str | None = None
        self.last_image: Any = None

    # pwnagotchi-compatible UI API

    def add_element(self, name: str, element: Any) -> None:
        with self._lock:
            self._elements[name] = element

    def remove_element(self, name: str) -> None:
        with self._lock:
            self._elements.pop(name, None)

    def set(self, name: str, value: Any) -> None:
        with self._lock:
            element = self._elements.get(name)
            if element is not None and hasattr(element, "value"):
                element.value = value
            self._values[name] = value

    def get(self, name: str, default: Any = None) -> Any:
        with self._lock:
            return self._values.get(name, default)

    def update(self, force: bool = False) -> bool:
        return self.render(force=force)

    # Loki renderer/status API

    def register_renderer(
        self,
        name: str,
        fn: Callable[[int, int], Any],
        priority: int = 50,
    ) -> None:
        with self._lock:
            self._seq += 1
            self._renderers[name] = {
                "name": name,
                "fn": fn,
                "priority": int(priority),
                "seq": self._seq,
            }

    def unregister_renderer(self, name: str) -> None:
        with self._lock:
            self._renderers.pop(name, None)

    def set_status(self, text: str) -> None:
        with self._lock:
            self._status = str(text or "")

    def set_chip(self, name: str, text: Any, color: Any = None) -> None:
        """Show or update one plugin badge in the top-right info dock.

        Chips are packed in registration order so they never overlap: each
        gets its own row, right-aligned, measured against the real font.
        """
        value = "" if text is None else str(text).strip()
        with self._lock:
            if not value:
                self._chips.pop(name, None)
                return
            chip = self._chips.get(name)
            if chip is None:
                self._chip_seq += 1
                chip = {"seq": self._chip_seq, "color": color}
                self._chips[name] = chip
            chip["text"] = value
            if color is not None:
                chip["color"] = color

    def remove_chip(self, name: str) -> None:
        with self._lock:
            self._chips.pop(name, None)

    def get_chip(self, name: str, default: Any = None) -> Any:
        with self._lock:
            chip = self._chips.get(name)
            return chip["text"] if chip is not None else default

    def set_background(self, fn: Callable[[int, int], Any] | None) -> None:
        """Set (or clear) the backdrop drawn under the winning renderer.

        The callable takes `(width, height)` and returns a Pillow image (an
        RGBA renderer is pasted on top of this backdrop instead of replacing
        it). Used by themes so the transparent dragon frame lands on a scene.
        """
        with self._lock:
            self._background = fn

    def set_shared_state(self, shared_state: Any) -> None:
        """Attach the live shared_state dict used by the stats/tools pages."""
        self._shared_state = shared_state if isinstance(shared_state, dict) else {}

    @property
    def scene_options(self) -> list[str]:
        """Every value `[plugins.display] scene` accepts, in picker order."""
        return list(SCENES)

    def set_scene(self, scene: Any) -> str | None:
        """Switch the scene page live (dashboard picker, `POST /api/scene`).

        Accepts any name in SCENES, ignoring case and surrounding whitespace.
        Returns the canonical name, or None for an unknown scene.  The
        change lives in the running compositor; `[plugins.display] scene` in
        config.toml stays the value it boots with.
        """
        if not isinstance(scene, str):
            return None
        name = scene.strip().lower()
        if name not in SCENES:
            return None
        with self._lock:
            self.scene = name
            self._active_scene = "theme" if name == "rotate" else name
        return name

    def current_page(self) -> str:
        with self._lock:
            return self.pages[self._page_index] if self.pages else "scene"

    def _resolve_page(self, page: Any) -> int | None:
        if isinstance(page, bool) or not self.pages:
            return None
        if isinstance(page, int):
            return page % len(self.pages)
        if isinstance(page, str):
            name = _canonical_page(page)
            if name in self.pages:
                return self.pages.index(name)
            if page.strip().isdigit():
                return int(page.strip()) % len(self.pages)
        return None

    def set_page(self, page: Any) -> str | None:
        """Go to a page by name or index; resets the auto-rotation timer."""
        with self._lock:
            index = self._resolve_page(page)
            if index is None:
                return None
            self._page_index = index
            self._page_anchor = None
            self._active_page = self.pages[index]
            if self.pages[index] != "tools":
                self._badusb_open = False
                self._flipper_open = False
            return self.pages[index]

    def next_page(self) -> str | None:
        with self._lock:
            if not self.pages:
                return None
            self._page_index = (self._page_index + 1) % len(self.pages)
            self._page_anchor = None
            self._active_page = self.pages[self._page_index]
            self._badusb_open = False
            self._flipper_open = False
            return self.pages[self._page_index]

    def prev_page(self) -> str | None:
        with self._lock:
            if not self.pages:
                return None
            self._page_index = (self._page_index - 1) % len(self.pages)
            self._page_anchor = None
            self._active_page = self.pages[self._page_index]
            self._badusb_open = False
            self._flipper_open = False
            return self.pages[self._page_index]

    def tap(self, x: Any = None, y: Any = None) -> str | None:
        """Touchscreen tap: press a scene button at (x, y), else next page."""
        if not self.touch_swipe:
            return None
        if x is not None and y is not None:
            return self.tap_at(x, y)
        return self.next_page()

    def tap_at(self, x: Any, y: Any) -> str | None:
        """Tap at screen pixel (x, y): buttons > overlays > arrows > next page.

        On the scene page: FEED/PLAY buttons then live control pills.  On the
        tools page: tapping the BADUSB tile opens the payload browser overlay
        (rows select a payload; buttons arm/run/queue/close) and tapping the
        FLIPPER tile opens the Flipper controls overlay (SCAN / SUBGHZ / NFC
        / IR / RFID / FEED / PLAY / SYNC / X); while either overlay is open a
        bare tap keeps it open and the page strip arrows still switch pages.
        Anything else reaches the next page (same as tap()).
        """
        if not self.touch_swipe:
            return None
        try:
            px, py = float(x), float(y)
        except (TypeError, ValueError):
            return self.next_page()
        with self._lock:
            page = self.pages[self._page_index] if self.pages else "scene"
            buttons = dict(self._buttons)
            control_buttons = dict(self._control_buttons)
            width, height = self.width, self.height
            show_status = self._show_status and bool(self._status)
            page_count = len(self.pages)
            badusb_open = bool(self._badusb_open)
            badusb_rows = [dict(row) for row in self._badusb_rows]
            badusb_buttons = dict(self._badusb_buttons)
            flipper_open = bool(self._flipper_open)
            flipper_buttons = dict(self._flipper_buttons)
        if page == "scene":
            for action in SCENE_BUTTONS:
                rect = buttons.get(action)
                if rect and rect[0] <= px <= rect[2] and rect[1] <= py <= rect[3]:
                    return self.press_scene_button(action)
            # Live control pills (SCAN / MSF / FIX ...) win over arrows/advance.
            for action_id, rect in control_buttons.items():
                if rect and rect[0] <= px <= rect[2] and rect[1] <= py <= rect[3]:
                    return self.press_scene_control(action_id)
        strip_bottom = height - (18 if show_status else 4)
        strip_hit = (
            page_count > 1 and height >= 60 and strip_bottom - 14 <= py <= strip_bottom
        )
        if page == "tools" and badusb_open:
            for row in badusb_rows:
                try:
                    rx, ry, rw, rh = float(row["x"]), float(row["y"]), float(row["w"]), float(row["h"])
                except (KeyError, TypeError, ValueError):
                    continue
                if rx <= px <= rx + rw and ry <= py <= ry + rh:
                    return self.press_badusb_row(row.get("index"), row.get("id"))
            for name, rect in badusb_buttons.items():
                if rect and rect[0] <= px <= rect[2] and rect[1] <= py <= rect[3]:
                    return self.press_badusb_button(name)
            if strip_hit:
                if px <= 20:
                    return self.prev_page()
                if px >= width - 20:
                    return self.next_page()
            return "badusb"
        if page == "tools" and flipper_open:
            for name, rect in flipper_buttons.items():
                if rect and rect[0] <= px <= rect[2] and rect[1] <= py <= rect[3]:
                    if name == "close":
                        return self.close_flipper()
                    return self.press_flipper_action(name)
            if strip_hit:
                if px <= 20:
                    return self.prev_page()
                if px >= width - 20:
                    return self.next_page()
            return "flipper"
        if page == "tools":
            tile = self._badusb_tile_hit(px, py)
            if tile is not None:
                return self.open_badusb()
            ftile = self._flipper_tile_hit(px, py)
            if ftile is not None:
                return self.open_flipper()
        if strip_hit:
            if px <= 20:
                return self.prev_page()
            if px >= width - 20:
                return self.next_page()
        return self.next_page()

    # -- BadUSB payload browser (tools page overlay) -------------------------

    @staticmethod
    def _badusb_snapshot(shared: Any) -> dict:
        state = shared.get("badusb") if isinstance(shared, dict) else None
        return state if isinstance(state, dict) else {}

    @staticmethod
    def _badusb_matches(item: dict, category: str) -> bool:
        cat = str(item.get("category") or "").strip().lower()
        if not category or category == "all":
            return True
        if category == "other":
            return not cat or cat == "general"
        return cat == category

    @staticmethod
    def _badusb_category_options(state: dict) -> list[str]:
        payloads = state.get("payloads") if isinstance(state.get("payloads"), list) else []
        names = set()
        has_other = False
        for item in payloads:
            if not isinstance(item, dict):
                continue
            cat = str(item.get("category") or "").strip().lower()
            if cat and cat != "general":
                names.add(cat)
            else:
                has_other = True
        options = ["all"] + sorted(names)
        if has_other:
            options.append("other")
        return options

    def _badusb_filtered(self, state: dict) -> list[dict]:
        payloads = state.get("payloads") if isinstance(state, dict) else None
        items = [item for item in payloads if isinstance(item, dict)] if isinstance(payloads, list) else []
        category = str(self._badusb_category or "")
        if not category or category == "all":
            return items
        return [item for item in items if self._badusb_matches(item, category)]

    @staticmethod
    def _badusb_window(index: int, count: int, visible: int) -> int:
        """First visible row: page-style scroll that keeps *index* on screen."""
        if count <= 0:
            return 0
        visible = max(1, int(visible))
        index = max(0, min(int(index), count - 1))
        scroll = (index // visible) * visible
        return min(scroll, max(0, count - visible))

    def _badusb_bottom(self) -> int:
        show_status = self._show_status and bool(self._status)
        bottom = self.height - (18 if len(self.pages) > 1 else 4)
        if show_status:
            bottom = min(bottom, self.height - 16)
        return max(40, min(self.height, bottom))

    def _badusb_geometry(self) -> tuple[int, int, int, int]:
        """(rows_top, rows_bottom, row_h, visible_rows) for the overlay."""
        bottom = self._badusb_bottom()
        rows_top = 26
        button_top = max(rows_top + 8, bottom - 21)
        rows_bottom = max(rows_top + 8, button_top - 4)
        span = rows_bottom - rows_top
        row_h = 34 if span >= 34 else max(12, span)
        visible = max(1, span // row_h)
        return rows_top, rows_bottom, row_h, visible

    def _badusb_message_text(self, now: float | None = None) -> str:
        with self._lock:
            message = self._badusb_message
            until = self._badusb_message_until
        now = time.monotonic() if now is None else now
        if message and until and now <= until:
            return message
        return ""

    def _badusb_toast(self, message: Any) -> str:
        text = str(message or "").strip()
        with self._lock:
            self._badusb_message = text
            self._badusb_message_until = time.monotonic() + 3.0
        return text

    def _badusb_hook(self, shared: Any = None):
        if not isinstance(shared, dict):
            shared = self._shared_state if isinstance(self._shared_state, dict) else {}
        hook = shared.get("badusb_command")
        if callable(hook):
            return hook
        plugin = shared.get("badusb_plugin")
        command = getattr(plugin, "command", None)
        return command if callable(command) else None

    def _badusb_call(self, action: str, payload: dict | None = None) -> dict:
        hook = self._badusb_hook()
        if hook is None:
            return {"ok": False, "code": "unavailable", "error": "badusb plugin is not running"}
        try:
            result = hook(action, payload or {})
        except Exception:
            logger.exception("badusb_command hook failed")
            return {"ok": False, "code": "error", "error": "badusb command failed"}
        return result if isinstance(result, dict) else {"ok": bool(result)}

    def _badusb_selected(self, state: dict) -> str | None:
        filtered = self._badusb_filtered(state)
        if not filtered:
            return None
        with self._lock:
            index = max(0, min(self._badusb_index, len(filtered) - 1))
        item = filtered[index]
        return str(item.get("id") or "") or None

    def _badusb_finish(self, action: str, ok: bool, message: str, tag: str) -> str:
        self._badusb_toast(message)
        with self._lock:
            self.last_badusb_action = {
                "action": action,
                "ok": bool(ok),
                "message": message,
                "ts": time.time(),
            }
        return tag

    def _badusb_reply(self, action: str, result: dict) -> str:
        if result.get("ok"):
            if action == "arm":
                armed = bool(result.get("armed"))
                message = "ARMED" if armed else "SAFE"
                return self._badusb_finish("arm", True, message, "badusb:arm" if armed else "badusb:disarm")
            if action == "run":
                name = str(result.get("name") or result.get("id") or "payload")
                return self._badusb_finish("run", True, "run %s" % name, "badusb:run")
            if action == "stop":
                return self._badusb_finish("stop", True, "stopping", "badusb:stop")
            if action == "queue":
                queued = result.get("queued") if isinstance(result.get("queued"), dict) else {}
                name = str(queued.get("name") or queued.get("id") or "payload")
                return self._badusb_finish("queue", True, "queued %s" % name, "badusb:queue")
            if action == "run_queue":
                name = str(result.get("name") or result.get("id") or "queue")
                return self._badusb_finish("run_queue", True, "queue: %s" % name, "badusb:run_queue")
            return self._badusb_finish(action, True, action, "badusb:%s" % action)
        code = str(result.get("code") or "error")
        message = str(result.get("error") or code)
        return self._badusb_finish(action, False, message, "badusb:%s" % code)

    def open_badusb(self) -> str:
        """Open the BadUSB payload browser overlay (tools page)."""
        with self._lock:
            self._badusb_open = True
            self._flipper_open = False
            self._flipper_buttons = {}
        self._badusb_toast("pick a payload · tap a row")
        return "badusb:open"

    def close_badusb(self) -> str:
        with self._lock:
            self._badusb_open = False
            self._badusb_buttons = {}
            self._badusb_rows = []
        return "badusb:close"

    def press_badusb_row(self, index: Any = None, payload_id: Any = None) -> str | None:
        """Select one payload row in the BadUSB browser."""
        shared = self._shared_state if isinstance(self._shared_state, dict) else {}
        filtered = self._badusb_filtered(self._badusb_snapshot(shared))
        if not filtered:
            return "badusb"
        target = None
        if payload_id:
            for pos, item in enumerate(filtered):
                if str(item.get("id") or "") == str(payload_id):
                    target = pos
                    break
        if target is None and index is not None:
            try:
                target = max(0, min(int(index), len(filtered) - 1))
            except (TypeError, ValueError):
                target = None
        if target is None:
            return "badusb"
        with self._lock:
            self._badusb_index = target
        item = filtered[target]
        pid = str(item.get("id") or "")
        self._badusb_toast("selected %s" % (item.get("name") or pid))
        return "badusb:select:%s" % pid

    def _cycle_badusb_category(self, state: dict) -> str:
        options = self._badusb_category_options(state)
        with self._lock:
            current = self._badusb_category or "all"
            try:
                pos = options.index(current)
            except ValueError:
                pos = 0
            nxt = options[(pos + 1) % len(options)]
            self._badusb_category = "" if nxt == "all" else nxt
            self._badusb_index = 0
        return nxt

    def press_badusb_button(self, name: str) -> str | None:
        """Tap one BadUSB browser button: prev/next/cat/arm/run/queue/runq/close."""
        key = str(name or "").strip().lower()
        shared = self._shared_state if isinstance(self._shared_state, dict) else {}
        state = self._badusb_snapshot(shared)
        filtered = self._badusb_filtered(state)
        if key == "close":
            self.close_badusb()
            self._badusb_toast("closed")
            return "badusb:close"
        if key in ("prev", "next"):
            if not filtered:
                return "badusb"
            step = -1 if key == "prev" else 1
            with self._lock:
                index = (self._badusb_index + step) % len(filtered)
                self._badusb_index = index
            item = filtered[index]
            pid = str(item.get("id") or "")
            self._badusb_toast("selected %s" % (item.get("name") or pid))
            return "badusb:select:%s" % pid
        if key == "cat":
            category = self._cycle_badusb_category(state)
            self._badusb_toast("filter %s" % category.upper())
            return "badusb:cat:%s" % category
        if key == "arm":
            if state.get("armed"):
                result = self._badusb_call("disarm", {})
            else:
                result = self._badusb_call("arm", {"armed": True})
            return self._badusb_reply("arm", result)
        if key == "run":
            if state.get("running"):
                return self._badusb_reply("stop", self._badusb_call("stop", {}))
            selected = self._badusb_selected(state)
            if selected is None:
                return self._badusb_finish("run", False, "no payload selected", "badusb:unknown_payload")
            return self._badusb_reply("run", self._badusb_call("run", {"id": selected}))
        if key == "queue":
            selected = self._badusb_selected(state)
            if selected is None:
                return self._badusb_finish("queue", False, "no payload selected", "badusb:unknown_payload")
            return self._badusb_reply("queue", self._badusb_call("enqueue", {"id": selected}))
        if key == "runq":
            return self._badusb_reply("run_queue", self._badusb_call("run_queue", {}))
        return None

    def _badusb_tile_hit(self, px: float, py: float) -> dict | None:
        with self._lock:
            tiles = [dict(tile) for tile in self._tiles]
        for tile in tiles:
            if tile.get("id") != "badusb":
                continue
            try:
                x, y, w, h = float(tile["x"]), float(tile["y"]), float(tile["w"]), float(tile["h"])
            except (KeyError, TypeError, ValueError):
                continue
            if x <= px < x + w and y <= py < y + h:
                return tile
        return None

    def _badusb_overlay_state(self, shared: Any, now: float | None = None) -> dict:
        data = shared if isinstance(shared, dict) else {}
        state = self._badusb_snapshot(data)
        filtered = self._badusb_filtered(state)
        payloads = state.get("payloads") if isinstance(state.get("payloads"), list) else []
        queue = state.get("queue") if isinstance(state.get("queue"), list) else []
        with self._lock:
            category = self._badusb_category or "all"
            open_flag = bool(self._badusb_open)
            index = max(0, min(self._badusb_index, len(filtered) - 1)) if filtered else 0
            rows = [dict(row) for row in self._badusb_rows]
            buttons = {name: list(rect) for name, rect in self._badusb_buttons.items()}
        selected = None
        if filtered:
            selected = str(filtered[index].get("id") or "") or None
        return {
            "open": open_flag,
            "armed": bool(state.get("armed")),
            "running": bool(state.get("running")),
            "backend": state.get("backend", ""),
            "queue": [dict(item) for item in queue if isinstance(item, dict)],
            "queue_len": len(queue),
            "queue_active": bool(state.get("queue_active")),
            "category": category,
            "categories": self._badusb_category_options(state),
            "index": index,
            "selected": selected,
            "count": len(filtered),
            "total": len(payloads),
            "rows": rows,
            "buttons": buttons,
            "message": self._badusb_message_text(now),
        }

    def _draw_badusb_overlay(self, draw: Any, shared: dict, now: float) -> None:
        """Draw the BadUSB payload browser over the tools page."""
        width, height = self.width, self.height
        state = self._badusb_snapshot(shared)
        bottom = self._badusb_bottom()
        rows_top, rows_bottom, row_h, visible = self._badusb_geometry()
        accent = (255, 140, 90)
        dim = (150, 168, 194)
        try:
            draw.rectangle((0, 0, width - 1, bottom - 1), fill=(8, 12, 22))
            draw.rectangle((0, 0, width - 1, bottom - 1), outline=(70, 96, 134))
        except Exception:
            logger.debug("badusb overlay backdrop failed", exc_info=True)
        font_title = self._page_font(10)
        font = self._page_font(9)
        font_small = self._page_font(8)
        self._draw_text(draw, 5, 2, "BADUSB", font_title, accent)
        bits: list[str] = []
        if not state:
            bits.append("plugin not running")
        elif state.get("running"):
            current = state.get("current") if isinstance(state.get("current"), dict) else {}
            bits.append("RUN " + str(current.get("name") or current.get("id") or "payload")[:12])
        elif state.get("armed"):
            try:
                remaining = max(0, int(round(float(state.get("arm_remaining", 0) or 0))))
            except (TypeError, ValueError):
                remaining = 0
            bits.append("ARMED %ds" % remaining)
        else:
            bits.append("SAFE")
        if state:
            backend = str(state.get("backend") or "simulation").strip().lower()
            bits.append("HID" if backend == "hid" else "sim")
        queue = state.get("queue") if isinstance(state.get("queue"), list) else []
        if queue:
            bits.append("queue %d%s" % (len(queue), "*" if state.get("queue_active") else ""))
        head = " · ".join(bits)
        self._draw_text(draw, 56, 3, self._fit_text(draw, head, font, max(20, width - 60)), font, (226, 232, 244))
        message = self._badusb_message_text(now)
        if message:
            self._draw_text(draw, 5, 15, self._fit_text(draw, message, font_small, max(10, width - 10)), font_small, (255, 224, 140))
        filtered = self._badusb_filtered(state)
        count = len(filtered)
        with self._lock:
            index = max(0, min(self._badusb_index, count - 1)) if count else 0
            self._badusb_index = index
            scroll = self._badusb_window(index, count, visible)
        rows: list[dict] = []
        if not count:
            self._draw_text(draw, 8, rows_top + 4, "no payloads in this filter", font, dim)
            self._draw_text(draw, 8, rows_top + 16, "tap a filter button or save one on /badusb", font_small, dim)
        for slot in range(visible):
            pos = scroll + slot
            if pos >= count:
                break
            item = filtered[pos]
            y0 = rows_top + slot * row_h
            y1 = y0 + row_h - 3
            selected = pos == index
            fill = (28, 40, 66) if selected else (14, 20, 34)
            outline = accent if selected else (44, 58, 86)
            try:
                draw.rectangle((4, y0, width - 5, y1), fill=fill, outline=outline)
            except Exception:
                logger.debug("badusb row draw failed", exc_info=True)
            name = str(item.get("name") or item.get("id") or "payload")
            cat = str(item.get("category") or "").strip().lower() or "other"
            meta_bits = [cat.upper()]
            risk = str(item.get("risk_level") or "").strip().lower()
            if risk:
                meta_bits.append(risk.upper())
            tag_list = item.get("tags") if isinstance(item.get("tags"), list) else []
            if tag_list:
                meta_bits.append(" ".join("#" + str(value) for value in tag_list[:3]))
            meta = " · ".join(meta_bits)
            meta_w = self._text_width(draw, meta, font_small)
            title_max = max(20, width - 14 - meta_w - 6)
            self._draw_text(
                draw, 9, y0 + 2,
                self._fit_text(draw, name, font, title_max), font,
                (255, 255, 255) if selected else (214, 226, 242),
            )
            self._draw_text(draw, max(9, width - meta_w - 8), y0 + 3, meta, font_small, accent if selected else dim)
            desc = str(item.get("description") or "").strip()
            desc_color = dim
            if item.get("valid") is False:
                desc = "invalid: " + str(item.get("error") or "script error")
                desc_color = (255, 120, 120)
            if row_h >= 24 and desc:
                self._draw_text(draw, 9, y0 + 13, self._fit_text(draw, desc, font_small, max(10, width - 18)), font_small, desc_color)
            rows.append({"id": str(item.get("id") or ""), "index": pos, "x": 4, "y": y0, "w": width - 8, "h": row_h - 3})
        labels = [
            ("prev", "<"),
            ("next", ">"),
            ("cat", (self._badusb_category or "all").upper()[:5]),
            ("arm", "SAFE" if state.get("armed") else "ARM"),
            ("run", "STOP" if state.get("running") else "RUN"),
            ("queue", "+Q"),
            ("runq", "QGO"),
            ("close", "X"),
        ]
        buttons: dict[str, tuple[int, int, int, int]] = {}
        gap = 3
        left = 4
        bw = max(12, (width - 8 - gap * (len(labels) - 1)) // len(labels))
        by = bottom - 21
        bh = 18
        for i, (key, label) in enumerate(labels):
            x0 = left + i * (bw + gap)
            rect = (x0, by, x0 + bw, by + bh)
            buttons[key] = rect
            active = (key == "arm" and bool(state.get("armed"))) or (key == "run" and bool(state.get("running")))
            fill = (92, 34, 24) if active else (20, 28, 46)
            outline = accent if active else (66, 86, 120)
            try:
                draw.rectangle(rect, fill=fill, outline=outline)
            except Exception:
                logger.debug("badusb button draw failed", exc_info=True)
            tw = self._text_width(draw, label, font_small)
            self._draw_text(draw, x0 + max(2, (bw - tw) // 2), by + 3, label, font_small, (255, 255, 255) if active else (200, 214, 232))
        with self._lock:
            self._badusb_rows = rows
            self._badusb_buttons = buttons

    # -- Flipper Zero controls overlay (tools page) --------------------------

    def _flipper_hook(self, shared: Any = None):
        if not isinstance(shared, dict):
            shared = self._shared_state if isinstance(self._shared_state, dict) else {}
        hook = shared.get("flipper_action")
        if callable(hook):
            return hook
        plugin = shared.get("flipper_plugin")
        if plugin is not None:
            for attr in ("action", "command", "run_action"):
                candidate = getattr(plugin, attr, None)
                if callable(candidate):
                    return candidate
        return None

    @staticmethod
    def _call_flipper_hook(hook: Callable[..., Any], action: str, payload: Any = None) -> Any:
        """Call shared_state["flipper_action"] with source="screen" when it
        accepts one (and payload when it takes one)."""
        try:
            parameters = inspect.signature(hook).parameters
        except (TypeError, ValueError):
            parameters = {}
        var_kw = any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in parameters.values()
        )
        kwargs: dict[str, Any] = {}
        source_param = parameters.get("source")
        if var_kw or (
            source_param is not None and source_param.kind is not inspect.Parameter.POSITIONAL_ONLY
        ):
            kwargs["source"] = "screen"
        payload_param = parameters.get("payload")
        needs_payload = payload is not None or (
            payload_param is not None and payload_param.default is inspect.Parameter.empty
        )
        if needs_payload and (
            var_kw
            or (payload_param is not None and payload_param.kind is not inspect.Parameter.POSITIONAL_ONLY)
        ):
            kwargs["payload"] = payload if payload is not None else {}
        return hook(action, **kwargs)

    def _flipper_message_text(self, now: float | None = None) -> str:
        with self._lock:
            message = self._flipper_message
            until = self._flipper_message_until
        now = time.monotonic() if now is None else now
        if message and until and now <= until:
            return message
        return ""

    def _flipper_toast(self, message: Any) -> str:
        text = str(message or "").strip()
        with self._lock:
            self._flipper_message = text
            self._flipper_message_until = time.monotonic() + 3.0
        return text

    def open_flipper(self) -> str:
        """Open the Flipper controls overlay (tools page)."""
        shared = self._shared_state if isinstance(self._shared_state, dict) else {}
        view = flipper_snapshot(shared)
        with self._lock:
            self._flipper_open = True
            self._badusb_open = False
            self._badusb_buttons = {}
            self._badusb_rows = []
        if view["tag"] == "RUN":
            self._flipper_toast("Flipper connected · tap an action")
        elif view["present"] and view["enabled"]:
            self._flipper_toast("Flipper %s · tap an action" % ("mock" if view["mock"] else "standby"))
        else:
            self._flipper_toast("Flipper not reporting · tap an action")
        return "flipper:open"

    def close_flipper(self) -> str:
        with self._lock:
            self._flipper_open = False
            self._flipper_buttons = {}
        return "flipper:close"

    def press_flipper_action(self, name: str) -> str | None:
        """Tap one Flipper overlay button (scan/subghz/nfc/ir/rfid/feed/play/sync).

        Calls shared_state["flipper_action"](action, source="screen") when it
        is callable; when it is absent appends {"action", "ts", "source":
        "screen"} to the shared_state["flipper_queue"] list (created when
        absent).  Never raises; publishes the last tap in
        ui.state["last_flipper_action"].
        """
        action = str(name or "").strip().lower()
        if action == "close":
            return self.close_flipper()
        if action not in FLIPPER_ACTIONS:
            return None
        shared = self._shared_state if isinstance(self._shared_state, dict) else {}
        payload: Any = None
        used_hook = False
        hook_error = False
        queued = False
        hook = self._flipper_hook(shared)
        if hook is not None:
            used_hook = True
            try:
                payload = self._call_flipper_hook(hook, action)
            except Exception:
                logger.exception("flipper_action hook failed")
                payload = None
                hook_error = True
        else:
            queue = shared.get("flipper_queue")
            if not isinstance(queue, list):
                queue = []
                try:
                    shared["flipper_queue"] = queue
                except Exception:
                    queue = None
            if isinstance(queue, list):
                try:
                    queue.append({"action": action, "ts": time.time(), "source": "screen"})
                    payload = {"ok": True, "queued": True}
                    queued = True
                except Exception:
                    logger.debug("flipper_queue append failed", exc_info=True)
        ok = False
        message = ""
        if isinstance(payload, dict):
            ok = bool(payload.get("ok", True))
            raw_message = payload.get("message")
            if isinstance(raw_message, str):
                message = _plain_text(raw_message, 46)
        elif isinstance(payload, str) and payload.strip():
            ok = True
            message = _plain_text(payload, 46)
        elif payload is not None:
            ok = True
        elif used_hook and not hook_error:
            ok = True
        label = FLIPPER_LABELS.get(action, action.upper())
        if not message:
            if queued:
                message = f"{label} queued"
            elif ok:
                message = f"{label} sent"
            elif used_hook:
                message = f"{label} failed"
            else:
                message = f"{label}: no flipper hook"
        self.last_flipper_action = {
            "action": action,
            "ok": bool(ok),
            "message": message,
            "queued": queued,
            "ts": time.time(),
        }
        self._flipper_toast(message)
        with self._lock:
            self._toast = {"text": message, "action": action, "until": time.monotonic() + 2.5}
        return f"flipper:{action}" if ok else f"flipper:{action}:error"

    def _tile_hit(self, tile_id: str, px: float, py: float) -> dict | None:
        with self._lock:
            tiles = [dict(tile) for tile in self._tiles]
        for tile in tiles:
            if tile.get("id") != tile_id:
                continue
            try:
                x, y, w, h = float(tile["x"]), float(tile["y"]), float(tile["w"]), float(tile["h"])
            except (KeyError, TypeError, ValueError):
                continue
            if x <= px < x + w and y <= py < y + h:
                return tile
        return None

    def _flipper_tile_hit(self, px: float, py: float) -> dict | None:
        return self._tile_hit("flipper", px, py)

    def _flipper_overlay_state(self, shared: Any, now: float | None = None) -> dict:
        data = shared if isinstance(shared, dict) else {}
        view = flipper_snapshot(data)
        with self._lock:
            open_flag = bool(self._flipper_open)
            buttons = {name: list(rect) for name, rect in self._flipper_buttons.items()}
            last = dict(self.last_flipper_action) if isinstance(self.last_flipper_action, dict) else None
        actions = [
            {"id": action, "label": FLIPPER_LABELS[action], "enabled": open_flag}
            for action in FLIPPER_ACTIONS
        ]
        return {
            "open": open_flag,
            "present": bool(view["present"]),
            "enabled": bool(view["enabled"]),
            "connected": bool(view["connected"]),
            "mock": bool(view["mock"]),
            "transport": view["transport"],
            "label": view["label"],
            "battery": view["battery"],
            "events": view["events"],
            "last_event": view["last_event"],
            "tag": view["tag"],
            "line": view["line"],
            "event_line": view["event_line"],
            "events_list": list(view["events_list"]),
            "actions": actions,
            "buttons": buttons,
            "message": self._flipper_message_text(now),
            "flipper_action": last,
            "last_action": last,
            "close_button": list(buttons["close"]) if "close" in buttons else None,
        }

    def _draw_flipper_overlay(self, draw: Any, shared: dict, now: float) -> None:
        """Draw the Flipper Zero controls over the tools page."""
        width, height = self.width, self.height
        bottom = self._badusb_bottom()
        accent = FLIPPER_ACCENT
        dim = (168, 160, 146)
        view = flipper_snapshot(shared)
        try:
            draw.rectangle((0, 0, width - 1, bottom - 1), fill=(8, 12, 22))
            draw.rectangle((0, 0, width - 1, bottom - 1), outline=(110, 80, 40))
        except Exception:
            logger.debug("flipper overlay backdrop failed", exc_info=True)
        font_title = self._page_font(10)
        font = self._page_font(9)
        font_small = self._page_font(8)
        self._draw_text(draw, 5, 2, "FLIPPER", font_title, accent)
        bits = [view["line"]]
        if view["events"] is not None and view["last_event"]:
            bits.append(f"{view['events']} ev · {view['last_event']}")
        elif view["last_event"]:
            bits.append(view["last_event"])
        head = " · ".join(bit for bit in bits if bit)
        self._draw_text(draw, 60, 3, self._fit_text(draw, head, font, max(20, width - 64)), font, (232, 226, 214))
        message = self._flipper_message_text(now)
        if message:
            self._draw_text(draw, 5, 15, self._fit_text(draw, message, font_small, max(10, width - 10)), font_small, (255, 224, 140))
        button_top = max(34, bottom - 21)
        rows_top = 26
        rows_bottom = max(rows_top + 8, button_top - 4)
        events = list(view["events_list"])
        if not events and view["last_event"]:
            events = [view["last_event"]]
        y = rows_top
        line_h = 11
        if not events:
            self._draw_text(draw, 8, rows_top + 2, "no flipper events yet", font, dim)
            self._draw_text(draw, 8, rows_top + 14, "tap a button to send an action", font_small, dim)
        else:
            visible = max(1, (rows_bottom - rows_top) // line_h)
            for index, text in enumerate(events[-visible:]):
                row_y = y + index * line_h
                if row_y + line_h > rows_bottom:
                    break
                newest = index == len(events[-visible:]) - 1
                self._draw_text(
                    draw, 8, row_y,
                    self._fit_text(draw, "· " + text, font_small if not newest else font, max(10, width - 16)),
                    font_small if not newest else font,
                    (255, 255, 255) if newest else dim,
                )
        labels = [(action, FLIPPER_LABELS[action]) for action in FLIPPER_ACTIONS] + [("close", "X")]
        buttons: dict[str, tuple[int, int, int, int]] = {}
        gap = 2
        left = 4
        bw = max(12, (width - 8 - gap * (len(labels) - 1)) // len(labels))
        by = bottom - 21
        bh = 18
        for index, (key, label) in enumerate(labels):
            x0 = left + index * (bw + gap)
            rect = (x0, by, x0 + bw, by + bh)
            buttons[key] = rect
            is_close = key == "close"
            fill = (60, 30, 24) if is_close else FLIPPER_BUTTON_FILL
            outline = (190, 90, 70) if is_close else FLIPPER_BUTTON_EDGE
            try:
                draw.rectangle(rect, fill=fill, outline=outline)
            except Exception:
                logger.debug("flipper button draw failed", exc_info=True)
            tw = self._text_width(draw, label, font_small)
            self._draw_text(draw, x0 + max(1, (bw - tw) // 2), by + 3, label, font_small, (240, 230, 214))
        with self._lock:
            self._flipper_buttons = buttons

    @staticmethod
    def _pet_hook(shared: Any) -> Callable[[str], Any] | None:
        """Find the pet_actions callable published in shared_state, if any."""
        if not isinstance(shared, dict):
            return None
        candidates: list[Any] = [shared.get("pet_action")]
        for key in ("pet_actions", "pet"):
            value = shared.get(key)
            if isinstance(value, dict):
                for name in ("pet_action", "action", "trigger"):
                    candidates.append(value.get(name))
        for candidate in candidates:
            if callable(candidate):
                return candidate
        return None

    @staticmethod
    def _call_pet_hook(hook: Callable[..., Any], action: str) -> Any:
        """Call shared_state["pet_action"] with source="screen" when accepted.

        pet_actions' act(action, source="api", ts=None) takes source; a
        simpler one-argument hook is called with just the action.
        """
        try:
            parameters = inspect.signature(hook).parameters
        except (TypeError, ValueError):
            parameters = {}
        accepts_source = "source" in parameters or any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in parameters.values()
        )
        if accepts_source:
            return hook(action, source="screen")
        return hook(action)

    def press_scene_button(self, action: str) -> str | None:
        """Run one FEED/PLAY press (scene page touch button).

        Prefers the pet_actions plugin's synchronous shared_state["pet_action"]
        callable (which feeds/plays and returns ok/message/xp_gained); when it
        is absent, appends {"action", "ts", "source": "screen"} to the
        shared_state["pet_actions"] queue.  The dragon interact handler is
        never called here too, so one tap is never paid twice.  Shows a short
        toast and returns its text.
        """
        name = str(action or "").strip().lower()
        if name not in SCENE_BUTTONS:
            return None
        shared = self._shared_state if isinstance(self._shared_state, dict) else {}
        before_line = _companion_line(shared)
        payload: Any = None
        hook = self._pet_hook(shared)
        if hook is not None:
            try:
                payload = self._call_pet_hook(hook, name)
            except Exception:
                logger.exception("pet_action hook failed")
                payload = None
        ok = False
        message = ""
        if isinstance(payload, dict):
            ok = bool(payload.get("ok", True))
            message = str(payload.get("message") or "").strip()
        elif payload is None:
            queue = shared.get("pet_actions")
            if isinstance(queue, list):
                try:
                    queue.append({"action": name, "ts": time.time(), "source": "screen"})
                    ok = True
                except Exception:
                    logger.debug("pet_actions queue append failed", exc_info=True)
            else:
                # No pet_actions plugin at all: fall back to the dragon handler.
                handler = shared.get("interact_handler")
                if callable(handler):
                    try:
                        result = handler(name)
                    except Exception:
                        logger.exception("interact_handler fallback failed")
                        result = None
                    if isinstance(result, dict):
                        ok = True
                        message = str(result.get("message") or "").strip()
                    elif result is not None:
                        ok = True
        if not message:
            message = f"{name} Loki" if ok else f"{name}: no pet hook yet"
        self.last_pet_action = {"action": name, "ok": ok, "message": message}
        # Companion status bubble reaction: a fresh companion line (published
        # by the companions plugin through companion_action) wins, else the
        # action's own message ("Loki munched a snack! +1 XP").
        after_line = _companion_line(shared)
        reaction = after_line if (after_line and after_line != before_line) else ""
        if not reaction and ok:
            reaction = _plain_text(message, 46)
        if reaction:
            with self._lock:
                self._scene_reaction = {
                    "action": name,
                    "text": reaction,
                    "until": time.monotonic() + COMPANION_REACTION_SECONDS,
                }
        with self._lock:
            self._toast = {"text": message, "action": name, "until": time.monotonic() + 2.5}
        return message

    @staticmethod
    def _call_control_hook(hook: Callable[..., Any], action_id: str) -> Any:
        """Call shared_state["control_action"](id) with source="screen" when
        the callable accepts it, else with just the id."""
        try:
            parameters = inspect.signature(hook).parameters
        except (TypeError, ValueError):
            parameters = {}
        accepts_source = "source" in parameters or any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in parameters.values()
        )
        if accepts_source:
            return hook(action_id, source="screen")
        return hook(action_id)

    def press_scene_control(self, action_id: str) -> str | None:
        """Run one scene control pill tap (a shared_state["loki_controls"] id).

        Calls shared_state["control_action"](id) when it is callable;
        otherwise appends {"id", "ts", "source": "screen"} to the shared
        shared_state["control_queue"] list (created when absent).  Shows a
        short toast and returns its text; never raises.
        """
        aid = str(action_id or "").strip()
        if not aid:
            return None
        shared = self._shared_state if isinstance(self._shared_state, dict) else {}
        payload: Any = None
        used_hook = False
        hook_error = False
        hook = shared.get("control_action")
        if callable(hook):
            used_hook = True
            try:
                payload = self._call_control_hook(hook, aid)
            except Exception:
                logger.exception("control_action hook failed")
                payload = None
                hook_error = True
        if not used_hook:
            queue = shared.get("control_queue")
            if not isinstance(queue, list):
                queue = []
                try:
                    shared["control_queue"] = queue
                except Exception:
                    queue = None
            if isinstance(queue, list):
                try:
                    queue.append({"id": aid, "ts": time.time(), "source": "screen"})
                    payload = {"ok": True}
                except Exception:
                    logger.debug("control_queue append failed", exc_info=True)
        ok = False
        message = ""
        if isinstance(payload, dict):
            ok = bool(payload.get("ok", True))
            raw_message = payload.get("message")
            if isinstance(raw_message, str):
                message = _plain_text(raw_message, 46)
        elif isinstance(payload, str) and payload.strip():
            ok = True
            message = _plain_text(payload, 46)
        elif payload is not None:
            ok = True
        elif used_hook and not hook_error:
            ok = True  # the hook ran and returned nothing
        with self._lock:
            controls = [dict(item) for item in self._controls_state]
        info = next((item for item in controls if item.get("id") == aid), {})
        label = str(info.get("short") or info.get("label") or aid.upper())
        if not message:
            message = f"{label} sent" if ok else f"{label}: no control hook yet"
        self.last_control_action = {"id": aid, "ok": ok, "message": message}
        with self._lock:
            self._toast = {"text": message, "action": aid, "until": time.monotonic() + 2.5}
        return message

    def swipe(self, direction: Any) -> str | None:
        """Touchscreen swipe: left = next page, right = previous page."""
        if not self.touch_swipe:
            return None
        value = str(direction or "").strip().lower()
        if value in ("left", "next", "forward"):
            return self.next_page()
        if value in ("right", "prev", "previous", "back"):
            return self.prev_page()
        return None

    def start_touch(self, device: str | None = None) -> bool:
        """Start reading the touchscreen for page swipes/taps (no-op if off)."""
        if not self.touch_swipe or self._touch_reader is not None:
            return False
        target = device if device is not None else self._display_cfg.get("touch_device", "auto")
        reader = TouchPageReader(on_tap=self.tap, on_swipe=self.swipe, device=target)
        self._touch_reader = reader
        reader.start()
        return True

    def page_lines(self, page: str | None = None) -> list[str]:
        """The text lines drawn on *page* (default: current page) last render."""
        with self._lock:
            if page is None:
                page = self._active_page
            key = _canonical_page(page) or str(page)
            return list(self._page_lines.get(key, []))

    def frame_png(self) -> bytes | None:
        """PNG bytes of the last rendered frame, or None before first render."""
        if Image is None:
            return None
        with self._lock:
            image = self.last_image
            if image is None:
                return None
            try:
                import io

                buffer = io.BytesIO()
                image.convert("RGB").save(buffer, format="PNG")
                return buffer.getvalue()
            except Exception:
                logger.debug("frame_png failed", exc_info=True)
                return None

    # Rendering

    def render(self, now: float | None = None, force: bool = False) -> bool:
        """Compose and push one frame.  Returns True when a frame was drawn."""
        if Image is None:
            self.last_error = (
                "Pillow (PIL) is not installed for %s - run .venv/bin/python3 main.py"
                % sys.executable
            )
            return False
        now = time.monotonic() if now is None else float(now)
        with self._lock:
            if not force and (now - self._last_render) < (1.0 / self.fps):
                return False
            self._last_render = now
            try:
                frame = self._compose(now)
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.exception("UI compose failed")
                return False
            if frame is None:
                return False
            self.last_image = frame
            self.render_count += 1
            self.last_error = None
            draw = getattr(self.display, "draw_frame", None)
            if not callable(draw):
                return False
            try:
                return bool(draw(frame))
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.exception("UI display draw failed")
                return False

    @staticmethod
    def _resolve_scene(scene_cfg: str, rotate: float, now: float | None) -> str:
        if scene_cfg == "rotate":
            if rotate > 0 and now is not None:
                return ("theme", "dragon", "both")[int(now // rotate) % 3]
            return "theme"
        if scene_cfg in ("theme", "dragon", "both"):
            return scene_cfg
        return "theme"

    def _call_renderer(self, renderer: dict) -> Any:
        try:
            image = renderer["fn"](self.width, self.height)
        except Exception:
            logger.exception("UI renderer failed")
            return None
        if image is None or not hasattr(image, "convert"):
            return None
        try:
            if image.size != (self.width, self.height):
                image = image.resize((self.width, self.height))
        except Exception:
            logger.debug("UI renderer resize failed", exc_info=True)
            return None
        return image

    def _call_background(self, background: Callable[[int, int], Any]) -> Any:
        try:
            backdrop = background(self.width, self.height)
        except Exception:
            logger.exception("UI background failed")
            return None
        if backdrop is None or not hasattr(backdrop, "convert"):
            return None
        try:
            if backdrop.size != (self.width, self.height):
                backdrop = backdrop.resize((self.width, self.height))
            return backdrop.convert("RGB")
        except Exception:
            logger.exception("UI background failed")
            return None

    def _layer_image(self, frame: Any, image: Any) -> Any:
        if getattr(image, "mode", "") == "RGBA":
            frame.paste(image, (0, 0), image)
            return frame
        return image.convert("RGB")

    def _chip_display_text(self, name: str, text: Any, counts: dict) -> str:
        raw = "" if text is None else str(text).strip()
        if not raw:
            return ""
        if name == "capture_engines" or raw.upper().startswith("CAP "):
            if counts and counts.get("total"):
                return "CAP " + count_text(counts)
        return sanitize_terms(raw)

    def _status_display_text(self, status: Any, counts: dict) -> str:
        raw = "" if status is None else str(status)
        text = sanitize_terms(raw)
        if raw.upper().startswith("CAP") and counts and counts.get("total"):
            text = "CAP " + count_text(counts)
            tail = re.search(r"crack .*$", raw)
            if tail:
                text += " | " + tail.group(0)
        return text

    def _display_chips(self, chips: list, counts: dict) -> list:
        shown = []
        for name, chip in chips:
            text = self._chip_display_text(name, chip.get("text", ""), counts)
            if not text:
                continue
            entry = dict(chip)
            entry["text"] = text
            shown.append((name, entry))
        return shown

    def _compose(self, now: float | None = None) -> Any:
        if Image is None:
            return None
        if now is None:
            now = time.monotonic()

        with self._lock:
            renderers = sorted(
                self._renderers.values(),
                key=lambda item: (-item["priority"], item["seq"]),
            )
            elements = list(self._elements.items())
            chips = (
                [
                    (name, dict(chip))
                    for name, chip in sorted(
                        self._chips.items(), key=lambda item: item[1]["seq"]
                    )
                ]
                if self._show_dock
                else []
            )
            status = self._status
            show_status = self._show_status
            background = self._background
            rotate = self.rotate_seconds
            scene_cfg = self.scene
            pages = list(self.pages)
            shared = self._shared_state
            if rotate > 0 and len(pages) > 1:
                if self._page_anchor is None:
                    self._page_anchor = now
                else:
                    steps = int((now - self._page_anchor) // rotate)
                    if steps > 0:
                        self._page_index = (self._page_index + steps) % len(pages)
                        self._page_anchor += steps * rotate
            page = pages[self._page_index] if pages else "scene"

        if not isinstance(shared, dict):
            shared = {}
        counts = capture_counts(shared)
        shown_chips = self._display_chips(chips, counts)
        active_scene = self._resolve_scene(scene_cfg, rotate, now)

        dragon = None
        interrupts = []
        panels = []
        generic = []
        for renderer in renderers:
            name = str(renderer.get("name", ""))
            if name == "loki_animation":
                dragon = renderer
            elif name in PANEL_RENDERERS:
                panels.append(renderer)
            elif renderer["priority"] >= 60 or name == "display-password":
                interrupts.append(renderer)
            else:
                generic.append(renderer)

        dragon_state = shared.get("loki_animation")
        alert_active = isinstance(dragon_state, dict) and bool(
            dragon_state.get("scared") or dragon_state.get("alert")
        )

        frame = None
        active_name: str | None = None
        if page in ("brain", "tools", "krawl") and _has_page_data(shared):
            if page == "brain":
                frame = self._render_brain_page(shared, shown_chips, now)
            elif page == "krawl":
                frame = self._render_krawl_page(shared, shown_chips)
            else:
                frame = self._render_tools_page(shared, shown_chips, now)
            active_name = page
        elif page in ("brain", "tools", "krawl") and panels:
            for renderer in panels:
                image = self._call_renderer(renderer)
                if image is None:
                    continue
                frame = self._layer_image(
                    Image.new("RGB", (self.width, self.height), (0, 0, 0)), image
                )
                active_name = str(renderer.get("name", ""))
                break

        if frame is None:
            frame, active_name = self._compose_scene(
                background, dragon, generic, active_scene, alert_active, rotate, now
            )

        # The cracked-AP card is a full-screen interrupt on the scene page
        # only.  brain/tools/krawl keep their own content (the PASSWORD
        # tile and chip still show the crack) instead of being hidden
        # behind the card the moment one handshake is cracked.
        page_view = page in ("brain", "tools", "krawl") and _has_page_data(shared)
        interrupted = False
        for renderer in ([] if page_view else interrupts):
            image = self._call_renderer(renderer)
            if image is None:
                continue
            frame = self._layer_image(frame, image)
            active_name = str(renderer.get("name", ""))
            interrupted = True
            break
        # A one-shot dragon alert still shows when the scene hides the dragon.
        if page != "scene" and alert_active and dragon is not None:
            image = self._call_renderer(dragon)
            if image is not None:
                frame = self._layer_image(frame, image)
                if active_name in (None, "brain", "tools", "krawl"):
                    active_name = "loki_animation (alert)"

        draw = ImageDraw.Draw(frame)

        for name, element in elements:
            try:
                if hasattr(element, "draw"):
                    element.draw(frame, draw)
                elif isinstance(getattr(element, "value", None), str) and element.value:
                    position = getattr(element, "position", (4, 4))
                    draw.text(tuple(position), element.value, fill=(255, 255, 255))
            except Exception:
                logger.exception("UI element %s draw failed", name)

        # Scene page: FEED / PLAY touch buttons (+ short press toast) and the
        # companion overlay (nameplate, status bubble, actor bots, control pills).
        buttons: dict[str, tuple[int, int, int, int]] = {}
        if page == "scene" and not interrupted:
            buttons = self._draw_scene_buttons(draw, now)
            self._draw_scene_overlay(draw, shared, now, buttons, self._dock_rect(shown_chips))
        else:
            self._clear_scene_overlay()
        with self._lock:
            self._buttons = buttons

        if shown_chips:
            self._draw_chips(draw, shown_chips)
        if page == "tools" and self._badusb_open:
            try:
                self._draw_badusb_overlay(draw, shared, now)
            except Exception:
                logger.exception("BadUSB overlay draw failed")
        elif page == "tools" and self._flipper_open:
            try:
                self._draw_flipper_overlay(draw, shared, now)
            except Exception:
                logger.exception("Flipper overlay draw failed")
        else:
            with self._lock:
                if self._badusb_buttons or self._badusb_rows:
                    self._badusb_buttons = {}
                    self._badusb_rows = []
                if self._flipper_buttons:
                    self._flipper_buttons = {}
        if show_status and status:
            self._draw_status_bar(draw, self._status_display_text(status, counts))
        self._draw_page_indicator(draw, page)

        self.active_renderer = active_name
        with self._lock:
            self._active_scene = active_scene
            self._active_page = page
        return frame

    def _compose_scene(
        self,
        background: Callable[[int, int], Any] | None,
        dragon: dict | None,
        generic: list,
        active_scene: str,
        alert_active: bool,
        rotate: float,
        now: float,
    ) -> tuple[Any, str | None]:
        include_theme = active_scene in ("theme", "both")
        include_dragon = active_scene in ("dragon", "both")
        frame = None
        used_bg = False
        used_dragon = False
        active_name: str | None = None
        if include_theme and background is not None:
            frame = self._call_background(background)
            if frame is not None:
                used_bg = True
        if frame is None:
            frame = Image.new("RGB", (self.width, self.height), (0, 0, 0))
        if used_bg:
            active_name = "themes"
        if dragon is not None and (include_dragon or alert_active):
            image = self._call_renderer(dragon)
            if image is not None:
                frame = self._layer_image(frame, image)
                used_dragon = True
                if used_bg and include_dragon:
                    active_name = "themes+loki_animation"
                elif include_dragon:
                    active_name = "loki_animation"
                elif active_name is None:
                    active_name = "loki_animation (alert)"
        if generic:
            candidates = []
            for renderer in generic:
                image = self._call_renderer(renderer)
                if image is None:
                    continue
                candidates.append((str(renderer.get("name", "")), image))
                if rotate <= 0:
                    break
            if candidates:
                index = 0
                if rotate > 0 and len(candidates) > 1:
                    index = int(now // rotate) % len(candidates)
                name, image = candidates[index]
                frame = self._layer_image(frame, image)
                active_name = name
        return frame, active_name

    # Page content (stats / tools)

    def _page_font(self, size: int) -> Any:
        key = max(6, int(size))
        font = self._fonts.get(key)
        if font is not None:
            return font
        font = None
        if ImageFont is not None:
            try:
                font = ImageFont.truetype("DejaVuSans.ttf", key)
            except Exception:
                try:
                    font = ImageFont.load_default(size=key)
                except TypeError:
                    try:
                        font = ImageFont.load_default()
                    except Exception:  # pragma: no cover
                        font = None
                except Exception:  # pragma: no cover
                    font = None
        self._fonts[key] = font
        return font

    def _draw_text(self, draw: Any, x: int, y: int, text: str, font: Any, fill: Any) -> None:
        try:
            draw.text((x, y), text, font=font, fill=fill)
        except Exception:
            try:
                draw.text(
                    (x, y),
                    str(text).encode("ascii", "replace").decode("ascii"),
                    font=font,
                    fill=fill,
                )
            except Exception:
                logger.debug("Page text draw failed", exc_info=True)

    def _dock_offset(self, chips: list) -> int:
        """Height of the top-right chip dock so page rows never run under it."""
        if not chips or not self._show_dock or self.width < 160 or self.height < 60:
            return 0
        visible = min(len(chips), max(0, (self.height - 24) // 16))
        return 4 + visible * 16 + 2

    def _dock_width(self, chips: list) -> int:
        """Width (px) the top-right chip dock occupies; 0 when it is hidden.

        `_draw_chips` packs the chips right-aligned, at most half the screen
        wide, so the dock is a narrow column in the top-right corner.  The
        tools tile grid uses this as a right inset (and starts at the top)
        instead of reserving the whole dock-height strip across the screen
        (`_dock_offset`), which left the tiles an 8px sliver once a few chips
        were up on the 480x320 boot screen.
        """
        if not chips or not self._show_dock or self.width < 160 or self.height < 60:
            return 0
        font = getattr(fonts.Small, "_font", None)
        chip_h, gap, pad_x, margin = 14, 2, 5, 4
        max_w = max(48, self.width // 2 - margin)
        bottom = self.height - (18 if (self._show_status and self._status) else 4)
        y = margin
        widest = 0
        try:
            probe = ImageDraw.Draw(Image.new("RGB", (8, 8)))
        except Exception:
            return 0
        for _name, chip in chips:
            if not isinstance(chip, dict):
                continue
            if y + chip_h > bottom:
                break
            text = str(chip.get("text", ""))
            if not text:
                continue
            text = self._fit_text(probe, text, font, max_w - 2 * pad_x)
            widest = max(widest, self._text_width(probe, text, font))
            y += chip_h + gap
        if widest <= 0:
            return 0
        # chip box = pad_x + text + pad_x, plus the right margin and 2px air
        return min(self.width, widest + 2 * pad_x + margin + 2)

    def _dock_rect(self, chips: list) -> tuple[int, int, int, int] | None:
        """Bounding box of the top-right chip dock drawn by `_draw_chips`.

        Mirrors `_draw_chips`' packing (chip_h 14, gap 2, margin 4) and
        `_dock_width` so the scene overlay (nameplate, status bubble, actor
        dots) can stay clear of the chips: the dock is drawn AFTER the overlay
        and would otherwise paint over a nameplate lifted above the dragon.
        None when the dock is hidden or no chip is shown.
        """
        if not chips or not self._show_dock or self.width < 160 or self.height < 60:
            return None
        chip_h, gap, margin = 14, 2, 4
        bottom = self.height - (18 if (self._show_status and self._status) else 4)
        y = margin
        count = 0
        for _name, chip in chips:
            if not isinstance(chip, dict):
                continue
            if y + chip_h > bottom:
                break
            if not str(chip.get("text", "")):
                continue
            y += chip_h + gap
            count += 1
        if not count:
            return None
        dock_w = self._dock_width(chips)
        if dock_w <= 0:
            return None
        return (self.width - dock_w, margin, self.width, y - gap)

    def _render_list_page(self, page_name: str, header: str, rows: list, top_offset: int = 0) -> Any:
        frame = Image.new("RGB", (self.width, self.height), (10, 14, 24))
        draw = ImageDraw.Draw(frame)
        width, height = self.width, self.height
        indicator = len(self.pages) > 1 and width >= 120 and height >= 60
        bottom = height - (18 if indicator else 4)
        if self._show_status and self._status:
            bottom -= 16
        top = 3 + max(0, int(top_offset))
        total = len(rows) + (1 if header else 0)
        available = max(1, bottom - top)
        row_h = max(7, min(13, available // max(1, total)))
        size = 10 if row_h >= 12 else (9 if row_h >= 10 else 8)
        font = self._page_font(size)
        y = top
        drawn: list[str] = []
        if header:
            self._draw_text(draw, 4, y, self._fit_text(draw, header, font, width - 8), font, (120, 255, 170))
            drawn.append(header)
            y += row_h
        for text, color in rows:
            if y + row_h > bottom:
                break
            fitted = self._fit_text(draw, text, font, width - 8)
            self._draw_text(draw, 4, y, fitted, font, color)
            drawn.append(text)
            y += row_h
        with self._lock:
            self._page_lines[page_name] = drawn
        return frame

    # Page content (brain / tools / krawl)

    def _chip_summary_text(self, shared: dict, chips: list, counts: dict) -> str:
        chip_texts = [str(chip.get("text", "")) for _name, chip in chips if chip.get("text")]
        if not chip_texts:
            if counts.get("total"):
                chip_texts.append("CAP " + count_text(counts))
            themes = shared.get("themes")
            if isinstance(themes, dict) and themes.get("active"):
                chip_texts.append("THEME " + str(themes["active"]))
            ai_state = shared.get("a2c_brain")
            if isinstance(ai_state, dict):
                chip_texts.append("A2C " + str(ai_state.get("current_action", "idle")))
            krawl = shared.get("krawl_honeypot")
            if not isinstance(krawl, dict):
                krawl = shared.get("krawl")
            if isinstance(krawl, dict):
                chip_texts.append("KRAWL " + ("online" if krawl.get("online") else "offline"))
        return " | ".join(chip_texts) if chip_texts else "none registered"

    @staticmethod
    def _format_pet(pet: Any) -> str:
        """One-line pet summary such as `fed 3 · plays 1 · happy · L1`."""
        if not isinstance(pet, dict):
            return ""
        parts = [f"fed {pet.get('fed', 0)}", f"plays {pet.get('plays', 0)}"]
        mood = pet.get("mood") or pet.get("mood_name")
        if mood:
            parts.append(str(mood))
        if pet.get("level") not in (None, ""):
            parts.append(f"L{pet.get('level')}")
        return " · ".join(parts)

    def _render_brain_page(self, shared: dict, chips: list, now: float | None = None) -> Any:
        """BRAIN page: what the brain decided, what it was paid and why."""
        counts = capture_counts(shared)
        state = shared.get("a2c_brain")
        header = "BRAIN  A2C"
        rows: list[tuple[str, tuple[int, int, int]]] = []
        if isinstance(state, dict):
            tag, reason, _fix = _plugin_row("a2c_brain", shared)
            header = f"BRAIN  A2C {tag} {reason}"
            breakdown = state.get("reward_breakdown")
            if not isinstance(breakdown, dict):
                breakdown = {}
            reward = _points(state.get("last_reward"))
            if reward is None:
                reward = _points(breakdown.get("total"))
            if reward is None:
                reward_line = "REWARD n/a"
                reward_color = (255, 210, 90)
            else:
                reward_line = f"REWARD {reward:+.2f}"
                clip = _points(state.get("reward_clip"))
                if clip is None:
                    clip = _points(breakdown.get("clip", breakdown.get("reward_clip")))
                if clip is not None and clip > 0:
                    reward_line += f" / {clip:.1f} clip"
                if breakdown.get("capped"):
                    reward_line += " capped"
                value = _points(state.get("last_value"))
                if value is not None:
                    reward_line += f" · value {value:+.3f}"
                reason = breakdown.get("reason")
                if isinstance(reason, str) and reason.strip() and reason.strip() not in ("ok", "capped"):
                    reward_line += f" · {sanitize_terms(reason.strip())}"
                reward_color = (120, 255, 170) if reward > 0 else (255, 210, 90)
            rows.append((reward_line, reward_color))
            terms = _reward_terms(state)
            if terms:
                for term, points in terms[:8]:
                    rows.append((f"  {term} {points:+.2f}", (200, 230, 255)))
                if len(terms) > 8:
                    rows.append((f"  +{len(terms) - 8} more terms", (170, 180, 200)))
            else:
                rows.append(("  terms: not reported yet", (170, 180, 200)))
            obs = state.get("observation")
            if isinstance(obs, dict):
                obs_parts = []
                for label, key in (
                    ("ap", "ap_count"),
                    ("cl", "client_count"),
                    ("err", "error_count"),
                    ("run", "running_count"),
                    ("crack", "crack_count"),
                    ("+cr", "delta_cracks"),
                ):
                    if key in obs:
                        obs_parts.append(f"{label} {obs.get(key, 0)}")
                if obs_parts:
                    rows.append(("OBS " + " ".join(obs_parts), (200, 215, 240)))
            probs = state.get("action_probs")
            if isinstance(probs, dict) and probs:
                ranked = []
                for name, value in probs.items():
                    number = _points(value)
                    if number is not None:
                        ranked.append((str(name), number))
                ranked.sort(key=lambda item: -item[1])
                if ranked:
                    rows.append((
                        "PROBS " + " ".join(f"{name} {value * 100:.0f}%" for name, value in ranked[:4]),
                        (200, 215, 240),
                    ))
            hint = state.get("hint")
            if isinstance(hint, str) and hint.strip():
                rows.append(("HINT " + sanitize_terms(hint), (170, 190, 215)))
        else:
            rows.append(("A2C OPT brain not reporting", TAG_COLORS["OPT"]))
        pet_line = self._format_pet(shared.get("pet"))
        if pet_line:
            rows.append(("PET " + pet_line, (220, 210, 255)))
        krawl = shared.get("krawl_honeypot")
        if not isinstance(krawl, dict):
            krawl = shared.get("krawl")
        if isinstance(krawl, dict):
            tag, reason, _fix = _plugin_row("krawl_honeypot", shared)
            rows.append((f"KRAWL {tag} {reason}", TAG_COLORS[tag]))
        else:
            rows.append(("KRAWL FB not reporting", TAG_COLORS["FB"]))
        if counts.get("total"):
            rows.append((f"ENGINES {count_text(counts)} / {counts['total']}", (200, 215, 240)))
        rows.append(("CHIPS " + self._chip_summary_text(shared, chips, counts), (200, 215, 240)))
        return self._render_list_page("brain", header, rows, top_offset=self._dock_offset(chips))

    def _tool_rows(self, shared: dict) -> list[tuple[str, str, str, str]]:
        rows: list[tuple[str, str, str, str]] = []
        seen: set[str] = set()
        for name, record in _engine_items(shared):
            tag, reason, fix = classify_engine(name, record)
            rows.append((name, tag, reason, fix))
            seen.add(name.strip().lower())
        capture = shared.get("capture_engines") if isinstance(shared, dict) else None
        clone = capture.get("mimikatz_clone") if isinstance(capture, dict) else None
        if isinstance(clone, dict) and clone.get("found") and "mimikatz clone" not in seen:
            launchable = bool(clone.get("launchable"))
            path = str(clone.get("path") or "")
            exe_rel = str(clone.get("exe_rel") or "")
            if exe_rel:
                reason = f"{path} · {exe_rel}"
                if clone.get("via") == "wine":
                    reason += " · wine"
                elif clone.get("via") == "no-wine":
                    reason += " · wine missing"
            else:
                reason = f"{path} · source only — add x64/mimikatz.exe"
            rows.append((
                "mimikatz clone",
                "RUN" if launchable else "FB",
                sanitize_terms(reason),
                "" if launchable else "add x64/mimikatz.exe to the clone or install pypykatz",
            ))
            seen.add("mimikatz clone")
        with self._lock:
            renderer_names = {str(name) for name in self._renderers}
        for name, tag, reason, fix in _plugin_items(shared, renderer_names):
            if name.strip().lower() in seen:
                continue
            rows.append((name, tag, reason, fix))
            seen.add(name.strip().lower())
        extra = shared.get("tools")
        if isinstance(extra, list):
            for entry in extra:
                if not isinstance(entry, dict):
                    continue
                name = entry.get("name") or entry.get("id")
                if not name:
                    continue
                name = str(name)
                if name.strip().lower() in seen:
                    continue
                tag = _classify_state(entry.get("tag") or entry.get("state") or entry.get("status")) or "FB"
                reason = _first_text(entry, ("reason", "detail", "message", "description", "summary"))
                fix = _first_text(entry, ("fix", "fix_command", "hint", "install"))
                rows.append((name, tag, sanitize_terms(reason) or "standby", sanitize_terms(fix)))
                seen.add(name.strip().lower())
        return rows

    def _tool_tiles(self, shared: dict, now: float | None = None) -> list[tuple[str, str, tuple[int, int, int]]]:
        """Built-in tools tiles: (title, value, color), used when loki_tiles is absent."""
        tiles: list[tuple[str, str, tuple[int, int, int]]] = []
        capture = shared.get("capture_engines")
        cracks = capture.get("cracks") if isinstance(capture, dict) else None
        crack = None
        crack_total = 0
        if isinstance(cracks, list):
            valid = [
                c for c in cracks
                if isinstance(c, dict) and (c.get("ssid") or c.get("passwd"))
            ]
            crack_total = len(valid)
            if valid:
                crack = valid[-1]
        if crack is not None:
            value = f"{crack.get('ssid', '?')}: {crack.get('passwd', '?')}"
            if crack_total > 1:
                value += f" +{crack_total - 1}"
            tiles.append(("PASSWORDS", value, (255, 210, 120)))
        else:
            shown = self.get("display-password")
            if isinstance(shown, str) and shown.strip():
                tiles.append(("PASSWORDS", sanitize_terms(shown.strip()), (255, 210, 120)))
            else:
                tiles.append(("PASSWORDS", "waiting for cracks", (150, 165, 190)))
        system = shared.get("system") if isinstance(shared.get("system"), dict) else {}
        temp = _points(system.get("cpu_temp"))
        load = _points(system.get("cpu_load"))
        ram = _points(system.get("ram_pct"))
        parts = []
        if temp is not None:
            parts.append(f"{temp:.0f}C")
        if load is not None:
            parts.append(f"cpu {load:.0f}%")
        if ram is not None:
            parts.append(f"ram {ram:.0f}%")
        if parts:
            tiles.append(("MEMTEMP", " ".join(parts), (180, 235, 255)))
        else:
            tiles.append(("MEMTEMP", "no temp yet", (150, 165, 190)))
        ip_text = host_ip_text(shared, now)
        tiles.append(("IP", ip_text, (180, 235, 255) if ip_text != "no ip" else (150, 165, 190)))
        counts = capture_counts(shared)
        if counts.get("total"):
            engine_text = count_text(counts) + f" / {counts['total']}"
            engine_color = (90, 235, 140) if counts["fb"] == 0 and counts["hw"] == 0 else (255, 190, 80)
        else:
            engine_text, engine_color = "no data yet", (150, 165, 190)
        tiles.append(("ENGINES", engine_text, engine_color))
        ai_state = shared.get("a2c_brain")
        if isinstance(ai_state, dict):
            tag, reason, _fix = _plugin_row("a2c_brain", shared)
            tiles.append(("A2C BRAIN", reason, TAG_COLORS[tag]))
        else:
            tiles.append(("A2C BRAIN", "not reporting", (150, 165, 190)))
        krawl = shared.get("krawl_honeypot")
        if not isinstance(krawl, dict):
            krawl = shared.get("krawl")
        if isinstance(krawl, dict):
            tag, reason, _fix = _plugin_row("krawl_honeypot", shared)
            tiles.append(("KRAWL", reason, TAG_COLORS[tag]))
        else:
            tiles.append(("KRAWL", "not reporting", (150, 165, 190)))
        themes = shared.get("themes")
        if isinstance(themes, dict) and themes.get("active"):
            tiles.append(("THEME", sanitize_terms(str(themes["active"])), (200, 215, 240)))
        dragon = shared.get("loki_animation")
        if isinstance(dragon, dict) and dragon.get("stage"):
            mood = "alert" if (dragon.get("scared") or dragon.get("alert")) else str(dragon.get("mood") or "calm")
            tiles.append((
                "DRAGON",
                f"{dragon.get('stage')} L{dragon.get('level', 1)} {mood}",
                (200, 215, 240),
            ))
        flipper = flipper_snapshot(shared)
        flipper_text = f"{flipper['line']} · {flipper['event_line']}".strip(" ·")
        tiles.append(("FLIPPER", flipper_text, TAG_COLORS.get(flipper["tag"], (200, 220, 240))))
        pet = self._format_pet(shared.get("pet"))
        if pet:
            tiles.append(("PET", pet, (220, 210, 255)))
        extra = shared.get("tiles")
        if isinstance(extra, list):
            for entry in extra:
                if isinstance(entry, dict):
                    name = _first_text(entry, ("name", "title", "label"))
                    value = _first_text(entry, ("value", "text", "detail", "state", "reason"))
                    if name and value:
                        tiles.append((sanitize_terms(name), sanitize_terms(value), (200, 220, 240)))
        return tiles

    @staticmethod
    def _tile_line(tile: dict) -> str:
        title = str(tile.get("title") or tile.get("name") or "").strip()
        lines = tile.get("lines")
        text = ""
        if isinstance(lines, (list, tuple)) and lines:
            text = " ".join(str(line) for line in lines if str(line).strip())
        if not text:
            text = str(tile.get("text") or tile.get("value") or "").strip()
        if title and text:
            return f"{title}: {text}"
        return title or text

    def _render_builtin_tiles(self, shared: dict, top: int, tiles_bottom: int, now: float | None) -> tuple[Any, list]:
        width, height = self.width, self.height
        frame = Image.new("RGB", (width, height), (10, 14, 24))
        draw = ImageDraw.Draw(frame)
        area_top = max(0, top)
        area_bottom = max(area_top + 20, height - tiles_bottom)
        grid_h = area_bottom - area_top
        tile_list = self._tool_tiles(shared, now)
        cols = 3 if (len(tile_list) > 8 or width >= 380) else 2
        gap = 3
        tile_w = max(40, (width - 8 - gap * (cols - 1)) // cols)
        rows = max(1, (len(tile_list) + cols - 1) // cols)
        tile_h = max(16, (grid_h - gap * (rows - 1)) // rows)
        name_font = self._page_font(7)
        value_font = self._page_font(9 if tile_h >= 22 else 8)
        tiles: list[dict] = []
        for index, (name, value, color) in enumerate(tile_list):
            row = index // cols
            col = index % cols
            x0 = 4 + col * (tile_w + gap)
            y0 = area_top + row * (tile_h + gap)
            box = (x0, y0, x0 + tile_w - 1, y0 + tile_h - 1)
            try:
                draw.rounded_rectangle(box, radius=4, fill=(16, 22, 36), outline=(52, 70, 98))
            except Exception:
                draw.rectangle(box, fill=(16, 22, 36), outline=(52, 70, 98))
            title = sanitize_terms(name)
            self._draw_text(draw, x0 + 4, y0 + 1, self._fit_text(draw, title, name_font, tile_w - 8), name_font, (120, 150, 190))
            fitted = self._fit_text(draw, value, value_font, tile_w - 8)
            self._draw_text(draw, x0 + 4, y0 + min(tile_h - 11, 10), fitted, value_font, color)
            tiles.append({
                "id": name.strip().lower().replace(" ", "_"),
                "title": title,
                "text": value,
                "lines": [value],
                "color": color,
                "x": x0, "y": y0, "w": tile_w, "h": tile_h,
                "col": col, "row": row, "cols": cols, "rows": rows,
                "page": "tools",
            })
        return frame, tiles

    def _render_tools_tiles(self, shared: dict, chips: list, tiles_bottom: int, now: float | None) -> tuple[Any, list]:
        """Draw the tiles grid with loki_tiles when importable, else built in.

        The chip dock only occupies the top-right corner, so the grid starts
        at the top of the screen and stops right=dock_width short of it; when
        the dock cannot be measured it falls back to reserving the whole
        dock-height strip (top=_dock_offset) like the built-in tiles do.
        """
        dock_w = self._dock_width(chips)
        top = self._dock_offset(chips)
        renderer_names = []
        with self._lock:
            renderer_names = sorted(str(name) for name in self._renderers)
        # Legacy pwnagotchi-style widget value (ui.set('display-password',
        # 'SSID: passwd')) when the plugin snapshot has no ssid yet.
        tile_shared = shared
        legacy_pw = self._values.get("display-password") if isinstance(self._values, dict) else None
        if isinstance(legacy_pw, str) and legacy_pw.strip():
            state = shared.get("display-password") if isinstance(shared, dict) else None
            if not (isinstance(state, dict) and str(state.get("ssid") or "").strip()):
                tile_shared = dict(shared) if isinstance(shared, dict) else {}
                tile_shared["display-password"] = {"line": legacy_pw.strip()}
        try:
            from loki_tiles import render_tiles, tiles_to_lines  # type: ignore
        except Exception:
            render_tiles = None
            tiles_to_lines = None
        if callable(render_tiles):
            try:
                extra = {"right": dock_w} if dock_w else {}
                result = render_tiles(
                    tile_shared,
                    self.width,
                    self.height,
                    renderer_names=renderer_names,
                    top=(0 if dock_w else top),
                    bottom=tiles_bottom,
                    **extra,
                )
                if isinstance(result, tuple) and len(result) == 2:
                    frame, tiles = result
                    if frame is not None and hasattr(frame, "convert"):
                        kept = [dict(tile) for tile in tiles if isinstance(tile, dict)]
                        return frame.convert("RGB"), kept
            except Exception:
                logger.exception("loki_tiles.render_tiles failed; using built-in tiles")
        self._tiles_to_lines_fn = tiles_to_lines if callable(tiles_to_lines) else None
        return self._render_builtin_tiles(shared, top, tiles_bottom, now)

    def _render_tools_page(self, shared: dict, chips: list, now: float | None = None) -> Any:
        width, height = self.width, self.height
        counts = capture_counts(shared)
        header = "TOOLS  CAP " + count_text(counts)
        if counts.get("total"):
            header += f" / {counts['total']}"
        tool_rows = self._tool_rows(shared)
        if not tool_rows:
            tool_rows = [("none", "FB", "no tools reporting yet", "wait for first tick")]
        row_texts: list[tuple[str, tuple[int, int, int]]] = []
        fix_hint = ""
        for name, tag, reason, fix in tool_rows:
            reason = sanitize_terms(reason) or "standby"
            fix = sanitize_terms(fix)
            text = f"{tag} {name:<14} {reason}"
            if fix and tag != "RUN":
                text += f"  > {fix}"
                if not fix_hint and "see engines" not in fix:
                    fix_hint = f"FIX {name}: {fix}"
            row_texts.append((text, TAG_COLORS.get(tag, (220, 230, 240))))
        if width < 240 or height < 140:
            return self._render_list_page("tools", header, row_texts, top_offset=self._dock_offset(chips))

        indicator_h = 18 if len(self.pages) > 1 else 4
        status_h = 16 if (self._show_status and self._status) else 0
        band_bottom = height - indicator_h - status_h
        half = (len(row_texts) + 1) // 2
        row_h = 11 if half <= 12 else max(8, 120 // half)
        header_h = 12
        band_h = header_h + half * row_h + (10 if fix_hint else 0)
        band_h = min(band_h, max(24, band_bottom - 48))
        tiles_bottom = indicator_h + status_h + band_h
        frame, tiles = self._render_tools_tiles(shared, chips, tiles_bottom, now)
        draw = ImageDraw.Draw(frame)
        band_top = max(0, height - tiles_bottom)
        header_font = self._page_font(9)
        drawn: list[str] = [header]
        self._draw_text(draw, 4, band_top, self._fit_text(draw, header, header_font, width - 8), header_font, (120, 255, 170))
        line_fn = getattr(self, "_tiles_to_lines_fn", None)
        tile_lines: list[str] = []
        if callable(line_fn):
            try:
                tile_lines = [str(line) for line in line_fn(tiles)]
            except Exception:
                logger.debug("tiles_to_lines failed", exc_info=True)
        if not tile_lines:
            tile_lines = [self._tile_line(tile) for tile in tiles]
            tile_lines = [line for line in tile_lines if line]
        drawn.extend(tile_lines)
        y = band_top + header_h
        font = self._page_font(9 if row_h >= 11 else 8)
        col_w = (width - 8) // 2
        right_x = width // 2 + 2
        left_half = row_texts[:half]
        right_half = row_texts[half:]
        for i in range(half):
            if y + row_h > band_bottom:
                break
            text, color = left_half[i]
            self._draw_text(draw, 4, y, self._fit_text(draw, text, font, col_w - 6), font, color)
            drawn.append(text)
            if i < len(right_half):
                rtext, rcolor = right_half[i]
                self._draw_text(draw, right_x, y, self._fit_text(draw, rtext, font, col_w - 6), font, rcolor)
                drawn.append(rtext)
            y += row_h
        if fix_hint and y + 10 <= band_bottom:
            self._draw_text(draw, 4, y, self._fit_text(draw, fix_hint, font, width - 8), font, (255, 220, 130))
            drawn.append(fix_hint)
        with self._lock:
            self._tiles = tiles
            self._page_lines["tools"] = drawn
        return frame

    # Krawl page (attacker world map + recent entries)

    def _krawl_basemap_image(self, width: int, height: int) -> Any:
        key = (int(width), int(height))
        if self._krawl_basemap is not None and self._krawl_basemap_key == key:
            return self._krawl_basemap
        try:
            from dragon.attacker_map import render_basemap

            image = render_basemap(int(width), int(height))
        except Exception:
            logger.debug("Krawl basemap unavailable", exc_info=True)
            return None
        self._krawl_basemap = image
        self._krawl_basemap_key = key
        return image

    @staticmethod
    def _krawl_place(entry: dict) -> str:
        if entry.get("local"):
            return "local"
        city = str(entry.get("city") or "").strip()
        country = str(entry.get("country") or "").strip()
        if city and country:
            return f"{city} {country}"
        return city or country or "unknown"

    @staticmethod
    def _age_text(age: Any) -> str:
        if isinstance(age, bool) or age is None:
            return ""
        try:
            seconds = max(0, int(float(age)))
        except (TypeError, ValueError):
            return ""
        if seconds < 60:
            return f"{seconds}s"
        if seconds < 3600:
            return f"{seconds // 60}m"
        return f"{seconds // 3600}h"

    def _krawl_entry_line(self, entry: dict) -> str:
        parts = [str(entry.get("ip") or "?")]
        place = self._krawl_place(entry)
        if place:
            parts.append(place)
        try:
            requests = int(entry.get("requests", 0) or 0)
        except (TypeError, ValueError):
            requests = 0
        if requests:
            parts.append(f"{requests}req")
        age = self._age_text(entry.get("age"))
        if age:
            parts.append(age)
        return " ".join(parts)

    def _render_krawl_page(self, shared: dict, chips: list) -> Any:
        """KRAWL page: the attacker world map plus the latest locations."""
        width, height = self.width, self.height
        krawl = shared.get("krawl_honeypot")
        if not isinstance(krawl, dict):
            krawl = shared.get("krawl")
        map_snap = shared.get("krawl_map")
        if not isinstance(map_snap, dict):
            map_snap = {}
        entries = [item for item in (map_snap.get("entries") or []) if isinstance(item, dict)]
        online = None
        if isinstance(krawl, dict):
            online = bool(krawl.get("online"))
        elif "online" in map_snap:
            online = bool(map_snap.get("online"))
        header = "KRAWL  " + ("online" if online else "offline")
        if isinstance(krawl, dict):
            header += (
                f" · {krawl.get('honeypot_triggers', 0)} hits"
                f" · {krawl.get('credentials_captured', 0)} creds"
            )
        header += f" · {len(entries)} on map"
        entry_lines = [self._krawl_entry_line(entry) for entry in entries]
        status_message = ""
        if not entries:
            if not map_snap or map_snap.get("enabled") is False:
                status_message = "krawl map off — waiting for map data"
            elif map_snap.get("error"):
                status_message = sanitize_terms(str(map_snap.get("error")))
            elif online is False:
                status_message = "krawl offline — waiting for attacker hits"
            else:
                status_message = "no attacker locations yet"
        if width < 240 or height < 140:
            rows = [(line, (220, 235, 255)) for line in entry_lines]
            if status_message:
                rows = [(status_message, (170, 180, 200))]
            return self._render_list_page("krawl", header, rows, top_offset=self._dock_offset(chips))
        frame = Image.new("RGB", (width, height), (10, 14, 24))
        draw = ImageDraw.Draw(frame)
        indicator = len(self.pages) > 1 and width >= 120 and height >= 60
        bottom = height - (18 if indicator else 4)
        if self._show_status and self._status:
            bottom -= 16
        top = 3 + self._dock_offset(chips)
        header_font = self._page_font(9)
        drawn: list[str] = [header]
        self._draw_text(draw, 4, top, self._fit_text(draw, header, header_font, width - 8), header_font, (120, 255, 170))
        content_top = top + 12
        content_h = max(16, bottom - content_top)
        map_w = max(80, int((width - 10) * 0.56))
        map_x = 4
        basemap = self._krawl_basemap_image(map_w, content_h)
        if basemap is not None:
            frame.paste(basemap, (map_x, content_top))
            project = None
            marker_color = None
            try:
                from dragon.attacker_map import marker_color, project  # type: ignore
            except Exception:
                project = None
            if callable(project) and callable(marker_color):
                for entry in entries:
                    lat = _points(entry.get("lat"))
                    lon = _points(entry.get("lon"))
                    if lat is None or lon is None:
                        continue
                    try:
                        px, py = project(lat, lon, map_w, content_h)
                        color = marker_color(entry)
                        cx = map_x + int(px)
                        cy = content_top + int(py)
                        if entry.get("pulse") is not None:
                            draw.ellipse((cx - 7, cy - 7, cx + 7, cy + 7), outline=color)
                        draw.ellipse((cx - 3, cy - 3, cx + 3, cy + 3), fill=color)
                    except Exception:
                        logger.debug("Krawl marker draw failed", exc_info=True)
        else:
            self._draw_text(draw, map_x + 4, content_top + 4, "map unavailable", self._page_font(9), (150, 165, 190))
        side_x = map_x + map_w + 6
        side_w = max(40, width - side_x - 4)
        font = self._page_font(8)
        line_h = 10
        max_lines = max(1, content_h // line_h)
        y = content_top
        if status_message:
            self._draw_text(draw, side_x, y, self._fit_text(draw, status_message, font, side_w), font, (170, 180, 200))
            drawn.append(status_message)
        listed = entry_lines[: max_lines - (1 if len(entry_lines) > max_lines else 0)]
        for line in listed:
            if y + line_h > bottom:
                break
            self._draw_text(draw, side_x, y, self._fit_text(draw, line, font, side_w), font, (220, 235, 255))
            drawn.append(line)
            y += line_h
        hidden = len(entry_lines) - len(listed)
        if hidden > 0 and y + line_h <= bottom:
            more = f"+{hidden} more attackers"
            self._draw_text(draw, side_x, y, more, font, (170, 180, 200))
            drawn.append(more)
        with self._lock:
            self._page_lines["krawl"] = drawn
        return frame

    # Scene page buttons (FEED / PLAY)

    def _scene_button_rects(self) -> dict[str, tuple[int, int, int, int]]:
        width, height = self.width, self.height
        if width < 160 or height < 100:
            return {}
        show_status = self._show_status and bool(self._status)
        strip = 12 if len(self.pages) > 1 else 0
        bottom = height - (18 if show_status else 4) - strip - 4
        bw = 64 if width >= 320 else 54
        bh = 22
        gap = 6
        x = 6
        rects: dict[str, tuple[int, int, int, int]] = {}
        for action in SCENE_BUTTONS:
            rects[action] = (x, bottom - bh, x + bw, bottom)
            x += bw + gap
        return rects

    def _draw_scene_buttons(self, draw: Any, now: float) -> dict[str, tuple[int, int, int, int]]:
        rects = self._scene_button_rects()
        if not rects:
            return {}
        font = self._page_font(10)
        for action, rect in rects.items():
            x0, y0, x1, y1 = rect
            try:
                draw.rounded_rectangle(rect, radius=5, fill=BUTTON_FILL, outline=BUTTON_EDGE, width=1)
            except Exception:
                draw.rectangle(rect, fill=BUTTON_FILL, outline=BUTTON_EDGE)
            label = BUTTON_LABELS.get(action, action.upper())
            tw = self._text_width(draw, label, font)
            self._draw_text(draw, x0 + max(2, (x1 - x0 - tw) // 2), y0 + 4, label, font, BUTTON_EDGE)
        toast = self._toast
        if isinstance(toast, dict) and now < float(toast.get("until", 0.0)):
            text = sanitize_terms(toast.get("text", ""))
            if text:
                tf = self._page_font(9)
                fitted = self._fit_text(draw, text, tf, self.width - 16)
                tw = self._text_width(draw, fitted, tf)
                ty = max(0, min(rect[1] for rect in rects.values()) - 14)
                tx = max(4, min(self.width - tw - 8, 6))
                try:
                    draw.rounded_rectangle(
                        (tx - 3, ty - 2, tx + tw + 4, ty + 11),
                        radius=3,
                        fill=(12, 20, 34),
                        outline=BUTTON_EDGE,
                    )
                except Exception:
                    draw.rectangle((tx - 3, ty - 2, tx + tw + 4, ty + 11), fill=(12, 20, 34))
                self._draw_text(draw, tx, ty, fitted, tf, (235, 255, 240))
        return rects

    # Scene companion overlay: nameplate, status bubble, actor bots, control pills

    def _clear_scene_overlay(self) -> None:
        with self._lock:
            self._control_buttons = {}
            self._controls_state = []
            self._companion_state = None

    def _scene_pet_reaction_text(self, shared: dict, now: float) -> str:
        """Fresh FEED/PLAY reaction text ('') while its ~3 s window is open."""
        reaction = self._scene_reaction
        if isinstance(reaction, dict):
            try:
                until = float(reaction.get("until", 0.0))
            except (TypeError, ValueError):
                until = 0.0
            if now < until:
                text = _plain_text(reaction.get("text"), 46)
                if text:
                    return text
        # FEED/PLAY triggered from the dashboard / web API (pet_actions writes
        # last_ts + last_message): show the same reaction for a few seconds.
        pet = shared.get("pet") if isinstance(shared, dict) else None
        if isinstance(pet, dict):
            ts = _num_float(pet.get("last_ts"))
            message = pet.get("last_message")
            if ts is not None and isinstance(message, str) and message.strip():
                try:
                    age = time.time() - ts
                except Exception:
                    age = -1.0
                if 0.0 <= age <= 3.5:
                    return _plain_text(message, 46)
        return ""

    def _draw_scene_overlay(
        self,
        draw: Any,
        shared: dict,
        now: float,
        buttons: dict[str, tuple[int, int, int, int]],
        dock_rect: Any = None,
    ) -> None:
        """Draw the companion nameplate + status bubble + actor-bot dots and
        the live control pills on the scene page.

        Reads shared_state["companion"] (name/level/useful/line/brain),
        shared_state["companion_brain"]["actors"] and shared_state
        ["loki_controls"] ({"actions", "live"}).  When none of those carry
        usable data nothing is drawn and the frame stays pixel-identical to a
        scene without the overlay.  *dock_rect* is the top-right chip dock box
        (`_dock_rect`, drawn after the overlay): the lifted nameplate, bubble
        and actor dots slide left of it so the chips never cover them.
        """
        width, height = self.width, self.height
        if width < 220 or height < 130:
            self._clear_scene_overlay()
            return
        comp = scene_companion(shared)
        actions, live = scene_controls(shared)
        if comp is None and not actions and not live:
            self._clear_scene_overlay()
            return
        reaction = self._scene_pet_reaction_text(shared, now)
        # The dragon renderer may publish its sprite box / current anim in
        # shared_state["loki_animation"]; the overlay stays clear of the box
        # (and draws nothing dragon-related itself).
        dragon_rect = scene_dragon_rect(shared)
        dragon_anim = scene_dragon_anim(shared)

        show_status = self._show_status and bool(self._status)
        strip = 12 if len(self.pages) > 1 else 0
        strip_top = height - (18 if show_status else 4) - strip
        row_bottom = strip_top - 2  # 2 px above the page strip
        name_font = self._page_font(10)
        small_font = self._page_font(9)

        def _pill(rect, fill, edge, radius=8, outline=True):
            try:
                if outline:
                    draw.rounded_rectangle(rect, radius=radius, fill=fill, outline=edge, width=1)
                else:
                    draw.rounded_rectangle(rect, radius=radius, fill=fill)
            except Exception:
                if outline:
                    draw.rectangle(rect, fill=fill, outline=edge)
                else:
                    draw.rectangle(rect, fill=fill)

        # ---- nameplate (bottom-right, above the page strip)
        plate_rect = None
        plate_y0 = plate_y1 = row_bottom
        plate_x0 = None
        accent = COMPANION_PANEL_EDGE
        if comp is not None:
            raw_color = comp.get("color")
            if isinstance(raw_color, (list, tuple)) and len(raw_color) == 3:
                accent = tuple(int(channel) for channel in raw_color)
            plate_name = (comp.get("name") or "LOKI")[:20].upper()
            plate_role = (comp.get("role") or "")[:22]
            plate_brain = _scene_brain_text(comp.get("brain"))
            extras: list[str] = []
            if comp.get("level") is not None:
                extras.append(f"L{comp['level']}")
            if comp.get("useful"):
                extras.append(f"help {comp['useful']}")
            extra_text = " · ".join(extras)
            name_w = self._text_width(draw, plate_name, name_font)
            brain_w = self._text_width(draw, plate_brain, small_font) if plate_brain else 0
            middle_text = plate_role
            middle_w = self._text_width(draw, middle_text, small_font) if middle_text else 0
            inner = name_w
            if middle_w:
                inner += 6 + middle_w
            if brain_w:
                inner += 6 + brain_w
            min_w = 168 if width >= 360 else 120
            max_w = max(80, min(260, width - 8))
            plate_w = min(max_w, max(min_w, inner + 12))
            plate_x0 = width - 4 - plate_w
            plate_y0 = row_bottom - CONTROL_PILL_H
            plate_y1 = row_bottom
            plate_rect = (plate_x0, plate_y0, width - 4, plate_y1)
            if dragon_rect and _rects_overlap(plate_rect, dragon_rect):
                lifted_y1 = min(plate_y1, int(dragon_rect[1]) - 3)
                lifted_y0 = lifted_y1 - CONTROL_PILL_H
                if lifted_y0 >= 2:
                    plate_y0, plate_y1 = lifted_y0, lifted_y1
                    plate_rect = (plate_x0, plate_y0, width - 4, plate_y1)
                else:
                    plate_rect = None
            if plate_rect is not None and dock_rect and _rects_overlap(plate_rect, dock_rect):
                # The chip dock paints AFTER the overlay: a nameplate lifted
                # above the dragon would land under the top-right chips, so
                # slide it left of the dock column (staying clear of the dragon).
                shifted = _avoid_rects(plate_rect, (dragon_rect, dock_rect))
                if shifted is not None:
                    plate_rect = shifted
                    plate_x0, plate_y0, plate_y1 = shifted[0], shifted[1], shifted[3]
            if plate_rect is not None:
                # Cover the baked theme caption pill (themes._caption draws it at
                # bottom-right height-9) so the live nameplate replaces it.
                caption_w = max(96, int(176 * width / 480))
                mask_left = min(plate_x0, width - caption_w) - 2
                try:
                    _pill((max(0, mask_left), row_bottom - CONTROL_PILL_H - 1, width - 5, height - 7),
                          COMPANION_PANEL_FILL, COMPANION_PANEL_FILL, radius=8, outline=False)
                except Exception:
                    pass
                _pill(plate_rect, COMPANION_PANEL_FILL, accent, radius=8)
                inner_left = plate_rect[0] + 6
                inner_right = plate_rect[2] - 6
                name_text = self._fit_text(draw, plate_name, name_font, max(16, inner_right - inner_left))
                self._draw_text(draw, inner_left, plate_y0 + 3, name_text, name_font, COMPANION_TEXT)
                cursor = inner_left + self._text_width(draw, name_text, name_font) + 6
                if plate_brain:
                    brain_fit = self._fit_text(draw, plate_brain, small_font, max(16, inner_right - cursor))
                    brain_w2 = self._text_width(draw, brain_fit, small_font) if brain_fit else 0
                    if brain_fit and brain_w2 and cursor + brain_w2 <= inner_right:
                        bx = inner_right - brain_w2
                        self._draw_text(draw, bx, plate_y0 + 4, brain_fit, small_font, COMPANION_BRAIN_TEXT)
                        inner_right = bx - 6
                if plate_role and inner_right - cursor >= 12:
                    role_fit = self._fit_text(draw, plate_role, small_font, inner_right - cursor)
                    if role_fit:
                        self._draw_text(draw, cursor, plate_y0 + 4, role_fit, small_font, COMPANION_MUTED)
                        cursor += self._text_width(draw, role_fit, small_font) + 6
                if extra_text and inner_right - cursor >= self._text_width(draw, extra_text, small_font):
                    self._draw_text(draw, cursor, plate_y0 + 4, extra_text, small_font, COMPANION_MUTED)

        # ---- status bubble (reaction > fresh quip > live status > companion line)
        # A fresh companion quip ("speaking", < line_seconds old -- crack,
        # engine up/down, handshake, ...) is meant to be readable for its
        # whole window (docs/companions.md priority 1), so it outranks the
        # live control line; once it stops speaking the live line returns.
        fresh_quip = ""
        if comp is not None and comp.get("speaking"):
            fresh_quip = str(comp.get("line") or "")
        status_text = reaction or fresh_quip or scene_live_text(live)
        if not status_text and comp is not None:
            status_text = str(comp.get("line") or "")
        bubble_rect = None
        bubble_text = _plain_text(status_text, 48) if status_text else ""
        if bubble_text:
            max_bw = min(252, max(120, width - 12))
            fitted = self._fit_text(draw, bubble_text, small_font, max(40, max_bw - 12))
            if fitted:
                bubble_text = fitted
                tw = self._text_width(draw, fitted, small_font)
                bw = tw + 12
                bh = 15
                bx1 = width - 4
                bx0 = bx1 - bw
                by1 = (plate_y0 if plate_rect else row_bottom) - 4
                by0 = by1 - bh
                if by0 >= 2:
                    placed = _avoid_rects((bx0, by0, bx1, by1), (dragon_rect, dock_rect))
                    if placed is not None:
                        bubble_rect = placed
                        bx0, by0, bx1, by1 = placed
                        edge = COMPANION_PANEL_EDGE if reaction else accent
                        _pill(bubble_rect, COMPANION_BUBBLE_FILL, edge, radius=6)
                        try:
                            tx = min(bx1 - 10, max(bx0 + 8, bx1 - 16))
                            draw.polygon([(tx, by1), (tx + 6, by1), (tx + 3, by1 + 3)],
                                         fill=COMPANION_BUBBLE_FILL)
                        except Exception:
                            pass
                        self._draw_text(draw, bx0 + 6, by0 + 3, fitted, small_font, COMPANION_TEXT)

        # ---- actor-bot dots (up to 4; the top-weight bot is bigger + haloed)
        dots_state: list[dict] = []
        actors = comp.get("actors") if isinstance(comp, dict) else []
        if actors:
            count = len(actors)
            spacing = 9
            right = (plate_rect[2] if plate_rect else width - 4) - 5
            if bubble_rect:
                center_y = bubble_rect[1] - 6
            else:
                center_y = (plate_rect[1] if plate_rect else row_bottom) - 8
            center_y = max(6, center_y)
            if dragon_rect:
                dots_box = (right - (count - 1) * spacing - 4, center_y - 4, right + 4, center_y + 4)
                if _rects_overlap(dots_box, dragon_rect):
                    lifted_y = int(dragon_rect[1]) - 7
                    if lifted_y >= 4:
                        center_y = lifted_y
                    else:
                        shift = (right + 4) - (int(dragon_rect[0]) - 4)
                        if shift > 0:
                            right -= shift
            if dock_rect:
                dots_box = (right - (count - 1) * spacing - 4, center_y - 4, right + 4, center_y + 4)
                if _rects_overlap(dots_box, dock_rect):
                    shift = (right + 4) - (int(dock_rect[0]) - 4)
                    if shift > 0:
                        right -= shift
            for index, actor in enumerate(actors):
                cx = right - (count - 1 - index) * spacing
                color = ACTOR_DOT_COLORS[index % len(ACTOR_DOT_COLORS)]
                top = bool(actor.get("top"))
                if top:
                    try:
                        draw.ellipse((cx - 4, center_y - 4, cx + 4, center_y + 4), fill=COMPANION_TEXT)
                    except Exception:
                        pass
                    r = 3
                else:
                    color = tuple(int(channel * 0.72) for channel in color)
                    r = 2
                try:
                    draw.ellipse((cx - 2, center_y - 2, cx + 2, center_y + 2), fill=color)
                except Exception:
                    pass
                dots_state.append({
                    "id": actor.get("id", ""),
                    "x": cx,
                    "y": center_y,
                    "r": r,
                    "top": top,
                })

        # ---- live control pills between FEED/PLAY and the nameplate
        control_buttons: dict[str, tuple[int, int, int, int]] = {}
        controls_state = [dict(item) for item in actions]
        if actions:
            pill_y1 = buttons["play"][3] if buttons.get("play") else row_bottom - 2
            pill_y0 = pill_y1 - CONTROL_PILL_H
            x = (buttons["play"][2] + 6) if buttons.get("play") else 6
            max_x = width - 6
            if plate_rect and _rects_overlap((x, pill_y0, max_x, pill_y1), plate_rect):
                max_x = min(max_x, plate_rect[0] - 6)
            if dock_rect and _rects_overlap((x, pill_y0, max_x, pill_y1), dock_rect):
                max_x = min(max_x, int(dock_rect[0]) - 6)
            if dragon_rect and max_x > x and _rects_overlap((x, pill_y0, max_x, pill_y1), dragon_rect):
                pill_y1 = min(pill_y1, int(dragon_rect[1]) - 3)
                pill_y0 = pill_y1 - CONTROL_PILL_H
                # A lifted pill row runs the full width left of the nameplate
                # (FEED/PLAY stay on the bottom row, so x restarts at the edge
                # instead of after PLAY) and must clear the plate, the chip
                # dock and the dragon box.
                x = 6
                max_x = width - 6
                if plate_rect and _rects_overlap((x, pill_y0, max_x, pill_y1), plate_rect):
                    max_x = min(max_x, plate_rect[0] - 6)
                if dock_rect and _rects_overlap((x, pill_y0, max_x, pill_y1), dock_rect):
                    max_x = min(max_x, int(dock_rect[0]) - 6)
                if _rects_overlap((x, pill_y0, max_x, pill_y1), dragon_rect):
                    max_x = x  # still on the dragon: skip the pills this frame
            if max_x > x and pill_y0 >= 2:
                for action in actions[:MAX_CONTROL_PILLS]:
                    short = action["short"] or action["label"] or action["id"].upper()
                    tw = self._text_width(draw, short, small_font)
                    pw = max(CONTROL_PILL_MIN_W, tw + 12)
                    if x + pw > max_x:
                        break
                    rect = (x, pill_y0, x + pw, pill_y1)
                    active = bool(action.get("active"))
                    enabled = bool(action.get("enabled", True))
                    if active:
                        fill, edge, text_color = (
                            CONTROL_PILL_ACTIVE_FILL,
                            CONTROL_PILL_ACTIVE_EDGE,
                            CONTROL_PILL_ACTIVE_TEXT,
                        )
                    elif not enabled:
                        fill, edge, text_color = (
                            CONTROL_PILL_FILL,
                            CONTROL_PILL_OFF_EDGE,
                            CONTROL_PILL_OFF_TEXT,
                        )
                    else:
                        fill, edge, text_color = (
                            CONTROL_PILL_FILL,
                            CONTROL_PILL_EDGE,
                            CONTROL_PILL_TEXT,
                        )
                    _pill(rect, fill, edge, radius=8)
                    tx = x + max(2, (pw - tw) // 2)
                    self._draw_text(draw, tx, pill_y0 + 4, short, small_font, text_color)
                    control_buttons[action["id"]] = rect
                    x += pw + 4
        drawn_ids = set(control_buttons)
        for item in controls_state:
            item["drawn"] = item["id"] in drawn_ids

        companion_state = None
        if comp is not None:
            companion_state = {
                "id": comp.get("id", ""),
                "name": comp.get("name", ""),
                "role": comp.get("role", ""),
                "tagline": comp.get("tagline", ""),
                "theme": comp.get("theme", ""),
                "color": list(comp["color"]) if isinstance(comp.get("color"), list) else None,
                "level": comp.get("level"),
                "mood": comp.get("mood", ""),
                "mood_score": comp.get("mood_score"),
                "xp": comp.get("xp"),
                "xp_next": comp.get("xp_next"),
                "useful": comp.get("useful", 0),
                "acts": comp.get("acts", 0),
                "line": comp.get("line", ""),
                "voice": comp.get("voice", ""),
                "speaking": bool(comp.get("speaking")),
                "doing": comp.get("doing", ""),
                "brain": dict(comp["brain"]) if isinstance(comp.get("brain"), dict) else None,
                "actors": [dict(actor) for actor in comp.get("actors", [])],
                "actor_count": comp.get("actor_count", 0),
                "status": bubble_text if bubble_rect else "",
                "reaction": reaction if (reaction and bubble_rect) else "",
                "nameplate": list(plate_rect) if plate_rect else None,
                "bubble": list(bubble_rect) if bubble_rect else None,
                "dots": dots_state,
                "dragon_bbox": list(dragon_rect) if dragon_rect else None,
                "dragon_anim": dragon_anim,
            }
        with self._lock:
            self._control_buttons = control_buttons
            self._controls_state = controls_state
            self._companion_state = companion_state

    # Status bar, chip dock, page indicator

    @staticmethod
    def _text_width(draw: Any, text: str, font: Any) -> int:
        try:
            return int(draw.textlength(text, font=font))
        except Exception:
            try:
                box = fonts.Small.getbbox(text)
                return int(box[2] - box[0])
            except Exception:
                return 6 * len(text)

    def _fit_text(self, draw: Any, text: str, font: Any, max_px: int) -> str:
        if self._text_width(draw, text, font) <= max_px:
            return text
        cut = text
        while cut and self._text_width(draw, cut + "…", font) > max_px:
            cut = cut[:-1]
        return (cut + "…") if cut else "…"

    def _draw_chips(self, draw: Any, chips: list) -> None:
        """Right-aligned column of plugin badges in the top-right corner.

        Starts past the horizontal midpoint so the dragon HUD (top-left) stays
        untouched, and stops above the bottom caption/status bar.
        """
        if not chips or self.width < 160 or self.height < 60:
            return
        font = getattr(fonts.Small, "_font", None)
        chip_h = 14
        gap = 2
        pad_x = 5
        margin = 4
        right = self.width - margin
        bottom = self.height - (18 if (self._show_status and self._status) else 4)
        max_w = max(48, self.width // 2 - margin)
        y = margin
        for _name, chip in chips:
            if y + chip_h > bottom:
                break
            text = str(chip.get("text", ""))
            if not text:
                continue
            text = self._fit_text(draw, text, font, max_w - 2 * pad_x)
            tw = self._text_width(draw, text, font)
            left = right - tw - 2 * pad_x
            color = chip.get("color") or (210, 230, 250)
            box = (left, y, right, y + chip_h)
            try:
                draw.rounded_rectangle(box, radius=3, fill=(10, 16, 28))
            except Exception:
                draw.rectangle(box, fill=(10, 16, 28))
            try:
                draw.text((left + pad_x, y + 1), text, font=font, fill=color)
            except Exception:
                draw.text(
                    (left + pad_x, y + 1),
                    text.encode("ascii", "replace").decode("ascii"),
                    font=font,
                    fill=color,
                )
            y += chip_h + gap

    def _draw_status_bar(self, draw: Any, text: str) -> None:
        bar_height = 16
        top = max(0, self.height - bar_height)
        try:
            draw.rectangle((0, top, self.width, self.height), fill=(20, 26, 40))
            font = getattr(fonts.Small, "_font", None)
            try:
                draw.text((4, top + 2), text, font=font, fill=(180, 230, 200))
            except Exception:
                draw.text(
                    (4, top + 2),
                    text.encode("ascii", "replace").decode("ascii"),
                    font=font,
                    fill=(180, 230, 200),
                )
        except Exception:
            logger.debug("Status bar draw failed", exc_info=True)

    def _draw_page_indicator(self, draw: Any, page: str) -> None:
        """Bottom page strip: left arrow, "n/N page", right arrow."""
        if len(self.pages) <= 1 or self.width < 120 or self.height < 60:
            self._page_arrows = {}
            return
        font = self._page_font(9)
        bottom = self.height - (18 if (self._show_status and self._status) else 4)
        y = max(0, bottom - 12)
        mid = y + 5
        color = PAGE_STRIP_COLOR
        left = [(4, mid), (12, mid - 5), (12, mid + 5)]
        right = [(self.width - 5, mid), (self.width - 13, mid - 5), (self.width - 13, mid + 5)]
        try:
            draw.polygon(left, fill=color)
            draw.polygon(right, fill=color)
        except Exception:
            logger.debug("Page arrow draw failed", exc_info=True)
        self._page_arrows = {"left": left, "right": right}
        text = f"{self._page_index + 1}/{len(self.pages)} {page}"
        text_px = self._text_width(draw, text, font)
        x = max(16, (self.width - text_px) // 2)
        self._draw_text(draw, x, y, text, font, color)

    @property
    def start_page_name(self) -> str:
        return self.pages[self.start_page] if self.pages else "scene"

    @property
    def state(self) -> dict:
        with self._lock:
            display = self.display
            available = bool(
                getattr(display, "available", False)
                or getattr(display, "fb", None) is not None
            )
            shared = self._shared_state
            counts = capture_counts(shared)
            raw_chips = sorted(self._chips.items(), key=lambda item: item[1]["seq"])
            chips_map = {}
            for name, chip in raw_chips:
                text = self._chip_display_text(name, chip["text"], counts)
                if text:
                    chips_map[name] = text
            page = self.pages[self._page_index] if self.pages else "scene"
            return {
                "width": self.width,
                "height": self.height,
                "fps": self.fps,
                "rendered": self.render_count,
                "renderers": sorted(self._renderers),
                "background": self._background is not None,
                "elements": sorted(self._elements),
                "values": {k: v for k, v in self._values.items()},
                "chips": chips_map,
                "rotate_seconds": self.rotate_seconds,
                "active_renderer": self.active_renderer,
                "scene": self.scene,
                "active_scene": self._active_scene,
                "page": page,
                "pages": list(self.pages),
                "page_arrows": {k: list(tri) for k, tri in self._page_arrows.items()},
                "buttons": {name: list(rect) for name, rect in self._buttons.items()},
                "control_buttons": {name: list(rect) for name, rect in self._control_buttons.items()},
                "controls": [dict(item) for item in self._controls_state],
                "companion": _copy_companion_state(self._companion_state),
                "control_action": dict(self.last_control_action) if isinstance(self.last_control_action, dict) else None,
                "tiles": [dict(tile) for tile in self._tiles],
                "badusb": self._badusb_overlay_state(shared, time.monotonic()),
                "flipper": self._flipper_overlay_state(shared, time.monotonic()),
                "last_flipper_action": dict(self.last_flipper_action)
                if isinstance(self.last_flipper_action, dict)
                else None,
                "pet_action": dict(self.last_pet_action) if isinstance(self.last_pet_action, dict) else None,
                "start_page": self.start_page_name,
                "touch_swipe": self.touch_swipe,
                "dock": self._show_dock,
                "status": self._status_display_text(self._status, counts),
                "last_error": self.last_error,
                "display_available": available,
            }

    def close(self) -> None:
        reader, self._touch_reader = self._touch_reader, None
        if reader is not None:
            try:
                reader.stop()
            except Exception:
                logger.debug("Touch page reader stop failed", exc_info=True)
        with self._lock:
            display = self.display
        close = getattr(display, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                logger.debug("UI display close failed", exc_info=True)


__all__ = [
    "BLACK",
    "DEFAULT_PAGES",
    "FLIPPER_ACTIONS",
    "FLIPPER_LABELS",
    "PAGE_NAMES",
    "SCENE_BUTTONS",
    "LokiUI",
    "Text",
    "TouchGesture",
    "TouchPageReader",
    "Widget",
    "capture_counts",
    "classify_engine",
    "count_text",
    "flipper_snapshot",
    "fonts",
    "host_ip_text",
    "local_ips",
    "sanitize_terms",
]
