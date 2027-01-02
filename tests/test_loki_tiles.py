"""Tests for loki_tiles: one coordinate-tagged screen tile per enabled plugin."""

import json
import unittest
from unittest import mock

from PIL import Image

import loki_tiles
from loki_tiles import (
    KNOWN_TILE_IDS,
    TAG_COLORS,
    collect_tiles,
    layout_tiles,
    render_tiles,
    render_tools_page,
    tile_at,
    tile_records,
    tiles_to_lines,
)

def _shared(**overrides):
    data = {
        "plugins": [
            {"name": name, "status": "active"}
            for name in (
                "capture_engines",
                "a2c_brain",
                "krawl_honeypot",
                "themes",
                "display-password",
                "loki_animation",
                "memtemp",
            )
        ],
        "display-password": {
            "active": True,
            "waiting": False,
            "ssid": "CafeNet",
            "passwd": "latte",
            "rssi": "-61",
            "cracked": 2,
        },
        "memtemp": {
            "cpu_temp": 47.2,
            "cpu_temp_f": 117.0,
            "scale": "celsius",
            "cpu_load": 12.3,
            "ram_pct": 41.0,
            "ram": "190 / 460 MB",
            "ip": "10.0.0.42",
            "ips": {"wlan1": "10.0.0.42"},
            "hostname": "loki-rpi",
        },
        "system": {
            "ip": "10.0.0.42",
            "hostname": "loki-rpi",
            "cpu_temp": 47.2,
            "cpu_load": 12.3,
            "ram": "190 / 460 MB",
            "ram_pct": 41.0,
        },
        "capture_engines": {
            "engines": {
                "bettercap": {"state": "running"},
                "mimikatz": {"state": "running"},
                "kismet": {"state": "ok"},
                "wifite2": {"state": "missing"},
                "airgeddon": {"state": "unconfigured"},
                "marauder": {"state": "missing", "hardware_only": True},
                "gps": {"state": "idle"},
                "hcxtools": {"state": "idle"},
                "hashcat": {"state": "waiting"},
                "wpa_sec": {"state": "unconfigured"},
                "onlinehashcrack": {"state": "unconfigured"},
                "webgpsmap": {"state": "ok"},
                "wigle": {"state": "error"},
                "metasploit": {"state": "running"},
            },
            "cracks": [{"ssid": "CafeNet", "passwd": "latte", "rssi": "-61"}],
        },
        "a2c_brain": {
            "enabled": True,
            "current_action": "scan",
            "confidence": 0.64,
            "steps": 27,
            "source": "capture_engines",
            "last_reward": 3.85,
        },
        "krawl_honeypot": {
            "online": True,
            "honeypot_triggers": 1,
            "credentials_captured": 2,
        },
        "themes": {"active": "mick_and_rorty", "label": "Mick And Rorty"},
        "loki_animation": {
            "stage": "adult",
            "level": 3,
            "mood": "happy",
            "xp": 120,
            "xp_next": 150,
        },
    }
    data.update(overrides)
    return data


def _tile(tiles, tile_id):
    for item in tiles:
        if item.get("id") == tile_id:
            return item
    raise AssertionError(f"no tile {tile_id!r} in {[t.get('id') for t in tiles]}")


def _rects_overlap(a, b):
    return not (
        a["x"] + a["w"] <= b["x"]
        or b["x"] + b["w"] <= a["x"]
        or a["y"] + a["h"] <= b["y"]
        or b["y"] + b["h"] <= a["y"]
    )


class CollectTilesTests(unittest.TestCase):
    def test_one_tile_per_shipped_plugin_in_fixed_order(self):
        tiles = collect_tiles(_shared())
        self.assertEqual([t["id"] for t in tiles], list(KNOWN_TILE_IDS))
        for tile in tiles:
            self.assertIn(tile["tag"], TAG_COLORS, tile["id"])
            self.assertTrue(tile["lines"], tile["id"])
            self.assertTrue(tile["text"].strip(), tile["id"])
            self.assertEqual(tile["page"], "tools")
            self.assertEqual(len(tile["color"]), 3, tile["id"])

    def test_every_loaded_plugin_in_shared_plugins_has_a_tile(self):
        shared = _shared()
        shared["plugins"].append({"name": "pet_actions", "status": "active"})
        shared["pet_actions"] = {"enabled": True, "current_action": "idle"}
        shared["pet"] = {"fed": 3, "plays": 1, "mood": "happy", "xp": 12}
        tiles = collect_tiles(shared)
        ids = [t["id"] for t in tiles]
        for entry in shared["plugins"]:
            name = entry["name"]
            self.assertTrue(name in ids or name in KNOWN_TILE_IDS, name)
        pet = _tile(tiles, "pet_actions")
        self.assertEqual(pet["lines"][0], "fed 3 · plays 1")
        self.assertIn("happy", pet["text"])
        self.assertIn("12 XP", pet["text"])

    def test_extra_enabled_plugin_and_disabled_plugin_tiles(self):
        shared = _shared(
            metasploit_auto={"enabled": True, "last_action": "recon", "queued": 2},
            sidelined={"enabled": False},
        )
        shared["plugins"].append({"name": "metasploit_auto", "status": "active"})
        shared["plugins"].append({"name": "sidelined", "status": "active"})
        tiles = collect_tiles(shared)
        msf = _tile(tiles, "metasploit_auto")
        self.assertEqual(msf["title"], "METASPLOIT AUTO")
        self.assertEqual(msf["tag"], "RUN")
        self.assertIn("recon", msf["text"])
        off = _tile(tiles, "sidelined")
        self.assertEqual(off["tag"], "OPT")
        self.assertIn("disabled", off["text"])
        # covered plugin names are never duplicated as extra tiles
        self.assertEqual(len([t for t in tiles if t["id"] == "themes"]), 1)
        self.assertEqual(len([t for t in tiles if t["id"] == "display-password"]), 1)

    def test_password_tile_waits_without_cracks_then_shows_ssid_password(self):
        waiting = collect_tiles(
            {"display-password": {"active": False, "waiting": True, "ssid": "", "passwd": ""}}
        )
        tile = _tile(waiting, "display-password")
        self.assertEqual(tile["tag"], "OPT")
        self.assertIn("waiting", tile["text"].lower())

        # No plugin snapshot yet: the capture-engines crack list still fills it.
        shared = _shared()
        shared.pop("display-password")
        shared["capture_engines"]["cracks"].append(
            {"ssid": "Library", "passwd": "books", "rssi": "-80"}
        )
        tile = _tile(collect_tiles(shared), "display-password")
        self.assertEqual(tile["tag"], "RUN")
        self.assertEqual(tile["lines"][0], "CafeNet: latte")
        self.assertEqual(tile["lines"][1], "rssi -61 · 2 cracked")

        # Plugin snapshot wins when present.
        shared["display-password"] = {
            "active": True,
            "waiting": False,
            "ssid": "HomeNet",
            "passwd": "hunter2",
            "rssi": "-70",
            "cracked": 1,
        }
        tile = _tile(collect_tiles(shared), "display-password")
        self.assertEqual(tile["lines"][0], "HomeNet: hunter2")
        self.assertIn("rssi -70", tile["lines"][1])

    def test_memtemp_tile_formats_celsius_fahrenheit_and_falls_back_to_system(self):
        tile = _tile(collect_tiles(_shared()), "memtemp")
        self.assertEqual(tile["tag"], "RUN")
        self.assertEqual(tile["lines"][0], "CPU 47.2C 12%")
        self.assertEqual(tile["lines"][1], "RAM 41% 190 / 460 MB")

        shared = _shared()
        shared["memtemp"]["scale"] = "fahrenheit"
        tile = _tile(collect_tiles(shared), "memtemp")
        self.assertEqual(tile["lines"][0], "CPU 117F 12%")

        # Only shared["system"] (main.py _system_stats) is present.
        shared.pop("memtemp")
        tile = _tile(collect_tiles(shared), "memtemp")
        self.assertEqual(tile["lines"][0], "CPU 47.2C 12%")
        self.assertEqual(tile["lines"][1], "RAM 41% 190 / 460 MB")

        # Nothing reported yet: the tile still exists and explains itself.
        empty = _tile(collect_tiles({}), "memtemp")
        self.assertEqual(empty["tag"], "FB")
        self.assertIn("waiting", empty["text"].lower())

    def test_network_tile_shows_published_ip_or_host_lookup(self):
        tile = _tile(collect_tiles(_shared()), "network")
        self.assertEqual(tile["tag"], "RUN")
        self.assertEqual(tile["lines"][0], "10.0.0.42")
        self.assertEqual(tile["lines"][1], "loki-rpi")

        shared = _shared()
        shared["system"].pop("ip")
        shared["memtemp"].pop("ip")
        shared["system"]["ips"] = {"wlan1": "10.0.0.99"}
        tile = _tile(collect_tiles(shared), "network")
        self.assertEqual(tile["lines"][0], "wlan1 10.0.0.99")

        blank = {"system": {"hostname": "loki-rpi"}}
        with mock.patch.object(loki_tiles, "_socket_ips", return_value=["192.168.1.50"]):
            tile = _tile(collect_tiles(blank), "network")
        self.assertEqual(tile["tag"], "RUN")
        self.assertIn("192.168.1.50", tile["lines"][0])
        with mock.patch.object(loki_tiles, "_socket_ips", return_value=[]):
            tile = _tile(collect_tiles(blank), "network")
        self.assertEqual(tile["tag"], "FB")
        self.assertIn("no address", tile["text"].lower())

    def test_capture_engines_tile_counts_all_buckets_and_crack(self):
        tile = _tile(collect_tiles(_shared()), "capture_engines")
        self.assertEqual(tile["lines"][0], "7/14 run · 3 fb 3 opt 1 hw")
        self.assertEqual(tile["lines"][1], "crack CafeNet: latte")
        self.assertEqual(tile["tag"], "FB")  # some engines are fb/hw

        shared = _shared()
        shared["capture_engines"]["cracks"] = []
        shared["capture_engines"]["engines"]["wifite2"] = {"state": "running"}
        tile = _tile(collect_tiles(shared), "capture_engines")
        self.assertIn("FB", tile["lines"][1])
        self.assertIn("marauder HW", tile["lines"][1])

        empty = _tile(collect_tiles({}), "capture_engines")
        self.assertEqual(empty["tag"], "FB")
        self.assertIn("idle", empty["text"].lower())

    def test_a2c_brain_tile_shows_action_steps_and_reward(self):
        tile = _tile(collect_tiles(_shared()), "a2c_brain")
        self.assertEqual(tile["tag"], "RUN")
        self.assertEqual(tile["lines"][0], "scan 64% · 27 steps")
        self.assertEqual(tile["lines"][1], "reward +3.85 · src capture")

        self.assertEqual(_tile(collect_tiles({"a2c_brain": {"enabled": False}}), "a2c_brain")["tag"], "OPT")
        self.assertEqual(_tile(collect_tiles({}), "a2c_brain")["tag"], "OPT")

    def test_krawl_themes_and_dragon_tiles_show_live_state_and_fallbacks(self):
        tiles = collect_tiles(_shared())
        krawl = _tile(tiles, "krawl_honeypot")
        self.assertEqual(krawl["tag"], "RUN")
        self.assertIn("online", krawl["text"])
        self.assertIn("2 creds", krawl["text"])

        themes = _tile(tiles, "themes")
        self.assertEqual(themes["lines"][0], "Mick And Rorty")
        self.assertEqual(themes["lines"][1], "mick_and_rorty")

        dragon = _tile(tiles, "loki_animation")
        self.assertEqual(dragon["lines"][0], "adult · L3 · happy")
        self.assertEqual(dragon["lines"][1], "XP 120/150")

        offline = _shared(krawl_honeypot={"online": False})
        self.assertEqual(_tile(collect_tiles(offline), "krawl_honeypot")["tag"], "FB")
        self.assertEqual(_tile(collect_tiles({}), "themes")["tag"], "OPT")
        self.assertEqual(_tile(collect_tiles({}), "loki_animation")["tag"], "OPT")
        # dragon alert text replaces the XP line
        alert = _shared(loki_animation={"stage": "adult", "level": 3, "scared": True, "alert": "KRAWL ALERT"})
        self.assertEqual(_tile(collect_tiles(alert), "loki_animation")["lines"][1], "KRAWL ALERT")

    def test_tile_sources_tolerate_garbage_and_never_say_missing_or_unconfigured(self):
        junk = {
            "plugins": ["themes", {"bad": 1}, None],
            "display-password": "nope",
            "memtemp": [1, 2],
            "system": {"ip": 42, "cpu_temp": "hot"},
            "capture_engines": {"engines": {"x": {"status": "unconfigured", "detail": "missing key"}}},
            "a2c_brain": "junk",
            "krawl_honeypot": 5,
            "themes": [],
            "loki_animation": {"stage": ""},
            "weird_plugin": {"note": "missing something", "state": "unconfigured"},
        }
        for shared in (None, junk, {}, {"plugins": "x"}):
            tiles = collect_tiles(shared)
            self.assertGreaterEqual(len(tiles), len(KNOWN_TILE_IDS))
            for tile in tiles:
                self.assertTrue(tile["lines"], tile["id"])
                low = (tile["text"] + " " + tile["title"]).lower()
                self.assertNotIn("missing", low, tile["id"])
                self.assertNotIn("unconfigured", low, tile["id"])
                self.assertIn(tile["tag"], TAG_COLORS)


class TileLayoutTests(unittest.TestCase):
    def test_layout_places_every_tile_inside_reserved_area_without_overlap(self):
        tiles = collect_tiles(_shared())
        placed = layout_tiles(tiles, 480, 320, top=70, bottom=34)
        self.assertEqual(len(placed), len(tiles))
        # More than 8 fixed tiles -> 3 columns, as many rows as it takes to hold them.
        self.assertEqual(placed[0]["cols"], 3)
        self.assertEqual(placed[0]["rows"], -(-len(placed) // placed[0]["cols"]))
        for tile in placed:
            self.assertGreaterEqual(tile["x"], 4)
            self.assertGreaterEqual(tile["y"], 74)
            self.assertLessEqual(tile["x"] + tile["w"], 476)
            self.assertLessEqual(tile["y"] + tile["h"], 320 - 34 - 4)
            self.assertGreater(tile["w"], 20)
            self.assertGreaterEqual(tile["h"], 26)
            self.assertIn(tile["page"], ("tools",))
        for i, a in enumerate(placed):
            for b in placed[i + 1:]:
                self.assertFalse(_rects_overlap(a, b), (a["id"], b["id"]))

    def test_more_than_eight_tiles_widens_columns_and_still_fits(self):
        shared = _shared()
        for index in range(6):
            name = f"plugin_{index}"
            shared["plugins"].append({"name": name, "status": "active"})
            shared[name] = {"enabled": True, "line": f"state {index}"}
        tiles = collect_tiles(shared)
        self.assertEqual(len(tiles), len(KNOWN_TILE_IDS) + 6)
        placed = layout_tiles(tiles, 480, 320, top=70, bottom=34)
        self.assertEqual(placed[0]["cols"], 3)
        for tile in placed:
            self.assertGreaterEqual(tile["x"], 4)
            self.assertGreaterEqual(tile["y"], 74)
            self.assertLessEqual(tile["x"] + tile["w"], 476)
            self.assertLessEqual(tile["y"] + tile["h"], 320 - 34 - 4)
            self.assertGreater(tile["w"], 20)
        for i, a in enumerate(placed):
            for b in placed[i + 1:]:
                self.assertFalse(_rects_overlap(a, b), (a["id"], b["id"]))

    def test_layout_handles_small_screens_and_zero_tiles(self):
        self.assertEqual(layout_tiles([], 480, 320), [])
        placed = layout_tiles(collect_tiles(_shared()), 64, 48, top=20, bottom=16)
        self.assertEqual(len(placed), len(KNOWN_TILE_IDS))
        for tile in placed:
            self.assertGreaterEqual(tile["w"], 1)
            self.assertGreaterEqual(tile["h"], 1)
            self.assertLessEqual(tile["x"] + tile["w"], 64)
            self.assertLessEqual(tile["y"] + tile["h"], 48)

    def test_tile_at_hit_testing_returns_tile_or_none(self):
        placed = layout_tiles(collect_tiles(_shared()), 480, 320, top=70, bottom=34)
        for tile in placed:
            hit = tile_at(placed, tile["x"] + 1, tile["y"] + 1)
            self.assertIs(hit, tile)
        self.assertIsNone(tile_at(placed, 0, 0))
        self.assertIsNone(tile_at(placed, 479, 319))
        self.assertIsNone(tile_at(placed, "junk", 1))
        self.assertIsNone(tile_at([], 10, 10))


class RenderTilesTests(unittest.TestCase):
    def test_render_tiles_draws_every_plugin_panel_with_visible_accent(self):
        frame, tiles = render_tiles(_shared(), 480, 320, top=70, bottom=34)
        self.assertEqual(frame.size, (480, 320))
        self.assertEqual(len(tiles), len(KNOWN_TILE_IDS))
        baseline = Image.new("RGB", (480, 320), (10, 14, 24))
        for tile in tiles:
            # accent bar on the left edge of the panel
            self.assertEqual(
                frame.getpixel((tile["x"] + 1, tile["y"] + tile["h"] // 2)),
                tuple(tile["color"]),
                tile["id"],
            )
            # panel body is drawn (not the page background)
            self.assertNotEqual(
                frame.getpixel((tile["x"] + tile["w"] - 2, tile["y"] + tile["h"] - 2)),
                baseline.getpixel((tile["x"] + tile["w"] - 2, tile["y"] + tile["h"] - 2)),
                tile["id"],
            )
            # untouched top strip (where the chip dock goes) stays background
            self.assertEqual(frame.getpixel((2, 2)), (10, 14, 24))
        records = tile_records(tiles)
        json.dumps(records)  # JSON-safe for /api/state
        for record in records:
            for key in ("id", "title", "tag", "x", "y", "w", "h", "lines", "text", "page"):
                self.assertIn(key, record)
        lines = tiles_to_lines(tiles)
        self.assertEqual(len(lines), len(tiles))
        for tile in tiles:
            self.assertTrue(any(tile["id"] in line for line in lines), tile["id"])

    def test_waiting_password_and_blank_state_still_render_visible_tiles(self):
        frame, tiles = render_tiles({"plugins": [{"name": "display-password"}]}, 480, 320, top=70, bottom=34)
        tile = _tile(tiles, "display-password")
        self.assertEqual(tile["tag"], "OPT")
        self.assertEqual(
            frame.getpixel((tile["x"] + 1, tile["y"] + tile["h"] // 2)),
            tuple(tile["color"]),
        )
        # even a completely empty shared_state draws all eight panels
        frame, tiles = render_tiles({}, 480, 320, top=0, bottom=0)
        self.assertEqual(len(tiles), len(KNOWN_TILE_IDS))
        self.assertEqual(frame.getpixel((tiles[0]["x"] + 1, tiles[0]["y"] + tiles[0]["h"] // 2)), tuple(tiles[0]["color"]))

    def test_render_tiles_can_draw_onto_existing_frame_and_degrades_without_pillow(self):
        base = Image.new("RGB", (480, 320), (1, 2, 3))
        out, tiles = render_tiles(_shared(), 480, 320, top=70, bottom=34, frame=base)
        self.assertIs(out, base)
        self.assertEqual(out.getpixel((0, 0)), (1, 2, 3))
        self.assertTrue(tiles)
        with mock.patch.object(loki_tiles, "Image", None):
            out, tiles = render_tiles(_shared(), 480, 320, top=70, bottom=34)
        self.assertIsNone(out)
        self.assertEqual(len(tiles), len(KNOWN_TILE_IDS))
        self.assertTrue(all("x" in t and "y" in t for t in tiles))

    def test_render_tools_page_reads_dock_offset_and_bottom_reserve_from_ui(self):
        class _FakeUI:
            width = 480
            height = 320
            pages = ("scene", "brain", "tools", "krawl")
            _show_status = True
            _status = "CAP 12 run/14"
            _renderers = {"loki_animation": {}, "capture_engines": {}, "a2c_brain": {}}

            def _dock_offset(self, chips):
                return 4 + len(chips) * 16 + 2

        chips = [{"text": "A2C scan"}, {"text": "CAP 12 run"}]
        frame, tiles = render_tools_page(_FakeUI(), _shared(), chips)
        self.assertEqual(frame.size, (480, 320))
        top = 4 + 2 * 16 + 2
        for tile in tiles:
            self.assertGreaterEqual(tile["y"], top + 4 - 1)
            self.assertLessEqual(tile["y"] + tile["h"], 320 - 18 - 16)
        self.assertEqual(frame.getpixel((2, 2)), (10, 14, 24))


class ShippedPluginsEndToEndTests(unittest.TestCase):
    def test_every_enabled_shipped_plugin_gets_a_drawn_tile_from_stock_config(self):
        import tomllib
        from pathlib import Path

        import main

        root = Path(__file__).resolve().parent.parent
        config_path = root / "config.toml"
        if not config_path.exists():
            config_path = root / "config.example.toml"
        config = tomllib.loads(config_path.read_text(encoding="utf-8"))
        modules = main.discover_plugins()
        self.assertIn("memtemp", modules)
        instances = main.instantiate_plugins(modules, config)
        for name in (
            "display-password",
            "memtemp",
            "capture_engines",
            "a2c_brain",
            "krawl_honeypot",
            "themes",
            "loki_animation",
        ):
            self.assertIn(name, instances)

        shared = {"plugins": [{"name": name, "status": "active"} for name in instances]}
        for name, plugin in instances.items():
            state = getattr(plugin, "state", None)
            if isinstance(state, dict):
                shared[name] = state
        # The two plugins that only report after on_start() still get tiles:
        # give them the shape the main loop publishes once they run.
        shared["capture_engines"] = {
            "engines": {"bettercap": {"state": "running"}, "kismet": {"state": "ok"}},
            "cracks": [],
        }
        shared["loki_animation"] = {"stage": "egg", "level": 0, "mood": "happy", "xp": 0, "xp_next": 5}

        frame, tiles = render_tiles(shared, 480, 320, top=70, bottom=34)
        ids = {tile["id"] for tile in tiles}
        for name in instances:
            # a plugin folded into a fixed tile (h4x_tools -&gt; h4x-tools) is
            # represented by that tile's id
            if name in ids:
                continue
            self.assertIn(name.replace("_", "-"), ids, name)
        self.assertEqual(frame.size, (480, 320))
        for tile in tiles:
            self.assertEqual(
                frame.getpixel((tile["x"] + 1, tile["y"] + tile["h"] // 2)),
                tuple(tile["color"]),
                tile["id"],
            )
            self.assertTrue(tile["lines"], tile["id"])
        # The password plugin has no crack yet, but its tile is still drawn.
        password = _tile(tiles, "display-password")
        self.assertEqual(password["tag"], "OPT")
        self.assertIn("waiting", password["text"].lower())
        # memtemp reports something (real RAM on Windows, CPU/RAM on the Pi).
        memtemp = _tile(tiles, "memtemp")
        self.assertTrue(memtemp["lines"])
        self.assertTrue(memtemp["tag"] in ("RUN", "FB"))


class BadUsbTileTests(unittest.TestCase):
    def _base(self):
        return {
            "enabled": True,
            "armed": False,
            "armed_until": None,
            "arm_remaining": 0.0,
            "backend": "simulation",
            "running": False,
            "current": None,
            "queue": [],
            "queue_len": 0,
            "queue_active": False,
            "max_queue": 16,
            "total_payloads": 12,
            "payloads": [{"id": "a", "category": "sec"}, {"id": "b", "category": ""}],
            "categories": [{"name": "sec", "count": 1}, {"name": "", "count": 1}],
        }

    def test_badusb_is_a_fixed_tile_after_loki_animation_and_never_duplicated_as_extra(self):
        self.assertEqual(KNOWN_TILE_IDS.index("badusb"), KNOWN_TILE_IDS.index("loki_animation") + 1)
        self.assertIn("flipper", KNOWN_TILE_IDS)
        self.assertGreater(KNOWN_TILE_IDS.index("flipper"), KNOWN_TILE_IDS.index("badusb"))
        shared = _shared(badusb=self._base())
        shared["plugins"].append({"name": "badusb", "status": "active"})
        tiles = collect_tiles(shared)
        ids = [tile["id"] for tile in tiles]
        self.assertEqual(ids.count("badusb"), 1)
        self.assertEqual(ids, list(KNOWN_TILE_IDS))
        self.assertEqual(_tile(tiles, "badusb")["title"], "BADUSB")

    def test_badusb_tile_shows_safe_armed_running_queue_and_library(self):
        tile = _tile(collect_tiles(_shared(badusb=self._base())), "badusb")
        self.assertEqual((tile["title"], tile["tag"]), ("BADUSB", "FB"))
        self.assertEqual(tile["lines"], ["SAFE · sim", "12 scripts · 1 cats"])
        hid = self._base()
        hid["backend"] = "hid"
        tile = _tile(collect_tiles(_shared(badusb=hid)), "badusb")
        self.assertEqual(tile["tag"], "RUN")
        self.assertEqual(tile["lines"][0], "SAFE · HID")
        armed = dict(self._base(), armed=True, arm_remaining=42.6)
        tile = _tile(collect_tiles(_shared(badusb=armed)), "badusb")
        self.assertEqual(tile["tag"], "RUN")
        self.assertEqual(tile["lines"], ["ARMED 43s", "12 scripts · 1 cats"])
        armed_queue = dict(armed, queue=[{"id": "a", "name": "A"}], queue_len=1)
        tile = _tile(collect_tiles(_shared(badusb=armed_queue)), "badusb")
        self.assertEqual(tile["lines"], ["ARMED 43s", "queue 1 · tap to run"])
        running = dict(
            self._base(),
            running=True,
            backend="hid",
            queue_active=True,
            current={"id": "sec-a", "name": "Sec A", "sent": 3, "total": 10},
            queue=[{"id": "sec-a", "name": "Sec A"}, {"id": "b", "name": "B"}],
            queue_len=2,
        )
        tile = _tile(collect_tiles(_shared(badusb=running)), "badusb")
        self.assertEqual(tile["tag"], "RUN")
        self.assertEqual(tile["lines"], ["RUN Sec A 3/10", "queue 2 auto · HID"])
        queued = dict(self._base(), queue=[{"id": "a", "name": "A"}], queue_len=1)
        tile = _tile(collect_tiles(_shared(badusb=queued)), "badusb")
        self.assertEqual(tile["lines"], ["SAFE · sim", "queue 1 · tap to browse"])
        # uncategorized-only library ("" or "general"): no "N cats" claim
        bare = dict(self._base(), total_payloads=3, categories=[{"name": "", "count": 1}, {"name": "general", "count": 2}])
        tile = _tile(collect_tiles(_shared(badusb=bare)), "badusb")
        self.assertEqual(tile["lines"], ["SAFE · sim", "3 scripts · tap to browse"])

    def test_badusb_tile_handles_missing_disabled_and_junk_state(self):
        tile = _tile(collect_tiles({}), "badusb")
        self.assertEqual(tile["tag"], "OPT")
        self.assertIn("not reporting", tile["text"])
        disabled = _tile(collect_tiles(_shared(badusb={"enabled": False})), "badusb")
        self.assertEqual(disabled["tag"], "OPT")
        self.assertIn("disabled", disabled["text"])
        junk = collect_tiles(
            {
                "badusb": {
                    "enabled": True,
                    "payloads": "nope",
                    "queue": 5,
                    "current": "x",
                    "categories": [None, {"name": 3}, "sec"],
                    "total_payloads": "x",
                    "backend": 7,
                    "running": True,
                }
            }
        )
        tile = _tile(junk, "badusb")
        self.assertIn(tile["tag"], TAG_COLORS)
        self.assertTrue(tile["lines"])
        placed = layout_tiles(junk, 480, 320)
        json.dumps(tile_records(placed))
        for record in tile_records(placed):
            self.assertIn("id", record)
            self.assertIn("x", record)


class FlipperTileTests(unittest.TestCase):
    """The fixed FLIPPER tile: connection / battery / event count / last event."""

    def _connected(self, **overrides):
        state = {
            "enabled": True,
            "connected": True,
            "transport": "usb",
            "battery": 87,
            "events": 12,
            "last_event": "NFC read",
        }
        state.update(overrides)
        return state

    def test_flipper_is_a_fixed_tile_and_never_duplicated_as_extra(self):
        self.assertIn("flipper", KNOWN_TILE_IDS)
        self.assertGreater(KNOWN_TILE_IDS.index("flipper"), KNOWN_TILE_IDS.index("badusb"))
        self.assertGreaterEqual(len(KNOWN_TILE_IDS), 10)
        shared = _shared(flipper=self._connected())
        shared["plugins"].append({"name": "flipper", "status": "active"})
        tiles = collect_tiles(shared)
        ids = [tile["id"] for tile in tiles]
        self.assertEqual(ids.count("flipper"), 1)
        self.assertEqual(ids, list(KNOWN_TILE_IDS))
        tile = _tile(tiles, "flipper")
        self.assertEqual(tile["title"], "FLIPPER")
        self.assertEqual(tile["source"], "flipper")
        self.assertEqual(tile["page"], "tools")

    def test_flipper_tile_shows_connection_battery_event_count_and_last_event(self):
        tile = _tile(collect_tiles(_shared(flipper=self._connected())), "flipper")
        self.assertEqual(tile["tag"], "RUN")
        self.assertEqual(tile["lines"], ["USB connected · 87%", "12 ev · NFC read"])
        self.assertIn("USB connected", tile["text"])
        self.assertIn("87%", tile["text"])
        self.assertIn("12 ev", tile["text"])
        self.assertIn("NFC read", tile["text"])

        # battery as a nested dict / percent string, event_count key, dict last_event
        alt = _tile(
            collect_tiles(
                _shared(
                    flipper={
                        "connected": True,
                        "transport": "ble",
                        "battery": {"level": 64},
                        "event_count": 3,
                        "last_event": {"type": "subghz", "text": "subghz tx"},
                    }
                )
            ),
            "flipper",
        )
        self.assertEqual(alt["tag"], "RUN")
        self.assertEqual(alt["lines"], ["BLE connected · 64%", "3 ev · subghz tx"])

        # flipper_events list supplies the count and the last event
        events_tile = _tile(
            collect_tiles(
                _shared(
                    flipper={"connected": True, "transport": "usb", "battery_pct": "55%"},
                    flipper_events=["boot", {"name": "ir learn"}, "nfc read"],
                )
            ),
            "flipper",
        )
        self.assertEqual(events_tile["lines"], ["USB connected · 55%", "3 ev · nfc read"])

        # events int without a last event still shows the count
        counted = _tile(
            collect_tiles(_shared(flipper={"connected": True, "transport": "usb", "events": 4})),
            "flipper",
        )
        self.assertEqual(counted["lines"], ["USB connected", "4 ev · idle"])

    def test_flipper_tile_is_fb_for_mock_and_standby_and_opt_when_disabled_or_missing(self):
        mock = _tile(
            collect_tiles(
                _shared(flipper={"transport": "mock", "battery": 80, "event_count": 3, "last_event": {"text": "scan"}})
            ),
            "flipper",
        )
        self.assertEqual(mock["tag"], "FB")
        self.assertEqual(mock["lines"], ["mock · standby · 80%", "3 ev · scan"])

        simulated = _tile(collect_tiles(_shared(flipper={"connected": True, "transport": "mock"})), "flipper")
        self.assertEqual(simulated["tag"], "FB")
        self.assertEqual(simulated["lines"][0], "mock · standby")

        standby = _tile(
            collect_tiles(_shared(flipper={"connected": False, "transport": "usb", "battery_pct": 50})),
            "flipper",
        )
        self.assertEqual(standby["tag"], "FB")
        self.assertEqual(standby["lines"][0], "USB standby · 50%")

        disabled = _tile(collect_tiles(_shared(flipper={"enabled": False})), "flipper")
        self.assertEqual(disabled["tag"], "OPT")
        self.assertIn("disabled", disabled["text"])

        missing = _tile(collect_tiles({}), "flipper")
        self.assertEqual(missing["tag"], "OPT")
        self.assertIn("not reporting", missing["text"])
        self.assertIn("tap for controls", missing["text"])

        junk = collect_tiles({"flipper": "junk", "flipper_events": "junk"})
        tile = _tile(junk, "flipper")
        self.assertIn(tile["tag"], TAG_COLORS)
        self.assertTrue(tile["lines"])
        low = (tile["text"] + " " + tile["title"]).lower()
        self.assertNotIn("missing", low)
        self.assertNotIn("unconfigured", low)
        placed = layout_tiles(junk, 480, 320)
        json.dumps(tile_records(placed))
        for record in tile_records(placed):
            self.assertIn("id", record)
            self.assertIn("x", record)

    def test_flipper_tile_renders_in_the_tools_grid_with_its_accent(self):
        shared = _shared(flipper=self._connected())
        frame, tiles = render_tiles(shared, 480, 320, top=0, bottom=150)
        tile = _tile(tiles, "flipper")
        self.assertEqual(
            frame.getpixel((tile["x"] + 1, tile["y"] + tile["h"] // 2)),
            tuple(tile["color"]),
        )
        lines = tiles_to_lines(tiles)
        self.assertTrue(any("flipper" in line and "USB connected" in line for line in lines))


class ToolsPageRealLokiUiTests(unittest.TestCase):
    """Merged tools page: real LokiUI + 6-chip dock + cracked-AP card."""

    class _Display:
        def __init__(self):
            self.frames = []
            self.fb = object()
            self.available = True

        def draw_frame(self, image):
            self.frames.append(image)
            return True

        def close(self):
            pass

    def _ui(self, shared=None, pages=("scene", "brain", "tools", "krawl"), start="tools"):
        from loki_ui import LokiUI

        cfg = {"plugins": {"display": {"scene": "theme", "pages": list(pages), "start_page": start}}}
        display = self._Display()
        ui = LokiUI(display, config=cfg, width=480, height=320)
        ui.set_shared_state(shared if shared is not None else _shared())
        return display, ui

    @staticmethod
    def _chips(ui):
        for name, text in (
            ("a2c_brain", "A2C L scan 33% r+0.00"),
            ("capture_engines", "CAP 4 run 9 fb 1 hw"),
            ("krawl_honeypot", "KRAWL offline"),
            ("memtemp", "RAM 85%"),
            ("ip", "IP 192.168.1.42"),
            ("themes", "THEME mick_and_rorty"),
        ):
            ui.set_chip(name, text)

    def test_layout_tiles_right_inset_keeps_every_tile_left_of_the_dock(self):
        specs = collect_tiles(_shared())
        placed = layout_tiles(specs, 480, 320, top=0, bottom=150, right=170)
        self.assertTrue(placed)
        for tile in placed:
            self.assertLessEqual(tile["x"] + tile["w"], 480 - 170)
            self.assertGreaterEqual(tile["y"], 4)
            self.assertLessEqual(tile["y"] + tile["h"], 320 - 150)
        for index, first in enumerate(placed):
            for second in placed[index + 1:]:
                self.assertFalse(_rects_overlap(first, second), (first, second))

    def test_render_tools_page_prefers_dock_width_over_the_full_dock_strip(self):
        class _DockUI:
            width = 480
            height = 320
            pages = ("scene", "tools")
            _show_status = False
            _status = ""
            _renderers = {}

            def _dock_offset(self, chips):
                return 4 + len(chips) * 16 + 2

            def _dock_width(self, chips):
                return 120

        chips = [{"text": "A2C scan"}, {"text": "CAP 12 run"}]
        frame, tiles = render_tools_page(_DockUI(), _shared(), chips)
        self.assertEqual(frame.size, (480, 320))
        for tile in tiles:
            self.assertLessEqual(tile["x"] + tile["w"], 480 - 120)
            self.assertGreaterEqual(tile["y"], 4)
            self.assertLessEqual(tile["y"] + tile["h"], 320 - 18)
        # Starts at the top of the screen, not below the 38px dock strip.
        self.assertEqual(min(tile["y"] for tile in tiles), 4)

    def test_real_lokiui_tools_page_with_six_chips_has_readable_tiles_left_of_dock(self):
        shared = _shared()
        shared["plugins"] = list(shared["plugins"]) + [{"name": "pet_actions", "status": "active"}]
        shared["pet"] = {"fed": 2, "plays": 1, "mood": "happy", "level": 1}
        display, ui = self._ui(shared)
        self._chips(ui)
        ui.set_page("tools")
        ui.render(now=1.0, force=True)
        state = ui.state
        self.assertEqual(state["page"], "tools")
        self.assertEqual(state["active_renderer"], "tools")
        tiles = state["tiles"]
        ids = {tile["id"] for tile in tiles}
        self.assertEqual(len(tiles), len(KNOWN_TILE_IDS) + 1)
        self.assertIn("display-password", ids)
        self.assertIn("memtemp", ids)
        self.assertIn("pet_actions", ids)
        self.assertIn("badusb", ids)
        self.assertIn("flipper", ids)
        chips = [(name, {"text": text}) for name, text in state["chips"].items()]
        dock_w = ui._dock_width(chips)
        self.assertGreater(dock_w, 0)
        self.assertEqual(ui._dock_width([]), 0)  # no chips -> no inset
        self.assertGreater(ui._dock_width([("a2c", {"text": "A2C scan"})]), 0)
        frame = display.frames[-1]
        for tile in tiles:
            # Readable height (title + body lines), not an 8px sliver.
            self.assertGreaterEqual(tile["h"], 30, tile)
            self.assertLessEqual(tile["x"] + tile["w"], 480 - dock_w, tile)
            self.assertGreaterEqual(tile["y"], 0)
            self.assertLessEqual(tile["y"] + tile["h"], 320)
            self.assertEqual(
                frame.getpixel((tile["x"] + 1, tile["y"] + tile["h"] // 2)),
                tuple(tile["color"]),
                tile["id"],
            )
        for index, first in enumerate(tiles):
            for second in tiles[index + 1:]:
                self.assertFalse(_rects_overlap(first, second), (first, second))
        self.assertTrue(ui.page_lines("tools")[0].startswith("TOOLS"))
        json.dumps(tiles)  # JSON-safe for /api/state

    def test_cracked_ap_card_only_interrupts_the_scene_page_not_tools(self):
        display, ui = self._ui()
        self._chips(ui)
        ui.set_background(lambda width, height: Image.new("RGB", (width, height), (10, 20, 30)))
        calls = []

        def card(width, height):
            calls.append(1)
            return Image.new("RGB", (width, height), (255, 255, 0))

        ui.register_renderer("display-password", card, priority=60)
        for page in ("brain", "tools", "krawl"):
            ui.set_page(page)
            ui.render(now=1.0, force=True)
            self.assertEqual(ui.state["active_renderer"], page)
            self.assertNotEqual(display.frames[-1].getpixel((5, 5)), (255, 255, 0))
        self.assertEqual(calls, [])  # never even asked to draw off the scene page
        self.assertTrue(ui.state["tiles"])  # tools tiles survived
        ui.set_page("scene")
        ui.render(now=2.0, force=True)
        self.assertEqual(ui.state["active_renderer"], "display-password")
        self.assertEqual(display.frames[-1].getpixel((5, 5)), (255, 255, 0))
        self.assertEqual(len(calls), 1)

    def test_legacy_display_password_widget_value_feeds_the_tile(self):
        shared = _shared()
        shared.pop("display-password")
        shared["capture_engines"] = dict(shared["capture_engines"], cracks=[])
        _, ui = self._ui(shared)
        ui.set("display-password", "HomeNet: hunter2")
        ui.render(now=1.0, force=True)
        tile = _tile(ui.state["tiles"], "display-password")
        self.assertEqual(tile["tag"], "RUN")
        self.assertEqual(tile["lines"], ["HomeNet: hunter2"])
        self.assertIn("PASSWORD: HomeNet: hunter2", ui.page_lines("tools"))

if __name__ == "__main__":
    unittest.main()
