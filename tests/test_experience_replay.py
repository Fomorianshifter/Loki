"""Tests for experience replay, prioritized sampling and best-brain checkpoints."""

from __future__ import annotations

import json
import math
import os
import random
import sys
import tempfile
import tomllib
import types
import unittest
from pathlib import Path
from unittest import mock

from plugins import companion_brain as companion_brain_module
from plugins import experience_replay as er
from plugins.companion_brain import (
    CompanionBrainPlugin,
    MOVES,
    N_FEATURES,
    REPLAY_DEFAULTS,
)

REPLAY_BLOCK_KEYS = {
    "enabled", "size", "capacity", "recorded", "replayed", "best_reward",
    "rolling_reward", "restored", "last_batch", "path",
}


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


class _ReplayTestCase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmpdir = self._td.name
        self._previous_active = companion_brain_module._ACTIVE
        self.addCleanup(companion_brain_module.set_active, self._previous_active)

    def _replay_file(self, name="experience_replay.jsonl"):
        return str(Path(self.tmpdir) / name)

    def _state_file(self, name="companion_brain.json"):
        return str(Path(self.tmpdir) / name)

    def _plugin(self, **overrides):
        cfg = {
            "persist": True,
            "act": False,
            "seed": 7,
            "replay_interval": 0.0,
            "replay_enabled": False,
            "state_path": self._state_file(),
            "replay_path": self._replay_file(),
            "save_every": 1000,
        }
        cfg.update(overrides)
        plugin = CompanionBrainPlugin(cfg)
        return plugin

    def _replay_plugin(self, **overrides):
        cfg = {
            "persist": True,
            "act": False,
            "seed": 7,
            "replay_interval": 0.0,
            "replay_enabled": True,
            "state_path": self._state_file(),
            "replay_path": self._replay_file(),
            "save_every": 1000,
        }
        cfg.update(overrides)
        return CompanionBrainPlugin(cfg)


class ModuleContractTests(unittest.TestCase):
    def test_public_callables_cover_record_replay_checkpoint(self):
        for name in ("record_transition", "sample_batch", "replay_batch",
                     "save_checkpoint", "load_checkpoint", "best_checkpoint",
                     "compute_priority", "rare_terms", "normalize_drop_pct"):
            self.assertTrue(callable(getattr(er, name, None)), name)
        self.assertTrue(callable(er.ExperienceReplay))
        self.assertTrue(callable(er.BestBrainCheckpoint))

    def test_default_paths_are_xdg_aware_and_outside_the_repo(self):
        path = er.default_replay_path()
        self.assertEqual(Path(path).name, "experience_replay.jsonl")
        self.assertEqual(Path(path).parent.name, "loki")
        best, prev = er.default_checkpoint_paths("~/.local/share/loki/companion_brain.json")
        self.assertEqual(Path(best).name, "companion_brain.best.json")
        self.assertEqual(Path(prev).name, "companion_brain.best.prev.json")
        self.assertEqual(Path(best).parent, Path(prev).parent)
        best2, prev2 = er.default_checkpoint_paths("/opt/loki/state/brain.json")
        self.assertEqual(Path(best2).name, "brain.best.json")
        self.assertEqual(Path(prev2).name, "brain.best.prev.json")
        self.assertEqual(Path(best2).parent, Path(prev2).parent)

    def test_normalize_drop_pct_accepts_fraction_percent_and_junk(self):
        self.assertAlmostEqual(er.normalize_drop_pct(0.35), 0.35)
        self.assertAlmostEqual(er.normalize_drop_pct(35), 0.35)
        self.assertAlmostEqual(er.normalize_drop_pct(50), 0.5)
        self.assertAlmostEqual(er.normalize_drop_pct(1.0), 0.99)
        self.assertAlmostEqual(er.normalize_drop_pct(-5), 0.35)
        self.assertAlmostEqual(er.normalize_drop_pct("junk"), 0.35)

    def test_priority_boosts_cracks_flipper_and_big_rewards(self):
        routine, routine_rare = er.compute_priority(0.05, {"engines_running": 0.05})
        crack, crack_rare = er.compute_priority(3.0, {"cracks": 3.0})
        flipper, flipper_rare = er.compute_priority(0.1, {"flipper_bonus": 0.4})
        self.assertEqual(routine_rare, [])
        self.assertIn("cracks", crack_rare)
        self.assertIn("reward", crack_rare)
        self.assertIn("flipper_bonus", flipper_rare)
        self.assertGreater(crack, flipper)
        self.assertGreater(flipper, routine)
        self.assertGreater(routine, 0.0)
        # Mimikatz credential terms count as rare too, whatever their exact name.
        for key in ("mimikatz", "mimikatz_creds", "creds_mimikatz", "credential_hit"):
            priority, rare = er.compute_priority(0.1, {key: 0.5})
            self.assertIn(key, rare)
            self.assertGreater(priority, routine)
        # zero/negative rewards never lower the base priority below 1
        self.assertEqual(er.compute_priority(-2.0, {"cracks": -1.0})[0], 1.0)

    def test_unknown_and_missing_terms_are_stored_term_agnostic(self):
        replay = er.ExperienceReplay(path=None, capacity=10, persist=False)
        record = replay.record_transition(
            0.2,
            terms={
                "curiosity": 0.01, "krawl_hits": 2.0, "tools_up": 0.5,
                "mimikatz_creds": 1.0, "unknown_future_term": 0.25,
                "bad_text": "not-a-number", "nested": {"a": 1}, "flag": True,
                "not_finite": float("nan"),
            },
            action="crack",
            context=[1.0] + [0.0] * 5,
        )
        self.assertEqual(record["terms"]["curiosity"], 0.01)
        self.assertEqual(record["terms"]["krawl_hits"], 2.0)
        self.assertEqual(record["terms"]["tools_up"], 0.5)
        self.assertEqual(record["terms"]["unknown_future_term"], 0.25)
        self.assertEqual(record["terms"]["mimikatz_creds"], 1.0)
        for dropped in ("bad_text", "nested", "flag", "not_finite"):
            self.assertNotIn(dropped, record["terms"])
        self.assertIn("mimikatz_creds", record["rare"])
        self.assertEqual(record["context"], [1.0] + [0.0] * 5)
        bare = replay.record_transition(0.1, action="sweep")
        self.assertEqual(bare["terms"], {})
        self.assertEqual(bare["rare"], [])
        stress = replay.record_transition(
            0.1, terms={"term_%d" % i: 0.1 for i in range(90)}, action="watch",
        )
        self.assertEqual(len(stress["terms"]), 64)
        json.dumps(replay.records, allow_nan=False)

    def test_prioritized_false_samples_uniformly(self):
        weighted = er.ExperienceReplay(path=None, capacity=50, persist=False,
                                       rng=random.Random(99))
        uniform = er.ExperienceReplay(path=None, capacity=50, persist=False,
                                      rng=random.Random(99), prioritized=False)
        self.assertTrue(weighted.prioritized)
        self.assertFalse(uniform.prioritized)
        for replay in (weighted, uniform):
            replay.record_transition(0.0, terms={}, action="watch")
            replay.record_transition(5.0, terms={"cracks": 3.0}, action="crack")
        self.assertEqual(weighted._weights(weighted.records), [1.0, 30.0])
        self.assertEqual(uniform._weights(uniform.records), [1.0, 1.0])
        weighted_cracks = sum(
            1 for _ in range(200) if weighted.sample(1)[0]["action"] == "crack"
        )
        uniform_cracks = sum(
            1 for _ in range(200) if uniform.sample(1)[0]["action"] == "crack"
        )
        self.assertGreater(weighted_cracks, 180)
        self.assertGreater(uniform_cracks, 70)
        self.assertLess(uniform_cracks, 130)
        # priorities stay recorded so a later switch back is still meaningful
        self.assertEqual(uniform.records[1]["priority"], 30.0)
        self.assertIn("cracks", uniform.records[1]["rare"])
        self.assertFalse(er._as_bool("false", True))
        self.assertFalse(er._as_bool("off", True))
        self.assertTrue(er._as_bool("banana", True))
        self.assertTrue(er._as_bool(None, True))

    def test_module_level_helpers_record_sample_replay_checkpoint(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        replay = er.ExperienceReplay(
            path=str(Path(td.name) / "r.jsonl"), capacity=10, persist=True,
            rng=random.Random(3),
        )
        record = er.record_transition(
            replay, 3.0, terms={"cracks": 3.0}, action="crack", actor="a0",
            context=[1.0] + [0.0] * 5, next_context=[1.0] + [0.0] * 5,
            updates=1, ts=5.0,
        )
        self.assertIn("cracks", record["rare"])
        self.assertIn("reward", record["rare"])
        record2 = er.record_transition(replay, 0.1, terms={}, action="sweep",
                                       context=[1.0] + [0.0] * 5)
        batch, info = er.replay_batch(replay, 2, rng=random.Random(1), now=9.0)
        self.assertEqual(len(batch), 2)
        self.assertEqual(info["size"], 2)
        self.assertEqual(replay.replayed, 2)
        self.assertEqual(len(er.sample_batch(replay, 1, rng=random.Random(2))), 1)

        best_path = str(Path(td.name) / "brain.best.json")
        payload = {"version": 1, "theta": [[0.0] * 6], "critic": [0.0] * 6}
        self.assertTrue(er.save_checkpoint(best_path, payload, reward=1.5, updates=4))
        envelope = er.load_checkpoint(best_path)
        self.assertEqual(envelope["reward"], 1.5)
        self.assertEqual(envelope["updates"], 4)
        self.assertEqual(envelope["state"], payload)
        self.assertIsNone(er.load_checkpoint(str(Path(td.name) / "missing.json")))

        checkpoint = er.BestBrainCheckpoint(
            path=best_path, window=1, drop_pct=0.35, persist=True,
        )
        self.assertEqual(er.best_checkpoint(checkpoint)["reward"], 1.5)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmpdir = self._td.name
        self.path = str(Path(self.tmpdir) / "replay.jsonl")

    def _replay(self, **overrides):
        cfg = {"path": self.path, "capacity": 50, "persist": True,
               "rng": random.Random(5)}
        cfg.update(overrides)
        return er.ExperienceReplay(**cfg)

    def test_atomic_save_and_load_roundtrip(self):
        replay = self._replay()
        replay.record_transition(1.5, terms={"cracks": 1.5}, action="crack",
                                 actor="a1", context=[1.0, 0.5], next_context=[1.0, 0.2],
                                 value=0.3, advantage=0.9, updates=3, ts=11.0)
        replay.record_transition(0.2, terms={"engines_running": 0.2}, action="sweep",
                                 context=[1.0, 0.0], ts=14.0)
        self.assertTrue(Path(self.path).is_file())
        self.assertEqual(list(Path(self.tmpdir).glob(".replay.jsonl.*")), [])
        reloaded = self._replay()
        self.assertEqual(len(reloaded.records), 2)
        self.assertEqual(reloaded.records[0]["id"], 1)
        self.assertEqual(reloaded.records[1]["id"], 2)
        self.assertEqual(reloaded.records[0]["reward"], 1.5)
        self.assertEqual(reloaded.records[0]["action"], "crack")
        self.assertEqual(reloaded.records[0]["actor"], "a1")
        self.assertEqual(reloaded.records[0]["terms"], {"cracks": 1.5})
        self.assertEqual(reloaded.records[0]["rare"][0], "cracks")
        self.assertAlmostEqual(reloaded.records[0]["priority"],
                               replay.records[0]["priority"], places=4)
        reloaded.record_transition(0.1, ts=20.0)
        self.assertEqual(reloaded.records[-1]["id"], 3)

    def test_failed_replace_keeps_previous_file_and_cleans_temp(self):
        replay = self._replay()
        replay.record_transition(1.0, action="crack")
        before = Path(self.path).read_text(encoding="utf-8")
        with mock.patch.object(er.os, "replace", side_effect=OSError("disk full")):
            replay.record_transition(9.0, action="crack")
        self.assertEqual(Path(self.path).read_text(encoding="utf-8"), before)
        self.assertEqual(list(Path(self.tmpdir).glob(".replay.jsonl.*")), [])
        self.assertEqual(len(self._replay().records), 1)

    def test_capacity_evicts_oldest_and_file_is_trimmed(self):
        replay = self._replay(capacity=3)
        for i in range(5):
            replay.record_transition(float(i), action="sweep", ts=float(i))
        self.assertEqual(replay.recorded, 5)
        self.assertEqual([r["id"] for r in replay.records], [3, 4, 5])
        self.assertEqual([r["reward"] for r in replay.records], [2.0, 3.0, 4.0])
        lines = Path(self.path).read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 3)
        reloaded = self._replay(capacity=3)
        self.assertEqual([r["id"] for r in reloaded.records], [3, 4, 5])
        self.assertEqual(reloaded.recorded, 0)

    def test_overlarge_file_is_trimmed_to_capacity_on_load(self):
        replay = self._replay(capacity=100)
        for i in range(8):
            replay.record_transition(float(i))
        reloaded = self._replay(capacity=4)
        self.assertEqual(len(reloaded.records), 4)
        self.assertEqual([r["reward"] for r in reloaded.records], [4.0, 5.0, 6.0, 7.0])
        self.assertEqual(len(Path(self.path).read_text(encoding="utf-8").splitlines()), 4)

    def test_corrupt_lines_are_skipped_and_file_rewritten_clean(self):
        good = [json.dumps({"reward": 1.0, "action": "crack", "id": 4, "ts": 1.0}),
                json.dumps({"reward": 0.5, "action": "sweep", "id": 5, "ts": 2.0})]
        Path(self.path).write_text(
            "not json {{{\n" + good[0] + "\n[1,2,3]\n\n" + good[1] + "\n{\"broken\n",
            encoding="utf-8",
        )
        replay = self._replay()
        self.assertEqual(len(replay.records), 2)
        self.assertEqual(replay.recovered, 3)
        self.assertEqual([r["action"] for r in replay.records], ["crack", "sweep"])
        lines = Path(self.path).read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 2)
        for line in lines:
            json.loads(line)
        clean = self._replay()
        self.assertEqual(len(clean.records), 2)
        self.assertEqual(clean.recovered, 0)
        clean.record_transition(0.3, action="watch")
        self.assertEqual(self._replay().records[-1]["id"], 6)

    def test_binary_garbage_and_directory_path_never_raise(self):
        Path(self.path).write_bytes(b"\xff\xfe\x00garbage\n\x00\x01")
        replay = self._replay()
        self.assertEqual(replay.records, [])
        self.assertEqual(replay.recovered, 2)
        self.assertEqual(Path(self.path).read_text(encoding="utf-8"), "")

        inner = Path(self.tmpdir) / "a-directory"
        inner.mkdir()
        as_dir = er.ExperienceReplay(path=str(inner), capacity=2, persist=True)
        self.assertEqual(as_dir.records, [])
        record = as_dir.record_transition(0.4, action="scan")
        self.assertEqual(record["action"], "scan")
        self.assertEqual(as_dir.state()["size"], 1)
        self.assertEqual(list(Path(self.tmpdir).glob(".*.tmp")), [])

    def test_in_memory_replay_never_touches_disk(self):
        replay = self._replay(persist=False)
        replay.record_transition(2.0, action="crack")
        self.assertFalse(Path(self.path).exists())
        self.assertEqual(len(replay.records), 1)
        self.assertEqual(replay.state()["size"], 1)


class PrioritySamplingTests(unittest.TestCase):
    def _seeded(self):
        return er.ExperienceReplay(
            path=None, capacity=500, persist=False, rng=random.Random(11),
        )

    def test_rare_events_are_oversampled(self):
        replay = self._seeded()
        for i in range(90):
            replay.record_transition(0.05, terms={"engines_running": 0.05},
                                     action="sweep", ts=float(i))
        for i in range(10):
            replay.record_transition(3.0, terms={"cracks": 3.0}, action="crack",
                                     ts=float(100 + i))
        for i in range(10):
            replay.record_transition(0.1, terms={"flipper_bonus": 0.4},
                                     action="play", ts=float(200 + i))
        rng = random.Random(42)
        counts = {"sweep": 0, "crack": 0, "play": 0}
        draws = 600
        for _ in range(draws):
            picked = replay.sample(1, rng=rng)
            self.assertEqual(len(picked), 1)
            counts[picked[0]["action"]] += 1
        self.assertEqual(sum(counts.values()), draws)
        # 10 crack records outdraw the 90 routine records.
        self.assertGreater(counts["crack"], counts["sweep"])
        self.assertGreater(counts["crack"], 200)
        # per-record rate: crack and flipper both beat routine.
        self.assertGreater(counts["crack"] / 10.0, counts["sweep"] / 90.0)
        self.assertGreater(counts["play"] / 10.0, counts["sweep"] / 90.0)

    def test_sample_without_replacement_returns_distinct_records(self):
        replay = self._seeded()
        for i in range(12):
            replay.record_transition(float(i), action="sweep", ts=float(i))
        batch = replay.sample(5, rng=random.Random(1))
        self.assertEqual(len(batch), 5)
        self.assertEqual(len({r["id"] for r in batch}), 5)
        self.assertEqual(len(replay.sample(999, rng=random.Random(1))), 12)
        self.assertEqual(replay.sample(0), [])
        self.assertEqual(er.ExperienceReplay(path=None, persist=False).sample(3), [])

    def test_alpha_zero_makes_sampling_uniform(self):
        replay = er.ExperienceReplay(path=None, persist=False, alpha=0.0,
                                     rng=random.Random(3))
        for i in range(30):
            replay.record_transition(3.0 if i == 0 else 0.0, action="crack" if i == 0 else "sweep")
        weights = replay._weights(replay.records)
        self.assertEqual(set(weights), {1.0})

    def test_mark_batch_records_counters_and_summary(self):
        replay = self._seeded()
        replay.record_transition(3.0, terms={"cracks": 3.0}, action="crack", ts=1.0)
        replay.record_transition(0.2, action="sweep", ts=2.0)
        batch = replay.sample(2, rng=random.Random(2))
        info = replay.mark_batch(batch, now=77.0)
        self.assertEqual(info["ts"], 77.0)
        self.assertEqual(info["size"], 2)
        self.assertEqual(sorted(info["ids"]), [1, 2])
        self.assertEqual(info["rare"], 1)
        self.assertAlmostEqual(info["mean_reward"], 1.6, places=3)
        self.assertEqual(replay.replayed, 2)
        state = replay.state()
        self.assertEqual(state["replayed"], 2)
        self.assertEqual(state["last_batch"], info)
        self.assertEqual(state["path"], replay.path)


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmpdir = self._td.name
        self.best = str(Path(self.tmpdir) / "brain.best.json")
        self.prev = str(Path(self.tmpdir) / "brain.best.prev.json")

    def _checkpoint(self, **overrides):
        cfg = {"path": self.best, "prev_path": self.prev, "window": 3,
               "drop_pct": 0.35, "persist": True}
        cfg.update(overrides)
        return er.BestBrainCheckpoint(**cfg)

    def test_observe_returns_checkpoint_then_restore_on_collapse(self):
        checkpoint = self._checkpoint()
        self.assertIsNone(checkpoint.observe(1.0))
        self.assertIsNone(checkpoint.observe(1.0))
        self.assertEqual(checkpoint.observe(1.0), "checkpoint")
        self.assertAlmostEqual(checkpoint.rolling(), 1.0)
        self.assertTrue(checkpoint.write_checkpoint({"theta": [1]}, updates=3, now=10.0))
        self.assertEqual(checkpoint.best_reward, 1.0)
        self.assertIsNone(checkpoint.observe(0.5))            # rolling 0.833
        self.assertEqual(checkpoint.observe(0.3), "restore")  # rolling 0.60 < 0.65
        checkpoint.mark_restored(now=12.0)
        self.assertEqual(checkpoint.restored, 1)
        self.assertEqual(checkpoint.last_restore_ts, 12.0)
        self.assertEqual(len(checkpoint.rewards), 0)
        snapshot = checkpoint.snapshot()
        self.assertEqual(snapshot["restored"], 1)
        self.assertEqual(snapshot["count"], 0)
        self.assertEqual(snapshot["reward"], 0.0)
        self.assertEqual(snapshot["best_reward"], 1.0)
        self.assertTrue(snapshot["available"])
        json.dumps(snapshot, allow_nan=False)

    def test_no_restore_when_best_reward_is_not_positive(self):
        checkpoint = self._checkpoint(window=2)
        self.assertIsNone(checkpoint.observe(-1.0))
        self.assertEqual(checkpoint.observe(-1.0), "checkpoint")
        checkpoint.write_checkpoint({"v": 1}, updates=1, now=1.0)
        self.assertEqual(checkpoint.best_reward, -1.0)
        self.assertIsNone(checkpoint.observe(-5.0))
        self.assertIsNone(checkpoint.observe(-5.0))

    def test_write_rotates_previous_best_and_read_best_falls_back(self):
        checkpoint = self._checkpoint(window=1)
        self.assertEqual(checkpoint.observe(1.0), "checkpoint")
        self.assertTrue(checkpoint.write_checkpoint({"v": 1}, updates=1, now=1.0))
        self.assertEqual(er.load_checkpoint(self.best)["state"], {"v": 1})
        self.assertFalse(Path(self.prev).exists())
        self.assertEqual(checkpoint.observe(2.0), "checkpoint")
        self.assertTrue(checkpoint.write_checkpoint({"v": 2}, updates=2, now=2.0))
        self.assertEqual(er.load_checkpoint(self.best)["state"], {"v": 2})
        self.assertEqual(er.load_checkpoint(self.prev)["state"], {"v": 1})
        snapshot = checkpoint.snapshot()
        self.assertEqual(snapshot["best_reward"], 2.0)
        self.assertEqual(snapshot["prev_reward"], 1.0)
        # A corrupt best file falls back to the previous copy.
        Path(self.best).write_text("{cosmic rays", encoding="utf-8")
        self.assertEqual(checkpoint.read_best()["state"], {"v": 1})
        self.assertEqual(checkpoint.read_prev()["state"], {"v": 1})
        # A later best write never rotates the corrupt file over the good prev.
        self.assertEqual(checkpoint.observe(5.0), "checkpoint")
        self.assertTrue(checkpoint.write_checkpoint({"v": 5}, updates=5, now=5.0))
        self.assertEqual(er.load_checkpoint(self.prev)["state"], {"v": 1})
        self.assertEqual(er.load_checkpoint(self.best)["state"], {"v": 5})
        self.assertEqual(list(Path(self.tmpdir).glob(".*.tmp")), [])

    def test_load_meta_picks_up_best_and_previous_rewards(self):
        self.assertTrue(er.save_checkpoint(self.best, {"a": 1}, reward=1.25, updates=3))
        self.assertTrue(er.save_checkpoint(self.prev, {"a": 0}, reward=0.9, updates=2))
        checkpoint = self._checkpoint()
        self.assertEqual(checkpoint.best_reward, 1.25)
        self.assertEqual(checkpoint.prev_reward, 0.9)
        self.assertEqual(checkpoint.best_updates, 3)
        snapshot = checkpoint.snapshot()
        self.assertTrue(snapshot["available"])
        self.assertEqual(snapshot["best_reward"], 1.25)
        self.assertEqual(snapshot["prev_reward"], 0.9)

    def test_in_memory_checkpoints_stay_in_memory(self):
        checkpoint = self._checkpoint(persist=False, window=1)
        self.assertEqual(checkpoint.observe(1.0), "checkpoint")
        self.assertTrue(checkpoint.write_checkpoint({"v": 1}))
        self.assertFalse(Path(self.best).exists())
        self.assertFalse(Path(self.prev).exists())
        self.assertTrue(checkpoint.snapshot()["available"])
        self.assertEqual(checkpoint.read_best()["state"], {"v": 1})
        self.assertEqual(checkpoint.observe(0.1), "restore")
        checkpoint.mark_restored(now=5.0)
        self.assertEqual(checkpoint.restored, 1)
        self.assertEqual(checkpoint.last_restore_ts, 5.0)
        self.assertEqual(len(checkpoint.rewards), 0)

    def test_corrupt_checkpoint_files_are_ignored_safely(self):
        Path(self.best).write_text("not a checkpoint", encoding="utf-8")
        Path(self.prev).write_text("[]", encoding="utf-8")
        checkpoint = self._checkpoint(window=1)
        self.assertIsNone(checkpoint.best_reward)
        self.assertIsNone(checkpoint.read_best())
        self.assertIsNone(checkpoint.read_prev())
        self.assertFalse(checkpoint.snapshot()["available"])
        self.assertEqual(checkpoint.observe(0.5), "checkpoint")
        self.assertTrue(checkpoint.write_checkpoint({"v": 7}, updates=1, now=1.0))
        self.assertEqual(er.load_checkpoint(self.best)["state"], {"v": 7})

    def test_drop_pct_above_one_is_read_as_percent(self):
        checkpoint = self._checkpoint(window=2, drop_pct=50)
        self.assertAlmostEqual(checkpoint.drop_fraction, 0.5)
        checkpoint.observe(1.0)
        checkpoint.observe(1.0)
        checkpoint.write_checkpoint({"v": 1})
        self.assertIsNone(checkpoint.observe(0.6))       # window [1, 0.6] = 0.8
        self.assertEqual(checkpoint.observe(0.2), "restore")  # window [0.6, 0.2] = 0.4


class PluginConfigTests(_ReplayTestCase):
    def test_replay_defaults_apply_when_keys_are_absent(self):
        plugin = CompanionBrainPlugin({"persist": False, "act": False, "seed": 3,
                                       "state_path": self._state_file()})
        self.assertTrue(plugin.replay_enabled)
        self.assertEqual(plugin.replay_capacity, REPLAY_DEFAULTS["replay_capacity"])
        self.assertEqual(plugin.replay_batch_size, REPLAY_DEFAULTS["replay_batch_size"])
        self.assertEqual(plugin.replay_interval, REPLAY_DEFAULTS["replay_interval"])
        self.assertEqual(plugin.replay_idle_seconds, REPLAY_DEFAULTS["replay_idle_seconds"])
        self.assertEqual(plugin.replay_alpha, REPLAY_DEFAULTS["replay_alpha"])
        self.assertEqual(plugin.replay_rare_boost, REPLAY_DEFAULTS["replay_rare_boost"])
        self.assertEqual(plugin.rollout_window, REPLAY_DEFAULTS["rollout_window"])
        self.assertEqual(plugin.restore_drop_pct, REPLAY_DEFAULTS["restore_drop_pct"])
        self.assertTrue(plugin.replay_prioritized)
        self.assertTrue(plugin.checkpoint_best)
        self.assertIsNotNone(plugin._replay)
        self.assertIsNotNone(plugin._checkpoint)
        snap = plugin.state
        self.assertTrue(snap["replay"]["enabled"])
        self.assertEqual(snap["replay"]["capacity"], 500)
        self.assertEqual(snap["replay"]["size"], 0)
        self.assertIn("best_checkpoint", snap)
        self.assertIn("rollout", snap)
        self.assertEqual(snap["rollout"]["window"], 20)
        json.dumps(snap, allow_nan=False)
        self.assertTrue(_all_finite(snap))

    def test_replay_aliases_and_bad_values_fall_back_safely(self):
        aliased = self._replay_plugin(replay_max=7, replay_batch=2, rollout=5,
                                      restore_drop=40, replay_idle=True)
        self.assertEqual(aliased.replay_capacity, 7)
        self.assertEqual(aliased.replay_batch_size, 2)
        self.assertEqual(aliased.rollout_window, 5)
        self.assertAlmostEqual(aliased._checkpoint.drop_fraction, 0.40)
        self.assertEqual(aliased.state["rollout"]["drop_pct"], 0.4)
        self.assertEqual(aliased.replay_idle_seconds, 20.0)

        broken = self._replay_plugin(
            replay_capacity="junk", replay_batch_size=-2, replay_interval="x",
            rollout_window=0, replay_alpha=99, replay_rare_boost=-4,
            restore_drop_pct="nope",
        )
        self.assertEqual(broken.replay_capacity, 500)
        self.assertEqual(broken.replay_batch_size, 0)
        self.assertEqual(broken.replay_interval, 30.0)
        self.assertEqual(broken.rollout_window, 1)
        self.assertEqual(broken.replay_alpha, 4.0)
        self.assertEqual(broken.replay_rare_boost, 0.0)
        self.assertAlmostEqual(broken.restore_drop_pct, 0.35)
        json.dumps(broken.state, allow_nan=False)

    def test_replay_prioritized_and_checkpoint_best_keys(self):
        plugin = self._replay_plugin(replay_prioritized=False, checkpoint_best=False)
        self.assertFalse(plugin.replay_prioritized)
        self.assertFalse(plugin.checkpoint_best)
        self.assertFalse(plugin._replay.prioritized)
        plugin.observe({}, _signal(1.0, 0.2, {"engines_running": 0.2}))
        plugin.observe({}, _signal(2.0, 3.0, {"cracks": 3.0}))
        self.assertEqual(plugin._replay._weights(plugin._replay.records), [1.0, 1.0])
        off_strings = self._replay_plugin(replay_prioritized="false", checkpoint_best="off")
        self.assertFalse(off_strings.replay_prioritized)
        self.assertFalse(off_strings.checkpoint_best)
        junk = self._replay_plugin(replay_prioritized="banana", checkpoint_best=None)
        self.assertTrue(junk.replay_prioritized)
        self.assertTrue(junk.checkpoint_best)
        on = self._replay_plugin()
        self.assertTrue(on.replay_prioritized)
        self.assertTrue(on.checkpoint_best)
        self.assertTrue(on._replay.prioritized)

    def test_checkpoint_best_false_tracks_rolling_without_writing_or_restoring(self):
        plugin = self._replay_plugin(rollout_window=2, restore_drop_pct=0.35,
                                     checkpoint_best=False)
        plugin._now = lambda: 42.0
        plugin.observe({}, _signal(1.0, 1.0, {"engines_running": 0.3}))
        plugin.observe({}, _signal(2.0, 1.0, {"engines_running": 0.3}))
        snap = plugin.state
        self.assertEqual(snap["rollout"]["count"], 2)
        self.assertEqual(snap["rollout"]["reward"], 1.0)
        self.assertFalse(snap["best_checkpoint"]["available"])
        self.assertEqual(snap["best_checkpoint"]["last_result"], "disabled")
        self.assertEqual(snap["replay"]["restored"], 0)
        self.assertEqual(list(Path(self.tmpdir).glob("*.best*.json")), [])
        # A collapse would restore with checkpoint_best on; here it only ticks.
        plugin.observe({}, _signal(3.0, 0.05))
        plugin.observe({}, _signal(4.0, 0.05))
        snap = plugin.state
        self.assertEqual(snap["replay"]["restored"], 0)
        self.assertEqual(snap["best_checkpoint"]["restored"], 0)
        self.assertEqual(snap["updates"], 4)
        self.assertLess(snap["rollout"]["reward"], 0.65)
        self.assertEqual(list(Path(self.tmpdir).glob("*.best*.json")), [])
        json.dumps(plugin.state, allow_nan=False)

    def test_checkpoint_best_false_never_restores_an_existing_best_file(self):
        writer = self._replay_plugin(rollout_window=2, restore_drop_pct=0.35)
        writer._now = lambda: 7.0
        writer.observe({}, _signal(1.0, 1.0, {"engines_running": 0.3}))
        writer.observe({}, _signal(2.0, 1.0, {"engines_running": 0.3}))
        best_path = writer.state["best_checkpoint"]["path"]
        self.assertTrue(Path(best_path).is_file())
        theta_best = [row[:] for row in writer._theta]
        writer.on_stop()

        reader = self._replay_plugin(rollout_window=2, restore_drop_pct=0.35,
                                     checkpoint_best=False)
        reader._now = lambda: 9.0
        self.assertAlmostEqual(reader.state["best_checkpoint"]["reward"], 1.0)
        reader.observe({}, _signal(3.0, 0.05))
        reader.observe({}, _signal(4.0, 0.05))
        snap = reader.state
        self.assertEqual(snap["replay"]["restored"], 0)
        self.assertEqual(snap["best_checkpoint"]["restored"], 0)
        self.assertEqual(snap["best_checkpoint"]["last_result"], "disabled")
        self.assertNotEqual([row[:] for row in reader._theta], theta_best)

    def test_disabled_mode_publishes_enabled_false_and_writes_nothing(self):
        plugin = self._replay_plugin(replay_enabled=False)
        shared = {}
        plugin.observe(shared, _signal(1.0, 3.0, {"cracks": 3.0}))
        snap = plugin.state
        self.assertEqual(snap["replay"], {
            "enabled": False, "size": 0, "capacity": 500, "recorded": 0,
            "replayed": 0, "best_reward": 0.0, "rolling_reward": 0.0,
            "restored": 0, "last_batch": None, "path": "",
        })
        self.assertEqual(set(snap["replay"]), REPLAY_BLOCK_KEYS)
        self.assertFalse(snap["best_checkpoint"]["available"])
        self.assertEqual(snap["rollout"]["count"], 0)
        self.assertIs(shared["experience_replay"], snap["replay"])
        self.assertEqual(snap["updates"], 1)
        frame = {}
        plugin.on_tick(frame)
        self.assertEqual(frame["experience_replay"]["replayed"], 0)
        self.assertEqual(list(Path(self.tmpdir).iterdir()), [])
        json.dumps(plugin.state, allow_nan=False)

    def test_missing_module_falls_back_cleanly(self):
        with mock.patch.dict(sys.modules, {
            "plugins.experience_replay": None, "experience_replay": None,
        }):
            plugin = self._replay_plugin()
            self.assertIsNone(plugin._replay)
            self.assertIsNone(plugin._checkpoint)
            shared = {}
            plugin.observe(shared, _signal(1.0, 0.25, {"pet": 0.5}))
            self.assertEqual(plugin.state["updates"], 1)
            self.assertFalse(plugin.state["replay"]["enabled"])
            self.assertEqual(plugin.state["replay"]["size"], 0)
            self.assertIs(shared["experience_replay"], plugin.state["replay"])
            plugin.on_tick({})
            json.dumps(plugin.state, allow_nan=False)
            self.assertEqual(list(Path(self.tmpdir).iterdir()), [])


class ShippedConfigParityTests(_ReplayTestCase):
    """config.example.toml and the plugin agree on every replay/checkpoint key."""

    ATTR_FOR = {
        "replay_enabled": "replay_enabled",
        "replay_path": "replay_path",
        "replay_capacity": "replay_capacity",
        "replay_batch": "replay_batch_size",
        "replay_batch_size": "replay_batch_size",
        "replay_interval": "replay_interval",
        "replay_idle_seconds": "replay_idle_seconds",
        "replay_alpha": "replay_alpha",
        "replay_prioritized": "replay_prioritized",
        "replay_rare_boost": "replay_rare_boost",
        "replay_reward_weight": "replay_reward_weight",
        "replay_rare_reward_threshold": "replay_rare_reward_threshold",
        "rollout_window": "rollout_window",
        "restore_drop_pct": "restore_drop_pct",
        "checkpoint_best": "checkpoint_best",
        "checkpoint_path": "checkpoint_path",
        "checkpoint_prev_path": "checkpoint_prev_path",
    }

    def test_config_example_replay_keys_are_all_read_by_the_plugin(self):
        root = Path(__file__).resolve().parent.parent
        with (root / "config.example.toml").open("rb") as handle:
            data = tomllib.load(handle)
        table = dict(data["plugins"]["companion_brain"])
        replay_keys = sorted(
            key for key in table
            if key.startswith("replay_") or key.startswith("checkpoint_")
            or key in ("rollout_window", "restore_drop_pct")
        )
        self.assertIn("replay_enabled", replay_keys)
        cfg = dict(table)
        cfg.update({
            "persist": False, "act": False, "state_path": self._state_file(),
            "replay_path": self._replay_file(), "replay_interval": 0.0,
        })
        plugin = CompanionBrainPlugin(cfg)
        for key in replay_keys:
            self.assertIn(
                key, self.ATTR_FOR,
                "%s is in config.example.toml but not read by CompanionBrainPlugin" % key,
            )
            self.assertTrue(
                key in REPLAY_DEFAULTS or hasattr(plugin, self.ATTR_FOR[key]),
                "%s is in config.example.toml but has no attribute" % key,
            )
        self.assertEqual(plugin.replay_enabled, bool(table["replay_enabled"]))
        self.assertEqual(plugin.replay_capacity, table["replay_capacity"])
        self.assertEqual(plugin.replay_batch_size, table.get("replay_batch", table.get("replay_batch_size")))
        self.assertEqual(plugin.rollout_window, table["rollout_window"])
        self.assertAlmostEqual(plugin.restore_drop_pct, table["restore_drop_pct"])
        self.assertEqual(plugin.replay_prioritized, bool(table.get("replay_prioritized", True)))
        self.assertEqual(plugin.checkpoint_best, bool(table.get("checkpoint_best", True)))
        self.assertEqual(plugin.replay_path, self._replay_file())
        self.assertIsNotNone(plugin._replay)
        self.assertIsNotNone(plugin._checkpoint)
        json.dumps(plugin.state, allow_nan=False)


class PluginReplayFlowTests(_ReplayTestCase):
    def test_records_transition_fields_and_capacity(self):
        plugin = self._replay_plugin(replay_capacity=3)
        plugin.observe({}, _signal(1.0, 0.05, {"engines_running": 0.05}))
        plugin.observe({}, _signal(2.0, 3.0, {"cracks": 3.0}))
        plugin.observe({}, _signal(3.0, 0.1, {"flipper_bonus": 0.4}))
        plugin.observe({}, _signal(4.0, 0.05, {"engines_running": 0.05}))
        plugin.observe({}, _signal(5.0, 0.05, {"engines_running": 0.05}))
        snap = plugin.state
        self.assertEqual(snap["replay"]["recorded"], 5)
        self.assertEqual(snap["replay"]["size"], 3)
        records = list(plugin._replay.records)
        self.assertEqual([r["id"] for r in records], [3, 4, 5])
        self.assertIn(records[0]["action"], MOVES)
        self.assertIn("flipper_bonus", records[0]["rare"])
        self.assertNotIn("flipper_bonus", records[1]["rare"])
        # Full terms dict is stored, including unknown future A2C-brain terms.
        plugin.observe({}, _signal(6.0, 0.4, {"mimikatz_creds": 1.0, "krawl_hits": 2.0,
                                              "curiosity": 0.01, "mystery": 0.3}))
        latest = plugin._replay.records[-1]
        self.assertEqual(latest["terms"]["krawl_hits"], 2.0)
        self.assertEqual(latest["terms"]["curiosity"], 0.01)
        self.assertEqual(latest["terms"]["mystery"], 0.3)
        self.assertIn("mimikatz_creds", latest["rare"])
        self.assertNotIn("krawl_hits", latest["rare"])
        self.assertEqual([r["id"] for r in plugin._replay.records], [4, 5, 6])

        self.assertEqual(records[0]["ts"], 3.0)
        self.assertEqual(records[0]["terms"], {"flipper_bonus": 0.4})
        self.assertEqual(len(records[0]["context"]), N_FEATURES)
        self.assertEqual(len(records[0]["next_context"]), N_FEATURES)
        self.assertIn(records[0]["action"], MOVES)
        self.assertTrue(records[0]["actor"].startswith("a"))
        lines = Path(self._replay_file()).read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(snap["replay"]["path"], self._replay_file())

    def test_crack_record_has_crack_priority(self):
        plugin = self._replay_plugin()
        plugin.observe({}, _signal(1.0, 0.05, {"engines_running": 0.05}))
        routine_priority = plugin._replay.records[0]["priority"]
        plugin.observe({}, _signal(2.0, 3.0, {"cracks": 3.0}))
        crack = plugin._replay.records[1]
        self.assertIn("cracks", crack["rare"])
        self.assertGreater(crack["priority"], routine_priority * 5)
        self.assertEqual(crack["reward"], 3.0)

    def test_publishes_shared_block_with_documented_keys_and_json_safe(self):
        plugin = self._replay_plugin()
        shared = {}
        plugin.observe(shared, _signal(1.0, 0.3, {"engines_running": 0.3}))
        frame = {"reward_signal": _signal(2.0, 0.6, {"engines_running": 0.3})}
        plugin.on_tick(frame)
        block = frame["experience_replay"]
        self.assertEqual(set(block), REPLAY_BLOCK_KEYS)
        self.assertTrue(block["enabled"])
        self.assertEqual(block["size"], 2)
        self.assertEqual(block["recorded"], 2)
        self.assertEqual(block["capacity"], 500)
        self.assertEqual(block["path"], self._replay_file())
        self.assertEqual(frame["companion_brain"]["replay"], block)
        self.assertEqual(plugin.state["replay"], block)
        for key in ("replay", "rollout", "best_checkpoint", "best"):
            self.assertIn(key, plugin.state)
        self.assertIn(plugin.state["best"], MOVES)
        self.assertIsInstance(plugin.state["replay"], dict)
        self.assertIsInstance(plugin.state["rollout"], dict)
        self.assertIsInstance(plugin.state["best_checkpoint"], dict)
        text = json.dumps(plugin.state, allow_nan=False)
        self.assertEqual(json.loads(text), plugin.state)
        self.assertTrue(_all_finite(plugin.state))

    def test_replay_batch_runs_on_interval_and_not_before(self):
        plugin = self._replay_plugin(replay_interval=10.0, replay_batch_size=2)
        clock = [100.0]
        plugin._now = lambda: clock[0]
        for i in range(4):
            plugin.observe({}, _signal(100.0 + i, 0.2 + 0.1 * i, {"engines_running": 0.3}))
        self.assertEqual(plugin.state["updates"], 4)
        self.assertEqual(plugin.state["replay"]["replayed"], 0)
        theta_before = [row[:] for row in plugin._theta]
        critic_before = list(plugin._critic)

        clock[0] = 105.0
        frame = {}
        plugin.on_tick(frame)
        self.assertEqual(frame["experience_replay"]["replayed"], 0)
        self.assertIsNone(frame["experience_replay"]["last_batch"])

        clock[0] = 110.0
        frame = {}
        plugin.on_tick(frame)
        replayed = frame["experience_replay"]["replayed"]
        self.assertEqual(replayed, 2)
        batch = frame["experience_replay"]["last_batch"]
        self.assertEqual(batch["size"], 2)
        self.assertEqual(batch["ts"], 110.0)
        self.assertEqual(len(batch["ids"]), 2)
        self.assertIn("mean_reward", batch)
        self.assertEqual(plugin.state["updates"], 4)   # replay never bumps updates
        self.assertTrue(plugin._theta != theta_before or plugin._critic != critic_before)
        self.assertIn("replay", plugin.state)
        self.assertIs(plugin.state["replay"], frame["experience_replay"])

        plugin.on_tick(frame)                           # same time: interval gate
        self.assertEqual(frame["experience_replay"]["replayed"], 2)
        clock[0] = 120.0
        plugin.on_tick(frame)
        self.assertEqual(frame["experience_replay"]["replayed"], 4)
        self.assertEqual(plugin.state["updates"], 4)
        json.dumps(plugin.state, allow_nan=False)

    def test_replay_idle_gate_waits_for_quiet_time(self):
        plugin = self._replay_plugin(
            replay_interval=5.0, replay_idle_seconds=20.0, replay_batch_size=1,
        )
        clock = [0.0]
        plugin._now = lambda: clock[0]
        plugin.observe({}, _signal(0.0, 0.3, {"engines_running": 0.3}))
        clock[0] = 10.0
        frame = {}
        plugin.on_tick(frame)
        self.assertEqual(frame["experience_replay"]["replayed"], 0)  # idle 10 < 20
        clock[0] = 18.0
        plugin.observe({}, _signal(18.0, 0.3, {"engines_running": 0.3}))
        clock[0] = 20.0
        plugin.on_tick(frame)
        self.assertEqual(frame["experience_replay"]["replayed"], 0)  # idle 2 < 20
        clock[0] = 39.0
        plugin.on_tick(frame)
        self.assertEqual(frame["experience_replay"]["replayed"], 1)  # idle 21 >= 20
        self.assertEqual(plugin.state["updates"], 2)

    def test_replay_interval_zero_records_but_never_batches(self):
        plugin = self._replay_plugin(replay_interval=0.0, replay_batch_size=2)
        clock = [0.0]
        plugin._now = lambda: clock[0]
        for i in range(3):
            plugin.observe({}, _signal(float(i), 0.3, {"engines_running": 0.3}))
        clock[0] = 10000.0
        frame = {}
        plugin.on_tick(frame)
        self.assertEqual(frame["experience_replay"]["size"], 3)
        self.assertEqual(frame["experience_replay"]["replayed"], 0)
        self.assertIsNone(frame["experience_replay"]["last_batch"])

    def test_replay_persists_across_instances(self):
        plugin = self._replay_plugin(replay_capacity=10)
        for i in range(3):
            plugin.observe({}, _signal(float(i), 0.3, {"engines_running": 0.3}))
        plugin.on_stop()
        second = self._replay_plugin(replay_capacity=10)
        self.assertEqual(second.state["replay"]["size"], 3)
        self.assertEqual(second.state["replay"]["recorded"], 0)
        second.observe({}, _signal(9.0, 0.3, {"engines_running": 0.3}))
        self.assertEqual(second.state["replay"]["size"], 4)
        self.assertEqual(second.state["replay"]["recorded"], 1)

    def test_disabled_replay_keeps_learning_identical_to_record_only(self):
        signals = [_signal(float(i + 1), 0.3 if i else 0.0, {"engines_running": 0.3})
                   for i in range(12)]
        off = self._replay_plugin(replay_enabled=False, seed=11)
        on = self._replay_plugin(replay_enabled=True, replay_interval=0.0, seed=11)
        for signal in signals:
            off.observe({}, signal)
            on.observe({}, signal)
        self.assertEqual(off.state["updates"], on.state["updates"])
        self.assertEqual(off.state["best"], on.state["best"])
        self.assertEqual(off._theta, on._theta)
        self.assertEqual(off._critic, on._critic)
        self.assertEqual(on.state["replay"]["recorded"], len(signals))
        self.assertFalse(off.state["replay"]["enabled"])


class PluginCheckpointFlowTests(_ReplayTestCase):
    def _theta_snapshot(self, plugin):
        return [row[:] for row in plugin._theta]

    def _assert_theta_matches(self, plugin, theta_payload):
        for row, saved_row in zip(plugin._theta, theta_payload):
            for value, saved in zip(row, saved_row):
                self.assertAlmostEqual(value, saved, places=5)

    def test_checkpoint_written_at_rolling_high_and_restored_on_collapse(self):
        plugin = self._replay_plugin(rollout_window=4, restore_drop_pct=0.35)
        plugin._now = lambda: 50.0
        for i in range(4):
            plugin.observe({}, _signal(float(i + 1), 1.0, {"engines_running": 0.3}))
        snap = plugin.state
        self.assertTrue(snap["best_checkpoint"]["available"])
        self.assertEqual(snap["best_checkpoint"]["reward"], 1.0)
        self.assertEqual(snap["replay"]["best_reward"], 1.0)
        self.assertEqual(snap["replay"]["rolling_reward"], 1.0)
        self.assertEqual(snap["rollout"]["count"], 4)
        self.assertEqual(snap["rollout"]["best_reward"], 1.0)
        best_path = snap["best_checkpoint"]["path"]
        self.assertTrue(Path(best_path).is_file())
        envelope = er.load_checkpoint(best_path)
        self.assertEqual(envelope["reward"], 1.0)
        self.assertEqual(envelope["updates"], 4)
        checkpoint_theta = envelope["state"]["theta"]

        # Two collapsed ticks: window [1,1,1,0.1] = 0.775, then [1,1,0.1,0.1] = 0.55.
        plugin.observe({}, _signal(10.0, 0.1, {"engines_running": 0.1}))
        self.assertEqual(plugin.state["replay"]["restored"], 0)
        plugin.observe({}, _signal(11.0, 0.1, {"engines_running": 0.1}))
        snap = plugin.state
        self.assertEqual(snap["replay"]["restored"], 1)
        self.assertEqual(snap["best_checkpoint"]["restored"], 1)
        self.assertEqual(snap["best_checkpoint"]["last_result"], "restored")
        self.assertEqual(snap["replay"]["restored"], 1)
        self.assertEqual(snap["updates"], 6)               # counters never rewind
        self.assertEqual(snap["rollout"]["count"], 0)      # rollout restarts
        self.assertEqual(snap["rollout"]["rewards"], [])
        self._assert_theta_matches(plugin, checkpoint_theta)
        self.assertTrue(Path(best_path).is_file())
        self.assertEqual(er.load_checkpoint(best_path)["reward"], 1.0)
        json.dumps(plugin.state, allow_nan=False)

    def test_previous_copy_rotated_and_restore_falls_back_to_prev_when_best_corrupt(self):
        plugin = self._replay_plugin(rollout_window=2, restore_drop_pct=0.35)
        plugin._now = lambda: 10.0
        plugin.observe({}, _signal(1.0, 1.0, {"engines_running": 0.3}))
        plugin.observe({}, _signal(2.0, 1.0, {"engines_running": 0.3}))
        self.assertEqual(plugin.state["best_checkpoint"]["reward"], 1.0)
        plugin.observe({}, _signal(3.0, 3.0, {"cracks": 3.0}))
        self.assertEqual(plugin.state["best_checkpoint"]["reward"], 2.0)
        plugin.observe({}, _signal(4.0, 3.0, {"cracks": 3.0}))
        snap = plugin.state
        self.assertEqual(snap["best_checkpoint"]["reward"], 3.0)
        self.assertEqual(snap["best_checkpoint"]["prev_reward"], 2.0)
        best_path = snap["best_checkpoint"]["path"]
        prev_path = snap["best_checkpoint"]["prev_path"]
        self.assertEqual(er.load_checkpoint(best_path)["reward"], 3.0)
        prev_envelope = er.load_checkpoint(prev_path)
        self.assertEqual(prev_envelope["reward"], 2.0)
        self.assertNotEqual(self._theta_snapshot(plugin), prev_envelope["state"]["theta"])

        # Lose the best file: the collapse restores from the previous copy.
        Path(best_path).write_text("{truncated", encoding="utf-8")
        plugin.observe({}, _signal(5.0, 0.0))
        snap = plugin.state
        self.assertEqual(snap["replay"]["restored"], 1)
        self._assert_theta_matches(plugin, prev_envelope["state"]["theta"])
        # A new high after the restore keeps the good prev copy (never rotates
        # the corrupt best over it) and writes a fresh best.
        plugin.observe({}, _signal(6.0, 9.0))
        plugin.observe({}, _signal(7.0, 9.0))
        self.assertEqual(er.load_checkpoint(prev_path)["reward"], 2.0)
        self.assertEqual(er.load_checkpoint(best_path)["reward"], 9.0)

    def test_in_memory_checkpoint_restores_without_touching_disk(self):
        plugin = self._replay_plugin(persist=False, rollout_window=2, restore_drop_pct=0.35)
        plugin._now = lambda: 5.0
        plugin.observe({}, _signal(1.0, 1.0, {"engines_running": 0.3}))
        plugin.observe({}, _signal(2.0, 1.0, {"engines_running": 0.3}))
        self.assertTrue(plugin.state["best_checkpoint"]["available"])
        self.assertEqual(plugin.state["best_checkpoint"]["reward"], 1.0)
        plugin.observe({}, _signal(3.0, 0.1, {"engines_running": 0.1}))
        self.assertEqual(plugin.state["replay"]["restored"], 1)
        self.assertEqual(list(Path(self.tmpdir).iterdir()), [])
        json.dumps(plugin.state, allow_nan=False)

    def test_checkpoint_meta_and_replay_survive_restart(self):
        plugin = self._replay_plugin(rollout_window=2)
        plugin._now = lambda: 8.0
        plugin.observe({}, _signal(1.0, 2.0, {"engines_running": 0.3}))
        plugin.observe({}, _signal(2.0, 2.0, {"engines_running": 0.3}))
        self.assertEqual(plugin.state["best_checkpoint"]["reward"], 2.0)
        plugin.on_stop()
        second = self._replay_plugin(rollout_window=2)
        snap = second.state
        self.assertEqual(snap["best_checkpoint"]["reward"], 2.0)
        self.assertTrue(snap["best_checkpoint"]["available"])
        self.assertEqual(snap["replay"]["best_reward"], 2.0)
        self.assertEqual(snap["rollout"]["count"], 0)
        self.assertEqual(snap["replay"]["size"], 2)
        self.assertEqual(snap["updates"], 2)


class SnapshotRegressionTests(_ReplayTestCase):
    def test_existing_snapshot_fields_survive_alongside_replay_fields(self):
        plugin = self._replay_plugin()
        plugin.observe({}, _signal(1.0, 0.3, {"engines_running": 0.3}))
        snap = plugin.state
        for key in ("actors", "value", "advantage", "updates", "lr", "gamma",
                    "epsilon", "best", "top", "probs", "moves", "reward",
                    "acted", "last_act", "updated", "summary"):
            self.assertIn(key, snap)
        self.assertIsInstance(snap["best"], str)
        self.assertIn(snap["best"], MOVES)
        self.assertEqual(len(snap["actors"]), 3)
        self.assertTrue(snap["summary"].startswith("A3C upd 1"))
        self.assertEqual(len(snap["probs"]), len(MOVES))

    def test_replay_state_is_not_shared_mutable_with_snapshot(self):
        plugin = self._replay_plugin()
        plugin.observe({}, _signal(1.0, 0.3, {"engines_running": 0.3}))
        first = plugin.state["replay"]
        plugin.observe({}, _signal(2.0, 0.3, {"engines_running": 0.3}))
        self.assertEqual(first["recorded"], 1)
        self.assertEqual(plugin.state["replay"]["recorded"], 2)


if __name__ == "__main__":
    unittest.main()
