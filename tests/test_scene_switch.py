"""Tests for the LokiUI scene switch, touch page layer and TFT status pages."""

import json
import sys
import tempfile
import time
import tomllib
import types
import unittest
from http import HTTPStatus
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from PIL import Image

from loki_ui import (
    EV_ABS,
    EV_KEY,
    ABS_PRESSURE,
    ABS_X,
    ABS_Y,
    BTN_TOUCH,
    BUTTON_EDGE,
    BUTTON_FILL,
    DEFAULT_PAGES,
    PAGE_NAMES,
    LokiUI,
    TouchGesture,
    TouchPageReader,
    _reward_terms,
    capture_counts,
    classify_engine,
    count_text,
    host_ip_text,
    local_ips,
    sanitize_terms,
)

ROOT = Path(__file__).resolve().parent.parent

THEME_COLOR = (10, 20, 30)
DRAGON_COLOR = (250, 0, 0)
CHIP_BOX = (10, 16, 28)


class _FakeDisplay:
    def __init__(self):
        self.frames = []
        self.fb = object()
        self.available = True
        self.closed = False

    def draw_frame(self, image):
        self.frames.append(image)
        return True

    def close(self):
        self.closed = True


def _theme_background(calls=None):
    def background(width, height):
        if calls is not None:
            calls.append("theme")
        return Image.new("RGB", (width, height), THEME_COLOR)

    return background


def _dragon_renderer(calls=None):
    def render(width, height):
        if calls is not None:
            calls.append("dragon")
        image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        image.putpixel((0, 0), DRAGON_COLOR + (255,))
        return image

    return render


def _make_ui(width=64, height=48, scene=None, **display_cfg):
    config = {"plugins": {"display": dict(display_cfg)}}
    if scene is not None:
        config["plugins"]["display"]["scene"] = scene
    display = _FakeDisplay()
    ui = LokiUI(display, config=config, width=width, height=height, fps=1000)
    return display, ui


def _count_pixels(frame, color):
    width, height = frame.size
    return sum(
        1
        for y in range(height)
        for x in range(width)
        if frame.getpixel((x, y)) == color
    )


SHARED = {
    "plugins": [
        {"name": "capture_engines", "status": "active"},
        {"name": "a2c_brain", "status": "active"},
        {"name": "krawl_honeypot", "status": "active"},
        {"name": "themes", "status": "active"},
        {"name": "display-password", "status": "active"},
        {"name": "loki_animation", "status": "active"},
    ],
    "capture_engines": {
        "engines": {
            "bettercap": {"status": "running", "pid": 123, "summary": "WiFi recon"},
            "mimikatz": {"status": "missing", "install": "apt install mimikatz"},
            "kismet": {"status": "ok"},
            "wifite2": {"status": "missing", "install": "apt install wifite"},
            "airgeddon": {"status": "unconfigured", "detail": "set api key"},
            "marauder": {"status": "missing", "install": "flash ESP32"},
            "gps": {"status": "idle"},
            "hcxtools": {"status": "idle"},
            "hashcat": {"status": "waiting", "last_error": "no hashes yet"},
            "wpa_sec": {"status": "unconfigured", "detail": "set api_key"},
            "onlinehashcrack": {"status": "unconfigured", "detail": "set email"},
            "webgpsmap": {"status": "ok"},
            "wigle": {"status": "error", "last_error": "no CSV yet"},
        },
        "cracks": [{"ssid": "Cafe", "passwd": "latte"}],
    },
    "a2c_brain": {
        "enabled": True,
        "current_action": "scan",
        "confidence": 0.64,
        "steps": 27,
        "source": "capture_engines",
        "learning": True,
    },
    "krawl_honeypot": {
        "online": True,
        "honeypot_triggers": 1,
        "credentials_captured": 2,
        "total_attacks": 5,
    },
    "themes": {"active": "mick_and_rorty", "label": "Mick And Rorty"},
    "loki_animation": {
        "stage": "adult",
        "level": 3,
        "scared": False,
        "alert": "",
        "mood": "happy",
    },
}


class SceneSwitchTests(unittest.TestCase):
    def test_stock_config_boots_on_dragon_scene_without_page_cycling(self):
        config_path = ROOT / "config.toml"
        if not config_path.exists():
            config_path = ROOT / "config.example.toml"
        config = tomllib.loads(config_path.read_text(encoding="utf-8"))
        display_cfg = config["plugins"]["display"]
        self.assertEqual(display_cfg["scene"], "both")
        self.assertEqual(display_cfg["rotate_seconds"], 0)
        self.assertEqual(display_cfg["pages"], ["scene", "brain", "tools", "krawl"])
        self.assertEqual(display_cfg["start_page"], "scene")
        self.assertIs(display_cfg["touch_swipe"], True)
        self.assertIs(display_cfg["dock"], True)
        self.assertIs(display_cfg["status_bar"], True)
        self.assertIs(config["plugins"]["loki_animation"]["enabled"], True)

        calls = []
        display, ui = _make_ui(
            scene=display_cfg["scene"],
            rotate_seconds=display_cfg["rotate_seconds"],
            pages=display_cfg["pages"],
            start_page=display_cfg["start_page"],
        )
        ui.set_background(_theme_background(calls))
        ui.register_renderer("loki_animation", _dragon_renderer(calls), priority=10)
        self.assertTrue(ui.render(now=1.0, force=True))
        frame = display.frames[-1]
        self.assertEqual(_count_pixels(frame, DRAGON_COLOR), 1)
        self.assertEqual(frame.getpixel((0, 0)), DRAGON_COLOR)
        self.assertEqual(frame.getpixel((5, 5)), THEME_COLOR)
        self.assertEqual(calls, ["theme", "dragon"])
        self.assertEqual(ui.state["scene"], "both")
        self.assertEqual(ui.state["active_scene"], "both")
        self.assertEqual(ui.state["active_renderer"], "themes+loki_animation")

        # No auto page ticking: a later frame without a gesture stays on the scene page.
        self.assertTrue(ui.render(now=60.0, force=True))
        self.assertEqual(ui.current_page(), "scene")

    def test_ui_without_scene_key_defaults_to_theme_alone(self):
        calls = []
        display, ui = _make_ui()  # no scene key -> default "theme"
        ui.set_background(_theme_background(calls))
        ui.register_renderer("loki_animation", _dragon_renderer(calls), priority=10)
        self.assertTrue(ui.render(now=1.0, force=True))
        frame = display.frames[-1]
        self.assertEqual(_count_pixels(frame, DRAGON_COLOR), 0)
        self.assertEqual(frame.getpixel((0, 0)), THEME_COLOR)
        self.assertEqual(frame.getpixel((5, 5)), THEME_COLOR)
        self.assertNotIn("dragon", calls)
        self.assertEqual(ui.state["scene"], "theme")
        self.assertEqual(ui.state["active_scene"], "theme")
        self.assertEqual(ui.state["active_renderer"], "themes")

    def test_page_indicator_draws_direction_arrows_both_sides(self):
        display, ui = _make_ui(width=480, height=320, scene="both")
        ui.render(now=1.0, force=True)
        arrows = ui.state["page_arrows"]
        self.assertEqual(set(arrows), {"left", "right"})
        frame = display.frames[-1]
        for side, tri in arrows.items():
            cx = sum(p[0] for p in tri) // 3
            cy = sum(p[1] for p in tri) // 3
            self.assertEqual(frame.getpixel((cx, cy)), (150, 180, 220), side)
        self.assertLess(max(p[0] for p in arrows["left"]), 20)
        self.assertGreater(min(p[0] for p in arrows["right"]), 460)

    def test_scene_theme_has_zero_dragon_pixels_even_with_both_registered(self):
        calls = []
        display, ui = _make_ui(scene="theme")
        ui.set_background(_theme_background(calls))
        ui.register_renderer("loki_animation", _dragon_renderer(calls), priority=10)
        for now in (0.0, 1.0, 50.0):
            self.assertTrue(ui.render(now=now, force=True))
            frame = display.frames[-1]
            self.assertEqual(_count_pixels(frame, DRAGON_COLOR), 0)
            self.assertEqual(frame.getpixel((5, 5)), THEME_COLOR)
        self.assertEqual(calls.count("dragon"), 0)
        self.assertEqual(ui.state["page"], "scene")

    def test_scene_dragon_has_no_theme_backdrop(self):
        calls = []
        display, ui = _make_ui(scene="dragon")
        ui.set_background(_theme_background(calls))
        ui.register_renderer("loki_animation", _dragon_renderer(calls), priority=10)
        self.assertTrue(ui.render(now=1.0, force=True))
        frame = display.frames[-1]
        self.assertEqual(calls.count("theme"), 0)
        self.assertEqual(frame.getpixel((0, 0)), DRAGON_COLOR)
        self.assertEqual(frame.getpixel((5, 5)), (0, 0, 0))
        self.assertEqual(_count_pixels(frame, THEME_COLOR), 0)
        self.assertEqual(ui.state["active_scene"], "dragon")
        self.assertEqual(ui.state["active_renderer"], "loki_animation")

    def test_scene_both_layers_theme_then_transparent_dragon(self):
        calls = []
        display, ui = _make_ui(scene="both")
        ui.set_background(_theme_background(calls))
        ui.register_renderer("loki_animation", _dragon_renderer(calls), priority=10)
        self.assertTrue(ui.render(now=1.0, force=True))
        frame = display.frames[-1]
        self.assertEqual(frame.getpixel((0, 0)), DRAGON_COLOR)
        self.assertEqual(frame.getpixel((5, 5)), THEME_COLOR)
        self.assertEqual(calls, ["theme", "dragon"])
        self.assertEqual(ui.state["active_scene"], "both")
        self.assertEqual(ui.state["active_renderer"], "themes+loki_animation")

    def test_scene_dragon_without_animation_plugin_is_black_not_theme(self):
        calls = []
        display, ui = _make_ui(scene="dragon")
        ui.set_background(_theme_background(calls))
        self.assertTrue(ui.render(now=1.0, force=True))
        frame = display.frames[-1]
        self.assertEqual(frame.getpixel((5, 5)), (0, 0, 0))
        self.assertEqual(_count_pixels(frame, THEME_COLOR), 0)
        self.assertIsNone(ui.state["active_renderer"])

    def test_scene_rotate_cycles_theme_dragon_both_only_when_rotate_seconds_positive(self):
        calls = []
        display, ui = _make_ui(scene="rotate", rotate_seconds=10, pages=["scene"])
        ui.set_background(_theme_background(calls))
        ui.register_renderer("loki_animation", _dragon_renderer(calls), priority=10)

        self.assertTrue(ui.render(now=0.0, force=True))
        self.assertEqual(ui.state["active_scene"], "theme")
        self.assertEqual(display.frames[-1].getpixel((0, 0)), THEME_COLOR)
        self.assertTrue(ui.render(now=10.0, force=True))
        self.assertEqual(ui.state["active_scene"], "dragon")
        self.assertEqual(display.frames[-1].getpixel((5, 5)), (0, 0, 0))
        self.assertTrue(ui.render(now=20.0, force=True))
        self.assertEqual(ui.state["active_scene"], "both")
        self.assertEqual(display.frames[-1].getpixel((5, 5)), THEME_COLOR)
        self.assertEqual(display.frames[-1].getpixel((0, 0)), DRAGON_COLOR)
        self.assertTrue(ui.render(now=30.0, force=True))
        self.assertEqual(ui.state["active_scene"], "theme")

        _, still = _make_ui(scene="rotate", rotate_seconds=0, pages=["scene"])
        still.set_background(_theme_background())
        still.register_renderer("loki_animation", _dragon_renderer(), priority=10)
        for now in (0.0, 50.0, 500.0):
            still.render(now=now, force=True)
            self.assertEqual(still.state["active_scene"], "theme")

    def test_rotate_seconds_zero_never_switches_page_or_scene_on_its_own(self):
        display, ui = _make_ui(width=480, height=320, scene="theme", rotate_seconds=0)
        ui.set_background(_theme_background())
        ui.register_renderer("loki_animation", _dragon_renderer(), priority=10)
        ui.set_shared_state(SHARED)
        self.assertTrue(ui.render(now=0.0, force=True))
        first = display.frames[-1].tobytes()
        self.assertEqual(ui.state["page"], "scene")
        for now in (5.0, 100.0, 10000.0):
            self.assertTrue(ui.render(now=now, force=True))
            self.assertEqual(ui.state["page"], "scene")
            self.assertEqual(display.frames[-1].tobytes(), first)

    def test_rotate_seconds_positive_cycles_pages_and_dock_stays_on_every_page(self):
        display, ui = _make_ui(width=480, height=320, scene="theme", rotate_seconds=10)
        ui.set_background(_theme_background())
        ui.register_renderer("loki_animation", _dragon_renderer(), priority=10)
        ui.set_shared_state(SHARED)
        ui.set_chip("theme", "THEME mick_and_rorty", color=(255, 0, 0))

        expected = [
            (0.0, "scene"),
            (10.0, "brain"),
            (20.0, "tools"),
            (30.0, "krawl"),
            (40.0, "scene"),
        ]
        for now, page in expected:
            self.assertTrue(ui.render(now=now, force=True))
            self.assertEqual(ui.state["page"], page)
            if page != "scene":
                self.assertTrue(ui.state["page"] == page)
                self.assertTrue(ui.page_lines()[0].startswith(page.upper()))
            self.assertIn(
                CHIP_BOX,
                {display.frames[-1].getpixel((x, y)) for x in range(480) for y in range(20)},
            )

    def test_cracked_ap_card_interrupts_scene_theme_then_clears(self):
        crack = {"on": True}
        display, ui = _make_ui(scene="theme")
        ui.set_background(_theme_background())

        def card(width, height):
            if not crack["on"]:
                return None
            return Image.new("RGB", (width, height), (255, 255, 0))

        ui.register_renderer("display-password", card, priority=60)
        ui.render(now=1.0, force=True)
        self.assertEqual(display.frames[-1].getpixel((5, 5)), (255, 255, 0))
        self.assertEqual(ui.state["active_renderer"], "display-password")
        crack["on"] = False
        ui.render(now=2.0, force=True)
        self.assertEqual(display.frames[-1].getpixel((5, 5)), THEME_COLOR)
        self.assertEqual(ui.state["active_renderer"], "themes")

    def test_alert_interrupts_scene_theme_without_showing_dragon_otherwise(self):
        calls = []
        display, ui = _make_ui(scene="theme")
        ui.set_background(_theme_background(calls))
        ui.register_renderer("loki_animation", _dragon_renderer(calls), priority=10)
        self.assertTrue(ui.render(now=1.0, force=True))
        self.assertEqual(_count_pixels(display.frames[-1], DRAGON_COLOR), 0)

        alert_state = dict(SHARED)
        alert_state["loki_animation"] = {
            "stage": "adult",
            "level": 3,
            "scared": True,
            "alert": "KRAWL ALERT",
        }
        ui.set_shared_state(alert_state)
        self.assertTrue(ui.render(now=2.0, force=True))
        self.assertEqual(display.frames[-1].getpixel((0, 0)), DRAGON_COLOR)
        self.assertEqual(display.frames[-1].getpixel((5, 5)), THEME_COLOR)

        calm = dict(alert_state)
        calm["loki_animation"] = dict(alert_state["loki_animation"], scared=False, alert="")
        ui.set_shared_state(calm)
        self.assertTrue(ui.render(now=3.0, force=True))
        self.assertEqual(_count_pixels(display.frames[-1], DRAGON_COLOR), 0)


class LiveSceneSwitchTests(unittest.TestCase):
    def test_set_scene_switches_live_without_restart(self):
        calls = []
        display, ui = _make_ui(scene="theme", pages=["scene"])
        ui.set_background(_theme_background(calls))
        ui.register_renderer("loki_animation", _dragon_renderer(calls), priority=10)
        self.assertEqual(ui.scene_options, ["theme", "dragon", "both", "rotate"])

        self.assertEqual(ui.set_scene("  DRAGON "), "dragon")
        self.assertEqual(ui.state["scene"], "dragon")
        self.assertEqual(ui.state["active_scene"], "dragon")
        self.assertTrue(ui.render(now=1.0, force=True))
        frame = display.frames[-1]
        self.assertEqual(_count_pixels(frame, THEME_COLOR), 0)
        self.assertEqual(frame.getpixel((0, 0)), DRAGON_COLOR)
        self.assertEqual(ui.state["active_renderer"], "loki_animation")

        self.assertEqual(ui.set_scene("both"), "both")
        self.assertTrue(ui.render(now=2.0, force=True))
        self.assertEqual(display.frames[-1].getpixel((5, 5)), THEME_COLOR)
        self.assertEqual(display.frames[-1].getpixel((0, 0)), DRAGON_COLOR)
        self.assertEqual(ui.state["active_renderer"], "themes+loki_animation")

        self.assertEqual(ui.set_scene("theme"), "theme")
        self.assertTrue(ui.render(now=3.0, force=True))
        self.assertEqual(_count_pixels(display.frames[-1], DRAGON_COLOR), 0)
        self.assertEqual(ui.state["active_scene"], "theme")
        self.assertEqual(ui.state["active_renderer"], "themes")

        self.assertIsNone(ui.set_scene("bogus"))
        self.assertIsNone(ui.set_scene(None))
        self.assertIsNone(ui.set_scene(3))
        self.assertEqual(ui.state["scene"], "theme")
        self.assertEqual(ui.rotate_seconds, 0.0)

    def test_set_scene_rotate_cycles_only_with_rotate_seconds(self):
        calls = []
        display, ui = _make_ui(scene="theme", rotate_seconds=10, pages=["scene"])
        ui.set_background(_theme_background(calls))
        ui.register_renderer("loki_animation", _dragon_renderer(calls), priority=10)
        self.assertEqual(ui.set_scene("rotate"), "rotate")
        for now, expected in ((0.0, "theme"), (10.0, "dragon"), (20.0, "both"), (30.0, "theme")):
            self.assertTrue(ui.render(now=now, force=True))
            self.assertEqual(ui.state["active_scene"], expected)
            self.assertEqual(ui.state["scene"], "rotate")

        _, frozen = _make_ui(scene="rotate", rotate_seconds=0, pages=["scene"])
        frozen.set_background(_theme_background())
        frozen.register_renderer("loki_animation", _dragon_renderer(), priority=10)
        for now in (0.0, 25.0, 100.0):
            frozen.render(now=now, force=True)
            self.assertEqual(frozen.state["active_scene"], "theme")


class PageLayerTests(unittest.TestCase):
    def test_defaults_start_page_and_page_normalization(self):
        _, ui = _make_ui()
        self.assertEqual(ui.pages, ["scene", "brain", "tools", "krawl"])
        self.assertEqual(ui.current_page(), "scene")
        self.assertEqual(ui.state["start_page"], "scene")

        # Legacy "stats" is an alias for brain (start_page and set_page too).
        _, brain = _make_ui(start_page="stats")
        self.assertEqual(brain.current_page(), "brain")
        self.assertEqual(brain.state["page"], "brain")
        self.assertEqual(brain.state["start_page"], "brain")
        self.assertEqual(brain.set_page("stats"), "brain")

        _, indexed = _make_ui(start_page=2)
        self.assertEqual(indexed.current_page(), "tools")

        _, unknown = _make_ui(start_page="bogus", pages=["scene", "tools", "bogus"])
        self.assertEqual(unknown.pages, ["scene", "tools"])
        self.assertEqual(unknown.current_page(), "scene")

        _, stringy = _make_ui(pages="tools, scene")
        self.assertEqual(stringy.pages, ["tools", "scene"])

        _, empty = _make_ui(pages=[])
        self.assertEqual(empty.pages, ["scene", "brain", "tools", "krawl"])

        # The old three-page default upgrades so the krawl page is reachable.
        _, legacy = _make_ui(pages=["scene", "stats", "tools"])
        self.assertEqual(legacy.pages, ["scene", "brain", "tools", "krawl"])

        # Aliases resolve inside an explicit page list too.
        _, aliases = _make_ui(pages=["stats", "map", "game"])
        self.assertEqual(aliases.pages, ["brain", "krawl", "scene"])

    def test_swipe_and_tap_advance_pages(self):
        _, ui = _make_ui()
        self.assertTrue(ui.touch_swipe)
        self.assertEqual(ui.swipe("left"), "brain")
        self.assertEqual(ui.swipe("left"), "tools")
        self.assertEqual(ui.swipe("left"), "krawl")
        self.assertEqual(ui.swipe("left"), "scene")
        self.assertEqual(ui.swipe("right"), "krawl")
        self.assertEqual(ui.tap(), "scene")
        self.assertEqual(ui.tap(), "brain")
        self.assertIsNone(ui.swipe("diagonal"))
        self.assertEqual(ui.current_page(), "brain")
        self.assertEqual(ui.set_page("tools"), "tools")
        self.assertEqual(ui.set_page(0), "scene")
        self.assertIsNone(ui.set_page("nope"))
        self.assertEqual(ui.current_page(), "scene")

    def test_touch_swipe_false_disables_gestures_and_reader(self):
        _, ui = _make_ui(touch_swipe=False)
        self.assertFalse(ui.touch_swipe)
        self.assertIsNone(ui.swipe("left"))
        self.assertIsNone(ui.tap())
        self.assertEqual(ui.current_page(), "scene")
        self.assertFalse(ui.start_touch())
        self.assertIsNone(ui._touch_reader)

    def test_touch_gesture_parser_detects_tap_and_horizontal_swipes(self):
        gesture = TouchGesture(swipe_min_px=40)

        def events(*pairs):
            return [(etype, code, value) for etype, code, value in pairs]

        tap = events(
            (EV_ABS, ABS_X, 120), (EV_ABS, ABS_Y, 90),
            (EV_KEY, BTN_TOUCH, 1), (EV_KEY, BTN_TOUCH, 0),
        )
        # Taps carry the release pixel so the scene FEED/PLAY buttons can hit-test.
        self.assertEqual(gesture.feed(tap), [("tap", 120, 90)])

        swipe_left = events(
            (EV_ABS, ABS_X, 200), (EV_ABS, ABS_Y, 100),
            (EV_KEY, BTN_TOUCH, 1),
            (EV_ABS, ABS_X, 150), (EV_ABS, ABS_X, 90),
            (EV_KEY, BTN_TOUCH, 0),
        )
        self.assertEqual(gesture.feed(swipe_left), [("swipe", "left")])

        swipe_right = events(
            (EV_ABS, ABS_X, 40), (EV_ABS, ABS_Y, 100),
            (EV_KEY, BTN_TOUCH, 1),
            (EV_ABS, ABS_X, 120), (EV_ABS, ABS_X, 190),
            (EV_KEY, BTN_TOUCH, 0),
        )
        self.assertEqual(gesture.feed(swipe_right), [("swipe", "right")])

        vertical = events(
            (EV_ABS, ABS_X, 100), (EV_ABS, ABS_Y, 20),
            (EV_KEY, BTN_TOUCH, 1),
            (EV_ABS, ABS_Y, 140),
            (EV_KEY, BTN_TOUCH, 0),
        )
        self.assertEqual(gesture.feed(vertical), [("tap", 100, 140)])

        # Pressure-only taps (no X/Y reported) keep the plain ("tap",) shape.
        pressure_tap = events((EV_ABS, ABS_PRESSURE, 10), (EV_ABS, ABS_PRESSURE, 0))
        self.assertEqual(TouchGesture(swipe_min_px=40).feed(pressure_tap), [("tap",)])

        # Touch-down without trailing moves still carries the pre-down pixel.
        pre_down_tap = events(
            (EV_ABS, ABS_X, 30), (EV_ABS, ABS_Y, 290),
            (EV_KEY, BTN_TOUCH, 1), (EV_KEY, BTN_TOUCH, 0),
        )
        self.assertEqual(TouchGesture(swipe_min_px=40).feed(pre_down_tap), [("tap", 30, 290)])

        # Two gestures in one read are both reported in order.
        combined = tap + swipe_left
        self.assertEqual(gesture.feed(combined), [("tap", 120, 90), ("swipe", "left")])

    def test_state_exposes_page_scene_and_renderer(self):
        display, ui = _make_ui(scene="dragon")
        ui.register_renderer("loki_animation", _dragon_renderer(), priority=10)
        ui.set_shared_state(SHARED)
        ui.render(now=1.0, force=True)
        state = ui.state
        self.assertEqual(state["scene"], "dragon")
        self.assertEqual(state["active_scene"], "dragon")
        self.assertEqual(state["page"], "scene")
        self.assertEqual(state["pages"], ["scene", "brain", "tools", "krawl"])
        self.assertEqual(state["start_page"], "scene")
        self.assertIn("buttons", state)
        self.assertEqual(state["buttons"], {})  # 64x48 is too small for buttons
        self.assertIn("tiles", state)
        self.assertIs(state["touch_swipe"], True)
        self.assertEqual(state["rotate_seconds"], 0.0)
        self.assertEqual(state["active_renderer"], "loki_animation")

    def test_pages_reachable_without_rotation_each_shows_its_own_content(self):
        display, ui = _make_ui(width=480, height=320, scene="theme")
        ui.set_background(_theme_background())
        ui.register_renderer("loki_animation", _dragon_renderer(), priority=10)
        ui.set_shared_state(SHARED)

        ui.set_page("scene")
        ui.render(now=1.0, force=True)
        self.assertEqual(display.frames[-1].getpixel((5, 5)), THEME_COLOR)
        self.assertEqual(_count_pixels(display.frames[-1], DRAGON_COLOR), 0)

        ui.tap()  # -> brain
        ui.render(now=2.0, force=True)
        self.assertEqual(ui.state["page"], "brain")
        brain_text = "\n".join(ui.page_lines("brain"))
        self.assertIn("BRAIN", brain_text)
        self.assertIn("A2C RUN", brain_text)
        self.assertIn("REWARD", brain_text)
        self.assertIn("KRAWL RUN", brain_text)
        self.assertIn("CHIPS", brain_text)
        self.assertIn("5 run 4 fb 3 opt 1 hw", brain_text)

        ui.tap()  # -> tools
        ui.render(now=3.0, force=True)
        self.assertEqual(ui.state["page"], "tools")
        tools_text = "\n".join(ui.page_lines("tools"))
        for engine in (
            "bettercap", "mimikatz", "kismet", "wifite2", "airgeddon",
            "marauder", "gps", "hcxtools", "hashcat", "wpa_sec",
            "onlinehashcrack", "webgpsmap", "wigle",
        ):
            self.assertIn(engine, tools_text)
        for plugin in ("capture_engines", "a2c_brain", "krawl_honeypot", "themes", "display-password", "loki_animation"):
            self.assertIn(plugin, tools_text)
        for tile in ("PASSWORD:", "MEMTEMP:", "IP:", "ENGINES:", "KRAWL:"):
            self.assertIn(tile, tools_text)
        self.assertIn("A2C BRAIN:", tools_text)

        ui.tap()  # -> krawl
        ui.render(now=4.0, force=True)
        self.assertEqual(ui.state["page"], "krawl")
        krawl_text = "\n".join(ui.page_lines("krawl"))
        self.assertIn("KRAWL", krawl_text)
        self.assertIn("on map", krawl_text)

        ui.tap()  # wraps to scene
        self.assertEqual(ui.current_page(), "scene")


class StatsAndToolsPageTests(unittest.TestCase):
    def _page_ui(self, page, shared=None, **display_cfg):
        cfg = {"scene": "theme", "pages": [page], "start_page": page}
        cfg.update(display_cfg)
        _, ui = _make_ui(width=480, height=320, **cfg)
        ui.set_shared_state(SHARED if shared is None else shared)
        ui.render(now=1.0, force=True)
        return ui

    def test_capture_counts_and_count_text_never_use_missing_or_unconfigured(self):
        counts = capture_counts(SHARED)
        self.assertEqual(counts, {"run": 5, "fb": 4, "opt": 3, "hw": 1, "total": 13})
        self.assertEqual(count_text(counts), "5 run 4 fb 3 opt 1 hw")
        self.assertEqual(count_text({"run": 12, "fb": 0, "opt": 1, "hw": 0}), "12 run 1 opt")
        legacy = {"capture_engines": {"summary": {"running": 2, "missing": 3, "unconfigured": 1}}}
        self.assertEqual(
            capture_counts(legacy),
            {"run": 2, "fb": 3, "opt": 1, "hw": 0, "total": 6},
        )

    def test_tools_page_lists_every_engine_and_plugin_with_state_reason_and_fix(self):
        ui = self._page_ui("tools")
        lines = ui.page_lines("tools")
        joined = "\n".join(lines)
        self.assertTrue(lines[0].startswith("TOOLS"))
        self.assertNotIn("missing", joined.lower())
        self.assertNotIn("unconfigured", joined.lower())
        for engine in (
            "bettercap", "mimikatz", "kismet", "wifite2", "airgeddon",
            "marauder", "gps", "hcxtools", "hashcat", "wpa_sec",
            "onlinehashcrack", "webgpsmap", "wigle",
        ):
            self.assertIn(engine, joined)
        for plugin in ("capture_engines", "a2c_brain", "krawl_honeypot", "themes", "display-password", "loki_animation"):
            self.assertIn(plugin, joined)

        # Tiles come first (PASSWORD/MEMTEMP/IP/ENGINES/A2C/KRAWL/THEME/LOKI),
        # drawn by loki_tiles: one line per tile as "TITLE: body".
        for tile in ("PASSWORD:", "MEMTEMP:", "IP:", "ENGINES:", "A2C BRAIN:", "KRAWL:", "THEME:", "LOKI:"):
            self.assertTrue(any(line.startswith(tile) for line in lines), tile)
        self.assertIn("PASSWORD: Cafe: latte cracked — tap to show QR", lines)
        self.assertIn("ENGINES: 5/13 run · 4 fb 3 opt 1 hw crack Cafe: latte", lines)

        rows = {}
        for line in lines[1:]:
            parts = line.split()
            if parts[0] not in ("RUN", "FB", "OPT", "HW"):
                continue
            self.assertGreaterEqual(len(parts), 3, line)
            rows[parts[1]] = (parts[0], line)

        self.assertEqual(rows["bettercap"][0], "RUN")
        self.assertEqual(rows["mimikatz"][0], "FB")
        self.assertIn("apt install mimikatz", rows["mimikatz"][1])
        self.assertEqual(rows["marauder"][0], "HW")
        self.assertIn("attach ESP32", rows["marauder"][1])
        self.assertEqual(rows["wpa_sec"][0], "OPT")
        self.assertIn("api_key", rows["wpa_sec"][1])
        self.assertEqual(rows["onlinehashcrack"][0], "OPT")
        self.assertIn("email", rows["onlinehashcrack"][1])
        self.assertEqual(rows["wigle"][0], "FB")
        self.assertIn("no CSV yet", rows["wigle"][1])

    def test_tools_page_prefers_new_shared_state_state_reason_fix_fields(self):
        shared = {
            "plugins": [{"name": "capture_engines"}, {"name": "themes"}],
            "capture_engines": {
                "engines": {
                    "bettercap": {"state": "running", "reason": "pid 42", "fix": ""},
                    "mimikatz": {
                        "state": "degraded",
                        "reason": "python stand-in capturing",
                        "fix": "bash tools/install_capture_engines.sh",
                    },
                    "wpa_sec": {
                        "status": "running",
                        "kind": "cloud-optional",
                        "reason": "local queue active",
                        "fix": "export LOKI_WPA_SEC_API_KEY=...",
                    },
                    "marauder": {
                        "state": "hardware",
                        "reason": "ESP32 not attached",
                        "fix": "plug ESP32 into /dev/ttyUSB0",
                    },
                }
            },
            "themes": {"active": "cyber"},
        }
        ui = self._page_ui("tools", shared=shared)
        rows = {}
        for line in ui.page_lines("tools")[1:]:
            parts = line.split()
            if parts[0] not in ("RUN", "FB", "OPT", "HW"):
                continue
            rows[parts[1]] = (parts[0], " ".join(parts[2:]))
        self.assertEqual(rows["bettercap"], ("RUN", "pid 42"))
        self.assertEqual(rows["mimikatz"][0], "FB")
        self.assertIn("python stand-in capturing", rows["mimikatz"][1])
        self.assertIn("bash tools/install_capture_engines.sh", rows["mimikatz"][1])
        self.assertEqual(rows["wpa_sec"][0], "RUN")
        self.assertIn("local queue active", rows["wpa_sec"][1])
        self.assertEqual(rows["marauder"][0], "HW")
        self.assertIn("ESP32 not attached", rows["marauder"][1])
        self.assertIn("plug ESP32 into /dev/ttyUSB0", rows["marauder"][1])
        self.assertEqual(rows["themes"], ("RUN", "theme cyber"))

        tag, reason, fix = classify_engine("weird", {})
        self.assertEqual(tag, "FB")
        self.assertTrue(reason)
        self.assertTrue(fix)

    def test_tools_page_lists_a_mimikatz_clone_row_when_the_clone_is_found(self):
        shared = {
            "plugins": [{"name": "capture_engines", "status": "active"}],
            "capture_engines": {
                "engines": {"mimikatz": {"state": "waiting", "reason": "waiting for loot",
                                          "fix": ""}},
                "mimikatz_clone": {
                    "found": True, "path": "/opt/loki/mimikatz", "source": "opt",
                    "exe": "/opt/loki/mimikatz/x64/mimikatz.exe",
                    "exe_rel": "x64/mimikatz.exe", "git": True,
                    "wine": "/usr/bin/wine64", "launchable": True, "via": "wine",
                },
            },
        }
        ui = self._page_ui("tools", shared=shared)
        row = next(line for line in ui.page_lines("tools")
                   if line.startswith("RUN mimikatz clone "))
        self.assertIn("/opt/loki/mimikatz", row)
        self.assertIn("x64/mimikatz.exe", row)
        self.assertIn("wine", row)

    def test_tools_page_clone_row_is_fb_when_the_clone_cannot_launch_yet(self):
        shared = {
            "plugins": [{"name": "capture_engines", "status": "active"}],
            "capture_engines": {
                "engines": {"mimikatz": {"state": "degraded", "reason": "stand-in",
                                          "fix": "install mimikatz"}},
                "mimikatz_clone": {
                    "found": True, "path": "/opt/loki/mimikatz", "source": "opt",
                    "exe": "", "exe_rel": "", "git": True, "wine": "",
                    "launchable": False, "via": "",
                },
            },
        }
        ui = self._page_ui("tools", shared=shared)
        row = next(line for line in ui.page_lines("tools")
                   if line.startswith("FB mimikatz clone "))
        self.assertIn("/opt/loki/mimikatz", row)
        self.assertIn("source only", row)
        self.assertIn("add x64/mimikatz.exe", row)

    def test_brain_page_shows_reward_breakdown_ai_krawl_and_chips(self):
        shared = dict(SHARED)
        shared["a2c_brain"] = dict(
            SHARED["a2c_brain"],
            last_reward=3.85,
            last_value=0.12,
            reward_clip=10.0,
            reward_breakdown={
                "terms": {
                    "cracks": 3.0,
                    "engines_up": 0.5,
                    "pet": 0.5,
                    "metasploit_actions": -0.15,
                },
                "total": 3.85,
                "clip": 10.0,
                "capped": False,
                "reason": "ok",
            },
            observation={
                "ap_count": 3,
                "client_count": 5,
                "error_count": 0,
                "running_count": 6,
                "crack_count": 2,
                "delta_cracks": 1,
            },
            action_probs={"scan": 0.64, "probe": 0.18, "attack": 0.1, "idle": 0.08},
            hint="scan the airwaves",
        )
        shared["pet"] = {"fed": 3, "plays": 1, "mood": "happy", "level": 1}
        _, ui = _make_ui(width=480, height=320, scene="theme", pages=["brain"], start_page="brain")
        ui.set_shared_state(shared)
        ui.set_chip("theme", "THEME mick_and_rorty")
        ui.set_chip("a2c", "A2C L scan 64%")
        ui.render(now=1.0, force=True)
        lines = ui.page_lines("brain")
        text = "\n".join(lines)
        self.assertTrue(lines[0].startswith("BRAIN"))
        self.assertIn("A2C RUN scan 64%", text)
        self.assertIn("REWARD +3.85 / 10.0 clip", text)
        self.assertIn("  cracks +3.00", lines)
        self.assertIn("  engines_up +0.50", lines)
        self.assertIn("  pet +0.50", lines)
        self.assertIn("  metasploit_actions -0.15", lines)
        self.assertIn("OBS ap 3 cl 5 err 0 run 6 crack 2 +cr 1", text)
        self.assertIn("PROBS scan 64% probe 18% attack 10% idle 8%", text)
        self.assertIn("HINT scan the airwaves", text)
        self.assertIn("PET fed 3 · plays 1 · happy · L1", text)
        self.assertIn("KRAWL RUN online", text)
        self.assertIn("ENGINES 5 run 4 fb 3 opt 1 hw / 13", text)
        self.assertIn("CHIPS THEME mick_and_rorty | A2C L scan 64%", text)
        self.assertNotIn("missing", text.lower())
        self.assertNotIn("unconfigured", text.lower())

        # Without a breakdown the page still shows the reward line + note.
        plain = self._page_ui("brain")
        plain_text = "\n".join(plain.page_lines("brain"))
        self.assertIn("BRAIN", plain_text)
        self.assertIn("REWARD n/a", plain_text)
        self.assertIn("terms: not reported yet", plain_text)

        # Legacy "stats" is an alias: same page, same text.
        legacy = self._page_ui("stats")
        self.assertEqual(legacy.state["page"], "brain")
        self.assertTrue(legacy.page_lines("stats")[0].startswith("BRAIN"))

        # Capped reward is flagged on the reward line.
        capped = dict(shared)
        capped["a2c_brain"] = dict(
            shared["a2c_brain"],
            last_reward=10.0,
            reward_breakdown={
                "terms": {"cracks": 12.0},
                "total": 10.0,
                "clip": 10.0,
                "capped": True,
                "reason": "capped",
            },
        )
        _, capped_ui = _make_ui(width=480, height=320, scene="theme", pages=["brain"], start_page="brain")
        capped_ui.set_shared_state(capped)
        capped_ui.render(now=1.0, force=True)
        self.assertIn("REWARD +10.00 / 10.0 clip capped", "\n".join(capped_ui.page_lines("brain")))

    def test_chip_dock_and_status_never_print_missing_or_unconfigured(self):
        _, ui = _make_ui(width=200, height=80, scene="theme", rotate_seconds=0)
        ui.set_shared_state(SHARED)
        ui.set_chip("capture_engines", "CAP 0 run/13 | 9 missing", color=(255, 200, 90))
        ui.set_chip("other", "2 unconfigured ready", color=(1, 2, 3))
        ui.set_status("CAP 0 run/13 | 9 missing | crack Cafe")
        self.assertEqual(ui.state["chips"]["capture_engines"], "CAP 5 run 4 fb 3 opt 1 hw")
        self.assertEqual(ui.state["chips"]["other"], "2 opt ready")
        self.assertEqual(ui.state["status"], "CAP 5 run 4 fb 3 opt 1 hw | crack Cafe")
        self.assertTrue(ui.render(now=1.0, force=True))
        for value in ui.state["chips"].values():
            self.assertNotIn("missing", value.lower())
            self.assertNotIn("unconfigured", value.lower())
        self.assertNotIn("missing", ui.state["status"].lower())

        # Without shared_state the sanitizer still scrubs both words.
        _, bare = _make_ui(width=200, height=80)
        bare.set_chip("capture_engines", "CAP 0 run/13 | 9 missing")
        self.assertEqual(bare.state["chips"]["capture_engines"], "CAP 0 run/13 | 9 fb")
        self.assertEqual(sanitize_terms("3 unconfigured, 2 missing"), "3 opt, 2 fb")

    def test_chip_dock_visible_on_scene_stats_and_tools_pages(self):
        display, ui = _make_ui(width=480, height=320, scene="theme", rotate_seconds=0)
        ui.set_background(_theme_background())
        ui.set_shared_state(SHARED)
        ui.set_chip("theme", "THEME mick_and_rorty", color=(255, 0, 0))
        for page in ("scene", "brain", "tools", "krawl"):
            ui.set_page(page)
            self.assertTrue(ui.render(now=1.0 + len(page), force=True))
            frame = display.frames[-1]
            self.assertEqual(ui.state["page"], page)
            top_right = {
                frame.getpixel((x, y)) for x in range(240, 478) for y in range(4, 20)
            }
            self.assertIn(CHIP_BOX, top_right, page)

    def test_stats_page_falls_back_to_registered_panel_when_shared_state_empty(self):
        display, ui = _make_ui(width=64, height=48, scene="theme", pages=["stats"], start_page="stats")
        ui.register_renderer(
            "capture_engines",
            lambda w, h: Image.new("RGB", (w, h), (0, 128, 255)),
            priority=5,
        )
        ui.render(now=1.0, force=True)
        self.assertEqual(display.frames[-1].getpixel((5, 5)), (0, 128, 255))
        self.assertEqual(ui.state["active_renderer"], "capture_engines")


class MainWiringTests(unittest.TestCase):
    def test_main_attaches_shared_state_and_starts_touch_reader(self):
        import main

        class _RecordingPlugin:
            def __init__(self, config=None):
                self.config = config

            def on_start(self, loki):
                pass

            def on_tick(self, state):
                pass

        module = types.SimpleNamespace(Plugin=_RecordingPlugin, __name__="plugins.demo")
        fake_ui = mock.Mock()
        fake_ui.state = {"rendered": 1, "renderers": [], "status": "", "page": "scene"}
        fake_ui.render = mock.Mock(return_value=True)
        fake_display = mock.Mock()
        fake_display.available = True

        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text("[plugins.demo]\nenabled = true\n", encoding="utf-8")
            with (
                mock.patch.object(main, "get_config_path", return_value=config_path),
                mock.patch.object(main, "discover_plugins", return_value={"demo": module}),
                mock.patch.object(main, "init_display", return_value=fake_display),
                mock.patch("loki_ui.LokiUI", return_value=fake_ui),
                mock.patch.object(main.time, "sleep", side_effect=KeyboardInterrupt),
            ):
                main.main()

        fake_ui.set_shared_state.assert_called_once()
        self.assertIsInstance(fake_ui.set_shared_state.call_args[0][0], dict)
        fake_ui.start_touch.assert_called_once_with()

    def test_main_wires_scene_switcher_and_publishes_scene_state(self):
        import main

        class _RecordingPlugin:
            def __init__(self, config=None):
                self.config = config

            def on_start(self, loki):
                pass

            def on_tick(self, state):
                pass

        module = types.SimpleNamespace(Plugin=_RecordingPlugin, __name__="plugins.demo")
        fake_ui = mock.Mock()
        fake_ui.state = {
            "rendered": 1,
            "renderers": [],
            "status": "",
            "page": "scene",
            "scene": "both",
            "active_scene": "both",
            "active_renderer": "themes+loki_animation",
        }
        fake_ui.scene_options = ["theme", "dragon", "both", "rotate"]
        fake_ui.render = mock.Mock(return_value=True)
        fake_display = mock.Mock()
        fake_display.available = True
        fake_web = mock.Mock()
        fake_web.host = "127.0.0.1"
        fake_web.port = 8082

        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text(
                "[plugins.demo]\nenabled = true\n\n[ui.web]\nenabled = true\n",
                encoding="utf-8",
            )
            with (
                mock.patch.object(main, "get_config_path", return_value=config_path),
                mock.patch.object(main, "discover_plugins", return_value={"demo": module}),
                mock.patch.object(main, "init_display", return_value=fake_display),
                mock.patch("loki_ui.LokiUI", return_value=fake_ui),
                mock.patch("web_ui.ConfigWebUI", return_value=fake_web),
                mock.patch.object(main.time, "sleep", side_effect=KeyboardInterrupt),
            ):
                main.main()

        fake_web.set_screen_source.assert_called_once_with(fake_ui)
        fake_web.set_scene_switcher.assert_called_once_with(fake_ui.set_scene)
        shared_state = fake_ui.set_shared_state.call_args[0][0]
        self.assertEqual(shared_state["scene_options"], ["theme", "dragon", "both", "rotate"])
        self.assertEqual(shared_state["themes"]["scene"], "both")
        self.assertEqual(shared_state["themes"]["scenes"], ["theme", "dragon", "both", "rotate"])
        self.assertEqual(shared_state["ui"]["scene"], "both")
        self.assertEqual(shared_state["ui"]["active_renderer"], "themes+loki_animation")

    def test_main_loop_swaps_complete_frame_state_for_readers(self):
        import main

        snapshots = []
        seen = {}

        class _Plug:
            def __init__(self, config=None):
                self.config = config
                self.ticks = 0

            def on_start(self, loki):
                seen["shared"] = loki.shared_state

            def on_tick(self, state):
                self.ticks += 1
                seen["state"] = state
                # While a frame is being built, readers of the shared dict
                # must still see the previous complete frame, never a
                # cleared or half-built one.
                snapshots.append(dict(seen["shared"]))

        module = types.SimpleNamespace(Plugin=_Plug, __name__="plugins.demo")
        fake_ui = mock.Mock()
        fake_ui.state = {
            "rendered": 1,
            "renderers": [],
            "status": "",
            "page": "scene",
            "scene": "theme",
            "active_scene": "theme",
            "active_renderer": "themes",
        }
        fake_ui.scene_options = ["theme", "dragon", "both", "rotate"]
        fake_ui.render = mock.Mock(return_value=True)
        fake_display = mock.Mock()
        fake_display.available = True

        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text("[plugins.demo]\nenabled = true\n", encoding="utf-8")
            with (
                mock.patch.object(main, "get_config_path", return_value=config_path),
                mock.patch.object(main, "discover_plugins", return_value={"demo": module}),
                mock.patch.object(main, "init_display", return_value=fake_display),
                mock.patch("loki_ui.LokiUI", return_value=fake_ui),
                mock.patch.object(main.time, "sleep", side_effect=[None, KeyboardInterrupt]),
            ):
                main.main()

        self.assertNotIn("ui", snapshots[0])
        self.assertNotIn("scene_options", snapshots[0])
        self.assertIsNot(seen["state"], seen["shared"])
        first_complete = snapshots[1]
        self.assertEqual(first_complete["ui"]["scene"], "theme")
        self.assertEqual(first_complete["ui"]["active_renderer"], "themes")
        self.assertEqual(first_complete["themes"]["scene"], "theme")
        self.assertEqual(first_complete["themes"]["scenes"], ["theme", "dragon", "both", "rotate"])
        self.assertEqual(first_complete["scene_options"], ["theme", "dragon", "both", "rotate"])
        self.assertEqual(first_complete["plugins"], [{"name": "demo", "status": "active"}])

    def test_loki_ui_start_touch_starts_and_stops_reader(self):
        _, ui = _make_ui(touch_swipe=True)
        with mock.patch("loki_ui.TouchPageReader") as reader_cls:
            reader = reader_cls.return_value
            self.assertTrue(ui.start_touch())
            reader_cls.assert_called_once()
            kwargs = reader_cls.call_args.kwargs
            self.assertEqual(kwargs["on_tap"], ui.tap)
            self.assertEqual(kwargs["on_swipe"], ui.swipe)
            reader.start.assert_called_once()
            self.assertFalse(ui.start_touch())
            ui.close()
            reader.stop.assert_called_once()


    def test_system_stats_include_host_ip_fields(self):
        import main

        stats = main._system_stats()
        self.assertIn("ip", stats)
        self.assertIn("ips", stats)
        self.assertIsInstance(stats["ips"], list)
        self.assertIsInstance(stats["ip"], str)
        if stats["ips"]:
            self.assertEqual(stats["ip"], stats["ips"][0])
        with mock.patch.object(main, "host_ipv4s", return_value=["192.168.1.50"]):
            self.assertEqual(main._system_stats()["ip"], "192.168.1.50")
        self.assertIsInstance(main.host_ipv4s(), list)

    def test_main_loop_publishes_krawl_map_and_keeps_pet_actions_list(self):
        import main

        seen = {"states": []}

        class _Krawl:
            def __init__(self, config=None):
                self.config = config

            def map_snapshot(self):
                return {"enabled": True, "online": True, "entries": [{"ip": "1.2.3.4"}]}

        class _Demo:
            def __init__(self, config=None):
                self.config = config

            def on_start(self, loki):
                seen["shared"] = loki.shared_state

            def on_tick(self, state):
                seen["states"].append(state)
                if len(seen["states"]) == 1:
                    state["pet_actions"].append(
                        {"action": "feed", "ts": 1.0, "source": "screen"}
                    )

        krawl_module = types.SimpleNamespace(Plugin=_Krawl, __name__="plugins.krawl_honeypot")
        demo_module = types.SimpleNamespace(Plugin=_Demo, __name__="plugins.demo")
        fake_ui = mock.Mock()
        fake_ui.state = {"rendered": 1, "renderers": [], "status": "", "page": "scene"}
        fake_ui.render = mock.Mock(return_value=True)
        fake_display = mock.Mock()
        fake_display.available = True

        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text("[plugins.demo]\nenabled = true\n", encoding="utf-8")
            with (
                mock.patch.object(main, "get_config_path", return_value=config_path),
                mock.patch.object(
                    main,
                    "discover_plugins",
                    return_value={"krawl_honeypot": krawl_module, "demo": demo_module},
                ),
                mock.patch.object(main, "init_display", return_value=fake_display),
                mock.patch("loki_ui.LokiUI", return_value=fake_ui),
                mock.patch.object(main.time, "sleep", side_effect=[None, None, KeyboardInterrupt]),
            ):
                main.main()

        first, second = seen["states"][0], seen["states"][1]
        self.assertIn("krawl_map", first)
        self.assertEqual(first["krawl_map"]["entries"], [{"ip": "1.2.3.4"}])
        self.assertIn("krawl_map", second)
        self.assertIn("ip", first["system"])
        self.assertIsInstance(first["system"]["ips"], list)
        self.assertIsInstance(first["pet_actions"], list)
        # Same list object across the frame swap; the queued tap survives.
        self.assertIs(first["pet_actions"], second["pet_actions"])
        self.assertEqual(
            second["pet_actions"], [{"action": "feed", "ts": 1.0, "source": "screen"}]
        )

    def test_main_detaches_dragon_attacker_map_when_krawl_page_is_configured(self):
        import main

        def run(pages):
            calls = []

            class _Dragon:
                def __init__(self, config=None):
                    self.config = config

                def set_attacker_map(self, source):
                    calls.append(source)

                def set_plugin_summary(self, lines, screen_size=None):
                    pass

                def on_tick(self, state):
                    pass

            class _Krawl:
                def __init__(self, config=None):
                    self.config = config

                def bind_dragon(self, dragon):
                    calls.append("bind")

                def map_snapshot(self):
                    return {"enabled": True, "online": False, "entries": []}

            dragon_module = types.SimpleNamespace(Plugin=_Dragon, __name__="plugins.loki_animation")
            krawl_module = types.SimpleNamespace(Plugin=_Krawl, __name__="plugins.krawl_honeypot")
            fake_ui = mock.Mock()
            fake_ui.state = {"rendered": 1, "renderers": [], "status": "", "page": "scene"}
            fake_ui.pages = list(pages)
            fake_ui.render = mock.Mock(return_value=True)
            fake_display = mock.Mock()
            fake_display.available = True

            with tempfile.TemporaryDirectory() as directory:
                config_path = Path(directory) / "config.toml"
                config_path.write_text("[plugins.demo]\nenabled = true\n", encoding="utf-8")
                with (
                    mock.patch.object(main, "get_config_path", return_value=config_path),
                    mock.patch.object(
                        main,
                        "discover_plugins",
                        return_value={
                            "loki_animation": dragon_module,
                            "krawl_honeypot": krawl_module,
                        },
                    ),
                    mock.patch.object(main, "init_display", return_value=fake_display),
                    mock.patch("loki_ui.LokiUI", return_value=fake_ui),
                    mock.patch.object(main.time, "sleep", side_effect=KeyboardInterrupt),
                ):
                    main.main()
            return calls

        self.assertEqual(
            run(["scene", "brain", "tools", "krawl"]), ["bind", None]
        )
        self.assertEqual(run(["scene", "brain", "tools"]), ["bind"])


class SceneApiAgreementTests(unittest.TestCase):
    """POST /api/scene, /api/status["ui"], /api/stats and the live frame agree."""

    def _request(self, port, path, method="GET", body=None, content_type=None):
        headers = {"Content-Type": content_type} if content_type else {}
        request = Request(
            f"http://127.0.0.1:{port}{path}", data=body, method=method, headers=headers
        )
        try:
            with urlopen(request) as response:
                return response.status, response.read()
        except HTTPError as error:
            try:
                return error.code, error.read()
            finally:
                error.close()

    def _post_name(self, port, path, name):
        return self._request(
            port,
            path,
            method="POST",
            body=f"name={name}".encode(),
            content_type="application/x-www-form-urlencoded",
        )

    def _build(self, scene="theme", rotate_seconds=0):
        import main as main_module
        from plugins.themes import ThemesPlugin
        from web_ui import ConfigWebUI

        shared = {}
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        config_path = root / "config.toml"
        config_path.write_text("[ui.web]\naddress = \"127.0.0.1\"\n", encoding="utf-8")

        display = _FakeDisplay()
        config = {
            "plugins": {
                "display": {
                    "scene": scene,
                    "rotate_seconds": rotate_seconds,
                    "pages": ["scene"],
                },
                "themes": {"active": "lair", "state_path": str(root / "theme.txt")},
            }
        }
        ui = LokiUI(display, config=config, width=64, height=48, fps=1000)
        ui.set_shared_state(shared)
        ui.register_renderer("loki_animation", _dragon_renderer(), priority=10)
        themes = ThemesPlugin(config["plugins"]["themes"])
        themes.on_start(types.SimpleNamespace(ui=ui))
        self.addCleanup(themes.on_stop)

        web = ConfigWebUI(config_path, port=0, shared_state=shared)
        web.start()
        self.addCleanup(web.stop)
        web.set_screen_source(ui)
        web.set_theme_switcher(themes.switch)
        web.set_scene_switcher(ui.set_scene)
        port = web.server.server_address[1]

        def tick(now):
            ui.render(now=now, force=True)
            shared["ui"] = ui.state
            main_module.publish_scene_state(shared, ui)

        return ui, display, themes, port, tick

    def test_scene_api_switches_live_and_status_stats_agree(self):
        ui, display, themes, port, tick = self._build(scene="theme", rotate_seconds=0)
        theme_px = themes.backdrop(64, 48).getpixel((5, 5))
        self.assertNotEqual(theme_px, DRAGON_COLOR)

        tick(1.0)
        frame = display.frames[-1]
        self.assertEqual(frame.getpixel((5, 5)), theme_px)
        self.assertNotEqual(frame.getpixel((0, 0)), DRAGON_COLOR)

        status, body = self._request(port, "/api/status")
        self.assertEqual(status, HTTPStatus.OK)
        payload = json.loads(body)
        self.assertEqual(payload["ui"]["scene"], "theme")
        self.assertEqual(payload["ui"]["active_scene"], "theme")
        self.assertEqual(payload["ui"]["active_renderer"], "themes")
        self.assertEqual(payload["ui"]["rotate_seconds"], 0)
        self.assertEqual(payload["ui"]["page"], "scene")
        self.assertEqual(payload["ui"]["pages"], ["scene"])
        self.assertEqual(payload["ui"]["start_page"], "scene")
        self.assertIs(payload["ui"]["touch_swipe"], True)

        status, body = self._post_name(port, "/api/scene", "dragon")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(json.loads(body), {"active": "dragon"})
        tick(2.0)
        frame = display.frames[-1]
        self.assertEqual(frame.getpixel((0, 0)), DRAGON_COLOR)
        self.assertEqual(frame.getpixel((5, 5)), (0, 0, 0))

        status, body = self._request(port, "/api/status")
        payload = json.loads(body)
        self.assertEqual(payload["ui"]["scene"], "dragon")
        self.assertEqual(payload["ui"]["active_scene"], "dragon")
        self.assertEqual(payload["ui"]["active_renderer"], "loki_animation")

        status, body = self._request(port, "/api/stats")
        self.assertEqual(status, HTTPStatus.OK)
        stats = json.loads(body)
        self.assertEqual(stats["themes"]["scene"], "dragon")
        self.assertEqual(stats["themes"]["scenes"], ["theme", "dragon", "both", "rotate"])
        self.assertEqual(stats["scene"]["active"], "dragon")
        self.assertEqual(stats["scene"]["options"], ["theme", "dragon", "both", "rotate"])
        self.assertEqual(stats["scene"]["renderer"], "loki_animation")
        self.assertEqual(stats["ui"]["scene"], "dragon")

        status, body = self._post_name(port, "/api/scene", "both")
        self.assertEqual(status, HTTPStatus.OK)
        tick(3.0)
        self.assertEqual(display.frames[-1].getpixel((0, 0)), DRAGON_COLOR)
        self.assertEqual(display.frames[-1].getpixel((5, 5)), theme_px)
        self.assertEqual(ui.state["active_renderer"], "themes+loki_animation")

        status, body = self._post_name(port, "/api/scene", "bogus")
        self.assertEqual(status, HTTPStatus.BAD_REQUEST)
        self.assertEqual(ui.scene, "both")
        self.assertEqual(json.loads(body)["error"], "unknown scene")

    def test_scene_rotate_api_cycles_frames_without_restart(self):
        ui, display, themes, port, tick = self._build(scene="theme", rotate_seconds=10)
        theme_px = themes.backdrop(64, 48).getpixel((5, 5))
        status, body = self._post_name(port, "/api/scene", "rotate")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(json.loads(body), {"active": "rotate"})
        expected = (
            (0.0, "theme", theme_px, None),
            (10.0, "dragon", (0, 0, 0), DRAGON_COLOR),
            (20.0, "both", theme_px, DRAGON_COLOR),
            (30.0, "theme", theme_px, None),
        )
        for now, active_scene, inner_px, corner_px in expected:
            tick(now)
            frame = display.frames[-1]
            self.assertEqual(ui.state["active_scene"], active_scene)
            self.assertEqual(ui.state["scene"], "rotate")
            self.assertEqual(frame.getpixel((5, 5)), inner_px)
            if corner_px is None:
                self.assertNotEqual(frame.getpixel((0, 0)), DRAGON_COLOR)
            else:
                self.assertEqual(frame.getpixel((0, 0)), corner_px)

    def test_theme_api_switches_the_backdrop_live_without_restart(self):
        ui, display, themes, port, tick = self._build(scene="theme")
        tick(1.0)
        first = display.frames[-1].tobytes()
        status, body = self._post_name(port, "/api/theme", "cyber")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(json.loads(body), {"active": "cyber"})
        tick(2.0)
        frame = display.frames[-1]
        self.assertNotEqual(frame.tobytes(), first)
        self.assertEqual(frame.getpixel((5, 5)), themes.backdrop(64, 48).getpixel((5, 5)))
        self.assertNotEqual(frame.getpixel((0, 0)), DRAGON_COLOR)
        self.assertEqual(ui.state["active_renderer"], "themes")


class SceneButtonsTests(unittest.TestCase):
    def _scene_ui(self, shared=None, **display_cfg):
        cfg = {"scene": "theme"}
        cfg.update(display_cfg)
        display, ui = _make_ui(width=480, height=320, **cfg)
        ui.set_background(_theme_background())
        ui.register_renderer("loki_animation", _dragon_renderer(), priority=10)
        ui.set_shared_state(dict(SHARED) if shared is None else shared)
        ui.render(now=50.0, force=True)
        return display, ui

    @staticmethod
    def _center(rect):
        return ((rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2)

    def test_scene_draws_feed_play_buttons_with_hit_rects_only_on_scene(self):
        display, ui = self._scene_ui()
        buttons = ui.state["buttons"]
        self.assertEqual(set(buttons), {"feed", "play"})
        frame = display.frames[-1]
        for action, rect in buttons.items():
            x0, y0, x1, y1 = rect
            self.assertLess(x0, x1)
            self.assertLess(y0, y1)
            self.assertGreaterEqual(x0, 0)
            self.assertLessEqual(x1, 480)
            self.assertLessEqual(y1, 320 - 12)  # above the page strip
            colors = {
                frame.getpixel((x, y))
                for x in range(x0, x1 + 1)
                for y in range(y0, y1 + 1)
            }
            self.assertIn(BUTTON_FILL, colors, action)
            self.assertIn(BUTTON_EDGE, colors, action)
        self.assertLess(buttons["feed"][0], buttons["play"][0])

        # Buttons are a scene-page overlay: other pages expose no hit boxes.
        ui.set_page("brain")
        ui.render(now=51.0, force=True)
        self.assertEqual(ui.state["buttons"], {})

    def test_tap_feed_and_play_call_pet_action_once_and_never_the_interact_handler(self):
        calls = []
        interactions = []

        def pet_action(kind):
            calls.append(kind)
            return {"ok": True, "action": kind, "message": f"+2 XP — {kind} Loki", "xp_gained": 2}

        shared = dict(SHARED)
        shared["pet_action"] = pet_action
        shared["interact_handler"] = lambda kind: interactions.append(kind)
        display, ui = self._scene_ui(shared)
        buttons = ui.state["buttons"]

        self.assertEqual(ui.tap_at(*self._center(buttons["feed"])), "+2 XP — feed Loki")
        self.assertEqual(calls, ["feed"])
        self.assertEqual(interactions, [])  # never double-fed through the dragon
        self.assertEqual(ui.state["page"], "scene")
        self.assertEqual(
            ui.state["pet_action"],
            {"action": "feed", "ok": True, "message": "+2 XP — feed Loki"},
        )

        self.assertEqual(ui.tap_at(*self._center(buttons["play"])), "+2 XP — play Loki")
        self.assertEqual(calls, ["feed", "play"])
        self.assertEqual(interactions, [])
        self.assertEqual(ui.state["pet_action"]["action"], "play")

        # Toast is drawn while fresh and gone once expired (buttons unchanged).
        ui.render(now=time.monotonic(), force=True)
        with_toast = display.frames[-1].tobytes()
        ui.render(now=ui._toast["until"] + 1.0, force=True)
        without_toast = display.frames[-1].tobytes()
        self.assertNotEqual(with_toast, without_toast)
        self.assertEqual(ui.state["buttons"], buttons)

    def test_tap_feed_and_play_drive_the_real_pet_actions_plugin(self):
        from plugins.pet_actions import PetActionsPlugin

        root = {}
        plugin = PetActionsPlugin({"persist": False})
        plugin.on_start(types.SimpleNamespace(shared_state=root))
        self.assertTrue(callable(root.get("pet_action")))

        display, ui = self._scene_ui(root)
        toast = ui.tap_at(*self._center(ui.state["buttons"]["feed"]))
        self.assertIn("munched", toast)
        pet = root["pet"]
        self.assertEqual((pet["fed"], pet["plays"]), (1, 0))

        ui.render(now=51.0, force=True)
        toast = ui.tap_at(*self._center(ui.state["buttons"]["play"]))
        self.assertIn("chased", toast)
        pet = root["pet"]
        self.assertEqual((pet["fed"], pet["plays"]), (1, 1))
        self.assertEqual(pet["last_message"], toast)

        # The same counts show up on the BRAIN page's PET line.
        ui.set_page("brain")
        ui.render(now=52.0, force=True)
        pet_lines = [line for line in ui.page_lines("brain") if line.startswith("PET ")]
        self.assertTrue(pet_lines, ui.page_lines("brain"))
        self.assertIn("fed 1 · plays 1", pet_lines[0])

    def test_tap_play_appends_to_pet_actions_queue_when_no_hook(self):
        shared = dict(SHARED)
        shared["pet_actions"] = []
        display, ui = self._scene_ui(shared)
        rect = ui.state["buttons"]["play"]
        message = ui.tap_at(*self._center(rect))
        self.assertEqual(len(shared["pet_actions"]), 1)
        entry = shared["pet_actions"][0]
        self.assertEqual(entry["action"], "play")
        self.assertEqual(entry["source"], "screen")
        self.assertIsInstance(entry["ts"], float)
        self.assertTrue(message)

    def test_tap_falls_back_to_interact_handler_without_pet_hook_or_queue(self):
        calls = []
        shared = dict(SHARED)
        shared["interact_handler"] = lambda kind: (
            calls.append(kind) or {"message": f"+3 XP — {kind}"}
        )
        display, ui = self._scene_ui(shared)
        rect = ui.state["buttons"]["feed"]
        message = ui.tap_at(*self._center(rect))
        self.assertEqual(calls, ["feed"])
        self.assertEqual(message, "+3 XP — feed")

    def test_tap_away_from_buttons_and_on_arrows_switches_pages(self):
        shared = dict(SHARED)
        shared["pet_actions"] = []
        display, ui = self._scene_ui(shared)
        # Middle of the screen: advances to the next page.
        self.assertEqual(ui.tap_at(240, 150), "brain")
        self.assertEqual(ui.state["page"], "brain")
        # Right arrow zone advances; left arrow goes back.
        self.assertEqual(ui.tap_at(474, 310), "tools")
        self.assertEqual(ui.tap_at(6, 310), "brain")
        ui.set_page("scene")
        self.assertEqual(ui.tap_at(6, 310), "krawl")  # wraps backwards from scene
        self.assertEqual(ui.tap_at(474, 310), "scene")
        self.assertEqual(shared["pet_actions"], [])  # no button was hit

    def test_touch_reader_forwards_tap_coordinates_and_falls_back_to_plain_call(self):
        taps = []
        swipes = []
        reader = TouchPageReader(
            on_tap=lambda x, y: taps.append((x, y)), on_swipe=swipes.append
        )
        reader._dispatch([("tap", 12, 34), ("swipe", "left")])
        self.assertEqual(taps, [(12, 34)])
        self.assertEqual(swipes, ["left"])

        plain = []
        reader2 = TouchPageReader(on_tap=lambda: plain.append(1), on_swipe=swipes.append)
        reader2._dispatch([("tap", 12, 34), ("tap",)])
        self.assertEqual(plain, [1, 1])


class ToolsTilesAndHelpersTests(unittest.TestCase):
    def _tools_ui(self, shared, **display_cfg):
        cfg = {"scene": "theme", "pages": ["tools"], "start_page": "tools"}
        cfg.update(display_cfg)
        _, ui = _make_ui(width=480, height=320, **cfg)
        ui.set_shared_state(shared)
        ui.render(now=1.0, force=True)
        return ui

    def test_tools_tiles_show_passwords_memtemp_ip_engines_krawl_theme_dragon_pet(self):
        shared = dict(SHARED)
        shared["system"] = {
            "cpu_temp": 52.3,
            "cpu_load": 14.0,
            "ram": "512 / 1024 MB",
            "ram_pct": 42.0,
            "ip": "192.168.1.42",
            "ips": ["192.168.1.42", "10.0.0.5"],
        }
        shared["pet"] = {"fed": 3, "plays": 1, "mood": "happy", "level": 1}
        shared["plugins"] = list(SHARED["plugins"]) + [{"name": "pet_actions", "status": "active"}]
        ui = self._tools_ui(shared)
        tiles = ui.state["tiles"]
        by_id = {tile["id"]: tile for tile in tiles}
        self.assertEqual(by_id["display-password"]["lines"], ["Cafe: latte", "cracked — tap to show QR"])
        self.assertEqual(by_id["memtemp"]["lines"], ["CPU 52.3C 14%", "RAM 42% 512 / 1024 MB"])
        self.assertEqual(by_id["network"]["lines"][0], "192.168.1.42")
        self.assertIn("10.0.0.5", by_id["network"]["lines"][1])
        self.assertEqual(by_id["capture_engines"]["lines"], ["5/13 run · 4 fb 3 opt 1 hw", "crack Cafe: latte"])
        self.assertEqual(by_id["a2c_brain"]["lines"], ["scan 64% · 27 steps", "src capture"])
        self.assertEqual(by_id["krawl_honeypot"]["lines"], ["online · 1 hits", "2 creds captured"])
        self.assertEqual(by_id["themes"]["lines"], ["Mick And Rorty", "mick_and_rorty"])
        self.assertEqual(by_id["loki_animation"]["lines"][0], "adult · L3 · happy")
        self.assertEqual(by_id["pet_actions"]["lines"], ["fed 3 · plays 1", "happy"])
        for expected in (
            "display-password", "memtemp", "network", "capture_engines", "a2c_brain",
            "krawl_honeypot", "themes", "loki_animation", "pet_actions",
        ):
            self.assertIn(expected, by_id)
        lines = ui.page_lines("tools")
        for tile_line in (
            "PASSWORD: Cafe: latte cracked — tap to show QR",
            "MEMTEMP: CPU 52.3C 14% RAM 42% 512 / 1024 MB",
            "ENGINES: 5/13 run · 4 fb 3 opt 1 hw crack Cafe: latte",
            "A2C BRAIN: scan 64% · 27 steps src capture",
            "KRAWL: online · 1 hits 2 creds captured",
            "THEME: Mick And Rorty mick_and_rorty",
            "LOKI: adult · L3 · happy XP 0",
            "PET ACTIONS: fed 3 · plays 1 happy",
        ):
            self.assertIn(tile_line, lines)
        self.assertTrue(any(line.startswith("IP: 192.168.1.42 ") for line in lines))
        for tile in tiles:
            self.assertEqual(tile["page"], "tools")
            self.assertGreater(tile["w"], 0)
            self.assertGreater(tile["h"], 0)
            self.assertGreaterEqual(tile["x"], 0)
            self.assertLessEqual(tile["x"] + tile["w"], 480)
            self.assertLessEqual(tile["y"] + tile["h"], 320)
            self.assertTrue(tile["title"])
            self.assertTrue(tile["lines"])
        rects = [(t["x"], t["y"], t["x"] + t["w"], t["y"] + t["h"]) for t in tiles]
        for index, first in enumerate(rects):
            for second in rects[index + 1:]:
                overlap = (
                    first[0] < second[2] and second[0] < first[2]
                    and first[1] < second[3] and second[1] < first[3]
                )
                self.assertFalse(overlap, (first, second))

    def test_tools_tiles_handle_no_system_data_and_display_password_value_fallback(self):
        shared = dict(SHARED)
        shared["capture_engines"] = dict(SHARED["capture_engines"], cracks=[])
        _, ui = _make_ui(width=480, height=320, scene="theme", pages=["tools"], start_page="tools")
        ui.set_shared_state(shared)
        ui.set("display-password", "HomeNet: hunter2")
        ui.render(now=1.0, force=True)
        lines = ui.page_lines("tools")
        self.assertIn("PASSWORD: HomeNet: hunter2", lines)
        self.assertIn("MEMTEMP: waiting for stats no CPU/RAM yet", lines)
        self.assertTrue(any(line.startswith("IP: ") for line in lines))

    def test_tools_page_uses_loki_tiles_module_when_available_and_falls_back_on_error(self):
        recorded = {}

        def render_tiles(shared, width, height, renderer_names=None, top=0, bottom=0):
            recorded.update(
                width=width, height=height, top=top, bottom=bottom,
                renderer_names=list(renderer_names or []),
            )
            frame = Image.new("RGB", (width, height), (10, 14, 24))
            tiles = [{
                "id": "display-password",
                "title": "PASSWORDS",
                "tag": "RUN",
                "color": (255, 210, 120),
                "lines": ["Cafe: latte"],
                "text": "Cafe: latte",
                "x": 4, "y": 4, "w": 100, "h": 30,
                "col": 0, "row": 0, "cols": 1, "rows": 1,
                "page": "tools",
            }]
            return frame, tiles

        def tiles_to_lines(tiles):
            return [f"{tile['title']}: {' '.join(tile['lines'])}" for tile in tiles]

        fake = types.SimpleNamespace(render_tiles=render_tiles, tiles_to_lines=tiles_to_lines)
        with mock.patch.dict(sys.modules, {"loki_tiles": fake}):
            _, ui = _make_ui(width=480, height=320, scene="theme", pages=["tools"], start_page="tools")
            ui.register_renderer("a2c_brain", lambda w, h: None, priority=5)
            ui.set_shared_state(dict(SHARED))
            ui.render(now=1.0, force=True)
        self.assertEqual(ui.state["tiles"][0]["id"], "display-password")
        self.assertIn("PASSWORDS: Cafe: latte", ui.page_lines("tools"))
        self.assertEqual(recorded["width"], 480)
        self.assertEqual(recorded["height"], 320)
        self.assertEqual(recorded["top"], 0)
        self.assertGreater(recorded["bottom"], 0)
        self.assertIn("a2c_brain", recorded["renderer_names"])

        def broken(*args, **kwargs):
            raise RuntimeError("boom")

        fake_broken = types.SimpleNamespace(render_tiles=broken, tiles_to_lines=tiles_to_lines)
        with mock.patch.dict(sys.modules, {"loki_tiles": fake_broken}):
            ui2 = self._tools_ui(dict(SHARED))
        lines2 = ui2.page_lines("tools")
        self.assertTrue(lines2[0].startswith("TOOLS"))
        self.assertIn("PASSWORDS: Cafe: latte", lines2)
        self.assertIn("MEMTEMP: no temp yet", lines2)

    def test_host_ip_text_prefers_system_and_falls_back_to_local_probe(self):
        self.assertEqual(host_ip_text({"system": {"ip": "10.1.2.3"}}), "10.1.2.3")
        self.assertEqual(
            host_ip_text({"system": {"ips": ["10.1.2.3", "10.1.2.4"]}}),
            "10.1.2.3 +1",
        )
        self.assertEqual(
            host_ip_text({"system": {"ip": "10.1.2.3", "ips": ["10.1.2.3"]}}),
            "10.1.2.3",
        )
        with mock.patch("loki_ui.local_ips", return_value=[]):
            self.assertEqual(host_ip_text({}), "no ip")
        with mock.patch("loki_ui.local_ips", return_value=["192.168.0.9"]):
            self.assertEqual(host_ip_text({}), "192.168.0.9")
        self.assertIsInstance(local_ips(), list)

    def test_reward_terms_reads_dict_list_and_flat_breakdowns(self):
        self.assertEqual(
            _reward_terms({"reward_breakdown": {"terms": {"cracks": 3.0, "pet": 0.5}, "total": 3.5}}),
            [("cracks", 3.0), ("pet", 0.5)],
        )
        self.assertEqual(
            _reward_terms({"breakdown": [
                {"name": "cracks", "points": 3},
                {"term": "pet", "value": 0.5},
            ]}),
            [("cracks", 3.0), ("pet", 0.5)],
        )
        self.assertEqual(_reward_terms({"terms": {"cracks": 1.25}}), [("cracks", 1.25)])
        self.assertEqual(_reward_terms({"last_reward": 1.0}), [])
        self.assertEqual(_reward_terms(None), [])


KRAWL_MAP = {
    "enabled": True,
    "online": True,
    "error": "",
    "entries": [
        {
            "ip": "1.2.3.4", "city": "Berlin", "country": "DE",
            "lat": 52.52, "lon": 13.4, "requests": 5, "age": 12,
            "category": "attacker", "local": False,
        },
        {
            "ip": "5.6.7.8", "city": "Tokyo", "country": "JP",
            "lat": 35.68, "lon": 139.69, "requests": 40, "age": 125,
            "category": "bad_crawler", "local": False, "pulse": 0.4,
        },
    ],
}


class KrawlPageTests(unittest.TestCase):
    def _krawl_ui(self, shared, width=480, height=320):
        display, ui = _make_ui(
            width=width, height=height, scene="theme", pages=["krawl"], start_page="krawl"
        )
        ui.set_shared_state(shared)
        ui.render(now=1.0, force=True)
        return display, ui

    def test_krawl_page_draws_world_map_markers_and_entry_lines(self):
        from dragon.attacker_map import project

        shared = dict(SHARED, krawl_map=KRAWL_MAP)
        display, ui = self._krawl_ui(shared)
        lines = ui.page_lines("krawl")
        self.assertEqual(lines[0], "KRAWL  online · 1 hits · 2 creds · 2 on map")
        self.assertIn("1.2.3.4 Berlin DE 5req 12s", lines)
        self.assertIn("5.6.7.8 Tokyo JP 40req 2m", lines)
        frame = display.frames[-1]
        map_pixels = {
            frame.getpixel((x, y))
            for x in range(4, 260)
            for y in range(15, 290)
        }
        self.assertIn((34, 35, 39), map_pixels)  # basemap ocean
        self.assertIn((63, 63, 65), map_pixels)  # basemap land
        # The Berlin attacker lands as a red HIT dot at the projected pixel.
        map_w = max(80, int((480 - 10) * 0.56))
        content_top = 3 + 12
        content_h = max(16, (320 - 4) - content_top)  # single page: no page strip
        px, py = project(52.52, 13.4, map_w, content_h)
        self.assertEqual(frame.getpixel((4 + int(px), content_top + int(py))), (255, 92, 82))

    def test_krawl_page_status_messages_for_offline_disabled_and_errors(self):
        offline_krawl = dict(SHARED["krawl_honeypot"], online=False)
        offline = dict(
            SHARED,
            krawl_honeypot=offline_krawl,
            krawl_map={"enabled": True, "online": False, "error": "", "entries": []},
        )
        _, ui = self._krawl_ui(offline)
        text = "\n".join(ui.page_lines("krawl"))
        self.assertIn("KRAWL  offline", text)
        self.assertIn("krawl offline — waiting for attacker hits", text)

        disabled = dict(
            SHARED,
            krawl_map={"enabled": False, "online": False, "entries": []},
        )
        _, ui = self._krawl_ui(disabled)
        self.assertIn("krawl map off", "\n".join(ui.page_lines("krawl")))

        errored = dict(
            SHARED,
            krawl_map={
                "enabled": True, "online": True,
                "error": "Krawl is unreachable", "entries": [],
            },
        )
        _, ui = self._krawl_ui(errored)
        self.assertIn("Krawl is unreachable", "\n".join(ui.page_lines("krawl")))

        # Without krawl_map at all the page still renders its header.
        _, ui = self._krawl_ui(dict(SHARED))
        lines = ui.page_lines("krawl")
        self.assertTrue(lines[0].startswith("KRAWL"))
        self.assertIn("krawl map off", "\n".join(lines))

    def test_krawl_page_caps_long_entry_lists_with_more_count(self):
        entries = [
            {
                "ip": f"10.0.0.{i}", "city": "Nowhere", "country": "XX",
                "lat": 0.0, "lon": 0.0, "requests": i, "age": i,
                "category": "attacker",
            }
            for i in range(40)
        ]
        shared = dict(
            SHARED,
            krawl_map={"enabled": True, "online": True, "error": "", "entries": entries},
        )
        _, ui = self._krawl_ui(shared)
        lines = ui.page_lines("krawl")
        self.assertTrue(lines[-1].startswith("+"), lines[-1])
        self.assertIn("more attackers", lines[-1])
        self.assertLess(len(lines), 40)

    def test_krawl_page_small_screen_falls_back_to_list_page(self):
        shared = dict(SHARED, krawl_map=KRAWL_MAP)
        display, ui = self._krawl_ui(shared, width=200, height=100)
        lines = ui.page_lines("krawl")
        self.assertTrue(lines[0].startswith("KRAWL"))
        self.assertIn("1.2.3.4 Berlin DE 5req 12s", "\n".join(lines))


class FlipperOverlayTests(unittest.TestCase):
    """Tools-page Flipper controls: FLIPPER tile -> overlay -> SCAN..SYNC buttons."""

    class _Display:
        def __init__(self):
            self.frames = []
            self.fb = object()
            self.available = True

        def draw_frame(self, image):
            self.frames.append(image)
            return True

        def close(self):
            pass

    def _setup(self, shared=None, start="tools"):
        display = self._Display()
        cfg = {
            "plugins": {
                "display": {
                    "scene": "theme",
                    "pages": ["scene", "brain", "tools", "krawl"],
                    "start_page": start,
                }
            }
        }
        ui = LokiUI(display, config=cfg, width=480, height=320)
        self.shared = shared if shared is not None else {
            "plugins": [{"name": "flipper", "status": "active"}],
            "flipper": {
                "enabled": True,
                "connected": True,
                "transport": "usb",
                "battery": 87,
                "events": 12,
                "last_event": "NFC read",
            },
            "flipper_events": ["boot", "nfc read"],
        }
        ui.set_shared_state(self.shared)
        ui.render(now=1.0, force=True)
        return display, ui

    def _tile(self, ui, tile_id="flipper"):
        return [tile for tile in ui.state["tiles"] if tile["id"] == tile_id][0]

    @staticmethod
    def _center(rect):
        return ((rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0)

    def _open(self, ui):
        tile = self._tile(ui)
        result = ui.tap_at(tile["x"] + tile["w"] / 2.0, tile["y"] + tile["h"] / 2.0)
        ui.render(now=2.0, force=True)
        return result

    def test_flipper_tile_opens_controls_overlay_and_publishes_state(self):
        display, ui = self._setup()
        tile = self._tile(ui)
        self.assertEqual(tile["title"], "FLIPPER")
        self.assertEqual(tile["tag"], "RUN")
        self.assertTrue(any("FLIPPER: USB connected · 87% 12 ev · NFC read" in line for line in ui.page_lines("tools")))
        self.assertIn("flipper", ui.state)
        self.assertIn("last_flipper_action", ui.state)
        self.assertIsNone(ui.state["last_flipper_action"])
        self.assertFalse(ui.state["flipper"]["open"])
        self.assertEqual(
            [item["id"] for item in ui.state["flipper"]["actions"]],
            ["scan", "subghz", "nfc", "ir", "rfid", "feed", "play", "sync"],
        )
        self.assertEqual(ui.state["flipper"]["buttons"], {})

        self.assertEqual(self._open(ui), "flipper:open")
        state = ui.state["flipper"]
        self.assertTrue(state["open"])
        self.assertEqual(ui.state["page"], "tools")
        self.assertTrue(state["connected"])
        self.assertEqual(state["transport"], "usb")
        self.assertEqual(state["battery"], "87%")
        self.assertEqual(state["events"], 12)
        self.assertEqual(state["last_event"], "NFC read")
        self.assertEqual(state["events_list"], ["boot", "nfc read"])
        self.assertEqual(state["tag"], "RUN")
        self.assertEqual(
            sorted(state["buttons"]),
            ["close", "feed", "ir", "nfc", "play", "rfid", "scan", "subghz", "sync"],
        )
        for rect in state["buttons"].values():
            self.assertGreaterEqual(rect[0], 0)
            self.assertGreaterEqual(rect[1], 0)
            self.assertLessEqual(rect[2], 480)
            self.assertLessEqual(rect[3], 320)
        json.dumps(state)
        # the tiles grid is still published; the overlay paints over the page
        self.assertTrue(ui.state["tiles"])
        frame = display.frames[-1]
        self.assertEqual(frame.getpixel((2, 2)), (8, 12, 22))
        # a bare tap inside keeps the overlay open; the strip arrow leaves
        self.assertEqual(ui.tap_at(240, 150), "flipper")
        self.assertTrue(ui.state["flipper"]["open"])
        self.assertEqual(ui.tap_at(6, 320 - 8), "brain")
        self.assertEqual(ui.state["page"], "brain")
        self.assertFalse(ui.state["flipper"]["open"])
        ui.render(now=3.0, force=True)
        self.assertEqual(ui.state["flipper"]["buttons"], {})

    def test_every_flipper_button_calls_the_hook_with_source_screen(self):
        calls = []

        def hook(action, source="api", payload=None):
            calls.append({"action": action, "source": source, "payload": payload})
            return {"ok": True, "message": "%s ok" % action}

        shared = {
            "plugins": [{"name": "flipper", "status": "active"}],
            "flipper": {"connected": True, "transport": "usb", "battery": 87, "events": 12, "last_event": "NFC read"},
            "flipper_action": hook,
        }
        _, ui = self._setup(shared)
        self.assertEqual(self._open(ui), "flipper:open")
        for action in ("scan", "subghz", "nfc", "ir", "rfid", "feed", "play", "sync"):
            rect = ui.state["flipper"]["buttons"][action]
            result = ui.tap_at(*self._center(rect))
            self.assertEqual(result, "flipper:%s" % action)
            last = ui.state["last_flipper_action"]
            self.assertEqual(last["action"], action)
            self.assertTrue(last["ok"])
            self.assertEqual(last["message"], "%s ok" % action)
            self.assertFalse(last["queued"])
            self.assertEqual(ui.state["flipper"]["flipper_action"], last)
            ui.render(now=2.0, force=True)
        self.assertEqual([entry["action"] for entry in calls],
                         ["scan", "subghz", "nfc", "ir", "rfid", "feed", "play", "sync"])
        self.assertTrue(all(entry["source"] == "screen" for entry in calls))
        self.assertTrue(all(entry["payload"] is None for entry in calls))

        # a single-argument hook still works and string replies become messages
        ui.set_shared_state({"flipper": {"connected": True}, "flipper_action": lambda action: action + " one"})
        self.assertEqual(ui.press_flipper_action("scan"), "flipper:scan")
        self.assertEqual(ui.state["last_flipper_action"]["message"], "scan one")
        self.assertTrue(ui.state["last_flipper_action"]["ok"])

        # a hook that takes payload positionally receives an empty payload dict
        seen = []
        def payload_hook(action, payload, source="api"):
            seen.append((action, payload, source))
            return {"ok": True}

        ui.set_shared_state({"flipper": {}, "flipper_action": payload_hook})
        self.assertEqual(ui.press_flipper_action("sync"), "flipper:sync")
        self.assertEqual(seen, [("sync", {}, "screen")])

    def test_buttons_queue_when_the_hook_is_missing_and_empty_shared_state_is_safe(self):
        shared = {"plugins": [{"name": "flipper", "status": "active"}], "flipper": {"transport": "mock", "battery": 50}}
        _, ui = self._setup(shared)
        self.assertEqual(self._open(ui), "flipper:open")
        self.assertEqual(ui.state["flipper"]["tag"], "FB")
        rect = ui.state["flipper"]["buttons"]["nfc"]
        self.assertEqual(ui.tap_at(*self._center(rect)), "flipper:nfc")
        queue = shared["flipper_queue"]
        self.assertEqual(len(queue), 1)
        self.assertEqual(queue[0]["action"], "nfc")
        self.assertEqual(queue[0]["source"], "screen")
        self.assertIsInstance(queue[0]["ts"], float)
        last = ui.state["last_flipper_action"]
        self.assertTrue(last["queued"])
        self.assertTrue(last["ok"])
        self.assertEqual(last["message"], "NFC queued")
        self.assertEqual(ui.state["flipper"]["message"], "NFC queued")

        # no shared state at all: controls still open, report OPT and queue taps
        empty = {}
        display, ui = self._setup(empty)
        ui.set_page("tools")
        self.assertEqual(ui.open_flipper(), "flipper:open")
        ui.render(now=2.0, force=True)
        self.assertEqual(ui.state["flipper"]["tag"], "OPT")
        self.assertEqual(ui.state["flipper"]["line"], "not reporting")
        self.assertEqual(ui.state["flipper"]["event_line"], "tap for controls")
        self.assertEqual(ui.tap_at(*self._center(ui.state["flipper"]["buttons"]["feed"])), "flipper:feed")
        self.assertEqual(empty["flipper_queue"][0]["action"], "feed")
        self.assertEqual(empty["flipper_queue"][0]["source"], "screen")
        self.assertIsNone(ui.press_flipper_action("bogus"))
        self.assertEqual(ui.press_flipper_action("close"), "flipper:close")
        self.assertFalse(ui.state["flipper"]["open"])
        self.assertTrue(display.frames)

    def test_flipper_overlay_keeps_badusb_overlay_and_page_arrows_working(self):
        shared = {
            "plugins": [{"name": "flipper", "status": "active"}, {"name": "badusb", "status": "active"}],
            "flipper": {"connected": True, "transport": "usb", "battery": 87, "events": 1, "last_event": "scan"},
            "badusb": {
                "enabled": True, "armed": False, "armed_until": None, "arm_remaining": 0.0,
                "backend": "simulation", "running": False, "current": None, "queue": [],
                "queue_len": 0, "queue_active": False, "max_queue": 16, "total_payloads": 1,
                "payloads": [{"id": "hello", "name": "Hello", "category": "demo"}],
                "categories": [{"name": "demo", "count": 1}],
            },
        }
        _, ui = self._setup(shared)
        badusb_tile = self._tile(ui, "badusb")
        self.assertEqual(ui.tap_at(badusb_tile["x"] + badusb_tile["w"] / 2.0, badusb_tile["y"] + badusb_tile["h"] / 2.0), "badusb:open")
        ui.render(now=2.0, force=True)
        self.assertTrue(ui.state["badusb"]["open"])
        self.assertFalse(ui.state["flipper"]["open"])
        # only one overlay can be open: opening the Flipper closes BadUSB
        self.assertEqual(ui.open_flipper(), "flipper:open")
        ui.render(now=3.0, force=True)
        self.assertTrue(ui.state["flipper"]["open"])
        self.assertFalse(ui.state["badusb"]["open"])
        # the flipper overlay eats bare taps and keeps the page strip arrows
        self.assertEqual(ui.tap_at(240, 150), "flipper")
        self.assertEqual(ui.tap_at(480 - 6, 320 - 8), "krawl")
        ui.render(now=4.0, force=True)
        self.assertFalse(ui.state["flipper"]["open"])

    def test_flipper_overlay_renders_mock_disabled_and_hook_errors(self):
        shared = {"flipper": {"transport": "mock", "battery": 42, "event_count": 2, "last_event": "subghz"}}
        display, ui = self._setup(shared)
        self.assertEqual(self._open(ui), "flipper:open")
        self.assertTrue(display.frames[-1])
        state = ui.state["flipper"]
        self.assertEqual(state["tag"], "FB")
        self.assertEqual(state["line"], "mock · standby · 42%")
        self.assertEqual(state["event_line"], "2 ev · subghz")

        def boom(action, source="api"):
            raise RuntimeError("flipper down")

        ui.set_shared_state({"flipper": {"connected": True}, "flipper_action": boom})
        self.assertEqual(ui.press_flipper_action("scan"), "flipper:scan:error")
        last = ui.state["last_flipper_action"]
        self.assertFalse(last["ok"])
        self.assertEqual(last["message"], "SCAN failed")
        self.assertFalse(last["queued"])
        ui.render(now=5.0, force=True)
        self.assertTrue(ui.state["flipper"]["buttons"])

        disabled = {"flipper": {"enabled": False}}
        display, ui = self._setup(disabled)
        self.assertEqual(self._tile(ui)["tag"], "OPT")
        self.assertEqual(ui.state["flipper"]["tag"], "OPT")
        self.assertEqual(ui.state["flipper"]["line"], "disabled in config")

    def test_flipper_snapshot_accepts_status_and_online_aliases(self):
        from loki_ui import flipper_snapshot

        view = flipper_snapshot({"flipper": {"status": "connected", "transport": "serial", "battery": "77%"}})
        self.assertEqual((view["tag"], view["connected"]), ("RUN", True))
        self.assertEqual(view["line"], "serial connected · 77%")
        view = flipper_snapshot({"flipper": {"online": True, "transport": "usb"}})
        self.assertEqual((view["tag"], view["connected"]), ("RUN", True))
        view = flipper_snapshot({"flipper": {"online": False, "transport": "usb"}})
        self.assertEqual((view["tag"], view["connected"]), ("FB", False))
        view = flipper_snapshot({"flipper": {"connected": True, "status": "disconnected"}})
        self.assertEqual((view["tag"], view["connected"]), ("FB", False))
        self.assertEqual(flipper_snapshot(None)["tag"], "OPT")
        self.assertEqual(flipper_snapshot({"flipper": 5})["tag"], "OPT")


class FlipperRealPluginTests(unittest.TestCase):
    """FLIPPER tile + overlay driven by the real plugins/flipper.py bridge."""

    _CFG = {
        "plugins": {
            "display": {
                "scene": "theme",
                "pages": ["scene", "brain", "tools", "krawl"],
                "start_page": "tools",
            }
        }
    }

    class _Display:
        def __init__(self):
            self.frames = []
            self.fb = object()
            self.available = True

        def draw_frame(self, image):
            self.frames.append(image)
            return True

        def close(self):
            pass

    @staticmethod
    def _wait_until(predicate, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if predicate():
                    return True
            except Exception:
                pass
            time.sleep(0.02)
        return False

    def _boot(self):
        from plugins.flipper import FlipperPlugin

        display = self._Display()
        ui = LokiUI(display, config=self._CFG, width=480, height=320)
        root = {}
        plugin = FlipperPlugin({"mock": True, "poll_interval": 0.02})
        ctx = types.SimpleNamespace(shared_state=root, config={}, ui=ui, display=display, web_ui=None)
        plugin.on_start(ctx)
        self.addCleanup(plugin.on_stop)
        self.assertTrue(self._wait_until(lambda: plugin.snapshot().get("connected") is True))
        plugin.on_tick(root)
        plugin.on_tick(root)
        ui.set_shared_state(root)
        ui.render(now=1.0, force=True)
        return display, ui, plugin, root

    @staticmethod
    def _tile(ui):
        return [tile for tile in ui.state["tiles"] if tile["id"] == "flipper"][0]

    @staticmethod
    def _center(rect):
        return ((rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0)

    def test_real_plugin_mock_drives_tile_overlay_and_screen_action(self):
        display, ui, plugin, root = self._boot()
        tile = self._tile(ui)
        # Mock transport is a live simulated link: FB (standby) with the real snapshot fields.
        self.assertEqual((tile["title"], tile["tag"]), ("FLIPPER", "FB"))
        self.assertEqual(tile["lines"][0], "mock \u00b7 standby \u00b7 87%")
        self.assertEqual(tile["lines"][1], "0 ev \u00b7 idle")
        self.assertIn("FLIPPER: mock \u00b7 standby \u00b7 87% 0 ev \u00b7 idle", ui.page_lines("tools"))

        # Tap the tile: controls overlay with the 8 actions + X.
        result = ui.tap_at(tile["x"] + tile["w"] / 2.0, tile["y"] + tile["h"] / 2.0)
        self.assertEqual(result, "flipper:open")
        ui.render(now=1.1, force=True)
        self.assertTrue(ui.state["flipper"]["open"])
        self.assertEqual(
            [item["id"] for item in ui.state["flipper"]["actions"]],
            ["scan", "subghz", "nfc", "ir", "rfid", "feed", "play", "sync"],
        )
        self.assertIn("close", ui.state["flipper"]["buttons"])

        # SCAN through the real hook: the bridge records source="screen".
        result = ui.tap_at(*self._center(ui.state["flipper"]["buttons"]["scan"]))
        self.assertEqual(result, "flipper:scan")
        last = plugin.snapshot()["last_action"]
        self.assertEqual((last["action"], last["source"], last["ok"]), ("scan", "screen", True))
        self.assertEqual(ui.state["last_flipper_action"]["action"], "scan")
        self.assertTrue(ui.state["last_flipper_action"]["ok"])
        self.assertEqual(ui.state["flipper"]["message"], last["message"])

        # A device event updates the tile's count and last-event text.
        plugin.handle_line("LOKI|EVENT|nfc|uid=04A1B2|kind=mifare")
        plugin.on_tick(root)
        ui.set_shared_state(root)
        ui.render(now=1.2, force=True)
        count = root["flipper"]["events_count"]
        self.assertGreaterEqual(count, 1)
        tile = self._tile(ui)
        self.assertEqual(tile["lines"][1], "%d ev \u00b7 nfc" % count)

    def test_real_plugin_snapshot_flips_run_for_usb_fb_offline_and_opt_disabled(self):
        display, ui, plugin, root = self._boot()
        plugin.on_stop()  # quiesce the bridge thread; the snapshot fields are driven directly

        plugin.mock = False
        plugin._connected = True
        plugin._transport_kind = "usb"
        plugin._battery = 87
        plugin._state = "idle"
        plugin._events_count = 12
        plugin._last_event = {"type": "nfc", "ts": time.time(), "seq": 12, "payload": {}, "data": [], "raw": ""}
        plugin._publish(None, root)
        ui.set_shared_state(root)
        ui.render(now=2.0, force=True)
        tile = self._tile(ui)
        self.assertEqual((tile["title"], tile["tag"]), ("FLIPPER", "RUN"))
        self.assertEqual(tile["lines"], ["USB connected \u00b7 87%", "12 ev \u00b7 nfc"])

        # Offline: FB standby, no crash on the error/state fields of the real snapshot.
        plugin._connected = False
        plugin._state = "offline"
        plugin._error = "cannot open COM3"
        plugin._battery = None
        plugin._events_count = 0
        plugin._last_event = None
        plugin._publish(None, root)
        ui.set_shared_state(root)
        ui.render(now=2.1, force=True)
        tile = self._tile(ui)
        self.assertEqual(tile["tag"], "FB")
        self.assertEqual(tile["lines"], ["USB standby", "0 ev \u00b7 idle"])

        # Disabled in config: OPT.
        plugin.enabled = False
        plugin._publish(None, root)
        ui.set_shared_state(root)
        ui.render(now=2.2, force=True)
        tile = self._tile(ui)
        self.assertEqual((tile["tag"], tile["lines"][0]), ("OPT", "disabled in config"))


class ReadmeKeyTests(unittest.TestCase):
    def test_readme_lists_every_display_key_with_default(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        section = readme.split("## Screen compositor", 1)[1].split("## Themes", 1)[0]
        for key in (
            "scene", "rotate_seconds", "pages", "start_page", "touch_swipe",
            "touch_device", "dock", "status_bar", "fps", "width", "height",
            "window", "framebuffer_path", "pixel_format",
        ):
            self.assertIn("`" + key + "`", section, key)
        for needle in (
            "| `scene` | `\"theme\"` |",
            "| `rotate_seconds` | `0` |",
            "| `start_page` | `\"scene\"` |",
            "| `touch_swipe` | `true` |",
            "| `touch_device` | `\"auto\"` |",
            "| `dock` | `true` |",
            "| `status_bar` | `true` |",
        ):
            self.assertIn(needle, section)
        # The pages row documents the four shipped pages (scene/brain/tools/krawl).
        self.assertIn("| `pages` |", section)
        self.assertIn('["scene", "brain", "tools", "krawl"]', section)
        self.assertIn("/api/status[\"ui\"]", section)
        self.assertIn("/api/scene", section)
        self.assertIn("LokiUI.set_scene()", section)
        self.assertIn("shared_state[\"themes\"][\"scenes\"]", section)


if __name__ == "__main__":
    unittest.main()
