#!/usr/bin/env bash
# Provision every capture engine Loki knows about, then hand over to
# tools/preflight.py for verification + the JSON report.
#
# Runs from systemd ExecStartPre on every Pi boot, and by hand.
#
# Usage:
#   bash tools/provision_engines.sh [--quiet|-q] [--force|-f]
#                                   [--no-apt] [--no-git] [--no-pip] [--report PATH]
#   bash tools/provision_engines.sh            # install what is missing
#   bash tools/provision_engines.sh --quiet    # one summary line (systemd)
#   bash tools/provision_engines.sh --force    # redo apt / git / pip anyway
#
# Idempotent and offline-safe: apt packages already installed are skipped,
# git repos already cloned are pulled (or kept), pip packages already
# satisfied are no-ops, and every step tolerates failure. The script always
# exits 0 so a missing tool can never block Loki from starting; anything
# absent is recorded with its fallback in ~/.local/share/loki/preflight.json.
#
# apt fallback: Debian 13 (trixie) no longer packages kismet, so when apt has
# no kismet candidate this adds Kismet's own apt repo for the running release
# codename (https://www.kismetwireless.net/packages/) and retries the install.
#
# Tunables (environment):
#   LOKI_OPT_DIR    where wifite2 / airgeddon are cloned   (default /opt)
#   LOKI_BIN_DIR    where the wifite/airgeddon links go    (default /usr/local/bin)
#   LOKI_STATE_DIR  stamp + report directory               (default ~/.local/share/loki)
#   LOKI_PYTHON     system python for pip --user/preflight  (default python3)
#   LOKI_NO_SUDO=1  never call sudo (tests, rootless setups)
#   LOKI_APT_KEYRING_DIR / LOKI_APT_SOURCES_DIR  where the kismet key + list go
#                   (default /usr/share/keyrings, /etc/apt/sources.list.d)
#   LOKI_OS_CODENAME / LOKI_OS_RELEASE  override the Debian codename lookup
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

OPT_DIR="${LOKI_OPT_DIR:-/opt}"
BIN_DIR="${LOKI_BIN_DIR:-/usr/local/bin}"
STATE_DIR="${LOKI_STATE_DIR:-}"
if [ -z "$STATE_DIR" ]; then
  # systemd system services run without HOME, so fall back to the passwd entry.
  _home="${HOME:-}"
  if [ -z "$_home" ] && command -v getent >/dev/null 2>&1; then
    _home="$(getent passwd "$(id -u 2>/dev/null || echo 0)" 2>/dev/null | cut -d: -f6)"
  fi
  [ -n "$_home" ] || _home="/root"
  STATE_DIR="$_home/.local/share/loki"
fi
REPORT="${LOKI_PREFLIGHT_REPORT:-$STATE_DIR/preflight.json}"
STAMP="$STATE_DIR/provision.stamp"
STAMP_RETRY_MINUTES=60
KEYRING_DIR="${LOKI_APT_KEYRING_DIR:-/usr/share/keyrings}"
SOURCES_DIR="${LOKI_APT_SOURCES_DIR:-/etc/apt/sources.list.d}"
OS_RELEASE="${LOKI_OS_RELEASE:-/etc/os-release}"
KISMET_REPO_BASE="https://www.kismetwireless.net/repos/apt/release"
KISMET_KEY_URL="https://www.kismetwireless.net/repos/kismet-release.gpg.key"

APT_PACKAGES="bettercap hcxdumptool hcxtools kismet wifite hashcat gpsd gpsd-clients aircrack-ng reaver pixiewps iw python3-pip git"
PIP_PACKAGES="qrcode dpkt requests"
GIT_NAMES=(wifite2 airgeddon)
GIT_URLS=(https://github.com/derv82/wifite2 https://github.com/v1s1t0r1sh3r3/airgeddon)
GIT_TARGETS=(Wifite.py airgeddon.sh)
GIT_BINS=(wifite airgeddon)
# Tools that must resolve through "command -v" before provisioning counts as done.
REQUIRED_TOOLS="bettercap hcxdumptool hcxpcapngtool kismet wifite airgeddon hashcat gpspipe gpsd iw aircrack-ng airmon-ng reaver pixiewps"
STAMP_BASE="v1 | apt: $APT_PACKAGES | pip: $PIP_PACKAGES | git: ${GIT_URLS[*]}"

QUIET=0
FORCE=0
SKIP_APT=0
SKIP_GIT=0
SKIP_PIP=0

say() {
  if [ "$QUIET" != "1" ]; then
    echo "[loki provision] $*"
  fi
}

warn() {
  echo "[loki provision] warning: $*" >&2
}

while [ $# -gt 0 ]; do
  case "$1" in
    -q|--quiet) QUIET=1 ;;
    -f|--force) FORCE=1 ;;
    --no-apt) SKIP_APT=1 ;;
    --no-git) SKIP_GIT=1 ;;
    --no-pip) SKIP_PIP=1 ;;
    --report) shift; REPORT="${1:-$REPORT}" ;;
    -h|--help)
      sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *) warn "unknown option: $1 (ignored)" ;;
  esac
  shift
done

as_root() {
  local euid
  euid="${EUID:-$(id -u 2>/dev/null || echo 1)}"
  if [ "$euid" = "0" ] || [ "${LOKI_NO_SUDO:-0}" = "1" ]; then
    "$@"
  elif command -v sudo >/dev/null 2>&1; then
    sudo "$@"
  else
    "$@"
  fi
}

pick_python() {
  local candidate
  for candidate in "${LOKI_PYTHON:-}" "$PROJECT_DIR/.venv/bin/python3" python3 python; do
    [ -n "$candidate" ] || continue
    if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c "import sys" >/dev/null 2>&1; then
      echo "$candidate"
      return 0
    fi
  done
  echo ""
}

missing_tools() {
  local out="" bin
  for bin in $REQUIRED_TOOLS; do
    if ! command -v "$bin" >/dev/null 2>&1; then
      out="$out $bin"
    fi
  done
  echo "${out# }"
}

os_codename() {
  if [ -n "${LOKI_OS_CODENAME:-}" ]; then
    echo "$LOKI_OS_CODENAME"
    return 0
  fi
  local codename=""
  if [ -r "$OS_RELEASE" ]; then
    codename="$(sed -n 's/^VERSION_CODENAME=//p' "$OS_RELEASE" 2>/dev/null | tr -d '"\r' | head -n 1)"
  fi
  if [ -z "$codename" ] && command -v lsb_release >/dev/null 2>&1; then
    codename="$(lsb_release -cs 2>/dev/null || true)"
  fi
  echo "$codename"
}

kismet_repo_ensure() {
  # apt has no kismet candidate (Debian 13 dropped it): add Kismet's repo.
  local cand=""
  if command -v apt-cache >/dev/null 2>&1; then
    cand="$(apt-cache policy kismet 2>/dev/null | awk '/Candidate:/{print $2; exit}')"
  fi
  if [ -n "$cand" ] && [ "$cand" != "(none)" ]; then
    return 0
  fi
  local codename tmp keyfile
  codename="$(os_codename)"
  if [ -z "$codename" ]; then
    warn "kismet is not in apt and the distro codename is unknown; keeping the fallback"
    return 0
  fi
  tmp="$(mktemp "${TMPDIR:-/tmp}/kismet-key.XXXXXX" 2>/dev/null || echo "/tmp/kismet-key.$$")"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --max-time 30 "$KISMET_KEY_URL" -o "$tmp" >/dev/null 2>&1 || true
  elif command -v wget >/dev/null 2>&1; then
    wget -q -T 30 -O "$tmp" "$KISMET_KEY_URL" >/dev/null 2>&1 || true
  fi
  if [ ! -s "$tmp" ]; then
    rm -f "$tmp" 2>/dev/null || true
    warn "could not download the Kismet apt key; kismet keeps its fallback"
    return 0
  fi
  as_root mkdir -p "$KEYRING_DIR" "$SOURCES_DIR" 2>/dev/null || true
  keyfile="$KEYRING_DIR/kismet-archive-keyring.gpg"
  if ! { command -v gpg >/dev/null 2>&1 && as_root gpg --batch --yes --quiet --dearmor -o "$keyfile" "$tmp" >/dev/null 2>&1; }; then
    keyfile="$KEYRING_DIR/kismet-archive-keyring.asc"
    as_root cp "$tmp" "$keyfile" 2>/dev/null || { warn "could not store the Kismet apt key; keeping the fallback"; rm -f "$tmp" 2>/dev/null || true; return 0; }
  fi
  rm -f "$tmp" 2>/dev/null || true
  if ! printf 'deb [signed-by=%s] %s/%s %s main\n' "$keyfile" "$KISMET_REPO_BASE" "$codename" "$codename" | as_root tee "$SOURCES_DIR/kismet.list" >/dev/null 2>&1; then
    warn "could not write $SOURCES_DIR/kismet.list; keeping the fallback"
    return 0
  fi
  say "added the Kismet apt repo for $codename -> $SOURCES_DIR/kismet.list"
  as_root env DEBIAN_FRONTEND=noninteractive apt-get update -qq || warn "apt-get update after the Kismet repo failed"
}

apt_install() {
  if ! command -v apt-get >/dev/null 2>&1; then
    warn "apt-get not found; skipping package install"
    return 0
  fi
  local missing="" pkg
  if command -v dpkg-query >/dev/null 2>&1; then
    for pkg in $APT_PACKAGES; do
      if ! dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null | grep -q "install ok installed"; then
        missing="$missing $pkg"
      fi
    done
  else
    missing="$APT_PACKAGES"
  fi
  missing="${missing# }"
  if [ -z "$missing" ]; then
    say "apt packages already installed"
    return 0
  fi
  say "apt-get install:$missing"
  as_root env DEBIAN_FRONTEND=noninteractive apt-get update -qq || warn "apt-get update failed (offline?)"
  case " $missing " in
    *" kismet "*) kismet_repo_ensure ;;
  esac
  # shellcheck disable=SC2086
  if ! as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends $missing; then
    warn "bulk apt install failed; retrying packages one at a time"
    for pkg in $missing; do
      as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "$pkg"         || warn "could not install $pkg (kept as fallback)"
    done
  fi
}

git_install() {
  if ! command -v git >/dev/null 2>&1; then
    warn "git not found; skipping wifite2 / airgeddon clone"
    return 0
  fi
  local i name url target bin dir
  for i in 0 1; do
    name="${GIT_NAMES[$i]}"
    url="${GIT_URLS[$i]}"
    target="${GIT_TARGETS[$i]}"
    bin="${GIT_BINS[$i]}"
    dir="$OPT_DIR/$name"
    if [ ! -d "$dir/.git" ]; then
      if [ -d "$dir" ] && [ -n "$(ls -A "$dir" 2>/dev/null)" ]; then
        say "$dir exists without .git; keeping it"
      else
        say "git clone $name -> $dir"
        as_root mkdir -p "$OPT_DIR" || true
        as_root git clone --depth 1 "$url" "$dir" || warn "clone failed: $name (kept as fallback)"
      fi
    else
      as_root git -C "$dir" pull --ff-only --quiet >/dev/null 2>&1 || say "keeping existing $name checkout"
    fi
    if [ -e "$dir/$target" ]; then
      as_root mkdir -p "$BIN_DIR" || true
      as_root ln -sfn "$dir/$target" "$BIN_DIR/$bin" || warn "could not link $bin"
      chmod +x "$dir/$target" 2>/dev/null || as_root chmod +x "$dir/$target" 2>/dev/null || true
    else
      warn "$dir/$target not found; $bin not linked"
    fi
  done
}

pip_install() {
  local ok=0
  local venv_py="$PROJECT_DIR/.venv/bin/python3"
  local sys_py=""
  if [ -n "${LOKI_PYTHON:-}" ]; then
    sys_py="$LOKI_PYTHON"
  elif command -v python3 >/dev/null 2>&1 && python3 -c "import sys" >/dev/null 2>&1; then
    sys_py="python3"
  fi
  # A venv does not see --user site-packages, so install into the app's .venv
  # too when it exists (the system unit runs /opt/loki/.venv/bin/python3).
  if [ -x "$venv_py" ] && "$venv_py" -m pip --version >/dev/null 2>&1; then
    if "$venv_py" -m pip install --quiet $PIP_PACKAGES >/dev/null 2>&1; then
      say "pip packages ok in .venv: $PIP_PACKAGES"
      ok=1
    else
      warn ".venv pip install failed for $PIP_PACKAGES"
    fi
  fi
  # --break-system-packages is required on Raspberry Pi OS Bookworm; older
  # pip versions do not know the flag, so fall back to a plain --user install.
  if [ -n "$sys_py" ] && [ "$sys_py" != "$venv_py" ] && "$sys_py" -m pip --version >/dev/null 2>&1; then
    if "$sys_py" -m pip install --user --break-system-packages --quiet $PIP_PACKAGES >/dev/null 2>&1; then
      say "pip packages ok (--user): $PIP_PACKAGES"
      ok=1
    elif "$sys_py" -m pip install --user --quiet $PIP_PACKAGES >/dev/null 2>&1; then
      say "pip packages ok (--user): $PIP_PACKAGES"
      ok=1
    else
      warn "pip --user install failed for $PIP_PACKAGES (kept as fallback)"
    fi
  fi
  if [ "$ok" = "0" ]; then
    warn "pip packages not installed: $PIP_PACKAGES (kept as fallback)"
  fi
}

run_preflight() {
  local py
  py="$(pick_python)"
  if [ -z "$py" ] || [ ! -f "$SCRIPT_DIR/preflight.py" ]; then
    warn "preflight.py or python missing; falling back to command -v"
    local bin
    for bin in $REQUIRED_TOOLS; do
      if command -v "$bin" >/dev/null 2>&1; then
        say "  [ok]      $bin -> $(command -v "$bin")"
      else
        say "  [missing] $bin"
      fi
    done
    return 0
  fi
  local args=(--report "$REPORT")
  if [ -n "${LOKI_CONFIG_PATH:-}" ]; then
    args+=(--config "$LOKI_CONFIG_PATH")
  fi
  if [ "$QUIET" = "1" ]; then
    args+=(--quiet)
  fi
  "$py" "$SCRIPT_DIR/preflight.py" "${args[@]}" || true
}

fast_exit() {
  say "already provisioned ($1)"
  run_preflight
  exit 0
}

# Fast path: a previous run recorded the exact same missing-tool set.
CURRENT_MISSING="$(missing_tools)"
EXPECTED_STAMP="$STAMP_BASE | still-missing: $CURRENT_MISSING"
if [ "$FORCE" != "1" ] && [ -f "$STAMP" ]; then
  SAVED_STAMP="$(cat "$STAMP" 2>/dev/null || true)"
  if [ "$SAVED_STAMP" = "$EXPECTED_STAMP" ]; then
    if [ -z "$CURRENT_MISSING" ]; then
      fast_exit "all required tools on PATH"
    elif [ -n "$(find "$STAMP" -mmin "-$STAMP_RETRY_MINUTES" 2>/dev/null || true)" ]; then
      fast_exit "retry window not reached; missing:$CURRENT_MISSING"
    fi
  fi
fi

say "provisioning capture engines (missing:${CURRENT_MISSING:- none})"
if [ "$SKIP_APT" != "1" ]; then
  apt_install
else
  say "apt step skipped (--no-apt)"
fi
if [ "$SKIP_GIT" != "1" ]; then
  git_install
else
  say "git step skipped (--no-git)"
fi
if [ "$SKIP_PIP" != "1" ]; then
  pip_install
else
  say "pip step skipped (--no-pip)"
fi

mkdir -p "$STATE_DIR" 2>/dev/null || warn "could not create $STATE_DIR"
FINAL_MISSING="$(missing_tools)"
if [ -f "$STAMP" ] || mkdir -p "$STATE_DIR" 2>/dev/null; then
  printf '%s\n' "$STAMP_BASE | still-missing: $FINAL_MISSING" > "$STAMP" 2>/dev/null \
    || warn "could not write $STAMP"
fi
if [ -n "$FINAL_MISSING" ]; then
  say "still absent after provisioning:$FINAL_MISSING (each recorded with its fallback)"
fi

run_preflight
exit 0
