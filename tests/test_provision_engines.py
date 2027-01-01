"""Parity and behaviour tests for the capture-engine provisioning stack.

plugins/capture_engines.py ENGINES is the source of truth (16 engines).
tools/engine_ids.txt is generated from it and read by tools/preflight.py,
tools/install_capture_engines.sh, tools/provision_engines.sh and (through the
live plugin import) web_ui.py's fix catalog. Every consumer is compared
against ENGINES here so none of them can drift.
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
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
PREFLIGHT = TOOLS / "preflight.py"
ENGINE_IDS_PY = TOOLS / "engine_ids.py"
MANIFEST = TOOLS / "engine_ids.txt"
INSTALL_SCRIPT = TOOLS / "install_capture_engines.sh"
PROVISION_SCRIPT = TOOLS / "provision_engines.sh"
EXPECTED_ENGINE_COUNT = 16

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins.capture_engines import ENGINES as PLUGIN_ENGINES  # noqa: E402

PLUGIN_IDS = [spec.name for spec in PLUGIN_ENGINES]
BASH = shutil.which("bash")


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


engine_ids = _load_module("loki_engine_ids_under_test", ENGINE_IDS_PY)
preflight = _load_module("loki_preflight_under_test", PREFLIGHT)
web_ui = _load_module("loki_web_ui_under_test", ROOT / "web_ui.py")


# ---------------------------------------------------------------------------
# Manifest + preflight parity
# ---------------------------------------------------------------------------


class EngineManifestParityTests(unittest.TestCase):
    def test_capture_engines_has_exactly_15_unique_engines(self):
        self.assertEqual(len(PLUGIN_ENGINES), EXPECTED_ENGINE_COUNT)
        self.assertEqual(len(set(PLUGIN_IDS)), EXPECTED_ENGINE_COUNT)
        self.assertEqual(len(PLUGIN_IDS), 16)

    def test_manifest_file_matches_capture_engines_table(self):
        rows = engine_ids.parse_manifest(MANIFEST.read_text(encoding="utf-8"))
        self.assertEqual([row["id"] for row in rows], PLUGIN_IDS)
        self.assertEqual(len(rows), EXPECTED_ENGINE_COUNT)
        for row, spec in zip(rows, PLUGIN_ENGINES):
            self.assertEqual(row["binaries"], tuple(spec.binaries), spec.name)
            self.assertEqual(row["mode"], spec.mode, spec.name)
            self.assertEqual(row["kind"], getattr(spec, "kind", "native"), spec.name)
        self.assertEqual(engine_ids.drift(), [])

    def test_engine_ids_cli_check_list_count_and_tsv(self):
        check = subprocess.run(
            [sys.executable, str(ENGINE_IDS_PY), "--check"],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertIn("16 engines in sync", check.stdout)
        listing = subprocess.run(
            [sys.executable, str(ENGINE_IDS_PY), "--list"],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(listing.returncode, 0, listing.stderr)
        self.assertEqual(listing.stdout.splitlines(), PLUGIN_IDS)
        count = subprocess.run(
            [sys.executable, str(ENGINE_IDS_PY), "--count"],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(count.stdout.strip(), "16")
        tsv = subprocess.run(
            [sys.executable, str(ENGINE_IDS_PY), "--tsv"],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(tsv.returncode, 0, tsv.stderr)
        self.assertEqual(
            [row["id"] for row in engine_ids.parse_manifest(tsv.stdout)], PLUGIN_IDS
        )

    def test_manifest_drift_is_detected_when_an_engine_is_missing(self):
        with tempfile.TemporaryDirectory() as td:
            stale = Path(td) / "engine_ids.txt"
            lines = [
                line for line in MANIFEST.read_text(encoding="utf-8").splitlines()
                if not line.startswith("metasploit\t")
            ]
            stale.write_text("\n".join(lines) + "\n", encoding="utf-8")
            problems = engine_ids.drift(path=stale)
            self.assertTrue(any("metasploit" in problem for problem in problems), problems)
            check = subprocess.run(
                [sys.executable, str(ENGINE_IDS_PY), "--check", "--manifest", str(stale)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(check.returncode, 1)
            self.assertIn("metasploit", check.stderr)

    def test_preflight_engine_ids_prefer_the_live_plugin_when_manifest_drifts(self):
        with tempfile.TemporaryDirectory() as td:
            stale = Path(td) / "engine_ids.txt"
            lines = [
                line for line in MANIFEST.read_text(encoding="utf-8").splitlines()
                if not line.startswith("metasploit\t")
            ]
            stale.write_text("\n".join(lines) + "\n", encoding="utf-8")
            original = preflight.engine_ids.MANIFEST_PATH
            preflight.engine_ids.MANIFEST_PATH = stale
            try:
                self.assertEqual(preflight.engine_ids_list(), PLUGIN_IDS)
                self.assertTrue(
                    any("metasploit" in problem for problem in preflight.engine_drift()),
                    preflight.engine_drift(),
                )
                self.assertEqual(
                    [entry["name"] for entry in preflight._engine_table()], PLUGIN_IDS
                )
            finally:
                preflight.engine_ids.MANIFEST_PATH = original

    def test_preflight_engine_table_matches_capture_engines(self):
        self.assertEqual(
            [meta["name"] for meta in preflight.ENGINE_TABLE], PLUGIN_IDS
        )
        self.assertEqual(
            [entry["name"] for entry in preflight._engine_table()], PLUGIN_IDS
        )
        self.assertEqual(preflight.engine_ids_list(), PLUGIN_IDS)
        self.assertEqual(preflight.engine_drift(), [])
        self.assertEqual(len(preflight.ENGINE_TABLE), EXPECTED_ENGINE_COUNT)

    def test_preflight_cli_list_engines_and_json_report_agree(self):
        listing = subprocess.run(
            [sys.executable, str(PREFLIGHT), "--list-engines"],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(listing.returncode, 0, listing.stderr)
        self.assertEqual(listing.stdout.splitlines(), PLUGIN_IDS)
        report = subprocess.run(
            [sys.executable, str(PREFLIGHT), "--json", "--no-report",
             "--config", str(Path(tempfile.gettempdir()) / "loki-no-such-config.toml")],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(report.returncode, 0, report.stderr)
        data = json.loads(report.stdout)
        self.assertEqual(data["summary"]["engines"], 16)
        self.assertEqual(data["engine_names"], PLUGIN_IDS)
        self.assertEqual(data["engine_ids"], PLUGIN_IDS)
        self.assertEqual(data["engine_drift"], [])
        self.assertEqual(len(data["engines"]), 16)

    def test_python_sources_compile(self):
        import py_compile

        for path in (ENGINE_IDS_PY, PREFLIGHT, ROOT / "web_ui.py"):
            with tempfile.TemporaryDirectory() as td:
                py_compile.compile(str(path), cfile=str(Path(td) / "out.pyc"), doraise=True)


# ---------------------------------------------------------------------------
# Shell scripts: parity, strict mode, manifest single-source
# ---------------------------------------------------------------------------


@unittest.skipUnless(BASH, "bash is required to run the provisioning scripts")
class ShellScriptParityTests(unittest.TestCase):
    def test_bash_syntax_is_clean_for_both_scripts(self):
        for script in (INSTALL_SCRIPT, PROVISION_SCRIPT):
            proc = subprocess.run(
                [BASH, "-n", str(script)], capture_output=True, text=True, timeout=30
            )
            self.assertEqual(proc.returncode, 0, f"{script.name}: {proc.stderr}")

    def test_both_scripts_run_under_strict_mode(self):
        for script in (INSTALL_SCRIPT, PROVISION_SCRIPT):
            text = script.read_text(encoding="utf-8")
            self.assertIn("set -euo pipefail", text, script.name)

    def test_install_script_list_engines_matches_capture_engines(self):
        proc = subprocess.run(
            [BASH, str(INSTALL_SCRIPT), "--list-engines"],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), PLUGIN_IDS)

    def test_provision_script_list_engines_matches_capture_engines(self):
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ)
            env["LOKI_STATE_DIR"] = Path(td, "state").as_posix()
            proc = subprocess.run(
                [BASH, str(PROVISION_SCRIPT), "--list-engines"],
                capture_output=True, text=True, timeout=60, env=env,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.splitlines(), PLUGIN_IDS)
            # --list-engines answers from the manifest without writing state.
            self.assertFalse(Path(td, "state").exists())

    def test_scripts_read_the_manifest_instead_of_a_hardcoded_list(self):
        for script in (INSTALL_SCRIPT, PROVISION_SCRIPT):
            text = script.read_text(encoding="utf-8")
            self.assertIn("engine_ids.txt", text, script.name)
            self.assertIn("engine_ids.py", text, script.name)
        with tempfile.TemporaryDirectory() as td:
            fake = Path(td) / "engine_ids.txt"
            rows = MANIFEST.read_text(encoding="utf-8").rstrip("\n").splitlines()
            rows.append("phantom_engine\tphantombin\tdaemon\tnative")
            fake.write_text("\n".join(rows) + "\n", encoding="utf-8")
            env = dict(os.environ)
            env["LOKI_ENGINE_IDS"] = fake.as_posix()
            for script in (INSTALL_SCRIPT, PROVISION_SCRIPT):
                proc = subprocess.run(
                    [BASH, str(script), "--list-engines"],
                    capture_output=True, text=True, timeout=60, env=env,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stdout.splitlines(), PLUGIN_IDS + ["phantom_engine"])

    def test_every_consumer_agrees_on_the_same_15_engine_ids(self):
        install = subprocess.run(
            [BASH, str(INSTALL_SCRIPT), "--list-engines"],
            capture_output=True, text=True, timeout=60,
        )
        provision = subprocess.run(
            [BASH, str(PROVISION_SCRIPT), "--list-engines"],
            capture_output=True, text=True, timeout=60,
        )
        preflight_ids = subprocess.run(
            [sys.executable, str(PREFLIGHT), "--list-engines"],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(install.stdout.splitlines(), PLUGIN_IDS)
        self.assertEqual(provision.stdout.splitlines(), PLUGIN_IDS)
        self.assertEqual(preflight_ids.stdout.splitlines(), PLUGIN_IDS)
        self.assertEqual(web_ui._engine_ids(), PLUGIN_IDS)
        self.assertEqual(len(PLUGIN_IDS), 16)

    def test_scripts_carry_the_same_rapid7_guards(self):
        for script in (INSTALL_SCRIPT, PROVISION_SCRIPT):
            text = script.read_text(encoding="utf-8")
            self.assertIn(RAPID7_MSFUPDATE_URL, text, script.name)
            self.assertIn("aarch64|arm64|armhf", text, script.name)
            self.assertIn("install_deb", text, script.name)
            self.assertIn("downloads.metasploit.com", text, script.name)
            self.assertIn("gnupg", text, script.name)
        provision_text = PROVISION_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("MSF_TIMEOUT", provision_text)
        self.assertIn("INVOCATION_ID", provision_text)
        self.assertIn("--no-msf", provision_text)
        self.assertIn("MSF_MIN_BUDGET", provision_text)


# ---------------------------------------------------------------------------
# Web UI fix-command catalog parity
# ---------------------------------------------------------------------------


class WebFixCommandParityTests(unittest.TestCase):
    def test_engine_specs_come_from_capture_engines_and_count_15(self):
        specs = web_ui._engine_specs()
        self.assertEqual(list(specs), PLUGIN_IDS)
        self.assertEqual(len(specs), EXPECTED_ENGINE_COUNT)
        for spec in PLUGIN_ENGINES:
            row = specs[spec.name]
            self.assertEqual(row["binaries"], list(spec.binaries), spec.name)
            self.assertEqual(row["mode"], spec.mode, spec.name)
            self.assertEqual(row["kind"], getattr(spec, "kind", "native"), spec.name)
            self.assertEqual(row["fix_cmd"], spec.fix_cmd, spec.name)

    def test_fix_catalog_has_a_nonblank_command_for_every_engine_id(self):
        catalog = web_ui._engine_fix_catalog()
        self.assertEqual(list(catalog), PLUGIN_IDS)
        self.assertEqual(len(catalog), EXPECTED_ENGINE_COUNT)
        for name, command in catalog.items():
            self.assertTrue(command.strip(), name)
            self.assertNotIn("missing", command.lower(), name)
            self.assertNotIn("unconfigured", command.lower(), name)

    def test_metasploit_fix_command_is_derived_from_capture_engines(self):
        self.assertNotIn("metasploit", web_ui._FIXED_INSTALL_COMMANDS)
        spec = next(spec for spec in PLUGIN_ENGINES if spec.name == "metasploit")
        expected = spec.fix_cmd.split(" (or ", 1)[0].strip()
        self.assertIn("msfupdate.erb", expected)
        self.assertEqual(web_ui._engine_fix_catalog()["metasploit"], expected)
        row = web_ui._engine_tool_row("metasploit", {"status": "missing"})
        self.assertEqual(row["fix"], expected)
        degraded = web_ui._engine_tool_row("metasploit", {"status": "degraded"})
        self.assertIn("msfupdate.erb", degraded["fix"])

    def test_override_and_category_keys_are_all_real_engine_ids(self):
        known = set(PLUGIN_IDS)
        self.assertTrue(set(web_ui._FIXED_INSTALL_COMMANDS) <= known)
        self.assertTrue(set(web_ui._OPTIONAL_FIXES) <= known)
        self.assertTrue(set(web_ui._OPTIONAL_ENGINES) <= known)
        self.assertTrue(set(web_ui._HW_ENGINES) <= known)
        self.assertTrue(set(web_ui._optional_engine_ids()) <= known)
        self.assertTrue(set(web_ui._hardware_engine_ids()) <= known)
        self.assertEqual(
            set(web_ui._optional_engine_ids()),
            {spec.name for spec in PLUGIN_ENGINES
             if getattr(spec, "kind", "native") == "cloud-optional"},
        )
        self.assertEqual(set(web_ui._hardware_engine_ids()), {"marauder"})

    def test_every_engine_row_for_missing_status_carries_its_fix_command(self):
        catalog = web_ui._engine_fix_catalog()
        for name in PLUGIN_IDS:
            row = web_ui._engine_tool_row(name, {"status": "missing"})
            expected_state = "HW" if name == "marauder" else "FALLBACK"
            self.assertEqual(row["state"], expected_state, name)
            self.assertEqual(row["fix"], catalog[name], name)
            self.assertTrue(row["fix"].strip(), name)
        for name in PLUGIN_IDS:
            row = web_ui._engine_tool_row(name, {"status": "degraded"})
            self.assertTrue(row["fix"].strip(), name)


# ---------------------------------------------------------------------------
# Web UI /api/state pet + pages and POST /api/pet/{feed,play}
# ---------------------------------------------------------------------------


class PetStateApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.config = Path(self._tmp.name) / "config.toml"
        self.config.write_text("enabled = true\n", encoding="utf-8")
        self.shared = {
            "pet": {"name": "Loki", "hunger": 42, "happiness": 7},
            "pages": ["scene", "stats", "tools"],
        }
        self.ui = web_ui.ConfigWebUI(
            self.config, host="127.0.0.1", port=0, shared_state=self.shared
        )
        self.ui.start()
        self.addCleanup(self.ui.stop)
        self.base = f"http://127.0.0.1:{self.ui.port}"

    def _get_state(self):
        with urlopen(self.base + "/api/state") as response:
            self.assertEqual(response.status, 200)
            return json.loads(response.read().decode("utf-8"))

    def _post(self, path):
        request = Request(self.base + path, data=b"", method="POST")
        with urlopen(request) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def test_api_state_exposes_shared_pet_and_pages(self):
        payload = self._get_state()
        self.assertEqual(payload["pet"], {"name": "Loki", "hunger": 42, "happiness": 7})
        self.assertEqual(payload["pages"], ["scene", "stats", "tools"])
        self.assertEqual(payload["pet_actions"], [])
        self.assertEqual(payload["pet_actions_queue"], [])

    def test_api_state_falls_back_to_ui_pages_and_empty_pet(self):
        self.shared.clear()
        self.shared["ui"] = {"pages": ["scene", "stats"]}
        payload = self._get_state()
        self.assertEqual(payload["pet"], {})
        self.assertEqual(payload["pages"], ["scene", "stats"])
        self.assertEqual(payload["pet_actions"], [])

    def test_post_pet_feed_and_play_append_timestamped_actions(self):
        before = time.time()
        status, fed = self._post("/api/pet/feed")
        self.assertEqual(status, 200)
        self.assertTrue(fed["ok"])
        self.assertEqual(fed["action"], "feed")
        self.assertIsInstance(fed["ts"], (int, float))
        status, played = self._post("/api/pet/play")
        self.assertEqual(status, 200)
        self.assertEqual(played["action"], "play")
        after = time.time()
        for store in ("pet_actions", "pet_actions_queue"):
            actions = self.shared[store]
            self.assertEqual([item["action"] for item in actions], ["feed", "play"], store)
            for item, response in zip(actions, (fed, played)):
                self.assertEqual(set(item), {"action", "ts"})
                self.assertLessEqual(before - 1, item["ts"])
                self.assertLessEqual(item["ts"], after + 1)
                self.assertEqual(item["ts"], response["ts"])
        payload = self._get_state()
        self.assertEqual(payload["pet_actions"], self.shared["pet_actions"])
        self.assertEqual(payload["pet_actions_queue"], self.shared["pet_actions_queue"])
        self.assertEqual(payload["pet"]["name"], "Loki")

    def test_pet_actions_noop_safe_when_shared_state_is_missing(self):
        self.ui.shared_state = None
        entry = self.ui.record_pet_action("feed")
        self.assertEqual(entry["action"], "feed")
        self.assertIsInstance(entry["ts"], float)
        status, payload = self._post("/api/pet/play")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["action"], "play")
        self.assertIsInstance(payload["ts"], float)

    def test_record_pet_action_keeps_non_list_pet_actions_and_uses_queue(self):
        # main.py may put a plugin state dict at shared_state["pet_actions"];
        # the action must go to the persistent queue without clobbering it.
        self.shared["pet_actions"] = {"hunger": 42}
        status, payload = self._post("/api/pet/play")
        self.assertEqual(status, 200)
        self.assertEqual(self.shared["pet_actions"], {"hunger": 42})
        queue = self.shared["pet_actions_queue"]
        self.assertEqual(len(queue), 1)
        self.assertEqual(queue[0]["action"], "play")
        self.assertEqual(queue[0]["ts"], payload["ts"])
        state = self._get_state()
        self.assertEqual(state["pet_actions"], queue)
        self.assertEqual(state["pet_actions_queue"], queue)

    def test_pet_post_unknown_path_is_404(self):
        request = Request(self.base + "/api/pet/bogus", data=b"", method="POST")
        with self.assertRaises(HTTPError) as caught:
            urlopen(request)
        self.assertEqual(caught.exception.code, 404)
        caught.exception.close()

    def test_api_state_and_stats_pass_through_ui_tiles_and_buttons(self):
        tiles = [
            {"id": "tile-1", "title": "Feed", "tag": "pet", "x": 4, "y": 8,
             "w": 60, "h": 20, "col": [1, 2, 3], "row": 0, "cols": 3, "rows": 2,
             "page": "scene", "lines": ["hunger 42"], "text": "FEED"},
        ]
        buttons = {"feed": [4, 8, 64, 28], "play": [68, 8, 128, 28]}
        self.shared["ui"] = {"pages": ["scene", "stats", "tools"], "tiles": tiles, "buttons": buttons}
        payload = self._get_state()
        self.assertEqual(payload["ui"]["tiles"], tiles)
        self.assertEqual(payload["ui"]["buttons"], buttons)
        stats = self.ui._stats_snapshot()
        self.assertEqual(stats["ui"]["tiles"], tiles)
        self.assertEqual(stats["ui"]["buttons"], buttons)

    def test_api_state_and_stats_pass_through_companion_and_control_keys(self):
        control_buttons = {"scan": [10, 270, 48, 288], "msf": [52, 270, 90, 288]}
        controls = [
            {"id": "scan", "label": "Scan", "short": "SCAN", "enabled": True,
             "active": True, "drawn": True},
        ]
        companion = {
            "id": "ember", "name": "Ember", "role": "Hoard Keeper",
            "line": "Ooh, shiny!", "speaking": True, "level": 2, "useful": 3,
            "brain": {"actor": "runner", "updates": 12},
            "actors": [{"id": "runner", "name": "runner", "weight": 0.7, "top": True}],
            "actor_count": 4,
            "status": "Ooh, shiny!", "reaction": "",
            "nameplate": [300, 278, 476, 296], "bubble": [310, 259, 476, 274],
            "dots": [{"id": "runner", "x": 460, "y": 253, "r": 3, "top": True}],
            "dragon_bbox": [110, 60, 370, 300], "dragon_anim": "idle",
        }
        control_action = {"id": "scan", "ok": True, "message": "SCAN sent"}
        self.shared["ui"] = {
            "pages": ["scene", "brain", "tools", "krawl"],
            "control_buttons": control_buttons,
            "controls": controls,
            "companion": companion,
            "control_action": control_action,
        }
        payload = self._get_state()
        ui = payload["ui"]
        self.assertEqual(ui["control_buttons"], control_buttons)
        self.assertEqual(ui["controls"], controls)
        self.assertEqual(ui["companion"], companion)
        self.assertEqual(ui["control_action"], control_action)
        stats = self.ui._stats_snapshot()
        self.assertEqual(stats["ui"]["control_buttons"], control_buttons)
        self.assertEqual(stats["ui"]["controls"], controls)
        self.assertEqual(stats["ui"]["companion"], companion)
        self.assertEqual(stats["ui"]["control_action"], control_action)

    def test_api_state_ui_defaults_for_missing_or_malformed_scene_overlay(self):
        self.shared["ui"] = {
            "pages": ["scene"],
            "control_buttons": "junk",
            "controls": ["junk", None, {"id": "scan", "label": "Scan"}],
            "companion": "junk",
            "control_action": [],
        }
        payload = self._get_state()
        ui = payload["ui"]
        self.assertEqual(ui["control_buttons"], {})
        self.assertEqual(ui["controls"], [{"id": "scan", "label": "Scan"}])
        self.assertIsNone(ui["companion"])
        self.assertIsNone(ui["control_action"])
        stats = self.ui._stats_snapshot()
        self.assertEqual(stats["ui"]["control_buttons"], {})
        self.assertEqual(stats["ui"]["controls"], [{"id": "scan", "label": "Scan"}])
        self.assertIsNone(stats["ui"]["companion"])
        self.assertIsNone(stats["ui"]["control_action"])
        # No ui block at all: the stats snapshot caches the last good block,
        # so check a fresh server has the same safe defaults.
        fresh = web_ui.ConfigWebUI(
            self.config, host="127.0.0.1", port=0, shared_state={}
        )
        fresh_stats_ui = fresh._stats_snapshot()["ui"]
        self.assertEqual(fresh_stats_ui["control_buttons"], {})
        self.assertEqual(fresh_stats_ui["controls"], [])
        self.assertIsNone(fresh_stats_ui["companion"])
        self.assertIsNone(fresh_stats_ui["control_action"])

    def test_record_pet_action_initialises_both_lists(self):
        self.shared.pop("pet_actions", None)
        self.shared.pop("pet_actions_queue", None)
        entry = self.ui.record_pet_action("feed")
        self.assertEqual(entry, {"action": "feed", "ts": entry["ts"]})
        self.assertEqual(self.shared["pet_actions"], [entry])
        self.assertEqual(self.shared["pet_actions_queue"], [entry])


# ---------------------------------------------------------------------------
# Shell harness: stubbed PATH so scripts never touch the network or host apt
# ---------------------------------------------------------------------------

CORE_UTILITIES = (
    "awk", "bash", "cat", "chmod", "cp", "cut", "date", "dirname", "env",
    "find", "grep", "head", "id", "install", "ln", "ls", "mkdir", "mktemp",
    "nproc", "rm", "sed", "tee", "timeout", "tr", "uname",
)

ALL_ENGINE_BINS = (
    "bettercap", "kismet", "wifite", "airgeddon",
    "airodump-ng", "msfconsole", "mimikatz", "gpspipe", "hcxpcapngtool", "hashcat",
    "h4x-tools",
)
ALL_EXTRA_BINS = ("gpsd", "iw", "aircrack-ng", "airmon-ng", "reaver", "pixiewps")

APT_GET_STUB = """#!/bin/sh
echo "apt-get $DEBIAN_FRONTEND $*" >> "$LOKI_TEST_LOG"
if [ -n "${LOKI_TEST_APT_FAIL:-}" ]; then exit 100; fi
seen=0
for a in "$@"; do
  case "$a" in
    install) seen=1 ;;
    update)
      : > "$LOKI_APT_LISTS_READY"
      if [ -n "${LOKI_APT_LISTS_DIR:-}" ]; then
        mkdir -p "$LOKI_APT_LISTS_DIR" 2>/dev/null || true
        : > "$LOKI_APT_LISTS_DIR/update_Packages" 2>/dev/null || true
      fi
      ;;
    -*) ;;
    *)
      if [ "$seen" = "1" ]; then
        echo "$a" >> "$LOKI_DPKG_STATE"
        if [ "$a" = "metasploit-framework" ] && [ -n "${LOKI_TEST_KALI:-}" ] && [ -n "${LOKI_BIN_DIR:-}" ]; then
          printf '#!/bin/sh\\nexit 0\\n' > "$LOKI_BIN_DIR/msfconsole"
          chmod +x "$LOKI_BIN_DIR/msfconsole"
          printf '@echo off\\r\\nexit /b 0\\r\\n' > "$LOKI_BIN_DIR/msfconsole.cmd"
        fi
        if [ "$a" = "gnupg" ] && [ -n "${LOKI_BIN_DIR:-}" ]; then
          printf '#!/bin/sh\\nexit 0\\n' > "$LOKI_BIN_DIR/gpg"
          chmod +x "$LOKI_BIN_DIR/gpg"
          printf '@echo off\\r\\nexit /b 0\\r\\n' > "$LOKI_BIN_DIR/gpg.cmd"
        fi
      fi
      ;;
  esac
done
exit 0
"""

DPKG_QUERY_STUB = """#!/bin/sh
echo "dpkg-query $*" >> "$LOKI_TEST_LOG"
pkg=""
for a in "$@"; do pkg="$a"; done
if [ -f "$LOKI_DPKG_STATE" ] && grep -qx "$pkg" "$LOKI_DPKG_STATE" 2>/dev/null; then
  printf 'install ok installed'
  exit 0
fi
exit 1
"""

APT_CACHE_STUB = """#!/bin/sh
echo "apt-cache $*" >> "$LOKI_TEST_LOG"
# LOKI_TEST_LISTS_FRESH models a fresh image: apt-get update has not run yet,
# so no candidate is known until the apt-get stub touches the ready marker.
lists_ok=1
if [ -n "${LOKI_TEST_LISTS_FRESH:-}" ] && [ ! -f "$LOKI_APT_LISTS_READY" ]; then lists_ok=0; fi
if [ "$1" = "policy" ]; then
  case "$2" in
    metasploit-framework)
      if [ -n "${LOKI_TEST_KALI:-}" ] && [ "$lists_ok" = "1" ]; then echo "  Candidate: 6.4.0-1kali1"; fi ;;
    kismet)
      if [ -n "${LOKI_TEST_KISMET:-}" ] && [ "$lists_ok" = "1" ]; then echo "  Candidate: 2024.02-1"; fi ;;
  esac
fi
exit 0
"""

GIT_STUB = """#!/bin/sh
echo "git $*" >> "$LOKI_TEST_LOG"
exit 1
"""

CURL_STUB = """#!/bin/sh
echo "curl $*" >> "$LOKI_TEST_LOG"
if [ -n "${LOKI_TEST_CURL_FAIL:-}" ]; then exit 22; fi
out=""; prev=""
for a in "$@"; do
  if [ "$prev" = "-o" ]; then out="$a"; fi
  prev="$a"
done
if [ -n "$out" ] && [ -n "${LOKI_TEST_MSF_PAYLOAD:-}" ]; then
  cp "$LOKI_TEST_MSF_PAYLOAD" "$out"
fi
exit 0
"""

SUDO_STUB = """#!/bin/sh
echo "sudo $*" >> "$LOKI_TEST_LOG"
if [ "$1" = "-n" ]; then shift; fi
if [ "$1" = "true" ]; then exit 0; fi
exec "$@"
"""

# The real msfupdate.erb exits 1 when gpg is missing; mirror that so the
# harness fails if the scripts ever call the installer without gnupg.
MSF_PAYLOAD = """#!/bin/sh
# stand-in for msfupdate.erb: downloads.metasploit.com/.../apt + install_deb
if ! command -v gpg >/dev/null 2>&1; then
  echo "The 'gpg' command is required but was not found." >&2
  exit 1
fi
printf '#!/bin/sh\\nexit 0\\n' > "$LOKI_BIN_DIR/msfconsole"
chmod +x "$LOKI_BIN_DIR/msfconsole"
printf '@echo off\\r\\nexit /b 0\\r\\n' > "$LOKI_BIN_DIR/msfconsole.cmd"
exit 0
"""

# HTTP 200 page from a captive portal / proxy: not the installer. The touch
# line would run if anything executed the file, so tests can prove it did not.
CAPTIVE_PORTAL_PAYLOAD = """<!-- login required -->
touch "$LOKI_MSF_EXEC_MARKER"
<html><body>Sign in to Wi-Fi</body></html>
"""

# Logs the seconds argument the scripts hand to timeout, then runs the command.
TIMEOUT_STUB = """#!/bin/sh
if [ "$1" = "--version" ]; then echo "timeout (GNU coreutils) 9.1"; exit 0; fi
echo "timeout-stub $1" >> "$LOKI_TEST_LOG"
shift
exec "$@"
"""

RAPID7_MSFUPDATE_URL = (
    "https://raw.githubusercontent.com/rapid7/metasploit-omnibus/master/"
    "config/templates/metasploit-framework-wrappers/msfupdate.erb"
)
RAPID7_APT_RELEASE_URL = (
    "https://downloads.metasploit.com/data/releases/metasploit-framework/"
    "apt/dists/lucid/Release"
)


def _write_stub(bin_dir: Path, name: str, body: str) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    path = bin_dir / name
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _make_corebin(target: Path) -> Path:
    target.mkdir(parents=True, exist_ok=True)
    for name in CORE_UTILITIES:
        real = shutil.which(name)
        if not real:
            continue
        path = target / name
        path.write_text('#!/bin/sh\nexec "' + real + '" "$@"\n', encoding="utf-8")
        path.chmod(0o755)
    return target


def _write_engine_config(path: Path) -> Path:
    path.write_text(
        "[plugins.capture_engines]\n"
        "enabled = true\n"
        'iface = "wlan1"\n'
        "gpsd_port = 9\n"
        "\n"
        "[plugins.capture_engines.engines.wpa_sec]\n"
        'api_key = "key-123"\n'
        "\n"
        "[plugins.capture_engines.engines.onlinehashcrack]\n"
        'email = "loki@example.test"\n'
        "\n"
        "[plugins.capture_engines.engines.marauder]\n"
        'port = "/dev/ttyUSB0"\n',
        encoding="utf-8",
    )
    return path


@unittest.skipUnless(BASH, "bash is required to run tools/provision_engines.sh")
class ProvisioningHarnessTests(unittest.TestCase):
    """Run both installers offline against stub binaries and a dpkg state file."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.corebin = _make_corebin(self.root / "corebin")
        self.stubbin = self.root / "stubbin"
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.src_dir = self.root / "src"
        self.opt_dir = self.root / "opt"
        self.state_dir = self.root / "state"
        self.log = self.root / "calls.log"
        self.dpkg_state = self.root / "dpkg-installed.txt"
        self.payload = self.root / "msfinstall.payload"
        self.payload.write_text(MSF_PAYLOAD, encoding="utf-8")
        self.config = _write_engine_config(self.root / "config.toml")
        # apt already has package lists unless a test points at an empty dir
        self.apt_lists = self.root / "apt-lists"
        self.apt_lists.mkdir()
        (self.apt_lists / "trixie_Packages").write_text("", encoding="utf-8")

        self.home = self.root / "home"
        self.home.mkdir()
        _write_stub(self.stubbin, "apt-get", APT_GET_STUB)
        _write_stub(self.stubbin, "dpkg-query", DPKG_QUERY_STUB)
        _write_stub(self.stubbin, "apt-cache", APT_CACHE_STUB)
        _write_stub(self.stubbin, "git", GIT_STUB)
        _write_stub(self.stubbin, "curl", CURL_STUB)
        _write_stub(self.stubbin, "sudo", SUDO_STUB)
        _write_stub(
            self.stubbin, "python3",
            '#!/bin/sh\nexec "' + sys.executable.replace("\\", "/") + '" "$@"\n',
        )

    def add_tools(self, names=ALL_ENGINE_BINS, extra=ALL_EXTRA_BINS):
        for name in list(names) + list(extra):
            _write_stub(self.stubbin, name, "#!/bin/sh\nexit 0\n")
            if os.name == "nt":
                # Windows Python's shutil.which (preflight) resolves PATHEXT.
                _write_stub(self.stubbin, name + ".cmd", "@echo off\r\nexit /b 0\r\n")
        # Hardware-only engine: present so preflight can report 16/16 ready.
        _write_stub(self.stubbin, "marauder", "#!/bin/sh\nexit 0\n")
        if os.name == "nt":
            _write_stub(self.stubbin, "marauder.cmd", "@echo off\r\nexit /b 0\r\n")

    def env(self, extra_path=(), env_extra=None):
        # Relative paths inside the temp cwd keep Git Bash PATH entries valid
        # on Windows (C:/... would split at the drive colon) while Python
        # resolves the same relative paths natively.
        env = os.environ.copy()
        parts = [self.stubbin.as_posix(), self.corebin.as_posix(), self.bin_dir.as_posix()]
        parts.extend(extra_path)
        env.update({
            "PATH": os.pathsep.join(parts),
            "HOME": "home",
            "LOKI_BIN_DIR": "bin",
            "LOKI_SRC_ROOT": "src",
            "LOKI_OPT_DIR": "opt",
            "LOKI_STATE_DIR": "state",
            "LOKI_PREFLIGHT_REPORT": "state/preflight.json",
            "LOKI_CONFIG_PATH": "config.toml",
            "LOKI_INSTALL_REPORT": "install_report.json",
            "LOKI_APT_KEYRING_DIR": "keyrings",
            "LOKI_APT_SOURCES_DIR": "sources",
            "LOKI_OS_CODENAME": "trixie",
            "LOKI_TEST_LOG": "calls.log",
            "LOKI_DPKG_STATE": "dpkg-installed.txt",
            "LOKI_TEST_MSF_PAYLOAD": "msfinstall.payload",
            "LOKI_TEST_KISMET": "1",
            "LOKI_SKIP_PIP": "1",
            "LOKI_APT_LISTS_READY": "apt-lists-ready",
            "LOKI_APT_LISTS_DIR": "apt-lists",
        })
        env.pop("LOKI_PYTHON", None)
        for key in (
            "LOKI_TEST_KALI", "LOKI_TEST_CURL_FAIL", "LOKI_TEST_APT_FAIL",
            "LOKI_TEST_LISTS_FRESH", "LOKI_ENGINE_IDS", "LOKI_MSF_TIMEOUT",
            "LOKI_MSF_INSTALL", "INVOCATION_ID", "LOKI_BOOT",
        ):
            env.pop(key, None)
        if env_extra:
            env.update(env_extra)
        return env

    def run_install(self, *args, env_extra=None):
        return subprocess.run(
            [BASH, str(INSTALL_SCRIPT), *args],
            capture_output=True, text=True, timeout=120,
            env=self.env(env_extra=env_extra), cwd=str(self.root),
        )

    def run_provision(self, *args, env_extra=None):
        return subprocess.run(
            [BASH, str(PROVISION_SCRIPT), *args],
            capture_output=True, text=True, timeout=120,
            env=self.env(env_extra=env_extra), cwd=str(self.root),
        )

    def log_lines(self):
        if not self.log.exists():
            return []
        return self.log.read_text(encoding="utf-8").splitlines()

    def install_report(self):
        return json.loads((self.root / "install_report.json").read_text(encoding="utf-8"))

    def preflight_report(self):
        return json.loads((self.state_dir / "preflight.json").read_text(encoding="utf-8"))

    # -- install_capture_engines.sh ----------------------------------------

    def test_install_auto_run_records_15_engines_and_rerun_is_noop(self):
        self.add_tools()
        first = self.run_install("--auto", "--quiet")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        report = self.install_report()
        self.assertEqual(report["engines"], PLUGIN_IDS)
        self.assertEqual(len(report["engines"]), 16)
        self.assertIn("bettercap", report["installed"])
        self.assertIn("msfconsole", report["installed"])
        self.assertIn("gpspipe", report["installed"])
        self.assertEqual(report["fallback"], [])
        lines = self.log_lines()
        apt_installs = [line for line in lines if line.startswith("apt-get") and " install " in line]
        self.assertTrue(apt_installs, lines)
        self.assertFalse(
            any("metasploit-framework" in line.split() for line in apt_installs), apt_installs
        )
        # --auto skips the Rapid7 download and all git clones when bins exist.
        self.assertFalse(any(line.startswith("curl ") for line in lines), lines)
        self.assertFalse(any(line.startswith("git ") for line in lines), lines)

        before = len(self.log_lines())
        second = self.run_install("--auto", "--quiet")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        new_lines = self.log_lines()[before:]
        self.assertFalse(any(line.startswith(("apt-get", "curl ", "git ")) for line in new_lines), new_lines)
        self.assertEqual(self.install_report()["installed"], report["installed"])

    def test_mimikatz_missing_falls_back_and_pypykatz_satisfies_the_engine(self):
        # Debian/Pi OS has no apt mimikatz: with the pip step skipped the
        # installer records it as a fallback (exit 0) ...
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "mimikatz"])
        res = self.run_install("--auto", "--quiet")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        report = self.install_report()
        self.assertIn("mimikatz", report["fallback"])
        self.assertNotIn("mimikatz", report["installed"])
        self.assertFalse(
            any("mimikatz" in line.split() for line in self.log_lines()
                if line.startswith("apt-get") and " install " in line),
            self.log_lines(),
        )
        # ... and pypykatz (the pip fallback) is an accepted mimikatz binary:
        # provision no longer lists it as missing and preflight reports ok.
        _write_stub(self.stubbin, "pypykatz", "#!/bin/sh\nexit 0\n")
        if os.name == "nt":
            _write_stub(self.stubbin, "pypykatz.cmd", "@echo off\r\nexit /b 0\r\n")
        prov = self.run_provision("--no-git", "--no-pip", "--quiet")
        self.assertEqual(prov.returncode, 0, prov.stdout + prov.stderr)
        self.assertIn("preflight: 16/16 engines ready", prov.stdout)
        pre = self.preflight_report()
        by_name = {entry["name"]: entry for entry in pre["engines"]}
        self.assertEqual(by_name["mimikatz"]["status"], "ok")
        self.assertEqual(by_name["mimikatz"]["binary"], "pypykatz")
        self.assertNotIn("mimikatz", pre["missing"])

    def _mimikatz_clone(self, exe="x64/mimikatz.exe"):
        clone = self.root / "loki" / "mimikatz"
        (clone / "mimikatz").mkdir(parents=True, exist_ok=True)
        (clone / "mimikatz.sln").write_text("sln", encoding="utf-8")
        (clone / "mimikatz" / "mimikatz.c").write_text("src", encoding="utf-8")
        (clone / ".git").mkdir(exist_ok=True)
        (clone / ".git" / "config").write_text(
            '[remote "origin"]\n\turl = https://github.com/gentilkiwi/mimikatz.git\n',
            encoding="utf-8",
        )
        if exe:
            path = clone / exe
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"MZ")
        return clone

    def _wine_stub(self):
        _write_stub(self.stubbin, "wine64", "#!/bin/sh\nexit 0\n")
        if os.name == "nt":
            _write_stub(self.stubbin, "wine64.cmd", "@echo off\r\nexit /b 0\r\n")

    def test_mimikatz_clone_with_exe_and_wine_becomes_the_mimikatz_binary(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "mimikatz"])
        clone = self._mimikatz_clone()
        self._wine_stub()
        env = {"LOKI_MIMIKATZ_CLONE": str(clone)}
        res = self.run_install("--auto", "--quiet", env_extra=env)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        wrapper = self.bin_dir / "mimikatz"
        self.assertTrue(wrapper.exists(), res.stdout)
        body = wrapper.read_text(encoding="utf-8", errors="replace")
        self.assertIn("wine64", body)
        self.assertIn("mimikatz.exe", body)
        self.assertIn("mimikatz", self.install_report()["installed"])
        self.assertNotIn("mimikatz", self.install_report()["fallback"])
        again = self.run_install("--auto", "--quiet", env_extra=env)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("mimikatz", self.install_report()["installed"])

    def test_provision_uses_the_mimikatz_clone_wrapper_and_preflight_sees_it(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "mimikatz"])
        clone = self._mimikatz_clone()
        self._wine_stub()
        env = {"LOKI_MIMIKATZ_CLONE": str(clone)}
        prov = self.run_provision("--no-git", "--no-pip", "--quiet", env_extra=env)
        self.assertEqual(prov.returncode, 0, prov.stdout + prov.stderr)
        self.assertTrue((self.bin_dir / "mimikatz").exists(), prov.stdout)
        self.assertIn("preflight: 16/16 engines ready", prov.stdout)
        pre = self.preflight_report()
        entry = {e["name"]: e for e in pre["engines"]}["mimikatz"]
        self.assertEqual(entry["status"], "ok")
        self.assertNotIn("mimikatz", pre["missing"])

    def _git_clone_stub(self):
        # git stub that really "clones" gentilkiwi/mimikatz (source only) into
        # $LOKI_TEST_GIT_CLONE_DIR so the auto-clone + tool line can be checked
        # without touching the checkout.
        _write_stub(
            self.stubbin, "git",
            "#!/bin/sh\n"
            "echo \"git $*\" >> \"$LOKI_TEST_LOG\"\n"
            "case \"$*\" in\n"
            "  *gentilkiwi/mimikatz*)\n"
            "    mkdir -p \"$LOKI_TEST_GIT_CLONE_DIR/mimikatz\" 2>/dev/null || exit 1\n"
            "    : > \"$LOKI_TEST_GIT_CLONE_DIR/mimikatz.sln\"\n"
            "    : > \"$LOKI_TEST_GIT_CLONE_DIR/mimikatz/mimikatz.c\"\n"
            "    ;;\n"
            "esac\n"
            "exit 0\n",
        )

    def test_mimikatz_clone_wrapper_body_and_tool_line_are_printed(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "mimikatz"])
        clone = self._mimikatz_clone()
        self._wine_stub()
        env = {"LOKI_MIMIKATZ_CLONE": str(clone)}
        res = self.run_install("--auto", env_extra=env)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        wrapper = self.bin_dir / "mimikatz"
        body = wrapper.read_text(encoding="utf-8")
        lines = body.splitlines()
        self.assertEqual(lines[0], "#!/bin/sh")
        self.assertTrue(lines[1].startswith('exec "'), body)
        self.assertIn("wine64", lines[1])
        self.assertIn("x64/mimikatz.exe", lines[1])
        self.assertTrue(lines[1].endswith('"$@"'), body)
        twin = self.bin_dir / "mimikatz-clone"
        self.assertTrue(twin.exists())
        self.assertEqual(twin.read_text(encoding="utf-8"), body)
        # the tool line names the clone, the exe, wine and where the wrapper went
        self.assertIn(
            "  [mimikatz] mimikatz clone " + str(clone) + " · x64/mimikatz.exe · wine -> ",
            res.stdout,
        )
        self.assertIn("[ok]       mimikatz ->", res.stdout)

    def test_provision_prints_the_mimikatz_tool_line_and_writes_the_wrapper(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "mimikatz"])
        clone = self._mimikatz_clone()
        self._wine_stub()
        env = {"LOKI_MIMIKATZ_CLONE": str(clone)}
        prov = self.run_provision("--no-git", "--no-pip", env_extra=env)
        self.assertEqual(prov.returncode, 0, prov.stdout + prov.stderr)
        self.assertIn(
            "[loki provision] mimikatz: mimikatz clone " + str(clone)
            + " · x64/mimikatz.exe · wine -> ",
            prov.stdout,
        )
        body = (self.bin_dir / "mimikatz").read_text(encoding="utf-8")
        self.assertIn('exec "', body)
        self.assertIn("x64/mimikatz.exe", body)

    def test_install_clones_mimikatz_into_the_target_then_wraps_it(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "mimikatz"])
        self._git_clone_stub()
        root = self.root / "loki"
        target = root / "mimikatz"
        env = {
            "LOKI_MIMIKATZ_CLONE": str(root),
            "LOKI_MIMIKATZ_TARGET": str(target),
            "LOKI_TEST_GIT_CLONE_DIR": str(target),
        }
        res = self.run_install(env_extra=env)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue((target / "mimikatz.sln").exists())
        self.assertTrue(
            any(line.startswith("git clone") and "gentilkiwi/mimikatz" in line
                and str(target) in line for line in self.log_lines()),
            self.log_lines(),
        )
        # source only so far: no wrapper, tool line says what is missing
        shown = str(root) + "/mimikatz"  # discovered as <clone root>/mimikatz
        self.assertFalse((self.bin_dir / "mimikatz").exists())
        self.assertIn("mimikatz clone " + shown + " · source only", res.stdout)
        self.assertIn("add x64/mimikatz.exe", res.stdout)
        # drop the release exe + wine: the next run writes the wrapper + tool line
        (target / "x64").mkdir(parents=True, exist_ok=True)
        (target / "x64" / "mimikatz.exe").write_bytes(b"MZ")
        self._wine_stub()
        again = self.run_install(env_extra=env)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertTrue((self.bin_dir / "mimikatz").exists(), again.stdout)
        self.assertIn("mimikatz clone " + shown + " · x64/mimikatz.exe · wine -> ",
                      again.stdout)
        self.assertIn("mimikatz", self.install_report()["installed"])
        # --auto (boot self-heal) reuses the wrapper but never re-clones
        auto = self.run_install("--auto", env_extra=env)
        self.assertEqual(auto.returncode, 0, auto.stdout + auto.stderr)
        self.assertIn("mimikatz", self.install_report()["installed"])

    def test_provision_clones_mimikatz_into_the_target_and_prints_the_tool_line(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "mimikatz"])
        self._git_clone_stub()
        root = self.root / "loki"
        target = root / "mimikatz"
        env = {
            "LOKI_MIMIKATZ_CLONE": str(root),
            "LOKI_MIMIKATZ_TARGET": str(target),
            "LOKI_TEST_GIT_CLONE_DIR": str(target),
        }
        prov = self.run_provision("--no-pip", env_extra=env)
        self.assertEqual(prov.returncode, 0, prov.stdout + prov.stderr)
        self.assertTrue((target / "mimikatz.sln").exists())
        self.assertTrue(
            any("gentilkiwi/mimikatz" in line for line in self.log_lines()), self.log_lines()
        )
        shown = str(root) + "/mimikatz"  # discovered as <clone root>/mimikatz
        self.assertIn("mimikatz clone " + shown + " · source only", prov.stdout)
        self.assertFalse((self.bin_dir / "mimikatz").exists())
        (target / "x64").mkdir(parents=True, exist_ok=True)
        (target / "x64" / "mimikatz.exe").write_bytes(b"MZ")
        self._wine_stub()
        again = self.run_provision("--force", "--no-git", "--no-pip", env_extra=env)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertTrue((self.bin_dir / "mimikatz").exists(), again.stdout)
        self.assertIn("mimikatz clone " + shown + " · x64/mimikatz.exe · wine -> ",
                      again.stdout)
        self.assertIn("preflight: 16/16 engines ready", again.stdout)

    def _git_clone_exclude_stub(self):
        # git stub: clones gentilkiwi/mimikatz (source only) and answers the
        # rev-parse probes mimikatz_git_exclude makes for the checkout top.
        _write_stub(
            self.stubbin, "git",
            "#!/bin/sh\n"
            "echo \"git $*\" >> \"$LOKI_TEST_LOG\"\n"
            "case \"$*\" in\n"
            "  *gentilkiwi/mimikatz*)\n"
            "    mkdir -p \"$LOKI_TEST_GIT_CLONE_DIR/mimikatz\" 2>/dev/null || exit 1\n"
            "    : > \"$LOKI_TEST_GIT_CLONE_DIR/mimikatz.sln\"\n"
            "    : > \"$LOKI_TEST_GIT_CLONE_DIR/mimikatz/mimikatz.c\"\n"
            "    ;;\n"
            "  *--show-toplevel*) echo \"$LOKI_TEST_GIT_TOP\" ;;\n"
            "  *--absolute-git-dir*) echo \"$LOKI_TEST_GIT_TOP/.git\" ;;\n"
            "esac\n"
            "exit 0\n",
        )

    def _git_exclude_env(self, name):
        top = self.root / name
        (top / ".git" / "info").mkdir(parents=True)
        exclude = top / ".git" / "info" / "exclude"
        exclude.write_text("# local excludes\n", encoding="utf-8")
        posix_top = subprocess.run(
            [BASH, "-c", 'cd "$1" && pwd', "x", str(top)],
            capture_output=True, text=True, timeout=30,
        ).stdout.strip()
        self.assertTrue(posix_top, "bash could not resolve the temp checkout path")
        target = top / "mimikatz"
        env = {
            "LOKI_MIMIKATZ_CLONE": str(top),
            "LOKI_MIMIKATZ_TARGET": str(target),
            "LOKI_TEST_GIT_CLONE_DIR": str(target),
            "LOKI_TEST_GIT_TOP": posix_top,
        }
        return env, exclude

    def test_auto_cloned_mimikatz_is_registered_in_the_checkouts_git_exclude(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "mimikatz"])
        self._git_clone_exclude_stub()
        env, exclude = self._git_exclude_env("loki")
        res = self.run_install(env_extra=env)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        lines = exclude.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines.count("/mimikatz/"), 1, lines)
        self.assertIn("# local excludes", lines)  # existing excludes are kept
        # provision registers its own auto-clone the same way
        env2, exclude2 = self._git_exclude_env("lokip")
        prov = self.run_provision("--no-pip", env_extra=env2)
        self.assertEqual(prov.returncode, 0, prov.stdout + prov.stderr)
        self.assertIn("/mimikatz/", exclude2.read_text(encoding="utf-8").splitlines())

    def test_mimikatz_clone_without_wine_or_exe_stays_a_fallback(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "mimikatz"])
        clone = self._mimikatz_clone(exe=None)
        env = {"LOKI_MIMIKATZ_CLONE": str(clone)}
        res = self.run_install("--auto", "--quiet", env_extra=env)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse((self.bin_dir / "mimikatz").exists())
        self.assertIn("mimikatz", self.install_report()["fallback"])
        (clone / "x64").mkdir()
        (clone / "x64" / "mimikatz.exe").write_bytes(b"MZ")
        again = self.run_install("--auto", "--quiet", env_extra=env)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertFalse((self.bin_dir / "mimikatz").exists())
        self.assertIn("mimikatz", self.install_report()["fallback"])

    def test_install_rapid7_path_is_guarded_offline_and_records_fallback(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "msfconsole"])
        res = self.run_install("--quiet", env_extra={"LOKI_TEST_CURL_FAIL": "1"})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        lines = self.log_lines()
        curl_lines = [line for line in lines if line.startswith("curl ")]
        self.assertTrue(any("msfupdate.erb" in line for line in curl_lines), lines)
        report = self.install_report()
        self.assertIn("msfconsole", report["fallback"])
        self.assertNotIn("msfconsole", report["installed"])

    def test_install_rapid7_installs_msfconsole_and_rerun_skips_download(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "msfconsole"])
        first = self.run_install("--quiet")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertTrue((self.bin_dir / "msfconsole").exists())
        report = self.install_report()
        self.assertIn("msfconsole", report["installed"])
        self.assertNotIn("msfconsole", report["fallback"])
        curl_count = sum(1 for line in self.log_lines() if line.startswith("curl "))
        self.assertEqual(curl_count, 1)
        second = self.run_install("--quiet")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(sum(1 for line in self.log_lines() if line.startswith("curl ")), 1)

    def test_install_uses_kali_apt_when_metasploit_framework_candidate_exists(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "msfconsole"])
        res = self.run_install("--quiet", env_extra={"LOKI_TEST_KALI": "1"})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        lines = self.log_lines()
        apt_installs = [line for line in lines if line.startswith("apt-get") and " install " in line]
        self.assertTrue(
            any("metasploit-framework" in line.split() for line in apt_installs), lines
        )
        self.assertFalse(any(line.startswith("curl ") for line in lines), lines)
        self.assertIn("msfconsole", self.install_report()["installed"])

    def test_install_rapid7_skipped_without_downloader_or_in_auto_mode(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "msfconsole"])
        (self.stubbin / "curl").unlink()
        res = self.run_install("--quiet")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("msfconsole", self.install_report()["fallback"])
        # --auto skips the Rapid7 download even with curl present.
        _write_stub(self.stubbin, "curl", CURL_STUB)
        auto = self.run_install("--auto", "--quiet")
        self.assertEqual(auto.returncode, 0, auto.stdout + auto.stderr)
        self.assertFalse(any(line.startswith("curl ") for line in self.log_lines()))

    # -- provision_engines.sh ----------------------------------------------

    def test_provision_rapid7_offline_records_missing_metasploit_and_exits_zero(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "msfconsole"])
        res = self.run_provision("--no-git", "--no-pip", env_extra={"LOKI_TEST_CURL_FAIL": "1"})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("Rapid7", res.stderr)
        lines = self.log_lines()
        curl_lines = [line for line in lines if line.startswith("curl ")]
        self.assertTrue(any("msfupdate.erb" in line for line in curl_lines), lines)
        apt_installs = [line for line in lines if line.startswith("apt-get") and " install " in line]
        self.assertFalse(
            any("metasploit-framework" in line.split() for line in apt_installs), apt_installs
        )
        report = self.preflight_report()
        self.assertEqual(report["summary"]["engines"], 16)
        by_name = {entry["name"]: entry for entry in report["engines"]}
        self.assertEqual(set(by_name), set(PLUGIN_IDS))
        self.assertEqual(by_name["metasploit"]["status"], "missing")
        self.assertIn("metasploit", report["missing"])
        self.assertEqual(report["engine_drift"], [])

    def test_provision_rapid7_installs_msfconsole_and_force_rerun_skips_it(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "msfconsole"])
        first = self.run_provision("--no-git", "--no-pip", "--quiet")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertTrue((self.bin_dir / "msfconsole").exists())
        report = self.preflight_report()
        by_name = {entry["name"]: entry for entry in report["engines"]}
        self.assertEqual(by_name["metasploit"]["status"], "ok")
        self.assertEqual(report["summary"]["ok"], 16)
        self.assertEqual(sum(1 for line in self.log_lines() if line.startswith("curl ")), 1)
        forced = self.run_provision("--force", "--no-git", "--no-pip", "--quiet")
        self.assertEqual(forced.returncode, 0, forced.stdout + forced.stderr)
        self.assertEqual(sum(1 for line in self.log_lines() if line.startswith("curl ")), 1)
        self.assertTrue(forced.stdout.strip().startswith("preflight:"), forced.stdout)
        self.assertEqual(len(forced.stdout.strip().splitlines()), 1, forced.stdout)

    def test_provision_kali_apt_installs_metasploit_without_rapid7_download(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "msfconsole"])
        res = self.run_provision(
            "--no-git", "--no-pip", "--quiet", env_extra={"LOKI_TEST_KALI": "1"}
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        lines = self.log_lines()
        apt_installs = [line for line in lines if line.startswith("apt-get") and " install " in line]
        self.assertTrue(
            any("metasploit-framework" in line.split() for line in apt_installs), lines
        )
        self.assertFalse(any(line.startswith("curl ") for line in lines), lines)
        self.assertTrue((self.bin_dir / "msfconsole").exists())
        report = self.preflight_report()
        by_name = {entry["name"]: entry for entry in report["engines"]}
        self.assertEqual(by_name["metasploit"]["status"], "ok")
        self.assertEqual(report["summary"]["ok"], 16)

    def test_provision_stamp_records_manifest_ids_and_rerun_is_noop(self):
        self.add_tools()
        res = self.run_provision("--no-git", "--no-pip", "--quiet")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(res.stdout.strip().startswith("preflight: 16/16 engines ready"), res.stdout)
        stamp = (self.state_dir / "provision.stamp").read_text(encoding="utf-8")
        self.assertIn("engines: " + " ".join(PLUGIN_IDS), stamp)
        before = len(self.log_lines())
        again = self.run_provision("--quiet")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual(len(again.stdout.strip().splitlines()), 1, again.stdout)
        self.assertFalse(
            any(line.startswith(("apt-get", "curl ", "git ")) for line in self.log_lines()[before:]),
            self.log_lines()[before:],
        )

    # -- fresh apt lists / Rapid7 guards -----------------------------------

    def test_install_rechecks_kali_candidate_after_apt_update_on_fresh_lists(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "msfconsole"])
        res = self.run_install(
            "--quiet",
            env_extra={
                "LOKI_TEST_KALI": "1", "LOKI_TEST_LISTS_FRESH": "1",
                "LOKI_APT_LISTS_DIR": "fresh-lists",
            },
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        lines = self.log_lines()
        self.assertTrue(
            any(line.startswith("apt-get") and " update " in f" {line} " for line in lines),
            lines,
        )
        installs = [line for line in lines if line.startswith("apt-get") and " install " in line]
        self.assertTrue(
            any("metasploit-framework" in line.split() for line in installs), lines
        )
        self.assertFalse(any(line.startswith("curl ") for line in lines), lines)
        self.assertIn("msfconsole", self.install_report()["installed"])

    def test_provision_rechecks_kali_candidate_after_apt_update_on_fresh_lists(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "msfconsole"])
        res = self.run_provision(
            "--no-git", "--no-pip", "--quiet",
            env_extra={
                "LOKI_TEST_KALI": "1", "LOKI_TEST_LISTS_FRESH": "1",
                "LOKI_APT_LISTS_DIR": "fresh-lists",
            },
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        lines = self.log_lines()
        installs = [line for line in lines if line.startswith("apt-get") and " install " in line]
        self.assertTrue(
            any("metasploit-framework" in line.split() for line in installs), lines
        )
        self.assertFalse(any(line.startswith("curl ") for line in lines), lines)
        report = self.preflight_report()
        by_name = {entry["name"]: entry for entry in report["engines"]}
        self.assertEqual(by_name["metasploit"]["status"], "ok")

    def test_install_rapid7_needs_gpg_and_apt_supplies_gnupg(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "msfconsole"])
        ok = self.run_install("--quiet")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        lines = self.log_lines()
        self.assertTrue(
            any(line.startswith("apt-get") and "gnupg" in line.split() for line in lines), lines
        )
        self.assertTrue((self.bin_dir / "gpg").exists())
        self.assertIn("msfconsole", self.install_report()["installed"])
        # gpg missing (gnupg could not be installed): the Rapid7 installer is
        # skipped instead of being run into its guaranteed gpg failure.
        for leftover in ("msfconsole", "msfconsole.cmd", "gpg", "gpg.cmd"):
            path = self.bin_dir / leftover
            if path.exists():
                path.unlink()
        before = len(self.log_lines())
        blocked = self.run_install("--quiet")
        self.assertEqual(blocked.returncode, 0, blocked.stdout + blocked.stderr)
        new_lines = self.log_lines()[before:]
        self.assertFalse(any(line.startswith("curl ") for line in new_lines), new_lines)
        self.assertIn("msfconsole", self.install_report()["fallback"])

    def test_provision_rapid7_needs_gpg_and_skips_without_it(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "msfconsole"])
        ok = self.run_provision("--no-git", "--no-pip", "--quiet")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertTrue((self.bin_dir / "gpg").exists())
        self.assertTrue((self.bin_dir / "msfconsole").exists())
        for leftover in ("msfconsole", "msfconsole.cmd", "gpg", "gpg.cmd"):
            path = self.bin_dir / leftover
            if path.exists():
                path.unlink()
        before = len(self.log_lines())
        blocked = self.run_provision("--force", "--no-git", "--no-pip", "--quiet")
        self.assertEqual(blocked.returncode, 0, blocked.stdout + blocked.stderr)
        new_lines = self.log_lines()[before:]
        self.assertFalse(any(line.startswith("curl ") for line in new_lines), new_lines)
        self.assertIn("gpg", blocked.stderr)
        report = self.preflight_report()
        by_name = {entry["name"]: entry for entry in report["engines"]}
        self.assertEqual(by_name["metasploit"]["status"], "missing")

    def test_install_captive_portal_page_is_not_executed(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "msfconsole"])
        self.payload.write_text(CAPTIVE_PORTAL_PAYLOAD, encoding="utf-8")
        res = self.run_install(env_extra={"LOKI_MSF_EXEC_MARKER": "exec-marker"})
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse((self.root / "exec-marker").exists())
        self.assertIn("not the Rapid7 installer", res.stdout)
        self.assertIn("msfconsole", self.install_report()["fallback"])

    def test_provision_captive_portal_page_is_not_executed(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "msfconsole"])
        self.payload.write_text(CAPTIVE_PORTAL_PAYLOAD, encoding="utf-8")
        res = self.run_provision(
            "--no-git", "--no-pip", "--quiet",
            env_extra={"LOKI_MSF_EXEC_MARKER": "exec-marker"},
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse((self.root / "exec-marker").exists())
        self.assertIn("not the Rapid7 installer", res.stderr)
        report = self.preflight_report()
        by_name = {entry["name"]: entry for entry in report["engines"]}
        self.assertEqual(by_name["metasploit"]["status"], "missing")

    def test_provision_no_msf_env_and_boot_budget_skip_the_rapid7_install(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "msfconsole"])
        flagged = self.run_provision("--no-msf", "--no-git", "--no-pip", "--quiet")
        self.assertEqual(flagged.returncode, 0, flagged.stdout + flagged.stderr)
        self.assertFalse(any(line.startswith("curl ") for line in self.log_lines()))
        disabled = self.run_provision(
            "--force", "--no-git", "--no-pip", "--quiet",
            env_extra={"LOKI_MSF_INSTALL": "0"},
        )
        self.assertEqual(disabled.returncode, 0, disabled.stdout + disabled.stderr)
        self.assertFalse(any(line.startswith("curl ") for line in self.log_lines()))
        tight = self.run_provision(
            "--force", "--no-git", "--no-pip", "--quiet",
            env_extra={"INVOCATION_ID": "boot-test", "LOKI_MSF_TIMEOUT": "30"},
        )
        self.assertEqual(tight.returncode, 0, tight.stdout + tight.stderr)
        self.assertFalse(any(line.startswith("curl ") for line in self.log_lines()))
        self.assertIn("budget", tight.stderr)

    def test_provision_rapid7_timeout_is_bounded_for_boot_and_manual_runs(self):
        self.add_tools(names=[n for n in ALL_ENGINE_BINS if n != "msfconsole"])
        _write_stub(self.stubbin, "timeout", TIMEOUT_STUB)
        manual = self.run_provision("--no-git", "--no-pip", "--quiet")
        self.assertEqual(manual.returncode, 0, manual.stdout + manual.stderr)
        manual_budgets = [
            int(line.split()[1]) for line in self.log_lines()
            if line.startswith("timeout-stub ")
        ]
        self.assertEqual(len(manual_budgets), 1, manual_budgets)
        self.assertTrue(850 < manual_budgets[0] <= 900, manual_budgets)
        (self.bin_dir / "msfconsole").unlink()
        if (self.bin_dir / "msfconsole.cmd").exists():
            (self.bin_dir / "msfconsole.cmd").unlink()
        boot = self.run_provision(
            "--force", "--no-git", "--no-pip", "--quiet",
            env_extra={"INVOCATION_ID": "boot-test"},
        )
        self.assertEqual(boot.returncode, 0, boot.stdout + boot.stderr)
        boot_budgets = [
            int(line.split()[1]) for line in self.log_lines()
            if line.startswith("timeout-stub ")
        ]
        self.assertEqual(len(boot_budgets), 2, boot_budgets)
        self.assertTrue(250 < boot_budgets[1] <= 300, boot_budgets)

    def test_help_prints_only_header_comments(self):
        for script in (INSTALL_SCRIPT, PROVISION_SCRIPT):
            proc = subprocess.run(
                [BASH, str(script), "--help"], capture_output=True, text=True,
                timeout=60, env=self.env(), cwd=str(self.root),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("Usage:", proc.stdout)
            self.assertNotIn("set -euo pipefail", proc.stdout)

    def test_report_flag_without_a_value_does_not_abort_provision(self):
        self.add_tools()
        res = self.run_provision("--no-msf", "--no-git", "--no-pip", "--quiet", "--report")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(res.stdout.strip().startswith("preflight:"), res.stdout)
        self.assertTrue((self.state_dir / "preflight.json").is_file())


@unittest.skipUnless(
    os.environ.get("LOKI_TEST_NETWORK") == "1",
    "optional live-network check: set LOKI_TEST_NETWORK=1 to run",
)
class LiveRapid7NetworkTests(unittest.TestCase):
    """Checks the scripts' Rapid7 constants against the real endpoints.

    Skipped in normal runs; run with LOKI_TEST_NETWORK=1 on a machine with
    internet to confirm the installer URL, the apt repo codename and the
    Raspberry Pi architectures are still live.
    """

    def _get(self, url):
        request = Request(url, headers={"User-Agent": "loki-provision-test/1.0"})
        with urlopen(request, timeout=30) as response:
            self.assertEqual(response.status, 200, url)
            return response.read().decode("utf-8", "replace")

    def test_installer_url_is_live_and_passes_the_scripts_payload_check(self):
        body = self._get(RAPID7_MSFUPDATE_URL)
        self.assertIn("install_deb", body)
        self.assertIn("downloads.metasploit.com", body)
        self.assertIn("metasploit-framework", body)
        for script in (INSTALL_SCRIPT, PROVISION_SCRIPT):
            self.assertIn(RAPID7_MSFUPDATE_URL, script.read_text(encoding="utf-8"))

    def test_apt_repo_lists_the_raspberry_pi_architectures(self):
        release = self._get(RAPID7_APT_RELEASE_URL)
        self.assertIn("Codename: lucid", release)
        for arch in ("amd64", "armhf", "arm64"):
            self.assertIn(f"binary-{arch}/Packages", release)
        packages_url = RAPID7_APT_RELEASE_URL.rsplit("/", 1)[0] + "/main/binary-arm64/Packages"
        packages = self._get(packages_url)
        self.assertIn("Package: metasploit-framework", packages)
        self.assertIn("Architecture: arm64", packages)


if __name__ == "__main__":
    unittest.main()
