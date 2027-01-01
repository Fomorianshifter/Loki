#!/usr/bin/env python3
"""Loki bettercap caplets: list, search, show, index, check, sync.

caplets/ holds the official bettercap/caplets tree at the root (names resolve
exactly as documented upstream), community collections under
community/<owner>--<repo>/, and Loki presets (loki-*.cap).  This tool reads
that folder without any third-party packages.

    python3 tools/caplets.py                  # summary by source
    python3 tools/caplets.py --list           # every caplet (name, source, size)
    python3 tools/caplets.py --search wifi    # filter by name or text
    python3 tools/caplets.py --show hstshijack/hstshijack
    python3 tools/caplets.py --json          # machine-readable catalog
    python3 tools/caplets.py --write         # regenerate caplets/INDEX.md
    python3 tools/caplets.py --check         # exit 1 when INDEX.md is stale
    python3 tools/caplets.py --sync [DIR]    # copy to DIR (default ~/caplets)

Exit codes: 0 ok, 1 --check drift, 2 usage error.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ROOT = REPO_ROOT / "caplets"
INDEX_NAME = "INDEX.md"
SOURCES_NAME = "SOURCES.json"
LOKI_CAPLETS = (
    "loki-autostart", "loki-wifi-recon", "loki-handshake-hunt",
    "loki-dashboard", "loki-caplets",
)


def caplets_root(repo=None):
    root = Path(repo) if repo is not None else REPO_ROOT
    return root / "caplets"


def _first_comment(text):
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if line.startswith("#"):
            body = line.lstrip("#").strip()
            if body and not body.startswith("!"):
                return body[:90]
        elif line and not line.startswith("#"):
            break
    return ""


def caplet_source(rel):
    rel = rel.replace("\\", "/")
    if rel.startswith("community/"):
        parts = rel.split("/")
        return "community/" + (parts[1] if len(parts) > 1 else "")
    name = Path(rel).stem
    if name.startswith("loki-"):
        return "loki"
    return "official"


def scan_caplets(root=None):
    """Every .cap under *root* as dicts sorted by name."""
    root = Path(root) if root is not None else DEFAULT_ROOT
    records = []
    if not root.is_dir():
        return records
    for path in sorted(root.rglob("*.cap"), key=lambda item: str(item.relative_to(root)).lower()):
        rel = path.relative_to(root).as_posix()
        name = rel[:-4] if rel.endswith(".cap") else rel
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            size = path.stat().st_size
        except OSError:
            text = ""
            size = 0
        lines = [line for line in text.splitlines() if line.strip()]
        records.append({
            "name": name,
            "path": rel,
            "source": caplet_source(rel),
            "size": size,
            "lines": len(lines),
            "commands": sum(1 for line in lines if not line.lstrip().startswith(("#", "//"))),
            "summary": _first_comment(text),
        })
    return records


def source_counts(records):
    counts = {}
    for record in records:
        counts[record["source"]] = counts.get(record["source"], 0) + 1
    return counts


def render_index(records, root=None):
    root = Path(root) if root is not None else DEFAULT_ROOT
    counts = source_counts(records)
    lines = [
        "# Caplet index",
        "",
        "Built with tools/caplets.py --write; every .cap under caplets/.",
        "",
        "Total: **%d caplets** (official %d, loki %d, community %d in %d repos)."
        % (
            len(records),
            counts.get("official", 0),
            counts.get("loki", 0),
            sum(v for k, v in counts.items() if k.startswith("community/")),
            len([k for k in counts if k.startswith("community/")]),
        ),
        "",
        "Load one with bettercap: @caplet <name>@ (from this folder or any session where",
        "CAPSPATH points here; Loki's bettercap engine sets CAPSPATH). Examples:",
        "@hstshijack/hstshijack@, @http-ui@, @loki-autostart@,",
        "@community/kaisenlinux--bettercap-caplets/<name>@.",
        "",
        "| Caplet | Source | Lines | Summary |",
        "| --- | --- | ---: | --- |",
    ]
    for record in records:
        summary = (record.get("summary") or "").replace("|", "\\|").replace("\n", " ")
        lines.append("| @%s@ | %s | %d | %s |" % (
            record["name"], record["source"], record["lines"], summary,
        ))
    return "\n".join(lines).replace("@", chr(96)) + "\n"


def write_index(root=None):
    root = Path(root) if root is not None else DEFAULT_ROOT
    records = scan_caplets(root)
    (root / INDEX_NAME).write_text(render_index(records, root), encoding="utf-8", newline="\n")
    return records


def check_index(root=None):
    root = Path(root) if root is not None else DEFAULT_ROOT
    problems = []
    if not root.is_dir():
        return ["caplets folder missing: %s" % root]
    records = scan_caplets(root)
    if not records:
        problems.append("no .cap files in %s" % root)
    index = root / INDEX_NAME
    expected = render_index(records, root)
    if not index.is_file():
        problems.append("missing %s" % INDEX_NAME)
    elif index.read_text(encoding="utf-8", errors="replace") != expected:
        problems.append("drift %s (run tools/caplets.py --write)" % INDEX_NAME)
    sources = root / SOURCES_NAME
    if not sources.is_file():
        problems.append("missing %s" % SOURCES_NAME)
    else:
        try:
            data = json.loads(sources.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not data.get("sources"):
                problems.append("%s has no sources list" % SOURCES_NAME)
        except ValueError as exc:
            problems.append("%s does not parse: %s" % (SOURCES_NAME, exc))
    for name in LOKI_CAPLETS:
        if not (root / (name + ".cap")).is_file():
            problems.append("missing Loki preset %s.cap" % name)
    for must in ("hstshijack/hstshijack.cap", "http-ui.cap", "netmon.cap",
                 "massdeauth.cap", "download-autopwn/download-autopwn.cap"):
        if not (root / must).is_file():
            problems.append("missing official caplet %s" % must)
    return problems


def sync_caplets(dest=None, root=None):
    root = Path(root) if root is not None else DEFAULT_ROOT
    dest = Path(dest).expanduser() if dest else (Path.home() / "caplets")
    dest.mkdir(parents=True, exist_ok=True)
    copied = 0
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if ".git" in path.parts or "__pycache__" in path.parts:
            continue
        rel = path.relative_to(root)
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied += 1
    return dest, copied


def _filter(records, search=None, source=None):
    result = records
    if search:
        needle = str(search).lower()
        result = [
            record for record in result
            if needle in record["name"].lower() or needle in (record["summary"] or "").lower()
            or needle in record["source"].lower()
        ]
    if source:
        want = str(source).lower()
        if want in ("official", "loki"):
            result = [record for record in result if record["source"] == want]
        elif want == "community":
            result = [record for record in result if record["source"].startswith("community/")]
        else:
            result = [record for record in result if want in record["source"].lower()]
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="caplets.py",
        description="List, search, verify and sync Loki's bettercap caplets folder.",
    )
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="caplets folder (default caplets/)")
    parser.add_argument("--list", action="store_true", help="one line per caplet")
    parser.add_argument("--json", action="store_true", help="JSON output")
    parser.add_argument("--search", default=None, help="filter by name/summary/source")
    parser.add_argument("--source", default=None, help="official | loki | community | <repo>")
    parser.add_argument("--show", default=None, help="print one caplet (by name or path)")
    parser.add_argument("--write", action="store_true", help="regenerate INDEX.md")
    parser.add_argument("--check", action="store_true", help="verify INDEX.md/SOURCES/presets")
    parser.add_argument("--sync", nargs="?", const="", default=None,
                        help="copy the folder to DIR (default ~/caplets) and print the path")
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    root = Path(args.root)

    if args.write:
        records = write_index(root)
        print("wrote %s: %d caplets" % (root / INDEX_NAME, len(records)))
        return 0

    if args.check:
        problems = check_index(root)
        if args.json:
            print(json.dumps({"ok": not problems, "problems": problems}, indent=2))
        elif problems:
            print("caplets: FAIL - %d problem(s)" % len(problems))
            for problem in problems[:40]:
                print("  " + problem)
        else:
            records = scan_caplets(root)
            print("caplets: OK - %d caplets, INDEX.md in sync" % len(records))
        return 1 if problems else 0

    if args.sync is not None:
        dest, copied = sync_caplets(args.sync or None, root)
        print("synced %d files -> %s" % (copied, dest))
        return 0

    records = scan_caplets(root)
    if args.show:
        needle = str(args.show).strip().replace("\\", "/")
        if needle.endswith(".cap"):
            needle = needle[:-4]
        matches = [r for r in records if r["name"] == needle or r["name"].endswith("/" + needle)]
        if not matches:
            print("caplet not found: %s" % args.show, file=sys.stderr)
            return 1
        record = matches[0]
        path = root / record["path"]
        if args.json:
            print(json.dumps(dict(record, text=path.read_text(encoding="utf-8", errors="replace")), indent=2))
        else:
            print("# %s (%s, %d lines)" % (record["name"], record["source"], record["lines"]))
            print("# " + str(path))
            print(path.read_text(encoding="utf-8", errors="replace"))
        return 0

    records = _filter(records, args.search, args.source)
    if args.json:
        print(json.dumps({"count": len(records), "sources": source_counts(records), "caplets": records}, indent=2))
        return 0
    if args.list or args.search or args.source:
        for record in records:
            print("%-64s %-44s %5d" % (record["name"], record["source"], record["lines"]))
        return 0
    counts = source_counts(records)
    total = len(records)
    print("caplets: %d (official %d, loki %d, community %d across %d repos)" % (
        total, counts.get("official", 0), counts.get("loki", 0),
        sum(v for k, v in counts.items() if k.startswith("community/")),
        len([k for k in counts if k.startswith("community/")]),
    ))
    print("root: %s" % root)
    print("use --list | --search TEXT | --show NAME | --check | --sync [DIR]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
