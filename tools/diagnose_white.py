#!/usr/bin/env python3
"""diagnose_white.py - why is the Loki TFT white?

Walks the path a frame takes from main.py to the panel and prints one
PASS / WARN / FAIL line per check, with the fix for anything that is not
PASS:

  config.toml parse -> Python/tomllib -> Pillow -> core-module syntax ->
  display settings -> framebuffer device + sysfs + blank state ->
  loki.service + recent journal errors -> boot guard / safe mode / last crash

Read-only: never opens the framebuffer for writing and never restarts
anything.  Exit codes: 0 = no FAIL, 1 = at least one FAIL (a likely
white-screen cause), 2 = usage error.

Usage:
  python3 tools/diagnose_white.py
  python3 tools/diagnose_white.py --json
  python3 tools/diagnose_white.py --config PATH --state-dir DIR
  python3 tools/diagnose_white.py --no-service      # skip systemctl/journal
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import loki_recovery as lr  # noqa: E402

PASS = "PASS"
WARN = "WARN"
FAIL = "FAIL"
INFO = "INFO"

CORE_MODULES = ("main.py", "loki_ui.py", "display.py", "web_ui.py", "loki_recovery.py")
DEFAULT_FB_CANDIDATES = ("/dev/fb0", "/dev/fb1")


def _check(checks, check_id, level, title, detail="", fix=""):
    checks.append({
        "id": check_id,
        "level": level,
        "title": title,
        "detail": str(detail or ""),
        "fix": str(fix or ""),
    })
    return checks[-1]


def _run_default(cmd, timeout=8):
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, (proc.stdout or ""), (proc.stderr or "")
    except Exception as exc:
        return 127, "", "%s: %s" % (type(exc).__name__, exc)


def _probe_framebuffer(path, sysfs_root="/sys/class/graphics", is_device_fn=None):
    """Describe one framebuffer candidate: exists, device?, rw, sysfs facts."""
    path = str(path)
    info = {
        "path": path,
        "exists": False,
        "device": False,
        "readable": False,
        "writable": False,
        "size": "",
        "bpp": "",
        "blank": "",
        "sysfs": False,
    }
    try:
        exists = os.path.exists(path)
    except OSError:
        exists = False
    if not exists:
        return info
    info["exists"] = True
    if is_device_fn is not None:
        try:
            info["device"] = bool(is_device_fn(path))
        except Exception:
            info["device"] = False
    else:
        try:
            info["device"] = stat.S_ISCHR(os.stat(path).st_mode)
        except OSError:
            info["device"] = False
    info["readable"] = os.access(path, os.R_OK)
    info["writable"] = os.access(path, os.W_OK)
    if info["device"]:
        sysfs = Path(sysfs_root) / Path(path).name
        if sysfs.is_dir():
            info["sysfs"] = True
            for key, name in (("size", "virtual_size"), ("bpp", "bits_per_pixel"), ("blank", "blank")):
                try:
                    info[key] = (sysfs / name).read_text(encoding="utf-8", errors="ignore").strip()
                except OSError:
                    pass
    return info


def _framebuffer_candidates(settings, env, fb_root="/dev"):
    fb_root = Path(str(fb_root or "/dev"))
    requested = str(settings.get("framebuffer_path") or "").strip()

    def remap(path):
        if path.startswith("/dev/"):
            return str(fb_root / Path(path).name)
        return path

    if requested and requested.lower() != "auto":
        return [remap(requested)]
    candidates = []
    env_fb = str(env.get("LOKI_FRAMEBUFFER", "") or "").strip()
    if env_fb:
        candidates.append(remap(env_fb))
    for path in DEFAULT_FB_CANDIDATES:
        remapped = remap(path)
        if remapped not in candidates:
            candidates.append(remapped)
    return candidates


def _check_config(checks, config_path, env):
    cfg, err, target = lr.load_config_tolerant(config_path)
    if err is None:
        _check(checks, "config", PASS, "config.toml parses", str(target))
        return cfg, target
    _check(
        checks, "config", FAIL, "config.toml does not parse", err,
        "sudo bash scripts/loki-recover.sh   (backs up the broken file and restores the last good config)",
    )
    return None, target


def _find_venv_python(repo=None):
    root = Path(repo) if repo is not None else _REPO_ROOT
    rels = ("Scripts/python.exe",) if os.name == "nt" else ("bin/python3", "bin/python")
    for rel in rels:
        candidate = root / ".venv" / rel
        if candidate.is_file():
            return candidate
    return None


def _python_imports_pillow(executable):
    try:
        completed = subprocess.run(
            [str(executable), "-c", "import PIL"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=15, check=False,
        )
        return completed.returncode == 0
    except Exception:
        return False


def _check_runtime(checks, repo=None):
    ver = sys.version_info
    if ver >= (3, 11):
        _check(checks, "python", PASS, "Python has tomllib", "Python %d.%d.%d" % (ver[0], ver[1], ver[2]))
    else:
        _check(checks, "python", FAIL, "Python is older than 3.11", "Python %d.%d" % (ver[0], ver[1]),
               "install Python 3.11+ and run Loki with it (.venv/bin/python3)")
    try:
        import PIL
        version = getattr(PIL, "__version__", "?")
        _check(checks, "pillow", PASS, "Pillow is installed", "Pillow %s" % version)
    except Exception as exc:
        venv_py = _find_venv_python(repo)
        if venv_py is not None and _python_imports_pillow(venv_py):
            _check(
                checks, "pillow", WARN,
                "this Python has no Pillow; the project .venv does",
                "%s (%s); .venv: %s" % (sys.executable, lr.exc_text(exc), venv_py),
                "run .venv/bin/python3 main.py  (main.py re-execs into .venv automatically)",
            )
        else:
            _check(checks, "pillow", FAIL, "Pillow is missing (no frame can be drawn)", lr.exc_text(exc),
                   "pip install -r requirements.txt  (use the venv Loki runs with; ./loki-setup builds it)")


def _check_launch(checks, repo, env):
    """Report the interpreter / sudo launch path (shared by sudo main.py)."""
    env = env if isinstance(env, dict) else os.environ
    venv_py = _find_venv_python(repo)
    sudo_user = str(env.get("SUDO_USER") or "").strip()
    state_override = str(env.get("LOKI_STATE_DIR") or "").strip()
    detail = "python=%s" % sys.executable
    if venv_py is not None:
        detail += "; .venv=%s" % venv_py
    else:
        detail += "; .venv=missing (run ./loki-setup)"
    if sudo_user:
        detail += "; sudo user=%s" % sudo_user
        if not state_override and not env.get("XDG_DATA_HOME") and str(env.get("HOME") or "").rstrip("/") in ("", "/root"):
            _check(
                checks, "launch", WARN,
                "running under sudo with root's HOME",
                detail,
                "main.py redirects HOME to the sudo user's state dir; or run: .venv/bin/python3 main.py",
            )
            return
    _check(checks, "launch", PASS, "launch interpreter", detail)


def _check_syntax(checks, repo):
    bad = []
    seen = False
    for name in CORE_MODULES:
        path = Path(repo) / name
        if not path.is_file():
            continue
        seen = True
        try:
            source = path.read_text(encoding="utf-8")
            compile(source, str(path), "exec")
        except Exception as exc:
            bad.append("%s: %s" % (name, lr.exc_text(exc)))
    if not seen:
        _check(checks, "syntax", WARN, "core modules not found next to the tool", str(repo))
    elif bad:
        _check(checks, "syntax", FAIL, "a core module has a syntax error", "; ".join(bad)[:300],
               "re-pull the repo (./update.sh) or fix the file")
    else:
        _check(checks, "syntax", PASS, "core modules compile", ", ".join(CORE_MODULES))


def _check_display_settings(checks, cfg):
    settings = lr.display_settings(cfg) if isinstance(cfg, dict) else lr.display_settings(None)
    ui = cfg.get("ui") if isinstance(cfg, dict) else None
    panel = ui.get("display") if isinstance(ui, dict) else None
    width, height = settings.get("width"), settings.get("height")
    detail = "%sx%s %s framebuffer_path=%s window=%s" % (
        width, height, settings.get("pixel_format"), settings.get("framebuffer_path"),
        bool(settings.get("window")),
    )
    level = PASS
    fix = ""
    if isinstance(panel, dict) and panel.get("enabled") is False:
        level = WARN
        fix = "set [ui.display] enabled = true if the panel should be used"
    _check(checks, "display", level, "display settings", detail, fix)

    if isinstance(cfg, dict):
        plugins = cfg.get("plugins") if isinstance(cfg.get("plugins"), dict) else {}
        display_cfg = plugins.get("display") if isinstance(plugins.get("display"), dict) else {}
        scene = display_cfg.get("scene", "theme")
        pages = display_cfg.get("pages")
        notes = []
        if str(scene) not in ("theme", "dragon", "both", "rotate"):
            notes.append("unknown scene %r" % (scene,))
        if isinstance(pages, (list, tuple)) and not pages:
            notes.append("pages is empty")
        try:
            rotate = float(display_cfg.get("rotate_seconds", 0) or 0)
        except (TypeError, ValueError):
            rotate = -1.0
        if rotate < 0:
            notes.append("rotate_seconds is not a number")
        if notes:
            _check(checks, "ui-config", WARN, "screen settings look off", "; ".join(notes),
                   "use scene = \"both\" and pages = [\"scene\", \"brain\", \"tools\", \"krawl\"]")
        else:
            _check(checks, "ui-config", PASS, "screen settings",
                   "scene=%s pages=%s rotate_seconds=%s" % (scene, pages, rotate))
    return settings


def _check_framebuffer(checks, settings, env, fb_root, sysfs_root, is_device_fn):
    window = bool(settings.get("window"))
    candidates = _framebuffer_candidates(settings, env, fb_root)
    probes = [_probe_framebuffer(path, sysfs_root, is_device_fn) for path in candidates]
    existing = [p for p in probes if p["exists"]]
    if not existing:
        if window:
            _check(checks, "framebuffer", WARN, "no framebuffer device - preview window mode",
                   "tried: %s (window = true)" % ", ".join(candidates),
                   "on the Pi the TFT driver (fbcp-ili9341 / ILI9486 overlay) must create /dev/fb0")
        else:
            _check(checks, "framebuffer", FAIL, "no framebuffer device and window = false",
                   "tried: %s" % ", ".join(candidates),
                   "check the TFT driver/overlay (fbcp-ili9341, /dev/fb0) or set [plugins.display] window = true on a desktop")
        return probes
    usable = False
    for probe in existing:
        path = probe["path"]
        kind = "char device" if probe["device"] else "regular file"
        facts = []
        if probe["size"]:
            facts.append("size %s" % probe["size"])
        if probe["bpp"]:
            facts.append("%s bpp" % probe["bpp"])
        if probe["blank"] != "":
            facts.append("blank=%s" % probe["blank"])
        if not probe["writable"]:
            _check(checks, "framebuffer", WARN, "framebuffer is not writable", "%s (%s)" % (path, kind),
                   "run Loki as root (loki.service) or fix permissions on %s" % path)
            continue
        if probe["blank"] not in ("", "0"):
            _check(checks, "framebuffer", WARN, "framebuffer is blanked", "%s blank=%s" % (path, probe["blank"]),
                   "echo 0 | sudo tee /sys/class/graphics/%s/blank" % Path(path).name)
            usable = True
            continue
        usable = True
        _check(checks, "framebuffer", PASS, "framebuffer is usable",
               "%s (%s%s)" % (path, kind, (", " + ", ".join(facts)) if facts else ""))
    if not usable and not window:
        _check(checks, "framebuffer", FAIL, "no usable framebuffer", ", ".join(candidates),
               "sudo systemctl restart loki.service, then check: sudo journalctl -u loki.service -n 40")
    return probes


def _check_service(checks, service, use_service, run, systemd_available):
    if not use_service:
        _check(checks, "service", INFO, "service check skipped", "--no-service")
        return
    if systemd_available is None:
        systemd_available = bool(shutil.which("systemctl")) and Path("/run/systemd/system").is_dir()
    if not systemd_available:
        _check(checks, "service", WARN, "systemd not available here - service check skipped",
               "start Loki by hand: python3 main.py")
        return
    rc, out, err = run(["systemctl", "is-active", service])
    state = (out or err or "").strip().splitlines()
    state_text = state[0] if state else "unknown"
    if rc == 0 and state_text == "active":
        _check(checks, "service", PASS, "%s is active" % service, state_text)
        jrc, jout, jerr = run(["journalctl", "-u", service, "-n", "30", "--no-pager"])
        text = (jout or "") + (jerr or "")
        bad = [ln.strip() for ln in text.splitlines()
               if "Traceback" in ln or " ERROR " in ln or ln.strip().startswith("ERROR")
               or "Unhandled exception" in ln or "crashed" in ln.lower()]
        if bad:
            _check(checks, "service", WARN, "recent error in the journal", bad[-1][:240],
                   "sudo journalctl -u %s -n 60 --no-pager" % service)
        else:
            _check(checks, "service", PASS, "journal clean (last 30 lines)",
                   "" if jrc == 0 else "journalctl rc=%s" % jrc)
    else:
        _check(checks, "service", FAIL, "%s is not active" % service, state_text,
               "sudo systemctl restart %s; sudo journalctl -u %s -n 40 --no-pager" % (service, service))


def _check_guard(checks, directory):
    flag = lr.read_safe_flag(directory)
    guard = lr.load_guard(directory)
    last = lr.read_last_error(directory)
    failures = lr._as_int(guard.get("failures"), 0)
    max_failures = lr._env_int("LOKI_MAX_FAILURES", lr.DEFAULT_MAX_FAILURES)
    if flag:
        _check(checks, "safe-mode", WARN, "safe mode is armed",
               "reason=%s%s" % (flag.get("reason", "manual"),
                                (" error=" + str(flag.get("error"))) if flag.get("error") else ""),
               "fix the cause, then: sudo bash scripts/loki-recover.sh --exit-safe")
    else:
        _check(checks, "safe-mode", PASS, "safe mode is off", "")
    if failures >= max_failures:
        _check(checks, "boot-guard", WARN, "crash limit reached",
               "%d crash boots in a row (limit %d)" % (failures, max_failures),
               "sudo bash scripts/loki-recover.sh   (clears the counter after the checks pass)")
    elif failures > 0:
        _check(checks, "boot-guard", WARN, "recent crash boots",
               "%d crash boots in a row" % failures,
               "sudo bash scripts/loki-recover.sh --logs")
    else:
        _check(checks, "boot-guard", PASS, "boot guard clean", "boots=%s failures=0" % guard.get("boots", 0))
    if last:
        _check(checks, "last-error", WARN, "last recorded error",
               "%s [%s] %s" % (last.get("when", "?"), last.get("source", "?"), last.get("error", "")),
               "sudo bash scripts/loki-recover.sh --logs")
    else:
        _check(checks, "last-error", PASS, "no recorded crash", "")


def collect(config_path=None, state_dir=None, service="loki.service", use_service=True,
            fb_root="/dev", sysfs_root="/sys/class/graphics", run=None, env=None,
            systemd_available=None, is_device_fn=None, repo=None, max_checks=None):
    """Run every white-screen check and return a JSON-safe report."""
    env = os.environ if env is None else env
    repo = Path(repo) if repo is not None else _REPO_ROOT
    directory = Path(state_dir) if state_dir else lr.state_dir(env)
    if config_path:
        cfg_arg = Path(str(config_path))
    elif str(env.get("LOKI_CONFIG_PATH") or "").strip():
        cfg_arg = Path(str(env.get("LOKI_CONFIG_PATH"))).expanduser()
    else:
        cfg_arg = repo / "config.toml"
    checks = []
    cfg, target = _check_config(checks, cfg_arg, env)
    _check_runtime(checks, repo)
    _check_launch(checks, repo, env)
    _check_syntax(checks, repo)
    settings = _check_display_settings(checks, cfg)
    _check_framebuffer(checks, settings, env, fb_root, sysfs_root, is_device_fn)
    _check_service(checks, service, use_service, run or _run_default, systemd_available)
    _check_guard(checks, directory)

    fails = [c for c in checks if c["level"] == FAIL]
    warns = [c for c in checks if c["level"] == WARN]
    ok = not fails
    if ok:
        verdict = "No white-screen blocker found."
        if warns:
            verdict += " %d warning(s) - see the WARN lines above." % len(warns)
    else:
        verdict = "%d blocker(s): %s" % (len(fails), "; ".join(c["title"] for c in fails))
    return {
        "config": str(target),
        "state_dir": str(directory),
        "repo": str(repo),
        "checks": checks,
        "fail": len(fails),
        "warn": len(warns),
        "ok": ok,
        "verdict": verdict,
    }


def format_report(report):
    lines = []
    lines.append("Loki white-screen diagnosis")
    lines.append("  config   : %s" % report.get("config"))
    lines.append("  state dir: %s" % report.get("state_dir"))
    for check in report.get("checks", []):
        head = "  [%-4s] %-11s %s" % (check["level"], check["id"], check["title"])
        if check["detail"]:
            head += " - " + check["detail"]
        lines.append(head)
        if check.get("fix"):
            lines.append("         fix: %s" % check["fix"])
    lines.append("RESULT: %s" % report.get("verdict", ""))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="diagnose_white.py",
        description="Why is the Loki TFT white? Read-only checklist with fixes.",
    )
    parser.add_argument("--json", action="store_true", help="machine-readable report")
    parser.add_argument("--config", default=None, help="config.toml path (default: LOKI_CONFIG_PATH or repo config.toml)")
    parser.add_argument("--state-dir", default=None, help="state directory (default: LOKI_STATE_DIR or ~/.local/share/loki)")
    parser.add_argument("--service", default="loki.service", help="systemd unit name")
    parser.add_argument("--no-service", action="store_true", help="skip systemctl/journal checks")
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    report = collect(
        config_path=args.config,
        state_dir=args.state_dir,
        service=args.service,
        use_service=not args.no_service,
    )
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True, default=str))
    else:
        print(format_report(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
