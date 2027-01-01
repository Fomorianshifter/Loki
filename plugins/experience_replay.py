"""Experience replay, prioritized sampling and best-brain checkpoints.

Stdlib-only companion to plugins/companion_brain.py.  The companion brain
records one transition per A2C-brain reward tick:

    {ts, reward, raw_reward, terms, action, actor, context, next_context,
     value, advantage, updates, id, priority, rare}

to a bounded JSONL file (replay_path, replay_capacity records; the oldest
record is evicted first).  Every write goes through a temp file in the same
directory followed by os.replace so a crash never leaves half a line, and a
reload never sees a partial file.  On load, unreadable lines are skipped and
the file is rewritten clean (corrupt file recovery).

Prioritized sampling (sample / sample_batch):
weight = priority ** alpha, where

    priority = 1 + reward_weight * max(0, reward) + rare_boost * rare_score

and rare_score sums the positive reward terms whose name contains one of
RARE_TERM_HINTS: "crack", "flipper", "mimikatz" or "cred" (captures, Flipper
actions, Mimikatz credentials), plus the reward itself when it reaches
rare_reward_threshold.  Records are term-agnostic: the full numeric terms
dict and the context vector are stored as given, unknown or missing terms are
fine, and new A2C-brain terms (curiosity, krawl hits, ...) need no code change.
Routine scan ticks stay near weight 1; a capture or Flipper event is replayed
many times more often.  `prioritized=False` (config `replay_prioritized = false`)
turns sampling uniform: priorities are still recorded, but every row weighs
the same.

Best-brain checkpoints (BestBrainCheckpoint): the rolling mean reward over
the last rollout_window ticks is tracked; a new high writes a checkpoint of
the brain (theta, critic, move stats, actor counters) and the previous best
copy is rotated to prev_path first, so the only copy is never overwritten.
When the rolling reward later falls more than restore_drop_pct below the
best (0.35 = 35%; values above 1 are read as percent), observe() reports
"restore" and the plugin restores the best checkpoint, falling back to the
previous copy when the best file is unreadable.

Module-level helpers: record_transition, sample_batch, replay_batch,
save_checkpoint, load_checkpoint, best_checkpoint.
"""

import json
import logging
import math
import os
import random
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

logger = logging.getLogger("loki.plugins.experience_replay")

CHECKPOINT_VERSION = 1
CHECKPOINT_KIND = "loki.companion_brain.checkpoint"
# Any reward-term name containing one of these is a rare, replay-worthy event.
RARE_TERM_HINTS = ("crack", "flipper", "mimikatz", "cred")

DEFAULTS = {
    "replay_capacity": 500,
    "replay_alpha": 1.0,
    "replay_rare_boost": 3.0,
    "replay_reward_weight": 1.0,
    "replay_rare_reward_threshold": 1.0,
    "rollout_window": 20,
    "restore_drop_pct": 0.35,
}


def _as_float(value, default=0.0):
    if isinstance(value, bool):
        return float(default)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default)
    return number if math.isfinite(number) else float(default)


def _as_int(value, default=0):
    if isinstance(value, bool):
        return int(default)
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return int(default)


def _clamp(value, low, high):
    if value < low:
        return low
    if value > high:
        return high
    return value


def _as_bool(value, default=True):
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
        return bool(default)
    if value is None:
        return bool(default)
    return bool(value)


def default_replay_path():
    """~/.local/share/loki/experience_replay.jsonl (honours XDG_DATA_HOME)."""
    xdg_data = os.environ.get("XDG_DATA_HOME", "")
    if xdg_data:
        return str(Path(xdg_data) / "loki" / "experience_replay.jsonl")
    return str(Path.home() / ".local" / "share" / "loki" / "experience_replay.jsonl")


def _prev_path_for(best_path):
    path = Path(str(best_path))
    name = path.name
    stem = name[:-5] if name.lower().endswith(".json") else name
    return str(path.with_name(stem + ".prev.json"))


def default_checkpoint_paths(state_path):
    """(best, previous) checkpoint paths derived from the brain state path."""
    path = Path(os.path.expanduser(str(state_path or "~/.local/share/loki/companion_brain.json")))
    name = path.name
    stem = name[:-5] if name.lower().endswith(".json") else name
    best = path.with_name(stem + ".best.json")
    prev = path.with_name(stem + ".best.prev.json")
    return str(best), str(prev)


def normalize_drop_pct(value):
    """Fraction in [0, 0.99]; values above 1 are read as percent (35 -> 0.35)."""
    number = _as_float(value, DEFAULTS["restore_drop_pct"])
    if number < 0.0:
        return DEFAULTS["restore_drop_pct"]
    if number > 1.0:
        number = number / 100.0
    if number >= 1.0:
        number = 0.99
    return number


def rare_terms(terms, reward=None, threshold=DEFAULTS["replay_rare_reward_threshold"]):
    """(score, names) for rare high-reward, capture, Flipper or credential terms."""
    score = 0.0
    names = []
    if isinstance(terms, dict):
        for key, value in terms.items():
            text = str(key).lower()
            if any(hint in text for hint in RARE_TERM_HINTS):
                number = _as_float(value, 0.0)
                if number > 0.0:
                    score += number
                    names.append(str(key)[:48])
    if reward is not None and threshold is not None:
        number = _as_float(reward, 0.0)
        if _as_float(threshold, 0.0) >= 0.0 and number > 0.0 and number >= _as_float(threshold, 0.0):
            score += number
            names.append("reward")
    return score, names


def compute_priority(reward, terms, reward_weight=None, rare_boost=None,
                     threshold=None):
    """(priority, rare names) for one transition."""
    rw = max(0.0, _as_float(DEFAULTS["replay_reward_weight"] if reward_weight is None else reward_weight, 1.0))
    rb = max(0.0, _as_float(DEFAULTS["replay_rare_boost"] if rare_boost is None else rare_boost, 3.0))
    th = _as_float(DEFAULTS["replay_rare_reward_threshold"] if threshold is None else threshold, 1.0)
    reward_value = _as_float(reward, 0.0)
    rare_score, names = rare_terms(terms, reward_value, th)
    priority = 1.0 + rw * max(0.0, reward_value) + rb * rare_score
    return priority, names


def _clean_terms(terms):
    out = {}
    if isinstance(terms, dict):
        for index, (key, value) in enumerate(terms.items()):
            if index >= 64:
                break
            if isinstance(value, bool):
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(number):
                continue
            out[str(key)[:48]] = round(number, 6)
    return out


def _clean_vector(vector, limit=32):
    if not isinstance(vector, (list, tuple)):
        return []
    out = []
    for value in list(vector)[:limit]:
        out.append(round(_clamp(_as_float(value, 0.0), -1e6, 1e6), 6))
    return out


def _clean_ts(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return round(number, 3)


def _normalize_entry(entry):
    raw = entry if isinstance(entry, dict) else {}
    reward = _as_float(raw.get("reward"), 0.0)
    ts = _clean_ts(raw.get("ts"))
    record = {
        "ts": ts if ts is not None else round(time.time(), 3),
        "reward": round(reward, 6),
        "terms": _clean_terms(raw.get("terms")),
        "action": str(raw.get("action", "") or "")[:32],
        "actor": str(raw.get("actor", "") or "")[:16],
        "context": _clean_vector(raw.get("context")),
        "next_context": _clean_vector(raw.get("next_context")),
        "advantage": round(_as_float(raw.get("advantage"), 0.0), 4),
        "updates": max(0, _as_int(raw.get("updates"), 0)),
    }
    value = raw.get("value")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if math.isfinite(float(value)):
            record["value"] = round(float(value), 4)
    if "raw_reward" in raw:
        record["raw_reward"] = round(_as_float(raw.get("raw_reward"), reward), 6)
    return record


def _atomic_write_text(path, text):
    """Write text to path via temp file + os.replace; True on success."""
    target = Path(os.path.expanduser(str(path)))
    tmp_name = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix="." + target.name + ".", suffix=".tmp", dir=str(target.parent)
        )
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp_name, str(target))
        tmp_name = None
        return True
    except Exception:
        logger.debug("[ExperienceReplay] atomic write failed for %s", target, exc_info=True)
        return False
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


class ExperienceReplay:
    """Bounded JSONL transition store with prioritized sampling."""

    def __init__(self, path=None, capacity=None, alpha=None, rare_boost=None,
                 reward_weight=None, rare_reward_threshold=None, persist=True,
                 rng=None, prioritized=True):
        self.path = str(path) if path else default_replay_path()
        self.capacity = max(1, _as_int(
            DEFAULTS["replay_capacity"] if capacity is None else capacity,
            DEFAULTS["replay_capacity"],
        ))
        self.alpha = _clamp(_as_float(
            DEFAULTS["replay_alpha"] if alpha is None else alpha,
            DEFAULTS["replay_alpha"],
        ), 0.0, 4.0)
        self.rare_boost = max(0.0, _as_float(
            DEFAULTS["replay_rare_boost"] if rare_boost is None else rare_boost,
            DEFAULTS["replay_rare_boost"],
        ))
        self.reward_weight = max(0.0, _as_float(
            DEFAULTS["replay_reward_weight"] if reward_weight is None else reward_weight,
            DEFAULTS["replay_reward_weight"],
        ))
        self.rare_reward_threshold = _as_float(
            DEFAULTS["replay_rare_reward_threshold"]
            if rare_reward_threshold is None else rare_reward_threshold,
            DEFAULTS["replay_rare_reward_threshold"],
        )
        self.persist = bool(persist)
        self.prioritized = _as_bool(prioritized, True)
        if isinstance(rng, random.Random):
            self._rng = rng
        elif rng is not None:
            self._rng = random.Random(rng)
        else:
            self._rng = random.Random()
        self._lock = threading.RLock()
        self.records = []
        self.recorded = 0
        self.replayed = 0
        self.recovered = 0
        self.last_batch = None
        self.last_replayed_ts = None
        self._next_id = 1
        if self.persist:
            self.load()

    # persistence -------------------------------------------------------

    def load(self):
        """Read the JSONL file; skip corrupt lines and rewrite clean."""
        with self._lock:
            self.records = []
            if not self.persist:
                return 0
            path = Path(self.path)
            try:
                if not path.is_file():
                    return 0
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                logger.debug("[ExperienceReplay] unreadable replay file %s", self.path, exc_info=True)
                return 0
            bad = 0
            kept = []
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except Exception:
                    bad += 1
                    continue
                if not isinstance(data, dict):
                    bad += 1
                    continue
                record = _normalize_entry(data)
                record["id"] = max(1, _as_int(data.get("id"), len(kept) + 1))
                stored = data.get("priority")
                if (
                    isinstance(stored, (int, float))
                    and not isinstance(stored, bool)
                    and math.isfinite(float(stored))
                    and float(stored) > 0.0
                ):
                    record["priority"] = round(float(stored), 4)
                else:
                    record["priority"] = round(compute_priority(
                        record["reward"], record["terms"], self.reward_weight,
                        self.rare_boost, self.rare_reward_threshold,
                    )[0], 4)
                if not isinstance(stored, (int, float)) or isinstance(stored, bool):
                    record["rare"] = compute_priority(
                        record["reward"], record["terms"], self.reward_weight,
                        self.rare_boost, self.rare_reward_threshold,
                    )[1][:8]
                else:
                    rare = data.get("rare")
                    record["rare"] = (
                        [str(item)[:32] for item in rare[:8]]
                        if isinstance(rare, list) else []
                    )
                kept.append(record)
            total_valid = len(kept)
            if len(kept) > self.capacity:
                kept = kept[-self.capacity:]
            self.records = kept
            self.recovered += bad
            self._next_id = max([record["id"] for record in self.records] or [0]) + 1
            if bad or total_valid > len(kept):
                self._write()
            return len(self.records)

    def _write(self):
        if not self.persist:
            return True
        text = "".join(
            json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n"
            for record in self.records
        )
        return _atomic_write_text(self.path, text)

    # recording ---------------------------------------------------------

    def record(self, entry):
        """Append one transition, evict the oldest past capacity, save."""
        with self._lock:
            record = _normalize_entry(entry)
            record["id"] = self._next_id
            self._next_id += 1
            priority, names = compute_priority(
                record["reward"], record["terms"], self.reward_weight,
                self.rare_boost, self.rare_reward_threshold,
            )
            record["priority"] = round(priority, 4)
            record["rare"] = names[:8]
            self.records.append(record)
            self.recorded += 1
            while len(self.records) > self.capacity:
                self.records.pop(0)
            if self.persist:
                self._write()
            return record

    def record_transition(self, reward, terms=None, action="", actor="",
                          context=None, next_context=None, value=None,
                          advantage=None, updates=0, ts=None, raw_reward=None):
        entry = {
            "ts": ts if ts is not None else time.time(),
            "reward": reward,
            "terms": terms if isinstance(terms, dict) else {},
            "action": action,
            "actor": actor,
            "context": context if isinstance(context, list) else [],
            "next_context": next_context if isinstance(next_context, list) else (context or []),
            "advantage": advantage if advantage is not None else 0.0,
            "updates": updates,
        }
        if value is not None:
            entry["value"] = value
        if raw_reward is not None:
            entry["raw_reward"] = raw_reward
        return self.record(entry)

    # prioritized sampling ---------------------------------------------

    def _weights(self, pool):
        # prioritized=False is a plain uniform replay: every row weighs 1.0.
        if not self.prioritized:
            return [1.0] * len(pool)
        return [max(1e-6, _as_float(record.get("priority"), 1.0)) ** self.alpha for record in pool]

    def sample(self, n=4, rng=None):
        """Weighted sampling without replacement (priority ** alpha)."""
        with self._lock:
            pool = list(self.records)
        if not pool:
            return []
        count = max(0, min(_as_int(n, 4), len(pool)))
        if count <= 0:
            return []
        generator = rng if isinstance(rng, random.Random) else self._rng
        picked = []
        while len(picked) < count and pool:
            weights = self._weights(pool)
            total = sum(weights)
            roll = generator.random() * total
            acc = 0.0
            index = len(pool) - 1
            for position, weight in enumerate(weights):
                acc += weight
                if roll < acc:
                    index = position
                    break
            picked.append(pool.pop(index))
        return picked

    def mark_batch(self, batch, now=None, mean_reward=None):
        with self._lock:
            size = len(batch)
            self.replayed += size
            ts = round(now if now is not None else time.time(), 3)
            if mean_reward is None:
                mean_reward = (
                    sum(_as_float(record.get("reward"), 0.0) for record in batch) / size
                    if size else 0.0
                )
            info = {
                "ts": ts,
                "size": size,
                "ids": [record.get("id") for record in batch][:32],
                "mean_reward": round(_as_float(mean_reward, 0.0), 4),
                "rare": sum(1 for record in batch if record.get("rare")),
                "actions": [str(record.get("action", "") or "")[:32] for record in batch][:32],
            }
            self.last_batch = info
            self.last_replayed_ts = ts
            return info

    def state(self):
        return {
            "enabled": True,
            "size": len(self.records),
            "capacity": self.capacity,
            "recorded": self.recorded,
            "replayed": self.replayed,
            "last_batch": dict(self.last_batch) if isinstance(self.last_batch, dict) else None,
            "path": self.path,
        }


def _parse_envelope(text):
    try:
        envelope = json.loads(text)
    except Exception:
        return None
    if not isinstance(envelope, dict):
        return None
    if envelope.get("kind") != CHECKPOINT_KIND:
        return None
    if not isinstance(envelope.get("state"), dict):
        return None
    reward = envelope.get("reward")
    if isinstance(reward, bool) or not isinstance(reward, (int, float)):
        return None
    if not math.isfinite(float(reward)):
        return None
    return envelope


class BestBrainCheckpoint:
    """Rolling-reward best-brain checkpoints with rotation and auto-restore."""

    def __init__(self, path=None, prev_path=None, window=None, drop_pct=None,
                 persist=True):
        if not path:
            path = default_checkpoint_paths("~/.local/share/loki/companion_brain.json")[0]
        self.path = str(path)
        self.prev_path = str(prev_path) if prev_path else _prev_path_for(self.path)
        self.window = max(1, _as_int(
            DEFAULTS["rollout_window"] if window is None else window,
            DEFAULTS["rollout_window"],
        ))
        self.drop_fraction = normalize_drop_pct(
            DEFAULTS["restore_drop_pct"] if drop_pct is None else drop_pct
        )
        self.persist = bool(persist)
        self.rewards = deque(maxlen=self.window)
        self.best_reward = None
        self.best_ts = None
        self.best_updates = None
        self.prev_reward = None
        self.restored = 0
        self.last_restore_ts = None
        self._mem_best = None
        self._mem_prev = None
        self._lock = threading.RLock()
        self.load_meta()

    # rolling window ----------------------------------------------------

    def rolling(self):
        with self._lock:
            if not self.rewards:
                return None
            return round(sum(self.rewards) / float(len(self.rewards)), 6)

    def observe(self, reward):
        """"checkpoint" on a new rolling high, "restore" on a collapse."""
        with self._lock:
            value = _as_float(reward, 0.0)
            self.rewards.append(value)
            if len(self.rewards) < self.window:
                return None
            rolling = sum(self.rewards) / float(len(self.rewards))
            if self.best_reward is None or rolling > self.best_reward + 1e-12:
                return "checkpoint"
            if self.best_reward > 0.0 and rolling < self.best_reward * (1.0 - self.drop_fraction):
                return "restore"
            return None

    # checkpoint files --------------------------------------------------

    def write_checkpoint(self, payload, reward=None, updates=None, now=None):
        """Save payload as the new best; the old best is rotated to prev."""
        with self._lock:
            rolling = self.rolling() if reward is None else _as_float(reward, 0.0)
            if rolling is None:
                rolling = 0.0
            envelope = {
                "version": CHECKPOINT_VERSION,
                "kind": CHECKPOINT_KIND,
                "reward": round(float(rolling), 6),
                "updates": max(0, _as_int(updates, 0)),
                "ts": round(now if now is not None else time.time(), 3),
                "state": payload,
            }
            old_best = self.best_reward
            if self.persist:
                ok = self._rotate_write(envelope)
            else:
                self._mem_prev = self._mem_best
                self._mem_best = envelope
                ok = True
            if ok:
                self.prev_reward = old_best
                self.best_reward = float(envelope["reward"])
                self.best_ts = envelope["ts"]
                self.best_updates = envelope["updates"]
            return ok

    def _rotate_write(self, envelope):
        best_path = Path(self.path)
        old_text = None
        try:
            if best_path.is_file():
                old_text = best_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            old_text = None
        if old_text is not None and _parse_envelope(old_text) is not None:
            _atomic_write_text(self.prev_path, old_text)
        text = json.dumps(envelope, separators=(",", ":"))
        return _atomic_write_text(self.path, text)

    def _read_file(self, path):
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        return _parse_envelope(text)

    def read_best(self):
        """Best checkpoint envelope; falls back to the previous copy."""
        with self._lock:
            if not self.persist:
                if isinstance(self._mem_best, dict):
                    return dict(self._mem_best)
                if isinstance(self._mem_prev, dict):
                    return dict(self._mem_prev)
                return None
            envelope = self._read_file(self.path)
            if envelope is not None:
                return envelope
            return self._read_file(self.prev_path)

    def read_prev(self):
        with self._lock:
            if not self.persist:
                return dict(self._mem_prev) if isinstance(self._mem_prev, dict) else None
            return self._read_file(self.prev_path)

    def load_meta(self):
        """Pick up best/previous reward metadata from disk."""
        if not self.persist:
            return
        with self._lock:
            envelope = self._read_file(self.path)
            if envelope is not None:
                self.best_reward = float(envelope["reward"])
                self.best_ts = envelope.get("ts") if isinstance(envelope.get("ts"), (int, float)) else None
                self.best_updates = _as_int(envelope.get("updates"), 0)
            previous = self._read_file(self.prev_path)
            if previous is not None:
                self.prev_reward = float(previous["reward"])
                if envelope is None:
                    self.best_reward = float(previous["reward"])

    def mark_restored(self, now=None):
        with self._lock:
            self.restored += 1
            self.last_restore_ts = round(now if now is not None else time.time(), 3)
            self.rewards.clear()

    def reset_rollout(self):
        with self._lock:
            self.rewards.clear()

    def snapshot(self):
        with self._lock:
            rolling = self.rolling()
            available = (
                self.best_reward is not None
                or self.prev_reward is not None
                or isinstance(self._mem_best, dict)
                or isinstance(self._mem_prev, dict)
            )
            return {
                "window": self.window,
                "count": len(self.rewards),
                "reward": round(float(rolling), 6) if rolling is not None else 0.0,
                "best_reward": round(float(self.best_reward), 6) if self.best_reward is not None else 0.0,
                "drop_pct": round(self.drop_fraction, 4),
                "restored": int(self.restored),
                "last_restore_ts": self.last_restore_ts,
                "rewards": [round(float(value), 4) for value in self.rewards],
                "prev_reward": round(float(self.prev_reward), 6) if self.prev_reward is not None else 0.0,
                "path": self.path,
                "prev_path": self.prev_path,
                "best_ts": self.best_ts,
                "best_updates": self.best_updates,
                "available": bool(available),
            }


# ---------------------------------------------------------------------------
# Module-level conveniences (also the public names other modules look for)

def record_transition(replay, reward, terms=None, action="", actor="",
                      context=None, next_context=None, value=None,
                      advantage=None, updates=0, ts=None, raw_reward=None):
    return replay.record_transition(
        reward, terms=terms, action=action, actor=actor, context=context,
        next_context=next_context, value=value, advantage=advantage,
        updates=updates, ts=ts, raw_reward=raw_reward,
    )


def sample_batch(replay, batch_size=4, rng=None):
    return replay.sample(batch_size, rng)


def replay_batch(replay, batch_size=4, rng=None, now=None):
    batch = replay.sample(batch_size, rng)
    if not batch:
        return [], None
    info = replay.mark_batch(batch, now=now)
    return batch, info


def save_checkpoint(path, payload, reward=0.0, updates=0, now=None):
    """Atomically write one checkpoint envelope to path."""
    envelope = {
        "version": CHECKPOINT_VERSION,
        "kind": CHECKPOINT_KIND,
        "reward": round(_as_float(reward, 0.0), 6),
        "updates": max(0, _as_int(updates, 0)),
        "ts": round(now if now is not None else time.time(), 3),
        "state": payload,
    }
    return _atomic_write_text(path, json.dumps(envelope, separators=(",", ":")))


def load_checkpoint(path):
    """Read a checkpoint envelope; None when missing or corrupt."""
    try:
        text = Path(os.path.expanduser(str(path))).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return _parse_envelope(text)


def best_checkpoint(checkpoint):
    """Best checkpoint envelope from a BestBrainCheckpoint (prev fallback)."""
    return checkpoint.read_best()
