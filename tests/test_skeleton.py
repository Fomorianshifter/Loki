"""Tests for tools/skeleton.py (manifest, release check, publish plan, rebuild commands) and docs/REBUILD.md.

Fake tokens and provenance samples are built by concatenation, so this file
never carries a literal pattern that tools/repo_audit.py would flag.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
SKELETON = TOOLS / "skeleton.py"
REBUILD_DOC = ROOT / "docs" / "REBUILD.md"
SETUP_PY = TOOLS / "loki_setup.py"
FENCE = chr(96) * 3

GIT = shutil.which("git")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


skeleton = _load("skeleton_under_test", SKELETON)

# Link targets that another part of the release adds next to docs/LEGAL.md.
# They resolve in the merged tree; in a partial checkout the link is allowed
# to be pending as long as the file is named in the doc.
PENDING_DOCS = {"CASELAW.md"}


def _run_cli(*args, cwd=None):
    return subprocess.run(
        [sys.executable, "-B", str(SKELETON), *args],
        cwd=str(cwd or ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _write(root, rel, text):
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


@contextlib.contextmanager
def _temp_root():
    path = tempfile.mkdtemp(prefix="loki-skeleton-test-")
    try:
        yield Path(path)
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _clean_tree(root):
    _write(root, "config.example.toml", '[main]\nname = "loki"\n')
    _write(root, "README.md", "# Loki\n\nA dragon game for the Raspberry Pi.\n")
    _write(root, "main.py", 'print("loki")\n')
    return Path(root)


def _fake_secret():
    """A GitHub-shaped token, built at runtime so this file never holds one."""
    return "ghp_" + "A1b2C3d4E5" * 4


def _fake_sk_secret():
    return "sk-" + "AbCdEfGhIjKlMnOpQrStUvWx"


def _fake_trace():
    return "gen" + "erated by" + " a helper script"


def _co_trailer():
    return "Co-" + "Authored-By: Someone <someone@example.invalid>"


def _git(root, *args):
    return subprocess.run(
        [GIT, "-C", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _group_map(manifest):
    return {group["id"]: group for group in manifest["ships"]}


# ---------------------------------------------------------------------------
# manifest
# ---------------------------------------------------------------------------


class ManifestTests(unittest.TestCase):
    def test_manifest_is_clean_on_this_repo(self):
        manifest = skeleton.build_manifest(ROOT)
        self.assertTrue(
            manifest["ok"],
            "missing=%r leaks=%r" % (manifest["missing_required"], manifest["leaks"]),
        )
        self.assertEqual(manifest["leaks"], [])
        self.assertEqual(manifest["missing_required"], [])
        self.assertEqual(manifest["unclassified"], [])
        self.assertGreater(manifest["release_set"]["files"], 500)
        self.assertEqual(manifest["version"], 1)

    def test_manifest_lists_the_game_core(self):
        groups = _group_map(skeleton.build_manifest(ROOT))
        for gid in ("game-core", "dragon", "plugins", "templates", "scripts", "tools", "docs", "tests", "payloads", "firmware", "legal", "repo-meta"):
            self.assertIn(gid, groups)
        core = set(groups["game-core"]["files"])
        for name in (
            "main.py",
            "themes.py",
            "loki_ui.py",
            "loki_tiles.py",
            "web_ui.py",
            "loki-setup",
            "loki.service",
            "config.example.toml",
            "config.local.toml.example",
            "README.md",
        ):
            self.assertIn(name, core)
        dragon = set(groups["dragon"]["files"])
        for name in ("dragon/__init__.py", "dragon/state.py", "dragon/animation.py", "plugins/loki_animation.py", "plugins/dragon_art.py"):
            self.assertIn(name, dragon)
        plugins = set(groups["plugins"]["files"])
        for name in (
            "plugins/loki_animation.py",
            "plugins/themes.py",
            "plugins/display-password.py",
            "plugins/ai_brain.py",
            "plugins/capture_engines.py",
            "plugins/companions.py",
            "plugins/companion_brain.py",
            "plugins/pet_actions.py",
            "plugins/krawl_honeypot.py",
            "plugins/memtemp.py",
            "plugins/loki_controls.py",
            "plugins/badusb.py",
        ):
            self.assertIn(name, plugins)
        self.assertIn("templates/index.html", groups["templates"]["files"])
        self.assertIn("scripts/loki-recover.sh", groups["scripts"]["files"])
        tools = set(groups["tools"]["files"])
        for name in (
            "tools/loki_setup.py",
            "tools/install_capture_engines.sh",
            "tools/provision_engines.sh",
            "tools/preflight.py",
            "tools/selfcheck.py",
            "tools/engine_ids.py",
            "tools/repo_audit.py",
            "tools/skeleton.py",
        ):
            self.assertIn(name, tools)
        docs = set(groups["docs"]["files"])
        for name in ("docs/SETUP.md", "docs/REBUILD.md", "docs/RELEASE.md", "docs/LEGAL.md", "docs/screenshots/README.md"):
            self.assertIn(name, docs)
        tests = set(groups["tests"]["files"])
        self.assertIn("tests/test_skeleton.py", tests)
        self.assertIn("tests/test_repo_audit.py", tests)
        payloads = groups["payloads"]["files"]
        self.assertGreaterEqual(sum(1 for rel in payloads if rel.endswith(".duck")), 392)
        legal = set(groups["legal"]["files"])
        for name in ("LICENSE", "NOTICE.md", "SECURITY.md", "docs/LEGAL.md"):
            self.assertIn(name, legal)
        firmware = set(groups["firmware"]["files"])
        for name in ("Makefile", "main.c", "core/loki"):
            self.assertIn(name, firmware)

    def test_manifest_lists_what_never_ships(self):
        manifest = skeleton.build_manifest(ROOT)
        entries = {entry["id"]: entry for entry in manifest["never_ships"]}
        self.assertEqual(
            list(entries),
            ["local-config", "keys", "captures", "state", "replay", "engine-binaries", "logs-db"],
        )
        for entry in entries.values():
            self.assertTrue(entry["why"], entry["id"])
            self.assertTrue(entry["patterns"], entry["id"])
            self.assertEqual(entry["found_in_release"], [], entry["id"])
        local = " ".join(entries["local-config"]["patterns"])
        self.assertIn("config.toml", local)
        self.assertIn("config.local.toml", " ".join(entries["keys"]["patterns"]))
        captures = " ".join(entries["captures"]["patterns"])
        self.assertIn("handshakes/**", captures)
        self.assertIn("*.pcap", captures)
        self.assertIn("a2c_state.json", entries["state"]["patterns"])
        self.assertIn("experience_replay.jsonl", " ".join(entries["replay"]["patterns"]))
        engines = " ".join(entries["engine-binaries"]["patterns"])
        self.assertIn("mimikatz/**", engines)
        self.assertIn("h4x-tools/**", engines)
        self.assertIn("*.exe", engines)
        self.assertIn("*.db", entries["logs-db"]["patterns"])

    def test_manifest_detects_leaks_in_a_temp_tree(self):
        with _temp_root() as tmp:
            _clean_tree(tmp)
            clean = skeleton.build_manifest(tmp)
            self.assertEqual(clean["leaks"], [])
            self.assertFalse(clean["ok"])  # a 3-file fixture misses required files
            self.assertTrue(clean["missing_required"])

            leaks = {
                "config.toml": "local-config",
                "config.local.toml": "keys",
                "captures/cafe.pcap": "captures",
                "companion_brain.json": "state",
                "experience_replay.jsonl": "replay",
                "tools/mimikatz.exe": "engine-binaries",
                "h4x-tools/h4xtools.py": "engine-binaries",
                "deploy/krawl/data/krawl.db": "logs-db",
            }
            for rel in leaks:
                _write(tmp, rel, "x\n")
            dirty = skeleton.build_manifest(tmp)
            self.assertEqual(set(dirty["leaks"]), set(leaks))
            self.assertEqual(dirty["unclassified"], [])
            found = {entry["id"]: entry["found_in_release"] for entry in dirty["never_ships"]}
            self.assertIn("config.toml", found["local-config"])
            self.assertIn("captures/cafe.pcap", found["captures"])
            self.assertIn("experience_replay.jsonl", found["replay"])

    def test_manifest_cli_json_and_text(self):
        proc = _run_cli("manifest", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["leaks"], [])
        self.assertIn("game-core", _group_map(data))

        text = _run_cli("manifest")
        self.assertEqual(text.returncode, 0, text.stderr)
        for needle in ("SHIPS", "NEVER SHIPS", "RESULT: CLEAN", "config.toml", "experience_replay.jsonl", "mimikatz"):
            self.assertIn(needle, text.stdout)

    def test_never_match_rules(self):
        cases = {
            "config.toml": ["local-config"],
            "config.example.toml": [],
            "config.local.toml.example": [],
            "deploy/krawl/krawl.env.example": [],
            ".env.example": [],
            "config.local.toml": ["keys"],
            "deploy/krawl/krawl.env": ["keys"],
            "certs/server.pem": ["keys"],
            "handshakes/x.pcap": ["captures"],
            "captures/run/hs.cap": ["captures"],
            "captures/x.22000": ["captures"],
            "some/where/hashcat.potfile": ["captures"],
            "a2c_state.json": ["state"],
            "anywhere/pet_state.json": ["state"],
            "companion_brain.json": ["state"],
            "companion_brain.json.best.json": ["state"],
            "experience_replay.jsonl": ["replay"],
            "nested/other.jsonl": ["replay"],
            "mimikatz/x64/mimikatz.exe": ["engine-binaries"],
            "flipper/loki_companion/dist/loki_companion.fap": ["engine-binaries"],
            "__pycache__/mod.pyc": ["engine-binaries"],
            ".venv/bin/python": ["engine-binaries"],
            "deploy/krawl/data/krawl.db": ["logs-db"],
            "logs/loki.log": ["logs-db"],
            "core/loki": [],
            "docs/screenshots/pages/scene.png": [],
            "payloads/badusb/demo-win-typing-test.duck": [],
            "tools/skeleton.py": [],
            "docs/REBUILD.md": [],
        }
        for rel, expected in cases.items():
            self.assertEqual(skeleton.never_match(rel), expected, rel)

    def test_match_path_segment_rules(self):
        self.assertTrue(skeleton.match_path("plugins/flipper.py", "plugins/*.py"))
        self.assertFalse(skeleton.match_path("docs/SETUP.md", "*.md"))
        self.assertTrue(skeleton.match_path("README.md", "*.md"))
        self.assertTrue(skeleton.match_path("docs/CASELAW.md", "docs/**"))
        self.assertTrue(skeleton.match_path("docs/screenshots/pages/scene.png", "docs/**"))
        self.assertTrue(skeleton.match_path("dragon/state.py", "dragon/**"))
        self.assertTrue(skeleton.match_path("deploy/krawl/config.yaml", "deploy/krawl/**"))
        self.assertTrue(skeleton.match_path("flipper/loki_companion/application.fam", "flipper/**"))

    def test_real_release_set_has_no_never_ship_file(self):
        rels, _meta = skeleton._release_files(ROOT)
        leaks = {rel: skeleton.never_match(rel) for rel in rels if skeleton.never_match(rel)}
        self.assertEqual(leaks, {})


# ---------------------------------------------------------------------------
# check (release gate)
# ---------------------------------------------------------------------------


class CheckTests(unittest.TestCase):
    def test_check_passes_on_this_repo(self):
        report = skeleton.run_check(ROOT)
        self.assertTrue(report["ok"], "%r %r" % (report["blockers"], report["findings"]))
        self.assertEqual(report["counts"]["secret"], 0)
        self.assertEqual(report["counts"]["state"], 0)
        self.assertEqual(report["counts"]["config"], 0)
        self.assertEqual(report["counts"]["ai_traces"], 0)
        self.assertFalse(report["config_toml_in_release"])
        self.assertTrue(report["config_example_present"])
        self.assertEqual(report["audit"], "tools/repo_audit.py")
        self.assertEqual(report["blockers"], [])
        self.assertGreater(report["files"], 500)

    def test_threading_words_stay_allowed_and_plain_worker_refs_still_flag(self):
        ra = skeleton.load_repo_audit()
        for line in (
            "# a Tk call from a worker thread (the boot splash thread)",
            "| Worker tick | ~100 ms |",
            "// Start the worker before installing the callbacks",
            "// USB CDC transport and worker for the Loki Companion FAP.",
            "// worker-thread draw must be dropped",
        ):
            self.assertEqual(ra._scan_ai_traces_in_text("notes.md", line), [], line)
        for line in ("the wor" + "ker finished the job", "wor" + "ker completed step 3"):
            hits = [h for h in ra._scan_ai_traces_in_text("notes.md", line) if h["rule"] == "orchestration-runner-ref"]
            self.assertTrue(hits, line)

    def test_check_cli_json_and_quiet(self):
        proc = _run_cli("check", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertTrue(report["ok"])
        self.assertFalse(report["config_toml_in_release"])
        quiet = _run_cli("check", "-q")
        self.assertEqual(quiet.returncode, 0, quiet.stderr)
        lines = [line for line in quiet.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        self.assertIn("skeleton check: PASS", lines[0])
        self.assertIn("config.toml absent", lines[0])
        text = _run_cli("check")
        self.assertEqual(text.returncode, 0, text.stderr)
        self.assertIn("RESULT: PASS", text.stdout)

    def test_check_passes_on_a_clean_temp_tree_then_fails_on_config_toml(self):
        with _temp_root() as tmp:
            _clean_tree(tmp)
            clean = skeleton.run_check(tmp)
            self.assertTrue(clean["ok"], clean["blockers"] + clean["findings"])
            self.assertFalse(clean["config_toml_in_release"])
            self.assertFalse(clean["config_toml_on_disk"])

            _write(tmp, "config.toml", '[main]\nname = "loki"\n')
            report = skeleton.run_check(tmp)
            self.assertFalse(report["ok"])
            self.assertTrue(report["config_toml_in_release"])
            self.assertTrue(report["config_toml_on_disk"])
            self.assertTrue(any("config.toml" in item for item in report["blockers"]))

            proc = _run_cli("check", "--root", str(tmp))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("FAIL", proc.stdout)
            self.assertIn("config.toml", proc.stdout)
            quiet = _run_cli("check", "--root", str(tmp), "-q")
            self.assertEqual(quiet.returncode, 1)
            self.assertIn("skeleton check: FAIL", quiet.stdout)

    def test_check_fails_on_fake_pcap_and_state(self):
        with _temp_root() as tmp:
            _clean_tree(tmp)
            _write(tmp, "captures/cafe.pcap", "not a real capture\n")
            report = skeleton.run_check(tmp)
            self.assertFalse(report["ok"])
            self.assertGreaterEqual(report["counts"]["state"], 1)
            paths = {item["path"] for item in report["findings"] if item["kind"] == "state"}
            self.assertIn("captures/cafe.pcap", paths)
            proc = _run_cli("check", "--root", str(tmp), "--json")
            self.assertEqual(proc.returncode, 1)
            self.assertFalse(json.loads(proc.stdout)["ok"])

        with _temp_root() as tmp:
            _clean_tree(tmp)
            _write(tmp, "a2c_state.json", '{"steps": 1}\n')
            report = skeleton.run_check(tmp)
            self.assertFalse(report["ok"])
            self.assertGreaterEqual(report["counts"]["state"], 1)

    def test_check_fails_on_a_fake_secret(self):
        with _temp_root() as tmp:
            _clean_tree(tmp)
            token = _fake_secret()
            _write(tmp, "notes.txt", "token = %s\n" % token)
            report = skeleton.run_check(tmp)
            self.assertFalse(report["ok"])
            self.assertGreaterEqual(report["counts"]["secret"], 1)
            secret_findings = [item for item in report["findings"] if item["kind"] == "secret"]
            self.assertTrue(any(item["path"] == "notes.txt" for item in secret_findings))
            for item in secret_findings:
                self.assertNotIn(token, item["detail"])  # masked, never echoed
            proc = _run_cli("check", "--root", str(tmp), "-q")
            self.assertEqual(proc.returncode, 1)
            self.assertIn("secret", proc.stdout)

    def test_check_fails_on_a_provenance_marker(self):
        with _temp_root() as tmp:
            _clean_tree(tmp)
            _write(tmp, "notes.txt", "This file was %s.\n" % _fake_trace())
            report = skeleton.run_check(tmp)
            self.assertFalse(report["ok"])
            self.assertGreaterEqual(report["counts"]["ai_traces"], 1)
            self.assertTrue(any(item["kind"] == "ai_traces" for item in report["findings"]))

    def test_check_fails_on_broken_config_example(self):
        with _temp_root() as tmp:
            _clean_tree(tmp)
            _write(tmp, "config.example.toml", "[main\nname = \n")
            report = skeleton.run_check(tmp)
            self.assertFalse(report["ok"])
            self.assertGreaterEqual(report["counts"]["config"], 1)

    def test_check_fails_when_no_config_template_ships(self):
        with _temp_root() as tmp:
            _write(tmp, "README.md", "# Loki\n")
            report = skeleton.run_check(tmp)
            self.assertFalse(report["ok"])
            self.assertGreaterEqual(report["counts"]["config"], 1)
            self.assertFalse(report["config_example_present"])

    @unittest.skipUnless(GIT, "git is required for a git-checkout fixture")
    def test_check_ignores_a_gitignored_local_config_until_it_is_tracked(self):
        with _temp_root() as tmp:
            _git(tmp, "init", "-q")
            _git(tmp, "config", "user.email", "tester@example.invalid")
            _git(tmp, "config", "user.name", "Tester")
            _write(tmp, ".gitignore", "config.toml\n")
            _write(tmp, "config.example.toml", '[main]\nname = "loki"\n')
            _write(tmp, "config.toml", '[main]\nname = "loki"\n\n[plugins.wpa_sec]\napi_key = ""\n')
            report = skeleton.run_check(tmp)
            self.assertTrue(report["ok"], report["blockers"] + report["findings"])
            self.assertFalse(report["config_toml_in_release"])
            self.assertTrue(report["config_toml_on_disk"])
            self.assertTrue(report["git"])

            _git(tmp, "add", "-f", "config.toml")
            tracked = skeleton.run_check(tmp)
            self.assertFalse(tracked["ok"])
            self.assertTrue(tracked["config_toml_in_release"])

    def test_check_usage_errors_and_help(self):
        self.assertEqual(_run_cli("--help").returncode, 0)
        self.assertEqual(_run_cli().returncode, 2)
        with _temp_root() as tmp:
            missing = Path(tmp) / "does-not-exist"
            proc = _run_cli("check", "--root", str(missing))
            self.assertEqual(proc.returncode, 2)
            self.assertIn("not a directory", proc.stderr)

    def test_check_is_read_only(self):
        with _temp_root() as tmp:
            _clean_tree(tmp)
            before = {str(p.relative_to(tmp)): p.read_bytes() for p in tmp.rglob("*") if p.is_file()}
            skeleton.run_check(tmp)
            after = {str(p.relative_to(tmp)): p.read_bytes() for p in tmp.rglob("*") if p.is_file()}
            self.assertEqual(before, after)

        rels_before, _meta = skeleton._release_files(ROOT)
        tools_before = sorted(p.name for p in TOOLS.iterdir())
        for argv in (["manifest"], ["check", "-q"], ["plan"], ["commands"], ["commands", "--raw"]):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = skeleton.main(argv)
            self.assertEqual(code, 0, argv)
        rels_after, _meta2 = skeleton._release_files(ROOT)
        tools_after = sorted(p.name for p in TOOLS.iterdir())
        self.assertEqual(rels_before, rels_after)
        self.assertEqual(tools_before, tools_after)


# ---------------------------------------------------------------------------
# commands (rebuild chain) against the real tools/loki_setup.py
# ---------------------------------------------------------------------------

VALUE_FLAGS = {"--skip", "--config", "--config-source", "--venv-dir", "--unit-dir", "--bin-dir", "--repo"}


def _real_help():
    return subprocess.run(
        [sys.executable, "-B", str(SETUP_PY), "--help"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _real_steps():
    steps = set(skeleton.probe_loki_setup(ROOT).get("steps") or [])
    proc = subprocess.run(
        [sys.executable, "-B", str(SETUP_PY), "--list"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    steps |= set(re.findall(r"^\s{2}([a-z][a-z0-9_-]*)\s{2,}", proc.stdout, re.M))
    match = re.search(r"Steps:\s*(.+)", _real_help().stdout)
    if match:
        steps |= {part.strip() for part in match.group(1).split(",") if part.strip()}
    return steps


def _setup_invocations(data):
    out = []
    for step in data["steps"]:
        for line in step["command"].split("\n"):
            line = line.strip()
            if line.startswith("./loki-setup"):
                out.append((step["id"], line))
    return out


class CommandTests(unittest.TestCase):
    def test_probe_matches_the_real_loki_setup(self):
        caps = skeleton.probe_loki_setup(ROOT)
        self.assertTrue(caps["found"])
        self.assertIn(caps["source"], ("module", "help"))
        help_proc = _real_help()
        self.assertEqual(help_proc.returncode, 0, help_proc.stderr)
        help_flags = set(re.findall(r"--[a-z][a-z0-9-]*", help_proc.stdout))
        for flag in ("--skip", "--with-krawl", "--config-source", "--no-msf", "--dry-run", "--list"):
            self.assertIn(flag, help_flags)
            self.assertIn(flag, caps["flags"])
        self.assertEqual(caps["game_only"], "--game-only" in help_flags)
        steps = _real_steps()
        for step_id in ("dirs", "base", "venv", "config", "engines", "badusb", "krawl", "service", "verify"):
            self.assertIn(step_id, steps)
            self.assertIn(step_id, caps["steps"])
        self.assertIsInstance(caps["tools_command"], bool)

    def test_commands_chain_order_and_content(self):
        data = skeleton.build_commands(ROOT)
        self.assertEqual(
            [step["id"] for step in data["steps"]],
            ["clone", "game-only", "tools", "badusb", "krawl", "config-copy", "keys", "restart", "preflight", "selfcheck"],
        )
        self.assertEqual([step["n"] for step in data["steps"]], list(range(1, 11)))
        by_id = {step["id"]: step for step in data["steps"]}
        self.assertIn("git clone", by_id["clone"]["command"])
        self.assertIn("https://github.com/Fomorianshifter/Loki.git", by_id["clone"]["command"])
        self.assertIn("/opt/loki", by_id["clone"]["command"])
        self.assertEqual(by_id["badusb"]["command"], "./loki-setup badusb")
        self.assertEqual(by_id["krawl"]["command"], "./loki-setup krawl")
        self.assertIn("cp -n config.example.toml config.toml", by_id["config-copy"]["command"])
        self.assertIn("config.local.toml", by_id["keys"]["command"])
        self.assertIn("$EDITOR config.local.toml", by_id["keys"]["command"])
        self.assertEqual(by_id["restart"]["command"], "sudo systemctl restart loki.service")
        self.assertEqual(by_id["preflight"]["command"], "python3 tools/preflight.py")
        self.assertEqual(by_id["selfcheck"]["command"], "python3 tools/selfcheck.py -q")
        for step in data["steps"]:
            self.assertTrue(step["title"])
            self.assertIsInstance(step["fallback"], bool)

    def test_commands_use_only_flags_and_steps_the_real_tool_accepts(self):
        caps = skeleton.probe_loki_setup(ROOT)
        data = skeleton.build_commands(ROOT)
        help_proc = _real_help()
        help_flags = set(re.findall(r"--[a-z][a-z0-9-]*", help_proc.stdout))
        steps = _real_steps()
        setup_mod = skeleton._import_by_path(SETUP_PY, "loki_setup_for_command_test")
        parser = setup_mod.build_parser()
        invocations = _setup_invocations(data)
        self.assertGreaterEqual(len(invocations), 4)
        for step_id, line in invocations:
            tokens = shlex.split(line)
            self.assertEqual(tokens[0], "./loki-setup", step_id)
            args = tokens[1:]
            positionals = []
            index = 0
            while index < len(args):
                token = args[index]
                if token.startswith("--"):
                    flag = token.split("=", 1)[0]
                    self.assertIn(flag, help_flags, "%s uses unknown flag %s" % (step_id, flag))
                    if "=" not in token and flag in VALUE_FLAGS:
                        index += 2
                        continue
                    index += 1
                    continue
                positionals.append(token)
                index += 1
            for token in positionals:
                allowed = set(steps)
                if caps["tools_command"]:
                    allowed.add("tools")
                self.assertIn(token, allowed, "%s names unknown step %r" % (step_id, token))
            with contextlib.redirect_stderr(io.StringIO()):
                try:
                    parser.parse_args(args)
                except SystemExit as exc:  # pragma: no cover - failure message only
                    self.fail("%s: argparse rejected %r (%s)" % (step_id, args, exc))

    def test_fallback_forms_follow_the_probe(self):
        caps = skeleton.probe_loki_setup(ROOT)
        data = skeleton.build_commands(ROOT)
        by_id = {step["id"]: step for step in data["steps"]}
        game = by_id["game-only"]
        tools = by_id["tools"]
        if caps["game_only"]:
            self.assertEqual(game["command"], "./loki-setup --game-only")
            self.assertFalse(game["fallback"])
        else:
            self.assertTrue(game["fallback"])
            self.assertIn("--skip base,engines,badusb", game["command"])
            self.assertIn("--config-source config.example.toml", game["command"])
            self.assertIn("--game-only", game["note"])
            self.assertEqual(game["alternative"], "./loki-setup --game-only")
        if caps["tools_command"]:
            self.assertEqual(tools["command"], "./loki-setup tools")
            self.assertFalse(tools["fallback"])
        else:
            self.assertTrue(tools["fallback"])
            self.assertEqual(tools["command"], "./loki-setup engines verify")
            self.assertIn("tools", tools["note"])
            self.assertEqual(tools["alternative"], "./loki-setup tools")
        notes = " ".join(data["notes"])
        if not caps["game_only"]:
            self.assertIn("--game-only", notes)
        if caps["found"]:
            self.assertIn("probed against the real tools/loki_setup.py", notes)

    def test_injected_capabilities_switch_the_forms(self):
        modern = {"found": True, "source": "injected", "game_only": True, "tools_command": True, "steps": ["dirs", "venv", "config", "service", "verify"]}
        data = skeleton.build_commands(ROOT, caps=modern)
        by_id = {step["id"]: step for step in data["steps"]}
        self.assertEqual(by_id["game-only"]["command"], "./loki-setup --game-only")
        self.assertFalse(by_id["game-only"]["fallback"])
        self.assertEqual(by_id["tools"]["command"], "./loki-setup tools")
        self.assertFalse(by_id["tools"]["fallback"])
        self.assertIn("used as written", " ".join(data["notes"]))

        legacy = {"found": True, "source": "injected", "game_only": False, "tools_command": False, "steps": []}
        data2 = skeleton.build_commands(ROOT, caps=legacy)
        by_id2 = {step["id"]: step for step in data2["steps"]}
        self.assertTrue(by_id2["game-only"]["fallback"])
        self.assertTrue(by_id2["tools"]["fallback"])
        self.assertIn("--skip base,engines,badusb", by_id2["game-only"]["command"])
        self.assertEqual(by_id2["tools"]["command"], "./loki-setup engines verify")

    def test_commands_without_loki_setup_fall_back_and_say_so(self):
        with _temp_root() as tmp:
            _write(tmp, "README.md", "# Loki\n")
            caps = skeleton.probe_loki_setup(tmp)
            self.assertFalse(caps["found"])
            self.assertEqual(caps["source"], "absent")
            data = skeleton.build_commands(tmp)
            self.assertEqual(len(data["steps"]), 10)
            by_id = {step["id"]: step for step in data["steps"]}
            self.assertTrue(by_id["game-only"]["fallback"])
            self.assertIn("--skip base,engines,badusb", by_id["game-only"]["command"])
            self.assertTrue(by_id["tools"]["fallback"])
            self.assertIn("not found", " ".join(data["notes"]))
            # config.local.toml.example is absent in this fixture: the keys step edits the file directly
            self.assertEqual(by_id["keys"]["command"], "$EDITOR config.local.toml")

    def test_commands_cli_json_raw_and_repo_url(self):
        proc = _run_cli("commands", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(len(data["steps"]), 10)
        self.assertEqual(data["loki_setup"]["source"], skeleton.probe_loki_setup(ROOT)["source"])

        raw = _run_cli("commands", "--raw")
        self.assertEqual(raw.returncode, 0, raw.stderr)
        lines = [line for line in raw.stdout.splitlines() if line.strip()]
        self.assertGreaterEqual(len(lines), 10)
        prefixes = ("sudo git clone", "./loki-setup", "cp -n", "$EDITOR", "sudo systemctl", "python3 tools/")
        for line in lines:
            self.assertTrue(line.startswith(prefixes), line)
            self.assertNotIn("#", line)
        text = _run_cli("commands")
        self.assertEqual(text.returncode, 0, text.stderr)
        self.assertIn("Loki rebuild commands", text.stdout)

        custom = _run_cli("commands", "--json", "--repo-url", "https://github.com/example/Loki.git")
        self.assertEqual(custom.returncode, 0, custom.stderr)
        clone = json.loads(custom.stdout)["steps"][0]["command"]
        self.assertIn("https://github.com/example/Loki.git", clone)


# ---------------------------------------------------------------------------
# plan (single orphan commit, tag, bundle, push)
# ---------------------------------------------------------------------------


class PlanTests(unittest.TestCase):
    def test_plan_steps_and_commands(self):
        plan = skeleton.build_plan(ROOT)
        self.assertEqual(
            [step["id"] for step in plan["steps"]],
            ["gate", "status", "orphan", "stage", "commit", "tag", "bundle", "push", "local-main"],
        )
        self.assertEqual([step["n"] for step in plan["steps"]], list(range(0, 9)))
        by_id = {step["id"]: step["command"] for step in plan["steps"]}
        self.assertEqual(by_id["gate"], "python3 tools/skeleton.py check")
        self.assertIn("git checkout --orphan public-release", by_id["orphan"])
        self.assertIn("git add -A", by_id["stage"])
        self.assertIn('git commit -m "Loki 1.0.0 - public skeleton + rebuild commands"', by_id["commit"])
        self.assertIn("git tag -f -a v1.0.0", by_id["tag"])
        self.assertIn('-m "Loki 1.0.0"', by_id["tag"])
        self.assertIn('git bundle create "../Loki-backup-$(date +%Y%m%d).bundle" --all', by_id["bundle"])
        self.assertIn('git bundle verify "../Loki-backup-$(date +%Y%m%d).bundle"', by_id["bundle"])
        self.assertIn("git push --force-with-lease upstream public-release:main", by_id["push"])
        self.assertIn("git push --force upstream refs/tags/v1.0.0", by_id["push"])
        self.assertIn("git branch -f main public-release", by_id["local-main"])
        self.assertEqual(plan["trailers"], [])
        self.assertEqual(plan["branch"], "public-release")
        self.assertEqual(plan["tag"], "v1.0.0")
        self.assertTrue(plan["bundle"].startswith("../"))
        self.assertIn("Loki-backup-", plan["bundle"])

    def test_plan_default_remote_url_comes_from_git_when_available(self):
        plan = skeleton.build_plan(ROOT)
        if GIT:
            proc = _git(ROOT, "remote", "get-url", "upstream")
            expected = proc.stdout.strip() if proc.returncode == 0 else None
        else:
            expected = None
        self.assertEqual(plan["remote_url"], expected or None)

    def test_plan_custom_names(self):
        plan = skeleton.build_plan(
            ROOT,
            branch="skeleton",
            tag="v2.3.4",
            message="Plain message",
            remote="origin",
            bundle="../backup.bundle",
        )
        by_id = {step["id"]: step["command"] for step in plan["steps"]}
        self.assertEqual(plan["tag_message"], "Loki 2.3.4")
        self.assertIn("git checkout --orphan skeleton", by_id["orphan"])
        self.assertIn('git commit -m "Plain message"', by_id["commit"])
        self.assertIn("git tag -f -a v2.3.4", by_id["tag"])
        self.assertIn('git bundle create "../backup.bundle" --all', by_id["bundle"])
        self.assertIn("git push --force-with-lease origin skeleton:main", by_id["push"])
        self.assertIn("git push --force origin refs/tags/v2.3.4", by_id["push"])

    def test_plan_rejects_trailer_lines(self):
        for message in (
            "Loki release\n\n" + _co_trailer(),
            "Loki release\n\nSigned-off-by: Someone <someone@example.invalid>",
            "Loki release\n\nGenerated" + "-by: a tool",
        ):
            with self.assertRaises(skeleton.SkeletonError):
                skeleton.build_plan(ROOT, message=message)
        with self.assertRaises(skeleton.SkeletonError):
            skeleton.build_plan(ROOT, tag_message="Loki\n\n" + _co_trailer())
        proc = _run_cli("plan", "--message", "Loki\n\n" + _co_trailer())
        self.assertEqual(proc.returncode, 2)
        self.assertIn("trailer", proc.stderr)

    def test_plan_rejects_secrets_in_the_message(self):
        message = "Loki " + _fake_sk_secret()
        with self.assertRaises(skeleton.SkeletonError):
            skeleton.build_plan(ROOT, message=message)
        proc = _run_cli("plan", "--message", message)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("secret", proc.stderr)

    def test_plan_rejects_empty_names(self):
        with self.assertRaises(skeleton.SkeletonError):
            skeleton.build_plan(ROOT, message="   ")
        with self.assertRaises(skeleton.SkeletonError):
            skeleton.build_plan(ROOT, branch="")
        with self.assertRaises(skeleton.SkeletonError):
            skeleton.build_plan(ROOT, tag="")

    def test_message_helpers(self):
        self.assertEqual(skeleton.message_trailers("Loki 1.0.0 - plain message"), [])
        self.assertIn("co-author trailer", skeleton.message_trailers("Loki\n\n" + _co_trailer()))
        self.assertIn("sign-off trailer", skeleton.message_trailers("Loki\nSigned-off-by: X <x@example.invalid>"))
        self.assertTrue(skeleton.message_secret_hits(_fake_secret()))
        self.assertEqual(skeleton.message_secret_hits("Loki 1.0.0 - plain message"), [])

    def test_plan_cli_json_and_text(self):
        proc = _run_cli("plan", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(len(data["steps"]), 9)
        self.assertEqual(data["trailers"], [])
        text = _run_cli("plan")
        self.assertEqual(text.returncode, 0, text.stderr)
        for needle in ("git checkout --orphan public-release", "git bundle create", "git push --force-with-lease upstream public-release:main", "# 0."):
            self.assertIn(needle, text.stdout)
        self.assertNotIn(("co-" + "authored-by").lower(), text.stdout.lower())
        self.assertNotIn(_co_trailer().lower(), text.stdout.lower())

    def test_cli_outputs_carry_no_provenance_markers(self):
        ra = skeleton.load_repo_audit()
        outputs = {}
        for argv in (["plan"], ["commands"], ["commands", "--raw"], ["manifest"], ["check"]):
            proc = _run_cli(*argv)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            # the checkout path printed on the header line is local data, not authored text
            outputs[" ".join(argv)] = proc.stdout.replace(str(ROOT), "<checkout>")
        for name, text in outputs.items():
            hits = ra._scan_ai_traces_in_text(name, text)
            self.assertEqual(hits, [], "%s: %r" % (name, hits))


# ---------------------------------------------------------------------------
# docs/REBUILD.md
# ---------------------------------------------------------------------------

_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")


class RebuildDocTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = REBUILD_DOC.read_text(encoding="utf-8")

    def test_rebuild_doc_has_the_sections(self):
        for heading in (
            "## 1. What the public repo contains",
            "## 2. The 5-minute path",
            "## 3. The full rebuild path",
            "## 4. Where keys go",
            "## 5. How to update",
            "## 6. How to reset",
            "## 7. Publishing the skeleton",
            "## 8. Troubleshooting",
            "## 9. Legal",
        ):
            self.assertIn(heading, self.text)
        self.assertIn("5-minute", self.text.lower())

    def test_rebuild_doc_has_the_full_chain(self):
        needles = [
            "git clone",
            "./loki-setup --game-only",
            "./loki-setup tools",
            "./loki-setup badusb",
            "./loki-setup krawl",
            "cp -n config.example.toml config.toml",
            "cp -n config.local.toml.example config.local.toml",
            "$EDITOR config.local.toml",
            "sudo systemctl restart loki.service",
            "python3 tools/preflight.py",
            "python3 tools/selfcheck.py -q",
            "LOKI_WPA_SEC_API_KEY",
            "WIGLE_API_NAME",
            "WIGLE_API_TOKEN",
            "config.local.toml",
            "tools/skeleton.py check",
            "tools/skeleton.py manifest",
            "tools/skeleton.py plan",
            "tools/skeleton.py commands",
            "--skip base,engines,badusb",
        ]
        for needle in needles:
            self.assertIn(needle, self.text, needle)

    def test_rebuild_doc_has_the_api_entry_list(self):
        lines = self.text.splitlines()
        start = next(i for i, line in enumerate(lines) if line.startswith("| # | Entry"))
        rows = []
        for line in lines[start + 2:]:
            if not line.strip().startswith("|"):
                break
            rows.append(line)
        self.assertGreaterEqual(len(rows), 13)
        for row in rows:
            cells = [cell.strip() for cell in row.strip().strip("|").split("|")]
            self.assertEqual(len(cells), 5, row)
            self.assertTrue(all(cells), row)
        for needle in (
            "[plugins.capture_engines.engines.wpa_sec]",
            "[plugins.capture_engines.engines.onlinehashcrack]",
            "[plugins.capture_engines.engines.wigle]",
            "[ui.web]",
            "[main.auth]",
            "[main.plugins.krawl_honeypot]",
            "KRAWL_DASHBOARD_PASSWORD",
            "KRAWL_DASHBOARD_SECRET_PATH",
            "KRAWL_MAP_API_KEY",
            "KRAWL_VPNDETECTION_API_KEY",
            "LOKI_WPA_SEC_API_KEY",
            "LOKI_OHC_EMAIL",
            "WIGLE_API_NAME",
            "WIGLE_API_TOKEN",
            "config.local.toml.example",
        ):
            self.assertIn(needle, self.text, needle)

    def test_rebuild_doc_api_entries_match_real_config_keys(self):
        example = (ROOT / "config.example.toml").read_text(encoding="utf-8")
        local = (ROOT / "config.local.toml.example").read_text(encoding="utf-8")
        lines = self.text.splitlines()
        start = next(i for i, line in enumerate(lines) if line.startswith("| # | Entry"))
        rows = []
        for line in lines[start + 2:]:
            if not line.strip().startswith("|"):
                break
            rows.append(line)
        tables = set()
        for row in rows:
            tables.update(re.findall(r"\[([A-Za-z0-9_.-]+)\]", row))
        # the config.local.toml blocks named in the list must be real tables
        for table in ("plugins.capture_engines.engines.wpa_sec", "plugins.capture_engines.engines.onlinehashcrack",
                      "plugins.capture_engines.engines.wigle", "ui.web", "main.auth",
                      "main.plugins.krawl_honeypot"):
            self.assertIn("[" + table + "]", example, table)
            self.assertIn(table, tables)
        # the optional notification blocks are commented in the local template
        for table in ("main.plugins.discord", "main.plugins.telegram", "main.plugins.ntfy",
                      "main.plugins.mastodon", "main.plugins.slack"):
            self.assertIn("[" + table + "]", local, table)
            self.assertIn("[" + table + "]", example, table)
        # env alternatives exist in the code that reads them
        engines = (ROOT / "plugins" / "capture_engines.py").read_text(encoding="utf-8")
        for env in ("LOKI_WPA_SEC_API_KEY", "LOKI_OHC_EMAIL", "WIGLE_API_NAME", "WIGLE_API_TOKEN"):
            self.assertIn(env, engines, env)
        krawl_cfg = (ROOT / "deploy" / "krawl" / "config.yaml").read_text(encoding="utf-8")
        krawl_env = (ROOT / "deploy" / "krawl" / "krawl.env.example").read_text(encoding="utf-8")
        self.assertIn("KRAWL_DASHBOARD_PASSWORD", krawl_env)
        self.assertIn("KRAWL_DASHBOARD_SECRET_PATH", krawl_env)
        for env in ("KRAWL_MAP_API_KEY", "KRAWL_VPNDETECTION_API_KEY"):
            self.assertIn(env, krawl_cfg, env)
        # and the files the list points at exist in the repo
        for rel in ("config.example.toml", "config.local.toml.example", "deploy/krawl/krawl.env.example",
                    "deploy/krawl/config.yaml", "docs/KRAWL.md"):
            self.assertTrue((ROOT / rel).is_file(), rel)

    def test_rebuild_doc_legal_targets_exist(self):
        for name in ("LICENSE", "NOTICE.md", "docs/LEGAL.md", "docs/CASELAW.md", "SECURITY.md"):
            self.assertTrue((ROOT / name).is_file(), name)

    def test_rebuild_doc_links_resolve(self):
        targets = _LINK_RE.findall(self.text)
        self.assertGreaterEqual(len(targets), 10)
        doc_dir = REBUILD_DOC.parent
        for target in targets:
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            path_part = target.split("#", 1)[0]
            if not path_part:
                continue
            resolved = (doc_dir / path_part).resolve()
            self.assertTrue(
                str(resolved).startswith(str(ROOT)),
                "link leaves the repo: %s" % target,
            )
            if resolved.exists():
                continue
            if Path(path_part).name in PENDING_DOCS:
                # delivered next to docs/LEGAL.md by the legal docs; it must still be named
                self.assertIn(Path(path_part).name, self.text)
                continue
            self.fail("broken link in docs/REBUILD.md: %s" % target)

    def test_rebuild_doc_legal_note_names_the_four_files(self):
        for name in ("LICENSE", "NOTICE.md", "LEGAL.md", "CASELAW.md"):
            self.assertIn(name, self.text)
        for link in ("](../LICENSE)", "](../NOTICE.md)", "](LEGAL.md)", "](CASELAW.md)"):
            self.assertIn(link, self.text)

    def test_rebuild_doc_code_fences_are_balanced(self):
        fences = [line for line in self.text.splitlines() if line.strip().startswith(FENCE)]
        self.assertGreaterEqual(len(fences), 10)
        self.assertEqual(len(fences) % 2, 0)
        opens = [line.strip() for line in fences[::2]]
        self.assertTrue(all(line == FENCE + "bash" for line in opens))

    def test_rebuild_doc_troubleshooting_table(self):
        lines = self.text.splitlines()
        start = next(i for i, line in enumerate(lines) if line.strip().startswith("| Symptom"))
        rows = []
        for line in lines[start + 2:]:
            if not line.strip().startswith("|"):
                break
            rows.append(line)
        self.assertGreaterEqual(len(rows), 12)
        for row in rows:
            cells = [cell.strip() for cell in row.strip().strip("|").split("|")]
            self.assertEqual(len(cells), 3, row)
            self.assertTrue(all(cells), row)

    def test_rebuild_doc_has_no_provenance_markers(self):
        ra = skeleton.load_repo_audit()
        self.assertEqual(ra._scan_ai_traces_in_text("docs/REBUILD.md", self.text), [])
        self.assertEqual(ra._scan_secrets_in_text("docs/REBUILD.md", self.text), [])


# ---------------------------------------------------------------------------
# repo hygiene
# ---------------------------------------------------------------------------


class HygieneTests(unittest.TestCase):
    def test_deliverables_end_with_a_newline(self):
        for path in (SKELETON, REBUILD_DOC, Path(__file__).resolve()):
            data = path.read_bytes()
            self.assertTrue(data.endswith(b"\n"), str(path))
            self.assertNotEqual(data.strip(), b"", str(path))

    def test_skeleton_source_and_test_have_no_provenance_markers(self):
        ra = skeleton.load_repo_audit()
        for path in (SKELETON, Path(__file__).resolve()):
            text = path.read_text(encoding="utf-8")
            hits = ra._scan_ai_traces_in_text(path.name, text)
            self.assertEqual(hits, [], "%s: %r" % (path.name, hits))

    def test_no_scratch_files_and_release_set_unchanged_after_all_commands(self):
        rels_before, _meta = skeleton._release_files(ROOT)
        before = set(rels_before)
        for argv in (
            ["manifest", "--json"],
            ["check", "--json"],
            ["plan", "--json"],
            ["commands", "--json"],
            ["commands", "--raw"],
        ):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = skeleton.main(argv)
            self.assertEqual(code, 0, argv)
        rels_after, _meta2 = skeleton._release_files(ROOT)
        self.assertEqual(before, set(rels_after))
        stray = [rel for rel in rels_after if "loki-skeleton-test-" in rel or rel.endswith(".tmp")]
        self.assertEqual(stray, [])


if __name__ == "__main__":
    unittest.main()
