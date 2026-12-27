import tempfile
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

if __name__ == "__main__":
    unittest.main()
