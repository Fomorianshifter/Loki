"""Tests for Loki's /stats page, /api/stats and the tools view."""

import base64
import json
import shutil
import subprocess
import tempfile
import threading
import tomllib
import unittest
from http import HTTPStatus
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from web_ui import ConfigWebUI

ROOT = Path(__file__).resolve().parent.parent
JS_PATH = ROOT / "templates" / "loki_stats.js"
NODE = shutil.which("node")

ALLOWED_STATES = {"RUN", "FALLBACK", "OPTIONAL", "HW"}


def _stub_engines():
    return {
        "bettercap": {
            "name": "bettercap",
            "status": "running",
            "pid": 4242,
            "summary": "WiFi recon + handshake capture (API engine)",
            "install": "apt install bettercap",
        },
        "mimikatz": {
            "name": "mimikatz",
            "status": "missing",
            "summary": "Windows credential dumper (LSASS dump + SAM/SYSTEM hives)",
            "install": "apt-get install mimikatz (Kali) or pip install pypykatz",
        },
        "kismet": {
            "name": "kismet",
            "status": "error",
            "summary": "Passive sniffer + GPS wardriving",
            "last_error": "exit code 1",
            "install": "apt install kismet",
        },
        "wifite2": {
            "name": "wifite2",
            "status": "idle",
            "summary": "Wifite2 automated attack loop (WPS / WPA / WPA3 / WEP)",
            "install": "apt install wifite (wifite2) or git clone https://github.com/kimocoder/wifite2",
        },
        "airgeddon": {
            "name": "airgeddon",
            "status": "missing",
            "summary": "Airgeddon attack menu engine",
            "install": "git clone https://github.com/v1s1t0r1sh3r3/airgeddon",
        },
        "marauder": {
            "name": "marauder",
            "status": "missing",
            "summary": "ESP32 Marauder over USB serial / Flipper",
            "install": "https://github.com/justcallmekoko/ESP32Marauder",
        },
        "gps": {
            "name": "gps",
            "status": "idle",
            "summary": "gpsd track logger (feeds webgpsmap)",
            "install": "apt install gpsd gpsd-clients",
        },
        "hcxtools": {
            "name": "hcxtools",
            "status": "idle",
            "summary": "Convert pcapng captures to hashcat 22000",
            "install": "apt install hcxtools",
        },
        "hashcat": {
            "name": "hashcat",
            "status": "idle",
            "summary": "GPU/CPU crack of 22000 hashes",
            "install": "apt install hashcat",
        },
        "wpa_sec": {
            "name": "wpa_sec",
            "status": "unconfigured",
            "summary": "Upload captures to wpa-sec + fetch cracks",
            "last_result": "set api_key or LOKI_WPA_SEC_API_KEY",
        },
        "onlinehashcrack": {
            "name": "onlinehashcrack",
            "status": "unconfigured",
            "summary": "Upload captures to onlinehashcrack",
            "last_result": "set email for onlinehashcrack",
        },
        "webgpsmap": {
            "name": "webgpsmap",
            "status": "ok",
            "summary": "Render captures + GPS fix to webgpsmap HTML",
            "last_result": "wrote index (2 files, 1 cracks)",
        },
        "wigle": {
            "name": "wigle",
            "status": "ok",
            "summary": "Export/upload WiGLE wardriving CSV",
            "last_result": "exported 4 rows",
        },
    }


def _stub_shared_state():
    engines = _stub_engines()
    summary = {"total": len(engines), "running": 1, "ok": 2, "idle": 4, "missing": 3, "unconfigured": 2}
    return {
        "dragon": {
            "stage": "adult",
            "level": 4,
            "xp": 12,
            "xp_next": 50,
            "mood": "happy",
            "hunger": 30,
            "water": 20,
            "interactions": 9,
        },
        "plugins": [
            {"name": "loki_animation", "status": "active"},
            {"name": "capture_engines", "status": "active"},
            {"name": "themes", "status": "active"},
            {"name": "a2c_brain", "status": "active"},
            {"name": "krawl_honeypot", "status": "active"},
            {"name": "display-password", "status": "idle"},
        ],
        "logs": ["started loki", "capture engines ready"],
        "system": {
            "cpu_temp": 48.5,
            "cpu_load": 12.0,
            "ram": "100 / 4000 MB",
            "ram_pct": 2.5,
            "uptime_seconds": 192,
        },
        "capture_engines": {
            "summary": summary,
            "engines": engines,
            "cracks": [{"ssid": "home", "passwd": "hunter2"}],
        },
        "a2c_brain": {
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
        },
        "krawl": {
            "online": True,
            "honeypot_triggers": 3,
            "credentials_captured": 2,
            "total_attacks": 9,
            "attackers": 4,
            "last_trigger": "10:00",
        },
        "themes": {
            "active": "cyber",
            "label": "Cyber",
            "available": ["lair", "rick_and_morty", "cyber", "space"],
            "scene": "theme",
            "scenes": ["theme", "dragon", "both"],
        },
        "ui": {
            "rendered": 42,
            "renderers": ["loki_animation", "themes", "capture_engines", "a2c_brain"],
            "chips": {
                "a2c_brain": "A2C I scan 64%",
                "capture_engines": "CAP 1 run/13",
                "themes": "THEME cyber",
            },
            "active_renderer": "loki_animation",
            "status": "CAP 1 run/13",
            "rotate_seconds": 10,
        },
    }


def _node_harness_results(payload, partial, empty):
    """Run templates/loki_stats.js against a minimal fake DOM in Node."""
    harness = r"""
const fs = require('fs');
const vm = require('vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
class FakeNode {
  constructor(tag, doc) {
    this.tagName = String(tag).toUpperCase();
    this.doc = doc;
    this.children = [];
    this.attrs = {};
    this.style = {};
    this.className = '';
    this.id = '';
    this.type = '';
    this.value = '';
    this._text = '';
  }
  appendChild(child) { this.children.push(child); child.parentNode = this; return child; }
  removeChild(child) { const i = this.children.indexOf(child); if (i >= 0) this.children.splice(i, 1); return child; }
  get firstChild() { return this.children.length ? this.children[0] : null; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
  addEventListener() {}
  get textContent() {
    const own = this._text || '';
    const kids = this.children.map(c => c.textContent).join(' ');
    return own + (own && kids ? ' ' : '') + kids;
  }
  set textContent(v) { this._text = String(v); this.children = []; }
}
class FakeDoc {
  constructor() { this.nodes = []; this.ownerDocument = null; this.activeElement = null; }
  createElement(tag) { return new FakeNode(tag, this); }
  addEventListener() {}
  register(node, attr, value) { node.setAttribute(attr, value); this.nodes.push(node); return node; }
  querySelectorAll(selector) {
    const m = /^\[([a-zA-Z-]+)="([^"]*)"\]$/.exec(selector);
    if (!m) return [];
    const attr = m[1], val = m[2];
    return this.nodes.filter(n => n.getAttribute(attr) === val);
  }
}
const context = { console: console, setTimeout: setTimeout, clearTimeout: clearTimeout, setInterval: setInterval, clearInterval: clearInterval };
vm.createContext(context);
vm.runInContext(fs.readFileSync(input.jsPath, 'utf8'), context);
const LokiStats = context.LokiStats;
if (!LokiStats) throw new Error('LokiStats global missing');
function buildRoot() {
  const doc = new FakeDoc();
  const slots = {};
  ['a2c', 'krawl', 'theme', 'chips', 'ui', 'engines', 'plugins', 'tools', 'logs'].forEach(function (name) {
    const node = doc.createElement('div');
    doc.register(node, 'data-stat', name);
    slots[name] = node;
  });
  const fields = {};
  ['cpu_temp', 'cpu_load', 'ram', 'uptime', 'stage', 'level', 'mood', 'hunger', 'water', 'xp_text'].forEach(function (name) {
    const node = doc.createElement('span');
    doc.register(node, 'data-field', name);
    fields[name] = node;
  });
  const bars = {};
  ['cpu_temp', 'cpu_load', 'ram_pct', 'xp'].forEach(function (name) {
    const node = doc.createElement('div');
    doc.register(node, 'data-bar', name);
    bars[name] = node;
  });
  return { doc: doc, slots: slots, fields: fields, bars: bars };
}
function walk(node, visit) {
  visit(node);
  (node.children || []).forEach(function (child) { walk(child, visit); });
}
function collect(payload) {
  const root = buildRoot();
  LokiStats.renderStats(root.doc, payload);
  const out = { slots: {}, fields: {}, bars: {}, rows: {}, copies: 0, text: '' };
  Object.keys(root.slots).forEach(function (key) {
    out.slots[key] = root.slots[key].textContent.replace(/\s+/g, ' ').trim();
  });
  Object.keys(root.fields).forEach(function (key) { out.fields[key] = root.fields[key].textContent.trim(); });
  Object.keys(root.bars).forEach(function (key) { out.bars[key] = root.bars[key].style.width || ''; });
  Object.keys(root.slots).forEach(function (key) {
    walk(root.slots[key], function (node) {
      if (node.attrs && node.attrs['data-state'] && node.attrs['data-tool']) {
        out.rows[node.attrs['data-tool']] = node.attrs['data-state'];
      }
      if (node.className === 'copy-btn' && node.attrs['data-copy']) out.copies += 1;
    });
  });
  out.text = Object.keys(out.slots).map(k => out.slots[k]).concat(Object.keys(out.fields).map(k => out.fields[k])).join(' -- ');
  return out;
}
const results = {
  payload: collect(input.payload),
  partial: collect(input.partial),
  empty: collect(input.empty),
  junkOk: true,
  bindOk: true
};
try {
  LokiStats.describe(null);
  LokiStats.describe({ system: 'x', tools: { engines: 'no', plugins: 5 }, themes: 3, ui: [] });
} catch (err) { results.junkOk = false; results.junkError = String(err); }
try {
  const root = buildRoot();
  LokiStats.bindCopy(root.doc);
} catch (err) { results.bindOk = false; results.bindError = String(err); }
(async function () {
  try {
    const seen = [];
    const fakeWin = {
      location: { protocol: 'http:', host: '127.0.0.1:8082', href: 'http://login:login@127.0.0.1:8082/stats' },
      fetch: function (url) { seen.push(url); return new Promise(function () {}); }
    };
    const fakeDoc = { defaultView: fakeWin, querySelectorAll: function () { return []; } };
    const handle = LokiStats.poll(fakeDoc, { url: '/api/stats', interval: 60000 });
    await new Promise(function (resolve) { setTimeout(resolve, 0); });
    handle.stop();
    results.originWin = LokiStats.originPath('/api/stats', fakeWin);
    results.originNoWin = LokiStats.originPath('/api/stats', null);
    results.originAbs = LokiStats.originPath('http://example.test/x', fakeWin);
    results.pollUrls = seen;
  } catch (err) { results.originErr = String(err); }
  process.stdout.write(JSON.stringify(results));
})();
"""
    data = json.dumps({
        "jsPath": str(JS_PATH),
        "payload": payload,
        "partial": partial,
        "empty": empty,
    }).encode("utf-8")
    completed = subprocess.run(
        [NODE, "-e", harness],
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=60,
    )
    if completed.returncode != 0:
        raise AssertionError(
            "node harness failed: " + completed.stderr.decode("utf-8", "replace")
        )
    return json.loads(completed.stdout.decode("utf-8"))


class StatsTestBase(unittest.TestCase):
    def _start(self, config_text="enabled = true\n", shared_state=None, files=None):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        if files:
            plugin_dir = root / "plugins"
            plugin_dir.mkdir()
            for name, content in files.items():
                (plugin_dir / name).write_text(content, encoding="utf-8")
        if "{plugin_dir}" in config_text:
            config_text = config_text.replace("{plugin_dir}", plugin_dir.as_posix() if files else "")
        config_path = root / "config.toml"
        config_path.write_text(config_text, encoding="utf-8")
        ui = ConfigWebUI(config_path, port=0, shared_state=shared_state)
        ui.start()
        self.addCleanup(ui.stop)
        return ui, ui.server.server_address[1]

    def _get(self, port, path, headers=None, method="GET", body=None):
        request = Request(
            f"http://127.0.0.1:{port}{path}",
            data=body,
            method=method,
            headers=headers or {},
        )
        try:
            with urlopen(request) as response:
                return response.status, dict(response.headers), response.read()
        except HTTPError as error:
            return error.code, dict(error.headers), error.read()

    def _basic(self, username="login", password="login"):
        token = base64.b64encode(f"{username}:{password}".encode()).decode()
        return {"Authorization": f"Basic {token}"}

    def _auth_config(self):
        return (
            "[ui.web]\nauth = true\nusername = \"login\"\npassword = \"login\"\n"
            "[main.auth]\ntoken = \"change-me\"\n"
        )

    def _plugin_config(self):
        return (
            "enabled = true\n\n"
            "[main.plugins]\ndirectory = \"{plugin_dir}\"\n\n"
            "[main.plugins.demo_plugin]\nenabled = true\n\n"
            "[main.plugins.dormant_plugin]\nenabled = false\n"
        )

    def _plugin_files(self):
        return {"demo_plugin.py": "# demo\n", "dormant_plugin.py": "# dormant\n"}

    def _stub_with_plugins(self):
        return _stub_shared_state()


class TestStatsRoutes(StatsTestBase):
    def test_stats_page_and_api_return_200_without_auth(self):
        ui, port = self._start(shared_state=self._stub_with_plugins())
        status, headers, body = self._get(port, "/stats")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        page = body.decode("utf-8")
        self.assertIn("<title>Loki stats</title>", page)
        self.assertIn('src="/static/loki_stats.js"', page)
        self.assertIn('src="/screen.png"', page)

        status, headers, body = self._get(port, "/api/stats")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertIn("application/json", headers.get("Content-Type", ""))
        payload = json.loads(body.decode("utf-8"))
        self.assertIn("tools", payload)

    def test_stats_routes_follow_basic_auth_when_enabled(self):
        ui, port = self._start(self._auth_config(), shared_state=self._stub_with_plugins())
        for path in ("/stats", "/api/stats"):
            status, headers, _ = self._get(port, path)
            self.assertEqual(status, HTTPStatus.UNAUTHORIZED, path)
            self.assertEqual(headers.get("WWW-Authenticate"), 'Basic realm="Loki"')
            status, headers, _ = self._get(port, path, headers=self._basic("login", "wrong"))
            self.assertEqual(status, HTTPStatus.UNAUTHORIZED, path)
            status, _, _ = self._get(port, path, headers=self._basic())
            self.assertEqual(status, HTTPStatus.OK, path)

    def test_cache_headers_are_sane(self):
        ui, port = self._start(shared_state=self._stub_with_plugins())
        expectations = {
            "/": ("text/html", "no-cache"),
            "/stats": ("text/html", "no-cache"),
            "/api/stats": ("application/json", "no-store"),
            "/api/status": ("application/json", "no-store"),
            "/static/loki_stats.js": ("text/javascript", "no-cache"),
            "/static/loki_stats.css": ("text/css", "no-cache"),
        }
        for path, (content_type, cache) in expectations.items():
            with self.subTest(path=path):
                status, headers, _ = self._get(port, path)
                self.assertEqual(status, HTTPStatus.OK)
                self.assertIn(content_type, headers.get("Content-Type", ""))
                self.assertEqual(headers.get("Cache-Control"), cache)
                self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")

    def test_screen_png_accepts_cache_busting_query(self):
        class Source:
            def frame_png(self):
                return b"\x89PNG fake"

        ui, port = self._start(shared_state=self._stub_with_plugins())
        ui.set_screen_source(Source())
        status, headers, body = self._get(port, "/screen.png?t=12345")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(headers.get("Content-Type"), "image/png")
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertEqual(body, b"\x89PNG fake")

    def test_theme_error_payload_lists_valid_themes(self):
        class PluginLike:
            last_error = "Unknown theme: bogus. Valid themes: lair, cyber."
            available = ("lair", "cyber")

            def switch(self, name):
                return None

        plugin = PluginLike()
        ui, port = self._start(shared_state=self._stub_with_plugins())
        ui.set_theme_switcher(plugin.switch)
        status, _, body = self._get(
            port,
            "/api/theme",
            method="POST",
            body=b"name=bogus",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(status, HTTPStatus.BAD_REQUEST)
        payload = json.loads(body)
        self.assertIn("lair", payload["error"])
        self.assertEqual(payload["available"], ["lair", "cyber"])

    def test_scene_switch_endpoint(self):
        seen = []

        def switcher(name):
            seen.append(name)
            return name if name in ("theme", "dragon", "both") else None

        ui, port = self._start(shared_state=self._stub_with_plugins())
        ui.set_scene_switcher(switcher)
        status, _, body = self._get(
            port,
            "/api/scene",
            method="POST",
            body=b"name=dragon",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(json.loads(body), {"active": "dragon"})
        status, _, _ = self._get(
            port,
            "/api/scene",
            method="POST",
            body=b'{"name": "both"}',
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, HTTPStatus.OK)
        status, _, _ = self._get(
            port,
            "/api/scene",
            method="POST",
            body=b"name=bogus",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(status, HTTPStatus.BAD_REQUEST)
        self.assertEqual(seen, ["dragon", "both", "bogus"])

    def test_scene_switch_returns_400_when_not_wired(self):
        ui, port = self._start(shared_state=self._stub_with_plugins())
        status, _, body = self._get(
            port,
            "/api/scene",
            method="POST",
            body=b"name=theme",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(status, HTTPStatus.BAD_REQUEST)
        self.assertIn("error", json.loads(body))

    def test_scene_switch_uses_screen_source_scene_and_persists(self):
        config_text = (
            "enabled = true\n\n"
            "[plugins.display]\n"
            "# keep this comment\n"
            'scene = "theme"\n'
            "window = true\n"
        )
        ui, port = self._start(config_text, shared_state=self._stub_with_plugins())

        class ScreenSource:
            def __init__(self):
                self.scene = "theme"
                self._lock = threading.Lock()

            def frame_png(self):
                return b"\x89PNG fake"

        source = ScreenSource()
        ui.set_screen_source(source)
        status, _, body = self._get(
            port,
            "/api/scene",
            method="POST",
            body=b"name=dragon",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(json.loads(body), {"active": "dragon"})
        self.assertEqual(source.scene, "dragon")
        saved = ui.config_path.read_text(encoding="utf-8")
        self.assertIn('scene = "dragon"', saved)
        self.assertIn("# keep this comment", saved)
        self.assertIn("window = true", saved)
        self.assertEqual(tomllib.loads(saved)["plugins"]["display"]["scene"], "dragon")

        status, _, _ = self._get(
            port,
            "/api/scene",
            method="POST",
            body=b'{"name": "rotate"}',
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(source.scene, "rotate")

        status, _, _ = self._get(
            port,
            "/api/scene",
            method="POST",
            body=b"name=bogus",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(status, HTTPStatus.BAD_REQUEST)
        self.assertEqual(source.scene, "rotate")
        self.assertIn('scene = "rotate"', ui.config_path.read_text(encoding="utf-8"))

    def test_scene_switch_prefers_screen_source_set_scene_method(self):
        ui, port = self._start(shared_state=self._stub_with_plugins())
        calls = []

        class ScreenSource:
            scene = "theme"

            def set_scene(self, name):
                calls.append(name)
                if name not in ("theme", "dragon", "both", "rotate"):
                    return None
                self.scene = name
                return name

        source = ScreenSource()
        ui.set_screen_source(source)
        status, _, body = self._get(
            port,
            "/api/scene",
            method="POST",
            body=b"name=both",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(json.loads(body), {"active": "both"})
        self.assertEqual(calls, ["both"])
        self.assertEqual(source.scene, "both")

    def test_scene_switch_appends_scene_into_display_table_when_absent(self):
        config_text = (
            "enabled = true\n\n"
            "[plugins.display]\n"
            "window = true\n"
            "\n"
            "[plugins.loki_animation]\n"
            "enabled = true\n"
        )
        ui, port = self._start(config_text, shared_state=self._stub_with_plugins())

        class ScreenSource:
            scene = "theme"

        ui.set_screen_source(ScreenSource())
        status, _, _ = self._get(
            port,
            "/api/scene",
            method="POST",
            body=b"name=dragon",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(ui.screen_source.scene, "dragon")
        saved = ui.config_path.read_text(encoding="utf-8")
        parsed = tomllib.loads(saved)
        self.assertEqual(parsed["plugins"]["display"]["scene"], "dragon")
        self.assertTrue(parsed["plugins"]["display"]["window"])
        self.assertTrue(parsed["plugins"]["loki_animation"]["enabled"])
        self.assertLess(saved.index("[plugins.display]"), saved.index('scene = "dragon"'))
        self.assertLess(saved.index('scene = "dragon"'), saved.index("[plugins.loki_animation]"))
        status, _, _ = self._get(
            port,
            "/api/scene",
            method="POST",
            body=b"name=both",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(status, HTTPStatus.OK)
        saved = ui.config_path.read_text(encoding="utf-8")
        self.assertEqual(saved.count("scene = "), 1)
        self.assertEqual(tomllib.loads(saved)["plugins"]["display"]["scene"], "both")

    def test_scene_switch_without_display_table_still_switches_live(self):
        ui, port = self._start("enabled = true\n", shared_state=self._stub_with_plugins())

        class ScreenSource:
            scene = "theme"

        source = ScreenSource()
        ui.set_screen_source(source)
        status, _, _ = self._get(
            port,
            "/api/scene",
            method="POST",
            body=b"name=dragon",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(source.scene, "dragon")
        self.assertEqual(ui.config_path.read_text(encoding="utf-8"), "enabled = true\n")


class TestStatsPayload(StatsTestBase):
    def test_api_stats_carries_every_stubbed_section(self):
        ui, port = self._start(self._plugin_config(), shared_state=self._stub_with_plugins(), files=self._plugin_files())
        status, _, body = self._get(port, "/api/stats")
        self.assertEqual(status, HTTPStatus.OK)
        payload = json.loads(body)

        self.assertEqual(payload["system"]["cpu_temp"], 48.5)
        self.assertEqual(payload["system"]["ram"], "100 / 4000 MB")
        self.assertEqual(payload["uptime"], "3m 12s")
        self.assertEqual(payload["uptime_seconds"], 192)
        self.assertEqual(payload["companion"]["stage"], "adult")
        self.assertEqual(payload["companion"]["level"], 4)
        self.assertEqual(payload["companion"]["xp_next"], 50)

        brain = payload["a2c_brain"]
        self.assertEqual(brain["current_action"], "scan")
        self.assertEqual(brain["action_probs"], {"scan": 0.6, "idle": 0.4})
        self.assertEqual(brain["steps"], 7)
        self.assertEqual(brain["source"], "bettercap")

        self.assertEqual(payload["krawl"]["honeypot_triggers"], 3)
        self.assertEqual(payload["krawl"]["credentials_captured"], 2)

        themes = payload["themes"]
        self.assertEqual(themes["active"], "cyber")
        self.assertEqual(themes["label"], "Cyber")
        self.assertEqual(themes["scene"], "theme")
        self.assertEqual(themes["scenes"], ["theme", "dragon", "both"])
        self.assertEqual(payload["scene"]["active"], "theme")

        chips = {item["name"]: item["text"] for item in payload["chips"]}
        self.assertEqual(chips["a2c_brain"], "A2C I scan 64%")
        self.assertEqual(chips["themes"], "THEME cyber")
        self.assertEqual(payload["ui"]["chips"]["capture_engines"], "CAP 1 run/13")
        self.assertEqual(payload["ui"]["renderers"], ["loki_animation", "themes", "capture_engines", "a2c_brain"])
        self.assertEqual(payload["ui"]["rendered"], 42)
        self.assertEqual(payload["logs"], ["started loki", "capture engines ready"])

    def test_tools_rows_cover_every_engine_and_plugin_with_fix(self):
        ui, port = self._start(self._plugin_config(), shared_state=self._stub_with_plugins(), files=self._plugin_files())
        status, _, body = self._get(port, "/api/stats")
        payload = json.loads(body)
        tools = payload["tools"]
        engines = {row["name"]: row for row in tools["engines"]}
        plugins = {row["name"]: row for row in tools["plugins"]}

        for name in _stub_engines():
            self.assertIn(name, engines)
        expected_engine_states = {
            "bettercap": "RUN",
            "mimikatz": "FALLBACK",
            "kismet": "FALLBACK",
            "wifite2": "RUN",
            "airgeddon": "FALLBACK",
            "marauder": "HW",
            "gps": "RUN",
            "hcxtools": "RUN",
            "hashcat": "RUN",
            "wpa_sec": "OPTIONAL",
            "onlinehashcrack": "OPTIONAL",
            "webgpsmap": "RUN",
            "wigle": "RUN",
        }
        for name, state in expected_engine_states.items():
            self.assertEqual(engines[name]["state"], state, name)

        self.assertIn("pid 4242", engines["bettercap"]["reason"])
        self.assertIn("mimikatz", engines["mimikatz"]["reason"])
        self.assertIn("sudo apt-get install -y mimikatz", engines["mimikatz"]["fix"])
        self.assertIn("pypykatz", engines["mimikatz"]["fix"])
        self.assertEqual(engines["kismet"]["reason"], "exit code 1")
        self.assertIn("sudo apt install kismet", engines["kismet"]["fix"])
        self.assertIn("ESP32 Marauder", engines["marauder"]["reason"])
        self.assertIn("ESP32Marauder", engines["marauder"]["fix"])
        self.assertEqual(engines["wpa_sec"]["reason"], "set api_key or LOKI_WPA_SEC_API_KEY")
        self.assertIn("api_key", engines["wpa_sec"]["fix"])
        self.assertEqual(engines["onlinehashcrack"]["reason"], "set email for onlinehashcrack")
        self.assertIn("email", engines["onlinehashcrack"]["fix"])
        self.assertIn("wrote index", engines["webgpsmap"]["reason"])
        self.assertIn("exported 4 rows", engines["wigle"]["reason"])
        self.assertIn("git clone", engines["wifite2"]["fix"])
        self.assertIn("kimocoder/wifite2", engines["wifite2"]["fix"])
        self.assertIn("airgeddon", engines["airgeddon"]["fix"])

        for name in ("loki_animation", "capture_engines", "themes", "a2c_brain", "krawl_honeypot", "display-password"):
            self.assertEqual(plugins[name]["state"], "RUN", name)
        self.assertEqual(plugins["demo_plugin"]["state"], "FALLBACK")
        self.assertIn("not loaded", plugins["demo_plugin"]["reason"])
        self.assertEqual(plugins["dormant_plugin"]["state"], "FALLBACK")
        self.assertIn("/api/plugins/toggle", plugins["dormant_plugin"]["fix"])
        self.assertIn("\"plugin\": \"dormant_plugin\"", plugins["dormant_plugin"]["fix"])

        all_rows = tools["engines"] + tools["plugins"]
        for row in all_rows:
            self.assertIn(row["state"], ALLOWED_STATES, row["name"])
            self.assertTrue(row["reason"].strip(), row["name"])
            self.assertTrue(row["fix"].strip(), row["name"])
            self.assertTrue(row["name"].strip())

        summary = tools["summary"]
        self.assertEqual(summary["total"], len(all_rows))
        self.assertEqual(summary["run"], sum(1 for row in all_rows if row["state"] == "RUN"))
        self.assertEqual(summary["fallback"], sum(1 for row in all_rows if row["state"] == "FALLBACK"))
        self.assertEqual(summary["optional"], sum(1 for row in all_rows if row["state"] == "OPTIONAL"))
        self.assertEqual(summary["hw"], sum(1 for row in all_rows if row["state"] == "HW"))

    def test_stats_merges_capture_engines_tools_items(self):
        shared = _stub_shared_state()
        shared["tools"] = {
            "updated": 123.0,
            "summary": {
                "total": 4,
                "running": 1,
                "degraded": 1,
                "hardware": 1,
                "optional": 1,
                "missing": 0,
                "unconfigured": 0,
            },
            "items": [
                {
                    "id": "engine:bettercap",
                    "name": "bettercap",
                    "kind": "engine",
                    "category": "native",
                    "mode": "daemon",
                    "status": "running",
                    "state": "RUN",
                    "reason": "running pid 4242",
                    "fix": "",
                    "fix_command": "sudo systemctl restart loki",
                },
                {
                    "id": "engine:mimikatz",
                    "name": "mimikatz",
                    "kind": "engine",
                    "category": "native",
                    "mode": "periodic",
                    "status": "degraded",
                    "state": "DEGR",
                    "reason": "Python stand-in active; mimikatz not on PATH",
                    "fix": "install",
                    "fix_command": "sudo apt install mimikatz",
                },
                {
                    "id": "engine:wpa_sec",
                    "name": "wpa_sec",
                    "kind": "cloud-optional",
                    "category": "optional",
                    "mode": "helper",
                    "status": "degraded",
                    "state": "DEGR",
                    "reason": "local upload stub; set api_key",
                    "fix": "",
                    "fix_command": "wpa-sec key command",
                },
                {
                    "id": "engine:marauder",
                    "name": "marauder",
                    "kind": "hardware",
                    "category": "hardware",
                    "mode": "daemon",
                    "status": "hardware",
                    "state": "HW",
                    "reason": "ESP32 not attached",
                    "fix": "",
                    "fix_command": "git clone --depth 1 https://github.com/justcallmekoko/ESP32Marauder",
                },
                {
                    "id": "plugin:themes",
                    "name": "themes",
                    "kind": "plugin",
                    "category": "plugin",
                    "mode": "plugin",
                    "status": "running",
                    "state": "RUN",
                    "reason": "loaded",
                    "fix": "",
                    "fix_command": "sudo systemctl restart loki",
                },
            ],
        }
        ui, port = self._start(self._plugin_config(), shared_state=shared, files=self._plugin_files())
        status_payload = json.loads(self._get(port, "/api/status")[2])
        self.assertIn("tools", status_payload)
        self.assertEqual(len(status_payload["tools"]["items"]), 5)
        self.assertNotIn("missing", json.dumps(status_payload["tools"]).lower())
        self.assertNotIn("unconfigured", json.dumps(status_payload["tools"]).lower())

        payload = json.loads(self._get(port, "/api/stats")[2])
        engines = {row["name"]: row for row in payload["tools"]["engines"]}
        self.assertEqual(len(payload["tools"]["engines"]), 16)
        self.assertEqual(engines["bettercap"]["state"], "RUN")
        self.assertEqual(engines["bettercap"]["reason"], "running pid 4242")
        self.assertEqual(engines["mimikatz"]["state"], "FALLBACK")
        self.assertEqual(engines["mimikatz"]["reason"], "Python stand-in active; mimikatz not on PATH")
        self.assertEqual(engines["mimikatz"]["fix"], "sudo apt install mimikatz")
        self.assertEqual(engines["wpa_sec"]["state"], "OPTIONAL")
        self.assertEqual(engines["wpa_sec"]["fix"], "wpa-sec key command")
        self.assertEqual(engines["marauder"]["state"], "HW")
        self.assertEqual(engines["marauder"]["reason"], "ESP32 not attached")
        plugins = {row["name"]: row for row in payload["tools"]["plugins"]}
        self.assertEqual(plugins["themes"]["state"], "RUN")
        self.assertEqual(plugins["themes"]["reason"], "loaded")
        self.assertEqual(plugins["themes"]["fix"], "sudo systemctl restart loki")
        self.assertIn("tools_state", payload)
        body = json.dumps(payload)
        self.assertNotIn("missing", body.lower())
        self.assertNotIn("unconfigured", body.lower())

    def test_api_stats_and_stats_page_drop_forbidden_words(self):
        ui, port = self._start(self._plugin_config(), shared_state=self._stub_with_plugins(), files=self._plugin_files())
        _, _, body = self._get(port, "/api/stats")
        self.assertNotIn("missing", body.decode("utf-8").lower())
        self.assertNotIn("unconfigured", body.decode("utf-8").lower())
        _, _, page = self._get(port, "/stats")
        self.assertNotIn("missing", page.decode("utf-8").lower())
        self.assertNotIn("unconfigured", page.decode("utf-8").lower())
        _, _, dashboard = self._get(port, "/")
        self.assertNotIn("missing", dashboard.decode("utf-8").lower())
        self.assertNotIn("unconfigured", dashboard.decode("utf-8").lower())

    def test_stats_snapshot_retries_when_main_loop_mid_rebuild(self):
        from unittest import mock

        ui = ConfigWebUI("config.toml", shared_state={"system": {}})
        full = {
            "stage": "egg",
            "ui": {"rendered": 5, "renderers": ["themes"], "chips": {"themes": "THEME cyber"}, "status": "ok"},
            "themes": {"active": "cyber", "label": "Cyber", "available": ["cyber"]},
        }
        partial = {"stage": "egg"}
        with mock.patch.object(ui, "_status_snapshot", side_effect=[partial, partial, full]) as patched:
            snapshot = ui._stats_snapshot()
        self.assertGreaterEqual(patched.call_count, 2)
        self.assertEqual(snapshot["ui"]["rendered"], 5)
        self.assertEqual(snapshot["themes"]["active"], "cyber")

    def test_stats_snapshot_keeps_last_complete_blocks(self):
        from unittest import mock

        ui = ConfigWebUI("config.toml", shared_state={})
        full = {
            "ui": {"rendered": 5, "renderers": ["themes"], "chips": {"themes": "THEME cyber"}},
            "themes": {"active": "cyber", "label": "Cyber", "available": ["cyber"]},
            "a2c_brain": {"current_action": "scan"},
            "krawl": {"online": True},
            "capture_engines": {"engines": {"bettercap": {"status": "running"}}},
        }
        empty = {}
        with mock.patch.object(ui, "_status_snapshot", side_effect=[full, empty, empty]):
            first = ui._stats_snapshot()
            second = ui._stats_snapshot()
        self.assertEqual(first["ui"]["rendered"], 5)
        self.assertEqual(second["ui"]["rendered"], 5)
        self.assertEqual(second["themes"]["active"], "cyber")
        self.assertEqual(second["a2c_brain"]["current_action"], "scan")
        self.assertTrue(second["krawl"]["online"])
        self.assertIn("bettercap", second["tools"]["engines"][0]["name"] + ",".join(r["name"] for r in second["tools"]["engines"]))

    def test_stats_snapshot_survives_partial_or_junk_shared_state(self):
        junk_states = [
            {},
            {
                "capture_engines": "nope",
                "a2c_brain": None,
                "themes": 5,
                "plugins": "bad",
                "ui": [],
                "krawl": 3,
                "system": "x",
                "logs": 9,
                "dragon": "bad",
            },
            {"capture_engines": {"engines": "bad", "summary": "bad", "cracks": "bad"}},
        ]
        for shared in junk_states:
            with self.subTest(shared=shared):
                ui, port = self._start(shared_state=shared)
                status, _, body = self._get(port, "/api/stats")
                self.assertEqual(status, HTTPStatus.OK)
                payload = json.loads(body)
                rows = payload["tools"]["engines"] + payload["tools"]["plugins"]
                self.assertGreater(len(payload["tools"]["engines"]), 0)
                for row in rows:
                    self.assertIn(row["state"], ALLOWED_STATES)
                    self.assertTrue(row["reason"].strip())
                    self.assertTrue(row["fix"].strip())
                self.assertIn("cpu_temp", payload["system"])
                self.assertIn("chips", payload)
                self.assertIn("scene", payload)

    def test_ui_page_and_scene_fields_pass_through(self):
        shared = {
            "themes": {"active": "cyber", "label": "Cyber", "available": ["cyber"], "scene": "both"},
            "ui": {
                "rendered": 9,
                "renderers": ["themes", "loki_animation"],
                "chips": {"themes": "THEME cyber"},
                "active_renderer": "themes",
                "status": "ok",
                "page": "stats",
                "pages": ["screen", "stats", "tools"],
                "scene": "both",
                "active_scene": "both",
                "start_page": "screen",
                "touch_swipe": True,
                "rotate_seconds": 0,
            },
        }
        ui = ConfigWebUI("config.toml", shared_state=shared)
        status = ui._status_snapshot()
        self.assertEqual(status["ui"]["page"], "stats")
        self.assertEqual(status["ui"]["pages"], ["screen", "stats", "tools"])
        self.assertEqual(status["ui"]["active_scene"], "both")
        self.assertEqual(status["ui"]["touch_swipe"], True)
        self.assertEqual(status["ui"]["rotate_seconds"], 0)
        self.assertEqual(status["ui"]["scene"], "both")
        self.assertEqual(status["themes"]["scene"], "both")
        self.assertEqual(status["themes"]["scenes"], ["theme", "dragon", "both", "rotate"])
        stats = ui._stats_snapshot()
        self.assertEqual(stats["scene"]["active"], "both")
        self.assertEqual(stats["ui"]["page"], "stats")
        self.assertEqual(stats["ui"]["scene"], "both")

    def test_stats_scene_prefers_configured_scene_and_lists_default_options(self):
        shared = {
            "ui": {
                "rendered": 3,
                "scene": "rotate",
                "active_scene": "dragon",
                "pages": ["scene", "stats", "tools"],
                "page": "scene",
            },
        }
        ui = ConfigWebUI("config.toml", shared_state=shared)
        stats = ui._stats_snapshot()
        self.assertEqual(stats["scene"]["active"], "rotate")
        self.assertEqual(stats["scene"]["options"], ["theme", "dragon", "both", "rotate"])
        self.assertEqual(stats["themes"]["scenes"], ["theme", "dragon", "both", "rotate"])
        self.assertEqual(stats["ui"]["scene"], "rotate")
        self.assertEqual(stats["ui"]["active_scene"], "dragon")

    def test_uptime_falls_back_to_web_ui_age_and_honors_system_override(self):
        ui = ConfigWebUI("config.toml", shared_state={})
        ui._started_at -= 65
        snapshot = ui._stats_snapshot()
        self.assertGreaterEqual(snapshot["uptime_seconds"], 65)
        self.assertTrue(snapshot["uptime"].endswith("s"))
        ui.shared_state["system"] = {"uptime_seconds": 3725}
        snapshot = ui._stats_snapshot()
        self.assertEqual(snapshot["uptime"], "1h 2m")
        ui.shared_state["system"] = {"uptime": "2d 3h"}
        self.assertEqual(ui._stats_snapshot()["uptime"], "2d 3h")


class TestStatsPage(StatsTestBase):
    def test_stats_page_has_every_section_and_links_back(self):
        ui, port = self._start(shared_state=self._stub_with_plugins())
        _, _, body = self._get(port, "/stats")
        page = body.decode("utf-8")
        for slot in ("system", "companion", "a2c", "krawl", "theme", "chips", "ui", "engines", "plugins", "tools", "logs"):
            self.assertIn(f'data-stat="{slot}"', page, slot)
        for field in ("cpu_temp", "cpu_load", "ram", "uptime", "stage", "level", "mood", "hunger", "water", "xp_text"):
            self.assertIn(f'data-field="{field}"', page, field)
        for bar in ("cpu_temp", "cpu_load", "ram_pct", "xp"):
            self.assertIn(f'data-bar="{bar}"', page, bar)
        self.assertIn('href="/"', page)
        self.assertIn('href="/config"', page)
        self.assertIn('href="/api/stats"', page)
        self.assertIn('href="/#tools"', page)
        self.assertIn("LokiStats.poll(document", page)
        self.assertIn("LokiStats.bindCopy(document)", page)
        self.assertIn("LokiStats.startScreen(", page)

    def test_dashboard_is_four_swipe_pages_with_tabs_and_links(self):
        ui, port = self._start(shared_state=self._stub_with_plugins())
        _, _, body = self._get(port, "/")
        page = body.decode("utf-8")
        # The web pager mirrors the device page order: scene -> brain -> tools -> krawl.
        pages = ("scene", "brain", "tools", "krawl")
        self.assertIn("const PAGES = ['scene', 'brain', 'tools', 'krawl'];", page)
        for name in pages:
            self.assertIn(f'id="pane-{name}"', page)
            self.assertIn(f'data-page="{name}"', page)
            self.assertIn(f'id="tab-{name}"', page)
        self.assertEqual(
            [page.index(f'id="pane-{name}"') for name in pages],
            sorted(page.index(f'id="pane-{name}"') for name in pages),
        )
        self.assertEqual(
            [page.index(f'id="tab-{name}"') for name in pages],
            sorted(page.index(f'id="tab-{name}"') for name in pages),
        )
        # The old web-only page ids (screen / stats) are gone; old #hash bookmarks
        # still resolve through the alias table (screen -> scene, stats -> brain).
        for gone in ("pane-screen", "pane-stats", "tab-screen", "tab-stats"):
            self.assertNotIn(gone, page)
        self.assertIn("const HASH_ALIASES = { screen: 'scene', game: 'scene', stats: 'brain', a2c: 'brain', map: 'krawl', crawl: 'krawl' };", page)
        self.assertIn('role="tablist"', page)
        self.assertIn('role="tab"', page)
        self.assertIn('id="pager"', page)
        self.assertIn("scroll-snap-type: x mandatory", page)
        self.assertIn("touch-action: pan-x pan-y", page)
        self.assertIn("pointerdown", page)
        self.assertIn("pointerup", page)
        self.assertIn('href="/stats"', page)
        self.assertIn('href="/api/stats"', page)
        self.assertIn("LokiStats.renderStats(document", page)
        self.assertIn('id="theme-select"', page)
        self.assertIn('id="scene-select"', page)
        self.assertIn('id="scene-note"', page)
        self.assertIn("/api/scene", page)
        self.assertIn('src="/static/loki_stats.js"', page)
        # The dashboard must not contain its own rotating-panel code anymore.
        self.assertNotIn("active_renderer =", page)
        # Scene pane: live mirror plus the device's FEED / PLAY buttons.
        scene_pane = page[page.index('id="pane-scene"'):page.index('id="pane-brain"')]
        self.assertIn('id="scene-action-status"', scene_pane)
        self.assertIn('class="scene-action', scene_pane)
        self.assertIn('data-kind="feed"', scene_pane)
        self.assertIn('data-kind="play"', scene_pane)
        # Tools pane keeps the plugin manager and logs; the Krawl map has its own pane.
        tools_pane = page[page.index('id="pane-tools"'):page.index('id="pane-krawl"')]
        krawl_pane = page[page.index('id="pane-krawl"'):]
        self.assertIn('id="plugins-list"', tools_pane)
        self.assertIn('id="plugin-search"', tools_pane)
        self.assertIn('id="terminal-log"', tools_pane)
        self.assertNotIn('id="kmap-card"', tools_pane)
        self.assertIn('id="kmap-card"', krawl_pane)
        self.assertIn('data-stat="tools"', page)
        self.assertIn('data-stat="engines"', page)
        self.assertIn('data-stat="plugins"', page)

    def test_dashboard_panes_and_slots_stay_in_order(self):
        page = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        # Brain pane: system metrics come before the capture-engine slot.
        self.assertLess(page.index('id="ram-usage"'), page.index('data-stat="engines"'))
        self.assertLess(page.index('data-stat="engines"'), page.index('id="pane-tools"'))
        # Tools pane: plugin manager then logs; the Krawl map moved to its own pane.
        self.assertLess(page.index('id="pane-tools"'), page.index('id="terminal-log"'))
        self.assertLess(page.index('id="terminal-log"'), page.index('id="pane-krawl"'))
        self.assertLess(page.index('id="pane-krawl"'), page.index('id="kmap-card"'))

    def test_dashboard_pager_matches_device_default_pages(self):
        from loki_ui import DEFAULT_PAGES
        page = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(tuple(DEFAULT_PAGES), ("scene", "brain", "tools", "krawl"))
        # The web pager stays in the same order as the device pages.
        self.assertIn(
            "const PAGES = [" + ", ".join(f"'{name}'" for name in DEFAULT_PAGES) + "];",
            page,
        )
        for name in ("brain", "tools", "krawl"):
            self.assertIn(f'data-goto="{name}"', page)
            self.assertIn(f'href="#{name}"', page)
        # The standalone /stats page links to the same anchors.
        stats_page = (ROOT / "templates" / "stats.html").read_text(encoding="utf-8")
        for name in DEFAULT_PAGES:
            self.assertIn(f'href="/#{name}"', stats_page)


@unittest.skipUnless(NODE, "node is required to run the shared stats renderer")
class TestStatsRendererWithNode(unittest.TestCase):
    def _fetch(self, port, path):
        with urlopen(f"http://127.0.0.1:{port}{path}") as response:
            return response.read()

    def test_stats_page_renders_all_sections_from_stubbed_payload(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        plugin_dir = root / "plugins"
        plugin_dir.mkdir()
        (plugin_dir / "demo_plugin.py").write_text("# demo\n", encoding="utf-8")
        (plugin_dir / "dormant_plugin.py").write_text("# dormant\n", encoding="utf-8")
        config_path = root / "config.toml"
        config_path.write_text(
            "enabled = true\n\n[main.plugins]\n"
            f'directory = "{plugin_dir.as_posix()}"\n\n'
            "[main.plugins.demo_plugin]\nenabled = true\n\n"
            "[main.plugins.dormant_plugin]\nenabled = false\n",
            encoding="utf-8",
        )
        ui = ConfigWebUI(config_path, port=0, shared_state=_stub_shared_state())
        ui.start()
        self.addCleanup(ui.stop)
        port = ui.server.server_address[1]
        payload = json.loads(self._fetch(port, "/api/stats"))
        partial = {
            "capture_engines": {
                "engines": {
                    "bettercap": {"status": "missing", "summary": "WiFi recon", "install": "apt install bettercap"},
                    "wpa_sec": {"status": "unconfigured", "last_result": "set api_key"},
                    "marauder": {"status": "missing"},
                }
            },
            "plugins": [{"name": "p1", "status": "active"}],
            "ui": {
                "status": "CAP 0 run/13 | 9 missing",
                "chips": {"capture_engines": "CAP 0 run/13 | 9 missing"},
            },
            "logs": ["helper reports 2 missing binaries and 1 unconfigured key"],
        }
        results = _node_harness_results(payload, partial, {})

        rendered = results["payload"]
        slots = rendered["slots"]
        for name, content in slots.items():
            self.assertTrue(content.strip(), f"slot {name} rendered blank")
        self.assertIn("scan", slots["a2c"])
        self.assertIn("60%", slots["a2c"])
        self.assertIn("7", slots["a2c"])
        self.assertIn("bettercap", slots["a2c"])
        self.assertIn("3", slots["krawl"])
        self.assertIn("Cyber", slots["theme"])
        self.assertIn("theme", slots["theme"])
        self.assertIn("A2C I scan 64%", slots["chips"])
        self.assertIn("loki_animation", slots["ui"])
        self.assertIn("RUN", slots["engines"])
        self.assertIn("FALLBACK", slots["engines"])
        self.assertIn("OPTIONAL", slots["engines"])
        self.assertIn("HW", slots["engines"])
        self.assertIn("bettercap", slots["engines"])
        self.assertIn("loki_animation", slots["plugins"])
        self.assertIn("demo_plugin", slots["plugins"])
        self.assertIn("dormant_plugin", slots["tools"])
        self.assertIn("AIRGEDDON", slots["tools"].upper())
        self.assertIn("started loki", slots["logs"])

        fields = rendered["fields"]
        self.assertEqual(fields["cpu_temp"], "48.5 °C")
        self.assertEqual(fields["cpu_load"], "12 %")
        self.assertEqual(fields["ram"], "100 / 4000 MB")
        self.assertEqual(fields["uptime"], "3m 12s")
        self.assertEqual(fields["stage"], "adult")
        self.assertEqual(fields["level"], "4")
        self.assertEqual(fields["mood"], "happy")
        self.assertEqual(fields["hunger"], "30")
        self.assertEqual(fields["water"], "20")
        self.assertEqual(fields["xp_text"], "12 / 50")
        self.assertEqual(rendered["bars"]["cpu_temp"], "48.5%")
        self.assertEqual(rendered["bars"]["ram_pct"], "2.5%")
        self.assertEqual(rendered["bars"]["xp"], "24%")

        rows = rendered["rows"]
        self.assertEqual(rows["bettercap"], "RUN")
        self.assertEqual(rows["mimikatz"], "FALLBACK")
        self.assertEqual(rows["wifite2"], "RUN")
        self.assertEqual(rows["marauder"], "HW")
        self.assertEqual(rows["wpa_sec"], "OPTIONAL")
        self.assertEqual(rows["onlinehashcrack"], "OPTIONAL")
        self.assertEqual(rows["loki_animation"], "RUN")
        self.assertEqual(rows["demo_plugin"], "FALLBACK")
        self.assertGreater(rendered["copies"], 0)

        visible = rendered["text"].lower()
        self.assertNotIn("missing", visible)
        self.assertNotIn("unconfigured", visible)

        partial_out = results["partial"]
        self.assertEqual(partial_out["rows"]["bettercap"], "FALLBACK")
        self.assertEqual(partial_out["rows"]["wpa_sec"], "OPTIONAL")
        self.assertEqual(partial_out["rows"]["marauder"], "HW")
        self.assertEqual(partial_out["rows"]["p1"], "RUN")
        self.assertIn("bettercap", partial_out["slots"]["engines"])
        partial_text = partial_out["text"].lower()
        self.assertNotIn("missing", partial_text)
        self.assertNotIn("unconfigured", partial_text)

        empty = results["empty"]
        for name, content in empty["slots"].items():
            self.assertTrue(content.strip(), f"empty payload rendered blank slot {name}")
        self.assertIn("No capture engines", empty["slots"]["engines"])
        self.assertIn("RUN 0", empty["slots"]["tools"])
        for name, value in empty["fields"].items():
            self.assertTrue(value.strip(), f"empty payload rendered blank field {name}")

        self.assertTrue(results["junkOk"])
        self.assertTrue(results["bindOk"])

        self.assertNotIn("originErr", results)
        self.assertEqual(results["originWin"], "http://127.0.0.1:8082/api/stats")
        self.assertEqual(results["originNoWin"], "/api/stats")
        self.assertEqual(results["originAbs"], "http://example.test/x")
        self.assertEqual(results["pollUrls"], ["http://127.0.0.1:8082/api/stats"])


if __name__ == "__main__":
    unittest.main()
