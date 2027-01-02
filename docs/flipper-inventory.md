# Flipper Zero asset inventory

Last checked: 2027-01-01, on top of main commit `a52336c`.

Every Flipper Zero thing the Loki repository carries: where it lives, what it does, and
whether this pass kept or restored it. Nothing was deleted or reverted.

Status legend

- **kept** - already in the tree; left in place untouched.
- **restored** - put back by this pass (historic path or text that had been moved/removed earlier).
- **new (not mine)** - added elsewhere in this release; listed only so the inventory is complete.

## 1. Flipper Zero UART driver (C hardware layer) - kept

| Asset | Path | Purpose | Status |
| --- | --- | --- | --- |
| Driver implementation | `flipper_uart.c` | UART1 link to a Flipper Zero: sends HELLO on init, `flipper_send_message()` / `flipper_receive_message()` frames `[CMD][LEN_HI][LEN_LO][PAYLOAD...][XOR checksum]` (payload up to 256 bytes), `flipper_available()`, sends GOODBYE and deinits the UART on shutdown. 191 lines. | kept |
| Driver API + protocol | `flipper_uart.h` | Command codes `FLIPPER_CMD_*` (ACK 0x00, NACK 0x01, HELLO 0x02, GOODBYE 0x03, REQUEST_STATE 0x10, STATE_UPDATE 0x11, REQUEST_DATA 0x20, SEND_DATA 0x21, CONTROL 0x30, DEBUG 0xF0), `flipper_message_t` and the five public functions. 73 lines. | kept |
| UART HAL | `uart.h`, `uart.c` | `UART_PORT_1` is documented as "Primary UART (RS-485 HAT / Flipper Zero)". Backend opens `/dev/serial0` by default with `/dev/ttyAMA0` and `/dev/ttyS0` fallbacks. | kept |
| Board constants | `board_config.h` | Generated `UART1_*` defines (115200 baud, 8 data bits, 1 stop bit, no parity, 256-byte RX/TX buffers, RS-485 off). Source keys live in `config.example.toml` `[build.board.rpi_zero_2w]` / `[build.board.rpi4]`. | kept |
| Pin map | `pinout.h` | Generated `UART1_TX 8` / `UART1_RX 10` (physical pin 8 = GPIO14 TXD, pin 10 = GPIO15 RXD) from `config.example.toml` `[build.pinout]`. | kept |
| Firmware boot/shutdown wiring | `system.c` | `system_init()` logs "Initializing Flipper UART (115200 baud)...", calls `flipper_uart_init()` (failure is non-fatal), stores `flipper_ready` and prints the status line; `flipper_uart_deinit()` on shutdown. | kept |
| Firmware test + command loop | `main.c` | `test_flipper_communication()` at startup, the "Powered by Flipper Zero Integration" banner, and the main loop that receives Flipper messages and answers each with `FLIPPER_CMD_ACK`. | kept |
| Schematic note | `RPiZero2W_Loki.kicad_sch` | Net label "Net +5V: Flipper_USB_5V → RPi_Pin2, RPi_Pin4 → LDO_IN". | kept |
| UART setup guide | `RASPBERRY_PI_UART_SETUP.md` | Enable the UART on the Pi (raspi-config, `enable_uart=1`, `/dev/serial0`) and wire a HAT on pins 8/10. No Flipper-specific section - see section 9. | kept |
| README pointers | `README.md` | "Flipper Zero UART" in the C hardware layer line, the serial-port setup line ("Flipper Zero or RS-485 HAT on `/dev/serial0`") and the Marauder / Flipper-devboard paragraphs. | kept (README is edited by the docs part this release) |
| Makefile | `Makefile` | `SRCS := $(wildcard *.c)` - builds the root `flipper_uart.c` together with the other root C files. | kept |
| Windows build scripts | `build.bat`, `build.ps1` | Still name `drivers/flipper_uart/flipper_uart.c` (see the build-drift note under section 2). | kept |

## 2. Restored by this pass - restored

| Restored asset | Path | Purpose | Status |
| --- | --- | --- | --- |
| Driver at the historic directory path | `drivers/flipper_uart/flipper_uart.c` | Byte-identical copy of `flipper_uart.c` (sha256 `d5fd56377a258104650461d0e95d6e0dda85a19fc6ce1f14a811e0d04c62afc8`). Brings back the `drivers/flipper_uart/` source path the driver had (de2cd84, 6ee0d66) and that `build.bat` / `build.ps1` still compile. | restored |
| Header at the historic directory path | `drivers/flipper_uart/flipper_uart.h` | Byte-identical copy of `flipper_uart.h` (sha256 `5e4d694efe555e764a05c4bc19679fbbec08210561c0c278b5a0b74771b76b8d`). | restored |
| Recovered Flipper wiring / troubleshooting notes | this file, section 9 | Restores the Flipper wiring checklist, baud/pin facts and "Flipper Zero not communicating" checklist that were removed when `DEPLOYMENT.md` and `FILE_REFERENCE.md` were deleted in `0831dc4` (doc cleanup). | restored |

Notes

- The root `flipper_uart.c` / `flipper_uart.h` remain the canonical source (`Makefile` wildcards root `*.c` only; the restored copies under `drivers/flipper_uart/` are not compiled by it).
- Build drift (not fixed here - it affects every driver, not just Flipper): `build.bat` and `build.ps1` still point at the pre-flatten layout (`hal/gpio/gpio.c`, `drivers/tft/tft_driver.c`, `drivers/flipper_uart/flipper_uart.c`, `core/main.c`, `utils/log.c`); the tree keeps every `.c`/`.h` at the repo root, so only the Flipper path is restored at its old location. The canonical build is the `Makefile` (`BUILD.md`), which wildcards the root `*.c`; it was linked end to end in this pass (section 11).
- `gcc -Wall -Wextra -fsyntax-only -I.` returns 0 for `flipper_uart.c`, the restored copy `drivers/flipper_uart/flipper_uart.c`, `system.c` and `main.c` (two unused `argc/argv` warnings in `main.c`; WSL Kali, gcc 16.2.0); the restored copy also compiles to an object and the whole root `*.c` set links (section 11).

## 3. Flipper Zero WiFi devboard - ESP32 Marauder engine - kept

| Asset | Path | Purpose | Status |
| --- | --- | --- | --- |
| Engine spec | `plugins/capture_engines.py` | `marauder` engine ("ESP32 Marauder over USB serial / Flipper"): binary `marauder`, daemon, `kind="hardware"`, serial-port probe, `build_marauder()`, `_standin_marauder()`, `marauder_port()` reading `[plugins.capture_engines.engines.marauder] port`. | kept |
| Host serial CLI | `tools/marauder_cli.py` | `marauder --port <port> --command <cmd>`: opens the serial port (pyserial or a raw handle), sends `scanall` / `sniffbeacon` / ..., streams board output; `--list`; Windows COM ports from SERIALCOMM, POSIX `/dev/ttyUSB*` + `/dev/ttyACM*`; exit 2 when no port opens. | kept |
| Installer | `tools/install_capture_engines.sh` | Writes the `marauder` wrapper around `tools/marauder_cli.py` and clones the ESP32Marauder firmware repo (skipped in `--auto`). Comment: the repo's `Release Bins/` carries the `.bin` for the Flipper Zero devboard. | kept |
| Preflight | `tools/preflight.py` | `esp32` hardware check (`/dev/ttyUSB0` or configured port) and the `marauder` engine row / install hint ("flash ESP32 Marauder firmware on the Flipper devboard"). | kept |
| Engine manifest | `tools/engine_ids.txt` | `marauder	marauder	daemon	hardware` row (16-engine manifest). | kept |
| Web fallback text | `web_ui.py` | "ESP32 Marauder board not attached (Flipper Zero WiFi devboard on /dev/ttyUSB0)..." reason for the marauder slot. | kept |
| UI text | `templates/index.html`, `templates/loki_stats.js` | HW tag legend ("ESP32 board (Flipper devboard...)") and the marauder stats fallback reason. | kept |
| Config | `config.example.toml` (`[plugins.capture_engines.engines.marauder]`) | `port = "/dev/ttyUSB0"`, `command = "scanall"`. | kept |
| Docs | `docs/SETUP.md` (engine table row `marauder`), `README.md` (Marauder paragraph, `esp32` preflight row) | How the Flipper-devboard engine is provisioned and checked. | kept |
| Tests | `tests/test_capture_engines.py` (3 marauder builder/serial-probe tests), `tests/test_all_plugins.py` (hardware state + attached devboard), `tests/test_marauder_cli.py` (5 tests), `tests/test_stats_page.py` (fixture summary), `tests/test_loki_tiles.py` (`marauder HW` tile), `tests/test_a2c_brain.py` (fixture) | Cover the Marauder engine on the Flipper devboard. | kept |

## 4. Wall of Flippers config reference - kept (inert)

| Asset | Path | Purpose | Status |
| --- | --- | --- | --- |
| Wall of Flippers block | `config.example.toml` (`[main.plugins.wof]`) | `enabled = false`, `wof_file = "/root/Wall-of-Flippers/Flipper.json"`, `online_timespan = 60`, position/icon keys. Comment: "Wall of Flippers data on screen - affects bluetoothsniffer, bluetooth_scanner, tweak_view". | kept |

No Python in the tree reads `wof_file` (pwnagotchi-style config block carried over from the
master TOML; Wall of Flippers itself is an external Flipper Zero project). Nothing to restore.

## 5. BadUSB DuckyScript payload library (Flipper Zero BadUSB source) - kept

| Asset | Path | Purpose | Status |
| --- | --- | --- | --- |
| Payload library | `payloads/badusb/` (+ `payloads/badusb/README.md`) | 392 DuckyScript `.duck` payloads (win 127, sec 63, mac 49, recon 41, linux 38, prank 35, loki 31, demo 8; ~41,472 keystrokes), each starting with the five REM header lines TITLE / OS / RISK / REQUIRES / USAGE. | kept |
| Catalog | `docs/badusb-payloads.md` | Generated catalog of every payload (title, OS, risk, requires, usage, key count). | kept |
| Catalog tool | `tools/badusb_catalog.py` | `--list`, `--category`, `--risk`, `--os`, `--json`, `--write`, `--check` (exit 1 on drift/invalid payload). | kept |
| Flipper export | `flipper/badusb/` (392 `.txt`), `flipper/loki_badusb.zip`, `tools/flipper_badusb.py` | Converted scripts ready for the Flipper's BadUSB app: `CMD` -> `GUI`, single-letter keys lowercased, 5-line REM header kept, Flipper 1.5.x command/keycode validation; `--write` / `--check` / `--list`. | new |
| Runner plugin | `plugins/badusb.py` | Loki's own Hak5-style DuckyScript runner over the `/dev/hidg0` gadget (arm safety switch, queue, payload metadata parsing, simulated backend). | kept |
| Web page | `templates/badusb.html`, `templates/badusb.js`, `web_ui.py` | `/badusb` page + `/api/badusb/*` routes (payload list/queue/run). | kept |
| Gadget setup | `scripts/setup_badusb_gadget.sh` | Sets up the Pi Zero USB HID gadget. | kept |
| Config | `config.example.toml` (`[plugins.badusb]`) | `enabled = true`, `payloads_dir`, `use_bundled`, `device = "/dev/hidg0"`, `arm_timeout`, timings. | kept |
| Tests | `tests/test_badusb.py`, `tests/test_badusb_payloads.py` | Plugin behaviour and payload-library contract. | kept |

Flipper Zero link: the Flipper's built-in BadUSB app reads DuckyScript `.txt` files from the
`badusb/` folder on its SD card. `tools/flipper_badusb.py` now converts the whole `.duck`
library into `flipper/badusb/<name>.txt` (and packs `flipper/loki_badusb.zip` with a
`badusb/` folder at its root): `CMD` becomes `GUI`, single-letter keys are lowercased for the
Flipper layout, the 5-line REM header is kept, and every line is checked against firmware
1.5.x command/keycode tables. Copy the folder to the SD card (or unzip at the card root) and
run the scripts from Apps -> BadUSB; `--check` fails on drift, `--write` regenerates. The same
payloads still run from Loki's `/badusb` page over the Pi's USB HID gadget. See docs/FLIPPER.md
section 3.4.
## 6. Docs and instructions that exist today - kept

| Asset | Path | Purpose | Status |
| --- | --- | --- | --- |
| Serial setup | `README.md` (`### 1. Enable SPI, I2C, UART`) | raspi-config serial-port line for a Flipper Zero on `/dev/serial0`. | kept |
| UART guide | `RASPBERRY_PI_UART_SETUP.md` | Enabling the UART and wiring pins 8/10 (written for the RS-485 HAT; the Flipper uses the same two pins). | kept |
| Engine docs | `docs/SETUP.md`, `README.md` | Marauder / Flipper-devboard engine row and preflight row. | kept |

## 7. New Flipper companion assets in this release - new (not mine), all present and verified

Built by the other parts of this release and merged into the main tree alongside this
inventory; listed for completeness, not claimed as restored here. Every path below exists in
the tree now (checked 2027-01-01). The connect/build/use guide is `docs/FLIPPER.md`:
section 2 connect the hardware (USB, serial permissions, BLE, power), section 3 install
`ufbt` / build / copy the FAP to the Flipper SD card, section 4 enable the bridge in Loki,
section 5 use it (FLIPPER tile, dashboard, HTTP API, shared_state), section 6 what every
action does, section 7 brain training, section 8 mock mode, section 9 troubleshooting.

| Area | Path(s) | What it is | Status |
| --- | --- | --- | --- |
| Flipper FAP "Loki Companion" | `flipper/loki_companion/application.fam`, `loki_companion.c`, `loki_link.c`, `loki_link.h`, `loki_protocol.c`, `loki_protocol.h`, `selftest/loki_protocol_selftest.c`, `assets/icon/loki_companion.png`, `PROTOCOL.md`, `README.md` | External Flipper app (ufbt; firmware 1.5.1 / API 88.2): USB CDC link, status view, on-device controls, radio events, and the LOKI line-protocol parser with a host self-test | new (not mine) - verified |
| FAP build | `tools/build_fap.sh` | Builds the FAP with `ufbt`, or `--check` for host syntax + protocol self-test; produced a real 22,972-byte `loki_companion.fap` on this machine | new (not mine) - verified |
| Loki <-> Flipper bridge | `plugins/flipper.py` | Bridge plugin over USB CDC serial, BLE UART or the built-in mock; publishes `shared_state["flipper"]`, `["flipper_events"]`, `["flipper_queue"]`, `["flipper_action"]` | new (not mine) - verified |
| Mock Flipper | `tools/flipper_mock.py` | Mock device speaking the line protocol (`--demo`, `--serve`, `--emit`, `--firmware`, ...) for `mock = true` and the tests | new (not mine) - verified |
| Screen + web | `loki_tiles.py`, `loki_ui.py`, `web_ui.py`, `templates/index.html`, `templates/loki_stats.js` (+ `tests/test_loki_tiles.py`, `tests/test_scene_switch.py`, `tests/test_stats_page.py`, `tests/test_web_ui.py`) | FLIPPER tools tile and overlay, on-screen controls, GET `/api/flipper`, POST `/api/flipper/action` | new (not mine) - verified |
| Brain tuning | `plugins/a2c_brain.py`, `tools/selfcheck.py`, `config.example.toml` | `[plugins.flipper]` config and the `flipper` / `curiosity` reward terms: `reward_flipper_event` 2.0, `reward_flipper_new_type` 0.5, `reward_curiosity` 0.02, `curiosity_decay` 0.9, `flipper_seen_limit` 512 | new (not mine) - verified |
| Replay + checkpoints | `plugins/experience_replay.py`, `plugins/companion_brain.py`, `tests/test_experience_replay.py` | Experience replay buffer and best-brain checkpoints wired to the companion brain | new (not mine) - verified |
| Docs | `docs/FLIPPER.md`, `README.md` (Flipper Zero section), `docs/SETUP.md` (section 16), `tools/README.md` (Flipper Zero tools) | Connect, build, enable, use, API, troubleshooting, safety | new (not mine) - verified |
| Contract + release check | `tools/check_flipper.py`, `tests/test_flipper_contract.py`, `tests/test_flipper.py` | 46 static contract checks (assets, fap, build, plugin, mock, tiles, ui, web, brain, replay, docs, roster, release gates) plus unit/bridge tests | new (not mine) - verified |

## 8. Searched for, not found anywhere in the repo or its history

- `.fap` / `.fam` sources before this release: none (the sheet in section 7 is the first).
- `.sub` / `.ir` / `.nfc` / `.rfid` payload files: none in HEAD, any branch, any remote or
  any dangling merge commit - `git log --all --name-only` lists no such path.
- Flipper apps / scripts / payload libraries: none. The only gitlinks ever present
  (`plugins/pwnagotchi-plugins`, `plugins/pwny` in the 2026-07 initial commit) are pwnagotchi
  plugin repos, not Flipper apps, and are absent from mainline long before the clean sweep.
- BadUSB-Flipper converter: none existed in history before this release; the new
  `tools/flipper_badusb.py` + `flipper/badusb/` (section 5) fills that gap.
- Flipper-specific tests for the C driver: none (only the Marauder/Flipper-devboard tests in
  section 3 and `tests/test_stats_page.py`).
- `wordlists/rfid-passwords.txt`: exists only on an old unrelated branch (commit `4b345ff`),
  never on mainline, and is a generic RFID default-password list - not restored.

## 9. Recovered Flipper notes (restored text)

From `0831dc4^:DEPLOYMENT.md` (deleted in `0831dc4`, "Add screen themes, live web screen
mirror, and doc cleanup"):

- Wiring checklist line: "UART1 (Flipper): Pins 8, 10".
- "Flipper Zero not communicating" checklist:

```text
[WARN] No Flipper handshake detected

# Check 1: Wiring
- Verify UART pins: 8 (TX), 10 (RX)
- Verify Flipper is powered and connected
- TX on Raspberry Pi → RX on Flipper
- RX on Raspberry Pi → TX on Flipper

# Check 2: UART configuration
# Verify /dev/ttyS1 exists:
ssh pi@raspberrypi.local "ls -la /dev/ttyS1"

# Check 3: Baud rate
# 115200 baud is correct, verify in flipper_uart.h
```

- Old systemd unit line: `ExecStart=/usr/local/bin/loki_app --wait-flipper --skip-tests`.

From `0831dc4^:FILE_REFERENCE.md`:

- `flipper_uart_init()` - initialize UART1 and handshake protocol.
- `flipper_send_message()` - send command with XOR checksum.
- `flipper_receive_message()` - wait for and parse an incoming message.
- `flipper_available()` - check if a message is waiting in the buffer.
- Command codes ACK, NACK, HELLO, STATE_UPDATE, SEND_DATA, CONTROL, ...
- "UART1 interface (115200 baud), RX on Pin 10, TX on Pin 8".

What the current code actually does (facts to use instead of the stale bits above):

| Item | Current fact | Source |
| --- | --- | --- |
| Pi pins | UART1 TX = physical pin 8 (GPIO14), UART1 RX = physical pin 10 (GPIO15); cross-wire TX→Flipper RX and RX←Flipper TX; common GND. | `pinout.h`, `config.example.toml` `[build.pinout]`, `RASPBERRY_PI_UART_SETUP.md` |
| Serial device | `/dev/serial0` default; fallbacks `/dev/ttyAMA0`, `/dev/ttyS0` (`/dev/ttyS1` in the old checklist is outdated). Enable with raspi-config: serial hardware on, login shell off. | `uart.c`, `README.md` |
| Line settings | 115200 baud, 8 data bits, 1 stop bit, no parity; RS-485 disabled. | `board_config.h`, `config.example.toml` `[build.board.rpi_zero_2w]` |
| Wire frame | `[CMD][LEN_HI][LEN_LO][PAYLOAD...][XOR of header+payload]`, payload <= 256 bytes. | `flipper_uart.c` |
| Command codes | ACK 0x00, NACK 0x01, HELLO 0x02, GOODBYE 0x03, REQUEST_STATE 0x10, STATE_UPDATE 0x11, REQUEST_DATA 0x20, SEND_DATA 0x21, CONTROL 0x30, DEBUG 0xF0. | `flipper_uart.h` |
| Firmware behaviour | Boot: `system_init()` -> `flipper_uart_init()` (UART1 up, HELLO sent); startup test `test_flipper_communication()`; main loop polls `flipper_available()`, prints the command, sends ACK with the command byte as payload; shutdown sends GOODBYE and deinits. | `system.c`, `main.c` |
| Python runtime | The C `flipper_uart.c` protocol is a binary frame protocol used only by the C firmware. The Python runtime / FAP companion added in this release uses a `LOKI|` ASCII line protocol at 115200 8N1 over USB serial - see `docs/FLIPPER.md` and `plugins/flipper.py`. | this release |

Stale references in the recovered text (do not follow them):

- `flipper_on_data_received()` (listed in the old `FILE_REFERENCE.md`) never existed in
  `flipper_uart.h` / `flipper_uart.c` - `git log -S` finds it only in doc commits.
- `/dev/ttyS1` and the `--wait-flipper` systemd flag are obsolete: the HAL opens
  `/dev/serial0` (with the two fallbacks) and `main.c` does not parse arguments.

## 10. Why nothing else needed restoring (sweep evidence)

- `git log --all --name-only --format=` (every local and remote branch): the only
  Flipper-named files in Loki history are `flipper_uart.c` and `flipper_uart.h` (plus their
  one-time `drivers/flipper_uart/` copies and the old build artifact
  `build/debug/flipper_uart.d`).
- Union of every ref plus every dangling merge commit vs HEAD: only `config.toml`
  (deliberately untracked - it ships as `config.example.toml`) and the five clean-sweep
  deletions (`loki` ELF, `loki_scene_both.png`, `loki_scene_both_cyber.png`,
  `loki_scene_dragon.png`, `loki_scene_theme.png`) are missing; none is a Flipper asset.
- Commit `2b8637b` (release, clean sweep): deleted only those five files.
- Commit `a52336c` (brain tuning chart): touched `README.md`, `config.example.toml`,
  `plugins/a2c_brain.py`, `plugins/companion_brain.py`, `tests/test_a2c_brain.py`,
  `tests/test_companion_brain.py`, `tools/selfcheck.py` - no Flipper file.
- Driver history: added `aa962ca` (2026-02-23, "Add driver: Flipper Zero bidirectional UART
  communication"), moved under `drivers/flipper_uart/` in `de2cd84` / `6ee0d66` (March 2026),
  back at the repo root since the later flattening; last modified `c783f75` (2026-12-26).
- `0831dc4` (2026-12-30, doc cleanup) removed the Flipper sections from the old docs - that
  text is restored in section 9.

## 11. Verification for this pass

Restored and kept Flipper assets:

- Restored copies are byte-identical to the root driver (`sha256sum` checked: `d5fd5637...` for
  both `.c` files, `5e4d694e...` for both `.h` files).
- `gcc -Wall -Wextra -fsyntax-only -I.` on root and `drivers/flipper_uart/` copies: rc 0.
- Existing assets re-checked present: `flipper_uart.c`, `flipper_uart.h`, `plugins/capture_engines.py`,
  `tools/marauder_cli.py`, `tools/engine_ids.txt`, `payloads/badusb/README.md` (392 `.duck` files),
  `docs/badusb-payloads.md`, `tests/test_marauder_cli.py`.
- `git status --porcelain` for this pass: only `docs/flipper-inventory.md` and
  `drivers/flipper_uart/` are new; no existing file was modified or deleted.

New Flipper companion assets (same-day check after the other parts merged into the tree):

- `python tools/check_flipper.py -q` -> `flipper check: OK - 46/46 checks passed`.
- `python -m unittest tests.test_flipper tests.test_flipper_contract tests.test_experience_replay`
  -> 128 tests OK (Windows, Python 3.15.2).
- FAP built end to end: `flipper/loki_companion/` copied to a temp dir and built with `ufbt`
  (installed uFBT; SDK API 88.2, target 7): compiled `loki_companion.c`, `loki_link.c` and
  `loki_protocol.c` with `arm-none-eabi-gcc`, linked `loki_companion_d.elf`, `APPCHK` passed,
  produced `dist/loki_companion.fap` (22,972 bytes). `bash tools/build_fap.sh --check` also
  passes (standalone `loki_protocol.c` plus shimmed `loki_link.c` / `loki_companion.c`).
- Full firmware host build: WSL Kali (gcc 16.2.0), `make -j4` over the 17 root `*.c` files ->
  linked `build/debug/loki_app` (147,320 bytes) with `-lpthread -lm`, rc 0 (warnings only).
  The restored `drivers/flipper_uart/flipper_uart.c` compiles to an object with
  `gcc -Wall -Wextra -I. -c` (rc 0).
- Limits: no `arm-linux-gnueabihf-gcc` cross-compiler is installed on this box (an apt
  candidate exists but the WSL user has no passwordless sudo), so the firmware link above is
  a host-gcc link, not an ARM cross build (the FAP build is a real ARM link). No Pi hardware
  run: the Pi answers ping and its dashboard on `192.168.12.168:8082` returns HTTP 401
  (auth required), but SSH auth was denied in earlier passes so nothing was deployed or run
  on the TFT. `build.bat` / `build.ps1` still list the pre-flatten paths for every driver
  (pre-existing drift, outside the Flipper inventory); the `Makefile` build works.
