"""Web interface for inspecting and editing Loki's TOML settings from the local
or private LAN network."""

from __future__ import annotations

import ast
import base64
import binascii
import hmac
import html
import ipaddress
import json
import logging
import os
import re
import secrets
import tempfile
import threading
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

    def set_screen_source(self, source: object | None) -> None:
        self.screen_source = source

    def set_theme_switcher(self, fn) -> None:
        self.theme_switcher = fn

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

        brain = self.shared_state.get("ai_brain")
        if isinstance(brain, dict):
            observation = brain.get("observation")
            payload["ai_brain"] = {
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
            }

        themes = self.shared_state.get("themes")
        if isinstance(themes, dict):
            payload["themes"] = {
                "active": themes.get("active", ""),
                "label": themes.get("label", ""),
                "available": list(themes.get("available") or []),
            }
        return payload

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

    def _perform_interaction(self, kind: str):
        """Run a companion interaction. Returns (status, payload)."""
        if kind not in INTERACTION_KINDS:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid interaction"}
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

                asset = _MAP_ASSETS.get(route.path)
                if asset is not None:
                    name, content_type = asset
                    asset_path = Path(__file__).parent / "templates" / name
                    self._send_bytes(content_type, asset_path.read_bytes(), "no-cache")
                    return

                if route.path == "/api/status":
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(
                        json.dumps(server_instance._status_snapshot()).encode("utf-8")
                    )
                    return

                if route.path == "/":
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    template_path = Path(__file__).parent / "templates" / "index.html"
                    self.wfile.write(template_path.read_bytes())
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

                if self.path == "/screen.png":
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
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "unknown theme"})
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
        try:
            self.server = ThreadingHTTPServer((self.host, self.port), self._handler())
        except OSError:
            if self.host == "127.0.0.1":
                raise
            self.client_networks = (_LOOPBACK_NETWORK,)
            self.client_network = _LOOPBACK_NETWORK
            _logger.warning(
                "Web UI address %s unavailable; falling back to 127.0.0.1:%d",
                self.host,
                self.port,
            )
            self.host = "127.0.0.1"
            self.server = ThreadingHTTPServer((self.host, self.port), self._handler())
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        if self.thread:
            self.thread.join(timeout=2)
