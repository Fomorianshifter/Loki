import json
import math
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import main
from plugins.a2c_brain import A2CBrainPlugin

ROOT = Path(__file__).resolve().parents[1]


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
    # By default isolate from optional add-on modules that may sit beside it
    # in plugins/ (metasploit_auto.py, companion_brain.py): tests
    # that exercise them enable them explicitly or pass
    # isolate_metasploit_auto=False / isolate_companion_brain=False to read the
    # repo config.toml tables.
    isolate = overrides.pop("isolate_metasploit_auto", True)
    isolate_companion = overrides.pop("isolate_companion_brain", True)
    cfg = {
        "enabled": True,
        "learning": False,
        "decision_interval": 0,
        "state_path": str(Path(td) / "a2c_state.json"),
    }
    if isolate and "metasploit_auto" not in overrides:
        cfg["metasploit_auto"] = {"enabled": False}
    if isolate_companion and "companion_brain" not in overrides:
        cfg["companion_brain"] = {"enabled": False}
    cfg.update(overrides)
    return A2CBrainPlugin(cfg)


class PluginLoaderTests(unittest.TestCase):
    def test_instantiate_plugins_skips_base_and_disabled(self):
        modules = {
            "base": types.SimpleNamespace(Plugin=_DummyPlugin),
            "a2c_brain": types.SimpleNamespace(Plugin=_DummyPlugin),
            "scan": types.SimpleNamespace(Plugin=_DummyPlugin),
        }
        config = {
            "plugins": {
                "a2c_brain": {"enabled": True},
                "scan": {"enabled": False},
            }
        }

        instances = main.instantiate_plugins(modules, config)

        self.assertIn("a2c_brain", instances)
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
            self.assertAlmostEqual(good, 0.3 * 2 + 0.15 * 2)

            bad_prev = {"ap_count": 1, "client_count": 0, "error_count": 0, "http_status": 200}
            bad_cur = {"ap_count": 1, "client_count": 0, "error_count": 4, "http_status": 500}
            # cooldown is the free backoff: errors + HTTP only
            bad = plugin._compute_reward(bad_prev, bad_cur, "cooldown")
            self.assertLess(bad, 0.0)
            self.assertAlmostEqual(bad, -0.25 * 4 - 0.08)
            # idle adds the passive penalty
            idle_bad = plugin._compute_reward(bad_prev, bad_cur, "idle")
            self.assertAlmostEqual(idle_bad, -0.25 * 4 - 0.15 - 0.08)

            recovered = plugin._compute_reward(bad_cur, prev, "scan")
            self.assertAlmostEqual(recovered, 0.15 * 4)

    def test_capture_engines_progress_drives_reward(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            # Force the non-passive "scan" action so the passive penalty is out.
            plugin._actor_weights[0] = [10.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
            plugin.on_start(None)
            state = {
                "capture_engines": {
                    "summary": {"running": 3, "error": 0, "failed": 0},
                    "cracks": [],
                }
            }
            plugin.on_tick(state)
            self.assertEqual(plugin.state["last_reward"], 0.0)
            self.assertEqual(plugin.state["observation"]["running_count"], 3)

            # Steady running stack pays a small drip instead of 0.
            plugin.on_tick(state)
            self.assertAlmostEqual(plugin.state["last_reward"], 0.05 * 3, places=4)

            # A new crack pays the jackpot; the same crack is not paid twice.
            cracked = {
                "capture_engines": {
                    "summary": {"running": 3, "error": 0, "failed": 0},
                    "cracks": [{"ssid": "home", "passwd": "hunter2"}],
                }
            }
            plugin.on_tick(cracked)
            self.assertAlmostEqual(
                plugin.state["last_reward"], 0.05 * 3 + 3.0, places=4
            )
            plugin.on_tick(cracked)
            self.assertAlmostEqual(plugin.state["last_reward"], 0.05 * 3, places=4)
            plugin.on_stop()

    def test_reward_pays_cracks_and_new_engines_and_caps_at_clip(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, reward_clip=10.0)
            prev = {
                "ap_count": 0,
                "client_count": 0,
                "error_count": 0,
                "http_status": 200,
                "running_count": 2,
                "delta_cracks": 0,
            }
            cur = dict(prev, running_count=4, delta_cracks=2)
            reward = plugin._compute_reward(prev, cur, "scan")
            self.assertAlmostEqual(reward, 3.0 * 2 + 0.5 * 2 + 0.05 * 4)

            plugin = _make_plugin(td, deterministic=True, reward_clip=10.0)
            plugin._actor_weights[0] = [10.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
            plugin.on_start(None)
            plugin.on_tick(
                {"capture_engines": {"summary": {"running": 10}, "cracks": []}}
            )
            big = {
                "capture_engines": {
                    "summary": {"running": 10, "error": 0, "failed": 0},
                    "cracks": [
                        {"ssid": f"net{i}", "passwd": f"pw{i}"} for i in range(6)
                    ],
                }
            }
            plugin.on_tick(big)
            self.assertAlmostEqual(plugin.state["last_reward"], 10.0)
            plugin.on_stop()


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

            self.assertIn("a2c_brain", loki.ui.renderers)
            fn, priority = loki.ui.renderers["a2c_brain"]
            self.assertEqual(priority, plugin.render_priority)
            self.assertIn("a2c_brain", loki.ui.chips)
            self.assertNotIn("a2c_brain", loki.ui.elements)
            self.assertIn("A2C I", loki.ui.chips["a2c_brain"])

            plugin.on_tick({"bettercap": {"ap_count": 4, "client_count": 2}})
            self.assertIn(plugin.state["current_action"], loki.ui.chips["a2c_brain"])

            image = fn(480, 320)
            self.assertEqual(image.size, (480, 320))
            self.assertEqual(image.mode, "RGB")
            self.assertEqual(fn(64, 48).size, (64, 48))

            plugin.on_stop()
            self.assertNotIn("a2c_brain", loki.ui.renderers)
            self.assertNotIn("a2c_brain", loki.ui.chips)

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
            overlay = loki.ui.elements["a2c_brain"]
            self.assertGreaterEqual(overlay.position[0], 480 // 2)
            self.assertLess(overlay.position[1], 10)
            plugin.on_tick({"bettercap": {"ap_count": 4, "client_count": 2}})
            self.assertIn(plugin.state["current_action"], overlay.value)
            plugin.on_stop()
            self.assertNotIn("a2c_brain", loki.ui.elements)


def _capture_state(running, cracks=None, error=0, failed=0):
    return {
        "capture_engines": {
            "summary": {"running": running, "error": error, "failed": failed},
            "cracks": list(cracks or []),
        }
    }


def _crack(ssid, passwd):
    return {"ssid": ssid, "passwd": passwd}


def _force_action(plugin, action_name):
    for idx in range(len(plugin.ACTIONS)):
        plugin._actor_weights[idx] = [0.0] * plugin.FEATURES
    plugin._actor_weights[plugin.ACTIONS.index(action_name)][0] = 10.0


class RewardConfigAndBreakdownTests(unittest.TestCase):
    def test_repo_config_has_reward_weights_and_metasploit_auto_table(self):
        import tomllib

        data = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
        brain = data["plugins"]["a2c_brain"]
        for key, default in A2CBrainPlugin.DEFAULT_REWARD_WEIGHTS.items():
            self.assertIn(key, brain, key)
            self.assertAlmostEqual(float(brain[key]), default, msg=key)
        self.assertEqual(brain["reward_clip"], 10.0)
        self.assertEqual(
            brain["seen_cracks_limit"], A2CBrainPlugin.DEFAULT_SEEN_CRACKS_LIMIT
        )

        msf = data["plugins"]["metasploit_auto"]
        self.assertIs(msf["enabled"], True)
        self.assertIs(msf["auto_dispatch"], True)
        self.assertEqual(msf["reward_success"], 1.0)
        self.assertEqual(msf["reward_queued"], 0.25)
        for key in ("dispatch_interval", "max_queue", "max_active", "default_module"):
            self.assertIn(key, msf)

        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, isolate_metasploit_auto=False)
            for key, default in A2CBrainPlugin.DEFAULT_REWARD_WEIGHTS.items():
                self.assertAlmostEqual(getattr(plugin, key), default, msg=key)
            self.assertEqual(plugin.reward_clip, 10.0)
            self.assertAlmostEqual(plugin.reward_metasploit_success, 1.0)
            self.assertAlmostEqual(plugin.reward_metasploit_queued, 0.25)
            self.assertIs(plugin.metasploit_auto_enabled, True)

    def test_reward_weights_are_config_driven(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(
                td,
                reward_crack=5.0,
                reward_engine_up=1.25,
                reward_engine_running=0.1,
                reward_new_ap=2.0,
                reward_new_client=1.0,
                penalty_new_error=0.5,
                reward_error_recovery=0.25,
                penalty_passive=0.2,
                penalty_passive_streak=0.07,
                penalty_http_error=0.11,
                reward_clip=50.0,
            )
            prev = {
                "ap_count": 1,
                "client_count": 0,
                "error_count": 4,
                "http_status": 200,
                "running_count": 1,
                "delta_cracks": 0,
            }
            cur = {
                "ap_count": 3,
                "client_count": 1,
                "error_count": 2,
                "http_status": 200,
                "running_count": 3,
                "delta_cracks": 2,
            }
            terms = plugin._reward_terms(prev, cur, "idle")
            self.assertAlmostEqual(terms["discovery"], 2.0 * 2 + 1.0 * 1)
            self.assertAlmostEqual(terms["errors"], 0.25 * 2)
            self.assertAlmostEqual(terms["cracks"], 5.0 * 2)
            self.assertAlmostEqual(terms["engines_up"], 1.25 * 2)
            self.assertAlmostEqual(terms["engines_running"], 0.1 * 3)
            self.assertAlmostEqual(terms["passive"], -0.2)
            self.assertAlmostEqual(terms["metasploit_actions"], 0.0)
            self.assertAlmostEqual(terms["floor"], 0.0)
            self.assertAlmostEqual(
                plugin._compute_reward(prev, cur, "idle"),
                5.0 + 0.5 + 10.0 + 2.5 + 0.3 - 0.2,
            )

            http_cur = dict(cur, http_status=500)
            self.assertAlmostEqual(
                plugin._reward_terms(prev, http_cur, "scan")["errors"],
                0.25 * 2 - 0.11,
            )

            # Garbage weights fall back to defaults instead of crashing.
            broken = _make_plugin(
                td, reward_crack="nope", reward_engine_running=float("nan")
            )
            self.assertAlmostEqual(broken.reward_crack, 3.0)
            self.assertAlmostEqual(broken.reward_engine_running, 0.05)

    def test_breakdown_exposes_terms_sum_and_baseline_zero(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            shared = _capture_state(3)
            plugin.on_tick(shared)

            state = plugin.state
            breakdown = state["reward_breakdown"]
            self.assertEqual(state["last_reward"], 0.0)
            self.assertEqual(breakdown["reason"], "baseline")
            self.assertTrue(breakdown["healthy"])
            self.assertFalse(breakdown["capped"])
            self.assertEqual(breakdown["pre_clamp"], 0.0)
            self.assertEqual(breakdown["total"], 0.0)
            # "companion" is optional and omitted until a companion block
            # has been seen (see CompanionRewardTests).
            self.assertEqual(
                set(breakdown["terms"]),
                set(A2CBrainPlugin.REWARD_TERMS) - {"companion"},
            )
            self.assertTrue(
                all(value == 0.0 for value in breakdown["terms"].values())
            )
            self.assertEqual(state["observation"]["reward_breakdown"], breakdown)
            self.assertEqual(shared["a2c_brain"], state)

            plugin.on_tick(shared)
            breakdown = plugin.state["reward_breakdown"]
            self.assertEqual(breakdown["reason"], "ok")
            self.assertAlmostEqual(breakdown["terms"]["engines_running"], 0.15)
            self.assertAlmostEqual(sum(breakdown["terms"].values()), breakdown["pre_clamp"])
            self.assertAlmostEqual(breakdown["pre_clamp"], 0.15)
            self.assertAlmostEqual(breakdown["total"], 0.15)
            self.assertEqual(plugin.state["last_reward"], 0.15)
            self.assertEqual(breakdown["clip"], plugin.reward_clip)

            state = {"capture_engines": {
                "summary": {"running": 4, "error": 0, "failed": 0},
                "cracks": [_crack("home", "hunter2")],
            }}
            plugin.on_tick(state)
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(breakdown["terms"]["cracks"], 3.0)
            self.assertAlmostEqual(breakdown["terms"]["engines_up"], 0.5)
            self.assertAlmostEqual(breakdown["terms"]["engines_running"], 0.2)
            self.assertAlmostEqual(breakdown["pre_clamp"], 3.7)
            self.assertAlmostEqual(breakdown["total"], 3.7)
            self.assertEqual(plugin.state["observation"]["delta_cracks"], 1)
            self.assertEqual(plugin.state["observation"]["seen_crack_count"], 1)
            plugin.on_stop()

    def test_sanity_totals_six_running_engine_up_crack_and_cap(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)

            plugin.on_tick(_capture_state(6))
            self.assertEqual(plugin.state["last_reward"], 0.0)
            self.assertEqual(plugin.state["reward_breakdown"]["reason"], "baseline")

            # 6 running engines, steady: 6 * 0.05 = 0.30
            plugin.on_tick(_capture_state(6))
            self.assertAlmostEqual(plugin.state["last_reward"], 0.30, places=4)
            self.assertFalse(plugin.state["reward_breakdown"]["capped"])

            # 7 running (+1 engine up = 0.5) + 1 new crack (3.0) + 0.35 drip
            plugin.on_tick(_capture_state(7, [_crack("home", "hunter2")]))
            self.assertAlmostEqual(plugin.state["last_reward"], 3.85, places=4)
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(breakdown["terms"]["engines_up"], 0.5)
            self.assertAlmostEqual(breakdown["terms"]["cracks"], 3.0)
            self.assertAlmostEqual(breakdown["terms"]["engines_running"], 0.35)
            self.assertAlmostEqual(breakdown["pre_clamp"], 3.85)
            self.assertFalse(breakdown["capped"])

            # 6 fresh cracks at once: 18.0 + 0.35 = 18.35 raw, capped to 10.0
            six_cracks = [_crack(f"net{i}", f"pw{i}") for i in range(6)]
            plugin.on_tick(_capture_state(7, six_cracks))
            self.assertAlmostEqual(plugin.state["last_reward"], 10.0, places=4)
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(breakdown["terms"]["cracks"], 18.0)
            self.assertAlmostEqual(breakdown["pre_clamp"], 18.35)
            self.assertAlmostEqual(sum(breakdown["terms"].values()), 18.35)
            self.assertTrue(breakdown["capped"])
            self.assertEqual(breakdown["reason"], "capped")
            self.assertEqual(breakdown["total"], 10.0)
            plugin.on_stop()

    def test_negative_total_also_clamps_after_sum(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, reward_clip=10.0)
            prev = {"ap_count": 0, "client_count": 0, "error_count": 0,
                    "http_status": 200, "running_count": 0, "delta_cracks": 0}
            cur = dict(prev, error_count=100)
            reward, breakdown = plugin._score_transition(prev, cur, "scan", "scan", {})
            self.assertEqual(reward, -10.0)
            self.assertTrue(breakdown["capped"])
            self.assertAlmostEqual(breakdown["pre_clamp"], -25.0)
            self.assertEqual(breakdown["reason"], "capped")

    def test_healthy_stack_floor_prevents_zero_or_negative_reward(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            prev = {"ap_count": 0, "client_count": 0, "error_count": 0,
                    "http_status": 200, "running_count": 1, "delta_cracks": 0}
            cur = dict(prev)
            reward, breakdown = plugin._score_transition(
                prev, cur, "idle", "idle", {}
            )
            self.assertAlmostEqual(breakdown["terms"]["engines_running"], 0.05)
            self.assertAlmostEqual(breakdown["terms"]["passive"], -0.30)
            self.assertAlmostEqual(breakdown["terms"]["floor"], 0.30)
            self.assertAlmostEqual(reward, 0.05)
            self.assertGreater(reward, 0.0)
            self.assertEqual(breakdown["reason"], "healthy_floor")
            self.assertTrue(breakdown["healthy"])

            # Even an error spike on a healthy stack stays above zero.
            noisy = dict(cur, error_count=10)
            reward, breakdown = plugin._score_transition(
                prev, noisy, "idle", "idle", {}
            )
            self.assertGreater(reward, 0.0)
            self.assertAlmostEqual(reward, 0.05)

            # Without running engines the floor does not apply.
            dead = dict(prev, running_count=0)
            reward, breakdown = plugin._score_transition(
                dead, dead, "idle", "idle", {}
            )
            self.assertAlmostEqual(breakdown["terms"]["floor"], 0.0)
            self.assertAlmostEqual(reward, -0.30)
            self.assertFalse(breakdown["healthy"])

            # Through on_tick: one running engine + passive policy stays > 0.
            _force_action(plugin, "idle")
            plugin.on_start(None)
            plugin.on_tick(_capture_state(1))
            self.assertEqual(plugin.state["last_reward"], 0.0)
            plugin.on_tick(_capture_state(1))
            self.assertAlmostEqual(plugin.state["last_reward"], 0.05, places=4)
            self.assertEqual(plugin.state["reward_breakdown"]["reason"], "healthy_floor")
            plugin.on_stop()


class CrackDedupePersistenceTests(unittest.TestCase):
    def test_crack_dedupe_survives_rotation_and_restart(self):
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "a2c_state.json"
            first = _make_plugin(td, deterministic=True)
            _force_action(first, "scan")
            first.on_start(None)
            first.on_tick(_capture_state(2))
            first.on_tick(_capture_state(2, [_crack("home", "hunter2")]))
            self.assertAlmostEqual(first.state["last_reward"], 3.1, places=4)

            # The potfile list is capped and rotates: the crack drops out...
            first.on_tick(_capture_state(2))
            self.assertAlmostEqual(first.state["last_reward"], 0.1, places=4)
            # ...and comes back. It must not pay a second time.
            first.on_tick(_capture_state(2, [_crack("home", "hunter2")]))
            self.assertAlmostEqual(first.state["last_reward"], 0.1, places=4)

            # The seen key is persisted immediately, before on_stop.
            payload = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["seen_cracks"], ["home|hunter2"])
            self.assertEqual(payload["version"], A2CBrainPlugin.STATE_VERSION)
            first.on_stop()

            second = _make_plugin(td, deterministic=True)
            _force_action(second, "scan")
            second.on_start(None)
            self.assertEqual(second._seen_cracks, {"home|hunter2"})
            second.on_tick(_capture_state(2, [_crack("home", "hunter2")]))
            self.assertEqual(second.state["last_reward"], 0.0)
            second.on_tick(_capture_state(2, [_crack("home", "hunter2")]))
            self.assertAlmostEqual(second.state["last_reward"], 0.1, places=4)

            # A genuinely new crack still pays once.
            second.on_tick(
                _capture_state(
                    2, [_crack("home", "hunter2"), _crack("cafe", "latte")]
                )
            )
            self.assertAlmostEqual(second.state["last_reward"], 3.1, places=4)
            self.assertAlmostEqual(
                second.state["reward_breakdown"]["terms"]["cracks"], 3.0
            )
            second.on_stop()

    def test_seen_cracks_limit_bounds_state_file(self):
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "a2c_state.json"
            plugin = _make_plugin(td, deterministic=True, seen_cracks_limit=2)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            plugin.on_tick(_capture_state(1))
            plugin.on_tick(_capture_state(1, [_crack("a", "1"), _crack("b", "2")]))
            self.assertAlmostEqual(
                plugin.state["reward_breakdown"]["terms"]["cracks"], 6.0
            )
            plugin.on_tick(
                _capture_state(1, [_crack("a", "1"), _crack("b", "2"), _crack("c", "3")])
            )
            self.assertAlmostEqual(
                plugin.state["reward_breakdown"]["terms"]["cracks"], 3.0
            )
            payload = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["seen_cracks"], ["b|2", "c|3"])
            self.assertEqual(len(plugin._seen_cracks), 2)
            plugin.on_stop()

    def test_legacy_state_without_seen_cracks_loads_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "a2c_state.json"
            state_path.write_text(
                json.dumps({"version": 2, "total_steps": 9}), encoding="utf-8"
            )
            plugin = _make_plugin(td)
            plugin.on_start(None)
            self.assertEqual(plugin._total_steps, 9)
            self.assertEqual(plugin._seen_cracks, set())
            plugin.on_tick(_capture_state(1))
            plugin.on_stop()


class MetasploitAutoIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._saved = {
            name: sys.modules.get(name)
            for name in ("plugins.metasploit_auto", "metasploit_auto")
        }
        sys.modules.pop("plugins.metasploit_auto", None)
        sys.modules.pop("metasploit_auto", None)

    def tearDown(self):
        for name, module in self._saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    def _install_stub(self, drain):
        stub = types.ModuleType("plugins.metasploit_auto")
        stub.drain = drain
        sys.modules["plugins.metasploit_auto"] = stub
        return stub

    def test_module_absent_folds_zero_and_never_crashes(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True, metasploit_auto={"enabled": True})
            # Force the absent path even if a real plugins/metasploit_auto.py
            # happens to exist in plugins/.
            plugin.METASPLOIT_AUTO_MODULES = ("plugins._loki_missing_metasploit_auto",)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            plugin.on_tick(_capture_state(6))
            plugin.on_tick(_capture_state(6))
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(breakdown["terms"]["metasploit_actions"], 0.0)
            self.assertFalse(breakdown["metasploit"]["module"])
            self.assertFalse(breakdown["metasploit"]["drained"])
            self.assertAlmostEqual(plugin.state["last_reward"], 0.30, places=4)
            plugin.on_stop()

    def test_stub_drain_counts_fold_into_metasploit_actions_term(self):
        seen_states = []

        def drain(state):
            seen_states.append(state)
            return {"successful": 2, "queued": 3, "failed": 1}

        self._install_stub(drain)
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True, metasploit_auto={"enabled": True})
            _force_action(plugin, "scan")
            plugin.on_start(None)
            shared = _capture_state(4)
            plugin.on_tick(shared)
            plugin.on_tick(shared)
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(
                breakdown["terms"]["metasploit_actions"], 2 * 1.0 + 3 * 0.25
            )
            self.assertAlmostEqual(breakdown["pre_clamp"], 0.2 + 2.75)
            self.assertAlmostEqual(plugin.state["last_reward"], 2.95, places=4)
            self.assertTrue(breakdown["metasploit"]["module"])
            self.assertTrue(breakdown["metasploit"]["drained"])
            self.assertEqual(breakdown["metasploit"]["successful"], 2)
            self.assertEqual(breakdown["metasploit"]["queued"], 3)
            self.assertEqual(breakdown["metasploit"]["failed"], 1)
            self.assertEqual(seen_states, [shared])
            plugin.on_stop()

    def test_stub_list_shape_and_explicit_reward_and_errors(self):
        self._install_stub(
            lambda state: [
                {"status": "success"},
                {"status": "queued"},
                {"status": "failed"},
                {"ok": True},
            ]
        )
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True, metasploit_auto={"enabled": True})
            _force_action(plugin, "scan")
            plugin.on_start(None)
            plugin.on_tick(_capture_state(2))
            plugin.on_tick(_capture_state(2))
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(
                breakdown["terms"]["metasploit_actions"], 2 * 1.0 + 0.25
            )
            self.assertEqual(breakdown["metasploit"]["successful"], 2)
            self.assertEqual(breakdown["metasploit"]["queued"], 1)
            self.assertEqual(breakdown["metasploit"]["failed"], 1)

            # Explicit reward wins over counts.
            sys.modules["plugins.metasploit_auto"].drain = (
                lambda state: {"reward": 4.0, "successful": 1}
            )
            plugin.on_tick(_capture_state(2))
            self.assertAlmostEqual(
                plugin.state["reward_breakdown"]["terms"]["metasploit_actions"], 4.0
            )

            # A raising drain is swallowed and explained.
            def boom(state):
                raise RuntimeError("msfconsole went away")

            sys.modules["plugins.metasploit_auto"].drain = boom
            plugin.on_tick(_capture_state(2))
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(breakdown["terms"]["metasploit_actions"], 0.0)
            self.assertEqual(breakdown["metasploit"].get("error"), "drain failed")
            self.assertAlmostEqual(plugin.state["last_reward"], 0.1, places=4)
            plugin.on_stop()

    def test_stub_weights_come_from_config_table_and_combined_cap(self):
        calls = []

        def drain(state):
            calls.append(state)
            return {"successful": 10}

        self._install_stub(drain)
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(
                td,
                deterministic=True,
                metasploit_auto={"enabled": True, "reward_success": 1.0,
                                 "reward_queued": 0.25},
            )
            self.assertAlmostEqual(plugin.reward_metasploit_success, 1.0)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            plugin.on_tick(_capture_state(6))
            plugin.on_tick(_capture_state(6))
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(breakdown["terms"]["metasploit_actions"], 10.0)
            self.assertAlmostEqual(breakdown["pre_clamp"], 10.3)
            self.assertTrue(breakdown["capped"])
            self.assertEqual(plugin.state["last_reward"], 10.0)

            # Disabled table skips drain() entirely.
            calls.clear()
            disabled = _make_plugin(
                td, deterministic=True,
                metasploit_auto={"enabled": False, "reward_success": 1.0},
            )
            _force_action(disabled, "scan")
            disabled.on_start(None)
            disabled.on_tick(_capture_state(2))
            disabled.on_tick(_capture_state(2))
            self.assertEqual(calls, [])
            self.assertAlmostEqual(
                disabled.state["reward_breakdown"]["terms"]["metasploit_actions"], 0.0
            )
            self.assertFalse(disabled.state["reward_breakdown"]["metasploit"]["module"])
            plugin.on_stop()
            disabled.on_stop()

    def test_metasploit_weights_read_from_config_file(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.toml"
            cfg_path.write_text(
                "\n".join(
                    [
                        "[plugins.metasploit_auto]",
                        "enabled = true",
                        "reward_success = 2.5",
                        "reward_queued = 0.75",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            with mock.patch.dict(
                os.environ, {"LOKI_CONFIG_PATH": str(cfg_path)}, clear=False
            ):
                plugin = _make_plugin(td, isolate_metasploit_auto=False)
                self.assertAlmostEqual(plugin.reward_metasploit_success, 2.5)
                self.assertAlmostEqual(plugin.reward_metasploit_queued, 0.75)
                self.assertTrue(plugin.metasploit_auto_enabled)

                self._install_stub(lambda state: {"successful": 2, "queued": 1})
                _force_action(plugin, "scan")
                plugin.on_start(None)
                plugin.on_tick(_capture_state(1))
                plugin.on_tick(_capture_state(1))
                self.assertAlmostEqual(
                    plugin.state["reward_breakdown"]["terms"]["metasploit_actions"],
                    2 * 2.5 + 0.75,
                )
                plugin.on_stop()


class StatusApiBreakdownTests(unittest.TestCase):
    def test_breakdown_reaches_web_status_snapshot(self):
        from web_ui import ConfigWebUI

        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            plugin.on_tick(_capture_state(6))
            plugin.on_tick(_capture_state(7, [_crack("home", "hunter2")]))
            self.assertAlmostEqual(plugin.state["last_reward"], 3.85, places=4)

            ui = ConfigWebUI("config.toml")
            ui.shared_state["a2c_brain"] = plugin.state
            brain = ui._status_snapshot()["a2c_brain"]
            self.assertEqual(brain["last_reward"], plugin.state["last_reward"])
            breakdown = brain["observation"]["reward_breakdown"]
            self.assertAlmostEqual(breakdown["terms"]["cracks"], 3.0)
            self.assertAlmostEqual(breakdown["terms"]["engines_up"], 0.5)
            self.assertAlmostEqual(breakdown["terms"]["engines_running"], 0.35)
            self.assertAlmostEqual(breakdown["pre_clamp"], 3.85)
            self.assertEqual(breakdown["total"], 3.85)
            self.assertFalse(breakdown["capped"])
            plugin.on_stop()


class PetRewardTests(unittest.TestCase):
    @staticmethod
    def _state(running, pet):
        state = _capture_state(running)
        if pet is not None:
            state["pet"] = pet
        return state

    def test_pet_fed_and_plays_pay_once_per_increment(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)

            plugin.on_tick(self._state(2, {"fed": 1, "plays": 0, "mood": "happy", "xp": 3}))
            self.assertEqual(plugin.state["last_reward"], 0.0)
            self.assertEqual(plugin.state["reward_breakdown"]["reason"], "baseline")
            self.assertEqual(plugin.state["observation"]["pet_fed"], 1)

            # Same counters: only the running drip, pet pays nothing.
            plugin.on_tick(self._state(2, {"fed": 1, "plays": 0, "mood": "happy", "xp": 3}))
            self.assertAlmostEqual(plugin.state["last_reward"], 0.1, places=4)
            self.assertAlmostEqual(
                plugin.state["reward_breakdown"]["terms"]["pet"], 0.0
            )

            # 2 new fed (2 * 0.5) + 2 new plays (2 * 0.1) = 1.2, drip 0.1.
            plugin.on_tick(self._state(2, {"fed": 3, "plays": 2}))
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(breakdown["terms"]["pet"], 1.2)
            self.assertAlmostEqual(breakdown["pre_clamp"], 1.3)
            self.assertAlmostEqual(plugin.state["last_reward"], 1.3, places=4)
            self.assertEqual(plugin.state["observation"]["delta_pet_fed"], 2)
            self.assertEqual(plugin.state["observation"]["delta_pet_plays"], 2)

            # Paid once: repeating the same counters pays nothing.
            plugin.on_tick(self._state(2, {"fed": 3, "plays": 2}))
            self.assertAlmostEqual(
                plugin.state["reward_breakdown"]["terms"]["pet"], 0.0
            )
            self.assertAlmostEqual(plugin.state["last_reward"], 0.1, places=4)

            # A missing pet block carries counts forward (no double pay).
            plugin.on_tick(self._state(2, None))
            self.assertAlmostEqual(plugin.state["last_reward"], 0.1, places=4)
            self.assertEqual(plugin.state["observation"]["pet_fed"], 3)
            plugin.on_tick(self._state(2, {"fed": 3, "plays": 3}))
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(breakdown["terms"]["pet"], 0.1)
            self.assertAlmostEqual(plugin.state["last_reward"], 0.2, places=4)

            # Malformed counters keep the last good values instead of crashing.
            plugin.on_tick(self._state(2, {"fed": "bad", "plays": None}))
            self.assertAlmostEqual(
                plugin.state["reward_breakdown"]["terms"]["pet"], 0.0
            )
            plugin.on_tick(self._state(2, "not a dict"))
            self.assertAlmostEqual(plugin.state["last_reward"], 0.1, places=4)

            # Big pet burst is summed with the rest and clamped.
            plugin.on_tick(self._state(2, {"fed": 33, "plays": 3}))
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(breakdown["terms"]["pet"], 15.0)
            self.assertAlmostEqual(breakdown["pre_clamp"], 15.1)
            self.assertTrue(breakdown["capped"])
            self.assertEqual(plugin.state["last_reward"], 10.0)
            plugin.on_stop()

    def test_pet_weights_configurable_and_baseline_after_restart(self):
        with tempfile.TemporaryDirectory() as td:
            first = _make_plugin(
                td, deterministic=True, reward_pet_fed=1.0, reward_pet_plays=0.25
            )
            _force_action(first, "scan")
            first.on_start(None)
            first.on_tick(self._state(1, {"fed": 5, "plays": 5}))
            self.assertEqual(first.state["last_reward"], 0.0)
            first.on_tick(self._state(1, {"fed": 6, "plays": 6}))
            breakdown = first.state["reward_breakdown"]
            self.assertAlmostEqual(breakdown["terms"]["pet"], 1.25)
            self.assertAlmostEqual(first.state["last_reward"], 1.3, places=4)
            first.on_stop()

            # Restart: the baseline tick adopts current counters, so already
            # paid increments do not pay again.
            second = _make_plugin(
                td, deterministic=True, reward_pet_fed=1.0, reward_pet_plays=0.25
            )
            _force_action(second, "scan")
            second.on_start(None)
            second.on_tick(self._state(1, {"fed": 10, "plays": 10}))
            self.assertEqual(second.state["last_reward"], 0.0)
            second.on_tick(self._state(1, {"fed": 10, "plays": 10}))
            self.assertAlmostEqual(
                second.state["reward_breakdown"]["terms"]["pet"], 0.0
            )
            self.assertAlmostEqual(second.state["last_reward"], 0.05, places=4)
            second.on_tick(self._state(1, {"fed": 11, "plays": 10}))
            self.assertAlmostEqual(
                second.state["reward_breakdown"]["terms"]["pet"], 1.0
            )
            second.on_stop()

    def test_root_shared_state_pet_visible_with_fresh_frame_dicts(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            root = {"pet": {"fed": 1, "plays": 0, "mood": "happy"}}
            loki = types.SimpleNamespace(shared_state=root, ui=None)
            plugin.on_start(loki)
            # main.py hands each on_tick a fresh frame dict without "pet"
            # because pet_actions runs after a2c_brain in the same frame.
            plugin.on_tick(_capture_state(2))
            self.assertEqual(plugin.state["reward_breakdown"]["reason"], "baseline")
            self.assertEqual(plugin.state["observation"]["pet_fed"], 1)

            root["pet"] = {"fed": 2, "plays": 1, "mood": "happy"}
            plugin.on_tick(_capture_state(2))
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(breakdown["terms"]["pet"], 0.5 + 0.1)
            self.assertAlmostEqual(plugin.state["last_reward"], 0.7, places=4)

            # A frame that does carry pet wins over the root copy.
            frame = _capture_state(2)
            frame["pet"] = {"fed": 4, "plays": 1}
            plugin.on_tick(frame)
            self.assertAlmostEqual(
                plugin.state["reward_breakdown"]["terms"]["pet"], 2 * 0.5
            )
            plugin.on_stop()

    def test_crack_key_field_and_summary_cracks_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            plugin.on_tick(_capture_state(2))
            keyed = {"capture_engines": {
                "summary": {"running": 2, "error": 0, "failed": 0,
                            "cracks": [{"key": "home|hunter2", "ssid": "home",
                                        "passwd": "hunter2"}]},
            }}
            plugin.on_tick(keyed)
            self.assertAlmostEqual(
                plugin.state["reward_breakdown"]["terms"]["cracks"], 3.0
            )
            # Same crack reported without key and without the top-level list.
            plain = {"capture_engines": {
                "summary": {"running": 2, "error": 0, "failed": 0,
                            "cracks": [{"ssid": "home", "passwd": "hunter2"}]},
            }}
            plugin.on_tick(plain)
            self.assertAlmostEqual(
                plugin.state["reward_breakdown"]["terms"]["cracks"], 0.0
            )
            plugin.on_stop()



# Real capture_engines state captured from the Pi (/api/status on loki.local,
# 2026-12-31): 13 engines, summary running=2 (bettercap, gps), failed=4,
# ok=2, waiting=2, missing=1, unconfigured=2, cracks=[].  The Pi's old brain
# read this exact payload as reward 0.0 on every tick.
LIVE_PI_ENGINE_STATUS = {
    "bettercap": "running",
    "mimikatz": "failed",
    "kismet": "failed",
    "wifite2": "failed",
    "airgeddon": "failed",
    "marauder": "missing",
    "gps": "running",
    "hcxtools": "waiting",
    "hashcat": "waiting",
    "wpa_sec": "unconfigured",
    "onlinehashcrack": "unconfigured",
    "webgpsmap": "ok",
    "wigle": "ok",
}


def _live_pi_state(running=2, cracks=None, failed=4, error=0):
    engines = {
        name: {"name": name, "status": status}
        for name, status in LIVE_PI_ENGINE_STATUS.items()
    }
    return {
        "capture_engines": {
            "summary": {
                "total": len(engines),
                "running": running,
                "error": error,
                "failed": failed,
                "ok": 2,
                "waiting": 2,
                "missing": 1,
                "unconfigured": 2,
            },
            "engines": engines,
            "cracks": list(cracks or []),
        }
    }


class LivePiTelemetryTests(unittest.TestCase):
    """Reward on the real /api/status payload captured from the Pi."""

    def test_live_pi_snapshot_pays_steady_drip_instead_of_zero(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)

            # Baseline tick on the live payload (running=2, failed=4).
            plugin.on_tick(_live_pi_state())
            self.assertEqual(plugin.state["last_reward"], 0.0)
            breakdown = plugin.state["reward_breakdown"]
            self.assertEqual(breakdown["reason"], "baseline")
            self.assertTrue(breakdown["healthy"])
            obs = plugin.state["observation"]
            self.assertEqual(obs["running_count"], 2)
            self.assertEqual(obs["error_count"], 4)
            self.assertEqual(obs["delta_cracks"], 0)

            # Unchanged live snapshot: 2 * 0.05 = 0.10 (the old brain paid 0).
            plugin.on_tick(_live_pi_state())
            self.assertAlmostEqual(plugin.state["last_reward"], 0.10, places=4)
            breakdown = plugin.state["reward_breakdown"]
            self.assertEqual(breakdown["reason"], "ok")
            self.assertAlmostEqual(breakdown["terms"]["engines_running"], 0.10)
            self.assertAlmostEqual(breakdown["terms"]["errors"], 0.0)
            self.assertAlmostEqual(
                sum(breakdown["terms"].values()), breakdown["pre_clamp"]
            )

            # The brain does not need the per-engine map: summary + cracks is enough.
            slim = {"capture_engines": {"summary": {
                "running": 2, "error": 0, "failed": 4}, "cracks": []}}
            plugin.on_tick(slim)
            self.assertAlmostEqual(plugin.state["last_reward"], 0.10, places=4)
            plugin.on_stop()

    def test_live_pi_engine_up_and_crack_pay_then_dedupe(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            plugin.on_tick(_live_pi_state())
            plugin.on_tick(_live_pi_state())
            self.assertAlmostEqual(plugin.state["last_reward"], 0.10, places=4)

            # One failed engine comes up: running 2 -> 3, newly reaching the
            # tools-ready threshold (3): +0.5 engine_up + 3 * 0.05 running
            # + 0.75 tools_ready = 1.40.
            plugin.on_tick(_live_pi_state(running=3))
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(plugin.state["last_reward"], 1.40, places=4)
            self.assertAlmostEqual(breakdown["terms"]["engines_up"], 0.5)
            self.assertAlmostEqual(breakdown["terms"]["engines_running"], 0.15)
            self.assertAlmostEqual(breakdown["terms"]["tools_ready"], 0.75)
            self.assertAlmostEqual(breakdown["terms"]["errors"], 0.0)
            self.assertEqual(plugin.state["observation"]["tools_ready"], True)

            # A crack lands in the capture_engines cracks list: 3.0 + 0.15
            # (tools_ready already paid on the 2 -> 3 crossing).
            crack = {
                "ssid": "LivePiTest",
                "passwd": "hunter2",
                "key": "LivePiTest|hunter2",
                "source": "hashcat",
            }
            plugin.on_tick(_live_pi_state(running=3, cracks=[crack]))
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(plugin.state["last_reward"], 3.15, places=4)
            self.assertAlmostEqual(breakdown["terms"]["cracks"], 3.0)
            self.assertEqual(breakdown["terms"]["tools_ready"], 0.0)
            self.assertEqual(plugin.state["observation"]["seen_crack_count"], 1)

            # The same crack on the next tick (and after a restart) pays once.
            plugin.on_tick(_live_pi_state(running=3, cracks=[crack]))
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(breakdown["terms"]["cracks"], 0.0)
            self.assertAlmostEqual(plugin.state["last_reward"], 0.15, places=4)
            plugin.on_stop()

            again = _make_plugin(td, deterministic=True)
            _force_action(again, "scan")
            again.on_start(None)
            again.on_tick(_live_pi_state(running=3, cracks=[crack]))
            again.on_tick(_live_pi_state(running=3, cracks=[crack]))
            self.assertAlmostEqual(
                again.state["reward_breakdown"]["terms"]["cracks"], 0.0
            )
            again.on_stop()

    def test_live_pi_healthy_floor_keeps_passive_tick_above_zero(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "idle")
            plugin.on_start(None)
            plugin.on_tick(_live_pi_state())
            plugin.on_tick(_live_pi_state())
            breakdown = plugin.state["reward_breakdown"]
            # 2 * 0.05 drip - 0.15 passive - 0.15 streak = -0.20 -> floored to 0.10.
            self.assertAlmostEqual(breakdown["terms"]["engines_running"], 0.10)
            self.assertAlmostEqual(breakdown["terms"]["passive"], -0.30)
            self.assertAlmostEqual(breakdown["terms"]["floor"], 0.30)
            self.assertAlmostEqual(plugin.state["last_reward"], 0.10, places=4)
            self.assertEqual(breakdown["reason"], "healthy_floor")
            self.assertGreater(plugin.state["last_reward"], 0.0)
            plugin.on_stop()

    def test_bettercap_block_keeps_capture_engines_running_and_cracks(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            bettercap = {
                "ap_count": 1, "client_count": 0,
                "error_count": 0, "last_http_status": 200,
            }

            def frame(cracks=None):
                state = _live_pi_state(cracks=cracks)
                state["bettercap"] = dict(bettercap)
                return state

            plugin.on_tick(frame())
            self.assertEqual(plugin.state["source"], "bettercap")
            plugin.on_tick(frame())
            # AP/client/error fields come from bettercap (unchanged) but the
            # two live capture engines still pay 2 * 0.05.
            self.assertAlmostEqual(plugin.state["last_reward"], 0.10, places=4)
            self.assertEqual(plugin.state["observation"]["running_count"], 2)
            self.assertEqual(plugin.state["observation"]["ap_count"], 1)

            crack = {"ssid": "home", "passwd": "hunter2"}
            plugin.on_tick(frame([crack]))
            self.assertAlmostEqual(plugin.state["last_reward"], 3.10, places=4)
            self.assertAlmostEqual(
                plugin.state["reward_breakdown"]["terms"]["cracks"], 3.0
            )
            plugin.on_tick(frame([crack]))
            self.assertAlmostEqual(
                plugin.state["reward_breakdown"]["terms"]["cracks"], 0.0
            )
            self.assertAlmostEqual(plugin.state["last_reward"], 0.10, places=4)
            plugin.on_stop()


class CompanionRewardTests(unittest.TestCase):
    """shared_state["companion"]["useful"] pays +0.3 per new help event."""

    @staticmethod
    def _state(running, companion):
        state = _capture_state(running)
        if companion is not None:
            state["companion"] = companion
        return state

    def test_companion_useful_pays_once_per_increment_and_carries_forward(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            alien = {"id": "cyber", "name": "Xen", "theme": "cyber", "useful": 2,
                     "acts": 2, "level": 1, "mood": "curious", "line": "hi"}

            plugin.on_tick(self._state(2, alien))
            self.assertEqual(plugin.state["last_reward"], 0.0)
            self.assertEqual(plugin.state["reward_breakdown"]["reason"], "baseline")
            self.assertEqual(plugin.state["observation"]["companion_useful"], 2)
            # Once a companion block is present, the term is part of terms.
            self.assertEqual(
                set(plugin.state["reward_breakdown"]["terms"]),
                set(A2CBrainPlugin.REWARD_TERMS),
            )

            # Same counters: running drip only, companion 0.
            plugin.on_tick(self._state(2, alien))
            self.assertAlmostEqual(plugin.state["last_reward"], 0.1, places=4)
            self.assertAlmostEqual(
                plugin.state["reward_breakdown"]["terms"]["companion"], 0.0
            )

            # 3 new useful events: 3 * 0.3 = 0.9, drip 0.1.
            plugin.on_tick(self._state(2, dict(alien, useful=5)))
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(breakdown["terms"]["companion"], 0.9)
            self.assertAlmostEqual(breakdown["pre_clamp"], 1.0)
            self.assertAlmostEqual(plugin.state["last_reward"], 1.0, places=4)
            self.assertEqual(plugin.state["observation"]["delta_companion_useful"], 3)
            self.assertAlmostEqual(
                sum(breakdown["terms"].values()), breakdown["pre_clamp"]
            )

            # Paid once: same counters pay nothing.
            plugin.on_tick(self._state(2, dict(alien, useful=5)))
            self.assertAlmostEqual(
                plugin.state["reward_breakdown"]["terms"]["companion"], 0.0
            )
            self.assertAlmostEqual(plugin.state["last_reward"], 0.1, places=4)

            # Missing companion block carries the count forward (no double pay).
            plugin.on_tick(self._state(2, None))
            self.assertAlmostEqual(plugin.state["last_reward"], 0.1, places=4)
            self.assertEqual(plugin.state["observation"]["companion_useful"], 5)
            plugin.on_tick(self._state(2, dict(alien, useful=6)))
            self.assertAlmostEqual(
                plugin.state["reward_breakdown"]["terms"]["companion"], 0.3
            )
            self.assertAlmostEqual(plugin.state["last_reward"], 0.4, places=4)

            # Malformed counters keep the last good value instead of crashing.
            plugin.on_tick(self._state(2, dict(alien, useful="bad")))
            self.assertAlmostEqual(
                plugin.state["reward_breakdown"]["terms"]["companion"], 0.0
            )
            plugin.on_tick(self._state(2, "not a dict"))
            self.assertAlmostEqual(plugin.state["last_reward"], 0.1, places=4)

            # Burst: 34 new events * 0.3 = 10.2 + 0.1 drip -> capped at 10.0.
            plugin.on_tick(self._state(2, dict(alien, useful=40)))
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(breakdown["terms"]["companion"], 10.2)
            self.assertAlmostEqual(breakdown["pre_clamp"], 10.3)
            self.assertTrue(breakdown["capped"])
            self.assertEqual(plugin.state["last_reward"], 10.0)
            plugin.on_stop()

    def test_companion_keeps_healthy_floor_and_clip(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "idle")
            plugin.on_start(None)
            alien = {"useful": 1}
            plugin.on_tick(self._state(2, alien))
            plugin.on_tick(self._state(2, alien))
            breakdown = plugin.state["reward_breakdown"]
            # idle+idle: 0.10 drip - 0.30 passive = -0.20 -> floored to 0.10.
            self.assertAlmostEqual(breakdown["terms"]["passive"], -0.30)
            self.assertAlmostEqual(breakdown["terms"]["floor"], 0.30)
            self.assertAlmostEqual(plugin.state["last_reward"], 0.10, places=4)
            self.assertEqual(breakdown["reason"], "healthy_floor")

            # Companion help event + cap in one tick: 42 * 0.3 = 12.6.
            plugin.on_tick(self._state(2, {"useful": 43}))
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(breakdown["terms"]["companion"], 12.6)
            self.assertTrue(breakdown["capped"])
            self.assertEqual(plugin.state["last_reward"], 10.0)
            plugin.on_stop()

    def test_companion_weight_configurable_and_root_state_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True, reward_companion=1.0)
            _force_action(plugin, "scan")
            root = {"companion": {"useful": 1, "name": "Xen"}}
            loki = types.SimpleNamespace(shared_state=root, ui=None)
            plugin.on_start(loki)
            # Frame dict has no "companion" (companions ticks after a2c_brain):
            # the persistent root copy is read.
            plugin.on_tick(_capture_state(2))
            self.assertEqual(plugin.state["last_reward"], 0.0)
            self.assertEqual(plugin.state["observation"]["companion_useful"], 1)
            root["companion"] = {"useful": 2, "name": "Xen"}
            plugin.on_tick(_capture_state(2))
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(breakdown["terms"]["companion"], 1.0)
            self.assertAlmostEqual(plugin.state["last_reward"], 1.1, places=4)

            # A frame that carries companion wins over the root copy.
            frame = _capture_state(2)
            frame["companion"] = {"useful": 4}
            plugin.on_tick(frame)
            self.assertAlmostEqual(
                plugin.state["reward_breakdown"]["terms"]["companion"], 2.0
            )
            plugin.on_stop()

    def test_companion_absent_keeps_old_term_set_and_config_defaults(self):
        import tomllib

        data = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
        brain = data["plugins"]["a2c_brain"]
        self.assertEqual(brain["reward_companion"], 0.3)
        self.assertEqual(
            A2CBrainPlugin.DEFAULT_REWARD_WEIGHTS["reward_companion"], 0.3
        )
        self.assertIn("companion", A2CBrainPlugin.REWARD_TERMS)
        cb = data["plugins"]["companion_brain"]
        self.assertEqual(cb["enabled"], True)
        self.assertEqual(cb["lr"], 0.05)
        self.assertEqual(cb["gamma"], 0.97)
        self.assertEqual(cb["actors"], 3)
        self.assertEqual(cb["epsilon"], 0.2)
        self.assertEqual(cb["reward_scale"], 1.0)

        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            plugin.on_tick(_capture_state(2))
            self.assertEqual(
                set(plugin.state["reward_breakdown"]["terms"]),
                set(A2CBrainPlugin.REWARD_TERMS) - {"companion"},
            )
            plugin.on_tick(_capture_state(2))
            self.assertEqual(
                set(plugin.state["reward_breakdown"]["terms"]),
                set(A2CBrainPlugin.REWARD_TERMS) - {"companion"},
            )
            self.assertAlmostEqual(plugin.state["last_reward"], 0.1, places=4)
            plugin.on_stop()


class RewardSignalAndCompanionBrainTests(unittest.TestCase):
    def test_reward_signal_published_each_tick_on_frame_and_root(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            root = {}
            loki = types.SimpleNamespace(shared_state=root, ui=None)
            plugin.on_start(loki)

            frame = _capture_state(2)
            plugin.on_tick(frame)
            signal = frame["reward_signal"]
            self.assertEqual(set(signal), {"total", "pre_clamp", "terms", "ts"})
            self.assertEqual(signal["total"], 0.0)
            self.assertEqual(signal["pre_clamp"], 0.0)
            self.assertTrue(all(v == 0.0 for v in signal["terms"].values()))
            self.assertIsInstance(signal["ts"], float)
            self.assertIs(root["reward_signal"], signal)

            frame2 = _capture_state(3)
            plugin.on_tick(frame2)
            signal2 = frame2["reward_signal"]
            # 0.5 engine_up + 0.15 running + 0.75 tools_ready (2 -> 3 running)
            self.assertAlmostEqual(signal2["total"], 1.40, places=6)
            self.assertAlmostEqual(signal2["pre_clamp"], 1.40, places=6)
            self.assertAlmostEqual(signal2["terms"]["engines_up"], 0.5)
            self.assertAlmostEqual(signal2["terms"]["engines_running"], 0.15)
            self.assertAlmostEqual(signal2["terms"]["tools_ready"], 0.75)
            # terms is a copy: mutating the signal cannot corrupt the state.
            self.assertIsNot(
                signal2["terms"], plugin.state["reward_breakdown"]["terms"]
            )
            signal2["terms"]["cracks"] = 99.0
            self.assertEqual(
                plugin.state["reward_breakdown"]["terms"]["cracks"], 0.0
            )
            self.assertIs(root["reward_signal"], signal2)

            # Capped tick: total is the clamped reward, pre_clamp the raw sum.
            frame3 = _capture_state(3, [_crack(f"n{i}", f"p{i}") for i in range(5)])
            plugin.on_tick(frame3)
            signal3 = frame3["reward_signal"]
            self.assertEqual(signal3["total"], 10.0)
            self.assertAlmostEqual(signal3["pre_clamp"], 15.15, places=6)
            self.assertAlmostEqual(signal3["terms"]["cracks"], 15.0)
            plugin.on_stop()

    @staticmethod
    def _stub(**attrs):
        module = types.ModuleType("plugins.companion_brain")
        for key, value in attrs.items():
            setattr(module, key, value)
        return module

    def test_observe_hook_receives_shared_and_signal(self):
        with tempfile.TemporaryDirectory() as td:
            calls = []
            stub = self._stub(
                observe=lambda shared, signal: calls.append((shared, signal))
            )
            with mock.patch.dict(sys.modules, {"plugins.companion_brain": stub}):
                plugin = _make_plugin(
                    td, deterministic=True, companion_brain={"enabled": True}
                )
                _force_action(plugin, "scan")
                plugin.on_start(None)
                frame = _capture_state(2)
                plugin.on_tick(frame)
                plugin.on_tick(frame)
                self.assertEqual(len(calls), 2)
                shared, signal = calls[-1]
                self.assertIs(shared, frame)
                self.assertIs(shared["reward_signal"], signal)
                self.assertAlmostEqual(signal["total"], 0.1, places=6)
                self.assertEqual(plugin._companion_brain_hook, "observe")
                plugin.on_stop()

    def test_drain_fallback_swallows_errors_and_disabled_config(self):
        with tempfile.TemporaryDirectory() as td:
            drained = []
            stub = self._stub(drain=lambda state: drained.append(state))
            with mock.patch.dict(sys.modules, {"plugins.companion_brain": stub}):
                plugin = _make_plugin(
                    td, deterministic=True, companion_brain={"enabled": True}
                )
                _force_action(plugin, "scan")
                plugin.on_start(None)
                plugin.on_tick(_capture_state(2))
                self.assertEqual(len(drained), 1)
                self.assertIs(drained[0], plugin.state)
                self.assertEqual(plugin._companion_brain_hook, "drain")
                plugin.on_stop()

            # observe raising is swallowed: the tick still updates the brain.
            def boom(shared, signal):
                raise RuntimeError("boom")

            stub = self._stub(observe=boom)
            with mock.patch.dict(sys.modules, {"plugins.companion_brain": stub}):
                plugin = _make_plugin(
                    td, deterministic=True, companion_brain={"enabled": True}
                )
                _force_action(plugin, "scan")
                plugin.on_start(None)
                plugin.on_tick(_capture_state(2))
                plugin.on_tick(_capture_state(2))
                self.assertAlmostEqual(plugin.state["last_reward"], 0.1, places=4)
                self.assertIsNone(plugin._companion_brain_hook)
                plugin.on_stop()

            # No hook attributes at all: nothing happens, no crash.
            stub = self._stub()
            with mock.patch.dict(sys.modules, {"plugins.companion_brain": stub}):
                plugin = _make_plugin(
                    td, deterministic=True, companion_brain={"enabled": True}
                )
                plugin.on_start(None)
                plugin.on_tick(_capture_state(2))
                self.assertIsNone(plugin._companion_brain_hook)
                plugin.on_stop()

            # [plugins.companion_brain] enabled = false turns the hook off.
            calls = []
            stub = self._stub(observe=lambda shared, signal: calls.append(signal))
            with mock.patch.dict(sys.modules, {"plugins.companion_brain": stub}):
                plugin = _make_plugin(
                    td, deterministic=True, companion_brain={"enabled": False}
                )
                plugin.on_start(None)
                plugin.on_tick(_capture_state(2))
                self.assertEqual(calls, [])
                self.assertIsNone(plugin._companion_brain_hook)
                plugin.on_stop()

    def test_companion_brain_config_read_from_config_file(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.toml"
            cfg_path.write_text(
                "\n".join(
                    [
                        "[plugins.companion_brain]",
                        "enabled = true",
                        "lr = 0.11",
                        "gamma = 0.8",
                        "actors = 2",
                        "epsilon = 0.3",
                        "reward_scale = 2.0",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            calls = []
            stub = self._stub(observe=lambda shared, signal: calls.append(signal))
            with mock.patch.dict(
                os.environ, {"LOKI_CONFIG_PATH": str(cfg_path)}, clear=False
            ), mock.patch.dict(sys.modules, {"plugins.companion_brain": stub}):
                plugin = _make_plugin(td, isolate_companion_brain=False)
                self.assertTrue(plugin.companion_brain_enabled)
                self.assertEqual(plugin.companion_brain_cfg["lr"], 0.11)
                self.assertEqual(plugin.companion_brain_cfg["actors"], 2)
                plugin.on_start(None)
                plugin.on_tick(_capture_state(1))
                self.assertEqual(len(calls), 1)
                plugin.on_stop()


class TuningChartTests(unittest.TestCase):
    """The tuned A2C defaults: capture 3.0 = 1.00 anchor, dense rows x 3.0."""

    def test_default_weights_follow_the_capture_anchor_table(self):
        w = A2CBrainPlugin.DEFAULT_REWARD_WEIGHTS
        # 0.10 / 0.05 / 0.05 / 0.02 / -0.02 / -0.05 / -0.05 ratios x 3.0
        self.assertAlmostEqual(w["reward_crack"], 3.0)
        self.assertAlmostEqual(w["reward_new_ap"], 0.3)
        self.assertAlmostEqual(w["reward_new_client"], 0.15)
        self.assertAlmostEqual(w["reward_focus_ap"], 0.15)
        self.assertAlmostEqual(w["reward_hop_ap"], 0.06)
        self.assertAlmostEqual(w["penalty_hop_empty"], 0.06)
        self.assertAlmostEqual(w["penalty_passive"], 0.15)
        self.assertAlmostEqual(w["penalty_repeat"], 0.15)
        self.assertAlmostEqual(w["penalty_passive_streak"], 0.15)
        self.assertEqual(A2CBrainPlugin.DEFAULT_REPEAT_NO_RESULT, 5)
        # one capture outweighs a busy dense tick (new AP + client + focus + drip)
        dense_tick = (
            w["reward_new_ap"] + w["reward_new_client"] + w["reward_focus_ap"]
            + w["reward_engine_running"] * 15
        )
        self.assertLess(dense_tick, w["reward_crack"])

    def test_learning_defaults_keep_the_chart_targets(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td)
            self.assertAlmostEqual(plugin.gamma, 0.97)
            self.assertAlmostEqual(plugin.actor_lr, 0.05)
            self.assertAlmostEqual(plugin.critic_lr, 0.10)
            self.assertAlmostEqual(plugin.entropy_beta, 0.01)
            self.assertAlmostEqual(plugin.advantage_clip, 5.0)
            self.assertEqual(plugin.repeat_no_result, 5)
            self.assertIs(_make_plugin(td, learning=True).learning, True)
            self.assertIs(_make_plugin(td, deterministic=False).deterministic, False)

    def test_stock_config_and_example_share_the_tuned_defaults(self):
        import tomllib

        for name in ("config.toml", "config.example.toml"):
            data = tomllib.loads((ROOT / name).read_text(encoding="utf-8"))
            brain = data["plugins"]["a2c_brain"]
            self.assertIs(brain["enabled"], True, name)
            self.assertIs(brain["learning"], True, name)
            self.assertIs(brain["deterministic"], False, name)
            self.assertAlmostEqual(brain["gamma"], 0.97, msg=name)
            self.assertAlmostEqual(brain["entropy_beta"], 0.01, msg=name)
            self.assertEqual(brain["repeat_no_result"], 5, name)
            for key, default in A2CBrainPlugin.DEFAULT_REWARD_WEIGHTS.items():
                self.assertIn(key, brain, f"{name}: {key}")
                self.assertAlmostEqual(float(brain[key]), default, msg=f"{name}: {key}")
            cb = data["plugins"]["companion_brain"]
            self.assertAlmostEqual(cb["gamma"], 0.97, msg=name)
            self.assertEqual(cb["actors"], 3, name)

    def test_idle_pays_passive_and_cooldown_is_free(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td)
            prev = {"ap_count": 0, "client_count": 0, "error_count": 0, "http_status": 200}
            cur = dict(prev)
            self.assertAlmostEqual(
                plugin._reward_terms(prev, cur, "idle")["passive"], -0.15
            )
            self.assertAlmostEqual(
                plugin._reward_terms(prev, cur, "cooldown")["passive"], 0.0
            )
            self.assertAlmostEqual(
                plugin._reward_terms(prev, cur, "scan")["passive"], 0.0
            )

    def test_bettercap_targeting_rewards(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td)
            base = {"ap_count": 3, "client_count": 2, "error_count": 0,
                    "http_status": 200, "source": "bettercap"}
            self.assertAlmostEqual(
                plugin._reward_terms(base, base, "focus_ap")["targeting"], 0.15
            )
            self.assertAlmostEqual(
                plugin._reward_terms(base, base, "channel_hop")["targeting"], 0.06
            )
            empty = dict(base, ap_count=0, client_count=0)
            self.assertEqual(
                plugin._reward_terms(empty, empty, "focus_ap")["targeting"], 0.0
            )
            self.assertAlmostEqual(
                plugin._reward_terms(empty, empty, "channel_hop")["targeting"], -0.06
            )
            self.assertEqual(
                plugin._reward_terms(base, base, "scan")["targeting"], 0.0
            )
            # capture_engines source has no AP feed: no targeting rewards or penalties
            no_feed = dict(base, source="capture_engines")
            self.assertEqual(
                plugin._reward_terms(no_feed, no_feed, "focus_ap")["targeting"], 0.0
            )
            self.assertEqual(
                plugin._reward_terms(no_feed, no_feed, "channel_hop")["targeting"], 0.0
            )

    def test_repeat_no_result_penalty_fires_every_repeat_no_result_ticks(self):
        with tempfile.TemporaryDirectory() as td:
            prev = {"ap_count": 0, "client_count": 0, "error_count": 0,
                    "http_status": 200, "running_count": 0, "delta_cracks": 0}
            cur = dict(prev)
            plugin = _make_plugin(td)
            paid = [
                plugin._score_transition(prev, cur, "scan", "scan", {})[1]["terms"]["repeat"]
                for _ in range(10)
            ]
            self.assertEqual(paid[:4], [0.0, 0.0, 0.0, 0.0])
            self.assertAlmostEqual(paid[4], -0.15)
            self.assertEqual(paid[5:9], [0.0, 0.0, 0.0, 0.0])
            self.assertAlmostEqual(paid[9], -0.15)

            # a result resets the streak
            again = _make_plugin(td)
            for _ in range(3):
                again._score_transition(prev, cur, "scan", "scan", {})
            cracked = dict(cur, delta_cracks=1)
            _, breakdown = again._score_transition(prev, cracked, "scan", "scan", {})
            self.assertEqual(breakdown["terms"]["repeat"], 0.0)
            self.assertAlmostEqual(breakdown["terms"]["cracks"], 3.0)
            for _ in range(4):
                _, breakdown = again._score_transition(prev, cur, "scan", "scan", {})
                self.assertEqual(breakdown["terms"]["repeat"], 0.0)
            _, breakdown = again._score_transition(prev, cur, "scan", "scan", {})
            self.assertAlmostEqual(breakdown["terms"]["repeat"], -0.15)

            # a different action resets the streak too
            other = _make_plugin(td)
            for _ in range(4):
                other._score_transition(prev, cur, "scan", "scan", {})
            _, breakdown = other._score_transition(prev, cur, "scan", "focus_ap", {})
            self.assertEqual(breakdown["terms"]["repeat"], 0.0)
            _, breakdown = other._score_transition(prev, cur, "focus_ap", "focus_ap", {})
            self.assertEqual(breakdown["terms"]["repeat"], 0.0)

    def test_repeat_no_result_is_config_driven(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, repeat_no_result=3, penalty_repeat=0.5)
            prev = {"ap_count": 0, "client_count": 0, "error_count": 0,
                    "http_status": 200, "running_count": 0, "delta_cracks": 0}
            cur = dict(prev)
            terms = [
                plugin._score_transition(prev, cur, "focus_ap", "focus_ap", {})[1]["terms"]["repeat"]
                for _ in range(3)
            ]
            self.assertEqual(terms[:2], [0.0, 0.0])
            self.assertAlmostEqual(terms[2], -0.5)



def _flipper_state(events=None, connected=True, battery=87, counters=None, total=None, rate=None):
    flipper = {"connected": connected, "battery": battery}
    if counters is not None:
        flipper["counters"] = dict(counters)
    if total is not None:
        flipper["total_events"] = total
    if rate is not None:
        flipper["event_rate"] = rate
    state = {"flipper": flipper}
    if events is not None:
        state["flipper_events"] = [dict(event) for event in events]
    return state


def _ap_state(ap_count=2, client_count=0):
    return {
        "bettercap": {
            "ap_count": ap_count,
            "client_count": client_count,
            "error_count": 0,
            "last_http_status": 200,
        }
    }


def _engine_summary_state(running, total, degraded=0, error=0, failed=0, cracks=None):
    return {
        "capture_engines": {
            "summary": {
                "running": running,
                "total": total,
                "degraded": degraded,
                "error": error,
                "failed": failed,
            },
            "cracks": list(cracks or []),
        }
    }


def _full_metrics(**overrides):
    metrics = {"ap_count": 0, "client_count": 0, "error_count": 0,
               "http_status": 200, "running_count": 0, "delta_cracks": 0}
    metrics.update(overrides)
    return metrics


class FlipperRewardTests(unittest.TestCase):
    """Flipper Zero events: flipper + curiosity terms, dedupe, decay, config."""

    def test_flipper_event_ids_pay_once_and_dedupe_across_restart(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            events = [
                {"id": "ev-1", "type": "subghz"},
                {"id": "ev-2", "type": "nfc"},
            ]
            plugin.on_tick(_flipper_state(events=events))
            # Baseline tick adopts the existing events without paying them.
            self.assertEqual(plugin.state["last_reward"], 0.0)
            self.assertEqual(plugin.state["reward_breakdown"]["reason"], "baseline")
            obs = plugin.state["observation"]
            self.assertIs(obs["flipper_connected"], True)
            self.assertEqual(obs["flipper_battery"], 87)
            self.assertEqual(obs["flipper_events"], 2)
            self.assertEqual(obs["delta_flipper_events"], 2)
            self.assertEqual(obs["flipper_new_types"], 2)
            self.assertIs(obs["targets_present"], True)
            self.assertEqual(obs["curiosity"], 1.0)
            self.assertEqual(obs["flipper_event_rate"], 0.0)

            # Same events again: nothing new, nothing paid.
            plugin.on_tick(_flipper_state(events=events))
            self.assertEqual(plugin.state["last_reward"], 0.0)
            self.assertEqual(plugin.state["reward_breakdown"]["terms"]["flipper"], 0.0)
            self.assertEqual(plugin.state["reward_breakdown"]["terms"]["curiosity"], 0.0)
            self.assertEqual(plugin.state["observation"]["delta_flipper_events"], 0)
            self.assertIs(plugin.state["observation"]["targets_present"], False)

            # A third event (new id + new type 'ir'): +2 event, +0.5 new type,
            # +0.02 curiosity at the decayed level 0.9 (one scored tick ran).
            plugin.on_tick(_flipper_state(events=events + [{"id": "ev-3", "type": "ir"}]))
            terms = plugin.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["flipper"], 2.5)
            self.assertAlmostEqual(terms["curiosity"], 0.018)
            self.assertAlmostEqual(plugin.state["last_reward"], 2.518)
            self.assertEqual(plugin.state["observation"]["flipper_new_types"], 1)
            self.assertEqual(plugin.state["observation"]["delta_flipper_events"], 1)
            self.assertGreater(plugin.state["observation"]["flipper_event_rate"], 0.0)
            self.assertAlmostEqual(plugin.state["curiosity_level"], 0.81)
            self.assertEqual(
                plugin.state["reward_breakdown"]["terms"]["flipper"],
                round(sum(plugin.state["reward_breakdown"]["terms"].values())
                      - plugin.state["reward_breakdown"]["terms"]["curiosity"],
                      6),
            )
            self.assertAlmostEqual(
                sum(plugin.state["reward_breakdown"]["terms"].values()),
                plugin.state["reward_breakdown"]["pre_clamp"],
            )
            plugin.on_stop()

            # Restart from the same state file: paid ids stay paid.
            again = _make_plugin(td, deterministic=True)
            _force_action(again, "scan")
            again.on_start(None)
            self.assertEqual(again._seen_flipper, {"ev-1", "ev-2", "ev-3"})
            self.assertAlmostEqual(again._curiosity_level, 0.81)
            all_events = events + [{"id": "ev-3", "type": "ir"}]
            again.on_tick(_flipper_state(events=all_events))
            again.on_tick(_flipper_state(events=all_events))
            self.assertEqual(again.state["last_reward"], 0.0)
            self.assertEqual(again.state["reward_breakdown"]["terms"]["flipper"], 0.0)
            # A new id with an already seen type pays the event only.
            again.on_tick(_flipper_state(
                events=all_events + [{"id": "ev-4", "type": "ir"}]
            ))
            terms = again.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["flipper"], 2.0)
            self.assertEqual(terms["curiosity"], 0.0)
            again.on_stop()

    def test_flipper_counters_synthesise_event_ids_and_types(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            plugin.on_tick({"flipper": {"connected": True, "counters": {"subghz": 2, "nfc": 1}}})
            obs = plugin.state["observation"]
            self.assertEqual(obs["flipper_events"], 3)
            self.assertEqual(obs["delta_flipper_events"], 3)
            self.assertEqual(obs["flipper_new_types"], 2)
            self.assertIs(obs["targets_present"], True)
            plugin.on_tick({"flipper": {"connected": True, "counters": {"subghz": 3, "nfc": 1}}})
            obs = plugin.state["observation"]
            terms = plugin.state["reward_breakdown"]["terms"]
            self.assertEqual(obs["flipper_events"], 4)
            self.assertEqual(obs["delta_flipper_events"], 1)
            self.assertEqual(obs["flipper_new_types"], 0)
            self.assertAlmostEqual(terms["flipper"], 2.0)
            self.assertEqual(terms["curiosity"], 0.0)
            self.assertAlmostEqual(plugin.state["last_reward"], 2.0)
            plugin.on_stop()

    def test_flipper_event_container_shapes_and_battery_parsing(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            # flipper_events as a dict container with events/total/rate, battery "64%"
            plugin.on_tick({
                "flipper": {"connected": True, "battery": "64%"},
                "flipper_events": {
                    "events": [{"id": "x1", "type": "rfid"}],
                    "total": 10,
                    "rate": 2.5,
                },
            })
            obs = plugin.state["observation"]
            self.assertEqual(obs["flipper_battery"], 64)
            self.assertEqual(obs["flipper_events"], 10)
            self.assertEqual(obs["delta_flipper_events"], 10)
            self.assertEqual(obs["flipper_new_types"], 1)
            self.assertEqual(obs["flipper_event_rate"], 2.5)
            self.assertIs(obs["targets_present"], True)

            # A bare top-level flipper_counters mapping is enough on its own.
            other = _make_plugin(td, deterministic=True)
            _force_action(other, "scan")
            other.on_start(None)
            other.on_tick({"flipper_counters": {"ir": 2}})
            obs = other.state["observation"]
            self.assertEqual(obs["flipper_events"], 2)
            self.assertEqual(obs["flipper_new_types"], 1)
            self.assertIs(obs["targets_present"], True)
            self.assertIs(obs["flipper_connected"], True)

            # Fractional battery is read as a percentage; junk is ignored.
            frac = _make_plugin(td, deterministic=True)
            frac.on_start(None)
            frac.on_tick({"flipper": {"connected": True, "battery": 0.25}})
            self.assertEqual(frac.state["observation"]["flipper_battery"], 25)
            frac.on_tick({"flipper": {"connected": True, "battery": "nope"}})
            self.assertEqual(frac.state["observation"]["flipper_battery"], 0)
            self.assertIs(frac.state["observation"]["flipper_connected"], True)

    def test_flipper_absent_keeps_zero_terms_and_config_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td)
            plugin.on_start(None)
            _, metrics = plugin._build_observation({})
            self.assertIs(metrics["flipper_connected"], False)
            self.assertEqual(metrics["flipper_battery"], 0)
            self.assertEqual(metrics["flipper_events"], 0)
            self.assertEqual(metrics["delta_flipper_events"], 0)
            self.assertEqual(metrics["flipper_new_types"], 0)
            self.assertEqual(metrics["flipper_event_rate"], 0.0)
            self.assertIs(metrics["targets_present"], False)
            self.assertEqual(metrics["engine_health"], 0.0)
            terms = plugin._reward_terms(metrics, metrics, "scan")
            self.assertEqual(terms["flipper"], 0.0)
            self.assertEqual(terms["curiosity"], 0.0)
            self.assertEqual(set(terms), set(A2CBrainPlugin.REWARD_TERMS) - {"companion"})
            self.assertAlmostEqual(plugin._compute_reward(metrics, metrics, "scan"), 0.0)
            # Malformed flipper blocks never raise and read as absent.
            for junk in ({"flipper": "broken"},
                         {"flipper_events": {"events": "nope"}},
                         {"flipper": {"counters": "nope"}}, {"flipper_counters": [1]}):
                _, m = plugin._build_observation(junk)
                self.assertEqual(m["flipper_events"], 0, junk)
                self.assertIs(m["targets_present"], False, junk)
            # A bare numeric flipper_events is a total counter.
            _, counted = plugin._build_observation({"flipper_events": 42})
            self.assertEqual(counted["flipper_events"], 42)
            self.assertEqual(counted["delta_flipper_events"], 42)
            plugin.on_stop()

            # Class defaults.
            self.assertAlmostEqual(A2CBrainPlugin.DEFAULT_REWARD_WEIGHTS["reward_flipper_event"], 2.0)
            self.assertAlmostEqual(A2CBrainPlugin.DEFAULT_REWARD_WEIGHTS["reward_flipper_new_type"], 0.5)
            self.assertAlmostEqual(A2CBrainPlugin.DEFAULT_REWARD_WEIGHTS["reward_curiosity"], 0.02)
            self.assertAlmostEqual(A2CBrainPlugin.DEFAULT_REWARD_WEIGHTS["penalty_idle_with_targets"], 0.05)
            self.assertEqual(A2CBrainPlugin.DEFAULT_FLIPPER_SEEN_LIMIT, 512)
            self.assertAlmostEqual(A2CBrainPlugin.DEFAULT_CURIOSITY_DECAY, 0.9)
            fresh = _make_plugin(td)
            self.assertAlmostEqual(fresh.reward_flipper_event, 2.0)
            self.assertAlmostEqual(fresh.reward_flipper_new_type, 0.5)
            self.assertAlmostEqual(fresh.reward_curiosity, 0.02)
            self.assertAlmostEqual(fresh.penalty_idle_with_targets, 0.05)
            self.assertAlmostEqual(fresh.curiosity_decay, 0.9)
            self.assertEqual(fresh.flipper_seen_limit, 512)
            self.assertIs(fresh.mask_idle_when_targets, True)
            self.assertIs(fresh.mask_cooldown_when_degraded, True)
            broken = _make_plugin(
                td, reward_flipper_event="nope", reward_curiosity=float("nan"),
                curiosity_decay="x", flipper_seen_limit="bad",
            )
            self.assertAlmostEqual(broken.reward_flipper_event, 2.0)
            self.assertAlmostEqual(broken.reward_curiosity, 0.02)
            self.assertAlmostEqual(broken.curiosity_decay, 0.9)
            self.assertEqual(broken.flipper_seen_limit, 512)

    def test_flipper_config_defaults_in_both_config_files(self):
        import tomllib

        expected_flipper = {
            "enabled": True, "port": "auto", "ignore_ports": [], "baud": 115200, "transport": "auto",
            "poll_interval": 0.25, "reconnect_seconds": 5.0, "event_limit": 64,
            "mock": False,
        }
        expected_brain = {
            "reward_flipper_event": 2.0, "reward_flipper_new_type": 0.5,
            "reward_curiosity": 0.02, "curiosity_decay": 0.9,
            "penalty_idle_with_targets": 0.05, "mask_idle_when_targets": True,
            "mask_cooldown_when_degraded": True, "flipper_seen_limit": 512,
        }
        expected_companion = {
            "replay_enabled": True,
            "replay_path": "~/.local/share/loki/experience_replay.jsonl",
            "replay_capacity": 5000, "replay_batch": 16,
            "replay_prioritized": True, "checkpoint_best": True,
            "rollout_window": 50, "restore_drop_pct": 0.35,
        }
        for name in ("config.toml", "config.example.toml"):
            data = tomllib.loads((ROOT / name).read_text(encoding="utf-8"))
            flipper = data["plugins"]["flipper"]
            for key, value in expected_flipper.items():
                self.assertEqual(flipper.get(key), value, f"{name}: {key}")
            self.assertEqual(set(flipper), set(expected_flipper), name)
            brain = data["plugins"]["a2c_brain"]
            for key, value in expected_brain.items():
                self.assertEqual(brain.get(key), value, f"{name}: {key}")
            companion = data["plugins"]["companion_brain"]
            for key, value in expected_companion.items():
                self.assertEqual(companion.get(key), value, f"{name}: {key}")
        # The shipped configs stay identical apart from their headers.
        stock = (ROOT / "config.toml").read_text(encoding="utf-8").split("\n", 1)[1]
        example = (ROOT / "config.example.toml").read_text(encoding="utf-8")
        for section in ("[plugins.flipper]", "[plugins.a2c_brain]", "[plugins.companion_brain]"):
            self.assertIn(section, stock)
            self.assertIn(section, example)

    def test_curiosity_decays_every_tick_and_pays_a_kind_once(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            plugin.on_tick(_flipper_state(events=[{"id": "a", "type": "subghz"}]))
            plugin.on_tick(_flipper_state(events=[
                {"id": "a", "type": "subghz"}, {"id": "b", "type": "nfc"},
            ]))
            terms = plugin.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["flipper"], 2.5)
            self.assertAlmostEqual(terms["curiosity"], 0.02)  # level 1.0
            self.assertAlmostEqual(plugin._curiosity_level, 0.9)

            plugin.on_tick(_flipper_state(events=[
                {"id": "a", "type": "subghz"}, {"id": "b", "type": "nfc"},
                {"id": "c", "type": "ir"},
            ]))
            terms = plugin.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["flipper"], 2.5)
            self.assertAlmostEqual(terms["curiosity"], 0.018)  # level 0.9
            self.assertEqual(plugin.state["observation"]["curiosity"], 0.9)
            self.assertAlmostEqual(plugin.state["curiosity_level"], 0.81)

            # Seen type again: the id pays, curiosity stays 0 and still decays.
            plugin.on_tick(_flipper_state(events=[
                {"id": "a", "type": "subghz"}, {"id": "b", "type": "nfc"},
                {"id": "c", "type": "ir"}, {"id": "d", "type": "subghz"},
            ]))
            terms = plugin.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["flipper"], 2.0)
            self.assertEqual(terms["curiosity"], 0.0)
            self.assertAlmostEqual(plugin._curiosity_level, 0.729)

            # A tick with no events still decays the level (decay every tick).
            plugin.on_tick(_flipper_state(events=[]))
            self.assertAlmostEqual(plugin._curiosity_level, 0.6561)
            plugin.on_stop()

    def test_ap_and_client_kinds_feed_curiosity(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            plugin.on_tick(_ap_state(ap_count=1, client_count=0))
            plugin.on_tick(_ap_state(ap_count=2, client_count=0))
            terms = plugin.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["discovery"], 0.3)
            self.assertAlmostEqual(terms["curiosity"], 0.02)  # first new AP kind
            self.assertEqual(terms["flipper"], 0.0)
            plugin.on_tick(_ap_state(ap_count=2, client_count=1))
            terms = plugin.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["discovery"], 0.15)
            self.assertAlmostEqual(terms["curiosity"], 0.02 * 0.9)  # new client kind
            plugin.on_tick(_ap_state(ap_count=3, client_count=2))
            terms = plugin.state["reward_breakdown"]["terms"]
            self.assertEqual(terms["curiosity"], 0.0)  # both kinds already seen
            plugin.on_stop()

    def test_flipper_weights_and_penalty_are_config_driven(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(
                td, reward_flipper_event=4.0, reward_flipper_new_type=1.0,
                reward_curiosity=0.5, curiosity_decay=0.5,
                penalty_idle_with_targets=0.4,
            )
            cur = _full_metrics(
                new_flipper_ids=["a"], new_flipper_types=["x"],
                new_event_kinds=["x"], curiosity_level=0.5,
                targets_present=True,
            )
            terms = plugin._reward_terms(_full_metrics(), cur, "idle")
            self.assertAlmostEqual(terms["flipper"], 5.0)
            self.assertAlmostEqual(terms["curiosity"], 0.25)
            self.assertAlmostEqual(terms["passive"], -0.15 - 0.4)
            # The decay follows the configured curiosity_decay.
            plugin._score_transition(_full_metrics(), cur, "scan", "scan", {})
            self.assertAlmostEqual(plugin._curiosity_level, 0.5)

    def test_flipper_payment_counts_as_a_result_and_resets_repeat_streak(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td)
            quiet = _full_metrics()
            for _ in range(4):
                plugin._score_transition(quiet, quiet, "scan", "scan", {})
            event = _full_metrics(
                new_flipper_ids=["z"], new_flipper_types=["ir"],
                new_event_kinds=["ir"], curiosity_level=1.0,
                targets_present=True,
            )
            _, breakdown = plugin._score_transition(quiet, event, "scan", "scan", {})
            self.assertEqual(breakdown["terms"]["repeat"], 0.0)
            self.assertAlmostEqual(breakdown["terms"]["flipper"], 2.5)
            self.assertAlmostEqual(breakdown["terms"]["curiosity"], 0.02)
            self.assertEqual(plugin._repeat_streak, 0)
            # Streak restarted: four quiet scans are free, the fifth pays.
            paid = []
            for _ in range(5):
                _, bd = plugin._score_transition(quiet, quiet, "scan", "scan", {})
                paid.append(bd["terms"]["repeat"])
            self.assertEqual(paid[:4], [0.0, 0.0, 0.0, 0.0])
            self.assertAlmostEqual(paid[4], -0.15)

    def test_flipper_seen_limit_bounds_state_and_legacy_state_loads(self):
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "a2c_state.json"
            plugin = _make_plugin(td, deterministic=True, flipper_seen_limit=3)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            for count in range(1, 6):
                events = [
                    {"id": f"e{i}", "type": "subghz"}
                    for i in range(max(1, count - 2), count + 1)
                ]
                plugin.on_tick({"flipper_events": events})
            self.assertEqual(plugin._seen_flipper_order, ["e3", "e4", "e5"])
            plugin.on_stop()
            payload = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["version"], A2CBrainPlugin.STATE_VERSION)
            self.assertEqual(payload["seen_flipper"], ["e3", "e4", "e5"])
            self.assertEqual(payload["seen_kinds"], ["subghz"])
            self.assertIn("curiosity_level", payload)
            self.assertLess(payload["curiosity_level"], 1.0)

            legacy_path = Path(td) / "legacy.json"
            legacy_path.write_text(json.dumps({
                "version": 3,
                "actor_weights": [[0.0] * 8 for _ in range(5)],
                "critic_weights": [0.0] * 8,
                "total_steps": 7,
                "seen_cracks": ["a|b"],
            }), encoding="utf-8")
            legacy = _make_plugin(td, state_path=str(legacy_path))
            legacy.on_start(None)
            self.assertEqual(legacy._total_steps, 7)
            self.assertEqual(legacy._seen_flipper, set())
            self.assertEqual(legacy._seen_kinds, set())
            self.assertEqual(legacy._curiosity_level, 1.0)
            self.assertEqual(legacy._seen_cracks, {"a|b"})
            legacy.on_tick(_flipper_state(events=[{"id": "n1", "type": "nfc"}]))
            legacy.on_tick(_flipper_state(events=[
                {"id": "n1", "type": "nfc"}, {"id": "n2", "type": "ir"},
            ]))
            self.assertAlmostEqual(legacy.state["reward_breakdown"]["terms"]["flipper"], 2.5)
            legacy.on_stop()
    def test_flipper_bridge_snapshot_shape_pays_once_per_seq(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)

            def snapshot(events, count, types, battery=88):
                return {
                    "flipper": {
                        "connected": True, "transport": "usb", "battery": battery,
                        "state": "subghz", "events_count": count,
                        "event_types": dict(types), "queue_len": 0,
                    },
                    "flipper_events": [dict(event) for event in events],
                }

            events = [
                {"type": "subghz", "ts": 1.0, "seq": 1, "raw": "LOKI|EVENT|subghz"},
                {"type": "nfc", "ts": 2.0, "seq": 2, "raw": "LOKI|EVENT|nfc"},
            ]
            plugin.on_tick(snapshot(events, 2, {"subghz": 1, "nfc": 1}))
            obs = plugin.state["observation"]
            self.assertIs(obs["flipper_connected"], True)
            self.assertEqual(obs["flipper_battery"], 88)
            self.assertEqual(obs["flipper_events"], 2)   # events_count total
            self.assertEqual(obs["delta_flipper_events"], 2)
            self.assertEqual(obs["flipper_new_types"], 2)
            self.assertIs(obs["targets_present"], True)

            plugin.on_tick(snapshot(events, 2, {"subghz": 1, "nfc": 1}))
            self.assertEqual(plugin.state["reward_breakdown"]["terms"]["flipper"], 0.0)

            # One new subghz event (seq 3): the event list id pays once and the
            # event_types counter (subghz 1 -> 2) does not double-count it.
            events.append({"type": "subghz", "ts": 3.0, "seq": 3})
            plugin.on_tick(snapshot(events, 3, {"subghz": 2, "nfc": 1}))
            terms = plugin.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["flipper"], 2.0)
            self.assertEqual(terms["curiosity"], 0.0)
            obs = plugin.state["observation"]
            self.assertEqual(obs["flipper_events"], 3)
            self.assertEqual(obs["delta_flipper_events"], 1)
            self.assertEqual(obs["flipper_new_types"], 0)

            # Buffer rotated (seq 1 dropped) and a new kind 'ir' lands (seq 4):
            # only seq 4 is new; curiosity pays 0.02 at the decayed level 0.81.
            rotated = events[1:] + [{"type": "ir", "ts": 4.0, "seq": 4}]
            plugin.on_tick(snapshot(rotated, 4, {"subghz": 2, "nfc": 1, "ir": 1}))
            terms = plugin.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["flipper"], 2.5)
            self.assertAlmostEqual(terms["curiosity"], 0.02 * 0.81)
            self.assertEqual(plugin.state["observation"]["flipper_new_types"], 1)
            plugin.on_stop()


class ActionMaskingTests(unittest.TestCase):
    """idle is masked/penalised with targets pending; cooldown with degraded engines."""

    def test_idle_masked_and_penalised_when_targets_present(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td)
            probs = [0.2, 0.2, 0.2, 0.2, 0.2]
            masked_probs, mask, masked = plugin._apply_action_mask(probs, {"targets_present": True})
            idle_idx = plugin.ACTIONS.index("idle")
            self.assertEqual(masked_probs[idle_idx], 0.0)
            self.assertIs(mask["idle"], False)
            self.assertIs(mask["cooldown"], True)
            self.assertEqual(masked, ["idle"])
            self.assertAlmostEqual(sum(masked_probs), 1.0)
            self.assertGreater(masked_probs[0], 0.2)  # renormalised over the rest
            # Nothing pending: no mask at all.
            same, mask2, masked2 = plugin._apply_action_mask(probs, {})
            self.assertEqual(masked2, [])
            self.assertAlmostEqual(same[0], 0.2)
            self.assertIs(mask2["idle"], True)

            # Penalty: the idle penalty plus penalty_idle_with_targets.
            self.assertAlmostEqual(
                plugin._reward_terms(_full_metrics(),
                                     _full_metrics(targets_present=True),
                                     "idle")["passive"],
                -0.20,
            )
            self.assertAlmostEqual(
                plugin._reward_terms(_full_metrics(), _full_metrics(), "idle")["passive"],
                -0.15,
            )
            self.assertAlmostEqual(
                plugin._reward_terms(_full_metrics(),
                                     _full_metrics(targets_present=True),
                                     "cooldown")["passive"],
                0.0,
            )

            # Pick test: forced idle + pending targets -> idle is never chosen.
            picker = _make_plugin(td, deterministic=True)
            _force_action(picker, "idle")
            picker.on_start(None)
            picker.on_tick(_ap_state(ap_count=2))
            self.assertNotEqual(picker.state["current_action"], "idle")
            self.assertEqual(picker.state["masked_actions"], ["idle"])
            self.assertEqual(picker.state["action_probs"]["idle"], 0.0)
            self.assertIs(picker.state["action_mask"]["idle"], False)
            self.assertIs(picker.state["observation"]["targets_present"], True)
            picker.on_tick(_ap_state(ap_count=2))
            self.assertNotEqual(picker.state["current_action"], "idle")
            # idle was masked away, so the passive penalty never lands.
            self.assertEqual(picker.state["reward_breakdown"]["terms"]["passive"], 0.0)
            picker.on_stop()

            # A pending Flipper event is a target too.
            flipper_picker = _make_plugin(td, deterministic=True)
            _force_action(flipper_picker, "idle")
            flipper_picker.on_start(None)
            flipper_picker.on_tick(_flipper_state(events=[{"id": "f1", "type": "subghz"}]))
            self.assertNotEqual(flipper_picker.state["current_action"], "idle")
            self.assertEqual(flipper_picker.state["masked_actions"], ["idle"])
            flipper_picker.on_stop()

    def test_mask_idle_when_targets_false_still_penalises(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True, mask_idle_when_targets=False)
            _force_action(plugin, "idle")
            plugin.on_start(None)
            plugin.on_tick(_ap_state(ap_count=2))
            self.assertEqual(plugin.state["current_action"], "idle")
            self.assertEqual(plugin.state["masked_actions"], [])
            self.assertIs(plugin.state["action_mask"]["idle"], True)
            plugin.on_tick(_ap_state(ap_count=2))
            terms = plugin.state["reward_breakdown"]["terms"]
            # idle 0.15 + idle-with-targets 0.05 + passive streak 0.15
            self.assertAlmostEqual(terms["passive"], -0.35)
            plugin.on_stop()

    def test_cooldown_masked_when_engines_degraded(self):
        with tempfile.TemporaryDirectory() as td:
            degraded = _engine_summary_state(running=2, total=10, degraded=4, error=1)
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "cooldown")
            plugin.on_start(None)
            plugin.on_tick(degraded)
            self.assertNotEqual(plugin.state["current_action"], "cooldown")
            self.assertEqual(plugin.state["masked_actions"], ["cooldown"])
            self.assertEqual(plugin.state["action_probs"]["cooldown"], 0.0)
            self.assertIs(plugin.state["action_mask"]["cooldown"], False)
            self.assertAlmostEqual(plugin.state["observation"]["engine_health"], 0.2)
            plugin.on_stop()

            healthy = _engine_summary_state(running=10, total=10)
            healthy_plugin = _make_plugin(td, deterministic=True)
            _force_action(healthy_plugin, "cooldown")
            healthy_plugin.on_start(None)
            healthy_plugin.on_tick(healthy)
            self.assertEqual(healthy_plugin.state["current_action"], "cooldown")
            self.assertEqual(healthy_plugin.state["masked_actions"], [])
            self.assertAlmostEqual(healthy_plugin.state["observation"]["engine_health"], 1.0)
            healthy_plugin.on_stop()

            off = _make_plugin(td, deterministic=True, mask_cooldown_when_degraded=False)
            _force_action(off, "cooldown")
            off.on_start(None)
            off.on_tick(degraded)
            self.assertEqual(off.state["current_action"], "cooldown")
            self.assertEqual(off.state["masked_actions"], [])
            off.on_stop()

    def test_idle_and_cooldown_mask_together_and_renormalise(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td)
            probs = [0.1, 0.2, 0.3, 0.25, 0.15]
            masked_probs, mask, masked = plugin._apply_action_mask(
                probs, {"targets_present": True, "engines_degraded": True}
            )
            self.assertEqual(set(masked), {"idle", "cooldown"})
            self.assertIs(mask["idle"], False)
            self.assertIs(mask["cooldown"], False)
            self.assertIs(mask["scan"], True)
            self.assertEqual(masked_probs[plugin.ACTIONS.index("idle")], 0.0)
            self.assertEqual(masked_probs[plugin.ACTIONS.index("cooldown")], 0.0)
            self.assertAlmostEqual(sum(masked_probs), 1.0)
            self.assertAlmostEqual(
                masked_probs[plugin.ACTIONS.index("focus_ap")],
                0.3 / (0.1 + 0.2 + 0.3),
            )
            # Even a zero-probability input yields a valid distribution.
            zeros, _, _ = plugin._apply_action_mask([0.0] * 5, {"targets_present": True})
            self.assertAlmostEqual(sum(zeros), 1.0)
            self.assertEqual(zeros[plugin.ACTIONS.index("idle")], 0.0)
            self.assertAlmostEqual(zeros[plugin.ACTIONS.index("scan")], 0.25)

    def test_observation_exposes_engine_health_and_flipper_fields(self):
        with tempfile.TemporaryDirectory() as td:
            shared = {
                "capture_engines": {
                    "summary": {"running": 4, "total": 10, "error": 0, "failed": 0,
                                "degraded": 0},
                    "cracks": [],
                },
                "flipper": {"connected": True, "battery": 64, "event_rate": 1.5},
                "flipper_events": [
                    {"id": "f1", "type": "subghz"}, {"id": "f2", "type": "ir"},
                ],
            }
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            plugin.on_tick(shared)
            obs = plugin.state["observation"]
            self.assertIs(obs["flipper_connected"], True)
            self.assertEqual(obs["flipper_battery"], 64)
            self.assertEqual(obs["flipper_events"], 2)
            self.assertEqual(obs["delta_flipper_events"], 2)
            self.assertEqual(obs["flipper_new_types"], 2)
            self.assertEqual(obs["flipper_event_rate"], 1.5)
            self.assertIs(obs["targets_present"], True)
            self.assertEqual(obs["engine_health"], 0.4)
            self.assertEqual(obs["curiosity"], 1.0)
            self.assertIn("flipper", plugin.state["reward_breakdown"]["terms"])
            self.assertIn("curiosity", plugin.state["reward_breakdown"]["terms"])
            plugin.on_tick(shared)
            obs = plugin.state["observation"]
            self.assertEqual(obs["delta_flipper_events"], 0)
            self.assertEqual(obs["flipper_new_types"], 0)
            self.assertIs(obs["targets_present"], False)
            self.assertAlmostEqual(plugin.state["last_reward"], 0.2)  # 4 running drip
            self.assertIn("flipper", plugin.state["reward_breakdown"]["terms"])
            self.assertIn("curiosity", plugin.state["reward_breakdown"]["terms"])
            self.assertAlmostEqual(
                sum(plugin.state["reward_breakdown"]["terms"].values()),
                plugin.state["reward_breakdown"]["pre_clamp"],
            )
            plugin.on_stop()



def _mk_state(run_dir=None, cracks=None, running=0):
    state = {
        "capture_engines": {
            "summary": {"running": running, "error": 0, "failed": 0},
            "cracks": list(cracks or []),
        }
    }
    if run_dir is not None:
        state["capture_engines"]["run_dir"] = str(run_dir)
    return state


class SteerRewardTermsTests(unittest.TestCase):
    """Mimikatz credentials, Krawl honeypot and tools-up-to-speed terms."""

    def test_mimikatz_credentials_from_cracks_and_potfile_pay_once(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run"
            handshakes = run_dir / "handshakes"
            handshakes.mkdir(parents=True)
            potfile = handshakes / "mimikatz.potfile"
            potfile.write_text("CORP\\admin:hunter2\nloki:secret\n", encoding="utf-8")

            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            # Baseline adopts the credentials already in mimikatz.potfile.
            plugin.on_tick(_mk_state(run_dir))
            self.assertEqual(plugin.state["last_reward"], 0.0)
            self.assertEqual(plugin.state["reward_breakdown"]["reason"], "baseline")
            obs = plugin.state["observation"]
            self.assertEqual(obs["mimikatz_creds"], 2)
            self.assertEqual(obs["delta_mimikatz_creds"], 2)
            plugin.on_tick(_mk_state(run_dir))
            self.assertEqual(plugin.state["last_reward"], 0.0)
            self.assertEqual(plugin.state["reward_breakdown"]["terms"]["mimikatz"], 0.0)

            # Cracks feed: the mimikatz-sourced entry is the same key as the
            # potfile line (no double pay); the hashcat crack pays only the
            # regular cracks term.
            cracks = [
                {"ssid": "CORP\\admin", "passwd": "hunter2",
                 "key": "CORP\\admin|hunter2", "potfile_source": "mimikatz"},
                {"ssid": "home", "passwd": "pw", "key": "home|pw",
                 "potfile_source": "hashcat"},
            ]
            plugin.on_tick(_mk_state(run_dir, cracks))
            terms = plugin.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["cracks"], 6.0)
            self.assertEqual(terms["mimikatz"], 0.0)
            self.assertEqual(plugin.state["observation"]["delta_mimikatz_creds"], 0)

            # A new line in mimikatz.potfile pays reward_mimikatz_cred once.
            potfile.write_text(
                "CORP\\admin:hunter2\nloki:secret\nNEW\\user:pw123\n",
                encoding="utf-8",
            )
            plugin.on_tick(_mk_state(run_dir, cracks))
            terms = plugin.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["mimikatz"], 1.5)
            self.assertEqual(terms["cracks"], 0.0)
            self.assertEqual(plugin.state["observation"]["delta_mimikatz_creds"], 1)
            self.assertAlmostEqual(plugin.state["last_reward"], 1.5)
            plugin.on_stop()

            # Restart: paid mimikatz keys stay paid (persisted seen_mimikatz).
            again = _make_plugin(td, deterministic=True)
            _force_action(again, "scan")
            again.on_start(None)
            self.assertEqual(len(again._seen_mimikatz), 3)
            again.on_tick(_mk_state(run_dir, cracks))
            again.on_tick(_mk_state(run_dir, cracks))
            self.assertEqual(again.state["reward_breakdown"]["terms"]["mimikatz"], 0.0)
            # A fresh mimikatz-source crack after restart pays the bonus again.
            again.on_tick(_mk_state(run_dir, cracks + [
                {"ssid": "Box", "passwd": "pw", "key": "Box|pw",
                 "source": "mimikatz.potfile"},
            ]))
            terms = again.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["mimikatz"], 1.5)
            self.assertAlmostEqual(terms["cracks"], 3.0)
            again.on_stop()

    def test_mimikatz_dedupe_bound_and_potfile_source_detection(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True, mimikatz_seen_limit=2)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            for index in range(1, 4):
                plugin.on_tick(_mk_state(cracks=[{
                    "ssid": f"u{index}", "passwd": "p", "key": f"u{index}|p",
                    "potfile_source": "mimikatz",
                }]))
            self.assertEqual(plugin._seen_mimikatz_order, ["u2|p", "u3|p"])
            self.assertEqual(plugin._seen_mimikatz, {"u2|p", "u3|p"})
            # Detection accepts potfile_source / source filename / potfile path.
            for crack in (
                {"key": "a|b", "potfile_source": "mimikatz"},
                {"key": "a|b", "source": "mimikatz.potfile"},
                {"key": "a|b", "potfile": "/run/handshakes/mimikatz.potfile"},
                {"key": "a|b", "source": "pypykatz.txt"},
            ):
                self.assertTrue(A2CBrainPlugin._is_mimikatz_crack(crack), crack)
            for crack in (
                {"key": "a|b", "source": "hashcat.potfile"},
                {"key": "a|b", "potfile_source": "wpa_sec"},
                {}, None,
            ):
                self.assertFalse(A2CBrainPlugin._is_mimikatz_crack(crack), crack)
            plugin.on_stop()

    def test_krawl_honeypot_term_pays_hits_and_creds_deltas_once(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            plugin.on_tick({"krawl_honeypot": {"hits": 3, "creds": 1}})
            self.assertEqual(plugin.state["last_reward"], 0.0)  # baseline
            self.assertEqual(plugin.state["reward_breakdown"]["terms"]["krawl"], 0.0)
            obs = plugin.state["observation"]
            self.assertEqual((obs["krawl_hits"], obs["krawl_creds"]), (3, 1))
            self.assertEqual((obs["delta_krawl_hits"], obs["delta_krawl_creds"]), (3, 1))

            plugin.on_tick({"krawl_honeypot": {"hits": 3, "creds": 1}})
            self.assertEqual(plugin.state["reward_breakdown"]["terms"]["krawl"], 0.0)
            self.assertEqual(plugin.state["last_reward"], 0.0)

            plugin.on_tick({"krawl_honeypot": {"hits": 5, "creds": 2}})
            terms = plugin.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["krawl"], 0.2 * 2 + 0.5 * 1)
            self.assertAlmostEqual(plugin.state["last_reward"], 0.9)
            obs = plugin.state["observation"]
            self.assertEqual((obs["delta_krawl_hits"], obs["delta_krawl_creds"]), (2, 1))

            # The krawl plugin's own field names work too (shared_state["krawl"]).
            plugin.on_tick({"krawl": {"honeypot_triggers": 6, "credentials_captured": 3}})
            terms = plugin.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["krawl"], 0.2 * 1 + 0.5 * 1)
            self.assertAlmostEqual(plugin.state["last_reward"], 0.7)

            # Missing block carries the counters forward (no double pay).
            plugin.on_tick({})
            self.assertEqual(plugin.state["reward_breakdown"]["terms"]["krawl"], 0.0)
            self.assertEqual(plugin.state["observation"]["krawl_hits"], 6)

            # A counter reset does not pay a negative delta; new hits pay again.
            plugin.on_tick({"krawl_honeypot": {"hits": 1, "creds": 0}})
            self.assertEqual(plugin.state["reward_breakdown"]["terms"]["krawl"], 0.0)
            plugin.on_tick({"krawl_honeypot": {"hits": 2, "creds": 0}})
            self.assertAlmostEqual(plugin.state["reward_breakdown"]["terms"]["krawl"], 0.2)
            plugin.on_stop()

            # Malformed blocks are ignored and the root shared_state fallback works.
            rooted = _make_plugin(td, deterministic=True)
            _force_action(rooted, "scan")
            rooted._shared_state = {"krawl_honeypot": {"hits": 10, "creds": 2}}
            rooted.on_start(None)
            rooted._shared_state = {"krawl_honeypot": {"hits": 10, "creds": 2}}
            rooted.on_tick({})
            self.assertEqual(rooted.state["observation"]["krawl_hits"], 10)
            rooted._shared_state = {"krawl_honeypot": {"hits": 12, "creds": 3}}
            rooted.on_tick({})
            terms = rooted.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["krawl"], 0.2 * 2 + 0.5 * 1)
            for junk in ({"krawl_honeypot": "nope"}, {"krawl": 7}, {"krawl_honeypot": []}):
                rooted.on_tick(junk)
                self.assertGreaterEqual(rooted.state["reward_breakdown"]["terms"]["krawl"], 0.0)
            rooted.on_stop()

    def test_tools_ready_pays_on_crossing_threshold_and_rearms(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td, deterministic=True)
            _force_action(plugin, "scan")
            plugin.on_start(None)
            plugin.on_tick(_capture_state(2))  # baseline: not ready
            self.assertIs(plugin.state["observation"]["tools_ready"], False)
            plugin.on_tick(_capture_state(2))  # steady: still not ready
            self.assertEqual(plugin.state["reward_breakdown"]["terms"]["tools_ready"], 0.0)
            self.assertAlmostEqual(plugin.state["last_reward"], 0.10)

            # 2 -> 3 running: +0.5 engine_up + 0.15 drip + 0.75 tools_ready.
            plugin.on_tick(_capture_state(3))
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(breakdown["terms"]["tools_ready"], 0.75)
            self.assertAlmostEqual(plugin.state["last_reward"], 1.40)
            self.assertIs(plugin.state["observation"]["tools_ready"], True)

            # Keeping >= 3 running pays the term only once.
            plugin.on_tick(_capture_state(4))
            self.assertEqual(plugin.state["reward_breakdown"]["terms"]["tools_ready"], 0.0)
            # Dropping below re-arms it; crossing again pays again.
            plugin.on_tick(_capture_state(1))
            self.assertEqual(plugin.state["reward_breakdown"]["terms"]["tools_ready"], 0.0)
            plugin.on_tick(_capture_state(3))
            self.assertAlmostEqual(
                plugin.state["reward_breakdown"]["terms"]["tools_ready"], 0.75
            )
            plugin.on_stop()

            # A stack that is already ready at boot never "newly reaches" it.
            boot = _make_plugin(td, deterministic=True)
            _force_action(boot, "scan")
            boot.on_start(None)
            boot.on_tick(_capture_state(4))
            boot.on_tick(_capture_state(4))
            self.assertEqual(boot.state["reward_breakdown"]["terms"]["tools_ready"], 0.0)
            boot.on_stop()

            # Threshold and reward are config-driven.
            custom = _make_plugin(
                td, deterministic=True, tools_ready_threshold=1, reward_tools_ready=2.0
            )
            _force_action(custom, "scan")
            custom.on_start(None)
            custom.on_tick(_capture_state(0))
            custom.on_tick(_capture_state(1))
            terms = custom.state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms["tools_ready"], 2.0)
            self.assertAlmostEqual(custom.state["last_reward"], 0.5 + 0.05 + 2.0)
            custom.on_stop()

    def test_tools_ready_counts_as_a_result_for_the_repeat_streak(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td)
            quiet = _full_metrics(running_count=2, tools_ready=False)
            for _ in range(4):
                plugin._score_transition(quiet, quiet, "scan", "scan", {})
            ready = _full_metrics(running_count=3, tools_ready=True)
            _, breakdown = plugin._score_transition(quiet, ready, "scan", "scan", {})
            self.assertEqual(breakdown["terms"]["repeat"], 0.0)
            self.assertAlmostEqual(breakdown["terms"]["tools_ready"], 0.75)
            self.assertEqual(plugin._repeat_streak, 0)


class AdaptiveLearningTests(unittest.TestCase):
    """Faster learning: annealed LR, EMA reward normalization, entropy floor."""

    def test_learning_config_defaults_and_fallbacks(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td)
            self.assertIs(plugin.adaptive_lr, True)
            self.assertAlmostEqual(plugin.lr_decay, 0.999)
            self.assertAlmostEqual(plugin.lr_min_scale, 0.25)
            self.assertIs(plugin.reward_norm, True)
            self.assertAlmostEqual(plugin.reward_norm_alpha, 0.01)
            self.assertAlmostEqual(plugin.reward_norm_floor, 0.05)
            self.assertAlmostEqual(plugin.entropy_decay, 0.9999)
            self.assertAlmostEqual(plugin.entropy_min, 0.002)
            self.assertAlmostEqual(plugin.entropy_beta, 0.01)
            broken = _make_plugin(
                td, lr_decay="x", lr_min_scale=float("nan"), reward_norm_alpha="y",
                reward_norm_floor=-3, entropy_decay="z", entropy_min="q",
            )
            self.assertAlmostEqual(broken.lr_decay, 0.999)
            self.assertAlmostEqual(broken.lr_min_scale, 0.25)
            self.assertAlmostEqual(broken.reward_norm_alpha, 0.01)
            self.assertAlmostEqual(broken.reward_norm_floor, 0.05)
            self.assertAlmostEqual(broken.entropy_decay, 0.9999)
            self.assertAlmostEqual(broken.entropy_min, 0.002)

    def test_effective_learning_scales_lr_and_floors_entropy(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td)
            actor_lr, critic_lr, beta = plugin._effective_learning()
            self.assertAlmostEqual(actor_lr, 0.05)
            self.assertAlmostEqual(critic_lr, 0.10)
            self.assertAlmostEqual(beta, 0.01)
            plugin._lr_scale = 0.5
            actor_lr, critic_lr, beta = plugin._effective_learning()
            self.assertAlmostEqual(actor_lr, 0.025)
            self.assertAlmostEqual(critic_lr, 0.05)
            plugin._entropy_scale = 0.5
            self.assertAlmostEqual(plugin._effective_learning()[2], 0.005)
            plugin._entropy_scale = 0.01
            self.assertAlmostEqual(plugin._effective_learning()[2], 0.002)  # floor
            # adaptive_lr = false leaves the LR scale alone.
            fixed = _make_plugin(td, adaptive_lr=False)
            fixed._lr_scale = 0.5
            self.assertAlmostEqual(fixed._effective_learning()[0], 0.05)
            # A configured entropy_beta of 0 stays 0 (floor never raises it).
            zero = _make_plugin(td, entropy_beta=0.0)
            self.assertEqual(zero._effective_learning()[2], 0.0)

    def test_normalized_reward_tracks_ema_and_can_be_switched_off(self):
        with tempfile.TemporaryDirectory() as td:
            plugin = _make_plugin(td)
            self.assertEqual(plugin._reward_mean, 1.0)
            self.assertAlmostEqual(plugin._normalized_reward(1.0), 1.0)
            self.assertAlmostEqual(plugin._reward_mean, 1.0)
            value = plugin._normalized_reward(3.0)
            self.assertAlmostEqual(plugin._reward_mean, 0.99 * 1.0 + 0.01 * 3.0)
            self.assertAlmostEqual(value, 3.0 / plugin._reward_mean)
            # Floor: a long run of tiny rewards never divides by ~0.
            plugin._reward_mean = 0.0
            tiny = plugin._normalized_reward(0.001)
            self.assertAlmostEqual(tiny, 0.001 / plugin.reward_norm_floor)
            # Switched off: reward passes through and the EMA is untouched.
            off = _make_plugin(td, reward_norm=False)
            self.assertEqual(off._normalized_reward(2.5), 2.5)
            self.assertEqual(off._reward_mean, 1.0)
            custom = _make_plugin(td, reward_norm_alpha=0.5, reward_norm_floor=0.2)
            self.assertAlmostEqual(custom._normalized_reward(2.0), 2.0 / 1.5)
            self.assertAlmostEqual(custom._normalized_reward(2.0), 2.0 / 1.75)

    def test_update_anneals_lr_entropy_and_persists_scales(self):
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "a2c_state.json"
            plugin = _make_plugin(td, learning=True, state_path=str(state_path))
            plugin.on_start(None)
            prev_obs = [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
            probs = [0.2] * 5
            plugin._update_a2c(prev_obs, 0, probs, 0.0, 0.5, 0.0)
            self.assertAlmostEqual(plugin._lr_scale, 0.999)
            self.assertAlmostEqual(plugin._reward_mean, 0.995)
            self.assertAlmostEqual(plugin._entropy_scale, 0.9999)
            self.assertTrue(any(value != 0.0 for value in plugin._critic_weights))
            self.assertTrue(any(
                value != 0.0 for row in plugin._actor_weights for value in row
            ))
            # An advantage spike past the clip anneals the LR a second time.
            plugin._lr_scale = 1.0
            plugin._update_a2c(prev_obs, 0, probs, -100.0, 0.5, 0.0)
            self.assertAlmostEqual(plugin._lr_scale, 0.999 * 0.999)
            # The LR scale never drops below lr_min_scale.
            plugin._lr_scale = 0.25
            plugin._update_a2c(prev_obs, 0, probs, 0.0, 0.5, 0.0)
            self.assertAlmostEqual(plugin._lr_scale, 0.25)
            plugin.on_stop()

            payload = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertIn("lr_scale", payload)
            self.assertIn("reward_mean", payload)
            self.assertIn("entropy_scale", payload)
            self.assertIn("seen_mimikatz", payload)
            reloaded = _make_plugin(td, learning=False, state_path=str(state_path))
            reloaded.on_start(None)
            self.assertAlmostEqual(reloaded._lr_scale, 0.25)
            self.assertAlmostEqual(
                reloaded._reward_mean, round(plugin._reward_mean, 6)
            )
            self.assertAlmostEqual(reloaded._entropy_scale, plugin._entropy_scale)

            # A learning on_tick publishes the scales on state and observation.
            live = _make_plugin(
                td, learning=True, state_path=str(Path(td) / "live_state.json")
            )
            _force_action(live, "scan")
            live.on_start(None)
            live.on_tick(_capture_state(2))
            live.on_tick(_capture_state(2))
            self.assertAlmostEqual(live.state["lr_scale"], 0.999)
            self.assertIn("lr_scale", live.state["observation"])
            self.assertIn("reward_mean", live.state["observation"])
            live.on_stop()

            # Switched off: no annealing and no normalization.
            fixed = _make_plugin(
                td, learning=True, adaptive_lr=False, reward_norm=False,
                state_path=str(Path(td) / "fixed_state.json"),
            )
            fixed.on_start(None)
            fixed._update_a2c(prev_obs, 0, probs, 0.0, 0.5, 0.0)
            self.assertAlmostEqual(fixed._lr_scale, 1.0)
            self.assertEqual(fixed._reward_mean, 1.0)
            fixed.on_stop()


if __name__ == "__main__":
    unittest.main()
