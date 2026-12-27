"""Compact attacker world map drawn along the bottom of Loki's screen.

The basemap and the labelled panel are cached, so a normal frame only pastes
the cached panel and, while a new hit is pulsing, draws a few rings.
"""

from __future__ import annotations

import math
import time

from PIL import Image, ImageDraw, ImageFont

from dragon.attacker_feed import PULSE_SECONDS, format_age, screen_text
from dragon.world_land import land_rings

OCEAN = (34, 35, 39)
LAND = (63, 63, 65)
COAST = (92, 94, 99)
PANEL = (18, 19, 22)
EDGE = (58, 62, 70)
TEXT = (232, 234, 238)
DIM = (150, 154, 162)
HIT = (255, 92, 82)
CRAWLER = (242, 166, 59)
LOCAL = (96, 165, 250)
ONLINE = (74, 222, 128)

LAT_TOP = 80.0
LAT_BOTTOM = -58.0


def _mercator(lat: float) -> float:
    lat = max(-85.0, min(85.0, lat))
    return math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


_M_TOP = _mercator(LAT_TOP)
_M_BOTTOM = _mercator(LAT_BOTTOM)
MAP_ASPECT = (2 * math.pi) / (_M_TOP - _M_BOTTOM)


def project(lat: float, lon: float, width: float, height: float) -> tuple[float, float]:
    x = (lon + 180.0) / 360.0 * width
    y = (_M_TOP - _mercator(lat)) / (_M_TOP - _M_BOTTOM) * height
    return max(0.0, min(width - 1, x)), max(0.0, min(height - 1, y))


def marker_color(entry: dict):
    if entry.get("local"):
        return LOCAL
    if entry.get("category") == "bad_crawler":
        return CRAWLER
    return HIT


def render_basemap(width: int, height: int) -> Image.Image:
    scale = 3
    big = Image.new("RGB", (width * scale, height * scale), OCEAN)
    draw = ImageDraw.Draw(big)
    for lon in range(-150, 180, 30):
        x = (lon + 180) / 360 * width * scale
        draw.line((x, 0, x, height * scale), fill=(39, 40, 45), width=scale)
    for lat in (-30, 0, 30, 60):
        _, y = project(lat, 0, width * scale, height * scale)
        draw.line((0, y, width * scale, y), fill=(39, 40, 45), width=scale)
    for ring in land_rings():
        points = []
        for lon, lat in ring:
            x = (lon + 180.0) / 360.0 * width * scale
            y = (_M_TOP - _mercator(lat)) / (_M_TOP - _M_BOTTOM) * height * scale
            points.append((x, y))
        draw.polygon(points, fill=LAND, outline=COAST)
    return big.resize((width, height), getattr(Image, "Resampling", Image).LANCZOS)


class AttackerMapPanel:
    """Renders the bottom map strip for a given screen width."""

    def __init__(self, width: int, height: int):
        self.width = width
        self.height = height
        self._font = ImageFont.load_default()
        pad = 6
        self.map_h = height - pad * 2
        self.map_w = min(int(round(self.map_h * MAP_ASPECT)), int(width * 0.56))
        self.map_x = pad
        self.map_y = pad
        self._basemap = render_basemap(self.map_w, self.map_h)
        self._mask = Image.new("L", (self.map_w, self.map_h), 0)
        ImageDraw.Draw(self._mask).rounded_rectangle((0, 0, self.map_w - 1, self.map_h - 1), radius=5, fill=255)
        self._cache_key = None
        self._cache = None
        self._markers: list[tuple[dict, int, int]] = []

    def _width(self, draw, text: str) -> int:
        try:
            return int(draw.textlength(text, font=self._font))
        except Exception:
            return len(text) * 6

    def _fit(self, draw, text: str, limit: int) -> str:
        if self._width(draw, text) <= limit:
            return text
        while text and self._width(draw, text + "..") > limit:
            text = text[:-1]
        return text.rstrip(" ,") + ".."

    def _label(self, entry: dict) -> str:
        if entry.get("local"):
            return "Local network"
        city = screen_text(entry.get("city") or "")
        country = entry.get("country") or ""
        if city and country:
            return f"{city}, {country}"
        return city or country or "Unknown location"

    def _build(self, snapshot: dict) -> Image.Image:
        panel = Image.new("RGB", (self.width, self.height), PANEL)
        draw = ImageDraw.Draw(panel)
        draw.line((0, 0, self.width, 0), fill=EDGE)

        world = self._basemap.copy()
        wdraw = ImageDraw.Draw(world)
        entries = snapshot.get("entries") or []
        located = [e for e in entries if e.get("lat") is not None]
        self._markers = []
        for entry in reversed(located):
            x, y = project(entry["lat"], entry["lon"], self.map_w, self.map_h)
            x, y = int(round(x)), int(round(y))
            color = marker_color(entry)
            glow = tuple(int(c * 0.45 + o * 0.55) for c, o in zip(color, LAND))
            wdraw.ellipse((x - 3, y - 3, x + 3, y + 3), fill=glow)
            wdraw.ellipse((x - 1, y - 1, x + 1, y + 1), fill=color)
            self._markers.append((entry, x + self.map_x, y + self.map_y))
        if located:
            newest = located[0]
            x, y = project(newest["lat"], newest["lon"], self.map_w, self.map_h)
            x, y = int(round(x)), int(round(y))
            wdraw.ellipse((x - 4, y - 4, x + 4, y + 4), outline=TEXT)
            wdraw.ellipse((x - 2, y - 2, x + 2, y + 2), fill=marker_color(newest))
            self._callout(wdraw, x, y, self._label(newest))
        panel.paste(world, (self.map_x, self.map_y), self._mask)
        draw.rounded_rectangle(
            (self.map_x - 1, self.map_y - 1, self.map_x + self.map_w, self.map_y + self.map_h),
            radius=6, outline=EDGE,
        )

        left = self.map_x + self.map_w + 10
        right = self.width - 8
        span = right - left
        top = self.map_y
        online = bool(snapshot.get("online"))
        draw.ellipse((left, top + 3, left + 5, top + 8), fill=ONLINE if online else DIM)
        draw.text((left + 10, top), "KRAWL ATTACKERS", font=self._font, fill=TEXT)
        count = str(len(entries))
        draw.text((right - self._width(draw, count), top), count, font=self._font, fill=DIM)
        draw.line((left, top + 14, right, top + 14), fill=EDGE)

        y = top + 19
        if not entries:
            if online:
                title, detail = "All quiet", "No attackers seen yet"
            elif snapshot.get("error"):
                title, detail = "Krawl offline", snapshot.get("error")
            else:
                title, detail = "Connecting", "Waiting for Krawl"
            draw.text((left, y + 6), self._fit(draw, title, span), font=self._font, fill=TEXT)
            draw.text((left, y + 20), self._fit(draw, detail, span), font=self._font, fill=DIM)
            return panel

        footer = ""
        local_count = sum(1 for e in entries if e.get("local"))
        if not online:
            footer = "Krawl offline, showing last data"
        elif local_count:
            footer = f"{local_count} on local network"
        bottom = self.height - (18 if footer else 4)
        row_h = 13
        rows = max(1, (bottom - y) // row_h)
        for index, entry in enumerate(entries[:rows]):
            ry = y + index * row_h
            color = marker_color(entry)
            draw.ellipse((left, ry + 4, left + 4, ry + 8), fill=color)
            age = format_age(entry.get("age"))
            age_w = self._width(draw, age)
            draw.text((right - age_w, ry), age, font=self._font, fill=DIM)
            label = entry["ip"] if entry.get("local") else self._label(entry)
            label = self._fit(draw, label, span - 10 - age_w - 6)
            draw.text((left + 9, ry), label, font=self._font, fill=TEXT if index == 0 else (196, 200, 206))
        if footer:
            draw.text((left, self.height - 16), self._fit(draw, footer, span), font=self._font, fill=DIM)
        return panel

    def _callout(self, draw, x: int, y: int, text: str) -> None:
        text = self._fit(draw, text, min(110, self.map_w - 12))
        w = self._width(draw, text) + 8
        h = 13
        bx = x + 7
        if bx + w > self.map_w - 2:
            bx = x - 7 - w
        bx = max(2, min(self.map_w - w - 2, bx))
        by = max(2, min(self.map_h - h - 2, y - h // 2))
        if bx <= x <= bx + w:
            by = y + 7 if y + 7 + h < self.map_h else y - 7 - h
        draw.rounded_rectangle((bx, by, bx + w, by + h), radius=3, fill=(16, 17, 20), outline=(110, 60, 58))
        draw.text((bx + 4, by + 1), text, font=self._font, fill=TEXT)

    def draw(self, img: Image.Image, top: int, snapshot: dict, now: float | None = None) -> None:
        now = time.time() if now is None else now
        key = (snapshot.get("version"), int(now // 15))
        if key != self._cache_key or self._cache is None:
            self._cache = self._build(snapshot)
            self._cache_key = key
        img.paste(self._cache, (0, top))

        pulsing = {e["ip"]: e["pulse"] for e in snapshot.get("entries") or [] if e.get("pulse") is not None}
        if not pulsing:
            return
        draw = ImageDraw.Draw(img)
        for entry, x, y in self._markers:
            age = pulsing.get(entry["ip"])
            if age is None:
                continue
            fade = max(0.0, 1.0 - age / PULSE_SECONDS)
            phase = (age % 1.6) / 1.6
            radius = 3 + phase * 9
            strength = (1.0 - phase) * fade
            color = tuple(int(o + (c - o) * strength) for c, o in zip(marker_color(entry), OCEAN))
            cy = y + top
            draw.ellipse((x - radius, cy - radius, x + radius, cy + radius), outline=color)
