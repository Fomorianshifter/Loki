#!/usr/bin/env bash
# Install every capture engine used by Loki's plugins/capture_engines.py.
# Debian / Raspberry Pi OS. Safe to re-run: apt packages already installed
# are skipped, git clones are reused, pip packages satisfied are no-ops and
# every step tolerates failure. The engine id/bin list comes from
# tools/engine_ids.txt (generated from plugins/capture_engines.py).
#
# Usage: bash tools/install_capture_engines.sh [--auto] [--quiet] [--list-engines]
#   --auto          non-interactive (runtime self-heal): sudo -n only, no prompts.
#   --list-engines  print the engine ids from tools/engine_ids.txt and exit.
set -euo pipefail

AUTO=0
QUIET=0
LIST_ENGINES=0
for arg in "$@"; do
  case "$arg" in
    --auto|--non-interactive) AUTO=1 ;;
    --quiet|-q) QUIET=1 ;;
    --list-engines) LIST_ENGINES=1 ;;
    -h|--help)
      awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"
      exit 0
      ;;
  esac
done

# Rapid7 installer timeout (seconds) and kill switch for the metasploit fallback.
MSF_TIMEOUT="${LOKI_MSF_TIMEOUT:-900}"
case "$MSF_TIMEOUT" in ''|*[!0-9]*) MSF_TIMEOUT=900 ;; esac
MSF_INSTALL="${LOKI_MSF_INSTALL:-1}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MANIFEST="${LOKI_ENGINE_IDS:-$SCRIPT_DIR/engine_ids.txt}"

# SSH / systemd-less shells often omit the sbin dirs where iw, gpsd and kismet live.
export PATH="$PATH:/usr/local/sbin:/usr/sbin:/sbin"

log() { if [ "$QUIET" = "0" ]; then echo "$@"; fi; }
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
  if [ -r "$MANIFEST" ]; then
    cat "$MANIFEST"
    return 0
  fi
  if command -v python3 >/dev/null 2>&1 && [ -r "$SCRIPT_DIR/engine_ids.py" ]; then
    python3 "$SCRIPT_DIR/engine_ids.py" --tsv 2>/dev/null
    return 0
  fi
  return 1
}
MANIFEST_TEXT="$(load_manifest_text || true)"

if [ "$LIST_ENGINES" = "1" ]; then
  printf '%s\n' "$MANIFEST_TEXT" | awk -F'\t' '!/^#/ && NF && $1 != "" {print $1}'
  exit 0
fi

if [ "$(id -u)" = "0" ] || [ "${LOKI_NO_SUDO:-0}" = "1" ]; then
  SUDO=""
elif [ "$AUTO" = "1" ]; then
  if have sudo && sudo -n true 2>/dev/null; then SUDO="sudo -n"; else SUDO=""; fi
else
  SUDO="sudo"
fi

if [ -n "${LOKI_BIN_DIR:-}" ]; then
  BIN_DIR="$LOKI_BIN_DIR"
  if [ -n "${LOKI_SRC_ROOT:-}" ]; then SRC_ROOT="$LOKI_SRC_ROOT"; else SRC_ROOT="$HOME/.local/src/loki-engines"; fi
elif [ -w /usr/local/bin ] || [ -n "$SUDO" ]; then
  BIN_DIR="/usr/local/bin"
  SRC_ROOT="${LOKI_SRC_ROOT:-/opt/loki-engines}"
else
  BIN_DIR="$HOME/.local/bin"
  SRC_ROOT="${LOKI_SRC_ROOT:-$HOME/.local/src/loki-engines}"
fi
mkdir -p "$BIN_DIR" 2>/dev/null || true
export PATH="$BIN_DIR:$HOME/.local/bin:$PATH"
mkdir -p "$SRC_ROOT" 2>/dev/null || { SRC_ROOT="$HOME/.local/src/loki-engines"; mkdir -p "$SRC_ROOT" 2>/dev/null || true; }

install_bin() {
  # install_bin <file> <name>
  local src="$1" name="$2"
  if [ -w "$BIN_DIR" ]; then
    install -m 0755 "$src" "$BIN_DIR/$name" 2>/dev/null || cp "$src" "$BIN_DIR/$name" 2>/dev/null || true
  else
    $SUDO install -m 0755 "$src" "$BIN_DIR/$name" 2>/dev/null || true
  fi
}

link_bin() {
  # link_bin <target> <name>: symlink into BIN_DIR, elevating when it is not writable
  local target="$1" name="$2"
  if [ -w "$BIN_DIR" ]; then
    ln -sf "$target" "$BIN_DIR/$name" 2>/dev/null || true
  else
    $SUDO ln -sf "$target" "$BIN_DIR/$name" 2>/dev/null || true
  fi
}

git_clone() {
  # git_clone <url> <dir>
  local url="$1" dir="$2"
  if [ -d "$dir/.git" ]; then
    $SUDO git -C "$dir" pull --ff-only >/dev/null 2>&1 || true
  else
    $SUDO git clone --depth 1 "$url" "$dir" >/dev/null 2>&1 || return 1
  fi
  return 0
}

pkg_installed() {
  # pkg_installed <pkg>: true only when dpkg-query reports it installed
  have dpkg-query || return 1
  local status
  status="$(dpkg-query -W -f='${Status}' "$1" 2>/dev/null || true)"
  case "$status" in
    *"install ok installed"*) return 0 ;;
  esac
  return 1
}

apt_candidate() {
  # apt_candidate <pkg>: prints the apt candidate version when apt knows the package
  have apt-cache || return 0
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

apt_install() {
  for pkg in "$@"; do
    if [ "$(id -u)" != "0" ] && [ -z "$SUDO" ]; then
      log "  [apt] skipped $pkg (no passwordless sudo in auto mode)"
      continue
    fi
    if $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "$pkg" >/dev/null 2>&1; then
      log "  [apt] installed $pkg"
    else
      log "  [apt] $pkg unavailable"
    fi
  done
}

KISMET_REPO_BASE="https://www.kismetwireless.net/repos/apt/release"
KISMET_KEY_URL="https://www.kismetwireless.net/repos/kismet-release.gpg.key"
MSF_INSTALL_URL="https://raw.githubusercontent.com/rapid7/metasploit-omnibus/master/config/templates/metasploit-framework-wrappers/msfupdate.erb"
KISMET_KEYRING_DIR="${LOKI_APT_KEYRING_DIR:-/usr/share/keyrings}"
KISMET_SOURCES_DIR="${LOKI_APT_SOURCES_DIR:-/etc/apt/sources.list.d}"
OS_RELEASE_FILE="${LOKI_OS_RELEASE:-/etc/os-release}"

kismet_repo_ensure() {
  # Debian 13 (trixie) dropped kismet from apt; add Kismet's own repo for this release.
  local cand="" codename="" tmp keyfile
  cand="$(apt_candidate kismet)"
  if [ -n "$cand" ]; then return 0; fi
  if [ "$(id -u)" != "0" ] && [ -z "$SUDO" ]; then return 0; fi
  if [ -n "${LOKI_OS_CODENAME:-}" ]; then
    codename="$LOKI_OS_CODENAME"
  elif [ -r "$OS_RELEASE_FILE" ]; then
    codename="$(. "$OS_RELEASE_FILE" 2>/dev/null; printf '%s' "${VERSION_CODENAME:-}" || true)"
  fi
  if [ -z "$codename" ]; then
    log "  [kismet] apt has no kismet and the distro codename is unknown; keeping the fallback"
    return 0
  fi
  tmp="$(mktemp "${TMPDIR:-/tmp}/kismet-key.XXXXXX" 2>/dev/null || echo "/tmp/kismet-key.$$")"
  if have curl; then
    curl -fsSL --max-time 30 "$KISMET_KEY_URL" -o "$tmp" >/dev/null 2>&1 || true
  elif have wget; then
    wget -q -T 30 -O "$tmp" "$KISMET_KEY_URL" >/dev/null 2>&1 || true
  fi
  if [ ! -s "$tmp" ]; then
    rm -f "$tmp" 2>/dev/null || true
    log "  [kismet] could not download the Kismet apt key; keeping the fallback"
    return 0
  fi
  $SUDO mkdir -p "$KISMET_KEYRING_DIR" "$KISMET_SOURCES_DIR" 2>/dev/null || true
  keyfile="$KISMET_KEYRING_DIR/kismet-archive-keyring.gpg"
  if ! { have gpg && $SUDO gpg --batch --yes --quiet --dearmor -o "$keyfile" "$tmp" >/dev/null 2>&1; }; then
    keyfile="$KISMET_KEYRING_DIR/kismet-archive-keyring.asc"
    $SUDO cp "$tmp" "$keyfile" 2>/dev/null || {
      rm -f "$tmp" 2>/dev/null || true
      log "  [kismet] could not store the Kismet apt key; keeping the fallback"
      return 0
    }
  fi
  rm -f "$tmp" 2>/dev/null || true
  if ! printf 'deb [signed-by=%s] %s/%s %s main\n' "$keyfile" "$KISMET_REPO_BASE" "$codename" "$codename" | \
      $SUDO tee "$KISMET_SOURCES_DIR/kismet.list" >/dev/null 2>&1; then
    log "  [kismet] could not write $KISMET_SOURCES_DIR/kismet.list; keeping the fallback"
    return 0
  fi
  log "  [kismet] added Kismet's apt repo for $codename"
  $SUDO apt-get update -qq >/dev/null 2>&1 || true
}

gnu_timeout_available() {
  # True only for GNU coreutils timeout (Windows' timeout.exe is not compatible).
  have timeout || return 1
  local version
  version="$(timeout --version 2>/dev/null || true)"
  case "$version" in
    *coreutils*|*Coreutils*|*GNU*) return 0 ;;
  esac
  return 1
}

fetch_file() {
  # fetch_file <url> <dest>: curl or wget; returns 1 offline or without a downloader
  local url="$1" dest="$2"
  if have curl; then
    curl -fsSL --max-time 60 "$url" -o "$dest" >/dev/null 2>&1 || return 1
  elif have wget; then
    wget -q -T 60 -O "$dest" "$url" >/dev/null 2>&1 || return 1
  else
    return 1
  fi
  [ -s "$dest" ]
}

metasploit_install() {
  # metasploit-framework: apt package where available (Kali), else Rapid7's
  # official installer (msfupdate.erb). Checked against the live Rapid7
  # endpoints (2026-12-31): the script adds
  # downloads.metasploit.com/.../apt (codename "lucid", i386/amd64/armhf/
  # arm64) and needs gpg, curl/wget and apt-get. Guarded: skipped in --auto
  # (boot-time stays short), when disabled (LOKI_MSF_INSTALL=0), without
  # root/sudo, without curl/wget, without gpg (gnupg is in APT_PACKAGES), on
  # architectures Rapid7 does not build for, when the download fails, and when
  # the download is not the installer (captive portal HTML page). Re-run is a
  # no-op once msfconsole resolves.
  if have msfconsole; then return 0; fi
  if [ "$MSF_INSTALL" != "1" ]; then
    log "  [msf] msfconsole absent; Rapid7 installer disabled (LOKI_MSF_INSTALL=0); Python stand-in stays active"
    return 0
  fi
  if [ "$AUTO" = "1" ]; then
    log "  [msf] msfconsole absent; Rapid7 installer skipped in --auto (Python stand-in stays active)"
    return 0
  fi
  if [ "$(id -u)" != "0" ] && [ -z "$SUDO" ]; then
    log "  [msf] msfconsole absent; no root/sudo, Rapid7 installer skipped (Python stand-in stays active)"
    return 0
  fi
  if ! have curl && ! have wget; then
    log "  [msf] msfconsole absent and neither curl nor wget is installed; Python stand-in stays active"
    return 0
  fi
  local arch
  arch="$(uname -m 2>/dev/null || echo unknown)"
  case "$arch" in
    x86_64|amd64|i386|i686|armv7l|armv8l|aarch64|arm64|armhf) ;;
    *)
      log "  [msf] Rapid7 publishes no metasploit-framework package for '$arch'; Python stand-in stays active"
      return 0
      ;;
  esac
  if ! have gpg; then
    log "  [msf] gpg (package gnupg) is missing and the Rapid7 installer needs it; Python stand-in stays active"
    return 0
  fi
  local tmp rc=0
  tmp="$(mktemp "${TMPDIR:-/tmp}/msfinstall.XXXXXX" 2>/dev/null || echo "/tmp/msfinstall.$$")"
  if ! fetch_file "$MSF_INSTALL_URL" "$tmp"; then
    rm -f "$tmp" 2>/dev/null || true
    log "  [msf] could not download the Rapid7 installer (offline?); Python stand-in stays active"
    return 0
  fi
  # A captive portal / proxy error page can come back as HTTP 200: never run
  # something that is not the Rapid7 installer.
  if ! grep -q 'downloads.metasploit.com' "$tmp" 2>/dev/null || ! grep -q 'install_deb' "$tmp" 2>/dev/null; then
    rm -f "$tmp" 2>/dev/null || true
    log "  [msf] downloaded file is not the Rapid7 installer (captive portal?); Python stand-in stays active"
    return 0
  fi
  chmod 755 "$tmp" 2>/dev/null || true
  if gnu_timeout_available; then
    $SUDO timeout "$MSF_TIMEOUT" bash "$tmp" >/dev/null 2>&1 || rc=$?
  else
    $SUDO bash "$tmp" >/dev/null 2>&1 || rc=$?
  fi
  rm -f "$tmp" 2>/dev/null || true
  if have msfconsole; then
    log "  [msf] Rapid7 installer finished; msfconsole -> $(command -v msfconsole)"
  elif [ "$rc" = "124" ]; then
    log "  [msf] Rapid7 installer timed out after ${MSF_TIMEOUT}s; Python stand-in stays active"
  elif [ "$rc" != "0" ]; then
    log "  [msf] Rapid7 installer failed (rc=$rc); Python stand-in stays active"
  else
    log "  [msf] Rapid7 installer finished but msfconsole is still not on PATH; Python stand-in stays active"
  fi
  return 0
}

APT_PACKAGES=(hcxtools bettercap kismet wifite hashcat
  gpsd gpsd-clients aircrack-ng reaver pixiewps
  iw wireless-tools python3-pip git unzip curl ca-certificates gnupg
  build-essential libssl-dev pkg-config)

log "[loki] installing capture engines (apt + git/pip fallbacks)..."
if [ "$(id -u)" = "0" ] || [ -n "$SUDO" ]; then
  if have apt-get; then
    APT_WANTED=()
    MSF_APT_PENDING=0
    for pkg in "${APT_PACKAGES[@]}"; do
      if ! pkg_installed "$pkg"; then APT_WANTED+=("$pkg"); fi
    done
    # metasploit-framework only exists in Kali's repo; elsewhere Rapid7 covers
    # it. The candidate is checked AFTER apt-get update: a fresh image ships
    # with empty apt lists, so a pre-update check would silently miss Kali.
    if ! pkg_installed metasploit-framework && [ -z "$(apt_candidate metasploit-framework)" ]; then
      MSF_APT_PENDING=1
    fi
    if ! pkg_installed metasploit-framework && [ "$MSF_APT_PENDING" = "0" ]; then
      APT_WANTED+=(metasploit-framework)
    fi
    if [ "${#APT_WANTED[@]}" -gt 0 ] || { [ "$MSF_APT_PENDING" = "1" ] && ! apt_lists_ready; }; then
      if [ "$AUTO" = "1" ] && have timeout; then
        $SUDO timeout 90 apt-get update -qq >/dev/null 2>&1 || true
      elif [ "$AUTO" = "0" ]; then
        $SUDO apt-get update -qq || true
      fi
    fi
    if [ "$MSF_APT_PENDING" = "1" ] && [ -n "$(apt_candidate metasploit-framework)" ]; then
      APT_WANTED+=(metasploit-framework)
    fi
    if [ "${#APT_WANTED[@]}" -gt 0 ]; then
      case " ${APT_WANTED[*]} " in
        *" kismet "*) kismet_repo_ensure ;;
      esac
      # Bulk first (one apt call at boot), then one package per call so a
      # missing package never cancels the rest.
      if $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${APT_WANTED[@]}" >/dev/null 2>&1; then
        log "  [apt] installed ${#APT_WANTED[@]} package(s)"
      else
        log "  [apt] bulk install failed; retrying packages one at a time"
        apt_install "${APT_WANTED[@]}"
      fi
    else
      log "  [apt] all packages already installed"
    fi
  fi
fi

# wifite2: apt's wifite package is the wifite2 line; when apt did not supply
# it, clone kimocoder/wifite2 (the maintained wifite2 fork) and write a
# launcher wrapper (wifite.py imports the wifite package from the clone, so a
# plain symlink into BIN_DIR would lose sys.path[0]).
wifite2_launcher() {
  # wifite2_launcher <repo-dir>: write BIN_DIR/wifite2 (and wifite when absent)
  local repo="$1" launcher="" name="" body=""
  if [ -f "$repo/wifite.py" ]; then launcher="$repo/wifite.py"
  elif [ -f "$repo/Wifite.py" ]; then launcher="$repo/Wifite.py"
  elif [ -f "$repo/bin/wifite" ]; then launcher="$repo/bin/wifite"
  else return 1
  fi
  body="$(printf '#!/bin/sh\nexec python3 "%s" "$@"\n' "$launcher")"
  for name in wifite2 wifite; do
    if [ "$name" = "wifite" ] && have wifite; then continue; fi
    if [ -w "$BIN_DIR" ]; then
      printf '%s\n' "$body" > "$BIN_DIR/$name" 2>/dev/null || true
      chmod +x "$BIN_DIR/$name" 2>/dev/null || true
    else
      printf '%s\n' "$body" | $SUDO tee "$BIN_DIR/$name" >/dev/null 2>&1 || true
      $SUDO chmod +x "$BIN_DIR/$name" 2>/dev/null || true
    fi
  done
  return 0
}
if ! have wifite && ! have wifite2; then
  if git_clone https://github.com/kimocoder/wifite2 "$SRC_ROOT/wifite2"; then
    wifite2_launcher "$SRC_ROOT/wifite2" || log "  [wifite2] no launcher found in $SRC_ROOT/wifite2"
  fi
fi
if ! have wifite && ! have wifite2 && have python3; then
  python3 -m pip install --user --quiet --break-system-packages wifite >/dev/null 2>&1 || \
    python3 -m pip install --user --quiet wifite >/dev/null 2>&1 || true
fi

# airgeddon
if ! have airgeddon; then
  if git_clone https://github.com/v1s1t0r1sh3r3/airgeddon "$SRC_ROOT/airgeddon"; then
    link_bin "$SRC_ROOT/airgeddon/airgeddon.sh" airgeddon
    chmod +x "$SRC_ROOT/airgeddon/airgeddon.sh" 2>/dev/null || true
  fi
fi

# metasploit-framework: apt handled above; Rapid7 installer is the guarded fallback.
metasploit_install


# mimikatz from a source clone: git clone https://github.com/gentilkiwi/mimikatz
# into the Loki checkout (the Pi has it at /opt/loki/mimikatz).  When the clone
# carries a mimikatz.exe (x64/, Win32/ or an extracted mimikatz_trunk.zip) and
# wine is available, BIN_DIR/mimikatz (and mimikatz-clone) become tiny wine
# wrappers so the engine and a shell can run the clone's exe.
mimikatz_clone_dir() {
  local root cand repo_root=""
  repo_root="$(cd "$SCRIPT_DIR/.." 2>/dev/null && pwd || true)"
  for root in "${LOKI_MIMIKATZ_CLONE:-}" "${LOKI_DIR:-/opt/loki}" "$repo_root"; do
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
  local clone="" exe="" wine="" body="" nm=""
  clone="$(mimikatz_clone_dir || true)"
  [ -n "$clone" ] || return 1
  exe="$(mimikatz_clone_exe "$clone" || true)"
  if [ -z "$exe" ]; then
    log "  [mimikatz] clone $clone is source only (no x64/mimikatz.exe) - add a release x64/ or install pypykatz"
    return 1
  fi
  wine="${LOKI_WINE:-}"
  if [ -z "$wine" ]; then wine="$(command -v wine64 2>/dev/null || command -v wine 2>/dev/null || true)"; fi
  if [ -z "$wine" ]; then
    log "  [mimikatz] clone $clone has $(basename "$exe") but wine is missing (apt-get install -y wine64)"
    return 1
  fi
  body="$(printf '#!/bin/sh\nexec "%s" "%s" "$@"\n' "$wine" "$exe")"
  for nm in mimikatz mimikatz-clone; do
    if have "$nm"; then continue; fi
    if [ -w "$BIN_DIR" ]; then
      printf '%s\n' "$body" > "$BIN_DIR/$nm" 2>/dev/null || true
      chmod +x "$BIN_DIR/$nm" 2>/dev/null || true
    else
      printf '%s\n' "$body" | $SUDO tee "$BIN_DIR/$nm" >/dev/null 2>&1 || true
      $SUDO chmod +x "$BIN_DIR/$nm" 2>/dev/null || true
    fi
    case "$(uname -s 2>/dev/null || true)" in
      MINGW*|MSYS*|CYGWIN*)
        printf '@echo off\r\n"%s" "%s" %%*\r\n' "$wine" "$exe" > "$BIN_DIR/$nm.cmd" 2>/dev/null || true
        ;;
    esac
  done
  if have mimikatz || [ -x "$BIN_DIR/mimikatz" ]; then
    log "  [mimikatz] clone $exe -> $BIN_DIR/mimikatz (via $wine)"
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
  local repo_root="" target=""
  [ "${LOKI_SKIP_MIMIKATZ_CLONE:-0}" != "1" ] || return 1
  [ -z "$(mimikatz_clone_dir || true)" ] || return 1
  have git || return 1
  target="${LOKI_MIMIKATZ_TARGET:-}"
  if [ -z "$target" ]; then
    repo_root="$(cd "$SCRIPT_DIR/.." 2>/dev/null && pwd || true)"
    [ -n "$repo_root" ] || return 1
    target="$repo_root/mimikatz"
  fi
  if [ -e "$target" ] && [ ! -d "$target" ]; then return 1; fi
  log "  [mimikatz] git clone mimikatz -> $target"
  git_clone "$MIMIKATZ_REPO_URL" "$target" || return 1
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
  log "  [mimikatz] $line"
}

# mimikatz: Kali offers an apt package; elsewhere install pypykatz (the pure
# Python mimikatz: LSASS minidumps + SAM/SYSTEM/SECURITY hives) via pip and
# link its console script into BIN_DIR (pip's ~/.local/bin is not on the
# systemd service PATH).
mimikatz_install() {
  if have mimikatz || have mimikatz.exe || have pypykatz; then return 0; fi
  if mimikatz_clone_wrapper; then return 0; fi
  # --auto is the boot-time self-heal: no network clone, reuse any clone already there.
  if [ "$AUTO" != "1" ] && mimikatz_clone_repo && mimikatz_clone_wrapper; then return 0; fi
  if have apt-get && have apt-cache && [ -n "$(apt_candidate mimikatz)" ]; then
    apt_install mimikatz
    if have mimikatz || have mimikatz.exe; then return 0; fi
  fi
  if [ "${LOKI_SKIP_PIP:-0}" != "1" ] && have python3; then
    python3 -m pip install --user --quiet --break-system-packages pypykatz >/dev/null 2>&1 || \
      python3 -m pip install --user --quiet pypykatz >/dev/null 2>&1 || true
    local scripts cand
    scripts="$(python3 -c 'import sysconfig; print(sysconfig.get_path("scripts", "posix_user"))' 2>/dev/null || true)"
    for cand in "${scripts:-}/pypykatz" "${HOME:-}/.local/bin/pypykatz"; do
      if [ -x "$cand" ]; then link_bin "$cand" pypykatz; break; fi
    done
  fi
  return 0
}
mimikatz_install
mimikatz_tool_line
# h4x_tools: H4X-Tools (https://github.com/vil/H4X-Tools) - OSINT toolkit
# (h4xtools.py + tools/ + requirements.txt).  The clone lands in the Loki
# checkout ($PROJECT/h4x-tools -> /opt/loki/h4x-tools on the Pi); a .venv with
# requirements makes it runnable, and BIN_DIR/h4x-tools is a wrapper that cd's
# into the clone and execs the interpreter on h4xtools.py.  --auto only reuses
# an existing clone (no network, no pip); LOKI_SKIP_H4X_TOOLS=1 skips it.
H4X_TOOLS_URL="https://github.com/vil/H4X-Tools.git"
h4x_tools_clone_dir() {
  local cand
  for cand in "${LOKI_H4X_DIR:-}" "$SRC_ROOT/h4x-tools" "$SCRIPT_DIR/../h4x-tools" "$SCRIPT_DIR/../H4X-Tools" \
              "${LOKI_DIR:-/opt/loki}/h4x-tools" "${LOKI_OPT_DIR:-/opt}/h4x-tools" \
              "${HOME:-}/h4x-tools" "${HOME:-}/H4X-Tools"; do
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
    log "  [h4x] skipped (LOKI_SKIP_H4X_TOOLS=1)"
    return 0
  fi
  local d="" target="${LOKI_H4X_DIR:-$SRC_ROOT/h4x-tools}" venv="" vpy="" body=""
  d="$(h4x_tools_clone_dir || true)"
  if [ -z "$d" ]; then
    if [ "$AUTO" = "0" ] && have git; then
      if git_clone "$H4X_TOOLS_URL" "$target" && [ -f "$target/h4xtools.py" ]; then
        d="$target"
      fi
    fi
  fi
  if [ -z "$d" ]; then
    log "  [h4x] no H4X-Tools clone yet - git clone $H4X_TOOLS_URL $target (Python stand-in stays active)"
    return 0
  fi
  venv="$d/.venv"
  if [ ! -x "$venv/bin/python" ] && [ ! -x "$venv/Scripts/python.exe" ] && [ "$AUTO" = "0" ] \
     && [ "${LOKI_SKIP_PIP:-0}" != "1" ] && have python3; then
    python3 -m venv "$venv" >/dev/null 2>&1 || log "  [h4x] could not create $venv (install python3-venv)"
  fi
  if [ "$AUTO" = "0" ] && [ "${LOKI_SKIP_PIP:-0}" != "1" ] && [ -f "$d/requirements.txt" ] \
     && [ ! -f "$venv/requirements.loki-ok" ]; then
    vpy="$(h4x_tools_python "$d" || true)"
    case "$vpy" in
      "$d/.venv/"*|"$d/venv/"*) ;;
      *) vpy="" ;;
    esac
    if [ -n "$vpy" ]; then
      if have timeout; then
        timeout "${LOKI_H4X_PIP_TIMEOUT:-600}" "$vpy" -m pip install --quiet --disable-pip-version-check -r "$d/requirements.txt" >/dev/null 2>&1 || true
      else
        "$vpy" -m pip install --quiet --disable-pip-version-check -r "$d/requirements.txt" >/dev/null 2>&1 || true
      fi
      if "$vpy" -c 'import colorama' >/dev/null 2>&1; then
        : > "$venv/requirements.loki-ok" 2>/dev/null || true
      else
        log "  [h4x] requirements not installed yet (pip install -r $d/requirements.txt)"
      fi
    fi
  fi
  vpy="$(h4x_tools_python "$d" || true)"
  if [ -z "$vpy" ]; then
    log "  [h4x] clone $d has no python interpreter (install python3)"
    return 0
  fi
  body="$(printf '#!/bin/sh\ncd "%s" || exit 1\nexec "%s" "%s" "$@"\n' "$d" "$vpy" "$d/h4xtools.py")"
  if printf '%s\n' "$body" > "$BIN_DIR/h4x-tools" 2>/dev/null; then
    chmod +x "$BIN_DIR/h4x-tools" 2>/dev/null || $SUDO chmod +x "$BIN_DIR/h4x-tools" 2>/dev/null || true
  else
    printf '%s\n' "$body" | $SUDO tee "$BIN_DIR/h4x-tools" >/dev/null 2>&1 || log "  [h4x] could not write $BIN_DIR/h4x-tools"
    $SUDO chmod +x "$BIN_DIR/h4x-tools" 2>/dev/null || true
  fi
  case "$(uname -s 2>/dev/null || true)" in
    MINGW*|MSYS*|CYGWIN*)
      printf '@echo off\r\ncd /d "%s"\r\n"%s" "%s" %%*\r\n' "$d" "$vpy" "$d/h4xtools.py" > "$BIN_DIR/h4x-tools.cmd" 2>/dev/null || true
      ;;
  esac
  log "  [h4x] clone $d -> $BIN_DIR/h4x-tools ($(basename "$vpy"))"
  return 0
}
h4x_tools_install

# hcxtools (hcxpcapngtool) from source when apt failed.
# Debian 13 ships hcxpcapngtool but no "hcxtool" binary; the plugin only needs hcxpcapngtool.
if ! have hcxpcapngtool; then
  apt_install libcurl4-openssl-dev libssl-dev zlib1g-dev
  if have make && git_clone https://github.com/ZerBea/hcxtools "$SRC_ROOT/hcxtools"; then
    (cd "$SRC_ROOT/hcxtools" && $SUDO make -j"$(nproc 2>/dev/null || echo 1)" >/dev/null 2>&1 && \
      $SUDO make install >/dev/null 2>&1) || log "  [build] hcxtools build failed"
  fi
fi

# bettercap: go install, else GitHub release zip
if ! have bettercap; then
  if have go; then
    GOPATH_DIR="$(go env GOPATH 2>/dev/null || true)"
    $SUDO go install github.com/bettercap/bettercap@latest >/dev/null 2>&1 || true
    if [ -n "$GOPATH_DIR" ] && [ -x "$GOPATH_DIR/bin/bettercap" ]; then
      install_bin "$GOPATH_DIR/bin/bettercap" bettercap
    fi
  fi
  if ! have bettercap && have curl && have unzip; then
    bc_asset=""
    case "$(uname -m)" in
      x86_64) bc_asset="bettercap_linux_amd64.zip" ;;
      aarch64|arm64) bc_asset="bettercap_linux_arm64.zip" ;;
      armv7l|armv6l) bc_asset="bettercap_linux_armv6.zip" ;;
    esac
    bc_tmp="$(mktemp -d 2>/dev/null || true)"
    if [ -n "$bc_asset" ] && [ -n "$bc_tmp" ]; then
      if curl -fsSL --max-time 120 "https://github.com/bettercap/bettercap/releases/latest/download/$bc_asset" -o "$bc_tmp/bettercap.zip" >/dev/null 2>&1; then
        unzip -o -q "$bc_tmp/bettercap.zip" -d "$bc_tmp" >/dev/null 2>&1 || true
        bc_bin="$(find "$bc_tmp" -type f -name bettercap 2>/dev/null | head -n 1 || true)"
        if [ -n "$bc_bin" ]; then install_bin "$bc_bin" bettercap; fi
      fi
    fi
    if [ -n "$bc_tmp" ]; then rm -rf "$bc_tmp" 2>/dev/null || true; fi
  fi
fi

# kismet: not packaged on Debian 13 (trixie) / newer Raspberry Pi OS, so when
# apt cannot supply it compile it from source with its documented build deps.
KISMET_BUILD_DEPS=(libsqlite3-dev libpcre2-dev libmicrohttpd-dev libnl-3-dev libnl-genl-3-dev \
  libpcap-dev libprotobuf-c-dev protobuf-c-compiler libsodium-dev libcap-dev libbluetooth-dev \
  libwebsockets-dev libmosquitto-dev zlib1g-dev libdw-dev libelf-dev libnm-dev libusb-1.0-0-dev \
  librtlsdr-dev python3-setuptools python3-protobuf python3-numpy python3-serial python3-usb \
  python3-websockets)
if ! have kismet && have g++ && have make; then
  apt_install "${KISMET_BUILD_DEPS[@]}"
  if git_clone https://github.com/kismetwireless/kismet "$SRC_ROOT/kismet"; then
    (cd "$SRC_ROOT/kismet" && \
      timeout 300 ./configure --prefix=/usr/local --disable-lmsensors >/dev/null 2>&1 && \
      timeout 1200 make -j"$(nproc 2>/dev/null || echo 1)" >/dev/null 2>&1 && \
      timeout 300 $SUDO make install >/dev/null 2>&1) || \
      log "  [build] kismet build failed (Python scan fallback stays active)"
  fi
fi

# hashcat: source build fallback when apt failed (skipped in --auto)
if ! have hashcat && [ "$AUTO" = "0" ] && have make; then
  if git_clone https://github.com/hashcat/hashcat "$SRC_ROOT/hashcat"; then
    (cd "$SRC_ROOT/hashcat" && $SUDO make -j"$(nproc 2>/dev/null || echo 1)" >/dev/null 2>&1 && \
      $SUDO make install >/dev/null 2>&1) || log "  [build] hashcat build failed (Python cracker fallback stays active)"
  fi
fi

# aircrack-ng: ships airodump-ng (the airodump engine) and airmon-ng; source
# build fallback when apt failed (skipped in --auto)
if ! have aircrack-ng && [ "$AUTO" = "0" ] && have make; then
  if git_clone https://github.com/aircrack-ng/aircrack-ng "$SRC_ROOT/aircrack-ng"; then
    (cd "$SRC_ROOT/aircrack-ng" && autoreconf -i >/dev/null 2>&1 && ./configure >/dev/null 2>&1 && \
      make -j"$(nproc 2>/dev/null || echo 1)" >/dev/null 2>&1 && $SUDO make install >/dev/null 2>&1) || \
      log "  [build] aircrack-ng build failed (Python cracker fallback stays active)"
  fi
fi

# pyserial for the Python GPS serial reader; requests for cloud uploads
if [ "${LOKI_SKIP_PIP:-0}" != "1" ] && have python3; then
  python3 -m pip install --user --quiet --break-system-packages pyserial requests >/dev/null 2>&1 || \
    python3 -m pip install --user --quiet pyserial requests >/dev/null 2>&1 || true
fi

# display-password QR + pcap timestamps
if [ "${LOKI_SKIP_PIP:-0}" != "1" ] && have python3; then
  python3 -m pip install --user --quiet --break-system-packages qrcode dpkt >/dev/null 2>&1 || \
    python3 -m pip install --user --quiet qrcode dpkt >/dev/null 2>&1 || true
fi

# ESP32 Marauder: there is no apt package. Download the firmware repo (its
# Release Bins/ folder carries the .bin for the Flipper Zero devboard) and
# install the host-side `marauder` CLI (tools/marauder_cli.py) that the
# supervisor launches with the detected serial port; flashing the board is
# esptool + the .bin. Both steps are no-ops once they are in place.
if ! have marauder && have python3 && [ -f "$SCRIPT_DIR/marauder_cli.py" ]; then
  py_bin="$(command -v python3)"
  printf '#!/bin/sh\nexec "%s" "%s" "$@"\n' "$py_bin" "$SCRIPT_DIR/marauder_cli.py" > "$BIN_DIR/marauder" 2>/dev/null || true
  chmod +x "$BIN_DIR/marauder" 2>/dev/null || true
  case "$(uname -s 2>/dev/null || true)" in
    MINGW*|MSYS*|CYGWIN*)
      printf '@echo off\r\n"%s" "%s" %%*\r\n' "$py_bin" "$SCRIPT_DIR/marauder_cli.py" > "$BIN_DIR/marauder.cmd" 2>/dev/null || true
      ;;
  esac
fi
MARAUDER_SRC="${LOKI_MARAUDER_SRC:-$SRC_ROOT/ESP32Marauder}"
# The firmware repo download is skipped in --auto (boot-time self-heal has no
# network budget); run the installer by hand once to pull it.
if [ "$AUTO" = "0" ] && [ ! -d "$MARAUDER_SRC/.git" ] && have git; then
  git_clone https://github.com/justcallmekoko/ESP32Marauder "$MARAUDER_SRC" || \
    log "  [marauder] firmware repo download failed; retry on the next run"
fi

# Required = every engine's binaries from tools/engine_ids.txt (the generated
# mirror of ENGINES in capture_engines.py) plus the radio tools.  Each row
# lists the engine's alternative binary names ("wifite,wifite2"): any one of
# them satisfies the engine.
EXTRA_REQUIRED_BINS="gpsd gpspipe aircrack-ng"
first_present_bin() {
  # first_present_bin "a,b,c": print the first binary on PATH, else nothing
  local row="$1" b
  local IFS=','
  for b in $row; do
    if have "$b"; then printf '%s' "$b"; return 0; fi
  done
  return 1
}
REQUIRED_ROWS=()
while IFS= read -r row; do
  if [ -n "$row" ]; then REQUIRED_ROWS+=("$row"); fi
done < <(printf '%s\n' "$MANIFEST_TEXT" | awk -F'\t' '!/^#/ && NF && $1 != "" && $2 != "-" && $2 != "" && $4 != "hardware" {print $2}')
REQUIRED_NAMES=()
for row in "${REQUIRED_ROWS[@]}"; do REQUIRED_NAMES+=("${row%%,*}"); done
for bin in $EXTRA_REQUIRED_BINS; do
  case " ${REQUIRED_NAMES[*]:-} " in
    *" $bin "*) ;;
    *) REQUIRED_ROWS+=("$bin"); REQUIRED_NAMES+=("$bin") ;;
  esac
done
OPTIONAL_BINS=(iw airmon-ng hcxhashtool hcxtool unzip curl)
INSTALLED=()
FALLBACK=()

log ""
log "[loki] engine check (command -v):"
for row in "${REQUIRED_ROWS[@]}"; do
  hit="$(first_present_bin "$row" || true)"
  if [ -n "$hit" ]; then
    log "  [ok]       $hit -> $(command -v "$hit")"
    INSTALLED+=("$hit")
  else
    bin="${row%%,*}"
    log "  [fallback] $bin -> Python stdlib stand-in active"
    FALLBACK+=("$bin")
  fi
done
for bin in "${OPTIONAL_BINS[@]}"; do
  if have "$bin"; then
    log "  [ok]       $bin -> $(command -v "$bin")"
  else
    log "  [optional] $bin not installed"
  fi
done

REPORT="${LOKI_INSTALL_REPORT:-$HOME/.local/share/loki/capture_engines_install.json}"
mkdir -p "$(dirname "$REPORT")" 2>/dev/null || true
{
  printf '{\n  "updated": "%s",\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  printf '  "installed": ['
  sep=""
  for b in "${INSTALLED[@]}"; do printf '%s"%s"' "$sep" "$b"; sep=","; done
  printf '],\n  "fallback": ['
  sep=""
  for b in "${FALLBACK[@]}"; do printf '%s"%s"' "$sep" "$b"; sep=","; done
  printf '],\n  "engines": ['
  sep=""
  for b in $(printf '%s\n' "$MANIFEST_TEXT" | awk -F'\t' '!/^#/ && NF && $1 != "" {print $1}'); do
    printf '%s"%s"' "$sep" "$b"; sep=","
  done
  printf ']\n}\n'
} > "$REPORT" 2>/dev/null || true

log "[loki] $(( ${#INSTALLED[@]} + 0 )) installed, $(( ${#FALLBACK[@]} + 0 )) on Python fallback -> $REPORT"
log "[loki] done. Restart Loki with: sudo systemctl restart loki"
exit 0
