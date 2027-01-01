#!/usr/bin/env python3
"""Inspect, report, export and prune the Loki loot vault (plugins/loot_vault.py).

The vault is the directory tree the loot_vault plugin fills from the other
plugins' shared_state (captures, potfiles, Wi-Fi creds, mimikatz creds,
usernames, networks, GPS, krawl / flipper / h4x events, index.json, LOOT.md).

    python3 tools/loot_vault.py tree                  # the vault tree + counts
    python3 tools/loot_vault.py index [--json]        # index.json (or a live one)
    python3 tools/loot_vault.py report [--json]       # LOOT.md text
    python3 tools/loot_vault.py export --dest DIR     # copy the whole vault
    python3 tools/loot_vault.py export --dest X.tar.gz --tar   # tar.gz archive
    python3 tools/loot_vault.py prune --days 30       # drop records older than 30 days

Options: --root DIR (default: plugin default - LOKI_STATE_DIR, XDG_DATA_HOME,
~/.local/share/loki/vault), --json (machine-readable output), --version.
Exit codes: 0 ok, 1 the vault root (or a step) is missing / failed, 2 usage error.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import sys
import tarfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_PATH = REPO_ROOT / "plugins" / "loot_vault.py"
PLUGIN_MODULE_NAME = "loki_loot_vault_plugin"
VERSION = "1.0"


def load_plugin():
    """Import plugins/loot_vault.py by path under a private module name."""
    module = sys.modules.get(PLUGIN_MODULE_NAME)
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location(PLUGIN_MODULE_NAME, PLUGIN_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[PLUGIN_MODULE_NAME] = module
    spec.loader.exec_module(module)
    return module


def resolve_root(root_arg=None, env=None):
    lv = load_plugin()
    if root_arg:
        return Path(str(root_arg)).expanduser()
    return lv.default_vault_root(os.environ if env is None else env)


def human_bytes(size):
    try:
        value = float(size)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            if unit == "B":
                return "%d B" % int(value)
            return "%.1f %s" % (value, unit)
        value /= 1024.0
    return "%d B" % int(size)


def _is_hidden(name):
    return name.startswith(".") or ".tmp-" in name or name.endswith(".tmp")


def tree_lines(root, max_depth=6):
    """Render the vault directory tree as text lines (dirs, sizes, record counts)."""
    root = Path(root)
    lv = load_plugin()
    lines = [str(root) + os.sep]

    def walk(directory, prefix, depth):
        if depth > max_depth:
            return
        try:
            entries = sorted(directory.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return
        entries = [entry for entry in entries if not _is_hidden(entry.name)]
        for index, entry in enumerate(entries):
            last = index == len(entries) - 1
            branch = "\u0060-- " if last else "|-- "
            try:
                is_dir = entry.is_dir()
            except OSError:
                continue
            if is_dir:
                lines.append(prefix + branch + entry.name + "/")
                walk(entry, prefix + ("    " if last else "|   "), depth + 1)
            else:
                try:
                    size = entry.stat().st_size
                except OSError:
                    size = 0
                detail = human_bytes(size)
                if entry.name == "LOOT.md":
                    detail = "%s (report)" % detail
                elif entry.name == "index.json":
                    detail = "%s (index)" % detail
                elif entry.name.lower().endswith(".jsonl"):
                    records = lv.count_records(entry)
                    detail = "%d record%s, %s" % (records or 0, "" if records == 1 else "s", detail)
                elif entry.name == "usernames.txt":
                    records = lv.count_records(entry)
                    detail = "%d username%s" % (records or 0, "" if records == 1 else "s")
                lines.append(prefix + branch + entry.name + "  (" + detail + ")")

    walk(root, "", 0)
    return lines


def index_payload(root):
    """index.json when present, otherwise a live index built from the tree."""
    root = Path(root)
    lv = load_plugin()
    path = root / lv.INDEX_FILE
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {
        "updated": 0.0,
        "root": str(root),
        "counts": lv.live_counts(root),
        "paths": {
            "root": str(root),
            "index": lv.INDEX_FILE,
            "report": lv.REPORT_FILE,
            "wifi": lv.STORE_PATHS["wifi"],
            "mimikatz": lv.STORE_PATHS["mimikatz"],
            "usernames": lv.USERNAMES_FILE,
            "aps": lv.STORE_PATHS["aps"],
            "clients": lv.STORE_PATHS["clients"],
            "gps": lv.STORE_PATHS["gps"],
            "krawl": lv.STORE_PATHS["krawl"],
            "flipper": lv.STORE_PATHS["flipper"],
            "h4x": lv.STORE_PATHS["h4x"],
            "captures": lv.CAPTURES_DIR + "/",
            "potfiles": lv.POTFILES_DIR + "/",
        },
        "tree": lv.build_tree(root),
        "sources": [],
        "index_file": False,
    }


def report_text(root):
    """LOOT.md when it exists, else rendered live from the jsonl files."""
    root = Path(root)
    lv = load_plugin()
    path = root / lv.REPORT_FILE
    try:
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="replace"), True
    except OSError:
        pass
    vault = lv.LootVault({"root": str(root)})
    vault.reload()
    return vault.build_report_text(), False


def _skip_for_export(path):
    name = path.name
    return name.startswith(".") or ".tmp-" in name or name.endswith(".tmp")


def export_vault(root, dest, tar=False):
    """Copy the vault tree to *dest* (directory) or write a tar.gz archive."""
    root = Path(root)
    dest_path = Path(str(dest)).expanduser()
    files = 0
    total = 0
    if tar:
        if dest_path.is_dir():
            dest_path = dest_path / "loki-vault.tar.gz"
        elif not str(dest_path).lower().endswith((".tar", ".tar.gz", ".tgz")):
            dest_path = dest_path.with_name(dest_path.name + ".tar.gz")
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest_path.with_name(dest_path.name + ".tmp-%d" % os.getpid())
        try:
            with tarfile.open(str(tmp), "w:gz") as archive:
                for file_path in sorted(root.rglob("*")):
                    if not file_path.is_file() or _skip_for_export(file_path):
                        continue
                    rel = file_path.relative_to(root).as_posix()
                    archive.add(str(file_path), arcname="vault/" + rel)
                    files += 1
                    total += file_path.stat().st_size
            os.replace(str(tmp), str(dest_path))
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
        return {"ok": True, "mode": "tar", "dest": str(dest_path), "files": files, "bytes": total}
    if dest_path.exists() and not dest_path.is_dir():
        return {"ok": False, "error": "destination exists and is not a directory", "dest": str(dest_path)}
    dest_path.mkdir(parents=True, exist_ok=True)
    for file_path in sorted(root.rglob("*")):
        if not file_path.is_file() or _skip_for_export(file_path):
            continue
        target = dest_path / file_path.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(file_path), str(target))
        files += 1
        total += file_path.stat().st_size
    return {"ok": True, "mode": "copy", "dest": str(dest_path), "files": files, "bytes": total}


def prune_vault(root, days, dry_run=False, now=None):
    """Drop records older than *days*; returns {ok, removed, kept, ...}."""
    root = Path(root)
    lv = load_plugin()
    days_val = lv._as_float(days, None, minimum=0.0001)
    if days_val is None:
        return {"ok": False, "error": "days must be a positive number"}
    if dry_run:
        cutoff = (time.time() if now is None else float(now)) - days_val * 86400.0
        removed = kept = 0
        for store in lv.JSONL_STORES:
            path = root / lv.STORE_PATHS[store]
            for record in lv.read_jsonl(path):
                ts = lv._as_float(record.get("ts"), 0.0) or 0.0
                if ts and ts < cutoff:
                    removed += 1
                else:
                    kept += 1
        return {"ok": True, "removed": removed, "kept": kept, "days": days_val, "dry_run": True, "root": str(root)}
    vault = lv.LootVault({"root": str(root)})
    vault.ensure_tree()
    vault.reload()
    result = vault.prune(days_val, now=now)
    if result.get("ok"):
        vault.flush()
    return result


def _print(text, out=None):
    stream = sys.stdout if out is None else out
    stream.write(text if text.endswith("\n") else text + "\n")


def cmd_tree(root, as_json, out=None):
    if not root.is_dir():
        _print("vault root not found: %s" % root, out)
        return 1
    lv = load_plugin()
    counts = lv.live_counts(root)
    if as_json:
        _print(json.dumps({"root": str(root), "exists": True, "tree": lv.build_tree(root), "counts": counts}, indent=2, sort_keys=True), out)
        return 0
    lines = tree_lines(root)
    lines.append("")
    lines.append(
        "counts: %d wifi · %d mimikatz · %d usernames · %d networks · %d gps · %d events"
        % (
            counts.get("wifi", 0),
            counts.get("mimikatz", 0),
            counts.get("usernames", 0),
            counts.get("networks", 0),
            counts.get("gps", 0),
            counts.get("events", 0),
        )
    )
    _print("\n".join(lines), out)
    return 0


def cmd_index(root, as_json, out=None):
    if not root.is_dir():
        _print("vault root not found: %s" % root, out)
        return 1
    data = index_payload(root)
    if as_json:
        _print(json.dumps(data, indent=2, sort_keys=True), out)
        return 0
    lines = ["vault index: %s" % data.get("root", str(root))]
    updated = data.get("updated") or 0
    if updated:
        lines.append("updated: %s" % time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(float(updated))))
    else:
        lines.append("updated: -")
    counts = data.get("counts") if isinstance(data.get("counts"), dict) else {}
    lines.append(
        "counts: %d wifi · %d mimikatz · %d usernames · %d networks · %d gps · %d events"
        % (
            counts.get("wifi", 0),
            counts.get("mimikatz", 0),
            counts.get("usernames", 0),
            counts.get("networks", 0),
            counts.get("gps", 0),
            counts.get("events", 0),
        )
    )
    if data.get("index_file") is False:
        lines.append("(index.json not written yet - live index from the tree)")
    paths = data.get("paths") if isinstance(data.get("paths"), dict) else {}
    for key in ("report", "index", "wifi", "mimikatz", "usernames", "aps", "clients", "gps", "krawl", "flipper", "h4x", "captures", "potfiles"):
        if key in paths:
            lines.append("  %-10s %s" % (key + ":", paths[key]))
    _print("\n".join(lines), out)
    return 0


def cmd_report(root, as_json, out=None):
    if not root.is_dir():
        _print("vault root not found: %s" % root, out)
        return 1
    text, from_file = report_text(root)
    if as_json:
        _print(json.dumps({"root": str(root), "path": str(root / "LOOT.md"), "exists": bool(from_file), "text": text}, indent=2), out)
        return 0
    _print(text, out)
    return 0


def cmd_export(root, dest, tar, as_json, out=None):
    if not root.is_dir():
        _print("vault root not found: %s" % root, out)
        return 1
    result = export_vault(root, dest, tar=tar)
    if not result.get("ok"):
        if as_json:
            _print(json.dumps(result, indent=2), out)
        else:
            _print("export failed: %s" % result.get("error", "unknown error"), out)
        return 1
    if as_json:
        _print(json.dumps(result, indent=2, sort_keys=True), out)
    else:
        _print(
            "exported %d file(s) (%s) to %s (%s)"
            % (result["files"], human_bytes(result["bytes"]), result["dest"], result["mode"]),
            out,
        )
    return 0


def cmd_prune(root, days, dry_run, as_json, out=None):
    if not root.is_dir():
        _print("vault root not found: %s" % root, out)
        return 1
    result = prune_vault(root, days, dry_run=dry_run)
    if not result.get("ok"):
        if as_json:
            _print(json.dumps(result, indent=2), out)
        else:
            _print("prune failed: %s" % result.get("error", "unknown error"), out)
        return 1
    if as_json:
        _print(json.dumps(result, indent=2, sort_keys=True), out)
    else:
        _print(
            "%s %d record(s) older than %s day(s); kept %d"
            % ("would remove" if dry_run else "removed", result.get("removed", 0), result.get("days"), result.get("kept", 0)),
            out,
        )
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="loot_vault.py",
        description="Inspect, report, export and prune the Loki loot vault (~/.local/share/loki/vault).",
        epilog="Exit codes: 0 ok; 1 vault root or step failed; 2 usage error.",
    )
    parser.add_argument("--root", metavar="DIR", default=None, help="vault root (default: LOKI_STATE_DIR/XDG_DATA_HOME/~/.local/share/loki/vault)")
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    parser.add_argument("--version", action="version", version="loot_vault " + VERSION)
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    def add_common(child):
        child.add_argument("--root", dest="sub_root", metavar="DIR", default=None, help=argparse.SUPPRESS)
        child.add_argument("--json", dest="sub_json", action="store_true", default=False, help=argparse.SUPPRESS)
        return child

    add_common(sub.add_parser("tree", help="show the vault directory tree and counts"))
    add_common(sub.add_parser("index", help="show index.json (built live when it is missing)"))
    add_common(sub.add_parser("report", help="print LOOT.md (rendered live when it is missing)"))
    p_export = add_common(sub.add_parser("export", help="copy the vault to a directory or write a tar.gz"))
    p_export.add_argument("--dest", metavar="PATH", required=True, help="destination directory (or archive file with --tar)")
    p_export.add_argument("--tar", action="store_true", help="write a .tar.gz archive instead of copying")
    p_prune = add_common(sub.add_parser("prune", help="drop jsonl records older than --days"))
    p_prune.add_argument("--days", metavar="N", type=float, required=True, help="keep only records newer than N days")
    p_prune.add_argument("--dry-run", action="store_true", help="count what would be removed, change nothing")
    return parser


def main(argv=None):
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return 2 if code not in (0, None) else 0
    root_arg = getattr(args, "sub_root", None) or args.root
    as_json = bool(args.json or getattr(args, "sub_json", False))
    root = resolve_root(root_arg)
    try:
        if args.command == "tree":
            return cmd_tree(root, as_json)
        if args.command == "index":
            return cmd_index(root, as_json)
        if args.command == "report":
            return cmd_report(root, as_json)
        if args.command == "export":
            return cmd_export(root, args.dest, args.tar, as_json)
        if args.command == "prune":
            if not (args.days > 0):
                parser.error("--days must be a positive number")
            return cmd_prune(root, args.days, args.dry_run, as_json)
    except SystemExit as exc:
        code = exc.code
        return 2 if code not in (0, None) else 0
    except Exception as exc:
        if as_json:
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            print("loot_vault: error: %s" % exc)
        return 1
    parser.error("unknown command: %s" % args.command)
    return 2


if __name__ == "__main__":
    sys.exit(main())
