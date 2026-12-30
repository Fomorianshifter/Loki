"""Limited pixel-art palette shared by the Loki dragon, egg and props.

The sprite stays on a small fixed set of colours: one ink outline, four body
tones per mood, and shared cream, bone, wing and eye colours.  Keeping the
ramp here makes the frames consistent and anti-alias free; the backgrounds
keep their own palettes in `dragon.animation`.
"""

from __future__ import annotations

INK = (18, 22, 34)

SHARED = {
    "ink": INK,
    "belly": (228, 198, 134),
    "belly_light": (250, 230, 178),
    "belly_shade": (178, 142, 94),
    "belly_line": (122, 90, 68),
    "bone": (232, 196, 128),
    "bone_light": (255, 240, 202),
    "bone_shade": (178, 130, 80),
    "wing": (50, 104, 128),
    "wing_dark": (34, 74, 102),
    "wing_edge": (128, 194, 192),
    "wing_rib": (92, 156, 160),
    "eye_white": (248, 248, 240),
    "iris": (255, 208, 84),
    "iris_dark": (208, 132, 40),
    "iris_sleepy": (196, 176, 122),
    "pupil": (28, 28, 40),
    "glint": (255, 255, 240),
    "mouth": (40, 28, 44),
    "shadow": (14, 17, 28),
    "egg": (84, 198, 170),
    "egg_light": (130, 236, 206),
    "egg_shade": (62, 166, 148),
    "egg_crack": (28, 66, 66),
    "glow": (255, 206, 84),
    "caption": (255, 178, 72),
    "egg_caption": (255, 222, 140),
    "sparkle_a": (255, 240, 140),
    "sparkle_b": (255, 255, 255),
    "sparkle_c": (255, 190, 230),
    "sparkle_d": (170, 230, 255),
    "puff": (214, 214, 220),
    "puff_shade": (176, 176, 190),
    "hmph": (255, 120, 110),
}

BODY_RAMPS = {
    "happy": {
        "light": (140, 246, 184),
        "base": (76, 208, 134),
        "shade": (44, 150, 112),
        "deep": (26, 92, 84),
    },
    "content": {
        "light": (128, 214, 252),
        "base": (62, 166, 220),
        "shade": (38, 108, 176),
        "deep": (22, 66, 124),
    },
    "sleepy": {
        "light": (178, 162, 244),
        "base": (120, 106, 208),
        "shade": (80, 68, 160),
        "deep": (46, 38, 106),
    },
    "grumpy": {
        "light": (248, 144, 138),
        "base": (208, 86, 100),
        "shade": (154, 52, 80),
        "deep": (96, 30, 60),
    },
}

DEFAULT_MOOD = "content"

_PALETTES = {
    mood: {**SHARED, **ramp} for mood, ramp in BODY_RAMPS.items()
}


def palette_for(mood_name: str) -> dict:
    """Return the merged colour table for *mood_name* (defaults to content)."""
    return _PALETTES.get(mood_name, _PALETTES[DEFAULT_MOOD])
