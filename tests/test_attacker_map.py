import base64
import json
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dragon.animation import DragonAnimator
from dragon.attacker_feed import AttackerMapFeed, clean_text, looks_like_utc, normalize_entry, read_database
from dragon.attacker_map import AttackerMapPanel, project
from dragon.state import DragonState
from plugins.krawl_honeypot import KrawlHoneypotPlugin
from plugins.loki_animation import LokiAnimationPlugin
from web_ui import ConfigWebUI


def row(ip="203.0.113.7", city="Berlin", cc="DE", lat=52.5, lon=13.4, ago=30, requests=4, category="attacker"):
    stamp = (datetime.now() - timedelta(seconds=ago)).isoformat()
    return {"ip": ip, "city": city, "country_code": cc, "latitude": lat, "longitude": lon,
            "last_seen": stamp, "total_requests": requests, "category": category}


class FakeKrawl(BaseHTTPRequestHandler):
    attacks = []
    ips = []
    paths = []
    live_status = 200

    def do_GET(self):
        type(self).paths.append(self.path)
        if self.path.startswith("/loki-krawl/api/live-attacks"):
            status, body = self.live_status, {"attacks": self.attacks, "server_time": ""}
        elif self.path.startswith("/loki-krawl/api/all-ips"):
            status, body = 200, {"ips": self.ips}
        else:
            status, body = 404, {"error": "nope"}
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


class EntryTests(unittest.TestCase):
    def test_cleans_untrusted_text(self):
        self.assertEqual(clean_text("Ber\x00lin\n\u202eCity"), "Berlin City")
        entry = normalize_entry(row(city="<img src=x>" * 10, cc="1!"))
        self.assertLessEqual(len(entry["city"]), 40)
        self.assertEqual(entry["country"], "")

    def test_local_and_invalid_coordinates_are_not_plotted(self):
        local = normalize_entry(row(ip="192.168.1.20"))
        self.assertTrue(local["local"])
        self.assertIsNone(local["lat"])
        self.assertEqual(local["label"], "Local network")
        self.assertIsNone(normalize_entry(row(lat=0, lon=0))["lat"])
        self.assertIsNone(normalize_entry(row(lat=200))["lat"])
        self.assertIsNone(normalize_entry(row(lat="nan"))["lat"])
        self.assertIsNone(normalize_entry({"ip": "not-an-ip"}))
        self.assertIsNone(normalize_entry("junk"))

    def test_label_and_bad_counts(self):
        entry = normalize_entry(row(requests="many"))
        self.assertEqual(entry["label"], "Berlin, DE")
        self.assertEqual(entry["requests"], 0)

    def test_detects_utc_container_clock(self):
        now = time.time()
        offset = datetime.now().astimezone().utcoffset().total_seconds()
        utc_naive = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
        self.assertEqual(looks_like_utc([{"last_seen": utc_naive}], now), offset < -120)
        self.assertFalse(looks_like_utc([row()], now))


class FeedTests(unittest.TestCase):
    def setUp(self):
        FakeKrawl.attacks = [row()]
        FakeKrawl.ips = [row(), row(ip="192.168.12.9", lat=None, lon=None, ago=10),
                         row(ip="198.51.100.2", category="regular_user")]
        FakeKrawl.paths = []
        FakeKrawl.live_status = 200
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeKrawl)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.feed = AttackerMapFeed(self.url + "/loki-krawl", timeout=2, db_paths=())

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_merges_live_and_local_entries(self):
        snap = self.feed.refresh()
        self.assertTrue(snap["online"])
        self.assertEqual(snap["source"], "api")
        self.assertEqual([e["ip"] for e in snap["entries"]], ["192.168.12.9", "203.0.113.7"])
        self.assertTrue(all(e["pulse"] is None for e in snap["entries"]))

    def test_new_hit_pulses(self):
        self.feed.refresh()
        FakeKrawl.attacks = [row(ip="192.0.2.5", city="Oslo", cc="NO", ago=1), FakeKrawl.attacks[0]]
        snap = self.feed.refresh()
        newest = snap["entries"][0]
        self.assertEqual(newest["ip"], "192.0.2.5")
        self.assertIsNotNone(newest["pulse"])
        self.assertIsNone(snap["entries"][-1]["pulse"])

    def test_recent_list_is_throttled(self):
        now = time.time()
        self.feed.refresh(now=now)
        self.feed.refresh(now=now + 5)
        self.assertEqual(sum("all-ips" in p for p in FakeKrawl.paths), 1)

    def test_falls_back_to_all_ips(self):
        FakeKrawl.live_status = 404
        snap = self.feed.refresh()
        self.assertTrue(snap["online"])
        self.assertEqual(len(snap["entries"]), 2)

    def test_keeps_last_data_when_krawl_goes_away(self):
        self.feed.refresh()
        self.feed.dashboard_url = "http://127.0.0.1:9/loki-krawl"
        snap = self.feed.refresh()
        self.assertFalse(snap["online"])
        self.assertTrue(snap["error"])
        self.assertEqual(len(snap["entries"]), 2)

    def test_plugin_uses_secret_path(self):
        plugin = KrawlHoneypotPlugin({"url": self.url, "dashboard_secret_path": "loki-krawl"})
        self.assertEqual(plugin._map.dashboard_url, self.url + "/loki-krawl")
        self.assertTrue(plugin.refresh_map()["online"])
        off = KrawlHoneypotPlugin({"url": self.url, "map_enabled": False})
        self.assertFalse(off.map_snapshot()["enabled"])


class DatabaseTests(unittest.TestCase):
    def make_db(self, folder):
        path = Path(folder) / "krawl.db"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE ip_stats (ip TEXT, total_requests INT, last_seen TEXT, country_code TEXT,"
                     " city TEXT, latitude REAL, longitude REAL, category TEXT, has_triggered_honeypot INT)")
        conn.execute("INSERT INTO ip_stats VALUES ('203.0.113.9', 3, ?, 'FR', 'Paris', 48.8, 2.3, NULL, 1)",
                     (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),))
        conn.commit()
        conn.close()
        return path

    def test_reads_database_without_changing_it(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.make_db(folder)
            before = path.read_bytes()
            feed = AttackerMapFeed("http://127.0.0.1:9/x", timeout=0.5, db_paths=(str(path),))
            snap = feed.refresh()
            self.assertEqual(snap["source"], "database")
            self.assertEqual(snap["entries"][0]["label"], "Paris, FR")
            self.assertEqual(path.read_bytes(), before)

    def test_missing_or_broken_database(self):
        with tempfile.TemporaryDirectory() as folder:
            missing = Path(folder) / "none.db"
            broken = Path(folder) / "broken.db"
            broken.write_bytes(b"not sqlite" * 100)
            with self.assertRaises(FileNotFoundError):
                read_database(missing, 5)
            feed = AttackerMapFeed("http://127.0.0.1:9/x", timeout=0.5, db_paths=(str(missing), str(broken)))
            snap = feed.refresh()
            self.assertFalse(snap["online"])
            self.assertEqual(snap["entries"], [])
            self.assertFalse(missing.exists())


class ScreenTests(unittest.TestCase):
    def feed(self, rows):
        feed = AttackerMapFeed("http://127.0.0.1:9/x", db_paths=())
        feed._store(feed._merge([normalize_entry(r) for r in rows], []), "api", time.time())
        return feed

    def test_projection(self):
        x, y = project(0, 0, 360, 180)
        self.assertAlmostEqual(x, 180)
        self.assertTrue(0 < y < 180)

    def test_map_sits_at_bottom_for_every_stage(self):
        feed = self.feed([row(city="São Paulo", cc="BR"), row(ip="10.0.0.4")])
        animator = DragonAnimator({"width": 480, "height": 320, "background": "night"})
        animator.set_attacker_map(feed.snapshot)
        for xp in (0, 10, 30, 80):
            state = DragonState(xp=xp, mood=70)
            frame = animator.render(state, 3)
            self.assertEqual(frame.size, (480, 320))
            self.assertEqual(frame.getpixel((479, 319)), (18, 19, 22))
            self.assertLess(animator._pose[1], 320 - animator._map_panel.height)
            animator.render(state, 4, alert="KRAWL ALERT")
        animator.start_reaction("tantrum", 2)
        animator.render(DragonState(xp=80), 5)

    def test_panel_is_cached_and_handles_empty(self):
        panel = AttackerMapPanel(480, 118)
        feed = self.feed([])
        image = DragonAnimator({"width": 480, "height": 320}).render(DragonState(xp=0), 0)
        snap = feed.snapshot()
        panel.draw(image, 202, snap, now=1000.0)
        cached = panel._cache
        panel.draw(image, 202, snap, now=1001.0)
        self.assertIs(panel._cache, cached)
        panel.draw(image, 202, {"entries": [], "error": "Krawl is unreachable", "version": 9})

    def test_broken_source_does_not_break_rendering(self):
        animator = DragonAnimator({"width": 480, "height": 320})

        def boom():
            raise RuntimeError("bad")

        animator.set_attacker_map(boom)
        self.assertEqual(animator.render(DragonState(xp=30), 1).size, (480, 320))

    def test_small_screens_skip_the_map(self):
        animator = DragonAnimator({"width": 240, "height": 160})
        animator.set_attacker_map(lambda: {"entries": []})
        self.assertIsNone(animator._map_panel)

    def test_binding_before_start(self):
        dragon = LokiAnimationPlugin({"dragon": {"persist": False, "enabled": True}, "display": {"touch_enabled": False}})
        krawl = KrawlHoneypotPlugin({"dashboard_secret_path": "loki-krawl"})
        krawl.bind_dragon(dragon)
        with mock.patch("plugins.loki_animation._get_display", return_value=None):
            dragon.on_start(None)
            try:
                self.assertIsNotNone(dragon._animator._map_panel)
                self.assertEqual(dragon.on_tap(now=100.0), "tickle")
            finally:
                dragon.on_stop()


class WebTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cfg = Path(self.tmp.name) / "config.toml"
        cfg.write_text('[ui.web]\nauth = true\nusername = "u"\npassword = "p"\n')
        self.ui = ConfigWebUI(cfg, host="127.0.0.1", port=0)
        self.ui.start()
        self.base = f"http://127.0.0.1:{self.ui.server.server_address[1]}"

    def tearDown(self):
        self.ui.stop()
        self.tmp.cleanup()

    def get(self, path, auth=True):
        request = urllib.request.Request(self.base + path)
        if auth:
            request.add_header("Authorization", "Basic " + base64.b64encode(b"u:p").decode())
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.read(), response.headers

    def test_map_routes_require_login(self):
        for path in ("/api/krawl/map", "/api/krawl/land", "/static/krawl_map.js", "/static/krawl_map.css"):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                self.get(path, auth=False)
            self.assertEqual(caught.exception.code, 401)

    def test_map_endpoint(self):
        body, headers = self.get("/api/krawl/map")
        self.assertFalse(json.loads(body)["enabled"])
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.ui.krawl_map_source = lambda: {"enabled": True, "online": True, "entries": [normalize_entry(row())]}
        body, _ = self.get("/api/krawl/map")
        self.assertEqual(json.loads(body)["entries"][0]["city"], "Berlin")
        land, _ = self.get("/api/krawl/land")
        self.assertTrue(json.loads(land)["rings"])
        js, headers = self.get("/static/krawl_map.js")
        self.assertIn("text/javascript", headers["Content-Type"])
        self.assertNotIn(b"innerHTML", js)

    def test_dashboard_places_map_in_krawl_pane(self):
        page = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        # The map card lives on the KRAWL pane (the device krawl page), after brain and tools.
        self.assertLess(page.index('id="ram-usage"'), page.index('id="kmap-card"'))
        self.assertLess(page.index('id="pane-brain"'), page.index('id="kmap-card"'))
        self.assertLess(page.index('id="terminal-log"'), page.index('id="kmap-card"'))
        self.assertLess(page.index('id="pane-krawl"'), page.index('id="kmap-card"'))


if __name__ == "__main__":
    unittest.main()
