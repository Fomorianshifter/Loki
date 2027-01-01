"""Richer Loki dragon sprite art (v2): stages, smooth motion, reactions.

Pure Pillow primitives over the fixed palette in :mod:`dragon.palette` --
no image files, no per-pixel Python loops -- so the same code path draws the
480x320 frame in a few milliseconds on a Pi.

Three ideas drive the v2 look:

* **Stages look different, not just bigger.**  A hatchling wears its broken
  eggshell cap, has a big head, stubby wings and nub horns; a juvenile grows
  real horns, crest fins and three-finger wings; an adult carries curved
  ribbed horns, a double crest, a flame barb and a chest gem.
* **Motion is layered.**  Breathing lifts the belly and the head out of
  phase, the wing tips trail the wrists, the tail sway lags joint by joint,
  the pupils drift and the ear fins flick now and then -- all pure functions
  of the frame counter, so rendering the same frame twice gives the same
  pixels.
* **Reactions read at a glance.**  `eat` brings a berry to the mouth with
  chomps, crumbs and hearts; `play` pounces after a bouncing ball;
  `roar` spreads the wings and throws sound rings and embers; `tickle`
  sends happy-eyes sparkles; `tantrum` stamps and steams; `blink` closes
  the eyes.

Every primitive goes through :class:`_Pen`, which converts design units
(offset from the dragon's chest anchor, -y up) to pixels with the stage
scale and tracks the drawn pixel bounding box so the plugin can publish it.
"""

from __future__ import annotations

import math

TAU = 2.0 * math.pi

#: Reactions the animator accepts (aliases below are normalised first).
REACTION_KINDS = ("tickle", "tantrum", "eat", "play", "roar", "blink")
REACTION_ALIASES = {
    "feed": "eat", "food": "eat", "hungry": "eat", "snack": "eat", "eating": "eat",
    "nom": "eat", "munch": "eat",
    "pounce": "play", "happy": "play", "joy": "play", "ball": "play", "fun": "play",
    "rawr": "roar", "fire": "roar", "flame": "roar", "breathe": "roar",
    "wink": "blink",
}
#: Default duration (seconds) for each reaction.
REACTION_SECONDS = {
    "tickle": 1.6,
    "tantrum": 4.0,
    "eat": 1.7,
    "play": 1.5,
    "roar": 2.2,
    "blink": 0.32,
}

#: Per-stage anatomy.  Factors scale the adult proportions; `shell` wears
#: the broken eggshell cap, `rich` enables the extra highlight passes.
STAGE_PROFILES = {
    "hatchling": {
        "horn": 0.24, "wing": 0.58, "tail": 0.72, "spines": 2, "crest": 0,
        "plates": 3, "head": 1.16, "eye": 1.08, "shell": True, "wing_fingers": 2,
        "rich": False,
    },
    "juvenile": {
        "horn": 0.68, "wing": 0.84, "tail": 0.90, "spines": 3, "crest": 1,
        "plates": 4, "head": 1.05, "eye": 1.0, "shell": False, "wing_fingers": 3,
        "rich": True,
    },
    "adult": {
        "horn": 1.0, "wing": 1.0, "tail": 1.0, "spines": 4, "crest": 2,
        "plates": 5, "head": 1.0, "eye": 1.0, "shell": False, "wing_fingers": 3,
        "rich": True,
    },
}


def stage_profile(stage):
    """Return the anatomy profile for *stage* (adult proportions by default)."""
    return STAGE_PROFILES.get(stage, STAGE_PROFILES["adult"])


def normalize_reaction(kind):
    """Map an alias (feed, rawr, pounce, ...) to a reaction kind, else None."""
    if not isinstance(kind, str):
        return None
    key = kind.strip().lower().replace("-", "_").replace(" ", "_")
    key = REACTION_ALIASES.get(key, key)
    return key if key in REACTION_KINDS else None


def reaction_seconds(kind):
    """Default duration for *kind* (1.5 s for unknown names)."""
    return REACTION_SECONDS.get(kind, 1.5)


def _clamp(value, low, high):
    return low if value < low else high if value > high else value


def _lerp(a, b, t):
    return a + (b - a) * t


class _Pen:
    """Design-unit drawing helper bound to one dragon anchor.

    Design coordinates are offsets from the anchor: (0, 0) is the dragon's
    chest, -y is up, +x is right.  `ow` is the ink outline width in pixels.
    """

    __slots__ = ("draw", "x", "y", "scale", "ow", "box")

    def __init__(self, draw, x, y, scale, ow=2):
        self.draw = draw
        self.x = int(x)
        self.y = int(y)
        self.scale = float(scale)
        self.ow = int(ow)
        self.box = [10 ** 9, 10 ** 9, -(10 ** 9), -(10 ** 9)]

    def s(self, v):
        return int(math.floor(v * self.scale + 0.5))

    def px(self, dx, dy):
        return (self.x + self.s(dx), self.y + self.s(dy))

    def mark(self, x0, y0, x1, y1):
        if x1 < x0:
            x0, x1 = x1, x0
        if y1 < y0:
            y0, y1 = y1, y0
        b = self.box
        if x0 < b[0]:
            b[0] = x0
        if y0 < b[1]:
            b[1] = y0
        if x1 > b[2]:
            b[2] = x1
        if y1 > b[3]:
            b[3] = y1

    def bbox(self):
        b = self.box
        if b[0] > b[2]:
            return [self.x, self.y, self.x, self.y]
        return [int(b[0]), int(b[1]), int(b[2]), int(b[3])]

    def _box(self, box, pad=0):
        x0, y0, x1, y1 = box
        if x1 < x0:
            x0, x1 = x1, x0
        if y1 < y0:
            y0, y1 = y1, y0
        return (
            self.x + self.s(x0) - pad,
            self.y + self.s(y0) - pad,
            self.x + self.s(x1) + pad,
            self.y + self.s(y1) + pad,
        )

    def ell(self, box, fill, ink=None, border=0):
        """Ellipse in design units with an optional pixel-width ink outline."""
        px = self._box(box)
        if border > 0 and ink is not None:
            self.mark(px[0] - border, px[1] - border, px[2] + border, px[3] + border)
            self.draw.ellipse(
                (px[0] - border, px[1] - border, px[2] + border, px[3] + border), fill=ink
            )
        else:
            self.mark(px[0], px[1], px[2], px[3])
        self.draw.ellipse(px, fill=fill)

    def dot(self, cx, cy, r, fill, ink=None, border=0):
        self.ell((cx - r, cy - r, cx + r, cy + r), fill, ink, border)

    def poly(self, points, fill, ink=None, border=0):
        """Filled polygon with an outward ink outline of *border* pixels."""
        pts = [self.px(px_, py_) for px_, py_ in points]
        if len(pts) < 3:
            return
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        self.mark(min(xs) - border, min(ys) - border, max(xs) + border, max(ys) + border)
        if border > 0 and ink is not None:
            self.draw.polygon(pts, fill=ink)
            self.draw.line(pts + [pts[0]], fill=ink, width=max(1, border * 2), joint="curve")
        self.draw.polygon(pts, fill=fill)

    def stroke(self, points, fill, width_px, ink=None, border_px=0):
        """Polyline with a pixel width (used for 1-3 px details)."""
        pts = [self.px(px_, py_) for px_, py_ in points]
        if len(pts) < 2:
            return
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        pad = max(1, int(width_px) // 2 + int(border_px))
        self.mark(min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)
        w = max(1, int(width_px))
        if border_px > 0 and ink is not None:
            self.draw.line(pts, fill=ink, width=w + 2 * int(border_px), joint="curve")
        self.draw.line(pts, fill=fill, width=w, joint="curve")

    def line(self, points, fill, width, ink=None, border=0):
        """Polyline whose width is in design units; border in pixels."""
        self.stroke(points, fill, max(1, self.s(width)), ink=ink, border_px=border)

    def arc(self, box, start, end, fill, width=2.0):
        px = self._box(box)
        if px[2] - px[0] < 1 or px[3] - px[1] < 1:
            return
        self.mark(px[0], px[1], px[2], px[3])
        self.draw.arc(px, start, end, fill=fill, width=max(1, self.s(width)))

    def ring(self, cx, cy, r, fill, width_px=2):
        px = self._box((cx - r, cy - r, cx + r, cy + r))
        if px[2] - px[0] < 2 or px[3] - px[1] < 2:
            return
        self.mark(px[0], px[1], px[2], px[3])
        self.draw.ellipse(px, outline=fill, width=max(1, int(width_px)))

    def text(self, dx, dy, text, fill, font):
        x, y = self.x + self.s(dx), self.y + self.s(dy)
        try:
            tw = int(self.draw.textlength(text, font=font))
        except Exception:
            tw = len(text) * 6
        self.mark(x, y, x + tw, y + 11)
        try:
            self.draw.text((x, y), text, font=font, fill=fill)
        except Exception:
            pass


def _heart(pen, cx, cy, r, fill, ink=None):
    pen.ell((cx - r, cy - r, cx, cy + r * 0.2), fill, ink, 1 if ink else 0)
    pen.ell((cx, cy - r, cx + r, cy + r * 0.2), fill)
    pen.poly([(cx - r * 0.95, cy), (cx + r * 0.95, cy), (cx, cy + r * 1.25)], fill)


def _star(pen, cx, cy, r, fill, width_px=2):
    pen.stroke([(cx - r, cy), (cx + r, cy)], fill, width_px)
    pen.stroke([(cx, cy - r), (cx, cy + r)], fill, width_px)
    if r >= 4:
        d = r * 0.45
        pen.stroke([(cx - d, cy - d), (cx + d, cy + d)], fill, max(1, width_px - 1))
        pen.stroke([(cx - d, cy + d), (cx + d, cy - d)], fill, max(1, width_px - 1))


# --------------------------------------------------------------------------
# Egg
# --------------------------------------------------------------------------

def draw_egg(pen, *, state, frame, fps, pal, progress=0.0):
    """Draw the v2 egg: glowing aura, shell scales and XP-driven cracks.

    *progress* is 0..1 toward hatching (xp / hatchling threshold).  Returns
    the egg's pixel bounding box.
    """
    ink = pal["ink"]
    fps = max(1.0, float(fps))
    prog = _clamp(float(progress), 0.0, 1.0)
    rock = math.sin(TAU * frame / max(1.0, 1.9 * fps)) * (0.8 + 1.6 * prog)
    hop = abs(math.sin(TAU * frame / max(1.0, 3.8 * fps))) * (0.6 + 2.2 * prog)

    # Soft glow halo that swells with the breathing pulse.
    pulse = 1.5 + 2.2 * (0.5 + 0.5 * math.sin(TAU * frame / max(1.0, 2.2 * fps)))
    pen.arc(
        (-66 - pulse, -86 - pulse - hop, 66 + pulse, 86 + pulse - hop),
        192, 348, pal["glow"], 2,
    )
    pen.arc((-60 - pulse * 0.4, -80 - pulse * 0.4 - hop, 60 + pulse * 0.4, 80 + pulse * 0.4 - hop),
            210, 300, pal["egg_light"], 1.4)

    # Shell body, far-side shade, top-left light and specular glint.
    pen.ell((-56 + rock, -78 - hop, 56 + rock, 78 - hop), pal["egg"], ink, 3)
    pen.ell((12 + rock, -24 - hop, 47 + rock, 46 - hop), pal["egg_shade"])
    pen.ell((-39 + rock, -60 - hop, -11 + rock, -22 - hop), pal["egg_light"])
    pen.ell((-33 + rock, -54 - hop, -24 + rock, -42 - hop), pal["eye_white"])

    # Shell scales (little "u" marks) drifting slowly across the shell.
    for index, (sx, sy) in enumerate(((-24, 6), (-2, -8), (18, 26), (-14, 40), (10, 52))):
        wob = math.sin(TAU * frame / (3.4 * fps) + index) * 0.8
        pen.arc((sx - 7 + rock + wob, sy - 5 - hop, sx + 7 + rock + wob, sy + 6 - hop),
                25, 155, pal["egg_shade"], 2)

    # Cracks appear one by one as XP approaches the hatching threshold.
    cracks = (
        ((-8, -62), (2, -50), (-6, -38), (4, -28)),
        ((14, -36), (24, -24), (15, -13), (25, -2)),
        ((-22, -22), (-11, -9), (-20, 5), (-9, 17)),
        ((8, 14), (19, 26), (9, 38), (20, 50)),
    )
    count = min(len(cracks), int(round(prog * len(cracks) + 0.001)))
    for index in range(count):
        pts = [(px_ + rock, py_ - hop) for px_, py_ in cracks[index]]
        pen.stroke(pts, pal["egg_crack"], max(2, pen.s(2.4)))
        if prog >= 0.7:
            pen.stroke(pts, pal["glow"], max(1, pen.s(1.2)))

    # Loose shell chips once it is close to hatching.
    if prog >= 0.5:
        drift = (frame * 0.35) % 10.0
        for index, (cx_, cy_) in enumerate(((58, -44), (-60, 32))):
            chip_y = cy_ - drift - hop
            pen.poly(
                [(cx_ + rock, chip_y), (cx_ + 5 + rock, chip_y - 4), (cx_ + 6 + rock, chip_y + 3)],
                pal["egg_light"], ink, 1,
            )

    # Tiny "wobble" motion ticks at the base once the egg starts rocking.
    if prog > 0.35:
        pen.arc((-74 + rock, 60 - hop, -56 + rock, 84 - hop), 250, 340, pal["egg_light"], 2)
        pen.arc((56 + rock, 60 - hop, 74 + rock, 84 - hop), 200, 290, pal["egg_light"], 2)

    return pen.bbox()


# --------------------------------------------------------------------------
# Dragon
# --------------------------------------------------------------------------

def _eye(pen, ex, ey, ew, mode, pal, look, side, ink):
    """Draw one eye centred on (ex, ey) with half-width ew (design units)."""
    if mode == "closed":
        pen.arc((ex - ew, ey + 1, ex + ew, ey + 12), 15, 165, ink, 3)
        pen.stroke([(ex + side * ew, ey + 8), (ex + side * (ew + 2.5), ey + 5.5)], ink,
                   max(1, pen.s(2)))
        return
    if mode == "happy":
        pen.arc((ex - ew, ey + 1, ex + ew, ey + 13), 200, 340, ink, 3)
        return
    if mode == "scared":
        pen.ell((ex - ew - 1.5, ey - 6, ex + ew + 1.5, ey + 14), pal["eye_white"], ink,
                max(1, pen.ow - 1))
        pen.ell((ex - 3.5, ey + 1, ex + 3.5, ey + 9), pal["pupil"])
        return
    grow = 1.16 if mode == "wide" else 1.0
    w = ew * grow
    top = ey - 4.0 * grow
    bot = ey + 12.0 * grow
    if mode == "wide":
        pen.ell((ex - w - 1.5, top - 2, ex + w + 1.5, bot + 1), pal["eye_white"], ink,
                max(1, pen.ow - 1))
    pen.ell((ex - w, top, ex + w, bot), ink)
    pen.ell((ex - w + 2, top + 2, ex + w - 2, bot - 2), pal["iris"])
    pen.ell((ex - w + 3, ey + 5, ex + w - 3, bot - 2), pal["iris_dark"])
    pen.ell((ex - 2 + look, ey + 1, ex + 2 + look, bot - 2), pal["pupil"])
    pen.dot(ex - 3.4 + look, ey + 2.2, 1.6, pal["eye_white"])


def draw_dragon(pen, *, state, frame, fps, pal, reaction=None, reaction_age=0.0,
                reaction_seconds=0.0, scared=False, blink=False, walk=None,
                shadow_fill=None):
    """Draw the v2 dragon for one frame; returns its pixel bounding box.

    `reaction` is a normalised kind from :data:`REACTION_KINDS` (or None),
    `reaction_age`/`reaction_seconds` its clock (from time.monotonic) and
    `walk` the pose dict from DragonAnimator._walk_pose.
    """
    s = pen.s
    ink = pal["ink"]
    body = pal["base"]
    light = pal["light"]
    shade = pal["shade"]
    deep = pal["deep"]
    bone = pal["bone"]
    wing = pal["wing"]
    wing_dark = pal["wing_dark"]
    wing_edge = pal["wing_edge"]
    wing_rib = pal["wing_rib"]
    belly = pal["belly"]
    ow = pen.ow
    mini = max(2, ow)

    stage = getattr(state, "stage", "adult")
    prof = stage_profile(stage)
    rich = bool(prof["rich"])
    hf = float(prof["head"])
    mood = getattr(state, "mood_name", "content")
    fps = max(1.0, float(fps))

    reaction = reaction if reaction in REACTION_KINDS else None
    r_age = max(0.0, float(reaction_age))
    r_sec = max(0.2, float(reaction_seconds or REACTION_SECONDS.get(reaction or "", 1.0)))
    r_prog = _clamp(r_age / r_sec, 0.0, 1.0)

    walking = bool(walk and walk.get("walking"))
    facing = int(walk.get("facing", 1)) if walk else 1
    swing = float(walk.get("swing", 0.0)) if walk else 0.0
    lift = float(walk.get("lift", 0.0)) if walk else 0.0
    sq = float(walk.get("squash", 0)) / max(0.05, pen.scale) if walk else 0.0

    # ---- layered phases (pure functions of frame unless a reaction runs) --
    breath = math.sin(TAU * frame / (2.4 * fps))
    if reaction == "eat":
        tail_t = TAU * r_age * 2.8
    elif reaction == "play":
        tail_t = TAU * r_age * 2.4
    else:
        tail_period = 2.4 if mood == "happy" else 3.2
        tail_t = TAU * frame / (tail_period * fps)

    spread = 0.0
    if reaction == "roar":
        spread = _clamp((r_prog - 0.12) / 0.22, 0.0, 1.0) * (
            1.0 - _clamp((r_prog - 0.82) / 0.18, 0.0, 1.0)
        )
    elif reaction == "play":
        spread = 0.55 + 0.25 * math.sin(r_age * 11.0)
    elif scared:
        spread = 0.35

    wing_period = 2.4 if stage == "adult" else 2.0
    if reaction == "roar":
        wing_t = TAU * r_age / 0.9
        wing_amp = 4.0 + 5.0 * spread
    elif reaction == "play":
        wing_t = TAU * r_age / 1.0
        wing_amp = 4.0 + 5.0 * spread
    else:
        wing_t = TAU * frame / (wing_period * fps)
        wing_amp = 8.5 + 4.0 * spread
    # Wing lift stays inside the top-right dock safe area (~88 design units).
    flap = math.sin(wing_t) * wing_amp + spread * 4.0
    flap_mid = math.sin(wing_t - 0.5) * (wing_amp * 0.58) + spread * 3.0

    # ---- expression -----------------------------------------------------
    hx = 0.0
    hy = math.sin(TAU * frame / (2.4 * fps) - 0.6) * 1.1 * hf  # lagged head bob
    eye_mode = "open"
    mouth_mode = "smile"
    mouth_open = 0.0
    brow = 0
    blush = (mood == "happy") or reaction in ("tickle", "eat", "play")

    if walking:
        hy += math.sin(TAU * frame / (1.0 * fps)) * 0.7 * abs(swing)
        hx += facing * swing * 2.0

    if scared:
        eye_mode = "scared"
        mouth_mode = "o"
        brow = -1
    elif reaction == "tickle":
        eye_mode = "happy"
        mouth_mode = "open"
        mouth_open = 0.35
        hx += math.sin(r_age * 30.0) * 2.2
    elif reaction == "eat":
        dip = _clamp(r_age / 0.25, 0.0, 1.0) * (
            1.0 - _clamp((r_prog - 0.86) / 0.14, 0.0, 1.0)
        )
        hy += dip * 4.2
        chomp = 0.5 + 0.5 * math.sin(r_age * TAU * 2.8)
        mouth_mode = "open"
        mouth_open = dip * (0.15 + 0.8 * chomp) + 0.12 * (1.0 - dip)
        eye_mode = "happy" if r_prog < 0.86 else "open"
    elif reaction == "play":
        eye_mode = "happy" if 0.35 < r_prog < 0.8 else "wide"
        mouth_mode = "open"
        mouth_open = 0.55
        hx += math.sin(r_age * 9.0) * 1.2
    elif reaction == "roar":
        windup = _clamp(r_prog / 0.14, 0.0, 1.0)
        blast = _clamp((r_prog - 0.14) / 0.12, 0.0, 1.0) * (
            1.0 - _clamp((r_prog - 0.84) / 0.16, 0.0, 1.0)
        )
        hx += math.sin(r_age * 42.0) * 1.4 * blast
        hy += -1.4 * windup + 2.4 * blast
        mouth_mode = "open"
        mouth_open = 0.12 * windup + 0.88 * blast
        eye_mode = "wide" if blast > 0.2 else "open"
        brow = 1
    elif reaction == "tantrum":
        eye_mode = "angry"
        mouth_mode = "frown"
        brow = 1
    elif reaction == "blink":
        eye_mode = "closed"
    elif mood == "grumpy":
        mouth_mode = "frown"
        brow = 1
    elif mood == "sleepy":
        mouth_mode = "sleep"

    if eye_mode == "open" and blink:
        eye_mode = "closed"
    if mood == "sleepy" and eye_mode == "open":
        eye_mode = "closed"

    # ---- ground shadow ---------------------------------------------------
    if shadow_fill is not None:
        pen.ell((-92, 50, 92, 66), shadow_fill)

    # ---- tail (three lagged joints, dorsal spikes, barb) ----------------
    tl = float(prof["tail"])
    sw1 = math.sin(tail_t) * 4.5
    sw2 = math.sin(tail_t - 0.6) * 6.5
    sw3 = math.sin(tail_t - 1.1) * 9.0
    t0 = (-24.0, 38.0)
    t1 = (-24.0 - 28.0 * tl, 46.0 + sw1 * tl)
    t2 = (-24.0 - 58.0 * tl, 44.0 + sw2 * tl)
    t3 = (-24.0 - 84.0 * tl, 26.0 + sw3 * tl)
    for a, b, w in ((t0, t1, 16.0), (t1, t2, 12.0), (t2, t3, 7.5)):
        pen.stroke([a, b], ink, max(1, s(w) + 2 * ow))
    for a, b, w in ((t0, t1, 16.0), (t1, t2, 12.0), (t2, t3, 7.5)):
        pen.stroke([a, b], body, max(1, s(w)))
    pen.ell((t1[0] - 8, t1[1] - 8, t1[0] + 8, t1[1] + 8), body, ink, ow)
    pen.ell((t1[0] - 8, t1[1] - 8, t1[0] + 8, t1[1] + 8), body)
    pen.ell((t2[0] - 6, t2[1] - 6, t2[0] + 6, t2[1] + 6), body, ink, ow)
    pen.ell((t2[0] - 6, t2[1] - 6, t2[0] + 6, t2[1] + 6), body)
    pen.ell((t3[0] - 5, t3[1] - 5, t3[0] + 5, t3[1] + 5), body, ink, ow)
    pen.ell((t3[0] - 5, t3[1] - 5, t3[0] + 5, t3[1] + 5), body)
    # highlight stripe along the top of the tail
    pen.stroke([(t0[0], t0[1] - 4.5), (t1[0], t1[1] - 4.5), (t2[0], t2[1] - 3.5)],
               light, max(2, s(3.0)))
    pen.stroke([(t2[0], t2[1] + 3.0), (t3[0], t3[1] + 2.5)], shade, max(2, s(2.6)))
    # tail spines along the curve
    def _tail_point(f):
        if f <= 0.33:
            u = f / 0.33
            return (_lerp(t0[0], t1[0], u), _lerp(t0[1], t1[1], u))
        if f <= 0.66:
            u = (f - 0.33) / 0.33
            return (_lerp(t1[0], t2[0], u), _lerp(t1[1], t2[1], u))
        u = (f - 0.66) / 0.34
        return (_lerp(t2[0], t3[0], u), _lerp(t2[1], t3[1], u))

    spine_count = int(prof["spines"])
    for index in range(spine_count):
        fraction = 0.16 + index * (0.62 / max(1, spine_count))
        px_, py_ = _tail_point(fraction)
        size = (1.0 - 0.5 * fraction) * (0.85 if not rich else 1.0)
        spike = [
            (px_ - 4.0, py_ - 4.0), (px_ - 1.5, py_ - 4.0 - 8.0 * size), (px_ + 4.0, py_ - 3.5),
        ]
        pen.poly(spike, bone, ink, mini)
    # tail-tip barb / flame fin
    barb = [
        (t3[0] + 2.0, t3[1] + 0.5),
        (t3[0] - 11.0 * tl - 2.0, t3[1] - 10.0),
        (t3[0] - 6.0 * tl, t3[1] - 1.0),
        (t3[0] - 12.0 * tl - 1.0, t3[1] + 8.5),
    ]
    pen.poly(barb, bone, ink, mini)
    if rich:
        pen.stroke([(t3[0] - 1.0, t3[1]), (t3[0] - 9.0 * tl - 1.0, t3[1] - 7.0)],
                   pal["bone_shade"], max(1, s(1.6)))
        pen.stroke([(t3[0] - 1.0, t3[1]), (t3[0] - 9.0 * tl - 0.5, t3[1] + 6.0)],
                   pal["bone_shade"], max(1, s(1.6)))

    # ---- wings (membrane, two-tone, ribs, edge, arm, wrist claw) --------
    wf = float(prof["wing"])
    fingers = int(prof["wing_fingers"])
    for side in (-1, 1):
        sh = (side * 24.0, -20.0)
        el = (side * (24.0 + 20.0 * wf), -20.0 - 28.0 * wf - flap_mid * 0.6)
        wr = (side * (24.0 + 44.0 * wf), -20.0 - 54.0 * wf - flap)
        t1w = (side * (24.0 + 70.0 * wf), -20.0 - 44.0 * wf - flap * 0.85)
        t2w = (side * (24.0 + 62.0 * wf), -20.0 - 18.0 * wf - flap * 0.5)
        t3w = (side * (24.0 + 42.0 * wf), -20.0 + 4.0 * wf)
        inner = (side * (24.0 + 14.0 * wf), -20.0 + 3.0)
        s12 = ((t1w[0] + t2w[0]) * 0.41 + wr[0] * 0.18, (t1w[1] + t2w[1]) * 0.41 + wr[1] * 0.18)
        s23 = ((t2w[0] + t3w[0]) * 0.425 + inner[0] * 0.15,
               (t2w[1] + t3w[1]) * 0.425 + inner[1] * 0.15)
        membrane = [sh, el, wr, t1w, s12, t2w, s23, t3w, inner]
        pen.poly(membrane, wing, ink, ow)
        pen.poly([wr, t1w, s12, t2w, s23, t3w, inner], wing_dark)
        ribs = (t1w, t2w, t3w)[:fingers]
        for tip in ribs:
            pen.stroke([wr, tip], wing_rib, max(1, s(2.0)))
        pen.stroke([(_lerp(sh[0], el[0], 0.12), _lerp(sh[1], el[1], 0.12)),
                    (_lerp(el[0], wr[0], 0.12) + (sh[0] - el[0]) * 0.1,
                     _lerp(el[1], wr[1], 0.12) + (sh[1] - el[1]) * 0.1),
                    (_lerp(wr[0], t1w[0], 0.12), _lerp(wr[1], t1w[1], 0.12))],
                   wing_edge, max(2, s(2.2)))
        pen.line([sh, el, wr], body, 4.6 * wf + 1.2, ink=ink, border=max(1, ow - 1))
        if prof["crest"] >= 1:
            claw = [
                (wr[0] - side * 0.5, wr[1] - 0.5),
                (wr[0] + side * 8.5 * wf, wr[1] - 3.2 * wf),
                (wr[0] + side * 1.5, wr[1] + 2.4),
            ]
            pen.poly(claw, bone, ink, mini)

    # ---- back haunches ---------------------------------------------------
    for side in (-1, 1):
        hxc = side * 26.0
        pen.ell((hxc - 15, 36, hxc + 15, 62), shade, ink, ow)
        pen.stroke([(hxc - 5, 57), (hxc - 5, 62)], bone, max(2, s(2.6)))
        pen.stroke([(hxc + 5, 57), (hxc + 5, 62)], bone, max(2, s(2.6)))

    # ---- back / neck spines (peek out behind the torso, left side) ------
    for index in range(spine_count):
        bx = -31.0 + index * 4.0
        by = -4.0 - index * 8.5
        spike = [(bx - 3.0, by + 3.5), (bx - 7.0, by - 5.5), (bx + 3.5, by + 1.0)]
        pen.poly(spike, bone, ink, mini)

    # ---- torso, belly, plates, scales -----------------------------------
    bulge = breath * 0.8
    pen.ell((-40, -20, 40, 62 + bulge), body, ink, ow)
    pen.ell((12, -10, 38, 54), shade)
    pen.ell((-28, 0, 20, 60 + bulge), pal["belly_shade"])
    pen.ell((-26, 2, 17, 58 + bulge), belly)
    if rich:
        pen.ell((-22, 6, -6, 22), pal["belly_light"])
    for plate in range(int(prof["plates"])):
        py = 15.0 + plate * 9.4
        pen.arc((-23, py - 5, 14, py + 7), 15, 165, pal["belly_line"], 2.0)
    for cx_, cy_ in ((19.0, 8.0), (24.0, 17.0)):
        pen.arc((cx_ - 4, cy_ - 3, cx_ + 4, cy_ + 4), 195, 345, light, 2.0)
    if prof["crest"] >= 2:
        # adult forehead/chest ember gem
        gem = [(0.0, 30.0), (4.5, 37.0), (0.0, 44.0), (-4.5, 37.0)]
        pen.poly(gem, pal["iris"], ink, 1)
        pen.dot(0.0, 36.0, 1.4, pal["eye_white"])

    # ---- front feet (toes + claws, stride and lift from the walk pose) ---
    for side, phase_sign in ((-1, 1), (1, -1)):
        stride = swing * phase_sign * facing if walking else 0.0
        lifted = lift if (walking and stride > 0) else 0.0
        fx = side * 28.0 + (stride * 18.0 if walking else 0.0)
        fy_top = 48.0 - sq - lifted * 9.0
        fy_bot = 70.0 - sq - lifted * 9.0
        pen.ell((fx - 15, fy_top, fx + 15, fy_bot), body, ink, ow)
        pen.stroke([(fx - 5, fy_bot - 7), (fx - 5, fy_bot - 1)], ink, max(1, s(2)))
        pen.stroke([(fx + 5, fy_bot - 7), (fx + 5, fy_bot - 1)], ink, max(1, s(2)))
        for k in (-1, 0, 1):
            cxx = fx + k * 8.5
            claw = [(cxx - 2.5, fy_bot - 2), (cxx, fy_bot + 4.5), (cxx + 2.5, fy_bot - 2)]
            pen.poly(claw, bone, ink, mini)

    # ---- neck ------------------------------------------------------------
    pen.ell((-26, -44, 24, -2), shade, ink, ow)
    pen.ell((-20, -30, 14, -10), deep)

    # ---- head ------------------------------------------------------------
    HY = hy
    HX = hx
    pen.ell((HX - 38 * hf, HY - 72 * hf, HX + 38 * hf, HY - 2), body, ink, ow)
    pen.ell((HX + 16 * hf, HY - 58 * hf, HX + 36 * hf, HY - 16 * hf), shade)
    pen.arc((HX - 32 * hf, HY - 68 * hf, HX + 6 * hf, HY - 40 * hf), 200, 300, light, 3.0)

    # horns (curved, ribbed, stage-scaled)
    hh = float(prof["horn"])
    for side in (-1, 1):
        inner = (HX + side * 8.0, HY - 60.0 * hf)
        outer = (HX + side * (27.0 + 4.0 * hh), HY - 50.0 * hf)
        tip = (HX + side * (19.0 + 12.0 * hh), HY - 58.0 * hf - 28.0 * hh)
        pen.poly([inner, tip, outer], bone, ink, mini)
        if rich:
            mid_r = (_lerp(outer[0], tip[0], 0.72), _lerp(outer[1], tip[1], 0.72))
            mid_t = (_lerp(outer[0], tip[0], 0.22), _lerp(outer[1], tip[1], 0.22))
            pen.stroke([mid_t, mid_r], pal["bone_shade"], max(1, s(1.8)))
            pen.stroke([(_lerp(inner[0], tip[0], 0.35), _lerp(inner[1], tip[1], 0.35)),
                        (_lerp(inner[0], tip[0], 0.72), _lerp(inner[1], tip[1], 0.72))],
                       pal["bone_light"], max(1, s(1.8)))

    # ear/crest fins with a slow periodic flick
    flick = 2.2 * (max(0.0, math.sin(TAU * frame / (5.3 * fps))) ** 6)
    for side in (-1, 1):
        for k in range(int(prof["crest"])):
            base_y = HY - (46.0 - k * 11.0) * hf
            tip = (HX + side * (35.0 * hf + 9.0 + 4.0 * (1 - k) + flick),
                   base_y - 7.0 + k * 4.0)
            fin = [
                (HX + side * 31.0 * hf, base_y + 5.0),
                tip,
                (HX + side * 33.0 * hf, base_y - 5.0),
            ]
            pen.poly(fin, wing_edge, ink, mini)

    # hatchling eggshell cap
    if prof["shell"]:
        top = HY - 86.0 * hf
        rim = HY - 46.0 * hf
        cap = [
            (HX - 30, rim + 6), (HX - 33, HY - 68 * hf), (HX - 21, top + 4), (HX, top),
            (HX + 21, top + 4), (HX + 33, HY - 68 * hf), (HX + 30, rim + 6),
            (HX + 22, rim - 1), (HX + 15, rim + 7), (HX + 7, rim - 2), (HX, rim + 7),
            (HX - 8, rim - 2), (HX - 15, rim + 7), (HX - 22, rim - 1),
        ]
        pen.poly(cap, pal["egg"], ink, mini)
        pen.ell((HX + 10, HY - 68 * hf, HX + 26, HY - 50 * hf), pal["egg_shade"])
        pen.ell((HX - 24, HY - 78 * hf, HX - 11, HY - 64 * hf), pal["egg_light"])
        pen.stroke([(HX - 2, top + 3), (HX + 4, top + 10), (HX - 3, top + 16)], ink,
                   max(1, s(1.8)))

    # eyes, brows, blush
    ey = HY - 40.0 * hf
    exo = 14.0 * hf
    ew = 8.0 * float(prof["eye"])
    look = math.sin(TAU * frame / (7.0 * fps)) * 1.4
    for side in (-1, 1):
        _eye(pen, HX + side * exo, ey, ew, eye_mode, pal, look, side, ink)
    if brow == 1:
        for side in (-1, 1):
            ex = HX + side * exo
            pen.stroke([(ex - side * ew, ey - 7.5), (ex + side * ew * 0.9, ey - 3.8)], ink,
                       max(2, s(2.6)))
    elif brow == -1:
        for side in (-1, 1):
            ex = HX + side * exo
            pen.arc((ex - ew, ey - 14, ex + ew, ey - 4), 200, 340, ink, 2.0)
    if blush:
        for side in (-1, 1):
            bx = HX + side * 24.0 * hf
            by = HY - 24.0 * hf
            pen.stroke([(bx - 3.5, by + 1.5), (bx, by - 1.5)], pal["iris_dark"], max(2, s(2)))
            pen.stroke([(bx, by + 1.5), (bx + 3.5, by - 1.5)], pal["iris_dark"], max(2, s(2)))

    # muzzle, nostrils, mouth, fangs
    pen.ell((HX - 22 * hf, HY - 28 * hf, HX + 22 * hf, HY - 3), light)
    for side in (-1, 1):
        nx = HX + side * 9.0 * hf
        pen.ell((nx - 2, HY - 21 * hf, nx + 2, HY - 17 * hf), shade)
    my = HY - 13.0 * hf
    if mouth_mode == "smile":
        pen.arc((HX - 13, my - 4, HX + 13, my + 7), 10, 170, deep, 2.2)
        pen.poly([(HX - 11, my - 1), (HX - 7.5, my - 1), (HX - 9.2, my + 3.2)], bone)
        pen.poly([(HX + 11, my - 1), (HX + 7.5, my - 1), (HX + 9.2, my + 3.2)], bone)
    elif mouth_mode == "frown":
        pen.stroke([(HX - 12, my + 4), (HX + 12, my - 1)], deep, max(2, s(2.4)))
    elif mouth_mode == "sleep":
        pen.ell((HX - 3, my - 1, HX + 3, my + 5), deep)
    elif mouth_mode == "o":
        pen.ell((HX - 7, my - 2, HX + 7, my + 10), deep, ink, 1)
    else:  # open
        open_h = 2.5 + 11.5 * _clamp(mouth_open, 0.0, 1.0)
        pen.ell((HX - 12, my - 2, HX + 12, my + open_h), deep, ink, 1)
        if open_h > 8.0:
            pen.ell((HX - 6, my + open_h - 4.6, HX + 6, my + open_h - 0.6), pal["iris_dark"])
        pen.poly([(HX - 10, my - 1.5), (HX - 6.5, my - 1.5), (HX - 8.2, my + 2.8)], bone)
        pen.poly([(HX + 10, my - 1.5), (HX + 6.5, my - 1.5), (HX + 8.2, my + 2.8)], bone)

    # ---- forearms with claws --------------------------------------------
    for side in (-1, 1):
        sh_ = (side * 26.0, 12.0)
        if reaction == "eat":
            hold = _clamp(r_age / 0.25, 0.0, 1.0) * (1.0 - _clamp((r_prog - 0.86) / 0.14, 0.0, 1.0))
            hand = (_lerp(side * 23.0, side * 13.0, hold), _lerp(42.0, 19.0, hold))
            elbow = (side * 34.0, _lerp(28.0, 24.0, hold))
        elif reaction == "play":
            hand = (side * (36.0 + 3.5 * math.sin(r_age * 12.0 + side)), 6.0 - 7.0 * abs(math.sin(r_age * 9.0)))
            elbow = (side * 34.0, 20.0)
        elif reaction == "roar":
            hand = (side * 36.0, 45.0)
            elbow = (side * 37.0, 27.0)
        elif reaction == "tickle":
            hand = (side * (24.0 + 2.0 * math.sin(r_age * 30.0 + side)), 40.0)
            elbow = (side * 32.0, 27.0)
        elif reaction == "tantrum":
            hand = (side * 30.0, 12.0 - 3.0 * abs(math.sin(r_age * 16.0)))
            elbow = (side * 37.0, 25.0)
        elif scared:
            hand = (side * 19.0, 14.0)
            elbow = (side * 32.0, 24.0)
        elif walking:
            hand = (side * 23.0 + facing * swing * 3.5, 42.0 - facing * swing * 3.2)
            elbow = (side * 34.0, 28.0)
        else:
            hand = (side * 23.0, 42.0 + breath * 0.8)
            elbow = (side * 34.0, 28.0)
        pen.line([sh_, elbow], shade, 9.0, ink=ink, border=ow)
        pen.line([elbow, hand], body, 8.0, ink=ink, border=ow)
        # three little claws pointing away from the elbow
        dxh, dyh = hand[0] - elbow[0], hand[1] - elbow[1]
        length = math.hypot(dxh, dyh) or 1.0
        ux, uy = dxh / length, dyh / length
        px_, py_ = -uy, ux
        for k in (-1, 0, 1):
            bx_ = hand[0] + px_ * k * 3.0
            by_ = hand[1] + py_ * k * 3.0
            tip = (bx_ + ux * 6.0 + px_ * k * 1.2, by_ + uy * 6.0 + py_ * k * 1.2)
            pen.poly([(bx_ - px_ * 2.0, by_ - py_ * 2.0), tip, (bx_ + px_ * 2.0, by_ + py_ * 2.0)],
                     bone, ink, mini)

    return pen.bbox()


# --------------------------------------------------------------------------
# Reaction effects (drawn after the dragon, in front of everything)
# --------------------------------------------------------------------------

def draw_reaction_fx(pen, *, kind, age, seconds, state, pal, font):
    """Draw the particles / captions for a reaction; returns its bbox or None."""
    if kind not in REACTION_KINDS:
        return None
    r_age = max(0.0, float(age))
    r_sec = max(0.2, float(seconds or REACTION_SECONDS.get(kind, 1.5)))
    r_prog = _clamp(r_age / r_sec, 0.0, 1.0)
    before = list(pen.box)

    if kind == "eat":
        # berry travelling from the right into the mouth, shrinking per bite
        approach = _clamp(r_age / 0.3, 0.0, 1.0)
        bx = _lerp(44.0, 15.0, approach)
        by = _lerp(-2.0, -14.0, approach) + math.sin(r_age * 30.0) * 0.6 * approach
        bites = int(_clamp(r_prog / 0.86, 0.0, 0.999) * 4)
        leave = _clamp((r_prog - 0.86) / 0.14, 0.0, 1.0)
        radius = 7.5 * (1.0 - leave) - bites * 1.25
        if radius > 1.2:
            pen.ell((bx - radius, by - radius, bx + radius, by + radius), pal["hmph"], pal["ink"], 1)
            pen.dot(bx - radius * 0.35, by - radius * 0.35, max(0.8, radius * 0.22), pal["eye_white"])
            # leaf on top
            pen.poly([(bx + 0.5, by - radius), (bx + 5.5, by - radius - 3.5), (bx + 4.0, by - radius + 0.5)],
                     pal["base"], pal["ink"], 0)
            if bites:
                for k in range(bites):
                    pen.stroke([(bx + radius - 1.5, by - 2 + k * 2.5), (bx + radius + 1.5, by - 3 + k * 2.5)],
                               pal["ink"], max(1, pen.s(1.4)))
        # crumbs flung out of each chomp
        for k in range(3):
            born = 0.12 + k * 0.24
            dt = (r_prog - born) * r_sec
            if 0.0 <= dt <= 0.4:
                for j in range(4):
                    ang = -0.9 + j * 0.55 + k * 0.4
                    dist = 10.0 + dt * 70.0
                    cx_ = 15.0 + math.cos(ang) * dist
                    cy_ = -13.0 + math.sin(ang) * dist * 0.8
                    pen.dot(cx_, cy_, 1.3, pal["belly"] if j % 2 else pal["iris_dark"])
        # floating hearts
        for k, born in enumerate((0.18, 0.55)):
            dt = (r_prog - born) * r_sec
            if dt < 0.0 or r_prog >= 0.97:
                continue
            hx_ = (-22.0 if k else 20.0) + math.sin(dt * 6.0 + k) * 4.0
            hy_ = -74.0 - min(dt * 18.0, 12.0) - k * 4.0
            _heart(pen, hx_, hy_, 3.4 + 0.5 * math.sin(r_age * 10.0 + k), pal["hmph"])
        pen.text(30.0, -88.0, "Nom nom!", pal["caption"], font)

    elif kind == "play":
        # bouncing ball
        bx = 44.0 * math.sin(r_age * 7.4)
        bounce = abs(math.sin(r_age * 9.6))
        by = 48.0 - bounce * 36.0
        sq_ = 1.0 - 0.25 * (1.0 - bounce)
        pen.ell((bx - 6.0 / sq_, by - 6.0 * sq_, bx + 6.0 / sq_, by + 6.0 * sq_),
                pal["hmph"], pal["ink"], 1)
        pen.arc((bx - 4.0, by - 4.5, bx + 4.0, by + 4.5), 200, 340, pal["eye_white"], 1.6)
        if bounce < 0.18:
            for side in (-1, 1):
                pen.dot(bx + side * 8.5, 57.0, 2.0, pal["puff_shade"])
        # celebratory star sparkles
        for index in range(6):
            ang = index * (TAU / 6.0) + r_age * 2.4
            rx_ = math.cos(ang) * (52.0 + 8.0 * math.sin(r_age * 7.0 + index))
            ry_ = -18.0 + math.sin(ang) * (44.0 + 6.0 * math.cos(r_age * 5.0 + index))
            _star(pen, rx_, ry_, 3.0 + 1.5 * math.sin(r_age * 12.0 + index * 1.3) ** 2,
                  (pal["sparkle_a"], pal["sparkle_b"], pal["sparkle_c"], pal["sparkle_d"])[index % 4])
        pen.text(30.0, -90.0, "Wheee!", pal["caption"], font)

    elif kind == "roar":
        burst = _clamp((r_prog - 0.10) / 0.12, 0.0, 1.0) * (
            1.0 - _clamp((r_prog - 0.84) / 0.16, 0.0, 1.0)
        )
        if burst > 0.0:
            mouth = (22.0, -14.0)
            # sound rings fanning out to the right
            for k in range(3):
                rad = 13.0 + k * 9.0 + ((r_age * 26.0) % 9.0)
                pen.arc((mouth[0] - rad, mouth[1] - rad, mouth[0] + rad, mouth[1] + rad),
                        -42, 42, pal["iris"] if k != 1 else pal["iris_dark"], 2.6 - k * 0.4)
            # embers
            for index in range(7):
                tt = (r_age * 1.5 + index / 7.0) % 1.0
                ang = -0.75 + (index % 4) * 0.36
                fx_ = mouth[0] + 8.0 + math.cos(ang) * tt * 52.0
                fy_ = mouth[1] + math.sin(ang) * tt * 34.0 - 6.0 * tt
                pen.dot(fx_, fy_, 1.2 + 1.2 * (1.0 - tt),
                        (pal["iris"], pal["iris_dark"], pal["hmph"])[index % 3])
            # flame burst at the mouth
            pen.poly([(24.0, -18.0), (36.0 + 6.0 * burst, -22.0), (30.0, -10.0 + 3.0 * burst)],
                     pal["hmph"])
            pen.poly([(25.0, -16.0), (32.0 + 5.0 * burst, -18.0), (28.0, -11.0)], pal["iris"])
        pen.text(-22.0, -92.0, "RAWR!", pal["hmph"], font)

    elif kind == "tickle":
        colors = (pal["sparkle_a"], pal["sparkle_b"], pal["sparkle_c"], pal["sparkle_d"])
        for index in range(9):
            angle = index * (TAU / 9.0) + r_age * 2.2
            radius = 78.0 + 18.0 * math.sin(r_age * 6.0 + index)
            sx = math.cos(angle) * radius * 1.2
            sy = -10.0 + math.sin(angle) * radius * 0.78
            _star(pen, sx, sy, 3.0 + 3.0 * (0.5 + 0.5 * math.sin(r_age * 9.0 + index * 1.7)),
                  colors[index % len(colors)], max(2, pen.s(2)))
        for k in range(2):
            _heart(pen, (-30.0 if k else 26.0) + math.sin(r_age * 8.0 + k) * 3.0,
                   -70.0 - min(r_age * 10.0, 13.0) - k * 4.0, 2.6, pal["hmph"])

    elif kind == "tantrum":
        puff = (r_age * 12.0) % 14.0
        for side in (-1, 1):
            px_ = side * (70.0 + puff)
            py_ = -70.0 - puff * 0.5
            pen.dot(px_, py_, 6.5, pal["puff"])
            pen.dot(px_ + side * 8.0, py_ - 5.0, 4.0, pal["puff_shade"])
            # steam jets from the ears
            stamp = (r_age * 20.0 + (0 if side < 0 else 6)) % 12.0
            pen.dot(side * 44.0, -54.0 - stamp, 2.2 - stamp * 0.1, pal["puff_shade"])
        # stomp rings at the feet
        for side in (-1, 1):
            rad = 14.0 + (r_age * 26.0) % 8.0
            pen.arc((side * 28.0 - rad, 68.0 - rad * 0.45, side * 28.0 + rad, 68.0 + rad * 0.45),
                    200, 340, pal["puff_shade"], 2.0)
        pen.text(30.0, -84.0, "Hmph!", pal["hmph"], font)

    if pen.box == before:
        return None
    return pen.bbox()


def egg_progress(state):
    """Return 0..1 hatch progress (xp / hatchling threshold) for *state*."""
    try:
        thresholds = getattr(state, "_thresholds", None) or {}
        hatch = int(thresholds.get("hatchling", 5))
        xp = int(getattr(state, "xp", 0))
    except (TypeError, ValueError):
        return 0.0
    return _clamp(xp / float(max(1, hatch)), 0.0, 1.0)
