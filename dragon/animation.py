"""Asset-free Pillow animation for Loki's egg-to-adult life cycle.

Renders geometric pixel art with a fixed palette (see dragon.palette):
one ink outline, four body tones per mood, plus shared cream, bone, wing and
eye colours.  Shapes use integer pillow primitives only, so the look stays
crisp and anti-alias free at 480x320.

The animator is isolated from display hardware so frames can be generated
headlessly for PNG/GIF previews and unit-tested without a Pi.  Motion is a
pure function of the frame counter (deterministic for a given walk_seed and
rng), and static background layers are cached so a 480x320 frame draws in a
few milliseconds on a stdlib Pillow path.

Layout: the dragon lives between the top HUD ('LOKI - ...' and the mood
bar) and the bottom status bar reserved by LokiUI (the last 16 px).  In
transparent mode the sprite is an RGBA frame with the status HUD and a
transparent backing, so a theme backdrop shows behind the dragon.

Pixel format note
render() returns a Pillow Image in "RGB" mode (3 bytes/pixel), or "RGBA"
when transparent is enabled.  Most Raspberry Pi framebuffers (e.g. /dev/fb1
for SPI TFT screens) expect RGB565 (2 bytes/pixel, 16-bit).  display.py
handles the conversion via the pixel_format config key in [plugins.display];
set it to "RGB565" for Pi TFT hardware.  PNG/GIF export always uses "RGB".
"""

from __future__ import annotations

import math
import random
import threading
import time
from datetime import datetime

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "Pillow is required for dragon animation.  "
        "Install it with: sudo apt install -y python3-pil"
    ) from exc

from dragon.palette import SHARED, palette_for
from dragon.state import DragonState


def _load_dragon_art():
    """Import the v2 sprite-art module (plugins/dragon_art.py).

    It normally imports as ``plugins.dragon_art`` (namespace package); when
    the repo root is not on sys.path the module file is loaded by path.
    """
    try:
        from plugins import dragon_art

        return dragon_art
    except Exception:
        import importlib.util
        from pathlib import Path

        path = Path(__file__).resolve().parent.parent / "plugins" / "dragon_art.py"
        spec = importlib.util.spec_from_file_location("loki_dragon_art", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


dragon_art = _load_dragon_art()

TAU = 2.0 * math.pi

BACKGROUND_NAMES = (
    "digital_rain",
    "circuit_board",
    "starfield",
    "morning",
    "noon",
    "night",
)
_BACKGROUND_BASE = {
    "digital_rain": (4, 10, 28),
    "circuit_board": (6, 16, 18),
    "starfield": (3, 5, 16),
    "morning": (46, 32, 84),
    "noon": (64, 156, 226),
    "night": (4, 8, 28),
}

# Stage scale factors and the nominal sprite height used to fit the stage
# between the HUD and the status bar / attacker map.
_STAGE_SCALE = {"hatchling": 0.65, "juvenile": 0.90, "adult": 1.20}
_NOMINAL_STAGE_H = 200.0
_NOMINAL_HALF_W = 112.0

_MORNING_STOPS = (
    (0.0, (36, 24, 78)),
    (0.45, (112, 62, 120)),
    (0.72, (232, 122, 96)),
    (1.0, (246, 186, 92)),
)
_NOON_STOPS = (
    (0.0, (48, 132, 214)),
    (0.55, (92, 176, 232)),
    (1.0, (156, 210, 244)),
)
_NIGHT_STOPS = (
    (0.0, (3, 6, 22)),
    (0.6, (8, 14, 40)),
    (1.0, (12, 20, 52)),
)


def normalize_background_name(value) -> str:
    """Return a supported background name, falling back to digital_rain."""
    if isinstance(value, str):
        name = value.strip().lower().replace("-", "_").replace(" ", "_")
        if name in BACKGROUND_NAMES:
            return name
    return "digital_rain"


def background_for_hour(hour: int) -> str:
    """Map a local hour to morning, noon, or night."""
    hour = int(hour) % 24
    if 5 <= hour <= 10:
        return "morning"
    if 11 <= hour <= 18:
        return "noon"
    return "night"


def _as_bool(value, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    if value is None:
        return default
    return bool(value)


def _iround(value: float) -> int:
    """Round half up so motion steps stay monotonic (no half-to-even stalls)."""
    return int(math.floor(value + 0.5))


class DragonAnimator:
    """Renders one RGB or RGBA Pillow frame per call to render().

    All visual parameters come from the [dragon.animation] section of
    config.toml or the plugin config passed through LokiAnimationPlugin.
    Missing keys fall back to sensible defaults:

    width / height
        Frame size in pixels (default 480x320).
    fps
        Animation frames per second (default 10); every motion period is
        expressed in seconds so the pace is the same at any fps.
    background
        One of digital_rain, circuit_board, starfield, morning, noon or
        night (unknown names fall back to digital_rain).
    time_based_background
        Pick morning/noon/night from the local clock instead of background.
    transparent
        Return an RGBA frame with a transparent backdrop for theme compositing.
    blink_enabled / walk_enabled / walk_seed / plugin_overlay
        Eye blinks every 8-10 s, the wander walk and its deterministic seed,
        and the legacy top-right plugin box.
    """

    def __init__(self, cfg: dict | None = None):
        cfg = cfg or {}
        self.width: int = int(cfg.get("width", 480))
        self.height: int = int(cfg.get("height", 320))
        self.fps: int = max(1, int(cfg.get("fps", 10)))
        self.background_name = normalize_background_name(cfg.get("background", "digital_rain"))
        self.background = _BACKGROUND_BASE[self.background_name]
        self.time_based_background = _as_bool(cfg.get("time_based_background", False))
        self.blink_enabled = _as_bool(cfg.get("blink_enabled", True), True)
        rng = cfg.get("rng")
        self._rng = rng if isinstance(rng, random.Random) else random.Random()
        self._blink_starts: list[int] = []
        clock = cfg.get("clock")
        self._clock = clock if callable(clock) else None
        self.transparent: bool = _as_bool(cfg.get("transparent", False))
        self._font = ImageFont.load_default()

        self.walk_enabled = _as_bool(cfg.get("walk_enabled", True), True)
        walk_seed = cfg.get("walk_seed", 7)
        self._walk_rng = random.Random(walk_seed if isinstance(walk_seed, int) else 7)
        self._walk_segments: list[dict] = []
        self._walk_lock = threading.Lock()

        self.plugin_overlay = _as_bool(cfg.get("plugin_overlay", True), True)
        self._plugin_lines: list[str] = []
        self.screen_size: tuple[int, int] | None = None

        self._reaction_lock = threading.Lock()
        self._reaction: str | None = None
        self._reaction_started = 0.0
        self._reaction_until = 0.0
        self._reaction_seconds = 0.0
        self._pose = (0, 0, 0)
        self._anim = "idle"
        self._frame = 0
        self._bbox: list[int] | None = None
        self._body_bbox: list[int] | None = None
        self._facing = 1
        self._walking = False

        self._map_source = None
        self._map_panel = None
        self._map_snapshot = None
        self._map_read_at = float("-inf")
        self._layout_scale = 1.0

        # Background caches: static layers are built once per background name
        # and copied each frame; animated bits are drawn on top.
        self._bg_bases: dict[str, Image.Image] = {}
        self._rain_tiles: dict[tuple[str, tuple], tuple[Image.Image, int, int]] = {}
        self._circuit_traces: list[list[tuple[int, int]]] = []
        self._star_positions = [
            ((index * 67 + 13) % max(1, self.width), (index * 41 + 7) % max(1, self.height), index)
            for index in range(70)
        ]
        self._night_stars = [
            ((index * 67 + 13) % max(1, self.width), (index * 41 + 7) % max(1, self.height), index)
            for index in range(64)
        ]

    # Attacker map / plugin summary / reactions

    def set_attacker_map(self, source) -> None:
        """Show the Krawl attacker map along the bottom of the screen.

        source is a callable returning a map snapshot, or None to hide it.
        """
        if not callable(source) or self.width < 320 or self.height < 240:
            self._map_source = None
            self._map_panel = None
            return
        from dragon.attacker_map import AttackerMapPanel

        panel_h = max(96, min(124, int(self.height * 0.37)))
        self._map_panel = AttackerMapPanel(self.width, panel_h)
        self._map_snapshot = None
        self._map_read_at = float("-inf")
        self._map_source = source

    def _read_map(self):
        source = self._map_source
        if source is None:
            return None
        now = time.monotonic()
        if self._map_snapshot is None or now - self._map_read_at >= 0.5:
            try:
                snapshot = source()
            except Exception:
                snapshot = self._map_snapshot or {"entries": [], "error": "Map unavailable"}
            self._map_snapshot = snapshot if isinstance(snapshot, dict) else {"entries": []}
            self._map_read_at = now
            return self._map_snapshot
        elapsed = now - self._map_read_at
        entries = self._map_snapshot.get("entries") or []
        if not any(e.get("pulse") is not None for e in entries):
            return self._map_snapshot
        advanced = dict(self._map_snapshot)
        advanced["entries"] = [
            dict(e, pulse=e["pulse"] + elapsed) if e.get("pulse") is not None else e for e in entries
        ]
        return advanced

    def set_plugin_lines(self, lines) -> None:
        """Set the plugin summary drawn in the top-right corner."""
        self._plugin_lines = [str(line).strip() for line in (lines or []) if str(line).strip()]

    def start_reaction(self, kind: str, seconds: float | None = None):
        """Start a reaction: tickle, tantrum, eat, play, roar or blink.

        Aliases such as feed/rawr/pounce are normalised.  *seconds* defaults
        to the kind's own duration.  Returns the normalised kind, or None
        when *kind* is unknown.  Thread-safe.
        """
        name = dragon_art.normalize_reaction(kind)
        if name is None:
            return None
        if seconds is None:
            seconds = dragon_art.reaction_seconds(name)
        try:
            duration = float(seconds)
        except (TypeError, ValueError):
            duration = dragon_art.reaction_seconds(name)
        duration = max(0.2, min(30.0, duration))
        now = time.monotonic()
        with self._reaction_lock:
            self._reaction = name
            self._reaction_started = now
            self._reaction_until = now + duration
            self._reaction_seconds = duration
        return name

    def current_reaction(self) -> tuple[str | None, float]:
        """Return (kind, seconds since it started), or (None, 0) when idle."""
        now = time.monotonic()
        with self._reaction_lock:
            if self._reaction and now < self._reaction_until:
                return self._reaction, now - self._reaction_started
            return None, 0.0

    def anim_state(self) -> dict:
        """Snapshot of the last drawn frame's animation state.

        ``name`` is the animation currently visible (idle, walk, sleep,
        blink, scared, egg, or the reaction kind); ``bbox`` is the drawn
        sprite box ``[x0, y0, x1, y1]`` in frame pixels (None before the
        first render) and ``body_bbox`` the same without reaction effects.
        """
        reaction, age = self.current_reaction()
        with self._reaction_lock:
            seconds = self._reaction_seconds
        return {
            "name": self._anim,
            "reaction": reaction or "",
            "reaction_age": round(age, 2),
            "reaction_seconds": round(seconds, 2),
            "frame": self._frame,
            "facing": self._facing,
            "walking": self._walking,
            "sprite": "v2",
            "reactions": list(dragon_art.REACTION_KINDS),
            "bbox": list(self._bbox) if self._bbox else None,
            "body_bbox": list(self._body_bbox) if self._body_bbox else None,
        }

    # Frame composition

    def render(self, state: DragonState, frame: int = 0, alert=None) -> Image.Image:
        """Return one Pillow image for the current dragon state.

        state: Current dragon stats to visualise.
        frame: Animation frame counter; increment each call to animate.
        alert: Optional alert text; when set the dragon is scared and
            paces while the alert banner is shown.
        Returns an "RGB" image, or "RGBA" when transparent is set.
        """
        active = self._active_background()
        img, draw = self._background_frame(active, frame)
        self._draw_status(draw, state)

        scared = bool(alert)
        reaction, reaction_age = (None, 0.0) if scared else self.current_reaction()
        with self._reaction_lock:
            reaction_seconds = self._reaction_seconds
        panel = self._map_panel
        map_top = self.height if panel is None else self.height - panel.height

        # Stage bounds: below the HUD / right dock, above the status bar (or
        # the attacker map when it is showing).
        if panel is not None:
            stage_top = 62
            stage_bottom = map_top
        else:
            stage_top = min(76, max(4, self.height // 4))
            stage_bottom = self.height - min(20, max(2, self.height // 16))
        stage_h = max(8, stage_bottom - stage_top)

        stage_scale = _STAGE_SCALE.get(state.stage, 1.0)
        natural_h = _NOMINAL_STAGE_H if state.stage == "egg" else _NOMINAL_STAGE_H * stage_scale
        fit_h = stage_h / max(1.0, natural_h)
        fit_w = ((self.width / 2.0) - 6.0) / max(1.0, _NOMINAL_HALF_W * stage_scale)
        layout = max(0.2, min(1.0, fit_h, fit_w))
        self._layout_scale = layout
        scale = stage_scale * layout

        cx = self.width // 2
        fps = max(1.0, float(self.fps))
        breath = math.sin(TAU * frame / (2.4 * fps))
        idle_bob = _iround(breath * (1.1 if state.stage != "egg" else 1.6) * (0.7 if panel is not None else 1.0))
        cy = stage_top + stage_h // 2 + idle_bob

        walk = None
        if scared:
            # Pace back and forth while the Krawl trap alert is showing.
            pace = math.sin(TAU * frame / (3.14 * fps))
            hop = abs(math.sin(TAU * frame / (1.57 * fps)))
            cx += _iround(pace * min(70, self.width * 0.16))
            cy += _iround(hop * 3)
        elif state.stage != "egg" and self.walk_enabled and reaction is None:
            walk = self._walk_pose(frame, state.stage)
            cx += walk["dx"]
            cy += walk["bob"] + walk["squash"]

        if reaction == "tickle":
            cx += _iround(math.sin(reaction_age * 28.0) * 7)
            cy += _iround(abs(math.sin(reaction_age * 14.0)) * -4)
        elif reaction == "tantrum":
            cx += _iround(math.sin(reaction_age * 40.0) * 4)
            cy += _iround(abs(math.sin(reaction_age * 9.0)) * 5)
        elif reaction == "play":
            seconds = reaction_seconds or dragon_art.reaction_seconds("play")
            progress = max(0.0, min(1.0, reaction_age / max(0.2, seconds)))
            cy -= _iround(math.sin(progress * math.pi) * 4.0 * scale)
        elif reaction == "roar":
            cx += _iround(math.sin(reaction_age * 42.0) * 1.5)
        elif reaction == "eat":
            cy += _iround(math.sin(reaction_age * 18.0) * scale)

        self._pose = (cx, cy, scale)
        self._frame = int(frame)

        # The v2 sprite + reaction effects live in plugins/dragon_art.py; the
        # pen scales design units by the stage scale and tracks the drawn box.
        ow = max(2, _iround(2.2 * scale))
        pen = dragon_art._Pen(draw, cx, cy, scale, ow)
        pal = palette_for(state.mood_name)
        if state.stage == "egg":
            progress = dragon_art.egg_progress(state)
            dragon_art.draw_egg(pen, state=state, frame=frame, fps=fps, pal=pal, progress=progress)
            self._bbox = pen.bbox()
            self._body_bbox = list(self._bbox)
            caption = "Keep Loki company to hatch!"
            cap_y = min(cy + _iround(95 * scale), stage_bottom - 13)
            self._draw_caption(draw, cx, cap_y, caption, pal["egg_caption"])
            if reaction is not None:
                anim_name = reaction
            elif progress > 0.5:
                anim_name = "egg_hope"
            else:
                anim_name = "egg"
            self._facing = 1
            self._walking = False
        else:
            shadow = pal["shadow"]
            shadow_fill = shadow + (120,) if self.transparent else shadow
            blink = self.blink_enabled and self._is_periodic_blink(frame)
            dragon_art.draw_dragon(
                pen, state=state, frame=frame, fps=fps, pal=pal, reaction=reaction,
                reaction_age=reaction_age, reaction_seconds=reaction_seconds,
                scared=scared, blink=blink, walk=walk, shadow_fill=shadow_fill,
            )
            self._body_bbox = pen.bbox()
            if reaction is not None:
                dragon_art.draw_reaction_fx(
                    pen, kind=reaction, age=reaction_age, seconds=reaction_seconds,
                    state=state, pal=pal, font=self._font,
                )
            self._bbox = pen.bbox()
            if state.stage == "adult":
                caption = "Ancient flame awakens"
                cap_y = cy + _iround((80 if self._layout_scale >= 1.0 else 74) * scale)
                self._draw_caption(draw, cx, cap_y, caption, pal["caption"])
            if scared:
                anim_name = "scared"
            elif reaction is not None:
                anim_name = reaction
            elif walk and walk.get("walking"):
                anim_name = "walk"
            elif state.mood_name == "sleepy":
                anim_name = "sleep"
            elif blink:
                anim_name = "blink"
            else:
                anim_name = "idle"
            self._facing = int(walk.get("facing", 1)) if walk else 1
            self._walking = bool(walk and walk.get("walking"))
        self._anim = anim_name

        if self.plugin_overlay:
            self._draw_plugin_overlay(draw)

        if panel is not None:
            snapshot = self._read_map()
            if snapshot is not None:
                panel.draw(img, map_top, snapshot)
                draw = ImageDraw.Draw(img)

        if scared:
            self._draw_alert_banner(draw, alert)

        return img

    # Walk cycle (deterministic per seed, pure function of frame)

    def _walk_pose(self, frame: int, stage: str) -> dict:
        """Return the walk offset, bob, squash, leg swing, and facing for frame.

        Walks are split into segments. Each segment picks a random direction
        and a stride length, walks with a lumbering four-beat gait, then
        pauses briefly before turning or continuing. The pose depends only on
        the frame number, so rendering the same frame twice gives the same
        picture and consecutive frames advance smoothly (no truncation bias).
        """
        scale = _STAGE_SCALE.get(stage, 1.0)
        half_width = int(_NOMINAL_HALF_W * scale)
        limit = max(0, self.width // 2 - half_width - 6)
        still = {"dx": 0, "bob": 0, "squash": 0, "swing": 0.0, "lift": 0.0, "facing": 1, "walking": False}
        if limit <= 0 or frame < 0:
            return still

        with self._walk_lock:
            segments = self._walk_segments
            if not segments:
                segments.append(self._new_walk_segment(0, 0.0, None, limit))
            while segments[-1]["end"] <= frame:
                last = segments[-1]
                segments.append(self._new_walk_segment(last["end"], last["end_x"], last["direction"], limit))
            segment = next(seg for seg in segments if seg["start"] <= frame < seg["end"])

        direction = segment["direction"]
        local = frame - segment["start"]
        if local >= segment["walk_frames"]:
            return {**still, "dx": _iround(segment["end_x"]), "facing": direction}

        cycle = segment["cycle"]
        progress = local / max(1, segment["walk_frames"])
        eased = progress * progress * (3.0 - 2.0 * progress)
        x = segment["start_x"] + (segment["end_x"] - segment["start_x"]) * eased
        phase = (local % cycle) / cycle
        # Gait envelope: ramp the stride in and out over half a cycle so the
        # first and last walking frames match the standing pose exactly.
        ramp = max(1.0, cycle * 0.5)
        gate = max(0.0, min(1.0, local / ramp, (segment["walk_frames"] - 1 - local) / ramp))
        angle = TAU * phase
        swing = math.sin(angle) * gate
        lift = abs(math.cos(angle)) * gate
        # Body rises while a foot passes under it and dips at foot-plant;
        # both amplitudes are tuned so consecutive frames change by <= 1 px.
        squash = _iround((1.0 - lift) ** 2 * 1.2 * scale * gate)
        bob = -_iround(lift * 1.6 * scale)
        return {
            "dx": _iround(x),
            "bob": bob,
            "squash": squash,
            "swing": swing,
            "lift": lift,
            "facing": direction,
            "walking": True,
        }

    def _new_walk_segment(self, start: int, start_x: float, previous: int | None, limit: int) -> dict:
        rng = self._walk_rng
        if previous is None or rng.random() < 0.6:
            direction = rng.choice((-1, 1))
        else:
            direction = previous
        if start_x * direction > limit * 0.55:
            direction = -direction
        distance = rng.uniform(0.45, 0.9) * limit
        target = max(-limit, min(limit, start_x + direction * distance))
        if abs(target - start_x) < limit * 0.2:
            direction = -direction
            target = max(-limit, min(limit, start_x + direction * distance))
        direction = 1 if target >= start_x else -1
        cycle = max(8, int(round(1.6 * self.fps)))
        if cycle % 2:
            cycle += 1
        # 1.5x oversampling keeps the eased horizontal speed at or below one
        # pixel per frame for the whole stride (no 0,1,2 px hitching).  The
        # extra half cycle stops the walk on a passing pose (feet together).
        steps = max(2, int(math.ceil(abs(target - start_x) * 1.5 / cycle)))
        walk_frames = steps * cycle + cycle // 2
        pause = rng.randint(max(1, int(1.0 * self.fps)), max(2, int(2.5 * self.fps)))
        return {
            "start": start,
            "end": start + walk_frames + pause,
            "walk_frames": walk_frames,
            "cycle": cycle,
            "start_x": float(start_x),
            "end_x": float(target),
            "direction": direction,
        }

    # Backgrounds (cached static layers + small animated overlay)

    def _current_hour(self) -> int:
        if self._clock is None:
            return datetime.now().hour
        value = self._clock()
        if hasattr(value, "hour"):
            return int(value.hour)
        return int(value)

    def _active_background(self) -> str:
        if self.time_based_background:
            return background_for_hour(self._current_hour())
        return self.background_name

    def _background_frame(self, name: str, frame: int):
        if self.transparent:
            img = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
            return img, ImageDraw.Draw(img)
        base = self._bg_bases.get(name)
        if base is None:
            base = self._build_background_base(name)
            self._bg_bases[name] = base
        img = base.copy()
        draw = ImageDraw.Draw(img)
        self._draw_background_motion(img, draw, name, frame)
        return img, draw

    def _build_background_base(self, name: str) -> Image.Image:
        width, height = self.width, self.height
        if name == "circuit_board":
            img = Image.new("RGB", (width, height), (5, 14, 16))
            draw = ImageDraw.Draw(img)
            trace = (18, 78, 82)
            glow = (36, 150, 140)
            pad = (28, 120, 112)
            traces: list[list[tuple[int, int]]] = []
            for row in range(6):
                y = 28 + row * 48
                points: list[tuple[int, int]] = []
                x = -10
                going_down = row % 2 == 0
                while x < width + 20:
                    points.append((x, y))
                    x += 46 + (row % 3) * 8
                    points.append((x, y))
                    bend = 18 if going_down else -18
                    x += 18
                    y = max(8, min(height - 8, y + bend))
                    points.append((x, y))
                    going_down = not going_down
                    x += 36
                traces.append(points)
                draw.line(points, fill=trace, width=2)
                for px, py in points[1:-1:3]:
                    draw.ellipse((px - 3, py - 3, px + 3, py + 3), outline=pad, width=1)
                    draw.ellipse((px - 1, py - 1, px + 1, py + 1), fill=glow)
            self._circuit_traces = traces
            return img
        if name == "starfield":
            img = Image.new("RGB", (width, height), (3, 5, 16))
            draw = ImageDraw.Draw(img)
            draw.ellipse((width // 2 - 150, 40, width // 2 + 40, 230), fill=(16, 12, 42))
            draw.ellipse((width // 2 - 40, 90, width // 2 + 170, 280), fill=(10, 18, 40))
            return img
        if name == "morning":
            img = Image.new("RGB", (width, height), _BACKGROUND_BASE[name])
            draw = ImageDraw.Draw(img)
            self._draw_gradient(draw, _MORNING_STOPS)
            sun_x = width - 92
            sun_y = int(height * 0.62)
            draw.ellipse((sun_x - 46, sun_y - 46, sun_x + 46, sun_y + 46), fill=(255, 196, 110))
            draw.ellipse((sun_x - 30, sun_y - 30, sun_x + 30, sun_y + 30), fill=(255, 226, 140))
            return self._shade_status_area(img)
        if name == "noon":
            img = Image.new("RGB", (width, height), _BACKGROUND_BASE[name])
            draw = ImageDraw.Draw(img)
            self._draw_gradient(draw, _NOON_STOPS)
            sun_x = width - 78
            sun_y = 58
            draw.ellipse((sun_x - 42, sun_y - 42, sun_x + 42, sun_y + 42), fill=(255, 236, 150))
            draw.ellipse((sun_x - 26, sun_y - 26, sun_x + 26, sun_y + 26), fill=(255, 248, 206))
            return self._shade_status_area(img)
        if name == "night":
            img = Image.new("RGB", (width, height), _BACKGROUND_BASE[name])
            draw = ImageDraw.Draw(img)
            self._draw_gradient(draw, _NIGHT_STOPS)
            moon_x = width - 86
            moon_y = 62
            draw.ellipse((moon_x - 28, moon_y - 28, moon_x + 28, moon_y + 28), fill=(232, 230, 206))
            draw.ellipse((moon_x - 16, moon_y - 32, moon_x + 34, moon_y + 22), fill=(6, 10, 30))
            return img
        return Image.new("RGB", (width, height), _BACKGROUND_BASE["digital_rain"])

    def _draw_background_motion(self, img: Image.Image, draw: ImageDraw.ImageDraw, name: str, frame: int) -> None:
        width, height = self.width, self.height
        if name == "digital_rain":
            glyphs = "01<>+*"
            column_width = 12
            columns = max(1, width // column_width)
            for column in range(columns):
                x = column * column_width + 3
                speed = 2 + (column % 3)
                length = 10 + (column % 5)
                span = height + length * 8
                head = (frame * speed + column * 17) % span - length * 4
                for step in range(length):
                    y = head - step * 8
                    if y < -8 or y > height:
                        continue
                    if step == 0:
                        color = (70, 190, 220)
                    elif step < 3:
                        color = (28, 110, 170)
                    else:
                        color = (12, 48, 92)
                    glyph = glyphs[(column + step + frame // 3) % len(glyphs)]
                    tile, ox, oy = self._rain_tile(glyph, color)
                    img.paste(tile, (x + ox, y + oy))
        elif name == "circuit_board":
            traces = self._circuit_traces
            for index, points in enumerate(traces):
                if len(points) < 2:
                    continue
                segment = (frame // 2 + index * 3) % (len(points) - 1)
                x1, y1 = points[segment]
                x2, y2 = points[segment + 1]
                travel = ((frame * 3 + index * 11) % 24) / 24
                px = int(x1 + (x2 - x1) * travel)
                py = int(y1 + (y2 - y1) * travel)
                draw.ellipse((px - 2, py - 2, px + 2, py + 2), fill=(90, 220, 200))
        elif name == "starfield":
            for x, y, index in self._star_positions:
                twinkle = (math.sin((frame + index * 3) / 5.0) + 1) / 2
                if index % 3 == 0:
                    base = 90 + int(120 * twinkle)
                    color = (base, base, min(255, base + 30))
                    radius = 1
                elif index % 3 == 1:
                    base = 50 + int(80 * twinkle)
                    color = (base, base + 10, min(255, base + 40))
                    radius = 1
                else:
                    base = 30 + int(50 * twinkle)
                    color = (base, base, base + 20)
                    radius = 0
                draw.ellipse((x, y, x + radius, y + radius), fill=color)
        elif name == "night":
            for x, y, index in self._night_stars:
                twinkle = (math.sin((frame + index * 3) / 5.0) + 1) / 2
                base = 80 + int(140 * twinkle)
                radius = 1 if index % 3 else 2
                draw.ellipse((x, y, x + radius, y + radius), fill=(base, base, min(255, base + 24)))
        elif name == "morning":
            for index, (base_x, y, scale) in enumerate(((40, 78, 1.1), (180, 54, 0.8), (300, 96, 1.0))):
                x = (base_x + frame * (1 + index % 2)) % (width + 80) - 40
                self._draw_cloud(draw, x, y, scale, (255, 214, 186))
        elif name == "noon":
            for index, (base_x, y, scale) in enumerate(((20, 92, 1.2), (160, 70, 0.9), (280, 118, 1.05), (390, 84, 0.75))):
                x = (base_x + frame * (1 + index % 2)) % (width + 90) - 45
                self._draw_cloud(draw, x, y, scale, (246, 250, 255))

    def _rain_tile(self, glyph: str, color):
        """Return (tile, offset_x, offset_y) for one cached digital-rain glyph."""
        key = (glyph, color)
        cached = self._rain_tiles.get(key)
        if cached is not None:
            return cached
        bg = _BACKGROUND_BASE["digital_rain"]
        try:
            box = self._font.getbbox(glyph)
        except Exception:
            box = (0, 0, 6, 10)
        w = max(1, int(box[2] - box[0]))
        h = max(1, int(box[3] - box[1]))
        tile = Image.new("RGB", (w, h), bg)
        ImageDraw.Draw(tile).text((-int(box[0]), -int(box[1])), glyph, font=self._font, fill=color)
        cached = (tile, int(box[0]), int(box[1]))
        self._rain_tiles[key] = cached
        return cached

    def _shade_status_area(self, img: Image.Image) -> Image.Image:
        overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
        shade = ImageDraw.Draw(overlay)
        shade.rounded_rectangle((6, 4, 268, 68), radius=8, fill=(8, 14, 28, 175))
        return Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")

    def _blend(self, start, end, amount: float):
        amount = max(0.0, min(1.0, amount))
        return tuple(int(start[i] + (end[i] - start[i]) * amount) for i in range(3))

    def _draw_gradient(self, draw: ImageDraw.ImageDraw, stops) -> None:
        height = max(1, self.height - 1)
        for y in range(self.height):
            position = y / height
            color = stops[-1][1]
            for index in range(len(stops) - 1):
                left_at, left_color = stops[index]
                right_at, right_color = stops[index + 1]
                if left_at <= position <= right_at:
                    span = max(0.0001, right_at - left_at)
                    color = self._blend(left_color, right_color, (position - left_at) / span)
                    break
            draw.line((0, y, self.width, y), fill=color)

    def _draw_cloud(self, draw: ImageDraw.ImageDraw, x: int, y: int, scale: float, color) -> None:
        w = int(34 * scale)
        h = int(14 * scale)
        draw.ellipse((x, y, x + w, y + h), fill=color)
        draw.ellipse((x + w // 4, y - h // 2, x + w // 4 + w // 2, y + h // 2), fill=color)
        draw.ellipse((x + w // 2, y - h // 3, x + int(w * 0.95), y + h // 2), fill=color)

    # HUD, overlay, banner

    def _draw_status(self, draw: ImageDraw.ImageDraw, state: DragonState) -> None:
        draw.text((12, 10), f"LOKI - {state.title}", font=self._font, fill="white")
        draw.text(
            (12, 28),
            f"Level {state.level}  XP {state.xp}  Mood: {state.mood_name}",
            font=self._font,
            fill=(180, 210, 255),
        )
        # Mood bar
        draw.rectangle((12, 48, 172, 60), outline=(210, 220, 255))
        bar_w = int(156 * max(0, min(100, state.mood)) / 100)
        bar_color = (70, 220, 120) if state.mood >= 55 else (240, 160, 55)
        draw.rectangle((14, 50, 14 + bar_w, 58), fill=bar_color)

    def _draw_alert_banner(self, draw: ImageDraw.ImageDraw, alert) -> None:
        message = alert if isinstance(alert, str) and alert.strip() else "KRAWL ALERT"
        message = message.strip()[:48]
        panel = self._map_panel
        if panel is not None:
            bottom = self.height - panel.height
            top = bottom - 20
            draw.rectangle((0, top, self.width, bottom), fill=(120, 16, 28))
            draw.rectangle((0, top, self.width, top + 2), fill=(255, 196, 72))
            draw.text((12, top + 5), message, font=self._font, fill=(255, 236, 210))
            return
        bottom = self.height - min(18, max(2, self.height // 16))
        top = max(0, bottom - 30)
        draw.rectangle((0, top, self.width, bottom), fill=(120, 16, 28))
        draw.rectangle((0, top, self.width, top + 3), fill=(255, 196, 72))
        draw.text((12, top + 9), message, font=self._font, fill=(255, 236, 210))

    def _text_width(self, draw: ImageDraw.ImageDraw, text: str) -> int:
        try:
            return int(draw.textlength(text, font=self._font))
        except Exception:
            return len(text) * 6

    def _wrap_overlay_line(self, draw: ImageDraw.ImageDraw, line: str, max_width: int) -> list[str]:
        if self._text_width(draw, line) <= max_width:
            return [line]
        rows: list[str] = []
        current = ""
        for piece in line.split(" "):
            candidate = piece if not current else f"{current} {piece}"
            if current and self._text_width(draw, candidate) > max_width:
                rows.append(current)
                current = piece
            else:
                current = candidate
        if current:
            rows.append(current)
        return rows or [line]

    def _plugin_overlay_lines(self, draw: ImageDraw.ImageDraw, max_width: int) -> list[str]:
        source = [f"Screen {self.width}x{self.height}"]
        source.extend(self._plugin_lines)
        lines: list[str] = []
        for line in source:
            lines.extend(self._wrap_overlay_line(draw, line, max_width))
        return lines

    def _draw_plugin_overlay(self, draw: ImageDraw.ImageDraw) -> None:
        status_right = 268
        gap = 8
        right = self.width - 6
        max_box = right - (status_right + gap)
        if max_box < 40:
            return
        max_text = max_box - 12
        lines = self._plugin_overlay_lines(draw, max_text)
        if not lines:
            return
        widths = [self._text_width(draw, line) for line in lines]
        box_w = min(max_box, max(widths) + 12)
        box_h = len(lines) * 12 + 8
        left = right - box_w
        top = 6
        draw.rounded_rectangle((left, top, right, top + box_h), radius=6, fill=(8, 14, 28), outline=(70, 90, 130))
        for index, line in enumerate(lines):
            draw.text((left + 6, top + 4 + index * 12), line, font=self._font, fill=(200, 220, 245))

    def _draw_caption(self, draw: ImageDraw.ImageDraw, center_x: int, y: int, text: str, color) -> None:
        """Centred caption with a one-pixel ink drop shadow for legibility."""
        text_x = center_x - self._text_width(draw, text) // 2
        ink = SHARED["ink"]
        draw.text((text_x + 1, y + 1), text, font=self._font, fill=ink)
        draw.text((text_x, y), text, font=self._font, fill=color)

    # (v2 sprite, egg and reaction effects are drawn by plugins/dragon_art.py)

    # Blink schedule

    def _blink_interval_bounds(self) -> tuple[int, int]:
        minimum = max(4, int(round(8 * self.fps)))
        maximum = max(minimum, int(round(10 * self.fps)))
        return minimum, maximum

    def _extend_blink_schedule(self, frame: int) -> None:
        minimum, maximum = self._blink_interval_bounds()
        if not self._blink_starts:
            self._blink_starts.append(self._rng.randint(minimum, maximum))
        while self._blink_starts[-1] <= frame:
            interval = self._rng.randint(minimum, maximum)
            self._blink_starts.append(self._blink_starts[-1] + interval)

    def blink_starts_through(self, frame: int) -> list[int]:
        """Return scheduled blink start frames up to frame."""
        self._extend_blink_schedule(frame)
        return [start for start in self._blink_starts if start <= frame]

    def _is_periodic_blink(self, frame: int) -> bool:
        if frame < 0:
            return False
        self._extend_blink_schedule(frame)
        for start in self._blink_starts:
            if start <= frame < start + 3:
                return True
            if start > frame:
                break
        return False


def motion_strip(animator: DragonAnimator, state: DragonState, frames=None, cols: int = 4, crop=None) -> Image.Image:
    """Return a contact sheet of consecutive frames (default: 8 walk frames)."""
    if frames is None:
        frames = [10 + index * 3 for index in range(8)]
    images = [animator.render(state, frame) for frame in frames]
    if crop is not None:
        images = [image.crop(crop) for image in images]
    width, height = images[0].size
    cols = max(1, min(cols, len(images)))
    rows = (len(images) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * width, rows * height), (16, 18, 26))
    for index, image in enumerate(images):
        sheet.paste(image.convert("RGB"), ((index % cols) * width, (index // cols) * height))
    return sheet
