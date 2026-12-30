"""Tests for the screen theme module and its plugin."""

import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import themes
from plugins.themes import ThemesPlugin


class _FakeUI:
    def __init__(self):
        self.background = "unset"
        self.chips = {}

    def set_background(self, fn):
        self.background = fn

    def set_chip(self, name, text, color=None):
        if str(text).strip():
            self.chips[name] = text
        else:
            self.chips.pop(name, None)

    def remove_chip(self, name):
        self.chips.pop(name, None)


class _FakeLoki:
    def __init__(self):
        self.ui = _FakeUI()


class ThemeRenderTests(unittest.TestCase):
    def test_every_theme_renders_rgb_at_requested_size(self):
        for name in themes.THEMES:
            img = themes.render_theme(name, 160, 100, frame=3)
            self.assertEqual(img.size, (160, 100))
            self.assertEqual(img.mode, "RGB")

    def test_animated_themes_change_between_frames(self):
        for name in ("rick_and_morty", "adventure_land", "cyber", "forest"):
            first = themes.render_theme(name, 160, 100, frame=0).tobytes()
            later = themes.render_theme(name, 160, 100, frame=5).tobytes()
            self.assertNotEqual(first, later, name)

    def test_resolves_aliases_and_falls_back_to_lair(self):
        self.assertEqual(themes.resolve_theme("rick"), "rick_and_morty")
        self.assertEqual(themes.resolve_theme("Rick-And-Morty"), "rick_and_morty")
        self.assertEqual(themes.resolve_theme("adventure time"), "adventure_land")
        self.assertEqual(themes.resolve_theme("synthwave"), "cyber")
        self.assertEqual(themes.resolve_theme("not-a-theme"), "lair")
        self.assertIsNone(themes.normalize_theme("not-a-theme"))
        self.assertEqual(themes.render_theme("not-a-theme", 32, 32).getpixel((0, 0)),
                         themes.render_theme("lair", 32, 32).getpixel((0, 0)))

    def test_label_is_title_cased(self):
        self.assertEqual(themes.theme_label("adventure_land"), "Adventure Land")


class ThemeSelectionTests(unittest.TestCase):
    def test_save_and_read_selected_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory:
            state = str(Path(directory) / "theme.txt")
            self.assertIsNone(themes.read_selected(state))
            self.assertEqual(themes.save_selected("Adventure Land", state), "adventure_land")
            self.assertEqual(themes.read_selected(state), "adventure_land")
            self.assertIsNone(themes.save_selected("nope", state))

    def test_cli_list_set_and_show(self):
        with tempfile.TemporaryDirectory() as directory:
            state = str(Path(directory) / "theme.txt")
            self.assertEqual(themes._cli(["--set", "cyber", "--state", state]), 0)
            self.assertEqual(themes.read_selected(state), "cyber")
            self.assertEqual(themes._cli(["rick", "--state", state]), 0)
            self.assertEqual(themes.read_selected(state), "rick_and_morty")
            self.assertEqual(themes._cli(["--set", "nope", "--state", state]), 1)
            self.assertEqual(themes._cli(["--list", "--state", state]), 0)


class ThemesPluginTests(unittest.TestCase):
    def _plugin(self, directory, **cfg):
        return ThemesPlugin({"active": "cyber", "state_path": str(Path(directory) / "theme.txt"), **cfg})

    def test_start_registers_backdrop_and_stop_clears_it(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = self._plugin(directory)
            loki = _FakeLoki()
            plugin.on_start(loki)
            self.assertTrue(callable(loki.ui.background))
            frame = loki.ui.background(64, 48)
            self.assertEqual(frame.size, (64, 48))
            self.assertEqual(loki.ui.chips.get("themes"), "THEME cyber")
            plugin.on_stop()
            self.assertIsNone(loki.ui.background)
            self.assertNotIn("themes", loki.ui.chips)

    def test_chip_follows_live_switch(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = self._plugin(directory)
            loki = _FakeLoki()
            plugin.on_start(loki)
            plugin.switch("space")
            self.assertEqual(loki.ui.chips.get("themes"), "THEME space")

    def test_saved_selection_overrides_config_active(self):
        with tempfile.TemporaryDirectory() as directory:
            themes.save_selected("space", str(Path(directory) / "theme.txt"))
            plugin = self._plugin(directory, active="cyber")
            plugin.on_start(_FakeLoki())
            self.assertEqual(plugin.active, "space")

    def test_switch_changes_theme_live_and_persists(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = self._plugin(directory)
            plugin.on_start(_FakeLoki())
            self.assertEqual(plugin.switch("adventure land"), "adventure_land")
            self.assertEqual(plugin.active, "adventure_land")
            self.assertEqual(themes.read_selected(plugin.state_path), "adventure_land")
            self.assertIsNone(plugin.switch("nope"))
            self.assertEqual(plugin.active, "adventure_land")

    def test_state_reports_active_and_available(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = self._plugin(directory)
            state = plugin.state
            self.assertEqual(state["active"], "cyber")
            self.assertIn("rick_and_morty", state["available"])
            self.assertEqual(len(state["available"]), len(themes.THEMES))

    def test_rotate_advances_after_interval(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = self._plugin(directory, rotate=10)
            clock = types.SimpleNamespace(now=100.0)
            with mock.patch("plugins.themes.time.monotonic", side_effect=lambda: clock.now):
                plugin.on_start(_FakeLoki())
                start = plugin.active
                clock.now = 105.0
                plugin.on_tick({})
                self.assertEqual(plugin.active, start)
                clock.now = 111.0
                plugin.on_tick({})
                self.assertNotEqual(plugin.active, start)

    def test_missing_ui_is_safe(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = self._plugin(directory)
            loki = types.SimpleNamespace(ui=None)
            plugin.on_start(loki)
            plugin.on_tick({})
            plugin.on_stop()


if __name__ == "__main__":
    unittest.main()
