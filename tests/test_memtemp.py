"""Tests for plugins/memtemp.py: CPU temp/load + RAM readout and host IP."""

import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_PLUGIN_PATH = Path(__file__).resolve().parent.parent / "plugins" / "memtemp.py"


def _load_plugin_module():
    spec = importlib.util.spec_from_file_location("loki_memtemp_test", _PLUGIN_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeUI:
    def __init__(self):
        self.chips = {}

    def set_chip(self, name, text, color=None):
        self.chips[name] = text

    def remove_chip(self, name):
        self.chips.pop(name, None)


class _FakeLoki:
    def __init__(self, ui, config=None):
        self.ui = ui
        self.config = config or {}


_MEM = {"total_mb": 460, "used_mb": 190, "available_mb": 270, "ram_pct": 41.3}
_HOST = {"hostname": "loki-rpi", "ip": "10.0.0.42", "iface": "wlan1", "ips": {"wlan1": "10.0.0.42"}}


class MemTempHelperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_plugin_module()

    def test_thermal_reading_parses_millidegrees_plain_degrees_and_skips_junk(self):
        with tempfile.TemporaryDirectory() as td:
            milli = Path(td) / "temp_milli"
            milli.write_text("47200\n", encoding="ascii")
            plain = Path(td) / "temp_plain"
            plain.write_text("47.2\n", encoding="ascii")
            junk = Path(td) / "temp_junk"
            junk.write_text("not-a-number\n", encoding="ascii")
            missing = Path(td) / "nope"
            self.assertEqual(self.mod.read_cpu_temp_c([str(milli)]), 47.2)
            self.assertEqual(self.mod.read_cpu_temp_c([str(plain)]), 47.2)
            self.assertEqual(self.mod.read_cpu_temp_c([str(missing), str(junk)]), None)
            self.assertIsNone(self.mod.read_cpu_temp_c([str(missing)]))

    def test_read_meminfo_parses_proc_format_with_available_and_swap(self):
        text = (
            "MemTotal:        471040 kB\n"
            "MemFree:          50000 kB\n"
            "MemAvailable:    280000 kB\n"
            "SwapTotal:       102400 kB\n"
            "SwapFree:         51200 kB\n"
        )
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "meminfo"
            path.write_text(text, encoding="ascii")
            mem = self.mod.read_meminfo(str(path))
        self.assertEqual(mem["total_mb"], 460)
        self.assertEqual(mem["used_mb"], 187)
        self.assertEqual(mem["available_mb"], 273)
        self.assertEqual(mem["ram_pct"], 40.6)
        self.assertEqual(mem["swap_total_mb"], 100)
        self.assertEqual(mem["swap_used_mb"], 50)
        self.assertEqual(mem["swap_pct"], 50.0)

    def test_read_meminfo_uses_memfree_buffers_cached_without_memavailable(self):
        text = (
            "MemTotal:       1024000 kB\n"
            "MemFree:         512000 kB\n"
            "Buffers:          50000 kB\n"
            "Cached:          200000 kB\n"
        )
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "meminfo"
            path.write_text(text, encoding="ascii")
            mem = self.mod.read_meminfo(str(path))
        self.assertEqual(mem["total_mb"], 1000)
        self.assertEqual(mem["available_mb"], 744)  # 762000 kB / 1024 = 744.1
        self.assertEqual(mem["used_mb"], 256)
        self.assertEqual(mem["ram_pct"], 25.6)

    def test_read_meminfo_missing_file_is_empty_dict_not_windows_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(self.mod.read_meminfo(str(Path(td) / "nope")), {})

    def test_scale_and_temperature_formatting(self):
        self.assertEqual(self.mod.normalize_scale("Fahrenheit"), "fahrenheit")
        self.assertEqual(self.mod.normalize_scale("C"), "celsius")
        self.assertEqual(self.mod.normalize_scale("junk"), "celsius")
        self.assertEqual(self.mod.normalize_scale("junk", default="fahrenheit"), "fahrenheit")
        self.assertEqual(self.mod.format_temp(47.2, "celsius"), "47.2C")
        self.assertEqual(self.mod.format_temp(47.2, "fahrenheit"), "117F")
        self.assertEqual(self.mod.format_temp(None, "celsius"), "--")

    def test_cpu_load_percent_uses_load_over_cpu_count(self):
        self.assertEqual(self.mod.cpu_load_percent((0.5, 0.4, 0.3), cpus=4), 12.5)
        self.assertIsNone(self.mod.cpu_load_percent((0.5,), cpus=0))

    def test_build_snapshot_lines_chip_and_fields(self):
        snap = self.mod.build_snapshot(
            {}, scale="celsius", temp_c=47.2, load_pct=12.3, mem=_MEM, host=_HOST
        )
        self.assertTrue(snap["enabled"])
        self.assertEqual(snap["temp_line"], "CPU 47.2C 12%")
        self.assertEqual(snap["ram_line"], "RAM 41% 190 / 460 MB")
        self.assertEqual(snap["line"], "CPU 47.2C 12% · RAM 41% 190 / 460 MB")
        self.assertEqual(snap["chip"], "CPU 47.2C 12% · RAM 41%")
        self.assertEqual(snap["cpu_temp"], 47.2)
        self.assertEqual(snap["cpu_temp_f"], 117.0)
        self.assertEqual(snap["ip"], "10.0.0.42")
        self.assertEqual(snap["hostname"], "loki-rpi")
        self.assertEqual(snap["ips"], {"wlan1": "10.0.0.42"})

        hot = self.mod.build_snapshot({}, scale="fahrenheit", temp_c=47.2, load_pct=None, mem={}, host={})
        self.assertEqual(hot["temp_line"], "CPU 117F")
        self.assertEqual(hot["ram_line"], "RAM --")
        self.assertEqual(hot["chip"], "CPU 117F")

        cold = self.mod.build_snapshot({}, scale="celsius", temp_c=None, load_pct=None, mem={}, host={})
        self.assertEqual(cold["temp_line"], "CPU --")
        self.assertEqual(cold["chip"], "")


class MemTempPluginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_plugin_module()

    def _plug(self, config=None):
        return self.mod.Plugin(config or {})

    def test_plugin_is_memtemp_and_defaults_to_celsius(self):
        plugin = self._plug()
        self.assertIsInstance(plugin, self.mod.MemTemp)
        self.assertEqual(self.mod.Plugin, self.mod.MemTemp)
        self.assertEqual(plugin.scale, "celsius")
        self.assertTrue(plugin.show_chip)
        self.assertTrue(plugin.show_ip)
        self.assertTrue(plugin.state["enabled"])

    def test_stock_config_with_legacy_main_table_still_instantiates_and_runs_memtemp(self):
        import main

        config = {
            "plugins": {},
            "main": {"plugins": {"memtemp": {"enabled": False, "scale": "fahrenheit", "orientation": "vertical"}}},
        }
        instances = main.instantiate_plugins({"memtemp": self.mod}, config)
        self.assertIn("memtemp", instances)
        plugin = instances["memtemp"]
        ui = _FakeUI()
        with mock.patch.object(self.mod, "read_cpu_temp_c", return_value=47.2), \
                mock.patch.object(self.mod, "read_meminfo", return_value=_MEM), \
                mock.patch.object(self.mod, "cpu_load_percent", return_value=12.3), \
                mock.patch.object(self.mod, "collect_host_info", return_value=_HOST):
            plugin.on_start(_FakeLoki(ui, config))
        self.assertEqual(plugin.scale, "fahrenheit")
        self.assertIn("CPU 117F 12%", plugin.state["temp_line"])

        # [plugins.memtemp] enabled = false is the real kill switch.
        off = main.instantiate_plugins({"memtemp": self.mod}, {"plugins": {"memtemp": {"enabled": False}}})
        self.assertNotIn("memtemp", off)

    def test_on_tick_publishes_memtemp_and_system_ip_with_chips(self):
        plugin = self._plug()
        ui = _FakeUI()
        with mock.patch.object(self.mod, "read_cpu_temp_c", return_value=47.2), \
                mock.patch.object(self.mod, "read_meminfo", return_value=_MEM), \
                mock.patch.object(self.mod, "cpu_load_percent", return_value=12.3), \
                mock.patch.object(self.mod, "collect_host_info", return_value=_HOST):
            plugin.on_start(_FakeLoki(ui))
            self.assertEqual(ui.chips.get("memtemp"), "CPU 47.2C 12% · RAM 41%")
            self.assertEqual(ui.chips.get("ip"), "IP 10.0.0.42")
            shared = {"system": {"cpu_temp": None, "cpu_load": None, "ram": None, "ram_pct": None}}
            plugin.on_tick(shared)
            plugin.on_tick(shared)  # idempotent, no duplicate chips/keys
        snap = shared["memtemp"]
        self.assertEqual(snap["cpu_temp"], 47.2)
        self.assertEqual(snap["ram_pct"], 41.3)
        self.assertEqual(snap["line"], "CPU 47.2C 12% · RAM 41% 190 / 460 MB")
        self.assertEqual(shared["system"]["ip"], "10.0.0.42")
        self.assertEqual(shared["system"]["ips"], {"wlan1": "10.0.0.42"})
        self.assertEqual(shared["system"]["hostname"], "loki-rpi")
        self.assertEqual(shared["system"]["cpu_temp"], 47.2)
        self.assertEqual(shared["system"]["ram_pct"], 41.3)
        self.assertEqual(plugin.state, snap)
        plugin.on_stop()
        self.assertEqual(ui.chips, {})

    def test_plugin_survives_missing_linux_files_and_no_ui(self):
        plugin = self._plug({"chip": False, "ip": False})
        empty_host = {"hostname": "box", "ip": "", "iface": "", "ips": {}}
        with mock.patch.object(self.mod, "read_cpu_temp_c", return_value=None), \
                mock.patch.object(self.mod, "read_meminfo", return_value={}), \
                mock.patch.object(self.mod, "cpu_load_percent", return_value=None), \
                mock.patch.object(self.mod, "collect_host_info", return_value=empty_host):
            plugin.on_start(None)
            plugin.on_tick(None)
            shared = {}
            plugin.on_tick(shared)
            plugin.on_stop()
        self.assertIsNone(plugin.state["cpu_temp"])
        self.assertEqual(plugin.state["temp_line"], "CPU --")
        self.assertEqual(shared["memtemp"]["ram_line"], "RAM --")
        self.assertEqual(shared["system"]["hostname"], "box")
        self.assertNotIn("ip", shared["system"])

    def test_on_start_never_raises_when_readers_explode(self):
        plugin = self._plug()
        ui = _FakeUI()
        with mock.patch.object(self.mod, "read_cpu_temp_c", side_effect=RuntimeError("boom")), \
                mock.patch.object(self.mod, "read_meminfo", side_effect=RuntimeError("boom")), \
                mock.patch.object(self.mod, "cpu_load_percent", side_effect=RuntimeError("boom")), \
                mock.patch.object(self.mod, "collect_host_info", side_effect=RuntimeError("boom")):
            plugin.on_start(_FakeLoki(ui))
            shared = {}
            plugin.on_tick(shared)
            plugin.on_stop()
        self.assertTrue(shared["memtemp"]["enabled"])
        self.assertEqual(shared["memtemp"]["temp_line"], "CPU --")

    def test_chip_text_tracks_scale_change_and_can_be_disabled(self):
        plugin = self._plug({"chip": True, "ip": False})
        ui = _FakeUI()
        with mock.patch.object(self.mod, "read_cpu_temp_c", return_value=47.2), \
                mock.patch.object(self.mod, "read_meminfo", return_value=_MEM), \
                mock.patch.object(self.mod, "cpu_load_percent", return_value=12.3), \
                mock.patch.object(self.mod, "collect_host_info", return_value=_HOST):
            plugin.on_start(_FakeLoki(ui))
            self.assertEqual(ui.chips, {"memtemp": "CPU 47.2C 12% · RAM 41%"})
            plugin.on_stop()

        off = self._plug({"chip": False, "ip": False})
        ui2 = _FakeUI()
        with mock.patch.object(self.mod, "read_cpu_temp_c", return_value=47.2), \
                mock.patch.object(self.mod, "read_meminfo", return_value=_MEM), \
                mock.patch.object(self.mod, "cpu_load_percent", return_value=12.3), \
                mock.patch.object(self.mod, "collect_host_info", return_value=_HOST):
            off.on_start(_FakeLoki(ui2))
        self.assertEqual(ui2.chips, {})


if __name__ == "__main__":
    unittest.main()
