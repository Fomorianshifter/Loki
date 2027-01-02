"""Tests for tools/repo_audit.py (release audit) and loki_config.py (config overlay).

Fake tokens are built by concatenation so this test file never contains a
literal secret pattern that the audit would flag on the real repository.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REPO_ROOT / "tools"
for _path in (str(REPO_ROOT), str(TOOLS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import loki_config  # noqa: E402
import repo_audit  # noqa: E402

GIT = shutil.which("git")


def _write(root, rel, text):
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _write_bytes(root, rel, data):
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _base_tree(root):
    """Smallest release tree that passes: placeholder config.toml + one source file."""
    _write(
        root,
        "config.toml",
        '[main]\nname = "loki"\n\n[plugins.capture_engines.engines.wpa_sec]\napi_key = ""\n',
    )
    _write(root, "main.py", 'print("loki")\n')
    return Path(root)


def _git(root, *args):
    return subprocess.run(
        [GIT, "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=True,
    )


def _git_repo(root):
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "audit@example.invalid")
    _git(root, "config", "user.name", "audit test")
    _git(root, "config", "commit.gpgsign", "false")
    return Path(root)


# Fake credentials, concatenated so no literal pattern sits in this file.
TOKEN_BUILDERS = {
    "github-token": lambda: "ghp_" + "A1b2C3d4e5" * 4,
    "openai-key": lambda: "sk-" + "proj-" + "a1B2c3D4e5" * 3,
    "aws-access-key": lambda: "AKIA" + "0123456789ABCDEF",
    "google-api-key": lambda: "AIza" + "A1b2C3d4E5" * 3 + "F6g7h",
    "slack-token": lambda: "xoxb-" + "1234567890-abcdefghij",
    "stripe-key": lambda: "sk_live_" + "a1B2c3D4e5" * 2 + "f6G7h8",
    "discord-webhook": lambda: (
        "https://discord.com/api/webhooks/"
        + "123456789012345678/"
        + "aB1cD2eF3gH4iJ5kL6mN7oP8"
    ),
    "telegram-bot-token": lambda: "123456789:" + "Aa1Bb2Cc3Dd4Ee5Ff6Gg7Hh8Ii9Jj0Kk1Ll2",
    "private-key": lambda: "-----BEGIN " + "RSA PRIVATE KEY-----",
    "jwt": lambda: (
        "eyJ" + "aB1cD2eF3gH4iJ5k" + "." + "kL6mN7oP8qR9sT0u" + "." + "vW1xY2zA3bC4"
    ),
    "url-credentials": lambda: (
        "postgres://admin:" + "S3cr3tPassw0rd" + "@db.corp.lan/app"
    ),
    "bearer-token": lambda: "Authorization: Bearer " + "aB1cD2eF3gH4iJ5kL6mN7oP8qR9sT0u",
}


def _load_preflight():
    spec = importlib.util.spec_from_file_location("preflight_under_test", TOOLS_DIR / "preflight.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SecretPatternTests(unittest.TestCase):
    def _audit_text(self, text, rel="docs/leak.txt"):
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            _write(tmp, rel, "header line\n" + text + "\n")
            return repo_audit.audit_tree(tmp)

    def test_every_secret_rule_fires_and_masks_the_match(self):
        for rule, builder in TOKEN_BUILDERS.items():
            with self.subTest(rule=rule):
                token = builder()
                report = self._audit_text(token)
                hits = [f for f in report["findings"] if f["rule"] == rule]
                self.assertTrue(hits, report["findings"])
                hit = hits[0]
                self.assertEqual(hit["kind"], "secret")
                self.assertEqual(hit["path"], "docs/leak.txt")
                self.assertEqual(hit["line"], 2)
                self.assertTrue(hit["hint"])
                self.assertFalse(report["ok"])
                self.assertEqual(report["counts"]["secret"], len(report["findings"]))
                self.assertNotIn(token, hit["detail"])
                self.assertNotIn(token, json.dumps(report))

    def test_placeholder_credentials_are_not_flagged(self):
        samples = [
            "AKIA" + "IOSFODNN7EXAMPLE",
            "http://user:pass@host.example",
            "http://login:login@127.0.0.1:8082",
            "Authorization: Bearer " + "short",
            "sk-" + "xxxx",
            "-----BEGIN " + "PUBLIC KEY-----",
            "https://github.com/example/loki",
        ]
        for sample in samples:
            with self.subTest(sample=sample):
                report = self._audit_text(sample)
                self.assertEqual(report["findings"], [])

    def test_mask_keeps_prefix_and_length_only(self):
        self.assertEqual(repo_audit.mask("abcdefghijklmnop"), "abcd…")
        self.assertEqual(repo_audit.mask("ab"), "ab")
        self.assertTrue(repo_audit._format_quiet(repo_audit.audit_tree(REPO_ROOT)).startswith("repo audit:"))

    def test_secret_in_any_text_file_is_found_at_its_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            _write(tmp, "plugins/demo.py", "line1\nline2\nTOKEN = '" + TOKEN_BUILDERS["slack-token"]() + "'\n")
            report = repo_audit.audit_tree(tmp)
            hit = [f for f in report["findings"] if f["rule"] == "slack-token"][0]
            self.assertEqual(hit["line"], 3)
            self.assertEqual(hit["path"], "plugins/demo.py")


class ConfigSecretTests(unittest.TestCase):
    def test_toml_secret_value_is_flagged_by_dotted_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            _write(
                tmp,
                "config.toml",
                '[ui]\n[ui.web]\nusername = "loki"\npassword = "hunter2secret"\n',
            )
            report = repo_audit.audit_tree(tmp)
            hits = [f for f in report["findings"] if f["rule"] == "config-secret"]
            self.assertEqual(len(hits), 1, report["findings"])
            self.assertEqual(hits[0]["kind"], "secret")
            self.assertEqual(hits[0]["path"], "config.toml")
            self.assertEqual(hits[0]["key"], "ui.web.password")
            self.assertNotIn("hunter2secret", hits[0]["detail"])
            self.assertFalse(report["ok"])

    def test_placeholder_config_is_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(
                tmp,
                "config.toml",
                '[main.auth]\ntoken = "change-me"\nusername = "login"\npassword = "login"\n'
                '[ui.web]\nusername = "login"\npassword = "login"\n'
                '[plugins.capture_engines]\niface = "wlan1"\n'
                '[plugins.capture_engines.engines.wpa_sec]\napi_key = ""\n'
                '[plugins.capture_engines.engines.onlinehashcrack]\nemail = ""\n'
                '[plugins.capture_engines.engines.wigle]\napi_name = "mywigleuser"\napi_token = ""\n'
                '[plugins.capture_engines.engines.kismet]\niface = ""\n'
                '[plugins.a2c_brain]\nstate_path = "~/.local/share/loki/a2c_state.json"\nlearning = true\n'
                '[main.plugins.krawl_honeypot]\ndashboard_secret_path = "loki-krawl"\nurl = "http://127.0.0.1:5000"\n'
                '[main.plugins.loaders]\npassword_fields = ["password", "passwd"]\n'
                '[main.plugins.net-pos]\napi_key = "test"\ntoken_url = "https://example.invalid/token"\n'
                '[main.plugins.notify]\ntoken = "{{LOKI_NOTIFY_TOKEN}}"\nwebhook_url = "https://hooks.example.invalid/xxx"\n',
            )
            _write(tmp, "main.py", "pass\n")
            report = repo_audit.audit_tree(tmp)
            self.assertEqual(report["findings"], [])
            self.assertTrue(report["ok"])

    def test_invalid_toml_is_a_config_finding(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(tmp, "config.toml", '[main\nname = "loki"\n')
            report = repo_audit.audit_tree(tmp)
            kinds = [(f["kind"], f["rule"], f["path"]) for f in report["findings"]]
            self.assertIn(("config", "config-invalid", "config.toml"), kinds)
            self.assertFalse(report["ok"])

    def test_missing_config_toml_is_a_config_finding(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(tmp, "main.py", "pass\n")
            report = repo_audit.audit_tree(tmp)
            self.assertEqual([f["rule"] for f in report["findings"]], ["config-missing"])

    def test_broken_extra_toml_is_a_config_finding(self):
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            _write(tmp, "broken.toml", "key = [1, 2\n")
            report = repo_audit.audit_tree(tmp)
            self.assertIn(
                ("config", "config-invalid", "broken.toml"),
                [(f["kind"], f["rule"], f["path"]) for f in report["findings"]],
            )

    def test_env_and_yaml_secret_values_are_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            _write(tmp, "deploy/krawl/config.yaml", 'postgres:\n  password: "s3cretpass"\n  user: "krawl"\n')
            report = repo_audit.audit_tree(tmp)
            hits = [f for f in report["findings"] if f["rule"] == "config-secret"]
            self.assertEqual(len(hits), 1, report["findings"])
            self.assertEqual(hits[0]["path"], "deploy/krawl/config.yaml")
            self.assertEqual(hits[0]["line"], 2)

    def test_env_examples_with_placeholders_are_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            _write(tmp, ".env.example", "API_KEY=change-me\nTOKEN=your_token_here\n")
            _write(
                tmp,
                "deploy/krawl/krawl.env.example",
                "KRAWL_DASHBOARD_PASSWORD=change-me\nKRAWL_DASHBOARD_SECRET_PATH=/loki-krawl\n",
            )
            _write(
                tmp,
                "deploy/krawl/config.yaml",
                'postgres:\n  password: null\n  user: "krawl"\nmap:\n  api_key: ""\n',
            )
            report = repo_audit.audit_tree(tmp)
            self.assertEqual(report["findings"], [])

    def test_yaml_block_scalar_prose_is_not_a_config_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            _write(
                tmp,
                "deploy/krawl/config.yaml",
                "brain:\n  prompt: |\n    KEY=value lines for .env files\n    password = hunter2whatever\n"
                '    api_key: not-a-real-assignment\nreal:\n  api_key: ""\n',
            )
            report = repo_audit.audit_tree(tmp)
            self.assertEqual(report["findings"], [])


class StateFileTests(unittest.TestCase):
    def test_local_state_paths_are_flagged(self):
        samples = [
            "handshakes/cafe.pcap",
            "captures/run1/net.22000",
            "a2c_state.json",
            "pet_state.json",
            "companions.json",
            "companion_brain.json",
            "theme.txt",
            "config.local.toml",
            ".env",
            ".env.local",
            "deploy/krawl/krawl.env",
            "deploy/krawl/data/krawl.db",
            "deploy/krawl/logs/krawl.log",
            "cracked.potfile",
            "hashcat.potfile",
            "keys/server.pem",
            "keys/server.key",
            "loki.pid",
            "state.db",
            "secrets.toml",
            "dump.pcap.gz",
            "one_state.json",
            "seen_cracks.json",
            "vault/loot.json",
            "vault/creds/cafe.txt",
            "state/vault/session.key",
        ]
        for rel in samples:
            with self.subTest(rel=rel):
                with tempfile.TemporaryDirectory() as tmp:
                    _base_tree(tmp)
                    _write(tmp, rel, "x")
                    report = repo_audit.audit_tree(tmp)
                    hits = [f for f in report["findings"] if f["kind"] == "state" and f["path"] == rel]
                    self.assertTrue(hits, (rel, report["findings"]))
                    self.assertFalse(report["ok"])
                    self.assertTrue(hits[0]["hint"])

    def test_examples_and_normal_files_are_not_state_findings(self):
        allowed = [
            "deploy/krawl/krawl.env.example",
            ".env.example",
            ".env.sample",
            "config.local.toml.example",
            "payloads/badusb/hello.duck",
            "docs/RELEASE.md",
            "plugins/demo.py",
            "tests/test_x.py",
            "screenshots/tools.png",
            "loki_scene_both.png",
            "docs/vault.md",
            "plugins/vault.py",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            for rel in allowed:
                _write(tmp, rel, "ok\n")
            report = repo_audit.audit_tree(tmp)
            self.assertEqual(report["findings"], [], report["findings"])


class ReviewNoteTests(unittest.TestCase):
    def test_personal_paths_are_review_notes_not_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            backslash = chr(92)
            _write(
                tmp,
                "docs/notes.md",
                "built on C:" + backslash + "Users" + backslash + "nlane" + backslash + "Loki\n"
                + "and /home/" + "alice" + "/loki on linux\n",
            )
            report = repo_audit.audit_tree(tmp)
            self.assertEqual(report["findings"], [])
            self.assertTrue(report["ok"])
            rules = {n["rule"] for n in report["review"]}
            self.assertIn("windows-user-path", rules)
            self.assertIn("unix-home-path", rules)
            strict = repo_audit.audit_tree(tmp, strict=True)
            self.assertFalse(strict["ok"])
            self.assertTrue(strict["strict"])

    def test_generic_home_paths_are_not_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            _write(tmp, "docs/n.md", "/home/loki/wordlists/x.txt\n/home/pi/handshakes\n/home/user/project\n")
            report = repo_audit.audit_tree(tmp)
            self.assertEqual([n for n in report["review"] if "home" in n["rule"]], [])

    def test_tracked_elf_binary_is_a_review_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            _write_bytes(tmp, "loki", b"\x7fELF" + b"\0" * 60000)
            report = repo_audit.audit_tree(tmp)
            self.assertTrue(report["ok"])
            self.assertIn("binary-artifact", [n["rule"] for n in report["review"]])

    def test_large_file_is_a_review_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            _write_bytes(tmp, "docs/big.txt", b"a" * (2 * 1024 * 1024 + 64))
            report = repo_audit.audit_tree(tmp)
            self.assertIn("large-file", [n["rule"] for n in report["review"]])


@unittest.skipUnless(GIT, "git not installed")
class GitReleaseTreeTests(unittest.TestCase):
    def _repo_with_ignore(self, root):
        _base_tree(root)
        shutil.copy(REPO_ROOT / "config.example.toml", Path(root) / "config.example.toml")
        (Path(root) / "config.toml").unlink()  # ignored in a real checkout: ships as the example
        shutil.copy(REPO_ROOT / ".gitignore", Path(root) / ".gitignore")
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "base")
        return root

    def test_ignored_local_state_is_not_in_the_release_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._repo_with_ignore(_git_repo(tmp))
            _write(
                root,
                "config.local.toml",
                '[plugins.capture_engines.engines.wpa_sec]\napi_key = "' + "realKey12345" + '"\n',
            )
            _write(root, "handshakes/cafe.pcap", "binary-ish")
            report = repo_audit.audit_tree(root)
            self.assertTrue(report["ok"], report["findings"])
            self.assertEqual(report["scanned"]["files"], 3)  # config.toml, main.py, .gitignore
            self.assertTrue(report["overlay"]["present"])
            self.assertFalse(report["overlay"]["in_release_tree"])
            report_all = repo_audit.audit_tree(root, include_ignored=True)
            self.assertFalse(report_all["ok"])
            kinds = {(f["path"], f["kind"]) for f in report_all["findings"]}
            self.assertIn(("config.local.toml", "state"), kinds)
            self.assertIn(("handshakes/cafe.pcap", "state"), kinds)

    def test_staged_and_untracked_files_are_scanned(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._repo_with_ignore(_git_repo(tmp))
            _write(root, "notes.txt", "token: " + TOKEN_BUILDERS["github-token"]() + "\n")
            report = repo_audit.audit_tree(root)
            self.assertFalse(report["ok"])
            self.assertTrue(any(f["path"] == "notes.txt" for f in report["findings"]))
            _git(root, "add", "notes.txt")
            staged = repo_audit.audit_tree(root)
            self.assertFalse(staged["ok"])
            self.assertTrue(any(f["path"] == "notes.txt" for f in staged["findings"]))

    def test_tracked_secret_is_flagged_after_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._repo_with_ignore(_git_repo(tmp))
            _write(root, "tools/leak.py", "KEY = '" + TOKEN_BUILDERS["openai-key"]() + "'\n")
            _git(root, "add", "tools/leak.py")
            _git(root, "commit", "-q", "-m", "leak")
            report = repo_audit.audit_tree(root)
            self.assertFalse(report["ok"])
            self.assertEqual(report["findings"][0]["path"], "tools/leak.py")

    def test_history_finds_a_secret_removed_later(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._repo_with_ignore(_git_repo(tmp))
            _write(root, "docs/leak.txt", "token " + TOKEN_BUILDERS["github-token"]() + "\n")
            _git(root, "add", "docs/leak.txt")
            _git(root, "commit", "-q", "-m", "add leak")
            sha = _git(root, "rev-parse", "HEAD").stdout.strip()[:12]
            _write(root, "docs/leak.txt", "clean now\n")
            _git(root, "add", "docs/leak.txt")
            _git(root, "commit", "-q", "-m", "remove leak")
            self.assertTrue(repo_audit.audit_tree(root)["ok"])
            hist = repo_audit.audit_history(root)
            self.assertTrue(hist["available"])
            self.assertGreaterEqual(hist["commits"], 3)
            hits = [f for f in hist["findings"] if f["path"] == "docs/leak.txt"]
            self.assertTrue(hits, hist["findings"])
            self.assertEqual(hits[0]["commit"], sha)
            self.assertEqual(hits[0]["rule"], "github-token")
            report = repo_audit.run_audit(root, history=True)
            self.assertFalse(report["ok"])
            self.assertEqual(report["counts"]["history"], len(hist["findings"]))

    def test_history_finds_a_state_file_added_then_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._repo_with_ignore(_git_repo(tmp))
            _write(root, "handshakes/x.pcap", "pcap")
            _git(root, "add", "-f", "handshakes/x.pcap")
            _git(root, "commit", "-q", "-m", "oops pcap")
            _git(root, "rm", "-q", "--cached", "handshakes/x.pcap")
            _git(root, "commit", "-q", "-m", "untrack pcap")
            (root / "handshakes" / "x.pcap").unlink()
            self.assertTrue(repo_audit.audit_tree(root)["ok"])
            hist = repo_audit.audit_history(root)
            state_hits = [f for f in hist["findings"] if f["kind"] == "state"]
            self.assertTrue(any(f["path"] == "handshakes/x.pcap" for f in state_hits), hist["findings"])

    def test_audit_is_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._repo_with_ignore(_git_repo(tmp))

            def snapshot():
                return sorted(
                    (p.relative_to(root).as_posix(), p.stat().st_size, p.stat().st_mtime_ns)
                    for p in Path(root).rglob("*")
                    if p.is_file() and ".git" not in p.parts
                )

            before = snapshot()
            repo_audit.run_audit(root, history=True)
            self.assertEqual(before, snapshot())


class CliTests(unittest.TestCase):
    def _run(self, *args):
        return subprocess.run(
            [sys.executable, str(TOOLS_DIR / "repo_audit.py"), *args],
            capture_output=True,
            text=True,
            timeout=180,
        )

    def test_help_exits_zero(self):
        proc = self._run("--help")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("repo_audit", proc.stdout)
        self.assertIn("--history", proc.stdout)

    def test_clean_tree_exit_zero_text_quiet_and_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            text = self._run("--root", tmp)
            self.assertEqual(text.returncode, 0, text.stdout + text.stderr)
            self.assertIn("VERDICT", text.stdout)
            self.assertIn("CLEAN", text.stdout)
            quiet = self._run("--root", tmp, "-q")
            self.assertEqual(quiet.returncode, 0, quiet.stdout + quiet.stderr)
            self.assertTrue(quiet.stdout.startswith("repo audit: ok"), quiet.stdout)
            as_json = self._run("--root", tmp, "--json")
            self.assertEqual(as_json.returncode, 0, as_json.stdout + as_json.stderr)
            data = json.loads(as_json.stdout)
            self.assertEqual(data["version"], 1)
            self.assertTrue(data["ok"])
            for key in ("findings", "review", "counts", "scanned", "git", "overlay", "history"):
                self.assertIn(key, data)

    def test_dirty_tree_exit_one_json_lists_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            token = TOKEN_BUILDERS["github-token"]()
            _write(tmp, "notes.txt", "token " + token + "\n")
            proc = self._run("--root", tmp, "--json")
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            data = json.loads(proc.stdout)
            self.assertFalse(data["ok"])
            self.assertEqual(data["counts"]["secret"], 1)
            self.assertNotIn(token, proc.stdout)

    def test_bad_root_exits_two(self):
        missing = Path(tempfile.gettempdir()) / "loki-repo-audit-no-such-dir-xyz"
        proc = self._run("--root", str(missing))
        self.assertEqual(proc.returncode, 2)
        self.assertIn("not a directory", proc.stderr)


class RealRepoAuditTests(unittest.TestCase):
    def test_release_tree_has_no_secrets_or_local_state(self):
        report = repo_audit.audit_tree(REPO_ROOT)
        self.assertEqual(report["counts"]["secret"], 0, report["findings"])
        self.assertEqual(report["counts"]["state"], 0, report["findings"])
        self.assertEqual(report["counts"]["config"], 0, report["findings"])
        hard = [f for f in report["findings"] if f["kind"] != "provenance"]
        self.assertEqual(hard, [], hard)
        # every remaining finding must be a fully located provenance trace
        for finding in report["findings"]:
            self.assertEqual(finding["kind"], "provenance")
            self.assertTrue(finding["path"])
            self.assertIsInstance(finding["line"], int)

    def test_repo_cli_reports_no_secret_state_or_config_findings(self):
        proc = subprocess.run(
            [sys.executable, str(TOOLS_DIR / "repo_audit.py"), "--json"],
            capture_output=True,
            text=True,
            timeout=180,
        )
        self.assertIn(proc.returncode, (0, 1), proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["counts"]["secret"], 0, data["findings"])
        self.assertEqual(data["counts"]["state"], 0, data["findings"])
        self.assertEqual(data["counts"]["config"], 0, data["findings"])
        self.assertEqual(proc.returncode, 0 if data["ok"] else 1)

    @unittest.skipUnless(GIT, "git not installed")
    def test_git_history_has_no_secrets_or_state(self):
        hist = repo_audit.audit_history(REPO_ROOT)
        self.assertTrue(hist.get("available"))
        self.assertGreater(hist["commits"], 0)
        self.assertEqual(hist["findings"], [])

    @unittest.skipUnless(GIT, "git not installed")
    def test_gitignore_keeps_local_state_out_of_the_tree(self):
        def ignored(rel):
            return (
                subprocess.run(
                    [GIT, "-C", str(REPO_ROOT), "check-ignore", "-q", "--no-index", rel],
                    capture_output=True,
                ).returncode
                == 0
            )

        for rel in (
            "config.toml",
            "config.local.toml",
            ".env",
            ".env.local",
            "deploy/krawl/krawl.env",
            "handshakes/a.pcap",
            "a2c_state.json",
            "theme.txt",
            "deploy/krawl/data/krawl.db",
            "logs/x.log",
            "foo.pem",
            "foo.key",
            "krawl.potfile",
            "node_modules/pkg/index.js",
            ".DS_Store",
            "Thumbs.db",
            "desktop.ini",
            "src/a.swp",
            "pkg/__pycache__/mod.pyc",
        ):
            self.assertTrue(ignored(rel), rel)
        for rel in (
            "config.example.toml",
            "config.local.toml.example",
            "deploy/krawl/krawl.env.example",
            ".env.example",
            "payloads/badusb/anything.duck",
            "docs/screenshots/tools.png",
            "docs/screenshots/scene.png",
        ):
            self.assertFalse(ignored(rel), rel)


TRACE_BUILDERS = {
    "provenance-assistant-name": lambda: "written with " + "Cla" + "ude",
    "provenance-vendor-name": lambda: "license: " + "Anthro" + "pic",
    "provenance-chat-assistant": lambda: "ask " + "Chat" + "GPT for it",
    "provenance-code-assistant": lambda: "GitHub " + "Co" + "pilot",
    "provenance-orchestrator-name": lambda: "by " + "Super" + "bot",
    "provenance-generated-phrase": lambda: "Generated " + "by " + "the tool",
    "provenance-credit-phrase": lambda: "A" + "I-" + "generated summary",
    "provenance-coauthored": lambda: "Co-" + "Authored-By: someone",
    "provenance-robot-emoji": lambda: "build " + chr(0x1F916),
    "orchestration-role-ref": lambda: "the " + "ag" + "ent picked a span",
    "orchestration-runner-ref": lambda: "this " + "work" + "er finished",
    "orchestration-collective-ref": lambda: "the " + "sw" + "arm waits",
    "orchestration-peer-ref": lambda: "the " + "sib" + "ling note",
    "orchestration-instance-tag": lambda: "from st" + "35 branch",
    "orchestration-checkout-ref": lambda: "in the " + "work" + "tree copy",
    "orchestration-nested-ref": lambda: "a " + "subag" + "ent ran",
}


class ProvenanceTraceTests(unittest.TestCase):
    def _audit_text(self, text, rel="docs/notes.md"):
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            _write(tmp, rel, "first line\n" + text + "\n")
            return repo_audit.audit_tree(tmp)

    def test_every_trace_rule_fires_with_exact_file_and_line(self):
        for rule, builder in TRACE_BUILDERS.items():
            with self.subTest(rule=rule):
                report = self._audit_text(builder())
                hits = [f for f in report["findings"] if f["kind"] == "provenance" and f["rule"] == rule]
                self.assertTrue(hits, (rule, report["findings"]))
                hit = hits[0]
                self.assertEqual(hit["path"], "docs/notes.md")
                self.assertEqual(hit["line"], 2)
                self.assertTrue(hit["hint"])
                self.assertFalse(report["ok"])
                self.assertGreaterEqual(report["counts"]["provenance"], 1)
                self.assertIn("provenance", repo_audit._format_quiet(report))

    def test_strict_mode_still_fails_on_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            _write(tmp, "src/demo.py", "x = 1\n" + TRACE_BUILDERS["provenance-assistant-name"]() + "\n")
            normal = repo_audit.audit_tree(tmp)
            strict = repo_audit.audit_tree(tmp, strict=True)
        self.assertFalse(normal["ok"])
        self.assertFalse(strict["ok"])
        self.assertTrue(strict["strict"])

    def test_product_terms_and_code_contexts_are_allowed(self):
        allowed = [
            "from plugins import a2c_brain  # A2C BRAIN tile, A3C/A2C learner, companion_brain",
            "OpenAI-compatible base_url; Wigle api_name/api_token in config",
            "headers={\"User-Agent\": \"loki-krawl-honeypot\"}",
            "def on_ready(self, agent): self._agent = agent; config = agent._config; agent.run('wifi.clear')",
            "worker = standins.CrackWorker(paths); worker.start(); store[name] = worker",
            "if worker is None: pass",
            "def worker(): pass",
            "thread = threading.Thread(target=worker)",
            "uvicorn app:app --workers 1 --limit-concurrency 64",
        ]
        for line in allowed:
            with self.subTest(line=line):
                report = self._audit_text(line)
                self.assertEqual([f for f in report["findings"] if f["kind"] == "provenance"], [], line)

    def test_same_rule_twice_on_one_line_reports_once(self):
        sample = TRACE_BUILDERS["provenance-assistant-name"]()
        report = self._audit_text(sample + " and " + sample)
        hits = [f for f in report["findings"] if f["rule"] == "provenance-assistant-name"]
        self.assertEqual(len(hits), 1)

    def test_cli_exits_one_with_and_without_strict(self):
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            _write(tmp, "docs/n.md", TRACE_BUILDERS["orchestration-collective-ref"]() + "\n")
            for extra in ((), ("--strict",)):
                proc = subprocess.run(
                    [sys.executable, str(TOOLS_DIR / "repo_audit.py"), "--root", tmp, *extra],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("provenance", proc.stdout)

    def test_clean_tree_has_zero_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            _base_tree(tmp)
            _write(tmp, "docs/n.md", "Loki uses a2c_brain.py (A3C/A2C) and companion_brain; A2C BRAIN tile.\n")
            report = repo_audit.audit_tree(tmp)
            self.assertTrue(report["ok"])
            self.assertEqual(report["counts"]["provenance"], 0)

    def test_config_example_only_tree_is_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(
                tmp,
                "config.example.toml",
                '[main]\nname = "loki"\n[plugins.capture_engines.engines.wpa_sec]\napi_key = ""\n',
            )
            _write(tmp, "main.py", "pass\n")
            report = repo_audit.audit_tree(tmp)
            self.assertEqual(report["findings"], [])
            self.assertTrue(report["ok"])

    def test_invalid_config_example_is_a_config_finding(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(tmp, "config.example.toml", "[main\nname = ")
            report = repo_audit.audit_tree(tmp)
            self.assertIn(
                ("config", "config-invalid", "config.example.toml"),
                [(f["kind"], f["rule"], f["path"]) for f in report["findings"]],
            )


class ConfigOverlayTests(unittest.TestCase):
    def test_deep_merge_merges_tables_and_replaces_lists(self):
        base = {"a": {"b": 1, "c": [1, 2]}, "x": 1}
        overlay = {"a": {"c": [3], "d": 4}, "y": 2}
        merged = loki_config.deep_merge(base, overlay)
        self.assertEqual(merged, {"a": {"b": 1, "c": [3], "d": 4}, "x": 1, "y": 2})
        self.assertEqual(base, {"a": {"b": 1, "c": [1, 2]}, "x": 1})
        self.assertEqual(overlay, {"a": {"c": [3], "d": 4}, "y": 2})

    def test_load_config_merges_config_local_toml(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _write(
                tmp,
                "config.toml",
                '[main]\nname = "loki"\n[ui.web]\nport = 8082\npassword = "login"\n'
                '[plugins.capture_engines.engines.wpa_sec]\napi_key = ""\n',
            )
            _write(
                tmp,
                "config.local.toml",
                '[ui.web]\npassword = "real-local-pass"\n'
                '[plugins.capture_engines.engines.wpa_sec]\napi_key = "local-key-123"\n',
            )
            merged = loki_config.load_config(cfg)
            self.assertEqual(merged["ui"]["web"]["password"], "real-local-pass")
            self.assertEqual(merged["ui"]["web"]["port"], 8082)
            self.assertEqual(
                merged["plugins"]["capture_engines"]["engines"]["wpa_sec"]["api_key"],
                "local-key-123",
            )
            self.assertEqual(merged["main"]["name"], "loki")

    def test_missing_overlay_returns_base_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _write(tmp, "config.toml", '[main]\nname = "loki"\n')
            self.assertEqual(loki_config.load_config(cfg), {"main": {"name": "loki"}})

    def test_corrupt_overlay_is_ignored_and_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _write(tmp, "config.toml", '[main]\nname = "loki"\n')
            _write(tmp, "config.local.toml", "[broken\n")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                merged = loki_config.load_config(cfg)
            self.assertEqual(merged, {"main": {"name": "loki"}})
            self.assertIn("ignoring unreadable overlay", stderr.getvalue())

    def test_loki_config_local_env_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _write(tmp, "config.toml", '[main]\nname = "loki"\n')
            _write(tmp, "config.local.toml", '[main]\nname = "ignored"\n')
            other = _write(tmp, "keys/other.toml", '[main]\nname = "from-env"\n')
            with mock.patch.dict(os.environ, {"LOKI_CONFIG_LOCAL": str(other)}):
                self.assertEqual(loki_config.local_config_path(cfg), other)
                merged = loki_config.load_config(cfg)
            self.assertEqual(merged["main"]["name"], "from-env")

    def test_preflight_reads_the_overlay(self):
        preflight = _load_preflight()
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _write(
                tmp,
                "config.toml",
                '[plugins.capture_engines]\niface = "wlan9"\n'
                '[plugins.capture_engines.engines.wpa_sec]\napi_key = ""\n',
            )
            _write(
                tmp,
                "config.local.toml",
                '[plugins.capture_engines.engines.wpa_sec]\napi_key = "local-wpa-key"\n',
            )
            info = preflight.load_config(cfg)
            self.assertEqual(info["wpa_sec_api_key"], "local-wpa-key")
            self.assertEqual(info["iface"], "wlan9")

    def test_main_uses_the_overlay_loader(self):
        text = (REPO_ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("from loki_config import load_config", text)
        self.assertIn("config = load_config(config_file)", text)

    def test_example_overlay_parses_and_merges_over_stock_config(self):
        import tomllib

        example = REPO_ROOT / "config.local.toml.example"
        data = tomllib.loads(example.read_text(encoding="utf-8"))
        base = tomllib.loads((REPO_ROOT / "config.toml").read_text(encoding="utf-8"))
        merged = loki_config.deep_merge(base, data)
        self.assertEqual(merged["ui"]["web"]["port"], base["ui"]["web"]["port"])
        self.assertIn("plugins", merged)
        self.assertIn("capture_engines", merged["plugins"])

    def test_docs_mention_the_audit_and_overlay(self):
        doc = (REPO_ROOT / "docs" / "RELEASE.md").read_text(encoding="utf-8")
        for needle in ("tools/repo_audit.py", "config.local.toml", "--history", "git filter-repo"):
            self.assertIn(needle, doc)


if __name__ == "__main__":
    unittest.main()
