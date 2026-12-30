"""Scene themes for Loki's shared screen.

Each theme paints a complete 480x320 cartoon backdrop with a character or
landmark, so the dragon (or anything else composited on top) lives in a
finished scene instead of a black frame. Everything is drawn with Pillow
primitives - no image assets to ship.

Adding a theme takes one painter function and one `@_theme(...)` line::

    @_theme("my_scene", label="My Scene", palette=Palette(...), aliases=("mine",))
    def _paint_my_scene(c: Canvas) -> None:
        _sky(c)
        _caption(c, "MY SCENE")

Used by plugins/themes.py and the CLI::

    from themes import THEMES, normalize_theme, render_theme, resolve_theme

    img = render_theme("rick_and_morty", 480, 320, frame=0)

`frame` advances the animations (portal swirl, fire flicker, twinkling stars)
and `seed` shifts the deterministic scatter (stars, particles) without
changing the layout: the same name, size, frame and seed always paint the
same bytes, identically on the Pi's Pillow 11.1 and the desktop's Pillow
13.0 (shapes avoid vertices that rasterize differently between releases).
Painting always happens in the 480x320 design space and is
resized only when another size is requested. Every frame starts from a fresh
canvas and repaints the whole scene, so no pixels leak between frames.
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


def _stars(c: Canvas, count: int, *, offset: int = 0, max_y: int = 240) -> None:
    """Deterministic twinkling star field; shifts with seed, twinkles with frame."""
    p = c.palette
    draw = c.draw
    base = c.seed * 131 + offset
    bright = _mix(p.light, p.accent, 0.18)
    dim = _mix(p.sky_bottom, p.light, 0.42)
    for i in range(count):
        x = (i * 197 + base * 31 + 13) % SCENE_W
        y = (i * 83 + base * 17 + 9) % max(1, max_y)
        twinkle = (i * 3 + c.frame // 3 + base) % 7
        radius = 2 if i % 13 == offset % 13 else 1
        draw.ellipse((x, y, x + radius, y + radius), fill=bright if twinkle < 2 else dim)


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
    """Bottom-right title chip: one high-contrast pill shared by every theme."""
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


# Individual themes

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
    _sky(c)
    # jagged stalactite ceiling
    ceiling = [(0, 0), (0, 72), (26, 44), (50, 78), (80, 30), (108, 64), (142, 18),
               (204, 48), (262, 12), (326, 54), (366, 22), (404, 60), (436, 34),
               (462, 66), (SCENE_W, 52), (SCENE_W, 0)]
    draw.polygon(ceiling, fill=p.ink)
    draw.line(ceiling[1:-1], fill=_mix(p.ink, p.sky_top, 0.55), width=2)
    # side walls narrow the cave
    wall_col = _mix(p.ink, p.sky_top, 0.35)
    draw.polygon([(0, 60), (22, 96), (14, 150), (30, 196), (18, 252), (0, 270)], fill=wall_col)
    draw.polygon([(SCENE_W, 40), (SCENE_W - 24, 92), (SCENE_W - 12, 148),
                  (SCENE_W - 30, 200), (SCENE_W - 16, 250), (SCENE_W, 272)], fill=wall_col)
    # warm glow from the hoard
    pulse = 0.5 + 0.5 * math.sin(c.frame / 7.0 + c.seed)
    _radial_glow(draw, 240, 252, 190 + 10 * pulse, 86,
                 _mix(p.sky_bottom, p.accent, 0.42), p.sky_bottom, steps=9)
    # floor and cracks
    draw.rectangle((0, 262, SCENE_W, SCENE_H), fill=p.ground)
    draw.line((0, 262, SCENE_W, 262), fill=_mix(p.ground, p.accent, 0.35), width=2)
    for i in range(5):
        x = 40 + i * 96 + (c.seed * 17 + i * 29) % 24
        draw.line((x, 286 + (i % 2) * 12, x + 26, 288 + (i % 2) * 12),
                  fill=_mix(p.ground, p.ink, 0.45), width=1)
    # hoard mound with coins and crystals
    draw.ellipse((150, 240, 330, 306), fill=_mix(p.ground, p.accent, 0.22))
    for i in range(26):
        cx = 166 + (i * 53 + c.seed * 7) % 148
        cy = 252 + (i * 31) % 40
        if ((cx - 240) / 78.0) ** 2 + ((cy - 276) / 26.0) ** 2 <= 1:
            col = p.accent if (i + c.frame // 4) % 5 else p.light
            draw.ellipse((cx, cy, cx + 8, cy + 4), fill=col, outline=_mix(p.accent, p.ink, 0.4))
    for i, (cx, hgt) in enumerate([(206, 26), (232, 38), (262, 30), (286, 22)]):
        col = p.accent_2 if i % 2 else p.accent
        draw.polygon([(cx - 7, 270), (cx, 270 - hgt), (cx + 7, 270)], fill=col)
        draw.line((cx, 270 - hgt, cx, 270), fill=_mix(col, p.light, 0.55), width=1)
    # rising embers
    for i in range(18):
        rise = (i * 37 + c.frame * 2 + c.seed * 11) % 150
        x = 240 + int(math.sin(i * 1.7 + c.frame / 9.0) * (26 + i * 3.4))
        y = 276 - rise
        size = 3 if i % 5 == 0 else 2
        draw.ellipse((x, y, x + size, y + size), fill=_mix(p.accent_2, p.accent, rise / 150.0))
    # two cave bats
    wing_col = _mix(p.ink, p.sky_top, 0.75)
    for i, (bx, by) in enumerate([(152, 104), (332, 88)]):
        bob = int(math.sin(c.frame / 5.0 + i * 2.0) * 3)
        wing = 8 + (i + c.frame // 4) % 3
        draw.line((bx - wing * 2, by + bob, bx, by + 3 + bob, bx + wing * 2, by + bob),
                  fill=wing_col, width=2)
    _caption(c, "LOKI")


def _draw_rick(draw: ImageDraw.ImageDraw, x: int, base: int, scale: float = 1.0) -> None:
    """Tall mad-scientist: white lab coat, spiky blue hair, unibrow."""
    u = scale
    cx = x + int(17 * u)
    coat_top = base - int(90 * u)
    coat_bottom = base - int(22 * u)
    for lx in (x + int(8 * u), x + int(20 * u)):
        draw.rectangle((lx, base - int(28 * u), lx + int(8 * u), base - int(4 * u)), fill=(66, 70, 94))
        draw.rounded_rectangle((lx - int(2 * u), base - int(6 * u), lx + int(10 * u), base - int(1 * u)),
                               radius=max(1, int(2 * u)), fill=(38, 40, 56))
    draw.rounded_rectangle((x, coat_top, x + int(34 * u), coat_bottom), radius=max(2, int(4 * u)),
                           fill=(238, 240, 246), outline=(176, 184, 204))
    draw.line((cx, coat_top + int(2 * u), cx, coat_bottom - int(4 * u)), fill=(176, 184, 204),
              width=max(1, int(2 * u)))
    draw.line((cx, coat_top + int(6 * u), cx - int(5 * u), coat_top + int(15 * u)), fill=(176, 184, 204), width=1)
    draw.line((cx, coat_top + int(6 * u), cx + int(5 * u), coat_top + int(15 * u)), fill=(176, 184, 204), width=1)
    draw.line((x + int(3 * u), coat_top + int(10 * u), x - int(8 * u), coat_top + int(36 * u)),
              fill=(238, 240, 246), width=max(2, int(6 * u)))
    draw.line((x + int(31 * u), coat_top + int(10 * u), x + int(42 * u), coat_top + int(32 * u)),
              fill=(238, 240, 246), width=max(2, int(6 * u)))
    draw.ellipse((x - int(12 * u), coat_top + int(34 * u), x - int(4 * u), coat_top + int(42 * u)),
                 fill=(246, 214, 196))
    draw.ellipse((x + int(38 * u), coat_top + int(30 * u), x + int(46 * u), coat_top + int(38 * u)),
                 fill=(246, 214, 196))
    head_r = int(15 * u)
    hy = coat_top - head_r + int(2 * u)
    draw.ellipse((cx - head_r, hy - head_r, cx + head_r, hy + head_r),
                 fill=(246, 214, 196), outline=(206, 170, 150))
    top = hy - head_r
    spikes = [(cx - head_r, top + int(4 * u))]
    for i in range(7):
        sx = cx - head_r + int(i * head_r * 2 / 6)
        spikes.append((sx, top + int(4 * u)))
        spikes.append((sx + int(head_r / 6), top - int(12 * u)))
    spikes.append((cx + head_r, top + int(4 * u)))
    draw.polygon(spikes, fill=(120, 200, 250))
    draw.line((cx - int(11 * u), hy - int(3 * u), cx + int(11 * u), hy - int(5 * u)),
              fill=(60, 120, 190), width=max(2, int(3 * u)))
    for ex in (cx - int(8 * u), cx + int(3 * u)):
        draw.ellipse((ex, hy + int(1 * u), ex + int(5 * u), hy + int(6 * u)), fill=(30, 30, 40))
        draw.ellipse((ex + 1, hy + int(2 * u), ex + 2, hy + int(3 * u)), fill=(240, 248, 255))


def _draw_morty(draw: ImageDraw.ImageDraw, x: int, base: int, scale: float = 1.0) -> None:
    """Short sidekick: yellow tee, brown hair, blue jeans."""
    u = scale
    cx = x + int(15 * u)
    body_top = base - int(44 * u)
    for lx in (x + int(6 * u), x + int(17 * u)):
        draw.rectangle((lx, base - int(24 * u), lx + int(8 * u), base - int(4 * u)), fill=(56, 86, 156))
        draw.rounded_rectangle((lx - int(1 * u), base - int(6 * u), lx + int(9 * u), base - int(1 * u)),
                               radius=max(1, int(2 * u)), fill=(36, 40, 62))
    draw.rounded_rectangle((x + int(2 * u), body_top, x + int(28 * u), base - int(20 * u)),
                           radius=max(2, int(4 * u)), fill=(250, 214, 64), outline=(206, 168, 40))
    draw.line((x + int(6 * u), body_top + int(4 * u), x - int(4 * u), body_top + int(22 * u)),
              fill=(246, 214, 196), width=max(2, int(5 * u)))
    draw.line((x + int(24 * u), body_top + int(4 * u), x + int(34 * u), body_top + int(22 * u)),
              fill=(246, 214, 196), width=max(2, int(5 * u)))
    head_r = int(12 * u)
    hy = body_top - head_r + int(1 * u)
    draw.ellipse((cx - head_r, hy - head_r, cx + head_r, hy + head_r),
                 fill=(246, 214, 196), outline=(206, 170, 150))
    draw.pieslice((cx - head_r, hy - head_r, cx + head_r, hy + int(2 * u)), 180, 360, fill=(104, 68, 40))
    for ex in (cx - int(7 * u), cx + int(1 * u)):
        draw.ellipse((ex, hy - int(2 * u), ex + int(7 * u), hy + int(5 * u)),
                     fill=(250, 250, 250), outline=(30, 30, 40))
        draw.ellipse((ex + int(2 * u), hy, ex + int(5 * u), hy + int(4 * u)), fill=(30, 30, 40))


@_theme(
    "rick_and_morty",
    label="Rick and Morty",
    palette=Palette(
        sky_top=(12, 26, 56),
        sky_bottom=(36, 82, 100),
        ground=(46, 40, 66),
        accent=(120, 240, 128),
        accent_2=(80, 204, 108),
        ink=(10, 14, 26),
        light=(240, 250, 240),
    ),
    aliases=("rick", "rickmorty", "rickandmorty"),
)
def _paint_rick_and_morty(c: Canvas) -> None:
    p = c.palette
    draw = c.draw
    _sky(c)
    _stars(c, 42, offset=3, max_y=230)
    ground_y = 252
    draw.rectangle((0, ground_y, SCENE_W, SCENE_H), fill=p.ground)
    draw.rectangle((0, 300, SCENE_W, SCENE_H), fill=_shade(p.ground, 0.72))
    draw.line((0, ground_y, SCENE_W, ground_y), fill=_mix(p.ground, p.sky_bottom, 0.55), width=2)
    # garage door on the left: Rick's lab
    gx0, gx1, gtop = 16, 142, 154
    wall = _mix(p.ground, p.light, 0.26)
    wall_edge = _mix(p.ground, p.light, 0.46)
    draw.rectangle((gx0, gtop, gx1, ground_y), fill=wall, outline=wall_edge, width=2)
    draw.rectangle((gx0 - 5, gtop - 8, gx1 + 5, gtop), fill=_shade(p.ground, 0.6))
    for row in range(4):
        yy = gtop + 16 + row * 21
        draw.line((gx0 + 4, yy, gx1 - 4, yy), fill=_shade(wall, 0.72), width=2)
    sign_x0, sign_x1 = gx1 - 40, gx1 - 6
    draw.rounded_rectangle((sign_x0, gtop - 26, sign_x1, gtop - 8), radius=4,
                           fill=_mix(p.ground, p.ink, 0.35), outline=p.accent_2)
    _text_center(draw, (sign_x0 + sign_x1) / 2, gtop - 17, "LAB", _font(11), p.accent)
    # portal with swirling arms
    pcx, pcy = 356, 130
    sky_here = _sky_color(p, pcy)
    _radial_glow(draw, pcx, pcy, 92, 84, _mix(sky_here, p.accent, 0.42), sky_here, steps=7)
    rings = [
        (66, _mix(p.accent_2, p.ink, 0.35)),
        (54, p.accent_2),
        (42, _mix(p.accent_2, p.accent, 0.55)),
        (30, p.accent),
        (18, _mix(p.accent, p.light, 0.55)),
    ]
    for i, (radius, color) in enumerate(rings):
        ox = math.sin(c.frame / 5.0 + i * 0.9) * 2.5
        oy = math.cos(c.frame / 5.0 + i * 0.9) * 2.0
        draw.ellipse((pcx - radius + ox, pcy - radius * 0.88 + oy,
                      pcx + radius + ox, pcy + radius * 0.88 + oy), fill=color)
    for arm in range(3):
        pts = []
        for step in range(9):
            t = step / 8.0
            radius = 12 + t * 46
            angle = arm * (2 * math.pi / 3) + t * 2.1 + c.frame * 0.12
            pts.append((pcx + math.cos(angle) * radius, pcy + math.sin(angle) * radius * 0.86))
        draw.line(pts, fill=_mix(p.accent, p.light, 0.5), width=3, joint="curve")
    draw.ellipse((pcx - 12, pcy - 11, pcx + 12, pcy + 11), fill=_mix(p.accent_2, p.ink, 0.6))
    for dot in range(5):
        ang = c.frame / 4.0 + dot * 1.3
        dx = pcx + int(math.cos(ang) * 48)
        dy = pcy + int(math.sin(ang) * 42)
        draw.ellipse((dx - 2, dy - 2, dx + 2, dy + 2), fill=_mix(p.accent, p.light, 0.6))
    # the boys, grounded with soft shadows
    _ground_shadow(draw, 78, 254, 34, 7, _shade(p.ground, 0.62))
    _draw_rick(draw, 60, 254, 1.08)
    _ground_shadow(draw, 318, 254, 26, 6, _shade(p.ground, 0.62))
    _draw_morty(draw, 300, 254, 1.08)
    _caption(c, "WUBBA LUBBA DUB DUB")


def _draw_hero(draw: ImageDraw.ImageDraw, x: int, base: int, scale: float = 1.0) -> None:
    """Boy hero in a white bear hat: blue shirt, green backpack, stick legs."""
    u = scale
    top = base - int(76 * u)
    draw.line((x + int(7 * u), base - int(26 * u), x + int(4 * u), base - int(4 * u)),
              fill=(60, 86, 150), width=max(2, int(6 * u)))
    draw.line((x + int(17 * u), base - int(26 * u), x + int(21 * u), base - int(4 * u)),
              fill=(60, 86, 150), width=max(2, int(6 * u)))
    draw.rounded_rectangle((x - int(1 * u), base - int(6 * u), x + int(10 * u), base),
                           radius=max(1, int(2 * u)), fill=(70, 56, 40))
    draw.rounded_rectangle((x + int(15 * u), base - int(6 * u), x + int(26 * u), base),
                           radius=max(1, int(2 * u)), fill=(70, 56, 40))
    draw.rounded_rectangle((x - int(7 * u), top + int(10 * u), x + int(3 * u), top + int(40 * u)),
                           radius=max(1, int(3 * u)), fill=(90, 170, 90), outline=(56, 116, 62))
    draw.rounded_rectangle((x, top, x + int(24 * u), base - int(24 * u)), radius=max(2, int(5 * u)),
                           fill=(70, 150, 230), outline=(44, 106, 178))
    draw.line((x + int(2 * u), top + int(7 * u), x - int(8 * u), top + int(31 * u)),
              fill=(246, 214, 190), width=max(2, int(5 * u)))
    draw.line((x + int(22 * u), top + int(7 * u), x + int(32 * u), top + int(29 * u)),
              fill=(246, 214, 190), width=max(2, int(5 * u)))
    head_r = int(13 * u)
    hx, hy = x + int(12 * u), top - int(2 * u)
    draw.ellipse((hx - head_r, hy - head_r, hx + head_r, hy + head_r),
                 fill=(246, 214, 190), outline=(206, 170, 150))
    hat = (246, 246, 246)
    draw.pieslice((hx - head_r - 2, hy - head_r - 6, hx + head_r + 2, hy + int(2 * u)), 180, 360, fill=hat)
    draw.ellipse((hx - head_r - 1, hy - head_r - 12, hx - head_r + 9, hy - head_r - 2),
                 fill=hat, outline=(210, 214, 224))
    draw.ellipse((hx + head_r - 9, hy - head_r - 12, hx + head_r + 1, hy - head_r - 2),
                 fill=hat, outline=(210, 214, 224))
    for ex in (hx - int(7 * u), hx + int(2 * u)):
        draw.ellipse((ex, hy - int(1 * u), ex + int(5 * u), hy + int(4 * u)), fill=(30, 30, 40))
    draw.arc((hx - int(7 * u), hy + int(3 * u), hx + int(7 * u), hy + int(11 * u)),
             20, 160, fill=(150, 80, 70), width=2)


def _draw_dog(draw: ImageDraw.ImageDraw, x: int, base: int, scale: float = 1.0, frame: int = 0) -> None:
    """Stretchy yellow dog: big smiling head, dangly ears, wagging tail."""
    u = scale
    wiggle = int(math.sin(frame / 5.0) * 4 * u)
    body = (250, 210, 80)
    edge = (214, 164, 52)
    draw.rounded_rectangle((x, base - int(30 * u), x + int(44 * u), base - int(4 * u)),
                           radius=int(11 * u), fill=body, outline=edge)
    for lx in (x + int(6 * u), x + int(28 * u)):
        draw.rounded_rectangle((lx, base - int(9 * u), lx + int(10 * u), base),
                               radius=max(1, int(3 * u)), fill=body, outline=edge)
    draw.line((x + int(42 * u), base - int(22 * u), x + int(56 * u), base - int(36 * u) + wiggle),
              fill=(240, 186, 64), width=max(2, int(5 * u)))
    hx, hy = x + int(13 * u), base - int(44 * u)
    draw.ellipse((hx - int(14 * u), hy - int(14 * u), hx + int(14 * u), hy + int(14 * u)),
                 fill=body, outline=edge)
    draw.ellipse((hx - int(22 * u), hy - int(22 * u), hx - int(9 * u), hy - int(8 * u)),
                 fill=(238, 190, 70), outline=edge)
    draw.ellipse((hx + int(9 * u), hy - int(22 * u), hx + int(22 * u), hy - int(8 * u)),
                 fill=(238, 190, 70), outline=edge)
    for ex in (hx - int(8 * u), hx + int(2 * u)):
        draw.ellipse((ex, hy - int(5 * u), ex + int(7 * u), hy + int(2 * u)),
                     fill=(250, 250, 250), outline=(30, 30, 40))
        draw.ellipse((ex + int(2 * u), hy - int(3 * u), ex + int(5 * u), hy), fill=(20, 20, 20))
    draw.ellipse((hx - int(3 * u), hy + 1, hx + int(4 * u), hy + int(5 * u)), fill=(40, 30, 20))
    draw.arc((hx - int(11 * u), hy + int(2 * u), hx + int(11 * u), hy + int(13 * u)),
             15, 165, fill=(90, 60, 30), width=2)


@_theme(
    "adventure_land",
    label="Adventure Land",
    palette=Palette(
        sky_top=(70, 156, 236),
        sky_bottom=(250, 224, 184),
        ground=(128, 214, 144),
        accent=(252, 150, 198),
        accent_2=(92, 168, 236),
        ink=(34, 30, 62),
        light=(255, 252, 242),
    ),
    aliases=("adventure", "adventureland", "adventure_time", "adventuretime", "candy"),
)
def _paint_adventure_land(c: Canvas) -> None:
    p = c.palette
    draw = c.draw
    mid = _mix(p.sky_top, p.sky_bottom, 0.45)
    _vgradient(draw, p.sky_top, p.sky_bottom, mid)
    sun_sky = _sky_color(p, 46, mid)
    _radial_glow(draw, 58, 46, 44, 44, _mix(p.light, sun_sky, 0.35), sun_sky, steps=6)
    for i, (cx, cy, sc) in enumerate([(64, 62, 1.0), (206, 44, 0.8), (318, 78, 0.9), (404, 42, 0.7)]):
        drift = (i * 9 + c.frame // 5 + c.seed * 3) % 14 - 7
        _cloud(draw, cx + drift, cy, sc, p.light, _mix(p.light, p.sky_top, 0.12))
    for bx, by in [(150, 92), (176, 78), (196, 96)]:
        bob = int(math.sin(c.frame / 6.0 + bx) * 2)
        draw.line((bx - 7, by - 3 + bob, bx, by + bob, bx + 7, by - 3 + bob),
                  fill=_mix(p.ink, p.sky_top, 0.35), width=2)
    horizon = 212
    draw.ellipse((-150, horizon - 104, 300, SCENE_H + 130), fill=_mix(p.ground, p.light, 0.28))
    draw.ellipse((206, horizon - 84, SCENE_W + 170, SCENE_H + 150), fill=_mix(p.ground, p.ink, 0.16))
    ground_top = 240
    draw.rectangle((0, ground_top, SCENE_W, SCENE_H), fill=p.ground)
    draw.line((0, ground_top, SCENE_W, ground_top), fill=_mix(p.ground, p.light, 0.45), width=2)
    # path from the bottom to the castle door
    door_x = 382
    base_y = ground_top + 2
    draw.polygon([(186, SCENE_H), (272, SCENE_H), (door_x + 16, base_y), (door_x - 18, base_y)],
                 fill=(246, 226, 186), outline=_mix(p.ground, p.ink, 0.18))
    # candy castle
    draw.rectangle((342, 176, 414, base_y), fill=p.accent, outline=_mix(p.accent, p.ink, 0.22), width=2)
    draw.rectangle((402, 178, 412, base_y - 1), fill=_mix(p.accent, p.ink, 0.14))
    towers = [(338, 148, 360, 204), (364, 122, 396, 192), (398, 148, 420, 204)]
    roof = _mix(p.accent, p.ink, 0.32)
    for tx0, ty0, tx1, ty1 in towers:
        draw.rectangle((tx0, ty0, tx1, ty1), fill=p.accent, outline=_mix(p.accent, p.ink, 0.22), width=2)
        draw.polygon([(tx0 - 5, ty0), ((tx0 + tx1) // 2, ty0 - 20), (tx1 + 5, ty0)], fill=roof)
    draw.line((380, 102, 380, 84), fill=_mix(p.ink, p.accent, 0.4), width=2)
    draw.polygon([(380, 84), (398, 90), (380, 96)], fill=p.accent_2)
    for wx, wy in ((345, 186), (399, 186), (369, 140), (391, 140), (373, 164), (389, 164)):
        draw.rounded_rectangle((wx, wy, wx + 8, wy + 10), radius=2,
                               fill=_mix(p.light, (255, 230, 140), 0.5),
                               outline=_mix(p.accent, p.ink, 0.3))
    draw.rounded_rectangle((door_x - 11, ground_top - 36, door_x + 11, base_y), radius=9,
                           fill=_mix(p.accent, p.ink, 0.42))
    draw.ellipse((door_x + 3, ground_top - 12, door_x + 6, ground_top - 9),
                 fill=_mix(p.light, p.accent, 0.2))
    # flowers and grass tufts (kept clear of the path and the characters)
    for i, slot in enumerate((28, 56, 156, 172, 300, 436, 458, 40, 178, 448)):
        fx = slot + (c.seed * 7 + i * 11) % 9 - 4
        fy = 258 + (i * 13 + c.seed) % 40
        draw.line((fx, fy, fx, fy + 6), fill=_mix(p.ground, p.ink, 0.3), width=1)
        petal = p.accent if i % 2 else _mix(p.light, p.accent_2, 0.35)
        for dx, dy in ((-3, 0), (3, 0), (0, -3), (0, 3)):
            draw.ellipse((fx + dx - 2, fy + dy - 2, fx + dx + 2, fy + dy + 2), fill=petal)
        draw.ellipse((fx - 1, fy - 1, fx + 2, fy + 2), fill=(255, 226, 120))
    # hero and dog
    _ground_shadow(draw, 104, 302, 28, 6, _mix(p.ground, p.ink, 0.35))
    _draw_hero(draw, 88, 300, 1.12)
    _ground_shadow(draw, 330, 300, 32, 6, _mix(p.ground, p.ink, 0.35))
    _draw_dog(draw, 300, 298, 1.05, c.frame)
    _caption(c, "ADVENTURE LAND")


def _draw_cyber_robot(c: Canvas, cx: int, feet_y: int) -> None:
    p = c.palette
    draw = c.draw
    body = _mix(p.sky_bottom, p.accent, 0.24)
    head = _mix(p.sky_bottom, p.light, 0.18)
    _ground_shadow(draw, cx, feet_y + 2, 30, 6, _mix(p.ground, p.ink, 0.4))
    for lx in (cx - 14, cx + 4):
        draw.rectangle((lx, feet_y - 20, lx + 10, feet_y - 4), fill=_mix(body, p.ink, 0.25))
        draw.rounded_rectangle((lx - 3, feet_y - 6, lx + 13, feet_y), radius=3, fill=_mix(body, p.ink, 0.25))
    for sx, ex in ((cx - 20, cx - 30), (cx + 20, cx + 30)):
        draw.line((sx, feet_y - 56, ex, feet_y - 34), fill=body, width=6)
        draw.ellipse((ex - 4, feet_y - 38, ex + 4, feet_y - 30), fill=_mix(body, p.accent, 0.4))
    draw.rounded_rectangle((cx - 22, feet_y - 72, cx + 22, feet_y - 24), radius=6,
                           fill=body, outline=p.accent, width=2)
    draw.rounded_rectangle((cx - 10, feet_y - 52, cx + 10, feet_y - 42), radius=2,
                           fill=_mix(p.accent, p.light, 0.25))
    for i in range(3):
        on = (c.frame // 4 + i) % 3 == 0
        dot = p.accent_2 if on else _mix(p.accent_2, p.ink, 0.55)
        draw.ellipse((cx - 14 + i * 10, feet_y - 34, cx - 10 + i * 10, feet_y - 30), fill=dot)
    draw.rounded_rectangle((cx - 17, feet_y - 98, cx + 17, feet_y - 72), radius=5,
                           fill=head, outline=p.accent, width=2)
    draw.line((cx, feet_y - 98, cx, feet_y - 114), fill=p.accent, width=2)
    pulse = 3 + (1 if (c.frame // 5) % 2 == 0 else 0)
    draw.ellipse((cx - pulse, feet_y - 117 - pulse, cx + pulse, feet_y - 117 + pulse), fill=p.accent_2)
    eye_h = 8 if (c.frame // 8) % 2 == 0 else 3
    for ex in (cx - 10, cx + 2):
        draw.rounded_rectangle((ex, feet_y - 90, ex + 8, feet_y - 90 + eye_h), radius=2,
                               fill=_mix(p.accent, p.light, 0.35))
    draw.rectangle((cx - 8, feet_y - 80, cx + 8, feet_y - 77), fill=p.accent_2)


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
    _sky(c)
    _stars(c, 28, offset=7, max_y=170)
    horizon = 196
    # striped neon sun, drawn band by band so the cuts stay inside the disc
    sun_cx, sun_cy, sun_r = 346, 176, 78
    for y in range(sun_cy - sun_r, sun_cy + sun_r, 4):
        t = (y - (sun_cy - sun_r)) / (2.0 * sun_r)
        if y > sun_cy - 8 and (y - sun_cy) % 18 < 5:
            continue
        half = math.sqrt(max(0.0, sun_r * sun_r - (y - sun_cy) ** 2))
        col = _mix((255, 214, 120), p.accent_2, min(1.0, t * 1.15))
        draw.rectangle((int(sun_cx - half), y, int(sun_cx + half), y + 3), fill=col)
    # back skyline silhouettes
    for bx, bw, bh in [(30, 34, 52), (140, 30, 44), (232, 38, 58), (312, 28, 40), (430, 36, 66)]:
        draw.rectangle((bx, horizon - bh, bx + bw, horizon), fill=_mix(p.sky_bottom, p.ink, 0.55))
    # front skyline with lit windows
    buildings = [(6, 46, 78), (58, 36, 118), (100, 52, 64), (158, 30, 140), (194, 44, 92),
                 (244, 34, 116), (284, 46, 70), (336, 38, 86), (382, 40, 60), (430, 44, 112)]
    wall = _mix(p.sky_bottom, p.ink, 0.72)
    for i, (bx, bw, bh) in enumerate(buildings):
        top = horizon - bh
        draw.rectangle((bx, top, bx + bw, horizon), fill=wall)
        draw.line((bx, top, bx + bw, top), fill=_mix(wall, p.accent, 0.45), width=1)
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
                draw.rectangle((wx, wy, wx + 4, wy + 6), fill=col)
    draw.line((176, horizon - 140, 176, horizon - 156), fill=p.accent_2, width=2)
    draw.ellipse((173, horizon - 160, 179, horizon - 154), fill=_mix(p.accent_2, p.light, 0.4))
    # grid floor
    draw.rectangle((0, horizon, SCENE_W, SCENE_H), fill=p.ground)
    for i in range(1, 11):
        yy = horizon + int((SCENE_H - horizon) * (i / 10.0) ** 1.8)
        draw.line((0, yy, SCENE_W, yy), fill=_mix(p.ground, p.accent_2, 0.72), width=1)
    shift = (c.frame * 3) % 36
    for i in range(-10, 22):
        x_top = SCENE_W // 2 + i * 28 + (shift - 18)
        x_bot = SCENE_W // 2 + (i * 28 + (shift - 18)) * 4
        draw.line((x_top, horizon, x_bot, SCENE_H), fill=_mix(p.ground, p.accent, 0.62), width=1)
    draw.line((0, horizon, SCENE_W, horizon), fill=p.accent_2, width=3)
    _draw_cyber_robot(c, 68, 268)
    _caption(c, "NEON GRID")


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
    _sky(c)
    # faint nebula wisps
    sky_a = _sky_color(p, 86)
    _radial_glow(draw, 130, 86, 170, 66, _mix(sky_a, p.accent_2, 0.11), sky_a, steps=8)
    sky_b = _sky_color(p, 250)
    _radial_glow(draw, 360, 250, 180, 70, _mix(sky_b, p.accent_2, 0.09), sky_b, steps=8)
    _stars(c, 70, offset=11, max_y=304)
    for i, (sx, sy) in enumerate([(60, 140), (240, 46), (438, 150), (196, 260)]):
        size = 4 + ((c.frame // 4 + i) % 3)
        _sparkle(draw, sx, sy, size, _mix(p.light, p.accent_2, 0.25))
    # ringed planet: back ring, planet, front ring
    pcx, pcy, pr = 352, 96, 60
    ring = (pcx - 112, pcy - 24, pcx + 112, pcy + 24)
    ring_col = _mix(p.light, p.accent, 0.45)
    draw.arc(ring, 180, 360, fill=_mix(ring_col, p.sky_bottom, 0.35), width=5)
    draw.ellipse((pcx - pr, pcy - pr, pcx + pr, pcy + pr), fill=_mix(p.accent, p.ink, 0.3))
    draw.ellipse((pcx - pr + 8, pcy - pr + 4, pcx + pr - 14, pcy + pr - 16), fill=p.accent)
    draw.ellipse((pcx - pr + 18, pcy - pr + 12, pcx - 4, pcy - 10), fill=_mix(p.accent, p.light, 0.35))
    for band in range(2):
        yy = pcy + 6 + band * 16
        draw.arc((pcx - pr + 6, yy - 30, pcx + pr - 6, yy + 10), 200, 340,
                 fill=_mix(p.accent, p.ink, 0.22), width=4)
    draw.arc(ring, 0, 180, fill=ring_col, width=5)
    # moon with craters
    mx, my, mr = 78, 66, 28
    sky_m = _sky_color(p, my)
    _radial_glow(draw, mx, my, 42, 42, _mix(sky_m, p.light, 0.12), sky_m, steps=6)
    moon = _mix(p.light, p.accent, 0.1)
    draw.ellipse((mx - mr, my - mr, mx + mr, my + mr), fill=moon)
    draw.ellipse((mx - 2, my + 2, mx + mr - 6, my + mr - 4), fill=_mix(moon, p.sky_bottom, 0.28))
    for cx, cy, r in ((mx - 10, my - 8, 6), (mx + 8, my - 12, 4), (mx - 4, my + 10, 5)):
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=_mix(moon, p.sky_bottom, 0.22))
    # saucer, beam and alien
    acx, acy = 176, 196
    bob = int(round(math.sin(c.frame / 6.0) * 4))
    beam_top = acy + 20 + bob
    for i in range(3):
        spread = 16 + i * 12
        col = _mix(p.sky_bottom, p.accent_2, 0.16 + i * 0.07)
        draw.polygon([(acx - 18 - i * 2, beam_top), (acx + 18 + i * 2, beam_top),
                      (acx + spread + 26, beam_top + 84), (acx - spread - 26, beam_top + 84)], fill=col)
    draw.ellipse((acx - 58, acy + 4 + bob, acx + 58, acy + 26 + bob),
                 fill=_mix(p.sky_bottom, p.light, 0.38), outline=_mix(p.light, p.accent, 0.35), width=1)
    for i in range(4):
        lx = acx - 30 + i * 20
        lit = (c.frame // 6 + i) % 2 == 0
        draw.ellipse((lx - 3, acy + 13 + bob, lx + 3, acy + 19 + bob), fill=p.accent_2 if lit else p.accent)
    draw.ellipse((acx - 27, acy - 20 + bob, acx + 27, acy + 12 + bob),
                 fill=_mix(p.accent_2, p.light, 0.58), outline=_mix(p.accent_2, p.light, 0.8))
    hy = acy - 28 + bob
    skin = p.accent_2
    draw.ellipse((acx - 17, hy - 16, acx + 17, hy + 10), fill=skin, outline=_mix(skin, p.ink, 0.35))
    for sx, ex in ((acx - 7, acx - 13), (acx + 7, acx + 13)):
        draw.line((sx, hy - 14, ex, hy - 27), fill=skin, width=2)
        draw.ellipse((ex - 3, hy - 30, ex + 3, hy - 24), fill=_mix(p.accent, p.light, 0.35))
    blink = (c.frame // 7) % 5 == 4
    for ex in (acx - 11, acx + 3):
        if blink:
            draw.line((ex, hy - 1, ex + 8, hy - 1), fill=_mix(skin, p.ink, 0.6), width=2)
        else:
            draw.ellipse((ex, hy - 6, ex + 8, hy + 3), fill=p.ink)
            draw.ellipse((ex + 2, hy - 4, ex + 5, hy - 1), fill=_mix(p.light, p.accent_2, 0.2))
    # far planet and comet
    draw.ellipse((424, 236, 448, 260), fill=_mix(p.sky_bottom, p.accent_2, 0.55))
    draw.ellipse((428, 239, 440, 249), fill=_mix(p.sky_bottom, p.light, 0.45))
    comet_dx = math.sin(c.frame / 9.0) * 6
    comet_dy = math.cos(c.frame / 7.0) * 3
    draw.line((222 + comet_dx, 298 + comet_dy, 258 + comet_dx, 284 + comet_dy),
              fill=_mix(p.sky_top, p.light, 0.5), width=2)
    _sparkle(draw, 262 + comet_dx, 282 + comet_dy, 5, _mix(p.light, p.accent, 0.3))
    _caption(c, "OUT THERE")


def _draw_pine(draw: ImageDraw.ImageDraw, x: int, base: int, height: int, color: RGB) -> None:
    trunk_w = max(2, height // 22)
    draw.rectangle((x - trunk_w, base - height // 4, x + trunk_w, base), fill=(74, 52, 34))
    for tier in range(4):
        top = base - height + tier * int(height * 0.18)
        bottom = top + int(height * 0.42)
        tw = max(4, int(height * (0.40 - tier * 0.075)))
        col = _mix(color, (0, 0, 0), 0.07 * tier)
        draw.polygon([(x, top), (x + tw, bottom), (x - tw, bottom)], fill=col)
        draw.polygon([(x, top), (x - tw, bottom), (x, bottom)], fill=_mix(col, (200, 255, 210), 0.10))


def _draw_owl(c: Canvas, cx: int, base: int) -> None:
    p = c.palette
    draw = c.draw
    # branch growing out of the left pine
    draw.line((40, base + 16, 196, base - 4), fill=(96, 64, 40), width=6)
    draw.line((40, base + 14, 196, base - 6), fill=(124, 86, 54), width=2)
    leaf = _mix(p.ground, p.accent_2, 0.22)
    draw.ellipse((172, base - 14, 188, base - 5), fill=leaf)
    draw.ellipse((184, base - 10, 200, base - 1), fill=_mix(leaf, p.ink, 0.15))
    body = (128, 100, 66)
    belly = (188, 158, 112)
    edge = (84, 62, 40)
    draw.ellipse((cx - 18, base - 44, cx + 18, base + 2), fill=body, outline=edge)
    draw.ellipse((cx - 11, base - 26, cx + 11, base), fill=belly)
    draw.polygon([(cx - 16, base - 36), (cx - 6, base - 42), (cx - 18, base - 54)], fill=_mix(body, p.ink, 0.25))
    draw.polygon([(cx + 16, base - 36), (cx + 6, base - 42), (cx + 18, base - 54)], fill=_mix(body, p.ink, 0.25))
    blink = (c.frame // 8) % 2 == 0
    for ex in (cx - 13, cx + 1):
        if blink:
            draw.ellipse((ex, base - 30, ex + 12, base - 16), fill=p.accent_2, outline=edge)
            draw.ellipse((ex + 4, base - 26, ex + 8, base - 20), fill=p.ink)
        else:
            draw.arc((ex, base - 28, ex + 12, base - 16), 10, 170, fill=p.ink, width=2)
    draw.polygon([(cx - 4, base - 18), (cx + 4, base - 18), (cx, base - 10)], fill=p.accent)
    for foot_x in (cx - 8, cx + 4):
        draw.line((foot_x, base, foot_x, base + 5), fill=edge, width=2)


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
    _vgradient(draw, p.sky_top, p.sky_bottom, _mix(p.sky_top, p.sky_bottom, 0.4))
    _stars(c, 26, offset=17, max_y=150)
    # moon with halo and craters
    mx, my, mr = 388, 58, 28
    sky_m = _sky_color(p, my)
    _radial_glow(draw, mx, my, 44, 44, _mix(sky_m, p.light, 0.12), sky_m, steps=6)
    moon = _mix(p.light, p.accent_2, 0.12)
    draw.ellipse((mx - mr, my - mr, mx + mr, my + mr), fill=moon)
    for cx, cy, r in ((mx - 9, my - 6, 5), (mx + 7, my + 5, 4), (mx - 4, my + 13, 3)):
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=_mix(moon, p.sky_bottom, 0.22))
    # layered hills
    draw.ellipse((-140, 150, 360, 430), fill=_mix(p.sky_bottom, p.ground, 0.5))
    draw.ellipse((150, 168, 620, 440), fill=_mix(p.sky_bottom, p.ground, 0.72))
    ground_top = 254
    draw.rectangle((0, ground_top, SCENE_W, SCENE_H), fill=p.ground)
    draw.line((0, ground_top, SCENE_W, ground_top), fill=_mix(p.ground, p.sky_bottom, 0.35), width=2)
    # campfire glow pooled on the ground
    fx, fy = 292, 268
    pulse = math.sin(c.frame / 4.0) * 3.0
    _radial_glow(draw, fx, fy + 8, 78 + pulse, 28,
                 _mix(p.ground, p.accent, 0.55), _mix(p.ground, p.accent, 0.02), steps=8)
    # back pines, then front pines
    for px, ph in [(196, 70), (58, 84), (450, 80)]:
        _draw_pine(draw, px, ground_top + 2, ph, _mix(p.ground, p.sky_bottom, 0.3))
    for px, ph in [(30, 130), (82, 164), (424, 150), (466, 122)]:
        _draw_pine(draw, px, ground_top + 6, ph, _mix(p.ground, p.sky_bottom, 0.55))
    # campfire: warm halo, stones, logs, flames, sparks
    _radial_glow(draw, fx, fy - 12, 48 + pulse, 36,
                 _mix(p.accent, p.accent_2, 0.25), _mix(p.ground, p.accent, 0.32), steps=5)
    for i in range(7):
        ang = i * 0.9 + 0.4
        sx = fx + int(math.cos(ang) * 25)
        sy = fy + 8 + int(math.sin(ang) * 7)
        draw.ellipse((sx - 6, sy - 4, sx + 6, sy + 4), fill=_mix(p.sky_bottom, p.light, 0.32),
                     outline=_mix(p.sky_bottom, p.ink, 0.4))
    draw.line((fx - 20, fy + 4, fx + 18, fy - 4), fill=(104, 66, 40), width=5)
    draw.line((fx + 20, fy + 4, fx - 18, fy - 4), fill=(84, 52, 32), width=5)
    sway = math.sin(c.frame / 2.7 + 0.35) * 3.0
    sway2 = math.sin(c.frame / 3.4 + 1.2) * 2.0
    # outer flame as a triangle plus its lower shoulder: the same silhouette,
    # split so Pillow 11.1 (Pi) and 13.0 (desktop) rasterize it to the same pixels
    draw.polygon([(fx - 16, fy + 2), (fx - 4 + sway, fy - 40), (fx + 16, fy + 2)], fill=p.accent)
    draw.polygon([(fx - 16, fy + 2), (fx - 12, fy - 12), (fx + 5, fy - 14), (fx + 16, fy + 2)],
                 fill=p.accent)
    draw.polygon([(fx - 10, fy + 1), (fx - 6, fy - 12), (fx + sway2, fy - 28),
                  (fx + 6, fy - 10), (fx + 10, fy + 1)], fill=p.accent_2)
    draw.polygon([(fx - 5, fy + 1), (fx - 2, fy - 8), (fx + sway * 0.5, fy - 16),
                  (fx + 4, fy - 6), (fx + 6, fy + 1)], fill=_mix(p.accent_2, p.light, 0.7))
    for i in range(8):
        rise = (i * 23 + c.frame * 2 + c.seed * 5) % 66
        sx = fx + int(math.sin(i * 2.1 + c.frame / 3.0) * (8 + i))
        sy = fy - 34 - rise
        draw.ellipse((sx, sy, sx + 2, sy + 2), fill=_mix(p.accent, p.accent_2, rise / 66.0))
    # owl on its branch
    _draw_owl(c, 136, 190)
    # fireflies
    for i in range(6):
        fxx = 56 + i * 74 + int(math.sin(c.frame / 8.0 + i * 1.7) * 14)
        fyy = 204 + (i % 3) * 24 + int(math.cos(c.frame / 6.0 + i) * 8)
        glow = p.accent_2 if (c.frame // 4 + i) % 3 else _mix(p.accent_2, p.ground, 0.55)
        draw.ellipse((fxx - 2, fyy - 2, fxx + 2, fyy + 2), fill=glow)
        draw.ellipse((fxx - 4, fyy - 4, fxx + 4, fyy + 4), outline=_mix(glow, p.ground, 0.55))
    _caption(c, "CAMP")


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
