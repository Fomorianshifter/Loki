"""HTTP routes for the Loki live control plane.

Three read/act routes on the same host, port and Basic-auth check as the
rest of the web UI:

    GET  /api/controls          -> {"ok", "ready", "actions", "live", "queue",
                                    "queue_len", "history", "last_result", ...}
    GET  /api/live              -> {"ok", "ready", "updated", "doing", "live"}
    GET  /api/control/<id>      -> {"ok", "id", "enabled", "active", "action"}
    POST /api/control/<id>      -> run the action now (control_action hook) or
                                    queue it when the hook is absent (202)
    POST /api/control           -> same, id in the JSON/form body

web_ui.py keeps ownership of the server.  attach_web_routes(web_ui) adds the
routes without editing its handler: before web_ui.start() it wraps
web_ui._handler; on a server that is already running it swaps
server.RequestHandlerClass for a subclass.  The subclass runs the same
_is_allowed_client() and _is_authorized() checks the stock routes run, then
delegates every other path to the original do_GET/do_POST.

The pure functions (control_get / control_post / controls_payload) take the
shared_state dict, so they can be tested without a server.
"""

from __future__ import annotations

import json
import logging
import sys
import time
from http import HTTPStatus
from urllib.parse import parse_qs, unquote, urlparse

logger = logging.getLogger("loki.control_api")

KNOWN_ACTION_IDS = ("scan", "msf", "fix", "crack")
ACTION_ALIASES = {
    "crk": "crack",
    "cracks": "crack",
    "cracker": "crack",
    "msfconsole": "msf",
    "metasploit": "msf",
    "heal": "fix",
    "repair": "fix",
    "scan_now": "scan",
    "scanning": "scan",
}
MAX_BODY_BYTES = 8192
MAX_QUEUE_FALLBACK = 64


def canonical_action(value):
    """Canonical action id for *value* (aliases resolved), or None."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if not text:
        return None
    text = ACTION_ALIASES.get(text, text)
    return text if text in KNOWN_ACTION_IDS else None


def _json_safe(value, depth=0):
    """Deep copy of *value* that json.dumps can always serialise."""
    if depth > 6:
        return None
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return value
    if isinstance(value, dict):
        out = {}
        for key, item in list(value.items())[:64]:
            if isinstance(key, str):
                out[key] = _json_safe(item, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_json_safe(item, depth + 1) for item in list(value)[:64]]
    return str(value)[:120]


def _as_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return value
    return None


def _controls_block(shared):
    if not isinstance(shared, dict):
        return {}
    block = shared.get("loki_controls")
    return block if isinstance(block, dict) else {}


def _queue_preview(shared):
    """JSON-safe copy of the pending control_queue entries."""
    queue = shared.get("control_queue") if isinstance(shared, dict) else None
    if not isinstance(queue, list):
        return [], 0
    out = []
    for entry in queue[:MAX_QUEUE_FALLBACK]:
        if isinstance(entry, dict):
            out.append({
                "id": str(entry.get("id", ""))[:24],
                "ts": _as_number(entry.get("ts")),
                "source": str(entry.get("source", "queue"))[:16],
            })
        elif isinstance(entry, str):
            out.append({"id": entry[:24], "ts": None, "source": "queue"})
    return out, len(queue)


def controls_payload(shared):
    """Body of GET /api/controls (also what the control plane publishes)."""
    block = _controls_block(shared)
    actions = block.get("actions")
    live = block.get("live")
    history = block.get("history")
    queue, queue_len = _queue_preview(shared)
    payload = {
        "ok": True,
        "ready": bool(block),
        "source": "loki_controls",
        "updated": _as_number(block.get("updated")),
        "actions": _json_safe(actions) if isinstance(actions, list) else [],
        "live": _json_safe(live) if isinstance(live, dict) else {},
        "queue": queue,
        "queue_len": queue_len,
        "history": _json_safe(history) if isinstance(history, list) else [],
        "last_result": _json_safe(block.get("last_result")) if isinstance(block.get("last_result"), dict) else None,
        "last_event": _json_safe(live.get("last_event")) if isinstance(live, dict) and isinstance(live.get("last_event"), dict) else None,
    }
    return payload


def live_payload(shared):
    """Body of GET /api/live: the scene status line fields."""
    block = _controls_block(shared)
    live = block.get("live") if isinstance(block.get("live"), dict) else {}
    doing = live.get("doing")
    return {
        "ok": True,
        "ready": bool(block),
        "source": "loki_controls",
        "updated": _as_number(block.get("updated")),
        "doing": doing if isinstance(doing, str) else "",
        "live": _json_safe(live),
    }


def _find_action(block, action_id):
    actions = block.get("actions") if isinstance(block, dict) else None
    if isinstance(actions, list):
        for row in actions:
            if isinstance(row, dict) and row.get("id") == action_id:
                return row
    return None


def get_control(shared, raw_id):
    """GET /api/control/<id>: describe one action without running it."""
    text = raw_id.strip() if isinstance(raw_id, str) else ""
    aid = canonical_action(text)
    if aid is None:
        return HTTPStatus.NOT_FOUND, {"ok": False, "error": "unknown control", "id": text[:24]}
    block = _controls_block(shared)
    row = _find_action(block, aid)
    if row is None and block.get("actions"):
        return HTTPStatus.NOT_FOUND, {"ok": False, "error": "unknown control", "id": aid}
    if row is None:
        row = {"id": aid, "label": aid, "short": aid.upper(), "enabled": True, "active": False}
    return HTTPStatus.OK, {
        "ok": True,
        "id": aid,
        "enabled": bool(row.get("enabled", True)),
        "active": bool(row.get("active", False)),
        "action": _json_safe(row),
    }


def control_get(path, shared, query=""):
    """Answer one GET path.  Returns (HTTPStatus, json-able payload)."""
    if not isinstance(path, str):
        return HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"}
    if path in ("/api/controls", "/api/control"):
        return HTTPStatus.OK, controls_payload(shared)
    if path == "/api/live":
        return HTTPStatus.OK, live_payload(shared)
    if path.startswith("/api/control/"):
        return get_control(shared, unquote(path[len("/api/control/"):]))
    return HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"}


def control_post(path, body, shared):
    """Answer one POST path.  Returns (HTTPStatus, json-able payload)."""
    shared = shared if isinstance(shared, dict) else {}
    body = body if isinstance(body, dict) else {}
    if path == "/api/control":
        raw_id = body.get("id") or body.get("action") or body.get("name") or ""
    elif isinstance(path, str) and path.startswith("/api/control/"):
        raw_id = unquote(path[len("/api/control/"):]).strip() or body.get("id") or ""
    else:
        return HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"}
    if not isinstance(raw_id, str) or not raw_id.strip():
        return HTTPStatus.BAD_REQUEST, {"ok": False, "error": "control id is required"}
    aid = canonical_action(raw_id)
    if aid is None:
        return HTTPStatus.NOT_FOUND, {"ok": False, "error": "unknown control", "id": raw_id.strip()[:24]}
    block = _controls_block(shared)
    if block:
        if _find_action(block, aid) is None:
            return HTTPStatus.NOT_FOUND, {"ok": False, "error": "unknown control", "id": aid}
    elif aid not in KNOWN_ACTION_IDS:
        return HTTPStatus.NOT_FOUND, {"ok": False, "error": "unknown control", "id": aid}

    source = body.get("source") if isinstance(body.get("source"), str) else ""
    source = source.strip()[:16] or "api"
    hook = shared.get("control_action")
    if callable(hook):
        try:
            try:
                result = hook(aid, source=source)
            except TypeError:
                result = hook(aid)
        except Exception:
            logger.exception("control_action hook failed")
            return HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": "control failed", "id": aid}
        if isinstance(result, dict):
            payload = _json_safe(result)
            payload.setdefault("ok", True)
            payload.setdefault("id", aid)
            return HTTPStatus.OK, payload
        if isinstance(result, str) and result.strip():
            return HTTPStatus.OK, {"ok": True, "id": aid, "message": result.strip()[:80]}
        return HTTPStatus.OK, {"ok": True, "id": aid, "message": ""}

    # Plugin not loaded yet: append to the shared queue; the plugin drains it.
    queue = shared.get("control_queue")
    if not isinstance(queue, list):
        queue = []
        shared["control_queue"] = queue
    try:
        queue.append({"id": aid, "ts": round(time.time(), 3), "source": source})
        if len(queue) > MAX_QUEUE_FALLBACK:
            del queue[:-MAX_QUEUE_FALLBACK]
    except Exception:
        return HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": "queue unavailable", "id": aid}
    return HTTPStatus.ACCEPTED, {
        "ok": True,
        "queued": True,
        "id": aid,
        "queue_len": len(queue),
    }


def parse_body(raw, content_type=""):
    """Parse a small POST body (JSON or form).  Returns (dict, error-text)."""
    raw = raw or ""
    if not raw.strip():
        return {}, ""
    kind = (content_type or "").split(";")[0].strip().lower()
    if kind == "application/json" or raw.lstrip().startswith("{"):
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return None, "invalid json"
        if not isinstance(data, dict):
            return None, "invalid json"
        return data, ""
    try:
        form = parse_qs(raw, keep_blank_values=True)
    except Exception:
        return None, "invalid request"
    return {key: values[0] for key, values in form.items() if values}, ""


def is_control_path(path):
    if not isinstance(path, str):
        return False
    return path in ("/api/controls", "/api/live", "/api/control") or path.startswith("/api/control/")


def wrap_handler(base_handler, web_ui):
    """Subclass *base_handler* with the control-plane routes."""

    class ControlPlaneHandler(base_handler):
        _loki_control_routes = True

        def _control_allowed(self):
            allowed = getattr(self, "_is_allowed_client", None)
            if callable(allowed):
                try:
                    if not allowed():
                        self.send_error(HTTPStatus.NOT_FOUND)
                        return False
                except Exception:
                    logger.debug("control route client check failed", exc_info=True)
            authorize = getattr(base_handler, "_is_authorized", None)
            if callable(authorize):
                try:
                    ok = authorize(self)
                except Exception:
                    ok = False
                if not ok:
                    reject = getattr(self, "_reject_unauthorized", None)
                    if callable(reject):
                        reject()
                    else:
                        self.send_error(HTTPStatus.UNAUTHORIZED)
                    return False
            return True

        def _control_shared(self):
            return getattr(web_ui, "shared_state", None)

        def _control_body(self):
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
            except (TypeError, ValueError):
                return None, "invalid request"
            if length < 0 or length > MAX_BODY_BYTES:
                return None, "invalid request"
            try:
                raw = self.rfile.read(length).decode("utf-8", errors="replace") if length else ""
            except Exception:
                return None, "invalid request"
            return parse_body(raw, self.headers.get("Content-Type") or "")

        def do_GET(self):
            try:
                route = urlparse(getattr(self, "path", "") or "")
            except Exception:
                route = None
            if route is not None and is_control_path(route.path):
                if not self._control_allowed():
                    return
                status, payload = control_get(route.path, self._control_shared(), route.query)
                self._send_json(status, payload)
                return
            super().do_GET()

        def do_POST(self):
            try:
                route = urlparse(getattr(self, "path", "") or "")
            except Exception:
                route = None
            if route is not None and is_control_path(route.path):
                if not self._control_allowed():
                    return
                body, error = self._control_body()
                if error:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": error})
                    return
                status, payload = control_post(route.path, body, self._control_shared())
                self._send_json(status, payload)
                return
            super().do_POST()

    return ControlPlaneHandler


def attach_web_routes(web_ui):
    """Add the control-plane routes to a ConfigWebUI (live or not yet started).

    Safe to call twice: the wrapper marks itself with _loki_control_routes.
    Returns True when *web_ui* now serves the routes, False for None/junk.
    """
    if web_ui is None or not callable(getattr(web_ui, "_handler", None)):
        return False
    if getattr(web_ui, "_loki_control_routes", False):
        return True
    server = getattr(web_ui, "server", None)
    current = getattr(server, "RequestHandlerClass", None) if server is not None else None
    if isinstance(current, type) and not getattr(current, "_loki_control_routes", False):
        try:
            server.RequestHandlerClass = wrap_handler(current, web_ui)
        except Exception:
            logger.debug("Could not wrap the running web handler", exc_info=True)
    original = web_ui._handler
    try:
        def handler():
            base = original()
            if getattr(base, "_loki_control_routes", False):
                return base
            return wrap_handler(base, web_ui)

        web_ui._handler = handler
    except Exception:
        logger.debug("Could not wrap web_ui._handler", exc_info=True)
    try:
        web_ui._loki_control_routes = True
    except Exception:
        pass
    return True


def _looks_like_web_ui(candidate, shared_state=None):
    if candidate is None:
        return False
    if not callable(getattr(candidate, "_handler", None)):
        return False
    state = getattr(candidate, "shared_state", None)
    if not isinstance(state, dict):
        return False
    if isinstance(shared_state, dict) and state is not shared_state:
        return False
    return True


def find_running_web_ui(shared_state=None):
    """Find the live ConfigWebUI instance by looking for 'web_ui' in the
    frames of the running threads (main.py keeps it as a local).  None when
    the web UI is disabled or the local has a different shape."""
    try:
        frames = list(sys._current_frames().values())
    except Exception:
        return None
    seen = set()
    for frame in frames:
        depth = 0
        while frame is not None and depth < 80:
            key = id(frame)
            if key in seen:
                break
            seen.add(key)
            try:
                local = frame.f_locals
                candidate = local.get("web_ui") if hasattr(local, "get") else None
            except Exception:
                candidate = None
            if _looks_like_web_ui(candidate, shared_state):
                return candidate
            try:
                frame = frame.f_back
            except Exception:
                break
            depth += 1
    return None


__all__ = [
    "ACTION_ALIASES",
    "KNOWN_ACTION_IDS",
    "attach_web_routes",
    "canonical_action",
    "control_get",
    "control_post",
    "controls_payload",
    "find_running_web_ui",
    "get_control",
    "is_control_path",
    "live_payload",
    "parse_body",
    "wrap_handler",
]
