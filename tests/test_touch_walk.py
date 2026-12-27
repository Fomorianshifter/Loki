import struct
import tempfile
import unittest
from pathlib import Path

from dragon.animation import DragonAnimator
from dragon.state import DragonState
from dragon.touch import (
    ABS_PRESSURE,
    BTN_TOUCH,
    EV_ABS,
    EV_KEY,
    EVENT_SIZE,
    TapDetector,
    find_touch_device,
    parse_events,
)


def pack_event(etype, code, value):
    return struct.pack("llHHi", 0, 0, etype, code, value)


class TouchParsingTests(unittest.TestCase):
    def test_press_counts_once_until_release(self):
        detector = TapDetector()
        press = parse_events(pack_event(EV_KEY, BTN_TOUCH, 1))
        release = parse_events(pack_event(EV_KEY, BTN_TOUCH, 0))
        self.assertEqual(detector.feed(press), 1)
        self.assertEqual(detector.feed(press), 0)
        self.assertEqual(detector.feed(release), 0)
        self.assertEqual(detector.feed(press), 1)

    def test_pressure_events_count_as_taps(self):
        detector = TapDetector()
        data = pack_event(EV_ABS, ABS_PRESSURE, 120) + pack_event(EV_ABS, ABS_PRESSURE, 0)
        events = parse_events(data)
        self.assertEqual(len(data), EVENT_SIZE * 2)
        self.assertEqual(detector.feed(events), 1)

    def test_missing_touch_device_returns_none(self):
        self.assertIsNone(find_touch_device("/dev/input/does-not-exist-loki"))


class TickleTests(unittest.TestCase):
    def _plugin(self):
        from plugins.loki_animation import LokiAnimationPlugin

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        state_path = Path(directory.name) / "dragon.json"
        plugin = LokiAnimationPlugin(
            {
                "plugin": {"enabled": True},
                "dragon": {"enabled": True, "persist": True, "state_path": str(state_path)},
                "display": {"touch_enabled": False},
            }
        )
        plugin.on_start(None)
        self.addCleanup(plugin.on_stop)
        return plugin

    def test_tickle_awards_play_xp_then_respects_cooldown(self):
        plugin = self._plugin()
        before = plugin.state["xp"]
        self.assertEqual(plugin.on_tap(now=100.0), "tickle")
        after = plugin.state["xp"]
        self.assertGreater(after, before)
        self.assertEqual(plugin.on_tap(now=101.0), "cooldown")
        self.assertEqual(plugin.state["xp"], after)
        self.assertEqual(plugin._animator.current_reaction()[0], "tickle")

    def test_over_touch_starts_tantrum_without_extra_xp(self):
        plugin = self._plugin()
        results = [plugin.on_tap(now=200.0 + index * 0.2) for index in range(6)]
        self.assertEqual(results[-1], "tantrum")
        xp = plugin.state["xp"]
        self.assertEqual(plugin.on_tap(now=201.5), "tantrum")
        self.assertEqual(plugin.state["xp"], xp)
        self.assertEqual(plugin._animator.current_reaction()[0], "tantrum")

    def test_disabled_touch_does_not_start_reader(self):
        plugin = self._plugin()
        self.assertIsNone(plugin._touch)


class WalkAndOverlayTests(unittest.TestCase):
    def test_walk_changes_position_and_uses_both_directions(self):
        animator = DragonAnimator({"width": 480, "height": 320, "walk_enabled": True})
        positions = []
        directions = set()
        swings = set()
        squashes = set()
        for frame in range(0, 400):
            pose = animator._walk_pose(frame, "adult")
            positions.append(pose["dx"])
            directions.add(pose["facing"])
            if pose["walking"]:
                swings.add(round(pose["swing"], 2))
                squashes.add(pose["squash"])
        self.assertGreater(max(positions) - min(positions), 40)
        self.assertEqual(directions, {-1, 1})
        self.assertGreater(len(swings), 4)
        self.assertIn(0, squashes)
        self.assertTrue(any(value > 0 for value in squashes))

    def test_same_frame_renders_identically(self):
        animator = DragonAnimator({"width": 480, "height": 320})
        state = DragonState(xp=77)
        first = animator.render(state, 24).tobytes()
        second = animator.render(state, 24).tobytes()
        self.assertEqual(first, second)

    def test_plugin_overlay_draws_screen_size(self):
        animator = DragonAnimator({"width": 480, "height": 320, "background": "digital_rain"})
        plain = DragonAnimator({"width": 480, "height": 320, "background": "digital_rain", "plugin_overlay": False})
        animator.set_plugin_lines(["Plugins: loki_animation"])
        animator.screen_size = (320, 480)
        state = DragonState(xp=77)
        self.assertNotEqual(animator.render(state, 2).tobytes(), plain.render(state, 2).tobytes())

    def test_tickle_reaction_adds_sparkles(self):
        animator = DragonAnimator({"width": 480, "height": 320, "plugin_overlay": False})
        state = DragonState(xp=77)
        before = animator.render(state, 5).tobytes()
        animator.start_reaction("tickle", 2.0)
        after = animator.render(state, 5).tobytes()
        self.assertNotEqual(before, after)

    def test_overlay_keeps_full_plugin_names_and_visible_size(self):
        from PIL import Image, ImageDraw

        animator = DragonAnimator({"width": 480, "height": 320, "background": "digital_rain"})
        animator.set_plugin_lines([
            "Plugins: krawl, honeypot, loki_animation",
            "display-password: not loaded",
        ])
        animator.screen_size = (320, 480)
        self.assertIn("loki_animation", animator._plugin_lines[0])
        draw = ImageDraw.Draw(Image.new("RGB", (480, 320)))
        lines = animator._plugin_overlay_lines(draw, 186)
        joined = " ".join(lines)
        self.assertEqual(lines[0], "Screen 480x320")
        self.assertNotIn("320x480", joined)
        self.assertIn("loki_animation", joined)
        self.assertIn("display-password: not loaded", joined)
        for line in lines:
            self.assertLessEqual(animator._text_width(draw, line), 186)
