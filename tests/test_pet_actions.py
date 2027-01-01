"""Tests for plugins/pet_actions.py: FEED / PLAY and shared_state["pet"].

Covers what the screen FEED / PLAY buttons and POST /api/pet/feed|play do,
the monotonic fed / plays counters a2c_brain rewards, the dragon relay, the
queue surviving main.py's per-frame shared_state swap, and persistence.
"""

from __future__ import annotations

import json
import tempfile
import time
import tomllib
import types
import unittest
from pathlib import Path
from urllib.request import Request, urlopen

import main
import web_ui
from dragon.state import DragonState
from plugins.a2c_brain import A2CBrainPlugin
from plugins.loki_animation import LokiAnimationPlugin
from plugins.pet_actions import PetActionsPlugin

ROOT = Path(__file__).resolve().parents[1]


class _FakeLoki:
    def __init__(self, shared_state=None, ui=None):
        self.shared_state = shared_state
        self.ui = ui


def _make(td, **overrides):
    cfg = {"state_path": str(Path(td) / "pet_state.json")}
    cfg.update(overrides)
    return PetActionsPlugin(cfg)


def _start_with_root(plugin):
    root = {}
    plugin.on_start(_FakeLoki(root))
    return root


def _tick(plugin, root, actions=None):
    """One main.py-style frame: fresh frame dict -> on_tick -> swap into root."""
    frame = {}
    if actions is not None:
        queue = root.get("pet_actions")
        if not isinstance(queue, list):
            queue = root["pet_actions"] = []
        queue.extend(actions)
    plugin.on_tick(frame)
    root.update(frame)
    for stale in [key for key in root if key not in frame]:
        del root[stale]
    return frame


def _make_dragon(xp=0, hunger=20, energy=80, mood=65):
    dragon = LokiAnimationPlugin({})
    dragon._state = DragonState(
        xp=xp, hunger=hunger, energy=energy, mood=mood, last_updated=0
    )
    dragon._store = None
    return dragon


class PetActionsDiscoveryTests(unittest.TestCase):
    def test_main_discovers_pet_actions_and_instantiates_or_skips_it(self):
        modules = main.discover_plugins()
        self.assertIn("pet_actions", modules)
        module = modules["pet_actions"]
        self.assertTrue(hasattr(module, "Plugin"))
        self.assertEqual(module.Plugin.__name__, PetActionsPlugin.__name__)

        enabled = main.instantiate_plugins({"pet_actions": module}, {"plugins": {}})
        self.assertIn("pet_actions", enabled)
        self.assertEqual(enabled["pet_actions"].__class__.__name__, "PetActionsPlugin")
        disabled = main.instantiate_plugins(
            {"pet_actions": module},
            {"plugins": {"pet_actions": {"enabled": False}}},
        )
        self.assertNotIn("pet_actions", disabled)

    def test_plugin_never_exposes_a_state_attribute_that_would_overwrite_the_queue(self):
        # main.py copies plugin.state into frame_state[plugin_name]; a state
        # attribute on pet_actions would replace shared_state["pet_actions"].
        plugin = PetActionsPlugin({})
        self.assertFalse(hasattr(plugin, "state"))

    def test_disabled_plugin_publishes_nothing(self):
        plugin = PetActionsPlugin({"enabled": False})
        root = {}
        plugin.on_start(_FakeLoki(root))
        self.assertEqual(root, {})
        frame = {}
        plugin.on_tick(frame)
        self.assertEqual(frame, {})


class PetActionsLocalModelTests(unittest.TestCase):
    def test_feed_counts_and_updates_local_pet(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False)
            root = _start_with_root(plugin)
            self.assertEqual(root["pet"]["fed"], 0)
            self.assertEqual(root["pet"]["plays"], 0)
            self.assertEqual(root["pet"]["driver"], "local")

            frame = _tick(plugin, root, [{"action": "feed", "ts": 10.0}])
            pet = frame["pet"]
            self.assertEqual(pet["fed"], 1)
            self.assertEqual(pet["plays"], 0)
            self.assertEqual(pet["actions"], 1)
            self.assertEqual(pet["xp"], 1)
            self.assertEqual(pet["hunger"], 0)  # 20 - 25, clamped
            self.assertEqual(pet["mood_score"], 69)  # 65 + 4
            self.assertEqual(pet["last_action"], "feed")
            self.assertEqual(pet["last_ts"], 10.0)
            self.assertIn("+1 XP", pet["last_message"])

            # Feeding again still counts (monotonic) and notices Loki is full.
            frame = _tick(plugin, root, [{"action": "feed", "ts": 11.0}])
            pet = frame["pet"]
            self.assertEqual(pet["fed"], 2)
            self.assertEqual(pet["xp"], 2)
            self.assertEqual(pet["mood_score"], 73)
            self.assertIn("stuffed", pet["last_message"])

    def test_play_costs_energy_and_counts(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False)
            root = _start_with_root(plugin)
            frame = _tick(plugin, root, [{"action": "play", "ts": 20.0}])
            pet = frame["pet"]
            self.assertEqual(pet["plays"], 1)
            self.assertEqual(pet["fed"], 0)
            self.assertEqual(pet["xp"], 2)
            self.assertEqual(pet["energy"], 70)  # 80 - 10
            self.assertEqual(pet["mood_score"], 71)  # 65 + 6
            self.assertEqual(pet["mood"], "content")
            self.assertEqual(pet["last_action"], "play")
            self.assertIn("+2 XP", pet["last_message"])

    def test_counters_are_monotonic_and_stage_follows_dragon_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False)
            root = _start_with_root(plugin)
            for _ in range(5):
                frame = _tick(plugin, root, [{"action": "feed", "ts": 1.0}])
            pet = frame["pet"]
            self.assertEqual(pet["fed"], 5)
            self.assertEqual(pet["plays"], 0)
            self.assertEqual(pet["actions"], 5)
            self.assertEqual(pet["xp"], 5)
            self.assertEqual(pet["stage"], "hatchling")
            self.assertEqual(pet["level"], 1)
            self.assertEqual(pet["title"], "Hatchling")
            self.assertEqual(pet["xp_next"], 25)
            self.assertEqual(pet["mood"], "happy")  # 65 + 5 * 4 = 85

            frame = _tick(plugin, root, [{"action": "play", "ts": 2.0}])
            self.assertEqual(frame["pet"]["fed"], 5)
            self.assertEqual(frame["pet"]["plays"], 1)
            self.assertEqual(frame["pet"]["xp"], 7)
            self.assertEqual(frame["pet"]["actions"], 6)

    def test_callable_applies_action_immediately_and_rejects_unknown(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False)
            root = _start_with_root(plugin)
            self.assertTrue(callable(root.get("pet_action")))

            result = root["pet_action"]("feed")
            self.assertTrue(result["ok"])
            self.assertEqual(result["action"], "feed")
            self.assertEqual(result["xp_gained"], 1)
            self.assertEqual(result["fed"], 1)
            self.assertIn("XP", result["message"])
            self.assertEqual(result["pet"]["fed"], 1)
            self.assertEqual(root["pet"]["fed"], 1)

            bad = root["pet_action"]("dance")
            self.assertFalse(bad["ok"])
            self.assertIn("unknown action", bad["error"])
            self.assertEqual(root["pet"]["fed"], 1)
            self.assertEqual(root["pet"]["plays"], 0)

    def test_journal_is_capped_and_records_each_action(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False, journal_size=2)
            root = _start_with_root(plugin)
            _tick(plugin, root, [{"action": "feed", "ts": 1.0, "source": "screen"}])
            _tick(plugin, root, [{"action": "play", "ts": 2.0, "source": "api"}])
            frame = _tick(plugin, root, [{"action": "feed", "ts": 3.0}])
            journal = frame["pet"]["journal"]
            self.assertEqual(len(journal), 2)
            self.assertEqual([item["action"] for item in journal], ["play", "feed"])
            self.assertEqual(journal[0]["source"], "api")
            self.assertEqual(journal[1]["source"], "queue")


class PetActionsQueueTests(unittest.TestCase):
    def test_queue_drains_once_and_survives_the_frame_swap(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False)
            root = _start_with_root(plugin)
            queue = root["pet_actions"]
            self.assertIsInstance(queue, list)

            frame = _tick(plugin, root, [{"action": "feed", "ts": 5.0, "source": "screen"}])
            self.assertEqual(frame["pet"]["fed"], 1)
            # The plugin re-published the same list object in the frame, so the
            # main loop's stale-key cleanup keeps it.
            self.assertIs(frame["pet_actions"], queue)
            self.assertIs(root["pet_actions"], queue)
            self.assertEqual(queue, [])

            # A second frame does not pay the same entry again.
            _tick(plugin, root)
            self.assertEqual(root["pet"]["fed"], 1)

            # A late append to the same list is picked up on the next frame.
            queue.append({"action": "play", "ts": 6.0})
            frame = _tick(plugin, root)
            self.assertEqual(frame["pet"]["plays"], 1)
            self.assertEqual(queue, [])

    def test_replaced_queue_list_is_adopted_and_rebound(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False)
            root = _start_with_root(plugin)
            old = root["pet_actions"]
            root["pet_actions"] = [{"action": "play", "ts": 1.0}]
            frame = _tick(plugin, root)
            self.assertEqual(frame["pet"]["plays"], 1)
            # The foreign list is drained into the plugin's canonical queue.
            self.assertIs(root["pet_actions"], old)
            self.assertIs(frame["pet_actions"], old)
            self.assertEqual(root["pet_actions"], [])

    def test_string_entries_kind_key_and_junk(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False)
            root = _start_with_root(plugin)
            frame = _tick(
                plugin,
                root,
                [
                    "feed",
                    {"kind": "play", "ts": "not-a-number"},
                    {"action": "nap"},
                    42,
                    None,
                ],
            )
            pet = frame["pet"]
            self.assertEqual(pet["fed"], 1)
            self.assertEqual(pet["plays"], 1)
            self.assertEqual(pet["ignored"], 3)
            self.assertEqual(pet["last_action"], "play")
            self.assertGreater(pet["last_ts"], 0.0)

    def test_queue_is_bounded_and_reports_dropped(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False, max_queue=2)
            root = _start_with_root(plugin)
            root["pet_actions"] = [{"action": "feed"}] * 5
            frame = _tick(plugin, root)
            self.assertEqual(frame["pet"]["fed"], 2)
            self.assertEqual(frame["pet"]["dropped"], 3)

    def test_callable_is_republished_every_frame(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False)
            root = _start_with_root(plugin)
            frame = _tick(plugin, root)
            self.assertIs(frame["pet_action"], plugin._act_callback)
            self.assertIs(root["pet_action"], plugin._act_callback)
            self.assertEqual(frame["pet_action"], plugin.act)
            self.assertTrue(callable(frame["pet_action"]))


class PetActionsDragonRelayTests(unittest.TestCase):
    def test_real_dragon_handler_drives_pet_and_never_lags_or_double_counts(self):
        with tempfile.TemporaryDirectory() as td:
            dragon = _make_dragon()
            root = {
                "interact_handler": main.make_interact_handler(dragon),
                "loki_animation_plugin": dragon,
                "loki_animation": dragon.state,
            }
            plugin = _make(td, persist=False)
            plugin.on_start(_FakeLoki(root))
            self.assertEqual(root["pet"]["driver"], "dragon")

            # Two actions in one frame: play (+2 XP) then feed (+1 XP).
            frame = _tick(
                plugin,
                root,
                [
                    {"action": "play", "ts": 1.0, "source": "screen"},
                    {"action": "feed", "ts": 2.0, "source": "screen"},
                ],
            )
            pet = frame["pet"]
            self.assertEqual(pet["plays"], 1)
            self.assertEqual(pet["fed"], 1)
            self.assertEqual(pet["xp"], 3)
            self.assertEqual(pet["energy"], 70)
            self.assertEqual(pet["hunger"], 0)
            self.assertEqual(pet["driver"], "dragon")
            self.assertEqual(dragon.state["xp"], 3)
            self.assertEqual(dragon.state["interactions"], 2)

            # The root loki_animation snapshot is still the pre-action one in
            # this frame; it must not roll the pet's xp back to 0.
            self.assertEqual(root["pet"]["xp"], 3)

            # Once main publishes the new dragon snapshot the next frame agrees.
            root["loki_animation"] = dragon.state
            frame = _tick(plugin, root)
            self.assertEqual(frame["pet"]["xp"], 3)
            self.assertEqual(frame["pet"]["hunger"], 0)
            self.assertEqual(frame["pet"]["stage"], dragon.state["stage"])

    def test_falls_back_to_dragon_plugin_interact_without_interact_handler(self):
        with tempfile.TemporaryDirectory() as td:
            dragon = _make_dragon()
            root = {"loki_animation_plugin": dragon}
            plugin = _make(td, persist=False)
            plugin.on_start(_FakeLoki(root))
            result = root["pet_action"]("play")
            self.assertTrue(result["ok"])
            self.assertEqual(result["xp_gained"], 2)
            self.assertEqual(result["plays"], 1)
            self.assertEqual(result["pet"]["xp"], 2)
            self.assertEqual(result["pet"]["energy"], 70)
            self.assertEqual(result["pet"]["driver"], "dragon")
            self.assertEqual(dragon.state["xp"], 2)
            self.assertIn("+2 XP", result["message"])

    def test_broken_dragon_handler_falls_back_to_the_local_model(self):
        def boom(_kind):
            raise RuntimeError("dragon down")

        with tempfile.TemporaryDirectory() as td:
            root = {"interact_handler": boom}
            plugin = _make(td, persist=False)
            plugin.on_start(_FakeLoki(root))
            result = root["pet_action"]("feed")
            self.assertTrue(result["ok"])
            self.assertEqual(result["fed"], 1)
            self.assertEqual(result["pet"]["xp"], 1)
            self.assertEqual(result["pet"]["hunger"], 0)
            self.assertEqual(result["pet"]["driver"], "local")

    def test_dragon_interact_result_without_interact_handler_is_absorbed(self):
        class FakeDragon:
            def __init__(self):
                self.calls = []

            def interact(self, kind):
                self.calls.append(kind)
                return {"interaction": kind, "level": 1, "xp": 5, "mood": "happy"}

        with tempfile.TemporaryDirectory() as td:
            dragon = FakeDragon()
            root = {"loki_animation_plugin": dragon}
            plugin = _make(td, persist=False)
            plugin.on_start(_FakeLoki(root))
            result = root["pet_action"]("feed")
            self.assertEqual(dragon.calls, ["feed"])
            self.assertEqual(result["xp_gained"], 5)
            self.assertEqual(result["pet"]["xp"], 5)
            self.assertEqual(result["pet"]["stage"], "hatchling")
            self.assertEqual(result["pet"]["mood"], "happy")


class PetActionsPersistenceTests(unittest.TestCase):
    def test_counters_persist_across_restart(self):
        with tempfile.TemporaryDirectory() as td:
            first = _make(td)
            root = _start_with_root(first)
            _tick(first, root, [{"action": "feed", "ts": 1.0}])
            root["pet_action"]("feed")
            root["pet_action"]("play")
            first.on_stop()
            self.assertEqual(root["pet"]["fed"], 2)
            self.assertEqual(root["pet"]["plays"], 1)

            second = _make(td)
            root2 = _start_with_root(second)
            pet = root2["pet"]
            self.assertEqual(pet["fed"], 2)
            self.assertEqual(pet["plays"], 1)
            self.assertEqual(pet["xp"], 4)
            self.assertEqual(pet["mood_score"], 79)
            self.assertEqual(pet["energy"], 70)
            self.assertEqual(pet["last_action"], "play")
            self.assertEqual(len(pet["journal"]), 3)

            # Counters stay monotonic across the restart.
            result = root2["pet_action"]("feed")
            self.assertEqual(result["fed"], 3)
            self.assertEqual(result["pet"]["xp"], 5)
            second.on_stop()

    def test_save_is_atomic_and_leaves_no_tmp_files(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td)
            root = _start_with_root(plugin)
            root["pet_action"]("feed")
            path = Path(td) / "pet_state.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["fed"], 1)
            self.assertEqual(data["plays"], 0)
            self.assertEqual(list(Path(td).glob("*.tmp")), [])
            self.assertEqual(list(Path(td).glob(".*.tmp")), [])

    def test_corrupt_state_file_falls_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "pet_state.json"
            path.write_text("{not json", encoding="utf-8")
            plugin = _make(td)
            root = _start_with_root(plugin)
            self.assertEqual(root["pet"]["fed"], 0)
            self.assertEqual(root["pet"]["plays"], 0)
            result = root["pet_action"]("feed")
            self.assertEqual(result["fed"], 1)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["fed"], 1)

    def test_bad_values_in_state_file_are_clamped_or_ignored(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "pet_state.json"
            path.write_text(
                json.dumps(
                    {
                        "fed": "lots",
                        "plays": -5,
                        "mood": 500,
                        "hunger": -9,
                        "energy": "bad",
                        "xp": "bad",
                        "last_action": "nap",
                        "journal": "not-a-list",
                    }
                ),
                encoding="utf-8",
            )
            plugin = _make(td)
            root = _start_with_root(plugin)
            pet = root["pet"]
            self.assertEqual(pet["fed"], 0)
            self.assertEqual(pet["plays"], 0)
            self.assertEqual(pet["mood_score"], 100)
            self.assertEqual(pet["hunger"], 0)
            self.assertEqual(pet["xp"], 0)
            self.assertEqual(pet["last_action"], "")
            self.assertEqual(pet["journal"], [])

    def test_persist_false_never_touches_disk(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False)
            root = _start_with_root(plugin)
            root["pet_action"]("feed")
            plugin.on_stop()
            self.assertEqual(list(Path(td).iterdir()), [])


class PetActionsMainLoopTests(unittest.TestCase):
    def test_shared_state_keeps_pet_queue_and_callable_alive_across_frames(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False)
            root = _start_with_root(plugin)
            queue = root["pet_actions"]
            for _ in range(3):
                frame = _tick(plugin, root)
                self.assertIsInstance(frame.get("pet"), dict)
                self.assertIs(root.get("pet_actions"), queue)
                self.assertTrue(callable(root.get("pet_action")))
            self.assertEqual(root["pet"]["fed"], 0)

            # a2c_brain reads these two monotonic ints from shared_state["pet"].
            root["pet_action"]("feed")
            self.assertIsInstance(root["pet"]["fed"], int)
            self.assertIsInstance(root["pet"]["plays"], int)
            self.assertEqual((root["pet"]["fed"], root["pet"]["plays"]), (1, 0))

    def test_earlier_plugin_sees_pet_on_the_root_shared_state(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False)
            root = _start_with_root(plugin)
            seen_by_early_plugin = []
            # A plugin that ticks before pet_actions only sees what is already
            # on the root shared_state dict (main.py passes a fresh frame dict).
            root["pet_actions"].append({"action": "feed", "ts": 4.0})
            frame = {}
            seen_by_early_plugin.append(dict(root.get("pet") or {}))
            plugin.on_tick(frame)
            root.update(frame)
            for stale in [key for key in root if key not in frame]:
                del root[stale]
            self.assertEqual(seen_by_early_plugin[0]["fed"], 0)
            self.assertEqual(root["pet"]["fed"], 1)
            seen_by_early_plugin.append(dict(root.get("pet") or {}))
            self.assertEqual(seen_by_early_plugin[1]["fed"], 1)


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


def _scene_ui(shared):
    """A real 480x320 LokiUI on a fake framebuffer, like a Pi boot."""
    from PIL import Image
    from loki_ui import LokiUI

    display = _FakeDisplay()
    config = {"plugins": {"display": {"scene": "theme"}}}
    ui = LokiUI(display, config=config, width=480, height=320, fps=1000)
    ui.set_background(lambda width, height: Image.new("RGB", (width, height), (10, 20, 30)))
    ui.set_shared_state(shared)
    ui.render(now=50.0, force=True)
    return display, ui


class PetActionsEndToEndTests(unittest.TestCase):
    """One real stack: pet_actions + dragon + LokiUI / ConfigWebUI / a2c_brain."""

    def _stack(self, td, **dragon_kwargs):
        dragon = _make_dragon(**dragon_kwargs)
        root = {
            "interact_handler": main.make_interact_handler(dragon),
            "loki_animation_plugin": dragon,
            "loki_animation": dragon.state,
        }
        plugin = _make(td, persist=False)
        plugin.on_start(_FakeLoki(root))
        return dragon, plugin, root

    def _web(self, td, shared):
        config_path = Path(td) / "config.toml"
        config_path.write_text("enabled = true\n", encoding="utf-8")
        server = web_ui.ConfigWebUI(
            config_path, host="127.0.0.1", port=0, shared_state=shared
        )
        server.start()
        self.addCleanup(server.stop)
        return f"http://127.0.0.1:{server.port}"

    @staticmethod
    def _post(url, body=None):
        data = b"" if body is None else json.dumps(body).encode("utf-8")
        request = Request(
            url, data=data, method="POST", headers={"Content-Type": "application/json"}
        )
        with urlopen(request) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    @staticmethod
    def _center(rect):
        return ((rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2)

    def test_screen_feed_and_play_taps_drive_dragon_and_pet_once(self):
        with tempfile.TemporaryDirectory() as td:
            dragon, plugin, root = self._stack(td)
            display, ui = _scene_ui(root)
            buttons = ui.state["buttons"]
            self.assertEqual(set(buttons), {"feed", "play"})

            toast = ui.tap_at(*self._center(buttons["feed"]))
            self.assertIn("+1 XP", toast)
            self.assertEqual((root["pet"]["fed"], root["pet"]["plays"]), (1, 0))
            self.assertEqual(dragon.state["xp"], 1)
            self.assertEqual(dragon.state["interactions"], 1)  # one feed, not two
            self.assertEqual(dragon.state["hunger"], 0)
            self.assertEqual(root["pet"]["journal"][-1]["source"], "screen")
            self.assertEqual(
                ui.state["pet_action"],
                {"action": "feed", "ok": True, "message": toast},
            )

            toast = ui.tap_at(*self._center(buttons["play"]))
            self.assertIn("+2 XP", toast)
            self.assertEqual((root["pet"]["fed"], root["pet"]["plays"]), (1, 1))
            self.assertEqual(dragon.state["xp"], 3)
            self.assertEqual(dragon.state["interactions"], 2)
            self.assertEqual(dragon.state["energy"], 70)
            self.assertEqual(root["pet"]["xp"], 3)

    def test_dashboard_interact_feed_and_play_count_once_and_keep_other_kinds(self):
        with tempfile.TemporaryDirectory() as td:
            dragon, plugin, root = self._stack(td)
            base = self._web(td, root)

            status, fed = self._post(base + "/api/interact", {"kind": "feed"})
            self.assertEqual(status, 200)
            self.assertTrue(fed["ok"])
            self.assertEqual(fed["kind"], "feed")
            self.assertEqual(fed["fed"], 1)
            self.assertEqual(fed["plays"], 0)
            self.assertEqual(fed["xp_gained"], 1)
            self.assertIn("+1 XP", fed["message"])
            self.assertEqual(fed["stage"], "egg")
            self.assertEqual(fed["dragon"]["interactions"], 1)
            self.assertEqual(fed["pet"]["fed"], 1)
            self.assertEqual(root["pet"]["fed"], 1)
            self.assertEqual(dragon.state["interactions"], 1)  # relayed once

            status, played = self._post(base + "/api/interact", {"kind": "play"})
            self.assertEqual(status, 200)
            self.assertEqual(played["plays"], 1)
            self.assertEqual(played["xp_gained"], 2)
            self.assertEqual(played["pet"]["plays"], 1)
            self.assertEqual(dragon.state["xp"], 3)
            self.assertEqual(dragon.state["interactions"], 2)

            # Non-pet kinds still go straight to the dragon handler.
            status, talk = self._post(base + "/api/interact", {"kind": "talk"})
            self.assertEqual(status, 200)
            self.assertTrue(talk["ok"])
            self.assertEqual(talk["kind"], "talk")
            self.assertEqual(dragon.state["interactions"], 3)
            self.assertEqual((root["pet"]["fed"], root["pet"]["plays"]), (1, 1))

    def test_api_pet_feed_and_play_apply_now_and_return_the_pet_state(self):
        with tempfile.TemporaryDirectory() as td:
            dragon, plugin, root = self._stack(td)
            base = self._web(td, root)

            status, fed = self._post(base + "/api/pet/feed")
            self.assertEqual(status, 200)
            self.assertTrue(fed["ok"])
            self.assertEqual(fed["action"], "feed")
            self.assertEqual(fed["source"], "api")
            self.assertIsInstance(fed["ts"], (int, float))
            self.assertEqual(fed["fed"], 1)
            self.assertEqual(fed["plays"], 0)
            self.assertEqual(fed["xp_gained"], 1)
            self.assertIn("+1 XP", fed["message"])
            self.assertEqual(fed["pet"]["fed"], 1)
            self.assertEqual(fed["pet"]["xp"], 1)
            self.assertEqual(dragon.state["xp"], 1)
            self.assertEqual(dragon.state["interactions"], 1)
            self.assertEqual(root["pet"]["fed"], 1)

            status, played = self._post(base + "/api/pet/play")
            self.assertEqual(status, 200)
            self.assertEqual(played["plays"], 1)
            self.assertEqual(played["xp_gained"], 2)
            self.assertEqual(played["pet"]["xp"], 3)
            self.assertEqual(dragon.state["xp"], 3)
            self.assertEqual(dragon.state["interactions"], 2)
            self.assertEqual(root["pet"]["journal"][-1]["source"], "api")

            # /api/status and /api/state both carry the pet block.
            with urlopen(base + "/api/status") as response:
                status_payload = json.loads(response.read().decode("utf-8"))
            self.assertEqual(status_payload["pet"]["fed"], 1)
            self.assertEqual(status_payload["pet"]["plays"], 1)
            self.assertEqual(status_payload["pet"]["xp"], 3)
            with urlopen(base + "/api/state") as response:
                state_payload = json.loads(response.read().decode("utf-8"))
            self.assertEqual(state_payload["pet"]["fed"], 1)
            self.assertEqual(state_payload["pet"]["journal"][-1]["source"], "api")

            # Nothing was left queued for a second apply.
            frame = _tick(plugin, root)
            self.assertEqual(frame["pet"]["fed"], 1)
            self.assertEqual(frame["pet"]["plays"], 1)

    def test_queue_lists_are_capped_to_the_newest_entries(self):
        with tempfile.TemporaryDirectory() as td:
            shared = {}
            config_path = Path(td) / "config.toml"
            config_path.write_text("enabled = true\n", encoding="utf-8")
            ui = web_ui.ConfigWebUI(
                config_path, host="127.0.0.1", port=0, shared_state=shared
            )
            limit = web_ui.PET_ACTIONS_QUEUE_LIMIT
            for index in range(limit + 10):
                ui.record_pet_action("feed" if index % 2 == 0 else "play")
            for store in ("pet_actions", "pet_actions_queue"):
                self.assertEqual(len(shared[store]), limit, store)
                self.assertEqual(shared[store][-1]["action"], "play", store)
                stamps = [item["ts"] for item in shared[store]]
                self.assertEqual(stamps, sorted(stamps), store)

    def test_a2c_brain_pays_the_pet_reward_for_each_front_door(self):
        with tempfile.TemporaryDirectory() as td:
            dragon, plugin, root = self._stack(td)
            base = self._web(td, root)
            brain = A2CBrainPlugin(
                {
                    "enabled": True,
                    "learning": False,
                    "decision_interval": 0,
                    "state_path": str(Path(td) / "a2c_state.json"),
                    "metasploit_auto": {"enabled": False},
                }
            )
            for index in range(len(brain.ACTIONS)):
                brain._actor_weights[index] = [0.0] * brain.FEATURES
            brain._actor_weights[brain.ACTIONS.index("scan")][0] = 10.0
            brain.on_start(types.SimpleNamespace(shared_state=root, ui=None))
            self.addCleanup(brain.on_stop)

            def frame():
                return {
                    "capture_engines": {
                        "summary": {"running": 2, "error": 0, "failed": 0},
                        "cracks": [],
                    }
                }

            # Baseline tick adopts the counters as they stand (0 / 0).
            brain.on_tick(frame())
            self.assertEqual(brain.state["reward_breakdown"]["reason"], "baseline")
            self.assertEqual(brain.state["observation"]["pet_fed"], 0)

            # Screen-style synchronous call (what LokiUI.press_scene_button uses).
            root["pet_action"]("feed")
            brain.on_tick(frame())
            terms = brain.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["pet"], 0.5)
            self.assertEqual(brain.state["observation"]["delta_pet_fed"], 1)
            self.assertEqual(brain.state["observation"]["pet_fed"], 1)

            # Dashboard POST /api/interact -> pet_actions (one relay, one count).
            self._post(base + "/api/interact", {"kind": "play"})
            brain.on_tick(frame())
            terms = brain.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["pet"], 0.1)
            self.assertEqual(brain.state["observation"]["delta_pet_plays"], 1)

            # API POST /api/pet/feed applied synchronously by pet_actions.
            self._post(base + "/api/pet/feed")
            brain.on_tick(frame())
            terms = brain.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["pet"], 0.5)

            # A tick with no new actions pays nothing more for the pet.
            brain.on_tick(frame())
            terms = brain.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["pet"], 0.0)
            self.assertEqual(root["pet"]["fed"], 2)
            self.assertEqual(root["pet"]["plays"], 1)

    def test_pet_mood_score_mirrors_the_dragon_without_double_counting(self):
        with tempfile.TemporaryDirectory() as td:
            dragon, plugin, root = self._stack(td, mood=10)
            self.assertIn("mood_score", dragon.state)
            frame = _tick(plugin, root)
            self.assertEqual(frame["pet"]["mood_score"], 10)
            self.assertEqual(frame["pet"]["mood"], "grumpy")

            # main.py republishes these every frame (publish_web_state);
            # _tick's stale-key cleanup dropped them above.
            root["interact_handler"] = main.make_interact_handler(dragon)
            root["loki_animation_plugin"] = dragon
            root["loki_animation"] = dragon.state

            result = root["pet_action"]("feed")
            self.assertEqual(result["pet"]["mood_score"], 14)  # 10 + 4, once
            self.assertEqual(result["pet"]["mood"], "grumpy")
            self.assertEqual(dragon.state["mood_score"], 14)

            result = root["pet_action"]("play")
            self.assertEqual(result["pet"]["mood_score"], 20)  # 14 + 6, once
            self.assertEqual(dragon.state["mood_score"], 20)

            # A dragon mood change (time decay) shows up on the next tick.
            dragon._state.mood = 12
            root["loki_animation"] = dragon.state
            frame = _tick(plugin, root)
            self.assertEqual(frame["pet"]["mood_score"], 12)

    def test_repo_config_has_a_pet_actions_table_with_the_defaults(self):
        from plugins.pet_actions import DEFAULT_JOURNAL_SIZE, DEFAULT_MAX_QUEUE

        data = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
        table = data["plugins"]["pet_actions"]
        self.assertIs(table["enabled"], True)
        self.assertIs(table["persist"], True)
        self.assertEqual(table["state_path"], "~/.local/share/loki/pet_state.json")
        self.assertEqual(table["max_queue"], DEFAULT_MAX_QUEUE)
        self.assertEqual(table["journal_size"], DEFAULT_JOURNAL_SIZE)
        plugin = PetActionsPlugin(table)
        self.assertTrue(plugin.enabled)
        self.assertTrue(plugin.persist)
        self.assertEqual(plugin.max_queue, DEFAULT_MAX_QUEUE)
        self.assertEqual(plugin.journal_size, DEFAULT_JOURNAL_SIZE)


class PetActionsCompanionTests(unittest.TestCase):
    """The theme companion hand-off: companion_action hook or companion_actions queue."""

    def test_companion_hook_gets_action_and_result_once_for_each_applied_action(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False)
            root = _start_with_root(plugin)
            calls = []

            def companion_action(action, result):
                calls.append((action, dict(result)))
                return {"ok": True}

            root["companion_action"] = companion_action
            result = root["pet_action"]("feed")
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "feed")
            payload = calls[0][1]
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["action"], "feed")
            self.assertEqual(payload["xp_gained"], result["xp_gained"])
            self.assertEqual(payload["message"], result["message"])
            self.assertEqual((payload["fed"], payload["plays"]), (1, 0))

            # A queued entry drained on the next tick reaches the same hook once.
            frame = _tick(plugin, root, [{"action": "play", "ts": 3.0, "source": "screen"}])
            self.assertEqual([call[0] for call in calls], ["feed", "play"])
            self.assertEqual(calls[1][1]["source"], "screen")
            self.assertEqual(calls[1][1]["xp_gained"], 2)

            # Never both: a delivered hook leaves the queue empty.
            self.assertEqual(frame["companion_actions"], [])
            self.assertEqual(root["companion_actions"], [])

    def test_companion_queue_fallback_is_bounded_and_shaped(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False, max_queue=3)
            root = _start_with_root(plugin)
            for index in range(5):
                root["pet_action"]("feed", ts=float(index + 1))
            queue = root["companion_actions"]
            self.assertEqual(len(queue), 3)
            self.assertEqual([item["ts"] for item in queue], [3.0, 4.0, 5.0])
            for item in queue:
                self.assertEqual(set(item), {"action", "ts", "source"})
                self.assertEqual(item["action"], "feed")
                self.assertEqual(item["source"], "api")

    def test_companion_hook_that_raises_or_refuses_falls_back_to_the_queue_once(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False)
            root = _start_with_root(plugin)
            calls = []

            def boom(action, result):
                calls.append(action)
                raise RuntimeError("companion down")

            root["companion_action"] = boom
            root["pet_action"]("feed", ts=1.0)
            self.assertEqual(calls, ["feed"])
            queue = root["companion_actions"]
            self.assertEqual(
                [(item["action"], item["ts"], item["source"]) for item in queue],
                [("feed", 1.0, "api")],
            )

            root["companion_action"] = lambda action, result: {"ok": False}
            root["pet_action"]("play", ts=2.0)
            self.assertEqual(len(queue), 2)
            self.assertEqual(queue[-1]["action"], "play")

            # A hook that succeeds does not queue a second copy.
            root["companion_action"] = lambda action, result: {"ok": True}
            root["pet_action"]("feed", ts=3.0)
            self.assertEqual(len(queue), 2)

            # A junk hook value is ignored like no hook at all.
            root["companion_action"] = "not callable"
            root["pet_action"]("play", ts=4.0)
            self.assertEqual(len(queue), 3)
            self.assertEqual(queue[-1]["ts"], 4.0)

    def test_companion_block_name_is_copied_into_pet_and_queue_survives_frames(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False)
            root = _start_with_root(plugin)
            self.assertNotIn("companion", root["pet"])

            root["companion"] = {"name": "Rick", "theme": "rick_and_morty"}
            frame = _tick(plugin, root)
            self.assertEqual(frame["pet"]["companion"], "Rick")
            self.assertEqual(root["pet"]["companion"], "Rick")

            queue = root["companion_actions"]
            root["pet_action"]("play", ts=4.0)
            self.assertEqual(len(queue), 1)
            frame = _tick(plugin, root)
            self.assertIs(frame["companion_actions"], queue)
            self.assertIs(root["companion_actions"], queue)
            self.assertEqual(len(frame["companion_actions"]), 1)

            # The companion block may arrive in the frame before pet_actions ticks.
            frame = {"companion": {"name": "Morty"}}
            plugin.on_tick(frame)
            self.assertEqual(frame["pet"]["companion"], "Morty")

            # A companion block without a usable name leaves the key off.
            frame2 = {}
            plugin.on_tick(frame2)
            self.assertNotIn("companion", frame2["pet"])


class PetActionsAnimHintTests(unittest.TestCase):
    """shared_state["pet"]["anim"] (one tick) and ["anim_until"] (deadline)."""

    def test_feed_sets_eat_and_anim_until_for_one_tick(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False)
            root = _start_with_root(plugin)
            self.assertNotIn("anim", root["pet"])
            self.assertNotIn("anim_until", root["pet"])

            result = root["pet_action"]("feed", ts=100.0)
            self.assertEqual(result["pet"]["anim"], "eat")
            self.assertAlmostEqual(result["pet"]["anim_until"], 101.6)
            self.assertEqual(root["pet"]["anim"], "eat")
            self.assertAlmostEqual(root["pet"]["anim_until"], 101.6)

            # The next tick publishes the anim once more (the frame the dragon
            # draws), then clears the old anim key but keeps anim_until.
            frame = _tick(plugin, root)
            self.assertEqual(frame["pet"]["anim"], "eat")
            self.assertAlmostEqual(frame["pet"]["anim_until"], 101.6)
            self.assertAlmostEqual(root["pet"]["anim_until"], 101.6)
            frame = _tick(plugin, root)
            self.assertNotIn("anim", frame["pet"])
            self.assertAlmostEqual(frame["pet"]["anim_until"], 101.6)

    def test_play_sets_play_and_anim_until_on_act_and_queued_paths(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False)
            root = _start_with_root(plugin)

            frame = _tick(plugin, root, [{"action": "play", "ts": 200.0}])
            self.assertEqual(frame["pet"]["anim"], "play")
            self.assertAlmostEqual(frame["pet"]["anim_until"], 201.2)
            self.assertEqual(frame["pet"]["plays"], 1)
            frame = _tick(plugin, root)
            self.assertNotIn("anim", frame["pet"])
            self.assertAlmostEqual(frame["pet"]["anim_until"], 201.2)

            result = root["pet_action"]("play", ts=210.0)
            self.assertEqual(result["pet"]["anim"], "play")
            self.assertAlmostEqual(result["pet"]["anim_until"], 211.2)
            frame = _tick(plugin, root)
            self.assertEqual(frame["pet"]["anim"], "play")
            self.assertNotIn("anim", _tick(plugin, root)["pet"])

    def test_anim_until_uses_wall_clock_when_no_ts_is_given(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False)
            root = _start_with_root(plugin)
            before = time.time()
            root["pet_action"]("feed")
            after = time.time()
            anim_until = root["pet"]["anim_until"]
            self.assertGreaterEqual(anim_until, before + 1.6 - 0.05)
            self.assertLessEqual(anim_until, after + 1.6 + 0.05)

    def test_batch_actions_keep_last_anim_and_counters_unchanged(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make(td, persist=False)
            root = _start_with_root(plugin)
            frame = _tick(
                plugin,
                root,
                [{"action": "feed", "ts": 1.0}, {"action": "play", "ts": 2.0}],
            )
            self.assertEqual(frame["pet"]["anim"], "play")
            self.assertAlmostEqual(frame["pet"]["anim_until"], 3.2)
            self.assertEqual((frame["pet"]["fed"], frame["pet"]["plays"]), (1, 1))
            self.assertEqual(frame["pet"]["xp"], 3)
            frame = _tick(plugin, root)
            self.assertNotIn("anim", frame["pet"])
            self.assertEqual((frame["pet"]["fed"], frame["pet"]["plays"]), (1, 1))
            self.assertEqual(frame["pet"]["xp"], 3)

    def test_anim_is_not_persisted_across_restart(self):
        with tempfile.TemporaryDirectory() as td:
            first = _make(td)
            root = _start_with_root(first)
            root["pet_action"]("feed", ts=5.0)
            first.on_stop()
            second = _make(td)
            root2 = _start_with_root(second)
            self.assertEqual(root2["pet"]["fed"], 1)
            self.assertNotIn("anim", root2["pet"])
            self.assertNotIn("anim_until", root2["pet"])
            second.on_stop()


if __name__ == "__main__":
    unittest.main()
