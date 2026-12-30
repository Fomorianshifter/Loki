"""Tests for the shared LokiUI screen compositor and pwnagotchi shims."""

import unittest

from PIL import Image

from loki_ui import BLACK, LokiUI, Text, Widget, fonts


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


class LokiUITests(unittest.TestCase):
    def test_highest_priority_renderer_owns_frame(self):
        display = _FakeDisplay()
        ui = LokiUI(display, width=64, height=48, fps=100)
        ui.register_renderer(
            "low", lambda w, h: Image.new("RGB", (w, h), (255, 0, 0)), priority=5
        )
        ui.register_renderer(
            "high", lambda w, h: Image.new("RGB", (w, h), (0, 0, 255)), priority=50
        )

        self.assertTrue(ui.render(now=1.0, force=True))
        self.assertEqual(display.frames[-1].getpixel((0, 0)), (0, 0, 255))

    def test_renderer_returning_none_or_raising_falls_through(self):
        display = _FakeDisplay()
        ui = LokiUI(display, width=16, height=16, fps=100)

        def broken(_w, _h):
            raise RuntimeError("boom")

        ui.register_renderer("top", broken, priority=90)
        ui.register_renderer("none", lambda w, h: None, priority=50)
        ui.register_renderer(
            "base", lambda w, h: Image.new("RGB", (w, h), (0, 255, 0)), priority=10
        )

        self.assertTrue(ui.render(now=1.0, force=True))
        self.assertEqual(display.frames[-1].getpixel((0, 0)), (0, 255, 0))
        self.assertIsNone(ui.last_error)

    def test_widget_elements_are_drawn_on_top_and_can_be_removed(self):
        display = _FakeDisplay()
        ui = LokiUI(display, width=32, height=32, fps=100)
        ui.register_renderer(
            "base", lambda w, h: Image.new("RGB", (w, h), (0, 0, 0)), priority=1
        )
        drawn = []

        class _Box(Widget):
            def draw(self, canvas, drawer):
                drawn.append(canvas.size)
                drawer.rectangle((2, 2, 7, 7), fill=(255, 255, 0))

        ui.add_element("box", _Box(BLACK))
        self.assertTrue(ui.render(now=1.0, force=True))
        self.assertEqual(drawn, [(32, 32)])
        self.assertEqual(display.frames[-1].getpixel((4, 4)), (255, 255, 0))

        ui.remove_element("box")
        self.assertTrue(ui.render(now=2.0, force=True))
        self.assertEqual(display.frames[-1].getpixel((4, 4)), (0, 0, 0))

    def test_set_updates_text_element_value_and_get_reads_it(self):
        display = _FakeDisplay()
        ui = LokiUI(display, width=48, height=32, fps=100)
        element = Text(color=BLACK, value="", position=(2, 2), font=fonts.Small)
        ui.add_element("line", element)

        ui.set("line", "SSID: pw (69)")
        self.assertEqual(element.value, "SSID: pw (69)")
        self.assertEqual(ui.get("line"), "SSID: pw (69)")
        self.assertIn("line", ui.state["elements"])
        self.assertEqual(ui.state["values"]["line"], "SSID: pw (69)")

    def test_status_bar_is_drawn_at_the_bottom(self):
        display = _FakeDisplay()
        ui = LokiUI(display, width=64, height=48, fps=100)
        ui.set_status("CAP 3 run/13")
        self.assertTrue(ui.render(now=1.0, force=True))
        frame = display.frames[-1]
        self.assertEqual(frame.getpixel((1, 47)), (20, 26, 40))
        self.assertEqual(ui.state["status"], "CAP 3 run/13")

    def test_throttles_frames_unless_forced(self):
        display = _FakeDisplay()
        ui = LokiUI(display, width=8, height=8, fps=10)
        self.assertTrue(ui.render(now=10.0))
        self.assertFalse(ui.render(now=10.01))
        self.assertTrue(ui.render(now=10.01, force=True))
        self.assertTrue(ui.render(now=10.2))
        self.assertEqual(len(display.frames), 3)
        self.assertEqual(ui.state["rendered"], 3)

    def test_update_forwarded_to_render(self):
        display = _FakeDisplay()
        ui = LokiUI(display, width=8, height=8, fps=100)
        self.assertTrue(ui.update(force=True))
        self.assertEqual(len(display.frames), 1)

    def test_odd_sized_and_invalid_renderer_outputs_are_handled(self):
        display = _FakeDisplay()
        ui = LokiUI(display, width=20, height=10, fps=100)
        ui.register_renderer("text-only", lambda w, h: "not an image", priority=90)
        ui.register_renderer(
            "small", lambda w, h: Image.new("RGB", (5, 5), (10, 20, 30)), priority=10
        )
        self.assertTrue(ui.render(now=1.0, force=True))
        self.assertEqual(display.frames[-1].size, (20, 10))
        self.assertEqual(display.frames[-1].getpixel((19, 0)), (10, 20, 30))

    def test_missing_display_is_safe_noop_and_close_propagates(self):
        ui = LokiUI(None, width=8, height=8)
        ui.register_renderer(
            "base", lambda w, h: Image.new("RGB", (w, h), (1, 2, 3)), priority=1
        )
        self.assertFalse(ui.render(now=1.0, force=True))
        ui.close()

        display = _FakeDisplay()
        ui = LokiUI(display, width=8, height=8)
        ui.close()
        self.assertTrue(display.closed)

    def test_background_under_transparent_renderer_and_frame_png(self):
        display = _FakeDisplay()
        ui = LokiUI(display, width=16, height=16, fps=100)
        ui.set_background(lambda w, h: Image.new("RGB", (w, h), (10, 20, 30)))
        overlay = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
        overlay.putpixel((0, 0), (250, 0, 0, 255))
        ui.register_renderer("dragon", lambda w, h: overlay, priority=10)

        self.assertTrue(ui.render(now=1.0, force=True))
        frame = display.frames[-1]
        self.assertEqual(frame.getpixel((0, 0)), (250, 0, 0))
        self.assertEqual(frame.getpixel((5, 5)), (10, 20, 30))
        self.assertTrue(ui.state["background"])
        png = ui.frame_png()
        self.assertTrue(png.startswith(b"\x89PNG"))

    def test_opaque_renderer_replaces_background_and_clear_restores_black(self):
        display = _FakeDisplay()
        ui = LokiUI(display, width=16, height=16, fps=100)
        ui.set_background(lambda w, h: Image.new("RGB", (w, h), (10, 20, 30)))
        ui.register_renderer("solid", lambda w, h: Image.new("RGB", (w, h), (0, 255, 0)), priority=10)

        ui.render(now=1.0, force=True)
        self.assertEqual(display.frames[-1].getpixel((0, 0)), (0, 255, 0))
        ui.unregister_renderer("solid")
        ui.set_background(None)
        ui.render(now=2.0, force=True)
        self.assertEqual(display.frames[-1].getpixel((0, 0)), (0, 0, 0))
        self.assertFalse(ui.state["background"])

    def test_frame_png_is_none_before_first_render(self):
        ui = LokiUI(_FakeDisplay(), width=8, height=8)
        self.assertIsNone(ui.frame_png())

    def test_width_height_and_fps_come_from_display_config(self):
        ui = LokiUI(
            _FakeDisplay(),
            config={
                "ui": {"fps": 0.0, "display": {"width": 320, "height": 240}},
                "plugins": {"display": {"fps": 15}},
            },
        )
        self.assertEqual((ui.width, ui.height), (320, 240))
        self.assertEqual(ui.fps, 15)


class LokiUIChipAndRotationTests(unittest.TestCase):
    @staticmethod
    def _black_ui(width=200, height=80, base=True, **display_cfg):
        display = _FakeDisplay()
        config = {"plugins": {"display": display_cfg}} if display_cfg else None
        ui = LokiUI(display, config=config, width=width, height=height, fps=100)
        if base:
            ui.register_renderer(
                "base", lambda w, h: Image.new("RGB", (w, h), (0, 0, 0)), priority=1
            )
        return display, ui

    @staticmethod
    def _pixels(frame, color):
        width, height = frame.size
        found = []
        for y in range(height):
            for x in range(width):
                if frame.getpixel((x, y)) == color:
                    found.append((x, y))
        return found

    def test_chips_stack_in_top_right_and_never_touch_each_other(self):
        display, ui = self._black_ui()
        ui.set_chip("first", "AAA", color=(255, 0, 0))
        ui.set_chip("second", "BBBB", color=(0, 255, 0))
        self.assertTrue(ui.render(now=1.0, force=True))
        frame = display.frames[-1]

        boxes = self._pixels(frame, (10, 16, 28))
        self.assertTrue(boxes)
        # Right-aligned column past the midpoint, so a top-left HUD is clear.
        self.assertGreaterEqual(min(x for x, _ in boxes), frame.size[0] // 2 - 4)
        self.assertLessEqual(max(x for x, _ in boxes), frame.size[0] - 4)
        rows = sorted({y for _, y in boxes})
        # Two 14px-tall chip boxes starting at y=4, separated by a 2px gap.
        self.assertEqual(rows, list(range(4, 19)) + list(range(20, 35)))

    def test_long_chip_text_is_truncated_to_the_right_half(self):
        display, ui = self._black_ui()
        ui.set_chip("long", "CAPTURE ENGINES 0/13 run 9 missing very long text", color=(255, 255, 0))
        self.assertTrue(ui.render(now=1.0, force=True))
        frame = display.frames[-1]
        bg = self._pixels(frame, (10, 16, 28))
        self.assertTrue(bg)
        self.assertGreaterEqual(min(x for x, _ in bg), frame.size[0] // 2 - 4)
        self.assertLessEqual(max(x for x, _ in bg), frame.size[0] - 4)

    def test_empty_text_removes_chip_and_state_lists_chips(self):
        display, ui = self._black_ui()
        ui.set_chip("alpha", "one")
        ui.set_chip("beta", "two")
        self.assertEqual(ui.get_chip("alpha"), "one")
        self.assertEqual(ui.state["chips"], {"alpha": "one", "beta": "two"})
        ui.set_chip("alpha", "")
        self.assertNotIn("alpha", ui.state["chips"])
        ui.remove_chip("beta")
        self.assertEqual(ui.state["chips"], {})
        self.assertTrue(ui.render(now=1.0, force=True))
        self.assertEqual(self._pixels(display.frames[-1], (10, 16, 28)), [])

    def test_dock_can_be_disabled_from_display_config(self):
        display, ui = self._black_ui(dock=False)
        ui.set_chip("alpha", "one", color=(255, 0, 0))
        self.assertTrue(ui.render(now=1.0, force=True))
        self.assertEqual(self._pixels(display.frames[-1], (255, 0, 0)), [])
        self.assertFalse(ui.state["dock"])

    def test_rotate_seconds_cycles_renderers_and_off_by_default(self):
        display, ui = self._black_ui(width=16, height=16, base=False, rotate_seconds=10)
        ui.register_renderer("low", lambda w, h: Image.new("RGB", (w, h), (255, 0, 0)), priority=5)
        ui.register_renderer("high", lambda w, h: Image.new("RGB", (w, h), (0, 0, 255)), priority=50)
        self.assertEqual(ui.rotate_seconds, 10.0)

        self.assertTrue(ui.render(now=0.0, force=True))
        self.assertEqual(display.frames[-1].getpixel((0, 0)), (0, 0, 255))
        self.assertEqual(ui.state["active_renderer"], "high")
        self.assertTrue(ui.render(now=10.0, force=True))
        self.assertEqual(display.frames[-1].getpixel((0, 0)), (255, 0, 0))
        self.assertEqual(ui.state["active_renderer"], "low")
        self.assertTrue(ui.render(now=20.0, force=True))
        self.assertEqual(display.frames[-1].getpixel((0, 0)), (0, 0, 255))

        static_display, static_ui = self._black_ui(width=16, height=16, base=False)
        static_ui.register_renderer("low", lambda w, h: Image.new("RGB", (w, h), (255, 0, 0)), priority=5)
        static_ui.register_renderer("high", lambda w, h: Image.new("RGB", (w, h), (0, 0, 255)), priority=50)
        static_ui.render(now=0.0, force=True)
        static_ui.render(now=25.0, force=True)
        self.assertEqual(static_display.frames[-1].getpixel((0, 0)), (0, 0, 255))

    def test_rotation_skips_renderers_that_return_none(self):
        display, ui = self._black_ui(width=16, height=16, base=False, rotate_seconds=5)
        ui.register_renderer("dragon", lambda w, h: Image.new("RGB", (w, h), (10, 0, 0)), priority=10)
        ui.register_renderer("empty", lambda w, h: None, priority=50)
        self.assertTrue(ui.render(now=0.0, force=True))
        self.assertEqual(display.frames[-1].getpixel((0, 0)), (10, 0, 0))
        self.assertTrue(ui.render(now=5.0, force=True))
        self.assertEqual(display.frames[-1].getpixel((0, 0)), (10, 0, 0))


if __name__ == "__main__":
    unittest.main()
