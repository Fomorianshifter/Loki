"""Tests for plugins/loot_vault.py, tools/loot_vault.py and the repo_audit vault rules."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
for _path in (str(REPO_ROOT), str(TOOLS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import repo_audit  # noqa: E402

PLUGIN_PATH = REPO_ROOT / "plugins" / "loot_vault.py"
CLI_PATH = TOOLS_DIR / "loot_vault.py"


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LV = _load_module("loki_loot_vault_test", PLUGIN_PATH)
CLI = _load_module("loki_loot_vault_cli_test", CLI_PATH)


class _FakeLoki:
    def __init__(self, config=None):
        self.config = config or {}
        self.shared_state = {}


def _read_jsonl(path):
    path = Path(path)
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _make(root, **cfg):
    config = {"root": str(root)}
    config.update(cfg)
    plugin = LV.LootVault(config)
    loki = _FakeLoki()
    plugin.on_start(loki)
    return plugin, loki


def _full_frame(now=None):
    ts = 1700000000.0 if now is None else now
    return {
        "capture_engines": {
            "cracks": [
                {"ssid": "CafeNet", "passwd": "latte", "mac": "AA:BB:CC:DD:EE:FF",
                 "rssi": -61, "source": "hashcat.potfile", "key": "CafeNet|latte"},
                {"ssid": "CORP\\alice", "passwd": "Secret123",
                 "source": "mimikatz.potfile", "key": "CORP\\alice|Secret123"},
            ],
            "summary": {"running": 4, "total": 15},
        },
        "display-password": {"ssid": "CafeNet", "passwd": "latte", "rssi": -60, "demo": False},
        "bettercap": {
            "ap_count": 12, "client_count": 18,
            "aps": [{"bssid": "11:22:33:44:55:66", "ssid": "Neighbor", "channel": 6, "rssi": -70}],
            "clients": [{"mac": "AA:AA:AA:AA:AA:AA", "hostname": "phone", "ip": "10.0.0.9", "ssid": "Neighbor"}],
        },
        "flipper_events": [{"id": 7, "kind": "subghz", "name": "SubGHz-433", "ts": ts}],
        "flipper": {"events_count": 1, "connected": True, "battery": 87, "last_event": {"id": 7, "kind": "subghz", "name": "SubGHz-433"}},
        "krawl_map": {"entries": [{"ip": "1.2.3.4", "city": "Berlin", "country": "DE", "lat": 52.5,
                                   "lon": 13.4, "requests": 5, "last_seen": ts}]},
        "krawl": {"honeypot_triggers": 2, "credentials_captured": 1, "attack_detections": 3, "online": True},
        "h4x_tools": {"results": [{"id": "r1", "tool": "username", "username": "bob",
                                   "result": "ssh bob@10.0.0.5"}]},
        "gps": {"lat": 52.52, "lon": 13.405},
        "place": {"ssid": "Neighbor", "lat": 52.52, "lon": 13.405, "city": "Berlin", "country": "DE"},
    }


# ---------------------------------------------------------------------------
# Pure helpers


class HelperTests(unittest.TestCase):
    def test_default_vault_root_is_env_first_then_xdg_then_home(self):
        self.assertEqual(
            LV.default_vault_root({"LOKI_VAULT_ROOT": "/v"}, home="/home/pi"),
            Path("/v"),
        )
        self.assertEqual(
            LV.default_vault_root({"LOKI_STATE_DIR": "/s"}, home="/home/pi"),
            Path("/s") / "vault",
        )
        self.assertEqual(
            LV.default_vault_root({"XDG_DATA_HOME": "/x"}, home="/home/pi"),
            Path("/x") / "loki" / "vault",
        )
        self.assertEqual(
            LV.default_vault_root({}, home="/home/pi"),
            Path("/home/pi") / ".local" / "share" / "loki" / "vault",
        )

    def test_default_root_config_value_overrides_env(self):
        with mock.patch.dict(os.environ, {"LOKI_VAULT_ROOT": "/env/vault"}):
            self.assertEqual(LV.LootVault({}).root, Path(os.path.expanduser("/env/vault")))
            self.assertEqual(LV.LootVault({"root": "/cfg/vault"}).root, Path(os.path.expanduser("/cfg/vault")))

    def test_json_safe_handles_nan_sets_bytes_paths_objects_and_cycles(self):
        cyclic = {}
        cyclic["self"] = cyclic
        raw = {
            "nan": float("nan"), "inf": float("inf"), "set": {1, 2}, "bytes": b"hi",
            "path": Path("/x"), "obj": object(), "cyclic": cyclic,
            "nested": [{"a": float("-inf"), "b": (1, 2)}],
        }
        safe = LV.json_safe(raw)
        text = json.dumps(safe, allow_nan=False)
        self.assertIn('"nan": null', text)
        self.assertIsNone(safe["nan"])
        self.assertIsNone(safe["inf"])
        self.assertEqual(sorted(safe["set"]), [1, 2])
        self.assertEqual(safe["bytes"], "hi")
        self.assertEqual(safe["path"], str(Path("/x")))
        self.assertIsInstance(safe["obj"], str)
        self.assertIsNone(safe["cyclic"]["self"])

    def test_stable_id_is_deterministic_and_short(self):
        self.assertEqual(LV.stable_id("a", "b"), LV.stable_id("a", "b"))
        self.assertNotEqual(LV.stable_id("a", "b"), LV.stable_id("a", "c"))
        self.assertEqual(len(LV.stable_id("x")), 16)

    def test_potfile_kind_maps_engine_names(self):
        self.assertEqual(LV.potfile_kind("bettercap.potfile"), "bettercap")
        self.assertEqual(LV.potfile_kind("hashcat.potfile"), "hashcat")
        self.assertEqual(LV.potfile_kind("mimikatz.potfile"), "mimikatz")
        self.assertEqual(LV.potfile_kind("pypykatz.potfile"), "mimikatz")
        self.assertEqual(LV.potfile_kind("wpa_sec.potfile"), "wpa_sec")
        self.assertEqual(LV.potfile_kind("loot.potfile"), "loot")
        self.assertEqual(LV.potfile_kind(""), "capture")
        self.assertEqual(LV.potfile_kind("C:\\runs\\handshakes\\hashcat.potfile"), "hashcat")

    def test_parse_potfile_line_shapes(self):
        wpa = "WPA*02*0123456789abcdef0123456789abcdef*112233445566*223344556677*436166654e6574*6c61747465"
        parsed = LV.parse_potfile_line(wpa, source="hashcat.potfile")
        self.assertEqual((parsed["ssid"], parsed["passwd"]), ("CafeNet", "latte"))
        self.assertEqual(parsed["mac"], "112233445566")
        self.assertEqual(LV.parse_potfile_line("aa:bb:cc:dd:ee:ff:Net:pass", "x")["passwd"], "pass")
        three = LV.parse_potfile_line("AA:BB:CC:DD:EE:FF:Net:pass", "x")
        self.assertEqual(three["ssid"], "Net")
        two = LV.parse_potfile_line("CafeNet:latte", "x")
        self.assertEqual((two["ssid"], two["passwd"], two["key"]), ("CafeNet", "latte", "CafeNet|latte"))
        self.assertIsNone(LV.parse_potfile_line("no separator here"))
        self.assertIsNone(LV.parse_potfile_line(""))

    def test_clean_username_rejects_macs_ips_and_whitespace(self):
        self.assertEqual(LV.clean_username("DOMAIN\\alice"), "alice")
        self.assertEqual(LV.clean_username("  bob "), "bob")
        self.assertEqual(LV.clean_username("AA:BB:CC:DD:EE:FF"), "")
        self.assertEqual(LV.clean_username("10.0.0.5"), "")
        self.assertEqual(LV.clean_username("two words"), "")
        self.assertEqual(LV.clean_username("null"), "")
        self.assertEqual(LV.clean_username(""), "")

    def test_extract_usernames_from_text(self):
        text = "username: bob\nssh alice@10.0.0.5\ncarol@example.com logged in\nuser= dave"
        names = LV.extract_usernames(text)
        for expected in ("bob", "alice", "carol", "dave"):
            self.assertIn(expected, names)


# ---------------------------------------------------------------------------
# Collection from every source shape


class CollectionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.td = Path(self._tmp.name)
        self.root = self.td / "vault"

    def tearDown(self):
        self._tmp.cleanup()

    def _plugin(self, **cfg):
        return _make(self.root, **cfg)

    def test_capture_engines_cracks_split_into_wifi_and_mimikatz(self):
        plugin, _ = self._plugin()
        plugin.on_tick({"capture_engines": {"cracks": [
            {"ssid": "CafeNet", "passwd": "latte", "mac": "AA:BB:CC:DD:EE:FF", "rssi": -61,
             "source": "hashcat.potfile", "key": "CafeNet|latte"},
            {"ssid": "CORP\\alice", "passwd": "Secret123", "source": "mimikatz.potfile"},
        ]}})
        wifi = _read_jsonl(self.root / "creds/wifi/creds.jsonl")
        self.assertEqual(len(wifi), 1)
        rec = wifi[0]
        self.assertEqual((rec["ssid"], rec["passwd"], rec["bssid"], rec["rssi"]), ("CafeNet", "latte", "AA:BB:CC:DD:EE:FF", -61))
        self.assertEqual(rec["source"], "hashcat")
        self.assertTrue(rec["id"].startswith("wifi:"))
        self.assertIn("ts", rec)
        self.assertIn("ap_location", rec)
        mk = _read_jsonl(self.root / "creds/mimikatz/creds.jsonl")
        self.assertEqual(len(mk), 1)
        self.assertEqual(mk[0]["username"], "alice")
        self.assertEqual(mk[0]["domain"], "CORP")
        self.assertEqual(mk[0]["password"], "Secret123")
        self.assertEqual(mk[0]["account"], "CORP\\alice")
        users = (self.root / "creds/usernames/usernames.txt").read_text(encoding="utf-8").splitlines()
        self.assertEqual(users, ["alice"])

    def test_capture_summary_cracks_fallback_when_top_level_missing(self):
        plugin, _ = self._plugin()
        plugin.on_tick({"capture_engines": {"summary": {"cracks": [{"ssid": "A", "passwd": "B", "source": "wpa_sec.potfile"}]}}})
        wifi = _read_jsonl(self.root / "creds/wifi/creds.jsonl")
        self.assertEqual(len(wifi), 1)
        self.assertEqual(wifi[0]["source"], "wpa_sec")

    def test_display_password_state_is_collected(self):
        plugin, _ = self._plugin()
        plugin.on_tick({"display-password": {"ssid": "HomeWiFi", "passwd": "pw1234", "rssi": -50, "demo": False}})
        wifi = _read_jsonl(self.root / "creds/wifi/creds.jsonl")
        self.assertEqual(len(wifi), 1)
        self.assertEqual(wifi[0]["source"], "display-password")
        self.assertEqual(wifi[0]["rssi"], -50)

    def test_display_password_duplicate_of_capture_crack_is_deduped(self):
        plugin, _ = self._plugin()
        plugin.on_tick({
            "capture_engines": {"cracks": [{"ssid": "CafeNet", "passwd": "latte", "source": "hashcat.potfile"}]},
            "display-password": {"ssid": "CafeNet", "passwd": "latte"},
        })
        self.assertEqual(len(_read_jsonl(self.root / "creds/wifi/creds.jsonl")), 1)

    def test_bettercap_counts_make_one_summary_row_per_signature(self):
        plugin, _ = self._plugin()
        frame = {"bettercap": {"ap_count": 12, "client_count": 18}}
        plugin.on_tick(frame)
        plugin.on_tick(frame)
        aps = _read_jsonl(self.root / "networks/aps.jsonl")
        self.assertEqual(len(aps), 1)
        self.assertEqual(aps[0]["kind"], "summary")
        self.assertEqual((aps[0]["ap_count"], aps[0]["client_count"]), (12, 18))
        plugin.on_tick({"bettercap": {"ap_count": 13, "client_count": 18}})
        aps = _read_jsonl(self.root / "networks/aps.jsonl")
        self.assertEqual(len(aps), 2)
        self.assertEqual(aps[1]["ap_count"], 13)

    def test_bettercap_lists_record_aps_and_clients(self):
        plugin, _ = self._plugin()
        plugin.on_tick({"bettercap": {
            "aps": [{"bssid": "11:22:33:44:55:66", "ssid": "Neighbor", "channel": 6, "rssi": -70, "encryption": "WPA2"}],
            "clients": [{"mac": "AA:AA:AA:AA:AA:AA", "hostname": "phone", "ip": "10.0.0.9", "ssid": "Neighbor"}],
        }})
        aps = _read_jsonl(self.root / "networks/aps.jsonl")
        clients = _read_jsonl(self.root / "networks/clients.jsonl")
        self.assertEqual(len(aps), 1)
        self.assertEqual(aps[0]["bssid"], "11:22:33:44:55:66")
        self.assertEqual(aps[0]["channel"], 6)
        self.assertEqual(len(clients), 1)
        self.assertEqual(clients[0]["mac"], "AA:AA:AA:AA:AA:AA")
        self.assertEqual(clients[0]["hostname"], "phone")

    def test_capture_engines_ap_client_lists_and_summary_counts(self):
        plugin, _ = self._plugin()
        plugin.on_tick({"capture_engines": {
            "aps": ["PlainSSID"],
            "summary": {"ap_count": 4, "client_count": 3},
        }})
        aps = _read_jsonl(self.root / "networks/aps.jsonl")
        self.assertEqual(len(aps), 2)
        self.assertEqual(aps[0]["ssid"], "PlainSSID")
        self.assertEqual(aps[1]["kind"], "summary")

    def test_flipper_events_list_last_event_and_counter(self):
        plugin, _ = self._plugin()
        plugin.on_tick({"flipper_events": [{"id": 7, "kind": "subghz", "name": "SubGHz-433", "ts": 1700000000.0}],
                        "flipper": {"last_event": {"id": 7, "kind": "subghz", "name": "SubGHz-433"}, "events_count": 1}})
        events = _read_jsonl(self.root / "events/flipper.jsonl")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["id"], "flipper:7")
        self.assertEqual(events[0]["kind"], "subghz")
        self.assertEqual(events[0]["name"], "SubGHz-433")
        # without an event list a changing counter becomes a status row
        plugin.on_tick({"flipper": {"events_count": 3, "connected": True, "battery": 87}})
        events = _read_jsonl(self.root / "events/flipper.jsonl")
        self.assertEqual(len(events), 2)
        self.assertEqual(events[1]["kind"], "status")
        self.assertEqual(events[1]["events"], 3)

    def test_krawl_map_entries_and_status(self):
        plugin, _ = self._plugin()
        plugin.on_tick(_full_frame())
        krawl = _read_jsonl(self.root / "events/krawl.jsonl")
        kinds = sorted(rec["kind"] for rec in krawl)
        self.assertEqual(kinds, ["attacker", "status"])
        attacker = [rec for rec in krawl if rec["kind"] == "attacker"][0]
        self.assertEqual((attacker["ip"], attacker["city"], attacker["country"], attacker["requests"]),
                         ("1.2.3.4", "Berlin", "DE", 5))
        status = [rec for rec in krawl if rec["kind"] == "status"][0]
        self.assertEqual((status["honeypot_triggers"], status["credentials_captured"], status["attack_detections"]), (2, 1, 3))

    def test_h4x_tools_list_dict_and_single_result_shapes(self):
        plugin, _ = self._plugin()
        plugin.on_tick({"h4x_tools": [{"tool": "email", "query": "a@b.c", "result": "found user: eve"}]})
        plugin.on_tick({"h4x_tools": {"results": [{"id": "x1", "tool": "username", "username": "bob"}]}})
        plugin.on_tick({"h4x_tools": {"tool": "ip", "ip": "8.8.8.8", "label": "dns"}})
        plugin.on_tick({"h4x_tools": {"tool": "ip", "ip": "8.8.8.8", "label": "dns"}})
        events = _read_jsonl(self.root / "events/h4x.jsonl")
        self.assertEqual(len(events), 3)
        tools = [rec["tool"] for rec in events]
        self.assertIn("email", tools)
        self.assertIn("username", tools)
        self.assertIn("ip", tools)
        users = (self.root / "creds/usernames/usernames.txt").read_text(encoding="utf-8").splitlines()
        self.assertIn("eve", users)
        self.assertIn("bob", users)

    def test_h4x_result_with_ssid_and_password_or_lat_lon_feeds_wifi_and_place(self):
        plugin, _ = self._plugin()
        plugin.on_tick({"h4x_tools": {"results": [
            {"tool": "wifi", "ssid": "CafeNet", "password": "latte"},
            {"tool": "wifi-map", "ssid": "CafeNet", "lat": 52.5, "lon": 13.4, "city": "Berlin"},
        ]}})
        self.assertEqual(len(_read_jsonl(self.root / "creds/wifi/creds.jsonl")), 1)
        gps = _read_jsonl(self.root / "networks/gps.jsonl")
        self.assertEqual(len(gps), 1)
        self.assertEqual(gps[0]["kind"], "place")
        self.assertEqual(gps[0]["ssid"], "CafeNet")

    def test_gps_block_shapes(self):
        plugin, _ = self._plugin()
        plugin.on_tick({"gps": {"lat": 52.52, "lon": 13.405}})
        plugin.on_tick({"gps": {"fix": {"latitude": 48.85, "longitude": 2.35}}})
        plugin.on_tick({"gps": {"track": [{"lat": 35.68, "lon": 139.69}, "51.5, -0.12"]}})
        gps = _read_jsonl(self.root / "networks/gps.jsonl")
        self.assertEqual(len(gps), 4)
        coords = {(rec["lat"], rec["lon"]) for rec in gps}
        self.assertIn((52.52, 13.405), coords)
        self.assertIn((48.85, 2.35), coords)
        self.assertIn((35.68, 139.69), coords)
        self.assertIn((51.5, -0.12), coords)

    def test_place_fills_ap_location_on_matching_wifi_cred(self):
        plugin, _ = self._plugin()
        plugin.on_tick(_full_frame())
        wifi = _read_jsonl(self.root / "creds/wifi/creds.jsonl")
        cafe = [rec for rec in wifi if rec["ssid"] == "CafeNet"][0]
        self.assertIsInstance(cafe["ap_location"], dict)
        # CafeNet has no place of its own: falls back to the gps fix coords
        self.assertEqual((cafe["ap_location"]["lat"], cafe["ap_location"]["lon"]), (52.52, 13.405))
        neighbor = [rec for rec in wifi if rec["ssid"] == "Neighbor"]
        self.assertEqual(neighbor, [])
        place = [rec for rec in _read_jsonl(self.root / "networks/gps.jsonl") if rec["kind"] == "place"][0]
        self.assertEqual((place["ssid"], place["city"], place["country"]), ("Neighbor", "Berlin", "DE"))

    def test_run_dir_scan_copies_captures_and_potfiles_and_parses_them(self):
        plugin, _ = self._plugin(scan_interval=0)
        run_dir = self.td / "run"
        hs = run_dir / "handshakes"
        hs.mkdir(parents=True)
        (hs / "bettercap.pcap").write_bytes(b"pcapdata")
        (hs / "hashcat.potfile").write_text("CafeNet:latte\nOffice-Guest:guestpass\n", encoding="utf-8")
        (hs / "mimikatz.potfile").write_text("CORP\\alice:Secret123\n", encoding="utf-8")
        plugin.on_tick({"capture_engines": {"run_dir": str(run_dir), "cracks": []}})
        self.assertEqual((self.root / "loot/captures/bettercap.pcap").read_bytes(), b"pcapdata")
        self.assertTrue((self.root / "loot/potfiles/hashcat.potfile").is_file())
        self.assertTrue((self.root / "loot/potfiles/mimikatz.potfile").is_file())
        wifi = {rec["ssid"]: rec for rec in _read_jsonl(self.root / "creds/wifi/creds.jsonl")}
        self.assertEqual(wifi["CafeNet"]["passwd"], "latte")
        self.assertEqual(wifi["Office-Guest"]["passwd"], "guestpass")
        mk = _read_jsonl(self.root / "creds/mimikatz/creds.jsonl")
        self.assertEqual(len(mk), 1)
        self.assertEqual(mk[0]["username"], "alice")
        counts = plugin.snapshot()["counts"]
        self.assertEqual((counts["captures"], counts["potfiles"]), (1, 2))

    def test_scan_interval_throttles_and_force_bypasses(self):
        plugin, _ = self._plugin(scan_interval=3600)
        run_dir = self.td / "run2"
        hs = run_dir / "handshakes"
        hs.mkdir(parents=True)
        (hs / "first.potfile").write_text("Net1:pass1\n", encoding="utf-8")
        plugin.on_tick({"capture_engines": {"run_dir": str(run_dir)}})
        self.assertEqual(len(_read_jsonl(self.root / "creds/wifi/creds.jsonl")), 1)
        (hs / "second.potfile").write_text("Net2:pass2\n", encoding="utf-8")
        plugin.on_tick({"capture_engines": {"run_dir": str(run_dir)}})
        self.assertEqual(len(_read_jsonl(self.root / "creds/wifi/creds.jsonl")), 1)
        plugin.collect({"capture_engines": {"run_dir": str(run_dir)}}, force=True)
        self.assertEqual(len(_read_jsonl(self.root / "creds/wifi/creds.jsonl")), 2)

    def test_sources_filter_disables_a_collector(self):
        plugin, _ = self._plugin(sources=["display-password"])
        plugin.on_tick(_full_frame())
        self.assertTrue((self.root / "creds/wifi/creds.jsonl").is_file())
        self.assertEqual(len(_read_jsonl(self.root / "creds/wifi/creds.jsonl")), 1)
        self.assertEqual(_read_jsonl(self.root / "creds/mimikatz/creds.jsonl"), [])
        self.assertEqual(_read_jsonl(self.root / "events/flipper.jsonl"), [])
        self.assertEqual(_read_jsonl(self.root / "events/krawl.jsonl"), [])

    def test_source_aliases_and_defaults(self):
        self.assertEqual(LV.LootVault({}).sources, set(LV.DEFAULT_SOURCES))
        self.assertEqual(LV.LootVault({"sources": "capture, h4x"}).sources, {"capture_engines", "h4x_tools"})
        self.assertEqual(LV.LootVault({"sources": ["krawl_honeypot"]}).sources, {"krawl"})
        self.assertEqual(LV.LootVault({"sources": "nonsense"}).sources, set())


# ---------------------------------------------------------------------------
# Dedupe / append / reload


class DedupeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.td = Path(self._tmp.name)
        self.root = self.td / "vault"

    def tearDown(self):
        self._tmp.cleanup()

    def test_retick_same_snapshot_adds_nothing(self):
        plugin, _ = _make(self.root)
        frame = _full_frame()
        plugin.on_tick(frame)
        first = {rel: (self.root / rel).read_text(encoding="utf-8") for rel in (
            "creds/wifi/creds.jsonl", "creds/mimikatz/creds.jsonl", "networks/aps.jsonl",
            "networks/clients.jsonl", "networks/gps.jsonl", "events/krawl.jsonl",
            "events/flipper.jsonl", "events/h4x.jsonl",
        )}
        added = plugin.collect(frame)
        self.assertEqual(added, 0)
        plugin.on_tick(frame)
        for rel, text in first.items():
            self.assertEqual((self.root / rel).read_text(encoding="utf-8"), text, rel)
        self.assertEqual(len(_read_jsonl(self.root / "creds/wifi/creds.jsonl")), 1)
        self.assertEqual(plugin.snapshot()["error"], "")

    def test_new_item_appends_exactly_one_line(self):
        plugin, _ = _make(self.root)
        plugin.on_tick({"capture_engines": {"cracks": [{"ssid": "A", "passwd": "1", "source": "hashcat.potfile"}]}})
        plugin.on_tick({"capture_engines": {"cracks": [{"ssid": "A", "passwd": "1", "source": "hashcat.potfile"},
                                                      {"ssid": "B", "passwd": "2", "source": "hashcat.potfile"}]}})
        wifi = _read_jsonl(self.root / "creds/wifi/creds.jsonl")
        self.assertEqual([rec["ssid"] for rec in wifi], ["A", "B"])
        self.assertEqual(plugin.snapshot()["counts"]["wifi"], 2)

    def test_restart_reloads_seen_ids_and_does_not_duplicate(self):
        plugin, _ = _make(self.root)
        frame = _full_frame()
        plugin.on_tick(frame)
        counts1 = plugin.snapshot()["counts"]
        # a new instance on the same root (restart)
        plugin2, _ = _make(self.root)
        self.assertEqual(plugin2.snapshot()["counts"]["wifi"], counts1["wifi"])
        plugin2.on_tick(frame)
        self.assertEqual(plugin2.snapshot()["counts"], plugin2.snapshot()["counts"])
        self.assertEqual(len(_read_jsonl(self.root / "creds/wifi/creds.jsonl")), counts1["wifi"])
        self.assertEqual(len(_read_jsonl(self.root / "events/krawl.jsonl")), counts1["krawl"])

    def test_max_index_bounds_the_seen_set(self):
        plugin, _ = _make(self.root, max_index=2)
        for i in range(3):
            plugin.on_tick({"capture_engines": {"cracks": [{"ssid": "N%d" % i, "passwd": "p", "source": "hashcat.potfile"}]}})
        self.assertEqual(len(plugin._seen), 2)
        # the oldest id was forgotten, so the same crack is appended again
        added = plugin.collect({"capture_engines": {"cracks": [{"ssid": "N0", "passwd": "p", "source": "hashcat.potfile"}]}})
        self.assertEqual(added, 1)
        self.assertEqual(len(_read_jsonl(self.root / "creds/wifi/creds.jsonl")), 4)

    def test_usernames_are_unique_and_sorted(self):
        plugin, _ = _make(self.root)
        plugin.add("username", ["zed", "Bob", "amy", "Bob"])
        plugin.add("username", "amy")
        plugin.add("username", {"usernames": ["carl", "amy"]})
        users = (self.root / "creds/usernames/usernames.txt").read_text(encoding="utf-8").splitlines()
        self.assertEqual(users, ["amy", "Bob", "carl", "zed"])
        self.assertEqual(plugin.snapshot()["counts"]["usernames"], 4)


# ---------------------------------------------------------------------------
# index.json, LOOT.md, atomic writes, tolerance


class IndexReportTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.td = Path(self._tmp.name)
        self.root = self.td / "vault"

    def tearDown(self):
        self._tmp.cleanup()

    def test_tree_is_created_at_start(self):
        plugin, loki = _make(self.root)
        for rel in ("creds/wifi", "creds/mimikatz", "creds/usernames", "networks", "events",
                    "loot/captures", "loot/potfiles"):
            self.assertTrue((self.root / rel).is_dir(), rel)
        for rel in ("creds/wifi/creds.jsonl", "creds/mimikatz/creds.jsonl", "networks/aps.jsonl",
                    "networks/clients.jsonl", "networks/gps.jsonl", "events/krawl.jsonl",
                    "events/flipper.jsonl", "events/h4x.jsonl", "creds/usernames/usernames.txt"):
            self.assertTrue((self.root / rel).is_file(), rel)
        self.assertTrue((self.root / "index.json").is_file())
        self.assertTrue((self.root / "LOOT.md").is_file())
        self.assertIn("loot_vault", loki.shared_state)
        self.assertIn("loot_vault_add", loki.shared_state)

    def test_index_json_has_required_keys_and_counts(self):
        plugin, _ = _make(self.root)
        plugin.on_tick(_full_frame())
        index = json.loads((self.root / "index.json").read_text(encoding="utf-8"))
        for key in ("updated", "counts", "paths", "tree"):
            self.assertIn(key, index)
        counts = index["counts"]
        for key in ("wifi", "usernames", "networks", "gps", "events"):
            self.assertIn(key, counts)
        snap_counts = plugin.snapshot()["counts"]
        self.assertEqual(counts, snap_counts)
        self.assertEqual(counts["wifi"], 1)  # hashcat crack + display-password duplicate -> one record
        self.assertGreaterEqual(counts["events"], 4)
        self.assertEqual(index["paths"]["wifi"], "creds/wifi/creds.jsonl")
        self.assertIn("creds", index["tree"])
        self.assertIn("wifi", index["tree"]["creds"])
        self.assertEqual(index["tree"]["creds"]["wifi"]["creds.jsonl"]["records"], 1)
        self.assertIn("LOOT.md", index["tree"])

    def test_report_has_all_sections_and_values(self):
        plugin, _ = _make(self.root)
        plugin.on_tick(_full_frame())
        text = (self.root / "LOOT.md").read_text(encoding="utf-8")
        for heading in ("## Wi-Fi cracked", "## Mimikatz credentials", "## Usernames", "## Networks",
                        "## GPS", "## Events", "## Where each came from", "## Timestamps"):
            self.assertIn(heading, text)
        self.assertIn("CafeNet", text)
        self.assertIn("latte", text)
        self.assertIn("alice", text)
        self.assertIn("bob", text)
        self.assertIn("1.2.3.4", text)
        self.assertIn("SubGHz-433", text)

    def test_report_says_so_when_sections_are_empty(self):
        plugin, _ = _make(self.root)
        text = (self.root / "LOOT.md").read_text(encoding="utf-8")
        self.assertIn("_No Wi-Fi credentials yet._", text)
        self.assertIn("_No events yet._", text)

    def test_index_and_report_are_atomic_on_failed_replace(self):
        plugin, _ = _make(self.root)
        plugin.on_tick(_full_frame())
        old_index = (self.root / "index.json").read_bytes()
        old_report = (self.root / "LOOT.md").read_bytes()
        with mock.patch.object(LV.os, "replace", side_effect=OSError("disk full")):
            self.assertFalse(plugin.write_index())
            self.assertFalse(plugin.write_report())
        self.assertEqual((self.root / "index.json").read_bytes(), old_index)
        self.assertEqual((self.root / "LOOT.md").read_bytes(), old_report)
        leftovers = [p.name for p in self.root.iterdir() if ".tmp" in p.name]
        self.assertEqual(leftovers, [])
        self.assertIn("write failed", plugin.snapshot()["error"])

    def test_index_and_report_can_be_disabled(self):
        plugin, _ = _make(self.root, index=False, report=False)
        plugin.on_tick(_full_frame())
        self.assertFalse((self.root / "index.json").exists())
        self.assertFalse((self.root / "LOOT.md").exists())
        self.assertEqual(plugin.snapshot()["counts"]["wifi"], 1)

    def test_corrupt_lines_are_skipped_on_reload(self):
        plugin, _ = _make(self.root)
        plugin.on_tick(_full_frame())
        wifi_path = self.root / "creds/wifi/creds.jsonl"
        with open(wifi_path, "a", encoding="utf-8") as handle:
            handle.write("not json at all\n")
            handle.write("[1, 2, 3]\n")
            handle.write('{"no_id": true}\n')
        plugin2, _ = _make(self.root)
        self.assertEqual(plugin2.snapshot()["counts"]["wifi"], 1)
        self.assertEqual(plugin2.snapshot()["error"], "")
        index = json.loads((self.root / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(index["counts"]["wifi"], 1)

    def test_missing_sources_and_junk_blocks_never_raise(self):
        plugin, _ = _make(self.root)
        junk = object()
        frames = [
            None, {}, {"capture_engines": "junk"}, {"flipper_events": 5}, {"krawl_map": [1, 2]},
            {"gps": junk, "place": 3, "h4x_tools": {"x": junk}},
            {"bettercap": "nope", "display-password": ["not", "a", "dict"]},
            {"capture_engines": {"cracks": "nope", "summary": "nope"}},
        ]
        for frame in frames:
            plugin.on_tick(frame)
            if isinstance(frame, dict):
                self.assertIn("loot_vault", frame)
                json.dumps(frame["loot_vault"], allow_nan=False)
        self.assertEqual(plugin.snapshot()["error"], "")

    def test_snapshot_is_json_safe_with_hostile_values(self):
        plugin, _ = _make(self.root)
        plugin.on_tick({"h4x_tools": {"results": [{"id": 1, "tool": "x", "blob": float("nan"), "s": {1, 2}, "o": object()}]}})
        snap = plugin.snapshot()
        text = json.dumps(snap, allow_nan=False)
        self.assertIn("loot_vault", json.dumps({"loot_vault": snap}, allow_nan=False))
        for key in ("root", "updated", "counts", "last_added", "report", "index", "error"):
            self.assertIn(key, snap)
        for key in ("wifi", "usernames", "networks", "gps", "events"):
            self.assertIn(key, snap["counts"])
        self.assertTrue(text)

    def test_custom_root_is_used_and_isolated(self):
        other = self.td / "elsewhere" / "my-vault"
        plugin, _ = _make(other)
        plugin.on_tick({"capture_engines": {"cracks": [{"ssid": "A", "passwd": "b", "source": "hashcat.potfile"}]}})
        self.assertTrue((other / "creds/wifi/creds.jsonl").is_file())
        self.assertFalse((self.root).exists())
        self.assertEqual(plugin.snapshot()["root"], str(other))

    def test_disabled_plugin_creates_nothing_and_publishes_nothing(self):
        plugin = LV.LootVault({"root": str(self.root), "enabled": False})
        loki = _FakeLoki()
        plugin.on_start(loki)
        self.assertFalse(self.root.exists())
        self.assertEqual(loki.shared_state, {})
        frame = {"capture_engines": {"cracks": [{"ssid": "A", "passwd": "b"}]}}
        plugin.on_tick(frame)
        self.assertNotIn("loot_vault", frame)
        self.assertFalse(self.root.exists())
        self.assertFalse(plugin.state["enabled"])

    def test_on_stop_flushes_pending_changes(self):
        plugin, _ = _make(self.root)
        plugin.on_tick(_full_frame())
        plugin.on_stop()
        self.assertEqual(plugin.snapshot()["error"], "")
        # a stopped plugin still reports its state without raising
        self.assertIsInstance(plugin.state, dict)


# ---------------------------------------------------------------------------
# shared_state["loot_vault_add"]


class CallableAddTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.td = Path(self._tmp.name)
        self.root = self.td / "vault"

    def tearDown(self):
        self._tmp.cleanup()

    def test_add_wifi_dict_and_duplicate(self):
        plugin, _ = _make(self.root)
        res = plugin.add("wifi", {"ssid": "X", "passwd": "Y", "bssid": "b", "rssi": -40, "source": "test"})
        self.assertTrue(res["ok"])
        self.assertTrue(res["added"])
        self.assertEqual(res["kind"], "wifi")
        self.assertTrue(res["id"].startswith("wifi:"))
        again = plugin.add("wifi", {"ssid": "X", "passwd": "Y"})
        self.assertTrue(again["ok"])
        self.assertFalse(again["added"])
        wifi = _read_jsonl(self.root / "creds/wifi/creds.jsonl")
        self.assertEqual(len(wifi), 1)
        self.assertEqual((wifi[0]["ssid"], wifi[0]["passwd"], wifi[0]["rssi"], wifi[0]["source"]), ("X", "Y", -40, "test"))
        string_form = plugin.add("wpa", "Home Net:secret pw")
        self.assertTrue(string_form["ok"])
        self.assertTrue(string_form["added"])
        wifi = _read_jsonl(self.root / "creds/wifi/creds.jsonl")
        self.assertEqual(wifi[1]["ssid"], "Home Net")
        self.assertEqual(wifi[1]["passwd"], "secret pw")

    def test_add_mimikatz_string_parses_domain_and_username(self):
        plugin, _ = _make(self.root)
        res = plugin.add("mimikatz", "CORP\\alice:Secret123")
        self.assertTrue(res["ok"])
        self.assertTrue(res["added"])
        mk = _read_jsonl(self.root / "creds/mimikatz/creds.jsonl")
        self.assertEqual((mk[0]["domain"], mk[0]["username"], mk[0]["password"]), ("CORP", "alice", "Secret123"))
        self.assertEqual((self.root / "creds/usernames/usernames.txt").read_text(encoding="utf-8").splitlines(), ["alice"])
        res = plugin.add("mimikatz", {"username": "bob", "domain": "LAB", "password": "hunter2"})
        self.assertTrue(res["added"])
        mk = _read_jsonl(self.root / "creds/mimikatz/creds.jsonl")
        self.assertEqual(mk[1]["account"], "LAB\\bob")

    def test_add_usernames_accepts_string_list_and_dict(self):
        plugin, _ = _make(self.root)
        self.assertTrue(plugin.add("username", "eve")["added"])
        self.assertFalse(plugin.add("username", "eve")["added"])
        self.assertTrue(plugin.add("usernames", ["frank", "grace"])["added"])
        self.assertTrue(plugin.add("user", {"username": "heidi"})["added"])
        users = (self.root / "creds/usernames/usernames.txt").read_text(encoding="utf-8").splitlines()
        self.assertEqual(users, ["eve", "frank", "grace", "heidi"])

    def test_add_gps_requires_coordinates_or_place(self):
        plugin, _ = _make(self.root)
        bad = plugin.add("gps", {"foo": "bar"})
        self.assertFalse(bad["ok"])
        self.assertIn("error", bad)
        good = plugin.add("gps", {"lat": 1.5, "lon": 2.5, "ssid": "X"})
        self.assertTrue(good["ok"])
        self.assertTrue(good["added"])
        gps = _read_jsonl(self.root / "networks/gps.jsonl")
        self.assertEqual((gps[0]["lat"], gps[0]["lon"], gps[0]["ssid"]), (1.5, 2.5, "X"))

    def test_add_event_routes_to_h4x_flipper_and_krawl(self):
        plugin, _ = _make(self.root)
        self.assertTrue(plugin.add("event", {"tool": "t", "label": "x"})["added"])
        self.assertTrue(plugin.add("flipper", {"id": 9, "kind": "nfc", "name": "NFC-Field"})["added"])
        self.assertTrue(plugin.add("krawl", {"ip": "5.6.7.8", "city": "Rome", "country": "IT", "requests": 2})["added"])
        self.assertEqual(len(_read_jsonl(self.root / "events/h4x.jsonl")), 1)
        self.assertEqual(_read_jsonl(self.root / "events/flipper.jsonl")[0]["id"], "flipper:9")
        self.assertEqual(_read_jsonl(self.root / "events/krawl.jsonl")[0]["ip"], "5.6.7.8")

    def test_add_unknown_kind_returns_error_without_raising(self):
        plugin, _ = _make(self.root)
        res = plugin.add("bogus", {"x": 1})
        self.assertFalse(res["ok"])
        self.assertIn("unknown kind", res["error"])
        self.assertIn("wifi", res["kinds"])
        self.assertFalse(plugin.add(None, None)["ok"])
        self.assertFalse(plugin.add("gps", object())["ok"])
        self.assertEqual(plugin.snapshot()["error"], "")

    def test_add_capture_and_potfile_copy_files(self):
        plugin, _ = _make(self.root)
        src = self.td / "scan.pcap"
        src.write_bytes(b"abc")
        res = plugin.add("capture", str(src))
        self.assertTrue(res["ok"])
        self.assertTrue(res["added"])
        self.assertEqual((self.root / "loot/captures/scan.pcap").read_bytes(), b"abc")
        self.assertFalse(plugin.add("capture", str(src))["added"])
        missing = plugin.add("potfile", str(self.td / "nope.potfile"))
        self.assertFalse(missing["ok"])
        self.assertEqual(plugin.snapshot()["counts"]["captures"], 1)

    def test_add_before_start_works_and_flushes(self):
        plugin = LV.LootVault({"root": str(self.root)})
        res = plugin.add("username", "earlybird")
        self.assertTrue(res["ok"])
        self.assertTrue(res["added"])
        self.assertEqual((self.root / "creds/usernames/usernames.txt").read_text(encoding="utf-8").splitlines(), ["earlybird"])

    def test_callable_is_stable_across_ticks_and_published_in_frame(self):
        plugin, loki = _make(self.root)
        callback = plugin._add_callback
        self.assertIs(loki.shared_state["loot_vault_add"], callback)
        self.assertEqual(callback, plugin.add)
        frame = {}
        plugin.on_tick(frame)
        self.assertIs(frame["loot_vault_add"], callback)
        frame2 = {}
        plugin.on_tick(frame2)
        self.assertIs(frame2["loot_vault_add"], callback)
        res = frame["loot_vault_add"]("username", "viaframe")
        self.assertTrue(res["ok"])
        # the root snapshot is refreshed right away after add()
        self.assertEqual(loki.shared_state["loot_vault"]["counts"]["usernames"], 1)

    def test_add_ap_and_client_records(self):
        plugin, _ = _make(self.root)
        res = plugin.add("ap", {"bssid": "00:11:22:33:44:55", "ssid": "Lab", "channel": 11})
        self.assertTrue(res["ok"] and res["added"])
        res = plugin.add("client", {"mac": "66:77:88:99:AA:BB", "hostname": "laptop", "ip": "10.0.0.7"})
        self.assertTrue(res["ok"] and res["added"])
        self.assertEqual(len(_read_jsonl(self.root / "networks/aps.jsonl")), 1)
        self.assertEqual(len(_read_jsonl(self.root / "networks/clients.jsonl")), 1)


# ---------------------------------------------------------------------------
# Prune


class PruneTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.td = Path(self._tmp.name)
        self.root = self.td / "vault"

    def tearDown(self):
        self._tmp.cleanup()

    def _seed(self, plugin, ids_and_ts):
        for rid, ts in ids_and_ts:
            plugin._add_record("wifi", {"id": rid, "ts": ts, "source": "test", "ssid": rid, "passwd": "p"})

    def test_prune_removes_old_records_keeps_new_and_drops_corrupt(self):
        plugin, _ = _make(self.root)
        now = time.time()
        self._seed(plugin, [("wifi:old", now - 10 * 86400), ("wifi:new", now - 60)])
        with open(self.root / "creds/wifi/creds.jsonl", "a", encoding="utf-8") as handle:
            handle.write("garbage line\n")
        result = plugin.prune(days=5, now=now)
        self.assertTrue(result["ok"])
        self.assertEqual(result["removed"], 2)
        self.assertEqual(result["kept"], 1)
        wifi = _read_jsonl(self.root / "creds/wifi/creds.jsonl")
        self.assertEqual([rec["id"] for rec in wifi], ["wifi:new"])
        self.assertEqual(plugin.snapshot()["counts"]["wifi"], 1)
        index = json.loads((self.root / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(index["counts"]["wifi"], 1)

    def test_prune_without_days_returns_error(self):
        plugin, _ = _make(self.root)
        result = plugin.prune()
        self.assertFalse(result["ok"])
        self.assertEqual(result["removed"], 0)

    def test_keep_days_prunes_on_collect_when_due(self):
        plugin, _ = _make(self.root, keep_days=7)
        now = time.time()
        self._seed(plugin, [("wifi:old", now - 30 * 86400), ("wifi:fresh", now)])
        plugin._last_prune = float("-inf")
        plugin.collect({}, force=True)
        wifi = _read_jsonl(self.root / "creds/wifi/creds.jsonl")
        self.assertEqual([rec["id"] for rec in wifi], ["wifi:fresh"])


# ---------------------------------------------------------------------------
# repo_audit state rules


def _write(root, rel, text):
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _base_tree(root):
    _write(root, "config.toml", '[main]\nname = "loki"\n\n[plugins.capture_engines.engines.wpa_sec]\napi_key = ""\n')
    _write(root, "main.py", 'print("loki")\n')
    return Path(root)


class RepoAuditVaultTests(unittest.TestCase):
    def test_planted_vault_state_paths_are_flagged(self):
        samples = [
            "vault/creds.jsonl",
            "vault/creds/wifi/creds.jsonl",
            "vault/loot/captures/a.bin",
            "vault/events/krawl.jsonl",
            "vault/LOOT.md",
            "vault/index.json",
            "vault/creds/usernames/usernames.txt",
            "some/vault/note.txt",
            "creds.jsonl",
            "LOOT.md",
            "index.json",
            "data/foo.jsonl",
            "usernames.txt",
        ]
        for rel in samples:
            with self.subTest(rel=rel):
                with tempfile.TemporaryDirectory() as tmp:
                    _base_tree(tmp)
                    _write(tmp, rel, "x\n")
                    report = repo_audit.audit_tree(tmp)
                    hits = [f for f in report["findings"] if f["kind"] == "state" and f["path"] == rel]
                    self.assertTrue(hits, (rel, report["findings"]))
                    self.assertFalse(report["ok"])

    def test_vault_loot_files_are_flagged_even_without_the_vault_dir(self):
        for rel in ("creds/wifi/creds.jsonl", "creds/mimikatz/creds.jsonl"):
            with self.subTest(rel=rel):
                with tempfile.TemporaryDirectory() as tmp:
                    _base_tree(tmp)
                    _write(tmp, rel, "{}\n")
                    report = repo_audit.audit_tree(tmp)
                    hits = [f for f in report["findings"] if f["kind"] == "state" and f["path"] == rel]
                    self.assertTrue(hits, report["findings"])

    def test_normal_files_are_not_state_findings(self):
        allowed = [
            "docs/VAULT.md",
            "plugins/loot_vault.py",
            "tools/loot_vault.py",
            "tests/test_loot_vault.py",
            "payloads/badusb/hello.duck",
            "docs/screenshots/tools.png",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            for rel in allowed:
                _write(tmp, rel, "ok\n")
            report = repo_audit.audit_tree(tmp)
            state_hits = [f for f in report["findings"] if f["kind"] == "state"]
            self.assertEqual(state_hits, [], state_hits)

    def test_planted_vault_creds_jsonl_is_flagged_by_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            _write(tmp, "vault/creds.jsonl", '{"ssid": "x"}\n')
            report = repo_audit.audit_tree(tmp)
            self.assertFalse(report["ok"])
            finding = [f for f in report["findings"] if f["path"] == "vault/creds.jsonl"][0]
            self.assertEqual(finding["kind"], "state")
            self.assertEqual(finding["rule"], "state-file")
            self.assertIn("vault", finding["detail"].lower())


# ---------------------------------------------------------------------------
# CLI: tools/loot_vault.py


class CliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.td = Path(self._tmp.name)
        self.root = self.td / "vault"
        plugin, _ = _make(self.root)
        plugin.on_tick(_full_frame())

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, argv):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            rc = CLI.main(argv)
        return rc, buffer.getvalue()

    def test_tree_text_and_json(self):
        rc, out = self._run(["--root", str(self.root), "tree"])
        self.assertEqual(rc, 0)
        self.assertIn("creds/", out)
        self.assertIn("creds.jsonl", out)
        self.assertIn("LOOT.md", out)
        self.assertIn("counts:", out)
        rc, out = self._run(["--root", str(self.root), "tree", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["exists"])
        self.assertIn("creds", data["tree"])
        self.assertEqual(data["counts"]["wifi"], 1)

    def test_index_reads_index_json_and_builds_live_when_missing(self):
        rc, out = self._run(["--root", str(self.root), "index", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["counts"]["wifi"], 1)
        (self.root / "index.json").unlink()
        rc, out = self._run(["--root", str(self.root), "index", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertIs(data.get("index_file"), False)
        self.assertEqual(data["counts"]["wifi"], 1)
        rc, out = self._run(["--root", str(self.root), "index"])
        self.assertEqual(rc, 0)
        self.assertIn("vault index:", out)

    def test_report_prints_loot_md_and_renders_live_when_missing(self):
        rc, out = self._run(["--root", str(self.root), "report"])
        self.assertEqual(rc, 0)
        self.assertIn("## Wi-Fi cracked", out)
        self.assertIn("CafeNet", out)
        (self.root / "LOOT.md").unlink()
        rc, out = self._run(["--root", str(self.root), "report"])
        self.assertEqual(rc, 0)
        self.assertIn("## Wi-Fi cracked", out)
        rc, out = self._run(["--root", str(self.root), "report", "--json"])
        data = json.loads(out)
        self.assertIn("text", data)
        self.assertIs(data["exists"], False)

    def test_export_copy_and_tar(self):
        dest = self.td / "exported"
        rc, out = self._run(["--root", str(self.root), "export", "--dest", str(dest), "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertEqual(data["mode"], "copy")
        self.assertGreater(data["files"], 5)
        self.assertTrue((dest / "LOOT.md").is_file())
        self.assertTrue((dest / "creds/wifi/creds.jsonl").is_file())
        self.assertEqual((dest / "creds/wifi/creds.jsonl").read_text(encoding="utf-8"),
                         (self.root / "creds/wifi/creds.jsonl").read_text(encoding="utf-8"))
        archive = self.td / "vault-export.tar.gz"
        rc, out = self._run(["--root", str(self.root), "export", "--dest", str(archive), "--tar"])
        self.assertEqual(rc, 0)
        self.assertTrue(archive.is_file())
        with tarfile.open(str(archive), "r:gz") as tar:
            names = tar.getnames()
        self.assertIn("vault/LOOT.md", names)
        self.assertIn("vault/creds/wifi/creds.jsonl", names)
        self.assertTrue(all(name.startswith("vault/") for name in names))

    def test_export_dest_file_without_tar_fails(self):
        dest = self.td / "notadir.txt"
        dest.write_text("x", encoding="utf-8")
        rc, out = self._run(["--root", str(self.root), "export", "--dest", str(dest)])
        self.assertEqual(rc, 1)
        self.assertIn("export failed", out)

    def test_prune_cli_removes_old_and_dry_run_counts_only(self):
        now = time.time()
        root = self.td / "prune-vault"
        plugin, loki = _make(root)
        plugin.add("wifi", {"ssid": "New", "passwd": "p", "source": "t"})
        plugin._add_record("wifi", {"id": "wifi:oldcli", "ts": now - 40 * 86400, "source": "t", "ssid": "Old", "passwd": "p"})
        plugin.flush()
        before = (root / "creds/wifi/creds.jsonl").read_text(encoding="utf-8")
        rc, out = self._run(["--root", str(root), "prune", "--days", "10", "--dry-run", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["removed"], 1)
        self.assertTrue(data["dry_run"])
        self.assertEqual((root / "creds/wifi/creds.jsonl").read_text(encoding="utf-8"), before)
        rc, out = self._run(["--root", str(root), "prune", "--days", "10", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["removed"], 1)
        ids = [rec["id"] for rec in _read_jsonl(root / "creds/wifi/creds.jsonl")]
        self.assertNotIn("wifi:oldcli", ids)
        self.assertEqual(len(ids), 1)

    def test_missing_root_exits_1_for_every_command(self):
        missing = self.td / "no-such-vault"
        for argv in (["tree"], ["index"], ["report"], ["export", "--dest", str(self.td / "x")], ["prune", "--days", "1"]):
            with self.subTest(argv=argv):
                rc, out = self._run(["--root", str(missing)] + argv)
                self.assertEqual(rc, 1)
                self.assertIn("vault root not found", out)

    def test_usage_errors_and_help(self):
        self.assertEqual(self._run(["--help"])[0], 0)
        self.assertEqual(self._run(["--version"])[0], 0)
        self.assertEqual(self._run([])[0], 2)
        self.assertEqual(self._run(["tree", "--bogus"])[0], 2)
        self.assertEqual(self._run(["--root", str(self.root), "prune"])[0], 2)
        self.assertEqual(self._run(["--root", str(self.root), "prune", "--days", "0"])[0], 2)
        self.assertEqual(self._run(["--root", str(self.root), "nonsense"])[0], 2)

    def test_flags_accepted_after_the_command(self):
        rc, out = self._run(["tree", "--root", str(self.root), "--json"])
        self.assertEqual(rc, 0)
        self.assertIn("counts", json.loads(out))

    def test_cli_subprocess_exit_codes_and_json(self):
        proc = subprocess.run(
            [sys.executable, str(CLI_PATH), "--root", str(self.root), "--json", "tree"],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["counts"]["wifi"], 1)
        proc2 = subprocess.run(
            [sys.executable, str(CLI_PATH), "--root", str(self.td / "missing"), "tree"],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc2.returncode, 1)


# ---------------------------------------------------------------------------
# Plugin discovery / main-loop frame swap / docs and config presence


class IntegrationTests(unittest.TestCase):
    def test_plugin_is_discovered_and_can_be_switched_off(self):
        import main

        modules = main.discover_plugins()
        self.assertIn("loot_vault", modules)
        module = modules["loot_vault"]
        self.assertTrue(hasattr(module, "Plugin"))
        self.assertEqual(module.Plugin.__name__, "LootVault")
        enabled = main.instantiate_plugins({"loot_vault": module}, {"plugins": {}})
        self.assertIn("loot_vault", enabled)
        self.assertEqual(enabled["loot_vault"].__class__.__name__, "LootVault")
        disabled = main.instantiate_plugins(
            {"loot_vault": module}, {"plugins": {"loot_vault": {"enabled": False}}}
        )
        self.assertNotIn("loot_vault", disabled)

    def test_main_loop_frame_swap_keeps_snapshot_and_callable(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "vault"
            with mock.patch.dict(os.environ, {"LOKI_VAULT_ROOT": str(root)}):
                plugin = LV.LootVault({})
            shared = {}
            loki = _FakeLoki()
            loki.shared_state = shared
            plugin.on_start(loki)
            self.assertIn("loot_vault", shared)
            self.assertIn("loot_vault_add", shared)
            for frame_data in (_full_frame(), _full_frame()):
                frame = {"system": {}}
                frame["loot_vault"] = plugin.state
                frame.update(frame_data)
                plugin.on_tick(frame)
                shared.update(frame)
                for stale in [key for key in shared if key not in frame]:
                    del shared[stale]
            self.assertIn("loot_vault", shared)
            self.assertIs(shared["loot_vault_add"], plugin._add_callback)
            self.assertEqual(shared["loot_vault"]["counts"]["wifi"], 1)
            json.dumps(shared["loot_vault"], allow_nan=False)

    def test_docs_cover_every_folder_and_the_legal_note(self):
        text = (REPO_ROOT / "docs" / "VAULT.md").read_text(encoding="utf-8")
        for needle in (
            "LOOT.md", "index.json", "creds/wifi/creds.jsonl", "creds/mimikatz/creds.jsonl",
            "creds/usernames/usernames.txt", "networks/aps.jsonl", "networks/clients.jsonl",
            "networks/gps.jsonl", "events/krawl.jsonl", "events/flipper.jsonl",
            "events/h4x.jsonl", "loot/captures/", "loot/potfiles/", "loot_vault_add",
            "tools/loot_vault.py", "prune", "export", "LEGAL.md", "Wi-Fi cracked",
        ):
            self.assertIn(needle, text, needle)

    def test_shipped_config_and_ignore_rules_cover_the_vault(self):
        import tomllib

        config = tomllib.loads((REPO_ROOT / "config.example.toml").read_text(encoding="utf-8"))
        table = config["plugins"]["loot_vault"]
        self.assertTrue(table["enabled"])
        self.assertEqual(table["root"], "~/.local/share/loki/vault")
        for key in ("sources", "index", "report", "max_index", "scan_interval"):
            self.assertIn(key, table)
        self.assertIn("capture_engines", table["sources"])
        ignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
        for needle in ("vault/", "creds.jsonl", "LOOT.md", "index.json", "*.jsonl"):
            self.assertIn(needle, ignore)
        self.assertIn("vault", repo_audit.STATE_DIR_RE.pattern)
        for name in ("creds.jsonl", "loot.md", "index.json", "usernames.txt"):
            self.assertIn(name, repo_audit.STATE_NAMES)
        self.assertIn(".jsonl", repo_audit.STATE_SUFFIXES)


if __name__ == "__main__":
    unittest.main()
