#!/usr/bin/env python3
"""Canonical capture-engine id manifest for Loki's provisioning tooling.

plugins/capture_engines.py is the live source of truth: its ENGINES table is
what the supervisor actually starts.  The shell installers and preflight
cannot import Python (or may run before the repo is importable), so they read
tools/engine_ids.txt - a generated snapshot of that table - and this module
is the one place that reads, renders and checks it.

    python3 tools/engine_ids.py            # list engine ids (one per line)
    python3 tools/engine_ids.py --count    # number of engines (15)
    python3 tools/engine_ids.py --tsv      # manifest rows for shell scripts
    python3 tools/engine_ids.py --write    # regenerate tools/engine_ids.txt
    python3 tools/engine_ids.py --check    # exit 1 when the manifest drifted

Every consumer (tools/preflight.py, tools/install_capture_engines.sh,
tools/provision_engines.sh and the web UI fix catalog) derives its engine id
list from this manifest, and tests/test_provision_engines.py asserts the
manifest, the plugin table and every consumer agree on all 15 engines.
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_NAME = "engine_ids.txt"
MANIFEST_PATH = REPO_ROOT / "tools" / MANIFEST_NAME
ENGINE_COUNT = 15
HEADER = (
    "# Loki capture-engine ids - generated from plugins/capture_engines.py.\n"
    "# Regenerate with: python3 tools/engine_ids.py --write\n"
    "# Read by tools/preflight.py, tools/install_capture_engines.sh,\n"
    "# tools/provision_engines.sh and web_ui.py's fix catalog. Do not edit.\n"
    "# Columns (TAB separated): id <TAB> binaries <TAB> mode <TAB> kind\n"
    "# binaries is a comma separated list, or '-' for built-in helpers.\n"
)

_SPEC_CACHE: dict = {}


def manifest_path(repo_root=None) -> Path:
    if repo_root is None:
        return MANIFEST_PATH
    return Path(repo_root) / "tools" / MANIFEST_NAME


def _binary_list(binaries) -> tuple:
    if not binaries:
        return ()
    if isinstance(binaries, str):
        binaries = (binaries,)
    return tuple(str(binary) for binary in binaries if str(binary))


def _spec_row(spec) -> dict:
    return {
        "id": str(getattr(spec, "name", "")),
        "binaries": _binary_list(getattr(spec, "binaries", ()) or ()),
        "mode": str(getattr(spec, "mode", "daemon") or "daemon"),
        "kind": str(getattr(spec, "kind", "native") or "native"),
    }


def load_specs(repo_root=None) -> list:
    """Engine specs from plugins/capture_engines.py (cached per repo root)."""
    repo = Path(repo_root).resolve() if repo_root is not None else REPO_ROOT
    key = str(repo)
    if key in _SPEC_CACHE:
        return _SPEC_CACHE[key]
    plugin = repo / "plugins" / "capture_engines.py"
    if not plugin.is_file():
        raise FileNotFoundError(f"engine table not found: {plugin}")
    # Prefer a normal package import so capture_engines' own imports work.
    root_str = str(repo)
    added = root_str not in sys.path
    if added:
        sys.path.insert(0, root_str)
    try:
        import plugins.capture_engines as capture_engines

        specs = list(getattr(capture_engines, "ENGINES", ()))
    except Exception:
        spec = importlib.util.spec_from_file_location("_loki_engine_specs", plugin)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {plugin}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        specs = list(getattr(module, "ENGINES", ()))
    finally:
        if added:
            try:
                sys.path.remove(root_str)
            except ValueError:
                pass
    if not specs:
        raise RuntimeError(f"no ENGINES in {plugin}")
    _SPEC_CACHE[key] = specs
    return specs


def plugin_rows(repo_root=None) -> list:
    """Manifest-shaped rows straight from plugins/capture_engines.py."""
    return [_spec_row(spec) for spec in load_specs(repo_root)]


def plugin_ids(repo_root=None) -> list:
    return [row["id"] for row in plugin_rows(repo_root)]


def render_manifest(specs) -> str:
    lines = [HEADER]
    for spec in specs:
        row = _spec_row(spec)
        binaries = ",".join(row["binaries"]) if row["binaries"] else "-"
        lines.append(f"{row['id']}\t{binaries}\t{row['mode']}\t{row['kind']}\n")
    return "".join(lines)


def parse_manifest(text: str) -> list:
    """Parse engine_ids.txt text into rows of {id, binaries, mode, kind}."""
    rows = []
    for rawno, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cols = line.split("\t")
        name = cols[0].strip()
        if not name:
            continue
        binaries_field = cols[1].strip() if len(cols) > 1 else "-"
        binaries = ()
        if binaries_field and binaries_field != "-":
            binaries = tuple(part.strip() for part in binaries_field.split(",") if part.strip())
        mode = cols[2].strip() if len(cols) > 2 and cols[2].strip() else "daemon"
        kind = cols[3].strip() if len(cols) > 3 and cols[3].strip() else "native"
        rows.append({"id": name, "binaries": binaries, "mode": mode, "kind": kind, "line": rawno})
    return rows


def load_manifest(path=None, repo_root=None) -> list:
    target = Path(path) if path is not None else manifest_path(repo_root)
    return parse_manifest(target.read_text(encoding="utf-8"))


def manifest_ids(path=None, repo_root=None) -> list:
    return [row["id"] for row in load_manifest(path, repo_root)]


def render_tsv(rows) -> str:
    out = []
    for row in rows:
        binaries = ",".join(row["binaries"]) if row["binaries"] else "-"
        out.append(f"{row['id']}\t{binaries}\t{row['mode']}\t{row['kind']}")
    return "\n".join(out) + ("\n" if out else "")


def drift(repo_root=None, path=None) -> list:
    """Describe every difference between the manifest and the plugin table."""
    expected = plugin_rows(repo_root)
    target = Path(path) if path is not None else manifest_path(repo_root)
    if not target.is_file():
        return [f"manifest missing: {target}"]
    actual = load_manifest(target)
    problems = []
    exp_ids = [row["id"] for row in expected]
    act_ids = [row["id"] for row in actual]
    if exp_ids != act_ids:
        missing = [name for name in exp_ids if name not in act_ids]
        extra = [name for name in act_ids if name not in exp_ids]
        if missing:
            problems.append(f"manifest is missing engines: {', '.join(missing)}")
        if extra:
            problems.append(f"manifest has unknown engines: {', '.join(extra)}")
        if not missing and not extra:
            problems.append("manifest engine order differs from capture_engines.py")
    by_id = {row["id"]: row for row in actual}
    for row in expected:
        found = by_id.get(row["id"])
        if found is None:
            continue
        for field in ("binaries", "mode", "kind"):
            if tuple(found[field]) != tuple(row[field]):
                problems.append(
                    f"{row['id']}: {field} is {found[field]!r} in the manifest, "
                    f"{row[field]!r} in capture_engines.py"
                )
    return problems


def write_manifest(path=None, repo_root=None) -> Path:
    target = Path(path) if path is not None else manifest_path(repo_root)
    rows = render_manifest(load_specs(repo_root))
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(rows, encoding="utf-8", newline="\n")
    tmp.replace(target)
    return target


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Capture-engine id manifest (generated from plugins/capture_engines.py)."
    )
    parser.add_argument("--list", action="store_true", help="print engine ids (default)")
    parser.add_argument("--write", action="store_true", help="regenerate tools/engine_ids.txt")
    parser.add_argument("--check", action="store_true", help="exit 1 when the manifest drifted")
    parser.add_argument("--tsv", action="store_true", help="print manifest rows for shell scripts")
    parser.add_argument("--count", action="store_true", help="print the number of engines")
    parser.add_argument("--from-plugin", action="store_true", help="use capture_engines.py instead of the manifest")
    parser.add_argument("--manifest", default=None, help="manifest path override")
    args = parser.parse_args(argv)

    if args.write:
        target = write_manifest(args.manifest)
        count = len(load_manifest(target))
        print(f"engine_ids: wrote {count} engines to {target}")
        return 0
    if args.check:
        problems = drift(path=args.manifest)
        if problems:
            for problem in problems:
                print(f"engine_ids: {problem}", file=sys.stderr)
            return 1
        count = len(load_manifest(args.manifest))
        print(f"engine_ids: {count} engines in sync with capture_engines.py")
        return 0
    if args.from_plugin:
        rows = plugin_rows()
    else:
        target = Path(args.manifest) if args.manifest is not None else MANIFEST_PATH
        rows = load_manifest(target) if target.is_file() else plugin_rows()
    if args.count:
        print(len(rows))
        return 0
    if args.tsv:
        sys.stdout.write(render_tsv(rows))
        return 0
    for row in rows:
        print(row["id"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
