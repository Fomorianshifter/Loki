"""Web interface for inspecting and editing Loki's TOML settings from the local
or private LAN network."""

from __future__ import annotations

import ast
import html
import ipaddress
import json
import logging
import os
import secrets
import tempfile
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

try:
    import tomllib
except ModuleNotFoundError:
    tomllib = None

_SECRET_NAMES = {"api_key", "password", "secret", "token"}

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
        elif not _is_secret(path):
            yield path, value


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

        return {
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

    def _save(self, data: dict) -> None:
        fd, temporary_path = tempfile.mkstemp(
            dir=self.config_path.parent, prefix=f".{self.config_path.name}.", suffix=".tmp"
        )
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as temporary:
                temporary.write(_dump_toml(data))
            os.replace(temporary_path, self.config_path)
        except Exception:
            if os.path.exists(temporary_path):
                os.unlink(temporary_path)
            raise

    def _page(self, message: str = "", data: dict | None = None) -> str:
        if data is None:
            data = self._load()
        snapshot = json.dumps(
            {".".join(path): _toml_value(value) for path, value in _flatten_settings(data)}
        )
        rows = []
        for path, value in _flatten_settings(data):
            field = ".".join(path)
            escaped_field = html.escape(field, quote=True)
            if isinstance(value, bool):
                control = (
                    f'<select name="{escaped_field}"><option value="true"'
                    f'{" selected" if value else ""}>true</option><option value="false"'
                    f'{" selected" if not value else ""}>false</option></select>'
                )
            else:
                control = f'<input name="{escaped_field}" value="{html.escape(str(value), quote=True)}">'
            rows.append(f"<tr><th>{escaped_field}</th><td>{control}</td></tr>")
        notice = f"<p class=\"notice\">{html.escape(message)}</p>" if message else ""
        return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Loki configuration</title>
<style>body{{font-family:sans-serif;max-width:900px;margin:2rem auto}}table{{border-collapse:collapse;width:100%}}th,td{{padding:.5rem;border-bottom:1px solid #ddd;text-align:left}}input{{width:100%;box-sizing:border-box}}.notice{{color:#075}}</style>
</head><body><h1>Loki configuration</h1>
<p><a href="/">Return to dashboard</a></p>
<p>Changes are saved to {html.escape(str(self.config_path))}. Fully restart Loki to apply them. Secrets are deliberately excluded; configure the WPA-SEC key with <code>LOKI_WPA_SEC_API_KEY</code>.</p>
{notice}<form method="post"><input type="hidden" name="csrf_token" value="{self.csrf_token}"><input type="hidden" name="_snapshot" value="{html.escape(snapshot, quote=True)}"><table>{''.join(rows)}</table><p><button type="submit">Save configuration</button></p></form></body></html>"""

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

            def do_GET(self):
                if not self._is_allowed_client():
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return

                if self.path == "/api/status":
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(
                        json.dumps(server_instance._status_snapshot()).encode("utf-8")
                    )
                    return

                if self.path == "/":
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    template_path = Path(__file__).parent / "templates" / "index.html"
                    self.wfile.write(template_path.read_bytes())
                    return

                if self.path == "/config":
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(server_instance._page().encode("utf-8"))
                    return

                self.send_error(HTTPStatus.NOT_FOUND)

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

                if self.path == "/api/interact":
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

                if self.path != "/config":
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
                    self.send_header("Location", "/config")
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
