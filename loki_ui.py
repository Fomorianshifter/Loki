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
* pages (`pages`, `start_page`, `touch_swipe`): "scene", "stats" (engines +
  AI + Krawl + chips summary) and "tools" (every engine/plugin with its
  RUN / FB / OPT / HW state, reason and one-step fix).  Touch swipe left/right
  and tap advance pages, and pages auto-rotate only when rotate_seconds > 0.
* the cracked-AP card and one-shot dragon alerts are temporary interrupts on
  top of the chosen page, and the top-right chip dock stays visible everywhere.

Frames are pushed into the shared `LokiDisplay` (framebuffer or Tk preview
window).  Everything degrades to a no-op when Pillow or the display is absent.
"""

from __future__ import annotations

import logging
import os
import re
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
PAGE_NAMES = ("scene", "stats", "tools")
DEFAULT_PAGES = ("scene", "stats", "tools")
PANEL_RENDERERS = ("capture_engines", "ai_brain")
HARDWARE_ONLY_ENGINES = ("marauder",)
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


def _normalize_pages(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [part.strip() for part in value.replace(",", " ").split()]
    pages: list[str] = []
    if isinstance(value, (list, tuple)):
        for item in value:
            name = str(item).strip().lower()
            if name in PAGE_NAMES and name not in pages:
                pages.append(name)
    return pages or list(DEFAULT_PAGES)


def _parse_start_page(value: Any, pages: list[str]) -> int:
    if isinstance(value, bool) or not pages:
        return 0
    if isinstance(value, int):
        return value % len(pages)
    if isinstance(value, str):
        name = value.strip().lower()
        if name in pages:
            return pages.index(name)
        if name.isdigit():
            return int(name) % len(pages)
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
    known = ("ai_brain", "capture_engines", "display-password", "krawl_honeypot", "loki_animation", "themes")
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
    if name == "ai_brain":
        if not isinstance(state, dict):
            return "OPT", "brain not reporting", "set [plugins.ai_brain] enabled = true"
        if state.get("enabled") is False:
            return "OPT", "disabled in config", "set [plugins.ai_brain] enabled = true"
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
    return "RUN", "loaded", ""


def _has_page_data(shared: Any) -> bool:
    if not isinstance(shared, dict):
        return False
    for key in ("capture_engines", "ai_brain", "krawl_honeypot", "krawl", "themes", "loki_animation", "plugins", "tools"):
        value = shared.get(key)
        if isinstance(value, dict) and value:
            return True
        if isinstance(value, list) and value:
            return True
    return False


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
                        gesture = ("tap",)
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
            name = page.strip().lower()
            if name in self.pages:
                return self.pages.index(name)
            if name.isdigit():
                return int(name) % len(self.pages)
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
            return self.pages[index]

    def next_page(self) -> str | None:
        with self._lock:
            if not self.pages:
                return None
            self._page_index = (self._page_index + 1) % len(self.pages)
            self._page_anchor = None
            self._active_page = self.pages[self._page_index]
            return self.pages[self._page_index]

    def prev_page(self) -> str | None:
        with self._lock:
            if not self.pages:
                return None
            self._page_index = (self._page_index - 1) % len(self.pages)
            self._page_anchor = None
            self._active_page = self.pages[self._page_index]
            return self.pages[self._page_index]

    def tap(self) -> str | None:
        """Touchscreen tap: advance to the next page when touch_swipe is on."""
        if not self.touch_swipe:
            return None
        return self.next_page()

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
            return list(self._page_lines.get(str(page), []))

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
        if page in ("stats", "tools") and _has_page_data(shared):
            if page == "stats":
                frame = self._render_stats_page(shared, shown_chips)
            else:
                frame = self._render_tools_page(shared, shown_chips)
            active_name = page
        elif page in ("stats", "tools") and panels:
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

        # Cracked-AP card interrupts sit on top of any page.
        for renderer in interrupts:
            image = self._call_renderer(renderer)
            if image is None:
                continue
            frame = self._layer_image(frame, image)
            active_name = str(renderer.get("name", ""))
            break
        # A one-shot dragon alert still shows when the scene hides the dragon.
        if page != "scene" and alert_active and dragon is not None:
            image = self._call_renderer(dragon)
            if image is not None:
                frame = self._layer_image(frame, image)
                if active_name in (None, "stats", "tools"):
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

        if shown_chips:
            self._draw_chips(draw, shown_chips)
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

    def _render_stats_page(self, shared: dict, chips: list) -> Any:
        counts = capture_counts(shared)
        header = "STATS  CAP " + count_text(counts)
        if counts.get("total"):
            header += f" / {counts['total']}"
        rows: list[tuple[str, tuple[int, int, int]]] = []
        engines = _engine_items(shared)
        for name, record in engines[:13]:
            tag, reason, _fix = classify_engine(name, record)
            rows.append((f"{tag} {name:<14} {reason}", TAG_COLORS[tag]))
        if len(engines) > 13:
            rows.append((f"+{len(engines) - 13} more engines — see tools", (170, 180, 200)))
        if not engines:
            rows.append(("ENGINES FB no data yet", TAG_COLORS["FB"]))
        capture = shared.get("capture_engines")
        if isinstance(capture, dict):
            cracks = capture.get("cracks")
            if isinstance(cracks, list) and cracks and isinstance(cracks[0], dict):
                crack = cracks[0]
                rows.append(
                    (f"CRACK {crack.get('ssid', '?')}: {crack.get('passwd', '?')}", (255, 210, 90))
                )
        if isinstance(shared.get("ai_brain"), dict):
            tag, reason, _fix = _plugin_row("ai_brain", shared)
            rows.append((f"AI {tag} {reason}", TAG_COLORS[tag]))
        else:
            rows.append(("AI OPT not reporting", TAG_COLORS["OPT"]))
        krawl = shared.get("krawl_honeypot")
        if not isinstance(krawl, dict):
            krawl = shared.get("krawl")
        if isinstance(krawl, dict):
            tag, reason, _fix = _plugin_row("krawl_honeypot", shared)
            rows.append((f"KRAWL {tag} {reason}", TAG_COLORS[tag]))
        else:
            rows.append(("KRAWL FB not reporting", TAG_COLORS["FB"]))
        chip_texts = [str(chip.get("text", "")) for _name, chip in chips if chip.get("text")]
        if not chip_texts:
            if counts.get("total"):
                chip_texts.append("CAP " + count_text(counts))
            themes = shared.get("themes")
            if isinstance(themes, dict) and themes.get("active"):
                chip_texts.append("THEME " + str(themes["active"]))
            ai_state = shared.get("ai_brain")
            if isinstance(ai_state, dict):
                chip_texts.append("AI " + str(ai_state.get("current_action", "idle")))
            if isinstance(krawl, dict):
                chip_texts.append("KRAWL " + ("online" if krawl.get("online") else "offline"))
        rows.append(("CHIPS " + (" | ".join(chip_texts) if chip_texts else "none registered"), (200, 215, 240)))
        return self._render_list_page("stats", header, rows, top_offset=self._dock_offset(chips))

    def _tool_rows(self, shared: dict) -> list[tuple[str, str, str, str]]:
        rows: list[tuple[str, str, str, str]] = []
        seen: set[str] = set()
        for name, record in _engine_items(shared):
            tag, reason, fix = classify_engine(name, record)
            rows.append((name, tag, reason, fix))
            seen.add(name.strip().lower())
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

    def _render_tools_page(self, shared: dict, chips: list) -> Any:
        counts = capture_counts(shared)
        header = "TOOLS  " + count_text(counts)
        rows: list[tuple[str, tuple[int, int, int]]] = []
        tool_rows = self._tool_rows(shared)
        if not tool_rows:
            tool_rows = [("none", "FB", "no tools reporting yet", "wait for first tick")]
        for name, tag, reason, fix in tool_rows:
            reason = sanitize_terms(reason) or "standby"
            fix = sanitize_terms(fix)
            text = f"{tag} {name:<14} {reason}"
            if fix and tag != "RUN":
                text += f"  > {fix}"
            rows.append((text, TAG_COLORS.get(tag, (220, 230, 240))))
        return self._render_list_page("tools", header, rows, top_offset=self._dock_offset(chips))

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
        if len(self.pages) <= 1 or self.width < 120 or self.height < 60:
            return
        font = self._page_font(9)
        text = f"{self._page_index + 1}/{len(self.pages)} {page}"
        bottom = self.height - (18 if (self._show_status and self._status) else 4)
        y = max(0, bottom - 12)
        self._draw_text(draw, 4, y, text, font, (150, 180, 220))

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
    "LokiUI",
    "Text",
    "TouchGesture",
    "TouchPageReader",
    "Widget",
    "capture_counts",
    "classify_engine",
    "count_text",
    "fonts",
    "sanitize_terms",
]
