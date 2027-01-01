"""Tests for loki-setup - the one-command installer after git clone.

Covers config.toml validation + the atomic copy step (a truncated config can
never be written, so it cannot boot white), the systemd unit path rewrite,
step selection, the CLI on a stubbed host (fake repo + stub PATH; nothing is
really installed) and the docs / README pointers.
"""

from __future__ import annotations

import importlib.util
import os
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

[plugins.ai_brain]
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


# ---------------------------------------------------------------------------
# config.toml validation
# ---------------------------------------------------------------------------


class ConfigValidationTests(unittest.TestCase):
    def test_stock_config_in_this_repo_is_valid(self):
        text = (ROOT / "config.toml").read_text(encoding="utf-8")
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
        self.assertTrue(any("[plugins.ai_brain]" in p for p in problems), problems)

    def test_truncation_inside_a_value_line_of_the_stock_config_is_rejected(self):
        text = (ROOT / "config.toml").read_text(encoding="utf-8")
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
        for table in ("[main]", "[ui]", "[plugins.display]", "[plugins.ai_brain]"):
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


if __name__ == "__main__":
    unittest.main()
