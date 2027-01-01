"""Tests for the H4X-Tools (vil/H4X-Tools) integration: engine #16 + plugin.

Covers the capture_engines registry entry, the engine_ids manifest, clone
discovery, the periodic build/after/stand-in hooks, the supervisor state, the
preflight and selfcheck rows, the plugins/h4x_tools.py snapshot + action hook,
the H4X-TOOLS tile, the docs/config blocks and a stubbed-PATH run of both
shell installers.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins import capture_engines as ce
from plugins import h4x_tools as h4x_plugin
from plugins.capture_engines import ENGINES, CaptureEngineSupervisor, build_tools_snapshot

import loki_tiles

try:
    from PIL import Image
except Exception:  # pragma: no cover - Pillow is optional
    Image = None

BASH = shutil.which("bash")
INSTALL_SCRIPT = TOOLS / "install_capture_engines.sh"
PROVISION_SCRIPT = TOOLS / "provision_engines.sh"

SPECS = {spec.name: spec for spec in ENGINES}
H4X_FIXTURE_SCRIPT = '''import sys
print("H4X-Tools build: d1d62d8 - test build")
if "--list-tools" in sys.argv:
    print("Available Tools:")
    print("------------------")
    print("* 01. IP Lookup (--ip, --ip-lookup) - Resolves a hostname or IP address.")
    print("* 02. WhoIs Lookup (--whois, --whois-lookup) - WHOIS lookup for a domain.")
    print("* 03. Local Users (--local-users) - Enumerates local user accounts.")
    print()
    print("Adding Tools:")
    print("------------------")
    print("Create a Python file in tools/ ...")
else:
    print("[+] ran: " + " ".join(sys.argv[1:]))
'''


def _load_tool(name, filename):
    spec = importlib.util.spec_from_file_location(name, TOOLS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_h4x_clone(root, name="h4x-tools", venv=True, git=True, tools=3, script=None,
                    git_url="https://github.com/vil/H4X-Tools.git"):
    """A minimal vil/H4X-Tools checkout: h4xtools.py + tools/ + .git + venv."""
    clone = Path(root) / name
    (clone / "tools").mkdir(parents=True, exist_ok=True)
    (clone / "h4xtools.py").write_text(script or H4X_FIXTURE_SCRIPT, encoding="utf-8")
    (clone / "tools" / "base.py").write_text("# BaseTool\n", encoding="utf-8")
    (clone / "tools" / "ip_lookup.py").write_text(
        'class IpLookup:\n'
        '    id = "ip_lookup"\n'
        '    name = "IP Lookup"\n'
        '    order = 4\n'
        '    aliases = ("--ip", "--ip-lookup")\n',
        encoding="utf-8",
    )
    (clone / "tools" / "whois_lookup.py").write_text(
        'class WhoIs:\n'
        '    id = "whois_lookup"\n'
        '    name = "WhoIs Lookup"\n'
        '    order = 9\n'
        '    aliases = ("--whois", "--whois-lookup")\n',
        encoding="utf-8",
    )
    if tools >= 3 or True:
        (clone / "tools" / "local_users.py").write_text(
            'class LocalUsers:\n'
            '    id = "local_users"\n'
            '    name = "Local Users"\n'
            '    order = 16\n'
            '    aliases = ("--local-users",)\n',
            encoding="utf-8",
        )
    (clone / "requirements.txt").write_text("colorama\nrequests\n", encoding="utf-8")
    if git:
        (clone / ".git" / "refs" / "heads").mkdir(parents=True, exist_ok=True)
        (clone / ".git" / "config").write_text(
            '[remote "origin"]\n\turl = %s\n' % git_url, encoding="utf-8"
        )
        (clone / ".git" / "HEAD").write_text("ref: refs/heads/master\n", encoding="utf-8")
        (clone / ".git" / "refs" / "heads" / "master").write_text(
            "d1d62d858ee4e060fd4de9a632a76e10053ad454\n", encoding="utf-8"
        )
    if venv:
        (clone / ".venv" / "Lib" / "site-packages" / "colorama").mkdir(parents=True, exist_ok=True)
        (clone / ".venv" / "bin").mkdir(parents=True, exist_ok=True)
        (clone / ".venv" / "bin" / "python").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    return clone


def _only_root(root):
    """Patch the clone search so only *root* is scanned (hermetic tests)."""
    return mock.patch.object(
        ce, "h4x_tools_clone_roots", lambda cfg=None: [(Path(root), "config")]
    )


class _FakeProc:
    next_pid = 5000

    def __init__(self, cmd, **kwargs):
        self.cmd = list(cmd) if isinstance(cmd, (list, tuple)) else [cmd]
        self.kwargs = kwargs
        _FakeProc.next_pid += 1
        self.pid = _FakeProc.next_pid
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = -15

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.returncode = -9


class _ProcRecorder:
    def __init__(self):
        self.procs = []

    def __call__(self, cmd, **kwargs):
        proc = _FakeProc(cmd, **kwargs)
        self.procs.append(proc)
        return proc


class _Clock:
    def __init__(self, now=100.0):
        self.now = now

    def __call__(self):
        return self.now


class _Which:
    def __init__(self, installed=()):
        self.installed = set(installed)

    def __call__(self, name):
        return "/usr/bin/" + name if name in self.installed else None


class RegistryAndManifestTests(unittest.TestCase):
    def test_h4x_tools_is_engine_16_at_the_end_of_engines(self):
        names = [spec.name for spec in ENGINES]
        self.assertEqual(len(names), 16)
        self.assertEqual(names[-1], "h4x_tools")
        self.assertEqual(len(set(names)), 16)
        spec = SPECS["h4x_tools"]
        self.assertEqual(spec.mode, "periodic")
        self.assertEqual(spec.kind, "native")
        self.assertEqual(spec.binaries, ("h4x-tools", "h4xtools.py"))
        self.assertEqual(spec.interval, ce.H4X_TOOLS_INTERVAL)
        self.assertIn("H4X-Tools", spec.summary)
        self.assertIs(spec.build, ce.build_h4x_tools)
        self.assertIs(spec.after, ce._after_h4x_tools)
        self.assertIs(spec.standin, ce._standin_h4x_tools)
        self.assertIs(spec.discover, ce.h4x_tools_clone_binary)
        self.assertIn("github.com/vil/H4X-Tools", spec.fix_cmd)
        self.assertIn("git clone", spec.fix_cmd)
        self.assertIn("requirements.txt", spec.install)

    def test_engine_ids_manifest_has_16_engines_in_sync(self):
        manifest = _load_tool("engine_ids_under_test", "engine_ids.py")
        rows = manifest.load_manifest()
        ids = [row["id"] for row in rows]
        self.assertEqual(len(ids), 16)
        self.assertEqual(ids[-1], "h4x_tools")
        last = rows[-1]
        self.assertEqual(last["binaries"], ("h4x-tools", "h4xtools.py"))
        self.assertEqual(last["mode"], "periodic")
        self.assertEqual(last["kind"], "native")
        self.assertEqual(manifest.drift(), [])
        stripped = [{k: v for k, v in row.items() if k != "line"} for row in rows]
        self.assertEqual(manifest.plugin_rows(), stripped)
        result = subprocess.run(
            [sys.executable, str(TOOLS / "engine_ids.py"), "--check"],
            capture_output=True, text=True, cwd=str(ROOT), timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("16 engines in sync", result.stdout)
        count = subprocess.run(
            [sys.executable, str(TOOLS / "engine_ids.py"), "--count"],
            capture_output=True, text=True, cwd=str(ROOT), timeout=120,
        )
        self.assertEqual(count.stdout.strip(), "16")


class CloneDiscoveryTests(unittest.TestCase):
    def test_clone_found_by_config_root_git_remote_or_entry(self):
        with tempfile.TemporaryDirectory() as td:
            clone = _make_h4x_clone(Path(td) / "loki")
            with _only_root(Path(td) / "loki"):
                found = ce.find_h4x_tools_clone({"clone_dir": str(Path(td) / "loki")})
                self.assertEqual(found["path"], str(clone))
                self.assertEqual(found["source"], "config")
                self.assertEqual(found["entry_rel"], "h4xtools.py")
                self.assertTrue(found["git"])
            # renamed checkout recognised by its git remote
            other_root = Path(td) / "other"
            other = other_root / "checkout-src"
            (other / ".git").mkdir(parents=True)
            (other / ".git" / "config").write_text(
                '[remote "origin"]\n\turl = git@github.com:vil/H4X-Tools.git\n', encoding="utf-8"
            )
            with _only_root(other_root):
                self.assertEqual(ce.find_h4x_tools_clone()["path"], str(other))
            # renamed zip extract recognised by h4xtools.py + tools/base.py
            zip_root = Path(td) / "zipped"
            unzipped = zip_root / "whatever"
            (unzipped / "tools").mkdir(parents=True)
            (unzipped / "h4xtools.py").write_text("print('hi')\n", encoding="utf-8")
            (unzipped / "tools" / "base.py").write_text("# base\n", encoding="utf-8")
            with _only_root(zip_root):
                self.assertEqual(ce.find_h4x_tools_clone()["path"], str(unzipped))
            # a directory with neither marker is not a clone
            empty_root = Path(td) / "empty"
            (empty_root / "notes").mkdir(parents=True)
            (empty_root / "notes" / "readme.txt").write_text("hi", encoding="utf-8")
            with _only_root(empty_root):
                self.assertIsNone(ce.find_h4x_tools_clone())
                self.assertEqual(ce.h4x_tools_clone_info(), {"found": False})
                self.assertIsNone(ce.h4x_tools_clone_binary())
            self.assertEqual(
                ce.h4x_tools_clone_roots({"clone_discovery": False}), []
            )

    def test_clone_info_version_catalog_and_venv(self):
        with tempfile.TemporaryDirectory() as td:
            clone = _make_h4x_clone(Path(td) / "loki")
            with _only_root(Path(td) / "loki"):
                info = ce.h4x_tools_clone_info({"clone_dir": str(Path(td) / "loki")})
                self.assertTrue(info["found"])
                self.assertEqual(info["version"], "d1d62d8")
                self.assertEqual(info["tools"], 3)
                self.assertEqual(info["tool_ids"], ["ip_lookup", "whois_lookup", "local_users"])
                self.assertTrue(info["venv"])
                self.assertEqual(info["via"], "venv")
                self.assertTrue(info["launchable"])
                self.assertEqual(Path(info["python"]), clone / ".venv" / "bin" / "python")
                self.assertEqual(ce.h4x_tools_clone_binary({}), info["entry"])
                line = ce.h4x_tools_clone_line(info)
                self.assertIn("h4xtools.py", line)
                self.assertIn("build d1d62d8", line)
                self.assertIn("3 tools", line)
                self.assertEqual(ce.h4x_tools_clone_fix(info), "none — running")
                # explicit python override beats the clone venv
                override = ce.h4x_tools_clone_info({"python": sys.executable})
                self.assertEqual(override["python"], sys.executable)
                self.assertFalse(override["venv"])
                self.assertEqual(override["via"], "python")

    def test_catalog_scan_reads_basetool_metadata(self):
        with tempfile.TemporaryDirectory() as td:
            clone = _make_h4x_clone(Path(td))
            catalog = ce.h4x_tools_catalog(clone)
            self.assertEqual([t["id"] for t in catalog], ["ip_lookup", "whois_lookup", "local_users"])
            ip = catalog[0]
            self.assertEqual(ip["name"], "IP Lookup")
            self.assertEqual(ip["aliases"], ["--ip", "--ip-lookup"])
            self.assertEqual(ip["order"], 4)
            self.assertEqual(ce.h4x_tools_catalog(Path(td) / "missing"), [])

    def test_clone_binary_requires_entry_and_python(self):
        with tempfile.TemporaryDirectory() as td:
            clone = _make_h4x_clone(Path(td), venv=False)
            with _only_root(Path(td)):
                with mock.patch.object(ce.shutil, "which", lambda name: None):
                    with mock.patch.object(ce.sys, "executable", ""):
                        self.assertIsNone(ce.h4x_tools_clone_binary({}))
                        info = ce.h4x_tools_clone_info({"clone_dir": str(td)})
                        self.assertTrue(info["found"])
                        self.assertFalse(info["launchable"])
                        self.assertEqual(info["python"], "")
                        self.assertIn("no python interpreter", ce.h4x_tools_clone_line(info))
                        self.assertIn("python3-venv", ce.h4x_tools_clone_fix(info))
                with mock.patch.object(ce.shutil, "which", lambda name: sys.executable if name == "python3" else None):
                    self.assertTrue(ce.h4x_tools_clone_binary({}))


class BuildAndAfterTests(unittest.TestCase):
    def _write_log(self, run_dir, text):
        log = Path(run_dir) / "logs" / "h4x_tools.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(text, encoding="utf-8")
        return log

    def test_build_defaults_args_override_and_wrapper(self):
        with tempfile.TemporaryDirectory() as td:
            clone = _make_h4x_clone(Path(td))
            entry = str(clone / "h4xtools.py")
            argv = ce.build_h4x_tools({}, {"binary": entry})
            self.assertEqual(Path(argv[0]), clone / ".venv" / "bin" / "python")
            self.assertEqual(argv[1:], [entry, "--list-tools", "--no-internet-check"])
            argv = ce.build_h4x_tools({"args": ["--wifi-finder", "--no-internet-check"]}, {"binary": entry})
            self.assertEqual(argv[-2:], ["--wifi-finder", "--no-internet-check"])
            argv = ce.build_h4x_tools({"args": "--local-users --no-internet-check"}, {"binary": entry})
            self.assertEqual(argv[-2:], ["--local-users", "--no-internet-check"])
            argv = ce.build_h4x_tools({}, {"binary": "/usr/local/bin/h4x-tools"})
            self.assertEqual(argv, ["/usr/local/bin/h4x-tools", "--list-tools", "--no-internet-check"])

    def test_listing_parser_reads_available_tools_block(self):
        text = (
            "H4X-Tools build: d1d62d8 - A modular, terminal-based toolkit.\n"
            "Available Tools:\n"
            "------------------\n"
            "\x1b[94m* 01. IP Lookup (--ip, --ip-lookup) - Resolves a host.\x1b[0m\n"
            "* 02. Port Scanner (--port, --port-scanner) - Concurrently scans a TCP range\n"
            "   and reports open ports.\n"
            "\n"
            "Adding Tools:\n"
            "------------------\n"
            "* 99. Not A Tool (--fake) - must not be parsed\n"
        )
        tools = ce.parse_h4x_tools_listing(ce._h4x_strip_ansi(text))
        self.assertEqual(len(tools), 2)
        self.assertEqual(tools[0]["index"], 1)
        self.assertEqual(tools[0]["name"], "IP Lookup")
        self.assertEqual(tools[0]["aliases"], ["--ip", "--ip-lookup"])
        self.assertEqual(tools[1]["start"] if "start" in tools[1] else tools[1]["name"], "Port Scanner")
        self.assertIn("reports open ports", tools[1]["description"])
        self.assertEqual(ce.parse_h4x_tools_listing("nothing here"), [])

    def test_after_hook_writes_catalog_and_last_output_from_last_run(self):
        with tempfile.TemporaryDirectory() as td:
            paths = ce.resolve_paths({"run_dir": str(Path(td) / "run")})
            old = "H4X-Tools build: old0000\nAvailable Tools:\n---\n* 01. Old (--old) - old\n\n"
            new = (
                "H4X-Tools build: d1d62d8 - A modular toolkit.\n"
                "Available Tools:\n------------------\n"
                "* 01. IP Lookup (--ip, --ip-lookup) - Resolves a host.\n"
                "* 02. WhoIs Lookup (--whois, --whois-lookup) - WHOIS query.\n"
                "\nAdding Tools:\n"
            )
            log = self._write_log(paths["run_dir"], old + new)
            env = {"paths": paths, "rc": 0, "log_path": str(log), "run_dir": str(paths["run_dir"])}
            note = ce._after_h4x_tools({}, env)
            self.assertIn("H4X-Tools d1d62d8: 2 tools", note["detail"])
            self.assertIn("h4x/h4x_tools_catalog.json", note["detail"])
            out = paths["run_dir"] / "h4x"
            catalog = json.loads((out / "h4x_tools_catalog.json").read_text(encoding="utf-8"))
            self.assertEqual(catalog["count"], 2)
            self.assertEqual(catalog["build"], "d1d62d8")
            self.assertEqual(catalog["rc"], 0)
            self.assertTrue(catalog["ok"])
            self.assertEqual([t["name"] for t in catalog["tools"]], ["IP Lookup", "WhoIs Lookup"])
            last = (out / "h4x_tools_last.txt").read_text(encoding="utf-8")
            self.assertIn("d1d62d8", last)
            self.assertNotIn("old0000", last)
            self.assertIn("* 01. IP Lookup", last)

    def test_after_hook_reports_failed_run(self):
        with tempfile.TemporaryDirectory() as td:
            paths = ce.resolve_paths({"run_dir": str(Path(td) / "run")})
            log = self._write_log(
                paths["run_dir"],
                "H4X-Tools build: d1d62d8 - test\nTraceback (most recent call last):\n"
                "  File \"h4xtools.py\", line 25, in <module>\n    from colorama import Fore\n"
                "ModuleNotFoundError: No module named 'colorama'\n",
            )
            env = {"paths": paths, "rc": 1, "log_path": str(log)}
            note = ce._after_h4x_tools({}, env)
            self.assertIn("exited 1", note["detail"])
            self.assertIn("ModuleNotFoundError", note["detail"])
            catalog = json.loads(
                (paths["run_dir"] / "h4x" / "h4x_tools_catalog.json").read_text(encoding="utf-8")
            )
            self.assertEqual(catalog["rc"], 1)
            self.assertFalse(catalog["ok"])

    def test_standin_writes_marker_and_explains_state(self):
        with tempfile.TemporaryDirectory() as td:
            paths = ce.resolve_paths({"run_dir": str(Path(td) / "run")})
            empty = Path(td) / "empty"
            empty.mkdir()
            with _only_root(empty):
                note = ce._standin_h4x_tools({}, {"paths": paths, "run_dir": str(paths["run_dir"])})
            self.assertIn("Python stand-in (not h4xtools)", note["detail"])
            self.assertIn("no H4X-Tools clone found", note["detail"])
            self.assertIn("github.com/vil/H4X-Tools", note["detail"])
            marker = paths["run_dir"] / ce.H4X_TOOLS_STANDIN_FILE
            self.assertTrue(marker.exists())
            data = json.loads(marker.read_text(encoding="utf-8"))
            self.assertFalse(data["found"])
            self.assertEqual(data["tools"], 0)
            # clone present but no interpreter -> the detail names that
            clone = _make_h4x_clone(Path(td) / "loki", venv=False)
            with _only_root(Path(td) / "loki"):
                with mock.patch.object(ce.shutil, "which", lambda name: None):
                    with mock.patch.object(ce.sys, "executable", ""):
                        note = ce._standin_h4x_tools(
                            {"clone_dir": str(Path(td) / "loki")},
                            {"paths": paths, "run_dir": str(paths["run_dir"])},
                        )
            self.assertIn("no python interpreter", note["detail"])
            data = json.loads(marker.read_text(encoding="utf-8"))
            self.assertTrue(data["found"])
            self.assertEqual(data["tools"], 3)
            self.assertEqual(data["version"], "d1d62d8")


class SupervisorTests(unittest.TestCase):
    def _supervisor(self, td, cfg, which=None, procs=None, clock=None):
        return CaptureEngineSupervisor(
            {"run_dir": str(Path(td) / "run"), "engines": {"h4x_tools": cfg}},
            specs=[SPECS["h4x_tools"]],
            proc_factory=procs or _ProcRecorder(),
            which=which or _Which(),
            clock=clock or _Clock(100.0),
        )

    def test_supervisor_discovers_clone_launches_reaps_and_writes_catalog(self):
        with tempfile.TemporaryDirectory() as td:
            clone = _make_h4x_clone(Path(td) / "loki")
            cfg = {"clone_dir": str(Path(td) / "loki")}
            procs = _ProcRecorder()
            with _only_root(Path(td) / "loki"):
                sup = self._supervisor(td, cfg, procs=procs)
                sup.start()
                state = sup.state
                engine = state["engines"]["h4x_tools"]
                self.assertEqual(engine["status"], "running")
                self.assertEqual(engine["binary"], str(clone / "h4xtools.py"))
                self.assertEqual(engine["binary_source"], "clone")
                self.assertEqual(state["h4x_tools_clone"]["found"], True)
                self.assertEqual(state["h4x_tools_clone"]["version"], "d1d62d8")
                self.assertEqual(state["h4x_tools_clone"]["tools"], 3)
                self.assertEqual(engine["clone"]["path"], str(clone))
                self.assertEqual(len(procs.procs), 1)
                cmd = procs.procs[0].cmd
                self.assertEqual(Path(cmd[0]), clone / ".venv" / "bin" / "python")
                self.assertEqual(cmd[1], str(clone / "h4xtools.py"))
                self.assertEqual(cmd[2:], ["--list-tools", "--no-internet-check"])
                # the run finishes: the after hook parses the log and stores the catalog
                log = Path(td) / "run" / "logs" / "h4x_tools.log"
                log.parent.mkdir(parents=True, exist_ok=True)
                log.write_text(H4X_FIXTURE_SCRIPT.replace("import sys", ""), encoding="utf-8")
                out_log = (
                    "H4X-Tools build: d1d62d8 - test build\n"
                    "Available Tools:\n------------------\n"
                    "* 01. IP Lookup (--ip, --ip-lookup) - Resolves a hostname or IP address.\n"
                    "* 02. WhoIs Lookup (--whois, --whois-lookup) - WHOIS lookup for a domain.\n"
                    "\nAdding Tools:\n"
                )
                log.write_text(out_log, encoding="utf-8")
                procs.procs[0].returncode = 0
                sup.tick(130.0)
                engine = sup.state["engines"]["h4x_tools"]
                self.assertEqual(engine["status"], "idle")
                self.assertIn("H4X-Tools d1d62d8: 2 tools", engine["reason"])
                self.assertEqual(engine["next_run"], 130.0 + ce.H4X_TOOLS_INTERVAL)
                out = Path(td) / "run" / "h4x"
                self.assertTrue((out / "h4x_tools_catalog.json").exists())
                self.assertTrue((out / "h4x_tools_last.txt").exists())
                sup.stop()

    def test_supervisor_reports_failed_periodic_run(self):
        with tempfile.TemporaryDirectory() as td:
            clone = _make_h4x_clone(Path(td) / "loki")
            procs = _ProcRecorder()
            with _only_root(Path(td) / "loki"):
                sup = self._supervisor(td, {"clone_dir": str(Path(td) / "loki")}, procs=procs)
                sup.start()
                log = Path(td) / "run" / "logs" / "h4x_tools.log"
                log.parent.mkdir(parents=True, exist_ok=True)
                log.write_text(
                    "Traceback (most recent call last):\n"
                    "ModuleNotFoundError: No module named 'colorama'\n",
                    encoding="utf-8",
                )
                procs.procs[0].returncode = 1
                sup.tick(130.0)
                engine = sup.state["engines"]["h4x_tools"]
                self.assertEqual(engine["status"], "idle")
                self.assertEqual(engine["last_error"], "exit code 1")
                self.assertIn("exited 1", engine["reason"])
                self.assertIn("ModuleNotFoundError", engine["reason"])
                sup.stop()

    def test_supervisor_standin_without_clone_leaves_marker(self):
        with tempfile.TemporaryDirectory() as td:
            empty = Path(td) / "empty"
            empty.mkdir()
            with _only_root(empty):
                sup = self._supervisor(td, {"clone_dir": str(empty)})
                sup.start()
                state = sup.state
                engine = state["engines"]["h4x_tools"]
                self.assertEqual(engine["status"], "degraded")
                self.assertTrue(engine["standin"])
                self.assertEqual(engine["binary_source"], "standin")
                self.assertIn("no H4X-Tools clone found", engine["reason"])
                self.assertIn("STAND-IN", engine["reason"])
                self.assertFalse(state["h4x_tools_clone"]["found"])
                self.assertTrue((Path(td) / "run" / "h4x-standin.json").exists())
                sup.stop()

    def test_tools_snapshot_lists_h4x_clone_row_and_plugin_row(self):
        with tempfile.TemporaryDirectory() as td:
            clone = _make_h4x_clone(Path(td) / "loki")
            with _only_root(Path(td) / "loki"):
                sup = self._supervisor(td, {"clone_dir": str(Path(td) / "loki")})
                sup.start()
                snapshot = sup.state
                plugin_state = {
                    "enabled": True, "available": True, "found": True,
                    "path": str(clone), "version": "d1d62d8", "tools": 3,
                    "deps": True, "last_result": "H4X-Tools d1d62d8: 3 tools",
                    "lines": ["build d1d62d8 · 3 tools"], "actions": [],
                }
                shared = {"capture_engines": snapshot, "h4x_tools": plugin_state,
                          "plugins": [{"name": "h4x_tools"}]}
                tools = build_tools_snapshot(shared, snapshot)
                rows = [item for item in tools["items"] if item["id"] == "h4x_tools:clone"]
                self.assertEqual(len(rows), 1)
                row = rows[0]
                self.assertEqual(row["name"], "h4x-tools clone")
                self.assertEqual(row["state"], "RUN")
                self.assertIn(str(clone), row["reason"])
                self.assertIn("d1d62d8", row["reason"])
                engine_item = next(i for i in tools["items"] if i["id"] == "engine:h4x_tools")
                self.assertEqual(engine_item["clone"]["path"], str(clone))
                plugin_rows = [i for i in tools["items"] if i["id"] == "plugin:h4x_tools"]
                self.assertEqual(len(plugin_rows), 1)
                self.assertEqual(plugin_rows[0]["state"], "RUN")
                self.assertIn("H4X-Tools d1d62d8", plugin_rows[0]["reason"])
                json.dumps(tools)
                sup.stop()
            # without a clone: no clone row
            plain = build_tools_snapshot({}, {})
            self.assertFalse(any(i["id"] == "h4x_tools:clone" for i in plain["items"]))
            # plugin rows reflect the snapshot states
            plugins = [{"name": "h4x_tools"}]
            missing = build_tools_snapshot({"plugins": plugins, "h4x_tools": {
                "enabled": True, "available": False, "found": False}})
            row = next(i for i in missing["items"] if i["id"] == "plugin:h4x_tools")
            self.assertEqual(row["state"], "DEGR")
            self.assertIn("no clone found", row["reason"])
            deps_missing = build_tools_snapshot({"plugins": plugins, "h4x_tools": {
                "enabled": True, "available": True, "found": True, "path": "/opt/loki/h4x-tools",
                "version": "d1d62d8", "tools": 18, "deps": False, "last_result": "ready"}})
            row = next(i for i in deps_missing["items"] if i["id"] == "plugin:h4x_tools")
            self.assertEqual(row["status"], "degraded")
            self.assertIn("deps missing", row["reason"])
            off = build_tools_snapshot({"plugins": plugins, "h4x_tools": {"enabled": False}})
            row = next(i for i in off["items"] if i["id"] == "plugin:h4x_tools")
            self.assertEqual(row["state"], "OFF")


class PreflightAndSelfcheckTests(unittest.TestCase):
    def test_preflight_engine_table_has_h4x_row(self):
        preflight = _load_tool("loki_preflight_h4x", "preflight.py")
        table = preflight._engine_table()
        names = [meta["name"] for meta in table]
        self.assertEqual(len(names), 16)
        self.assertEqual(names[-1], "h4x_tools")
        meta = table[-1]
        self.assertEqual(meta["mode"], "periodic")
        self.assertEqual(tuple(meta["binaries"]), ("h4x-tools", "h4xtools.py"))
        self.assertTrue(meta.get("fix_cmd"))
        static = {entry["name"]: entry for entry in preflight.ENGINE_TABLE}
        self.assertIn("h4x_tools", static)
        self.assertIn("github.com/vil/H4X-Tools", static["h4x_tools"]["install"])
        self.assertIn("stand-in", static["h4x_tools"]["fallback"])

    def test_preflight_check_engines_ok_from_path_and_from_clone(self):
        preflight = _load_tool("loki_preflight_h4x2", "preflight.py")
        meta = next(m for m in preflight._engine_table() if m["name"] == "h4x_tools")
        esp32 = {"detail": ""}
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.toml"
            cfg_path.write_text(
                "[plugins.capture_engines]\nenabled = true\n\n"
                "[plugins.capture_engines.engines.h4x_tools]\nclone_dir = \"%s\"\n"
                % (Path(td) / "loki").as_posix(),
                encoding="utf-8",
            )
            config = preflight.load_config(str(cfg_path))
            # on PATH via the h4x-tools wrapper
            rows = preflight.check_engines(_Which({"h4x-tools"}), config, esp32, {}, table=[meta])
            self.assertEqual(rows[0]["status"], "ok")
            self.assertEqual(rows[0]["binary"], "h4x-tools")
            # nothing on PATH: the clone entry is found through discover
            clone = _make_h4x_clone(Path(td) / "loki")
            with _only_root(Path(td) / "loki"):
                rows = preflight.check_engines(_Which(), config, esp32, {}, table=[meta])
            self.assertEqual(rows[0]["status"], "ok")
            self.assertEqual(rows[0]["binary"], "h4xtools.py")
            self.assertEqual(rows[0]["path"], str(clone / "h4xtools.py"))
            # neither: missing, with the stand-in fallback wording
            empty = Path(td) / "empty"
            empty.mkdir()
            cfg_path.write_text(
                "[plugins.capture_engines]\nenabled = true\n\n"
                "[plugins.capture_engines.engines.h4x_tools]\nclone_dir = \"%s\"\n"
                % empty.as_posix(),
                encoding="utf-8",
            )
            config = preflight.load_config(str(cfg_path))
            with _only_root(empty):
                rows = preflight.check_engines(_Which(), config, esp32, {}, table=[meta])
            self.assertEqual(rows[0]["status"], "missing")
            self.assertIn("Python stand-in", rows[0]["detail"])

    def test_selfcheck_engine_row_and_standin_marker(self):
        selfcheck = _load_tool("loki_selfcheck_h4x", "selfcheck.py")
        with tempfile.TemporaryDirectory() as td:
            run = Path(td) / "run"
            paths = ce.resolve_paths({"run_dir": str(run)})
            clone = _make_h4x_clone(Path(td) / "loki")
            data = {"plugins": {"capture_engines": {"engines": {
                "h4x_tools": {"clone_dir": str(Path(td) / "loki")}}}}}
            with _only_root(Path(td) / "loki"):
                rows = selfcheck.probe_engines(
                    ce, data, procs=None, which=_Which(), paths=paths,
                )
            row = next(r for r in rows if r["name"] == "h4x_tools")
            self.assertEqual(row["mode"], "periodic")
            self.assertEqual(row["binary"], str(clone / "h4xtools.py"))
            self.assertEqual(row["status"], "on-path")
            self.assertIn("clone binary", row["detail"])
            self.assertIn("(periodic job)", row["detail"])
            self.assertTrue(row["counted_running"])
            # stand-in marker + missing binary
            marker = run / "h4x-standin.json"
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(json.dumps({"found": False}), encoding="utf-8")
            self.assertIn(marker, selfcheck._standin_markers("h4x_tools", paths))
            empty = Path(td) / "empty"
            empty.mkdir()
            data = {"plugins": {"capture_engines": {"engines": {
                "h4x_tools": {"clone_dir": str(empty)}}}}}
            with _only_root(empty):
                rows = selfcheck.probe_engines(
                    ce, data, procs=None, which=_Which(), paths=paths,
                )
            row = next(r for r in rows if r["name"] == "h4x_tools")
            self.assertEqual(row["status"], "standin")
            self.assertTrue(row["standin"])
            self.assertFalse(row["counted_running"])
            self.assertIn("h4x-standin.json", row["detail"])


class PluginTests(unittest.TestCase):
    def _plugin(self, td, clone_root, **cfg):
        clone = _make_h4x_clone(clone_root)
        options = {"clone_dir": str(clone_root), "out_dir": str(Path(td) / "run" / "h4x"),
                   "state_dir": str(Path(td) / "state"),
                   "refresh_interval": 0.5, "python": sys.executable}
        options.setdefault("auto_run", False)
        options.update(cfg)
        plugin = h4x_plugin.H4xToolsPlugin(options)
        shared = {}
        loki = type("Loki", (), {"shared_state": shared})()
        return plugin, shared, loki, clone

    def test_snapshot_contract_and_action_hook(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "loki"
            root.mkdir()
            with _only_root(root):
                plugin, shared, loki, clone = self._plugin(td, root)
                plugin.on_start(loki)
                plugin.on_tick(shared)
                snap = shared["h4x_tools"]
                for key in ("available", "path", "version", "last_run", "last_result", "lines", "actions"):
                    self.assertIn(key, snap)
                self.assertTrue(snap["available"])
                self.assertEqual(snap["path"], str(clone))
                self.assertEqual(snap["version"], "d1d62d8")
                self.assertEqual(snap["tools"], 3)
                self.assertIs(snap["deps"], True)
                self.assertEqual(snap["state"], "RUN")
                self.assertEqual(snap["action_names"],
                                 ["tools", "ip", "whois", "port", "wifi", "wifi_vault", "local_users", "fake_info"])
                self.assertEqual([a["id"] for a in snap["actions"]], snap["action_names"])
                for action in snap["actions"]:
                    self.assertEqual(set(action), {"id", "label", "target", "help", "enabled"})
                    self.assertTrue(action["enabled"])
                self.assertTrue(any("build d1d62d8" in line for line in snap["lines"]))
                self.assertTrue(callable(shared["h4x_tools_action"]))
                self.assertEqual(plugin.state, snap)
                json.dumps(snap, allow_nan=False)
                # next frame re-publishes the same callable and snapshot
                frame = {}
                plugin.on_tick(frame)
                self.assertIs(frame["h4x_tools_action"], shared["h4x_tools_action"])
                self.assertIn("h4x_tools", frame)
                plugin.on_stop()

    def test_actions_run_real_flags_and_write_output(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "loki"
            root.mkdir()
            with _only_root(root):
                plugin, shared, loki, clone = self._plugin(td, root)
                plugin.on_start(loki)
                hook = shared["h4x_tools_action"]
                res = hook("tools")
                self.assertTrue(res["ok"], res)
                self.assertEqual(res["rc"], 0)
                self.assertEqual(res["args"], ["--list-tools", "--no-internet-check"])
                self.assertEqual(res["message"], "tools: 3 listed")
                self.assertTrue(Path(res["output_file"]).is_file())
                self.assertTrue(Path(res["output_file"]).parent == Path(td) / "run" / "h4x")
                res = hook("ip", "example.com")
                self.assertTrue(res["ok"], res)
                self.assertEqual(res["args"], ["--ip", "example.com", "--no-internet-check"])
                self.assertIn("--ip example.com", res["message"])
                self.assertEqual(res["source"], "hook")
                res = hook("port", {"target": "10.0.0.5", "range": 50})
                self.assertTrue(res["ok"], res)
                self.assertEqual(res["args"], ["--port", "10.0.0.5", "--port-range", "50", "--no-internet-check"])
                res = hook("wifi", source="tile")
                self.assertEqual(res["args"], ["--wifi-finder", "--no-internet-check"])
                self.assertEqual(res["source"], "tile")
                res = hook("local-users")
                self.assertEqual(res["action"], "local_users")
                res = hook("fake_info")
                self.assertTrue(res["ok"])
                snap = shared["h4x_tools"]
                self.assertEqual(snap["last_action"]["action"], "fake_info")
                self.assertIn("last fake_info", snap["lines"][-1])
                self.assertIsInstance(snap["last_run"], float)
                files = sorted(p.name for p in (Path(td) / "run" / "h4x").glob("*.txt"))
                self.assertTrue(any(name.startswith("tools-") for name in files))
                self.assertTrue(any(name.startswith("ip-") for name in files))
                self.assertEqual(plugin.action("whois", "example.org")["args"],
                                 ["--whois", "example.org", "--no-internet-check"])
                plugin.on_stop()

    def test_action_errors_and_unavailable_clone(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "loki"
            root.mkdir()
            with _only_root(root):
                plugin, shared, loki, clone = self._plugin(td, root)
                plugin.on_start(loki)
                hook = shared["h4x_tools_action"]
                res = hook("nope")
                self.assertFalse(res["ok"])
                self.assertIn("unknown action", res["error"])
                self.assertIn("tools", res["error"])
                res = hook("ip")
                self.assertFalse(res["ok"])
                self.assertIn("needs a target", res["error"])
                res = hook("whois", "")
                self.assertFalse(res["ok"])
            empty = Path(td) / "empty"
            empty.mkdir()
            with _only_root(empty):
                plugin2 = h4x_plugin.H4xToolsPlugin({"clone_dir": str(empty),
                                                     "out_dir": str(Path(td) / "run" / "h4x"),
                                                     "state_dir": str(Path(td) / "state")})
                shared2 = {}
                plugin2.on_start(type("Loki", (), {"shared_state": shared2})())
                res = shared2["h4x_tools_action"]("ip", "example.com")
                self.assertFalse(res["ok"])
                self.assertEqual(res["error"], "unavailable")
                self.assertIn("not available", res["message"])
                self.assertIn("github.com/vil/H4X-Tools", res["message"])
                snap = shared2["h4x_tools"]
                self.assertFalse(snap["available"])
                self.assertFalse(snap["found"])
                self.assertEqual(snap["tag"], "FB")
                self.assertIn("no clone", snap["lines"][0])

    def test_action_timeout_is_reported(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "loki"
            root.mkdir()
            with _only_root(root):
                plugin, shared, loki, clone = self._plugin(td, root)
                plugin.on_start(loki)
                expired = subprocess.TimeoutExpired(cmd="h4xtools.py", timeout=25, output="partial line")
                with mock.patch.object(h4x_plugin.subprocess, "run", side_effect=expired):
                    res = shared["h4x_tools_action"]("ip", "example.com")
                self.assertFalse(res["ok"])
                self.assertEqual(res["rc"], 124)
                self.assertIn("timed out", res["message"])

    def test_disabled_plugin_snapshot_is_opt(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "loki"
            root.mkdir()
            with _only_root(root):
                plugin, shared, loki, clone = self._plugin(td, root, enabled=False)
                plugin.on_start(loki)
                snap = shared["h4x_tools"]
                self.assertFalse(snap["enabled"])
                self.assertEqual(snap["tag"], "OPT")


    def test_outputs_run_dir_and_vault_mirror(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "loki"
            root.mkdir()
            out = Path(td) / "run" / "h4x"
            vault = Path(td) / "state" / "vault" / "events" / "h4x"
            with _only_root(root):
                plugin, shared, loki, clone = self._plugin(td, root)
                plugin.on_start(loki)
                # nothing produced yet: no vault dir is created
                self.assertFalse(vault.exists())
                snap = shared["h4x_tools"]
                self.assertEqual(snap["run_dir"], str(out))
                self.assertEqual(snap["out_dir"], str(out))
                self.assertEqual(snap["vault_dir"], str(vault))
                self.assertEqual(snap["outputs"], [])
                # an action writes <run_dir>/h4x/<action>-<stamp>.txt and mirrors it
                res = shared["h4x_tools_action"]("ip", "example.com")
                self.assertTrue(res["ok"], res)
                out_file = Path(res["output_file"])
                self.assertEqual(out_file.parent, out)
                snap = shared["h4x_tools"]
                self.assertIn(str(out_file), snap["outputs"])
                self.assertTrue(vault.is_dir())
                self.assertTrue((vault / out_file.name).is_file())
                latest = json.loads((vault / "latest.json").read_text(encoding="utf-8"))
                self.assertEqual(latest["run_dir"], str(out))
                self.assertEqual(latest["source"], "h4x_tools")
                self.assertIn(str(out_file), latest["outputs"])
                self.assertEqual(latest["last_action"]["action"], "ip")
                self.assertEqual(latest["last_action"]["output_file"], str(out_file))
                json.dumps(latest)
                # the catalog run also lands in the vault
                res = shared["h4x_tools_action"]("tools")
                self.assertTrue(res["ok"], res)
                vault = Path(td) / "state" / "vault" / "events" / "h4x"
                self.assertTrue((vault / Path(res["output_file"]).name).is_file())
                latest = json.loads((vault / "latest.json").read_text(encoding="utf-8"))
                self.assertEqual(latest["last_action"]["action"], "tools")
                self.assertIn("tools: 3 listed", latest["last_result"])
                # the mirror can be switched off
                plugin_off = h4x_plugin.H4xToolsPlugin({
                    "clone_dir": str(root), "out_dir": str(out),
                    "state_dir": str(Path(td) / "state2"), "vault_events": False,
                    "python": sys.executable})
                with _only_root(root):
                    plugin_off.on_start(type("Loki", (), {"shared_state": {}})())
                    plugin_off.run_action("ip", "example.com")
                self.assertFalse((Path(td) / "state2" / "vault").exists())

    def test_vault_mirror_picks_up_engine_catalog_on_refresh(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "loki"
            root.mkdir()
            out = Path(td) / "run" / "h4x"
            out.mkdir(parents=True)
            (out / "h4x_tools_catalog.json").write_text(json.dumps({
                "updated": time.time(), "rc": 0, "ok": True, "build": "d1d62d8",
                "count": 3, "tools": []}), encoding="utf-8")
            (out / "h4x_tools_last.txt").write_text("H4X-Tools build: d1d62d8\n", encoding="utf-8")
            with _only_root(root):
                plugin = h4x_plugin.H4xToolsPlugin({
                    "clone_dir": str(root), "out_dir": str(out),
                    "state_dir": str(Path(td) / "state"), "python": sys.executable})
                shared = {}
                plugin.on_start(type("Loki", (), {"shared_state": shared})())
            snap = shared["h4x_tools"]
            names = [Path(p).name for p in snap["outputs"]]
            self.assertEqual(names[0], "h4x_tools_catalog.json")
            self.assertIn("h4x_tools_last.txt", names)
            vault = Path(td) / "state" / "vault" / "events" / "h4x"
            self.assertTrue((vault / "h4x_tools_catalog.json").is_file())
            self.assertTrue((vault / "h4x_tools_last.txt").is_file())
            latest = json.loads((vault / "latest.json").read_text(encoding="utf-8"))
            self.assertEqual(latest["tools"], 3)
            self.assertIn("3 tools", latest["last_result"])

    def test_catalog_file_drives_last_result_and_counts(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "loki"
            root.mkdir()
            out = Path(td) / "run" / "h4x"
            out.mkdir(parents=True)
            catalog = {
                "updated": time.time() + 5, "rc": 0, "ok": True, "build": "d1d62d8",
                "count": 18,
                "tools": [{"index": 1, "name": "IP Lookup", "aliases": ["--ip"], "description": "x"}],
            }
            (out / "h4x_tools_catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
            with _only_root(root):
                plugin, shared, loki, clone = self._plugin(td, root)
                plugin.on_start(loki)
                snap = shared["h4x_tools"]
                self.assertEqual(snap["tools"], 18)
                self.assertEqual(snap["version"], "d1d62d8")
                self.assertIn("18 tools", snap["last_result"])
                self.assertEqual(snap["catalog"]["count"], 18)
                self.assertIsInstance(snap["last_run"], float)
                self.assertTrue(any("18 tools" in line for line in snap["lines"]))


class TileTests(unittest.TestCase):
    def _state(self, **over):
        state = {
            "enabled": True, "available": True, "found": True,
            "path": "/opt/loki/h4x-tools", "version": "d1d62d8", "tools": 18,
            "deps": True, "last_result": "H4X-Tools d1d62d8: 18 tools",
            "last_action": None,
        }
        state.update(over)
        return state

    def test_tile_is_fixed_known_and_never_duplicated(self):
        self.assertIn("h4x-tools", loki_tiles.KNOWN_TILE_IDS)
        self.assertIn("h4x_tools", loki_tiles._COVERED_PLUGIN_NAMES)
        shared = {"plugins": [{"name": "h4x_tools"}], "h4x_tools": self._state()}
        tiles = loki_tiles.collect_tiles(shared)
        h4x = [t for t in tiles if t["id"] == "h4x-tools"]
        self.assertEqual(len(h4x), 1)
        self.assertFalse(any(t["id"] == "h4x_tools" for t in tiles))
        self.assertEqual(h4x[0]["title"], "H4X-TOOLS")
        self.assertEqual(h4x[0]["page"], "tools")
        self.assertEqual(h4x[0]["tag"], "RUN")
        json.dumps(tiles)
        # the fixed tile is the newest one: right after badusb (or after the
        # flipper tile when that one is present) and before the extra plugins
        ids = [t["id"] for t in tiles]
        self.assertEqual(ids.index("h4x-tools"), len(loki_tiles.KNOWN_TILE_IDS) - 1)
        if "flipper" in loki_tiles.KNOWN_TILE_IDS:
            self.assertEqual(ids.index("h4x-tools"), ids.index("flipper") + 1)
        else:
            self.assertEqual(ids.index("h4x-tools"), ids.index("badusb") + 1)

    def test_tile_tags_and_lines_for_each_state(self):
        run = loki_tiles._tile_h4x_tools({"h4x_tools": self._state()})
        self.assertEqual(run["tag"], "RUN")
        self.assertIn("build d1d62d8", run["lines"][0])
        self.assertIn("18 tools", run["lines"][0])
        self.assertIn("H4X-Tools d1d62d8: 18 tools", run["lines"][1])
        last = loki_tiles._tile_h4x_tools({"h4x_tools": self._state(
            last_action={"action": "ip", "message": "ip: 12 lines"})})
        self.assertEqual(last["tag"], "RUN")
        self.assertIn("last ip: ip: 12 lines", last["lines"][1])
        deps = loki_tiles._tile_h4x_tools({"h4x_tools": self._state(deps=False, available=True)})
        self.assertEqual(deps["tag"], "FB")
        self.assertIn("deps fb", deps["lines"][1])
        self.assertIn("pip install -r requirements.txt", deps["lines"][1])
        needs = loki_tiles._tile_h4x_tools({"h4x_tools": self._state(available=False, found=True)})
        self.assertEqual(needs["tag"], "FB")
        self.assertIn("needs python3", needs["lines"][0])
        none = loki_tiles._tile_h4x_tools({"h4x_tools": self._state(available=False, found=False)})
        self.assertEqual(none["tag"], "FB")
        self.assertIn("no clone", none["lines"][0])
        off = loki_tiles._tile_h4x_tools({"h4x_tools": self._state(enabled=False)})
        self.assertEqual(off["tag"], "OPT")
        absent = loki_tiles._tile_h4x_tools({})
        self.assertEqual(absent["tag"], "OPT")
        self.assertEqual(absent["title"], "H4X-TOOLS")

    @unittest.skipUnless(Image is not None, "Pillow is required to render tiles")
    def test_tile_renders_on_480x320_with_accent(self):
        frame, tiles = loki_tiles.render_tiles(
            {"h4x_tools": self._state()}, 480, 320, top=4, bottom=34
        )
        tile = next(t for t in tiles if t["id"] == "h4x-tools")
        self.assertGreaterEqual(tile["h"], 26)
        self.assertGreater(tile["w"], 40)
        self.assertGreaterEqual(tile["x"], 4)
        self.assertLessEqual(tile["x"] + tile["w"], 476)
        self.assertEqual(frame.getpixel((tile["x"] + 1, tile["y"] + tile["h"] // 2)), tuple(tile["color"]))


class DocsAndConfigTests(unittest.TestCase):
    def test_config_example_has_commented_h4x_blocks(self):
        text = (ROOT / "config.example.toml").read_text(encoding="utf-8")
        self.assertIn("# [plugins.h4x_tools]", text)
        self.assertIn("# [plugins.capture_engines.engines.h4x_tools]", text)
        self.assertIn('args = ["--list-tools", "--no-internet-check"]', text)
        self.assertIn("clone_dir =", text)
        data = tomllib.loads(text)
        self.assertNotIn("h4x_tools", data.get("plugins", {}))
        plugins_section = data.get("plugins", {})
        engines = (plugins_section.get("capture_engines") or {}).get("engines") or {}
        self.assertNotIn("h4x_tools", engines)

    def test_docs_cover_install_actions_outputs_troubleshooting(self):
        doc = (ROOT / "docs" / "H4X_TOOLS.md").read_text(encoding="utf-8")
        self.assertGreater(len(doc), 4000)
        for needle in (
            "github.com/vil/H4X-Tools", "h4xtools.py", "--list-tools",
            "--no-internet-check", "tools/install_capture_engines.sh",
            "h4x_tools_catalog.json", "h4x-standin.json", "Troubleshooting",
            "engine_ids.py --check", "h4x_tools_action", "H4X-TOOLS",
            "requirements.txt", "h4xtools.py --list-tools",
        ):
            self.assertIn(needle, doc, needle)
        for action in h4x_plugin.action_names():
            self.assertIn(action, doc, action)


CORE_UTILITIES = (
    "awk", "bash", "cat", "chmod", "cp", "cut", "date", "dirname", "env",
    "find", "grep", "head", "id", "install", "ln", "ls", "mkdir", "mktemp",
    "nproc", "rm", "sed", "tee", "timeout", "tr", "uname",
)

GIT_CLONE_STUB = """#!/bin/sh
echo "git $*" >> "$LOKI_TEST_LOG"
is_clone=0
last=""
for a in "$@"; do
  [ "$a" = "clone" ] && is_clone=1
  last="$a"
done
if [ "$is_clone" = "1" ] && [ -n "$last" ]; then
  mkdir -p "$last/tools" "$last/.git"
  printf 'print("H4X-Tools build: stub0001")\n' > "$last/h4xtools.py"
  printf '# base\n' > "$last/tools/base.py"
  printf 'colorama\nrequests\n' > "$last/requirements.txt"
  exit 0
fi
exit 1
"""


@unittest.skipUnless(BASH, "bash is required to run the capture engine scripts")
class AutoRunTests(unittest.TestCase):
    def _wait(self, predicate, timeout=4.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return predicate()

    def _plugin(self, td, **cfg):
        root = Path(td) / "loki"
        root.mkdir(exist_ok=True)
        clone = _make_h4x_clone(root)
        options = {
            "clone_dir": str(root), "out_dir": str(Path(td) / "run" / "h4x"),
            "state_dir": str(Path(td) / "state"), "refresh_interval": 0.5,
            "python": sys.executable, "auto_run": True, "auto_target_cooldown": 2.0,
        }
        options.update(cfg)
        plugin = h4x_plugin.H4xToolsPlugin(options)
        calls = []

        def fake_run(name, payload=None, source="hook"):
            calls.append({"name": name, "payload": payload, "source": source})
            return {"ok": True, "action": name, "message": f"{name} ok", "ts": time.time()}

        plugin.run_action = fake_run
        return plugin, calls, clone

    def _boot(self, plugin):
        shared = {}
        loki = type("Loki", (), {"shared_state": shared})()
        plugin.on_start(loki)
        return shared, loki

    def test_h4x_engine_is_boot_due(self):
        self.assertTrue(SPECS["h4x_tools"].boot_due)

    def test_baseline_actions_run_once_in_background_with_host_ip(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, calls, _clone = self._plugin(
                td, auto_actions=["tools", "local_users", "ip"], auto_target_actions=[]
            )
            shared, _loki = self._boot(plugin)
            frame = {"system": {"ip": "10.0.0.7"}}
            plugin.on_tick(frame)
            self.assertTrue(self._wait(lambda: len(calls) == 3))
            self.assertEqual([c["name"] for c in calls], ["tools", "local_users", "ip"])
            self.assertEqual(calls[2]["payload"], {"target": "10.0.0.7"})
            self.assertTrue(all(c["source"] == "auto" for c in calls))
            # second tick does not re-queue the baseline
            plugin.on_tick({"system": {"ip": "10.0.0.7"}})
            time.sleep(0.1)
            self.assertEqual(len(calls), 3)
            self.assertTrue(self._wait(lambda: plugin._auto_state.get("auto_ran")))
            state_file = Path(td) / "state" / h4x_plugin.AUTO_STATE_FILE
            self.assertTrue(state_file.is_file())
            data = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertTrue(data["auto_ran"])
            self.assertTrue(self._wait(lambda: bool(plugin._auto_snapshot()["progress"])))
            auto = plugin._auto_snapshot()
            self.assertTrue(auto["baseline_done"])
            self.assertEqual(len(auto["actions"]), 3)
            json.dumps(plugin._snapshot, allow_nan=False)
            plugin.on_stop()

    def test_krawl_public_ips_trigger_ip_lookup_once_and_persist(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, calls, _clone = self._plugin(
                td, auto_actions=["tools"], auto_target_actions=["ip"]
            )
            shared, _loki = self._boot(plugin)
            frame = {
                "system": {"ip": "10.0.0.7"},
                "krawl_map": {"entries": [
                    {"ip": "8.8.8.8", "requests": 3},
                    {"ip": "192.168.1.9", "requests": 1},
                    {"ip": "not-an-ip"},
                ]},
            }
            plugin.on_tick(frame)
            self.assertTrue(self._wait(lambda: len(calls) == 2))
            names = sorted(c["name"] for c in calls)
            self.assertEqual(names, ["ip", "tools"])
            ip_call = [c for c in calls if c["name"] == "ip"][0]
            self.assertEqual(ip_call["payload"], {"target": "8.8.8.8"})
            self.assertEqual(ip_call["source"], "auto-target")
            self.assertTrue(self._wait(lambda: "8.8.8.8" in plugin._auto_state.get("seen_targets", [])))
            self.assertNotIn("192.168.1.9", plugin._auto_state.get("seen_targets", []))
            self.assertEqual(len(plugin._auto_state.get("seen_targets", [])), 1)
            plugin.on_stop()
            # A fresh plugin instance loads the persisted state: no repeat runs.
            plugin2, calls2, _clone2 = self._plugin(
                td, auto_actions=["tools"], auto_target_actions=["ip"]
            )
            _shared2, _loki2 = self._boot(plugin2)
            plugin2.on_tick(frame)
            time.sleep(0.15)
            self.assertEqual(calls2, [])
            plugin2.on_stop()

    def test_auto_run_false_disables_worker_and_queue(self):
        with tempfile.TemporaryDirectory() as td:
            plugin, calls, _clone = self._plugin(td, auto_run=False)
            shared, _loki = self._boot(plugin)
            plugin.on_tick({"system": {"ip": "10.0.0.7"}})
            time.sleep(0.1)
            self.assertEqual(calls, [])
            self.assertIsNone(plugin._auto_thread)
            self.assertFalse(plugin._auto_snapshot()["enabled"])
            plugin.on_stop()

    def test_unavailable_clone_leaves_baseline_pending(self):
        with tempfile.TemporaryDirectory() as td:
            empty = Path(td) / "empty"
            empty.mkdir()
            plugin, calls, _clone = self._plugin(td, clone_dir=str(empty))
            with _only_root(empty):
                _shared, _loki = self._boot(plugin)
                plugin.on_tick({"system": {"ip": "10.0.0.7"}})
                time.sleep(0.1)
            # (re-enter patch scope was needed because discovery scans the repo root too)
            self.assertEqual(calls, [])
            self.assertFalse(plugin._auto_state.get("auto_ran"))
            self.assertTrue(self._wait(lambda: plugin._auto_snapshot()["running"]))
            plugin.on_stop()

    def test_config_example_lists_auto_keys(self):
        text = (ROOT / "config.example.toml").read_text(encoding="utf-8")
        for key in ("auto_run", "auto_actions", "auto_target_actions", "auto_target_cooldown"):
            self.assertIn("# " + key, text)
        self.assertEqual(h4x_plugin._config_list("a, b", ("x",)), ("a", "b"))
        self.assertEqual(h4x_plugin._config_list([], ("x",)), ("x",))
        self.assertEqual(h4x_plugin._config_list("", ("x",)), ("x",))


class ScriptHarnessTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.corebin = self.root / "corebin"
        self.corebin.mkdir()
        for name in CORE_UTILITIES:
            real = shutil.which(name)
            if real:
                path = self.corebin / name
                path.write_text('#!/bin/sh\nexec "' + real + '" "$@"\n', encoding="utf-8")
                path.chmod(0o755)
        self.stubbin = self.root / "stubbin"
        self.stubbin.mkdir()
        self._stub("apt-get", "#!/bin/sh\necho \"apt-get $*\" >> \"$LOKI_TEST_LOG\"\nexit 0\n")
        self._stub("dpkg-query", "#!/bin/sh\nexit 1\n")
        self._stub("apt-cache", "#!/bin/sh\nexit 0\n")
        self._stub("git", GIT_CLONE_STUB)
        self._stub("curl", "#!/bin/sh\nexit 22\n")
        self._stub("sudo", "#!/bin/sh\nif [ \"$1\" = \"-n\" ]; then shift; fi\nexec \"$@\"\n")
        self._stub(
            "python3",
            '#!/bin/sh\nexec "' + sys.executable.replace("\\", "/") + '" "$@"\n',
        )
        self.home = self.root / "home"
        self.home.mkdir()
        self.log = self.root / "calls.log"
        for sub in ("bin", "src", "opt", "state"):
            (self.root / sub).mkdir()
        self.env = os.environ.copy()
        self.env.update({
            "PATH": os.pathsep.join([self.stubbin.as_posix(), self.corebin.as_posix(), (self.root / "bin").as_posix()]),
            "HOME": "home",
            "LOKI_BIN_DIR": "bin",
            "LOKI_SRC_ROOT": "src",
            "LOKI_OPT_DIR": "opt",
            "LOKI_STATE_DIR": "state",
            "LOKI_PREFLIGHT_REPORT": "state/preflight.json",
            "LOKI_INSTALL_REPORT": "install_report.json",
            "LOKI_APT_KEYRING_DIR": "keyrings",
            "LOKI_APT_SOURCES_DIR": "sources",
            "LOKI_OS_CODENAME": "trixie",
            "LOKI_TEST_LOG": "calls.log",
            "LOKI_SKIP_PIP": "1",
            "LOKI_NO_SUDO": "1",
            "LOKI_H4X_DIR": "h4xclone",
            "LOKI_MIMIKATZ_TARGET": str(self.root / "mimikatz-clone"),
        })
        self.env.pop("LOKI_CONFIG_PATH", None)
        for key in ("LOKI_SKIP_H4X_TOOLS", "LOKI_MSF_INSTALL", "INVOCATION_ID", "LOKI_BOOT"):
            self.env.pop(key, None)

    def _stub(self, name, body):
        path = self.stubbin / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
        return path

    def test_install_script_clones_h4x_tools_and_writes_wrapper(self):
        result = subprocess.run(
            [BASH, str(INSTALL_SCRIPT)],
            capture_output=True, text=True, timeout=180,
            env=self.env, cwd=str(self.root),
        )
        self.assertEqual(result.returncode, 0, result.stdout[-2000:] + result.stderr[-2000:])
        self.assertIn("[h4x] clone", result.stdout)
        self.assertIn("h4x-tools", result.stdout)
        self.assertTrue((self.root / "h4xclone" / "h4xtools.py").is_file())
        wrapper = self.root / "bin" / "h4x-tools"
        self.assertTrue(wrapper.is_file())
        body = wrapper.read_text(encoding="utf-8")
        self.assertIn("h4xtools.py", body)
        self.assertIn("exec", body)
        self.assertIn("git clone", self.log.read_text(encoding="utf-8"))

    def test_install_auto_does_not_clone_h4x_tools(self):
        env = dict(self.env)
        env["LOKI_H4X_DIR"] = "autoclone"
        result = subprocess.run(
            [BASH, str(INSTALL_SCRIPT), "--auto"],
            capture_output=True, text=True, timeout=180,
            env=env, cwd=str(self.root),
        )
        self.assertEqual(result.returncode, 0, result.stdout[-2000:] + result.stderr[-2000:])
        self.assertIn("no H4X-Tools clone yet", result.stdout)
        self.assertFalse((self.root / "autoclone").exists())

    def test_provision_script_reuses_clone_and_writes_wrapper(self):
        target = self.root / "h4xclone"
        _make_h4x_clone(self.root, name="h4xclone", venv=False, git=True)
        result = subprocess.run(
            [BASH, str(PROVISION_SCRIPT), "--no-git"],
            capture_output=True, text=True, timeout=180,
            env=self.env, cwd=str(self.root),
        )
        self.assertEqual(result.returncode, 0, result.stdout[-2000:] + result.stderr[-2000:])
        self.assertIn("h4x_tools clone:", result.stdout)
        wrapper = self.root / "bin" / "h4x-tools"
        self.assertTrue(wrapper.is_file())
        body = wrapper.read_text(encoding="utf-8")
        self.assertIn("h4xclone/h4xtools.py", body)
        self.assertIn("exec", body)


if __name__ == "__main__":
    unittest.main()
