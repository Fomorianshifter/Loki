"""Tests for plugins/flipper.py + tools/flipper_mock.py (Loki <-> Flipper bridge)."""

import importlib.util
import json
import os
import select
import subprocess
import sys
import threading
import time
import types
import unittest
from collections import deque
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
FLIPPER_PATH = ROOT / "plugins" / "flipper.py"
MOCK_PATH = ROOT / "tools" / "flipper_mock.py"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def wait_until(predicate, timeout=3.0, interval=0.005):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if predicate():
                return True
        except Exception:
            pass
        time.sleep(interval)
    try:
        return bool(predicate())
    except Exception:
        return False


class _FakeLoki:
    def __init__(self, shared=None, config=None, ui=None, web_ui=None):
        self.shared_state = shared if shared is not None else {}
        self.config = config or {}
        self.ui = ui
        self.web_ui = web_ui


class FakeTransport:
    """Scriptable serial transport: records writes, feeds canned lines."""

    kind = "usb"

    def __init__(self, port="/dev/ttyACM0"):
        self.port = port
        self.written = []
        self.incoming = deque()
        self.closed = False
        self.close_count = 0
        self.read_error = None
        self.write_error = None
        self.on_command = None

    def write(self, data):
        if self.write_error is not None:
            raise self.write_error
        if self.closed:
            raise OSError("transport closed")
        text = data.decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else str(data)
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            self.written.append(line)
            if callable(self.on_command):
                for reply in (self.on_command(line) or []):
                    self.feed(reply)

    def feed(self, line):
        if isinstance(line, (bytes, bytearray)):
            data = bytes(line)
        else:
            data = str(line).encode("utf-8")
        if not data.endswith(b"\n"):
            data += b"\n"
        self.incoming.append(data)

    def readline(self):
        if self.read_error is not None:
            raise self.read_error
        if self.incoming:
            return self.incoming.popleft()
        return b""

    def close(self):
        self.closed = True
        self.close_count += 1


def _reply_ack(line):
    """Default FAP-style responder for FakeTransport.on_command."""
    parts = line.split("|")
    if parts[:1] == ["LOKI"]:
        parts = parts[1:]
    if not parts:
        return []
    if parts[0] == "HELLO":
        return ["LOKI|HELLO|1|Flipper Zero 1.0.0|loki_companion 1.0.0|87"]
    if parts[0] == "CMD":
        cmd_id = parts[1] if len(parts) > 1 else ""
        action = parts[2] if len(parts) > 2 else ""
        replies = ["LOKI|ACK|%s|ok|%s ack" % (cmd_id, action)]
        if action == "feed":
            replies.append("LOKI|EVENT|feed")
        return replies
    return []


class FlipperTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fl = _load("loki_flipper_test_mod", FLIPPER_PATH)
        cls.mock = _load("loki_flipper_mock_test_mod", MOCK_PATH)

    def make_plugin(self, config=None, shared=None):
        plugin = self.fl.FlipperPlugin(config or {})
        loki = _FakeLoki(shared if shared is not None else {})
        plugin.on_start(loki)
        self.addCleanup(plugin.on_stop)
        return plugin, loki.shared_state


# ---------------------------------------------------------------------------
# protocol parsing


class ProtocolParserTests(FlipperTestBase):
    def test_parse_hello_status_ack_event_positions_and_kv(self):
        hello = self.fl.parse_flipper_line(b"LOKI|HELLO|1|Flipper Zero 1.0.0|loki_companion 1.0|87\r\n")
        self.assertEqual(hello["kind"], "HELLO")
        self.assertEqual(hello["fields"][:4], ["1", "Flipper Zero 1.0.0", "loki_companion 1.0", "87"])
        status = self.fl.parse_flipper_line("LOKI|STATUS|scanning|64|loki_companion")
        self.assertEqual(status["kind"], "STATUS")
        self.assertEqual(status["fields"], ["scanning", "64", "loki_companion"])
        ack = self.fl.parse_flipper_line("LOKI|ACK|7|ok|scan ack")
        self.assertEqual((ack["kind"], ack["fields"]), ("ACK", ["7", "ok", "scan ack"]))
        event = self.fl.parse_flipper_line("LOKI|EVENT|nfc|uid=04A1B2|kind=mifare")
        self.assertEqual(event["kind"], "EVENT")
        self.assertEqual(event["fields"], ["nfc", "uid=04A1B2", "kind=mifare"])
        self.assertEqual(event["kv"], {"uid": "04A1B2", "kind": "mifare"})
        kv_hello = self.fl.parse_flipper_line("LOKI|HELLO|proto=1|firmware=Fw 1.0|app=Loki|battery=55")
        self.assertEqual(kv_hello["kv"]["firmware"], "Fw 1.0")
        self.assertEqual(kv_hello["kv"]["battery"], "55")

    def test_parser_accepts_bare_kinds_lowercase_bytes_and_crlf(self):
        self.assertEqual(self.fl.parse_flipper_line("hello|1|fw|app|90")["kind"], "HELLO")
        self.assertEqual(self.fl.parse_flipper_line("loki|status|idle|50|app")["kind"], "STATUS")
        self.assertEqual(self.fl.parse_flipper_line(b"STATUS|idle|50|app\n")["fields"][0], "idle")
        self.assertEqual(self.fl.parse_flipper_line("ACK|3|ok|")["fields"][0], "3")
        self.assertEqual(self.fl.parse_flipper_line("EVENT|feed")["fields"], ["feed"])
        self.assertEqual(self.fl.parse_flipper_line("ping")["kind"], "PING")

    def test_parser_rejects_blank_garbage_unknown_kinds_and_oversized_lines(self):
        for junk in ("", "   ", b"", b"\r\n", "garbage", "LOKI|NOPE|x", "FOO|bar", None, 1234, b"\x00\x00"):
            self.assertIsNone(self.fl.parse_flipper_line(junk), repr(junk))
        self.assertIsNone(self.fl.parse_flipper_line("LOKI|EVENT|" + "x" * 4000))
        self.assertIsNotNone(self.fl.parse_flipper_line("LOKI|EVENT|" + "x" * 100))

    def test_normalize_action_aliases_and_unknowns(self):
        fl = self.fl
        self.assertEqual(fl.normalize_action("SCAN"), "scan")
        self.assertEqual(fl.normalize_action(" sub-ghz "), "subghz")
        self.assertEqual(fl.normalize_action("ir"), "ir")
        self.assertEqual(fl.normalize_action("infrared"), "ir")
        self.assertEqual(fl.normalize_action("state"), "status")
        for name in ("scan", "subghz", "nfc", "ir", "rfid", "feed", "play", "sync", "status", "ping"):
            self.assertEqual(fl.normalize_action(name), name)
        self.assertIsNone(fl.normalize_action("explode"))
        self.assertIsNone(fl.normalize_action(None))
        self.assertIsNone(fl.normalize_action(42))
        self.assertEqual(list(fl.ACTIONS), ["scan", "subghz", "nfc", "ir", "rfid", "feed", "play", "sync", "status", "ping"])

    def test_encode_payload_strips_pipes_newlines_and_is_json_safe(self):
        fl = self.fl
        self.assertEqual(fl._encode_payload(None), "")
        self.assertEqual(fl._encode_payload("a|b\nc\r"), "a/b c")
        encoded = fl._encode_payload({"uid": "a|b", "nan": float("nan"), "obj": object(), "set": {1}})
        self.assertNotIn("|", encoded)
        decoded = json.loads(encoded)
        self.assertEqual(decoded["uid"], "a|b")
        self.assertIsNone(decoded["nan"])
        self.assertEqual(decoded["set"], [1])
        self.assertIsInstance(decoded["obj"], str)
        # the pipe escape is JSON-valid and round-trips to the original text
        self.assertEqual(json.loads(fl._encode_payload({"s": "x|y"}))["s"], "x|y")


# ---------------------------------------------------------------------------
# config, discovery, module exports


class FlipperConfigTests(FlipperTestBase):
    def test_defaults_match_contract(self):
        plugin = self.fl.FlipperPlugin({})
        self.assertTrue(plugin.enabled)
        self.assertEqual(plugin.port, "auto")
        self.assertEqual(plugin.baud, 115200)
        self.assertEqual(plugin.transport_mode, "auto")
        self.assertAlmostEqual(plugin.poll_interval, 0.25)
        self.assertAlmostEqual(plugin.reconnect_seconds, 5.0)
        self.assertEqual(plugin.event_limit, 64)
        self.assertFalse(plugin.mock)
        snap = plugin.state
        for key in (
            "connected", "transport", "port", "firmware", "battery", "app", "state",
            "last_event", "events_count", "event_types", "queue_len", "actions",
            "last_action", "error",
        ):
            self.assertIn(key, snap)
        self.assertFalse(snap["connected"])
        self.assertEqual(snap["state"], "offline")
        self.assertEqual(snap["actions"], list(self.fl.ACTIONS))
        self.assertEqual(snap["queue_len"], 0)
        self.assertEqual(snap["events_count"], 0)
        json.dumps(snap, allow_nan=False)

    def test_bad_config_values_fall_back_and_clamp(self):
        plugin = self.fl.FlipperPlugin({
            "baud": "not-a-number",
            "transport": "carrier-pigeon",
            "poll_interval": -5,
            "reconnect_seconds": "abc",
            "event_limit": 0,
            "mock": "yes",
            "port": "",
        })
        self.assertEqual(plugin.baud, 115200)
        self.assertEqual(plugin.transport_mode, "auto")
        self.assertGreater(plugin.poll_interval, 0)
        self.assertAlmostEqual(plugin.reconnect_seconds, 5.0)
        self.assertEqual(plugin.event_limit, 1)
        self.assertTrue(plugin.mock)
        self.assertEqual(plugin.port, "auto")
        tiny = self.fl.FlipperPlugin({"event_limit": 10 ** 6, "poll_interval": 10 ** 6, "reconnect_seconds": 10 ** 9})
        self.assertEqual(tiny.event_limit, 1000)
        self.assertEqual(tiny.poll_interval, 60.0)
        self.assertEqual(tiny.reconnect_seconds, 3600.0)

    def test_discover_plugins_finds_flipper_and_instantiate_honours_enabled(self):
        import main

        modules = main.discover_plugins()
        self.assertIn("flipper", modules)
        self.assertTrue(callable(getattr(modules["flipper"], "Plugin", None)))
        cfg = {"plugins": {}}
        instances = main.instantiate_plugins({"flipper": self.fl}, cfg)
        self.assertIn("flipper", instances)
        self.assertIsInstance(instances["flipper"], self.fl.FlipperPlugin)
        off = main.instantiate_plugins({"flipper": self.fl}, {"plugins": {"flipper": {"enabled": False}}})
        self.assertNotIn("flipper", off)
        configured = main.instantiate_plugins(
            {"flipper": self.fl},
            {"plugins": {"flipper": {"port": "/dev/ttyACM7", "baud": 9600, "mock": True}}},
        )["flipper"]
        self.assertEqual(configured.port, "/dev/ttyACM7")
        self.assertEqual(configured.baud, 9600)
        self.assertTrue(configured.mock)

    def test_module_level_helpers_are_callable_and_safe_without_plugin(self):
        fl = self.fl
        self.assertTrue(callable(fl.lib_flipper_action))
        self.assertTrue(callable(fl.flipper_action))
        old = fl._ACTIVE_PLUGIN
        fl._ACTIVE_PLUGIN = None
        try:
            result = fl.flipper_action("scan")
            self.assertFalse(result["ok"])
            self.assertEqual(result["action"], "scan")
            json.dumps(result, allow_nan=False)
        finally:
            fl._ACTIVE_PLUGIN = old
        plugin = fl.FlipperPlugin({})
        try:
            fl._ACTIVE_PLUGIN = plugin
            res = fl.lib_flipper_action("ping")
            self.assertTrue(res["ok"])
            self.assertEqual(res["action"], "ping")
            self.assertTrue(res["queued"])
        finally:
            fl._ACTIVE_PLUGIN = old
        bad = fl.lib_flipper_action("attack", 1, plugin=object())
        self.assertFalse(bad["ok"])


# ---------------------------------------------------------------------------
# happy path with the mock device


class FlipperHappyPathTests(FlipperTestBase):
    def _start_mock(self, **config):
        device = self.mock.MockFlipperDevice()
        cfg = {"mock": True, "mock_device": device, "poll_interval": 0.01, "reconnect_seconds": 0.02}
        cfg.update(config)
        plugin, shared = self.make_plugin(cfg)
        self.assertTrue(wait_until(lambda: plugin.snapshot()["connected"]), "mock device never connected")
        return plugin, shared, device

    def test_hello_fills_identity_and_snapshot(self):
        plugin, shared, device = self._start_mock()
        snap = plugin.snapshot()
        self.assertTrue(snap["connected"])
        self.assertEqual(snap["transport"], "mock")
        self.assertEqual(snap["port"], "mock://flipper")
        self.assertEqual(snap["firmware"], "Flipper Zero 1.0.0")
        self.assertEqual(snap["app"], "loki_companion 1.0.0")
        self.assertEqual(snap["battery"], 87)
        self.assertEqual(snap["state"], "idle")
        self.assertEqual(snap["error"], "")
        self.assertIn("LOKI|HELLO|1|loki", device.written)
        plugin.on_tick(shared)
        self.assertTrue(shared["flipper"]["connected"])
        json.dumps(shared["flipper"], allow_nan=False)

    def test_command_send_ack_and_auto_event(self):
        plugin, shared, device = self._start_mock()
        result = plugin.action("scan")
        self.assertTrue(result["ok"])
        self.assertEqual(result["action"], "scan")
        self.assertFalse(result["queued"])
        self.assertEqual(result["id"], "1")
        self.assertTrue(wait_until(lambda: "LOKI|CMD|1|scan|" in device.written))
        self.assertTrue(wait_until(lambda: plugin.snapshot()["last_ack"] is not None))
        snap = plugin.snapshot()
        self.assertEqual(snap["last_ack"]["id"], "1")
        self.assertTrue(snap["last_ack"]["ok"])
        self.assertEqual(snap["last_action"]["acked"], True)
        self.assertEqual(snap["event_types"].get("scan"), 1)
        self.assertEqual(snap["last_event"]["type"], "scan")
        self.assertEqual(snap["last_event"]["networks"], "3")
        plugin.on_tick(shared)
        self.assertEqual([event["type"] for event in shared["flipper_events"]], ["scan"])
        self.assertEqual(shared["flipper"]["events_count"], 1)
        self.assertEqual(len(shared["flipper"]["actions"]), 10)

    def test_feed_event_routes_once_to_pet_action(self):
        plugin, shared, device = self._start_mock()
        calls = []

        def hook(action, source="api"):
            calls.append((action, source))
            return {"ok": True, "action": action}

        shared["pet_action"] = hook
        result = plugin.action("feed")
        self.assertTrue(result["ok"])
        self.assertTrue(wait_until(lambda: calls == [("feed", "flipper")]))
        self.assertTrue(wait_until(lambda: plugin.snapshot()["delivered_pet"] == 1))
        snap = plugin.snapshot()
        self.assertEqual(snap["queue_len"], 0)
        self.assertEqual(snap["last_event"]["type"], "feed")
        self.assertTrue(snap["last_event"]["delivered"])
        self.assertEqual(snap["last_event"]["via"], "hook")
        self.assertFalse(snap["last_event"]["queued"])
        loop = shared["flipper_queue"]
        self.assertEqual(loop, [])
        for _ in range(3):
            plugin.on_tick(shared)
        time.sleep(0.05)
        self.assertEqual(calls, [("feed", "flipper")])
        plugin.on_tick(shared)
        events = [event for event in shared["flipper_events"] if event["type"] == "feed"]
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0]["delivered"])
        self.assertFalse(events[0]["queued"])

    def test_play_event_and_pet_alias_route_once(self):
        plugin, shared, device = self._start_mock()
        calls = []
        shared["pet_action"] = lambda action: calls.append(action) or {"ok": True}
        device.queue_event("play")
        device.queue_event("pet", action="feed")
        self.assertTrue(wait_until(lambda: calls == ["play", "feed"]))
        snap = plugin.snapshot()
        self.assertEqual(snap["delivered_pet"], 2)
        self.assertEqual(snap["queue_len"], 0)
        self.assertEqual(snap["event_types"].get("play"), 1)
        self.assertEqual(snap["event_types"].get("feed"), 1)
        plugin.on_tick(shared)
        time.sleep(0.03)
        self.assertEqual(calls, ["play", "feed"])

    def test_events_bounded_newest_event_limit(self):
        plugin, shared, device = self._start_mock(event_limit=4)
        for index in range(10):
            device.queue_event("nfc", uid="UID%02d" % index)
        self.assertTrue(wait_until(lambda: plugin.snapshot()["events_count"] == 10))
        plugin.on_tick(shared)
        events = shared["flipper_events"]
        self.assertEqual(len(events), 4)
        self.assertEqual([event["uid"] for event in events], ["UID06", "UID07", "UID08", "UID09"])
        snap = shared["flipper"]
        self.assertEqual(snap["events_count"], 10)
        self.assertEqual(snap["event_types"]["nfc"], 10)
        self.assertEqual(snap["last_event"]["uid"], "UID09")

    def test_stop_joins_thread_and_closes_transport(self):
        plugin, shared, device = self._start_mock()
        thread = plugin._thread
        self.assertTrue(thread.is_alive())
        plugin.on_stop()
        self.assertFalse(thread.is_alive())
        self.assertFalse(plugin.snapshot()["connected"])
        self.assertFalse(plugin.snapshot()["thread_alive"])
        self.assertEqual(plugin.snapshot()["state"], "offline")
        self.assertTrue(device.closed)
        plugin.on_stop()  # idempotent


# ---------------------------------------------------------------------------
# offline queue and reconnect


class FlipperOfflineQueueTests(FlipperTestBase):
    def _offline_plugin(self, **config):
        cfg = {
            "poll_interval": 0.01,
            "reconnect_seconds": 0.03,
            "max_queue": 8,
            "transport": "auto",
            "port": "auto",
        }
        cfg.update(config)
        patcher = mock.patch.object(self.fl, "serial_candidates", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        return self.make_plugin(cfg)

    def test_action_while_offline_queues_and_replays_on_reconnect(self):
        plugin, shared = self._offline_plugin()
        self.assertTrue(wait_until(lambda: "no Flipper" in plugin.snapshot()["error"]))
        snap = plugin.snapshot()
        self.assertFalse(snap["connected"])
        self.assertEqual(snap["transport"], "none")
        first = plugin.action("nfc", {"uid": "04A1", "kind": "mifare"})
        second = plugin.action("ping")
        self.assertTrue(first["ok"])
        self.assertTrue(first["queued"])
        self.assertEqual(first["id"], "1")
        self.assertTrue(second["queued"])
        self.assertEqual(second["id"], "2")
        plugin.on_tick(shared)
        self.assertEqual(shared["flipper"]["queue_len"], 2)
        queue = shared["flipper_queue"]
        self.assertEqual([item["kind"] for item in queue], ["command", "command"])
        self.assertEqual([item["action"] for item in queue], ["nfc", "ping"])
        self.assertEqual(queue[0]["payload"], {"uid": "04A1", "kind": "mifare"})
        self.assertEqual(plugin.snapshot()["last_action"]["action"], "ping")

        transport = FakeTransport("/dev/ttyACM0")

        def factory(kind, target="", baud=115200, mock_device=None):
            self.assertEqual(kind, "usb")
            return transport

        with mock.patch.object(self.fl, "serial_candidates", return_value=["/dev/ttyACM0"]), \
                mock.patch.object(self.fl, "open_transport", side_effect=factory):
            self.assertTrue(wait_until(lambda: plugin.snapshot()["connected"]))
            self.assertTrue(wait_until(lambda: plugin.snapshot()["queue_len"] == 0))
            self.assertTrue(wait_until(lambda: len(transport.written) >= 3))
        self.assertEqual(transport.written[0], "LOKI|HELLO|1|loki")
        self.assertEqual(transport.written[1], 'LOKI|CMD|1|nfc|{"kind":"mifare","uid":"04A1"}')
        self.assertEqual(transport.written[2], "LOKI|CMD|2|ping|")
        snap = plugin.snapshot()
        self.assertEqual(snap["queue_len"], 0)
        self.assertEqual(snap["replayed"], 2)
        self.assertEqual(snap["reconnects"], 0)  # first successful connection
        self.assertEqual(snap["port"], "/dev/ttyACM0")
        self.assertEqual(snap["transport"], "usb")
        self.assertEqual(plugin.snapshot()["error"], "")
        self.assertEqual(shared["flipper_queue"], [])

    def test_unknown_action_returns_not_ok_and_does_not_queue(self):
        plugin, shared = self._offline_plugin()
        result = plugin.action("explode", {"x": 1})
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "unknown action")
        self.assertEqual(plugin.snapshot()["queue_len"], 0)
        sub = plugin.action("sub-ghz", "freq=43392")
        self.assertTrue(sub["ok"])
        self.assertEqual(sub["action"], "subghz")
        self.assertTrue(sub["queued"])
        plugin.on_tick(shared)
        self.assertEqual([item["action"] for item in shared["flipper_queue"]], ["subghz"])
        self.assertIsNone(plugin._last_action.get("acked"))

    def test_explicit_port_is_used_for_usb(self):
        opened = []

        def factory(kind, target="", baud=115200, mock_device=None):
            opened.append((kind, target, baud))
            return FakeTransport(target)

        config = {"port": "/dev/ttyACM9", "transport": "usb", "poll_interval": 0.01, "reconnect_seconds": 0.02}
        with mock.patch.object(self.fl, "open_transport", side_effect=factory):
            plugin, shared = self.make_plugin(config)
            self.assertTrue(wait_until(lambda: plugin.snapshot()["connected"]))
        self.assertEqual(opened[0], ("usb", "/dev/ttyACM9", 115200))
        self.assertEqual(plugin.snapshot()["port"], "/dev/ttyACM9")
        self.assertEqual(plugin.snapshot()["transport"], "usb")

    def test_read_error_disconnects_and_next_connection_replays(self):
        first = FakeTransport("/dev/ttyACM0")
        second = FakeTransport("/dev/ttyACM0")
        transports = deque([first, second])

        def factory(kind, target="", baud=115200, mock_device=None):
            return transports.popleft() if transports else FakeTransport(target)

        with mock.patch.object(self.fl, "serial_candidates", return_value=["/dev/ttyACM0"]), \
                mock.patch.object(self.fl, "open_transport", side_effect=factory):
            plugin, shared = self.make_plugin({"poll_interval": 0.01, "reconnect_seconds": 0.02})
            self.assertTrue(wait_until(lambda: plugin.snapshot()["connected"]))
            self.assertTrue(wait_until(lambda: first.written[:1] == ["LOKI|HELLO|1|loki"]))
            first.read_error = OSError("device unplugged")
            self.assertTrue(wait_until(lambda: not plugin.snapshot()["connected"]))
            self.assertTrue(first.closed)
            self.assertIn("device unplugged", plugin.snapshot()["error"])
            self.assertEqual(plugin.snapshot()["state"], "offline")
            queued = plugin.action("ir", "code=0x20DF")
            self.assertTrue(queued["queued"])
            self.assertTrue(wait_until(lambda: plugin.snapshot()["connected"]))
            self.assertTrue(wait_until(lambda: len(second.written) >= 2))
        self.assertEqual(second.written[0], "LOKI|HELLO|1|loki")
        self.assertTrue(second.written[1].startswith("LOKI|CMD|1|ir|"))
        self.assertEqual(plugin.snapshot()["reconnects"], 1)
        self.assertEqual(plugin.snapshot()["replayed"], 1)
        self.assertEqual(plugin.snapshot()["queue_len"], 0)

    def test_backoff_doubles_and_caps(self):
        plugin = self.fl.FlipperPlugin({"reconnect_seconds": 5.0})
        plugin._fail_count = 1
        self.assertEqual(plugin._backoff(), 5.0)
        plugin._fail_count = 2
        self.assertEqual(plugin._backoff(), 10.0)
        plugin._fail_count = 3
        self.assertEqual(plugin._backoff(), 20.0)
        plugin._fail_count = 4
        self.assertEqual(plugin._backoff(), 40.0)
        plugin._fail_count = 9
        self.assertEqual(plugin._backoff(), 40.0)
        plugin._fail_count = 1
        plugin.reconnect_seconds = 0.05
        self.assertEqual(plugin._backoff(), 0.05)

    def test_queue_is_bounded_newest_kept(self):
        plugin, shared = self._offline_plugin(max_queue=2)
        plugin.action("scan")
        plugin.action("nfc")
        plugin.action("ping")
        snap = plugin.snapshot()
        self.assertEqual(snap["queue_len"], 2)
        self.assertEqual(snap["dropped"], 1)
        plugin.on_tick(shared)
        self.assertEqual([item["id"] for item in shared["flipper_queue"]], ["2", "3"])

    def test_queue_adopts_existing_list_from_shared_state(self):
        shared = {"flipper_queue": [{"kind": "command", "id": "9", "action": "scan", "payload": None, "ts": 1.0}]}
        patcher = mock.patch.object(self.fl, "serial_candidates", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        plugin, shared = self.make_plugin(
            {"poll_interval": 0.05, "reconnect_seconds": 1.0}, shared=shared
        )
        self.assertIs(shared["flipper_queue"], plugin._queue)
        self.assertEqual(plugin.snapshot()["queue_len"], 1)
        frame = {}
        plugin.on_tick(frame)
        self.assertIs(frame["flipper_queue"], plugin._queue)
        self.assertIs(frame["flipper_queue"], shared["flipper_queue"])

    def test_ble_needs_address_and_reports_missing_bleak(self):
        plugin = self.fl.FlipperPlugin({"transport": "ble", "ble_address": ""})
        with self.assertRaises(self.fl.TransportError) as caught:
            plugin._resolve_transport()
        self.assertIn("ble_address", str(caught.exception))
        with mock.patch.object(self.fl, "serial_candidates", return_value=[]):
            plugin2 = self.fl.FlipperPlugin({"transport": "auto", "ble_address": "AA:BB:CC:DD:EE:FF"})
            self.assertEqual(plugin2._resolve_transport(), ("ble", "AA:BB:CC:DD:EE:FF"))
        opened = []
        with mock.patch.object(self.fl, "open_transport", side_effect=lambda *a, **k: (_ for _ in ()).throw(self.fl.TransportError("BLE transport needs the bleak package"))):
            plugin3, shared = self.make_plugin(
                {"transport": "ble", "ble_address": "AA:BB:CC:DD:EE:FF", "poll_interval": 0.01, "reconnect_seconds": 0.02}
            )
            self.assertTrue(wait_until(lambda: "bleak" in plugin3.snapshot()["error"]))
            self.assertFalse(plugin3.snapshot()["connected"])
            plugin3.on_stop()

    def test_serial_candidates_reports_list(self):
        ports = self.fl.serial_candidates()
        self.assertIsInstance(ports, list)
        for port in ports:
            self.assertIsInstance(port, str)

    def test_serial_candidates_puts_a_flipper_port_first(self):
        class _P:
            def __init__(self, device, vid, description=""):
                self.device = device
                self.vid = vid
                self.pid = 0x5740
                self.description = description
                self.manufacturer = ""
                self.product = ""
                self.name = device

        fake = [_P("COM3", 0x057E), _P("COM7", 0x0483)]
        with mock.patch("serial.tools.list_ports.comports", return_value=fake), \
                mock.patch.object(self.fl.glob, "glob", return_value=[]):
            ports = self.fl.serial_candidates()
        self.assertEqual(ports[0], "COM7")
        self.assertIn("COM3", ports)

    def test_serial_candidates_by_description_and_no_duplicates(self):
        class _P:
            def __init__(self, device, vid, description=""):
                self.device = device
                self.vid = vid
                self.pid = 0
                self.description = description
                self.manufacturer = ""
                self.product = ""
                self.name = device

        fake = [_P("COM3", 0x057E, "USB Serial Device"), _P("COM4", 0x9999, "Flipper Zero CDC")]
        with mock.patch("serial.tools.list_ports.comports", return_value=fake), \
                mock.patch.object(self.fl.glob, "glob", return_value=[]):
            ports = self.fl.serial_candidates()
        self.assertEqual(ports, ["COM4", "COM3"])

    def test_auto_port_resolves_to_the_flipper_port_not_another_board(self):
        plugin = self.fl.FlipperPlugin({"enabled": True, "port": "auto"})
        with mock.patch.object(self.fl, "serial_candidates", return_value=["COM7", "COM3"]):
            self.assertEqual(plugin._resolve_transport(), ("usb", "COM7"))

    def test_ignore_ports_skips_the_marauder_port(self):
        plugin = self.fl.FlipperPlugin({"enabled": True, "port": "auto", "ignore_ports": ["COM3"]})
        with mock.patch.object(self.fl, "serial_candidates", return_value=["COM3", "COM7"]):
            self.assertEqual(plugin._resolve_transport(), ("usb", "COM7"))
        with mock.patch.object(self.fl, "serial_candidates", return_value=["COM3"]):
            with self.assertRaises(self.fl.TransportError) as caught:
                plugin._resolve_transport()
            self.assertIn("ignored COM3", str(caught.exception))

    def test_ignore_ports_accepts_a_comma_string_and_ignores_case(self):
        plugin = self.fl.FlipperPlugin(
            {"enabled": True, "transport": "usb", "port": "auto", "ignore_ports": "com3, COM4"}
        )
        self.assertEqual(plugin.ignore_ports, ("com3", "COM4"))
        with mock.patch.object(self.fl, "serial_candidates", return_value=["COM3", "COM4", "COM5"]):
            self.assertEqual(plugin._resolve_transport(), ("usb", "COM5"))

    def test_bogus_serial_port_raises_transport_error(self):
        with self.assertRaises(self.fl.TransportError):
            self.fl.SerialTransport("/definitely/not/a/serial/port", 115200)


# ---------------------------------------------------------------------------
# feed/play hand-off without a live thread


class FlipperPetHandoffTests(FlipperTestBase):
    def _unit_plugin(self, shared=None):
        plugin = self.fl.FlipperPlugin({"enabled": True})
        plugin._root = shared if isinstance(shared, dict) else {}
        return plugin

    def test_feed_event_calls_hook_once_and_not_queue(self):
        calls = []
        shared = {"pet_action": lambda action, source="api": calls.append((action, source)) or {"ok": True}}
        plugin = self._unit_plugin(shared)
        plugin.handle_line("LOKI|EVENT|feed")
        self.assertEqual(calls, [("feed", "flipper")])
        self.assertEqual(plugin.snapshot()["queue_len"], 0)
        self.assertEqual(plugin.snapshot()["delivered_pet"], 1)
        event = plugin.snapshot()["last_event"]
        self.assertEqual(event["type"], "feed")
        self.assertTrue(event["delivered"])
        self.assertFalse(event["queued"])
        self.assertEqual(event["via"], "hook")
        plugin.handle_line("LOKI|EVENT|play")
        self.assertEqual(calls, [("feed", "flipper"), ("play", "flipper")])
        self.assertEqual(plugin.snapshot()["delivered_pet"], 2)
        self.assertEqual(plugin.snapshot()["queue_len"], 0)

    def test_feed_event_without_hook_queues_then_drains_on_tick(self):
        shared = {}
        plugin = self._unit_plugin(shared)
        plugin.handle_line("LOKI|EVENT|feed")
        snap = plugin.snapshot()
        self.assertEqual(snap["queue_len"], 1)
        self.assertEqual(snap["delivered_pet"], 0)
        event = snap["last_event"]
        self.assertFalse(event["delivered"])
        self.assertTrue(event["queued"])
        self.assertEqual(event["via"], "queue")
        frame = {}
        plugin.on_tick(frame)
        self.assertEqual(len(frame["flipper_queue"]), 1)
        item = frame["flipper_queue"][0]
        self.assertEqual(item["kind"], "pet")
        self.assertEqual(item["action"], "feed")
        self.assertEqual(item["source"], "flipper")
        self.assertEqual(frame["flipper"]["queue_len"], 1)
        calls = []
        shared["pet_action"] = lambda action: calls.append(action) or {"ok": True}
        frame2 = {}
        plugin.on_tick(frame2)
        self.assertEqual(calls, ["feed"])
        self.assertEqual(frame2["flipper_queue"], [])
        self.assertEqual(plugin.snapshot()["queue_len"], 0)
        self.assertEqual(plugin.snapshot()["delivered_pet"], 1)
        plugin.on_tick(frame2)
        plugin.on_tick(frame2)
        self.assertEqual(calls, ["feed"])

    def test_hook_only_in_frame_is_used_by_tick(self):
        plugin = self._unit_plugin({})
        plugin.handle_line("LOKI|EVENT|play")
        self.assertEqual(plugin.snapshot()["queue_len"], 1)
        calls = []
        frame = {"pet_action": lambda action, source="api": calls.append((action, source)) or {"ok": True}}
        plugin.on_tick(frame)
        self.assertEqual(calls, [("play", "flipper")])
        self.assertEqual(plugin.snapshot()["queue_len"], 0)

    def test_hook_refusal_queues_and_same_hook_is_not_asked_twice(self):
        calls = []

        def refusing(action, source="api"):
            calls.append(action)
            return {"ok": False, "error": "busy"}

        shared = {"pet_action": refusing}
        plugin = self._unit_plugin(shared)
        plugin.handle_line("LOKI|EVENT|feed")
        self.assertEqual(calls, ["feed"])
        snap = plugin.snapshot()
        self.assertEqual(snap["queue_len"], 1)
        self.assertFalse(snap["last_event"]["delivered"])
        self.assertTrue(snap["last_event"]["queued"])
        frame = {}
        plugin.on_tick(frame)
        self.assertEqual(calls, ["feed"])  # the same hook object is not asked again
        self.assertEqual(len(frame["flipper_queue"]), 1)
        delivered = []
        shared["pet_action"] = lambda action, source="api": delivered.append(action) or {"ok": True}
        frame2 = {}
        plugin.on_tick(frame2)
        self.assertEqual(delivered, ["feed"])
        self.assertEqual(frame2["flipper_queue"], [])
        self.assertEqual(plugin.snapshot()["delivered_pet"], 1)

    def test_hook_raising_queues_and_new_hook_drains_once(self):
        calls = []

        def broken(action):
            calls.append(action)
            raise RuntimeError("pet handler exploded")

        shared = {"pet_action": broken}
        plugin = self._unit_plugin(shared)
        plugin.handle_line("LOKI|EVENT|play")
        self.assertEqual(calls, ["play"])
        self.assertEqual(plugin.snapshot()["queue_len"], 1)
        frame = {}
        plugin.on_tick(frame)
        self.assertEqual(calls, ["play"])  # no retry against the same broken hook
        self.assertEqual(len(frame["flipper_queue"]), 1)
        good = []
        shared["pet_action"] = lambda action: good.append(action) or {"ok": True}
        plugin.on_tick({})
        self.assertEqual(good, ["play"])
        self.assertEqual(plugin.snapshot()["queue_len"], 0)

    def test_pet_alias_event_and_one_argument_hook(self):
        calls = []
        shared = {"pet_action": lambda action: calls.append(action) or {"ok": True}}
        plugin = self._unit_plugin(shared)
        plugin.handle_line("LOKI|EVENT|pet|action=play")
        plugin.handle_line("LOKI|EVENT|feed|source=fap")
        self.assertEqual(calls, ["play", "feed"])
        snap = plugin.snapshot()
        self.assertEqual(snap["event_types"].get("play"), 1)
        self.assertEqual(snap["event_types"].get("feed"), 1)
        self.assertEqual(snap["queue_len"], 0)

    def test_event_flags_survive_publish(self):
        shared = {}
        plugin = self._unit_plugin(shared)
        plugin.handle_line("LOKI|EVENT|feed")
        frame = {}
        plugin.on_tick(frame)
        self.assertEqual(len(frame["flipper_events"]), 1)
        event = frame["flipper_events"][0]
        self.assertEqual(event["type"], "feed")
        self.assertFalse(event["delivered"])
        self.assertTrue(event["queued"])
        self.assertEqual(event["via"], "queue")
        json.dumps(frame["flipper_events"], allow_nan=False)


# ---------------------------------------------------------------------------
# malformed input and JSON safety


class FlipperMalformedAndJsonTests(FlipperTestBase):
    def _plugin(self):
        plugin = self.fl.FlipperPlugin({"enabled": True, "event_limit": 6})
        plugin._root = {}
        return plugin

    def test_malformed_lines_are_counted_and_ignored(self):
        plugin = self._plugin()
        before = plugin.snapshot()["malformed"]
        for junk in ("garbage", "", "   ", "LOKI|NOPE|x", "LOKI|EVENT", "LOKI|ACK", b"\xff\xfe\x00\n", "STATUSX|1"):
            self.assertIsNone(plugin.handle_line(junk), repr(junk))
        after = plugin.snapshot()["malformed"]
        self.assertEqual(after - before, 8)
        self.assertEqual(plugin.snapshot()["events_count"], 0)
        self.assertEqual(plugin.snapshot()["rx_count"], 0)
        # a valid line after junk still works
        self.assertIsNotNone(plugin.handle_line("LOKI|STATUS|idle|77|app"))
        self.assertEqual(plugin.snapshot()["battery"], 77)
        self.assertEqual(plugin.snapshot()["rx_count"], 1)
        json.dumps(plugin.snapshot(), allow_nan=False)

    def test_bad_field_values_do_not_break_state(self):
        plugin = self._plugin()
        plugin.handle_line("LOKI|STATUS|idle|not-a-percent|okapp")
        self.assertIsNone(plugin.snapshot()["battery"])
        self.assertEqual(plugin.snapshot()["app"], "okapp")
        plugin.handle_line("LOKI|HELLO|1|Firmware 1.2|loki|88")
        self.assertEqual(plugin.snapshot()["firmware"], "Firmware 1.2")
        self.assertEqual(plugin.snapshot()["battery"], 88)
        plugin.handle_line("LOKI|ACK|12|err|boom")
        self.assertEqual(plugin.snapshot()["last_ack"]["ok"], False)
        self.assertIn("boom", plugin.snapshot()["last_ack"]["message"])

    def test_hello_without_proto_is_parsed_by_shape(self):
        plugin = self._plugin()
        plugin.handle_line("LOKI|HELLO|Flipper Zero 1.0.0|loki_companion 1.0|64")
        snap = plugin.snapshot()
        self.assertEqual(snap["firmware"], "Flipper Zero 1.0.0")
        self.assertEqual(snap["app"], "loki_companion 1.0")
        self.assertEqual(snap["battery"], 64)
        self.assertEqual(snap["protocol"], 1)

    def test_status_state_and_battery_zero(self):
        plugin = self._plugin()
        plugin._connected = True
        plugin.handle_line("LOKI|STATUS|scanning|0|loki_companion")
        snap = plugin.snapshot()
        self.assertEqual(snap["state"], "scanning")
        self.assertEqual(snap["battery"], 0)
        self.assertEqual(snap["app"], "loki_companion")
        plugin.handle_line("LOKI|STATUS|battery=42|state=idle|app=Loki")
        snap = plugin.snapshot()
        self.assertEqual(snap["state"], "idle")
        self.assertEqual(snap["battery"], 42)
        self.assertEqual(snap["app"], "Loki")
        plugin._connected = False
        self.assertEqual(plugin.snapshot()["state"], "offline")

    def test_json_safety_with_nasty_payloads_events_and_snapshot(self):
        plugin = self._plugin()
        result = plugin.action(
            "subghz",
            {
                "nan": float("nan"),
                "inf": float("inf"),
                "neg_inf": float("-inf"),
                "set": {3, 1, 2},
                "obj": object(),
                "raw": b"\xffbytes",
                "nested": {"x": [1, float("nan"), {"deep": object()}]},
            },
        )
        json.dumps(result, allow_nan=False)
        self.assertTrue(result["queued"])
        plugin.handle_line("LOKI|EVENT|nfc|uid=04A1|kind=mifare|text=hello world")
        plugin.handle_line("LOKI|EVENT|scan|networks=3")
        for index in range(10):
            plugin.handle_line("LOKI|EVENT|ir|code=0x%02X" % index)
        snap = plugin.snapshot()
        json.dumps(snap, allow_nan=False)
        self.assertEqual(snap["events_count"], 12)
        self.assertLessEqual(len(plugin._events), 6)
        frame = {}
        plugin.on_tick(frame)
        json.dumps(frame["flipper"], allow_nan=False)
        json.dumps(frame["flipper_events"], allow_nan=False)
        json.dumps(frame["flipper_queue"], allow_nan=False)
        self.assertEqual(len(frame["flipper_events"]), 6)
        self.assertEqual(frame["flipper_events"][-1]["type"], "ir")
        self.assertEqual(frame["flipper_events"][-1]["code"], "0x09")
        queued_payload = frame["flipper_queue"][0]["payload"]
        self.assertIsNone(queued_payload["nan"])
        self.assertIsNone(queued_payload["inf"])
        self.assertIsNone(queued_payload["neg_inf"])

    def test_event_sequence_numbers_are_monotonic(self):
        plugin = self._plugin()
        plugin.handle_line("LOKI|EVENT|scan")
        plugin.handle_line("LOKI|EVENT|scan")
        plugin.handle_line("LOKI|EVENT|scan")
        events = list(plugin._events)
        self.assertEqual([event["seq"] for event in events], [1, 2, 3])
        self.assertEqual(plugin.snapshot()["event_types"]["scan"], 3)
        self.assertEqual(plugin.snapshot()["last_event"]["seq"], 3)


# ---------------------------------------------------------------------------
# publishing contract on on_tick


class FlipperPublishTests(FlipperTestBase):
    def test_on_tick_publishes_keys_with_stable_callable_and_queue(self):
        shared = {}
        patcher = mock.patch.object(self.fl, "serial_candidates", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        plugin = self.fl.FlipperPlugin({"enabled": True, "poll_interval": 0.05, "reconnect_seconds": 5.0})
        plugin._root = shared
        plugin.on_start(_FakeLoki(shared))
        self.addCleanup(plugin.on_stop)
        # stop the bridge thread retry noise, keep state as-is by not waiting on transport
        frame = {}
        plugin.on_tick(frame)
        for key in ("flipper", "flipper_events", "flipper_queue", "flipper_action"):
            self.assertIn(key, frame, key)
        self.assertIsInstance(frame["flipper"], dict)
        self.assertIsInstance(frame["flipper_events"], list)
        self.assertIsInstance(frame["flipper_queue"], list)
        self.assertTrue(callable(frame["flipper_action"]))
        self.assertIs(frame["flipper_action"], shared["flipper_action"])
        self.assertIs(frame["flipper_queue"], plugin._queue)
        second = {}
        plugin.on_tick(second)
        self.assertIs(second["flipper_action"], frame["flipper_action"])
        self.assertIs(second["flipper_queue"], frame["flipper_queue"])
        result = frame["flipper_action"]("status")
        self.assertTrue(result["ok"])
        self.assertEqual(result["action"], "status")

    def test_state_property_is_snapshot_dict_matching_required_fields(self):
        plugin = self.fl.FlipperPlugin({})
        state = plugin.state
        self.assertIsInstance(state, dict)
        required = {
            "connected", "transport", "port", "firmware", "battery", "app", "state",
            "last_event", "events_count", "event_types", "queue_len", "actions",
            "last_action", "error",
        }
        self.assertTrue(required.issubset(set(state.keys())))
        self.assertIsNone(state["last_event"])
        self.assertIsNone(state["last_action"])
        self.assertEqual(state["firmware"], "")
        self.assertEqual(state["battery"], None)
        self.assertEqual(state["event_types"], {})

    def test_on_start_none_still_publishes_on_tick(self):
        plugin = self.fl.FlipperPlugin({"mock": True, "poll_interval": 0.01})
        plugin.on_start(None)
        self.addCleanup(plugin.on_stop)
        self.assertTrue(wait_until(lambda: plugin.snapshot()["connected"]))
        frame = {}
        plugin.on_tick(frame)
        self.assertTrue(frame["flipper"]["connected"])
        self.assertEqual(frame["flipper"]["actions"], list(self.fl.ACTIONS))
        plugin.on_stop()
        self.assertFalse(plugin.snapshot()["thread_alive"])


# ---------------------------------------------------------------------------
# FAP key=value frames (the exact lines the Loki Companion FAP sends)


class FapProtocolFrameTests(FlipperTestBase):
    def _plugin(self, shared=None):
        plugin = self.fl.FlipperPlugin({"enabled": True})
        plugin._root = shared if isinstance(shared, dict) else {}
        return plugin

    def test_kv_hello_and_status_frames(self):
        plugin = self._plugin()
        result = plugin.handle_line("LOKI|HELLO|app=loki_companion|fw=1.4.2")
        self.assertIsNotNone(result)
        snap = plugin.snapshot()
        self.assertEqual(snap["app"], "loki_companion")
        self.assertEqual(snap["firmware"], "1.4.2")
        self.assertIsNone(snap["battery"])
        self.assertEqual(snap["malformed"], 0)
        plugin._connected = True
        plugin.handle_line("LOKI|STATUS|battery=64|state=scanning")
        snap = plugin.snapshot()
        self.assertEqual(snap["battery"], 64)
        self.assertEqual(snap["state"], "scanning")
        self.assertEqual(snap["app"], "loki_companion")  # not overwritten by a kv field
        self.assertEqual(snap["malformed"], 0)

    def test_kv_event_kind_name_id(self):
        plugin = self._plugin()
        plugin.handle_line("LOKI|EVENT|kind=nfc|name=Office Card|id=4")
        snap = plugin.snapshot()
        event = snap["last_event"]
        self.assertEqual(event["type"], "nfc")
        self.assertEqual(event["name"], "Office Card")
        self.assertEqual(event["id"], "4")
        self.assertEqual(event["payload"]["name"], "Office Card")
        self.assertEqual(snap["event_types"], {"nfc": 1})
        self.assertEqual(snap["events_count"], 1)
        json.dumps(snap, allow_nan=False)

    def test_kv_ack_ok_one_and_zero(self):
        plugin = self._plugin()
        self.assertIsNotNone(plugin.handle_line("LOKI|ACK|id=3|ok=1"))
        ack = plugin.snapshot()["last_ack"]
        self.assertEqual(ack["id"], "3")
        self.assertTrue(ack["ok"])
        self.assertIsNotNone(plugin.handle_line("LOKI|ACK|id=3|ok=0"))
        ack = plugin.snapshot()["last_ack"]
        self.assertFalse(ack["ok"])
        self.assertIsNotNone(plugin.handle_line("LOKI|ACK|id=5|ok=1|message=done"))
        self.assertEqual(plugin.snapshot()["last_ack"]["message"], "done")
        self.assertIsNone(plugin.handle_line("LOKI|ACK|ok=1"))

    def test_incoming_cmd_feed_routes_pet_and_acks(self):
        calls = []
        shared = {"pet_action": lambda action, source="api": calls.append((action, source)) or {"ok": True}}
        plugin = self._plugin(shared)
        transport = FakeTransport()
        plugin._transport = transport
        plugin._connected = True
        result = plugin.handle_line("LOKI|CMD|action=feed|id=11")
        self.assertEqual(result["ok"], True)
        self.assertEqual(result["action"], "feed")
        self.assertEqual(calls, [("feed", "flipper")])
        self.assertEqual(transport.written, ["LOKI|ACK|11|ok=1"])
        snap = plugin.snapshot()
        self.assertEqual(snap["queue_len"], 0)
        self.assertEqual(snap["delivered_pet"], 1)
        self.assertEqual(snap["last_event"]["type"], "feed")
        self.assertTrue(snap["last_event"]["delivered"])
        self.assertEqual(snap["last_event"]["source"], "cmd")
        self.assertEqual(snap["event_types"].get("feed"), 1)

    def test_incoming_cmd_play_without_hook_queues_and_acks(self):
        plugin = self._plugin({})
        transport = FakeTransport()
        plugin._transport = transport
        plugin._connected = True
        plugin.handle_line("LOKI|CMD|action=play|id=12")
        self.assertEqual(transport.written, ["LOKI|ACK|12|ok=1"])
        snap = plugin.snapshot()
        self.assertEqual(snap["queue_len"], 1)
        self.assertEqual(snap["last_event"]["type"], "play")
        self.assertFalse(snap["last_event"]["delivered"])
        self.assertTrue(snap["last_event"]["queued"])
        self.assertEqual(snap["last_event"]["source"], "cmd")

    def test_incoming_cmd_radio_actions_only_ack(self):
        plugin = self._plugin({})
        transport = FakeTransport()
        plugin._transport = transport
        plugin._connected = True
        for index, action in enumerate(("scan", "subghz", "nfc", "ir", "rfid", "sync", "ping", "status"), start=20):
            result = plugin.handle_line("LOKI|CMD|action=%s|id=%d" % (action, index))
            self.assertEqual(result["action"], action)
            self.assertEqual(transport.written[-1], "LOKI|ACK|%d|ok=1" % index)
        self.assertEqual(plugin.snapshot()["events_count"], 0)
        self.assertEqual(plugin.snapshot()["queue_len"], 0)

    def test_incoming_cmd_unknown_action_and_positional_forms(self):
        plugin = self._plugin({})
        transport = FakeTransport()
        plugin._transport = transport
        plugin._connected = True
        plugin.handle_line("LOKI|CMD|action=bogus|id=14")
        self.assertEqual(transport.written[-1], "LOKI|ACK|14|ok=0|unknown action")
        plugin.handle_line("LOKI|CMD|9|nfc|")
        self.assertEqual(transport.written[-1], "LOKI|ACK|9|ok=1")
        plugin.handle_line("LOKI|CMD|action=ping")
        self.assertEqual(transport.written[-1], "LOKI|ACK|0|ok=1")

    def test_mock_device_accepts_kv_cmd_and_queue_command(self):
        dev = self.mock.MockFlipperDevice()
        dev.write(b"LOKI|CMD|action=nfc|id=6\n")
        lines = dev.drain()
        self.assertEqual(lines[0], "LOKI|ACK|6|ok|nfc ack")
        self.assertTrue(lines[1].startswith("LOKI|EVENT|nfc|"))
        dev.queue_command("feed", 7)
        self.assertEqual(dev.readline().decode().strip(), "LOKI|CMD|action=feed|id=7")
        dev.queue_command("ping", 8)
        dev.write(dev.readline())
        self.assertEqual(dev.drain()[0], "LOKI|ACK|8|ok|ping ack")


# ---------------------------------------------------------------------------
# UI / API caller compatibility (source + payload keywords, bare queue items)


class FlipperUiHookCompatTests(FlipperTestBase):
    def test_action_accepts_source_and_payload_keywords(self):
        patcher = mock.patch.object(self.fl, "serial_candidates", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        plugin, shared = self.make_plugin({"poll_interval": 0.02, "reconnect_seconds": 1.0})
        screen = shared["flipper_action"]("scan", source="screen")
        self.assertTrue(screen["ok"])
        self.assertEqual(screen["source"], "screen")
        api = shared["flipper_action"]("nfc", payload={"uid": "04A1"}, source="api")
        self.assertTrue(api["ok"])
        self.assertEqual(api["source"], "api")
        builtin = shared["flipper_action"]("play")
        self.assertEqual(builtin["source"], "api")
        self.assertTrue(screen["queued"] and api["queued"])
        self.assertEqual(plugin.snapshot()["line"].split(" · ")[0], "offline")
        self.assertIn("queue 3", plugin.snapshot()["line"])
        self.assertEqual(plugin.snapshot()["summary"], plugin.snapshot()["line"])

    def test_connected_line_summary(self):
        device = self.mock.MockFlipperDevice()
        plugin, shared = self.make_plugin(
            {"mock": True, "mock_device": device, "poll_interval": 0.01, "reconnect_seconds": 0.02}
        )
        self.assertTrue(wait_until(lambda: plugin.snapshot()["connected"]))
        snap = plugin.snapshot()
        self.assertIn("mock", snap["line"])
        self.assertIn("87%", snap["line"])
        self.assertEqual(snap["summary"], snap["line"])

    def test_bare_action_queue_items_from_screen_api_are_replayed(self):
        patcher = mock.patch.object(self.fl, "serial_candidates", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        plugin, shared = self.make_plugin({"poll_interval": 0.01, "reconnect_seconds": 0.02})
        self.assertTrue(wait_until(lambda: "no Flipper" in plugin.snapshot()["error"]))
        queue = shared["flipper_queue"]
        queue.append({"action": "scan", "ts": 1.0, "source": "screen"})
        queue.append({"action": "nfc", "ts": 2.0, "source": "api", "payload": {"uid": "04A1"}})
        queue.append({"action": "explode", "ts": 3.0, "source": "api"})
        queue.append({"kind": "pet", "action": "feed", "ts": 4.0, "source": "flipper"})
        transport = FakeTransport("/dev/ttyACM0")
        with mock.patch.object(self.fl, "serial_candidates", return_value=["/dev/ttyACM0"]), \
                mock.patch.object(self.fl, "open_transport", side_effect=lambda *a, **k: transport):
            self.assertTrue(wait_until(lambda: plugin.snapshot()["connected"]))
            self.assertTrue(wait_until(lambda: len(transport.written) >= 3))
        self.assertEqual(transport.written[0], "LOKI|HELLO|1|loki")
        self.assertTrue(transport.written[1].startswith("LOKI|CMD|"))
        self.assertTrue(transport.written[1].endswith("|scan|"))
        self.assertTrue(transport.written[2].endswith('|nfc|{"uid":"04A1"}'))
        snap = plugin.snapshot()
        self.assertEqual(snap["dropped"], 1)
        # the pet item stays queued until a pet_action hook is available
        self.assertEqual([item.get("kind") for item in shared["flipper_queue"]], ["pet"])


# ---------------------------------------------------------------------------
# mock device + CLI


class MockDeviceAndCliTests(FlipperTestBase):
    def test_mock_device_conversation_and_helpers(self):
        dev = self.mock.MockFlipperDevice()
        dev.write(b"LOKI|HELLO|1|loki\n")
        hello = dev.readline().decode()
        self.assertEqual(hello.strip(), "LOKI|HELLO|1|Flipper Zero 1.0.0|loki_companion 1.0.0|87")
        dev.write(b"LOKI|CMD|4|nfc|\n")
        lines = dev.drain()
        self.assertEqual(lines[0], "LOKI|ACK|4|ok|nfc ack")
        self.assertEqual(lines[1], "LOKI|EVENT|nfc|uid=04A1B2C3D4E5F6|kind=mifare")
        dev.feed_line("LOKI|EVENT|crack|ssid=Cafe|passwd=latte")
        self.assertIn(b"ssid=Cafe", dev.readline())
        self.assertEqual(dev.written[0], "LOKI|HELLO|1|loki")
        dev.close()
        self.assertTrue(dev.closed)
        self.assertIs(self.mock.MockSerial, self.mock.MockFlipperDevice)

    def test_mock_cli_help_demo_and_serve(self):
        help_run = subprocess.run(
            [sys.executable, str(MOCK_PATH), "--help"], capture_output=True, text=True, timeout=30
        )
        self.assertEqual(help_run.returncode, 0, help_run.stderr)
        self.assertIn("flipper_mock", help_run.stdout)
        demo = subprocess.run(
            [sys.executable, str(MOCK_PATH), "--demo"], capture_output=True, text=True, timeout=30
        )
        self.assertEqual(demo.returncode, 0, demo.stderr)
        self.assertIn("LOKI|HELLO", demo.stdout)
        self.assertIn("LOKI|ACK|1|ok|scan ack", demo.stdout)
        self.assertIn("LOKI|EVENT|feed", demo.stdout)
        serve = subprocess.run(
            [sys.executable, str(MOCK_PATH), "--serve", "--emit", "crack|ssid=Cafe|passwd=latte"],
            input="LOKI|HELLO|1|loki\nLOKI|CMD|9|ping|\n",
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(serve.returncode, 0, serve.stderr)
        self.assertIn("LOKI|EVENT|crack|ssid=Cafe|passwd=latte", serve.stdout)
        self.assertIn("LOKI|ACK|9|ok|", serve.stdout)
        self.assertIn("LOKI|HELLO|1|", serve.stdout)

    def test_open_transport_mock_uses_tools_mock_module(self):
        transport = self.fl.open_transport("mock")
        self.assertEqual(transport.kind, "mock")
        self.assertEqual(type(transport.device).__name__, "MockFlipperDevice")
        self.assertTrue(callable(getattr(transport.device, "write", None)))
        self.assertTrue(callable(getattr(transport.device, "readline", None)))
        transport.write(b"LOKI|HELLO|1|loki\n")
        reply = transport.readline().decode()
        self.assertTrue(reply.startswith("LOKI|HELLO|"))
        transport.close()
        self.assertTrue(transport.closed)

    def test_builtin_fallback_mock_device_answers_hello_and_ack(self):
        device = self.fl._FallbackMockDevice()
        device.write("LOKI|HELLO|1|loki\n")
        self.assertTrue(device.readline().startswith(b"LOKI|HELLO|"))
        device.write("LOKI|CMD|5|scan|\n")
        self.assertEqual(device.readline().strip(), b"LOKI|ACK|5|ok|scan ack")
        self.assertEqual(device.readline(), b"")
        device.close()
        self.assertTrue(device.closed)



# ---------------------------------------------------------------------------
# BLE UART transport (bleak is optional at runtime; a stub bleak drives it here)


def _fake_bleak_module(connect_error=None, notify_error=None):
    """Build a module object that quacks like bleak.BleakClient."""
    module = types.ModuleType("bleak")

    class FakeBleakClient:
        instances = []

        def __init__(client_self, address, disconnected_callback=None, services=None, **kwargs):
            client_self.address = address
            client_self.kwargs = kwargs
            client_self.connected = False
            client_self.connect_calls = 0
            client_self.disconnect_calls = 0
            client_self.notify = {}
            client_self.writes = []
            FakeBleakClient.instances.append(client_self)

        async def connect(client_self, **kwargs):
            client_self.connect_calls += 1
            if connect_error is not None:
                raise connect_error
            client_self.connected = True

        async def disconnect(client_self):
            client_self.disconnect_calls += 1
            client_self.connected = False

        async def start_notify(client_self, char, callback, **kwargs):
            if notify_error is not None:
                raise notify_error
            client_self.notify[str(char).lower()] = callback

        async def write_gatt_char(client_self, char, data, response=None):
            client_self.writes.append((str(char).lower(), bytes(data), response))

        def emit(client_self, data):
            callback = client_self.notify[FakeBleakClient.NUS_TX]
            callback(types.SimpleNamespace(uuid="tx"), bytearray(data))

    FakeBleakClient.NUS_TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"
    module.BleakClient = FakeBleakClient
    return module, FakeBleakClient


class FlipperBleTransportTests(FlipperTestBase):
    ADDRESS = "AA:BB:CC:DD:EE:FF"

    def _patch_bleak(self, connect_error=None, notify_error=None):
        module, client_cls = _fake_bleak_module(connect_error, notify_error)
        patcher = mock.patch.dict(sys.modules, {"bleak": module})
        patcher.start()
        self.addCleanup(patcher.stop)
        return client_cls

    def test_ble_transport_connect_notify_write_close(self):
        clients = self._patch_bleak()
        transport = self.fl.BleTransport(self.ADDRESS)
        self.assertEqual(transport.kind, "ble")
        self.assertEqual(transport.port, self.ADDRESS)
        client = clients.instances[-1]
        self.assertEqual(client.address, self.ADDRESS)
        self.assertTrue(client.connected)
        self.assertIn(self.fl.BleTransport.NUS_TX, client.notify)
        # notifications buffer until a newline arrives, then split per line
        client.emit(b"LOKI|HELLO|app=loki_companion")
        self.assertEqual(transport.readline(), b"")
        client.emit(b"|fw=1.5.1\nLOKI|STAT")
        self.assertEqual(transport.readline().strip(), b"LOKI|HELLO|app=loki_companion|fw=1.5.1")
        client.emit(b"US|battery=87|state=idle\n")
        self.assertEqual(transport.readline().strip(), b"LOKI|STATUS|battery=87|state=idle")
        # writes go to the NUS RX characteristic without waiting for a response
        transport.write(b"LOKI|HELLO|1|loki\n")
        self.assertEqual(client.writes, [(self.fl.BleTransport.NUS_RX, b"LOKI|HELLO|1|loki\n", False)])
        transport.close()
        self.assertEqual(client.disconnect_calls, 1)
        self.assertFalse(client.connected)
        with self.assertRaises(self.fl.TransportError):
            transport.write(b"LOKI|CMD|1|scan|\n")
        transport.close()  # idempotent
        self.assertEqual(client.disconnect_calls, 1)

    def test_ble_connect_failure_is_a_transport_error(self):
        self._patch_bleak(connect_error=OSError("adapter is off"))
        with self.assertRaises(self.fl.TransportError) as caught:
            self.fl.BleTransport(self.ADDRESS)
        self.assertIn("BLE connect", str(caught.exception))
        self.assertIn("adapter is off", str(caught.exception))

    def test_ble_start_notify_failure_disconnects_the_client(self):
        clients = self._patch_bleak(notify_error=RuntimeError("GATT 133"))
        with self.assertRaises(self.fl.TransportError) as caught:
            self.fl.BleTransport(self.ADDRESS)
        self.assertIn("GATT 133", str(caught.exception))
        self.assertEqual(len(clients.instances), 1)
        self.assertEqual(clients.instances[0].disconnect_calls, 1)

    def test_plugin_over_ble_handles_hello_status_ack_event_and_feed(self):
        clients = self._patch_bleak()
        calls = []
        shared = {"pet_action": lambda action, source="api": calls.append((action, source)) or {"ok": True}}
        plugin, shared = self.make_plugin(
            {"transport": "ble", "ble_address": self.ADDRESS, "poll_interval": 0.01, "reconnect_seconds": 0.05},
            shared=shared,
        )
        self.assertTrue(wait_until(lambda: plugin.snapshot()["connected"]))
        client = clients.instances[0]
        self.assertEqual(client.address, self.ADDRESS)
        snap = plugin.snapshot()
        self.assertEqual(snap["transport"], "ble")
        self.assertEqual(snap["port"], self.ADDRESS)
        client.emit(b"LOKI|HELLO|app=loki_companion|fw=1.5.1\n")
        client.emit(b"LOKI|STATUS|battery=87|state=idle\n")
        self.assertTrue(wait_until(lambda: plugin.snapshot()["firmware"] == "1.5.1"))
        self.assertEqual(plugin.snapshot()["app"], "loki_companion")
        self.assertEqual(plugin.snapshot()["battery"], 87)
        result = plugin.action("scan")
        self.assertTrue(result["ok"])
        self.assertFalse(result["queued"])
        self.assertTrue(wait_until(lambda: any(b"LOKI|CMD|1|scan|" in data for _c, data, _r in client.writes)))
        client.emit(b"LOKI|ACK|id=1|ok=1\n")
        self.assertTrue(wait_until(lambda: (plugin.snapshot()["last_ack"] or {}).get("ok") is True))
        self.assertEqual(plugin.snapshot()["last_action"]["acked"], True)
        client.emit(b"LOKI|EVENT|kind=nfc|name=NFC-Field|id=3\n")
        self.assertTrue(wait_until(lambda: plugin.snapshot()["event_types"].get("nfc") == 1))
        client.emit(b"LOKI|CMD|action=feed|id=9\n")
        self.assertTrue(wait_until(lambda: calls == [("feed", "flipper")]))
        self.assertTrue(wait_until(lambda: any(b"LOKI|ACK|9|ok=1" in data for _c, data, _r in client.writes)))
        plugin.on_tick(shared)
        self.assertEqual(shared["flipper"]["last_event"]["type"], "feed")
        self.assertIn("nfc", [event["type"] for event in shared["flipper_events"]])
        self.assertEqual(shared["flipper"]["battery"], 87)
        thread = plugin._thread
        plugin.on_stop()
        self.assertFalse(thread.is_alive())
        self.assertEqual(client.disconnect_calls, 1)
        self.assertFalse(plugin.snapshot()["connected"])

    def test_ble_failure_then_recovery_reports_error_and_connects(self):
        module, client_cls = _fake_bleak_module()
        state = {"fail": True}
        original_connect = client_cls.connect

        async def flaky_connect(client_self, **kwargs):
            if state["fail"]:
                client_self.connect_calls += 1
                raise OSError("bluetooth link lost")
            return await original_connect(client_self)

        client_cls.connect = flaky_connect
        patcher = mock.patch.dict(sys.modules, {"bleak": module})
        patcher.start()
        self.addCleanup(patcher.stop)
        plugin, shared = self.make_plugin(
            {"transport": "ble", "ble_address": self.ADDRESS, "poll_interval": 0.01, "reconnect_seconds": 0.02}
        )
        self.assertTrue(wait_until(lambda: "bluetooth link lost" in plugin.snapshot()["error"]))
        self.assertFalse(plugin.snapshot()["connected"])
        state["fail"] = False
        self.assertTrue(wait_until(lambda: plugin.snapshot()["connected"]))
        self.assertEqual(plugin.snapshot()["error"], "")


# ---------------------------------------------------------------------------
# real serial device over a POSIX PTY (pyserial path and termios fallback)


@unittest.skipUnless(os.name == "posix", "POSIX-only: needs pty + termios")
class FlipperPosixSerialTransportTests(FlipperTestBase):
    def _make_pty_fap(self, device=None):
        import pty

        master, slave = pty.openpty()
        name = os.ttyname(slave)
        device = device if device is not None else self.mock.MockFlipperDevice()
        stop = threading.Event()
        buffer = [b""]

        def serve():
            while not stop.is_set():
                try:
                    ready, _, _ = select.select([master], [], [], 0.02)
                except (OSError, ValueError):
                    break
                if ready:
                    try:
                        chunk = os.read(master, 512)
                    except OSError:
                        break
                    if not chunk:
                        break
                    buffer[0] += chunk
                    while b"\n" in buffer[0]:
                        line, _, buffer[0] = buffer[0].partition(b"\n")
                        device.write(line.decode("utf-8", "replace") + "\n")
                for reply in device.drain():
                    os.write(master, (reply + "\n").encode("utf-8"))

        thread = threading.Thread(target=serve, name="pty-mock-fap", daemon=True)
        thread.start()

        def cleanup():
            stop.set()
            thread.join(timeout=2.0)
            for fd in (slave, master):
                try:
                    os.close(fd)
                except OSError:
                    pass

        self.addCleanup(cleanup)
        return name, device

    def _read_line(self, transport, timeout=3.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            line = transport.readline()
            if line:
                return line.strip()
            time.sleep(0.005)
        return b""

    def test_serial_transport_conversation_over_pty(self):
        name, _device = self._make_pty_fap()
        transport = self.fl.SerialTransport(name, 115200)
        self.addCleanup(transport.close)
        transport.write(b"LOKI|HELLO|1|loki\n")
        reply = self._read_line(transport)
        self.assertTrue(reply.startswith(b"LOKI|HELLO|1|"), reply)
        transport.write(b"LOKI|CMD|1|scan|\n")
        first = self._read_line(transport)
        second = self._read_line(transport)
        self.assertEqual(first, b"LOKI|ACK|1|ok|scan ack")
        self.assertTrue(second.startswith(b"LOKI|EVENT|scan"))
        # raw mode: the host's own write never echoes back as a device line
        self.assertFalse(first.startswith(b"LOKI|HELLO"))
        self.assertFalse(second.startswith(b"LOKI|HELLO"))

    def test_serial_transport_termios_fallback_without_pyserial(self):
        name, _device = self._make_pty_fap()
        with mock.patch.dict(sys.modules, {"serial": None}):
            transport = self.fl.SerialTransport(name, 115200)
        self.addCleanup(transport.close)
        self.assertIsNone(transport._ser)
        self.assertIsNotNone(transport._fd)
        transport.write(b"LOKI|HELLO|1|loki\n")
        self.assertTrue(self._read_line(transport).startswith(b"LOKI|HELLO|1|"))
        transport.write(b"LOKI|CMD|2|nfc|\n")
        self.assertEqual(self._read_line(transport), b"LOKI|ACK|2|ok|nfc ack")

    def test_plugin_round_trip_over_real_serial_transport(self):
        name, device = self._make_pty_fap()
        calls = []
        shared = {"pet_action": lambda action, source="api": calls.append((action, source)) or {"ok": True}}
        plugin, shared = self.make_plugin(
            {"port": name, "transport": "usb", "poll_interval": 0.01, "reconnect_seconds": 0.05},
            shared=shared,
        )
        self.assertTrue(wait_until(lambda: plugin.snapshot()["connected"], timeout=5.0), plugin.snapshot()["error"])
        self.assertTrue(wait_until(lambda: "LOKI|HELLO|1|loki" in device.written, timeout=5.0))
        self.assertTrue(wait_until(lambda: plugin.snapshot()["app"] != "", timeout=5.0))
        snap = plugin.snapshot()
        self.assertEqual(snap["transport"], "usb")
        self.assertEqual(snap["port"], name)
        result = plugin.action("subghz")
        self.assertTrue(result["ok"])
        self.assertFalse(result["queued"])
        self.assertTrue(wait_until(lambda: plugin.snapshot()["event_types"].get("subghz") == 1, timeout=5.0))
        self.assertTrue(wait_until(lambda: (plugin.snapshot()["last_ack"] or {}).get("ok") is True, timeout=5.0))
        device.queue_event("feed")
        self.assertTrue(wait_until(lambda: calls == [("feed", "flipper")], timeout=5.0))
        plugin.on_tick(shared)
        self.assertEqual(shared["flipper"]["last_event"]["type"], "feed")
        json.dumps(shared["flipper"], allow_nan=False)
        thread = plugin._thread
        plugin.on_stop()
        self.assertFalse(thread.is_alive())
        self.assertFalse(plugin.snapshot()["connected"])

    def test_auto_detect_picks_the_pty_candidate(self):
        name, _device = self._make_pty_fap()
        with mock.patch.object(self.fl, "serial_candidates", return_value=[name]):
            plugin, shared = self.make_plugin({"poll_interval": 0.01, "reconnect_seconds": 0.05})
            self.assertTrue(wait_until(lambda: plugin.snapshot()["connected"], timeout=5.0), plugin.snapshot()["error"])
            self.assertEqual(plugin.snapshot()["port"], name)
            self.assertEqual(plugin.snapshot()["transport"], "usb")

    def test_auto_detect_waits_for_the_device_to_appear(self):
        name, _device = self._make_pty_fap()
        state = {"ports": []}
        with mock.patch.object(self.fl, "serial_candidates", side_effect=lambda: list(state["ports"])):
            plugin, shared = self.make_plugin({"poll_interval": 0.01, "reconnect_seconds": 0.02})
            self.assertTrue(wait_until(lambda: "no Flipper" in plugin.snapshot()["error"], timeout=3.0))
            self.assertFalse(plugin.snapshot()["connected"])
            state["ports"] = [name]
            self.assertTrue(wait_until(lambda: plugin.snapshot()["connected"], timeout=5.0), plugin.snapshot()["error"])
            self.assertEqual(plugin.snapshot()["port"], name)
            self.assertEqual(plugin.snapshot()["transport"], "usb")


if __name__ == "__main__":
    unittest.main()
