"""loot_vault: file Loki's loot into one browsable vault tree.

Every tick the plugin reads what the other plugins publish in shared_state
(capture_engines, display-password, bettercap, flipper, krawl, h4x_tools,
gps, place), deduplicates everything by a stable id and writes a real
directory tree under one root (default ~/.local/share/loki/vault, XDG-aware):

    <root>/
      LOOT.md                       human report (Wi-Fi cracked, Usernames,
                                    Networks, GPS, Events, sources, timestamps)
      index.json                    {updated, counts, paths, tree}
      loot/captures/                *.pcap / *.pcapng / *.cap copies
      loot/potfiles/                *potfile* copies (bettercap, hashcat, mimikatz)
      creds/wifi/creds.jsonl        ssid, passwd, bssid, rssi, source, ts, ap_location
      creds/mimikatz/creds.jsonl    account, username, domain, password, source, ts
      creds/usernames/usernames.txt unique usernames, sorted
      networks/aps.jsonl            access points (+ a bettercap summary row)
      networks/clients.jsonl        stations
      networks/gps.jsonl            GPS fixes and place lookups
      events/krawl.jsonl            honeypot attackers and status
      events/flipper.jsonl          Flipper Zero events
      events/h4x.jsonl              H4X-Tools results

Published shared state:

* shared_state["loot_vault"] - JSON-safe snapshot {root, updated,
  counts{wifi, usernames, networks, gps, events}, last_added, report,
  index, error}.
* shared_state["loot_vault_add"](kind, item) - stable callable other
  plugins / the API call to push a record; see ADD_KINDS for the kinds.

Config ([plugins.loot_vault], every key optional - the plugin is ON):

    enabled        true                         # set false here to switch it off
    root           "~/.local/share/loki/vault"  # XDG-aware; LOKI_STATE_DIR wins
    sources        ["capture_engines", "display-password", "bettercap",
                    "flipper", "krawl", "h4x_tools", "gps", "place"]
    index          true                         # write index.json
    report         true                         # write LOOT.md
    max_index      50000                        # dedupe ids kept in memory
    keep_days      null                         # prune records older than N days
    scan_interval  1.0                          # seconds between run-dir scans
    link           false                        # symlink captures instead of copying
    max_report_rows 40                          # rows per section in LOOT.md

Everything is tolerant: a missing source or a corrupt line is skipped, the
jsonl files are append-only, index.json and LOOT.md are written atomically
(temp file + os.replace, so a failed replace keeps the previous file), the
plugin never touches the network and never raises out of a lifecycle hook.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import shutil
import tempfile
import threading
import time
from collections import OrderedDict, deque
from pathlib import Path

logger = logging.getLogger("loki.loot_vault")

try:
    from plugins.base import Plugin
except Exception:
    class Plugin:  # type: ignore[no-redef]
        """Fallback base class when plugins/base.py is not importable."""

        def __init__(self, config=None):
            self.config = config

        def on_start(self, loki):
            pass

        def on_tick(self, state):
            pass

        def on_stop(self):
            pass


PLUGIN_NAME = "loot_vault"

DEFAULT_SOURCES = (
    "capture_engines",
    "display-password",
    "bettercap",
    "flipper",
    "krawl",
    "h4x_tools",
    "gps",
    "place",
)
SOURCE_ALIASES = {
    "capture": "capture_engines",
    "capture_engines": "capture_engines",
    "capture-engines": "capture_engines",
    "engines": "capture_engines",
    "display-password": "display-password",
    "display_password": "display-password",
    "displaypassword": "display-password",
    "password": "display-password",
    "bettercap": "bettercap",
    "flipper": "flipper",
    "flipper_events": "flipper",
    "flipper-events": "flipper",
    "krawl": "krawl",
    "krawl_honeypot": "krawl",
    "krawl-honeypot": "krawl",
    "h4x": "h4x_tools",
    "h4x_tools": "h4x_tools",
    "h4x-tools": "h4x_tools",
    "h4xtools": "h4x_tools",
    "gps": "gps",
    "place": "place",
    "places": "place",
    "location": "place",
}

STORE_PATHS = {
    "wifi": "creds/wifi/creds.jsonl",
    "mimikatz": "creds/mimikatz/creds.jsonl",
    "aps": "networks/aps.jsonl",
    "clients": "networks/clients.jsonl",
    "gps": "networks/gps.jsonl",
    "krawl": "events/krawl.jsonl",
    "flipper": "events/flipper.jsonl",
    "h4x": "events/h4x.jsonl",
}
JSONL_STORES = (
    "wifi",
    "mimikatz",
    "aps",
    "clients",
    "gps",
    "krawl",
    "flipper",
    "h4x",
)
USERNAMES_FILE = "creds/usernames/usernames.txt"
CAPTURES_DIR = "loot/captures"
POTFILES_DIR = "loot/potfiles"
INDEX_FILE = "index.json"
REPORT_FILE = "LOOT.md"
DIRECTORIES = (
    "creds/wifi",
    "creds/mimikatz",
    "creds/usernames",
    "networks",
    "events",
    "loot/captures",
    "loot/potfiles",
)

# canonical add() kinds -> store name (see add()).  "usernames", "captures"
# and "potfiles" are handled specially; everything else lands in a jsonl store.
ADD_KINDS = {
    "wifi": "wifi",
    "wpa": "wifi",
    "wpa_sec": "wifi",
    "cred": "wifi",
    "credential": "wifi",
    "credentials": "wifi",
    "mimikatz": "mimikatz",
    "mimikatz_cred": "mimikatz",
    "windows_cred": "mimikatz",
    "ap": "aps",
    "aps": "aps",
    "access_point": "aps",
    "network": "aps",
    "client": "clients",
    "clients": "clients",
    "station": "clients",
    "gps": "gps",
    "fix": "gps",
    "location": "gps",
    "place": "gps",
    "places": "gps",
    "krawl": "krawl",
    "krawl_event": "krawl",
    "flipper": "flipper",
    "flipper_event": "flipper",
    "h4x": "h4x",
    "h4x_tools": "h4x",
    "h4x-tools": "h4x",
    "event": "h4x",
    "username": "usernames",
    "usernames": "usernames",
    "user": "usernames",
    "capture": "captures",
    "pcap": "captures",
    "potfile": "potfiles",
}

COUNT_KEYS = (
    "wifi",
    "mimikatz",
    "aps",
    "clients",
    "gps",
    "krawl",
    "flipper",
    "h4x",
    "captures",
    "potfiles",
)
RECORD_HISTORY = 200

_MAC_RE = re.compile(r"^(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}$")
_IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
_USERNAME_BAD = {"null", "(null)", "none", "unknown", "*", "-"}
_USERNAME_LINE_RE = re.compile(
    r"(?i)\b(?:username|user\s*name|user|login|handle|account)\s*[:=]\s*([^\s,;]+)"
)
_AT_TOKEN_RE = re.compile(r"\b([A-Za-z0-9._-]{1,40})@[A-Za-z0-9][A-Za-z0-9.:\-]*")
_COORD_TEXT_RE = re.compile(r"(-?\d{1,2}\.\d+)\s*[, ]\s*(-?\d{1,3}\.\d+)")


# ---------------------------------------------------------------------------
# Small helpers (pure, shared with tools/loot_vault.py)


def _as_bool(value, default):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off"):
            return False
        return default
    if value is None:
        return default
    return bool(value)


def _as_int(value, default=0, minimum=None, maximum=None):
    if isinstance(value, bool):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if minimum is not None and number < minimum:
        number = minimum
    if maximum is not None and number > maximum:
        number = maximum
    return number


def _as_float(value, default=None, minimum=None):
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(number):
        return default
    if minimum is not None and number < minimum:
        return default
    return number


def _coord(value, limit):
    number = _as_float(value, None)
    if number is None:
        return None
    if abs(number) > limit:
        return None
    return round(number, 6)


def _now(now=None):
    return time.time() if now is None else float(now)


def utc_stamp(ts):
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(float(ts)))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def default_vault_root(environ=None, home=None):
    """XDG-aware vault root: LOKI_VAULT_ROOT, LOKI_STATE_DIR, XDG_DATA_HOME, then ~/.local/share."""
    env = os.environ if environ is None else environ
    explicit = str(env.get("LOKI_VAULT_ROOT") or "").strip()
    if explicit:
        return Path(os.path.expanduser(explicit))
    state = str(env.get("LOKI_STATE_DIR") or "").strip()
    if state:
        return Path(os.path.expanduser(state)) / "vault"
    xdg = str(env.get("XDG_DATA_HOME") or "").strip()
    if xdg:
        base = Path(os.path.expanduser(xdg))
    else:
        base = Path(os.path.expanduser(home if home is not None else "~")) / ".local" / "share"
    return base / "loki" / "vault"


def stable_id(*parts):
    text = "|".join("" if part is None else str(part) for part in parts)
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:16]


def json_safe(value, _depth=0, _max_depth=6, _max_items=200, _seen=None):
    """Return a JSON-serialisable copy: NaN/inf -> None, sets -> lists, depth/size capped."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")[:500]
    if isinstance(value, Path):
        return str(value)
    if _depth >= _max_depth:
        return str(value)[:200]
    if _seen is None:
        _seen = set()
    marker = id(value)
    if marker in _seen:
        return None
    _seen.add(marker)
    try:
        if isinstance(value, dict):
            out = {}
            for count, (key, item) in enumerate(value.items()):
                if count >= _max_items:
                    break
                out[str(key)[:120]] = json_safe(item, _depth + 1, _max_depth, _max_items, _seen)
            return out
        if isinstance(value, (list, tuple, set, frozenset)):
            return [
                json_safe(item, _depth + 1, _max_depth, _max_items, _seen)
                for item in list(value)[:_max_items]
            ]
        return str(value)[:200]
    finally:
        _seen.discard(marker)


def potfile_kind(name):
    """Which engine wrote this potfile / crack source (bettercap, hashcat, mimikatz...)."""
    low = str(name or "").strip().lower().replace("\\", "/")
    base = low.rsplit("/", 1)[-1]
    if not base:
        return "capture"
    if "mimikatz" in base or "pypykatz" in base:
        return "mimikatz"
    if "bettercap" in base:
        return "bettercap"
    if "hashcat" in base:
        return "hashcat"
    if "wpa" in base and "sec" in base:
        return "wpa_sec"
    stem = base.split(".")[0]
    return stem or "capture"


def parse_potfile_line(line, source=""):
    """Parse one hashcat-22000 / wpa-sec / mimikatz potfile line into a dict."""
    line = (line or "").strip()
    if not line:
        return None
    if line.startswith("WPA*"):
        parts = line.split("*")
        ssid = ""
        passwd = ""
        if len(parts) > 5:
            try:
                ssid = bytes.fromhex(parts[5]).decode("utf-8", "replace")
            except ValueError:
                ssid = parts[5]
        if len(parts) > 6:
            passwd = parts[6]
            try:
                decoded = bytes.fromhex(passwd).decode("utf-8")
                if decoded and all(32 <= ord(ch) < 127 for ch in decoded):
                    passwd = decoded
            except (ValueError, UnicodeDecodeError):
                pass
        return {
            "ssid": ssid,
            "passwd": passwd,
            "key": ssid + "|" + passwd,
            "mac": parts[3] if len(parts) > 3 else "",
            "client": parts[4] if len(parts) > 4 else "",
            "source": source,
            "raw": line,
        }
    sep = ":" if ":" in line else ("*" if "*" in line else None)
    if sep is None:
        return None
    parts = [part.strip() for part in line.split(sep)]
    if len(parts) >= 4:
        return {
            "ssid": parts[-2],
            "passwd": parts[-1],
            "key": parts[-2] + "|" + parts[-1],
            "mac": parts[-4],
            "client": parts[-3],
            "source": source,
            "raw": line,
        }
    if len(parts) == 3:
        return {
            "ssid": parts[1],
            "passwd": parts[2],
            "key": parts[1] + "|" + parts[2],
            "mac": parts[0],
            "client": "",
            "source": source,
            "raw": line,
        }
    if len(parts) == 2:
        return {
            "ssid": parts[0],
            "passwd": parts[1],
            "key": parts[0] + "|" + parts[1],
            "mac": "",
            "client": "",
            "source": source,
            "raw": line,
        }
    return None


def clean_username(value):
    """Return a usable username (bare, no whitespace, not a MAC/IP) or ""."""
    text = str(value or "").strip().strip("\"'")
    if "\\" in text:
        text = text.rsplit("\\", 1)[-1].strip()
    if not text or len(text) > 64:
        return ""
    if any(ch.isspace() for ch in text):
        return ""
    if _MAC_RE.match(text) or _IPV4_RE.match(text):
        return ""
    if text.lower() in _USERNAME_BAD:
        return ""
    if not any(ch.isalnum() for ch in text):
        return ""
    return text


def extract_usernames(text):
    """Pull username-looking tokens out of free text (h4x results, ssh lines)."""
    found = []
    for line in str(text or "").splitlines():
        for match in _USERNAME_LINE_RE.finditer(line):
            found.append(match.group(1))
        for match in _AT_TOKEN_RE.finditer(line):
            found.append(match.group(1))
    cleaned = []
    for raw in found:
        name = clean_username(raw.strip(".,;:()[]{}<>\"'"))
        if name:
            cleaned.append(name)
    return cleaned


def read_jsonl(path):
    """Read a jsonl file tolerantly: corrupt lines are skipped."""
    records = []
    path = Path(path)
    try:
        if not path.is_file():
            return records
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict):
                    records.append(record)
    except OSError:
        return records
    return records


def count_records(path):
    """Number of non-empty records in a jsonl / text store (None for other files)."""
    path = Path(path)
    name = path.name.lower()
    if not (name.endswith(".jsonl") or name == "usernames.txt"):
        return None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return sum(1 for line in handle if line.strip())
    except OSError:
        return None


def build_tree(root):
    """Nested {name: subtree} view of the vault: dirs -> dict, files -> info."""
    def walk(directory, depth):
        node = {}
        if depth > 8:
            return node
        try:
            entries = sorted(
                directory.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())
            )
        except OSError:
            return node
        for entry in entries:
            name = entry.name
            if name.startswith(".") or ".tmp-" in name or name.endswith(".tmp"):
                continue
            try:
                if entry.is_dir():
                    node[name] = walk(entry, depth + 1)
                elif entry.is_file():
                    info = {"bytes": entry.stat().st_size}
                    records = count_records(entry)
                    if records is not None:
                        info["records"] = records
                    node[name] = info
            except OSError:
                continue
        return node

    return walk(Path(root), 0)


def vault_counts_from_files(root):
    """Counts read straight from the tree (used by the CLI without a plugin)."""
    root = Path(root)
    counts = {key: 0 for key in COUNT_KEYS}
    for store in JSONL_STORES:
        path = root / STORE_PATHS[store]
        try:
            if not path.is_file():
                continue
            seen = set()
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(record, dict):
                        continue
                    rid = record.get("id")
                    if rid is None:
                        rid = line
                    if rid in seen:
                        continue
                    seen.add(rid)
            counts[store] = len(seen)
        except OSError:
            continue
    usernames = root / USERNAMES_FILE
    try:
        if usernames.is_file():
            counts["usernames"] = len(
                {line.strip() for line in usernames.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()}
            )
    except OSError:
        pass
    for key, rel in (("captures", CAPTURES_DIR), ("potfiles", POTFILES_DIR)):
        try:
            counts[key] = sum(1 for p in (root / rel).iterdir() if p.is_file())
        except OSError:
            counts[key] = 0
    return counts


def shape_counts(raw):
    """Add the published roll-ups to a raw store counter dict."""
    counts = dict(raw)
    networks = int(counts.get("aps", 0)) + int(counts.get("clients", 0))
    events = int(counts.get("krawl", 0)) + int(counts.get("flipper", 0)) + int(counts.get("h4x", 0))
    usernames = int(counts.get("usernames", 0))
    wifi = int(counts.get("wifi", 0))
    mimikatz = int(counts.get("mimikatz", 0))
    gps = int(counts.get("gps", 0))
    return {
        "wifi": wifi,
        "usernames": usernames,
        "networks": networks,
        "gps": gps,
        "events": events,
        "mimikatz": mimikatz,
        "aps": int(counts.get("aps", 0)),
        "clients": int(counts.get("clients", 0)),
        "krawl": int(counts.get("krawl", 0)),
        "flipper": int(counts.get("flipper", 0)),
        "h4x": int(counts.get("h4x", 0)),
        "captures": int(counts.get("captures", 0)),
        "potfiles": int(counts.get("potfiles", 0)),
        "total": wifi + mimikatz + usernames + networks + gps + events,
    }


def live_counts(root):
    return shape_counts(vault_counts_from_files(root))


def render_report(records, counts, root, updated=None, max_rows=40):
    """Build the LOOT.md text from {store: [records]} and the shaped counts."""
    root_text = str(root)
    stamp = utc_stamp(updated) if updated else utc_stamp(time.time())
    lines = [
        "# Loki loot vault",
        "",
        "- **Root:** " + chr(96) + root_text + chr(96),
        "- **Updated:** " + (stamp or "-"),
        "- **Counts:** %d Wi-Fi · %d mimikatz · %d usernames · %d networks · %d GPS · %d events"
        % (
            counts.get("wifi", 0),
            counts.get("mimikatz", 0),
            counts.get("usernames", 0),
            counts.get("networks", 0),
            counts.get("gps", 0),
            counts.get("events", 0),
        ),
        "",
    ]

    def cell(value, limit=120):
        text = "" if value is None else str(value)
        text = " ".join(text.replace("|", "\\|").split())
        if len(text) > limit:
            text = text[: limit - 1] + "…"
        return text

    def table(headers, rows):
        out = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
        for row in rows:
            out.append("| " + " | ".join(cell(value) for value in row) + " |")
        return out

    wifi = list(reversed(records.get("wifi") or []))
    lines.append("## Wi-Fi cracked (%d)" % counts.get("wifi", 0))
    lines.append("")
    if wifi:
        rows = []
        for rec in wifi[:max_rows]:
            loc = rec.get("ap_location")
            loc_text = ""
            if isinstance(loc, dict):
                loc_text = ", ".join(
                    str(bit) for bit in (loc.get("label"), loc.get("city"), loc.get("country")) if bit
                )
                if not loc_text and loc.get("lat") is not None and loc.get("lon") is not None:
                    loc_text = "%s, %s" % (loc.get("lat"), loc.get("lon"))
            rows.append(
                (
                    rec.get("ssid", ""),
                    rec.get("passwd", ""),
                    rec.get("bssid", ""),
                    rec.get("rssi", ""),
                    rec.get("source", ""),
                    utc_stamp(rec.get("ts")),
                    loc_text,
                )
            )
        lines.extend(table(("SSID", "Password", "BSSID", "RSSI", "Source", "When", "Location"), rows))
        if len(wifi) > max_rows:
            lines.append("")
            lines.append("_+%d older record(s) in %s_" % (len(wifi) - max_rows, STORE_PATHS["wifi"]))
    else:
        lines.append("_No Wi-Fi credentials yet._")
    lines.append("")

    mk = list(reversed(records.get("mimikatz") or []))
    lines.append("## Mimikatz credentials (%d)" % counts.get("mimikatz", 0))
    lines.append("")
    if mk:
        rows = [
            (
                rec.get("account", ""),
                rec.get("password", ""),
                rec.get("source", ""),
                utc_stamp(rec.get("ts")),
            )
            for rec in mk[:max_rows]
        ]
        lines.extend(table(("Account", "Secret", "Source", "When"), rows))
        if len(mk) > max_rows:
            lines.append("")
            lines.append("_+%d older record(s) in %s_" % (len(mk) - max_rows, STORE_PATHS["mimikatz"]))
    else:
        lines.append("_No mimikatz credentials yet._")
    lines.append("")

    usernames = sorted(records.get("_usernames") or [], key=lambda s: (s.lower(), s))
    lines.append("## Usernames (%d)" % counts.get("usernames", 0))
    lines.append("")
    if usernames:
        lines.append(chr(96) * 3)
        lines.extend(usernames[:200])
        if len(usernames) > 200:
            lines.append("... +%d more" % (len(usernames) - 200))
        lines.append(chr(96) * 3)
    else:
        lines.append("_No usernames yet._")
    lines.append("")

    aps = list(reversed(records.get("aps") or []))
    clients = list(reversed(records.get("clients") or []))
    lines.append("## Networks (%d)" % counts.get("networks", 0))
    lines.append("")
    if aps or clients:
        rows = []
        for rec in (aps + clients)[:max_rows]:
            if rec.get("kind") == "summary":
                rows.append(
                    (
                        "summary",
                        "%s APs · %s clients" % (rec.get("ap_count", 0), rec.get("client_count", 0)),
                        "",
                        "",
                        "",
                        rec.get("source", ""),
                        utc_stamp(rec.get("ts")),
                    )
                )
                continue
            is_client = "mac" in rec or "hostname" in rec
            rows.append(
                (
                    "client" if is_client else "ap",
                    "%s %s" % (rec.get("ssid") or "", rec.get("hostname") or ""),
                    rec.get("bssid") or rec.get("mac", ""),
                    rec.get("channel", ""),
                    rec.get("rssi", ""),
                    rec.get("source", ""),
                    utc_stamp(rec.get("ts")),
                )
            )
        lines.extend(table(("Kind", "SSID / Host", "BSSID / MAC", "Ch", "RSSI", "Source", "When"), rows))
        if len(aps) + len(clients) > max_rows:
            lines.append("")
            lines.append(
                "_+%d older record(s) in %s and %s_"
                % (len(aps) + len(clients) - max_rows, STORE_PATHS["aps"], STORE_PATHS["clients"])
            )
    else:
        lines.append("_No networks yet._")
    lines.append("")

    gps = list(reversed(records.get("gps") or []))
    lines.append("## GPS (%d)" % counts.get("gps", 0))
    lines.append("")
    if gps:
        rows = []
        for rec in gps[:max_rows]:
            where = rec.get("ssid") or rec.get("label") or rec.get("address") or ""
            if rec.get("city") or rec.get("country"):
                where = (where + " " if where else "") + ", ".join(
                    str(bit) for bit in (rec.get("city"), rec.get("country")) if bit
                )
            rows.append(
                (
                    rec.get("lat", ""),
                    rec.get("lon", ""),
                    where,
                    rec.get("source", ""),
                    rec.get("kind", ""),
                    utc_stamp(rec.get("ts")),
                )
            )
        lines.extend(table(("Lat", "Lon", "Where", "Source", "Kind", "When"), rows))
        if len(gps) > max_rows:
            lines.append("")
            lines.append("_+%d older record(s) in %s_" % (len(gps) - max_rows, STORE_PATHS["gps"]))
    else:
        lines.append("_No GPS fixes yet._")
    lines.append("")

    events = []
    for store in ("krawl", "flipper", "h4x"):
        for rec in records.get(store) or []:
            events.append((store, rec))
    events.sort(key=lambda pair: _as_float(pair[1].get("ts"), 0.0) or 0.0, reverse=True)
    lines.append("## Events (%d)" % counts.get("events", 0))
    lines.append("")
    if events:
        rows = []
        for store, rec in events[:max_rows]:
            what = ""
            if store == "krawl":
                if rec.get("kind") == "attacker":
                    what = "%s %s %s %s req" % (
                        rec.get("ip", ""),
                        rec.get("city", ""),
                        rec.get("country", ""),
                        rec.get("requests", 0),
                    )
                else:
                    what = "hits %s · creds %s · attacks %s" % (
                        rec.get("honeypot_triggers", 0),
                        rec.get("credentials_captured", 0),
                        rec.get("attack_detections", 0),
                    )
            elif store == "flipper":
                what = "%s %s" % (rec.get("kind", ""), rec.get("name", ""))
            else:
                what = "%s %s" % (rec.get("tool", ""), rec.get("label", ""))
            rows.append((utc_stamp(rec.get("ts")), store, rec.get("kind", ""), what.strip()))
        lines.extend(table(("When", "Source", "Kind", "What"), rows))
        if len(events) > max_rows:
            lines.append("")
            lines.append("_+%d older event(s) in events/_" % (len(events) - max_rows))
    else:
        lines.append("_No events yet._")
    lines.append("")

    lines.extend(
        [
            "## Where each came from",
            "",
            "| Folder | Filled by | What lands there |",
            "| --- | --- | --- |",
            "| " + STORE_PATHS["wifi"] + " | capture_engines cracks + potfiles, display-password, h4x_tools | SSID, password, BSSID, RSSI, source, ts, ap_location |",
            "| " + STORE_PATHS["mimikatz"] + " | mimikatz.potfile (capture_engines / run-dir scan) | Windows account, domain, username, password |",
            "| " + USERNAMES_FILE + " | cracks, mimikatz, h4x results, ssh lines | unique usernames, sorted |",
            "| " + STORE_PATHS["aps"] + " | bettercap / capture summary | access points or a summary row |",
            "| " + STORE_PATHS["clients"] + " | bettercap | stations (MAC, hostname, IP, SSID) |",
            "| " + STORE_PATHS["gps"] + " | shared_state gps / place, h4x place results | lat, lon, ssid, city, country |",
            "| " + STORE_PATHS["krawl"] + " | krawl_map entries + krawl status | honeypot attackers and hit/cred counters |",
            "| " + STORE_PATHS["flipper"] + " | flipper_events + flipper.last_event | Sub-GHz / NFC / IR / RFID events |",
            "| " + STORE_PATHS["h4x"] + " | h4x_tools results | tool, label, data (JSON-safe) |",
            "| " + CAPTURES_DIR + "/ | run_dir/handshakes *.pcap *.pcapng *.cap | copies (or symlinks with link = true) |",
            "| " + POTFILES_DIR + "/ | run_dir *potfile* | copies of bettercap / hashcat / mimikatz potfiles |",
            "| " + INDEX_FILE + " | loot_vault | updated, counts, paths, tree |",
            "",
            "## Timestamps",
            "",
            "- Every jsonl record carries " + chr(96) + "ts" + chr(96) + " (epoch seconds, UTC); tables show UTC.",
            "- LOOT.md and index.json are rewritten atomically when new loot arrives; the jsonl files are append-only.",
            "- Dedupe is by " + chr(96) + "id" + chr(96) + ": the same crack, AP, event or fix is never stored twice.",
            "",
        ]
    )
    return "\n".join(lines)


class LootVault(Plugin):
    """Collects Loki's loot into a deduplicated, browsable vault tree."""

    def __init__(self, config=None):
        super().__init__(config)
        cfg = config if isinstance(config, dict) else {}
        self.options = dict(cfg)
        self.enabled = _as_bool(cfg.get("enabled", True), True)
        raw_root = str(cfg.get("root") or "").strip()
        self.root = Path(os.path.expanduser(raw_root)) if raw_root else default_vault_root()
        self.sources = self._parse_sources(cfg.get("sources"))
        self.write_index_enabled = _as_bool(cfg.get("index", True), True)
        self.write_report_enabled = _as_bool(cfg.get("report", True), True)
        self.max_index = _as_int(cfg.get("max_index", 50000), 50000, minimum=1)
        keep = cfg.get("keep_days", None)
        keep_days = _as_float(keep, None, minimum=0.0001) if keep not in (None, "") else None
        self.keep_days = keep_days
        scan_interval = _as_float(cfg.get("scan_interval", 1.0), 1.0, minimum=0.0)
        self.scan_interval = 1.0 if scan_interval is None else scan_interval
        self.link = _as_bool(cfg.get("link", False), False)
        self.max_report_rows = _as_int(cfg.get("max_report_rows", 40), 40, minimum=1, maximum=500)
        self.last_added_limit = _as_int(cfg.get("last_added_limit", 12), 12, minimum=1, maximum=100)
        prune_interval = _as_float(cfg.get("prune_interval", 3600.0), 3600.0, minimum=0.0)
        self.prune_interval = 3600.0 if prune_interval is None else prune_interval

        self._lock = threading.RLock()
        self._shared_state = None
        self._started = False
        self._error = ""
        self._updated = 0.0
        self._dirty = False
        self._usernames_dirty = False
        self._usernames = set()
        self._seen = OrderedDict()
        self._counts = {key: 0 for key in COUNT_KEYS}
        self._records = {store: deque(maxlen=RECORD_HISTORY) for store in JSONL_STORES}
        self._last_added = []
        self._last_net_summary = {}
        self._last_krawl_sig = None
        self._last_scan_mono = float("-inf")
        self._last_prune = float("-inf")
        self._add_callback = self.add

    # ------------------------------------------------------------------
    # Config / paths

    @staticmethod
    def _parse_sources(value):
        if value is None:
            tokens = list(DEFAULT_SOURCES)
        elif isinstance(value, str):
            tokens = [part for part in re.split(r"[,\s]+", value) if part]
        elif isinstance(value, (list, tuple, set)):
            tokens = [str(part) for part in value if str(part).strip()]
        else:
            tokens = list(DEFAULT_SOURCES)
        chosen = set()
        for token in tokens:
            canonical = SOURCE_ALIASES.get(str(token).strip().lower())
            if canonical:
                chosen.add(canonical)
        return chosen

    def _source_on(self, name):
        return name in self.sources

    def path(self, rel):
        return self.root / rel

    def store_path(self, store):
        return self.root / STORE_PATHS[store]

    def _set_error(self, message):
        self._error = str(message)[:300]

    # ------------------------------------------------------------------
    # Lifecycle

    def on_start(self, loki=None):
        if not self.enabled:
            logger.info("[LootVault] disabled in config")
            return
        if loki is not None:
            self._shared_state = getattr(loki, "shared_state", None)
        try:
            with self._lock:
                self.ensure_tree()
                self.reload()
                self._flush()
                root = self._shared_state
                if isinstance(root, dict):
                    root["loot_vault"] = self.snapshot()
                    root["loot_vault_add"] = self._add_callback
                self._started = True
                logger.info(
                    "[LootVault] ready at %s (wifi=%d usernames=%d events=%d)",
                    self.root,
                    self._counts.get("wifi", 0),
                    len(self._usernames),
                    self._counts.get("krawl", 0) + self._counts.get("flipper", 0) + self._counts.get("h4x", 0),
                )
        except Exception as exc:
            self._set_error("start failed: %s" % (exc,))
            logger.debug("[LootVault] start failed", exc_info=True)

    def on_tick(self, shared_state=None):
        if not self.enabled:
            return
        frame = shared_state if isinstance(shared_state, dict) else None
        try:
            self.collect(frame)
            with self._lock:
                if self._dirty:
                    self._flush()
                snap = self.snapshot()
                if frame is not None:
                    frame["loot_vault"] = snap
                    frame["loot_vault_add"] = self._add_callback
                root = self._shared_state
                if isinstance(root, dict) and root is not frame:
                    root["loot_vault"] = snap
                    root["loot_vault_add"] = self._add_callback
        except Exception as exc:
            self._set_error("tick failed: %s" % (exc,))
            logger.debug("[LootVault] tick failed", exc_info=True)

    def on_stop(self):
        if not self.enabled:
            return
        try:
            with self._lock:
                if self._dirty:
                    self._flush()
                self._started = False
        except Exception:
            logger.debug("[LootVault] stop failed", exc_info=True)

    @property
    def state(self):
        return self.snapshot()

    # ------------------------------------------------------------------
    # Tree / reload

    def ensure_tree(self):
        for rel in DIRECTORIES:
            try:
                (self.root / rel).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                self._set_error("mkdir %s failed: %s" % (rel, exc))
        for store in JSONL_STORES:
            path = self.store_path(store)
            if not path.exists():
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.touch()
                except OSError:
                    pass
        users = self.path(USERNAMES_FILE)
        if not users.exists():
            try:
                users.parent.mkdir(parents=True, exist_ok=True)
                users.touch()
            except OSError:
                pass

    def reload(self):
        """Rebuild seen ids, counts, usernames and report history from disk."""
        with self._lock:
            self._seen = OrderedDict()
            self._usernames = set()
            self._usernames_dirty = False
            self._counts = {key: 0 for key in COUNT_KEYS}
            self._records = {store: deque(maxlen=RECORD_HISTORY) for store in JSONL_STORES}
            self._last_added = []
            self._last_net_summary = {}
            self._last_krawl_sig = None
            for store in JSONL_STORES:
                path = self.store_path(store)
                seen_store = set()
                try:
                    if not path.is_file():
                        continue
                    with open(path, "r", encoding="utf-8", errors="replace") as handle:
                        for line in handle:
                            line = line.strip()
                            if not line:
                                continue
                            try:
                                record = json.loads(line)
                            except ValueError:
                                continue
                            if not isinstance(record, dict):
                                continue
                            rid = str(record.get("id") or "")
                            if not rid or rid in seen_store:
                                continue
                            seen_store.add(rid)
                            self._records[store].append(record)
                            self._note_seen(rid, record)
                    self._counts[store] = len(seen_store)
                except OSError:
                    continue
            users = self.path(USERNAMES_FILE)
            try:
                if users.is_file():
                    for line in users.read_text(encoding="utf-8", errors="replace").splitlines():
                        name = clean_username(line)
                        if name:
                            self._usernames.add(name)
            except OSError:
                pass
            self._counts["captures"] = self._count_dir(CAPTURES_DIR)
            self._counts["potfiles"] = self._count_dir(POTFILES_DIR)
            try:
                index_path = self.path(INDEX_FILE)
                self._updated = index_path.stat().st_mtime if index_path.is_file() else 0.0
            except OSError:
                self._updated = 0.0

    def _count_dir(self, rel):
        try:
            return sum(1 for entry in (self.root / rel).iterdir() if entry.is_file())
        except OSError:
            return 0

    def _note_seen(self, rid, record=None):
        self._seen[rid] = _as_float((record or {}).get("ts"), 0.0) or 0.0
        while len(self._seen) > self.max_index:
            self._seen.popitem(last=False)

    # ------------------------------------------------------------------
    # Writes

    def _write_atomic(self, path, text, what="file"):
        tmp = None
        try:
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
            tmp = None
            return True
        except Exception as exc:
            self._set_error("%s write failed: %s" % (what, exc))
            return False
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def counts(self):
        raw = dict(self._counts)
        raw["usernames"] = len(self._usernames)
        return shape_counts(raw)

    def needs_flush(self):
        return bool(self._dirty or self._usernames_dirty)

    def flush(self, now=None):
        """Write usernames.txt, index.json and LOOT.md (atomic). Returns ok."""
        with self._lock:
            return self._flush(now)

    def _flush(self, now=None):
        ts = _now(now)
        self._updated = ts
        ok = True
        if self._usernames_dirty:
            names = sorted(self._usernames, key=lambda s: (s.lower(), s))
            text = "\n".join(names)
            text = text + "\n" if text else ""
            if self._write_atomic(self.path(USERNAMES_FILE), text, what="usernames"):
                self._usernames_dirty = False
            else:
                ok = False
        if self.write_index_enabled and not self.write_index():
            ok = False
        if self.write_report_enabled and not self.write_report():
            ok = False
        if ok:
            self._dirty = False
        return ok

    def build_index_payload(self):
        with self._lock:
            return {
                "updated": self._updated,
                "root": str(self.root),
                "counts": self.counts(),
                "paths": {
                    "root": str(self.root),
                    "index": INDEX_FILE,
                    "report": REPORT_FILE,
                    "wifi": STORE_PATHS["wifi"],
                    "mimikatz": STORE_PATHS["mimikatz"],
                    "usernames": USERNAMES_FILE,
                    "aps": STORE_PATHS["aps"],
                    "clients": STORE_PATHS["clients"],
                    "gps": STORE_PATHS["gps"],
                    "krawl": STORE_PATHS["krawl"],
                    "flipper": STORE_PATHS["flipper"],
                    "h4x": STORE_PATHS["h4x"],
                    "captures": CAPTURES_DIR + "/",
                    "potfiles": POTFILES_DIR + "/",
                },
                "tree": build_tree(self.root),
                "sources": sorted(self.sources),
            }

    def write_index(self):
        try:
            payload = self.build_index_payload()
            text = json.dumps(payload, indent=2, sort_keys=True, default=str) + "\n"
            return self._write_atomic(self.path(INDEX_FILE), text, what="index")
        except Exception as exc:
            self._set_error("index build failed: %s" % (exc,))
            return False

    def build_report_text(self):
        with self._lock:
            records = {store: list(self._records.get(store) or []) for store in JSONL_STORES}
            records["_usernames"] = list(self._usernames)
            return render_report(
                records,
                self.counts(),
                self.root,
                updated=self._updated or time.time(),
                max_rows=self.max_report_rows,
            )

    def write_report(self):
        try:
            text = self.build_report_text()
            return self._write_atomic(self.path(REPORT_FILE), text, what="report")
        except Exception as exc:
            self._set_error("report build failed: %s" % (exc,))
            return False

    # ------------------------------------------------------------------
    # Snapshot

    def snapshot(self):
        with self._lock:
            counts = self.counts()
            return {
                "enabled": bool(self.enabled),
                "root": str(self.root),
                "updated": round(float(self._updated), 3),
                "counts": counts,
                "line": "%d wifi · %d users · %d events · %d caps" % (
                    counts.get("wifi", 0),
                    counts.get("usernames", 0),
                    counts.get("events", 0),
                    counts.get("captures", 0),
                ),
                "last_added": [dict(item) for item in self._last_added],
                "report": str(self.path(REPORT_FILE)),
                "index": str(self.path(INDEX_FILE)),
                "error": self._error,
                "sources": sorted(self.sources),
                "started": bool(self._started),
            }

    # ------------------------------------------------------------------
    # Collection

    def collect(self, shared_state=None, now=None, force=False):
        """Read every enabled source from *shared_state*; return records added."""
        if not self.enabled:
            return 0
        added = 0
        with self._lock:
            ts = _now(now)
            frame = shared_state if isinstance(shared_state, dict) else {}
            try:
                if self._source_on("place"):
                    added += self._collect_place(frame, ts)
                if self._source_on("gps"):
                    added += self._collect_gps(frame, ts)
                if self._source_on("capture_engines"):
                    added += self._collect_capture_engines(frame, ts, force=force)
                if self._source_on("display-password"):
                    added += self._collect_display_password(frame, ts)
                if self._source_on("bettercap") or self._source_on("capture_engines"):
                    added += self._collect_networks(frame, ts)
                if self._source_on("flipper"):
                    added += self._collect_flipper(frame, ts)
                if self._source_on("krawl"):
                    added += self._collect_krawl(frame, ts)
                if self._source_on("h4x_tools"):
                    added += self._collect_h4x(frame, ts)
                if self.keep_days and (force or ts - self._last_prune >= self.prune_interval):
                    self._last_prune = ts
                    self.prune(self.keep_days, now=ts)
            except Exception as exc:
                self._set_error("collect failed: %s" % (exc,))
                logger.debug("[LootVault] collect failed", exc_info=True)
        return added

    def _block(self, frame, *names):
        for source in (frame, self._shared_state):
            if isinstance(source, dict):
                for name in names:
                    value = source.get(name)
                    if isinstance(value, (dict, list)) and value:
                        return value
        return None

    # -- record stores -------------------------------------------------

    def _append_jsonl(self, store, record):
        path = self.store_path(store)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(json_safe(record), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            with open(path, "a", encoding="utf-8", newline="\n") as handle:
                handle.write(line + "\n")
            return True
        except Exception as exc:
            self._set_error("append %s failed: %s" % (STORE_PATHS.get(store, store), exc))
            return False

    def _add_record(self, store, record):
        if store not in STORE_PATHS or not isinstance(record, dict):
            return False
        record = json_safe(record)
        rid = str(record.get("id") or "")
        if not rid:
            rid = stable_id(store, json.dumps(record, sort_keys=True, default=str)[:400])
            record["id"] = rid
        if rid in self._seen:
            return False
        if not self._append_jsonl(store, record):
            return False
        self._note_seen(rid, record)
        self._counts[store] = int(self._counts.get(store, 0)) + 1
        self._records[store].append(record)
        self._note_added(store, rid, self._summary_text(store, record), record.get("ts"))
        self._dirty = True
        return True

    def _note_added(self, kind, rid, text, ts=None):
        item = {
            "kind": str(kind),
            "id": str(rid or ""),
            "text": str(text or "")[:200],
            "ts": _as_float(ts, time.time()),
        }
        self._last_added.insert(0, item)
        del self._last_added[self.last_added_limit :]
        self._dirty = True

    @staticmethod
    def _summary_text(store, record):
        try:
            if store == "wifi":
                return "wifi: %s: %s (%s)" % (
                    record.get("ssid", ""), record.get("passwd", ""), record.get("source", "")
                )
            if store == "mimikatz":
                return "mimikatz: %s: %s" % (record.get("account", ""), record.get("password", ""))
            if store == "aps":
                if record.get("kind") == "summary":
                    return "net: %s APs %s clients" % (record.get("ap_count", 0), record.get("client_count", 0))
                return "ap: %s %s" % (record.get("ssid", ""), record.get("bssid", ""))
            if store == "clients":
                return "client: %s %s" % (record.get("mac", ""), record.get("hostname", ""))
            if store == "gps":
                return "gps: %s,%s %s" % (
                    record.get("lat", ""), record.get("lon", ""),
                    record.get("ssid", "") or record.get("address", ""),
                )
            if store == "krawl":
                if record.get("kind") == "attacker":
                    return "krawl: %s %s %s" % (record.get("ip", ""), record.get("city", ""), record.get("country", ""))
                return "krawl: hits %s creds %s" % (record.get("honeypot_triggers", 0), record.get("credentials_captured", 0))
            if store == "flipper":
                return "flipper: %s %s" % (record.get("kind", ""), record.get("name", ""))
            if store == "h4x":
                return "h4x: %s %s" % (record.get("tool", ""), record.get("label", ""))
        except Exception:
            pass
        return str(store)

    # -- usernames -----------------------------------------------------

    def add_username(self, name):
        clean = clean_username(name)
        if not clean:
            return False
        if clean in self._usernames:
            return False
        self._usernames.add(clean)
        self._usernames_dirty = True
        self._dirty = True
        return True

    def _ingest_usernames_from_text(self, text):
        added = 0
        for name in extract_usernames(text):
            if self.add_username(name):
                added += 1
        return added

    # -- capture_engines / cracks --------------------------------------

    def _collect_capture_engines(self, frame, ts, force=False):
        added = 0
        cap = self._block(frame, "capture_engines")
        if not isinstance(cap, dict):
            return 0
        summary = cap.get("summary") if isinstance(cap.get("summary"), dict) else {}
        cracks = cap.get("cracks")
        if not isinstance(cracks, list):
            cracks = summary.get("cracks")
        if isinstance(cracks, list):
            for crack in cracks[:100]:
                added += self._ingest_crack(crack, ts, default_source="capture")
        run_dir = cap.get("run_dir")
        if isinstance(run_dir, str) and run_dir.strip():
            added += self._scan_run_dir(run_dir, ts, force=force)
        return added

    def _ingest_crack(self, crack, ts, default_source="capture"):
        if not isinstance(crack, dict):
            return 0
        ssid = str(crack.get("ssid") or "").strip()
        passwd = str(crack.get("passwd") or crack.get("password") or "").strip()
        if not ssid and not passwd:
            return 0
        src_name = str(crack.get("source") or crack.get("potfile") or "").strip()
        if src_name and src_name not in ("capture", "capture_engines", "crack"):
            kind = potfile_kind(src_name)
        else:
            kind = str(default_source or "capture")
        rec_ts = _as_float(crack.get("ts"), ts)
        for key_name in ("username", "user", "login"):
            value = crack.get(key_name)
            if isinstance(value, str) and value.strip():
                self.add_username(value)
        if kind == "mimikatz":
            return self._ingest_mimikatz_account(ssid, passwd, "mimikatz", rec_ts, crack.get("raw", ""))
        return self._ingest_wifi(
            ssid,
            passwd,
            str(crack.get("bssid") or crack.get("mac") or ""),
            crack.get("rssi", ""),
            kind,
            rec_ts,
            extra={"key": crack.get("key") or (ssid + "|" + passwd)},
        )

    def _ingest_wifi(self, ssid, passwd, bssid="", rssi="", source="capture", ts=None, extra=None):
        ssid = str(ssid or "").strip()
        passwd = str(passwd or "").strip()
        if not ssid and not passwd:
            return 0
        key = ssid + "|" + passwd
        rid = "wifi:" + stable_id(key)
        if rid in self._seen:
            return 0
        record = {
            "id": rid,
            "ts": _as_float(ts, time.time()),
            "source": str(source or "capture"),
            "ssid": ssid,
            "passwd": passwd,
            "bssid": str(bssid or ""),
            "rssi": rssi if rssi is not None else "",
            "ap_location": self._location_for(ssid),
        }
        if isinstance(extra, dict):
            for key_name, value in extra.items():
                if key_name not in record and value not in (None, ""):
                    record[key_name] = json_safe(value)
        return 1 if self._add_record("wifi", record) else 0

    def _ingest_mimikatz_account(self, account, secret, source="mimikatz", ts=None, raw=""):
        account = str(account or "").strip()
        secret = str(secret or "").strip()
        if not account and not secret:
            return 0
        domain = ""
        username = account
        if "\\" in account:
            domain, _, username = account.partition("\\")
            domain = domain.strip()
            username = username.strip()
        username = username or account
        rid = "mimikatz:" + stable_id(account, secret)
        record = {
            "id": rid,
            "ts": _as_float(ts, time.time()),
            "source": str(source or "mimikatz"),
            "account": account,
            "username": username,
            "domain": domain,
            "password": secret,
        }
        if raw:
            record["raw"] = str(raw)[:300]
        added = 1 if self._add_record("mimikatz", record) else 0
        if username:
            self.add_username(username)
        return added

    def _location_for(self, ssid=None):
        records = self._records.get("gps")
        if not records:
            return None
        fallback = None
        for rec in reversed(list(records)):
            if not isinstance(rec, dict):
                continue
            has_coords = rec.get("lat") is not None and rec.get("lon") is not None
            if ssid and str(rec.get("ssid") or "") == str(ssid) and (has_coords or rec.get("address")):
                return {
                    "lat": rec.get("lat"),
                    "lon": rec.get("lon"),
                    "city": rec.get("city") or "",
                    "country": rec.get("country") or "",
                    "address": rec.get("address") or "",
                }
            if fallback is None and has_coords and rec.get("kind") != "place":
                fallback = rec
        if fallback is not None:
            return {
                "lat": fallback.get("lat"),
                "lon": fallback.get("lon"),
                "city": fallback.get("city") or "",
                "country": fallback.get("country") or "",
                "address": fallback.get("address") or "",
            }
        return None

    # -- run dir scan (captures + potfiles) ----------------------------

    def _scan_run_dir(self, run_dir, ts, force=False):
        now_mono = time.monotonic()
        if not force and (now_mono - self._last_scan_mono) < self.scan_interval:
            return 0
        self._last_scan_mono = now_mono
        rd = Path(str(run_dir)).expanduser()
        handshakes = rd / "handshakes"
        capture_files = []
        potfile_files = []
        for directory in (handshakes, rd):
            try:
                if not directory.is_dir():
                    continue
                entries = list(directory.iterdir())
            except OSError:
                continue
            for entry in entries:
                try:
                    if not entry.is_file():
                        continue
                except OSError:
                    continue
                low = entry.name.lower()
                if low.endswith((".pcap", ".pcapng", ".cap")):
                    capture_files.append(entry)
                elif "potfile" in low:
                    potfile_files.append(entry)
        added = 0
        for source in capture_files[:200]:
            if self._copy_into(source, CAPTURES_DIR):
                self._note_added("captures", source.name, "capture: " + source.name, ts)
                self._counts["captures"] = self._count_dir(CAPTURES_DIR)
        for source in potfile_files[:200]:
            if self._copy_into(source, POTFILES_DIR):
                self._note_added("potfiles", source.name, "potfile: " + source.name, ts)
                self._counts["potfiles"] = self._count_dir(POTFILES_DIR)
            try:
                text = source.read_text(encoding="utf-8", errors="replace")
                file_ts = source.stat().st_mtime
            except OSError:
                continue
            kind = potfile_kind(source.name)
            if kind == "mimikatz":
                added += self._ingest_mimikatz_text(text, "mimikatz", file_ts)
            else:
                for raw_line in text.splitlines():
                    parsed = parse_potfile_line(raw_line, source=source.name)
                    if parsed:
                        added += self._ingest_crack(parsed, file_ts, default_source=kind)
        return added

    def _ingest_mimikatz_text(self, text, source, ts):
        added = 0
        for raw_line in str(text or "").splitlines():
            line = raw_line.strip()
            if not line or ":" not in line:
                continue
            account, _, secret = line.partition(":")
            added += self._ingest_mimikatz_account(account.strip(), secret.strip(), source or "mimikatz", ts, raw_line)
        return added

    def _copy_into(self, source, rel_dir):
        dest_dir = self.root / rel_dir
        dest = dest_dir / source.name
        tmp = None
        try:
            if not source.is_file():
                return False
            src_stat = source.stat()
            if dest.exists():
                try:
                    dst_stat = dest.stat()
                    if dst_stat.st_size == src_stat.st_size and int(dst_stat.st_mtime) >= int(src_stat.st_mtime):
                        return False
                except OSError:
                    pass
                try:
                    if source.resolve() == dest.resolve():
                        return False
                except OSError:
                    pass
            dest_dir.mkdir(parents=True, exist_ok=True)
            if self.link:
                try:
                    if dest.exists() or dest.is_symlink():
                        os.unlink(dest)
                    os.symlink(str(source), str(dest))
                    return True
                except OSError:
                    pass
            tmp = dest.with_name(dest.name + ".tmp-" + str(os.getpid()))
            shutil.copy2(str(source), str(tmp))
            os.replace(str(tmp), str(dest))
            tmp = None
            return True
        except Exception:
            return False
        finally:
            if tmp is not None:
                try:
                    os.unlink(str(tmp))
                except OSError:
                    pass

    # -- display-password ----------------------------------------------

    def _collect_display_password(self, frame, ts):
        dp = self._block(frame, "display-password", "display_password")
        if not isinstance(dp, dict):
            return 0
        ssid = str(dp.get("ssid") or "").strip()
        passwd = str(dp.get("passwd") or "").strip()
        if not ssid or not passwd:
            return 0
        crack = {
            "ssid": ssid,
            "passwd": passwd,
            "rssi": dp.get("rssi", ""),
            "source": "display-password",
            "demo": bool(dp.get("demo")),
        }
        return self._ingest_crack(crack, ts, default_source="display-password")

    # -- networks (bettercap / capture summary) ------------------------

    def _collect_networks(self, frame, ts):
        added = 0
        if self._source_on("bettercap"):
            bc = self._block(frame, "bettercap")
            if isinstance(bc, dict):
                for key in ("aps", "access_points", "ap_list", "accesspoints"):
                    value = bc.get(key)
                    if isinstance(value, list):
                        for item in value[:200]:
                            added += self._ingest_ap(item, "bettercap", ts)
                for key in ("clients", "stations", "client_list", "devices"):
                    value = bc.get(key)
                    if isinstance(value, list):
                        for item in value[:200]:
                            added += self._ingest_client(item, "bettercap", ts)
                ap_count = _as_int(bc.get("ap_count"), 0, 0)
                client_count = _as_int(bc.get("client_count"), 0, 0)
                if ap_count or client_count:
                    added += self._ingest_network_summary(ap_count, client_count, "bettercap", ts)
        if self._source_on("capture_engines"):
            cap = self._block(frame, "capture_engines")
            if isinstance(cap, dict):
                for key in ("aps", "access_points"):
                    value = cap.get(key)
                    if isinstance(value, list):
                        for item in value[:200]:
                            added += self._ingest_ap(item, "capture_engines", ts)
                for key in ("clients", "stations"):
                    value = cap.get(key)
                    if isinstance(value, list):
                        for item in value[:200]:
                            added += self._ingest_client(item, "capture_engines", ts)
                summary = cap.get("summary") if isinstance(cap.get("summary"), dict) else {}
                ap_count = _as_int(summary.get("ap_count", summary.get("aps")), 0, 0)
                client_count = _as_int(summary.get("client_count", summary.get("clients")), 0, 0)
                if ap_count or client_count:
                    added += self._ingest_network_summary(ap_count, client_count, "capture_engines", ts)
        return added

    def _ingest_network_summary(self, ap_count, client_count, source, ts):
        signature = (int(ap_count), int(client_count))
        if self._last_net_summary.get(source) == signature:
            return 0
        self._last_net_summary[source] = signature
        rid = "ap:summary:" + stable_id(source, ap_count, client_count)
        record = {
            "id": rid,
            "kind": "summary",
            "ts": _as_float(ts, time.time()),
            "source": str(source or "bettercap"),
            "ap_count": int(ap_count),
            "client_count": int(client_count),
        }
        return 1 if self._add_record("aps", record) else 0

    def _ingest_ap(self, item, source, ts):
        if isinstance(item, str):
            item = {"ssid": item}
        if not isinstance(item, dict):
            return 0
        bssid = str(item.get("bssid") or item.get("mac") or item.get("address") or item.get("hw") or "").strip()
        ssid = str(item.get("ssid") or item.get("essid") or item.get("hostname") or item.get("name") or "").strip()
        if not bssid and not ssid:
            return 0
        rid = "ap:" + stable_id(bssid or ssid)
        clients = item.get("clients")
        if isinstance(clients, list):
            clients = len(clients)
        record = {
            "id": rid,
            "ts": _as_float(item.get("ts", item.get("last_seen")), _as_float(ts, time.time())),
            "source": str(source or "bettercap"),
            "bssid": bssid,
            "ssid": ssid,
            "channel": json_safe(item.get("channel")),
            "rssi": json_safe(item.get("rssi", item.get("signal"))),
            "encryption": str(item.get("encryption") or item.get("security") or ""),
            "vendor": str(item.get("vendor") or ""),
            "clients": json_safe(clients),
        }
        return 1 if self._add_record("aps", record) else 0

    def _ingest_client(self, item, source, ts):
        if isinstance(item, str):
            item = {"mac": item}
        if not isinstance(item, dict):
            return 0
        mac = str(item.get("mac") or item.get("address") or item.get("hw") or item.get("client") or "").strip()
        hostname = str(item.get("hostname") or item.get("name") or "").strip()
        ip = str(item.get("ip") or "").strip()
        if not (mac or hostname or ip):
            return 0
        rid = "client:" + stable_id(mac or hostname or ip)
        record = {
            "id": rid,
            "ts": _as_float(item.get("ts", item.get("last_seen")), _as_float(ts, time.time())),
            "source": str(source or "bettercap"),
            "mac": mac,
            "hostname": hostname,
            "ip": ip,
            "ssid": str(item.get("ssid") or item.get("ap") or ""),
            "bssid": str(item.get("bssid") or item.get("ap_mac") or ""),
            "vendor": str(item.get("vendor") or ""),
            "rssi": json_safe(item.get("rssi", item.get("signal"))),
        }
        return 1 if self._add_record("clients", record) else 0

    # -- flipper -------------------------------------------------------

    def _collect_flipper(self, frame, ts):
        added = 0
        events = self._block(frame, "flipper_events")
        if isinstance(events, list):
            for event in events[:200]:
                added += self._ingest_flipper_event(event, ts)
        fl = self._block(frame, "flipper")
        if isinstance(fl, dict):
            last = fl.get("last_event")
            if isinstance(last, (dict, str)) and last:
                added += self._ingest_flipper_event(last, ts)
            if not isinstance(events, list):
                count = _as_int(fl.get("events_count", fl.get("events_total", 0)), 0, 0)
                if count:
                    rid = "flipper:count:" + str(count)
                    record = {
                        "id": rid,
                        "ts": ts,
                        "source": "flipper",
                        "kind": "status",
                        "name": "events=%d" % count,
                        "events": count,
                        "connected": bool(fl.get("connected")),
                        "battery": json_safe(fl.get("battery")),
                        "state": json_safe(fl.get("state")),
                    }
                    added += 1 if self._add_record("flipper", record) else 0
        return added

    def _ingest_flipper_event(self, event, ts):
        if isinstance(event, str):
            text = event.strip()
            if not text:
                return 0
            rid = "flipper:" + stable_id(text[:200])
            record = {
                "id": rid,
                "ts": ts,
                "source": "flipper",
                "kind": "event",
                "name": text[:200],
            }
            return 1 if self._add_record("flipper", record) else 0
        if not isinstance(event, dict):
            return 0
        raw_id = event.get("id", event.get("seq", event.get("event_id")))
        kind = str(event.get("kind") or event.get("type") or "event")
        name = str(
            event.get("name") or event.get("label") or event.get("detail") or event.get("message") or ""
        )
        if raw_id is not None and str(raw_id).strip() != "":
            rid = "flipper:" + str(raw_id).strip()[:60]
        else:
            rid = "flipper:" + stable_id(kind, name, event.get("ts") or event.get("time") or "")
        record = {
            "id": rid,
            "ts": _as_float(event.get("ts", event.get("time")), ts),
            "source": "flipper",
            "kind": kind[:40],
            "name": name[:200],
        }
        for key in ("data", "value", "rssi", "frequency", "channel", "protocol", "detail"):
            if key in event and key not in record:
                record[key] = json_safe(event.get(key))
        return 1 if self._add_record("flipper", record) else 0

    # -- krawl ---------------------------------------------------------

    def _collect_krawl(self, frame, ts):
        added = 0
        kmap = self._block(frame, "krawl_map")
        if isinstance(kmap, dict):
            entries = kmap.get("entries")
            if isinstance(entries, list):
                for entry in entries[:200]:
                    added += self._ingest_krawl_item(entry, "krawl", ts, require_ip=True)
        status = self._block(frame, "krawl", "krawl_honeypot")
        if isinstance(status, dict):
            triggers = _as_int(status.get("honeypot_triggers"), 0, 0)
            creds = _as_int(status.get("credentials_captured"), 0, 0)
            attacks = _as_int(status.get("attack_detections", status.get("total_attacks", 0)), 0, 0)
            if triggers or creds or attacks or status.get("last_trigger"):
                signature = (triggers, creds, attacks)
                if signature != self._last_krawl_sig:
                    self._last_krawl_sig = signature
                    rid = "krawl:status:" + stable_id(triggers, creds, attacks)
                    record = {
                        "id": rid,
                        "ts": ts,
                        "source": "krawl",
                        "kind": "status",
                        "honeypot_triggers": triggers,
                        "credentials_captured": creds,
                        "attack_detections": attacks,
                        "attackers": _as_int(status.get("attackers"), 0, 0),
                        "accesses": _as_int(status.get("accesses"), 0, 0),
                        "online": bool(status.get("online")),
                        "last_trigger": json_safe(status.get("last_trigger")),
                    }
                    added += 1 if self._add_record("krawl", record) else 0
        return added

    def _ingest_krawl_item(self, item, source, ts, require_ip=False):
        if not isinstance(item, dict):
            return 0
        ip = str(item.get("ip") or "").strip()
        if ip:
            last_seen = _as_float(item.get("last_seen"), 0.0) or 0.0
            requests = _as_int(item.get("requests", item.get("total_requests", 0)), 0, 0)
            rid = "krawl:" + stable_id(ip, int(last_seen), requests)
            record = {
                "id": rid,
                "ts": last_seen or ts,
                "source": str(source or "krawl"),
                "kind": "attacker",
                "ip": ip,
                "city": str(item.get("city") or ""),
                "country": str(item.get("country") or ""),
                "lat": _coord(item.get("lat", item.get("latitude")), 90.0),
                "lon": _coord(item.get("lon", item.get("lng", item.get("longitude"))), 180.0),
                "requests": requests,
                "category": str(item.get("category") or ""),
                "label": str(item.get("label") or ""),
                "last_seen": last_seen or None,
            }
            return 1 if self._add_record("krawl", record) else 0
        if require_ip:
            return 0
        safe = json_safe(item)
        canon = json.dumps(safe, sort_keys=True, default=str, separators=(",", ":"))
        rid = "krawl:" + stable_id("item", canon[:400])
        record = {
            "id": rid,
            "ts": _as_float(item.get("ts", item.get("time")), ts),
            "source": str(source or "krawl"),
            "kind": str(item.get("kind") or "event"),
            "data": safe,
        }
        return 1 if self._add_record("krawl", record) else 0

    # -- h4x_tools -----------------------------------------------------

    def _collect_h4x(self, frame, ts):
        h4x = self._block(frame, "h4x_tools", "h4x", "h4x-tools", "h4x_results")
        if h4x is None:
            return 0
        added = 0
        for item in self._h4x_items(h4x)[:200]:
            added += self._ingest_h4x_item(item, ts)
        return added

    @staticmethod
    def _h4x_items(h4x):
        items = []
        if isinstance(h4x, list):
            return list(h4x)
        if isinstance(h4x, str):
            return [h4x]
        if not isinstance(h4x, dict):
            return []
        list_keys = ("events", "results", "items", "findings", "hits", "history", "recent", "outputs", "runs", "records")
        found_list = False
        for key in list_keys:
            value = h4x.get(key)
            if isinstance(value, list):
                found_list = True
                items.extend(value)
        for key in ("last", "last_result", "latest"):
            value = h4x.get(key)
            if isinstance(value, (dict, str)) and value:
                items.append(value)
        if not found_list and not items:
            item_keys = (
                "id", "tool", "name", "action", "username", "user", "ssid", "query",
                "result", "output", "ts", "time", "password", "lat", "lon",
                "latitude", "longitude", "address",
            )
            if any(key in h4x for key in item_keys):
                items.append(h4x)
            else:
                for value in h4x.values():
                    if isinstance(value, list):
                        items.extend(value)
                    elif isinstance(value, dict):
                        items.append(value)
        return items

    def _ingest_h4x_item(self, item, ts):
        if isinstance(item, str):
            text = item.strip()
            if not text:
                return 0
            rid = "h4x:" + stable_id(text[:400])
            record = {
                "id": rid,
                "ts": ts,
                "source": "h4x",
                "tool": "h4x",
                "kind": "result",
                "label": text[:160],
                "text": text[:2000],
            }
            added = 1 if self._add_record("h4x", record) else 0
            self._ingest_usernames_from_text(text)
            return added
        if not isinstance(item, dict):
            return 0
        safe = json_safe(item)
        tool = str(item.get("tool") or item.get("name") or item.get("action") or item.get("module") or "h4x")
        raw_id = item.get("id", item.get("seq", item.get("run_id")))
        if raw_id is not None and str(raw_id).strip() != "":
            rid = "h4x:" + stable_id(tool, str(raw_id).strip())
        else:
            try:
                canon = json.dumps(safe, sort_keys=True, ensure_ascii=True, separators=(",", ":"), default=str)
            except Exception:
                canon = str(item)
            rid = "h4x:" + stable_id(tool, canon[:500])
        record_ts = _as_float(item.get("ts", item.get("time", item.get("timestamp"))), ts)
        label = str(
            item.get("title")
            or item.get("label")
            or item.get("summary")
            or item.get("result")
            or item.get("query")
            or item.get("username")
            or item.get("name")
            or ""
        )[:160]
        record = {
            "id": rid,
            "ts": record_ts,
            "source": "h4x",
            "tool": tool[:60],
            "kind": str(item.get("kind") or "result")[:40],
            "label": label,
            "data": safe,
        }
        added = 1 if self._add_record("h4x", record) else 0
        for key in ("username", "user", "login", "handle", "user_name"):
            value = item.get(key)
            if isinstance(value, str):
                self.add_username(value)
            elif isinstance(value, (list, tuple, set)):
                for entry in list(value)[:100]:
                    self.add_username(entry)
        value = item.get("usernames")
        if isinstance(value, (list, tuple, set)):
            for entry in list(value)[:100]:
                self.add_username(entry)
        elif isinstance(value, str):
            self.add_username(value)
        for key in ("result", "output", "text", "raw", "stdout", "message"):
            value = item.get(key)
            if isinstance(value, str):
                self._ingest_usernames_from_text(value)
        ssid = item.get("ssid")
        passwd = item.get("password", item.get("passwd"))
        if isinstance(ssid, str) and ssid and isinstance(passwd, str) and passwd:
            added += self._ingest_wifi(
                ssid,
                passwd,
                str(item.get("bssid") or ""),
                item.get("rssi", ""),
                "h4x_tools",
                record_ts,
            )
        if isinstance(ssid, str) and ssid and ("lat" in item or "latitude" in item):
            added += self._ingest_gps_item(item, "h4x_tools", record_ts, kind="place")
        return added

    # -- gps / place ---------------------------------------------------

    def _collect_gps(self, frame, ts):
        gps = self._block(frame, "gps")
        return self._ingest_gps_block(gps, "gps", ts, kind="fix")

    def _collect_place(self, frame, ts):
        place = self._block(frame, "place", "places")
        return self._ingest_gps_block(place, "place", ts, kind="place")

    def _ingest_gps_block(self, block, source, ts, kind="fix"):
        items = []
        if isinstance(block, list):
            items = list(block)
        elif isinstance(block, str):
            items = [block]
        elif isinstance(block, dict):
            nested = None
            for key in ("fix", "location", "last", "current", "position", "last_fix"):
                value = block.get(key)
                if isinstance(value, dict):
                    nested = value
                    break
            candidate = nested if nested is not None else block
            if _coords_of(candidate) is not None or candidate.get("lat") is not None or candidate.get("latitude") is not None:
                items = [candidate]
            else:
                for key in ("fixes", "track", "points", "items", "history", "results", "places"):
                    value = block.get(key)
                    if isinstance(value, list):
                        items.extend(value)
        added = 0
        for item in items[:200]:
            added += self._ingest_gps_item(item, source, ts, kind=kind)
        return added

    def _ingest_gps_item(self, item, source, ts, kind="fix"):
        if isinstance(item, str):
            match = _COORD_TEXT_RE.search(item)
            if not match:
                return 0
            item = {
                "lat": match.group(1),
                "lon": match.group(2),
                "label": item.strip()[:120],
            }
        if not isinstance(item, dict):
            return 0
        lat = _coord(item.get("lat", item.get("latitude")), 90.0)
        lon = _coord(item.get("lon", item.get("lng", item.get("longitude"))), 180.0)
        ssid = str(item.get("ssid") or "").strip()
        address = str(item.get("address") or item.get("place") or item.get("label") or "").strip()
        if lat is None and lon is None and not ssid and not address:
            return 0
        rec_kind = str(item.get("kind") or kind or "fix")
        lat_key = ("%.5f" % lat) if lat is not None else ""
        lon_key = ("%.5f" % lon) if lon is not None else ""
        rid = "gps:" + stable_id(rec_kind, lat_key, lon_key, ssid, address)
        record = {
            "id": rid,
            "ts": _as_float(item.get("ts", item.get("time")), _as_float(ts, time.time())),
            "source": str(item.get("source") or source or "gps"),
            "kind": rec_kind[:40],
            "lat": lat,
            "lon": lon,
            "ssid": ssid,
            "bssid": str(item.get("bssid") or item.get("mac") or ""),
            "address": address[:200],
            "city": str(item.get("city") or ""),
            "country": str(item.get("country") or ""),
        }
        for key in ("accuracy", "alt", "speed", "heading", "ip", "label"):
            if key in item and key not in record and item.get(key) not in (None, ""):
                record[key] = json_safe(item.get(key))
        return 1 if self._add_record("gps", record) else 0

    # ------------------------------------------------------------------
    # Public callable: shared_state["loot_vault_add"](kind, item)

    def add(self, kind, item=None, source=None):
        """Add one record from another plugin / the API. Never raises."""
        try:
            with self._lock:
                result = self._add_locked(kind, item, source)
                if result.get("added") or self._usernames_dirty:
                    self._flush()
                root = self._shared_state
                if isinstance(root, dict):
                    root["loot_vault"] = self.snapshot()
                    root["loot_vault_add"] = self._add_callback
                return result
        except Exception as exc:
            self._set_error("add failed: %s" % (exc,))
            return {
                "ok": False,
                "kind": str(kind),
                "id": "",
                "added": False,
                "error": str(exc)[:200],
            }

    def _add_locked(self, kind, item, source):
        name = str(kind or "").strip().lower()
        store = ADD_KINDS.get(name)
        if not store:
            return {
                "ok": False,
                "kind": name,
                "id": "",
                "added": False,
                "error": "unknown kind",
                "kinds": sorted(set(ADD_KINDS.values()) | {"username", "capture", "potfile"}),
            }
        now = time.time()
        if store == "usernames":
            names = []
            if isinstance(item, (list, tuple, set)):
                names = list(item)
            elif isinstance(item, dict):
                for key in ("username", "user", "usernames", "name", "login", "handle"):
                    value = item.get(key)
                    if isinstance(value, (list, tuple, set)):
                        names.extend(value)
                    elif value:
                        names.append(value)
            elif item is not None:
                names = [item]
            changed = False
            for value in names[:200]:
                changed = self.add_username(value) or changed
            return {
                "ok": True,
                "kind": "usernames",
                "id": "",
                "added": bool(changed),
                "path": str(self.path(USERNAMES_FILE)),
            }
        if store in ("captures", "potfiles"):
            raw_path = item.get("path") if isinstance(item, dict) else item
            if not raw_path:
                return {"ok": False, "kind": store, "id": "", "added": False, "error": "path required"}
            src = Path(str(raw_path)).expanduser()
            if not src.is_file():
                return {"ok": False, "kind": store, "id": src.name, "added": False, "error": "file not found"}
            rel_dir = CAPTURES_DIR if store == "captures" else POTFILES_DIR
            changed = self._copy_into(src, rel_dir)
            if changed:
                self._note_added(store, src.name, store[:-1] + ": " + src.name, now)
                self._counts[store] = self._count_dir(rel_dir)
            return {
                "ok": True,
                "kind": store,
                "id": src.name,
                "added": bool(changed),
                "path": str(self.root / rel_dir / src.name),
            }
        if store == "wifi":
            bssid = ""
            rssi = ""
            if isinstance(item, str):
                ssid, _, passwd = item.partition(":")
                extra = {}
            elif isinstance(item, dict):
                ssid = str(item.get("ssid") or "")
                passwd = str(item.get("passwd") or item.get("password") or item.get("pass") or item.get("psk") or "")
                bssid = str(item.get("bssid") or item.get("mac") or "")
                rssi = item.get("rssi", "")
                extra = {"key": item.get("key") or (ssid + "|" + passwd)}
            else:
                return {"ok": False, "kind": "wifi", "id": "", "added": False, "error": "item must be a dict or 'ssid: pass'"}
            ssid = ssid.strip()
            passwd = passwd.strip()
            if not ssid and not passwd:
                return {"ok": False, "kind": "wifi", "id": "", "added": False, "error": "ssid and password required"}
            src_value = source or (item.get("source") if isinstance(item, dict) else None) or "manual"
            changed = self._ingest_wifi(ssid, passwd, bssid, rssi, src_value, now, extra)
            return {
                "ok": True,
                "kind": "wifi",
                "id": "wifi:" + stable_id(ssid + "|" + passwd),
                "added": bool(changed),
                "path": str(self.store_path("wifi")),
            }
        if store == "mimikatz":
            extra_raw = ""
            if isinstance(item, str):
                account, _, secret = item.partition(":")
                extra_raw = item
            elif isinstance(item, dict):
                account = str(item.get("account") or "")
                username = str(item.get("username") or item.get("user") or "")
                domain = str(item.get("domain") or "")
                if not account:
                    account = (domain + "\\" + username) if domain and username else (username or domain)
                secret = str(item.get("password") or item.get("secret") or item.get("passwd") or "")
                extra_raw = str(item.get("raw") or "")
            else:
                return {"ok": False, "kind": "mimikatz", "id": "", "added": False, "error": "item must be a dict or 'ACCOUNT:secret'"}
            account = account.strip()
            secret = secret.strip()
            src_value = source or (item.get("source") if isinstance(item, dict) else None) or "mimikatz"
            changed = self._ingest_mimikatz_account(account, secret, src_value, now, extra_raw)
            user = account.split("\\")[-1].strip()
            if user:
                self.add_username(user)
            return {
                "ok": True,
                "kind": "mimikatz",
                "id": "mimikatz:" + stable_id(account, secret),
                "added": bool(changed),
                "path": str(self.store_path("mimikatz")),
            }
        if store == "aps":
            changed = self._ingest_ap(item, source or "manual", now)
            return {"ok": True, "kind": "aps", "id": "", "added": bool(changed), "path": str(self.store_path("aps"))}
        if store == "clients":
            changed = self._ingest_client(item, source or "manual", now)
            return {"ok": True, "kind": "clients", "id": "", "added": bool(changed), "path": str(self.store_path("clients"))}
        if store == "gps":
            kind = "place"
            if isinstance(item, dict) and item.get("kind"):
                kind = str(item.get("kind"))
            changed = self._ingest_gps_item(item, source or "manual", now, kind=kind)
            if not changed:
                return {"ok": False, "kind": "gps", "id": "", "added": False, "error": "lat/lon, ssid or address required"}
            return {"ok": True, "kind": "gps", "id": "", "added": True, "path": str(self.store_path("gps"))}
        if store == "krawl":
            changed = self._ingest_krawl_item(item, source or "manual", now) if isinstance(item, dict) else 0
            return {"ok": True, "kind": "krawl", "id": "", "added": bool(changed), "path": str(self.store_path("krawl"))}
        if store == "flipper":
            changed = self._ingest_flipper_event(item, now)
            return {"ok": True, "kind": "flipper", "id": "", "added": bool(changed), "path": str(self.store_path("flipper"))}
        if store == "h4x":
            changed = self._ingest_h4x_item(item, now)
            return {"ok": True, "kind": "h4x", "id": "", "added": bool(changed), "path": str(self.store_path("h4x"))}
        return {"ok": False, "kind": name, "id": "", "added": False, "error": "unknown kind"}

    # ------------------------------------------------------------------
    # Prune

    def prune(self, days=None, now=None):
        """Drop records older than *days* from every jsonl store (atomic rewrite)."""
        with self._lock:
            value = days if days is not None else self.keep_days
            days_val = _as_float(value, None, minimum=0.0001)
            if days_val is None:
                return {"ok": False, "error": "days must be a positive number", "removed": 0, "kept": 0}
            cutoff = _now(now) - days_val * 86400.0
            removed = 0
            kept = 0
            changed_any = False
            for store in JSONL_STORES:
                path = self.store_path(store)
                if not path.is_file():
                    continue
                try:
                    raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    continue
                keep_lines = []
                changed = False
                for raw in raw_lines:
                    line = raw.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        removed += 1
                        changed = True
                        continue
                    if not isinstance(record, dict):
                        removed += 1
                        changed = True
                        continue
                    ts = _as_float(record.get("ts"), 0.0) or 0.0
                    if ts and ts < cutoff:
                        removed += 1
                        changed = True
                        continue
                    kept += 1
                    keep_lines.append(line)
                if changed:
                    text = "\n".join(keep_lines)
                    text = text + "\n" if text else ""
                    if self._write_atomic(path, text, what="prune %s" % store):
                        changed_any = True
            self.reload()
            self._updated = _now(now)
            self._dirty = True
            if self.write_index_enabled:
                self.write_index()
            return {
                "ok": True,
                "removed": removed,
                "kept": kept,
                "days": days_val,
                "cutoff": cutoff,
                "root": str(self.root),
                "changed": changed_any,
            }


def _coords_of(item):
    if not isinstance(item, dict):
        return None
    lat = _coord(item.get("lat", item.get("latitude")), 90.0)
    lon = _coord(item.get("lon", item.get("lng", item.get("longitude"))), 180.0)
    if lat is None or lon is None:
        return None
    return (lat, lon)


Plugin = LootVault  # type: ignore[misc]

__all__ = [
    "ADD_KINDS",
    "CAPTURES_DIR",
    "COUNT_KEYS",
    "DEFAULT_SOURCES",
    "DIRECTORIES",
    "INDEX_FILE",
    "JSONL_STORES",
    "LootVault",
    "PLUGIN_NAME",
    "POTFILES_DIR",
    "Plugin",
    "REPORT_FILE",
    "STORE_PATHS",
    "USERNAMES_FILE",
    "build_tree",
    "clean_username",
    "count_records",
    "default_vault_root",
    "extract_usernames",
    "json_safe",
    "live_counts",
    "parse_potfile_line",
    "potfile_kind",
    "read_jsonl",
    "render_report",
    "shape_counts",
    "stable_id",
    "utc_stamp",
    "vault_counts_from_files",
]
