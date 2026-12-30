"""Tests for the LokiUI scene switch, touch page layer and TFT status pages."""

import json
import tempfile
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
    LokiUI,
    TouchGesture,
    capture_counts,
    classify_engine,
    count_text,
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
        {"name": "ai_brain", "status": "active"},
        {"name": "krawl_honeypot", "status": "active"},
        {"name": "themes", "status": "active"},
        {"name": "display-password", "status": "active"},
        {"name": "loki_animation", "status": "active"},
    ],
    "capture_engines": {
        "engines": {
            "bettercap": {"status": "running", "pid": 123, "summary": "WiFi recon"},
            "hcxdumptool": {"status": "missing", "install": "apt install hcxdumptool"},
            "kismet": {"status": "ok"},
            "wifite": {"status": "missing", "install": "pip install wifite"},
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
    "ai_brain": {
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
    "themes": {"active": "rick_and_morty", "label": "Rick And Morty"},
    "loki_animation": {
        "stage": "adult",
        "level": 3,
        "scared": False,
        "alert": "",
        "mood": "happy",
    },
}


class SceneSwitchTests(unittest.TestCase):
    def test_stock_config_shows_theme_alone_by_default(self):
        config = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
        display_cfg = config["plugins"]["display"]
        self.assertEqual(display_cfg["scene"], "theme")
        self.assertEqual(display_cfg["rotate_seconds"], 0)
        self.assertEqual(display_cfg["pages"], ["scene", "stats", "tools"])
        self.assertEqual(display_cfg["start_page"], "scene")
        self.assertIs(display_cfg["touch_swipe"], True)
        self.assertIs(display_cfg["dock"], True)
        self.assertIs(display_cfg["status_bar"], True)
        self.assertIs(config["plugins"]["loki_animation"]["enabled"], True)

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
        ui.set_chip("theme", "THEME rick_and_morty", color=(255, 0, 0))

        expected = [(0.0, "scene"), (10.0, "stats"), (20.0, "tools"), (30.0, "scene")]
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
        self.assertEqual(ui.pages, ["scene", "stats", "tools"])
        self.assertEqual(ui.current_page(), "scene")
        self.assertEqual(ui.state["start_page"], "scene")

        _, stats = _make_ui(start_page="stats")
        self.assertEqual(stats.current_page(), "stats")
        self.assertEqual(stats.state["page"], "stats")
        self.assertEqual(stats.state["start_page"], "stats")

        _, indexed = _make_ui(start_page=2)
        self.assertEqual(indexed.current_page(), "tools")

        _, unknown = _make_ui(start_page="bogus", pages=["scene", "tools", "bogus"])
        self.assertEqual(unknown.pages, ["scene", "tools"])
        self.assertEqual(unknown.current_page(), "scene")

        _, stringy = _make_ui(pages="tools, scene")
        self.assertEqual(stringy.pages, ["tools", "scene"])

        _, empty = _make_ui(pages=[])
        self.assertEqual(empty.pages, ["scene", "stats", "tools"])

    def test_swipe_and_tap_advance_pages(self):
        _, ui = _make_ui()
        self.assertTrue(ui.touch_swipe)
        self.assertEqual(ui.swipe("left"), "stats")
        self.assertEqual(ui.swipe("left"), "tools")
        self.assertEqual(ui.swipe("left"), "scene")
        self.assertEqual(ui.swipe("right"), "tools")
        self.assertEqual(ui.tap(), "scene")
        self.assertEqual(ui.tap(), "stats")
        self.assertIsNone(ui.swipe("diagonal"))
        self.assertEqual(ui.current_page(), "stats")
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
        self.assertEqual(gesture.feed(tap), [("tap",)])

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
        self.assertEqual(gesture.feed(vertical), [("tap",)])

        pressure_tap = events((EV_ABS, ABS_PRESSURE, 10), (EV_ABS, ABS_PRESSURE, 0))
        self.assertEqual(gesture.feed(pressure_tap), [("tap",)])

        # Two gestures in one read are both reported in order.
        combined = tap + swipe_left
        self.assertEqual(gesture.feed(combined), [("tap",), ("swipe", "left")])

    def test_state_exposes_page_scene_and_renderer(self):
        display, ui = _make_ui(scene="dragon")
        ui.register_renderer("loki_animation", _dragon_renderer(), priority=10)
        ui.set_shared_state(SHARED)
        ui.render(now=1.0, force=True)
        state = ui.state
        self.assertEqual(state["scene"], "dragon")
        self.assertEqual(state["active_scene"], "dragon")
        self.assertEqual(state["page"], "scene")
        self.assertEqual(state["pages"], ["scene", "stats", "tools"])
        self.assertEqual(state["start_page"], "scene")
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

        ui.tap()  # -> stats
        ui.render(now=2.0, force=True)
        stats_text = "\n".join(ui.page_lines("stats"))
        self.assertIn("STATS", stats_text)
        self.assertIn("AI RUN", stats_text)
        self.assertIn("KRAWL RUN", stats_text)
        self.assertIn("CHIPS", stats_text)
        self.assertIn("bettercap", stats_text)

        ui.tap()  # -> tools
        ui.render(now=3.0, force=True)
        tools_text = "\n".join(ui.page_lines("tools"))
        for engine in (
            "bettercap", "hcxdumptool", "kismet", "wifite", "airgeddon",
            "marauder", "gps", "hcxtools", "hashcat", "wpa_sec",
            "onlinehashcrack", "webgpsmap", "wigle",
        ):
            self.assertIn(engine, tools_text)
        for plugin in ("capture_engines", "ai_brain", "krawl_honeypot", "themes", "display-password", "loki_animation"):
            self.assertIn(plugin, tools_text)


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
            "bettercap", "hcxdumptool", "kismet", "wifite", "airgeddon",
            "marauder", "gps", "hcxtools", "hashcat", "wpa_sec",
            "onlinehashcrack", "webgpsmap", "wigle",
        ):
            self.assertIn(engine, joined)
        for plugin in ("capture_engines", "ai_brain", "krawl_honeypot", "themes", "display-password", "loki_animation"):
            self.assertIn(plugin, joined)

        rows = {}
        for line in lines[1:]:
            parts = line.split()
            self.assertIn(parts[0], ("RUN", "FB", "OPT", "HW"))
            self.assertGreaterEqual(len(parts), 3, line)
            rows[parts[1]] = (parts[0], line)

        self.assertEqual(rows["bettercap"][0], "RUN")
        self.assertEqual(rows["hcxdumptool"][0], "FB")
        self.assertIn("apt install hcxdumptool", rows["hcxdumptool"][1])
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
                    "hcxdumptool": {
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
            rows[parts[1]] = (parts[0], " ".join(parts[2:]))
        self.assertEqual(rows["bettercap"], ("RUN", "pid 42"))
        self.assertEqual(rows["hcxdumptool"][0], "FB")
        self.assertIn("python stand-in capturing", rows["hcxdumptool"][1])
        self.assertIn("bash tools/install_capture_engines.sh", rows["hcxdumptool"][1])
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

    def test_stats_page_summarises_engines_ai_krawl_and_chips(self):
        shared = dict(SHARED)
        _, ui = _make_ui(width=480, height=320, scene="theme", pages=["stats"], start_page="stats")
        ui.set_shared_state(shared)
        ui.set_chip("theme", "THEME rick_and_morty")
        ui.set_chip("ai", "AI L scan 64%")
        ui.render(now=1.0, force=True)
        text = "\n".join(ui.page_lines("stats"))
        self.assertIn("STATS", text)
        self.assertIn("CAP 5 run 4 fb 3 opt 1 hw", text)
        self.assertIn("bettercap", text)
        self.assertIn("CRACK Cafe: latte", text)
        self.assertIn("AI RUN scan 64%", text)
        self.assertIn("KRAWL RUN online", text)
        self.assertIn("CHIPS", text)
        self.assertIn("THEME rick_and_morty", text)
        self.assertIn("AI L scan 64%", text)
        self.assertNotIn("missing", text.lower())
        self.assertNotIn("unconfigured", text.lower())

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
        ui.set_chip("theme", "THEME rick_and_morty", color=(255, 0, 0))
        for page in ("scene", "stats", "tools"):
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
            "| `pages` | `[\"scene\", \"stats\", \"tools\"]` |",
            "| `start_page` | `\"scene\"` |",
            "| `touch_swipe` | `true` |",
            "| `touch_device` | `\"auto\"` |",
            "| `dock` | `true` |",
            "| `status_bar` | `true` |",
        ):
            self.assertIn(needle, section)
        self.assertIn("/api/status[\"ui\"]", section)
        self.assertIn("/api/scene", section)
        self.assertIn("LokiUI.set_scene()", section)
        self.assertIn("shared_state[\"themes\"][\"scenes\"]", section)


if __name__ == "__main__":
    unittest.main()
