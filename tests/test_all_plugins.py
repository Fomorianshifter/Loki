"""End-to-end checks for every capture engine and plugin (no missing holes)."""

from __future__ import annotations

import hashlib
import hmac
import http.server
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from plugins import _standins as standins
from plugins import capture_engines as capture_engines_module
from plugins.capture_engines import (
    ENGINES,
    CaptureEngineSupervisor,
    CaptureEnginesPlugin,
    EngineSpec,
    build_tools_snapshot,
    plugin_tool_rows,
)

SPECS = {spec.name: spec for spec in ENGINES}
ALLOWED_STATES = {"RUN", "DEGR", "HW", "OFF"}
ROOT = Path(__file__).resolve().parent.parent


class _FakeProc:
    next_pid = 4000

    def __init__(self, cmd, **kwargs):
        self.cmd = list(cmd)
        self.kwargs = kwargs
        _FakeProc.next_pid += 1
        self.pid = _FakeProc.next_pid
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.returncode = -9


class _Procs:
    def __init__(self):
        self.procs = []

    def __call__(self, cmd, **kwargs):
        proc = _FakeProc(cmd, **kwargs)
        self.procs.append(proc)
        return proc


def _which(installed):
    def which(name):
        return "/usr/bin/" + name if name in installed else None
    return which


class _Clock:
    def __init__(self, now=100.0):
        self.now = now

    def __call__(self):
        return self.now


def _supervisor(td, installed=None, procs=None, clock=None, config=None, **kwargs):
    cfg = {"run_dir": td, "iface": "wlan1", "auto_start": True}
    if config:
        cfg.update(config)
    kwargs.setdefault("serial_probe", lambda: [])
    return CaptureEngineSupervisor(
        cfg,
        proc_factory=procs or _Procs(),
        which=_which(installed or set()),
        clock=clock or _Clock(),
        **kwargs,
    )


# Synthetic 802.11 capture builder (beacon + PMKID M1 + EAPOL M2)

def _prf512(pmk, label, data):
    out = b""
    counter = 0
    while len(out) < 64:
        out += hmac.new(pmk, label + b"\x00" + data + bytes([counter]), hashlib.sha1).digest()
        counter += 1
    return out[:64]


def _build_handshake_frames(ssid=b"TestNet", psk=b"hunter2"):
    ap = bytes.fromhex("aabbccddeeff")
    sta = bytes.fromhex("112233445566")
    pmk = hashlib.pbkdf2_hmac("sha1", psk, ssid, 4096, 32)
    pmkid = hmac.new(pmk, b"PMK Name" + ap + sta, hashlib.sha1).digest()[:16]
    anonce = bytes(range(32))
    snonce = bytes(range(32, 64))
    data = min(ap, sta) + max(ap, sta) + min(anonce, snonce) + max(anonce, snonce)
    kck = _prf512(pmk, b"Pairwise key expansion", data)[:16]

    def eapol(keyinfo, nonce, keydata, mic=b"\x00" * 16):
        header = bytes([2, 3]) + struct.pack(">H", 95 + len(keydata))
        desc = (
            bytes([2]) + struct.pack(">H", keyinfo) + struct.pack(">H", 16)
            + b"\x01" + b"\x00" * 7 + nonce + b"\x00" * 16 + b"\x00" * 8 + b"\x00" * 8
            + mic + struct.pack(">H", len(keydata)) + keydata
        )
        return header + desc

    kde = bytes([0xdd, 0x14]) + b"\x00\x0f\xac\x04" + pmkid
    m1 = eapol(0x008A, anonce, kde)
    m2_zero = eapol(0x010A, snonce, b"")
    mic = hmac.new(kck, m2_zero, hashlib.sha1).digest()[:16]
    m2 = eapol(0x010A, snonce, b"", mic=mic)

    def data_frame(fc, a1, a2, a3, payload):
        header = struct.pack("<HH", fc, 0) + a1 + a2 + a3 + struct.pack("<H", 0)
        return header + b"\xaa\xaa\x03\x00\x00\x00\x88\x8e" + payload

    beacon_hdr = struct.pack("<HH", 0x0080, 0) + b"\xff" * 6 + ap + ap + struct.pack("<H", 0)
    beacon = beacon_hdr + b"\x00" * 8 + struct.pack("<HH", 100, 0x0411) + bytes([0, len(ssid)]) + ssid
    m1_frame = data_frame(0x0208, sta, ap, ap, m1)
    m2_frame = data_frame(0x0108, ap, sta, ap, m2)
    return [beacon, m1_frame, m2_frame], ap, sta, pmkid


def _write_pcap(path, frames, linktype=105):
    with open(path, "wb") as handle:
        handle.write(standins.pcap_header(linktype))
        for frame in frames:
            handle.write(standins.pcap_record(frame, 1700000000.0))


def _write_pcapng(path, frames, linktype=105):
    def block(block_type, body):
        total = 12 + len(body)
        pad = (-len(body)) % 4
        body = body + b"\x00" * pad
        total = 12 + len(body)
        return struct.pack("<II", block_type, total) + body + struct.pack("<I", total)

    shb = struct.pack("<IHHq", 0x1A2B3C4D, 1, 0, -1)
    idb = struct.pack("<HHI", linktype, 0, 65535)
    with open(path, "wb") as handle:
        handle.write(block(0x0A0D0D0A, shb))
        handle.write(block(1, idb))
        for frame in frames:
            epb = struct.pack("<IIIII", 0, 0, 0, len(frame), len(frame)) + frame
            handle.write(block(6, epb))


class RegistryAndSummaryTests(unittest.TestCase):
    def test_all_fifteen_engines_registered_with_fix_commands(self):
        expected = {
            "bettercap", "kismet", "wifite2", "airgeddon", "airodump",
            "metasploit", "mimikatz", "marauder", "gps", "hcxtools", "hashcat",
            "wpa_sec", "onlinehashcrack", "webgpsmap", "wigle", "h4x_tools",
        }
        self.assertEqual({spec.name for spec in ENGINES}, expected)
        for spec in ENGINES:
            if spec.mode != "helper":
                self.assertTrue(spec.fix_cmd, spec.name)
                self.assertIsNotNone(spec.standin, spec.name)

    def test_empty_path_has_zero_missing_zero_unconfigured_and_every_row_explained(self):
        with tempfile.TemporaryDirectory() as td:
            sup = _supervisor(td, set())
            sup.start()
            sup.tick(100.0)
            state = sup.state
            summary = state["summary"]
            self.assertEqual(summary["missing"], 0)
            self.assertEqual(summary["unconfigured"], 0)
            self.assertEqual(summary["optional"], 2)
            self.assertEqual(summary["hardware"], 1)
            self.assertEqual(state["engines"]["marauder"]["status"], "hardware")
            self.assertEqual(
                summary["running"] + summary["degraded"] + summary["hardware"], 16
            )
            for name, engine in state["engines"].items():
                self.assertNotIn(engine["status"], ("missing", "unconfigured"), name)
                self.assertIn(engine["state"], ALLOWED_STATES, name)
                self.assertTrue(engine["reason"].strip(), name)
                self.assertTrue(engine["fix"].strip(), name)
            self.assertNotIn("missing", sup.status_line().lower())
            json.dumps(state)
            sup.stop()

    def test_cloud_optional_helpers_run_local_queue_without_keys(self):
        with tempfile.TemporaryDirectory() as td:
            sup = _supervisor(td, set())
            sup.start()
            sup.tick(100.0)
            state = sup.state
            for name in ("wpa_sec", "onlinehashcrack"):
                engine = state["engines"][name]
                self.assertEqual(engine["status"], "ok")
                self.assertEqual(engine["kind"], "cloud-optional")
                self.assertEqual(engine["state"], "RUN")
                self.assertIn("local queue", engine["reason"])
                self.assertIn("optional", engine["fix"].lower())
            self.assertTrue((Path(td) / "queue" / "wpa_sec.json").exists())
            self.assertTrue((Path(td) / "queue" / "onlinehashcrack.json").exists())
            sup.stop()

    def test_wigle_and_webgpsmap_helper_kinds_are_ok(self):
        with tempfile.TemporaryDirectory() as td:
            sup = _supervisor(td, set())
            sup.start()
            sup.tick(100.0)
            state = sup.state
            self.assertEqual(state["engines"]["wigle"]["kind"], "helper")
            self.assertEqual(state["engines"]["webgpsmap"]["kind"], "helper")
            self.assertEqual(state["engines"]["wigle"]["status"], "ok")
            self.assertEqual(state["engines"]["webgpsmap"]["status"], "ok")
            sup.stop()

    def test_installed_binaries_report_running_and_no_degraded_on_pi_set(self):
        installed = {
            "bettercap", "kismet", "wifite", "airgeddon",
            "airodump-ng", "msfconsole", "mimikatz", "gpspipe", "hcxpcapngtool", "hashcat",
            "h4x-tools",
        }
        with tempfile.TemporaryDirectory() as td:
            procs = _Procs()
            sup = _supervisor(td, installed, procs=procs)
            sup.start()
            sup.tick(100.0)
            sup.tick(400.0)
            state = sup.state
            for name in ("bettercap", "kismet", "wifite2", "airgeddon", "airodump", "metasploit", "gps"):
                self.assertEqual(state["engines"][name]["status"], "running", name)
            self.assertIn(state["engines"]["mimikatz"]["status"], ("waiting", "running"))
            self.assertEqual(state["engines"]["mimikatz"]["state"], "RUN")
            self.assertIn(state["engines"]["hashcat"]["status"], ("running", "waiting"))
            self.assertEqual(state["engines"]["hashcat"]["state"], "RUN")
            helpers_status = {
                state["engines"][n]["status"]
                for n in ("wpa_sec", "onlinehashcrack", "webgpsmap", "wigle")
            }
            self.assertEqual(helpers_status, {"ok"})
            # after installer + a Marauder devboard only hardware would remain
            self.assertEqual(state["summary"]["degraded"], 0)
            self.assertEqual(state["summary"]["hardware"], 1)
            sup.stop()

    def test_missing_interface_degrades_with_clear_reason_without_crashing_procs(self):
        with tempfile.TemporaryDirectory() as td:
            net = Path(td) / "net"
            (net / "wlan0").mkdir(parents=True)
            installed = {"bettercap", "kismet", "wifite", "airgeddon",
                         "airodump-ng", "msfconsole", "mimikatz", "gpspipe", "hcxpcapngtool", "hashcat"}
            procs = _Procs()
            sup = _supervisor(td, installed, procs=procs, config={"iface": "wlan1"}, iface_dir=net)
            sup.start()
            sup.tick(100.0)
            state = sup.state
            for name in ("bettercap", "kismet", "wifite2", "airgeddon", "airodump"):
                engine = state["engines"][name]
                self.assertEqual(engine["status"], "degraded", name)
                self.assertIn("iface wlan1 not present", engine["reason"], name)
                self.assertEqual(engine["fix_command"], "ls /sys/class/net", name)
            self.assertFalse(any(p.cmd[0].endswith("bettercap") for p in procs.procs))
            self.assertEqual(state["engines"]["gps"]["status"], "running")
            sup.stop()

    def test_interface_appearing_later_launches_native_engine(self):
        with tempfile.TemporaryDirectory() as td:
            net = Path(td) / "net"
            net.mkdir(parents=True)
            procs = _Procs()
            clock = _Clock(100.0)
            sup = _supervisor(td, {"bettercap"}, procs=procs, clock=clock,
                              config={"iface": "wlan1"}, iface_dir=net)
            sup.start()
            self.assertEqual(sup.state["engines"]["bettercap"]["status"], "degraded")
            (net / "wlan1").mkdir()
            clock.now = 1000.0
            sup.tick(1000.0)
            engine = sup.state["engines"]["bettercap"]
            self.assertEqual(engine["status"], "running", engine)
            self.assertNotIn("iface_missing", engine)
            sup.stop()

    def test_restarting_engine_reason_mentions_attempt_and_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            net = Path(td) / "net"
            (net / "wlan1").mkdir(parents=True)
            procs = _Procs()
            clock = _Clock(100.0)
            sup = _supervisor(td, {"bettercap"}, procs=procs, clock=clock,
                              config={"iface": "wlan1"}, iface_dir=net)
            sup.start()
            procs.procs[0].returncode = 1
            sup.tick(101.0)
            engine = sup.state["engines"]["bettercap"]
            self.assertEqual(engine["status"], "restarting")
            self.assertIn("restarting after exit code 1", engine["reason"])
            self.assertIn("attempt 1/5", engine["reason"])
            sup.stop()

    def test_marauder_with_attached_devboard_uses_serial_standin(self):
        with tempfile.TemporaryDirectory() as td:
            port = Path(td) / "ttyUSB0"
            port.write_bytes(b"")
            sup = _supervisor(td, set(), config={"engines": {"marauder": {"port": str(port)}}})
            sup.start()
            sup.tick(100.0)
            engine = sup.state["engines"]["marauder"]
            self.assertEqual(engine["status"], "degraded")
            self.assertIn("ESP32 devboard", engine["reason"])
            self.assertIn(b"scanall", port.read_bytes())
            sup.stop()


class StandinCaptureAndCrackTests(unittest.TestCase):
    def test_pcap_to_22000_and_pure_python_crack_recovers_psk(self):
        frames, ap, sta, pmkid = _build_handshake_frames()
        with tempfile.TemporaryDirectory() as td:
            pcap = Path(td) / "cap.pcap"
            _write_pcap(pcap, frames)
            out = Path(td) / "handshakes.22000"
            info = standins.convert_captures([pcap], out)
            self.assertEqual(info["lines"], 2)
            self.assertEqual(info["pmkid"], 1)
            self.assertEqual(info["eapol"], 1)
            lines = out.read_text(encoding="utf-8").splitlines()
            self.assertIn(pmkid.hex(), lines[0])
            self.assertIn("546573744e6574", lines[0])  # "TestNet"
            entries = [standins.parse_22000(line) for line in lines]
            self.assertTrue(standins.verify_psk(entries[0], b"hunter2"))
            self.assertFalse(standins.verify_psk(entries[0], b"nope"))
            self.assertTrue(standins.verify_psk(entries[1], b"hunter2"))
            wordlist = Path(td) / "words.txt"
            wordlist.write_text("alpha\nhunter2\nomega\n", encoding="utf-8")
            potfile = Path(td) / "hashcat.potfile"
            result = standins.crack_22000(out, wordlist, potfile, deadline_seconds=20.0)
            self.assertEqual(result["hashes"], 2)
            self.assertEqual({c["passwd"] for c in result["cracked"]}, {"hunter2"})
            self.assertTrue(potfile.read_text(encoding="utf-8").strip())
            from plugins.capture_engines import parse_potfile_line
            parsed = parse_potfile_line(potfile.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(parsed["ssid"], "TestNet")
            self.assertEqual(parsed["passwd"], "hunter2")

    def test_pcapng_and_radiotap_capture_also_convert(self):
        frames, _ap, _sta, _pmkid = _build_handshake_frames()
        radiotap = b"\x00\x00\x08\x00" + b"\x00" * 4
        self.assertTrue(standins.looks_radiotap(radiotap))
        self.assertEqual(standins.strip_radiotap(radiotap + frames[1]), frames[1])
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cap.pcapng"
            _write_pcapng(path, [radiotap + frame for frame in frames], linktype=127)
            lines = standins.convert_capture_files([path])
            self.assertEqual(len(lines), 2)
            self.assertTrue(lines[0].startswith("WPA*01*"))
            self.assertTrue(lines[1].startswith("WPA*02*"))

    def test_hcxtools_standin_runs_from_supervisor_and_writes_22000(self):
        frames, _ap, _sta, _pmkid = _build_handshake_frames()
        with tempfile.TemporaryDirectory() as td:
            handshakes = Path(td) / "handshakes"
            handshakes.mkdir(parents=True, exist_ok=True)
            _write_pcap(handshakes / "sniff.pcap", frames)
            sup = _supervisor(td, set())
            sup.start()
            sup.tick(100.0)
            state = sup.state
            self.assertEqual(state["engines"]["hcxtools"]["status"], "degraded")
            self.assertIn("Python parser: 2 hash", state["engines"]["hcxtools"]["reason"])
            self.assertTrue((handshakes / "handshakes.22000").exists())
            sup.stop()

    def test_hashcat_standin_cracks_in_background_worker(self):
        frames, _ap, _sta, _pmkid = _build_handshake_frames()
        with tempfile.TemporaryDirectory() as td:
            handshakes = Path(td) / "handshakes"
            handshakes.mkdir(parents=True, exist_ok=True)
            _write_pcap(handshakes / "sniff.pcap", frames)
            wordlist = Path(td) / "words.txt"
            wordlist.write_text("alpha\nhunter2\nomega\n", encoding="utf-8")
            clock = _Clock(100.0)
            sup = _supervisor(td, set(), clock=clock, config={
                "wordlist": str(wordlist),
                "engines": {"hashcat": {"crack_slice_seconds": 0.2}},
            })
            sup.start()
            sup.tick(100.0)
            standins.convert_captures([handshakes / "sniff.pcap"], handshakes / "handshakes.22000")
            deadline = time.monotonic() + 10.0
            cracked = False
            while time.monotonic() < deadline:
                clock.now += 25.0
                sup.tick(clock.now)
                reason = sup.state["engines"]["hashcat"]["reason"]
                if "cracked" in reason.lower():
                    cracked = True
                    break
                time.sleep(0.2)
            self.assertTrue(cracked, sup.state["engines"]["hashcat"]["reason"])
            self.assertTrue(any((Path(td) / "handshakes").glob("*potfile*")))
            sup.stop()

    def test_pcap_writer_roundtrip(self):
        frames, _ap, _sta, _pmkid = _build_handshake_frames()
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "x.pcap"
            _write_pcap(path, frames[:2])
            parsed = standins.iter_frames(path)
            self.assertEqual(len(parsed), 2)
            self.assertEqual(parsed[0][0], 105)
            self.assertEqual(parsed[0][1], frames[0])


class StandinGpsAndScanTests(unittest.TestCase):
    def test_nmea_parsing(self):
        fix = standins.parse_nmea("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47")
        self.assertAlmostEqual(fix[0], 48.1173, places=3)
        self.assertAlmostEqual(fix[1], 11.5167, places=3)
        rmc = standins.parse_nmea("$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A")
        self.assertAlmostEqual(rmc[0], 48.1173, places=3)
        south = standins.parse_nmea("$GPRMC,123519,A,3352.000,S,15112.000,W,0,0,010101,,*00")
        self.assertLess(south[0], 0)
        self.assertLess(south[1], 0)
        self.assertIsNone(standins.parse_nmea("not a sentence"))

    def test_gps_reader_uses_gpsd_tcp_2947_style_stream(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        stop = threading.Event()

        def serve():
            server.settimeout(3.0)
            try:
                conn, _addr = server.accept()
            except OSError:
                return
            try:
                conn.settimeout(1.0)
                try:
                    conn.recv(256)
                except OSError:
                    pass
                conn.sendall(json.dumps({"class": "TPV", "lat": 37.7749, "lon": -122.4194}).encode() + b"\n")
                stop.wait(1.0)
            finally:
                conn.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        with tempfile.TemporaryDirectory() as td:
            track = Path(td) / "gps-track.json"
            reader = standins.GpsReader(track, host="127.0.0.1", port=port, poll=0.1)
            reader.start()
            deadline = time.monotonic() + 6.0
            stats = reader.stats()
            while time.monotonic() < deadline and not stats["fix"]:
                time.sleep(0.1)
                stats = reader.stats()
            reader.stop()
            stop.set()
            thread.join(timeout=2.0)
            server.close()
            self.assertIsNotNone(stats["fix"], stats)
            self.assertAlmostEqual(stats["fix"]["lat"], 37.7749, places=3)
            lines = [json.loads(line) for line in track.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(lines[-1]["class"], "TPV")

    def test_scan_output_parsers(self):
        self.assertEqual(
            standins.parse_iw_scan("BSS aa:bb:cc:dd:ee:ff(on wlan1)\n\tSSID: Cafe\n")[0]["ssid"], "Cafe"
        )
        self.assertEqual(standins.parse_netsh("SSID 1 : Cafe\n  Network type : Infra\n")[0]["ssid"], "Cafe")
        self.assertEqual(standins.parse_nmcli("Cafe\nMy\\:Net\n")[1]["ssid"], "My:Net")
        self.assertEqual(standins.parse_iwlist('ESSID:"Cafe"\n')[0]["ssid"], "Cafe")

    def test_scan_once_and_scan_standin_write_json(self):
        calls = []

        def runner(cmd):
            calls.append(cmd)
            return "SSID 1 : Cafe\nSSID 2 : Bar\n"

        result = standins.scan_once("wlan1", runner=runner)
        if os.name == "nt":
            self.assertEqual(result["source"], "netsh")
            self.assertEqual(len(result["networks"]), 2)
        else:
            # netsh only exists on Windows; on Linux the runner text is fed to
            # whichever of iw/nmcli/iwlist is installed (or none on a bare box).
            self.assertIn(result["source"], ("iw", "nmcli", "iwlist", "none"))
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "scan.json"
            scanner = standins.ScanStandin("wifite", out, iface="wlan1", interval=0.2)
            scanner.start()
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline and not out.exists():
                time.sleep(0.05)
            scanner.stop()
            self.assertTrue(out.exists())
            payload = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(payload["engine"], "wifite")

    def test_sniffer_on_this_platform_is_safe_and_stoppable(self):
        with tempfile.TemporaryDirectory() as td:
            sniffer = standins.Sniffer("wlan1", Path(td) / "sniff.pcap", hop=False)
            sniffer.start()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and sniffer.stats()["mode"] == "starting":
                time.sleep(0.05)
            stats = sniffer.stats()
            sniffer.stop()
            self.assertIn(stats["mode"], ("af_packet", "poll"))
            if not os.name == "posix":
                self.assertIn("AF_PACKET", stats["error"])

    def test_find_bin_falls_back_to_sbin_when_path_lacks_it(self):
        with tempfile.TemporaryDirectory() as td:
            fake = Path(td) / "iw"
            fake.write_text("#!/bin/sh\n", encoding="utf-8")
            os.chmod(fake, 0o755)
            original_which, original_dirs = standins.shutil.which, standins._SBIN_DIRS
            standins.shutil.which = lambda name: None
            standins._SBIN_DIRS = (td,)
            try:
                self.assertEqual(standins._find_bin("iw"), str(fake))
                self.assertIsNone(standins._find_bin("no-such-binary-xyz"))
            finally:
                standins.shutil.which = original_which
                standins._SBIN_DIRS = original_dirs

    def test_sniffer_monitor_sequence_brings_link_down_then_up(self):
        calls = []
        state = {"type": "managed"}

        class _P:
            stdout = ""
            stderr = ""

        def fake_run(cmd, *args, **kwargs):
            cmd = [str(c) for c in cmd]
            calls.append(cmd)
            if ("set" in cmd and "type" in cmd and "monitor" in cmd) or cmd[-2:] == ["monitor", "none"]:
                state["type"] = "monitor"
            _P.stdout = "\ttype monitor\n" if state["type"] == "monitor" else "\ttype managed\n"
            return _P()

        with tempfile.TemporaryDirectory() as td:
            sniffer = standins.Sniffer("wlan0", Path(td) / "s.pcap", hop=False)
            original_find, original_run = standins._find_bin, standins.subprocess.run
            standins._find_bin = lambda name: name
            standins.subprocess.run = fake_run
            try:
                sniffer._prepare_monitor()
            finally:
                standins._find_bin = original_find
                standins.subprocess.run = original_run
        down = ["ip", "link", "set", "dev", "wlan0", "down"]
        up = ["ip", "link", "set", "dev", "wlan0", "up"]
        self.assertIn(down, calls)
        self.assertIn(up, calls)
        down_at, up_at = calls.index(down), calls.index(up)
        self.assertLess(down_at, up_at)
        self.assertTrue(any("monitor" in c for c in calls[down_at:up_at]))
        self.assertEqual(state["type"], "monitor")
        self.assertEqual(sniffer.error, "")

    def test_sniffer_monitor_failure_restores_link_and_reports_reason(self):
        calls = []

        class _P:
            stdout = "\ttype managed\n"

        def fake_run(cmd, *args, **kwargs):
            calls.append([str(c) for c in cmd])
            return _P()

        with tempfile.TemporaryDirectory() as td:
            sniffer = standins.Sniffer("wlan0", Path(td) / "s.pcap", hop=False)
            original_find, original_run = standins._find_bin, standins.subprocess.run
            standins._find_bin = lambda name: name
            standins.subprocess.run = fake_run
            try:
                sniffer._prepare_monitor()
            finally:
                standins._find_bin = original_find
                standins.subprocess.run = original_run
        self.assertIn("could not switch wlan0 to monitor mode", sniffer.error)
        self.assertIn(["ip", "link", "set", "dev", "wlan0", "up"], calls)

    def test_standin_sniffer_detail_mentions_non_monitor_and_error(self):
        class _Fake:
            monitor = False

            def stats(self):
                return {"frames": 7, "mode": "af_packet", "error": ""}

        env = {"store": {"bettercap": _Fake()}, "name": "bettercap", "iface": "wlan1",
               "paths": {"handshakes": Path(tempfile.gettempdir()) / "loki-test-hs"}}
        detail = capture_engines_module._standin_sniffer({}, env, "x.pcap")["detail"]
        self.assertIn("7 frames captured", detail)
        self.assertIn("not monitor mode", detail)

        class _Fake2(_Fake):
            def stats(self):
                return {"frames": 0, "mode": "af_packet",
                        "error": "iw could not switch wlan1 to monitor mode"}

        env["store"] = {"bettercap": _Fake2()}
        detail = capture_engines_module._standin_sniffer({}, env, "x.pcap")["detail"]
        self.assertIn("listening for frames", detail)
        self.assertIn("could not switch", detail)


class UploadHelperTests(unittest.TestCase):
    def _server(self, captured):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                captured.append((self.path, self.headers.get("Content-Type", ""), self.rfile.read(length)))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                return None

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server, thread

    def test_stdlib_multipart_upload_and_wpa_sec_helper_with_key(self):
        captured = []
        server, thread = self._server(captured)
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/upload"
            with tempfile.TemporaryDirectory() as td:
                handshakes = Path(td) / "handshakes"
                handshakes.mkdir(parents=True, exist_ok=True)
                (handshakes / "one.pcap").write_bytes(b"pcapdata")
                sup = _supervisor(td, set(), config={
                    "engines": {"wpa_sec": {"api_key": "KEY123", "url": url}},
                })
                sup.start()
                sup.tick(100.0)
                engine = sup.state["engines"]["wpa_sec"]
                self.assertEqual(engine["status"], "ok")
                self.assertIn("uploaded", engine["reason"])
                self.assertGreaterEqual(len(captured), 1)
                bodies = b"".join(item[2] for item in captured)
                self.assertIn(b"KEY123", bodies)
                self.assertIn(b"one.pcap", bodies)
                self.assertIn(b"pcapdata", bodies)
                self.assertIn("multipart/form-data", captured[0][1])
                sup.stop()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2.0)

    def test_post_file_falls_back_to_stdlib_when_requests_import_fails(self):
        captured = []
        server, thread = self._server(captured)
        try:
            from plugins import capture_engines as ce
            url = f"http://127.0.0.1:{server.server_address[1]}/x"
            with tempfile.TemporaryDirectory() as td:
                path = Path(td) / "f.bin"
                path.write_bytes(b"abc")
                saved = __import__("sys").modules.get("requests", ...)
                __import__("sys").modules["requests"] = None
                try:
                    status, err = ce._post_file(url, {"k": "v"}, "file", path)
                finally:
                    if saved is ...:
                        __import__("sys").modules.pop("requests", None)
                    else:
                        __import__("sys").modules["requests"] = saved
                self.assertEqual(status, 200)
                self.assertEqual(err, "")
                self.assertEqual(len(captured), 1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2.0)


class SelfHealTests(unittest.TestCase):
    def test_self_heal_runs_once_in_background_and_fixes_degraded_engine(self):
        with tempfile.TemporaryDirectory() as td:
            installed = set()
            calls = []

            def heal_runner(missing):
                calls.append(list(missing))
                installed.add("bettercap")
                return "fake installer ok"

            procs = _Procs()
            clock = _Clock(100.0)
            sup = CaptureEngineSupervisor(
                {"run_dir": td, "auto_install": True},
                proc_factory=procs,
                which=lambda name: "/usr/bin/" + name if name in installed else None,
                clock=clock,
                heal_runner=heal_runner,
            )
            sup.start()
            self.assertEqual(sup.state["engines"]["bettercap"]["status"], "degraded")
            self.assertTrue(sup.wait_for_heal(3.0))
            self.assertEqual(len(calls), 1)
            self.assertIn("bettercap", calls[0])
            self.assertIn("bettercap", sup.state["self_heal"]["fixed"])
            clock.now = 200.0
            sup.tick(200.0)
            self.assertEqual(sup.state["engines"]["bettercap"]["status"], "running")
            self.assertEqual(len(procs.procs), 1)
            sup.stop()

    def test_auto_install_defaults_off_for_bare_supervisor(self):
        with tempfile.TemporaryDirectory() as td:
            sup = _supervisor(td, set())
            sup.start()
            self.assertIsNone(sup._heal_thread)
            self.assertFalse(sup.state["self_heal"]["ran"])
            sup.stop()

    def test_exploding_standin_never_raises_and_still_explains(self):
        def boom(_cfg, _env):
            raise RuntimeError("standin broke")

        spec = EngineSpec("boom", "broken standin", ("boom-binary",), "daemon",
                          standin=boom, fix_cmd="apt install boom")
        good = EngineSpec("good", "helper", (), "helper",
                          handler=lambda _c, _e: {"status": "ok", "detail": "helper ok"})
        with tempfile.TemporaryDirectory() as td:
            sup = CaptureEngineSupervisor(
                {"run_dir": td}, specs=[spec, good],
                proc_factory=_Procs(), which=_which(set()), clock=_Clock(10.0),
            )
            sup.start()
            sup.tick(10.0)
            state = sup.state
            self.assertEqual(state["engines"]["boom"]["status"], "degraded")
            self.assertIn("standin broke", state["engines"]["boom"]["reason"])
            self.assertEqual(state["engines"]["good"]["status"], "ok")
            self.assertEqual(state["summary"]["missing"], 0)
            json.dumps(state)
            sup.stop()


class ToolsSnapshotTests(unittest.TestCase):
    def _shared(self, snapshot):
        return {
            "plugins": [
                {"name": "a2c_brain", "status": "active"},
                {"name": "capture_engines", "status": "active"},
                {"name": "display-password", "status": "active"},
                {"name": "krawl_honeypot", "status": "active"},
                {"name": "loki_animation", "status": "active"},
                {"name": "themes", "status": "active"},
            ],
            "capture_engines": snapshot,
            "a2c_brain": {"current_action": "scan", "confidence": 0.5, "steps": 12,
                         "source": "capture_engines", "learning": True},
            "krawl": {"online": False, "last_error": "connection refused"},
            "loki_animation": {"stage": "adult", "level": 4, "mood": "happy"},
            "themes": {"active": "rick_and_morty", "available": ["lair", "rick_and_morty"]},
        }

    def test_tools_snapshot_lists_all_15_engines_and_6_plugins_with_reason_and_fix(self):
        with tempfile.TemporaryDirectory() as td:
            sup = _supervisor(td, set())
            sup.start()
            sup.tick(100.0)
            snapshot = sup.state
            shared = self._shared(snapshot)
            tools = build_tools_snapshot(shared, snapshot)
            items = tools["items"]
            self.assertEqual(len(items), 22)
            names = {item["name"] for item in items}
            self.assertTrue({spec.name for spec in ENGINES}.issubset(names))
            self.assertTrue({"a2c_brain", "capture_engines", "display-password",
                             "krawl_honeypot", "loki_animation", "themes"}.issubset(names))
            for item in items:
                self.assertTrue(item["reason"].strip(), item["id"])
                self.assertTrue(item["fix"].strip(), item["id"])
                self.assertIn(item["state"], ALLOWED_STATES, item["id"])
                self.assertNotIn(item["status"], ("missing", "unconfigured"), item["id"])
            self.assertEqual(tools["summary"]["missing"], 0)
            self.assertEqual(tools["summary"]["unconfigured"], 0)
            self.assertEqual(tools["summary"]["hardware"], 1)
            self.assertEqual(tools["summary"]["optional"], 2)
            json.dumps(tools)
            # plugin entries in shared_state get the same state/reason/fix fields
            for entry in shared["plugins"]:
                self.assertTrue(entry["reason"].strip())
                self.assertTrue(entry["fix"].strip())
            krawl = next(i for i in items if i["id"] == "plugin:krawl_honeypot")
            self.assertEqual(krawl["state"], "DEGR")
            self.assertIn("Krawl", krawl["reason"])
            self.assertTrue(krawl["fix_command"].startswith("curl"))
            sup.stop()

    def test_capture_plugin_publishes_tools_into_shared_state(self):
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
                self.chips[name] = text

            def remove_chip(self, name):
                self.chips.pop(name, None)

        class _FakeLoki:
            def __init__(self):
                self.ui = _FakeUI()
                self.shared_state = {"plugins": [{"name": "capture_engines", "status": "active"}]}

        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(capture_engines_module, "serial_ports", return_value=[]), \
                mock.patch.object(capture_engines_module.shutil, "which", return_value=None):
            plugin = CaptureEnginesPlugin({"run_dir": td, "tick_interval": 0, "iface": "wlan1"})
            loki = _FakeLoki()
            plugin.on_start(loki)
            shared = loki.shared_state
            self.assertIn("capture_engines", shared)
            self.assertIn("tools", shared)
            plugin.on_tick(shared)
            self.assertIn("tools", shared)
            self.assertEqual(len(shared["tools"]["items"]), 17)  # 16 engines + capture_engines plugin
            self.assertEqual(shared["tools"]["summary"]["missing"], 0)
            self.assertEqual(shared["tools"]["summary"]["unconfigured"], 0)
            self.assertEqual(shared["tools"]["summary"]["hardware"], 1)
            for item in shared["tools"]["items"]:
                self.assertTrue(item["reason"].strip())
            plugin.on_stop()
            self.assertEqual(plugin.state["summary"]["missing"], 0)

    def test_plugin_rows_for_every_state_have_nonblank_fix(self):
        rows = plugin_tool_rows({"plugins": [{"name": "mystery_plugin"}]})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "mystery_plugin")
        self.assertTrue(rows[0]["reason"].strip())
        self.assertTrue(rows[0]["fix"].strip())


class InstallerScriptTests(unittest.TestCase):
    def test_installer_covers_every_binary_with_apt_git_pip_and_command_v(self):
        script = (ROOT / "tools" / "install_capture_engines.sh").read_text(encoding="utf-8")
        # "hcxtool" does not exist in Debian 13's hcxtools package; the engine
        # only recruits hcxpcapngtool, so the check list must not demand it.
        required = ["bettercap", "hcxpcapngtool", "kismet",
                    "wifite", "airgeddon", "hashcat", "gpspipe", "gpsd", "aircrack-ng",
                    "mimikatz", "pypykatz", "kimocoder/wifite2"]
        for name in required:
            self.assertIn(name, script)
        self.assertNotIn("hcxdumptool", script)
        required_line = [l for l in script.splitlines() if l.startswith("REQUIRED_ROWS=(")][0]
        self.assertNotIn("hcxtool", required_line)
        self.assertIn("/usr/sbin", script)            # command -v finds iw/gpsd/kismet
        self.assertIn("link_bin", script)             # non-root symlinks get sudo
        self.assertIn("--disable-lmsensors", script)  # kismet source build flags
        self.assertIn("libmosquitto-dev", script)
        self.assertIn("libsqlite3-dev", script)
        self.assertIn("kismet_repo_ensure", script)            # Debian 13 dropped kismet from apt
        self.assertIn("kismetwireless.net/repos/apt", script)
        for url in ("github.com/kimocoder/wifite2", "github.com/v1s1t0r1sh3r3/airgeddon",
                    "github.com/ZerBea/hcxtools"):
            self.assertIn(url, script)
        self.assertIn("command -v", script)
        self.assertIn("REQUIRED_ROWS=(", script)
        self.assertIn("apt-get install", script)
        self.assertIn("pip install", script)
        self.assertIn("--auto", script)
        self.assertIn("capture_engines_install.json", script)
        self.assertGreaterEqual(script.count("command -v"), 5)

    def test_installer_has_valid_bash_syntax(self):
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bash not available")
        proc = subprocess.run([bash, "-n", str(ROOT / "tools" / "install_capture_engines.sh")],
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_installer_runs_auto_mode_here_and_writes_report(self):
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bash not available")
        with tempfile.TemporaryDirectory() as td:
            report = Path(td) / "report.json"
            env = dict(os.environ)
            env["LOKI_INSTALL_REPORT"] = str(report)
            env["HOME"] = td
            env["LOKI_SKIP_PIP"] = "1"
            proc = subprocess.run(
                [bash, str(ROOT / "tools" / "install_capture_engines.sh"), "--auto", "--quiet"],
                capture_output=True, text=True, timeout=120, env=env,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(report.exists(), proc.stderr)
            payload = json.loads(report.read_text(encoding="utf-8"))
            self.assertIn("installed", payload)
            self.assertIn("fallback", payload)
            self.assertIsInstance(payload["installed"], list)


if __name__ == "__main__":
    unittest.main()
