"""On-device actor-critic (A2C) brain for Loki.

A tiny linear actor-critic model with hand-crafted observations so it runs on
the Pi with no external ML dependencies.  Each decision:

1. observe Bettercap telemetry (falls back to the capture-engine summary when
   Bettercap is absent) as 8 normalised features,
2. softmax over ACTIONS with temperature (argmax when `deterministic`),
3. reward the previous action from the telemetry change,
4. when `learning` is on, one advantage actor-critic update (with entropy
   bonus, clipped advantage and bounded weight updates),
5. persist actor/critic weights atomically every `save_every_steps`.

It publishes its state through `self.state` (`shared_state["ai_brain"]`), draws
a one-line badge on the shared screen through the Loki UI, and registers an
optional full card renderer.

Configuration (`[plugins.ai_brain]` in config.toml) — all optional:

    enabled           = true
    learning          = false    # online A2C updates
    deterministic     = false    # argmax instead of sampling
    decision_interval = 3.0      # seconds between decisions (0 = every tick)
    state_path        = "~/.local/share/loki/a2c_state.json"
    save_every_steps  = 25
    gamma             = 0.95
    actor_lr          = 0.05
    critic_lr         = 0.10
    temperature       = 1.0
    entropy_beta      = 0.01
    epsilon           = 0.0      # random exploration probability
    reward_clip       = 10.0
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

import json
import logging
import math
import os
import random
import tempfile
import time
from pathlib import Path

try:
    from .base import Plugin
except Exception:  # running without plugins/base.py (Loki core branch)
    class Plugin:  # type: ignore[no-redef]
        def __init__(self, config=None):
            self.config = config if isinstance(config, dict) else {}


logger = logging.getLogger("loki.plugins.ai_brain")

DEFAULT_STATE_PATH = "~/.local/share/loki/a2c_state.json"


class A2CBrainPlugin(Plugin):
    """Lightweight on-device actor-critic brain.

    Uses a linear softmax policy and a linear value baseline over 8 features,
    trained with one-step advantage actor-critic.  All maths is stdlib only.
    """

    ACTIONS = ["scan", "channel_hop", "focus_ap", "idle", "cooldown"]
    FEATURES = 8
    STATE_VERSION = 2
    HINTS = {
        "scan": "probe for new networks",
        "channel_hop": "sweep channels for traffic",
        "focus_ap": "stay on the busiest AP",
        "idle": "hold still and save power",
        "cooldown": "back off briefly",
    }
    PASSIVE_ACTIONS = ("idle", "cooldown")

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

        self.gamma = min(max(_float("gamma", 0.95), 0.0), 0.9999)
        self.actor_lr = max(_float("actor_lr", 0.05), 0.0)
        self.critic_lr = max(_float("critic_lr", 0.10), 0.0)
        self.temperature = max(_float("temperature", 1.0), 0.05)
        self.entropy_beta = min(max(_float("entropy_beta", 0.01), 0.0), 1.0)
        self.epsilon = min(max(_float("epsilon", 0.0), 0.0), 1.0)
        self.reward_clip = max(_float("reward_clip", 10.0), 0.1)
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
        self._ui = None
        self._overlay = None
        self._chip_color = (120, 255, 170)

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
        }

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self, loki):
        if not self.enabled:
            logger.info("[AI Brain] disabled in config")
            return

        self._load_state()
        self._started = True
        ui = getattr(loki, "ui", None) if loki is not None else None
        if ui is not None:
            self._ui = ui
            register = getattr(ui, "register_renderer", None)
            if callable(register):
                try:
                    register("ai_brain", self._render, priority=self.render_priority)
                except Exception:
                    logger.debug("AI Brain renderer registration failed", exc_info=True)
            self._attach_overlay(ui)
        logger.info(
            "[AI Brain] started (learning=%s, model=%s, decision_interval=%.2fs)",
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
        action_idx = self._select_action(probs)
        action_name = self.ACTIONS[action_idx]

        reward = 0.0
        if self._last_obs is not None and self._last_metrics is not None:
            reward = self._compute_reward(
                self._last_metrics, metrics, self._prev_action_name
            )
            # Small penalty when the policy sits on passive actions twice in a row.
            if action_name in self.PASSIVE_ACTIONS and self._prev_action_name in self.PASSIVE_ACTIONS:
                reward -= 0.03
            reward = max(-self.reward_clip, min(self.reward_clip, reward))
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
            "observation": {
                "ap_count": metrics["ap_count"],
                "client_count": metrics["client_count"],
                "error_count": metrics["error_count"],
                "delta_ap": metrics["delta_ap"],
                "delta_clients": metrics["delta_clients"],
            },
        }
        if isinstance(shared_state, dict):
            try:
                shared_state["ai_brain"] = self.state
            except Exception:
                pass
        self._update_overlay()

        if self.debug:
            logger.info(
                "[AI Brain] action=%s reward=%.3f value=%.3f probs=%s",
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
                    unregister("ai_brain")
                except Exception:
                    pass
            remove_element = getattr(ui, "remove_element", None)
            if callable(remove_element):
                try:
                    remove_element("ai_brain")
                except Exception:
                    pass
            remove_chip = getattr(ui, "remove_chip", None)
            if callable(remove_chip):
                try:
                    remove_chip("ai_brain")
                except Exception:
                    pass
        self._overlay = None
        self._ui = None
        logger.info("[AI Brain] stopped")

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

    def _telemetry(self, shared_state):
        """Read telemetry from Bettercap, or fall back to capture engines."""
        source = "none"
        ap_count = client_count = error_count = http_status = 0

        if isinstance(shared_state, dict):
            bettercap = shared_state.get("bettercap")
            if isinstance(bettercap, dict) and bettercap:
                source = "bettercap"
                ap_count = max(0, self._safe_int(bettercap.get("ap_count", 0)))
                client_count = max(0, self._safe_int(bettercap.get("client_count", 0)))
                error_count = max(0, self._safe_int(bettercap.get("error_count", 0)))
                http_status = max(0, self._safe_int(bettercap.get("last_http_status", 0)))
            else:
                capture = shared_state.get("capture_engines")
                if isinstance(capture, dict) and capture:
                    summary = capture.get("summary")
                    if isinstance(summary, dict):
                        source = "capture_engines"
                        error_count = max(
                            0,
                            self._safe_int(summary.get("error", 0))
                            + self._safe_int(summary.get("failed", 0)),
                        )
        return source, ap_count, client_count, error_count, http_status

    def _build_observation(self, shared_state):
        source, ap_count, client_count, error_count, http_status = self._telemetry(
            shared_state
        )

        prev_ap = int(self._last_metrics["ap_count"]) if self._last_metrics else ap_count
        prev_clients = (
            int(self._last_metrics["client_count"]) if self._last_metrics else client_count
        )

        delta_ap = ap_count - prev_ap
        delta_clients = client_count - prev_clients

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
        }
        return obs, metrics

    def _compute_reward(self, previous_metrics, current_metrics, action_name):
        """Reward the transition; *action_name* is the action that produced it."""
        reward = 0.0
        reward += 1.2 * max(0, current_metrics["ap_count"] - previous_metrics["ap_count"])
        reward += 0.6 * max(
            0, current_metrics["client_count"] - previous_metrics["client_count"]
        )
        reward -= 0.25 * max(
            0, current_metrics["error_count"] - previous_metrics["error_count"]
        )
        reward += 0.15 * max(
            0, previous_metrics["error_count"] - current_metrics["error_count"]
        )

        if action_name in self.PASSIVE_ACTIONS:
            reward -= 0.05
        if current_metrics["http_status"] >= 400:
            reward -= 0.08
        return reward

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
            return self._rng.randrange(len(probs))
        choice = self._rng.random()
        cumulative = 0.0
        for idx, prob in enumerate(probs):
            cumulative += prob
            if choice <= cumulative:
                return idx
        return len(probs) - 1

    def _update_a2c(self, prev_obs, prev_action, prev_probs, prev_value, reward, next_value):
        td_target = reward + (self.gamma * next_value)
        advantage = td_target - prev_value
        if not math.isfinite(advantage):
            return
        advantage = max(-self.advantage_clip, min(self.advantage_clip, advantage))

        def _bounded(value):
            if not math.isfinite(value):
                return 0.0
            return max(-self.max_update, min(self.max_update, value))

        for feature_idx in range(self.FEATURES):
            delta = _bounded(self.critic_lr * advantage * prev_obs[feature_idx])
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
            grad = advantage * grad_log_prob + self.entropy_beta * grad_entropy
            for feature_idx in range(self.FEATURES):
                delta = _bounded(
                    self.actor_lr * grad * prev_obs[feature_idx]
                )
                weight = self._actor_weights[action_idx][feature_idx] + delta
                self._actor_weights[action_idx][feature_idx] = max(
                    -self.weight_limit, min(self.weight_limit, weight)
                )

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _load_state(self):
        try:
            if not self.state_path.exists():
                return
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:
            logger.exception("[AI Brain] failed to load state from %s", self.state_path)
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
        except Exception:
            logger.exception("[AI Brain] failed to save state to %s", self.state_path)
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
        return f"AI {mode} {action} {confidence * 100:.0f}% r{reward:+.2f}"

    def _attach_overlay(self, ui):
        if not self.show_overlay:
            return
        set_chip = getattr(ui, "set_chip", None)
        if callable(set_chip):
            try:
                set_chip("ai_brain", self._overlay_text(), color=self._chip_color)
                self._overlay = None
                return
            except Exception:
                logger.debug("AI Brain chip attach failed", exc_info=True)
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
            add_element("ai_brain", element)
            self._overlay = element
        except Exception:
            logger.debug("AI Brain overlay attach failed", exc_info=True)

    def _update_overlay(self):
        text = self._overlay_text()
        ui = self._ui
        set_chip = getattr(ui, "set_chip", None) if ui is not None else None
        if callable(set_chip):
            try:
                set_chip("ai_brain", text, color=self._chip_color)
            except Exception:
                logger.debug("AI Brain chip update failed", exc_info=True)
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
                f"AI BRAIN  {action}  ({mode})"[:60],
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
            logger.debug("AI Brain panel render failed", exc_info=True)
            return None


Plugin = A2CBrainPlugin  # type: ignore[misc]

__all__ = ["A2CBrainPlugin", "Plugin"]
