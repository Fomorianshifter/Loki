"""Tests for the capture engine registry, supervisor and plugin wrapper."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from plugins import capture_engines as capture_engines_module
from plugins.capture_engines import (
    ENGINES,
    METASPLOIT_QUEUE_FILE,
    METASPLOIT_SLEEP_DEFAULT,
    METASPLOIT_SLEEP_MAX,
    CaptureEngineSupervisor,
    CaptureEnginesPlugin,
    EngineSpec,
    airodump_prefix_path,
    bettercap_pcap_path,
    build_airodump,
    build_bettercap,
    build_marauder,
    build_metasploit,
    build_mimikatz,
    build_tools_snapshot,
    build_wifite2,
    collect_metasploit_events,
    metasploit_script,
    mimikatz_loot_dir,
    mimikatz_loot_items,
    omnibus_wrapper_command,
    parse_mimikatz_credentials,
    parse_potfile_line,
    parse_potfiles,
    pcap_source,
    potfile_source,
    resolve_paths,
    spawn_command,
    spawn_env,
    find_mimikatz_clone,
    mimikatz_clone_binary,
    mimikatz_clone_exe,
    mimikatz_clone_fix,
    mimikatz_clone_info,
    mimikatz_clone_line,
    mimikatz_wine,
)

SPECS = {spec.name: spec for spec in ENGINES}


class _FakeProc:
    next_pid = 1000

    def __init__(self, cmd, **kwargs):
        self.cmd = cmd if isinstance(cmd, str) else list(cmd)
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
            "bettercap", "kismet", "wifite2", "airgeddon", "airodump",
            "metasploit", "mimikatz", "marauder", "gps", "hcxtools", "hashcat",
            "wpa_sec", "onlinehashcrack", "webgpsmap", "wigle", "h4x_tools",
        }
        self.assertEqual({spec.name for spec in ENGINES}, expected)
        self.assertEqual(ENGINES[-1].name, "h4x_tools")
        self.assertNotIn("hcxdumptool", {spec.name for spec in ENGINES})
        self.assertNotIn("wifite", {spec.name for spec in ENGINES})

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
            self.assertIn("net.probe on", bettercap[-1])
            # Handshakes go to a quoted pcap file inside the captures dir, not the dir itself.
            pcap = bettercap_pcap_path(paths)
            self.assertEqual(pcap, paths["handshakes"] / "bettercap.pcap")
            self.assertIn(f'set wifi.handshakes.file "{pcap}"', bettercap[-1])
            self.assertEqual(bettercap, build_bettercap(cfg, env))

            airodump = SPECS["airodump"].build(cfg, env)
            self.assertEqual(airodump[0], "bin")
            self.assertEqual(airodump[-1], "wlan7")  # interface is positional, never -i
            self.assertNotIn("-i", airodump)
            self.assertEqual(airodump[airodump.index("--write") + 1], str(airodump_prefix_path(paths)))
            self.assertEqual(airodump_prefix_path(paths), paths["handshakes"] / "airodump")
            self.assertIn("--write-interval", airodump)
            self.assertEqual(airodump, build_airodump(cfg, env))

            wifite2 = SPECS["wifite2"].build(cfg, env)
            self.assertEqual(wifite2, ["bin", "--interface", "wlan7", "--kill", "--no-crack"])
            self.assertEqual(wifite2, build_wifite2(cfg, env))
            tuned_wifite = SPECS["wifite2"].build(dict(cfg, args=["--wpa", "--wps"]), env)
            self.assertEqual(tuned_wifite[-2:], ["--wpa", "--wps"])
            self.assertEqual(
                SPECS["wifite2"].build(dict(cfg, args="--dict /wl.txt"), env)[-2:],
                ["--dict", "/wl.txt"],
            )

            kismet = SPECS["kismet"].build(cfg, env)
            self.assertIn("wlan7:name=loki", kismet)

            metasploit = SPECS["metasploit"].build(cfg, env)
            self.assertEqual(metasploit[:3], ["bin", "-q", "-x"])
            self.assertEqual(len(metasploit), 4)  # the eval is ONE argv element, never shell-split
            self.assertIn(f"sleep {int(METASPLOIT_SLEEP_DEFAULT)}", metasploit[-1])
            self.assertNotIn("2147483647", metasploit[-1])
            self.assertEqual(metasploit, build_metasploit(cfg, env))
            custom = SPECS["metasploit"].build(dict(cfg, eval="use auxiliary/scanner/ssh/ssh_login"), env)
            self.assertIn("ssh_login", custom[-1])
            self.assertIn(f"sleep {int(METASPLOIT_SLEEP_DEFAULT)}", custom[-1])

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

    def test_airodump_builder_defaults_overrides_and_owner_interface(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = {"iface": "wlan9", "run_dir": td}
            paths = resolve_paths(cfg)
            paths["handshakes"].mkdir(parents=True, exist_ok=True)
            env = {"binary": "/usr/sbin/airodump-ng", "iface": "wlan9", "paths": paths}

            cmd = build_airodump(cfg, env)
            self.assertEqual(cmd[0], "/usr/sbin/airodump-ng")
            self.assertEqual(cmd[-1], "wlan9")
            self.assertNotIn("-i", cmd)
            self.assertEqual(cmd[cmd.index("--band") + 1], "abg")
            self.assertEqual(cmd[cmd.index("--output-format") + 1], "pcap")
            self.assertEqual(cmd[cmd.index("--write-interval") + 1], "30")
            self.assertNotIn("--channel", cmd)

            tuned = build_airodump(
                dict(cfg, band="bg", write_interval=5, channel="1-11",
                     output_format="pcapng", iface="wlan8"),
                env,
            )
            self.assertEqual(tuned[-1], "wlan8")
            self.assertEqual(tuned[tuned.index("--band") + 1], "bg")
            self.assertEqual(tuned[tuned.index("--write-interval") + 1], "5")
            self.assertEqual(tuned[tuned.index("--channel") + 1], "1-11")
            self.assertEqual(tuned[tuned.index("--output-format") + 1], "pcapng")

            # 0 disables the periodic rewrite; junk falls back to the 30 s default.
            self.assertNotIn("--write-interval", build_airodump(dict(cfg, write_interval=0), env))
            self.assertEqual(
                build_airodump(dict(cfg, write_interval="nope"), env)[
                    build_airodump(dict(cfg, write_interval="nope"), env).index("--write-interval") + 1
                ],
                "30",
            )

    def test_marauder_builder_uses_the_first_serial_port_when_the_configured_one_is_absent(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = {"run_dir": td, "iface": "wlan1"}
            env = {"binary": "/usr/local/bin/marauder", "paths": resolve_paths(cfg)}
            with mock.patch.object(capture_engines_module, "serial_ports", return_value=["COM7", "COM3"]):
                self.assertEqual(
                    build_marauder(cfg, env),
                    ["/usr/local/bin/marauder", "--port", "COM7", "--command", "scanall"],
                )
                self.assertEqual(
                    build_marauder(dict(cfg, port="COM3", command="sniffbeacon"), env),
                    ["/usr/local/bin/marauder", "--port", "COM3", "--command", "sniffbeacon"],
                )
            with mock.patch.object(capture_engines_module, "serial_ports", return_value=[]):
                self.assertEqual(
                    build_marauder(cfg, env),
                    ["/usr/local/bin/marauder", "--port", "/dev/ttyUSB0", "--command", "scanall"],
                )

    def test_serial_probe_marks_marauder_present_and_launches_with_the_detected_port(self):
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            sup = CaptureEngineSupervisor(
                {"run_dir": td},
                specs=[SPECS["marauder"]],
                proc_factory=procs,
                which=_which_factory({"marauder"}),
                clock=_Clock(100.0),
                serial_probe=lambda: ["COM7"],
            )
            with mock.patch.object(capture_engines_module, "serial_ports", return_value=["COM7"]):
                sup.start()
            engine = sup.state["engines"]["marauder"]
            self.assertEqual(engine["status"], "running")
            self.assertEqual(
                procs.procs[0].cmd,
                ["/usr/bin/marauder", "--port", "COM7", "--command", "scanall"],
            )
            sup.stop()

    def test_serial_probe_empty_keeps_marauder_in_hardware_state(self):
        with tempfile.TemporaryDirectory() as td:
            sup = CaptureEngineSupervisor(
                {"run_dir": td},
                specs=[SPECS["marauder"]],
                proc_factory=_ProcRecorder(),
                which=_which_factory(set()),
                clock=_Clock(100.0),
                serial_probe=lambda: [],
            )
            sup.start()
            self.assertEqual(sup.state["engines"]["marauder"]["status"], "hardware")
            sup.stop()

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


class MimikatzEngineTests(unittest.TestCase):
    def _env(self, td, binary="mimikatz"):
        cfg = {"run_dir": td, "iface": "wlan1"}
        paths = resolve_paths(cfg)
        paths["handshakes"].mkdir(parents=True, exist_ok=True)
        env = {
            "binary": binary, "iface": "wlan1", "paths": paths, "run_dir": td,
            "config": cfg, "uploaded": set(), "store": {}, "name": "mimikatz",
        }
        return cfg, paths, env

    def test_no_loot_means_waiting_and_loot_lives_under_run_dir(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, paths, env = self._env(td)
            self.assertEqual(mimikatz_loot_dir(cfg, paths), Path(td) / "loot")
            self.assertEqual(paths["loot"], Path(td) / "loot")
            self.assertEqual(mimikatz_loot_items(cfg, paths), [])
            self.assertIsNone(build_mimikatz(cfg, env))
            custom = Path(td) / "elsewhere"
            custom.mkdir()
            (custom / "lsass.dmp").write_bytes(b"MDMP")
            self.assertEqual(mimikatz_loot_dir({"loot_dir": str(custom)}, paths), custom)
            self.assertEqual(len(mimikatz_loot_items({"loot_dir": str(custom)}, paths)), 1)

    def test_lsass_minidump_builds_mimikatz_console_commands_and_quotes_spaces(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, paths, env = self._env(td)
            loot = mimikatz_loot_dir(cfg, paths)
            loot.mkdir()
            dump = loot / "lsass one.dmp"
            dump.write_bytes(b"MDMP")
            cmd = build_mimikatz(cfg, env)
            self.assertEqual(cmd[0], "mimikatz")
            self.assertIn(f'sekurlsa::minidump "{dump}"', cmd)
            self.assertIn("sekurlsa::logonpasswords", cmd)
            self.assertIn("sekurlsa::ekeys", cmd)
            self.assertEqual(cmd[-1], "exit")
            self.assertEqual(build_mimikatz(cfg, env), cmd)

    def test_sam_system_hives_build_lsadump_commands_and_need_both_hives(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, paths, env = self._env(td)
            loot = mimikatz_loot_dir(cfg, paths)
            loot.mkdir()
            (loot / "SAM").write_bytes(b"reg")
            self.assertIsNone(build_mimikatz(cfg, env))  # SYSTEM missing
            (loot / "SYSTEM").write_bytes(b"reg")
            cmd = build_mimikatz(cfg, env)
            self.assertEqual(
                cmd[1], f"lsadump::sam /sam:{loot / 'SAM'} /system:{loot / 'SYSTEM'}"
            )
            self.assertNotIn("lsadump::secrets", cmd)
            (loot / "SECURITY").write_bytes(b"reg")
            cmd = build_mimikatz(cfg, env)
            self.assertIn(
                f"lsadump::secrets /system:{loot / 'SYSTEM'} /security:{loot / 'SECURITY'}",
                cmd,
            )

    def test_pypykatz_binary_uses_its_cli_and_takes_one_item_per_run(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, paths, env = self._env(td, binary="/usr/local/bin/pypykatz")
            loot = mimikatz_loot_dir(cfg, paths)
            loot.mkdir()
            dump = loot / "a.dmp"
            dump.write_bytes(b"MDMP")
            self.assertEqual(
                build_mimikatz(cfg, env),
                ["/usr/local/bin/pypykatz", "lsa", "minidump", str(dump),
                 "-o", str(paths["mimikatz_potfile"])],
            )
            dump.unlink()
            (loot / "SAM").write_bytes(b"reg")
            (loot / "SYSTEM").write_bytes(b"reg")
            (loot / "SECURITY").write_bytes(b"reg")
            cmd = build_mimikatz(cfg, env)
            self.assertEqual(cmd[:3], ["/usr/local/bin/pypykatz", "registry", str(loot / "SYSTEM")])
            self.assertEqual(cmd[cmd.index("--sam") + 1], str(loot / "SAM"))
            self.assertEqual(cmd[cmd.index("--security") + 1], str(loot / "SECURITY"))
            self.assertEqual(cmd[-2:], ["-o", str(paths["mimikatz_potfile"])])

    def test_credentials_are_parsed_from_console_output(self):
        text = (
            "        msv :\n"
            "         * Username : jdoe\n"
            "         * Domain   : CORP\n"
            "         * NTLM     : aabbccdd\n"
            "         * Password : Winter2026!\n"
            "         * Username : jdoe\n"
            "         * Domain   : CORP\n"
            "         * Password : Winter2026!\n"
            "* Username : (null)\n"
            "* Password : (null)\n"
            "Username: lone\n"
            "Password: hunter2\n"
        )
        self.assertEqual(
            parse_mimikatz_credentials(text),
            [("CORP\\jdoe", "aabbccdd"), ("CORP\\jdoe", "Winter2026!"), ("lone", "hunter2")],
        )
        self.assertEqual(parse_mimikatz_credentials("nothing here"), [])
        self.assertEqual(parse_mimikatz_credentials(""), [])

    def test_after_hook_writes_potfile_marks_loot_seen_and_parses_once(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, paths, env = self._env(td)
            loot = mimikatz_loot_dir(cfg, paths)
            loot.mkdir()
            (loot / "lsass.dmp").write_bytes(b"MDMP")
            log = Path(td) / "logs" / "mimikatz.log"
            log.parent.mkdir(parents=True)
            log.write_text(
                "* Username : alice\n* Domain : LAB\n* Password : s3cret\n", encoding="utf-8"
            )
            note = capture_engines_module._after_mimikatz(
                cfg, dict(env, rc=0, log_path=str(log))
            )
            self.assertIn("1 credential(s)", note["detail"])
            self.assertEqual(
                paths["mimikatz_potfile"].read_text(encoding="utf-8"), "LAB\\alice:s3cret\n"
            )
            self.assertEqual(potfile_source(paths["mimikatz_potfile"].name), "mimikatz")
            cracks = parse_potfiles(paths, limit=5)
            self.assertEqual(cracks[0]["ssid"], "LAB\\alice")
            self.assertEqual(cracks[0]["passwd"], "s3cret")
            # the parsed dump is remembered: the next build has nothing to do
            self.assertIsNone(build_mimikatz(cfg, env))
            self.assertTrue((Path(td) / "mimikatz_seen.json").exists())
            # a new dump re-arms the engine and keeps the old potfile lines
            (loot / "second.dmp").write_bytes(b"MDMP2")
            self.assertIsNotNone(build_mimikatz(cfg, env))
            log.write_text(
                log.read_text(encoding="utf-8") + "* Username : bob\n* Password : pw2\n",
                encoding="utf-8",
            )
            capture_engines_module._after_mimikatz(cfg, dict(env, rc=0, log_path=str(log)))
            lines = paths["mimikatz_potfile"].read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines, ["LAB\\alice:s3cret", "bob:pw2"])

    def test_failed_run_keeps_the_loot_for_retry(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, paths, env = self._env(td)
            loot = mimikatz_loot_dir(cfg, paths)
            loot.mkdir()
            (loot / "lsass.dmp").write_bytes(b"MDMP")
            log = Path(td) / "logs" / "mimikatz.log"
            log.parent.mkdir(parents=True)
            log.write_text("", encoding="utf-8")
            note = capture_engines_module._after_mimikatz(
                cfg, dict(env, rc=2, log_path=str(log))
            )
            self.assertIn("exited 2", note["detail"])
            self.assertEqual(mimikatz_loot_items(cfg, paths), mimikatz_loot_items(cfg, paths))
            self.assertIsNotNone(build_mimikatz(cfg, env))

    def test_supervisor_waits_launches_reaps_through_the_after_hook_and_stops(self):
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            sup = CaptureEngineSupervisor(
                {"run_dir": td, "auto_start": True},
                specs=[SPECS["mimikatz"]],
                proc_factory=procs,
                which=_which_factory({"mimikatz"}),
                clock=_Clock(100.0),
            )
            sup.start()
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "waiting")
            self.assertIn("waiting for loot", engine["reason"])
            self.assertEqual(procs.procs, [])
            loot = Path(td) / "loot"
            loot.mkdir()
            (loot / "lsass.dmp").write_bytes(b"MDMP")
            sup.tick(130.0)
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "running")
            self.assertEqual(len(procs.procs), 1)
            self.assertEqual(procs.procs[0].cmd[0], "/usr/bin/mimikatz")
            log = Path(td) / "logs" / "mimikatz.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text("* Username : alice\n* Password : pw\n", encoding="utf-8")
            procs.procs[0].returncode = 0
            sup.tick(200.0)
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "idle")
            self.assertIn("1 credential(s)", engine["reason"])
            potfile = Path(td) / "handshakes" / "mimikatz.potfile"
            self.assertEqual(potfile.read_text(encoding="utf-8"), "alice:pw\n")
            sup.tick(400.0)  # due again, but the dump is already parsed
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "waiting")
            self.assertEqual(len(procs.procs), 1)
            sup.stop()

    def test_standin_reports_the_loot_queue_and_leaves_a_marker(self):
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            sup = CaptureEngineSupervisor(
                {"run_dir": td, "auto_start": True},
                specs=[SPECS["mimikatz"]],
                proc_factory=procs,
                which=_which_factory(set()),
                clock=_Clock(100.0),
            )
            sup.start()
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "degraded")
            self.assertTrue(engine["standin"])
            self.assertFalse(engine["live"])
            self.assertIn("Python stand-in (not mimikatz)", engine["reason"])
            self.assertIn("no new loot", engine["reason"])
            marker = Path(td) / "mimikatz-standin.json"
            self.assertTrue(marker.exists())
            loot = Path(td) / "loot"
            loot.mkdir()
            (loot / "lsass.dmp").write_bytes(b"MDMP")
            sup.tick(140.0)
            self.assertIn("1 loot item(s) waiting", sup.state["engines"]["mimikatz"]["reason"])
            self.assertEqual(procs.procs, [])
            sup.stop()


def _make_mimikatz_clone(root, exe_rel="x64/mimikatz.exe", name="mimikatz",
                        git_url="https://github.com/gentilkiwi/mimikatz.git"):
    """A minimal gentilkiwi/mimikatz git checkout (solution + .git/config + optional exe)."""
    clone = Path(root) / name
    (clone / "mimikatz").mkdir(parents=True, exist_ok=True)
    (clone / "mimikatz.sln").write_text("sln", encoding="utf-8")
    (clone / "mimikatz" / "mimikatz.c").write_text("src", encoding="utf-8")
    (clone / ".git").mkdir(exist_ok=True)
    (clone / ".git" / "config").write_text(
        '[remote "origin"]\n\turl = %s\n' % git_url, encoding="utf-8"
    )
    if exe_rel:
        exe = clone / exe_rel
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_bytes(b"MZ")
    return clone


class MimikatzCloneTests(unittest.TestCase):
    """The gentilkiwi/mimikatz git clone under /opt/loki: discovery, launch, tools row."""

    def _cfg(self, td, exe_rel="x64/mimikatz.exe", **extra):
        root = Path(td) / "loki"
        root.mkdir(exist_ok=True)
        clone = _make_mimikatz_clone(root, exe_rel=exe_rel)
        cfg = {"clone_dir": str(root)}
        cfg.update(extra)
        return clone, cfg

    def _supervisor(self, td, cfg, which=None, procs=None):
        return CaptureEngineSupervisor(
            {"run_dir": str(Path(td) / "run"), "engines": {"mimikatz": cfg}},
            specs=[SPECS["mimikatz"]],
            proc_factory=procs or _ProcRecorder(),
            which=which or _which_factory(set()),
            clock=_Clock(100.0),
        )

    def test_clone_discovery_finds_the_checkout_clone_dir_and_exe(self):
        with tempfile.TemporaryDirectory() as td:
            clone, cfg = self._cfg(td)
            found = find_mimikatz_clone(cfg)
            self.assertEqual(found["path"], str(clone))
            self.assertEqual(found["exe_rel"], "x64/mimikatz.exe")
            self.assertEqual(found["source"], "config")
            self.assertTrue(found["git"])
            self.assertEqual(Path(found["exe"]), clone / "x64" / "mimikatz.exe")
            self.assertEqual(mimikatz_clone_exe(clone), clone / "x64" / "mimikatz.exe")
            empty = Path(td) / "empty"
            empty.mkdir()
            self.assertIsNone(find_mimikatz_clone({"clone_dir": str(empty)}))
            self.assertEqual(mimikatz_clone_info({"clone_dir": str(empty)}), {"found": False})
            self.assertIsNone(mimikatz_clone_binary({"clone_dir": str(empty)}))
            self.assertEqual(mimikatz_clone_line({"found": False}), "")
            self.assertIsNone(find_mimikatz_clone(dict(cfg, clone_discovery=False)))

    def test_clone_detected_by_git_remote_or_solution_even_when_renamed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "a"
            other = root / "checkout-src"
            (other / ".git").mkdir(parents=True)
            (other / ".git" / "config").write_text(
                '[remote "origin"]\n\turl = https://github.com/gentilkiwi/mimikatz.git\n',
                encoding="utf-8",
            )
            self.assertEqual(find_mimikatz_clone({"clone_dir": str(root)})["path"], str(other))
            root2 = Path(td) / "b"
            sol = root2 / "vendor" / "whatever"
            sol.mkdir(parents=True)
            (sol / "mimikatz.sln").write_text("sln", encoding="utf-8")
            self.assertEqual(find_mimikatz_clone({"clone_dir": str(root2)})["path"], str(sol))
            root3 = Path(td) / "c"
            (root3 / "notes").mkdir(parents=True)
            (root3 / "notes" / "readme.txt").write_text("hi", encoding="utf-8")
            self.assertIsNone(find_mimikatz_clone({"clone_dir": str(root3)}))

    def test_exe_search_prefers_x64_and_walks_built_output_dirs(self):
        with tempfile.TemporaryDirectory() as td:
            clone = Path(td) / "mimikatz"
            clone.mkdir()
            (clone / "mimikatz.sln").write_text("sln", encoding="utf-8")
            (clone / "Win32").mkdir()
            (clone / "Win32" / "mimikatz.exe").write_bytes(b"MZ")
            self.assertEqual(mimikatz_clone_exe(clone), clone / "Win32" / "mimikatz.exe")
            (clone / "x64").mkdir()
            (clone / "x64" / "mimikatz.exe").write_bytes(b"MZ")
            self.assertEqual(mimikatz_clone_exe(clone), clone / "x64" / "mimikatz.exe")
            # build output deeper in the tree: x64 wins over Win32, .git is never searched
            for sub in ("x64", "Win32"):
                (clone / sub / "mimikatz.exe").unlink()
            (clone / "out" / "x64" / "Release").mkdir(parents=True)
            (clone / "out" / "x64" / "Release" / "mimikatz.exe").write_bytes(b"MZ")
            (clone / "out" / "Win32").mkdir(parents=True)
            (clone / "out" / "Win32" / "mimikatz.exe").write_bytes(b"MZ")
            hidden = clone / ".git" / "x64"
            hidden.mkdir(parents=True)
            (hidden / "mimikatz.exe").write_bytes(b"MZ")
            self.assertEqual(
                mimikatz_clone_exe(clone),
                clone / "out" / "x64" / "Release" / "mimikatz.exe",
            )

    def test_wine_wrap_and_clone_binary_need_wine_on_posix(self):
        with tempfile.TemporaryDirectory() as td:
            clone, cfg = self._cfg(td)
            exe = str(clone / "x64" / "mimikatz.exe")
            self.assertIsNone(mimikatz_clone_binary(cfg, posix=True))
            self.assertEqual(
                mimikatz_clone_binary(dict(cfg, wine="/usr/bin/wine64"), posix=True), exe
            )
            self.assertEqual(mimikatz_clone_binary(cfg, posix=False), exe)
            self.assertEqual(mimikatz_wine(dict(cfg, wine="/usr/bin/wine64"), posix=True),
                             "/usr/bin/wine64")
            self.assertIsNone(mimikatz_wine({"wine": False}, posix=True))
            self.assertIsNone(mimikatz_wine({}, posix=False))
            info = mimikatz_clone_info(cfg, posix=True)
            self.assertTrue(info["found"])
            self.assertFalse(info["launchable"])
            self.assertEqual(info["via"], "no-wine")
            self.assertEqual(info["exe_rel"], "x64/mimikatz.exe")
            self.assertIn("x64/mimikatz.exe", mimikatz_clone_line(info))
            self.assertIn("wine missing", mimikatz_clone_line(info))
            self.assertNotEqual(mimikatz_clone_fix(info), "none — running")
            winfo = mimikatz_clone_info(dict(cfg, wine="/usr/bin/wine64"), posix=True)
            self.assertTrue(winfo["launchable"])
            self.assertEqual(winfo["via"], "wine")
            self.assertIn("· wine", mimikatz_clone_line(winfo))
            self.assertEqual(mimikatz_clone_fix(winfo), "none — running")
            ninfo = mimikatz_clone_info(cfg, posix=False)
            self.assertTrue(ninfo["launchable"])
            self.assertEqual(ninfo["via"], "exe")

    def test_build_mimikatz_runs_the_clone_exe_through_wine_with_the_same_commands(self):
        with tempfile.TemporaryDirectory() as td:
            clone, cfg = self._cfg(td)
            run = Path(td) / "run"
            (run / "loot").mkdir(parents=True)
            (run / "loot" / "lsass.dmp").write_bytes(b"MDMP")
            paths = resolve_paths({"run_dir": str(run)})
            paths["handshakes"].mkdir(parents=True, exist_ok=True)
            env = {"binary": str(clone / "x64" / "mimikatz.exe"), "iface": "wlan1",
                   "paths": paths, "run_dir": str(run), "config": {}, "name": "mimikatz"}
            cmd = build_mimikatz(dict(cfg, wine="/usr/bin/wine64"), env)
            self.assertEqual(cmd[0], "/usr/bin/wine64")
            self.assertEqual(cmd[1], str(clone / "x64" / "mimikatz.exe"))
            self.assertTrue(cmd[2].startswith("sekurlsa::minidump "))
            self.assertIn("sekurlsa::logonpasswords", cmd)
            self.assertEqual(cmd[-1], "exit")
            plain = build_mimikatz(dict(cfg, wine=False), env)
            self.assertEqual(plain[0], str(clone / "x64" / "mimikatz.exe"))
            self.assertEqual(plain[1:], cmd[2:])

    def test_supervisor_discovers_the_clone_launches_it_and_publishes_clone_info(self):
        with tempfile.TemporaryDirectory() as td:
            clone, cfg = self._cfg(td)
            procs = _ProcRecorder()
            sup = self._supervisor(td, cfg, procs=procs)
            sup.start()
            state = sup.state
            engine = state["engines"]["mimikatz"]
            self.assertEqual(engine["binary"], str(clone / "x64" / "mimikatz.exe"))
            self.assertEqual(engine["binary_source"], "clone")
            self.assertEqual(engine["status"], "waiting")
            self.assertTrue(state["mimikatz_clone"]["found"])
            self.assertEqual(state["mimikatz_clone"]["exe_rel"], "x64/mimikatz.exe")
            self.assertEqual(engine["clone"]["path"], str(clone))
            loot = Path(td) / "run" / "loot"
            loot.mkdir(parents=True)
            (loot / "lsass.dmp").write_bytes(b"MDMP")
            sup.tick(130.0)
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "running")
            self.assertEqual(len(procs.procs), 1)
            self.assertEqual(procs.procs[0].cmd[0], str(clone / "x64" / "mimikatz.exe"))
            self.assertTrue(procs.procs[0].cmd[1].startswith("sekurlsa::minidump "))
            log = Path(td) / "run" / "logs" / "mimikatz.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text("* Username : alice\n* Domain : LAB\n* Password : pw\n",
                           encoding="utf-8")
            procs.procs[0].returncode = 0
            sup.tick(200.0)
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "idle")
            self.assertIn("mimikatz clone: 1 credential(s)", engine["reason"])
            sup.stop()

    def test_source_only_clone_falls_back_to_pypykatz_and_stays_listed(self):
        with tempfile.TemporaryDirectory() as td:
            clone, cfg = self._cfg(td, exe_rel=None)
            sup = self._supervisor(td, cfg, which=_which_factory({"pypykatz"}))
            sup.start()
            state = sup.state
            engine = state["engines"]["mimikatz"]
            self.assertEqual(engine["binary"], "/usr/bin/pypykatz")
            self.assertEqual(engine["binary_source"], "path")
            self.assertTrue(engine["clone"]["found"])
            self.assertEqual(engine["clone"]["exe_rel"], "")
            self.assertFalse(engine["clone"]["launchable"])
            self.assertIn("source only", mimikatz_clone_line(state["mimikatz_clone"]))
            sup.stop()

    def test_standin_reports_the_source_only_clone(self):
        with tempfile.TemporaryDirectory() as td:
            clone, cfg = self._cfg(td, exe_rel=None)
            sup = self._supervisor(td, cfg)
            sup.start()
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "degraded")
            self.assertIn("Python stand-in (not mimikatz)", engine["reason"])
            sup.stop()
            run = Path(td) / "run"
            paths = resolve_paths({"run_dir": str(run)})
            paths["handshakes"].mkdir(parents=True, exist_ok=True)
            note = capture_engines_module._standin_mimikatz(
                cfg, {"paths": paths, "run_dir": str(run)}
            )
            self.assertIn("clone " + str(clone), note["detail"])
            self.assertIn("source only", note["detail"])
            self.assertIn("no new loot", note["detail"])

    def test_tools_snapshot_lists_a_mimikatz_clone_row_only_when_cloned(self):
        with tempfile.TemporaryDirectory() as td:
            clone, cfg = self._cfg(td)
            sup = self._supervisor(td, cfg)
            sup.start()
            snapshot = sup.state
            tools = build_tools_snapshot({"capture_engines": snapshot}, snapshot)
            rows = [item for item in tools["items"] if item["id"] == "mimikatz:clone"]
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row["name"], "mimikatz clone")
            self.assertIn(str(clone), row["reason"])
            self.assertIn("x64/mimikatz.exe", row["reason"])
            launchable = snapshot["mimikatz_clone"]["launchable"]
            self.assertEqual(row["state"], "RUN" if launchable else "FB")
            self.assertEqual(row["fix"], "none — running" if launchable else row["fix"])
            engine_item = next(i for i in tools["items"] if i["id"] == "engine:mimikatz")
            self.assertEqual(engine_item["clone"]["exe_rel"], "x64/mimikatz.exe")
            json.dumps(tools)
            sup.stop()
            plain = build_tools_snapshot({}, {})
            self.assertFalse(any(i["id"] == "mimikatz:clone" for i in plain["items"]))


class MimikatzBootTests(unittest.TestCase):
    """mimikatz is due at once on supervisor start and on the first tick (boot)."""

    def _supervisor(self, td, cfg=None, which=None, procs=None, clock=None,
                    config=None):
        sup_cfg = {"run_dir": str(Path(td) / "run"), "auto_start": True}
        if cfg is not None:
            sup_cfg["engines"] = {"mimikatz": cfg}
        if config:
            sup_cfg.update(config)
        sup = CaptureEngineSupervisor(
            sup_cfg,
            specs=[SPECS["mimikatz"]],
            proc_factory=procs if procs is not None else _ProcRecorder(),
            which=which if which is not None else _which_factory(set()),
            clock=clock if clock is not None else _Clock(100.0),
        )
        self.addCleanup(sup.stop)
        return sup

    def _loot(self, td, name="lsass.dmp"):
        loot = Path(td) / "run" / "loot"
        loot.mkdir(parents=True, exist_ok=True)
        path = loot / name
        path.write_bytes(b"MDMP")
        return path

    def _clone_cfg(self, td, exe_rel="x64/mimikatz.exe"):
        root = Path(td) / "loki"
        root.mkdir(exist_ok=True)
        clone = _make_mimikatz_clone(root, exe_rel=exe_rel)
        return clone, {"clone_dir": str(root), "wine": "/usr/bin/wine64"}

    def test_start_and_first_tick_make_mimikatz_due_at_once_with_fake_clock(self):
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            clock = _Clock(100.0)
            sup = self._supervisor(td, which=_which_factory({"mimikatz"}),
                                   procs=procs, clock=clock)
            sup.start()
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "waiting")
            # Due at once: not start + retry_interval (15 s), not start + 120 s.
            self.assertEqual(engine["next_run"], 100.0)
            self.assertEqual(procs.procs, [])
            self._loot(td)
            sup.tick(100.0)  # first tick at the same fake clock time -> launches now
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "running")
            self.assertEqual(engine["runs"], 1)
            self.assertEqual(engine["last_run"], 100.0)
            self.assertEqual(len(procs.procs), 1)
            self.assertEqual(procs.procs[0].cmd[0], "/usr/bin/mimikatz")
            sup.stop()

    def test_boot_drain_parses_queued_loot_at_once_then_returns_to_retry_cadence(self):
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            clock = _Clock(100.0)
            sup = self._supervisor(td, which=_which_factory({"pypykatz"}),
                                   procs=procs, clock=clock)
            first = self._loot(td, "first.dmp")
            self._loot(td, "second.dmp")
            sup.start()  # pypykatz takes one dump per run: the first launches at once
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "running")
            self.assertEqual(engine["runs"], 1)
            self.assertEqual(procs.procs[0].cmd[:4],
                             ["/usr/bin/pypykatz", "lsa", "minidump", str(first)])
            procs.procs[0].returncode = 0
            clock.now = 100.5
            sup.tick(100.5)
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "idle")
            # Boot drain: due at once again, not now + the 120 s interval.
            self.assertEqual(engine["next_run"], 100.5)
            sup.tick(101.0)
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "running")
            self.assertEqual(engine["runs"], 2)
            self.assertEqual(len(procs.procs), 2)
            self.assertIn("second.dmp", procs.procs[1].cmd[3])
            procs.procs[1].returncode = 0
            clock.now = 101.5
            sup.tick(101.5)   # reap -> idle, still due at once for the final check
            clock.now = 102.0
            sup.tick(102.0)   # no loot left -> waiting, drain over, retry cadence
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "waiting")
            self.assertEqual(engine["next_run"], 117.0)  # 102 + retry_interval 15
            self.assertEqual(engine["runs"], 2)
            clock.now = 116.0
            sup.tick(116.0)
            self.assertEqual(sup.state["engines"]["mimikatz"]["runs"], 2)
            sup.stop()

    def test_boot_drain_failed_run_waits_for_the_retry_cadence(self):
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            clock = _Clock(100.0)
            sup = self._supervisor(td, which=_which_factory({"pypykatz"}),
                                   procs=procs, clock=clock)
            self._loot(td, "bad.dmp")
            sup.start()
            self.assertEqual(sup.state["engines"]["mimikatz"]["status"], "running")
            procs.procs[0].returncode = 1
            clock.now = 100.5
            sup.tick(100.5)   # exit 1 keeps the loot: back off, never relaunch at once
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "idle")
            self.assertEqual(engine["last_exit"], 1)
            self.assertEqual(engine["next_run"], 220.5)  # 100.5 + the 120 s interval
            for t in (100.6, 101.0, 105.0, 110.0, 150.0, 200.0, 220.0):
                clock.now = t
                sup.tick(t)
            self.assertEqual(len(procs.procs), 1)
            self.assertEqual(sup.state["engines"]["mimikatz"]["runs"], 1)
            clock.now = 220.5
            sup.tick(220.5)   # normal retry cadence: the kept loot is tried again
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "running")
            self.assertEqual(len(procs.procs), 2)
            procs.procs[1].returncode = 0
            clock.now = 221.0
            sup.tick(221.0)   # clean run: the drain still holds -> check for more at once
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "idle")
            self.assertEqual(engine["next_run"], 221.0)
            clock.now = 221.5
            sup.tick(221.5)   # nothing left to parse: waiting, drain over
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "waiting")
            self.assertEqual(engine["next_run"], 236.5)  # 221.5 + retry_interval 15
            self.assertEqual(len(procs.procs), 2)
            sup.stop()

    def test_disabled_mimikatz_does_not_launch_on_boot(self):
        with tempfile.TemporaryDirectory() as td:
            clone, cfg = self._clone_cfg(td)
            cfg["enabled"] = False
            self._loot(td)
            procs = _ProcRecorder()
            sup = self._supervisor(td, cfg=cfg, procs=procs)
            sup.start()
            sup.tick(100.0)
            sup.tick(100.5)
            sup.tick(400.0)
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "disabled")
            self.assertEqual(engine["runs"], 0)
            self.assertIsNone(engine["next_run"])
            self.assertEqual(procs.procs, [])
            sup.stop()
            # The supervisor-level switch keeps it off too.
            procs2 = _ProcRecorder()
            sup2 = self._supervisor(td, cfg=dict(cfg, enabled=True), procs=procs2,
                                    config={"enabled": False})
            sup2.start()
            sup2.tick(100.0)
            self.assertEqual(sup2.state["engines"]["mimikatz"]["status"], "disabled")
            self.assertEqual(procs2.procs, [])
            sup2.stop()

    def test_auto_start_false_keeps_mimikatz_off_on_boot(self):
        with tempfile.TemporaryDirectory() as td:
            clone, cfg = self._clone_cfg(td)
            cfg["auto_start"] = False
            self._loot(td)
            procs = _ProcRecorder()
            sup = self._supervisor(td, cfg=cfg, procs=procs)
            sup.start()
            sup.tick(100.0)
            sup.tick(250.0)
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "idle")
            self.assertEqual(engine["runs"], 0)
            self.assertEqual(procs.procs, [])
            sup.stop()

    def test_clone_discovered_boot_launch_uses_wine_argv(self):
        with tempfile.TemporaryDirectory() as td:
            clone, cfg = self._clone_cfg(td)
            exe = str(clone / "x64" / "mimikatz.exe")
            self._loot(td)
            procs = _ProcRecorder()
            sup = self._supervisor(td, cfg=cfg, procs=procs)
            sup.start()
            state = sup.state
            engine = state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "running")
            self.assertEqual(engine["binary"], exe)
            self.assertEqual(engine["binary_source"], "clone")
            self.assertEqual(engine["runs"], 1)
            self.assertEqual(len(procs.procs), 1)
            cmd = procs.procs[0].cmd
            self.assertEqual(cmd[0], "/usr/bin/wine64")
            self.assertEqual(cmd[1], exe)
            self.assertTrue(cmd[2].startswith("sekurlsa::minidump "))
            self.assertIn("sekurlsa::logonpasswords", cmd)
            self.assertEqual(cmd[-1], "exit")
            self.assertTrue(state["mimikatz_clone"]["launchable"])
            self.assertEqual(state["mimikatz_clone"]["wine"], "/usr/bin/wine64")
            self.assertIn(state["mimikatz_clone"]["via"], ("wine", "exe"))
            sup.stop()

    def test_clone_discovered_boot_launch_on_first_tick_uses_wine_argv(self):
        with tempfile.TemporaryDirectory() as td:
            clone, cfg = self._clone_cfg(td)
            exe = str(clone / "x64" / "mimikatz.exe")
            procs = _ProcRecorder()
            sup = self._supervisor(td, cfg=cfg, procs=procs)
            sup.start()
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "waiting")
            self.assertEqual(engine["binary"], exe)
            self.assertEqual(engine["binary_source"], "clone")
            self.assertEqual(engine["next_run"], 100.0)
            self.assertEqual(procs.procs, [])
            self._loot(td)
            sup.tick(100.0)  # boot tick, same fake clock -> wine launch at once
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "running")
            self.assertEqual(engine["runs"], 1)
            cmd = procs.procs[0].cmd
            self.assertEqual(cmd[:2], ["/usr/bin/wine64", exe])
            self.assertEqual(cmd[-1], "exit")
            sup.stop()

    def test_source_only_clone_boot_shows_reason_and_launches_on_first_tick(self):
        with tempfile.TemporaryDirectory() as td:
            clone, cfg = self._clone_cfg(td, exe_rel=None)
            procs = _ProcRecorder()
            sup = self._supervisor(td, cfg=cfg, procs=procs)
            sup.start()
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "degraded")
            self.assertTrue(engine["standin"])
            self.assertEqual(engine["next_run"], 100.0)  # due at once on the first tick
            self.assertIn("source only", engine["reason"])
            self.assertIn(str(clone), engine["reason"])
            # x64/mimikatz.exe lands in the clone before the first tick.
            (clone / "x64").mkdir(exist_ok=True)
            (clone / "x64" / "mimikatz.exe").write_bytes(b"MZ")
            self._loot(td)
            sup.tick(100.0)
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "running")
            self.assertEqual(engine["binary"], str(clone / "x64" / "mimikatz.exe"))
            self.assertEqual(engine["binary_source"], "clone")
            self.assertEqual(procs.procs[0].cmd[:2],
                             ["/usr/bin/wine64", str(clone / "x64" / "mimikatz.exe")])
            sup.stop()

    def test_source_only_clone_boot_uses_pypykatz_when_it_is_on_path(self):
        with tempfile.TemporaryDirectory() as td:
            clone, cfg = self._clone_cfg(td, exe_rel=None)
            procs = _ProcRecorder()
            sup = self._supervisor(td, cfg=cfg, which=_which_factory({"pypykatz"}),
                                   procs=procs)
            sup.start()
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "waiting")
            self.assertEqual(engine["binary"], "/usr/bin/pypykatz")
            self.assertEqual(engine["binary_source"], "path")
            self.assertEqual(engine["next_run"], 100.0)
            self.assertIn("waiting for loot", engine["reason"])
            self._loot(td)
            sup.tick(100.0)
            engine = sup.state["engines"]["mimikatz"]
            self.assertEqual(engine["status"], "running")
            self.assertEqual(procs.procs[0].cmd[:3], ["/usr/bin/pypykatz", "lsa", "minidump"])
            sup.stop()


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
            serial_probe=lambda: [],
        )

    def test_start_launches_installed_engines_and_degrades_the_rest(self):
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            clock = _Clock(100.0)
            sup = self._supervisor(
                td, {"bettercap", "wifite", "kismet", "gpspipe"}, procs, clock
            )
            sup.start()

            state = sup.state
            self.assertEqual(state["engines"]["bettercap"]["status"], "running")
            self.assertEqual(state["engines"]["wifite2"]["status"], "running")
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

        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(capture_engines_module, "serial_ports", return_value=[]), \
                mock.patch.object(capture_engines_module.shutil, "which", return_value=None):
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


class MetasploitEngineTests(unittest.TestCase):
    def _supervisor(self, td, installed, procs=None, clock=None, config=None, specs=None):
        cfg = {"run_dir": td, "iface": "wlan1", "restart_backoff": 5, "max_restarts": 2}
        if config:
            cfg.update(config)
        return CaptureEngineSupervisor(
            cfg,
            specs=specs or [SPECS["metasploit"]],
            proc_factory=procs or _ProcRecorder(),
            which=_which_factory(installed),
            clock=clock or _Clock(),
        )

    def test_eval_sleep_is_bounded_and_restart_safe(self):
        default = f"sleep {int(METASPLOIT_SLEEP_DEFAULT)}"
        self.assertEqual(metasploit_script({}), f"workspace -a loki; {default}")
        clamped = metasploit_script({"eval": "workspace -a loki; sleep 2147483647"})
        self.assertEqual(clamped, f"workspace -a loki; sleep {int(METASPLOIT_SLEEP_MAX)}")
        for raw in (
            "workspace -a loki; sleep 0",
            "workspace -a loki; sleep -5",
            "workspace -a loki; sleep",
            "workspace -a loki;",
        ):
            self.assertEqual(metasploit_script({"eval": raw}), f"workspace -a loki; {default}", raw)
        # a short explicit window is kept; a quoted semicolon stays inside its command
        self.assertEqual(metasploit_script({"eval": "use x; sleep 30"}), "use x; sleep 30")
        self.assertEqual(
            metasploit_script({"eval": 'set X "a;b"; sleep 30'}), 'set X "a;b"; sleep 30'
        )
        appended = metasploit_script({"eval": "use auxiliary/scanner/ssh/ssh_login"})
        self.assertEqual(appended, f"use auxiliary/scanner/ssh/ssh_login; {default}")

    def test_eval_split_mirrors_msfconsole_backslash_escaping(self):
        # msfconsole -x splits like Console#split_commands: ';' outside quotes,
        # with a backslash escaping the next char so "\;" never splits.
        self.assertEqual(
            metasploit_script({"eval": "use x\\;y; sleep 30"}), "use x\\;y; sleep 30"
        )
        self.assertEqual(
            metasploit_script({"eval": "use x\\;y"}),
            f"use x\\;y; sleep {int(METASPLOIT_SLEEP_DEFAULT)}",
        )
        # a real trailing sleep after an escaped semicolon is still found and clamped
        self.assertEqual(
            metasploit_script({"eval": "use x\\;y; sleep 999999999"}),
            f"use x\\;y; sleep {int(METASPLOIT_SLEEP_MAX)}",
        )
        self.assertEqual(
            metasploit_script({"eval": 'set A "x;y"; use p\\;q; sleep 10'}),
            'set A "x;y"; use p\\;q; sleep 10',
        )

    def test_spawn_command_quotes_bat_shims_on_windows_and_keeps_argv_on_posix(self):
        script = metasploit_script({})
        bat = "C:\\Program Files\\Metasploit\\bin\\msfconsole.bat"
        cmd = [bat, "-q", "-x", script]
        self.assertEqual(spawn_command(cmd, platform="posix"), cmd)  # no shell sees the eval
        wrapped = spawn_command(cmd, platform="nt", comspec="C:\\Windows\\system32\\cmd.exe")
        self.assertIsInstance(wrapped, str)
        self.assertTrue(wrapped.startswith("C:\\Windows\\system32\\cmd.exe /d /s /c \""))
        self.assertTrue(wrapped.endswith('"'))
        self.assertIn(f'"{bat}" -q -x "{script}"', wrapped)
        exe = ["C:\\Ruby\\bin\\msfconsole.exe", "-q", "-x", script]
        self.assertEqual(spawn_command(exe, platform="nt"), exe)
        # a .cmd shim takes the same cmd.exe route
        cmd_shim = ["C:\\Ruby\\bin\\msfconsole.cmd", "-q", "-x", script]
        self.assertIsInstance(spawn_command(cmd_shim, platform="nt"), str)
        # a bare name resolves through PATHEXT to the .bat shim on Windows
        with mock.patch.object(
            capture_engines_module.shutil, "which", return_value="C:\\Ruby\\bin\\msfconsole.bat"
        ):
            resolved = spawn_command(["msfconsole", "-q", "-x", script], platform="nt")
        self.assertIsInstance(resolved, str)
        self.assertIn("-x", resolved)

    @staticmethod
    def _omnibus_replica(root: Path):
        r"""The Rapid7 Windows installer layout: bin\msfconsole.bat + embedded\."""
        base = root / "Metasploit-framework"
        bin_dir = base / "bin"
        embedded = base / "embedded"
        (embedded / "bin").mkdir(parents=True)
        (embedded / "framework").mkdir(parents=True)
        bin_dir.mkdir(parents=True)
        bat = bin_dir / "msfconsole.bat"
        bat.write_text("@echo off\n", encoding="utf-8")
        script = embedded / "framework" / "msfconsole"
        script.write_text("ruby script\n", encoding="utf-8")
        ruby_exe = embedded / "bin" / "ruby.exe"
        ruby_exe.write_bytes(b"MZ")
        return bat, ruby_exe, script

    def test_omnibus_bat_shim_resolves_to_embedded_ruby_without_cmd(self):
        with tempfile.TemporaryDirectory() as td:
            bat, ruby_exe, script = self._omnibus_replica(Path(td))
            evil = 'set RHOSTS "a&b"; set P "hi!"; sleep 30'
            argv = [str(bat), "-q", "-x", evil]
            direct = spawn_command(argv, platform="nt")
            # CreateProcess argv (ruby.exe + framework script): no cmd.exe, so
            # %*, delayed expansion and %VAR% never touch the eval.
            self.assertEqual(direct, [str(ruby_exe), str(script), "-q", "-x", evil])
            self.assertIsInstance(direct, list)
            self.assertEqual(omnibus_wrapper_command(argv), direct)
            # a bare name on PATH resolves to the shim first, then to ruby.exe
            with mock.patch.object(capture_engines_module.shutil, "which", return_value=str(bat)):
                self.assertEqual(
                    spawn_command(["msfconsole", "-q", "-x", evil], platform="nt"), direct
                )
            # no embedded ruby.exe: not the omnibus layout, cmd.exe wrapping stays
            ruby_exe.unlink()
            fallback = spawn_command(argv, platform="nt", comspec="C:\\Windows\\system32\\cmd.exe")
            self.assertIsInstance(fallback, str)
            self.assertIn('cmd.exe /d /s /c "', fallback)
            self.assertIsNone(omnibus_wrapper_command(argv))
            # the else-branch embedded\bin\msfconsole script is honoured too
            script.unlink()
            ruby_exe.write_bytes(b"MZ")
            alt = Path(td) / "Metasploit-framework" / "embedded" / "bin" / "msfconsole"
            alt.write_text("ruby script\n", encoding="utf-8")
            self.assertEqual(
                spawn_command(argv, platform="nt"),
                [str(ruby_exe), str(alt), "-q", "-x", evil],
            )

    def test_omnibus_spawn_env_mirrors_bat_wrapper(self):
        with tempfile.TemporaryDirectory() as td:
            bat, ruby_exe, script = self._omnibus_replica(Path(td))
            command = spawn_command([str(bat), "-q", "-x", "sleep 1"], platform="nt")
            base = {
                "PATH": "/usr/bin",
                "GEM_HOME": "/home/u/.gem",
                "GEM_PATH": "/gems",
                "RUBY_ENGINE": "ruby",
                "KEEP": "1",
            }
            env = spawn_env(command, base=base)
            self.assertEqual(env["PATH"], str(ruby_exe.parent) + os.pathsep + "/usr/bin")
            self.assertEqual(env["KEEP"], "1")
            for key in ("GEM_HOME", "GEM_PATH", "RUBY_ENGINE"):
                self.assertNotIn(key, env)
            self.assertEqual(base["PATH"], "/usr/bin")  # caller's env is not mutated
            self.assertIn("GEM_HOME", base)
            # everything else launches with the inherited environment
            self.assertIsNone(spawn_env(["/usr/bin/msfconsole", "-q"]))
            self.assertIsNone(spawn_env("C:\\Windows\\cmd.exe /d /s /c \"x\""))

    def test_launch_passes_omnibus_env_only_for_direct_ruby(self):
        with tempfile.TemporaryDirectory() as td:
            bat, ruby_exe, script = self._omnibus_replica(Path(td))
            command = [str(ruby_exe), str(script), "-q", "-x", "sleep 1"]
            procs = _ProcRecorder()
            sup = self._supervisor(td, {"msfconsole"}, procs)
            with mock.patch.object(
                capture_engines_module, "spawn_command", return_value=command
            ), mock.patch.dict(os.environ, {"GEM_HOME": "/opt/ruby/gems"}):
                sup.start()
            kwargs = procs.procs[0].kwargs
            self.assertIn("env", kwargs)
            self.assertEqual(kwargs["env"]["PATH"].split(os.pathsep)[0], str(ruby_exe.parent))
            self.assertTrue(kwargs["env"]["PATH"].endswith(os.environ["PATH"]))
            self.assertNotIn("GEM_HOME", {key.upper() for key in kwargs["env"]})
            sup.stop()

    @unittest.skipUnless(os.name == "nt", "cmd.exe round-trip only runs on Windows")
    def test_windows_cmd_fallback_bat_round_trips_eval_through_real_cmd(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "dump_argv.py").write_text(
                "import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8"
            )
            bat = root / "msfconsole.bat"
            bat.write_text(
                f'@echo off\r\n"{sys.executable}" "%~dp0dump_argv.py" %*\r\n', encoding="utf-8"
            )
            for script in (metasploit_script({}), 'set X "a;b"; sleep 30'):
                wrapped = spawn_command([str(bat), "-q", "-x", script], platform="nt")
                self.assertIsInstance(wrapped, str)  # non-omnibus shim -> cmd /d /s /c
                out = subprocess.run(
                    wrapped, stdin=subprocess.DEVNULL, capture_output=True, timeout=30
                )
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertEqual(
                    json.loads(out.stdout.decode("utf-8").strip()), ["-q", "-x", script]
                )

    @unittest.skipUnless(os.name == "nt", "embedded-ruby replica only runs on Windows")
    def test_windows_omnibus_replica_round_trips_eval_without_cmd(self):
        with tempfile.TemporaryDirectory() as td:
            bat, ruby_exe, script = self._omnibus_replica(Path(td))
            import shutil as _shutil

            py_dir = Path(sys.executable).parent
            try:
                ruby_exe.unlink()
                _shutil.copy2(sys.executable, ruby_exe)
                dlls = list(py_dir.glob("python3*.dll")) + list(py_dir.glob("vcruntime140*.dll"))
                for dll in dlls:
                    _shutil.copy2(dll, ruby_exe.parent / dll.name)
            except OSError as exc:
                self.skipTest(f"cannot copy the interpreter into the replica: {exc}")
            script.write_text(
                "import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8"
            )
            evil = 'set RHOSTS "a&b|c>d<e^f(g)"; set P "hi! %PATH%"; sleep 30'
            wrapped = spawn_command([str(bat), "-q", "-x", evil], platform="nt")
            self.assertIsInstance(wrapped, list)
            self.assertEqual(Path(wrapped[0]), ruby_exe)
            env = spawn_env(wrapped)
            self.assertIsNotNone(env)
            env = dict(env)
            env["PYTHONHOME"] = sys.base_prefix
            out = subprocess.run(
                wrapped, stdin=subprocess.DEVNULL, capture_output=True, timeout=30, env=env
            )
            self.assertEqual(out.returncode, 0, out.stderr[-400:])
            lines = out.stdout.decode("utf-8").strip().splitlines()
            self.assertEqual(json.loads(lines[-1]), ["-q", "-x", evil])

    def test_start_creates_handshakes_dir_and_launch_uses_spawn_command(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "captures"
            handshakes = run_dir / "handshakes"
            self.assertFalse(handshakes.exists())
            procs = _ProcRecorder()
            sup = CaptureEngineSupervisor(
                {"run_dir": str(run_dir), "iface": "wlan1"},
                specs=[SPECS["metasploit"]],
                proc_factory=procs,
                which=_which_factory({"msfconsole"}),
                clock=_Clock(100.0),
            )
            sup.start()
            self.assertTrue(handshakes.is_dir())
            engine = sup.state["engines"]["metasploit"]
            self.assertEqual(engine["status"], "running")
            self.assertEqual(engine["state"], "RUN")
            self.assertFalse(engine["standin"])
            self.assertTrue(engine["live"])
            self.assertEqual(engine["standin_label"], "")
            argv = ["/usr/bin/msfconsole", "-q", "-x", metasploit_script({})]
            self.assertEqual(engine["command"], argv)
            self.assertEqual(procs.procs[0].cmd, spawn_command(argv))
            self.assertNotIn("env", procs.procs[0].kwargs)  # plain argv: inherited env
            self.assertIn("running", engine["reason"].lower())
            sup.stop()

    def test_standin_is_labelled_and_never_counted_as_running(self):
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            sup = self._supervisor(td, set(), procs)
            sup.start()
            state = sup.state
            engine = state["engines"]["metasploit"]
            self.assertEqual(engine["status"], "degraded")
            self.assertEqual(engine["state"], "DEGR")
            self.assertTrue(engine["standin"])
            self.assertFalse(engine["live"])
            self.assertIn("STAND-IN", engine["standin_label"])
            self.assertTrue(engine["reason"].startswith("STAND-IN"))
            self.assertIn("not msfconsole", engine["reason"])
            self.assertEqual(procs.procs, [])
            self.assertEqual(state["summary"]["running"], 0)
            self.assertEqual(state["summary"]["degraded"], 1)
            self.assertNotIn("1 run/1", sup.status_line())
            self.assertIn("0 run/1", sup.status_line())
            json.dumps(state)
            sup.stop()

    def test_late_installed_msfconsole_is_picked_up_with_backoff_without_restart(self):
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            clock = _Clock(100.0)
            installed = set()
            sup = self._supervisor(td, installed, procs, clock)
            sup.start()
            engine = sup.state["engines"]["metasploit"]
            self.assertEqual(engine["status"], "degraded")
            self.assertEqual(engine["next_run"], 115.0)  # +15 s first probe

            sup.tick(115.0)
            engine = sup.state["engines"]["metasploit"]
            self.assertEqual(engine["status"], "degraded")
            self.assertEqual(engine["next_run"], 145.0)  # +30 s
            sup.tick(145.0)
            self.assertEqual(sup.state["engines"]["metasploit"]["next_run"], 205.0)  # +60 s
            sup.tick(205.0)
            self.assertEqual(sup.state["engines"]["metasploit"]["next_run"], 325.0)  # +120 s
            sup.tick(325.0)
            self.assertEqual(sup.state["engines"]["metasploit"]["next_run"], 565.0)  # +240 s
            sup.tick(565.0)
            self.assertEqual(sup.state["engines"]["metasploit"]["next_run"], 865.0)  # capped 300 s
            sup.tick(865.0)
            engine = sup.state["engines"]["metasploit"]
            self.assertEqual(engine["next_run"], 1165.0)  # still capped, never gives up
            self.assertEqual(procs.procs, [])

            installed.add("msfconsole")  # apt/Rapid7 installer finishes mid-run
            sup.tick(1165.0)
            engine = sup.state["engines"]["metasploit"]
            self.assertEqual(engine["status"], "running")
            self.assertFalse(engine["standin"])
            self.assertTrue(engine["live"])
            self.assertEqual(engine["command"][0], "/usr/bin/msfconsole")
            self.assertEqual(len(procs.procs), 1)
            sup.stop()

    def test_late_install_found_in_extra_dir_without_restart(self):
        from dataclasses import replace

        with tempfile.TemporaryDirectory() as td:
            extra = Path(td) / "opt-msf"
            extra.mkdir()
            spec = replace(SPECS["metasploit"], extra_dirs=(str(extra),))
            procs = _ProcRecorder()
            clock = _Clock(50.0)
            sup = self._supervisor(td, set(), procs, clock, specs=[spec])
            sup.start()
            self.assertEqual(sup.state["engines"]["metasploit"]["status"], "degraded")
            (extra / "msfconsole").write_text("#!/bin/sh\n", encoding="utf-8")
            sup.tick(65.0)  # first probe window
            engine = sup.state["engines"]["metasploit"]
            self.assertEqual(engine["status"], "running")
            self.assertEqual(engine["command"][0], str(extra / "msfconsole"))
            sup.stop()

    def test_clean_exit_recycles_without_spending_the_crash_budget(self):
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            sup = self._supervisor(td, {"msfconsole"}, procs, _Clock(100.0), config={"max_restarts": 1})
            sup.start()
            self.assertEqual(len(procs.procs), 1)
            now = 100.0
            for expected_runs in (2, 3, 4):
                procs.procs[-1].returncode = 0  # bounded keepalive sleep ran out
                now += 3700.0
                sup.tick(now)
                engine = sup.state["engines"]["metasploit"]
                self.assertEqual(engine["status"], "restarting")
                self.assertEqual(engine["restarts"], 0)
                self.assertIn("clean exit", engine["reason"])
                self.assertEqual(engine["next_run"], now + 5.0)
                sup.tick(now + 5.0)
                now += 5.0
                engine = sup.state["engines"]["metasploit"]
                self.assertEqual(engine["status"], "running")
                self.assertEqual(engine["runs"], expected_runs)
                self.assertEqual(len(procs.procs), expected_runs)
            sup.stop()

    def test_crash_exits_still_use_backoff_then_fall_back_to_standin(self):
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            sup = self._supervisor(td, {"msfconsole"}, procs, _Clock(100.0), config={"max_restarts": 1})
            sup.start()
            procs.procs[-1].returncode = 1
            sup.tick(110.0)
            engine = sup.state["engines"]["metasploit"]
            self.assertEqual(engine["status"], "restarting")
            self.assertEqual(engine["restarts"], 1)
            self.assertEqual(engine["next_run"], 115.0)
            sup.tick(115.0)
            self.assertEqual(len(procs.procs), 2)
            procs.procs[-1].returncode = 1
            sup.tick(120.0)
            engine = sup.state["engines"]["metasploit"]
            self.assertEqual(engine["status"], "degraded")
            self.assertTrue(engine["standin"])
            self.assertFalse(engine["live"])
            self.assertIn("STAND-IN", engine["reason"])
            sup.stop()

    def test_instant_clean_exit_backs_off_instead_of_hot_looping(self):
        # rc 0 after 1 s is not the bounded keepalive running out: it must
        # spend the crash budget (linear backoff, then stand-in), not recycle.
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            sup = self._supervisor(td, {"msfconsole"}, procs, _Clock(100.0), config={"max_restarts": 1})
            sup.start()
            procs.procs[-1].returncode = 0
            sup.tick(101.0)
            engine = sup.state["engines"]["metasploit"]
            self.assertEqual(engine["status"], "restarting")
            self.assertEqual(engine["restarts"], 1)
            self.assertEqual(engine["next_run"], 106.0)  # backoff 5 * attempt 1
            self.assertIn("quick exit", engine["reason"])
            self.assertNotIn("clean exit", engine["reason"])
            sup.tick(106.0)
            self.assertEqual(len(procs.procs), 2)
            procs.procs[-1].returncode = 0
            sup.tick(107.0)
            engine = sup.state["engines"]["metasploit"]
            self.assertEqual(engine["status"], "degraded")
            self.assertTrue(engine["standin"])
            self.assertFalse(engine["live"])
            self.assertEqual(sup.state["summary"]["running"], 0)
            sup.stop()

    def test_clean_exit_min_uptime_is_configurable(self):
        with tempfile.TemporaryDirectory() as td:
            procs = _ProcRecorder()
            sup = self._supervisor(
                td, {"msfconsole"}, procs, _Clock(100.0),
                config={"max_restarts": 1, "clean_exit_min_uptime": 1.0},
            )
            sup.start()
            procs.procs[-1].returncode = 0
            sup.tick(102.0)  # 2 s uptime >= 1 s: planned recycle, budget untouched
            engine = sup.state["engines"]["metasploit"]
            self.assertEqual(engine["status"], "restarting")
            self.assertEqual(engine["restarts"], 0)
            self.assertEqual(engine["next_run"], 107.0)
            self.assertIn("recycling after clean exit", engine["reason"])
            sup.stop()


class CrackSurfacingTests(unittest.TestCase):
    WPA_LINE = "WPA*02*x*aa:bb:cc:dd:ee:ff*11:22:33:44:55:66*436166654e6574*6c61747465*x\n"

    def test_bettercap_eval_writes_quoted_pcap_inside_handshakes_dir(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "captures"
            handshakes = run_dir / "handshakes"
            procs = _ProcRecorder()
            sup = CaptureEngineSupervisor(
                {"run_dir": str(run_dir), "iface": "wlan7"},
                specs=[SPECS["bettercap"]],
                proc_factory=procs,
                which=_which_factory({"bettercap"}),
                clock=_Clock(10.0),
            )
            self.assertFalse(handshakes.exists())
            sup.start()
            self.assertTrue(handshakes.is_dir())
            cmd = procs.procs[0].cmd
            self.assertEqual(cmd[:4], ["/usr/bin/bettercap", "-iface", "wlan7", "-eval"])
            self.assertIn(
                f'set wifi.handshakes.file "{handshakes / "bettercap.pcap"}"', cmd[-1]
            )
            self.assertTrue(cmd[-1].endswith("wifi.recon on; net.probe on; events.stream off; ticker on"))
            sup.stop()

    def test_cracks_surface_in_state_and_summary_with_brain_key(self):
        with tempfile.TemporaryDirectory() as td:
            paths = resolve_paths({"run_dir": td})
            handshakes = paths["handshakes"]
            handshakes.mkdir(parents=True, exist_ok=True)
            (handshakes / "hashcat.potfile").write_text(self.WPA_LINE, encoding="utf-8")
            (handshakes / "wpa-sec.cracked.potfile").write_text(
                "aa:bb:cc:dd:ee:ff:11:22:33:44:55:66:CafeNet:latte\n"
                "aa:bb:cc:dd:ee:ff:11:22:33:44:55:66:OtherNet:hunter2\n",
                encoding="utf-8",
            )
            sup = CaptureEngineSupervisor(
                {"run_dir": td},
                specs=[SPECS["metasploit"]],
                proc_factory=_ProcRecorder(),
                which=_which_factory(set()),
                clock=_Clock(1.0),
            )
            state = sup.state
            cracks = state["cracks"]
            self.assertEqual(cracks, state["summary"]["cracks"])
            self.assertEqual(state["summary"]["crack_count"], 2)
            self.assertEqual({c["key"] for c in cracks}, {"CafeNet|latte", "OtherNet|hunter2"})
            for crack in cracks:
                # exactly the key the A2C brain dedupes on
                self.assertEqual(crack["key"], f"{crack.get('ssid', '')}|{crack.get('passwd', '')}")
            json.dumps(state)


class MetasploitQueueTests(unittest.TestCase):
    WPA_LINE = CrackSurfacingTests.WPA_LINE

    def _supervisor(self, td):
        return CaptureEngineSupervisor(
            {"run_dir": td},
            specs=[SPECS["metasploit"]],
            proc_factory=_ProcRecorder(),
            which=_which_factory(set()),
            clock=_Clock(1.0),
        )

    def test_events_carry_source_crack_key_paths_and_timestamp(self):
        with tempfile.TemporaryDirectory() as td:
            paths = resolve_paths({"run_dir": td})
            handshakes = paths["handshakes"]
            handshakes.mkdir(parents=True, exist_ok=True)
            pcap = handshakes / "bettercap.pcap"
            pcap.write_bytes(b"pcapdata")
            paths["pmkid"].write_bytes(b"WPA*02*...")
            (handshakes / "hashcat.potfile").write_text(self.WPA_LINE, encoding="utf-8")

            sup = self._supervisor(td)
            state = sup.state
            queue = state["metasploit_queue"]
            by_id = {event["id"]: event for event in queue}
            self.assertEqual(set(by_id), {"handshake:bettercap.pcap", "crack:CafeNet|latte"})

            handshake = by_id["handshake:bettercap.pcap"]
            self.assertEqual(handshake["kind"], "handshake")
            self.assertEqual(handshake["source"], "bettercap")
            self.assertEqual(handshake["source_engine"], "bettercap")
            self.assertFalse(handshake["standin"])
            self.assertEqual(handshake["crack_key"], "")
            self.assertEqual(handshake["pcap"], str(pcap))
            self.assertEqual(handshake["hccapx"], str(paths["pmkid"]))
            self.assertGreater(handshake["timestamp"], 0)

            crack = by_id["crack:CafeNet|latte"]
            self.assertEqual(crack["kind"], "crack")
            self.assertEqual(crack["source"], "hashcat")
            self.assertEqual(crack["source_engine"], "hashcat")
            self.assertEqual(crack["crack_key"], "CafeNet|latte")
            self.assertEqual(crack["ssid"], "CafeNet")
            self.assertEqual(crack["passwd"], "latte")
            self.assertEqual(crack["pcap"], str(pcap))
            self.assertEqual(crack["hccapx"], str(paths["pmkid"]))
            self.assertGreater(crack["timestamp"], 0)

            queue_file = handshakes / METASPLOIT_QUEUE_FILE
            self.assertEqual(state["metasploit_queue_file"], str(queue_file))
            payload = json.loads(queue_file.read_text(encoding="utf-8"))
            self.assertEqual(payload["events"], queue)
            self.assertEqual(payload["count"], len(queue))
            json.dumps(state)

    def test_queue_is_idempotent_and_new_cracks_append_once(self):
        with tempfile.TemporaryDirectory() as td:
            paths = resolve_paths({"run_dir": td})
            handshakes = paths["handshakes"]
            handshakes.mkdir(parents=True, exist_ok=True)
            potfile = handshakes / "hashcat.potfile"
            potfile.write_text(self.WPA_LINE, encoding="utf-8")
            sup = self._supervisor(td)
            first = sup.state["metasploit_queue"]
            self.assertEqual([e["id"] for e in first], ["crack:CafeNet|latte"])
            for _ in range(3):
                self.assertEqual(sup.state["metasploit_queue"], first)

            # the same crack written by a second potfile never doubles the event
            (handshakes / "wpa-sec.cracked.potfile").write_text(
                "aa:bb:cc:dd:ee:ff:11:22:33:44:55:66:CafeNet:latte\n", encoding="utf-8"
            )
            after_dup = sup.state["metasploit_queue"]
            self.assertEqual([e["id"] for e in after_dup], ["crack:CafeNet|latte"])

            with open(potfile, "a", encoding="utf-8") as handle:
                handle.write(
                    "WPA*02*y*aa:bb:cc:dd:ee:ff*11:22:33:44:55:66*4f746865724e6574*68756e74657232*x\n"
                )
            grown = sup.state["metasploit_queue"]
            self.assertEqual(
                sorted(e["id"] for e in grown),
                ["crack:CafeNet|latte", "crack:OtherNet|hunter2"],
            )
            self.assertEqual(len(grown), 2)

    def test_queue_scan_is_cached_between_file_changes(self):
        with tempfile.TemporaryDirectory() as td:
            paths = resolve_paths({"run_dir": td})
            handshakes = paths["handshakes"]
            handshakes.mkdir(parents=True, exist_ok=True)
            (handshakes / "bettercap.pcap").write_bytes(b"x")
            sup = self._supervisor(td)
            real = capture_engines_module.collect_metasploit_events
            with mock.patch.object(capture_engines_module, "collect_metasploit_events", wraps=real) as spy:
                first = sup.state["metasploit_queue"]
                second = sup.state["metasploit_queue"]
                self.assertEqual(first, second)
                self.assertEqual(spy.call_count, 1)  # unchanged stats: no re-parse
                (handshakes / "hashcat.potfile").write_text(self.WPA_LINE, encoding="utf-8")
                third = sup.state["metasploit_queue"]
                self.assertEqual(spy.call_count, 2)
                self.assertEqual(len(third), 2)

    def test_pcap_and_potfile_sources_map_to_engines(self):
        self.assertEqual(pcap_source("bettercap.pcap"), ("bettercap", False))
        self.assertEqual(pcap_source("bettercap-standin.pcap"), ("bettercap", True))
        self.assertEqual(pcap_source("wifite2-01.cap"), ("wifite2", False))
        self.assertEqual(pcap_source("wifite-standin.cap"), ("wifite2", True))
        self.assertEqual(pcap_source("airodump-01.cap"), ("airodump", False))
        self.assertEqual(pcap_source("mimikatz-loot.pcap"), ("mimikatz", False))
        self.assertEqual(potfile_source("hashcat.potfile"), "hashcat")
        self.assertEqual(potfile_source("wpa-sec.cracked.potfile"), "wpa_sec")
        self.assertEqual(potfile_source("mimikatz.potfile"), "mimikatz")
        events = collect_metasploit_events(
            {
                "handshakes": Path(tempfile.gettempdir()) / "loki-no-such-dir",
                "pmkid": Path(tempfile.gettempdir()) / "loki-no-such-22000",
                "run_dir": Path(tempfile.gettempdir()) / "loki-no-such-run",
            }
        )
        self.assertEqual(events, [])

    def test_plugin_publishes_metasploit_queue_into_shared_state(self):
        class _FakeLoki:
            def __init__(self):
                self.ui = None
                self.shared_state = {}

        with tempfile.TemporaryDirectory() as td:
            handshakes = Path(td) / "handshakes"
            handshakes.mkdir(parents=True)
            (handshakes / "bettercap.pcap").write_bytes(b"x")
            plugin = CaptureEnginesPlugin(
                {"run_dir": td, "tick_interval": 0, "iface": "wlan1", "auto_start": False}
            )
            loki = _FakeLoki()
            plugin.on_start(loki)
            self.assertIn("metasploit_queue", loki.shared_state)
            self.assertEqual(
                [e["id"] for e in loki.shared_state["metasploit_queue"]],
                ["handshake:bettercap.pcap"],
            )
            plugin.on_tick(loki.shared_state)
            self.assertEqual(len(loki.shared_state["metasploit_queue"]), 1)
            plugin.on_stop()


class MarauderPortFallbackTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows COM-port fallback")
    def test_serial_ports_prefers_esp32_vids_then_falls_back_to_all_com_ports(self):
        class _P:
            def __init__(self, device, vid=None):
                self.device = device
                self.vid = vid

        with mock.patch(
            "serial.tools.list_ports.comports",
            return_value=[_P("COM3", 0x057E), _P("COM10", 0x303A)],
        ):
            self.assertEqual(capture_engines_module.serial_ports(), ["COM10"])
        with mock.patch("serial.tools.list_ports.comports", return_value=[_P("COM3", 0x057E)]):
            self.assertEqual(capture_engines_module.serial_ports(), ["COM3"])
            self.assertEqual(capture_engines_module.marauder_port({}), "COM3")


if __name__ == "__main__":
    unittest.main()
