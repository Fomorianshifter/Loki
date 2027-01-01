"""bettercap caplets bundle: inventory, CLI, index sync, engine wiring."""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools import caplets as caplets_tool
from plugins import capture_engines as ce
from plugins.capture_engines import (
    ENGINES,
    CaptureEngineSupervisor,
    bettercap_caplets_dir,
    bettercap_env,
    build_bettercap,
)

SPECS = {spec.name: spec for spec in ENGINES}


class _Clock:
    def __init__(self, now=100.0):
        self.now = now

    def __call__(self):
        return self.now


class _Proc:
    next_pid = 5000

    def __init__(self, cmd, **kwargs):
        self.cmd = list(cmd) if isinstance(cmd, (list, tuple)) else cmd
        self.kwargs = kwargs
        _Proc.next_pid += 1
        self.pid = _Proc.next_pid
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = -15

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.returncode = -9


class CapletInventoryTests(unittest.TestCase):
    def test_bundle_has_official_community_and_loki_caplets(self):
        root = caplets_tool.DEFAULT_ROOT
        records = caplets_tool.scan_caplets(root)
        self.assertGreaterEqual(len(records), 130)
        names = {record["name"] for record in records}
        for required in (
            "hstshijack/hstshijack", "http-ui", "https-ui", "netmon",
            "massdeauth", "gps", "download-autopwn/download-autopwn",
            "loki-autostart", "loki-wifi-recon", "loki-handshake-hunt",
            "loki-dashboard", "loki-caplets",
        ):
            self.assertIn(required, names)
        community = [n for n in names if n.startswith("community/")]
        self.assertGreaterEqual(len(community), 60)
        counts = caplets_tool.source_counts(records)
        self.assertEqual(counts.get("official"), 30)
        self.assertEqual(counts.get("loki"), 5)
        self.assertGreaterEqual(sum(v for k, v in counts.items() if k.startswith("community/")), 90)

    def test_sources_json_lists_repos_with_commits(self):
        data = json.loads((caplets_tool.DEFAULT_ROOT / "SOURCES.json").read_text(encoding="utf-8"))
        self.assertEqual(data["fetched"], "2027-01-01")
        repos = {item["repo"] for item in data["sources"]}
        self.assertIn("bettercap/caplets", repos)
        self.assertGreaterEqual(len(repos), 10)
        official = [item for item in data["sources"] if item["repo"] == "bettercap/caplets"][0]
        self.assertEqual(len(official["commit"]), 40)
        self.assertEqual(data["total_cap_files"], len(caplets_tool.scan_caplets()))
        for item in data["sources"]:
            self.assertTrue(item["url"].startswith("https://github.com/"))

    def test_loki_presets_mirror_engine_defaults(self):
        root = caplets_tool.DEFAULT_ROOT
        autostart = (root / "loki-autostart.cap").read_text(encoding="utf-8")
        for token in ("wifi.handshakes.file", "wifi.recon on", "net.probe on",
                      "events.stream off", "ticker on"):
            self.assertIn(token, autostart)
        libs = (root / "LOKI.md").read_text(encoding="utf-8")
        for token in ("SOURCES.json", "INDEX.md", "CAPSPATH", "hstshijack/hstshijack",
                      "tools/caplets.py", "loki-autostart"):
            self.assertIn(token, libs)

    def test_index_and_sources_in_sync(self):
        self.assertEqual(caplets_tool.check_index(), [])

    def test_index_drift_detected_in_temp_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "caplets"
            root.mkdir()
            (root / "one.cap").write_text("# one\nnet.probe on\n", encoding="utf-8")
            for name in caplets_tool.LOKI_CAPLETS:
                (root / (name + ".cap")).write_text("# preset\n", encoding="utf-8")
            (root / "SOURCES.json").write_text(json.dumps({"sources": [{"repo": "x"}]}), encoding="utf-8")
            caplets_tool.write_index(root)
            problems = caplets_tool.check_index(root)
            # missing official sample names are expected in this tiny fixture
            self.assertTrue(all("INDEX.md" not in p and "SOURCES" not in p for p in problems))
            (root / "one.cap").write_text("# changed\nnet.recon on\n", encoding="utf-8")
            problems = caplets_tool.check_index(root)
            self.assertTrue(any("INDEX.md" in p for p in problems))


class CapletsCliTests(unittest.TestCase):
    def _run(self, argv):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = caplets_tool.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_summary_list_json_and_search(self):
        rc, out, _ = self._run([])
        self.assertEqual(rc, 0)
        self.assertIn("caplets:", out)
        rc, out, _ = self._run(["--list"])
        self.assertEqual(rc, 0)
        self.assertIn("hstshijack/hstshijack", out)
        rc, out, _ = self._run(["--json"])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["count"], len(data["caplets"]))
        self.assertGreaterEqual(data["count"], 130)
        rc, out, _ = self._run(["--search", "hstshijack"])
        self.assertEqual(rc, 0)
        self.assertIn("hstshijack/hstshijack", out)
        rc, out, _ = self._run(["--source", "loki"])
        self.assertEqual(rc, 0)
        self.assertEqual(len([line for line in out.splitlines() if line.strip()]), 5)

    def test_show_known_and_unknown(self):
        rc, out, _ = self._run(["--show", "loki-autostart"])
        self.assertEqual(rc, 0)
        self.assertIn("wifi.recon on", out)
        rc, out, err = self._run(["--show", "definitely-not-a-caplet"])
        self.assertEqual(rc, 1)
        self.assertIn("not found", err)

    def test_check_ok_and_usage_error(self):
        rc, out, _ = self._run(["--check"])
        self.assertEqual(rc, 0)
        self.assertIn("OK", out)
        with self.assertRaises(SystemExit) as ctx:
            caplets_tool.main(["--bogus-flag"])
        self.assertEqual(ctx.exception.code, 2)

    def test_sync_to_temp_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "out"
            rc, out, _ = self._run(["--sync", str(dest)])
            self.assertEqual(rc, 0)
            self.assertTrue((dest / "loki-autostart.cap").is_file())
            self.assertTrue((dest / "hstshijack" / "hstshijack.cap").is_file())
            self.assertTrue((dest / "INDEX.md").is_file())
            self.assertGreater(len(list(dest.rglob("*.cap"))), 130)


class BettercapCapletWiringTests(unittest.TestCase):
    def test_default_dir_and_relative_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(bettercap_caplets_dir({}), _REPO_ROOT / "caplets")
            self.assertEqual(bettercap_caplets_dir({"caplets_dir": tmp}), Path(tmp))
            self.assertEqual(bettercap_caplets_dir({"caplets_dir": "mycaplets"}),
                             _REPO_ROOT / "mycaplets")

    def test_bettercap_env_prepends_caplets_folder(self):
        env = bettercap_env({}, {"CAPSPATH": "/existing", "PATH": "/usr/bin"})
        parts = env["CAPSPATH"].split(os.pathsep)
        self.assertEqual(parts[0], str(_REPO_ROOT / "caplets"))
        self.assertIn("/existing", parts)
        again = bettercap_env({}, env)
        self.assertEqual(again["CAPSPATH"].count(str(_REPO_ROOT / "caplets")), 1)
        env2 = bettercap_env({"caplets_dir": "/definitely/not/here"}, {"PATH": "/bin"})
        self.assertNotIn("CAPSPATH", env2)
        self.assertEqual(env2["PATH"], "/bin")

    def test_build_bettercap_adds_caplet_flag_only_when_set(self):
        base_env = {
            "binary": "/usr/bin/bettercap",
            "iface": "wlan1",
            "paths": {"handshakes": Path("/tmp/hs")},
        }
        default = build_bettercap({}, base_env)
        self.assertNotIn("-caplet", default)
        self.assertIn("-eval", default)
        with_caplet = build_bettercap({"caplet": "hstshijack/hstshijack"}, base_env)
        idx = with_caplet.index("-caplet")
        self.assertEqual(with_caplet[idx + 1], "hstshijack/hstshijack")
        from_list = build_bettercap({"caplet": ["", "netmon"]}, base_env)
        self.assertEqual(from_list[from_list.index("-caplet") + 1], "netmon")
        blank = build_bettercap({"caplet": "   "}, base_env)
        self.assertNotIn("-caplet", blank)

    def test_supervisor_launch_passes_capspath_to_bettercap(self):
        procs = []

        def factory(cmd, **kwargs):
            proc = _Proc(cmd, **kwargs)
            procs.append(proc)
            return proc

        with tempfile.TemporaryDirectory() as td:
            sup = CaptureEngineSupervisor(
                {"run_dir": td, "auto_start": True, "iface": "wlan1"},
                specs=[SPECS["bettercap"]],
                proc_factory=factory,
                which=lambda name: "/usr/bin/bettercap" if name == "bettercap" else None,
                clock=_Clock(),
                serial_probe=lambda: [],
            )
            sup.start()
            self.assertEqual(len(procs), 1)
            launch_env = procs[0].kwargs.get("env") or {}
            self.assertIn("CAPSPATH", launch_env)
            self.assertEqual(launch_env["CAPSPATH"].split(os.pathsep)[0], str(_REPO_ROOT / "caplets"))
            sup.stop()
            # Non-bettercap engines do not get CAPSPATH injected.
            procs.clear()
            sup2 = CaptureEngineSupervisor(
                {"run_dir": td, "auto_start": True, "iface": "wlan1"},
                specs=[SPECS["kismet"]],
                proc_factory=factory,
                which=lambda name: "/usr/bin/kismet" if name == "kismet" else None,
                clock=_Clock(),
            )
            sup2.start()
            if procs:
                self.assertIsNone(procs[0].kwargs.get("env"))
            sup2.stop()

    def test_config_example_documents_bettercap_caplets(self):
        text = (_REPO_ROOT / "config.example.toml").read_text(encoding="utf-8")
        self.assertIn("bettercap caplets", text)
        self.assertIn('caplet = "hstshijack/hstshijack"', text)
        self.assertIn('caplets_dir = "caplets"', text)


if __name__ == "__main__":
    unittest.main()
