"""Contract tests for the Flipper Zero support and tools/check_flipper.py.

Two layers:

* synthetic checkouts built from FIXTURE_FILES - a complete tree must pass
  every check, and deleting or breaking one piece must fail the matching
  check with a clear message (exit 0 / 1 / 2 is exercised through the CLI);
* this checkout itself - the Flipper files are loaded with importlib and a
  test skips only when the file/module it needs is actually absent here.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
CHECKER = TOOLS / "check_flipper.py"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TICK = chr(96)


def _load_checker():
    spec = importlib.util.spec_from_file_location("loki_check_flipper_under_test", CHECKER)
    module = importlib.util.module_from_spec(spec)
    sys.modules["loki_check_flipper_under_test"] = module
    spec.loader.exec_module(module)
    return module


check_flipper = _load_checker()

EXPECTED_IDS = (
    "assets.flipper_uart",
    "fap.application_fam",
    "fap.c_source",
    "fap.protocol_strings",
    "build.script_exists",
    "build.script_executable",
    "build.script_syntax",
    "build.script_targets_fap",
    "plugin.exists",
    "plugin.lib_flipper_action",
    "plugin.flipper_action",
    "plugin.shared_state_flipper",
    "plugin.shared_state_flipper_action",
    "plugin.shared_state_queue",
    "mock.exists",
    "mock.help",
    "mock.importable",
    "tiles.known_id",
    "tiles.collect",
    "ui.state_flipper",
    "ui.action_controls",
    "web.route_status",
    "web.route_action",
    "web.status_passthrough",
    "brain.reward_terms",
    "brain.weight_keys",
    "brain.reward_source",
    "brain.config_keys",
    "replay.module",
    "replay.record",
    "replay.replay",
    "replay.checkpoint",
    "docs.flipper_md",
    "docs.flipper_md_refs",
    "docs.flipper_md_links",
    "docs.readme_link",
    "docs.setup_link",
    "docs.inventory",
    "roster.engine_registry_sync",
    "roster.h4x_tools",
    "release.no_legacy_engine_refs",
    "release.mimikatz_clone_boot",
    "release.legal_docs",
    "release.game_only_setup",
    "release.clean_tree",
    "release.hygiene_and_rebuild",
)

LEGACY_TOOL = "hcx" + "dump" + "tool"
LEGACY_KEY = "hcx" + "dump"
FLIPPER_AREAS = ("assets", "fap", "build", "plugin", "mock", "tiles", "ui", "web", "brain", "replay", "docs", "roster")


def _run_cli(*args, cwd=None, timeout=240):
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, "-B", str(CHECKER), *args],
        cwd=str(cwd or ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )


# ---------------------------------------------------------------------------
# Fixture checkout: every Flipper piece in miniature


FIXTURE_FAP_C = '''/* Loki Companion FAP - line protocol with the Loki bridge. */
#include <stdio.h>
#include <string.h>

static const char *kProto = "LOKI|";
static const char *kHello = "LOKI|HELLO";
static const char *kEvent = "LOKI|EVENT";
static const char *kCmd = "LOKI|CMD";
static const char *kAck = "LOKI|ACK";
static const char *kStatus = "LOKI|STATUS";

void loki_companion_send_hello(void) {
    printf("%s\\n", kHello);
}

int loki_companion_handle(const char *line) {
    if (strstr(line, kCmd)) { printf("%s\\n", kAck); return 1; }
    if (strstr(line, kStatus)) { printf("%s\\n", kEvent); return 2; }
    return 0;
}
'''

FIXTURE_FAM = '''App(
    appid="loki_companion",
    name="Loki Companion",
    apptype=FlipperAppType.EXTERNAL,
    entry_point="loki_companion_app",
    requires=["gui", "storage", "uart_echo"],
    stack_size=2 * 1024,
    fap_version="1.0",
)
'''

FIXTURE_BUILD = '''#!/usr/bin/env bash
set -euo pipefail
# Build the Loki Companion FAP for the Flipper Zero.
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)/flipper/loki_companion"
ufbt build APP=loki_companion || fbt build
echo "built loki_companion from $APP_DIR"
'''

FIXTURE_PLUGIN = '''"""Stub Flipper bridge plugin used by the contract fixture."""


def lib_flipper_action(action, payload=None):
    return {"ok": True, "action": action, "payload": payload or {}}


def flipper_action(action, source="api"):
    return lib_flipper_action(action)


class FlipperPlugin:
    def __init__(self, config=None):
        self.config = config or {}
        self.state = {"connected": False, "actions": []}

    def publish(self, shared_state):
        shared_state["flipper"] = dict(self.state)
        shared_state["flipper_events"] = []
        shared_state["flipper_queue"] = []
        shared_state["flipper_action"] = flipper_action
'''

FIXTURE_MOCK = '''#!/usr/bin/env python3
"""Stub Flipper Zero mock transport used by the contract fixture."""
import argparse


class MockSerial:
    def __init__(self, port="mock://flipper"):
        self.port = port
        self.written = []

    def write(self, data):
        self.written.append(data)
        return len(data)

    def readline(self):
        return b"LOKI|HELLO\\n"


class MockFlipperDevice:
    def __init__(self):
        self.serial = MockSerial()

    def send(self, line):
        return self.serial.write(line.encode("utf-8"))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Mock Flipper Zero device for Loki")
    parser.add_argument("--once", action="store_true", help="emit one LOKI|STATUS line")
    parser.add_argument("--events", type=int, default=3, help="events to emit")
    parser.parse_args(argv)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''

FIXTURE_TILES = '''"""Stub loki_tiles module for the contract fixture."""

KNOWN_TILE_IDS = (
    "display-password",
    "memtemp",
    "badusb",
    "flipper",
)


def collect_tiles(shared, renderer_names=()):
    data = shared if isinstance(shared, dict) else {}
    tiles = [
        {"id": "display-password", "title": "PASSWORD", "text": "waiting", "lines": ["waiting"]},
    ]
    state = data.get("flipper")
    if isinstance(state, dict) and state:
        line = str(state.get("line") or state.get("state") or "linked")
        tiles.append({"id": "flipper", "title": "FLIPPER", "text": line, "lines": [line], "tag": "RUN"})
    return tiles
'''

FIXTURE_UI = '''"""Stub loki_ui module for the contract fixture."""


class LokiUI:
    def __init__(self, display=None, config=None, width=480, height=320, fps=None):
        self.display = display
        self.config = config if isinstance(config, dict) else {}
        self.width = width
        self.height = height
        self.pages = ["scene", "brain", "tools", "krawl"]
        self._shared = {}
        self.page = "scene"
        self.render_count = 0

    def set_shared_state(self, shared):
        self._shared = shared if isinstance(shared, dict) else {}

    def set_page(self, page):
        self.page = page

    def render(self):
        self.render_count += 1
        return True

    @property
    def state(self):
        state = self._shared.get("flipper")
        flipper = {
            "connected": bool(state.get("connected")) if isinstance(state, dict) else False,
            "actions": [{"id": "scan", "label": "SCAN", "rect": [4, 250, 44, 266]}],
            "buttons": {"scan": [4, 250, 44, 266]},
        }
        return {"page": self.page, "flipper": flipper, "flipper_buttons": {"scan": [4, 250, 44, 266]}}
'''

FIXTURE_WEB = '''"""Stub web_ui module for the contract fixture."""

ROUTES = ("/api/status", "/api/flipper", "/api/flipper/action")


class ConfigWebUI:
    def __init__(self, config_path="config.toml", host="127.0.0.1", port=8080, shared_state=None):
        self.config_path = config_path
        self.host = host
        self.port = port
        self.shared_state = shared_state if isinstance(shared_state, dict) else {}

    def _status_snapshot(self):
        payload = {"ok": True}
        flipper = self.shared_state.get("flipper")
        if isinstance(flipper, dict):
            payload["flipper"] = dict(flipper)
        return payload
'''

FIXTURE_BRAIN = '''"""Stub a2c_brain module for the contract fixture."""


class A2CBrainPlugin:
    REWARD_TERMS = (
        "cracks",
        "engines_running",
        "flipper",
        "curiosity",
        "floor",
    )
    DEFAULT_REWARD_WEIGHTS = {
        "reward_crack": 3.0,
        "reward_flipper": 0.4,
        "reward_curiosity": 0.05,
    }

    def __init__(self, config=None):
        self.config = config if isinstance(config, dict) else {}
        for key, value in self.DEFAULT_REWARD_WEIGHTS.items():
            setattr(self, key, value)

    def _reward_terms(self, previous_metrics, current_metrics, action_name):
        terms = {name: 0.0 for name in self.REWARD_TERMS}
        terms["flipper"] = 0.0
        terms["curiosity"] = 0.0
        return terms
'''

FIXTURE_REPLAY = '''"""Stub experience replay module for the contract fixture."""


class ExperienceReplay:
    def __init__(self, capacity=1000):
        self.capacity = capacity
        self.items = []

    def record(self, transition):
        self.items.append(transition)
        return len(self.items)

    def replay_batch(self, batch_size=8):
        return list(self.items[-batch_size:])

    def save_checkpoint(self, path):
        return path


def record_transition(buffer, transition):
    return buffer.record(transition)


def replay(buffer, batch_size=8):
    return buffer.replay_batch(batch_size)


def load_checkpoint(path):
    return {"path": path}
'''

FIXTURE_CONFIG = '''[plugins.a2c_brain]
reward_flipper = 0.4
reward_curiosity = 0.05
'''

FIXTURE_FLIPPER_MD = '''# Flipper Zero with Loki

Connect the Flipper Zero over USB - the serial port shows up as /dev/ttyACM0 -
or wire it to the UART pins. Build the companion app with tools/build_fap.sh,
copy the .fap to the Flipper SD card, then start the bridge plugin
plugins/flipper.py. Try the line protocol without hardware using
tools/flipper_mock.py, and drive it from the dashboard through /api/flipper
or the Flipper tile on the device screen.

See [SETUP](SETUP.md) and the [inventory](flipper-inventory.md) for the
restored files. The same controls live on the dashboard and on the TFT.

Steps: connect the cable, open the Loki Companion app on the Flipper, wait for
the HELLO line, then tap an action on the Flipper tile or POST to the action
endpoint. The status line shows the battery, the app name and the last event;
if the link drops the bridge retries automatically.
'''

FIXTURE_SETUP = "# Setup\n\nFlipper Zero: see [FLIPPER.md](FLIPPER.md).\n"
FIXTURE_README = (
    "# Loki\n\n"
    "Flipper guide: [docs/FLIPPER.md](docs/FLIPPER.md)\n\n"
    "Legal: [docs/LEGAL.md](docs/LEGAL.md), [docs/CASELAW.md](docs/CASELAW.md), "
    "[NOTICE.md](NOTICE.md), [LICENSE](LICENSE).\n"
    "Honeypot: [docs/KRAWL.md](docs/KRAWL.md).\n"
)
FIXTURE_LICENSE = "MIT License\n\nCopyright (c) Loki\n"
FIXTURE_NOTICE = "# Notice\n\nShort creator and liability notice.\n"
FIXTURE_LEGAL = "# Legal\n\nFull notice with case-law sources: [CASELAW.md](CASELAW.md), [KRAWL.md](KRAWL.md).\n"
FIXTURE_CASELAW = "# Case law\n\nSources behind each clause.\n"
FIXTURE_KRAWL = "# Krawl\n\nThe honeypot service.\n"

FIXTURE_SETUP_TOOL = '''"""Stub loki-setup installer used by the contract fixture."""
import argparse

STEPS = [
    {"id": "dirs", "title": "State directories"},
    {"id": "config", "title": "Validate + install config.toml"},
    {"id": "game", "title": "Game only: dragon, themes and the game screen"},
    {"id": "service", "title": "systemd unit"},
]


def build_parser():
    parser = argparse.ArgumentParser(description="Loki one-command setup")
    parser.add_argument("--game-only", action="store_true",
                        help="game-only install: dragon, themes, companion and screen, no capture engines")
    return parser


def main(argv=None):
    build_parser().parse_args(argv)
    return 0
'''

FIXTURE_SETUP_TOOL_NO_GAME = '''"""Stub loki-setup installer without a game mode."""
import argparse

STEPS = [
    {"id": "dirs", "title": "State directories"},
    {"id": "service", "title": "systemd unit"},
]


def build_parser():
    parser = argparse.ArgumentParser(description="Loki one-command setup")
    parser.add_argument("--quiet", action="store_true", help="less output")
    return parser
'''

FIXTURE_CAPTURE = '''"""Stub capture-engine supervisor for the contract fixture."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass
class EngineSpec:
    name: str
    summary: str
    binaries: tuple
    mode: str
    build: object = None
    discover: object = None


def mimikatz_clone_roots(cfg=None):
    """Search roots for a mimikatz checkout."""
    return [("/opt/loki", "checkout")]


def find_mimikatz_clone(cfg=None):
    root = (cfg or {}).get("clone_dir")
    if not root or not os.path.isdir(root):
        return None
    for name in sorted(os.listdir(root)):
        clone = Path(root) / name
        exe = clone / "x64" / "mimikatz.exe"
        if (clone / "mimikatz.sln").exists() and exe.exists():
            return {"path": str(clone), "exe": str(exe), "exe_rel": "x64/mimikatz.exe",
                    "source": "config", "git": True}
    return None


def mimikatz_clone_binary(cfg=None):
    clone = find_mimikatz_clone(cfg)
    if not clone:
        return None
    if os.name != "nt" and not (cfg or {}).get("wine"):
        return None
    return clone["exe"]


def build_mimikatz(cfg, env):
    exe = env.get("binary")
    loot = Path(env["run_dir"]) / "loot"
    if not exe or not loot.is_dir() or not any(loot.iterdir()):
        return None
    return [exe, "sekurlsa::minidump", "exit"]


ENGINES = (
    EngineSpec("bettercap", "WiFi recon", ("bettercap",), "daemon"),
    EngineSpec("mimikatz", "Windows credential dumper", ("mimikatz", "mimikatz.exe"),
               "periodic", build=build_mimikatz, discover=mimikatz_clone_binary),
    EngineSpec("h4x_tools", "H4X-Tools helper suite", ("h4x",), "helper"),
)


class CaptureEngineSupervisor:
    def __init__(self, config=None, specs=None, proc_factory=None, which=None, clock=None):
        self.config = dict(config or {})
        self.specs = list(specs if specs is not None else ENGINES)
        self._proc_factory = proc_factory
        self._which = which or (lambda name: None)
        self._clock = clock or (lambda: 0.0)
        self.run_dir = Path(self.config.get("run_dir") or ".")
        self._status = {
            spec.name: {"name": spec.name, "status": "pending", "binary": "",
                        "binary_source": "", "command": []}
            for spec in self.specs
        }

    def _engine_cfg(self, name):
        return dict((self.config.get("engines") or {}).get(name) or {})

    def _auto_start(self, spec, cfg):
        if not self.config.get("enabled", True):
            return False
        return bool(cfg.get("auto_start", self.config.get("auto_start", True)))

    def _resolve_binary(self, spec, cfg):
        if spec.discover is not None:
            found = spec.discover(cfg)
            if found:
                return str(found)
        return None

    def start(self, now=None):
        now = self._clock() if now is None else now
        for spec in self.specs:
            st = self._status[spec.name]
            cfg = self._engine_cfg(spec.name)
            binary = self._resolve_binary(spec, cfg)
            st["binary"] = binary or ""
            if not binary:
                st["status"] = "degraded"
                continue
            st["binary_source"] = "clone" if spec.discover(cfg) else "path"
            if self._auto_start(spec, cfg):
                self._launch(spec, cfg, binary, now)

    def _launch(self, spec, cfg, binary, now):
        st = self._status[spec.name]
        cmd = spec.build(cfg, {"binary": binary, "run_dir": str(self.run_dir)}) if spec.build else None
        if not cmd:
            st["status"] = "waiting"
            return False
        proc = self._proc_factory(cmd)
        st["pid"] = getattr(proc, "pid", None)
        st["status"] = "running"
        st["command"] = [str(part) for part in cmd]
        return True

    def tick(self, now=None):
        for spec in self.specs:
            st = self._status[spec.name]
            if st["status"] == "waiting":
                self._launch(spec, self._engine_cfg(spec.name), st["binary"], now)

    @property
    def state(self):
        engines = {name: dict(st) for name, st in self._status.items()}
        clone = find_mimikatz_clone(self._engine_cfg("mimikatz")) if "mimikatz" in self._status else None
        return {"engines": engines, "mimikatz_clone": {"found": bool(clone), "exe": (clone or {}).get("exe", "")}}

    def stop(self):
        self._status = {}


class CaptureEnginesPlugin:
    def __init__(self, config=None):
        self.config = config or {}
        self.supervisor = None

    def on_start(self, loki=None):
        self.supervisor = CaptureEngineSupervisor(self.config)
        try:
            self.supervisor.start()
        except Exception:
            pass
'''

FIXTURE_NEGATIVE_TEST = (
    "import unittest\n\n\n"
    "class LegacyNameGuard(unittest.TestCase):\n"
    "    def test_old_engine_is_gone(self):\n"
    '        self.assertNotIn("%s", ["mimikatz", "wifite2"])\n'
) % LEGACY_TOOL

FIXTURE_LEGACY_SCRIPT = "ENGINE = '%s'\n" % LEGACY_TOOL

FIXTURE_INVENTORY = (
    "# Flipper inventory\n\n"
    "Restored and kept assets:\n\n"
    "- " + TICK + "flipper_uart.c" + TICK + " - restored UART driver\n"
    "- " + TICK + "flipper_uart.h" + TICK + " - restored UART protocol header\n"
    "- " + TICK + "tools/build_fap.sh" + TICK + " - FAP build script\n"
)

FIXTURE_ENGINE_IDS = (
    "# Loki capture-engine ids - fixture manifest.\n"
    "bettercap\tbettercap\tdaemon\tnative\n"
    "mimikatz\tmimikatz,mimikatz.exe,pypykatz\tperiodic\tnative\n"
    "h4x_tools\t-\thelper\thelper\n"
)

FIXTURE_H4X_PLUGIN = (
    '"""Stub H4X-Tools plugin used by the contract fixture."""\n'
    "\n"
    "def h4x_action(action):\n"
    '    return {"ok": True, "action": action}\n'
)

FIXTURE_H4X_DOCS = (
    "# H4X-Tools in Loki\n\n"
    "The " + TICK + "h4x_tools" + TICK + " engine bundles the H4X-Tools suite for Loki.\n\n"
    "- plugin: " + TICK + "plugins/h4x_tools.py" + TICK + "\n"
)

FIXTURE_REPO_AUDIT = (
    '"""Stub repo_audit module used by the contract fixture."""\n'
    "\n"
    "\n"
    "def audit_tree(root, include_ignored=False, strict=False):\n"
    "    return {\n"
    '        "ok": True,\n'
    '        "counts": {"secret": 0, "state": 0, "config": 0, "provenance": 0, "review": 0},\n'
    '        "findings": [],\n'
    '        "review": [],\n'
    "    }\n"
)

FIXTURE_REBUILD = (
    "# Rebuilding Loki from a fresh clone\n\n"
    "A fresh clone only carries " + TICK + "config.example.toml" + TICK + ".\n\n"
    "1. " + TICK + "./loki-setup --game-only" + TICK + " - game stack\n"
    "2. " + TICK + "./loki-setup tools" + TICK + " - capture engines\n"
    "3. " + TICK + "./loki-setup badusb" + TICK + " - BadUSB gadget\n"
    "4. " + TICK + "./loki-setup krawl" + TICK + " - krawl honeypot\n"
    "Verify with " + TICK + "python tools/preflight.py" + TICK + " and " + TICK + "python tools/selfcheck.py" + TICK + ".\n"
)

FIXTURE_FILES = {
    "flipper_uart.c": "/* restored Flipper UART driver */\nint flipper_uart_init(void) { return 0; }\n",
    "flipper_uart.h": "#ifndef FLIPPER_UART_H\n#define FLIPPER_UART_H\nint flipper_uart_init(void);\n#endif\n",
    "flipper/loki_companion/application.fam": FIXTURE_FAM,
    "flipper/loki_companion/loki_companion.c": FIXTURE_FAP_C,
    "tools/build_fap.sh": FIXTURE_BUILD,
    "plugins/flipper.py": FIXTURE_PLUGIN,
    "tools/flipper_mock.py": FIXTURE_MOCK,
    "loki_tiles.py": FIXTURE_TILES,
    "loki_ui.py": FIXTURE_UI,
    "web_ui.py": FIXTURE_WEB,
    "plugins/a2c_brain.py": FIXTURE_BRAIN,
    "plugins/experience_replay.py": FIXTURE_REPLAY,
    "config.example.toml": FIXTURE_CONFIG,
    "docs/FLIPPER.md": FIXTURE_FLIPPER_MD,
    "docs/SETUP.md": FIXTURE_SETUP,
    "docs/flipper-inventory.md": FIXTURE_INVENTORY,
    "README.md": FIXTURE_README,
    "LICENSE": FIXTURE_LICENSE,
    "NOTICE.md": FIXTURE_NOTICE,
    "docs/LEGAL.md": FIXTURE_LEGAL,
    "docs/CASELAW.md": FIXTURE_CASELAW,
    "docs/KRAWL.md": FIXTURE_KRAWL,
    "tools/loki_setup.py": FIXTURE_SETUP_TOOL,
    "plugins/capture_engines.py": FIXTURE_CAPTURE,
    "tools/engine_ids.txt": FIXTURE_ENGINE_IDS,
    "tools/repo_audit.py": FIXTURE_REPO_AUDIT,
    "docs/REBUILD.md": FIXTURE_REBUILD,
    "plugins/h4x_tools.py": FIXTURE_H4X_PLUGIN,
    "docs/H4X_TOOLS.md": FIXTURE_H4X_DOCS,
    "tests/test_release_fixture.py": FIXTURE_NEGATIVE_TEST,
}


def _write_tree(root, files=None):
    for rel, content in (files or FIXTURE_FILES).items():
        target = Path(root) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    build = Path(root) / "tools" / "build_fap.sh"
    if build.exists() and os.name != "nt":
        build.chmod(0o755)


def _remove(rel):
    def mutate(root):
        (Path(root) / rel).unlink()
    return mutate


def _replace(rel, old, new, count=None):
    def mutate(root):
        target = Path(root) / rel
        text = target.read_text(encoding="utf-8")
        if old not in text:
            raise AssertionError("fixture anchor not found in %s: %r" % (rel, old[:60]))
        updated = text.replace(old, new) if count is None else text.replace(old, new, count)
        target.write_text(updated, encoding="utf-8", newline="\n")
    return mutate


def _write(rel, content, mode=None):
    def mutate(root):
        target = Path(root) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
        if mode is not None and os.name != "nt":
            target.chmod(mode)
    return mutate


def _append(rel, extra):
    def mutate(root):
        target = Path(root) / rel
        with target.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(extra)
    return mutate


# ---------------------------------------------------------------------------
# Checker behaviour on this checkout and on its own report format


class CheckerReportTests(unittest.TestCase):
    def test_registry_pins_every_contract_piece(self):
        self.assertEqual(tuple(check_flipper.CHECK_IDS), EXPECTED_IDS)
        self.assertEqual(tuple(check_flipper.AREAS), tuple(dict.fromkeys(i.split(".")[0] for i in EXPECTED_IDS)))

    def test_report_shape_on_this_checkout(self):
        report = check_flipper.run_checks(ROOT)
        self.assertEqual(
            set(report),
            {"version", "root", "generated_at", "ok", "total", "passed", "failed",
             "areas", "checks", "failed_ids", "summary"},
        )
        self.assertIsInstance(report["ok"], bool)
        self.assertEqual(report["total"], len(EXPECTED_IDS))
        self.assertEqual(report["passed"] + report["failed"], report["total"])
        self.assertEqual([c["id"] for c in report["checks"]], list(EXPECTED_IDS))
        for item in report["checks"]:
            self.assertIsInstance(item["ok"], bool)
            self.assertTrue(item["message"].strip(), item)
            self.assertEqual(item["area"], item["id"].split(".")[0])
        failed = [c["id"] for c in report["checks"] if not c["ok"]]
        self.assertEqual(report["failed_ids"], failed)
        self.assertEqual(report["ok"], not failed)
        self.assertEqual(sum(a["passed"] for a in report["areas"].values()), report["passed"])
        self.assertEqual(sum(a["failed"] for a in report["areas"].values()), report["failed"])
        self.assertIn("OK" if report["ok"] else "FAIL", report["summary"])

    def test_cli_json_matches_in_process_report(self):
        report = check_flipper.run_checks(ROOT)
        proc = _run_cli("--json")
        self.assertEqual(proc.returncode, 0 if report["ok"] else 1, proc.stderr[-500:])
        parsed = json.loads(proc.stdout)
        self.assertEqual(parsed["total"], report["total"])
        self.assertEqual(parsed["ok"], report["ok"])
        self.assertEqual(parsed["failed_ids"], report["failed_ids"])
        self.assertEqual(len(parsed["checks"]), len(EXPECTED_IDS))

    def test_cli_help_list_and_version(self):
        help_proc = _run_cli("--help")
        self.assertEqual(help_proc.returncode, 0)
        self.assertIn("check_flipper.py", help_proc.stdout)
        self.assertIn("Exit codes", help_proc.stdout)
        list_proc = _run_cli("--list-checks")
        self.assertEqual(list_proc.returncode, 0)
        lines = [line for line in list_proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), len(EXPECTED_IDS))
        self.assertIn("fap.protocol_strings", list_proc.stdout)
        self.assertIn("brain.reward_terms", list_proc.stdout)
        version_proc = _run_cli("--version")
        self.assertEqual(version_proc.returncode, 0)
        self.assertIn("check_flipper", version_proc.stdout)

    def test_cli_usage_errors_exit_2(self):
        cases = (
            ("--only", "not-a-real-area"),
            ("--root", str(ROOT / "no-such-checkout-dir")),
            ("--definitely-not-a-flag",),
        )
        for args in cases:
            with self.subTest(args=args):
                proc = _run_cli(*args)
                self.assertEqual(proc.returncode, 2, proc.stdout[-300:])
                self.assertTrue(proc.stderr.strip())
        only_proc = _run_cli("--only", "not-a-real-area")
        self.assertIn("not-a-real-area", only_proc.stderr)

    def test_quiet_is_one_line_and_matches_ok(self):
        report = check_flipper.run_checks(ROOT)
        proc = _run_cli("-q")
        self.assertEqual(proc.returncode, 0 if report["ok"] else 1)
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("flipper check: "))
        self.assertIn("OK" if report["ok"] else "FAIL", lines[0])

    def test_only_filters_to_requested_area(self):
        proc = _run_cli("--only", "fap,assets", "--json")
        self.assertIn(proc.returncode, (0, 1))
        report = json.loads(proc.stdout)
        self.assertTrue(report["checks"])
        self.assertTrue(all(item["area"] in ("fap", "assets") for item in report["checks"]))
        single = check_flipper.run_checks(ROOT, only="brain.reward_terms")
        self.assertEqual([c["id"] for c in single["checks"]], ["brain.reward_terms"])
        self.assertEqual(check_flipper.unknown_selectors("fap,brain.reward"), [])
        self.assertEqual(check_flipper.unknown_selectors("fap,nope"), ["nope"])

    def test_checker_writes_nothing_into_the_checkout(self):
        def snapshot():
            found = set()
            for base in (".", "tools", "plugins", "docs", "tests"):
                folder = ROOT / base
                if not folder.is_dir():
                    continue
                for path in folder.rglob("*"):
                    if "__pycache__" in path.parts or path.suffix == ".pyc":
                        continue
                    if path.is_file():
                        found.add((str(path.relative_to(ROOT)), path.stat().st_size))
                if base != ".":
                    continue
            return found

        before = snapshot()
        _run_cli("--json")
        check_flipper.run_checks(ROOT)
        after = snapshot()
        self.assertEqual(before, after)


# ---------------------------------------------------------------------------
# Synthetic checkout: complete tree passes, every missing piece is caught


class CheckerFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="loki-flipper-fixture-")
        cls.fixture = Path(cls._tmp.name) / "base"
        cls.fixture.mkdir()
        _write_tree(cls.fixture)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _broken_copy(self):
        target = Path(tempfile.mkdtemp(dir=self._tmp.name)) / "tree"
        shutil.copytree(self.fixture, target)
        return target

    def test_complete_fixture_passes_every_check(self):
        report = check_flipper.run_checks(self.fixture)
        failures = ["%s: %s" % (c["id"], c["message"]) for c in report["checks"] if not c["ok"]]
        self.assertTrue(report["ok"], "fixture should pass but failed:\n" + "\n".join(failures))
        self.assertEqual(report["total"], len(EXPECTED_IDS))
        self.assertEqual(report["failed"], 0)
        self.assertEqual(report["failed_ids"], [])
        self.assertIn("OK", report["summary"])

    def test_complete_fixture_cli_exit_0_and_text(self):
        proc = _run_cli("--root", str(self.fixture))
        self.assertEqual(proc.returncode, 0, proc.stdout[-1500:] + proc.stderr[-500:])
        self.assertIn("[PASS] fap.protocol_strings", proc.stdout)
        self.assertIn("[PASS] brain.config_keys", proc.stdout)
        self.assertTrue(proc.stdout.strip().splitlines()[-1].startswith("flipper check: OK"))
        quiet = _run_cli("--root", str(self.fixture), "-q")
        self.assertEqual(quiet.returncode, 0)
        self.assertEqual(len([l for l in quiet.stdout.splitlines() if l.strip()]), 1)

    def test_missing_piece_gives_exit_1_and_clear_message(self):
        broken = self._broken_copy()
        _remove("plugins/flipper.py")(broken)
        proc = _run_cli("--root", str(broken), "--json")
        self.assertEqual(proc.returncode, 1)
        report = json.loads(proc.stdout)
        self.assertFalse(report["ok"])
        self.assertIn("plugin.exists", report["failed_ids"])
        by_id = {c["id"]: c for c in report["checks"]}
        self.assertIn("plugins/flipper.py", by_id["plugin.exists"]["message"])
        self.assertIn("FAIL", report["summary"])

    def test_each_missing_or_broken_piece_is_caught(self):
        cases = (
            ("uart asset removed", "assets", _remove("flipper_uart.c"), "assets.flipper_uart", "flipper_uart.c"),
            ("fam removed", "fap", _remove("flipper/loki_companion/application.fam"), "fap.application_fam", "application.fam"),
            ("fam without App(", "fap", _write("flipper/loki_companion/application.fam", "appid=loki_companion\n"), "fap.application_fam", "App("),
            ("c source removed", "fap", _remove("flipper/loki_companion/loki_companion.c"), "fap.c_source", "no C source"),
            ("c source tiny", "fap", _write("flipper/loki_companion/loki_companion.c", "int main(void){return 0;}\n"), "fap.c_source", "too small"),
            ("status token missing", "fap", _replace("flipper/loki_companion/loki_companion.c", '"LOKI|STATUS"', '"LOKI|STATUZ"'), "fap.protocol_strings", "LOKI|STATUS"),
            ("ack token missing", "fap", _replace("flipper/loki_companion/loki_companion.c", '"LOKI|ACK"', '"LOKI|OK"'), "fap.protocol_strings", "LOKI|ACK"),
            ("build script removed", "build", _remove("tools/build_fap.sh"), "build.script_exists", "build_fap.sh"),
            ("build script not executable", "build", _write("tools/build_fap.sh", "echo build\n", 0o644), "build.script_executable", "not executable"),
            ("build script syntax error", "build", _write("tools/build_fap.sh", "#!/usr/bin/env bash\nif then\nfi\n", 0o755), "build.script_syntax", "bash -n failed"),
            ("build script not for the fap", "build", _write("tools/build_fap.sh", "#!/usr/bin/env bash\nset -e\necho nothing\n", 0o755), "build.script_targets_fap", "does not reference"),
            ("plugin removed", "plugin", _remove("plugins/flipper.py"), "plugin.exists", "plugins/flipper.py"),
            ("lib_flipper_action missing", "plugin", _replace("plugins/flipper.py", "lib_flipper_action", "lib_action"), "plugin.lib_flipper_action", "lib_flipper_action"),
            ("flipper_action missing", "plugin", _replace("plugins/flipper.py", "flipper_action", "do_flipper"), "plugin.flipper_action", "flipper_action"),
            ("shared flipper key missing", "plugin", _replace("plugins/flipper.py", 'shared_state["flipper"] = dict(self.state)', "shared_state[\"state\"] = dict(self.state)"), "plugin.shared_state_flipper", 'shared_state["flipper"]'),
            ("shared flipper_action key missing", "plugin", _replace("plugins/flipper.py", 'shared_state["flipper_action"] = flipper_action', 'shared_state["flipper_hook"] = flipper_action'), "plugin.shared_state_flipper_action", "flipper_action"),
            ("events/queue keys missing", "plugin", _replace("plugins/flipper.py", 'shared_state["flipper_events"] = []\n        shared_state["flipper_queue"] = []', "pass"), "plugin.shared_state_queue", "flipper_events"),
            ("mock removed", "mock", _remove("tools/flipper_mock.py"), "mock.exists", "flipper_mock.py"),
            ("mock import fails", "mock", _remove("tools/flipper_mock.py"), "mock.importable", "flipper_mock.py"),
            ("mock --help fails", "mock", _write("tools/flipper_mock.py", "import sys\nsys.exit(3)\n"), "mock.help", "exited 3"),
            ("tile id not known", "tiles", _replace("loki_tiles.py", '    "flipper",\n)', ")"), "tiles.known_id", "flipper"),
            ("tile not collected", "tiles", _replace("loki_tiles.py", "    if isinstance(state, dict) and state:", "    if False:"), "tiles.collect", "no tile with id"),
            ("ui state without flipper", "ui", _replace("loki_ui.py", '"flipper": flipper, ', ""), "ui.state_flipper", 'no "flipper" key'),
            ("ui state without controls", "ui", lambda root: (_replace("loki_ui.py", '"actions": [{"id": "scan", "label": "SCAN", "rect": [4, 250, 44, 266]}],', '"actions": [],')(root), _replace("loki_ui.py", '"buttons": {"scan": [4, 250, 44, 266]},', '"buttons": {},')(root), _replace("loki_ui.py", '"flipper_buttons": {"scan": [4, 250, 44, 266]}', '"flipper_buttons": {}')(root)), "ui.action_controls", "exposes no action controls"),
            ("web status route missing", "web", _replace("web_ui.py", 'ROUTES = ("/api/status", "/api/flipper", "/api/flipper/action")', 'ROUTES = ("/api/status", "/api/flipper/action")'), "web.route_status", "/api/flipper"),
            ("web action route missing", "web", _replace("web_ui.py", 'ROUTES = ("/api/status", "/api/flipper", "/api/flipper/action")', 'ROUTES = ("/api/status", "/api/flipper")'), "web.route_action", "/api/flipper/action"),
            ("web status has no flipper", "web", _replace("web_ui.py", 'payload["flipper"] = dict(flipper)', 'payload["flipper_x"] = dict(flipper)'), "web.status_passthrough", '"flipper" key'),
            ("brain flipper term missing", "brain", _replace("plugins/a2c_brain.py", '        "flipper",\n', ""), "brain.reward_terms", "flipper"),
            ("brain curiosity term missing", "brain", _replace("plugins/a2c_brain.py", '        "curiosity",\n', ""), "brain.reward_terms", "curiosity"),
            ("brain weight key missing", "brain", _replace("plugins/a2c_brain.py", '        "reward_curiosity": 0.05,\n', ""), "brain.weight_keys", "curio"),
            ("brain reward source missing curiosity", "brain", _replace("plugins/a2c_brain.py", 'terms["curiosity"] = 0.0', 'terms["misc"] = 0.0'), "brain.reward_source", "curiosity"),
            ("config curiosity key missing", "brain", _replace("config.example.toml", "reward_curiosity = 0.05\n", ""), "brain.config_keys", "curio"),
            ("config key not read by plugin", "brain", _append("config.example.toml", "reward_flipper_extra = 1.0\n"), "brain.config_keys", "reward_flipper_extra"),
            ("replay module missing", "replay", _remove("plugins/experience_replay.py"), "replay.module", "experience_replay.py"),
            ("replay record helper missing", "replay", lambda root: (_replace("plugins/experience_replay.py", "def record_transition", "def add_transition")(root), _replace("plugins/experience_replay.py", "    def record(self, transition):", "    def add(self, transition):")(root), _replace("plugins/experience_replay.py", "return buffer.record(transition)", "return buffer.add(transition)")(root)), "replay.record", "record helper"),
            ("replay replay helper missing", "replay", lambda root: (_replace("plugins/experience_replay.py", "def replay(buffer", "def run_batch(buffer")(root), _replace("plugins/experience_replay.py", "    def replay_batch(self, batch_size=8):", "    def run_batch(self, batch_size=8):")(root), _replace("plugins/experience_replay.py", "return buffer.replay_batch(batch_size)", "return buffer.run_batch(batch_size)")(root)), "replay.replay", "replay helper"),
            ("replay checkpoint helper missing", "replay", lambda root: (_replace("plugins/experience_replay.py", "    def save_checkpoint(self, path):", "    def save_snapshot(self, path):")(root), _replace("plugins/experience_replay.py", "def load_checkpoint(path):", "def load_snapshot(path):")(root)), "replay.checkpoint", "checkpoint helper"),
            ("docs FLIPPER.md missing", "docs", _remove("docs/FLIPPER.md"), "docs.flipper_md", "docs/FLIPPER.md"),
            ("docs FLIPPER.md too thin", "docs", _write("docs/FLIPPER.md", "# Flipper\n\nSee the repo.\n"), "docs.flipper_md", "too short"),
            ("docs FLIPPER.md no connect info", "docs", _write("docs/FLIPPER.md", ("Loki works with the Flipper Zero. " * 20) + "Build with tools/build_fap.sh and plugins/flipper.py, tools/flipper_mock.py, /api/flipper.\n"), "docs.flipper_md", "never says how to connect"),
            ("docs FLIPPER.md missing refs", "docs", _replace("docs/FLIPPER.md", "tools/build_fap.sh", "tools/build.sh"), "docs.flipper_md_refs", "build_fap.sh"),
            ("docs FLIPPER.md broken link", "docs", _append("docs/FLIPPER.md", "\nMore: [gone](missing-guide.md)\n"), "docs.flipper_md_links", "missing-guide.md"),
            ("README link missing", "docs", _replace("README.md", "FLIPPER.md", "flipper-notes.md"), "docs.readme_link", "FLIPPER.md"),
            ("SETUP link missing", "docs", _replace("docs/SETUP.md", "FLIPPER.md", "flipper-notes.md"), "docs.setup_link", "FLIPPER.md"),
            ("inventory missing", "docs", _remove("docs/flipper-inventory.md"), "docs.inventory", "flipper-inventory.md"),
            ("inventory not restored wording", "docs", _write("docs/flipper-inventory.md", "# Flipper inventory\n\nWe kept the driver files and a build script.\n"), "docs.inventory", "restored"),
            ("inventory lists nothing that exists", "docs", _write("docs/flipper-inventory.md", "# Inventory\n\nRestored: " + TICK + "gone_one.c" + TICK + " " + TICK + "gone_two.h" + TICK + " plus flipper_uart notes.\n"), "docs.inventory", "fewer than two"),
            ("h4x plugin removed", "roster", _remove("plugins/h4x_tools.py"), "roster.h4x_tools", "plugins/h4x_tools.py"),
            ("h4x docs removed", "roster", _remove("docs/H4X_TOOLS.md"), "roster.h4x_tools", "docs/H4X_TOOLS.md"),
            ("h4x plugin syntax error", "roster", _write("plugins/h4x_tools.py", "def broken(:\n"), "roster.h4x_tools", "does not compile"),
            ("h4x docs too thin", "roster", _write("docs/H4X_TOOLS.md", "# H4X\n"), "roster.h4x_tools", "too short"),
            ("h4x files present but not an engine", "roster", _replace("plugins/capture_engines.py", '    EngineSpec("h4x_tools", "H4X-Tools helper suite", ("h4x",), "helper"),\n', ""), "roster.h4x_tools", "not in plugins/capture_engines.py"),
            ("engine manifest count drift", "roster", _write("tools/engine_ids.txt", "# manifest\nbettercap\tbettercap\tdaemon\tnative\n"), "roster.engine_registry_sync", "lists 1"),
            ("engine registered without manifest row", "roster", _replace("plugins/capture_engines.py", '    EngineSpec("h4x_tools"', '    EngineSpec("extra_tool", "Extra tools", ("extra",), "helper"),\n    EngineSpec("h4x_tools"'), "roster.engine_registry_sync", "extra_tool"),
            ("manifest row without registry engine", "roster", _append("tools/engine_ids.txt", "ghost_tool\t-\thelper\thelper\n"), "roster.engine_registry_sync", "ghost_tool"),
            ("functional legacy engine reference", "release", _write("scripts/legacy_demo.py", FIXTURE_LEGACY_SCRIPT), "release.no_legacy_engine_refs", "scripts/legacy_demo.py:1"),
            ("legal doc missing", "release", _remove("docs/CASELAW.md"), "release.legal_docs", "docs/CASELAW.md"),
            ("legal doc not linked", "release", _replace("README.md", "[docs/KRAWL.md](docs/KRAWL.md)", "Krawl docs"), "release.legal_docs", "docs/KRAWL.md"),
            ("license missing", "release", _remove("LICENSE"), "release.legal_docs", "LICENSE"),
            ("game-only mode missing", "release", _write("tools/loki_setup.py", FIXTURE_SETUP_TOOL_NO_GAME), "release.game_only_setup", "game-only"),
            ("clean tree carries config.toml", "release", _write("config.toml", "enabled = true\n"), "release.clean_tree", "config.toml"),
            ("clean tree carries a pcap", "release", _write("handshakes/bettercap.pcap", "x"), "release.clean_tree", "handshakes/bettercap.pcap"),
            ("clean tree carries a potfile", "release", _write("handshakes/mimikatz.potfile", "a:b\n"), "release.clean_tree", "mimikatz.potfile"),
            ("clean tree carries a state json", "release", _write("var/pet_state.json", "{}\n"), "release.clean_tree", "var/pet_state.json"),
            ("rebuild doc missing", "release", _remove("docs/REBUILD.md"), "release.hygiene_and_rebuild", "docs/REBUILD.md"),
            ("rebuild doc too thin", "release", _write("docs/REBUILD.md", "# Rebuild\n\nRun loki-setup later.\n"), "release.hygiene_and_rebuild", "too short"),
            ("rebuild doc without setup commands", "release", _write("docs/REBUILD.md", "# Rebuild\n\n" + "Rebuild the checkout from the repo notes step by step. " * 6 + "\n"), "release.hygiene_and_rebuild", "loki-setup"),
            ("repo audit secret finding", "release", _replace("tools/repo_audit.py", '"findings": [],', '"findings": [{"kind": "secret", "rule": "github-token", "path": "config.example.toml", "line": 3}],'), "release.hygiene_and_rebuild", "secret"),
            ("repo audit state finding", "release", _replace("tools/repo_audit.py", '"state": 0', '"state": 1'), "release.hygiene_and_rebuild", "state"),
            ("key config in release set", "release", _write("config.toml", "enabled = true\n"), "release.hygiene_and_rebuild", "config.toml"),
            ("mimikatz clone discover missing", "release", _replace("plugins/capture_engines.py", "discover=mimikatz_clone_binary", "discover=None"), "release.mimikatz_clone_boot", "discover=mimikatz_clone_binary"),
            ("mimikatz boot hook missing", "release", _replace("plugins/capture_engines.py", "self.supervisor.start()", "self.supervisor = None"), "release.mimikatz_clone_boot", "on_start"),
            ("mimikatz clone root missing", "release", _replace("plugins/capture_engines.py", '("/opt/loki", "checkout")', '("/tmp/elsewhere", "checkout")'), "release.mimikatz_clone_boot", "/opt/loki"),
        )
        for label, area, mutate, expected_id, needle in cases:
            with self.subTest(label=label):
                if expected_id == "build.script_syntax" and not shutil.which("bash"):
                    continue
                broken = self._broken_copy()
                mutate(broken)
                report = check_flipper.run_checks(broken, only=area)
                self.assertFalse(report["ok"], "%s: area %s unexpectedly passed" % (label, area))
                by_id = {c["id"]: c for c in report["checks"]}
                self.assertIn(expected_id, by_id, label)
                self.assertFalse(by_id[expected_id]["ok"], "%s: %s still passed: %s" % (label, expected_id, by_id[expected_id]["message"]))
                self.assertIn(needle.lower(), by_id[expected_id]["message"].lower(), label)

    def test_unrelated_area_still_passes_after_a_break(self):
        broken = self._broken_copy()
        _remove("plugins/flipper.py")(broken)
        report = check_flipper.run_checks(broken, only="fap,build")
        self.assertTrue(report["ok"], [c for c in report["checks"] if not c["ok"]])

    def test_roster_area_passes_on_the_complete_fixture(self):
        report = check_flipper.run_checks(self.fixture, only="roster")
        failures = ["%s: %s" % (c["id"], c["message"]) for c in report["checks"] if not c["ok"]]
        self.assertTrue(report["ok"], "roster fixture failed:\n" + "\n".join(failures))
        by_id = {c["id"]: c for c in report["checks"]}
        self.assertIn("3 engines in sync", by_id["roster.engine_registry_sync"]["message"])
        self.assertIn("h4x_tools", by_id["roster.h4x_tools"]["message"])
        self.assertIn("compiles", by_id["roster.h4x_tools"]["message"])

    def test_roster_h4x_check_is_tolerant_until_the_entry_lands(self):
        bare = self._broken_copy()
        _remove("plugins/h4x_tools.py")(bare)
        _remove("docs/H4X_TOOLS.md")(bare)
        _replace("plugins/capture_engines.py", '    EngineSpec("h4x_tools", "H4X-Tools helper suite", ("h4x",), "helper"),\n', "")(bare)
        _write("tools/engine_ids.txt", "# manifest\nbettercap\tbettercap\tdaemon\tnative\nmimikatz\tmimikatz,mimikatz.exe,pypykatz\tperiodic\tnative\n")(bare)
        report = check_flipper.run_checks(bare, only="roster")
        self.assertTrue(report["ok"], [c for c in report["checks"] if not c["ok"]])
        by_id = {c["id"]: c for c in report["checks"]}
        self.assertIn("not in this checkout", by_id["roster.h4x_tools"]["message"])
        self.assertIn("2 engines in sync", by_id["roster.engine_registry_sync"]["message"])

    def test_roster_sync_counts_are_relative_not_pinned(self):
        grown = self._broken_copy()
        _replace("plugins/capture_engines.py", '    EngineSpec("h4x_tools"', '    EngineSpec("more_tools", "More tools", ("more",), "helper"),\n    EngineSpec("h4x_tools"')(grown)
        _append("tools/engine_ids.txt", "more_tools\tmore\thelper\thelper\n")(grown)
        report = check_flipper.run_checks(grown, only="roster")
        self.assertTrue(report["ok"], [c for c in report["checks"] if not c["ok"]])
        by_id = {c["id"]: c for c in report["checks"]}
        self.assertIn("4 engines in sync", by_id["roster.engine_registry_sync"]["message"])
        self.assertIn("more_tools", by_id["roster.engine_registry_sync"]["message"])

    def test_checker_does_not_write_into_the_fixture_tree(self):
        def snapshot(root):
            return {
                str(path.relative_to(root)): path.stat().st_size
                for path in Path(root).rglob("*")
                if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
            }

        before = snapshot(self.fixture)
        _run_cli("--root", str(self.fixture), "--json")
        check_flipper.run_checks(self.fixture)
        self.assertEqual(before, snapshot(self.fixture))


# ---------------------------------------------------------------------------
# This checkout: real Flipper files, clean skips while a part is absent


def _have(rel):
    return (ROOT / rel).is_file()


def _require(rel):
    if not _have(rel):
        raise unittest.SkipTest("%s is not present in this checkout" % rel)
    return ROOT / rel


def _load_module(rel, modname):
    path = _require(rel)
    spec = importlib.util.spec_from_file_location(modname, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[modname] = module
    spec.loader.exec_module(module)
    return module


FLIPPER_PARTS = (
    "flipper/loki_companion/application.fam",
    "tools/build_fap.sh",
    "plugins/flipper.py",
    "tools/flipper_mock.py",
    "plugins/experience_replay.py",
    "docs/FLIPPER.md",
    "docs/flipper-inventory.md",
)


def _missing_parts():
    return [rel for rel in FLIPPER_PARTS if not _have(rel)]


def _assert_area_ok(case, area):
    report = check_flipper.run_checks(ROOT, only=area)
    failures = ["%s: %s" % (c["id"], c["message"]) for c in report["checks"] if not c["ok"]]
    case.assertTrue(report["ok"], "Flipper %s checks failed:\n%s" % (area, "\n".join(failures)))
    return report


class RepoFlipperContractTests(unittest.TestCase):
    def test_flipper_uart_assets_present(self):
        for rel in ("flipper_uart.c", "flipper_uart.h"):
            path = _require(rel)
            self.assertGreater(path.stat().st_size, 100)
        _assert_area_ok(self, "assets")

    def test_fap_manifest_and_c_source_use_the_protocol_strings(self):
        _require("flipper/loki_companion/application.fam")
        _assert_area_ok(self, "fap")
        folder = ROOT / "flipper" / "loki_companion"
        sources = [p for p in folder.rglob("*") if p.suffix.lower() in (".c", ".h") and p.is_file()]
        self.assertTrue(sources, "no C sources under flipper/loki_companion")
        blob = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in sources)
        for token in ("LOKI|HELLO", "LOKI|EVENT", "LOKI|CMD", "LOKI|ACK", "LOKI|STATUS"):
            self.assertIn(token, blob)

    def test_build_fap_script_and_bash_syntax(self):
        path = _require("tools/build_fap.sh")
        _assert_area_ok(self, "build")
        if shutil.which("bash"):
            proc = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_flipper_plugin_exposes_hooks_and_shared_keys(self):
        _require("plugins/flipper.py")
        _assert_area_ok(self, "plugin")
        module = importlib.import_module("plugins.flipper")
        self.assertTrue(callable(getattr(module, "lib_flipper_action", None)), "module-level lib_flipper_action")
        self.assertTrue(callable(getattr(module, "flipper_action", None)), "module-level flipper_action")
        source = (ROOT / "plugins" / "flipper.py").read_text(encoding="utf-8")
        self.assertIn('"flipper_action"', source)
        self.assertIn('"flipper"', source)

    def test_flipper_mock_help_and_module(self):
        _require("tools/flipper_mock.py")
        _assert_area_ok(self, "mock")
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "tools" / "flipper_mock.py"), "--help"],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        module = _load_module("tools/flipper_mock.py", "loki_flipper_mock_contract_test")
        public = [name for name in vars(module) if not name.startswith("_") and callable(getattr(module, name))]
        self.assertTrue(public, "flipper_mock exposes no public callables")
        self.assertTrue(
            any("mock" in name.lower() or "flipper" in name.lower() for name in public),
            "expected a Mock* callable, got %s" % public,
        )

    def test_loki_tiles_and_ui_expose_the_flipper_controls(self):
        _require("plugins/flipper.py")
        _assert_area_ok(self, "tiles")
        _assert_area_ok(self, "ui")
        import loki_tiles
        self.assertIn("flipper", getattr(loki_tiles, "KNOWN_TILE_IDS", ()))
        import loki_ui

        class _Display:
            available = True
            fb = object()

            def draw_frame(self, image):
                return True

            def close(self):
                pass

        ui = loki_ui.LokiUI(
            _Display(),
            config={"plugins": {"display": {"scene": "both", "pages": ["scene", "brain", "tools", "krawl"], "start_page": "scene"}}},
            width=480, height=320,
        )
        shared = {"flipper": {"connected": True, "state": "idle", "line": "USB idle",
                              "actions": [{"id": "scan", "label": "SCAN"}, {"id": "ir", "label": "IR"}]},
                  "plugins": [{"name": "flipper", "status": "active"}]}
        ui.set_shared_state(shared)
        ui.set_page("scene")
        ui.render()
        state = ui.state
        self.assertIn("flipper", state)
        flipper = state["flipper"]
        self.assertIsInstance(flipper, dict)
        controls = any(isinstance(flipper.get(key), (list, tuple, dict)) and flipper.get(key) for key in ("actions", "buttons", "controls"))
        controls = controls or any(state.get(key) for key in ("flipper_buttons", "flipper_controls", "flipper_actions"))
        self.assertTrue(controls, "ui.state['flipper'] has no action controls: %s" % sorted(flipper))

    def test_web_ui_routes_and_status_passthrough(self):
        _require("plugins/flipper.py")
        _assert_area_ok(self, "web")
        source = (ROOT / "web_ui.py").read_text(encoding="utf-8")
        self.assertIn('"/api/flipper"', source) if '"/api/flipper"' in source else self.assertIn("'/api/flipper'", source)
        import web_ui

        sample = {"connected": True, "state": "idle", "line": "USB idle", "actions": [{"id": "scan", "label": "SCAN"}]}
        ui = web_ui.ConfigWebUI("config.toml", shared_state={"flipper": dict(sample, battery=88)})
        snapshot = ui._status_snapshot()
        self.assertIn("flipper", snapshot)
        self.assertIsInstance(snapshot["flipper"], dict)

        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text("enabled = true\n", encoding="utf-8")
            calls = []

            def hook(*args, **kwargs):
                calls.append((args, kwargs))
                return {"ok": True, "action": "scan"}

            shared = {"flipper": dict(sample), "flipper_action": hook}
            live = web_ui.ConfigWebUI(config_path, host="127.0.0.1", port=0, shared_state=shared)
            try:
                live.start()
                port = live.server.server_address[1]
                with urlopen("http://127.0.0.1:%d/api/flipper" % port, timeout=10) as response:
                    self.assertNotEqual(response.status, 404)
                    body = json.loads(response.read())
                self.assertIsInstance(body, dict)
                request = Request(
                    "http://127.0.0.1:%d/api/flipper/action" % port,
                    data=json.dumps({"action": "scan", "id": "scan", "name": "scan"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                try:
                    with urlopen(request, timeout=10) as response:
                        status = response.status
                        payload = json.loads(response.read())
                except HTTPError as error:
                    status = error.code
                    payload = json.loads(error.read() or b"{}")
                self.assertNotEqual(status, 404, "POST /api/flipper/action is not routed")
                self.assertIsInstance(payload, dict)
            finally:
                live.stop()

    def test_a2c_brain_has_flipper_and_curiosity_terms_and_config_keys(self):
        from plugins.a2c_brain import A2CBrainPlugin

        terms = tuple(getattr(A2CBrainPlugin, "REWARD_TERMS", ()) or ())
        if "flipper" not in terms and not _have("plugins/flipper.py"):
            raise unittest.SkipTest("Flipper brain tuning is not in this checkout yet")
        _assert_area_ok(self, "brain")
        self.assertIn("flipper", terms)
        self.assertIn("curiosity", terms)
        weights = getattr(A2CBrainPlugin, "DEFAULT_REWARD_WEIGHTS", {}) or {}
        self.assertTrue(any("flipper" in key for key in weights), weights)
        self.assertTrue(any("curio" in key for key in weights), weights)
        with (ROOT / "config.example.toml").open("rb") as handle:
            data = tomllib.load(handle)
        table = data["plugins"]["a2c_brain"]
        self.assertTrue(any("flipper" in key for key in table), "config.example.toml reward keys")
        self.assertTrue(any("curio" in key for key in table), "config.example.toml curiosity keys")
        with tempfile.TemporaryDirectory() as directory:
            plugin = A2CBrainPlugin({"state_path": str(Path(directory) / "a2c_state.json")})
        for key in table:
            if "flipper" in key or "curio" in key:
                self.assertTrue(hasattr(plugin, key), "%s is not read by A2CBrainPlugin" % key)

    def test_experience_replay_exposes_record_replay_checkpoint(self):
        _require("plugins/experience_replay.py")
        _assert_area_ok(self, "replay")
        module = _load_module("plugins/experience_replay.py", "loki_experience_replay_contract_test")
        names = set()
        for name, obj in vars(module).items():
            if name.startswith("_"):
                continue
            if isinstance(obj, type):
                for method, member in vars(obj).items():
                    if not method.startswith("_") and callable(member):
                        names.add(method.lower())
            elif callable(obj):
                names.add(name.lower())
        self.assertTrue(any("record" in name for name in names), names)
        self.assertTrue(any(("replay" in name or "sample" in name or "priorit" in name) for name in names), names)
        self.assertTrue(any("checkpoint" in name or ("best" in name and "brain" in name) for name in names), names)

    def test_docs_flipper_and_inventory_list_restored_assets(self):
        missing_docs = [rel for rel in ("docs/FLIPPER.md", "docs/flipper-inventory.md") if not _have(rel)]
        if missing_docs:
            raise unittest.SkipTest("Flipper docs are not in this checkout yet: %s" % ", ".join(missing_docs))
        report = check_flipper.run_checks(ROOT, only="docs")
        pending_legal = {Path(rel).name for rel in check_flipper.LEGAL_DOCS if not (ROOT / rel).is_file()}
        broken = check_flipper.broken_flipper_links(check_flipper._Context(ROOT)) or []
        failures = []
        for item in report["checks"]:
            if item["ok"]:
                continue
            if item["id"] == "docs.flipper_md_links" and pending_legal and broken and all(t in pending_legal for t in broken):
                continue
            failures.append("%s: %s" % (item["id"], item["message"]))
        self.assertEqual(failures, [], "Flipper docs checks failed:\n" + "\n".join(failures))
        readme = (ROOT / "README.md").read_text(encoding="utf-8", errors="replace")
        self.assertIn("FLIPPER.md", readme)
        inventory = (ROOT / "docs" / "flipper-inventory.md").read_text(encoding="utf-8", errors="replace")
        self.assertIn("flipper_uart", inventory)
        self.assertIn("restor", inventory.lower())

    def test_roster_checks_on_this_tree(self):
        report = check_flipper.run_checks(ROOT, only="roster")
        failures = ["%s: %s" % (c["id"], c["message"]) for c in report["checks"] if not c["ok"]]
        self.assertTrue(report["ok"], "Flipper roster checks failed:\n" + "\n".join(failures))
        by_id = {c["id"]: c for c in report["checks"]}
        manifest = (ROOT / "tools" / "engine_ids.txt").read_text(encoding="utf-8")
        rows = [line for line in manifest.splitlines() if line.strip() and not line.strip().startswith("#")]
        self.assertIn(
            "%d engines in sync with tools/engine_ids.txt" % len(rows),
            by_id["roster.engine_registry_sync"]["message"],
        )
        landed = any((ROOT / rel).is_file() for rel in ("plugins/h4x_tools.py", "docs/H4X_TOOLS.md"))
        h4x_message = by_id["roster.h4x_tools"]["message"]
        if landed:
            self.assertIn("h4x_tools", h4x_message)
            self.assertIn("compiles", h4x_message)
        else:
            self.assertIn("not in this checkout", h4x_message)

    def test_full_flipper_contract_passes_on_this_tree(self):
        missing = _missing_parts()
        if missing:
            raise unittest.SkipTest("Flipper parts not in this checkout yet: %s" % ", ".join(missing))
        only = ",".join(FLIPPER_AREAS)
        report = check_flipper.run_checks(ROOT, only=only)
        pending_legal = {Path(rel).name for rel in check_flipper.LEGAL_DOCS if not (ROOT / rel).is_file()}
        broken = check_flipper.broken_flipper_links(check_flipper._Context(ROOT)) or []
        failures = []
        for item in report["checks"]:
            if item["ok"]:
                continue
            if item["id"] == "docs.flipper_md_links" and pending_legal and broken and all(t in pending_legal for t in broken):
                continue
            failures.append("%s: %s" % (item["id"], item["message"]))
        self.assertEqual(failures, [], "Flipper contract failures:\n" + "\n".join(failures))
        self.assertEqual(report["total"], len(EXPECTED_IDS) - 6)
        proc = _run_cli("--only", only, "--json")
        parsed = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, 0 if parsed["ok"] else 1, proc.stdout[-1500:])
        self.assertEqual(parsed["failed_ids"] == [], parsed["ok"])

    def test_release_checks_report_on_this_tree(self):
        report = check_flipper.run_checks(ROOT, only="release")
        self.assertEqual(
            [c["id"] for c in report["checks"]],
            [
                "release.no_legacy_engine_refs",
                "release.mimikatz_clone_boot",
                "release.legal_docs",
                "release.game_only_setup",
                "release.clean_tree",
                "release.hygiene_and_rebuild",
            ],
        )
        for item in report["checks"]:
            self.assertTrue(item["message"].strip(), item)
        proc = _run_cli("--only", "release", "--json")
        self.assertEqual(proc.returncode, 0 if report["ok"] else 1, proc.stderr[-400:])
        parsed = json.loads(proc.stdout)
        self.assertEqual(parsed["ok"], report["ok"])
        self.assertEqual(parsed["failed_ids"], report["failed_ids"])
        if report["ok"]:
            self.assertIn("OK", report["summary"])
        else:
            self.assertIn("FAIL", report["summary"])
            legacy = next(c for c in report["checks"] if c["id"] == "release.no_legacy_engine_refs")
            if not legacy["ok"]:
                self.assertIn(".py:", legacy["message"])

    def test_mimikatz_clone_auto_starts_on_boot(self):
        report = check_flipper.run_checks(ROOT, only="release.mimikatz_clone_boot")
        item = report["checks"][0]
        self.assertTrue(item["ok"], item["message"])
        source = (ROOT / "plugins" / "capture_engines.py").read_text(encoding="utf-8")
        self.assertIn("discover=mimikatz_clone_binary", source)
        self.assertIn('"/opt/loki"', source)

    def test_release_hygiene_and_rebuild_check(self):
        report = check_flipper.run_checks(ROOT, only="release.hygiene_and_rebuild")
        self.assertEqual([c["id"] for c in report["checks"]], ["release.hygiene_and_rebuild"])
        item = report["checks"][0]
        rebuild = ROOT / "docs" / "REBUILD.md"
        if rebuild.is_file():
            self.assertTrue(item["ok"], item["message"])
            self.assertIn("REBUILD.md", item["message"])
            self.assertIn("repo_audit", item["message"].lower())
        else:
            self.assertFalse(item["ok"], item["message"])
            self.assertIn("docs/REBUILD.md", item["message"])

    def test_release_tree_has_no_local_state_files(self):
        report = check_flipper.run_checks(ROOT, only="release.clean_tree")
        item = report["checks"][0]
        self.assertTrue(item["ok"], item["message"])

    def test_legal_docs_are_linked_once_present(self):
        docs = ("LICENSE", "NOTICE.md", "docs/LEGAL.md", "docs/CASELAW.md", "docs/KRAWL.md")
        missing = [rel for rel in docs if not (ROOT / rel).is_file()]
        if missing:
            raise unittest.SkipTest("legal docs not in this checkout yet: %s" % ", ".join(missing))
        report = check_flipper.run_checks(ROOT, only="release.legal_docs")
        item = report["checks"][0]
        self.assertTrue(item["ok"], item["message"])
        readme = (ROOT / "README.md").read_text(encoding="utf-8", errors="replace")
        for rel in docs:
            self.assertIn(rel.rsplit("/", 1)[-1], readme)

    def test_game_only_install_mode_once_present(self):
        report = check_flipper.run_checks(ROOT, only="release.game_only_setup")
        item = report["checks"][0]
        source = (ROOT / "tools" / "loki_setup.py").read_text(encoding="utf-8", errors="replace")
        has_mode = any(
            needle in source.lower() for needle in ("--game-only", "game-only", "game_only", "gameonly")
        ) or "--game" in source
        if not has_mode:
            raise unittest.SkipTest("tools/loki_setup.py has no game-only install mode yet")
        self.assertTrue(item["ok"], item["message"])


if __name__ == "__main__":
    unittest.main()
