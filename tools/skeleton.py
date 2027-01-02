#!/usr/bin/env python3
"""Loki public skeleton: what ships, what never ships, and how to rebuild it.

Four read-only subcommands, stdlib only:

  manifest   the public tree grouped (game core, dragon, plugins, templates,
             scripts, tools, docs, tests, payloads, firmware, legal, repo
             meta) and the things that never ship (config.toml, keys,
             handshakes/captures, runtime state, replay jsonl, engine
             binaries), with what this checkout actually contains.
  check      the release gate: runs tools/repo_audit.py's audit over the
             release set (tracked + untracked, not ignored) and also requires
             config.toml to be absent from it.
             exit 0 clean, 1 findings, 2 usage error.
  plan       the exact git command sequence for one orphan commit on its own
             branch, an annotated tag, a backup bundle outside the repo and
             the push to the upstream remote. The commit/tag messages are
             checked for trailer lines and secret patterns first.
  commands   the ordered rebuild chain from git clone to a verified install.
             Every ./loki-setup flag is probed against the real
             tools/loki_setup.py in this checkout; when a newer flag or step
             command is not there yet, the equivalent that exists is used and
             the step is marked as a fallback.

Run: python3 tools/skeleton.py <manifest|check|plan|commands> [--json]

Read-only: no network, nothing written into the repo. Exit codes: 0 ok,
1 the check/manifest found a blocker, 2 usage error.
"""

from __future__ import annotations

import argparse
import fnmatch
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

TOOL_VERSION = "1.0"
REPO_ROOT = Path(__file__).resolve().parent.parent
UPSTREAM_URL = "https://github.com/Fomorianshifter/Loki.git"
UPSTREAM_REMOTE = "upstream"
DEFAULT_BRANCH = "public-release"
DEFAULT_TAG = "v1.0.0"
DEFAULT_MESSAGE = "Loki 1.0.0 - public skeleton + rebuild commands"
DEFAULT_BUNDLE = "../Loki-backup-$(date +%Y%m%d).bundle"
REBUILD_DOC = "docs/REBUILD.md"


class SkeletonError(Exception):
    """A subcommand cannot do its job (bad input, missing tool)."""


# ---------------------------------------------------------------------------
# What ships: grouped patterns (required = must match >= 1 file, extra = more)
# ---------------------------------------------------------------------------

SHIP_GROUPS = (
    {
        "id": "game-core",
        "title": "Game core: runtime, screen, dashboard, config template",
        "required": (
            "main.py",
            "themes.py",
            "loki_ui.py",
            "loki_tiles.py",
            "display.py",
            "loki_config.py",
            "loki_recovery.py",
            "loki_control_api.py",
            "loki_coerce.py",
            "web_ui.py",
            "loki-setup",
            "loki.service",
            "update.sh",
            "start.sh",
            "diagnose.sh",
            "requirements.txt",
            "config.example.toml",
            "config.local.toml.example",
            "README.md",
        ),
        "extra": ("templates/**",),
    },
    {
        "id": "dragon",
        "title": "Dragon: growth state, v2 sprite art, animation, touch",
        "required": (
            "dragon/__init__.py",
            "dragon/animation.py",
            "dragon/state.py",
            "dragon/touch.py",
            "plugins/loki_animation.py",
            "plugins/dragon_art.py",
            "docs/dragon_motion_strip.png",
        ),
        "extra": ("dragon/**",),
    },
    {
        "id": "plugins",
        "title": "Plugins: A2C brain, companions, pet actions, controls, themes, capture engines, BadUSB",
        "required": (
            "plugins/loki_animation.py",
            "plugins/dragon_art.py",
            "plugins/themes.py",
            "plugins/display-password.py",
            "plugins/a2c_brain.py",
            "plugins/capture_engines.py",
            "plugins/companions.py",
            "plugins/companion_brain.py",
            "plugins/pet_actions.py",
            "plugins/krawl_honeypot.py",
            "plugins/memtemp.py",
            "plugins/loki_controls.py",
            "plugins/badusb.py",
            "plugins/_standins.py",
        ),
        "extra": ("plugins/*.py",),
        "note": "every plugins/*.py in the checkout is listed, including ones added later (the Flipper bridge plugins/flipper.py when present)",
    },
    {
        "id": "templates",
        "title": "Web dashboard templates",
        "required": ("templates/index.html", "templates/stats.html", "templates/badusb.html"),
        "extra": ("templates/*",),
    },
    {
        "id": "scripts",
        "title": "Helper scripts",
        "required": (
            "scripts/loki-recover.sh",
            "scripts/setup_badusb_gadget.sh",
            "scripts/setup_krawl_pi.sh",
            "scripts/capture_screenshots.py",
        ),
        "extra": ("scripts/*",),
    },
    {
        "id": "tools",
        "title": "Tools: setup, installers, preflight, selfcheck, audit, catalog, skeleton",
        "required": (
            "tools/loki_setup.py",
            "tools/preflight.py",
            "tools/selfcheck.py",
            "tools/install_capture_engines.sh",
            "tools/provision_engines.sh",
            "tools/engine_ids.py",
            "tools/engine_ids.txt",
            "tools/repo_audit.py",
            "tools/badusb_catalog.py",
            "tools/diagnose_white.py",
            "tools/gen_config.py",
            "tools/loki_recover.sh",
            "tools/skeleton.py",
            "tools/README.md",
        ),
        "extra": ("tools/*",),
    },
    {
        "id": "docs",
        "title": "Docs: setup, rebuild, release, recovery, legal, catalog, screenshots",
        "required": (
            "docs/SETUP.md",
            "docs/REBUILD.md",
            "docs/RELEASE.md",
            "docs/LEGAL.md",
            "docs/recovery.md",
            "docs/companions.md",
            "docs/control_plane.md",
            "docs/badusb-payloads.md",
            "docs/screenshots/README.md",
        ),
        "extra": ("docs/**",),
        "note": "companion docs that ship when present: docs/CASELAW.md, docs/FLIPPER.md, docs/KRAWL.md, docs/flipper-inventory.md",
    },
    {
        "id": "tests",
        "title": "Unit tests",
        "required": ("tests/__init__.py", "tests/test_skeleton.py", "tests/test_repo_audit.py"),
        "extra": ("tests/test_*.py",),
    },
    {
        "id": "payloads",
        "title": "BadUSB DuckyScript payload library",
        "required": ("payloads/badusb/README.md",),
        "extra": ("payloads/badusb/*.duck", "payloads/**"),
    },
    {
        "id": "caplets",
        "title": "bettercap caplets bundle: official tree, community repos, Loki presets, index",
        "required": (
            "caplets/LOKI.md",
            "caplets/SOURCES.json",
            "caplets/INDEX.md",
            "caplets/loki-autostart.cap",
            "caplets/hstshijack/hstshijack.cap",
            "caplets/netmon.cap",
        ),
        "extra": ("caplets/**",),
        "note": "140 caplets: official bettercap/caplets at the root, community/<owner>--<repo>/ collections, loki-*.cap presets; INDEX.md and SOURCES.json list every file and source",
    },
    {
        "id": "firmware",
        "title": "C firmware layer: HAL/drivers, build files, network profile, Krawl deploy, Flipper assets",
        "required": (
            "Makefile",
            "main.c",
            "loki_life.c",
            "core/loki",
            "deploy/krawl/docker-compose.yml",
            "deploy/krawl/config.yaml",
            "deploy/krawl/krawl.env.example",
        ),
        "extra": (
            "*.c",
            "*.h",
            "build.bat",
            "build.ps1",
            "network/**",
            "deploy/krawl/**",
            "drivers/**",
            "flipper/**",
        ),
    },
    {
        "id": "legal",
        "title": "Legal and contribution docs",
        "required": ("LICENSE", "NOTICE.md", "SECURITY.md", "CONTRIBUTING.md"),
        "extra": ("docs/LEGAL.md", "docs/CASELAW.md"),
    },
    {
        "id": "repo-meta",
        "title": "Repo metadata: gitignore, hooks, workflows, editor config, project docs, KiCad",
        "required": (".gitignore", ".github/workflows/audit.yml", ".githooks/pre-commit"),
        "extra": (
            ".github/**",
            ".githooks/**",
            ".vscode/**",
            "*.md",
            "Doxyfile",
            "*.kicad_pcb",
            "*.kicad_sch",
        ),
    },
)


# ---------------------------------------------------------------------------
# What never ships: rules are ("exact"|"prefix"|"suffix"|"basename_glob"|
# "segment"|"glob", value); allow entries are rel paths or basenames kept on
# purpose (templates, payloads, screenshots).
# ---------------------------------------------------------------------------

NEVER_SHIPS = (
    {
        "id": "local-config",
        "title": "Local working config",
        "why": "your copy of config.example.toml; may hold keys. ./loki-setup installs it on the device, it never goes in git",
        "rules": (
            ("exact", "config.toml"),
            ("basename_glob", "config.toml.bak-*"),
            ("basename_glob", "config.toml.broken-*"),
            ("suffix", ".bak"),
        ),
        "allow": (),
    },
    {
        "id": "keys",
        "title": "Keys, overlays and secret files",
        "why": "real keys live in config.local.toml (gitignored, merged over config.toml at boot) or in environment variables; only *.example templates ship",
        "rules": (
            ("exact", "config.local.toml"),
            ("exact", ".env"),
            ("basename_glob", ".env.*"),
            ("basename_glob", "secrets.*"),
            ("prefix", "secrets/"),
            ("suffix", ".pem"),
            ("suffix", ".key"),
            ("suffix", ".p12"),
            ("suffix", ".pfx"),
            ("basename_glob", "id_rsa*"),
            ("basename_glob", "id_ed25519*"),
            ("exact", "krawl.env"),
            ("exact", "deploy/krawl/krawl.env"),
            ("basename_glob", "known_hosts"),
        ),
        "allow": (
            ".env.example",
            ".env.sample",
            ".env.template",
            "config.local.toml.example",
            "deploy/krawl/krawl.env.example",
            "caplets/**",
        ),
    },
    {
        "id": "captures",
        "title": "Captured handshakes and cracked output",
        "why": "captured Wi-Fi data stays on the device: handshakes/, captures/, *.pcap / *.22000 / *.potfile",
        "rules": (
            ("prefix", "handshakes/"),
            ("prefix", "captures/"),
            ("prefix", "potfiles/"),
            ("suffix", ".pcap"),
            ("suffix", ".pcapng"),
            ("suffix", ".cap"),
            ("suffix", ".hccapx"),
            ("suffix", ".22000"),
            ("suffix", ".16800"),
            ("suffix", ".pmkid"),
            ("suffix", ".potfile"),
            ("suffix", ".cracked"),
            ("suffix", ".pcap.gz"),
            ("suffix", ".cap.gz"),
        ),
        "allow": ("caplets/**",),
    },
    {
        "id": "state",
        "title": "Runtime state JSON",
        "why": "per-device state written by the plugins (~/.local/share/loki/*, /var/lib/loki/dragon_state.json): a2c_state.json, pet_state.json, companions.json, companion_brain.json, theme.txt, seen_cracks.json, best-brain checkpoints",
        "rules": (
            ("basename_glob", "*_state.json"),
            ("basename_glob", "*.state.json"),
            ("exact", "a2c_state.json"),
            ("exact", "pet_state.json"),
            ("exact", "companions.json"),
            ("exact", "companion_brain.json"),
            ("exact", "theme.txt"),
            ("exact", "seen_cracks.json"),
            ("exact", "badusb_state.json"),
            ("basename_glob", "*.best.json"),
            ("basename_glob", "*.best.prev.json"),
            ("basename_glob", "*.prev.json"),
        ),
        "allow": ("caplets/**",),
    },
    {
        "id": "replay",
        "title": "Experience replay log",
        "why": "the A3C replay journal (~/.local/share/loki/experience_replay.jsonl) and its JSONL checkpoints: device-only",
        "rules": (("basename_glob", "experience_replay.jsonl"), ("suffix", ".jsonl")),
        "allow": (),
    },
    {
        "id": "engine-binaries",
        "title": "Engine binaries and build output",
        "why": "the 16 capture engines (bettercap, kismet, wifite2, airgeddon, airodump-ng, msfconsole, mimikatz/pypykatz, marauder, gpspipe, hcxpcapngtool, hashcat, wpa_sec, onlinehashcrack, webgpsmap, wigle, h4x-tools/h4xtools.py) are installed on your device by the installers (apt / git / pip / Rapid7) - never committed; same for mimikatz and h4x-tools clones, *.exe, *.fap builds, venvs and build dirs",
        "rules": (
            ("suffix", ".exe"),
            ("suffix", ".fap"),
            ("prefix", "mimikatz/"),
            ("prefix", "h4x-tools/"),
            ("prefix", "h4x_tools/"),
            ("segment", "dist"),
            ("segment", ".venv"),
            ("segment", "venv"),
            ("segment", "build"),
            ("segment", "node_modules"),
            ("segment", "__pycache__"),
            ("suffix", ".pyc"),
            ("suffix", ".so"),
            ("suffix", ".elf"),
            ("suffix", ".o"),
        ),
        "allow": ("core/loki", "caplets/**"),
    },
    {
        "id": "logs-db",
        "title": "Databases, logs and runtime directories",
        "why": "runtime output: Krawl's database and logs, *.db / *.sqlite, *.log, *.pid, deploy/krawl data dirs",
        "rules": (
            ("suffix", ".db"),
            ("suffix", ".sqlite"),
            ("suffix", ".sqlite3"),
            ("suffix", ".log"),
            ("suffix", ".pid"),
            ("prefix", "logs/"),
            ("prefix", "state/"),
            ("prefix", "backups/"),
            ("prefix", "deploy/krawl/data/"),
            ("prefix", "deploy/krawl/logs/"),
            ("prefix", "deploy/krawl/backups/"),
        ),
        "allow": ("caplets/**",),
    },
)


# ---------------------------------------------------------------------------
# Path matching helpers
# ---------------------------------------------------------------------------


def _posix(rel):
    return str(rel).replace("\\", "/")


def match_path(rel, pattern):
    """Match a release-set path against exact, dir and segment-wildcard patterns.

    "*" matches inside one path segment only, "**" or a trailing "/**" matches
    any depth, a trailing "/" is a directory prefix.
    """
    rel = _posix(rel)
    pattern = _posix(pattern)
    if pattern.endswith("/**"):
        prefix = pattern[:-3].rstrip("/")
        return rel == prefix or rel.startswith(prefix + "/")
    if pattern.endswith("/"):
        return rel.startswith(pattern)
    rel_parts = rel.split("/")
    pat_parts = pattern.split("/")
    if len(pat_parts) != len(rel_parts):
        return False
    return all(fnmatch.fnmatchcase(part, pat) for part, pat in zip(rel_parts, pat_parts))


def _rule_matches(rel, rule):
    kind, value = rule
    rel = _posix(rel)
    low = rel.lower()
    base = rel.rsplit("/", 1)[-1]
    if kind == "exact":
        return rel == value
    if kind == "prefix":
        return rel.startswith(value)
    if kind == "suffix":
        return low.endswith(value.lower())
    if kind == "basename_glob":
        return fnmatch.fnmatchcase(base, value) or fnmatch.fnmatchcase(base.lower(), value.lower())
    if kind == "segment":
        return value in rel.split("/")
    if kind == "glob":
        return match_path(rel, value)
    raise ValueError("unknown never-ships rule kind: %r" % (kind,))


def _is_allowed(rel, allow):
    rel = _posix(rel)
    base = rel.rsplit("/", 1)[-1]
    for item in allow or ():
        if rel == item or base == item:
            return True
        if "*" in item or "?" in item or "[" in item:
            # Path globs ("caplets/**") or basename globs ("*.example")
            if match_path(rel, item) or fnmatch.fnmatchcase(base, item):
                return True
    return False


def never_match(rel):
    """Entry ids of NEVER_SHIPS that this release-set path matches."""
    hits = []
    for entry in NEVER_SHIPS:
        if _is_allowed(rel, entry["allow"]):
            continue
        if any(_rule_matches(rel, rule) for rule in entry["rules"]):
            hits.append(entry["id"])
    return hits


def _rule_label(rule):
    kind, value = rule
    if kind == "exact":
        return value
    if kind == "prefix":
        return value + "**"
    if kind == "suffix":
        return "*" + value
    if kind == "basename_glob":
        return value + "  (any folder)"
    if kind == "segment":
        return value + "/  (any folder)"
    if kind == "glob":
        return value
    return str(value)


def _entry_labels(entry):
    labels = [_rule_label(rule) for rule in entry["rules"]]
    labels = [label for i, label in enumerate(labels) if label not in labels[:i]]
    return labels


# ---------------------------------------------------------------------------
# repo_audit.py access (the audit logic lives there; this only drives it)
# ---------------------------------------------------------------------------


def load_repo_audit():
    """Import tools/repo_audit.py from this checkout without writing bytecode."""
    path = Path(__file__).resolve().parent / "repo_audit.py"
    if not path.is_file():
        raise SkeletonError("tools/repo_audit.py is missing next to skeleton.py: %s" % path)
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location("_loki_repo_audit", str(path))
        if spec is None or spec.loader is None:
            raise SkeletonError("cannot load %s" % path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except SkeletonError:
        raise
    except Exception as exc:  # pragma: no cover - broken checkout only
        raise SkeletonError("cannot import %s: %s" % (path, exc))
    finally:
        sys.dont_write_bytecode = prev
    return module


def _release_files(root, ra=None):
    ra = ra or load_repo_audit()
    files, meta = ra.candidate_files(Path(root), include_ignored=False)
    return [rel for rel, _path, _tracked in files], meta


# ---------------------------------------------------------------------------
# manifest
# ---------------------------------------------------------------------------


def build_manifest(root=None):
    root = Path(root).resolve() if root else REPO_ROOT
    ra = load_repo_audit()
    rels, meta = _release_files(root, ra)
    rel_set = set(rels)

    groups = []
    classified = set()
    missing = []
    for spec in SHIP_GROUPS:
        patterns = tuple(spec["required"]) + tuple(spec.get("extra", ()))
        matched = sorted(rel for rel in rels if any(match_path(rel, pat) for pat in patterns))
        req_missing = []
        for pat in spec["required"]:
            if not any(match_path(rel, pat) for rel in rels):
                req_missing.append(pat)
        missing.extend("%s: %s" % (spec["id"], pat) for pat in req_missing)
        classified.update(matched)
        groups.append(
            {
                "id": spec["id"],
                "title": spec["title"],
                "files": matched,
                "count": len(matched),
                "missing_required": req_missing,
                "note": spec.get("note", ""),
            }
        )

    never = []
    leaks = []
    leak_ids = {}
    for entry in NEVER_SHIPS:
        found = sorted(rel for rel in rels if entry["id"] in never_match(rel))
        for rel in found:
            leaks.append(rel)
            leak_ids.setdefault(rel, []).append(entry["id"])
        never.append(
            {
                "id": entry["id"],
                "title": entry["title"],
                "why": entry["why"],
                "patterns": _entry_labels(entry),
                "found_in_release": found,
            }
        )

    unclassified = sorted(rel for rel in rels if rel not in classified and rel not in leak_ids)
    if unclassified:
        groups.append(
            {
                "id": "other",
                "title": "Other release-set files (not matched by a named group)",
                "files": unclassified,
                "count": len(unclassified),
                "missing_required": [],
                "note": "",
            }
        )

    ok = not missing and not leaks
    return {
        "version": 1,
        "tool": "skeleton.py",
        "root": str(root),
        "release_set": {
            "files": len(rels),
            "tracked": meta.get("tracked", 0),
            "untracked": meta.get("untracked", 0),
            "git": bool(meta.get("available")),
        },
        "ships": groups,
        "never_ships": never,
        "leaks": sorted(set(leaks)),
        "missing_required": missing,
        "unclassified": unclassified,
        "ok": ok,
    }


def format_manifest(data):
    rs = data["release_set"]
    lines = ["Loki public skeleton - manifest", "  root: %s" % data["root"]]
    kind = "git checkout" if rs["git"] else "plain directory (every file is the release set)"
    lines.append(
        "  release set: %d file(s) (%d tracked, %d untracked) - %s"
        % (rs["files"], rs["tracked"], rs["untracked"], kind)
    )
    lines.append("")
    lines.append("SHIPS - the public tree")
    for group in data["ships"]:
        names = [rel for rel in group["files"]]
        head = "  %-10s %4d file(s)  %s" % (group["id"], group["count"], group["title"])
        lines.append(head)
        if names:
            shown = ", ".join(names[:6])
            if len(names) > 6:
                shown += ", ... (+%d more)" % (len(names) - 6)
            lines.append("      " + shown)
        if group.get("note"):
            lines.append("      note: " + group["note"])
        if group.get("missing_required"):
            lines.append("      MISSING required: " + ", ".join(group["missing_required"]))
    lines.append("")
    found_total = sum(len(item["found_in_release"]) for item in data["never_ships"])
    lines.append("NEVER SHIPS - keep out of git (%d found in the release set)" % found_total)
    for entry in data["never_ships"]:
        count = len(entry["found_in_release"])
        lines.append("  %-14s %d found   %s" % (entry["id"], count, entry["title"]))
        lines.append("      patterns: " + ", ".join(entry["patterns"][:14]) + (" ..." if len(entry["patterns"]) > 14 else ""))
        lines.append("      why: " + entry["why"])
        for rel in entry["found_in_release"]:
            lines.append("      LEAK: " + rel)
    if data["missing_required"]:
        lines.append("")
        lines.append("MISSING required files: " + ", ".join(data["missing_required"]))
    lines.append("")
    if data["ok"]:
        lines.append("RESULT: CLEAN - nothing leaked, every required file present")
    else:
        problems = []
        if data["leaks"]:
            problems.append("%d never-ship file(s) in the release set" % len(data["leaks"]))
        if data["missing_required"]:
            problems.append("%d missing required file(s)" % len(data["missing_required"]))
        lines.append("RESULT: ATTENTION - " + "; ".join(problems))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# check (release gate)
# ---------------------------------------------------------------------------


def run_check(root=None):
    root = Path(root).resolve() if root else REPO_ROOT
    ra = load_repo_audit()
    report = ra.run_audit(root, include_ignored=False, history=False, strict=False)
    files, meta = ra.candidate_files(root, include_ignored=False)
    names = [rel for rel, _path, _tracked in files]
    counts = report.get("counts", {})
    out_counts = {
        "secret": int(counts.get("secret", 0)),
        "state": int(counts.get("state", 0)),
        "config": int(counts.get("config", 0)),
        "provenance": int(counts.get("provenance", 0)),
        "review": int(counts.get("review", 0)),
    }
    config_in_release = "config.toml" in names
    config_example_present = "config.example.toml" in names
    findings = []
    for item in report.get("findings", []):
        findings.append(
            {
                "kind": item.get("kind", ""),
                "rule": item.get("rule", ""),
                "path": item.get("path", ""),
                "line": item.get("line"),
                "detail": item.get("detail", ""),
            }
        )
    review = [
        {"kind": item.get("kind", "review"), "rule": item.get("rule", ""), "path": item.get("path", ""), "detail": item.get("detail", "")}
        for item in report.get("review", [])
    ]
    blockers = []
    if out_counts["secret"]:
        blockers.append("%d secret finding(s)" % out_counts["secret"])
    if out_counts["state"]:
        blockers.append("%d state finding(s)" % out_counts["state"])
    if out_counts["config"]:
        blockers.append("%d config finding(s)" % out_counts["config"])
    if out_counts["provenance"]:
        blockers.append("%d provenance finding(s)" % out_counts["provenance"])
    if config_in_release:
        blockers.append("config.toml present in the release set")
    ok = not blockers
    return {
        "version": 1,
        "tool": "skeleton.py",
        "ok": ok,
        "root": str(root),
        "audit": "tools/repo_audit.py",
        "files": len(names),
        "tracked": meta.get("tracked", 0),
        "untracked": meta.get("untracked", 0),
        "git": bool(meta.get("available")),
        "counts": out_counts,
        "config_toml_in_release": config_in_release,
        "config_example_present": config_example_present,
        "config_toml_on_disk": (root / "config.toml").is_file(),
        "blockers": blockers,
        "findings": findings,
        "review": review,
    }


def check_line(report):
    if report["ok"]:
        return (
            "skeleton check: PASS - %d files, 0 secret, 0 state, 0 provenance, config.toml absent"
            % report["files"]
        )
    return "skeleton check: FAIL - %d blocker(s): %s" % (len(report["blockers"]), "; ".join(report["blockers"]))


def format_check(report):
    counts = report["counts"]
    lines = ["skeleton check - %s" % report["root"]]
    kind = "git checkout" if report["git"] else "plain directory (every file is the release set)"
    lines.append(
        "  release set   %d file(s) (%d tracked, %d untracked) - %s"
        % (report["files"], report["tracked"], report["untracked"], kind)
    )

    def mark(n):
        return "ok (%d)" % n if n == 0 else "FAIL (%d)" % n

    lines.append("  secrets       " + mark(counts["secret"]))
    lines.append("  state         " + mark(counts["state"]))
    lines.append(
        "  config        "
        + (
            "ok (0 findings; config.example.toml present)"
            if counts["config"] == 0 and report["config_example_present"]
            else mark(counts["config"])
        )
    )
    lines.append("  provenance     " + mark(counts["provenance"]))
    if report["config_toml_in_release"]:
        lines.append("  config.toml   FAIL - present in the release set (it is local-only; git rm --cached it)")
    else:
        disk = "present, gitignored - not shipped" if report["config_toml_on_disk"] else "not on disk"
        lines.append("  config.toml   absent from the release set (%s)" % disk)
    if report["review"]:
        lines.append("  review        %d note(s) - not blocking (use repo_audit.py --strict to fail on them)" % counts["review"])
        for note in report["review"][:10]:
            loc = note["path"] + (":%s" % note["line"] if note.get("line") else "")
            lines.append("    - %s  %s" % (loc, note["detail"]))
    if report["findings"]:
        lines.append("  findings (%d)" % len(report["findings"]))
        for item in report["findings"]:
            loc = item["path"] + (":%s" % item["line"] if item.get("line") else "")
            lines.append("    %-9s %s  %s" % (item["kind"], loc, item["detail"]))
    lines.append("")
    if report["ok"]:
        lines.append(
            "RESULT: PASS - the release set is clean (0 secret, 0 state, 0 provenance, no config.toml)"
        )
    else:
        lines.append("RESULT: FAIL - " + "; ".join(report["blockers"]))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# commands: probe tools/loki_setup.py and build the rebuild chain
# ---------------------------------------------------------------------------

_FLAG_RE = re.compile(r"--[a-z][a-z0-9-]*")


def _import_by_path(path, name):
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location(name, str(path))
        if spec is None or spec.loader is None:
            raise ImportError("no loader for %s" % path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.dont_write_bytecode = prev


def _run_help(setup_path, root):
    try:
        proc = subprocess.run(
            [sys.executable, "-B", str(setup_path), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            cwd=str(root),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout or ""


def _run_list(setup_path, root):
    try:
        proc = subprocess.run(
            [sys.executable, "-B", str(setup_path), "--list"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            cwd=str(root),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout or ""


def probe_loki_setup(root=None):
    """What the real tools/loki_setup.py in this checkout accepts."""
    root = Path(root).resolve() if root else REPO_ROOT
    setup_path = root / "tools" / "loki_setup.py"
    info = {
        "path": "tools/loki_setup.py",
        "found": setup_path.is_file(),
        "source": "absent",
        "flags": [],
        "steps": [],
        "game_only": False,
        "tools_command": False,
    }
    if not info["found"]:
        return info

    module = None
    try:
        module = _import_by_path(setup_path, "_loki_setup_probe")
    except Exception:
        module = None
    if module is not None:
        info["source"] = "module"
        try:
            parser = module.build_parser()
            info["flags"] = sorted(parser._option_string_actions.keys())
        except Exception:
            pass
        try:
            steps = getattr(module, "STEPS", None) or []
            info["steps"] = [str(getattr(step, "id", step)) for step in steps]
        except Exception:
            pass
        info["game_only"] = ("--game-only" in info["flags"]) or bool(getattr(module, "GAME_ONLY_STEPS", None))
        commands = getattr(module, "STEP_COMMANDS", None)
        try:
            info["tools_command"] = bool(commands) and "tools" in commands
        except TypeError:
            info["tools_command"] = False

    help_text = _run_help(setup_path, root)
    if help_text is not None:
        help_flags = sorted(set(_FLAG_RE.findall(help_text)))
        if not info["flags"] and help_flags:
            info["flags"] = help_flags
        if info["source"] == "absent":
            info["source"] = "help"
        if "--game-only" in help_flags:
            info["game_only"] = True
        if ("loki-setup tools" in help_text) or re.search(r"commands?\s*:\s*[^\n]*\btools\b", help_text, re.I):
            info["tools_command"] = True
        if not info["steps"]:
            match = re.search(r"Steps:\s*(.+)", help_text)
            if match:
                info["steps"] = [part.strip() for part in match.group(1).split(",") if part.strip()]
    if not info["steps"]:
        list_text = _run_list(setup_path, root)
        if list_text:
            info["steps"] = re.findall(r"^\s{2}([a-z][a-z0-9_-]*)\s{2,}", list_text, re.M)
    if info["source"] == "absent":
        info["source"] = "assumed"
    return info


def git_remote_url(root, remote):
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "remote", "get-url", remote],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    url = proc.stdout.strip()
    return url or None


def build_commands(root=None, repo_url=None, caps=None):
    root = Path(root).resolve() if root else REPO_ROOT
    caps = dict(caps) if caps is not None else probe_loki_setup(root)
    if not repo_url:
        repo_url = git_remote_url(root, UPSTREAM_REMOTE) or UPSTREAM_URL

    steps = []

    def add(n, sid, title, command, note="", fallback=False, alternative=None):
        steps.append(
            {
                "n": n,
                "id": sid,
                "title": title,
                "command": command,
                "note": note,
                "fallback": bool(fallback),
                "alternative": alternative,
            }
        )

    add(
        1,
        "clone",
        "Clone the public repo",
        'sudo git clone %s /opt/loki && sudo chown -R "$USER:$USER" /opt/loki && cd /opt/loki' % repo_url,
        "The stock service unit expects /opt/loki; any other checkout works too (loki-setup rewrites the unit for it).",
    )
    if caps.get("game_only"):
        add(
            2,
            "game-only",
            "5-minute path: game screen only",
            "./loki-setup --game-only",
            "dirs, venv, config (installs config.toml from config.example.toml on a fresh clone), service, verify. No engines, no BadUSB, no Krawl.",
        )
    else:
        add(
            2,
            "game-only",
            "5-minute path: game screen only",
            "./loki-setup --skip base,engines,badusb --config-source config.example.toml",
            "tools/loki_setup.py in this checkout has no --game-only yet: the same five steps via --skip, with config.toml installed from config.example.toml (drop --config-source on a re-run to keep your own config.toml).",
            fallback=True,
            alternative="./loki-setup --game-only",
        )
    if caps.get("tools_command"):
        add(
            3,
            "tools",
            "Capture engines on demand (the 16-engine roster, installed on your device)",
            "./loki-setup tools",
            "runs the engines step (tools/install_capture_engines.sh + tools/provision_engines.sh) and verify (engine_ids --check, preflight, selfcheck). After a game-only install run ./loki-setup service once to put the unit's boot-time engine provisioning back.",
        )
    else:
        add(
            3,
            "tools",
            "Capture engines on demand (the 16-engine roster, installed on your device)",
            "./loki-setup engines verify",
            "tools/loki_setup.py in this checkout has no 'tools' command yet: the engines + verify steps named directly. After a game-only install run ./loki-setup service once to put the unit's boot-time engine provisioning back.",
            fallback=True,
            alternative="./loki-setup tools",
        )
    add(
        4,
        "badusb",
        "BadUSB HID gadget + payload folder",
        "./loki-setup badusb",
        "dwc2 overlay + scripts/setup_badusb_gadget.sh + ~/.local/share/loki/badusb/payloads. Reboot and re-run if /dev/hidg0 is not there yet.",
    )
    add(
        5,
        "krawl",
        "Krawl honeypot (optional)",
        "./loki-setup krawl",
        "Optional: runs scripts/setup_krawl_pi.sh (Docker when present, else a native venv + loki-krawl.service). Skip it if you do not run the honeypot.",
    )
    add(
        6,
        "config-copy",
        "Copy the shipped example config",
        "cp -n config.example.toml config.toml",
        "No-clobber (-n): skips when config.toml already exists (step 2 installs it on a fresh clone). config.toml is gitignored - never commit it.",
    )
    if (root / "config.local.toml.example").is_file():
        key_cmd = "cp -n config.local.toml.example config.local.toml && $EDITOR config.local.toml"
        key_note = (
            "Put your API keys in config.local.toml (gitignored, deep-merged over config.toml at boot). "
            "Or use environment variables instead: LOKI_WPA_SEC_API_KEY, LOKI_OHC_EMAIL, WIGLE_API_NAME, WIGLE_API_TOKEN."
        )
    else:
        key_cmd = "$EDITOR config.local.toml"
        key_note = (
            "Create config.local.toml (gitignored, deep-merged over config.toml at boot) and put your API keys there. "
            "Or use environment variables instead: LOKI_WPA_SEC_API_KEY, LOKI_OHC_EMAIL, WIGLE_API_NAME, WIGLE_API_TOKEN."
        )
    add(7, "keys", "Keys: config.local.toml (never committed)", key_cmd, key_note)
    add(
        8,
        "restart",
        "Restart Loki",
        "sudo systemctl restart loki.service",
        "Every start re-runs the unit's ExecStartPre: tools/provision_engines.sh --quiet and tools/preflight.py --quiet.",
    )
    add(
        9,
        "preflight",
        "Check every engine and radio",
        "python3 tools/preflight.py",
        "One line per engine; exit 0 even when an engine is missing (--strict turns a missing engine into exit 1).",
    )
    add(
        10,
        "selfcheck",
        "Check config, UI knobs and the A2C reward",
        "python3 tools/selfcheck.py -q",
        "Read-only: engines, bettercap pcap path, scene/pages, simulated reward tick. exit 0 = no hard problem.",
    )

    notes = []
    if not caps.get("found"):
        notes.append(
            "tools/loki_setup.py was not found under this root: the chain uses the flags every Loki checkout accepts (--skip, engines verify, badusb, krawl)."
        )
    else:
        missing_caps = []
        if not caps.get("game_only"):
            missing_caps.append("--game-only")
        if not caps.get("tools_command"):
            missing_caps.append("the 'tools' step command")
        if missing_caps:
            notes.append(
                "tools/loki_setup.py in this checkout has no %s yet: the flagged step(s) use the equivalent this version accepts (fallback: true; the alternative field names the newer form)."
                % " and ".join(missing_caps)
            )
        else:
            notes.append(
                "tools/loki_setup.py supports --game-only and the 'tools' command: every ./loki-setup line above is used as written."
            )
    notes.append(
        "Flags were probed against the real tools/loki_setup.py in this checkout (source: %s)." % caps.get("source", "assumed")
    )
    notes.append("Docs: %s. Run 'python3 tools/skeleton.py check' before any push." % REBUILD_DOC)
    return {
        "version": 1,
        "tool": "skeleton.py",
        "root": str(root),
        "repo_url": repo_url,
        "loki_setup": {
            "found": bool(caps.get("found")),
            "source": caps.get("source", "assumed"),
            "game_only": bool(caps.get("game_only")),
            "tools_command": bool(caps.get("tools_command")),
            "steps": list(caps.get("steps") or []),
        },
        "steps": steps,
        "notes": notes,
    }


def format_commands(data):
    lines = ["Loki rebuild commands - from git clone to a verified install"]
    lines.append("root: %s" % data["root"])
    ls = data["loki_setup"]
    if ls["found"]:
        lines.append(
            "tools/loki_setup.py: --game-only=%s, tools command=%s (probed: %s)"
            % ("yes" if ls["game_only"] else "no", "yes" if ls["tools_command"] else "no", ls["source"])
        )
    else:
        lines.append("tools/loki_setup.py: not found under this root (using the flags every checkout accepts)")
    for st in data["steps"]:
        lines.append("")
        head = "%2d. %s" % (st["n"], st["title"])
        if st.get("fallback"):
            head += "   [fallback form; newer: %s]" % st.get("alternative", "")
        lines.append(head)
        for cmd_line in st["command"].split("\n"):
            lines.append("      " + cmd_line)
        if st.get("note"):
            lines.append("      # " + st["note"])
    if data["notes"]:
        lines.append("")
        for note in data["notes"]:
            lines.append("note: " + note)
    return "\n".join(lines)


def raw_command_lines(data):
    lines = []
    for st in data["steps"]:
        for cmd_line in st["command"].split("\n"):
            if cmd_line.strip():
                lines.append(cmd_line.strip())
    return lines


# ---------------------------------------------------------------------------
# plan: single orphan commit, tag, backup bundle outside the repo, push
# ---------------------------------------------------------------------------

TRAILER_RULES = (
    ("co-author trailer", re.compile(r"^\s*co[\s_-]?authored[\s_-]?by\s*:", re.I | re.M)),
    ("sign-off trailer", re.compile(r"^\s*signed[\s_-]?off[\s_-]?by\s*:", re.I | re.M)),
    ("generated-by trailer", re.compile(r"^\s*gen[a-z]?erated[\s_-]?by\s*:", re.I | re.M)),
)


def message_trailers(text):
    """Names of trailer lines found in a commit/tag message (empty when clean)."""
    return [label for label, rx in TRAILER_RULES if rx.search(text or "")]


def message_secret_hits(text):
    """Secret findings in a commit/tag message, using repo_audit's rules."""
    ra = load_repo_audit()
    return ra._scan_secrets_in_text("commit message", text or "")


def _dq(text):
    out = str(text).replace("\\", "\\\\").replace('"', '\\"')
    return '"' + out + '"'


def build_plan(
    root=None,
    branch=DEFAULT_BRANCH,
    tag=DEFAULT_TAG,
    message=DEFAULT_MESSAGE,
    tag_message=None,
    remote=UPSTREAM_REMOTE,
    bundle=DEFAULT_BUNDLE,
):
    root = Path(root).resolve() if root else REPO_ROOT
    branch = str(branch or "").strip()
    tag = str(tag or "").strip()
    message = str(message if message is not None else DEFAULT_MESSAGE)
    if not branch:
        raise SkeletonError("--branch must not be empty")
    if not tag:
        raise SkeletonError("--tag must not be empty")
    if not message.strip():
        raise SkeletonError("the commit message is empty")
    if tag_message is None:
        tag_message = "Loki %s" % tag[1:] if tag.startswith("v") else "Loki %s" % tag
    if not str(tag_message).strip():
        raise SkeletonError("the tag message is empty")
    for label, text in (("commit message", message), ("tag message", str(tag_message))):
        trailers = message_trailers(text)
        if trailers:
            raise SkeletonError(
                "%s carries a trailer line (%s); the plan keeps messages plain - remove it"
                % (label, ", ".join(trailers))
            )
        hits = message_secret_hits(text)
        if hits:
            raise SkeletonError(
                "%s looks like it contains a secret (%s); use a plain message"
                % (label, "; ".join(hit.get("detail", "secret") for hit in hits))
            )
    if not str(remote or "").strip():
        raise SkeletonError("--remote must not be empty")
    if not str(bundle or "").strip():
        raise SkeletonError("--bundle must not be empty")

    remote_url_value = git_remote_url(root, remote)
    q_branch = branch
    q_tag = tag
    bundle_q = _dq(bundle)

    steps = [
        {
            "n": 0,
            "id": "gate",
            "title": "Release gate: 0 secret, 0 state, 0 provenance, config.toml absent",
            "command": "python3 tools/skeleton.py check",
            "note": "exit 0 = PASS. Stop here if it prints FAIL.",
        },
        {
            "n": 1,
            "id": "status",
            "title": "Review what will be committed",
            "command": "git status --short",
            "note": "ignored files (config.toml, state, captures) do not show: only the release set ships.",
        },
        {
            "n": 2,
            "id": "orphan",
            "title": "Start a branch with no parent history",
            "command": "git branch -D %s 2>/dev/null || true\ngit checkout --orphan %s" % (q_branch, q_branch),
            "note": "keeps the working tree; the old history stays in your bundle and reflog until the push",
        },
        {
            "n": 3,
            "id": "stage",
            "title": "Stage the release tree",
            "command": "git add -A\ngit status --short",
            "note": "every tracked + untracked-not-ignored file becomes part of the single commit",
        },
        {
            "n": 4,
            "id": "commit",
            "title": "The single orphan commit (plain message, no trailers)",
            "command": "git commit -m %s" % _dq(message),
            "note": "root commit: no parent, no trailer lines, no secret patterns",
        },
        {
            "n": 5,
            "id": "tag",
            "title": "Annotated tag on that commit",
            "command": "git tag -f -a %s -m %s" % (q_tag, _dq(tag_message)),
            "note": "-f re-points the tag if an earlier attempt created it",
        },
        {
            "n": 6,
            "id": "bundle",
            "title": "Backup bundle OUTSIDE the repo",
            "command": "git bundle create %s --all\ngit bundle verify %s" % (bundle_q, bundle_q),
            "note": "the ../ path keeps it outside the checkout; it holds --all refs, including the old history",
        },
        {
            "n": 7,
            "id": "push",
            "title": "Push the single commit + tag to %s" % remote,
            "command": "git push --force-with-lease %s %s:main\ngit push --force %s refs/tags/%s"
            % (remote, q_branch, remote, q_tag),
            "note": "upstream main becomes the one orphan commit; your local branch stays on %s" % branch,
        },
        {
            "n": 8,
            "id": "local-main",
            "title": "Optional: point your local main at the same commit",
            "command": "git branch -f main %s" % q_branch,
            "note": "the old history is still reachable through the backup bundle",
        },
    ]

    notes = []
    notes.append("Commit message checked: no trailer lines, no secret patterns.")
    if remote_url_value:
        notes.append("remote %r -> %s" % (remote, remote_url_value))
    else:
        notes.append(
            "remote %r is not configured in this checkout; add it first: git remote add %s %s"
            % (remote, remote, UPSTREAM_URL)
        )
    notes.append(
        "The bundle path (%s) is outside the repo; copy it somewhere safe before pushing." % bundle
    )
    notes.append(
        "Other remotes (for example origin) are not pushed by this plan; push them separately if you want them updated."
    )
    return {
        "version": 1,
        "tool": "skeleton.py",
        "root": str(root),
        "branch": branch,
        "tag": tag,
        "message": message,
        "tag_message": str(tag_message),
        "remote": remote,
        "remote_url": remote_url_value,
        "bundle": bundle,
        "trailers": [],
        "steps": steps,
        "notes": notes,
    }


def format_plan(data):
    lines = [
        "# Loki skeleton publish plan - one orphan commit, a tag, a backup bundle, the push",
        "# branch: %s   tag: %s   remote: %s%s"
        % (data["branch"], data["tag"], data["remote"], (" (%s)" % data["remote_url"]) if data.get("remote_url") else ""),
        "",
    ]
    for st in data["steps"]:
        lines.append("# %d. %s" % (st["n"], st["title"]))
        if st.get("note"):
            lines.append("#    " + st["note"])
        for cmd_line in st["command"].split("\n"):
            lines.append(cmd_line)
        lines.append("")
    for note in data["notes"]:
        lines.append("# note: " + note)
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser():
    parser = argparse.ArgumentParser(
        prog="skeleton.py",
        description=(
            "Loki public skeleton: manifest (what ships / never ships), check (release gate), "
            "plan (single orphan commit + tag + bundle + push), commands (rebuild chain from git clone)."
        ),
        epilog=(
            "exit codes: 0 ok; 1 check/manifest found a blocker; 2 usage error. "
            "Read-only: no network, nothing written into the repo."
        ),
    )
    parser.add_argument("--version", action="version", version="skeleton.py " + TOOL_VERSION)
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    p_manifest = sub.add_parser("manifest", help="list what ships in the public tree and what never ships")
    p_manifest.add_argument("--root", default=None, help="checkout to read (default: this repo)")
    p_manifest.add_argument("--json", action="store_true", help="print the manifest as JSON")

    p_check = sub.add_parser("check", help="release gate: 0 secret, 0 state, 0 provenance, config.toml absent")
    p_check.add_argument("--root", default=None, help="checkout to audit (default: this repo)")
    p_check.add_argument("--json", action="store_true", help="print the report as JSON")
    p_check.add_argument("-q", "--quiet", action="store_true", help="one summary line only")

    p_plan = sub.add_parser("plan", help="git command sequence: orphan commit, tag, bundle outside the repo, push")
    p_plan.add_argument("--root", default=None, help="checkout to read the remote from (default: this repo)")
    p_plan.add_argument("--branch", default=DEFAULT_BRANCH, help="orphan branch to create (default: %s)" % DEFAULT_BRANCH)
    p_plan.add_argument("--tag", default=DEFAULT_TAG, help="annotated tag (default: %s)" % DEFAULT_TAG)
    p_plan.add_argument("--message", default=DEFAULT_MESSAGE, help="commit message (single line, no trailers)")
    p_plan.add_argument("--tag-message", default=None, help="tag message (default: 'Loki <tag without v>')")
    p_plan.add_argument("--remote", default=UPSTREAM_REMOTE, help="git remote to push to (default: %s)" % UPSTREAM_REMOTE)
    p_plan.add_argument("--bundle", default=DEFAULT_BUNDLE, help="backup bundle path, outside the repo")
    p_plan.add_argument("--json", action="store_true", help="print the plan as JSON")

    p_commands = sub.add_parser("commands", help="ordered rebuild chain from git clone to a verified install")
    p_commands.add_argument("--root", default=None, help="checkout whose tools/loki_setup.py is probed (default: this repo)")
    p_commands.add_argument("--repo-url", default=None, help="clone URL (default: upstream remote or %s)" % UPSTREAM_URL)
    p_commands.add_argument("--json", action="store_true", help="print the commands as JSON")
    p_commands.add_argument("--raw", action="store_true", help="print only the command lines, no notes")
    return parser


def _resolve_root(value):
    root = Path(value).expanduser().resolve() if value else REPO_ROOT
    if not root.is_dir():
        print("skeleton: --root %s is not a directory" % root, file=sys.stderr)
        return None
    return root


def _dump_json(data):
    print(json.dumps(data, indent=2, ensure_ascii=False))


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    command = args.command
    root = _resolve_root(getattr(args, "root", None))
    if root is None:
        return 2
    try:
        if command == "manifest":
            data = build_manifest(root)
            if args.json:
                _dump_json(data)
            else:
                print(format_manifest(data))
            return 0 if data["ok"] else 1
        if command == "check":
            report = run_check(root)
            if args.json:
                _dump_json(report)
            elif args.quiet:
                print(check_line(report))
            else:
                print(format_check(report))
            return 0 if report["ok"] else 1
        if command == "plan":
            data = build_plan(
                root,
                branch=args.branch,
                tag=args.tag,
                message=args.message,
                tag_message=args.tag_message,
                remote=args.remote,
                bundle=args.bundle,
            )
            if args.json:
                _dump_json(data)
            else:
                text = format_plan(data)
                sys.stdout.write(text)
            return 0
        if command == "commands":
            data = build_commands(root, repo_url=args.repo_url)
            if args.json:
                _dump_json(data)
            elif args.raw:
                for line in raw_command_lines(data):
                    print(line)
            else:
                print(format_commands(data))
            return 0
    except SkeletonError as exc:
        print("skeleton %s: %s" % (command, exc), file=sys.stderr)
        return 2
    print("skeleton: unknown command %r" % (command,), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
