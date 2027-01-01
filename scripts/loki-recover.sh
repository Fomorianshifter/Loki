#!/bin/bash
# loki-recover.sh - recover Loki from a white screen / crash loop.
#
# Run on the Pi (over SSH) or from a checkout:
#     sudo bash scripts/loki-recover.sh             # diagnose + repair + restart
#     sudo bash scripts/loki-recover.sh --check     # read-only report, exit 1 if unhealthy
#     sudo bash scripts/loki-recover.sh --safe      # boot into SAFE MODE (diagnostic screen)
#     sudo bash scripts/loki-recover.sh --exit-safe # leave safe mode, resume normal boot
#     sudo bash scripts/loki-recover.sh --logs      # last crash report + journal tail
#     bash scripts/loki-recover.sh --screen "hi"    # paint a message on the TFT now
#
# What the default run does:
#   1. validates config.toml (TOML parse); if broken, backs it up to
#      <state>/config-backups/ and restores the last good copy / git HEAD;
#   2. checks the Python interpreter, Pillow, tomllib and syntax of the core
#      modules (.venv is preferred; missing Pillow is pip-installed if possible);
#   3. reads the boot guard (consecutive crashes) and last error report;
#   4. when the checks pass: clears safe mode + the crash counter so the next
#      boot is a normal one (use --safe to stay in safe mode instead);
#   5. restarts loki.service (unless --no-restart), waits, checks it is active
#      and prints the journal tail; if it cannot start, paints the reason on
#      the TFT so the screen is never left white.
#
# Exit codes: 0 = healthy/recovered, 1 = a problem remains, 2 = usage error.
#
# Environment: LOKI_DIR, LOKI_SERVICE, LOKI_STATE_DIR, LOKI_CONFIG_PATH,
#              LOKI_WAIT_SECONDS (restart settle time, default 5).

set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOKI_DIR="${LOKI_DIR:-$(cd "$SCRIPT_DIR/.." && pwd)}"
SERVICE="${LOKI_SERVICE:-loki.service}"
CONFIG="${LOKI_CONFIG_PATH:-$LOKI_DIR/config.toml}"
WAIT_SECONDS="${LOKI_WAIT_SECONDS:-5}"
RECOVERY_PY="$LOKI_DIR/loki_recovery.py"

MODE="repair"          # repair | check
DO_SAFE=0
DO_EXIT_SAFE=0
DO_FIX_CONFIG=0
DO_RESET_STATE=0
DO_RESTART=1
DO_LOGS=0
DO_SCREEN=""
DO_SCREEN_SET=0
DO_SCREEN_LAST=0

PROBLEMS=0
NOTES=""

say()  { printf '[recover] %s\n' "$*"; }
warn() { printf '[recover] WARN: %s\n' "$*" >&2; }
fail() { printf '[recover] FAIL: %s\n' "$*" >&2; }
problem() { PROBLEMS=$((PROBLEMS + 1)); warn "$*"; }

usage() {
    sed -n '2,27p' "$0" 2>/dev/null | sed 's/^# \{0,1\}//' || cat <<'USAGE'
Usage: tools/loki_recover.sh [--check] [--safe] [--exit-safe] [--fix-config]
                             [--reset-state] [--no-restart] [--logs]
                             [--screen TEXT | --screen-last] [--help]
USAGE
}

# ---------------------------------------------------------------------------
# Arguments
# ---------------------------------------------------------------------------
while [ $# -gt 0 ]; do
    case "$1" in
        --check) MODE="check" ;;
        --safe|--enter-safe) DO_SAFE=1 ;;
        --exit-safe|--exit-safe-mode) DO_EXIT_SAFE=1 ;;
        --fix-config) DO_FIX_CONFIG=1 ;;
        --reset-state) DO_RESET_STATE=1 ;;
        --no-restart) DO_RESTART=0 ;;
        --logs) DO_LOGS=1 ;;
        --screen) DO_SCREEN_SET=1; DO_SCREEN="${2:-}"; [ $# -ge 2 ] && shift ;;
        --screen-last) DO_SCREEN_LAST=1 ;;
        -h|--help) usage; exit 0 ;;
        *) printf '[recover] unknown option: %s\n' "$1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

if [ "$MODE" = "check" ]; then
    DO_RESTART=0
fi

# ---------------------------------------------------------------------------
# Interpreter + helpers
# ---------------------------------------------------------------------------
PY="${LOKI_PYTHON:-}"
if [ -z "$PY" ] && [ -x "$LOKI_DIR/.venv/bin/python3" ]; then
    PY="$LOKI_DIR/.venv/bin/python3"
fi
if [ -z "$PY" ]; then
    # Prefer python3, but fall back to python: on Windows/git-bash a
    # python3 alias can be a non-runnable Store stub.
    for _cand in python3 python; do
        _p="$(command -v "$_cand" 2>/dev/null || true)"
        if [ -n "$_p" ] && "$_p" -c 'import sys' >/dev/null 2>&1; then
            PY="$_p"
            break
        fi
    done
fi
if [ -z "$PY" ] || ! "$PY" -c 'import sys' >/dev/null 2>&1; then
    PY=""
    say "no python3 interpreter found - Loki cannot run until Python is installed"
    PROBLEMS=$((PROBLEMS + 1))
fi

have_python() { [ -n "$PY" ] && "$PY" -c 'import sys' >/dev/null 2>&1; }

HAVE_SYSTEMD=0
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    HAVE_SYSTEMD=1
fi
SUDO=()
if [ "$(id -u 2>/dev/null || echo 1)" != "0" ] && command -v sudo >/dev/null 2>&1; then
    SUDO=(sudo)
fi

state_candidates() {
    [ -n "${LOKI_STATE_DIR:-}" ] && printf '%s\n' "$LOKI_STATE_DIR"
    [ -n "${XDG_DATA_HOME:-}" ] && printf '%s\n' "$XDG_DATA_HOME/loki"
    [ -n "${HOME:-}" ] && printf '%s\n' "$HOME/.local/share/loki"
    printf '%s\n' "/root/.local/share/loki"
    if [ -n "${SUDO_USER:-}" ]; then
        h="$(getent passwd "$SUDO_USER" 2>/dev/null | cut -d: -f6 || true)"
        [ -n "$h" ] && printf '%s\n' "$h/.local/share/loki"
    fi
    for h in /home/*; do
        [ -d "$h" ] && printf '%s\n' "$h/.local/share/loki"
    done
}

resolve_state_dir() {
    if [ -n "${LOKI_STATE_DIR:-}" ]; then
        printf '%s\n' "$LOKI_STATE_DIR"
        return 0
    fi
    local d
    while IFS= read -r d; do
        [ -n "$d" ] || continue
        if [ -f "$d/boot.json" ] || [ -f "$d/safe_mode.json" ] || [ -f "$d/last_error.json" ]; then
            printf '%s\n' "$d"
            return 0
        fi
    done < <(state_candidates)
    printf '%s/loki\n' "${XDG_DATA_HOME:-$HOME/.local/share}"
}

STATE_DIR="$(resolve_state_dir)"
export LOKI_STATE_DIR="$STATE_DIR"
BOOT_JSON="$STATE_DIR/boot.json"
SAFE_FLAG="$STATE_DIR/safe_mode.json"
LAST_ERROR="$STATE_DIR/last_error.json"
BACKUP_DIR="$STATE_DIR/config-backups"

recovery_py() {
    # Run loki_recovery.py when present; quietly fail otherwise.
    [ -f "$RECOVERY_PY" ] || return 127
    have_python || return 127
    LOKI_STATE_DIR="$STATE_DIR" "$PY" "$RECOVERY_PY" "$@"
}

json_get() {
    # json_get FILE KEY [DEFAULT]
    have_python || { printf '%s' "${3:-}"; return 0; }
    "$PY" - "$1" "$2" "${3:-}" <<'PYEOF'
import json
import sys
try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        data = json.load(handle)
    value = data.get(sys.argv[2], sys.argv[3])
    print("" if value is None else value)
except Exception:
    print(sys.argv[3])
PYEOF
}

# ---------------------------------------------------------------------------
# Config validation / repair
# ---------------------------------------------------------------------------
config_check() {
    # prints nothing on success; prints the reason and returns 1 on failure.
    have_python || { echo "no python interpreter"; return 1; }
    "$PY" - "$CONFIG" <<'PYEOF'
import sys
try:
    import tomllib
except Exception as exc:
    print("tomllib unavailable: %s" % exc)
    sys.exit(1)
path = sys.argv[1]
try:
    with open(path, "rb") as handle:
        tomllib.load(handle)
except FileNotFoundError:
    print("config not found: %s" % path)
    sys.exit(1)
except Exception as exc:
    print("%s: %s" % (type(exc).__name__, exc))
    sys.exit(1)
PYEOF
}

backup_path() {
    # Broken copies get their own prefix so restore_config never picks them.
    local stamp
    stamp="$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$BACKUP_DIR" 2>/dev/null || true
    printf '%s/broken-config.toml.%s.bak\n' "$BACKUP_DIR" "$stamp"
}

restore_config() {
    # Try valid backups newest-first, then git HEAD, then a stock config file.
    local backup source tmp
    tmp="${CONFIG}.restore.$$"
    while IFS= read -r backup; do
        [ -n "$backup" ] || continue
        [ -f "$backup" ] || continue
        cp "$backup" "$tmp" 2>/dev/null || continue
        if [ -s "$tmp" ] && CONFIG="$tmp" config_check >/dev/null 2>&1; then
            mv "$tmp" "$CONFIG" && say "restored config from backup: $backup"
            return 0
        fi
        rm -f "$tmp"
    done < <(ls -1t "$BACKUP_DIR"/config.toml.*.bak "$BACKUP_DIR"/config.toml.bak "$BACKUP_DIR"/config.toml.bak2 2>/dev/null || true)
    if [ -d "$LOKI_DIR/.git" ] && command -v git >/dev/null 2>&1; then
        if git -C "$LOKI_DIR" show HEAD:config.toml > "$tmp" 2>/dev/null && [ -s "$tmp" ] && CONFIG="$tmp" config_check >/dev/null 2>&1; then
            mv "$tmp" "$CONFIG" && say "restored config.toml from git HEAD (old stock config - run update.sh/setup to refresh it)"
            return 0
        fi
        rm -f "$tmp"
    fi
    for source in "$LOKI_DIR/config.example.toml" "$LOKI_DIR/config.sample.toml"; do
        if [ -f "$source" ] && CONFIG="$source" config_check >/dev/null 2>&1; then
            cp "$source" "$CONFIG" && say "restored config from $source"
            return 0
        fi
    done
    return 1
}

fix_config_if_broken() {
    local reason
    if reason="$(config_check 2>&1)"; then
        say "config: OK ($CONFIG)"
        return 0
    fi
    warn "config: BROKEN - $reason"
    if [ "$MODE" = "check" ]; then
        problem "config.toml is broken: $reason"
        return 1
    fi
    if [ -f "$CONFIG" ]; then
        local backup
        backup="$(backup_path)"
        if cp "$CONFIG" "$backup" 2>/dev/null; then
            say "backed up broken config to $backup"
        fi
    fi
    if restore_config && config_check >/dev/null 2>&1; then
        say "config: repaired"
        return 0
    fi
    problem "config.toml is broken and no backup/stock copy could be restored: $reason"
    return 1
}

# ---------------------------------------------------------------------------
# Python env checks
# ---------------------------------------------------------------------------
check_python_env() {
    if ! have_python; then
        problem "python interpreter is not runnable ($PY)"
        return 1
    fi
    local ver
    ver="$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo "?")"
    say "python: $PY ($ver)"
    if ! "$PY" -c 'import tomllib' >/dev/null 2>&1; then
        problem "python $ver has no tomllib (needs Python 3.11+)"
    fi
    if ! "$PY" -c 'import PIL' >/dev/null 2>&1; then
        warn "Pillow is missing ($PY -c 'import PIL' failed) - every frame would fail"
        if [ "$MODE" != "check" ] && [ -f "$LOKI_DIR/requirements.txt" ]; then
            say "installing requirements.txt with $PY ..."
            if command -v timeout >/dev/null 2>&1; then
                timeout 180 "$PY" -m pip install -q -r "$LOKI_DIR/requirements.txt" >/dev/null 2>&1 || true
            else
                "$PY" -m pip install -q -r "$LOKI_DIR/requirements.txt" >/dev/null 2>&1 || true
            fi
            if "$PY" -c 'import PIL' >/dev/null 2>&1; then
                say "Pillow installed"
            fi
        fi
        if ! "$PY" -c 'import PIL' >/dev/null 2>&1; then
            problem "Pillow is not installed for $PY (pip install -r requirements.txt)"
        fi
    else
        say "Pillow: OK"
    fi
    # Syntax check of the entry points that must import for a frame to appear.
    local f bad=0
    for f in main.py loki_ui.py display.py web_ui.py loki_recovery.py; do
        [ -f "$LOKI_DIR/$f" ] || continue
        if ! "$PY" -m py_compile "$LOKI_DIR/$f" >/dev/null 2>&1; then
            warn "syntax error in $f"
            bad=1
        fi
    done
    if [ "$bad" -ne 0 ]; then
        problem "a core module fails to compile - pull/checkout the code again (update.sh or git status)"
    else
        say "syntax: core modules compile"
    fi
    return 0
}

# ---------------------------------------------------------------------------
# Boot guard / safe mode / last error
# ---------------------------------------------------------------------------
show_state() {
    local failures safe_reason safe_error last_error last_when
    failures="$(json_get "$BOOT_JSON" failures 0)"
    last_error="$(json_get "$LAST_ERROR" error "")"
    last_when="$(json_get "$LAST_ERROR" when "")"
    if [ -f "$SAFE_FLAG" ]; then
        safe_reason="$(json_get "$SAFE_FLAG" reason manual)"
        safe_error="$(json_get "$SAFE_FLAG" error "")"
        warn "safe mode: ARMED (reason: $safe_reason)${safe_error:+ - $safe_error}"
    else
        say "safe mode: off"
    fi
    say "boot guard: consecutive crash boots: $failures"
    if [ -n "$last_error" ]; then
        say "last error: $last_when - $last_error"
    else
        say "last error: none recorded"
    fi
}

check_guard() {
    local failures
    failures="$(json_get "$BOOT_JSON" failures 0)"
    failures="${failures:-0}"
    case "$failures" in ''|*[!0-9]*) failures=0 ;; esac
    if [ -f "$SAFE_FLAG" ]; then
        if [ "$MODE" = "check" ]; then
            problem "safe mode flag is set ($SAFE_FLAG) - Loki is showing the safe-mode screen, not the normal UI"
        fi
    fi
    if [ "$failures" -ge 3 ]; then
        if [ "$MODE" = "check" ]; then
            problem "Loki crashed $failures boots in a row - the next boot arms safe mode automatically"
        fi
    fi
}

clear_safe_state() {
    local rc=0
    # Nothing to clear (and do not create a fresh boot.json just for this).
    if [ ! -f "$SAFE_FLAG" ] && [ ! -f "$BOOT_JSON" ]; then
        return 0
    fi
    if [ -f "$RECOVERY_PY" ] && have_python; then
        recovery_py --exit-safe-mode >/dev/null 2>&1 || rc=1
    fi
    rm -f "$SAFE_FLAG" 2>/dev/null || true
    if have_python && [ -f "$BOOT_JSON" ]; then
        "$PY" - "$BOOT_JSON" <<'PYEOF' >/dev/null 2>&1 || true
import json, sys, time
path = sys.argv[1]
try:
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
except Exception:
    data = {}
data["failures"] = 0
data["safe_mode"] = False
data["updated"] = time.time()
with open(path, "w", encoding="utf-8") as handle:
    json.dump(data, handle, indent=2, sort_keys=True)
PYEOF
    fi
    return "$rc"
}

arm_safe_mode() {
    if [ -f "$RECOVERY_PY" ] && have_python && recovery_py --enter-safe-mode --reason manual --state-dir "$STATE_DIR" >/dev/null 2>&1; then
        say "safe mode armed: $SAFE_FLAG"
        return 0
    fi
    mkdir -p "$STATE_DIR" 2>/dev/null || true
    printf '{"reason": "manual", "when": "%s"}\n' "$(date '+%Y-%m-%d %H:%M:%S')" > "$SAFE_FLAG" 2>/dev/null || true
    if [ -f "$SAFE_FLAG" ]; then
        say "safe mode armed: $SAFE_FLAG"
        return 0
    fi
    problem "could not write the safe mode flag: $SAFE_FLAG"
    return 1
}

reset_state_files() {
    local stamp dest f
    stamp="$(date +%Y%m%d-%H%M%S)"
    dest="$STATE_DIR/reset-$stamp"
    mkdir -p "$dest" 2>/dev/null || true
    for f in boot.json safe_mode.json last_error.json recovery.log; do
        if [ -f "$STATE_DIR/$f" ]; then
            mv "$STATE_DIR/$f" "$dest/$f" 2>/dev/null && say "moved $f to $dest/"
        fi
    done
    rm -f "$SAFE_FLAG" 2>/dev/null || true
    return 0
}

# ---------------------------------------------------------------------------
# Service / screen
# ---------------------------------------------------------------------------
paint_screen() {
    local text="$1"
    if [ -f "$RECOVERY_PY" ] && have_python; then
        LOKI_STATE_DIR="$STATE_DIR" "$PY" "$RECOVERY_PY" --paint "$text" --config "$CONFIG" >/dev/null 2>&1 && return 0
    fi
    return 1
}

paint_last_error() {
    if [ -f "$RECOVERY_PY" ] && have_python; then
        LOKI_STATE_DIR="$STATE_DIR" "$PY" "$RECOVERY_PY" --paint-last --config "$CONFIG" >/dev/null 2>&1 && return 0
    fi
    return 1
}

service_active() {
    [ "$HAVE_SYSTEMD" -eq 1 ] || return 2
    "${SUDO[@]}" systemctl is-active --quiet "$SERVICE" 2>/dev/null
}

restart_service() {
    if [ "$HAVE_SYSTEMD" -ne 1 ]; then
        say "systemd not available here - start Loki by hand: $PY $LOKI_DIR/main.py"
        return 0
    fi
    say "restarting $SERVICE ..."
    "${SUDO[@]}" systemctl restart "$SERVICE" 2>/dev/null || true
    local waited=0 step=1
    while [ "$waited" -lt "$WAIT_SECONDS" ]; do
        sleep "$step" 2>/dev/null || sleep 1
        waited=$((waited + step))
    done
    if "${SUDO[@]}" systemctl is-active --quiet "$SERVICE" 2>/dev/null; then
        say "$SERVICE is active"
        if command -v journalctl >/dev/null 2>&1; then
            "${SUDO[@]}" journalctl -u "$SERVICE" -n 12 --no-pager 2>/dev/null | sed 's/^/    /' || true
        fi
        # Did the service crash again right after the restart?
        if [ -f "$LAST_ERROR" ]; then
            local err_time now_s delta
            err_time="$(json_get "$LAST_ERROR" time 0)"
            now_s="$(date +%s)"
            delta="$("$PY" -c 'import sys; 
try:
    print(int(float(sys.argv[2]) - float(sys.argv[1])))
except Exception:
    print(999)' "$err_time" "$now_s" 2>/dev/null || echo 999)"
            if [ "${delta:-999}" -ge 0 ] 2>/dev/null && [ "${delta:-999}" -le "${WAIT_SECONDS}" ]; then
                problem "Loki wrote a new crash report right after restart: $(json_get "$LAST_ERROR" error "")"
                paint_last_error || true
            fi
        fi
        return 0
    fi
    warn "$SERVICE is NOT active after restart"
    if command -v journalctl >/dev/null 2>&1; then
        "${SUDO[@]}" journalctl -u "$SERVICE" -n 25 --no-pager 2>/dev/null | sed 's/^/    /' || true
    fi
    problem "$SERVICE failed to start - see the journal lines above"
    paint_screen "loki.service failed to start - sudo journalctl -u loki.service -n 40" || true
    return 1
}

print_logs() {
    say "state dir: $STATE_DIR"
    if [ -f "$RECOVERY_PY" ] && have_python; then
        recovery_py --status 2>/dev/null || true
    else
        show_state
    fi
    if [ -f "$LAST_ERROR" ]; then
        say "---- last_error.json ----"
        cat "$LAST_ERROR" 2>/dev/null || true
        printf '\n'
    fi
    if [ -f "$STATE_DIR/recovery.log" ]; then
        say "---- recovery.log (last 15) ----"
        tail -n 15 "$STATE_DIR/recovery.log" 2>/dev/null || true
    fi
    if [ "$HAVE_SYSTEMD" -eq 1 ] && command -v journalctl >/dev/null 2>&1; then
        say "---- journalctl -u $SERVICE (last 40) ----"
        "${SUDO[@]}" journalctl -u "$SERVICE" -n 40 --no-pager 2>/dev/null || true
    fi
}

# ---------------------------------------------------------------------------
# Main flow
# ---------------------------------------------------------------------------
say "Loki recovery - repo $LOKI_DIR"
say "state dir: $STATE_DIR"

if [ "$DO_LOGS" -eq 1 ]; then
    print_logs
    exit 0
fi

if [ "$DO_SCREEN_SET" -eq 1 ] || [ "$DO_SCREEN_LAST" -eq 1 ]; then
    if [ "$DO_SCREEN_LAST" -eq 1 ]; then
        if paint_last_error; then
            say "painted last error on the TFT"
            exit 0
        fi
        fail "could not paint the last error (no framebuffer / Pillow?)"
        exit 1
    fi
    if paint_screen "$DO_SCREEN"; then
        say "painted on the TFT: $DO_SCREEN"
        exit 0
    fi
    fail "could not paint on the TFT (no framebuffer / Pillow?)"
    exit 1
fi

# --reset-state moves the guard files away before anything else reads them.
if [ "$DO_RESET_STATE" -eq 1 ]; then
    if [ "$MODE" = "check" ]; then
        warn "--reset-state ignored in --check mode"
    else
        reset_state_files
        say "runtime guard state reset (states of plugins are untouched)"
    fi
fi

# 1. config
fix_config_if_broken || true
CONFIG_OK=0
config_check >/dev/null 2>&1 && CONFIG_OK=1

# 2. python / Pillow / syntax
check_python_env || true

# 3. guard state
show_state
check_guard || true

# 4. repair actions (not in --check)
if [ "$MODE" != "check" ]; then
    if [ "$DO_SAFE" -eq 1 ]; then
        arm_safe_mode || true
    elif [ "$CONFIG_OK" -eq 1 ] && [ "$PROBLEMS" -eq 0 ]; then
        clear_safe_state || true
        say "safe mode cleared, crash counter reset - next boot is a normal boot"
    else
        warn "not clearing safe mode while problems remain (fix them first)"
    fi
fi

# 5. restart + verify
if [ "$MODE" != "check" ] && [ "$DO_RESTART" -eq 1 ] && [ "$DO_SAFE" -eq 0 ]; then
    restart_service || true
elif [ "$MODE" = "check" ]; then
    if [ "$HAVE_SYSTEMD" -eq 1 ]; then
        if service_active; then
            say "service: $SERVICE is active"
        else
            problem "$SERVICE is not active"
        fi
    else
        say "service: systemd not available here (check skipped)"
    fi
fi

if [ "$MODE" = "check" ]; then
    if [ "$PROBLEMS" -eq 0 ]; then
        say "RESULT: OK - no problems found"
        exit 0
    fi
    say "RESULT: $PROBLEMS problem(s) found"
    exit 1
fi

if [ "$PROBLEMS" -eq 0 ]; then
    say "RESULT: recovered - no problems remaining"
    exit 0
fi
say "RESULT: $PROBLEMS problem(s) still need attention"
exit 1
