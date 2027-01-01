"""flipper: bridge between Loki and the Loki Companion FAP on a Flipper Zero.

The Flipper Zero talks to Loki over USB CDC serial (`/dev/ttyACM*`,
`/dev/ttyUSB*` on Linux, `COM*` on Windows), optionally over a BLE UART
bridge, or through a built-in mock device for tests and desktop previews.
The link is ASCII lines at 115200 8N1, pipe separated, every line starting
with `LOKI|`:

    host -> Flipper   LOKI|HELLO|1|loki
    host -> Flipper   LOKI|CMD|<id>|<action>|<payload-json-or-empty>
    Flipper -> host   LOKI|HELLO|<proto>|<firmware>|<app>|<battery>
    Flipper -> host   LOKI|ACK|<id>|<ok|err>|<message>
    Flipper -> host   LOKI|STATUS|<state>|<battery>|<app>
    Flipper -> host   LOKI|EVENT|<type>|<key=value>|...

The parser also accepts lines without the `LOKI|` prefix and
`key=value` fields in any order; malformed lines are counted and dropped
without raising.  The Loki Companion FAP's own frames are handled as well:

    LOKI|HELLO|app=loki_companion|fw=<version>
    LOKI|STATUS|battery=<pct>|state=<idle|scanning|subghz|nfc|ir|rfid|feed|play|sync|ping>
    LOKI|EVENT|kind=<subghz|nfc|ir|rfid>|name=<name>|id=<n>
    LOKI|CMD|action=<action>|id=<n>      (Flipper menu button -> Loki)
    LOKI|ACK|id=<n>|ok=1                 (or ok=0 for an unknown action)

A FAP-originated `LOKI|CMD|action=feed|id=<n>` (or play) is ACKed with
`LOKI|ACK|<id>|ok=1` and routed to `pet_action` exactly like an EVENT.

Published to shared_state (on_tick writes the same keys into the frame dict
so they survive main.py's per-frame state swap):

* `shared_state["flipper"]` — JSON-safe snapshot:
  `{connected, transport, port, firmware, battery, app, state, last_event,
  events_count, event_types, queue_len, actions, last_action, error}` plus
  `enabled, mock, protocol, last_ack, rx_count, malformed, delivered_pet,
  replayed, reconnects, dropped, updated, thread_alive`.
* `shared_state["flipper_events"]` — newest `event_limit` events (list of
  `{type, ts, seq, payload, data, raw, [delivered/queued/via], ...}`).
* `shared_state["flipper_queue"]` — one stable list across frames holding
  outbound commands queued while offline (replayed in order on reconnect)
  and Flipper-originated feed/play events waiting for `pet_action`.
* `shared_state["flipper_action"]` — stable callable
  `flipper_action(action, payload=None) -> {ok, action, message, id, ...}`
  supporting scan, subghz, nfc, ir, rfid, feed, play, sync, status, ping.
  Unknown actions answer `{ok: False, ...}`.  While offline the command is
  queued (`queued: True`) and sent automatically after the next HELLO.

A Flipper-originated feed/play EVENT is delivered exactly once: to
`shared_state["pet_action"]` when that callable is present, otherwise it is
appended to `flipper_queue` (kind "pet") and drained into the hook on a later
tick when the pet plugin appears.  It is never both called and queued.

Config (`[plugins.flipper]`, every key optional — the plugin is ON by default):

    enabled            true
    port               "auto"      # "auto" or e.g. "/dev/ttyACM0" / "COM5"
    ignore_ports       []          # serial ports auto-detect must never open
                                   # (e.g. ["COM3"] for a board on that port)
    baud               115200
    transport          "auto"      # auto | usb | ble | mock
    poll_interval      0.25        # seconds between serial reads
    reconnect_seconds  5.0         # first retry delay; doubles up to 8x
    event_limit        64          # newest events kept in flipper_events
    mock               false       # true = use the in-process mock Flipper
    ble_address        ""          # optional BLE UART address (needs bleak)
    max_queue          64          # bound on flipper_queue

Plugins may also pass `mock_device` (a tools.flipper_mock.MockFlipperDevice)
to share a specific mock device in tests.

Module helpers: `lib_flipper_action(action, payload=None, plugin=None)` and
`flipper_action(action, payload=None)` route to the running plugin instance.
"""

from __future__ import annotations

import glob
import inspect
import json
import logging
import os
import sys
import threading
import time
from collections import deque
from pathlib import Path

try:
    from plugins.base import Plugin
except Exception:
    class Plugin:  # type: ignore[no-redef]
        def __init__(self, config=None):
            self.config = config

        def on_start(self, loki):
            pass

        def on_tick(self, state):
            pass

        def on_stop(self):
            pass

PLUGIN_NAME = "flipper"
PROTOCOL_VERSION = 1
HELLO_LINE = "LOKI|HELLO|%d|loki" % PROTOCOL_VERSION
MAX_LINE = 2048

ACTIONS = ("scan", "subghz", "nfc", "ir", "rfid", "feed", "play", "sync", "status", "ping")
_ACTION_ALIASES = {
    "sub-ghz": "subghz",
    "sub_ghz": "subghz",
    "subghz": "subghz",
    "infrared": "ir",
    "state": "status",
    "pong": "ping",
}
_LINE_KINDS = ("HELLO", "ACK", "STATUS", "EVENT", "CMD", "PING")
_PET_EVENT_TYPES = ("feed", "play")
_RESERVED_EVENT_KEYS = ("type", "ts", "seq", "raw", "payload", "data", "delivered", "queued", "via", "source")

DEFAULTS = {
    "enabled": True,
    "port": "auto",
    "ignore_ports": [],
    "baud": 115200,
    "transport": "auto",
    "poll_interval": 0.25,
    "reconnect_seconds": 5.0,
    "event_limit": 64,
    "mock": False,
}

logger = logging.getLogger("loki.flipper")


# ---------------------------------------------------------------------------
# small value helpers


def _port_list(value):
    """Normalise ignore_ports: a list of port names or a comma/space string."""
    if value is None or value is False:
        return ()
    if isinstance(value, str):
        raw = [part.strip() for part in value.replace(";", ",").replace(" ", ",").split(",")]
    elif isinstance(value, (list, tuple, set, frozenset)):
        raw = [str(part).strip() for part in value]
    else:
        return ()
    return tuple(part for part in raw if part)


def _as_bool(value, default):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on", "y"):
            return True
        if text in ("0", "false", "no", "off", "n", ""):
            return False
    return default


def _as_int(value, default, lo=None, hi=None):
    try:
        if isinstance(value, bool):
            raise ValueError("bool")
        if isinstance(value, str):
            num = int(float(value.strip()))
        else:
            num = int(value)
    except (TypeError, ValueError):
        num = default
    if lo is not None:
        num = max(lo, num)
    if hi is not None:
        num = min(hi, num)
    return num


def _as_float(value, default, lo=None, hi=None):
    try:
        if isinstance(value, bool):
            raise ValueError("bool")
        num = float(value)
        if num != num or num in (float("inf"), float("-inf")):
            raise ValueError("non-finite")
    except (TypeError, ValueError):
        num = default
    if lo is not None:
        num = max(lo, num)
    if hi is not None:
        num = min(hi, num)
    return num


def _json_safe(value, depth=0):
    """Copy *value* into something json.dumps(..., allow_nan=False) accepts."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value[:500]
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return value
    if depth >= 4:
        return str(value)[:120]
    if isinstance(value, dict):
        out = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= 32:
                break
            out[str(key)[:64]] = _json_safe(item, depth + 1)
        return out
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_safe(item, depth + 1) for item in list(value)[:64]]
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")[:200]
    return str(value)[:120]


def _clean_text(value, limit=120):
    if value is None:
        return ""
    text = str(value).replace("\x00", " ").replace("\r", " ").replace("\n", " ").strip()
    return text[:limit]


def _clean_token(value, limit=32):
    text = _clean_text(value, limit * 2).lower()
    out = "".join(ch for ch in text if ch.isalnum() or ch in ("_", "-"))[:limit]
    return out


def normalize_action(action):
    """Canonical action name from the supported set, or None."""
    if not isinstance(action, str):
        return None
    text = action.strip().lower()
    text = _ACTION_ALIASES.get(text, text)
    return text if text in ACTIONS else None


def _parse_battery(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
    else:
        text = str(value).strip().rstrip("%").strip()
        if not text:
            return None
        try:
            num = float(text)
        except ValueError:
            return None
    if num != num or num in (float("inf"), float("-inf")):
        return None
    return max(0, min(100, int(round(num))))


# ---------------------------------------------------------------------------
# line protocol


def _decode_line(raw):
    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8", "replace")
    elif isinstance(raw, str):
        text = raw
    else:
        return None
    text = text.replace("\x00", "").strip("\r\n\t ")
    if not text:
        return None
    if len(text) > MAX_LINE:
        return None
    return text


def parse_flipper_line(raw):
    """Parse one Flipper line into {kind, fields, kv, raw} or None.

    Accepts `LOKI|KIND|field|key=value|...` and the bare `KIND|...` form.
    Returns None for blank, oversized or unknown-kind lines.
    """
    text = _decode_line(raw)
    if text is None:
        return None
    upper = text.upper()
    if upper.startswith("LOKI|"):
        body = text[5:]
    elif "|" in text or upper in _LINE_KINDS:
        body = text
    else:
        return None
    parts = body.split("|")
    kind = parts[0].strip().upper()
    if kind not in _LINE_KINDS:
        return None
    fields = [part.strip() for part in parts[1:]]
    kv = {}
    for field in fields:
        if "=" in field:
            key, _, value = field.partition("=")
            key = key.strip().lower()
            if key:
                kv[key] = value.strip()
    return {"kind": kind, "fields": fields, "kv": kv, "raw": text}


def _encode_payload(payload):
    if payload is None:
        return ""
    if isinstance(payload, str):
        text = payload.replace("\r", " ").replace("\n", " ").replace("|", "/").strip()
        return text[:400]
    safe = _json_safe(payload)
    try:
        text = json.dumps(safe, ensure_ascii=True, separators=(",", ":"), sort_keys=True, allow_nan=False)
    except (TypeError, ValueError):
        text = json.dumps(_json_safe(str(payload)), ensure_ascii=True)
    # A literal pipe inside JSON only ever sits in a string; the escape is valid.
    return text.replace("|", "\\u007c")[:800]


def _format_cmd(cmd_id, action, payload_text=""):
    return "LOKI|CMD|%s|%s|%s" % (cmd_id, action, payload_text)


# ---------------------------------------------------------------------------
# transports


class TransportError(Exception):
    """Raised when a transport cannot be opened (no port, no driver, ...)."""


#: USB vendor ids a Flipper Zero reports on its CDC serial port
#: (STM32 virtual COM port; 0x1209 is the pid.codes range some builds use).
FLIPPER_USB_VIDS = (0x0483, 0x1209)


def _looks_like_flipper(info):
    """True when a pyserial port info looks like a Flipper Zero."""
    try:
        if getattr(info, "vid", None) in FLIPPER_USB_VIDS:
            return True
        text = " ".join(
            str(getattr(info, key, "") or "")
            for key in ("description", "product", "manufacturer", "name")
        ).lower()
        return "flipper" in text
    except Exception:
        return False


def serial_candidates():
    """Serial ports that could be a Flipper: /dev/ttyACM*, /dev/ttyUSB*, COM*.

    A port that looks like a Flipper (STM32 USB CDC vendor id or a description
    naming the Flipper) is listed first, so port = "auto" still finds the
    Flipper on a machine that also has another USB serial board attached (for
    example an ESP32 Marauder on COM3); the remaining candidates follow.
    """
    preferred = []
    found = []
    for pattern in ("/dev/ttyACM*", "/dev/ttyUSB*"):
        try:
            for path in sorted(glob.glob(pattern)):
                if path not in preferred and path not in found:
                    found.append(path)
        except Exception:
            pass
    try:
        from serial.tools import list_ports  # type: ignore
        for info in list_ports.comports():
            device = str(getattr(info, "device", "") or "")
            if not device or device in preferred or device in found:
                continue
            if _looks_like_flipper(info):
                preferred.append(device)
            else:
                found.append(device)
    except Exception:
        if sys.platform.startswith("win"):
            try:
                import winreg  # type: ignore
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
                    index = 0
                    while True:
                        try:
                            _name, value, _kind = winreg.EnumValue(key, index)
                        except OSError:
                            break
                        index += 1
                        if isinstance(value, str) and value.upper().startswith("COM") and value not in preferred and value not in found:
                            found.append(value)
            except Exception:
                pass
    return preferred + found


class SerialTransport:
    """USB CDC serial transport (pyserial when installed, termios fallback)."""

    kind = "usb"

    def __init__(self, port, baud=115200):
        self.port = str(port)
        self.baud = int(baud)
        self._ser = None
        self._fd = None
        self._lines = deque()
        self._buf = b""
        self._closed = False
        try:
            import serial as _pyserial  # type: ignore
        except Exception:
            _pyserial = None
        if _pyserial is not None:
            try:
                self._ser = _pyserial.Serial(
                    port=self.port, baudrate=self.baud, timeout=0.05, write_timeout=1.0
                )
            except Exception as exc:
                raise TransportError("cannot open %s: %s" % (self.port, exc))
            return
        if os.name != "posix":
            raise TransportError(
                "pyserial is required to open %s on this platform (pip install pyserial)" % self.port
            )
        self._open_posix()

    def _open_posix(self):
        import termios

        try:
            fd = os.open(self.port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except OSError as exc:
            raise TransportError("cannot open %s: %s" % (self.port, exc))
        try:
            attrs = termios.tcgetattr(fd)
            iflag, oflag, cflag, lflag, ispeed, ospeed, cc = attrs
            cflag = (cflag & ~(termios.CSIZE | termios.PARENB)) | termios.CS8 | termios.CREAD | termios.CLOCAL
            lflag &= ~(termios.ICANON | termios.ECHO | termios.ECHOE | termios.ISIG)
            iflag &= ~(termios.IXON | termios.IXOFF | termios.IXANY | termios.INLCR | termios.IGNCR | termios.ICRNL)
            oflag &= ~termios.OPOST
            cc[termios.VMIN] = 0
            cc[termios.VTIME] = 0
            speed = getattr(termios, "B%d" % self.baud, None)
            if speed is not None:
                ispeed = speed
                ospeed = speed
            termios.tcsetattr(fd, termios.TCSANOW, [iflag, oflag, cflag, lflag, ispeed, ospeed, cc])
        except Exception as exc:
            try:
                os.close(fd)
            except OSError:
                pass
            raise TransportError("cannot configure %s: %s" % (self.port, exc))
        self._fd = fd

    def write(self, data):
        if isinstance(data, str):
            data = data.encode("utf-8")
        if self._ser is not None:
            self._ser.write(data)
            return
        if self._fd is None:
            raise TransportError("serial port is closed")
        view = memoryview(bytes(data))
        while view:
            try:
                written = os.write(self._fd, view)
            except OSError as exc:
                if exc.errno in (11, 35):  # EAGAIN / EWOULDBLOCK
                    time.sleep(0.005)
                    continue
                raise
            view = view[written:]

    def readline(self):
        if self._ser is not None:
            try:
                line = self._ser.readline()
            except Exception as exc:
                raise TransportError("serial read failed: %s" % exc)
            return line or b""
        if self._lines:
            return self._lines.popleft()
        if self._fd is None:
            return b""
        try:
            chunk = os.read(self._fd, 512)
        except OSError:
            chunk = b""
        if not chunk:
            return b""
        self._buf += chunk
        while b"\n" in self._buf:
            line, _, rest = self._buf.partition(b"\n")
            self._buf = rest
            if line.strip():
                self._lines.append(line.strip() + b"\n")
        if self._lines:
            return self._lines.popleft()
        return b""

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None


class BleTransport:
    """Optional BLE UART (Nordic UART Service) transport; needs bleak + address."""

    kind = "ble"
    NUS_RX = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"  # host writes
    NUS_TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"  # device notifies

    def __init__(self, address):
        try:
            import asyncio
            import bleak  # type: ignore
        except Exception as exc:
            raise TransportError(
                "BLE transport needs the bleak package (pip install bleak): %s" % exc
            )
        self.port = str(address)
        self._asyncio = asyncio
        self._bleak = bleak
        self._loop = asyncio.new_event_loop()
        self._loop_lock = threading.RLock()
        self._client = None
        self._lines = deque()
        self._buf = ""
        try:
            with self._loop_lock:
                self._loop.run_until_complete(self._connect())
        except Exception as exc:
            try:
                self._loop.close()
            except Exception:
                pass
            raise TransportError("BLE connect to %s failed: %s" % (address, exc))

    async def _connect(self):
        client = self._bleak.BleakClient(self.port)
        try:
            await client.connect()
            await client.start_notify(self.NUS_TX, self._on_data)
        except Exception:
            try:
                await client.disconnect()
            except Exception:
                pass
            raise
        self._client = client

    def _on_data(self, _sender, data):
        try:
            text = bytes(data).decode("utf-8", "replace")
        except Exception:
            return
        self._buf += text
        while "\n" in self._buf:
            line, _, rest = self._buf.partition("\n")
            self._buf = rest
            if line.strip():
                self._lines.append((line.strip() + "\n").encode("utf-8"))

    def write(self, data):
        payload = bytes(data) if isinstance(data, (bytes, bytearray)) else str(data).encode("utf-8")
        # The bridge thread pumps the loop in readline() while action() writes
        # from the caller's thread; one run_until_complete at a time keeps that safe.
        with self._loop_lock:
            if self._client is None:
                raise TransportError("BLE client is not connected")
            try:
                self._loop.run_until_complete(
                    self._client.write_gatt_char(self.NUS_RX, payload, response=False)
                )
            except Exception as exc:
                raise TransportError("BLE write failed: %s" % exc)

    def readline(self):
        if self._lines:
            return self._lines.popleft()
        try:
            with self._loop_lock:
                self._loop.run_until_complete(self._asyncio.sleep(0.01))
        except Exception:
            return b""
        if self._lines:
            return self._lines.popleft()
        return b""

    def close(self):
        with self._loop_lock:
            client, self._client = self._client, None
            if client is not None:
                try:
                    self._loop.run_until_complete(client.disconnect())
                except Exception:
                    pass
            try:
                self._loop.close()
            except Exception:
                pass


_MOCK_MODULE = None


def _load_mock_module():
    global _MOCK_MODULE
    if _MOCK_MODULE is not None:
        return _MOCK_MODULE
    path = Path(__file__).resolve().parent.parent / "tools" / "flipper_mock.py"
    try:
        import importlib.util

        spec = importlib.util.spec_from_file_location("loki_flipper_mock", str(path))
        if spec is not None and spec.loader is not None:
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            _MOCK_MODULE = module
            return module
    except Exception:
        logger.debug("[Flipper] mock module not loadable from %s", path, exc_info=True)
    return None


class _FallbackMockDevice:
    """Tiny in-plugin mock used only when tools/flipper_mock.py is missing."""

    def __init__(self):
        self._out = deque()
        self._buf = ""
        self.written = []
        self.closed = False

    def write(self, data):
        text = data.decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else str(data)
        self._buf += text
        while "\n" in self._buf:
            line, _, rest = self._buf.partition("\n")
            self._buf = rest
            line = line.strip()
            if not line:
                continue
            self.written.append(line)
            parts = line.split("|")
            if parts and parts[0].upper() == "LOKI":
                parts = parts[1:]
            if not parts:
                continue
            kind = parts[0].upper()
            if kind == "HELLO":
                self._out.append(b"LOKI|HELLO|1|Flipper Zero|loki_companion|87\n")
            elif kind == "CMD":
                cmd_id = parts[1] if len(parts) > 1 else ""
                action = parts[2] if len(parts) > 2 else ""
                self._out.append(("LOKI|ACK|%s|ok|%s ack\n" % (cmd_id, action)).encode("utf-8"))

    def readline(self):
        return self._out.popleft() if self._out else b""

    def close(self):
        self.closed = True


class MockTransport:
    """In-process mock Flipper (tools/flipper_mock.MockFlipperDevice)."""

    kind = "mock"

    def __init__(self, device=None):
        if device is None:
            module = _load_mock_module()
            device = module.MockFlipperDevice() if module is not None else _FallbackMockDevice()
        self.device = device
        self.port = "mock://flipper"
        self.closed = False

    def write(self, data):
        self.device.write(data)

    def readline(self):
        line = self.device.readline()
        return line or b""

    def close(self):
        self.closed = True
        try:
            self.device.close()
        except Exception:
            pass


def open_transport(kind, target="", baud=115200, mock_device=None):
    """Open a transport of *kind* ("mock", "usb" or "ble")."""
    if kind == "mock":
        return MockTransport(mock_device)
    if kind == "usb":
        return SerialTransport(target, baud)
    if kind == "ble":
        return BleTransport(target)
    raise TransportError("unknown transport: %s" % (kind,))


# ---------------------------------------------------------------------------
# pet hand-off helpers


def _hook_accepts_source(hook):
    try:
        parameters = inspect.signature(hook).parameters
    except (TypeError, ValueError):
        return False
    return "source" in parameters or any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )


def _pet_result_ok(result):
    if result is False:
        return False
    if isinstance(result, dict) and result.get("ok") is False:
        return False
    return True


# ---------------------------------------------------------------------------
# plugin


class FlipperPlugin(Plugin):
    """Loki <-> Flipper Zero bridge: serial auto-detect, events, actions."""

    def __init__(self, config=None):
        super().__init__(config)
        cfg = config if isinstance(config, dict) else {}
        self.config = cfg
        self.enabled = _as_bool(cfg.get("enabled", DEFAULTS["enabled"]), True)
        port = cfg.get("port", DEFAULTS["port"])
        self.port = str(port).strip() if port not in (None, "") else "auto"
        if not self.port:
            self.port = "auto"
        self.ignore_ports = _port_list(cfg.get("ignore_ports", DEFAULTS["ignore_ports"]))
        self._ignored_ports = {name.upper() for name in self.ignore_ports}
        self.baud = _as_int(cfg.get("baud", DEFAULTS["baud"]), 115200, lo=1200, hi=4000000)
        transport = str(cfg.get("transport", DEFAULTS["transport"]) or "auto").strip().lower()
        if transport not in ("auto", "usb", "ble", "mock"):
            transport = "auto"
        self.transport_mode = transport
        self.poll_interval = _as_float(cfg.get("poll_interval", DEFAULTS["poll_interval"]), 0.25, lo=0.005, hi=60.0)
        self.reconnect_seconds = _as_float(
            cfg.get("reconnect_seconds", DEFAULTS["reconnect_seconds"]), 5.0, lo=0.005, hi=3600.0
        )
        self.event_limit = _as_int(cfg.get("event_limit", DEFAULTS["event_limit"]), 64, lo=1, hi=1000)
        self.mock = _as_bool(cfg.get("mock", DEFAULTS["mock"]), False)
        self.ble_address = _clean_text(cfg.get("ble_address", ""), 80)
        self.max_queue = _as_int(cfg.get("max_queue", 64), 64, lo=1, hi=1024)
        mock_device = cfg.get("mock_device")
        self._mock_device = mock_device if mock_device is not None else None

        self._lock = threading.RLock()
        self._write_lock = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._root = None
        self._last_frame = None
        self._started = False

        self._transport = None
        self._connected = False
        self._transport_kind = "mock" if (self.mock or self.transport_mode == "mock" or self._mock_device is not None) else "none"
        self._port_open = ""
        self._firmware = ""
        self._battery = None
        self._app = ""
        self._state = "offline"
        self._error = ""
        self._protocol = PROTOCOL_VERSION

        self._events = deque(maxlen=self.event_limit)
        self._events_count = 0
        self._event_types = {}
        self._last_event = None
        self._queue = []
        self._seq = 0
        self._outstanding = {}
        self._last_action = None
        self._last_ack = None
        self._delivered = 0
        self._rx_count = 0
        self._malformed = 0
        self._dropped = 0
        self._replayed = 0
        self._connects = 0
        self._fail_count = 0
        self._next_retry_at = 0.0
        self._connected_at = 0.0
        self._updated = time.time()
        self._action_hook = self.action

    # ------------------------------------------------------------------
    # lifecycle

    def on_start(self, loki):
        global _ACTIVE_PLUGIN
        if not self.enabled:
            logger.info("[Flipper] disabled in config")
            return
        root = getattr(loki, "shared_state", None) if loki is not None else None
        self._root = root if isinstance(root, dict) else None
        self._stop.clear()
        self._wake.clear()
        if self._root is not None:
            self._adopt_queue(self._root)
            self._publish(None, self._root)
        _ACTIVE_PLUGIN = self
        self._started = True
        thread = threading.Thread(target=self._run, name="flipper-bridge", daemon=True)
        self._thread = thread
        thread.start()
        logger.info(
            "[Flipper] bridge started (transport=%s port=%s mock=%s)",
            self.transport_mode,
            self.port,
            self.mock,
        )

    def on_tick(self, shared_state):
        frame = shared_state if isinstance(shared_state, dict) else {}
        self._last_frame = frame
        if self.enabled:
            self._adopt_queue(frame)
            if self._root is not None and self._root is not frame:
                self._adopt_queue(self._root)
            try:
                self._drain_pet_queue(frame)
            except Exception:
                logger.debug("[Flipper] pet queue drain failed", exc_info=True)
        root = self._root if (self._root is not None and self._root is not frame) else None
        self._publish(frame, root)

    def on_stop(self):
        global _ACTIVE_PLUGIN
        self._stop.set()
        self._wake.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            timeout = max(0.5, min(5.0, self.poll_interval * 8.0 + 0.5))
            thread.join(timeout=timeout)
        with self._lock:
            transport, self._transport = self._transport, None
            self._connected = False
            self._state = "offline"
            self._updated = time.time()
        if transport is not None:
            try:
                transport.close()
            except Exception:
                logger.debug("[Flipper] closing transport failed", exc_info=True)
        if _ACTIVE_PLUGIN is self:
            _ACTIVE_PLUGIN = None
        self._started = False

    # ------------------------------------------------------------------
    # public API

    def action(self, action, payload=None, source=None):
        """Run one Flipper action: send it now or queue it while offline."""
        name = normalize_action(action)
        now = time.time()
        src = _clean_text(source, 16) or "api"
        if name is None:
            result = {
                "ok": False,
                "action": _clean_text(action, 40),
                "message": "unknown action",
                "id": "",
                "queued": False,
                "ts": now,
                "source": src,
            }
            with self._lock:
                self._last_action = dict(result)
                self._updated = now
            return result
        with self._lock:
            self._seq += 1
            cmd_id = str(self._seq)
        payload_safe = payload if isinstance(payload, str) else (_json_safe(payload) if payload is not None else None)
        line = _format_cmd(cmd_id, name, _encode_payload(payload))
        sent = False
        with self._write_lock:
            transport = self._transport if self._connected else None
            if transport is not None:
                try:
                    transport.write((line + "\n").encode("utf-8"))
                    sent = True
                except Exception as exc:
                    self._drop_transport(exc)
                    transport = None
        with self._lock:
            if sent:
                self._outstanding[cmd_id] = {"action": name, "ts": now, "payload": payload_safe}
                self._wake.set()
                message = "%s sent" % name
                queued = False
            else:
                item = {
                    "kind": "command",
                    "id": cmd_id,
                    "action": name,
                    "payload": payload_safe,
                    "ts": now,
                    "source": src,
                }
                self._queue.append(item)
                while len(self._queue) > self.max_queue:
                    self._queue.pop(0)
                    self._dropped += 1
                message = "queued (offline)"
                queued = True
            result = {
                "ok": True,
                "action": name,
                "message": message,
                "id": cmd_id,
                "queued": queued,
                "ts": now,
                "source": src,
            }
            self._last_action = dict(result)
            self._updated = now
        return result

    flipper_action = action

    def handle_line(self, line):
        """Feed one device line through the parser (used by tests and threads)."""
        return self._handle_raw_line(line)

    def snapshot(self):
        with self._lock:
            return self._snapshot_locked()

    @property
    def state(self):
        return self.snapshot()

    # ------------------------------------------------------------------
    # snapshot / publish

    def _snapshot_locked(self):
        connected = bool(self._connected)
        snapshot = {
            "name": "flipper",
            "enabled": bool(self.enabled),
            "connected": connected,
            "transport": self._transport_kind,
            "port": self._port_open if self._port_open else ("" if self.port == "auto" else self.port),
            "firmware": self._firmware,
            "battery": self._battery,
            "app": self._app,
            "state": self._state if connected else "offline",
            "last_event": dict(self._last_event) if isinstance(self._last_event, dict) else None,
            "events_count": int(self._events_count),
            "event_types": dict(self._event_types),
            "queue_len": len(self._queue),
            "actions": list(ACTIONS),
            "last_action": dict(self._last_action) if isinstance(self._last_action, dict) else None,
            "error": self._error,
            "mock": bool(self.mock or self.transport_mode == "mock" or self._mock_device is not None),
            "protocol": self._protocol,
            "last_ack": dict(self._last_ack) if isinstance(self._last_ack, dict) else None,
            "rx_count": int(self._rx_count),
            "malformed": int(self._malformed),
            "delivered_pet": int(self._delivered),
            "replayed": int(self._replayed),
            "reconnects": max(0, int(self._connects) - 1),
            "dropped": int(self._dropped),
            "updated": float(self._updated),
            "thread_alive": bool(self._thread is not None and self._thread.is_alive()),
        }
        if connected:
            bits = [self._transport_kind or "link", self._state or "idle"]
            if self._battery is not None:
                bits.append("%d%%" % self._battery)
            if self._events_count:
                bits.append("%d ev" % self._events_count)
            line = " · ".join(bits)
        else:
            line = "offline"
            if self._queue:
                line += " · queue %d" % len(self._queue)
            if self._error:
                line += " · " + _clean_text(self._error, 40)
        snapshot["line"] = line
        snapshot["summary"] = line
        return snapshot

    def _publish(self, frame=None, root=None):
        with self._lock:
            snapshot = self._snapshot_locked()
            events = [dict(event) for event in self._events]
            queue = self._queue
            hook = self._action_hook
        for holder in (frame, root):
            if isinstance(holder, dict):
                holder["flipper"] = snapshot
                holder["flipper_events"] = events
                holder["flipper_queue"] = queue
                holder["flipper_action"] = hook

    def _adopt_queue(self, holder):
        if not isinstance(holder, dict):
            return
        existing = holder.get("flipper_queue")
        if isinstance(existing, list) and existing is not self._queue:
            extra = list(existing)
            with self._lock:
                room = max(0, self.max_queue - len(self._queue))
                if room:
                    self._queue.extend(extra[:room])
                self._dropped += max(0, len(extra) - room)
        holder["flipper_queue"] = self._queue

    # ------------------------------------------------------------------
    # bridge thread: connect / read / write

    def _resolve_transport(self):
        mode = "mock" if (self.mock or self.transport_mode == "mock" or self._mock_device is not None) else self.transport_mode
        if mode == "mock":
            return "mock", "mock://flipper"
        if mode == "ble":
            if not self.ble_address:
                raise TransportError("ble transport selected but ble_address is empty")
            return "ble", self.ble_address
        if mode == "usb":
            if self.port != "auto":
                return "usb", self.port
            candidates, ignored = self._auto_serial_candidates()
            if not candidates:
                extra = ("; ignored " + ", ".join(ignored)) if ignored else ""
                raise TransportError(
                    "no Flipper serial port found (looked for /dev/ttyACM*, /dev/ttyUSB*, COM*" + extra + ")"
                )
            return "usb", candidates[0]
        # auto: configured port first, then discovered serial ports, then BLE
        if self.port != "auto":
            return "usb", self.port
        candidates, ignored = self._auto_serial_candidates()
        if candidates:
            return "usb", candidates[0]
        if self.ble_address:
            return "ble", self.ble_address
        extra = ("; ignored " + ", ".join(ignored)) if ignored else ""
        raise TransportError(
            "no Flipper found: no serial port (/dev/ttyACM*, /dev/ttyUSB*, COM*)" + extra + " and no ble_address"
        )

    def _auto_serial_candidates(self):
        """serial_candidates() minus ignore_ports; also returns the ignored hits."""
        kept = []
        ignored = []
        for candidate in serial_candidates():
            if str(candidate).upper() in self._ignored_ports:
                ignored.append(candidate)
            elif candidate not in kept:
                kept.append(candidate)
        return kept, ignored

    def _backoff(self):
        exponent = min(max(int(self._fail_count) - 1, 0), 3)
        return min(self.reconnect_seconds * (2 ** exponent), max(self.reconnect_seconds * 8.0, 300.0))

    def _maybe_connect(self):
        now = time.monotonic()
        if now < self._next_retry_at:
            return False
        try:
            kind, target = self._resolve_transport()
        except TransportError as exc:
            with self._lock:
                self._fail_count += 1
                self._next_retry_at = now + self._backoff()
                self._error = _clean_text(exc, 200) or "no Flipper found"
                self._updated = time.time()
            return False
        try:
            transport = open_transport(
                kind,
                target,
                baud=self.baud,
                mock_device=self._mock_device if kind == "mock" else None,
            )
        except Exception as exc:
            with self._lock:
                self._fail_count += 1
                self._next_retry_at = now + self._backoff()
                self._transport_kind = kind
                self._error = _clean_text(exc, 200) or "transport open failed"
                self._updated = time.time()
            return False
        with self._lock:
            self._transport = transport
            self._transport_kind = kind
            self._port_open = str(getattr(transport, "port", target) or target)
            self._connected = True
            self._fail_count = 0
            self._error = ""
            if self._state in ("", "offline"):
                self._state = "idle"
            self._connects += 1
            self._connected_at = time.time()
            self._updated = time.time()
            self._outstanding.clear()
        try:
            with self._write_lock:
                transport.write((HELLO_LINE + "\n").encode("utf-8"))
        except Exception as exc:
            self._drop_transport(exc)
            return False
        self._flush_queue()
        return True

    def _flush_queue(self):
        replayed = 0
        while True:
            with self._lock:
                item = None
                index = 0
                while index < len(self._queue):
                    entry = self._queue[index]
                    if isinstance(entry, dict) and entry.get("kind") == "pet":
                        index += 1
                        continue
                    if isinstance(entry, str):
                        entry = {"kind": "command", "id": "", "action": entry, "payload": None, "ts": time.time()}
                        self._queue[index] = entry
                    if not isinstance(entry, dict):
                        index += 1
                        continue
                    if entry.get("kind") not in (None, "", "command", "cmd", "action"):
                        index += 1
                        continue
                    name = normalize_action(entry.get("action"))
                    if name is None:
                        self._queue.pop(index)
                        self._dropped += 1
                        continue
                    if not entry.get("id"):
                        self._seq += 1
                        entry["id"] = str(self._seq)
                    entry["kind"] = "command"
                    entry["action"] = name
                    item = entry
                    break
                transport = self._transport if self._connected else None
            if item is None or transport is None:
                break
            cmd_id = str(item.get("id") or "")
            action_name = str(item.get("action") or "")
            line = _format_cmd(cmd_id, action_name, _encode_payload(item.get("payload")))
            try:
                with self._write_lock:
                    transport.write((line + "\n").encode("utf-8"))
            except Exception as exc:
                self._drop_transport(exc)
                break
            with self._lock:
                if item in self._queue:
                    self._queue.remove(item)
                self._outstanding[cmd_id] = {
                    "action": action_name,
                    "ts": time.time(),
                    "payload": item.get("payload"),
                    "replayed": True,
                }
                self._replayed += 1
                self._updated = time.time()
            replayed += 1
        return replayed

    def _drop_transport(self, exc=None):
        with self._lock:
            transport, self._transport = self._transport, None
            self._connected = False
            self._port_open = ""
            self._state = "offline"
            self._fail_count += 1
            self._next_retry_at = time.monotonic() + self._backoff()
            if exc is not None:
                self._error = _clean_text(exc, 200) or "transport error"
            self._updated = time.time()
        if transport is not None:
            try:
                transport.close()
            except Exception:
                logger.debug("[Flipper] transport close failed", exc_info=True)

    def _run(self):
        while not self._stop.is_set():
            try:
                if not self._connected or self._transport is None:
                    if not self._maybe_connect():
                        delay = min(max(0.0, self._next_retry_at - time.monotonic()), 0.5)
                        if delay > 0:
                            self._stop.wait(delay)
                    continue
                transport = self._transport
                if transport is None:
                    continue
                line = transport.readline()
                if line:
                    self._handle_raw_line(line)
                    continue
                self._wake.wait(self.poll_interval)
                self._wake.clear()
            except Exception as exc:
                if self._stop.is_set():
                    break
                self._drop_transport(exc)
        # stop: close whatever is left on the way out
        with self._lock:
            transport, self._transport = self._transport, None
            self._connected = False
        if transport is not None:
            try:
                transport.close()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # line handling

    def _handle_raw_line(self, raw):
        parsed = parse_flipper_line(raw)
        if parsed is None:
            with self._lock:
                self._malformed += 1
                self._updated = time.time()
            return None
        kind = parsed["kind"]
        try:
            if kind == "HELLO":
                self._handle_hello(parsed)
                result = parsed
            elif kind == "ACK":
                result = self._handle_ack(parsed)
            elif kind == "STATUS":
                self._handle_status(parsed)
                result = parsed
            elif kind == "EVENT":
                result = self._handle_event(parsed)
            elif kind == "CMD":
                result = self._handle_cmd(parsed)
            elif kind == "PING":
                result = self._handle_ack({"fields": ["0", "ok"], "kv": {}, "raw": parsed.get("raw", "")})
            else:
                result = None
            if result is None:
                with self._lock:
                    self._malformed += 1
                return None
        except Exception:
            logger.debug("[Flipper] handling line failed: %r", raw, exc_info=True)
            with self._lock:
                self._malformed += 1
            return None
        with self._lock:
            self._rx_count += 1
        return result

    def _handle_hello(self, parsed):
        kv = parsed.get("kv") or {}
        pos = _positional_fields(parsed.get("fields"))
        proto = kv.get("proto") or kv.get("protocol") or kv.get("v")
        firmware = kv.get("firmware") or kv.get("fw")
        app = kv.get("app") or kv.get("name")
        battery_raw = _first_present(kv, "battery", "bat")
        if pos:
            if proto is None and _looks_int(pos[0]) and len(pos) >= 2:
                proto = pos.pop(0)
            elif proto is None and _looks_int(pos[0]) and len(pos) == 1:
                proto = pos.pop(0)
            if firmware is None and pos:
                firmware = pos.pop(0)
            if app is None and pos:
                app = pos.pop(0)
            if battery_raw is None and pos:
                battery_raw = pos.pop(0)
        with self._lock:
            if proto:
                self._protocol = _as_int(proto, PROTOCOL_VERSION, lo=1, hi=99)
            if firmware is not None:
                self._firmware = _clean_text(firmware, 80)
            if app is not None:
                self._app = _clean_text(app, 80)
            battery = _parse_battery(battery_raw) if battery_raw is not None else None
            if battery is not None:
                self._battery = battery
            if self._connected and self._state == "offline":
                self._state = "idle"
            self._updated = time.time()

    def _handle_status(self, parsed):
        kv = parsed.get("kv") or {}
        pos = _positional_fields(parsed.get("fields"))
        state = _first_present(kv, "state", "status", "doing")
        battery_raw = _first_present(kv, "battery", "bat")
        app = kv.get("app") or kv.get("name")
        if pos:
            if state is None:
                state = pos.pop(0)
            if battery_raw is None and pos:
                battery_raw = pos.pop(0)
            if app is None and pos:
                app = pos.pop(0)
        with self._lock:
            if state is not None:
                cleaned = _clean_token(state, 24) or "idle"
                self._state = cleaned if self._connected else "offline"
            battery = _parse_battery(battery_raw) if battery_raw is not None else None
            if battery is not None:
                self._battery = battery
            if app is not None:
                self._app = _clean_text(app, 80)
            self._updated = time.time()

    def _handle_ack(self, parsed):
        kv = parsed.get("kv") or {}
        pos = _positional_fields(parsed.get("fields"))
        ack_id = kv.get("id") or (pos[0] if pos else "")
        if not ack_id:
            return None
        if "ok" in kv:
            ok_raw = kv.get("ok")
        elif kv.get("status") is not None or kv.get("result") is not None:
            ok_raw = kv.get("status") if kv.get("status") is not None else kv.get("result")
        elif len(pos) > 1:
            ok_raw = pos[1]
        else:
            ok_raw = "ok"
        ok_parsed = _parse_ok(ok_raw)
        ok = True if ok_parsed is None else bool(ok_parsed)
        message = kv.get("message") or kv.get("msg")
        if message is None:
            if len(pos) > 2:
                message = " ".join(pos[2:])
            elif len(pos) == 2 and _parse_ok(pos[1]) is None:
                message = pos[1]
            else:
                message = ""
        status = kv.get("status") or kv.get("result") or ("ok" if ok else "err")
        ack = {
            "id": _clean_text(ack_id, 32),
            "ok": bool(ok),
            "status": _clean_text(status, 16),
            "message": _clean_text(message, 160),
            "ts": time.time(),
        }
        with self._lock:
            self._last_ack = ack
            self._outstanding.pop(ack["id"], None)
            if isinstance(self._last_action, dict) and str(self._last_action.get("id")) == ack["id"]:
                updated = dict(self._last_action)
                updated["acked"] = bool(ok)
                updated["ack_message"] = ack["message"]
                self._last_action = updated
            if not ok and not self._error:
                self._error = ("%s: %s" % (ack["id"], ack["message"] or ack["status"] or "error"))[:200]
            self._updated = time.time()
        return ack

    def _handle_cmd(self, parsed):
        """A CMD sent by the Flipper FAP (menu buttons): ACK it, pet on feed/play."""
        kv = parsed.get("kv") or {}
        pos = _positional_fields(parsed.get("fields"))
        action_raw = kv.get("action") or kv.get("cmd")
        cmd_id = kv.get("id")
        if action_raw is None and pos:
            if len(pos) >= 2 and _looks_int(pos[0]):
                cmd_id = cmd_id if cmd_id is not None else pos[0]
                action_raw = pos[1]
            else:
                action_raw = pos[0]
                if cmd_id is None and len(pos) >= 2:
                    cmd_id = pos[1]
        cmd_id = _clean_text(cmd_id if cmd_id not in (None, "") else "0", 32)
        name = normalize_action(action_raw) if action_raw is not None else None
        if name is None:
            self._send_ack(cmd_id, False, "unknown action")
            return {"type": "cmd", "id": cmd_id, "action": _clean_text(action_raw, 24), "ok": False}
        self._send_ack(cmd_id, True, "")
        if name in _PET_EVENT_TYPES:
            self._record_event(name, {"id": cmd_id}, [], parsed.get("raw", ""), source="cmd")
        return {"type": "cmd", "id": cmd_id, "action": name, "ok": True}

    def _send_line(self, line):
        with self._write_lock:
            transport = self._transport if self._connected else None
            if transport is None:
                return False
            try:
                transport.write((line + "\n").encode("utf-8"))
                return True
            except Exception as exc:
                self._drop_transport(exc)
                return False

    def _send_ack(self, cmd_id, ok, message=""):
        line = "LOKI|ACK|%s|%s" % (cmd_id, "ok=1" if ok else "ok=0")
        if message:
            line += "|" + _clean_text(message, 80).replace("|", "/")
        return self._send_line(line)

    def _handle_event(self, parsed):
        kv = dict(parsed.get("kv") or {})
        fields = [field for field in (parsed.get("fields") or []) if field]
        etype = kv.pop("type", None) or kv.pop("event", None)
        if etype:
            fields = [field for field in fields if "=" not in field]
            if fields and str(fields[0]).lower() == str(etype).lower():
                fields = fields[1:]
        elif fields and "=" not in fields[0]:
            etype = fields[0]
            fields = [field for field in fields[1:] if "=" not in field]
        else:
            etype = kv.pop("kind", None)
            fields = [field for field in fields if "=" not in field]
        if not etype:
            return None
        etype = _clean_token(etype, 32)
        if not etype:
            return None
        if etype == "pet":
            action_name = _clean_token(kv.get("action", ""), 16)
            if action_name in _PET_EVENT_TYPES:
                etype = action_name
        data = [field for field in fields if "=" not in field][:16]
        payload = {}
        for key, value in kv.items():
            token = _clean_token(key, 32)
            if token:
                payload[token] = _json_safe(value)
        return self._record_event(etype, payload, data, parsed.get("raw", ""))

    def _record_event(self, etype, payload, data, raw, source=None):
        """Append one event (bounded deque), count it and route feed/play."""
        payload = dict(payload or {})
        data = [str(item) for item in (data or [])][:16]
        evt = {
            "type": etype,
            "ts": time.time(),
            "seq": 0,
            "payload": payload,
            "data": data,
            "raw": _clean_text(raw, 240),
        }
        if source:
            evt["source"] = source
        for key, value in payload.items():
            if key not in _RESERVED_EVENT_KEYS and key not in evt:
                evt[key] = value
        if etype in _PET_EVENT_TYPES:
            delivered, via = self._deliver_pet(etype)
            evt["delivered"] = bool(delivered)
            evt["queued"] = not bool(delivered)
            evt["via"] = via
        with self._lock:
            self._events_count += 1
            evt["seq"] = self._events_count
            self._events.append(evt)
            self._event_types[etype] = self._event_types.get(etype, 0) + 1
            self._last_event = dict(evt)
            self._updated = time.time()
        return evt

    # ------------------------------------------------------------------
    # pet hand-off (feed / play events)

    def _pet_hook(self, frame=None):
        holders = [frame]
        if self._root is not None:
            holders.append(self._root)
        if self._last_frame is not None:
            holders.append(self._last_frame)
        for holder in holders:
            if not isinstance(holder, dict):
                continue
            hook = holder.get("pet_action")
            if callable(hook):
                return hook
        return None

    def _call_pet_hook(self, hook, action_name):
        try:
            if _hook_accepts_source(hook):
                return hook(action_name, source="flipper"), None
            return hook(action_name), None
        except Exception as exc:
            return None, exc

    def _deliver_pet(self, action_name, frame=None):
        """Deliver one feed/play to pet_action once, else queue it (never both)."""
        hook = self._pet_hook(frame)
        failed_hook = None
        if callable(hook):
            result, error = self._call_pet_hook(hook, action_name)
            if error is None and _pet_result_ok(result):
                with self._lock:
                    self._delivered += 1
                    self._updated = time.time()
                return True, "hook"
            failed_hook = id(hook)
        item = {
            "kind": "pet",
            "action": action_name,
            "ts": time.time(),
            "source": "flipper",
        }
        if failed_hook is not None:
            item["failed_hook"] = failed_hook
        with self._lock:
            self._queue.append(item)
            while len(self._queue) > self.max_queue:
                self._queue.pop(0)
                self._dropped += 1
            self._updated = time.time()
        return False, "queue"

    def _drain_pet_queue(self, frame=None):
        hook = self._pet_hook(frame)
        if not callable(hook):
            return 0
        delivered = 0
        while True:
            hook_id = id(hook)
            with self._lock:
                index = None
                for position, item in enumerate(self._queue):
                    if not (isinstance(item, dict) and item.get("kind") == "pet"):
                        continue
                    if item.get("failed_hook") == hook_id:
                        continue
                    index = position
                    break
                if index is None:
                    break
                item = self._queue.pop(index)
            action_name = _clean_token(item.get("action", ""), 16)
            if action_name not in _PET_EVENT_TYPES:
                continue
            result, error = self._call_pet_hook(hook, action_name)
            if error is None and _pet_result_ok(result):
                with self._lock:
                    self._delivered += 1
                    self._updated = time.time()
                delivered += 1
            else:
                with self._lock:
                    item["failed_hook"] = hook_id
                    insert_at = min(index, len(self._queue))
                    self._queue.insert(insert_at, item)
                    self._updated = time.time()
                break
        return delivered



def _first_present(mapping, *keys):
    """First value whose key exists and is not an empty string."""
    if not isinstance(mapping, dict):
        return None
    for key in keys:
        if key in mapping:
            value = mapping.get(key)
            if value is None:
                continue
            if isinstance(value, str) and not value.strip():
                continue
            return value
    return None


def _looks_int(value):
    try:
        int(str(value).strip())
        return True
    except (TypeError, ValueError):
        return False


def _positional_fields(fields):
    """Fields that are not key=value pairs (positional arguments)."""
    return [field for field in (fields or []) if field and "=" not in field]


def _parse_ok(value):
    """True/False for ok flags (1/0, ok/err, true/false); None when unknown."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value or "").strip().lower()
    if text in ("1", "true", "yes", "ok", "ack", "done", "success", "on"):
        return True
    if text in ("0", "false", "no", "err", "error", "fail", "failed", "nack", "off"):
        return False
    return None


_ACTIVE_PLUGIN = None


def lib_flipper_action(action, payload=None, plugin=None, source=None):
    """Module-level action entry point (uses the running plugin by default).

    Accepts (action, payload=None, plugin=None, source=None) or
    (plugin, action, payload).
    """
    if isinstance(action, FlipperPlugin):
        plugin, action, payload = action, payload, plugin
    target = plugin if plugin is not None else _ACTIVE_PLUGIN
    now = time.time()
    src = _clean_text(source, 16) or "api"
    if target is None:
        return {
            "ok": False,
            "action": _clean_text(action, 40),
            "message": "flipper bridge not running",
            "id": "",
            "queued": False,
            "ts": now,
            "source": src,
        }
    try:
        if source is not None:
            return target.action(action, payload, source=source)
        return target.action(action, payload)
    except Exception as exc:
        return {
            "ok": False,
            "action": _clean_text(action, 40),
            "message": _clean_text(exc, 120) or "action failed",
            "id": "",
            "queued": False,
            "ts": now,
            "source": src,
        }


def flipper_action(action, payload=None, source=None):
    """Module-level alias of lib_flipper_action for the active bridge."""
    return lib_flipper_action(action, payload, source=source)


Plugin = FlipperPlugin  # type: ignore[misc]

__all__ = [
    "ACTIONS",
    "BleTransport",
    "DEFAULTS",
    "FlipperPlugin",
    "HELLO_LINE",
    "MockTransport",
    "PLUGIN_NAME",
    "Plugin",
    "PROTOCOL_VERSION",
    "SerialTransport",
    "TransportError",
    "flipper_action",
    "lib_flipper_action",
    "normalize_action",
    "open_transport",
    "parse_flipper_line",
    "serial_candidates",
]
