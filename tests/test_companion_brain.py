"""Tests for the A3C companion brain (plugins/companion_brain.py)."""

from __future__ import annotations

import json
import math
import random
import tempfile
import threading
import types
import unittest
from pathlib import Path

import main
from plugins import companion_brain as companion_brain_module
from plugins.companion_brain import (
    ACTOR_NAMES,
    CONTROL_MOVES,
    CompanionBrainPlugin,
    FEATURES,
    MAX_ACTORS,
    MOVES,
    MOVE_INDEX,
    N_FEATURES,
    N_MOVES,
    context_features,
    suggestion_for,
)


def _signal(ts, total, terms=None):
    return {
        "total": total,
        "pre_clamp": total,
        "terms": dict(terms or {}),
        "ts": ts,
    }


def _all_finite(value):
    if value is None or isinstance(value, (bool, str)):
        return True
    if isinstance(value, (int, float)):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_all_finite(item) for item in value)
    if isinstance(value, dict):
        return all(_all_finite(item) for item in value.values())
    return False


class _BrainTestCase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmpdir = self._td.name
        self._previous_active = companion_brain_module._ACTIVE
        self.addCleanup(companion_brain_module.set_active, self._previous_active)

    def _state_path(self, name="companion_brain.json"):
        return str(Path(self.tmpdir) / name)

    def _plugin(self, **overrides):
        cfg = {
            "persist": False,
            "act": False,
            "seed": 1234,
            "state_path": self._state_path(),
        }
        cfg.update(overrides)
        return CompanionBrainPlugin(cfg)


class ModuleContractTests(_BrainTestCase):
    def test_module_exposes_plugin_observe_and_drain(self):
        self.assertIs(CompanionBrainPlugin, companion_brain_module.Plugin)
        self.assertTrue(callable(companion_brain_module.observe))
        self.assertTrue(callable(companion_brain_module.drain))

    def test_moves_and_features_are_well_formed(self):
        self.assertEqual(len(MOVES), N_MOVES)
        self.assertEqual(len(set(MOVES)), N_MOVES)
        self.assertEqual(len(FEATURES), N_FEATURES)
        self.assertEqual(FEATURES[0], "bias")
        for move in ("crack", "feed", "play", "watch"):
            self.assertIn(move, MOVES)

    def test_context_features_normalise_terms(self):
        self.assertEqual(context_features(None), [1.0] + [0.0] * (N_FEATURES - 1))
        self.assertEqual(
            context_features({"cracks": 3.0, "engines_up": 0.5, "engines_running": 0.3,
                              "pet": 0.5, "discovery": 1.2, "metasploit_actions": 0.5,
                              "companion": 0.5}),
            [1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0],
        )
        # Junk, missing keys and huge values clamp instead of raising.
        self.assertEqual(context_features("nope"), [1.0] + [0.0] * (N_FEATURES - 1))
        huge = context_features({"cracks": 999.0, "pet": "bad", "discovery": None})
        self.assertEqual(huge[1], 1.0)
        self.assertEqual(huge[4], 0.0)
        self.assertEqual(huge[5], 0.0)
        self.assertTrue(_all_finite(huge))

    def test_observe_and_drain_are_noops_without_active_plugin(self):
        companion_brain_module.set_active(None)
        self.assertIsNone(companion_brain_module.observe({}, _signal(1.0, 1.0)))
        self.assertIsNone(companion_brain_module.drain({"reward_breakdown": {}}))

    def test_observe_dispatches_to_active_instance(self):
        plugin = self._plugin()
        shared = {}
        result = companion_brain_module.observe(shared, _signal(1.0, 0.25, {"pet": 0.5}))
        self.assertIs(result, plugin.state)
        self.assertEqual(plugin.state["updates"], 1)
        self.assertIn("companion_brain", shared)
        # drain() reads the brain's breakdown through the same instance.
        drained = companion_brain_module.drain({
            "reward_breakdown": {"total": 0.5, "pre_clamp": 0.5, "terms": {"pet": 0.5}}
        })
        self.assertIsNotNone(drained)
        self.assertEqual(plugin.state["updates"], 2)


class SnapshotTests(_BrainTestCase):
    def test_boot_snapshot_shape_matches_consumers(self):
        plugin = self._plugin()
        snap = plugin.state
        for key in ("actors", "value", "advantage", "updates", "lr", "gamma",
                    "epsilon", "best", "top", "probs", "moves", "reward",
                    "acted", "last_act", "updated"):
            self.assertIn(key, snap)
        self.assertEqual(snap["updates"], 0)
        self.assertEqual(snap["lr"], 0.05)
        self.assertEqual(snap["gamma"], 0.97)
        self.assertEqual(snap["epsilon"], 0.2)
        self.assertEqual(snap["moves"], list(MOVES))
        self.assertEqual(snap["acted"], 0)
        self.assertIsNone(snap["last_act"])
        self.assertIn(snap["best"], MOVES)
        self.assertEqual(len(snap["actors"]), 3)
        self.assertEqual(len(snap["probs"]), N_MOVES)
        for index, actor in enumerate(snap["actors"]):
            self.assertEqual(actor["id"], "a%d" % index)
            self.assertIn(actor["name"], ACTOR_NAMES)
            for key in ("weight", "probs", "last_action", "tries", "wins",
                        "bonus", "suggestion", "epsilon"):
                self.assertIn(key, actor)
            self.assertIn(actor["last_action"], MOVES)
            self.assertEqual(actor["tries"], 1)
            self.assertEqual(actor["wins"], 0)
            self.assertEqual(len(actor["probs"]), N_MOVES)
            self.assertAlmostEqual(sum(actor["probs"]), 1.0, places=2)
            self.assertGreater(actor["weight"], 0.0)
            self.assertLessEqual(actor["weight"], 1.0)
            self.assertTrue(actor["suggestion"].strip())
            self.assertLessEqual(len(actor["suggestion"]), 120)

    def test_actor_weight_matches_its_move_probability(self):
        plugin = self._plugin(seed=77)
        for _ in range(10):
            plugin.observe({}, _signal(plugin.state["updates"] + 1.0, 0.3,
                                       {"engines_running": 0.3}))
            for actor in plugin.state["actors"]:
                self.assertEqual(
                    actor["weight"],
                    actor["probs"][MOVE_INDEX[actor["last_action"]]],
                )

    def test_top_is_first_max_weight_actor(self):
        plugin = self._plugin(seed=31)
        for i in range(8):
            plugin.observe({}, _signal(i + 1.0, 0.3 if i else 0.0,
                                       {"engines_running": 0.3}))
            actors = plugin.state["actors"]
            top = None
            for actor in actors:
                if top is None or actor["weight"] > top["weight"]:
                    top = actor
            self.assertEqual(plugin.state["top"], top["id"])

    def test_actor_count_clamped_and_named(self):
        self.assertEqual(self._plugin(actors=0).state["actors"][0]["id"], "a0")
        self.assertEqual(len(self._plugin(actors=0).state["actors"]), 1)
        self.assertEqual(len(self._plugin(actors=99).state["actors"]), MAX_ACTORS)
        three = self._plugin(actors=3)
        self.assertEqual([a["id"] for a in three.state["actors"]], ["a0", "a1", "a2"])
        names = [a["name"] for a in three.state["actors"]]
        self.assertEqual(len(set(names)), 3)
        eight = self._plugin(actors=8)
        self.assertEqual(len({a["name"] for a in eight.state["actors"]}), 8)

    def test_epsilon_spread_across_actors(self):
        # default 3 bots spread 0.5x..1.0x of epsilon
        plugin = self._plugin(epsilon=0.2)
        eps = [actor["epsilon"] for actor in plugin.state["actors"]]
        self.assertEqual(eps, [0.1, 0.15, 0.2])
        four = self._plugin(actors=4, epsilon=0.2)
        self.assertEqual(
            [actor["epsilon"] for actor in four.state["actors"]],
            [0.1, 0.1333, 0.1667, 0.2],
        )
        self.assertLess(eps[0], eps[-1])
        single = self._plugin(actors=1, epsilon=0.2)
        self.assertEqual(single.state["actors"][0]["epsilon"], 0.2)

    def test_snapshot_is_json_safe(self):
        plugin = self._plugin(seed=5)
        plugin.observe({}, _signal(1.0, 3.0, {"cracks": 3.0, "engines_running": 0.3}))
        text = json.dumps(plugin.state)
        self.assertEqual(json.loads(text), plugin.state)
        self.assertTrue(_all_finite(plugin.state))


    def test_summary_names_counter_best_move_and_top_bot(self):
        plugin = self._plugin(actors=3, temperature=0.05)
        plugin.observe({}, _signal(1.0, 0.3, {"engines_running": 0.3}))
        snap = plugin.state
        top = next(a for a in snap["actors"] if a["id"] == snap["top"])
        self.assertEqual(
            snap["summary"],
            "A3C upd %d · best %s · top %s %d%%" % (
                snap["updates"], snap["best"], top["name"],
                int(round(top["weight"] * 100)),
            ),
        )

    def test_summary_feeds_the_tools_tile(self):
        import loki_tiles
        plugin = self._plugin()
        tile = loki_tiles._tile_extra("companion_brain", {"companion_brain": plugin.state})
        self.assertEqual(tile["title"], "COMPANION BRAIN")
        self.assertEqual(tile["lines"][0], plugin.state["summary"])

    def test_snapshot_carries_replay_rollout_and_best_checkpoint_blocks(self):
        plugin = self._plugin()
        snap = plugin.state
        replay = snap["replay"]
        self.assertEqual(set(replay), {
            "enabled", "size", "capacity", "recorded", "replayed",
            "best_reward", "rolling_reward", "restored", "last_batch", "path",
        })
        self.assertTrue(replay["enabled"])
        self.assertEqual(replay["size"], 0)
        self.assertEqual(replay["recorded"], 0)
        self.assertEqual(replay["replayed"], 0)
        self.assertEqual(replay["restored"], 0)
        self.assertIsNone(replay["last_batch"])
        self.assertEqual(snap["rollout"]["window"], 20)
        self.assertEqual(snap["rollout"]["count"], 0)
        self.assertEqual(snap["rollout"]["rewards"], [])
        self.assertFalse(snap["best_checkpoint"]["available"])
        self.assertEqual(snap["best_checkpoint"]["reward"], 0.0)
        self.assertEqual(snap["best_checkpoint"]["restored"], 0)
        json.dumps(plugin.state, allow_nan=False)
        self.assertTrue(_all_finite(plugin.state))

    def test_learning_records_replay_transitions_and_publishes_shared_block(self):
        plugin = self._plugin(seed=5)
        shared = {}
        plugin.observe(shared, _signal(1.0, 0.3, {"engines_running": 0.3}))
        plugin.observe(shared, _signal(2.0, 3.0, {"cracks": 3.0}))
        self.assertEqual(plugin.state["replay"]["recorded"], 2)
        self.assertEqual(plugin.state["replay"]["size"], 2)
        self.assertEqual(shared["experience_replay"], plugin.state["replay"])
        self.assertIs(shared["experience_replay"], plugin.state["replay"])
        self.assertEqual(shared["experience_replay"]["recorded"], 2)
        records = plugin._replay.records
        self.assertEqual(len(records), 2)
        self.assertEqual(records[1]["reward"], 3.0)
        self.assertIn("cracks", records[1]["rare"])
        self.assertIn(records[1]["action"], MOVES)
        self.assertEqual(len(records[1]["context"]), N_FEATURES)


class LearningTests(_BrainTestCase):
    def test_reward_moves_policy_toward_paying_move(self):
        plugin = self._plugin(seed=7)
        plugin.observe({}, _signal(1.0, 0.0))
        stamp = 2.0
        for _ in range(80):
            chosen = plugin.state["actors"][0]["last_action"]
            terms = {"engines_running": 0.3}
            if chosen == "crack":
                reward = 3.0
                terms["cracks"] = 3.0
            else:
                reward = 0.25
            plugin.observe({}, _signal(stamp, reward, terms))
            stamp += 3.0
        snap = plugin.state
        self.assertEqual(snap["updates"], 81)
        self.assertGreater(snap["probs"][MOVE_INDEX["crack"]], 0.6)
        self.assertEqual(snap["best"], "crack")
        self.assertGreater(snap["value"], 5.0)
        self.assertTrue(any(actor["wins"] > 0 for actor in snap["actors"]))

    def test_context_specific_probability_rises_with_cracks_feature(self):
        plugin = self._plugin(seed=7)
        plugin.observe({}, _signal(1.0, 0.0))
        stamp = 2.0
        for _ in range(80):
            chosen = plugin.state["actors"][0]["last_action"]
            terms = {"engines_running": 0.3}
            reward = 0.25
            if chosen == "crack":
                reward = 3.0
                terms["cracks"] = 3.0
            plugin.observe({}, _signal(stamp, reward, terms))
            stamp += 3.0
        hot = context_features({"cracks": 3.0, "engines_running": 0.3})
        cold = context_features({})
        hot_prob = plugin._policy_probs(hot)[MOVE_INDEX["crack"]]
        cold_prob = plugin._policy_probs(cold)[MOVE_INDEX["crack"]]
        self.assertGreater(hot_prob, cold_prob + 0.2)

    def test_critic_learns_steady_reward_and_advantage_decays(self):
        plugin = self._plugin(seed=3)
        plugin.observe({}, _signal(1.0, 0.0))
        self.assertEqual(plugin.state["value"], 0.0)
        early = None
        for i in range(100):
            plugin.observe({}, _signal(2.0 + i, 0.3, {"engines_running": 0.3}))
            if i == 1:
                early = plugin.state["advantage"]
        snap = plugin.state
        self.assertGreater(snap["value"], 2.0)
        self.assertLess(abs(snap["advantage"]), 0.2)
        self.assertLess(abs(snap["delta"]), 0.2)
        self.assertIsNotNone(early)
        self.assertGreater(early, snap["advantage"])
        self.assertEqual(snap["probs"][MOVE_INDEX["crack"]], snap["probs"][MOVE_INDEX["crack"]])

    def test_big_spike_is_clipped_for_learning_but_delta_is_reported(self):
        plugin = self._plugin(seed=5)
        plugin.observe({}, _signal(1.0, 0.0))
        plugin.observe({}, _signal(2.0, 9.0, {"cracks": 3.0}))
        snap = plugin.state
        self.assertEqual(snap["advantage"], 3.0)
        self.assertEqual(snap["delta"], 9.0)
        self.assertEqual(snap["reward"], 9.0)
        for actor in snap["actors"]:
            self.assertEqual(actor["bonus"], 3.0)
            self.assertEqual(actor["wins"], 1)

    def test_negative_reward_pushes_policy_away_from_chosen_moves(self):
        plugin = self._plugin(seed=11, epsilon=0.0, specialty=0.0)
        plugin.observe({}, _signal(1.0, 0.0))
        chosen = [actor["last_action"] for actor in plugin.state["actors"]]
        before = sum(plugin._theta[MOVE_INDEX[move]][0] for move in chosen)
        plugin.observe({}, _signal(2.0, -1.5))
        after = sum(plugin._theta[MOVE_INDEX[move]][0] for move in chosen)
        snap = plugin.state
        self.assertEqual(snap["advantage"], -1.5)
        self.assertEqual(snap["delta"], -1.5)
        self.assertLess(after, before - 0.1)
        for actor in snap["actors"]:
            self.assertEqual(actor["bonus"], -1.5)
            self.assertEqual(actor["wins"], 0)

    def test_wins_and_bonus_track_positive_advantage(self):
        plugin = self._plugin(seed=9)
        plugin.observe({}, _signal(1.0, 0.0))
        plugin.observe({}, _signal(2.0, 2.0))
        for actor in plugin.state["actors"]:
            self.assertEqual(actor["wins"], 1)
            self.assertGreater(actor["bonus"], 0.0)
        plugin.observe({}, _signal(3.0, -2.0))
        for actor in plugin.state["actors"]:
            self.assertEqual(actor["wins"], 1)
            self.assertLess(actor["bonus"], 0.0)

    def test_updates_count_each_new_signal_once(self):
        plugin = self._plugin()
        last = None
        for i in range(1, 6):
            last = _signal(float(i), 0.1)
            plugin.observe({}, last)
            self.assertEqual(plugin.state["updates"], i)
        plugin.observe({}, last)
        plugin.observe({}, last)
        self.assertEqual(plugin.state["updates"], 5)
        plugin.observe({}, _signal(6.0, 0.1))
        self.assertEqual(plugin.state["updates"], 6)

    def test_same_ts_new_signal_is_not_dropped_on_a_coarse_clock(self):
        plugin = self._plugin()
        first = _signal(5.0, 0.3, {"engines_running": 0.3})
        plugin.observe({}, first)
        plugin.observe({}, first)
        self.assertEqual(plugin.state["updates"], 1)
        # Windows time.time() ticks in ~15 ms steps: a second real signal can
        # carry the same rounded ts and still must be learned.
        plugin.observe({}, _signal(5.0, 0.3, {"engines_running": 0.3}))
        self.assertEqual(plugin.state["updates"], 2)

    def test_signal_without_ts_is_deduped_by_identity(self):
        plugin = self._plugin()
        signal = {"total": 0.5, "terms": {}}
        plugin.observe({}, signal)
        plugin.observe({}, signal)
        self.assertEqual(plugin.state["updates"], 1)
        plugin.observe({}, {"total": 0.5, "terms": {}})
        self.assertEqual(plugin.state["updates"], 2)


class SignalPlumbingTests(_BrainTestCase):
    def test_on_tick_reads_frame_reward_signal_once(self):
        plugin = self._plugin()
        shared = {}
        plugin.on_tick(shared)
        self.assertIs(shared["companion_brain"], plugin.state)
        self.assertEqual(plugin.state["updates"], 0)
        shared["reward_signal"] = _signal(10.0, 0.0)
        plugin.on_tick(shared)
        self.assertEqual(plugin.state["updates"], 1)
        plugin.on_tick(shared)
        self.assertEqual(plugin.state["updates"], 1)
        shared["reward_signal"] = _signal(11.0, 0.3, {"engines_running": 0.3})
        plugin.on_tick(shared)
        self.assertEqual(plugin.state["updates"], 2)

    def test_on_tick_falls_back_to_root_reward_signal(self):
        plugin = self._plugin()
        root = {"reward_signal": _signal(20.0, 0.5, {"pet": 0.5})}
        plugin.on_start(types.SimpleNamespace(shared_state=root, ui=None))
        frame = {}
        plugin.on_tick(frame)
        self.assertEqual(plugin.state["updates"], 1)
        plugin.on_tick(frame)
        self.assertEqual(plugin.state["updates"], 1)
        root["reward_signal"] = _signal(21.0, 0.0)
        plugin.on_tick(frame)
        self.assertEqual(plugin.state["updates"], 2)

    def test_on_tick_publishes_companion_brain_snapshot(self):
        plugin = self._plugin()
        shared = {}
        plugin.on_tick(shared)
        self.assertIn("companion_brain", shared)
        snap = shared["companion_brain"]
        self.assertEqual(snap["updates"], 0)
        self.assertEqual(len(snap["actors"]), 3)
        self.assertIs(snap, plugin.state)

    def test_drain_reads_reward_breakdown(self):
        plugin = self._plugin()
        brain_state = {
            "reward_breakdown": {
                "total": 1.5, "pre_clamp": 2.0,
                "terms": {"cracks": 3.0, "engines_running": 0.3},
            }
        }
        snap = plugin.drain(brain_state)
        self.assertIsNotNone(snap)
        self.assertEqual(snap["updates"], 1)
        self.assertEqual(snap["reward"], 1.5)
        nested = {"observation": {"reward_breakdown": {"total": 0.0, "terms": {}}}}
        self.assertIsNotNone(plugin.drain(nested))
        self.assertEqual(plugin.state["updates"], 2)

    def test_drain_handles_missing_breakdown(self):
        plugin = self._plugin()
        self.assertIsNone(plugin.drain({}))
        self.assertIsNone(plugin.drain(None))
        self.assertIsNone(plugin.drain({"reward_breakdown": "bad"}))
        self.assertEqual(plugin.state["updates"], 0)

    def test_junk_signals_never_raise_or_poison_state(self):
        plugin = self._plugin(seed=13)
        junk = [
            None,
            {},
            {"total": float("nan")},
            {"total": "abc", "terms": "bad", "ts": 1.0},
            {"total": float("inf"), "terms": {"cracks": "x"}, "ts": 2.0},
            {"total": 1e9, "ts": 3.0},
            {"total": True, "terms": {"pet": None}, "ts": 4.0},
        ]
        for item in junk:
            result = plugin.observe({}, item)
            self.assertTrue(result is None or isinstance(result, dict))
            self.assertTrue(_all_finite(plugin.state))
            json.dumps(plugin.state)
        self.assertGreaterEqual(plugin.state["updates"], 3)

    def test_threaded_observe_and_on_tick_smoke(self):
        plugin = self._plugin(seed=17)
        shared = {"pet_actions": []}
        errors = []

        def worker():
            try:
                for i in range(60):
                    plugin.observe(shared, _signal(1000.0 + i, 0.3,
                                                   {"engines_running": 0.3}))
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        thread = threading.Thread(target=worker)
        thread.start()
        for _ in range(200):
            plugin.on_tick(shared)
            json.dumps(plugin.state)
        thread.join(10.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(plugin.state["updates"], 60)
        self.assertTrue(_all_finite(plugin.state))


class SuggestionTests(_BrainTestCase):
    def test_suggestion_for_every_move_is_short_and_plain(self):
        for move in MOVES:
            text = suggestion_for(move)
            self.assertIsInstance(text, str)
            self.assertTrue(text.strip())
            self.assertLessEqual(len(text), 120)
            self.assertNotIn("\n", text)
        self.assertEqual(suggestion_for("unknown"), "try the next move")
        self.assertEqual(suggestion_for(None), "try the next move")

    def test_suggestions_reflect_context(self):
        self.assertEqual(suggestion_for("crack", {"delta_cracks": 2}),
                         "bank 2 fresh cracks and chase the next")
        self.assertEqual(suggestion_for("crack", {"delta_cracks": 1, "crack_count": 4}),
                         "bank 1 fresh crack and chase the next")
        self.assertEqual(suggestion_for("crack", {"crack_count": 1}),
                         "potfile holds 1 crack - hunt the next one")
        self.assertEqual(suggestion_for("crack", {"crack_count": 3}),
                         "potfile holds 3 cracks - hunt the next one")
        self.assertEqual(suggestion_for("crack", {}),
                         "check the potfile for the next crack")
        self.assertEqual(suggestion_for("wake", {"running": 6}),
                         "keep 6 engines humming and wake the rest")
        self.assertEqual(suggestion_for("wake", {"running": 1}),
                         "keep 1 engine humming and wake the rest")
        self.assertEqual(suggestion_for("wake", {}), "wake the capture engines")
        self.assertEqual(suggestion_for("feed", {"delta_cracks": "bad"}), "drop Loki a snack")
        self.assertEqual(suggestion_for("play", None), "take a lap and play with Loki")

    def test_observe_uses_a2c_brain_observation_for_suggestions(self):
        plugin = self._plugin(seed=4, epsilon=0.0)
        plugin._theta[MOVE_INDEX["crack"]][0] = 8.0
        shared = {"a2c_brain": {"observation": {
            "delta_cracks": 1, "crack_count": 2, "running_count": 6,
        }}}
        plugin.observe(shared, _signal(1.0, 0.0, {}))
        for actor in plugin.state["actors"]:
            self.assertEqual(actor["last_action"], "crack")
            self.assertEqual(actor["suggestion"], "bank 1 fresh crack and chase the next")
        shared["a2c_brain"] = {"observation": {"delta_cracks": 0, "crack_count": 2}}
        plugin.observe(shared, _signal(2.0, 0.0, {}))
        for actor in plugin.state["actors"]:
            self.assertEqual(actor["last_action"], "crack")
            self.assertEqual(actor["suggestion"], "potfile holds 2 cracks - hunt the next one")
        plugin.observe({}, _signal(3.0, 0.0, {}))
        for actor in plugin.state["actors"]:
            self.assertEqual(actor["last_action"], "crack")
            self.assertEqual(actor["suggestion"], "check the potfile for the next crack")


class ActTests(_BrainTestCase):
    def _forced(self, move, **overrides):
        cfg = {"act": True, "seed": 5, "epsilon": 0.0}
        cfg.update(overrides)
        plugin = self._plugin(**cfg)
        plugin._theta[MOVE_INDEX[move]][0] = 8.0
        plugin._decide(plugin._last_x, None, None)
        plugin.state = plugin._snapshot()
        return plugin

    def test_feed_move_appends_to_pet_actions_queue_with_cooldown(self):
        plugin = self._forced("feed", act_seconds=15.0)
        shared = {"pet_actions": []}
        plugin.observe(shared, _signal(1.0, 0.0))
        self.assertEqual(len(shared["pet_actions"]), 1)
        entry = shared["pet_actions"][0]
        self.assertEqual(entry["action"], "feed")
        self.assertEqual(entry["source"], "companion_brain")
        self.assertIn("ts", entry)
        self.assertEqual(plugin.state["acted"], 1)
        last_act = plugin.state["last_act"]
        self.assertTrue(last_act["ok"])
        self.assertEqual(last_act["via"], "queue")
        self.assertEqual(last_act["action"], "feed")
        self.assertEqual(last_act["actor"], plugin.state["top"])
        top = [a for a in plugin.state["actors"] if a["id"] == last_act["actor"]][0]
        self.assertEqual(last_act["name"], top["name"])
        started = plugin._last_act_ts
        self.assertIsNone(plugin._maybe_act(shared, started + 5.0))
        self.assertEqual(len(shared["pet_actions"]), 1)
        later = plugin._maybe_act(shared, started + 16.0)
        self.assertIsNotNone(later)
        self.assertEqual(len(shared["pet_actions"]), 2)
        plugin.on_tick(shared)
        self.assertEqual(plugin.state["acted"], 2)

    def test_play_move_appends_play_to_queue(self):
        plugin = self._forced("play", act_seconds=0.0)
        shared = {"pet_actions": []}
        plugin.observe(shared, _signal(1.0, 0.0))
        self.assertEqual(shared["pet_actions"][0]["action"], "play")

    def test_pet_action_callable_is_preferred_over_queue(self):
        plugin = self._forced("play")
        calls = []

        def pet_action(action):
            calls.append(action)
            return {"ok": True, "action": action,
                    "message": "Loki chased the laser! +2 XP"}

        shared = {"pet_action": pet_action, "pet_actions": []}
        plugin.observe(shared, _signal(1.0, 0.0))
        self.assertEqual(calls, ["play"])
        self.assertEqual(shared["pet_actions"], [])
        last_act = plugin.state["last_act"]
        self.assertEqual(last_act["via"], "pet_action")
        self.assertTrue(last_act["ok"])
        self.assertEqual(last_act["message"], "Loki chased the laser! +2 XP")
        self.assertEqual(plugin.state["acted"], 1)

    def test_pet_action_refusal_does_not_queue(self):
        plugin = self._forced("feed")
        calls = []

        def pet_action(action):
            calls.append(action)
            return {"ok": False, "reason": "nope"}

        shared = {"pet_action": pet_action, "pet_actions": []}
        plugin.observe(shared, _signal(1.0, 0.0))
        self.assertEqual(calls, ["feed"])
        self.assertEqual(shared["pet_actions"], [])
        self.assertFalse(plugin.state["last_act"]["ok"])
        self.assertEqual(plugin.state["last_act"]["via"], "pet_action")
        self.assertEqual(plugin.state["acted"], 0)

    def test_no_hook_is_safe_and_counts_nothing(self):
        plugin = self._forced("feed")
        shared = {}
        plugin.observe(shared, _signal(1.0, 0.0))
        last_act = plugin.state["last_act"]
        self.assertFalse(last_act["ok"])
        self.assertEqual(last_act["via"], "no_hook")
        self.assertEqual(plugin.state["acted"], 0)

    def test_queue_is_bounded_by_max_queue(self):
        plugin = self._forced("feed", max_queue=2)
        shared = {"pet_actions": [
            {"action": "play", "ts": 0.0, "source": "test"},
            {"action": "play", "ts": 0.0, "source": "test"},
        ]}
        plugin.observe(shared, _signal(1.0, 0.0))
        self.assertEqual(len(shared["pet_actions"]), 2)
        self.assertFalse(plugin.state["last_act"]["ok"])
        self.assertEqual(plugin.state["last_act"]["via"], "queue_full")
        self.assertEqual(plugin.state["acted"], 0)
        shared["pet_actions"].pop()
        plugin._last_act_ts = None
        info = plugin._maybe_act(shared, 100.0)
        self.assertTrue(info["ok"])
        self.assertEqual(len(shared["pet_actions"]), 2)

    def test_non_pet_moves_never_act(self):
        plugin = self._forced("sweep")
        shared = {"pet_actions": []}
        plugin.observe(shared, _signal(1.0, 0.0))
        self.assertEqual(shared["pet_actions"], [])
        self.assertIsNone(plugin.state["last_act"])
        self.assertEqual(plugin.state["acted"], 0)
        for actor in plugin.state["actors"]:
            self.assertEqual(actor["last_action"], "sweep")

    def test_on_tick_acts_without_reward_signal(self):
        plugin = self._forced("feed")
        shared = {"pet_actions": []}
        plugin.on_tick(shared)
        self.assertEqual(len(shared["pet_actions"]), 1)
        self.assertEqual(shared["pet_actions"][0]["action"], "feed")
        self.assertEqual(shared["companion_brain"]["acted"], 1)
        plugin.on_tick(shared)
        self.assertEqual(len(shared["pet_actions"]), 1)

    def test_control_moves_map_to_real_control_ids(self):
        self.assertEqual(CONTROL_MOVES, {
            "crack": "crack", "sweep": "scan", "wake": "fix", "strike": "msf",
        })
        for target in CONTROL_MOVES.values():
            self.assertIn(target, ("scan", "msf", "fix", "crack"))
        self.assertNotIn("feed", CONTROL_MOVES)
        self.assertNotIn("play", CONTROL_MOVES)
        self.assertNotIn("krawl", CONTROL_MOVES)
        self.assertNotIn("watch", CONTROL_MOVES)

    def test_control_move_dispatches_through_control_action(self):
        plugin = self._forced("sweep", act_seconds=15.0)
        calls = []

        def control_action(action_id, source="api"):
            calls.append((action_id, source))
            return {"ok": True, "id": action_id, "label": "Scan",
                    "message": "scan: 5/14 engines", "ts": 1.0, "source": source}

        shared = {"control_action": control_action}
        plugin.observe(shared, _signal(1.0, 0.0))
        self.assertEqual(calls, [("scan", "companion")])
        last_act = plugin.state["last_act"]
        self.assertTrue(last_act["ok"])
        self.assertEqual(last_act["via"], "control_action")
        self.assertEqual(last_act["action"], "scan")
        self.assertEqual(last_act["move"], "sweep")
        self.assertEqual(last_act["message"], "scan: 5/14 engines")
        self.assertEqual(last_act["label"], "Scan")
        self.assertEqual(last_act["actor"], plugin.state["top"])
        self.assertEqual(plugin.state["acted"], 1)
        started = plugin._last_act_ts
        self.assertIsNone(plugin._maybe_act(shared, started + 5.0))
        self.assertEqual(len(calls), 1)
        self.assertIsNotNone(plugin._maybe_act(shared, started + 16.0))
        self.assertEqual(len(calls), 2)

    def test_control_moves_all_reach_the_control_hook(self):
        for move, target in (("crack", "crack"), ("wake", "fix"), ("strike", "msf")):
            plugin = self._forced(move)
            calls = []

            def control_action(action_id, source="api"):
                calls.append((action_id, source))
                return {"ok": True, "id": action_id, "label": action_id.upper(),
                        "message": action_id + " ok", "ts": 1.0, "source": source}

            shared = {"control_action": control_action}
            plugin.observe(shared, _signal(1.0, 0.0))
            self.assertEqual(calls, [(target, "companion")], move)
            self.assertEqual(plugin.state["last_act"]["action"], target)
            self.assertEqual(plugin.state["last_act"]["move"], move)

    def test_control_move_without_control_hook_does_nothing(self):
        plugin = self._forced("sweep")
        shared = {"pet_actions": []}
        plugin.observe(shared, _signal(1.0, 0.0))
        self.assertIsNone(plugin.state["last_act"])
        self.assertEqual(plugin.state["acted"], 0)
        self.assertEqual(shared["pet_actions"], [])
        self.assertIsNone(plugin._maybe_act(shared, 1000.0))

    def test_control_action_refusal_and_exception_are_safe(self):
        plugin = self._forced("crack")
        shared = {"control_action": lambda action_id, source="api": {
            "ok": False, "id": action_id, "message": "crack: no handshake yet",
            "ts": 1.0, "source": source,
        }}
        plugin.observe(shared, _signal(1.0, 0.0))
        self.assertFalse(plugin.state["last_act"]["ok"])
        self.assertEqual(plugin.state["last_act"]["via"], "control_action")
        self.assertEqual(plugin.state["last_act"]["message"], "crack: no handshake yet")
        self.assertEqual(plugin.state["acted"], 0)

        def boom(action_id, source="api"):
            raise RuntimeError("control plane down")

        plugin._last_act_ts = None
        shared["control_action"] = boom
        plugin.observe(shared, _signal(2.0, 0.0))
        self.assertFalse(plugin.state["last_act"]["ok"])
        self.assertEqual(plugin.state["last_act"]["via"], "control_action")
        self.assertEqual(plugin.state["acted"], 0)

    def test_control_action_without_source_kwarg_still_works(self):
        plugin = self._forced("strike")
        calls = []

        def control_action(action_id):
            calls.append(action_id)
            return {"ok": True, "id": action_id, "message": "queued"}

        plugin.observe({"control_action": control_action}, _signal(1.0, 0.0))
        self.assertEqual(calls, ["msf"])
        self.assertEqual(plugin.state["last_act"]["action"], "msf")
        self.assertEqual(plugin.state["acted"], 1)

    def test_feed_and_play_still_use_pet_even_with_control_hook(self):
        plugin = self._forced("feed")
        calls = []

        def control_action(action_id, source="api"):
            calls.append(action_id)
            return {"ok": True, "id": action_id}

        shared = {"control_action": control_action, "pet_actions": []}
        plugin.observe(shared, _signal(1.0, 0.0))
        self.assertEqual(calls, [])
        self.assertEqual(shared["pet_actions"][0]["action"], "feed")
        self.assertEqual(plugin.state["last_act"]["via"], "queue")

    def test_act_disabled_never_dispatches(self):
        plugin = self._forced("feed", act=False)
        shared = {"pet_actions": []}
        plugin.observe(shared, _signal(1.0, 0.0))
        self.assertEqual(shared["pet_actions"], [])
        self.assertIsNone(plugin.state["last_act"])
        self.assertIsNone(plugin._maybe_act(shared, 500.0))
        self.assertEqual(plugin.state["acted"], 0)


class PersistenceTests(_BrainTestCase):
    def test_state_roundtrip_restores_policy_critic_and_counters(self):
        path = self._state_path()
        cfg = {"persist": True, "act": False, "seed": 21, "state_path": path,
               "save_every": 1000}
        first = CompanionBrainPlugin(cfg)
        first.observe({}, _signal(1.0, 0.0))
        for i in range(15):
            first.observe({}, _signal(2.0 + i, 0.3, {"engines_running": 0.3}))
        first.on_stop()
        self.assertTrue(Path(path).is_file())
        second = CompanionBrainPlugin(cfg)
        self.assertTrue(second._loaded)
        self.assertEqual(second.state["updates"], 16)
        self.assertEqual(second.state["best"], first.state["best"])
        for row_a, row_b in zip(first._theta, second._theta):
            for value_a, value_b in zip(row_a, row_b):
                self.assertAlmostEqual(value_a, value_b, places=5)
        for value_a, value_b in zip(first._critic, second._critic):
            self.assertAlmostEqual(value_a, value_b, places=5)
        for left, right in zip(first.state["actors"], second.state["actors"]):
            self.assertEqual(left["wins"], right["wins"])
            self.assertEqual(left["bonus"], right["bonus"])
        warm = context_features({"engines_running": 0.3})
        for a, b in zip(first._policy_probs(warm), second._policy_probs(warm)):
            self.assertAlmostEqual(a, b, places=6)

    def test_save_every_writes_during_updates_and_on_stop(self):
        path = self._state_path()
        plugin = CompanionBrainPlugin({
            "persist": True, "act": False, "seed": 2, "state_path": path,
            "save_every": 5,
        })
        for i in range(1, 6):
            self.assertFalse(Path(path).exists())
            plugin.observe({}, _signal(float(i), 0.3, {"engines_running": 0.3}))
        self.assertTrue(Path(path).is_file())
        saved = json.loads(Path(path).read_text(encoding="utf-8"))
        self.assertEqual(saved["updates"], 5)
        for i in range(6, 8):
            plugin.observe({}, _signal(float(i), 0.3, {"engines_running": 0.3}))
        saved = json.loads(Path(path).read_text(encoding="utf-8"))
        self.assertEqual(saved["updates"], 5)
        plugin.on_stop()
        saved = json.loads(Path(path).read_text(encoding="utf-8"))
        self.assertEqual(saved["updates"], 7)

    def test_corrupt_state_file_is_ignored(self):
        path = Path(self._state_path())
        for payload in ("not json{{{", "[]", "null", "{\"version\": 99}"):
            path.write_text(payload, encoding="utf-8")
            plugin = CompanionBrainPlugin({
                "persist": True, "act": False, "seed": 2, "state_path": str(path),
            })
            self.assertFalse(plugin._loaded)
            self.assertEqual(plugin.state["updates"], 0)

    def test_mismatched_state_shape_is_ignored(self):
        path = Path(self._state_path())
        bad_shapes = [
            {"version": 1, "moves": ["crack"], "features": N_FEATURES,
             "theta": [[0.0] * N_FEATURES] * N_MOVES, "critic": [0.0] * N_FEATURES},
            {"version": 1, "moves": list(MOVES), "features": 2,
             "theta": [[0.0] * N_FEATURES] * N_MOVES, "critic": [0.0] * N_FEATURES},
            {"version": 1, "moves": list(MOVES), "features": N_FEATURES,
             "theta": [[0.0] * 2] * N_MOVES, "critic": [0.0] * N_FEATURES},
            {"version": 1, "moves": list(MOVES), "features": N_FEATURES,
             "theta": [[0.0] * N_FEATURES] * N_MOVES, "critic": "bad"},
        ]
        for payload in bad_shapes:
            path.write_text(json.dumps(payload), encoding="utf-8")
            plugin = CompanionBrainPlugin({
                "persist": True, "act": False, "seed": 2, "state_path": str(path),
            })
            self.assertFalse(plugin._loaded, payload)
            self.assertEqual(plugin.state["updates"], 0)

    def test_valid_state_file_with_odd_numbers_is_clamped(self):
        path = Path(self._state_path())
        theta = [[0.0] * N_FEATURES for _ in range(N_MOVES)]
        theta[0][0] = 1e9
        theta[1][0] = "bad"
        payload = {
            "version": 1, "moves": list(MOVES), "features": N_FEATURES,
            "theta": theta, "critic": [1e9] * N_FEATURES, "updates": 12,
            "acted": -5, "move_stats": {"crack": {"n": 3, "adv": 1.5, "wins": 2}},
            "actors": [{"tries": 4, "wins": 2, "bonus": 0.5}],
        }
        path.write_text(json.dumps(payload), encoding="utf-8")
        plugin = CompanionBrainPlugin({
            "persist": True, "act": False, "seed": 2, "state_path": str(path),
        })
        self.assertTrue(plugin._loaded)
        self.assertEqual(plugin.state["updates"], 12)
        self.assertEqual(plugin.state["acted"], 0)
        self.assertEqual(plugin._theta[0][0], plugin.weight_limit)
        self.assertEqual(plugin._theta[1][0], 0.0)
        self.assertEqual(plugin._critic[0], plugin.critic_limit)
        self.assertTrue(_all_finite(plugin.state))
        self.assertEqual(plugin.state["actors"][0]["wins"], 2)
        self.assertEqual(plugin.state["actors"][0]["bonus"], 0.5)

    def test_persist_false_never_writes(self):
        path = self._state_path("never.json")
        plugin = CompanionBrainPlugin({
            "persist": False, "act": False, "seed": 2, "state_path": path,
            "save_every": 1,
        })
        plugin.observe({}, _signal(1.0, 0.3, {"engines_running": 0.3}))
        plugin.on_stop()
        self.assertFalse(Path(path).exists())

    def test_no_temp_files_left_behind(self):
        path = self._state_path()
        plugin = CompanionBrainPlugin({
            "persist": True, "act": False, "seed": 2, "state_path": path,
            "save_every": 1,
        })
        plugin.observe({}, _signal(1.0, 0.3, {"engines_running": 0.3}))
        plugin.observe({}, _signal(2.0, 0.3, {"engines_running": 0.3}))
        plugin.on_stop()
        leftovers = list(Path(self.tmpdir).glob(".companion_brain_*"))
        self.assertEqual(leftovers, [])
        self.assertTrue(Path(path).is_file())


class DisabledAndLoaderTests(_BrainTestCase):
    def test_disabled_plugin_is_inert(self):
        companion_brain_module.set_active(None)
        plugin = CompanionBrainPlugin({
            "enabled": False, "persist": False, "state_path": self._state_path(),
            "act": True, "seed": 2,
        })
        self.assertIsNone(companion_brain_module._ACTIVE)
        plugin.on_start(types.SimpleNamespace(shared_state={}, ui=None))
        shared = {"pet_actions": []}
        self.assertIsNone(plugin.observe(shared, _signal(1.0, 1.0)))
        plugin.on_tick(shared)
        self.assertEqual(plugin.state["updates"], 0)
        self.assertNotIn("companion_brain", shared)
        self.assertEqual(shared["pet_actions"], [])
        self.assertIsNone(companion_brain_module.observe(shared, _signal(2.0, 1.0)))

    def test_instantiate_plugins_skips_disabled_companion_brain(self):
        config = {"plugins": {"companion_brain": {"enabled": False}}}
        instances = main.instantiate_plugins(
            {"companion_brain": companion_brain_module}, config
        )
        self.assertEqual(instances, {})

    def test_instantiate_plugins_passes_companion_brain_table(self):
        config = {"plugins": {"companion_brain": {
            "enabled": True, "lr": 0.25, "gamma": 0.8, "actors": 2,
            "epsilon": 0.4, "reward_scale": 2.0, "persist": False,
            "act": False, "state_path": self._state_path(), "seed": 6,
        }}}
        instances = main.instantiate_plugins(
            {"companion_brain": companion_brain_module}, config
        )
        plugin = instances["companion_brain"]
        self.assertIsInstance(plugin, CompanionBrainPlugin)
        self.assertEqual(plugin.lr, 0.25)
        self.assertEqual(plugin.gamma, 0.8)
        self.assertEqual(plugin.actor_count, 2)
        self.assertEqual(plugin.epsilon, 0.4)
        self.assertEqual(plugin.reward_scale, 2.0)
        self.assertEqual(len(plugin.state["actors"]), 2)
        self.assertEqual(plugin.state["lr"], 0.25)

    def test_default_config_matches_config_toml_defaults(self):
        plugin = CompanionBrainPlugin({"state_path": self._state_path()})
        self.assertEqual(plugin.lr, 0.05)
        self.assertEqual(plugin.gamma, 0.97)
        self.assertEqual(plugin.actor_count, 3)
        self.assertEqual(plugin.epsilon, 0.2)
        self.assertEqual(plugin.reward_scale, 1.0)
        self.assertTrue(plugin.act)
        self.assertTrue(plugin.persist)
        self.assertTrue(plugin.state_path.endswith("companion_brain.json"))

    def test_discover_plugins_finds_companion_brain(self):
        import sys
        previous = sys.modules.get("plugins.companion_brain")
        modules = main.discover_plugins()
        if previous is None:
            self.addCleanup(sys.modules.pop, "plugins.companion_brain", None)
        else:
            self.addCleanup(sys.modules.__setitem__, "plugins.companion_brain", previous)
        self.assertIn("companion_brain", modules)
        self.assertTrue(hasattr(modules["companion_brain"], "Plugin"))
        self.assertTrue(callable(getattr(modules["companion_brain"], "observe", None)))


class PluginIntegrationTests(_BrainTestCase):
    """The real plugins wired the way main.py wires them (no stubs).

    a2c_brain publishes reward_signal and calls companion_brain.observe();
    companions reads shared_state["companion_brain"] for its brain block;
    loki_controls and pet_actions publish the real control_action /
    pet_action hooks the top-weight bot's moves fire through.
    """

    ORDER = ("loki_controls", "pet_actions", "companions", "companion_brain", "a2c_brain")
    _seq = 0

    def _stack(self, order=None):
        import importlib
        import plugins.a2c_brain as a2c_brain_module
        import plugins.companions as companions_module
        import plugins.loki_controls as loki_controls_module
        import plugins.pet_actions as pet_actions_module

        PluginIntegrationTests._seq += 1
        ai_state = self._state_path("a2c_brain_%d.json" % PluginIntegrationTests._seq)
        # tests/test_companions.py calls main.discover_plugins(), which swaps
        # sys.modules["plugins.companion_brain"] for a fresh module object.
        # The A2C brain imports that sys.modules module, and the learner's
        # module globals hold the _ACTIVE hook, so instantiate from there.
        learner_module = importlib.import_module("plugins.companion_brain")
        modules = {
            "a2c_brain": a2c_brain_module,
            "companion_brain": learner_module,
            "companions": companions_module,
            "loki_controls": loki_controls_module,
            "pet_actions": pet_actions_module,
        }
        config = {"plugins": {
            "a2c_brain": {
                "enabled": True, "learning": True, "deterministic": True,
                "decision_interval": 0.0,
                "state_path": ai_state,
                "companion_brain": {"enabled": True},
            },
            "companion_brain": {
                "enabled": True, "persist": False, "act": True,
                "act_seconds": 0.0, "seed": 4242, "actors": 3,
            },
            "companions": {"enabled": True, "persist": False},
            "loki_controls": {"enabled": True, "api": False},
            "pet_actions": {"enabled": True, "persist": False},
        }}
        ordered = {name: modules[name] for name in (order or self.ORDER)}
        return main.instantiate_plugins(ordered, config)

    def _start(self, plugins):
        shared = {}
        ctx = types.SimpleNamespace(config={}, shared_state=shared, ui=None)
        for name, plugin in plugins.items():
            main.safe_call("on_start", name, plugin, ctx)
        return shared

    def _frames(self, plugins, shared, count, cracks=(), extra=None):
        """Run the main.py frame loop: plugin states -> on_tick -> swap."""
        pending = shared.get("pet_actions")
        if not isinstance(pending, list):
            pending = []
        for _ in range(count):
            frame = {
                "system": {"ip": "10.0.0.42"},
                "plugins": [{"name": name, "status": "active"} for name in plugins],
                "capture_engines": {
                    "summary": {"running": 6, "total": 15, "degraded": 0},
                    "cracks": list(cracks),
                },
                "pet_actions": pending,
            }
            if isinstance(extra, dict):
                frame.update(extra)
            for name, plugin in plugins.items():
                state = getattr(plugin, "state", None)
                if state is not None:
                    frame[name] = state
            for name, plugin in plugins.items():
                main.safe_call("on_tick", name, plugin, frame)
            if isinstance(frame.get("pet_actions"), list):
                pending = frame["pet_actions"]
            shared.update(frame)
            for stale in [key for key in shared if key not in frame]:
                del shared[stale]
        return frame

    def test_full_stack_learns_once_per_a2c_brain_tick_in_both_orders(self):
        orders = (self.ORDER, tuple(reversed(self.ORDER)))
        for order in orders:
            with self.subTest(first=order[0]):
                plugins = self._stack(order)
                shared = self._start(plugins)
                self._frames(plugins, shared, 4)
                brain = plugins["a2c_brain"]
                learner = plugins["companion_brain"]
                self.assertEqual(brain._companion_brain_hook, "observe")
                self.assertGreaterEqual(brain.state["steps"], 4)
                self.assertEqual(learner.state["updates"], brain.state["steps"])
                self.assertIn("engines_running", shared["reward_signal"]["terms"])
                self.assertIs(shared["companion_brain"], learner.state)
                actor_ids = [a["id"] for a in learner.state["actors"]]
                self.assertIn(learner.state["top"], actor_ids)
                comp = shared["companion"]
                self.assertIsInstance(comp.get("brain"), dict)
                self.assertIn(comp["brain"]["actor"], actor_ids)
                self.assertIn(comp["brain"]["best"], MOVES)
                self.assertGreaterEqual(comp["brain"]["updates"], 1)
                for name in order:
                    main.safe_call("on_stop", name, plugins[name])

    def test_full_stack_publishes_experience_replay_without_changing_updates(self):
        plugins = self._stack()
        shared = self._start(plugins)
        self._frames(plugins, shared, 5)
        learner = plugins["companion_brain"]
        brain = plugins["a2c_brain"]
        block = shared["experience_replay"]
        self.assertEqual(set(block), {
            "enabled", "size", "capacity", "recorded", "replayed",
            "best_reward", "rolling_reward", "restored", "last_batch", "path",
        })
        self.assertTrue(block["enabled"])
        self.assertEqual(learner.state["updates"], brain.state["steps"])
        self.assertEqual(block["recorded"], learner.state["updates"])
        self.assertEqual(block["size"], learner.state["updates"])
        self.assertEqual(block["replayed"], 0)
        self.assertEqual(block["restored"], 0)
        self.assertIs(block, learner.state["replay"])
        self.assertIn("rollout", learner.state)
        self.assertIn("best_checkpoint", learner.state)
        self.assertEqual(len(learner.state["replay"]["path"]) > 0, True)
        json.dumps(learner.state, allow_nan=False)
        for name in plugins:
            main.safe_call("on_stop", name, plugins[name])

    def test_full_stack_real_a2c_brain_rare_terms_drive_replay_priorities(self):
        import plugins.a2c_brain as a2c_brain_module
        plugins = self._stack()
        shared = self._start(plugins)
        self._frames(plugins, shared, 2)
        learner = plugins["companion_brain"]
        brain = plugins["a2c_brain"]
        routine_signal = shared["reward_signal"]
        routine = dict(learner._replay.records[-1])
        self.assertEqual(routine["rare"], [])
        self.assertLess(routine["priority"], 5.0)
        self.assertEqual(
            routine["reward"], round(routine_signal["total"] * learner.reward_scale, 6)
        )

        crack = {"ssid": "CorpNet", "passwd": "hunter2", "key": "CorpNet|hunter2",
                 "potfile_source": "mimikatz", "rssi": -52}
        extra = {
            "flipper": {"connected": True, "events_count": 1,
                        "event_types": {"rfid": 1}},
            "flipper_events": [{"type": "rfid", "seq": 1, "ts": 100.0}],
            "krawl_honeypot": {"hits": 3, "creds": 1},
            "capture_engines": {
                "summary": {"running": 6, "total": 15, "degraded": 0},
                "cracks": [crack],
            },
        }
        self._frames(plugins, shared, 1, extra=extra)
        signal = shared["reward_signal"]
        terms = signal["terms"]
        self.assertLessEqual(set(terms), set(a2c_brain_module.A2CBrainPlugin.REWARD_TERMS))
        self.assertEqual(terms["cracks"], 3.0)
        self.assertGreaterEqual(terms["flipper"], 2.0)
        self.assertGreaterEqual(terms["mimikatz"], 1.5)
        self.assertGreater(terms["krawl"], 0.0)
        self.assertGreater(terms["curiosity"], 0.0)
        self.assertGreater(signal["total"], 5.0)

        record = learner._replay.records[-1]
        self.assertEqual(record["reward"], round(signal["total"] * learner.reward_scale, 6))
        self.assertEqual(
            record["terms"], {str(k)[:48]: round(float(v), 6) for k, v in terms.items()}
        )
        for name in ("cracks", "flipper", "mimikatz", "reward"):
            self.assertIn(name, record["rare"])
        self.assertNotIn("curiosity", record["rare"])
        self.assertNotIn("krawl", record["rare"])
        self.assertGreater(record["priority"], routine["priority"] * 10.0)
        self.assertEqual(learner.state["updates"], brain.state["steps"])

        rng = random.Random(5)
        picks = [learner._replay.sample(1, rng)[0]["id"] for _ in range(100)]
        self.assertGreater(picks.count(record["id"]), 60)
        self.assertEqual(shared["experience_replay"]["size"], learner.state["replay"]["size"])
        json.dumps(learner.state, allow_nan=False)
        for name in plugins:
            main.safe_call("on_stop", name, plugins[name])

    def test_full_stack_top_bot_fires_real_control_and_pet_hooks(self):
        plugins = self._stack()
        shared = self._start(plugins)
        self._frames(plugins, shared, 3)
        learner = plugins["companion_brain"]
        for actor in learner._actors:
            actor["eps"] = 0.0
        learner.temperature = 0.05

        def force(move):
            learner._theta = [[0.0] * N_FEATURES for _ in range(N_MOVES)]
            learner._theta[MOVE_INDEX[move]][0] = 3.0

        force("sweep")
        self._frames(plugins, shared, 2)
        act = learner.state["last_act"]
        self.assertIsInstance(act, dict)
        self.assertEqual(act["move"], "sweep")
        self.assertEqual(act["action"], "scan")
        self.assertEqual(act["via"], "control_action")
        self.assertTrue(act["ok"])
        live = shared["loki_controls"]["live"]
        self.assertEqual(live["last_event"]["source"], "companion")
        self.assertEqual(live["last_event"]["action"], "scan")
        self.assertGreaterEqual(learner.state["acted"], 1)

        force("feed")
        self._frames(plugins, shared, 2)
        act = learner.state["last_act"]
        self.assertEqual(act["move"], "feed")
        self.assertEqual(act["action"], "feed")
        self.assertEqual(act["via"], "pet_action")
        self.assertTrue(act["ok"])
        self.assertGreaterEqual(shared["pet"]["fed"], 1)
        for name in plugins:
            main.safe_call("on_stop", name, plugins[name])


if __name__ == "__main__":
    unittest.main()
