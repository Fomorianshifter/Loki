#!/usr/bin/env python3
"""loki-setup core - one command after git clone that installs every optional Loki tool.

The loki-setup launcher in the repo root runs this file.  It is safe to
re-run: everything that is already installed is skipped.

Steps (run all, in this order, unless you name a subset or --skip them):

  dirs      State + log directories (/var/lib/loki, /var/log/loki, /etc/loki/conf.d, ~/.local/share/loki)
            plus the capture run dir + handshakes dir from config (default ~/.local/share/loki/captures)
  base      Base apt packages (git, python3-venv, python3-pip, python3-pil, curl, gnupg, iw, ...)
  venv      .venv with requirements.txt (Pillow, requests) + pyserial
  config    Validate config.toml; repair/install atomically (backup + git HEAD or config.example.toml); --config-source FILE
  engines   Every capture engine: tools/install_capture_engines.sh + tools/provision_engines.sh
  badusb    BadUSB USB HID gadget (dwc2 overlay + scripts/setup_badusb_gadget.sh) + user payload folder
  krawl     Optional Krawl honeypot (scripts/setup_krawl_pi.sh) - opt-in: --with-krawl or name it
  service   Install loki.service (paths rewritten to this checkout), enable + restart, link loki-setup on PATH
  verify    tools/engine_ids.py --check, tools/preflight.py, tools/selfcheck.py -q

Modes:
  loki-setup                full install (all default steps above)
  loki-setup --game-only    game screen first: dirs, venv, config, service, verify only
                            (skips base, engines, badusb, krawl; the TFT boots with the
                            themes, dragon, companions and the krawl page, no downloads)
  loki-setup tools          install capture engines on demand later (engines + verify)

Exit status: 0 when no step failed (warnings and skips are fine), 1 when a
step failed, 2 on a usage error.

White TFT after install?  sudo bash scripts/loki-recover.sh
then  LOKI_SAFE_MODE=1 sudo systemctl restart loki
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TOOL_VERSION = "1.0"
REPO_ROOT = Path(__file__).resolve().parent.parent

VALID_SCENES = ("theme", "dragon", "both", "rotate")
REQUIRED_TABLES = (("main",), ("ui",), ("plugins", "display"), ("plugins", "a2c_brain"))
DEFAULT_SYS_DIRS = ("/var/lib/loki", "/var/log/loki", "/etc/loki/conf.d")
BASE_PACKAGES = (
    "git",
    "python3-venv",
    "python3-pip",
    "python3-pil",
    "python3-tk",
    "curl",
    "ca-certificates",
    "gnupg",
    "iw",
)
EXTRA_PIP = ("pyserial",)

# Printed at the end of every run and in --help; scripts/loki-recover.sh is
# the white-screen recovery helper shipped in this repo.
RECOVERY_LINE = (
    "White TFT after install? Run: sudo bash scripts/loki-recover.sh  "
    "then: LOKI_SAFE_MODE=1 sudo systemctl restart loki"
)

STATUS_LABELS = {"ok": "ok", "warn": "warn", "skip": "skip", "fail": "FAIL"}


class StepError(Exception):
    """A step failed; the message is the summary detail."""


class UsageError(Exception):
    """Bad command line step names."""


# ---------------------------------------------------------------------------
# Small file helpers
# ---------------------------------------------------------------------------


def atomic_write(path, text, mode=0o644):
    """Write text to path through a temp file in the same dir + os.replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp_name, mode)
        except OSError:
            pass
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def venv_python(venv_dir):
    """Path of the python inside a virtualenv (Windows Scripts/, POSIX bin/)."""
    venv_dir = Path(venv_dir)
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    for name in ("python3", "python"):
        candidate = venv_dir / "bin" / name
        if candidate.is_file():
            return candidate
    return venv_dir / "bin" / "python3"


def _tail(text, lines=3):
    parts = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return " | ".join(parts[-lines:]) if parts else ""


# ---------------------------------------------------------------------------
# config.toml validation + validated, atomic install
# ---------------------------------------------------------------------------


def validate_config_text(text):
    """Validate a config.toml candidate.  Returns (problems, notes, data).

    Mirrors the hard config checks of tools/selfcheck.py: the file must parse
    as TOML, carry the [main], [ui], [plugins.display] and [plugins.a2c_brain]
    tables, name a valid [plugins.display] scene, keep rotate_seconds numeric
    and reward_clip a positive number.  A truncated file fails here instead of
    crashing main.py at boot (a white TFT).
    """
    problems = []
    notes = []
    if not isinstance(text, str) or not text.strip():
        return ["config is empty"], notes, None
    try:
        import tomllib
    except ImportError:  # Python < 3.11
        return ["Python 3.11+ (tomllib) is required to validate config.toml"], notes, None
    try:
        data = tomllib.loads(text)
    except Exception as exc:  # TOMLDecodeError carries line/column
        return ["TOML parse error: %s" % exc], notes, None
    if not isinstance(data, dict):
        return ["config root is not a table"], notes, data
    for keys in REQUIRED_TABLES:
        node = data
        for key in keys:
            node = node.get(key) if isinstance(node, dict) else None
        name = ".".join(keys)
        if node is None:
            problems.append("missing required table [%s]" % name)
        elif not isinstance(node, dict):
            problems.append("[%s] must be a table" % name)
    plugins = data.get("plugins") if isinstance(data.get("plugins"), dict) else {}
    display = plugins.get("display") if isinstance(plugins.get("display"), dict) else None
    brain = plugins.get("a2c_brain") if isinstance(plugins.get("a2c_brain"), dict) else None
    if isinstance(display, dict):
        scene = display.get("scene")
        if not isinstance(scene, str) or not scene.strip():
            problems.append('[plugins.display] scene is missing (set scene = "both")')
        elif scene.strip().lower() not in VALID_SCENES:
            problems.append(
                "[plugins.display] scene = %r is not one of %s" % (scene, ", ".join(VALID_SCENES))
            )
        if "rotate_seconds" in display:
            rotate = display.get("rotate_seconds")
            if isinstance(rotate, bool) or not isinstance(rotate, (int, float)):
                problems.append("[plugins.display] rotate_seconds must be a number")
        if "pages" in display and not isinstance(display.get("pages"), (list, str)):
            problems.append("[plugins.display] pages must be a list of page names")
    if isinstance(brain, dict) and "reward_clip" in brain:
        clip = brain.get("reward_clip")
        if isinstance(clip, bool) or not isinstance(clip, (int, float)) or clip <= 0:
            problems.append("[plugins.a2c_brain] reward_clip must be a positive number")
    if "build" not in data:
        notes.append("no [build] table (tools/gen_config.py needs it for the C headers)")
    return problems, notes, data


def read_config_problems(path):
    """(problems, notes, data) for a config file on disk; never raises."""
    path = Path(path)
    if not path.is_file():
        return ["config file not found: %s" % path], [], None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return ["cannot read %s: %s" % (path, exc)], [], None
    return validate_config_text(text)


def _git_head_config(repo):
    """config.toml as committed at HEAD of a git checkout, or None."""
    repo = Path(repo)
    if not (repo / ".git").exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "show", "HEAD:config.toml"],
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        return proc.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _example_config(repo):
    """config.example.toml from the checkout (the tracked template), or None."""
    repo = Path(repo)
    example = repo / "config.example.toml"
    if not example.is_file():
        return None
    try:
        return example.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _backup_file(path, suffix):
    """Copy path to path + suffix (never overwrites an older backup)."""
    path = Path(path)
    backup = path.with_name(path.name + suffix)
    counter = 1
    while backup.exists():
        backup = path.with_name(path.name + suffix + "-%d" % counter)
        counter += 1
    shutil.copy2(str(path), str(backup))
    return str(backup)


def _write_config_atomic(target, text):
    """Validate the exact text, write it atomically, then validate what landed."""
    problems, _notes, _data = validate_config_text(text)
    if problems:
        raise StepError("refusing to write an invalid config.toml: " + "; ".join(problems))
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="." + target.name + ".", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp_name, 0o644)
        except OSError:
            pass
        with open(tmp_name, "r", encoding="utf-8") as check:
            written_problems, _n, _d = validate_config_text(check.read())
        if written_problems:
            raise StepError("written config did not validate: " + "; ".join(written_problems))
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    after_problems, _n, _d = read_config_problems(target)
    if after_problems:
        raise StepError("config.toml on disk failed validation after write: " + "; ".join(after_problems))


def install_config(target, *, source=None, repo=None, dry_run=False, stamp=None):
    """Validate + install config.toml.  Returns a result dict.

    status: valid (target already good, nothing written), installed (valid
    source copied over a valid target after a .bak-<stamp> backup), repaired
    (missing/broken target replaced by the validated source or git HEAD:config.toml
    after a .broken-<stamp> backup), or would-* in dry-run mode.  ok=False when
    there is no valid config to write (nothing on disk is touched).
    """
    target = Path(target)
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    result = {
        "ok": False,
        "status": "",
        "target": str(target),
        "source": "",
        "backup": "",
        "problems": [],
        "notes": [],
    }

    source_text = None
    source_origin = ""
    if source is not None:
        source = Path(source)
        if not source.is_file():
            result["problems"] = ["config source not found: %s" % source]
            return result
        try:
            source_text = source.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            result["problems"] = ["cannot read config source %s: %s" % (source, exc)]
            return result
        src_problems, src_notes, _data = validate_config_text(source_text)
        if src_problems:
            result["problems"] = ["config source %s is invalid: %s" % (source, p) for p in src_problems]
            result["notes"] = src_notes
            return result
        source_origin = str(source)
        result["notes"].extend(src_notes)

    exists = target.is_file()
    current_text = None
    current_problems = []
    if exists:
        try:
            current_text = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            current_problems = ["cannot read %s: %s" % (target, exc)]
        else:
            current_problems, cur_notes, _data = validate_config_text(current_text)
            if source is None:
                result["notes"].extend(cur_notes)
    else:
        current_problems = ["config file not found: %s" % target]

    if exists and not current_problems:
        if source_text is None:
            result.update(ok=True, status="valid")
            return result
        if source_text == current_text:
            result.update(ok=True, status="valid", source=source_origin)
            return result
        if dry_run:
            result.update(ok=True, status="would-install", source=source_origin)
            return result
        result["backup"] = _backup_file(target, ".bak-" + stamp)
        _write_config_atomic(target, source_text)
        result.update(ok=True, status="installed", source=source_origin)
        return result

    # Target missing or broken: candidate is the explicit source, else git HEAD,
    # else the config.example.toml template the repo ships (fresh clones have no config.toml).
    candidate_text = source_text
    candidate_origin = source_origin
    if candidate_text is None and repo is not None:
        candidates = (
            ("git HEAD:config.toml", lambda: _git_head_config(repo)),
            ("config.example.toml", lambda: _example_config(repo)),
        )
        for origin, load in candidates:
            text = load()
            if text is None:
                continue
            cand_problems, _n, _d = validate_config_text(text)
            if not cand_problems:
                candidate_text = text
                candidate_origin = origin
                break
    if candidate_text is None:
        result["problems"] = list(current_problems) + [
            "no valid config to restore from (pass --config-source FILE)"
        ]
        return result
    if dry_run:
        result.update(ok=True, status="would-repair", source=candidate_origin, problems=current_problems)
        return result
    if exists:
        result["backup"] = _backup_file(target, ".broken-" + stamp)
    _write_config_atomic(target, candidate_text)
    result.update(ok=True, status="repaired", source=candidate_origin, problems=current_problems)
    return result


# ---------------------------------------------------------------------------
# systemd unit rendering
# ---------------------------------------------------------------------------


def _unit_app_path(app_dir):
    """Normalise an app dir for a unit file (POSIX paths stay POSIX on Windows)."""
    raw = str(app_dir)
    if raw.startswith("/") or (len(raw) > 2 and raw[1] == ":" and raw[2] in "/\\"):
        out = raw.replace("\\", "/").rstrip("/")
        return out or "/"
    return Path(raw).resolve().as_posix()


GAME_ONLY_UNIT_NOTE = "# game-only: capture engines are installed on demand (run ./loki-setup tools)"


def _game_only_unit(text):
    """Disable the boot-time engine provisioning line (game-only first boot)."""
    out = []
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped.startswith("ExecStartPre=") and "provision_engines.sh" in stripped:
            out.append(GAME_ONLY_UNIT_NOTE)
            out.append("#" + line)
            continue
        out.append(line)
    return "\n".join(out)


def render_service_unit(text, app_dir, game_only=False):
    """Rewrite loki.service from /opt/loki to app_dir and validate the result.

    game_only=True comments out the boot-time provision_engines.sh ExecStartPre
    so the first boot boots the game screen immediately; engines are installed
    on demand with ./loki-setup tools.
    """
    app = _unit_app_path(app_dir)
    body = text.replace("\r\n", "\n")
    if app == "/opt/loki":
        rendered = body
    elif " " not in app:
        rendered = body.replace("/opt/loki", app)
    else:
        out = []
        for line in body.split("\n"):
            stripped = line.strip()
            if stripped.startswith("WorkingDirectory="):
                value = stripped.split("=", 1)[1].replace("/opt/loki", app)
                out.append("WorkingDirectory=%s" % _quote_unit_word(value))
                continue
            if stripped.startswith(("ExecStart=", "ExecStartPre=", "ExecStartPost=", "ExecStop=")):
                key, value = stripped.split("=", 1)
                prefix = ""
                if key in ("ExecStartPre", "ExecStartPost") and value.startswith("-"):
                    prefix, value = "-", value[1:]
                words = []
                for word in value.split():
                    if "/opt/loki" in word:
                        words.append(_quote_unit_word(word.replace("/opt/loki", app)))
                    else:
                        words.append(word)
                out.append("%s=%s%s" % (key, prefix, " ".join(words)))
                continue
            out.append(line.replace("/opt/loki", app))
        rendered = "\n".join(out)
    if game_only:
        rendered = _game_only_unit(rendered)
    return rendered


def _quote_unit_word(word):
    if " " in word and not (word.startswith('"') and word.endswith('"')):
        return '"%s"' % word.replace('"', '\\"')
    return word


def validate_service_unit(text):
    """Problems with a rendered loki.service unit ([] when usable)."""
    problems = []
    lines = [line.strip() for line in text.replace("\r\n", "\n").split("\n")]
    if "[Unit]" not in lines:
        problems.append("missing [Unit] section")
    if "[Service]" not in lines:
        problems.append("missing [Service] section")
    if not any(line.startswith("WorkingDirectory=") for line in lines):
        problems.append("missing WorkingDirectory=")
    if not any(line.startswith("ExecStart=") for line in lines):
        problems.append("missing ExecStart=")
    return problems


# ---------------------------------------------------------------------------
# Setup context: logging, sudo, command runner
# ---------------------------------------------------------------------------


class SetupContext:
    def __init__(self, args, repo, env=None):
        self.args = args
        self.repo = Path(repo)
        self.env = dict(os.environ if env is None else env)
        self.dry_run = bool(args.dry_run)
        self.quiet = bool(args.quiet)
        self.no_sudo = bool(args.no_sudo) or self.env.get("LOKI_NO_SUDO") == "1"
        self.no_apt = bool(args.no_apt)
        self.no_msf = bool(args.no_msf)
        self.force = bool(args.force)
        self.no_service = bool(getattr(args, "no_service", False))
        self.no_link = bool(getattr(args, "no_link", False))
        self.game_only = bool(getattr(args, "game_only", False))
        self.sysroot = (self.env.get("LOKI_SETUP_SYSROOT") or "").rstrip("/\\")
        self.state_dir = Path(
            os.path.expanduser(self.env.get("LOKI_STATE_DIR") or "~/.local/share/loki")
        )
        self.venv_dir = Path(args.venv_dir).expanduser() if args.venv_dir else self.repo / ".venv"
        self.unit_dir = Path(
            args.unit_dir or self.env.get("LOKI_SETUP_UNIT_DIR") or "/etc/systemd/system"
        )
        self.bin_dir = Path(args.bin_dir or self.env.get("LOKI_SETUP_BIN_DIR") or "/usr/local/bin")
        self.systemd_dir = Path(self.env.get("LOKI_SETUP_SYSTEMD_DIR") or "/run/systemd/system")
        self.results = []
        self._sudo_warned = False

    # -- paths -------------------------------------------------------------
    def sys_path(self, path):
        """Prefix a system path with LOKI_SETUP_SYSROOT (tests / staged installs)."""
        if self.sysroot:
            return Path(self.sysroot + str(path))
        return Path(path)

    def is_root(self):
        return hasattr(os, "geteuid") and os.geteuid() == 0

    def is_systemd_host(self):
        return self.systemd_dir.is_dir()

    # -- output ------------------------------------------------------------
    def say(self, message=""):
        print(message, flush=True)

    def warn(self, message):
        print("[loki-setup] warning: %s" % message, flush=True)

    # -- commands ----------------------------------------------------------
    def priv(self, argv):
        argv = [str(a) for a in argv]
        if self.is_root() or self.no_sudo:
            return argv
        if not shutil.which("sudo"):
            if not self._sudo_warned:
                self.warn("sudo not found - running without elevation")
                self._sudo_warned = True
            return argv
        return ["sudo"] + argv

    def run(self, argv, *, capture=False, env=None, cwd=None, quiet=False):
        """Run a command (or print it in --dry-run).  Never raises for rc != 0."""
        argv = [str(a) for a in argv]
        if self.dry_run:
            self.say("  [dry-run] would run: %s" % " ".join(argv))
            return subprocess.CompletedProcess(argv, 0, "", "")
        run_env = None
        if env:
            run_env = dict(os.environ)
            run_env.update({str(k): str(v) for k, v in env.items()})
        if not capture and not quiet and not self.quiet:
            self.say("  $ " + " ".join(argv))
        if os.sep not in argv[0] and "/" not in argv[0]:
            # Resolve through PATH/PATHEXT so .cmd stubs work on Windows too.
            resolved = shutil.which(argv[0])
            if resolved:
                argv = [resolved] + argv[1:]
        try:
            proc = subprocess.run(
                argv,
                cwd=str(cwd) if cwd else None,
                env=run_env,
                capture_output=capture,
                text=True,
            )
        except FileNotFoundError:
            return subprocess.CompletedProcess(argv, 127, "", "command not found: %s" % argv[0])
        except OSError as exc:
            return subprocess.CompletedProcess(argv, 126, "", str(exc))
        return proc

    def write_file(self, path, text, mode=0o644):
        """Write text atomically (sudo install fallback).  Returns written|unchanged|dry-run."""
        path = Path(path)
        try:
            current = path.read_text(encoding="utf-8") if path.is_file() else None
        except OSError:
            current = None
        if current == text:
            return "unchanged"
        if self.dry_run:
            self.say("  [dry-run] would write %s (%d bytes)" % (path, len(text.encode("utf-8"))))
            return "dry-run"
        try:
            atomic_write(path, text, mode)
            return "written"
        except PermissionError:
            pass
        except OSError as exc:
            if exc.errno not in (13, 1):  # EACCES / EPERM
                raise
        tmp_dir = Path(tempfile.mkdtemp(prefix="loki-setup-"))
        tmp_file = tmp_dir / path.name
        try:
            tmp_file.write_text(text, encoding="utf-8", newline="")
            proc = self.run(
                self.priv(["install", "-m", "%o" % mode, str(tmp_file), str(path)]),
                capture=True,
            )
        finally:
            shutil.rmtree(str(tmp_dir), ignore_errors=True)
        if proc.returncode != 0:
            tail = _tail(proc.stderr or proc.stdout) or "permission denied"
            raise StepError("cannot write %s: %s" % (path, tail))
        return "written"

    def read_repo_config(self):
        """The repo config.toml as a dict when it parses, else None."""
        path = Path(self.args.config).expanduser() if self.args.config else self.repo / "config.toml"
        try:
            problems, _notes, data = read_config_problems(path)
        except Exception:
            return None
        if problems:
            return None
        return data


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------


def _ensure_dir(ctx, path):
    path = Path(path)
    if path.is_dir():
        return "exists"
    if ctx.dry_run:
        ctx.say("  [dry-run] would create directory %s" % path)
        return "dry-run"
    try:
        path.mkdir(parents=True, exist_ok=True)
        return "created"
    except OSError:
        proc = ctx.run(ctx.priv(["mkdir", "-p", str(path)]), capture=True)
        return "created" if proc.returncode == 0 else "failed"


def capture_dirs(cfg, state_dir):
    """(run_dir, handshakes_dir) from [plugins.capture_engines], else state defaults.

    The supervisor defaults to ~/.local/share/loki/captures (handshakes in
    <run_dir>/handshakes).  When LOKI_STATE_DIR overrides the state dir the
    defaults follow it, so a test or staged install never touches the real home.
    """
    run_dir = ""
    handshakes = ""
    if isinstance(cfg, dict):
        plugins = cfg.get("plugins") if isinstance(cfg.get("plugins"), dict) else {}
        ce = plugins.get("capture_engines") if isinstance(plugins.get("capture_engines"), dict) else {}
        if isinstance(ce.get("run_dir"), str) and ce["run_dir"].strip():
            run_dir = ce["run_dir"].strip()
        if isinstance(ce.get("handshake_dir"), str) and ce["handshake_dir"].strip():
            handshakes = ce["handshake_dir"].strip()
    run_path = Path(run_dir).expanduser() if run_dir else Path(state_dir) / "captures"
    hs_path = Path(handshakes).expanduser() if handshakes else run_path / "handshakes"
    return run_path, hs_path


def runtime_dirs(cfg, state_dir):
    """Runtime dirs a Loki install boots with: state dir, loot vault, run dir, handshakes.

    The loot vault (<state>/vault) is local state like captures/ and handshakes/:
    the runtime vault plugin fills it, it is gitignored and repo_audit flags it
    as state if it ever shows up in the release tree.
    """
    run_dir, handshakes = capture_dirs(cfg, state_dir)
    return [Path(state_dir), Path(state_dir) / "vault", run_dir, handshakes]


def ensure_runtime_dirs(ctx, cfg=None):
    """Create the runtime dirs idempotently (dry-run aware).  Returns (created, failed)."""
    created, failed = [], []
    for path in runtime_dirs(cfg, ctx.state_dir):
        outcome = _ensure_dir(ctx, path)
        if outcome == "created":
            created.append(str(path))
        elif outcome == "failed":
            failed.append(str(path))
    return created, failed


def step_dirs(ctx):
    cfg = ctx.read_repo_config()
    created, failed = ensure_runtime_dirs(ctx, cfg)
    payloads = ctx.state_dir / "badusb" / "payloads"
    outcome = _ensure_dir(ctx, payloads)
    if outcome == "created":
        created.append(str(payloads))
    elif outcome == "failed":
        failed.append(str(payloads))
    run_dir, handshakes = capture_dirs(cfg, ctx.state_dir)
    sys_dirs = list(DEFAULT_SYS_DIRS)
    if cfg:
        main_cfg = cfg.get("main") if isinstance(cfg.get("main"), dict) else {}
        for key in ("state_dir", "log_dir", "confd"):
            value = main_cfg.get(key)
            if isinstance(value, str) and value.startswith("/"):
                sys_dirs.append(value.rstrip("/"))
    sys_dirs = sorted(set(sys_dirs))
    if os.name == "nt" and not ctx.sysroot:
        outcome = "warn" if failed else "ok"
        detail = "user state dir ready: %s; handshakes: %s; Linux system dirs skipped on Windows" % (
            ctx.state_dir, handshakes)
        if created:
            detail += "; created " + ", ".join(created)
        if failed:
            detail += "; could not create " + ", ".join(failed)
        return outcome, detail
    for raw in sys_dirs:
        path = ctx.sys_path(raw)
        res = _ensure_dir(ctx, path)
        if res == "created":
            created.append(str(path))
        elif res == "failed":
            failed.append(str(path))
    outcome = "warn" if failed else "ok"
    detail = "state: %s; handshakes: %s" % (ctx.state_dir, handshakes)
    if created:
        detail += "; created " + ", ".join(created)
    if failed:
        detail += "; could not create " + ", ".join(failed)
    return outcome, detail


def _pkg_installed(ctx, pkg):
    if not shutil.which("dpkg-query"):
        return False
    proc = ctx.run(["dpkg-query", "-W", "-f=${Status}", pkg], capture=True, quiet=True)
    return "install ok installed" in (proc.stdout or "")


def step_base(ctx):
    if ctx.no_apt:
        return "skip", "apt skipped (--no-apt)"
    if not shutil.which("apt-get"):
        return "skip", "apt-get not found (not Debian/Ubuntu) - install manually: " + " ".join(BASE_PACKAGES)
    missing = [pkg for pkg in BASE_PACKAGES if not _pkg_installed(ctx, pkg)]
    if not missing:
        return "ok", "base packages already installed"
    if ctx.dry_run:
        ctx.say("  [dry-run] would apt-get install: " + " ".join(missing))
        return "ok", "would install " + " ".join(missing)
    ctx.run(ctx.priv(["apt-get", "update", "-qq"]))
    bulk = ctx.priv(
        ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", "--no-install-recommends", *missing]
    )
    proc = ctx.run(bulk)
    failed = []
    if proc.returncode != 0:
        for pkg in missing:
            single = ctx.priv(
                ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", "--no-install-recommends", pkg]
            )
            if ctx.run(single, capture=True).returncode != 0:
                failed.append(pkg)
    if failed:
        return "warn", "apt could not install: " + " ".join(failed)
    return "ok", "installed " + " ".join(missing)


def step_venv(ctx):
    venv_dir = ctx.venv_dir
    vpy = venv_python(venv_dir)
    req = ctx.repo / "requirements.txt"
    base_py = ctx.env.get("LOKI_SETUP_PYTHON") or sys.executable
    actions = []
    if ctx.force and venv_dir.exists() and not ctx.dry_run:
        shutil.rmtree(str(venv_dir), ignore_errors=True)
        actions.append("removed old .venv (--force)")
    if ctx.dry_run:
        ctx.say("  [dry-run] would create %s and pip install -r %s %s" % (
            venv_dir, req, " ".join(EXTRA_PIP)))
        return "ok", "would create/refresh %s" % venv_dir
    if not vpy.is_file():
        proc = ctx.run([base_py, "-m", "venv", str(venv_dir)], capture=True)
        if proc.returncode != 0:
            tail = _tail(proc.stderr or proc.stdout)
            raise StepError(
                "python -m venv failed (%s). On Debian/Pi OS run: sudo apt install python3-venv%s"
                % (tail or "rc %d" % proc.returncode, " (or re-run ./loki-setup base)" if not ctx.no_apt else "")
            )
        actions.append("created %s" % venv_dir)
        vpy = venv_python(venv_dir)
    else:
        actions.append("venv exists")
    ctx.run([str(vpy), "-m", "pip", "install", "--quiet", "--upgrade", "pip"], capture=True, quiet=True)
    if req.is_file():
        proc = ctx.run([str(vpy), "-m", "pip", "install", "--quiet", "-r", str(req)], capture=True)
        if proc.returncode != 0:
            raise StepError("pip install -r requirements.txt failed: %s" % (_tail(proc.stderr or proc.stdout) or "rc %d" % proc.returncode))
        actions.append("requirements.txt installed")
    else:
        ctx.warn("requirements.txt not found in %s" % ctx.repo)
    extra_failed = []
    for package in EXTRA_PIP:
        proc = ctx.run([str(vpy), "-m", "pip", "install", "--quiet", package], capture=True, quiet=True)
        if proc.returncode != 0:
            extra_failed.append(package)
    if extra_failed:
        actions.append("optional pip failed: " + " ".join(extra_failed))
    check = ctx.run([str(vpy), "-c", "import PIL, requests"], capture=True, quiet=True)
    if check.returncode != 0:
        return "warn", "; ".join(actions) + "; import check failed (Pillow/requests missing)"
    actions.append("import check ok (PIL, requests)")
    return "ok", "; ".join(actions)


def step_config(ctx):
    target = Path(ctx.args.config).expanduser() if ctx.args.config else ctx.repo / "config.toml"
    source = Path(ctx.args.config_source).expanduser() if ctx.args.config_source else None
    result = install_config(target, source=source, repo=ctx.repo, dry_run=ctx.dry_run)
    for note in result["notes"]:
        ctx.warn(note)
    if not result["ok"]:
        raise StepError("; ".join(result["problems"]) or "config validation failed")
    status = result["status"]
    if status == "valid":
        detail = "config.toml is valid TOML with every required table"
        if result["source"]:
            detail += " (matches %s)" % result["source"]
        return "ok", detail
    detail = "%s from %s" % (status.replace("would-", "would be "), result["source"] or "source")
    if result["backup"]:
        detail += " (old file kept as %s)" % Path(result["backup"]).name
    if status in ("repaired", "would-repair") and result["problems"]:
        detail += " - was: %s" % "; ".join(result["problems"])
    return "ok", detail


def step_engines(ctx):
    repo = ctx.repo
    # "./loki-setup tools" can run before (or without) the dirs step: create the
    # state dir, loot vault, run dir and handshakes first so engines + verify have them.
    ensure_runtime_dirs(ctx, ctx.read_repo_config())
    install = repo / "tools" / "install_capture_engines.sh"
    provision = repo / "tools" / "provision_engines.sh"
    if not install.is_file() and not provision.is_file():
        return "skip", "no engine installer in %s/tools" % repo
    bash = shutil.which("bash")
    if not bash:
        return "skip", "bash not found (the engine installers are bash scripts)"
    ran = []
    if install.is_file() and not ctx.no_apt:
        env = {"LOKI_MSF_INSTALL": "0"} if ctx.no_msf else None
        rc = ctx.run([bash, str(install)], env=env, cwd=repo).returncode
        ran.append("install_capture_engines.sh rc=%d" % rc)
        if rc != 0:
            ctx.warn("tools/install_capture_engines.sh exited %d - running provision_engines.sh next" % rc)
    if provision.is_file():
        argv = [bash, str(provision)]
        if ctx.quiet:
            argv.append("--quiet")
        if ctx.force:
            argv.append("--force")
        if ctx.no_apt:
            argv.append("--no-apt")
        if ctx.no_msf:
            argv.append("--no-msf")
        rc = ctx.run(argv, cwd=repo).returncode
        ran.append("provision_engines.sh rc=%d" % rc)
        if rc != 0:
            ctx.warn("tools/provision_engines.sh exited %d" % rc)
    return "ok", "; ".join(ran)


def _enable_dwc2(ctx):
    """Add dtoverlay=dwc2,dr_mode=peripheral + modules-load=dwc2 on a Pi (idempotent)."""
    notes = []
    boot_dir = ctx.sys_path("/boot/firmware")
    config_txt = boot_dir / "config.txt"
    cmdline_txt = boot_dir / "cmdline.txt"
    if not config_txt.is_file():
        alt = ctx.sys_path("/boot/config.txt")
        if not alt.is_file():
            return notes  # not a Raspberry Pi boot tree
        config_txt, cmdline_txt = alt, ctx.sys_path("/boot/cmdline.txt")
    try:
        text = config_txt.read_text(encoding="utf-8")
    except OSError as exc:
        return ["cannot read %s: %s" % (config_txt, exc)]
    overlay = "dtoverlay=dwc2,dr_mode=peripheral"
    if overlay not in text:
        _backup_once(ctx, config_txt, text)
        new_text = text if text.endswith("\n") or not text else text + "\n"
        new_text += overlay + "\n"
        res = ctx.write_file(config_txt, new_text)
        if res != "unchanged":
            notes.append("%s: added %s (reboot to enable USB gadget mode)" % (config_txt.name, overlay))
    if cmdline_txt.is_file():
        try:
            cmd = cmdline_txt.read_text(encoding="utf-8")
        except OSError as exc:
            notes.append("cannot read %s: %s" % (cmdline_txt, exc))
            return notes
        if "modules-load=dwc2" not in cmd:
            _backup_once(ctx, cmdline_txt, cmd)
            lines = cmd.split("\n")
            lines[0] = (lines[0].rstrip() + " modules-load=dwc2").strip()
            new_cmd = "\n".join(lines)
            res = ctx.write_file(cmdline_txt, new_cmd)
            if res != "unchanged":
                notes.append("%s: added modules-load=dwc2 (reboot to enable USB gadget mode)" % cmdline_txt.name)
    return notes


def _backup_once(ctx, path, original_text):
    backup = path.with_name(path.name + ".loki.bak")
    if backup.exists():
        return
    if ctx.dry_run:
        ctx.say("  [dry-run] would back up %s to %s" % (path, backup))
        return
    try:
        backup.write_text(original_text, encoding="utf-8")
    except OSError:
        tmp_dir = Path(tempfile.mkdtemp(prefix="loki-setup-"))
        tmp = tmp_dir / backup.name
        try:
            tmp.write_text(original_text, encoding="utf-8")
            ctx.run(ctx.priv(["install", "-m", "0644", str(tmp), str(backup)]), capture=True, quiet=True)
        finally:
            shutil.rmtree(str(tmp_dir), ignore_errors=True)


def step_badusb(ctx):
    notes = []
    payload_dir = ctx.state_dir / "badusb" / "payloads"
    made = _ensure_dir(ctx, payload_dir)
    if made == "failed":
        notes.append("could not create %s" % payload_dir)
    bundled = ctx.repo / "payloads" / "badusb"
    if bundled.is_dir():
        count = sum(
            1 for p in bundled.iterdir() if p.is_file() and p.suffix.lower() in (".duck", ".txt")
        )
        notes.append("%d bundled payloads in payloads/badusb" % count)
    if os.name == "nt" and not ctx.sysroot:
        notes.append("USB HID gadget is Linux-only - BadUSB runs in simulation on this host")
        return ("warn" if made == "failed" else "ok"), "; ".join(notes)
    notes.extend(_enable_dwc2(ctx))
    script = ctx.repo / "scripts" / "setup_badusb_gadget.sh"
    configfs = ctx.sys_path("/sys/kernel/config/usb_gadget")
    hidg = ctx.sys_path("/dev/hidg0")
    if hidg.exists():
        notes.append("/dev/hidg0 present - HID gadget already bound")
    elif not configfs.is_dir():
        notes.append("configfs USB gadget not available here (run on the Pi in USB peripheral mode)")
    elif not script.is_file():
        notes.append("scripts/setup_badusb_gadget.sh missing")
    else:
        bash = shutil.which("bash")
        if not bash:
            notes.append("bash not found - run scripts/setup_badusb_gadget.sh on the Pi")
        else:
            proc = ctx.run(ctx.priv(["bash", str(script)]), cwd=ctx.repo)
            if proc.returncode != 0:
                notes.append("gadget script rc=%d (needs USB peripheral mode + reboot)" % proc.returncode)
                return "warn", "; ".join(notes)
            notes.append("HID gadget bound (/dev/hidg0)")
    return ("warn" if made == "failed" else "ok"), "; ".join(notes)


def step_krawl(ctx):
    script = ctx.repo / "scripts" / "setup_krawl_pi.sh"
    if not script.is_file():
        return "skip", "scripts/setup_krawl_pi.sh not found"
    bash = shutil.which("bash")
    if not bash:
        return "skip", "bash not found"
    rc = ctx.run([bash, str(script)], cwd=ctx.repo).returncode
    if rc != 0:
        raise StepError("scripts/setup_krawl_pi.sh exited %d" % rc)
    return "ok", "Krawl installed (scripts/setup_krawl_pi.sh)"


def _link_command(ctx):
    link = ctx.bin_dir / "loki-setup"
    target = ctx.repo / "loki-setup"
    if ctx.dry_run:
        ctx.say("  [dry-run] would link %s -> %s" % (link, target))
        return "would link %s -> %s" % (link, target)
    try:
        link.parent.mkdir(parents=True, exist_ok=True)
        if link.is_symlink():
            try:
                if Path(os.readlink(str(link))).resolve() == target.resolve():
                    return "command already linked: %s" % link
            except OSError:
                pass
            link.unlink()
        elif link.exists():
            if link.resolve() == target.resolve():
                return "command present: %s" % link
            link.unlink()
        os.symlink(str(target), str(link))
        return "command linked: %s -> %s" % (link, target)
    except OSError:
        proc = ctx.run(ctx.priv(["ln", "-sf", str(target), str(link)]), capture=True, quiet=True)
        if proc.returncode == 0:
            return "command linked: %s -> %s" % (link, target)
        ctx.warn("could not link %s - run ./loki-setup from the repo instead" % link)
        return "command link skipped"


def step_service(ctx):
    unit_src = ctx.repo / "loki.service"
    if not unit_src.is_file():
        raise StepError("loki.service not found in %s" % ctx.repo)
    rendered = render_service_unit(unit_src.read_text(encoding="utf-8"), ctx.repo, game_only=ctx.game_only)
    problems = validate_service_unit(rendered)
    if problems:
        raise StepError("loki.service is not usable: " + "; ".join(problems))
    notes = []
    if ctx.game_only:
        notes.append("game-only unit: no boot-time engine provisioning (./loki-setup tools installs engines on demand)")
    if ctx.no_service:
        notes.append("unit not installed (--no-service)")
    else:
        target = ctx.unit_dir / "loki.service"
        outcome = ctx.write_file(target, rendered, mode=0o644)
        notes.append("%s: %s" % (target, outcome))
        if not ctx.dry_run and ctx.is_systemd_host() and shutil.which("systemctl"):
            rc_rel = ctx.run(ctx.priv(["systemctl", "daemon-reload"]), capture=True).returncode
            rc_en = ctx.run(ctx.priv(["systemctl", "enable", "loki.service"]), capture=True).returncode
            rc_rs = ctx.run(ctx.priv(["systemctl", "restart", "loki.service"])).returncode
            if rc_rel != 0 or rc_en != 0 or rc_rs != 0:
                notes.append("systemctl daemon-reload rc=%d enable rc=%d restart rc=%d" % (rc_rel, rc_en, rc_rs))
                notes.append("check: sudo journalctl -u loki.service -n 80 --no-pager")
                if not ctx.no_link:
                    notes.append(_link_command(ctx))
                return "warn", "; ".join(notes)
            notes.append("loki.service enabled + restarted")
        elif ctx.dry_run:
            ctx.say("  [dry-run] would run: systemctl daemon-reload; systemctl enable loki.service; systemctl restart loki.service")
        else:
            notes.append("systemd not running here - start Loki with: %s main.py" % venv_python(ctx.venv_dir))
    if not ctx.no_link:
        notes.append(_link_command(ctx))
    return "ok", "; ".join(notes)


def _labelled(name, line):
    low = (line or "").lower()
    if low.startswith(name.lower() + ":") or low.startswith(name.lower() + " "):
        return line
    return "%s: %s" % (name, line)


def step_verify(ctx):
    vpy = venv_python(ctx.venv_dir)
    py = str(vpy) if vpy.is_file() else sys.executable
    # selfcheck treats a missing handshakes dir as a hard problem: make sure the
    # runtime dirs exist even when verify runs on its own.
    ensure_runtime_dirs(ctx, ctx.read_repo_config())
    notes = []
    issues = 0
    ids_py = ctx.repo / "tools" / "engine_ids.py"
    if ids_py.is_file():
        proc = ctx.run([py, str(ids_py), "--check"], capture=True)
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()
        line = out.splitlines()[-1] if out else "rc=%d" % proc.returncode
        notes.append(_labelled("engine_ids", line))
        if proc.returncode != 0:
            issues += 1
    preflight = ctx.repo / "tools" / "preflight.py"
    if preflight.is_file():
        args = [py, str(preflight)] + (["--quiet"] if ctx.quiet else [])
        proc = ctx.run(args, cwd=ctx.repo)
        if proc.returncode != 0:
            notes.append("preflight rc=%d" % proc.returncode)
            issues += 1
        else:
            notes.append("preflight ok")
    else:
        notes.append("tools/preflight.py missing")
    selfcheck = ctx.repo / "tools" / "selfcheck.py"
    if selfcheck.is_file():
        proc = ctx.run([py, str(selfcheck), "-q"], capture=True, cwd=ctx.repo)
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()
        line = out.splitlines()[-1] if out else "rc=%d" % proc.returncode
        notes.append(_labelled("selfcheck", line))
        if proc.returncode != 0:
            issues += 1
    return ("warn" if issues else "ok"), "; ".join(notes)


class Step:
    def __init__(self, step_id, title, func, description="", optional=False):
        self.id = step_id
        self.title = title
        self.func = func
        self.description = description
        self.optional = optional


STEPS = [
    Step("dirs", "State + log directories", step_dirs,
         "create /var/lib/loki, /var/log/loki, /etc/loki/conf.d and ~/.local/share/loki"),
    Step("base", "Base apt packages", step_base,
         "git python3-venv python3-pip python3-pil python3-tk curl ca-certificates gnupg iw"),
    Step("venv", "Python venv + requirements.txt", step_venv,
         ".venv with Pillow, requests and pyserial"),
    Step("config", "Validate + install config.toml", step_config,
         "TOML parse + required tables, atomic write, .bak, repair from git HEAD, --config-source"),
    Step("engines", "Capture engines (full roster)", step_engines,
         "tools/install_capture_engines.sh + tools/provision_engines.sh (apt, git, pip, guarded Metasploit)"),
    Step("badusb", "BadUSB HID gadget + payloads", step_badusb,
         "dwc2 overlay, scripts/setup_badusb_gadget.sh and ~/.local/share/loki/badusb/payloads"),
    Step("krawl", "Krawl honeypot (optional)", step_krawl,
         "scripts/setup_krawl_pi.sh - Docker or native venv", optional=True),
    Step("service", "systemd unit + loki-setup on PATH", step_service,
         "install loki.service for this checkout, enable + restart, link loki-setup in /usr/local/bin"),
    Step("verify", "Verify the install", step_verify,
         "tools/engine_ids.py --check, tools/preflight.py and tools/selfcheck.py -q"),
]

# --game-only: the game screen first.  dirs + venv + the validated config + the
# service unit (which boots Loki) + verify; the base apt packages, the capture
# engines, BadUSB and the krawl deploy are skipped.  Engines come later with
# "./loki-setup tools" (or "./loki-setup engines").
GAME_ONLY_STEPS = ("dirs", "venv", "config", "service", "verify")
# Commands you can name where a step id is expected.
STEP_COMMANDS = {"tools": ("engines", "verify")}


# ---------------------------------------------------------------------------
# Step selection + output
# ---------------------------------------------------------------------------


def _split_names(items):
    names = []
    for item in items or []:
        for part in str(item).replace(",", " ").split():
            if part:
                names.append(part)
    return names


def _expand_names(names):
    """Expand command aliases (tools -> engines, verify) into step ids."""
    out = []
    for name in names:
        for step_id in STEP_COMMANDS.get(name, (name,)):
            if step_id not in out:
                out.append(step_id)
    return out


def select_steps(args):
    known = [step.id for step in STEPS]
    commands = list(STEP_COMMANDS)
    raw_requested = _split_names(args.steps)
    raw_skipped = _split_names(args.skip)
    for name in raw_requested + raw_skipped:
        if name not in known and name not in commands:
            raise UsageError(
                "unknown step %r (known: %s; commands: %s)"
                % (name, ", ".join(known), ", ".join(commands))
            )
    game_only = bool(getattr(args, "game_only", False))
    if game_only:
        if args.with_krawl or args.all:
            raise UsageError(
                "--with-krawl/--all cannot be combined with --game-only (the krawl deploy is skipped; "
                "run ./loki-setup krawl later)"
            )
        for name in raw_requested:
            if name not in GAME_ONLY_STEPS:
                raise UsageError(
                    "%r is not part of --game-only (it runs the game screen only: %s). "
                    "Run ./loki-setup tools later for the capture engines, or ./loki-setup "
                    "without --game-only for the full install." % (name, ", ".join(GAME_ONLY_STEPS))
                )
    requested = _expand_names(raw_requested)
    skipped = set(_expand_names(raw_skipped))
    chosen = []
    for step in STEPS:
        optional_wanted = args.all or (step.id == "krawl" and args.with_krawl)
        if game_only:
            want = step.id in (requested or GAME_ONLY_STEPS)
        elif requested:
            want = step.id in requested or (step.optional and optional_wanted)
        else:
            want = (not step.optional) or optional_wanted
        if step.id in skipped:
            want = False
        if want:
            chosen.append(step)
    return chosen


def print_steps(say=print):
    say("loki-setup steps (run all by default, in this order):")
    say("")
    for step in STEPS:
        tag = "optional: --with-krawl or 'loki-setup krawl'" if step.optional else "default"
        say("  %-8s %-38s [%s]" % (step.id, step.title, tag))
        if step.description:
            say("           %s" % step.description)
    say("")
    say("Run a subset:  loki-setup config engines      Skip:  loki-setup --skip badusb")
    say("Dry run:       loki-setup --dry-run            Everything incl. optional:  loki-setup --all")
    say("Game first:    loki-setup --game-only         (%s)" % ", ".join(GAME_ONLY_STEPS))
    say("Tools later:   loki-setup tools               (%s, on demand)" % ", ".join(STEP_COMMANDS["tools"]))
    say(RECOVERY_LINE)


def run_steps(ctx, steps):
    failed = 0
    total = len(steps)
    for index, step in enumerate(steps, 1):
        ctx.say("")
        ctx.say("[loki-setup] (%d/%d) %s - %s" % (index, total, step.id, step.title))
        started = time.time()
        try:
            outcome = step.func(ctx)
            if outcome is None:
                status, detail = "ok", ""
            else:
                status, detail = outcome
        except StepError as exc:
            status, detail = "fail", str(exc)
        except KeyboardInterrupt:
            raise
        except Exception as exc:  # keep going; report the crash as this step's failure
            status, detail = "fail", "%s: %s" % (type(exc).__name__, exc)
        elapsed = time.time() - started
        ctx.results.append((step.id, step.title, status, detail, elapsed))
        ctx.say("  -> %s: %s" % (STATUS_LABELS.get(status, status), detail or step.title))
        if status == "fail":
            failed += 1
    return failed


def print_summary(ctx, steps):
    ran = {item[0] for item in ctx.results}
    optional_missing = [s for s in STEPS if s.optional and s.id not in ran]
    counts = {"ok": 0, "warn": 0, "skip": 0, "fail": 0}
    ctx.say("")
    ctx.say("======================== loki-setup summary ========================")
    for step_id, _title, status, detail, elapsed in ctx.results:
        counts[status] = counts.get(status, 0) + 1
        line = "  [%-4s] %-8s %s (%.1fs)" % (status, step_id, detail, elapsed)
        ctx.say(line.rstrip())
    for step in optional_missing:
        counts["skip"] += 1
        ctx.say("  [skip] %-8s optional - run ./loki-setup %s (or --with-krawl / --all)" % (step.id, step.id))
    if getattr(ctx, "game_only", False):
        for step_id in ("engines", "badusb"):
            if step_id not in ran:
                counts["skip"] += 1
                ctx.say("  [skip] %-8s game-only - run ./loki-setup tools (engines) or ./loki-setup (full) later" % step_id)
    total_time = sum(item[4] for item in ctx.results)
    ctx.say("")
    ctx.say("Next:")
    if getattr(ctx, "game_only", False):
        ctx.say("  tools on demand: ./loki-setup tools   (capture engines + verify, any time later)")
    ctx.say("  restart Loki:   sudo systemctl restart loki.service")
    ctx.say("  logs:           sudo journalctl -u loki.service -f")
    ctx.say("  dashboard:      http://<pi-ip>:8082/   (status JSON: /api/status)")
    ctx.say("  re-run setup:   ./loki-setup   (already-installed tools are skipped)")
    ctx.say("  " + RECOVERY_LINE)
    ctx.say("")
    ctx.say(
        "[loki-setup] %d ok, %d warn, %d skipped, %d failed in %.1fs"
        % (counts["ok"], counts["warn"], counts["skip"], counts["fail"], total_time)
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser():
    parser = argparse.ArgumentParser(
        prog="loki-setup",
        description=(
            "One command after git clone: install every optional Loki tool "
            "(venv, validated config.toml, every capture engine, BadUSB gadget, "
            "systemd unit, path link) and verify them.  --game-only installs just "
            "what the game screen needs (dirs, venv, config, service, verify); "
            "'loki-setup tools' adds the capture engines on demand later."
        ),
        epilog=(
            "Steps: " + ", ".join(s.id for s in STEPS) + "\n"
            "Commands: " + ", ".join("%s (%s)" % (k, "+".join(v)) for k, v in STEP_COMMANDS.items()) + "\n"
            "Modes:\n"
            "  loki-setup               full install (every default step)\n"
            "  loki-setup --game-only   dirs, venv, config, service, verify only (no engine/badusb/krawl downloads)\n"
            "  loki-setup tools         capture engines on demand later (engines + verify)\n"
            "Run a subset by naming steps (loki-setup config engines) or --skip badusb.\n"
            "Environment: LOKI_NO_SUDO=1, LOKI_STATE_DIR, LOKI_SETUP_REPO, LOKI_SETUP_SYSROOT,\n"
            "LOKI_SETUP_UNIT_DIR, LOKI_SETUP_BIN_DIR, LOKI_SETUP_SYSTEMD_DIR, LOKI_SETUP_PYTHON,\n"
            "LOKI_MSF_TIMEOUT / LOKI_MSF_INSTALL=0 (passed through to the engine installers).\n\n"
            + RECOVERY_LINE
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "steps",
        nargs="*",
        metavar="STEP",
        help="run only these step ids, or the command 'tools' (capture engines on demand); see --list",
    )
    parser.add_argument(
        "--game-only",
        action="store_true",
        help="game screen first: run only %s (skips base, engines, badusb and the krawl deploy; "
        "use 'loki-setup tools' later for the capture engines)" % ", ".join(GAME_ONLY_STEPS),
    )
    parser.add_argument("--list", action="store_true", help="list the steps and exit")
    parser.add_argument("--dry-run", "-n", action="store_true", help="print every command and write without doing it")
    parser.add_argument("--skip", action="append", default=[], metavar="STEP[,STEP]", help="skip these step ids (repeatable)")
    parser.add_argument("--all", action="store_true", help="include optional steps (krawl)")
    parser.add_argument("--with-krawl", action="store_true", help="run the optional krawl step")
    parser.add_argument("--force", "-f", action="store_true", help="redo work that already looks done")
    parser.add_argument("--no-apt", action="store_true", help="skip apt-based work")
    parser.add_argument("--no-msf", action="store_true", help="skip the Rapid7 Metasploit installer")
    parser.add_argument("--no-sudo", action="store_true", help="never call sudo")
    parser.add_argument("--no-service", action="store_true", help="do not install or (re)start the systemd unit")
    parser.add_argument("--no-link", action="store_true", help="do not link loki-setup into the bin dir")
    parser.add_argument("--quiet", "-q", action="store_true", help="less output")
    parser.add_argument("--config", metavar="PATH", help="config.toml to validate/install (default: <repo>/config.toml)")
    parser.add_argument("--config-source", metavar="PATH", help="validated template to install over --config")
    parser.add_argument("--venv-dir", metavar="DIR", help="virtualenv directory (default: <repo>/.venv)")
    parser.add_argument("--unit-dir", metavar="DIR", help="systemd unit directory (default: /etc/systemd/system)")
    parser.add_argument("--bin-dir", metavar="DIR", help="where the loki-setup link goes (default: /usr/local/bin)")
    parser.add_argument("--repo", metavar="DIR", help="Loki checkout to set up (default: this checkout)")
    parser.add_argument("--version", action="version", version="loki-setup " + TOOL_VERSION)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.list:
        print_steps()
        return 0
    repo = Path(args.repo or os.environ.get("LOKI_SETUP_REPO") or REPO_ROOT).expanduser().resolve()
    if not repo.is_dir():
        print("loki-setup: repo directory not found: %s" % repo, file=sys.stderr)
        return 2
    try:
        steps = select_steps(args)
    except UsageError as exc:
        print("loki-setup: %s" % exc, file=sys.stderr)
        return 2
    ctx = SetupContext(args, repo)
    ctx.say("loki-setup %s - repo: %s" % (TOOL_VERSION, repo))
    if ctx.dry_run:
        ctx.say("dry run: nothing is executed, written or restarted")
    ctx.say("steps: " + ", ".join(step.id for step in steps))
    try:
        failed = run_steps(ctx, steps)
    except KeyboardInterrupt:
        ctx.say("")
        ctx.say("[loki-setup] interrupted")
        return 130
    print_summary(ctx, steps)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
