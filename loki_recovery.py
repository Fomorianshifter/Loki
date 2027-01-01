#!/usr/bin/env python3
"""Loki white-screen guard: on-TFT boot/error frames, safe mode, recovery CLI.

A Pi TFT with the backlight on but no frame written to /dev/fb0 shows a plain
white screen.  Loki used to go white whenever main.py died before its first
frame (broken config.toml, missing Pillow, a plugin raising in on_start) or
when every render failed: the compositor caught the exception, logged it to
the journal only, and nothing ever reached the panel.

This module adds the missing pieces - all best-effort, nothing raises out of
the drawing helpers:

* boot splash - the moment the display opens a splash frame is painted and a
  daemon thread keeps it counting seconds until the first real UI frame, so
  a hung plugin start shows "booting 0:47" instead of a white screen;
* error frame - an uncaught crash, or a UI that keeps failing to compose or
  write, paints a readable frame with the exception, the failing traceback
  frames and the recovery command;
* boot guard - consecutive crash boots are counted in <state_dir>/boot.json;
  after LOKI_MAX_FAILURES (default 3) the next boot enters safe mode
  automatically (<state_dir>/safe_mode.json);
* safe mode - no plugins, no web UI, no dragon: a diagnostic frame that
  repaints every second (last error, config status, IP, crash count, how to
  exit).  Deleting safe_mode.json (tools/loki_recover.sh --exit-safe) lets
  the same process resume a normal boot;
* CLI - python3 loki_recovery.py --status|--json|--enter-safe-mode|
  --exit-safe-mode|--reset-failures|--check-config|--paint ... used by
  tools/loki_recover.sh.

State lives in $LOKI_STATE_DIR or $XDG_DATA_HOME/loki (default
~/.local/share/loki - the same place the other plugins keep their state).
Pillow and the display module are imported lazily so main.py and the
test-suite can import this module on a headless box.
"""

from __future__ import annotations

import argparse
import functools
import json
import logging
import os
import signal
import socket
import sys
import threading
import time
import traceback
from pathlib import Path

logger = logging.getLogger("loki.recovery")

try:  # Pillow is optional on headless installs
    from PIL import Image, ImageDraw, ImageFont
except Exception:  # pragma: no cover - exercised only without Pillow
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]


# --------------------------------------------------------------------------
# Pillow-free raw frame fallback (5x7 bitmap font, RGB24)
# --------------------------------------------------------------------------
# Running under system python (e.g. sudo python main.py) may find no Pillow.
# The boot splash / crash / safe frames must still hit the framebuffer so the
# TFT never stays white: a tiny bitmap renderer produces raw RGB24 pixels and
# LokiDisplay.draw_raw_rgb packs them into the framebuffer pixel format.

_RAW_FONT = {
    "A": "01110/10001/10001/11111/10001/10001/10001",
    "B": "11110/10001/10001/11110/10001/10001/11110",
    "C": "01110/10001/10000/10000/10000/10001/01110",
    "D": "11110/10001/10001/10001/10001/10001/11110",
    "E": "11111/10000/10000/11110/10000/10000/11111",
    "F": "11111/10000/10000/11110/10000/10000/10000",
    "G": "01110/10001/10000/10111/10001/10001/01111",
    "H": "10001/10001/10001/11111/10001/10001/10001",
    "I": "11111/00100/00100/00100/00100/00100/11111",
    "J": "00111/00010/00010/00010/00010/10010/01100",
    "K": "10001/10010/10100/11000/10100/10010/10001",
    "L": "10000/10000/10000/10000/10000/10000/11111",
    "M": "10001/11011/10101/10101/10001/10001/10001",
    "N": "10001/11001/10101/10011/10001/10001/10001",
    "O": "01110/10001/10001/10001/10001/10001/01110",
    "P": "11110/10001/10001/11110/10000/10000/10000",
    "Q": "01110/10001/10001/10001/10101/10010/01101",
    "R": "11110/10001/10001/11110/10100/10010/10001",
    "S": "01111/10000/10000/01110/00001/00001/11110",
    "T": "11111/00100/00100/00100/00100/00100/00100",
    "U": "10001/10001/10001/10001/10001/10001/01110",
    "V": "10001/10001/10001/10001/10001/01010/00100",
    "W": "10001/10001/10001/10101/10101/10101/01010",
    "X": "10001/10001/01010/00100/01010/10001/10001",
    "Y": "10001/10001/01010/00100/00100/00100/00100",
    "Z": "11111/00001/00010/00100/01000/10000/11111",
    "0": "01110/10001/10011/10101/11001/10001/01110",
    "1": "00100/01100/00100/00100/00100/00100/01110",
    "2": "01110/10001/00001/00010/00100/01000/11111",
    "3": "11110/00001/00001/01110/00001/00001/11110",
    "4": "00010/00110/01010/10010/11111/00010/00010",
    "5": "11111/10000/11110/00001/00001/10001/01110",
    "6": "00110/01000/10000/11110/10001/10001/01110",
    "7": "11111/00001/00010/00100/01000/01000/01000",
    "8": "01110/10001/10001/01110/10001/10001/01110",
    "9": "01110/10001/10001/01111/00001/00010/01100",
    " ": "00000/00000/00000/00000/00000/00000/00000",
    ".": "00000/00000/00000/00000/00000/00110/00110",
    ",": "00000/00000/00000/00000/00110/00100/01000",
    ":": "00000/00110/00110/00000/00110/00110/00000",
    ";": "00000/00110/00110/00000/00110/00100/01000",
    "!": "00100/00100/00100/00100/00100/00000/00100",
    "?": "01110/10001/00001/00010/00100/00000/00100",
    "/": "00001/00010/00010/00100/01000/01000/10000",
    "-": "00000/00000/00000/11111/00000/00000/00000",
    "_": "00000/00000/00000/00000/00000/00000/11111",
    "(": "00010/00100/01000/01000/01000/00100/00010",
    ")": "01000/00100/00010/00010/00010/00100/01000",
    "[": "01110/01000/01000/01000/01000/01000/01110",
    "]": "01110/00010/00010/00010/00010/00010/01110",
    "+": "00000/00100/00100/11111/00100/00100/00000",
    "=": "00000/00000/11111/00000/11111/00000/00000",
    "<": "00010/00100/01000/10000/01000/00100/00010",
    ">": "01000/00100/00010/00001/00010/00100/01000",
    "*": "00000/10101/01110/11111/01110/10101/00000",
    "#": "01010/11111/01010/01010/11111/01010/00000",
    "%": "11001/11010/00010/00100/01000/01011/10011",
    "'": "00100/00100/01000/00000/00000/00000/00000",
    '"': "01010/01010/01010/00000/00000/00000/00000",
    "|": "00100/00100/00100/00100/00100/00100/00100",
    "&": "01100/10010/10100/01000/10101/10010/01101",
}
_RAW_GLYPHS = {}
for _ch, _rows in _RAW_FONT.items():
    _parts = _rows.split("/")
    _RAW_GLYPHS[_ch] = [[c == "1" for c in row] for row in _parts]


class RawFrame:
    """Pillow-free recovery frame: raw RGB24 pixels for display.draw_raw_rgb."""

    __slots__ = ("width", "height", "rgb")

    def __init__(self, width, height, rgb):
        self.width = int(width)
        self.height = int(height)
        self.rgb = bytes(rgb)

    @property
    def size(self):
        return (self.width, self.height)


def _raw_fill(buf, width, height, x0, y0, x1, y1, color):
    x0 = max(0, int(x0)); y0 = max(0, int(y0))
    x1 = min(int(width), int(x1)); y1 = min(int(height), int(y1))
    if x1 <= x0 or y1 <= y0:
        return
    row = bytes(color) * (x1 - x0)
    stride = width * 3
    for y in range(y0, y1):
        start = y * stride + x0 * 3
        buf[start:start + len(row)] = row


def _raw_glyph(buf, width, height, x, y, ch, color, scale):
    glyph = _RAW_GLYPHS.get(ch)
    if glyph is None:
        glyph = _RAW_GLYPHS["?"]
    for gy, row in enumerate(glyph):
        for gx, on in enumerate(row):
            if on:
                px = x + gx * scale
                py = y + gy * scale
                if 0 <= px <= width - scale and 0 <= py <= height - scale:
                    _raw_fill(buf, width, height, px, py, px + scale, py + scale, color)


def _raw_text(buf, width, height, x, y, text, color, scale=1):
    cx = int(x)
    cy = int(y)
    advance = 6 * scale
    for ch in str(text or "").upper():
        _raw_glyph(buf, width, height, cx, cy, ch, color, scale)
        cx += advance
    return cx


def _raw_text_width(text, scale=1):
    return len(str(text or "")) * 6 * scale


def _raw_wrap_lines(text, cols):
    """Wrap *text* into at most cols uppercase characters per line."""
    raw = " ".join(str(text if text is not None else "").replace("\r", " ").replace("\n", " ").split()).upper()
    if not raw:
        return []
    cols = max(4, int(cols))
    rows = []
    line = ""
    for word in raw.split(" "):
        while len(word) > cols:
            if line:
                rows.append(line)
                line = ""
            rows.append(word[:cols])
            word = word[cols:]
        candidate = word if not line else line + " " + word
        if len(candidate) <= cols:
            line = candidate
        else:
            if line:
                rows.append(line)
            line = word
    if line:
        rows.append(line)
    return rows


def _raw_boot_frame(elapsed, width, height, stage):
    width = max(64, int(width or DEFAULT_WIDTH))
    height = max(48, int(height or DEFAULT_HEIGHT))
    buf = bytearray(bytes((6, 8, 12)) * (width * height))
    accent = (70, 200, 255)
    bar = max(2, height // 100)
    _raw_fill(buf, width, height, 0, 0, width, bar, accent)
    _raw_fill(buf, width, height, 0, height - bar, width, height, accent)
    scale_big = max(2, min(5, width // 100))
    title = "LOKI"
    tx = max(2, (width - _raw_text_width(title, scale_big)) // 2)
    _raw_text(buf, width, height, tx, int(height * 0.12), title, WHITE, scale_big)
    dots = "." * (1 + int(max(0.0, float(elapsed)) * 2) % 3)
    boot = "BOOTING" + dots
    scale = max(1, min(3, width // 160 + 1))
    bx = max(2, (width - _raw_text_width(boot, scale)) // 2)
    _raw_text(buf, width, height, bx, int(height * 0.36), boot, accent, scale)
    info = "%s - %s" % (stage, format_duration(elapsed))
    cols = max(8, (width - 8) // 6)
    rows = _raw_wrap_lines(info, cols)
    _raw_text(buf, width, height, 4, int(height * 0.50), rows[0] if rows else "", (200, 220, 235), 1)
    bar_x0, bar_x1 = int(width * 0.12), int(width * 0.88)
    bar_y = int(height * 0.66)
    bar_h = max(6, height // 40)
    _raw_fill(buf, width, height, bar_x0 - 1, bar_y - 1, bar_x1 + 1, bar_y + bar_h + 1, (70, 90, 110))
    _raw_fill(buf, width, height, bar_x0, bar_y, bar_x1, bar_y + bar_h, (14, 20, 28))
    frac = 0.06 + 0.9 * min(1.0, max(0.0, float(elapsed)) / max(1.0, DEFAULT_FIRST_FRAME_TIMEOUT))
    fill_w = int((bar_x1 - bar_x0) * frac)
    if fill_w > 0:
        _raw_fill(buf, width, height, bar_x0, bar_y, bar_x0 + fill_w, bar_y + bar_h, accent)
    note = "RAW FRAME - PILLOW NOT INSTALLED FOR THIS PYTHON"
    if _raw_text_width(note, 1) <= width - 8:
        nx = max(2, (width - _raw_text_width(note, 1)) // 2)
        _raw_text(buf, width, height, nx, int(height * 0.80), note, (140, 160, 180), 1)
    return RawFrame(width, height, buf)


def _raw_error_frame(title, error, frames, info, width, height):
    width = max(64, int(width or DEFAULT_WIDTH))
    height = max(48, int(height or DEFAULT_HEIGHT))
    buf = bytearray(bytes(BG) * (width * height))
    header_h = max(20, min(40, height // 10))
    _raw_fill(buf, width, height, 0, 0, width, header_h, ERROR_RED)
    tscale = max(1, min(3, height // 150 + 1))
    cols_header = max(8, (width - 8) // (6 * tscale))
    title_text = " ".join(str(title or "LOKI ERROR").upper().split())[: cols_header]
    _raw_text(buf, width, height, 4, max(1, (header_h - 7 * tscale) // 2), title_text, WHITE, tscale)

    info = info if isinstance(info, dict) else {}
    recover = _repo_hint(info)
    footer = []
    ip = str(info.get("ip") or "")
    web = str(info.get("web") or "")
    if ip or web:
        footer.append(((("ip %s" % ip) if ip else "") + (("   web " + web) if web else "")), DIM)
    footer.append(("fix:   sudo bash " + recover, CYAN))
    footer.append(("safe:  sudo bash " + recover + " --safe", CYAN))
    footer.append(("logs:  sudo journalctl -u loki.service -n 50", CYAN))
    if info.get("safe_armed"):
        footer.append(("next boot: SAFE MODE - --exit-safe cancels", WARN))
    cols = max(10, (width - 8) // 6)
    footer_rows = []
    for text, color in footer:
        for row in _raw_wrap_lines(text, cols):
            footer_rows.append((row, color))
    line_step = 11
    footer_h = min(height // 3, len(footer_rows) * line_step + 6)
    footer_top = max(header_h + 10, height - footer_h)
    _raw_fill(buf, width, height, 0, footer_top - 1, width, height, (20, 16, 22))
    _raw_fill(buf, width, height, 0, footer_top - 1, width, footer_top, (70, 60, 70))
    fy = footer_top + 2
    shown = 0
    max_footer_rows = max(1, (height - footer_top - 2) // line_step)
    for row, color in footer_rows:
        if shown >= max_footer_rows:
            break
        _raw_text(buf, width, height, 4, fy, row, color, 1)
        fy += line_step
        shown += 1

    y = header_h + 4
    body_bottom = footer_top - 4
    max_body_rows = max(1, (body_bottom - y) // 10)
    error_rows = _raw_wrap_lines(error or "unknown error", cols)
    body = list(error_rows)
    frames_text = frames if isinstance(frames, str) else " <- ".join(str(f) for f in (frames or []))
    if frames_text:
        body += _raw_wrap_lines("at " + frames_text, cols)
    if info.get("when"):
        body += _raw_wrap_lines(str(info.get("when")), cols)
    if info.get("config_ok") is False and info.get("config_error"):
        body += _raw_wrap_lines("config: " + str(info.get("config_error")), cols)
    if info.get("pillow") is False:
        body += _raw_wrap_lines(
            "PILLOW MISSING FOR " + str(info.get("interpreter") or "this python")
            + " - USE .VENV/BIN/PYTHON3 MAIN.PY (MAIN.PY RE-EXECS IT AUTOMATICALLY)",
            cols,
        )
    is_error_row = set(range(len(error_rows)))
    for idx, row in enumerate(body):
        if y + 9 > body_bottom or idx >= max_body_rows:
            break
        color = WARN if idx in is_error_row else (205, 205, 215)
        _raw_text(buf, width, height, 4, y, row, color, 1)
        y += 10
    return RawFrame(width, height, buf)


def _raw_safe_frame(info, width, height):
    width = max(64, int(width or DEFAULT_WIDTH))
    height = max(48, int(height or DEFAULT_HEIGHT))
    buf = bytearray(bytes((8, 12, 18)) * (width * height))
    info = info if isinstance(info, dict) else {}
    header_h = max(20, min(40, height // 10))
    _raw_fill(buf, width, height, 0, 0, width, header_h, SAFE_AMBER)
    tscale = max(1, min(3, height // 150 + 1))
    _raw_text(buf, width, height, 4, max(1, (header_h - 7 * tscale) // 2), "LOKI SAFE MODE", (12, 12, 12), tscale)
    cols = max(10, (width - 8) // 6)
    recover = _repo_hint(info)
    footer = [
        ("exit:  sudo bash " + recover + " --exit-safe", CYAN),
        ("logs:  sudo journalctl -u loki.service -n 50", CYAN),
        ("up %s   %s   repaint 1s" % (format_duration(info.get("uptime", 0)), info.get("when", "")), DIM),
    ]
    footer_rows = []
    for text, color in footer:
        footer_rows.extend((row, color) for row in _raw_wrap_lines(text, cols))
    line_step = 11
    footer_h = min(height // 3, len(footer_rows) * line_step + 6)
    footer_top = max(header_h + 10, height - footer_h)
    _raw_fill(buf, width, height, 0, footer_top - 1, width, height, (14, 20, 28))
    _raw_fill(buf, width, height, 0, footer_top - 1, width, footer_top, (60, 72, 86))
    fy = footer_top + 2
    for row, color in footer_rows:
        if fy + 9 > height:
            break
        _raw_text(buf, width, height, 4, fy, row, color, 1)
        fy += line_step
    y = header_h + 4
    body = [("PLUGINS ARE OFF - RAW FRAME (PILLOW MISSING)", WHITE)]
    error = info.get("last_error") or info.get("safe_error") or "(no error recorded yet)"
    for row in _raw_wrap_lines("last error: " + str(error), cols)[:3]:
        body.append((row, WARN))
    frames = info.get("last_error_frames") or ""
    if frames:
        for row in _raw_wrap_lines("at " + str(frames), cols)[:1]:
            body.append((row, (205, 205, 215)))
    body.append(("crashes in a row: %s/%s   safe: %s" % (
        info.get("failures", "?"), info.get("max_failures", "?"),
        info.get("safe_reason") or "manual"), (205, 205, 215)))
    if info.get("config_ok") is False:
        for row in _raw_wrap_lines("config: BROKEN - " + str(info.get("config_error") or ""), cols)[:2]:
            body.append((row, (255, 140, 140)))
    elif info.get("config_ok"):
        for row in _raw_wrap_lines("config: OK - " + str(info.get("config_path") or ""), cols)[:1]:
            body.append((row, GOOD_GREEN))
    ip = str(info.get("ip") or "")
    web = str(info.get("web") or "")
    if ip or web:
        net = (("ip %s" % ip) if ip else "ip: offline") + (("   web " + web) if web else "")
        for row in _raw_wrap_lines(net, cols)[:1]:
            body.append((row, (180, 225, 245)))
    for text, color in body:
        if y + 9 > footer_top - 2:
            break
        _raw_text(buf, width, height, 4, y, text, color, 1)
        y += 10
    return RawFrame(width, height, buf)


def paint_frame(display, image):
    """Draw a Pillow image or a RawFrame through *display*; never raises."""
    if image is None or display is None:
        return False
    if isinstance(image, RawFrame):
        fn = getattr(display, "draw_raw_rgb", None)
        if not callable(fn):
            return False
        try:
            return bool(fn(image.rgb, image.width, image.height))
        except Exception:
            logger.debug("raw recovery frame paint failed", exc_info=True)
            return False
    draw = getattr(display, "draw_frame", None)
    if not callable(draw):
        return False
    try:
        return bool(draw(image))
    except Exception:
        logger.debug("recovery frame paint failed", exc_info=True)
        return False

DEFAULT_WIDTH = 480
DEFAULT_HEIGHT = 320
DEFAULT_HEALTHY_AFTER = 20.0
DEFAULT_MAX_FAILURES = 3
DEFAULT_FIRST_FRAME_TIMEOUT = 25.0
DEFAULT_RENDER_FAIL_GRACE = 2.0
DEFAULT_ERROR_FRAME_INTERVAL = 5.0
DEFAULT_SAFE_REPAINT = 1.0

BOOT_FILE = "boot.json"
SAFE_FLAG_NAME = "safe_mode.json"
LAST_ERROR_NAME = "last_error.json"
LOG_NAME = "recovery.log"

WHITE = (245, 245, 245)
BG = (14, 10, 12)
ERROR_RED = (196, 36, 48)
SAFE_AMBER = (232, 164, 24)
GOOD_GREEN = (110, 226, 150)
CYAN = (120, 210, 240)
DIM = (150, 155, 170)
WARN = (255, 214, 102)

_ACTIVE = None  # type: RecoverySession | None
_IP_CACHE = {"at": -1e9, "ip": ""}
_FONT_CACHE = {}


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def _short(text, limit=200):
    text = "" if text is None else str(text)
    text = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    if len(text) > limit:
        return text[: max(0, limit - 3)] + "..."
    return text


def exc_text(exc):
    """TypeName: message for an exception or a plain string."""
    if exc is None:
        return ""
    if isinstance(exc, str):
        return _short(exc, 300)
    try:
        return _short("%s: %s" % (type(exc).__name__, exc), 300)
    except Exception:
        return type(exc).__name__


def format_duration(seconds):
    """0:12, 1:02:03 - compact elapsed time for the splash/safe frames."""
    try:
        total = int(max(0, float(seconds)))
    except (TypeError, ValueError):
        total = 0
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return "%d:%02d:%02d" % (hours, minutes, secs)
    return "%d:%02d" % (minutes, secs)


def _as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _env_truthy(name, env=None):
    env = os.environ if env is None else env
    return str(env.get(name, "") or "").strip().lower() in ("1", "true", "yes", "on")


def _env_float(name, default, env=None):
    env = os.environ if env is None else env
    raw = env.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _env_int(name, default, env=None):
    env = os.environ if env is None else env
    raw = env.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------
# State files
# --------------------------------------------------------------------------

def state_dir(env=None):
    """Where the boot guard, safe flag and crash report live."""
    env = os.environ if env is None else env
    override = str(env.get("LOKI_STATE_DIR", "") or "").strip()
    if override:
        return Path(override).expanduser()
    xdg = str(env.get("XDG_DATA_HOME", "") or "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "share"
    return base / "loki"


def repo_dir():
    return Path(__file__).resolve().parent


def chown_state_dir(directory=None, env=None):
    """Give state files created under sudo back to the invoking user.

    Best effort, never raises; returns the number of entries chowned.
    """
    env = os.environ if env is None else env
    if os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() != 0:
        return 0
    uid_raw = env.get("LOKI_SUDO_UID") or env.get("SUDO_UID")
    gid_raw = env.get("LOKI_SUDO_GID") or env.get("SUDO_GID")
    try:
        uid = int(uid_raw)
    except (TypeError, ValueError):
        return 0
    try:
        gid = int(gid_raw) if gid_raw not in (None, "") else uid
    except (TypeError, ValueError):
        gid = uid
    directory = Path(directory) if directory is not None else state_dir(env)
    changed = 0
    try:
        entries = [directory]
        if directory.is_dir():
            entries.extend(directory.rglob("*"))
        for entry in entries:
            try:
                info = os.stat(entry, follow_symlinks=False)
                if info.st_uid == 0:
                    os.chown(entry, uid, gid)
                    changed += 1
            except OSError:
                pass
    except OSError:
        pass
    return changed


def config_path(path=None, env=None):
    if path:
        return Path(str(path)).expanduser()
    env = os.environ if env is None else env
    override = str(env.get("LOKI_CONFIG_PATH", "") or "").strip()
    if override:
        return Path(override).expanduser()
    return repo_dir() / "config.toml"


def _atomic_write_json(path, data):
    path = Path(path)
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp%d" % os.getpid())
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True, default=str), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except (OSError, TypeError, ValueError):
        logger.debug("could not write %s", path, exc_info=True)
        try:
            if tmp is not None and tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        return False


def _read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _default_guard():
    return {
        "version": 1,
        "boots": 0,
        "failures": 0,
        "healthy": False,
        "safe_mode": False,
        "last_boot_at": None,
        "last_good_at": None,
        "last_error": None,
        "last_error_at": None,
        "safe_armed_at": None,
        "updated": None,
    }


def load_guard(directory=None):
    """Load boot.json; missing/corrupt files start from defaults."""
    directory = Path(directory) if directory is not None else state_dir()
    state = _default_guard()
    raw = _read_json(directory / BOOT_FILE)
    if not isinstance(raw, dict):
        return state
    state["boots"] = max(0, _as_int(raw.get("boots"), 0))
    state["failures"] = max(0, _as_int(raw.get("failures"), 0))
    state["healthy"] = bool(raw.get("healthy", False))
    state["safe_mode"] = bool(raw.get("safe_mode", False))
    for key in ("last_boot_at", "last_good_at", "last_error_at", "safe_armed_at", "updated"):
        if raw.get(key) is not None:
            state[key] = _as_float(raw.get(key), 0.0)
    if raw.get("last_error") is not None:
        state["last_error"] = str(raw.get("last_error"))[:300]
    return state


def read_safe_flag(directory=None):
    """The safe-mode flag dict, or None when safe mode is not armed."""
    directory = Path(directory) if directory is not None else state_dir()
    data = _read_json(Path(directory) / SAFE_FLAG_NAME)
    if data is None:
        # An empty / hand-created file still means "safe mode".
        try:
            path = Path(directory) / SAFE_FLAG_NAME
            if path.is_file():
                return {"reason": "manual", "created": time.time()}
        except OSError:
            pass
    return data


def write_safe_flag(directory=None, reason="manual", error="", extra=None):
    directory = Path(directory) if directory is not None else state_dir()
    payload = {
        "reason": str(reason or "manual"),
        "error": _short(error or "", 300),
        "created": time.time(),
        "when": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if isinstance(extra, dict):
        payload.update(extra)
    return _atomic_write_json(Path(directory) / SAFE_FLAG_NAME, payload)


def clear_safe_flag(directory=None):
    directory = Path(directory) if directory is not None else state_dir()
    path = Path(directory) / SAFE_FLAG_NAME
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def write_last_error(directory, payload):
    """Persist the latest error for loki_recover.sh --logs and the frame."""
    directory = Path(directory) if directory is not None else state_dir()
    data = dict(payload or {})
    data.setdefault("time", time.time())
    data.setdefault("when", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(data["time"])))
    data.setdefault("pid", os.getpid())
    if "error" in data:
        data["error"] = _short(data.get("error"), 400)
    ok = _atomic_write_json(Path(directory) / LAST_ERROR_NAME, data)
    try:
        Path(directory).mkdir(parents=True, exist_ok=True)
        with open(Path(directory) / LOG_NAME, "a", encoding="utf-8") as handle:
            handle.write("%s %s %s\n" % (
                data.get("when", ""),
                data.get("source", "error"),
                _short(data.get("error", ""), 300),
            ))
    except OSError:
        pass
    return ok


def read_last_error(directory=None):
    directory = Path(directory) if directory is not None else state_dir()
    return _read_json(Path(directory) / LAST_ERROR_NAME)


def frame_summary(tb_text, limit=3):
    """Turn a traceback into file.py:123 in fn <- ... (last frames)."""
    entries = []
    for line in str(tb_text or "").splitlines():
        line = line.strip()
        if not line.startswith('File "'):
            continue
        try:
            path, rest = line[6:].split('"', 1)
            parts = [part.strip() for part in rest.split(",")]
            lineno = ""
            func = ""
            for part in parts:
                if part.startswith("line "):
                    lineno = part[5:].strip()
                elif part.startswith("in "):
                    func = part[3:]
            name = path.replace("\\", "/").rsplit("/", 1)[-1]
            entry = "%s:%s in %s" % (name, lineno or "?", func or "?")
        except Exception:
            continue
        if entry not in entries:
            entries.append(entry)
    return " <- ".join(entries[-limit:]) if entries else ""


# --------------------------------------------------------------------------
# Environment facts shown on the frames
# --------------------------------------------------------------------------

def local_ip(refresh=False):
    """Best-effort non-loopback IPv4; cached 30 s.  Never raises."""
    now = time.monotonic()
    if not refresh and (now - _IP_CACHE["at"]) < 30.0:
        return _IP_CACHE["ip"]
    ip = ""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("10.255.255.255", 1))
            candidate = sock.getsockname()[0]
            if candidate and not candidate.startswith("127."):
                ip = candidate
        finally:
            sock.close()
    except OSError:
        pass
    if not ip:
        try:
            candidate = socket.gethostbyname(socket.gethostname())
            if candidate and not candidate.startswith("127."):
                ip = candidate
        except OSError:
            pass
    _IP_CACHE["at"] = now
    _IP_CACHE["ip"] = ip
    return ip


def load_config_tolerant(path=None):
    """Return (config, error, path); never raises."""
    target = config_path(path)
    try:
        import tomllib
    except Exception:
        return None, "tomllib unavailable (needs Python 3.11+)", target
    try:
        with open(target, "rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError:
        return None, "config not found: %s" % target, target
    except Exception as exc:
        return None, "%s: %s" % (type(exc).__name__, exc), target
    if not isinstance(data, dict):
        return None, "config.toml is not a table", target
    return data, None, target


def config_status(path=None, config=None):
    target = config_path(path)
    if config is None:
        cfg, err, _ = load_config_tolerant(target)
        if err is not None:
            return {"ok": False, "error": _short(err, 240), "path": str(target)}
        config = cfg
    if not isinstance(config, dict):
        return {"ok": False, "error": "config.toml is not a table", "path": str(target)}
    return {"ok": True, "error": "", "path": str(target)}


def web_url(config, ip=""):
    try:
        ui = config.get("ui") if isinstance(config, dict) else None
        web = ui.get("web") if isinstance(ui, dict) else None
        if not isinstance(web, dict) or not web.get("enabled", False):
            return ""
        host = str(web.get("address") or "").strip()
        if host in ("", "0.0.0.0", "::", "*"):
            host = ip or "127.0.0.1"
        return "http://%s:%s" % (host, web.get("port", 8082))
    except Exception:
        return ""


def display_settings(config=None):
    """Display kwargs for init_display, from the merged config sections."""
    merged = {
        "width": DEFAULT_WIDTH,
        "height": DEFAULT_HEIGHT,
        "pixel_format": "RGB565",
        "framebuffer_path": "auto",
        "window": False,
    }
    if isinstance(config, dict):
        ui = config.get("ui")
        plugins = config.get("plugins")
        sections = [
            config.get("display"),
            ui.get("display") if isinstance(ui, dict) else None,
            plugins.get("display") if isinstance(plugins, dict) else None,
        ]
        from_config = {}
        # main.py's _display_config order: [display] -> [ui.display] -> [plugins.display]
        for section in sections:
            if isinstance(section, dict):
                for key, value in section.items():
                    if value is not None:
                        from_config[key] = value
        merged.update(from_config)
        dragon = config.get("dragon")
        anim = dragon.get("animation") if isinstance(dragon, dict) else None
        if isinstance(anim, dict) and "fps" in anim and "fps" not in from_config:
            merged["fps"] = anim.get("fps")
    return merged


def open_display(config=None, config_path_value=None):
    """Open Loki's framebuffer display for a recovery frame; None on failure."""
    try:
        here = str(repo_dir())
        if here not in sys.path:
            # main.py puts the repo root on sys.path; a standalone CLI run
            # (python loki_recovery.py) only has the script dir, so add it.
            sys.path.insert(0, here)
        import display as display_module
    except Exception:
        logger.debug("display module unavailable", exc_info=True)
        return None
    if config is None:
        cfg, _err, _p = load_config_tolerant(config_path_value)
        if isinstance(cfg, dict):
            config = cfg
    try:
        return display_module.init_display(display_settings(config))
    except Exception:
        logger.debug("opening recovery display failed", exc_info=True)
        return None


# --------------------------------------------------------------------------
# Frame drawing (Pillow)
# --------------------------------------------------------------------------

def _load_font(size):
    size = max(6, int(size))
    font = _FONT_CACHE.get(size)
    if font is not None:
        return font
    font = None
    if ImageFont is not None:
        for name in (
            "DejaVuSans.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ):
            try:
                font = ImageFont.truetype(name, size)
                break
            except Exception:
                font = None
        if font is None:
            try:
                font = ImageFont.load_default(size=size)
            except TypeError:
                try:
                    font = ImageFont.load_default()
                except Exception:  # pragma: no cover
                    font = None
            except Exception:  # pragma: no cover
                font = None
    _FONT_CACHE[size] = font
    return font


def _text_width(draw, text, font):
    try:
        return int(draw.textlength(str(text), font=font))
    except Exception:
        try:
            box = font.getbbox(str(text))
            return int(box[2] - box[0])
        except Exception:
            return len(str(text)) * 7


def wrap_text(draw, text, font, max_px, max_lines=None):
    """Wrap text to max_px pixels; hard-break long tokens."""
    text = " ".join(("" if text is None else str(text)).split())
    if not text:
        return []
    max_px = max(8, int(max_px))
    words = text.split(" ")
    lines = []
    current = ""
    for word in words:
        candidate = word if not current else current + " " + word
        if _text_width(draw, candidate, font) <= max_px:
            current = candidate
            continue
        if current:
            lines.append(current)
            current = ""
        while _text_width(draw, word, font) > max_px and len(word) > 1:
            cut = len(word)
            while cut > 1 and _text_width(draw, word[:cut], font) > max_px:
                cut -= 1
            lines.append(word[:cut])
            word = word[cut:]
        current = word
    if current:
        lines.append(current)
    if max_lines is not None and len(lines) > max_lines:
        lines = lines[: max(1, int(max_lines))]
        last = lines[-1]
        while last and _text_width(draw, last + "...", font) > max_px:
            last = last[:-1]
        lines[-1] = last + "..."
    return lines


def _scale(width, height):
    try:
        return max(0.45, min(2.5, min(int(width) / 480.0, int(height) / 320.0)))
    except Exception:
        return 1.0


def _frame_canvas(width, height, background=BG):
    width = max(64, int(width or DEFAULT_WIDTH))
    height = max(48, int(height or DEFAULT_HEIGHT))
    img = Image.new("RGB", (width, height), background)
    return img, ImageDraw.Draw(img), width, height


def _font_set(width, height):
    s = _scale(width, height)
    sizes = {
        "title": max(9, int(round(15 * s))),
        "body": max(8, int(round(13 * s))),
        "small": max(7, int(round(11 * s))),
    }
    fonts = {key: _load_font(size) for key, size in sizes.items()}
    lines = {key: max(9, int(round(size * 1.42))) for key, size in sizes.items()}
    return fonts, lines, s


def _repo_hint(info):
    repo = str((info or {}).get("repo") or "/opt/loki").replace("\\", "/").rstrip("/")
    if len(repo) > 26:
        repo = "..." + repo[-23:]
    return repo + "/tools/loki_recover.sh"


def _badge(draw, width, text, font, line_h, header_h, fill):
    if not text:
        return
    text = _short(text, 30)
    tw = _text_width(draw, text, font)
    x = max(4, int(width) - tw - 6)
    y = max(1, (int(header_h) - int(line_h)) // 2)
    draw.text((x, y), text, font=font, fill=fill)


def build_boot_frame(elapsed, width=DEFAULT_WIDTH, height=DEFAULT_HEIGHT, stage="starting plugins"):
    """The splash shown while plugins load.  Animates with elapsed."""
    if Image is None or ImageDraw is None:
        return _raw_boot_frame(elapsed, width, height, stage)
    img, draw, width, height = _frame_canvas(width, height, (6, 8, 12))
    fonts, lines, s = _font_set(width, height)
    accent = (70, 200, 255)
    draw.rectangle([0, 0, width, max(2, int(3 * s))], fill=accent)
    draw.rectangle([0, height - max(2, int(3 * s)), width, height], fill=accent)

    big = _load_font(max(14, int(height * 0.16)))

    def centered(text, font, y, fill):
        tw = _text_width(draw, text, font)
        draw.text((max(2, (width - tw) // 2), int(y)), text, font=font, fill=fill)

    centered("LOKI", big, height * 0.16, WHITE)
    dots = "." * (1 + int(max(0.0, float(elapsed)) * 2) % 3)
    centered("booting" + dots, fonts["title"], height * 0.40, accent)
    centered("%s  -  %s" % (stage, format_duration(elapsed)), fonts["small"], height * 0.52, (200, 220, 235))

    # Crawling progress bar: proves the process is alive even while a plugin's
    # on_start blocks the main thread (the splash thread keeps repainting).
    bar_x0, bar_x1 = int(width * 0.15), int(width * 0.85)
    bar_y = int(height * 0.66)
    bar_h = max(6, int(8 * s))
    draw.rectangle([bar_x0, bar_y, bar_x1, bar_y + bar_h], outline=(70, 90, 110))
    frac = 0.06 + 0.9 * min(1.0, max(0.0, float(elapsed)) / max(1.0, DEFAULT_FIRST_FRAME_TIMEOUT))
    fill_w = int((bar_x1 - bar_x0 - 2) * frac)
    if fill_w > 0:
        draw.rectangle([bar_x0 + 1, bar_y + 1, bar_x0 + 1 + fill_w, bar_y + bar_h - 1], fill=accent)

    centered("no white screen - this frame repaints every second", fonts["small"], height * 0.79, (140, 160, 180))
    return img


def build_error_frame(title, error, frames="", info=None, width=DEFAULT_WIDTH, height=DEFAULT_HEIGHT):
    """High-contrast crash/screen-error frame for the 480x320 TFT."""
    if Image is None or ImageDraw is None:
        return _raw_error_frame(title, error, frames, info, width, height)
    info = info if isinstance(info, dict) else {}
    img, draw, width, height = _frame_canvas(width, height, BG)
    fonts, lines, s = _font_set(width, height)
    header_h = max(20, int(round(28 * s)))

    draw.rectangle([0, 0, width, header_h], fill=ERROR_RED)
    draw.text(
        (6, max(1, (header_h - lines["title"]) // 2)),
        _short(str(title or "LOKI ERROR").upper(), 38),
        font=fonts["title"],
        fill=WHITE,
    )
    badge = ""
    if info.get("boot") is not None:
        badge = "boot #%s" % info.get("boot")
    _badge(draw, width, badge, fonts["small"], lines["small"], header_h, (255, 225, 225))

    # ---- footer (bottom anchored) -------------------------------------
    recover = _repo_hint(info)
    footer = []
    ip = str(info.get("ip") or "")
    web = str(info.get("web") or "")
    if ip or web:
        line = ("ip %s" % ip) if ip else ""
        if web:
            line = (line + "   web " + web).strip()
        footer.append((line, DIM))
    footer.append(("fix:   sudo bash %s" % recover, CYAN))
    footer.append(("safe:  sudo bash %s --safe" % recover, CYAN))
    footer.append(("logs:  sudo journalctl -u loki.service -n 50", CYAN))
    if info.get("safe_armed"):
        footer.append(("next boot: SAFE MODE (crash limit reached) - --exit-safe cancels", WARN))
    footer_rows = []
    for text, color in footer:
        for row in wrap_text(draw, text, fonts["small"], width - 12):
            footer_rows.append((row, color))
    footer_h = len(footer_rows) * lines["small"] + 6
    footer_top = max(header_h + 12, height - footer_h - 2)
    draw.rectangle([0, footer_top - 1, width, height], fill=(20, 16, 22))
    draw.line([0, footer_top - 1, width, footer_top - 1], fill=(70, 60, 70))
    fy = footer_top + 2
    for row, color in footer_rows:
        if fy + lines["small"] > height + 2:
            break
        draw.text((6, fy), row, font=fonts["small"], fill=color)
        fy += lines["small"]

    # ---- body ----------------------------------------------------------
    y = header_h + 4
    body_bottom = footer_top - 4

    def put(text, font, color, lh, max_lines=None):
        nonlocal y
        for row in wrap_text(draw, text, font, width - 12, max_lines=max_lines):
            if y + lh > body_bottom:
                return False
            draw.text((6, y), row, font=font, fill=color)
            y += lh
        return True

    put(error or "unknown error", fonts["body"], WARN, lines["body"], max_lines=4)
    frames_text = frames if isinstance(frames, str) else " <- ".join(str(f) for f in (frames or []))
    if frames_text:
        put("at " + frames_text, fonts["small"], (205, 205, 215), lines["small"], max_lines=2)
    if info.get("when"):
        put(str(info.get("when")), fonts["small"], DIM, lines["small"], max_lines=1)
    if info.get("config_ok") is False and info.get("config_error"):
        put("config: " + str(info.get("config_error")), fonts["small"], (255, 140, 140), lines["small"], max_lines=2)
    return img


def build_safe_frame(info=None, width=DEFAULT_WIDTH, height=DEFAULT_HEIGHT):
    """The safe-mode diagnostic frame; repainted every second."""
    if Image is None or ImageDraw is None:
        return _raw_safe_frame(info, width, height)
    info = info if isinstance(info, dict) else {}
    img, draw, width, height = _frame_canvas(width, height, (8, 12, 18))
    fonts, lines, s = _font_set(width, height)
    header_h = max(20, int(round(28 * s)))

    draw.rectangle([0, 0, width, header_h], fill=SAFE_AMBER)
    draw.text(
        (6, max(1, (header_h - lines["title"]) // 2)),
        "LOKI SAFE MODE",
        font=fonts["title"],
        fill=(12, 12, 12),
    )
    badge = ""
    boots = info.get("boots") if info.get("boots") is not None else info.get("boot")
    if boots is not None:
        badge = "boot #%s" % boots
    _badge(draw, width, badge, fonts["small"], lines["small"], header_h, (30, 22, 4))

    recover = _repo_hint(info)
    footer = [
        ("exit:  sudo bash %s --exit-safe" % recover, CYAN),
        ("logs:  sudo journalctl -u loki.service -n 50", CYAN),
    ]
    up = format_duration(info.get("uptime", 0))
    footer.append(("up %s   %s   repaint 1s" % (up, info.get("when", "")), DIM))
    footer_rows = []
    for text, color in footer:
        for row in wrap_text(draw, text, fonts["small"], width - 12):
            footer_rows.append((row, color))
    footer_h = len(footer_rows) * lines["small"] + 6
    footer_top = max(header_h + 12, height - footer_h - 2)
    draw.rectangle([0, footer_top - 1, width, height], fill=(14, 20, 28))
    draw.line([0, footer_top - 1, width, footer_top - 1], fill=(60, 72, 86))
    fy = footer_top + 2
    for row, color in footer_rows:
        if fy + lines["small"] > height + 2:
            break
        draw.text((6, fy), row, font=fonts["small"], fill=color)
        fy += lines["small"]

    y = header_h + 4
    body_bottom = footer_top - 4

    def put(text, font, color, lh, max_lines=None):
        nonlocal y
        for row in wrap_text(draw, text, font, width - 12, max_lines=max_lines):
            if y + lh > body_bottom:
                return False
            draw.text((6, y), row, font=font, fill=color)
            y += lh
        return True

    put("plugins are OFF - this frame is painted by loki_recovery", fonts["body"], WHITE, lines["body"], max_lines=2)
    error = info.get("last_error") or info.get("safe_error") or "(no error recorded yet)"
    put("last error: " + str(error), fonts["body"], WARN, lines["body"], max_lines=3)
    frames = info.get("last_error_frames") or ""
    if frames:
        put("at " + str(frames), fonts["small"], (205, 205, 215), lines["small"], max_lines=1)

    failures = info.get("failures")
    max_failures = info.get("max_failures")
    reason = info.get("safe_reason") or "manual"
    put("crashes in a row: %s/%s   safe: %s" % (
        failures if failures is not None else "?",
        max_failures if max_failures is not None else "?",
        reason,
    ), fonts["small"], (205, 205, 215), lines["small"], max_lines=1)

    if info.get("config_ok") is False:
        put("config: BROKEN - " + str(info.get("config_error") or ""), fonts["small"], (255, 140, 140), lines["small"], max_lines=2)
    elif info.get("config_ok"):
        put("config: OK - " + str(info.get("config_path") or ""), fonts["small"], GOOD_GREEN, lines["small"], max_lines=1)

    ip = str(info.get("ip") or "")
    web = str(info.get("web") or "")
    if ip or web:
        net_line = ("ip %s" % ip) if ip else "ip: offline"
        if web:
            net_line += "   web " + web
        put(net_line, fonts["small"], (180, 225, 245), lines["small"], max_lines=1)
    return img


# --------------------------------------------------------------------------
# Boot guard
# --------------------------------------------------------------------------

class BootGuard:
    """Counts consecutive crash boots and arms safe mode after the limit."""

    def __init__(self, directory=None, max_failures=None, healthy_after=None, env=None):
        self.dir = Path(directory) if directory is not None else state_dir(env)
        if max_failures is None:
            max_failures = _env_int("LOKI_MAX_FAILURES", DEFAULT_MAX_FAILURES, env)
        if healthy_after is None:
            healthy_after = _env_float("LOKI_HEALTHY_AFTER", DEFAULT_HEALTHY_AFTER, env)
        self.max_failures = max(1, _as_int(max_failures, DEFAULT_MAX_FAILURES))
        self.healthy_after = max(0.0, _as_float(healthy_after, DEFAULT_HEALTHY_AFTER))
        self.state = load_guard(self.dir)
        self.healthy_marked = False
        self.boot_started = None

    def begin(self, now=None):
        now = time.time() if now is None else float(now)
        self.boot_started = now
        self.state["boots"] = _as_int(self.state.get("boots")) + 1
        self.state["last_boot_at"] = now
        self.state["healthy"] = False
        self.state["safe_mode"] = read_safe_flag(self.dir) is not None
        self.healthy_marked = False
        self.save()
        return self.state

    def mark_healthy(self, now=None):
        """The UI has drawn real frames long enough: reset the crash streak."""
        if self.healthy_marked:
            return False
        self.healthy_marked = True
        now = time.time() if now is None else float(now)
        self.state["healthy"] = True
        self.state["last_good_at"] = now
        self.state["failures"] = 0
        self.save()
        return True

    def finish_clean(self):
        """Clean shutdown (Ctrl+C, normal return) is never counted as a crash."""
        self.state["failures"] = 0
        self.state["healthy"] = False
        self.save()

    def finish_crash(self, error="", now=None):
        """Record a fatal error.  Returns True when safe mode was armed."""
        now = time.time() if now is None else float(now)
        failures = _as_int(self.state.get("failures")) + 1
        self.state["failures"] = failures
        self.state["last_error"] = _short(error, 300)
        self.state["last_error_at"] = now
        self.state["healthy"] = False
        armed = failures >= self.max_failures
        if armed:
            write_safe_flag(self.dir, "auto", _short(error, 200), extra={
                "boots": self.state.get("boots"),
                "failures": failures,
                "max_failures": self.max_failures,
            })
            self.state["safe_mode"] = True
            self.state["safe_armed_at"] = now
        self.save()
        return armed

    def reset_failures(self):
        self.state["failures"] = 0
        self.state["safe_mode"] = read_safe_flag(self.dir) is not None
        self.save()

    def save(self):
        self.state["updated"] = time.time()
        return _atomic_write_json(self.dir / BOOT_FILE, self.state)


# --------------------------------------------------------------------------
# Boot splash thread
# --------------------------------------------------------------------------

class BootSplash:
    """Paints the boot frame now, then once a second until stopped."""

    def __init__(self, display, width=DEFAULT_WIDTH, height=DEFAULT_HEIGHT,
                 stage="starting plugins", interval=1.0, started=None):
        self.display = display
        self.width = _as_int(width, DEFAULT_WIDTH) or DEFAULT_WIDTH
        self.height = _as_int(height, DEFAULT_HEIGHT) or DEFAULT_HEIGHT
        self.stage = stage
        self.interval = max(0.05, _as_float(interval, 1.0))
        self.started = time.monotonic() if started is None else float(started)
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self.paint_once()
        thread = threading.Thread(target=self._run, name="loki-boot-splash", daemon=True)
        self._thread = thread
        try:
            thread.start()
        except Exception:  # pragma: no cover - thread start always works
            self._thread = None
        return self

    def paint_once(self, elapsed=None):
        if self._stop.is_set():
            return False
        elapsed = max(0.0, time.monotonic() - self.started) if elapsed is None else max(0.0, float(elapsed))
        image = build_boot_frame(elapsed, self.width, self.height, stage=self.stage)
        if image is None:
            return False
        return paint_frame(self.display, image)

    def _run(self):
        while not self._stop.wait(self.interval):
            try:
                self.paint_once()
            except Exception:  # pragma: no cover - defensive
                logger.debug("boot splash loop failed", exc_info=True)
                self._stop.set()
                return

    def stop(self):
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(timeout=0.25)
            except Exception:
                pass


# --------------------------------------------------------------------------
# Session: splash, render watch, crash handling
# --------------------------------------------------------------------------

class RecoverySession:
    """One guarded run of main.py: display, boot splash and render watch."""

    def __init__(self, guard, options=None, started=None, env=None):
        self.guard = guard
        self.options = options if options is not None else parse_options([])
        self.started = time.monotonic() if started is None else float(started)
        self.display = None
        self.config = None
        self.config_path = None
        self.width = DEFAULT_WIDTH
        self.height = DEFAULT_HEIGHT
        self.splash = None
        self.ever_rendered = False
        self.last_count = None
        self.fail_since = None
        self.fail_text = ""
        self.last_paint_at = float("-inf")
        self.last_recorded_error = ""
        self.healthy_marked = False
        self.render_fail_grace = max(0.0, _env_float("LOKI_RENDER_FAIL_GRACE", DEFAULT_RENDER_FAIL_GRACE, env))
        self.first_frame_timeout = max(0.0, _env_float("LOKI_FIRST_FRAME_TIMEOUT", DEFAULT_FIRST_FRAME_TIMEOUT, env))
        self.error_frame_interval = max(0.0, _env_float("LOKI_ERROR_FRAME_INTERVAL", DEFAULT_ERROR_FRAME_INTERVAL, env))

    # -- display / splash ------------------------------------------------
    def attach_display(self, display, config=None, config_path=None, width=None, height=None):
        if display is not None:
            self.display = display
        if isinstance(config, dict):
            self.config = config
        if config_path is not None:
            self.config_path = Path(config_path)
        w = width if isinstance(width, int) and not isinstance(width, bool) else getattr(display, "width", None)
        h = height if isinstance(height, int) and not isinstance(height, bool) else getattr(display, "height", None)
        if isinstance(w, int) and not isinstance(w, bool) and w > 0:
            self.width = w
        if isinstance(h, int) and not isinstance(h, bool) and h > 0:
            self.height = h
        self.start_splash()
        return self

    def start_splash(self):
        if self.splash is not None or self.display is None:
            return None
        if not callable(getattr(self.display, "draw_frame", None)):
            return None
        try:
            splash = BootSplash(self.display, self.width, self.height, stage="starting plugins")
            splash.start()
            self.splash = splash
        except Exception:
            self.splash = None
            logger.debug("boot splash could not start", exc_info=True)
        return self.splash

    def stop_splash(self):
        splash, self.splash = self.splash, None
        if splash is not None:
            try:
                splash.stop()
            except Exception:
                pass

    # -- info ------------------------------------------------------------
    def info(self, **extra):
        directory = self.guard.dir
        cfg = self.config if isinstance(self.config, dict) else None
        cfg_path = self.config_path or config_path()
        if cfg is None:
            cfg, _err, _p = load_config_tolerant(cfg_path)
        if isinstance(cfg, dict):
            status = config_status(cfg_path, config=cfg)
        else:
            status = config_status(cfg_path)
        ip = local_ip()
        flag = read_safe_flag(directory) or {}
        last = read_last_error(directory) or {}
        boot_started = self.guard.boot_started
        data = {
            "time": time.time(),
            "when": time.strftime("%Y-%m-%d %H:%M:%S"),
            "boot": self.guard.state.get("boots"),
            "boots": self.guard.state.get("boots"),
            "failures": self.guard.state.get("failures"),
            "max_failures": self.guard.max_failures,
            "healthy": bool(self.guard.state.get("healthy")),
            "ip": ip,
            "web": web_url(cfg, ip) if isinstance(cfg, dict) else "",
            "repo": str(repo_dir()),
            "config_path": str(cfg_path),
            "config_ok": status.get("ok"),
            "config_error": status.get("error") or "",
            "safe_reason": str(flag.get("reason") or ""),
            "safe_error": str(flag.get("error") or ""),
            "last_error": str(last.get("error") or ""),
            "last_error_when": str(last.get("when") or ""),
            "last_error_source": str(last.get("source") or ""),
            "last_error_frames": str(last.get("frames") or ""),
            "uptime": (time.time() - boot_started) if boot_started else 0.0,
            "width": self.width,
            "height": self.height,
            "pillow": Image is not None,
            "interpreter": sys.executable,
        }
        data.update(extra)
        return data

    # -- painting --------------------------------------------------------
    def paint(self, image, now=None):
        if image is None:
            return False
        target = self.display
        if not callable(getattr(target, "draw_frame", None)):
            self.display = open_display(self.config, self.config_path)
            target = self.display
        ok = paint_frame(target, image)
        self.last_paint_at = time.monotonic() if now is None else float(now)
        return ok

    def report_render_error(self, error, now, title="SCREEN ERROR", record=True):
        if (now - self.last_paint_at) < self.error_frame_interval:
            return False
        if record and error != self.last_recorded_error:
            self.last_recorded_error = error
            try:
                write_last_error(self.guard.dir, {
                    "source": "render",
                    "error": error,
                    "frames": "",
                    "boot": self.guard.state.get("boots"),
                    "failures": self.guard.state.get("failures"),
                    "safe_armed": False,
                })
            except Exception:
                logger.debug("could not record render error", exc_info=True)
        info = self.info()
        image = build_error_frame(title, error, frames="", info=info,
                                  width=self.width, height=self.height)
        return self.paint(image, now=now)

    # -- render watch ----------------------------------------------------
    def tick_render(self, ui, rendered, now):
        err = getattr(ui, "last_error", None) if ui is not None else None
        if not isinstance(err, str):
            err = ""
        count = getattr(ui, "render_count", 0) if ui is not None else 0
        if isinstance(count, bool) or not isinstance(count, (int, float)):
            count = 0
        count = int(count)
        attempted = self.last_count is None or count != self.last_count
        self.last_count = count
        elapsed = now - self.started

        if rendered:
            self.ever_rendered = True
            self.fail_since = None
            self.fail_text = ""
            self.stop_splash()
            if not self.healthy_marked and elapsed >= self.guard.healthy_after:
                self.healthy_marked = True
                try:
                    self.guard.mark_healthy()
                except Exception:
                    logger.debug("boot guard mark_healthy failed", exc_info=True)
            return None

        # render() composed a new frame (render_count moved) but the write
        # failed without raising - the framebuffer went away.
        if not err and attempted and count > 0:
            self.fail_text = "display write failed (draw_frame returned False)"
        if not err and self.fail_text:
            # Keep the detected failure across throttled ticks (count unchanged).
            err = self.fail_text

        if err:
            if self.fail_since is None:
                self.fail_since = now
            self.fail_text = err
            if (now - self.fail_since) >= self.render_fail_grace:
                self.report_render_error(err, now)
            return None

        # No error, nothing shown: the loop is either inside the fps throttle
        # (render_count unchanged) or compose() returned None every time.
        if not self.ever_rendered and elapsed >= self.first_frame_timeout:
            if (now - self.last_paint_at) >= self.error_frame_interval:
                message = "UI has not shown a frame after %s (render_count=%d)" % (
                    format_duration(elapsed), count,
                )
                self.report_render_error(message, now, title="NO SCREEN FRAME", record=True)
        return None


def parse_options(argv=None):
    """Runtime flags only; unknown args (unittest's, pytest's) are ignored."""
    parser = argparse.ArgumentParser(prog="loki_recovery", add_help=False, allow_abbrev=False)
    parser.add_argument("--safe-mode", action="store_true", dest="safe_mode")
    parser.add_argument("--no-safe-mode", action="store_true", dest="no_safe_mode")
    parser.add_argument("--healthy-after", dest="healthy_after")
    parser.add_argument("--max-failures", dest="max_failures")
    args, _unknown = parser.parse_known_args(sys.argv[1:] if argv is None else list(argv))
    args.healthy_after = _as_float(args.healthy_after, None) if args.healthy_after is not None else None
    args.max_failures = _as_int(args.max_failures, None) if args.max_failures is not None else None
    if args.max_failures is not None and args.max_failures < 1:
        args.max_failures = None
    return args


def resolve_mode(guard, options=None):
    """Decide normal vs safe mode for this boot."""
    options = options if options is not None else parse_options([])
    if getattr(options, "safe_mode", False):
        return {"safe": True, "source": "cli"}
    if getattr(options, "no_safe_mode", False) or _env_truthy("LOKI_NO_SAFE_MODE"):
        return {"safe": False}
    if _env_truthy("LOKI_SAFE_MODE"):
        return {"safe": True, "source": "env"}
    flag = read_safe_flag(guard.dir)
    if flag is not None:
        return {"safe": True, "source": str(flag.get("reason") or "flag")}
    return {"safe": False}


def display_ready(display, config=None, config_path=None, width=None, height=None):
    """main.py calls this right after init_display(): splash + crash frames."""
    session = _ACTIVE
    if session is None:
        return None
    try:
        session.attach_display(display, config=config, config_path=config_path, width=width, height=height)
    except Exception:
        logger.debug("display_ready failed", exc_info=True)
    return session


def watch_render(ui, rendered, now=None):
    """main.py calls this once per loop after ui.render(); paints on failure."""
    session = _ACTIVE
    if session is None:
        return None
    if session.display is None and ui is not None:
        candidate = getattr(ui, "display", None)
        if callable(getattr(candidate, "draw_frame", None)):
            session.display = candidate
    now = time.monotonic() if now is None else float(now)
    try:
        session.tick_render(ui, bool(rendered), now)
    except Exception:
        logger.debug("watch_render failed", exc_info=True)
    return session


def handle_crash(session, exc, tb_text=None, now=None):
    """Record the crash, paint the error frame, arm safe mode after N."""
    now_wall = time.time() if now is None else float(now)
    error = exc_text(exc)
    if tb_text is None:
        tb_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    frames = frame_summary(tb_text)
    armed = False
    try:
        armed = session.guard.finish_crash(error, now=now_wall)
    except Exception:
        logger.debug("boot guard finish_crash failed", exc_info=True)
    try:
        write_last_error(session.guard.dir, {
            "time": now_wall,
            "source": "fatal",
            "error": error,
            "frames": frames,
            "traceback": (tb_text or "")[-4000:],
            "boot": session.guard.state.get("boots"),
            "failures": session.guard.state.get("failures"),
            "safe_armed": armed,
        })
    except Exception:
        logger.debug("last_error write failed", exc_info=True)
    try:
        session.stop_splash()
    except Exception:
        pass
    try:
        info = session.info(safe_armed=armed)
        title = "LOKI CRASHED" + (" - SAFE NEXT BOOT" if armed else "")
        image = build_error_frame(title, error, frames=frames, info=info,
                                  width=session.width, height=session.height)
        session.paint(image)
    except Exception:
        logger.debug("crash frame paint failed", exc_info=True)
    return armed


# --------------------------------------------------------------------------
# Safe mode loop
# --------------------------------------------------------------------------

def run_safe_mode(session, guard=None, max_seconds=None, poll=None, repaint=None, env=None):
    """Paint the safe-mode frame until its flag file is removed.

    Returns "resume" when safe_mode.json disappeared (the caller then
    continues a normal boot in this same process), "timeout" when max_seconds
    (or LOKI_SAFE_MODE_SECONDS) elapsed, "stopped" on Ctrl+C / SIGTERM.
    """
    guard = guard if guard is not None else session.guard
    env = os.environ if env is None else env
    session.stop_splash()
    if not callable(getattr(session.display, "draw_frame", None)):
        session.display = open_display(session.config, session.config_path)
    if session.display is not None:
        w = getattr(session.display, "width", None)
        h = getattr(session.display, "height", None)
        if isinstance(w, int) and not isinstance(w, bool) and w > 0:
            session.width = w
        if isinstance(h, int) and not isinstance(h, bool) and h > 0:
            session.height = h

    if poll is None:
        poll = _env_float("LOKI_SAFE_MODE_POLL", 0.25, env)
    poll = max(0.01, _as_float(poll, 0.25))
    if repaint is None:
        repaint = _env_float("LOKI_SAFE_MODE_REPAINT", DEFAULT_SAFE_REPAINT, env)
    repaint = max(0.01, _as_float(repaint, 1.0))
    if max_seconds is None:
        max_seconds = _env_float("LOKI_SAFE_MODE_SECONDS", None, env)
    started = time.monotonic()
    safe_since = time.time()
    last_paint = float("-inf")
    last_reopen = float("-inf")

    stop_event = threading.Event()
    previous = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                previous[sig] = signal.getsignal(sig)
                signal.signal(sig, lambda signum, frame: stop_event.set())
            except Exception:
                previous.pop(sig, None)

    outcome = "stopped"
    try:
        while True:
            now = time.monotonic()
            if stop_event.is_set():
                outcome = "stopped"
                break
            if read_safe_flag(guard.dir) is None:
                outcome = "resume"
                break
            if max_seconds is not None and (now - started) >= float(max_seconds):
                outcome = "timeout"
                break
            if (now - last_paint) >= repaint:
                info = session.info(safe_since=safe_since)
                image = build_safe_frame(info, session.width, session.height)
                ok = session.paint(image, now=now)
                if not ok and (now - last_reopen) >= 5.0:
                    last_reopen = now
                    reopened = open_display(session.config, session.config_path)
                    if reopened is not None and callable(getattr(reopened, "draw_frame", None)):
                        session.display = reopened
                last_paint = now
            time.sleep(max(0.005, min(poll, 0.25)))
    except KeyboardInterrupt:
        outcome = "stopped"
    finally:
        for sig, handler in previous.items():
            try:
                signal.signal(sig, handler)
            except Exception:
                pass
    return outcome


def run_guarded(fn, *args, **kwargs):
    """Run fn (main.main) with boot splash, crash frame and safe mode."""
    global _ACTIVE
    options = parse_options()
    guard = BootGuard(max_failures=getattr(options, "max_failures", None),
                      healthy_after=getattr(options, "healthy_after", None))
    try:
        guard.begin()
    except Exception:
        logger.debug("boot guard begin failed", exc_info=True)
    session = RecoverySession(guard, options)
    _ACTIVE = session
    try:
        mode = resolve_mode(guard, options)
        if mode.get("safe"):
            if read_safe_flag(guard.dir) is None:
                write_safe_flag(guard.dir, mode.get("source") or "safe", "", extra={
                    "boots": guard.state.get("boots"),
                    "failures": guard.state.get("failures"),
                    "max_failures": guard.max_failures,
                })
            outcome = run_safe_mode(session, guard)
            if outcome == "resume":
                clear_safe_flag(guard.dir)
                guard.reset_failures()
            else:
                try:
                    guard.finish_clean()
                except Exception:
                    pass
                return None
        try:
            result = fn(*args, **kwargs)
        except KeyboardInterrupt:
            try:
                guard.finish_clean()
            except Exception:
                pass
            raise
        except SystemExit as exc:
            if exc.code in (0, None):
                try:
                    guard.finish_clean()
                except Exception:
                    pass
            raise
        except BaseException as exc:
            try:
                handle_crash(session, exc)
            except Exception:
                logger.debug("crash handler failed", exc_info=True)
            raise
        else:
            try:
                guard.finish_clean()
            except Exception:
                pass
            return result
    finally:
        try:
            session.stop_splash()
        except Exception:
            pass
        try:
            chown_state_dir(guard.dir)
        except Exception:
            logger.debug("state chown after sudo failed", exc_info=True)
        _ACTIVE = None


def guarded_main(fn):
    """Decorator for main.main - runs it through run_guarded."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return run_guarded(fn, *args, **kwargs)
    return wrapper


# --------------------------------------------------------------------------
# CLI (used by tools/loki_recover.sh)
# --------------------------------------------------------------------------

def recovery_status(directory=None, cfg_path=None):
    directory = Path(directory) if directory is not None else state_dir()
    guard = load_guard(directory)
    flag = read_safe_flag(directory)
    last = read_last_error(directory)
    status = config_status(cfg_path) if cfg_path else config_status()
    return {
        "state_dir": str(directory),
        "safe_mode": flag,
        "safe_mode_armed": flag is not None,
        "guard": guard,
        "last_error": last,
        "config": status,
        "files": {
            "boot": str(directory / BOOT_FILE),
            "safe_mode": str(directory / SAFE_FLAG_NAME),
            "last_error": str(directory / LAST_ERROR_NAME),
            "log": str(directory / LOG_NAME),
        },
    }


def _print_status(status, as_json=False):
    if as_json:
        print(json.dumps(status, indent=2, sort_keys=True, default=str))
        return
    guard = status.get("guard") or {}
    flag = status.get("safe_mode")
    config = status.get("config") or {}
    last = status.get("last_error") or {}
    print("state dir : %s" % status.get("state_dir"))
    if flag:
        print("safe mode : ON (%s) since %s%s" % (
            flag.get("reason", "manual"),
            flag.get("when", "?"),
            (" - " + str(flag.get("error"))) if flag.get("error") else "",
        ))
    else:
        print("safe mode : off")
    good = guard.get("last_good_at")
    print("boot guard: boots %s, failures %s, healthy %s, last good %s" % (
        guard.get("boots", 0), guard.get("failures", 0),
        bool(guard.get("healthy")),
        time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(good)) if good else "never",
    ))
    if config.get("ok"):
        print("config    : OK (%s)" % config.get("path"))
    else:
        print("config    : BROKEN - %s (%s)" % (config.get("error"), config.get("path")))
    if last:
        print("last error: %s [%s] %s" % (last.get("when", "?"), last.get("source", "?"), last.get("error", "")))
        if last.get("frames"):
            print("            at %s" % last.get("frames"))
    else:
        print("last error: none recorded")


def cli_paint(args, directory):
    if args.config:
        config, _err, _p = load_config_tolerant(args.config)
    else:
        config, _err, _p = load_config_tolerant()
    info = recovery_status(directory, args.config or None)
    ip = local_ip()
    frame_info = {
        "when": time.strftime("%Y-%m-%d %H:%M:%S"),
        "boot": (info.get("guard") or {}).get("boots"),
        "failures": (info.get("guard") or {}).get("failures"),
        "max_failures": (info.get("guard") or {}).get("max_failures"),
        "ip": ip,
        "web": web_url(config, ip) if isinstance(config, dict) else "",
        "repo": str(repo_dir()),
        "config_ok": (info.get("config") or {}).get("ok"),
        "config_error": (info.get("config") or {}).get("error") or "",
        "safe_armed": bool(info.get("safe_mode_armed")),
    }
    if args.paint_last:
        last = info.get("last_error") or {}
        error = last.get("error") or "no error recorded yet"
        frames = last.get("frames") or ""
        title = args.paint_title or "LOKI LAST ERROR"
    else:
        error = args.paint or ""
        frames = ""
        title = args.paint_title or "LOKI"
    image = build_error_frame(title, error, frames=frames, info=frame_info)
    if image is None:
        print("cannot paint: Pillow is not available", file=sys.stderr)
        return 1
    display = open_display(config, args.config or None)
    if display is None:
        print("cannot paint: no display available", file=sys.stderr)
        return 1
    try:
        ok = paint_frame(display, image)
        if not ok and not callable(getattr(display, "draw_raw_rgb", None)) and isinstance(image, RawFrame):
            print("cannot paint: display has no raw RGB writer", file=sys.stderr)
    except Exception as exc:
        print("cannot paint: %s" % exc_text(exc), file=sys.stderr)
        ok = False
    finally:
        try:
            display.close()
        except Exception:
            pass
    print("painted recovery frame: %s" % ("ok" if ok else "failed"))
    return 0 if ok else 1


def cli_parser():
    parser = argparse.ArgumentParser(
        prog="loki_recovery.py",
        description="Loki white-screen guard: boot guard status, safe mode and recovery frames.",
    )
    parser.add_argument("--status", action="store_true", help="show boot guard / safe mode / last error (default)")
    parser.add_argument("--json", action="store_true", help="machine-readable output for --status / --check-config")
    parser.add_argument("--enter-safe-mode", action="store_true", help="write the safe-mode flag (next boot shows the safe screen)")
    parser.add_argument("--exit-safe-mode", action="store_true", help="clear the safe-mode flag and the crash count")
    parser.add_argument("--reset-failures", action="store_true", help="reset the consecutive-crash counter")
    parser.add_argument("--check-config", nargs="?", const="", default=None, help="validate config.toml (exit 1 when broken)")
    parser.add_argument("--paint", metavar="TEXT", default=None, help="paint TEXT on the TFT as an error frame")
    parser.add_argument("--paint-last", action="store_true", help="paint the last recorded error on the TFT")
    parser.add_argument("--paint-title", default=None, help="header for --paint")
    parser.add_argument("--config", default=None, help="config.toml to use for --check-config / --paint")
    parser.add_argument("--state-dir", default=None, help="override the state directory")
    parser.add_argument("--reason", default=None, help="reason stored with --enter-safe-mode")
    return parser


def cli_main(argv=None):
    parser = cli_parser()
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    directory = Path(args.state_dir).expanduser() if args.state_dir else state_dir()

    if args.check_config is not None:
        target = args.check_config or args.config or None
        status = config_status(target)
        if args.json:
            print(json.dumps(status, sort_keys=True))
        elif status.get("ok"):
            print("config ok: %s" % status.get("path"))
        else:
            print("config BROKEN: %s - %s" % (status.get("path"), status.get("error")))
        return 0 if status.get("ok") else 1

    if args.enter_safe_mode:
        ok = write_safe_flag(directory, args.reason or "manual", "")
        print(("safe mode armed: %s" % (directory / SAFE_FLAG_NAME)) if ok else ("could not write %s" % (directory / SAFE_FLAG_NAME)))
        return 0 if ok else 1

    if args.exit_safe_mode:
        removed = clear_safe_flag(directory)
        guard = BootGuard(directory)
        guard.reset_failures()
        print("safe mode cleared" if removed else "safe mode was not set - crash count reset")
        return 0

    if args.reset_failures:
        guard = BootGuard(directory)
        guard.reset_failures()
        print("crash count reset (boots so far: %s)" % guard.state.get("boots"))
        return 0

    if args.paint is not None or args.paint_last:
        return cli_paint(args, directory)

    status = recovery_status(directory, args.config or None)
    _print_status(status, as_json=bool(args.json))
    return 0


if __name__ == "__main__":
    sys.exit(cli_main())
