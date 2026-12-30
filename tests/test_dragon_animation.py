import random
import tempfile
import types
import unittest
from pathlib import Path

from dragon.animation import DragonAnimator
from dragon.state import DragonState


class _UnicodeTitleState(DragonState):
    @property
    def title(self):
        return "Dragon — Stage"


class DragonAnimatorTests(unittest.TestCase):
    def test_render_returns_rgb_image_and_saves_png(self):
        animator = DragonAnimator({"width": 128, "height": 96, "fps": 5})
        state = DragonState(xp=10, mood=70)

        img = animator.render(state, frame=0)

        self.assertEqual(img.mode, "RGB")
        self.assertEqual(img.size, (128, 96))

        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "preview.png"
            img.save(out)
            self.assertTrue(out.exists())
            self.assertGreater(out.stat().st_size, 0)

    def test_render_tolerates_unicode_title_with_default_font(self):
        animator = DragonAnimator({"width": 96, "height": 64, "fps": 5})
        state = _UnicodeTitleState(xp=0, mood=65)
        img = animator.render(state, frame=0)
        self.assertEqual(img.mode, "RGB")

    def test_all_growth_stages_render_and_frames_animate(self):
        animator = DragonAnimator({"width": 128, "height": 96, "fps": 5})

        for xp in (0, 5, 25, 75):
            with self.subTest(xp=xp):
                state = DragonState(xp=xp)
                first = animator.render(state, frame=4)
                later = animator.render(state, frame=12)

                self.assertEqual(first.size, (128, 96))
                self.assertEqual(first.mode, "RGB")
                self.assertNotEqual(first.tobytes(), later.tobytes())

    def test_transparent_mode_returns_rgba_with_clear_corners(self):
        animator = DragonAnimator({"width": 128, "height": 96, "fps": 5, "transparent": True})
        img = animator.render(DragonState(xp=10, mood=70), frame=0)
        self.assertEqual(img.mode, "RGBA")
        self.assertEqual(img.getpixel((1, 1))[3], 0)
        self.assertGreater(max(px[3] for px in img.getdata()), 0)



class DragonBackgroundTests(unittest.TestCase):
    def test_three_backgrounds_render_distinct_480x320_frames(self):
        state = DragonState(xp=10, mood=70)
        rendered = {}
        for name in ("digital_rain", "circuit_board", "starfield"):
            animator = DragonAnimator({"width": 480, "height": 320, "background": name})
            image = animator.render(state, frame=6)
            later = animator.render(state, frame=18)
            self.assertEqual(animator.background_name, name)
            self.assertEqual(image.mode, "RGB")
            self.assertEqual(image.size, (480, 320))
            self.assertNotEqual(image.tobytes(), later.tobytes())
            rendered[name] = image.tobytes()

        self.assertNotEqual(rendered["digital_rain"], rendered["circuit_board"])
        self.assertNotEqual(rendered["digital_rain"], rendered["starfield"])
        self.assertNotEqual(rendered["circuit_board"], rendered["starfield"])

    def test_unknown_background_falls_back_to_digital_rain(self):
        state = DragonState(xp=10, mood=70)
        fallback = DragonAnimator({"width": 480, "height": 320, "background": "not-a-theme"})
        default = DragonAnimator({"width": 480, "height": 320, "background": "digital_rain"})
        self.assertEqual(fallback.background_name, "digital_rain")
        self.assertEqual(
            fallback.render(state, frame=4).tobytes(),
            default.render(state, frame=4).tobytes(),
        )

    def test_display_background_loads_from_config(self):
        import tomllib
        from plugins.loki_animation import LokiAnimationPlugin

        config_path = Path(__file__).resolve().parents[1] / "config.toml"
        with config_path.open("rb") as handle:
            config = tomllib.load(handle)
        self.assertEqual(config["display"]["background"], "digital_rain")

        plugin = LokiAnimationPlugin(
            {
                "plugin": {"enabled": True},
                "dragon": {**config.get("dragon", {}), "persist": False},
                "display": {"background": "starfield"},
            }
        )
        plugin.on_start(None)
        try:
            self.assertIsNotNone(plugin._animator)
            self.assertEqual(plugin._animator.background_name, "starfield")
        finally:
            plugin.on_stop()

        plugin = LokiAnimationPlugin(
            {
                "plugin": {"enabled": True},
                "dragon": {**config.get("dragon", {}), "persist": False},
                "display": {"background": "mystery"},
            }
        )
        plugin.on_start(None)
        try:
            self.assertEqual(plugin._animator.background_name, "digital_rain")
        finally:
            plugin.on_stop()


class DragonTimeOfDayTests(unittest.TestCase):
    def test_clock_hour_mapping(self):
        from dragon.animation import background_for_hour

        self.assertEqual(background_for_hour(7), "morning")
        self.assertEqual(background_for_hour(5), "morning")
        self.assertEqual(background_for_hour(10), "morning")
        self.assertEqual(background_for_hour(13), "noon")
        self.assertEqual(background_for_hour(11), "noon")
        self.assertEqual(background_for_hour(18), "noon")
        self.assertEqual(background_for_hour(22), "night")
        self.assertEqual(background_for_hour(2), "night")
        self.assertEqual(background_for_hour(19), "night")
        self.assertEqual(background_for_hour(4), "night")

    def test_time_of_day_frames_are_distinct_at_480x320(self):
        state = DragonState(xp=10, mood=70)
        rendered = {}
        for name in ("morning", "noon", "night"):
            animator = DragonAnimator(
                {"width": 480, "height": 320, "background": name, "time_based_background": False}
            )
            image = animator.render(state, frame=6)
            self.assertEqual(animator.background_name, name)
            self.assertEqual(image.size, (480, 320))
            self.assertEqual(image.mode, "RGB")
            rendered[name] = image.tobytes()
        self.assertNotEqual(rendered["morning"], rendered["noon"])
        self.assertNotEqual(rendered["morning"], rendered["night"])
        self.assertNotEqual(rendered["noon"], rendered["night"])

    def test_time_based_background_uses_clock_hour(self):
        state = DragonState(xp=10, mood=70)
        expected = {}
        for name in ("morning", "noon", "night"):
            expected[name] = DragonAnimator(
                {"width": 480, "height": 320, "background": name}
            ).render(state, frame=6).tobytes()

        for hour, name in ((7, "morning"), (13, "noon"), (22, "night"), (2, "night")):
            with self.subTest(hour=hour):
                animator = DragonAnimator(
                    {
                        "width": 480,
                        "height": 320,
                        "background": "digital_rain",
                        "time_based_background": True,
                        "clock": lambda hour=hour: hour,
                    }
                )
                self.assertEqual(animator._active_background(), name)
                self.assertEqual(animator.render(state, frame=6).tobytes(), expected[name])

    def test_manual_background_used_when_time_based_disabled(self):
        state = DragonState(xp=10, mood=70)
        for name in ("digital_rain", "circuit_board", "starfield"):
            with self.subTest(name=name):
                manual = DragonAnimator(
                    {
                        "width": 480,
                        "height": 320,
                        "background": name,
                        "time_based_background": False,
                        "clock": lambda: 7,
                    }
                )
                baseline = DragonAnimator({"width": 480, "height": 320, "background": name})
                self.assertEqual(manual._active_background(), name)
                self.assertEqual(
                    manual.render(state, frame=6).tobytes(),
                    baseline.render(state, frame=6).tobytes(),
                )

    def test_time_based_background_loads_from_display_config(self):
        import tomllib
        from plugins.loki_animation import LokiAnimationPlugin

        config_path = Path(__file__).resolve().parents[1] / "config.toml"
        with config_path.open("rb") as handle:
            config = tomllib.load(handle)
        self.assertEqual(config["display"]["background"], "digital_rain")
        self.assertTrue(config["display"]["time_based_background"])

        plugin = LokiAnimationPlugin(
            {
                "plugin": {"enabled": True},
                "dragon": {**config.get("dragon", {}), "persist": False},
                "display": {
                    "background": "circuit_board",
                    "time_based_background": True,
                },
            }
        )
        plugin.on_start(None)
        try:
            self.assertTrue(plugin._animator.time_based_background)
            self.assertEqual(plugin._animator.background_name, "circuit_board")
        finally:
            plugin.on_stop()


class DragonBlinkTests(unittest.TestCase):
    def test_blink_enabled_changes_blink_cadence_frames(self):
        state = DragonState(xp=10, mood=70)
        self.assertNotEqual(state.stage, "egg")
        self.assertNotEqual(state.mood_name, "sleepy")
        blinking = DragonAnimator(
            {"width": 480, "height": 320, "blink_enabled": True, "time_based_background": False}
        )
        open_eyes = DragonAnimator(
            {"width": 480, "height": 320, "blink_enabled": False, "time_based_background": False}
        )
        starts = blinking.blink_starts_through(400)
        self.assertGreaterEqual(len(starts), 2)
        for start in starts[:3]:
            for frame in (start, start + 1, start + 2):
                with self.subTest(frame=frame):
                    self.assertNotEqual(
                        blinking.render(state, frame=frame).tobytes(),
                        open_eyes.render(state, frame=frame).tobytes(),
                    )
            self.assertEqual(
                blinking.render(state, frame=start + 3).tobytes(),
                open_eyes.render(state, frame=start + 3).tobytes(),
            )

    def test_blink_disabled_keeps_awake_eyes_open_on_blink_ticks(self):
        state = DragonState(xp=10, mood=70)
        disabled = DragonAnimator(
            {"width": 480, "height": 320, "blink_enabled": False, "time_based_background": False}
        )
        enabled = DragonAnimator(
            {
                "width": 480,
                "height": 320,
                "blink_enabled": True,
                "time_based_background": False,
                "rng": random.Random(7),
            }
        )
        start = enabled.blink_starts_through(200)[0]
        for frame in (start, start + 1, start + 2):
            with self.subTest(frame=frame):
                self.assertNotEqual(
                    disabled.render(state, frame=frame).tobytes(),
                    enabled.render(state, frame=frame).tobytes(),
                )
        self.assertEqual(
            disabled.render(state, frame=start + 3).tobytes(),
            enabled.render(state, frame=start + 3).tobytes(),
        )

    def test_blink_intervals_are_random_between_eight_and_ten_seconds(self):
        animator = DragonAnimator(
            {
                "width": 480,
                "height": 320,
                "fps": 10,
                "blink_enabled": True,
                "rng": random.Random(11),
            }
        )
        starts = animator.blink_starts_through(4000)
        self.assertGreaterEqual(len(starts), 8)
        self.assertGreaterEqual(starts[0], 80)
        self.assertLessEqual(starts[0], 100)
        intervals = [later - earlier for earlier, later in zip(starts, starts[1:])]
        for interval in intervals:
            self.assertGreaterEqual(interval, 80)
            self.assertLessEqual(interval, 100)
        self.assertGreater(len(set(intervals)), 1)

        state = DragonState(xp=10, mood=70)
        open_eyes = DragonAnimator(
            {"width": 480, "height": 320, "blink_enabled": False, "time_based_background": False}
        )
        enabled = DragonAnimator(
            {
                "width": 480,
                "height": 320,
                "fps": 10,
                "blink_enabled": True,
                "time_based_background": False,
                "rng": random.Random(11),
            }
        )
        for start in starts[:4]:
            self.assertNotEqual(
                enabled.render(state, frame=start).tobytes(),
                open_eyes.render(state, frame=start).tobytes(),
            )
            self.assertEqual(
                enabled.render(state, frame=start + 3).tobytes(),
                open_eyes.render(state, frame=start + 3).tobytes(),
            )

    def test_sleepy_eyes_stay_closed_when_blinking_disabled(self):
        sleepy = DragonState(xp=10, mood=40)
        self.assertEqual(sleepy.mood_name, "sleepy")
        enabled = DragonAnimator(
            {"width": 480, "height": 320, "blink_enabled": True, "time_based_background": False}
        )
        disabled = DragonAnimator(
            {"width": 480, "height": 320, "blink_enabled": False, "time_based_background": False}
        )
        self.assertEqual(
            enabled.render(sleepy, frame=12).tobytes(),
            disabled.render(sleepy, frame=12).tobytes(),
        )

    def test_plugin_passes_blink_enabled_from_display(self):
        import tomllib
        from plugins.loki_animation import LokiAnimationPlugin

        config_path = Path(__file__).resolve().parents[1] / "config.toml"
        with config_path.open("rb") as handle:
            config = tomllib.load(handle)
        self.assertTrue(config["display"]["blink_enabled"])

        plugin = LokiAnimationPlugin(
            {
                "plugin": {"enabled": True},
                "dragon": {**config.get("dragon", {}), "persist": False},
                "display": {"blink_enabled": False},
            }
        )
        plugin.on_start(None)
        try:
            self.assertIsNotNone(plugin._animator)
            self.assertFalse(plugin._animator.blink_enabled)
        finally:
            plugin.on_stop()

        plugin = LokiAnimationPlugin(
            {
                "plugin": {"enabled": True},
                "dragon": {**config.get("dragon", {}), "persist": False},
                "display": {"blink_enabled": True},
            }
        )
        plugin.on_start(None)
        try:
            self.assertTrue(plugin._animator.blink_enabled)
        finally:
            plugin.on_stop()

class DragonOverlayDockTests(unittest.TestCase):
    def _plugin(self, **cfg):
        from plugins.loki_animation import LokiAnimationPlugin

        return LokiAnimationPlugin(
            {
                "plugin": {"enabled": True, **cfg},
                "dragon": {"enabled": True, "persist": False},
                "display": {"background": "digital_rain"},
            }
        )

    def test_overlay_is_skipped_when_shared_dock_is_present(self):
        names = []

        class _DockUi:
            def register_renderer(self, name, fn, priority=50):
                names.append(name)

            def unregister_renderer(self, name):
                names.remove(name)

            def set_chip(self, name, text, color=None):
                pass

        plugin = self._plugin()
        plugin.on_start(types.SimpleNamespace(ui=_DockUi(), display=None))
        try:
            self.assertFalse(plugin._animator.plugin_overlay)
            self.assertIn("loki_animation", names)
        finally:
            plugin.on_stop()

    def test_overlay_stays_without_dock_or_when_pinned_in_config(self):
        class _PlainUi:
            def register_renderer(self, name, fn, priority=50):
                pass

            def unregister_renderer(self, name):
                pass

        plugin = self._plugin()
        plugin.on_start(types.SimpleNamespace(ui=_PlainUi(), display=None))
        try:
            self.assertTrue(plugin._animator.plugin_overlay)
        finally:
            plugin.on_stop()

        class _DockUi(_PlainUi):
            def set_chip(self, name, text, color=None):
                pass

        plugin = self._plugin(plugin_overlay=True)
        plugin.on_start(types.SimpleNamespace(ui=_DockUi(), display=None))
        try:
            self.assertTrue(plugin._animator.plugin_overlay)
        finally:
            plugin.on_stop()


if __name__ == "__main__":
    unittest.main()
