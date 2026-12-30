#!/usr/bin/env bash
# Install every capture engine used by Loki's plugins/capture_engines.py.
# Debian / Raspberry Pi OS. Safe to re-run: apt first, then git/pip/build
# fallbacks for anything apt cannot supply, then a command -v check per binary.
#
# Usage: bash tools/install_capture_engines.sh [--auto] [--quiet]
#   --auto   non-interactive (runtime self-heal): sudo -n only, no prompts.
set -u

AUTO=0
QUIET=0
for arg in "$@"; do
  case "$arg" in
    --auto|--non-interactive) AUTO=1 ;;
    --quiet|-q) QUIET=1 ;;
  esac
done

# SSH / systemd-less shells often omit the sbin dirs where iw, gpsd and kismet live.
export PATH="$PATH:/usr/local/sbin:/usr/sbin:/sbin"

log() { if [ "$QUIET" = "0" ]; then echo "$@"; fi; }
have() { command -v "$1" >/dev/null 2>&1; }

if [ "$(id -u)" = "0" ]; then
  SUDO=""
elif [ "$AUTO" = "1" ]; then
  if sudo -n true 2>/dev/null; then SUDO="sudo -n"; else SUDO=""; fi
else
  SUDO="sudo"
fi

if [ -w /usr/local/bin ] || [ -n "$SUDO" ]; then
  BIN_DIR="/usr/local/bin"
  SRC_ROOT="/opt/loki-engines"
else
  BIN_DIR="$HOME/.local/bin"
  SRC_ROOT="$HOME/.local/src/loki-engines"
  mkdir -p "$BIN_DIR" 2>/dev/null || true
fi
export PATH="$BIN_DIR:$HOME/.local/bin:$PATH"
mkdir -p "$SRC_ROOT" 2>/dev/null || SRC_ROOT="$HOME/.local/src/loki-engines"
mkdir -p "$SRC_ROOT" 2>/dev/null || true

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

apt_install() {
  for pkg in "$@"; do
    if [ "$(id -u)" != "0" ] && [ -z "$SUDO" ]; then
      log "  [apt] skipped $pkg (no passwordless sudo in auto mode)"
      continue
    fi
    $SUDO apt-get install -y --no-install-recommends "$pkg" >/dev/null 2>&1 || log "  [apt] $pkg unavailable"
  done
}

KISMET_REPO_BASE="https://www.kismetwireless.net/repos/apt/release"
KISMET_KEY_URL="https://www.kismetwireless.net/repos/kismet-release.gpg.key"

kismet_repo_ensure() {
  # Debian 13 (trixie) dropped kismet from apt; add Kismet's own repo for this release.
  local cand="" codename="" tmp keyfile
  if have apt-cache; then
    cand="$(apt-cache policy kismet 2>/dev/null | awk '/Candidate:/{print $2; exit}')"
  fi
  if [ -n "$cand" ] && [ "$cand" != "(none)" ]; then return 0; fi
  if [ "$(id -u)" != "0" ] && [ -z "$SUDO" ]; then return 0; fi
  if [ -r /etc/os-release ]; then
    codename="$(. /etc/os-release 2>/dev/null; printf '%s' "${VERSION_CODENAME:-}")"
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
  $SUDO mkdir -p /usr/share/keyrings /etc/apt/sources.list.d 2>/dev/null || true
  keyfile="/usr/share/keyrings/kismet-archive-keyring.gpg"
  if ! { have gpg && $SUDO gpg --batch --yes --quiet --dearmor -o "$keyfile" "$tmp" >/dev/null 2>&1; }; then
    keyfile="/usr/share/keyrings/kismet-archive-keyring.asc"
    $SUDO cp "$tmp" "$keyfile" 2>/dev/null || {
      rm -f "$tmp" 2>/dev/null || true
      log "  [kismet] could not store the Kismet apt key; keeping the fallback"
      return 0
    }
  fi
  rm -f "$tmp" 2>/dev/null || true
  if ! printf 'deb [signed-by=%s] %s/%s %s main\n' "$keyfile" "$KISMET_REPO_BASE" "$codename" "$codename" | \
      $SUDO tee /etc/apt/sources.list.d/kismet.list >/dev/null 2>&1; then
    log "  [kismet] could not write /etc/apt/sources.list.d/kismet.list; keeping the fallback"
    return 0
  fi
  log "  [kismet] added Kismet's apt repo for $codename"
  $SUDO apt-get update -qq >/dev/null 2>&1 || true
}

log "[loki] installing capture engines (apt + git/pip fallbacks)..."
if [ "$(id -u)" = "0" ] || [ -n "$SUDO" ]; then
  if have apt-get; then
    if [ "$AUTO" = "1" ] && have timeout; then
      $SUDO timeout 90 apt-get update -qq >/dev/null 2>&1 || true
    elif [ "$AUTO" = "0" ]; then
      $SUDO apt-get update -qq || true
    fi
    # One package per call so a missing package never cancels the rest.
    apt_install hcxdumptool hcxtools bettercap kismet wifite hashcat \
      gpsd gpsd-clients aircrack-ng reaver pixiewps \
      iw wireless-tools python3-pip git unzip curl ca-certificates \
      build-essential libssl-dev pkg-config
    if ! have kismet; then
      kismet_repo_ensure
      if apt-cache policy kismet 2>/dev/null | grep -q 'Candidate: [^(]'; then
        apt_install kismet
      fi
    fi
  fi
fi

# wifite2: apt package lags; fall back to git clone, then pip.
if ! have wifite; then
  if git_clone https://github.com/derv82/wifite2 "$SRC_ROOT/wifite2"; then
    link_bin "$SRC_ROOT/wifite2/Wifite.py" wifite
    chmod +x "$SRC_ROOT/wifite2/Wifite.py" 2>/dev/null || true
  fi
fi
if ! have wifite && have python3; then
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

# hcxtools (hcxpcapngtool) from source when apt failed.
# Debian 13 ships hcxpcapngtool but no "hcxtool" binary; the plugin only needs hcxpcapngtool.
if ! have hcxpcapngtool; then
  apt_install libcurl4-openssl-dev libssl-dev zlib1g-dev
  if have make && git_clone https://github.com/ZerBea/hcxtools "$SRC_ROOT/hcxtools"; then
    (cd "$SRC_ROOT/hcxtools" && $SUDO make -j"$(nproc 2>/dev/null || echo 1)" >/dev/null 2>&1 && \
      $SUDO make install >/dev/null 2>&1) || log "  [build] hcxtools build failed"
  fi
fi

# hcxdumptool from source when apt failed
if ! have hcxdumptool; then
  if have make && git_clone https://github.com/ZerBea/hcxdumptool "$SRC_ROOT/hcxdumptool"; then
    (cd "$SRC_ROOT/hcxdumptool" && $SUDO make -j"$(nproc 2>/dev/null || echo 1)" >/dev/null 2>&1 && \
      $SUDO make install >/dev/null 2>&1) || log "  [build] hcxdumptool build failed"
  fi
fi

# bettercap: go install, else GitHub release zip
if ! have bettercap; then
  if have go; then
    $SUDO go install github.com/bettercap/bettercap@latest >/dev/null 2>&1 || true
    if [ -x "$(go env GOPATH 2>/dev/null)/bin/bettercap" ]; then
      install_bin "$(go env GOPATH)/bin/bettercap" bettercap
    fi
  fi
  if ! have bettercap && have curl && have unzip; then
    case "$(uname -m)" in
      x86_64) bc_asset="bettercap_linux_amd64.zip" ;;
      aarch64|arm64) bc_asset="bettercap_linux_arm64.zip" ;;
      armv7l|armv6l) bc_asset="bettercap_linux_armv6.zip" ;;
      *) bc_asset="" ;;
    esac
    if [ -n "$bc_asset" ]; then
      bc_tmp="$(mktemp -d)"
      if curl -fsSL --max-time 120 "https://github.com/bettercap/bettercap/releases/latest/download/$bc_asset" -o "$bc_tmp/bettercap.zip"; then
        unzip -o -q "$bc_tmp/bettercap.zip" -d "$bc_tmp" >/dev/null 2>&1 || true
        bc_bin="$(find "$bc_tmp" -type f -name bettercap | head -n 1)"
        if [ -n "$bc_bin" ]; then install_bin "$bc_bin" bettercap; fi
      fi
      rm -rf "$bc_tmp"
    fi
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

# aircrack-ng: source build fallback when apt failed (skipped in --auto)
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

# ESP32 Marauder stays hardware-only: flash the devboard on the Flipper Zero,
# it is not an apt package.

# Required = the binaries every native engine recruits (see ENGINES in capture_engines.py).
REQUIRED_BINS=(bettercap hcxdumptool hcxpcapngtool kismet wifite airgeddon hashcat gpspipe gpsd aircrack-ng)
OPTIONAL_BINS=(iw airmon-ng hcxhashtool hcxtool unzip curl)
INSTALLED=()
FALLBACK=()

log ""
log "[loki] engine check (command -v):"
for bin in "${REQUIRED_BINS[@]}"; do
  if have "$bin"; then
    log "  [ok]       $bin -> $(command -v "$bin")"
    INSTALLED+=("$bin")
  else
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
  printf ']\n}\n'
} > "$REPORT" 2>/dev/null || true

log "[loki] $(( ${#INSTALLED[@]} + 0 )) installed, $(( ${#FALLBACK[@]} + 0 )) on Python fallback -> $REPORT"
log "[loki] done. Restart Loki with: sudo systemctl restart loki"
exit 0
