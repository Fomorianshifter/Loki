import json
import math
import tempfile
import types
import unittest
from pathlib import Path

import main
from plugins.ai_brain import A2CBrainPlugin


class _DummyPlugin:
    def __init__(self, config=None):
        self.config = config or {}


class _FakeUI:
    def __init__(self):
        self.renderers = {}
        self.elements = {}
        self.values = {}
        self.chips = {}

    def register_renderer(self, name, fn, priority=50):
        self.renderers[name] = (fn, priority)

    def unregister_renderer(self, name):
        self.renderers.pop(name, None)

    def add_element(self, name, element):
        self.elements[name] = element

    def remove_element(self, name):
        self.elements.pop(name, None)

    def set(self, name, value):
        self.values[name] = value

    def set_chip(self, name, text, color=None):
        if str(text).strip():
            self.chips[name] = text
        else:
            self.chips.pop(name, None)

    def remove_chip(self, name):
        self.chips.pop(name, None)


class _FakeLoki:
    def __init__(self):
        self.ui = _FakeUI()


def _make_plugin(td, **overrides):
    cfg = {
        "enabled": True,
        "learning": False,
        "decision_interval": 0,
        "state_path": str(Path(td) / "a2c_state.json"),
    }
    cfg.update(overrides)
    return A2CBrainPlugin(cfg)


class PluginLoaderTests(unittest.TestCase):
    def test_instantiate_plugins_skips_base_and_disabled(self):
        modules = {
            "base": types.SimpleNamespace(Plugin=_DummyPlugin),
            "ai_brain": types.SimpleNamespace(Plugin=_DummyPlugin),
            "scan": types.SimpleNamespace(Plugin=_DummyPlugin),
        }
        config = {
            "plugins": {
                "ai_brain": {"enabled": True},
                "scan": {"enabled": False},
            }
        }

        instances = main.instantiate_plugins(modules, config)

        self.assertIn("ai_brain", instances)
        self.assertNotIn("scan", instances)
        self.assertNotIn("base", instances)


class A2CBrainPluginTests(unittest.TestCase):
    def test_inference_mode_emits_action_state(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td)
            plugin.on_start(None)
            plugin.on_tick({})

            self.assertIn(plugin.state["current_action"], plugin.ACTIONS)
            self.assertEqual(plugin.state["steps"], 1)
            self.assertEqual(plugin.state["source"], "none")
            self.assertIn("hint", plugin.state)
            self.assertGreaterEqual(plugin.state["confidence"], 0.0)
            self.assertLessEqual(plugin.state["confidence"], 1.0)

    def test_decision_interval_throttles_ticks(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, decision_interval=60.0)
            plugin.on_start(None)
            plugin.on_tick({})
            plugin.on_tick({})

            self.assertEqual(plugin.state["steps"], 1)

    def test_learning_mode_persists_model_state(self):
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "a2c_state.json"
            plugin = A2CBrainPlugin(
                {
                    "enabled": True,
                    "learning": True,
                    "decision_interval": 0,
                    "save_every_steps": 1,
                    "state_path": str(state_path),
                }
            )
            plugin.on_start(None)

            plugin.on_tick(
                {
                    "bettercap": {
                        "ap_count": 1,
                        "client_count": 0,
                        "error_count": 0,
                        "last_http_status": 200,
                    }
                }
            )
            plugin.on_tick(
                {
                    "bettercap": {
                        "ap_count": 3,
                        "client_count": 2,
                        "error_count": 0,
                        "last_http_status": 200,
                    }
                }
            )
            plugin.on_stop()

            self.assertTrue(state_path.exists())
            payload = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertIn("actor_weights", payload)
            self.assertIn("critic_weights", payload)
            self.assertGreaterEqual(payload.get("total_steps", 0), 2)

    def test_persisted_state_reloads_weights_and_steps(self):
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "a2c_state.json"
            first = A2CBrainPlugin(
                {
                    "enabled": True,
                    "learning": True,
                    "decision_interval": 0,
                    "save_every_steps": 1,
                    "state_path": str(state_path),
                }
            )
            first.on_start(None)
            first.on_tick({"bettercap": {"ap_count": 2, "client_count": 1}})
            first.on_tick({"bettercap": {"ap_count": 5, "client_count": 4}})
            first.on_stop()

            second = A2CBrainPlugin(
                {"enabled": True, "learning": False, "decision_interval": 0, "state_path": str(state_path)}
            )
            second.on_start(None)
            self.assertEqual(second._actor_weights, first._actor_weights)
            self.assertEqual(second._critic_weights, first._critic_weights)
            self.assertEqual(second._total_steps, first._total_steps)
            second.on_tick({})
            self.assertEqual(second.state["steps"], first._total_steps + 1)
            second.on_stop()

    def test_corrupt_state_file_is_ignored_and_save_leaves_no_temp_files(self):
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "a2c_state.json"
            state_path.write_text("{not json", encoding="utf-8")

            plugin = _make_plugin(td, learning=True, save_every_steps=1)
            plugin.on_start(None)
            self.assertEqual(plugin._total_steps, 0)
            self.assertTrue(all(w == 0.0 for row in plugin._actor_weights for w in row))

            plugin.on_tick({"bettercap": {"ap_count": 2}})
            plugin.on_tick({"bettercap": {"ap_count": 4}})
            plugin.on_stop()

            payload = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["version"], A2CBrainPlugin.STATE_VERSION)
            self.assertEqual(payload["total_steps"], 2)
            leftovers = [p.name for p in Path(td).iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

    def test_capture_engines_telemetry_fallback_and_bad_values(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td)
            plugin.on_start(None)
            plugin.on_tick(
                {
                    "capture_engines": {
                        "summary": {"error": 3, "failed": 1, "running": 2},
                        "engines": {},
                    }
                }
            )
            self.assertEqual(plugin.state["source"], "capture_engines")
            self.assertEqual(plugin.state["observation"]["error_count"], 4)

            # Garbage telemetry must never crash the tick.
            plugin.on_tick(
                {
                    "bettercap": {
                        "ap_count": "nope",
                        "client_count": None,
                        "error_count": float("nan"),
                        "last_http_status": "boom",
                    }
                }
            )
            self.assertEqual(plugin.state["source"], "bettercap")
            self.assertEqual(plugin.state["observation"]["ap_count"], 0)
            self.assertEqual(plugin.state["observation"]["error_count"], 0)
            self.assertEqual(plugin.state["steps"], 2)
            plugin.on_stop()

    def test_deterministic_mode_picks_argmax(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True, seed=7)
            plugin._actor_weights[2] = [5.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
            plugin.on_start(None)
            actions = set()
            for _ in range(10):
                plugin.on_tick({})
                actions.add(plugin.state["current_action"])
            self.assertEqual(actions, {"focus_ap"})
            plugin.on_stop()

    def test_reward_rewards_discovery_and_penalises_errors(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td)
            prev = {"ap_count": 1, "client_count": 0, "error_count": 0, "http_status": 200}
            cur = {"ap_count": 3, "client_count": 2, "error_count": 0, "http_status": 200}
            good = plugin._compute_reward(prev, cur, "scan")
            self.assertAlmostEqual(good, 1.2 * 2 + 0.6 * 2)

            bad_prev = {"ap_count": 1, "client_count": 0, "error_count": 0, "http_status": 200}
            bad_cur = {"ap_count": 1, "client_count": 0, "error_count": 4, "http_status": 500}
            bad = plugin._compute_reward(bad_prev, bad_cur, "cooldown")
            self.assertLess(bad, 0.0)
            self.assertAlmostEqual(bad, -0.25 * 4 - 0.05 - 0.08)

            recovered = plugin._compute_reward(bad_cur, prev, "scan")
            self.assertAlmostEqual(recovered, 0.15 * 4)

    def test_learning_keeps_weights_finite_and_bounded(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(
                td, learning=True, save_every_steps=1000, weight_limit=2.0
            )
            plugin.on_start(None)
            telemetry = {"bettercap": {"ap_count": 0, "client_count": 0, "error_count": 0, "last_http_status": 200}}
            for step in range(200):
                telemetry = {
                    "bettercap": {
                        "ap_count": (step % 9) * 10,
                        "client_count": (step % 7) * 20,
                        "error_count": step % 3,
                        "last_http_status": 500 if step % 5 == 0 else 200,
                    }
                }
                plugin.on_tick(telemetry)

            for row in plugin._actor_weights:
                for value in row:
                    self.assertTrue(math.isfinite(value))
                    self.assertLessEqual(abs(value), 2.0)
            for value in plugin._critic_weights:
                self.assertTrue(math.isfinite(value))
                self.assertLessEqual(abs(value), 2.0)
            self.assertTrue(any(value != 0.0 for row in plugin._actor_weights for value in row))
            self.assertTrue(any(value != 0.0 for value in plugin._critic_weights))
            plugin.on_stop()

    def test_disabled_plugin_stays_inert(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, enabled=False)
            loki = _FakeLoki()
            plugin.on_start(loki)
            plugin.on_tick({"bettercap": {"ap_count": 3}})

            self.assertEqual(loki.ui.renderers, {})
            self.assertEqual(loki.ui.elements, {})
            self.assertEqual(plugin.state["steps"], 0)
            plugin.on_stop()

    def test_plugin_registers_overlay_and_renderer_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td)
            loki = _FakeLoki()
            plugin.on_start(loki)

            self.assertIn("ai_brain", loki.ui.renderers)
            fn, priority = loki.ui.renderers["ai_brain"]
            self.assertEqual(priority, plugin.render_priority)
            self.assertIn("ai_brain", loki.ui.chips)
            self.assertNotIn("ai_brain", loki.ui.elements)
            self.assertIn("AI I", loki.ui.chips["ai_brain"])

            plugin.on_tick({"bettercap": {"ap_count": 4, "client_count": 2}})
            self.assertIn(plugin.state["current_action"], loki.ui.chips["ai_brain"])

            image = fn(480, 320)
            self.assertEqual(image.size, (480, 320))
            self.assertEqual(image.mode, "RGB")
            self.assertEqual(fn(64, 48).size, (64, 48))

            plugin.on_stop()
            self.assertNotIn("ai_brain", loki.ui.renderers)
            self.assertNotIn("ai_brain", loki.ui.chips)

    def test_fallback_text_element_is_docked_right_when_chip_api_missing(self):
        class _PlainUI:
            def __init__(self):
                self.renderers = {}
                self.elements = {}
                self.width = 480

            def register_renderer(self, name, fn, priority=50):
                self.renderers[name] = (fn, priority)

            def unregister_renderer(self, name):
                self.renderers.pop(name, None)

            def add_element(self, name, element):
                self.elements[name] = element

            def remove_element(self, name):
                self.elements.pop(name, None)

            def set(self, name, value):
                pass

        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td)
            loki = types.SimpleNamespace(ui=_PlainUI())
            plugin.on_start(loki)
            overlay = loki.ui.elements["ai_brain"]
            self.assertGreaterEqual(overlay.position[0], 480 // 2)
            self.assertLess(overlay.position[1], 10)
            plugin.on_tick({"bettercap": {"ap_count": 4, "client_count": 2}})
            self.assertIn(plugin.state["current_action"], overlay.value)
            plugin.on_stop()
            self.assertNotIn("ai_brain", loki.ui.elements)


if __name__ == "__main__":
    unittest.main()
