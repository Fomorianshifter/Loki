"""Screen theme plugin for Loki.

Paints a cartoon backdrop (lair, rick_and_morty, adventure_land, cyber, space,
forest - see themes.THEMES) as the shared screen background, under whatever
renderer composites on top. Switch live from the dashboard selector, from the
config editor (`[plugins.themes] active`), or from the CLI:

    python3 -m themes --list
    python3 -m themes --set rick_and_morty

Config (`[plugins.themes]`):
    enabled      true
    active       "rick_and_morty"   # any name in themes.THEMES (or an alias)
    rotate       0                  # optional: seconds between themes; 0 = stay put
    seed         0                  # optional: shifts star/particle scatter
    state_path   "~/.local/share/loki/theme.txt"
"""

from __future__ import annotations

import logging
import time

from themes import (
    DEFAULT_STATE_PATH,
    DEFAULT_THEME,
    THEMES,
    next_theme,
    normalize_theme,
    read_selected,
    render_theme,
    resolve_theme,
    save_selected,
    theme_label,
    unknown_theme_message,
)

logger = logging.getLogger("loki.themes")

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


class ThemesPlugin(Plugin):
    """Owns the backdrop image and the active theme choice."""

    def __init__(self, config=None):
        super().__init__(config)
        cfg = config if isinstance(config, dict) else {}
        requested = cfg.get("active", DEFAULT_THEME)
        active = normalize_theme(requested)
        if active is None:
            if requested not in (None, ""):
                logger.warning("[Themes] config: %s", unknown_theme_message(requested))
            active = DEFAULT_THEME
        self.active = active
        try:
            self.rotate = max(0.0, float(cfg.get("rotate", 0)))
        except (TypeError, ValueError):
            self.rotate = 0.0
        try:
            self.seed = int(cfg.get("seed", 0))
        except (TypeError, ValueError):
            self.seed = 0
        self.state_path = str(cfg.get("state_path", DEFAULT_STATE_PATH))
        self.last_error: str | None = None
        self._ui = None
        self._frame = 0
        self._last_rotate = None
        self._last_chip = None
        self._chip_color = (170, 220, 255)

    # lifecycle

    def on_start(self, loki) -> None:
        selected = read_selected(self.state_path)
        if selected:
            self.active = selected
        ui = getattr(loki, "ui", None) if loki is not None else None
        if ui is not None:
            self._ui = ui
            if callable(getattr(ui, "set_background", None)):
                ui.set_background(self.backdrop)
            self._update_chip()
        self._last_rotate = time.monotonic()
        logger.info("[Themes] active=%s available=%s", self.active, list(THEMES))

    def on_tick(self, shared_state) -> None:
        self._frame = (self._frame + 1) % 1_000_000
        if self.rotate > 0:
            now = time.monotonic()
            if self._last_rotate is None:
                self._last_rotate = now
            elif now - self._last_rotate >= self.rotate:
                self._last_rotate = now
                self.active = next_theme(self.active)
                self._update_chip()

    def on_stop(self) -> None:
        if self._ui is not None:
            ui, self._ui = self._ui, None
            setter = getattr(ui, "set_background", None)
            if callable(setter):
                try:
                    setter(None)
                except Exception:
                    logger.debug("[Themes] clearing background failed", exc_info=True)
            remove_chip = getattr(ui, "remove_chip", None)
            if callable(remove_chip):
                remove_chip("themes")
        self._last_chip = None

    def _update_chip(self) -> None:
        """Show the active theme name in the top-right plugin dock."""
        ui = self._ui
        set_chip = getattr(ui, "set_chip", None) if ui is not None else None
        if not callable(set_chip):
            return
        text = f"THEME {self.active}"
        if text == self._last_chip:
            return
        self._last_chip = text
        try:
            set_chip("themes", text, color=self._chip_color)
        except Exception:
            logger.debug("[Themes] chip update failed", exc_info=True)

    # rendering

    def backdrop(self, width: int, height: int):
        """Renderer callback handed to LokiUI.set_background()."""
        return render_theme(self.active, width, height, frame=self._frame, seed=self.seed)

    # switching

    def switch(self, name: str, persist: bool = True) -> str | None:
        """Switch theme live. Returns the canonical name, or None if unknown."""
        canonical = normalize_theme(name)
        if canonical is None:
            self.last_error = unknown_theme_message(name)
            logger.warning("[Themes] %s", self.last_error)
            return None
        self.last_error = None
        self.active = canonical
        self._last_rotate = time.monotonic()
        self._update_chip()
        if persist:
            try:
                save_selected(canonical, self.state_path)
            except OSError:
                logger.warning("[Themes] could not save selection to %s", self.state_path, exc_info=True)
        return canonical

    @property
    def available(self) -> tuple[str, ...]:
        return THEMES

    @property
    def state(self) -> dict:
        return {
            "active": self.active,
            "label": theme_label(self.active),
            "available": list(THEMES),
            "default": DEFAULT_THEME,
            "rotate": self.rotate,
        }


Plugin = ThemesPlugin  # type: ignore[misc]
