"""Tests for the local configuration web UI helpers."""

import io
import json
import tempfile
import unittest
from http import HTTPStatus
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from pathlib import Path
from urllib.parse import urlencode

from web_ui import ConfigWebUI, _flatten_settings, _parse_value


class TestConfigWebUI(unittest.TestCase):
    def _client_allowed(self, ui, client_ip):
        handler = ui._handler()
        request = type("Request", (), {})()
        request.client_address = (client_ip, 50000)
        return handler._is_allowed_client(request)

    def test_allows_all_interfaces_host(self):
        ui = ConfigWebUI("config.toml", host="0.0.0.0")
        self.assertEqual(ui.host, "0.0.0.0")
        self.assertEqual(
            [str(network) for network in ui.client_networks],
            [
                "127.0.0.0/8",
                "10.0.0.0/8",
                "172.16.0.0/12",
                "192.168.0.0/16",
                "169.254.0.0/16",
            ],
        )

    def test_allows_private_lan_hosts(self):
        for host in ("192.168.1.50", "192.168.12.168", "172.16.4.9", "10.1.2.3", "169.254.10.1"):
            with self.subTest(host=host):
                ui = ConfigWebUI("config.toml", host=host)
                self.assertEqual(ui.host, host)
                self.assertIn("192.168.0.0/16", [str(n) for n in ui.client_networks])

    def test_allows_localhost_hostname(self):
        ui = ConfigWebUI("config.toml", host="localhost")
        self.assertEqual(ui.host, "localhost")
        self.assertEqual(str(ui.client_network), "127.0.0.0/8")
        self.assertTrue(self._client_allowed(ui, "127.0.0.1"))
        self.assertFalse(self._client_allowed(ui, "192.168.1.20"))

    def test_rejects_public_and_invalid_hosts(self):
        for host in ("8.8.8.8", "1.1.1.1", "203.0.113.5", "example.com", "::1", "192.168.1.999"):
            with self.subTest(host=host):
                with self.assertRaises(ValueError):
                    ConfigWebUI("config.toml", host=host)

    def test_loopback_host_only_allows_loopback_clients(self):
        ui = ConfigWebUI("config.toml", host="127.0.0.1")
        self.assertTrue(self._client_allowed(ui, "127.0.0.1"))
        self.assertFalse(self._client_allowed(ui, "192.168.1.20"))
        self.assertFalse(self._client_allowed(ui, "10.0.0.5"))

    def test_usb_host_allows_usb_and_loopback_clients(self):
        ui = ConfigWebUI("config.toml", host="10.0.0.2")
        self.assertTrue(self._client_allowed(ui, "10.0.0.5"))
        self.assertTrue(self._client_allowed(ui, "127.0.0.1"))
        self.assertFalse(self._client_allowed(ui, "192.168.1.20"))
        self.assertFalse(self._client_allowed(ui, "8.8.8.8"))

    def test_lan_hosts_allow_private_clients_and_reject_public_clients(self):
        for host in ("0.0.0.0", "192.168.12.168", "172.20.0.4", "10.5.0.1"):
            ui = ConfigWebUI("config.toml", host=host)
            for client in (
                "127.0.0.1",
                "10.0.0.2",
                "10.200.1.1",
                "172.16.0.8",
                "172.31.255.254",
                "192.168.1.20",
                "192.168.12.50",
                "169.254.3.4",
                "::ffff:192.168.1.20",
            ):
                with self.subTest(host=host, client=client):
                    self.assertTrue(self._client_allowed(ui, client))
            for client in ("8.8.8.8", "1.1.1.1", "203.0.113.9", "not-an-ip"):
                with self.subTest(host=host, client=client):
                    self.assertFalse(self._client_allowed(ui, client))

    def test_serves_on_all_interfaces_and_rejects_public_client(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text("enabled = true\n")
            ui = ConfigWebUI(config_path, host="0.0.0.0", port=0)
            try:
                ui.start()
                self.assertEqual(ui.host, "0.0.0.0")
                self.assertEqual(ui.server.server_address[0], "0.0.0.0")
                port = ui.server.server_address[1]
                with urlopen(f"http://127.0.0.1:{port}/api/status") as response:
                    self.assertEqual(response.status, HTTPStatus.OK)

                handler = ui._handler()
                request = type("Request", (), {})()
                request.client_address = ("192.168.1.20", 50000)
                self.assertTrue(handler._is_allowed_client(request))
                request.client_address = ("8.8.8.8", 50000)
                self.assertFalse(handler._is_allowed_client(request))
            finally:
                ui.stop()

    def test_lan_bind_falls_back_to_loopback_when_address_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text("enabled = true\n")
            # 192.168.255.254 is not assigned to any interface in the test
            # environment, so binding it raises OSError.
            ui = ConfigWebUI(config_path, host="192.168.255.254", port=0)
            try:
                ui.start()
                self.assertEqual(ui.host, "127.0.0.1")
                self.assertEqual(str(ui.client_network), "127.0.0.0/8")
                self.assertEqual([str(n) for n in ui.client_networks], ["127.0.0.0/8"])
                port = ui.server.server_address[1]
                with urlopen(f"http://127.0.0.1:{port}/api/status") as response:
                    self.assertEqual(response.status, HTTPStatus.OK)
            finally:
                ui.stop()

    def test_bind_failure_falls_back_to_ephemeral_loopback_port(self):
        import web_ui as web_ui_module

        real_server = web_ui_module.ThreadingHTTPServer
        attempts = []

        class _FlakyServer:
            def __init__(self, address, handler):
                attempts.append(tuple(address))
                if len(attempts) < 3:
                    raise OSError("address unavailable")
                self._server = real_server(address, handler)

            def __getattr__(self, name):
                return getattr(self._server, name)

        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text("enabled = true\n")
            ui = ConfigWebUI(config_path, host="10.0.0.2", port=8123)
            with mock.patch.object(web_ui_module, "ThreadingHTTPServer", _FlakyServer):
                try:
                    ui.start()
                    self.assertEqual(
                        attempts,
                        [("10.0.0.2", 8123), ("127.0.0.1", 8123), ("127.0.0.1", 0)],
                    )
                    self.assertEqual(ui.host, "127.0.0.1")
                    self.assertEqual(str(ui.client_network), "127.0.0.0/8")
                    self.assertEqual(ui.port, ui.server.server_address[1])
                    self.assertNotEqual(ui.port, 8123)
                    with urlopen(f"http://127.0.0.1:{ui.port}/api/status") as response:
                        self.assertEqual(response.status, HTTPStatus.OK)
                finally:
                    ui.stop()

    def test_start_records_bound_ephemeral_port(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text("enabled = true\n")
            ui = ConfigWebUI(config_path, host="127.0.0.1", port=0)
            try:
                ui.start()
                self.assertEqual(ui.port, ui.server.server_address[1])
                self.assertGreater(ui.port, 0)
            finally:
                ui.stop()

    def test_empty_host_falls_back_to_loopback_default(self):
        ui = ConfigWebUI("config.toml", host="")
        self.assertEqual(ui.host, "127.0.0.1")
        self.assertEqual(str(ui.client_network), "127.0.0.0/8")

    def test_allows_pwnagotchi_style_usb_host(self):
        ui = ConfigWebUI("config.toml", host="10.0.0.2")
        self.assertEqual(str(ui.client_network), "10.0.0.0/24")

    def test_includes_secret_fields(self):
        fields = dict(
            _flatten_settings(
                {"plugins": {"wpa_sec": {"api_key": "do-not-display", "enabled": True}}}
            )
        )
        self.assertIn(("plugins", "wpa_sec", "api_key"), fields)
        self.assertEqual(fields[("plugins", "wpa_sec", "api_key")], "do-not-display")
        self.assertTrue(fields[("plugins", "wpa_sec", "enabled")])

    def test_status_snapshot_includes_ai_brain(self):
        ui = ConfigWebUI("config.toml")
        ui.shared_state["ai_brain"] = {
            "current_action": "scan",
            "action_probs": {"scan": 0.6, "idle": 0.4},
            "confidence": 0.6,
            "last_reward": 0.25,
            "last_value": 1.5,
            "steps": 7,
            "learning": True,
            "source": "bettercap",
            "hint": "probe for new networks",
            "observation": {"ap_count": 3},
        }
        brain = ui._status_snapshot()["ai_brain"]
        self.assertEqual(brain["current_action"], "scan")
        self.assertEqual(brain["action_probs"], {"scan": 0.6, "idle": 0.4})
        self.assertEqual(brain["steps"], 7)
        self.assertTrue(brain["learning"])
        self.assertEqual(brain["observation"], {"ap_count": 3})
        self.assertNotIn("actor_weights", brain)

        ui.shared_state["ai_brain"] = "not a dict"
        self.assertNotIn("ai_brain", ui._status_snapshot())

    def test_status_snapshot_includes_companion_brain(self):
        ui = ConfigWebUI("config.toml")
        ui.shared_state["companion_brain"] = {
            "updates": 12, "value": 1.5, "advantage": 0.25, "best": "feed",
            "top": "a3", "summary": "A3C upd 12 · best feed · top Snack 21%",
            "actors": [{"id": "a3", "name": "Snack", "weight": 0.21}],
        }
        brain = ui._status_snapshot()["companion_brain"]
        self.assertEqual(brain["updates"], 12)
        self.assertEqual(brain["best"], "feed")
        self.assertEqual(brain["actors"][0]["name"], "Snack")
        self.assertEqual(brain["summary"], "A3C upd 12 · best feed · top Snack 21%")
        ui.shared_state["companion_brain"] = "not a dict"
        self.assertEqual(ui._status_snapshot()["companion_brain"], {})

    def test_status_snapshot_exposes_the_mimikatz_clone(self):
        ui = ConfigWebUI("config.toml")
        clone = {"found": True, "path": "/opt/loki/mimikatz", "exe_rel": "x64/mimikatz.exe",
                 "launchable": True, "via": "wine", "wine": "/usr/bin/wine64"}
        ui.shared_state["capture_engines"] = {
            "summary": {"total": 15, "running": 5},
            "engines": {"mimikatz": {"state": "RUN", "clone": clone, "binary_source": "clone"}},
            "cracks": [],
            "mimikatz_clone": clone,
        }
        snap = ui._status_snapshot()["capture_engines"]
        self.assertEqual(snap["mimikatz_clone"]["exe_rel"], "x64/mimikatz.exe")
        self.assertEqual(snap["engines"]["mimikatz"]["clone"]["exe_rel"], "x64/mimikatz.exe")
        ui.shared_state["capture_engines"] = {
            "summary": {}, "engines": {}, "cracks": [], "mimikatz_clone": {"found": False},
        }
        self.assertNotIn("mimikatz_clone", ui._status_snapshot()["capture_engines"])

    def test_status_snapshot_includes_themes_and_system_fields(self):
        ui = ConfigWebUI("config.toml")
        ui.shared_state["themes"] = {
            "active": "rick_and_morty",
            "label": "Rick And Morty",
            "available": ["lair", "rick_and_morty"],
        }
        ui.shared_state["system"] = {"cpu_temp": 48.5, "cpu_load": 12.0, "ram": "100 / 4000 MB", "ram_pct": 2.5}
        snapshot = ui._status_snapshot()
        self.assertEqual(snapshot["themes"]["active"], "rick_and_morty")
        self.assertEqual(snapshot["themes"]["available"], ["lair", "rick_and_morty"])
        self.assertEqual(snapshot["cpu_temp"], 48.5)
        self.assertEqual(snapshot["ram_pct"], 2.5)
        self.assertIn("xp_next", snapshot)

    def test_serves_live_screen_png_and_theme_switch(self):
        class Source:
            def frame_png(self):
                return b"\x89PNG fake"

        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text("enabled = true\n")
            ui = ConfigWebUI(config_path, port=0)
            ui.set_screen_source(Source())
            seen = []
            ui.set_theme_switcher(lambda name: name if name == "cyber" else None)
            try:
                ui.start()
                port = ui.server.server_address[1]
                with urlopen(f"http://127.0.0.1:{port}/screen.png") as response:
                    self.assertEqual(response.headers["Content-Type"], "image/png")
                    self.assertEqual(response.read(), b"\x89PNG fake")
                request = Request(
                    f"http://127.0.0.1:{port}/api/theme",
                    data=b"name=cyber",
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
                with urlopen(request) as response:
                    self.assertEqual(json.loads(response.read()), {"active": "cyber"})
                with self.assertRaises(HTTPError) as caught:
                    urlopen(Request(
                        f"http://127.0.0.1:{port}/api/theme",
                        data=b"name=bogus",
                        headers={"Content-Type": "application/x-www-form-urlencoded"},
                    ))
                self.assertEqual(caught.exception.code, HTTPStatus.BAD_REQUEST)
            finally:
                ui.stop()

    def test_screen_endpoint_is_503_before_first_frame(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text("enabled = true\n")
            ui = ConfigWebUI(config_path, port=0)
            try:
                ui.start()
                port = ui.server.server_address[1]
                with self.assertRaises(HTTPError) as caught:
                    urlopen(f"http://127.0.0.1:{port}/screen.png")
                self.assertEqual(caught.exception.code, HTTPStatus.SERVICE_UNAVAILABLE)
            finally:
                ui.stop()

    def test_parses_existing_value_types(self):
        self.assertTrue(_parse_value("true", False))
        self.assertEqual(_parse_value("12", 1), 12)
        self.assertEqual(_parse_value("12.5", 1.0), 12.5)
        self.assertEqual(_parse_value("updated", "current"), "updated")
        self.assertEqual(_parse_value("[1, 2]", []), [1, 2])
        with self.assertRaises(ValueError):
            _parse_value("12abc", 1)
        with self.assertRaises(ValueError):
            _parse_value("12abc", 1.0)
        with self.assertRaises(ValueError):
            _parse_value("'not a list'", [])

    def test_post_rejects_invalid_csrf_without_roundtrip(self):
        ui = ConfigWebUI("config.toml")
        handler = ui._handler()
        form_body = b"csrf_token=invalid&enabled=false"
        request = type("Request", (), {})()
        request.path = "/config"
        request.headers = {"Content-Length": str(len(form_body))}
        request.rfile = io.BytesIO(form_body)
        request._is_allowed_client = lambda: True
        request.send_error = mock.Mock()

        with mock.patch.object(ui, "_load", return_value={"enabled": True}):
            with mock.patch.object(
                ui, "_save", side_effect=AssertionError("_save should not be called")
            ):
                handler.do_POST(request)

        request.send_error.assert_called_once_with(HTTPStatus.FORBIDDEN)

    def test_post_valid_csrf_updates_config_without_roundtrip(self):
        ui = ConfigWebUI("config.toml")
        handler = ui._handler()
        form_body = urlencode(
            {
                "csrf_token": ui.csrf_token,
                "_snapshot": json.dumps({"enabled": "true"}),
                "enabled": "false",
            }
        ).encode("utf-8")
        request = type("Request", (), {})()
        request.path = "/config"
        request.headers = {"Content-Length": str(len(form_body))}
        request.rfile = io.BytesIO(form_body)
        request._is_allowed_client = lambda: True
        request.send_response = mock.Mock()
        request.send_header = mock.Mock()
        request.end_headers = mock.Mock()
        request.send_error = mock.Mock()

        with mock.patch.object(ui, "_load", return_value={"enabled": True}):
            with mock.patch.object(ui, "_save") as save_mock:
                handler.do_POST(request)

        request.send_error.assert_not_called()
        request.send_response.assert_called_once_with(HTTPStatus.SEE_OTHER)
        request.send_header.assert_called_once_with("Location", "/config?saved=1")
        request.end_headers.assert_called_once()
        save_mock.assert_called_once_with({"enabled": False})

    def test_save_is_reparseable(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text("enabled = true\n")
            ui = ConfigWebUI(config_path)
            ui._save({"enabled": False})
            self.assertEqual(ui._load(), {"enabled": False})

    def test_save_escapes_newlines_in_strings(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text('value = "original"\n')
            ui = ConfigWebUI(config_path)
            value = "first line\nsecond line\rthird line\tend"
            ui._save({"value": value})
            self.assertEqual(ui._load(), {"value": value})

    def test_rejects_stale_form_values(self):
        ui = ConfigWebUI("config.toml")
        handler = ui._handler()
        form_body = urlencode(
            {
                "csrf_token": ui.csrf_token,
                "_snapshot": json.dumps({"enabled": "true"}),
                "enabled": "false",
            }
        ).encode("utf-8")
        request = type("Request", (), {})()
        request.path = "/config"
        request.headers = {"Content-Length": str(len(form_body))}
        request.rfile = io.BytesIO(form_body)
        request._is_allowed_client = lambda: True
        request.send_response = mock.Mock()
        request.send_header = mock.Mock()
        request.end_headers = mock.Mock()
        request.wfile = io.BytesIO()

        with mock.patch.object(ui, "_load", return_value={"enabled": False}):
            with mock.patch.object(ui, "_save") as save_mock:
                handler.do_POST(request)

        request.send_response.assert_called_once_with(HTTPStatus.CONFLICT)
        save_mock.assert_not_called()

    def test_serves_dashboard_and_configuration_on_loopback(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text("enabled = true\n")
            ui = ConfigWebUI(config_path, port=0)
            try:
                ui.start()
                port = ui.server.server_address[1]
                with urlopen(f"http://127.0.0.1:{port}/") as response:
                    dashboard = response.read().decode()
                with urlopen(f"http://127.0.0.1:{port}/config") as response:
                    config_page = response.read().decode()
                self.assertIn("<title>Loki</title>", dashboard)
                self.assertIn("/api/status", dashboard)
                self.assertIn('href="/config"', dashboard)
                self.assertIn("Loki configuration", config_page)
                self.assertIn("csrf_token", config_page)
            finally:
                ui.stop()

    def test_start_falls_back_to_loopback_when_address_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text("enabled = true\n")
            # 10.0.0.2 is not assigned to any interface in the test
            # environment, so binding it would raise OSError (Errno 99).
            ui = ConfigWebUI(config_path, host="10.0.0.2", port=0)
            try:
                ui.start()
                self.assertEqual(ui.host, "127.0.0.1")
                self.assertEqual(str(ui.client_network), "127.0.0.0/8")
                port = ui.server.server_address[1]
                with urlopen(f"http://127.0.0.1:{port}/api/status") as response:
                    self.assertEqual(response.status, HTTPStatus.OK)
            finally:
                ui.stop()


class TestCompanionAndTelemetry(unittest.TestCase):
    def _start(self, shared_state=None, host="127.0.0.1"):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        config_path = Path(directory.name) / "config.toml"
        config_path.write_text("enabled = true\n")
        ui = ConfigWebUI(config_path, host=host, port=0, shared_state=shared_state)
        ui.start()
        self.addCleanup(ui.stop)
        return ui, ui.server.server_address[1]

    def _post(self, port, body, content_type="application/json", path="/api/interact"):
        from urllib.request import Request
        from urllib.error import HTTPError

        request = Request(
            f"http://127.0.0.1:{port}{path}",
            data=body,
            method="POST",
            headers={"Content-Type": content_type},
        )
        try:
            with urlopen(request) as response:
                return response.status, json.loads(response.read().decode())
        except HTTPError as error:
            raw = error.read().decode()
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                payload = {"raw": raw}
            return error.code, payload

    def test_valid_interactions_return_updated_companion(self):
        calls = []

        def handler(kind):
            calls.append(kind)
            return {
                "stage": "egg",
                "level": 0,
                "xp": len(calls),
                "xp_next": 5,
                "mood": "content",
                "hunger": 10,
                "water": 0,
                "interactions": len(calls),
                "message": f"+1 XP fed {kind}",
                "xp_gained": 1,
            }

        ui, port = self._start({"interact_handler": handler})
        for kind in ("feed", "play", "care", "talk", "rest"):
            with self.subTest(kind=kind):
                status, payload = self._post(port, json.dumps({"kind": kind}).encode())
                self.assertEqual(status, HTTPStatus.OK)
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["kind"], kind)
                self.assertIn("message", payload)
                self.assertEqual(payload["stage"], "egg")
                self.assertIn("hunger", payload)
        self.assertEqual(calls, ["feed", "play", "care", "talk", "rest"])

    def test_form_encoded_interaction_is_accepted(self):
        def handler(kind):
            return {"stage": "hatchling", "level": 1, "xp": 6, "mood": "happy", "hunger": 4}

        ui, port = self._start({"interact_handler": handler})
        status, payload = self._post(
            port, urlencode({"kind": "play"}).encode(), "application/x-www-form-urlencoded"
        )
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(payload["kind"], "play")
        self.assertEqual(payload["stage"], "hatchling")

    def test_invalid_interaction_returns_400(self):
        def handler(kind):
            raise AssertionError("handler should not run")

        ui, port = self._start({"interact_handler": handler})
        status, payload = self._post(port, json.dumps({"kind": "dance"}).encode())
        self.assertEqual(status, HTTPStatus.BAD_REQUEST)
        self.assertFalse(payload["ok"])

        status, payload = self._post(port, b"not-json", "application/json")
        self.assertEqual(status, HTTPStatus.BAD_REQUEST)

    def test_missing_handler_returns_503(self):
        ui, port = self._start({})
        status, payload = self._post(port, json.dumps({"kind": "feed"}).encode())
        self.assertEqual(status, HTTPStatus.SERVICE_UNAVAILABLE)
        self.assertFalse(payload["ok"])

    def test_interact_rejects_public_client(self):
        ui = ConfigWebUI("config.toml", host="0.0.0.0")
        handler = ui._handler()
        request = type("Request", (), {})()
        request.client_address = ("8.8.8.8", 50000)
        request.path = "/api/interact"
        request.send_error = mock.Mock()
        request._is_allowed_client = lambda: handler._is_allowed_client(request)
        handler.do_POST(request)
        request.send_error.assert_called_once_with(HTTPStatus.NOT_FOUND)

    def test_status_includes_live_metrics_plugins_and_logs(self):
        shared = {
            "dragon": {
                "stage": "egg",
                "level": 0,
                "xp": 0,
                "xp_next": 5,
                "mood": "content",
                "hunger": 20,
                "water": 0,
                "interactions": 0,
            },
            "plugins": [{"name": "loki_animation", "status": "active"}],
            "logs": ["started loki"],
        }
        ui, port = self._start(shared)
        with urlopen(f"http://127.0.0.1:{port}/api/status") as response:
            payload = json.loads(response.read().decode())
        self.assertEqual(payload["stage"], "egg")
        self.assertEqual(payload["hunger"], 20)
        self.assertEqual(payload["xp_next"], 5)
        self.assertEqual(payload["plugins"], [{"name": "loki_animation", "status": "active"}])
        self.assertEqual(payload["logs"], ["started loki"])
        self.assertIn("cpu_temp", payload)
        self.assertIn("cpu_load", payload)
        self.assertIn("ram", payload)
        self.assertIn("ram_pct", payload)

    def test_system_metrics_prefer_shared_state_overrides(self):
        ui = ConfigWebUI(
            "config.toml",
            shared_state={"system": {"cpu_temp": 41.5, "cpu_load": 12, "ram": "1 / 2 MB", "ram_pct": 50}},
        )
        snapshot = ui._status_snapshot()
        self.assertEqual(snapshot["cpu_temp"], 41.5)
        self.assertEqual(snapshot["cpu_load"], 12)
        self.assertEqual(snapshot["ram"], "1 / 2 MB")
        self.assertEqual(snapshot["ram_pct"], 50)

    def test_system_metric_readers_degrade_on_oserror(self):
        import web_ui

        with mock.patch.object(Path, "read_text", side_effect=OSError("missing")):
            self.assertIsNone(web_ui._read_cpu_temp())
        with mock.patch("builtins.open", side_effect=OSError("missing")):
            self.assertEqual(web_ui._read_ram(), (None, None))
        with mock.patch("os.getloadavg", side_effect=OSError("missing"), create=True):
            self.assertIsNone(web_ui._read_cpu_load())

    def test_dashboard_contains_interaction_buttons(self):
        ui, port = self._start({})
        with urlopen(f"http://127.0.0.1:{port}/") as response:
            dashboard = response.read().decode()
        for label in ("Feed", "Play", "Care", "Talk", "Rest"):
            self.assertIn(f">{label}</button>", dashboard)
        self.assertIn("/api/interact", dashboard)
        self.assertIn("companion-action-status", dashboard)



class TestConfigEditorAndAuth(unittest.TestCase):
    def _start(self, config_text, host="127.0.0.1"):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        config_path = Path(directory.name) / "config.toml"
        config_path.write_text(config_text)
        ui = ConfigWebUI(config_path, host=host, port=0)
        ui.start()
        self.addCleanup(ui.stop)
        return ui, ui.server.server_address[1], config_path

    def _request(self, port, path, method="GET", body=None, headers=None):
        from urllib.request import Request
        from urllib.error import HTTPError

        request = Request(
            f"http://127.0.0.1:{port}{path}",
            data=body,
            method=method,
            headers=headers or {},
        )
        try:
            with urlopen(request) as response:
                return response.status, dict(response.headers), response.read().decode()
        except HTTPError as error:
            return error.code, dict(error.headers), error.read().decode()

    def test_dashboard_has_settings_button(self):
        ui, port, _ = self._start("enabled = true\n")
        status, _, dashboard = self._request(port, "/")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertIn('href="/config"', dashboard)
        self.assertIn(">Settings</a>", dashboard)

    def test_config_page_renders_secrets_and_sections(self):
        config = """
[main]
wordlist = "/home/loki/wordlists/my_custom_wordlist.txt"

[main.network]
hostname = "loki-rpi"

[main.plugins.wigle]
enabled = false
api_key = "wigle-secret"

[main.auth]
token = "change-me"
password = "login"

[ui.web]
auth = false
"""
        ui, port, _ = self._start(config)
        status, _, page = self._request(port, "/config")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertIn("[main]", page)
        self.assertIn("[main.network]", page)
        self.assertIn("[main.plugins.wigle]", page)
        self.assertIn("[ui.web]", page)
        self.assertIn('name="main.network.hostname"', page)
        self.assertIn('name="main.wordlist"', page)
        self.assertIn('name="main.plugins.wigle.enabled"', page)
        self.assertIn('type="password" name="main.plugins.wigle.api_key"', page)
        self.assertIn('type="password" name="main.auth.token"', page)
        self.assertIn('type="password" name="main.auth.password"', page)
        self.assertIn("toggle-secret", page)
        self.assertIn(">Show</button>", page)
        self.assertIn('id="config-search"', page)
        self.assertIn("Back to Dashboard", page)
        self.assertIn("background: #0a0a0a", page)
        self.assertNotIn("Secrets are deliberately excluded", page)

    def test_post_saves_secrets_and_other_types(self):
        config = """
# keep this comment
[main]
wordlist = "/old/wordlist.txt"
count = 1
ratio = 1.5

[main.network]
hostname = "loki-rpi"
dns = ["1.1.1.1", "8.8.8.8"]

[main.plugins.wigle]
enabled = false
api_key = ""
"""
        ui, port, config_path = self._start(config)
        status, _, page = self._request(port, "/config")
        self.assertEqual(status, HTTPStatus.OK)
        import re
        from html import unescape
        import tomllib

        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        snapshot = unescape(re.search(r'name="_snapshot" value="([^"]+)"', page).group(1))
        body = urlencode(
            {
                "csrf_token": csrf,
                "_snapshot": snapshot,
                "main.wordlist": "/home/loki/wordlists/custom.txt",
                "main.count": "7",
                "main.ratio": "2.5",
                "main.network.hostname": "loki",
                "main.network.dns": "['9.9.9.9', '1.1.1.1']",
                "main.plugins.wigle.enabled": "true",
                "main.plugins.wigle.api_key": "encoded-token",
            }
        ).encode()
        from urllib.request import Request, HTTPRedirectHandler, build_opener
        from urllib.error import HTTPError

        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        request = Request(
            f"http://127.0.0.1:{port}/config",
            data=body,
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            build_opener(NoRedirect).open(request)
            self.fail("expected redirect after save")
        except HTTPError as error:
            status = error.code
            headers = dict(error.headers)
        self.assertEqual(status, HTTPStatus.SEE_OTHER)
        self.assertEqual(headers.get("Location"), "/config?saved=1")
        saved = config_path.read_text()
        self.assertIn("# keep this comment", saved)
        data = tomllib.loads(saved)
        self.assertEqual(data["main"]["wordlist"], "/home/loki/wordlists/custom.txt")
        self.assertEqual(data["main"]["count"], 7)
        self.assertEqual(data["main"]["ratio"], 2.5)
        self.assertEqual(data["main"]["network"]["hostname"], "loki")
        self.assertEqual(data["main"]["network"]["dns"], ["9.9.9.9", "1.1.1.1"])
        self.assertTrue(data["main"]["plugins"]["wigle"]["enabled"])
        self.assertEqual(data["main"]["plugins"]["wigle"]["api_key"], "encoded-token")

        status, _, saved_page = self._request(port, "/config?saved=1")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertIn("Configuration saved.", saved_page)

    def _auth_config(self, token="change-me"):
        return f'''
[main.auth]
token = "{token}"
username = "fallback-user"
password = "fallback-pass"

[ui.web]
auth = true
username = "login"
password = "login"
'''

    def _basic(self, username, password):
        import base64

        token = base64.b64encode(f"{username}:{password}".encode()).decode()
        return {"Authorization": f"Basic {token}"}

    def test_auth_required_returns_401_with_basic_challenge(self):
        ui, port, _ = self._start(self._auth_config())
        for path, method in (
            ("/", "GET"),
            ("/config", "GET"),
            ("/api/status", "GET"),
            ("/api/interact", "POST"),
            ("/config", "POST"),
        ):
            with self.subTest(path=path, method=method):
                status, headers, _ = self._request(
                    port, path, method=method, body=b"" if method == "POST" else None
                )
                self.assertEqual(status, HTTPStatus.UNAUTHORIZED)
                self.assertEqual(headers.get("WWW-Authenticate"), 'Basic realm="Loki"')

    def test_valid_basic_auth_succeeds(self):
        ui, port, _ = self._start(self._auth_config())
        status, _, body = self._request(port, "/", headers=self._basic("login", "login"))
        self.assertEqual(status, HTTPStatus.OK)
        self.assertIn("<title>Loki</title>", body)
        status, _, page = self._request(port, "/config", headers=self._basic("login", "login"))
        self.assertEqual(status, HTTPStatus.OK)
        self.assertIn("Loki configuration", page)

    def test_basic_auth_falls_back_to_main_auth_credentials(self):
        config = '''
[main.auth]
username = "fallback-user"
password = "fallback-pass"
token = "change-me"

[ui.web]
auth = true
'''
        ui, port, _ = self._start(config)
        status, _, _ = self._request(
            port, "/api/status", headers=self._basic("fallback-user", "fallback-pass")
        )
        self.assertEqual(status, HTTPStatus.OK)
        status, headers, _ = self._request(port, "/api/status", headers=self._basic("login", "login"))
        self.assertEqual(status, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(headers.get("WWW-Authenticate"), 'Basic realm="Loki"')

    def test_bearer_token_succeeds_only_when_not_default(self):
        ui, port, _ = self._start(self._auth_config("strong-token"))
        status, _, _ = self._request(
            port, "/api/status", headers={"Authorization": "Bearer strong-token"}
        )
        self.assertEqual(status, HTTPStatus.OK)

        ui, port, _ = self._start(self._auth_config("change-me"))
        status, headers, _ = self._request(
            port, "/api/status", headers={"Authorization": "Bearer change-me"}
        )
        self.assertEqual(status, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(headers.get("WWW-Authenticate"), 'Basic realm="Loki"')

    def test_wrong_credentials_return_401(self):
        ui, port, _ = self._start(self._auth_config("strong-token"))
        status, headers, _ = self._request(port, "/", headers=self._basic("login", "wrong"))
        self.assertEqual(status, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(headers.get("WWW-Authenticate"), 'Basic realm="Loki"')
        status, headers, _ = self._request(
            port, "/config", headers={"Authorization": "Bearer wrong-token"}
        )
        self.assertEqual(status, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(headers.get("WWW-Authenticate"), 'Basic realm="Loki"')

    def test_auth_disabled_when_omitted(self):
        ui, port, _ = self._start("enabled = true\n")
        status, _, _ = self._request(port, "/config")
        self.assertEqual(status, HTTPStatus.OK)


class TestPluginDashboard(unittest.TestCase):
    def _start(self, config_text, plugin_files=None):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        config_path = root / "config.toml"
        config_path.write_text(config_text)
        if plugin_files:
            plugin_dir = root / "plugins"
            plugin_dir.mkdir()
            for name in plugin_files:
                (plugin_dir / name).write_text("# plugin\n")
        ui = ConfigWebUI(config_path, port=0)
        ui.start()
        self.addCleanup(ui.stop)
        return ui, ui.server.server_address[1], config_path

    def _request(self, port, path, method="GET", body=None, headers=None):
        from urllib.request import Request
        from urllib.error import HTTPError

        request = Request(
            f"http://127.0.0.1:{port}{path}",
            data=body,
            method=method,
            headers=headers or {},
        )
        try:
            with urlopen(request) as response:
                return response.status, dict(response.headers), response.read().decode()
        except HTTPError as error:
            return error.code, dict(error.headers), error.read().decode()

    def test_plugin_listing_merges_config_and_files(self):
        config = """
[main.plugins]
enabled = true

[main.plugins.loaders]
python_enabled = true

[main.plugins.security]
sandbox = "restricted"

[main.plugins.wigle]
enabled = false

[main.plugins.status]
enabled = true
"""
        ui, port, _ = self._start(config)
        status, _, body = self._request(port, "/api/plugins")
        self.assertEqual(status, HTTPStatus.OK)
        payload = json.loads(body)
        names = [item["name"] for item in payload["plugins"]]
        self.assertNotIn("loaders", names)
        self.assertNotIn("security", names)
        self.assertIn("wigle", names)
        self.assertIn("status", names)
        self.assertIn("loki_animation", names)
        self.assertEqual(names, sorted(names, key=str.lower))
        by_name = {item["name"]: item for item in payload["plugins"]}
        self.assertFalse(by_name["wigle"]["enabled"])
        self.assertTrue(by_name["wigle"]["in_config"])
        self.assertFalse(by_name["wigle"]["has_file"])
        self.assertTrue(by_name["loki_animation"]["has_file"])
        self.assertTrue(by_name["status"]["enabled"])

        status, _, state_body = self._request(port, "/api/state")
        self.assertEqual(status, HTTPStatus.OK)
        state = json.loads(state_body)
        self.assertEqual(state["plugin_catalog"], payload["plugins"])

    def test_toggle_turns_plugin_on_and_off(self):
        config = """
# keep plugin comment
[main.plugins.wigle]
enabled = false
api_key = ""
"""
        ui, port, config_path = self._start(config)
        body = json.dumps({"plugin": "wigle", "enabled": True}).encode()
        status, _, response = self._request(
            port,
            "/api/plugins/toggle",
            method="POST",
            body=body,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, HTTPStatus.OK)
        payload = json.loads(response)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["name"], "wigle")
        self.assertTrue(payload["enabled"])
        saved = config_path.read_text()
        self.assertIn("# keep plugin comment", saved)
        import tomllib
        self.assertTrue(tomllib.loads(saved)["main"]["plugins"]["wigle"]["enabled"])

        body = json.dumps({"plugin": "wigle"}).encode()
        status, _, response = self._request(
            port,
            "/api/plugins/toggle",
            method="POST",
            body=body,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, HTTPStatus.OK)
        payload = json.loads(response)
        self.assertFalse(payload["enabled"])
        self.assertFalse(tomllib.loads(config_path.read_text())["main"]["plugins"]["wigle"]["enabled"])

    def test_toggle_requires_auth_when_enabled(self):
        config = """
[main.auth]
token = "change-me"
username = "login"
password = "login"

[ui.web]
auth = true
username = "login"
password = "login"

[main.plugins.wigle]
enabled = false
"""
        ui, port, config_path = self._start(config)
        body = json.dumps({"plugin": "wigle", "enabled": True}).encode()
        status, headers, _ = self._request(
            port,
            "/api/plugins/toggle",
            method="POST",
            body=body,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(headers.get("WWW-Authenticate"), 'Basic realm="Loki"')
        import tomllib
        self.assertFalse(tomllib.loads(config_path.read_text())["main"]["plugins"]["wigle"]["enabled"])

        import base64
        token = base64.b64encode(b"login:login").decode()
        status, _, response = self._request(
            port,
            "/api/plugins/toggle",
            method="POST",
            body=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Basic {token}",
            },
        )
        self.assertEqual(status, HTTPStatus.OK)
        self.assertTrue(json.loads(response)["enabled"])

        status, headers, _ = self._request(port, "/api/plugins")
        self.assertEqual(status, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(headers.get("WWW-Authenticate"), 'Basic realm="Loki"')

    def test_config_query_prefills_search(self):
        ui, port, _ = self._start("[main.plugins.wigle]\nenabled = false\n")
        status, _, page = self._request(port, "/config?q=wigle")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertIn('id="config-search"', page)
        self.assertIn('value="wigle"', page)
        self.assertIn("applyFilter();", page)

    def test_dashboard_plugins_card_has_toggle_and_config_link(self):
        ui, port, _ = self._start("enabled = true\n")
        status, _, dashboard = self._request(port, "/")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertIn('id="plugins-list"', dashboard)
        self.assertIn("/api/plugins/toggle", dashboard)
        self.assertIn("/config?q=", dashboard)
        self.assertIn('id="plugin-search"', dashboard)

if __name__ == "__main__":
    unittest.main()
