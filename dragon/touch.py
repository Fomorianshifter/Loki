"""Touch input for Loki's 3.5 inch XPT2046 touchscreen.

The XPT2046 controller shows up on Linux as an input device, usually named
``ADS7846 Touchscreen``, under ``/dev/input/eventN``.  This module finds that
device, reads tap presses, and reports each tap once.  It uses only the
Python standard library and never raises when no touchscreen is present, so
Loki keeps running on boards without touch.
"""

from __future__ import annotations

import glob
import logging
import os
import struct
import threading
from pathlib import Path

logger = logging.getLogger("loki.touch")

EV_KEY = 0x01
EV_ABS = 0x03
BTN_TOUCH = 0x14A
ABS_PRESSURE = 0x18

# struct input_event: struct timeval (two longs), type, code, value.
_EVENT_STRUCT = struct.Struct("llHHi")
EVENT_SIZE = _EVENT_STRUCT.size

SYSFS_INPUT = Path("/sys/class/input")
_TOUCH_NAME_HINTS = ("ads7846", "xpt2046", "touchscreen", "touch")


def parse_events(data: bytes) -> list[tuple[int, int, int]]:
    """Split raw input bytes into (type, code, value) tuples."""
    events = []
    for offset in range(0, len(data) - EVENT_SIZE + 1, EVENT_SIZE):
        _sec, _usec, etype, code, value = _EVENT_STRUCT.unpack_from(data, offset)
        events.append((etype, code, value))
    return events


class TapDetector:
    """Turn press and release events into one tap per touch.

    A press is BTN_TOUCH going to 1, or pressure rising above zero on drivers
    that only report ABS_PRESSURE.  Releases are ignored, and a second press
    without a release does not count twice.
    """

    def __init__(self) -> None:
        self.down = False

    def feed(self, events) -> int:
        taps = 0
        for etype, code, value in events:
            pressed = None
            if etype == EV_KEY and code == BTN_TOUCH:
                pressed = value != 0
            elif etype == EV_ABS and code == ABS_PRESSURE:
                pressed = value > 0
            if pressed is None:
                continue
            if pressed and not self.down:
                taps += 1
            self.down = pressed
        return taps


def _device_name(event_name: str) -> str:
    try:
        return (SYSFS_INPUT / event_name / "device" / "name").read_text(errors="ignore").strip()
    except OSError:
        return ""


def find_touch_device(configured: str | None = None) -> str | None:
    """Return the touchscreen event device path, or None when none is found.

    An explicit path such as ``/dev/input/event0`` is used as given.  ``auto``
    or an empty value scans /dev/input/event* for a device whose name looks
    like a touchscreen.
    """
    if configured and str(configured).strip().lower() not in {"", "auto"}:
        path = str(configured).strip()
        return path if os.path.exists(path) else None

    for path in sorted(glob.glob("/dev/input/event*")):
        name = _device_name(os.path.basename(path)).lower()
        if any(hint in name for hint in _TOUCH_NAME_HINTS):
            return path
    return None


class TouchReader:
    """Background reader that calls ``on_tap`` once for every screen tap."""

    def __init__(self, on_tap, device: str | None = "auto", retry_seconds: float = 30.0):
        self.on_tap = on_tap
        self.device_setting = device
        self.retry_seconds = max(1.0, float(retry_seconds))
        self.device_path: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._reported_missing = False

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="loki-touch")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _run(self) -> None:
        while not self._stop.is_set():
            path = find_touch_device(self.device_setting)
            if path is None:
                if not self._reported_missing:
                    logger.info("[Touch] no touchscreen found; tickle is off until one appears")
                    self._reported_missing = True
                self._stop.wait(self.retry_seconds)
                continue
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            except OSError as exc:
                if not self._reported_missing:
                    logger.warning("[Touch] cannot open %s: %s; tickle is off", path, exc)
                    self._reported_missing = True
                self._stop.wait(self.retry_seconds)
                continue

            self.device_path = path
            self._reported_missing = False
            logger.info("[Touch] listening for taps on %s", path)
            detector = TapDetector()
            try:
                while not self._stop.is_set():
                    try:
                        data = os.read(fd, EVENT_SIZE * 64)
                    except BlockingIOError:
                        self._stop.wait(0.03)
                        continue
                    except OSError as exc:
                        logger.warning("[Touch] read failed on %s: %s", path, exc)
                        break
                    if not data:
                        break
                    for _ in range(detector.feed(parse_events(data))):
                        try:
                            self.on_tap()
                        except Exception:
                            logger.exception("[Touch] tap handler failed")
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass
                self.device_path = None
            self._stop.wait(1.0)
