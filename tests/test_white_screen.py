"""Tests for tools/diagnose_white.py and the white-screen entry points."""

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import loki_recovery as lr


def _load_diagnose():
    spec = importlib.util.spec_from_file_location("diagnose_white", _REPO_ROOT / "tools" / "diagnose_white.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


diagnose_white = _load_diagnose()


def _write_config(path, body):
    path = Path(path)
    path.write_text(body, encoding="utf-8")
    return path


def _fb_config(fb_path, window=False, width=64, height=48):
    return (
        "[plugins.display]\nwidth = %d\nheight = %d\npixel_format = \"RGB\"\n"
        "framebuffer_path = \"%s\"\nwindow = %s\nscene = \"both\"\n"
        "pages = [\"scene\", \"brain\", \"tools\", \"krawl\"]\nrotate_seconds = 0\n"
        % (width, height, Path(fb_path).as_posix(), "true" if window else "false")
    )


def _levels(report):
    return {check["id"]: check["level"] for check in report["checks"]}


class _Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.state = self.tmp / "state"


class DiagnoseCollectTests(_Case):
    def _collect(self, config, **kwargs):
        kwargs.setdefault("state_dir", self.state)
        kwargs.setdefault("use_service", False)
        kwargs.setdefault("env", {})
        return diagnose_white.collect(config_path=config, **kwargs)

    def test_healthy_regular_file_framebuffer(self):
        fb = self.tmp / "fb.bin"
        fb.write_bytes(b"")
        cfg = _write_config(self.tmp / "config.toml", _fb_config(fb))
        report = self._collect(cfg)
        self.assertTrue(report["ok"])
        self.assertEqual(report["fail"], 0)
        levels = _levels(report)
        for check_id in ("config", "python", "pillow", "syntax", "display", "ui-config",
                         "framebuffer", "safe-mode", "boot-guard", "last-error"):
            self.assertIn(check_id, levels)
        self.assertEqual(levels["config"], diagnose_white.PASS)
        self.assertEqual(levels["framebuffer"], diagnose_white.PASS)
        self.assertEqual(levels["syntax"], diagnose_white.PASS)
        self.assertEqual(levels["last-error"], diagnose_white.PASS)

    def test_broken_config_is_a_fail_with_fix(self):
        cfg = _write_config(self.tmp / "bad.toml", "[ui\nbroken")
        report = self._collect(cfg)
        self.assertFalse(report["ok"])
        by_id = {c["id"]: c for c in report["checks"]}
        self.assertEqual(by_id["config"]["level"], diagnose_white.FAIL)
        self.assertIn("loki-recover.sh", by_id["config"]["fix"])
        self.assertIn("blocker", report["verdict"])

    def test_missing_framebuffer_fails_without_window(self):
        empty_fb_root = self.tmp / "dev"
        empty_fb_root.mkdir()
        cfg = _write_config(self.tmp / "config.toml", _fb_config("/dev/fb0", window=False))
        report = self._collect(cfg, fb_root=empty_fb_root)
        self.assertFalse(report["ok"])
        self.assertEqual(_levels(report)["framebuffer"], diagnose_white.FAIL)

    def test_missing_framebuffer_only_warns_with_window(self):
        empty_fb_root = self.tmp / "dev"
        empty_fb_root.mkdir()
        cfg = _write_config(self.tmp / "config.toml", _fb_config("/dev/fb0", window=True))
        report = self._collect(cfg, fb_root=empty_fb_root)
        self.assertTrue(report["ok"])
        self.assertEqual(_levels(report)["framebuffer"], diagnose_white.WARN)

    def test_auto_path_probes_fb_root_fallback(self):
        fb_root = self.tmp / "dev"
        fb_root.mkdir()
        (fb_root / "fb0").write_bytes(b"")
        cfg = _write_config(self.tmp / "config.toml", _fb_config("auto", window=False))
        report = self._collect(cfg, fb_root=fb_root)
        self.assertEqual(_levels(report)["framebuffer"], diagnose_white.PASS)
        detail = [c for c in report["checks"] if c["id"] == "framebuffer"][0]["detail"]
        self.assertIn("fb0", detail)

    def test_blanked_char_device_warns_and_reads_sysfs(self):
        fb_root = self.tmp / "dev"
        fb_root.mkdir()
        (fb_root / "fb0").write_bytes(b"")
        sysfs = self.tmp / "sys" / "fb0"
        sysfs.mkdir(parents=True)
        (sysfs / "virtual_size").write_text("480,320\n", encoding="utf-8")
        (sysfs / "bits_per_pixel").write_text("16\n", encoding="utf-8")
        (sysfs / "blank").write_text("1\n", encoding="utf-8")
        cfg = _write_config(self.tmp / "config.toml", _fb_config("/dev/fb0", window=False))
        report = self._collect(cfg, fb_root=fb_root, sysfs_root=sysfs.parent,
                               is_device_fn=lambda p: True)
        by_id = {c["id"]: c for c in report["checks"]}
        self.assertEqual(by_id["framebuffer"]["level"], diagnose_white.WARN)
        self.assertIn("blanked", by_id["framebuffer"]["title"])
        self.assertIn("echo 0", by_id["framebuffer"]["fix"])
        # unblanked (blank=0) is a PASS; sysfs size shows up in the detail
        (sysfs / "blank").write_text("0\n", encoding="utf-8")
        report = self._collect(cfg, fb_root=fb_root, sysfs_root=sysfs.parent,
                               is_device_fn=lambda p: True)
        by_id = {c["id"]: c for c in report["checks"]}
        self.assertEqual(by_id["framebuffer"]["level"], diagnose_white.PASS)
        self.assertIn("size 480,320", by_id["framebuffer"]["detail"])
        self.assertIn("16 bpp", by_id["framebuffer"]["detail"])

    def test_unwritable_framebuffer_is_not_usable(self):
        fb_root = self.tmp / "dev"
        fb_root.mkdir()
        (fb_root / "fb0").write_bytes(b"")
        cfg = _write_config(self.tmp / "config.toml", _fb_config("/dev/fb0", window=False))
        with mock.patch.object(diagnose_white.os, "access", return_value=False):
            report = self._collect(cfg, fb_root=fb_root, is_device_fn=lambda p: True)
        levels = _levels(report)
        # A WARN for "not writable" plus a FAIL for "no usable framebuffer".
        self.assertEqual(levels["framebuffer"], diagnose_white.FAIL)
        self.assertTrue(any(c["id"] == "framebuffer" and c["level"] == diagnose_white.WARN
                            for c in report["checks"]))
        self.assertFalse(report["ok"])
        self.assertGreaterEqual(report["fail"], 1)

    def test_safe_mode_and_crash_history_are_warnings_not_failures(self):
        fb = self.tmp / "fb.bin"
        fb.write_bytes(b"")
        cfg = _write_config(self.tmp / "config.toml", _fb_config(fb))
        lr.write_safe_flag(self.state, "auto", "RuntimeError: boom")
        lr.BootGuard(self.state, max_failures=3).begin()
        (self.state / "boot.json").write_text(json.dumps({"boots": 4, "failures": 3}), encoding="utf-8")
        lr.write_last_error(self.state, {"source": "fatal", "error": "RuntimeError: boom"})
        report = self._collect(cfg)
        levels = _levels(report)
        self.assertTrue(report["ok"])
        self.assertEqual(levels["safe-mode"], diagnose_white.WARN)
        self.assertEqual(levels["boot-guard"], diagnose_white.WARN)
        self.assertEqual(levels["last-error"], diagnose_white.WARN)
        self.assertGreaterEqual(report["warn"], 3)

    def test_syntax_error_in_core_module_is_a_fail(self):
        repo = self.tmp / "repo"
        repo.mkdir()
        (repo / "main.py").write_text("def broken(:\n", encoding="utf-8")
        fb = self.tmp / "fb.bin"
        fb.write_bytes(b"")
        cfg = _write_config(self.tmp / "config.toml", _fb_config(fb))
        report = self._collect(cfg, repo=repo)
        by_id = {c["id"]: c for c in report["checks"]}
        self.assertEqual(by_id["syntax"]["level"], diagnose_white.FAIL)
        self.assertIn("main.py", by_id["syntax"]["detail"])
        self.assertFalse(report["ok"])

    def test_ui_config_warns_on_unknown_scene(self):
        fb = self.tmp / "fb.bin"
        fb.write_bytes(b"")
        cfg = _write_config(self.tmp / "config.toml",
                            "[plugins.display]\nwidth = 64\nheight = 48\npixel_format = \"RGB\"\n"
                            "framebuffer_path = \"%s\"\nwindow = false\nscene = \"bogus\"\npages = []\n"
                            % fb.as_posix())
        report = self._collect(cfg)
        self.assertEqual(_levels(report)["ui-config"], diagnose_white.WARN)


class ServiceCheckTests(_Case):
    def _cfg(self):
        fb = self.tmp / "fb.bin"
        fb.write_bytes(b"")
        return _write_config(self.tmp / "config.toml", _fb_config(fb))

    def _collect(self, run, systemd_available=True):
        return diagnose_white.collect(
            config_path=self._cfg(), state_dir=self.state, use_service=True,
            env={}, systemd_available=systemd_available, run=run, repo=_REPO_ROOT,
        )

    def test_inactive_service_is_a_fail(self):
        calls = []

        def run(cmd):
            calls.append(cmd)
            if cmd[0] == "systemctl":
                return 3, "inactive\n", ""
            return 0, "", ""

        report = self._collect(run)
        by_id = {c["id"]: c for c in report["checks"]}
        self.assertEqual(by_id["service"]["level"], diagnose_white.FAIL)
        self.assertIn("not active", by_id["service"]["title"])
        self.assertIn("systemctl restart", by_id["service"]["fix"])
        self.assertFalse(report["ok"])

    def test_active_service_with_clean_journal_passes(self):
        def run(cmd):
            if cmd[0] == "systemctl":
                return 0, "active\n", ""
            return 0, "Dec 31 loki[1]: Entering main loop\n", ""

        report = self._collect(run)
        by_id = {c["id"]: c for c in report["checks"]}
        self.assertEqual(by_id["service"]["level"], diagnose_white.PASS)
        self.assertEqual(by_id["journal" if "journal" in by_id else "service"]["level"], diagnose_white.PASS)
        self.assertTrue(report["ok"])

    def test_active_service_with_traceback_in_journal_warns(self):
        def run(cmd):
            if cmd[0] == "systemctl":
                return 0, "active\n", ""
            return 0, "Traceback (most recent call last):\n  File main.py\nRuntimeError: boom\n", ""

        report = self._collect(run)
        checks = [c for c in report["checks"] if c["id"] == "service"]
        levels = [c["level"] for c in checks]
        self.assertIn(diagnose_white.WARN, levels)
        self.assertNotIn(diagnose_white.FAIL, levels)
        self.assertTrue(report["ok"])

    def test_no_systemd_is_warning_not_fail(self):
        report = self._collect(run=lambda cmd: (127, "", "not found"), systemd_available=False)
        by_id = {c["id"]: c for c in report["checks"]}
        self.assertEqual(by_id["service"]["level"], diagnose_white.WARN)
        self.assertTrue(report["ok"])

    def test_no_service_flag_is_info(self):
        report = diagnose_white.collect(config_path=self._cfg(), state_dir=self.state,
                                        use_service=False, env={}, repo=_REPO_ROOT)
        by_id = {c["id"]: c for c in report["checks"]}
        self.assertEqual(by_id["service"]["level"], diagnose_white.INFO)


class DiagnoseCliTests(_Case):
    def test_json_output_and_exit_zero(self):
        fb = self.tmp / "fb.bin"
        fb.write_bytes(b"")
        cfg = _write_config(self.tmp / "config.toml", _fb_config(fb))
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = diagnose_white.main(["--json", "--config", str(cfg),
                                      "--state-dir", str(self.state), "--no-service"])
        self.assertEqual(rc, 0)
        report = json.loads(buf.getvalue())
        self.assertTrue(report["ok"])
        self.assertTrue(any(c["id"] == "framebuffer" for c in report["checks"]))

    def test_broken_config_exit_one_and_text_output(self):
        cfg = _write_config(self.tmp / "bad.toml", "[ui\nbroken")
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = diagnose_white.main(["--config", str(cfg), "--state-dir", str(self.state), "--no-service"])
        self.assertEqual(rc, 1)
        text = buf.getvalue()
        self.assertIn("[FAIL]", text)
        self.assertIn("RESULT:", text)
        self.assertIn("fix:", text)

    def test_cli_as_subprocess(self):
        fb = self.tmp / "fb.bin"
        fb.write_bytes(b"")
        cfg = _write_config(self.tmp / "config.toml", _fb_config(fb))
        env = dict(os.environ)
        env["LOKI_STATE_DIR"] = str(self.state)
        proc = subprocess.run(
            [sys.executable, str(_REPO_ROOT / "tools" / "diagnose_white.py"),
             "--json", "--config", str(cfg), "--no-service"],
            capture_output=True, text=True, env=env, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(json.loads(proc.stdout)["ok"])


@unittest.skipUnless(shutil.which("bash"), "bash is required")
class WhiteScreenEntryPointTests(unittest.TestCase):
    def test_tools_alias_help_matches_scripts_recover_help(self):
        env = dict(os.environ)
        env["LOKI_DIR"] = _REPO_ROOT.as_posix()
        a = subprocess.run(["bash", (_REPO_ROOT / "scripts" / "loki-recover.sh").as_posix(), "--help"],
                           capture_output=True, text=True, env=env, timeout=60)
        b = subprocess.run(["bash", (_REPO_ROOT / "tools" / "loki_recover.sh").as_posix(), "--help"],
                           capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(a.returncode, 0)
        self.assertEqual(a.stdout, b.stdout)
        self.assertIn("loki-recover.sh", a.stdout)

    def test_white_screen_files_contain_no_provenance_notes(self):
        files = [
            _REPO_ROOT / "loki_recovery.py",
            _REPO_ROOT / "scripts" / "loki-recover.sh",
            _REPO_ROOT / "tools" / "loki_recover.sh",
            _REPO_ROOT / "tools" / "diagnose_white.py",
            _REPO_ROOT / "tests" / "test_loki_recovery.py",
            _REPO_ROOT / "tests" / "test_white_screen.py",
            _REPO_ROOT / "docs" / "recovery.md",
        ]
        # Built from pieces so this test file does not contain the tokens itself.
        banned = ("clau" + "de", "anthro" + "pic", "chat" + "gpt", "open" + "ai",
                  "ai" + "-generated", "ai" + " generated", "w3" + "6",
                  "wor" + "ker" + " note", "wor" + "ker's" + " note")
        for path in files:
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
            for token in banned:
                self.assertNotIn(token, text, "%s mentions %r" % (path.name, token))

    def test_main_py_hooks_have_no_provenance_notes(self):
        text = (_REPO_ROOT / "main.py").read_text(encoding="utf-8")
        for line in text.splitlines():
            if "loki_recovery" in line:
                lowered = line.lower()
                for token in ("clau" + "de", "anthro" + "pic", "w3" + "6", "work" + "er"):
                    self.assertNotIn(token, lowered, line)


if __name__ == "__main__":
    unittest.main()
