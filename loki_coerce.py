"""Small value-coercion helpers shared by Loki's plugins and tools.

One copy each of as_float / as_int / truthy / clamp / table, so the plugins
and CLI tools do not re-implement the same guards file by file.
"""

from __future__ import annotations

import math


def as_float(value, default=0.0):
    """Finite float for value, else float(default); bools are never numbers."""
    if isinstance(value, bool):
        return float(default)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default)
    return number if math.isfinite(number) else float(default)


def as_int(value, default=0):
    """int for value (accepts "12", 12.9), else int(default); bools excluded."""
    if isinstance(value, bool):
        return int(default)
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return int(default)


def truthy(value, default=True):
    """True/False for booleans, numbers and yes/on/true style strings."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
        return bool(default)
    if value is None:
        return bool(default)
    return bool(value)


def clamp(value, low, high):
    """Keep value inside [low, high]."""
    if value < low:
        return low
    if value > high:
        return high
    return value


def table(data, *keys):
    """Follow nested dict keys; always return a dict ({} when missing)."""
    node = data
    for key in keys:
        if not isinstance(node, dict):
            return {}
        node = node.get(key)
    return node if isinstance(node, dict) else {}
