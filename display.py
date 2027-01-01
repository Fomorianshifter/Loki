from __future__ import annotations

import os
import re
import stat
import threading
from pathlib import Path
from typing import Any, BinaryIO

try:
    from PIL import Image as PILImage
    from PIL import ImageChops
except ImportError:
    PILImage = None  # type: ignore
    ImageChops = None  # type: ignore

SYSFS_GRAPHICS = Path("/sys/class/graphics")
FALLBACK_FRAMEBUFFERS = ("/dev/fb0", "/dev/fb1")
_FB_DEVICE_RE = re.compile(r"^/dev/fb\d+$")
_FORMAT_BPP = {"RGB565": 2, "RGB": 3, "BGR": 3, "BGRA": 4, "XRGB8888": 4, "RGBA": 4}

# Per-channel lookup tables for the vectorised RGB565 packer.  A pixel is
# (r5 << 11) | (g6 << 5) | b5, stored little-endian as [low, high] bytes.
_RGB565_G_LOW = tuple(((v >> 2) & 0x07) << 5 for v in range(256))
_RGB565_G_HIGH = tuple(v >> 5 for v in range(256))
_RGB565_R_HIGH = tuple((v >> 3) << 3 for v in range(256))
_RGB565_B_LOW = tuple(v >> 3 for v in range(256))


def _is_auto_path(path: Any) -> bool:
    if path is None:
        return True
    text = str(path).strip()
    return text == "" or text.lower() == "auto"


def _read_sysfs(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return None


class LokiDisplay:
    """Write Pillow frames to a framebuffer device when one is available."""

    def __init__(
        self,
        width: int = 480,
        height: int = 320,
        pixel_format: str = "RGB565",
        framebuffer_path: str | None = None,
        window: bool = False,
        ) -> None:
        self.width = max(1, int(width))
        self.height = max(1, int(height))
        self.pixel_format = str(pixel_format or "RGB").upper()
        self.framebuffer_path = framebuffer_path
        self.stride: int | None = None
        self.fb: BinaryIO | None = None
        self._buffer: bytearray | None = None
        self._bytes_per_pixel = _FORMAT_BPP.get(self.pixel_format, 2)
        # Optional on-screen preview window used when no framebuffer exists.
        self._window_requested = bool(window)
        self._window_failed = False
        self._tk_root = None
        self._tk_label = None
        # Shared between the main UI loop and plugin render threads.
        self._lock = threading.RLock()
        self._open_framebuffer()

    def _candidate_paths(self) -> list[str]:
        """Build the ordered list of framebuffer paths to try.

        "auto", empty, or missing paths try LOKI_FRAMEBUFFER first, then
        /dev/fb0 and /dev/fb1. An explicit /dev/fbN path is tried first and
        falls back to the same list when it cannot be opened. Any other
        explicit path (for example a test file) is tried on its own.
        """
        requested = self.framebuffer_path
        env_path = os.environ.get("LOKI_FRAMEBUFFER", "").strip()
        candidates: list[str] = []

        def add(path: str | None) -> None:
            if path and not _is_auto_path(path) and path not in candidates:
                candidates.append(path)

        if _is_auto_path(requested):
            add(env_path)
            for path in FALLBACK_FRAMEBUFFERS:
                add(path)
            return candidates

        requested_text = str(requested).strip()
        add(requested_text)
        if _FB_DEVICE_RE.match(requested_text):
            add(env_path)
            for path in FALLBACK_FRAMEBUFFERS:
                add(path)
        return candidates

    @staticmethod
    def _is_device(path: str) -> bool:
        """True when *path* is a character device such as /dev/fb1."""
        try:
            return stat.S_ISCHR(os.stat(path).st_mode)
        except OSError:
            return False

    def _open_framebuffer(self) -> None:
        for candidate in self._candidate_paths():
            if self._window_requested and not self._is_device(candidate):
                # Regular files (e.g. a stale C:\dev\fb1 on Windows) cannot
                # be displayed; prefer the preview window.
                continue
            try:
                fd = os.open(candidate, os.O_RDWR | getattr(os, "O_CLOEXEC", 0))
            except OSError:
                continue
            self.fb = os.fdopen(fd, "r+b", buffering=0)
            self.framebuffer_path = candidate
            self._apply_hardware_info(candidate)
            self._allocate_buffer()
            return

        self.fb = None
        self._buffer = None

    def _apply_hardware_info(self, path: str) -> None:
        """Adapt size, pixel format, and stride to a real /dev/fbN device.

        Reads /sys/class/graphics/fbN when it exists. Mock or regular-file
        framebuffers have no sysfs entry, so configured values are kept.
        """
        if not _FB_DEVICE_RE.match(str(path)):
            return
        sysfs_dir = SYSFS_GRAPHICS / Path(path).name
        if not sysfs_dir.is_dir():
            return

        virtual_size = _read_sysfs(sysfs_dir / "virtual_size")
        if virtual_size:
            parts = [p.strip() for p in virtual_size.split(",")]
            try:
                fb_width, fb_height = int(parts[0]), int(parts[1])
            except (IndexError, ValueError):
                fb_width = fb_height = 0
            if fb_width > 0 and fb_height > 0:
                self.width = fb_width
                self.height = fb_height

        bits = _read_sysfs(sysfs_dir / "bits_per_pixel")
        try:
            bits_per_pixel = int(bits) if bits else 0
        except ValueError:
            bits_per_pixel = 0
        if bits_per_pixel == 16:
            self.pixel_format = "RGB565"
            self._bytes_per_pixel = 2
        elif bits_per_pixel == 24:
            self.pixel_format = "RGB"
            self._bytes_per_pixel = 3
        elif bits_per_pixel == 32:
            self.pixel_format = "BGRA"
            self._bytes_per_pixel = 4

        stride = _read_sysfs(sysfs_dir / "stride")
        try:
            stride_value = int(stride) if stride else 0
        except ValueError:
            stride_value = 0
        self.stride = stride_value if stride_value > 0 else None

    def _row_stride(self) -> int:
        packed = self.width * self._bytes_per_pixel
        if self.stride is not None and self.stride > packed:
            return self.stride
        return packed

    def _allocate_buffer(self) -> None:
        self._buffer = bytearray(self._row_stride() * self.height)

    @staticmethod
    def _is_image_like(image: Any) -> bool:
        return (
            image is not None
            and hasattr(image, "size")
            and hasattr(image, "convert")
            and hasattr(image, "tobytes")
        )

    def _orient_image(self, img: Any) -> Any:
        """Rotate a landscape frame onto a portrait framebuffer, and vice versa."""
        try:
            img_width, img_height = int(img.size[0]), int(img.size[1])
        except Exception:
            return img
        fb_portrait = self.width < self.height
        fb_landscape = self.width > self.height
        needs_rotation = (fb_portrait and img_width > img_height) or (
            fb_landscape and img_height > img_width
        )
        if not needs_rotation:
            return img
        rotate = getattr(img, "rotate", None)
        if not callable(rotate):
            return img
        try:
            return rotate(90, expand=True)
        except TypeError:
            return rotate(90)

    def _resize_image(self, img: Any, source: Any) -> Any:
        if img.size == (self.width, self.height):
            return img
        if PILImage is not None and isinstance(source, PILImage.Image):
            resample = getattr(getattr(PILImage, "Resampling", None), "LANCZOS", None)
            if resample is None:
                resample = getattr(PILImage, "LANCZOS", None)
            if resample is not None:
                return img.resize((self.width, self.height), resample=resample)
        return img.resize((self.width, self.height))

    def draw_frame(self, image: Any) -> bool:
        """Write *image* to the framebuffer if one is available.

        Returns ``True`` when a frame was written successfully, otherwise ``False``.
        Thread-safe: the main loop and plugin render threads share one display.
        """
        with self._lock:
            return self._draw_frame(image)

    def draw_raw_rgb(self, rgb: Any, width: int | None = None, height: int | None = None) -> bool:
        """Write raw RGB24 pixels (width*height*3 bytes) to the framebuffer.

        Used by the Pillow-free recovery frames (loki_recovery when Pillow is
        not installed for this interpreter) so the panel is never left white.
        """
        with self._lock:
            if self.fb is None or self._buffer is None:
                return False
            try:
                w = max(1, int(width if width is not None else self.width))
                h = max(1, int(height if height is not None else self.height))
            except (TypeError, ValueError):
                return False
            try:
                data = bytes(rgb)
            except (TypeError, ValueError):
                return False
            expected = w * h * 3
            if len(data) < expected:
                data = data + bytes(expected - len(data))
            elif len(data) > expected:
                data = data[:expected]
            if self.pixel_format == "RGB565":
                pixels = bytearray(w * h * 2)
                out = 0
                for i in range(0, expected, 3):
                    r = data[i]
                    g = data[i + 1]
                    b = data[i + 2]
                    val = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
                    pixels[out] = val & 0xFF
                    pixels[out + 1] = val >> 8
                    out += 2
                payload = bytes(pixels)
            elif self.pixel_format in {"BGRA", "XRGB8888"} or self._bytes_per_pixel == 4:
                pixels = bytearray(w * h * 4)
                out = 0
                for i in range(0, expected, 3):
                    pixels[out] = data[i + 2]
                    pixels[out + 1] = data[i + 1]
                    pixels[out + 2] = data[i]
                    pixels[out + 3] = 0xFF
                    out += 4
                payload = bytes(pixels)
            else:
                payload = data
            if (w, h) != (self.width, self.height):
                # Raw frames are generated at the display size; still write
                # row by row when a caller passes another size.
                stride = self._row_stride()
                bpp = self._bytes_per_pixel
                row_bytes = w * bpp
                buf = bytearray(self._buffer)
                rows = min(h, self.height)
                for row in range(rows):
                    src = payload[row * row_bytes:(row + 1) * row_bytes]
                    start = row * stride
                    buf[start:start + min(len(src), len(buf) - start)] = src[: max(0, len(buf) - start)]
                payload = bytes(buf)
            # _write_buffer expects packed rows matching self.width/height;
            # fill the shared buffer directly and push it to the device.
            if (w, h) == (self.width, self.height):
                self._buffer[: len(payload)] = payload[: len(self._buffer)]
            else:
                self._buffer[:] = payload[: len(self._buffer)]
            try:
                self.fb.seek(0)
                self.fb.write(self._buffer)
            except OSError:
                self.fb = None
                return False
            return True

    @property
    def available(self) -> bool:
        """True when frames can be shown (framebuffer or preview window)."""
        return self.fb is not None or (
            self._window_requested and not self._window_failed
        )

    def _draw_frame(self, image: Any) -> bool:
        if self.fb is None or self._buffer is None:
            if self._window_requested:
                # Tk is single-threaded: a Tk call from a worker thread (the
                # boot splash thread, a plugin render thread) while the main
                # loop is also calling Tk raises "main thread is not in main
                # loop" and tears the preview window down for good.  Drop
                # those frames here; the main loop repaints on its next tick.
                if threading.current_thread() is not threading.main_thread():
                    return False
                return self._draw_window(image)
            return False

        if self._is_image_like(image):
            img = image.convert("RGB")
            img = self._orient_image(img)
            img = self._resize_image(img, image)
        else:
            img = image

        if self.pixel_format == "RGB565":
            self._write_rgb565(img)
        elif self.pixel_format in {"BGRA", "XRGB8888"} or self._bytes_per_pixel == 4:
            self._write_bgra(img)
        else:
            self._write_rgb(img)
        return True

    def _draw_window(self, image: Any) -> bool:
        """Show *image* in a Tk preview window, created lazily on first use."""
        try:
            if self._tk_root is None:
                import tkinter as tk

                root = tk.Tk()
                root.title("Loki")
                label = tk.Label(root, bg="black", borderwidth=0, highlightthickness=0)
                label.pack()
                self._tk_root = root
                self._tk_label = label

            from PIL import ImageTk

            img = image.convert("RGB") if self._is_image_like(image) else image
            if getattr(img, "size", None) != (self.width, self.height):
                img = img.resize((self.width, self.height))
            photo = ImageTk.PhotoImage(img)
            self._tk_label.configure(image=photo)
            # Keep a reference so Tkinter does not garbage-collect the image.
            self._tk_label.image = photo
            self._tk_root.update_idletasks()
            self._tk_root.update()
            return True
        except Exception:
            self._window_failed = True
            self.close()
            return False

    def close(self) -> None:
        with self._lock:
            if self._tk_root is not None:
                try:
                    self._tk_root.destroy()
                except Exception:
                    pass
                self._tk_root = None
                self._tk_label = None
            if self.fb is not None:
                try:
                    self.fb.close()
                except OSError:
                    pass
                self.fb = None
                self._buffer = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def _frame_bytes(self, pixels: Any) -> bytes | None:
        """Pad scanlines to the hardware stride when the stride is larger."""
        if not isinstance(pixels, (bytes, bytearray)):
            return None
        packed = self.width * self._bytes_per_pixel
        stride = self._row_stride()
        data = bytes(pixels)
        if stride == packed:
            return data[: len(self._buffer or b"")]
        expected = packed * self.height
        if len(data) < expected:
            data = data + bytes(expected - len(data))
        rows = bytearray()
        pad = bytes(stride - packed)
        for row in range(self.height):
            start = row * packed
            rows.extend(data[start : start + packed])
            rows.extend(pad)
        return bytes(rows)

    def _write_buffer(self, pixels: Any) -> None:
        data = self._frame_bytes(pixels)
        if data is None or self._buffer is None:
            return
        self._buffer[: len(data)] = data[: len(self._buffer)]
        try:
            self.fb.seek(0)  # type: ignore
            self.fb.write(self._buffer)  # type: ignore
        except OSError:
            self.fb = None

    def _write_rgb(self, image: Any) -> None:
        if self._is_image_like(image):
            pixels = image.convert("RGB").tobytes() if hasattr(image, "convert") else image.tobytes()
        else:
            pixels = image
        self._write_buffer(pixels)

    def _write_rgb565(self, image: Any) -> None:
        if self._is_image_like(image):
            source = image if getattr(image, "mode", "") == "RGB" else image.convert("RGB")
            if ImageChops is not None and hasattr(source, "split"):
                red, green, blue = source.split()
                low = ImageChops.add(green.point(_RGB565_G_LOW), blue.point(_RGB565_B_LOW))
                high = ImageChops.add(red.point(_RGB565_R_HIGH), green.point(_RGB565_G_HIGH))
                pixels = PILImage.merge("LA", (low, high)).tobytes()
            else:
                raw = source.tobytes()
                pixels = bytearray(len(raw) // 3 * 2)
                out = 0
                for i in range(0, len(raw) - 2, 3):
                    r = raw[i]
                    g = raw[i + 1]
                    b = raw[i + 2]
                    val = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
                    pixels[out] = val & 0xFF
                    pixels[out + 1] = val >> 8
                    out += 2
        else:
            pixels = image

        self._write_buffer(pixels)

    def _write_bgra(self, image: Any) -> None:
        """Write 32-bit little-endian XRGB8888 pixels as B, G, R, 0xFF."""
        if self._is_image_like(image):
            source = image if getattr(image, "mode", "") == "RGB" else image.convert("RGB")
            if PILImage is not None and hasattr(source, "split"):
                red, green, blue = source.split()
                opaque = PILImage.new("L", source.size, 0xFF)
                pixels = PILImage.merge("RGBA", (blue, green, red, opaque)).tobytes()
            else:
                raw = source.tobytes()
                pixels = bytearray(len(raw) // 3 * 4)
                out = 0
                for i in range(0, len(raw) - 2, 3):
                    pixels[out] = raw[i + 2]
                    pixels[out + 1] = raw[i + 1]
                    pixels[out + 2] = raw[i]
                    pixels[out + 3] = 0xFF
                    out += 4
        else:
            pixels = image

        self._write_buffer(pixels)


def init_display(cfg: Any = None) -> LokiDisplay:
    """Create a display instance from a config-like object or mapping."""
    if cfg is None:
        return LokiDisplay()

    if hasattr(cfg, "display"):
        cfg = cfg.display()
    if not isinstance(cfg, dict):
        cfg = {}

    framebuffer_path = cfg.get("framebuffer_path")
    if framebuffer_path is None:
        framebuffer_path = cfg.get("framebuffer") or cfg.get("path")

    return LokiDisplay(
        width=cfg.get("width", 480),
        height=cfg.get("height", 320),
        pixel_format=cfg.get("pixel_format", "RGB"),
        framebuffer_path=framebuffer_path,
        window=bool(cfg.get("window", False)),
    )


__all__ = ["LokiDisplay", "init_display"]
