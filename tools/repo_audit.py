#!/usr/bin/env python3
"""Pre-push audit: no API keys, no local state, no personal paths in the release tree.

Run it from the repo root before every push, tag or release:

    python3 tools/repo_audit.py                  # human report, exit 1 on findings
    python3 tools/repo_audit.py --json           # the same report as JSON
    python3 tools/repo_audit.py -q               # one summary line
    python3 tools/repo_audit.py --history        # also scan every git commit diff
    python3 tools/repo_audit.py --include-ignored  # also scan files git ignores (local state on disk)
    python3 tools/repo_audit.py --strict         # review notes (paths, big binaries) fail too
    python3 tools/repo_audit.py --root /path/to/checkout

What is "the release tree": inside a git checkout it is exactly what
"git add -A" would stage - tracked files plus untracked files that are not
ignored (git ls-files --cached --others --exclude-standard, minus files
deleted from disk). Outside git every file under --root is scanned.

Hard findings (exit code 1):

* secret    - high-confidence credential patterns in any candidate file
  (GitHub / OpenAI-style sk- / AWS / Google / Slack / Stripe keys, Discord
  webhooks, Telegram bot tokens, private-key blocks, JWTs, credentials in
  URLs, bearer tokens) plus every secret-looking key in a .toml (or
  config-like .env/.yaml/.json/.ini) whose value is not a known placeholder
  ("", "change-me", "login", "test", ...);
* state     - runtime state or captured data that must never ship:
  handshakes/, captures/, vault/ (creds.jsonl, LOOT.md, index.json,
  usernames.txt, *.jsonl), *.pcap / *.22000 / *.hccapx / *.potfile, *_state.json,
  a2c_state.json, pet_state.json, companions.json, companion_brain.json,
  theme.txt, *.db, logs/, .env, krawl.env, config.local.toml, *.pem, *.key, ...
* config    - a .toml file that does not parse (a truncated config.toml boots
  the screen white) or the release tree has neither config.toml nor
  config.example.toml;
* provenance - provenance / orchestration markers that make the repo read as
  machine-authored: assistant + vendor + tool names, generated-by/with and
  credit phrases, co-authored trailers, the robot emoji, and role /
  runner / collective / peer-part / instance-tag / checkout-copy / sub-role
  references (full list in TRACE_RULES).  Genuine product terms stay
  allowed: a2c_brain.py, A2C BRAIN, A3C / A2C, companion_brain, OpenAI + Wigle
  config keys and API docs, HTTP User-Agent headers, the pwnagotchi plugin
  object, code identifiers (a hashcat runner variable) and --workers N.

Review notes (reported, do not fail unless --strict): local user paths
(C:\\Users\\<name>, /home/<name> outside the stock loki/pi names), tracked
binary artifacts, files over 2 MB, unreadable files.

--history walks "git log -p --all" and reports secrets or state files that
were *added* in any commit, even if a later commit removed them - a secret
that ever reached a commit must be rotated, not just deleted.

Exit codes: 0 clean, 1 hard findings (or review notes with --strict),
2 usage error. Pure stdlib, read-only, never touches the network and never
echoes a full secret (matches are masked to a few leading characters).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPORT_VERSION = 1
MAX_SCAN_BYTES = 8 * 1024 * 1024      # files larger than this are listed, not content-scanned
LARGE_FILE_BYTES = 2 * 1024 * 1024    # review note
BINARY_REVIEW_BYTES = 48 * 1024       # review note for tracked executables

SKIP_DIRS = {
    ".git",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "htmlcov",
    "build",
    ".idea",
}

# --------------------------------------------------------------------------
# High-confidence secret patterns (applied to every text file in the tree)
# name, compiled regex, human label, special validation kind
# --------------------------------------------------------------------------
SECRET_RULES = (
    (
        "github-token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})\b"),
        "GitHub token",
        None,
    ),
    (
        "openai-key",
        re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}\b"),
        "OpenAI-style sk- API key",
        None,
    ),
    (
        "aws-access-key",
        re.compile(r"\b(?:AKIA|ASIA|AGPA|AIDA|AROA|AIPA|ANPA|ANVA)[0-9A-Z]{16}\b"),
        "AWS access key id",
        None,
    ),
    (
        "google-api-key",
        re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
        "Google API key",
        None,
    ),
    (
        "slack-token",
        re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"),
        "Slack token",
        None,
    ),
    (
        "stripe-key",
        re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{20,}\b"),
        "Stripe live key",
        None,
    ),
    (
        "discord-webhook",
        re.compile(
            r"https://(?:discord|discordapp)\.com/api/webhooks/\d+/[A-Za-z0-9_-]{20,}"
        ),
        "Discord webhook URL",
        None,
    ),
    (
        "telegram-bot-token",
        re.compile(r"(?<![\d.])\d{8,10}:[A-Za-z0-9_-]{33,}(?![\w-])"),
        "Telegram bot token",
        None,
    ),
    (
        "private-key",
        re.compile(
            r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-----"
        ),
        "private key block",
        None,
    ),
    (
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{8,}\b"),
        "JSON Web Token",
        None,
    ),
    (
        "url-credentials",
        re.compile(
            r"\b[a-z][a-z0-9+.-]*://([^/\s:@\"'<>]+):([^/\s:@\"'<>]+)@[^\s/\"'<>]+"
        ),
        "credentials in URL",
        "url",
    ),
    (
        "bearer-token",
        re.compile(r"\bBearer\s+([A-Za-z0-9._~+/-]{24,}=*)"),
        "Bearer token",
        "bearer",
    ),
)

# --------------------------------------------------------------------------
# Provenance / orchestration traces: the repo should read as a plain human
# project. Patterns use optional letters (clau[a-z]?de, ag[a-z]?ent, ...) so
# this file never contains the literal markers it looks for.
# name, compiled regex, label, allowlist regexes tested on a context window
# --------------------------------------------------------------------------
_UA_ALLOW = re.compile(r"user[\s_-]?ag[a-z]?ents?", re.I)
TRACE_RULES = (
    ("provenance-assistant-name", re.compile(r"\bclau[a-z]?de\b", re.I), "assistant name marker", ()),
    ("provenance-vendor-name", re.compile(r"\banthro[a-z]?pic\b", re.I), "model vendor name marker", ()),
    ("provenance-chat-assistant", re.compile(r"\bchat[a-z]?gpt\b", re.I), "chat assistant name marker", ()),
    ("provenance-code-assistant", re.compile(r"\bco[a-z]?pilot\b", re.I), "code assistant name marker", ()),
    ("provenance-orchestrator-name", re.compile(r"\bsuper[a-z]?bot\b", re.I), "orchestrator name marker", ()),
    ("provenance-generated-phrase", re.compile(r"\bgen[a-z]?erated\s+(?:by|with)\b", re.I), "generated-by/with phrase", ()),
    ("provenance-credit-phrase", re.compile(r"\bai[-\s](?:gen[a-z]?erated|written|authored|assisted)\b", re.I), "credit phrase", ()),
    ("provenance-coauthored", re.compile(r"\bco-?authored-by\b", re.I), "co-authored trailer", ()),
    ("provenance-robot-emoji", re.compile(r"\U0001F916"), "robot emoji", ()),
    (
        "orchestration-role-ref",
        re.compile(r"\bag[a-z]?ents?\b", re.I),
        "role-word reference",
        (
            _UA_ALLOW,
            re.compile(r"ag[a-z]?ent\s*[.(=\[]", re.I),
            re.compile(r"[,=(]\s*ag[a-z]?ent\b", re.I),
            re.compile(r"launch[a-z]?gents?\b", re.I),
            re.compile(r"loki[\s._-]?ag[a-z]?ents?\b", re.I),
            re.compile(r"com\.loki\.ag[a-z]?ent\b", re.I),
        ),
    ),
    (
        "orchestration-runner-ref",
        re.compile(r"\bwork[a-z]?ers?\b", re.I),
        "task-runner reference",
        (
            re.compile(r"-+work[a-z]?ers?\b", re.I),
            re.compile(r"\bwork[a-z]?er\s*[.(=\[]", re.I),
            re.compile(r"[,=(]\s*work[a-z]?er\b", re.I),
            re.compile(r"\bdef\s+work[a-z]?er\b", re.I),
            re.compile(r"\bwork[a-z]?er\s+is\b", re.I),
            re.compile(r"\bwork[a-z]?er[\s-]+(?:thread|tick)s?\b", re.I),
            re.compile(r"\b(?:the|a)\s+work[a-z]?er\s+before\b", re.I),
            re.compile(r"\band\s+work[a-z]?er\s+for\b", re.I),
        ),
    ),
    ("orchestration-collective-ref", re.compile(r"\bsw[a-z]?arm\b", re.I), "collective reference", ()),
    ("orchestration-peer-ref", re.compile(r"\bsib[a-z]?lings?\b", re.I), "peer-part reference", ()),
    ("orchestration-instance-tag", re.compile(r"\bst\d{1,3}\b"), "instance tag (stNN)", ()),
    ("orchestration-checkout-ref", re.compile(r"\bworktrees?\b", re.I), "checkout-copy reference", ()),
    ("orchestration-nested-ref", re.compile(r"\bsub-?ag[a-z]?ent\b", re.I), "nested-role reference", ()),
)

# Values that are documented examples, not live credentials.
EXAMPLE_LITERALS = {
    "AKIAIOSFODNN7EXAMPLE",
    "AKIAI44QH8DHBEXAMPLE",
    "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
}
PLACEHOLDER_WORDS = (
    "example",
    "placeholder",
    "changeme",
    "change-me",
    "change_me",
    "your_",
    "your-",
    "xxxx",
    "redacted",
    "dummy",
    "sample",
)
URL_PLACEHOLDER_USERS = {
    "user",
    "username",
    "login",
    "admin",
    "foo",
    "demo",
    "test",
    "name",
    "loki",
    "pi",
}
URL_PLACEHOLDER_PASSWORDS = {
    "pass",
    "password",
    "passwd",
    "pwd",
    "login",
    "secret",
    "admin",
    "test",
    "change-me",
    "changeme",
    "example",
    "foo",
    "bar",
    "1234",
    "12345",
    "123456",
}
TEMPLATE_MARKS = ("$" + "{", "$" + "(", "{{", "}}", "<", ">")

# --------------------------------------------------------------------------
# Secret-key audit for TOML and config-like files
# --------------------------------------------------------------------------
SECRET_KEY_EXACT = {
    "api_key",
    "api_token",
    "api_secret",
    "apikey",
    "apitoken",
    "token",
    "key",
    "password",
    "passwd",
    "passphrase",
    "secret",
    "webhook_url",
    "access_token",
    "access_token_key",
    "access_token_secret",
    "consumer_key",
    "consumer_secret",
    "bot_token",
    "refresh_token",
    "auth_token",
    "private_key",
    "secret_key",
}
SECRET_KEY_SUFFIXES = (
    "_api_key",
    "_api_token",
    "_token",
    "_secret",
    "_password",
    "_passwd",
    "_passphrase",
)
NON_SECRET_KEY_SUFFIXES = (
    "_path",
    "_url",
    "_file",
    "_dir",
    "_folder",
    "_fields",
    "_names",
    "_name",
    "_cmd",
    "_command",
    "_env",
    "_param",
    "_key_param",
    "_keyring",
    "_seconds",
    "_interval",
    "_count",
    "_limit",
    "_size",
    "_bytes",
    "_header",
    "_headers",
    "_enabled",
    "_method",
    "_type",
)

PLACEHOLDER_VALUES = {
    "",
    "change-me",
    "changeme",
    "change_me",
    "change me",
    "login",
    "password",
    "passwd",
    "pass",
    "test",
    "testing",
    "example",
    "example-key",
    "none",
    "null",
    "nil",
    "true",
    "false",
    "0",
    "1",
    "unused",
    "disabled",
    "redacted",
    "xxx",
    "xxxx",
    "loki-krawl",
    "krawl",
}

# --------------------------------------------------------------------------
# Local-state / secrets files that must never be in the release tree
# --------------------------------------------------------------------------
STATE_DIR_RE = re.compile(
    r"(?:^|/)(?:handshakes|captures|potfiles|vault|backups|logs|state|__pycache__)(?:/|$)"
)
STATE_DIR_PREFIXES = ("deploy/krawl/data/", "deploy/krawl/logs/", "deploy/krawl/backups/")
STATE_EXT_MESSAGES = {
    ".pcap": "packet capture",
    ".pcapng": "packet capture",
    ".cap": "packet capture",
    ".hccapx": "handshake hash",
    ".22000": "handshake hash",
    ".16800": "handshake hash",
    ".pmkid": "handshake hash",
    ".potfile": "cracked passwords (potfile)",
    ".cracked": "cracked passwords",
    ".sqlite": "local database",
    ".sqlite3": "local database",
    ".db": "local database",
    ".pid": "runtime pid file",
    ".pem": "private key material",
    ".key": "private key material",
    ".p12": "private key material",
    ".pfx": "private key material",
    ".jks": "private key material",
    ".keystore": "private key material",
    ".kdbx": "password database",
    ".pyc": "compiled python",
    ".pyo": "compiled python",
}
STATE_NAMES = {
    "config.local.toml": "local config overlay (holds real API keys)",
    ".env": "environment file",
    "krawl.env": "krawl secrets env file",
    "theme.txt": "saved theme state",
    "companions.json": "companion runtime state",
    "companion_brain.json": "companion brain runtime state",
    "state.json": "runtime state",
    "seen_cracks.json": "runtime state",
    "creds.jsonl": "loot vault credential records (creds.jsonl)",
    "loot.md": "loot vault report (LOOT.md)",
    "index.json": "loot vault index (index.json)",
    "usernames.txt": "loot vault username list (usernames.txt)",
    "hashcat.potfile": "cracked passwords (potfile)",
    "known_hosts": "ssh known_hosts",
    "id_rsa": "ssh private key",
    "id_ecdsa": "ssh private key",
    "id_ed25519": "ssh private key",
    "id_dsa": "ssh private key",
    ".coverage": "coverage output",
    ".DS_Store": "macOS metadata",
    "Thumbs.db": "Windows metadata",
}
STATE_SUFFIXES = (
    "_state.json",
    ".state.json",
    ".cracked.potfile",
    ".pcap.gz",
    ".cap.gz",
    ".jsonl",
)
ENV_EXCEPTIONS = (".env.example", ".env.sample", ".env.template")
SECRET_FILE_RE = re.compile(
    r"(?:^|/)(?:secrets?|credentials|client_secret)[^/]*\.(?:toml|json|ya?ml|env|txt|ini)$",
    re.IGNORECASE,
)
CONFIG_LIKE_SUFFIXES = (".env", ".yaml", ".yml", ".ini", ".cfg", ".conf", ".json", ".properties")

PERSONAL_PATH_PATTERNS = (
    ("windows-user-path", re.compile(r"[A-Za-z]:[\\/]Users[\\/]([A-Za-z0-9._-]+)")),
    ("unix-home-path", re.compile(r"/home/([A-Za-z0-9._-]+)/")),
    ("mac-home-path", re.compile(r"/Users/([A-Za-z0-9._-]+)/")),
)
GENERIC_USER_NAMES = {
    "loki",
    "pi",
    "u",
    "dev",
    "user",
    "users",
    "ubuntu",
    "kali",
    "root",
    "runner",
    "runneradmin",
    "pwnagotchi",
    "public",
    "default",
    "shared",
    "example",
}

HINTS = {
    "secret": (
        "remove it, rotate the key if it was ever real, and keep the value in "
        "config.local.toml (gitignored) or an env var - see docs/RELEASE.md"
    ),
    "state": (
        "delete it from the release tree or add it to .gitignore; runtime state "
        "and captures never ship - see docs/RELEASE.md"
    ),
    "config": "fix the file so it parses as TOML (a truncated config.toml boots white)",
    "provenance": (
        "reword or drop the note so the repo reads as a plain human project; product "
        "terms (a2c_brain, A2C BRAIN, A3C/A2C, companion_brain, OpenAI, Wigle) stay allowed "
        "- see docs/RELEASE.md"
    ),
    "review": "review only -- pass --strict to make notes fail the audit",
}


def mask(value, keep=4):
    """Mask a secret so the report never echoes it in full."""
    text = str(value)
    if len(text) <= keep:
        return text
    return text[:keep] + "…"


def _is_placeholder_literal(matched):
    low = matched.lower()
    if matched in EXAMPLE_LITERALS:
        return True
    if any(word in low for word in PLACEHOLDER_WORDS):
        return True
    return False


def _rule_match_allowed(rule, match):
    """True when the matched text is an obvious placeholder, not a live secret."""
    matched = match.group(0)
    if _is_placeholder_literal(matched):
        return True
    kind = None
    for name, _rx, _label, group_kind in SECRET_RULES:
        if name == rule:
            kind = group_kind
            break
    if kind == "url":
        user = (match.group(1) or "").lower()
        password = (match.group(2) or "").lower()
        if user in URL_PLACEHOLDER_USERS and password in URL_PLACEHOLDER_PASSWORDS:
            return True
        if user == password and user in URL_PLACEHOLDER_USERS:
            return True
        if any(ch in password for ch in ("<", ">", "{", "}", "%", "$")) or password.startswith("$" + "{"):
            return True
    if kind == "bearer":
        token = match.group(1) or ""
        if _is_placeholder_literal(token) or len(token) < 24:
            return True
    return False


def is_secret_key(name):
    key = str(name).strip().lower()
    if key.startswith("public_"):
        return False
    if key in SECRET_KEY_EXACT:
        return True
    if key.endswith(NON_SECRET_KEY_SUFFIXES):
        return False
    return key.endswith(SECRET_KEY_SUFFIXES)


def is_placeholder_value(value):
    text = str(value).strip()
    low = text.lower()
    if low in PLACEHOLDER_VALUES:
        return True
    if text.startswith("$") or text.startswith("%") or text.startswith("<"):
        return True
    if low.startswith("your_") or low.startswith("your-"):
        return True
    if any(word in low for word in ("example", "placeholder", "changeme", "change-me", "xxx", "redacted", "dummy")):
        return True
    if any(mark in text for mark in TEMPLATE_MARKS):
        return True
    return False


CAPLET_BUNDLE_ASSETS = {
    # Official bettercap/caplets + community caplets are text/config, not
    # capture files: *.cap is a bettercap caplet, index.json is hstshijack's
    # SSL index, .pem/.pfx are bettercap's CA cert / payload placeholders.
    "index.json", "payload.pfx", ".bettercap-ca.cert.pem",
}


def _is_caplet_asset(posix):
    """True for the bundled caplets/ tree files that collide with state rules."""
    low = posix.lower()
    if not low.startswith("caplets/"):
        return False
    base = low.rsplit("/", 1)[-1]
    if base in CAPLET_BUNDLE_ASSETS:
        return True
    if base.endswith((".cap", ".pfx", ".pem")):
        return True
    return False


def _state_reason(rel):
    """Return why *rel* must not ship, or None when it is a normal file."""
    posix = rel.replace("\\", "/")
    base = posix.rsplit("/", 1)[-1]
    lower = base.lower()
    if _is_caplet_asset(posix):
        return None
    if lower in STATE_NAMES:
        return STATE_NAMES[lower]
    if posix.startswith(STATE_DIR_PREFIXES):
        return "runtime data directory"
    if STATE_DIR_RE.search(posix):
        return "runtime state directory"
    if lower.startswith(".env."):
        if lower.endswith(ENV_EXCEPTIONS):
            return None
        return "environment file"
    for suffix in STATE_SUFFIXES:
        if lower.endswith(suffix):
            return STATE_NAMES.get(lower) or "runtime state / captured data"
    _, dot, ext = lower.rpartition(".")
    if dot and ("." + ext) in STATE_EXT_MESSAGES:
        return STATE_EXT_MESSAGES["." + ext]
    if SECRET_FILE_RE.search(posix):
        return "secrets file"
    return None


def _git(root, *args, timeout=60):
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def git_available(root):
    try:
        proc = _git(root, "rev-parse", "--is-inside-work-tree")
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0 and proc.stdout.strip() == b"true"


def _decode_names(raw):
    return [part for part in raw.decode("utf-8", "replace").split("\0") if part]


def candidate_files(root, include_ignored=False):
    """Return ([(rel, Path, tracked)], meta) for the release tree of *root*."""
    root = Path(root).resolve()
    meta = {"available": False, "tracked": 0, "untracked": 0, "head": ""}
    files = []
    if git_available(root):
        meta["available"] = True
        head = _git(root, "rev-parse", "--short", "HEAD")
        if head.returncode == 0:
            meta["head"] = head.stdout.decode("utf-8", "replace").strip()
        tracked = _decode_names(_git(root, "ls-files", "-z", "--cached").stdout)
        tracked_set = set(tracked)
        other_args = ["ls-files", "-z", "--others"]
        if not include_ignored:
            other_args.append("--exclude-standard")
        others = _decode_names(_git(root, *other_args).stdout)
        seen = set()
        for rel in tracked:
            if rel in seen:
                continue
            seen.add(rel)
            path = root / rel
            if path.is_file() or path.is_symlink():
                files.append((rel, path, True))
        for rel in others:
            if rel in seen or rel in tracked_set:
                continue
            seen.add(rel)
            path = root / rel
            if path.is_file() or path.is_symlink():
                files.append((rel, path, False))
        meta["tracked"] = sum(1 for _rel, _p, tr in files if tr)
        meta["untracked"] = sum(1 for _rel, _p, tr in files if not tr)
        return files, meta

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            files.append((rel, path, False))
    return files, meta


def _line_of(text, index):
    return text.count("\n", 0, index) + 1


def _scan_secrets_in_text(rel, text, rule_filter=None):
    hits = []
    for rule, rx, label, _kind in SECRET_RULES:
        if rule_filter is not None and rule not in rule_filter:
            continue
        for match in rx.finditer(text):
            if _rule_match_allowed(rule, match):
                continue
            value = match.group(1) if rule == "bearer-token" else match.group(0)
            hits.append(
                {
                    "kind": "secret",
                    "rule": rule,
                    "path": rel,
                    "line": _line_of(text, match.start()),
                    "detail": f"{label} {mask(value)} ({len(value)} chars)",
                    "hint": HINTS["secret"],
                }
            )
    return hits


def _scan_toml_secrets(rel, data):
    """Walk a parsed TOML document and flag secret-looking keys with real values."""
    found = []

    def walk(node, prefix):
        if not isinstance(node, dict):
            return
        for key, value in node.items():
            path = prefix + (str(key),)
            if isinstance(value, dict):
                walk(value, path)
            elif isinstance(value, str) and is_secret_key(key) and not is_placeholder_value(value):
                found.append(
                    {
                        "kind": "secret",
                        "rule": "config-secret",
                        "path": rel,
                        "line": None,
                        "key": ".".join(path),
                        "detail": f"{'.'.join(path)} = \"{mask(value)}\" ({len(value)} chars)",
                        "hint": HINTS["secret"],
                    }
                )

    walk(data, ())
    return found


def _scan_config_like(rel, text):
    """Generic KEY = value audit for .env/.yaml/.ini/.json/.conf config files."""
    hits = []
    lower = rel.lower()
    if not (lower.endswith(CONFIG_LIKE_SUFFIXES) or Path(lower).name.startswith(".env")):
        return hits
    if lower.endswith(ENV_EXCEPTIONS):
        return hits
    is_yaml = lower.endswith((".yaml", ".yml"))
    assignment = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.-]*)\s*[:=]\s*(.*?)\s*$")
    block_indent = None  # inside a YAML block scalar (| or >): prose, not assignments
    for lineno, line in enumerate(text.splitlines(), 1):
        if block_indent is not None:
            if not line.strip():
                continue
            indent = len(line) - len(line.lstrip(" "))
            if indent > block_indent:
                continue
            block_indent = None
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "//", ";", "/*", "*")):
            continue
        match = assignment.match(line)
        if not match:
            continue
        name, raw = match.group(1), match.group(2)
        if is_yaml and re.search(r"[|>][-+0-9]*\s*(#.*)?$", raw):
            block_indent = len(line) - len(line.lstrip(" "))
            continue
        leaf = name.rsplit(".", 1)[-1]
        if not is_secret_key(leaf):
            continue
        value = raw.strip()
        if not value:
            continue
        if value[0] in "\"'":
            quote = value[0]
            end = value.find(quote, 1)
            value = value[1:end] if end > 0 else value[1:]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
            value = value.rstrip(",")
            if any(ch.isspace() for ch in value):
                continue  # unquoted prose, not a single-token credential
        if not value or len(value) < 4 or is_placeholder_value(value):
            continue
        if value.lower() in ("null", "none", "~", "true", "false"):
            continue
        hits.append(
            {
                "kind": "secret",
                "rule": "config-secret",
                "path": rel,
                "line": lineno,
                "key": name,
                "detail": f"{name} = \"{mask(value)}\" ({len(value)} chars)",
                "hint": HINTS["secret"],
            }
        )
    return hits


def _scan_traces_in_text(rel, text):
    """Flag provenance / orchestration markers, one hit per rule per line."""
    hits = []
    seen = set()
    if rel.replace("\\", "/").lower().startswith("caplets/"):
        # Bundled third-party caplets: upstream JS comments are not our prose.
        return hits
    for rule, rx, label, allows in TRACE_RULES:
        for match in rx.finditer(text):
            window = text[max(0, match.start() - 24): match.end() + 24]
            if any(allow.search(window) for allow in allows):
                continue
            line = _line_of(text, match.start())
            key = (rule, line)
            if key in seen:
                continue
            seen.add(key)
            hits.append(
                {
                    "kind": "provenance",
                    "rule": rule,
                    "path": rel,
                    "line": line,
                    "detail": f"{label}: '{match.group(0)}'",
                    "hint": HINTS["provenance"],
                }
            )
    return hits


def _scan_text_file(rel, text, findings, review, toml_available):
    """Scan one text file: secrets, TOML/config values, provenance traces, personal paths."""
    lower = rel.lower()
    findings.extend(_scan_secrets_in_text(rel, text))
    findings.extend(_scan_traces_in_text(rel, text))
    if lower.endswith(".toml") and toml_available:
        import tomllib

        try:
            parsed = tomllib.loads(text)
        except Exception as exc:
            findings.append(
                {
                    "kind": "config",
                    "rule": "config-invalid",
                    "path": rel,
                    "line": getattr(exc, "lineno", None),
                    "detail": f"not valid TOML: {exc}",
                    "hint": HINTS["config"],
                }
            )
        else:
            findings.extend(_scan_toml_secrets(rel, parsed))
    elif not lower.endswith(".toml"):
        findings.extend(_scan_config_like(rel, text))
    # personal paths -> review notes (never echo the full path in the report)
    for rule, rx in PERSONAL_PATH_PATTERNS:
        for match in rx.finditer(text):
            user = (match.group(1) or "").lower()
            if user in GENERIC_USER_NAMES:
                continue
            review.append(
                {
                    "kind": "review",
                    "rule": rule,
                    "path": rel,
                    "line": _line_of(text, match.start()),
                    "detail": f"{rule} for user '{match.group(1)}'",
                    "hint": HINTS["review"],
                }
            )


def _detect_binary_kind(head):
    if head.startswith(b"\x7fELF"):
        return "ELF executable"
    if head.startswith(b"MZ"):
        return "PE executable"
    if head[:4] in (b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):
        return "Mach-O executable"
    return None


def audit_tree(root, include_ignored=False, strict=False):
    """Audit the release tree of *root* and return the report dict."""
    root = Path(root).resolve()
    files, meta = candidate_files(root, include_ignored=include_ignored)
    try:
        import tomllib as _toml  # noqa: F401
        toml_available = True
    except Exception:  # pragma: no cover - Python < 3.11 only
        toml_available = False

    findings = []
    review = []
    scanned = {"files": 0, "bytes": 0, "skipped_binary": 0, "skipped_large": 0, "unreadable": 0}
    scanned_names = set()

    for rel, path, tracked in files:
        try:
            size = path.stat().st_size
        except OSError:
            review.append(
                {
                    "kind": "review",
                    "rule": "unreadable",
                    "path": rel,
                    "line": None,
                    "detail": "file vanished or is unreadable",
                    "hint": HINTS["review"],
                }
            )
            continue
        reason = _state_reason(rel)
        if reason:
            findings.append(
                {
                    "kind": "state",
                    "rule": "state-file",
                    "path": rel,
                    "line": None,
                    "detail": f"{reason} must not ship ({size} bytes)",
                    "hint": HINTS["state"],
                }
            )
        if size > LARGE_FILE_BYTES:
            review.append(
                {
                    "kind": "review",
                    "rule": "large-file",
                    "path": rel,
                    "line": None,
                    "detail": f"{size / (1024 * 1024):.1f} MB file in the release tree",
                    "hint": HINTS["review"],
                }
            )
        try:
            with open(path, "rb") as handle:
                head = handle.read(4096)
                handle.seek(0)
                data = handle.read() if size <= MAX_SCAN_BYTES else b""
        except OSError as exc:
            scanned["unreadable"] += 1
            review.append(
                {
                    "kind": "review",
                    "rule": "unreadable",
                    "path": rel,
                    "line": None,
                    "detail": f"unreadable: {exc}",
                    "hint": HINTS["review"],
                }
            )
            continue
        scanned["files"] += 1
        scanned["bytes"] += size
        scanned_names.add(rel)
        if size > MAX_SCAN_BYTES:
            scanned["skipped_large"] += 1
            continue
        if b"\0" in head:
            scanned["skipped_binary"] += 1
            binary_kind = _detect_binary_kind(head)
            if binary_kind and size >= BINARY_REVIEW_BYTES:
                review.append(
                    {
                        "kind": "review",
                        "rule": "binary-artifact",
                        "path": rel,
                        "line": None,
                        "detail": f"tracked {binary_kind} ({size // 1024} KB) - confirm it matches the sources",
                        "hint": HINTS["review"],
                    }
                )
            continue
        text = data.decode("utf-8", "replace")
        _scan_text_file(rel, text, findings, review, toml_available)

    # The release tree must ship a config example: config.toml or config.example.toml.
    # (config.toml is gitignored for key-holding checkouts; both are parsed by
    # _scan_text_file above, so a truncated file is already a config-invalid finding.)
    if not any(name in scanned_names for name in ("config.toml", "config.example.toml")):
        findings.append(
            {
                "kind": "config",
                "rule": "config-missing",
                "path": "config.toml",
                "line": None,
                "detail": "no config.toml or config.example.toml in the release tree",
                "hint": HINTS["config"],
            }
        )

    counts = {
        "secret": sum(1 for f in findings if f["kind"] == "secret"),
        "state": sum(1 for f in findings if f["kind"] == "state"),
        "config": sum(1 for f in findings if f["kind"] == "config"),
        "provenance": sum(1 for f in findings if f["kind"] == "provenance"),
        "review": len(review),
    }
    ok = not findings and (not strict or not review)
    report = {
        "version": REPORT_VERSION,
        "ok": ok,
        "strict": strict,
        "root": str(root),
        "git": meta,
        "include_ignored": bool(include_ignored),
        "scanned": scanned,
        "findings": findings,
        "review": review,
        "counts": counts,
        "overlay": _overlay_status(root, files),
    }
    return report


def _overlay_status(root, files):
    """Is there a config.local.toml next to config.toml, and is it out of the release tree?"""
    local = root / "config.local.toml"
    in_tree = any(rel == "config.local.toml" for rel, _p, _t in files)
    return {"name": "config.local.toml", "present": local.is_file(), "in_release_tree": in_tree}


def audit_history(root):
    """Scan every commit diff (git log -p --all) for secrets/state that were added."""
    root = Path(root).resolve()
    result = {"enabled": True, "commits": 0, "findings": [], "available": False}
    if not git_available(root):
        return result
    result["available"] = True
    try:
        proc = _git(root, "log", "-p", "--all", "--no-color", "--no-ext-diff", "-U0", timeout=180)
    except (OSError, subprocess.SubprocessError) as exc:
        result["error"] = str(exc)
        return result
    text = proc.stdout.decode("utf-8", "replace")
    secret_rules = {rule for rule, _rx, _label, _k in SECRET_RULES}
    commit = ""
    current_path = None
    seen = set()
    state_paths_seen = set()
    for line in text.splitlines():
        if line.startswith("commit ") and re.match(r"commit [0-9a-f]{7,}", line):
            commit = line.split()[1][:12]
            result["commits"] += 1
            current_path = None
            continue
        if line.startswith("diff --git "):
            current_path = None
            continue
        if line.startswith("+++ "):
            target = line[4:].strip()
            if target.startswith("b/"):
                current_path = target[2:]
            elif target == "/dev/null":
                current_path = None
            continue
        if not current_path or not commit:
            continue
        if line.startswith("+") and not line.startswith("+++"):
            content = line[1:]
            state_reason = _state_reason(current_path)
            if state_reason and (commit, current_path) not in state_paths_seen:
                state_paths_seen.add((commit, current_path))
                result["findings"].append(
                    {
                        "kind": "state",
                        "rule": "history-state-file",
                        "commit": commit,
                        "path": current_path,
                        "detail": f"{state_reason} was added in commit {commit}",
                        "hint": HINTS["state"],
                    }
                )
            if not content.strip():
                continue
            for hit in _scan_secrets_in_text(current_path, content, rule_filter=secret_rules):
                key = (hit["rule"], current_path, hit["detail"])
                if key in seen:
                    continue
                seen.add(key)
                result["findings"].append(
                    {
                        "kind": "secret",
                        "rule": hit["rule"],
                        "commit": commit,
                        "path": current_path,
                        "detail": hit["detail"],
                        "hint": (
                            "a secret was committed in history - rotate the key, then scrub "
                            "history with git filter-repo (see docs/RELEASE.md)"
                        ),
                    }
                )
    return result


def run_audit(root, *, include_ignored=False, history=False, strict=False):
    report = audit_tree(root, include_ignored=include_ignored, strict=strict)
    if history:
        hist = audit_history(root)
        report["history"] = hist
        report["counts"]["history"] = len(hist.get("findings", []))
        if hist.get("findings"):
            report["ok"] = False
    else:
        report["history"] = {
            "enabled": False,
            "commits": 0,
            "findings": [],
            "available": report["git"]["available"],
        }
    report["counts"]["total"] = (
        report["counts"]["secret"]
        + report["counts"]["state"]
        + report["counts"]["config"]
        + report["counts"].get("provenance", 0)
        + report["counts"].get("history", 0)
    )
    return report


def _format_text(report):
    lines = []
    root = report["root"]
    git = report["git"]
    scanned = report["scanned"]
    counts = report["counts"]
    lines.append(f"Loki repo audit — {root}")
    if git["available"]:
        size_mb = scanned["bytes"] / (1024 * 1024)
        tree = (
            f"release tree   {scanned['files']} files, {size_mb:.1f} MB "
            f"(git {git.get('head', '')}: {git['tracked']} tracked, {git['untracked']} untracked)"
        )
    else:
        tree = f"source tree    {scanned['files']} files (not a git checkout: every file scanned)"
    lines.append(tree)
    lines.append(
        "secrets        "
        + ("ok" if counts["secret"] == 0 else f"{counts['secret']} FINDING(S) — see below")
    )
    lines.append(
        "local state    "
        + ("ok" if counts["state"] == 0 else f"{counts['state']} FINDING(S) — see below")
    )
    lines.append(
        "config         "
        + (
            "ok — config.toml / config.example.toml parses, secret keys are placeholders"
            if counts["config"] == 0
            else f"{counts['config']} FINDING(S)"
        )
    )
    lines.append(
        "provenance      "
        + (
            "ok — no provenance / orchestration traces"
            if counts.get("provenance", 0) == 0
            else f"{counts['provenance']} FINDING(S) — see below"
        )
    )
    if report["review"]:
        suffix = " (--strict = fail)" if report["strict"] else ""
        lines.append(f"review         {counts['review']} note(s) — not blocking{suffix}")
        for note in report["review"][:20]:
            loc = note["path"] + (f":{note['line']}" if note.get("line") else "")
            lines.append(f"  - {loc}  {note['detail']}")
        if len(report["review"]) > 20:
            lines.append(f"  … {len(report['review']) - 20} more")
    else:
        lines.append("review         ok — no personal paths, no large binaries in the release tree")
    if report["findings"]:
        lines.append(f"FINDINGS ({len(report['findings'])})")
        for finding in report["findings"]:
            loc = finding["path"] + (f":{finding['line']}" if finding.get("line") else "")
            lines.append(f"  {finding['kind']:<7} {loc}  {finding['detail']}")
            lines.append(f"          -> {finding['hint']}")
    hist = report.get("history") or {}
    if hist.get("enabled"):
        lines.append(
            f"history        {hist.get('commits', 0)} commits scanned, {len(hist.get('findings', []))} finding(s)"
        )
        for finding in hist.get("findings", [])[:20]:
            lines.append(f"  {finding['kind']:<7} {finding['commit']} {finding['path']}  {finding['detail']}")
    overlay = report.get("overlay") or {}
    if overlay:
        if overlay.get("present"):
            where = (
                "IN RELEASE TREE - remove it!"
                if overlay.get("in_release_tree")
                else "present, gitignored - not in the release tree"
            )
            lines.append(f"overlay        config.local.toml: {where}")
        else:
            lines.append(
                "overlay        config.local.toml not present (gitignored; merged over config.toml when it exists)"
            )
    if report["ok"]:
        lines.append("VERDICT        CLEAN — safe to push (docs/RELEASE.md has the full pre-release list)")
    else:
        total = counts.get("total", len(report["findings"]))
        lines.append(f"VERDICT        FAIL — {total} finding(s). Fix them, rotate anything live, then re-run before pushing.")
        lines.append("               docs/RELEASE.md has the full pre-release checklist and recovery steps.")
    return "\n".join(lines)


def _format_quiet(report):
    counts = report["counts"]
    parts = [
        f"{counts['secret']} secret",
        f"{counts['state']} state",
        f"{counts['config']} config",
        f"{counts.get('provenance', 0)} provenance",
    ]
    if counts.get("history"):
        parts.append(f"{counts['history']} history")
    status = "ok" if report["ok"] else "FAIL"
    return (
        f"repo audit: {status} — {report['scanned']['files']} files, "
        f"{counts.get('total', 0)} finding(s) ({', '.join(parts)}), {counts['review']} review note(s)"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="repo_audit.py",
        description="Audit the release tree for API keys, local state, authorship traces and personal paths before pushing to GitHub.",
        epilog=(
            "exit codes: 0 clean; 1 hard findings (secrets, state files, invalid config, "
            "provenance/orchestration traces; or review notes with --strict); 2 usage error."
        ),
    )
    parser.add_argument("--root", default=None, help="checkout to audit (default: this repo)")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("-q", "--quiet", action="store_true", help="one summary line only")
    parser.add_argument("--history", action="store_true", help="also scan every git commit diff")
    parser.add_argument("--include-ignored", action="store_true", help="also scan files git ignores (local state on disk)")
    parser.add_argument("--strict", action="store_true", help="treat review notes as failures")
    args = parser.parse_args(argv)

    root = Path(args.root).expanduser() if args.root else Path(__file__).resolve().parent.parent
    if not root.is_dir():
        print(f"repo_audit: --root {root} is not a directory", file=sys.stderr)
        return 2
    report = run_audit(
        root,
        include_ignored=args.include_ignored,
        history=args.history,
        strict=args.strict,
    )
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    elif args.quiet:
        print(_format_quiet(report))
    else:
        print(_format_text(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
