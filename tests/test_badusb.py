"""Tests for the BadUSB plugin (Ducky Script runner, safety switch, page API)."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from plugins import badusb as badusb_module
from plugins.badusb import (
    BadUsbPlugin,
    _category_from_stem,
    _script_metadata,
    compile_script,
    delete_user_payload,
    keyframe,
    load_payload_records,
    parse_key_combo,
    save_payload_file,
    slugify,
)
from web_ui import ConfigWebUI

ROOT = Path(__file__).resolve().parent.parent


class _Clock:
    def __init__(self, now=1000.0):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def _wait_idle(plugin, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not plugin.snapshot()["running"]:
            return plugin.snapshot()
        time.sleep(0.01)
    raise AssertionError("badusb run did not finish in time")


class CompileScriptTests(unittest.TestCase):
    def test_string_maps_shifted_and_symbol_characters(self):
        compiled = compile_script("STRING Hi! ~")
        labels = [step["label"] for step in compiled["steps"]]
        self.assertEqual(labels, ["SHIFT H", "i", "SHIFT !", "SPACE", "SHIFT ~"])
        self.assertEqual(compiled["errors"], [])
        self.assertEqual(compiled["keystrokes"], 5)
        first = compiled["steps"][0]
        self.assertEqual((first["kind"], first["mods"], first["key"]), ("tap", 0x02, 0x0B))
        space = compiled["steps"][3]
        self.assertEqual((space["mods"], space["key"]), (0, 0x2C))

    def test_named_keys_and_combos(self):
        compiled = compile_script(chr(10).join(["ENTER", "TAB", "F5", "GUI r", "CTRL ALT DELETE", "CTRL-SHIFT-ESC"]))
        taps = [(step["mods"], step["key"]) for step in compiled["steps"]]
        self.assertEqual(
            taps,
            [
                (0x00, 0x28),
                (0x00, 0x2B),
                (0x00, 0x3E),
                (0x08, 0x15),
                (0x05, 0x4C),
                (0x03, 0x29),
            ],
        )
        self.assertEqual(compiled["errors"], [])
        mods, key, label = parse_key_combo("GUI r")
        self.assertEqual((mods, key, label), (0x08, 0x15, "GUI+r"))
        self.assertEqual(parse_key_combo("CTRL ALT DELETE")[:2], (0x05, 0x4C))
        self.assertIsNone(parse_key_combo("NOT A KEY"))

    def test_rem_delay_and_default_delay(self):
        script = "REM a comment line" + chr(10) + "DEFAULT_DELAY 40" + chr(10) + "A" + chr(10) + "DELAY 250" + chr(10) + "ENTER"
        compiled = compile_script(script)
        kinds = [(step["kind"], step.get("ms"), step.get("key")) for step in compiled["steps"]]
        self.assertEqual(
            kinds,
            [
                ("tap", None, 0x04),
                ("delay", 40, None),
                ("delay", 250, None),
                ("tap", None, 0x28),
                ("delay", 40, None),
            ],
        )
        self.assertEqual(compiled["errors"], [])

    def test_stringln_and_repeat(self):
        compiled = compile_script("STRING hi" + chr(10) + "REPEAT 2" + chr(10) + "STRINGLN ok")
        keys = [step["key"] for step in compiled["steps"]]
        # h i | h i | h i | o k ENTER
        self.assertEqual(keys, [0x0B, 0x0C, 0x0B, 0x0C, 0x0B, 0x0C, 0x12, 0x0E, 0x28])
        self.assertEqual(compiled["keystrokes"], 9)
        self.assertEqual(compiled["errors"], [])

    def test_invalid_lines_report_errors_without_raising(self):
        script = chr(10).join(
            [
                "FOO bar",
                "DELAY soon",
                "REPEAT 2",
                "STRING caf" + chr(233),
                "REPEAT 0",
            ]
        )
        compiled = compile_script(script)
        self.assertEqual([error["line"] for error in compiled["errors"]], [1, 2, 3, 4, 5])
        self.assertIn("unknown command: FOO", compiled["errors"][0]["message"])
        self.assertIn("DELAY", compiled["errors"][1]["message"])
        self.assertIn("nothing to repeat", compiled["errors"][2]["message"])
        self.assertIn("cannot type", compiled["errors"][3]["message"])
        # the valid letters of "caf<é>" still compile
        self.assertEqual(compiled["keystrokes"], 3)

    def test_keyframe_is_an_eight_byte_hid_report(self):
        self.assertEqual(keyframe(0x02, 0x04), bytes([0x02, 0, 0x04, 0, 0, 0, 0, 0]))
        self.assertEqual(keyframe(0, 0), bytes(8))
        self.assertEqual(len(keyframe(0xFF, 0xFF)), 8)


class PayloadLibraryTests(unittest.TestCase):
    def test_bundled_payloads_are_valid_and_described(self):
        records, compiled = load_payload_records([("bundled", ROOT / "payloads" / "badusb")])
        ids = [record["id"] for record in records]
        self.assertIn("hello-notepad", ids)
        self.assertIn("lock-screen", ids)
        self.assertGreaterEqual(len(records), 5)
        for record in records:
            self.assertEqual(record["source"], "bundled")
            self.assertTrue(record["valid"], record["error"])
            self.assertTrue(record["description"])
            self.assertTrue(compiled[record["id"]]["steps"])

    def test_user_payload_overrides_bundled_with_same_id(self):
        with tempfile.TemporaryDirectory() as td:
            bundled = Path(td) / "bundled"
            user = Path(td) / "user"
            bundled.mkdir()
            user.mkdir()
            (bundled / "lock-screen.duck").write_text("REM bundled version" + chr(10) + "GUI l" + chr(10), encoding="utf-8")
            (user / "lock-screen.duck").write_text("REM my version" + chr(10) + "STRING mine" + chr(10), encoding="utf-8")
            records, _ = load_payload_records([("bundled", bundled), ("user", user)])
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["source"], "user")
            self.assertEqual(records[0]["description"], "my version")
            self.assertEqual(slugify("Lock Screen!"), "lock-screen")

    def test_save_and_delete_user_payload_file(self):
        with tempfile.TemporaryDirectory() as td:
            directory = Path(td) / "payloads"
            record, compiled = save_payload_file(directory, "My Test", "STRING hi", description="says hi")
            path = directory / "my-test.duck"
            self.assertTrue(path.is_file())
            text = path.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("REM says hi" + chr(10)))
            self.assertEqual(record["source"], "user")
            self.assertEqual(record["keystrokes"], 2)
            self.assertEqual(compiled["errors"], [])
            # existing REM description is not duplicated
            save_payload_file(directory, "my-test", "REM kept" + chr(10) + "ENTER", description="ignored")
            self.assertEqual(path.read_text(encoding="utf-8").count("REM"), 1)
            with self.assertRaises(ValueError):
                save_payload_file(directory, "", "STRING x")
            with self.assertRaises(ValueError):
                save_payload_file(directory, "empty", "   ")
            with self.assertRaises(ValueError):
                save_payload_file(directory, "big", "STRING " + "a" * 400, max_bytes=64)
            self.assertTrue(delete_user_payload(directory, "my-test"))
            self.assertFalse(path.exists())
            self.assertFalse(delete_user_payload(directory, "my-test"))


class _PluginBase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.td = Path(self._td.name)
        self.clock = _Clock()
        self.bundled_dir = self.td / "bundled"
        self.bundled_dir.mkdir()
        (self.bundled_dir / "hello.duck").write_text("REM Hello payload" + chr(10) + "STRING hi" + chr(10), encoding="utf-8")
        (self.bundled_dir / "slow.duck").write_text("REM Slow payload" + chr(10) + "DELAY 5000" + chr(10) + "STRING a" + chr(10), encoding="utf-8")
        self.user_dir = self.td / "user"
        self.device = self.td / "hidg0"

    def make_plugin(self, **cfg):
        options = {
            "payloads_dir": str(self.user_dir),
            "bundled_dir": str(self.bundled_dir),
            "use_bundled": True,
            "device": str(self.device),
            "simulate": True,
            "arm_timeout": 60,
            "press_delay_ms": 0,
            "interkey_delay_ms": 0,
        }
        options.update(cfg)
        return BadUsbPlugin(options, clock=self.clock, sleeper=lambda seconds: None)


class SafetySwitchTests(_PluginBase):
    def test_run_is_refused_while_safety_switch_is_safe(self):
        plugin = self.make_plugin()
        result = plugin.command("run", {"id": "hello"})
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "not_armed")
        self.assertIn("safety switch", result["error"])
        state = plugin.snapshot()
        self.assertFalse(state["armed"])
        self.assertEqual(state["history"], [])
        self.assertEqual(plugin.simulated_frames, [])

    def test_arm_then_run_disarms_for_one_run_only(self):
        plugin = self.make_plugin()
        arm = plugin.command("arm", {"armed": True})
        self.assertTrue(arm["ok"])
        self.assertTrue(arm["state"]["armed"])
        self.assertEqual(arm["state"]["arm_remaining"], 60.0)
        result = plugin.command("run", {"id": "hello"})
        self.assertTrue(result["ok"], result.get("error"))
        self.assertFalse(result["state"]["armed"])
        self.assertEqual(result["state"]["disarm_reason"], "run")
        done = _wait_idle(plugin)
        self.assertTrue(done["last_result"]["ok"])
        self.assertEqual(done["last_result"]["keys_sent"], 2)
        self.assertEqual([frame["key"] for frame in plugin.simulated_frames], [0x0B, 0x0C])
        again = plugin.command("run", {"id": "hello"})
        self.assertEqual(again["code"], "not_armed")

    def test_arm_expires_after_timeout(self):
        plugin = self.make_plugin(arm_timeout=10)
        plugin.command("arm", {"armed": True})
        self.clock.advance(4)
        self.assertTrue(plugin.snapshot()["armed"])
        self.clock.advance(7)
        state = plugin.snapshot()
        self.assertFalse(state["armed"])
        self.assertEqual(state["disarm_reason"], "timeout")
        result = plugin.command("run", {"id": "hello"})
        self.assertEqual(result["code"], "not_armed")
        self.assertIn("timeout", result["error"])

    def test_arm_timeout_is_clamped_and_disarm_clears_it(self):
        plugin = self.make_plugin(arm_timeout=60)
        plugin.command("arm", {"armed": True, "timeout": 1})
        self.assertEqual(plugin.snapshot()["arm_remaining"], 5.0)
        off = plugin.command("arm", {"armed": False})
        self.assertTrue(off["ok"])
        self.assertFalse(off["state"]["armed"])
        self.assertEqual(off["state"]["disarm_reason"], "manual")

    def test_physical_gpio_switch_must_be_on_to_run(self):
        switch = self.td / "gpio17"
        switch.write_text("0" + chr(10), encoding="ascii")
        plugin = self.make_plugin(safety_gpio=17, safety_gpio_path=str(switch))
        state = plugin.snapshot()
        self.assertTrue(state["physical"]["configured"])
        self.assertFalse(state["physical"]["on"])
        self.assertFalse(state["can_run"])
        plugin.command("arm", {"armed": True})
        blocked = plugin.command("run", {"id": "hello"})
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["code"], "safety_switch_open")
        self.assertIn("GPIO 17", blocked["error"])
        # the blocked run must not use up the arm
        self.assertTrue(plugin.snapshot()["armed"])
        switch.write_text("1" + chr(10), encoding="ascii")
        self.assertTrue(plugin.snapshot()["physical"]["on"])
        allowed = plugin.command("run", {"id": "hello"})
        self.assertTrue(allowed["ok"], allowed.get("error"))
        _wait_idle(plugin)

    def test_physical_switch_active_low_and_missing_file(self):
        switch = self.td / "gpio22"
        plugin = self.make_plugin(safety_gpio=22, safety_gpio_path=str(switch), safety_gpio_active="low")
        missing = plugin.snapshot()["physical"]
        self.assertFalse(missing["on"])
        self.assertFalse(missing["readable"])
        switch.write_text("0", encoding="ascii")
        self.assertTrue(plugin.snapshot()["physical"]["on"])
        switch.write_text("1", encoding="ascii")
        self.assertFalse(plugin.snapshot()["physical"]["on"])

    def test_busy_and_stop_cancel_a_running_payload(self):
        # real time.sleep so stop_event.wait() interrupts the long delay at once
        plugin = BadUsbPlugin(
            {
                "payloads_dir": str(self.user_dir),
                "bundled_dir": str(self.bundled_dir),
                "device": str(self.device),
                "simulate": True,
                "interkey_delay_ms": 0,
                "press_delay_ms": 0,
            },
            clock=self.clock,
        )
        plugin.command("arm", {"armed": True})
        started = plugin.command("run", {"id": "slow"})
        self.assertTrue(started["ok"], started.get("error"))
        self.assertTrue(plugin.snapshot()["running"])
        busy = plugin.run("hello")
        self.assertEqual(busy["code"], "busy")
        self.assertTrue(plugin.stop()["ok"])
        done = _wait_idle(plugin)
        self.assertTrue(done["last_result"]["cancelled"])
        self.assertFalse(done["last_result"]["ok"])
        self.assertEqual(plugin.stop()["code"], "not_running")

    def test_unknown_and_invalid_payloads_are_refused(self):
        plugin = self.make_plugin()
        plugin.save_payload("broken", "NOPE command")
        plugin.command("arm", {"armed": True})
        unknown = plugin.command("run", {"id": "does-not-exist"})
        self.assertEqual(unknown["code"], "unknown_payload")
        invalid = plugin.command("run", {"id": "broken"})
        self.assertEqual(invalid["code"], "invalid_payload")
        self.assertIn("line 1", invalid["error"])
        self.assertTrue(plugin.snapshot()["armed"])


class DeviceBackendTests(_PluginBase):
    def test_hid_device_receives_press_and_release_frames(self):
        plugin = self.make_plugin(simulate=False)
        self.assertEqual(plugin.backend(), "simulation")
        self.device.write_bytes(b"")
        self.assertEqual(plugin.backend(), "hid")
        plugin.command("arm", {"armed": True})
        started = plugin.command("run", {"id": "hello"})
        self.assertTrue(started["ok"], started.get("error"))
        self.assertEqual(started["backend"], "hid")
        done = _wait_idle(plugin)
        self.assertTrue(done["last_result"]["ok"])
        raw = self.device.read_bytes()
        # h, i: press+release each, then the final all-zero report
        self.assertEqual(
            raw,
            keyframe(0, 0x0B) + keyframe(0, 0) + keyframe(0, 0x0C) + keyframe(0, 0) + keyframe(0, 0),
        )

    def test_simulate_never_touches_the_device(self):
        self.device.write_bytes(b"untouched")
        plugin = self.make_plugin(simulate=True)
        self.assertEqual(plugin.backend(), "simulation")
        plugin.command("arm", {"armed": True})
        self.assertTrue(plugin.command("run", {"id": "hello"})["ok"])
        _wait_idle(plugin)
        self.assertEqual(self.device.read_bytes(), b"untouched")
        self.assertEqual(len(plugin.simulated_frames), 2)

    def test_hid_backend_reports_device_open_error_and_keeps_arm(self):
        plugin = self.make_plugin(simulate=False)
        self.device.mkdir()  # a directory cannot be opened as a HID device
        plugin.command("arm", {"armed": True})
        result = plugin.command("run", {"id": "hello"})
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "device_error")
        self.assertTrue(result["state"]["armed"])


class SharedStateTests(_PluginBase):
    def test_lifecycle_publishes_snapshot_and_command_into_frame_state(self):
        plugin = self.make_plugin()
        shared = {}

        class _Loki:
            shared_state = shared

        plugin.on_start(_Loki())
        self.assertIn("badusb", shared)
        self.assertTrue(callable(shared["badusb_command"]))
        self.assertIs(shared["badusb_plugin"], plugin)
        self.assertTrue(shared["badusb"]["enabled"])
        self.assertFalse(shared["badusb"]["armed"])

        frame = {}
        plugin.on_tick(frame)
        self.assertEqual(frame["badusb"]["backend"], "simulation")
        self.assertTrue(callable(frame["badusb_command"]))
        self.assertIn("payloads", frame["badusb"])

        state = plugin.command("state")
        self.assertTrue(state["ok"])
        self.assertEqual(state["state"]["armed"], False)
        bogus = plugin.command("bogus")
        self.assertFalse(bogus["ok"])
        self.assertEqual(bogus["code"], "unknown_action")

        plugin.command("arm", {"armed": True})
        plugin.on_stop()
        self.assertFalse(plugin.snapshot()["armed"])

    def test_command_save_and_delete_payloads(self):
        plugin = self.make_plugin()
        saved = plugin.command("save", {"name": "Saved One", "description": "note", "script": "STRING ok"})
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["payload"]["id"], "saved-one")
        ids = [item["id"] for item in saved["state"]["payloads"]]
        self.assertIn("saved-one", ids)
        self.assertIn("hello", ids)
        cannot = plugin.command("delete", {"id": "hello"})
        self.assertFalse(cannot["ok"])
        self.assertEqual(cannot["code"], "not_deletable")
        removed = plugin.command("delete", {"id": "saved-one"})
        self.assertTrue(removed["ok"])
        self.assertNotIn("saved-one", [item["id"] for item in removed["state"]["payloads"]])
        invalid = plugin.command("save", {"name": "", "script": "STRING x"})
        self.assertFalse(invalid["ok"])
        self.assertEqual(invalid["code"], "invalid")


class BadUsbWebTests(_PluginBase):
    def _start(self, plugin=None):
        self.shared = {}
        if plugin is not None:
            class _Loki:
                shared_state = self.shared

            plugin.on_start(_Loki())
        config_path = self.td / "config.toml"
        config_path.write_text("enabled = true" + chr(10), encoding="utf-8")
        ui = ConfigWebUI(config_path, port=0, shared_state=self.shared)
        ui.start()
        self.addCleanup(ui.stop)
        return ui, f"http://127.0.0.1:{ui.server.server_address[1]}"

    def _get(self, base, path):
        with urlopen(base + path) as response:
            return response.status, response.read().decode("utf-8")

    def _post(self, base, path, payload):
        data = json.dumps(payload).encode("utf-8")
        request = Request(base + path, data=data, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(request) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            with error:
                return error.code, json.loads(error.read().decode("utf-8"))

    def test_badusb_page_and_assets_are_served(self):
        ui, base = self._start(self.make_plugin())
        status, page = self._get(base, "/badusb")
        self.assertEqual(status, 200)
        for needle in ('id="arm-switch"', 'role="switch"', "/static/badusb.js", 'href="/badusb"', "Safety switch", "Payloads"):
            self.assertIn(needle, page)
        status, script = self._get(base, "/static/badusb.js")
        self.assertEqual(status, 200)
        self.assertIn("LokiBadusb", script)
        self.assertIn("'/arm'", script)
        self.assertIn("'/payloads'", script)
        _, dashboard = self._get(base, "/")
        self.assertIn('href="/badusb"', dashboard)
        _, stats = self._get(base, "/stats")
        self.assertIn('href="/badusb"', stats)

    def test_api_state_arm_run_stop_and_payload_crud(self):
        plugin = self.make_plugin()
        ui, base = self._start(plugin)
        status, body = self._get(base, "/api/badusb")
        self.assertEqual(status, 200)
        state = json.loads(body)
        self.assertFalse(state["armed"])
        self.assertEqual(state["backend"], "simulation")
        self.assertIn("hello", [item["id"] for item in state["payloads"]])

        status, body = self._post(base, "/api/badusb/run", {"id": "hello"})
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "not_armed")

        status, body = self._post(base, "/api/badusb/arm", {"armed": True})
        self.assertEqual(status, 200)
        self.assertTrue(body["state"]["armed"])

        status, body = self._post(base, "/api/badusb/run", {"id": "hello"})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["state"]["backend"], "simulation")
        _wait_idle(plugin)

        status, body = self._post(base, "/api/badusb/stop", {})
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "not_running")

        status, body = self._post(base, "/api/badusb/run", {"id": "nope"})
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "unknown_payload")

        status, body = self._post(base, "/api/badusb/payloads", {"name": "web made", "description": "from page", "script": "STRING hi"})
        self.assertEqual(status, 200)
        self.assertEqual(body["payload"]["id"], "web-made")
        status, body = self._post(base, "/api/badusb/payloads/delete", {"id": "hello"})
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "not_deletable")
        status, body = self._post(base, "/api/badusb/payloads/delete", {"id": "web-made"})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])

        status, body = self._post(base, "/api/badusb/payloads", {"name": "x", "script": ""})
        self.assertEqual(status, 400)

    def test_status_snapshot_includes_badusb_summary(self):
        plugin = self.make_plugin()
        ui, base = self._start(plugin)
        ui.shared_state["badusb"] = plugin.snapshot()
        status, body = self._get(base, "/api/status")
        self.assertEqual(status, 200)
        summary = json.loads(body)["badusb"]
        self.assertFalse(summary["armed"])
        self.assertEqual(summary["backend"], "simulation")
        self.assertEqual(summary["payload_count"], len(plugin.snapshot()["payloads"]))

    def test_api_without_plugin_reports_unavailable(self):
        ui, base = self._start(None)
        status, body = self._get(base, "/api/badusb")
        self.assertEqual(status, 200)
        state = json.loads(body)
        self.assertFalse(state["enabled"])
        self.assertEqual(state["backend"], "unavailable")
        status, body = self._post(base, "/api/badusb/arm", {"armed": True})
        self.assertEqual(status, 503)
        self.assertEqual(body["code"], "unavailable")


class PayloadMetadataTests(unittest.TestCase):
    def test_script_metadata_reads_description_category_and_tags(self):
        script = "REM Wifi key dump" + chr(10) + "REM CATEGORY: sec | TAGS: wifi, Password" + chr(10) + "STRING hi" + chr(10)
        self.assertEqual(_script_metadata(script), ("Wifi key dump", "sec", ["wifi", "password"]))
        # one key per REM line, tags split on spaces
        self.assertEqual(
            _script_metadata("REM Two" + chr(10) + "REM TAGS: alpha beta" + chr(10) + "REM CATEGORY: win" + chr(10) + "DELAY 10"),
            ("Two", "win", ["alpha", "beta"]),
        )
        # CATEGORY may come first; the first plain REM line is still the description
        self.assertEqual(
            _script_metadata("REM CATEGORY: prank | TAGS: fun" + chr(10) + "REM Real description" + chr(10) + "STRING x"),
            ("Real description", "prank", ["fun"]),
        )
        # category is slugged, tags are lowercased, deduped and bounded to 8
        desc, cat, tags = _script_metadata(
            "REM Desc" + chr(10) + "REM CATEGORY: SEC!" + chr(10) + "REM TAGS: a, A, b, c, d, e, f, g, h, i, j"
        )
        self.assertEqual((desc, cat), ("Desc", "sec"))
        self.assertEqual(tags, ["a", "b", "c", "d", "e", "f", "g", "h"])
        # metadata after the first real command is just a REM comment
        self.assertEqual(
            _script_metadata("REM Plain" + chr(10) + "STRING hi" + chr(10) + "REM CATEGORY: sec" + chr(10)),
            ("Plain", "", []),
        )

    def test_filename_prefix_is_a_fallback_category_and_metadata_wins(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            (folder / "sec-wifi-keys.duck").write_text("REM grab keys" + chr(10) + "STRING a" + chr(10), encoding="utf-8")
            (folder / "demo-hello.duck").write_text("REM demo" + chr(10) + "STRING b" + chr(10), encoding="utf-8")
            (folder / "win-explicit.duck").write_text(
                "REM explicit" + chr(10) + "REM CATEGORY: prank" + chr(10) + "STRING c" + chr(10), encoding="utf-8"
            )
            (folder / "hello-notepad.duck").write_text("REM unknown prefix" + chr(10) + "STRING d" + chr(10), encoding="utf-8")
            records, _ = load_payload_records([("bundled", folder)])
            by_id = {record["id"]: record for record in records}
            self.assertEqual(by_id["sec-wifi-keys"]["category"], "sec")
            self.assertEqual(by_id["sec-wifi-keys"]["tags"], [])
            self.assertEqual(by_id["demo-hello"]["category"], "demo")
            self.assertEqual(by_id["win-explicit"]["category"], "prank")
            # legacy names are mapped, anything without a known prefix is "general"
            self.assertEqual(by_id["hello-notepad"]["category"], "demo")
            self.assertEqual(_category_from_stem("lock-screen"), "win")
            self.assertEqual(_category_from_stem("loki-beacon"), "loki")
            self.assertEqual(_category_from_stem("unknown-thing"), "general")

    def test_bundled_five_line_header_is_parsed(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            (folder / "win-notepad.duck").write_text(
                "REM TITLE: Opens Notepad" + chr(10)
                + "REM OS: Windows 10/11" + chr(10)
                + "REM RISK: medium - types text only" + chr(10)
                + "REM REQUIRES: Run dialog" + chr(10)
                + "REM USAGE: arm + run on the target" + chr(10)
                + "STRING hi" + chr(10),
                encoding="utf-8",
            )
            (folder / "sec-norisk.duck").write_text(
                "REM TITLE: No risk line" + chr(10) + "REM RISK: sometimes" + chr(10) + "STRING x" + chr(10),
                encoding="utf-8",
            )
            records, _ = load_payload_records([("bundled", folder)])
            by_id = {record["id"]: record for record in records}
            record = by_id["win-notepad"]
            self.assertEqual(record["title"], "Opens Notepad")
            self.assertEqual(record["description"], "Opens Notepad")
            self.assertEqual(record["os"], "Windows 10/11")
            self.assertEqual(record["risk"], "medium - types text only")
            self.assertEqual(record["risk_level"], "medium")
            self.assertEqual(record["requires"], "Run dialog")
            self.assertEqual(record["usage"], "arm + run on the target")
            self.assertEqual(record["category"], "win")
            self.assertEqual(by_id["sec-norisk"]["risk_level"], "")
            self.assertEqual(_script_metadata("REM TITLE: Only a title" + chr(10) + "STRING x"), ("Only a title", "", []))

    def test_save_payload_file_writes_category_and_tags_metadata_line(self):
        with tempfile.TemporaryDirectory() as td:
            directory = Path(td) / "payloads"
            record, _ = save_payload_file(
                directory, "Recon Sweep", "STRING nmap", description="scans", category="recon", tags=["net", "nmap"]
            )
            text = (directory / "recon-sweep.duck").read_text(encoding="utf-8")
            self.assertEqual(text, "REM scans" + chr(10) + "REM CATEGORY: recon | TAGS: net, nmap" + chr(10) + "STRING nmap" + chr(10))
            self.assertEqual(record["category"], "recon")
            self.assertEqual(record["tags"], ["net", "nmap"])
            self.assertEqual(record["description"], "scans")
            # a script that already starts with its own REM description keeps it
            save_payload_file(directory, "own-desc", "REM own text" + chr(10) + "STRING x", category="win")
            own = (directory / "own-desc.duck").read_text(encoding="utf-8")
            self.assertEqual(own, "REM own text" + chr(10) + "REM CATEGORY: win" + chr(10) + "STRING x" + chr(10))
            # no metadata kwargs -> unchanged file shape
            save_payload_file(directory, "plain", "STRING y", description="plain desc")
            self.assertEqual((directory / "plain.duck").read_text(encoding="utf-8"), "REM plain desc" + chr(10) + "STRING y" + chr(10))


class PayloadReloadPerfTests(_PluginBase):
    def test_unchanged_library_is_not_recompiled_on_reload(self):
        plugin = self.make_plugin()
        calls = []
        real = badusb_module.load_payload_records

        def counting(*args, **kwargs):
            calls.append(1)
            return real(*args, **kwargs)

        with mock.patch.object(badusb_module, "load_payload_records", side_effect=counting):
            plugin._reload_payloads(force=False)
            plugin._reload_payloads(force=False)
            plugin.on_tick({})
            self.assertEqual(calls, [])
            # a new file changes the signature -> the next cheap reload picks it up
            (self.bundled_dir / "fresh.duck").write_text("REM Fresh" + chr(10) + "STRING f" + chr(10), encoding="utf-8")
            plugin._reload_payloads(force=False)
            self.assertEqual(len(calls), 1)
            self.assertIn("fresh", [item["id"] for item in plugin.snapshot()["payloads"]])
            # editing a file in place (same name, new size) reloads too
            (self.bundled_dir / "fresh.duck").write_text("REM Fresh v2" + chr(10) + "STRING ff" + chr(10), encoding="utf-8")
            plugin._reload_payloads(force=False)
            self.assertEqual(len(calls), 2)
            fresh = [item for item in plugin.snapshot()["payloads"] if item["id"] == "fresh"][0]
            self.assertEqual(fresh["description"], "Fresh v2")
            # explicit refresh always reloads
            plugin.command("refresh", {})
            self.assertEqual(len(calls), 3)


class QueueTests(_PluginBase):
    def test_enqueue_validates_and_snapshot_lists_queue_and_categories(self):
        plugin = self.make_plugin()
        unknown = plugin.command("enqueue", {"id": "nope"})
        self.assertFalse(unknown["ok"])
        self.assertEqual(unknown["code"], "unknown_payload")
        plugin.save_payload("broken", "NOPE command")
        self.assertEqual(plugin.enqueue("broken")["code"], "invalid_payload")
        first = plugin.command("enqueue", {"id": "hello"})
        self.assertTrue(first["ok"])
        self.assertEqual(first["added"], [{"id": "hello", "name": "Hello"}])
        both = plugin.command("enqueue", {"ids": ["slow", "hello"]})
        self.assertTrue(both["ok"])
        self.assertEqual([item["id"] for item in both["queue"]], ["hello", "slow", "hello"])
        state = plugin.snapshot()
        self.assertEqual(state["queue_len"], 3)
        self.assertEqual(state["queue_active"], False)
        self.assertEqual(state["max_queue"], 16)
        self.assertEqual([item["id"] for item in state["queue"]], ["hello", "slow", "hello"])
        self.assertEqual(state["total_payloads"], len(state["payloads"]))
        self.assertTrue(all("category" in item and "tags" in item for item in state["payloads"]))
        self.assertTrue(any(entry["name"] == "general" and entry["count"] >= 2 for entry in state["categories"]))
        self.assertEqual(plugin.command("enqueue", {})["code"], "invalid")
        json.dumps(state)

    def test_dequeue_remove_by_id_or_index_and_clear_queue(self):
        plugin = self.make_plugin()
        plugin.enqueue("hello")
        plugin.enqueue("slow")
        plugin.enqueue("hello")
        removed = plugin.command("dequeue", {"id": "hello"})
        self.assertTrue(removed["ok"])
        self.assertEqual(removed["removed"]["id"], "hello")
        self.assertEqual([item["id"] for item in removed["queue"]], ["slow", "hello"])
        by_index = plugin.command("dequeue", {"index": 1})
        self.assertEqual(by_index["removed"]["id"], "hello")
        self.assertEqual([item["id"] for item in by_index["queue"]], ["slow"])
        self.assertEqual(plugin.command("dequeue", {"id": "hello"})["code"], "not_queued")
        self.assertEqual(plugin.dequeue(index=5)["code"], "not_queued")
        cleared = plugin.command("clear_queue")
        self.assertTrue(cleared["ok"])
        self.assertEqual(cleared["cleared"], 1)
        self.assertEqual(cleared["queue"], [])
        self.assertEqual(plugin.dequeue("hello")["code"], "not_queued")

    def test_queue_is_capped_by_max_queue(self):
        plugin = self.make_plugin(max_queue=2)
        self.assertTrue(plugin.enqueue("hello")["ok"])
        self.assertTrue(plugin.enqueue("slow")["ok"])
        full = plugin.enqueue("hello")
        self.assertFalse(full["ok"])
        self.assertEqual(full["code"], "queue_full")
        self.assertEqual(plugin.snapshot()["queue_len"], 2)

    def test_run_queue_spends_one_arm_and_runs_every_payload_in_order(self):
        plugin = self.make_plugin()
        plugin.enqueue("hello")
        plugin.enqueue("slow")
        safe = plugin.command("run_queue", {})
        self.assertEqual(safe["code"], "not_armed")
        self.assertFalse(plugin.snapshot()["armed"])
        plugin.command("arm", {"armed": True})
        started = plugin.command("run_queue", {})
        self.assertTrue(started["ok"], started.get("error"))
        self.assertEqual(started["id"], "hello")
        self.assertTrue(started["queued"])
        self.assertEqual(started["queue_len"], 2)
        _wait_idle(plugin)
        for _ in range(400):
            done = plugin.snapshot()
            if not done["running"] and not done["queue_active"]:
                break
            time.sleep(0.01)
        self.assertFalse(done["running"])
        self.assertFalse(done["armed"])
        self.assertEqual(done["disarm_reason"], "queue")
        self.assertEqual(done["queue"], [])
        self.assertFalse(done["queue_active"])
        self.assertEqual([entry["id"] for entry in done["history"]], ["slow", "hello"])
        self.assertTrue(all(entry["ok"] and entry["queued"] for entry in done["history"]))
        # the last queued payload (slow -> "a") is what the simulation frames hold
        self.assertEqual([frame["key"] for frame in plugin.simulated_frames], [0x04])

    def test_run_queue_prunes_deleted_payloads_and_reports_empty_queue(self):
        plugin = self.make_plugin()
        plugin.save_payload("temp one", "STRING q")
        plugin.enqueue("temp one")
        plugin.command("delete", {"id": "temp-one"})
        empty = plugin.run_queue()
        self.assertFalse(empty["ok"])
        self.assertEqual(empty["code"], "empty_queue")
        self.assertEqual(plugin.snapshot()["queue"], [])
        self.assertEqual(plugin.command("run_queue", {})["code"], "empty_queue")

    def test_single_run_does_not_touch_the_queue(self):
        plugin = self.make_plugin()
        plugin.enqueue("hello")
        plugin.command("arm", {"armed": True})
        started = plugin.command("run", {"id": "hello"})
        self.assertTrue(started["ok"], started.get("error"))
        self.assertFalse(started["queued"])
        done = _wait_idle(plugin)
        self.assertEqual(done["queue"], [{"id": "hello", "name": "Hello"}])
        self.assertEqual(done["history"][0]["queued"], False)
        self.assertEqual(done["disarm_reason"], "run")

    def test_stop_pauses_the_queue_and_keeps_the_remaining_entries(self):
        plugin = BadUsbPlugin(
            {
                "payloads_dir": str(self.user_dir),
                "bundled_dir": str(self.bundled_dir),
                "device": str(self.device),
                "simulate": True,
                "interkey_delay_ms": 0,
                "press_delay_ms": 0,
            },
            clock=self.clock,
        )
        plugin.enqueue("slow")
        plugin.enqueue("hello")
        plugin.command("arm", {"armed": True})
        started = plugin.command("run_queue", {})
        self.assertTrue(started["ok"], started.get("error"))
        time.sleep(0.05)
        self.assertTrue(plugin.snapshot()["running"])
        self.assertTrue(plugin.stop()["ok"])
        _wait_idle(plugin)
        for _ in range(200):
            snapshot = plugin.snapshot()
            if not snapshot["queue_active"]:
                break
            time.sleep(0.01)
        self.assertFalse(snapshot["queue_active"])
        self.assertEqual([item["id"] for item in snapshot["queue"]], ["hello"])
        self.assertEqual([entry["id"] for entry in snapshot["history"]], ["slow"])
        self.assertTrue(snapshot["history"][0]["cancelled"])

    def test_disarm_pauses_the_queue_after_the_current_payload(self):
        with tempfile.TemporaryDirectory() as td:
            bundled = Path(td) / "bundled"
            bundled.mkdir()
            (bundled / "quick.duck").write_text("REM quick" + chr(10) + "DELAY 80" + chr(10) + "STRING q" + chr(10), encoding="utf-8")
            (bundled / "next.duck").write_text("REM next" + chr(10) + "STRING n" + chr(10), encoding="utf-8")
            plugin = BadUsbPlugin(
                {
                    "payloads_dir": str(Path(td) / "user"),
                    "bundled_dir": str(bundled),
                    "device": str(Path(td) / "hidg0"),
                    "simulate": True,
                    "interkey_delay_ms": 0,
                    "press_delay_ms": 0,
                }
            )
            plugin.enqueue("quick")
            plugin.enqueue("next")
            plugin.command("arm", {"armed": True})
            self.assertTrue(plugin.run_queue()["ok"])
            plugin.disarm("manual")
            for _ in range(400):
                snapshot = plugin.snapshot()
                if not snapshot["running"] and not snapshot["queue_active"]:
                    break
                time.sleep(0.01)
            self.assertEqual([entry["id"] for entry in snapshot["history"]], ["quick"])
            self.assertTrue(snapshot["history"][0]["ok"])
            self.assertEqual([item["id"] for item in snapshot["queue"]], ["next"])
            self.assertFalse(snapshot["queue_active"])


class BadUsbQueueWebTests(_PluginBase):
    def _start(self, plugin=None):
        self.shared = {}
        if plugin is not None:
            class _Loki:
                shared_state = self.shared

            plugin.on_start(_Loki())
        config_path = self.td / "config.toml"
        config_path.write_text("enabled = true" + chr(10), encoding="utf-8")
        ui = ConfigWebUI(config_path, port=0, shared_state=self.shared)
        ui.start()
        self.addCleanup(ui.stop)
        return ui, f"http://127.0.0.1:{ui.server.server_address[1]}"

    def _get(self, base, path):
        with urlopen(base + path) as response:
            return response.status, response.read().decode("utf-8")

    def _post(self, base, path, payload):
        data = json.dumps(payload).encode("utf-8")
        request = Request(base + path, data=data, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(request) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            with error:
                return error.code, json.loads(error.read().decode("utf-8"))

    def test_queue_api_round_trip(self):
        plugin = self.make_plugin()
        ui, base = self._start(plugin)
        status, body = self._get(base, "/api/badusb")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["queue"], [])
        status, body = self._post(base, "/api/badusb/queue", {"id": "hello"})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual([item["id"] for item in body["queue"]], ["hello"])
        self.assertEqual([item["id"] for item in body["state"]["queue"]], ["hello"])
        status, body = self._post(base, "/api/badusb/queue", {"id": "nope"})
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "unknown_payload")
        status, body = self._post(base, "/api/badusb/queue", {"ids": ["slow", "hello"]})
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in body["queue"]], ["hello", "slow", "hello"])
        status, body = self._post(base, "/api/badusb/queue/remove", {"index": 1})
        self.assertEqual(status, 200)
        self.assertEqual(body["removed"]["id"], "slow")
        status, body = self._post(base, "/api/badusb/queue/remove", {"id": "slow"})
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "not_queued")
        status, body = self._post(base, "/api/badusb/queue/clear", {})
        self.assertEqual(status, 200)
        self.assertEqual(body["queue"], [])
        status, body = self._post(base, "/api/badusb/run-queue", {})
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "empty_queue")

    def test_queue_full_is_a_conflict_and_run_queue_spends_one_arm(self):
        plugin = self.make_plugin(max_queue=1)
        ui, base = self._start(plugin)
        status, body = self._post(base, "/api/badusb/queue", {"id": "hello"})
        self.assertEqual(status, 200)
        status, body = self._post(base, "/api/badusb/queue", {"id": "slow"})
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "queue_full")
        status, body = self._post(base, "/api/badusb/run-queue", {})
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "not_armed")
        self._post(base, "/api/badusb/arm", {"armed": True})
        status, body = self._post(base, "/api/badusb/run-queue", {})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["id"], "hello")
        done = _wait_idle(plugin)
        self.assertEqual(done["history"][0]["id"], "hello")
        self.assertEqual(done["queue"], [])
        self.assertFalse(done["queue_active"])

    def test_payload_browse_api_filters_by_text_category_tag_source_and_valid(self):
        (self.bundled_dir / "sec-wifi.duck").write_text(
            "REM Grab wifi keys" + chr(10) + "REM CATEGORY: sec | TAGS: wifi, creds" + chr(10) + "STRING a" + chr(10),
            encoding="utf-8",
        )
        (self.bundled_dir / "win-notes.duck").write_text(
            "REM Open notepad" + chr(10) + "REM CATEGORY: win | TAGS: notes" + chr(10) + "STRING b" + chr(10),
            encoding="utf-8",
        )
        plugin = self.make_plugin()
        ui, base = self._start(plugin)
        status, raw = self._get(base, "/api/badusb/payloads")
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertEqual(data["total"], 4)
        self.assertEqual(data["count"], 4)
        self.assertEqual(data["tags"], ["creds", "notes", "wifi"])
        self.assertIn({"name": "sec", "count": 1}, data["categories"])
        status, raw = self._get(base, "/api/badusb/payloads?category=sec")
        self.assertEqual([item["id"] for item in json.loads(raw)["payloads"]], ["sec-wifi"])
        status, raw = self._get(base, "/api/badusb/payloads?category=none")
        self.assertEqual(sorted(item["id"] for item in json.loads(raw)["payloads"]), ["hello", "slow"])
        status, raw = self._get(base, "/api/badusb/payloads?tag=wifi")
        self.assertEqual([item["id"] for item in json.loads(raw)["payloads"]], ["sec-wifi"])
        status, raw = self._get(base, "/api/badusb/payloads?q=notepad")
        self.assertEqual([item["id"] for item in json.loads(raw)["payloads"]], ["win-notes"])
        status, raw = self._get(base, "/api/badusb/payloads?q=creds&category=sec&tag=wifi")
        self.assertEqual([item["id"] for item in json.loads(raw)["payloads"]], ["sec-wifi"])
        status, raw = self._get(base, "/api/badusb/payloads?source=user")
        self.assertEqual(json.loads(raw)["payloads"], [])
        status, raw = self._get(base, "/api/badusb/payloads?limit=1")
        reduced = json.loads(raw)
        self.assertEqual((reduced["count"], reduced["total"]), (1, 4))
        self._post(base, "/api/badusb/payloads", {"name": "api cat", "script": "STRING hi", "description": "d", "category": "recon", "tags": ["a", "b"]})
        self._post(base, "/api/badusb/payloads", {"name": "api broken", "script": "NOPE command"})
        status, raw = self._get(base, "/api/badusb/payloads?source=user")
        self.assertEqual([item["id"] for item in json.loads(raw)["payloads"]], ["api-cat", "api-broken"])
        status, raw = self._get(base, "/api/badusb/payloads?valid=0")
        self.assertEqual([item["id"] for item in json.loads(raw)["payloads"]], ["api-broken"])
        status, raw = self._get(base, "/api/badusb/payloads?valid=1")
        self.assertNotIn("api-broken", [item["id"] for item in json.loads(raw)["payloads"]])
        status, raw = self._get(base, "/api/badusb/payloads?category=recon")
        self.assertEqual(json.loads(raw)["payloads"][0]["category"], "recon")
        self.assertEqual(json.loads(raw)["payloads"][0]["tags"], ["a", "b"])

    def test_status_and_ui_state_include_badusb_queue_and_browser(self):
        plugin = self.make_plugin()
        ui, base = self._start(plugin)
        plugin.enqueue("hello")
        ui.shared_state["badusb"] = plugin.snapshot()
        ui.shared_state["ui"] = {
            "badusb": {"open": True, "selected": "hello", "count": 2, "rows": [], "buttons": {}}
        }
        status, body = self._get(base, "/api/status")
        payload = json.loads(body)
        summary = payload["badusb"]
        self.assertEqual(summary["queue_len"], 1)
        self.assertEqual(summary["queue_active"], False)
        self.assertIsNone(summary["current"])
        self.assertEqual(payload["ui"]["badusb"]["selected"], "hello")
        status, body = self._get(base, "/api/state")
        self.assertEqual(json.loads(body)["ui"]["badusb"]["open"], True)


class BadUsbBrowserUiTests(_PluginBase):
    """On-device BadUSB browser: tools tile -> overlay -> arm/run/queue buttons."""

    class _Display:
        def __init__(self):
            self.frames = []
            self.fb = object()
            self.available = True

        def draw_frame(self, image):
            self.frames.append(image)
            return True

        def close(self):
            pass

    def _setup(self, plugin=None, start="tools"):
        from loki_ui import LokiUI

        plugin = plugin if plugin is not None else self.make_plugin()
        self.badusb = plugin
        self.shared = {}
        plugin.on_start(types.SimpleNamespace(shared_state=self.shared))
        plugin.on_tick(self.shared)
        cfg = {
            "plugins": {
                "display": {
                    "scene": "theme",
                    "pages": ["scene", "brain", "tools", "krawl"],
                    "start_page": start,
                }
            }
        }
        self.display = self._Display()
        self.ui = LokiUI(self.display, config=cfg, width=480, height=320)
        self.ui.set_shared_state(self.shared)
        self.ui.render(now=1.0, force=True)
        return self.ui

    def _sync(self, now=1.0):
        self.badusb.on_tick(self.shared)
        self.ui.render(now=now, force=True)
        return self.ui.state["badusb"]

    def _tile(self):
        return [tile for tile in self.ui.state["tiles"] if tile["id"] == "badusb"][0]

    @staticmethod
    def _center(rect):
        return ((rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0)

    @staticmethod
    def _row_center(row):
        return (row["x"] + row["w"] / 2.0, row["y"] + row["h"] / 2.0)

    def _open(self):
        tile = self._tile()
        result = self.ui.tap_at(tile["x"] + tile["w"] / 2.0, tile["y"] + tile["h"] / 2.0)
        self._sync(2.0)
        return result

    def _button(self, name):
        return self._center(self.ui.state["badusb"]["buttons"][name])

    def _wait_queue_idle(self, badusb, tries=500):
        for _ in range(tries):
            snapshot = badusb.snapshot()
            if not snapshot["running"] and not snapshot["queue_active"]:
                return snapshot
            time.sleep(0.01)
        raise AssertionError("queue did not drain in time")

    def test_tools_tile_opens_browser_and_publishes_state(self):
        ui = self._setup()
        tile = self._tile()
        self.assertEqual(tile["title"], "BADUSB")
        self.assertTrue(any("BADUSB:" in line for line in ui.page_lines("tools")))
        self.assertFalse(ui.state["badusb"]["open"])
        self.assertEqual(self._open(), "badusb:open")
        state = ui.state["badusb"]
        self.assertTrue(state["open"])
        self.assertEqual(ui.state["page"], "tools")
        self.assertEqual(state["count"], 2)
        self.assertEqual(state["total"], 2)
        self.assertEqual(state["category"], "all")
        self.assertEqual([row["id"] for row in state["rows"]], ["hello", "slow"])
        self.assertEqual(state["selected"], "hello")
        self.assertEqual(
            sorted(state["buttons"]),
            ["arm", "cat", "close", "next", "prev", "queue", "run", "runq"],
        )
        for rect in state["buttons"].values():
            self.assertGreaterEqual(rect[0], 0)
            self.assertLessEqual(rect[2], 480)
            self.assertLessEqual(rect[3], 320)
        json.dumps(state)
        # the tools tile grid is still published; the overlay paints over the page
        self.assertTrue(ui.state["tiles"])
        frame = self.display.frames[-1]
        self.assertEqual(frame.getpixel((2, 2)), (8, 12, 22))
        # a bare tap inside the browser keeps it open; the strip arrow leaves
        self.assertEqual(ui.tap_at(240, 150), "badusb")
        self.assertTrue(ui.state["badusb"]["open"])
        self.assertEqual(ui.tap_at(6, 320 - 8), "brain")
        self.assertEqual(ui.state["page"], "brain")
        self.assertFalse(ui.state["badusb"]["open"])
        self._sync(3.0)
        self.assertEqual(ui.state["badusb"]["rows"], [])
        self.assertEqual(ui.state["badusb"]["buttons"], {})

    def test_arm_and_run_buttons_drive_the_plugin(self):
        ui = self._setup()
        self._open()
        self.assertEqual(ui.tap_at(*self._button("arm")), "badusb:arm")
        state = self._sync(3.0)
        self.assertTrue(self.badusb.snapshot()["armed"])
        self.assertTrue(state["armed"])
        self.assertEqual(state["message"], "ARMED")
        self.assertEqual(ui.tap_at(*self._button("run")), "badusb:run")
        self._sync(4.0)
        self.assertFalse(self.badusb.snapshot()["armed"])
        done = _wait_idle(self.badusb)
        self.assertEqual(done["history"][0]["id"], "hello")
        self.assertTrue(done["history"][0]["ok"])
        # tapping ARM again toggles to SAFE via disarm
        self.badusb.command("arm", {"armed": True})
        self._sync(5.0)
        self.assertEqual(ui.tap_at(*self._button("arm")), "badusb:disarm")
        self._sync(6.0)
        self.assertFalse(self.badusb.snapshot()["armed"])
        self.assertEqual(ui.state["badusb"]["message"], "SAFE")

    def test_stop_button_stops_a_running_payload(self):
        plugin = BadUsbPlugin(
            {
                "payloads_dir": str(self.user_dir),
                "bundled_dir": str(self.bundled_dir),
                "device": str(self.device),
                "simulate": True,
                "interkey_delay_ms": 0,
                "press_delay_ms": 0,
            },
            clock=self.clock,
        )
        ui = self._setup(plugin)
        self._open()
        rows = ui.state["badusb"]["rows"]
        self.assertEqual([row["id"] for row in rows], ["hello", "slow"])
        self.assertEqual(ui.tap_at(*self._row_center(rows[1])), "badusb:select:slow")
        self.assertEqual(ui.state["badusb"]["selected"], "slow")
        self.badusb.command("arm", {"armed": True})
        self._sync(3.0)
        self.assertEqual(ui.tap_at(*self._button("run")), "badusb:run")
        time.sleep(0.05)
        state = self._sync(4.0)
        self.assertTrue(state["running"])
        self.assertEqual(ui.tap_at(*self._button("run")), "badusb:stop")
        done = _wait_idle(self.badusb)
        self.assertTrue(done["history"][0]["cancelled"])
        self.assertEqual(done["history"][0]["id"], "slow")

    def test_queue_and_run_queue_buttons(self):
        ui = self._setup()
        self._open()
        rows = ui.state["badusb"]["rows"]
        self.assertEqual(ui.tap_at(*self._row_center(rows[1])), "badusb:select:slow")
        self.assertEqual(ui.tap_at(*self._button("queue")), "badusb:queue")
        self._sync(3.0)
        self.assertEqual([item["id"] for item in self.badusb.snapshot()["queue"]], ["slow"])
        self.assertEqual(ui.tap_at(*self._button("next")), "badusb:select:hello")
        self.assertEqual(ui.state["badusb"]["selected"], "hello")
        self.assertEqual(ui.tap_at(*self._button("queue")), "badusb:queue")
        state = self._sync(4.0)
        self.assertEqual([item["id"] for item in self.badusb.snapshot()["queue"]], ["slow", "hello"])
        self.assertEqual(state["queue_len"], 2)
        self.assertEqual(ui.tap_at(*self._button("runq")), "badusb:not_armed")
        self.badusb.command("arm", {"armed": True})
        self._sync(5.0)
        self.assertEqual(ui.tap_at(*self._button("runq")), "badusb:run_queue")
        self._sync(6.0)
        done = self._wait_queue_idle(self.badusb)
        self.assertEqual([entry["id"] for entry in done["history"]], ["hello", "slow"])
        self.assertEqual(done["queue"], [])
        self.assertFalse(done["armed"])

    def test_category_cycle_prev_next_row_select_and_close(self):
        (self.bundled_dir / "sec-wifi.duck").write_text(
            "REM Grab wifi" + chr(10) + "REM CATEGORY: sec | TAGS: wifi" + chr(10) + "STRING w" + chr(10),
            encoding="utf-8",
        )
        ui = self._setup()
        self._open()
        state = ui.state["badusb"]
        self.assertEqual(state["categories"], ["all", "sec", "other"])
        self.assertEqual(state["count"], 3)
        self.assertEqual(ui.tap_at(*self._button("cat")), "badusb:cat:sec")
        state = self._sync(3.0)
        self.assertEqual(state["category"], "sec")
        self.assertEqual(state["count"], 1)
        self.assertEqual([row["id"] for row in state["rows"]], ["sec-wifi"])
        self.assertEqual(state["selected"], "sec-wifi")
        self.assertEqual(ui.tap_at(*self._button("cat")), "badusb:cat:other")
        state = self._sync(4.0)
        self.assertEqual(state["category"], "other")
        self.assertEqual(sorted(row["id"] for row in state["rows"]), ["hello", "slow"])
        self.assertEqual(ui.tap_at(*self._button("prev")), "badusb:select:slow")
        self.assertEqual(ui.tap_at(*self._button("prev")), "badusb:select:hello")
        self.assertEqual(ui.tap_at(*self._button("cat")), "badusb:cat:all")
        state = self._sync(5.0)
        self.assertEqual(state["category"], "all")
        self.assertEqual(state["count"], 3)
        self.assertEqual(ui.tap_at(*self._row_center(state["rows"][2])), "badusb:select:slow")
        self.assertEqual(ui.state["badusb"]["selected"], "slow")
        self.assertEqual(ui.tap_at(*self._button("close")), "badusb:close")
        self.assertFalse(ui.state["badusb"]["open"])
        self._sync(6.0)
        self.assertEqual(ui.state["badusb"]["rows"], [])
        self.assertEqual(ui.state["badusb"]["buttons"], {})
        # tools page tiles are back: another tile's tap advances the page again
        self.assertEqual(ui.tap_at(240, 150), "krawl")

    def test_browser_without_the_plugin_reports_unavailable(self):
        from loki_ui import LokiUI

        cfg = {
            "plugins": {
                "display": {
                    "scene": "theme",
                    "pages": ["scene", "brain", "tools", "krawl"],
                    "start_page": "tools",
                }
            }
        }
        display = self._Display()
        ui = LokiUI(display, config=cfg, width=480, height=320)
        ui.set_shared_state({"system": {"ip": "10.0.0.2"}})
        ui.render(now=1.0, force=True)
        tile = [t for t in ui.state["tiles"] if t["id"] == "badusb"][0]
        self.assertEqual(tile["tag"], "OPT")
        self.assertEqual(ui.tap_at(tile["x"] + tile["w"] / 2.0, tile["y"] + tile["h"] / 2.0), "badusb:open")
        ui.render(now=2.0, force=True)
        state = ui.state["badusb"]
        self.assertTrue(state["open"])
        self.assertEqual(state["count"], 0)
        self.assertEqual(state["rows"], [])
        self.assertEqual(ui.tap_at(*self._center(state["buttons"]["arm"])), "badusb:unavailable")
        self.assertIn("not running", ui.state["badusb"]["message"])
        self.assertEqual(ui.tap_at(*self._center(state["buttons"]["run"])), "badusb:unknown_payload")
        ui.set_page("scene")
        self.assertFalse(ui.state["badusb"]["open"])


class GadgetScriptTests(unittest.TestCase):
    def test_setup_script_has_valid_bash_syntax_and_boot_keyboard_descriptor(self):
        script = ROOT / "scripts" / "setup_badusb_gadget.sh"
        text = script.read_text(encoding="utf-8")
        self.assertIn("functions/hid.usb0", text)
        self.assertIn("/dev/hidg0", text)
        self.assertIn("modprobe libcomposite", text)
        try:
            result = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            self.skipTest("bash is not available on this machine")
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
