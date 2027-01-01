# Flipper Zero BadUSB scripts

Generated from payloads/badusb by tools/flipper_badusb.py - do not edit by hand.

Copy every .txt file in this folder to the badusb/ folder on the Flipper
SD card (qFlipper / mount the card), or extract flipper/loki_badusb.zip at
the SD-card root (it contains badusb/). Then open Apps > BadUSB on the
Flipper, pick a script and press OK to run it.

Dialect: CMD was rewritten to GUI, single-letter keys lowercased; the
five-line REM header (TITLE/OS/RISK/REQUIRES/USAGE) is kept so BadUSB
and the /badusb page still show it.

Regenerate: python3 tools/flipper_badusb.py --write
Verify:     python3 tools/flipper_badusb.py --check

392 scripts: win 127, mac 49, linux 38, loki 31, recon 41, sec 63, prank 35, demo 8
