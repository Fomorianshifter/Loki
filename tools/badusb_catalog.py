#!/usr/bin/env python3
"""Catalog, validate and document the bundled BadUSB (DuckyScript) payloads.

payloads/badusb/ holds the bundled .duck payloads that plugins/badusb.py
lists on the /badusb page.  This tool is the single place that reads them,
checks them with the plugin's own DuckyScript compiler and renders
docs/badusb-payloads.md - the human catalog (one table per category).

    python3 tools/badusb_catalog.py               # counts per category + verdict
    python3 tools/badusb_catalog.py --list        # one line per payload
    python3 tools/badusb_catalog.py --category win
    python3 tools/badusb_catalog.py --risk high
    python3 tools/badusb_catalog.py --os mac
    python3 tools/badusb_catalog.py --json        # machine-readable catalog
    python3 tools/badusb_catalog.py --write       # regenerate docs/badusb-payloads.md
    python3 tools/badusb_catalog.py --check       # exit 1 on drift or an invalid payload

Every bundled payload opens with the same five-line REM header, and nothing
else before the DuckyScript starts:

    REM TITLE: <one-line title - shown as the description on the /badusb page>
    REM OS: <target OS>
    REM RISK: <low|medium|high> - <short note>
    REM REQUIRES: <what has to be true / edited first>
    REM USAGE: <how to run it>

Payload files are named <category>-<slug>.duck.  Categories: win, mac, linux,
loki, recon, sec, prank, demo.  Four legacy file names keep their historical
ids (hello-notepad, lock-screen, system-info-win, wifi-key-win); their
category is fixed in LEGACY_CATEGORY below.

Exit codes: 0 ok, 1 --check found drift or a payload problem, 2 usage error.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PAYLOAD_DIR_NAME = Path("payloads") / "badusb"
CATALOG_NAME = Path("docs") / "badusb-payloads.md"
PAYLOAD_SUFFIXES = (".duck", ".txt")

CATEGORY_ORDER = ("win", "mac", "linux", "loki", "recon", "sec", "prank", "demo")
CATEGORY_INFO = {
    "win": (
        "Windows",
        "Windows 10/11 host payloads: Run-dialog launchers, Settings pages, admin repair "
        "and cleanup, tweaks, winget installers, Startup-folder helpers and show-me reports.",
    ),
    "mac": (
        "macOS",
        "macOS host payloads: Terminal launchers, Finder and system tweaks, screenshots, "
        "Homebrew / Xcode installs, reports and power commands.",
    ),
    "linux": (
        "Linux",
        "Linux desktop and server payloads: apt installs and updates, systemd, network, "
        "power, cleanup and quick reports.",
    ),
    "loki": (
        "Loki / Raspberry Pi",
        "Drive Loki from any host (dashboard, BadUSB page, SSH, API status, clone, ping) "
        "and look after the Pi itself (update + restart, logs, selfcheck, preflight, "
        "provision engines, BadUSB gadget, wlan1 monitor/managed, reboot).",
    ),
    "recon": (
        "Recon",
        "Read-only information gathering for Windows, macOS and Linux: writes a report "
        "under Desktop/loki-recon (or ~/Desktop/loki-recon) and opens it.",
    ),
    "sec": (
        "Security / red team",
        "Reverse shells, download-and-exec, persistence, loot copies and firewall/AV "
        "toggles.  Placeholders to edit first: 10.0.0.1:4444 (listener), "
        "Loki123! (new account password), the SSH key placeholder and the download URL.",
    ),
    "prank": (
        "Pranks and fun",
        "Harmless crowd-pleasers: Rickrolls, voices, fake screens, notepad and calculator "
        "armies, rainbow text, caps-lock light show.",
    ),
    "demo": (
        "Demos and keyboard tests",
        "Typing tests, key tours and hello payloads - prove the HID keyboard reaches the "
        "target before running the bigger payloads.",
    ),
    "general": ("Other", "Payloads without a category prefix."),
}
LEGACY_CATEGORY = {
    "hello-notepad": "demo",
    "lock-screen": "win",
    "system-info-win": "win",
    "wifi-key-win": "win",
}

HEADER_FIELDS = ("title", "os", "risk", "requires", "usage")
FIELD_RE = re.compile(r"^REM\s+(TITLE|OS|RISK|REQUIRES|USAGE):\s*(.*)$")
PART_FIELD_RE = re.compile(r"^(TITLE|OS|RISK|REQUIRES|USAGE):\s*(.*)$", re.IGNORECASE)
META_SPLIT_RE = re.compile(r"[|;]+")
RISK_LEVELS = ("low", "medium", "high")
RISK_INFO = {
    "low": "Read-only, opens a window or is harmless fun - nothing to undo.",
    "medium": "Changes settings, installs software, adds persistence, creates an account, copies local data or changes power state - usually reversible.",
    "high": "Opens a remote shell, downloads and runs code or weakens a security control - use only on machines you own or are authorised to test.",
}

SLUG_RE = re.compile(r"[^a-z0-9]+")
WORD_RE = re.compile(r"[\s_\-]+")


def repo_paths(repo_root=None):
    """(payload_dir, catalog_path) for *repo_root* (default: this checkout)."""
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    return root / PAYLOAD_DIR_NAME, root / CATALOG_NAME


def slugify(text):
    """Lowercase dash slug, same rule as plugins/badusb.py's slugify()."""
    return SLUG_RE.sub("-", str(text or "").strip().lower()).strip("-")[:64]


def title_from_stem(stem):
    """'win-open-cmd' -> 'Win Open Cmd', same rule as plugins/badusb.py."""
    words = [word for word in WORD_RE.split(str(stem or "")) if word]
    return " ".join(word[:1].upper() + word[1:] for word in words) or "Payload"


def describe_script(script):
    """First leading REM line (what the /badusb page shows), same rule as the plugin."""
    for raw in str(script or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.upper() == "REM":
            return ""
        if line.upper().startswith("REM "):
            return line[4:].strip()[:160]
        break
    return ""


def parse_header(script):
    """{title, os, risk, requires, usage} from the leading REM header lines.

    Mirrors plugins/badusb.py: one REM line can carry several KEY: value parts
    separated by | or ; and the first value for a key wins.
    """
    fields = {name: "" for name in HEADER_FIELDS}
    for raw in str(script or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if not line.upper().startswith("REM"):
            break
        body = line[4:].strip() if len(line) > 3 else ""
        for part in META_SPLIT_RE.split(body):
            match = PART_FIELD_RE.match(part.strip())
            if match and not fields[match.group(1).lower()]:
                fields[match.group(1).lower()] = match.group(2).strip()
    return fields


def category_for(filename):
    """Category from the <category>-<slug>.duck name (legacy names mapped)."""
    stem = Path(filename).stem if filename else ""
    if stem in LEGACY_CATEGORY:
        return LEGACY_CATEGORY[stem]
    head = stem.split("-", 1)[0].lower()
    if head in CATEGORY_ORDER and "-" in stem:
        return head
    return "general"


def risk_level(risk):
    """'low' / 'medium' / 'high' from a RISK value like 'high - opens a remote shell'."""
    word = str(risk or "").strip().lower().split(" ", 1)[0].strip(" :-")
    return word if word in RISK_LEVELS else ""


def _compiler(repo_root=None):
    """plugins/badusb.py's compile_script, or None when the plugin is absent."""
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    plugin_file = root / "plugins" / "badusb.py"
    if not plugin_file.is_file():
        return None
    try:
        if root.resolve() == REPO_ROOT.resolve():
            root_str = str(root)
            if root_str not in sys.path:
                sys.path.insert(0, root_str)
            from plugins.badusb import compile_script  # type: ignore
            return compile_script
        import importlib.util

        spec = importlib.util.spec_from_file_location("loki_badusb_catalog_compile", str(plugin_file))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.compile_script
    except Exception:
        return None


def read_payloads(payload_dir=None, repo_root=None, compile_script=None):
    """Every bundled payload as a dict, sorted like the plugin (name.lower()).

    Keys: id, file, name, category, title, os, risk, risk_level, requires,
    usage, description, lines, bytes, keystrokes, commands, valid (bool or
    None without the plugin compiler), error (only when invalid).
    """
    folder = Path(payload_dir) if payload_dir is not None else repo_paths(repo_root)[0]
    if compile_script is None:
        compile_script = _compiler(repo_root)
    try:
        entries = sorted(folder.iterdir(), key=lambda item: item.name.lower())
    except OSError:
        return []
    payloads = []
    for path in entries:
        try:
            if not path.is_file():
                continue
        except OSError:
            continue
        if path.name.startswith(".") or path.suffix.lower() not in PAYLOAD_SUFFIXES:
            continue
        try:
            script = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        header = parse_header(script)
        stem = path.stem
        description = describe_script(script)
        if description.upper().startswith("TITLE: "):
            description = header["title"] or description[7:].strip()  # the TITLE field is the description (plugins/badusb.py)
        title = header["title"] or description
        record = {
            "id": slugify(stem),
            "file": path.name,
            "name": title_from_stem(stem),
            "category": category_for(path.name),
            "title": title,
            "os": header["os"],
            "risk": header["risk"],
            "risk_level": risk_level(header["risk"]),
            "requires": header["requires"],
            "usage": header["usage"],
            "description": description,
            "lines": sum(1 for line in script.splitlines() if line.strip()),
            "bytes": len(script.encode("utf-8")),
            "keystrokes": None,
            "commands": None,
            "valid": None,
        }
        if compile_script is not None:
            compiled = compile_script(script, 0)
            record["keystrokes"] = compiled["keystrokes"]
            record["commands"] = compiled["commands"]
            record["valid"] = not compiled["errors"]
            if compiled["errors"]:
                first = compiled["errors"][0]
                record["error"] = "line %d: %s" % (first["line"], first["message"])
        payloads.append(record)
    return payloads


def category_counts(payloads):
    """{category: count} with every known category present (zeros first)."""
    counts = {name: 0 for name in CATEGORY_ORDER}
    for payload in payloads:
        category = payload.get("category") or "general"
        counts[category] = counts.get(category, 0) + 1
    return counts


def risk_counts(payloads):
    """{'low': n, 'medium': n, 'high': n} (plus '' for anything unlabelled)."""
    counts = {name: 0 for name in RISK_LEVELS}
    for payload in payloads:
        level = payload.get("risk_level") or ""
        counts[level] = counts.get(level, 0) + 1
    return counts


def _cell(text):
    """Markdown-table safe single cell: no newlines, pipes escaped."""
    return str(text or "").replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()


def category_label(category):
    info = CATEGORY_INFO.get(category)
    return info[0] if info else category


def render_markdown(payloads):
    """The full docs/badusb-payloads.md text for *payloads*."""
    counts = category_counts(payloads)
    risks = risk_counts(payloads)
    total = len(payloads)
    valid = sum(1 for p in payloads if p.get("valid") is not False)
    keys = sum(p.get("keystrokes") or 0 for p in payloads)
    present = [name for name in CATEGORY_ORDER if counts.get(name)]
    present += sorted(name for name in counts if name not in CATEGORY_ORDER and counts[name])
    out = []
    add = out.append
    add("# Loki BadUSB payload catalog")
    add("")
    add("<!-- Built by tools/badusb_catalog.py --write. Do not edit by hand. -->")
    add("")
    add("**%d bundled DuckyScript payloads** live in `payloads/badusb/` - %d compile clean with "
        "plugins/badusb.py's DuckyScript compiler and together send about %d keystrokes. "
        "Pick one on the **/badusb** page, arm the safety switch and run it (one arm = one run)."
        % (total, valid, keys))
    add("")
    add("This catalog is generated from the payload files themselves.  Re-generate or verify it with:")
    add("")
    add("```bash")
    add("python3 tools/badusb_catalog.py            # counts + verdict")
    add("python3 tools/badusb_catalog.py --list     # one line per payload")
    add("python3 tools/badusb_catalog.py --risk high")
    add("python3 tools/badusb_catalog.py --write    # rebuild this file")
    add("python3 tools/badusb_catalog.py --check    # exit 1 if this file or a payload is out of date")
    add("```")
    add("")
    add("**Flipper Zero copy:** " + chr(96) + "python3 tools/flipper_badusb.py --write" + chr(96) + " converts every payload to "
        + chr(96) + "flipper/badusb/<name>.txt" + chr(96) + " (Flipper BadUSB dialect) and packs " + chr(96) + "flipper/loki_badusb.zip" + chr(96) + " with a "
        + chr(96) + "badusb/" + chr(96) + " folder for the SD card; " + chr(96) + "--check" + chr(96) + " verifies it. See " + chr(96) + "docs/FLIPPER.md" + chr(96) + " section 3.4.")
    add("")
    add("## Payload header")
    add("")
    add("Every payload starts with the same five REM lines and nothing else before the DuckyScript:")
    add("")
    add("```")
    add("REM TITLE: Opens a Command Prompt window from the Run dialog")
    add("REM OS: Windows 10/11")
    add("REM RISK: low - no lasting change")
    add("REM REQUIRES: Run dialog")
    add("REM USAGE: arm + run on the target")
    add("```")
    add("")
    add("- **TITLE** - one line; the /badusb page shows the TITLE value as the description.")
    add("- **OS** - the target machine the payload is typed into.")
    add("- **RISK** - `low`, `medium` or `high`, then a short note on what makes it that:")
    for level in RISK_LEVELS:
        add("  - **%s** (%d payloads): %s" % (level, risks.get(level, 0), RISK_INFO[level]))
    if risks.get("", 0):
        add("  - **unlabelled**: %d payload(s) - see the table below." % risks[""])
    add("- **REQUIRES** - what has to exist or be edited first (tools, placeholder values, admin).")
    add("- **USAGE** - how to run it: arm + run, plus what to click or edit.")
    add("")
    add("## Categories")
    add("")
    add("| Category | Prefix | Payloads | What is in it |")
    add("| --- | --- | ---: | --- |")
    for name in present:
        prefix = "`%s-`" % name if name != "general" else "-"
        intro = CATEGORY_INFO.get(name, ("", ""))[1]
        add("| **%s** | %s | %d | %s |" % (category_label(name), prefix, counts[name], _cell(intro)))
    add("| **Total** | | **%d** | |" % total)
    add("")
    add("## Before you run one")
    add("")
    add("- **Placeholders to edit first** (open the payload in the /badusb editor, change, save a copy):")
    add("  `10.0.0.1` / `10.0.0.1:4444` = your listener host/port (sec-* shells and downloaders);")
    add("  `Loki123!` = password of the account the payload creates;")
    add("  `AAAAC3NzaC1lZDI1NTE5AAAAILOKI_REPLACE_ME` = your SSH public key;")
    add("  `HomeWiFi` = the Wi-Fi profile/SSID to look up;")
    add("  `loki-rpi.local` = the Pi's mDNS name (use its IP if mDNS does not resolve);")
    add("  `login:login` = the dashboard's default Basic-auth login;")
    add("  `192.168.1.0/24` or `192.168.1.%i` = your LAN subnet.")
    add("- **UAC prompts on Windows**: admin payloads type `CTRL SHIFT ENTER` in the Run dialog, then")
    add("  send `LEFT` + `ENTER` to click *Yes*.  If UAC requires the secure desktop the timing can")
    add("  need a longer `DELAY` - edit the payload if a window opens un-elevated.")
    add("- **sudo / passwords on macOS and Linux**: commands that start with `sudo` stop at the password")
    add("  prompt; type the password or run the payload where sudo is cached.  Terminal payloads open")
    add("  with `CMD SPACE` -> terminal (macOS) or `CTRL ALT t` (Linux) - change the shortcut if the")
    add("  desktop uses another one.")
    add("- **Cleanup payloads** undo what the others add: `win-remove-startup-loki`,")
    add("  `sec-win-remove-persistence`, `sec-mac-remove-persistence` and `sec-linux-remove-persistence`.")
    add("")
    add("## Writing your own")
    add("")
    add("Drop a `.duck` (or `.txt`) file into `~/.local/share/loki/badusb/payloads` or save one from the")
    add("/badusb editor.  The TITLE value (or the first plain `REM ` line) is the description shown on the page; for the /badusb page")
    add("only that line matters.  Start yours with the same header:")
    add("")
    add("```")
    add("REM TITLE: My payload")
    add("REM OS: Windows 10/11")
    add("REM RISK: low - no lasting change")
    add("REM REQUIRES: Run dialog")
    add("REM USAGE: arm + run on the target")
    add("DELAY 600")
    add("GUI r")
    add("DELAY 700")
    add("STRING notepad")
    add("ENTER")
    add("```")
    add("")
    add("Supported DuckyScript: `REM`, `DELAY ms`, `DEFAULT_DELAY ms`, `STRING text`, `STRINGLN text`,")
    add("`REPEAT n`, single keys (`ENTER`, `TAB`, `ESC`, `BACKSPACE`, `DELETE`, `SPACE`, `CAPSLOCK`, arrows,")
    add("`HOME`/`END`, `INSERT`, `PAGEUP`/`PAGEDOWN`, `PRINTSCREEN`, `MENU`, `PAUSE`, `F1`-`F12`) and")
    add("combos like `GUI r`, `CTRL SHIFT ESC` or `CTRL-SHIFT-ESC` (`CTRL`/`CONTROL`, `SHIFT`, `ALT`,")
    add("`GUI`/`WINDOWS`/`WIN`/`CMD`/`COMMAND`/`SUPER` plus the `RIGHT_*` variants).  `STRING` types US-layout")
    add("ASCII (letters, digits, shifted symbols, space, tab); anything else is reported as a compile error.")
    add("A user payload with the same file name overrides a bundled one; bundled payloads are read-only.")
    add("")
    for name in present:
        rows = [p for p in payloads if (p.get("category") or "general") == name]
        label = category_label(name)
        add("## %s - `%s` (%d)" % (label, name, len(rows)))
        add("")
        intro = CATEGORY_INFO.get(name, ("", ""))[1]
        if intro:
            add(intro)
            add("")
        add("| Payload | Title | OS | Risk | Requires | Usage | Keys |")
        add("| --- | --- | --- | --- | --- | --- | ---: |")
        for p in rows:
            keys = p.get("keystrokes")
            add("| `%s` | %s | %s | %s | %s | %s | %s |" % (
                p["id"], _cell(p["title"]), _cell(p["os"]), _cell(p["risk"]), _cell(p["requires"]),
                _cell(p["usage"]), "" if keys is None else keys))
        add("")
    out.append("")
    return "\n".join(out)


def check_payloads(payloads):
    """List of human-readable problems found in *payloads* ([] when clean)."""
    problems = []
    seen = {}
    legacy_unprefixed = ("hello-notepad.duck", "lock-screen.duck", "system-info-win.duck", "wifi-key-win.duck")
    for p in payloads:
        fname = p.get("file") or ""
        pid = p.get("id") or ""
        if not pid:
            problems.append("%s: empty payload id" % fname)
        if pid in seen:
            problems.append("%s: duplicate payload id %s (also %s)" % (fname, pid, seen[pid]))
        seen[pid] = fname
        if not p.get("description"):
            problems.append("%s: first line must be 'REM TITLE: <title>'" % fname)
        for field in HEADER_FIELDS:
            if not p.get(field):
                problems.append("%s: header is missing REM %s:" % (fname, field.upper()))
        if p.get("risk") and not p.get("risk_level"):
            problems.append("%s: RISK must start with low, medium or high (got %r)" % (fname, p.get("risk")))
        if p.get("category") not in CATEGORY_INFO:
            problems.append("%s: unknown category %r" % (fname, p.get("category")))
        if p.get("category") != "general" and not fname.startswith(p.get("category") + "-"):
            if fname not in legacy_unprefixed:
                problems.append("%s: file name does not start with category %r" % (fname, p.get("category")))
        if p.get("valid") is False:
            problems.append("%s: %s" % (fname, p.get("error") or "does not compile"))
    return problems


def _summary(payloads):
    counts = category_counts(payloads)
    risks = risk_counts(payloads)
    parts = ["%s %d" % (name, counts[name]) for name in CATEGORY_ORDER if counts.get(name)]
    parts += ["%s %d" % (name, counts[name]) for name in sorted(counts) if name not in CATEGORY_ORDER and counts[name]]
    valid = sum(1 for p in payloads if p.get("valid") is not False)
    compiled = sum(1 for p in payloads if p.get("valid") is not None)
    return "%d payloads (%s; risk low %d / medium %d / high %d); %d/%d compile clean with plugins/badusb.py" % (
        len(payloads), ", ".join(parts) or "none", risks.get("low", 0), risks.get("medium", 0),
        risks.get("high", 0), valid, compiled if compiled else len(payloads))


def _filter(payloads, category=None, risk=None, os_text=None):
    rows = payloads
    if category:
        rows = [p for p in rows if p.get("category") == category.lower()]
    if risk:
        rows = [p for p in rows if p.get("risk_level") == risk.lower()]
    if os_text:
        needle = os_text.strip().lower()
        rows = [p for p in rows if needle in (p.get("os") or "").lower()]
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Catalog, validate and document the bundled BadUSB DuckyScript payloads.",
        epilog="Exit codes: 0 ok, 1 --check found drift or a payload problem, 2 usage error.",
    )
    parser.add_argument("--list", action="store_true", help="one line per payload: id, category, risk, os, title (TAB separated)")
    parser.add_argument("--category", metavar="CAT", help="only payloads of this category (win, mac, linux, loki, recon, sec, prank, demo)")
    parser.add_argument("--risk", metavar="LEVEL", help="only payloads of this risk level (low, medium, high)")
    parser.add_argument("--os", metavar="TEXT", help="only payloads whose OS field contains TEXT (e.g. mac, Windows, Loki Pi)")
    parser.add_argument("--json", action="store_true", help="print the catalog as JSON")
    parser.add_argument("--write", action="store_true", help="regenerate docs/badusb-payloads.md from the payload files")
    parser.add_argument("--check", action="store_true", help="exit 1 when the catalog file is stale or a payload is invalid")
    parser.add_argument("--payloads-dir", metavar="DIR", help="payload directory (default: <repo>/payloads/badusb)")
    parser.add_argument("--catalog", metavar="PATH", help="catalog file (default: <repo>/docs/badusb-payloads.md)")
    parser.add_argument("--repo-root", metavar="DIR", help="repository root (default: this checkout)")
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve() if args.repo_root else REPO_ROOT
    default_dir, default_catalog = repo_paths(repo_root)
    payload_dir = Path(args.payloads_dir) if args.payloads_dir else default_dir
    catalog_path = Path(args.catalog) if args.catalog else default_catalog

    if not payload_dir.is_dir():
        print("payload directory not found: %s" % payload_dir, file=sys.stderr)
        return 1
    payloads = read_payloads(payload_dir=payload_dir, repo_root=repo_root)
    if args.category and args.category.lower() not in CATEGORY_INFO:
        print("unknown category %r (known: %s)" % (args.category, ", ".join(CATEGORY_ORDER)), file=sys.stderr)
        return 2
    if args.risk and args.risk.lower() not in RISK_LEVELS:
        print("unknown risk level %r (known: %s)" % (args.risk, ", ".join(RISK_LEVELS)), file=sys.stderr)
        return 2
    rows = _filter(payloads, args.category, args.risk, args.os)

    if args.write:
        text = render_markdown(payloads)
        catalog_path.parent.mkdir(parents=True, exist_ok=True)
        with open(catalog_path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        print("wrote %s (%d payloads, %d bytes)" % (catalog_path, len(payloads), len(text.encode("utf-8"))))

    if args.check:
        problems = check_payloads(payloads)
        drift = ""
        expected = render_markdown(payloads)
        try:
            with open(catalog_path, "r", encoding="utf-8") as handle:
                current = handle.read()
        except OSError:
            current = None
        if current is None:
            drift = "catalog file missing: %s" % catalog_path
        elif current.replace("\r\n", "\n") != expected:
            drift = "catalog is out of date: run python3 tools/badusb_catalog.py --write"
        if problems or drift:
            for line in problems:
                print("payload problem: %s" % line)
            if drift:
                print(drift)
            return 1
        print("badusb catalog OK: %s (catalog in sync at %s)" % (_summary(payloads), catalog_path))
        return 0

    if args.json:
        data = {
            "count": len(rows),
            "total": len(payloads),
            "categories": category_counts(payloads),
            "risks": risk_counts(payloads),
            "payloads": rows,
        }
        print(json.dumps(data, indent=2, sort_keys=True))
        return 0

    if args.list:
        for p in rows:
            print("%s\t%s\t%s\t%s\t%s" % (p["id"], p["category"], p.get("risk_level") or "", p.get("os") or "", p.get("title") or ""))
        return 0

    if args.category or args.risk or args.os:
        for p in rows:
            print("%-36s %-5s %-6s %s" % (p["id"], p["category"], p.get("risk_level") or "", p.get("title") or ""))
        print("%d payload(s)" % len(rows))
        return 0

    counts = category_counts(payloads)
    print("BadUSB payload library: %s" % payload_dir)
    for name in list(CATEGORY_ORDER) + sorted(n for n in counts if n not in CATEGORY_ORDER):
        if counts.get(name):
            print("  %-6s %3d  %s" % (name, counts[name], category_label(name)))
    problems = check_payloads(payloads)
    print(_summary(payloads))
    print("catalog: %s (%s)" % (catalog_path, "present" if catalog_path.is_file() else "missing - run --write"))
    if problems:
        for line in problems[:40]:
            print("  problem: %s" % line)
        print("%d payload problem(s)" % len(problems))
        return 1
    print("OK - every payload compiles and carries the five-field header")
    return 0


if __name__ == "__main__":
    sys.exit(main())
