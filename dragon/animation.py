"""Asset-free Pillow animation for Loki's egg-to-adult life cycle.

Renders simple geometric shapes—no external art assets required.  The
animator is intentionally isolated from display hardware so frames can be
generated headlessly for PNG/GIF previews and unit-tested without a Pi.

Pixel format note
``render()`` returns a Pillow ``Image`` in ``"RGB"`` mode (3 bytes/pixel).
Most Raspberry Pi framebuffers (e.g. ``/dev/fb1`` for SPI TFT screens) expect
``RGB565`` (2 bytes/pixel, 16-bit).  ``display.py`` handles the conversion via
the ``pixel_format`` config key in ``[plugins.display]``; set it to
``"RGB565"`` for Pi TFT hardware.  PNG/GIF export always uses ``"RGB"``.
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

from dragon.state import DragonState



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


class DragonAnimator:
    """Renders one RGB Pillow frame per call to :meth:`render`.

    All visual parameters come from the ``[dragon.animation]`` section of
    ``config.toml``.  Missing keys fall back to sensible defaults.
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
        self._pose = (0, 0, 0)

        self._map_source = None
        self._map_panel = None
        self._map_snapshot = None
        self._map_read_at = float("-inf")
        self._layout_scale = 1.0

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

    def start_reaction(self, kind: str, seconds: float) -> None:
        """Start a tickle or tantrum reaction. Thread-safe."""
        if kind not in {"tickle", "tantrum"}:
            return
        now = time.monotonic()
        with self._reaction_lock:
            self._reaction = kind
            self._reaction_started = now
            self._reaction_until = now + max(0.2, float(seconds))

    def current_reaction(self) -> tuple[str | None, float]:
        """Return (kind, seconds since it started), or (None, 0) when idle."""
        now = time.monotonic()
        with self._reaction_lock:
            if self._reaction and now < self._reaction_until:
                return self._reaction, now - self._reaction_started
            return None, 0.0

    def render(self, state: DragonState, frame: int = 0, alert=None) -> Image.Image:
        """Return one ``RGB`` Pillow image for the current dragon state.

        :param state: Current dragon stats to visualise.
        :param frame: Animation frame counter; increment each call to animate.
        :return: A Pillow ``Image`` in ``"RGB"`` mode (3 bytes/pixel).
        """
        active = self._active_background()
        if self.transparent:
            # RGBA frame with no wall so a theme backdrop shows through.
            img = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
        else:
            img = Image.new("RGB", (self.width, self.height), _BACKGROUND_BASE[active])
            draw = ImageDraw.Draw(img)

            self._draw_background(draw, frame, active)
            if active in {"noon", "morning"}:
                img = self._draw_status_backdrop(img)
                draw = ImageDraw.Draw(img)
        self._draw_status(draw, state)

        scared = bool(alert)
        reaction, reaction_age = (None, 0.0) if scared else self.current_reaction()
        bob = int(math.sin(frame / 8.0) * 2)
        cx = self.width // 2
        cy = self.height // 2 + 35 + bob
        panel = self._map_panel
        map_top = self.height
        self._layout_scale = 1.0
        if panel is not None:
            map_top = self.height - panel.height
            stage_top = 62
            stage_h = map_top - stage_top
            stage_scale = {"hatchling": 0.65, "juvenile": 0.90, "adult": 1.20}.get(state.stage, 1.15)
            needed = 200.0 * stage_scale + 8
            self._layout_scale = max(0.45, min(1.0, stage_h / needed))
            cy = stage_top + int(stage_h * 0.52) + bob
        walk = None
        if scared:
            # Pace back and forth while the Krawl trap alert is showing.
            pace = math.sin(frame / 5.0)
            cx += int(pace * min(70, self.width * 0.16))
            cy += int(abs(math.sin(frame / 2.5)) * 3)
        elif state.stage != "egg" and self.walk_enabled and reaction is None:
            walk = self._walk_pose(frame, state.stage)
            cx += walk["dx"]
            cy += walk["bob"] + walk["squash"]

        if reaction == "tickle":
            cx += int(math.sin(reaction_age * 28.0) * 7)
            cy += int(abs(math.sin(reaction_age * 14.0)) * -4)
        elif reaction == "tantrum":
            cx += int(math.sin(reaction_age * 40.0) * 4)
            cy += int(abs(math.sin(reaction_age * 9.0)) * 5)

        self._pose = (cx, cy, {"hatchling": 0.65, "juvenile": 0.90, "adult": 1.20}.get(state.stage, 1.0) * self._layout_scale)

        if state.stage == "egg" and self._layout_scale < 1.0:
            self._draw_scaled_egg(img, cx, cy, state, frame, scared)
            draw = ImageDraw.Draw(img)
        elif state.stage == "egg":
            self._draw_egg(draw, cx, cy, state, frame, scared=scared)
        else:
            self._draw_dragon(draw, cx, cy, state, frame, scared=scared, walk=walk, reaction=reaction)

        if reaction == "tickle":
            self._draw_sparkles(draw, cx, cy, reaction_age)
        elif reaction == "tantrum":
            self._draw_tantrum(draw, cx, cy, reaction_age)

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

    def _draw_scaled_egg(self, img, cx, cy, state, frame, scared) -> None:
        sprite = Image.new("RGBA", (180, 200), (0, 0, 0, 0))
        self._draw_egg(ImageDraw.Draw(sprite), 90, 100, state, frame, scared=scared)
        scale = self._layout_scale
        size = (max(1, int(180 * scale)), max(1, int(200 * scale)))
        sprite = sprite.resize(size, Image.BILINEAR)
        img.paste(sprite, (cx - int(90 * scale), cy - int(100 * scale)), sprite)
        draw = ImageDraw.Draw(img)
        caption = "Keep Loki company to hatch!"
        draw.text((cx - self._text_width(draw, caption) // 2, cy + int(84 * scale)), caption, font=self._font, fill=(255, 220, 130))

    def _walk_pose(self, frame: int, stage: str) -> dict:
        """Return the walk offset, bob, squash, leg swing, and facing for frame.

        Walks are split into segments. Each segment picks a random direction
        and a stride length, walks with a lumbering gait, then pauses briefly
        before turning or continuing. The pose depends only on the frame
        number, so rendering the same frame twice gives the same picture.
        """
        scale = {"hatchling": 0.65, "juvenile": 0.90, "adult": 1.20}.get(stage, 1.0)
        half_width = int(112 * scale)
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
            return {**still, "dx": int(round(segment["end_x"])), "facing": direction}

        cycle = segment["cycle"]
        progress = local / max(1, segment["walk_frames"])
        eased = progress * progress * (3 - 2 * progress)
        x = segment["start_x"] + (segment["end_x"] - segment["start_x"]) * eased
        phase = (local % cycle) / cycle
        swing = math.sin(phase * 2 * math.pi)
        lift = abs(math.cos(phase * 2 * math.pi))
        # Two downsteps per cycle, when a foot lands (swing at its extremes).
        squash = int(round((1 - lift) ** 2 * 4 * scale))
        bob = -int(round(lift * 3 * scale))
        return {
            "dx": int(round(x)),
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
        steps = max(2, int(round(abs(target - start_x) / max(6.0, limit * 0.12))))
        walk_frames = steps * cycle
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

    def _draw_sparkles(self, draw: ImageDraw.ImageDraw, cx: int, cy: int, age: float) -> None:
        colors = ((255, 240, 140), (255, 255, 255), (255, 190, 230), (170, 230, 255))
        for index in range(9):
            angle = index * (2 * math.pi / 9) + age * 2.2
            radius = (78 + 18 * math.sin(age * 6 + index)) * self._layout_scale
            sx = cx + int(math.cos(angle) * radius * 1.25)
            sy = cy - 10 + int(math.sin(angle) * radius * 0.8)
            size = 3 + int(3 * (0.5 + 0.5 * math.sin(age * 9 + index * 1.7)))
            color = colors[index % len(colors)]
            draw.line((sx - size, sy, sx + size, sy), fill=color, width=2)
            draw.line((sx, sy - size, sx, sy + size), fill=color, width=2)

    def _draw_tantrum(self, draw: ImageDraw.ImageDraw, cx: int, cy: int, age: float) -> None:
        puff = int((age * 12) % 14)
        k = self._layout_scale
        for side in (-1, 1):
            px = cx + side * int((70 + puff) * k)
            py = cy - int(70 * k) - puff // 2
            draw.ellipse((px - 7, py - 5, px + 7, py + 5), fill=(210, 210, 215))
            draw.ellipse((px + side * 8 - 4, py - 9, px + side * 8 + 4, py - 1), fill=(180, 180, 190))
        label = "Hmph!"
        draw.text((cx + int(58 * k), cy - int(96 * k)), label, font=self._font, fill=(255, 120, 110))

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


    # Private helpers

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

    def _draw_background(self, draw: ImageDraw.ImageDraw, frame: int, name: str | None = None) -> None:
        name = self.background_name if name is None else name
        if name == "circuit_board":
            self._draw_circuit_board(draw, frame)
        elif name == "starfield":
            self._draw_starfield(draw, frame)
        elif name == "morning":
            self._draw_morning(draw, frame)
        elif name == "noon":
            self._draw_noon(draw, frame)
        elif name == "night":
            self._draw_night(draw, frame)
        else:
            self._draw_digital_rain(draw, frame)

    def _draw_status_backdrop(self, img: Image.Image) -> Image.Image:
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

    def _draw_morning(self, draw: ImageDraw.ImageDraw, frame: int) -> None:
        self._draw_gradient(
            draw,
            (
                (0.0, (36, 24, 78)),
                (0.45, (112, 62, 120)),
                (0.72, (232, 122, 96)),
                (1.0, (246, 186, 92)),
            ),
        )
        sun_x = self.width - 92
        sun_y = int(self.height * 0.62)
        draw.ellipse((sun_x - 46, sun_y - 46, sun_x + 46, sun_y + 46), fill=(255, 196, 110))
        draw.ellipse((sun_x - 30, sun_y - 30, sun_x + 30, sun_y + 30), fill=(255, 226, 140))
        for index, (base_x, y, scale) in enumerate(((40, 78, 1.1), (180, 54, 0.8), (300, 96, 1.0))):
            x = (base_x + frame * (1 + index % 2)) % (self.width + 80) - 40
            self._draw_cloud(draw, x, y, scale, (255, 214, 186))

    def _draw_noon(self, draw: ImageDraw.ImageDraw, frame: int) -> None:
        self._draw_gradient(
            draw,
            (
                (0.0, (48, 132, 214)),
                (0.55, (92, 176, 232)),
                (1.0, (156, 210, 244)),
            ),
        )
        sun_x = self.width - 78
        sun_y = 58
        draw.ellipse((sun_x - 42, sun_y - 42, sun_x + 42, sun_y + 42), fill=(255, 236, 150))
        draw.ellipse((sun_x - 26, sun_y - 26, sun_x + 26, sun_y + 26), fill=(255, 248, 206))
        for index, (base_x, y, scale) in enumerate(((20, 92, 1.2), (160, 70, 0.9), (280, 118, 1.05), (390, 84, 0.75))):
            x = (base_x + frame * (1 + index % 2)) % (self.width + 90) - 45
            self._draw_cloud(draw, x, y, scale, (246, 250, 255))

    def _draw_night(self, draw: ImageDraw.ImageDraw, frame: int) -> None:
        self._draw_gradient(
            draw,
            (
                (0.0, (3, 6, 22)),
                (0.6, (8, 14, 40)),
                (1.0, (12, 20, 52)),
            ),
        )
        moon_x = self.width - 86
        moon_y = 62
        draw.ellipse((moon_x - 28, moon_y - 28, moon_x + 28, moon_y + 28), fill=(232, 230, 206))
        draw.ellipse((moon_x - 16, moon_y - 32, moon_x + 34, moon_y + 22), fill=(6, 10, 30))
        for index in range(64):
            x = (index * 67 + 13) % max(1, self.width)
            y = (index * 41 + 7) % max(1, self.height)
            twinkle = (math.sin((frame + index * 3) / 5.0) + 1) / 2
            base = 80 + int(140 * twinkle)
            radius = 1 if index % 3 else 2
            draw.ellipse((x, y, x + radius, y + radius), fill=(base, base, min(255, base + 24)))

    def _draw_digital_rain(self, draw: ImageDraw.ImageDraw, frame: int) -> None:
        draw.rectangle((0, 0, self.width, self.height), fill=(4, 10, 28))
        column_width = 12
        columns = max(1, self.width // column_width)
        glyphs = "01<>+*"
        for column in range(columns):
            x = column * column_width + 3
            speed = 2 + (column % 3)
            length = 10 + (column % 5)
            span = self.height + length * 8
            head = (frame * speed + column * 17) % span - length * 4
            for step in range(length):
                y = head - step * 8
                if y < -8 or y > self.height:
                    continue
                if step == 0:
                    color = (70, 190, 220)
                elif step < 3:
                    color = (28, 110, 170)
                else:
                    color = (12, 48, 92)
                glyph = glyphs[(column + step + frame // 3) % len(glyphs)]
                draw.text((x, y), glyph, font=self._font, fill=color)

    def _draw_circuit_board(self, draw: ImageDraw.ImageDraw, frame: int) -> None:
        draw.rectangle((0, 0, self.width, self.height), fill=(5, 14, 16))
        trace = (18, 78, 82)
        glow = (36, 150, 140)
        pad = (28, 120, 112)
        traces = []
        for row in range(6):
            y = 28 + row * 48
            points = []
            x = -10
            going_down = row % 2 == 0
            while x < self.width + 20:
                points.append((x, y))
                x += 46 + (row % 3) * 8
                points.append((x, y))
                bend = 18 if going_down else -18
                x += 18
                y = max(8, min(self.height - 8, y + bend))
                points.append((x, y))
                going_down = not going_down
                x += 36
            traces.append(points)
            draw.line(points, fill=trace, width=2)
            for px, py in points[1:-1:3]:
                draw.ellipse((px - 3, py - 3, px + 3, py + 3), outline=pad, width=1)
                draw.ellipse((px - 1, py - 1, px + 1, py + 1), fill=glow)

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

    def _draw_starfield(self, draw: ImageDraw.ImageDraw, frame: int) -> None:
        draw.rectangle((0, 0, self.width, self.height), fill=(3, 5, 16))
        draw.ellipse(
            (self.width // 2 - 150, 40, self.width // 2 + 40, 230),
            fill=(16, 12, 42),
        )
        draw.ellipse(
            (self.width // 2 - 40, 90, self.width // 2 + 170, 280),
            fill=(10, 18, 40),
        )
        for index in range(70):
            x = (index * 67 + 13) % max(1, self.width)
            y = (index * 41 + 7) % max(1, self.height)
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
            draw.text((12, top + 6), message, font=self._font, fill=(255, 236, 210))
            return
        top = self.height - 36
        draw.rectangle((0, top, self.width, self.height), fill=(120, 16, 28))
        draw.rectangle((0, top, self.width, top + 3), fill=(255, 196, 72))
        draw.text((12, top + 12), message, font=self._font, fill=(255, 236, 210))

    def _draw_egg(
        self,
        draw: ImageDraw.ImageDraw,
        x: int,
        y: int,
        state: DragonState,
        frame: int,
        scared: bool = False,
    ) -> None:
        # Egg body
        draw.ellipse(
            (x - 55, y - 75, x + 55, y + 75),
            fill=(75, 190, 165),
            outline=(225, 255, 235),
            width=3,
        )
        # Highlight
        draw.ellipse((x - 32, y - 55, x - 12, y - 25), fill=(120, 235, 205))

        # Cracks grow with XP toward the hatchling threshold
        hatch_xp = state._thresholds.get("hatchling", 5)
        crack_count = min(4, int(state.xp * 4 / max(1, hatch_xp)))
        for n in range(crack_count):
            off = n * 11 - 17
            draw.line(
                [(x + off, y - 22), (x + off + 8, y - 3), (x + off - 3, y + 17)],
                fill=(32, 70, 68),
                width=2,
            )

        # Pulsing glow
        pulse = int((math.sin(frame / 3.0) + 1) * 3)
        draw.arc(
            (x - 65 - pulse, y - 85 - pulse, x + 65 + pulse, y + 85 + pulse),
            190,
            350,
            fill=(255, 210, 80),
            width=2,
        )
        if self._layout_scale >= 1.0:
            draw.text((x - 64, y + 95), "Keep Loki company to hatch!", font=self._font, fill=(255, 220, 130))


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

    def _draw_dragon(
        self,
        draw: ImageDraw.ImageDraw,
        x: int,
        y: int,
        state: DragonState,
        frame: int,
        scared: bool = False,
        walk: dict | None = None,
        reaction: str | None = None,
    ) -> None:
        scale_map = {"hatchling": 0.65, "juvenile": 0.90, "adult": 1.20}
        scale = scale_map.get(state.stage, 1.0) * self._layout_scale

        def s(v: float) -> int:
            return int(v * scale)

        body_color = {
            "happy": (75, 205, 130),
            "content": (60, 170, 205),
            "sleepy": (115, 110, 190),
            "grumpy": (185, 80, 92),
        }.get(state.mood_name, (60, 170, 205))
        shadow = tuple(max(0, channel - 38) for channel in body_color)
        highlight = tuple(min(255, channel + 38) for channel in body_color)
        wing_flap = int(math.sin(frame / 4.0) * s(11))
        tail_sway = int(math.sin(frame / 7.0) * s(7))

        # Ground shadow anchors the dragon instead of letting it appear to float.
        draw.ellipse(
            (x - s(92), y + s(49), x + s(92), y + s(68)),
            fill=(18, 17, 25),
        )

        # Wings sit behind the body; ribs follow the membrane from the shoulder.
        for side in (-1, 1):
            wing = [
                (x + side * s(24), y - s(22)),
                (x + side * s(55), y - s(44) - wing_flap),
                (x + side * s(88), y - s(78) - wing_flap),
                (x + side * s(82), y - s(36) - wing_flap // 2),
                (x + side * s(68), y - s(8)),
                (x + side * s(59), y + s(17)),
                (x + side * s(42), y + s(2)),
            ]
            draw.polygon(wing, fill=(43, 91, 108), outline=(164, 207, 205))
            root = (x + side * s(27), y - s(20))
            for tip_index in (1, 2, 3, 4, 5):
                draw.line(
                    (root, wing[tip_index]),
                    fill=(113, 163, 164),
                    width=max(1, s(2)),
                )

        # Tail taper and animated tip, with small dorsal spines.
        tail_base = (x - s(27), y + s(39))
        tail_mid = (x - s(65), y + s(46) + tail_sway // 2)
        tail_tip = (x - s(103), y + s(36) + tail_sway)
        draw.line((tail_base, tail_mid), fill=shadow, width=max(3, s(19)))
        draw.line((tail_mid, tail_tip), fill=body_color, width=max(2, s(12)))
        draw.line((tail_base, tail_mid), fill=body_color, width=max(2, s(13)))
        draw.polygon(
            [(tail_tip[0] - s(4), tail_tip[1]), (tail_tip[0] - s(15), tail_tip[1] - s(9)),
             (tail_tip[0] - s(11), tail_tip[1] + s(5))],
            fill=highlight,
        )
        for i in range(4):
            spine_x = x - s(43 + i * 10)
            spine_y = y + s(28 + i * 2) + tail_sway // 3
            draw.polygon(
                [(spine_x - s(5), spine_y), (spine_x, spine_y - s(10)),
                 (spine_x + s(5), spine_y + s(2))],
                fill=(221, 164, 102),
            )

        # Back legs are partially hidden by the body.
        for side in (-1, 1):
            leg_x = x + side * s(25)
            draw.ellipse(
                (leg_x - s(17), y + s(35), leg_x + s(15), y + s(65)),
                fill=shadow,
                outline=highlight,
                width=max(1, s(2)),
            )
            draw.line(
                (leg_x - s(6), y + s(61), leg_x + s(10), y + s(63)),
                fill=(235, 207, 157),
                width=max(2, s(3)),
            )

        # Main torso with a shaded far side and a lighter chest.
        draw.ellipse(
            (x - s(42), y - s(18), x + s(42), y + s(65)),
            fill=body_color,
            outline=highlight,
            width=2,
        )
        draw.ellipse(
            (x + s(13), y - s(12), x + s(38), y + s(54)),
            fill=shadow,
        )
        draw.ellipse(
            (x - s(25), y + s(1), x + s(13), y + s(54)),
            fill=(190, 166, 123),
        )
        for plate in range(5):
            plate_y = y + s(10 + plate * 9)
            draw.arc(
                (x - s(23), plate_y - s(5), x + s(15), plate_y + s(7)),
                5,
                175,
                fill=(135, 113, 91),
                width=max(1, s(2)),
            )

        # Small overlapping scales catch the cave light along the shoulder.
        for row in range(4):
            for col in range(3):
                scale_x = x + s(19 + col * 7 + (row % 2) * 3)
                scale_y = y + s(2 + row * 9)
                draw.arc(
                    (scale_x - s(4), scale_y - s(3), scale_x + s(4), scale_y + s(4)),
                    195,
                    345,
                    fill=highlight,
                    width=max(1, s(2)),
                )

        # Neck and head overlap the chest naturally.
        draw.ellipse(
            (x - s(29), y - s(44), x + s(26), y - s(3)),
            fill=shadow,
            outline=highlight,
            width=max(1, s(2)),
        )
        draw.ellipse(
            (x - s(37), y - s(70), x + s(37), y),
            fill=body_color,
            outline=highlight,
            width=max(1, s(2)),
        )
        draw.ellipse(
            (x + s(12), y - s(65), x + s(34), y - s(15)),
            fill=shadow,
        )
        draw.ellipse(
            (x - s(32), y - s(25), x + s(25), y - s(1)),
            fill=highlight,
        )

        # Horns and short back spines add a more recognizable silhouette.
        for side in (-1, 1):
            horn = [
                (x + side * s(24), y - s(58)),
                (x + side * s(18), y - s(88)),
                (x + side * s(7), y - s(57)),
            ]
            draw.polygon(horn, fill=(221, 190, 128), outline=(255, 228, 174))
            draw.line((horn[0], horn[1]), fill=(255, 242, 205), width=max(1, s(2)))
        for i in range(4):
            spine_x = x - s(12 + i * 8)
            spine_y = y - s(12 - i * 4)
            draw.polygon(
                [(spine_x - s(4), spine_y), (spine_x, spine_y - s(11)),
                 (spine_x + s(5), spine_y + s(2))],
                fill=(221, 164, 102),
            )

        # Eye sockets, amber irises, pupils, and a brief natural blink.
        eye_color = (255, 211, 94) if state.mood_name != "sleepy" else (195, 176, 119)
        eye_y = y - s(39)
        sleeping = state.mood_name == "sleepy"
        periodic_blink = self.blink_enabled and self._is_periodic_blink(frame)
        blink = (sleeping or periodic_blink) and not scared
        for eye_x in (x - s(14), x + s(14)):
            if scared:
                # Big wide frightened eyes: large whites, small pupils.
                draw.ellipse(
                    (eye_x - s(12), eye_y - s(9), eye_x + s(12), eye_y + s(16)),
                    fill=(245, 245, 235),
                    outline=(31, 39, 40),
                    width=max(1, s(2)),
                )
                draw.ellipse(
                    (eye_x - s(4), eye_y - s(1), eye_x + s(4), eye_y + s(8)),
                    fill=(32, 30, 28),
                )
                draw.ellipse(
                    (eye_x - s(3), eye_y, eye_x - s(1), eye_y + s(2)),
                    fill=(255, 255, 255),
                )
                continue
            if blink:
                draw.arc(
                    (eye_x - s(7), eye_y + s(1), eye_x + s(7), eye_y + s(12)),
                    15,
                    165,
                    fill=shadow,
                    width=max(2, s(3)),
                )
                continue
            draw.ellipse(
                (eye_x - s(7), eye_y - s(2), eye_x + s(7), eye_y + s(12)),
                fill=(31, 39, 40),
            )
            draw.ellipse(
                (eye_x - s(5), eye_y, eye_x + s(5), eye_y + s(10)),
                fill=eye_color,
            )
            draw.ellipse(
                (eye_x - s(2), eye_y + s(1), eye_x + s(2), eye_y + s(10)),
                fill=(32, 30, 28),
            )
            draw.ellipse(
                (eye_x - s(2), eye_y + s(1), eye_x, eye_y + s(3)),
                fill=(255, 255, 230),
            )

        # Muzzle, nostrils, and expression.
        draw.ellipse(
            (x - s(19), y - s(20), x + s(19), y - s(3)),
            fill=highlight,
        )
        for side in (-1, 1):
            nostril_x = x + side * s(9)
            draw.ellipse(
                (nostril_x - s(2), y - s(16), nostril_x + s(2), y - s(13)),
                fill=shadow,
            )
        mouth_y = y - s(15)
        if reaction == "tantrum":
            draw.arc(
                (x - s(12), mouth_y + s(3), x + s(12), mouth_y + s(12)),
                190,
                350,
                fill=(30, 30, 45),
                width=max(1, s(2)),
            )
        elif scared:
            draw.ellipse(
                (x - s(7), mouth_y, x + s(7), mouth_y + s(11)),
                fill=(30, 30, 45),
            )
        elif state.mood_name == "grumpy":
            draw.line(
                (x - s(12), mouth_y + s(3), x + s(12), mouth_y - s(2)),
                fill=(30, 30, 45),
                width=max(1, s(2)),
            )
        else:
            draw.arc(
                (x - s(12), mouth_y - s(1), x + s(12), mouth_y + s(10)),
                5,
                170,
                fill=(30, 30, 45),
                width=max(1, s(2)),
            )

        # Walking feet step in front of the body so each stride is visible.
        walking = bool(walk and walk.get("walking"))
        squash = int(walk.get("squash", 0)) if walk else 0
        if walking or squash:
            facing = walk.get("facing", 1) if walk else 1
            swing_value = float(walk.get("swing", 0.0)) if walk else 0.0
            lift_value = float(walk.get("lift", 0.0)) if walk else 0.0
            for side, phase_sign in ((-1, 1), (1, -1)):
                stride = swing_value * phase_sign * facing
                lifted = lift_value if stride > 0 else 0.0
                foot_x = x + side * s(30) + int(round(stride * s(22)))
                foot_top = y + s(48) + squash - int(round(lifted * s(12)))
                foot_bottom = y + s(72) - int(round(lifted * s(12)))
                draw.ellipse(
                    (foot_x - s(16), foot_top, foot_x + s(16), foot_bottom),
                    fill=body_color,
                    outline=highlight,
                    width=max(1, s(2)),
                )
                toe_y = foot_bottom - s(4)
                draw.line(
                    (foot_x - s(8), toe_y, foot_x + s(10), toe_y + s(1)),
                    fill=(235, 207, 157),
                    width=max(2, s(3)),
                )

        # Forearms sit over the chest and finish in pale claws.
        for side in (-1, 1):
            arm_x = x + side * s(29)
            draw.line(
                (arm_x, y + s(15), arm_x - side * s(4), y + s(43)),
                fill=shadow,
                width=max(5, s(12)),
            )
            draw.line(
                (arm_x - side * s(4), y + s(43), arm_x + side * s(4), y + s(45)),
                fill=(235, 207, 157),
                width=max(2, s(4)),
            )

        if state.stage == "adult" and self._layout_scale < 1.0:
            caption = "Ancient flame awakens"
            draw.text(
                (x - self._text_width(draw, caption) // 2, y + s(76)),
                caption,
                font=self._font,
                fill=(255, 170, 70),
            )
        elif state.stage == "adult":
            draw.text(
                (x - s(45), y + s(82)),
                "Ancient flame awakens",
                font=self._font,
                fill=(255, 170, 70),
            )
