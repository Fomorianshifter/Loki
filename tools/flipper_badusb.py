#!/usr/bin/env python3
"""Convert Loki's bundled BadUSB .duck payloads to Flipper Zero BadUSB .txt files.

The Flipper Zero BadUSB app (firmware 1.5.x) reads DuckyScript-style .txt files
from badusb/ on the SD card.  Its dialect matches ours except that Command
(CMD) is spelled GUI, single-letter keys are layout characters (lowercase =
no Shift), and only the key names in ducky_script_keycodes.c exist.  This tool
rewrites each payloads/badusb/<name>.duck into flipper/badusb/<name>.txt, keeps
the five-line REM header, validates every output line against the Flipper
command/key tables, and packs a ready-to-copy flipper/loki_badusb.zip whose
badusb/ folder can be extracted at the SD-card root.

    python3 tools/flipper_badusb.py              # counts + verdict
    python3 tools/flipper_badusb.py --list       # one line per payload
    python3 tools/flipper_badusb.py --json       # machine-readable manifest
    python3 tools/flipper_badusb.py --write      # regenerate flipper/badusb + zip
    python3 tools/flipper_badusb.py --check      # exit 1 on drift / invalid output
    python3 tools/flipper_badusb.py --out DIR    # write somewhere else

Exit codes: 0 ok, 1 --check found drift or an invalid line, 2 usage error.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = Path(__file__).resolve().parent
for _path in (str(REPO_ROOT), str(TOOLS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import badusb_catalog  # noqa: E402

DEFAULT_PAYLOAD_DIR = REPO_ROOT / "payloads" / "badusb"
DEFAULT_OUT_DIR = REPO_ROOT / "flipper" / "badusb"
DEFAULT_ZIP = REPO_ROOT / "flipper" / "loki_badusb.zip"
ZIP_FOLDER = "badusb"
ZIP_DATE = (2026, 1, 1, 0, 0, 0)

# Tables from flipperdevices/flipperzero-firmware
# applications/main/bad_usb/helpers/ducky_script_commands.c and
# ducky_script_keycodes.c (dev branch, firmware 1.5.x).
FLIPPER_COMMANDS = {
    "REM", "ID", "BT_ID", "BLE_ID", "DELAY", "STRING", "STRINGLN",
    "DEFAULT_DELAY", "DEFAULTDELAY", "STRINGDELAY", "STRING_DELAY",
    "DEFAULT_STRING_DELAY", "DEFAULTSTRINGDELAY", "REPEAT", "SYSRQ",
    "ALTCHAR", "ALTSTRING", "ALTCODE", "HOLD", "RELEASE",
    "WAIT_FOR_BUTTON_PRESS", "MEDIA", "GLOBE", "MOUSEMOVE", "MOUSE_MOVE",
    "MOUSESCROLL", "MOUSE_SCROLL",
}
FLIPPER_MODIFIERS = {"CTRL", "CONTROL", "SHIFT", "ALT", "GUI", "WINDOWS"}
FLIPPER_KEYS = {
    "DOWNARROW", "DOWN", "LEFTARROW", "LEFT", "RIGHTARROW", "RIGHT",
    "UPARROW", "UP", "ENTER", "BREAK", "PAUSE", "CAPSLOCK", "DELETE",
    "BACKSPACE", "END", "ESC", "ESCAPE", "HOME", "INSERT", "NUMLOCK",
    "PAGEUP", "PAGEDOWN", "PRINTSCREEN", "SCROLLLOCK", "SPACE", "TAB",
    "MENU", "APP",
    *("F%d" % number for number in range(1, 25)),
}
FLIPPER_MEDIA_KEYS = {
    "POWER", "REBOOT", "SLEEP", "LOGOFF", "EXIT", "HOME", "BACK", "FORWARD",
    "REFRESH", "SNAPSHOT", "PLAY", "PAUSE", "PLAY_PAUSE", "NEXT_TRACK",
    "PREV_TRACK", "STOP", "EJECT", "MUTE", "VOLUME_UP", "VOLUME_DOWN", "FN",
    "BRIGHT_UP", "BRIGHT_DOWN",
}
# Hak5 modifiers our compiler accepts that Flipper spells differently.
_MODIFIER_MAP = {
    "CMD": "GUI",
    "COMMAND": "GUI",
    "WIN": "GUI",
    "WINDOWS": "GUI",
    "CONTROL": "CTRL",
    "OPTION": "ALT",
    "OPT": "ALT",
}
_NUMBER_COMMANDS = {
    "DELAY", "DEFAULT_DELAY", "DEFAULTDELAY", "REPEAT", "STRINGDELAY",
    "STRING_DELAY", "DEFAULT_STRING_DELAY", "DEFAULTSTRINGDELAY",
}
_KEY_SPLIT = re.compile(r"[\s+\-]+")


def _normalize_newlines(text):
    return str(text or "").replace("\r\n", "\n").replace("\r", "\n")


def convert_key_line(line):
    """Rewrite a DuckyScript key-combo line into Flipper's dialect.

    CMD -> GUI, single-letter keys lowercased (Flipper layouts send Shift for
    uppercase ASCII), modifiers/windows aliases normalised.  Returns the
    rewritten line (unchanged when it is not a key line, e.g. STRING).
    """
    stripped = line.strip()
    if not stripped:
        return ""
    tokens = _KEY_SPLIT.split(stripped)
    tokens = [token for token in tokens if token]
    if not tokens:
        return ""
    out = []
    for index, token in enumerate(tokens):
        upper = token.upper()
        is_last = index == len(tokens) - 1
        if upper in _MODIFIER_MAP:
            out.append(_MODIFIER_MAP[upper])
        elif upper in FLIPPER_MODIFIERS:
            out.append(upper)
        elif is_last and len(token) == 1:
            # Single character key: Flipper maps lowercase layout chars to the
            # plain key; an uppercase letter would add an unwanted Shift.
            out.append(token.lower() if token.isalpha() else token)
        elif upper in FLIPPER_KEYS:
            out.append(upper)
        elif len(token) == 1:
            out.append(token)
        else:
            # Unknown token: keep it so validate_script reports it.
            out.append(token)
    return " ".join(out)


def validate_line(line):
    """Return None when *line* is valid Flipper BadUSB, else an error string."""
    stripped = str(line or "").strip()
    if not stripped:
        return None
    match = re.match(r"^(\S+)(?:\s(.*))?$", stripped)
    if not match:
        return "unparseable line"
    head = match.group(1)
    arg = match.group(2) if match.group(2) is not None else ""
    upper = head.upper()
    if upper in ("REM", "ID", "BT_ID", "BLE_ID"):
        return None
    if upper not in FLIPPER_COMMANDS:
        # A key combo starting with a modifier or key name.
        tokens = _KEY_SPLIT.split(stripped)
        tokens = [token for token in tokens if token]
        for index, token in enumerate(tokens):
            up = token.upper()
            is_last = index == len(tokens) - 1
            if up in FLIPPER_MODIFIERS:
                continue
            if is_last:
                if up in FLIPPER_KEYS or len(token) == 1:
                    return None
                return "unknown Flipper key %r" % token
            if up in FLIPPER_MODIFIERS:
                continue
            return "unexpected token %r in key combo" % token
        return "empty key combo"
    if upper in _NUMBER_COMMANDS:
        if not re.match(r"^\d+$", arg.strip()):
            return "%s needs a number" % upper
    if upper == "MEDIA" and arg.strip().upper() not in FLIPPER_MEDIA_KEYS:
        return "unknown media key %r" % arg
    return None


def validate_script(text):
    """List of {line, message} errors for a Flipper BadUSB script."""
    errors = []
    for number, raw in enumerate(_normalize_newlines(text).split("\n"), 1):
        line = raw.strip()
        if not line:
            continue
        # lines whose command is STRING/STRINGLN/REM/ALTSTRING may hold any text
        head = line.split(None, 1)[0].upper()
        if head in ("STRING", "STRINGLN", "REM", "ALTSTRING", "ALTCODE",
                    "ID", "BT_ID", "BLE_ID"):
            continue
        problem = validate_line(line)
        if problem:
            errors.append({"line": number, "message": problem, "text": line[:80]})
    return errors


def convert_script(script):
    """Convert a Loki .duck script to Flipper BadUSB text."""
    out = []
    for raw in _normalize_newlines(script).split("\n"):
        stripped = raw.strip()
        if not stripped:
            out.append("")
            continue
        head = stripped.split(None, 1)[0]
        upper = head.upper()
        if upper in ("STRING", "STRINGLN", "REM", "ID", "BT_ID", "BLE_ID",
                     "DELAY", "DEFAULT_DELAY", "DEFAULTDELAY", "REPEAT",
                     "STRINGDELAY", "STRING_DELAY", "DEFAULT_STRING_DELAY",
                     "DEFAULTSTRINGDELAY", "ALTCHAR", "ALTSTRING", "ALTCODE",
                     "WAIT_FOR_BUTTON_PRESS", "MEDIA", "HOLD", "RELEASE",
                     "SYSRQ", "GLOBE", "MOUSEMOVE", "MOUSE_MOVE",
                     "MOUSESCROLL", "MOUSE_SCROLL"):
            out.append(stripped)
        else:
            out.append(convert_key_line(stripped))
    text = "\n".join(out)
    if not text.endswith("\n"):
        text += "\n"
    return text


def render_readme(payloads):
    counts = {}
    for payload in payloads:
        counts[payload.get("category", "general")] = counts.get(payload.get("category", "general"), 0) + 1
    order = [name for name in badusb_catalog.CATEGORY_ORDER if name in counts]
    order += sorted(name for name in counts if name not in order)
    lines = [
        "# Flipper Zero BadUSB scripts",
        "",
        "Generated from payloads/badusb by tools/flipper_badusb.py - do not edit by hand.",
        "",
        "Copy every .txt file in this folder to the badusb/ folder on the Flipper",
        "SD card (qFlipper / mount the card), or extract flipper/loki_badusb.zip at",
        "the SD-card root (it contains badusb/). Then open Apps > BadUSB on the",
        "Flipper, pick a script and press OK to run it.",
        "",
        "Dialect: CMD was rewritten to GUI, single-letter keys lowercased; the",
        "five-line REM header (TITLE/OS/RISK/REQUIRES/USAGE) is kept so BadUSB",
        "and the /badusb page still show it.",
        "",
        "Regenerate: python3 tools/flipper_badusb.py --write",
        "Verify:     python3 tools/flipper_badusb.py --check",
        "",
        "%d scripts: %s" % (len(payloads), ", ".join("%s %d" % (name, counts[name]) for name in order)),
        "",
    ]
    return "\n".join(lines)


def build_outputs(payload_dir=None, out_dir=None):
    """Return (files_dict_path_name->text, records, errors)."""
    payload_dir = Path(payload_dir) if payload_dir is not None else DEFAULT_PAYLOAD_DIR
    out_dir = Path(out_dir) if out_dir is not None else DEFAULT_OUT_DIR
    source_records = badusb_catalog.read_payloads(payload_dir=payload_dir)
    records = []
    files = {}
    errors = []
    for record in source_records:
        path = payload_dir / record["file"]
        item = dict(record)
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            errors.append({"file": record["file"], "error": str(exc)})
            records.append(item)
            continue
        converted = convert_script(source)
        problems = validate_script(converted)
        if problems:
            errors.append({"file": record["file"], "errors": problems})
        target = Path(record["file"]).with_suffix(".txt").name
        files[target] = converted
        item["flipper_file"] = target
        item["flipper_lines"] = len(converted.splitlines())
        item["flipper_valid"] = not problems
        item["flipper_error"] = problems[0]["message"] if problems else ""
        records.append(item)
    files["README.md"] = render_readme(records)
    return files, records, errors


def zip_bytes(files):
    """Deterministic zip holding badusb/<name>.txt + badusb/README.md."""
    import io

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            if name == "README.md":
                continue
            info = zipfile.ZipInfo(ZIP_FOLDER + "/" + name, date_time=ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, files[name].encode("utf-8"))
        readme = zipfile.ZipInfo(ZIP_FOLDER + "/README.md", date_time=ZIP_DATE)
        readme.compress_type = zipfile.ZIP_DEFLATED
        readme.external_attr = 0o644 << 16
        archive.writestr(readme, files["README.md"].encode("utf-8"))
    return buffer.getvalue()


def write_outputs(payload_dir=None, out_dir=None, zip_path=None):
    out_dir = Path(out_dir) if out_dir is not None else DEFAULT_OUT_DIR
    zip_path = Path(zip_path) if zip_path is not None else DEFAULT_ZIP
    files, records, errors = build_outputs(payload_dir, out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    keep = set(files)
    for name, text in files.items():
        (out_dir / name).write_text(text, encoding="utf-8", newline="\n")
    for stale in out_dir.glob("*.txt"):
        if stale.name not in keep:
            stale.unlink()
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    zip_path.write_bytes(zip_bytes(files))
    return files, records, errors


def check_outputs(payload_dir=None, out_dir=None, zip_path=None):
    """Return list of drift/problem strings (empty when everything matches)."""
    out_dir = Path(out_dir) if out_dir is not None else DEFAULT_OUT_DIR
    zip_path = Path(zip_path) if zip_path is not None else DEFAULT_ZIP
    files, records, errors = build_outputs(payload_dir, out_dir)
    problems = []
    for record in errors:
        problems.append("%s: %s" % (record.get("file"), record.get("error") or record.get("errors")))
    existing = {path.name: path for path in out_dir.glob("*.txt")} if out_dir.is_dir() else {}
    for name, text in files.items():
        if name.endswith(".txt"):
            path = out_dir / name
            if not path.is_file():
                problems.append("missing %s" % name)
            elif path.read_text(encoding="utf-8", errors="replace") != text:
                problems.append("drift %s" % name)
    for name in existing:
        if name not in files:
            problems.append("extra %s" % name)
    readme = out_dir / "README.md"
    if not readme.is_file():
        problems.append("missing README.md")
    elif readme.read_text(encoding="utf-8", errors="replace") != files["README.md"]:
        problems.append("drift README.md")
    if not zip_path.is_file():
        problems.append("missing %s" % zip_path.name)
    elif zip_path.read_bytes() != zip_bytes(files):
        problems.append("drift %s" % zip_path.name)
    return problems


def _summary(payloads, errors):
    counts = {}
    for payload in payloads:
        counts[payload.get("category", "general")] = counts.get(payload.get("category", "general"), 0) + 1
    invalid = sum(1 for p in payloads if p.get("flipper_valid") is False)
    return {
        "count": len(payloads),
        "categories": counts,
        "invalid": invalid,
        "errors": errors,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="flipper_badusb.py",
        description="Convert bundled BadUSB .duck payloads into Flipper Zero .txt scripts.",
    )
    parser.add_argument("--payload-dir", default=str(DEFAULT_PAYLOAD_DIR), help="bundled .duck folder")
    parser.add_argument("--out", default=str(DEFAULT_OUT_DIR), help="output folder (default flipper/badusb)")
    parser.add_argument("--zip", default=str(DEFAULT_ZIP), help="zip path (default flipper/loki_badusb.zip)")
    parser.add_argument("--list", action="store_true", help="one line per payload")
    parser.add_argument("--json", action="store_true", help="print the manifest as JSON")
    parser.add_argument("--write", action="store_true", help="regenerate flipper/badusb and the zip")
    parser.add_argument("--check", action="store_true", help="verify generated files match the payloads")
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])

    if args.write:
        files, records, errors = write_outputs(args.payload_dir, args.out, args.zip)
    else:
        files, records, errors = build_outputs(args.payload_dir, args.out)
    payloads = [record for record in records if record.get("file")]
    summary = _summary(payloads, errors)

    if args.check:
        problems = check_outputs(args.payload_dir, args.out, args.zip)
        if args.json:
            print(json.dumps({"ok": not problems, "problems": problems, "summary": summary}, indent=2))
        elif problems:
            print("flipper badusb: FAIL - %d problem(s)" % len(problems))
            for problem in problems[:30]:
                print("  " + problem)
        else:
            print("flipper badusb: OK - %d scripts valid and in sync" % summary["count"])
        return 1 if problems else 0

    if args.json:
        print(json.dumps({"summary": summary, "payloads": payloads}, indent=2, default=str))
        return 1 if errors else 0
    if args.list:
        for payload in sorted(payloads, key=lambda item: item["file"]):
            print("%-42s %-7s %-7s %s" % (
                payload.get("flipper_file") or payload.get("file"),
                payload.get("category", ""),
                payload.get("risk_level", ""),
                payload.get("title", ""),
            ))
        return 1 if errors else 0
    counts = ", ".join("%s %d" % (name, summary["categories"][name]) for name in summary["categories"])
    print("Flipper BadUSB scripts: %d (%s)" % (summary["count"], counts))
    print("output: %s" % args.out)
    print("zip:    %s (contains badusb/)" % args.zip)
    if errors:
        print("errors: %d" % len(errors))
        for error in errors[:10]:
            print("  " + str(error))
        return 1
    print("all scripts valid for Flipper BadUSB (commands + keycodes checked)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
