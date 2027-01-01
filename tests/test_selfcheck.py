"""Tests for tools/selfcheck.py.

The CLI is exercised through subprocess (--help, --json, -q and the exit
codes) against temporary config.toml files, and the collector in-process with
stubbed PATH lookups, process tables, interface/hardware checks and
writability probes, so no engine binary, network or real
~/.local/share/loki path is needed.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
SELFCHECK = TOOLS / "selfcheck.py"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins.a2c_brain import A2CBrainPlugin
from plugins.capture_engines import ENGINES


def _load_selfcheck():
    spec = importlib.util.spec_from_file_location("loki_selfcheck_under_test", SELFCHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


selfcheck = _load_selfcheck()

REQUIRED_TOP = {
    "version", "generated_at", "repo", "config", "engines", "engines_summary",
    "reward", "problems", "hard_failures", "warnings", "ok", "exit_code",
}
REQUIRED_UI = {
    "scene", "rotate_seconds", "rotate_seconds_zero", "start_page",
    "start_page_index", "pages", "reward_clip",
}
REQUIRED_HANDSHAKES = {"dir", "pcap", "exists", "writable", "status"}
REQUIRED_ENGINE = {
    "name", "mode", "on_path", "daemon_up", "standin", "status", "binary",
    "enabled", "counted_running", "detail",
}
REQUIRED_REWARD = {
    "available", "action", "clip", "scenario", "terms", "total", "clipped",
    "clipped_total", "breakdown_source", "residual", "breakdown_matches",
    "tick_total",
}
REQUIRED_SCENARIO = {
    "running_before", "running_after", "new_engines", "existing_cracks",
    "new_cracks", "steady_total",
}


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------

def config_text(
    registry_dir,
    *,
    scene="both",
    rotate="0",
    start_page='"scene"',
    reward_clip="10.0",
    ce_enabled="true",
    pages='["scene", "brain", "tools", "krawl"]',
    extra="",
    display=True,
    brain=True,
):
    """A config.toml whose [plugins.capture_engines] run_dir lives in a temp dir."""
    run_dir = Path(registry_dir).as_posix()
    parts = []
    if display:
        parts.append(
            "[plugins.display]\n"
            f"scene = {scene!r}\n".replace("'", '"')
            + f"rotate_seconds = {rotate}\n"
            + f"pages = {pages}\n"
            + f"start_page = {start_page}\n"
        )
    parts.append(
        "[plugins.capture_engines]\n"
        f"enabled = {ce_enabled}\n"
        "auto_start = true\n"
        'iface = "wlan1"\n'
        f"run_dir = '{run_dir}'\n"
        "restart = true\n"
        "max_restarts = 5\n"
    )
    if brain:
        parts.append(
            "[plugins.a2c_brain]\n"
            "enabled = true\n"
            "learning = true\n"
            "decision_interval = 3.0\n"
            f"reward_clip = {reward_clip}\n"
        )
    if extra:
        parts.append(extra)
    return "\n".join(parts)


def write_config(directory, text, name="config.toml"):
    path = Path(directory) / name
    path.write_text(text, encoding="utf-8")
    return path


def make_tree(td, make_handshakes=True, **kwargs):
    """Create <td>/captures[/handshakes] and a config.toml pointing at it."""
    td = Path(td)
    run_dir = td / "captures"
    run_dir.mkdir(parents=True, exist_ok=True)
    if make_handshakes:
        (run_dir / "handshakes").mkdir(parents=True, exist_ok=True)
    cfg = write_config(td, config_text(run_dir, **kwargs))
    return cfg, run_dir


def fake_which(present=()):
    """shutil.which stand-in that finds only the given binary names."""
    names = {str(name).lower() for name in present}

    def which(name):
        base = str(name).replace("\\", "/").rsplit("/", 1)[-1].lower()
        return f"/usr/bin/{base}" if base in names else None

    return which


def fake_procs(*names, main=True):
    procs = []
    pid = 1000
    for name in names:
        procs.append((pid, [f"/usr/bin/{name}"]))
        pid += 1
    if main:
        procs.append((pid, [sys.executable, "main.py"]))
    return procs


def write_proc(proc_root, pid, cmdline):
    """One /proc/<pid>/cmdline entry (NUL-separated argv, as the Linux kernel has it)."""
    entry = Path(proc_root) / str(pid)
    entry.mkdir(parents=True, exist_ok=True)
    if cmdline is not None:
        (entry / "cmdline").write_bytes(b"\0".join(part.encode() for part in cmdline) + b"\0")
    return entry


def run_collect(cfg, **overrides):
    options = dict(
        root=ROOT,
        which=fake_which(()),
        procs=[],
        process_method="injected",
        writable=lambda path: True,
        iface_available=lambda iface: True,
        hardware_present=lambda port: False,
        now=0,
    )
    options.update(overrides)
    return selfcheck.collect(str(cfg), **options)


def by_name(report):
    return {row["name"]: row for row in report["engines"]}


def terms_by_name(report):
    return {term["name"]: term["value"] for term in report["reward"]["terms"]}


def run_cli(*args, env=None, timeout=120):
    proc_env = dict(os.environ)
    if env:
        proc_env.update(env)
    return subprocess.run(
        [sys.executable, str(SELFCHECK), *args],
        cwd=str(ROOT), capture_output=True, text=True, timeout=timeout,
        env=proc_env, check=False,
    )


# ----------------------------------------------------------------------
# CLI: --help, --json, exit codes
# ----------------------------------------------------------------------

class CliTests(unittest.TestCase):
    def test_help_lists_flags_and_exit_codes(self):
        proc = run_cli("--help")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--json", proc.stdout)
        self.assertIn("--config", proc.stdout)
        self.assertIn("--action", proc.stdout)
        self.assertIn("exit codes", proc.stdout)
        self.assertIn("rotate_seconds", proc.stdout)

    def test_json_all_fine_exits_zero_and_has_engine_rows(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, run_dir = make_tree(td)
            proc = run_cli("--json", "--config", str(cfg))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(proc.stdout)  # stdout is pure JSON
            self.assertTrue(report["ok"])
            self.assertEqual(report["hard_failures"], [])
            self.assertEqual(report["exit_code"], 0)
            self.assertLessEqual(REQUIRED_TOP, set(report))
            names = [row["name"] for row in report["engines"]]
            self.assertEqual(names, [spec.name for spec in ENGINES])
            self.assertLessEqual(REQUIRED_UI, set(report["config"]["ui"]))
            self.assertEqual(report["config"]["ui"]["rotate_seconds"], 0)
            self.assertTrue(report["config"]["ui"]["rotate_seconds_zero"])
            hs = report["config"]["handshakes"]
            self.assertLessEqual(REQUIRED_HANDSHAKES, set(hs))
            self.assertEqual(hs["status"], "ok")
            self.assertTrue(hs["writable"])
            self.assertEqual(
                Path(hs["pcap"]).resolve(),
                (run_dir / "handshakes" / "bettercap.pcap").resolve(),
            )
            self.assertTrue(report["reward"]["available"])
            self.assertLessEqual(REQUIRED_REWARD, set(report["reward"]))

    def test_quiet_prints_one_summary_line(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            proc = run_cli("-q", "--config", str(cfg))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            lines = [line for line in proc.stdout.splitlines() if line.strip()]
            self.assertEqual(len(lines), 1)
            self.assertTrue(lines[0].startswith("selfcheck: OK"))

    def test_text_output_has_sections(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            proc = run_cli("--config", str(cfg))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            for needle in ("ENGINES", "UI CONFIG", "rotate_seconds", "SIMULATED REWARD TICK",
                           "TOTAL", "on_tick()", "PROBLEMS", "RESULT: OK"):
                self.assertIn(needle, proc.stdout)
            self.assertIn("bettercap", proc.stdout)
            self.assertIn("metasploit", proc.stdout)

    def test_hard_failures_exit_nonzero_and_still_emit_json(self):
        cases = {
            "rotate_seconds_nonzero": dict(rotate="30"),
            "handshakes_missing": dict(make_handshakes=False),
            "scene_typo": dict(scene="dargon"),
        }
        for expected in ("rotate_seconds_nonzero", "handshakes_missing", "scene_typo"):
            with self.subTest(expected):
                with tempfile.TemporaryDirectory() as td:
                    kwargs = dict(cases[expected])
                    if expected == "scene_typo":
                        cfg, _ = make_tree(td, scene="dargon")
                    else:
                        cfg, _ = make_tree(td, **kwargs)
                    proc = run_cli("--json", "--config", str(cfg))
                    self.assertEqual(proc.returncode, 1, proc.stderr)
                    report = json.loads(proc.stdout)
                    self.assertFalse(report["ok"])
                    self.assertEqual(report["exit_code"], 1)
                    self.assertTrue(report["hard_failures"])
                    if expected != "scene_typo":
                        self.assertIn(expected, report["hard_failures"])
                    else:
                        self.assertIn("config_broken", report["hard_failures"])

    def test_broken_toml_and_missing_config_exit_nonzero(self):
        with tempfile.TemporaryDirectory() as td:
            broken = write_config(td, "[plugins.display\nscene = 'both'\n", "broken.toml")
            proc = run_cli("--json", "--config", str(broken))
            self.assertEqual(proc.returncode, 1, proc.stderr)
            report = json.loads(proc.stdout)
            self.assertIn("config_broken", report["hard_failures"])
            self.assertFalse(report["config"]["exists"] is False and report["config"]["error"] == "")
            missing = Path(td) / "nope.toml"
            proc = run_cli("--json", "--config", str(missing))
            self.assertEqual(proc.returncode, 1, proc.stderr)
            report = json.loads(proc.stdout)
            self.assertIn("config_broken", report["hard_failures"])
            self.assertFalse(report["config"]["exists"])

    def test_missing_optional_engines_are_warnings_not_failures(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            empty_bin = Path(td) / "empty-bin"
            empty_bin.mkdir()
            proc = run_cli("--json", "--config", str(cfg), env={"PATH": str(empty_bin)})
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(report["hard_failures"], [])
            self.assertTrue(report["ok"])
            self.assertIn("engines_standin", report["warnings"])
            self.assertTrue(any(row["standin"] for row in report["engines"]))

    def test_usage_error_exits_two(self):
        proc = run_cli("--definitely-not-a-flag")
        self.assertEqual(proc.returncode, 2)


# ----------------------------------------------------------------------
# JSON shape
# ----------------------------------------------------------------------

class JsonShapeTests(unittest.TestCase):
    def _assert_shape(self, report):
        self.assertLessEqual(REQUIRED_TOP, set(report))
        self.assertEqual(report["version"], selfcheck.REPORT_VERSION)
        self.assertRegex(report["generated_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        ui = report["config"]["ui"]
        self.assertLessEqual(REQUIRED_UI, set(ui))
        self.assertIsInstance(ui["pages"], list)
        hs = report["config"]["handshakes"]
        self.assertLessEqual(REQUIRED_HANDSHAKES, set(hs))
        self.assertIn(hs["status"], ("ok", "missing", "unwritable"))
        self.assertIsInstance(report["engines"], list)
        for row in report["engines"]:
            self.assertLessEqual(REQUIRED_ENGINE, set(row))
            self.assertIsInstance(row["name"], str)
            self.assertIn(row["status"], (
                "up", "on-path", "standin", "missing", "hardware", "helper",
                "disabled", "degraded",
            ))
            self.assertIn(row["daemon_up"], (True, False, None))
            self.assertIn(row["on_path"], (True, False, None))
            self.assertIsInstance(row["standin"], bool)
        summary = report["engines_summary"]
        self.assertEqual(summary["total"], len(report["engines"]))
        self.assertEqual(summary["on_path"], sum(1 for r in report["engines"] if r["on_path"]))
        self.assertEqual(summary["daemon_up"], sum(1 for r in report["engines"] if r["daemon_up"]))
        self.assertEqual(summary["standin"], sum(1 for r in report["engines"] if r["standin"]))
        self.assertEqual(
            summary["counted_running"],
            sum(1 for r in report["engines"] if r["counted_running"]),
        )
        reward = report["reward"]
        self.assertLessEqual(REQUIRED_REWARD, set(reward))
        self.assertLessEqual(REQUIRED_SCENARIO, set(reward["scenario"]))
        self.assertIsInstance(reward["terms"], list)
        for term in reward["terms"]:
            self.assertEqual({"name", "value", "detail"}, set(term))
            self.assertIsInstance(term["value"], (int, float))
        self.assertAlmostEqual(
            sum(term["value"] for term in reward["terms"]), reward["total"], places=6
        )
        for problem in report["problems"]:
            self.assertEqual({"code", "severity", "detail"}, set(problem))
            self.assertIn(problem["severity"], ("hard", "warn"))
        self.assertEqual(report["ok"], not report["hard_failures"])
        self.assertEqual(report["exit_code"], 0 if report["ok"] else 1)
        json.dumps(report)  # must be JSON-serialisable

    def test_shape_with_mixed_engine_states(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, run_dir = make_tree(td)
            (run_dir / "handshakes" / "bettercap-standin.pcap").write_bytes(b"")
            report = run_collect(
                cfg,
                which=fake_which(("bettercap", "hashcat")),
                procs=fake_procs("bettercap"),
            )
            self._assert_shape(report)

    def test_shape_when_config_is_broken(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = write_config(td, "not = [valid toml")
            report = run_collect(cfg)
            self._assert_shape(report)
            self.assertIn("config_broken", report["hard_failures"])
            self.assertFalse(report["ok"])


# ----------------------------------------------------------------------
# Engine probe
# ----------------------------------------------------------------------

class EngineProbeTests(unittest.TestCase):
    def test_engine_classification(self):
        with tempfile.TemporaryDirectory() as td:
            extra = "[plugins.capture_engines.engines.kismet]\nenabled = false\n"
            cfg, _ = make_tree(td, extra=extra)
            report = run_collect(
                cfg,
                which=fake_which(("bettercap", "gpspipe", "hashcat")),
                procs=fake_procs("bettercap"),
            )
            rows = by_name(report)
            self.assertEqual(len(rows), 16)

            bettercap = rows["bettercap"]
            self.assertTrue(bettercap["on_path"])
            self.assertTrue(bettercap["daemon_up"])
            self.assertEqual(bettercap["pids"], [1000])
            self.assertFalse(bettercap["standin"])
            self.assertEqual(bettercap["status"], "up")
            self.assertTrue(bettercap["counted_running"])

            mkz = rows["mimikatz"]
            self.assertFalse(mkz["on_path"])
            self.assertFalse(mkz["daemon_up"])
            self.assertTrue(mkz["standin"])
            self.assertEqual(mkz["status"], "standin")
            self.assertFalse(mkz["counted_running"])
            self.assertIn("install", mkz["fix_cmd"])
            self.assertEqual(rows["wifite2"]["standin"], True)
            self.assertIn("wifite", rows["wifite2"]["binaries"])

            kismet = rows["kismet"]
            self.assertFalse(kismet["enabled"])
            self.assertEqual(kismet["status"], "disabled")
            self.assertFalse(kismet["standin"])
            self.assertFalse(kismet["counted_running"])

            gps = rows["gps"]
            self.assertTrue(gps["on_path"])
            self.assertFalse(gps["daemon_up"])
            self.assertEqual(gps["status"], "on-path")
            self.assertTrue(gps["counted_running"])

            helper = rows["wpa_sec"]
            self.assertIsNone(helper["on_path"])
            self.assertIsNone(helper["daemon_up"])
            self.assertEqual(helper["status"], "helper")
            self.assertTrue(helper["counted_running"])
            self.assertFalse(helper["standin"])

            marauder = rows["marauder"]
            self.assertEqual(marauder["status"], "hardware")
            self.assertFalse(marauder["counted_running"])

            summary = report["engines_summary"]
            self.assertEqual(summary["on_path"], 3)  # bettercap, gpspipe, hashcat
            self.assertEqual(summary["daemon_up"], 1)
            self.assertEqual(
                summary["counted_running"],
                4 + 1 + 1 + 1,  # helpers + bettercap + gps + hashcat
            )
            self.assertIn("engines_standin", report["warnings"])
            self.assertIn("hardware_absent", report["warnings"])
            self.assertEqual(report["hard_failures"], [])

    def test_missing_iface_turns_a_native_daemon_into_a_standin(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            report = run_collect(
                cfg,
                which=fake_which(("bettercap",)),
                procs=fake_procs("bettercap"),
                iface_available=lambda iface: False,
            )
            bettercap = by_name(report)["bettercap"]
            self.assertEqual(bettercap["status"], "standin")
            self.assertTrue(bettercap["standin"])
            self.assertFalse(bettercap["iface_present"])
            self.assertFalse(bettercap["counted_running"])
            self.assertIn("iface_missing", report["warnings"])
            # helpers do not need an interface and still count as running
            self.assertEqual(report["engines_summary"]["counted_running"], 4)

    def test_standin_markers_are_reported(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, run_dir = make_tree(td)
            (run_dir / "handshakes" / "bettercap-standin.pcap").write_bytes(b"")
            (run_dir / "scan-kismet.json").write_text("{}", encoding="utf-8")
            report = run_collect(cfg, which=fake_which(()), procs=[])
            rows = by_name(report)
            self.assertIn("bettercap-standin.pcap", rows["bettercap"]["standin_markers"])
            self.assertIn("bettercap-standin.pcap", rows["bettercap"]["detail"])
            self.assertIn("scan-kismet.json", rows["kismet"]["standin_markers"])

    def test_binary_on_path_but_no_process_with_marker_reads_as_standin(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, run_dir = make_tree(td)
            (run_dir / "handshakes" / "bettercap-standin.pcap").write_bytes(b"")
            report = run_collect(cfg, which=fake_which(("bettercap",)), procs=[])
            bettercap = by_name(report)["bettercap"]
            self.assertEqual(bettercap["status"], "standin")
            self.assertTrue(bettercap["standin"])
            self.assertFalse(bettercap["daemon_up"])

    def test_loki_not_running_is_only_a_warning(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            report = run_collect(cfg, procs=[(1, ["/usr/bin/bettercap"])], process_method="proc")
            self.assertFalse(report["loki_running"])
            self.assertIn("loki_not_running", report["warnings"])
            self.assertEqual(report["hard_failures"], [])

    def test_mimikatz_clone_exe_counts_like_a_path_binary(self):
        with tempfile.TemporaryDirectory() as td:
            clone = Path(td) / "loki" / "mimikatz"
            (clone / "x64").mkdir(parents=True)
            (clone / "mimikatz.sln").write_text("sln", encoding="utf-8")
            (clone / "x64" / "mimikatz.exe").write_bytes(b"MZ")
            extra = (
                "[plugins.capture_engines.engines.mimikatz]\n"
                f'clone_dir = "{(Path(td) / "loki").as_posix()}"\n'
                'wine = "/usr/bin/wine64"\n'
            )
            cfg, _ = make_tree(td, extra=extra)
            report = run_collect(cfg, which=fake_which(()), procs=[])
            row = by_name(report)["mimikatz"]
            self.assertTrue(row["on_path"])
            self.assertEqual(row["binary"], str(clone / "x64" / "mimikatz.exe"))
            self.assertEqual(row["status"], "on-path")
            self.assertTrue(row["counted_running"])
            self.assertIn("clone binary", row["detail"])

    def test_global_capture_engines_disable(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, ce_enabled="false")
            report = run_collect(cfg, which=fake_which(("bettercap",)))
            self.assertTrue(all(row["status"] == "disabled" for row in report["engines"]))
            self.assertEqual(report["engines_summary"]["counted_running"], 0)


class ProcessMatchTests(unittest.TestCase):
    def test_match_processes_handles_paths_case_and_exe_suffix(self):
        procs = [
            (10, ["/usr/bin/python3", "main.py"]),
            (11, ["C:\\Tools\\BetterCap.EXE", "-iface", "wlan1"]),
            (12, ["bash", "/opt/airgeddon/airgeddon.sh", "--interface", "wlan1"]),
            (13, ["/usr/sbin/kismet", "-c", "wlan1:name=loki"]),
        ]
        self.assertEqual(selfcheck.match_processes(procs, ("bettercap",)), [11])
        self.assertEqual(selfcheck.match_processes(procs, ("airgeddon", "airgeddon.sh")), [12])
        self.assertEqual(selfcheck.match_processes(procs, ("kismet",)), [13])
        self.assertEqual(selfcheck.match_processes(procs, ("hashcat",)), [])
        self.assertEqual(selfcheck.match_processes(procs, ()), [])
        # the selfcheck script itself never matches, and no engine binary is "main.py"
        self.assertEqual(selfcheck.match_processes(procs, ("selfcheck.py",)), [])
        self.assertNotIn("main.py", [b for spec in ENGINES for b in spec.binaries])

    def test_scan_processes_returns_well_formed_entries(self):
        procs, method = selfcheck.scan_processes()
        self.assertIn(method, ("proc", "tasklist", "none"))
        self.assertIsInstance(procs, list)
        for pid, argv in procs:
            self.assertIsInstance(pid, int)
            self.assertIsInstance(argv, list)
            self.assertTrue(all(isinstance(token, str) for token in argv))

    def test_scan_processes_parses_a_proc_tree_like_linux(self):
        with tempfile.TemporaryDirectory() as td:
            proc = Path(td) / "proc"
            write_proc(proc, 101, ["/usr/bin/python3", "main.py"])
            write_proc(proc, 102, ["/usr/sbin/bettercap", "-iface", "wlan1"])
            write_proc(proc, 103, [])                    # kernel thread: empty cmdline
            write_proc(proc, 104, None)                  # exited before cmdline was read
            write_proc(proc, "self", ["not", "a", "pid"])  # non-numeric entries skipped
            (proc / "105").write_text("not a dir", encoding="utf-8")
            (proc / "106" / "cmdline").mkdir(parents=True)  # unreadable cmdline skipped
            procs, method = selfcheck.scan_processes(proc_root=proc)
            self.assertEqual(method, "proc")
            self.assertEqual(procs, [
                (101, ["/usr/bin/python3", "main.py"]),
                (102, ["/usr/sbin/bettercap", "-iface", "wlan1"]),
            ])
            self.assertEqual(selfcheck.match_processes(procs, ("bettercap",)), [102])

    def test_empty_proc_root_reports_none_not_tasklist(self):
        with tempfile.TemporaryDirectory() as td:
            empty = Path(td) / "proc"
            empty.mkdir()
            self.assertEqual(selfcheck.scan_processes(proc_root=empty), ([], "none"))
            self.assertEqual(
                selfcheck.scan_processes(proc_root=Path(td) / "absent"), ([], "none")
            )

    def test_collect_from_a_proc_tree_sees_main_py_daemons_and_ifaces(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            proc = Path(td) / "proc"
            write_proc(proc, 201, ["/usr/bin/python3", "main.py"])
            write_proc(proc, 202, ["/usr/sbin/bettercap", "-iface", "wlan1"])
            write_proc(proc, 203, ["/usr/sbin/kismet", "-c", "wlan1:name=loki"])
            sysfs = Path(td) / "sys-class-net"
            (sysfs / "wlan1").mkdir(parents=True)
            procs, method = selfcheck.scan_processes(proc_root=proc)
            report = run_collect(
                cfg, procs=procs, process_method=method,
                which=fake_which(("bettercap", "kismet")),
                iface_available=lambda iface: selfcheck.default_iface_available(
                    iface, sysfs_root=sysfs
                ),
            )
            self.assertTrue(report["loki_running"])
            self.assertEqual(report["process_scan"], {"method": "proc", "count": 3})
            self.assertNotIn("loki_not_running", report["warnings"])
            self.assertNotIn("iface_missing", report["warnings"])
            rows = by_name(report)
            self.assertTrue(rows["bettercap"]["daemon_up"])
            self.assertEqual(rows["bettercap"]["pids"], [202])
            self.assertEqual(rows["bettercap"]["status"], "up")
            self.assertEqual(rows["kismet"]["status"], "up")
            self.assertEqual(report["hard_failures"], [])

    def test_default_iface_available_reads_a_linux_sysfs_tree(self):
        with tempfile.TemporaryDirectory() as td:
            sysfs = Path(td) / "net"
            (sysfs / "wlan1").mkdir(parents=True)
            self.assertTrue(selfcheck.default_iface_available("wlan1", sysfs_root=sysfs))
            self.assertFalse(selfcheck.default_iface_available("wlan0", sysfs_root=sysfs))
            self.assertFalse(selfcheck.default_iface_available("", sysfs_root=sysfs))
            self.assertIsNone(
                selfcheck.default_iface_available("wlan1", sysfs_root=Path(td) / "absent")
            )


# ----------------------------------------------------------------------
# Handshakes path and writability
# ----------------------------------------------------------------------

class HandshakeTests(unittest.TestCase):
    def test_default_pcap_path_is_run_dir_handshakes_bettercap_pcap(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, run_dir = make_tree(td)
            report = run_collect(cfg)
            hs = report["config"]["handshakes"]
            self.assertEqual(hs["status"], "ok")
            self.assertTrue(hs["exists"])
            self.assertTrue(hs["writable"])
            self.assertEqual(
                Path(hs["dir"]).resolve(), (run_dir / "handshakes").resolve()
            )
            self.assertEqual(Path(hs["pcap"]).name, "bettercap.pcap")
            self.assertEqual(
                Path(hs["pcap"]).resolve(),
                (run_dir / "handshakes" / "bettercap.pcap").resolve(),
            )

    def test_pcap_path_follows_a_custom_bettercap_eval(self):
        with tempfile.TemporaryDirectory() as td:
            custom_dir = Path(td) / "custom"
            custom_dir.mkdir()
            custom_pcap = custom_dir / "dump.pcap"
            extra = (
                "[plugins.capture_engines.engines.bettercap]\n"
                f"eval = 'set wifi.handshakes.file {custom_pcap.as_posix()}; wifi.recon on'\n"
            )
            cfg, _ = make_tree(td, extra=extra)
            report = run_collect(cfg)
            hs = report["config"]["handshakes"]
            self.assertEqual(Path(hs["pcap"]).resolve(), custom_pcap.resolve())
            self.assertEqual(Path(hs["dir"]).resolve(), custom_dir.resolve())
            self.assertEqual(hs["status"], "ok")
            self.assertEqual(report["hard_failures"], [])

    def test_missing_handshakes_dir_is_a_hard_failure(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, run_dir = make_tree(td, make_handshakes=False)
            report = run_collect(cfg)
            hs = report["config"]["handshakes"]
            self.assertEqual(hs["status"], "missing")
            self.assertFalse(hs["exists"])
            self.assertFalse(hs["writable"])
            self.assertEqual(report["hard_failures"], ["handshakes_missing"])
            self.assertEqual(report["exit_code"], 1)
            self.assertFalse(report["ok"])
            # read-only: the check must not create the directory for the user
            self.assertFalse((run_dir / "handshakes").exists())

    def test_unwritable_handshakes_dir_is_a_hard_failure(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            report = run_collect(cfg, writable=lambda path: False)
            hs = report["config"]["handshakes"]
            self.assertEqual(hs["status"], "unwritable")
            self.assertTrue(hs["exists"])
            self.assertFalse(hs["writable"])
            self.assertEqual(report["hard_failures"], ["handshakes_unwritable"])
            self.assertEqual(report["exit_code"], 1)

    def test_probe_writable_checks_real_directories(self):
        with tempfile.TemporaryDirectory() as td:
            directory = Path(td)
            self.assertTrue(selfcheck.probe_writable(directory))
            self.assertEqual([p.name for p in directory.iterdir()], [])  # probe removed
            self.assertFalse(selfcheck.probe_writable(directory / "missing"))
            note = directory / "file.txt"
            note.write_text("x", encoding="utf-8")
            self.assertFalse(selfcheck.probe_writable(note))

    @unittest.skipIf(
        os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
        "permission bits do not restrict writes on Windows or for root",
    )
    def test_probe_writable_rejects_read_only_directory(self):
        with tempfile.TemporaryDirectory() as td:
            locked = Path(td) / "locked"
            locked.mkdir()
            locked.chmod(0o500)
            try:
                self.assertFalse(selfcheck.probe_writable(locked))
            finally:
                locked.chmod(0o700)

    def test_collect_with_real_probe_leaves_no_probe_file_behind(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, run_dir = make_tree(td)
            handshakes = run_dir / "handshakes"
            report = run_collect(cfg, writable=selfcheck.probe_writable)
            self.assertEqual(report["config"]["handshakes"]["status"], "ok")
            self.assertEqual(list(handshakes.iterdir()), [])


# ----------------------------------------------------------------------
# Config validation
# ----------------------------------------------------------------------

class ConfigTests(unittest.TestCase):
    def test_rotate_seconds_zero_is_ok_and_nonzero_is_hard(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, rotate="0")
            report = run_collect(cfg)
            ui = report["config"]["ui"]
            self.assertEqual(ui["rotate_seconds"], 0)
            self.assertTrue(ui["rotate_seconds_zero"])
            self.assertNotIn("rotate_seconds_nonzero", report["hard_failures"])
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, rotate="12")
            report = run_collect(cfg)
            ui = report["config"]["ui"]
            self.assertEqual(ui["rotate_seconds"], 12)
            self.assertFalse(ui["rotate_seconds_zero"])
            self.assertIn("rotate_seconds_nonzero", report["hard_failures"])
            self.assertEqual(report["exit_code"], 1)

    def test_ui_values_are_reported(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, scene="dragon", start_page='"stats"', reward_clip="7.5")
            report = run_collect(cfg)
            ui = report["config"]["ui"]
            self.assertEqual(ui["scene"], "dragon")
            self.assertEqual(ui["start_page"], "stats")
            self.assertEqual(ui["start_page_index"], 1)
            self.assertEqual(ui["reward_clip"], 7.5)
            # "stats" is loki_ui's legacy alias for "brain"; the page list is canonical.
            self.assertEqual(ui["pages"], ["scene", "brain", "tools", "krawl"])
            self.assertTrue(ui["learning"])
            self.assertIn("start_page_not_scene", report["warnings"])
            self.assertEqual(report["hard_failures"], [])

    def test_scene_warnings_are_soft_but_unknown_scene_is_broken(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, scene="theme")
            report = run_collect(cfg)
            self.assertIn("scene_no_dragon", report["warnings"])
            self.assertEqual(report["hard_failures"], [])
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, scene="rotate")
            report = run_collect(cfg)
            self.assertIn("scene_rotate", report["warnings"])
            self.assertEqual(report["hard_failures"], [])
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, scene="dargon")
            report = run_collect(cfg)
            self.assertIn("config_broken", report["hard_failures"])
            self.assertEqual(report["exit_code"], 1)

    def test_start_page_validation(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, start_page="bogus")
            report = run_collect(cfg)
            self.assertIn("config_broken", report["hard_failures"])
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, start_page="1")  # index 1 = brain
            report = run_collect(cfg)
            self.assertEqual(report["config"]["ui"]["start_page_index"], 1)
            self.assertIn("start_page_not_scene", report["warnings"])
            self.assertEqual(report["hard_failures"], [])
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, start_page='"map"')  # alias of krawl (index 3)
            report = run_collect(cfg)
            self.assertEqual(report["config"]["ui"]["start_page_index"], 3)
            self.assertIn("start_page_not_scene", report["warnings"])
            self.assertEqual(report["hard_failures"], [])
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, start_page='"game"')  # alias of scene
            report = run_collect(cfg)
            self.assertEqual(report["config"]["ui"]["start_page_index"], 0)
            self.assertNotIn("start_page_not_scene", report["warnings"])
            self.assertEqual(report["hard_failures"], [])

    def test_missing_sections_and_keys_are_broken_config(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "captures"
            cases = {
                "no_display": config_text(run_dir, display=False),
                "no_brain": config_text(run_dir, brain=False),
                "no_rotate": config_text(run_dir).replace("rotate_seconds = 0\n", ""),
                "no_start_page": config_text(run_dir).replace('start_page = "scene"\n', ""),
                "no_scene": config_text(run_dir).replace('scene = "both"\n', ""),
                "no_clip": config_text(run_dir).replace("reward_clip = 10.0\n", ""),
                "bad_clip": config_text(run_dir, reward_clip="-1"),
                "bad_rotate": config_text(run_dir, rotate='"soon"'),
            }
            for label, text in cases.items():
                with self.subTest(label):
                    cfg = write_config(td, text, f"{label}.toml")
                    report = run_collect(cfg)
                    self.assertIn("config_broken", report["hard_failures"])
                    self.assertEqual(report["exit_code"], 1)

    def test_missing_config_file_and_bad_toml_are_broken_config(self):
        with tempfile.TemporaryDirectory() as td:
            info = selfcheck.load_config(Path(td) / "absent.toml")
            self.assertFalse(info["exists"])
            ui, problems = selfcheck.check_config(info)
            self.assertIn("config_broken", [p["code"] for p in problems])
            self.assertIsNone(ui["rotate_seconds"])
            bad = write_config(td, "[plugins.display\nrotate_seconds = 0\n", "bad.toml")
            info = selfcheck.load_config(bad)
            self.assertTrue(info["exists"])
            self.assertTrue(info["error"])
            ui, problems = selfcheck.check_config(info)
            self.assertIn("config_broken", [p["code"] for p in problems])

    def test_legacy_and_alias_pages_normalise_like_loki_ui(self):
        self.assertEqual(selfcheck._normalize_pages(["scene", "stats", "tools"]),
                         ["scene", "brain", "tools", "krawl"])
        self.assertEqual(selfcheck._normalize_pages(["game", "a2c", "map"]),
                         ["scene", "brain", "krawl"])
        self.assertEqual(selfcheck._normalize_pages(["scene", "crawl", "scene", "bogus"]),
                         ["scene", "krawl"])
        self.assertEqual(selfcheck._normalize_pages([]), list(selfcheck.DEFAULT_PAGES))
        self.assertEqual(selfcheck._normalize_pages(None), list(selfcheck.DEFAULT_PAGES))
        self.assertEqual(selfcheck._normalize_pages("scene, stats"), ["scene", "brain"])
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, pages='["scene", "stats", "tools"]')
            report = run_collect(cfg)
            self.assertEqual(report["config"]["ui"]["pages"],
                             ["scene", "brain", "tools", "krawl"])
            self.assertEqual(report["hard_failures"], [])
            self.assertNotIn("start_page_not_scene", report["warnings"])
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, pages='["game", "map"]', start_page='"crawl"')
            report = run_collect(cfg)
            self.assertEqual(report["config"]["ui"]["pages"], ["scene", "krawl"])
            self.assertEqual(report["config"]["ui"]["start_page_index"], 1)
            self.assertIn("start_page_not_scene", report["warnings"])

    def test_scene_and_page_constants_match_loki_ui(self):
        import loki_ui

        self.assertEqual(selfcheck.VALID_SCENES, tuple(loki_ui.SCENES))
        self.assertEqual(selfcheck.PAGE_NAMES, tuple(loki_ui.PAGE_NAMES))
        self.assertEqual(selfcheck.DEFAULT_PAGES, tuple(loki_ui.DEFAULT_PAGES))
        self.assertEqual(selfcheck.PAGE_ALIASES, dict(loki_ui.PAGE_ALIASES))
        samples = [
            ["scene", "stats", "tools"], ["scene", "brain", "tools", "krawl"],
            ["game", "a2c", "map"], ["scene", "crawl", "scene", "bogus"], [],
            "scene, stats", None, ["stats"], ["tools", "brain"],
        ]
        for value in samples:
            pages = selfcheck._normalize_pages(value)
            self.assertEqual(pages, loki_ui._normalize_pages(value), value)
            for candidate in ("scene", "stats", "a2c", "game", "map", "crawl",
                              "brain", "tools", "krawl", "1", "", 2):
                self.assertEqual(
                    selfcheck._canonical_page(candidate),
                    loki_ui._canonical_page(candidate), candidate,
                )
                got = selfcheck._parse_start_page(candidate, pages)
                expected = loki_ui._parse_start_page(candidate, pages)
                if got is None:
                    # loki_ui silently falls back to page 0; selfcheck flags it instead.
                    self.assertEqual(expected, 0, (value, candidate))
                else:
                    self.assertEqual(got, expected, (value, candidate))


# ----------------------------------------------------------------------
# Reward tick simulation
# ----------------------------------------------------------------------

def _all_engine_binaries():
    return [name for spec in ENGINES for name in (spec.binaries or ())]


class RewardTests(unittest.TestCase):
    def test_terms_sum_to_total_and_match_the_real_on_tick(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            report = run_collect(cfg, which=fake_which(()), procs=fake_procs())
            reward = report["reward"]
            self.assertTrue(reward["available"])
            self.assertEqual(reward["action"], "scan")
            self.assertEqual(reward["tick_action"], "scan")
            scenario = reward["scenario"]
            running = report["engines_summary"]["counted_running"]
            self.assertEqual(running, 4)  # the 4 built-in helpers
            self.assertEqual(scenario["running_before"], running)
            self.assertEqual(scenario["running_after"], running + 1)
            self.assertEqual(scenario["new_engines"], 1)
            self.assertEqual(scenario["new_cracks"], 1)
            self.assertAlmostEqual(
                sum(term["value"] for term in reward["terms"]), reward["total"], places=6
            )
            self.assertAlmostEqual(reward["tick_total"], reward["total"])
            self.assertFalse(reward["clipped"])
            self.assertEqual(reward["hint"], "")
            self.assertEqual(
                reward["breakdown_matches"], abs(reward["residual"]) < 0.005
            )
            terms = terms_by_name(report)
            if reward["breakdown_source"] == "builtin":
                for name in ("ap_gain", "client_gain", "error_penalty", "error_recovery",
                             "new_crack", "engine_up", "running_drip", "passive_penalty",
                             "http_error"):
                    self.assertIn(name, terms)
                self.assertEqual(terms["ap_gain"], 0.0)
                self.assertEqual(terms["client_gain"], 0.0)
                self.assertEqual(terms["error_penalty"], 0.0)
                self.assertEqual(terms["error_recovery"], 0.0)
                self.assertEqual(terms["passive_penalty"], 0.0)
                self.assertEqual(terms["http_error"], 0.0)
                if reward["breakdown_matches"]:
                    self.assertAlmostEqual(terms["new_crack"], selfcheck.W_NEW_CRACK)
                    self.assertAlmostEqual(terms["engine_up"], selfcheck.W_ENGINE_UP)
                    self.assertAlmostEqual(
                        terms["running_drip"], selfcheck.W_RUNNING_DRIP * (running + 1)
                    )
                    self.assertAlmostEqual(
                        reward["total"],
                        selfcheck.W_NEW_CRACK + selfcheck.W_ENGINE_UP
                        + selfcheck.W_RUNNING_DRIP * 5 + 0.0,
                    )
                    self.assertAlmostEqual(
                        scenario["steady_total"], selfcheck.W_RUNNING_DRIP * 4
                    )
                    self.assertAlmostEqual(reward["residual"], 0.0)
                else:
                    self.assertAlmostEqual(terms["unattributed"], reward["residual"])
            else:
                self.assertEqual(reward["breakdown_source"], "plugin")
                self.assertAlmostEqual(reward["residual"], 0.0)
                self.assertTrue(reward["breakdown_matches"])

    def test_plugin_breakdown_terms_explain_the_scenario(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            report = run_collect(cfg)
            reward = report["reward"]
            self.assertEqual(reward["breakdown_source"], "plugin")
            details = {term["name"]: term["detail"] for term in reward["terms"]}
            self.assertIn("1 new crack", details["cracks"])
            self.assertIn("coming up", details["engines_up"])
            self.assertIn("4 -> 5", details["engines_up"])
            self.assertIn("5 running", details["engines_running"])
            self.assertIn("new AP", details["discovery"])
            self.assertIn("new error", details["errors"])
            self.assertIn("active", details["passive"])
            self.assertIn("metasploit_auto", details["metasploit_actions"])
            self.assertIn("feed", details["pet"])
            self.assertIn("floor", details["floor"])
            # 0s still say what the input was, so a 0 tick is traceable
            for term in reward["terms"]:
                self.assertTrue(term["detail"])
                self.assertNotEqual(term["detail"], "from the brain's own breakdown", term["name"])

    def test_plugin_term_details_cover_passive_zero_running_and_pet_deltas(self):
        prev = {
            "ap_count": 0, "client_count": 0, "error_count": 2, "running_count": 0,
            "delta_cracks": 0, "delta_pet_fed": 0, "delta_pet_plays": 0, "http_status": 0,
        }
        cur = dict(prev, error_count=0, delta_cracks=2, delta_pet_fed=1, delta_pet_plays=3)
        why = selfcheck.plugin_term_details(prev, cur, "idle", ("idle", "cooldown"))
        self.assertIn("2 new crack", why["cracks"])
        self.assertIn("2 cleared", why["errors"])
        self.assertIn("passive action 'idle'", why["passive"])
        self.assertIn("1 feed", why["pet"])
        self.assertIn("3 play", why["pet"])
        self.assertIn("0 running", why["engines_running"])
        self.assertIn("no engine came up", why["engines_up"])
        # weights follow the brain instance (config-driven reward_* values)
        custom = selfcheck.plugin_term_details(
            prev, cur, "scan", ("idle",), weights={"reward_crack": 9.0}
        )
        self.assertIn("+9 x 2 new crack", custom["cracks"])

    def test_all_engines_up_has_no_engine_up_term(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            binaries = _all_engine_binaries()
            report = run_collect(
                cfg,
                which=fake_which(binaries),
                procs=fake_procs(*binaries),
                hardware_present=lambda port: True,
            )
            summary = report["engines_summary"]
            self.assertEqual(summary["counted_running"], 16)
            self.assertEqual(summary["daemon_up"], 12)  # every binary-backed engine
            reward = report["reward"]
            self.assertEqual(reward["scenario"]["new_engines"], 0)
            terms = terms_by_name(report)
            self.assertEqual(terms.get("engine_up", 0.0), 0.0)
            self.assertAlmostEqual(reward["tick_total"], reward["total"])
            if reward["breakdown_source"] == "builtin" and reward["breakdown_matches"]:
                self.assertAlmostEqual(terms["running_drip"], selfcheck.W_RUNNING_DRIP * 16)
                self.assertAlmostEqual(
                    reward["scenario"]["steady_total"], selfcheck.W_RUNNING_DRIP * 16
                )
                self.assertAlmostEqual(
                    reward["total"], selfcheck.W_NEW_CRACK + selfcheck.W_RUNNING_DRIP * 16
                )

    def test_zero_running_is_diagnosable_from_terms_and_hint(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, ce_enabled="false")
            report = run_collect(cfg)
            reward = report["reward"]
            self.assertEqual(report["engines_summary"]["counted_running"], 0)
            self.assertEqual(reward["scenario"]["running_before"], 0)
            self.assertEqual(reward["scenario"]["new_engines"], 0)
            terms = terms_by_name(report)
            if reward["breakdown_source"] == "builtin" and reward["breakdown_matches"]:
                self.assertEqual(reward["scenario"]["steady_total"], 0.0)
                self.assertEqual(terms["running_drip"], 0.0)
                self.assertEqual(terms["engine_up"], 0.0)
                self.assertAlmostEqual(terms["new_crack"], selfcheck.W_NEW_CRACK)
                self.assertAlmostEqual(reward["total"], selfcheck.W_NEW_CRACK)
                self.assertIn("no-change tick pays 0", reward["hint"])
                self.assertIn("running=0", reward["hint"])

    def test_passive_action_carries_the_passive_penalty_term(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            report = run_collect(cfg, action="idle")
            reward = report["reward"]
            self.assertEqual(reward["action"], "idle")
            self.assertEqual(reward["tick_action"], "scan")
            self.assertAlmostEqual(
                sum(term["value"] for term in reward["terms"]), reward["total"], places=6
            )
            terms = terms_by_name(report)
            if reward["breakdown_source"] == "builtin" and reward["breakdown_matches"]:
                self.assertAlmostEqual(terms["passive_penalty"], -selfcheck.W_PASSIVE)
                self.assertAlmostEqual(
                    reward["total"],
                    selfcheck.W_NEW_CRACK + selfcheck.W_ENGINE_UP
                    + selfcheck.W_RUNNING_DRIP * 5 - selfcheck.W_PASSIVE,
                )
                # on_tick() picked 'scan' (fresh weights) and is reported separately
                self.assertAlmostEqual(
                    reward["tick_total"],
                    selfcheck.W_NEW_CRACK + selfcheck.W_ENGINE_UP
                    + selfcheck.W_RUNNING_DRIP * 5,
                )
                self.assertAlmostEqual(reward["residual"], 0.0)
                self.assertTrue(reward["breakdown_matches"])

    def test_clip_caps_the_tick_and_steady_totals(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, reward_clip="1.0")
            report = run_collect(cfg)
            reward = report["reward"]
            self.assertEqual(reward["clip"], 1.0)
            self.assertEqual(
                reward["clipped"], abs(reward["total"]) > reward["clip"]
            )
            self.assertAlmostEqual(
                reward["clipped_total"],
                max(-reward["clip"], min(reward["clip"], reward["total"])),
            )
            if reward["breakdown_source"] == "builtin" and reward["breakdown_matches"]:
                self.assertTrue(reward["clipped"])
                self.assertAlmostEqual(reward["clipped_total"], 1.0)
                self.assertAlmostEqual(
                    reward["total"],
                    selfcheck.W_NEW_CRACK + selfcheck.W_ENGINE_UP
                    + selfcheck.W_RUNNING_DRIP * 5,
                )
                self.assertAlmostEqual(reward["scenario"]["steady_clipped"], 0.2)

    def test_existing_potfile_cracks_are_not_counted_as_new(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, run_dir = make_tree(td)
            pot = run_dir / "handshakes" / "hashcat.potfile"
            pot.write_text(
                "aabbccddeeff:112233445566:NeighbourNet:letmein\n"
                f"aabbccddeeff:112233445567:{selfcheck.SIM_SSID}:{selfcheck.SIM_PASSWD}\n",
                encoding="utf-8",
            )
            report = run_collect(cfg)
            reward = report["reward"]
            self.assertEqual(reward["scenario"]["existing_cracks"], 2)
            self.assertEqual(reward["scenario"]["new_cracks"], 1)
            terms = terms_by_name(report)
            if reward["breakdown_source"] == "builtin" and reward["breakdown_matches"]:
                self.assertAlmostEqual(terms["new_crack"], selfcheck.W_NEW_CRACK)
                self.assertTrue(reward["breakdown_matches"])
            self.assertAlmostEqual(
                sum(term["value"] for term in reward["terms"]), reward["total"], places=6
            )

    def test_unique_sim_crack_avoids_collisions(self):
        cracks = [{"ssid": selfcheck.SIM_SSID, "passwd": selfcheck.SIM_PASSWD}]
        fresh = selfcheck._unique_sim_crack(cracks)
        self.assertNotEqual(fresh["ssid"], selfcheck.SIM_SSID)
        ids = {f"{c.get('ssid')}|{c.get('passwd')}" for c in cracks}
        self.assertNotIn(f"{fresh['ssid']}|{fresh['passwd']}", ids)

    def test_formula_drift_shows_as_unattributed_residual(self):
        class DriftBrain(A2CBrainPlugin):
            """Pays 0.42 more than its own term list explains (on either brain)."""

            def _compute_reward(self, previous_metrics, current_metrics, action_name):
                return super()._compute_reward(previous_metrics, current_metrics, action_name) + 0.42

            def _score_transition(self, previous_metrics, current_metrics, previous_action,
                                  action_name, shared_state):
                reward, breakdown = super()._score_transition(
                    previous_metrics, current_metrics, previous_action, action_name, shared_state
                )
                drifted = dict(breakdown)
                drifted["pre_clamp"] = round(float(breakdown.get("pre_clamp", 0.0)) + 0.42, 6)
                drifted["total"] = round(float(breakdown.get("total", 0.0)) + 0.42, 6)
                return round(reward + 0.42, 6), drifted

        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            report = run_collect(
                cfg, a2c_brain=types.SimpleNamespace(A2CBrainPlugin=DriftBrain)
            )
            reward = report["reward"]
            self.assertTrue(reward["available"])
            self.assertFalse(reward["breakdown_matches"])
            terms = terms_by_name(report)
            self.assertAlmostEqual(terms["unattributed"], reward["residual"])
            self.assertGreaterEqual(reward["residual"], 0.42 - 1e-6)
            self.assertAlmostEqual(
                sum(term["value"] for term in reward["terms"]), reward["total"], places=6
            )
            self.assertAlmostEqual(reward["total"], reward["tick_total"])

    def test_plugin_published_terms_are_used_when_present(self):
        class TermsBrain(A2CBrainPlugin):
            def _reward_terms(self, previous_metrics, current_metrics, action_name):
                base = getattr(super(), "_reward_terms", None)
                if callable(base):
                    return dict(base(previous_metrics, current_metrics, action_name))
                return {"all": super()._compute_reward(previous_metrics, current_metrics, action_name)}

            def on_tick(self, shared_state):
                super().on_tick(shared_state)
                self.state = dict(
                    self.state,
                    reward_terms={"everything": float(self.state.get("last_reward", 0.0))},
                )

        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            report = run_collect(
                cfg, a2c_brain=types.SimpleNamespace(A2CBrainPlugin=TermsBrain)
            )
            reward = report["reward"]
            self.assertEqual(reward["breakdown_source"], "plugin")
            self.assertEqual(reward["terms_source"], "method")
            self.assertAlmostEqual(
                sum(term["value"] for term in reward["terms"]), reward["total"], places=6
            )
            self.assertAlmostEqual(reward["total"], reward["tick_total"])
            self.assertAlmostEqual(reward["residual"], 0.0)
            self.assertTrue(reward["breakdown_matches"])

    def test_plugin_reward_terms_reads_state_when_no_method_gives_terms(self):
        class NoTerms:
            pass

        class EmptyMethod:
            def _reward_terms(self, previous_metrics, current_metrics, action_name):
                return {}

        class WithMethod:
            def _reward_terms(self, previous_metrics, current_metrics, action_name):
                return {"m": 3.0}

        terms, source = selfcheck.plugin_reward_terms(
            NoTerms(), {"reward_terms": {"a": 1.5, "b": -0.5}}, {}, {}, "scan"
        )
        self.assertEqual((terms, source), ({"a": 1.5, "b": -0.5}, "state"))

        terms, source = selfcheck.plugin_reward_terms(
            NoTerms(),
            {"reward_breakdown": {"terms": {"a": 2.0}, "pre_clamp": 2.0, "capped": False}},
            {}, {}, "scan",
        )
        self.assertEqual((terms, source), ({"a": 2.0}, "state"))

        terms, source = selfcheck.plugin_reward_terms(NoTerms(), {}, {}, {}, "scan")
        self.assertEqual((terms, source), (None, ""))

        terms, source = selfcheck.plugin_reward_terms(
            WithMethod(), {"reward_terms": {"s": 1.0}}, {}, {}, "scan"
        )
        self.assertEqual((terms, source), ({"m": 3.0}, "method"))

        terms, source = selfcheck.plugin_reward_terms(
            EmptyMethod(), {"reward_terms": {"s": 1.0}}, {}, {}, "scan"
        )
        self.assertEqual((terms, source), ({"s": 1.0}, "state"))

        self.assertEqual(
            selfcheck.plugin_breakdown_meta(
                {"reward_breakdown": {"pre_clamp": 12.5, "capped": True, "total": 10.0}}
            ),
            {"pre_clamp": 12.5, "capped": True, "total": 10.0},
        )
        self.assertEqual(
            selfcheck.plugin_breakdown_meta({}),
            {"pre_clamp": None, "capped": None, "total": None},
        )

    def test_plugin_reward_terms_method_is_used_for_the_requested_action(self):
        class MethodTermsBrain(A2CBrainPlugin):
            def _reward_terms(self, previous_metrics, current_metrics, action_name):
                base = getattr(super(), "_reward_terms", None)
                if callable(base):
                    terms = dict(base(previous_metrics, current_metrics, action_name))
                else:
                    terms = {"all": super()._compute_reward(previous_metrics, current_metrics, action_name)}
                terms["action"] = 0.0
                return terms

        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            report = run_collect(
                cfg, action="idle",
                a2c_brain=types.SimpleNamespace(A2CBrainPlugin=MethodTermsBrain),
            )
            reward = report["reward"]
            self.assertEqual(reward["action"], "idle")
            self.assertEqual(reward["tick_action"], "scan")
            self.assertEqual(reward["breakdown_source"], "plugin")
            self.assertEqual(reward["terms_source"], "method")
            self.assertIn("action", terms_by_name(report))
            self.assertEqual(terms_by_name(report)["action"], 0.0)
            # the passive action pays less than the tick's active 'scan'
            self.assertLess(reward["total"], reward["tick_total"])
            self.assertAlmostEqual(
                sum(t["value"] for t in reward["terms"]), reward["total"], places=6
            )
            self.assertAlmostEqual(reward["residual"], 0.0)
            self.assertTrue(reward["breakdown_matches"])

    def test_plugin_pre_clamp_breakdown_is_not_mistaken_for_a_residual(self):
        class CappedBrain(A2CBrainPlugin):
            """Pays 50 more than usual and publishes pre_clamp/capped like a capped tick."""

            def _reward_terms(self, previous_metrics, current_metrics, action_name):
                base = getattr(super(), "_reward_terms", None)
                if callable(base):
                    terms = dict(base(previous_metrics, current_metrics, action_name))
                    terms["cracks"] = round(terms.get("cracks", 0.0) + 50.0, 6)
                else:
                    terms = {"all": round(
                        super()._compute_reward(previous_metrics, current_metrics, action_name) + 50.0, 6
                    )}
                self.last_pre_clamp = round(sum(v for k, v in terms.items() if k != "floor"), 6)
                return terms

            def _compute_reward(self, previous_metrics, current_metrics, action_name):
                if callable(getattr(super(), "_reward_terms", None)):
                    terms = self._reward_terms(previous_metrics, current_metrics, action_name)
                    return round(sum(v for k, v in terms.items() if k != "floor"), 6)
                value = round(
                    super()._compute_reward(previous_metrics, current_metrics, action_name) + 50.0, 6
                )
                self.last_pre_clamp = value
                return value

            def on_tick(self, shared_state):
                super().on_tick(shared_state)
                pre_clamp = float(getattr(self, "last_pre_clamp", 0.0) or self.state.get("last_reward", 0.0))
                breakdown = self.state.get("reward_breakdown")
                terms = (
                    dict(breakdown.get("terms"))
                    if isinstance(breakdown, dict) and isinstance(breakdown.get("terms"), dict)
                    else {"all": pre_clamp}
                )
                self.state = dict(
                    self.state,
                    reward_terms=terms,
                    reward_breakdown={
                        "terms": terms,
                        "pre_clamp": pre_clamp,
                        "capped": True,
                        "total": self.state.get("last_reward"),
                    },
                )

        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            report = run_collect(
                cfg, a2c_brain=types.SimpleNamespace(A2CBrainPlugin=CappedBrain)
            )
            reward = report["reward"]
            self.assertEqual(reward["breakdown_source"], "plugin")
            self.assertEqual(reward["terms_source"], "method")
            self.assertAlmostEqual(reward["pre_clamp"], reward["total"])
            self.assertGreater(reward["total"], reward["clip"])
            self.assertTrue(reward["clipped"])
            self.assertAlmostEqual(reward["clipped_total"], reward["clip"])
            self.assertAlmostEqual(reward["tick_total"], reward["clip"])
            self.assertAlmostEqual(reward["residual"], 0.0)
            self.assertTrue(reward["breakdown_matches"])
            self.assertNotIn("unattributed", terms_by_name(report))

    def test_coerce_terms_accepts_dicts_and_lists(self):
        self.assertEqual(selfcheck._coerce_terms({"a": 1, "b": 2.5}), {"a": 1.0, "b": 2.5})
        self.assertEqual(
            selfcheck._coerce_terms({"a": {"value": 3, "detail": "x"}}), {"a": 3.0}
        )
        self.assertEqual(
            selfcheck._coerce_terms([{"name": "a", "value": 1}, {"term": "b", "amount": -2}]),
            {"a": 1.0, "b": -2.0},
        )
        self.assertEqual(
            selfcheck._coerce_terms({"terms": {"a": 1}, "pre_clamp": 1, "capped": False}),
            {"a": 1.0},
        )
        self.assertIsNone(selfcheck._coerce_terms({"a": "not a number"}))
        self.assertIsNone(selfcheck._coerce_terms("nope"))
        self.assertIsNone(selfcheck._coerce_terms({}))

    def test_reward_block_when_a2c_brain_is_missing(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            report = run_collect(cfg, a2c_brain=types.SimpleNamespace())
            self.assertFalse(report["reward"]["available"])
            self.assertIn("error", report["reward"])
            self.assertIn("selfcheck_error", report["hard_failures"])
            self.assertEqual(report["exit_code"], 1)


# ----------------------------------------------------------------------
# Output helpers and read-only guarantees
# ----------------------------------------------------------------------

class OutputTests(unittest.TestCase):
    def test_format_report_shows_hard_problems_and_fail_verdict(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, rotate="5")
            report = run_collect(cfg)
            text = selfcheck.format_report(report)
            self.assertIn("[HARD]", text)
            self.assertIn("rotate_seconds_nonzero", text)
            self.assertIn("RESULT: FAIL", text)
            self.assertTrue(selfcheck.summary_line(report).startswith("selfcheck: FAIL hard="))
            self.assertIn("rotate_seconds_nonzero", selfcheck.summary_line(report))

    def test_format_report_shows_four_page_strip_and_term_whys(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            report = run_collect(cfg)
            text = selfcheck.format_report(report)
            self.assertIn("page 1/4: scene -> brain -> tools -> krawl", text)
            self.assertIn("pages           scene -> brain -> tools -> krawl", text)
            self.assertIn("+3 x 1 new crack(s)", text)
            self.assertIn("+0.05 x 5 running engine(s)", text)

    def test_format_report_shows_hint_when_steady_tick_is_zero(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, ce_enabled="false")
            report = run_collect(cfg)
            text = selfcheck.format_report(report)
            self.assertIn("SIMULATED REWARD TICK", text)
            self.assertIn("TOTAL", text)
            self.assertIn("hint:", text)
            if report["reward"]["breakdown_source"] == "builtin":
                self.assertIn("running_drip", text)

    def test_collect_writes_nothing_into_the_repo(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, run_dir = make_tree(td)
            # Point tempfile at a private dir so a concurrent selfcheck run on
            # the same box cannot show up as a "leftover" of this one.
            private_tmp = Path(td) / "tmp"
            private_tmp.mkdir()
            before = sorted(p.name for p in ROOT.iterdir())
            saved_tempdir = tempfile.tempdir
            tempfile.tempdir = str(private_tmp)
            try:
                report = run_collect(cfg, writable=selfcheck.probe_writable)
            finally:
                tempfile.tempdir = saved_tempdir
            after = sorted(p.name for p in ROOT.iterdir())
            self.assertEqual(before, after)
            self.assertEqual(list((run_dir / "handshakes").iterdir()), [])
            self.assertEqual(list(private_tmp.iterdir()), [])
            self.assertEqual(report["hard_failures"], [])



class FlipperTermTests(unittest.TestCase):
    """selfcheck explains the Flipper, curiosity, mimikatz, krawl and tools terms."""

    def test_plugin_term_details_explain_flipper_curiosity_and_idle_targets(self):
        cur = {
            "new_flipper_ids": ["ev-1", "ev-2"],
            "new_flipper_types": ["subghz"],
            "new_event_kinds": ["subghz", "ap"],
            "curiosity_level": 0.81,
            "targets_present": True,
        }
        why = selfcheck.plugin_term_details({}, cur, "idle", ("idle", "cooldown"))
        self.assertIn("+2 x 2 new Flipper event id(s)", why["flipper"])
        self.assertIn("+0.5 x 1 new type(s)", why["flipper"])
        self.assertIn("+0.02 x 2 new Flipper/AP event kind(s)", why["curiosity"])
        self.assertIn("0.81 decay level", why["curiosity"])
        self.assertIn("-0.05 idle with targets present", why["passive"])
        # Without targets the idle penalty stays the plain passive one.
        quiet = selfcheck.plugin_term_details(
            {}, {"targets_present": False, "curiosity_level": 1.0},
            "idle", ("idle", "cooldown"),
        )
        self.assertNotIn("idle with targets present", quiet["passive"])
        self.assertIn("-0.15 for passive action 'idle'", quiet["passive"])
        # Zeros still read as explanations, never as the generic fallback.
        zero = selfcheck.plugin_term_details({}, {}, "scan", ("idle", "cooldown"))
        self.assertIn("no new Flipper event this tick", zero["flipper"])
        self.assertIn("+2 each id", zero["flipper"])
        self.assertIn("no new Flipper/AP event kind this tick", zero["curiosity"])
        self.assertIn("1.00", zero["curiosity"])
        for name in ("flipper", "curiosity", "passive", "mimikatz", "krawl", "tools_ready"):
            self.assertTrue(zero[name])
            self.assertNotEqual(zero[name], "from the brain's own breakdown")
        # Weights follow the brain instance (config-driven reward_* values).
        custom = selfcheck.plugin_term_details(
            {}, cur, "idle", ("idle",), weights={
                "reward_flipper_event": 9.0,
                "reward_flipper_new_type": 2.0,
                "reward_curiosity": 0.5,
                "penalty_idle_with_targets": 0.4,
            },
        )
        self.assertIn("+9 x 2 new Flipper event id(s)", custom["flipper"])
        self.assertIn("+2 x 1 new type(s)", custom["flipper"])
        self.assertIn("+0.5 x 2 new Flipper/AP event kind(s)", custom["curiosity"])
        self.assertIn("-0.4 idle with targets present", custom["passive"])

    def test_metric_dicts_without_lists_fall_back_to_counts(self):
        why = selfcheck.plugin_term_details(
            {},
            {"delta_flipper_events": 3, "flipper_new_types": 2,
             "new_event_kinds": 1, "curiosity": 0.5,
             "delta_mimikatz_creds": 2},
            "scan", ("idle",),
        )
        self.assertIn("+2 x 3 new Flipper event id(s)", why["flipper"])
        self.assertIn("+0.5 x 2 new type(s)", why["flipper"])
        self.assertIn("+0.02 x 1 new Flipper/AP event kind(s)", why["curiosity"])
        self.assertIn("0.50 decay level", why["curiosity"])
        self.assertIn("+1.5 x 2 new mimikatz credential(s)", why["mimikatz"])

    def test_plugin_term_details_explain_mimikatz_krawl_and_tools_ready(self):
        prev = {"tools_ready": False}
        cur = {
            "new_mimikatz_ids": ["CORP\\admin|hunter2", "loki|secret"],
            "delta_krawl_hits": 2,
            "delta_krawl_creds": 1,
            "tools_ready": True,
        }
        why = selfcheck.plugin_term_details(prev, cur, "scan", ("idle",))
        self.assertIn("+1.5 x 2 new mimikatz credential(s)", why["mimikatz"])
        self.assertIn("+0.2 x 2 Krawl hit(s)", why["krawl"])
        self.assertIn("+0.5 x 1 Krawl credential(s)", why["krawl"])
        self.assertIn("+0.75 engines newly reached 3+ running", why["tools_ready"])
        zero = selfcheck.plugin_term_details({}, {}, "scan", ("idle",))
        self.assertIn("no new mimikatz credential this tick (+1.5 each)", zero["mimikatz"])
        self.assertIn("+0.2 x 0 Krawl hit(s)", zero["krawl"])
        self.assertIn("+0.5 x 0 Krawl credential(s)", zero["krawl"])
        self.assertIn("engines below 3 running (0)", zero["tools_ready"])
        ready = selfcheck.plugin_term_details(
            {"tools_ready": True}, {"tools_ready": True}, "scan", ("idle",)
        )
        self.assertIn("engines already at/above 3 running before this tick", ready["tools_ready"])
        custom = selfcheck.plugin_term_details(
            prev, cur, "scan", ("idle",), weights={
                "reward_mimikatz_cred": 3.0, "reward_krawl_hit": 1.0,
                "reward_krawl_cred": 2.0, "reward_tools_ready": 1.5,
                "tools_ready_threshold": 5,
            },
        )
        self.assertIn("+3 x 2 new mimikatz credential(s)", custom["mimikatz"])
        self.assertIn("+1 x 2 Krawl hit(s)", custom["krawl"])
        self.assertIn("+2 x 1 Krawl credential(s)", custom["krawl"])
        self.assertIn("+1.5 engines newly reached 5+ running", custom["tools_ready"])

    def test_simulated_reward_tick_renders_new_terms_with_whys(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            report = run_collect(cfg)
            reward = report["reward"]
            self.assertEqual(reward["breakdown_source"], "plugin")
            terms = terms_by_name(report)
            for name in ("flipper", "curiosity", "mimikatz", "krawl", "tools_ready"):
                self.assertIn(name, terms)
                self.assertEqual(terms[name], 0.0, name)
            details = {term["name"]: term["detail"] for term in reward["terms"]}
            self.assertIn("no new Flipper event this tick", details["flipper"])
            self.assertIn("no new Flipper/AP event kind this tick", details["curiosity"])
            self.assertIn("no new mimikatz credential this tick", details["mimikatz"])
            self.assertIn("Krawl hit(s)", details["krawl"])
            self.assertIn("engines already at/above 3 running", details["tools_ready"])
            for term in reward["terms"]:
                self.assertTrue(term["detail"])
                self.assertNotEqual(term["detail"], "from the brain's own breakdown", term["name"])
            # The text report has one line per term, including the new ones.
            text = selfcheck.format_report(report)
            self.assertRegex(text, r"(?m)^\s+flipper\s+\+0\.000\s+no new Flipper event this tick")
            self.assertRegex(text, r"(?m)^\s+curiosity\s+\+0\.000\s+no new Flipper/AP event kind this tick")
            self.assertRegex(text, r"(?m)^\s+mimikatz\s+\+0\.000\s+no new mimikatz credential this tick")
            self.assertRegex(text, r"(?m)^\s+krawl\s+\+0\.000\s+\+0\.2 x 0 Krawl hit")
            self.assertRegex(text, r"(?m)^\s+tools_ready\s+\+0\.000\s+engines already at/above 3 running")
            self.assertAlmostEqual(reward["residual"], 0.0)
            self.assertTrue(reward["breakdown_matches"])

    def test_simulated_tick_crossing_the_threshold_pays_tools_ready(self):
        import plugins.a2c_brain as a2c_brain_module

        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td)
            # running 2 -> 3: +3.0 new crack + 0.5 engine_up + 0.15 drip
            # + 0.75 tools_ready (newly reaching the 3-running threshold).
            reward = selfcheck.simulate_reward_tick(
                a2c_brain_module, None, 2, [], new_engines=1, action="scan",
                state_dir=td,
            )
            self.assertTrue(reward["available"], reward)
            terms = {t["name"]: t["value"] for t in reward["terms"]}
            self.assertAlmostEqual(terms["cracks"], 3.0)
            self.assertAlmostEqual(terms["tools_ready"], 0.75)
            self.assertAlmostEqual(terms["engines_up"], 0.5)
            self.assertAlmostEqual(terms["engines_running"], 0.15)
            self.assertAlmostEqual(reward["total"], 4.40, places=6)
            self.assertAlmostEqual(reward["residual"], 0.0)
            self.assertTrue(reward["breakdown_matches"])
            details = {t["name"]: t["detail"] for t in reward["terms"]}
            self.assertIn("engines newly reached 3+ running", details["tools_ready"])
            # Already ready before the tick (4 -> 5): no tools_ready bonus.
            steady = selfcheck.simulate_reward_tick(
                a2c_brain_module, None, 4, [], new_engines=1, action="scan",
                state_dir=str(Path(td) / "second"),
            )
            steady_terms = {t["name"]: t["value"] for t in steady["terms"]}
            self.assertEqual(steady_terms["tools_ready"], 0.0)
            self.assertAlmostEqual(steady["total"], 3.75, places=6)

    def test_real_brain_flipper_metrics_drive_the_term_details(self):
        with tempfile.TemporaryDirectory() as td:
            from plugins.a2c_brain import A2CBrainPlugin

            plugin = A2CBrainPlugin({
                "enabled": True, "learning": False, "decision_interval": 0,
                "state_path": str(Path(td) / "a2c_state.json"),
                "metasploit_auto": {"enabled": False},
                "companion_brain": {"enabled": False},
            })
            plugin.on_start(None)
            _, m_prev = plugin._build_observation({
                "capture_engines": {"summary": {"running": 1, "error": 0, "failed": 0,
                                                "total": 10}, "cracks": []},
                "krawl_honeypot": {"hits": 2, "creds": 1},
            })
            plugin._last_metrics = m_prev  # as on_tick does between two ticks
            _, m_cur = plugin._build_observation({
                "capture_engines": {
                    "summary": {"running": 4, "error": 0, "failed": 0, "total": 10},
                    "cracks": [{"ssid": "CORP\\admin", "passwd": "hunter2",
                                "key": "CORP\\admin|hunter2",
                                "potfile_source": "mimikatz"}],
                },
                "flipper": {"connected": True, "battery": 73},
                "flipper_events": [{"id": "x1", "type": "subghz"}],
                "krawl_honeypot": {"hits": 5, "creds": 2},
            })
            terms = plugin._reward_terms(m_prev, m_cur, "scan")
            self.assertAlmostEqual(terms["flipper"], 2.5)
            self.assertAlmostEqual(terms["curiosity"], 0.02)
            self.assertAlmostEqual(terms["mimikatz"], 1.5)
            self.assertAlmostEqual(terms["krawl"], 0.2 * 3 + 0.5 * 1)
            self.assertAlmostEqual(terms["tools_ready"], 0.75)
            why = selfcheck.plugin_term_details(
                m_prev, m_cur, "scan", ("idle", "cooldown"),
                weights=selfcheck._brain_weights(plugin),
            )
            self.assertIn("+2 x 1 new Flipper event id(s)", why["flipper"])
            self.assertIn("+0.5 x 1 new type(s)", why["flipper"])
            self.assertIn("+0.02 x 1 new Flipper/AP event kind(s)", why["curiosity"])
            self.assertIn("+1.5 x 1 new mimikatz credential(s)", why["mimikatz"])
            self.assertIn("+0.2 x 3 Krawl hit(s)", why["krawl"])
            self.assertIn("+0.5 x 1 Krawl credential(s)", why["krawl"])
            self.assertIn("+0.75 engines newly reached 3+ running", why["tools_ready"])
            _, m_ap = plugin._build_observation({"bettercap": {
                "ap_count": 4, "client_count": 2, "error_count": 0,
                "last_http_status": 200,
            }})
            ap_why = selfcheck.plugin_term_details(
                m_prev, m_ap, "scan", ("idle", "cooldown"),
                weights=selfcheck._brain_weights(plugin),
            )
            self.assertNotIn("no new Flipper/AP event kind this tick", ap_why["curiosity"])
            self.assertIn("2 new Flipper/AP event kind(s)", ap_why["curiosity"])

    def test_flipper_config_table_and_weight_overrides_reach_selfcheck(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, extra=(
                "[plugins.flipper]\n"
                "enabled = true\n"
                'port = "auto"\n'
                "baud = 115200\n"
                'transport = "auto"\n'
                "poll_interval = 0.25\n"
                "reconnect_seconds = 5.0\n"
                "event_limit = 64\n"
                "mock = false\n"
            ))
            text = cfg.read_text(encoding="utf-8")
            text = text.replace(
                "[plugins.a2c_brain]\n",
                "[plugins.a2c_brain]\n"
                "reward_flipper_event = 5.0\n"
                "reward_mimikatz_cred = 4.0\n"
                "penalty_idle_with_targets = 0.3\n"
                "mask_idle_when_targets = true\n"
                "mask_cooldown_when_degraded = true\n"
                "flipper_seen_limit = 512\n"
                "adaptive_lr = true\n",
            )
            cfg.write_text(text, encoding="utf-8")
            report = run_collect(cfg)
            self.assertEqual(report["hard_failures"], [])
            reward = report["reward"]
            self.assertEqual(reward["breakdown_source"], "plugin")
            details = {term["name"]: term["detail"] for term in reward["terms"]}
            self.assertIn("+5 each id", details["flipper"])
            self.assertNotIn("from the brain's own breakdown", details["flipper"])
            self.assertIn("+4 each", details["mimikatz"])
            self.assertIn("+0.02 x decay level", details["curiosity"])
            # An idle simulated tick with targets present names the extra penalty.
            cur = {"targets_present": True, "curiosity_level": 1.0}
            weights = {"penalty_idle_with_targets": 0.3}
            why = selfcheck.plugin_term_details({}, cur, "idle", ("idle",), weights=weights)
            self.assertIn("-0.3 idle with targets present", why["passive"])

    def test_selfcheck_weight_defaults_match_the_brain(self):
        for key, default in A2CBrainPlugin.DEFAULT_REWARD_WEIGHTS.items():
            self.assertIn(key, selfcheck._PLUGIN_WEIGHT_DEFAULTS, key)
            self.assertAlmostEqual(
                float(selfcheck._PLUGIN_WEIGHT_DEFAULTS[key]), float(default), msg=key
            )
        weights = selfcheck._brain_weights(None)
        self.assertAlmostEqual(weights["reward_flipper_event"], 2.0)
        self.assertAlmostEqual(weights["reward_flipper_new_type"], 0.5)
        self.assertAlmostEqual(weights["reward_curiosity"], 0.02)
        self.assertAlmostEqual(weights["penalty_idle_with_targets"], 0.05)
        self.assertAlmostEqual(weights["reward_mimikatz_cred"], 1.5)
        self.assertAlmostEqual(weights["reward_krawl_hit"], 0.2)
        self.assertAlmostEqual(weights["reward_krawl_cred"], 0.5)
        self.assertAlmostEqual(weights["reward_tools_ready"], 0.75)
        self.assertAlmostEqual(weights["tools_ready_threshold"], 3.0)
        self.assertAlmostEqual(A2CBrainPlugin.DEFAULT_CURIOSITY_DECAY, 0.9)
        self.assertEqual(A2CBrainPlugin.DEFAULT_FLIPPER_SEEN_LIMIT, 512)
        self.assertEqual(A2CBrainPlugin.DEFAULT_MIMIKATZ_SEEN_LIMIT, 512)
        self.assertEqual(A2CBrainPlugin.DEFAULT_TOOLS_READY_THRESHOLD, 3)

    def test_selfcheck_accepts_the_flipper_and_fast_learning_config_tables(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, _ = make_tree(td, extra=(
                "[plugins.flipper]\n"
                "enabled = true\n"
                'port = "auto"\n'
                "baud = 115200\n"
                'transport = "auto"\n'
                "poll_interval = 0.25\n"
                "reconnect_seconds = 5.0\n"
                "event_limit = 64\n"
                "mock = false\n"
            ))
            text = cfg.read_text(encoding="utf-8").replace(
                "[plugins.a2c_brain]\n",
                "[plugins.a2c_brain]\n"
                "adaptive_lr = true\nlr_decay = 0.999\nlr_min_scale = 0.25\n"
                "reward_norm = true\nreward_norm_alpha = 0.01\nreward_norm_floor = 0.05\n"
                "entropy_decay = 0.9999\nentropy_min = 0.002\n"
                "tools_ready_threshold = 3\nmimikatz_seen_limit = 512\n",
            )
            cfg.write_text(text, encoding="utf-8")
            report = run_collect(cfg)
            self.assertEqual(report["hard_failures"], [])
            self.assertEqual(report["exit_code"], 0)
            self.assertTrue(report["reward"]["breakdown_matches"])


if __name__ == "__main__":
    unittest.main()
