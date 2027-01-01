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
from plugins.ai_brain import A2CBrainPlugin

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
        brain = data["plugins"]["ai_brain"]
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
            self.assertEqual(shared["ai_brain"], state)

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
            ui.shared_state["ai_brain"] = plugin.state
            brain = ui._status_snapshot()["ai_brain"]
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
            # because pet_actions runs after ai_brain in the same frame.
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

            # One failed engine comes up: running 2 -> 3.
            # +0.5 engine_up + 3 * 0.05 = 0.65.
            plugin.on_tick(_live_pi_state(running=3))
            breakdown = plugin.state["reward_breakdown"]
            self.assertAlmostEqual(plugin.state["last_reward"], 0.65, places=4)
            self.assertAlmostEqual(breakdown["terms"]["engines_up"], 0.5)
            self.assertAlmostEqual(breakdown["terms"]["engines_running"], 0.15)
            self.assertAlmostEqual(breakdown["terms"]["errors"], 0.0)

            # A crack lands in the capture_engines cracks list: 3.0 + 0.15.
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
            # Frame dict has no "companion" (companions ticks after ai_brain):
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
        brain = data["plugins"]["ai_brain"]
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
            self.assertAlmostEqual(signal2["total"], 0.65, places=6)
            self.assertAlmostEqual(signal2["pre_clamp"], 0.65, places=6)
            self.assertAlmostEqual(signal2["terms"]["engines_up"], 0.5)
            self.assertAlmostEqual(signal2["terms"]["engines_running"], 0.15)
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
            brain = data["plugins"]["ai_brain"]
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


if __name__ == "__main__":
    unittest.main()
