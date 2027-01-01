import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from display import LokiDisplay, init_display


class _FakeImage:
    def __init__(self, size, color):
        self.size = size
        self._color = color
        self._pixels = [color for _ in range(size[0] * size[1])]

    def convert(self, mode):
        assert mode == "RGB"
        return self

    def resize(self, size, resample=None):
        return _FakeImage(size, self._color)

    def getpixel(self, position):
        return self._color

    def tobytes(self):
        return bytes([self._color[0], self._color[1], self._color[2]] * (self.size[0] * self.size[1]))


class _FakeConfig:
    def __init__(self, payload):
        self._payload = payload

    def display(self):
        return self._payload


class TestDisplay(unittest.TestCase):
    def test_init_display_falls_back_to_noop_when_framebuffer_missing(self):
        display = init_display(
            _FakeConfig(
                {"width": 64, "height": 48, "pixel_format": "RGB", "framebuffer_path": "/tmp/loki-display-does-not-exist"}
            )
        )
        self.assertIsNone(display.fb)
        self.assertIsNone(display._buffer)
        self.assertFalse(display.draw_frame(_FakeImage((64, 48), (255, 0, 0))))

    def test_draw_frame_writes_to_regular_file(self):
        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            path = tmp.name

        display = None
        try:
            display = LokiDisplay(width=2, height=2, pixel_format="RGB", framebuffer_path=path)
            img = _FakeImage((2, 2), (0, 255, 0))
            self.assertTrue(display.draw_frame(img))
            data = Path(path).read_bytes()
            self.assertGreater(len(data), 0)
        finally:
            display.close()
            Path(path).unlink(missing_ok=True)

    def test_missing_framebuffer_with_window_uses_window_preview(self):
        display = LokiDisplay(
            width=4,
            height=4,
            pixel_format="RGB565",
            framebuffer_path="/tmp/loki-display-does-not-exist",
            window=True,
        )
        try:
            self.assertIsNone(display.fb)
            self.assertTrue(display.available)
            drawn = []
            display._draw_window = lambda image: (drawn.append(image), True)[1]
            img = _FakeImage((4, 4), (0, 255, 0))
            self.assertTrue(display.draw_frame(img))
            self.assertEqual(drawn, [img])
        finally:
            display.close()

    def test_window_preview_only_draws_from_the_main_thread(self):
        # The boot splash / plugin render threads share the display with the
        # main loop; Tk is not thread-safe, so a worker-thread draw must be
        # dropped instead of racing the main thread's Tk calls.
        import threading

        display = LokiDisplay(
            width=4,
            height=4,
            pixel_format="RGB565",
            framebuffer_path="/tmp/loki-display-does-not-exist",
            window=True,
        )
        try:
            drawn = []
            display._draw_window = lambda image: (drawn.append(image), True)[1]
            img = _FakeImage((4, 4), (0, 255, 0))
            result = {}
            worker = threading.Thread(
                target=lambda: result.setdefault("ok", display.draw_frame(img)),
                name="loki-boot-splash",
            )
            worker.start()
            worker.join(5)
            self.assertIs(result.get("ok"), False)
            self.assertEqual(drawn, [])
            self.assertFalse(display._window_failed)
            # The main thread still paints normally afterwards.
            self.assertTrue(display.draw_frame(img))
            self.assertEqual(drawn, [img])
        finally:
            display.close()

    def test_window_preview_skips_regular_file_framebuffer(self):
        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            path = tmp.name
        try:
            display = LokiDisplay(width=4, height=4, framebuffer_path=path, window=True)
            self.assertIsNone(display.fb)
            self.assertTrue(display.available)
        finally:
            display.close()
            Path(path).unlink(missing_ok=True)

    def test_missing_framebuffer_without_window_stays_unavailable(self):
        display = LokiDisplay(
            width=4,
            height=4,
            framebuffer_path="/tmp/loki-display-does-not-exist",
        )
        self.assertIsNone(display.fb)
        self.assertFalse(display.available)


class TestFramebufferFallback(unittest.TestCase):
    def _open_only(self, allowed):
        real_open = os.open

        def fake_open(path, flags, *args, **kwargs):
            if str(path) in allowed:
                return real_open(allowed[str(path)], flags)
            if str(path).startswith("/dev/fb"):
                raise FileNotFoundError(path)
            return real_open(path, flags, *args, **kwargs)

        return fake_open

    def test_missing_fb1_falls_back_to_fb0(self):
        with tempfile.TemporaryDirectory() as directory:
            fb0 = Path(directory) / "fb0"
            fb0.write_bytes(b"")
            opener = self._open_only({"/dev/fb0": str(fb0)})
            with mock.patch("display.os.open", side_effect=opener):
                display = LokiDisplay(width=2, height=2, pixel_format="RGB", framebuffer_path="/dev/fb1")
            try:
                self.assertIsNotNone(display.fb)
                self.assertEqual(display.framebuffer_path, "/dev/fb0")
            finally:
                display.close()

    def test_auto_framebuffer_path_opens_fb0(self):
        with tempfile.TemporaryDirectory() as directory:
            fb0 = Path(directory) / "fb0"
            fb0.write_bytes(b"")
            opener = self._open_only({"/dev/fb0": str(fb0)})
            with mock.patch("display.os.open", side_effect=opener):
                display = init_display({"width": 2, "height": 2, "pixel_format": "RGB", "framebuffer_path": "auto"})
            try:
                self.assertIsNotNone(display.fb)
                self.assertEqual(display.framebuffer_path, "/dev/fb0")
            finally:
                display.close()

    def test_loki_framebuffer_env_is_tried_first_for_auto(self):
        with tempfile.TemporaryDirectory() as directory:
            custom = Path(directory) / "custom-fb"
            custom.write_bytes(b"")
            fb0 = Path(directory) / "fb0"
            fb0.write_bytes(b"")
            opener = self._open_only({"/dev/fb-custom": str(custom), "/dev/fb0": str(fb0)})
            with (
                mock.patch.dict(os.environ, {"LOKI_FRAMEBUFFER": "/dev/fb-custom"}),
                mock.patch("display.os.open", side_effect=opener),
            ):
                display = LokiDisplay(width=2, height=2, pixel_format="RGB", framebuffer_path="auto")
            try:
                self.assertEqual(display.framebuffer_path, "/dev/fb-custom")
            finally:
                display.close()


class TestHardwareFramebuffer(unittest.TestCase):
    def _sysfs(self, root, name, virtual_size, bits, stride=None):
        fb_dir = Path(root) / name
        fb_dir.mkdir(parents=True)
        (fb_dir / "virtual_size").write_text(virtual_size + "\n")
        (fb_dir / "bits_per_pixel").write_text(str(bits) + "\n")
        if stride is not None:
            (fb_dir / "stride").write_text(str(stride) + "\n")

    def test_32bit_bgra_output_and_portrait_rotation(self):
        with tempfile.TemporaryDirectory() as directory:
            fb_file = Path(directory) / "fb0-device"
            fb_file.write_bytes(b"")
            sysfs = Path(directory) / "sysfs"
            self._sysfs(sysfs, "fb0", "2,4", 32)
            real_open = os.open

            def fake_open(path, flags, *args, **kwargs):
                if str(path) == "/dev/fb0":
                    return real_open(fb_file, flags)
                if str(path).startswith("/dev/fb"):
                    raise FileNotFoundError(path)
                return real_open(path, flags, *args, **kwargs)

            image = Image.new("RGB", (4, 2), (0, 0, 0))
            image.putpixel((0, 0), (255, 0, 0))
            image.putpixel((3, 0), (0, 255, 0))
            image.putpixel((0, 1), (0, 0, 255))
            image.putpixel((3, 1), (255, 255, 0))

            with (
                mock.patch("display.SYSFS_GRAPHICS", sysfs),
                mock.patch("display.os.open", side_effect=fake_open),
            ):
                display = LokiDisplay(width=4, height=2, pixel_format="RGB565", framebuffer_path="/dev/fb0")
                try:
                    self.assertEqual((display.width, display.height), (2, 4))
                    self.assertEqual(display.pixel_format, "BGRA")
                    self.assertEqual(display._bytes_per_pixel, 4)
                    self.assertTrue(display.draw_frame(image))
                finally:
                    display.close()

            data = fb_file.read_bytes()
            self.assertEqual(len(data), 2 * 4 * 4)
            pixels = [tuple(data[i : i + 4]) for i in range(0, len(data), 4)]
            # Pillow rotate(90) is counter-clockwise, so the landscape top-left
            # red pixel lands at the bottom-left of the portrait framebuffer.
            self.assertEqual(pixels[0], (0, 255, 0, 255))
            self.assertEqual(pixels[1], (0, 255, 255, 255))
            self.assertEqual(pixels[6], (0, 0, 255, 255))
            self.assertEqual(pixels[7], (255, 0, 0, 255))

    def test_stride_pads_each_scanline(self):
        with tempfile.TemporaryDirectory() as directory:
            fb_file = Path(directory) / "fb0-device"
            fb_file.write_bytes(b"")
            sysfs = Path(directory) / "sysfs"
            self._sysfs(sysfs, "fb0", "2,2", 32, stride=12)
            real_open = os.open

            def fake_open(path, flags, *args, **kwargs):
                if str(path) == "/dev/fb0":
                    return real_open(fb_file, flags)
                if str(path).startswith("/dev/fb"):
                    raise FileNotFoundError(path)
                return real_open(path, flags, *args, **kwargs)

            image = Image.new("RGB", (2, 2), (10, 20, 30))
            with (
                mock.patch("display.SYSFS_GRAPHICS", sysfs),
                mock.patch("display.os.open", side_effect=fake_open),
            ):
                display = LokiDisplay(framebuffer_path="/dev/fb0")
                try:
                    self.assertEqual(display.stride, 12)
                    self.assertTrue(display.draw_frame(image))
                finally:
                    display.close()

            data = fb_file.read_bytes()
            self.assertEqual(len(data), 24)
            row = bytes([30, 20, 10, 255, 30, 20, 10, 255, 0, 0, 0, 0])
            self.assertEqual(data, row + row)

    def test_regular_file_keeps_configured_size_and_format(self):
        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            path = tmp.name
        display = None
        try:
            display = LokiDisplay(width=3, height=2, pixel_format="RGB", framebuffer_path=path)
            self.assertEqual((display.width, display.height), (3, 2))
            self.assertEqual(display.pixel_format, "RGB")
            self.assertEqual(display.framebuffer_path, path)
        finally:
            if display is not None:
                display.close()
            Path(path).unlink(missing_ok=True)

    def test_rgb565_packing_is_byte_exact(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fb"
            path.write_bytes(b"")
            colours = [
                (0, 0, 0), (255, 255, 255), (255, 0, 0), (0, 255, 0),
                (0, 0, 255), (12, 34, 56), (123, 231, 77), (250, 3, 129),
            ]
            image = Image.new("RGB", (len(colours), 1))
            for x, colour in enumerate(colours):
                image.putpixel((x, 0), colour)
            display = LokiDisplay(width=len(colours), height=1, pixel_format="RGB565", framebuffer_path=str(path))
            try:
                self.assertTrue(display.draw_frame(image))
            finally:
                display.close()
            expected = bytearray()
            for r, g, b in colours:
                value = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
                expected += bytes((value & 0xFF, value >> 8))
            self.assertEqual(path.read_bytes(), bytes(expected))


if __name__ == "__main__":
    unittest.main()
