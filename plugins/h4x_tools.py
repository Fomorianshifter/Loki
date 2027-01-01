"""h4x_tools: H4X-Tools (vil/H4X-Tools) OSINT toolkit on the Loki screen.

H4X-Tools is a modular terminal toolkit for OSINT, reconnaissance and
scraping (https://github.com/vil/H4X-Tools, GPL-3.0, Python 3.10+).  Loki
finds a clone (config clone_dir, /opt/loki, /opt, ~, ~/Downloads, ~/Desktop,
~/Documents, the checkout this file lives in) and drives its real command
line:

* the supervisor's ``h4x_tools`` periodic engine runs
  ``h4xtools.py --list-tools --no-internet-check`` every 10 min and stores
  the catalog in ``<run_dir>/h4x/h4x_tools_catalog.json`` (+ the raw output
  in ``h4x_tools_last.txt``);
* this plugin publishes ``shared_state["h4x_tools"]`` - the JSON-safe
  snapshot the H4X-TOOLS tools tile reads - with ``available, path, version,
  last_run, last_result, lines, actions`` plus the clone/tool details, and
  the stable callable ``shared_state["h4x_tools_action"](name, payload=None)``
  that runs one real tool:

      tools        --list-tools --no-internet-check   (catalog, no network)
      ip           --ip <target>                      (DNS + ipinfo.io geo)
      whois        --whois <domain>
      port         --port <target> --port-range <n>   (TCP scan, 50 threads)
      wifi         --wifi-finder                      (nmcli / netsh)
      wifi_vault   --wifi-vault                       (saved Wi-Fi passwords)
      local_users  --local-users
      fake_info    --fake-info                        (Faker identity)

Actions run ``[python] h4xtools.py <flags>`` in the clone directory (the
clone's .venv interpreter when present), time out after action_timeout
seconds (60 for port), and write their output to
``<run_dir>/h4x/<action>-<stamp>.txt`` (newest keep_outputs kept).

Every real output lives under ``<run_dir>/h4x`` (catalog, last run text,
per-action logs); the snapshot carries the stable ``run_dir`` (same path)
and ``outputs`` (newest files), and the newest catalog / last / action
output is mirrored to ``<state>/vault/events/h4x/`` (+ ``latest.json``)
so the vault collector can pick it up.  state = ~/.local/share/loki unless
[plugins.h4x_tools] state_dir / vault_dir overrides it.

Config ([plugins.h4x_tools], all optional - the plugin is ON by default):

    enabled          true
    clone_dir        ""        # explicit clone dir (default: auto-discovery)
    clone_dirs       []        # extra roots to scan
    clone_discovery  true      # false turns the clone search off
    python           ""        # interpreter override (default: clone .venv)
    out_dir          ""        # default <run_dir>/h4x
    refresh_interval 5.0       # seconds between clone/status re-reads
    action_timeout   25.0      # seconds per action
    keep_outputs     12        # newest <action>-<stamp>.txt files kept
    state_dir        ""        # default ~/.local/share/loki
    vault_dir        ""        # default <state>/vault/events/h4x
    vault_events     true      # false stops the vault mirror
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

logger = logging.getLogger("loki.h4x_tools")

try:
    from plugins.base import Plugin
except Exception:
    class Plugin:  # type: ignore[no-redef]
        def __init__(self, config=None):
            self.config = config

        def on_start(self, loki):
            pass

        def on_tick(self, state):
            pass

        def on_stop(self):
            pass

try:
    from plugins import capture_engines as capture
except Exception:  # pragma: no cover - only when imported outside the tree
    capture = None

DEFAULT_RUN_DIR = "~/.local/share/loki/captures"
OUT_DIR_NAME = "h4x"
CATALOG_FILE = "h4x_tools_catalog.json"
STAMP_FILE = "h4x_tools_last.txt"
KEEP_OUTPUTS = 12
OUTPUTS_LIMIT = 12
AUTO_STATE_FILE = "h4x_tools_state.json"
AUTO_ACTIONS_DEFAULT = ("tools", "local_users", "wifi", "wifi_vault", "fake_info", "ip")
AUTO_TARGET_ACTIONS_DEFAULT = ("ip",)
AUTO_QUEUE_LIMIT = 16
AUTO_SEEN_LIMIT = 256
AUTO_PROGRESS_LIMIT = 8
AUTO_IP_LOOKUP_LIMIT = 4
VAULT_EVENTS_SUBDIR = ("vault", "events", "h4x")

# Real H4X-Tools direct-run flags (h4xtools.py --help): the aliases below are
# the first entry of each tool's `aliases` tuple in tools/<module>.py.
ACTIONS = (
    {"id": "tools", "label": "TOOLS", "args": ["--list-tools", "--no-internet-check"],
     "target": "", "timeout": 20.0, "help": "print the tool catalog (no network)"},
    {"id": "ip", "label": "IP", "args": ["--ip", "{target}", "--no-internet-check"],
     "target": "host or IP", "timeout": 30.0, "help": "resolve a host + ipinfo.io geolocation"},
    {"id": "whois", "label": "WHOIS", "args": ["--whois", "{target}", "--no-internet-check"],
     "target": "domain", "timeout": 30.0, "help": "WHOIS lookup"},
    {"id": "port", "label": "PORT",
     "args": ["--port", "{target}", "--port-range", "{range}", "--no-internet-check"],
     "target": "host or IP", "timeout": 60.0, "range": 100,
     "help": "TCP port scan (50 threads)"},
    {"id": "wifi", "label": "WIFI", "args": ["--wifi-finder", "--no-internet-check"],
     "target": "", "timeout": 30.0, "help": "nearby Wi-Fi networks (nmcli / netsh)"},
    {"id": "wifi_vault", "label": "VAULT", "args": ["--wifi-vault", "--no-internet-check"],
     "target": "", "timeout": 30.0, "help": "saved Wi-Fi passwords (nmcli / netsh)"},
    {"id": "local_users", "label": "USERS", "args": ["--local-users", "--no-internet-check"],
     "target": "", "timeout": 20.0, "help": "list local user accounts"},
    {"id": "fake_info", "label": "FAKEID", "args": ["--fake-info", "--no-internet-check"],
     "target": "", "timeout": 20.0, "help": "generate a fake identity (Faker)"},
)

ACTION_ALIASES = {
    "list": "tools", "list-tools": "tools", "list_tools": "tools", "catalog": "tools",
    "port_scanner": "port", "port-scanner": "port", "portscan": "port",
    "wifi-finder": "wifi", "wififinder": "wifi", "wifi_finder": "wifi",
    "wifi-vault": "wifi_vault", "vault": "wifi_vault", "wifi-vaults": "wifi_vault",
    "users": "local_users", "local-users": "local_users",
    "fake": "fake_info", "fake-info": "fake_info", "fakeinfo": "fake_info",
}

_ACTION_IDS = tuple(spec["id"] for spec in ACTIONS)
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def action_names() -> list[str]:
    """Action ids accepted by ``h4x_tools_action``."""
    return list(_ACTION_IDS)


def normalize_action(name) -> str:
    text = str(name or "").strip().lower()
    if not text:
        return ""
    if text in ACTION_ALIASES:
        return ACTION_ALIASES[text]
    dashed = text.replace("-", "_")
    if dashed in _ACTION_IDS:
        return dashed
    return text


def action_spec(name):
    norm = normalize_action(name)
    for spec in ACTIONS:
        if spec["id"] == norm:
            return spec
    return None


def build_action_args(name, payload=None):
    """Arguments for one action: returns (spec, argv_flags, error).

    *payload* is the target string, or a dict with target/range keys.
    """
    spec = action_spec(name)
    if spec is None:
        return None, [], "unknown action %r; try: %s" % (name, ", ".join(_ACTION_IDS))
    target = ""
    range_n = spec.get("range")
    if isinstance(payload, dict):
        target = str(payload.get("target") or payload.get("value") or payload.get("host") or "").strip()
        if payload.get("range") not in (None, ""):
            range_n = payload.get("range")
    elif payload is not None:
        target = str(payload).strip()
    if spec["target"] and not target:
        return spec, [], f"{spec['id']} needs a target ({spec['target']}): pass payload"
    args = []
    for part in spec["args"]:
        if part == "{target}":
            args.append(target)
        elif part == "{range}":
            try:
                value = max(1, int(float(range_n if range_n is not None else 100)))
            except (TypeError, ValueError):
                value = 100
            args.append(str(value))
        else:
            args.append(part)
    return spec, args, ""


def _read_json(path):
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return None


def _engine_state(shared, name):
    cap = shared.get("capture_engines") if isinstance(shared, dict) else None
    engines = cap.get("engines") if isinstance(cap, dict) else None
    engine = engines.get(name) if isinstance(engines, dict) else None
    return engine if isinstance(engine, dict) else {}


def _catalog_line(catalog):
    if not isinstance(catalog, dict) or not catalog:
        return ""
    rc = catalog.get("rc")
    count = 0
    try:
        count = int(catalog.get("count") or 0)
    except (TypeError, ValueError):
        count = 0
    build = str(catalog.get("build") or "")
    if rc not in (0, None):
        return f"H4X-Tools exit {rc} — see logs/h4x_tools.log"
    if count:
        return f"H4X-Tools {build or 'run'}: {count} tools"
    return "H4X-Tools ran ok"


def _short(text, limit=44):
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: limit - 1] + "…"


def _config_list(value, default):
    """String list from config (list/tuple or comma-separated), else default."""
    if isinstance(value, str) and value.strip():
        items = [part.strip() for part in value.replace(",", " ").split() if part.strip()]
        return tuple(items) if items else tuple(default)
    if isinstance(value, (list, tuple)):
        items = [str(part).strip() for part in value if str(part).strip()]
        return tuple(items) if items else tuple(default)
    return tuple(default)


def _is_public_ip(text):
    try:
        return ipaddress.ip_address(str(text).strip()).is_global
    except ValueError:
        return False


class H4xToolsPlugin(Plugin):
    """Discover the H4X-Tools clone, publish its state and run its tools."""

    def __init__(self, config=None):
        super().__init__(config)
        self._cfg = dict(config) if isinstance(config, dict) else {}
        self._shared = None
        self._lock = threading.RLock()
        self._snapshot: dict = {}
        self._last_refresh = 0.0
        self._last_action = None
        self._last_result = ""
        self._running = 0
        self._action_hook = self.action
        self._vault_sig = None
        try:
            self._refresh_interval = max(0.5, float(self._cfg.get("refresh_interval", 5.0)))
        except (TypeError, ValueError):
            self._refresh_interval = 5.0
        try:
            self._action_timeout = max(1.0, float(self._cfg.get("action_timeout", 25.0)))
        except (TypeError, ValueError):
            self._action_timeout = 25.0
        try:
            self._keep_outputs = max(1, int(self._cfg.get("keep_outputs", KEEP_OUTPUTS)))
        except (TypeError, ValueError):
            self._keep_outputs = KEEP_OUTPUTS
        self._auto_run = self._cfg.get("auto_run", True) is not False
        self._auto_actions = _config_list(self._cfg.get("auto_actions"), AUTO_ACTIONS_DEFAULT)
        self._auto_target_actions = _config_list(
            self._cfg.get("auto_target_actions"), AUTO_TARGET_ACTIONS_DEFAULT
        )
        try:
            self._auto_cooldown = max(2.0, float(self._cfg.get("auto_target_cooldown", 20.0)))
        except (TypeError, ValueError):
            self._auto_cooldown = 20.0
        self._auto_target = str(self._cfg.get("auto_target") or "").strip()
        self._auto_queue = []
        self._auto_event = threading.Event()
        self._auto_stop = threading.Event()
        self._auto_thread = None
        self._auto_progress = []
        self._auto_last_scan = float("-inf")
        self._auto_state = {"auto_ran": False, "seen_targets": []}
        self._auto_loaded = False

    # lifecycle

    def on_start(self, loki):
        self._shared = getattr(loki, "shared_state", None) if loki is not None else None
        self._load_auto_state()
        self._refresh(self._shared)
        if isinstance(self._shared, dict):
            self._shared["h4x_tools"] = dict(self._snapshot)
            self._shared["h4x_tools_action"] = self._action_hook
        self._start_auto()

    def on_tick(self, shared_state):
        if not isinstance(shared_state, dict):
            return
        now = time.monotonic()
        if not self._snapshot or (now - self._last_refresh) >= self._refresh_interval:
            self._refresh(shared_state)
        try:
            self._auto_tick(shared_state)
        except Exception:
            logger.debug("h4x_tools auto tick failed", exc_info=True)
        snapshot = dict(self._snapshot)
        shared_state["h4x_tools"] = snapshot
        shared_state["h4x_tools_action"] = self._action_hook

    def on_stop(self):
        self._auto_stop.set()
        self._auto_event.set()
        thread, self._auto_thread = self._auto_thread, None
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(timeout=2.0)
            except Exception:
                pass
        self._save_auto_state()
        self._publish()

    # automatic run: baseline actions once, then an IP lookup per new attacker

    def _auto_state_path(self):
        raw = str(self._cfg.get("state_path") or "").strip()
        if raw:
            return Path(raw).expanduser()
        return self._state_dir(self._shared) / AUTO_STATE_FILE

    def _load_auto_state(self):
        if self._auto_loaded:
            return
        self._auto_loaded = True
        data = _read_json(self._auto_state_path())
        if not isinstance(data, dict):
            return
        seen = data.get("seen_targets")
        seen_list = [str(item) for item in seen if isinstance(item, str)] if isinstance(seen, (list, tuple)) else []
        self._auto_state = {
            "auto_ran": bool(data.get("auto_ran", False)),
            "seen_targets": seen_list[-AUTO_SEEN_LIMIT:],
        }

    def _save_auto_state(self):
        if self._cfg.get("persist", True) is False:
            return
        try:
            path = self._auto_state_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(self._auto_state, indent=2, sort_keys=True), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            logger.debug("Could not save h4x_tools auto state", exc_info=True)

    def _start_auto(self):
        if not self._auto_run:
            return None
        if self._auto_thread is not None and self._auto_thread.is_alive():
            return self._auto_thread
        self._auto_stop.clear()
        thread = threading.Thread(target=self._auto_worker, name="h4x-auto", daemon=True)
        self._auto_thread = thread
        try:
            thread.start()
        except Exception:
            self._auto_thread = None
        return thread

    def _auto_worker(self):
        while not self._auto_stop.is_set():
            job = None
            with self._lock:
                if self._auto_queue:
                    job = self._auto_queue.pop(0)
            if job is None:
                self._auto_event.wait(0.5)
                self._auto_event.clear()
                continue
            try:
                result = self.run_action(job.get("action"), payload=job.get("payload"), source=job.get("source") or "auto")
            except Exception as exc:
                result = {"ok": False, "action": job.get("action"), "message": f"{type(exc).__name__}: {exc}",
                          "ts": time.time(), "source": job.get("source") or "auto"}
            entry = {
                "action": str(job.get("action") or ""),
                "target": str(job.get("target") or ""),
                "ok": bool(isinstance(result, dict) and result.get("ok")),
                "message": _short(str((result or {}).get("message") or ""), 120) if isinstance(result, dict) else "",
                "ts": time.time(),
                "source": str(job.get("source") or "auto"),
            }
            with self._lock:
                self._auto_progress.append(entry)
                del self._auto_progress[:-AUTO_PROGRESS_LIMIT]
            self._save_auto_state()

    def _enqueue_auto(self, action, payload=None, source="auto"):
        spec = action_spec(action)
        if spec is None:
            return False
        target = ""
        if isinstance(payload, dict):
            target = str(payload.get("target") or "")
        elif payload is not None:
            target = str(payload)
        entry = {"action": spec["id"], "payload": payload, "target": target, "source": source}
        with self._lock:
            if any(job.get("action") == entry["action"] and job.get("target") == target for job in self._auto_queue):
                return False
            if len(self._auto_queue) >= AUTO_QUEUE_LIMIT:
                return False
            self._auto_queue.append(entry)
        self._auto_event.set()
        return True

    def _auto_ip_target(self, shared):
        if self._auto_target:
            return self._auto_target
        shared = shared if isinstance(shared, dict) else {}
        system = shared.get("system") if isinstance(shared.get("system"), dict) else {}
        value = system.get("ip")
        if isinstance(value, str) and value.strip():
            return value.strip()
        ips = system.get("ips")
        if isinstance(ips, (list, tuple)):
            for value in ips:
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return ""

    def _auto_tick(self, shared):
        if not self._auto_run or not self._enabled():
            return
        snapshot = self._snapshot if isinstance(self._snapshot, dict) else {}
        if not snapshot.get("available") or snapshot.get("enabled") is False:
            return
        if not self._auto_state.get("auto_ran"):
            target = self._auto_ip_target(shared)
            enqueued = 0
            for name in self._auto_actions:
                spec = action_spec(name)
                if spec is None:
                    continue
                if spec["target"] and not target:
                    continue
                payload = {"target": target} if spec["target"] else None
                if self._enqueue_auto(spec["id"], payload=payload, source="auto"):
                    enqueued += 1
            if enqueued:
                self._auto_state["auto_ran"] = True
                self._save_auto_state()
                logger.info("[H4X-Tools] auto baseline queued: %s", ", ".join(self._auto_actions))
        if not self._auto_target_actions:
            return
        now = time.time()
        if now - self._auto_last_scan < self._auto_cooldown:
            return
        self._auto_last_scan = now
        targets = self._attacker_targets(shared)
        if not targets:
            return
        seen = list(self._auto_state.get("seen_targets") or [])
        seen_set = set(seen)
        changed = False
        looked = 0
        for ip in targets:
            if ip in seen_set:
                continue
            seen.append(ip)
            seen_set.add(ip)
            changed = True
            if looked >= AUTO_IP_LOOKUP_LIMIT:
                continue
            for name in self._auto_target_actions:
                spec = action_spec(name)
                if spec is None or not spec["target"]:
                    continue
                if self._enqueue_auto(spec["id"], payload={"target": ip}, source="auto-target"):
                    looked += 1
        if changed:
            self._auto_state["seen_targets"] = seen[-AUTO_SEEN_LIMIT:]
            self._save_auto_state()
            logger.info("[H4X-Tools] new attacker target(s): %s", ", ".join(targets[-AUTO_IP_LOOKUP_LIMIT:]))

    @staticmethod
    def _attacker_targets(shared):
        shared = shared if isinstance(shared, dict) else {}
        targets = []
        krawl_map = shared.get("krawl_map")
        entries = krawl_map.get("entries") if isinstance(krawl_map, dict) else None
        if isinstance(entries, (list, tuple)):
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                ip = str(entry.get("ip") or "").strip()
                if ip and _is_public_ip(ip) and ip not in targets:
                    targets.append(ip)
        return targets

    def _auto_snapshot(self):
        with self._lock:
            queue = [{"action": job["action"], "target": job.get("target") or "", "source": job.get("source") or "auto"}
                     for job in self._auto_queue]
            progress = [dict(item) for item in self._auto_progress]
            thread = self._auto_thread
        return {
            "enabled": bool(self._auto_run and self._enabled()),
            "running": bool(thread is not None and thread.is_alive()),
            "baseline_done": bool(self._auto_state.get("auto_ran", False)),
            "queue_len": len(queue),
            "queue": queue,
            "progress": progress,
            "seen_targets": len(self._auto_state.get("seen_targets") or []),
            "actions": list(self._auto_actions),
            "target_actions": list(self._auto_target_actions),
        }

    @property
    def state(self) -> dict:
        if not self._snapshot:
            with self._lock:
                self._refresh(self._shared)
        return self._snapshot

    # config helpers

    def _enabled(self) -> bool:
        return self._cfg.get("enabled", True) is not False

    def _clone_cfg(self) -> dict:
        keys = ("clone_dir", "clone_path", "clone_dirs", "clone_discovery", "python", "python_bin")
        return {key: self._cfg[key] for key in keys if key in self._cfg}

    def _run_dir(self, shared=None) -> Path:
        shared = shared if isinstance(shared, dict) else {}
        cap = shared.get("capture_engines")
        if isinstance(cap, dict) and str(cap.get("run_dir") or "").strip():
            return Path(str(cap["run_dir"])).expanduser()
        return Path(str(self._cfg.get("run_dir") or DEFAULT_RUN_DIR)).expanduser()

    def _out_dir(self, shared=None) -> Path:
        raw = str(self._cfg.get("out_dir") or "").strip()
        if raw:
            return Path(raw).expanduser()
        return self._run_dir(shared) / OUT_DIR_NAME

    def _state_dir(self, shared=None) -> Path:
        raw = str(self._cfg.get("state_dir") or "").strip()
        if raw:
            return Path(raw).expanduser()
        shared = shared if isinstance(shared, dict) else {}
        cap = shared.get("capture_engines")
        if isinstance(cap, dict) and str(cap.get("run_dir") or "").strip():
            run = Path(str(cap["run_dir"])).expanduser()
            if run.name == "captures":
                return run.parent
        env = os.environ.get("LOKI_STATE_DIR")
        if env:
            return Path(env).expanduser()
        xdg = os.environ.get("XDG_DATA_HOME")
        if xdg:
            return Path(xdg).expanduser() / "loki"
        return Path.home() / ".local" / "share" / "loki"

    def _vault_dir(self, shared=None) -> Path:
        raw = str(self._cfg.get("vault_dir") or "").strip()
        if raw:
            return Path(raw).expanduser()
        return self._state_dir(shared).joinpath(*VAULT_EVENTS_SUBDIR)

    def _outputs(self, out_dir: Path) -> list:
        """Newest files under <run_dir>/h4x (catalog, last output, action logs)."""
        found = []
        try:
            for path in out_dir.iterdir():
                if not path.is_file():
                    continue
                if path.name in (CATALOG_FILE, STAMP_FILE) or path.suffix == ".txt":
                    found.append(path)
        except OSError:
            return []
        def rank(path):
            if path.name == CATALOG_FILE:
                return (0, 0.0, path.name)
            if path.name == STAMP_FILE:
                return (1, 0.0, path.name)
            try:
                return (2, -path.stat().st_mtime, path.name)
            except OSError:
                return (3, 0.0, path.name)
        found.sort(key=rank)
        return found[:OUTPUTS_LIMIT]

    def _vault_sync(self, shared, out_dir: Path, snapshot: dict) -> None:
        """Mirror the h4x outputs into <state>/vault/events/h4x (best effort)."""
        if self._cfg.get("vault_events", True) is False:
            return
        outputs = list(snapshot.get("outputs") or [])
        action_file = ""
        last_action = snapshot.get("last_action") or {}
        if isinstance(last_action, dict):
            cand = str(last_action.get("output_file") or "")
            if cand:
                action_file = cand
        if not outputs and not action_file:
            return  # nothing produced yet: do not create the vault dir
        sig = (str(out_dir), tuple(outputs), action_file,
               str(snapshot.get("last_result") or ""))
        if sig == self._vault_sig:
            return
        vault = self._vault_dir(shared)
        try:
            vault.mkdir(parents=True, exist_ok=True)
            copied = []
            for name in outputs:
                src = Path(name)
                if src.name == CATALOG_FILE or src.name == STAMP_FILE or str(src) == action_file:
                    try:
                        shutil.copy2(src, vault / src.name)
                        copied.append(str(vault / src.name))
                    except OSError:
                        continue
            latest = {
                "updated": snapshot.get("updated"),
                "source": "h4x_tools",
                "run_dir": str(out_dir),
                "outputs": outputs,
                "copied": copied,
                "last_run": snapshot.get("last_run"),
                "last_result": snapshot.get("last_result") or "",
                "last_action": last_action or None,
                "available": bool(snapshot.get("available")),
                "version": snapshot.get("version") or "",
                "tools": snapshot.get("tools", 0),
            }
            tmp = vault / "latest.json.tmp"
            tmp.write_text(json.dumps(latest, indent=2, default=str), encoding="utf-8")
            os.replace(tmp, vault / "latest.json")
            self._vault_sig = sig
        except OSError:
            logger.debug("Could not mirror H4X-Tools outputs into %s", vault, exc_info=True)

    # snapshot

    def _refresh(self, shared_state=None, force=False):
        with self._lock:
            shared = shared_state if isinstance(shared_state, dict) else self._shared
            shared = shared if isinstance(shared, dict) else {}
            cfg = self._clone_cfg()
            info = capture.h4x_tools_clone_info(cfg) if capture is not None else {"found": False}
            found = bool(info.get("found"))
            available = bool(found and info.get("entry") and info.get("python"))
            deps = None
            if available and capture is not None:
                try:
                    deps = bool(capture.h4x_tools_deps_ok(info.get("python"), info.get("path")))
                except Exception:
                    deps = None
            out_dir = self._out_dir(shared)
            catalog = _read_json(out_dir / CATALOG_FILE)
            if not isinstance(catalog, dict):
                catalog = {}
            engine = _engine_state(shared, "h4x_tools")
            tools_list = []
            if capture is not None and found:
                try:
                    tools_list = capture.h4x_tools_catalog(info["path"])
                except Exception:
                    tools_list = []
            try:
                tools_n = int(catalog.get("count") or 0)
            except (TypeError, ValueError):
                tools_n = 0
            if not tools_n:
                tools_n = len(tools_list)
            version = ""
            if found:
                version = str(catalog.get("build") or info.get("version") or "26")
            last_action = self._last_action if isinstance(self._last_action, dict) else None
            last_result = ""
            stamps = []
            if last_action:
                last_result = str(last_action.get("message") or "")
                try:
                    stamps.append((float(last_action.get("ts") or 0.0), last_result))
                except (TypeError, ValueError):
                    pass
            if catalog:
                line = _catalog_line(catalog)
                try:
                    stamps.append((float(catalog.get("updated") or 0.0), line))
                except (TypeError, ValueError):
                    stamps.append((0.0, line))
            if stamps:
                stamps.sort(key=lambda item: item[0])
                last_result = stamps[-1][1] or last_result
            if not last_result:
                last_result = str(engine.get("last_result") or "")
            last_run = None
            for stamp in stamps:
                if stamp[0] > 0 and (last_run is None or stamp[0] > last_run):
                    last_run = stamp[0]
            path_name = ""
            if found and info.get("path"):
                path_name = Path(str(info["path"])).name
            enabled = self._enabled()
            outputs = self._outputs(out_dir)
            lines = self._tile_lines(found, available, deps, version, tools_n, path_name, last_result, last_action)
            if not enabled:
                tag = "OPT"
            elif available and deps is not False:
                tag = "RUN"
            else:
                tag = "FB"
            actions = [
                {"id": spec["id"], "label": spec["label"], "target": spec["target"],
                 "help": spec["help"], "enabled": bool(available)}
                for spec in ACTIONS
            ]
            snapshot = {
                "enabled": enabled,
                "available": available,
                "found": found,
                "path": str(info.get("path") or ""),
                "entry": str(info.get("entry_rel") or ("h4xtools.py" if found else "")),
                "version": version,
                "python": str(info.get("python") or ""),
                "venv": bool(info.get("venv")),
                "git": bool(info.get("git")),
                "launchable": bool(info.get("launchable")),
                "via": str(info.get("via") or "none"),
                "source": str(info.get("source") or "none") if found else "none",
                "deps": deps,
                "tools": int(tools_n),
                "tool_ids": list(info.get("tool_ids") or []),
                "last_run": last_run,
                "last_result": last_result,
                "lines": lines,
                "actions": actions,
                "action_names": list(_ACTION_IDS),
                "last_action": dict(last_action) if last_action else None,
                "running": self._running > 0,
                "out_dir": str(out_dir),
                "run_dir": str(out_dir),
                "outputs": [str(path) for path in outputs],
                "vault_dir": str(self._vault_dir(shared)),
                "catalog_file": str(out_dir / CATALOG_FILE),
                "catalog": {
                    "file": str(out_dir / CATALOG_FILE),
                    "count": tools_n,
                    "build": str(catalog.get("build") or ""),
                    "rc": catalog.get("rc"),
                    "updated": catalog.get("updated"),
                } if catalog else {},
                "summary": _short(
                    f"H4X-Tools {version or '?'} · {tools_n} tools · {last_result or 'ready'}", 120
                ),
                "state": tag,
                "tag": tag,
                "error": str(engine.get("last_error") or ""),
                "auto": self._auto_snapshot(),
                "updated": time.time(),
            }
            self._snapshot = snapshot
            self._last_refresh = time.monotonic()
            self._vault_sync(shared, out_dir, snapshot)
            self._publish()

    def _publish(self):
        shared = self._shared
        if isinstance(shared, dict):
            try:
                shared["h4x_tools"] = dict(self._snapshot)
                shared["h4x_tools_action"] = self._action_hook
            except Exception:
                logger.debug("Publishing h4x_tools state failed", exc_info=True)

    @staticmethod
    def _tile_lines(found, available, deps, version, tools_n, path_name, last_result, last_action):
        if not found:
            return ["no clone — git clone vil/H4X-Tools", "to /opt/loki/h4x-tools (or clone_dir)"]
        if not available:
            return [
                f"clone {path_name or 'found'} needs python3/.venv",
                "fix: bash tools/install_capture_engines.sh",
            ]
        head = " · ".join(part for part in (
            f"build {version}" if version else "",
            f"{tools_n} tools" if tools_n else "",
            path_name,
        ) if part)
        if deps is False:
            return [head or "clone found", "deps missing — pip install -r requirements.txt"]
        lines = [head or "clone found", _short(last_result or "ready · ip whois port wifi", 48)]
        if last_action:
            count = len(last_action.get("lines") or [])
            lines.append(_short(f"last {last_action.get('action')}: {count} lines · {last_action.get('source') or 'hook'}", 48))
        else:
            lines.append("actions: ip whois port wifi users")
        return lines

    # actions

    def action(self, name, payload=None, **kwargs):
        """Stable hook: shared_state["h4x_tools_action"](name, payload=None)."""
        if payload is None and "target" in kwargs:
            payload = kwargs.get("target")
        source = str(kwargs.get("source") or "hook")
        return self.run_action(name, payload=payload, source=source)

    def run_action(self, name, payload=None, source="hook"):
        started = time.time()
        display = normalize_action(name) or str(name)
        spec, args, error = build_action_args(name, payload)
        if error:
            result = {"ok": False, "action": display, "error": error, "message": error,
                      "ts": started, "duration": 0.0, "source": source, "lines": []}
            self._record_action(result)
            return result
        cfg = self._clone_cfg()
        info = capture.h4x_tools_clone_info(cfg) if capture is not None else {"found": False}
        if not (info.get("found") and info.get("entry") and info.get("python")):
            fix = capture.h4x_tools_clone_fix(info) if capture is not None else "install H4X-Tools"
            message = f"H4X-Tools not available — {fix}"
            result = {"ok": False, "action": spec["id"], "error": "unavailable", "message": message,
                      "ts": started, "duration": 0.0, "source": source, "lines": []}
            self._record_action(result)
            return result
        python = str(info["python"])
        entry = str(info["entry"])
        clone_dir = str(info["path"])
        argv = [python, entry, *args]
        timeout = max(self._action_timeout, float(spec.get("timeout") or 0.0))
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        with self._lock:
            self._running += 1
            self._publish()
        rc = -1
        output = ""
        try:
            proc = subprocess.run(
                argv, cwd=clone_dir, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, errors="replace", timeout=timeout, env=env,
            )
            rc = proc.returncode
            output = proc.stdout or ""
        except subprocess.TimeoutExpired as exc:
            rc = 124
            raw = exc.stdout or ""
            output = raw if isinstance(raw, str) else raw.decode("utf-8", "replace")
            output += f"\ntimed out after {timeout:.0f}s"
        except Exception as exc:
            rc = -1
            output = f"{type(exc).__name__}: {exc}"
        finally:
            with self._lock:
                self._running = max(0, self._running - 1)
        clean = _ANSI.sub("", output or "").replace("\r\n", "\n").replace("\r", "\n")
        lines = [line.rstrip() for line in clean.splitlines() if line.strip()]
        out_file = self._write_output(spec["id"], started, clean)
        duration = round(time.time() - started, 2)
        ok = rc == 0
        message = self._action_message(spec, ok, rc, lines, clean)
        result = {
            "ok": ok,
            "action": spec["id"],
            "label": spec["label"],
            "rc": rc,
            "args": args,
            "ts": started,
            "duration": duration,
            "source": source,
            "lines": lines[-8:],
            "line_count": len(lines),
            "output_file": out_file,
            "message": message,
        }
        self._record_action(result)
        return result

    @staticmethod
    def _action_message(spec, ok, rc, lines, clean):
        if not ok:
            tail = lines[-1] if lines else "no output"
            return _short(f"{spec['id']} failed (rc {rc}): {tail}", 120)
        if spec["id"] == "tools" and capture is not None:
            listed = capture.parse_h4x_tools_listing(clean)
            if listed:
                return f"tools: {len(listed)} listed"
        if spec["id"] == "tools":
            return f"tools: {len(lines)} lines"
        if lines:
            return _short(lines[-1], 120)
        return f"{spec['id']} ok"

    def _record_action(self, result):
        with self._lock:
            self._last_action = dict(result)
            self._last_result = str(result.get("message") or "")
            if isinstance(self._shared, dict) or self._snapshot:
                try:
                    self._refresh(self._shared, force=True)
                except Exception:
                    logger.debug("h4x_tools refresh after action failed", exc_info=True)

    def _write_output(self, action_id, started, text):
        out_dir = self._out_dir(self._shared)
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(started))
            path = out_dir / f"{action_id}-{stamp}.txt"
            path.write_text((text or "")[-65536:], encoding="utf-8")
            self._prune_outputs(out_dir)
            return str(path)
        except OSError:
            return ""

    def _prune_outputs(self, out_dir):
        try:
            files = sorted(out_dir.glob("*-*.txt"), key=lambda item: item.stat().st_mtime, reverse=True)
        except OSError:
            return
        for old in files[self._keep_outputs:]:
            try:
                old.unlink()
            except OSError:
                pass


Plugin = H4xToolsPlugin  # type: ignore[misc]

__all__ = [
    "ACTIONS",
    "ACTION_ALIASES",
    "H4xToolsPlugin",
    "Plugin",
    "action_names",
    "action_spec",
    "build_action_args",
    "normalize_action",
]
