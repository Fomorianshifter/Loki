"""Scene themes for Loki's shared screen.

Each theme paints a complete 480x320 cartoon backdrop with a companion
character and a landmark, so the dragon (or anything else composited on top)
lives in a finished scene instead of a black frame. Everything is drawn with
Pillow primitives - no image assets to ship.

Every theme has a **companion** (the pet figure that lives in the scene):
Ember the cave bat (lair), Mick (mick_and_rorty), Fenn (quest_land), Volt
the neon-grid robot (cyber), Cosmo the saucer alien (space) and Hoot the owl
(forest). `THEME_COMPANIONS` / `theme_companion()` publish where each one
stands — anchor + bounding box in the 480x320 design space — so nameplates,
status bubbles and tap targets can line up with the art.

The art is deliberately layered for the real 480x320 Loki screen: the dragon
occupies the middle, the HUD the top-left, the chip dock the top-right, the
FEED/PLAY buttons the bottom-left and the page strip / status bar the bottom
edge. Key characters sit in the left and right stage zones so they stay
visible next to the dragon, and nothing important lives in the bottom-right
band where the companion nameplate is drawn over the caption.

Adding a theme takes one painter function and one `@_theme(...)` line::

    @_theme("my_scene", label="My Scene", palette=Palette(...), aliases=("mine",))
    def _paint_my_scene(c: Canvas) -> None:
        _sky(c)
        _caption(c, "MY SCENE")

Used by plugins/themes.py and the CLI::

    from themes import THEMES, normalize_theme, render_theme, resolve_theme

    img = render_theme("mick_and_rorty", 480, 320, frame=0)

`frame` advances the idle animations (breathing, blinking, portal swirl,
fire flicker, drifting clouds, twinkling stars) and `seed` shifts the
deterministic scatter (stars, particles) without changing the layout: the
same name, size, frame and seed always paint the same bytes, identically on
the Pi's Pillow 11.1 and the desktop's Pillow 13.0 (shapes avoid vertices
that rasterize differently between releases). Painting always happens in the
480x320 design space and is resized only when another size is requested.
Every frame starts from a fresh canvas and repaints the whole scene, so no
pixels leak between frames.

The frame counter ticks with the main loop (~60 Hz), so animation periods
are written in frames: `_FPS` frames make one second.
"""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError as exc:  # pragma: no cover
    raise ImportError("Pillow is required for themes. sudo apt install -y python3-pil") from exc

logger = logging.getLogger("loki.themes")

RGB = tuple[int, int, int]

SCENE_W, SCENE_H = 480, 320
DEFAULT_THEME = "lair"
DEFAULT_STATE_PATH = "~/.local/share/loki/theme.txt"

# Sentinel fill for a blank design-space canvas. Tests assert no theme leaves
# any of it behind: every painter must cover the whole frame.
UNPAINTED: RGB = (1, 2, 3)

_RESAMPLE = getattr(Image, "Resampling", Image).LANCZOS

TAU = math.pi * 2.0
# The theme frame counter ticks with the main loop (~60 Hz): one second.
_FPS = 60.0


@dataclass(frozen=True)
class Palette:
    """Colour roles every theme shares, so all scenes sit in one family."""

    sky_top: RGB
    sky_bottom: RGB
    ground: RGB
    accent: RGB
    accent_2: RGB
    ink: RGB
    light: RGB


@dataclass
class Canvas:
    """One frame being painted in the 480x320 design space."""

    image: Image.Image
    draw: ImageDraw.ImageDraw
    frame: int
    seed: int
    palette: Palette


@dataclass(frozen=True)
class Theme:
    name: str
    label: str
    palette: Palette
    painter: Callable[[Canvas], None]
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class CompanionSpot:
    """Where a theme's pet companion lives in the 480x320 design space."""

    id: str
    name: str
    title: str
    kind: str
    anchor: tuple[int, int]
    box: tuple[int, int, int, int]


_REGISTRY: dict[str, Theme] = {}
_ALIASES: dict[str, str] = {}


def _normalize_key(value: str) -> str:
    return str(value).strip().lower().replace(" ", "_").replace("-", "_")


def _theme(name: str, *, label: str, palette: Palette, aliases: tuple[str, ...] = ()):
    """Register a painter as a theme: one function plus this line is the whole add."""
    def register(painter: Callable[[Canvas], None]) -> Callable[[Canvas], None]:
        if name in _REGISTRY:
            raise ValueError(f"theme already registered: {name}")
        _REGISTRY[name] = Theme(name, label, palette, painter, tuple(aliases))
        for alias in aliases:
            key = _normalize_key(alias)
            if key and key != name:
                _ALIASES.setdefault(key, name)
        return painter

    return register


# Idle-motion helpers

def _wave(frame: float, period: float, phase: float = 0.0) -> float:
    """Sine in [-1, 1]; `period` is in frames (60 frames = 1 second)."""
    if period <= 0:
        return 0.0
    return math.sin(TAU * (frame / period) + phase)


def _bob(frame: float, period: float, amp: float = 1.0, phase: float = 0.0) -> int:
    """Whole-pixel bob from a sine wave (deterministic, wraps cleanly)."""
    return int(round(_wave(frame, period, phase) * amp))


def _pulse(frame: float, period: float, phase: float = 0.0) -> float:
    """0..1 pulse: 0 at the trough, 1 at the crest."""
    return 0.5 + 0.5 * _wave(frame, period, phase)


def _blink(frame: int, period: int = 170, offset: int = 0, length: int = 6) -> bool:
    """True while a blink closes the eyes (`length` frames every `period`)."""
    if period <= 0 or length <= 0:
        return False
    return ((int(frame) + int(offset)) % int(period)) < int(length)


def _scatter(i: int, salt: int = 0) -> float:
    """Deterministic pseudo-random 0..1 value from an index (no RNG state)."""
    x = (int(i) * 2654435761 + int(salt) * 40503 + 0x9E3779B9) & 0xFFFFFFFF
    x ^= x >> 15
    x = (x * 2246822519) & 0xFFFFFFFF
    x ^= x >> 13
    return (x & 0xFFFFFF) / float(0xFFFFFF)


# Shared colour and drawing helpers

def _mix(a: RGB, b: RGB, t: float) -> RGB:
    """Blend colour a toward b by t (0..1)."""
    t = max(0.0, min(1.0, t))
    return (
        int(round(a[0] + (b[0] - a[0]) * t)),
        int(round(a[1] + (b[1] - a[1]) * t)),
        int(round(a[2] + (b[2] - a[2]) * t)),
    )


def _shade(color: RGB, factor: float) -> RGB:
    """Darken (factor < 1) or lighten (factor > 1) a colour."""
    if factor <= 1.0:
        return _mix(color, (0, 0, 0), 1.0 - factor)
    return _mix(color, (255, 255, 255), factor - 1.0)


def _gradient_at(top: RGB, bottom: RGB, mid: RGB | None, y: float) -> RGB:
    mid = _mix(top, bottom, 0.5) if mid is None else mid
    t = max(0.0, min(1.0, y / (SCENE_H - 1)))
    if t < 0.5:
        return _mix(top, mid, t * 2.0)
    return _mix(mid, bottom, (t - 0.5) * 2.0)


def _vgradient(draw: ImageDraw.ImageDraw, top: RGB, bottom: RGB, mid: RGB | None = None) -> None:
    """Fill the whole design canvas with a vertical three-stop gradient."""
    for y in range(0, SCENE_H, 2):
        draw.rectangle((0, y, SCENE_W, y + 2), fill=_gradient_at(top, bottom, mid, y))


def _sky(c: Canvas, mid: RGB | None = None) -> None:
    _vgradient(c.draw, c.palette.sky_top, c.palette.sky_bottom, mid)


def _sky_color(p: Palette, y: float, mid: RGB | None = None) -> RGB:
    """Sky colour at row y, so halos blend into the gradient with no hard rings."""
    return _gradient_at(p.sky_top, p.sky_bottom, mid, y)


def _radial_glow(draw: ImageDraw.ImageDraw, cx: float, cy: float, rx: float, ry: float,
                 inner: RGB, outer: RGB, steps: int = 5) -> None:
    """Approximate a soft glow with stacked, blended ellipses."""
    for step in range(steps, 0, -1):
        t = step / steps
        draw.ellipse((cx - rx * t, cy - ry * t, cx + rx * t, cy + ry * t), fill=_mix(inner, outer, t))


def _ground_shadow(draw: ImageDraw.ImageDraw, cx: float, y: float, rx: float, ry: float, color: RGB) -> None:
    draw.ellipse((cx - rx, y - ry, cx + rx, y + ry), fill=color)


def _sparkle(draw: ImageDraw.ImageDraw, x: float, y: float, size: float, color: RGB) -> None:
    """Four-point star built from two thin diamonds.

    Convex diamonds rasterize identically on every Pillow version; a single
    concave star polygon differed by a pixel at its inner vertices between
    Pillow 11.1 (the Pi) and 13.0 (the desktop), so the scene hashes drifted.
    """
    k = max(1.0, size * 0.32)
    draw.polygon([(x, y - size), (x + k, y), (x, y + size), (x - k, y)], fill=color)
    draw.polygon([(x - size, y), (x, y - k), (x + size, y), (x, y + k)], fill=color)


def _starfield(c: Canvas, count: int, *, offset: int = 0, max_y: int = 240, sparkles: int = 0) -> None:
    """Star field plus optional pulsing four-point sparkles for depth."""
    p = c.palette
    draw = c.draw
    base = c.seed * 131 + offset
    bright = _mix(p.light, p.accent, 0.18)
    dim = _mix(p.sky_bottom, p.light, 0.42)
    tick = c.frame // 7
    for i in range(count):
        x = (i * 197 + base * 31 + 13) % SCENE_W
        y = (i * 83 + base * 17 + 9) % max(1, max_y)
        twinkle = (i * 3 + tick + base) % 7
        radius = 2 if i % 13 == offset % 13 else 1
        draw.ellipse((x, y, x + radius, y + radius), fill=bright if twinkle < 2 else dim)
    for j in range(max(0, sparkles)):
        sx = 26 + (j * 151 + base * 29) % (SCENE_W - 52)
        sy = 18 + (j * 67 + base * 13) % max(1, max_y - 36)
        size = 3 + ((c.frame // 9 + j * 2 + base) % 3)
        col = _mix(p.light, p.accent, 0.15 + 0.2 * (j % 2))
        _sparkle(draw, sx, sy, size, col)


@lru_cache(maxsize=8)
def _font(size: int = 13):
    try:
        return ImageFont.load_default(size=size)
    except Exception:
        try:
            return ImageFont.load_default()
        except Exception:
            return None


def _text_center(draw: ImageDraw.ImageDraw, cx: float, cy: float, text: str, font, fill: RGB) -> None:
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text((cx - tw / 2 - bbox[0], cy - th / 2 - bbox[1]), text, font=font, fill=fill)


def _caption(c: Canvas, text: str, size: int = 13) -> None:
    """Bottom-right title chip: one high-contrast pill shared by every theme.

    It sits in the band the scene overlay masks when a companion nameplate is
    shown, so the theme title and the companion nameplate never stack.
    """
    p = c.palette
    draw = c.draw
    font = _font(size)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pad_x, pad_y = 9, 5
    x1 = SCENE_W - 10
    y1 = SCENE_H - 9
    x0 = x1 - tw - pad_x * 2
    y0 = y1 - th - pad_y * 2
    draw.rounded_rectangle((x0, y0, x1, y1), radius=8, fill=p.ink,
                           outline=_mix(p.ink, p.accent, 0.65), width=1)
    draw.text((x0 + pad_x - bbox[0], y0 + pad_y - bbox[1]), text, font=font, fill=p.light)


def _cloud(draw: ImageDraw.ImageDraw, x: float, y: float, scale: float, body: RGB, shade: RGB) -> None:
    """Puffy flat-bottomed cloud; (x, y) is the left end of its base."""
    w = int(66 * scale)
    h = max(6, int(18 * scale))
    draw.rounded_rectangle((x, y - h, x + w, y), radius=h // 2, fill=body)
    draw.ellipse((x + int(12 * scale), y - int(30 * scale), x + int(40 * scale), y - 2), fill=body)
    draw.ellipse((x + int(32 * scale), y - int(24 * scale), x + int(58 * scale), y - 2), fill=body)
    draw.ellipse((x + int(20 * scale), y - int(8 * scale), x + int(46 * scale), y), fill=shade)
    draw.ellipse((x + int(15 * scale), y - int(27 * scale), x + int(31 * scale), y - int(15 * scale)),
                 fill=_mix(body, (255, 255, 255), 0.4))

# Individual themes


def _draw_ember(draw: ImageDraw.ImageDraw, p: Palette, cx: int, cy: int, frame: int, seed: int = 0) -> None:
    """Ember the Hoard Keeper: a round cave bat that hovers, flaps and blinks."""
    flap = _wave(frame, 22.0)
    cy = cy + _bob(frame, 96.0, 3.0, 0.4)
    cx = cx + _bob(frame, 210.0, 4.0, 1.1)
    fur = _mix(p.sky_bottom, p.ink, 0.42)
    fur_dark = _mix(p.ink, p.sky_bottom, 0.2)
    belly = _mix(p.accent, p.light, 0.18)
    wing = _mix(p.sky_bottom, p.accent_2, 0.42)
    bone = _mix(p.accent, p.ink, 0.35)
    # warm halo so the bat pops against the dark cave
    _radial_glow(draw, cx, cy, 46, 40, _mix(p.sky_bottom, p.accent, 0.24), _mix(p.sky_bottom, p.accent, 0.02), steps=5)
    # wings: a squashed ellipse from shoulder to tip + a bone strut
    for side in (-1, 1):
        tipx = cx + side * (34 + int(round(flap * 4)))
        tipy = cy - 4 - int(round(flap * 14))
        x0, x1 = sorted((cx + side * 6, tipx))
        draw.ellipse((x0 - 2, tipy - 6, x1 + 2, tipy + 10), fill=wing, outline=bone)
        draw.line((cx + side * 7, cy - 2, tipx - side * 2, tipy), fill=bone, width=2)
        draw.ellipse((tipx - 2, tipy - 2, tipx + 2, tipy + 2), fill=bone)
    # ears (one twitches now and then)
    twitch = 1 if ((int(frame) + int(seed)) % 143) < 8 else 0
    draw.polygon([(cx - 12, cy - 8), (cx - 15 - twitch, cy - 24), (cx - 3, cy - 13)], fill=fur)
    draw.polygon([(cx + 12, cy - 8), (cx + 15 + twitch, cy - 24), (cx + 3, cy - 13)], fill=fur)
    draw.ellipse((cx - 12, cy - 19, cx - 6, cy - 12), fill=_mix(p.accent_2, p.light, 0.25))
    draw.ellipse((cx + 6, cy - 19, cx + 12, cy - 12), fill=_mix(p.accent_2, p.light, 0.25))
    # body + belly
    draw.ellipse((cx - 14, cy - 13, cx + 14, cy + 15), fill=fur, outline=fur_dark)
    draw.ellipse((cx - 9, cy - 2, cx + 9, cy + 13), fill=belly)
    # big amber eyes that blink and glance around
    look = int(round(_wave(frame, 260.0, 0.9) * 1.5))
    closed = _blink(frame, 167, 11, 7)
    for side in (-1, 1):
        ex = cx + side * 6
        if closed:
            draw.line((ex - 4, cy - 3, ex + 4, cy - 3), fill=fur_dark, width=2)
        else:
            draw.ellipse((ex - 5, cy - 8, ex + 5, cy + 2), fill=_mix(p.light, p.accent_2, 0.25), outline=fur_dark)
            draw.ellipse((ex - 2 + look, cy - 5, ex + 2 + look, cy - 1), fill=p.ink)
            draw.ellipse((ex - 2 + look, cy - 5, ex - 1 + look, cy - 4), fill=p.light)
    # nose, fangs and tiny feet
    draw.ellipse((cx - 2, cy - 1, cx + 2, cy + 2), fill=fur_dark)
    draw.polygon([(cx - 5, cy + 4), (cx - 3, cy + 4), (cx - 4, cy + 8)], fill=p.light)
    draw.polygon([(cx + 3, cy + 4), (cx + 5, cy + 4), (cx + 4, cy + 8)], fill=p.light)
    draw.line((cx - 5, cy + 15, cx - 5, cy + 18), fill=bone, width=2)
    draw.line((cx + 5, cy + 15, cx + 5, cy + 18), fill=bone, width=2)


@_theme(
    "lair",
    label="Lair",
    palette=Palette(
        sky_top=(18, 22, 48),
        sky_bottom=(62, 34, 60),
        ground=(26, 18, 38),
        accent=(255, 170, 72),
        accent_2=(230, 96, 52),
        ink=(7, 8, 20),
        light=(255, 242, 214),
    ),
    aliases=("default", "dragon", "cave"),
)
def _paint_lair(c: Canvas) -> None:
    p = c.palette
    draw = c.draw
    f = c.frame
    _sky(c)
    # far cave depth: a softly lit chamber behind the hoard
    _radial_glow(draw, 240, 214, 244, 150, _mix(p.sky_bottom, p.accent, 0.12), p.sky_bottom, steps=7)
    # distant stalagmites (convex triangles, seed nudges the scatter)
    far = _mix(p.sky_bottom, p.ink, 0.42)
    for i, (sx, sw, sh) in enumerate([(96, 20, 62), (136, 14, 40), (332, 16, 48), (372, 24, 74), (424, 18, 52)]):
        bias = (c.seed * 5 + i * 11) % 9 - 4
        draw.polygon([(sx - sw + bias, 250), (sx + bias, 250 - sh), (sx + sw + bias, 250)], fill=far)
    # ceiling band + hanging stalactites; each tip sways a pixel or two
    draw.rectangle((0, 0, SCENE_W, 22), fill=p.ink)
    spikes = [(18, 20, 60), (52, 14, 34), (86, 22, 74), (126, 15, 44), (162, 24, 86),
              (206, 16, 52), (246, 22, 76), (286, 14, 40), (322, 22, 64), (360, 16, 92),
              (398, 24, 56), (438, 16, 70), (466, 14, 40)]
    rim = _mix(p.ink, p.sky_top, 0.62)
    for i, (sx, sw, sh) in enumerate(spikes):
        sway = int(round(_wave(f, 260.0 + i * 17.0, i * 1.3) * 1.2))
        tip = (sx + sway, 22 + sh)
        draw.polygon([(sx - sw, 0), (sx + sw, 0), tip], fill=p.ink)
        draw.line((sx - sw, 0, tip[0], tip[1]), fill=rim, width=1)
        draw.line((tip[0], tip[1] - 7, tip[0], tip[1] - 3), fill=_mix(p.ink, p.accent, 0.3), width=1)
    # side walls: stacked boulder bulges narrowing the cave
    wall_col = _mix(p.ink, p.sky_top, 0.38)
    wall_hi = _mix(wall_col, p.sky_top, 0.42)
    for ex, ey, er in ((-6, 96, 34), (-10, 156, 38), (-6, 218, 34), (-12, 272, 30)):
        draw.ellipse((ex - er, ey - er, ex + er, ey + er), fill=wall_col)
    for ex, ey, er in ((486, 104, 34), (492, 164, 40), (482, 224, 34), (490, 278, 30)):
        draw.ellipse((ex - er, ey - er, ex + er, ey + er), fill=wall_col)
    for fx, fy, fw in ((14, 132, 12), (12, 200, 10), (462, 146, 12), (466, 214, 10), (16, 252, 8)):
        draw.arc((fx - fw, fy - 9, fx + fw, fy + 9), 200, 340, fill=wall_hi, width=2)
    # warm glow from the hoard (breathes with the frame)
    pulse = _pulse(f, 150.0)
    _radial_glow(draw, 240, 250, 176 + 14 * pulse, 82, _mix(p.sky_bottom, p.accent, 0.44), p.sky_bottom, steps=9)
    # floor and cracks
    draw.rectangle((0, 258, SCENE_W, SCENE_H), fill=p.ground)
    draw.line((0, 258, SCENE_W, 258), fill=_mix(p.ground, p.accent, 0.42), width=2)
    draw.line((0, 262, SCENE_W, 262), fill=_mix(p.ground, p.ink, 0.4), width=1)
    for i in range(6):
        x = 26 + i * 80 + (c.seed * 17 + i * 29) % 22
        yy = 278 + (i % 2) * 14
        draw.line((x, yy, x + 24, yy + 2), fill=_mix(p.ground, p.ink, 0.45), width=1)
        draw.line((x + 30, yy + 6, x + 44, yy + 7), fill=_mix(p.ground, p.ink, 0.3), width=1)
    # hoard mound, stacked coins, loose coins, crystals
    draw.ellipse((142, 240, 338, 310), fill=_mix(p.ground, p.accent, 0.15))
    mound = _mix(p.ground, p.accent, 0.25)
    draw.ellipse((154, 244, 326, 302), fill=mound)
    draw.arc((164, 250, 318, 300), 200, 320, fill=_mix(mound, p.accent, 0.55), width=2)
    for i, (sx, sy) in enumerate(((196, 278), (207, 284), (284, 280), (273, 286), (240, 294))):
        n = 2 + (i + c.seed) % 2
        for k in range(n):
            yy = sy - k * 4
            top = k == n - 1
            draw.ellipse((sx - 7, yy - 3, sx + 7, yy + 3),
                         fill=_mix(p.accent, p.light if top else p.ink, 0.28 if top else 0.22),
                         outline=_mix(p.accent, p.ink, 0.45))
            if top:
                draw.line((sx - 3, yy - 1, sx + 2, yy - 1), fill=_mix(p.accent, p.light, 0.65), width=1)
    for i in range(30):
        cx = 164 + (i * 53 + c.seed * 7) % 152
        cy = 252 + (i * 31 + c.seed * 3) % 46
        if ((cx - 240) / 84.0) ** 2 + ((cy - 276) / 28.0) ** 2 <= 1:
            shine = (i + int(f) // 10) % 7 == 0
            col = p.light if shine else (p.accent if (i + int(f) // 14) % 5 else _mix(p.accent, p.ink, 0.2))
            draw.ellipse((cx - 5, cy - 3, cx + 5, cy + 3), fill=col, outline=_mix(p.accent, p.ink, 0.42))
            draw.line((cx - 2, cy - 1, cx + 2, cy - 1), fill=_mix(col, p.light, 0.6), width=1)
    # coins spilling off the mound on both sides
    for i, (px, py) in enumerate(((132, 286), (150, 274), (118, 278), (340, 284), (356, 272), (368, 284))):
        cxx = px + (c.seed * 3 + i * 7) % 5 - 2
        draw.ellipse((cxx - 5, py - 3, cxx + 5, py + 3), fill=p.accent if i % 2 else _mix(p.accent, p.light, 0.35),
                     outline=_mix(p.accent, p.ink, 0.42))
        draw.line((cxx - 2, py - 1, cxx + 2, py - 1), fill=_mix(p.accent, p.light, 0.7), width=1)
    for i, (cx, hgt, w) in enumerate([(178, 22, 8), (212, 34, 9), (250, 40, 10), (286, 30, 9), (310, 20, 7)]):
        base = 286
        tip = base - hgt
        col = p.accent_2 if i % 2 else p.accent
        draw.polygon([(cx, tip), (cx + w, tip + hgt * 0.45), (cx + w * 0.6, base),
                      (cx - w * 0.6, base), (cx - w, tip + hgt * 0.45)], fill=col)
        draw.polygon([(cx, tip), (cx - w, tip + hgt * 0.45), (cx - w * 0.45, base)],
                     fill=_mix(col, p.light, 0.42))
        draw.line((cx, tip, cx, base), fill=_mix(col, p.light, 0.6), width=1)
        glowp = _pulse(f, 110.0 + i * 23.0, i * 0.8)
        draw.ellipse((cx - 2, tip - 4, cx + 2, tip), fill=_mix(col, p.light, 0.3 + 0.5 * glowp))
    # two crystal lanterns swinging from the ceiling
    for i, (ax, length) in enumerate(((66, 56), (414, 66))):
        swing = int(round(_wave(f, 170.0 + i * 30.0, i * 1.7) * 5.0))
        lx = ax + swing
        ly = 22 + length
        chain = _mix(p.ink, p.sky_top, 0.55)
        draw.line((ax, 22, ax + swing // 2, 22 + length // 2), fill=chain, width=1)
        draw.line((ax + swing // 2, 22 + length // 2, lx, ly), fill=chain, width=1)
        lantern_col = _mix(p.accent, p.light, 0.25 + 0.2 * _pulse(f, 96.0, i * 1.1))
        _radial_glow(draw, lx, ly + 8, 30, 26, _mix(p.sky_bottom, p.accent, 0.36), _mix(p.sky_bottom, p.ink, 0.2), steps=4)
        draw.line((lx - 5, ly, lx + 5, ly), fill=chain, width=2)
        draw.rounded_rectangle((lx - 5, ly, lx + 5, ly + 14), radius=3, fill=lantern_col,
                               outline=_mix(p.accent, p.ink, 0.5))
        draw.line((lx, ly + 3, lx, ly + 11), fill=_mix(p.light, p.accent, 0.3), width=1)
        draw.line((lx - 5, ly + 14, lx + 5, ly + 14), fill=chain, width=2)
    # rising embers (two depths) + sparkles on the gold
    for i in range(22):
        rise = (i * 37 + int(f) + c.seed * 11) % 156
        x = 240 + int(math.sin(i * 1.7 + f / 52.0) * (26 + i * 3.4)) + (c.seed * 5 + i * 3) % 9 - 4
        y = 278 - rise
        size = 3 if i % 5 == 0 else 2
        col = _mix(p.accent_2, p.accent, rise / 156.0)
        if i % 3 == 0:
            col = _mix(col, p.light, 0.35)
        draw.ellipse((x, y, x + size, y + size), fill=col)
    for i, (gx, gy) in enumerate(((196, 258), (270, 264), (300, 250), (232, 246))):
        s = 2 + ((int(f) // 8 + i * 2) % 3)
        _sparkle(draw, gx + (c.seed * 3 + i * 5) % 7 - 3, gy, s, _mix(p.light, p.accent, 0.2))
    # Ember the Hoard Keeper on the left stage, a distant bat answering on the right
    _draw_ember(draw, p, 64, 162, f, c.seed)
    bx, by = 398, 150
    b = _bob(f, 44.0, 3.0, 0.6)
    wingd = 6 + (int(f) // 5) % 4
    wing_c = _mix(p.ink, p.sky_top, 0.75)
    draw.line((bx - wingd, by + b, bx, by + 2 + b, bx + wingd, by + b), fill=wing_c, width=2)
    draw.ellipse((bx - 2, by + b, bx + 2, by + 4 + b), fill=wing_c)
    _caption(c, "LOKI")


def _draw_mick(draw: ImageDraw.ImageDraw, x: int, base: int, scale: float = 1.0, frame: int = 0) -> None:
    """Mick the Lab Chief: lab coat, spiky blue hair, unibrow, live portal gadget."""
    u = scale
    base += _bob(frame, 118.0, 1.6, 0.3)
    cx = x + int(17 * u)
    skin = (246, 214, 196)
    skin_edge = (204, 166, 146)
    coat = (240, 243, 250)
    coat_edge = (168, 178, 202)
    coat_shade = (212, 220, 236)
    hair = (122, 202, 252)
    hair_hi = (176, 230, 255)
    hair_edge = (70, 132, 200)
    pants = (62, 66, 92)
    shoe = (34, 36, 52)
    rim = _mix((120, 240, 128), coat, 0.35)
    # legs + shoes
    for lx in (x + int(8 * u), x + int(20 * u)):
        draw.rectangle((lx, base - int(30 * u), lx + int(8 * u), base - int(5 * u)), fill=pants)
        draw.rounded_rectangle((lx - int(2 * u), base - int(7 * u), lx + int(10 * u), base - int(1 * u)),
                               radius=max(1, int(2 * u)), fill=shoe)
        draw.line((lx + int(1 * u), base - int(5 * u), lx + int(6 * u), base - int(5 * u)),
                  fill=_mix(shoe, (255, 255, 255), 0.25), width=1)
    # coat: body, shaded portal-side edge, lapel line, buttons, pocket + pen
    draw.rounded_rectangle((x, base - int(92 * u), x + int(34 * u), base - int(24 * u)),
                           radius=max(2, int(5 * u)), fill=coat, outline=coat_edge)
    draw.rounded_rectangle((x + int(24 * u), base - int(90 * u), x + int(32 * u), base - int(26 * u)),
                           radius=max(2, int(3 * u)), fill=coat_shade)
    draw.line((cx, base - int(88 * u), cx, base - int(28 * u)), fill=coat_edge, width=max(1, int(2 * u)))
    for by_ in (int(52 * u), int(66 * u)):
        draw.ellipse((cx - 2, base - by_ - 2, cx + 2, base - by_ + 2), fill=coat_edge)
    draw.rectangle((x + int(19 * u), base - int(70 * u), x + int(29 * u), base - int(58 * u)),
                   outline=coat_edge, fill=coat)
    draw.line((x + int(22 * u), base - int(70 * u), x + int(22 * u), base - int(77 * u)),
              fill=(90, 200, 120), width=max(1, int(2 * u)))
    draw.line((cx - int(7 * u), base - int(26 * u), cx, base - int(34 * u), cx + int(7 * u), base - int(26 * u)),
              fill=coat_edge, width=1)
    # left arm hangs; right arm lifts the portal gadget and the nozzle breathes
    draw.line((x + int(4 * u), base - int(80 * u), x - int(8 * u), base - int(54 * u)),
              fill=coat, width=max(2, int(6 * u)))
    draw.line((x - int(8 * u), base - int(54 * u), x - int(10 * u), base - int(38 * u)),
              fill=coat, width=max(2, int(5 * u)))
    draw.ellipse((x - int(15 * u), base - int(42 * u), x - int(6 * u), base - int(32 * u)),
                 fill=skin, outline=skin_edge)
    raise_ = int(round(_wave(frame, 150.0, 0.8) * 3.0))
    draw.line((x + int(30 * u), base - int(80 * u), x + int(42 * u), base - int(62 * u) + raise_),
              fill=coat, width=max(2, int(6 * u)))
    draw.line((x + int(42 * u), base - int(62 * u) + raise_, x + int(46 * u), base - int(50 * u) + raise_),
              fill=coat, width=max(2, int(5 * u)))
    hx, hy = x + int(46 * u), base - int(46 * u) + raise_
    draw.ellipse((hx - int(5 * u), hy - int(5 * u), hx + int(5 * u), hy + int(5 * u)), fill=skin, outline=skin_edge)
    gp = _pulse(frame, 70.0, 0.4)
    mx, my = hx + int(10 * u), hy - int(8 * u)
    _radial_glow(draw, mx, my, 15, 13, _mix((50, 100, 60), (120, 240, 128), 0.35 + 0.35 * gp),
                 _mix((30, 60, 44), (120, 240, 128), 0.1), steps=3)
    draw.rounded_rectangle((hx - int(2 * u), hy - int(10 * u), hx + int(12 * u), hy - int(3 * u)),
                           radius=2, fill=(70, 86, 96), outline=(40, 50, 60))
    draw.ellipse((hx + int(9 * u), hy - int(11 * u), hx + int(15 * u), hy - int(5 * u)),
                 fill=_mix((120, 240, 128), (240, 255, 240), gp))
    # head
    head_r = int(15 * u)
    top_y = base - int(92 * u)
    hy0 = top_y - head_r + int(2 * u)
    draw.ellipse((cx - head_r, hy0 - head_r, cx + head_r, hy0 + head_r), fill=skin, outline=skin_edge)
    draw.ellipse((cx + head_r - int(4 * u), hy0 - int(3 * u), cx + head_r + int(3 * u), hy0 + int(4 * u)),
                 fill=skin, outline=skin_edge)
    # hair: a fan of spiky triangles, each with a lit tip and a slow wobble
    top = hy0 - head_r
    spikes = [(-1.0, 12), (-0.72, 18), (-0.42, 15), (-0.12, 20), (0.2, 16), (0.52, 19), (0.82, 13)]
    tilt = int(round(_wave(frame, 190.0, 0.5) * 1.5))
    for i, (fx, hgt) in enumerate(spikes):
        sx = cx + int(fx * head_r)
        wob = int(round(_wave(frame, 95.0 + i * 13.0, i * 0.9) * 1.4))
        tipx, tipy = sx + wob + tilt, top + int(4 * u) - int(hgt * u)
        draw.polygon([(sx - int(5 * u), top + int(5 * u)), (sx + int(5 * u), top + int(5 * u)), (tipx, tipy)], fill=hair)
        draw.line((sx - int(3 * u), top + int(3 * u), tipx, tipy), fill=hair_edge, width=1)
        draw.ellipse((tipx - 1, tipy - 1, tipx + 1, tipy + 1), fill=hair_hi)
    # unibrow
    draw.line((cx - int(11 * u), hy0 - int(4 * u), cx + int(11 * u), hy0 - int(6 * u)),
              fill=(58, 118, 190), width=max(2, int(3 * u)))
    # eyes: glance toward the portal, blink
    closed = _blink(frame, 191, 23, 6)
    look = int(round(_wave(frame, 300.0, 1.2) * 1.6)) + 1
    for ex in (cx - int(9 * u), cx + int(2 * u)):
        if closed:
            draw.line((ex, hy0 + int(3 * u), ex + int(7 * u), hy0 + int(3 * u)), fill=(60, 70, 90), width=2)
        else:
            draw.ellipse((ex, hy0, ex + int(7 * u), hy0 + int(7 * u)), fill=(250, 250, 252), outline=(40, 44, 60))
            draw.ellipse((ex + int(2 * u) + look, hy0 + int(2 * u), ex + int(5 * u) + look, hy0 + int(5 * u)),
                         fill=(30, 32, 48))
            draw.ellipse((ex + int(2 * u) + look, hy0 + int(2 * u), ex + int(3 * u) + look, hy0 + int(3 * u)),
                         fill=(240, 248, 255))
    # nose, mouth (talks now and then), drool
    draw.line((cx + int(4 * u), hy0 + int(4 * u), cx + int(7 * u), hy0 + int(9 * u), cx + int(2 * u), hy0 + int(10 * u)),
              fill=skin_edge, width=max(1, int(1 * u)))
    talk = 1 if _pulse(frame, 260.0, 0.2) > 0.82 else 0
    draw.line((cx - int(6 * u), hy0 + int(13 * u), cx + int(5 * u), hy0 + int(13 * u) - talk),
              fill=(150, 84, 80), width=max(1, int(2 * u)))
    if _pulse(frame, 300.0, 0.4) > 0.7:
        draw.ellipse((cx - int(3 * u), hy0 + int(16 * u), cx - int(1 * u), hy0 + int(18 * u)),
                     fill=_mix((150, 220, 170), skin, 0.3))
    # green portal rim light on the side facing the portal
    draw.arc((cx - head_r, hy0 - head_r, cx + head_r, hy0 + head_r), -60, 60, fill=rim, width=2)
    draw.line((x + int(33 * u), base - int(88 * u), x + int(33 * u), base - int(30 * u)), fill=rim, width=1)


def _draw_rorty(draw: ImageDraw.ImageDraw, x: int, base: int, scale: float = 1.0, frame: int = 0) -> None:
    """Short sidekick: yellow tee, brown hair, big eyes looking up at the portal."""
    u = scale
    base += _bob(frame, 136.0, 1.2, 1.4)
    cx = x + int(15 * u)
    skin = (246, 214, 196)
    skin_edge = (204, 166, 146)
    shirt = (250, 214, 64)
    shirt_edge = (206, 168, 40)
    jeans = (56, 86, 156)
    shoe = (36, 40, 62)
    hair = (104, 68, 40)
    hair_hi = (140, 96, 58)
    for lx in (x + int(6 * u), x + int(17 * u)):
        draw.rectangle((lx, base - int(24 * u), lx + int(8 * u), base - int(4 * u)), fill=jeans)
        draw.rounded_rectangle((lx - int(1 * u), base - int(6 * u), lx + int(9 * u), base - int(1 * u)),
                               radius=max(1, int(2 * u)), fill=shoe)
    draw.rounded_rectangle((x + int(2 * u), base - int(44 * u), x + int(28 * u), base - int(20 * u)),
                           radius=max(2, int(5 * u)), fill=shirt, outline=shirt_edge)
    draw.line((x + int(8 * u), base - int(38 * u), x + int(8 * u), base - int(24 * u)), fill=shirt_edge, width=1)
    sw = int(round(_wave(frame, 170.0, 1.1) * 2.0))
    draw.line((x + int(4 * u), base - int(40 * u), x - int(4 * u), base - int(22 * u) + sw),
              fill=skin, width=max(2, int(5 * u)))
    draw.line((x + int(26 * u), base - int(40 * u), x + int(34 * u), base - int(22 * u) - sw),
              fill=skin, width=max(2, int(5 * u)))
    head_r = int(12 * u)
    hy = base - int(44 * u) - head_r + int(1 * u)
    draw.ellipse((cx - head_r, hy - head_r, cx + head_r, hy + head_r), fill=skin, outline=skin_edge)
    draw.pieslice((cx - head_r, hy - head_r, cx + head_r, hy + int(2 * u)), 180, 360, fill=hair)
    draw.polygon([(cx - head_r, hy - int(4 * u)), (cx - head_r + int(3 * u), hy - int(10 * u)),
                  (cx - int(4 * u), hy - int(6 * u))], fill=hair_hi)
    closed = _blink(frame, 211, 37, 6)
    for ex in (cx - int(8 * u), cx + int(1 * u)):
        if closed:
            draw.line((ex, hy - int(1 * u), ex + int(7 * u), hy - int(1 * u)), fill=(70, 50, 40), width=2)
        else:
            draw.ellipse((ex, hy - int(4 * u), ex + int(7 * u), hy + int(4 * u)), fill=(250, 250, 250), outline=(30, 30, 40))
            draw.ellipse((ex + int(3 * u), hy - int(3 * u), ex + int(6 * u), hy + int(1 * u)), fill=(30, 30, 40))
    draw.arc((cx - int(4 * u), hy + int(4 * u), cx + int(6 * u), hy + int(10 * u)), 20, 160, fill=(150, 84, 80), width=2)


@_theme(
    "mick_and_rorty",
    label="Mick and Rorty",
    palette=Palette(
        sky_top=(12, 26, 56),
        sky_bottom=(36, 82, 100),
        ground=(46, 40, 66),
        accent=(120, 240, 128),
        accent_2=(80, 204, 108),
        ink=(10, 14, 26),
        light=(240, 250, 240),
    ),
    aliases=("mick", "rorty", "mickrorty", "mickandrorty", "rick", "morty", "rickmorty", "rickandmorty", "rick_and_morty"),
)
def _paint_mick_and_rorty(c: Canvas) -> None:
    p = c.palette
    draw = c.draw
    f = c.frame
    _sky(c)
    _radial_glow(draw, 388, 176, 150, 110, _mix(p.sky_bottom, p.accent, 0.10), p.sky_bottom, steps=6)
    _starfield(c, 46, offset=3, max_y=236, sparkles=4)
    ground_y = 250
    draw.rectangle((0, ground_y, SCENE_W, SCENE_H), fill=p.ground)
    draw.rectangle((0, 296, SCENE_W, SCENE_H), fill=_shade(p.ground, 0.74))
    draw.line((0, ground_y, SCENE_W, ground_y), fill=_mix(p.ground, p.sky_bottom, 0.6), width=2)
    draw.line((0, 294, SCENE_W, 294), fill=_mix(p.ground, p.sky_bottom, 0.3), width=1)
    # grass tufts on the lawn (kept off the driveway and out of the boys' feet)
    for i in range(18):
        gx = (i * 71 + c.seed * 13 + 9) % SCENE_W
        gy = 258 + (i * 17) % 28
        if 112 <= gx <= 246 or 318 <= gx <= 412:
            continue
        draw.line((gx, gy, gx - 2, gy - 5), fill=_mix(p.ground, p.accent, 0.25), width=1)
        draw.line((gx + 2, gy, gx + 3, gy - 4), fill=_mix(p.ground, p.accent, 0.2), width=1)
    # driveway from the garage to the bottom edge
    draw.polygon([(118, ground_y), (178, ground_y), (238, SCENE_H), (106, SCENE_H)],
                 fill=_mix(p.ground, p.light, 0.13))
    draw.line((118, ground_y, 106, SCENE_H), fill=_mix(p.ground, p.light, 0.28), width=1)
    draw.line((178, ground_y, 238, SCENE_H), fill=_mix(p.ground, p.light, 0.28), width=1)
    # Mick's garage on the left: slatted door, window, LAB sign with LED, roof antenna
    gx0, gx1, gtop = 8, 140, 148
    wall = _mix(p.ground, p.light, 0.24)
    wall_edge = _mix(p.ground, p.light, 0.5)
    draw.rectangle((gx0, gtop, gx1, ground_y), fill=wall, outline=wall_edge, width=2)
    draw.rectangle((gx1 - 14, gtop + 2, gx1 - 2, ground_y - 1), fill=_shade(wall, 0.82))
    draw.rectangle((gx0 - 5, gtop - 9, gx1 + 5, gtop), fill=_shade(p.ground, 0.62))
    draw.line((gx0 - 5, gtop - 9, gx1 + 5, gtop - 9), fill=_mix(p.ground, p.sky_bottom, 0.55), width=1)
    for row in range(4):
        yy = gtop + 16 + row * 22
        draw.line((gx0 + 4, yy, gx1 - 16, yy), fill=_shade(wall, 0.72), width=2)
        draw.line((gx0 + 4, yy + 2, gx1 - 16, yy + 2), fill=_mix(wall, p.light, 0.4), width=1)
    draw.rounded_rectangle((gx0 + 8, gtop + 8, gx0 + 34, gtop + 30), radius=3,
                           fill=_mix(p.sky_bottom, p.accent, 0.25), outline=wall_edge)
    draw.line((gx0 + 21, gtop + 8, gx0 + 21, gtop + 30), fill=wall_edge, width=1)
    draw.line((gx0 + 8, gtop + 19, gx0 + 34, gtop + 19), fill=wall_edge, width=1)
    sign_x0, sign_x1 = gx1 - 44, gx1 - 4
    draw.rounded_rectangle((sign_x0, gtop - 28, sign_x1, gtop - 9), radius=4,
                           fill=_mix(p.ground, p.ink, 0.4), outline=p.accent_2)
    _text_center(draw, (sign_x0 + sign_x1) / 2 - 4, gtop - 18, "LAB", _font(11), p.accent)
    led_on = (int(f) // 12) % 2 == 0
    draw.ellipse((sign_x1 - 9, gtop - 22, sign_x1 - 5, gtop - 18),
                 fill=p.accent if led_on else _mix(p.accent, p.ink, 0.6))
    draw.line((gx0 + 22, gtop - 9, gx0 + 22, gtop - 44), fill=_mix(p.ground, p.light, 0.55), width=2)
    draw.line((gx0 + 14, gtop - 34, gx0 + 30, gtop - 34), fill=_mix(p.ground, p.light, 0.55), width=2)
    beacon = _pulse(f, 64.0, 0.7)
    _radial_glow(draw, gx0 + 22, gtop - 46, 10, 10, _mix(p.sky_top, p.accent_2, 0.5), p.sky_top, steps=3)
    draw.ellipse((gx0 + 19, gtop - 49, gx0 + 25, gtop - 43), fill=_mix(p.accent_2, p.light, 0.2 + 0.4 * beacon))
    # the portal on the right stage: wobbling rings, swirling arms, orbiting blobs
    pcx, pcy = 386, 178
    sky_here = _sky_color(p, pcy)
    _radial_glow(draw, pcx, pcy, 98, 90, _mix(sky_here, p.accent, 0.46), sky_here, steps=8)
    rings = [
        (64, _mix(p.accent_2, p.ink, 0.42)),
        (54, p.accent_2),
        (44, _mix(p.accent_2, p.accent, 0.55)),
        (33, p.accent),
        (21, _mix(p.accent, p.light, 0.55)),
    ]
    for i, (radius, color) in enumerate(rings):
        ox = math.sin(f / 30.0 + i * 0.9) * 2.5
        oy = math.cos(f / 30.0 + i * 0.9) * 2.0
        draw.ellipse((pcx - radius + ox, pcy - radius * 0.9 + oy, pcx + radius + ox, pcy + radius * 0.9 + oy),
                     fill=color)
    for arm in range(3):
        pts = []
        for step in range(10):
            t = step / 9.0
            radius = 10 + t * 50
            angle = arm * (TAU / 3) + t * 2.2 + f * 0.045
            pts.append((pcx + math.cos(angle) * radius, pcy + math.sin(angle) * radius * 0.88))
        draw.line(pts, fill=_mix(p.accent, p.light, 0.58), width=3, joint="curve")
    core = 12 + int(round(_pulse(f, 50.0) * 2))
    draw.ellipse((pcx - core, pcy - core + 1, pcx + core, pcy + core - 1), fill=_mix(p.accent_2, p.ink, 0.6))
    for dot in range(6):
        ang = f / 24.0 + dot * 1.1
        dx = pcx + int(math.cos(ang) * (26 + dot * 5))
        dy = pcy + int(math.sin(ang) * (22 + dot * 4))
        r = 2 + dot % 2
        draw.ellipse((dx - r, dy - r, dx + r, dy + r), fill=_mix(p.accent, p.light, 0.62))
    # portal light spilling onto the ground
    draw.ellipse((pcx - 66, ground_y - 6, pcx + 66, ground_y + 12),
                 fill=_mix(p.ground, p.accent, 0.24 + 0.06 * _pulse(f, 80.0)))
    # the boys: Mick on the left stage, Rorty in front of the portal
    _ground_shadow(draw, 76, ground_y + 6, 34, 7, _shade(p.ground, 0.6))
    _draw_mick(draw, 30, ground_y + 10, 1.24, f)
    _ground_shadow(draw, 352, ground_y + 1, 24, 5, _shade(p.ground, 0.6))
    _draw_rorty(draw, 336, ground_y, 1.22, f)
    _caption(c, "WUBBA LUBBA DUB DUB")


def _draw_hero(draw: ImageDraw.ImageDraw, x: int, base: int, scale: float = 1.0, frame: int = 0) -> None:
    """Fenn the Quest Scout: white bear hat, blue shirt, green backpack, waving."""
    u = scale
    base += _bob(frame, 124.0, 1.4, 0.2)
    skin = (246, 214, 190)
    skin_edge = (204, 166, 140)
    shirt = (64, 148, 232)
    shirt_edge = (40, 100, 174)
    hat = (248, 248, 250)
    hat_edge = (204, 210, 224)
    pack = (86, 170, 92)
    pack_edge = (54, 116, 62)
    shorts = (60, 86, 150)
    sock = (236, 240, 246)
    shoe = (70, 56, 40)
    # backpack peeks out behind the body
    draw.rounded_rectangle((x - int(8 * u), base - int(68 * u), x + int(4 * u), base - int(38 * u)),
                           radius=max(1, int(4 * u)), fill=pack, outline=pack_edge)
    draw.line((x - int(4 * u), base - int(62 * u), x - int(4 * u), base - int(44 * u)),
              fill=_mix(pack, (255, 255, 255), 0.3), width=1)
    # legs: a tiny alternating stride, socks, boots
    stride = int(round(_wave(frame, 124.0, 0.2) * 1.2))
    for i, lx in enumerate((x + int(7 * u), x + int(17 * u))):
        dx = stride if i == 0 else -stride
        draw.line((lx + dx, base - int(26 * u), lx + int(4 * u) + dx, base - int(8 * u)),
                  fill=skin, width=max(2, int(5 * u)))
        draw.rectangle((lx + int(2 * u) + dx, base - int(10 * u), lx + int(6 * u) + dx, base - int(4 * u)), fill=sock)
        draw.rounded_rectangle((lx - int(2 * u) + dx, base - int(6 * u), lx + int(10 * u) + dx, base),
                               radius=max(1, int(2 * u)), fill=shoe)
    draw.rounded_rectangle((x + int(1 * u), base - int(34 * u), x + int(23 * u), base - int(22 * u)),
                           radius=max(1, int(3 * u)), fill=shorts)
    draw.rounded_rectangle((x, base - int(62 * u), x + int(24 * u), base - int(28 * u)),
                           radius=max(2, int(5 * u)), fill=shirt, outline=shirt_edge)
    draw.line((x + int(12 * u), base - int(58 * u), x + int(12 * u), base - int(32 * u)),
              fill=_mix(shirt, (255, 255, 255), 0.25), width=1)
    # left arm hangs, right arm waves hello
    draw.line((x + int(2 * u), base - int(54 * u), x - int(6 * u), base - int(38 * u)),
              fill=skin, width=max(2, int(5 * u)))
    wave_ = _wave(frame, 70.0)
    hx = x + int(30 * u) + int(round(wave_ * 5))
    hy = base - int(72 * u) - int(round(abs(wave_) * 4))
    draw.line((x + int(22 * u), base - int(54 * u), x + int(28 * u), base - int(62 * u)),
              fill=skin, width=max(2, int(5 * u)))
    draw.line((x + int(28 * u), base - int(62 * u), hx, hy), fill=skin, width=max(2, int(5 * u)))
    draw.ellipse((hx - int(4 * u), hy - int(4 * u), hx + int(4 * u), hy + int(4 * u)), fill=skin, outline=skin_edge)
    # head
    head_r = int(13 * u)
    hcx, hcy = x + int(12 * u), base - int(64 * u) - head_r
    draw.ellipse((hcx - head_r, hcy - head_r, hcx + head_r, hcy + head_r), fill=skin, outline=skin_edge)
    # bear hat: dome, round ears (one twitches), little bear face dots
    draw.pieslice((hcx - head_r - 2, hcy - head_r - 5, hcx + head_r + 2, hcy + int(2 * u)), 180, 360, fill=hat)
    twitch = 1 if ((int(frame) + 17) % 211) < 6 else 0
    draw.ellipse((hcx - head_r - 1, hcy - head_r - 13 - twitch, hcx - head_r + 9, hcy - head_r - 3 - twitch),
                 fill=hat, outline=hat_edge)
    draw.ellipse((hcx + head_r - 9, hcy - head_r - 13, hcx + head_r + 1, hcy - head_r - 3),
                 fill=hat, outline=hat_edge)
    draw.ellipse((hcx - head_r + 1, hcy - head_r - 9 - twitch, hcx - head_r + 5, hcy - head_r - 6 - twitch),
                 fill=_mix(hat, skin, 0.4))
    draw.ellipse((hcx + head_r - 4, hcy - head_r - 9, hcx + head_r, hcy - head_r - 6),
                 fill=_mix(hat, skin, 0.4))
    draw.arc((hcx - head_r, hcy - head_r + 1, hcx + head_r, hcy + int(6 * u)), 200, 340, fill=hat_edge, width=1)
    # face: blink, smile
    closed = _blink(frame, 199, 41, 6)
    for ex in (hcx - int(7 * u), hcx + int(2 * u)):
        if closed:
            draw.line((ex, hcy + int(1 * u), ex + int(5 * u), hcy + int(1 * u)), fill=(60, 50, 50), width=2)
        else:
            draw.ellipse((ex, hcy - int(1 * u), ex + int(5 * u), hcy + int(4 * u)), fill=(30, 30, 40))
            draw.ellipse((ex + 1, hcy, ex + 2, hcy + 1), fill=(240, 248, 255))
    draw.arc((hcx - int(7 * u), hcy + int(2 * u), hcx + int(7 * u), hcy + int(10 * u)), 20, 160,
             fill=(150, 80, 70), width=2)


def _draw_dog(draw: ImageDraw.ImageDraw, x: int, base: int, scale: float = 1.0, frame: int = 0) -> None:
    """Fenn the dog: stretchy yellow buddy with a wagging tail and flopping ears."""
    u = scale
    base += _bob(frame, 72.0, 1.5, 0.9)
    body = (250, 210, 80)
    edge = (208, 156, 44)
    hi = (255, 236, 150)
    wag = int(round(_wave(frame, 26.0) * 6))
    tx, ty = x + int(44 * u), base - int(24 * u)
    draw.line((tx, ty, tx + int(13 * u), ty - int(14 * u) + wag), fill=(240, 186, 64), width=max(2, int(5 * u)))
    draw.ellipse((tx + int(11 * u), ty - int(18 * u) + wag, tx + int(17 * u), ty - int(12 * u) + wag), fill=hi)
    draw.rounded_rectangle((x, base - int(30 * u), x + int(44 * u), base - int(4 * u)),
                           radius=int(11 * u), fill=body, outline=edge)
    draw.rounded_rectangle((x + int(6 * u), base - int(27 * u), x + int(36 * u), base - int(20 * u)),
                           radius=int(3 * u), fill=hi)
    for i, lx in enumerate((x + int(6 * u), x + int(28 * u))):
        dy = 1 if (int(frame) // 18 + i) % 2 else 0
        draw.rounded_rectangle((lx, base - int(9 * u) - dy, lx + int(10 * u), base - dy),
                               radius=max(1, int(3 * u)), fill=body, outline=edge)
    hx, hy = x + int(13 * u), base - int(46 * u)
    flop = int(round(_wave(frame, 48.0, 0.6) * 2.0))
    draw.ellipse((hx - int(22 * u), hy - int(22 * u) + flop, hx - int(9 * u), hy - int(8 * u) + flop),
                 fill=(238, 190, 70), outline=edge)
    draw.ellipse((hx + int(9 * u), hy - int(22 * u) - flop, hx + int(22 * u), hy - int(8 * u) - flop),
                 fill=(238, 190, 70), outline=edge)
    draw.ellipse((hx - int(14 * u), hy - int(14 * u), hx + int(14 * u), hy + int(14 * u)), fill=body, outline=edge)
    draw.ellipse((hx - int(8 * u), hy + int(1 * u), hx + int(8 * u), hy + int(12 * u)), fill=hi)
    closed = _blink(frame, 147, 19, 6)
    for ex in (hx - int(8 * u), hx + int(2 * u)):
        if closed:
            draw.line((ex, hy - int(3 * u), ex + int(6 * u), hy - int(3 * u)), fill=(60, 50, 30), width=2)
        else:
            draw.ellipse((ex, hy - int(5 * u), ex + int(7 * u), hy + int(2 * u)), fill=(250, 250, 250), outline=(30, 30, 40))
            draw.ellipse((ex + int(2 * u), hy - int(3 * u), ex + int(5 * u), hy), fill=(20, 20, 20))
    draw.ellipse((hx - int(3 * u), hy + 1, hx + int(4 * u), hy + int(5 * u)), fill=(40, 30, 20))
    draw.arc((hx - int(11 * u), hy + int(2 * u), hx + int(11 * u), hy + int(13 * u)), 15, 165, fill=(90, 60, 30), width=2)
    if _pulse(frame, 90.0, 0.3) > 0.6:
        draw.rounded_rectangle((hx - int(2 * u), hy + int(10 * u), hx + int(3 * u), hy + int(16 * u)),
                               radius=2, fill=(240, 120, 130))


@_theme(
    "quest_land",
    label="Quest Land",
    palette=Palette(
        sky_top=(70, 156, 236),
        sky_bottom=(250, 224, 184),
        ground=(128, 214, 144),
        accent=(252, 150, 198),
        accent_2=(92, 168, 236),
        ink=(34, 30, 62),
        light=(255, 252, 242),
    ),
    aliases=("adventure", "questland", "quest_time", "questtime", "candy", "fenn", "adventure_land", "adventureland", "adventure_time", "adventuretime", "finn", "jake"),
)
def _paint_quest_land(c: Canvas) -> None:
    p = c.palette
    draw = c.draw
    f = c.frame
    mid = _mix(p.sky_top, p.sky_bottom, 0.45)
    _vgradient(draw, p.sky_top, p.sky_bottom, mid)
    # sun with a breathing halo and slow turning rays
    sun_sky = _sky_color(p, 46, mid)
    sun_pulse = _pulse(f, 150.0)
    _radial_glow(draw, 54, 44, 58 + 4 * sun_pulse, 58 + 4 * sun_pulse, _mix(p.light, sun_sky, 0.3), sun_sky, steps=7)
    draw.ellipse((30, 20, 78, 68), fill=_mix(p.light, (255, 238, 170), 0.45))
    for i in range(8):
        ang = i * (TAU / 8) + f * 0.012
        rr = 44 + 6 * ((i + int(f) // 20) % 2)
        draw.line((54 + math.cos(ang) * rr, 44 + math.sin(ang) * rr,
                   54 + math.cos(ang) * (rr + 9), 44 + math.sin(ang) * (rr + 9)),
                  fill=_mix(p.light, (255, 230, 150), 0.5), width=2)
    # clouds drifting at five different speeds, wrapping around the screen
    clouds = [(36, 62, 1.0, 14), (196, 40, 0.78, 10), (300, 84, 0.9, 18), (398, 46, 0.68, 8), (150, 108, 0.55, 22)]
    for i, (cx, cy, sc, spd) in enumerate(clouds):
        span = SCENE_W + 140
        x = (cx + int(f * spd / _FPS) + c.seed * 5 * (i % 2)) % span - 70
        _cloud(draw, x, cy, sc, p.light, _mix(p.light, p.sky_top, 0.14))
    # three flapping birds
    for i, (bx, by) in enumerate([(150, 92), (176, 78), (196, 96)]):
        bob = _bob(f, 30.0, 2.0, bx)
        wing = 4 + (i + int(f) // 5) % 4
        draw.line((bx - wing, by - 2 + bob, bx, by + bob, bx + wing, by - 2 + bob),
                  fill=_mix(p.ink, p.sky_top, 0.35), width=2)
    # rolling hills
    horizon = 212
    draw.ellipse((-150, horizon - 104, 300, SCENE_H + 130), fill=_mix(p.ground, p.light, 0.28))
    draw.ellipse((206, horizon - 84, SCENE_W + 170, SCENE_H + 150), fill=_mix(p.ground, p.ink, 0.16))
    draw.arc((-150, horizon - 104, 300, SCENE_H + 130), 200, 300, fill=_mix(p.ground, p.light, 0.5), width=2)
    ground_top = 236
    draw.rectangle((0, ground_top, SCENE_W, SCENE_H), fill=p.ground)
    draw.line((0, ground_top, SCENE_W, ground_top), fill=_mix(p.ground, p.light, 0.5), width=2)
    draw.rectangle((0, 300, SCENE_W, SCENE_H), fill=_mix(p.ground, p.ink, 0.14))
    # winding path from the bottom to the castle door
    door_x = 412
    base_y = ground_top + 2
    draw.polygon([(238, SCENE_H), (332, SCENE_H), (door_x + 15, base_y), (door_x - 17, base_y)],
                 fill=(248, 228, 190), outline=_mix(p.ground, p.ink, 0.18))
    for i in range(4):
        ty = 252 + i * 16
        tx = 300 - i * 2 + (c.seed * 5) % 7
        draw.line((tx - 10, ty, tx + 12, ty + 1), fill=_mix((248, 228, 190), p.ink, 0.15), width=1)
    # candy castle: candy-striped towers, iced roofs, flickering windows, waving flag
    wall_c = p.accent
    wall_e = _mix(p.accent, p.ink, 0.25)
    roof_c = _mix(p.accent, p.ink, 0.34)
    icing = _mix(p.light, p.accent, 0.12)
    towers = [(352, 150, 378, 204), (384, 112, 424, 196), (430, 150, 456, 204)]
    draw.rectangle((370, 170, 440, base_y), fill=wall_c, outline=wall_e, width=2)
    for tx0, ty0, tx1, ty1 in towers:
        draw.rectangle((tx0, ty0, tx1, ty1), fill=wall_c, outline=wall_e, width=2)
        draw.line((tx0 + 4, ty0 + 4, tx0 + 4, ty1 - 4), fill=_mix(wall_c, p.light, 0.4), width=1)
        midx = (tx0 + tx1) // 2
        draw.polygon([(tx0 - 6, ty0), (midx, ty0 - 22), (tx1 + 6, ty0)], fill=roof_c)
        draw.line((midx, ty0 - 22, tx0 - 6, ty0), fill=_mix(roof_c, p.light, 0.4), width=2)
        for k in range(4):
            dx = tx0 - 2 + k * ((tx1 - tx0 + 4) // 3)
            draw.ellipse((dx - 3, ty0 - 3, dx + 3, ty0 + 3), fill=icing)
    draw.line((404, 90, 404, 112), fill=_mix(p.ink, p.accent, 0.4), width=2)
    fw = int(round(_wave(f, 40.0, 0.5) * 2.0))
    draw.polygon([(404, 90), (424, 95 + fw), (404, 101)], fill=p.accent_2)
    for i, (wx, wy) in enumerate(((357, 164), (373, 164), (394, 132), (410, 132), (400, 160), (418, 160),
                                   (438, 164), (450, 164))):
        warm = _mix((255, 236, 150), p.light, 0.3 + 0.3 * _pulse(f, 130.0 + i * 17.0, i))
        draw.rounded_rectangle((wx, wy, wx + 8, wy + 11), radius=2, fill=warm, outline=_mix(p.accent, p.ink, 0.3))
    draw.rounded_rectangle((door_x - 12, ground_top - 38, door_x + 12, base_y), radius=10,
                           fill=_mix(p.accent, p.ink, 0.42))
    draw.ellipse((door_x + 3, ground_top - 14, door_x + 7, ground_top - 10), fill=_mix(p.light, p.accent, 0.2))
    # lollipop trees flanking the castle
    for lx, lc in ((340, p.accent_2), (462, p.accent)):
        draw.line((lx, ground_top - 2, lx, ground_top - 26), fill=(240, 240, 246), width=3)
        for rr, col in ((11, _mix(lc, p.light, 0.3)), (7, lc), (3, p.light)):
            draw.ellipse((lx - rr, ground_top - 26 - rr, lx + rr, ground_top - 26 + rr), fill=col)
    # swaying flowers (seed shifts them a little)
    for i, slot in enumerate((22, 44, 150, 176, 204, 268, 296, 322, 338, 468)):
        fx = slot + (c.seed * 7 + i * 11) % 9 - 4
        fy = 250 + (i * 13 + c.seed) % 34
        sway = int(round(_wave(f, 80.0 + i * 9.0, i * 0.7) * 1.2))
        draw.line((fx, fy, fx + sway, fy + 7), fill=_mix(p.ground, p.ink, 0.3), width=1)
        petal = p.accent if i % 2 else _mix(p.light, p.accent_2, 0.35)
        px, py = fx + sway, fy
        for dx, dy in ((-3, 0), (3, 0), (0, -3), (0, 3)):
            draw.ellipse((px + dx - 2, py + dy - 2, px + dx + 2, py + dy + 2), fill=petal)
        draw.ellipse((px - 1, py - 1, px + 2, py + 2), fill=(255, 226, 120))
    # fluttering butterflies
    for i, (bx, by) in enumerate(((158, 214), (282, 228), (326, 206))):
        fx_ = bx + int(round(math.sin(f / 38.0 + i * 1.9) * 16))
        fy_ = by + int(round(math.sin(f / 21.0 + i * 1.3) * 6))
        flap = 1 + (int(f) // 4 + i) % 4
        col = p.accent if i % 2 == 0 else p.accent_2
        draw.ellipse((fx_ - 2 - flap, fy_ - 2, fx_ - 1, fy_ + 2), fill=col)
        draw.ellipse((fx_ + 1, fy_ - 2, fx_ + 2 + flap, fy_ + 2), fill=col)
        draw.line((fx_, fy_ - 1, fx_, fy_ + 2), fill=_mix(p.ink, p.accent, 0.3), width=1)
    # Fenn on the left stage, Fenn on the right
    _ground_shadow(draw, 68, 262, 26, 5, _mix(p.ground, p.ink, 0.32))
    _draw_hero(draw, 34, 262, 1.22, f)
    _ground_shadow(draw, 356, 252, 30, 6, _mix(p.ground, p.ink, 0.32))
    _draw_dog(draw, 332, 250, 1.12, f)
    _caption(c, "ADVENTURE LAND")


def _draw_volt(c: Canvas, cx: int, base: int) -> None:
    """Volt the Grid Engineer: hovering neon robot-alien with a chest display."""
    p = c.palette
    draw = c.draw
    f = c.frame
    hover = _bob(f, 96.0, 4.0, 0.7)
    cy = base - 100 + hover
    body = _mix(p.sky_bottom, p.accent, 0.26)
    body_hi = _mix(p.sky_bottom, p.light, 0.2)
    rim = _mix(body, p.light, 0.45)
    dark = _mix(p.sky_bottom, p.ink, 0.55)
    # hover glow + shadow on the floor, thruster flame breathing
    glow_p = _pulse(f, 52.0, 0.4)
    _radial_glow(draw, cx, base - 4, 34 + 4 * glow_p, 10, _mix(p.ground, p.accent, 0.42),
                 _mix(p.ground, p.accent, 0.05), steps=5)
    draw.ellipse((cx - 20, base - 8, cx + 20, base - 2), fill=_mix(p.ground, p.accent, 0.22))
    thr = 5 + int(round(glow_p * 4))
    draw.polygon([(cx - 9, cy + 54), (cx + 9, cy + 54), (cx, cy + 60 + thr)],
                 fill=_mix(p.accent, p.light, 0.25 + 0.4 * glow_p))
    # floating hands that bob out of phase with the hover
    arm = _bob(f, 96.0, 3.0, 0.7 + math.pi / 2)
    for side in (-1, 1):
        ax = cx + side * 30
        ay = cy + 26 + (arm if side > 0 else -arm)
        draw.line((cx + side * 18, cy + 20, ax, ay), fill=_mix(body, p.ink, 0.2), width=4)
        draw.ellipse((ax - 7, ay - 6, ax + 7, ay + 8), fill=body_hi, outline=p.accent)
        draw.ellipse((ax - 3, ay - 2, ax + 3, ay + 4), fill=p.accent_2)
    # torso + chest display with a pulsing heartbeat trace
    draw.rounded_rectangle((cx - 20, cy + 8, cx + 20, cy + 54), radius=8, fill=body, outline=p.accent, width=2)
    draw.line((cx - 14, cy + 13, cx - 14, cy + 49), fill=rim, width=1)
    draw.rounded_rectangle((cx - 12, cy + 18, cx + 12, cy + 40), radius=3, fill=dark, outline=_mix(p.accent, p.ink, 0.4))
    b = _pulse(f, 30.0)
    zz = [(cx - 9, cy + 29), (cx - 5, cy + 29 - int(2 + b * 4)), (cx - 1, cy + 29 + int(2 + b * 3)),
          (cx + 3, cy + 29 - int(3 + b * 6)), (cx + 9, cy + 29)]
    draw.line(zz, fill=p.accent, width=2)
    for k in range(3):
        on = (int(f) // 9 + k) % 3 == 0
        draw.ellipse((cx - 12 + k * 9, cy + 44, cx - 8 + k * 9, cy + 48),
                     fill=_mix(p.accent, p.light, 0.3) if on else _mix(p.accent_2, p.ink, 0.5))
    # head: dark visor with two glowing eyes, smile, two pulsing antennae
    draw.rounded_rectangle((cx - 22, cy - 34, cx + 22, cy + 4), radius=7, fill=body_hi, outline=p.accent, width=2)
    draw.rounded_rectangle((cx - 16, cy - 26, cx + 16, cy - 4), radius=5, fill=dark, outline=_mix(p.accent, p.ink, 0.45))
    closed = _blink(f, 179, 29, 6)
    look = int(round(_wave(f, 300.0, 0.8) * 2.0))
    for k, ex in enumerate((cx - 10, cx + 2)):
        if closed:
            draw.line((ex + 1, cy - 15, ex + 6, cy - 15), fill=p.accent, width=2)
        else:
            eye_col = p.accent if k == 0 else p.accent_2
            # 8x11 rounded rect: an odd 9-wide one rasterizes differently on Pillow 11.1 vs 13.0
            draw.rounded_rectangle((ex, cy - 20, ex + 7, cy - 10), radius=3, fill=eye_col)
            draw.rounded_rectangle((ex + 2 + look, cy - 19, ex + 5 + look, cy - 16), radius=1, fill=p.light)
    draw.arc((cx - 8, cy - 10, cx + 8, cy - 1), 20, 160, fill=p.accent, width=1)
    for k, sx in enumerate((cx - 10, cx + 10)):
        bulb = _pulse(f, 44.0, k * 1.6)
        tx, ty = sx + (k * 2 - 1) * 4, cy - 48
        draw.line((sx, cy - 34, tx, ty), fill=p.accent, width=2)
        sky_here = _sky_color(p, ty)
        _radial_glow(draw, tx, ty, 9 + 2 * bulb, 9 + 2 * bulb, _mix(sky_here, p.accent_2, 0.35 * bulb + 0.15),
                     sky_here, steps=3)
        draw.ellipse((tx - 3, ty - 3, tx + 3, ty + 3), fill=_mix(p.accent_2, p.light, 0.2 + 0.4 * bulb))
    # side ear discs
    draw.ellipse((cx - 27, cy - 20, cx - 19, cy - 12), fill=body, outline=p.accent_2)
    draw.ellipse((cx + 19, cy - 20, cx + 27, cy - 12), fill=body, outline=p.accent_2)
    # floating pixel sparks
    for k in range(4):
        ang = f / 40.0 + k * 1.6
        sx = cx + int(math.cos(ang) * (34 + k * 4))
        sy = cy + 10 + int(math.sin(ang * 1.3) * 22)
        sz = 1 + (int(f) // 10 + k) % 2
        draw.rectangle((sx, sy, sx + sz, sy + sz), fill=_mix(p.accent if k % 2 else p.accent_2, p.light, 0.3))


@_theme(
    "cyber",
    label="Cyber",
    palette=Palette(
        sky_top=(16, 6, 44),
        sky_bottom=(92, 22, 112),
        ground=(14, 6, 34),
        accent=(96, 236, 255),
        accent_2=(255, 84, 196),
        ink=(8, 4, 24),
        light=(240, 248, 255),
    ),
    aliases=("synthwave", "neon", "cyberpunk"),
)
def _paint_cyber(c: Canvas) -> None:
    p = c.palette
    draw = c.draw
    f = c.frame
    _sky(c)
    _starfield(c, 30, offset=7, max_y=150, sparkles=2)
    horizon = 196
    # striped neon sun on the right stage (the cut bands drift slowly)
    sun_cx, sun_cy, sun_r = 318, 168, 72
    glow_c = _sky_color(p, sun_cy)
    _radial_glow(draw, sun_cx, sun_cy, 118, 104, _mix(glow_c, p.accent_2, 0.32), glow_c, steps=7)
    drift = int(f // 6)
    for y in range(sun_cy - sun_r, sun_cy + sun_r, 4):
        t = (y - (sun_cy - sun_r)) / (2.0 * sun_r)
        if y > sun_cy - 10 and (y - sun_cy + drift) % 18 < 5:
            continue
        half = math.sqrt(max(0.0, sun_r * sun_r - (y - sun_cy) ** 2))
        col = _mix((255, 214, 120), p.accent_2, min(1.0, t * 1.15))
        draw.rectangle((int(sun_cx - half), y, int(sun_cx + half), y + 3), fill=col)
    # far skyline silhouettes
    for bx, bw, bh in [(24, 34, 52), (140, 30, 44), (228, 38, 58), (288, 28, 40), (438, 36, 66)]:
        draw.rectangle((bx, horizon - bh, bx + bw, horizon), fill=_mix(p.sky_bottom, p.ink, 0.58))
    # front skyline: lit windows flicker now and then, roof edges catch the neon
    buildings = [(6, 46, 78), (58, 36, 118), (100, 52, 64), (158, 30, 140), (194, 44, 92),
                 (244, 34, 116), (284, 46, 70), (336, 38, 86), (382, 40, 60), (430, 44, 112)]
    wall = _mix(p.sky_bottom, p.ink, 0.74)
    tick = int(f) // 7
    for i, (bx, bw, bh) in enumerate(buildings):
        top = horizon - bh
        draw.rectangle((bx, top, bx + bw, horizon), fill=wall)
        draw.line((bx, top, bx + bw, top), fill=_mix(wall, p.accent, 0.5), width=1)
        draw.line((bx, top, bx, horizon), fill=_mix(wall, p.accent, 0.18), width=1)
        for wy in range(top + 8, horizon - 8, 14):
            for wx in range(bx + 6, bx + bw - 6, 11):
                lit = (wx // 11 + wy // 14 * 3 + i * 5) % 4
                if lit == 0:
                    col = _mix(wall, p.accent, 0.85)
                elif lit == 1:
                    col = _mix(wall, p.accent_2, 0.85)
                elif lit == 2:
                    continue
                else:
                    col = _mix(wall, p.ink, 0.25)
                if lit in (0, 1) and ((wx * 7 + wy * 13 + i * 11 + tick) % 23 == 0):
                    col = _mix(wall, p.ink, 0.25)
                draw.rectangle((wx, wy, wx + 4, wy + 6), fill=col)
    # neon strips + a flickering billboard + roof beacon
    neon_pulse = _pulse(f, 46.0)
    draw.rounded_rectangle((160, 64, 166, 104), radius=3, fill=_mix(wall, p.accent, 0.35 + 0.55 * neon_pulse))
    draw.rounded_rectangle((252, 116, 276, 134), radius=2,
                           fill=_mix(p.ink, p.accent_2, 0.35 + 0.5 * _pulse(f, 64.0, 1.3)),
                           outline=_mix(p.ink, p.accent_2, 0.8))
    for k in range(3):
        draw.line((255, 121 + k * 4, 273 - k * 4, 121 + k * 4), fill=_mix(p.light, p.accent_2, 0.35), width=1)
    draw.line((173, horizon - 140, 173, horizon - 158), fill=p.accent_2, width=2)
    beacon = _pulse(f, 50.0, 0.2)
    draw.ellipse((170, horizon - 162, 176, horizon - 156), fill=_mix(p.accent_2, p.light, 0.25 + 0.4 * beacon))
    # neon grid floor scrolls toward the viewer
    draw.rectangle((0, horizon, SCENE_W, SCENE_H), fill=p.ground)
    for i in range(1, 11):
        yy = horizon + int((SCENE_H - horizon) * (i / 10.0) ** 1.8)
        draw.line((0, yy, SCENE_W, yy), fill=_mix(p.ground, p.accent_2, 0.72), width=1)
    shift = (int(f) // 2) % 36
    for i in range(-10, 22):
        x_top = SCENE_W // 2 + i * 28 + (shift - 18)
        x_bot = SCENE_W // 2 + (i * 28 + (shift - 18)) * 4
        draw.line((x_top, horizon, x_bot, SCENE_H), fill=_mix(p.ground, p.accent, 0.62), width=1)
    draw.line((0, horizon, SCENE_W, horizon), fill=p.accent_2, width=3)
    draw.line((0, horizon + 2, SCENE_W, horizon + 2), fill=_mix(p.ground, p.accent_2, 0.35), width=1)
    _draw_volt(c, 66, 252)
    _caption(c, "NEON GRID")


def _draw_cosmo(c: Canvas, acx: int, acy: int) -> None:
    """Cosmo the Sky Scout: saucer, scanning beam and a waving green alien."""
    p = c.palette
    draw = c.draw
    f = c.frame
    bob = _bob(f, 104.0, 4.0, 0.3)
    # tractor beam: nested trapezoids + drifting scan bands + a pool on the ground
    beam_top = acy + 22 + bob
    beam_bot = 292
    for i in range(3):
        spread = 14 + i * 13
        col = _mix(_sky_color(p, acy + 30), p.accent_2, 0.16 + i * 0.07)
        draw.polygon([(acx - 16 - i * 2, beam_top), (acx + 16 + i * 2, beam_top),
                      (acx + spread + 24, beam_bot), (acx - spread - 24, beam_bot)], fill=col)
    for k in range(4):
        yy = beam_top + 6 + ((int(f) + k * 24) % max(1, beam_bot - beam_top - 10))
        spread_k = int(16 + (yy - beam_top) * 0.55)
        draw.line((acx - spread_k, yy, acx + spread_k, yy), fill=_mix(_sky_color(p, yy), p.accent_2, 0.45), width=1)
    _radial_glow(draw, acx, beam_bot, 48, 12, _mix(p.ground, p.accent_2, 0.42), _mix(p.ground, p.accent_2, 0.12), steps=4)
    # saucer body + lit rim + running lights
    draw.ellipse((acx - 56, acy + 2 + bob, acx + 56, acy + 26 + bob),
                 fill=_mix(p.sky_bottom, p.light, 0.38), outline=_mix(p.light, p.accent, 0.35), width=1)
    draw.arc((acx - 56, acy + 2 + bob, acx + 56, acy + 26 + bob), 190, 350,
             fill=_mix(p.light, p.accent_2, 0.25), width=2)
    for i in range(5):
        lx = acx - 36 + i * 18
        lit = (int(f) // 8 + i) % 2 == 0
        draw.ellipse((lx - 3, acy + 12 + bob, lx + 3, acy + 18 + bob), fill=p.accent_2 if lit else p.accent)
    # glass dome with a highlight arc
    dome = _mix(p.accent_2, p.light, 0.62)
    draw.ellipse((acx - 27, acy - 16 + bob, acx + 27, acy + 12 + bob), fill=dome, outline=_mix(p.accent_2, p.light, 0.85))
    draw.arc((acx - 22, acy - 13 + bob, acx + 22, acy + 10 + bob), 200, 280, fill=_mix(p.light, p.accent_2, 0.1), width=2)
    # Cosmo: green head with highlight, blinking eyes, bulbed antennae, waving arm
    hy = acy - 30 + bob + _bob(f, 80.0, 1.5, 1.0)
    skin = p.accent_2
    skin_edge = _mix(skin, p.ink, 0.35)
    draw.ellipse((acx - 17, hy - 16, acx + 17, hy + 10), fill=skin, outline=skin_edge)
    draw.ellipse((acx - 11, hy - 10, acx - 1, hy - 4), fill=_mix(skin, p.light, 0.35))
    for k, sx in enumerate((acx - 7, acx + 7)):
        ex = sx + (k * 2 - 1) * 7
        bulb = _pulse(f, 54.0, k * 1.4)
        draw.line((sx, hy - 14, ex, hy - 27), fill=skin, width=2)
        draw.ellipse((ex - 3, hy - 31, ex + 3, hy - 25), fill=_mix(p.accent, p.light, 0.2 + 0.4 * bulb))
    closed = _blink(f, 163, 7, 6)
    look = int(round(_wave(f, 240.0, 0.6) * 1.5))
    for ex in (acx - 11, acx + 3):
        if closed:
            draw.line((ex, hy - 2, ex + 8, hy - 2), fill=skin_edge, width=2)
        else:
            draw.ellipse((ex, hy - 7, ex + 8, hy + 3), fill=p.ink)
            draw.ellipse((ex + 2 + look, hy - 5, ex + 5 + look, hy - 2), fill=_mix(p.light, p.accent_2, 0.2))
    draw.arc((acx - 5, hy, acx + 5, hy + 7), 20, 160, fill=skin_edge, width=2)
    wave_ = _wave(f, 64.0, 0.5)
    draw.line((acx + 14, hy + 4, acx + 24 + int(round(wave_ * 4)), hy - 2 - int(round(abs(wave_) * 4))),
              fill=skin, width=3)


@_theme(
    "space",
    label="Space",
    palette=Palette(
        sky_top=(4, 6, 26),
        sky_bottom=(28, 14, 58),
        ground=(18, 12, 40),
        accent=(255, 178, 120),
        accent_2=(132, 230, 130),
        ink=(6, 6, 20),
        light=(232, 236, 255),
    ),
    aliases=("galaxy", "alien"),
)
def _paint_space(c: Canvas) -> None:
    p = c.palette
    draw = c.draw
    f = c.frame
    _sky(c)
    # nebula wisps
    sky_a = _sky_color(p, 86)
    _radial_glow(draw, 120, 92, 176, 72, _mix(sky_a, p.accent_2, 0.12), sky_a, steps=8)
    sky_b = _sky_color(p, 236)
    _radial_glow(draw, 372, 226, 170, 72, _mix(sky_b, p.accent_2, 0.10), sky_b, steps=8)
    sky_c = _sky_color(p, 150)
    _radial_glow(draw, 398, 140, 120, 90, _mix(sky_c, p.accent, 0.12), sky_c, steps=6)
    _starfield(c, 78, offset=11, max_y=306, sparkles=5)
    # ringed planet on the right stage (band highlights shimmer)
    pcx, pcy, pr = 398, 140, 44
    ring = (pcx - 82, pcy - 20, pcx + 82, pcy + 20)
    ring_col = _mix(p.light, p.accent, 0.45)
    draw.arc(ring, 180, 360, fill=_mix(ring_col, p.sky_bottom, 0.35), width=5)
    draw.ellipse((pcx - pr, pcy - pr, pcx + pr, pcy + pr), fill=_mix(p.accent, p.ink, 0.32))
    draw.ellipse((pcx - pr + 7, pcy - pr + 4, pcx + pr - 11, pcy + pr - 13), fill=p.accent)
    draw.ellipse((pcx - pr + 16, pcy - pr + 10, pcx - 4, pcy - 10), fill=_mix(p.accent, p.light, 0.35))
    shift = int(round(_wave(f, 170.0, 0.4) * 4.0))
    for band in range(2):
        yy = pcy + 5 + band * 13
        draw.arc((pcx - pr + 6 + shift, yy - 24, pcx + pr - 6 + shift, yy + 8), 200, 340,
                 fill=_mix(p.accent, p.ink, 0.24), width=4)
    draw.arc(ring, 0, 180, fill=ring_col, width=5)
    draw.arc(ring, 200, 250, fill=_mix(ring_col, p.light, 0.5), width=2)
    # cratered moon (top-centre, between the HUD and the chip dock) with halo
    mx, my, mr = 264, 54, 25
    sky_m = _sky_color(p, my)
    _radial_glow(draw, mx, my, 42, 42, _mix(sky_m, p.light, 0.12), sky_m, steps=6)
    moon = _mix(p.light, p.accent, 0.1)
    draw.ellipse((mx - mr, my - mr, mx + mr, my + mr), fill=moon)
    draw.ellipse((mx - 2, my + 2, mx + mr - 6, my + mr - 4), fill=_mix(moon, p.sky_bottom, 0.28))
    for cx_, cy_, r in ((mx - 10, my - 8, 6), (mx + 8, my - 12, 4), (mx - 4, my + 10, 5)):
        draw.ellipse((cx_ - r, cy_ - r, cx_ + r, cy_ + r), fill=_mix(moon, p.sky_bottom, 0.22))
    # lunar surface: craters, rocks, soft horizon highlight
    ground_y = 262
    draw.rectangle((0, ground_y, SCENE_W, SCENE_H), fill=p.ground)
    draw.rectangle((0, ground_y, SCENE_W, ground_y + 6), fill=_mix(p.ground, p.light, 0.08))
    draw.line((0, ground_y, SCENE_W, ground_y), fill=_mix(p.ground, p.light, 0.3), width=2)
    for cx_, cy_, rx_, ry_ in [(176, 274, 22, 5), (222, 284, 14, 4), (318, 272, 26, 6), (404, 282, 18, 5),
                                (452, 270, 12, 3), (262, 300, 30, 6)]:
        draw.ellipse((cx_ - rx_, cy_ - ry_, cx_ + rx_, cy_ + ry_), fill=_mix(p.ground, p.ink, 0.32))
        draw.arc((cx_ - rx_, cy_ - ry_, cx_ + rx_, cy_ + ry_), 200, 340, fill=_mix(p.ground, p.light, 0.22), width=1)
    for rx_, ry_, s in [(150, 268, 4), (350, 264, 3), (432, 292, 4), (206, 296, 3)]:
        draw.polygon([(rx_ - s, ry_ + s), (rx_, ry_ - s), (rx_ + s, ry_ + s)], fill=_mix(p.ground, p.light, 0.25))
    # Cosmo's saucer hovers over the left stage
    _draw_cosmo(c, 76, 178)
    # drifting asteroids
    for i, (ax, ay, s) in enumerate([(190, 152, 7), (292, 108, 5), (326, 230, 6)]):
        dx = _bob(f, 210.0 + i * 40.0, 3.0, i * 1.3)
        dy = _bob(f, 140.0 + i * 30.0, 3.0, i * 2.1)
        draw.polygon([(ax + dx - s, ay + dy), (ax + dx - s // 2, ay + dy - s),
                      (ax + dx + s, ay + dy - s // 3), (ax + dx + s // 2, ay + dy + s)],
                     fill=_mix(p.sky_bottom, p.light, 0.35))
        draw.line((ax + dx - s // 2, ay + dy - s, ax + dx + s // 3, ay + dy - s // 4),
                  fill=_mix(p.sky_bottom, p.light, 0.6), width=1)
    # comet streaking across the middle sky
    comet_dx = math.sin(f / 70.0) * 5
    comet_dy = math.cos(f / 54.0) * 3
    draw.line((252 + comet_dx, 162 + comet_dy, 284 + comet_dx, 148 + comet_dy),
              fill=_mix(p.sky_top, p.light, 0.5), width=2)
    _sparkle(draw, 288 + comet_dx, 146 + comet_dy, 5, _mix(p.light, p.accent, 0.3))
    _caption(c, "OUT THERE")


def _draw_pine(draw: ImageDraw.ImageDraw, x: int, base: int, height: int, color: RGB) -> None:
    trunk_w = max(2, height // 22)
    draw.rectangle((x - trunk_w, base - height // 4, x + trunk_w, base), fill=(74, 52, 34))
    draw.line((x - trunk_w, base - height // 4, x - trunk_w, base), fill=(104, 76, 50), width=1)
    for tier in range(4):
        top = base - height + tier * int(height * 0.18)
        bottom = top + int(height * 0.42)
        tw = max(4, int(height * (0.40 - tier * 0.075)))
        col = _mix(color, (0, 0, 0), 0.07 * tier)
        draw.polygon([(x, top), (x + tw, bottom), (x - tw, bottom)], fill=col)
        draw.polygon([(x, top), (x - tw, bottom), (x, bottom)], fill=_mix(col, (200, 255, 210), 0.10))
        draw.line((x, top, x - tw, bottom), fill=_mix(col, (210, 255, 220), 0.22), width=1)


def _draw_owl(c: Canvas, cx: int, base: int) -> None:
    """Hoot the Night Watch: round amber-eyed owl on the branch."""
    p = c.palette
    draw = c.draw
    f = c.frame
    # branch growing out of the left pine edge
    draw.line((4, base + 20, 152, base - 2), fill=(96, 64, 40), width=7)
    draw.line((4, base + 17, 152, base - 5), fill=(132, 92, 58), width=2)
    for lx, ly in ((126, base - 4), (140, base - 2)):
        draw.ellipse((lx, ly - 6, lx + 16, ly + 2), fill=_mix(p.ground, p.accent_2, 0.25))
    cx = cx + _bob(f, 120.0, 1.2, 0.5)
    tilt = _bob(f, 180.0, 2.0, 0.3)
    body = (134, 104, 68)
    belly = (196, 166, 118)
    edge = (80, 58, 38)
    # body + belly with feather marks
    draw.ellipse((cx - 19, base - 46, cx + 19, base + 2), fill=body, outline=edge)
    draw.ellipse((cx - 12, base - 28, cx + 12, base), fill=belly)
    for k in range(3):
        yy = base - 20 + k * 7
        draw.arc((cx - 6, yy - 3, cx, yy + 3), 200, 340, fill=_mix(belly, edge, 0.45), width=1)
        draw.arc((cx, yy - 3, cx + 6, yy + 3), 200, 340, fill=_mix(belly, edge, 0.45), width=1)
    # wings flutter a little
    flutter = _bob(f, 70.0, 2.0, 0.9)
    draw.ellipse((cx - 24, base - 36 + flutter // 2, cx - 12, base - 8), fill=_mix(body, p.ink, 0.2), outline=edge)
    draw.ellipse((cx + 12, base - 36 - flutter // 2, cx + 24, base - 8), fill=_mix(body, p.ink, 0.2), outline=edge)
    # ear tufts (one twitches now and then)
    twitch = 1 if ((int(f) + 31) % 173) < 7 else 0
    draw.polygon([(cx - 16 + tilt, base - 38), (cx - 8 + tilt, base - 44), (cx - 19 + tilt, base - 55 - twitch)],
                 fill=_mix(body, p.ink, 0.22))
    draw.polygon([(cx + 16 + tilt, base - 38), (cx + 8 + tilt, base - 44), (cx + 19 + tilt, base - 55)],
                 fill=_mix(body, p.ink, 0.22))
    # facial disc + big amber eyes that glance around and blink
    hy = base - 36
    draw.ellipse((cx - 18 + tilt, hy - 16, cx + 18 + tilt, hy + 12), fill=_mix(body, p.accent, 0.16), outline=edge)
    closed = _blink(f, 157, 30, 6)
    look = int(round(_wave(f, 230.0, 0.4) * 2.0))
    for ex in (cx - 13 + tilt, cx + 1 + tilt):
        if closed:
            draw.arc((ex, hy - 9, ex + 12, hy + 3), 10, 170, fill=p.ink, width=2)
        else:
            draw.ellipse((ex, hy - 10, ex + 12, hy + 4), fill=p.accent_2, outline=edge)
            draw.ellipse((ex + 4 + look, hy - 6, ex + 8 + look, hy - 1), fill=p.ink)
            draw.ellipse((ex + 4 + look, hy - 6, ex + 5 + look, hy - 5), fill=p.light)
    draw.polygon([(cx - 4 + tilt, hy + 1), (cx + 4 + tilt, hy + 1), (cx + tilt, hy + 9)], fill=p.accent)
    for foot_x in (cx - 8, cx + 4):
        draw.line((foot_x, base + 1, foot_x, base + 6), fill=edge, width=2)
        draw.line((foot_x - 3, base + 6, foot_x + 3, base + 6), fill=edge, width=2)


@_theme(
    "forest",
    label="Forest",
    palette=Palette(
        sky_top=(16, 30, 68),
        sky_bottom=(96, 116, 118),
        ground=(16, 40, 34),
        accent=(255, 150, 56),
        accent_2=(250, 220, 110),
        ink=(8, 16, 24),
        light=(232, 246, 224),
    ),
    aliases=("woods", "nature"),
)
def _paint_forest(c: Canvas) -> None:
    p = c.palette
    draw = c.draw
    f = c.frame
    _vgradient(draw, p.sky_top, p.sky_bottom, _mix(p.sky_top, p.sky_bottom, 0.4))
    _starfield(c, 28, offset=17, max_y=150, sparkles=2)
    # moon on the right stage with halo and craters
    mx, my, mr = 414, 120, 22
    sky_m = _sky_color(p, my)
    _radial_glow(draw, mx, my, 40, 40, _mix(sky_m, p.light, 0.14), sky_m, steps=6)
    moon = _mix(p.light, p.accent_2, 0.12)
    draw.ellipse((mx - mr, my - mr, mx + mr, my + mr), fill=moon)
    for cx_, cy_, r in ((mx - 7, my - 5, 4), (mx + 6, my + 4, 3), (mx - 3, my + 10, 3)):
        draw.ellipse((cx_ - r, cy_ - r, cx_ + r, cy_ + r), fill=_mix(moon, p.sky_bottom, 0.22))
    # layered hills + drifting mist between the hills and the pines
    draw.ellipse((-140, 150, 360, 430), fill=_mix(p.sky_bottom, p.ground, 0.5))
    draw.ellipse((150, 168, 620, 440), fill=_mix(p.sky_bottom, p.ground, 0.72))
    for i in range(3):
        mx_ = (i * 190 + int(f * 0.25)) % 660 - 90
        draw.ellipse((mx_, 232 + i * 6, mx_ + 220, 252 + i * 6), fill=_mix(p.sky_bottom, p.ground, 0.42))
    ground_top = 256
    draw.rectangle((0, ground_top, SCENE_W, SCENE_H), fill=p.ground)
    draw.line((0, ground_top, SCENE_W, ground_top), fill=_mix(p.ground, p.sky_bottom, 0.4), width=2)
    # back pines, then front pines framing the sides
    for px, ph in [(196, 70), (250, 96), (300, 62), (450, 78)]:
        _draw_pine(draw, px, ground_top + 2, ph, _mix(p.ground, p.sky_bottom, 0.32))
    for px, ph in [(18, 126), (56, 150), (462, 140), (432, 110)]:
        _draw_pine(draw, px, ground_top + 5, ph, _mix(p.ground, p.sky_bottom, 0.55))
    # tent with a warm glowing opening
    tent_glow = 0.5 + 0.5 * _pulse(f, 110.0)
    draw.polygon([(322, ground_top - 46), (290, ground_top + 4), (354, ground_top + 4)], fill=_mix(p.ground, p.accent, 0.2))
    draw.line((322, ground_top - 46, 290, ground_top + 4), fill=_mix(p.ground, p.accent, 0.45), width=2)
    draw.polygon([(322, ground_top - 30), (308, ground_top + 4), (336, ground_top + 4)],
                 fill=_mix(p.accent, p.accent_2, 0.35 + 0.25 * tent_glow))
    draw.line((322, ground_top - 46, 322, ground_top - 54), fill=_mix(p.ground, p.light, 0.4), width=1)
    # campfire: warm pooled glow, stone ring, logs, layered flickering flames.
    # Kept above y~258 so the scene overlay's status bubble / nameplate panel
    # (bottom-right, y >= 251) never chops the fire.
    fx, fy = 382, 246
    pulse = _wave(f, 16.0) * 3.0
    _radial_glow(draw, fx, fy + 4, 74 + pulse, 26, _mix(p.ground, p.accent, 0.5), _mix(p.ground, p.accent, 0.02), steps=8)
    _radial_glow(draw, fx, fy - 12, 46 + pulse, 36, _mix(p.accent, p.accent_2, 0.25),
                 _mix(p.ground, p.accent, 0.34), steps=5)
    for i in range(7):
        ang = i * 0.9 + 0.4
        sx = fx + int(math.cos(ang) * 25)
        sy = fy + 8 + int(math.sin(ang) * 7)
        draw.ellipse((sx - 6, sy - 4, sx + 6, sy + 4), fill=_mix(p.sky_bottom, p.light, 0.32),
                     outline=_mix(p.sky_bottom, p.ink, 0.4))
    draw.line((fx - 20, fy + 4, fx + 18, fy - 4), fill=(104, 66, 40), width=5)
    draw.line((fx + 20, fy + 4, fx - 18, fy - 4), fill=(84, 52, 32), width=5)
    draw.line((fx - 18, fy + 2, fx + 16, fy - 5), fill=(140, 92, 56), width=1)
    sway = math.sin(f / 16.0 + 0.35) * 3.0
    sway2 = math.sin(f / 20.0 + 1.2) * 2.0
    sway3 = math.sin(f / 12.0 + 2.4) * 2.0
    # outer flame as a triangle plus its lower shoulder: the same silhouette,
    # split so Pillow 11.1 (Pi) and 13.0 (desktop) rasterize it to the same pixels
    draw.polygon([(fx - 16, fy + 2), (fx - 4 + sway, fy - 40), (fx + 16, fy + 2)], fill=p.accent)
    draw.polygon([(fx - 16, fy + 2), (fx - 12, fy - 12), (fx + 5, fy - 14), (fx + 16, fy + 2)], fill=p.accent)
    draw.polygon([(fx - 10, fy + 1), (fx - 6, fy - 12), (fx + sway2, fy - 28),
                  (fx + 6, fy - 10), (fx + 10, fy + 1)], fill=p.accent_2)
    draw.polygon([(fx - 5, fy + 1), (fx - 2, fy - 8), (fx + sway * 0.5, fy - 16),
                  (fx + 4, fy - 6), (fx + 6, fy + 1)], fill=_mix(p.accent_2, p.light, 0.7))
    draw.polygon([(fx - 3, fy), (fx + sway3 * 0.5, fy - 8), (fx + 3, fy)], fill=_mix(p.light, p.accent_2, 0.3))
    # embers, then smoke wisps curling away
    for i in range(9):
        rise = (i * 23 + int(f)) % 66
        sx = fx + int(math.sin(i * 2.1 + f / 34.0) * (8 + i))
        sy = fy - 34 - rise
        draw.ellipse((sx, sy, sx + 2, sy + 2), fill=_mix(p.accent, p.accent_2, rise / 66.0))
    for i in range(4):
        t = ((int(f) // 2 + i * 17) % 61) / 60.0
        sy = fy - 40 - int(t * 46)
        sx = fx + int(math.sin(t * 5.0 + i * 1.7) * 8) + (i * 3) % 5
        r = 3 + int(t * 5)
        draw.ellipse((sx - r, sy - r, sx + r, sy + r), fill=_mix(p.ground, p.sky_bottom, 0.35 + 0.5 * t))
    # Hoot the Night Watch on the branch
    _draw_owl(c, 72, 168)
    # fireflies drifting with glowing halos
    for i in range(7):
        fxx = 40 + i * 62 + int(math.sin(f / 48.0 + i * 1.7) * 16)
        fyy = 196 + (i % 3) * 22 + int(math.cos(f / 36.0 + i) * 8)
        glow = p.accent_2 if (int(f) // 5 + i) % 3 else _mix(p.accent_2, p.ground, 0.5)
        _radial_glow(draw, fxx, fyy, 9, 9, _mix(p.ground, p.accent_2, 0.4), _mix(p.ground, p.accent_2, 0.06), steps=3)
        draw.ellipse((fxx - 2, fyy - 2, fxx + 2, fyy + 2), fill=glow)
        draw.ellipse((fxx - 4, fyy - 4, fxx + 4, fyy + 4), outline=_mix(glow, p.ground, 0.55))
    # grass tufts (seed shifts the scatter)
    for i in range(22):
        gx = (i * 43 + c.seed * 17 + 11) % SCENE_W
        gy = ground_top + 8 + (i * 19 + c.seed) % 46
        draw.line((gx, gy, gx - 3, gy - 6), fill=_mix(p.ground, p.sky_bottom, 0.42), width=1)
        draw.line((gx + 1, gy, gx + 3, gy - 5), fill=_mix(p.ground, p.sky_bottom, 0.34), width=1)
    _caption(c, "CAMP")


# Companion spots (where each theme's pet companion stands in 480x320 space)
#
# anchor = the companion's centre (its head/chest), box = the full figure that
# nameplates, status bubbles and tap targets should keep clear of.  The ids
# and names match plugins/companions.py.

THEME_COMPANIONS: dict[str, CompanionSpot] = {
    "lair": CompanionSpot("ember", "Ember", "the Hoard Keeper", "cave bat",
                          (64, 160), (18, 112, 110, 206)),
    "mick_and_rorty": CompanionSpot("mick", "Mick", "the Lab Chief", "scientist",
                                    (74, 176), (12, 92, 116, 262)),
    "quest_land": CompanionSpot("fenn", "Fenn", "the Quest Scout", "hero",
                                    (68, 206), (22, 136, 116, 264)),
    "cyber": CompanionSpot("volt", "Volt", "the Grid Engineer", "neon-grid robot",
                           (66, 180), (28, 116, 104, 256)),
    "space": CompanionSpot("cosmo", "Cosmo", "the Sky Scout", "saucer alien",
                           (76, 162), (18, 108, 136, 292)),
    "forest": CompanionSpot("hoot", "Hoot", "the Night Watch", "owl",
                            (72, 160), (40, 108, 110, 192)),
}


def theme_companion(name: str | None) -> dict[str, object] | None:
    """Companion metadata for a theme (canonical name, id, name, title, kind, anchor, box)."""
    canonical = normalize_theme(name)
    if canonical is None:
        return None
    spot = THEME_COMPANIONS.get(canonical)
    if spot is None:
        return None
    return {
        "id": spot.id,
        "name": spot.name,
        "title": spot.title,
        "kind": spot.kind,
        "theme": canonical,
        "anchor": spot.anchor,
        "box": spot.box,
    }


# Registry lookups and rendering

THEMES: tuple[str, ...] = tuple(_REGISTRY)


def normalize_theme(name: str | None) -> str | None:
    """Return the canonical theme name for name, or None if unknown."""
    if not name:
        return None
    key = _normalize_key(name)
    if key in _REGISTRY:
        return key
    return _ALIASES.get(key)


def resolve_theme(name: str | None) -> str:
    """Return the canonical theme name for name (default: lair)."""
    return normalize_theme(name) or DEFAULT_THEME


def theme_label(name: str) -> str:
    return _REGISTRY[resolve_theme(name)].label


def theme_palette(name: str) -> Palette:
    return _REGISTRY[resolve_theme(name)].palette


def next_theme(name: str) -> str:
    """Return the theme after name in registry order, wrapping around."""
    names = tuple(_REGISTRY)
    canonical = resolve_theme(name)
    return names[(names.index(canonical) + 1) % len(names)]


def unknown_theme_message(name: object) -> str:
    """Error text with the valid choices, shared by the CLI and the plugin."""
    shown = "" if name is None else str(name)
    return f"Unknown theme: {shown}. Valid themes: {', '.join(THEMES)}. Run --list to see aliases."


def _state_file(path: str | None = None) -> Path:
    return Path(path or DEFAULT_STATE_PATH).expanduser()


def read_selected(path: str | None = None) -> str | None:
    """Read the theme saved by --set, or None when unset/unknown."""
    try:
        text = _state_file(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return normalize_theme(text)


def save_selected(name: str, path: str | None = None) -> str | None:
    """Persist name as the active theme. Returns the canonical name or None."""
    canonical = normalize_theme(name)
    if canonical is None:
        return None
    target = _state_file(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(canonical + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return canonical


def _paint_scene(theme: Theme, frame: int = 0, seed: int = 0) -> Image.Image:
    """Paint one full 480x320 scene. Raises if the painter itself fails."""
    image = Image.new("RGB", (SCENE_W, SCENE_H), UNPAINTED)
    canvas = Canvas(
        image=image,
        draw=ImageDraw.Draw(image),
        frame=int(frame),
        seed=int(seed),
        palette=theme.palette,
    )
    theme.painter(canvas)
    return image


def render_theme(name: str, width: int = 480, height: int = 320, frame: int = 0, seed: int = 0) -> Image.Image:
    """Paint one RGB frame of the named theme at the requested size."""
    width = max(1, int(width))
    height = max(1, int(height))
    theme = _REGISTRY[resolve_theme(name)]
    try:
        image = _paint_scene(theme, frame, seed)
    except Exception:
        # A broken painter should never black out the screen: keep a plain
        # palette gradient so the rest of the UI stays readable.
        logger.exception("Theme %s failed to paint; using its plain gradient", theme.name)
        image = Image.new("RGB", (SCENE_W, SCENE_H), theme.palette.sky_top)
        _vgradient(ImageDraw.Draw(image), theme.palette.sky_top, theme.palette.sky_bottom)
    if (width, height) != (SCENE_W, SCENE_H):
        image = image.resize((width, height), _RESAMPLE)
    return image


def _cli(argv: list[str] | None = None) -> int:
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        prog="python3 -m themes",
        description="List or switch Loki's screen theme.",
    )
    parser.add_argument("name", nargs="?", help="Theme to switch to (shorthand for --set).")
    parser.add_argument("--set", dest="set_name", metavar="THEME", help="Save THEME as the active theme.")
    parser.add_argument("--list", action="store_true", help="List available themes and their aliases.")
    parser.add_argument("--show", action="store_true", help="Print the active theme (saved choice, else the default).")
    parser.add_argument("--state", metavar="PATH", help=f"Selection file (default: {DEFAULT_STATE_PATH}).")
    args = parser.parse_args(argv)

    if args.list:
        active = read_selected(args.state)
        for name in THEMES:
            entry = _REGISTRY[name]
            mark = "*" if name == active else " "
            tail = f"  aliases: {', '.join(entry.aliases)}" if entry.aliases else ""
            print(f"{mark} {name:<16} {entry.label:<18}{tail}")
        return 0
    if args.show:
        print(read_selected(args.state) or DEFAULT_THEME)
        return 0
    target = args.set_name if args.set_name is not None else args.name
    if target is None:
        parser.print_help()
        return 2
    canonical = save_selected(target, args.state)
    if canonical is None:
        print(unknown_theme_message(target), file=sys.stderr)
        return 1
    print(f"Theme set to {canonical}. Restart Loki to apply it (the web UI can switch live).")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
