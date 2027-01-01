"""Live Loki control plane: state mirror, action queue and control hook.

The scene shows the companion as a live control panel.  This plugin is the
data behind it: every tick it mirrors what Loki is doing right now into
*.loki_controls* and publishes the objects the screen, the companion and the
web API share:

    shared_state["loki_controls"] = {
        "actions": [
            {"id": "scan",  "label": "Scan",  "short": "SCAN", "enabled": True, "active": False},
            {"id": "msf",   "label": "MSF",   "short": "MSF",  "enabled": True, "active": False},
            {"id": "fix",   "label": "Fix",   "short": "FIX",  "enabled": False, "active": False},
            {"id": "crack", "label": "Crack", "short": "CRK",  "enabled": True, "active": False},
        ],
        "live": {
            "doing": "scanning wlan1",        # short phrase, always non-empty
            "engines_running": 5, "engines_total": 14,
            "reward": 3.85, "cracks": 2,
            "ip": "10.0.0.42", "temp": 47.2,
            "last_event": {"id": "scan:1767...", "text": "scan: 5/15 engines",
                           "ok": True, "ts": 1767..., "action": "scan", "source": "screen"},
            # extras: action, degraded, heal_pending, iface, queue
        },
        "updated": <epoch>, "queue_len": <int>, "last_result": {...} | None,
        "history": [...], "executed": <int>, "dropped": <int>, "ignored": <int>,
    }

    shared_state["control_action"](id, source="api") -> result dict   # runs now
    shared_state["control_queue"]  = [{"id", "ts", "source"}, ...]    # drained on tick

A scene pill tap calls control_action(id, source="screen") when the callable
is present (loki_ui.press_scene_control does exactly that) and otherwise
appends to control_queue; both paths land in the same _execute().  The HTTP
routes (/api/controls, /api/live, /api/control/<id>) live in
loki_control_api.py: main.py calls attach_web(web_ui) and puts the same
object on LokiContext.web_ui, which on_start checks too (falling back to
loki_control_api.find_running_web_ui()).

Config: [plugins.loki_controls] (all optional, no table needed)

    enabled       true                  kill switch (main.py skips the plugin)
    actions       ["scan","msf","fix","crack"]   pills, in this order
    hold_seconds  6.0                   how long a tap's phrase/active lasts
    max_queue     32                    bound on control_queue
    history_size  12                    results kept in loki_controls["history"]
    api           true                  attach the HTTP routes to the web UI
    iface         ""                    label override (default: capture iface)

What the four actions do (all synchronous, never raise):

    scan   re-probe degraded engines + tick the capture supervisor now
    msf    nudge the metasploit engine: launch msfconsole / re-probe it
    fix    start the capture supervisor's self-heal for every fixable engine
    crack  make hcxtools + hashcat due now and tick (pcap -> 22000 -> potfile)

They reach the capture supervisor through the renderer registry the plugins
already share (ui._renderers["capture_engines"]["fn"].__self__.supervisor) or
an explicitly attached object (attach_capture()); every attribute is read
defensively, so a bare shared_state still yields a working mirror.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from collections import deque
from pathlib import Path

logger = logging.getLogger("loki.controls")

try:
    from plugins.base import Plugin
except Exception:
    class Plugin:  # type: ignore[no-redef]
        def __init__(self, config=None):
            self.config = config

try:
    import loki_control_api as control_api
except Exception:  # loaded from a different working directory
    import importlib.util as _ilu

    _api_path = Path(__file__).resolve().parent.parent / "loki_control_api.py"
    _spec = _ilu.spec_from_file_location("loki_control_api", _api_path)
    control_api = _ilu.module_from_spec(_spec)
    sys.modules["loki_control_api"] = control_api
    _spec.loader.exec_module(control_api)

PLUGIN_NAME = "loki_controls"
DEFAULT_ACTIONS = ("scan", "msf", "fix", "crack")

# label / short shown on the scene pill; doing = phrase while the tap is fresh
ACTION_DEFS = {
    "scan": {"label": "Scan", "short": "SCAN", "doing": "scanning {iface}"},
    "msf": {"label": "MSF", "short": "MSF", "doing": "running msfconsole"},
    "fix": {"label": "Fix", "short": "FIX", "doing": "healing engines"},
    "crack": {"label": "Crack", "short": "CRK", "doing": "cracking handshakes"},
}

_RUNNING_STATUSES = ("running", "ok", "idle", "waiting")
_DEGRADED_STATUSES = ("degraded", "error", "failed")
_FIXABLE_STATUSES = ("degraded", "error", "failed", "waiting", "restarting")
_DISABLED_STATUSES = ("disabled", "stopped")

DEFAULT_HOLD_SECONDS = 6.0
DEFAULT_MAX_QUEUE = 32
DEFAULT_HISTORY_SIZE = 12


# ---------------------------------------------------------------------------
# small value helpers (shared_state is untrusted input)


def _as_dict(value):
    return value if isinstance(value, dict) else {}


def _as_list(value):
    return value if isinstance(value, list) else None


def _as_int(value, default=None):
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return default
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value.strip()))
        except (TypeError, ValueError):
            return default
    return default


def _as_float(value, default=None):
    if isinstance(value, bool):
        return default
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    if out != out or out in (float("inf"), float("-inf")):
        return default
    return out


def _clean_text(value, limit=46):
    if not isinstance(value, str):
        return ""
    text = " ".join(value.replace("\r", " ").replace("\n", " ").split()).strip()
    if len(text) > limit:
        text = text[: max(1, limit - 1)].rstrip() + "…"
    return text


def _truthy(value, default=False):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
    return default


def _bounded_float(value, default, low, high):
    number = _as_float(value, default)
    if number < low:
        return low
    if number > high:
        return high
    return number


def _bounded_int(value, default, low, high):
    number = _as_int(value, default)
    if number < low:
        return low
    if number > high:
        return high
    return number


def normalize_action_list(value):
    """Canonical, de-duplicated action ids from a config list (default order)."""
    if isinstance(value, str):
        value = [part for part in value.replace(",", " ").split() if part]
    if not isinstance(value, (list, tuple)):
        return list(DEFAULT_ACTIONS)
    out = []
    for item in value:
        aid = control_api.canonical_action(item) if isinstance(item, str) else None
        if aid is not None and aid not in out:
            out.append(aid)
    return out or list(DEFAULT_ACTIONS)


def _queue_entry(entry):
    """(action_id, source) from one control_queue item, or (None, None)."""
    if isinstance(entry, str):
        aid = control_api.canonical_action(entry)
        return (aid, "queue") if aid else (None, None)
    if isinstance(entry, dict):
        raw = entry.get("id")
        if not isinstance(raw, str) or not raw.strip():
            raw = entry.get("action") if isinstance(entry.get("action"), str) else entry.get("name")
        aid = control_api.canonical_action(raw) if isinstance(raw, str) else None
        if aid is None:
            return None, None
        source = entry.get("source")
        source = _clean_text(source, 16) if isinstance(source, str) else "queue"
        return aid, source or "queue"
    return None, None


def summarize_capture(cap):
    """Numbers and engine rows read out of shared_state["capture_engines"]."""
    cap = _as_dict(cap)
    engines = _as_dict(cap.get("engines"))
    summary = _as_dict(cap.get("summary"))
    total = _as_int(summary.get("total"))
    if total is None or total < 0:
        total = len(engines)
    running = _as_int(summary.get("running"))
    if running is None:
        running = sum(
            1 for view in engines.values()
            if isinstance(view, dict) and view.get("status") in _RUNNING_STATUSES
        )
    degraded = _as_int(summary.get("degraded"))
    if degraded is None:
        degraded = sum(
            1 for view in engines.values()
            if isinstance(view, dict) and view.get("status") in _DEGRADED_STATUSES
        )
    crack_count = _as_int(summary.get("crack_count"))
    if crack_count is None:
        cracks_summary = _as_list(summary.get("cracks"))
        if cracks_summary is not None:
            crack_count = len(cracks_summary)
    if crack_count is None:
        cracks_list = _as_list(cap.get("cracks"))
        crack_count = len(cracks_list) if cracks_list is not None else None
    msf = engines.get("metasploit") if isinstance(engines.get("metasploit"), dict) else None
    msf_status = msf.get("status") if isinstance(msf, dict) else None
    hashcat = engines.get("hashcat") if isinstance(engines.get("hashcat"), dict) else None
    fixable = sum(
        1 for view in engines.values()
        if isinstance(view, dict) and view.get("status") in _FIXABLE_STATUSES
    )
    return {
        "has_capture": bool(engines) or total > 0,
        "engines": engines,
        "total": max(0, total),
        "running": max(0, running),
        "degraded": max(0, degraded),
        "crack_count": crack_count,
        "fixable": fixable,
        "msf_present": msf is not None,
        "msf_status": msf_status if isinstance(msf_status, str) else "",
        "msf_live": bool(isinstance(msf, dict) and msf_status == "running" and not msf.get("standin")),
        "msf_disabled": msf_status == "disabled",
        "hashcat_status": hashcat.get("status") if isinstance(hashcat, dict) and isinstance(hashcat.get("status"), str) else "",
        "heal_pending": bool(cap.get("self_heal_pending", False)),
        "iface": cap.get("iface") if isinstance(cap.get("iface"), str) else "",
    }


class LokiControlsPlugin(Plugin):
    """Publishes shared_state["loki_controls"] and runs the four controls."""

    def __init__(self, config=None):
        self.config = config if isinstance(config, dict) else {}
        self._actions = normalize_action_list(self.config.get("actions"))
        self._hold_seconds = _bounded_float(
            self.config.get("hold_seconds"), DEFAULT_HOLD_SECONDS, 0.0, 60.0
        )
        self._max_queue = _bounded_int(self.config.get("max_queue"), DEFAULT_MAX_QUEUE, 1, 512)
        self._history_size = _bounded_int(
            self.config.get("history_size"), DEFAULT_HISTORY_SIZE, 1, 64
        )
        self._api_enabled = _truthy(self.config.get("api"), True)
        iface = self.config.get("iface")
        self._iface_override = _clean_text(iface, 12) if isinstance(iface, str) else ""

        self._lock = threading.RLock()
        self._root = None
        self._ui = None
        self._capture = None          # optional explicit supervisor (tests / embedders)
        self._brain = None            # optional explicit a2c_brain plugin
        self._queue: list = []
        self._history: deque = deque(maxlen=self._history_size)
        self._last_event = None
        self._last_result = None
        self._last_snapshot = None
        self._hold: dict = {}
        self._hold_phrase: dict = {}
        self._executed = 0
        self._dropped = 0
        self._ignored = 0
        self._event_seq = 0
        self._pending_phrase = None
        self._started = False
        self._action_hook = self.control_action

    # ------------------------------------------------------------------
    # lifecycle

    def on_start(self, loki) -> None:
        shared = getattr(loki, "shared_state", None) if loki is not None else None
        self._root = shared if isinstance(shared, dict) else None
        self._ui = getattr(loki, "ui", None) if loki is not None else None
        if self._root is not None:
            existing = self._root.get("control_queue")
            if isinstance(existing, list):
                self._queue = existing
            self._root["control_queue"] = self._queue
            self._root["control_action"] = self._action_hook
        self._started = True
        snapshot = self._build(time.time(), None)
        self._last_snapshot = snapshot
        if self._root is not None:
            self._root["loki_controls"] = snapshot
        if self._api_enabled:
            # main.py hands the running ConfigWebUI over on LokiContext.web_ui
            # (and calls attach_web() for plugins that have it).  Fall back to
            # the thread-frame lookup for hosts that only call on_start.
            web_ui = getattr(loki, "web_ui", None) if loki is not None else None
            attached = self.attach_web(web_ui) if web_ui is not None else False
            if not attached:
                try:
                    web_ui = control_api.find_running_web_ui(self._root)
                    if web_ui is not None:
                        control_api.attach_web_routes(web_ui)
                except Exception:
                    logger.debug("control-plane HTTP routes not attached", exc_info=True)

    def on_tick(self, shared_state) -> None:
        frame = shared_state if isinstance(shared_state, dict) else {}
        self._adopt_queue(frame)
        self._drain_queue()
        snapshot = self._build(time.time(), frame)
        self._last_snapshot = snapshot
        frame["loki_controls"] = snapshot
        frame["control_queue"] = self._queue
        frame["control_action"] = self._action_hook

    def on_stop(self) -> None:
        self._started = False

    @property
    def state(self) -> dict | None:
        """Last published snapshot (main.py puts it under shared_state["loki_controls"])."""
        return self._last_snapshot

    # ------------------------------------------------------------------
    # optional handles

    def attach_web(self, web_ui) -> bool:
        """Attach the control-plane HTTP routes to a ConfigWebUI instance.

        main.py calls this for every plugin that defines it as soon as the
        plugin exists (and on_start gets the same object on LokiContext.web_ui).
        A no-op returning False when [plugins.loki_controls] api = false.
        """
        if not self._api_enabled or web_ui is None:
            return False
        try:
            return bool(control_api.attach_web_routes(web_ui))
        except Exception:
            logger.debug("control-plane HTTP routes not attached", exc_info=True)
            return False

    def attach_capture(self, supervisor) -> None:
        """Explicit capture supervisor (otherwise found through the UI registry)."""
        self._capture = supervisor

    def attach_brain(self, brain) -> None:
        self._brain = brain

    def _renderer_owner(self, name):
        ui = self._ui
        if ui is None:
            return None
        renderers = getattr(ui, "_renderers", None)
        if not isinstance(renderers, dict):
            return None
        entry = renderers.get(name)
        fn = entry.get("fn") if isinstance(entry, dict) else entry
        owner = getattr(fn, "__self__", None)
        if owner is not None:
            return owner
        if isinstance(fn, (tuple, list)) and fn:
            return getattr(fn[0], "__self__", None)
        return None

    def _supervisor(self):
        if self._capture is not None:
            return self._capture
        owner = self._renderer_owner("capture_engines")
        supervisor = getattr(owner, "supervisor", None) if owner is not None else None
        if supervisor is not None:
            return supervisor
        root = self._root if isinstance(self._root, dict) else {}
        candidate = root.get("capture_supervisor")
        if candidate is not None and not isinstance(candidate, (dict, list, str)):
            return candidate
        return None

    def _brain_plugin(self):
        if self._brain is not None:
            return self._brain
        return self._renderer_owner("a2c_brain")

    # ------------------------------------------------------------------
    # live data

    def _source(self, frame, key):
        if isinstance(frame, dict):
            value = frame.get(key)
            if isinstance(value, dict) and value:
                return value
        root = self._root
        if isinstance(root, dict):
            value = root.get(key)
            if isinstance(value, dict):
                return value
        if isinstance(frame, dict):
            value = frame.get(key)
            if isinstance(value, dict):
                return value
        return {}

    def _collect(self, frame):
        cap = self._source(frame, "capture_engines")
        cap_info = summarize_capture(cap)
        a2c_state = self._source(frame, "a2c_brain")
        if not a2c_state:
            brain = self._brain_plugin()
            if brain is not None:
                try:
                    brain_state = getattr(brain, "state", None)
                except Exception:
                    brain_state = None
                if isinstance(brain_state, dict):
                    a2c_state = brain_state
        system = self._source(frame, "system")
        memtemp = self._source(frame, "memtemp")

        brain_action = a2c_state.get("current_action")
        brain_action = brain_action.strip().lower() if isinstance(brain_action, str) else ""
        reward = _as_float(a2c_state.get("last_reward"))

        ip = ""
        for candidate in (system.get("ip"), memtemp.get("ip")):
            if isinstance(candidate, str) and candidate.strip():
                ip = candidate.strip()
                break
        if not ip:
            for holder in (system, memtemp):
                ips = holder.get("ips")
                if isinstance(ips, (list, tuple)):
                    first = next((x for x in ips if isinstance(x, str) and x.strip()), "")
                    if first:
                        ip = first.strip()
                        break
        temp = _as_float(system.get("cpu_temp"))
        if temp is None:
            temp = _as_float(memtemp.get("cpu_temp"))

        iface = self._iface_override or cap_info["iface"] or "wlan1"
        return {
            "capture": cap_info,
            "brain_action": brain_action,
            "reward": reward,
            "ip": ip,
            "temp": temp,
            "iface": iface,
        }

    def _fresh_capture(self, supervisor):
        try:
            state = getattr(supervisor, "state", None)
            if callable(state):
                state = state()
        except Exception:
            state = None
        return summarize_capture(state)

    def _clock(self, supervisor):
        clock = getattr(supervisor, "_clock", None)
        if callable(clock):
            try:
                return float(clock())
            except Exception:
                pass
        return time.monotonic()

    def _nudge(self, supervisor, statuses, now_mono):
        status = getattr(supervisor, "_status", None)
        if not isinstance(status, dict):
            return []
        nudged = []
        for name, st in status.items():
            if isinstance(st, dict) and st.get("status") in statuses:
                try:
                    st["next_run"] = now_mono
                    nudged.append(name)
                except Exception:
                    pass
        return nudged

    def _doing(self, now, data):
        cap = data["capture"]
        held = [
            (until, aid) for aid, until in self._hold.items()
            if until > now and aid in self._hold_phrase
        ]
        if held:
            return self._hold_phrase[max(held)[1]]
        if cap["heal_pending"]:
            return "healing engines"
        action = data["brain_action"]
        if action == "scan":
            return ("scanning " + data["iface"]).strip()
        if action == "channel_hop":
            return "channel hopping"
        if action == "focus_ap":
            return "focusing AP"
        if action == "cooldown":
            return "cooling down"
        if cap["hashcat_status"] == "running":
            return "cracking handshakes"
        if cap["has_capture"] and cap["total"] > 0 and cap["running"] <= 0:
            return "waiting for engines"
        return "idle"

    def _action_flags(self, aid, now, data):
        cap = data["capture"]
        held = now < self._hold.get(aid, 0.0)
        if aid == "scan":
            return True, bool(held or data["brain_action"] == "scan")
        if aid == "msf":
            enabled = True
            if cap["msf_disabled"]:
                enabled = False
            return enabled, bool(held or cap["msf_live"])
        if aid == "fix":
            active = bool(held or cap["heal_pending"])
            enabled = active or cap["fixable"] > 0
            return bool(enabled), active
        if aid == "crack":
            enabled = (not cap["has_capture"]) or cap["hashcat_status"] not in ("disabled", "stopped") or (cap["crack_count"] or 0) > 0
            active = bool(held or cap["hashcat_status"] == "running")
            return bool(enabled), active
        return True, held

    def _build(self, now, frame):
        data = self._collect(frame)
        cap = data["capture"]
        actions = []
        for aid in self._actions:
            definition = ACTION_DEFS.get(aid)
            if definition is None:
                continue
            enabled, active = self._action_flags(aid, now, data)
            actions.append({
                "id": aid,
                "label": definition["label"],
                "short": definition["short"],
                "enabled": bool(enabled),
                "active": bool(active),
            })
        live = {"doing": _clean_text(self._doing(now, data), 24) or "idle"}
        if cap["total"] > 0:
            live["engines_running"] = int(cap["running"])
            live["engines_total"] = int(cap["total"])
        if data["reward"] is not None:
            live["reward"] = round(float(data["reward"]), 4)
        if cap["crack_count"] is not None:
            live["cracks"] = max(0, int(cap["crack_count"]))
        if data["ip"]:
            live["ip"] = _clean_text(data["ip"], 24)
        if data["temp"] is not None:
            live["temp"] = round(float(data["temp"]), 1)
        live["last_event"] = dict(self._last_event) if isinstance(self._last_event, dict) else None
        if data["brain_action"]:
            live["action"] = data["brain_action"][:16]
        live["degraded"] = int(cap["degraded"])
        live["heal_pending"] = bool(cap["heal_pending"])
        live["iface"] = data["iface"][:12]
        live["queue"] = len(self._queue)
        return {
            "source": PLUGIN_NAME,
            "updated": round(now, 3),
            "actions": actions,
            "live": live,
            "queue_len": len(self._queue),
            "history": [dict(item) for item in list(self._history)[-self._history_size:]],
            "last_result": dict(self._last_result) if isinstance(self._last_result, dict) else None,
            "executed": self._executed,
            "dropped": self._dropped,
            "ignored": self._ignored,
        }

    # ------------------------------------------------------------------
    # queue

    def _adopt_queue(self, frame):
        root = self._root if isinstance(self._root, dict) else None
        for container in (frame, root):
            if not isinstance(container, dict):
                continue
            queue = container.get("control_queue")
            if isinstance(queue, list) and queue is not self._queue:
                if queue:
                    try:
                        self._queue.extend(queue)
                    except Exception:
                        pass
                try:
                    container["control_queue"] = self._queue
                except Exception:
                    pass
        if len(self._queue) > self._max_queue:
            drop = len(self._queue) - self._max_queue
            del self._queue[:drop]
            self._dropped += drop

    def _drain_queue(self):
        if not self._queue:
            return
        with self._lock:
            pending = list(self._queue)
            self._queue.clear()
        if len(pending) > self._max_queue:
            extra = len(pending) - self._max_queue
            pending = pending[extra:]
            self._dropped += extra
        for entry in pending:
            aid, source = _queue_entry(entry)
            if aid is None:
                self._ignored += 1
                continue
            self._execute(aid, source=source or "queue")

    # ------------------------------------------------------------------
    # actions

    def control_action(self, action_id, source="api"):
        """Run one control now (scene pill, web API, queue drain).  Never raises."""
        return self._execute(action_id, source=source)

    def _execute(self, action_id, source="api"):
        raw_id = action_id if isinstance(action_id, str) else str(action_id or "")
        aid = control_api.canonical_action(raw_id)
        with self._lock:
            now = time.time()
            src = _clean_text(source, 16) if isinstance(source, str) else "api"
            if aid is None:
                result = {
                    "ok": False,
                    "id": _clean_text(raw_id, 24) or "?",
                    "label": "",
                    "message": _clean_text("unknown control: " + raw_id, 46) or "unknown control",
                    "ts": round(now, 3),
                    "source": src or "api",
                    "error": "unknown",
                }
                self._last_result = result
                self._ignored += 1
                self._last_snapshot = self._build(now, None)
                if isinstance(self._root, dict):
                    try:
                        self._root["loki_controls"] = self._last_snapshot
                    except Exception:
                        pass
                return result
            data = self._collect(None)
            handler = getattr(self, "_do_" + aid)
            self._pending_phrase = None
            try:
                ok, message, hold = handler(now, data)
            except Exception as exc:  # never let a control take the loop down
                logger.exception("control %s failed", aid)
                ok, message, hold = False, f"{aid} failed: {type(exc).__name__}", 0.0
            definition = ACTION_DEFS[aid]
            result = {
                "ok": bool(ok),
                "id": aid,
                "label": definition["label"],
                "message": _clean_text(message, 46) or definition["label"],
                "ts": round(now, 3),
                "source": src or "api",
            }
            if ok and hold > 0:
                self._hold[aid] = now + float(hold)
                self._hold_phrase[aid] = self._pending_phrase or self._phrase_for(aid, data)
            self._pending_phrase = None
            self._event_seq += 1
            event_id = f"{aid}:{int(now * 1000)}:{self._event_seq}"
            self._last_event = {
                "id": event_id,
                "text": result["message"],
                "ok": bool(ok),
                "ts": round(now, 3),
                "action": aid,
                "source": result["source"],
            }
            self._last_result = result
            self._history.append(dict(result))
            self._executed += 1
            self._last_snapshot = self._build(now, None)
            if isinstance(self._root, dict):
                try:
                    self._root["loki_controls"] = self._last_snapshot
                except Exception:
                    pass
            return result

    def _phrase_for(self, aid, data):
        template = ACTION_DEFS[aid]["doing"]
        return template.format(iface=data["iface"])[:24]

    def _do_scan(self, now, data):
        supervisor = self._supervisor()
        if supervisor is None:
            return True, "scan requested", self._hold_seconds
        mono = self._clock(supervisor)
        self._nudge(supervisor, ("degraded", "waiting", "restarting", "hardware"), mono)
        try:
            supervisor.tick(mono)
        except Exception:
            logger.debug("capture tick after scan failed", exc_info=True)
        fresh = self._fresh_capture(supervisor)
        if fresh["total"] > 0:
            message = f"scan: {fresh['running']}/{fresh['total']} engines"
        else:
            message = "scan started"
        return True, message, self._hold_seconds

    def _do_msf(self, now, data):
        supervisor = self._supervisor()
        if supervisor is None:
            return True, "msf requested", self._hold_seconds
        mono = self._clock(supervisor)
        status = getattr(supervisor, "_status", None)
        st = status.get("metasploit") if isinstance(status, dict) else None
        if isinstance(st, dict) and st.get("status") not in _DISABLED_STATUSES:
            try:
                st["next_run"] = mono
            except Exception:
                pass
        try:
            supervisor.tick(mono)
        except Exception:
            logger.debug("capture tick after msf failed", exc_info=True)
        fresh = self._fresh_capture(supervisor)
        if fresh["msf_disabled"]:
            return False, "msf: metasploit disabled", 0.0
        if fresh["msf_live"]:
            self._pending_phrase = "running msfconsole"
            return True, "msfconsole running", self._hold_seconds
        if not fresh["msf_present"] and data["capture"]["has_capture"]:
            return False, "msf: engine not registered", 0.0
        status_text = fresh["msf_status"] or "starting"
        self._pending_phrase = "starting msfconsole"
        return True, f"msf: {status_text}", self._hold_seconds

    def _do_fix(self, now, data):
        supervisor = self._supervisor()
        if supervisor is None:
            return True, "nothing to fix", 0.0
        status = getattr(supervisor, "_status", None)
        names = []
        if isinstance(status, dict):
            names = [
                name for name, st in status.items()
                if isinstance(st, dict) and st.get("status") in _FIXABLE_STATUSES
            ]
        thread = getattr(supervisor, "_heal_thread", None)
        pending = bool(thread is not None and getattr(thread, "is_alive", lambda: False)())
        if pending:
            return True, "fix: already healing", self._hold_seconds
        if not names:
            return True, "nothing to fix", 0.0
        if thread is not None:
            try:
                supervisor._heal_thread = None  # finished heal: allow another pass
            except Exception:
                pass
        maybe = getattr(supervisor, "_maybe_self_heal", None)
        if callable(maybe):
            try:
                maybe(names)
            except Exception:
                logger.debug("self-heal start failed", exc_info=True)
        thread = getattr(supervisor, "_heal_thread", None)
        started = bool(thread is not None and getattr(thread, "is_alive", lambda: False)())
        if started:
            return True, f"fix: healing {len(names)} engines", self._hold_seconds
        # No installer path here (non-Linux / auto_install off): retry instead.
        mono = self._clock(supervisor)
        nudged = self._nudge(supervisor, _FIXABLE_STATUSES, mono)
        try:
            supervisor.tick(mono)
        except Exception:
            logger.debug("capture tick after fix failed", exc_info=True)
        if nudged:
            return True, f"fix: retrying {len(nudged)} engines", self._hold_seconds
        return False, "fix: no installer here", 0.0

    def _do_crack(self, now, data):
        supervisor = self._supervisor()
        if supervisor is None:
            return True, "crack requested", self._hold_seconds
        mono = self._clock(supervisor)
        specs = getattr(supervisor, "_specs_by_name", None)
        status = getattr(supervisor, "_status", None)
        nudged = []
        if isinstance(specs, dict) and isinstance(status, dict):
            for name in ("hcxtools", "hashcat"):
                st = status.get(name)
                if name in specs and isinstance(st, dict) and st.get("status") not in _DISABLED_STATUSES:
                    try:
                        st["next_run"] = mono
                        nudged.append(name)
                    except Exception:
                        pass
        if nudged:
            try:
                supervisor.tick(mono)
            except Exception:
                logger.debug("capture tick after crack failed", exc_info=True)
        fresh = self._fresh_capture(supervisor)
        cracks = fresh["crack_count"] if fresh["crack_count"] is not None else data["capture"]["crack_count"]
        cracks = cracks or 0
        if cracks > 0 and nudged:
            return True, f"crack: {cracks} cracked · queued", self._hold_seconds
        if cracks > 0:
            return True, f"crack: {cracks} cracked", self._hold_seconds
        if nudged:
            return True, "crack: queued for hashcat", self._hold_seconds
        return False, "crack: nothing to crack", 0.0


Plugin = LokiControlsPlugin  # type: ignore[misc]

__all__ = [
    "ACTION_DEFS",
    "DEFAULT_ACTIONS",
    "LokiControlsPlugin",
    "PLUGIN_NAME",
    "normalize_action_list",
    "summarize_capture",
]
