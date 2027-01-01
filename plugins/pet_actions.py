"""Pet actions (FEED / PLAY) for Loki: what the screen buttons actually do.

The scene page and the dashboard both trigger ``feed`` / ``play`` without
knowing what they do.  This plugin owns that:

* it drains ``shared_state["pet_actions"]`` — the list that
  ``POST /api/pet/feed`` / ``POST /api/pet/play`` and the touchscreen
  FEED/PLAY buttons append ``{"action": "feed"|"play", "ts": <epoch>,
  "source": ...}`` to — and publishes a callable
  ``shared_state["pet_action"]`` that applies an action synchronously:
  ``shared_state["pet_action"]("feed")``,
* each action is forwarded to the dragon (``shared_state["interact_handler"]``
  or the ``loki_animation`` plugin) when it is running, so the dragon's own
  XP / mood / hunger / energy update and persist; when the dragon is absent
  the same numbers are applied to a small local pet model,
* it publishes ``shared_state["pet"]`` every tick with the monotonic
  counters the A2C brain rewards (``fed``, ``plays``) plus the pet's
  ``actions``, ``mood``, ``mood_score``, ``xp``, ``xp_next``,
  ``level``, ``stage``, ``title``, ``hunger``, ``energy``,
  ``last_action``, ``last_message``, ``last_ts``, ``updated``,
  ``driver``, ``queue``, ``dropped``, ``ignored`` and ``journal``.

What the actions do (Loki's defaults from ``dragon/state.py``):

* FEED — hunger -25, mood +4, XP +1
* PLAY — energy -10, mood +6, XP +2

When the dragon is attached its own snapshot drives xp / hunger / energy /
mood, and ``mood_score`` mirrors the dragon's numeric mood (exposed as
``mood_score`` in ``loki_animation.state``) so the 0-100 bar, the mood name
and time decay always agree.  Without a dragon the local model applies the
same numbers.

Theme companion hand-off: every applied action is offered to the companion
once — ``shared_state["companion_action"](action, result)`` when callable,
else (no hook, hook raised, or it answered ``False`` / ``{"ok": False}``)
an ``{"action", "ts", "source"}`` entry appended to the bounded
``shared_state["companion_actions"]`` queue (newest ``max_queue`` kept,
republished every frame).  When ``shared_state["companion"]["name"]`` is
present it is copied into ``shared_state["pet"]["companion"]``.

Animation hint: every applied action sets ``shared_state["pet"]["anim"]`` to
``"eat"`` (feed) or ``"play"`` (play) for one tick — the ``act()`` snapshot
and the next tick's snapshot carry it, then the old ``anim`` key is cleared
— plus ``shared_state["pet"]["anim_until"]`` = the action's ``ts`` + 1.6 s
(feed) / +1.2 s (play), an epoch deadline the dragon may compare with
``time.time()`` for its reaction window (kept in the snapshot, never
persisted).

``fed`` and ``plays`` are monotonic totals: they only ever go up, one per
applied action, so ``plugins/a2c_brain.py`` can pay +0.5 per new ``fed``
and +0.1 per new ``plays`` exactly once.

Config (``[plugins.pet_actions]``, every key optional — no table is needed):

    enabled      = true
    persist      = true
    state_path   = "~/.local/share/loki/pet_state.json"
    max_queue    = 64
    journal_size = 8

The action queue lives at ``shared_state["pet_actions"]`` and the plugin keeps
the same list object alive across main.py's per-frame state swap.  Never give
this class a ``state`` property: main.py copies ``plugin.state`` into
``frame_state[plugin_name]``, which would overwrite the queue with the
snapshot dict.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path

try:
    from plugins.base import Plugin
except Exception:  # running without plugins/base.py (Loki core branch)
    class Plugin:  # type: ignore[no-redef]
        def __init__(self, config=None):
            self.config = config

        def on_start(self, loki):
            pass

        def on_tick(self, state):
            pass

        def on_stop(self):
            pass


logger = logging.getLogger("loki.pet_actions")

VALID_ACTIONS = ("feed", "play")

# Same numbers as dragon.state.DragonState.interact() defaults.
FEED_XP = 1
FEED_MOOD = 4
FEED_HUNGER = 25
PLAY_XP = 2
PLAY_MOOD = 6
PLAY_ENERGY = 10

# Animation hints for the dragon in shared_state["pet"]: "anim" is the one-tick
# reaction name (feed -> eat, play -> play), "anim_until" is an epoch timestamp
# the dragon may compare with time.time() for the longer reaction window.
ANIM_FOR_ACTION = {"feed": "eat", "play": "play"}
ANIM_HOLD_SECONDS = {"feed": 1.6, "play": 1.2}

_DEFAULT_XP_THRESHOLDS = {"hatchling": 5, "juvenile": 25, "adult": 75}
_DEFAULT_MOOD_THRESHOLDS = {"happy": 80, "content": 55, "sleepy": 30}
_STAGE_TITLES = {
    "egg": "Dragon Egg",
    "hatchling": "Hatchling",
    "juvenile": "Young Dragon",
    "adult": "Adult Dragon",
}

DEFAULT_MAX_QUEUE = 64
DEFAULT_JOURNAL_SIZE = 8
DEFAULT_PET = {"xp": 0, "mood": 65, "hunger": 20, "energy": 80}


def default_state_path() -> str:
    """Mirror DragonConfig's default location (honours XDG_DATA_HOME)."""
    xdg_data = os.environ.get("XDG_DATA_HOME", "")
    if xdg_data:
        base = Path(xdg_data)
    elif os.environ.get("HOME"):
        base = Path.home() / ".local" / "share"
    else:
        base = Path("/var/lib")
    return str(base / "loki" / "pet_state.json")


def _as_bool(value, default: bool) -> bool:
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
        return default
    if value is None:
        return default
    return bool(value)


def _as_int(value, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    try:
        if isinstance(value, bool):
            raise ValueError("bool is not an int here")
        number = int(value)
    except (TypeError, ValueError):
        number = int(default)
    if minimum is not None:
        number = max(minimum, number)
    if maximum is not None:
        number = min(maximum, number)
    return number


def _as_float(value, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default)
    if number != number or number in (float("inf"), float("-inf")):
        return float(default)
    return number


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _mood_name(score: int) -> str:
    if score >= _DEFAULT_MOOD_THRESHOLDS["happy"]:
        return "happy"
    if score >= _DEFAULT_MOOD_THRESHOLDS["content"]:
        return "content"
    if score >= _DEFAULT_MOOD_THRESHOLDS["sleepy"]:
        return "sleepy"
    return "grumpy"


def _stage_for(xp: int) -> str:
    if xp >= _DEFAULT_XP_THRESHOLDS["adult"]:
        return "adult"
    if xp >= _DEFAULT_XP_THRESHOLDS["juvenile"]:
        return "juvenile"
    if xp >= _DEFAULT_XP_THRESHOLDS["hatchling"]:
        return "hatchling"
    return "egg"


def _level_for(xp: int) -> int:
    return {"egg": 0, "hatchling": 1, "juvenile": 2, "adult": 3}[_stage_for(xp)]


def _xp_next_for(xp: int) -> int:
    stage = _stage_for(xp)
    if stage == "egg":
        return _DEFAULT_XP_THRESHOLDS["hatchling"]
    if stage == "hatchling":
        return _DEFAULT_XP_THRESHOLDS["juvenile"]
    if stage == "juvenile":
        return _DEFAULT_XP_THRESHOLDS["adult"]
    return max(int(xp), _DEFAULT_XP_THRESHOLDS["adult"])


def _feed_message(xp_gained: int, hunger_before: int) -> str:
    if hunger_before <= 0:
        return f"Loki is stuffed! +{xp_gained} XP"
    return f"Loki munched a snack! +{xp_gained} XP"


def _play_message(xp_gained: int, energy_before: int) -> str:
    if energy_before <= PLAY_ENERGY:
        return f"Loki is sleepy but played! +{xp_gained} XP"
    return f"Loki chased the laser! +{xp_gained} XP"


class PetActionsPlugin(Plugin):
    """FEED / PLAY for Loki: updates the pet, counts actions, feeds the brain."""

    def __init__(self, config=None):
        super().__init__(config)
        cfg = config if isinstance(config, dict) else {}

        self.enabled = _as_bool(cfg.get("enabled"), True)
        self.persist = _as_bool(cfg.get("persist"), True)
        self.state_path = str(cfg.get("state_path") or default_state_path())
        self.max_queue = _as_int(cfg.get("max_queue"), DEFAULT_MAX_QUEUE, minimum=1)
        self.journal_size = _as_int(cfg.get("journal_size"), DEFAULT_JOURNAL_SIZE, minimum=0)

        self._lock = threading.RLock()
        self._shared_state = None
        self._started = False

        # The one queue list object shared_state["pet_actions"] points at.
        self._pending: list = []
        self._dropped = 0
        self._ignored = 0

        # Theme companion hand-off queue (shared_state["companion_actions"]):
        # one {"action", "ts", "source"} entry per applied action when the
        # companion published no companion_action callable (or it failed).
        self._companion_pending: list = []

        # Monotonic action totals (what a2c_brain rewards).
        self._fed = 0
        self._plays = 0
        # Local pet model; the dragon's snapshot overwrites these when attached.
        self._xp = DEFAULT_PET["xp"]
        self._mood = DEFAULT_PET["mood"]
        self._hunger = DEFAULT_PET["hunger"]
        self._energy = DEFAULT_PET["energy"]
        self._dragon_view: dict = {}

        self._journal: list = []
        self._last_action = ""
        self._last_message = ""
        self._last_ts = 0.0
        self._updated = time.time()
        self._dirty = False
        self._last_driver = ""
        # One-tick animation hint + its epoch deadline (shared_state["pet"]
        # ["anim"] / ["anim_until"]); anim is cleared after the tick publishes.
        self._anim = ""
        self._anim_until = 0.0
        # One stable bound-method object so shared_state["pet_action"] keeps
        # its identity between frames.
        self._act_callback = self.act

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self, loki) -> None:
        if not self.enabled:
            logger.info("[PetActions] disabled in config")
            return
        self._shared_state = getattr(loki, "shared_state", None) if loki is not None else None
        if self.persist:
            self._load()
        with self._lock:
            root = self._shared_state
            if isinstance(root, dict):
                self._adopt_locked(root)
                self._adopt_companion_locked(root)
                snapshot = self._snapshot_locked()
                root["pet"] = snapshot
                root["pet_actions"] = self._pending
                root["pet_action"] = self._act_callback
                root["companion_actions"] = self._companion_pending
            else:
                snapshot = self._snapshot_locked()
            self._started = True
            logger.info(
                "[PetActions] started (fed=%d plays=%d driver=%s)",
                self._fed,
                self._plays,
                snapshot["driver"],
            )

    def on_tick(self, shared_state) -> None:
        if not self.enabled:
            return
        changed = False
        with self._lock:
            # Pick up any queue list somebody else created (web_ui setdefault,
            # a UI tap handler, a test) and re-publish ours so it survives.
            self._adopt_locked(self._shared_state)
            self._adopt_locked(shared_state)
            self._adopt_companion_locked(self._shared_state)
            self._adopt_companion_locked(shared_state)
            if self._pending:
                batch = list(self._pending)
                del self._pending[: len(batch)]
                for entry in batch:
                    self._handle_entry_locked(entry)
            snapshot = self._snapshot_locked()
            changed = self._dirty
            self._dirty = False
            if changed:
                self._save_locked()
            self._publish(snapshot, shared_state)

    def on_stop(self) -> None:
        with self._lock:
            if self.persist and self._started:
                try:
                    self._save_locked()
                except Exception:
                    logger.debug("[PetActions] save on stop failed", exc_info=True)
        self._started = False
        logger.info("[PetActions] stopped (fed=%d plays=%d)", self._fed, self._plays)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def act(self, action, source: str = "api", ts=None) -> dict:
        """Apply one FEED / PLAY right now.  Thread-safe.

        Returns ``{"ok": True, "action", "ts", "source", "xp_gained",
        "message", "fed", "plays", "pet"}``, or ``{"ok": False, "error"}``
        for an unknown action.
        """
        name = self._normalize_action(action)
        if name is None:
            return {"ok": False, "action": str(action), "error": "unknown action"}
        with self._lock:
            result = self._apply_locked(name, str(source or "api"), ts)
            snapshot = self._snapshot_locked()
            result["pet"] = snapshot
            self._save_locked()
            self._dirty = False
            self._publish(snapshot, None)
        return result

    def snapshot(self) -> dict:
        """JSON-serialisable pet state (what ``shared_state["pet"]`` holds)."""
        with self._lock:
            return self._snapshot_locked()

    # ------------------------------------------------------------------
    # Queue handling
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_action(action):
        if not isinstance(action, str):
            return None
        name = action.strip().lower()
        return name if name in VALID_ACTIONS else None

    def _adopt_locked(self, holder) -> None:
        """Keep one queue list object at holder["pet_actions"]."""
        if not isinstance(holder, dict):
            return
        queue = holder.get("pet_actions")
        if isinstance(queue, list) and queue is not self._pending:
            room = max(0, self.max_queue - len(self._pending))
            if room:
                self._pending.extend(queue[:room])
            self._dropped += max(0, len(queue) - room)
        if holder.get("pet_actions") is not self._pending:
            holder["pet_actions"] = self._pending

    def _handle_entry_locked(self, entry) -> None:
        if isinstance(entry, str):
            action, source, ts = entry, "queue", None
        elif isinstance(entry, dict):
            action = entry.get("action")
            if action is None:
                action = entry.get("kind")
            source = entry.get("source") or "queue"
            ts = entry.get("ts")
        else:
            self._ignored += 1
            return
        name = self._normalize_action(action)
        if name is None:
            self._ignored += 1
            return
        ts_value = None
        if ts is not None:
            try:
                ts_value = float(ts)
            except (TypeError, ValueError):
                ts_value = None
        self._apply_locked(name, str(source), ts_value)

    # ------------------------------------------------------------------
    # Applying a feed / play
    # ------------------------------------------------------------------

    def _live_dragon_locked(self):
        """Latest dragon snapshot from shared_state (main.py publishes it)."""
        root = self._shared_state
        if not isinstance(root, dict):
            return None
        for key in ("loki_animation", "dragon"):
            candidate = root.get(key)
            if isinstance(candidate, dict) and ("xp" in candidate or "stage" in candidate):
                return candidate
        return None

    def _dragon_handler_locked(self):
        root = self._shared_state
        if not isinstance(root, dict):
            return None
        handler = root.get("interact_handler")
        if callable(handler):
            return handler
        plugin = root.get("loki_animation_plugin")
        if plugin is not None and callable(getattr(plugin, "interact", None)):
            return plugin.interact
        return None

    def _dragon_plugin_locked(self):
        root = self._shared_state
        if not isinstance(root, dict):
            return None
        plugin = root.get("loki_animation_plugin")
        if plugin is not None and isinstance(getattr(plugin, "state", None), dict):
            return plugin
        return None

    def _absorb_locked(self, snapshot: dict) -> bool:
        """Copy the dragon's numbers into the local model / display view.

        Returns True when the snapshot carried the dragon's numeric mood
        (``mood_score`` from ``loki_animation.state``), so the caller knows the
        action's mood delta is already included and must not be added twice.
        """
        if not isinstance(snapshot, dict):
            return False
        if "xp" in snapshot:
            self._xp = max(0, _as_int(snapshot.get("xp"), self._xp, minimum=0))
        if "hunger" in snapshot:
            self._hunger = _as_int(snapshot.get("hunger"), self._hunger, minimum=0, maximum=100)
        if "energy" in snapshot:
            self._energy = _as_int(snapshot.get("energy"), self._energy, minimum=0, maximum=100)
        mood_absorbed = False
        mood_score = snapshot.get("mood_score")
        if isinstance(mood_score, (int, float)) and not isinstance(mood_score, bool):
            self._mood = _clamp(int(round(mood_score)), 0, 100)
            mood_absorbed = True
        for key in ("mood", "stage", "title"):
            value = snapshot.get(key)
            if isinstance(value, str) and value:
                self._dragon_view[key] = value
        for key in ("level", "xp_next"):
            value = snapshot.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                self._dragon_view[key] = value
        interactions = snapshot.get("interactions")
        if isinstance(interactions, int) and not isinstance(interactions, bool):
            seen = self._dragon_view.get("interactions")
            if not isinstance(seen, int) or interactions >= seen:
                self._dragon_view["interactions"] = interactions
        return mood_absorbed

    def _fresh_live_locked(self):
        """The shared_state dragon snapshot, unless an action just moved past it.

        main.py publishes loki_animation["interactions"] once per frame, after
        on_tick; within a frame the root copy can be older than the payload we
        just got back from the dragon, so never let it roll values backwards.
        """
        live = self._live_dragon_locked()
        if live is None:
            return None
        seen = self._dragon_view.get("interactions")
        try:
            interactions = int(live.get("interactions"))
        except (TypeError, ValueError):
            return live
        if isinstance(seen, int) and interactions < seen:
            return None
        return live

    def _apply_locked(self, action: str, source: str, ts) -> dict:
        now = time.time() if ts is None else float(ts)
        # Refresh from the last dragon snapshot so hunger/energy "before" is
        # current and the counter-only fallback matches the dragon.
        live = self._fresh_live_locked()
        if live is not None:
            self._absorb_locked(live)

        hunger_before = int(self._hunger)
        energy_before = int(self._energy)
        xp_before = int(self._xp)

        payload = None
        mood_from_dragon = False
        handler = self._dragon_handler_locked()
        dragon_plugin = self._dragon_plugin_locked()
        if handler is not None:
            try:
                result = handler(action)
            except Exception:
                logger.exception("[PetActions] dragon %s failed; using local pet model", action)
                result = None
            if isinstance(result, dict):
                payload = result

        if payload is not None:
            mood_from_dragon = self._absorb_locked(payload) or mood_from_dragon
            if isinstance(payload.get("result"), dict):
                mood_from_dragon = self._absorb_locked(payload["result"]) or mood_from_dragon
            # plugin.interact() only returns the DragonState summary; the
            # plugin's own .state snapshot also has hunger/energy/title/xp_next.
            extra = getattr(dragon_plugin, "state", None) if dragon_plugin is not None else None
            if isinstance(extra, dict):
                mood_from_dragon = self._absorb_locked(extra) or mood_from_dragon
            self._last_driver = "dragon"
        else:
            # No dragon attached: the local model mirrors DragonState defaults.
            self._dragon_view = {}
            self._last_driver = "local"
            if action == "feed":
                self._hunger = max(0, self._hunger - FEED_HUNGER)
                self._xp += FEED_XP
            else:
                self._energy = max(0, self._energy - PLAY_ENERGY)
                self._xp += PLAY_XP

        # When the dragon reported its own numeric mood_score for this action
        # (it already includes the delta), keep that; otherwise add the local
        # delta so the 0-100 bar moves even with a plain mood-name driver.
        if action == "feed":
            self._fed += 1
            if not mood_from_dragon:
                self._mood = min(100, self._mood + FEED_MOOD)
        else:
            self._plays += 1
            if not mood_from_dragon:
                self._mood = min(100, self._mood + PLAY_MOOD)

        xp_gained = max(0, int(self._xp) - xp_before)
        if payload is not None and isinstance(payload.get("xp_gained"), (int, float)) and not isinstance(payload.get("xp_gained"), bool):
            xp_gained = max(0, int(payload["xp_gained"]))

        if action == "feed":
            message = _feed_message(xp_gained, hunger_before)
        else:
            message = _play_message(xp_gained, energy_before)

        self._last_action = action
        self._last_message = message
        self._last_ts = now
        self._updated = time.time()
        # One-tick animation hint for the dragon (feed -> eat, play -> play)
        # plus the longer epoch deadline it may use for the reaction window.
        self._anim = ANIM_FOR_ACTION.get(action, "")
        self._anim_until = now + ANIM_HOLD_SECONDS.get(action, 0.0)
        self._dirty = True
        if self.journal_size > 0:
            self._journal.append(
                {"action": action, "ts": now, "source": source, "xp_gained": xp_gained}
            )
            del self._journal[: max(0, len(self._journal) - self.journal_size)]
        result = {
            "ok": True,
            "action": action,
            "ts": now,
            "source": source,
            "xp_gained": xp_gained,
            "message": message,
            "fed": self._fed,
            "plays": self._plays,
        }
        self._relay_companion_locked(action, result, now, source)
        return result

    # ------------------------------------------------------------------
    # Theme companion hand-off (shared_state["companion"] / companion_action)
    # ------------------------------------------------------------------

    @staticmethod
    def _companion_name(holder) -> str:
        """shared_state["companion"]["name"] (or a bare string) when present."""
        if not isinstance(holder, dict):
            return ""
        block = holder.get("companion")
        if isinstance(block, dict):
            name = block.get("name")
        elif isinstance(block, str):
            name = block
        else:
            return ""
        if isinstance(name, str) and name.strip():
            return name.strip()
        return ""

    def _companion_name_locked(self) -> str:
        return self._companion_name(self._shared_state)

    def _adopt_companion_locked(self, holder) -> None:
        """Keep one hand-off list alive at holder["companion_actions"]."""
        if not isinstance(holder, dict):
            return
        queue = holder.get("companion_actions")
        if isinstance(queue, list) and queue is not self._companion_pending:
            room = max(0, self.max_queue - len(self._companion_pending))
            if room:
                self._companion_pending.extend(queue[:room])
            self._trim_companion_locked()
        if queue is None or isinstance(queue, list):
            if holder.get("companion_actions") is not self._companion_pending:
                holder["companion_actions"] = self._companion_pending

    def _trim_companion_locked(self) -> None:
        overflow = len(self._companion_pending) - self.max_queue
        if overflow > 0:
            del self._companion_pending[:overflow]

    def _relay_companion_locked(self, action: str, result: dict, ts: float, source: str) -> None:
        """Hand one applied action to the theme companion, exactly once.

        Calls shared_state["companion_action"](action, result) when it is
        callable.  When there is no hook, the call raises, or it answers
        {"ok": False} / False, the action is queued instead as
        {"action", "ts", "source"} in the bounded shared_state
        ["companion_actions"] list (newest max_queue entries kept).  Never
        both, never raises.
        """
        root = self._shared_state
        if not isinstance(root, dict):
            return
        hook = root.get("companion_action")
        if callable(hook):
            try:
                outcome = hook(action, result)
            except Exception:
                logger.debug("[PetActions] companion_action failed; queueing", exc_info=True)
            else:
                if outcome is not False and not (
                    isinstance(outcome, dict) and outcome.get("ok") is False
                ):
                    return
        try:
            self._companion_pending.append({"action": action, "ts": ts, "source": source})
            self._trim_companion_locked()
            root["companion_actions"] = self._companion_pending
        except Exception:
            logger.debug("[PetActions] companion hand-off queue failed", exc_info=True)

    # ------------------------------------------------------------------
    # Snapshot / publishing
    # ------------------------------------------------------------------

    def _snapshot_locked(self) -> dict:
        live = self._fresh_live_locked()
        if live is not None:
            self._absorb_locked(live)
        xp = int(self._xp)
        mood_score = _clamp(int(self._mood), 0, 100)
        view = self._dragon_view
        level = view.get("level")
        if not isinstance(level, int):
            level = _level_for(xp)
        xp_next = view.get("xp_next")
        if not isinstance(xp_next, int):
            xp_next = _xp_next_for(xp)
        if self._dragon_handler_locked() is None:
            driver = "local"
        else:
            driver = self._last_driver or "dragon"
        snapshot = {
            "fed": int(self._fed),
            "plays": int(self._plays),
            "actions": int(self._fed + self._plays),
            "mood": str(view.get("mood") or _mood_name(mood_score)),
            "mood_score": mood_score,
            "xp": xp,
            "xp_next": xp_next,
            "level": level,
            "stage": str(view.get("stage") or _stage_for(xp)),
            "title": str(view.get("title") or _STAGE_TITLES[_stage_for(xp)]),
            "hunger": _clamp(int(self._hunger), 0, 100),
            "energy": _clamp(int(self._energy), 0, 100),
            "last_action": self._last_action,
            "last_message": self._last_message,
            "last_ts": self._last_ts,
            "updated": self._updated,
            "driver": driver,
            "queue": len(self._pending),
            "dropped": int(self._dropped),
            "ignored": int(self._ignored),
            "journal": [dict(item) for item in self._journal],
        }
        companion = self._companion_name_locked()
        if companion:
            snapshot["companion"] = companion
        if self._anim:
            snapshot["anim"] = self._anim
        if self._anim_until:
            snapshot["anim_until"] = self._anim_until
        return snapshot

    def _publish(self, snapshot: dict, frame_state) -> None:
        root = self._shared_state
        targets = [frame_state] if isinstance(frame_state, dict) else []
        if isinstance(root, dict):
            targets.append(root)
        companion = self._companion_name(frame_state) or self._companion_name_locked()
        if companion and snapshot.get("companion") != companion:
            snapshot["companion"] = companion
        for holder in targets:
            try:
                holder["pet"] = snapshot
                holder["pet_actions"] = self._pending
                holder["pet_action"] = self._act_callback
                existing = holder.get("companion_actions")
                if existing is None or isinstance(existing, list):
                    holder["companion_actions"] = self._companion_pending
            except Exception:
                logger.debug("[PetActions] publishing state failed", exc_info=True)
        # "anim" is a one-tick hint: the tick snapshot (frame_state is a dict)
        # carries it once, then only the old anim key is cleared -- anim_until
        # stays as the longer timestamp hint.  act() (frame_state None) keeps
        # it set until the next tick publishes it, so a tap between frames is
        # still drawn by the dragon on the following frame.
        if isinstance(frame_state, dict):
            self._anim = ""

    # ------------------------------------------------------------------
    # Persistence (atomic JSON like DragonStateStore)
    # ------------------------------------------------------------------

    def _load(self) -> None:
        path = Path(os.path.expanduser(self.state_path))
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError:
            return
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            logger.warning("[PetActions] ignoring unreadable state file %s", path)
            return
        if not isinstance(data, dict):
            return
        with self._lock:
            self._fed = _as_int(data.get("fed"), 0, minimum=0)
            self._plays = _as_int(data.get("plays"), 0, minimum=0)
            self._xp = _as_int(data.get("xp"), DEFAULT_PET["xp"], minimum=0)
            self._mood = _as_int(data.get("mood"), DEFAULT_PET["mood"], minimum=0, maximum=100)
            self._hunger = _as_int(data.get("hunger"), DEFAULT_PET["hunger"], minimum=0, maximum=100)
            self._energy = _as_int(data.get("energy"), DEFAULT_PET["energy"], minimum=0, maximum=100)
            last_action = data.get("last_action")
            self._last_action = last_action if last_action in VALID_ACTIONS else ""
            last_message = data.get("last_message")
            self._last_message = last_message if isinstance(last_message, str) else ""
            self._last_ts = _as_float(data.get("last_ts"), 0.0)
            journal = data.get("journal")
            if isinstance(journal, list) and self.journal_size > 0:
                entries = [dict(item) for item in journal if isinstance(item, dict)]
                self._journal = entries[-self.journal_size :]

    def _save_locked(self) -> None:
        if not self.persist:
            return
        path = Path(os.path.expanduser(self.state_path))
        payload = {
            "version": 1,
            "fed": int(self._fed),
            "plays": int(self._plays),
            "xp": int(self._xp),
            "mood": int(self._mood),
            "hunger": int(self._hunger),
            "energy": int(self._energy),
            "last_action": self._last_action,
            "last_message": self._last_message,
            "last_ts": self._last_ts,
            "journal": [dict(item) for item in self._journal],
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary_path = tempfile.mkstemp(
                dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as temporary:
                    temporary.write(json.dumps(payload, indent=2) + "\n")
                os.replace(temporary_path, path)
            except Exception:
                if os.path.exists(temporary_path):
                    os.unlink(temporary_path)
                raise
        except OSError:
            logger.warning("[PetActions] could not save state to %s", path, exc_info=True)


# The main plugin loader expects the name ``Plugin``.
Plugin = PetActionsPlugin  # type: ignore[misc]
