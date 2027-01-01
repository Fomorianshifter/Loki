"""Tests for plugins/companions.py: six theme companions with a job.

Covers the catalogue (name, role, full status voice per theme), the
shared_state["companion"] contract, event narration (cracks, handshakes,
engines, discovery, krawl, controls), status voice + sticky quips, the
FEED / PLAY hand-off (hook and queue), the optional companion_brain and
loki_controls inputs, persistence and a main.py-style frame swap.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from urllib.request import urlopen

import main
from plugins import companions as companions_module
from plugins.companions import (
    COMPANIONS,
    DEFAULT_THEME,
    VOICE_KEYS,
    XP_DEFAULTS,
    CompanionPlugin,
    companion_for_theme,
    normalize_theme_key,
    theme_label,
)

try:
    import themes as themes_module
except Exception:  # pragma: no cover - Pillow missing
    themes_module = None

try:
    from plugins.pet_actions import PetActionsPlugin
except Exception:  # pragma: no cover - optional plugin not present
    PetActionsPlugin = None

try:
    from plugins.a2c_brain import A2CBrainPlugin
except Exception:  # pragma: no cover - optional plugin not present
    A2CBrainPlugin = None


class _FakeLoki:
    def __init__(self, shared_state=None, ui=None):
        self.shared_state = shared_state
        self.ui = ui


class _Clock:
    def __init__(self, now=1000.0):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)
        return self.now


def _make(td, **overrides):
    cfg = {"state_path": str(Path(td) / "companions.json"), "persist": False}
    cfg.update(overrides)
    return CompanionPlugin(cfg)


def _start(plugin, root=None):
    if root is None:
        root = {}
    plugin.on_start(_FakeLoki(root))
    return root


def _tick(plugin, root, frame=None, clock=None):
    """One main.py-style frame: fresh dict -> on_tick -> swap into root."""
    if frame is None:
        frame = {}
    if clock is not None:
        plugin._clock = clock
    plugin.on_tick(frame)
    root.update(frame)
    for stale in [key for key in root if key not in frame]:
        del root[stale]
    return frame


def _crack(ssid="CafeNet", passwd="latte", **extra):
    record = {"ssid": ssid, "passwd": passwd, "key": ssid + "|" + passwd, "source": "hashcat"}
    record.update(extra)
    return record


def _engine(status="running", standin=False, state="RUN", **extra):
    view = {"status": status, "standin": standin, "state": state, "reason": status}
    view.update(extra)
    return view


def _capture(running=0, degraded=0, total=14, engines=None, cracks=None, queue=None, iface="wlan1"):
    block = {
        "summary": {"running": running, "degraded": degraded, "total": total},
        "engines": engines if engines is not None else {},
        "iface": iface,
    }
    if cracks is not None:
        block["cracks"] = cracks
    if queue is not None:
        block["metasploit_queue"] = queue
    return block


def _armed(td, clock=None, **overrides):
    """Plugin with persist off, a fake clock, on_start done; returns (plugin, root, clock)."""
    plugin = _make(td, **overrides)
    clock = clock or _Clock()
    plugin._clock = clock
    root = _start(plugin)
    return plugin, root, clock


# ---------------------------------------------------------------------------
# Discovery, config, catalogue


class DiscoveryAndConfigTests(unittest.TestCase):
    def test_main_discovers_companions_and_instantiates_or_skips_it(self):
        modules = main.discover_plugins()
        self.assertIn("companions", modules)
        module = modules["companions"]
        self.assertTrue(hasattr(module, "Plugin"))
        self.assertEqual(module.Plugin.__name__, CompanionPlugin.__name__)

        enabled = main.instantiate_plugins({"companions": module}, {"plugins": {}})
        self.assertIn("companions", enabled)
        self.assertEqual(type(enabled["companions"]).__name__, CompanionPlugin.__name__)
        disabled = main.instantiate_plugins(
            {"companions": module},
            {"plugins": {"companions": {"enabled": False}}},
        )
        self.assertNotIn("companions", disabled)

    def test_disabled_plugin_publishes_nothing_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "companions.json"
            plugin = CompanionPlugin({"enabled": False, "state_path": str(path), "persist": True})
            root = {}
            plugin.on_start(_FakeLoki(root))
            self.assertEqual(root, {})
            frame = {}
            plugin.on_tick(frame)
            self.assertEqual(frame, {})
            self.assertEqual(plugin.state, {})
            plugin.on_stop()
            self.assertFalse(path.exists())

    def test_bad_config_values_fall_back_safely(self):
        plugin = CompanionPlugin({
            "line_seconds": "not-a-number",
            "xp_per_level": "zero",
            "seen_limit": "5",
            "xp_crack": -5,
            "xp_play": "3",
            "theme": "no-such-theme",
            "enabled": "maybe",
            "persist": "nope",
        })
        self.assertIsNone(plugin.configured_theme)
        self.assertTrue(plugin.enabled)
        self.assertTrue(plugin.persist)
        self.assertEqual(plugin.line_seconds, 6.0)
        self.assertEqual(plugin.xp_per_level, 10)
        self.assertEqual(plugin.seen_limit, 16)
        self.assertEqual(plugin.xp["xp_crack"], 0)
        self.assertEqual(plugin.xp["xp_play"], 3)
        self.assertEqual(plugin.xp["xp_feed"], XP_DEFAULTS["xp_feed"])

    def test_config_theme_override_pins_the_companion(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, theme="volt")
            frame = _tick(plugin, root, {"themes": {"active": "forest"}}, clock)
            self.assertEqual(frame["companion"]["id"], "volt")
            self.assertEqual(frame["companion"]["theme"], "cyber")
            frame = _tick(plugin, root, {"themes": {"active": "rick_and_morty"}}, clock)
            self.assertEqual(frame["companion"]["id"], "volt")

    def test_xp_weights_from_config(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_crack=7, xp_per_level=100)
            _tick(plugin, root, {"capture_engines": _capture(cracks=[])}, clock)
            frame = _tick(
                plugin, root,
                {"capture_engines": _capture(engines={"bettercap": _engine()}, cracks=[_crack()])},
                clock,
            )
            self.assertEqual(frame["companion"]["xp"], 7)
            self.assertEqual(frame["companion"]["level"], 1)
            self.assertEqual(frame["companion"]["xp_next"], 100)


class CatalogTests(unittest.TestCase):
    def test_every_theme_has_a_name_role_and_full_voice(self):
        self.assertEqual(set(COMPANIONS), {"lair", "rick_and_morty", "adventure_land", "cyber", "space", "forest"})
        ids, names = set(), set()
        for theme, spec in COMPANIONS.items():
            self.assertEqual(spec["theme"], theme)
            for field in ("id", "name", "role", "tagline"):
                self.assertIsInstance(spec[field], str, (theme, field))
                self.assertTrue(spec[field].strip(), (theme, field))
            self.assertNotIn(spec["id"], ids)
            self.assertNotIn(spec["name"], names)
            ids.add(spec["id"])
            names.add(spec["name"])
            self.assertEqual(len(spec["color"]), 3)
            self.assertTrue(all(isinstance(c, int) and 0 <= c <= 255 for c in spec["color"]))
            voice = spec["voice"]
            for key in VOICE_KEYS:
                self.assertIn(key, voice, (theme, key))
                lines = voice[key]
                self.assertIsInstance(lines, tuple, (theme, key))
                self.assertTrue(lines, (theme, key))
                for line in lines:
                    self.assertIsInstance(line, str, (theme, key))
                    self.assertTrue(line.strip(), (theme, key))

    def test_known_companions_match_the_registered_themes(self):
        if themes_module is None:
            self.skipTest("themes module unavailable")
        for theme in COMPANIONS:
            self.assertIn(theme, themes_module.THEMES)
        for theme in themes_module.THEMES:
            spec = companion_for_theme(theme)
            self.assertTrue(spec.get("name"))
            self.assertTrue(spec.get("role"))
            self.assertTrue(spec["voice"].get("crack"))

    def test_aliases_and_companion_names_resolve(self):
        self.assertEqual(normalize_theme_key("rick"), "rick_and_morty")
        self.assertEqual(normalize_theme_key("Rick and Morty"), "rick_and_morty")
        self.assertEqual(normalize_theme_key("adventure_time"), "adventure_land")
        self.assertEqual(normalize_theme_key("finn"), "adventure_land")
        self.assertEqual(normalize_theme_key("cyberpunk"), "cyber")
        self.assertEqual(normalize_theme_key("volt"), "cyber")
        self.assertEqual(normalize_theme_key("galaxy"), "space")
        self.assertEqual(normalize_theme_key("cosmo"), "space")
        self.assertEqual(normalize_theme_key("woods"), "forest")
        self.assertEqual(normalize_theme_key("Ember"), "lair")
        self.assertEqual(normalize_theme_key("hoot"), "forest")
        self.assertIsNone(normalize_theme_key("no-such-theme"))
        self.assertIsNone(normalize_theme_key(""))
        self.assertIsNone(normalize_theme_key(None))
        self.assertEqual(companion_for_theme("nope")["theme"], DEFAULT_THEME)

    def test_voice_templates_format_cleanly_and_carry_their_facts(self):
        values = {
            "name": "N", "role": "R", "id": "id", "ssid": "SSIDX", "passwd": "PASSX",
            "count": "9", "cracks": "8", "running": "5", "total": "14", "degraded": "3",
            "hits": "4", "creds": "2", "source": "SRCX", "engine": "ENGX", "doing": "DOINGX",
            "text": "TEXTX", "suggestion": "SUGGX", "actor": "ACTX", "new": "6",
            "level": "7", "iface": "wlan1", "mood": "content",
        }
        required = {
            "crack": ("SSIDX", "PASSX"),
            "engine_up": ("ENGX",), "engine_down": ("ENGX",),
            "doing": ("DOINGX",), "control": ("TEXTX",), "brain": ("SUGGX",),
            "level": ("7",), "handshake": ("SRCX",), "discovery": ("6",),
            "krawl": ("4", "2"), "status_running": ("5", "14"),
            "status_degraded": ("3", "5", "14"), "status_cracks": ("8",),
        }
        for theme, spec in COMPANIONS.items():
            for key in VOICE_KEYS:
                for template in spec["voice"][key]:
                    line = companions_module._fmt(template, values)
                    self.assertTrue(line.strip(), (theme, key))
                    self.assertNotIn("{", line, (theme, key, template))
                    self.assertNotIn("}", line, (theme, key, template))
                    # Formatting never puts the placeholder name in the output.
                    for needle in required.get(key, ()):
                        self.assertIn(needle, line, (theme, key, template))
        # Unknown placeholders degrade to empty instead of raising.
        self.assertEqual(companions_module._fmt("a {nope} b", {}), "a  b")
        self.assertEqual(companions_module._fmt("a {broken", {}), "a {broken")

    def test_theme_labels(self):
        self.assertEqual(theme_label("lair"), "Lair")
        self.assertEqual(theme_label("rick"), "Rick and Morty")
        self.assertEqual(theme_label("adventure_land"), "Adventure Land")
        self.assertEqual(theme_label("cyber"), "Cyber")
        self.assertEqual(theme_label("space"), "Space")
        self.assertEqual(theme_label("forest"), "Forest")


# ---------------------------------------------------------------------------
# The published contract


class PublishContractTests(unittest.TestCase):
    def test_first_tick_publishes_companion_contract(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td)
            frame = _tick(plugin, root, {}, clock)
            c = frame["companion"]
            for field in ("id", "name", "theme", "role", "useful", "acts", "level",
                          "mood", "line", "voice", "speaking", "color"):
                self.assertIn(field, c)
            self.assertEqual(c["id"], "ember")
            self.assertEqual(c["name"], "Ember")
            self.assertEqual(c["role"], "Hoard Keeper")
            self.assertEqual(c["theme"], "lair")
            self.assertEqual(c["useful"], 0)
            self.assertEqual(c["acts"], 1)  # the boot line
            self.assertEqual(c["level"], 1)
            self.assertEqual(c["mood"], "content")
            self.assertTrue(c["line"])
            self.assertEqual(c["voice"], "boot")
            self.assertTrue(c["speaking"])
            self.assertTrue(callable(frame["companion_action"]))
            self.assertTrue(callable(root["companion_action"]))
            self.assertEqual(root["companions"]["line"], c["line"])
            self.assertEqual(root["companions"]["summary"].split(" · ")[0], "Ember")
            self.assertEqual(len(root["companions"]["catalog"]), 6)
            json.dumps(frame["companion"])
            json.dumps(frame["companions"])
            self.assertEqual(set(frame["companions"]["catalog"][0]), {"id", "name", "role", "theme"})

    def test_hook_identity_is_stable_across_ticks(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td)
            f1 = _tick(plugin, root, {}, clock)
            hook = f1["companion_action"]
            f2 = _tick(plugin, root, {}, clock)
            self.assertIs(f2["companion_action"], hook)
            self.assertIs(root["companion_action"], hook)

    def test_follows_active_theme_and_switches_companion(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td)
            frame = _tick(plugin, root, {"themes": {"active": "rick_and_morty", "label": "Rick and Morty"}}, clock)
            self.assertEqual(frame["companion"]["id"], "rick")
            self.assertEqual(frame["companion"]["theme"], "rick_and_morty")
            self.assertEqual(frame["companion"]["name"], "Rick")
            self.assertEqual(frame["companion"]["role"], "Lab Chief")
            self.assertEqual(frame["companion"]["voice"], "boot")
            clock.advance(10)
            frame = _tick(plugin, root, {"themes": {"active": "adventure_land"}}, clock)
            self.assertEqual(frame["companion"]["id"], "finn")
            self.assertEqual(frame["companion"]["name"], "Finn")
            clock.advance(10)
            frame = _tick(plugin, root, {"themes": {"active": "cyber"}}, clock)
            self.assertEqual(frame["companion"]["id"], "volt")
            clock.advance(10)
            frame = _tick(plugin, root, {"themes": {"active": "space"}}, clock)
            self.assertEqual(frame["companion"]["id"], "cosmo")
            clock.advance(10)
            frame = _tick(plugin, root, {"themes": {"active": "forest"}}, clock)
            self.assertEqual(frame["companion"]["id"], "hoot")

    def test_switch_keeps_totals_monotonic_and_keeps_per_companion_progress(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_per_level=100)
            _tick(plugin, root, {"capture_engines": _capture(cracks=[]), "themes": {"active": "lair"}}, clock)
            frame = _tick(plugin, root, {"capture_engines": _capture(cracks=[_crack()]), "themes": {"active": "lair"}}, clock)
            self.assertEqual(frame["companion"]["useful"], 1)
            self.assertEqual(frame["companion"]["xp"], 10)
            acts_before = frame["companion"]["acts"]
            # Switch theme: a fresh companion with its own XP, global totals kept.
            frame = _tick(plugin, root, {"themes": {"active": "cyber"}}, clock)
            self.assertEqual(frame["companion"]["id"], "volt")
            self.assertEqual(frame["companion"]["xp"], 0)
            self.assertEqual(frame["companion"]["useful"], 1)
            self.assertGreaterEqual(frame["companion"]["acts"], acts_before)
            # Switching back keeps Ember's XP.
            frame = _tick(plugin, root, {"themes": {"active": "lair"}}, clock)
            self.assertEqual(frame["companion"]["id"], "ember")
            self.assertEqual(frame["companion"]["xp"], 10)
            self.assertEqual(frame["companion"]["useful"], 1)

    def test_unknown_active_theme_falls_back_to_lair(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td)
            frame = _tick(plugin, root, {"themes": {"active": "not_a_theme"}}, clock)
            self.assertEqual(frame["companion"]["id"], "ember")
            self.assertEqual(frame["companion"]["theme"], "lair")

    def test_junk_shared_state_never_raises(self):
        junk_frames = [
            {"themes": "bad", "capture_engines": [], "companion_brain": 5, "loki_controls": "x"},
            {"capture_engines": {"summary": "nope", "engines": [], "cracks": "x", "metasploit_queue": {}}},
            {"capture_engines": {"summary": {"running": "many"}, "engines": {"bad": None, "worse": "x"}}},
            {"capture_engines": {"cracks": [None, "x", {"ssid": 5, "passwd": None}], "engines": {"a": _engine()}}},
            {"krawl": {"honeypot_triggers": "x", "credentials_captured": None}},
            {"bettercap": {"ap_count": "x", "client_count": []}},
            {"a2c_brain": {"observation": "broken"}},
            {"loki_controls": {"live": {"doing": 123, "last_event": {"id": None, "text": 7}}}},
            {"loki_controls": {"live": {"last_event": []}}},
            {"companion_brain": {"actors": "no", "updates": "x", "value": float("nan"), "best": {}}},
            {"companion_actions": "not-a-list"},
            {"companion_actions": [None, 5, {"action": None}, {"action": "feed"}]},
        ]
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td)
            for frame in junk_frames:
                out = {}
                plugin.on_tick(out)
                # Merge the junk frame with the published keys for one tick.
                merged = dict(frame)
                plugin.on_tick(merged)
                json.dumps(merged["companion"])
                self.assertIsInstance(merged["companion"]["line"], str)
                clock.advance(1)


# ---------------------------------------------------------------------------
# Events


class EventTests(unittest.TestCase):
    def test_crack_event_reacts_pays_and_bumps_useful(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td)
            _tick(plugin, root, {"capture_engines": _capture(cracks=[])}, clock)
            frame = _tick(
                plugin, root,
                {"capture_engines": _capture(engines={"bettercap": _engine()}, cracks=[_crack("CafeNet", "latte")])},
                clock,
            )
            c = frame["companion"]
            self.assertEqual(c["useful"], 1)
            self.assertEqual(c["xp"], 10)
            self.assertEqual(c["level"], 2)  # 10 xp / 10 per level
            self.assertEqual(c["voice"], "crack")
            self.assertTrue(c["speaking"])
            self.assertIn("CafeNet", c["line"])
            self.assertIn("latte", c["line"])
            self.assertEqual(c["mood"], "happy")  # 60 + 15 + 5 (level) = 80
            self.assertEqual(c["profile"]["useful"], 1)

    def test_first_capture_sighting_is_baseline_not_spam(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td)
            frame = _tick(
                plugin, root,
                {"capture_engines": _capture(
                    running=2,
                    engines={"kismet": _engine(), "bettercap": _engine()},
                    cracks=[_crack("OldNet", "oldpass")],
                    queue=[{"id": "handshake:old.pcap", "source": "bettercap"}],
                )},
                clock,
            )
            self.assertEqual(frame["companion"]["useful"], 0)
            self.assertEqual(frame["companion"]["xp"], 0)
            self.assertEqual(frame["companion"]["voice"], "boot")
            # A crack that shows up afterwards still fires.
            frame = _tick(
                plugin, root,
                {"capture_engines": _capture(
                    running=2,
                    engines={"kismet": _engine(), "bettercap": _engine()},
                    cracks=[_crack("OldNet", "oldpass"), _crack("NewNet", "newpass")],
                    queue=[{"id": "handshake:old.pcap", "source": "bettercap"}],
                )},
                clock,
            )
            self.assertEqual(frame["companion"]["useful"], 1)
            self.assertIn("NewNet", frame["companion"]["line"])
            self.assertNotIn("OldNet", frame["companion"]["line"])

    def test_crack_pays_once_across_ticks_rotation_and_restart(self):
        with tempfile.TemporaryDirectory() as td:
            path = str(Path(td) / "companions.json")
            plugin = CompanionPlugin({"state_path": path, "persist": True, "xp_per_level": 100})
            clock = _Clock()
            plugin._clock = clock
            root = _start(plugin)
            _tick(plugin, root, {"capture_engines": _capture(cracks=[])}, clock)
            crack = _crack("CafeNet", "latte")
            frame = _tick(plugin, root, {"capture_engines": _capture(cracks=[crack])}, clock)
            self.assertEqual(frame["companion"]["useful"], 1)
            # Same crack again on the next tick: no double pay.
            frame = _tick(plugin, root, {"capture_engines": _capture(cracks=[crack])}, clock)
            self.assertEqual(frame["companion"]["useful"], 1)
            # Potfile list rotates out and back in: still no double pay.
            frame = _tick(plugin, root, {"capture_engines": _capture(cracks=[])}, clock)
            frame = _tick(plugin, root, {"capture_engines": _capture(cracks=[crack])}, clock)
            self.assertEqual(frame["companion"]["useful"], 1)
            self.assertEqual(frame["companion"]["xp"], 10)
            plugin.on_stop()

            # Restart with the same state file: the old crack is remembered.
            plugin2 = CompanionPlugin({"state_path": path, "persist": True, "xp_per_level": 100})
            clock2 = _Clock(2000.0)
            plugin2._clock = clock2
            root2 = _start(plugin2)
            frame = _tick(plugin2, root2, {"capture_engines": _capture(cracks=[crack])}, clock2)
            self.assertEqual(frame["companion"]["useful"], 1)
            self.assertEqual(frame["companion"]["xp"], 10)
            self.assertEqual(frame["companion"]["level"], 1)
            # A brand-new crack after the restart still pays.
            frame = _tick(
                plugin2, root2,
                {"capture_engines": _capture(cracks=[crack, _crack("Other", "secret")])},
                clock2,
            )
            self.assertEqual(frame["companion"]["useful"], 2)
            self.assertEqual(frame["companion"]["xp"], 20)
            self.assertEqual(frame["companion"]["level"], 1)  # xp_per_level=100
            stored = json.loads(Path(path).read_text(encoding="utf-8"))
            self.assertIn("CafeNet|latte", stored["seen_cracks"])
            self.assertIn("Other|secret", stored["seen_cracks"])
            self.assertEqual(stored["profiles"]["ember"]["xp"], 20)

    def test_multiple_new_cracks_in_one_tick_each_pay_once(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_per_level=100)
            _tick(plugin, root, {"capture_engines": _capture(cracks=[])}, clock)
            frame = _tick(
                plugin, root,
                {"capture_engines": _capture(cracks=[_crack("A", "1"), _crack("B", "2"), _crack("C", "3")])},
                clock,
            )
            c = frame["companion"]
            self.assertEqual(c["useful"], 3)
            self.assertEqual(c["xp"], 30)
            self.assertEqual(c["profile"]["useful"], 3)
            self.assertIn(c["voice"], ("crack",))

    def test_engine_up_and_down_events_from_engine_rows(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_per_level=100)
            engines = {"kismet": _engine("running"), "bettercap": _engine("degraded", standin=True, state="DEGR")}
            _tick(plugin, root, {"capture_engines": _capture(running=1, degraded=1, engines=engines)}, clock)
            engines_up = {"kismet": _engine("running"), "bettercap": _engine("running", standin=False, state="RUN")}
            frame = _tick(plugin, root, {"capture_engines": _capture(running=2, degraded=0, engines=engines_up)}, clock)
            c = frame["companion"]
            self.assertEqual(c["useful"], 1)
            self.assertEqual(c["xp"], 4)
            self.assertEqual(c["voice"], "engine_up")
            self.assertIn("bettercap", c["line"])
            # Stand-in returns: engine_down.
            engines_down = {"kismet": _engine("running"), "bettercap": _engine("degraded", standin=True, state="DEGR")}
            frame = _tick(plugin, root, {"capture_engines": _capture(running=1, degraded=1, engines=engines_down)}, clock)
            c = frame["companion"]
            self.assertEqual(c["useful"], 2)
            self.assertEqual(c["xp"], 6)
            self.assertEqual(c["voice"], "engine_down")
            self.assertIn("bettercap", c["line"])
            # No change: no further events.
            frame = _tick(plugin, root, {"capture_engines": _capture(running=1, degraded=1, engines=engines_down)}, clock)
            self.assertEqual(frame["companion"]["useful"], 2)

    def test_engine_going_off_or_down_is_an_engine_down_event(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_per_level=100)
            _tick(plugin, root, {"capture_engines": _capture(engines={"wifite2": _engine("running")})}, clock)
            frame = _tick(plugin, root, {"capture_engines": _capture(engines={"wifite2": _engine("disabled", state="OFF")})}, clock)
            self.assertEqual(frame["companion"]["voice"], "engine_down")
            self.assertIn("wifite2", frame["companion"]["line"])
            self.assertEqual(frame["companion"]["useful"], 1)

    def test_summary_running_fallback_engine_events(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_per_level=100)
            _tick(plugin, root, {"capture_engines": _capture(running=4)}, clock)
            frame = _tick(plugin, root, {"capture_engines": _capture(running=5)}, clock)
            self.assertEqual(frame["companion"]["voice"], "engine_up")
            self.assertEqual(frame["companion"]["useful"], 1)
            frame = _tick(plugin, root, {"capture_engines": _capture(running=3)}, clock)
            self.assertEqual(frame["companion"]["voice"], "engine_down")
            self.assertEqual(frame["companion"]["useful"], 2)
            frame = _tick(plugin, root, {"capture_engines": _capture(running=3)}, clock)
            self.assertEqual(frame["companion"]["useful"], 2)

    def test_handshake_event_from_metasploit_queue(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_per_level=100)
            old = {"id": "handshake:old.pcap", "source": "bettercap", "pcap": "old.pcap"}
            _tick(plugin, root, {"capture_engines": _capture(queue=[old], cracks=[])}, clock)
            new = {"id": "handshake:new.pcap", "source": "bettercap", "pcap": "new.pcap"}
            crack_ev = {"id": "crack:Cafe|latte", "ssid": "Cafe", "passwd": "latte"}
            frame = _tick(plugin, root, {"capture_engines": _capture(queue=[old, new, crack_ev])}, clock)
            c = frame["companion"]
            self.assertEqual(c["useful"], 1)  # crack:* queue ids do not double count
            self.assertEqual(c["voice"], "handshake")
            self.assertIn("bettercap", c["line"])
            self.assertEqual(c["xp"], 3)
            frame = _tick(plugin, root, {"capture_engines": _capture(queue=[old, new, crack_ev])}, clock)
            self.assertEqual(frame["companion"]["useful"], 1)

    def test_krawl_hit_event(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_per_level=100)
            _tick(plugin, root, {"krawl": {"online": True, "honeypot_triggers": 2, "credentials_captured": 0}}, clock)
            frame = _tick(plugin, root, {"krawl": {"online": True, "honeypot_triggers": 5, "credentials_captured": 1}}, clock)
            c = frame["companion"]
            self.assertEqual(c["useful"], 1)
            self.assertEqual(c["voice"], "krawl")
            self.assertIn("5", c["line"])
            self.assertIn("1", c["line"])
            self.assertEqual(c["xp"], 6)  # max(3 hits, 1 cred) * 2 xp_krawl
            frame = _tick(plugin, root, {"krawl": {"online": True, "honeypot_triggers": 5, "credentials_captured": 1}}, clock)
            self.assertEqual(frame["companion"]["useful"], 1)

    def test_discovery_from_bettercap_and_from_a2c_brain(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_per_level=100)
            _tick(plugin, root, {"bettercap": {"ap_count": 3, "client_count": 4}}, clock)
            frame = _tick(plugin, root, {"bettercap": {"ap_count": 5, "client_count": 4}}, clock)
            c = frame["companion"]
            self.assertEqual(c["voice"], "discovery")
            self.assertEqual(c["useful"], 1)
            self.assertIn("2", c["line"])
            self.assertEqual(c["xp"], 2)
            # a2c_brain observation deltas when no bettercap block is present.
            frame = _tick(plugin, root, {
                "bettercap": {},
                "a2c_brain": {"observation": {"delta_ap": 2, "delta_clients": 1}},
            }, clock)
            self.assertEqual(frame["companion"]["voice"], "discovery")
            self.assertEqual(frame["companion"]["useful"], 2)
            self.assertIn("3", frame["companion"]["line"])

    def test_display_password_fallback_when_capture_engines_absent(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_per_level=100)
            _tick(plugin, root, {"display-password": {"waiting": True, "ssid": "", "passwd": ""}}, clock)
            frame = _tick(plugin, root, {"display-password": {"ssid": "CafeNet", "passwd": "latte", "source": "hashcat"}}, clock)
            self.assertEqual(frame["companion"]["useful"], 1)
            self.assertEqual(frame["companion"]["voice"], "crack")
            self.assertIn("CafeNet", frame["companion"]["line"])
            # Demo entries never count.
            frame = _tick(plugin, root, {"display-password": {"ssid": "Demo", "passwd": "x", "demo": True}}, clock)
            self.assertEqual(frame["companion"]["useful"], 1)


# ---------------------------------------------------------------------------
# Status voice, sticky quips, loki_controls


class StatusVoiceAndControlsTests(unittest.TestCase):
    def test_quip_is_sticky_then_falls_back_to_status(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, line_seconds=5.0)
            _tick(plugin, root, {"capture_engines": _capture(running=4, cracks=[])}, clock)
            frame = _tick(plugin, root, {"capture_engines": _capture(running=4, cracks=[_crack()])}, clock)
            line = frame["companion"]["line"]
            self.assertTrue(frame["companion"]["speaking"])
            clock.advance(3.0)
            frame = _tick(plugin, root, {"capture_engines": _capture(running=4, cracks=[_crack()])}, clock)
            self.assertTrue(frame["companion"]["speaking"])
            self.assertEqual(frame["companion"]["line"], line)
            clock.advance(3.0)  # 6s > line_seconds
            frame = _tick(plugin, root, {"capture_engines": _capture(running=4, cracks=[_crack()])}, clock)
            self.assertFalse(frame["companion"]["speaking"])
            self.assertEqual(frame["companion"]["voice"], "status_running")
            self.assertIn("4", frame["companion"]["line"])
            self.assertIn("14", frame["companion"]["line"])

    def test_status_voice_priority_doing_degraded_running_cracks_idle(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td)
            # idle first (no capture block yet)
            _tick(plugin, root, {}, clock)
            clock.advance(20)
            frame = _tick(plugin, root, {}, clock)
            self.assertEqual(frame["companion"]["voice"], "idle")
            self.assertFalse(frame["companion"]["speaking"])

        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td)
            engines = {"kismet": _engine("running"), "bettercap": _engine("degraded", standin=True, state="DEGR")}
            _tick(plugin, root, {"capture_engines": _capture(running=1, degraded=1, engines=engines)}, clock)
            clock.advance(20)
            frame = _tick(plugin, root, {"capture_engines": _capture(running=1, degraded=1, engines=engines)}, clock)
            self.assertEqual(frame["companion"]["voice"], "status_degraded")
            self.assertIn("1", frame["companion"]["line"])
            # running once the stand-in is gone (no new engine event: same count)
            engines_up = {"kismet": _engine("running"), "bettercap": _engine("running")}
            clock.advance(20)
            frame = _tick(plugin, root, {"capture_engines": _capture(running=2, degraded=0, engines=engines_up)}, clock)
            if frame["companion"]["speaking"]:
                # the engine coming up is a real event; let its quip expire
                clock.advance(20)
                frame = _tick(plugin, root, {"capture_engines": _capture(running=2, degraded=0, engines=engines_up)}, clock)
            self.assertEqual(frame["companion"]["voice"], "status_running")
            self.assertIn("2", frame["companion"]["line"])
            self.assertIn("14", frame["companion"]["line"])
            # doing (loki_controls) beats everything
            clock.advance(20)
            frame = _tick(plugin, root, {
                "capture_engines": _capture(running=2, degraded=0, engines=engines_up),
                "loki_controls": {"live": {"doing": "scanning wlan1"}},
            }, clock)
            self.assertEqual(frame["companion"]["voice"], "doing")
            self.assertIn("scanning wlan1", frame["companion"]["line"])
            self.assertFalse(frame["companion"]["speaking"])

        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td)
            _tick(plugin, root, {"capture_engines": _capture(running=0, cracks=[])}, clock)
            _tick(plugin, root, {"capture_engines": _capture(running=0, cracks=[_crack()])}, clock)
            clock.advance(20)
            frame = _tick(plugin, root, {"capture_engines": _capture(running=0, cracks=[_crack()])}, clock)
            self.assertEqual(frame["companion"]["voice"], "status_cracks")
            self.assertIn("1", frame["companion"]["line"])

    def test_control_doing_line_is_preferred_only_when_present(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td)
            _tick(plugin, root, {"loki_controls": {"live": {"doing": "running msfconsole"}}}, clock)
            clock.advance(20)
            frame = _tick(plugin, root, {"loki_controls": {"live": {"doing": "running msfconsole"}}}, clock)
            self.assertIn("running msfconsole", frame["companion"]["line"])
            self.assertEqual(frame["companion"]["voice"], "doing")
            # Doing gone -> back to the companion's own status voice.
            frame = _tick(plugin, root, {"loki_controls": {"live": {"doing": ""}}}, clock)
            self.assertEqual(frame["companion"]["voice"], "idle")
            self.assertTrue(frame["companion"]["line"])

    def test_control_last_event_quips_once_per_event_id(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_per_level=100)
            frame = _tick(plugin, root, {"loki_controls": {"live": {
                "doing": "scanning wlan1",
                "last_event": {"id": "evt-1", "kind": "start", "text": "started scan"},
            }}}, clock)
            c = frame["companion"]
            self.assertEqual(c["voice"], "control")
            self.assertIn("started scan", c["line"])
            self.assertEqual(c["useful"], 1)
            self.assertEqual(c["xp"], 1)
            # Same event id again: no second quip, no second useful bump.
            clock.advance(20)
            frame = _tick(plugin, root, {"loki_controls": {"live": {
                "doing": "scanning wlan1",
                "last_event": {"id": "evt-1", "kind": "start", "text": "started scan"},
            }}}, clock)
            self.assertEqual(frame["companion"]["useful"], 1)
            self.assertEqual(frame["companion"]["voice"], "doing")
            # New event id: one more quip + bump.
            frame = _tick(plugin, root, {"loki_controls": {"live": {
                "doing": "idle",
                "last_event": {"id": "evt-2", "text": "scan finished"},
            }}}, clock)
            self.assertEqual(frame["companion"]["voice"], "control")
            self.assertIn("scan finished", frame["companion"]["line"])
            self.assertEqual(frame["companion"]["useful"], 2)
            # Plain string events use the text as the id and fire once.
            clock.advance(20)
            frame = _tick(plugin, root, {"loki_controls": {"live": {"last_event": "stopped msfconsole"}}}, clock)
            self.assertEqual(frame["companion"]["useful"], 3)
            self.assertIn("stopped msfconsole", frame["companion"]["line"])
            clock.advance(20)
            frame = _tick(plugin, root, {"loki_controls": {"live": {"last_event": "stopped msfconsole"}}}, clock)
            self.assertEqual(frame["companion"]["useful"], 3)

    def test_control_event_without_text_uses_the_doing_line(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_per_level=100)
            frame = _tick(plugin, root, {"loki_controls": {"live": {
                "doing": "running msfconsole",
                "last_event": {"id": "evt-9"},
            }}}, clock)
            self.assertEqual(frame["companion"]["voice"], "control")
            self.assertIn("running msfconsole", frame["companion"]["line"])
            self.assertEqual(frame["companion"]["useful"], 1)

    def test_controls_absent_keeps_behaviour_and_announce_can_be_disabled(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td)
            _tick(plugin, root, {"capture_engines": _capture(running=2, cracks=[])}, clock)
            frame = _tick(plugin, root, {"capture_engines": _capture(running=2, cracks=[_crack()])}, clock)
            self.assertEqual(frame["companion"]["useful"], 1)
            self.assertNotIn("loki_controls", frame["companion"])
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, announce_controls=False)
            frame = _tick(plugin, root, {"loki_controls": {"live": {
                "doing": "scanning wlan1",
                "last_event": {"id": "evt-1", "text": "started scan"},
            }}}, clock)
            clock.advance(20)
            frame = _tick(plugin, root, {"loki_controls": {"live": {
                "doing": "scanning wlan1",
                "last_event": {"id": "evt-2", "text": "started scan 2"},
            }}}, clock)
            self.assertEqual(frame["companion"]["useful"], 0)
            self.assertEqual(frame["companion"]["voice"], "doing")


# ---------------------------------------------------------------------------
# FEED / PLAY hand-off


class ActionAndQueueTests(unittest.TestCase):
    def test_hook_feed_and_play_bump_acts_xp_mood_and_speak(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_per_level=100)
            _tick(plugin, root, {}, clock)
            hook = root["companion_action"]
            feed = hook("feed", {"source": "screen", "ok": True})
            self.assertTrue(feed["ok"])
            self.assertEqual(feed["action"], "feed")
            self.assertEqual(feed["xp_gained"], 1)
            self.assertEqual(feed["useful"], 0)
            self.assertTrue(feed["line"])
            self.assertEqual(feed["name"], "Ember")
            frame = _tick(plugin, root, {}, clock)
            c = frame["companion"]
            self.assertTrue(c["speaking"])
            self.assertEqual(c["voice"], "feed")
            self.assertEqual(c["line"], feed["line"])
            self.assertEqual(c["acts"], 2)  # boot + feed
            self.assertEqual(c["xp"], 1)
            self.assertEqual(c["mood_score"], 64)
            clock.advance(20)
            play = hook("play", {"source": "api"})
            self.assertEqual(play["action"], "play")
            self.assertEqual(play["xp_gained"], 2)
            frame = _tick(plugin, root, {}, clock)
            c = frame["companion"]
            self.assertEqual(c["voice"], "play")
            self.assertEqual(c["line"], play["line"])
            self.assertEqual(c["acts"], 3)
            self.assertEqual(c["xp"], 3)
            self.assertEqual(c["mood_score"], 70)
            self.assertEqual(c["mood"], "happy")

    def test_feed_level_up_is_reported(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_per_level=1)
            _tick(plugin, root, {}, clock)
            result = root["companion_action"]("feed", {})
            self.assertTrue(result["level_up"])
            self.assertEqual(result["level"], 2)

    def test_hook_never_raises_on_junk(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td)
            _tick(plugin, root, {}, clock)
            hook = root["companion_action"]
            for action, result in [(None, None), ("", "x"), (5, {}), ("dance", {"source": 9}), ("FEED", None)]:
                out = hook(action, result)
                self.assertTrue(out["ok"])
                self.assertIn(out["action"], ("feed", "play", "interact"))

    def test_companion_actions_queue_drained_in_place(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_per_level=100)
            _tick(plugin, root, {}, clock)
            clock.advance(20)
            queue = [{"action": "feed", "ts": 1.0, "source": "test"}, "play"]
            frame = {"companion_actions": queue}
            plugin.on_tick(frame)
            self.assertEqual(queue, [])  # drained in place, same list object
            self.assertTrue(queue is frame["companion_actions"])
            c = frame["companion"]
            self.assertEqual(c["acts"], 3)  # boot + feed + play
            self.assertEqual(c["xp"], 3)
            self.assertEqual(c["voice"], "play")
            self.assertTrue(c["speaking"])
            # Drained from the persistent root too, and junk entries are skipped.
            root_queue = [{"action": "feed"}, None, 7, {"action": ""}]
            switch = {"companion_actions": root_queue}
            plugin.on_tick(switch)
            self.assertEqual(root_queue, [])
            self.assertEqual(switch["companion"]["acts"], 4)
            self.assertEqual(switch["companion"]["voice"], "feed")
            # The same list on frame and root is only drained once.
            shared_queue = [{"action": "play"}]
            both = {"companion_actions": shared_queue}
            plugin._root = {"companion_actions": shared_queue}
            plugin.on_tick(both)
            self.assertEqual(shared_queue, [])
            self.assertEqual(both["companion"]["acts"], 5)

    @unittest.skipIf(PetActionsPlugin is None, "plugins/pet_actions.py not present")
    def test_real_pet_actions_plugin_handoff(self):
        with tempfile.TemporaryDirectory() as td:
            root = {}
            pet = PetActionsPlugin({"state_path": str(Path(td) / "pet.json"), "persist": False})
            comp = CompanionPlugin({"state_path": str(Path(td) / "companions.json"), "persist": False})
            clock = _Clock()
            comp._clock = clock
            pet.on_start(_FakeLoki(root))
            comp.on_start(_FakeLoki(root))
            # Frame 1
            frame = {}
            pet.on_tick(frame)
            comp.on_tick(frame)
            root.update(frame)
            for stale in [k for k in root if k not in frame]:
                del root[stale]
            self.assertIn("companion_action", root)
            # A FEED enters through pet_actions (as the screen button / API does).
            result = pet.act("feed", source="screen")
            self.assertTrue(result["ok"])
            self.assertEqual(root["pet"]["fed"], 1)
            # Frame 2: companion picked up the hand-off via the hook, not the queue.
            frame = {}
            pet.on_tick(frame)
            comp.on_tick(frame)
            self.assertEqual(frame["companion"]["voice"], "feed")
            self.assertTrue(frame["companion"]["speaking"])
            self.assertEqual(frame["companion"]["acts"], 2)  # boot + feed
            root.update(frame)
            for stale in [k for k in root if k not in frame]:
                del root[stale]
            # No double-send: the fallback queue stayed empty.
            self.assertEqual(root.get("companion_actions") or [], [])
            # pet_actions copied the companion name into shared_state["pet"].
            self.assertEqual(root["pet"].get("companion"), "Ember")


# ---------------------------------------------------------------------------
# Optional A3C brain input


class CompanionBrainTests(unittest.TestCase):
    def test_brain_absent_means_no_brain_key_and_rule_behaviour(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td)
            _tick(plugin, root, {"capture_engines": _capture(cracks=[])}, clock)
            frame = _tick(plugin, root, {"capture_engines": _capture(cracks=[_crack()])}, clock)
            self.assertNotIn("brain", frame["companion"])
            self.assertEqual(frame["companion"]["voice"], "crack")

    def test_brain_present_copies_block_and_quips_top_weight_suggestion(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_per_level=100)
            brain = {
                "actors": [
                    {"id": "scout", "name": "Scout", "weight": 0.3, "probs": [0.3, 0.7],
                     "last_action": "watch", "tries": 2, "wins": 0, "bonus": 0.0,
                     "suggestion": "watch kismet"},
                    {"id": "runner", "name": "Runner", "weight": 0.7, "probs": [0.7, 0.3],
                     "last_action": "scan", "tries": 5, "wins": 3, "bonus": 0.4,
                     "suggestion": "scan wlan1 next"},
                ],
                "value": 1.5, "advantage": 0.4, "updates": 12, "lr": 0.05, "best": 4.2, "updated": 99.0,
            }
            frame = _tick(plugin, root, {"companion_brain": brain}, clock)
            c = frame["companion"]
            self.assertEqual(c["brain"], {"actor": "runner", "updates": 12, "value": 1.5, "best": 4.2})
            self.assertEqual(c["voice"], "brain")
            self.assertIn("scan wlan1 next", c["line"])
            self.assertEqual(c["useful"], 0)  # a suggestion is a quip, not a help event
            self.assertEqual(c["acts"], 2)  # boot + brain quip
            # Same suggestion next tick: no repeat quip, rule-based status returns.
            clock.advance(20)
            frame = _tick(plugin, root, {"companion_brain": brain}, clock)
            self.assertEqual(frame["companion"]["voice"], "idle")
            self.assertEqual(frame["companion"]["acts"], 2)
            # Changed suggestion: one new quip.
            brain2 = json.loads(json.dumps(brain))
            brain2["actors"][1]["suggestion"] = "crack harder"
            brain2["updates"] = 13
            frame = _tick(plugin, root, {"companion_brain": brain2}, clock)
            self.assertEqual(frame["companion"]["voice"], "brain")
            self.assertIn("crack harder", frame["companion"]["line"])
            self.assertEqual(frame["companion"]["brain"]["updates"], 13)
            self.assertEqual(frame["companion"]["acts"], 3)

    def test_rule_event_wins_over_brain_quip_in_the_same_tick(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_per_level=100)
            _tick(plugin, root, {"capture_engines": _capture(cracks=[])}, clock)
            brain = {"actors": [{"id": "runner", "weight": 1.0, "suggestion": "scan wlan1 next"}],
                     "updates": 1, "value": 0.1, "best": 0.5}
            frame = _tick(plugin, root, {
                "capture_engines": _capture(cracks=[_crack()]),
                "companion_brain": brain,
            }, clock)
            c = frame["companion"]
            self.assertEqual(c["voice"], "crack")
            self.assertIn("CafeNet", c["line"])
            self.assertEqual(c["useful"], 1)
            self.assertEqual(c["brain"]["actor"], "runner")
            self.assertEqual(c["brain"]["updates"], 1)
            # The suggestion was consumed for this change; no delayed quip.
            clock.advance(20)
            frame = _tick(plugin, root, {"companion_brain": brain}, clock)
            self.assertNotEqual(frame["companion"]["voice"], "brain")
            self.assertEqual(frame["companion"]["voice"], "status_cracks")

    def test_malformed_brain_never_raises_and_keeps_rule_behaviour(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_per_level=100)
            _tick(plugin, root, {"capture_engines": _capture(cracks=[])}, clock)
            frame = _tick(plugin, root, {
                "capture_engines": _capture(cracks=[_crack()]),
                "companion_brain": {"actors": "garbage", "updates": "x", "value": float("nan"), "best": {"a": 1}},
            }, clock)
            c = frame["companion"]
            self.assertEqual(c["voice"], "crack")
            self.assertEqual(c["brain"], {"actor": "", "updates": 0, "value": None, "best": None})
            json.dumps(c)
            # A block without actors still copies the summary fields.
            frame = _tick(plugin, root, {"companion_brain": {"updates": 3, "value": 0.5, "best": 2.0}}, clock)
            self.assertEqual(frame["companion"]["brain"], {"actor": "", "updates": 3, "value": 0.5, "best": 2.0})
            # Non-dict companion_brain is ignored entirely.
            frame = _tick(plugin, root, {"companion_brain": ["nope"]}, clock)
            self.assertNotIn("brain", frame["companion"])


# ---------------------------------------------------------------------------
# Persistence


class PersistenceTests(unittest.TestCase):
    def test_stop_saves_dirty_state_and_corrupt_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "state" / "companions.json"
            path.parent.mkdir(parents=True)
            path.write_text("{not json", encoding="utf-8")
            plugin = CompanionPlugin({"state_path": str(path), "persist": True})
            clock = _Clock()
            plugin._clock = clock
            root = _start(plugin)
            frame = _tick(plugin, root, {}, clock)  # corrupt file ignored, boots fine
            self.assertEqual(frame["companion"]["id"], "ember")
            plugin.on_stop()
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["version"], 1)
            self.assertIn("ember", saved["profiles"])
            self.assertEqual(saved["profiles"]["ember"]["acts"], 1)
            json.dumps(saved)

    def test_seen_limit_bounds_persisted_lists(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "companions.json"
            plugin = CompanionPlugin({
                "state_path": str(path), "persist": True, "seen_limit": 16, "xp_per_level": 1000,
            })
            clock = _Clock()
            plugin._clock = clock
            root = _start(plugin)
            _tick(plugin, root, {"capture_engines": _capture(cracks=[])}, clock)
            for i in range(20):
                _tick(plugin, root, {"capture_engines": _capture(cracks=[_crack("Net%d" % i, "pw%d" % i)])}, clock)
            self.assertLessEqual(len(plugin._seen_cracks), 16)
            self.assertLessEqual(len(plugin._seen_crack_set), 16)
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertLessEqual(len(saved["seen_cracks"]), 16)
            self.assertEqual(saved["seen_cracks"][-1], "Net19|pw19")
            self.assertNotIn("Net0|pw0", saved["seen_cracks"])
            self.assertEqual(saved["profiles"]["ember"]["useful"], 20)

    def test_persist_false_writes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "companions.json"
            plugin = CompanionPlugin({"state_path": str(path), "persist": False})
            clock = _Clock()
            plugin._clock = clock
            root = _start(plugin)
            _tick(plugin, root, {}, clock)
            root["companion_action"]("feed", {})
            plugin.on_stop()
            self.assertFalse(path.exists())


# ---------------------------------------------------------------------------
# Cross-module / long-run


class IntegrationTests(unittest.TestCase):
    def test_a2c_brain_companion_term_consumes_useful(self):
        if A2CBrainPlugin is None or "companion" not in getattr(A2CBrainPlugin, "REWARD_TERMS", ()):
            self.skipTest("a2c_brain companion reward term not available")
        with tempfile.TemporaryDirectory() as td:
            brain = A2CBrainPlugin({
                "enabled": True, "learning": False, "decision_interval": 0,
                "state_path": str(Path(td) / "a2c.json"),
                "metasploit_auto": {"enabled": False},
                "companion_brain": {"enabled": False},
            })
            comp = CompanionPlugin({"state_path": str(Path(td) / "companions.json"), "persist": False})
            clock = _Clock()
            comp._clock = clock
            root = {}
            loki = _FakeLoki(root)
            brain.on_start(loki)
            comp.on_start(loki)

            def frame_swap(extra=None):
                frame = dict(extra or {})
                comp.on_tick(frame)
                brain.on_tick(frame)
                root.update(frame)
                for stale in [k for k in root if k not in frame]:
                    del root[stale]
                return frame

            frame_swap({"capture_engines": _capture(cracks=[])})  # baseline tick
            out = frame_swap({"capture_engines": _capture(cracks=[_crack()])})
            self.assertEqual(out["companion"]["useful"], 1)
            state = brain.state
            terms = state["reward_breakdown"]["terms"]
            self.assertAlmostEqual(terms.get("companion", 0.0), 0.3, places=4)
            self.assertEqual(state["observation"]["companion_useful"], 1)
            self.assertEqual(state["observation"]["delta_companion_useful"], 1)

    def test_long_journey_keeps_counters_monotonic_and_snapshot_json_safe(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td, xp_per_level=10)
            themes = ["lair", "rick_and_morty", "adventure_land", "cyber", "space", "forest"]
            cracks = []
            engines = {"kismet": _engine("running"), "bettercap": _engine("degraded", standin=True, state="DEGR")}
            queue = []
            last_useful = 0
            last_acts = 0
            for step in range(80):
                clock.advance(2.0)
                frame = {"themes": {"active": themes[step % len(themes)]}}
                if step % 3 == 0:
                    cracks.append(_crack("Net%d" % step, "pw%d" % step))
                if step % 4 == 0:
                    engines["bettercap"] = _engine("running" if step % 8 == 0 else "degraded",
                                                   standin=step % 8 != 0,
                                                   state="RUN" if step % 8 == 0 else "DEGR")
                if step % 5 == 0:
                    queue.append({"id": "handshake:h%d.pcap" % step, "source": "bettercap"})
                frame["capture_engines"] = _capture(running=1, degraded=1, engines=dict(engines),
                                                    cracks=list(cracks), queue=list(queue))
                frame["loki_controls"] = {"live": {
                    "doing": "scanning wlan0" if step % 2 else "idle",
                    "last_event": {"id": "evt-%d" % step, "text": "step %d" % step},
                }}
                if step % 6 == 0:
                    frame["companion_brain"] = {
                        "actors": [{"id": "a%d" % (step % 3), "weight": 0.6, "suggestion": "plan %d" % step}],
                        "updates": step, "value": 0.5, "best": 1.0,
                    }
                if step % 7 == 0:
                    root["companion_action"]("feed", {"source": "loop"})
                plugin.on_tick(frame)
                c = frame["companion"]
                json.dumps(c)
                self.assertGreaterEqual(c["useful"], last_useful)
                self.assertGreaterEqual(c["acts"], last_acts)
                self.assertTrue(c["line"])
                self.assertIn(c["theme"], themes)
                last_useful, last_acts = c["useful"], c["acts"]
            self.assertGreater(last_useful, 0)
            self.assertGreater(last_acts, 0)


# ---------------------------------------------------------------------------
# End-to-end surfaces: stock config table, themes parity, web API passthrough


class StockConfigAndThemesParityTests(unittest.TestCase):
    def test_stock_config_carries_the_companions_table_with_plugin_defaults(self):
        import tomllib

        root = Path(__file__).resolve().parent.parent
        data = tomllib.loads((root / "config.toml").read_text(encoding="utf-8"))
        table = data.get("plugins", {}).get("companions")
        self.assertIsInstance(table, dict)
        self.assertIs(table.get("enabled"), True)
        self.assertEqual(table.get("theme"), "")
        defaults = CompanionPlugin({})
        self.assertEqual(table.get("persist"), defaults.persist)
        self.assertEqual(table.get("state_path"), defaults.state_path)
        self.assertEqual(table.get("xp_per_level"), defaults.xp_per_level)
        self.assertEqual(table.get("line_seconds"), defaults.line_seconds)
        self.assertEqual(table.get("announce_controls"), defaults.announce_controls)
        self.assertEqual(table.get("seen_limit"), defaults.seen_limit)
        for key, value in XP_DEFAULTS.items():
            self.assertEqual(table.get(key), value, key)
        # The stock config instantiates the real plugin with the same values.
        instances = main.instantiate_plugins({"companions": companions_module}, data)
        plugin = instances["companions"]
        self.assertIsInstance(plugin, CompanionPlugin)
        self.assertTrue(plugin.enabled)
        self.assertIsNone(plugin.configured_theme)
        self.assertEqual(plugin.xp_per_level, defaults.xp_per_level)
        self.assertEqual(plugin.line_seconds, defaults.line_seconds)
        self.assertEqual(plugin.seen_limit, defaults.seen_limit)
        for key, value in XP_DEFAULTS.items():
            self.assertEqual(plugin.xp[key], value, key)

    def test_themes_companion_spots_match_the_companions_catalogue(self):
        if themes_module is None:
            self.skipTest("themes module unavailable")
        for theme in themes_module.THEMES:
            spot = themes_module.theme_companion(theme)
            spec = COMPANIONS[theme]
            self.assertIsNotNone(spot, theme)
            self.assertEqual(spot["id"], spec["id"], theme)
            self.assertEqual(spot["name"], spec["name"], theme)
            title = str(spot["title"])
            role = title[4:] if title.lower().startswith("the ") else title
            self.assertEqual(role.lower(), spec["role"].lower(), theme)


class WebApiCompanionPassthroughTests(unittest.TestCase):
    def _blocks(self):
        return {
            "companion": {
                "id": "ember", "name": "Ember", "role": "Hoard Keeper",
                "line": "Ooh, shiny! CafeNet: latte joins the hoard! (2)",
                "voice": "crack", "speaking": True, "theme": "lair",
                "level": 2, "xp": 14, "xp_next": 20, "useful": 3, "acts": 7,
                "color": [255, 170, 72], "profile": {"xp": 14, "level": 2},
                "updated": 1000.0,
            },
            "companions": {
                "id": "ember", "name": "Ember", "role": "Hoard Keeper",
                "line": "Ooh, shiny! CafeNet: latte joins the hoard! (2)",
                "summary": "Ember · Hoard Keeper · L2 · Ooh, shiny! ...",
                "enabled": True,
                "catalog": [{"id": "ember", "name": "Ember", "role": "Hoard Keeper", "theme": "lair"}],
            },
        }

    def _ui(self, shared):
        from web_ui import ConfigWebUI

        ui = ConfigWebUI("config.toml")
        ui.shared_state = shared
        return ui

    def test_status_snapshot_passes_theme_companion_through(self):
        payload = self._ui(self._blocks())._status_snapshot()
        self.assertEqual(payload["theme_companion"]["name"], "Ember")
        self.assertEqual(payload["theme_companion"]["role"], "Hoard Keeper")
        self.assertEqual(payload["theme_companion"]["voice"], "crack")
        self.assertTrue(payload["theme_companion"]["speaking"])
        self.assertEqual(payload["theme_companion"]["color"], [255, 170, 72])
        self.assertEqual(payload["companions"]["summary"].split(" · ")[0], "Ember")
        self.assertEqual(payload["companions"]["catalog"][0]["theme"], "lair")
        json.dumps(payload, allow_nan=False)

    def test_status_snapshot_without_or_with_junk_companion_is_empty(self):
        payload = self._ui({})._status_snapshot()
        self.assertEqual(payload["theme_companion"], {})
        self.assertEqual(payload["companions"], {})
        for junk in ("not a dict", 5, ["x"], None):
            payload = self._ui({"companion": junk, "companions": junk})._status_snapshot()
            self.assertEqual(payload["theme_companion"], {}, junk)
            self.assertEqual(payload["companions"], {}, junk)
        shared = {"companion": {
            "name": "Volt", "role": "Grid Engineer", "bad": {1, 2}, "obj": object(),
            "nan": float("nan"), "inf": float("inf"), "ok": [1, 2.5, "x"],
        }}
        payload = self._ui(shared)._status_snapshot()
        self.assertEqual(payload["theme_companion"]["name"], "Volt")
        self.assertIsNone(payload["theme_companion"]["bad"])
        self.assertIsNone(payload["theme_companion"]["obj"])
        self.assertIsNone(payload["theme_companion"]["nan"])
        self.assertIsNone(payload["theme_companion"]["inf"])
        self.assertEqual(payload["theme_companion"]["ok"], [1, 2.5, "x"])
        json.dumps(payload, allow_nan=False)

    def test_stats_snapshot_has_theme_companion_and_keeps_dragon_companion(self):
        shared = self._blocks()
        shared["loki_animation"] = {
            "stage": "adult", "level": 3, "xp": 100, "xp_next": 150,
            "mood": "happy", "hunger": 10, "water": 20, "interactions": 4,
        }
        stats = self._ui(shared)._stats_snapshot()
        self.assertEqual(stats["theme_companion"]["name"], "Ember")
        self.assertEqual(stats["theme_companion"]["role"], "Hoard Keeper")
        self.assertEqual(stats["companions"]["summary"].split(" · ")[0], "Ember")
        # The legacy "companion" block is still the dragon's stage/level.
        self.assertEqual(stats["companion"]["stage"], "adult")
        self.assertEqual(stats["companion"]["level"], 3)
        self.assertEqual(stats["level"], 3)
        self.assertEqual(stats["mood"], "happy")
        json.dumps(stats, allow_nan=False)

    def test_http_state_and_status_expose_the_passthrough(self):
        from web_ui import ConfigWebUI

        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text("enabled = true\n", encoding="utf-8")
            ui = ConfigWebUI(
                config_path, host="127.0.0.1", port=0, shared_state=self._blocks()
            )
            ui.start()
            self.addCleanup(ui.stop)
            base = "http://127.0.0.1:%d" % ui.port
            for path in ("/api/state", "/api/status"):
                with urlopen(base + path) as response:
                    self.assertEqual(response.status, 200, path)
                    payload = json.loads(response.read().decode("utf-8"))
                self.assertEqual(payload["theme_companion"]["name"], "Ember", path)
                self.assertEqual(payload["theme_companion"]["role"], "Hoard Keeper", path)
                self.assertEqual(payload["companions"]["catalog"][0]["id"], "ember", path)

    def test_real_companion_plugin_tick_feeds_the_status_snapshot(self):
        from web_ui import ConfigWebUI

        with tempfile.TemporaryDirectory() as td:
            plugin, root, clock = _armed(td)
            _tick(plugin, root, {"themes": {"active": "cyber"}}, clock)
            ui = ConfigWebUI("config.toml")
            ui.shared_state = root
            payload = ui._status_snapshot()
            self.assertEqual(payload["theme_companion"]["id"], "volt")
            self.assertEqual(payload["theme_companion"]["name"], "Volt")
            self.assertEqual(payload["theme_companion"]["role"], "Grid Engineer")
            self.assertEqual(payload["theme_companion"]["theme"], "cyber")
            self.assertEqual(payload["theme_companion"]["voice"], "boot")
            self.assertTrue(payload["theme_companion"]["line"])
            self.assertEqual(payload["companions"]["id"], "volt")
            self.assertEqual(len(payload["companions"]["catalog"]), 6)
            json.dumps(payload, allow_nan=False)
            stats = ui._stats_snapshot()
            self.assertEqual(stats["theme_companion"]["name"], "Volt")
            self.assertEqual(stats["companions"]["id"], "volt")


if __name__ == "__main__":
    unittest.main()
