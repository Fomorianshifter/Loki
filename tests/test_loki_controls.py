"""Tests for the live Loki control plane (plugins/loki_controls.py + loki_control_api.py)."""

import base64
import contextlib
import inspect
import json
import tempfile
import time
import types
import unittest
from http import HTTPStatus
from unittest import mock
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import loki_control_api as api
import main
from plugins.loki_controls import (
    ACTION_DEFS,
    DEFAULT_ACTIONS,
    LokiControlsPlugin,
    normalize_action_list,
    summarize_capture,
)
from web_ui import ConfigWebUI


# ---------------------------------------------------------------------------
# harness


class _FakeUI:
    """Just enough LokiUI for renderer-owner discovery."""

    def __init__(self):
        self._renderers = {}

    def register_renderer(self, name, fn, priority=50):
        self._renderers[name] = {"name": name, "fn": fn, "priority": priority, "seq": 1}


class _FakeThread:
    def __init__(self, alive=True):
        self.alive = alive

    def is_alive(self):
        return self.alive


def _refresh_state(sup):
    engines = {}
    running = 0
    degraded = 0
    for name, st in sup._status.items():
        view = {"status": st.get("status", "idle")}
        if st.get("standin"):
            view["standin"] = True
        engines[name] = view
        if view["status"] in ("running", "ok", "idle", "waiting"):
            running += 1
        if view["status"] in ("degraded", "error", "failed"):
            degraded += 1
    sup.state = {
        "summary": {
            "total": len(sup._status),
            "running": running,
            "degraded": degraded,
            "crack_count": sup.crack_count,
        },
        "engines": engines,
        "iface": sup.iface,
        "cracks": [],
    }


class _FakeSupervisor:
    """Capture supervisor double: status rows, tick(), self-heal."""

    def __init__(self, engines=None, *, crack_count=0, on_tick=None, heal_thread=None,
                 heal_starts_thread=True):
        self.now = 100.0
        self._clock = lambda: self.now
        self._status = {
            name: {"status": status, "next_run": None} for name, status in (engines or {}).items()
        }
        self._specs_by_name = {name: object() for name in self._status}
        self._heal_thread = heal_thread
        self.heal_starts_thread = heal_starts_thread
        self.healed = []
        self.ticks = []
        self.crack_count = crack_count
        self.iface = "wlan1"
        self.on_tick = on_tick
        self.state = {}
        _refresh_state(self)

    def tick(self, now=None):
        self.ticks.append(now)
        if callable(self.on_tick):
            self.on_tick(self)
        _refresh_state(self)

    def _maybe_self_heal(self, names):
        self.healed.append(list(names))
        if self.heal_starts_thread:
            self._heal_thread = _FakeThread(True)


class _FakeCaptureOwner:
    """Stands in for CaptureEnginesPlugin: a bound renderer + .supervisor."""

    def __init__(self, supervisor):
        self.supervisor = supervisor

    def render(self, width, height):
        return None


def _make_plugin(cfg=None, shared=None, ui=None):
    shared = shared if shared is not None else {}
    ui = ui if ui is not None else _FakeUI()
    plugin = LokiControlsPlugin(cfg or {})
    loki = types.SimpleNamespace(shared_state=shared, ui=ui)
    plugin.on_start(loki)
    return plugin, shared, ui


def _tick(plugin, shared, frame=None):
    """on_tick + the shared_state.update() half of main.py's frame swap."""
    frame = {} if frame is None else frame
    plugin.on_tick(frame)
    shared.update(frame)
    return frame


def _cap_state(**overrides):
    state = {
        "summary": {"total": 14, "running": 5, "degraded": 2, "crack_count": 2},
        "engines": {
            "bettercap": {"status": "running"},
            "metasploit": {"status": "degraded", "standin": True},
            "hashcat": {"status": "idle"},
            "hcxtools": {"status": "idle"},
        },
        "iface": "wlan1",
        "cracks": [{"ssid": "Cafe", "passwd": "latte", "key": "Cafe|latte"}],
    }
    state.update(overrides)
    return state


def _frame_with(**extra):
    frame = {
        "capture_engines": _cap_state(),
        "a2c_brain": {"current_action": "scan", "last_reward": 3.85},
        "system": {"ip": "10.0.0.42", "cpu_temp": 47.2},
    }
    frame.update(extra)
    return frame


def _write_config(directory, auth=False):
    text = "enabled = true\n"
    if auth:
        text += (
            '[ui.web]\nauth = true\nusername = "loki"\npassword = "secret"\n'
        )
    path = Path(directory) / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


@contextlib.contextmanager
def _serve(shared, auth=False, attach=True):
    with tempfile.TemporaryDirectory() as directory:
        path = _write_config(directory, auth=auth)
        ui = ConfigWebUI(path, port=0, shared_state=shared)
        if attach:
            api.attach_web_routes(ui)
        ui.start()
        try:
            yield ui, ui.server.server_address[1]
        finally:
            ui.stop()


def _auth_header():
    return "Basic " + base64.b64encode(b"loki:secret").decode()


# ---------------------------------------------------------------------------
# state mirror


class MirrorTests(unittest.TestCase):
    def test_empty_shared_state_publishes_default_actions_and_idle(self):
        plugin, shared, _ = _make_plugin()
        block = shared["loki_controls"]
        self.assertEqual([a["id"] for a in block["actions"]], list(DEFAULT_ACTIONS))
        self.assertEqual([a["short"] for a in block["actions"]], ["SCAN", "MSF", "FIX", "CRK"])
        self.assertEqual([a["label"] for a in block["actions"]], ["Scan", "MSF", "Fix", "Crack"])
        for row in block["actions"]:
            self.assertIsInstance(row["enabled"], bool)
            self.assertIsInstance(row["active"], bool)
        live = block["live"]
        self.assertEqual(live["doing"], "idle")
        self.assertNotIn("engines_total", live)
        self.assertNotIn("reward", live)
        self.assertNotIn("cracks", live)
        self.assertIsNone(live["last_event"])
        self.assertEqual(live["queue"], 0)
        self.assertEqual(block["source"], "loki_controls")
        json.dumps(block)  # JSON-safe
        self.assertEqual(plugin.state, block)

    def test_full_live_state_mirrors_every_field(self):
        plugin, shared, _ = _make_plugin()
        frame = _frame_with()
        plugin.on_tick(frame)
        block = frame["loki_controls"]
        live = block["live"]
        self.assertEqual(live["doing"], "scanning wlan1")
        self.assertEqual(live["engines_running"], 5)
        self.assertEqual(live["engines_total"], 14)
        self.assertEqual(live["reward"], 3.85)
        self.assertEqual(live["cracks"], 2)
        self.assertEqual(live["ip"], "10.0.0.42")
        self.assertEqual(live["temp"], 47.2)
        self.assertEqual(live["degraded"], 2)
        self.assertEqual(live["iface"], "wlan1")
        self.assertEqual(live["action"], "scan")
        self.assertFalse(live["heal_pending"])
        self.assertEqual(live["queue"], 0)
        rows = {a["id"]: a for a in block["actions"]}
        self.assertTrue(rows["scan"]["active"])          # brain action is scan
        self.assertTrue(rows["msf"]["enabled"])
        self.assertFalse(rows["msf"]["active"])
        self.assertTrue(rows["fix"]["enabled"])          # degraded engines exist
        self.assertFalse(rows["fix"]["active"])
        self.assertTrue(rows["crack"]["enabled"])
        self.assertFalse(rows["crack"]["active"])

    def test_memtemp_and_system_ips_are_fallbacks_for_ip_and_temp(self):
        plugin, shared, _ = _make_plugin()
        _tick(plugin, shared, {"memtemp": {"cpu_temp": 51.5, "ip": "192.168.1.9"}})
        live = shared["loki_controls"]["live"]
        self.assertEqual(live["ip"], "192.168.1.9")
        self.assertEqual(live["temp"], 51.5)
        plugin2, shared2, _ = _make_plugin()
        _tick(plugin2, shared2, {"system": {"ips": ["10.1.1.2", "10.1.1.3"]}})
        self.assertEqual(shared2["loki_controls"]["live"]["ip"], "10.1.1.2")
        # system wins over memtemp when both exist
        _tick(plugin, shared, {"system": {"ip": "10.0.0.7", "cpu_temp": 40.0},
                               "memtemp": {"ip": "192.168.1.9", "cpu_temp": 51.5}})
        live = shared["loki_controls"]["live"]
        self.assertEqual(live["ip"], "10.0.0.7")
        self.assertEqual(live["temp"], 40.0)

    def test_doing_phrases_follow_brain_heal_and_hashcat(self):
        plugin, shared, _ = _make_plugin()
        cases = [
            ("scan", "scanning wlan1"),
            ("channel_hop", "channel hopping"),
            ("focus_ap", "focusing AP"),
            ("cooldown", "cooling down"),
            ("idle", "idle"),
        ]
        for action, phrase in cases:
            with self.subTest(action=action):
                frame = {"a2c_brain": {"current_action": action, "last_reward": 0.0}}
                plugin.on_tick(frame)
                self.assertEqual(frame["loki_controls"]["live"]["doing"], phrase)
        frame = {"capture_engines": _cap_state(self_heal_pending=True)}
        plugin.on_tick(frame)
        self.assertEqual(frame["loki_controls"]["live"]["doing"], "healing engines")
        self.assertTrue({a["id"]: a for a in frame["loki_controls"]["actions"]}["fix"]["active"])
        frame = {"capture_engines": _cap_state(engines={"hashcat": {"status": "running"}})}
        plugin.on_tick(frame)
        self.assertEqual(frame["loki_controls"]["live"]["doing"], "cracking handshakes")
        self.assertTrue({a["id"]: a for a in frame["loki_controls"]["actions"]}["crack"]["active"])
        frame = {"capture_engines": _cap_state(summary={"total": 14, "running": 0})}
        plugin.on_tick(frame)
        self.assertEqual(frame["loki_controls"]["live"]["doing"], "waiting for engines")

    def test_action_flags_for_msf_fix_and_crack(self):
        plugin, shared, _ = _make_plugin()
        _tick(plugin, shared, {"capture_engines": _cap_state(engines={
            "metasploit": {"status": "disabled"},
            "hashcat": {"status": "disabled"},
        }, summary={"total": 14, "running": 0, "degraded": 0, "crack_count": 0},
            cracks=[])})
        rows = {a["id"]: a for a in shared["loki_controls"]["actions"]}
        self.assertFalse(rows["msf"]["enabled"])
        self.assertFalse(rows["crack"]["enabled"])
        self.assertFalse(rows["fix"]["enabled"])
        _tick(plugin, shared, {"capture_engines": _cap_state(engines={
            "metasploit": {"status": "running"},
            "hashcat": {"status": "running"},
        }, summary={"total": 14, "running": 3, "degraded": 0, "crack_count": 1})})
        rows = {a["id"]: a for a in shared["loki_controls"]["actions"]}
        self.assertTrue(rows["msf"]["enabled"])
        self.assertTrue(rows["msf"]["active"])       # real msfconsole running
        self.assertTrue(rows["crack"]["active"])
        self.assertFalse(rows["fix"]["enabled"])     # nothing fixable
        # stand-in metasploit must not count as live
        _tick(plugin, shared, {"capture_engines": _cap_state(engines={
            "metasploit": {"status": "running", "standin": True},
            "hashcat": {"status": "idle"},
        }, summary={"total": 14, "running": 2, "degraded": 1, "crack_count": 0})})
        rows = {a["id"]: a for a in shared["loki_controls"]["actions"]}
        self.assertFalse(rows["msf"]["active"])

    def test_malformed_shared_state_never_raises(self):
        plugin, shared, _ = _make_plugin()
        junk_frames = [
            {"capture_engines": "junk", "a2c_brain": [1, 2], "system": 5, "memtemp": None},
            {"capture_engines": {"summary": "x", "engines": [], "cracks": "y", "iface": 7}},
            {"capture_engines": {"engines": {"x": "nope", "metasploit": {"status": 9}},
                                 "summary": {"total": "abc", "running": object()}}},
            {"a2c_brain": {"current_action": 12, "last_reward": "nan"}},
            {"system": {"ip": 5, "ips": "no", "cpu_temp": "cold"}},
        ]
        for frame in junk_frames:
            plugin.on_tick(frame)
            block = frame["loki_controls"]
            self.assertIsInstance(block["live"]["doing"], str)
            json.dumps(block)
        plugin.on_tick(None)
        plugin.on_tick("junk")

    def test_summarize_capture_reads_both_base_and_merged_shapes(self):
        base = {"summary": {"total": 14, "running": 5, "degraded": 3},
                "engines": {"a": {"status": "running"}}, "cracks": [{"ssid": "x"}]}
        info = summarize_capture(base)
        self.assertEqual(info["crack_count"], 1)
        self.assertEqual(info["total"], 14)
        self.assertEqual(info["running"], 5)
        merged = {"summary": {"total": 14, "running": 4, "crack_count": 7, "cracks": []},
                  "engines": {"metasploit": {"status": "running"}}}
        info = summarize_capture(merged)
        self.assertEqual(info["crack_count"], 7)
        self.assertTrue(info["msf_live"])
        info = summarize_capture(None)
        self.assertFalse(info["has_capture"])
        self.assertIsNone(info["crack_count"])
        # running/degraded derived from engine rows when the summary lacks them
        derived = {"engines": {"a": {"status": "running"}, "b": {"status": "degraded"},
                                "c": {"status": "waiting"}}}
        info = summarize_capture(derived)
        self.assertEqual(info["running"], 2)
        self.assertEqual(info["degraded"], 1)
        self.assertEqual(info["fixable"], 2)

    def test_action_list_normalization_and_config(self):
        self.assertEqual(normalize_action_list(None), ["scan", "msf", "fix", "crack"])
        self.assertEqual(normalize_action_list([]), ["scan", "msf", "fix", "crack"])
        self.assertEqual(normalize_action_list(["crack", "scan", "crk", "nope"]),
                         ["crack", "scan"])
        self.assertEqual(normalize_action_list("scan msf"), ["scan", "msf"])
        plugin, shared, _ = _make_plugin({"actions": ["crack", "scan"],
                                          "hold_seconds": 999,
                                          "max_queue": 0,
                                          "history_size": 1000,
                                          "iface": "wlan9"})
        self.assertEqual([a["id"] for a in shared["loki_controls"]["actions"]],
                         ["crack", "scan"])
        self.assertEqual(plugin._hold_seconds, 60.0)
        self.assertEqual(plugin._max_queue, 1)
        self.assertEqual(plugin._history_size, 64)
        _tick(plugin, shared, {"capture_engines": _cap_state()})
        self.assertEqual(shared["loki_controls"]["live"]["iface"], "wlan9")

    def test_hold_phrase_and_active_flag_expire(self):
        plugin, shared, _ = _make_plugin({"hold_seconds": 30})
        idle = {"a2c_brain": {"current_action": "idle", "last_reward": 0.0}}
        _tick(plugin, shared, idle)
        self.assertEqual(shared["loki_controls"]["live"]["doing"], "idle")
        result = plugin.control_action("scan", source="screen")
        self.assertTrue(result["ok"])
        _tick(plugin, shared, {"a2c_brain": {"current_action": "idle", "last_reward": 0.0}})
        live = shared["loki_controls"]["live"]
        self.assertEqual(live["doing"], "scanning wlan1")
        rows = {a["id"]: a for a in shared["loki_controls"]["actions"]}
        self.assertTrue(rows["scan"]["active"])
        # force the hold to expire
        plugin._hold["scan"] = time.time() - 1.0
        _tick(plugin, shared, {"a2c_brain": {"current_action": "idle", "last_reward": 0.0}})
        self.assertEqual(shared["loki_controls"]["live"]["doing"], "idle")
        rows = {a["id"]: a for a in shared["loki_controls"]["actions"]}
        self.assertFalse(rows["scan"]["active"])


# ---------------------------------------------------------------------------
# control_action + the four real actions against a supervisor double


class ActionTests(unittest.TestCase):
    def test_scan_nudges_degraded_engines_and_ticks(self):
        sup = _FakeSupervisor({"bettercap": "degraded", "hashcat": "idle",
                               "kismet": "waiting", "airgeddon": "hardware"})
        plugin, shared, _ = _make_plugin()
        plugin.attach_capture(sup)
        result = plugin.control_action("scan", source="screen")
        self.assertTrue(result["ok"])
        self.assertEqual(result["id"], "scan")
        self.assertEqual(result["label"], "Scan")
        self.assertEqual(result["source"], "screen")
        self.assertEqual(result["message"], "scan: 2/4 engines")
        self.assertEqual(sup.ticks, [100.0])
        for name in ("bettercap", "kismet", "airgeddon"):
            self.assertEqual(sup._status[name]["next_run"], 100.0, name)
        self.assertIsNone(sup._status["hashcat"]["next_run"])
        self.assertTrue(result["ts"] > 0)
        live = shared["loki_controls"]["live"]
        self.assertEqual(live["doing"], "scanning wlan1")
        self.assertEqual(live["last_event"]["text"], result["message"])
        self.assertEqual(live["last_event"]["action"], "scan")
        self.assertEqual(live["last_event"]["source"], "screen")
        self.assertTrue(live["last_event"]["id"].startswith("scan:"))
        self.assertTrue(live["last_event"]["ok"])
        self.assertEqual(shared["loki_controls"]["last_result"]["id"], "scan")
        self.assertEqual(shared["loki_controls"]["executed"], 1)

    def test_scan_without_supervisor_still_reports(self):
        plugin, shared, _ = _make_plugin()
        result = plugin.control_action("scan")
        self.assertTrue(result["ok"])
        self.assertEqual(result["message"], "scan requested")
        self.assertEqual(shared["loki_controls"]["live"]["doing"], "scanning wlan1")

    def test_supervisor_is_discovered_through_the_ui_renderer_registry(self):
        sup = _FakeSupervisor({"bettercap": "degraded"})
        ui = _FakeUI()
        owner = _FakeCaptureOwner(sup)
        ui.register_renderer("capture_engines", owner.render, priority=5)
        plugin, shared, _ = _make_plugin(ui=ui)
        self.assertIs(plugin._supervisor(), sup)
        result = plugin.control_action("scan")
        self.assertEqual(result["message"], "scan: 0/1 engines")
        self.assertEqual(sup.ticks, [100.0])

    def test_msf_reports_running_when_tick_launches_console(self):
        def flip(sup):
            sup._status["metasploit"]["status"] = "running"
            sup._status["metasploit"].pop("standin", None)

        sup = _FakeSupervisor({"metasploit": "degraded"}, on_tick=flip)
        plugin, shared, _ = _make_plugin()
        plugin.attach_capture(sup)
        result = plugin.control_action("msf", source="screen")
        self.assertTrue(result["ok"])
        self.assertEqual(result["message"], "msfconsole running")
        self.assertEqual(sup._status["metasploit"]["next_run"], 100.0)
        self.assertEqual(shared["loki_controls"]["live"]["doing"], "running msfconsole")
        self.assertTrue({a["id"]: a for a in shared["loki_controls"]["actions"]}["msf"]["active"])

    def test_msf_stays_degraded_and_disabled_paths(self):
        sup = _FakeSupervisor({"metasploit": "degraded"})
        plugin, shared, _ = _make_plugin()
        plugin.attach_capture(sup)
        result = plugin.control_action("msf")
        self.assertTrue(result["ok"])
        self.assertEqual(result["message"], "msf: degraded")
        self.assertEqual(shared["loki_controls"]["live"]["doing"], "starting msfconsole")
        sup2 = _FakeSupervisor({"metasploit": "disabled"})
        plugin2, _, _ = _make_plugin()
        plugin2.attach_capture(sup2)
        result = plugin2.control_action("msf")
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "msf: metasploit disabled")

    def test_fix_starts_self_heal_and_respects_the_running_thread(self):
        sup = _FakeSupervisor({"bettercap": "degraded", "kismet": "waiting", "hashcat": "idle"})
        plugin, shared, _ = _make_plugin()
        plugin.attach_capture(sup)
        result = plugin.control_action("fix", source="screen")
        self.assertTrue(result["ok"])
        self.assertEqual(result["message"], "fix: healing 2 engines")
        self.assertEqual(sup.healed, [["bettercap", "kismet"]])
        self.assertEqual(shared["loki_controls"]["live"]["doing"], "healing engines")
        again = plugin.control_action("fix")
        self.assertEqual(again["message"], "fix: already healing")
        self.assertEqual(len(sup.healed), 1)
        # a finished heal thread is cleared so FIX can run again
        sup._heal_thread = _FakeThread(False)
        third = plugin.control_action("fix")
        self.assertEqual(third["message"], "fix: healing 2 engines")
        self.assertEqual(len(sup.healed), 2)

    def test_fix_falls_back_to_retry_when_no_installer_starts(self):
        sup = _FakeSupervisor({"bettercap": "degraded", "kismet": "waiting"},
                              heal_starts_thread=False)
        plugin, shared, _ = _make_plugin()
        plugin.attach_capture(sup)
        result = plugin.control_action("fix")
        self.assertTrue(result["ok"])
        self.assertEqual(result["message"], "fix: retrying 2 engines")
        self.assertEqual(sup._status["bettercap"]["next_run"], 100.0)
        self.assertEqual(sup.ticks, [100.0])

    def test_fix_reports_nothing_to_fix(self):
        sup = _FakeSupervisor({"bettercap": "running", "hashcat": "idle"})
        plugin, shared, _ = _make_plugin()
        plugin.attach_capture(sup)
        result = plugin.control_action("fix")
        self.assertTrue(result["ok"])
        self.assertEqual(result["message"], "nothing to fix")
        self.assertEqual(sup.healed, [])
        self.assertEqual(shared["loki_controls"]["live"]["doing"], "idle")

    def test_crack_makes_hcxtools_and_hashcat_due_now(self):
        sup = _FakeSupervisor({"hcxtools": "idle", "hashcat": "idle", "bettercap": "running"})
        plugin, shared, _ = _make_plugin()
        plugin.attach_capture(sup)
        result = plugin.control_action("crk", source="screen")
        self.assertTrue(result["ok"])
        self.assertEqual(result["id"], "crack")
        self.assertEqual(result["message"], "crack: queued for hashcat")
        self.assertEqual(sup._status["hcxtools"]["next_run"], 100.0)
        self.assertEqual(sup._status["hashcat"]["next_run"], 100.0)
        self.assertIsNone(sup._status["bettercap"]["next_run"])
        self.assertEqual(len(sup.ticks), 1)
        self.assertEqual(shared["loki_controls"]["live"]["doing"], "cracking handshakes")

    def test_crack_reports_existing_cracks(self):
        sup = _FakeSupervisor({"hcxtools": "idle", "hashcat": "idle"}, crack_count=2)
        plugin, shared, _ = _make_plugin()
        plugin.attach_capture(sup)
        result = plugin.control_action("crack")
        self.assertTrue(result["ok"])
        self.assertEqual(result["message"], "crack: 2 cracked · queued")
        sup2 = _FakeSupervisor({}, crack_count=2)
        plugin2, _, _ = _make_plugin()
        plugin2.attach_capture(sup2)
        result = plugin2.control_action("crack")
        self.assertTrue(result["ok"])
        self.assertEqual(result["message"], "crack: 2 cracked")
        sup3 = _FakeSupervisor({})
        plugin3, _, _ = _make_plugin()
        plugin3.attach_capture(sup3)
        result = plugin3.control_action("crack")
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "crack: nothing to crack")

    def test_unknown_alias_uppercase_and_raising_handler(self):
        plugin, shared, _ = _make_plugin()
        unknown = plugin.control_action("bogus", source="web")
        self.assertFalse(unknown["ok"])
        self.assertEqual(unknown["error"], "unknown")
        self.assertIn("unknown control", unknown["message"])
        self.assertEqual(shared["loki_controls"]["ignored"], 1)
        self.assertEqual(plugin.control_action("MSF")["id"], "msf")
        self.assertEqual(plugin.control_action(" metasploit ")["id"], "msf")
        self.assertEqual(plugin.control_action("crk")["id"], "crack")

        def boom(now, data):
            raise RuntimeError("boom")

        plugin._do_scan = boom
        result = plugin.control_action("scan")
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "scan failed: RuntimeError")
        self.assertEqual(shared["loki_controls"]["last_result"]["ok"], False)

    def test_signature_accepts_source_like_loki_ui_calls_it(self):
        plugin, shared, _ = _make_plugin()
        hook = shared["control_action"]
        params = inspect.signature(hook).parameters
        self.assertIn("source", params)
        self.assertNotIn("source", inspect.signature(lambda a: None).parameters)
        result = hook("scan", source="screen")
        self.assertEqual(result["source"], "screen")
        result = hook("scan")
        self.assertEqual(result["source"], "api")

    def test_event_ids_are_unique_and_history_is_bounded(self):
        plugin, shared, _ = _make_plugin({"history_size": 3})
        ids = []
        for _ in range(5):
            result = plugin.control_action("scan")
            ids.append(shared["loki_controls"]["live"]["last_event"]["id"])
            self.assertEqual(shared["loki_controls"]["live"]["last_event"]["text"],
                             result["message"])
        self.assertEqual(len(set(ids)), 5)
        block = shared["loki_controls"]
        self.assertEqual(len(block["history"]), 3)
        self.assertEqual(block["executed"], 5)
        self.assertEqual([h["id"] for h in block["history"]], ["scan"] * 3)
        json.dumps(block)


# ---------------------------------------------------------------------------
# queue + main.py frame protocol


class QueueAndFrameTests(unittest.TestCase):
    def test_queue_entries_are_drained_once_with_source(self):
        plugin, shared, _ = _make_plugin()
        plugin.on_tick({})
        queue = shared["control_queue"]
        self.assertIs(queue, plugin._queue)
        queue.append({"id": "scan", "ts": 1.0, "source": "screen"})
        queue.append("crk")
        queue.append({"id": "msf", "source": "web"})
        frame = {}
        plugin.on_tick(frame)
        block = frame["loki_controls"]
        self.assertEqual(block["executed"], 3)
        self.assertEqual([h["id"] for h in block["history"]], ["scan", "crack", "msf"])
        self.assertEqual([h["source"] for h in block["history"]], ["screen", "queue", "web"])
        self.assertEqual(len(plugin._queue), 0)
        plugin.on_tick(frame)
        self.assertEqual(frame["loki_controls"]["executed"], 3)  # not re-run

    def test_junk_queue_entries_are_ignored(self):
        plugin, shared, _ = _make_plugin()
        plugin.on_tick({})
        shared["control_queue"].extend([123, None, {"id": 5}, {"x": 1}, {"id": "nope"}, ""])
        frame = {}
        plugin.on_tick(frame)
        self.assertEqual(frame["loki_controls"]["executed"], 0)
        self.assertEqual(frame["loki_controls"]["ignored"], 6)
        self.assertEqual(len(plugin._queue), 0)

    def test_queue_is_bounded_and_counts_dropped_oldest(self):
        plugin, shared, _ = _make_plugin({"max_queue": 2})
        plugin.on_tick({})
        for _ in range(5):
            shared["control_queue"].append({"id": "scan", "source": "screen"})
        frame = {}
        plugin.on_tick(frame)
        self.assertEqual(frame["loki_controls"]["executed"], 2)
        self.assertEqual(frame["loki_controls"]["dropped"], 3)
        self.assertEqual(len(plugin._queue), 0)

    def test_foreign_queue_list_is_adopted(self):
        plugin, shared, _ = _make_plugin()
        frame = {"control_queue": [{"id": "scan", "source": "screen"}]}
        plugin.on_tick(frame)
        self.assertIs(frame["control_queue"], plugin._queue)
        self.assertEqual(frame["loki_controls"]["executed"], 1)
        self.assertEqual(len(plugin._queue), 0)

    def test_pre_start_queue_entries_are_adopted_and_drained(self):
        shared = {"control_queue": [{"id": "scan", "ts": 1.0, "source": "pre"}]}
        queue = shared["control_queue"]
        plugin, shared, _ = _make_plugin(shared=shared)
        self.assertIs(plugin._queue, queue)
        frame = {}
        plugin.on_tick(frame)
        self.assertEqual(frame["loki_controls"]["executed"], 1)
        self.assertEqual(frame["loki_controls"]["history"][0]["source"], "pre")

    def test_main_loop_frame_swap_keeps_the_three_control_keys_alive(self):
        plugin, root, _ = _make_plugin()
        plugin._capture = _FakeSupervisor({"bettercap": "degraded"})

        def swap(frame):
            root.update(frame)
            for stale in [key for key in root if key not in frame]:
                del root[stale]

        for _ in range(3):
            frame = {"capture_engines": _cap_state(), "a2c_brain": {"current_action": "idle"}}
            plugin.on_tick(frame)
            self.assertIn("loki_controls", frame)
            self.assertIn("control_queue", frame)
            self.assertIn("control_action", frame)
            swap(frame)
        first_queue = root["control_queue"]
        self.assertIs(first_queue, plugin._queue)
        self.assertTrue(callable(root["control_action"]))
        self.assertEqual([a["id"] for a in root["loki_controls"]["actions"]],
                         ["scan", "msf", "fix", "crack"])
        # a screen tap (loki_ui.press_scene_control style) runs through the root dict
        result = root["control_action"]("scan", source="screen")
        self.assertTrue(result["ok"])
        # queue append through the root dict is drained on the next frame
        root["control_queue"].append({"id": "crack", "ts": time.time(), "source": "screen"})
        frame = {"capture_engines": _cap_state(), "a2c_brain": {"current_action": "idle"}}
        plugin.on_tick(frame)
        swap(frame)
        self.assertIs(root["control_queue"], first_queue)
        self.assertEqual(root["loki_controls"]["live"]["last_event"]["action"], "crack")
        self.assertEqual(root["loki_controls"]["executed"], 2)
        self.assertEqual(root["loki_controls"]["live"]["engines_total"], 14)

    def test_frame_snapshot_falls_back_to_root_when_frame_lacks_state(self):
        plugin, root, _ = _make_plugin()
        frame = _frame_with()
        plugin.on_tick(frame)
        root.update(frame)
        bare = {}
        plugin.on_tick(bare)
        live = bare["loki_controls"]["live"]
        self.assertEqual(live["engines_running"], 5)
        self.assertEqual(live["reward"], 3.85)
        self.assertEqual(live["doing"], "scanning wlan1")


# ---------------------------------------------------------------------------
# pure API layer


class ApiFunctionTests(unittest.TestCase):
    def _shared(self, cfg=None):
        plugin, shared, _ = _make_plugin(cfg)
        frame = _frame_with()
        plugin.on_tick(frame)
        shared.update(frame)
        return plugin, shared

    def test_controls_and_live_payloads(self):
        plugin, shared = self._shared()
        status, payload = api.control_get("/api/controls", shared)
        self.assertEqual(status, HTTPStatus.OK)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["ready"])
        self.assertEqual([a["id"] for a in payload["actions"]],
                         ["scan", "msf", "fix", "crack"])
        self.assertEqual(payload["live"]["doing"], "scanning wlan1")
        self.assertEqual(payload["live"]["engines_running"], 5)
        self.assertEqual(payload["queue"], [])
        self.assertEqual(payload["queue_len"], 0)
        json.dumps(payload)
        status, payload = api.control_get("/api/live", shared)
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(payload["doing"], "scanning wlan1")
        self.assertEqual(payload["live"]["reward"], 3.85)
        # unknown + missing shared state
        self.assertEqual(api.control_get("/api/nope", shared)[0], HTTPStatus.NOT_FOUND)
        status, payload = api.control_get("/api/controls", None)
        self.assertEqual(status, HTTPStatus.OK)
        self.assertFalse(payload["ready"])
        self.assertEqual(payload["actions"], [])

    def test_get_one_control_describes_without_running(self):
        plugin, shared = self._shared()
        status, payload = api.control_get("/api/control/scan", shared)
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(payload["id"], "scan")
        self.assertTrue(payload["enabled"])
        self.assertTrue(payload["active"])
        self.assertEqual(payload["action"]["short"], "SCAN")
        self.assertEqual(plugin.state["executed"], 0)
        self.assertEqual(api.control_get("/api/control/nope", shared)[0], HTTPStatus.NOT_FOUND)
        self.assertEqual(api.control_get("/api/control/", shared)[0], HTTPStatus.NOT_FOUND)
        # aliases resolve
        status, payload = api.control_get("/api/control/crk", shared)
        self.assertEqual((status, payload["id"]), (HTTPStatus.OK, "crack"))

    def test_post_runs_the_hook_and_returns_its_result(self):
        plugin, shared = self._shared()
        status, payload = api.control_post("/api/control/scan", {}, shared)
        self.assertEqual(status, HTTPStatus.OK)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["id"], "scan")
        self.assertEqual(payload["source"], "api")
        self.assertIn("scan", payload["message"])
        status, payload = api.control_post("/api/control/crk", {"source": "web"}, shared)
        self.assertEqual((status, payload["id"], payload["source"]),
                         (HTTPStatus.OK, "crack", "web"))
        status, payload = api.control_post("/api/control", {"id": "msf"}, shared)
        self.assertEqual((status, payload["id"]), (HTTPStatus.OK, "msf"))
        status, payload = api.control_post("/api/control", {}, shared)
        self.assertEqual(status, HTTPStatus.BAD_REQUEST)
        status, payload = api.control_post("/api/control/nope", {}, shared)
        self.assertEqual(status, HTTPStatus.NOT_FOUND)
        self.assertEqual(payload["error"], "unknown control")
        self.assertEqual(api.control_post("/api/nope", {"id": "scan"}, shared)[0],
                         HTTPStatus.NOT_FOUND)

    def test_post_404s_an_id_missing_from_the_published_actions(self):
        plugin, _, _ = _make_plugin({"actions": ["scan", "crack"]})
        shared = {}
        plugin._root = shared
        plugin.on_tick(shared)
        self.assertEqual(api.control_post("/api/control/msf", {}, shared)[0],
                         HTTPStatus.NOT_FOUND)
        self.assertEqual(api.control_post("/api/control/scan", {}, shared)[0],
                         HTTPStatus.OK)

    def test_post_without_hook_queues_and_returns_202(self):
        shared = {}
        status, payload = api.control_post("/api/control/scan", {}, shared)
        self.assertEqual(status, HTTPStatus.ACCEPTED)
        self.assertTrue(payload["queued"])
        self.assertEqual(payload["id"], "scan")
        self.assertEqual(shared["control_queue"][0]["id"], "scan")
        self.assertEqual(shared["control_queue"][0]["source"], "api")
        self.assertEqual(api.control_post("/api/control/nope", {}, shared)[0],
                         HTTPStatus.NOT_FOUND)
        self.assertEqual(api.control_post("/api/control", {"id": "crack"}, shared)[0],
                         HTTPStatus.ACCEPTED)
        self.assertEqual(len(shared["control_queue"]), 2)

    def test_post_hook_error_and_legacy_signature(self):
        shared = {"control_action": lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))}
        status, payload = api.control_post("/api/control/scan", {}, shared)
        self.assertEqual(status, HTTPStatus.INTERNAL_SERVER_ERROR)
        self.assertFalse(payload["ok"])
        shared = {"control_action": lambda aid: {"ok": True, "message": "legacy " + aid}}
        status, payload = api.control_post("/api/control/scan", {}, shared)
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(payload["message"], "legacy scan")

    def test_parse_body_and_weird_values_are_json_safe(self):
        self.assertEqual(api.parse_body('{"id": "scan"}', "application/json"), ({"id": "scan"}, ""))
        self.assertEqual(api.parse_body("id=crack", "application/x-www-form-urlencoded"),
                         ({"id": "crack"}, ""))
        self.assertEqual(api.parse_body("", ""), ({}, ""))
        self.assertEqual(api.parse_body("{bad", "application/json"), (None, "invalid json"))
        self.assertEqual(api.parse_body("[1]", "application/json"), (None, "invalid json"))
        shared = {"loki_controls": {"actions": [object(), {"id": "scan"}],
                                    "live": {"doing": 5, "reward": float("nan")}}}
        payload = api.controls_payload(shared)
        self.assertEqual(payload["actions"][1], {"id": "scan"})
        self.assertEqual(len(payload["actions"]), 2)
        self.assertEqual(payload["live"], {"doing": 5, "reward": None})
        json.dumps(payload)

    def test_canonical_action_aliases(self):
        self.assertEqual(api.canonical_action("SCAN"), "scan")
        self.assertEqual(api.canonical_action("crk"), "crack")
        self.assertEqual(api.canonical_action("metasploit"), "msf")
        self.assertIsNone(api.canonical_action("nope"))
        self.assertIsNone(api.canonical_action(5))
        self.assertIsNone(api.canonical_action(""))


# ---------------------------------------------------------------------------
# real HTTP server: route attach, auth, stock routes untouched


class HttpRouteTests(unittest.TestCase):
    def _running(self):
        plugin, shared, _ = _make_plugin()
        plugin._capture = _FakeSupervisor({"bettercap": "degraded"})
        frame = _frame_with()
        plugin.on_tick(frame)
        shared.update(frame)
        return plugin, shared

    def test_routes_answer_before_attach_they_404_and_after_attach_200(self):
        plugin, shared = self._running()
        with _serve(shared, attach=False) as (ui, port):
            with self.assertRaises(HTTPError) as caught:
                urlopen(f"http://127.0.0.1:{port}/api/controls")
            self.assertEqual(caught.exception.code, 404)
            self.assertTrue(api.attach_web_routes(ui))       # after start: swaps handler class
            self.assertTrue(api.attach_web_routes(ui))       # idempotent
            with urlopen(f"http://127.0.0.1:{port}/api/controls") as response:
                payload = json.loads(response.read())
            self.assertEqual(response.status, 200)
            self.assertEqual([a["id"] for a in payload["actions"]],
                             ["scan", "msf", "fix", "crack"])
            with urlopen(f"http://127.0.0.1:{port}/api/live") as response:
                live = json.loads(response.read())
            self.assertEqual(live["doing"], "scanning wlan1")

    def test_attach_before_start_serves_get_and_post(self):
        plugin, shared = self._running()
        with _serve(shared, attach=True) as (ui, port):
            request = Request(f"http://127.0.0.1:{port}/api/control/scan", data=b"",
                              headers={"Content-Type": "application/json"})
            with urlopen(request) as response:
                payload = json.loads(response.read())
            self.assertEqual(response.status, 200)
            self.assertEqual(payload["id"], "scan")
            self.assertTrue(payload["ok"])
            self.assertTrue(payload["message"].startswith("scan: 0/1"))
            request = Request(f"http://127.0.0.1:{port}/api/control",
                              data=b'{"id": "crack"}',
                              headers={"Content-Type": "application/json"})
            with urlopen(request) as response:
                self.assertEqual(json.loads(response.read())["id"], "crack")
            with self.assertRaises(HTTPError) as caught:
                urlopen(Request(f"http://127.0.0.1:{port}/api/control/nope", data=b""))
            self.assertEqual(caught.exception.code, 404)
            # stock routes are untouched
            with urlopen(f"http://127.0.0.1:{port}/api/status") as response:
                self.assertEqual(response.status, 200)
                self.assertIn("stage", json.loads(response.read()))
            with urlopen(f"http://127.0.0.1:{port}/api/plugins") as response:
                self.assertEqual(response.status, 200)
            with self.assertRaises(HTTPError) as caught:
                urlopen(f"http://127.0.0.1:{port}/api/does-not-exist")
            self.assertEqual(caught.exception.code, 404)

    def test_basic_auth_covers_the_control_routes(self):
        plugin, shared = self._running()
        with _serve(shared, auth=True) as (ui, port):
            for path in ("/api/controls", "/api/live", "/api/control/scan"):
                with self.subTest(path=path):
                    with self.assertRaises(HTTPError) as caught:
                        urlopen(f"http://127.0.0.1:{port}{path}")
                    self.assertEqual(caught.exception.code, 401)
            with self.assertRaises(HTTPError) as caught:
                urlopen(Request(f"http://127.0.0.1:{port}/api/control/scan", data=b""))
            self.assertEqual(caught.exception.code, 401)
            headers = {"Authorization": _auth_header()}
            with urlopen(Request(f"http://127.0.0.1:{port}/api/controls", headers=headers)) as r:
                self.assertEqual(r.status, 200)
            with urlopen(Request(f"http://127.0.0.1:{port}/api/control/scan", data=b"",
                                 headers=headers)) as r:
                self.assertEqual(json.loads(r.read())["id"], "scan")

    def test_post_without_plugin_hook_queues_over_http(self):
        shared = {}
        with _serve(shared, attach=True) as (ui, port):
            with urlopen(Request(f"http://127.0.0.1:{port}/api/control/scan", data=b"")) as r:
                self.assertEqual(r.status, 202)
                payload = json.loads(r.read())
            self.assertTrue(payload["queued"])
            self.assertEqual(shared["control_queue"][-1]["id"], "scan")
            with urlopen(f"http://127.0.0.1:{port}/api/controls") as r:
                payload = json.loads(r.read())
            self.assertFalse(payload["ready"])
            self.assertEqual(payload["queue_len"], 1)

    def test_plugin_on_start_attaches_to_the_web_ui_in_its_caller_frame(self):
        plugin_cfg = {}
        shared = {}
        with tempfile.TemporaryDirectory() as directory:
            path = _write_config(directory)
            ui = ConfigWebUI(path, port=0, shared_state=shared)
            web_ui = ui  # main.py keeps the instance under this local name
            plugin = LokiControlsPlugin(plugin_cfg)
            plugin.on_start(types.SimpleNamespace(shared_state=shared, ui=None))
            self.assertTrue(getattr(web_ui, "_loki_control_routes", False))
            web_ui.start()
            try:
                port = web_ui.server.server_address[1]
                with urlopen(f"http://127.0.0.1:{port}/api/controls") as r:
                    payload = json.loads(r.read())
                self.assertEqual(r.status, 200)
                self.assertTrue(payload["ready"])
                self.assertEqual(payload["live"]["doing"], "idle")
            finally:
                web_ui.stop()

    def test_api_false_disables_the_attach(self):
        shared = {}
        with tempfile.TemporaryDirectory() as directory:
            path = _write_config(directory)
            ui = ConfigWebUI(path, port=0, shared_state=shared)
            web_ui = ui
            plugin = LokiControlsPlugin({"api": False})
            plugin.on_start(types.SimpleNamespace(shared_state=shared, ui=None))
            self.assertFalse(getattr(web_ui, "_loki_control_routes", False))
            ui.start()
            try:
                port = ui.server.server_address[1]
                with self.assertRaises(HTTPError) as caught:
                    urlopen(f"http://127.0.0.1:{port}/api/controls")
                self.assertEqual(caught.exception.code, 404)
            finally:
                ui.stop()

    def test_on_start_uses_context_web_ui_and_skips_the_frame_lookup(self):
        shared = {}
        with tempfile.TemporaryDirectory() as directory:
            path = _write_config(directory)
            panel = ConfigWebUI(path, port=0, shared_state=shared)
            plugin = LokiControlsPlugin({})
            with mock.patch.object(api, "find_running_web_ui",
                                   side_effect=AssertionError("frame lookup used")):
                plugin.on_start(types.SimpleNamespace(shared_state=shared, ui=None, web_ui=panel))
            self.assertTrue(getattr(panel, "_loki_control_routes", False))
            panel.start()
            try:
                port = panel.server.server_address[1]
                with urlopen(f"http://127.0.0.1:{port}/api/controls") as r:
                    payload = json.loads(r.read())
                self.assertEqual(r.status, 200)
                self.assertTrue(payload["ready"])
                self.assertEqual(payload["live"]["doing"], "idle")
            finally:
                panel.stop()

    def test_attach_web_is_idempotent_optional_and_honours_api_false(self):
        shared = {}
        with tempfile.TemporaryDirectory() as directory:
            path = _write_config(directory)
            panel = ConfigWebUI(path, port=0, shared_state=shared)
            off = LokiControlsPlugin({"api": False})
            self.assertFalse(off.attach_web(panel))
            self.assertFalse(getattr(panel, "_loki_control_routes", False))
            plugin = LokiControlsPlugin({})
            self.assertFalse(plugin.attach_web(None))
            self.assertFalse(plugin.attach_web(object()))
            self.assertTrue(plugin.attach_web(panel))
            self.assertTrue(plugin.attach_web(panel))
            self.assertTrue(getattr(panel, "_loki_control_routes", False))

    def test_find_running_web_ui_matches_the_shared_dict(self):
        shared = {}
        fake = types.SimpleNamespace(_handler=lambda: None, shared_state=shared)
        web_ui = fake
        found = api.find_running_web_ui(shared)
        self.assertIs(found, web_ui)
        self.assertIsNone(api.find_running_web_ui({"other": 1}))
        self.assertIsNone(api.find_running_web_ui(None) is fake and None)
        self.assertFalse(api.attach_web_routes(None))
        self.assertFalse(api.attach_web_routes(object()))


# ---------------------------------------------------------------------------
# plugin loading + downstream interfaces


class IntegrationTests(unittest.TestCase):
    def test_main_instantiates_the_plugin_and_honours_enabled_false(self):
        module = types.SimpleNamespace(Plugin=LokiControlsPlugin)
        instances = main.instantiate_plugins({"loki_controls": module}, {"plugins": {}})
        self.assertIn("loki_controls", instances)
        self.assertIsInstance(instances["loki_controls"], LokiControlsPlugin)
        config = {"plugins": {"loki_controls": {"enabled": False}}}
        self.assertNotIn("loki_controls", main.instantiate_plugins({"loki_controls": module}, config))

    def test_attach_web_plugins_only_calls_plugins_that_define_it(self):
        calls = []

        class _With:
            def attach_web(self, web_ui):
                calls.append(web_ui)

        class _Raising:
            def attach_web(self, web_ui):
                raise RuntimeError("boom")

        sentinel = object()
        names = main.attach_web_plugins(
            {"a": _With(), "b": object(), "c": _Raising()}, sentinel
        )
        self.assertEqual(names, ["a", "c"])
        self.assertEqual(calls, [sentinel])
        self.assertEqual(main.attach_web_plugins({"a": _With()}, None), [])
        self.assertEqual(main.attach_web_plugins(None, sentinel), [])

    def test_loki_context_carries_the_web_ui(self):
        sentinel = object()
        context = main.LokiContext({}, {}, None, None, web_ui=sentinel)
        self.assertIs(context.web_ui, sentinel)
        legacy = main.LokiContext({}, {}, None, None)
        self.assertIsNone(legacy.web_ui)

    def test_main_serves_control_routes_via_attach_web_without_frame_lookup(self):
        import web_ui as web_ui_module

        created = []
        real_web_ui = web_ui_module.ConfigWebUI

        class _RecordingWebUI(real_web_ui):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                created.append(self)

        fake_ui = mock.Mock()
        fake_ui.state = {"rendered": 1, "renderers": [], "status": ""}
        fake_ui.render = mock.Mock(return_value=True)
        fake_display = mock.Mock()
        fake_display.available = True
        seen = {}

        def _probe_once(_seconds):
            panel = created[0]
            port = panel.server.server_address[1]
            with urlopen(f"http://127.0.0.1:{port}/api/controls") as response:
                seen["status"] = response.status
                seen["payload"] = json.loads(response.read())
            raise KeyboardInterrupt

        module = types.SimpleNamespace(Plugin=LokiControlsPlugin, __name__="plugins.loki_controls")
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text(
                "[ui.web]\nenabled = true\naddress = \"127.0.0.1\"\nport = 0\n"
                "[plugins.loki_controls]\nenabled = true\n",
                encoding="utf-8",
            )
            with (
                mock.patch.object(main, "get_config_path", return_value=config_path),
                mock.patch.object(main, "discover_plugins", return_value={"loki_controls": module}),
                mock.patch.object(main, "init_display", return_value=fake_display),
                mock.patch.object(main, "web_ui_binding", return_value=("127.0.0.1", 0)),
                mock.patch.object(web_ui_module, "ConfigWebUI", _RecordingWebUI),
                mock.patch("loki_ui.LokiUI", return_value=fake_ui),
                mock.patch.object(api, "find_running_web_ui",
                                  side_effect=AssertionError("frame lookup used")),
                mock.patch.object(main.time, "sleep", side_effect=_probe_once),
            ):
                main.main()

        self.assertEqual(seen["status"], 200)
        payload = seen["payload"]
        self.assertTrue(payload["ready"])
        self.assertEqual([a["id"] for a in payload["actions"]], list(DEFAULT_ACTIONS))
        self.assertTrue(payload["live"]["doing"])
        self.assertEqual(len(created), 1)
        self.assertTrue(getattr(created[0], "_loki_control_routes", False))

    def test_discover_plugins_finds_loki_controls(self):
        modules = main.discover_plugins()
        self.assertIn("loki_controls", modules)
        self.assertTrue(hasattr(modules["loki_controls"], "Plugin"))

    def test_scene_parser_reads_the_published_block_when_present(self):
        import loki_ui

        if not hasattr(loki_ui, "scene_controls"):
            self.skipTest("loki_ui.scene_controls arrives with the scene overlay part")
        plugin, shared, _ = _make_plugin()
        frame = _frame_with()
        plugin.on_tick(frame)
        shared.update(frame)
        actions, live = loki_ui.scene_controls(shared)
        self.assertEqual([a["id"] for a in actions], ["scan", "msf", "fix", "crack"])
        self.assertEqual([a["short"] for a in actions], ["SCAN", "MSF", "FIX", "CRK"])
        self.assertEqual([a["active"] for a in actions], [True, False, False, False])
        self.assertEqual(live["doing"], "scanning wlan1")
        self.assertEqual(live["engines_running"], 5)
        self.assertEqual(live["engines_total"], 14)
        self.assertEqual(live["reward"], 3.85)
        self.assertEqual(live["cracks"], 2)
        if hasattr(loki_ui, "scene_live_text"):
            self.assertEqual(loki_ui.scene_live_text(live),
                             "scanning wlan1 · 5/14 engines · +3.85 · 2 cracks")
        # a scene tap goes through the same hook and produces a toast message
        result = shared["control_action"]("scan", source="screen")
        self.assertTrue(result["ok"])
        self.assertTrue(result["message"])

    def test_last_event_carries_id_and_text_for_the_companion(self):
        plugin, shared, _ = _make_plugin()
        plugin.on_tick({})
        plugin.control_action("scan", source="screen")
        event = shared["loki_controls"]["live"]["last_event"]
        self.assertIsInstance(event["id"], str)
        self.assertTrue(event["id"])
        self.assertIsInstance(event["text"], str)
        self.assertEqual(event["text"], shared["loki_controls"]["last_result"]["message"])
        self.assertEqual(event["action"], "scan")
        self.assertTrue(event["ok"])
        self.assertIsInstance(event["ts"], float)


    def test_real_loki_ui_draws_pills_and_a_tap_runs_the_control(self):
        import loki_ui

        if not (hasattr(loki_ui, "LokiUI")
                and hasattr(loki_ui.LokiUI, "press_scene_control")):
            self.skipTest("scene control pills arrive with the scene overlay part")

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

        plugin, shared, _ = _make_plugin()
        supervisor = _FakeSupervisor({"bettercap": "degraded"})
        plugin.attach_capture(supervisor)
        frame = _frame_with()
        plugin.on_tick(frame)
        shared.update(frame)
        config = {"plugins": {"display": {
            "scene": "theme", "pages": ["scene", "brain", "tools", "krawl"],
            "status_bar": False,
        }}}
        display = _Display()
        ui = loki_ui.LokiUI(display, config=config, width=480, height=320, fps=1000)
        ui.set_shared_state(shared)
        self.assertTrue(ui.render(now=50.0, force=True))
        rects = ui.state.get("control_buttons") or {}
        for aid in ("scan", "msf", "fix", "crack"):
            self.assertIn(aid, rects)
            x0, y0, x1, y1 = rects[aid]
            self.assertTrue(0 <= x0 < x1 <= 480 and 0 <= y0 < y1 <= 320, aid)
        message = ui.press_scene_control("scan")
        self.assertTrue(message)
        self.assertEqual(shared["loki_controls"]["last_result"]["id"], "scan")
        self.assertTrue(shared["loki_controls"]["last_result"]["ok"])
        self.assertTrue(ui.state["control_action"]["ok"])
        self.assertEqual(ui.state["control_action"]["id"], "scan")
        # the scene state carries the parsed control rows too
        ids = [row.get("id") for row in ui.state.get("controls") or []]
        self.assertEqual(ids, ["scan", "msf", "fix", "crack"])


class DocsTests(unittest.TestCase):
    def test_control_plane_doc_and_readme_cover_the_routes_and_wiring(self):
        root = Path(__file__).resolve().parent.parent
        doc = (root / "docs" / "control_plane.md").read_text(encoding="utf-8")
        readme = (root / "README.md").read_text(encoding="utf-8")
        for needle in (
            "/api/controls", "/api/live", "/api/control/<id>",
            'shared_state["loki_controls"]', "control_action", "control_queue",
            "attach_web", "LokiContext.web_ui",
        ):
            self.assertIn(needle, doc)
        self.assertIn("docs/control_plane.md", readme)
        for route in ("/api/controls", "/api/live", "/api/control/<id>"):
            self.assertIn(route, readme)
        for action_id in api.KNOWN_ACTION_IDS:
            self.assertIn(action_id, doc)


if __name__ == "__main__":
    unittest.main()
