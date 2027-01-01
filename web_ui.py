"""Web interface for inspecting and editing Loki's TOML settings from the local
or private LAN network."""

from __future__ import annotations

import ast
import base64
import binascii
import hmac
import html
import inspect
import ipaddress
import json
import logging
import os
import re
import secrets
import tempfile
import threading
import time
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:
    import tomllib
except ModuleNotFoundError:
    tomllib = None

_SECRET_NAMES = {"api_key", "password", "secret", "token"}
_MAP_ASSETS = {
    "/static/krawl_map.js": ("krawl_map.js", "text/javascript; charset=utf-8"),
    "/static/krawl_map.css": ("krawl_map.css", "text/css; charset=utf-8"),
}
_STATIC_ASSETS = {
    **_MAP_ASSETS,
    "/static/loki_stats.js": ("loki_stats.js", "text/javascript; charset=utf-8"),
    "/static/loki_stats.css": ("loki_stats.css", "text/css; charset=utf-8"),
    "/static/badusb.js": ("badusb.js", "text/javascript; charset=utf-8"),
}

# Flipper Zero actions: the same ids/labels/order as the device overlay
# (loki_ui.FLIPPER_ACTIONS) and the dashboard tools-pane control row.
FLIPPER_ACTIONS = (
    ("scan", "SCAN"),
    ("subghz", "SUBGHZ"),
    ("nfc", "NFC"),
    ("ir", "IR"),
    ("rfid", "RFID"),
    ("feed", "FEED"),
    ("play", "PLAY"),
    ("sync", "SYNC"),
)

# Scene values LokiUI understands ([plugins.display] scene).
_SCENE_CHOICES = ("theme", "dragon", "both", "rotate")
_DEFAULT_SCENE_OPTIONS = ("theme", "dragon", "both", "rotate")

_logger = logging.getLogger(__name__)

_LOOPBACK_NETWORK = ipaddress.ip_network("127.0.0.0/8")
_USB_NETWORK = ipaddress.ip_network("10.0.0.0/24")
_PRIVATE_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
_LINK_LOCAL_NETWORK = ipaddress.ip_network("169.254.0.0/16")
_LAN_CLIENT_NETWORKS = (
    _LOOPBACK_NETWORK,
    *_PRIVATE_NETWORKS,
    _LINK_LOCAL_NETWORK,
)
_ALLOWED_HOST_NETWORKS = _LAN_CLIENT_NETWORKS


def _parse_host_address(host: str):
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    if address.version != 4:
        return None
    return address


def _allowed_client_networks(host: str) -> tuple:
    """Return the client networks allowed to reach a web UI bound to host."""
    if host in ("127.0.0.1", "localhost"):
        return (_LOOPBACK_NETWORK,)
    if host == "0.0.0.0":
        return _LAN_CLIENT_NETWORKS
    address = _parse_host_address(host)
    if address is None:
        return (_LOOPBACK_NETWORK,)
    if address in _LOOPBACK_NETWORK:
        return (_LOOPBACK_NETWORK,)
    if address in _USB_NETWORK:
        return (_USB_NETWORK, _LOOPBACK_NETWORK)
    return _LAN_CLIENT_NETWORKS


def _validate_host(host: str) -> None:
    if host in ("localhost", "0.0.0.0"):
        return
    address = _parse_host_address(host)
    if address is None or not any(address in network for network in _ALLOWED_HOST_NETWORKS):
        raise ValueError(
            f"Unsupported web UI host: {host!r}. Use 127.0.0.1, localhost, "
            "0.0.0.0, or a private, loopback, or link-local IPv4 address"
        )


def _is_secret(path: tuple[str, ...]) -> bool:
    return any(part.lower() in _SECRET_NAMES for part in path)


def _flatten_settings(data: dict, prefix: tuple[str, ...] = ()):
    for key, value in data.items():
        path = prefix + (key,)
        if isinstance(value, dict):
            yield from _flatten_settings(value, path)
        else:
            yield path, value


def _iter_sections(data: dict, prefix: tuple[str, ...] = ()):
    """Yield (section path, scalar fields) for each TOML table, in file order."""
    scalars = []
    children = []
    for key, value in data.items():
        if isinstance(value, dict):
            children.append((key, value))
        else:
            scalars.append((prefix + (key,), value))
    if scalars:
        yield prefix, scalars
    for key, value in children:
        yield from _iter_sections(value, prefix + (key,))


def _display_value(value) -> str:
    if isinstance(value, list):
        return str(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _digest_equal(left, right) -> bool:
    return hmac.compare_digest(str(left).encode("utf-8"), str(right).encode("utf-8"))


def _table(data: dict, *keys: str) -> dict:
    current = data
    for key in keys:
        if not isinstance(current, dict):
            return {}
        current = current.get(key)
    return current if isinstance(current, dict) else {}


def _web_auth_enabled(data: dict) -> bool:
    value = _table(data, "ui", "web").get("auth", False)
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return bool(value)


def _basic_credentials(data: dict) -> tuple[str, str]:
    web = _table(data, "ui", "web")
    auth = _table(data, "main", "auth")
    username = web["username"] if "username" in web and web["username"] is not None else auth.get("username", "")
    password = web["password"] if "password" in web and web["password"] is not None else auth.get("password", "")
    return str(username), str(password)


def _request_authorized(header: str | None, data: dict) -> bool:
    if not _web_auth_enabled(data):
        return True
    if not header:
        return False
    scheme, _, rest = header.strip().partition(" ")
    scheme = scheme.lower()
    rest = rest.strip()
    if scheme == "basic":
        try:
            decoded = base64.b64decode(rest, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            return False
        username, separator, password = decoded.partition(":")
        if not separator:
            return False
        expected_user, expected_password = _basic_credentials(data)
        return _digest_equal(username, expected_user) and _digest_equal(password, expected_password)
    if scheme == "bearer":
        expected = str(_table(data, "main", "auth").get("token", "") or "")
        if not rest or not expected or expected == "change-me":
            return False
        return _digest_equal(rest, expected)
    return False


def _comment_index(text: str) -> int | None:
    in_string = None
    escape = False
    for index, char in enumerate(text):
        if in_string:
            if in_string == '"' and char == chr(92) and not escape:
                escape = True
                continue
            if char == in_string and not escape:
                in_string = None
            escape = False
            continue
        if char in ('"', "'"):
            in_string = char
        elif char == "#":
            return index
    return None


def _bracket_delta(text: str) -> int:
    depth = 0
    in_string = None
    escape = False
    for char in text:
        if in_string:
            if in_string == '"' and char == chr(92) and not escape:
                escape = True
                continue
            if char == in_string and not escape:
                in_string = None
            escape = False
            continue
        if char in ('"', "'"):
            in_string = char
        elif char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
    return depth


def _rewrite_toml(original: str, new_data: dict) -> str:
    """Update changed values in place so comments and unchanged formatting stay."""
    if tomllib is None:
        raise RuntimeError("The local web UI requires Python 3.11 or later")
    old_data = tomllib.loads(original)
    old_values = {".".join(path): value for path, value in _flatten_settings(old_data)}
    new_values = {".".join(path): value for path, value in _flatten_settings(new_data)}
    changed = {
        field: new_values[field]
        for field in new_values
        if field in old_values and old_values[field] != new_values[field]
    }
    if not changed:
        return original

    lines = original.splitlines(keepends=True)
    output = []
    section: tuple[str, ...] = ()
    index = 0
    seen = set()
    key_pattern = re.compile(r"^(\s*)([A-Za-z0-9_-]+)(\s*=\s*)(.*)$")

    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        comment_at = _comment_index(stripped)
        header_source = stripped if comment_at is None else stripped[:comment_at].strip()
        if header_source.startswith("[") and header_source.endswith("]") and not header_source.startswith("[["):
            section = tuple(part.strip() for part in header_source[1:-1].split(".") if part.strip())
            output.append(line)
            index += 1
            continue

        match = key_pattern.match(line.rstrip("\r\n"))
        if not match or stripped.startswith("#"):
            output.append(line)
            index += 1
            continue

        indent, key, equals, remainder = match.groups()
        field = ".".join(section + (key,))
        value_and_comment = remainder
        end = index
        depth = _bracket_delta(value_and_comment.split("#", 1)[0] if _comment_index(value_and_comment) is None else value_and_comment[:_comment_index(value_and_comment)])
        while depth > 0 and end + 1 < len(lines):
            end += 1
            value_and_comment += lines[end]
            comment_at = _comment_index(lines[end])
            piece = lines[end] if comment_at is None else lines[end][:comment_at]
            depth += _bracket_delta(piece)

        if field not in changed:
            output.extend(lines[index:end + 1])
            index = end + 1
            continue

        seen.add(field)
        block = "".join(lines[index:end + 1])
        newline = "\n"
        if block.endswith("\r\n"):
            newline = "\r\n"
        elif block.endswith("\n"):
            newline = "\n"
        else:
            newline = ""
        comment = ""
        last = lines[end].rstrip("\r\n")
        comment_at = _comment_index(last)
        if comment_at is not None:
            comment = "  " + last[comment_at:].rstrip()
        output.append(f"{indent}{key}{equals}{_toml_value(changed[field])}{comment}{newline}")
        index = end + 1

    missing = [field for field in changed if field not in seen]
    if missing:
        raise ValueError("could not update configuration fields: " + ", ".join(missing))

    rewritten = "".join(output)
    if tomllib.loads(rewritten) != new_data:
        raise ValueError("saved configuration did not match the submitted values")
    return rewritten


def _parse_value(value: str, current):
    if isinstance(current, bool):
        return value.lower() == "true"
    if isinstance(current, int) and not isinstance(current, bool):
        return int(value)
    if isinstance(current, float):
        return float(value)
    if isinstance(current, list):
        parsed = ast.literal_eval(value)
        if not isinstance(parsed, list):
            raise ValueError("expected a list")
        return parsed
    return value


def _toml_value(value) -> str:
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, str):
        escaped_val = (
            value.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
            .replace("\r", "\\r")
            .replace("\t", "\\t")
        )
        return f'"{escaped_val}"'
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    return str(value)


def _dump_toml(data: dict) -> str:
    lines = []

    def write_table(table: dict, path: tuple[str, ...] = ()) -> None:
        if path:
            lines.append(f"[{'.'.join(path)}]")
        for key, value in table.items():
            if not isinstance(value, dict):
                lines.append(f"{key} = {_toml_value(value)}")
        for key, value in table.items():
            if isinstance(value, dict):
                if lines:
                    lines.append("")
                write_table(value, path + (key,))

    write_table(data)
    return "\n".join(lines) + "\n"


def _set_value(data: dict, path: tuple[str, ...], value) -> None:
    target = data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value


INTERACTION_KINDS = frozenset({"feed", "play", "care", "talk", "rest"})
_INTERACTION_MESSAGES = {
    "feed": "Fed Loki!",
    "play": "Played with Loki!",
    "care": "Cared for Loki!",
    "talk": "Talked to Loki!",
    "rest": "Loki rested!",
}
# FEED / PLAY are owned by plugins/pet_actions.py when it is running; the
# other kinds go straight to the dragon.
PET_ACTION_KINDS = ("feed", "play")
# Newest-N cap on the queued pet action lists so a hammering client cannot
# grow shared_state["pet_actions"] / ["pet_actions_queue"] without bound.
PET_ACTIONS_QUEUE_LIMIT = 64
_DRAGON_STATUS_KEYS = (
    "stage",
    "level",
    "xp",
    "xp_next",
    "mood",
    "hunger",
    "water",
    "interactions",
)


def _read_cpu_temp():
    """Return CPU temperature in degrees Celsius, or None when unavailable."""
    try:
        raw = Path("/sys/class/thermal/thermal_zone0/temp").read_text(encoding="utf-8").strip()
        return round(int(raw) / 1000.0, 1)
    except (OSError, ValueError):
        return None


def _read_cpu_load():
    """Return the 1-minute load average as a percentage of available CPUs."""
    try:
        load = os.getloadavg()[0]
    except (OSError, AttributeError):
        return None
    cpus = os.cpu_count() or 1
    return round(min(100.0, (load / cpus) * 100.0), 1)


def _read_ram():
    """Return (used/total text, used percent) from /proc/meminfo, or (None, None)."""
    try:
        values = {}
        with open("/proc/meminfo", encoding="utf-8") as meminfo:
            for line in meminfo:
                parts = line.split()
                if len(parts) >= 2 and parts[0] in ("MemTotal:", "MemAvailable:"):
                    values[parts[0]] = int(parts[1])
        total_kb = values.get("MemTotal:")
        available_kb = values.get("MemAvailable:")
        if not total_kb or available_kb is None:
            return None, None
        used_kb = max(0, total_kb - available_kb)
        text = f"{used_kb / 1024:.0f} / {total_kb / 1024:.0f} MB"
        return text, round(used_kb / total_kb * 100.0, 1)
    except (OSError, ValueError):
        return None, None


def read_system_metrics() -> dict:
    """Collect live Linux system readings, leaving missing values as None."""
    ram, ram_pct = _read_ram()
    return {
        "cpu_temp": _read_cpu_temp(),
        "cpu_load": _read_cpu_load(),
        "ram": ram,
        "ram_pct": ram_pct,
    }



_PLUGIN_METADATA_TABLES = {"loaders", "security"}
_PLUGIN_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def _plugin_enabled(table: dict) -> bool:
    value = table.get("enabled", False)
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return bool(value)


def _plugin_files(directories) -> set[str]:
    names = set()
    for directory in directories:
        path = Path(directory)
        if not path.is_dir():
            continue
        for py in path.glob("*.py"):
            if py.name == "__init__.py" or py.stem.startswith("_"):
                continue
            names.add(py.stem)
    return names


def _insert_plugin_enabled(original: str, name: str, enabled: bool) -> str:
    """Add an enabled key or a plugin table without rewriting the rest of the file."""
    header = f"[main.plugins.{name}]"
    lines = original.splitlines(keepends=True)
    section_index = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        comment_at = _comment_index(stripped)
        header_source = stripped if comment_at is None else stripped[:comment_at].strip()
        if header_source == header:
            section_index = index
            break
    assignment = f"enabled = {'true' if enabled else 'false'}\n"
    if section_index is None:
        prefix = original if original.endswith("\n") or not original else original + "\n"
        if prefix and not prefix.endswith("\n\n"):
            prefix += "\n"
        return prefix + header + "\n" + assignment
    insert_at = section_index + 1
    lines.insert(insert_at, assignment)
    return "".join(lines)


def _insert_display_scene(original: str, value: str) -> str | None:
    """Insert scene = "..." at the end of the [plugins.display] table."""
    lines = original.splitlines(keepends=True)
    section_index = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        comment_at = _comment_index(stripped)
        header = stripped if comment_at is None else stripped[:comment_at].strip()
        if header == "[plugins.display]":
            section_index = index
            break
    if section_index is None:
        return None
    insert_at = len(lines)
    for index in range(section_index + 1, len(lines)):
        stripped = lines[index].strip()
        comment_at = _comment_index(stripped)
        header = stripped if comment_at is None else stripped[:comment_at].strip()
        if header.startswith("[") and header.endswith("]"):
            insert_at = index
            break
    newline = "\r\n" if lines and lines[0].endswith("\r\n") else "\n"
    if insert_at > 0 and not lines[insert_at - 1].endswith("\n"):
        lines[insert_at - 1] += newline
    lines.insert(insert_at, f"scene = {_toml_value(value)}{newline}")
    return "".join(lines)

# Tools view: every engine and plugin is shown as RUN, FALLBACK, OPTIONAL or
# HW (attached ESP32). The raw supervisor states are translated here so the
# page never has to print its own "missing"/"unconfigured" wording.
_RUN_ENGINE_STATES = frozenset({"running", "ok", "idle", "waiting", "restarting", "pending"})
_HW_ENGINES = frozenset({"marauder"})
_OPTIONAL_ENGINES = frozenset({"wpa_sec", "onlinehashcrack"})
_RESTART_COMMAND = "sudo systemctl restart loki"
# Curated overrides only. Every other engine's fix command (metasploit
# included) is derived from plugins/capture_engines.py - fix_cmd first, then
# install - so adding an engine there gives it a web fix command automatically.
# tests/test_provision_engines.py asserts these keys and the derived catalog
# match the 15 engine ids in capture_engines.ENGINES.
_FIXED_INSTALL_COMMANDS = {
    "wifite2": (
        "sudo apt-get install -y wifite || (sudo git clone --depth 1 "
        "https://github.com/kimocoder/wifite2 /opt/wifite2 && printf "
        "'#!/bin/sh\\nexec python3 /opt/wifite2/wifite.py \"$@\"\\n' | "
        "sudo tee /usr/local/bin/wifite2 >/dev/null && "
        "sudo chmod +x /usr/local/bin/wifite2)"
    ),
    "airgeddon": (
        "sudo git clone --depth 1 https://github.com/v1s1t0r1sh3r3/airgeddon /opt/airgeddon "
        "&& sudo ln -sf /opt/airgeddon/airgeddon.sh /usr/local/bin/airgeddon"
    ),
    "marauder": "git clone --depth 1 https://github.com/justcallmekoko/ESP32Marauder",
    "gps": "sudo apt install gpsd gpsd-clients",
}
_OPTIONAL_FIXES = {
    "wpa_sec": (
        "sudo sed -i '/\\[plugins.capture_engines.engines.wpa_sec\\]/,/^\\[/ "
        "s/api_key = \"\"/api_key = \"YOUR_WPA_SEC_KEY\"/' config.toml && sudo systemctl restart loki"
    ),
    "onlinehashcrack": (
        "sudo sed -i '/\\[plugins.capture_engines.engines.onlinehashcrack\\]/,/^\\[/ "
        "s/email = \"\"/email = \"you@example.com\"/' config.toml && sudo systemctl restart loki"
    ),
}
_SAFE_STATUS_WORDS = {"missing": "fallback", "unconfigured": "optional"}
_SAFE_SUMMARY_KEYS = {"missing": "standin", "unconfigured": "optional"}
_WORD_SCRUB = (
    (re.compile(r"\bmissing\b", re.IGNORECASE), "stand-in"),
    (re.compile(r"\bunconfigured\b", re.IGNORECASE), "local"),
)
_ENGINE_SPEC_CACHE: dict | None = None


def _scrub_words(value) -> str:
    text = str(value)
    for pattern, replacement in _WORD_SCRUB:
        text = pattern.sub(replacement, text)
    return text


def _engine_specs() -> dict:
    """Engine catalog (summary, binaries, install) from capture_engines."""
    global _ENGINE_SPEC_CACHE
    if _ENGINE_SPEC_CACHE is not None:
        return _ENGINE_SPEC_CACHE
    engines = None
    try:
        from plugins.capture_engines import ENGINES as engines
    except Exception:
        try:
            import importlib.util

            path = Path(__file__).resolve().parent / "plugins" / "capture_engines.py"
            spec = importlib.util.spec_from_file_location("_loki_capture_engines_catalog", path)
            if spec is not None and spec.loader is not None:
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                engines = module.ENGINES
        except Exception:
            engines = None
    catalog = {}
    for item in engines or ():
        name = getattr(item, "name", None)
        if not isinstance(name, str) or not name:
            continue
        catalog[name] = {
            "name": name,
            "summary": str(getattr(item, "summary", "") or ""),
            "binaries": [str(binary) for binary in (getattr(item, "binaries", ()) or ())],
            "mode": str(getattr(item, "mode", "") or ""),
            "kind": str(getattr(item, "kind", "") or ""),
            "install": str(getattr(item, "install", "") or ""),
            "fix_cmd": str(getattr(item, "fix_cmd", "") or ""),
        }
    if catalog:
        _ENGINE_SPEC_CACHE = catalog
    return catalog


def _engine_ids() -> list[str]:
    """Engine ids in catalog order (straight from capture_engines.ENGINES)."""
    return list(_engine_specs())


def _hardware_engine_ids() -> frozenset:
    """Hardware-only engines: manifest kind == hardware plus the known set."""
    derived = {
        name for name, spec in _engine_specs().items()
        if str(spec.get("kind") or "").lower() == "hardware"
    }
    return frozenset(derived) | _HW_ENGINES


def _optional_engine_ids() -> frozenset:
    """Cloud-optional engines: manifest kind cloud-optional/optional plus the known set."""
    derived = {
        name for name, spec in _engine_specs().items()
        if str(spec.get("kind") or "").lower() in ("cloud-optional", "optional", "cloud")
    }
    return frozenset(derived) | _OPTIONAL_ENGINES


def _format_uptime(seconds) -> str:
    try:
        total = max(0, int(seconds))
    except (TypeError, ValueError):
        return "—"
    days, remainder = divmod(total, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, secs = divmod(remainder, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def _engine_detail(engine: dict) -> str:
    for key in ("detail", "reason"):
        value = engine.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    result = engine.get("last_result")
    if isinstance(result, dict):
        for key in ("detail", "message"):
            value = result.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    elif isinstance(result, str) and result.strip():
        return result.strip()
    error = engine.get("last_error")
    if isinstance(error, str) and error.strip():
        return error.strip()
    return ""


def _clean_fix_command(text: str) -> str:
    """"cmd (or alternative)" -> "cmd" so the first one-step fix is shown."""
    value = str(text or "").strip()
    if " (or " in value:
        value = value.split(" (or ", 1)[0].strip()
    return value


def _engine_install_command(name: str, engine: dict, spec: dict | None) -> str:
    if name in _FIXED_INSTALL_COMMANDS:
        return _FIXED_INSTALL_COMMANDS[name]
    spec = spec or {}
    install = str(spec.get("install") or engine.get("install") or "").strip()
    if install.startswith("apt "):
        return "sudo " + install
    # Non-apt engines (metasploit, wifite2, mimikatz, ...) carry a one-step fix_cmd in
    # capture_engines.py; fall back to the install string when they do not.
    fix_cmd = _clean_fix_command(spec.get("fix_cmd") or "")
    if fix_cmd:
        return fix_cmd
    if install:
        if install.startswith("http"):
            return f"sudo apt install {name}"
        if " or " in install:
            return install.split(" or ", 1)[0].strip()
        return install
    if spec and (spec.get("mode") == "helper" or not spec.get("binaries")):
        return _RESTART_COMMAND
    return f"sudo apt install {name}"


def _engine_fix_catalog() -> dict:
    """name -> one-step fix command for every engine id in the live catalog."""
    return {
        name: _engine_install_command(name, {}, spec)
        for name, spec in _engine_specs().items()
    }


def _safe_status_code(raw: str) -> str:
    return _SAFE_STATUS_WORDS.get(raw.lower(), raw)


def _engine_tool_row(name: str, engine: dict, spec: dict | None = None) -> dict:
    engine = engine if isinstance(engine, dict) else {}
    spec = spec if isinstance(spec, dict) else (_engine_specs().get(name) or {})
    raw = str(engine.get("status") or "").strip().lower()
    kind = str(engine.get("kind") or "").strip().lower()
    detail = _engine_detail(engine)
    summary = str(engine.get("summary") or spec.get("summary") or "").strip()
    provided_fix = str(engine.get("fix_command") or engine.get("fix") or "").strip()
    install_cmd = provided_fix or _engine_install_command(name, engine, spec)
    binaries = spec.get("binaries") or []
    optional_engine = name in _optional_engine_ids() or kind in ("cloud-optional", "optional", "cloud")
    hardware_engine = name in _hardware_engine_ids() or kind == "hardware"
    row = {
        "name": name,
        "kind": "engine",
        "mode": str(engine.get("mode") or spec.get("mode") or "engine"),
        "summary": summary or name,
        "status": _safe_status_code(raw),
        "pid": engine.get("pid"),
    }
    if hardware_engine and raw not in _RUN_ENGINE_STATES:
        row.update(
            state="HW",
            reason=_scrub_words(detail)
            or "ESP32 Marauder board not attached (Flipper Zero WiFi devboard on /dev/ttyUSB0) — built-in capture path still runs",
            fix=_scrub_words(install_cmd or _FIXED_INSTALL_COMMANDS["marauder"]),
        )
        return row
    if raw in _RUN_ENGINE_STATES:
        if raw == "running":
            reason = f"running · pid {engine.get('pid')}" if engine.get("pid") else "running"
            if detail:
                reason = f"{reason} · {detail}"
        else:
            reason = detail or raw
        row.update(state="RUN", reason=_scrub_words(reason or "active"), fix=_scrub_words(install_cmd or _RESTART_COMMAND))
        return row
    if optional_engine and raw in ("", "unconfigured", "degraded", "disabled"):
        row.update(
            state="OPTIONAL",
            reason=_scrub_words(detail) or "works locally — add a key/email to turn on cloud upload",
            fix=_scrub_words(provided_fix or _OPTIONAL_FIXES.get(name, _RESTART_COMMAND)),
        )
        return row
    if raw == "hardware":
        row.update(
            state="HW",
            reason=_scrub_words(detail) or "ESP32 Marauder board not attached (Flipper Zero WiFi devboard on /dev/ttyUSB0)",
            fix=_scrub_words(install_cmd or _FIXED_INSTALL_COMMANDS["marauder"]),
        )
        return row
    if raw == "degraded":
        row.update(
            state="FALLBACK",
            reason=_scrub_words(detail) or "built-in stand-in active",
            fix=_scrub_words(install_cmd or _RESTART_COMMAND),
        )
        return row
    if not raw:
        row.update(
            state="FALLBACK",
            reason=_scrub_words(detail) or "built-in stand-in active — engine has not reported a status yet",
            fix=_scrub_words(install_cmd or _RESTART_COMMAND),
        )
        return row
    if raw == "missing":
        binaries_text = "/".join(binaries) if binaries else name
        row.update(
            state="FALLBACK",
            reason=_scrub_words(detail) or f"built-in stand-in active — {binaries_text} not on PATH",
            fix=_scrub_words(install_cmd),
        )
        return row
    if "requests is not installed" in detail.lower():
        row.update(
            state="FALLBACK",
            reason=_scrub_words(detail),
            fix="sudo apt install python3-requests && sudo systemctl restart loki",
        )
        return row
    if raw == "disabled":
        row.update(
            state="FALLBACK",
            reason=_scrub_words(detail) or "disabled in config — built-in stand-in active",
            fix=_scrub_words(install_cmd or _RESTART_COMMAND),
        )
        return row
    row.update(
        state="FALLBACK",
        reason=_scrub_words(detail) or f"{_scrub_words(raw)} — built-in stand-in active",
        fix=_scrub_words(install_cmd if raw in ("error", "failed", "exited", "stopped") else _RESTART_COMMAND),
    )
    return row


def _tools_summary(rows) -> dict:
    counts = {"RUN": 0, "FALLBACK": 0, "OPTIONAL": 0, "HW": 0}
    for row in rows:
        state = row.get("state")
        if state in counts:
            counts[state] += 1
    return {
        "total": len(rows),
        "run": counts["RUN"],
        "fallback": counts["FALLBACK"],
        "optional": counts["OPTIONAL"],
        "hw": counts["HW"],
    }


def _safe_engine_state(engine: dict) -> dict:
    out = {}
    for key, value in engine.items():
        if key == "status" and isinstance(value, str):
            out[key] = _safe_status_code(value)
        else:
            out[key] = value
    return out


def _safe_engine_summary(summary) -> dict:
    if not isinstance(summary, dict):
        return {}
    out = {}
    for key, value in summary.items():
        out[_SAFE_SUMMARY_KEYS.get(str(key).lower(), str(key))] = value
    return out


def _safe_tools_state(raw):
    """Sanitized copy of shared_state['tools'] (the capture_engines interface)."""
    if not isinstance(raw, dict):
        return None
    items = []
    for item in raw.get("items") or []:
        if not isinstance(item, dict):
            continue
        cleaned = {}
        for key, value in item.items():
            if isinstance(value, str):
                cleaned[key] = _scrub_words(value)
            else:
                cleaned[key] = value
        items.append(cleaned)
    out = {"updated": raw.get("updated"), "summary": _safe_engine_summary(raw.get("summary")), "items": items}
    return out


def _json_safe(value, _depth: int = 0):
    """JSON-safe copy of a shared_state block (plain types only, NaN/inf dropped)."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return value
    if _depth >= 4:
        return None
    if isinstance(value, dict):
        return {
            str(key): _json_safe(item, _depth + 1)
            for key, item in value.items()
            if isinstance(key, (str, int))
        }
    if isinstance(value, (list, tuple)):
        return [_json_safe(item, _depth + 1) for item in list(value)[:64]]
    return None


def _safe_companion_state(value) -> dict:
    """shared_state["companion"] / ["companions"] as a plain JSON dict (or {})."""
    cleaned = _json_safe(value)
    return cleaned if isinstance(cleaned, dict) else {}


def _safe_flipper_state(value) -> dict:
    """shared_state["flipper"] as a plain JSON dict ({} when absent or junk)."""
    cleaned = _json_safe(value)
    return cleaned if isinstance(cleaned, dict) else {}


def _safe_flipper_events(value) -> list:
    """shared_state["flipper_events"] as a JSON-safe list (newest last)."""
    if not isinstance(value, (list, tuple)):
        return []
    events = []
    for entry in list(value)[-32:]:
        cleaned = _json_safe(entry)
        if cleaned is not None:
            events.append(cleaned)
    return events


def _tool_row_from_shared(item: dict) -> dict | None:
    """Translate one shared_state['tools']['items'] row into a tools row."""
    if not isinstance(item, dict) or not item.get("name"):
        return None
    name = str(item["name"]).strip()
    if not name:
        return None
    kind = str(item.get("kind") or "engine").strip().lower()
    if kind not in ("engine", "plugin"):
        kind = "engine"
    category = str(item.get("category") or "").strip().lower()
    raw_status = str(item.get("status") or "").strip().lower()
    raw_state = str(item.get("state") or "").strip().upper()
    state = {"RUN": "RUN", "HW": "HW", "DEGR": "FALLBACK", "OFF": "FALLBACK"}.get(raw_state, "")
    if not state:
        if raw_status in ("running", "ok", "idle", "waiting", "restarting", "pending"):
            state = "RUN"
        elif raw_status == "hardware" or kind == "hardware":
            state = "HW"
        else:
            state = "FALLBACK"
    optional_kind = (
        kind in ("cloud-optional", "optional", "cloud")
        or category in ("optional", "cloud-optional", "cloud")
        or name in _optional_engine_ids()
    )
    if state == "FALLBACK" and optional_kind:
        state = "OPTIONAL"
    fix = str(item.get("fix_command") or item.get("fix") or item.get("install") or "").strip()
    if not fix:
        fix = _RESTART_COMMAND if kind == "plugin" else _engine_install_command(name, {}, _engine_specs().get(name))
    reason = str(item.get("reason") or item.get("detail") or "").strip()
    if not reason:
        reason = "running" if state == "RUN" else "built-in stand-in active"
    summary = str(item.get("summary") or "").strip()
    if not summary:
        summary = str(item.get("category") or "").strip() or ("plugin" if kind == "plugin" else name)
    status = raw_status or {"RUN": "running", "HW": "hardware", "OPTIONAL": "optional", "FALLBACK": "fallback"}[state]
    return {
        "name": name,
        "kind": kind,
        "mode": str(item.get("mode") or kind),
        "summary": summary,
        "status": _safe_status_code(status),
        "state": state,
        "reason": _scrub_words(reason),
        "fix": _scrub_words(fix),
    }


class ConfigWebUI:
    """Serve a CSRF-protected editor on loopback, Loki's USB network, or the LAN."""

    def __init__(self, config_path: str | Path, host: str = "127.0.0.1", port: int = 8080, shared_state: dict | None = None):
        self.config_path = Path(config_path)
        if not host or not host.strip():
            host = "127.0.0.1"
        self.host = host
        self.port = port
        self.shared_state = shared_state if shared_state is not None else {}

        _validate_host(host)
        self.client_networks = _allowed_client_networks(host)
        self.client_network = self.client_networks[0]

        self.csrf_token = secrets.token_urlsafe(32)
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.krawl_map_source = None
        # Live screen mirror: any object with frame_png() -> bytes | None
        # (LokiUI), wired by main.py after the compositor is built.
        self.screen_source: object | None = None
        self.theme_switcher = None
        self.scene_switcher = None
        self._started_at = time.time()
        self._stats_cache: dict = {}

    def set_screen_source(self, source: object | None) -> None:
        self.screen_source = source

    def set_theme_switcher(self, fn) -> None:
        self.theme_switcher = fn

    def set_scene_switcher(self, fn) -> None:
        self.scene_switcher = fn

    def _scene_switcher_fn(self):
        for candidate in (self.scene_switcher, self.shared_state.get("scene_switcher")):
            if callable(candidate):
                return candidate
        for key in ("themes_plugin", "scene_plugin"):
            plugin = self.shared_state.get(key)
            for method in ("set_scene", "switch_scene", "set_mode"):
                fn = getattr(plugin, method, None)
                if callable(fn):
                    return fn
        # main.py hands the shared LokiUI to the web UI as the screen source and
        # keeps its scene in a plain "scene" attribute read every frame.
        source = self.screen_source
        for method in ("set_scene", "switch_scene", "set_mode"):
            fn = getattr(source, method, None)
            if callable(fn):
                return fn
        if isinstance(getattr(source, "scene", None), str):
            return self._switch_screen_scene
        return None

    def _switch_screen_scene(self, name):
        """Switch the shared UI's scene live and remember it in config.toml."""
        canonical = name.strip().lower() if isinstance(name, str) else ""
        if canonical not in _SCENE_CHOICES:
            return None
        source = self.screen_source
        lock = getattr(source, "_lock", None)
        try:
            if lock is not None and hasattr(lock, "__enter__"):
                with lock:
                    source.scene = canonical
            else:
                source.scene = canonical
        except Exception:
            _logger.exception("UI scene switch failed")
            return None
        self._persist_display_scene(canonical)
        return canonical

    def _persist_display_scene(self, value: str) -> None:
        """Best-effort write of [plugins.display] scene so it survives a restart."""
        try:
            data = self._load()
        except Exception:
            _logger.debug("Could not read config before saving scene", exc_info=True)
            return
        display = _table(data, "plugins", "display")
        if not isinstance(display, dict):
            return
        if display.get("scene") == value:
            return
        try:
            if "scene" in display:
                _set_value(data, ("plugins", "display", "scene"), value)
                self._save(data)
                return
            original = self.config_path.read_text(encoding="utf-8")
            updated = _insert_display_scene(original, value)
            if updated is None:
                return
            saved = tomllib.loads(updated)
            if _table(saved, "plugins", "display").get("scene") != value:
                return
            self._write_config_text(updated)
        except Exception:
            _logger.warning("Could not save scene to %s", self.config_path, exc_info=True)

    def _screen_png(self) -> bytes | None:
        source = self.screen_source
        frame_png = getattr(source, "frame_png", None)
        if not callable(frame_png):
            return None
        try:
            return frame_png()
        except Exception:
            _logger.debug("screen frame capture failed", exc_info=True)
            return None

    def _load(self) -> dict:
        if tomllib is None:
            raise RuntimeError("The local web UI requires Python 3.11 or later")
        with self.config_path.open("rb") as config_file:
            return tomllib.load(config_file)

    def _dragon_snapshot(self) -> dict:
        plugin = self.shared_state.get("loki_animation_plugin")
        if plugin is not None:
            try:
                live = getattr(plugin, "state", None)
            except Exception:
                live = None
            if isinstance(live, dict):
                return live
        dragon = self.shared_state.get("dragon")
        if not isinstance(dragon, dict):
            dragon = self.shared_state.get("loki_animation")
        return dragon if isinstance(dragon, dict) else {}

    def _status_snapshot(self) -> dict:
        dragon = self._dragon_snapshot()
        system = self.shared_state.get("system") or {}
        if not isinstance(system, dict):
            system = {}
        plugins = self.shared_state.get("plugins") or []
        logs = self.shared_state.get("logs") or []
        if callable(logs):
            try:
                logs = logs()
            except Exception:
                logs = []
        if not isinstance(logs, list):
            logs = list(logs) if isinstance(logs, (tuple,)) else []

        live = None

        def metric(key):
            nonlocal live
            value = system.get(key)
            if value is not None:
                return value
            if live is None:
                live = read_system_metrics()
            return live.get(key)

        payload = {
            "stage": dragon.get("stage", "unknown"),
            "level": dragon.get("level", 0),
            "xp": dragon.get("xp", 0),
            "xp_next": dragon.get("xp_next", 100),
            "mood": dragon.get("mood", "unknown"),
            "hunger": dragon.get("hunger", 0),
            "water": dragon.get("water", 0),
            "interactions": dragon.get("interactions", 0),
            "cpu_temp": metric("cpu_temp"),
            "cpu_load": metric("cpu_load"),
            "ram": metric("ram"),
            "ram_pct": metric("ram_pct"),
            "plugins": plugins,
            "logs": [str(line) for line in logs],
        }
        krawl = self.shared_state.get("krawl")
        if not isinstance(krawl, dict):
            krawl = self.shared_state.get("krawl_honeypot")
        if isinstance(krawl, dict):
            payload["krawl"] = {
                "online": bool(krawl.get("online", False)),
                "total_attacks": krawl.get("total_attacks", 0),
                "honeypot_triggers": krawl.get("honeypot_triggers", 0),
                "credentials_captured": krawl.get("credentials_captured", 0),
                "attackers": krawl.get("attackers", 0),
                "last_trigger": krawl.get("last_trigger"),
                "last_error": krawl.get("last_error"),
                "alert_active": bool(krawl.get("alert_active", False)),
                "alert_message": krawl.get("alert_message", ""),
            }

        capture = self.shared_state.get("capture_engines")
        if isinstance(capture, dict):
            payload["capture_engines"] = {
                "summary": capture.get("summary", {}),
                "engines": capture.get("engines", {}),
                "cracks": capture.get("cracks", []),
            }
            clone = capture.get("mimikatz_clone")
            if isinstance(clone, dict) and clone.get("found"):
                payload["capture_engines"]["mimikatz_clone"] = clone

        pet = self.shared_state.get("pet")
        if isinstance(pet, dict) and pet:
            payload["pet"] = dict(pet)

        badusb = self.shared_state.get("badusb")
        if isinstance(badusb, dict) and badusb:
            last = badusb.get("last_result")
            current = badusb.get("current")
            payload["badusb"] = {
                "enabled": bool(badusb.get("enabled", True)),
                "armed": bool(badusb.get("armed", False)),
                "armed_until": badusb.get("armed_until"),
                "arm_remaining": badusb.get("arm_remaining", 0),
                "running": bool(badusb.get("running", False)),
                "backend": badusb.get("backend", ""),
                "payload_count": len(badusb.get("payloads") or []),
                "queue_len": len(badusb.get("queue") or []),
                "queue_active": bool(badusb.get("queue_active", False)),
                "current": (
                    {
                        "id": current.get("id"),
                        "name": current.get("name"),
                        "sent": current.get("sent", 0),
                        "total": current.get("total", 0),
                    }
                    if isinstance(current, dict)
                    else None
                ),
                "last_result": dict(last) if isinstance(last, dict) else None,
            }

        tools_state = self.shared_state.get("tools")
        if isinstance(tools_state, dict):
            payload["tools"] = _safe_tools_state(tools_state)

        brain = self.shared_state.get("a2c_brain")
        if isinstance(brain, dict):
            observation = brain.get("observation")
            payload["a2c_brain"] = {
                "current_action": brain.get("current_action", "idle"),
                "action_probs": brain.get("action_probs", {}),
                "confidence": brain.get("confidence", 0.0),
                "last_reward": brain.get("last_reward", 0.0),
                "last_value": brain.get("last_value", 0.0),
                "steps": brain.get("steps", 0),
                "learning": brain.get("learning", False),
                "source": brain.get("source", "none"),
                "hint": brain.get("hint", ""),
                "observation": observation if isinstance(observation, dict) else {},
            }

        ui = self.shared_state.get("ui")
        if isinstance(ui, dict):
            payload["ui"] = {
                "rendered": ui.get("rendered", 0),
                "renderers": ui.get("renderers", []),
                "chips": ui.get("chips", {}),
                "active_renderer": ui.get("active_renderer"),
                "status": ui.get("status", ""),
                "page": ui.get("page"),
                "pages": ui.get("pages", []),
                "scene": ui.get("scene"),
                "active_scene": ui.get("active_scene"),
                "start_page": ui.get("start_page"),
                "touch_swipe": ui.get("touch_swipe"),
                "rotate_seconds": ui.get("rotate_seconds", 0),
                "tiles": list(ui.get("tiles") or []) if isinstance(ui.get("tiles"), (list, tuple)) else [],
                "buttons": ui.get("buttons") if isinstance(ui.get("buttons"), dict) else {},
                "control_buttons": ui.get("control_buttons") if isinstance(ui.get("control_buttons"), dict) else {},
                "controls": [dict(item) for item in ui.get("controls") if isinstance(item, dict)]
                if isinstance(ui.get("controls"), (list, tuple))
                else [],
                "companion": dict(ui["companion"]) if isinstance(ui.get("companion"), dict) else None,
                "control_action": dict(ui["control_action"]) if isinstance(ui.get("control_action"), dict) else None,
                "badusb": dict(ui["badusb"]) if isinstance(ui.get("badusb"), dict) else None,
                "flipper": dict(ui["flipper"]) if isinstance(ui.get("flipper"), dict) else None,
                "last_flipper_action": dict(ui["last_flipper_action"])
                if isinstance(ui.get("last_flipper_action"), dict)
                else None,
            }

        themes = self.shared_state.get("themes")
        if isinstance(themes, dict):
            ui_block = payload.get("ui") if isinstance(payload.get("ui"), dict) else {}
            theme_scene = themes.get("scene") or ui_block.get("scene") or ""
            theme_scenes = themes.get("scenes")
            if not isinstance(theme_scenes, (list, tuple)) or not theme_scenes:
                theme_scenes = _DEFAULT_SCENE_OPTIONS
            payload["themes"] = {
                "active": themes.get("active", ""),
                "label": themes.get("label", ""),
                "available": list(themes.get("available") or []),
                "scene": theme_scene if isinstance(theme_scene, str) else "",
                "scenes": [str(item) for item in theme_scenes],
            }
        # Virtual pet + page layout: shared_state["pet"] / shared_state["pages"]
        # when a companion publishes them, else the UI's page list.
        pet = self.shared_state.get("pet")
        payload["pet"] = dict(pet) if isinstance(pet, dict) else {}
        actions = self.shared_state.get("pet_actions")
        queue = self.shared_state.get("pet_actions_queue")
        if isinstance(actions, (list, tuple)):
            payload["pet_actions"] = [dict(item) for item in actions if isinstance(item, dict)]
        elif isinstance(queue, (list, tuple)):
            payload["pet_actions"] = [dict(item) for item in queue if isinstance(item, dict)]
        else:
            payload["pet_actions"] = []
        if isinstance(queue, (list, tuple)):
            payload["pet_actions_queue"] = [dict(item) for item in queue if isinstance(item, dict)]
        else:
            payload["pet_actions_queue"] = []
        pages = self.shared_state.get("pages")
        if not isinstance(pages, (list, tuple)):
            ui_block = payload.get("ui") if isinstance(payload.get("ui"), dict) else {}
            pages = ui_block.get("pages") or []
        payload["pages"] = [str(page) for page in pages]
        # Theme companion (plugins/companions.py): shared_state["companion"] is
        # the live snapshot (name, role, line, voice, ...) and
        # shared_state["companions"] the plugin state + catalogue.  Exposed as
        # "theme_companion" because "companion" is already the dragon's
        # stage/level block in /api/stats (and the dashboard reads it there).
        payload["theme_companion"] = _safe_companion_state(self.shared_state.get("companion"))
        payload["companions"] = _safe_companion_state(self.shared_state.get("companions"))
        # A3C companion brain (plugins/companion_brain.py): actors, value,
        # advantage, updates, best and the one-line summary; {} when absent.
        payload["companion_brain"] = _safe_companion_state(
            self.shared_state.get("companion_brain")
        )
        # H4X-Tools snapshot (plugins/h4x_tools.py): clone, catalog, last action
        # and the auto-run queue/progress; {} when the plugin is absent.
        payload["h4x_tools"] = _safe_companion_state(self.shared_state.get("h4x_tools"))
        # Flipper Zero bridge (plugins/flipper.py): the live snapshot plus the
        # recent event feed; {} / [] when no plugin is publishing them.
        payload["flipper"] = _safe_flipper_state(self.shared_state.get("flipper"))
        payload["flipper_events"] = _safe_flipper_events(
            self.shared_state.get("flipper_events")
        )
        return payload

    def _tool_engine_rows(self, engines) -> list[dict]:
        specs = _engine_specs()
        raw = engines if isinstance(engines, dict) else {}
        names = list(specs)
        for name in raw:
            if isinstance(name, str) and name not in names:
                names.append(name)
        names.sort(key=str.lower)
        rows = []
        for name in names:
            state = raw.get(name)
            if not isinstance(state, dict):
                state = {}
            rows.append(_engine_tool_row(name, state, specs.get(name)))
        return rows

    def _plugin_tool_rows(self, loaded, catalog=None, shared_plugins=None) -> list[dict]:
        if catalog is None:
            try:
                catalog = self._plugin_catalog()
            except Exception:
                _logger.debug("plugin catalog unavailable for stats", exc_info=True)
                catalog = []
        shared_plugins = shared_plugins if isinstance(shared_plugins, dict) else {}
        loaded_map: dict[str, str] = {}
        if isinstance(loaded, list):
            for item in loaded:
                if isinstance(item, dict) and item.get("name"):
                    loaded_map[str(item["name"])] = str(item.get("status") or "active")
        port = self.port or 8082
        rows = []
        seen = set()
        for item in catalog:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            name = str(item["name"])
            seen.add(name)
            shared_row = shared_plugins.get(name)
            if isinstance(shared_row, dict):
                row = dict(shared_row)
                if loaded_map.get(name) in ("active", "ok", "running", "idle") and row.get("state") != "RUN":
                    row.update(
                        state="RUN",
                        status=loaded_map[name],
                        reason=f"loaded · {loaded_map[name]}",
                        fix=row.get("fix") or _RESTART_COMMAND,
                    )
                rows.append(row)
                continue
            enabled = bool(item.get("enabled"))
            has_file = bool(item.get("has_file"))
            loaded_status = loaded_map.get(name)
            toggle_fix = (
                f"curl -s -X POST http://127.0.0.1:{port}/api/plugins/toggle "
                f"-H 'Content-Type: application/json' -d '{{\"plugin\": \"{name}\", \"enabled\": true}}'"
            )
            row = {
                "name": name,
                "kind": "plugin",
                "mode": "plugin",
                "summary": "plugin",
                "status": "",
            }
            if loaded_status in ("active", "ok", "running", "idle"):
                row.update(state="RUN", status=loaded_status, reason=f"loaded · {loaded_status}", fix=_RESTART_COMMAND)
            elif loaded_status is not None:
                row.update(
                    state="FALLBACK",
                    status=loaded_status,
                    reason=f"loaded but reporting {loaded_status} — built-in fallback active",
                    fix=_RESTART_COMMAND,
                )
            elif enabled and not has_file:
                row.update(
                    state="FALLBACK",
                    status="enabled",
                    reason="enabled in config but no plugin file on disk — built-in plugin set covers this slot",
                    fix="cd /opt/loki && git pull --ff-only && sudo systemctl restart loki",
                )
            elif not enabled:
                row.update(
                    state="FALLBACK",
                    status="off",
                    reason="turned off in config — built-in plugin set covers this slot",
                    fix=toggle_fix,
                )
            else:
                row.update(
                    state="FALLBACK",
                    status="configured",
                    reason="enabled in config but not loaded by the running app — restart to load it",
                    fix=_RESTART_COMMAND,
                )
            rows.append(row)
        for name in sorted(loaded_map):
            if name in seen:
                continue
            status = loaded_map[name]
            running = status in ("active", "ok", "running", "idle")
            rows.append(
                {
                    "name": name,
                    "kind": "plugin",
                    "mode": "plugin",
                    "summary": "plugin",
                    "status": status,
                    "state": "RUN" if running else "FALLBACK",
                    "reason": f"loaded · {status}" if running else f"loaded but reporting {status} — built-in fallback active",
                    "fix": _RESTART_COMMAND,
                }
            )
        for name, shared_row in shared_plugins.items():
            if name in seen or not isinstance(shared_row, dict):
                continue
            rows.append(dict(shared_row))
        rows.sort(key=lambda row: row["name"].lower())
        return rows

    def _stats_status(self) -> dict:
        """Read the live status, waiting briefly for the main loop's UI state.

        main.py clears and rebuilds shared_state every frame and assigns the
        "ui" block last, so a snapshot taken mid-frame can miss it. The last
        complete ui/themes/krawl/a2c_brain/capture blocks are also cached in
        _stats_snapshot so a request never flickers to empty values.
        """
        status = self._status_snapshot()
        if isinstance(status.get("ui"), dict):
            return status
        live_loop = "system" in self.shared_state or "plugins" in self.shared_state
        deadline = time.monotonic() + (0.6 if live_loop else 0.0)
        while time.monotonic() < deadline:
            time.sleep(0.01)
            candidate = self._status_snapshot()
            if isinstance(candidate.get("ui"), dict):
                return candidate
        return status

    def _stats_snapshot(self) -> dict:
        status = self._stats_status()
        cache = self._stats_cache
        for key in (
            "ui", "themes", "a2c_brain", "krawl", "capture_engines", "tools",
            "theme_companion", "companions", "flipper", "flipper_events",
        ):
            value = status.get(key)
            if value:
                cache[key] = value
            elif key in cache:
                status[key] = cache[key]
        try:
            catalog = self._plugin_catalog()
        except Exception:
            _logger.debug("plugin catalog unavailable for stats", exc_info=True)
            catalog = []
        loaded_plugins = status.get("plugins") if isinstance(status.get("plugins"), list) else []
        capture = status.get("capture_engines") if isinstance(status.get("capture_engines"), dict) else {}
        shared_tools = status.get("tools") if isinstance(status.get("tools"), dict) else None
        shared_engine_rows: dict[str, dict] = {}
        shared_plugin_rows: dict[str, dict] = {}
        if isinstance(shared_tools, dict):
            for item in shared_tools.get("items") or []:
                row = _tool_row_from_shared(item) if isinstance(item, dict) else None
                if row is None:
                    continue
                target = shared_engine_rows if row["kind"] == "engine" else shared_plugin_rows
                target[row["name"]] = row
        engine_rows = self._tool_engine_rows(capture.get("engines"))
        if shared_engine_rows:
            merged_engines = []
            for row in engine_rows:
                merged_engines.append(shared_engine_rows.get(row["name"], row))
            known = {row["name"] for row in engine_rows}
            for name, row in shared_engine_rows.items():
                if name not in known:
                    merged_engines.append(row)
            merged_engines.sort(key=lambda row: row["name"].lower())
            engine_rows = merged_engines
        plugin_rows = self._plugin_tool_rows(loaded_plugins, catalog, shared_plugin_rows)
        tool_rows = engine_rows + plugin_rows

        now = time.time()
        started = getattr(self, "_started_at", now)
        uptime_seconds = max(0, int(now - started))
        system_state = self.shared_state.get("system")
        if not isinstance(system_state, dict):
            system_state = {}
        override_seconds = system_state.get("uptime_seconds")
        if (
            isinstance(override_seconds, (int, float))
            and not isinstance(override_seconds, bool)
            and override_seconds >= 0
        ):
            uptime_seconds = int(override_seconds)
        uptime_text = _format_uptime(uptime_seconds)
        if isinstance(system_state.get("uptime"), str) and system_state["uptime"].strip():
            uptime_text = system_state["uptime"].strip()

        companion = {
            "stage": status.get("stage", "unknown"),
            "level": status.get("level", 0),
            "xp": status.get("xp", 0),
            "xp_next": status.get("xp_next", 100),
            "mood": status.get("mood", "unknown"),
            "hunger": status.get("hunger", 0),
            "water": status.get("water", 0),
            "interactions": status.get("interactions", 0),
        }

        raw_themes = self.shared_state.get("themes")
        raw_themes = raw_themes if isinstance(raw_themes, dict) else {}
        themes_status = status.get("themes") if isinstance(status.get("themes"), dict) else {}
        ui_status = status.get("ui") if isinstance(status.get("ui"), dict) else {}
        scene_value = (
            raw_themes.get("scene")
            or raw_themes.get("mode")
            or self.shared_state.get("scene")
            or ui_status.get("scene")
            or ui_status.get("active_scene")
            or ""
        )
        if isinstance(scene_value, dict):
            scene_value = scene_value.get("active") or scene_value.get("name") or ""
        scene_value = str(scene_value or "").strip()
        scene_options = (
            raw_themes.get("scenes")
            or raw_themes.get("scene_options")
            or self.shared_state.get("scene_options")
            or []
        )
        if isinstance(scene_options, dict):
            scene_options = list(scene_options.keys())
        scene_options = [str(item) for item in scene_options] if isinstance(scene_options, (list, tuple)) else []
        if not scene_options:
            scene_options = list(_DEFAULT_SCENE_OPTIONS)

        chips_raw = ui_status.get("chips")
        if isinstance(chips_raw, dict):
            chips = [{"name": str(key), "text": str(value)} for key, value in chips_raw.items()]
        elif isinstance(chips_raw, list):
            chips = [item for item in chips_raw if isinstance(item, dict)]
        else:
            chips = []
        renderers = ui_status.get("renderers")
        pages = ui_status.get("pages")
        ui = {
            "rendered": ui_status.get("rendered", 0),
            "renderers": list(renderers) if isinstance(renderers, (list, tuple)) else [],
            "chips": chips_raw if isinstance(chips_raw, dict) else {},
            "active_renderer": ui_status.get("active_renderer"),
            "status": ui_status.get("status", ""),
            "rotate_seconds": ui_status.get("rotate_seconds", 0),
            "page": ui_status.get("page"),
            "pages": list(pages) if isinstance(pages, (list, tuple)) else [],
            "scene": ui_status.get("scene"),
            "active_scene": ui_status.get("active_scene"),
            "start_page": ui_status.get("start_page"),
            "touch_swipe": ui_status.get("touch_swipe"),
            "tiles": list(ui_status.get("tiles") or []) if isinstance(ui_status.get("tiles"), (list, tuple)) else [],
            "buttons": ui_status.get("buttons") if isinstance(ui_status.get("buttons"), dict) else {},
            "control_buttons": ui_status.get("control_buttons") if isinstance(ui_status.get("control_buttons"), dict) else {},
            "controls": [dict(item) for item in ui_status.get("controls") if isinstance(item, dict)]
            if isinstance(ui_status.get("controls"), (list, tuple))
            else [],
            "companion": dict(ui_status["companion"]) if isinstance(ui_status.get("companion"), dict) else None,
            "control_action": dict(ui_status["control_action"]) if isinstance(ui_status.get("control_action"), dict) else None,
            "badusb": dict(ui_status["badusb"]) if isinstance(ui_status.get("badusb"), dict) else None,
            "flipper": dict(ui_status["flipper"]) if isinstance(ui_status.get("flipper"), dict) else None,
            "last_flipper_action": dict(ui_status["last_flipper_action"])
            if isinstance(ui_status.get("last_flipper_action"), dict)
            else None,
        }

        raw_engines = capture.get("engines")
        safe_engines = {}
        if isinstance(raw_engines, dict):
            for name, state in raw_engines.items():
                if isinstance(state, dict):
                    safe_engines[str(name)] = _safe_engine_state(state)

        a2c_brain = status.get("a2c_brain")
        krawl = status.get("krawl")
        logs = status.get("logs")
        return {
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "uptime_seconds": uptime_seconds,
            "uptime": uptime_text,
            "system": {
                "cpu_temp": status.get("cpu_temp"),
                "cpu_load": status.get("cpu_load"),
                "ram": status.get("ram"),
                "ram_pct": status.get("ram_pct"),
                "uptime": uptime_text,
                "uptime_seconds": uptime_seconds,
            },
            "companion": companion,
            # Theme companion (plugins/companions.py) — the dragon block above
            # keeps the legacy "companion" key the dashboard already reads.
            "theme_companion": status.get("theme_companion") if isinstance(status.get("theme_companion"), dict) else {},
            "companions": status.get("companions") if isinstance(status.get("companions"), dict) else {},
            "stage": companion["stage"],
            "level": companion["level"],
            "xp": companion["xp"],
            "xp_next": companion["xp_next"],
            "mood": companion["mood"],
            "hunger": companion["hunger"],
            "water": companion["water"],
            "interactions": companion["interactions"],
            "a2c_brain": a2c_brain if isinstance(a2c_brain, dict) else {},
            "krawl": krawl if isinstance(krawl, dict) else {},
            "themes": {
                "active": themes_status.get("active", ""),
                "label": themes_status.get("label", ""),
                "available": list(themes_status.get("available") or [])
                if isinstance(themes_status.get("available"), (list, tuple))
                else [],
                "scene": scene_value,
                "scenes": scene_options,
            },
            "scene": {
                "active": scene_value,
                "options": scene_options,
                "renderer": ui.get("active_renderer") or "",
            },
            "capture_engines": {
                "summary": _safe_engine_summary(capture.get("summary")),
                "engines": safe_engines,
                "cracks": list(capture.get("cracks") or []) if isinstance(capture.get("cracks"), (list, tuple)) else [],
                "mimikatz_clone": (
                    capture.get("mimikatz_clone")
                    if isinstance(capture.get("mimikatz_clone"), dict)
                    and capture.get("mimikatz_clone", {}).get("found")
                    else {}
                ),
            },
            "plugins": loaded_plugins,
            "plugin_catalog": catalog if isinstance(catalog, list) else [],
            "plugin_health": plugin_rows,
            "tools": {
                "engines": engine_rows,
                "plugins": plugin_rows,
                "summary": _tools_summary(tool_rows),
            },
            "tools_state": _safe_tools_state(shared_tools) or {},
            "flipper": status.get("flipper") if isinstance(status.get("flipper"), dict) else {},
            "flipper_events": (
                list(status.get("flipper_events") or [])
                if isinstance(status.get("flipper_events"), (list, tuple))
                else []
            ),
            "ui": ui,
            "chips": chips,
            "logs": [str(line) for line in logs] if isinstance(logs, list) else [],
        }

    def _krawl_map_snapshot(self) -> dict:
        source = self.krawl_map_source or self.shared_state.get("krawl_map")
        if not callable(source):
            return {"enabled": False, "online": False, "entries": [], "error": "", "version": 0}
        try:
            snapshot = source()
        except Exception:
            _logger.debug("Reading the Krawl map failed", exc_info=True)
            return {"enabled": True, "online": False, "entries": [], "error": "Map unavailable", "version": 0}
        return snapshot if isinstance(snapshot, dict) else {"enabled": False, "online": False, "entries": []}

    # -- BadUSB page API (plugins/badusb.py) --------------------------------

    _BADUSB_POST_ACTIONS = {
        "/api/badusb/arm": "arm",
        "/api/badusb/disarm": "disarm",
        "/api/badusb/run": "run",
        "/api/badusb/run-queue": "run_queue",
        "/api/badusb/stop": "stop",
        "/api/badusb/queue": "enqueue",
        "/api/badusb/queue/remove": "dequeue",
        "/api/badusb/queue/clear": "clear_queue",
        "/api/badusb/payloads": "save",
        "/api/badusb/payloads/delete": "delete",
    }

    def _badusb_command(self):
        """The badusb plugin's command(action, payload) callable, when published."""
        shared = getattr(self, "shared_state", None)
        if not isinstance(shared, dict):
            return None
        hook = shared.get("badusb_command")
        if callable(hook):
            return hook
        plugin = shared.get("badusb_plugin")
        hook = getattr(plugin, "command", None)
        return hook if callable(hook) else None

    def _badusb_snapshot(self) -> dict:
        hook = self._badusb_command()
        if hook is not None:
            try:
                result = hook("state", {})
            except Exception:
                _logger.debug("Reading BadUSB state failed", exc_info=True)
                result = None
            if isinstance(result, dict) and isinstance(result.get("state"), dict):
                return result["state"]
        shared = getattr(self, "shared_state", None)
        raw = shared.get("badusb") if isinstance(shared, dict) else None
        if isinstance(raw, dict):
            return raw
        return {
            "enabled": False,
            "armed": False,
            "can_run": False,
            "running": False,
            "backend": "unavailable",
            "payloads": [],
            "history": [],
            "error": "badusb plugin is not running",
        }

    def _badusb_post(self, action: str, payload: dict):
        hook = self._badusb_command()
        if hook is None:
            return HTTPStatus.SERVICE_UNAVAILABLE, {
                "ok": False,
                "code": "unavailable",
                "error": "badusb plugin is not running",
            }
        try:
            result = hook(action, payload if isinstance(payload, dict) else {})
        except Exception:
            _logger.exception("badusb command failed")
            return HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": "badusb command failed"}
        if not isinstance(result, dict):
            result = {"ok": bool(result)}
        if result.get("ok"):
            return HTTPStatus.OK, result
        status = {
            "unknown_payload": HTTPStatus.NOT_FOUND,
            "not_found": HTTPStatus.NOT_FOUND,
            "not_queued": HTTPStatus.NOT_FOUND,
            "busy": HTTPStatus.CONFLICT,
            "queue_full": HTTPStatus.CONFLICT,
            "not_running": HTTPStatus.CONFLICT,
            "disabled": HTTPStatus.SERVICE_UNAVAILABLE,
            "unavailable": HTTPStatus.SERVICE_UNAVAILABLE,
        }.get(result.get("code"), HTTPStatus.BAD_REQUEST)
        return status, result

    def _badusb_payloads(self, query) -> dict:
        """Filtered payload-library view for GET /api/badusb/payloads.

        Query keys: q (substring over id/name/description/category/tags),
        category (exact; "none" matches uncategorized), tag (exact),
        source (bundled|user), valid (1|0), limit (int).
        """
        state = self._badusb_snapshot()
        payloads = [item for item in (state.get("payloads") or []) if isinstance(item, dict)]
        params = query if isinstance(query, dict) else {}

        def first(key):
            value = params.get(key)
            if isinstance(value, (list, tuple)):
                value = value[0] if value else ""
            return str(value or "").strip()

        q = first("q").lower()
        category = first("category").lower()
        tag = first("tag").lower()
        source = first("source").lower()
        valid = first("valid").lower()
        uncategorized = category in ("none", "uncategorized", "other")
        if uncategorized:
            category = ""
        items = []
        for item in payloads:
            item_category = str(item.get("category") or "").lower()
            if uncategorized:
                if item_category and item_category != "general":
                    continue
            elif category and item_category != category:
                continue
            item_tags = [str(value).lower() for value in (item.get("tags") or [])]
            if tag and tag not in item_tags:
                continue
            if source and str(item.get("source") or "").lower() != source:
                continue
            if valid in ("1", "true", "yes") and item.get("valid") is False:
                continue
            if valid in ("0", "false", "no") and item.get("valid") is not False:
                continue
            if q:
                haystack = " ".join(
                    [
                        str(item.get("id", "")),
                        str(item.get("name", "")),
                        str(item.get("title", "")),
                        str(item.get("description", "")),
                        str(item.get("category", "")),
                        str(item.get("os", "")),
                        str(item.get("risk", "")),
                        str(item.get("requires", "")),
                        str(item.get("usage", "")),
                        " ".join(str(value) for value in (item.get("tags") or [])),
                    ]
                ).lower()
                if q not in haystack:
                    continue
            items.append(item)
        limit_raw = first("limit")
        if limit_raw:
            try:
                limit = int(limit_raw)
            except ValueError:
                limit = 0
            if limit > 0:
                items = items[:limit]
        all_tags = []
        for item in payloads:
            for value in item.get("tags") or []:
                if value not in all_tags:
                    all_tags.append(value)
        queue = [item for item in (state.get("queue") or []) if isinstance(item, dict)]
        return {
            "ok": True,
            "count": len(items),
            "total": len(payloads),
            "categories": list(state.get("categories") or []),
            "tags": sorted(all_tags),
            "payloads": items,
            "queue": queue,
            "queue_len": len(queue),
            "queue_active": bool(state.get("queue_active", False)),
        }

    # -- Flipper Zero API (plugins/flipper.py) ------------------------------

    def _flipper_action_hook(self):
        """shared_state["flipper_action"](action, ...) when the plugin is up."""
        shared = getattr(self, "shared_state", None)
        if not isinstance(shared, dict):
            return None
        hook = shared.get("flipper_action")
        if callable(hook):
            return hook
        plugin = shared.get("flipper_plugin")
        if plugin is not None:
            for attr in ("action", "command", "run_action"):
                candidate = getattr(plugin, attr, None)
                if callable(candidate):
                    return candidate
        return None

    @staticmethod
    def _call_flipper_hook(hook, action, payload=None, source="api"):
        """Call the hook with source= when it accepts one (and payload)."""
        try:
            parameters = inspect.signature(hook).parameters
        except (TypeError, ValueError):
            parameters = {}
        var_kw = any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in parameters.values()
        )
        kwargs = {}
        source_param = parameters.get("source")
        if var_kw or (
            source_param is not None and source_param.kind is not inspect.Parameter.POSITIONAL_ONLY
        ):
            kwargs["source"] = source
        payload_param = parameters.get("payload")
        needs_payload = payload is not None or (
            payload_param is not None and payload_param.default is inspect.Parameter.empty
        )
        if needs_payload and (
            var_kw
            or (payload_param is not None and payload_param.kind is not inspect.Parameter.POSITIONAL_ONLY)
        ):
            kwargs["payload"] = payload if payload is not None else {}
        return hook(action, **kwargs)

    def _flipper_queue_items(self) -> list:
        shared = getattr(self, "shared_state", None)
        queue = shared.get("flipper_queue") if isinstance(shared, dict) else None
        if not isinstance(queue, (list, tuple)):
            return []
        items = []
        for entry in list(queue)[-32:]:
            cleaned = _json_safe(entry)
            if cleaned is not None:
                items.append(cleaned)
        return items

    def _flipper_snapshot(self) -> dict:
        """GET /api/flipper: snapshot + events + actions + queue + hook state."""
        shared = getattr(self, "shared_state", None)
        shared = shared if isinstance(shared, dict) else {}
        state = _safe_flipper_state(shared.get("flipper"))
        events = _safe_flipper_events(shared.get("flipper_events"))
        if not events and isinstance(state.get("events"), (list, tuple)):
            events = _safe_flipper_events(state.get("events"))
        queue = self._flipper_queue_items()
        hook = self._flipper_action_hook() is not None
        return {
            "ok": True,
            "flipper": state,
            "events": events,
            "actions": [{"id": name, "label": label} for name, label in FLIPPER_ACTIONS],
            "queue": queue,
            "queue_len": len(queue),
            "hook": hook,
            "connected": bool(state.get("connected")) if state else False,
            "via": "hook" if hook else "queue",
        }

    def _flipper_action(self, action, payload=None, source="api"):
        """Run one Flipper action through the hook, else queue it (202)."""
        name = str(action or "").strip().lower()
        if not name or len(name) > 32 or any(ch in name for ch in " \t\r\n"):
            return HTTPStatus.BAD_REQUEST, {
                "ok": False,
                "error": "action is required",
                "actions": [action_id for action_id, _label in FLIPPER_ACTIONS],
            }
        hook = self._flipper_action_hook()
        if hook is not None:
            try:
                result = self._call_flipper_hook(hook, name, payload, source=source)
            except Exception:
                _logger.exception("flipper action failed")
                return HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "ok": False, "action": name, "error": "flipper action failed",
                }
            if isinstance(result, dict):
                body = dict(_json_safe(result) or {})
            elif isinstance(result, str):
                body = {"message": result}
            elif result is None:
                body = {}
            else:
                body = {"ok": bool(result)}
            body["ok"] = bool(body.get("ok", True))
            body["action"] = name
            body["source"] = source
            body["via"] = "hook"
            body["result"] = _json_safe(result) if isinstance(result, (dict, list)) else None
            message = body.get("message")
            if not isinstance(message, str) or not message.strip():
                body["message"] = f"{name} sent"
            status = HTTPStatus.OK if body["ok"] else HTTPStatus.BAD_REQUEST
            return status, body
        shared = getattr(self, "shared_state", None)
        if not isinstance(shared, dict):
            return HTTPStatus.SERVICE_UNAVAILABLE, {
                "ok": False, "action": name, "error": "shared state unavailable",
            }
        queue = shared.get("flipper_queue")
        if not isinstance(queue, list):
            queue = []
            try:
                shared["flipper_queue"] = queue
            except Exception:
                return HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "ok": False, "action": name, "error": "flipper queue unavailable",
                }
        entry = {"action": name, "ts": time.time(), "source": source}
        if payload is not None:
            entry["payload"] = _json_safe(payload)
        queue.append(entry)
        return HTTPStatus.ACCEPTED, {
            "ok": True,
            "queued": True,
            "action": name,
            "source": source,
            "via": "queue",
            "message": f"{name} queued",
            "queue_len": len(queue),
        }

    def _flipper_post(self, payload):
        """POST /api/flipper/action body: {action, payload?, source?}."""
        data = payload if isinstance(payload, dict) else {}
        action = data.get("action")
        if not isinstance(action, str) or not action.strip():
            return HTTPStatus.BAD_REQUEST, {
                "ok": False,
                "error": "action is required",
                "actions": [action_id for action_id, _label in FLIPPER_ACTIONS],
            }
        extra = data.get("payload")
        source = data.get("source")
        source = str(source).strip()[:16] if isinstance(source, str) and source.strip() else "api"
        return self._flipper_action(action.strip(), extra, source=source)

    def _interact_handler(self):
        handler = self.shared_state.get("interact_handler")
        if callable(handler):
            return handler
        plugin = self.shared_state.get("loki_animation_plugin")
        if plugin is None:
            candidate = self.shared_state.get("loki_animation")
            if candidate is not None and callable(getattr(candidate, "interact", None)):
                plugin = candidate
        if plugin is not None and callable(getattr(plugin, "interact", None)):
            return plugin.interact
        return None

    def _pet_action_hook(self):
        """The pet_actions plugin's synchronous callable, when published."""
        shared = getattr(self, "shared_state", None)
        if not isinstance(shared, dict):
            return None
        hook = shared.get("pet_action")
        return hook if callable(hook) else None

    def _call_pet_action(self, action: str):
        """Run FEED/PLAY through pet_actions; None when there is no hook."""
        hook = self._pet_action_hook()
        if hook is None:
            return None
        try:
            result = hook(action)
        except Exception:
            _logger.exception("pet_action hook failed")
            return None
        if isinstance(result, dict) and result.get("ok", True):
            return result
        return None

    @staticmethod
    def _trim_pet_log(entries: list) -> None:
        overflow = len(entries) - PET_ACTIONS_QUEUE_LIMIT
        if overflow > 0:
            del entries[:overflow]

    def record_pet_action(self, action: str) -> dict:
        """Queue {"action": action, "ts": time.time()} for the pet_actions plugin.

        Fallback used when no shared_state["pet_action"] callable is published
        (plugin disabled or not started yet): the entry is appended to
        shared_state["pet_actions"] when that is a list (or missing) and to the
        shared_state["pet_actions_queue"] log; both are trimmed to the newest
        PET_ACTIONS_QUEUE_LIMIT entries.  Safe no-op when shared_state is
        missing: the entry is still returned so POST /api/pet/feed and
        POST /api/pet/play always answer 200.
        """
        entry = {"action": str(action), "ts": time.time()}
        shared = getattr(self, "shared_state", None)
        if isinstance(shared, dict):
            actions = shared.get("pet_actions")
            if isinstance(actions, list):
                actions.append(entry)
                self._trim_pet_log(actions)
            elif actions is None:
                shared["pet_actions"] = [entry]
            queue = shared.get("pet_actions_queue")
            if not isinstance(queue, list):
                queue = []
                shared["pet_actions_queue"] = queue
            queue.append(entry)
            self._trim_pet_log(queue)
        return entry

    def apply_pet_action(self, action: str) -> dict:
        """POST /api/pet/feed|play: apply now through pet_actions, else queue.

        With the pet_actions plugin running (shared_state["pet_action"] is
        callable) the action is applied synchronously and the reply is the
        plugin's result: {ok, action, ts, source, xp_gained, message, fed,
        plays, pet}.  Without the hook the queue-only reply {ok, action, ts}
        is returned, exactly as before.
        """
        result = self._call_pet_action(action)
        if result is not None:
            payload = dict(result)
            payload["ok"] = True
            payload["action"] = str(payload.get("action") or action)
            ts = payload.get("ts")
            if not isinstance(ts, (int, float)) or isinstance(ts, bool):
                payload["ts"] = time.time()
            return payload
        entry = self.record_pet_action(action)
        return {"ok": True, "action": entry["action"], "ts": entry["ts"]}

    def _pet_interaction_payload(self, kind: str, result: dict) -> dict:
        """Build the /api/interact reply for a feed/play handled by pet_actions."""
        live = self._dragon_snapshot()
        pet = result.get("pet")
        pet = dict(pet) if isinstance(pet, dict) else {}
        if not pet:
            shared_pet = self.shared_state.get("pet")
            pet = dict(shared_pet) if isinstance(shared_pet, dict) else {}
        companion = {}
        for key in _DRAGON_STATUS_KEYS:
            if key in live:
                companion[key] = live[key]
            elif key in pet:
                companion[key] = pet[key]
        payload = {"ok": True, "kind": kind}
        payload.update(companion)
        message = result.get("message")
        if isinstance(message, str) and message.strip():
            payload["message"] = message
        else:
            payload["message"] = _INTERACTION_MESSAGES.get(kind, kind)
        xp_gained = result.get("xp_gained")
        if isinstance(xp_gained, (int, float)) and not isinstance(xp_gained, bool):
            payload["xp_gained"] = xp_gained
        for key in ("fed", "plays", "source"):
            if key in result:
                payload[key] = result[key]
        payload["dragon"] = companion
        if pet:
            payload["pet"] = pet
        return payload

    def _perform_interaction(self, kind: str):
        """Run a companion interaction. Returns (status, payload)."""
        if kind not in INTERACTION_KINDS:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid interaction"}
        # FEED / PLAY go through pet_actions (shared_state["pet_action"]) so
        # the dashboard buttons bump pet fed/plays, relay to the dragon once
        # and pay the A2C brain's pet reward.  The dragon handler is only the
        # fallback when no pet_actions plugin is published.
        if kind in PET_ACTION_KINDS:
            pet_result = self._call_pet_action(kind)
            if pet_result is not None:
                return HTTPStatus.OK, self._pet_interaction_payload(kind, pet_result)
        handler = self._interact_handler()
        if handler is None:
            return HTTPStatus.SERVICE_UNAVAILABLE, {
                "ok": False,
                "error": "dragon plugin is not attached",
            }
        try:
            result = handler(kind)
        except ValueError:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid interaction"}
        except Exception:
            _logger.exception("Companion interaction failed")
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "ok": False,
                "error": "interaction failed",
            }
        if result is None:
            return HTTPStatus.SERVICE_UNAVAILABLE, {
                "ok": False,
                "error": "dragon plugin is not ready",
            }
        if not isinstance(result, dict):
            result = {}

        live = self._dragon_snapshot()
        companion = {}
        for key in _DRAGON_STATUS_KEYS:
            if key in result:
                companion[key] = result[key]
            elif key in live:
                companion[key] = live[key]
        payload = {"ok": True, "kind": kind}
        payload.update(companion)
        if "message" in result:
            payload["message"] = result["message"]
        else:
            payload["message"] = _INTERACTION_MESSAGES.get(kind, kind)
        if "xp_gained" in result:
            payload["xp_gained"] = result["xp_gained"]
        payload["dragon"] = companion
        return HTTPStatus.OK, payload


    def _plugin_directories(self, data: dict) -> list[Path]:
        directories = [Path(__file__).resolve().parent / "plugins", Path.cwd() / "plugins"]
        plugins = _table(data, "main", "plugins")
        configured = plugins.get("directory")
        if isinstance(configured, str) and configured.strip():
            directories.append(Path(configured).expanduser())
        custom = _table(data, "main").get("custom_plugins")
        if isinstance(custom, str) and custom.strip():
            directories.append(Path(custom).expanduser())
        unique = []
        seen = set()
        for directory in directories:
            key = str(directory)
            if key not in seen:
                seen.add(key)
                unique.append(directory)
        return unique

    def _plugin_catalog(self, data: dict | None = None) -> list[dict]:
        if data is None:
            data = self._load()
        tables = _table(data, "main", "plugins")
        configured = {}
        for name, value in tables.items():
            if name in _PLUGIN_METADATA_TABLES or not isinstance(value, dict):
                continue
            configured[name] = value
        files = _plugin_files(self._plugin_directories(data))
        top_plugins = _table(data, "plugins")
        names = sorted(set(configured) | files, key=str.lower)
        catalog = []
        for name in names:
            table = configured.get(name)
            enabled = _plugin_enabled(table) if isinstance(table, dict) else False
            top = top_plugins.get(name)
            # The loader reads [plugins.<name>] for most plugins. Prefer that
            # table when it has an enabled flag, so the card matches what runs.
            if isinstance(top, dict) and "enabled" in top and name != "krawl_honeypot":
                enabled = _plugin_enabled(top)
            if name == "krawl_honeypot":
                if isinstance(table, dict) and table.get("enabled") is False:
                    enabled = False
                if isinstance(top, dict) and top.get("enabled") is False:
                    enabled = False
            catalog.append(
                {
                    "name": name,
                    "enabled": enabled,
                    "has_file": name in files,
                    "in_config": name in configured or isinstance(top, dict),
                }
            )
        return catalog

    def _write_config_text(self, contents: str) -> None:
        fd, temporary_path = tempfile.mkstemp(
            dir=self.config_path.parent, prefix=f".{self.config_path.name}.", suffix=".tmp"
        )
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as temporary:
                temporary.write(contents)
            os.replace(temporary_path, self.config_path)
        except Exception:
            if os.path.exists(temporary_path):
                os.unlink(temporary_path)
            raise

    def _toggle_plugin(self, name: str, enabled=None) -> dict:
        if not isinstance(name, str) or not _PLUGIN_NAME.match(name) or name in _PLUGIN_METADATA_TABLES:
            raise ValueError("invalid plugin")
        data = self._load()
        catalog = {item["name"]: item for item in self._plugin_catalog(data)}
        if name not in catalog:
            raise KeyError(name)
        current = catalog[name]["enabled"]
        if enabled is None:
            target = not current
        elif isinstance(enabled, bool):
            target = enabled
        else:
            raise ValueError("enabled must be true or false")
        original = self.config_path.read_text(encoding="utf-8")
        tables = _table(data, "main", "plugins")
        table = tables.get(name)
        top_table = _table(data, "plugins").get(name)
        if (
            name != "krawl_honeypot"
            and isinstance(top_table, dict)
            and "enabled" in top_table
        ):
            updated = data
            _set_value(updated, ("plugins", name, "enabled"), target)
            if isinstance(table, dict) and "enabled" in table:
                _set_value(updated, ("main", "plugins", name, "enabled"), target)
            self._save(updated)
        elif isinstance(table, dict) and "enabled" in table:
            updated = data
            _set_value(updated, ("main", "plugins", name, "enabled"), target)
            self._save(updated)
        else:
            contents = _insert_plugin_enabled(original, name, target)
            parsed = tomllib.loads(contents)
            plugin_table = _table(parsed, "main", "plugins").get(name)
            if not isinstance(plugin_table, dict) or _plugin_enabled(plugin_table) != target:
                raise ValueError("could not update plugin")
            self._write_config_text(contents)
        refreshed = {item["name"]: item for item in self._plugin_catalog()}
        result = refreshed[name]
        return {"ok": True, "plugin": result, **result}

    def _save(self, data: dict) -> None:
        if self.config_path.exists():
            original = self.config_path.read_text(encoding="utf-8")
            contents = _rewrite_toml(original, data) if original.strip() else _dump_toml(data)
        else:
            contents = _dump_toml(data)
        fd, temporary_path = tempfile.mkstemp(
            dir=self.config_path.parent, prefix=f".{self.config_path.name}.", suffix=".tmp"
        )
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as temporary:
                temporary.write(contents)
            os.replace(temporary_path, self.config_path)
        except Exception:
            if os.path.exists(temporary_path):
                os.unlink(temporary_path)
            raise

    def _page(self, message: str = "", data: dict | None = None, search_query: str = "") -> str:
        if data is None:
            data = self._load()
        snapshot = json.dumps(
            {".".join(path): _toml_value(value) for path, value in _flatten_settings(data)}
        )
        sections = []
        for section, fields in _iter_sections(data):
            title = ".".join(section) if section else "top level"
            heading = f"[{title}]" if section else title
            rows = []
            for path, value in fields:
                field = ".".join(path)
                escaped_field = html.escape(field, quote=True)
                label = html.escape(path[-1])
                search = html.escape(f"{heading} {field} {path[-1]}", quote=True)
                if isinstance(value, bool):
                    control = (
                        f'<select name="{escaped_field}" id="{escaped_field}">'
                        f'<option value="true"{" selected" if value else ""}>true</option>'
                        f'<option value="false"{" selected" if not value else ""}>false</option>'
                        "</select>"
                    )
                elif _is_secret(path):
                    control = (
                        f'<div class="secret-row">'
                        f'<input type="password" name="{escaped_field}" id="{escaped_field}" '
                        f'value="{html.escape(_display_value(value), quote=True)}" '
                        f'autocomplete="off" spellcheck="false">'
                        f'<button type="button" class="toggle-secret" data-target="{escaped_field}">Show</button>'
                        f'</div>'
                    )
                else:
                    control = (
                        f'<input type="text" name="{escaped_field}" id="{escaped_field}" '
                        f'value="{html.escape(_display_value(value), quote=True)}">'
                    )
                rows.append(
                    f'<div class="config-field" data-search="{search}">'
                    f'<label for="{escaped_field}">{label}</label>'
                    f'<div class="control">{control}</div>'
                    f'</div>'
                )
            sections.append(
                f'<section class="card config-section" data-section="{html.escape(heading, quote=True)}">'
                f'<h2>{html.escape(heading)}</h2>'
                + "".join(rows)
                + "</section>"
            )
        notice = f'<p class="notice" role="status">{html.escape(message)}</p>' if message else ""
        return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Loki configuration</title>
<style>
body {{ background: #0a0a0a; color: #e0e0e0; font-family: system-ui, sans-serif; margin: 0; }}
.wrap {{ max-width: 960px; margin: 0 auto; padding: 1rem; }}
header {{ display: flex; justify-content: space-between; align-items: center; gap: 1rem; margin-bottom: 1.25rem; padding-bottom: 1rem; border-bottom: 1px solid #374151; }}
h1 {{ font-size: 1.5rem; font-weight: 600; margin: 0; }}
a {{ color: #4ade80; text-decoration: none; }}
a:hover {{ text-decoration: underline; }}
.card {{ background: #161616; border: 1px solid #333; border-radius: 8px; padding: 1rem; margin-bottom: 1rem; }}
h2 {{ font-size: 1.05rem; margin: 0 0 0.75rem; color: #4ade80; }}
.config-field {{ display: grid; grid-template-columns: minmax(8rem, 16rem) 1fr; gap: 0.75rem; align-items: center; margin: 0.45rem 0; }}
label {{ color: #d1d5db; font-size: 0.95rem; overflow-wrap: anywhere; }}
input, select {{ width: 100%; box-sizing: border-box; background: #0a0a0a; color: #e0e0e0; border: 1px solid #333; border-radius: 6px; padding: 0.45rem 0.6rem; }}
.secret-row {{ display: flex; gap: 0.5rem; align-items: center; }}
.secret-row input {{ flex: 1; }}
button {{ background: #1f2937; color: #4ade80; border: 1px solid #333; border-radius: 6px; padding: 0.45rem 0.8rem; cursor: pointer; }}
button:hover {{ background: #374151; }}
.notice {{ background: #052e16; color: #86efac; border: 1px solid #166534; border-radius: 8px; padding: 0.75rem 1rem; }}
.hint {{ color: #9ca3af; font-size: 0.9rem; }}
#config-search {{ margin: 0.75rem 0 1rem; }}
@media (max-width: 640px) {{ .config-field {{ grid-template-columns: 1fr; }} }}
</style>
</head>
<body>
<div class="wrap">
<header>
<h1>Loki configuration</h1>
<a href="/">Back to Dashboard</a>
</header>
<p class="hint">Changes are saved to {html.escape(str(self.config_path))}. Fully restart Loki to apply them.</p>
{notice}
<label for="config-search">Search settings</label>
<input id="config-search" type="search" placeholder="Filter by section or key, such as wigle, hostname, or api_key" autocomplete="off" value="{html.escape(search_query, quote=True)}">
<form method="post" action="/config">
<input type="hidden" name="csrf_token" value="{self.csrf_token}">
<input type="hidden" name="_snapshot" value="{html.escape(snapshot, quote=True)}">
{''.join(sections)}
<p><button type="submit">Save configuration</button></p>
</form>
</div>
<script>
(function () {{
    var search = document.getElementById("config-search");
    function applyFilter() {{
        var query = (search.value || "").trim().toLowerCase();
        document.querySelectorAll(".config-section").forEach(function (section) {{
            var visible = 0;
            section.querySelectorAll(".config-field").forEach(function (field) {{
                var haystack = (field.getAttribute("data-search") || "").toLowerCase();
                var show = !query || haystack.indexOf(query) !== -1;
                field.hidden = !show;
                if (show) visible += 1;
            }});
            section.hidden = visible === 0;
        }});
    }}
    search.addEventListener("input", applyFilter);
    if ((search.value || "").trim()) {{
        applyFilter();
    }}
    document.querySelectorAll(".toggle-secret").forEach(function (button) {{
        button.addEventListener("click", function () {{
            var input = document.getElementById(button.getAttribute("data-target"));
            if (!input) return;
            var hidden = input.type === "password";
            input.type = hidden ? "text" : "password";
            button.textContent = hidden ? "Hide" : "Show";
        }});
    }});
}})();
</script>
</body>
</html>"""


    def _handler(self):
        server_instance = self

        class Handler(BaseHTTPRequestHandler):
            def _is_allowed_client(self) -> bool:
                try:
                    client_address = ipaddress.ip_address(self.client_address[0])
                except ValueError:
                    return False
                if client_address.version == 6 and client_address.ipv4_mapped:
                    client_address = client_address.ipv4_mapped
                if client_address.version == 6 and client_address.is_loopback:
                    client_address = ipaddress.ip_address("127.0.0.1")
                return any(
                    client_address in network
                    for network in server_instance.client_networks
                )

            def _reject_unauthorized(self) -> None:
                body = b"Unauthorized"
                self.send_response(HTTPStatus.UNAUTHORIZED)
                self.send_header("WWW-Authenticate", 'Basic realm="Loki"')
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _is_authorized(self) -> bool:
                try:
                    data = server_instance._load()
                except Exception:
                    return False
                return _request_authorized(self.headers.get("Authorization"), data)

            def do_GET(self):
                if not self._is_allowed_client():
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                if not Handler._is_authorized(self):
                    Handler._reject_unauthorized(self)
                    return

                route = urlparse(self.path)
                if route.path in ("/api/plugins", "/api/state"):
                    try:
                        catalog = server_instance._plugin_catalog()
                    except Exception:
                        self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": "could not read plugins"})
                        return
                    if route.path == "/api/plugins":
                        self._send_json(HTTPStatus.OK, {"ok": True, "plugins": catalog})
                    else:
                        payload = server_instance._status_snapshot()
                        payload["plugin_catalog"] = catalog
                        self._send_json(HTTPStatus.OK, payload)
                    return

                if route.path == "/api/krawl/map":
                    body = json.dumps(server_instance._krawl_map_snapshot()).encode("utf-8")
                    self._send_bytes("application/json", body, "no-store")
                    return

                if route.path == "/api/krawl/land":
                    from dragon.world_land import LAND_RINGS
                    body = json.dumps({"scale": 2, "rings": LAND_RINGS}).encode("utf-8")
                    self._send_bytes("application/json", body, "private, max-age=86400")
                    return

                asset = _STATIC_ASSETS.get(route.path)
                if asset is not None:
                    name, content_type = asset
                    asset_path = Path(__file__).parent / "templates" / name
                    self._send_bytes(content_type, asset_path.read_bytes(), "no-cache")
                    return

                if route.path == "/api/status":
                    try:
                        body = json.dumps(server_instance._status_snapshot()).encode("utf-8")
                    except Exception:
                        _logger.exception("Status snapshot failed")
                        self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "status unavailable"})
                        return
                    self._send_bytes("application/json; charset=utf-8", body, "no-store")
                    return

                if route.path == "/api/stats":
                    try:
                        body = json.dumps(server_instance._stats_snapshot()).encode("utf-8")
                    except Exception:
                        _logger.exception("Stats snapshot failed")
                        self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "stats unavailable"})
                        return
                    self._send_bytes("application/json; charset=utf-8", body, "no-store")
                    return

                if route.path in ("/", "/stats", "/badusb"):
                    name = {"/": "index.html", "/stats": "stats.html", "/badusb": "badusb.html"}[route.path]
                    template_path = Path(__file__).parent / "templates" / name
                    self._send_bytes("text/html; charset=utf-8", template_path.read_bytes(), "no-cache")
                    return

                if route.path == "/api/badusb/payloads":
                    try:
                        body = json.dumps(server_instance._badusb_payloads(parse_qs(route.query))).encode("utf-8")
                    except Exception:
                        _logger.exception("BadUSB payload browse failed")
                        self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": "badusb unavailable"})
                        return
                    self._send_bytes("application/json; charset=utf-8", body, "no-store")
                    return

                if route.path == "/api/badusb":
                    try:
                        body = json.dumps(server_instance._badusb_snapshot()).encode("utf-8")
                    except Exception:
                        _logger.exception("BadUSB snapshot failed")
                        self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "badusb unavailable"})
                        return
                    self._send_bytes("application/json; charset=utf-8", body, "no-store")
                    return

                if route.path == "/api/flipper":
                    try:
                        body = json.dumps(server_instance._flipper_snapshot()).encode("utf-8")
                    except Exception:
                        _logger.exception("Flipper snapshot failed")
                        self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": "flipper unavailable"})
                        return
                    self._send_bytes("application/json; charset=utf-8", body, "no-store")
                    return

                if route.path == "/config":
                    query = parse_qs(route.query)
                    message = "Configuration saved." if query.get("saved") == ["1"] else ""
                    search_query = query.get("q", [""])[0]
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(server_instance._page(message, search_query=search_query).encode("utf-8"))
                    return

                if route.path == "/screen.png":
                    png = server_instance._screen_png()
                    if png is None:
                        self.send_response(HTTPStatus.SERVICE_UNAVAILABLE)
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        return
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(png)))
                    self.end_headers()
                    self.wfile.write(png)
                    return

                self.send_error(HTTPStatus.NOT_FOUND)

            def _send_bytes(self, content_type, body, cache_control) -> None:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", cache_control)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)

            def _send_json(self, status, payload) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _read_interaction_kind(self):
                try:
                    length = int(self.headers.get("Content-Length", "0") or "0")
                except ValueError:
                    return None
                if length < 0 or length > 4096:
                    return None
                raw = self.rfile.read(length).decode("utf-8", errors="replace") if length else ""
                content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if content_type == "application/json" or raw.lstrip().startswith("{"):
                    try:
                        data = json.loads(raw or "{}")
                    except json.JSONDecodeError:
                        return None
                    if not isinstance(data, dict):
                        return None
                    kind = data.get("kind")
                else:
                    kind = parse_qs(raw, keep_blank_values=True).get("kind", [None])[0]
                return kind if isinstance(kind, str) else None

            def do_POST(self):
                if not self._is_allowed_client():
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                if not Handler._is_authorized(self):
                    Handler._reject_unauthorized(self)
                    return

                route = urlparse(self.path)

                if route.path == "/api/theme":
                    try:
                        length = int(self.headers.get("Content-Length", "0") or "0")
                    except ValueError:
                        length = 0
                    if length < 0 or length > 4096:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid request"})
                        return
                    form = parse_qs(
                        self.rfile.read(length).decode("utf-8"), keep_blank_values=True
                    )
                    name = form.get("name", [""])[0]
                    switcher = server_instance.theme_switcher
                    switched = None
                    if callable(switcher):
                        try:
                            switched = switcher(name)
                        except Exception:
                            _logger.exception("theme switch failed")
                    if not switched:
                        plugin = getattr(switcher, "__self__", None) if callable(switcher) else None
                        payload = {"error": getattr(plugin, "last_error", None) or "unknown theme"}
                        available = list(getattr(plugin, "available", ()) or ())
                        if available:
                            payload["available"] = available
                        self._send_json(HTTPStatus.BAD_REQUEST, payload)
                        return
                    self._send_json(HTTPStatus.OK, {"active": switched})
                    return
                if route.path == "/api/scene":
                    try:
                        length = int(self.headers.get("Content-Length", "0") or "0")
                    except ValueError:
                        length = 0
                    if length < 0 or length > 4096:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid request"})
                        return
                    raw = self.rfile.read(length).decode("utf-8", errors="replace") if length else ""
                    name = ""
                    content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                    if content_type == "application/json" or raw.lstrip().startswith("{"):
                        try:
                            payload = json.loads(raw or "{}")
                        except json.JSONDecodeError:
                            payload = {}
                        if isinstance(payload, dict) and isinstance(payload.get("name"), str):
                            name = payload["name"]
                    else:
                        name = parse_qs(raw, keep_blank_values=True).get("name", [""])[0]
                    switcher = server_instance._scene_switcher_fn()
                    switched = None
                    if callable(switcher):
                        try:
                            switched = switcher(name)
                        except Exception:
                            _logger.exception("scene switch failed")
                    if not switched:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "unknown scene"})
                        return
                    self._send_json(HTTPStatus.OK, {"active": switched})
                    return
                if route.path == "/api/plugins/toggle":
                    try:
                        length = int(self.headers.get("Content-Length", "0") or "0")
                    except ValueError:
                        length = -1
                    if length < 0 or length > 4096:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid request"})
                        return
                    raw = self.rfile.read(length).decode("utf-8", errors="replace") if length else ""
                    try:
                        payload = json.loads(raw or "{}")
                    except json.JSONDecodeError:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid json"})
                        return
                    if not isinstance(payload, dict) or not isinstance(payload.get("plugin"), str):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "plugin is required"})
                        return
                    enabled = payload["enabled"] if "enabled" in payload else None
                    if enabled is not None and not isinstance(enabled, bool):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "enabled must be true or false"})
                        return
                    try:
                        result = server_instance._toggle_plugin(payload["plugin"].strip(), enabled)
                    except KeyError:
                        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "unknown plugin"})
                        return
                    except ValueError as error:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(error)})
                        return
                    except (OSError, RuntimeError, TypeError) as error:
                        self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(error)})
                        return
                    self._send_json(HTTPStatus.OK, result)
                    return

                if route.path == "/api/flipper/action":
                    try:
                        length = int(self.headers.get("Content-Length", "0") or "0")
                    except ValueError:
                        length = -1
                    if length < 0 or length > 16384:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid request"})
                        return
                    raw = self.rfile.read(length).decode("utf-8", errors="replace") if length else ""
                    payload = {}
                    if raw.lstrip().startswith("{"):
                        try:
                            parsed = json.loads(raw)
                        except json.JSONDecodeError:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid json"})
                            return
                        if isinstance(parsed, dict):
                            payload = parsed
                    elif raw:
                        form = parse_qs(raw, keep_blank_values=True)
                        payload = {key: values[0] for key, values in form.items() if values}
                    status, result = server_instance._flipper_post(payload)
                    self._send_json(status, result)
                    return

                badusb_action = ConfigWebUI._BADUSB_POST_ACTIONS.get(route.path)
                if badusb_action is not None:
                    try:
                        length = int(self.headers.get("Content-Length", "0") or "0")
                    except ValueError:
                        length = -1
                    if length < 0 or length > 65536:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid request"})
                        return
                    raw = self.rfile.read(length).decode("utf-8", errors="replace") if length else ""
                    payload = {}
                    if raw.lstrip().startswith("{"):
                        try:
                            parsed = json.loads(raw)
                        except json.JSONDecodeError:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid json"})
                            return
                        if isinstance(parsed, dict):
                            payload = parsed
                    elif raw:
                        form = parse_qs(raw, keep_blank_values=True)
                        payload = {key: values[0] for key, values in form.items() if values}
                    status, result = server_instance._badusb_post(badusb_action, payload)
                    self._send_json(status, result)
                    return

                if route.path in ("/api/pet/feed", "/api/pet/play"):
                    action = "feed" if route.path.endswith("/feed") else "play"
                    self._send_json(
                        HTTPStatus.OK,
                        server_instance.apply_pet_action(action),
                    )
                    return

                if route.path == "/api/interact":
                    kind = self._read_interaction_kind()
                    if kind is None:
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {"ok": False, "error": "invalid interaction"},
                        )
                        return
                    status, payload = server_instance._perform_interaction(kind.strip().lower())
                    self._send_json(status, payload)
                    return

                if route.path != "/config":
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return

                length = int(self.headers.get("Content-Length", "0"))
                form = parse_qs(self.rfile.read(length).decode("utf-8"), keep_blank_values=True)

                if form.get("csrf_token", [""])[0] != server_instance.csrf_token:
                    self.send_error(HTTPStatus.FORBIDDEN)
                    return

                try:
                    data = server_instance._load()
                    snapshot = json.loads(form.get("_snapshot", [""])[0])
                    if not isinstance(snapshot, dict):
                        raise ValueError("invalid configuration snapshot")
                    stale_fields = []
                    for path, current in _flatten_settings(data):
                        field = ".".join(path)
                        if field in form and snapshot.get(field) != _toml_value(current):
                            stale_fields.append(field)
                    if stale_fields:
                        self.send_response(HTTPStatus.CONFLICT)
                        self.end_headers()
                        self.wfile.write(
                            b"Configuration changed since this form was loaded; reload and try again."
                        )
                        return
                    for path, current in _flatten_settings(data):
                        field = ".".join(path)
                        if field in form:
                            _set_value(data, path, _parse_value(form[field][0], current))
                    server_instance._save(data)
                    self.send_response(HTTPStatus.SEE_OTHER)
                    self.send_header("Location", "/config?saved=1")
                    self.end_headers()
                except (ValueError, TypeError, RuntimeError) as error:
                    self.send_response(HTTPStatus.BAD_REQUEST)
                    self.end_headers()
                    self.wfile.write(str(error).encode('utf-8'))

        return Handler

    def start(self) -> None:
        ThreadingHTTPServer.allow_reuse_address = True
        candidates = [(self.host, self.port)]
        if self.host != "127.0.0.1":
            candidates.append(("127.0.0.1", self.port))
        candidates.append(("127.0.0.1", 0))
        last_error = None
        for host, port in candidates:
            try:
                server = ThreadingHTTPServer((host, port), self._handler())
            except OSError as error:
                last_error = error
                continue
            if (host, port) != (self.host, self.port):
                actual_port = server.server_address[1]
                _logger.warning(
                    "Web UI address %s:%s unavailable; falling back to %s:%d",
                    self.host,
                    self.port,
                    host,
                    actual_port,
                )
                if host == "127.0.0.1":
                    self.client_networks = (_LOOPBACK_NETWORK,)
                    self.client_network = _LOOPBACK_NETWORK
                self.host = host
            self.server = server
            break
        else:
            raise last_error
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        if self.thread:
            self.thread.join(timeout=2)
