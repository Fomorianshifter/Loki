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
        self._font = ImageFont.load_default()

    def render(self, state: DragonState, frame: int = 0, alert=None) -> Image.Image:
        """Return one ``RGB`` Pillow image for the current dragon state.

        :param state: Current dragon stats to visualise.
        :param frame: Animation frame counter; increment each call to animate.
        :return: A Pillow ``Image`` in ``"RGB"`` mode (3 bytes/pixel).
        """
        active = self._active_background()
        img = Image.new("RGB", (self.width, self.height), _BACKGROUND_BASE[active])
        draw = ImageDraw.Draw(img)

        self._draw_background(draw, frame, active)
        if active in {"noon", "morning"}:
            img = self._draw_status_backdrop(img)
            draw = ImageDraw.Draw(img)
        self._draw_status(draw, state)

        scared = bool(alert)
        bob = int(math.sin(frame / 8.0) * 2)
        cx = self.width // 2
        cy = self.height // 2 + 35 + bob
        if scared:
            # Pace back and forth while the Krawl trap alert is showing.
            pace = math.sin(frame / 5.0)
            cx += int(pace * min(70, self.width * 0.16))
            cy += int(abs(math.sin(frame / 2.5)) * 3)

        if state.stage == "egg":
            self._draw_egg(draw, cx, cy, state, frame, scared=scared)
        else:
            self._draw_dragon(draw, cx, cy, state, frame, scared=scared)

        if scared:
            self._draw_alert_banner(draw, alert)

        return img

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
    ) -> None:
        scale_map = {"hatchling": 0.65, "juvenile": 0.90, "adult": 1.20}
        scale = scale_map.get(state.stage, 1.0)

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
        if scared:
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

        if state.stage == "adult":
            draw.text(
                (x - s(45), y + s(82)),
                "Ancient flame awakens",
                font=self._font,
                fill=(255, 170, 70),
            )
