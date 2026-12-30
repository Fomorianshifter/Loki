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

Frames are pushed into the shared `LokiDisplay` (framebuffer or Tk preview
window).  Everything degrades to a no-op when Pillow or the display is absent.
"""

from __future__ import annotations

import logging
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

    def set_background(self, fn: Callable[[int, int], Any] | None) -> None:
        """Set (or clear) the backdrop drawn under the winning renderer.

        The callable takes `(width, height)` and returns a Pillow image (an
        RGBA renderer is pasted on top of this backdrop instead of replacing
        it). Used by themes so the transparent dragon frame lands on a scene.
        """
        with self._lock:
            self._background = fn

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
                frame = self._compose()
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

    def _compose(self) -> Any:
        if Image is None:
            return None

        with self._lock:
            renderers = sorted(
                self._renderers.values(),
                key=lambda item: (-item["priority"], item["seq"]),
            )
            elements = list(self._elements.items())
            status = self._status
            show_status = self._show_status
            background = self._background

        frame = None
        if background is not None:
            try:
                backdrop = background(self.width, self.height)
                if backdrop is not None and hasattr(backdrop, "convert"):
                    if backdrop.size != (self.width, self.height):
                        backdrop = backdrop.resize((self.width, self.height))
                    frame = backdrop.convert("RGB")
            except Exception:
                logger.exception("UI background failed")
        if frame is None:
            frame = Image.new("RGB", (self.width, self.height), (0, 0, 0))

        for renderer in renderers:
            try:
                image = renderer["fn"](self.width, self.height)
            except Exception:
                logger.exception("UI renderer failed")
                continue
            if image is None:
                continue
            if not hasattr(image, "convert"):
                continue
            if image.size != (self.width, self.height):
                image = image.resize((self.width, self.height))
            if image.mode == "RGBA":
                # Transparent renderer (e.g. the dragon frame): keep the
                # scene behind it and composite on top.
                frame.paste(image, (0, 0), image)
            else:
                frame = image.convert("RGB")
            break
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

        if show_status and status:
            self._draw_status_bar(draw, status)
        return frame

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

    @property
    def state(self) -> dict:
        with self._lock:
            display = self.display
            available = bool(
                getattr(display, "available", False)
                or getattr(display, "fb", None) is not None
            )
            return {
                "width": self.width,
                "height": self.height,
                "fps": self.fps,
                "rendered": self.render_count,
                "renderers": sorted(self._renderers),
                "background": self._background is not None,
                "elements": sorted(self._elements),
                "values": {k: v for k, v in self._values.items()},
                "status": self._status,
                "last_error": self.last_error,
                "display_available": available,
            }

    def close(self) -> None:
        with self._lock:
            display = self.display
        close = getattr(display, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                logger.debug("UI display close failed", exc_info=True)


__all__ = ["BLACK", "LokiUI", "Text", "Widget", "fonts"]
