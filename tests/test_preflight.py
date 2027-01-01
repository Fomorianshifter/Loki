"""Tests for tools/preflight.py and tools/provision_engines.sh.

preflight.py is exercised through its CLI with a stubbed PATH (all tools
present, some absent, all absent) and in-process for the radio checks.
provision_engines.sh is run under bash with stubbed apt-get / git / pip so
the test never touches the network, the real /opt or the real /usr/local/bin.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
PREFLIGHT = TOOLS / "preflight.py"
PROVISION = TOOLS / "provision_engines.sh"

ENGINE_BINARIES = (
    "bettercap",
    "kismet",
    "wifite",
    "airgeddon",
    "airodump-ng",
    "msfconsole",
    "mimikatz",
    "marauder",
    "gpspipe",
    "hcxpcapngtool",
    "hashcat",
    "h4x-tools",
)
EXTRA_BINARIES = ("gpsd", "iw", "aircrack-ng", "airmon-ng", "reaver", "pixiewps")
ALL_BINARIES = ENGINE_BINARIES + EXTRA_BINARIES
ENGINE_NAMES = (
    "bettercap",
    "kismet",
    "wifite2",
    "airgeddon",
    "airodump",
    "metasploit",
    "mimikatz",
    "marauder",
    "gps",
    "hcxtools",
    "hashcat",
    "wpa_sec",
    "onlinehashcrack",
    "webgpsmap",
    "wigle",
    "h4x_tools",
)


def _load_preflight():
    spec = importlib.util.spec_from_file_location("loki_preflight_under_test", PREFLIGHT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


preflight = _load_preflight()


def make_stub(bin_dir: Path, name: str, body: str = "") -> Path:
    """Create an executable stub the current OS resolves through PATH."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        path = bin_dir / (name + ".cmd")
        path.write_text("@echo off\r\n" + (body or "exit /b 0\r\n"), encoding="utf-8")
    else:
        path = bin_dir / name
        path.write_text("#!/bin/sh\n" + (body or "exit 0\n"), encoding="utf-8")
        path.chmod(0o755)
    return path


# Everyday shell utilities the provision script calls; the failing-install
# test keeps only these on PATH so a host that already has the engines
# installed (the Pi after provisioning) still sees "nothing on PATH yet".
CORE_UTILITIES = (
    "awk", "cat", "chmod", "cp", "cut", "date", "dirname", "find", "grep",
    "head", "id", "ln", "ls", "mkdir", "mktemp", "rm", "sed", "tee", "tr",
)


def make_corebin(target: Path) -> Path:
    target.mkdir(parents=True, exist_ok=True)
    for name in CORE_UTILITIES:
        real = shutil.which(name)
        if not real:
            continue
        path = target / name
        path.write_text('#!/bin/sh\nexec "' + real + '" "$@"\n', encoding="utf-8")
        path.chmod(0o755)
    return target


def write_config(path: Path, api_key: str = "key-123", email: str = "loki@example.test", extra: str = "") -> Path:
    text = (
        "[plugins.capture_engines]\n"
        "enabled = true\n"
        'iface = "wlan1"\n'
        "gpsd_port = 9\n"
        "\n"
        "[plugins.capture_engines.engines.wpa_sec]\n"
        f'api_key = "{api_key}"\n'
        "\n"
        "[plugins.capture_engines.engines.onlinehashcrack]\n"
        f'email = "{email}"\n'
        "\n"
        "[plugins.capture_engines.engines.marauder]\n"
        'port = "/dev/ttyUSB0"\n'
        + extra
    )
    path.write_text(text, encoding="utf-8")
    return path


def run_preflight_cli(*args, path_dir=None, env_extra=None, timeout=60):
    env = os.environ.copy()
    for key in (
        "LOKI_PREFLIGHT_REPORT",
        "LOKI_STATE_DIR",
        "LOKI_GPSD_HOST",
        "LOKI_GPSD_PORT",
        "LOKI_WPA_SEC_API_KEY",
    ):
        env.pop(key, None)
    if path_dir is not None:
        env["PATH"] = str(path_dir)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(PREFLIGHT), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=timeout,
    )


class _TempDir(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def stub_bin(self, names, folder="bin"):
        bin_dir = self.root / folder
        bin_dir.mkdir(exist_ok=True)
        for name in names:
            make_stub(bin_dir, name)
        return bin_dir


class PreflightCliPresentTests(_TempDir):
    def setUp(self):
        super().setUp()
        self.bin = self.stub_bin(ALL_BINARIES)
        self.cfg = write_config(self.root / "config.toml")
        self.report = self.root / "state" / "nested" / "preflight.json"

    def test_all_present_every_engine_ok_and_report_matches_stdout(self):
        res = run_preflight_cli(
            "--json", "--report", str(self.report), "--config", str(self.cfg), path_dir=self.bin
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        by_name = {entry["name"]: entry for entry in data["engines"]}
        self.assertEqual(set(by_name), set(ENGINE_NAMES))
        for name in ENGINE_NAMES:
            self.assertEqual(by_name[name]["status"], "ok", f"{name}: {by_name[name]}")
        self.assertEqual(data["summary"]["ok"], 16)
        self.assertEqual(data["summary"]["missing"], 0)
        self.assertEqual(data["summary"]["unconfigured"], 0)
        self.assertEqual(data["summary"]["firmware"], 0)
        self.assertTrue(data["ok"])
        self.assertEqual(data["missing"], [])
        self.assertEqual(data["unconfigured"], [])
        self.assertEqual(data["tools_missing"], [])
        self.assertTrue(all(data["tools"].values()))
        # The binary that satisfied an engine is recorded with its PATH location.
        self.assertTrue(by_name["bettercap"]["path"].lower().endswith(("bettercap", "bettercap.cmd")))
        self.assertEqual(by_name["bettercap"]["binary"], "bettercap")
        # The report on disk is the same JSON printed by --json.
        on_disk = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(on_disk, data)
        self.assertEqual(data["report_path"], str(self.report))

    def test_strict_flag_passes_when_everything_is_ready(self):
        res = run_preflight_cli(
            "--strict", "--quiet", "--report", str(self.report), "--config", str(self.cfg), path_dir=self.bin
        )
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_table_prints_one_line_per_engine(self):
        res = run_preflight_cli(
            "--report", str(self.report), "--config", str(self.cfg), path_dir=self.bin
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        lines = res.stdout.splitlines()
        self.assertIn("ENGINE", lines[0])
        for name in ENGINE_NAMES:
            matches = [line for line in lines if line.split() and line.split()[0] == name]
            self.assertEqual(len(matches), 1, f"{name} should have exactly one table row")
        self.assertTrue(any(line.startswith("preflight: 16/16 engines ready") for line in lines))
        self.assertIn(f"report: {self.report}", res.stdout)

    def test_quiet_prints_only_the_summary_line(self):
        res = run_preflight_cli(
            "--quiet", "--report", str(self.report), "--config", str(self.cfg), path_dir=self.bin
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        lines = [line for line in res.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, res.stdout)
        self.assertTrue(lines[0].startswith("preflight: 16/16 engines ready"))
        self.assertNotIn("ENGINE", res.stdout)


class PreflightCliPartialTests(_TempDir):
    def test_some_absent_are_recorded_with_fallbacks_and_exit_zero(self):
        present = ("bettercap", "kismet", "hashcat", "gpspipe")
        self.bin = self.stub_bin(present)  # iw and the rest are absent too
        self.cfg = write_config(self.root / "config.toml", api_key="", email="loki@example.test")
        self.report = self.root / "preflight.json"
        res = run_preflight_cli(
            "--json", "--report", str(self.report), "--config", str(self.cfg), path_dir=self.bin
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        by_name = {entry["name"]: entry for entry in data["engines"]}
        for name in ("bettercap", "kismet", "hashcat", "gps", "onlinehashcrack", "webgpsmap", "wigle"):
            self.assertEqual(by_name[name]["status"], "ok", name)
        for name in ("wifite2", "airgeddon", "airodump", "metasploit", "mimikatz", "hcxtools", "h4x_tools"):
            self.assertEqual(by_name[name]["status"], "missing", name)
            self.assertTrue(by_name[name]["fallback"], name)
            self.assertEqual(by_name[name]["detail"], by_name[name]["fallback"])
        self.assertEqual(by_name["marauder"]["status"], "firmware")
        self.assertTrue(by_name["marauder"]["fallback"])
        self.assertEqual(by_name["wpa_sec"]["status"], "unconfigured")
        self.assertIn("api_key", by_name["wpa_sec"]["fallback"])
        self.assertEqual(data["summary"]["ok"], 7)
        self.assertEqual(data["summary"]["missing"], 7)
        self.assertEqual(data["summary"]["unconfigured"], 1)
        self.assertEqual(data["summary"]["firmware"], 1)
        self.assertEqual(data["summary"]["engines"], 16)
        self.assertFalse(data["ok"])
        self.assertEqual(data["missing"], ["wifite2", "airgeddon", "airodump", "metasploit", "mimikatz", "hcxtools", "h4x_tools"])
        self.assertEqual(data["unconfigured"], ["wpa_sec"])
        self.assertIsNone(data["tools"]["mimikatz"])
        self.assertIn("mimikatz", data["tools_missing"])
        self.assertTrue(data["tools"]["bettercap"])
        self.assertTrue(self.report.is_file())

    def test_all_absent_exits_zero_and_every_gap_has_a_fallback(self):
        empty = self.root / "empty-bin"
        empty.mkdir()
        self.cfg = write_config(self.root / "config.toml", api_key="", email="")
        self.report = self.root / "preflight.json"
        res = run_preflight_cli(
            "--json", "--report", str(self.report), "--config", str(self.cfg), path_dir=empty
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        by_name = {entry["name"]: entry for entry in data["engines"]}
        for name in ("bettercap", "kismet", "wifite2", "airgeddon", "airodump", "metasploit", "mimikatz", "gps", "hcxtools", "hashcat", "h4x_tools"):
            self.assertEqual(by_name[name]["status"], "missing", name)
            self.assertEqual(by_name[name]["path"], "")
            self.assertTrue(by_name[name]["fallback"], name)
        self.assertEqual(by_name["marauder"]["status"], "firmware")
        self.assertEqual(by_name["wpa_sec"]["status"], "unconfigured")
        self.assertEqual(by_name["onlinehashcrack"]["status"], "unconfigured")
        self.assertEqual(by_name["webgpsmap"]["status"], "ok")
        self.assertEqual(by_name["wigle"]["status"], "ok")
        self.assertEqual(data["summary"]["ok"], 2)
        self.assertEqual(data["summary"]["missing"], 11)
        self.assertEqual(data["summary"]["unconfigured"], 2)
        self.assertEqual(data["summary"]["firmware"], 1)
        self.assertFalse(data["ok"])
        for entry in data["engines"]:
            if entry["status"] != "ok":
                self.assertTrue(entry["fallback"], entry["name"])
        self.assertEqual(data["checks"]["interface"]["status"], "absent")
        self.assertEqual(data["checks"]["gpsd"]["status"], "unreachable")
        self.assertEqual(data["checks"]["esp32"]["status"], "absent")
        self.assertEqual(data["tools_missing"], list(data["tools"].keys()))
        self.assertTrue(self.report.is_file())

    def test_strict_flag_exits_one_when_engines_are_missing(self):
        empty = self.root / "empty-bin"
        empty.mkdir()
        self.cfg = write_config(self.root / "config.toml")
        res = run_preflight_cli(
            "--strict",
            "--quiet",
            "--report",
            str(self.root / "preflight.json"),
            "--config",
            str(self.cfg),
            path_dir=empty,
        )
        self.assertEqual(res.returncode, 1)
        self.assertIn("preflight:", res.stdout)

    def test_unwritable_report_path_still_exits_zero(self):
        empty = self.root / "empty-bin"
        empty.mkdir()
        self.cfg = write_config(self.root / "config.toml")
        res = run_preflight_cli(
            "--json",
            "--report",
            str(self.root),  # a directory: writing the file fails
            "--config",
            str(self.cfg),
            path_dir=empty,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("could not write report", res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(data["report_path"], "")
        self.assertIn("report_error", data)


class PreflightCheckTests(_TempDir):
    def test_interface_monitor_mode_is_ok(self):
        calls = []

        def run(args):
            calls.append(args)
            return 0, "Interface wlan1\n\ttype monitor\n\twiphy 0"

        res = preflight.check_interface(
            "wlan1", which=lambda name: "/usr/sbin/iw", run=run, sysfs=self.root / "sys"
        )
        self.assertEqual(res["status"], "ok")
        self.assertIn("monitor mode", res["detail"])
        self.assertEqual(calls[0][1:], ["dev", "wlan1", "info"])

    def test_interface_managed_mode_suggests_the_fix(self):
        def run(args):
            return 0, "Interface wlan1\n\ttype managed\n\twiphy 0"

        res = preflight.check_interface(
            "wlan1", which=lambda name: "/usr/sbin/iw", run=run, sysfs=self.root / "sys"
        )
        self.assertEqual(res["status"], "not-monitor")
        self.assertIn("set type monitor", res["detail"])
        self.assertTrue(res["fallback"])

    def test_interface_missing_reports_absent_with_and_without_iw(self):
        sysfs = self.root / "sys"
        (sysfs / "wlan1").mkdir(parents=True)
        res = preflight.check_interface(
            "wlan1", which=lambda name: "/usr/sbin/iw", run=lambda args: (1, "No such device"), sysfs=sysfs
        )
        self.assertEqual(res["status"], "present")
        res = preflight.check_interface(
            "wlan1", which=lambda name: None, run=lambda args: (0, ""), sysfs=sysfs
        )
        self.assertEqual(res["status"], "present")
        self.assertIn("iw is not installed", res["detail"])
        res = preflight.check_interface(
            "wlan9", which=lambda name: None, run=lambda args: (0, ""), sysfs=sysfs
        )
        self.assertEqual(res["status"], "absent")
        self.assertTrue(res["fallback"])

    def test_interface_absent_lists_interfaces_that_do_exist(self):
        sysfs = self.root / "sys"
        (sysfs / "wlan0").mkdir(parents=True)
        (sysfs / "eth0").mkdir()
        res = preflight.check_interface(
            "wlan1", which=lambda name: "/usr/sbin/iw", run=lambda args: (1, "No such device"), sysfs=sysfs
        )
        self.assertEqual(res["status"], "absent")
        self.assertEqual(res["present"], ["eth0", "wlan0"])
        self.assertIn("present: eth0, wlan0", res["detail"])
        res = preflight.check_interface(
            "wlan1", which=lambda name: None, run=lambda args: (0, ""), sysfs=sysfs
        )
        self.assertEqual(res["status"], "absent")
        self.assertIn("present: eth0, wlan0", res["detail"])

    def test_gpsd_reachable_and_unreachable(self):
        closed = []

        class _Conn:
            def close(self):
                closed.append(True)

        res = preflight.check_gpsd("127.0.0.1", 2947, connect=lambda addr, timeout=0: _Conn())
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["port"], 2947)
        self.assertTrue(closed)

        def refuse(addr, timeout=0):
            raise ConnectionRefusedError(111, "Connection refused")

        res = preflight.check_gpsd("127.0.0.1", 2947, connect=refuse)
        self.assertEqual(res["status"], "unreachable")
        self.assertIn("2947", res["detail"])
        self.assertTrue(res["fallback"])

    def test_esp32_port_and_glob_fallback(self):
        res = preflight.check_esp32(
            "/dev/ttyUSB0", exists=lambda port: True, globber=lambda pattern: []
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["devices"], ["/dev/ttyUSB0"])
        res = preflight.check_esp32(
            "/dev/ttyUSB0",
            exists=lambda port: False,
            globber=lambda pattern: ["/dev/ttyACM0"] if "ACM" in pattern else [],
        )
        self.assertEqual(res["status"], "ok")
        self.assertIn("/dev/ttyACM0", res["detail"])
        res = preflight.check_esp32(
            "/dev/ttyUSB0", exists=lambda port: False, globber=lambda pattern: []
        )
        self.assertEqual(res["status"], "absent")
        self.assertTrue(res["fallback"])

    def test_config_values_reach_the_report(self):
        cfg = self.root / "custom.toml"
        cfg.write_text(
            "[plugins.capture_engines]\n"
            'iface = "wlan0"\n'
            'gpsd_host = "10.0.0.5"\n'
            "gpsd_port = 2999\n"
            "[plugins.capture_engines.engines.kismet]\n"
            'iface = "wlan2"\n'
            "[plugins.capture_engines.engines.marauder]\n"
            'port = "/dev/ttyACM0"\n'
            "[plugins.capture_engines.engines.wpa_sec]\n"
            'api_key = "secret"\n'
            "[plugins.capture_engines.engines.onlinehashcrack]\n"
            'email = "pi@example.test"\n',
            encoding="utf-8",
        )
        report = preflight.collect(
            config_path=cfg,
            which=lambda name: None,
            run=lambda args: (0, ""),
            connect=lambda addr, timeout=0: (_ for _ in ()).throw(ConnectionRefusedError("refused")),
            exists=lambda port: False,
            globber=lambda pattern: [],
            sysfs=self.root / "sys",
        )
        self.assertTrue(report["config_found"])
        self.assertEqual(report["checks"]["interface"]["name"], "wlan0")
        self.assertEqual(report["checks"]["kismet_interface"]["name"], "wlan2")
        self.assertEqual(report["checks"]["gpsd"]["host"], "10.0.0.5")
        self.assertEqual(report["checks"]["gpsd"]["port"], 2999)
        self.assertEqual(report["checks"]["esp32"]["port"], "/dev/ttyACM0")
        by_name = {entry["name"]: entry for entry in report["engines"]}
        self.assertEqual(by_name["wpa_sec"]["status"], "ok")
        self.assertEqual(by_name["onlinehashcrack"]["status"], "ok")

    def test_missing_config_falls_back_to_defaults(self):
        report = preflight.collect(
            config_path=self.root / "absent.toml",
            which=lambda name: None,
            run=lambda args: (0, ""),
            connect=lambda addr, timeout=0: (_ for _ in ()).throw(ConnectionRefusedError("refused")),
            exists=lambda port: False,
            globber=lambda pattern: [],
            sysfs=self.root / "sys",
        )
        self.assertFalse(report["config_found"])
        self.assertEqual(report["checks"]["interface"]["name"], "wlan1")
        self.assertEqual(report["checks"]["gpsd"]["host"], "127.0.0.1")
        self.assertEqual(report["checks"]["gpsd"]["port"], 2947)
        self.assertEqual(report["checks"]["esp32"]["port"], "/dev/ttyUSB0")
        self.assertNotIn("kismet_interface", report["checks"])

    def test_disabled_engine_is_reported_disabled(self):
        cfg = self.root / "disabled.toml"
        write_config(
            cfg,
            extra="[plugins.capture_engines.engines.hashcat]\nenabled = false\n",
        )
        report = preflight.collect(
            config_path=cfg,
            which=lambda name: None,
            run=lambda args: (0, ""),
            connect=lambda addr, timeout=0: (_ for _ in ()).throw(ConnectionRefusedError("refused")),
            exists=lambda port: False,
            globber=lambda pattern: [],
            sysfs=self.root / "sys",
        )
        by_name = {entry["name"]: entry for entry in report["engines"]}
        self.assertEqual(by_name["hashcat"]["status"], "disabled")
        self.assertEqual(report["summary"]["disabled"], 1)
        self.assertNotIn("hashcat", report["missing"])

    def test_engine_registry_from_plugin_is_covered(self):
        try:
            import plugins.capture_engines as capture_engines
        except Exception as exc:  # pragma: no cover - plugin missing in isolation
            self.skipTest(f"plugins.capture_engines not importable: {exc}")
        report = preflight.collect(
            config_path=self.root / "absent.toml",
            which=lambda name: None,
            run=lambda args: (0, ""),
            connect=lambda addr, timeout=0: (_ for _ in ()).throw(ConnectionRefusedError("refused")),
            exists=lambda port: False,
            globber=lambda pattern: [],
            sysfs=self.root / "sys",
        )
        by_name = {entry["name"]: entry for entry in report["engines"]}
        for spec in capture_engines.ENGINES:
            self.assertIn(spec.name, by_name)
            # The plugin's one-step fix command is carried into the report.
            fix = getattr(spec, "fix_cmd", "")
            if fix:
                self.assertEqual(by_name[spec.name].get("fix_cmd"), fix)

    def test_write_report_is_atomic_and_leaves_no_tmp_file(self):
        target = self.root / "deep" / "dir" / "preflight.json"
        report = {"version": 1, "ok": True}
        preflight.write_report(report, target)
        preflight.write_report({"version": 1, "ok": False}, target)
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"version": 1, "ok": False})
        leftovers = [p.name for p in target.parent.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])
        self.assertTrue(target.read_text(encoding="utf-8").endswith("\n"))


BASH = shutil.which("bash")


@unittest.skipUnless(BASH, "bash is required to run tools/provision_engines.sh")
class MimikatzClonePreflightTests(_TempDir):
    """preflight sees the gentilkiwi/mimikatz git clone (x64/mimikatz.exe)."""

    def _clone(self, exe=True):
        clone = self.root / "loki" / "mimikatz"
        (clone / "mimikatz").mkdir(parents=True)
        (clone / "mimikatz.sln").write_text("sln", encoding="utf-8")
        (clone / "mimikatz" / "mimikatz.c").write_text("src", encoding="utf-8")
        (clone / ".git").mkdir()
        (clone / ".git" / "config").write_text(
            '[remote "origin"]\n\turl = https://github.com/gentilkiwi/mimikatz.git\n',
            encoding="utf-8",
        )
        if exe:
            (clone / "x64").mkdir()
            (clone / "x64" / "mimikatz.exe").write_bytes(b"MZ")
        return clone

    def _config(self, clone_root):
        cfg = self.root / "config.toml"
        write_config(
            cfg,
            extra=(
                "[plugins.capture_engines.engines.mimikatz]\n"
                f'clone_dir = "{clone_root.as_posix()}"\n'
                'wine = "/usr/bin/wine64"\n'
            ),
        )
        return cfg

    def _collect(self, cfg):
        return preflight.collect(
            config_path=cfg,
            which=lambda name: None,
            run=lambda args: (0, ""),
            connect=lambda addr, timeout=0: (_ for _ in ()).throw(
                ConnectionRefusedError("refused")
            ),
            exists=lambda port: False,
            globber=lambda pattern: [],
            sysfs=self.root / "sys",
        )

    def test_preflight_finds_the_clone_exe_and_lists_it_under_tools(self):
        clone = self._clone()
        report = self._collect(self._config(clone.parent))
        entry = {e["name"]: e for e in report["engines"]}["mimikatz"]
        exe = clone / "x64" / "mimikatz.exe"
        self.assertEqual(entry["status"], "ok")
        self.assertEqual(entry["binary"], "mimikatz.exe")
        self.assertEqual(entry["path"], str(exe))
        self.assertNotIn("mimikatz", report["missing"])
        self.assertEqual(report["tools"]["mimikatz"], str(exe))

    def test_preflight_source_only_clone_shows_in_the_missing_detail(self):
        clone = self._clone(exe=False)
        report = self._collect(self._config(clone.parent))
        entry = {e["name"]: e for e in report["engines"]}["mimikatz"]
        self.assertEqual(entry["status"], "missing")
        self.assertIn("clone", entry["detail"])
        self.assertIn("source only", entry["detail"])
        self.assertIn("mimikatz", report["missing"])


class ProvisionScriptTests(_TempDir):
    """Run the provisioning script with stubbed apt-get, dpkg-query, git, pip."""

    def setUp(self):
        super().setUp()
        self.stub = self.root / "stubs"
        self.tools = self.stub_bin(ALL_BINARIES, folder="toolbin")
        self.localbin = self.root / "localbin"
        self.opt = self.root / "opt"
        self.state = self.root / "state"
        self.log = self.root / "calls.log"
        self.cfg = write_config(self.root / "config.toml")
        self.report = self.state / "preflight.json"
        self._write_stubs()

    def _write_stubs(self):
        self.stub.mkdir(parents=True, exist_ok=True)
        log = self.log.as_posix()
        self._stub("apt-get", f'echo "apt-get $DEBIAN_FRONTEND $*" >> "{log}"\nexit 0')
        self._stub("dpkg-query", f'echo "dpkg-query $*" >> "{log}"\nexit 1')
        self._stub(
            "git",
            'echo "git $*" >> "' + log + '"\n'
            'if [ "$1" = "clone" ]; then\n'
            '  for last in "$@"; do :; done\n'
            '  mkdir -p "$last/.git"\n'
            '  case "$last" in\n'
            '    *wifite2) printf "#!/bin/sh\\nexit 0\\n" > "$last/wifite.py" ;;\n'
            '    *airgeddon) printf "#!/bin/sh\\nexit 0\\n" > "$last/airgeddon.sh" ;;\n'
            '    *h4x-tools) mkdir -p "$last/tools"; printf "print(1)\\n" > "$last/h4xtools.py"; printf "# base\\n" > "$last/tools/base.py" ;;\n'
            '  esac\n'
            '  chmod +x "$last"/Wifite.py "$last"/airgeddon.sh 2>/dev/null || true\n'
            'fi\n'
            'exit 0',
        )
        self._stub(
            "apt-cache",
            'echo "apt-cache $*" >> "' + log + '"\n'
            'if [ "$1" = "policy" ] && [ "$2" = "kismet" ]; then\n'
            '  if [ -n "${LOKI_TEST_KISMET_AVAILABLE:-}" ] || [ -f "$LOKI_APT_SOURCES_DIR/kismet.list" ]; then\n'
            '    echo "kismet:"; echo "  Installed: (none)"; echo "  Candidate: 2026-10-R1"\n'
            '  else\n'
            '    echo "N: Unable to locate package kismet"\n'
            '  fi\n'
            'fi\n'
            'exit 0',
        )
        self._stub(
            "curl",
            'echo "curl $*" >> "' + log + '"\n'
            'out=""; prev=""\n'
            'for a in "$@"; do [ "$prev" = "-o" ] && out="$a"; prev="$a"; done\n'
            '[ -n "${LOKI_TEST_CURL_FAIL:-}" ] && exit 22\n'
            '[ -n "$out" ] && printf "FAKE KISMET KEY\\n" > "$out"\n'
            'exit 0',
        )
        self._stub(
            "gpg",
            'echo "gpg $*" >> "' + log + '"\n'
            'out=""; prev=""; last=""\n'
            'for a in "$@"; do\n'
            '  if [ "$prev" = "-o" ]; then out="$a"; fi\n'
            '  prev="$a"; last="$a"\n'
            'done\n'
            '[ -n "$out" ] && cp "$last" "$out" 2>/dev/null\n'
            'exit 0',
        )
        # The real interpreter answers "python3 -c ..." and preflight.py;
        # pip installs are swallowed so the test stays offline.
        self._stub(
            "python3",
            'echo "python3 $*" >> "' + log + '"\n'
            'case "$1" in -c|-m) exit 0 ;; esac\n'
            'exec "$LOKI_REAL_PYTHON" "$@"',
        )

    def _stub(self, name, body):
        path = self.stub / name
        path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        path.chmod(0o755)

    def _env(self, extra_path="", env_extra=None):
        env = os.environ.copy()
        parts = [str(self.stub), str(self.tools)]
        if extra_path:
            parts.insert(0, str(extra_path))
        parts.append(env.get("PATH", ""))
        env.update(
            {
                "PATH": os.pathsep.join(parts),
                "LOKI_OPT_DIR": self.opt.as_posix(),
                "LOKI_BIN_DIR": self.localbin.as_posix(),
                "LOKI_STATE_DIR": self.state.as_posix(),
                "LOKI_PREFLIGHT_REPORT": self.report.as_posix(),
                "LOKI_CONFIG_PATH": self.cfg.as_posix(),
                "LOKI_TEST_LOG": self.log.as_posix(),
                "LOKI_NO_SUDO": "1",
                "LOKI_REAL_PYTHON": Path(sys.executable).as_posix(),
                # Never touch the real /usr/share/keyrings or /etc/apt: the
                # kismet-repo fallback writes here and is gated by a stub.
                "LOKI_APT_KEYRING_DIR": (self.root / "keyrings").as_posix(),
                "LOKI_APT_SOURCES_DIR": (self.root / "sources").as_posix(),
                "LOKI_OS_CODENAME": "trixie",
                "LOKI_TEST_KISMET_AVAILABLE": "1",
            }
        )
        for key in ("LOKI_PYTHON", "LOKI_WPA_SEC_API_KEY", "LOKI_TEST_CURL_FAIL"):
            env.pop(key, None)
        if env_extra:
            env.update(env_extra)
        return env

    def _run(self, *args, extra_path="", env_extra=None):
        return subprocess.run(
            [BASH, str(PROVISION), *args],
            capture_output=True,
            text=True,
            env=self._env(extra_path, env_extra),
            timeout=120,
        )

    def _log_lines(self):
        if not self.log.exists():
            return []
        return self.log.read_text(encoding="utf-8").splitlines()

    def _provision_calls(self):
        return [
            line
            for line in self._log_lines()
            if line.startswith(("apt-get ", "git ", "python3 -m pip install"))
        ]

    def test_provisions_installs_links_writes_report_and_is_idempotent(self):
        first = self._run()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        lines = self._log_lines()
        apt_lines = [line for line in lines if line.startswith("apt-get ")]
        self.assertTrue(apt_lines, lines)
        self.assertTrue(all(line.split()[1] == "noninteractive" for line in apt_lines), apt_lines)
        self.assertTrue(any(line.startswith("apt-get noninteractive install -y") for line in lines), lines)
        self.assertTrue(any("bettercap" in line and "wifite" in line for line in apt_lines if " install " in line), lines)
        self.assertFalse(any("hcxdumptool" in line for line in lines if " install " in line), lines)
        self.assertTrue(any("git clone --depth 1 https://github.com/kimocoder/wifite2" in line for line in lines), lines)
        self.assertTrue(any("git clone --depth 1 https://github.com/v1s1t0r1sh3r3/airgeddon" in line for line in lines), lines)
        pip_lines = [line for line in lines if line.startswith("python3 -m pip install")]
        self.assertTrue(any("qrcode" in line and "dpkt" in line for line in pip_lines), lines)
        # Idempotent steps wrote the checkout and the links where configured.
        self.assertTrue((self.opt / "wifite2" / "wifite.py").is_file())
        self.assertTrue((self.opt / "airgeddon" / "airgeddon.sh").is_file())
        self.assertTrue((self.localbin / "wifite2").exists())
        self.assertIn("wifite.py", (self.localbin / "wifite2").read_text(encoding="utf-8"))
        self.assertTrue((self.localbin / "airgeddon").exists())
        # preflight ran at the end of provisioning and wrote the JSON report.
        self.assertTrue(self.report.is_file())
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(report["summary"]["engines"], 16)
        self.assertEqual(report["summary"]["missing"], 0)
        self.assertEqual(report["summary"]["ok"], 16)
        self.assertTrue((self.state / "provision.stamp").is_file())

        # Second boot: stamp matches and every required tool is on PATH -> no
        # apt/git/pip work at all; --quiet keeps it to the single summary line.
        before = len(self._provision_calls())
        quiet = self._run("--quiet")
        self.assertEqual(quiet.returncode, 0, quiet.stdout + quiet.stderr)
        self.assertEqual(self._provision_calls()[before:], [], self._provision_calls()[before:])
        self.assertEqual(len(quiet.stdout.strip().splitlines()), 1, quiet.stdout)
        self.assertTrue(quiet.stdout.startswith("preflight:"))
        self.assertTrue(self.report.is_file())

        # --force repeats the work through the existing checkouts (pull, no clone).
        forced = self._run("--force", "--quiet")
        self.assertEqual(forced.returncode, 0, forced.stdout + forced.stderr)
        new_lines = self._provision_calls()[before:]
        self.assertTrue(any(line.startswith("apt-get noninteractive install") for line in new_lines), new_lines)
        self.assertTrue(any(line.startswith("git -C") and "pull" in line for line in new_lines), new_lines)
        self.assertFalse(any("git clone" in line for line in new_lines), new_lines)

    def test_exits_zero_and_records_fallbacks_when_installs_fail(self):
        # Offline Pi: apt and git fail, no engine binary is on PATH yet.
        empty_tools = self.root / "empty-toolbin"
        empty_tools.mkdir()
        (self.stub / "apt-get").write_text(
            '#!/bin/sh\necho "apt-get $DEBIAN_FRONTEND $*" >> "' + self.log.as_posix() + '"\nexit 100\n',
            encoding="utf-8",
        )
        (self.stub / "git").write_text(
            '#!/bin/sh\necho "git $*" >> "' + self.log.as_posix() + '"\nexit 1\n',
            encoding="utf-8",
        )
        env = self._env()
        base_path = os.environ.get("PATH", "")
        if os.name != "nt":
            base_path = str(make_corebin(self.root / "corebin"))
        env["PATH"] = os.pathsep.join([str(self.stub), str(empty_tools), base_path])
        res = subprocess.run(
            [BASH, str(PROVISION), "--quiet"],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertFalse(report["ok"])
        self.assertGreater(report["summary"]["missing"], 0)
        for entry in report["engines"]:
            if entry["status"] != "ok":
                self.assertTrue(entry["fallback"], entry["name"])
        self.assertIn("preflight:", res.stdout)
        # The stamp records the still-missing set, so the next boot inside the
        # retry window skips the failing apt run instead of hammering it.
        stamp = (self.state / "provision.stamp").read_text(encoding="utf-8")
        self.assertIn("still-missing:", stamp)
        tail = stamp.strip().split("still-missing:", 1)[1]
        self.assertIn("bettercap", tail)
        self.assertIn("mimikatz", tail)
        apt_calls = [line for line in self._log_lines() if line.startswith("apt-get")]
        again = subprocess.run(
            [BASH, str(PROVISION)],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
        )
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("already provisioned", again.stdout)
        self.assertEqual([line for line in self._log_lines() if line.startswith("apt-get")], apt_calls)

    def test_adds_kismet_repo_when_apt_has_no_kismet_candidate(self):
        # Debian 13 dropped the kismet package: with no apt candidate the
        # script adds Kismet's vendor repo (key + list) and retries the install.
        env_extra = {"LOKI_TEST_KISMET_AVAILABLE": ""}
        res = self._run("--no-git", "--no-pip", env_extra=env_extra)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        list_file = self.root / "sources" / "kismet.list"
        self.assertTrue(list_file.is_file(), res.stdout)
        line = list_file.read_text(encoding="utf-8").strip()
        match = re.match(
            r"^deb \[signed-by=(\S+)\] https://www\.kismetwireless\.net/repos/apt/release/trixie trixie main$",
            line,
        )
        self.assertIsNotNone(match, line)
        key = Path(match.group(1))
        self.assertEqual(key.parent, self.root / "keyrings")
        self.assertTrue(key.is_file(), key)
        self.assertTrue(key.read_text(encoding="utf-8").strip(), key)
        lines = self._log_lines()
        curl_at = next(i for i, text in enumerate(lines) if text.startswith("curl "))
        self.assertIn("kismet-release.gpg.key", lines[curl_at])
        self.assertTrue(
            any(
                text.startswith("apt-get noninteractive update")
                for text in lines[curl_at:]
            ),
            lines[curl_at:],
        )
        install = [text for text in lines if text.startswith("apt-get noninteractive install -y")]
        self.assertTrue(any("kismet" in text.split() for text in install), install)
        # Idempotent: --force sees the candidate now and does not re-add the repo.
        before_curls = sum(1 for text in lines if text.startswith("curl "))
        forced = self._run("--force", "--no-git", "--no-pip", env_extra=env_extra)
        self.assertEqual(forced.returncode, 0, forced.stdout + forced.stderr)
        after = self._log_lines()
        self.assertEqual(sum(1 for text in after if text.startswith("curl ")), before_curls)
        self.assertEqual(list_file.read_text(encoding="utf-8").strip(), line)

    def test_kismet_repo_not_added_when_apt_has_kismet(self):
        res = self._run("--no-git", "--no-pip")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse((self.root / "sources" / "kismet.list").exists())
        self.assertFalse(any(text.startswith(("curl ", "gpg ")) for text in self._log_lines()))

    def test_kismet_repo_fetch_failure_still_exits_zero(self):
        env_extra = {"LOKI_TEST_KISMET_AVAILABLE": "", "LOKI_TEST_CURL_FAIL": "1"}
        res = self._run("--no-git", "--no-pip", "--quiet", env_extra=env_extra)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("Kismet apt key", res.stderr)
        self.assertFalse((self.root / "sources" / "kismet.list").exists())
        self.assertTrue(self.report.is_file())
        self.assertIn("preflight:", res.stdout)

    def test_runs_without_home_like_systemd_execstartpre(self):
        # systemd system services run with no HOME (and no LOKI_STATE_DIR); the
        # state dir must still resolve through the passwd entry and exit 0.
        fake_home = self.root / "fakehome"
        self._stub(
            "getent",
            'echo "getent $*" >> "' + self.log.as_posix() + '"\n'
            'home="' + fake_home.as_posix() + '"\n'
            'if command -v cygpath >/dev/null 2>&1; then home="$(cygpath -u "$home" 2>/dev/null || echo "$home")"; fi\n'
            'echo "loki:x:1000:1000:loki:$home:/bin/bash"\n'
            'exit 0',
        )
        env = self._env(env_extra={"LOKI_STATE_DIR": "", "LOKI_PREFLIGHT_REPORT": ""})
        env.pop("HOME", None)
        # MSYS bash re-derives HOME at startup, so unset it after the shell is up.
        res = subprocess.run(
            [BASH, "-c", 'unset HOME; s="$1"; shift; source "$s"', "bash", str(PROVISION), "--no-git", "--no-pip"],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertNotIn("unbound variable", res.stderr)
        state = fake_home / ".local" / "share" / "loki"
        self.assertTrue((state / "provision.stamp").is_file(), res.stdout + res.stderr)
        self.assertTrue((state / "preflight.json").is_file())
        self.assertIn("preflight:", res.stdout)

    def test_help_documents_usage_without_touching_anything(self):
        res = self._run("--help")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("usage", res.stdout.lower())
        self.assertIn("--force", res.stdout)
        self.assertFalse(self.log.exists())
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
