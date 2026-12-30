"""Krawl honeypot monitor plugin for Loki.

Polls the Prometheus metrics endpoint of a local Krawl web honeypot
(Standalone mode, default http://127.0.0.1:5000) and, when new honeypot
triggers, attack detections, or captured credentials show up, asks the dragon
animation plugin to show a scared alert (big wide eyes and pacing) on the
3.5 inch screen.

Metric names come from Krawl docs/monitoring.md and were checked against a
live Krawl metrics scrape:

- krawl_honeypot_triggers_total (counter)
- krawl_honeypot_ips_total (counter)
- krawl_credentials_captured_total (counter)
- krawl_attack_detections_total{attack_type="..."} (counter, summed)
- krawl_clients_total{category="attacker"} (gauge)
- krawl_accesses_total (counter)

Configuration is read from [main.plugins.krawl_honeypot] in config.toml.
A [plugins.krawl_honeypot] table, when present, overrides matching keys.
Krawl being offline, slow, or not installed never crashes Loki.

The same poller also reads the attacker locations Krawl has already saved,
for the map on the screen and the web dashboard. Optional keys:
map_enabled (default true), map_on_screen (default true), map_limit
(default 40) and map_db_path (optional read-only SQLite fallback).
"""

from __future__ import annotations

import logging
import math
import re
import threading
import time
import urllib.error
import urllib.request

logger = logging.getLogger("loki.krawl")

try:
    from plugins.base import Plugin
except Exception:
    class Plugin:  # type: ignore[no-redef]
        def __init__(self, config=None):
            self.config = config


PLUGIN_NAME = "krawl_honeypot"

DEFAULTS = {
    "enabled": True,
    "url": "http://127.0.0.1:5000",
    "dashboard_secret_path": "",
    "poll_interval_seconds": 10.0,
    "timeout_seconds": 3.0,
    "cooldown_seconds": 30.0,
    "alert_seconds": 12.0,
    "map_enabled": True,
    "map_on_screen": True,
    "map_limit": 40,
    "map_db_path": "",
}

TRIGGER_METRICS = (
    "honeypot_triggers",
    "attack_detections",
    "credentials_captured",
)

_SAMPLE_RE = re.compile(
    r"^(?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)"
    r"(?:\{(?P<labels>.*)\})?"
    r"\s+(?P<value>[^\s]+)"
    r"(?:\s+[-+]?\d+)?\s*$"
)
_LABEL_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*"((?:[^"\\]|\\.)*)"')

_TRACKED = {
    "krawl_accesses_total": "accesses",
    "krawl_unique_ips_total": "unique_ips",
    "krawl_honeypot_triggers_total": "honeypot_triggers",
    "krawl_honeypot_ips_total": "honeypot_ips",
    "krawl_credentials_captured_total": "credentials_captured",
    "krawl_attack_detections_total": "attack_detections",
}


def _as_bool(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
        return default
    if value is None:
        return default
    return bool(value)


def _as_float(value, default: float, minimum: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number) or number < minimum:
        return default
    return number


def resolve_config(config) -> dict:
    """Merge defaults with [main.plugins.krawl_honeypot] and [plugins.krawl_honeypot]."""
    merged = dict(DEFAULTS)
    if not isinstance(config, dict):
        return merged

    sections = []
    main = config.get("main")
    if isinstance(main, dict) and isinstance(main.get("plugins"), dict):
        sections.append(main["plugins"].get(PLUGIN_NAME))
    plugins = config.get("plugins")
    if isinstance(plugins, dict):
        sections.append(plugins.get(PLUGIN_NAME))
    if not sections and (
        any(key in config for key in DEFAULTS if key != "enabled")
        or ("enabled" in config and "main" not in config)
    ):
        sections.append(config)

    for section in sections:
        if isinstance(section, dict):
            for key, value in section.items():
                if key in DEFAULTS:
                    merged[key] = value

    merged["enabled"] = _as_bool(merged.get("enabled"), True)
    merged["url"] = str(merged.get("url") or DEFAULTS["url"]).strip()
    merged["dashboard_secret_path"] = str(merged.get("dashboard_secret_path") or "").strip()
    merged["poll_interval_seconds"] = _as_float(merged.get("poll_interval_seconds"), 10.0, 1.0)
    merged["timeout_seconds"] = _as_float(merged.get("timeout_seconds"), 3.0, 0.2)
    merged["cooldown_seconds"] = _as_float(merged.get("cooldown_seconds"), 30.0, 0.0)
    merged["alert_seconds"] = _as_float(merged.get("alert_seconds"), 12.0, 1.0)
    merged["map_enabled"] = _as_bool(merged.get("map_enabled"), True)
    merged["map_on_screen"] = _as_bool(merged.get("map_on_screen"), True)
    merged["map_limit"] = int(min(100, _as_float(merged.get("map_limit"), 40, 5)))
    merged["map_db_path"] = str(merged.get("map_db_path") or "").strip()
    return merged


def build_metrics_url(url: str, dashboard_secret_path: str) -> str:
    """Return the Prometheus metrics URL under Krawl's secret dashboard path."""
    base = (url or DEFAULTS["url"]).strip().rstrip("/")
    if base.endswith("/metrics"):
        return base
    secret = (dashboard_secret_path or "").strip().strip("/")
    if secret and base.endswith("/" + secret):
        return base + "/metrics"
    if secret:
        return base + "/" + secret + "/metrics"
    return base + "/metrics"


def parse_labels(text: str) -> dict:
    return {match.group(1): match.group(2) for match in _LABEL_RE.finditer(text or "")}


def parse_prometheus(text: str) -> dict:
    """Parse Krawl Prometheus text into the counters and gauges Loki tracks.

    Labelled krawl_attack_detections_total series are summed. Missing metrics
    default to 0. Raises ValueError when the body has no Krawl metrics.
    """
    values = {
        "accesses": 0,
        "unique_ips": 0,
        "honeypot_triggers": 0,
        "honeypot_ips": 0,
        "credentials_captured": 0,
        "attack_detections": 0,
        "attackers": 0,
    }
    saw_krawl = False
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = _SAMPLE_RE.match(line)
        if not match:
            continue
        name = match.group("name")
        if not name.startswith("krawl_"):
            continue
        try:
            number = float(match.group("value"))
        except ValueError:
            continue
        if not math.isfinite(number):
            continue
        labels = parse_labels(match.group("labels") or "")
        saw_krawl = True
        if name in _TRACKED:
            values[_TRACKED[name]] += int(number)
        elif name == "krawl_clients_total" and labels.get("category") == "attacker":
            values["attackers"] = int(number)
    if not saw_krawl:
        raise ValueError("response did not contain Krawl metrics")
    return values


def fetch_metrics(url: str, timeout: float) -> str:
    request = urllib.request.Request(
        url,
        headers={"Accept": "text/plain", "User-Agent": "loki-krawl-honeypot"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        return response.read().decode(charset, errors="replace")


class KrawlHoneypotPlugin(Plugin):
    """Background poller that turns new Krawl trap hits into a scared dragon alert."""

    def __init__(self, config=None):
        super().__init__(config)
        self.settings = resolve_config(config)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._dragon = None
        self._ui = None
        self._last_chip = None
        self._chip_color = (255, 150, 140)
        self._baseline: dict | None = None
        self._last_alert_at: float | None = None
        self._alert_until = 0.0
        self._status = {
            "enabled": self.settings["enabled"],
            "online": False,
            "total_attacks": 0,
            "honeypot_triggers": 0,
            "credentials_captured": 0,
            "attackers": 0,
            "accesses": 0,
            "last_trigger": None,
            "last_error": None,
            "alert_active": False,
            "alert_message": "",
        }
        self._map = None
        if self.settings["enabled"] and self.settings["map_enabled"]:
            try:
                from dragon.attacker_feed import DEFAULT_DB_PATHS, AttackerMapFeed

                db_paths = DEFAULT_DB_PATHS
                if self.settings["map_db_path"]:
                    db_paths = (self.settings["map_db_path"],) + DEFAULT_DB_PATHS
                self._map = AttackerMapFeed(
                    self.metrics_url[: -len("/metrics")],
                    timeout=self.settings["timeout_seconds"],
                    limit=self.settings["map_limit"],
                    db_paths=db_paths,
                )
            except Exception:
                logger.exception("[Krawl] attacker map could not start")

    def bind_dragon(self, dragon) -> None:
        """Remember the dragon animation plugin that draws the scared alert."""
        self._dragon = dragon
        attach = getattr(dragon, "set_attacker_map", None)
        if self._map is not None and self.settings["map_on_screen"] and callable(attach):
            try:
                attach(self._map.snapshot)
            except Exception:
                logger.exception("[Krawl] could not attach the attacker map to the screen")

    def map_snapshot(self) -> dict:
        """Return the cached attacker locations for the web dashboard."""
        if self._map is None:
            return {"enabled": False, "online": False, "entries": [], "error": "", "version": 0}
        return self._map.snapshot()

    def refresh_map(self, now: float | None = None, force_recent: bool = False) -> dict:
        if self._map is None:
            return self.map_snapshot()
        return self._map.refresh(now=now, force_recent=force_recent)

    @property
    def metrics_url(self) -> str:
        return build_metrics_url(self.settings["url"], self.settings["dashboard_secret_path"])

    def on_start(self, loki) -> None:
        if not self.settings["enabled"]:
            logger.info("[Krawl] disabled in config; skipping start")
            return
        if not self.settings["dashboard_secret_path"] and not self.settings["url"].rstrip("/").endswith("/metrics"):
            logger.warning("[Krawl] dashboard_secret_path is empty; metrics URL is %s", self.metrics_url)
        self._ui = getattr(loki, "ui", None) if loki is not None else None
        self._update_chip()
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._poll_loop,
            daemon=True,
            name="krawl-honeypot",
        )
        self._thread.start()
        logger.info(
            "[Krawl] polling %s every %ss",
            self.metrics_url,
            self.settings["poll_interval_seconds"],
        )

    def on_tick(self, shared_state) -> None:
        if not isinstance(shared_state, dict):
            return
        snapshot = self.state
        shared_state["krawl"] = snapshot
        self._update_chip(snapshot)

    def _chip_text(self, snapshot: dict) -> str:
        if not snapshot.get("enabled", True):
            return ""
        if not snapshot.get("online"):
            return "KRAWL offline"
        hits = int(snapshot.get("honeypot_triggers", 0) or 0)
        creds = int(snapshot.get("credentials_captured", 0) or 0)
        return f"KRAWL online {hits} hits {creds} creds"

    def _update_chip(self, snapshot: dict | None = None) -> None:
        """Show Krawl online/offline state in the top-right plugin dock."""
        ui = self._ui
        if ui is None:
            return
        set_chip = getattr(ui, "set_chip", None)
        if not callable(set_chip):
            return
        text = self._chip_text(snapshot if isinstance(snapshot, dict) else self.state)
        if text == self._last_chip:
            return
        self._last_chip = text
        try:
            if text:
                set_chip("krawl_honeypot", text, color=self._chip_color)
            else:
                remove_chip = getattr(ui, "remove_chip", None)
                if callable(remove_chip):
                    remove_chip("krawl_honeypot")
        except Exception:
            logger.debug("[Krawl] chip update failed", exc_info=True)

    def on_stop(self) -> None:
        remove_chip = getattr(self._ui, "remove_chip", None) if self._ui is not None else None
        if callable(remove_chip):
            try:
                remove_chip("krawl_honeypot")
            except Exception:
                pass
        self._last_chip = None
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=2.0)
        logger.info("[Krawl] stopped")

    @property
    def state(self) -> dict:
        with self._lock:
            snapshot = dict(self._status)
            snapshot["alert_active"] = time.monotonic() < self._alert_until
            return snapshot

    def poll_once(self, now: float | None = None) -> dict:
        """Fetch and process one metrics sample. Never raises."""
        now = time.monotonic() if now is None else now
        try:
            body = fetch_metrics(self.metrics_url, self.settings["timeout_seconds"])
            sample = parse_prometheus(body)
        except Exception as exc:
            self._mark_offline(exc)
            return self.state
        return self.process_sample(sample, now=now)

    def process_sample(self, sample: dict, now: float | None = None) -> dict:
        """Update status from a parsed sample and maybe trigger the scared alert."""
        now = time.monotonic() if now is None else now
        alert = None
        with self._lock:
            self._status["online"] = True
            self._status["last_error"] = None
            self._status["total_attacks"] = int(sample.get("attack_detections", 0))
            self._status["honeypot_triggers"] = int(sample.get("honeypot_triggers", 0))
            self._status["credentials_captured"] = int(sample.get("credentials_captured", 0))
            self._status["attackers"] = int(sample.get("attackers", 0))
            self._status["accesses"] = int(sample.get("accesses", 0))

            if self._baseline is None:
                self._baseline = dict(sample)
            else:
                deltas = {}
                reset = False
                for key in TRIGGER_METRICS:
                    current = int(sample.get(key, 0))
                    previous = int(self._baseline.get(key, 0))
                    if current < previous:
                        reset = True
                    deltas[key] = max(0, current - previous)
                self._baseline = dict(sample)
                if not reset and any(deltas[key] > 0 for key in TRIGGER_METRICS):
                    self._status["last_trigger"] = time.time()
                    cooldown = self.settings["cooldown_seconds"]
                    if self._last_alert_at is None or (now - self._last_alert_at) >= cooldown:
                        self._last_alert_at = now
                        self._alert_until = time.monotonic() + self.settings["alert_seconds"]
                        alert = self._alert_message(deltas)
                        self._status["alert_message"] = alert
        if alert:
            self._react(alert)
        return self.state

    def _alert_message(self, deltas: dict) -> str:
        parts = []
        traps = deltas.get("honeypot_triggers", 0)
        attacks = deltas.get("attack_detections", 0)
        creds = deltas.get("credentials_captured", 0)
        if traps:
            parts.append("%d trap%s" % (traps, "s" if traps != 1 else ""))
        if attacks:
            parts.append("%d attack%s" % (attacks, "s" if attacks != 1 else ""))
        if creds:
            parts.append("%d login%s" % (creds, "s" if creds != 1 else ""))
        detail = ", ".join(parts) if parts else "activity"
        return "KRAWL ALERT: " + detail

    def _react(self, message: str) -> None:
        dragon = self._dragon
        shower = getattr(dragon, "show_scared_alert", None)
        if not callable(shower):
            logger.info("[Krawl] %s (dragon animation not available)", message)
            return
        try:
            shower(message, self.settings["alert_seconds"])
            logger.info("[Krawl] scared dragon alert: %s", message)
        except Exception:
            logger.exception("[Krawl] dragon alert failed")

    def _mark_offline(self, exc: Exception) -> None:
        message = str(exc) or exc.__class__.__name__
        if isinstance(exc, urllib.error.HTTPError):
            message = "HTTP %s" % exc.code
        elif isinstance(exc, urllib.error.URLError):
            message = str(exc.reason) if exc.reason else "unreachable"
        with self._lock:
            was_online = self._status["online"]
            self._status["online"] = False
            self._status["last_error"] = message[:200]
        if was_online:
            logger.warning("[Krawl] metrics unreachable: %s", message)
        else:
            logger.debug("[Krawl] metrics unreachable: %s", message)

    def _poll_loop(self) -> None:
        interval = self.settings["poll_interval_seconds"]
        while not self._stop.is_set():
            before = self.state
            try:
                self.poll_once()
            except Exception:
                logger.exception("[Krawl] poll failed")
            if self._map is not None and not self._stop.is_set():
                after = self.state
                busy = any(before.get(k) != after.get(k) for k in ("accesses", "honeypot_triggers", "total_attacks"))
                self.refresh_map(force_recent=busy and before.get("online", False))
            self._stop.wait(interval)


Plugin = KrawlHoneypotPlugin  # type: ignore[misc]
