#!/usr/bin/env bash
# Install every capture engine used by Loki's plugins/capture_engines.py.
# Debian / Raspberry Pi OS.
set -u

echo "[loki] installing capture engines..."
sudo apt-get update
sudo apt-get install -y \
  hcxdumptool hcxtools kismet bettercap wifite hashcat \
  gpsd gpsd-clients aircrack-ng reaver pixiewps \
  python3-pip git

# wifite2: the apt package can lag; fall back to the git checkout.
if ! command -v wifite >/dev/null 2>&1; then
  sudo git clone --depth 1 https://github.com/derv82/wifite2 /opt/wifite2
  sudo ln -sf /opt/wifite2/Wifite.py /usr/local/bin/wifite
fi

# airgeddon
if ! command -v airgeddon >/dev/null 2>&1; then
  sudo git clone --depth 1 https://github.com/v1s1t0r1sh3r3/airgeddon /opt/airgeddon
  sudo ln -sf /opt/airgeddon/airgeddon.sh /usr/local/bin/airgeddon
fi

# display-password QR + pcap timestamps
python3 -m pip install qrcode dpkt 2>/dev/null || true

# ESP32 Marauder: flash the WiFi devboard attached to the Flipper Zero, not an apt package.
echo
echo "[loki] engine check:"
for bin in bettercap hcxdumptool hcxpcapngtool kismet wifite airgeddon hashcat gpspipe; do
  if command -v "$bin" >/dev/null 2>&1; then
    echo "  [ok]      $bin"
  else
    echo "  [missing] $bin"
  fi
done
echo "[loki] done. Restart Loki with: sudo systemctl restart loki"
