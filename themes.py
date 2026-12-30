"""Scene themes for Loki's shared screen.

Each theme paints a full 480x320 backdrop with a cartoon character or two so
the dragon lives somewhere instead of a black frame. Everything is drawn with
Pillow primitives - no image assets to ship. Used by plugins/themes.py:

    from themes import THEMES, resolve_theme, render_theme

    img = render_theme("rick_and_morty", 480, 320, frame=0)

`frame` advances the animations (portal swirl, code rain, stars twinkle).
"""

from __future__ import annotations

import math

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError as exc:  # pragma: no cover
    raise ImportError("Pillow is required for themes. sudo apt install -y python3-pil") from exc

DEFAULT_THEME = "lair"
THEMES: tuple[str, ...] = ("lair", "rick_and_morty", "adventure_land", "cyber", "space", "forest")

_ALIASES = {
    "default": "lair",
    "dragon": "lair",
    "cave": "lair",
    "rick": "rick_and_morty",
    "rickmorty": "rick_and_morty",
    "rick_morty": "rick_and_morty",
    "rick_and_morty": "rick_and_morty",
    "rickandmorty": "rick_and_morty",
    "synthwave": "cyber",
    "neon": "cyber",
    "cyberpunk": "cyber",
    "galaxy": "space",
    "alien": "space",
    "woods": "forest",
    "nature": "forest",
    "adventure": "adventure_land",
    "adventureland": "adventure_land",
    "adventure_time": "adventure_land",
    "adventuretime": "adventure_land",
    "candy": "adventure_land",
}


def normalize_theme(name: str | None) -> str | None:
    """Return the canonical theme name for `name`, or None if unknown."""
    if not name:
        return None
    key = str(name).strip().lower().replace(" ", "_").replace("-", "_")
    if key in THEMES:
        return key
    return _ALIASES.get(key)


def resolve_theme(name: str | None) -> str:
    """Return the canonical theme name for `name` (default: `lair`)."""
    return normalize_theme(name) or DEFAULT_THEME


DEFAULT_STATE_PATH = "~/.local/share/loki/theme.txt"


def _state_file(path: str | None = None):
    from pathlib import Path

    return Path(path or DEFAULT_STATE_PATH).expanduser()


def read_selected(path: str | None = None) -> str | None:
    """Read the theme saved by `--set`, or None when unset/unknown."""
    try:
        text = _state_file(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return normalize_theme(text)


def save_selected(name: str, path: str | None = None) -> str | None:
    """Persist `name` as the active theme. Returns the canonical name or None."""
    canonical = normalize_theme(name)
    if canonical is None:
        return None
    target = _state_file(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(canonical + "\n", encoding="utf-8")
    return canonical


def theme_label(name: str) -> str:
    return resolve_theme(name).replace("_", " ").title()


def render_theme(name: str, width: int = 480, height: int = 320, frame: int = 0) -> Image.Image:
    """Paint one RGB frame of the named theme."""
    width = max(1, int(width))
    height = max(1, int(height))
    theme = resolve_theme(name)
    img = Image.new("RGB", (width, height), (8, 10, 24))
    draw = ImageDraw.Draw(img)
    try:
        _PAINTERS[theme](draw, width, height, frame)
    except Exception:
        # Tiny or odd sizes can put a shape out of order; a plain gradient
        # backdrop is still a valid frame and keeps the screen alive.
        _vgradient(draw, width, height, (10, 14, 32), (30, 46, 70))
    return img


# Shared helpers

def _vgradient(draw: ImageDraw.ImageDraw, w: int, h: int, top, bottom) -> None:
    if h <= 1:
        draw.rectangle((0, 0, w, h), fill=tuple(top))
        return
    for y in range(0, h, 2):
        t = y / (h - 1)
        color = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        draw.rectangle((0, y, w, y + 1), fill=color)


def _stars(draw: ImageDraw.ImageDraw, w: int, h: int, count: int, seed: int, frame: int = 0) -> None:
    for i in range(count):
        x = (i * 197 + seed * 31) % w
        y = (i * 83 + seed * 17) % max(1, int(h * 0.75))
        twinkle = (i + frame // 3) % 7
        radius = 2 if i % 11 == 0 else 1
        color = (235, 238, 255) if twinkle else (150, 160, 200)
        draw.ellipse((x, y, x + radius, y + radius), fill=color)


def _font(size: int = 12):
    try:
        return ImageFont.load_default(size=size)
    except Exception:
        try:
            return ImageFont.load_default()
        except Exception:
            return None


def _label(draw: ImageDraw.ImageDraw, w: int, h: int, text: str, color=(230, 236, 255)) -> None:
    font = _font(13)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    draw.text((max(4, w - tw - 10), max(4, h - 34)), text, font=font, fill=color)


# Individual themes

def _paint_lair(draw: ImageDraw.ImageDraw, w: int, h: int, frame: int) -> None:
    _vgradient(draw, w, h, (10, 15, 30), (30, 24, 40))
    draw.polygon(
        [(0, 0), (0, 70), (30, 48), (57, 65), (91, 21), (119, 53), (154, 0),
         (w - 154, 0), (w - 120, 45), (w - 85, 18), (w - 54, 62), (w - 25, 40), (w, 68), (w, 0)],
        fill=(8, 12, 26),
    )
    for i in range(12):
        x = (i * 71 + frame) % max(1, w)
        y = 60 + ((i * 43 - frame // 3) % max(1, h - 100))
        r = 2 if i % 3 == 0 else 1
        draw.ellipse((x, y, x + r, y + r), fill=(190, 120, 70))
    _label(draw, w, h, "LOKI")


def _draw_rick(draw: ImageDraw.ImageDraw, x: int, base: int, scale: float = 1.0) -> None:
    """Tall mad-scientist silhouette: lab coat, spiky blue hair, unibrow."""
    u = scale
    coat_w, coat_h = int(34 * u), int(62 * u)
    head_r = int(15 * u)
    # legs
    draw.rectangle((x + int(8 * u), base - int(28 * u), x + int(16 * u), base), fill=(70, 74, 96))
    draw.rectangle((x + int(20 * u), base - int(28 * u), x + int(28 * u), base), fill=(70, 74, 96))
    # lab coat body
    draw.rectangle((x, base - int(28 * u) - coat_h, x + coat_w, base - int(20 * u)), fill=(236, 238, 244))
    draw.line((x + coat_w // 2, base - int(28 * u) - coat_h, x + coat_w // 2, base - int(22 * u)),
              fill=(170, 176, 196), width=max(1, int(2 * u)))
    # arms
    draw.line((x + 2, base - int(80 * u), x - int(10 * u), base - int(52 * u)), fill=(236, 238, 244),
              width=max(2, int(6 * u)))
    draw.line((x + coat_w - 2, base - int(80 * u), x + coat_w + int(10 * u), base - int(56 * u)),
              fill=(236, 238, 244), width=max(2, int(6 * u)))
    # head
    hy = base - int(28 * u) - coat_h - head_r
    draw.ellipse((x + coat_w // 2 - head_r, hy - head_r, x + coat_w // 2 + head_r, hy + head_r),
                 fill=(246, 214, 196))
    # spiky light-blue hair
    top = hy - head_r
    spikes = []
    for i in range(7):
        sx = x + coat_w // 2 - head_r + int(i * head_r * 2 / 6)
        spikes.append((sx, top + 4))
        spikes.append((sx + int(head_r / 6), top - int(12 * u)))
    draw.polygon(spikes + [(x + coat_w // 2 + head_r, top + 4)], fill=(120, 200, 250))
    # unibrow + eyes
    draw.line((x + coat_w // 2 - int(11 * u), hy - int(4 * u), x + coat_w // 2 + int(11 * u), hy - int(6 * u)),
              fill=(60, 120, 190), width=max(2, int(3 * u)))
    draw.ellipse((x + coat_w // 2 - int(8 * u), hy, x + coat_w // 2 - int(3 * u), hy + int(5 * u)), fill=(30, 30, 40))
    draw.ellipse((x + coat_w // 2 + int(3 * u), hy, x + coat_w // 2 + int(8 * u), hy + int(5 * u)), fill=(30, 30, 40))


def _draw_morty(draw: ImageDraw.ImageDraw, x: int, base: int, scale: float = 1.0) -> None:
    """Short sidekick: yellow tee, brown hair, blue jeans."""
    u = scale
    head_r = int(12 * u)
    body_top = base - int(42 * u)
    # legs
    draw.rectangle((x + int(6 * u), base - int(22 * u), x + int(13 * u), base), fill=(48, 76, 140))
    draw.rectangle((x + int(17 * u), base - int(22 * u), x + int(24 * u), base), fill=(48, 76, 140))
    # yellow tee
    draw.rectangle((x + 2, body_top, x + int(28 * u), base - int(20 * u)), fill=(250, 214, 64))
    # arms
    draw.line((x + 4, body_top + int(4 * u), x - int(6 * u), body_top + int(22 * u)), fill=(246, 214, 196),
              width=max(2, int(5 * u)))
    draw.line((x + int(26 * u), body_top + int(4 * u), x + int(36 * u), body_top + int(22 * u)),
              fill=(246, 214, 196), width=max(2, int(5 * u)))
    # head
    hy = body_top - head_r + 2
    cx = x + int(15 * u)
    draw.ellipse((cx - head_r, hy - head_r, cx + head_r, hy + head_r), fill=(246, 214, 196))
    # brown hair cap
    draw.pieslice((cx - head_r, hy - head_r, cx + head_r, hy + int(2 * u)), 180, 360, fill=(104, 68, 40))
    # big round eyes
    for ex in (cx - int(6 * u), cx + int(2 * u)):
        draw.ellipse((ex, hy - int(2 * u), ex + int(6 * u), hy + int(4 * u)), fill=(250, 250, 250), outline=(30, 30, 40))
        draw.ellipse((ex + int(2 * u), hy, ex + int(4 * u), hy + int(3 * u)), fill=(30, 30, 40))


def _paint_rick_and_morty(draw: ImageDraw.ImageDraw, w: int, h: int, frame: int) -> None:
    _vgradient(draw, w, h, (14, 32, 58), (28, 70, 92))
    _stars(draw, w, h, 36, seed=3, frame=frame)
    ground = int(h * 0.80)
    draw.rectangle((0, ground, w, h), fill=(46, 40, 62))
    draw.line((0, ground, w, ground), fill=(96, 80, 120), width=2)
    # garage door on the left: Rick's lab
    gx0, gx1 = 8, int(w * 0.26)
    draw.rectangle((gx0, ground - 96, gx1, ground), fill=(70, 78, 96), outline=(120, 132, 160))
    for row in range(4):
        yy = ground - 96 + row * 24
        draw.line((gx0, yy, gx1, yy), fill=(92, 102, 124), width=2)
    # dripping portal swirl on the right
    pcx, pcy = int(w * 0.74), int(h * 0.42)
    swirl = [(40, 210, 70), (70, 235, 110), (120, 250, 150), (170, 255, 190)]
    for i, (r, g, b) in enumerate(swirl):
        rx = int((70 - i * 15) + math.sin(frame / 5.0 + i) * 4)
        ry = int((58 - i * 12) + math.cos(frame / 5.0 + i) * 3)
        draw.ellipse((pcx - rx, pcy - ry, pcx + rx, pcy + ry), fill=(r, g, b))
    draw.ellipse((pcx - 16, pcy - 14, pcx + 16, pcy + 14), fill=(18, 70, 40))
    for dot in range(5):
        ang = frame / 4.0 + dot * 1.3
        dx = pcx + int(math.cos(ang) * 42)
        dy = pcy + int(math.sin(ang) * 34)
        draw.ellipse((dx, dy, dx + 4, dy + 4), fill=(210, 255, 210))
    # the boys
    _draw_rick(draw, int(w * 0.14), ground + 4, scale=1.05)
    _draw_morty(draw, int(w * 0.62), ground + 4, scale=1.05)
    _label(draw, w, h, "WUBBA LUBBA DUB DUB", (170, 255, 190))


def _paint_cyber(draw: ImageDraw.ImageDraw, w: int, h: int, frame: int) -> None:
    _vgradient(draw, w, h, (18, 6, 44), (90, 18, 110))
    _stars(draw, w, h, 24, seed=7, frame=frame)
    horizon = int(h * 0.62)
    # neon sun with horizontal cuts
    sun_cx, sun_r = int(w * 0.72), int(h * 0.28)
    for i in range(6):
        rr = sun_r - i * 8
        if rr <= 0:
            break
        draw.ellipse((sun_cx - rr, horizon - rr, sun_cx + rr, horizon + max(1, rr // 2)),
                     fill=(255, 80 - i * 8, 180 - i * 18))
    for band in range(5):
        yy = horizon - 18 - band * 16
        draw.rectangle((sun_cx - sun_r, yy, sun_cx + sun_r, yy + 5), fill=(40, 10, 70))
    # skyline
    for i, (bx, bw, bh) in enumerate([(10, 46, 70), (64, 38, 110), (110, 54, 60), (176, 30, 130),
                                      (214, 44, 86), (270, 36, 100), (318, 52, 66)]):
        top = horizon - bh
        draw.rectangle((bx, top, bx + bw, horizon), fill=(14, 10, 34))
        for wy in range(top + 8, horizon - 8, 14):
            for wx in range(bx + 6, bx + bw - 6, 12):
                if (wx // 12 + wy // 14 + i) % 3:
                    draw.rectangle((wx, wy, wx + 4, wy + 6), fill=(90, 240, 255))
    # perspective grid floor
    draw.rectangle((0, horizon, w, h), fill=(12, 4, 30))
    for i in range(1, 11):
        yy = horizon + int((h - horizon) * (i / 10.0) ** 1.7)
        draw.line((0, yy, w, yy), fill=(220, 60, 220), width=1)
    shift = (frame * 3) % 36
    for i in range(-10, 21):
        x_top = w // 2 + i * 28 + (shift - 18)
        x_bot = w // 2 + (i * 28 + (shift - 18)) * 4
        draw.line((x_top, horizon, x_bot, h), fill=(80, 210, 255), width=1)
    draw.line((0, horizon, w, horizon), fill=(255, 70, 190), width=3)
    # little robot on the left
    bx0, base = 24, horizon + 52
    draw.rectangle((bx0, base - 54, bx0 + 44, base - 14), fill=(52, 60, 92), outline=(140, 230, 255))
    draw.rectangle((bx0 + 8, base - 78, bx0 + 36, base - 54), fill=(72, 84, 124), outline=(140, 230, 255))
    draw.line((bx0 + 22, base - 78, bx0 + 22, base - 92), fill=(140, 230, 255), width=3)
    draw.ellipse((bx0 + 18, base - 98, bx0 + 26, base - 90), fill=(255, 80, 190))
    eye = 2 + (frame // 4) % 2
    draw.ellipse((bx0 + 12, base - 70, bx0 + 12 + 6 + eye, base - 62), fill=(120, 250, 255))
    draw.ellipse((bx0 + 26, base - 70, bx0 + 26 + 6 + eye, base - 62), fill=(120, 250, 255))
    draw.rectangle((bx0 + 14, base - 34, bx0 + 30, base - 28), fill=(255, 80, 190))
    _label(draw, w, h, "NEON GRID", (255, 150, 230))


def _paint_space(draw: ImageDraw.ImageDraw, w: int, h: int, frame: int) -> None:
    _vgradient(draw, w, h, (4, 6, 24), (22, 12, 48))
    _stars(draw, w, h, 60, seed=11, frame=frame)
    # ringed planet
    pcx, pcy, pr = int(w * 0.72), int(h * 0.30), int(h * 0.20)
    draw.ellipse((pcx - pr, pcy - pr, pcx + pr, pcy + pr), fill=(222, 140, 92))
    for band in range(3):
        yy = pcy - pr + int(pr * (0.5 + band * 0.45))
        draw.arc((pcx - pr, pcy - pr, pcx + pr, pcy + pr), 200, 340, fill=(180, 98, 70), width=3)
    ring_bbox = (pcx - int(pr * 1.7), pcy - int(pr * 0.38), pcx + int(pr * 1.7), pcy + int(pr * 0.38))
    draw.ellipse(ring_bbox, outline=(240, 206, 150), width=3)
    # moon
    mx, my, mr = int(w * 0.18), int(h * 0.22), int(h * 0.09)
    draw.ellipse((mx - mr, my - mr, mx + mr, my + mr), fill=(210, 214, 230))
    draw.ellipse((mx - mr + 4, my - mr + 4, mx + mr - 8, my + mr - 8), fill=(186, 192, 214))
    # alien in a saucer hovering bottom-left
    acx, acy = int(w * 0.34), int(h * 0.62)
    bob = int(math.sin(frame / 6.0) * 3)
    draw.ellipse((acx - 54, acy + bob, acx + 54, acy + 22 + bob), fill=(120, 130, 170), outline=(210, 220, 255))
    draw.ellipse((acx - 26, acy - 18 + bob, acx + 26, acy + 10 + bob), fill=(150, 220, 240))
    # alien head + antennae
    hy = acy - 30 + bob
    draw.ellipse((acx - 18, hy - 16, acx + 18, hy + 12), fill=(130, 230, 120))
    draw.line((acx - 8, hy - 14, acx - 14, hy - 26), fill=(130, 230, 120), width=2)
    draw.line((acx + 8, hy - 14, acx + 14, hy - 26), fill=(130, 230, 120), width=2)
    draw.ellipse((acx - 15, hy - 29, acx - 11, hy - 25), fill=(255, 230, 80))
    draw.ellipse((acx + 11, hy - 29, acx + 15, hy - 25), fill=(255, 230, 80))
    for ex in (acx - 11, acx + 3):
        draw.ellipse((ex, hy - 6, ex + 8, hy + 4), fill=(12, 12, 20))
        draw.ellipse((ex + 2, hy - 4, ex + 5, hy - 1), fill=(240, 250, 255))
    _label(draw, w, h, "OUT THERE", (220, 226, 255))


def _draw_pine(draw: ImageDraw.ImageDraw, x: int, base: int, height: int) -> None:
    draw.rectangle((x - 3, base - height // 4, x + 3, base), fill=(74, 52, 34))
    for tier in range(3):
        tw = height * (0.42 - tier * 0.09)
        top = base - height + tier * (height // 4)
        bottom = top + height // 2
        draw.polygon([(x, top), (x - tw, bottom), (x + tw, bottom)], fill=(24, 110 - tier * 12, 70))


def _paint_forest(draw: ImageDraw.ImageDraw, w: int, h: int, frame: int) -> None:
    _vgradient(draw, w, h, (20, 40, 70), (64, 110, 120))
    # moon
    mx, my = int(w * 0.80), int(h * 0.20)
    draw.ellipse((mx - 30, my - 30, mx + 30, my + 30), fill=(232, 236, 200))
    # hills
    draw.ellipse((-120, int(h * 0.52), w * 0.6, int(h * 1.15)), fill=(22, 62, 54))
    draw.ellipse((w * 0.35, int(h * 0.58), w + 140, int(h * 1.2)), fill=(18, 50, 48))
    ground = int(h * 0.82)
    draw.rectangle((0, ground, w, h), fill=(14, 36, 30))
    # pines
    for px, ph in [(20, 110), (64, 150), (108, 96), (w - 30, 128), (w - 78, 100)]:
        _draw_pine(draw, px, ground + 4, ph)
    # campfire
    fx, fy = int(w * 0.60), ground - 4
    glow = 12 + (frame % 6)
    draw.ellipse((fx - 44 - glow, fy - 40 - glow, fx + 44 + glow, fy + 18), fill=(52, 44, 26))
    draw.polygon([(fx - 14, fy + 4), (fx, fy - 34 - glow // 2), (fx + 14, fy + 4)], fill=(240, 120, 40))
    draw.polygon([(fx - 7, fy + 4), (fx, fy - 20), (fx + 7, fy + 4)], fill=(255, 214, 90))
    draw.line((fx - 18, fy + 6, fx + 18, fy + 2), fill=(90, 56, 34), width=4)
    # owl on a branch, left
    ox, oy = 120, ground - 112
    draw.line((70, oy + 26, 176, oy + 22), fill=(70, 48, 30), width=5)
    draw.ellipse((ox - 18, oy - 22, ox + 18, oy + 24), fill=(120, 96, 64))
    draw.polygon([(ox - 16, oy - 14), (ox - 26, oy - 30), (ox - 8, oy - 22)], fill=(96, 76, 50))
    draw.polygon([(ox + 16, oy - 14), (ox + 26, oy - 30), (ox + 8, oy - 22)], fill=(96, 76, 50))
    blink = (frame // 8) % 2
    for ex in (ox - 12, ox + 2):
        draw.ellipse((ex, oy - 12, ex + 10, oy - 2), fill=(250, 230, 120) if not blink else (60, 48, 30))
        draw.ellipse((ex + 3, oy - 9, ex + 7, oy - 5), fill=(20, 20, 20) if not blink else (250, 230, 120))
    draw.polygon([(ox - 3, oy - 2), (ox + 3, oy - 2), (ox, oy + 4)], fill=(230, 150, 50))
    _label(draw, w, h, "CAMP", (210, 250, 220))


def _draw_hero(draw: ImageDraw.ImageDraw, x: int, base: int, scale: float = 1.0) -> None:
    """Boy hero in a white bear hat: blue shirt, green backpack, stick legs."""
    u = scale
    head_r = int(13 * u)
    top = base - int(74 * u)
    draw.line((x + int(6 * u), base - int(26 * u), x + int(2 * u), base), fill=(60, 86, 150), width=max(2, int(6 * u)))
    draw.line((x + int(16 * u), base - int(26 * u), x + int(20 * u), base), fill=(60, 86, 150), width=max(2, int(6 * u)))
    draw.rectangle((x - int(6 * u), top + int(8 * u), x + 2, top + int(38 * u)), fill=(90, 170, 90))
    draw.rectangle((x, top, x + int(24 * u), base - int(24 * u)), fill=(70, 150, 230))
    draw.line((x + 2, top + int(6 * u), x - int(8 * u), top + int(30 * u)), fill=(246, 214, 190), width=max(2, int(5 * u)))
    draw.line((x + int(22 * u), top + int(6 * u), x + int(32 * u), top + int(28 * u)), fill=(246, 214, 190),
              width=max(2, int(5 * u)))
    hx, hy = x + int(12 * u), top - int(4 * u)
    draw.ellipse((hx - head_r, hy - head_r, hx + head_r, hy + head_r), fill=(246, 214, 190))
    draw.pieslice((hx - head_r - 2, hy - head_r - 6, hx + head_r + 2, hy + int(2 * u)), 180, 360, fill=(246, 246, 246))
    draw.ellipse((hx - head_r - 4, hy - head_r - 16, hx - head_r + 6, hy - head_r - 4), fill=(246, 246, 246))
    draw.ellipse((hx + head_r - 6, hy - head_r - 16, hx + head_r + 4, hy - head_r - 4), fill=(246, 246, 246))
    for ex in (hx - int(7 * u), hx + int(2 * u)):
        draw.ellipse((ex, hy - int(2 * u), ex + int(5 * u), hy + int(3 * u)), fill=(30, 30, 40))
    draw.arc((hx - int(7 * u), hy + int(2 * u), hx + int(7 * u), hy + int(10 * u)), 20, 160, fill=(150, 80, 70), width=2)


def _draw_dog(draw: ImageDraw.ImageDraw, x: int, base: int, scale: float = 1.0, frame: int = 0) -> None:
    """Stretchy yellow dog: big smiling head, dangling ears, wagging tail."""
    u = scale
    wiggle = int(math.sin(frame / 5.0) * 3 * u)
    draw.rounded_rectangle((x, base - int(30 * u), x + int(44 * u), base - int(4 * u)),
                           radius=int(10 * u), fill=(250, 210, 80))
    for lx in (x + int(6 * u), x + int(28 * u)):
        draw.rectangle((lx, base - int(8 * u), lx + int(9 * u), base), fill=(250, 210, 80))
    draw.line((x + int(42 * u), base - int(22 * u), x + int(58 * u), base - int(34 * u) + wiggle),
              fill=(240, 186, 64), width=max(2, int(5 * u)))
    hx, hy = x + int(14 * u), base - int(42 * u)
    draw.ellipse((hx - int(14 * u), hy - int(14 * u), hx + int(14 * u), hy + int(14 * u)), fill=(250, 210, 80))
    draw.ellipse((hx - int(22 * u), hy - int(22 * u), hx - int(10 * u), hy - int(10 * u)), fill=(238, 190, 70))
    draw.ellipse((hx + int(10 * u), hy - int(22 * u), hx + int(22 * u), hy - int(10 * u)), fill=(238, 190, 70))
    for ex in (hx - int(8 * u), hx + int(2 * u)):
        draw.ellipse((ex, hy - int(5 * u), ex + int(6 * u), hy + int(1 * u)), fill=(250, 250, 250), outline=(30, 30, 40))
        draw.ellipse((ex + int(2 * u), hy - int(3 * u), ex + int(4 * u), hy), fill=(20, 20, 20))
    draw.arc((hx - int(10 * u), hy, hx + int(10 * u), hy + int(11 * u)), 10, 170, fill=(90, 60, 30), width=2)
    draw.ellipse((hx - int(3 * u), hy - int(1 * u), hx + int(4 * u), hy + int(3 * u)), fill=(40, 30, 20))


def _paint_adventure_land(draw: ImageDraw.ImageDraw, w: int, h: int, frame: int) -> None:
    _vgradient(draw, w, h, (86, 170, 240), (240, 214, 170))
    for i, (cx, cy) in enumerate([(70, 52), (220, 36), (360, 60), (430, 30)]):
        drift = (i * 7 + frame // 6) % 8
        for k in range(3):
            draw.ellipse((cx + k * 18 - 20 + drift, cy - 10 + (k % 2) * 4, cx + k * 18 + 16 + drift, cy + 14),
                         fill=(250, 250, 255))
    horizon = int(h * 0.68)
    draw.ellipse((-120, horizon - 90, w * 0.55, h + 120), fill=(120, 210, 140))
    draw.ellipse((w * 0.32, horizon - 70, w + 140, h + 140), fill=(90, 190, 130))
    draw.rectangle((0, horizon + 30, w, h), fill=(150, 220, 160))
    cx0, top = int(w * 0.72), horizon - 96
    draw.rectangle((cx0, top + 36, cx0 + 66, horizon + 6), fill=(250, 190, 214))
    for i, tx in enumerate((cx0 + 4, cx0 + 28, cx0 + 52)):
        ty = top - (18 if i == 1 else 0)
        draw.rectangle((tx, ty, tx + 14, top + 40), fill=(252, 160, 200))
        draw.polygon([(tx - 3, ty), (tx + 7, ty - 16), (tx + 17, ty)], fill=(236, 90, 140))
    draw.rounded_rectangle((cx0 + 26, top + 52, cx0 + 40, horizon + 6), radius=7, fill=(140, 80, 110))
    draw.polygon([(int(w * 0.42), h), (int(w * 0.58), h), (int(w * 0.52), horizon + 30),
                  (int(w * 0.48), horizon + 30)], fill=(244, 220, 170))
    ground = int(h * 0.88)
    _draw_hero(draw, int(w * 0.24), ground, scale=1.1)
    _draw_dog(draw, int(w * 0.63), ground, scale=1.0, frame=frame)
    _label(draw, w, h, "ADVENTURE LAND", (255, 255, 255))


_PAINTERS = {
    "lair": _paint_lair,
    "rick_and_morty": _paint_rick_and_morty,
    "adventure_land": _paint_adventure_land,
    "cyber": _paint_cyber,
    "space": _paint_space,
    "forest": _paint_forest,
}


def _cli(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="python3 -m themes",
        description="List or switch Loki's screen theme.",
    )
    parser.add_argument("name", nargs="?", help="Theme to switch to (shorthand for --set).")
    parser.add_argument("--set", dest="set_name", metavar="THEME", help="Save THEME as the active theme.")
    parser.add_argument("--list", action="store_true", help="List available themes.")
    parser.add_argument("--show", action="store_true", help="Print the currently saved theme.")
    parser.add_argument("--state", metavar="PATH", help=f"Selection file (default: {DEFAULT_STATE_PATH}).")
    args = parser.parse_args(argv)

    if args.list:
        active = read_selected(args.state)
        for name in THEMES:
            mark = "*" if name == active else " "
            print(f"{mark} {name}  ({theme_label(name)})")
        return 0
    if args.show:
        print(read_selected(args.state) or DEFAULT_THEME)
        return 0
    target = args.set_name or args.name
    if not target:
        parser.print_help()
        return 2
    canonical = save_selected(target, args.state)
    if canonical is None:
        print(f"Unknown theme: {target}. Available: {', '.join(THEMES)}")
        return 1
    print(f"Theme set to {canonical}. Restart Loki to apply it (the web UI can switch live).")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
