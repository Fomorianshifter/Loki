"""badusb: Ducky Script payloads over a USB HID gadget, behind a safety switch.

The plugin turns a Hak5-style Ducky Script into HID keyboard reports and
writes each 8-byte report to the gadget device (default `/dev/hidg0`,
created by `scripts/setup_badusb_gadget.sh` on a Pi in peripheral mode).
When the device is absent (Windows/Mac dev box, or a Pi without the gadget)
runs happen in **simulation**: the same timing and steps, no keystrokes sent.

Safety switch (the "arm" interlock):

* A payload never runs while the switch is SAFE. Arm it from the BadUSB page
  (`POST /api/badusb/arm`) or `plugin.command("arm")`.
* Arming lasts `arm_timeout` seconds (default 60), then disarms itself.
* One arm = one run: the switch drops to SAFE the moment a run starts.
  A queued run (`run_queue`) spends one arm for the whole queue pass: each
  payload starts as the previous one finishes cleanly, until the queue is
  empty, a payload fails or is stopped, or the switch is disarmed.
* Optional hardware interlock: set `safety_gpio` to a BCM pin; run()
  refuses while that pin's value file (`/sys/class/gpio/gpioN/value`,
  or `safety_gpio_path`) is not active (`safety_gpio_active = "high"|"low"`).

Payload metadata lives in the leading REM block.  Bundled payloads start
with `REM TITLE: <title>` / `REM OS: <os>` / `REM RISK: <low|medium|high> -
<note>` / `REM REQUIRES: ...` / `REM USAGE: ...`; an optional
`REM CATEGORY: sec | TAGS: wifi, password` line (or one key per line) is
accepted too.  The first plain `REM <text>` line is the description (the
TITLE value when there is none).  Without a CATEGORY line the category comes
from the <category>-<slug> filename prefix (win, mac, linux, pi, loki, recon,
sec, prank, demo; legacy names via LEGACY_CATEGORY) and is "general" when
unknown.

Published to shared_state (survives the main loop's frame swap because
on_tick writes the same keys into the frame dict):

* `shared_state["badusb"]` — snapshot: armed / arm_remaining / physical
  switch / backend ("hid" or "simulation") / running / payloads (each with
  category + tags) / categories / queue / queue_active / history.
* `shared_state["badusb_command"]` — `command(action, payload)` callable
  used by the web UI and the screen: action is `state`, `arm`, `disarm`,
  `run`, `stop`, `enqueue` (`queue`), `dequeue`, `clear_queue`, `run_queue`,
  `save`, `delete` or `refresh`; every reply is a JSON-ready dict with `ok`
  and, on failure, `code` (`not_armed`, `busy`, `unknown_payload`,
  `invalid_payload`, `safety_switch_open`, `device_error`, `queue_full`,
  `not_queued`, `empty_queue`) and `error`.

Config (`[plugins.badusb]`, all optional — the plugin is ON by default):

    enabled            true
    payloads_dir       "~/.local/share/loki/badusb/payloads"  # user .duck/.txt files
    bundled_dir        "<repo>/payloads/badusb"               # shipped payloads
    use_bundled        true
    device             "/dev/hidg0"
    simulate           false        # true = never touch the device
    arm_timeout        60           # seconds until an arm expires (5..3600)
    safety_gpio        0            # BCM pin for a physical arm switch; 0 = none
    safety_gpio_active "high"       # "high" (value 1) or "low" (value 0)
    safety_gpio_path   ""           # override the value file path
    press_delay_ms     12           # time a key is held down
    interkey_delay_ms  18           # gap between keystrokes
    default_delay_ms   0            # implicit DEFAULT_DELAY for every payload
    max_script_bytes   16384
    max_queue          16           # run-queue length cap (1..64)
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
import threading
import time
from pathlib import Path

logger = logging.getLogger("loki.badusb")

try:
    from plugins.base import Plugin
except Exception:
    class Plugin:  # type: ignore[no-redef]
        def __init__(self, config=None):
            self.config = config

        def on_start(self, loki):
            pass

        def on_tick(self, state):
            pass

        def on_stop(self):
            pass

PLUGIN_NAME = "badusb"

MOD_CTRL = 0x01
MOD_SHIFT = 0x02
MOD_ALT = 0x04
MOD_GUI = 0x08

_MOD_BITS = {
    "CTRL": MOD_CTRL,
    "CONTROL": MOD_CTRL,
    "LEFT_CTRL": MOD_CTRL,
    "LCTRL": MOD_CTRL,
    "SHIFT": MOD_SHIFT,
    "LEFT_SHIFT": MOD_SHIFT,
    "LSHIFT": MOD_SHIFT,
    "ALT": MOD_ALT,
    "OPTION": MOD_ALT,
    "LEFT_ALT": MOD_ALT,
    "LALT": MOD_ALT,
    "GUI": MOD_GUI,
    "WINDOWS": MOD_GUI,
    "WIN": MOD_GUI,
    "CMD": MOD_GUI,
    "COMMAND": MOD_GUI,
    "SUPER": MOD_GUI,
    "LEFT_GUI": MOD_GUI,
    "LGUI": MOD_GUI,
    "RIGHT_CTRL": 0x10,
    "RCTRL": 0x10,
    "RIGHT_SHIFT": 0x20,
    "RSHIFT": 0x20,
    "RIGHT_ALT": 0x40,
    "RALT": 0x40,
    "ALTGR": 0x40,
    "RIGHT_GUI": 0x80,
    "RGUI": 0x80,
}

_KEY_CODES = {
    "ENTER": 0x28,
    "RETURN": 0x28,
    "TAB": 0x2B,
    "SPACE": 0x2C,
    "BACKSPACE": 0x2A,
    "DELETE": 0x4C,
    "DEL": 0x4C,
    "ESC": 0x29,
    "ESCAPE": 0x29,
    "CAPSLOCK": 0x39,
    "CAPS_LOCK": 0x39,
    "UP": 0x52,
    "DOWN": 0x51,
    "LEFT": 0x50,
    "RIGHT": 0x4F,
    "HOME": 0x4A,
    "END": 0x4D,
    "INSERT": 0x49,
    "INS": 0x49,
    "PAGEUP": 0x4B,
    "PAGE_UP": 0x4B,
    "PAGEDOWN": 0x4E,
    "PAGE_DOWN": 0x4E,
    "PRINTSCREEN": 0x46,
    "PRTSC": 0x46,
    "SCROLLLOCK": 0x47,
    "PAUSE": 0x48,
    "MENU": 0x65,
    "APP": 0x65,
    "NUMLOCK": 0x53,
    "NUM_LOCK": 0x53,
}
for _f_number in range(1, 13):
    _KEY_CODES["F%d" % _f_number] = 0x39 + _f_number  # F1 = 0x3A .. F12 = 0x45


def _build_char_map():
    table = {}
    for index, ch in enumerate("abcdefghijklmnopqrstuvwxyz"):
        code = 0x04 + index
        table[ch] = (0, code)
        table[ch.upper()] = (MOD_SHIFT, code)
    for index, ch in enumerate("1234567890"):
        table[ch] = (0, 0x1E + index)
    for index, ch in enumerate("!@#$%^&*()"):
        table[ch] = (MOD_SHIFT, 0x1E + index)
    for plain, shifted, code in (
        ("-", "_", 0x2D),
        ("=", "+", 0x2E),
        ("[", "{", 0x2F),
        ("]", "}", 0x30),
        ("\\", "|", 0x31),
        (";", ":", 0x33),
        ("'", '"', 0x34),
        ("`", "~", 0x35),
        (",", "<", 0x36),
        (".", ">", 0x37),
        ("/", "?", 0x38),
    ):
        table[plain] = (0, code)
        table[shifted] = (MOD_SHIFT, code)
    table[" "] = (0, 0x2C)
    table["\t"] = (0, 0x2B)
    table["\n"] = (0, 0x28)
    return table


CHAR_MAP = _build_char_map()

_SPECIAL_CHAR_LABELS = {" ": "SPACE", "\t": "TAB", "\n": "ENTER"}
_PAYLOAD_SUFFIXES = (".duck", ".txt")
_NAME_RE = re.compile(r"[^a-z0-9]+")
_MAX_LISTED_ERRORS = 12
_MAX_REPEAT = 500
_HISTORY_SIZE = 12
DEFAULT_PAYLOADS_DIR = "~/.local/share/loki/badusb/payloads"
DEFAULT_DEVICE = "/dev/hidg0"
DEFAULT_ARM_TIMEOUT = 60.0
DEFAULT_MAX_SCRIPT_BYTES = 16384
DEFAULT_MAX_QUEUE = 16
KNOWN_CATEGORIES = ("win", "mac", "linux", "pi", "loki", "recon", "sec", "prank", "demo")
LEGACY_CATEGORY = {
    "hello-notepad": "demo",
    "lock-screen": "win",
    "system-info-win": "win",
    "wifi-key-win": "win",
}
_MAX_TAGS = 8
BUNDLED_PAYLOAD_DIR = Path(__file__).resolve().parent.parent / "payloads" / "badusb"


# ---------------------------------------------------------------------------
# Ducky Script compiler


def _parse_nonneg_int(value):
    """Non-negative base-10 integer from str/int, else None."""
    if isinstance(value, bool):
        return None
    try:
        number = int(str(value).strip(), 10)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def char_key(ch):
    """(modifiers, keycode) for one US-layout character, or None."""
    return CHAR_MAP.get(ch)


def _char_label(ch):
    if ch in _SPECIAL_CHAR_LABELS:
        return _SPECIAL_CHAR_LABELS[ch]
    mods = CHAR_MAP.get(ch, (0, 0))[0]
    return ("SHIFT " if mods & MOD_SHIFT else "") + ch


def _parse_key_token(token):
    """(modifiers, keycode, label) for a key name or single character."""
    upper = token.upper()
    if upper in _KEY_CODES:
        return 0, _KEY_CODES[upper], upper
    if len(token) == 1:
        mapped = CHAR_MAP.get(token)
        if mapped is not None:
            return mapped[0], mapped[1], token
    return None


def parse_key_combo(text):
    """Parse "GUI r", "CTRL ALT DELETE" or "CTRL-SHIFT-ESC" -> (mods, key, label)."""
    tokens = [tok for tok in re.split(r"[\s+\-]+", str(text or "").strip()) if tok]
    if not tokens:
        return None
    mods = 0
    key = None
    labels = []
    for token in tokens:
        upper = token.upper()
        if upper in _MOD_BITS:
            if key is not None:
                return None
            mods |= _MOD_BITS[upper]
            labels.append(upper)
            continue
        if key is not None:
            return None
        parsed = _parse_key_token(token)
        if parsed is None:
            return None
        key_mods, keycode, key_label = parsed
        mods |= key_mods
        key = keycode
        labels.append(key_label)
    if key is None and mods == 0:
        return None
    return mods, key or 0, "+".join(labels)


def _tap(mods, key, lineno, label):
    return {"kind": "tap", "mods": int(mods), "key": int(key), "line": lineno, "label": label}


def _delay(ms, lineno):
    return {"kind": "delay", "ms": int(ms), "line": lineno, "label": "DELAY %d" % int(ms)}


def _with_default_delay(steps, default_delay, lineno):
    if default_delay <= 0:
        return list(steps)
    spaced = []
    for step in steps:
        spaced.append(step)
        spaced.append(_delay(default_delay, lineno))
    return spaced


def compile_script(text, default_delay_ms=0):
    """Compile Ducky Script text into executable steps.

    Returns {"steps": [...], "errors": [{"line", "message"}], "keystrokes",
    "commands"}. Steps are {"kind": "tap", "mods", "key", "line", "label"} or
    {"kind": "delay", "ms", "line", "label"}. Bad lines are reported in
    "errors" and skipped; they never raise.
    """
    steps = []
    errors = []
    keystrokes = 0
    commands = 0
    try:
        default_delay = max(0, int(default_delay_ms))
    except (TypeError, ValueError):
        default_delay = 0
    last_steps = None
    raw_text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")

    def add_error(lineno, message):
        if len(errors) < _MAX_LISTED_ERRORS:
            errors.append({"line": lineno, "message": message})

    for lineno, raw in enumerate(raw_text.split("\n"), 1):
        line = raw.strip()
        if not line:
            continue
        match = re.match(r"^(\S+)(?:\s(.*))?$", line)
        if not match:
            continue
        head = match.group(1)
        arg = match.group(2) if match.group(2) is not None else ""
        cmd = head.upper()

        if cmd == "REM":
            continue

        if cmd == "DELAY":
            ms = _parse_nonneg_int(arg)
            if ms is None:
                add_error(lineno, "DELAY needs a number of milliseconds")
                continue
            commands += 1
            last_steps = [_delay(ms, lineno)] if ms > 0 else []
            steps.extend(last_steps)
            continue

        if cmd in ("DEFAULT_DELAY", "DEFAULTDELAY"):
            ms = _parse_nonneg_int(arg)
            if ms is None:
                add_error(lineno, "DEFAULT_DELAY needs a number of milliseconds")
                continue
            default_delay = ms
            commands += 1
            last_steps = []
            continue

        if cmd in ("STRING", "STRINGLN"):
            produced = []
            for ch in arg:
                mapped = CHAR_MAP.get(ch)
                if mapped is None:
                    add_error(lineno, "STRING cannot type %r" % ch)
                    continue
                produced.append(_tap(mapped[0], mapped[1], lineno, _char_label(ch)))
            if cmd == "STRINGLN":
                produced.append(_tap(0, _KEY_CODES["ENTER"], lineno, "ENTER"))
            produced = _with_default_delay(produced, default_delay, lineno)
            commands += 1
            keystrokes += sum(1 for step in produced if step["kind"] == "tap")
            last_steps = produced
            steps.extend(produced)
            continue

        if cmd == "REPEAT":
            count = _parse_nonneg_int(arg)
            if count is None or count < 1:
                add_error(lineno, "REPEAT needs a count of 1 or more")
                continue
            if count > _MAX_REPEAT:
                add_error(lineno, "REPEAT count is too large (max %d)" % _MAX_REPEAT)
                continue
            if last_steps is None:
                add_error(lineno, "REPEAT has nothing to repeat")
                continue
            commands += 1
            repeated = []
            for _ in range(count):
                repeated.extend(dict(step, line=lineno) for step in last_steps)
            keystrokes += sum(1 for step in repeated if step["kind"] == "tap")
            steps.extend(repeated)
            continue

        combo = parse_key_combo(line)
        if combo is None:
            add_error(lineno, "unknown command: %s" % head)
            continue
        mods, key, label = combo
        produced = [_tap(mods, key, lineno, label)]
        produced = _with_default_delay(produced, default_delay, lineno)
        commands += 1
        keystrokes += 1
        last_steps = produced
        steps.extend(produced)

    return {"steps": steps, "errors": errors, "keystrokes": keystrokes, "commands": commands}


def keyframe(mods, key):
    """One 8-byte boot-keyboard HID report: modifiers, 0, key, 0, 0, 0, 0, 0."""
    return bytes((int(mods) & 0xFF, 0, int(key) & 0xFF, 0, 0, 0, 0, 0))


# ---------------------------------------------------------------------------
# Payload library


def slugify(text):
    """Lowercase dash slug; empty when *text* has no letters or digits."""
    return _NAME_RE.sub("-", str(text or "").strip().lower()).strip("-")[:64]


def _title_from_stem(stem):
    words = [word for word in re.split(r"[\s_\-]+", str(stem or "")) if word]
    return " ".join(word[:1].upper() + word[1:] for word in words) or "Payload"


_META_KEY_RE = re.compile(
    r"^(TITLE|OS|RISK|REQUIRES|USAGE|CATEGORY|CAT|CATEGORIES|TAGS|TAG)\s*:\s*(.*)$",
    re.IGNORECASE,
)
_META_SPLIT_RE = re.compile(r"[|;]+")
_CLEAN_WORD_RE = re.compile(r"[^a-z0-9_+.-]+")


def _clean_category(value):
    """Lowercase category slug ("" when empty)."""
    text = _CLEAN_WORD_RE.sub("-", str(value or "").strip().lower()).strip("-")
    return text[:16]


def _clean_tags(values):
    """Lowercase, deduped, bounded tag list from an iterable of strings."""
    tags = []
    if isinstance(values, str):
        values = re.split(r"[,\s]+", values)
    for value in values or ():
        tag = _CLEAN_WORD_RE.sub("-", str(value or "").strip().lower()).strip("-")[:20]
        if tag and tag not in tags:
            tags.append(tag)
        if len(tags) >= _MAX_TAGS:
            break
    return tags


def _category_from_stem(stem):
    """Category from <category>-<slug>; legacy names mapped; else "general"."""
    clean = str(stem or "").strip().lower()
    if clean in LEGACY_CATEGORY:
        return LEGACY_CATEGORY[clean]
    head, sep, _rest = clean.partition("-")
    if sep and head in KNOWN_CATEGORIES:
        return head
    return "general"


def _parse_script_meta(script):
    """Parse the leading REM block into header fields + description/category/tags.

    Bundled payloads start with a 5-line header:

        REM TITLE: <title>
        REM OS: <target os>
        REM RISK: <low|medium|high> - <note>
        REM REQUIRES: ...
        REM USAGE: ...

    Optional `REM CATEGORY: <cat> | TAGS: a, b` lines (or one key per REM
    line) are accepted too.  The first plain `REM <text>` line is the
    description; when there is none the TITLE value is used instead.
    Parsing stops at the first non-REM command.
    """
    meta = {
        "description": "",
        "title": "",
        "os": "",
        "risk": "",
        "risk_level": "",
        "requires": "",
        "usage": "",
        "category": "",
        "tags": [],
    }
    seen_description = False
    for raw in str(script or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        upper = line.upper()
        if upper != "REM" and not upper.startswith("REM "):
            break
        body = line[4:].strip() if len(line) > 3 else ""
        if not body:
            continue
        matched = False
        for part in _META_SPLIT_RE.split(body):
            match = _META_KEY_RE.match(part.strip())
            if not match:
                continue
            matched = True
            key = match.group(1).upper()
            value = match.group(2).strip()
            if key == "TITLE":
                if value and not meta["title"]:
                    meta["title"] = value[:160]
            elif key == "OS":
                if value and not meta["os"]:
                    meta["os"] = value[:80]
            elif key == "RISK":
                if value and not meta["risk"]:
                    meta["risk"] = value[:160]
                    word = value.split(" ", 1)[0].strip(" :-").lower()
                    if word in ("low", "medium", "high"):
                        meta["risk_level"] = word
            elif key == "REQUIRES":
                if value and not meta["requires"]:
                    meta["requires"] = value[:200]
            elif key == "USAGE":
                if value and not meta["usage"]:
                    meta["usage"] = value[:200]
            elif key in ("CATEGORY", "CAT", "CATEGORIES"):
                if value and not meta["category"]:
                    meta["category"] = _clean_category(value)
            else:  # TAGS / TAG
                meta["tags"] = _clean_tags(list(meta["tags"]) + re.split(r"[,\s]+", value))
        if matched:
            continue
        if not seen_description:
            meta["description"] = body[:160]
            seen_description = True
    if not meta["description"]:
        meta["description"] = meta["title"]
    return meta


def _script_metadata(script):
    """(description, category, tags) parsed from the leading REM block."""
    meta = _parse_script_meta(script)
    return meta["description"], meta["category"], meta["tags"]


def _describe_script(script):
    """First leading REM line (or the TITLE field) becomes the description."""
    return _parse_script_meta(script)["description"]


def _payload_record(payload_id, name, description, script, source, path, default_delay_ms):
    compiled = compile_script(script, default_delay_ms=default_delay_ms)
    errors = compiled["errors"]
    error = ""
    if errors:
        error = "line %d: %s" % (errors[0]["line"], errors[0]["message"])
    meta = _parse_script_meta(script)
    if not description:
        description = meta["description"]
    category = meta["category"] or _category_from_stem(payload_id)
    record = {
        "id": payload_id,
        "name": name,
        "title": meta["title"] or name,
        "description": description,
        "category": category,
        "tags": meta["tags"],
        "os": meta["os"],
        "risk": meta["risk"],
        "risk_level": meta["risk_level"],
        "requires": meta["requires"],
        "usage": meta["usage"],
        "source": source,
        "script": script,
        "lines": sum(1 for line in str(script).splitlines() if line.strip()),
        "keystrokes": compiled["keystrokes"],
        "commands": compiled["commands"],
        "valid": not errors,
        "error": error,
        "path": str(path),
    }
    return record, compiled


def load_payload_records(directories, default_delay_ms=0):
    """Read .duck/.txt payloads from [(source, directory), ...].

    Returns (records, compiled) where compiled maps payload id to its compiled
    script. A later directory's file with the same id replaces the earlier one
    (so a user copy overrides a bundled payload of the same name).
    """
    records = []
    compiled_map = {}
    index = {}
    for source, directory in directories:
        if not directory:
            continue
        folder = Path(os.path.expanduser(str(directory)))
        try:
            entries = sorted(folder.iterdir(), key=lambda item: item.name.lower())
        except OSError:
            continue
        for path in entries:
            try:
                if not path.is_file():
                    continue
            except OSError:
                continue
            if path.name.startswith(".") or path.suffix.lower() not in _PAYLOAD_SUFFIXES:
                continue
            payload_id = slugify(path.stem)
            if not payload_id:
                continue
            try:
                if path.stat().st_size > 65536:
                    continue
                script = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            record, compiled = _payload_record(
                payload_id,
                _title_from_stem(path.stem),
                _describe_script(script),
                script,
                source,
                path,
                default_delay_ms,
            )
            if payload_id in index:
                records[index[payload_id]] = record
            else:
                index[payload_id] = len(records)
                records.append(record)
            compiled_map[payload_id] = compiled
    return records, compiled_map


def save_payload_file(directory, name, script, description="", max_bytes=DEFAULT_MAX_SCRIPT_BYTES, default_delay_ms=0,
                      category="", tags=None):
    """Write a user payload atomically; returns its record + compiled map entry.

    `category` / `tags` are written as a `REM CATEGORY: x | TAGS: a, b` line
    right after the description line (when given).
    """
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValueError("payload name is required")
    payload_id = slugify(clean_name)
    if not payload_id:
        raise ValueError("payload name needs at least one letter or digit")
    text = str(script or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not text.strip():
        raise ValueError("script is empty")
    note = str(description or "").strip()[:160]
    body = text + "\n"
    if note and not text.lstrip().upper().startswith("REM"):
        body = "REM %s\n%s" % (note, body)
    meta_bits = []
    clean_category = _clean_category(category)
    clean_tags = _clean_tags(tags or [])
    if clean_category:
        meta_bits.append("CATEGORY: %s" % clean_category)
    if clean_tags:
        meta_bits.append("TAGS: %s" % ", ".join(clean_tags))
    if meta_bits:
        meta_line = "REM " + " | ".join(meta_bits)
        lines = body.split("\n")
        if lines and lines[0].upper().startswith("REM"):
            lines.insert(1, meta_line)
        else:
            lines.insert(0, meta_line)
        body = "\n".join(lines)
        if not body.endswith("\n"):
            body += "\n"
    if len(body.encode("utf-8")) > max_bytes:
        raise ValueError("script is larger than %d bytes" % max_bytes)
    folder = Path(os.path.expanduser(str(directory)))
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / (payload_id + ".duck")
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=str(folder), prefix=".badusb-", suffix=".tmp", delete=False, newline="\n"
    )
    try:
        handle.write(body)
        handle.close()
        os.replace(handle.name, str(target))
    except Exception:
        try:
            handle.close()
        except Exception:
            pass
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise
    script_text = target.read_text(encoding="utf-8", errors="replace")
    return _payload_record(
        payload_id,
        _title_from_stem(clean_name if clean_name == payload_id else payload_id),
        _describe_script(script_text),
        script_text,
        "user",
        target,
        default_delay_ms,
    )


def delete_user_payload(directory, payload_id):
    """Delete a saved payload file from *directory*. True when a file went away."""
    pid = slugify(payload_id)
    if not pid:
        return False
    folder = Path(os.path.expanduser(str(directory)))
    for suffix in _PAYLOAD_SUFFIXES:
        path = folder / (pid + suffix)
        try:
            if path.is_file():
                path.unlink()
                return True
        except OSError:
            continue
    return False


# ---------------------------------------------------------------------------
# Plugin


def _as_bool(value, default):
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off", ""):
        return False
    return default


def _as_int(value, default, minimum=None, maximum=None):
    if isinstance(value, bool) or value is None:
        number = default
    else:
        try:
            number = int(float(str(value).strip()))
        except (TypeError, ValueError):
            number = default
    if minimum is not None:
        number = max(minimum, number)
    if maximum is not None:
        number = min(maximum, number)
    return number


def _as_float(value, default, minimum=None, maximum=None):
    if isinstance(value, bool) or value is None:
        number = default
    else:
        try:
            number = float(str(value).strip())
        except (TypeError, ValueError):
            number = default
    if minimum is not None:
        number = max(minimum, number)
    if maximum is not None:
        number = min(maximum, number)
    return number


class BadUsbPlugin(Plugin):
    """Ducky Script runner with an arm-before-run safety switch."""

    def __init__(self, config=None, *, clock=time.time, mono=time.monotonic, sleeper=time.sleep):
        try:
            super().__init__(config)
        except TypeError:
            super().__init__()
        raw = config if isinstance(config, dict) else {}
        cfg = raw.get("plugin") if isinstance(raw.get("plugin"), dict) else raw
        self.config = cfg
        self.enabled = _as_bool(cfg.get("enabled", True), True)
        self.payloads_dir = os.path.expanduser(str(cfg.get("payloads_dir") or DEFAULT_PAYLOADS_DIR))
        bundled = cfg.get("bundled_dir")
        self.bundled_dir = os.path.expanduser(str(bundled)) if bundled else str(BUNDLED_PAYLOAD_DIR)
        self.use_bundled = _as_bool(cfg.get("use_bundled", True), True)
        self.device = str(cfg.get("device") or DEFAULT_DEVICE)
        self.simulate = _as_bool(cfg.get("simulate", False), False)
        self.arm_timeout = _as_float(cfg.get("arm_timeout", DEFAULT_ARM_TIMEOUT), DEFAULT_ARM_TIMEOUT, 5.0, 3600.0)
        self.default_delay_ms = _as_int(cfg.get("default_delay_ms", 0), 0, 0, 60000)
        self.press_delay = _as_int(cfg.get("press_delay_ms", 12), 12, 0, 5000) / 1000.0
        self.interkey_delay = _as_int(cfg.get("interkey_delay_ms", 18), 18, 0, 5000) / 1000.0
        self.max_script_bytes = _as_int(cfg.get("max_script_bytes", DEFAULT_MAX_SCRIPT_BYTES), DEFAULT_MAX_SCRIPT_BYTES, 256, 262144)
        self.safety_gpio = _as_int(cfg.get("safety_gpio", 0), 0, 0, 64)
        self.safety_gpio_active = str(cfg.get("safety_gpio_active") or "high").strip().lower()
        default_gpio_path = ("/sys/class/gpio/gpio%d/value" % self.safety_gpio) if self.safety_gpio else ""
        self.safety_gpio_path = os.path.expanduser(str(cfg.get("safety_gpio_path") or default_gpio_path))
        self.reload_interval = _as_float(cfg.get("reload_interval", 2.0), 2.0, 0.2, 60.0)
        self.max_queue = _as_int(cfg.get("max_queue", DEFAULT_MAX_QUEUE), DEFAULT_MAX_QUEUE, 1, 64)

        self._clock = clock
        self._mono = mono
        self._sleep = sleeper
        self._lock = threading.RLock()
        self._armed = False
        self._armed_at = None
        self._armed_until = None
        self._disarm_reason = ""
        self._running_meta = None
        self._stop_event = None
        self._thread = None
        self._last_result = None
        self._history = []
        self._payloads = []
        self._compiled = {}
        self._last_reload = float("-inf")
        self._sim_frames = []
        self._shared_state = None
        self._started = False
        self._queue = []
        self._queue_active = False
        self._library_sig = None
        self._reload_payloads()

    # -- payload library ----------------------------------------------------

    def _payload_directories(self):
        directories = []
        if self.use_bundled:
            directories.append(("bundled", self.bundled_dir))
        directories.append(("user", self.payloads_dir))
        return directories

    @staticmethod
    def _library_signature(directories):
        """Cheap fingerprint: (source, filename, mtime_ns, size) per payload file.

        Reading and compiling a large library (hundreds of .duck files) is
        expensive on a Pi; when the fingerprint is unchanged the compiled
        library is reused instead of re-read every reload_interval.
        """
        signature = []
        for source, directory in directories:
            folder = Path(os.path.expanduser(str(directory)))
            try:
                entries = sorted(os.scandir(folder), key=lambda entry: entry.name.lower())
            except OSError:
                signature.append((source, "", None, None))
                continue
            for entry in entries:
                name = entry.name
                if name.startswith(".") or Path(name).suffix.lower() not in _PAYLOAD_SUFFIXES:
                    continue
                try:
                    if not entry.is_file():
                        continue
                    stat_result = entry.stat()
                except OSError:
                    continue
                signature.append((source, name, stat_result.st_mtime_ns, stat_result.st_size))
        return tuple(signature)

    def _reload_payloads(self, force=True):
        directories = self._payload_directories()
        signature = self._library_signature(directories)
        if not force and signature == self._library_sig:
            return self._payloads
        records, compiled = load_payload_records(directories, self.default_delay_ms)
        with self._lock:
            self._payloads = records
            self._compiled = compiled
            self._library_sig = signature
        return records

    def save_payload(self, name, script, description="", category="", tags=None):
        record, compiled = save_payload_file(
            self.payloads_dir,
            name,
            script,
            description=description,
            max_bytes=self.max_script_bytes,
            default_delay_ms=self.default_delay_ms,
            category=category,
            tags=tags,
        )
        with self._lock:
            existing = next((i for i, item in enumerate(self._payloads) if item["id"] == record["id"]), None)
            if existing is None:
                self._payloads.append(record)
            else:
                self._payloads[existing] = record
            self._compiled[record["id"]] = compiled
            saved = {key: value for key, value in record.items() if key != "path"}
        return saved

    def delete_payload(self, payload_id):
        with self._lock:
            pid = slugify(payload_id)
            record = next((p for p in self._payloads if p["id"] == payload_id or p["id"] == pid), None)
            if record is None:
                return {"ok": False, "code": "unknown_payload", "error": "unknown payload: %s" % payload_id}
            if record["source"] != "user":
                return {"ok": False, "code": "not_deletable", "error": "bundled payloads cannot be deleted — save an edited copy instead"}
            removed = delete_user_payload(self.payloads_dir, record["id"])
            deleted_id = record["id"]
        self._reload_payloads()
        if not removed:
            return {"ok": False, "code": "unknown_payload", "error": "payload file was already removed"}
        return {"ok": True, "deleted": deleted_id}

    # -- safety switch and device -------------------------------------------

    def _refresh_armed(self, now):
        if self._armed and self._armed_until is not None and now >= self._armed_until:
            self._armed = False
            self._armed_at = None
            self._armed_until = None
            self._disarm_reason = "timeout"

    def _physical(self):
        if not self.safety_gpio:
            return {"configured": False, "pin": 0, "path": "", "on": True, "readable": True}
        path = self.safety_gpio_path
        try:
            raw = Path(path).read_text(encoding="ascii", errors="ignore").strip()
        except OSError:
            return {"configured": True, "pin": self.safety_gpio, "path": path, "on": False, "readable": False}
        if self.safety_gpio_active in ("low", "active_low", "0"):
            on = raw == "0"
        else:
            on = raw == "1"
        return {"configured": True, "pin": self.safety_gpio, "path": path, "on": on, "readable": True}

    def device_present(self):
        try:
            return bool(self.device) and os.path.exists(self.device)
        except OSError:
            return False

    def backend(self):
        if self.simulate:
            return "simulation"
        return "hid" if self.device_present() else "simulation"

    @property
    def simulated_frames(self):
        with self._lock:
            return [dict(frame) for frame in self._sim_frames]

    def arm(self, timeout=None, now=None):
        now = self._clock() if now is None else now
        with self._lock:
            self._refresh_armed(now)
            span = self.arm_timeout if timeout is None else _as_float(timeout, self.arm_timeout, 5.0, 3600.0)
            self._armed = True
            self._armed_at = now
            self._armed_until = now + span
            self._disarm_reason = ""
            return {"ok": True, "armed": True, "armed_until": self._armed_until, "arm_remaining": round(span, 1)}

    def disarm(self, reason="manual", now=None):
        now = self._clock() if now is None else now
        with self._lock:
            self._armed = False
            self._armed_at = None
            self._armed_until = None
            self._disarm_reason = str(reason or "manual")
            # Turning the switch to SAFE also pauses a queue drain (the
            # remaining entries stay queued for the next armed run).
            self._queue_active = False
            return {"ok": True, "armed": False, "reason": self._disarm_reason}

    def snapshot(self, now=None):
        now = self._clock() if now is None else now
        with self._lock:
            self._refresh_armed(now)
            physical = self._physical()
            backend = self.backend()
            running = self._running_meta is not None
            remaining = max(0.0, (self._armed_until or 0.0) - now) if self._armed else 0.0
            payloads = [{k: v for k, v in record.items() if k != "path"} for record in self._payloads]
            current = dict(self._running_meta) if self._running_meta else None
            queue = [dict(item) for item in self._queue]
            category_counts = {}
            for record in self._payloads:
                name = record.get("category") or ""
                category_counts[name] = category_counts.get(name, 0) + 1
            categories = [
                {"name": name, "count": count}
                for name, count in sorted(category_counts.items(), key=lambda pair: (pair[0] == "", pair[0]))
            ]
            return {
                "enabled": self.enabled,
                "armed": self._armed,
                "armed_at": self._armed_at if self._armed else None,
                "armed_until": self._armed_until if self._armed else None,
                "arm_timeout": self.arm_timeout,
                "arm_remaining": round(remaining, 1),
                "disarm_reason": self._disarm_reason,
                "physical": physical,
                "can_run": bool(self._armed and not running and self.enabled and physical["on"]),
                "backend": backend,
                "device": self.device,
                "device_present": self.device_present(),
                "simulate": self.simulate,
                "running": running,
                "current": current,
                "last_result": dict(self._last_result) if self._last_result else None,
                "history": [dict(item) for item in self._history],
                "payloads": payloads,
                "categories": categories,
                "total_payloads": len(payloads),
                "queue": queue,
                "queue_len": len(queue),
                "queue_active": bool(self._queue_active),
                "max_queue": self.max_queue,
                "payloads_dir": self.payloads_dir,
                "updated": now,
            }

    @property
    def state(self):
        return self.snapshot()

    # -- payload queue -------------------------------------------------------

    def _find_record(self, payload_id):
        pid = slugify(payload_id)
        return next((p for p in self._payloads if p["id"] == payload_id or p["id"] == pid), None)

    def enqueue(self, payload_id, now=None):
        """Append one payload to the run queue (validated, capped at max_queue)."""
        with self._lock:
            if not self.enabled:
                return {"ok": False, "code": "disabled", "error": "badusb plugin is disabled"}
            self._reload_payloads(force=False)
            record = self._find_record(payload_id)
            if record is None:
                return {"ok": False, "code": "unknown_payload", "error": "unknown payload: %s" % payload_id}
            compiled = self._compiled.get(record["id"]) or {}
            errors = compiled.get("errors") or []
            if errors:
                return {"ok": False, "code": "invalid_payload", "error": "line %d: %s" % (errors[0]["line"], errors[0]["message"])}
            if not (compiled.get("steps") or []):
                return {"ok": False, "code": "invalid_payload", "error": "payload has nothing to type"}
            if len(self._queue) >= self.max_queue:
                return {"ok": False, "code": "queue_full", "error": "queue is full (%d payloads)" % self.max_queue}
            entry = {"id": record["id"], "name": record["name"]}
            self._queue.append(entry)
            return {
                "ok": True,
                "queued": dict(entry),
                "queue": [dict(item) for item in self._queue],
                "queue_len": len(self._queue),
            }

    def dequeue(self, payload_id=None, index=None):
        """Remove one entry from the run queue (by id or by position)."""
        with self._lock:
            if not self._queue:
                return {"ok": False, "code": "not_queued", "error": "queue is empty"}
            removed = None
            if index is not None:
                try:
                    pos = int(index)
                except (TypeError, ValueError):
                    return {"ok": False, "code": "invalid", "error": "index must be a number"}
                if pos < 0 or pos >= len(self._queue):
                    return {"ok": False, "code": "not_queued", "error": "no queue entry at index %s" % index}
                removed = self._queue.pop(pos)
            else:
                pid = slugify(payload_id)
                for pos, item in enumerate(self._queue):
                    if item["id"] == payload_id or item["id"] == pid:
                        removed = self._queue.pop(pos)
                        break
                if removed is None:
                    return {"ok": False, "code": "not_queued", "error": "not in the queue: %s" % payload_id}
            return {
                "ok": True,
                "removed": dict(removed),
                "queue": [dict(item) for item in self._queue],
                "queue_len": len(self._queue),
            }

    def clear_queue(self):
        """Empty the run queue (an in-flight payload keeps running; draining stops)."""
        with self._lock:
            cleared = len(self._queue)
            self._queue = []
            self._queue_active = False
            return {"ok": True, "cleared": cleared, "queue": [], "queue_len": 0}

    # -- run / stop -----------------------------------------------------------

    def _launch_locked(self, record, now, consume_arm=True):
        """Validate *record*, open the device and create its background thread.

        Caller holds the lock.  The reply carries a "thread" entry (not
        JSON-safe — callers pop it and call .start()) when the run launched.
        The arm is only consumed once every check has passed.
        """
        compiled = self._compiled.get(record["id"]) or {}
        errors = compiled.get("errors") or []
        if errors:
            return {"ok": False, "code": "invalid_payload", "error": "line %d: %s" % (errors[0]["line"], errors[0]["message"])}
        steps = list(compiled.get("steps") or [])
        if not steps:
            return {"ok": False, "code": "empty_payload", "error": "payload has nothing to type"}
        if consume_arm and not self._armed:
            hint = "safety switch is off — arm it before running"
            if self._disarm_reason and self._disarm_reason != "manual":
                hint = "safety switch is off (%s) — arm it before running" % self._disarm_reason
            return {"ok": False, "code": "not_armed", "error": hint}
        physical = self._physical()
        if not physical["on"]:
            where = " (GPIO %d)" % physical["pin"] if physical["configured"] else ""
            return {"ok": False, "code": "safety_switch_open", "error": "physical safety switch is off" + where}
        backend = self.backend()
        device = None
        if backend == "hid":
            try:
                device = open(self.device, "wb", buffering=0)
            except OSError as exc:
                return {"ok": False, "code": "device_error", "error": "cannot open HID device %s: %s" % (self.device, exc)}
        if consume_arm:
            # One arm = one run: switch SAFE before the first keystroke leaves.
            self._armed = False
            self._armed_at = None
            self._armed_until = None
            self._disarm_reason = "queue" if self._queue_active else "run"
        stop_event = threading.Event()
        total = sum(1 for step in steps if step.get("kind") == "tap")
        meta = {
            "id": record["id"],
            "name": record["name"],
            "started_at": now,
            "total": total,
            "sent": 0,
            "backend": backend,
            "source": record["source"],
            "queued": bool(self._queue_active),
        }
        self._running_meta = meta
        self._stop_event = stop_event
        self._sim_frames = []
        thread = threading.Thread(
            target=self._worker,
            args=(record, steps, device, stop_event, meta),
            name="badusb-run",
            daemon=True,
        )
        self._thread = thread
        return {
            "ok": True,
            "started": True,
            "id": record["id"],
            "name": record["name"],
            "steps": len(steps),
            "keys": total,
            "backend": backend,
            "queued": bool(meta["queued"]),
            "thread": thread,
        }

    def run(self, payload_id, now=None):
        now = self._clock() if now is None else now
        thread = None
        with self._lock:
            self._refresh_armed(now)
            if not self.enabled:
                return {"ok": False, "code": "disabled", "error": "badusb plugin is disabled"}
            if self._running_meta is not None:
                return {"ok": False, "code": "busy", "error": "a payload is already running"}
            self._reload_payloads(force=False)
            record = self._find_record(payload_id)
            if record is None:
                return {"ok": False, "code": "unknown_payload", "error": "unknown payload: %s" % payload_id}
            result = self._launch_locked(record, now, consume_arm=True)
            thread = result.pop("thread", None)
        if thread is not None:
            thread.start()
        return result

    def run_queue(self, now=None):
        """Spend one arm on the whole queue: run its payloads back to back.

        Stale entries (deleted or no-longer-valid payloads) are dropped first.
        A payload that fails or is stopped, or a disarm, pauses the queue with
        the remaining entries still queued for the next armed run.
        """
        now = self._clock() if now is None else now
        thread = None
        with self._lock:
            self._refresh_armed(now)
            if not self.enabled:
                return {"ok": False, "code": "disabled", "error": "badusb plugin is disabled"}
            if self._running_meta is not None:
                return {"ok": False, "code": "busy", "error": "a payload is already running"}
            self._reload_payloads(force=False)
            kept = []
            for item in self._queue:
                record = self._find_record(item.get("id"))
                if record is None:
                    continue
                compiled = self._compiled.get(record["id"]) or {}
                if compiled.get("errors") or not (compiled.get("steps") or []):
                    continue
                kept.append({"id": record["id"], "name": record["name"]})
            self._queue = kept
            if not self._queue:
                return {"ok": False, "code": "empty_queue", "error": "queue is empty — add a payload first"}
            if not self._armed:
                hint = "safety switch is off — arm it before running"
                if self._disarm_reason and self._disarm_reason != "manual":
                    hint = "safety switch is off (%s) — arm it before running" % self._disarm_reason
                return {"ok": False, "code": "not_armed", "error": hint}
            record = self._find_record(self._queue[0]["id"])
            self._queue_active = True
            result = self._launch_locked(record, now, consume_arm=True)
            if not result.get("ok"):
                self._queue_active = False
                return result
            thread = result.pop("thread", None)
            result["queue_len"] = len(self._queue)
            result["queue"] = [dict(item) for item in self._queue]
        if thread is not None:
            thread.start()
        return result

    def _finish_run(self, result):
        """Record a finished run; return the next queued record when draining."""
        with self._lock:
            meta = self._running_meta or {}
            self._running_meta = None
            self._stop_event = None
            result = dict(result)
            result["queued"] = bool(meta.get("queued"))
            if meta.get("queued") and self._queue and self._queue[0].get("id") == result.get("id"):
                self._queue.pop(0)
            self._last_result = result
            self._history.insert(0, result)
            del self._history[_HISTORY_SIZE:]
            if not meta.get("queued"):
                return None
            if not self._queue_active or not result.get("ok") or not self.enabled:
                self._queue_active = False
                return None
            if not self._queue:
                self._queue_active = False
                self._disarm_reason = "queue"
                return None
            record = self._find_record(self._queue[0].get("id"))
            if record is None:
                self._queue_active = False
                return None
            return record

    def _wait(self, seconds, stop_event):
        if seconds <= 0:
            return stop_event.is_set()
        if self._sleep is time.sleep:
            return stop_event.wait(seconds)
        self._sleep(seconds)
        return stop_event.is_set()

    def _worker(self, record, steps, device, stop_event, meta):
        error = ""
        cancelled = False
        taps = 0
        try:
            last_index = len(steps) - 1
            for index, step in enumerate(steps):
                if stop_event.is_set():
                    cancelled = True
                    break
                if step.get("kind") == "delay":
                    if self._wait(step.get("ms", 0) / 1000.0, stop_event):
                        cancelled = True
                        break
                    continue
                mods = int(step.get("mods", 0))
                key = int(step.get("key", 0))
                if device is not None:
                    device.write(keyframe(mods, key))
                    if self.press_delay:
                        self._sleep(self.press_delay)
                    device.write(keyframe(0, 0))
                else:
                    with self._lock:
                        if len(self._sim_frames) < 64:
                            self._sim_frames.append({"mods": mods, "key": key, "label": step.get("label", "")})
                taps += 1
                with self._lock:
                    meta["sent"] = taps
                if self.interkey_delay and index < last_index:
                    if self._wait(self.interkey_delay, stop_event):
                        cancelled = True
                        break
        except Exception as exc:  # device write error etc. — record, never crash the loop
            error = str(exc)
        finally:
            if device is not None:
                try:
                    device.write(keyframe(0, 0))
                except Exception:
                    pass
                try:
                    device.close()
                except Exception:
                    pass
            finished = self._clock()
            result = {
                "ok": not error and not cancelled,
                "id": record["id"],
                "name": record["name"],
                "started_at": meta["started_at"],
                "finished_at": finished,
                "keys_sent": taps,
                "keys_total": meta["total"],
                "cancelled": cancelled,
                "error": error,
                "backend": meta["backend"],
            }
            with self._lock:
                next_record = self._finish_run(result)
            if next_record is not None:
                launched = self._launch_locked(next_record, self._clock(), consume_arm=False)
                thread = launched.pop("thread", None)
                if thread is not None:
                    thread.start()
                else:
                    with self._lock:
                        self._queue_active = False

    def stop(self):
        with self._lock:
            if self._running_meta is None or self._stop_event is None:
                return {"ok": False, "code": "not_running", "error": "no payload is running"}
            self._stop_event.set()
            # STOP pauses a queue drain: remaining entries stay queued.
            self._queue_active = False
            return {"ok": True, "stopping": True}

    # -- web command dispatcher ---------------------------------------------

    def command(self, action, payload=None, now=None):
        action_name = str(action or "state").strip().lower()
        data = payload if isinstance(payload, dict) else {}
        if action_name == "state":
            return {"ok": True, "state": self.snapshot(now)}
        if action_name == "arm":
            armed = data.get("armed", True)
            if isinstance(armed, str):
                armed = armed.strip().lower() not in ("0", "false", "no", "off", "")
            if armed:
                result = self.arm(timeout=data.get("timeout"), now=now)
            else:
                result = self.disarm("manual", now=now)
            result["state"] = self.snapshot(now)
            return result
        if action_name == "disarm":
            result = self.disarm("manual", now=now)
            result["state"] = self.snapshot(now)
            return result
        if action_name == "run":
            result = self.run(data.get("id"), now=now)
            result["state"] = self.snapshot(now)
            return result
        if action_name == "stop":
            result = self.stop()
            result["state"] = self.snapshot(now)
            return result
        if action_name in ("enqueue", "queue"):
            ids = data.get("ids")
            if ids is None:
                ids = [data.get("id")] if data.get("id") is not None else []
            elif isinstance(ids, str):
                ids = [ids] if ids.strip() else []
            elif not isinstance(ids, (list, tuple)):
                ids = []
            added = []
            for raw_id in ids:
                result = self.enqueue(raw_id, now=now)
                if not result.get("ok"):
                    result["state"] = self.snapshot(now)
                    return result
                added.append(result["queued"])
            if not added:
                return {"ok": False, "code": "invalid", "error": "payload id is required", "state": self.snapshot(now)}
            return {
                "ok": True,
                "added": added,
                "queue": [dict(item) for item in self._queue],
                "state": self.snapshot(now),
            }
        if action_name == "dequeue":
            if data.get("index") is not None:
                result = self.dequeue(index=data.get("index"))
            else:
                result = self.dequeue(data.get("id"))
            result["state"] = self.snapshot(now)
            return result
        if action_name == "clear_queue":
            result = self.clear_queue()
            result["state"] = self.snapshot(now)
            return result
        if action_name == "run_queue":
            result = self.run_queue(now=now)
            result["state"] = self.snapshot(now)
            return result
        if action_name == "save":
            try:
                saved = self.save_payload(
                    data.get("name"),
                    data.get("script"),
                    data.get("description", ""),
                    category=data.get("category", ""),
                    tags=data.get("tags"),
                )
            except ValueError as exc:
                return {"ok": False, "code": "invalid", "error": str(exc)}
            except OSError as exc:
                return {"ok": False, "code": "io_error", "error": "could not save payload: %s" % exc}
            return {"ok": True, "payload": saved, "state": self.snapshot(now)}
        if action_name == "delete":
            result = self.delete_payload(data.get("id"))
            result["state"] = self.snapshot(now)
            return result
        if action_name == "refresh":
            self._reload_payloads(force=True)
            return {"ok": True, "state": self.snapshot(now)}
        return {"ok": False, "code": "unknown_action", "error": "unknown badusb action: %s" % action_name}

    # -- lifecycle ------------------------------------------------------------

    def on_start(self, loki):
        shared = getattr(loki, "shared_state", None) if loki is not None else None
        self._shared_state = shared if isinstance(shared, dict) else None
        try:
            os.makedirs(self.payloads_dir, exist_ok=True)
        except OSError:
            logger.debug("[BadUSB] could not create payloads dir %s", self.payloads_dir)
        self._reload_payloads()
        self._last_reload = self._mono()
        self._started = True
        self._publish(None)
        logger.info("[BadUSB] started (backend=%s payloads=%d)", self.backend(), len(self._payloads))

    def on_tick(self, shared_state):
        if not self.enabled:
            return
        now_mono = self._mono()
        if now_mono - self._last_reload >= self.reload_interval:
            self._last_reload = now_mono
            try:
                # Signature-guarded: unchanged libraries are not re-read or
                # recompiled (a few hundred payloads would peg a Pi Zero).
                self._reload_payloads(force=False)
            except Exception:
                logger.debug("[BadUSB] payload reload failed", exc_info=True)
        self._publish(shared_state)

    def on_stop(self):
        stop_event = self._stop_event
        if stop_event is not None:
            stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)
        self._queue_active = False
        self.disarm("stop")
        self._started = False
        logger.info("[BadUSB] stopped")

    def _publish(self, frame_state):
        snapshot = self.snapshot()
        targets = []
        if isinstance(frame_state, dict):
            targets.append(frame_state)
        if isinstance(self._shared_state, dict):
            targets.append(self._shared_state)
        for holder in targets:
            try:
                holder["badusb"] = snapshot
                holder["badusb_command"] = self.command
                holder["badusb_plugin"] = self
            except Exception:
                logger.debug("[BadUSB] publishing state failed", exc_info=True)


Plugin = BadUsbPlugin
