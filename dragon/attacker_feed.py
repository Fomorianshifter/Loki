"""Read-only attacker locations from a local Krawl honeypot.

Krawl geolocates public IPs itself and stores the results. Loki reuses those
saved locations through Krawl's dashboard API, which works the same for the
native service and the Docker container. Krawl keeps its SQLite file private
to its own user (mode 600), so the database is only a fallback for setups
where Loki can read it.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import math
import os
import sqlite3
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger("loki.krawl.map")

DEFAULT_DB_PATHS = (
    "/opt/krawl/src/data/krawl.db",
    "/opt/krawl/data/krawl.db",
)
MAX_RESPONSE_BYTES = 512 * 1024
PULSE_SECONDS = 20.0
RECENT_REFRESH_SECONDS = 30.0
HOSTILE_CATEGORIES = {"attacker", "bad_crawler", "timed_out"}

_LOCAL_NETWORKS = tuple(ipaddress.ip_network(net) for net in (
    "0.0.0.0/8",
    "10.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "::1/128",
    "fc00::/7",
    "fe80::/10",
))


def clean_text(value, limit: int = 48) -> str:
    """Return a single-line, printable version of an untrusted string."""
    if value is None:
        return ""
    text = str(value)[: limit * 4]
    kept = []
    for char in text:
        if char.isspace():
            kept.append(" ")
        elif unicodedata.category(char)[0] != "C":
            kept.append(char)
    return " ".join("".join(kept).split())[:limit]


def screen_text(value: str) -> str:
    """Fold accents so the built-in bitmap font can draw city names."""
    folded = unicodedata.normalize("NFKD", value or "")
    ascii_text = "".join(c for c in folded if 32 <= ord(c) < 127).strip()
    return ascii_text


def parse_ip(value):
    try:
        address = ipaddress.ip_address(str(value).strip())
    except ValueError:
        return None
    if address.version == 6 and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address


def is_local_ip(address) -> bool:
    return any(address.version == net.version and address in net for net in _LOCAL_NETWORKS)


def _coordinate(value, bound: float):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or abs(number) > bound:
        return None
    return number


def parse_timestamp(value, naive_utc: bool = False):
    """Return epoch seconds for a Krawl timestamp.

    Krawl stores naive local times of the process that wrote them.
    """
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        if naive_utc and stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


def looks_like_utc(rows, now: float) -> bool:
    """A Docker Krawl usually logs in UTC, which reads as the future west of UTC."""
    for row in rows:
        if isinstance(row, dict):
            local = parse_timestamp(row.get("last_seen"))
            if local is not None and local > now + 120:
                utc = parse_timestamp(row.get("last_seen"), naive_utc=True)
                if utc is not None and utc <= now + 120:
                    return True
    return False


def location_label(entry: dict) -> str:
    if entry.get("local"):
        return "Local network"
    city = entry.get("city") or ""
    country = entry.get("country") or ""
    if city and country:
        return f"{city}, {country}"
    return city or country or "Unknown location"


def format_age(seconds) -> str:
    if seconds is None:
        return ""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "now" if seconds < 10 else f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def normalize_entry(row, naive_utc: bool = False, hostile: bool = False):
    """Turn one Krawl row into a bounded, sanitized map entry."""
    if not isinstance(row, dict):
        return None
    address = parse_ip(row.get("ip"))
    if address is None:
        return None
    local = is_local_ip(address)
    lat = _coordinate(row.get("latitude"), 90.0)
    lon = _coordinate(row.get("longitude"), 180.0)
    if local or lat is None or lon is None or (lat == 0.0 and lon == 0.0):
        lat = lon = None
    country = clean_text(row.get("country_code"), 2).upper()
    if not (len(country) == 2 and country.isascii() and country.isalpha()):
        country = ""
    try:
        requests = max(0, int(row.get("total_requests") or 0))
    except (TypeError, ValueError, OverflowError):
        requests = 0
    category = clean_text(row.get("category"), 24).lower()
    if hostile and category not in HOSTILE_CATEGORIES:
        category = "attacker"
    entry = {
        "ip": str(address),
        "city": "" if local else clean_text(row.get("city"), 40),
        "country": "" if local else country,
        "lat": lat,
        "lon": lon,
        "local": local,
        "requests": requests,
        "category": category or "unknown",
        "last_seen": parse_timestamp(row.get("last_seen"), naive_utc),
    }
    entry["label"] = location_label(entry)
    return entry


def fetch_json(url: str, timeout: float):
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "loki-krawl-honeypot"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("Krawl response too large")
    data = json.loads(body.decode("utf-8", errors="replace"))
    if not isinstance(data, dict):
        raise ValueError("unexpected Krawl response")
    if data.get("error"):
        raise ValueError("Krawl reported an error")
    return data


def read_database(path, limit: int) -> list[dict]:
    """Read recent ip_stats rows from Krawl's SQLite file without writing."""
    target = Path(path)
    if not target.is_file() or not os.access(target, os.R_OK):
        raise FileNotFoundError(str(target))
    uri = target.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=1.0)
    try:
        connection.execute("PRAGMA query_only = ON")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(ip_stats)")}
        wanted = ["ip", "total_requests", "last_seen", "country_code", "city", "latitude", "longitude", "category"]
        if not {"ip", "latitude", "longitude"} <= columns:
            raise ValueError("ip_stats table is missing location columns")
        select = ", ".join(name if name in columns else f"NULL AS {name}" for name in wanted)
        trigger = "has_triggered_honeypot" if "has_triggered_honeypot" in columns else "0"
        order = "last_seen DESC" if "last_seen" in columns else "rowid DESC"
        rows = connection.execute(
            f"SELECT {select}, {trigger} FROM ip_stats ORDER BY {order} LIMIT ?",
            (int(limit),),
        ).fetchall()
    finally:
        connection.close()
    result = []
    for row in rows:
        item = dict(zip(wanted, row[:-1]))
        item["has_triggered_honeypot"] = bool(row[-1])
        result.append(item)
    return result


def _describe_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in (401, 403):
            return "Krawl requires a login for locations"
        return f"Krawl returned HTTP {exc.code}"
    if isinstance(exc, urllib.error.URLError):
        return "Krawl is unreachable"
    if isinstance(exc, (TimeoutError, OSError)):
        return "Krawl is unreachable"
    return "Krawl locations are unavailable"


class AttackerMapFeed:
    """Holds the latest attacker locations shared by the screen and web UI."""

    def __init__(self, dashboard_url: str, timeout: float = 3.0, limit: int = 40, db_paths=None):
        self.dashboard_url = dashboard_url.rstrip("/")
        self.timeout = timeout
        self.limit = max(5, min(100, int(limit)))
        self.db_paths = tuple(DEFAULT_DB_PATHS if db_paths is None else db_paths)
        self._lock = threading.Lock()
        self._live: list[dict] = []
        self._recent: list[dict] = []
        self._recent_at = float("-inf")
        self._naive_utc = False
        self._seen: dict[str, tuple] | None = None
        self._pulses: dict[str, float] = {}
        self._snapshot = {
            "enabled": True,
            "online": False,
            "source": "",
            "error": "",
            "updated": None,
            "version": 0,
            "entries": [],
        }

    def snapshot(self, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        with self._lock:
            snap = dict(self._snapshot)
            pulses = dict(self._pulses)
        entries = []
        for entry in snap["entries"]:
            item = dict(entry)
            seen = item["last_seen"]
            item["age"] = None if seen is None else max(0, int(now - seen))
            started = pulses.get(item["ip"])
            item["pulse"] = None if started is None or now - started > PULSE_SECONDS else round(now - started, 2)
            entries.append(item)
        snap["entries"] = entries
        return snap

    def refresh(self, now: float | None = None, force_recent: bool = False) -> dict:
        """Fetch the latest locations. Never raises."""
        now = time.time() if now is None else now
        try:
            return self._refresh(now, force_recent)
        except Exception:
            logger.debug("[Krawl] map refresh failed", exc_info=True)
            self._fail("Krawl locations are unavailable")
            return self.snapshot(now)

    def _refresh(self, now: float, force_recent: bool) -> dict:
        base = self.dashboard_url
        live_error = None
        live = None
        try:
            data = fetch_json(f"{base}/api/live-attacks?limit={self.limit}", self.timeout)
            rows = data.get("attacks")
            if not isinstance(rows, list):
                raise ValueError("missing attacks list")
            rows = rows[: self.limit]
            self._naive_utc = self._naive_utc or looks_like_utc(rows, now)
            live = [e for e in (normalize_entry(r, self._naive_utc, hostile=True) for r in rows) if e]
        except Exception as exc:
            live_error = exc

        unreachable = isinstance(live_error, (urllib.error.URLError, TimeoutError, ConnectionError)) and not isinstance(
            live_error, urllib.error.HTTPError
        )
        recent = None
        recent_error = None
        due = force_recent or live is None or now - self._recent_at >= RECENT_REFRESH_SECONDS
        if due and not unreachable:
            try:
                data = fetch_json(
                    f"{base}/api/all-ips?page_size={self.limit}&sort_by=last_seen&sort_order=desc",
                    self.timeout,
                )
                rows = data.get("ips")
                if not isinstance(rows, list):
                    raise ValueError("missing ips list")
                recent = self._filter_recent(rows, now)
            except Exception as exc:
                recent_error = exc

        if live is None and recent is None:
            fallback = self._from_database(now)
            if fallback is not None:
                return self._store(fallback, "database", now)
            self._fail(_describe_error(live_error or recent_error))
            return self.snapshot(now)

        if live is not None:
            self._live = live
        if recent is not None:
            self._recent = recent
            self._recent_at = now
        return self._store(self._merge(self._live, self._recent), "api", now)

    def _filter_recent(self, rows, now: float) -> list[dict]:
        kept = []
        rows = rows[: self.limit]
        self._naive_utc = self._naive_utc or looks_like_utc(rows, now)
        for row in rows:
            if not isinstance(row, dict):
                continue
            triggered = bool(row.get("has_triggered_honeypot"))
            entry = normalize_entry(row, self._naive_utc, hostile=triggered)
            if entry is None:
                continue
            if entry["category"] in HOSTILE_CATEGORIES or (entry["local"] and entry["category"] == "unknown"):
                kept.append(entry)
        return kept

    def _from_database(self, now: float):
        for path in self.db_paths:
            try:
                rows = read_database(path, self.limit)
            except (OSError, sqlite3.Error, ValueError):
                continue
            return self._merge(self._filter_recent(rows, now), [])
        return None

    def _merge(self, primary, secondary) -> list[dict]:
        merged: dict[str, dict] = {}
        for entry in list(primary) + list(secondary):
            current = merged.get(entry["ip"])
            if current is None:
                merged[entry["ip"]] = entry
                continue
            newer = entry if (entry["last_seen"] or 0) > (current["last_seen"] or 0) else current
            older = current if newer is entry else entry
            combined = dict(newer)
            if combined["lat"] is None and older["lat"] is not None:
                for key in ("lat", "lon", "city", "country", "label"):
                    combined[key] = older[key]
            combined["requests"] = max(entry["requests"], current["requests"])
            merged[entry["ip"]] = combined
        ordered = sorted(merged.values(), key=lambda e: (-(e["last_seen"] or 0), e["ip"]))
        return ordered[: self.limit]

    def _store(self, entries: list[dict], source: str, now: float) -> dict:
        signatures = {e["ip"]: (e["last_seen"], e["requests"]) for e in entries}
        with self._lock:
            if self._seen is not None:
                for ip, signature in signatures.items():
                    if self._seen.get(ip) != signature:
                        self._pulses[ip] = now
            self._seen = signatures
            self._pulses = {
                ip: started for ip, started in self._pulses.items()
                if ip in signatures and now - started <= PULSE_SECONDS
            }
            previous = self._snapshot
            changed = entries != previous["entries"] or not previous["online"]
            self._snapshot = {
                "enabled": True,
                "online": True,
                "source": source,
                "error": "",
                "updated": now,
                "version": previous["version"] + (1 if changed else 0),
                "entries": entries,
            }
        return self.snapshot(now)

    def _fail(self, message: str) -> None:
        with self._lock:
            previous = self._snapshot
            if not previous["online"] and previous["error"] == message:
                return
            updated = dict(previous)
            updated.update(online=False, error=message, version=previous["version"] + 1)
            self._snapshot = updated
