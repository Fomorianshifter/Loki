#!/usr/bin/env bash
# Provision every capture engine Loki knows about, then hand over to
# tools/preflight.py for verification + the JSON report.
#
# Runs from systemd ExecStartPre on every Pi boot, and by hand.
#
# Usage:
#   bash tools/provision_engines.sh [--quiet|-q] [--force|-f]
#                                   [--no-apt] [--no-msf] [--no-git] [--no-pip]
#                                   [--report PATH] [--list-engines] [--help]
#   bash tools/provision_engines.sh            # install what is missing
#   bash tools/provision_engines.sh --quiet    # one summary line (systemd)
#   bash tools/provision_engines.sh --force    # redo apt / git / pip anyway
#   bash tools/provision_engines.sh --no-msf   # skip the Rapid7 metasploit installer
#   bash tools/provision_engines.sh --list-engines  # engine ids from tools/engine_ids.txt
#
# Idempotent and offline-safe: apt packages already installed are skipped,
# git repos already cloned are pulled (or kept), pip packages already
# satisfied are no-ops, and every step tolerates failure. The script always
# exits 0 so a missing tool can never block Loki from starting; anything
# absent is recorded with its fallback in ~/.local/share/loki/preflight.json.
#
# The engine id list and the required binaries come from tools/engine_ids.txt
# (generated from plugins/capture_engines.py; refresh with
# "python3 tools/engine_ids.py --write"), so this script can never drift
# from the ENGINES table.
#
# apt fallback: Debian 13 (trixie) no longer packages kismet, so when apt has
# no kismet candidate this adds Kismet's own apt repo for the running release
# codename (https://www.kismetwireless.net/packages/) and retries the install.
# metasploit-framework is only installed through apt when the Kali repo
# actually offers a candidate (checked after apt-get update, because a fresh
# image ships with empty lists); otherwise the Rapid7 Omnibus installer runs,
# guarded on curl/wget, gpg (gnupg), a supported architecture, a download
# that really is the installer, root/sudo and GNU timeout. Its run is capped
# by the remaining share of the provisioning budget: LOKI_MSF_TIMEOUT
# (default 300 s when started by systemd, 900 s by hand), so ExecStartPre
# stays well inside loki.service's TimeoutStartSec=600 on first boot.
#
# Tunables (environment):
#   LOKI_OPT_DIR    where wifite2 / airgeddon are cloned   (default /opt)
#   LOKI_BIN_DIR    where the wifite2/airgeddon launchers go (default /usr/local/bin)
#   LOKI_STATE_DIR  stamp + report directory               (default ~/.local/share/loki)
#   LOKI_PYTHON     system python for pip --user/preflight  (default python3)
#   LOKI_NO_SUDO=1  never call sudo (tests, rootless setups)
#   LOKI_ENGINE_IDS override the manifest path (default tools/engine_ids.txt)
#   LOKI_MSF_TIMEOUT seconds for the Rapid7 installer (default 300 systemd / 900 manual)
#   LOKI_MSF_INSTALL=0  skip the Rapid7 metasploit installer entirely
#   LOKI_BOOT=1     treat this run as a boot run (short Rapid7 budget; also
#                   implied when systemd sets INVOCATION_ID)
#   LOKI_APT_KEYRING_DIR / LOKI_APT_SOURCES_DIR  where the kismet key + list go
#                   (default /usr/share/keyrings, /etc/apt/sources.list.d)
#   LOKI_OS_CODENAME / LOKI_OS_RELEASE  override the Debian codename lookup
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
MANIFEST="${LOKI_ENGINE_IDS:-$SCRIPT_DIR/engine_ids.txt}"

# SSH / systemd-less shells often omit the sbin dirs where gpsd and iw live.
export PATH="$PATH:/usr/local/sbin:/usr/sbin:/sbin"

# Rapid7 installer budget: keep the boot-time run (systemd ExecStartPre)
# inside a safe share of loki.service's TimeoutStartSec=600.
MSF_TIMEOUT_RAW="${LOKI_MSF_TIMEOUT:-}"
if [ -z "$MSF_TIMEOUT_RAW" ]; then
  if [ -n "${INVOCATION_ID:-}" ] || [ "${LOKI_BOOT:-0}" = "1" ]; then
    MSF_TIMEOUT=300
  else
    MSF_TIMEOUT=900
  fi
else
  case "$MSF_TIMEOUT_RAW" in
    *[!0-9]*) MSF_TIMEOUT=900 ;;
    *) MSF_TIMEOUT="$MSF_TIMEOUT_RAW" ;;
  esac
fi
MSF_MIN_BUDGET=60

OPT_DIR="${LOKI_OPT_DIR:-/opt}"
BIN_DIR="${LOKI_BIN_DIR:-/usr/local/bin}"
# launchers (wifite2, airgeddon, mimikatz clone wrapper) land in BIN_DIR; keep
# it on PATH for the have() checks below even when it is not there yet.
export PATH="$BIN_DIR:$PATH"
STATE_DIR="${LOKI_STATE_DIR:-}"
if [ -z "$STATE_DIR" ]; then
  # systemd system services run without HOME, so fall back to the passwd entry.
  _home="${HOME:-}"
  if [ -z "$_home" ] && command -v getent >/dev/null 2>&1; then
    _home="$(getent passwd "$(id -u 2>/dev/null || echo 0)" 2>/dev/null | cut -d: -f6 || true)"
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
MSF_INSTALL_URL="https://raw.githubusercontent.com/rapid7/metasploit-omnibus/master/config/templates/metasploit-framework-wrappers/msfupdate.erb"

# gnupg + curl + ca-certificates are required by the Rapid7 installer / its https repo.
APT_PACKAGES="bettercap hcxtools kismet wifite hashcat metasploit-framework gpsd gpsd-clients aircrack-ng reaver pixiewps iw python3-pip git curl ca-certificates gnupg"
PIP_PACKAGES="qrcode dpkt requests"
GIT_NAMES=(wifite2 airgeddon)
GIT_URLS=(https://github.com/kimocoder/wifite2 https://github.com/v1s1t0r1sh3r3/airgeddon)
GIT_TARGETS=(wifite.py airgeddon.sh)
GIT_BINS=(wifite2 airgeddon)
# Extra radio/diagnostic binaries checked on top of the manifest's engine bins.
EXTRA_REQUIRED_TOOLS="gpsd iw aircrack-ng airmon-ng reaver pixiewps"

QUIET=0
FORCE=0
SKIP_APT=0
SKIP_GIT=0
SKIP_PIP=0
LIST_ENGINES=0
MSF_INSTALL="${LOKI_MSF_INSTALL:-1}"

say() {
  if [ "$QUIET" != "1" ]; then
    echo "[loki provision] $*"
  fi
}

warn() {
  echo "[loki provision] warning: $*" >&2
}

have() {
  command -v "$1" >/dev/null 2>&1 && return 0
  # Git Bash / MSYS only resolves .cmd/.exe stubs by full name.
  case "$(uname -s 2>/dev/null || true)" in
    MINGW*|MSYS*|CYGWIN*)
      command -v "$1.cmd" >/dev/null 2>&1 || command -v "$1.exe" >/dev/null 2>&1
      return $?
      ;;
  esac
  return 1
}

load_manifest_text() {
  # Manifest rows from tools/engine_ids.txt; falls back to engine_ids.py --tsv.
  if [ -r "$MANIFEST" ]; then
    cat "$MANIFEST"
    return 0
  fi
  local py=""
  for py in python3 python; do
    if command -v "$py" >/dev/null 2>&1 && [ -r "$SCRIPT_DIR/engine_ids.py" ]; then
      "$py" "$SCRIPT_DIR/engine_ids.py" --tsv 2>/dev/null && return 0
    fi
  done
  return 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    -q|--quiet) QUIET=1 ;;
    -f|--force) FORCE=1 ;;
    --no-apt) SKIP_APT=1 ;;
    --no-msf) MSF_INSTALL=0 ;;
    --no-git) SKIP_GIT=1 ;;
    --no-pip) SKIP_PIP=1 ;;
    --list-engines) LIST_ENGINES=1 ;;
    --report)
      shift
      if [ $# -gt 0 ]; then REPORT="$1"; else warn "--report needs a path; keeping $REPORT"; fi
      ;;
    -h|--help)
      awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"
      exit 0
      ;;
    *) warn "unknown option: $1 (ignored)" ;;
  esac
  if [ $# -gt 0 ]; then shift; fi
done

MANIFEST_TEXT="$(load_manifest_text || true)"
manifest_ids() {
  printf '%s\n' "$MANIFEST_TEXT" | awk -F'\t' '!/^#/ && NF && $1 != "" {print $1}'
}
manifest_required_bins() {
  # primary binary of every engine that ships one, skipping hardware-only rows
  printf '%s\n' "$MANIFEST_TEXT" | awk -F'\t' '!/^#/ && NF && $1 != "" && $2 != "-" && $2 != "" && $4 != "hardware" { n = split($2, b, ","); if (b[1] != "") print b[1] }'
}
manifest_bin_rows() {
  # one line per engine that ships binaries: its comma separated alternatives
  # ("wifite,wifite2", "mimikatz,mimikatz.exe,pypykatz")
  printf '%s\n' "$MANIFEST_TEXT" | awk -F'\t' '!/^#/ && NF && $1 != "" && $2 != "-" && $2 != "" && $4 != "hardware" {print $2}'
}

if [ "$LIST_ENGINES" = "1" ]; then
  manifest_ids
  exit 0
fi

ENGINE_IDS_STR="$(manifest_ids | tr '\n' ' ' || true)"
ENGINE_IDS_STR="${ENGINE_IDS_STR% }"
ENGINE_BINS_STR="$(manifest_required_bins | tr '\n' ' ' || true)"
ENGINE_BINS_STR="${ENGINE_BINS_STR% }"
ENGINE_BIN_ROWS="$(manifest_bin_rows || true)"
if [ -z "$ENGINE_BINS_STR" ]; then
  warn "engine manifest $MANIFEST is missing or empty; required-tool list is limited to $EXTRA_REQUIRED_TOOLS"
fi
REQUIRED_TOOLS="$ENGINE_BINS_STR $EXTRA_REQUIRED_TOOLS"
STAMP_BASE="v2 | engines: $ENGINE_IDS_STR | apt: $APT_PACKAGES | pip: $PIP_PACKAGES | git: ${GIT_URLS[*]}"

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

have_any_bin() {
  # have_any_bin "a,b,c": true when any alternative binary name is on PATH
  local row="$1" b
  local IFS=','
  for b in $row; do
    if have "$b"; then return 0; fi
  done
  return 1
}

missing_tools() {
  # An engine row lists its alternative binaries (mimikatz,mimikatz.exe,pypykatz;
  # wifite,wifite2): any one on PATH satisfies the engine. EXTRA_REQUIRED_TOOLS
  # (gpsd, iw, ...) are plain single names checked the same way.
  local out="" row bin
  while IFS= read -r row; do
    [ -n "$row" ] || continue
    if ! have_any_bin "$row"; then
      out="$out ${row%%,*}"
    fi
  done <<EOF
$ENGINE_BIN_ROWS
EOF
  for bin in $EXTRA_REQUIRED_TOOLS; do
    if ! have "$bin"; then
      out="$out $bin"
    fi
  done
  echo "${out# }"
}

pkg_installed() {
  # pkg_installed <pkg>: true only when dpkg-query reports it installed
  command -v dpkg-query >/dev/null 2>&1 || return 1
  local status
  status="$(dpkg-query -W -f='${Status}' "$1" 2>/dev/null || true)"
  case "$status" in
    *"install ok installed"*) return 0 ;;
  esac
  return 1
}

apt_candidate() {
  # apt_candidate <pkg>: prints the apt candidate version when apt knows the package
  command -v apt-cache >/dev/null 2>&1 || return 0
  local out
  out="$(apt-cache policy "$1" 2>/dev/null || true)"
  printf '%s\n' "$out" | awk '/Candidate:/{c=$2} END{if (c != "" && c != "(none)") print c}'
}

apt_lists_ready() {
  # True when apt has package lists (a fresh image ships with an empty dir, so
  # the metasploit-framework candidate must be re-checked after an update).
  local dir="${LOKI_APT_LISTS_DIR:-/var/lib/apt/lists}"
  [ -d "$dir" ] && [ -n "$(find "$dir" -maxdepth 1 -name '*_Packages*' 2>/dev/null | head -n 1)" ]
}

is_gnu_timeout() {
  command -v timeout >/dev/null 2>&1 || return 1
  local version
  version="$(timeout --version 2>/dev/null || true)"
  case "$version" in
    *coreutils*|*Coreutils*|*GNU*) return 0 ;;
  esac
  return 1
}

os_codename() {
  if [ -n "${LOKI_OS_CODENAME:-}" ]; then
    echo "$LOKI_OS_CODENAME"
    return 0
  fi
  local codename=""
  if [ -r "$OS_RELEASE" ]; then
    codename="$(sed -n 's/^VERSION_CODENAME=//p' "$OS_RELEASE" 2>/dev/null | tr -d '"\r' | head -n 1 || true)"
  fi
  if [ -z "$codename" ] && command -v lsb_release >/dev/null 2>&1; then
    codename="$(lsb_release -cs 2>/dev/null || true)"
  fi
  echo "$codename"
}

kismet_repo_ensure() {
  # apt has no kismet candidate (Debian 13 dropped it): add Kismet's repo.
  local cand=""
  cand="$(apt_candidate kismet)"
  if [ -n "$cand" ]; then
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
  local missing="" pkg msf_pending=0 update_done=0
  for pkg in $APT_PACKAGES; do
    if pkg_installed "$pkg"; then continue; fi
    if [ "$pkg" = "metasploit-framework" ]; then msf_pending=1; continue; fi
    missing="$missing $pkg"
  done
  missing="${missing# }"
  # apt-get update BEFORE the metasploit-framework candidate check: a fresh
  # Kali image ships with empty apt lists, so a pre-update check would defer
  # to the Rapid7 installer even though Kali's apt has the package.
  if [ -n "$missing" ] || { [ "$msf_pending" = "1" ] && [ -z "$(apt_candidate metasploit-framework)" ] && ! apt_lists_ready; }; then
    say "apt-get update"
    as_root env DEBIAN_FRONTEND=noninteractive apt-get update -qq || warn "apt-get update failed (offline?)"
    update_done=1
  fi
  if [ "$msf_pending" = "1" ]; then
    if [ -n "$(apt_candidate metasploit-framework)" ]; then
      missing="$missing metasploit-framework"
      missing="${missing# }"
    else
      # Not Kali: metasploit-framework does not exist in Debian/Pi OS apt;
      # metasploit_install() handles it with the Rapid7 installer instead.
      say "apt has no metasploit-framework candidate; deferring to the Rapid7 installer"
    fi
  fi
  if [ -z "$missing" ]; then
    if [ "$update_done" = "0" ]; then say "apt packages already installed"; fi
    return 0
  fi
  say "apt-get install:$missing"
  case " $missing " in
    *" kismet "*) kismet_repo_ensure ;;
  esac
  # shellcheck disable=SC2086
  if ! as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends $missing; then
    warn "bulk apt install failed; retrying packages one at a time"
    for pkg in $missing; do
      as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "$pkg" \
        || warn "could not install $pkg (kept as fallback)"
    done
  fi
}

metasploit_install() {
  # Rapid7 Omnibus installer: the fallback when apt has no msfconsole (Debian,
  # Raspberry Pi OS). Checked against the live Rapid7 endpoints (2026-12-31):
  # the script adds downloads.metasploit.com/.../apt (codename "lucid",
  # i386/amd64/armhf/arm64) and needs gpg, curl/wget and apt-get. Guarded: no
  # curl/wget -> skip; gpg missing -> skip; arch Rapid7 does not build for ->
  # skip; download failure (offline) -> skip; download that is not the
  # installer (captive portal HTML) -> skip; disabled (--no-msf /
  # LOKI_MSF_INSTALL=0) -> skip; and the run is capped by the remaining share
  # of the provisioning budget (LOKI_MSF_TIMEOUT, default 300 s under
  # systemd, 900 s by hand) so ExecStartPre never eats loki.service's
  # TimeoutStartSec=600. Failures only warn so the Python stand-in keeps the
  # slot running.
  if have msfconsole; then
    return 0
  fi
  if [ "$MSF_INSTALL" != "1" ]; then
    say "Rapid7 metasploit installer disabled (--no-msf / LOKI_MSF_INSTALL=0); keeping the Python stand-in"
    return 0
  fi
  if ! command -v curl >/dev/null 2>&1 && ! command -v wget >/dev/null 2>&1; then
    warn "msfconsole absent and neither curl nor wget is available; keeping the Python stand-in"
    return 0
  fi
  local arch
  arch="$(uname -m 2>/dev/null || echo unknown)"
  case "$arch" in
    x86_64|amd64|i386|i686|armv7l|armv8l|aarch64|arm64|armhf) ;;
    *)
      warn "Rapid7 publishes no metasploit-framework package for '$arch'; keeping the Python stand-in"
      return 0
      ;;
  esac
  if ! command -v gpg >/dev/null 2>&1; then
    warn "gpg (package gnupg) is missing and the Rapid7 installer needs it; keeping the Python stand-in"
    return 0
  fi
  local budget=$(( MSF_TIMEOUT - SECONDS ))
  if [ "$budget" -lt "$MSF_MIN_BUDGET" ]; then
    warn "only ${budget}s left of the ${MSF_TIMEOUT}s provisioning budget for the Rapid7 installer; keeping the Python stand-in"
    return 0
  fi
  local tmp rc=0
  tmp="$(mktemp "${TMPDIR:-/tmp}/msfinstall.XXXXXX" 2>/dev/null || echo "/tmp/msfinstall.$$")"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --max-time 60 "$MSF_INSTALL_URL" -o "$tmp" >/dev/null 2>&1 || true
  else
    wget -q -T 60 -O "$tmp" "$MSF_INSTALL_URL" >/dev/null 2>&1 || true
  fi
  if [ ! -s "$tmp" ]; then
    rm -f "$tmp" 2>/dev/null || true
    warn "could not download the Rapid7 installer (offline?); msfconsole keeps its Python stand-in"
    return 0
  fi
  # A captive portal / proxy error page can come back as HTTP 200: never run
  # something that is not the Rapid7 installer.
  if ! grep -q 'downloads.metasploit.com' "$tmp" 2>/dev/null || ! grep -q 'install_deb' "$tmp" 2>/dev/null; then
    rm -f "$tmp" 2>/dev/null || true
    warn "downloaded file is not the Rapid7 installer (captive portal?); msfconsole keeps its Python stand-in"
    return 0
  fi
  say "running the Rapid7 metasploit installer (timeout ${budget}s, network guarded; the arm64 package is ~390 MB)"
  chmod 755 "$tmp" 2>/dev/null || true
  if is_gnu_timeout; then
    as_root env DEBIAN_FRONTEND=noninteractive timeout "$budget" bash "$tmp" >/dev/null 2>&1 || rc=$?
  else
    as_root env DEBIAN_FRONTEND=noninteractive bash "$tmp" >/dev/null 2>&1 || rc=$?
  fi
  rm -f "$tmp" 2>/dev/null || true
  if have msfconsole; then
    say "metasploit installed: $(command -v msfconsole 2>/dev/null || command -v msfconsole.cmd 2>/dev/null || echo msfconsole)"
  elif [ "$rc" = "124" ]; then
    warn "Rapid7 installer timed out after ${budget}s; msfconsole keeps its Python stand-in"
  elif [ "$rc" != "0" ]; then
    warn "Rapid7 installer failed (rc=$rc); msfconsole keeps its Python stand-in"
  else
    warn "Rapid7 installer finished but msfconsole is still not on PATH; keeping the Python stand-in"
  fi
  return 0
}

wifite2_launcher() {
  # wifite2_launcher <repo-dir>: write BIN_DIR/wifite2 (and wifite when the
  # name is still free).  wifite.py imports the wifite package from the
  # clone, so a plain symlink into BIN_DIR would lose sys.path[0]; the
  # wrapper execs python3 on the clone's launcher.
  local repo="$1" launcher="" body="" nm=""
  if [ -f "$repo/wifite.py" ]; then launcher="$repo/wifite.py"
  elif [ -f "$repo/Wifite.py" ]; then launcher="$repo/Wifite.py"
  elif [ -f "$repo/bin/wifite" ]; then launcher="$repo/bin/wifite"
  else
    warn "$repo has no wifite launcher (wifite.py / bin/wifite); wifite2 not linked"
    return 1
  fi
  as_root mkdir -p "$BIN_DIR" || true
  body="$(printf '#!/bin/sh\nexec python3 "%s" "$@"\n' "$launcher")"
  for nm in wifite2 wifite; do
    if have "$nm"; then continue; fi
    if printf '%s\n' "$body" > "$BIN_DIR/$nm" 2>/dev/null; then
      chmod +x "$BIN_DIR/$nm" 2>/dev/null || as_root chmod +x "$BIN_DIR/$nm" 2>/dev/null || true
    else
      printf '%s\n' "$body" | as_root tee "$BIN_DIR/$nm" >/dev/null 2>&1 || warn "could not write $BIN_DIR/$nm"
      as_root chmod +x "$BIN_DIR/$nm" 2>/dev/null || true
    fi
  done
  return 0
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
      if [ -d "$dir" ] && [ -n "$(ls -A "$dir" 2>/dev/null || true)" ]; then
        say "$dir exists without .git; keeping it"
      else
        say "git clone $name -> $dir"
        as_root mkdir -p "$OPT_DIR" || true
        as_root git clone --depth 1 "$url" "$dir" || warn "clone failed: $name (kept as fallback)"
      fi
    else
      as_root git -C "$dir" pull --ff-only --quiet >/dev/null 2>&1 || say "keeping existing $name checkout"
    fi
    if [ "$name" = "wifite2" ]; then
      wifite2_launcher "$dir" || true
    elif [ -e "$dir/$target" ]; then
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


# mimikatz from a source clone: git clone https://github.com/gentilkiwi/mimikatz
# into the Loki checkout (the Pi has it at /opt/loki/mimikatz).  When the clone
# carries a mimikatz.exe (x64/, Win32/ or an extracted mimikatz_trunk.zip) and
# wine is available, BIN_DIR/mimikatz (and mimikatz-clone) become tiny wine
# wrappers so the engine and a shell can run the clone's exe.
mimikatz_clone_dir() {
  local root cand
  for root in "${LOKI_MIMIKATZ_CLONE:-}" "${LOKI_DIR:-/opt/loki}" "$PROJECT_DIR"; do
    [ -n "$root" ] || continue
    for cand in "$root/mimikatz" "$root/tools/mimikatz" "$root/src/mimikatz" "$root"; do
      [ -d "$cand" ] || continue
      if [ -f "$cand/mimikatz.sln" ] || [ -f "$cand/trunk.lst" ] || [ -f "$cand/mimikatz/mimikatz.c" ]; then
        printf '%s\n' "$cand"
        return 0
      fi
    done
  done
  return 1
}
mimikatz_clone_exe() {
  local d="$1" c
  for c in "$d/x64/mimikatz.exe" "$d/x64/Release/mimikatz.exe" "$d/x64/Debug/mimikatz.exe" \
           "$d/Win32/mimikatz.exe" "$d/Win32/Release/mimikatz.exe" "$d/Release/mimikatz.exe" \
           "$d/Debug/mimikatz.exe" "$d/mimikatz.exe"; do
    if [ -f "$c" ]; then printf '%s\n' "$c"; return 0; fi
  done
  c="$(find "$d" -maxdepth 4 -iname 'mimikatz.exe' -type f 2>/dev/null | head -n 1 || true)"
  if [ -n "$c" ]; then printf '%s\n' "$c"; return 0; fi
  return 1
}
mimikatz_clone_wrapper() {
  local clone="" exe="" wine="" body="" nm="" made=0
  clone="$(mimikatz_clone_dir || true)"
  [ -n "$clone" ] || return 1
  exe="$(mimikatz_clone_exe "$clone" || true)"
  if [ -z "$exe" ]; then
    say "mimikatz clone $clone is source only (no x64/mimikatz.exe) - add a release x64/ or install pypykatz"
    return 1
  fi
  wine="${LOKI_WINE:-}"
  if [ -z "$wine" ]; then wine="$(command -v wine64 2>/dev/null || command -v wine 2>/dev/null || true)"; fi
  if [ -z "$wine" ]; then
    say "mimikatz clone $clone has $(basename "$exe") but wine is missing (apt-get install -y wine64)"
    return 1
  fi
  body="$(printf '#!/bin/sh\nexec "%s" "%s" "$@"\n' "$wine" "$exe")"
  as_root mkdir -p "$BIN_DIR" 2>/dev/null || true
  for nm in mimikatz mimikatz-clone; do
    if have "$nm"; then continue; fi
    if printf '%s\n' "$body" > "$BIN_DIR/$nm" 2>/dev/null; then
      chmod +x "$BIN_DIR/$nm" 2>/dev/null || as_root chmod +x "$BIN_DIR/$nm" 2>/dev/null || true
    else
      printf '%s\n' "$body" | as_root tee "$BIN_DIR/$nm" >/dev/null 2>&1 || warn "could not write $BIN_DIR/$nm"
      as_root chmod +x "$BIN_DIR/$nm" 2>/dev/null || true
    fi
    case "$(uname -s 2>/dev/null || true)" in
      MINGW*|MSYS*|CYGWIN*)
        printf '@echo off\r\n"%s" "%s" %%*\r\n' "$wine" "$exe" > "$BIN_DIR/$nm.cmd" 2>/dev/null || true
        ;;
    esac
    made=1
  done
  if [ "$made" = "1" ]; then
    say "mimikatz clone: $exe -> $BIN_DIR/mimikatz (via $wine)"
    return 0
  fi
  return 1
}

mimikatz_git_exclude() {
  # The auto-clone is local runtime data, not repo content: record it in the
  # enclosing checkout's .git/info/exclude (local only, no tracked file
  # touched) so git status, git add -A and the release audit stay clean.
  local target="$1" tree="" top="" rel="" gitdir="" exclude="" line=""
  command -v git >/dev/null 2>&1 || return 1
  tree="$(cd "$target" 2>/dev/null && pwd || true)"
  [ -n "$tree" ] || return 1
  top="$(git -C "$tree/.." rev-parse --show-toplevel 2>/dev/null || true)"
  [ -n "$top" ] || return 1
  top="$(cd "$top" 2>/dev/null && pwd || true)"
  [ -n "$top" ] || return 1
  case "$tree" in
    "$top"/*) ;;
    *) return 1 ;;
  esac
  rel="${tree#"$top"/}"
  gitdir="$(git -C "$top" rev-parse --absolute-git-dir 2>/dev/null || true)"
  if [ -z "$gitdir" ]; then
    gitdir="$(git -C "$top" rev-parse --git-dir 2>/dev/null || true)"
    case "$gitdir" in
      ""|/*|[A-Za-z]:*) ;;
      *) gitdir="$top/$gitdir" ;;
    esac
  fi
  [ -n "$gitdir" ] || return 1
  exclude="$gitdir/info/exclude"
  line="/$rel/"
  mkdir -p "$gitdir/info" 2>/dev/null || true
  if [ -f "$exclude" ] && grep -qxF "$line" "$exclude" 2>/dev/null; then
    return 0
  fi
  printf '%s\n' "$line" >> "$exclude" 2>/dev/null || return 1
  return 0
}

MIMIKATZ_REPO_URL="https://github.com/gentilkiwi/mimikatz"
mimikatz_clone_repo() {
  # No clone anywhere yet: git clone gentilkiwi/mimikatz into the Loki checkout
  # (/opt/loki/mimikatz on the Pi) so x64/mimikatz.exe has a home.  The clone
  # is source only; mimikatz_clone_wrapper picks it up once an exe lands.
  local target=""
  [ "${LOKI_SKIP_MIMIKATZ_CLONE:-0}" != "1" ] || return 1
  [ "$SKIP_GIT" != "1" ] || return 1
  [ -z "$(mimikatz_clone_dir || true)" ] || return 1
  command -v git >/dev/null 2>&1 || return 1
  target="${LOKI_MIMIKATZ_TARGET:-}"
  [ -n "$target" ] || target="$PROJECT_DIR/mimikatz"
  if [ -e "$target" ] && [ ! -d "$target" ]; then return 1; fi
  say "git clone mimikatz -> $target"
  as_root git clone --depth 1 "$MIMIKATZ_REPO_URL" "$target" >/dev/null 2>&1 || {
    say "mimikatz clone failed (kept as fallback)"
    return 1
  }
  mimikatz_git_exclude "$target" || true
  return 0
}

mimikatz_tool_line() {
  # One line for the tools list: which mimikatz (clone / pypykatz / stand-in).
  local clone="" exe="" rel="" wine="" bin="" line=""
  clone="$(mimikatz_clone_dir || true)"
  bin="$(command -v mimikatz 2>/dev/null || command -v mimikatz.exe 2>/dev/null || command -v pypykatz 2>/dev/null || true)"
  if [ -n "$clone" ]; then
    exe="$(mimikatz_clone_exe "$clone" || true)"
    if [ -n "$exe" ]; then
      rel="${exe#"$clone"/}"
      wine="${LOKI_WINE:-}"
      [ -n "$wine" ] || wine="$(command -v wine64 2>/dev/null || command -v wine 2>/dev/null || true)"
      if [ -n "$wine" ]; then
        line="mimikatz clone $clone · $rel · wine -> ${bin:-$BIN_DIR/mimikatz}"
      else
        line="mimikatz clone $clone · $rel · wine missing -> ${bin:-Python stand-in}"
      fi
    else
      line="mimikatz clone $clone · source only — add x64/mimikatz.exe -> ${bin:-Python stand-in}"
    fi
  elif [ -n "$bin" ]; then
    line="mimikatz -> $bin"
  else
    line="mimikatz -> Python stand-in"
  fi
  say "mimikatz: $line"
}

mimikatz_install() {
  # mimikatz: Kali's apt package when offered, else pypykatz (the pure-Python
  # mimikatz: LSASS minidumps + SAM/SYSTEM/SECURITY hives) via pip --user,
  # linked into BIN_DIR because pip's ~/.local/bin is not on the service PATH.
  if have mimikatz || have mimikatz.exe || have pypykatz; then
    return 0
  fi
  if mimikatz_clone_wrapper; then
    return 0
  fi
  if mimikatz_clone_repo && mimikatz_clone_wrapper; then
    return 0
  fi
  if [ "$SKIP_APT" != "1" ] && command -v apt-get >/dev/null 2>&1 && command -v apt-cache >/dev/null 2>&1; then
    if [ -n "$(apt_candidate mimikatz)" ]; then
      as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends mimikatz >/dev/null 2>&1 || true
      if have mimikatz || have mimikatz.exe; then
        say "mimikatz installed: $(command -v mimikatz 2>/dev/null || command -v mimikatz.exe 2>/dev/null || echo mimikatz)"
        return 0
      fi
    fi
  fi
  if [ "$SKIP_PIP" != "1" ]; then
    local py="" cand scripts=""
    py="$(pick_python)"
    if [ -n "$py" ]; then
      "$py" -m pip install --user --quiet --break-system-packages pypykatz >/dev/null 2>&1 || \
        "$py" -m pip install --user --quiet pypykatz >/dev/null 2>&1 || true
      scripts="$("$py" -c 'import sysconfig; print(sysconfig.get_path("scripts", "posix_user"))' 2>/dev/null || true)"
      for cand in "${scripts:-}/pypykatz" "${HOME:-}/.local/bin/pypykatz"; do
        if [ -x "$cand" ]; then
          as_root mkdir -p "$BIN_DIR" 2>/dev/null || true
          as_root ln -sfn "$cand" "$BIN_DIR/pypykatz" 2>/dev/null || warn "could not link pypykatz"
          say "pypykatz installed: $cand"
          break
        fi
      done
    fi
  fi
  return 0
}

# h4x_tools: H4X-Tools (https://github.com/vil/H4X-Tools) - OSINT toolkit.
# The clone lands in the Loki checkout ($PROJECT_DIR/h4x-tools ->
# /opt/loki/h4x-tools on the Pi); a .venv + requirements makes it runnable and
# BIN_DIR/h4x-tools is a wrapper that cd's into the clone and execs the
# interpreter on h4xtools.py.  A boot run (systemd) defers the pip install
# unless LOKI_H4X_PIP=1; LOKI_SKIP_H4X_TOOLS=1 skips the step entirely.
H4X_TOOLS_URL="https://github.com/vil/H4X-Tools.git"
h4x_tools_clone_dir() {
  local cand
  for cand in "${LOKI_H4X_DIR:-}" "$OPT_DIR/h4x-tools" "$PROJECT_DIR/h4x-tools" "$PROJECT_DIR/H4X-Tools" \
              "${LOKI_DIR:-/opt/loki}/h4x-tools" "${HOME:-}/h4x-tools" "${HOME:-}/H4X-Tools"; do
    [ -n "$cand" ] || continue
    if [ -f "$cand/h4xtools.py" ] && [ -f "$cand/tools/base.py" ]; then
      printf '%s' "$cand"
      return 0
    fi
  done
  return 1
}
h4x_tools_python() {
  local d="$1" cand
  for cand in "$d/.venv/bin/python" "$d/.venv/bin/python3" "$d/.venv/Scripts/python.exe" \
              "$d/venv/bin/python" "$d/venv/Scripts/python.exe"; do
    [ -x "$cand" ] && { printf '%s' "$cand"; return 0; }
  done
  command -v python3 2>/dev/null || command -v python 2>/dev/null || return 1
}
h4x_tools_install() {
  if [ "${LOKI_SKIP_H4X_TOOLS:-0}" = "1" ]; then
    say "h4x_tools skipped (LOKI_SKIP_H4X_TOOLS=1)"
    return 0
  fi
  local d="" target="${LOKI_H4X_DIR:-$OPT_DIR/h4x-tools}" venv="" vpy="" body="" boot=0
  if [ -n "${INVOCATION_ID:-}" ] || [ "${LOKI_BOOT:-0}" = "1" ]; then boot=1; fi
  d="$(h4x_tools_clone_dir || true)"
  if [ -z "$d" ] && [ "$SKIP_GIT" != "1" ] && command -v git >/dev/null 2>&1; then
    say "git clone h4x-tools -> $target"
    as_root mkdir -p "$(dirname "$target")" 2>/dev/null || true
    as_root git clone --depth 1 "$H4X_TOOLS_URL" "$target" >/dev/null 2>&1 || warn "h4x-tools clone failed (Python stand-in stays active)"
    if [ -f "$target/h4xtools.py" ]; then d="$target"; fi
  fi
  if [ -z "$d" ]; then
    say "h4x_tools: no H4X-Tools clone yet (git clone $H4X_TOOLS_URL $target)"
    return 0
  fi
  venv="$d/.venv"
  if [ ! -x "$venv/bin/python" ] && [ ! -x "$venv/Scripts/python.exe" ] && [ "$SKIP_PIP" != "1" ] && command -v python3 >/dev/null 2>&1; then
    python3 -m venv "$venv" >/dev/null 2>&1 || warn "could not create $venv (python3-venv missing)"
  fi
  if [ "$SKIP_PIP" != "1" ] && [ -f "$d/requirements.txt" ] && [ ! -f "$venv/requirements.loki-ok" ]; then
    if [ "$boot" = "1" ] && [ "${LOKI_H4X_PIP:-0}" != "1" ]; then
      say "h4x_tools deps deferred (boot run; run bash tools/install_capture_engines.sh or ./loki-setup tools)"
    else
      vpy="$(h4x_tools_python "$d" || true)"
      case "$vpy" in
        "$d/.venv/"*|"$d/venv/"*) ;;
        *) vpy="" ;;
      esac
      if [ -n "$vpy" ]; then
        if is_gnu_timeout; then
          timeout "${LOKI_H4X_PIP_TIMEOUT:-300}" "$vpy" -m pip install --quiet --disable-pip-version-check -r "$d/requirements.txt" >/dev/null 2>&1 || warn "h4x-tools pip install failed or timed out"
        else
          "$vpy" -m pip install --quiet --disable-pip-version-check -r "$d/requirements.txt" >/dev/null 2>&1 || warn "h4x-tools pip install failed"
        fi
        if "$vpy" -c 'import colorama' >/dev/null 2>&1; then
          : > "$venv/requirements.loki-ok" 2>/dev/null || true
        fi
      fi
    fi
  fi
  vpy="$(h4x_tools_python "$d" || true)"
  if [ -z "$vpy" ]; then
    warn "h4x-tools clone $d has no python interpreter"
    return 0
  fi
  body="$(printf '#!/bin/sh\ncd "%s" || exit 1\nexec "%s" "%s" "$@"\n' "$d" "$vpy" "$d/h4xtools.py")"
  as_root mkdir -p "$BIN_DIR" 2>/dev/null || true
  if printf '%s\n' "$body" > "$BIN_DIR/h4x-tools" 2>/dev/null; then
    chmod +x "$BIN_DIR/h4x-tools" 2>/dev/null || as_root chmod +x "$BIN_DIR/h4x-tools" 2>/dev/null || true
  else
    printf '%s\n' "$body" | as_root tee "$BIN_DIR/h4x-tools" >/dev/null 2>&1 || warn "could not write $BIN_DIR/h4x-tools"
    as_root chmod +x "$BIN_DIR/h4x-tools" 2>/dev/null || true
  fi
  case "$(uname -s 2>/dev/null || true)" in
    MINGW*|MSYS*|CYGWIN*)
      printf '@echo off\r\ncd /d "%s"\r\n"%s" "%s" %%*\r\n' "$d" "$vpy" "$d/h4xtools.py" > "$BIN_DIR/h4x-tools.cmd" 2>/dev/null || true
      ;;
  esac
  say "h4x_tools clone: $d -> $BIN_DIR/h4x-tools ($(basename "$vpy"))"
  return 0
}

say "provisioning capture engines (missing:${CURRENT_MISSING:- none})"
if [ "$SKIP_APT" != "1" ]; then
  apt_install
  metasploit_install
else
  say "apt step skipped (--no-apt)"
fi
mimikatz_install
mimikatz_tool_line
if [ "$SKIP_GIT" != "1" ]; then
  git_install
else
  say "git step skipped (--no-git)"
fi
h4x_tools_install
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
