"""Dragon growth and animation plugin for Loki.

Conforms to the repository plugin pattern (``Plugin``, ``on_start``,
``on_tick``, ``on_stop``).

Configuration is read from the ``[dragon]`` section of ``config.toml``.
The plugin renders dragon animation frames in a background thread and sends
them to ``LokiDisplay.draw_frame()`` when a framebuffer display is available.
If no framebuffer is present the plugin runs silently without crashing.

External code can trigger interactions (award XP) by calling::

    plugin.interact("talk")   # or care / play / feed / rest

This is safe to call from any thread.
"""

from __future__ import annotations

import logging
import threading
import time

logger = logging.getLogger("loki.dragon")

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


# Internal helpers


def _dragon_art_module():
    """Return the v2 sprite-art module, or None when it cannot be loaded."""
    try:
        from dragon.animation import dragon_art

        return dragon_art
    except Exception:
        try:
            from plugins import dragon_art

            return dragon_art
        except Exception:
            return None


def _normalize_anim(value):
    """Normalise a reaction name/alias (eat, play, roar, ...) or None."""
    art = _dragon_art_module()
    if art is None:
        return None
    try:
        return art.normalize_reaction(value)
    except Exception:
        return None


def _resolve_dragon_config(config) -> dict:
    """Resolve dragon config from the already parsed plugin config payload."""
    if not isinstance(config, dict):
        return {}

    dragon_cfg = dict(config.get("dragon", {}) or {})
    plugin_cfg = config.get("plugin")
    if not isinstance(plugin_cfg, dict):
        plugin_cfg = config

    if "enabled" in plugin_cfg:
        dragon_cfg["enabled"] = bool(plugin_cfg["enabled"])

    animation_cfg = dict(dragon_cfg.get("animation", {}) or {})
    if "style" in plugin_cfg:
        animation_cfg["style"] = plugin_cfg["style"]
    if "transparent" in plugin_cfg:
        animation_cfg["transparent"] = bool(plugin_cfg["transparent"])
    if "plugin_overlay" in plugin_cfg:
        animation_cfg["plugin_overlay"] = bool(plugin_cfg["plugin_overlay"])
    if "speed" in plugin_cfg:
        try:
            speed = float(plugin_cfg["speed"])
            if speed > 0 and animation_cfg.get("fps"):
                animation_cfg["fps"] = max(1, int(float(animation_cfg["fps"]) * speed))
        except (TypeError, ValueError):
            pass
    if animation_cfg:
        dragon_cfg["animation"] = animation_cfg

    return dragon_cfg


def _resolve_display_config(config) -> dict:
    """Resolve display settings from the parsed runtime config payload."""
    if not isinstance(config, dict):
        return {}

    display_cfg: dict = {}
    plugins_cfg = config.get("plugins")
    if isinstance(plugins_cfg, dict):
        plugin_display_cfg = plugins_cfg.get("display")
        if isinstance(plugin_display_cfg, dict):
            display_cfg.update(plugin_display_cfg)

    ui_cfg = config.get("ui")
    if isinstance(ui_cfg, dict):
        ui_display_cfg = ui_cfg.get("display")
        if isinstance(ui_display_cfg, dict):
            display_cfg.update(ui_display_cfg)

    if isinstance(config.get("display"), dict):
        display_cfg.update(config["display"])

    return display_cfg


def _get_display(dragon_anim_cfg: dict, display_cfg: dict | None = None):
    """Return a LokiDisplay instance, or ``None`` if unavailable."""
    try:
        from display import init_display

        class _MinimalConfig:
            """Thin wrapper so init_display can call config.display()."""
            def __init__(self, d):
                self._d = d

            def display(self):
                return self._d

        # Map [dragon.animation] width/height into the display config dict so the
        # display opens with matching dimensions when first initialised.
        disp_cfg: dict = dict(display_cfg or {})
        if dragon_anim_cfg.get("width"):
            disp_cfg["width"] = dragon_anim_cfg["width"]
        if dragon_anim_cfg.get("height"):
            disp_cfg["height"] = dragon_anim_cfg["height"]

        return init_display(_MinimalConfig(disp_cfg))
    except Exception as exc:
        logger.debug("Display not available: %s", exc)
        return None


# Plugin

class LokiAnimationPlugin(Plugin):
    """Dragon growth and animation plugin.

    Lifecycle:
      - ``on_start`` — load/create dragon state, start background render loop
      - ``on_tick``  — expose state snapshot for other plugins
      - ``on_stop``  — stop render loop and persist state
    """

    def __init__(self, config=None):
        super().__init__(config)
        self._dragon_cfg = None
        self._state = None
        self._store = None
        self._animator = None
        self._display = None
        self._ui = None  # shared LokiUI when started by main.py
        self._latest_frame = None
        self._frame_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop_flag = False
        self._lock = threading.Lock()
        self._frame_index = 0
        self._alert_message = ""
        self._alert_until = 0.0
        self._touch = None
        self._touch_cfg = {}
        self._tap_times: list[float] = []
        self._last_tickle_xp = float("-inf")
        self._tantrum_until = 0.0
        self._last_touch_result = ""
        self._map_source = None
        # Reaction cues read from the shared state (pet anim, cracks, stage-up).
        self._shared_state = None
        self._last_stage = None
        self._last_crack_count = None
        self._last_pet_cue = None
        self._last_dragon_cue = None

    # Plugin lifecycle

    def on_start(self, loki) -> None:
        try:
            dragon_raw = _resolve_dragon_config(self.config)

            if not dragon_raw.get("enabled", True):
                logger.info("[LokiAnimation] disabled in config; skipping start")
                return

            from dragon.state import DragonConfig, DragonStateStore
            from dragon.animation import DragonAnimator

            self._dragon_cfg = DragonConfig(dragon_raw)
            self._store = DragonStateStore(
                self._dragon_cfg.state_path,
                persist=self._dragon_cfg.persist,
            )
            self._state = self._store.load(self._dragon_cfg)
            self._shared_state = getattr(loki, "shared_state", None) if loki is not None else None
            self._last_stage = self._state.stage
            self._last_crack_count = None
            self._last_pet_cue = None
            self._last_dragon_cue = None

            anim_cfg = dict(dragon_raw.get("animation", {}) or {})
            plugin_section = self.config.get("plugin") if isinstance(self.config, dict) else None
            display_section = self.config.get("display") if isinstance(self.config, dict) else None
            # Did the config pin the dragon's own top-right plugin box?
            overlay_pinned = (
                "plugin_overlay" in anim_cfg
                or (isinstance(plugin_section, dict) and "plugin_overlay" in plugin_section)
                or (isinstance(display_section, dict) and "plugin_overlay" in display_section)
            )
            if isinstance(display_section, dict) and "background" in display_section:
                anim_cfg["background"] = display_section.get("background")
            if isinstance(display_section, dict) and "time_based_background" in display_section:
                anim_cfg["time_based_background"] = display_section.get("time_based_background")
            if isinstance(display_section, dict) and "blink_enabled" in display_section:
                anim_cfg["blink_enabled"] = display_section.get("blink_enabled")
            if isinstance(display_section, dict):
                for key in ("walk_enabled", "plugin_overlay"):
                    if key in display_section:
                        anim_cfg[key] = display_section.get(key)
            self._animator = DragonAnimator(anim_cfg)
            if self._map_source is not None:
                self.set_attacker_map(self._map_source)
            self._touch_cfg = dict(display_section) if isinstance(display_section, dict) else {}

            display_cfg = _resolve_display_config(self.config)
            ui = getattr(loki, "ui", None) if loki is not None else None
            if ui is not None and callable(getattr(ui, "register_renderer", None)):
                # main.py owns one shared screen: publish frames to the UI
                # compositor instead of opening a second display window.
                self._ui = ui
                self._display = getattr(loki, "display", None) or getattr(ui, "display", None)
                if not overlay_pinned and callable(getattr(ui, "set_chip", None)):
                    # The shared info dock already lists every plugin, so skip
                    # the dragon's own top-right box instead of overlapping it.
                    self._animator.plugin_overlay = False
                ui.register_renderer("loki_animation", self._ui_frame, priority=10)
            else:
                self._display = _get_display(anim_cfg, display_cfg)

            fps = self._animator.fps
            interval = 1.0 / fps

            self._stop_flag = False
            self._thread = threading.Thread(
                target=self._render_loop,
                args=(interval,),
                daemon=True,
                name="dragon-render",
            )
            self._thread.start()
            self._start_touch()

            logger.info(
                "[LokiAnimation] started — stage=%s level=%d XP=%d",
                self._state.stage,
                self._state.level,
                self._state.xp,
            )
        except Exception:
            logger.exception("[LokiAnimation] on_start failed")

    def on_tick(self, shared_state) -> None:
        """Watch the shared state for dragon cues (pet actions, cracks, stage-ups).

        Every cue source is optional and tolerant of junk:
          * ``pet["anim"]`` (eat/play) and ``pet["anim_until"]`` (epoch
            seconds) set by pet_actions when FEED / PLAY is applied;
          * a new crack in ``capture_engines`` (summary.crack_count,
            summary.cracks or cracks) -> roar;
          * a life-stage change (egg -> hatchling -> juvenile -> adult) ->
            play for the hatch, roar for later stages;
          * an explicit ``shared_state["dragon_reaction"]`` cue: a reaction
            name string or {"kind"|"action"|"name": ..., "seconds": ...}.
        """
        try:
            self._consume_cues(shared_state)
        except Exception:
            logger.debug("[LokiAnimation] cue handling failed", exc_info=True)

    # Reaction cues

    def start_reaction(self, kind: str, seconds: float | None = None):
        """Trigger a reaction (eat, play, roar, tickle, tantrum, blink).

        Thread-safe.  Returns the normalised kind, or None when the animator
        is not running or *kind* is unknown.
        """
        animator = self._animator
        if animator is None:
            return None
        return animator.start_reaction(kind, seconds)

    react = start_reaction

    def _consume_cues(self, shared_state) -> None:
        view = shared_state if isinstance(shared_state, dict) else {}
        root = self._shared_state if isinstance(self._shared_state, dict) else {}
        animator = self._animator
        if animator is None:
            return
        now = time.time()

        # 1) pet actions: pet["anim"] (+ anim_until) from pet_actions
        pet = view.get("pet") if isinstance(view.get("pet"), dict) else root.get("pet")
        if isinstance(pet, dict):
            anim_kind = _normalize_anim(pet.get("anim"))
            kind = anim_kind or _normalize_anim(pet.get("last_action"))
            until = pet.get("anim_until")
            try:
                until = float(until) if until is not None else None
            except (TypeError, ValueError):
                until = None
            if until is not None:
                remaining = until - now
                if kind is not None and remaining > -1.0:
                    cue = (kind, round(until, 3))
                    if cue != self._last_pet_cue:
                        self._last_pet_cue = cue
                        if remaining > 0.05:
                            animator.start_reaction(kind, max(0.3, min(6.0, remaining)))
                        else:
                            animator.start_reaction(kind)
            elif anim_kind is not None:
                cue = (anim_kind, pet.get("last_ts"), pet.get("actions"))
                if cue != self._last_pet_cue:
                    self._last_pet_cue = cue
                    animator.start_reaction(anim_kind)

        # 2) new crack -> roar
        capture = view.get("capture_engines")
        if not isinstance(capture, dict):
            capture = root.get("capture_engines")
        count = None
        if isinstance(capture, dict):
            summary = capture.get("summary")
            if isinstance(summary, dict):
                raw = summary.get("crack_count")
                if raw is None and isinstance(summary.get("cracks"), (list, tuple)):
                    raw = len(summary["cracks"])
                count = raw
            if count is None and isinstance(capture.get("cracks"), (list, tuple)):
                count = len(capture["cracks"])
        try:
            count = int(count) if count is not None else None
        except (TypeError, ValueError):
            count = None
        if count is not None:
            if self._last_crack_count is not None and count > self._last_crack_count:
                animator.start_reaction("roar")
            self._last_crack_count = count

        # 3) stage-up: the hatch is a happy hop, later stages a roar
        with self._lock:
            stage = self._state.stage if self._state is not None else None
        if stage is not None:
            if self._last_stage is not None and stage != self._last_stage:
                animator.start_reaction("play" if stage == "hatchling" else "roar")
            self._last_stage = stage

        # 4) explicit shared_state["dragon_reaction"] cue
        cue_value = view.get("dragon_reaction")
        if cue_value is None:
            cue_value = root.get("dragon_reaction")
        if cue_value is not None:
            kind = None
            seconds = None
            key = None
            if isinstance(cue_value, str):
                kind = _normalize_anim(cue_value)
                key = ("str", cue_value)
            elif isinstance(cue_value, dict):
                kind = _normalize_anim(
                    cue_value.get("kind") or cue_value.get("action") or cue_value.get("name")
                )
                seconds = cue_value.get("seconds")
                key = (kind, seconds, cue_value.get("ts"), cue_value.get("id"))
            if kind is not None and key != self._last_dragon_cue:
                self._last_dragon_cue = key
                animator.start_reaction(kind, seconds)

    def on_stop(self) -> None:
        self._stop_flag = True
        if self._touch is not None:
            try:
                self._touch.stop()
            except Exception:
                logger.debug("[LokiAnimation] touch reader stop failed", exc_info=True)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

        if self._ui is not None:
            unregister = getattr(self._ui, "unregister_renderer", None)
            if callable(unregister):
                unregister("loki_animation")
            # The shared display is owned by main.py; do not close it here.
            self._ui = None
        elif self._display is not None:
            try:
                self._display.close()
            except Exception:
                logger.debug("[LokiAnimation] display close failed", exc_info=True)

        with self._lock:
            if self._store and self._state:
                try:
                    self._store.save(self._state)
                except Exception:
                    logger.exception("[LokiAnimation] failed to save state on stop")

        logger.info("[LokiAnimation] stopped")

    def _start_touch(self) -> None:
        """Listen for touchscreen taps. Missing hardware is not an error."""
        enabled = self._touch_cfg.get("touch_enabled", True)
        if isinstance(enabled, str):
            enabled = enabled.strip().lower() in {"1", "true", "yes", "on"}
        if not enabled:
            logger.info("[LokiAnimation] touch tickle disabled in config")
            return
        try:
            from dragon.touch import TouchReader

            device = self._touch_cfg.get("touch_device", "auto")
            self._touch = TouchReader(self.on_tap, device=device)
            self._touch.start()
        except Exception:
            logger.exception("[LokiAnimation] touch reader could not start; continuing without touch")
            self._touch = None

    def _touch_number(self, key: str, default: float, minimum: float) -> float:
        try:
            value = float(self._touch_cfg.get(key, default))
        except (TypeError, ValueError):
            return default
        return value if value >= minimum else default

    def on_tap(self, now: float | None = None) -> str:
        """Handle one screen tap: tickle Loki, or throw a tantrum if over-touched.

        Returns "tickle", "cooldown", "tantrum", or "ignored".
        """
        now = time.monotonic() if now is None else float(now)
        cooldown = self._touch_number("tickle_cooldown_seconds", 3.0, 0.0)
        window = self._touch_number("tantrum_window_seconds", 6.0, 0.5)
        limit = int(self._touch_number("tantrum_taps", 6, 2))

        with self._lock:
            if self._state is None or self._animator is None:
                return "ignored"
            if now < self._tantrum_until:
                self._last_touch_result = "tantrum"
                return "tantrum"

            self._tap_times = [t for t in self._tap_times if now - t <= window]
            self._tap_times.append(now)
            if len(self._tap_times) >= limit:
                self._tap_times.clear()
                seconds = self._touch_number("tantrum_seconds", 4.0, 0.5)
                self._tantrum_until = now + seconds
                self._animator.start_reaction("tantrum", seconds)
                self._state.mood = max(0, self._state.mood - 8)
                self._last_touch_result = "tantrum"
                logger.info("[LokiAnimation] over-touched; Loki throws a tantrum")
                return "tantrum"

            self._animator.start_reaction("tickle", 1.6)
            if now - self._last_tickle_xp < cooldown:
                self._last_touch_result = "cooldown"
                return "cooldown"
            self._last_tickle_xp = now
            self._state.interact("play")
            if self._store:
                try:
                    self._store.save(self._state)
                except Exception:
                    logger.exception("[LokiAnimation] failed to save state after tickle")
            self._last_touch_result = "tickle"
            return "tickle"

    def set_attacker_map(self, source) -> None:
        '''Show the Krawl attacker map at the bottom of the main screen.'''
        self._map_source = source
        if self._animator is None:
            return
        try:
            self._animator.set_attacker_map(source)
        except Exception:
            logger.exception("[LokiAnimation] attacker map could not be shown")

    def set_plugin_summary(self, lines, screen_size=None) -> None:
        """Show running plugins and the screen size in the corner of the display."""
        if self._animator is None:
            return
        self._animator.set_plugin_lines(lines)
        if screen_size:
            self._animator.screen_size = tuple(int(v) for v in screen_size)

    # Public interaction API

    def interact(self, kind: str) -> dict | None:
        """Award XP and mood for *kind* interaction.  Thread-safe.

        Valid values: ``"care"``, ``"talk"``, ``"play"``, ``"feed"``, ``"rest"``.

        Returns the result dict from :meth:`DragonState.interact`, or
        ``None`` if the plugin has not started yet.
        """
        with self._lock:
            if self._state is None:
                logger.warning("[LokiAnimation] interact called before on_start")
                return None
            result = self._state.interact(kind)
            if self._store:
                try:
                    self._store.save(self._state)
                except Exception:
                    logger.exception("[LokiAnimation] failed to save state after interact")

        logger.debug("[LokiAnimation] interact=%s result=%s", kind, result)
        return result

    def show_scared_alert(self, message: str = "KRAWL ALERT", seconds: float = 12.0) -> None:
        """Show a scared dragon alert: big wide eyes and pacing. Thread-safe."""
        try:
            duration = float(seconds)
        except (TypeError, ValueError):
            duration = 12.0
        if duration <= 0:
            duration = 12.0
        text = str(message or "KRAWL ALERT").strip() or "KRAWL ALERT"
        with self._lock:
            self._alert_message = text[:48]
            self._alert_until = time.monotonic() + duration
        logger.info("[LokiAnimation] scared alert: %s", text)

    def scared_alert(self) -> str | None:
        """Return the active alert message, or None when the alert has ended."""
        with self._lock:
            if self._alert_message and time.monotonic() < self._alert_until:
                return self._alert_message
            return None

    # State snapshot (exposed to main loop via shared_state)

    @property
    def state(self) -> dict | None:
        """Return a JSON-serialisable snapshot of the dragon state."""
        with self._lock:
            if self._state is None:
                return None
            snapshot = {
                "stage": self._state.stage,
                "level": self._state.level,
                "xp": self._state.xp,
                "xp_next": self._xp_next(),
                "mood": self._state.mood_name,
                # Numeric 0-100 mood behind the mood name; pet_actions.py
                # mirrors it into shared_state["pet"]["mood_score"].
                "mood_score": self._state.mood,
                "title": self._state.title,
                "hunger": self._state.hunger,
                "water": getattr(self._state, "water", 0),
                "energy": self._state.energy,
                "interactions": self._state.interactions,
                "scared": bool(self._alert_message and time.monotonic() < self._alert_until),
                "alert": self._alert_message if (self._alert_message and time.monotonic() < self._alert_until) else "",
            }
        animator = self._animator
        anim_state = getattr(animator, "anim_state", None)
        if callable(anim_state):
            try:
                anim = anim_state()
            except Exception:
                anim = None
            if isinstance(anim, dict):
                snapshot["anim"] = anim
                snapshot["bbox"] = anim.get("bbox")
                snapshot["body_bbox"] = anim.get("body_bbox")
                snapshot["frame"] = anim.get("frame", 0)
                snapshot["facing"] = anim.get("facing", 1)
                snapshot["walking"] = bool(anim.get("walking"))
                snapshot["reactions"] = anim.get("reactions") or []
                snapshot["current_reaction"] = anim.get("reaction") or ""
        return snapshot

    def _xp_next(self) -> int:
        """XP total needed to reach the next life stage (current XP once adult)."""
        thresholds = self._state._thresholds
        stage = self._state.stage
        if stage == "egg":
            return int(thresholds["hatchling"])
        if stage == "hatchling":
            return int(thresholds["juvenile"])
        if stage == "juvenile":
            return int(thresholds["adult"])
        return max(int(self._state.xp), int(thresholds["adult"]))

    # Render loop (background thread)

    def _render_loop(self, interval: float) -> None:
        while not self._stop_flag:
            t0 = time.monotonic()
            try:
                with self._lock:
                    state = self._state
                    frame = self._frame_index
                    self._frame_index += 1

                if state is not None and self._animator is not None:
                    alert = None
                    if self._alert_message and time.monotonic() < self._alert_until:
                        alert = self._alert_message
                    img = self._animator.render(state, frame, alert)
                    if self._ui is not None:
                        with self._frame_lock:
                            self._latest_frame = img
                    else:
                        # LokiDisplay.fb is None when the framebuffer could not be
                        # opened (headless mode).  We use getattr() with a default
                        # here because DisplayFallback (main.py) does not expose fb,
                        # so the check is intentionally safe for both display types.
                        drawable = self._display is not None and (
                            getattr(self._display, "fb", None) is not None
                            or getattr(self._display, "available", False)
                        )
                        if drawable:
                            self._display.draw_frame(img)
            except Exception:
                logger.exception("[LokiAnimation] render loop error")

            elapsed = time.monotonic() - t0
            sleep_time = interval - elapsed
            if sleep_time > 0:
                time.sleep(sleep_time)


    def _ui_frame(self, width: int, height: int):
        """Renderer callback for the shared LokiUI compositor."""
        with self._frame_lock:
            return self._latest_frame


# The main plugin loader expects the name ``Plugin``
Plugin = LokiAnimationPlugin  # type: ignore[misc]
