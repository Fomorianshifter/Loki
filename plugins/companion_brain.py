"""A3C companion brain for Loki: little actor bots that try moves and learn
from the A2C brain's reward.

The theme companion (plugins/companions.py) is voiced by whichever little
actor bot is most confident about its move, and the scene draws those bots as
dots around the companion nameplate (loki_ui.py).  This module is the
learner behind them.

How it learns (a miniature asynchronous advantage actor-critic, stdlib only):

* the A2C brain (plugins/a2c_brain.py) publishes
  shared_state["reward_signal"] = {"total", "pre_clamp", "terms", "ts"}
  on every reward tick (about every 3 s) and calls observe(shared, signal);
* a shared linear softmax policy theta over the 8 moves in MOVES is read in a
  small context built from the reward terms (bias, cracks, engines up,
  engines running, pet, discovery, helper);
* a shared linear critic V(x) = w . x predicts the reward, so the one-step
  advantage is the TD error delta = r + gamma * V(x') - V(x), clipped to
  +/- advantage_clip;
* each of the actors little bots adds its own specialty prior and its own
  exploration rate (epsilon spread 0.5x .. 1.0x), samples a move, and when
  the next reward lands pushes one advantage-weighted policy-gradient step
  into the shared theta, then picks its next move.  Several actor learners,
  one shared policy and critic: A3C in miniature;
* the reward that pays the bots is the A2C brain's own per-tick reward
  (cracks, engines up/running, discovery, pet, metasploit actions, ...), so
  moves that keep company with captures get picked more often.

Moves (MOVES): crack, sweep, wake, krawl, strike, feed, play, watch.
When the top-weighted bot suggests a move and the cooldown has passed, the
brain really does it: feed/play go through shared_state["pet_action"]
("feed"|"play") (or append to shared_state["pet_actions"]); sweep, wake,
strike and crack fire the control plane's shared_state["control_action"]
("scan"|"fix"|"msf"|"crack", source="companion") when that hook exists
(plugins/loki_controls.py).  krawl and watch stay spoken quips, as does any
move whose hook is missing.

Publication (shared_state["companion_brain"], also self.state):

    {
      "actors": [{"id", "name", "weight", "probs", "last_action", "tries",
                  "wins", "bonus", "suggestion", "epsilon"}],
      "value": V(x), "advantage": clipped TD error, "delta": raw TD error,
      "updates": int, "lr": float, "gamma": float, "epsilon": float,
      "best": move id, "top": actor id, "probs": [shared policy probs],
      "summary": "A3C upd 12 · best feed · top Snack 21%",
      "moves": [...], "reward": last scaled reward, "acted": int,
      "last_act": {action, actor, name, ts, ok, via} | None,
      "updated": epoch float,
    }

weight is how much probability the bot gave its own move, so the companion
voices the max-weight bot and the scene highlights its dot.  updates is the
"A3C upd N" counter.  best is the move with the best shrunk mean advantage
(adv / (n + 3); falls back to the policy's favourite move).  summary is the
one-line tools-tile text ("A3C upd N · best <move> · top <bot> <pct>%").

Config ([plugins.companion_brain], every key optional):

    enabled        = true
    lr             = 0.05      # shared policy step size
    gamma          = 0.97      # discount for the critic
    actors         = 3         # little bots (1..8); 2-3 keeps the Pi's RAM in check
    epsilon        = 0.2       # exploration; bots get 0.5x .. 1.0x of it
    reward_scale   = 1.0       # multiply the A2C brain reward
    temperature    = 1.0       # softmax temperature of the policy
    advantage_clip = 3.0       # clamp on the TD error used for updates
    critic_lr      = null      # null = 2 x lr
    weight_limit   = 8.0       # bound on every policy/critic weight
    specialty      = 1.0       # scale of the per-bot move priors
    act            = true      # let the top bot really do its move (pet/control)
    act_seconds    = 15.0      # minimum seconds between those acts
    max_queue      = 8         # never grow shared_state["pet_actions"] past this
    persist        = true
    state_path     = "~/.local/share/loki/companion_brain.json"
    save_every     = 10        # updates between atomic saves
    seed           = null      # int for reproducible sampling
    # Experience replay + best-brain checkpoint (plugins/experience_replay.py);
    # every key is optional and safe when absent.
    replay_enabled   = true    # record transitions, sample batches, checkpoint
    replay_path      = "~/.local/share/loki/experience_replay.jsonl"
    replay_capacity  = 500     # JSONL records kept; oldest evicted first
    replay_batch_size = 4      # transitions per offline mini-batch
    replay_interval  = 30.0    # seconds between batches (0 = record only)
    replay_idle_seconds = 0.0  # >0: only replay while idle this long
    replay_alpha     = 1.0     # sampling weight = priority ** alpha
    replay_prioritized = true  # false: uniform sampling (alpha ignored)
    replay_rare_boost = 3.0    # boost for cracks / flipper / high rewards
    replay_reward_weight = 1.0
    replay_rare_reward_threshold = 1.0
    rollout_window   = 20      # ticks in the rolling reward window
    restore_drop_pct = 0.35    # restore best when rolling drops this far
    checkpoint_best  = true    # write + restore the best-brain checkpoint
    checkpoint_path  = null    # default: <state>.best.json
    checkpoint_prev_path = null  # default: <state>.best.prev.json

The module also exposes observe(shared, signal) (the hook the A2C brain
calls) and drain(brain_state) (a fallback that reads the brain's
reward_breakdown).  Without an instantiated plugin both are no-ops.
"""

from __future__ import annotations

import importlib
import json
import logging
import math
import os
import random
import tempfile
import threading
import time
from pathlib import Path

try:
    from .base import Plugin
except Exception:  # running without plugins/base.py (Loki core branch)
    class Plugin:  # type: ignore[no-redef]
        def __init__(self, config=None):
            self.config = config if isinstance(config, dict) else {}


logger = logging.getLogger("loki.plugins.companion_brain")

STATE_VERSION = 1
DEFAULT_STATE_PATH = "~/.local/share/loki/companion_brain.json"
MAX_ACTORS = 8
# Shrinkage prior for the "best move" score: mean advantage = adv / (n + 3),
# so a move tried once with a lucky spike cannot outrank the one that keeps
# paying (a crack move chosen 200 times and rewarded beats a one-off).
BEST_PRIOR = 3.0

# Context features read from the A2C brain's reward terms (all normalised to
# roughly [-1, 1]); "bias" lets the policy learn a plain move preference.
FEATURES = (
    "bias",
    "cracks",
    "engines_up",
    "engines_running",
    "pet",
    "discovery",
    "helper",
)
N_FEATURES = len(FEATURES)

# The companion's moves.  feed/play actually run pet actions; the rest are
# spoken suggestions (short quips) the companion can try.
MOVES = ("crack", "sweep", "wake", "krawl", "strike", "feed", "play", "watch")
MOVE_INDEX = {name: index for index, name in enumerate(MOVES)}
N_MOVES = len(MOVES)
ACT_MOVES = {"feed": "feed", "play": "play"}
CONTROL_MOVES = {"crack": "crack", "sweep": "scan", "wake": "fix", "strike": "msf"}
# Moves that can fire a real control (plugins/loki_controls.py' control_action
# callable, when the control plane is installed): sweep -> scan, wake -> fix
# (heal/wake engines), strike -> msf, crack -> crack.  krawl and watch stay
# spoken suggestions.

# Little bot names and the moves each one is born fond of (logit bonus).
ACTOR_NAMES = ("Scout", "Snoop", "Spark", "Snack", "Gizmo", "Pip", "Tinker", "Nibble")
ACTOR_SPECIALTIES = (
    {"sweep": 0.42, "krawl": 0.30},
    {"crack": 0.42, "strike": 0.30},
    {"wake": 0.42, "strike": 0.24},
    {"feed": 0.36, "play": 0.36},
    {"crack": 0.24, "wake": 0.24},
    {"sweep": 0.24, "feed": 0.24},
    {"krawl": 0.24, "strike": 0.24},
    {"play": 0.24, "watch": 0.24},
)

DEFAULTS = {
    "lr": 0.05,
    "gamma": 0.97,
    "actors": 3,
    "epsilon": 0.2,
    "reward_scale": 1.0,
    "temperature": 1.0,
    "advantage_clip": 3.0,
    "critic_lr": None,
    "weight_limit": 8.0,
    "specialty": 1.0,
    "act": True,
    "act_seconds": 15.0,
    "max_queue": 8,
    "persist": True,
    "state_path": DEFAULT_STATE_PATH,
    "save_every": 10,
    "seed": None,
}

# Experience replay / best-brain checkpoint defaults (plugins/experience_replay.py).
# Every [plugins.companion_brain] replay_* / checkpoint key is optional; these
# apply when a key is absent or unusable.
REPLAY_DEFAULTS = {
    "replay_enabled": True,
    "replay_capacity": 500,
    "replay_batch_size": 4,
    "replay_interval": 30.0,
    "replay_idle_seconds": 0.0,
    "replay_alpha": 1.0,
    "replay_prioritized": True,
    "replay_rare_boost": 3.0,
    "replay_reward_weight": 1.0,
    "replay_rare_reward_threshold": 1.0,
    "rollout_window": 20,
    "restore_drop_pct": 0.35,
    "checkpoint_best": True,
}
REPLAY_MODULES = ("plugins.experience_replay", "experience_replay")


# ---------------------------------------------------------------------------
# Small helpers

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


def _truthy(value, default=True):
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


def _clamp(value, low, high):
    if value < low:
        return low
    if value > high:
        return high
    return value


def _softmax(logits, temperature):
    """Numerically safe softmax; falls back to uniform on bad input."""
    temp = _clamp(_as_float(temperature, 1.0), 0.05, 10.0)
    if not logits:
        return []
    top = max(logits)
    exps = []
    for value in logits:
        diff = _clamp((_as_float(value, 0.0) - top) / temp, -60.0, 0.0)
        exps.append(math.exp(diff))
    total = sum(exps)
    if total <= 0.0 or not math.isfinite(total):
        return [1.0 / len(logits)] * len(logits)
    return [value / total for value in exps]


def default_state_path():
    """~/.local/share/loki/companion_brain.json (honours XDG_DATA_HOME)."""
    xdg_data = os.environ.get("XDG_DATA_HOME", "")
    if xdg_data:
        return str(Path(xdg_data) / "loki" / "companion_brain.json")
    return str(Path.home() / ".local" / "share" / "loki" / "companion_brain.json")


def context_features(terms=None):
    """Turn A2C brain reward terms into the small context vector x."""
    table = terms if isinstance(terms, dict) else {}

    def term(key):
        return _as_float(table.get(key, 0.0), 0.0)

    return [
        1.0,
        _clamp(term("cracks") / 3.0, -1.0, 1.0),
        _clamp(term("engines_up") / 0.5, -1.0, 1.0),
        _clamp(term("engines_running") / 0.3, -1.0, 1.0),
        _clamp(term("pet") / 0.5, -1.0, 1.0),
        _clamp(term("discovery") / 1.2, -1.0, 1.0),
        _clamp((term("metasploit_actions") + term("companion")) / 1.0, -1.0, 1.0),
    ]


def suggestion_for(move, ctx=None):
    """Short spoken suggestion (<= 120 chars) for a move and context."""
    c = ctx if isinstance(ctx, dict) else {}
    cracks = max(0, _as_int(c.get("delta_cracks"), 0))
    total = max(0, _as_int(c.get("crack_count"), 0))
    running = max(0, _as_int(c.get("running"), 0))
    if move == "crack":
        if cracks:
            return "bank %d fresh crack%s and chase the next" % (
                cracks, "" if cracks == 1 else "s",
            )
        if total:
            return "potfile holds %d crack%s - hunt the next one" % (
                total, "" if total == 1 else "s",
            )
        return "check the potfile for the next crack"
    if move == "sweep":
        return "sweep the airwaves for fresh handshakes"
    if move == "wake":
        if running:
            return "keep %d engine%s humming and wake the rest" % (
                running, "" if running == 1 else "s",
            )
        return "wake the capture engines"
    if move == "krawl":
        return "read the krawl map for fresh visitors"
    if move == "strike":
        return "hand the newest hash to Metasploit"
    if move == "feed":
        return "drop Loki a snack"
    if move == "play":
        return "take a lap and play with Loki"
    if move == "watch":
        return "hold steady and watch the pack"
    return "try the next move"


# ---------------------------------------------------------------------------
# Module-level hook (a2c_brain imports this module and calls observe())

_ACTIVE = None


def set_active(plugin):
    """Make plugin the instance module-level observe()/drain() feed."""
    global _ACTIVE
    _ACTIVE = plugin


def _clear_active(plugin):
    global _ACTIVE
    if _ACTIVE is plugin:
        _ACTIVE = None


def observe(shared, signal):
    """Hook called by plugins/a2c_brain.py on every reward tick.

    Dispatches to the live plugin instance; a no-op when no plugin has been
    instantiated (e.g. disabled in config or imported for tests only).
    """
    plugin = _ACTIVE
    if plugin is None:
        return None
    return plugin.observe(shared, signal)


def drain(brain_state):
    """Fallback hook: read the A2C brain state's reward_breakdown once."""
    plugin = _ACTIVE
    if plugin is None:
        return None
    return plugin.drain(brain_state)


# ---------------------------------------------------------------------------
# The plugin

class CompanionBrainPlugin(Plugin):
    """A3C companion brain: actor bots + shared softmax policy + critic."""

    name = "companion_brain"

    def __init__(self, config=None):
        super().__init__(config if isinstance(config, dict) else {})
        cfg = self.config if isinstance(self.config, dict) else {}

        self.enabled = _truthy(cfg.get("enabled", True), True)
        self.lr = _clamp(_as_float(cfg.get("lr", DEFAULTS["lr"]), DEFAULTS["lr"]), 0.0, 1.0)
        self.gamma = _clamp(
            _as_float(cfg.get("gamma", DEFAULTS["gamma"]), DEFAULTS["gamma"]), 0.0, 0.999
        )
        self.reward_scale = _clamp(
            _as_float(cfg.get("reward_scale", DEFAULTS["reward_scale"]), 1.0), 0.0, 100.0
        )
        self.temperature = _clamp(
            _as_float(cfg.get("temperature", DEFAULTS["temperature"]), 1.0), 0.05, 10.0
        )
        self.epsilon = _clamp(
            _as_float(cfg.get("epsilon", DEFAULTS["epsilon"]), DEFAULTS["epsilon"]), 0.0, 1.0
        )
        self.advantage_clip = _clamp(
            _as_float(cfg.get("advantage_clip", DEFAULTS["advantage_clip"]), 3.0), 0.1, 50.0
        )
        critic_lr = cfg.get("critic_lr", None)
        if critic_lr is None:
            self.critic_lr = self.lr * 2.0
        else:
            self.critic_lr = _clamp(_as_float(critic_lr, self.lr * 2.0), 0.0, 1.0)
        self.weight_limit = _clamp(
            _as_float(cfg.get("weight_limit", DEFAULTS["weight_limit"]), 8.0), 1.0, 100.0
        )
        # The critic needs more headroom than the policy: a steady reward of
        # r per tick is worth r / (1 - gamma) (e.g. 3 / 0.1 = 30).
        self.critic_limit = self.weight_limit * 4.0
        self.specialty = _clamp(
            _as_float(cfg.get("specialty", DEFAULTS["specialty"]), 1.0), 0.0, 3.0
        )
        self.act = _truthy(cfg.get("act", DEFAULTS["act"]), True)
        self.act_seconds = max(
            0.0, _as_float(cfg.get("act_seconds", DEFAULTS["act_seconds"]), 15.0)
        )
        self.max_queue = max(1, _as_int(cfg.get("max_queue", DEFAULTS["max_queue"]), 8))
        self.persist = _truthy(cfg.get("persist", DEFAULTS["persist"]), True)
        state_path = cfg.get("state_path", None)
        self.state_path = str(state_path) if state_path else default_state_path()
        self.save_every = max(1, _as_int(cfg.get("save_every", DEFAULTS["save_every"]), 10))
        seed = cfg.get("seed", None)
        self.seed = None if seed is None else _as_int(seed, 0)

        # Experience replay + best-brain checkpoint settings (all optional;
        # REPLAY_DEFAULTS apply when a replay_* / checkpoint key is absent).
        replay_toggle = cfg.get(
            "replay_enabled", cfg.get("replay", REPLAY_DEFAULTS["replay_enabled"])
        )
        self.replay_enabled = _truthy(replay_toggle, True)
        self.replay_capacity = max(1, _as_int(
            cfg.get("replay_capacity", cfg.get("replay_max", REPLAY_DEFAULTS["replay_capacity"])),
            REPLAY_DEFAULTS["replay_capacity"],
        ))
        self.replay_batch_size = max(0, _as_int(
            cfg.get("replay_batch_size", cfg.get("replay_batch", REPLAY_DEFAULTS["replay_batch_size"])),
            REPLAY_DEFAULTS["replay_batch_size"],
        ))
        self.replay_interval = max(0.0, _as_float(
            cfg.get("replay_interval", REPLAY_DEFAULTS["replay_interval"]),
            REPLAY_DEFAULTS["replay_interval"],
        ))
        idle_cfg = cfg.get(
            "replay_idle_seconds", cfg.get("replay_idle", REPLAY_DEFAULTS["replay_idle_seconds"])
        )
        if isinstance(idle_cfg, bool):
            idle_cfg = 20.0 if idle_cfg else 0.0
        self.replay_idle_seconds = max(
            0.0, _as_float(idle_cfg, REPLAY_DEFAULTS["replay_idle_seconds"])
        )
        self.replay_alpha = _clamp(
            _as_float(cfg.get("replay_alpha", REPLAY_DEFAULTS["replay_alpha"]), 1.0), 0.0, 4.0
        )
        self.replay_prioritized = _truthy(
            cfg.get("replay_prioritized", REPLAY_DEFAULTS["replay_prioritized"]),
            REPLAY_DEFAULTS["replay_prioritized"],
        )
        self.checkpoint_best = _truthy(
            cfg.get("checkpoint_best",
                    cfg.get("best_checkpoint", REPLAY_DEFAULTS["checkpoint_best"])),
            REPLAY_DEFAULTS["checkpoint_best"],
        )
        self.replay_rare_boost = max(
            0.0, _as_float(cfg.get("replay_rare_boost", REPLAY_DEFAULTS["replay_rare_boost"]), 3.0)
        )
        self.replay_reward_weight = max(
            0.0, _as_float(cfg.get("replay_reward_weight", REPLAY_DEFAULTS["replay_reward_weight"]), 1.0)
        )
        self.replay_rare_reward_threshold = _as_float(
            cfg.get("replay_rare_reward_threshold", REPLAY_DEFAULTS["replay_rare_reward_threshold"]),
            REPLAY_DEFAULTS["replay_rare_reward_threshold"],
        )
        self.rollout_window = max(1, _as_int(
            cfg.get("rollout_window", cfg.get("rollout", REPLAY_DEFAULTS["rollout_window"])),
            REPLAY_DEFAULTS["rollout_window"],
        ))
        self.restore_drop_pct = _as_float(
            cfg.get("restore_drop_pct", cfg.get("restore_drop", REPLAY_DEFAULTS["restore_drop_pct"])),
            REPLAY_DEFAULTS["restore_drop_pct"],
        )
        replay_path_cfg = cfg.get("replay_path", cfg.get("experience_replay_path", None))
        self.replay_path = str(replay_path_cfg) if replay_path_cfg else None
        self.checkpoint_path = cfg.get(
            "checkpoint_path", cfg.get("best_checkpoint_path", cfg.get("best_path", None))
        )
        self.checkpoint_prev_path = cfg.get(
            "checkpoint_prev_path", cfg.get("checkpoint_backup_path", None)
        )
        self._replay = None
        self._checkpoint = None
        self._replay_module = None
        self._last_replay_ts = None
        self._replay_anchor = None
        self._last_signal_seen = None
        self._last_checkpoint_result = None

        count = _as_int(cfg.get("actors", DEFAULTS["actors"]), DEFAULTS["actors"])
        self.actor_count = max(1, min(MAX_ACTORS, count))
        self._rng = random.Random(self.seed) if self.seed is not None else random.Random()

        self._lock = threading.RLock()
        self._root = None
        self._theta = [[0.0] * N_FEATURES for _ in range(N_MOVES)]
        self._critic = [0.0] * N_FEATURES
        self._actors = self._build_actors()
        self._updates = 0
        self._acted = 0
        self._last_act = None
        self._last_act_ts = None
        self._move_stats = {move: {"n": 0, "adv": 0.0, "wins": 0} for move in MOVES}
        self._last_adv = 0.0
        self._last_delta = 0.0
        self._last_reward = 0.0
        self._last_signal_ts = None
        self._last_signal_ref = None
        self._last_x = context_features(None)
        self._pending_x = None
        self._updated = time.time()
        self._dirty = False
        self._loaded = False
        self._init_replay()

        if self.enabled and self.persist:
            try:
                self._load_state()
            except Exception:
                logger.debug("[CompanionBrain] load failed", exc_info=True)
        if self.enabled:
            self._decide(self._last_x, None, None)
            set_active(self)
        self.state = self._snapshot()

    # experience replay + best-brain checkpoint ---------------------------

    @staticmethod
    def _replay_module_for():
        for module_name in REPLAY_MODULES:
            try:
                return importlib.import_module(module_name)
            except Exception:
                continue
        return None

    def _init_replay(self):
        """Set up ExperienceReplay + BestBrainCheckpoint when available."""
        if not self.enabled or not self.replay_enabled:
            return
        module = self._replay_module_for()
        if module is None:
            return
        try:
            replay_path = self.replay_path or module.default_replay_path()
            if self.checkpoint_path:
                best_path = str(self.checkpoint_path)
                prev_path = (
                    str(self.checkpoint_prev_path)
                    if self.checkpoint_prev_path
                    else module._prev_path_for(best_path)
                )
            else:
                best_path, prev_path = module.default_checkpoint_paths(self.state_path)
                if self.checkpoint_prev_path:
                    prev_path = str(self.checkpoint_prev_path)
            rng = random.Random(self.seed) if self.seed is not None else random.Random()
            replay = module.ExperienceReplay(
                path=replay_path,
                capacity=self.replay_capacity,
                alpha=self.replay_alpha,
                rare_boost=self.replay_rare_boost,
                reward_weight=self.replay_reward_weight,
                rare_reward_threshold=self.replay_rare_reward_threshold,
                persist=self.persist,
                rng=rng,
                prioritized=self.replay_prioritized,
            )
            checkpoint = module.BestBrainCheckpoint(
                path=best_path,
                prev_path=prev_path,
                window=self.rollout_window,
                drop_pct=self.restore_drop_pct,
                persist=self.persist,
            )
            self._replay_module = module
            self._replay = replay
            self._checkpoint = checkpoint
            self.replay_path = replay_path
        except Exception:
            logger.debug("[CompanionBrain] experience replay init failed", exc_info=True)
            self._replay = None
            self._checkpoint = None

    def _now(self):
        """Wall clock for the replay scheduler (tests may override it)."""
        return time.time()

    def _record_transition(self, signal, reward, terms, action, actor,
                           context, next_context, value, advantage):
        """Store one (context, action, reward, next context) transition."""
        if self._replay is None:
            return None
        try:
            if self._replay_anchor is None:
                self._replay_anchor = self._now()
            ts = signal.get("ts") if isinstance(signal, dict) else None
            raw_reward = signal.get("total") if isinstance(signal, dict) else None
            return self._replay.record_transition(
                reward,
                terms=terms,
                action=action,
                actor=actor,
                context=context,
                next_context=next_context,
                value=value,
                advantage=advantage,
                updates=self._updates,
                ts=ts if isinstance(ts, (int, float)) and not isinstance(ts, bool) else None,
                raw_reward=_as_float(raw_reward, reward) if raw_reward is not None else None,
            )
        except Exception:
            logger.debug("[CompanionBrain] replay record failed", exc_info=True)
            return None

    def _note_checkpoint(self, reward):
        """Rolling-window best checkpoint + auto-restore on a reward collapse."""
        checkpoint = self._checkpoint
        if checkpoint is None:
            return None
        try:
            action = checkpoint.observe(reward)
            if not self.checkpoint_best:
                # Rolling reward is still tracked, but no checkpoint is
                # written and a collapse never rewinds the weights.
                self._last_checkpoint_result = "disabled"
                return action
            if action == "checkpoint":
                ok = checkpoint.write_checkpoint(
                    self._state_payload(),
                    reward=checkpoint.rolling(),
                    updates=self._updates,
                    now=self._now(),
                )
                self._last_checkpoint_result = "checkpoint" if ok else "checkpoint_failed"
                if ok:
                    self._dirty = True
            elif action == "restore":
                envelope = checkpoint.read_best()
                payload = envelope.get("state") if isinstance(envelope, dict) else None
                ok = bool(payload) and self._apply_state_dict(payload, counters=False)
                if ok:
                    checkpoint.mark_restored(now=self._now())
                    self._last_checkpoint_result = "restored"
                    self._dirty = True
                else:
                    self._last_checkpoint_result = "restore_failed"
            return action
        except Exception:
            logger.debug("[CompanionBrain] checkpoint step failed", exc_info=True)
            return None

    def _apply_replay_batch(self, batch):
        """One offline actor-critic pass over a prioritized mini-batch."""
        applied = 0
        for record in batch:
            if not isinstance(record, dict):
                continue
            context = record.get("context")
            if not isinstance(context, list) or len(context) != N_FEATURES:
                continue
            x = [_clamp(_as_float(value, 0.0), -10.0, 10.0) for value in context]
            next_context = record.get("next_context")
            if isinstance(next_context, list) and len(next_context) == N_FEATURES:
                x_next = [_clamp(_as_float(value, 0.0), -10.0, 10.0) for value in next_context]
            else:
                x_next = x
            reward = _as_float(record.get("reward"), 0.0)
            value_old = self._dot(self._critic, x)
            value_new = self._dot(self._critic, x_next)
            delta = reward + self.gamma * value_new - value_old
            adv = _clamp(delta, -self.advantage_clip, self.advantage_clip)
            for k in range(N_FEATURES):
                if x[k]:
                    self._critic[k] = _clamp(
                        self._critic[k] + self.critic_lr * adv * x[k],
                        -self.critic_limit,
                        self.critic_limit,
                    )
            move = record.get("action")
            if move in MOVE_INDEX:
                chosen = MOVE_INDEX[move]
                logits = [self._dot(self._theta[index], x) for index in range(N_MOVES)]
                policy = _softmax(logits, self.temperature)
                scale = self.lr * adv
                if scale:
                    for move_index in range(N_MOVES):
                        coef = scale * (
                            (1.0 if move_index == chosen else 0.0) - policy[move_index]
                        )
                        if coef == 0.0:
                            continue
                        row = self._theta[move_index]
                        for k in range(N_FEATURES):
                            if x[k]:
                                row[k] = _clamp(
                                    row[k] + coef * x[k],
                                    -self.weight_limit,
                                    self.weight_limit,
                                )
                stats = self._move_stats[move]
                stats["n"] += 1
                stats["adv"] += adv
                if adv > 1e-9:
                    stats["wins"] += 1
                applied += 1
        return applied

    def _maybe_replay(self, shared, now=None):
        """Run an offline mini-batch once the interval (and idle gate) allow."""
        replay = self._replay
        if replay is None or self.replay_batch_size <= 0 or self.replay_interval <= 0.0:
            return None
        if now is None:
            now = self._now()
        if not replay.records:
            return None
        anchor = self._replay_anchor if self._replay_anchor is not None else now
        reference = self._last_replay_ts if self._last_replay_ts is not None else anchor
        if (now - reference) < self.replay_interval:
            return None
        if self.replay_idle_seconds > 0.0:
            seen = self._last_signal_seen if self._last_signal_seen is not None else anchor
            if (now - seen) < self.replay_idle_seconds:
                return None
        try:
            batch = replay.sample(self.replay_batch_size)
            if not batch:
                return None
            self._apply_replay_batch(batch)
            info = replay.mark_batch(
                batch,
                now=now,
                mean_reward=sum(
                    _as_float(item.get("reward"), 0.0) for item in batch
                ) / float(len(batch)),
            )
            self._last_replay_ts = now
            self._dirty = True
            self.state = self._snapshot()
            self._publish(shared)
            return info
        except Exception:
            logger.debug("[CompanionBrain] replay batch failed", exc_info=True)
            return None

    # replay views published in the snapshot ------------------------------

    def _best_reward_value(self):
        checkpoint = self._checkpoint
        if checkpoint is None or checkpoint.best_reward is None:
            return 0.0
        return round(float(checkpoint.best_reward), 6)

    def _rolling_value(self):
        checkpoint = self._checkpoint
        if checkpoint is None:
            return 0.0
        rolling = checkpoint.rolling()
        return round(float(rolling), 6) if rolling is not None else 0.0

    def _restored_value(self):
        checkpoint = self._checkpoint
        return int(checkpoint.restored) if checkpoint is not None else 0

    def _replay_view(self):
        if self._replay is None:
            return {
                "enabled": False,
                "size": 0,
                "capacity": int(self.replay_capacity),
                "recorded": 0,
                "replayed": 0,
                "best_reward": self._best_reward_value(),
                "rolling_reward": self._rolling_value(),
                "restored": self._restored_value(),
                "last_batch": None,
                "path": "",
            }
        view = self._replay.state()
        view["enabled"] = True
        view["best_reward"] = self._best_reward_value()
        view["rolling_reward"] = self._rolling_value()
        view["restored"] = self._restored_value()
        return view

    def _best_view(self):
        checkpoint = self._checkpoint
        if checkpoint is None:
            return {
                "available": False,
                "reward": 0.0,
                "ts": None,
                "updates": 0,
                "path": "",
                "prev_path": "",
                "prev_reward": 0.0,
                "restored": 0,
                "last_result": self._last_checkpoint_result,
            }
        snapshot = checkpoint.snapshot()
        return {
            "available": bool(snapshot.get("available")),
            "reward": float(snapshot.get("best_reward", 0.0)),
            "ts": snapshot.get("best_ts"),
            "updates": int(snapshot.get("best_updates") or 0),
            "path": snapshot.get("path", ""),
            "prev_path": snapshot.get("prev_path", ""),
            "prev_reward": float(snapshot.get("prev_reward", 0.0)),
            "restored": int(snapshot.get("restored", 0)),
            "last_result": self._last_checkpoint_result,
        }

    def _drop_fraction(self):
        value = _as_float(self.restore_drop_pct, REPLAY_DEFAULTS["restore_drop_pct"])
        if value < 0.0:
            return REPLAY_DEFAULTS["restore_drop_pct"]
        if value > 1.0:
            value = value / 100.0
        return 0.99 if value >= 1.0 else value

    def _rollout_view(self):
        checkpoint = self._checkpoint
        if checkpoint is None:
            return {
                "window": int(self.rollout_window),
                "count": 0,
                "reward": 0.0,
                "best_reward": 0.0,
                "drop_pct": round(self._drop_fraction(), 4),
                "rewards": [],
                "restored": 0,
                "last_restore_ts": None,
            }
        snapshot = checkpoint.snapshot()
        return {
            "window": int(snapshot.get("window", self.rollout_window)),
            "count": int(snapshot.get("count", 0)),
            "reward": float(snapshot.get("reward", 0.0)),
            "best_reward": float(snapshot.get("best_reward", 0.0)),
            "drop_pct": float(snapshot.get("drop_pct", 0.0)),
            "rewards": list(snapshot.get("rewards", [])),
            "restored": int(snapshot.get("restored", 0)),
            "last_restore_ts": snapshot.get("last_restore_ts"),
        }

    # lifecycle ---------------------------------------------------------

    def on_start(self, loki=None):
        if not self.enabled:
            return
        ui = getattr(loki, "ui", None) if loki is not None else None
        self._ui = ui
        shared = getattr(loki, "shared_state", None) if loki is not None else None
        if isinstance(shared, dict):
            self._root = shared
        set_active(self)
        self._publish(self._root)
        logger.info(
            "[CompanionBrain] actors=%d lr=%.3f gamma=%.2f epsilon=%.2f updates=%d loaded=%s",
            self.actor_count, self.lr, self.gamma, self.epsilon, self._updates, self._loaded,
        )

    def on_tick(self, shared_state=None):
        if not self.enabled:
            return
        shared = shared_state if isinstance(shared_state, dict) else {}
        try:
            with self._lock:
                now = self._now()
                signal = shared.get("reward_signal")
                if not isinstance(signal, dict) and isinstance(self._root, dict):
                    signal = self._root.get("reward_signal")
                if isinstance(signal, dict) and not self._is_known_signal(signal):
                    self._handle_signal(shared, signal)
                else:
                    self._maybe_act(shared, now)
                    self._publish(shared)
                self._maybe_replay(shared, now)
        except Exception:
            logger.debug("[CompanionBrain] on_tick failed", exc_info=True)

    def on_stop(self):
        try:
            if self.enabled and self.persist and self._dirty:
                self._save_state()
        except Exception:
            logger.debug("[CompanionBrain] stop save failed", exc_info=True)
        _clear_active(self)

    # hooks -------------------------------------------------------------

    def observe(self, shared, signal):
        """Handle one A2C brain reward signal (a2c_brain's observe hook)."""
        if not self.enabled:
            return None
        try:
            with self._lock:
                return self._handle_signal(shared if isinstance(shared, dict) else {}, signal)
        except Exception:
            logger.debug("[CompanionBrain] observe failed", exc_info=True)
            return None

    def drain(self, brain_state):
        """Read a reward breakdown off the A2C brain state once (fallback)."""
        if not self.enabled or not isinstance(brain_state, dict):
            return None
        breakdown = brain_state.get("reward_breakdown")
        if not isinstance(breakdown, dict):
            obs = brain_state.get("observation")
            if isinstance(obs, dict):
                breakdown = obs.get("reward_breakdown")
        if not isinstance(breakdown, dict):
            return None
        terms = breakdown.get("terms")
        now = round(time.time(), 3)
        last = self._last_signal_ts
        if last is not None and now <= last:
            # Windows clocks tick coarsely; keep drain() signals distinct.
            now = round(last + 0.001, 3)
        signal = {
            "total": breakdown.get("total", breakdown.get("pre_clamp", 0.0)),
            "pre_clamp": breakdown.get("pre_clamp", breakdown.get("total", 0.0)),
            "terms": dict(terms) if isinstance(terms, dict) else {},
            "ts": now,
        }
        return self.observe(None, signal)

    # core --------------------------------------------------------------

    def _build_actors(self):
        actors = []
        count = self.actor_count
        for index in range(count):
            if count > 1:
                spread = 0.5 + 0.5 * (index / float(count - 1))
            else:
                spread = 1.0
            spec = [0.0] * N_MOVES
            template = ACTOR_SPECIALTIES[index % len(ACTOR_SPECIALTIES)]
            for move, bonus in template.items():
                spec[MOVE_INDEX[move]] = bonus * self.specialty
            actors.append({
                "id": "a%d" % index,
                "name": ACTOR_NAMES[index % len(ACTOR_NAMES)],
                "eps": _clamp(self.epsilon * spread, 0.0, 1.0),
                "spec": spec,
                "action": 0,
                "weight": 0.0,
                "probs": [1.0 / N_MOVES] * N_MOVES,
                "pending": None,
                "tries": 0,
                "wins": 0,
                "bonus": 0.0,
                "suggestion": suggestion_for(MOVES[0]),
            })
        return actors

    @staticmethod
    def _dot(row, x):
        total = 0.0
        for a, b in zip(row, x):
            total += a * b
        return total

    def _sample(self, probs):
        roll = self._rng.random()
        acc = 0.0
        for index, value in enumerate(probs):
            acc += value
            if roll < acc:
                return index
        return len(probs) - 1

    def _context(self, shared, terms):
        obs = {}
        if isinstance(shared, dict):
            a2c = shared.get("a2c_brain")
            if isinstance(a2c, dict) and isinstance(a2c.get("observation"), dict):
                obs = a2c["observation"]
        if not obs and isinstance(self._root, dict):
            a2c = self._root.get("a2c_brain")
            if isinstance(a2c, dict) and isinstance(a2c.get("observation"), dict):
                obs = a2c["observation"]
        table = terms if isinstance(terms, dict) else {}
        delta_cracks = _as_int(obs.get("delta_cracks"), 0)
        if delta_cracks <= 0 and _as_float(table.get("cracks", 0.0)) > 0.0:
            delta_cracks = 1
        crack_count = _as_int(obs.get("crack_count"), 0)
        running = _as_int(obs.get("running_count"), 0)
        if running <= 0 and _as_float(table.get("engines_running", 0.0)) > 0.0:
            running = 1
        return {
            "delta_cracks": max(0, delta_cracks),
            "crack_count": max(0, crack_count),
            "running": max(0, running),
        }

    def _decide(self, x, shared, terms):
        """Every actor samples its move for the context x (one A3C step)."""
        ctx = self._context(shared, terms)
        for actor in self._actors:
            spec = actor["spec"]
            logits = [
                self._dot(self._theta[index], x) + spec[index]
                for index in range(N_MOVES)
            ]
            policy = _softmax(logits, self.temperature)
            eps = actor["eps"]
            mixed = [(1.0 - eps) * p + eps / N_MOVES for p in policy]
            action = self._sample(mixed)
            actor["pending"] = {"x": list(x), "action": action, "probs": policy}
            actor["action"] = action
            actor["probs"] = [round(p, 4) for p in mixed]
            actor["weight"] = round(mixed[action], 4)
            actor["tries"] += 1
            actor["suggestion"] = suggestion_for(MOVES[action], ctx)
        self._pending_x = list(x)
        self._updated = time.time()

    def _is_known_signal(self, signal):
        """True for the exact signal object already learned from.

        Identity is the dedupe key: a2c_brain hands observe() the same dict it
        stores in shared_state["reward_signal"], so the hook call and the
        on_tick fallback can never learn one tick twice, while two genuinely
        new ticks are both learned even when a coarse OS clock gives them the
        same rounded "ts" (Windows ticks in ~15 ms steps).
        """
        return signal is self._last_signal_ref

    def _handle_signal(self, shared, signal):
        """Learn from one reward signal, then every actor picks its next move."""
        if not isinstance(signal, dict):
            return self.state
        if self._is_known_signal(signal):
            return self.state
        ts = signal.get("ts")
        ts = None if ts is None else _as_float(ts, 0.0)
        terms = signal.get("terms")
        terms = dict(terms) if isinstance(terms, dict) else {}
        reward = _as_float(signal.get("total"), 0.0) * self.reward_scale
        limit = self.advantage_clip * 4.0
        reward = _clamp(reward, -limit, limit)
        x_new = context_features(terms)

        # Transition for the experience replay: the action the top bot chose
        # at the previous tick, the context it saw, and the reward it earned.
        prev_top = self._top_actor()
        prev_action = MOVES[prev_top["action"]] if prev_top is not None else ""
        prev_actor = prev_top["id"] if prev_top is not None else ""
        prev_context = (
            list(self._pending_x) if isinstance(self._pending_x, list) else list(x_new)
        )
        prev_value = None
        prev_adv = 0.0

        if self._pending_x is not None and any(
            actor["pending"] is not None for actor in self._actors
        ):
            value_old = self._dot(self._critic, self._pending_x)
            value_new = self._dot(self._critic, x_new)
            delta = reward + self.gamma * value_new - value_old
            adv = _clamp(delta, -self.advantage_clip, self.advantage_clip)
            prev_value = value_old
            prev_adv = adv

            # Critic: w_v += critic_lr * adv * x_old (bounded).
            for k in range(N_FEATURES):
                if self._pending_x[k]:
                    self._critic[k] = _clamp(
                        self._critic[k] + self.critic_lr * adv * self._pending_x[k],
                        -self.critic_limit,
                        self.critic_limit,
                    )

            # Actor-learners: each pushes its own advantage-weighted
            # softmax policy-gradient step into the shared theta.
            for actor in self._actors:
                pending = actor["pending"]
                if pending is None:
                    continue
                chosen = pending["action"]
                policy = pending["probs"]
                px = pending["x"]
                scale = self.lr * adv
                if scale:
                    for move_index in range(N_MOVES):
                        coef = scale * ((1.0 if move_index == chosen else 0.0) - policy[move_index])
                        if coef == 0.0:
                            continue
                        row = self._theta[move_index]
                        for k in range(N_FEATURES):
                            if px[k]:
                                row[k] = _clamp(
                                    row[k] + coef * px[k],
                                    -self.weight_limit,
                                    self.weight_limit,
                                )
                if adv > 1e-9:
                    actor["wins"] += 1
                actor["bonus"] = round(adv, 4)
                stats = self._move_stats[MOVES[chosen]]
                stats["n"] += 1
                stats["adv"] += adv
                if adv > 1e-9:
                    stats["wins"] += 1

            self._updates += 1
            self._last_adv = round(adv, 4)
            self._last_delta = round(delta, 4)
            self._dirty = True
        else:
            self._last_adv = 0.0
            self._last_delta = 0.0

        self._last_reward = round(reward, 4)
        self._last_x = x_new
        self._last_signal_ts = ts
        self._last_signal_ref = signal
        self._last_signal_seen = self._now()
        self._decide(x_new, shared, terms)
        self._record_transition(
            signal, reward, terms, prev_action, prev_actor,
            prev_context, x_new, prev_value, prev_adv,
        )
        self._note_checkpoint(reward)

        if (
            self.persist
            and self._dirty
            and self.save_every
            and self._updates % self.save_every == 0
        ):
            self._save_state()

        self._maybe_act(shared, self._now())
        self.state = self._snapshot()
        self._publish(shared)
        return self.state

    # acting ------------------------------------------------------------

    def _top_actor(self):
        top = None
        for actor in self._actors:
            if top is None or actor["weight"] > top["weight"]:
                top = actor
        return top

    def _holders(self, shared):
        holders = []
        for holder in (shared, self._root):
            if isinstance(holder, dict) and not any(holder is seen for seen in holders):
                holders.append(holder)
        return holders

    def _dispatch_pet(self, shared, action):
        """Feed/play Loki: pet_action callable first, else the pet_actions queue."""
        holders = self._holders(shared)
        for holder in holders:
            fn = holder.get("pet_action")
            if callable(fn):
                try:
                    result = fn(action)
                except Exception:
                    logger.debug("[CompanionBrain] pet_action failed", exc_info=True)
                    result = None
                if isinstance(result, dict):
                    ok = bool(result.get("ok", True))
                    detail = result
                elif result is None:
                    ok, detail = True, {}
                else:
                    ok, detail = bool(result), {}
                return ok, "pet_action", detail
        for holder in holders:
            queue = holder.get("pet_actions")
            if isinstance(queue, list):
                if len(queue) >= self.max_queue:
                    return False, "queue_full", {}
                queue.append({
                    "action": action,
                    "ts": round(time.time(), 3),
                    "source": "companion_brain",
                })
                return True, "queue", {}
        return False, "no_hook", {}

    def _has_control_hook(self, shared):
        for holder in self._holders(shared):
            if callable(holder.get("control_action")):
                return True
        return False

    def _dispatch_control(self, shared, control_id):
        """Run a real Loki control (scan/fix/msf/crack) via control_action."""
        for holder in self._holders(shared):
            fn = holder.get("control_action")
            if not callable(fn):
                continue
            try:
                try:
                    result = fn(control_id, source="companion")
                except TypeError:
                    result = fn(control_id)
            except Exception:
                logger.debug("[CompanionBrain] control_action failed", exc_info=True)
                return False, "control_action", {}
            if isinstance(result, dict):
                return bool(result.get("ok", True)), "control_action", result
            return bool(result), "control_action", {}
        return False, "no_hook", {}

    def _record_act(self, top, move, action, now, ok, via, detail):
        info = {
            "action": action,
            "move": move,
            "actor": top["id"],
            "name": top["name"],
            "ts": round(now, 3),
            "ok": bool(ok),
            "via": via,
        }
        if isinstance(detail, dict):
            message = detail.get("message")
            if isinstance(message, str) and message.strip():
                info["message"] = message.strip()[:120]
            label = detail.get("label")
            if isinstance(label, str) and label.strip():
                info["label"] = label.strip()[:32]
        if ok:
            self._acted += 1
            self._dirty = True
        self._last_act = info
        self._updated = now
        if self.__dict__.get("state") is not None:
            self.state = self._snapshot()
        return info

    def _maybe_act(self, shared, now):
        """Top-weight bot acts for real: feed/play Loki, or fire a control.

        feed/play go through pet_action / the pet_actions queue; sweep, wake,
        strike and crack fire the control plane's control_action("scan"|"fix"|
        "msf"|"crack", source="companion") when that hook is present.  krawl
        and watch stay spoken suggestions.  One act per act_seconds.
        """
        if not self.act or not self._actors:
            return None
        if self._last_act_ts is not None and (now - self._last_act_ts) < self.act_seconds:
            return None
        top = self._top_actor()
        if top is None:
            return None
        move = MOVES[top["action"]]
        pet_action = ACT_MOVES.get(move)
        if pet_action is not None:
            self._last_act_ts = now
            ok, via, detail = self._dispatch_pet(shared, pet_action)
            return self._record_act(top, move, pet_action, now, ok, via, detail)
        control_id = CONTROL_MOVES.get(move)
        if control_id is None or not self._has_control_hook(shared):
            return None
        self._last_act_ts = now
        ok, via, detail = self._dispatch_control(shared, control_id)
        return self._record_act(top, move, control_id, now, ok, via, detail)

    # snapshot ----------------------------------------------------------

    def _policy_probs(self, x):
        logits = [self._dot(self._theta[index], x) for index in range(N_MOVES)]
        return _softmax(logits, self.temperature)

    def _best_move(self, probs):
        """Best-paying move: adv / (n + BEST_PRIOR), ties by policy prob."""
        best = None
        best_score = None
        for index, name in enumerate(MOVES):
            stats = self._move_stats[name]
            if stats["n"] <= 0:
                continue
            score = stats["adv"] / (stats["n"] + BEST_PRIOR) + 1e-6 * probs[index]
            if best_score is None or score > best_score + 1e-12:
                best, best_score = name, score
        if best is not None:
            return best
        index = 0
        for i in range(N_MOVES):
            if probs[i] > probs[index]:
                index = i
        return MOVES[index]

    def _snapshot(self):
        actors = []
        for actor in self._actors:
            actors.append({
                "id": actor["id"],
                "name": actor["name"],
                "weight": round(float(actor["weight"]), 4),
                "probs": [round(float(p), 4) for p in actor["probs"]],
                "last_action": MOVES[actor["action"]],
                "tries": int(actor["tries"]),
                "wins": int(actor["wins"]),
                "bonus": round(float(actor["bonus"]), 4),
                "suggestion": actor["suggestion"],
                "epsilon": round(float(actor["eps"]), 4),
            })
        top = None
        for actor in actors:
            if top is None or actor["weight"] > top["weight"]:
                top = actor
        x = self._last_x
        probs = self._policy_probs(x)
        value = self._dot(self._critic, x)
        best = self._best_move(probs)
        summary = "A3C upd %d · best %s" % (self._updates, best)
        if top is not None:
            summary += " · top %s %d%%" % (
                top["name"], int(round(float(top["weight"]) * 100))
            )
        return {
            "actors": actors,
            "value": round(value, 4),
            "advantage": round(float(self._last_adv), 4),
            "delta": round(float(self._last_delta), 4),
            "updates": int(self._updates),
            "lr": round(self.lr, 6),
            "gamma": round(self.gamma, 4),
            "epsilon": round(self.epsilon, 4),
            "reward_scale": round(self.reward_scale, 4),
            "best": best,
            "top": top["id"] if top else "",
            "summary": summary,
            "probs": [round(p, 4) for p in probs],
            "moves": list(MOVES),
            "reward": round(float(self._last_reward), 4),
            "acted": int(self._acted),
            "last_act": dict(self._last_act) if isinstance(self._last_act, dict) else None,
            "replay": self._replay_view(),
            # "best" above is the best move (existing consumers read it as a
            # move name); the best-brain checkpoint block lives here.
            "best_checkpoint": self._best_view(),
            "rollout": self._rollout_view(),
            "updated": round(float(self._updated), 3),
        }

    def _publish(self, shared):
        snapshot = self.state
        replay = snapshot.get("replay") if isinstance(snapshot, dict) else None
        for holder in (shared, self._root):
            if isinstance(holder, dict):
                try:
                    holder["companion_brain"] = snapshot
                    holder["experience_replay"] = replay
                except Exception:
                    pass

    # persistence -------------------------------------------------------

    def _state_payload(self):
        return {
            "version": STATE_VERSION,
            "moves": list(MOVES),
            "features": N_FEATURES,
            "theta": [[round(float(v), 6) for v in row] for row in self._theta],
            "critic": [round(float(v), 6) for v in self._critic],
            "updates": int(self._updates),
            "acted": int(self._acted),
            "move_stats": {
                name: {
                    "n": int(stats["n"]),
                    "adv": round(float(stats["adv"]), 6),
                    "wins": int(stats["wins"]),
                }
                for name, stats in self._move_stats.items()
            },
            "actors": [
                {
                    "tries": int(actor["tries"]),
                    "wins": int(actor["wins"]),
                    "bonus": round(float(actor["bonus"]), 4),
                }
                for actor in self._actors
            ],
            "last_adv": round(float(self._last_adv), 4),
            "last_reward": round(float(self._last_reward), 4),
            "saved": round(time.time(), 3),
        }

    def _save_state(self):
        if not self.persist:
            return False
        path = Path(os.path.expanduser(self.state_path))
        tmp_path = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=".companion_brain_", suffix=".tmp", dir=str(path.parent)
            )
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self._state_payload(), handle, separators=(",", ":"))
            os.replace(str(tmp_path), str(path))
            tmp_path = None
            self._dirty = False
            return True
        except Exception:
            logger.debug("[CompanionBrain] save failed", exc_info=True)
            return False
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def _load_state(self):
        path = Path(os.path.expanduser(self.state_path))
        try:
            if not path.is_file():
                return False
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            logger.warning("[CompanionBrain] ignoring unreadable state file %s", path)
            return False
        if not self._apply_state_dict(data, counters=True):
            return False
        self._loaded = True
        return True

    def _apply_state_dict(self, data, counters=True):
        """Validate and apply a brain payload (state file or best checkpoint).

        counters=False keeps the live "updates" / "acted" counters untouched
        when a checkpoint is restored, so the action map never moves back.
        """
        try:
            if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
                return False
            if list(data.get("moves") or []) != list(MOVES):
                return False
            if _as_int(data.get("features"), 0) != N_FEATURES:
                return False
            theta = data.get("theta")
            if not isinstance(theta, list) or len(theta) != N_MOVES:
                return False
            rows = []
            for row in theta:
                if not isinstance(row, list) or len(row) != N_FEATURES:
                    return False
                rows.append([
                    _clamp(_as_float(value, 0.0), -self.weight_limit, self.weight_limit)
                    for value in row
                ])
            critic = data.get("critic")
            if not isinstance(critic, list) or len(critic) != N_FEATURES:
                return False
            critic = [
                _clamp(_as_float(value, 0.0), -self.critic_limit, self.critic_limit)
                for value in critic
            ]
            self._theta = rows
            self._critic = critic
            if counters:
                self._updates = max(0, _as_int(data.get("updates"), 0))
                self._acted = max(0, _as_int(data.get("acted"), 0))
            stats = data.get("move_stats")
            if isinstance(stats, dict):
                for name in MOVES:
                    entry = stats.get(name)
                    if isinstance(entry, dict):
                        self._move_stats[name] = {
                            "n": max(0, _as_int(entry.get("n"), 0)),
                            "adv": _as_float(entry.get("adv"), 0.0),
                            "wins": max(0, _as_int(entry.get("wins"), 0)),
                        }
            actors = data.get("actors")
            if isinstance(actors, list):
                for index, actor in enumerate(self._actors):
                    if index >= len(actors) or not isinstance(actors[index], dict):
                        break
                    source = actors[index]
                    actor["tries"] = max(0, _as_int(source.get("tries"), 0))
                    actor["wins"] = max(0, _as_int(source.get("wins"), 0))
                    actor["bonus"] = _as_float(source.get("bonus"), 0.0)
            self._last_adv = _as_float(data.get("last_adv"), 0.0)
            self._last_reward = _as_float(data.get("last_reward"), 0.0)
            return True
        except Exception:
            logger.debug("[CompanionBrain] state payload rejected", exc_info=True)
            return False


# main.py instantiates getattr(module, "Plugin"); keep that name too.
Plugin = CompanionBrainPlugin
