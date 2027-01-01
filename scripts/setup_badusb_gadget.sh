#!/usr/bin/env bash
# setup_badusb_gadget.sh — create a USB HID keyboard gadget for Loki BadUSB.
#
# Usage: sudo bash scripts/setup_badusb_gadget.sh [gadget-name]   (default: loki)
#
# Creates /sys/kernel/config/usb_gadget/<name> with one boot keyboard HID
# function and binds it to the first UDC, which gives /dev/hidg0. The Pi must
# be in USB peripheral (gadget) mode: use the USB-C power/data port and make
# sure /boot/firmware/config.txt (older images: /boot/config.txt) has
#   dtoverlay=dwc2,dr_mode=peripheral
# and that /boot/firmware/cmdline.txt carries modules-load=dwc2 in its single
# boot line. Reboot after editing those two files, then run this script once
# (it is idempotent and safe to re-run after a reboot).
set -euo pipefail

NAME="${1:-loki}"
GADGET_ROOT="${LOKI_USB_GADGET_ROOT:-/sys/kernel/config/usb_gadget}"
GADGET="$GADGET_ROOT/$NAME"

if [ ! -d /sys/kernel/config ]; then
    echo "configfs is not mounted at /sys/kernel/config (need root on Linux)" >&2
    exit 1
fi

modprobe libcomposite >/dev/null 2>&1 || true
mkdir -p "$GADGET"
cd "$GADGET"

echo 0x1d6b > idVendor          # Linux Foundation
echo 0x0104 > idProduct         # Multifunction Composite Gadget
echo 0x0100 > bcdDevice
echo 0x0200 > bcdUSB
echo 0x03 > bDeviceClass        # HID
echo 0x00 > bDeviceSubClass
echo 0x00 > bDeviceProtocol
echo 8 > bMaxPacketSize0
mkdir -p strings/0x409
echo "Loki" > strings/0x409/manufacturer
echo "Loki BadUSB Keyboard" > strings/0x409/product
echo "loki-badusb-0001" > strings/0x409/serialnumber

mkdir -p functions/hid.usb0
echo 1 > functions/hid.usb0/protocol    # keyboard
echo 1 > functions/hid.usb0/subclass    # boot interface
echo 8 > functions/hid.usb0/report_length
python3 - <<'PY' > functions/hid.usb0/report_desc
import sys
sys.stdout.buffer.write(bytes.fromhex(
    "05 01 09 06 a1 01 05 07 19 e0 29 e7 15 00 25 01 75 01 95 08"
    " 81 02 95 01 75 08 81 01 95 05 75 01 05 08 19 01 29 05 91 02"
    " 95 01 75 03 91 01 95 06 75 08 15 00 25 65 05 07 19 00 29 65"
    " 81 00 c0"
))
PY

mkdir -p configs/c.1/strings/0x409
echo "Loki BadUSB HID" > configs/c.1/strings/0x409/configuration
echo 120 > configs/c.1/MaxPower
[ -e configs/c.1/hid.usb0 ] || ln -s functions/hid.usb0 configs/c.1/hid.usb0

UDC="$(ls /sys/class/udc 2>/dev/null | head -n 1 || true)"
if [ -z "$UDC" ]; then
    echo "No USB device controller (UDC) found — enable dwc2 peripheral mode first." >&2
    exit 1
fi
if [ -z "$(cat UDC 2>/dev/null || true)" ]; then
    echo "$UDC" > UDC
fi

echo "BadUSB gadget '$NAME' bound to $UDC. Keyboard device: /dev/hidg0"
echo "Keep [plugins.badusb] device = \"/dev/hidg0\" in config.toml and open /badusb."
