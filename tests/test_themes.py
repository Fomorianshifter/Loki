"""Tests for the screen theme module and its plugin."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import plugins.themes as themes_plugin_module
import themes
from plugins.themes import Plugin as ThemesPluginAlias
from plugins.themes import ThemesPlugin

REPO_ROOT = Path(__file__).resolve().parent.parent


def _luminance(color):
    def channel(value):
        value = value / 255.0
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(v) for v in color)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a, b):
    la, lb = _luminance(a), _luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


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
        for name in themes.THEMES:
            first = themes.render_theme(name, 480, 320, frame=0).tobytes()
            later = themes.render_theme(name, 480, 320, frame=5).tobytes()
            later_still = themes.render_theme(name, 480, 320, frame=8).tobytes()
            self.assertNotEqual(first, later_still, name)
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
        self.assertEqual(themes.theme_label("rick_and_morty"), "Rick and Morty")
        self.assertEqual(themes.theme_label("rick"), "Rick and Morty")

    def test_every_registered_theme_paints_a_complete_frame_with_no_leftovers(self):
        for name in themes.THEMES:
            entry = themes._REGISTRY[name]
            scene = themes._paint_scene(entry, frame=4, seed=2)
            self.assertEqual(scene.size, (480, 320), name)
            self.assertEqual(scene.mode, "RGB", name)
            colors = scene.getcolors(maxcolors=1 << 20)
            self.assertIsNotNone(colors, name)
            self.assertNotIn(themes.UNPAINTED, [color for _, color in colors], name)
            # native 480x320 render is the scene itself, with no resize pass
            self.assertEqual(themes.render_theme(name, 480, 320, frame=4, seed=2).tobytes(),
                             scene.tobytes(), name)

    def test_render_is_byte_stable_for_fixed_seed_and_frame(self):
        for name in themes.THEMES:
            first = themes.render_theme(name, 480, 320, frame=3, seed=11).tobytes()
            # paint other frames first: nothing may leak from one frame to the next
            themes.render_theme(name, 480, 320, frame=19, seed=4)
            again = themes.render_theme(name, 480, 320, frame=3, seed=11).tobytes()
            self.assertEqual(first, again, name)
            self.assertEqual(first, themes.render_theme(name, 480, 320, frame=3, seed=11).tobytes(), name)

    def test_seed_is_deterministic_and_changes_scatter(self):
        for name in themes.THEMES:
            one = themes.render_theme(name, 480, 320, frame=0, seed=1).tobytes()
            two = themes.render_theme(name, 480, 320, frame=0, seed=2).tobytes()
            self.assertNotEqual(one, two, name)
            self.assertEqual(one, themes.render_theme(name, 480, 320, frame=0, seed=1).tobytes(), name)

    def test_default_seed_matches_explicit_zero(self):
        for name in themes.THEMES:
            self.assertEqual(themes.render_theme(name, 480, 320, frame=2).tobytes(),
                             themes.render_theme(name, 480, 320, frame=2, seed=0).tobytes(), name)

    def test_non_native_sizes_scale_the_same_scene(self):
        big = themes.render_theme("cyber", 480, 320, frame=2, seed=5)
        small = themes.render_theme("cyber", 160, 100, frame=2, seed=5)
        self.assertEqual(small.size, (160, 100))
        self.assertEqual(small.mode, "RGB")
        self.assertEqual(small.tobytes(), big.resize((160, 100), themes._RESAMPLE).tobytes())
        self.assertEqual(themes.render_theme("lair", 1, 1).size, (1, 1))

    def test_registry_metadata_and_palettes_are_consistent(self):
        self.assertEqual(themes.THEMES,
                         ("lair", "rick_and_morty", "adventure_land", "cyber", "space", "forest"))
        seen_aliases = set()
        for name in themes.THEMES:
            entry = themes._REGISTRY[name]
            self.assertEqual(entry.name, name)
            self.assertTrue(entry.label.strip())
            self.assertTrue(callable(entry.painter))
            for role in ("sky_top", "sky_bottom", "ground", "accent", "accent_2", "ink", "light"):
                color = getattr(entry.palette, role)
                self.assertEqual(len(color), 3, f"{name}.{role}")
                self.assertTrue(all(0 <= value <= 255 for value in color), f"{name}.{role}")
            self.assertGreaterEqual(_contrast(entry.palette.light, entry.palette.ink), 7.0, name)
            for alias in entry.aliases:
                key = themes._normalize_key(alias)
                self.assertNotIn(key, seen_aliases, alias)
                seen_aliases.add(key)
                self.assertEqual(themes.normalize_theme(alias), name)

    def test_adding_a_theme_is_one_function_and_one_registry_line(self):
        def _paint_probe(c):
            themes._sky(c)
            themes._caption(c, "PROBE")

        try:
            themes._theme(
                "probe_scene",
                label="Probe Scene",
                palette=themes.theme_palette("cyber"),
                aliases=("probe",),
            )(_paint_probe)
            self.assertEqual(themes.normalize_theme("probe"), "probe_scene")
            self.assertEqual(themes.theme_label("probe"), "Probe Scene")
            img = themes.render_theme("probe_scene", 480, 320, frame=0)
            self.assertEqual(img.size, (480, 320))
            colors = img.getcolors(maxcolors=1 << 20)
            self.assertNotIn(themes.UNPAINTED, [color for _, color in colors])
        finally:
            themes._REGISTRY.pop("probe_scene", None)
            for key in [k for k, v in themes._ALIASES.items() if v == "probe_scene"]:
                themes._ALIASES.pop(key, None)

    def test_next_theme_cycles_through_registry(self):
        order = list(themes.THEMES)
        for index, name in enumerate(order):
            self.assertEqual(themes.next_theme(name), order[(index + 1) % len(order)])
        self.assertEqual(themes.next_theme("synthwave"), "space")

    def test_sparkle_paints_both_diamonds_and_stays_inside_them(self):
        from PIL import Image, ImageDraw

        for size in (4, 5, 6, 7):
            image = Image.new("RGB", (40, 40), (0, 0, 0))
            themes._sparkle(ImageDraw.Draw(image), 20, 20, size, (255, 255, 255))
            for tip in ((20, 20 - size), (20, 20 + size), (20 - size, 20), (20 + size, 20)):
                self.assertEqual(image.getpixel(tip), (255, 255, 255), (size, tip))
            self.assertEqual(image.getpixel((20, 20)), (255, 255, 255), size)
            # the diagonal corners of the bounding box stay empty: a 4-point star
            self.assertEqual(image.getpixel((20 + size, 20 + size)), (0, 0, 0), size)
            self.assertEqual(image.getpixel((20 - size, 20 - size)), (0, 0, 0), size)

    def test_unknown_theme_message_lists_every_valid_name(self):
        message = themes.unknown_theme_message("spaceship")
        self.assertIn("Unknown theme: spaceship", message)
        for name in themes.THEMES:
            self.assertIn(name, message)


class ThemeSelectionTests(unittest.TestCase):
    def test_save_and_read_selected_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory:
            state = str(Path(directory) / "theme.txt")
            self.assertIsNone(themes.read_selected(state))
            self.assertEqual(themes.save_selected("Adventure Land", state), "adventure_land")
            self.assertEqual(themes.read_selected(state), "adventure_land")
            self.assertIsNone(themes.save_selected("nope", state))
            self.assertEqual(themes.read_selected(state), "adventure_land")

    def test_cli_list_set_and_show(self):
        with tempfile.TemporaryDirectory() as directory:
            state = str(Path(directory) / "theme.txt")
            self.assertEqual(themes._cli(["--set", "cyber", "--state", state]), 0)
            self.assertEqual(themes.read_selected(state), "cyber")
            self.assertEqual(themes._cli(["rick", "--state", state]), 0)
            self.assertEqual(themes.read_selected(state), "rick_and_morty")
            self.assertEqual(themes._cli(["--set", "nope", "--state", state]), 1)
            self.assertEqual(themes._cli(["--list", "--state", state]), 0)

    def test_cli_round_trips_every_registered_name(self):
        with tempfile.TemporaryDirectory() as directory:
            state = str(Path(directory) / "theme.txt")
            for name in themes.THEMES:
                saved = io.StringIO()
                with contextlib.redirect_stdout(saved):
                    self.assertEqual(themes._cli(["--set", name, "--state", state]), 0, name)
                self.assertIn(name, saved.getvalue())
                self.assertEqual(themes.read_selected(state), name)
                shown = io.StringIO()
                with contextlib.redirect_stdout(shown):
                    self.assertEqual(themes._cli(["--show", "--state", state]), 0, name)
                self.assertEqual(shown.getvalue().strip(), name)

    def test_cli_positional_alias_and_show_default(self):
        with tempfile.TemporaryDirectory() as directory:
            state = str(Path(directory) / "theme.txt")
            shown = io.StringIO()
            with contextlib.redirect_stdout(shown):
                self.assertEqual(themes._cli(["--show", "--state", state]), 0)
            self.assertEqual(shown.getvalue().strip(), themes.DEFAULT_THEME)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(themes._cli(["Adventure Time", "--state", state]), 0)
            self.assertEqual(themes.read_selected(state), "adventure_land")
            self.assertIn("adventure_land", out.getvalue())

    def test_cli_unknown_theme_fails_loudly_with_valid_list(self):
        with tempfile.TemporaryDirectory() as directory:
            state = str(Path(directory) / "theme.txt")
            themes.save_selected("cyber", state)
            err, out = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = themes._cli(["--set", "spaceship", "--state", state])
            self.assertEqual(code, 1)
            self.assertEqual(out.getvalue(), "")
            self.assertIn("Unknown theme: spaceship", err.getvalue())
            for name in themes.THEMES:
                self.assertIn(name, err.getvalue())
            self.assertEqual(themes.read_selected(state), "cyber")
            # the positional shorthand fails the same way
            err2 = io.StringIO()
            with contextlib.redirect_stderr(err2):
                self.assertEqual(themes._cli(["spaceship", "--state", state]), 1)
            self.assertIn("Unknown theme: spaceship", err2.getvalue())

    def test_cli_list_marks_saved_theme_and_shows_labels_and_aliases(self):
        with tempfile.TemporaryDirectory() as directory:
            state = str(Path(directory) / "theme.txt")
            themes.save_selected("forest", state)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(themes._cli(["--list", "--state", state]), 0)
            lines = out.getvalue().splitlines()
            for name in themes.THEMES:
                self.assertTrue(any(line.strip().startswith(name) or f" {name} " in line for line in lines), name)
            saved_line = [line for line in lines if line.startswith("*")][0]
            self.assertIn("forest", saved_line)
            joined = "\n".join(lines)
            self.assertIn("Rick and Morty", joined)
            self.assertIn("aliases: synthwave", joined)

    def test_cli_without_arguments_prints_help_and_returns_2(self):
        with tempfile.TemporaryDirectory() as directory:
            state = str(Path(directory) / "theme.txt")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(themes._cli(["--state", state]), 2)
            self.assertIn("usage:", out.getvalue().lower())

    def test_module_cli_roundtrip_and_rejection_in_subprocess(self):
        with tempfile.TemporaryDirectory() as directory:
            state = str(Path(directory) / "theme.txt")
            env = dict(os.environ)
            env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
            saved = subprocess.run(
                [sys.executable, "-m", "themes", "--set", "space", "--state", state],
                cwd=str(REPO_ROOT), capture_output=True, text=True, env=env,
            )
            self.assertEqual(saved.returncode, 0, saved.stderr)
            shown = subprocess.run(
                [sys.executable, "-m", "themes", "--show", "--state", state],
                cwd=str(REPO_ROOT), capture_output=True, text=True, env=env,
            )
            self.assertEqual(shown.returncode, 0, shown.stderr)
            self.assertEqual(shown.stdout.strip(), "space")
            bad = subprocess.run(
                [sys.executable, "-m", "themes", "--set", "spaceship", "--state", state],
                cwd=str(REPO_ROOT), capture_output=True, text=True, env=env,
            )
            self.assertEqual(bad.returncode, 1)
            self.assertIn("Unknown theme: spaceship", bad.stderr)
            for name in themes.THEMES:
                self.assertIn(name, bad.stderr)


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
            with self.assertLogs("loki.themes", level="WARNING"):
                self.assertIsNone(plugin.switch("nope"))
            self.assertEqual(plugin.active, "adventure_land")

    def test_switch_unknown_sets_error_with_valid_list(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = self._plugin(directory)
            with self.assertLogs("loki.themes", level="WARNING") as logs:
                self.assertIsNone(plugin.switch("spaceship"))
            self.assertEqual(plugin.active, "cyber")
            self.assertIn("Unknown theme: spaceship", plugin.last_error)
            for name in themes.THEMES:
                self.assertIn(name, plugin.last_error)
            self.assertIn("spaceship", logs.output[0])
            self.assertIsNone(plugin.switch(""))
            self.assertIsNone(plugin.switch(None))
            self.assertEqual(plugin.switch("rick"), "rick_and_morty")
            self.assertIsNone(plugin.last_error)

    def test_switch_persist_false_does_not_write_state(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = self._plugin(directory)
            plugin.on_start(_FakeLoki())
            self.assertEqual(plugin.switch("synthwave", persist=False), "cyber")
            self.assertIsNone(themes.read_selected(plugin.state_path))
            self.assertEqual(plugin.switch("space"), "space")
            self.assertEqual(themes.read_selected(plugin.state_path), "space")

    def test_switch_survives_unwritable_state(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = self._plugin(directory)
            plugin.on_start(_FakeLoki())
            with mock.patch.object(themes_plugin_module, "save_selected", side_effect=OSError("disk full")):
                with self.assertLogs("loki.themes", level="WARNING"):
                    self.assertEqual(plugin.switch("forest"), "forest")
            self.assertEqual(plugin.active, "forest")

    def test_config_active_accepts_aliases_and_spacing(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(self._plugin(directory, active="Adventure Time").active, "adventure_land")
            self.assertEqual(self._plugin(directory, active="Rick-And-Morty").active, "rick_and_morty")

    def test_unknown_config_active_warns_with_valid_list_and_uses_default(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertLogs("loki.themes", level="WARNING") as logs:
                plugin = self._plugin(directory, active="spaceship")
            self.assertEqual(plugin.active, themes.DEFAULT_THEME)
            joined = " ".join(logs.output)
            self.assertIn("spaceship", joined)
            for name in themes.THEMES:
                self.assertIn(name, joined)

    def test_state_reports_active_and_available(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = self._plugin(directory)
            state = plugin.state
            self.assertEqual(state["active"], "cyber")
            self.assertEqual(state["label"], "Cyber")
            self.assertEqual(state["default"], themes.DEFAULT_THEME)
            self.assertIn("rick_and_morty", state["available"])
            self.assertEqual(len(state["available"]), len(themes.THEMES))
            self.assertEqual(plugin.available, themes.THEMES)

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

    def test_rotate_is_optional_and_wraps_around_registry(self):
        with tempfile.TemporaryDirectory() as directory:
            still = self._plugin(directory, active="forest")
            clock = types.SimpleNamespace(now=10.0)
            with mock.patch("plugins.themes.time.monotonic", side_effect=lambda: clock.now):
                still.on_start(_FakeLoki())
                clock.now = 10_000.0
                still.on_tick({})
                self.assertEqual(still.active, "forest")
        with tempfile.TemporaryDirectory() as directory:
            plugin = self._plugin(directory, active="forest", rotate=10)
            clock = types.SimpleNamespace(now=50.0)
            with mock.patch("plugins.themes.time.monotonic", side_effect=lambda: clock.now):
                plugin.on_start(_FakeLoki())
                clock.now = 61.0
                plugin.on_tick({})
                self.assertEqual(plugin.active, themes.THEMES[0])

    def test_backdrop_matches_theme_render_for_active_frame_and_seed(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = self._plugin(directory, seed=7)
            loki = _FakeLoki()
            plugin.on_start(loki)
            expected = themes.render_theme("cyber", 480, 320, frame=0, seed=7)
            self.assertEqual(loki.ui.background(480, 320).tobytes(), expected.tobytes())
            plugin.on_tick({})
            expected = themes.render_theme("cyber", 480, 320, frame=1, seed=7)
            self.assertEqual(loki.ui.background(480, 320).tobytes(), expected.tobytes())
            plugin.switch("adventure_land")
            expected = themes.render_theme("adventure_land", 480, 320, frame=1, seed=7)
            self.assertEqual(loki.ui.background(480, 320).tobytes(), expected.tobytes())
            self.assertNotEqual(loki.ui.background(480, 320).tobytes(),
                                themes.render_theme("adventure_land", 480, 320, frame=1, seed=0).tobytes())

    def test_plugin_alias_points_at_the_themes_plugin(self):
        self.assertIs(ThemesPluginAlias, ThemesPlugin)

    def test_missing_ui_is_safe(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = self._plugin(directory)
            loki = types.SimpleNamespace(ui=None)
            plugin.on_start(loki)
            plugin.on_tick({})
            plugin.on_stop()


if __name__ == "__main__":
    unittest.main()
