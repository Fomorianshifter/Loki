"""Tests for the pwnagotchi-derived display-password plugin on Loki's screen."""

import importlib.util
import unittest
from pathlib import Path

from PIL import Image

from loki_ui import LokiUI

_PLUGIN_PATH = Path(__file__).resolve().parent.parent / "plugins" / "display-password.py"


def _load_plugin_module():
    spec = importlib.util.spec_from_file_location("loki_display_password_test", _PLUGIN_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeDisplay:
    def __init__(self):
        self.frames = []
        self.fb = object()
        self.available = True

    def draw_frame(self, image):
        self.frames.append(image)
        return True

    def close(self):
        pass


class _FakeLoki:
    def __init__(self, ui):
        self.ui = ui
        self.display = ui.display


class DisplayPasswordPluginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = _load_plugin_module()

    def _make(self, options=None):
        plugin = self.module.Plugin(options or {})
        ui = LokiUI(_FakeDisplay(), width=480, height=320, fps=100)
        return plugin, ui, _FakeLoki(ui)

    def test_plugin_loads_without_pwnagotchi_and_accepts_config(self):
        plugin = self.module.Plugin({"enabled": True})
        self.assertIsInstance(plugin.options, dict)
        self.assertTrue(plugin.options["enabled"])
        self.assertIs(self.module.Plugin, self.module.DisplayPassword)

    def test_on_start_registers_renderer_and_demo_card_renders(self):
        plugin, ui, loki = self._make({"demo": True})
        plugin.on_start(loki)
        try:
            self.assertIn("display-password", ui._renderers)
            self.assertTrue(ui.render(now=1.0, force=True))
            frame = ui.display.frames[-1]
            self.assertEqual(frame.size, (480, 320))
            # The card header band is drawn in green at the top of the screen.
            self.assertEqual(frame.getpixel((2, 2)), (18, 64, 46))
            # The one-line SSID:password text lives in the chip dock, not as
            # a free-floating Text element that could overlap the captions.
            self.assertNotIn("display-password", ui.state["elements"])
            self.assertIn("PW Wu-Tang LAN: NutN2F*Wit", ui.state["chips"]["display-password"])
        finally:
            plugin.on_stop()
        self.assertNotIn("display-password", ui._renderers)
        self.assertNotIn("display-password", ui.state["chips"])

    def test_empty_state_returns_none_so_background_plugin_shows(self):
        plugin, ui, loki = self._make({"demo": False})
        plugin.on_start(loki)
        try:
            self.assertIsNone(plugin.render(480, 320))
            self.assertNotIn("display-password", ui.state["chips"])
            # Dragon-like base renderer stays visible when no password yet.
            ui.register_renderer(
                "base", lambda w, h: Image.new("RGB", (w, h), (0, 0, 0)), priority=10
            )
            self.assertTrue(ui.render(now=1.0, force=True))
            self.assertEqual(ui.display.frames[-1].getpixel((2, 2)), (0, 0, 0))
        finally:
            plugin.on_stop()

    def test_cracks_from_capture_engines_are_shown_on_screen(self):
        plugin, ui, loki = self._make({"demo": False})
        plugin.on_start(loki)
        try:
            shared = {
                "capture_engines": {
                    "cracks": [
                        {
                            "ssid": "CafeNet",
                            "passwd": "latte",
                            "mac": "aabbccddeeff",
                            "source": "wpa-sec.cracked.potfile",
                        }
                    ]
                }
            }
            plugin.on_tick(shared)
            self.assertIsNotNone(plugin._lastpass)
            self.assertEqual(plugin._lastpass["ssid"], "CafeNet")
            self.assertEqual(ui.get("display-password"), "CafeNet: latte")
            self.assertEqual(ui.state["chips"].get("display-password"), "PW CafeNet: latte")
            self.assertTrue(ui.render(now=1.0, force=True))
            frame = ui.display.frames[-1]
            self.assertEqual(frame.getpixel((2, 2)), (18, 64, 46))
            self.assertEqual(plugin.render(480, 320).size, (480, 320))
        finally:
            plugin.on_stop()

    def test_state_snapshot_reports_waiting_then_cracked_entry(self):
        plugin, ui, loki = self._make({"demo": False})
        # Before any crack the tile data says "waiting" instead of vanishing.
        fresh = plugin.state
        self.assertTrue(fresh["enabled"])
        self.assertFalse(fresh["active"])
        self.assertTrue(fresh["waiting"])
        self.assertEqual(fresh["line"], "")
        self.assertEqual(fresh["cracked"], 0)
        plugin.on_start(loki)
        try:
            self.assertTrue(plugin.state["waiting"])
            plugin.on_tick({
                "capture_engines": {
                    "cracks": [
                        {"ssid": "CafeNet", "passwd": "latte", "mac": "aabbccddeeff", "source": "wpa-sec"}
                    ]
                }
            })
            state = plugin.state
            self.assertTrue(state["active"])
            self.assertFalse(state["waiting"])
            self.assertEqual(state["ssid"], "CafeNet")
            self.assertEqual(state["passwd"], "latte")
            self.assertEqual(state["line"], "CafeNet: latte")
            self.assertEqual(state["cracked"], 1)
        finally:
            plugin.on_stop()

    def test_state_snapshot_in_demo_mode_and_tile_integration(self):
        from loki_tiles import collect_tiles

        plugin, ui, loki = self._make({"demo": True})
        plugin.on_start(loki)
        try:
            state = plugin.state
            self.assertTrue(state["active"])
            self.assertTrue(state["demo"])
            self.assertEqual(state["line"], "Wu-Tang LAN: NutN2F*Wit (69)")
            shared = {"display-password": state}
            password_tile = next(
                tile for tile in collect_tiles(shared) if tile["id"] == "display-password"
            )
            self.assertEqual(password_tile["tag"], "RUN")
            self.assertEqual(password_tile["lines"][0], "Wu-Tang LAN: NutN2F*Wit")
        finally:
            plugin.on_stop()

        waiting_plugin = self.module.Plugin({"demo": False})
        waiting_tile = next(
            tile
            for tile in collect_tiles({"display-password": waiting_plugin.state})
            if tile["id"] == "display-password"
        )
        self.assertEqual(waiting_tile["tag"], "OPT")
        self.assertIn("waiting", waiting_tile["text"].lower())

    def test_on_start_without_ui_is_safe(self):
        plugin = self.module.Plugin({"demo": False})
        plugin.on_start(None)
        plugin.on_tick({})
        plugin.on_stop()

    def test_parenthesis_qr_widget_draws_on_shim_canvas(self):
        widget = self.module.WifiQR(
            "CafeNet", "latte", "aa:bb:cc:dd:ee:ff", 69, demo=True
        )
        canvas = Image.new("RGB", (480, 320), (0, 0, 0))
        from PIL import ImageDraw

        widget.draw(canvas, ImageDraw.Draw(canvas))
        # WifiQR stores its rendered card even when DejaVu fonts are missing.
        self.assertIsNotNone(widget.image)


if __name__ == "__main__":
    unittest.main()
