"""On-device actor-critic (A2C) brain for Loki.

A tiny linear actor-critic model with hand-crafted observations so it runs on
the Pi with no external ML dependencies.  Each decision:

1. observe Bettercap telemetry (falls back to the capture-engine summary when
   Bettercap is absent; Flipper Zero events from shared_state["flipper"] /
   ["flipper_events"] and the capture-stack health feed the reward and the
   observation block) as 8 normalised features,
2. softmax over ACTIONS with temperature (argmax when `deterministic`),
3. reward the previous action from the telemetry change — every weight comes
   from config, each term is exposed in `state["reward_breakdown"]`, and the
   sum is clamped to +/- `reward_clip` only after summing (a healthy stack is
   floored at its running-engine drip so it never nets 0),
4. when `learning` is on, one advantage actor-critic update (with entropy
   bonus, clipped advantage and bounded weight updates),
5. persist actor/critic weights plus the seen-crack keys atomically every
   `save_every_steps`, on the first new crack, and on shutdown.

It publishes its state through `self.state` (`shared_state["a2c_brain"]`), draws
a one-line badge on the shared screen through the Loki UI, and registers an
optional full card renderer.

Configuration (`[plugins.a2c_brain]` in config.toml) — all optional:

    enabled           = true
    learning          = false    # online A2C updates
    deterministic     = false    # argmax instead of sampling
    decision_interval = 3.0      # seconds between decisions (0 = every tick)
    state_path        = "~/.local/share/loki/a2c_state.json"
    save_every_steps  = 25
    gamma             = 0.97
    actor_lr          = 0.05
    critic_lr         = 0.10
    temperature       = 1.0
    entropy_beta      = 0.01
    epsilon           = 0.0      # random exploration probability
    reward_clip       = 10.0
    # Reward weights (per tick terms are summed, then clamped to +/- reward_clip).
    # Scale: the single capture (reward_crack 3.0) is 1.00; the dense rows are
    # the 0.10 / 0.05 / 0.02 / -0.02 / -0.05 ratios times 3.0 so one capture
    # always outweighs a run of small rewards.
    reward_crack             = 3.0   # per newly cracked credential (once ever)
    reward_engine_up         = 0.5   # per engine that comes up
    reward_engine_running    = 0.05  # per running engine, every tick
    reward_new_ap            = 0.3   # per newly discovered AP
    reward_new_client        = 0.15  # per newly seen client
    penalty_new_error        = 0.25  # per new engine error
    reward_error_recovery    = 0.15  # per error cleared
    penalty_passive          = 0.15  # idle with no result
    penalty_passive_streak   = 0.15  # extra on two passive actions in a row
    penalty_http_error       = 0.08  # when last_http_status >= 400
    reward_focus_ap          = 0.15  # focus_ap while bettercap sees clients
    reward_hop_ap            = 0.06  # channel_hop while bettercap sees APs
    penalty_hop_empty        = 0.06  # channel_hop with no APs seen (bettercap source)
    penalty_repeat           = 0.15  # same action repeated with no result ...
    repeat_no_result         = 5     # ... this many times in a row
    reward_pet_fed           = 0.5   # per new shared_state["pet"]["fed"] increment
    reward_pet_plays         = 0.1   # per new shared_state["pet"]["plays"] increment
    reward_companion         = 0.3   # per new shared_state["companion"]["useful"] increment
    reward_flipper_event     = 2.0   # per new unique Flipper event id (paid once ever)
    reward_flipper_new_type  = 0.5   # per Flipper event type seen for the first time
    reward_curiosity         = 0.02  # per new Flipper/AP event kind, times the decay level
    curiosity_decay          = 0.9   # curiosity level *= this every scored tick
    penalty_idle_with_targets = 0.05 # extra idle penalty while targets are pending
    mask_idle_when_targets   = true  # idle masked while an AP/client/Flipper target is pending
    mask_cooldown_when_degraded = true  # cooldown masked while engines are degraded
    seen_cracks_limit        = 1024  # remembered crack keys (dedupe survives restarts)
    flipper_seen_limit       = 512   # remembered Flipper event ids (dedupe survives restarts)
    reward_mimikatz_cred     = 1.5   # per new mimikatz/pypykatz credential (once ever)
    reward_krawl_hit         = 0.2   # per new Krawl honeypot hit
    reward_krawl_cred        = 0.5   # per new Krawl captured credential
    reward_tools_ready       = 0.75  # once when engines newly reach tools_ready_threshold
    mimikatz_seen_limit      = 512   # remembered mimikatz credential keys
    tools_ready_threshold    = 3     # "tools up to speed" = this many engines running
    # Faster learning (changes the A2C update only, never the published reward):
    adaptive_lr              = true  # anneal the learning-rate scale every update
    lr_decay                 = 0.999 # LR scale *= this per update (again on an advantage spike)
    lr_min_scale             = 0.25  # the annealed LR scale never drops below this
    reward_norm              = true  # train on reward / max(floor, EMA |reward|)
    reward_norm_alpha        = 0.01  # EMA rate for the typical |reward|
    reward_norm_floor        = 0.05  # smallest divisor for reward normalization
    entropy_decay            = 0.9999  # entropy-bonus scale *= this per update
    entropy_min              = 0.002   # the annealed entropy bonus never drops below
    # Every reward tick publishes shared_state["reward_signal"] = {total,
    # pre_clamp, terms, ts}; if plugins/companion_brain.py exists its
    # observe(shared, signal) / drain(state) hook is called (failures swallowed)
    # unless [plugins.companion_brain] enabled = false.
    # Optional plugins/metasploit_auto.py module: when importable and its
    # [plugins.metasploit_auto] table is enabled, drain(shared_state) is called
    # each reward tick; reward_success / reward_queued come from that table and
    # land in the breakdown under "metasploit_actions".
    advantage_clip    = 5.0
    max_update        = 1.0      # cap on a single weight step
    weight_limit      = 25.0    # hard bound on |weight|
    seed              = null     # optional int for reproducible sampling
    show_overlay      = true     # one-line action badge on the shared screen
    overlay_x         = 6
    overlay_y         = 6
    panel             = true     # full brain card when it owns the frame
    render_priority   = 4
"""

from __future__ import annotations

import importlib
import json
import logging
import math
import os
import random
import tempfile
import time
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python < 3.11
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ImportError:
        tomllib = None  # type: ignore[assignment]

try:
    from .base import Plugin
except Exception:  # running without plugins/base.py (Loki core branch)
    class Plugin:  # type: ignore[no-redef]
        def __init__(self, config=None):
            self.config = config if isinstance(config, dict) else {}


logger = logging.getLogger("loki.plugins.a2c_brain")

DEFAULT_STATE_PATH = "~/.local/share/loki/a2c_state.json"


class A2CBrainPlugin(Plugin):
    """Lightweight on-device actor-critic brain.

    Uses a linear softmax policy and a linear value baseline over 8 features,
    trained with one-step advantage actor-critic.  All maths is stdlib only.
    """

    ACTIONS = ["scan", "channel_hop", "focus_ap", "idle", "cooldown"]
    FEATURES = 8
    STATE_VERSION = 4  # v4 adds seen_flipper/kinds/curiosity, seen_mimikatz + adaptive learning state
    HINTS = {
        "scan": "probe for new networks",
        "channel_hop": "sweep channels for traffic",
        "focus_ap": "stay on the busiest AP",
        "idle": "hold still and save power",
        "cooldown": "back off briefly",
    }
    PASSIVE_ACTIONS = ("idle", "cooldown")
    REWARD_TERMS = (
        "cracks",
        "engines_up",
        "engines_running",
        "discovery",
        "errors",
        "targeting",
        "passive",
        "repeat",
        "metasploit_actions",
        "pet",
        "companion",
        "flipper",
        "curiosity",
        "mimikatz",
        "krawl",
        "tools_ready",
        "floor",
    )
    # Tuned defaults: the capture (reward_crack 3.0) is the 1.00 anchor and the
    # dense rows are the 0.10 / 0.05 / 0.02 / -0.02 / -0.05 ratios times 3.0.
    # All are overridable from [plugins.a2c_brain] in config.toml.
    DEFAULT_REWARD_WEIGHTS = {
        "reward_crack": 3.0,
        "reward_engine_up": 0.5,
        "reward_engine_running": 0.05,
        "reward_new_ap": 0.3,
        "reward_new_client": 0.15,
        "penalty_new_error": 0.25,
        "reward_error_recovery": 0.15,
        "penalty_passive": 0.15,
        "penalty_passive_streak": 0.15,
        "penalty_http_error": 0.08,
        "reward_focus_ap": 0.15,
        "reward_hop_ap": 0.06,
        "penalty_hop_empty": 0.06,
        "penalty_repeat": 0.15,
        "reward_pet_fed": 0.5,
        "reward_pet_plays": 0.1,
        "reward_companion": 0.3,
        "reward_flipper_event": 2.0,
        "reward_flipper_new_type": 0.5,
        "reward_curiosity": 0.02,
        "penalty_idle_with_targets": 0.05,
        "reward_mimikatz_cred": 1.5,
        "reward_krawl_hit": 0.2,
        "reward_krawl_cred": 0.5,
        "reward_tools_ready": 0.75,
    }
    DEFAULT_REPEAT_NO_RESULT = 5
    DEFAULT_SEEN_CRACKS_LIMIT = 1024
    DEFAULT_FLIPPER_SEEN_LIMIT = 512
    DEFAULT_CURIOSITY_DECAY = 0.9
    DEFAULT_MIMIKATZ_SEEN_LIMIT = 512
    DEFAULT_TOOLS_READY_THRESHOLD = 3
    DEFAULT_LR_DECAY = 0.999
    DEFAULT_LR_MIN_SCALE = 0.25
    DEFAULT_REWARD_NORM_ALPHA = 0.01
    DEFAULT_REWARD_NORM_FLOOR = 0.05
    DEFAULT_ENTROPY_DECAY = 0.9999
    DEFAULT_ENTROPY_MIN = 0.002
    DEFAULT_METASPLOIT_WEIGHTS = {"reward_success": 1.0, "reward_queued": 0.25}
    METASPLOIT_AUTO_MODULES = ("plugins.metasploit_auto", "metasploit_auto")
    COMPANION_BRAIN_MODULES = ("plugins.companion_brain", "companion_brain")
    _MSF_SUCCESS_WORDS = frozenset(
        ("success", "successful", "succeeded", "ok", "done", "completed",
         "complete", "ran", "executed")
    )
    _MSF_QUEUED_WORDS = frozenset(("queued", "pending", "enqueued", "waiting", "scheduled"))

    @staticmethod
    def _cfg_float(table, key, default):
        try:
            value = float(table.get(key, default))
        except (AttributeError, TypeError, ValueError):
            return float(default)
        return value if math.isfinite(value) else float(default)

    @staticmethod
    def _truthy(value):
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)

    def __init__(self, config=None):
        super().__init__(config or {})

        cfg = self.config if isinstance(self.config, dict) else {}

        def _float(key, default):
            try:
                value = float(cfg.get(key, default))
            except (TypeError, ValueError):
                value = float(default)
            return value if math.isfinite(value) else float(default)

        def _int(key, default):
            try:
                return int(float(cfg.get(key, default)))
            except (TypeError, ValueError):
                return int(default)

        def _bool(key, default):
            value = cfg.get(key, default)
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "yes", "on")
            return bool(value)

        self.enabled = _bool("enabled", True)
        self.learning = _bool("learning", False)
        self.debug = _bool("debug", False)
        self.deterministic = _bool("deterministic", False)
        self.model_name = str(cfg.get("model", "local-a2c"))

        self.gamma = min(max(_float("gamma", 0.97), 0.0), 0.9999)
        self.actor_lr = max(_float("actor_lr", 0.05), 0.0)
        self.critic_lr = max(_float("critic_lr", 0.10), 0.0)
        self.temperature = max(_float("temperature", 1.0), 0.05)
        self.entropy_beta = min(max(_float("entropy_beta", 0.01), 0.0), 1.0)
        self.epsilon = min(max(_float("epsilon", 0.0), 0.0), 1.0)
        self.reward_clip = max(_float("reward_clip", 10.0), 0.1)
        for weight_key, weight_default in self.DEFAULT_REWARD_WEIGHTS.items():
            setattr(self, weight_key, _float(weight_key, weight_default))
        self.seen_cracks_limit = max(
            1, _int("seen_cracks_limit", self.DEFAULT_SEEN_CRACKS_LIMIT)
        )
        self.flipper_seen_limit = max(
            1, _int("flipper_seen_limit", self.DEFAULT_FLIPPER_SEEN_LIMIT)
        )
        self.curiosity_decay = min(
            max(_float("curiosity_decay", self.DEFAULT_CURIOSITY_DECAY), 0.0), 1.0
        )
        self.mask_idle_when_targets = _bool("mask_idle_when_targets", True)
        self.mask_cooldown_when_degraded = _bool("mask_cooldown_when_degraded", True)
        self.mimikatz_seen_limit = max(
            1, _int("mimikatz_seen_limit", self.DEFAULT_MIMIKATZ_SEEN_LIMIT)
        )
        self.tools_ready_threshold = max(
            1, _int("tools_ready_threshold", self.DEFAULT_TOOLS_READY_THRESHOLD)
        )
        self.adaptive_lr = _bool("adaptive_lr", True)
        self.lr_decay = min(max(_float("lr_decay", self.DEFAULT_LR_DECAY), 0.0), 1.0)
        self.lr_min_scale = min(
            max(_float("lr_min_scale", self.DEFAULT_LR_MIN_SCALE), 0.01), 1.0
        )
        self.reward_norm = _bool("reward_norm", True)
        self.reward_norm_alpha = min(
            max(_float("reward_norm_alpha", self.DEFAULT_REWARD_NORM_ALPHA), 0.0001), 1.0
        )
        self.reward_norm_floor = _float(
            "reward_norm_floor", self.DEFAULT_REWARD_NORM_FLOOR
        )
        if self.reward_norm_floor <= 0.0:
            self.reward_norm_floor = self.DEFAULT_REWARD_NORM_FLOOR
        self.entropy_decay = min(
            max(_float("entropy_decay", self.DEFAULT_ENTROPY_DECAY), 0.0), 1.0
        )
        self.entropy_min = max(_float("entropy_min", self.DEFAULT_ENTROPY_MIN), 0.0)
        self.repeat_no_result = max(
            1, _int("repeat_no_result", self.DEFAULT_REPEAT_NO_RESULT)
        )
        self.metasploit_auto_cfg = self._load_metasploit_auto_config(cfg)
        self.metasploit_auto_enabled = self._truthy(
            self.metasploit_auto_cfg.get("enabled", True)
        )
        self.reward_metasploit_success = self._cfg_float(
            self.metasploit_auto_cfg, "reward_success",
            self.DEFAULT_METASPLOIT_WEIGHTS["reward_success"],
        )
        self.reward_metasploit_queued = self._cfg_float(
            self.metasploit_auto_cfg, "reward_queued",
            self.DEFAULT_METASPLOIT_WEIGHTS["reward_queued"],
        )
        self.companion_brain_cfg = self._load_companion_brain_config(cfg)
        self.companion_brain_enabled = self._truthy(
            self.companion_brain_cfg.get("enabled", True)
        )
        self._companion_brain_hook = None
        self.advantage_clip = max(_float("advantage_clip", 5.0), 0.1)
        self.max_update = max(_float("max_update", 1.0), 0.0)
        self.weight_limit = max(_float("weight_limit", 25.0), 0.1)
        self.decision_interval = max(_float("decision_interval", 3.0), 0.0)

        self.state_path = Path(
            os.path.expanduser(str(cfg.get("state_path", DEFAULT_STATE_PATH)))
        )
        self.max_steps_between_saves = max(1, _int("save_every_steps", 25))

        self.show_overlay = _bool("show_overlay", True)
        # Explicit overlay_x/overlay_y only matter for the fallback Text
        # element; otherwise the badge docks top-right via ui.set_chip().
        if "overlay_x" in cfg or "overlay_y" in cfg:
            self.overlay_position = (_int("overlay_x", 6), _int("overlay_y", 6))
        else:
            self.overlay_position = None
        self.show_panel = _bool("panel", True)
        self.render_priority = _int("render_priority", 4)

        seed = cfg.get("seed")
        try:
            seed = int(seed) if seed is not None else None
        except (TypeError, ValueError):
            seed = None
        self._rng = random.Random(seed)

        self._actor_weights = [
            [0.0 for _ in range(self.FEATURES)] for _ in range(len(self.ACTIONS))
        ]
        self._critic_weights = [0.0 for _ in range(self.FEATURES)]

        self._started = False
        self._last_decision_ts = 0.0
        self._steps_since_save = 0
        self._total_steps = 0

        self._last_obs = None
        self._last_action = None
        self._last_probs = None
        self._last_value = None
        self._last_metrics = None

        self._prev_action_name = "idle"
        self._prev_prev_action_name = "idle"
        self._repeat_streak = 0
        self._ui = None
        self._overlay = None
        self._chip_color = (120, 255, 170)
        # Persistent root shared_state captured in on_start (main.py hands each
        # on_tick a fresh frame_state, so plugins that run later in the frame —
        # e.g. pet_actions — are only visible through the root dict).
        self._shared_state = None
        # Crack keys ("ssid|passwd") already paid, persisted in the state file.
        self._seen_cracks = set()
        self._seen_crack_order = []
        self._seen_cracks_dirty = False
        # Flipper event ids and event kinds already paid (persisted in the
        # state file) plus the curiosity level that decays every scored tick.
        self._seen_flipper = set()
        self._seen_flipper_order = []
        self._seen_kinds = set()
        self._seen_kind_order = []
        self._seen_flipper_dirty = False
        self._curiosity_level = 1.0
        self._last_obs_monotonic = None
        # Mimikatz credential keys already paid (persisted in the state file).
        self._seen_mimikatz = set()
        self._seen_mimikatz_order = []
        self._seen_mimikatz_dirty = False
        self._mimikatz_potfile_cache = None
        # Adaptive / annealed learning state (persisted so a restart resumes).
        self._lr_scale = 1.0
        self._reward_mean = 1.0
        self._entropy_scale = 1.0

        self.state = {
            "enabled": self.enabled,
            "learning": self.learning,
            "model": self.model_name,
            "current_action": "idle",
            "action_probs": {
                action: round(1.0 / len(self.ACTIONS), 4) for action in self.ACTIONS
            },
            "last_reward": 0.0,
            "last_value": 0.0,
            "steps": 0,
            "confidence": round(1.0 / len(self.ACTIONS), 4),
            "hint": self.HINTS["idle"],
            "reward_breakdown": self._baseline_breakdown(),
        }

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self, loki):
        root_state = getattr(loki, "shared_state", None) if loki is not None else None
        self._shared_state = root_state if isinstance(root_state, dict) else None
        if not self.enabled:
            logger.info("[A2C Brain] disabled in config")
            return

        self._load_state()
        self._started = True
        ui = getattr(loki, "ui", None) if loki is not None else None
        if ui is not None:
            self._ui = ui
            register = getattr(ui, "register_renderer", None)
            if callable(register):
                try:
                    register("a2c_brain", self._render, priority=self.render_priority)
                except Exception:
                    logger.debug("A2C Brain renderer registration failed", exc_info=True)
            self._attach_overlay(ui)
        logger.info(
            "[A2C Brain] started (learning=%s, model=%s, decision_interval=%.2fs)",
            self.learning,
            self.model_name,
            self.decision_interval,
        )

    def on_tick(self, shared_state):
        if not self.enabled or not self._started:
            return

        now = time.monotonic()
        if self._last_decision_ts and (now - self._last_decision_ts) < self.decision_interval:
            return
        self._last_decision_ts = now

        obs, metrics = self._build_observation(shared_state)
        probs, value = self._policy_and_value(obs)
        probs, action_mask, masked_actions = self._apply_action_mask(probs, metrics)
        action_idx = self._select_action(probs)
        action_name = self.ACTIONS[action_idx]

        reward = 0.0
        breakdown = None
        if self._last_obs is not None and self._last_metrics is not None:
            reward, breakdown = self._score_transition(
                self._last_metrics,
                metrics,
                self._prev_action_name,
                action_name,
                shared_state,
            )
            if self.learning:
                self._update_a2c(
                    prev_obs=self._last_obs,
                    prev_action=self._last_action,
                    prev_probs=self._last_probs,
                    prev_value=self._last_value,
                    reward=reward,
                    next_value=value,
                )
                self._steps_since_save += 1
                if self._steps_since_save >= self.max_steps_between_saves:
                    self._save_state()
        if breakdown is None:
            breakdown = self._baseline_breakdown(metrics)
        if (
            self._seen_cracks_dirty
            or self._seen_flipper_dirty
            or self._seen_mimikatz_dirty
        ):
            # Save as soon as a fresh crack key, Flipper event id or mimikatz
            # credential is remembered so a crash or restart never pays it twice.
            self._save_state()

        self._prev_prev_action_name = self._prev_action_name
        self._prev_action_name = action_name
        self._last_obs = obs
        self._last_action = action_idx
        self._last_probs = probs
        self._last_value = value
        self._last_metrics = metrics
        self._total_steps += 1

        confidence = max(probs) if probs else 0.0
        self.state = {
            "enabled": self.enabled,
            "learning": self.learning,
            "model": self.model_name,
            "current_action": action_name,
            "action_probs": {
                self.ACTIONS[i]: round(probs[i], 4) for i in range(len(self.ACTIONS))
            },
            "last_reward": round(reward, 4),
            "last_value": round(value, 4),
            "steps": self._total_steps,
            "confidence": round(confidence, 4),
            "hint": self.HINTS.get(action_name, ""),
            "source": metrics.get("source", "none"),
            "masked_actions": list(masked_actions),
            "action_mask": action_mask,
            "curiosity_level": round(self._curiosity_level, 4),
            "lr_scale": round(self._lr_scale, 4),
            "reward_mean": round(self._reward_mean, 4),
            "reward_breakdown": breakdown,
            "reward_terms": dict(breakdown["terms"]),
            "observation": {
                "ap_count": metrics["ap_count"],
                "client_count": metrics["client_count"],
                "error_count": metrics["error_count"],
                "delta_ap": metrics["delta_ap"],
                "delta_clients": metrics["delta_clients"],
                "running_count": metrics.get("running_count", 0),
                "crack_count": metrics.get("crack_count", 0),
                "delta_cracks": metrics.get("delta_cracks", 0),
                "seen_crack_count": len(self._seen_cracks),
                "pet_fed": metrics.get("pet_fed", 0),
                "pet_plays": metrics.get("pet_plays", 0),
                "delta_pet_fed": metrics.get("delta_pet_fed", 0),
                "delta_pet_plays": metrics.get("delta_pet_plays", 0),
                "companion_useful": metrics.get("companion_useful", 0),
                "delta_companion_useful": metrics.get("delta_companion_useful", 0),
                "flipper_connected": bool(metrics.get("flipper_connected", False)),
                "flipper_battery": int(metrics.get("flipper_battery", 0)),
                "flipper_events": int(metrics.get("flipper_events", 0)),
                "delta_flipper_events": int(metrics.get("delta_flipper_events", 0)),
                "flipper_new_types": int(metrics.get("flipper_new_types", 0)),
                "flipper_event_rate": float(metrics.get("flipper_event_rate", 0.0)),
                "targets_present": bool(metrics.get("targets_present", False)),
                "engine_health": float(metrics.get("engine_health", 0.0)),
                "curiosity": float(metrics.get("curiosity", 0.0)),
                "mimikatz_creds": int(metrics.get("mimikatz_cred_count", 0)),
                "delta_mimikatz_creds": int(metrics.get("delta_mimikatz_creds", 0)),
                "krawl_hits": int(metrics.get("krawl_hits", 0)),
                "krawl_creds": int(metrics.get("krawl_creds", 0)),
                "delta_krawl_hits": int(metrics.get("delta_krawl_hits", 0)),
                "delta_krawl_creds": int(metrics.get("delta_krawl_creds", 0)),
                "tools_ready": bool(metrics.get("tools_ready", False)),
                "lr_scale": round(self._lr_scale, 4),
                "reward_mean": round(self._reward_mean, 4),
                # Mirrored here because /api/status forwards the observation
                # block verbatim, so the breakdown reaches the web API too.
                "reward_breakdown": breakdown,
            },
        }
        # Reward signal for learners (plugins/companion_brain.py): one small
        # dict overwritten every reward tick on the frame state (main.py copies
        # it into the root shared_state) and on the persistent root dict.
        signal = {
            "total": round(reward, 6),
            "pre_clamp": breakdown["pre_clamp"],
            "terms": dict(breakdown["terms"]),
            "ts": round(time.time(), 3),
        }
        if isinstance(shared_state, dict):
            try:
                shared_state["a2c_brain"] = self.state
                shared_state["reward_signal"] = signal
            except Exception:
                pass
        root_state = self._shared_state
        if isinstance(root_state, dict) and root_state is not shared_state:
            try:
                root_state["reward_signal"] = signal
            except Exception:
                pass
        self._update_overlay()
        self._companion_brain_hook = self._notify_companion_brain(
            shared_state, signal
        )

        if self.debug:
            logger.info(
                "[A2C Brain] action=%s reward=%.3f value=%.3f probs=%s",
                action_name,
                reward,
                value,
                self.state["action_probs"],
            )

    def on_stop(self):
        if not self.enabled:
            return
        if self._started:
            self._save_state()
        self._started = False
        ui = self._ui
        if ui is not None:
            unregister = getattr(ui, "unregister_renderer", None)
            if callable(unregister):
                try:
                    unregister("a2c_brain")
                except Exception:
                    pass
            remove_element = getattr(ui, "remove_element", None)
            if callable(remove_element):
                try:
                    remove_element("a2c_brain")
                except Exception:
                    pass
            remove_chip = getattr(ui, "remove_chip", None)
            if callable(remove_chip):
                try:
                    remove_chip("a2c_brain")
                except Exception:
                    pass
        self._overlay = None
        self._ui = None
        self._shared_state = None
        logger.info("[A2C Brain] stopped")

    # ------------------------------------------------------------------
    # Observation and reward
    # ------------------------------------------------------------------

    @staticmethod
    def _safe_int(value):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0
        if not math.isfinite(number):
            return 0
        return int(number)

    @staticmethod
    def _counter(value, fallback):
        """Monotonic counter read: malformed/negative values keep *fallback*."""
        try:
            number = float(value)
        except (TypeError, ValueError):
            return fallback
        if not math.isfinite(number):
            return fallback
        return max(0, int(number))

    def _telemetry(self, shared_state):
        """Read telemetry from Bettercap, or fall back to capture engines.

        The capture_engines block always contributes the live engine count
        (summary.running) and the cracked credentials list — even when a
        "bettercap" block is present — since nothing in this repo publishes
        that block today and without these fields the reward stayed pinned
        at 0 on a healthy capture stack.  Bettercap, when present, supplies
        the AP / client / error / HTTP fields instead.
        """
        source = "none"
        ap_count = client_count = error_count = http_status = 0
        running_count = 0
        cracks = []
        capture_error = None

        if isinstance(shared_state, dict):
            capture = shared_state.get("capture_engines")
            if isinstance(capture, dict) and capture:
                summary = capture.get("summary")
                if isinstance(summary, dict):
                    capture_error = max(
                        0,
                        self._safe_int(summary.get("error", 0))
                        + self._safe_int(summary.get("failed", 0)),
                    )
                    running_count = max(
                        0, self._safe_int(summary.get("running", 0))
                    )
                raw_cracks = capture.get("cracks")
                if not isinstance(raw_cracks, list) and isinstance(summary, dict):
                    raw_cracks = summary.get("cracks")
                if isinstance(raw_cracks, list):
                    cracks = [c for c in raw_cracks if isinstance(c, dict)]
            bettercap = shared_state.get("bettercap")
            if isinstance(bettercap, dict) and bettercap:
                source = "bettercap"
                ap_count = max(0, self._safe_int(bettercap.get("ap_count", 0)))
                client_count = max(0, self._safe_int(bettercap.get("client_count", 0)))
                error_count = max(0, self._safe_int(bettercap.get("error_count", 0)))
                http_status = max(0, self._safe_int(bettercap.get("last_http_status", 0)))
            elif capture_error is not None:
                source = "capture_engines"
                error_count = capture_error
        return (
            source,
            ap_count,
            client_count,
            error_count,
            http_status,
            running_count,
            cracks,
        )

    @staticmethod
    def _crack_ids(cracks):
        ids = []
        for crack in cracks or []:
            if not isinstance(crack, dict):
                continue
            key = crack.get("key")
            if isinstance(key, str) and key:
                ids.append(key)
            else:
                ids.append(f"{crack.get('ssid', '')}|{crack.get('passwd', '')}")
        return ids

    def _pet_block(self, shared_state):
        """shared_state["pet"] from this frame, else the persistent root dict."""
        if isinstance(shared_state, dict):
            pet = shared_state.get("pet")
            if isinstance(pet, dict):
                return pet
        root = self._shared_state
        if isinstance(root, dict):
            pet = root.get("pet")
            if isinstance(pet, dict):
                return pet
        return None

    def _companion_block(self, shared_state):
        """shared_state["companion"] from this frame, else the persistent root."""
        if isinstance(shared_state, dict):
            companion = shared_state.get("companion")
            if isinstance(companion, dict):
                return companion
        root = self._shared_state
        if isinstance(root, dict):
            companion = root.get("companion")
            if isinstance(companion, dict):
                return companion
        return None

    @staticmethod
    def _num_or_none(value):
        """Finite float from a number or numeric string, else None."""
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, str):
            value = value.strip().rstrip("%").strip()
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    def _clean_counters(self, raw):
        """{kind: count} with kind lower-cased and counts non-negative ints."""
        counters = {}
        if not isinstance(raw, dict):
            return counters
        for key, value in raw.items():
            kind = str(key).strip().lower()
            number = self._num_or_none(value)
            if not kind or number is None or number <= 0:
                continue
            counters[kind] = counters.get(kind, 0) + int(number)
        return counters

    @staticmethod
    def _flipper_type_of(event):
        for key in ("type", "kind", "event", "category", "name", "label", "class"):
            value = event.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip().lower()
        return ""

    @classmethod
    def _flipper_event_list(cls, raw):
        """Normalise a flipper_events value into ordered [(event_id, type), ...]."""
        events = []
        if isinstance(raw, dict):
            for key in ("events", "items", "recent", "recent_events", "history"):
                value = raw.get(key)
                if isinstance(value, (list, tuple)):
                    raw = value
                    break
            else:
                return []
        if not isinstance(raw, (list, tuple)):
            return []
        for index, item in enumerate(raw):
            if isinstance(item, dict):
                event_id = ""
                for key in ("id", "seq", "uid", "key", "event_id"):
                    value = item.get(key)
                    if isinstance(value, (str, int)) and not isinstance(value, bool):
                        text = str(value).strip()
                        if text:
                            event_id = text
                            break
                kind = cls._flipper_type_of(item)
                if not event_id:
                    ts = item.get("ts", item.get("time", item.get("timestamp", "")))
                    payload = item.get("value", item.get("data", item.get("text", "")))
                    event_id = f"{kind or 'event'}|{ts}|{payload}|{index}"
                events.append((event_id, kind))
            elif isinstance(item, str) and item.strip():
                text = item.strip()
                kind = text
                for sep in (":", "|"):
                    if sep in kind:
                        kind = kind.split(sep, 1)[0]
                events.append((text, kind.strip().lower()))
            elif isinstance(item, (int, float)) and not isinstance(item, bool):
                events.append((str(int(item)), ""))
        return events

    def _flipper_source(self, shared_state):
        """Read the optional Flipper bridge blocks tolerantly (never raises).

        Understands shared_state["flipper"] (connected / battery / events /
        counters / total_events / event_rate / pending), shared_state
        ["flipper_events"] as an event list or a dict of events + counters +
        total + rate, and a bare shared_state["flipper_counters"] mapping of
        event type -> count.  A frame-dict value wins over the persistent root.
        """
        flipper = None
        raw_events = None
        counters = {}
        total = None
        rate = None
        pending = 0
        for source in (shared_state, self._shared_state):
            if not isinstance(source, dict):
                continue
            block = source.get("flipper")
            if isinstance(block, dict) and flipper is None:
                flipper = block
            if raw_events is None and source.get("flipper_events") is not None:
                raw_events = source.get("flipper_events")
            extra = source.get("flipper_counters")
            if isinstance(extra, dict) and not counters:
                counters = self._clean_counters(extra)
        if isinstance(flipper, dict):
            if raw_events is None:
                for key in ("flipper_events", "events", "recent_events"):
                    if flipper.get(key) is not None:
                        raw_events = flipper.get(key)
                        break
            block_counters = flipper.get(
                "counters", flipper.get("event_counts", flipper.get("event_types"))
            )
            if isinstance(block_counters, dict) and not counters:
                counters = self._clean_counters(block_counters)
            for key in ("total_events", "event_count", "events_count",
                        "events_total", "total"):
                if total is None:
                    total = self._num_or_none(flipper.get(key))
            if total is None:
                total = self._num_or_none(flipper.get("events"))
            rate = self._num_or_none(flipper.get("event_rate", flipper.get("rate")))
            pending = max(
                pending,
                self._safe_int(flipper.get("pending_events", flipper.get("pending", 0))),
            )
        if isinstance(raw_events, dict):
            inner_counters = raw_events.get("counters", raw_events.get("event_counts"))
            if isinstance(inner_counters, dict) and not counters:
                counters = self._clean_counters(inner_counters)
            if total is None:
                for key in ("total", "count", "total_events", "event_count", "events_total"):
                    total = self._num_or_none(raw_events.get(key))
                    if total is not None:
                        break
            if rate is None:
                rate = self._num_or_none(raw_events.get("rate", raw_events.get("event_rate")))
            pending = max(
                pending,
                self._safe_int(raw_events.get("pending", raw_events.get("pending_events", 0))),
            )
        elif isinstance(raw_events, (int, float)) and not isinstance(raw_events, bool):
            if total is None:
                total = self._num_or_none(raw_events)
        events = self._flipper_event_list(raw_events)

        connected = None
        if isinstance(flipper, dict):
            for key in ("connected", "online", "is_connected", "link", "linked"):
                if key in flipper:
                    connected = self._truthy(flipper.get(key))
                    break
        battery = 0
        battery_known = False
        if isinstance(flipper, dict):
            for key in ("battery", "battery_pct", "battery_level", "battery_percent",
                        "battery_percentage"):
                if flipper.get(key) is None:
                    continue
                value = flipper.get(key)
                number = self._num_or_none(value)
                if number is None:
                    continue
                if 0.0 < number <= 1.0 and not isinstance(value, int):
                    number *= 100.0
                battery = int(round(max(0.0, min(100.0, number))))
                battery_known = True
                break
        present = bool(flipper) or bool(events) or bool(counters) or total is not None or battery_known
        if connected is None:
            connected = present
        return {
            "present": present,
            "connected": bool(connected),
            "battery": battery,
            "battery_known": battery_known,
            "events": events,
            "counters": counters,
            "total": total,
            "rate": rate,
            "pending": pending,
        }

    def _engine_status(self, shared_state, running_count):
        """(engine_health 0..1, engines_degraded) from capture_engines.summary."""
        total = 0
        bad = 0
        for source in (shared_state, self._shared_state):
            if not isinstance(source, dict):
                continue
            capture = source.get("capture_engines")
            summary = capture.get("summary") if isinstance(capture, dict) else None
            if isinstance(summary, dict) and summary:
                total = self._safe_int(summary.get("total", 0) or 0)
                bad = (
                    self._safe_int(summary.get("degraded", 0) or 0)
                    + self._safe_int(summary.get("error", 0) or 0)
                    + self._safe_int(summary.get("failed", 0) or 0)
                )
                break
        running = max(0, int(running_count or 0))
        total = max(0, int(total or 0))
        bad = max(0, int(bad or 0))
        if total > 0:
            health = round(min(1.0, running / float(total)), 4)
        else:
            health = 1.0 if running > 0 else 0.0
        degraded = bad > 0 or (total > 0 and running <= 0)
        return health, degraded

    _MIMIKATZ_SOURCE_TOKENS = ("mimikatz", "pypykatz")

    @classmethod
    def _is_mimikatz_crack(cls, crack):
        """True when a capture_engines crack came from a mimikatz potfile."""
        if not isinstance(crack, dict):
            return False
        for key in ("potfile_source", "potfile", "source", "potfile_name", "engine"):
            value = crack.get(key)
            if isinstance(value, str) and value.strip():
                low = value.strip().lower()
                if any(token in low for token in cls._MIMIKATZ_SOURCE_TOKENS):
                    return True
        return False

    def _mimikatz_potfile_ids(self, shared_state):
        """Credential keys from handshakes/mimikatz.potfile (via capture run_dir)."""
        capture = {}
        for source in (shared_state, self._shared_state):
            if isinstance(source, dict):
                block = source.get("capture_engines")
                if isinstance(block, dict) and block:
                    capture = block
                    break
        potfile = None
        paths = capture.get("paths") if isinstance(capture.get("paths"), dict) else {}
        for candidate in (capture.get("mimikatz_potfile"), paths.get("mimikatz_potfile")):
            if isinstance(candidate, str) and candidate.strip():
                potfile = Path(candidate)
                break
        if potfile is None:
            run_dir = capture.get("run_dir")
            if isinstance(run_dir, str) and run_dir.strip():
                potfile = Path(run_dir).expanduser() / "handshakes" / "mimikatz.potfile"
        if potfile is None:
            return []
        try:
            stat = potfile.stat()
        except OSError:
            return []
        cache_key = (str(potfile), stat.st_mtime_ns, stat.st_size)
        cache = self._mimikatz_potfile_cache
        if isinstance(cache, tuple) and len(cache) == 2 and cache[0] == cache_key:
            return list(cache[1])
        ids = []
        try:
            with open(potfile, "rb") as handle:
                text = handle.read(262144).decode("utf-8", "replace")
            for line in text.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if ":" in line:
                    account, _, secret = line.partition(":")
                    ids.append(f"{account.strip()}|{secret.strip()}")
                else:
                    ids.append(line)
        except OSError:
            ids = []
        ids = list(dict.fromkeys(ids))
        self._mimikatz_potfile_cache = (cache_key, list(ids))
        return ids

    def _mimikatz_credential_ids(self, shared_state, cracks):
        """Unique mimikatz credential keys: cracks feed + mimikatz.potfile lines."""
        ids = []
        for crack in cracks or []:
            if not self._is_mimikatz_crack(crack):
                continue
            key = crack.get("key")
            if isinstance(key, str) and key:
                ids.append(key)
            else:
                ids.append(f"{crack.get('ssid', '')}|{crack.get('passwd', '')}")
        ids.extend(self._mimikatz_potfile_ids(shared_state))
        return list(dict.fromkeys(ids))

    def _krawl_block(self, shared_state):
        """shared_state["krawl_honeypot"] (or ["krawl"]) from frame, then root."""
        for source in (shared_state, self._shared_state):
            if not isinstance(source, dict):
                continue
            for key in ("krawl_honeypot", "krawl"):
                block = source.get(key)
                if isinstance(block, dict) and block:
                    return block
        return None

    def _build_observation(self, shared_state):
        (
            source,
            ap_count,
            client_count,
            error_count,
            http_status,
            running_count,
            cracks,
        ) = self._telemetry(shared_state)

        prev_ap = int(self._last_metrics["ap_count"]) if self._last_metrics else ap_count
        prev_clients = (
            int(self._last_metrics["client_count"]) if self._last_metrics else client_count
        )

        delta_ap = ap_count - prev_ap
        delta_clients = client_count - prev_clients

        crack_ids = list(dict.fromkeys(self._crack_ids(cracks)))
        # Dedupe against every crack ever paid (persisted in the state file),
        # not just the previous tick's list — potfile lists are capped and
        # rotate, so a crack that slides out and back must not pay again.
        new_crack_ids = [
            crack_id for crack_id in crack_ids if crack_id not in self._seen_cracks
        ]
        delta_cracks = len(new_crack_ids)
        if new_crack_ids:
            self._remember_cracks(new_crack_ids)

        # Optional shared_state["pet"] (plugins/pet_actions.py): monotonic fed /
        # plays counters.  Missing block or bad values carry the last counts
        # forward so a blink never makes the same increment pay twice.
        prev_pet_fed = (
            int(self._last_metrics.get("pet_fed", 0) or 0) if self._last_metrics else 0
        )
        prev_pet_plays = (
            int(self._last_metrics.get("pet_plays", 0) or 0) if self._last_metrics else 0
        )
        pet = self._pet_block(shared_state)
        pet_present = isinstance(pet, dict)
        if pet_present:
            pet_fed = self._counter(pet.get("fed", prev_pet_fed), prev_pet_fed)
            pet_plays = self._counter(pet.get("plays", prev_pet_plays), prev_pet_plays)
        else:
            pet_fed, pet_plays = prev_pet_fed, prev_pet_plays
        delta_pet_fed = max(0, pet_fed - prev_pet_fed)
        delta_pet_plays = max(0, pet_plays - prev_pet_plays)

        # Optional shared_state["companion"] (plugins/companions.py): the
        # monotonic "useful" counter is handled exactly like pet fed/plays.
        prev_companion_useful = (
            int(self._last_metrics.get("companion_useful", 0) or 0)
            if self._last_metrics else 0
        )
        companion = self._companion_block(shared_state)
        companion_present = isinstance(companion, dict)
        if companion_present:
            companion_useful = self._counter(
                companion.get("useful", prev_companion_useful), prev_companion_useful
            )
        else:
            companion_useful = prev_companion_useful
        delta_companion_useful = max(0, companion_useful - prev_companion_useful)

        # Flipper Zero events (optional shared_state["flipper"] /
        # ["flipper_events"] / ["flipper_counters"]): new unique event ids pay
        # once (persisted seen_flipper), new event kinds pay the decaying
        # curiosity bonus, and the totals feed the observation fields.
        flipper = self._flipper_source(shared_state)
        prev_flipper_events = (
            max(0, int(self._last_metrics.get("flipper_events", 0) or 0))
            if self._last_metrics else 0
        )
        prev_counters = (
            self._last_metrics.get("flipper_counters")
            if self._last_metrics else None
        )
        if not isinstance(prev_counters, dict):
            prev_counters = {}
        candidate_ids = []
        candidate_types = []
        for event_id, kind in flipper["events"]:
            candidate_ids.append(event_id)
            if kind:
                candidate_types.append(kind)
        counter_new = 0
        counters = flipper["counters"]
        has_event_ids = bool(candidate_ids)
        for kind, count in counters.items():
            prev_count = self._safe_int(prev_counters.get(kind, 0))
            if count > prev_count:
                counter_new += count - prev_count
                if not has_event_ids:
                    # Counters-only bridge: each count increment is one event.
                    for number in range(prev_count + 1, count + 1):
                        candidate_ids.append(f"{kind}#{number}")
            if count > 0:
                candidate_types.append(kind)
        ordered_ids = list(dict.fromkeys(candidate_ids))
        new_flipper_ids = [
            event_id for event_id in ordered_ids
            if event_id not in self._seen_flipper
        ]
        if new_flipper_ids:
            self._remember_flipper(new_flipper_ids)
        observed_flipper_types = list(dict.fromkeys(
            kind for kind in candidate_types if kind
        ))
        observed_kinds = list(observed_flipper_types)
        if delta_ap > 0:
            observed_kinds.append("ap")
        if delta_clients > 0:
            observed_kinds.append("client")
        observed_kinds = list(dict.fromkeys(observed_kinds))
        new_event_kinds = [
            kind for kind in observed_kinds if kind not in self._seen_kinds
        ]
        new_flipper_types = [
            kind for kind in new_event_kinds if kind in observed_flipper_types
        ]
        if new_event_kinds:
            self._remember_kinds(new_event_kinds)

        if flipper["total"] is not None:
            flipper_events = max(prev_flipper_events, int(flipper["total"]))
        elif counters:
            flipper_events = prev_flipper_events + counter_new
        else:
            flipper_events = prev_flipper_events + len(new_flipper_ids)
        delta_flipper_events = max(0, flipper_events - prev_flipper_events)

        now_mono = time.monotonic()
        elapsed = None
        if self._last_obs_monotonic is not None:
            elapsed = max(now_mono - self._last_obs_monotonic, 0.001)
        self._last_obs_monotonic = now_mono
        if flipper["rate"] is not None:
            flipper_event_rate = max(0.0, min(float(flipper["rate"]), 10000.0))
        elif elapsed is not None:
            flipper_event_rate = min(delta_flipper_events / elapsed, 10000.0)
        else:
            flipper_event_rate = 0.0
        flipper_event_rate = round(flipper_event_rate, 3)

        targets_present = bool(
            ap_count > 0
            or client_count > 0
            or delta_flipper_events > 0
            or new_flipper_ids
            or flipper["pending"] > 0
        )
        engine_health, engines_degraded = self._engine_status(
            shared_state, running_count
        )

        # Mimikatz credentials: cracks from the mimikatz potfile plus new
        # lines of handshakes/mimikatz.potfile; each new key pays once ever.
        mimikatz_ids = self._mimikatz_credential_ids(shared_state, cracks)
        new_mimikatz_ids = [
            cred_id for cred_id in mimikatz_ids
            if cred_id not in self._seen_mimikatz
        ]
        if new_mimikatz_ids:
            self._remember_mimikatz(new_mimikatz_ids)

        # Krawl honeypot counters (shared_state["krawl_honeypot"] or ["krawl"]):
        # monotonic hits / creds, paid once per increment like pet / companion.
        prev_krawl_hits = (
            int(self._last_metrics.get("krawl_hits", 0) or 0) if self._last_metrics else 0
        )
        prev_krawl_creds = (
            int(self._last_metrics.get("krawl_creds", 0) or 0) if self._last_metrics else 0
        )
        krawl = self._krawl_block(shared_state)
        if isinstance(krawl, dict):
            hits_raw = None
            for key in ("hits", "honeypot_triggers", "triggers", "honeypot_hits"):
                if krawl.get(key) is not None:
                    hits_raw = krawl.get(key)
                    break
            creds_raw = None
            for key in ("creds", "credentials_captured", "credentials", "creds_captured"):
                if krawl.get(key) is not None:
                    creds_raw = krawl.get(key)
                    break
            krawl_hits = (
                self._counter(hits_raw, prev_krawl_hits)
                if hits_raw is not None else prev_krawl_hits
            )
            krawl_creds = (
                self._counter(creds_raw, prev_krawl_creds)
                if creds_raw is not None else prev_krawl_creds
            )
        else:
            krawl_hits, krawl_creds = prev_krawl_hits, prev_krawl_creds
        delta_krawl_hits = max(0, krawl_hits - prev_krawl_hits)
        delta_krawl_creds = max(0, krawl_creds - prev_krawl_creds)

        tools_ready = running_count >= self.tools_ready_threshold

        is_error_status = 1.0 if http_status >= 400 else 0.0
        passive_prev = 1.0 if self._prev_action_name in self.PASSIVE_ACTIONS else 0.0

        obs = [
            1.0,
            min(ap_count / 40.0, 1.0),
            min(client_count / 100.0, 1.0),
            max(-1.0, min(delta_ap / 5.0, 1.0)),
            max(-1.0, min(delta_clients / 8.0, 1.0)),
            min(error_count / 10.0, 1.0),
            is_error_status,
            passive_prev,
        ]

        metrics = {
            "source": source,
            "ap_count": ap_count,
            "client_count": client_count,
            "error_count": error_count,
            "delta_ap": delta_ap,
            "delta_clients": delta_clients,
            "http_status": http_status,
            "running_count": running_count,
            "crack_ids": crack_ids,
            "crack_count": len(crack_ids),
            "new_crack_ids": new_crack_ids,
            "delta_cracks": delta_cracks,
            "pet_present": pet_present,
            "pet_fed": pet_fed,
            "pet_plays": pet_plays,
            "delta_pet_fed": delta_pet_fed,
            "delta_pet_plays": delta_pet_plays,
            "companion_present": companion_present,
            "companion_useful": companion_useful,
            "delta_companion_useful": delta_companion_useful,
            "flipper_present": flipper["present"],
            "flipper_connected": flipper["connected"],
            "flipper_battery": flipper["battery"],
            "flipper_battery_known": flipper["battery_known"],
            "flipper_events": flipper_events,
            "delta_flipper_events": delta_flipper_events,
            "new_flipper_ids": new_flipper_ids,
            "new_flipper_types": new_flipper_types,
            "flipper_new_types": len(new_flipper_types),
            "flipper_event_rate": flipper_event_rate,
            "flipper_counters": dict(counters),
            "flipper_types": observed_flipper_types,
            "new_event_kinds": new_event_kinds,
            "targets_present": targets_present,
            "engine_health": engine_health,
            "engines_degraded": engines_degraded,
            "curiosity_level": round(self._curiosity_level, 6),
            "curiosity": round(self._curiosity_level, 4),
            "new_mimikatz_ids": new_mimikatz_ids,
            "mimikatz_cred_count": len(mimikatz_ids),
            "delta_mimikatz_creds": len(new_mimikatz_ids),
            "krawl_hits": krawl_hits,
            "krawl_creds": krawl_creds,
            "delta_krawl_hits": delta_krawl_hits,
            "delta_krawl_creds": delta_krawl_creds,
            "tools_ready": tools_ready,
        }
        return obs, metrics

    @classmethod
    def _empty_terms(cls):
        return {name: 0.0 for name in cls.REWARD_TERMS}

    def _remember_cracks(self, crack_ids):
        """Record crack keys as paid; bounded so the state file stays small."""
        added = False
        for crack_id in crack_ids:
            if not isinstance(crack_id, str) or not crack_id:
                continue
            if crack_id in self._seen_cracks:
                continue
            self._seen_cracks.add(crack_id)
            self._seen_crack_order.append(crack_id)
            added = True
        while len(self._seen_crack_order) > self.seen_cracks_limit:
            dropped = self._seen_crack_order.pop(0)
            self._seen_cracks.discard(dropped)
        if added:
            self._seen_cracks_dirty = True
        return added

    def _remember_flipper(self, event_ids):
        """Record Flipper event ids as paid; bounded by flipper_seen_limit."""
        added = False
        for event_id in event_ids:
            if not isinstance(event_id, str) or not event_id:
                continue
            if event_id in self._seen_flipper:
                continue
            self._seen_flipper.add(event_id)
            self._seen_flipper_order.append(event_id)
            added = True
        while len(self._seen_flipper_order) > self.flipper_seen_limit:
            dropped = self._seen_flipper_order.pop(0)
            self._seen_flipper.discard(dropped)
        if added:
            self._seen_flipper_dirty = True
        return added

    def _remember_kinds(self, kinds):
        """Record event kinds already paid for by the curiosity term."""
        added = False
        for kind in kinds:
            if not isinstance(kind, str) or not kind:
                continue
            if kind in self._seen_kinds:
                continue
            self._seen_kinds.add(kind)
            self._seen_kind_order.append(kind)
            added = True
        limit = max(32, self.flipper_seen_limit)
        while len(self._seen_kind_order) > limit:
            dropped = self._seen_kind_order.pop(0)
            self._seen_kinds.discard(dropped)
        if added:
            self._seen_flipper_dirty = True
        return added

    def _remember_mimikatz(self, credential_ids):
        """Record mimikatz credential keys as paid; bounded like seen_cracks."""
        added = False
        for cred_id in credential_ids:
            if not isinstance(cred_id, str) or not cred_id:
                continue
            if cred_id in self._seen_mimikatz:
                continue
            self._seen_mimikatz.add(cred_id)
            self._seen_mimikatz_order.append(cred_id)
            added = True
        while len(self._seen_mimikatz_order) > self.mimikatz_seen_limit:
            dropped = self._seen_mimikatz_order.pop(0)
            self._seen_mimikatz.discard(dropped)
        if added:
            self._seen_mimikatz_dirty = True
        return added

    def _reward_terms(self, previous_metrics, current_metrics, action_name):
        """Per-term reward for one transition (no streak, no floor, no clamp)."""
        terms = self._empty_terms()
        terms["discovery"] = (
            self.reward_new_ap
            * max(0, current_metrics["ap_count"] - previous_metrics["ap_count"])
            + self.reward_new_client
            * max(
                0, current_metrics["client_count"] - previous_metrics["client_count"]
            )
        )
        delta_errors = (
            current_metrics["error_count"] - previous_metrics["error_count"]
        )
        error_term = -self.penalty_new_error * max(0, delta_errors)
        error_term += self.reward_error_recovery * max(0, -delta_errors)
        if current_metrics.get("http_status", 0) >= 400:
            error_term -= self.penalty_http_error
        terms["errors"] = error_term

        # Capture-stack progress: every new crack is the jackpot, each engine
        # that comes up pays, and a healthy running stack keeps a small drip.
        terms["cracks"] = self.reward_crack * max(
            0, int(current_metrics.get("delta_cracks", 0) or 0)
        )
        prev_running = int(previous_metrics.get("running_count", 0) or 0)
        cur_running = int(current_metrics.get("running_count", 0) or 0)
        terms["engines_up"] = self.reward_engine_up * max(
            0, cur_running - prev_running
        )
        terms["engines_running"] = self.reward_engine_running * max(0, cur_running)
        # Pet interactions (shared_state["pet"] fed / plays counters): paid
        # once per increment, no matter how many increments land in one tick.
        terms["pet"] = (
            self.reward_pet_fed
            * max(0, int(current_metrics.get("delta_pet_fed", 0) or 0))
            + self.reward_pet_plays
            * max(0, int(current_metrics.get("delta_pet_plays", 0) or 0))
        )
        # Companion help events (shared_state["companion"]["useful"]): paid
        # once per increment like the pet counters.  The term is optional: it
        # is left out of the dict until a companion block has been seen, so
        # deployments without plugins/companions.py keep the old term set.
        terms["companion"] = self.reward_companion * max(
            0, int(current_metrics.get("delta_companion_useful", 0) or 0)
        )
        if (
            not (
                current_metrics.get("companion_present")
                or previous_metrics.get("companion_present")
            )
            and not terms["companion"]
        ):
            terms.pop("companion", None)
        # Flipper Zero: every new event id pays once (persisted seen_flipper)
        # and an event type seen for the first time pays a smaller bonus.
        terms["flipper"] = (
            self.reward_flipper_event
            * len(current_metrics.get("new_flipper_ids", []) or [])
            + self.reward_flipper_new_type
            * len(current_metrics.get("new_flipper_types", []) or [])
        )
        # Curiosity: a newly observed Flipper/AP event kind pays reward_curiosity
        # times the curiosity level, which decays every scored tick.
        curiosity_level = current_metrics.get("curiosity_level")
        if (
            not isinstance(curiosity_level, (int, float))
            or isinstance(curiosity_level, bool)
            or not math.isfinite(float(curiosity_level))
        ):
            curiosity_level = self._curiosity_level
        curiosity_level = max(0.0, min(1.0, float(curiosity_level)))
        terms["curiosity"] = round(
            self.reward_curiosity
            * len(current_metrics.get("new_event_kinds", []) or [])
            * curiosity_level,
            6,
        )
        # Mimikatz credentials: every new credential key pays once ever.
        terms["mimikatz"] = self.reward_mimikatz_cred * len(
            current_metrics.get("new_mimikatz_ids", []) or []
        )
        # Krawl honeypot: passive reward for new trap hits / captured logins.
        terms["krawl"] = (
            self.reward_krawl_hit
            * max(0, int(current_metrics.get("delta_krawl_hits", 0) or 0))
            + self.reward_krawl_cred
            * max(0, int(current_metrics.get("delta_krawl_creds", 0) or 0))
        )
        # Tools up to speed: once when engines newly reach the threshold
        # running count after boot (re-arms if the stack drops below it).
        was_ready = (
            bool(previous_metrics.get("tools_ready"))
            if isinstance(previous_metrics, dict) else False
        )
        if current_metrics.get("tools_ready") and not was_ready:
            terms["tools_ready"] = self.reward_tools_ready
        # Idle pays the passive penalty (plus an extra one while targets are
        # pending); cooldown is the free backoff (0.00).
        if action_name == "idle":
            terms["passive"] -= self.penalty_passive
            if current_metrics.get("targets_present"):
                terms["passive"] -= self.penalty_idle_with_targets
        # Targeting: only when Bettercap publishes AP/client counts. The
        # capture_engines fallback has no AP feed, so no dead penalties there.
        if current_metrics.get("source") == "bettercap":
            ap_count = max(0, int(current_metrics.get("ap_count", 0) or 0))
            client_count = max(0, int(current_metrics.get("client_count", 0) or 0))
            if action_name == "focus_ap" and client_count > 0:
                terms["targeting"] += self.reward_focus_ap
            elif action_name == "channel_hop":
                if ap_count > 0:
                    terms["targeting"] += self.reward_hop_ap
                else:
                    terms["targeting"] -= self.penalty_hop_empty
        return {name: round(value, 6) for name, value in terms.items()}

    def _compute_reward(self, previous_metrics, current_metrics, action_name):
        """Unclamped sum of the transition terms; *action_name* produced it."""
        terms = self._reward_terms(previous_metrics, current_metrics, action_name)
        return round(
            sum(terms.get(name, 0.0) for name in self.REWARD_TERMS if name != "floor"),
            6,
        )

    def _score_transition(
        self,
        previous_metrics,
        current_metrics,
        previous_action,
        action_name,
        shared_state,
    ):
        """Sum every term, apply the healthy-stack floor, then clamp.

        Returns (clamped_reward, breakdown).  The breakdown is self-describing:
        `terms` sums to `pre_clamp`; `capped` says whether `reward_clip`
        changed it; `reason` is "ok", "capped", "healthy_floor" or "baseline".
        """
        terms = self._reward_terms(previous_metrics, current_metrics, previous_action)
        # Curiosity decays once per scored tick, after it was priced above.
        self._curiosity_level = max(
            0.0, min(1.0, self._curiosity_level * self.curiosity_decay)
        )
        # Small penalty when the policy sits on passive actions twice in a row.
        if (
            action_name in self.PASSIVE_ACTIONS
            and previous_action in self.PASSIVE_ACTIONS
        ):
            terms["passive"] = round(
                terms["passive"] - self.penalty_passive_streak, 6
            )
        msf_reward, msf_detail = self._drain_metasploit_actions(shared_state)
        terms["metasploit_actions"] = round(msf_reward, 6)

        # Repeated same action with no result: every repeat_no_result ticks in
        # a row that keep the same action and pay nothing else, the repeat
        # term takes -penalty_repeat and its counter restarts.
        has_result = any(
            abs(terms.get(name, 0.0)) > 1e-9
            for name in (
                "cracks", "engines_up", "discovery", "errors", "targeting",
                "metasploit_actions", "pet", "companion", "flipper",
                "curiosity", "mimikatz", "krawl", "tools_ready",
            )
        )
        if action_name == previous_action and not has_result:
            self._repeat_streak += 1
            if self._repeat_streak >= self.repeat_no_result:
                terms["repeat"] = round(-self.penalty_repeat, 6)
                self._repeat_streak = 0
        else:
            self._repeat_streak = 0

        running = max(0, self._safe_int(current_metrics.get("running_count", 0)))
        healthy = running > 0
        pre_floor = round(
            sum(terms.get(name, 0.0) for name in self.REWARD_TERMS if name != "floor"),
            6,
        )

        # Healthy-stack floor: with engines running, passive/error penalties
        # can never zero out (or flip) the running-engine drip.
        floor = 0.0
        if healthy and pre_floor < terms["engines_running"]:
            floor = round(terms["engines_running"] - pre_floor, 6)
        terms["floor"] = floor

        pre_clamp = round(pre_floor + floor, 6)
        clamped = max(-self.reward_clip, min(self.reward_clip, pre_clamp))
        capped = clamped != pre_clamp
        if capped:
            reason = "capped"
        elif floor > 0:
            reason = "healthy_floor"
        else:
            reason = "ok"
        breakdown = {
            "terms": terms,
            "pre_clamp": pre_clamp,
            "total": round(clamped, 6),
            "capped": capped,
            "clip": self.reward_clip,
            "reward_clip": self.reward_clip,
            "healthy": healthy,
            "reason": reason,
            "metasploit": msf_detail,
        }
        return clamped, breakdown

    def _baseline_breakdown(self, metrics=None):
        """Zero breakdown for the first observation (no transition to score)."""
        running = max(0, self._safe_int((metrics or {}).get("running_count", 0)))
        terms = self._empty_terms()
        if not (metrics or {}).get("companion_present"):
            terms.pop("companion", None)
        return {
            "terms": terms,
            "pre_clamp": 0.0,
            "total": 0.0,
            "capped": False,
            "clip": self.reward_clip,
            "reward_clip": self.reward_clip,
            "healthy": running > 0,
            "reason": "baseline",
            "metasploit": {
                "module": self._metasploit_module_present(),
                "enabled": bool(self.metasploit_auto_enabled),
                "drained": False,
                "successful": 0,
                "queued": 0,
                "failed": 0,
                "reward": 0.0,
            },
        }

    # ------------------------------------------------------------------
    # Optional plugins/metasploit_auto.py integration
    # ------------------------------------------------------------------

    @staticmethod
    def _load_metasploit_auto_config(cfg):
        """Return the [plugins.metasploit_auto] table (or an empty dict).

        A nested `metasploit_auto` dict in our own config wins (tests / full
        config); otherwise the repo config.toml (or $LOKI_CONFIG_PATH) is read
        so the weights in [plugins.metasploit_auto] tune the brain without a
        code edit.
        """
        if isinstance(cfg, dict) and isinstance(cfg.get("metasploit_auto"), dict):
            return dict(cfg["metasploit_auto"])
        if tomllib is None:
            return {}
        candidates = []
        env_path = os.environ.get("LOKI_CONFIG_PATH")
        if env_path:
            candidates.append(Path(env_path))
        candidates.append(Path(__file__).resolve().parent.parent / "config.toml")
        for path in candidates:
            try:
                if not path.is_file():
                    continue
                with open(path, "rb") as handle:
                    data = tomllib.load(handle)
            except Exception:
                continue
            plugins = data.get("plugins") if isinstance(data, dict) else None
            table = plugins.get("metasploit_auto") if isinstance(plugins, dict) else None
            return dict(table) if isinstance(table, dict) else {}
        return {}

    def _metasploit_auto_module(self):
        for module_name in self.METASPLOIT_AUTO_MODULES:
            try:
                return importlib.import_module(module_name)
            except Exception:
                continue
        return None

    def _metasploit_module_present(self):
        return self._metasploit_auto_module() is not None

    @staticmethod
    def _load_companion_brain_config(cfg):
        """Return the [plugins.companion_brain] table (or an empty dict)."""
        if isinstance(cfg, dict) and isinstance(cfg.get("companion_brain"), dict):
            return dict(cfg["companion_brain"])
        if tomllib is None:
            return {}
        candidates = []
        env_path = os.environ.get("LOKI_CONFIG_PATH")
        if env_path:
            candidates.append(Path(env_path))
        candidates.append(Path(__file__).resolve().parent.parent / "config.toml")
        for path in candidates:
            try:
                if not path.is_file():
                    continue
                with open(path, "rb") as handle:
                    data = tomllib.load(handle)
            except Exception:
                continue
            plugins = data.get("plugins") if isinstance(data, dict) else None
            table = plugins.get("companion_brain") if isinstance(plugins, dict) else None
            return dict(table) if isinstance(table, dict) else {}
        return {}

    def _companion_brain_module(self):
        for module_name in self.COMPANION_BRAIN_MODULES:
            try:
                return importlib.import_module(module_name)
            except Exception:
                continue
        return None

    def _notify_companion_brain(self, shared_state, signal):
        """Hand the reward signal to an optional plugins/companion_brain.py.

        Calls module.observe(shared, signal) when defined, else
        module.drain(state) with the brain's state dict.  Import errors and
        exceptions from the hook are swallowed: the brain never depends on the
        learner being installed or healthy.  Returns the hook name used.
        """
        if not self.companion_brain_enabled:
            return None
        module = self._companion_brain_module()
        if module is None:
            return None
        try:
            observe = getattr(module, "observe", None)
            if callable(observe):
                observe(
                    shared_state if isinstance(shared_state, dict) else {},
                    signal,
                )
                return "observe"
            drain = getattr(module, "drain", None)
            if callable(drain):
                drain(self.state)
                return "drain"
        except Exception:
            logger.debug("companion_brain hook failed", exc_info=True)
        return None

    def _msf_detail(self, module=False, drained=False, counts=None, reward=0.0, error=None):
        detail = {
            "module": bool(module),
            "enabled": bool(self.metasploit_auto_enabled),
            "drained": bool(drained),
            "successful": 0,
            "queued": 0,
            "failed": 0,
            "reward": round(float(reward), 6),
        }
        if counts:
            detail["successful"] = int(counts.get("successful", 0))
            detail["queued"] = int(counts.get("queued", 0))
            detail["failed"] = int(counts.get("failed", 0))
        if error:
            detail["error"] = error
        return detail

    def _drain_metasploit_actions(self, shared_state):
        """Drain the optional metasploit_auto module into one reward term."""
        if not self.metasploit_auto_enabled:
            return 0.0, self._msf_detail(module=False)
        module = self._metasploit_auto_module()
        if module is None:
            return 0.0, self._msf_detail(module=False)
        drain = getattr(module, "drain", None)
        if not callable(drain):
            return 0.0, self._msf_detail(module=True)
        try:
            result = drain(shared_state if isinstance(shared_state, dict) else {})
        except Exception:
            logger.debug("metasploit_auto.drain failed", exc_info=True)
            return 0.0, self._msf_detail(module=True, error="drain failed")
        counts = {"successful": 0, "queued": 0, "failed": 0}
        explicit = self._read_msf_result(result, counts)
        reward = explicit
        if reward is None:
            reward = (
                self.reward_metasploit_success * counts["successful"]
                + self.reward_metasploit_queued * counts["queued"]
            )
        detail = self._msf_detail(module=True, drained=True, counts=counts, reward=reward)
        return round(reward, 6), detail

    def _read_msf_result(self, result, counts):
        """Accept the common drain() shapes; return an explicit reward or None."""
        if result is None:
            return None
        if isinstance(result, bool):
            counts["successful" if result else "failed"] += 1
            return None
        if isinstance(result, (int, float)):
            try:
                value = float(result)
            except (TypeError, ValueError):
                return None
            return value if math.isfinite(value) else None
        if isinstance(result, str):
            self._count_msf_item(result, counts)
            return None
        if isinstance(result, (list, tuple, set)):
            for item in result:
                self._count_msf_item(item, counts)
            return None
        if not isinstance(result, dict):
            return None
        explicit = None
        for key in ("reward", "reward_total", "total_reward"):
            value = result.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                number = float(value)
                if math.isfinite(number):
                    explicit = number
                    break
        numeric_counts = False
        for names, bucket in (
            (("successful", "success", "succeeded", "completed", "done", "ok"), "successful"),
            (("queued", "pending", "enqueued"), "queued"),
            (("failed", "failures", "error", "errors"), "failed"),
        ):
            for key in names:
                value = result.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    counts[bucket] += max(0, int(value))
                    numeric_counts = True
                    break
        if not numeric_counts:
            listed = False
            for key in ("actions", "results", "items", "events"):
                items = result.get(key)
                if isinstance(items, (list, tuple, set)):
                    for item in items:
                        self._count_msf_item(item, counts)
                    listed = True
            if not listed:
                status = result.get("status", result.get("state"))
                if isinstance(status, str):
                    self._count_msf_item(status, counts)
        return explicit

    def _count_msf_item(self, item, counts):
        if isinstance(item, dict):
            if item.get("status") is not None:
                status = item.get("status")
            elif item.get("state") is not None:
                status = item.get("state")
            elif item.get("result") is not None:
                status = item.get("result")
            elif item.get("outcome") is not None:
                status = item.get("outcome")
            elif isinstance(item.get("ok"), bool):
                status = "success" if item["ok"] else "failed"
            else:
                status = None
            if isinstance(status, bool):
                status = "success" if status else "failed"
            text = str(status or "").strip().lower()
        elif isinstance(item, str):
            text = item.strip().lower()
        else:
            return
        if text in self._MSF_SUCCESS_WORDS:
            counts["successful"] += 1
        elif text in self._MSF_QUEUED_WORDS:
            counts["queued"] += 1
        elif text:
            counts["failed"] += 1

    # ------------------------------------------------------------------
    # Policy, value and learning
    # ------------------------------------------------------------------

    def _policy_and_value(self, obs):
        logits = []
        for action_idx in range(len(self.ACTIONS)):
            logit = 0.0
            weights = self._actor_weights[action_idx]
            for i in range(self.FEATURES):
                logit += weights[i] * obs[i]
            if not math.isfinite(logit):
                logit = 0.0
            logits.append(logit / self.temperature)

        max_logit = max(logits) if logits else 0.0
        exp_logits = [math.exp(logit - max_logit) for logit in logits]
        denom = sum(exp_logits) or 1.0
        probs = [value / denom for value in exp_logits]

        value = 0.0
        for i in range(self.FEATURES):
            value += self._critic_weights[i] * obs[i]
        if not math.isfinite(value):
            value = 0.0
        return probs, value

    def _select_action(self, probs):
        if self.deterministic:
            best_idx = 0
            best_prob = probs[0] if probs else 0.0
            for idx, prob in enumerate(probs):
                if prob > best_prob:
                    best_idx, best_prob = idx, prob
            return int(best_idx)
        if self.epsilon > 0.0 and self._rng.random() < self.epsilon:
            allowed = [idx for idx, prob in enumerate(probs) if prob > 0.0]
            if allowed:
                return self._rng.choice(allowed)
            return self._rng.randrange(len(probs))
        choice = self._rng.random()
        cumulative = 0.0
        for idx, prob in enumerate(probs):
            cumulative += prob
            if choice <= cumulative:
                return idx
        return len(probs) - 1

    def _apply_action_mask(self, probs, metrics):
        """Zero masked actions, renormalise the rest; (probs, mask, masked names).

        idle is masked while targets are pending (an AP / client / new Flipper
        event) and cooldown is masked while the capture stack is degraded.
        """
        allowed = [True] * len(self.ACTIONS)
        masked = []
        if self.mask_idle_when_targets and metrics.get("targets_present"):
            idx = self.ACTIONS.index("idle")
            allowed[idx] = False
            masked.append("idle")
        if self.mask_cooldown_when_degraded and metrics.get("engines_degraded"):
            idx = self.ACTIONS.index("cooldown")
            allowed[idx] = False
            masked.append("cooldown")
        if not masked:
            clean = [max(0.0, float(p)) if math.isfinite(float(p)) else 0.0 for p in probs]
            total = sum(clean) or 1.0
            return [p / total for p in clean], {a: True for a in self.ACTIONS}, []
        new_probs = []
        total = 0.0
        for idx, prob in enumerate(probs):
            try:
                value = float(prob)
            except (TypeError, ValueError):
                value = 0.0
            if not allowed[idx] or not math.isfinite(value) or value < 0.0:
                value = 0.0
            new_probs.append(value)
            total += value
        if total <= 0.0:
            open_count = sum(1 for flag in allowed if flag) or 1
            new_probs = [
                (1.0 / open_count) if allowed[idx] else 0.0
                for idx in range(len(self.ACTIONS))
            ]
        else:
            new_probs = [value / total for value in new_probs]
        mask = {name: bool(allowed[idx]) for idx, name in enumerate(self.ACTIONS)}
        return new_probs, mask, masked

    def _effective_learning(self):
        """(actor_lr, critic_lr, entropy_beta) after the adaptive scales.

        adaptive_lr anneals the learning rate by _lr_scale (lr_min_scale ..
        1.0); the entropy bonus is entropy_beta x _entropy_scale, floored at
        min(entropy_min, entropy_beta) so a configured 0 stays 0.
        """
        lr_scale = self._lr_scale if self.adaptive_lr else 1.0
        entropy_scale = self._entropy_scale if self.entropy_decay < 1.0 else 1.0
        beta = self.entropy_beta * entropy_scale
        beta_floor = min(self.entropy_min, self.entropy_beta)
        if beta < beta_floor:
            beta = beta_floor
        return self.actor_lr * lr_scale, self.critic_lr * lr_scale, beta

    def _normalized_reward(self, reward):
        """EMA reward normalization for the learner (published reward untouched)."""
        if not self.reward_norm:
            return float(reward)
        try:
            value = float(reward)
        except (TypeError, ValueError):
            value = 0.0
        if not math.isfinite(value):
            value = 0.0
        self._reward_mean = (
            (1.0 - self.reward_norm_alpha) * self._reward_mean
            + self.reward_norm_alpha * abs(value)
        )
        denom = max(self.reward_norm_floor, self._reward_mean)
        return value / denom

    def _update_a2c(self, prev_obs, prev_action, prev_probs, prev_value, reward, next_value):
        learn_reward = self._normalized_reward(reward)
        actor_lr, critic_lr, entropy_beta = self._effective_learning()
        td_target = learn_reward + (self.gamma * next_value)
        raw_advantage = td_target - prev_value
        if not math.isfinite(raw_advantage):
            return
        advantage = max(-self.advantage_clip, min(self.advantage_clip, raw_advantage))

        def _bounded(value):
            if not math.isfinite(value):
                return 0.0
            return max(-self.max_update, min(self.max_update, value))

        for feature_idx in range(self.FEATURES):
            delta = _bounded(critic_lr * advantage * prev_obs[feature_idx])
            weight = self._critic_weights[feature_idx] + delta
            self._critic_weights[feature_idx] = max(
                -self.weight_limit, min(self.weight_limit, weight)
            )

        # Entropy bonus: dH/dlogit_a = -p_a * (log p_a + H)
        entropy = 0.0
        for prob in prev_probs:
            if prob > 1e-12:
                entropy -= prob * math.log(prob)

        for action_idx in range(len(self.ACTIONS)):
            prob = prev_probs[action_idx]
            indicator = 1.0 if action_idx == prev_action else 0.0
            grad_log_prob = indicator - prob
            grad_entropy = 0.0
            if prob > 1e-12:
                grad_entropy = -prob * (math.log(prob) + entropy)
            grad = advantage * grad_log_prob + entropy_beta * grad_entropy
            for feature_idx in range(self.FEATURES):
                delta = _bounded(
                    actor_lr * grad * prev_obs[feature_idx]
                )
                weight = self._actor_weights[action_idx][feature_idx] + delta
                self._actor_weights[action_idx][feature_idx] = max(
                    -self.weight_limit, min(self.weight_limit, weight)
                )

        # Anneal after the update: the LR scale drops every update (and once
        # more when the advantage hit the clip, i.e. a spike), never below
        # lr_min_scale; the entropy-bonus scale fades toward entropy_min.
        if self.adaptive_lr:
            scale = self._lr_scale * self.lr_decay
            if abs(raw_advantage) > self.advantage_clip:
                scale *= self.lr_decay
            self._lr_scale = min(1.0, max(self.lr_min_scale, scale))
        if self.entropy_decay < 1.0:
            self._entropy_scale = max(0.0, self._entropy_scale * self.entropy_decay)

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _load_state(self):
        try:
            if not self.state_path.exists():
                return
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:
            logger.exception("[A2C Brain] failed to load state from %s", self.state_path)
            return
        if not isinstance(payload, dict):
            return

        actor = payload.get("actor_weights")
        critic = payload.get("critic_weights")
        try:
            total_steps = max(0, int(payload.get("total_steps", 0) or 0))
        except (TypeError, ValueError):
            total_steps = 0
        self._total_steps = total_steps

        seen_cracks = payload.get("seen_cracks")
        if isinstance(seen_cracks, list):
            self._seen_cracks = set()
            self._seen_crack_order = []
            self._remember_cracks(
                [key for key in seen_cracks if isinstance(key, str) and key]
            )
            self._seen_cracks_dirty = False

        seen_flipper = payload.get("seen_flipper")
        if isinstance(seen_flipper, list):
            self._seen_flipper = set()
            self._seen_flipper_order = []
            self._remember_flipper(
                [key for key in seen_flipper if isinstance(key, str) and key]
            )
        seen_kinds = payload.get("seen_kinds")
        if isinstance(seen_kinds, list):
            self._seen_kinds = set()
            self._seen_kind_order = []
            self._remember_kinds(
                [kind for kind in seen_kinds if isinstance(kind, str) and kind]
            )
        self._seen_flipper_dirty = False
        curiosity_level = payload.get("curiosity_level")
        if isinstance(curiosity_level, (int, float)) and not isinstance(curiosity_level, bool):
            try:
                value = float(curiosity_level)
            except (TypeError, ValueError):
                value = 1.0
            if math.isfinite(value):
                self._curiosity_level = max(0.0, min(1.0, value))

        seen_mimikatz = payload.get("seen_mimikatz")
        if isinstance(seen_mimikatz, list):
            self._seen_mimikatz = set()
            self._seen_mimikatz_order = []
            self._remember_mimikatz(
                [key for key in seen_mimikatz if isinstance(key, str) and key]
            )
        self._seen_mimikatz_dirty = False
        lr_scale = self._num_or_none(payload.get("lr_scale"))
        if lr_scale is not None:
            self._lr_scale = max(self.lr_min_scale, min(1.0, float(lr_scale)))
        reward_mean = self._num_or_none(payload.get("reward_mean"))
        if reward_mean is not None:
            self._reward_mean = max(0.0, float(reward_mean))
        entropy_scale = self._num_or_none(payload.get("entropy_scale"))
        if entropy_scale is not None:
            self._entropy_scale = max(0.0, min(1.0, float(entropy_scale)))

        if (
            isinstance(actor, list)
            and len(actor) == len(self.ACTIONS)
            and all(isinstance(row, list) and len(row) == self.FEATURES for row in actor)
        ):
            loaded_actor = []
            ok = True
            for row in actor:
                clean_row = []
                for value in row:
                    try:
                        number = float(value)
                    except (TypeError, ValueError):
                        ok = False
                        break
                    if not math.isfinite(number):
                        ok = False
                        break
                    clean_row.append(
                        max(-self.weight_limit, min(self.weight_limit, number))
                    )
                if not ok:
                    break
                loaded_actor.append(clean_row)
            if ok:
                self._actor_weights = loaded_actor

        if isinstance(critic, list) and len(critic) == self.FEATURES:
            clean_critic = []
            ok = True
            for value in critic:
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    ok = False
                    break
                if not math.isfinite(number):
                    ok = False
                    break
                clean_critic.append(max(-self.weight_limit, min(self.weight_limit, number)))
            if ok:
                self._critic_weights = clean_critic

    def _save_state(self):
        payload = {
            "version": self.STATE_VERSION,
            "model": self.model_name,
            "actions": list(self.ACTIONS),
            "features": self.FEATURES,
            "actor_weights": self._actor_weights,
            "critic_weights": self._critic_weights,
            "total_steps": self._total_steps,
            "seen_cracks": list(self._seen_crack_order),
            "seen_flipper": list(self._seen_flipper_order),
            "seen_kinds": list(self._seen_kind_order),
            "curiosity_level": round(self._curiosity_level, 6),
            "seen_mimikatz": list(self._seen_mimikatz_order),
            "lr_scale": round(self._lr_scale, 6),
            "reward_mean": round(self._reward_mean, 6),
            "entropy_scale": round(self._entropy_scale, 6),
            "saved_at": int(time.time()),
        }
        tmp_path = None
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=".a2c_state_", suffix=".tmp", dir=str(self.state_path.parent)
            )
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)
                handle.write("\n")
            os.replace(str(tmp_path), str(self.state_path))
            tmp_path = None
            self._steps_since_save = 0
            self._seen_cracks_dirty = False
            self._seen_flipper_dirty = False
            self._seen_mimikatz_dirty = False
        except Exception:
            logger.exception("[A2C Brain] failed to save state to %s", self.state_path)
            if tmp_path is not None:
                try:
                    tmp_path.unlink()
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Screen output
    # ------------------------------------------------------------------

    def _overlay_text(self):
        action = self.state.get("current_action", "idle")
        confidence = float(self.state.get("confidence", 0.0) or 0.0)
        reward = float(self.state.get("last_reward", 0.0) or 0.0)
        mode = "L" if self.learning else "I"
        return f"A2C {mode} {action} {confidence * 100:.0f}% r{reward:+.2f}"

    def _attach_overlay(self, ui):
        if not self.show_overlay:
            return
        set_chip = getattr(ui, "set_chip", None)
        if callable(set_chip):
            try:
                set_chip("a2c_brain", self._overlay_text(), color=self._chip_color)
                self._overlay = None
                return
            except Exception:
                logger.debug("A2C Brain chip attach failed", exc_info=True)
        add_element = getattr(ui, "add_element", None)
        if not callable(add_element):
            return
        try:
            from loki_ui import Text, fonts

            position = self.overlay_position
            if position is None:
                width = int(getattr(ui, "width", 480) or 480)
                position = (max(6, width - 158), 4)
            element = Text(
                color=0,
                value=self._overlay_text(),
                position=position,
                font=fonts.Small,
            )
            add_element("a2c_brain", element)
            self._overlay = element
        except Exception:
            logger.debug("A2C Brain overlay attach failed", exc_info=True)

    def _update_overlay(self):
        text = self._overlay_text()
        ui = self._ui
        set_chip = getattr(ui, "set_chip", None) if ui is not None else None
        if callable(set_chip):
            try:
                set_chip("a2c_brain", text, color=self._chip_color)
            except Exception:
                logger.debug("A2C Brain chip update failed", exc_info=True)
            return
        element = self._overlay
        if element is not None:
            try:
                element.value = text
            except Exception:
                pass

    def _render(self, width: int, height: int):
        """Full brain card: current action, policy bars, reward/value/steps."""
        if not self.show_panel:
            return None
        try:
            from PIL import Image, ImageDraw, ImageFont
        except Exception:
            return None
        try:
            image = Image.new("RGB", (width, height), (8, 12, 22))
            draw = ImageDraw.Draw(image)
            try:
                font = ImageFont.truetype("DejaVuSans.ttf", 12)
            except Exception:
                try:
                    font = ImageFont.load_default(size=12)
                except Exception:
                    font = ImageFont.load_default()

            state = self.state
            action = str(state.get("current_action", "idle"))
            mode = "learning" if self.learning else "inference"
            draw.text(
                (10, 8),
                f"A2C BRAIN  {action}  ({mode})"[:60],
                font=font,
                fill=(120, 255, 170),
            )
            probs = state.get("action_probs") or {}
            # Start below the top-right chip dock so the % column never sits
            # under the badges (dock ends around y=98 with six chips).
            y = 100 if height >= 160 else 28
            bar_max = max(10, width - 150)
            for name in self.ACTIONS:
                if y > height - 22:
                    break
                prob = float(probs.get(name, 0.0) or 0.0)
                draw.text((14, y), f"{name:<12}", font=font, fill=(200, 210, 225))
                bar_w = int(max(0.0, min(1.0, prob)) * bar_max)
                draw.rectangle(
                    (120, y + 2, 120 + bar_max, y + 12), fill=(30, 38, 54)
                )
                if bar_w > 0:
                    draw.rectangle((120, y + 2, 120 + bar_w, y + 12), fill=(80, 200, 255))
                draw.text(
                    (124 + bar_max, y),
                    f"{prob * 100:3.0f}%",
                    font=font,
                    fill=(220, 230, 240),
                )
                y += 18
            if y <= height - 18:
                draw.text(
                    (14, min(y + 4, height - 16)),
                    (
                        f"reward {float(state.get('last_reward', 0.0)):+.2f}  "
                        f"value {float(state.get('last_value', 0.0)):+.2f}  "
                        f"steps {state.get('steps', 0)}  "
                        f"src {state.get('source', 'none')}"
                    )[:70],
                    font=font,
                    fill=(240, 200, 90),
                )
            return image
        except Exception:
            logger.debug("A2C Brain panel render failed", exc_info=True)
            return None


Plugin = A2CBrainPlugin  # type: ignore[misc]

__all__ = ["A2CBrainPlugin", "Plugin"]
