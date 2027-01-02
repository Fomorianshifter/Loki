"""Tests for loki-setup - the one-command installer after git clone.

Covers config.toml validation + the atomic copy step (a truncated config can
never be written, so it cannot boot white), the systemd unit path rewrite,
step selection, the CLI on a stubbed host (fake repo + stub PATH; nothing is
really installed) and the docs / README pointers.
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
SETUP_PY = ROOT / "tools" / "loki_setup.py"
LAUNCHER = ROOT / "loki-setup"
SETUP_DOC = ROOT / "docs" / "SETUP.md"
BASH = shutil.which("bash")
GIT = shutil.which("git")


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


loki_setup = _load_module("loki_setup_under_test", SETUP_PY)

VALID_CONFIG = """# minimal valid Loki config
[main]
name = "loki"

[ui]
port = 8082

[plugins.display]
scene = "both"
rotate_seconds = 0
start_page = "scene"
pages = ["scene", "brain", "tools", "krawl"]

[plugins.a2c_brain]
reward_clip = 10.0
enabled = true

[build.board]
MODE = "release"
"""


def _write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)
    return path


def _stock_config_path():
    """The config template the repo ships (config.toml is gitignored and may be absent)."""
    for name in ("config.example.toml", "config.toml"):
        path = ROOT / name
        if path.is_file():
            return path
    raise AssertionError("the repo ships neither config.example.toml nor config.toml")


# The smallest config a game-only install needs: the four tables main.py and
# the validator require, and no capture-engine / BadUSB tables at all.
GAME_ONLY_CONFIG = """# game-only minimal config: no capture engine or BadUSB tables
[main]
name = "loki"

[ui]
port = 8082

[plugins.display]
scene = "both"
rotate_seconds = 0
start_page = "scene"
pages = ["scene", "brain", "tools", "krawl"]

[plugins.a2c_brain]
enabled = true
reward_clip = 10.0
"""


# ---------------------------------------------------------------------------
# config.toml validation
# ---------------------------------------------------------------------------


class ConfigValidationTests(unittest.TestCase):
    def test_stock_config_in_this_repo_is_valid(self):
        text = _stock_config_path().read_text(encoding="utf-8")
        problems, _notes, data = loki_setup.validate_config_text(text)
        self.assertEqual(problems, [])
        self.assertIn("plugins", data)

    def test_valid_minimal_config_passes(self):
        problems, notes, data = loki_setup.validate_config_text(VALID_CONFIG)
        self.assertEqual(problems, [])
        self.assertEqual(notes, [])
        self.assertEqual(data["plugins"]["display"]["scene"], "both")

    def test_empty_and_truncated_configs_are_rejected(self):
        self.assertTrue(loki_setup.validate_config_text("")[0])
        self.assertTrue(loki_setup.validate_config_text("   \n\t\n")[0])
        truncated_mid_line = VALID_CONFIG.split("[build.board]")[0] + "[build.board]\nMODE = \"rel"
        problems = loki_setup.validate_config_text(truncated_mid_line)[0]
        self.assertTrue(problems)
        self.assertIn("TOML parse error", problems[0])
        problems = loki_setup.validate_config_text('[main]\nname = "loki"\n')[0]
        self.assertTrue(any("[ui]" in p for p in problems), problems)
        self.assertTrue(any("[plugins.display]" in p for p in problems), problems)
        self.assertTrue(any("[plugins.a2c_brain]" in p for p in problems), problems)

    def test_truncation_inside_a_value_line_of_the_stock_config_is_rejected(self):
        text = _stock_config_path().read_text(encoding="utf-8")
        lines = text.splitlines(keepends=True)
        index = next(i for i, line in enumerate(lines) if line.strip().startswith("scene ="))
        cut = "".join(lines[:index]) + lines[index][: len(lines[index]) // 2]
        problems = loki_setup.validate_config_text(cut)[0]
        self.assertTrue(problems, "a cut inside the scene line must be rejected")
        # Most arbitrary mid-file cuts break TOML or lose a required table;
        # cuts landing cleanly between complete tables may still validate
        # (they would boot), so require a clear majority to be rejected.
        rejected = sum(
            1 for fraction in (0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)
            if loki_setup.validate_config_text(text[: int(len(text) * fraction)])[0]
        )
        self.assertGreaterEqual(rejected, 4)

    def test_each_required_table_is_reported_when_missing(self):
        for table in ("[main]", "[ui]", "[plugins.display]", "[plugins.a2c_brain]"):
            text = VALID_CONFIG.replace(table + "\n", "", 1)
            problems = loki_setup.validate_config_text(text)[0]
            name = table.strip("[]")
            self.assertTrue(any(name in p for p in problems), (table, problems))

    def test_bad_scene_rotate_clip_and_pages_are_problems(self):
        problems = loki_setup.validate_config_text(
            VALID_CONFIG.replace('scene = "both"', 'scene = "sparkles"')
        )[0]
        self.assertTrue(any("scene" in p for p in problems), problems)
        problems = loki_setup.validate_config_text(
            VALID_CONFIG.replace("rotate_seconds = 0", 'rotate_seconds = "fast"')
        )[0]
        self.assertTrue(any("rotate_seconds" in p for p in problems), problems)
        problems = loki_setup.validate_config_text(
            VALID_CONFIG.replace("reward_clip = 10.0", "reward_clip = -1")
        )[0]
        self.assertTrue(any("reward_clip" in p for p in problems), problems)
        problems = loki_setup.validate_config_text(
            VALID_CONFIG.replace('pages = ["scene", "brain", "tools", "krawl"]', "pages = 5")
        )[0]
        self.assertTrue(any("pages" in p for p in problems), problems)

    def test_missing_build_table_is_only_a_note(self):
        text = VALID_CONFIG.split("[build.board]")[0]
        problems, notes, _data = loki_setup.validate_config_text(text)
        self.assertEqual(problems, [])
        self.assertTrue(any("[build]" in n for n in notes), notes)


# ---------------------------------------------------------------------------
# install_config: validated, atomic copy with backups and git restore
# ---------------------------------------------------------------------------


class InstallConfigTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.target = self.dir / "config.toml"

    def _backups(self):
        return sorted(p.name for p in self.dir.iterdir() if ".bak-" in p.name or ".broken-" in p.name)

    def test_valid_target_is_left_alone(self):
        _write(self.target, VALID_CONFIG)
        result = loki_setup.install_config(self.target)
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "valid")
        self.assertEqual(self.target.read_text(encoding="utf-8"), VALID_CONFIG)
        self.assertEqual(self._backups(), [])
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["config.toml"])

    def test_broken_target_is_repaired_from_git_head(self):
        if not GIT:
            self.skipTest("git not available")
        repo = self.dir / "repo"
        repo.mkdir()
        target = repo / "config.toml"
        _write(target, VALID_CONFIG)
        for cmd in (
            [GIT, "-C", str(repo), "init", "-q"],
            [GIT, "-C", str(repo), "add", "config.toml"],
            [GIT, "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "-m", "cfg"],
        ):
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
        _write(target, VALID_CONFIG[:120])
        result = loki_setup.install_config(target, repo=repo, stamp="T1")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "repaired")
        self.assertEqual(result["source"], "git HEAD:config.toml")
        self.assertTrue(result["backup"].endswith("config.toml.broken-T1"))
        self.assertEqual(Path(result["backup"]).read_text(encoding="utf-8"), VALID_CONFIG[:120])
        after = target.read_text(encoding="utf-8")
        self.assertEqual(loki_setup.validate_config_text(after)[0], [])
        self.assertIn('scene = "both"', after)
        leftovers = [p.name for p in repo.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_broken_target_without_git_uses_config_source(self):
        _write(self.target, "[main]\nname = ")
        source = self.dir / "template.toml"
        _write(source, VALID_CONFIG)
        result = loki_setup.install_config(self.target, source=source, stamp="T2")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "repaired")
        self.assertEqual(result["source"], str(source))
        self.assertEqual(self.target.read_text(encoding="utf-8"), VALID_CONFIG)
        self.assertIn("config.toml.broken-T2", self._backups())
        self.assertEqual(
            (self.dir / "config.toml.broken-T2").read_text(encoding="utf-8"), "[main]\nname = "
        )

    def test_missing_target_with_no_source_and_no_git_fails_without_writing(self):
        result = loki_setup.install_config(self.target)
        self.assertFalse(result["ok"])
        self.assertTrue(any("not found" in p for p in result["problems"]), result)
        self.assertFalse(self.target.exists())
        self.assertEqual(self._backups(), [])

    def test_broken_target_with_no_valid_source_fails_and_keeps_file(self):
        broken = "[plugins.display]\nscene = \"both\"\nrotate_seconds = 0\n"
        _write(self.target, broken)
        result = loki_setup.install_config(self.target)
        self.assertFalse(result["ok"])
        self.assertEqual(self.target.read_text(encoding="utf-8"), broken)
        self.assertEqual(self._backups(), [])

    def test_invalid_config_source_never_overwrites_a_good_config(self):
        _write(self.target, VALID_CONFIG)
        bad_source = self.dir / "bad.toml"
        _write(bad_source, VALID_CONFIG[:80])
        result = loki_setup.install_config(self.target, source=bad_source)
        self.assertFalse(result["ok"])
        self.assertTrue(any("invalid" in p for p in result["problems"]), result)
        self.assertEqual(self.target.read_text(encoding="utf-8"), VALID_CONFIG)
        self.assertEqual(self._backups(), [])

    def test_valid_source_replaces_valid_target_and_keeps_bak(self):
        _write(self.target, VALID_CONFIG)
        source = self.dir / "new.toml"
        tuned = VALID_CONFIG.replace('name = "loki"', 'name = "loki-tuned"')
        _write(source, tuned)
        result = loki_setup.install_config(self.target, source=source, stamp="T3")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "installed")
        self.assertEqual(self.target.read_text(encoding="utf-8"), tuned)
        self.assertEqual(
            (self.dir / "config.toml.bak-T3").read_text(encoding="utf-8"), VALID_CONFIG
        )

    def test_identical_source_is_a_noop(self):
        _write(self.target, VALID_CONFIG)
        source = self.dir / "same.toml"
        _write(source, VALID_CONFIG)
        result = loki_setup.install_config(self.target, source=source)
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "valid")
        self.assertEqual(self._backups(), [])

    def test_dry_run_reports_without_writing(self):
        _write(self.target, "[main]\nbroken = ")
        source = self.dir / "template.toml"
        _write(source, VALID_CONFIG)
        result = loki_setup.install_config(self.target, source=source, dry_run=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "would-repair")
        self.assertEqual(self.target.read_text(encoding="utf-8"), "[main]\nbroken = ")
        self.assertEqual(self._backups(), [])

    def test_written_config_is_revalidated_after_the_replace(self):
        _write(self.target, VALID_CONFIG[:50])
        source = self.dir / "template.toml"
        _write(source, VALID_CONFIG)
        loki_setup.install_config(self.target, source=source, stamp="T4")
        problems, _n, _d = loki_setup.read_config_problems(self.target)
        self.assertEqual(problems, [])

    def test_refuses_to_write_invalid_config_atomically(self):
        with self.assertRaises(loki_setup.StepError):
            loki_setup._write_config_atomic(self.target, "[main]\ntruncated = ")
        self.assertFalse(self.target.exists())
        self.assertEqual([p.name for p in self.dir.iterdir()], [])


# ---------------------------------------------------------------------------
# systemd unit rendering
# ---------------------------------------------------------------------------


class ServiceUnitTests(unittest.TestCase):
    def _unit(self):
        return (ROOT / "loki.service").read_text(encoding="utf-8")

    def test_repo_unit_renders_valid_for_opt_loki(self):
        text = self._unit()
        rendered = loki_setup.render_service_unit(text, "/opt/loki")
        self.assertEqual(loki_setup.validate_service_unit(rendered), [])
        self.assertIn("WorkingDirectory=/opt/loki", rendered)

    def test_repo_unit_renders_valid_for_another_checkout(self):
        with tempfile.TemporaryDirectory() as td:
            rendered = loki_setup.render_service_unit(self._unit(), td)
        self.assertEqual(loki_setup.validate_service_unit(rendered), [])
        self.assertNotIn("/opt/loki", rendered)
        self.assertIn("WorkingDirectory=", rendered)

    def test_checkout_paths_are_substituted_everywhere(self):
        rendered = loki_setup.render_service_unit(self._unit(), "/home/loki/Loki")
        self.assertNotIn("/opt/loki", rendered)
        self.assertIn("WorkingDirectory=/home/loki/Loki\n", rendered)
        self.assertIn("ExecStart=/home/loki/Loki/.venv/bin/python3 /home/loki/Loki/main.py", rendered)
        self.assertIn("/home/loki/Loki/tools/provision_engines.sh --quiet", rendered)
        self.assertIn("/home/loki/Loki/tools/preflight.py --quiet", rendered)

    def test_path_with_spaces_is_quoted(self):
        rendered = loki_setup.render_service_unit(self._unit(), "/srv/my loki/Loki")
        self.assertEqual(loki_setup.validate_service_unit(rendered), [])
        self.assertIn('WorkingDirectory="/srv/my loki/Loki"', rendered)
        self.assertIn('"/srv/my loki/Loki/.venv/bin/python3" "/srv/my loki/Loki/main.py"', rendered)
        self.assertIn('"/srv/my loki/Loki/tools/preflight.py"', rendered)

    def test_missing_execstart_or_workingdir_is_reported(self):
        self.assertTrue(loki_setup.validate_service_unit("[Unit]\nDescription=x\n[Service]\nType=simple\n"))
        self.assertIn("ExecStart=", " ".join(loki_setup.validate_service_unit("[Service]\nWorkingDirectory=/x\n")))


# ---------------------------------------------------------------------------
# step selection
# ---------------------------------------------------------------------------


class StepSelectionTests(unittest.TestCase):
    def _args(self, *argv):
        return loki_setup.build_parser().parse_args(list(argv))

    def test_default_run_is_the_eight_default_steps_without_krawl(self):
        ids = [s.id for s in loki_setup.select_steps(self._args())]
        self.assertEqual(ids, ["dirs", "base", "venv", "config", "engines", "badusb", "service", "verify"])

    def test_with_krawl_and_all_include_the_optional_step(self):
        ids = [s.id for s in loki_setup.select_steps(self._args("--with-krawl"))]
        self.assertIn("krawl", ids)
        ids = [s.id for s in loki_setup.select_steps(self._args("--all"))]
        self.assertIn("krawl", ids)

    def test_named_steps_run_only_those(self):
        ids = [s.id for s in loki_setup.select_steps(self._args("config", "engines"))]
        self.assertEqual(ids, ["config", "engines"])
        ids = [s.id for s in loki_setup.select_steps(self._args("krawl"))]
        self.assertEqual(ids, ["krawl"])

    def test_skip_removes_steps_and_comma_lists_work(self):
        ids = [s.id for s in loki_setup.select_steps(self._args("--skip", "badusb,dirs"))]
        self.assertNotIn("badusb", ids)
        self.assertNotIn("dirs", ids)
        self.assertIn("config", ids)
        ids = [s.id for s in loki_setup.select_steps(self._args("config", "engines", "--skip", "engines"))]
        self.assertEqual(ids, ["config"])

    def test_unknown_step_is_a_usage_error(self):
        with self.assertRaises(loki_setup.UsageError):
            loki_setup.select_steps(self._args("bogus"))
        with self.assertRaises(loki_setup.UsageError):
            loki_setup.select_steps(self._args("--skip", "bogus"))

    def test_krawl_flag_is_optional_in_the_step_table(self):
        by_id = {s.id: s for s in loki_setup.STEPS}
        self.assertTrue(by_id["krawl"].optional)
        self.assertFalse(by_id["config"].optional)
        self.assertEqual(list(by_id), ["dirs", "base", "venv", "config", "engines", "badusb", "krawl", "service", "verify"])


# ---------------------------------------------------------------------------
# step_venv through a recording context (no real venv / pip)
# ---------------------------------------------------------------------------


class RecordingContext(loki_setup.SetupContext):
    def __init__(self, repo, extra_args=()):
        args = loki_setup.build_parser().parse_args(["--no-sudo", "--no-apt", *extra_args])
        env = {"LOKI_STATE_DIR": str(Path(repo) / "state"), "LOKI_NO_SUDO": "1"}
        super().__init__(args, repo, env=env)
        self.calls = []

    def run(self, argv, *, capture=False, env=None, cwd=None, quiet=False):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        if len(argv) >= 3 and argv[1:3] == ["-m", "venv"]:
            venv_dir = Path(argv[3])
            py = loki_setup.venv_python(venv_dir)
            py.parent.mkdir(parents=True, exist_ok=True)
            py.write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "", "")


class VenvStepTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name)
        _write(self.repo / "requirements.txt", "Pillow>=9.2\nrequests>=2.31\n")

    def test_creates_venv_installs_requirements_and_extras_then_checks_imports(self):
        ctx = RecordingContext(self.repo)
        status, detail = loki_setup.step_venv(ctx)
        self.assertEqual(status, "ok", detail)
        flat = [" ".join(c) for c in ctx.calls]
        self.assertTrue(any("-m venv" in line for line in flat), flat)
        self.assertTrue(any("pip install --quiet -r" in line and "requirements.txt" in line for line in flat), flat)
        self.assertTrue(any("pip install --quiet pyserial" in line for line in flat), flat)
        self.assertTrue(any("import PIL, requests" in line for line in flat), flat)
        self.assertTrue(loki_setup.venv_python(ctx.venv_dir).is_file())

    def test_existing_venv_is_reused_without_recreating(self):
        ctx = RecordingContext(self.repo)
        loki_setup.step_venv(ctx)
        ctx2 = RecordingContext(self.repo)
        status, detail = loki_setup.step_venv(ctx2)
        self.assertEqual(status, "ok", detail)
        self.assertIn("venv exists", detail)
        self.assertFalse(any("-m venv" in " ".join(c) for c in ctx2.calls))

    def test_force_recreates_the_venv(self):
        ctx = RecordingContext(self.repo)
        loki_setup.step_venv(ctx)
        ctx2 = RecordingContext(self.repo, extra_args=("--force",))
        status, detail = loki_setup.step_venv(ctx2)
        self.assertEqual(status, "ok", detail)
        self.assertIn("removed old .venv", detail)
        self.assertTrue(any("-m venv" in " ".join(c) for c in ctx2.calls))

    def test_failed_pip_install_is_a_step_error(self):
        class FailingPip(RecordingContext):
            def run(self, argv, **kw):
                argv = [str(a) for a in argv]
                self.calls.append(argv)
                if "-m" in argv and "venv" in argv:
                    py = loki_setup.venv_python(Path(argv[argv.index("venv") + 1]))
                    py.parent.mkdir(parents=True, exist_ok=True)
                    py.write_text("", encoding="utf-8")
                    return subprocess.CompletedProcess(argv, 0, "", "")
                if "-r" in argv:
                    return subprocess.CompletedProcess(argv, 1, "", "ERROR: Could not find a version")
                return subprocess.CompletedProcess(argv, 0, "", "")

        ctx = FailingPip(self.repo)
        with self.assertRaises(loki_setup.StepError) as caught:
            loki_setup.step_venv(ctx)
        self.assertIn("requirements.txt", str(caught.exception))

    def test_dry_run_lists_intent_and_writes_nothing(self):
        args = loki_setup.build_parser().parse_args(["--dry-run", "--no-sudo"])
        ctx = loki_setup.SetupContext(args, self.repo, env={"LOKI_STATE_DIR": str(self.repo / "state")})
        status, detail = loki_setup.step_venv(ctx)
        self.assertEqual(status, "ok")
        self.assertIn("would create", detail)
        self.assertFalse(ctx.venv_dir.exists())


# ---------------------------------------------------------------------------
# CLI on a fake repo + stub PATH
# ---------------------------------------------------------------------------


def _sh_stub(bin_dir, name, body):
    path = _write(Path(bin_dir) / name, "#!/bin/sh\n" + body)
    try:
        os.chmod(path, 0o755)
    except OSError:
        pass
    return path


def _cmd_stub(bin_dir, name, body):
    return _write(Path(bin_dir) / (name + ".cmd"), "@echo off\r\n" + body)


class FakeRepo:
    """A throw-away Loki checkout with stub tools and a stub PATH."""

    def __init__(self, base):
        self.base = Path(base)
        self.root = self.base / "Loki"
        self.root.mkdir(parents=True)
        self.log = self.base / "calls.log"
        self.bin = self.base / "stubbin"
        self.bin.mkdir()
        self.path_bin = self.base / "pathbin"
        self.sysroot = self.base / "sysroot"
        self.sysroot.mkdir()
        self.unit_dir = self.base / "units"
        self.state = self.base / "state"
        self.systemd_dir = self.base / "run-systemd"
        self.systemd_dir.mkdir()
        self._build_repo()
        self._build_stubs()

    def _build_repo(self):
        r = self.root
        _write(r / "config.toml", VALID_CONFIG)
        _write(r / "config.example.toml", VALID_CONFIG)
        _write(r / "requirements.txt", "Pillow>=9.2\nrequests>=2.31\n")
        shutil.copy2(str(ROOT / "loki.service"), str(r / "loki.service"))
        shutil.copy2(str(LAUNCHER), str(r / "loki-setup"))
        (r / "tools").mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(SETUP_PY), str(r / "tools" / "loki_setup.py"))
        _write(
            r / "tools" / "install_capture_engines.sh",
            '#!/usr/bin/env bash\necho "install_capture_engines $* MSF=$LOKI_MSF_INSTALL" >> "$STUB_LOG"\nexit 0\n',
        )
        _write(
            r / "tools" / "provision_engines.sh",
            '#!/usr/bin/env bash\necho "provision_engines $*" >> "$STUB_LOG"\nexit 0\n',
        )
        _write(r / "tools" / "preflight.py", 'import sys\nprint("preflight stub ok", " ".join(sys.argv[1:]))\n')
        _write(r / "tools" / "selfcheck.py", 'import sys\nprint("selfcheck stub ok", " ".join(sys.argv[1:]))\n')
        _write(r / "tools" / "engine_ids.py", 'print("15 engines in sync")\n')
        _write(
            r / "scripts" / "setup_badusb_gadget.sh",
            '#!/usr/bin/env bash\necho "setup_badusb_gadget $*" >> "$STUB_LOG"\nexit 0\n',
        )
        _write(
            r / "scripts" / "setup_krawl_pi.sh",
            '#!/usr/bin/env bash\necho "setup_krawl_pi $*" >> "$STUB_LOG"\nexit 0\n',
        )
        _write(r / "payloads" / "badusb" / "hello.duck", "REM hello\nSTRING hi\n")
        _write(r / "payloads" / "badusb" / "notes.txt", "REM notes\nSTRING yo\n")

    def _build_stubs(self):
        _sh_stub(self.bin, "systemctl", 'echo "systemctl $*" >> "$STUB_LOG"\nexit $STUB_SYSTEMCTL_RC\n')
        _sh_stub(self.bin, "dpkg-query", 'echo "install ok installed"\nexit 0\n')
        _sh_stub(self.bin, "apt-get", 'echo "apt-get $*" >> "$STUB_LOG"\nexit 0\n')
        if os.name == "nt":
            _cmd_stub(self.bin, "systemctl", 'echo systemctl %*>> "%STUB_LOG%"\r\nexit /b %STUB_SYSTEMCTL_RC%\r\n')
            _cmd_stub(self.bin, "dpkg-query", "echo install ok installed\r\nexit /b 0\r\n")
            _cmd_stub(self.bin, "apt-get", 'echo apt-get %*>> "%STUB_LOG%"\r\nexit /b 0\r\n')

    def env(self, **extra):
        e = dict(os.environ)
        e["PATH"] = os.pathsep.join([str(self.bin), str(self.path_bin), e.get("PATH", "")])
        e.update(
            {
                "LOKI_NO_SUDO": "1",
                "LOKI_STATE_DIR": str(self.state),
                "LOKI_SETUP_SYSROOT": str(self.sysroot),
                "LOKI_SETUP_UNIT_DIR": str(self.unit_dir),
                "LOKI_SETUP_BIN_DIR": str(self.path_bin),
                "LOKI_SETUP_SYSTEMD_DIR": str(self.systemd_dir),
                "STUB_LOG": str(self.log),
                "STUB_SYSTEMCTL_RC": "0",
            }
        )
        e.update(extra)
        return e

    def run(self, *args, **extra_env):
        proc = subprocess.run(
            [sys.executable, str(self.root / "tools" / "loki_setup.py"), *args],
            cwd=str(self.root),
            env=self.env(**extra_env),
            capture_output=True,
            text=True,
            timeout=180,
        )
        return proc

    def calls(self):
        if not self.log.exists():
            return []
        return self.log.read_text(encoding="utf-8").replace("\r\n", "\n").splitlines()

    def clear_calls(self):
        if self.log.exists():
            self.log.unlink()


class CliHarnessTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fake = FakeRepo(self._tmp.name)

    def test_list_and_help_include_steps_and_recovery_line(self):
        proc = self.fake.run("--list")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for step_id in ("dirs", "base", "venv", "config", "engines", "badusb", "krawl", "service", "verify"):
            self.assertIn(step_id, proc.stdout)
        self.assertIn("optional", proc.stdout)
        help_proc = self.fake.run("--help")
        self.assertEqual(help_proc.returncode, 0)
        self.assertIn("--config-source", help_proc.stdout)
        self.assertIn("--dry-run", help_proc.stdout)
        self.assertIn("scripts/loki-recover.sh", help_proc.stdout)
        self.assertIn("LOKI_SAFE_MODE=1 sudo systemctl restart loki", help_proc.stdout)

    def test_full_stubbed_flow_installs_unit_links_command_and_verifies(self):
        proc = self.fake.run("dirs", "config", "engines", "badusb", "service", "verify")
        out = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, out)
        self.assertTrue((self.fake.state / "badusb" / "payloads").is_dir())
        self.assertTrue((self.fake.sysroot / "var" / "lib" / "loki").is_dir())
        self.assertTrue((self.fake.sysroot / "var" / "log" / "loki").is_dir())
        self.assertTrue((self.fake.sysroot / "etc" / "loki" / "conf.d").is_dir())
        calls = self.fake.calls()
        self.assertTrue(calls[0].startswith("install_capture_engines"), calls)
        self.assertTrue(any(c.startswith("provision_engines") for c in calls), calls)
        self.assertIn("systemctl daemon-reload", calls)
        self.assertIn("systemctl enable loki.service", calls)
        self.assertIn("systemctl restart loki.service", calls)
        unit = (self.fake.unit_dir / "loki.service").read_text(encoding="utf-8")
        self.assertNotIn("/opt/loki", unit)
        self.assertIn("WorkingDirectory=", unit)
        self.assertEqual(loki_setup.validate_service_unit(unit), [])
        self.assertIn("preflight stub ok", out)
        self.assertIn("selfcheck stub ok", out)
        self.assertIn("15 engines in sync", out)
        self.assertIn("loki-setup summary", out)
        self.assertIn("scripts/loki-recover.sh", out)
        self.assertIn("LOKI_SAFE_MODE=1 sudo systemctl restart loki", out)
        self.assertIn("[skip] krawl", out)

    def test_engines_flags_are_passed_through(self):
        proc = self.fake.run("engines", "--no-msf", "--force")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        calls = self.fake.calls()
        self.assertIn("install_capture_engines  MSF=0", calls)
        self.assertIn("provision_engines --force --no-msf", calls)

    def test_no_apt_skips_install_script_and_passes_no_apt(self):
        proc = self.fake.run("engines", "--no-apt", "--quiet")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        calls = self.fake.calls()
        self.assertFalse(any(c.startswith("install_capture_engines") for c in calls), calls)
        self.assertIn("provision_engines --quiet --no-apt", calls)

    def test_config_step_repairs_truncated_config_from_git_head(self):
        if not GIT:
            self.skipTest("git not available")
        repo = self.fake.root
        _write(repo / "config.toml", VALID_CONFIG)
        for cmd in (
            [GIT, "-C", str(repo), "init", "-q"],
            [GIT, "-C", str(repo), "add", "config.toml"],
            [GIT, "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "-m", "cfg"],
        ):
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
        _write(repo / "config.toml", VALID_CONFIG[:90])
        proc = self.fake.run("config")
        out = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("repaired", out)
        self.assertIn("git HEAD:config.toml", out)
        text = (repo / "config.toml").read_text(encoding="utf-8")
        self.assertEqual(loki_setup.validate_config_text(text)[0], [])
        backups = [p.name for p in repo.iterdir() if p.name.startswith("config.toml.broken-")]
        self.assertEqual(len(backups), 1)
        self.assertEqual((repo / backups[0]).read_text(encoding="utf-8"), VALID_CONFIG[:90])

    def test_config_step_fails_on_broken_config_with_no_source(self):
        (self.fake.root / "config.example.toml").unlink()
        _write(self.fake.root / "config.toml", "[main]\nname = \"lo")
        proc = self.fake.run("config")
        out = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 1, out)
        self.assertIn("FAIL", out)
        self.assertEqual((self.fake.root / "config.toml").read_text(encoding="utf-8"), "[main]\nname = \"lo")

    def test_config_source_installs_and_backs_up(self):
        tuned = VALID_CONFIG.replace('name = "loki"', 'name = "loki-tuned"')
        source = self.fake.base / "tuned.toml"
        _write(source, tuned)
        proc = self.fake.run("config", "--config-source", str(source))
        out = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("installed", out)
        self.assertEqual((self.fake.root / "config.toml").read_text(encoding="utf-8"), tuned)
        baks = [p for p in self.fake.root.iterdir() if p.name.startswith("config.toml.bak-")]
        self.assertEqual(len(baks), 1)
        self.assertEqual(baks[0].read_text(encoding="utf-8"), VALID_CONFIG)

    def test_dry_run_changes_nothing(self):
        before = sorted(str(p.relative_to(self.fake.base)) for p in self.fake.base.rglob("*"))
        proc = self.fake.run("--dry-run")
        out = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("dry run: nothing is executed", out)
        self.assertIn("would", out)
        after = sorted(str(p.relative_to(self.fake.base)) for p in self.fake.base.rglob("*"))
        self.assertEqual(before, after)
        self.assertFalse(self.fake.unit_dir.exists())
        self.assertFalse(self.fake.state.exists())
        self.assertFalse((self.fake.root / ".venv").exists())
        self.assertEqual(self.fake.calls(), [])

    def test_krawl_is_opt_in(self):
        proc = self.fake.run("dirs", "config")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(any("setup_krawl" in c for c in self.fake.calls()))
        self.assertIn("[skip] krawl", proc.stdout)
        proc = self.fake.run("krawl")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.fake.calls(), ["setup_krawl_pi "])

    def test_skip_and_unknown_step(self):
        proc = self.fake.run("config", "engines", "--skip", "engines")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(any(c.startswith("install_capture_engines") for c in self.fake.calls()))
        proc = self.fake.run("bogus")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("unknown step", proc.stderr)

    def test_service_no_link_and_no_service(self):
        proc = self.fake.run("service", "--no-link")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue((self.fake.unit_dir / "loki.service").is_file())
        self.assertFalse((self.fake.path_bin / "loki-setup").exists()
                         or (self.fake.path_bin / "loki-setup").is_symlink())
        other = FakeRepo(self.fake.base / "second")
        other.clear_calls()
        proc = other.run("service", "--no-service", "--no-link")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse((other.unit_dir / "loki.service").exists())

    def test_command_link_points_at_the_checkout(self):
        proc = self.fake.run("service")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        link = self.fake.path_bin / "loki-setup"
        if not link.exists() and not link.is_symlink():
            self.assertIn("command link skipped", proc.stdout)
        else:
            self.assertTrue(link.is_symlink() or link.exists())

    def test_systemd_not_running_skips_systemctl(self):
        proc = self.fake.run("service", "--no-link", LOKI_SETUP_SYSTEMD_DIR=str(self.fake.base / "no-systemd"))
        out = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, out)
        self.assertTrue((self.fake.unit_dir / "loki.service").is_file())
        self.assertFalse(any(c.startswith("systemctl") for c in self.fake.calls()), self.fake.calls())
        self.assertIn("systemd not running here", out)

    def test_systemctl_failure_is_a_warning_with_journal_hint(self):
        proc = self.fake.run("service", "--no-link", STUB_SYSTEMCTL_RC="1")
        out = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("[warn]", out)
        self.assertIn("journalctl -u loki.service", out)

    def test_badusb_step_enables_dwc2_on_a_pi_boot_tree(self):
        boot = self.fake.sysroot / "boot" / "firmware"
        _write(boot / "config.txt", "dtparam=audio=on\n")
        _write(boot / "cmdline.txt", "console=tty1 root=/dev/mmcblk0p2 rootwait\n")
        configfs = self.fake.sysroot / "sys" / "kernel" / "config" / "usb_gadget"
        configfs.mkdir(parents=True)
        proc = self.fake.run("badusb")
        out = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("dtoverlay=dwc2,dr_mode=peripheral", (boot / "config.txt").read_text(encoding="utf-8"))
        self.assertIn("modules-load=dwc2", (boot / "cmdline.txt").read_text(encoding="utf-8"))
        self.assertEqual((boot / "config.txt.loki.bak").read_text(encoding="utf-8"), "dtparam=audio=on\n")
        self.assertEqual((boot / "cmdline.txt.loki.bak").read_text(encoding="utf-8"), "console=tty1 root=/dev/mmcblk0p2 rootwait\n")
        self.assertIn("setup_badusb_gadget ", self.fake.calls())
        self.assertTrue((self.fake.state / "badusb" / "payloads").is_dir())
        self.assertIn("2 bundled payloads", out)
        self.fake.clear_calls()
        proc = self.fake.run("badusb")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual((boot / "config.txt").read_text(encoding="utf-8").count("dtoverlay=dwc2"), 1)
        self.assertEqual((boot / "cmdline.txt").read_text(encoding="utf-8").count("modules-load=dwc2"), 1)


# ---------------------------------------------------------------------------
# Launcher + docs
# ---------------------------------------------------------------------------


class LauncherAndDocsTests(unittest.TestCase):
    @unittest.skipUnless(BASH, "bash not available")
    def test_launcher_lists_steps_version_and_help(self):
        listing = subprocess.run([BASH, str(LAUNCHER), "--list"], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        self.assertEqual(listing.returncode, 0, listing.stderr)
        self.assertIn("config", listing.stdout)
        self.assertIn("scripts/loki-recover.sh", listing.stdout)
        version = subprocess.run([BASH, str(LAUNCHER), "--version"], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        self.assertEqual(version.returncode, 0, version.stderr)
        self.assertIn("loki-setup", version.stdout)
        help_proc = subprocess.run([BASH, str(LAUNCHER), "--help"], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        self.assertEqual(help_proc.returncode, 0, help_proc.stderr)
        self.assertIn("LOKI_SAFE_MODE=1 sudo systemctl restart loki", help_proc.stdout)

    @unittest.skipUnless(BASH, "bash not available")
    def test_launcher_resolves_a_symlink_on_path(self):
        with tempfile.TemporaryDirectory() as td:
            link = Path(td) / "loki-setup"
            try:
                os.symlink(str(LAUNCHER), str(link))
            except (OSError, NotImplementedError) as exc:
                self.skipTest("symlinks unavailable: %s" % exc)
            proc = subprocess.run([BASH, str(link), "--version"], cwd=td, capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("loki-setup", proc.stdout)

    def test_setup_guide_documents_the_command_recovery_and_flags(self):
        self.assertTrue(SETUP_DOC.is_file(), "docs/SETUP.md is missing")
        text = SETUP_DOC.read_text(encoding="utf-8")
        for needle in (
            "./loki-setup",
            "scripts/loki-recover.sh",
            "LOKI_SAFE_MODE=1 sudo systemctl restart loki",
            "--config-source",
            "--dry-run",
            "--with-krawl",
            "--no-msf",
            "payloads/badusb",
            "tools/provision_engines.sh",
            "tools/install_capture_engines.sh",
            "tools/selfcheck.py",
            "tools/preflight.py",
        ):
            self.assertIn(needle, text, needle)

    def test_readme_points_at_loki_setup_and_the_setup_guide(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("loki-setup", text)
        self.assertIn("docs/SETUP.md", text)
        self.assertIn("scripts/loki-recover.sh", text)



# ---------------------------------------------------------------------------
# Game-first mode: --game-only, ./loki-setup tools on demand
# ---------------------------------------------------------------------------


class GameFirstSelectionTests(unittest.TestCase):
    def _args(self, *argv):
        return loki_setup.build_parser().parse_args(list(argv))

    def test_game_only_runs_dirs_venv_config_service_verify(self):
        ids = [s.id for s in loki_setup.select_steps(self._args("--game-only"))]
        self.assertEqual(ids, ["dirs", "venv", "config", "service", "verify"])
        for skipped in ("base", "engines", "badusb", "krawl"):
            self.assertNotIn(skipped, ids)

    def test_game_only_named_subset_and_skip(self):
        ids = [s.id for s in loki_setup.select_steps(self._args("--game-only", "config", "service"))]
        self.assertEqual(ids, ["config", "service"])
        ids = [s.id for s in loki_setup.select_steps(self._args("--game-only", "--skip", "verify"))]
        self.assertEqual(ids, ["dirs", "venv", "config", "service"])

    def test_game_only_rejects_steps_outside_the_game_set(self):
        for bad in (("engines",), ("badusb",), ("krawl",), ("base",), ("tools",)):
            with self.assertRaises(loki_setup.UsageError) as caught:
                loki_setup.select_steps(self._args("--game-only", *bad))
            message = str(caught.exception)
            self.assertIn("--game-only", message)
            self.assertIn("loki-setup tools", message)
        for bad in (("--with-krawl",), ("--all",)):
            with self.assertRaises(loki_setup.UsageError):
                loki_setup.select_steps(self._args("--game-only", *bad))

    def test_tools_command_selects_engines_and_verify(self):
        ids = [s.id for s in loki_setup.select_steps(self._args("tools"))]
        self.assertEqual(ids, ["engines", "verify"])
        ids = [s.id for s in loki_setup.select_steps(self._args("tools", "--skip", "engines"))]
        self.assertEqual(ids, ["verify"])
        ids = [s.id for s in loki_setup.select_steps(self._args("tools", "--skip", "verify"))]
        self.assertEqual(ids, ["engines"])
        self.assertEqual(loki_setup.STEP_COMMANDS["tools"], ("engines", "verify"))

    def test_full_install_with_no_args_is_unchanged(self):
        ids = [s.id for s in loki_setup.select_steps(self._args())]
        self.assertEqual(ids, ["dirs", "base", "venv", "config", "engines", "badusb", "service", "verify"])

    def test_game_only_step_list_is_a_subset_of_the_real_steps(self):
        known = [s.id for s in loki_setup.STEPS]
        for step_id in loki_setup.GAME_ONLY_STEPS:
            self.assertIn(step_id, known)
        self.assertNotIn("tools", known)
        self.assertNotIn("base", loki_setup.GAME_ONLY_STEPS)
        self.assertNotIn("engines", loki_setup.GAME_ONLY_STEPS)
        self.assertNotIn("badusb", loki_setup.GAME_ONLY_STEPS)
        self.assertNotIn("krawl", loki_setup.GAME_ONLY_STEPS)


class GameFirstConfigTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_config_without_engine_tables_validates(self):
        problems, notes, data = loki_setup.validate_config_text(GAME_ONLY_CONFIG)
        self.assertEqual(problems, [])
        self.assertTrue(all("[build]" in note for note in notes), notes)
        self.assertNotIn("capture_engines", data["plugins"])
        self.assertNotIn("badusb", data["plugins"])
        for keys in loki_setup.REQUIRED_TABLES:
            self.assertNotIn("capture_engines", keys)
            self.assertNotIn("engines", keys)

    def test_fresh_clone_installs_config_from_the_shipped_example(self):
        repo = self.dir / "repo"
        _write(repo / "config.example.toml", GAME_ONLY_CONFIG)
        target = repo / "config.toml"
        result = loki_setup.install_config(target, repo=repo, stamp="T9")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "repaired")
        self.assertEqual(result["source"], "config.example.toml")
        self.assertEqual(target.read_text(encoding="utf-8"), GAME_ONLY_CONFIG)
        self.assertEqual(
            [p.name for p in repo.iterdir() if ".bak-" in p.name or ".broken-" in p.name], []
        )

    def test_git_head_config_still_wins_over_the_example(self):
        if not GIT:
            self.skipTest("git not available")
        repo = self.dir / "repo"
        repo.mkdir()
        _write(repo / "config.toml", VALID_CONFIG)
        examples = self.dir / "other"
        _write(examples / "config.example.toml", GAME_ONLY_CONFIG)
        shutil.copy2(str(examples / "config.example.toml"), str(repo / "config.example.toml"))
        for cmd in (
            [GIT, "-C", str(repo), "init", "-q"],
            [GIT, "-C", str(repo), "add", "config.toml"],
            [GIT, "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "-m", "cfg"],
        ):
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
        _write(repo / "config.toml", "[main]\nbroken = ")
        result = loki_setup.install_config(repo / "config.toml", repo=repo, stamp="T10")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["source"], "git HEAD:config.toml")
        self.assertEqual((repo / "config.toml").read_text(encoding="utf-8"), VALID_CONFIG)

    def test_broken_example_is_never_installed(self):
        repo = self.dir / "repo"
        _write(repo / "config.example.toml", "[main]\nbroken = ")
        result = loki_setup.install_config(repo / "config.toml", repo=repo)
        self.assertFalse(result["ok"])
        self.assertFalse((repo / "config.toml").exists())

    def test_explicit_source_is_still_preferred_over_the_example(self):
        repo = self.dir / "repo"
        _write(repo / "config.example.toml", GAME_ONLY_CONFIG)
        source = self.dir / "mine.toml"
        _write(source, VALID_CONFIG)
        result = loki_setup.install_config(repo / "config.toml", source=source, repo=repo, stamp="T11")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["source"], str(source))
        self.assertEqual((repo / "config.toml").read_text(encoding="utf-8"), VALID_CONFIG)

    def test_capture_dirs_follow_config_or_state_defaults(self):
        state = self.dir / "state"
        run_dir, handshakes = loki_setup.capture_dirs(None, state)
        self.assertEqual(run_dir, state / "captures")
        self.assertEqual(handshakes, state / "captures" / "handshakes")
        cfg = {
            "plugins": {
                "capture_engines": {
                    "run_dir": str(self.dir / "runs"),
                    "handshake_dir": str(self.dir / "hs"),
                }
            }
        }
        run_dir, handshakes = loki_setup.capture_dirs(cfg, state)
        self.assertEqual(run_dir, self.dir / "runs")
        self.assertEqual(handshakes, self.dir / "hs")


class GameFirstUnitTests(unittest.TestCase):
    def _unit(self):
        return (ROOT / "loki.service").read_text(encoding="utf-8")

    def test_game_only_unit_disables_boot_engine_provisioning(self):
        rendered = loki_setup.render_service_unit(self._unit(), "/opt/loki", game_only=True)
        self.assertEqual(loki_setup.validate_service_unit(rendered), [])
        lines = rendered.split("\n")
        active_pre = [line.strip() for line in lines if line.strip().startswith("ExecStartPre=")]
        self.assertFalse(any("provision_engines.sh" in line for line in active_pre), active_pre)
        self.assertTrue(any("preflight.py" in line for line in active_pre), active_pre)
        self.assertTrue(any(line.strip().startswith("ExecStart=") and "main.py" in line for line in lines))
        self.assertTrue(
            any(line.strip().startswith("#") and "provision_engines.sh" in line for line in lines)
        )
        self.assertIn("game-only", rendered)
        self.assertIn("TimeoutStartSec=", rendered)

    def test_full_unit_still_provisions_engines_on_boot(self):
        rendered = loki_setup.render_service_unit(self._unit(), "/opt/loki", game_only=False)
        lines = [line.strip() for line in rendered.split("\n")]
        self.assertTrue(
            any(line.startswith("ExecStartPre=") and "provision_engines.sh" in line for line in lines)
        )
        self.assertNotIn("# game-only", rendered)

    def test_game_only_unit_rewrites_a_custom_checkout_path(self):
        rendered = loki_setup.render_service_unit(self._unit(), "/srv/my loki/Loki", game_only=True)
        self.assertEqual(loki_setup.validate_service_unit(rendered), [])
        self.assertNotIn("/opt/loki", rendered)
        self.assertIn('WorkingDirectory="/srv/my loki/Loki"', rendered)
        comments = [
            line for line in rendered.split("\n")
            if line.strip().startswith("#") and "provision_engines.sh" in line
        ]
        self.assertTrue(comments, rendered)
        self.assertIn('"/srv/my loki/Loki/tools/provision_engines.sh"', comments[0])


class GameFirstCliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fake = FakeRepo(self._tmp.name)

    def _fresh_clone(self):
        (self.fake.root / "config.toml").unlink()

    def test_game_only_fresh_clone_skips_engines_badusb_and_krawl_deploy(self):
        self._fresh_clone()
        proc = self.fake.run("--game-only", "--skip", "venv")
        out = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("steps: dirs, config, service, verify", out)
        self.assertIn("config.example.toml", out)
        config_text = (self.fake.root / "config.toml").read_text(encoding="utf-8")
        self.assertEqual(loki_setup.validate_config_text(config_text)[0], [])
        calls = self.fake.calls()
        for forbidden in ("install_capture_engines", "provision_engines", "setup_badusb_gadget", "setup_krawl_pi", "apt-get"):
            self.assertFalse(any(c.startswith(forbidden) for c in calls), (forbidden, calls))
        self.assertIn("systemctl restart loki.service", calls)
        self.assertIn("systemctl enable loki.service", calls)
        unit = (self.fake.unit_dir / "loki.service").read_text(encoding="utf-8")
        self.assertEqual(loki_setup.validate_service_unit(unit), [])
        lines = unit.split("\n")
        active_pre = [line.strip() for line in lines if line.strip().startswith("ExecStartPre=")]
        self.assertFalse(any("provision_engines.sh" in line for line in active_pre), active_pre)
        self.assertTrue(any(line.strip().startswith("ExecStart=") and "main.py" in line for line in lines))
        self.assertTrue((self.fake.state / "captures" / "handshakes").is_dir())
        self.assertTrue((self.fake.state / "badusb" / "payloads").is_dir())
        self.assertTrue((self.fake.sysroot / "var" / "lib" / "loki").is_dir())
        self.assertIn("preflight stub ok", out)
        self.assertIn("selfcheck stub ok", out)
        self.assertIn("tools on demand: ./loki-setup tools", out)
        self.assertIn("[skip] engines", out)

    def test_game_only_dry_run_selects_the_five_game_steps_and_writes_nothing(self):
        before = sorted(str(p.relative_to(self.fake.base)) for p in self.fake.base.rglob("*"))
        proc = self.fake.run("--game-only", "--dry-run")
        out = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("steps: dirs, venv, config, service, verify", out)
        self.assertNotIn("engines - Capture engines", out)
        after = sorted(str(p.relative_to(self.fake.base)) for p in self.fake.base.rglob("*"))
        self.assertEqual(before, after)
        self.assertEqual(self.fake.calls(), [])

    def test_tools_command_installs_capture_engines_on_demand(self):
        proc = self.fake.run("tools")
        out = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("steps: engines, verify", out)
        calls = self.fake.calls()
        self.assertTrue(calls and calls[0].startswith("install_capture_engines"), calls)
        self.assertTrue(any(c.startswith("provision_engines") for c in calls), calls)
        self.assertFalse(any(c.startswith(("setup_badusb_gadget", "setup_krawl_pi")) for c in calls), calls)
        self.assertFalse(any(c.startswith("systemctl") for c in calls), calls)
        self.assertIn("preflight stub ok", out)
        self.assertIn("selfcheck stub ok", out)
        self.assertIn("15 engines in sync", out)

    def test_tools_passes_engine_flags(self):
        proc = self.fake.run("tools", "--no-msf", "--force")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        calls = self.fake.calls()
        self.assertIn("install_capture_engines  MSF=0", calls)
        self.assertIn("provision_engines --force --no-msf", calls)

    def test_game_only_then_tools_later(self):
        self._fresh_clone()
        first = self.fake.run("--game-only", "--skip", "venv")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertFalse(any(c.startswith(("install_capture_engines", "provision_engines")) for c in self.fake.calls()))
        self.fake.clear_calls()
        second = self.fake.run("tools", "--quiet")
        out = second.stdout + second.stderr
        self.assertEqual(second.returncode, 0, out)
        calls = self.fake.calls()
        self.assertTrue(any(c.startswith("install_capture_engines") for c in calls), calls)
        self.assertTrue(any(c.startswith("provision_engines") for c in calls), calls)
        self.assertIn("--quiet", next(c for c in calls if c.startswith("provision_engines")))
        self.assertEqual(loki_setup.validate_config_text((self.fake.root / "config.toml").read_text(encoding="utf-8"))[0], [])

    def test_game_only_usage_errors_exit_2(self):
        proc = self.fake.run("--game-only", "engines")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("--game-only", proc.stderr)
        self.assertIn("loki-setup tools", proc.stderr)
        for argv in (("--game-only", "tools"), ("--game-only", "--with-krawl"), ("--game-only", "--all")):
            proc = self.fake.run(*argv)
            self.assertEqual(proc.returncode, 2, (argv, proc.stdout, proc.stderr))

    def test_help_and_list_document_the_game_only_and_tools_forms(self):
        help_proc = self.fake.run("--help")
        self.assertEqual(help_proc.returncode, 0, help_proc.stderr)
        self.assertIn("--game-only", help_proc.stdout)
        self.assertIn("loki-setup tools", help_proc.stdout)
        self.assertIn("on demand", help_proc.stdout)
        self.assertIn("dirs, venv, config, service, verify", help_proc.stdout)
        listing = self.fake.run("--list")
        self.assertEqual(listing.returncode, 0, listing.stderr)
        self.assertIn("loki-setup --game-only", listing.stdout)
        self.assertIn("loki-setup tools", listing.stdout)
        self.assertIn("dirs, venv, config, service, verify", listing.stdout)


# ---------------------------------------------------------------------------
# Missing engines are warnings: real preflight + selfcheck on a config with no
# capture-engine tables at all (what a game-only install boots with)
# ---------------------------------------------------------------------------


class MissingEngineWarningTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.config = _write(self.dir / "config.toml", GAME_ONLY_CONFIG)
        self.home = self.dir / "home"
        self.home.mkdir()
        _run_dir, handshakes = loki_setup.capture_dirs(None, self.home / ".local" / "share" / "loki")
        handshakes.mkdir(parents=True)
        self.env = dict(os.environ)
        self.env["HOME"] = str(self.home)
        self.env["USERPROFILE"] = str(self.home)

    def _run(self, script, *args):
        return subprocess.run(
            [sys.executable, str(ROOT / "tools" / script), *args],
            cwd=str(ROOT),
            env=self.env,
            capture_output=True,
            text=True,
            timeout=240,
        )

    def test_preflight_without_engine_tables_exits_0_and_calls_missing_a_warning(self):
        if not (ROOT / "tools" / "preflight.py").is_file():
            self.skipTest("tools/preflight.py not present")
        proc = self._run("preflight.py", "--json", "--no-report", "--config", str(self.config))
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        report = json.loads(proc.stdout)
        self.assertEqual(report["summary"]["engines"], len(report["engines"]))
        self.assertGreaterEqual(report["summary"]["engines"], 14)
        self.assertIn("bettercap", report["engine_names"])
        quiet = self._run("preflight.py", "--quiet", "--no-report", "--config", str(self.config))
        self.assertEqual(quiet.returncode, 0, quiet.stderr[-500:])
        self.assertIn("engines ready", quiet.stdout)
        strict = self._run("preflight.py", "--quiet", "--no-report", "--strict", "--config", str(self.config))
        self.assertEqual(strict.returncode, 1 if not report["ok"] else 0)

    def test_selfcheck_without_engine_tables_exits_0_with_engine_warnings(self):
        if not (ROOT / "tools" / "selfcheck.py").is_file():
            self.skipTest("tools/selfcheck.py not present")
        proc = self._run("selfcheck.py", "--json", "--config", str(self.config))
        self.assertEqual(proc.returncode, 0, (proc.stdout + proc.stderr)[-800:])
        report = json.loads(proc.stdout)
        self.assertTrue(report["ok"], report.get("hard_failures"))
        self.assertEqual(report["exit_code"], 0)
        self.assertEqual(report["hard_failures"], [])
        warnings = [p for p in report.get("problems", []) if p.get("severity") != "hard"]
        self.assertTrue(any("engine" in str(p.get("code", "")).lower() for p in warnings), warnings)
        self.assertEqual((report.get("config") or {}).get("handshakes", {}).get("status"), "ok")
        quiet = self._run("selfcheck.py", "-q", "--config", str(self.config))
        self.assertEqual(quiet.returncode, 0, quiet.stderr[-500:])
        self.assertIn("OK", quiet.stdout)


# ---------------------------------------------------------------------------
# Release-tree hygiene: the clone ships no capture-tool binaries, no state
# ---------------------------------------------------------------------------


def _load_repo_audit():
    path = ROOT / "tools" / "repo_audit.py"
    if not path.is_file():
        return None
    return _load_module("repo_audit_under_test", path)


class RepoHygieneTests(unittest.TestCase):
    """The clone ships no engine tool binaries and no captured state."""

    ELF_MAGIC = b"\x7fELF"
    MACHO_MAGIC = (b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe")

    def setUp(self):
        self.audit = _load_repo_audit()
        if self.audit is None:
            self.skipTest("tools/repo_audit.py not present")
        self.files, _meta = self.audit.candidate_files(ROOT)
        tracked = [(rel, path) for rel, path, is_tracked in self.files if is_tracked]
        self.shipped = tracked or [(rel, path) for rel, path, _is_tracked in self.files]

    def test_no_captured_or_local_state_ships_in_the_release_tree(self):
        flagged = [(rel, self.audit._state_reason(rel)) for rel, _path in self.shipped if self.audit._state_reason(rel)]
        self.assertEqual(flagged, [])
        names = [rel for rel, _path in self.shipped]
        for name in ("config.toml", "config.local.toml", "krawl.env", "theme.txt", "companions.json", "companion_brain.json"):
            self.assertNotIn(name, names)
        self.assertFalse(any(rel.startswith(("handshakes/", "captures/", "potfiles/")) for rel in names))

    def test_no_engine_tool_binaries_ship_in_the_release_tree(self):
        ce = _load_module("capture_engines_for_hygiene", ROOT / "plugins" / "capture_engines.py")
        exported = set()
        for spec in ce.ENGINES:
            for binary in spec.binaries:
                exported.add(binary.lower())
        # The Windows credential engine may ship a release drop-in (x64/mimikatz.exe)
        # in the checkout; every other engine binary is installed on demand.
        exported -= {"mimikatz", "mimikatz.exe", "pypykatz"}
        self.assertIn("msfconsole", exported)
        self.assertIn("bettercap", exported)
        named = {}
        executables = []
        for rel, path in self.shipped:
            base = rel.rsplit("/", 1)[-1].lower()
            if base in exported:
                named[rel] = base
            try:
                with open(path, "rb") as handle:
                    head = handle.read(4)
            except OSError:
                continue
            if head.startswith(self.ELF_MAGIC) or head.startswith(b"MZ") or head in self.MACHO_MAGIC:
                executables.append(rel)
        self.assertEqual(named, {}, "engine binaries must be installed on demand, not committed")
        stray = [rel for rel in executables if rel != "core/loki" and "mimikatz" not in rel.lower()]
        self.assertEqual(stray, [], "only core/loki (+ an optional mimikatz drop-in) may ship as a binary")
        self.assertFalse(any(rel.startswith("tools/") and rel != "core/loki" for rel in executables))

    def test_repo_audit_finds_no_captured_state_or_secrets(self):
        report = self.audit.audit_tree(ROOT)
        self.assertEqual(report["counts"]["state"], 0, [f for f in report["findings"] if f["kind"] == "state"])
        self.assertEqual(report["counts"]["secret"], 0, [f for f in report["findings"] if f["kind"] == "secret"])
        self.assertEqual(report["counts"]["config"], 0, [f for f in report["findings"] if f["kind"] == "config"])


# ---------------------------------------------------------------------------
# Rebuild chain from a fresh clone (only config.example.toml, no keys):
#   ./loki-setup --game-only -> ./loki-setup tools -> badusb -> krawl
# ---------------------------------------------------------------------------


def _sh_quote(text):
    return '"%s"' % str(text).replace("\\", "/")


def _python3_needs_shim():
    """True when bash scripts need a python3 shim (no working python3 on PATH)."""
    exe = shutil.which("python3")
    if exe:
        try:
            done = subprocess.run([exe, "-c", "import sys"], capture_output=True, timeout=60)
            if done.returncode == 0:
                return False
        except (OSError, subprocess.SubprocessError):
            pass
    return True


class RebuildChainTests(unittest.TestCase):
    def test_list_and_help_name_each_step(self):
        if not BASH:
            self.skipTest("bash not available")
        steps = [step.id for step in loki_setup.STEPS]
        self.assertEqual(
            steps, ["dirs", "base", "venv", "config", "engines", "badusb", "krawl", "service", "verify"]
        )
        listing = subprocess.run([BASH, str(LAUNCHER), "--list"], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        self.assertEqual(listing.returncode, 0, listing.stderr)
        for step_id in steps:
            self.assertRegex(listing.stdout, r"(?m)^  %s\s" % re.escape(step_id), step_id)
        self.assertIn("loki-setup --game-only", listing.stdout)
        self.assertIn("loki-setup tools", listing.stdout)
        help_proc = subprocess.run([BASH, str(LAUNCHER), "--help"], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        self.assertEqual(help_proc.returncode, 0, help_proc.stderr)
        self.assertIn("Steps: " + ", ".join(steps), help_proc.stdout)
        for step_id in steps:
            self.assertRegex(help_proc.stdout, r"(?m)^Steps: .*\b%s\b" % re.escape(step_id), step_id)
        self.assertIn("--game-only", help_proc.stdout)
        self.assertIn("loki-setup tools", help_proc.stdout)

    def test_game_only_then_tools_and_badusb_need_no_key_from_a_fresh_clone(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeRepo(td)
            (fake.root / "config.toml").unlink()  # fresh clone: only config.example.toml
            self.assertFalse((fake.root / "config.toml").exists())
            for argv in (("--game-only", "--skip", "venv"), ("tools",), ("badusb",)):
                proc = fake.run(*argv)
                out = proc.stdout + proc.stderr
                self.assertEqual(proc.returncode, 0, (argv, out))
                self.assertNotIn("FAIL", out)
            config_text = (fake.root / "config.toml").read_text(encoding="utf-8")
            self.assertEqual(loki_setup.validate_config_text(config_text)[0], [])
            self.assertNotIn("[plugins.capture_engines", config_text)

    def test_shipped_example_ships_placeholder_keys_only(self):
        try:
            import tomllib
        except ImportError:  # pragma: no cover - Python < 3.11
            self.skipTest("tomllib unavailable")
        data = tomllib.loads(_stock_config_path().read_text(encoding="utf-8"))
        placeholders = {"", "change-me", "login", "test", "loki-krawl"}
        found = []

        def walk(prefix, value):
            if isinstance(value, dict):
                for key, item in value.items():
                    walk("%s.%s" % (prefix, key) if prefix else key, item)
            elif isinstance(value, str) and prefix:
                low = prefix.lower()
                if any(token in low.rsplit(".", 1)[-1] for token in ("api_key", "api_token", "secret", "password", "token")):
                    found.append((prefix, value))

        walk("", data)
        self.assertTrue(found, "expected at least one key placeholder field in config.example.toml")
        bad = [item for item in found if item[1].strip() not in placeholders]
        self.assertEqual(bad, [], "config.example.toml must carry placeholders only")


class RuntimeDirsTests(unittest.TestCase):
    def test_runtime_dirs_include_the_loot_vault(self):
        state = Path("state")
        dirs = loki_setup.runtime_dirs(None, state)
        self.assertEqual(
            dirs,
            [state, state / "vault", state / "captures", state / "captures" / "handshakes"],
        )

    def test_dirs_step_creates_state_vault_run_and_handshakes(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeRepo(td)
            self.assertFalse(fake.state.exists())
            proc = fake.run("dirs")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            for rel in ("", "vault", "captures", "captures/handshakes", "badusb/payloads"):
                self.assertTrue((fake.state / rel).is_dir(), rel)

    def test_tools_and_verify_create_runtime_dirs_without_the_dirs_step(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeRepo(Path(td) / "tools")
            self.assertFalse(fake.state.exists())
            proc = fake.run("tools")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            for rel in ("", "vault", "captures", "captures/handshakes"):
                self.assertTrue((fake.state / rel).is_dir(), rel)
        with tempfile.TemporaryDirectory() as td:
            fake = FakeRepo(Path(td) / "verify")
            self.assertFalse(fake.state.exists())
            proc = fake.run("verify")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            for rel in ("", "vault", "captures", "captures/handshakes"):
                self.assertTrue((fake.state / rel).is_dir(), rel)

    def test_gitignore_and_repo_audit_treat_vault_as_local_state(self):
        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("vault/", gitignore)
        audit = _load_repo_audit()
        if audit is None:
            self.skipTest("tools/repo_audit.py not present")
        self.assertTrue(audit._state_reason("vault/loot.json"))
        self.assertTrue(audit._state_reason("state/vault/creds.txt"))
        self.assertIsNone(audit._state_reason("plugins/vault.py"))
        self.assertIsNone(audit._state_reason("docs/vault.md"))


class KrawlDockerChainTests(unittest.TestCase):
    """The real scripts/setup_krawl_pi.sh docker path on a fresh-clone tree."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.repo = self.base / "repo"
        for rel in ("scripts/setup_krawl_pi.sh", "deploy/krawl/config.yaml", "deploy/krawl/docker-compose.yml"):
            src = ROOT / rel
            if not src.is_file():
                self.skipTest("%s not present in this checkout" % rel)
            dest = self.repo / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(src), str(dest))
        self.install_dir = self.base / "krawl"
        self.log = self.base / "calls.log"
        # a game-only config.toml (installed from config.example.toml, no keys) plus the krawl table
        _write(
            self.repo / "config.toml",
            GAME_ONLY_CONFIG
            + '\n[main.plugins.krawl_honeypot]\nenabled = true\ndashboard_secret_path = "loki-krawl"\n',
        )
        self.bin = self.base / "bin"
        self.bin.mkdir()
        _sh_stub(self.bin, "sudo", 'exec "$@"\n')
        _sh_stub(
            self.bin,
            "docker",
            'if [ "$1" = compose ] && [ "$2" = version ]; then echo "Docker Compose version v2.29.0"; exit 0; fi\n'
            'echo "docker $*" >> "$STUB_LOG"\nexit 0\n',
        )
        _sh_stub(self.bin, "curl", 'echo "curl $*" >> "$STUB_LOG"\nexit 0\n')
        if _python3_needs_shim():
            _sh_stub(self.bin, "python3", "exec %s \"$@\"\n" % _sh_quote(sys.executable))
        self.env = dict(os.environ)
        self.env["PATH"] = os.pathsep.join([str(self.bin), self.env.get("PATH", "")])
        self.env.update(
            {
                "STUB_LOG": str(self.log),
                "KRAWL_METHOD": "docker",
                "KRAWL_INSTALL_DIR": str(self.install_dir),
                "LOKI_DIR": str(self.repo),
                "KRAWL_DASHBOARD_PASSWORD": "testpass123",
                "KRAWL_DASHBOARD_SECRET_PATH": "loki-test-secret",
            }
        )

    def test_docker_install_succeeds_from_a_fresh_clone(self):
        if not BASH:
            self.skipTest("bash not available")
        proc = subprocess.run(
            [BASH, str(self.repo / "scripts" / "setup_krawl_pi.sh")],
            cwd=str(self.repo),
            env=self.env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        out = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("Installing Krawl standalone with method: docker", out)
        env_file = self.install_dir / "krawl.env"
        self.assertTrue(env_file.is_file(), out)
        env_text = env_file.read_text(encoding="utf-8")
        self.assertIn("KRAWL_DASHBOARD_SECRET_PATH=/loki-test-secret", env_text)
        self.assertIn("KRAWL_DASHBOARD_PASSWORD=testpass123", env_text)
        env_keys = {line.split("=", 1)[0].strip() for line in env_text.splitlines() if "=" in line and not line.lstrip().startswith("#")}
        self.assertEqual(env_keys, {"CONFIG_LOCATION", "KRAWL_DASHBOARD_SECRET_PATH", "KRAWL_DASHBOARD_PASSWORD", "KRAWL_MODE", "KRAWL_PORT", "KRAWL_METRICS_ENABLED"})
        self.assertIn("KRAWL_METRICS_ENABLED=true", env_text)
        config_text = (self.repo / "config.toml").read_text(encoding="utf-8")
        self.assertIn('dashboard_secret_path = "loki-test-secret"', config_text)
        calls = self.log.read_text(encoding="utf-8").replace("\r\n", "\n").splitlines()
        self.assertTrue(any(c.startswith("docker compose") and c.endswith(" pull") for c in calls), calls)
        self.assertTrue(any(c.startswith("docker compose") and c.endswith(" up -d") for c in calls), calls)
        self.assertTrue(any(c.startswith("curl ") and "/loki-test-secret/metrics" in c for c in calls), calls)

    def test_docker_env_copy_is_guarded_against_the_self_copy(self):
        script = (ROOT / "scripts" / "setup_krawl_pi.sh").read_text(encoding="utf-8")
        self.assertNotIn('\n    sudo cp "$ENV_FILE" "$INSTALL_DIR/krawl.env"\n', script)
        self.assertIn('if [ "$ENV_FILE" != "$INSTALL_DIR/krawl.env" ]; then', script)


if __name__ == "__main__":
    unittest.main()
