"""Tests for the bundled BadUSB payload library (payloads/badusb) and its catalog.

The payloads are data, so these tests pin what keeps every one of them
runnable from the /badusb page: each file compiles with the real DuckyScript
compiler in plugins/badusb.py, opens with the five-field REM header (TITLE,
OS, RISK, REQUIRES, USAGE) and nothing else, stays inside the supported
command set, is ASCII-only and starts with a settle delay;
docs/badusb-payloads.md matches the files (tools/badusb_catalog.py --check);
and a sample from every category really runs through BadUsbPlugin in
simulation mode.
"""

from __future__ import annotations

import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from plugins.badusb import (
    BadUsbPlugin,
    compile_script,
    load_payload_records,
    parse_key_combo,
    slugify,
)

ROOT = Path(__file__).resolve().parent.parent
PAYLOAD_DIR = ROOT / "payloads" / "badusb"
CATALOG_PATH = ROOT / "docs" / "badusb-payloads.md"
READ_ME = PAYLOAD_DIR / "README.md"
TOOL_PATH = ROOT / "tools" / "badusb_catalog.py"

CATEGORY_ORDER = ("win", "mac", "linux", "loki", "recon", "sec", "prank", "demo")
LEGACY_IDS = ("hello-notepad", "lock-screen", "system-info-win", "linux-terminal-banner", "wifi-key-win")
LEGACY_UNPREFIXED = ("hello-notepad.duck", "lock-screen.duck", "system-info-win.duck", "wifi-key-win.duck")
HEADER_PREFIXES = ("REM TITLE: ", "REM OS: ", "REM RISK: ", "REM REQUIRES: ", "REM USAGE: ")
HEADER_FIELDS = ("title", "os", "risk", "requires", "usage")
RISK_RE = re.compile(r"^(low|medium|high) - \S.*$")
SUPPORTED_HEADS = ("STRING", "STRINGLN", "DELAY", "DEFAULT_DELAY", "DEFAULTDELAY", "REPEAT")
MIN_PER_CATEGORY = {"win": 80, "sec": 40, "mac": 30, "recon": 25, "linux": 25, "prank": 20, "loki": 20, "demo": 5}


def _payload_files():
    return sorted(
        path for path in PAYLOAD_DIR.iterdir()
        if path.is_file() and path.suffix.lower() in (".duck", ".txt")
    )


def _load_catalog_tool():
    spec = importlib.util.spec_from_file_location("loki_badusb_catalog_under_test", TOOL_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _quiet(func, *args):
    """Run catalog_tool.main(...) with stdout/stderr captured -> (code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = func(*args)
    return code, out.getvalue(), err.getvalue()


def _wait_idle(plugin, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not plugin.snapshot()["running"]:
            return plugin.snapshot()
        time.sleep(0.01)
    raise AssertionError("badusb payload run did not finish in time")


catalog_tool = _load_catalog_tool()


class BundledPayloadContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = _payload_files()
        cls.records, cls.compiled = load_payload_records([("bundled", PAYLOAD_DIR)])
        cls.by_id = {record["id"]: record for record in cls.records}
        cls.views = catalog_tool.read_payloads(payload_dir=PAYLOAD_DIR, repo_root=ROOT)

    def test_library_is_large_unique_and_slug_clean(self):
        self.assertGreaterEqual(len(self.records), 350)
        self.assertEqual(len(self.files), len(self.records))
        ids = [record["id"] for record in self.records]
        self.assertEqual(len(ids), len(set(ids)))
        for payload_id in ids:
            self.assertEqual(slugify(payload_id), payload_id)
        for path in self.files:
            self.assertIn(path.suffix.lower(), (".duck", ".txt"))

    def test_every_payload_compiles_with_no_errors(self):
        for record in self.records:
            self.assertTrue(record["valid"], "%s: %s" % (record["id"], record["error"]))
            compiled = self.compiled[record["id"]]
            self.assertEqual(compiled["errors"], [], record["id"])
            self.assertTrue(compiled["steps"], record["id"])
            self.assertGreater(compiled["keystrokes"], 0, record["id"])
            self.assertGreater(compiled["commands"], 0, record["id"])
            self.assertEqual(record["keystrokes"], compiled["keystrokes"])
            self.assertGreater(record["lines"], 6, record["id"])

    def test_every_payload_is_ascii_described_and_cleanly_formatted(self):
        for path in self.files:
            raw = path.read_bytes()
            self.assertNotIn(b"\r", raw, path.name)
            self.assertTrue(raw.endswith(b"\n"), path.name)
            self.assertLessEqual(len(raw), 16384, path.name)
            text = raw.decode("ascii")  # raises on any non-ASCII byte
            lines = text.split("\n")
            self.assertTrue(lines[0].startswith(HEADER_PREFIXES[0]), path.name)
            self.assertGreaterEqual(len(lines[0]) - len(HEADER_PREFIXES[0]), 10, path.name)
            for number, line in enumerate(lines, 1):
                self.assertEqual(line, line.rstrip(), "%s line %d has trailing whitespace" % (path.name, number))

    def test_every_payload_header_is_exactly_title_os_risk_requires_usage(self):
        for path in self.files:
            lines = path.read_text(encoding="ascii").split("\n")
            self.assertGreater(len(lines), 6, path.name)
            for index, prefix in enumerate(HEADER_PREFIXES):
                line = lines[index]
                self.assertTrue(line.startswith(prefix), "%s line %d must start with %r (got %r)" % (path.name, index + 1, prefix, line))
                self.assertGreater(len(line) - len(prefix), 3, "%s line %d is empty" % (path.name, index + 1))
            self.assertRegex(lines[2][len("REM RISK: "):], RISK_RE, "%s RISK must be 'low|medium|high - note'" % path.name)
            self.assertFalse(lines[5].strip().upper().startswith("REM"), "%s has boilerplate after the header" % path.name)
            for number, line in enumerate(lines[5:], 6):
                self.assertFalse(line.strip().upper().startswith("REM"), "%s line %d is an extra REM line" % (path.name, number))

    def test_every_payload_has_category_and_risk_metadata(self):
        for path, view in zip(self.files, self.views):
            self.assertEqual(view["file"], path.name)
            self.assertIn(view["category"], CATEGORY_ORDER, path.name)
            self.assertEqual(view["category"], catalog_tool.category_for(path.name), path.name)
            for field in HEADER_FIELDS:
                self.assertTrue(view[field], "%s: empty %s" % (path.name, field))
            self.assertIn(view["risk_level"], catalog_tool.RISK_LEVELS, path.name)
            if path.name not in LEGACY_UNPREFIXED:
                self.assertTrue(path.name.startswith(view["category"] + "-"), "%s should start with %s-" % (path.name, view["category"]))
            self.assertEqual(view["description"], view["title"], path.name)

    def test_every_category_is_well_stocked(self):
        counts = catalog_tool.category_counts(self.views)
        for category in CATEGORY_ORDER:
            self.assertGreaterEqual(counts.get(category, 0), MIN_PER_CATEGORY[category], category)
        self.assertEqual(counts.get("general", 0), 0, "every bundled payload must belong to a real category")
        self.assertEqual(sum(counts.values()), len(self.records))

    def test_risk_levels_are_used(self):
        risks = catalog_tool.risk_counts(self.views)
        self.assertEqual(risks.get("", 0), 0, "every payload must carry a low/medium/high risk")
        self.assertGreater(risks["low"], 100)
        self.assertGreater(risks["medium"], 50)
        self.assertGreater(risks["high"], 10)
        self.assertEqual(sum(risks.values()), len(self.views))
        # the only high-risk payloads are the red-team sec-* ones
        for view in self.views:
            if view["risk_level"] == "high":
                self.assertEqual(view["category"], "sec", view["id"])
        for view in self.views:
            if view["category"] in ("demo", "recon"):
                self.assertEqual(view["risk_level"], "low", view["id"])

    def test_payloads_only_use_supported_commands_and_key_combos(self):
        for path in self.files:
            lines = path.read_text(encoding="ascii").split("\n")
            for number, raw in enumerate(lines[5:], 6):
                line = raw.strip()
                if not line:
                    continue
                head = line.split()[0].upper()
                if head in SUPPORTED_HEADS:
                    continue
                self.assertIsNotNone(
                    parse_key_combo(line),
                    "%s line %d: %r is neither a DuckyScript command nor a key combo" % (path.name, number, line),
                )

    def test_payloads_start_with_a_settle_delay_and_type_something(self):
        for record in self.records:
            steps = self.compiled[record["id"]]["steps"]
            first = steps[0]
            self.assertEqual(first["kind"], "delay", "%s must open with a DELAY" % record["id"])
            self.assertGreaterEqual(first["ms"], 100, record["id"])
            self.assertTrue(any(step["kind"] == "tap" for step in steps), record["id"])

    def test_legacy_payloads_are_kept_and_still_do_their_job(self):
        for payload_id in LEGACY_IDS:
            self.assertIn(payload_id, self.by_id)
        self.assertIn("Hello from Loki BadUSB!", self.by_id["hello-notepad"]["script"])
        lock_taps = [step for step in self.compiled["lock-screen"]["steps"] if step["kind"] == "tap"]
        self.assertEqual([(step["mods"], step["key"], step["label"]) for step in lock_taps], [(0x08, 0x0F, "GUI+l")])
        self.assertIn("netsh wlan show profile", self.by_id["wifi-key-win"]["script"])
        self.assertIn("systeminfo", self.by_id["system-info-win"]["script"])

    def test_headline_payloads_exist(self):
        headline = (
            "win-open-cmd", "win-install-essentials", "win-remove-startup-loki", "win-dark-mode",
            "mac-open-terminal", "mac-install-homebrew", "mac-toggle-hidden-files",
            "linux-sysinfo", "linux-install-docker", "linux-clone-loki",
            "loki-dashboard-win", "loki-dashboard-mac", "loki-dashboard-linux", "loki-pi-update-restart",
            "recon-win-full-report", "recon-win-wifi-keys", "recon-mac-full-report", "recon-linux-full-report",
            "sec-win-reverse-shell", "sec-linux-reverse-shell", "sec-mac-reverse-shell",
            "sec-win-defender-off", "sec-linux-cron-persistence", "sec-mac-launchagent-persistence",
            "sec-win-remove-persistence", "sec-mac-remove-persistence", "sec-linux-remove-persistence",
            "prank-win-rickroll", "prank-mac-say-hello", "prank-linux-yes-loki",
            "demo-win-typing-test", "demo-mac-typing-test", "demo-linux-typing-test",
        )
        for payload_id in headline:
            self.assertIn(payload_id, self.by_id)


class PayloadCatalogToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.payloads = catalog_tool.read_payloads(payload_dir=PAYLOAD_DIR, repo_root=ROOT)

    def test_catalog_view_matches_the_plugin_loader(self):
        records, _compiled = load_payload_records([("bundled", PAYLOAD_DIR)])
        self.assertEqual(len(self.payloads), len(records))
        for view, record in zip(self.payloads, records):
            self.assertEqual(view["id"], record["id"])
            self.assertEqual(view["name"], record["name"])
            self.assertEqual(view["description"], record["description"])
            self.assertEqual(view["keystrokes"], record["keystrokes"])
            self.assertTrue(view["valid"], view["file"])
            self.assertEqual(view["description"], view["title"])
            header = catalog_tool.parse_header(record["script"])
            self.assertEqual(view["title"], header["title"])
            self.assertEqual(view["os"], header["os"])
            self.assertEqual(view["risk"], header["risk"])
            self.assertEqual(view["requires"], header["requires"])
            self.assertEqual(view["usage"], header["usage"])

    def test_catalog_reports_no_payload_problems(self):
        self.assertEqual(catalog_tool.check_payloads(self.payloads), [])

    def test_generated_catalog_document_is_in_sync(self):
        expected = catalog_tool.render_markdown(self.payloads)
        actual = CATALOG_PATH.read_text(encoding="utf-8").replace("\r\n", "\n")
        self.assertEqual(
            actual, expected,
            "docs/badusb-payloads.md is stale - run: python3 tools/badusb_catalog.py --write",
        )
        for view in self.payloads:
            self.assertIn("`%s`" % view["id"], actual)

    def test_catalog_lists_every_category_with_its_count(self):
        text = CATALOG_PATH.read_text(encoding="utf-8")
        counts = catalog_tool.category_counts(self.payloads)
        for category in CATEGORY_ORDER:
            heading = "## %s - `%s` (%d)" % (catalog_tool.category_label(category), category, counts[category])
            self.assertIn(heading, text)

    def test_catalog_documents_the_header_and_risk_levels(self):
        text = CATALOG_PATH.read_text(encoding="utf-8")
        self.assertIn("## Payload header", text)
        for prefix in ("REM TITLE: ", "REM OS: ", "REM RISK: ", "REM REQUIRES: ", "REM USAGE: "):
            self.assertIn(prefix, text)
        risks = catalog_tool.risk_counts(self.payloads)
        for level in ("low", "medium", "high"):
            self.assertIn("**%s** (%d payloads)" % (level, risks[level]), text)
        self.assertIn("## Before you run one", text)
        self.assertIn("## Writing your own", text)

    def test_payloads_readme_points_at_the_catalog(self):
        self.assertTrue(READ_ME.is_file())
        text = READ_ME.read_text(encoding="utf-8")
        self.assertIn("docs/badusb-payloads.md", text)
        self.assertIn("tools/badusb_catalog.py", text)
        for prefix in ("REM TITLE:", "REM OS:", "REM RISK:", "REM REQUIRES:", "REM USAGE:"):
            self.assertIn(prefix, text)

    def test_check_cli_passes_on_this_repo(self):
        result = subprocess.run(
            [sys.executable, str(TOOL_PATH), "--check"],
            cwd=str(ROOT), capture_output=True, text=True, timeout=180,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("badusb catalog OK", result.stdout)

    def test_cli_write_and_check_detect_drift_in_a_temp_copy(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            pdir = td / "payloads"
            pdir.mkdir()
            for name in ("lock-screen.duck", "win-open-cmd.duck", "sec-linux-reverse-shell.duck"):
                shutil.copy(PAYLOAD_DIR / name, pdir / name)
            catalog = td / "catalog.md"
            args = ["--payloads-dir", str(pdir), "--catalog", str(catalog), "--repo-root", str(ROOT)]
            code, out, _err = _quiet(catalog_tool.main, args + ["--write"])
            self.assertEqual(code, 0, out)
            self.assertTrue(catalog.is_file())
            self.assertEqual(_quiet(catalog_tool.main, args + ["--check"])[0], 0)
            original = catalog.read_text(encoding="utf-8")
            catalog.write_text(original + "stale line\n", encoding="utf-8")
            code, out, _err = _quiet(catalog_tool.main, args + ["--check"])
            self.assertEqual(code, 1)
            self.assertIn("out of date", out)
            catalog.write_text(original, encoding="utf-8")
            broken = pdir / "win-broken.duck"
            broken.write_text(
                "REM TITLE: A payload that cannot compile\nREM OS: Windows 10/11\nREM RISK: low - test\n"
                "REM REQUIRES: nothing\nREM USAGE: arm + run\nBOGUS command\n",
                encoding="utf-8",
            )
            code, out, _err = _quiet(catalog_tool.main, args + ["--write"])
            self.assertEqual(code, 1, "a broken payload is reported by --write too")
            self.assertIn("wrote", out)
            code, out, _err = _quiet(catalog_tool.main, args + ["--check"])
            self.assertEqual(code, 1)
            self.assertIn("win-broken.duck", out)
            broken.unlink()
            self.assertEqual(_quiet(catalog_tool.main, args + ["--write"])[0], 0)
            # a payload without the five-field header is a problem too
            headerless = pdir / "win-headerless.duck"
            headerless.write_text("REM Just a description\nSTRING hi\n", encoding="utf-8")
            self.assertEqual(_quiet(catalog_tool.main, args + ["--write"])[0], 1)
            code, out, _err = _quiet(catalog_tool.main, args + ["--check"])
            self.assertEqual(code, 1)
            self.assertIn("missing REM", out)
            headerless.unlink()
            self.assertEqual(_quiet(catalog_tool.main, args + ["--write"])[0], 0)
            catalog.unlink()
            code, out, _err = _quiet(catalog_tool.main, args + ["--check"])
            self.assertEqual(code, 1)
            self.assertIn("missing", out)

    def test_cli_json_list_and_filters(self):
        code, out, _err = _quiet(catalog_tool.main, ["--json"])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["total"], len(self.payloads))
        self.assertEqual(data["count"], len(self.payloads))
        for category in CATEGORY_ORDER:
            self.assertEqual(
                data["categories"][category],
                sum(1 for p in self.payloads if p["category"] == category),
                category,
            )
        self.assertEqual(data["risks"], catalog_tool.risk_counts(self.payloads))
        for key in ("id", "file", "name", "category", "title", "os", "risk", "risk_level",
                    "requires", "usage", "description", "lines", "bytes", "keystrokes", "commands", "valid"):
            self.assertIn(key, data["payloads"][0])

        code, out, _err = _quiet(catalog_tool.main, ["--json", "--category", "loki"])
        loki = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(loki["count"], data["categories"]["loki"])
        self.assertTrue(all(p["category"] == "loki" for p in loki["payloads"]))

        code, out, _err = _quiet(catalog_tool.main, ["--json", "--risk", "high"])
        high = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(high["count"], data["risks"]["high"])
        self.assertTrue(all(p["risk_level"] == "high" for p in high["payloads"]))

        code, out, _err = _quiet(catalog_tool.main, ["--json", "--os", "mac"])
        mac = json.loads(out)
        self.assertEqual(code, 0)
        self.assertGreater(mac["count"], 20)
        self.assertTrue(all("mac" in p["os"].lower() for p in mac["payloads"]))

        code, out, _err = _quiet(catalog_tool.main, ["--list"])
        lines = [line for line in out.splitlines() if line]
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), len(self.payloads))
        self.assertTrue(all(len(line.split("\t")) == 5 for line in lines))

        code, out, _err = _quiet(catalog_tool.main, ["--category", "prank"])
        self.assertEqual(code, 0)
        self.assertIn("payload(s)", out)

    def test_cli_usage_and_missing_dir_exit_codes(self):
        code, _out, err = _quiet(catalog_tool.main, ["--category", "nope"])
        self.assertEqual(code, 2)
        self.assertIn("unknown category", err)
        code, _out, err = _quiet(catalog_tool.main, ["--risk", "extreme"])
        self.assertEqual(code, 2)
        self.assertIn("unknown risk level", err)
        code, _out, err = _quiet(catalog_tool.main, ["--payloads-dir", str(ROOT / "does-not-exist")])
        self.assertEqual(code, 1)
        self.assertIn("payload directory not found", err)

    def test_parse_header_risk_level_and_category_helpers(self):
        script = (
            "REM TITLE: Do the thing\nREM OS: Windows 10/11\nREM RISK: high - opens a shell\n"
            "REM REQUIRES: listener at 10.0.0.1:4444 (edit)\nREM USAGE: arm + run\nSTRING hi\n"
        )
        header = catalog_tool.parse_header(script)
        self.assertEqual(header["title"], "Do the thing")
        self.assertEqual(header["os"], "Windows 10/11")
        self.assertEqual(header["risk"], "high - opens a shell")
        self.assertEqual(header["requires"], "listener at 10.0.0.1:4444 (edit)")
        self.assertEqual(header["usage"], "arm + run")
        bare = catalog_tool.parse_header("REM just a description\nSTRING hi\n")
        self.assertEqual(bare, {name: "" for name in HEADER_FIELDS})
        self.assertEqual(catalog_tool.risk_level("low - no lasting change"), "low")
        self.assertEqual(catalog_tool.risk_level("Medium - installs software"), "medium")
        self.assertEqual(catalog_tool.risk_level("high"), "high")
        self.assertEqual(catalog_tool.risk_level("extreme - nope"), "")
        self.assertEqual(catalog_tool.risk_level(""), "")
        self.assertEqual(catalog_tool.category_for("win-open-cmd.duck"), "win")
        self.assertEqual(catalog_tool.category_for("sec-linux-reverse-shell.duck"), "sec")
        self.assertEqual(catalog_tool.category_for("lock-screen.duck"), "win")
        self.assertEqual(catalog_tool.category_for("hello-notepad.duck"), "demo")
        self.assertEqual(catalog_tool.category_for("mystery-payload.duck"), "general")

    def test_check_payloads_flags_missing_fields_and_bad_risk(self):
        good = {
            "id": "win-ok", "file": "win-ok.duck", "category": "win", "title": "OK", "os": "Windows 10/11",
            "risk": "low - nothing", "risk_level": "low", "requires": "Run dialog", "usage": "arm + run",
            "description": "TITLE: OK", "valid": True,
        }
        self.assertEqual(catalog_tool.check_payloads([good]), [])
        missing = dict(good, id="win-missing", file="win-missing.duck", usage="")
        problems = catalog_tool.check_payloads([missing])
        self.assertTrue(any("missing REM USAGE" in line for line in problems), problems)
        bad_risk = dict(good, id="win-badrisk", file="win-badrisk.duck", risk="extreme - nope", risk_level="")
        problems = catalog_tool.check_payloads([bad_risk])
        self.assertTrue(any("RISK must start with low, medium or high" in line for line in problems), problems)
        wrong_prefix = dict(good, id="mac-odd", file="win-odd.duck", category="mac")
        problems = catalog_tool.check_payloads([wrong_prefix])
        self.assertTrue(any("does not start with category" in line for line in problems), problems)

    def test_read_payloads_without_a_plugin_compiler(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdir = root / "payloads" / "badusb"
            pdir.mkdir(parents=True)
            (pdir / "demo-hello.duck").write_text(
                "REM TITLE: Hello from a bare checkout\nREM OS: any\nREM RISK: low - types text only\n"
                "REM REQUIRES: nothing\nREM USAGE: arm + run\nSTRING hi\n",
                encoding="utf-8",
            )
            rows = catalog_tool.read_payloads(repo_root=root)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["id"], "demo-hello")
            self.assertEqual(rows[0]["title"], "Hello from a bare checkout")
            self.assertEqual(rows[0]["risk_level"], "low")
            self.assertEqual(rows[0]["description"], "Hello from a bare checkout")
            self.assertIsNone(rows[0]["valid"])
            self.assertIsNone(rows[0]["keystrokes"])
            self.assertEqual(catalog_tool.check_payloads(rows), [])

    def test_markdown_escapes_pipes_and_keeps_seven_columns(self):
        fake = [{
            "id": "win-pipe", "file": "win-pipe.duck", "name": "Win Pipe", "category": "win",
            "title": "Uses a | pipe in the title", "os": "Windows 10/11", "risk": "low - test",
            "risk_level": "low", "requires": "nothing", "usage": "arm + run",
            "description": "TITLE: Uses a | pipe in the title", "lines": 7, "bytes": 90,
            "keystrokes": 7, "commands": 1, "valid": True,
        }]
        text = catalog_tool.render_markdown(fake)
        row = [line for line in text.splitlines() if line.startswith("| `win-pipe`")][0]
        self.assertIn("Uses a \\| pipe in the title", row)
        self.assertEqual(row.count(" | "), 6)


class _SamplePluginBase(unittest.TestCase):
    SAMPLE = (
        "hello-notepad", "lock-screen", "system-info-win", "linux-terminal-banner", "wifi-key-win",
        "win-open-cmd", "win-flush-dns", "win-install-essentials", "win-remove-startup-loki",
        "mac-open-terminal", "mac-toggle-hidden-files",
        "linux-sysinfo", "linux-clone-loki",
        "loki-dashboard-win", "loki-pi-update-restart",
        "recon-win-full-report", "recon-mac-full-report", "recon-linux-full-report",
        "sec-win-reverse-shell", "sec-linux-cron-persistence", "sec-mac-launchagent-persistence",
        "prank-win-capslock-show", "prank-win-fake-bsod", "demo-win-typing-test",
    )

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.td = Path(self._td.name)
        self.bundled = self.td / "bundled"
        self.bundled.mkdir()
        records, _compiled = load_payload_records([("bundled", PAYLOAD_DIR)])
        self.by_id = {record["id"]: record for record in records}
        for payload_id in self.SAMPLE:
            shutil.copy(PAYLOAD_DIR / (payload_id + ".duck"), self.bundled / (payload_id + ".duck"))
        self.plugin = BadUsbPlugin(
            {
                "payloads_dir": str(self.td / "user"),
                "bundled_dir": str(self.bundled),
                "device": str(self.td / "hidg0"),
                "simulate": True,
                "press_delay_ms": 0,
                "interkey_delay_ms": 0,
            },
            sleeper=lambda seconds: None,
        )


class PayloadPluginRunTests(_SamplePluginBase):
    def test_snapshot_exposes_every_sampled_payload_without_paths(self):
        snapshot = self.plugin.snapshot()
        ids = sorted(item["id"] for item in snapshot["payloads"])
        self.assertEqual(ids, sorted(self.SAMPLE))
        for item in snapshot["payloads"]:
            self.assertNotIn("path", item)
            self.assertTrue(item["valid"], "%s: %s" % (item["id"], item.get("error")))

    def test_every_sampled_payload_runs_in_simulation(self):
        for payload_id in self.SAMPLE:
            arm = self.plugin.command("arm", {"armed": True})
            self.assertTrue(arm["ok"], payload_id)
            started = self.plugin.command("run", {"id": payload_id})
            self.assertTrue(started["ok"], "%s: %s" % (payload_id, started.get("error")))
            done = _wait_idle(self.plugin)
            result = done["last_result"]
            self.assertTrue(result["ok"], "%s: %s" % (payload_id, result))
            self.assertEqual(result["keys_sent"], result["keys_total"], payload_id)
            self.assertEqual(result["keys_total"], self.by_id[payload_id]["keystrokes"], payload_id)
            self.assertGreater(result["keys_sent"], 0, payload_id)
            self.assertFalse(done["armed"], "one arm = one run (%s)" % payload_id)

    def test_simulated_frames_match_the_compiled_lock_screen(self):
        self.assertTrue(self.plugin.command("arm", {"armed": True})["ok"])
        started = self.plugin.command("run", {"id": "lock-screen"})
        self.assertTrue(started["ok"], started.get("error"))
        _wait_idle(self.plugin)
        self.assertEqual(self.plugin.simulated_frames, [{"mods": 0x08, "key": 0x0F, "label": "GUI+l"}])

    def test_simulated_frames_match_compiled_taps_of_a_sampled_payload(self):
        payload_id = "win-flush-dns"
        compiled = compile_script(self.by_id[payload_id]["script"], 0)
        taps = [(step["mods"], step["key"]) for step in compiled["steps"] if step["kind"] == "tap"]
        self.assertTrue(self.plugin.command("arm", {"armed": True})["ok"])
        started = self.plugin.command("run", {"id": payload_id})
        self.assertTrue(started["ok"], started.get("error"))
        _wait_idle(self.plugin)
        frames = self.plugin.simulated_frames
        self.assertEqual(len(frames), min(len(taps), 64))
        self.assertEqual([(frame["mods"], frame["key"]) for frame in frames], taps[:len(frames)])


if __name__ == "__main__":
    unittest.main()
