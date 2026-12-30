"""Tests for the capture engine registry, supervisor and plugin wrapper."""

import json
import tempfile
import unittest
from pathlib import Path

from plugins.capture_engines import (
    ENGINES,
    CaptureEngineSupervisor,
    CaptureEnginesPlugin,
    EngineSpec,
    parse_potfile_line,
    parse_potfiles,
    resolve_paths,
)

SPECS = {spec.name: spec for spec in ENGINES}


class _FakeProc:
    next_pid = 1000

    def __init__(self, cmd, **kwargs):
        self.cmd = list(cmd)
        self.kwargs = kwargs
        _FakeProc.next_pid += 1
        self.pid = _FakeProc.next_pid
        self.returncode = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9


class _ProcRecorder:
    def __init__(self):
        self.procs = []

    def __call__(self, cmd, **kwargs):
        proc = _FakeProc(cmd, **kwargs)
        self.procs.append(proc)
        return proc


def _which_factory(installed):
    def which(name):
        return "/usr/bin/" + name if name in installed else None

    return which


class _Clock:
    def __init__(self, now=100.0):
        self.now = now

    def __call__(self):
        return self.now


class EngineRegistryTests(unittest.TestCase):
    def test_registry_contains_every_capture_engine(self):
        expected = {
            "bettercap", "hcxdumptool", "kismet", "wifite", "airgeddon",
            "marauder", "gps", "hcxtools", "hashcat",
            "wpa_sec", "onlinehashcrack", "webgpsmap", "wigle",
        }
        self.assertTrue(expected.issubset({spec.name for spec in ENGINES}))

    def test_builders_produce_expected_commands(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = {"iface": "wlan7", "run_dir": td, "wordlist": "/wl.txt"}
            paths = resolve_paths(cfg)
            (paths["handshakes"]).mkdir(parents=True, exist_ok=True)
            (paths["pcapng"]).write_bytes(b"")
            (paths["pmkid"]).write_bytes(b"")

            env = {"binary": "bin", "iface": "wlan7", "wordlist": "/wl.txt",
                   "paths": paths, "run_dir": td, "config": cfg, "uploaded": set()}

            bettercap = SPECS["bettercap"].build(cfg, env)
            self.assertEqual(bettercap[:3], ["bin", "-iface", "wlan7"])
            self.assertIn("wifi.recon on", bettercap[-1])

            hcxdump = SPECS["hcxdumptool"].build(cfg, env)
            self.assertIn("-i", hcxdump)
            self.assertIn(str(paths["pcapng"]), hcxdump)

            kismet = SPECS["kismet"].build(cfg, env)
            self.assertIn("wlan7:name=loki", kismet)

            hcxtools = SPECS["hcxtools"].build(cfg, env)
            self.assertEqual(hcxtools[0], "bin")
            self.assertIn(str(paths["pmkid"]), hcxtools)

            hashcat = SPECS["hashcat"].build(cfg, env)
            self.assertEqual(hashcat[1:3], ["-m", "22000"])
            self.assertIn("/wl.txt", hashcat)
            self.assertIn(str(paths["hashcat_potfile"]), hashcat)

            paths["pcapng"].unlink()
            paths["pmkid"].unlink()
            self.assertIsNone(SPECS["hcxtools"].build(cfg, env))
            self.assertIsNone(SPECS["hashcat"].build(cfg, env))

    def test_parse_potfile_line_handles_22000_and_colon_formats(self):
        wpa = "WPA*02*deadbeef*aa:bb:cc:dd:ee:ff*11:22:33:44:55:66*436f666665*68656c6c6f*M"
        parsed = parse_potfile_line(wpa, source="hashcat.potfile")
        self.assertEqual(parsed["ssid"], "Coffe")
        self.assertEqual(parsed["mac"], "aa:bb:cc:dd:ee:ff")
        self.assertEqual(parsed["passwd"], "hello")
        self.assertEqual(parsed["source"], "hashcat.potfile")

        colon = parse_potfile_line("aabbccddeeff:112233445566:MyNet:hunter2", source="wpa-sec.cracked.potfile")
        self.assertEqual(colon["ssid"], "MyNet")
        self.assertEqual(colon["passwd"], "hunter2")
        self.assertEqual(colon["mac"], "aabbccddeeff")
        self.assertIsNone(parse_potfile_line(""))
        self.assertIsNone(parse_potfile_line("justtext"))

    def test_parse_potfiles_returns_newest_deduplicated_entries(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = {"run_dir": td}
            paths = resolve_paths(cfg)
            paths["handshakes"].mkdir(parents=True, exist_ok=True)
            (paths["handshakes"] / "wpa-sec.cracked.potfile").write_text(
                "aa:bb:cc:dd:ee:ff:11:22:33:44:55:66:OldNet:oldpass\n",
                encoding="utf-8",
            )
            (paths["handshakes"] / "hashcat.potfile").write_text(
                "WPA*02*x*aa:bb:cc:dd:ee:ff*11:22:33:44:55:66*4e65774e6574*6e657770617373*x\n",
                encoding="utf-8",
            )
            cracks = parse_potfiles(paths, limit=5)
            self.assertEqual({c["ssid"] for c in cracks}, {"OldNet", "NewNet"})
            self.assertEqual(parse_potfiles(paths, limit=1)[0]["ssid"], "NewNet")


class SupervisorTests(unittest.TestCase):
    def _supervisor(self, td, installed, procs=None, clock=None, config=None):
        cfg = {"run_dir": td, "iface": "wlan1", "restart_backoff": 5, "max_restarts": 2}
        if config:
            cfg.update(config)
        return CaptureEngineSupervisor(
            cfg,
            proc_factory=procs or _ProcRecorder(),
            which=_which_factory(installed),
            clock=clock or _Clock(),
        )

    def test_start_launches_installed_engines_and_degrades_the_rest(self):
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            clock = _Clock(100.0)
            sup = self._supervisor(
                td, {"bettercap", "hcxdumptool", "kismet", "gpspipe"}, procs, clock
            )
            sup.start()

            state = sup.state
            self.assertEqual(state["engines"]["bettercap"]["status"], "running")
            self.assertEqual(state["engines"]["hcxdumptool"]["status"], "running")
            self.assertEqual(state["engines"]["kismet"]["status"], "running")
            self.assertEqual(state["engines"]["gps"]["status"], "running")
            self.assertEqual(state["engines"]["airgeddon"]["status"], "degraded")
            self.assertEqual(
                state["engines"]["airgeddon"]["install"],
                "git clone https://github.com/v1s1t0r1sh3r4/airgeddon".replace("1sh3r4", "1sh3r3"),
            )
            self.assertEqual(len(procs.procs), 4)
            # Every helper stays scheduled and runs on the next tick.
            self.assertEqual(state["engines"]["webgpsmap"]["status"], "idle")
            sup.tick(100.0)
            state = sup.state
            self.assertEqual(state["engines"]["webgpsmap"]["status"], "ok")
            self.assertEqual(state["engines"]["wpa_sec"]["status"], "ok")
            self.assertEqual(state["engines"]["wpa_sec"]["kind"], "cloud-optional")
            self.assertEqual(state["summary"]["missing"], 0)
            self.assertEqual(state["summary"]["unconfigured"], 0)
            json.dumps(state)  # must be JSON serialisable for shared_state/web UI
            sup.stop()

    def test_periodic_engine_waits_for_input_and_reruns_after_exit(self):
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            clock = _Clock(100.0)
            sup = CaptureEngineSupervisor(
                {"run_dir": td, "auto_start": True},
                specs=[SPECS["hashcat"]],
                proc_factory=procs,
                which=_which_factory({"hashcat"}),
                clock=clock,
            )
            sup.start()
            self.assertEqual(sup.state["engines"]["hashcat"]["status"], "waiting")
            self.assertEqual(procs.procs, [])

            paths = resolve_paths({"run_dir": td})
            paths["handshakes"].mkdir(parents=True, exist_ok=True)
            paths["pmkid"].write_bytes(b"x")
            sup.tick(200.0)  # retry window elapsed
            self.assertEqual(sup.state["engines"]["hashcat"]["status"], "running")
            self.assertEqual(len(procs.procs), 1)

            procs.procs[-1].returncode = 0
            sup.tick(201.0)
            hashcat = sup.state["engines"]["hashcat"]
            self.assertEqual(hashcat["status"], "idle")
            self.assertEqual(hashcat["runs"], 1)
            self.assertEqual(hashcat["next_run"], 201.0 + 300.0)
            sup.tick(600.0)
            self.assertEqual(sup.state["engines"]["hashcat"]["runs"], 2)
            sup.stop()

    def test_daemon_restarts_with_linear_backoff_and_stops(self):
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            clock = _Clock(100.0)
            sup = CaptureEngineSupervisor(
                {"run_dir": td, "restart_backoff": 5, "max_restarts": 2},
                specs=[SPECS["bettercap"]],
                proc_factory=procs,
                which=_which_factory({"bettercap"}),
                clock=clock,
            )
            sup.start()
            self.assertEqual(len(procs.procs), 1)
            procs.procs[-1].returncode = 1

            sup.tick(110.0)
            engine = sup.state["engines"]["bettercap"]
            self.assertEqual(engine["status"], "restarting")
            self.assertEqual(engine["restarts"], 1)
            self.assertEqual(engine["next_run"], 115.0)

            sup.tick(114.0)
            self.assertEqual(len(procs.procs), 1)
            sup.tick(115.0)
            self.assertEqual(len(procs.procs), 2)
            self.assertEqual(sup.state["engines"]["bettercap"]["status"], "running")

            procs.procs[-1].returncode = 1
            sup.tick(120.0)  # second restart, delay 10
            self.assertEqual(sup.state["engines"]["bettercap"]["next_run"], 130.0)
            sup.tick(130.0)
            self.assertEqual(len(procs.procs), 3)

            procs.procs[-1].returncode = 137
            sup.tick(140.0)  # restart budget of 2 used up -> Python stand-in takes over
            engine = sup.state["engines"]["bettercap"]
            self.assertEqual(engine["status"], "degraded")
            self.assertEqual(engine["last_error"], "exit code 137")
            self.assertIsNotNone(engine["next_run"])

            sup.start()  # relaunch after the budget reset, then stop must kill it
            self.assertEqual(len(procs.procs), 4)
            sup.stop()
            self.assertTrue(procs.procs[-1].terminated)

    def test_disabled_engine_and_disabled_supervisor_stay_off(self):
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            sup = self._supervisor(
                td,
                {"bettercap", "kismet"},
                procs,
                config={"engines": {"bettercap": {"enabled": False}}},
            )
            sup.start()
            state = sup.state
            self.assertEqual(state["engines"]["bettercap"]["status"], "disabled")
            self.assertEqual(state["engines"]["kismet"]["status"], "running")
            self.assertEqual(len(procs.procs), 1)
            sup.stop()

            procs2 = _ProcRecorder()
            sup2 = self._supervisor(
                td, {"bettercap"}, procs2, config={"enabled": False}
            )
            sup2.start()
            self.assertEqual(sup2.state["engines"]["bettercap"]["status"], "disabled")
            self.assertEqual(procs2.procs, [])

    def test_auto_start_false_leaves_engine_idle(self):
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            sup = self._supervisor(
                td,
                {"bettercap"},
                procs,
                config={"engines": {"bettercap": {"auto_start": False}}},
            )
            sup.start()
            sup.tick(9999.0)
            self.assertEqual(sup.state["engines"]["bettercap"]["status"], "idle")
            self.assertEqual(procs.procs, [])

    def test_explicit_bin_overrides_which(self):
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            sup = self._supervisor(
                td,
                set(),
                procs,
                config={"engines": {"bettercap": {"bin": "/opt/custom/bettercap"}}},
            )
            sup.start()
            engine = sup.state["engines"]["bettercap"]
            self.assertEqual(engine["status"], "running")
            self.assertEqual(engine["command"][0], "/opt/custom/bettercap")
            sup.stop()


class HelperEngineTests(unittest.TestCase):
    def test_webgpsmap_writes_map_and_crack_index(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = {"run_dir": td}
            paths = resolve_paths(cfg)
            paths["handshakes"].mkdir(parents=True, exist_ok=True)
            (paths["handshakes"] / "demo.pcapng").write_bytes(b"")
            (paths["handshakes"] / "wpa-sec.cracked.potfile").write_text(
                "aa:bb:cc:dd:ee:ff:11:22:33:44:55:66:CafeNet:latte\n", encoding="utf-8"
            )
            paths["gps_track"].write_text(
                json.dumps({"class": "TPV", "lat": 37.7749, "lon": -122.4194}) + "\n",
                encoding="utf-8",
            )

            sup = CaptureEngineSupervisor(
                cfg,
                specs=[SPECS["webgpsmap"]],
                proc_factory=_ProcRecorder(),
                which=_which_factory(set()),
                clock=_Clock(50.0),
            )
            sup.start()
            sup.tick(50.0)

            index = paths["map_dir"] / "index.html"
            self.assertTrue(index.exists())
            payload = json.loads((paths["map_dir"] / "captures.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["location"], {"lat": 37.7749, "lon": -122.4194})
            self.assertEqual(payload["captures"], ["demo.pcapng"])
            self.assertEqual(payload["cracks"][0]["ssid"], "CafeNet")
            self.assertIn("CafeNet", index.read_text(encoding="utf-8"))
            self.assertEqual(sup.state["engines"]["webgpsmap"]["status"], "ok")
            self.assertIn("1 cracks", sup.state["engines"]["webgpsmap"]["last_result"])

    def test_wigle_exports_csv_without_credentials(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = {"run_dir": td}
            paths = resolve_paths(cfg)
            paths["handshakes"].mkdir(parents=True, exist_ok=True)
            (paths["handshakes"] / "wpa-sec.cracked.potfile").write_text(
                "aa:bb:cc:dd:ee:ff:11:22:33:44:55:66:CafeNet:latte\n", encoding="utf-8"
            )
            sup = CaptureEngineSupervisor(
                cfg,
                specs=[SPECS["wigle"]],
                proc_factory=_ProcRecorder(),
                which=_which_factory(set()),
                clock=_Clock(10.0),
            )
            sup.start()
            sup.tick(10.0)
            csv_path = paths["run_dir"] / "wigle.csv"
            text = csv_path.read_text(encoding="utf-8")
            self.assertIn("MAC,SSID,AuthMode", text)
            self.assertIn("CafeNet", text)
            engine = sup.state["engines"]["wigle"]
            self.assertEqual(engine["status"], "ok")
            self.assertIn("exported 1 rows", engine["last_result"])

    def test_helper_exception_marks_engine_error(self):
        def exploding(_cfg, _env):
            raise RuntimeError("nope")

        spec = EngineSpec("bad", "bad helper", (), "helper", handler=exploding)
        with tempfile.TemporaryDirectory() as td:
            sup = CaptureEngineSupervisor(
                {"run_dir": td},
                specs=[spec],
                proc_factory=_ProcRecorder(),
                which=_which_factory(set()),
                clock=_Clock(5.0),
            )
            sup.start()
            sup.tick(5.0)
            engine = sup.state["engines"]["bad"]
            self.assertEqual(engine["status"], "error")
            self.assertIn("nope", engine["last_error"])

    def test_status_line_and_render_panel(self):
        with tempfile.TemporaryDirectory() as td:
            sup = CaptureEngineSupervisor(
                {"run_dir": td},
                specs=[SPECS["bettercap"]],
                proc_factory=_ProcRecorder(),
                which=_which_factory({"bettercap"}),
                clock=_Clock(1.0),
            )
            sup.start()
            self.assertIn("CAP 1 run/1", sup.status_line())
            image = sup.render(480, 320)
            self.assertEqual(image.size, (480, 320))
            self.assertEqual(image.mode, "RGB")
            sup.stop()
            self.assertIn("0 run/1", sup.status_line())


class CapturePluginTests(unittest.TestCase):
    def test_plugin_registers_renderer_publishes_state_and_stops(self):
        class _FakeUI:
            def __init__(self):
                self.renderers = {}
                self.status = ""
                self.chips = {}

            def register_renderer(self, name, fn, priority=50):
                self.renderers[name] = (fn, priority)

            def unregister_renderer(self, name):
                self.renderers.pop(name, None)

            def set_status(self, text):
                self.status = text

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

        with tempfile.TemporaryDirectory() as td:
            plugin = CaptureEnginesPlugin(
                {"run_dir": td, "tick_interval": 0, "iface": "wlan1"}
            )
            loki = _FakeLoki()
            plugin.on_start(loki)

            self.assertIn("capture_engines", loki.ui.renderers)
            fn, priority = loki.ui.renderers["capture_engines"]
            self.assertEqual(priority, 5)
            state = plugin.state
            self.assertEqual(state["summary"]["total"], len(ENGINES))
            self.assertIn("CAP", loki.ui.status)
            self.assertIn("CAP", loki.ui.chips.get("capture_engines", ""))
            self.assertEqual(fn(64, 48).size, (64, 48))

            plugin.on_tick({})
            self.assertIsInstance(plugin.state, dict)
            plugin.on_stop()
            self.assertNotIn("capture_engines", loki.ui.renderers)
            self.assertEqual(loki.ui.status, "")
            self.assertNotIn("capture_engines", loki.ui.chips)
            self.assertEqual(plugin.state["summary"]["running"], 0)
            self.assertEqual(plugin.state["summary"]["missing"], 0)
            self.assertEqual(plugin.state["engines"]["bettercap"]["status"], "stopped")

    def test_plugin_state_is_none_before_start(self):
        plugin = CaptureEnginesPlugin({})
        self.assertIsNone(plugin.state)
        plugin.on_tick({})
        plugin.on_stop()


if __name__ == "__main__":
    unittest.main()
