import importlib.util
import sys
import tempfile
import threading
import time
import tomllib
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main
from dragon.animation import DragonAnimator
from dragon.state import DragonState
from plugins.krawl_honeypot import (
    KrawlHoneypotPlugin,
    build_metrics_url,
    parse_prometheus,
    resolve_config,
)
from plugins.loki_animation import LokiAnimationPlugin


# Captured from a live Krawl standalone metrics scrape.
REAL_METRICS = """# HELP python_gc_objects_collected_total Objects collected during gc
# TYPE python_gc_objects_collected_total counter
python_gc_objects_collected_total{generation="0"} 1616.0
# HELP process_resident_memory_bytes Resident memory size in bytes.
# TYPE process_resident_memory_bytes gauge
process_resident_memory_bytes 1.60129024e+08
# HELP krawl_accesses_total Total HTTP accesses recorded by Krawl
# TYPE krawl_accesses_total counter
krawl_accesses_total 6.0
# HELP krawl_unique_ips_total Number of distinct client IPs observed
# TYPE krawl_unique_ips_total counter
krawl_unique_ips_total 1.0
# HELP krawl_unique_paths_total Number of distinct request paths observed
# TYPE krawl_unique_paths_total counter
krawl_unique_paths_total 6.0
# HELP krawl_honeypot_triggers_total Total honeypot trigger events
# TYPE krawl_honeypot_triggers_total counter
krawl_honeypot_triggers_total 4.0
# HELP krawl_honeypot_ips_total Distinct IPs that have triggered a honeypot path at least once
# TYPE krawl_honeypot_ips_total counter
krawl_honeypot_ips_total 1.0
# HELP krawl_credentials_captured_total Total captured credential login attempts
# TYPE krawl_credentials_captured_total counter
krawl_credentials_captured_total 1.0
# HELP krawl_attack_detections_total Attack detections grouped by attack type
# TYPE krawl_attack_detections_total counter
krawl_attack_detections_total{attack_type="common_probes"} 4.0
krawl_attack_detections_total{attack_type="login_attempt"} 1.0
krawl_attack_detections_total{attack_type="sql_injection"} 1.0
# HELP krawl_clients_total Number of IPs per classification category
# TYPE krawl_clients_total gauge
krawl_clients_total{category="attacker"} 3.0
krawl_clients_total{category="good_crawler"} 0.0
krawl_clients_total{category="bad_crawler"} 0.0
krawl_clients_total{category="regular_user"} 0.0
# HELP krawl_write_buffer_rows Access-log rows waiting to be flushed to the database
# TYPE krawl_write_buffer_rows gauge
krawl_write_buffer_rows 0.0
"""


def metrics_with(triggers=4, credentials=1, attacks=(4, 1, 1), attackers=3):
    lines = [
        "# HELP krawl_honeypot_triggers_total Total honeypot trigger events",
        "# TYPE krawl_honeypot_triggers_total counter",
        f"krawl_honeypot_triggers_total {float(triggers)}",
        f"krawl_credentials_captured_total {float(credentials)}",
    ]
    for label, value in zip(("common_probes", "login_attempt", "sql_injection"), attacks):
        lines.append(f'krawl_attack_detections_total{{attack_type="{label}"}} {float(value)}')
    lines.append(f'krawl_clients_total{{category="attacker"}} {float(attackers)}')
    return "\n".join(lines) + "\n"


class FakeDragon:
    def __init__(self):
        self.alerts = []

    def show_scared_alert(self, message, seconds=12.0):
        self.alerts.append((message, seconds))


class _MetricsHandler(BaseHTTPRequestHandler):
    body = REAL_METRICS
    status = 200

    def do_GET(self):
        payload = self.body.encode("utf-8")
        self.send_response(self.status)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        return


class KrawlParserTests(unittest.TestCase):
    def test_parses_real_krawl_metric_format(self):
        parsed = parse_prometheus(REAL_METRICS)
        self.assertEqual(parsed["accesses"], 6)
        self.assertEqual(parsed["unique_ips"], 1)
        self.assertEqual(parsed["honeypot_triggers"], 4)
        self.assertEqual(parsed["honeypot_ips"], 1)
        self.assertEqual(parsed["credentials_captured"], 1)
        self.assertEqual(parsed["attack_detections"], 6)
        self.assertEqual(parsed["attackers"], 3)

    def test_rejects_non_krawl_body(self):
        with self.assertRaises(ValueError):
            parse_prometheus("<html>not metrics</html>")

    def test_metrics_url_uses_secret_dashboard_path(self):
        self.assertEqual(
            build_metrics_url("http://127.0.0.1:5000", "/loki-krawl"),
            "http://127.0.0.1:5000/loki-krawl/metrics",
        )
        self.assertEqual(
            build_metrics_url("http://127.0.0.1:5000/loki-krawl/metrics", "ignored"),
            "http://127.0.0.1:5000/loki-krawl/metrics",
        )


class KrawlConfigTests(unittest.TestCase):
    def test_reads_main_plugins_table(self):
        settings = resolve_config(
            {
                "main": {
                    "plugins": {
                        "krawl_honeypot": {
                            "enabled": True,
                            "url": "http://127.0.0.1:5000",
                            "dashboard_secret_path": "loki-krawl",
                            "poll_interval_seconds": 7,
                            "timeout_seconds": 2,
                            "cooldown_seconds": 15,
                            "alert_seconds": 9,
                        }
                    }
                }
            }
        )
        self.assertTrue(settings["enabled"])
        self.assertEqual(settings["dashboard_secret_path"], "loki-krawl")
        self.assertEqual(settings["poll_interval_seconds"], 7)
        self.assertEqual(settings["timeout_seconds"], 2)
        self.assertEqual(settings["cooldown_seconds"], 15)
        self.assertEqual(settings["alert_seconds"], 9)

    def test_repo_config_enables_krawl(self):
        data = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
        section = data["main"]["plugins"]["krawl_honeypot"]
        self.assertTrue(section["enabled"])
        self.assertEqual(section["url"], "http://127.0.0.1:5000")
        self.assertTrue(section["dashboard_secret_path"])
        plugin = KrawlHoneypotPlugin(data)
        self.assertEqual(
            plugin.metrics_url,
            "http://127.0.0.1:5000/" + section["dashboard_secret_path"].strip("/") + "/metrics",
        )

    def test_main_instantiates_krawl_from_main_plugins_and_honors_disabled(self):
        module = importlib.util.module_from_spec(
            importlib.util.spec_from_loader("krawl_honeypot", loader=None)
        )
        module.Plugin = KrawlHoneypotPlugin
        enabled = main.instantiate_plugins(
            {"krawl_honeypot": module},
            {"main": {"plugins": {"krawl_honeypot": {"enabled": True, "dashboard_secret_path": "abc"}}}},
        )
        self.assertIn("krawl_honeypot", enabled)
        self.assertEqual(enabled["krawl_honeypot"].settings["dashboard_secret_path"], "abc")
        disabled = main.instantiate_plugins(
            {"krawl_honeypot": module},
            {"main": {"plugins": {"krawl_honeypot": {"enabled": False}}}},
        )
        self.assertNotIn("krawl_honeypot", disabled)


class KrawlDetectionTests(unittest.TestCase):
    def make_plugin(self, **overrides):
        section = {
            "enabled": True,
            "dashboard_secret_path": "loki-krawl",
            "cooldown_seconds": 30,
            "alert_seconds": 12,
        }
        section.update(overrides)
        plugin = KrawlHoneypotPlugin({"main": {"plugins": {"krawl_honeypot": section}}})
        dragon = FakeDragon()
        plugin.bind_dragon(dragon)
        return plugin, dragon

    def test_first_poll_is_baseline_without_alert(self):
        plugin, dragon = self.make_plugin()
        status = plugin.process_sample(parse_prometheus(REAL_METRICS), now=100.0)
        self.assertTrue(status["online"])
        self.assertEqual(status["honeypot_triggers"], 4)
        self.assertEqual(status["credentials_captured"], 1)
        self.assertEqual(status["total_attacks"], 6)
        self.assertEqual(status["attackers"], 3)
        self.assertIsNone(status["last_trigger"])
        self.assertEqual(dragon.alerts, [])

    def test_delta_triggers_scared_dragon_alert(self):
        plugin, dragon = self.make_plugin()
        plugin.process_sample(parse_prometheus(metrics_with()), now=100.0)
        status = plugin.process_sample(
            parse_prometheus(metrics_with(triggers=6, credentials=2, attacks=(5, 1, 1))),
            now=110.0,
        )
        self.assertEqual(len(dragon.alerts), 1)
        message, seconds = dragon.alerts[0]
        self.assertIn("KRAWL ALERT", message)
        self.assertIn("2 traps", message)
        self.assertEqual(seconds, 12)
        self.assertIsNotNone(status["last_trigger"])
        self.assertTrue(status["alert_active"])
        self.assertEqual(status["honeypot_triggers"], 6)

    def test_unchanged_counters_do_not_alert(self):
        plugin, dragon = self.make_plugin()
        sample = parse_prometheus(metrics_with())
        plugin.process_sample(sample, now=100.0)
        plugin.process_sample(sample, now=120.0)
        self.assertEqual(dragon.alerts, [])

    def test_cooldown_throttles_repeated_alerts(self):
        plugin, dragon = self.make_plugin(cooldown_seconds=30)
        plugin.process_sample(parse_prometheus(metrics_with(triggers=1)), now=100.0)
        plugin.process_sample(parse_prometheus(metrics_with(triggers=2)), now=110.0)
        plugin.process_sample(parse_prometheus(metrics_with(triggers=3)), now=120.0)
        self.assertEqual(len(dragon.alerts), 1)
        plugin.process_sample(parse_prometheus(metrics_with(triggers=4)), now=141.0)
        self.assertEqual(len(dragon.alerts), 2)

    def test_counter_reset_rebases_without_alert(self):
        plugin, dragon = self.make_plugin()
        plugin.process_sample(parse_prometheus(metrics_with(triggers=9)), now=100.0)
        plugin.process_sample(parse_prometheus(metrics_with(triggers=0, credentials=0, attacks=(0, 0, 0))), now=110.0)
        self.assertEqual(dragon.alerts, [])
        plugin.process_sample(parse_prometheus(metrics_with(triggers=1, credentials=0, attacks=(0, 0, 0))), now=120.0)
        self.assertEqual(len(dragon.alerts), 1)

    def test_offline_and_timeout_do_not_raise(self):
        plugin, dragon = self.make_plugin(url="http://127.0.0.1:9", timeout_seconds=0.2)
        status = plugin.poll_once()
        self.assertFalse(status["online"])
        self.assertTrue(status["last_error"])
        self.assertEqual(dragon.alerts, [])

    def test_background_poller_reads_http_metrics_and_stops(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _MetricsHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            plugin, dragon = self.make_plugin(
                url=f"http://127.0.0.1:{port}",
                dashboard_secret_path="loki-krawl",
                poll_interval_seconds=1,
            )
            plugin.on_start(None)
            deadline = time.time() + 5
            while time.time() < deadline and not plugin.state["online"]:
                time.sleep(0.05)
            self.assertTrue(plugin.state["online"])
            self.assertEqual(plugin.state["honeypot_triggers"], 4)
            self.assertEqual(dragon.alerts, [])
            plugin.on_stop()
            self.assertFalse(plugin._thread.is_alive())
        finally:
            server.shutdown()
            server.server_close()

    def test_on_tick_publishes_status_chip_online_and_offline(self):
        class _FakeUI:
            def __init__(self):
                self.chips = {}

            def set_chip(self, name, text, color=None):
                if str(text).strip():
                    self.chips[name] = text
                else:
                    self.chips.pop(name, None)

            def remove_chip(self, name):
                self.chips.pop(name, None)

        plugin, _dragon = self.make_plugin()
        ui = _FakeUI()
        plugin.on_start(types.SimpleNamespace(ui=ui))
        try:
            self.assertEqual(ui.chips.get("krawl_honeypot"), "KRAWL offline")
            plugin.process_sample(parse_prometheus(metrics_with(triggers=4, credentials=1)), now=100.0)
            shared = {}
            plugin.on_tick(shared)
            self.assertEqual(ui.chips.get("krawl_honeypot"), "KRAWL online 4 hits 1 creds")
            self.assertIn("krawl", shared)
            plugin.on_stop()
            self.assertNotIn("krawl_honeypot", ui.chips)
        finally:
            plugin._stop.set()

    def test_missing_dragon_does_not_crash(self):
        plugin = KrawlHoneypotPlugin({"dashboard_secret_path": "loki-krawl"})
        plugin.process_sample(parse_prometheus(metrics_with(triggers=1)), now=1.0)
        status = plugin.process_sample(parse_prometheus(metrics_with(triggers=2)), now=2.0)
        self.assertEqual(status["honeypot_triggers"], 2)


class ScaredDragonDisplayTests(unittest.TestCase):
    def test_show_scared_alert_marks_dragon_state(self):
        plugin = LokiAnimationPlugin({"dragon": {"persist": False, "enabled": True}})
        with mock.patch("plugins.loki_animation._get_display", return_value=None):
            plugin.on_start(None)
            try:
                self.assertFalse(plugin.state["scared"])
                plugin.show_scared_alert("KRAWL ALERT: 1 trap", 5)
                self.assertTrue(plugin.state["scared"])
                self.assertEqual(plugin.state["alert"], "KRAWL ALERT: 1 trap")
                self.assertEqual(plugin.scared_alert(), "KRAWL ALERT: 1 trap")
            finally:
                plugin.on_stop()

    def test_scared_render_changes_frame_and_paces(self):
        animator = DragonAnimator({"width": 480, "height": 320, "background": "night"})
        state = DragonState(xp=40, mood=70)
        calm = animator.render(state, frame=3)
        scared = animator.render(state, frame=3, alert="KRAWL ALERT: 1 trap")
        later = animator.render(state, frame=12, alert="KRAWL ALERT: 1 trap")
        self.assertEqual(scared.size, (480, 320))
        self.assertNotEqual(calm.tobytes(), scared.tobytes())
        self.assertNotEqual(scared.tobytes(), later.tobytes())

    def test_scared_egg_render_does_not_fail(self):
        animator = DragonAnimator({"width": 480, "height": 320})
        image = animator.render(DragonState(xp=0), frame=2, alert="KRAWL ALERT")
        self.assertEqual(image.size, (480, 320))


if __name__ == "__main__":
    unittest.main()
