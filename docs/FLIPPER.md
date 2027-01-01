# Flipper Zero companion — connect, build and use

Loki talks to a Flipper Zero through the **Loki Companion FAP** running on the
Flipper and the **Flipper bridge plugin** (`plugins/flipper.py`) running inside
Loki. The Flipper sends RFID/NFC/IR/Sub-GHz readings, battery/status lines and
FEED/PLAY taps; Loki turns them into screen controls (the **FLIPPER** tile and
overlay on the tools page), web API calls (`/api/flipper`) and richer A2C-brain
training data (flipper + curiosity reward terms, action masking, experience
replay and best-brain checkpoints).

| Piece | Where | What it does |
| --- | --- | --- |
| Loki Companion FAP | `flipper/loki_companion/` | Flipper Zero app (C, ufbt, firmware 1.5.1 / API 88.2): speaks the `LOKI\|` line protocol over USB CDC serial (the bridge plugin also has an optional BLE UART transport) |
| Protocol spec | `flipper/loki_companion/PROTOCOL.md` | Every line, field and command (`LOKI\|HELLO`, `CMD`, `ACK`, `STATUS`, `EVENT`) |
| Asset inventory | `docs/flipper-inventory.md` | Everything Flipper-related that ships in the repo (restored assets, C driver, config, FAP, tools) |
| Build script | `tools/build_fap.sh` | One-command `ufbt` build of the FAP |
| Bridge plugin | `plugins/flipper.py` | Opens the serial/BLE/mock transport, parses lines, publishes `shared_state["flipper"]` and `shared_state["flipper_events"]` |
| Mock Flipper | `tools/flipper_mock.py` | Hardware-free Flipper simulator (library + CLI) for tests, previews and mock mode |
| Screen controls | `loki_ui.py` / `loki_tiles.py` | **FLIPPER** tools tile + overlay buttons (SCAN, SUBGHZ, NFC, IR, RFID, FEED, PLAY, SYNC) |
| Web controls | `web_ui.py` | `GET /api/flipper`, `POST /api/flipper/action`, flipper block in `/api/status` |
| Brain tuning | `plugins/a2c_brain.py` | `flipper` + `curiosity` reward terms, Flipper observation features, action masking |
| Replay + checkpoints | `plugins/experience_replay.py` | Records transitions, prioritized sampling, best-brain checkpoint + auto-restore |
| Contract check | `tools/check_flipper.py` | Static/contract check for the whole Flipper stack (exit 0/1/2) |

## Contents

1. [What ships in the repo](#1-what-ships-in-the-repo)
2. [Connect the hardware](#2-connect-the-hardware)
3. [Build and install the FAP](#3-build-and-install-the-fap)
4. [Enable the bridge in Loki](#4-enable-the-bridge-in-loki)
5. [Use it: FLIPPER tile, overlay and web API](#5-use-it-flipper-tile-overlay-and-web-api)
6. [What every action does](#6-what-every-action-does)
7. [How Flipper events train the brain](#7-how-flipper-events-train-the-brain)
8. [Mock mode (no Flipper attached)](#8-mock-mode-no-flipper-attached)
9. [Troubleshooting](#9-troubleshooting)
10. [Safety and legal](#10-safety-and-legal)

---

## 1. What ships in the repo

- **Flipper FAP**: `flipper/loki_companion/` — `application.fam` + C source for
  the Loki Companion app (`ufbt` build), the host protocol self-test in
  `flipper/loki_companion/selftest/`, the app notes in
  `flipper/loki_companion/README.md`, and the full wire contract in
  `flipper/loki_companion/PROTOCOL.md`.
- **Build helper**: `tools/build_fap.sh` runs `ufbt` for you (see
  [Build and install the FAP](#3-build-and-install-the-fap)).
- **Bridge plugin**: `plugins/flipper.py` — plugin `flipper`, auto-discovered by
  `main.py`, enabled by default.
- **Mock transport**: `tools/flipper_mock.py` — a Python Flipper that answers
  the same commands/events; used by `mock = true`, tests and the CLI.
- **Screen + web controls**: the **FLIPPER** tile on the tools page, its
  controls overlay, the Flipper card in the dashboard **Tools** pane,
  `/api/flipper` and `/api/flipper/action`.
- **Brain + replay**: Flipper/curiosity reward terms and masking in
  `plugins/a2c_brain.py`; `plugins/experience_replay.py` for transitions,
  prioritized replay and best-brain checkpoints.
- **Contract check**: `tools/check_flipper.py`.
- **BadUSB scripts for the Flipper SD card**: `flipper/badusb/` (392 `.txt`
  scripts converted from `payloads/badusb/`), `flipper/loki_badusb.zip`
  (extract at the SD-card root -> `badusb/`) and `tools/flipper_badusb.py`
  (convert / validate / regenerate; see
  [3.4 BadUSB scripts on the Flipper SD card](#34-badusb-scripts-on-the-flipper-sd-card)).
- **Existing Flipper assets kept and restored** (see
  [`docs/flipper-inventory.md`](flipper-inventory.md) for the full list with
  hashes): the C UART driver `flipper_uart.c` / `flipper_uart.h` (wired into
  `system.c` and `main.c`) and its restored copies at
  `drivers/flipper_uart/flipper_uart.c` / `.h`; the Flipper-devboard Marauder
  engine (`plugins/capture_engines.py`, `tools/marauder_cli.py`); the `Wall of
  Flippers` config block (`[main.plugins.wof]`); the 392-payload BadUSB
  DuckyScript library in `payloads/badusb/`; and the recovered
  wiring notes in the inventory. The C driver is a separate binary UART frame
  protocol on the Pi's pins 8/10 (`/dev/serial0`) used by the C firmware; the
  Python bridge in this guide is the USB CDC `LOKI|` line link on
  `/dev/ttyACM0`.

## 2. Connect the hardware

### 2.1 USB (recommended)

1. Plug a **USB-C data cable** (not a charge-only cable) from the Flipper Zero
   into a USB-A port on the Raspberry Pi (use the OTG adapter on a Pi Zero).
2. On the Flipper, open **Apps → Tools → Loki Companion**. The app takes
   over the USB port as a **USB CDC serial** device at **115200 8N1**.
3. On the Pi the Flipper appears as a serial port:

   ```bash
   ls -l /dev/ttyACM* /dev/ttyUSB*
   dmesg | tail -n 20            # "cdc_acm ... ttyACM0: USB ACM device"
   ```

   With `port = "auto"` (default) Loki lists `/dev/ttyACM*`, `/dev/ttyUSB*`
   and (on Windows) `COM*`, and tries a port that looks like a Flipper first
   (USB vendor id `0x0483` STM32 virtual COM port or `0x1209`, or a
   description naming the Flipper); other serial devices follow, so a Marauder
   board on another COM port does not hide a plugged-in Flipper. Set `port`
   explicitly to pin one (e.g. `port = "/dev/ttyACM0"` or `port = "COM5"`).

### 2.2 Serial permissions (Linux / Raspberry Pi)

Your user must be in the `dialout` group to open `/dev/ttyACM0`:

```bash
sudo usermod -aG dialout "$USER"
# log out and back in (or reboot) so the new group applies
groups | grep dialout
```

Without that, Loki logs a `Permission denied` error and the FLIPPER tile stays
on standby (see [Troubleshooting](#9-troubleshooting)).

### 2.3 BLE (optional, wireless)

The Flipper's BLE UART (Nordic UART Service) works as an alternative to the
cable:

```bash
pip install bleak            # in the same Python/venv that runs Loki
```

```toml
[plugins.flipper]
transport = "ble"
ble_address = "AA:BB:CC:DD:EE:FF"   # your Flipper's BLE address
```

`ble_address` also works as a fallback with `transport = "auto"`: Loki tries a
serial port first and uses BLE when none answers. Leave `ble_address = ""`
(empty, the default) to use USB only. BLE needs the `bleak` package; without
it the plugin reports the missing module and stays offline.

### 2.4 Power

The Flipper runs from its own battery and charges over the same USB-C cable
while the bridge is connected. A Pi USB port supplies enough for the serial
link and slow charging; if the Flipper is heavily loaded (Sub-GHz/NFC reads,
backlight, BLE) and browns out, use a powered hub or charge the Flipper
separately. Keep the Flipper awake while you use the controls — a sleeping
Flipper stops sending events.

## 3. Build and install the FAP

The FAP is not built in the repo — compile it once with Flipper's `ufbt`
(UFBT, the Flipper Build Tool) and copy the result to the Flipper's SD card.

### 3.1 Install `ufbt` (once per computer)

```bash
python3 -m pip install --user ufbt      # or: pipx install ufbt
ufbt update --channel=release           # SDK for official firmware
```

On the Pi you can use the venv as well: `.venv/bin/pip install --user ufbt`.
Firmware channels (Unleashed, RogueMaster, Momentum, ...) have their own SDKs:
`ufbt update --channel=unleashed` (or `--channel=dev`) before building. A FAP
built for one API version may not run on another firmware.

### 3.2 Build

From the repo root:

```bash
bash tools/build_fap.sh
```

The script runs `ufbt` inside `flipper/loki_companion/` and leaves the FAP at
`flipper/loki_companion/dist/loki_companion.fap` (`ufbt` directly in
`flipper/loki_companion/` does the same). Without `ufbt` on PATH it only
syntax-checks the C sources (host `gcc` + a small SDK shim) and builds no
`.fap` — install `ufbt` and re-run. Options: `--check` (host syntax check +
protocol self-test only), `--clean` (remove `dist/` first), `--help`. Exit
codes: 0 built / checks passed, 1 build or check failed, 2 usage error.
`bash tools/build_fap.sh --check` is a quick pipeline check you can run on
the Pi before installing `ufbt`. The app is built against the Flipper firmware
1.5.1 SDK (API 88.2); `ufbt update --channel=release` installs it, or use your
firmware's channel.

### 3.3 Install on the Flipper

- **qFlipper** (desktop): connect the Flipper over USB → **File manager** →
  `SD Card/apps/Tools/` → copy `loki_companion.fap` there. (Any folder under
  `apps/` works — `apps/Loki/loki_companion.fap` is just as good; the menu
  category comes from `fap_category="Tools"` in `application.fam`.)
- **By hand**: plug the Flipper's SD card into a reader and copy
  `loki_companion.fap` into `apps/Tools/` on the card.
- **ufbt**: `cd flipper/loki_companion && ufbt launch` builds, uploads and
  starts the app on a connected Flipper.

**Restart the Flipper** (press **Back** to leave USB mode, or power-cycle).
The app appears under **Apps → Tools → Loki Companion** (the category comes
from `fap_category="Tools"` in `application.fam`; on firmware that lists
external apps flat it is under **Apps → Loki Companion**). Open it — the USB
CDC serial port (`/dev/ttyACM0`) appears as soon as the app starts, and the
Flipper screen shows `LOKI` with `LINK` / `WAIT` / `unlinked`, the battery %,
the current state and the event counters (`e<events> c<rx> a<acks ok>/<err>`,
`E <last event>`, `C <last command>`, toast line).

### 3.4 BadUSB scripts on the Flipper SD card

The 392 bundled DuckyScript payloads are already converted for the Flipper's
own **BadUSB** app (Apps -> BadUSB; it reads `.txt` files from `badusb/` on
the SD card):

| Route | What to do |
| --- | --- |
| Folder copy | Copy every `.txt` file from `flipper/badusb/` into `badusb/` on the Flipper SD card (qFlipper File manager or a card reader). |
| Zip | Extract `flipper/loki_badusb.zip` at the SD-card root - it contains `badusb/` with all scripts plus `README.md`. |
| Rebuild | `python3 tools/flipper_badusb.py --write` regenerates `flipper/badusb/` and the zip from `payloads/badusb/`; `--check` fails on drift or an invalid line. |

On the Flipper: **Apps -> BadUSB** -> pick a script -> **OK** to run it
(Back exits). The conversion keeps the five-line `REM TITLE/OS/RISK/REQUIRES/
USAGE` header, rewrites the macOS `CMD` modifier to Flipper's `GUI`, and
lowercases single-letter keys (`GUI R` -> `GUI r`) so the Flipper layout sends
the unshifted key; `STRING`, `STRINGLN`, `DELAY`, `DEFAULT_DELAY`, `REPEAT`
and every key name are checked against the firmware 1.5.x command/keycode
tables in `ducky_script_commands.c` / `ducky_script_keycodes.c`.
`python3 tools/flipper_badusb.py --list` prints one line per script
(category, risk, title). The same payloads still run from Loki's `/badusb`
page over the Pi's USB HID gadget; the Flipper copy is for when the Flipper
itself is the keyboard.

## 4. Enable the bridge in Loki

The plugin is on by default. If you want to change anything, add a
`[plugins.flipper]` table to `config.toml` — every key is optional, the shipped
`config.example.toml` sets the common ones and the rest (`ble_address`,
`max_queue`) fall back to the defaults shown here:

```toml
[plugins.flipper]
enabled = true
port = "auto"          # "auto" or e.g. "/dev/ttyACM0" / "COM5"
ignore_ports = []      # serial ports auto-detect must never open (e.g. ["COM3"])
baud = 115200
transport = "auto"     # auto | usb | ble | mock
poll_interval = 0.25   # seconds between serial reads
reconnect_seconds = 5.0  # first retry delay; doubles up to 8x
event_limit = 64       # newest events kept in shared_state["flipper_events"]
mock = false           # true = in-process mock Flipper (no hardware)
ble_address = ""       # optional BLE UART address (needs bleak)
max_queue = 64         # bound on the outbound queue while offline
```

Restart Loki after editing `config.toml`:

```bash
sudo systemctl restart loki.service        # on the Pi
# or run by hand:
python3 main.py
```

Check the link from the Pi:

```bash
curl -s http://127.0.0.1:8082/api/flipper | python3 -m json.tool | head -40
curl -s http://127.0.0.1:8082/api/status | python3 -c "import json,sys; d=json.load(sys.stdin); print(d.get('flipper'))"
```

When the Flipper answered, `/api/flipper` shows `"connected": true`, its
`transport` (`usb` / `ble` / `mock`), `firmware`, `app`, `battery` and the
event feed. Nothing else needs to change: `main.py` auto-discovers
`plugins/flipper.py` like every other plugin.

## 5. Use it: FLIPPER tile, overlay and web API

### On the Loki screen (tools page)

The **tools** page has a **FLIPPER** tile (orange accent) among the fixed
tiles. Its lines show the link, battery and the newest event, e.g.
`USB connected · 87%` / `3 ev · subghz freq=433920000`. The tile tag is
`RUN` when the Flipper is connected, `FB` when it is mock/standby, `OPT` when
the plugin is disabled or not reporting.

Tap the tile (or call `LokiUI.tap_at(x, y)` on the tile rect) to open the
**Flipper controls overlay** over the tools page: one row of eight buttons —
**SCAN**, **SUBGHZ**, **NFC**, **IR**, **RFID**, **FEED**, **PLAY**, **SYNC** —
plus an **X** button to close. A tap sends the action through
`shared_state["flipper_action"]` (source `"screen"`) and toasts the result
(`scan sent`, `queued (offline)`, ...). The bottom page strip still switches
pages and closes the overlay. The overlay's state and button hit rects are
published as `LokiUI.state["flipper"]` (`open`, `present`, `enabled`,
`connected`, `mock`, `transport`, `label`, `battery`, `events`, `last_event`,
`tag`, `line`, `event_line`, `events_list`, `actions`, `buttons`, `message`,
`flipper_action`, `last_action`, `close_button`) and the last result also as
`ui.state["last_flipper_action"]`; `/api/status["ui"]["flipper"]` carries the
same block.

### On the dashboard

The **Tools** pane of `http://<pi>:8082/` carries a **Flipper Zero** card with
the same eight buttons, the link/battery/last-event line and the last action
status. It polls `GET /api/flipper` and posts button presses to
`POST /api/flipper/action`.

### HTTP API

| Route | Method | What it does |
| --- | --- | --- |
| `/api/flipper` | GET | `{ok, flipper, events, actions, queue, queue_len, hook, connected, via}` — the `shared_state["flipper"]` snapshot, the newest `flipper_events`, the eight action ids/labels, the offline queue, and whether the hook (`"hook"`) or queue fallback (`"queue"`) will serve actions |
| `/api/flipper/action` | POST | Body `{"action": "scan"}` (JSON or form; optional `"payload"`, `"source"`). Calls `shared_state["flipper_action"]` and returns its `{ok, action, message, id, queued, ...}` result with `"via": "hook"`; when the plugin is not up yet it queues the action (202, `"via": "queue"`, `"queued": true`). 400 for a missing/blank action |
| `/api/status` | GET | Carries `flipper` (the same snapshot) and `flipper_events` |

```bash
curl -s http://127.0.0.1:8082/api/flipper | python3 -m json.tool
curl -s -X POST -H 'Content-Type: application/json' \
     -d '{"action": "scan"}' http://127.0.0.1:8082/api/flipper/action
curl -s -X POST -d 'action=sync' http://127.0.0.1:8082/api/flipper/action
```

Supported action ids: `scan`, `subghz`, `nfc`, `ir`, `rfid`, `feed`, `play`,
`sync` (the eight buttons) plus `status` and `ping`. Aliases such as
`sub-ghz`, `infrared`, `state` and `pong` resolve to the same actions; an
unknown action answers `{ok: false, message: "unknown action"}`. While the
Flipper is offline a command is queued (`queued: true`) and sent in order as
soon as the next `LOKI|HELLO` arrives.

### shared_state

`plugins/flipper.py` publishes:

- `shared_state["flipper"]` — `{connected, transport, port, firmware, battery,
  app, state, last_event, events_count, event_types, queue_len, actions,
  last_action, error}` plus `enabled, mock, protocol, last_ack, rx_count,
  malformed, delivered_pet, replayed, reconnects, dropped, updated,
  thread_alive`.
- `shared_state["flipper_events"]` — the newest `event_limit` events, each
  `{type, ts, seq, payload, data, raw, ...}` (a Flipper-originated feed/play
  also carries `delivered` / `queued` / `via`; a menu CMD event carries
  `source="cmd"`).
- `shared_state["flipper_queue"]` — outbound commands queued while offline and
  Flipper-originated feed/play events waiting for `pet_action`.
- `shared_state["flipper_action"]` — stable callable
  `flipper_action(action, payload=None, source=None) -> {ok, action, message, id,
  queued, ts, source, ...}` (`message` is `<action> sent` or `queued (offline)`;
  `source` defaults to `"api"`, the screen passes `"screen"`).

## 6. What every action does

Both sides speak the same action ids in newline-terminated, `|`-separated
`key=value` frames (either side may talk first: the Flipper greets on port
open and repeats `LOKI|HELLO|app=loki_companion|fw=<ver>` every 2 s until the
host answers). **Loki → Flipper**: the FAP accepts both
`LOKI|CMD|action=<action>|id=<n>` and the positional
`LOKI|CMD|<id>|<action>|<payload>`; it answers `LOKI|ACK|id=<n>|ok=1`
(`ok=0` for an unknown action) and runs the action. **Flipper menu → Loki**:
the FAP sends `LOKI|CMD|action=<action>|id=<n>`; Loki ACKs it and, for
`feed`/`play`, records the pet action. Radio actions run for a 6 s window and
emit a `LOKI|EVENT|kind=<kind>|name=<name>|id=<n>` line per detection (900 ms
cooldown per kind). `LOKI|STATUS|battery=<0-100>|state=<state>` is sent every
3 s, immediately on a state change, and once after answering `HELLO`.
`LOKI|HELLO|app=loki_companion|fw=<firmware>` also goes out on `sync`/`ping`.

| Button | Action id | On the Flipper | Line back to Loki |
| --- | --- | --- | --- |
| **SCAN** | `scan` | Three radio probes at once for 6 s: Sub-GHz (CC1101, 433.92 MHz, OOK preset), NFC field and 125 kHz RFID field | `kind=subghz name=SubGHz-433`, `kind=nfc name=NFC-Field` or `kind=rfid name=RFID-125kHz` — whichever sees a signal |
| **SUBGHZ** | `subghz` | Sub-GHz receiver on the CC1101 at 433.92 MHz (OOK) for 6 s; emits while the RSSI is above the threshold | `LOKI\|EVENT\|kind=subghz\|name=SubGHz-433\|id=N` |
| **NFC** | `nfc` | NFC field detect for 6 s | `LOKI\|EVENT\|kind=nfc\|name=NFC-Field\|id=N` |
| **IR** | `ir` | IR receive capture for 6 s | `LOKI\|EVENT\|kind=ir\|name=IR-Signal\|id=N` |
| **RFID** | `rfid` | 125 kHz RFID field detect for 6 s | `LOKI\|EVENT\|kind=rfid\|name=RFID-125kHz\|id=N` |
| **FEED** | `feed` | Shows state `feed` for 1.5 s. The FAP menu **Feed** (or **Left** on the Flipper status screen) sends `LOKI\|CMD\|action=feed\|id=N` to Loki | Flipper menu → Loki: delivered once to `shared_state["pet_action"]("feed")` (dragon eats) |
| **PLAY** | `play` | Shows state `play` for 1.5 s. The FAP menu **Play** (or **Right** on the status screen) sends `LOKI\|CMD\|action=play\|id=N` to Loki | Flipper menu → Loki: delivered once to `shared_state["pet_action"]("play")` |
| **SYNC** | `sync` | Sends a fresh HELLO + STATUS (battery + state) | `LOKI\|HELLO\|app=loki_companion\|fw=...` and `LOKI\|STATUS\|battery=NN\|state=idle` |

The scene page's own **FEED** / **PLAY** buttons (and `POST /api/pet/feed|play`)
are the direct local dragon path through `pet_actions` — they do not need the
Flipper. The Flipper's FEED/PLAY are the remote path: the Flipper menu sends
the command to Loki, which feeds/plays the dragon once through
`shared_state["pet_action"]` (or queues it in `flipper_queue` when the pet
plugin is not up yet).

Extra action ids on the API/hook (not overlay buttons): `status` (sends a
`LOKI|STATUS` line) and `ping` (both run for 1.5 s and answer with a `STATUS`).
`sync` also runs 1.5 s and emits `HELLO` + `STATUS`. The Flipper's radio
probes are deliberately light — Sub-GHz is a fixed-frequency RSSI check
(433.92 MHz OOK, above -78 dBm), NFC/RFID are field detectors and IR reports a
captured burst; there is no protocol decoding and nothing is saved to the SD
card. While the app is open it owns the Flipper's USB CDC port, so the Flipper
CLI (`flipper` shell) is not reachable on that port until you press Back to
exit the app. On the Flipper, **OK** opens the menu (Scan,
Sub-GHz, NFC, IR, RFID, Feed, Play, Sync, Status / Ping, Back), **Left** =
feed, **Right** = play and **Back** exits the app; the status screen shows the
link indicator, battery %, `state <state>`, the counters
`e<events> c<rx> a<acks ok>/<err>`, the last event and the last command line.

The mock Flipper (`tools/flipper_mock.py`, also used by `mock = true`) answers
the same commands with a simpler event flavour: `LOKI|EVENT|scan|networks=3`,
`LOKI|EVENT|subghz|freq=433920000|proto=Princeton|key=0x0012AB34`,
`LOKI|EVENT|nfc|uid=...|kind=mifare`, `LOKI|EVENT|ir|proto=NEC|code=...`,
`LOKI|EVENT|rfid|id=...|kind=em4100`, `LOKI|EVENT|feed` and `LOKI|EVENT|play`.

Every event that arrives is appended to `shared_state["flipper_events"]`,
counted in `events_count` and `event_types`, and shown as the tile's last
event. A Flipper-originated `feed`/`play` (menu CMD or `kind=feed|play` EVENT)
is delivered exactly once to `shared_state["pet_action"]` when that callable is
present (otherwise queued and drained later; never both).

## 7. How Flipper events train the brain

Every reward tick `plugins/a2c_brain.py` reads `shared_state["flipper"]` /
`shared_state["flipper_events"]` and turns them into learning signal:

| Term | Config key | Default | When it pays |
| --- | --- | --- | --- |
| `flipper` | `reward_flipper_event` | +2.0 | each new, never-before-paid Flipper event id |
| `flipper` | `reward_flipper_new_type` | +0.5 | each Flipper event type seen for the first time |
| `curiosity` | `reward_curiosity` | +0.02 | each new event kind × the curiosity level (0–1) |
| `curiosity` level | `curiosity_decay` | 0.9 | the level starts at 1.0 and is multiplied by this every scored tick (floor 0) |
| idle penalty | `penalty_idle_with_targets` | 0.05 | extra idle penalty while an AP, client or Flipper event is pending |

- **Dedupe**: paid Flipper event ids are remembered in `seen_flipper` (state
  file v4, newest `flipper_seen_limit` = 512 ids) and new kinds in
  `seen_kinds`; a restart or the same event replayed later never pays twice.
- **Observation features**: the brain's observation block gains
  `flipper_connected`, `flipper_battery`, `flipper_events`,
  `delta_flipper_events`, `flipper_new_types`, `flipper_event_rate`,
  `targets_present`, `engine_health` and `curiosity`; the state also carries
  `masked_actions`, `action_mask` and `curiosity_level`.
- **Action masking**: `mask_idle_when_targets = true` (default) removes `idle`
  from the policy while targets are pending (an AP, a client or a new Flipper
  event); `mask_cooldown_when_degraded = true` (default) removes `cooldown`
  while engines are degraded / erroring. Probabilities are renormalised over
  the allowed actions.
- **Reward breakdown**: the `reward_breakdown["terms"]` dict now includes
  `flipper` and `curiosity` (summed with the other terms before the
  healthy-stack floor and `reward_clip` clamp, as before). The same release adds
  the `mimikatz`, `krawl` and `tools_ready` terms and the faster-learning
  `adaptive_lr`, `reward_norm` and `entropy_decay` keys — the full table is in
  [docs/SETUP.md §16.3](SETUP.md#163-brain-keys-the-flipper-adds).

### Experience replay and best-brain checkpoints

`plugins/experience_replay.py` (stdlib only) is used by
`plugins/companion_brain.py`: each A2C-brain reward tick records one transition
`{ts, reward, raw_reward, terms, action, actor, context, next_context, value,
advantage, updates, id, priority, rare}` to a JSONL file, samples prioritized
mini-batches (captures and events whose reward terms name `cracks` or contain
`flipper` get a boost), and keeps the best brain by rolling reward with an
automatic restore when the rolling reward collapses. It is enabled by default;
`replay_enabled = false` turns it off. Every key below lives under
`[plugins.companion_brain]` and falls back to a safe default when absent:

| Key | Default | Meaning |
| --- | --- | --- |
| `replay_enabled` | `true` | record transitions, sample batches and checkpoint |
| `replay_path` | `~/.local/share/loki/experience_replay.jsonl` | bounded JSONL file of transitions |
| `replay_capacity` | `500` | records kept; the oldest record is evicted first |
| `replay_batch_size` (alias `replay_batch`) | `4` | transitions per offline mini-batch |
| `replay_interval` | `30.0` | seconds between replay batches (0 = record only) |
| `replay_idle_seconds` | `0.0` | > 0: only replay while idle that many seconds |
| `replay_alpha` | `1.0` | sampling weight = priority ** alpha |
| `replay_rare_boost` | `3.0` | boost for `cracks` / `flipper` / high-reward rows |
| `replay_reward_weight` | `1.0` | reward contribution to a row's priority |
| `replay_rare_reward_threshold` | `1.0` | reward at or above this counts as rare |
| `rollout_window` | `20` | ticks in the rolling-reward window (checkpoint window) |
| `restore_drop_pct` | `0.35` | restore the best checkpoint when the rolling reward drops this far (values > 1 are read as percent) |
| `checkpoint_path` | `<state>.best.json` | best-brain checkpoint (e.g. `companion_brain.best.json`) |
| `checkpoint_prev_path` | `<state>.best.prev.json` | rotated previous best, so the only copy is never overwritten |

These are the code defaults `plugins/companion_brain.py` falls back to;
the shipped `config.example.toml` table sets `replay_capacity = 5000`,
`replay_batch = 16`, `rollout_window = 50` and `restore_drop_pct = 0.35`.

The checkpoint of the companion-brain weights is written whenever the rolling
mean reward makes a new high; when the rolling reward later falls more than
`restore_drop_pct` below the best, the best checkpoint is restored (falling
back to the `.prev.json` copy if the best file cannot be read). The state of
the replay/checkpoint side is published as `shared_state["experience_replay"]`
(`enabled, size, capacity, recorded, replayed, best_reward, rolling_reward,
restored, last_batch, path`) and the companion-brain snapshot carries `replay`,
`best` and `rollout` fields.

## 8. Mock mode (no Flipper attached)

You can exercise the whole Flipper path without hardware:

- **Plugin mock mode**: set `mock = true` (or `transport = "mock"`) under
  `[plugins.flipper]`. The plugin uses the in-process `MockFlipperDevice` from
  `tools/flipper_mock.py`: it answers `LOKI|HELLO`, `ACK`s every command,
  emits `STATUS` and a matching `EVENT` for scan/subghz/nfc/ir/rfid/feed/play.
  The FLIPPER tile shows `mock · standby` (tag `FB`).
- **Mock CLI** (no Loki needed):

  ```bash
  python3 tools/flipper_mock.py --demo
  # host> LOKI|HELLO|1|loki / fap < LOKI|HELLO|1|Flipper Zero 1.0.0|loki_companion 1.0.0|87 ...
  python3 tools/flipper_mock.py --serve --emit feed --emit "crack|ssid=Cafe|passwd=latte"
  ```

  `--demo` runs a scripted conversation, `--serve` reads host lines on stdin
  and prints the FAP answers, `--emit TYPE[|key=value...]` queues events,
  `--firmware` / `--app` / `--battery` / `--state` shape the hello/status,
  `--no-auto-events` ACKs commands without the automatic EVENT.
- **Tests**: `tests/test_flipper.py` and the mock CLI library use the same
  device; `python3 tools/check_flipper.py` checks the static contracts
  (FAP files, build script, plugin, mock, tile, UI, web routes, brain terms,
  replay helpers and these docs).

## 9. Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Tile says `standby` / `no Flipper found: no serial port` | Flipper not in USB mode, charge-only cable, or app not open | Use a USB-C **data** cable, open **Apps → Tools → Loki Companion**, check `ls /dev/ttyACM*` (or `COM` on Windows); set `port` explicitly if several ports exist |
| `Permission denied` on `/dev/ttyACM0` | user not in `dialout` | `sudo usermod -aG dialout "$USER"`, log out/in (or reboot), check `groups` |
| Port busy / `Device or resource busy` | another program (qFlipper, screen, ModemManager, another Loki) holds the port | close qFlipper/`screen`/`minicom`, `stop` the other Loki instance; `sudo fuser -v /dev/ttyACM0` or `lsof /dev/ttyACM0` shows the holder; reconnect the Flipper if needed |
| FAP not listed on the Flipper | copied to the wrong folder, or the app was not rescanned | Put `loki_companion.fap` in `apps/Tools/` on the SD card (any folder under `apps/` works; qFlipper → File manager), then **restart the Flipper** (Back/power cycle) and open **Apps → Tools → Loki Companion** |
| Protocol / firmware mismatch (`LOKI\|ACK` errors, `malformed` count rising, app crashes) | FAP built with a different SDK than the firmware on the Flipper (the app targets firmware 1.5.1 / API 88.2) | rebuild for your firmware: `ufbt update --channel=release` (or your firmware's channel, e.g. `unleashed`) then `bash tools/build_fap.sh`, copy the new `.fap`; the plugin expects protocol v1 (`LOKI\|HELLO\|1\|loki`) |
| No battery / no events | Flipper asleep, battery flat, or app closed | wake the Flipper and leave the Loki Companion app open on screen; charge it over USB; check `/api/flipper` shows `connected` |
| Commands say `queued (offline)` | plugin is up but the Flipper is not connected | fix the link above; queued commands are sent in order after the next `LOKI\|HELLO`; `queue_len` shows how many wait |
| Tile says `disabled in config` | `[plugins.flipper] enabled = false` | set `enabled = true` and restart Loki |
| Tile says `not reporting` | plugin not loaded | check `journalctl -u loki.service -n 100` for an import error; `python3 tools/check_flipper.py` lists what is missing |
| `/api/flipper` returns `"via": "queue"` | the bridge plugin is not running (`flipper_action` hook absent) | restart Loki; the HTTP action is queued in `flipper_queue` until the plugin is up |
| BLE never connects | `bleak` missing or wrong `ble_address` | `pip install bleak`, set `transport = "ble"` and the Flipper's BLE address, or use USB (the Loki Companion FAP itself is a USB CDC app) |
| Flipper CLI (`flipper` shell) or qFlipper cannot open the port | the Loki Companion app owns the USB CDC port while it is open | press **Back** on the Flipper to exit the app (the CLI shell returns), then reopen it for Loki; close qFlipper while Loki is using the port |
| Events count stays 0 although connected | Flipper idle / wrong app state | press **SYNC** or **SCAN** on the overlay; check `/api/flipper` `events` and `last_ack` |
| Want to test without hardware | — | set `mock = true` (see [Mock mode](#8-mock-mode-no-flipper-attached)) |
| Loki itself will not boot / the TFT stays white after a restart | a bad `config.toml` edit or a crash in `main()` (not specific to the bridge) | `sudo bash scripts/loki-recover.sh` (diagnose + repair + restart), `--check` for a read-only report, `--safe` for the diagnostic screen, `--logs` for the crash report; see [docs/recovery.md](recovery.md) |

Useful diagnostics:

```bash
python3 tools/check_flipper.py            # static contract check (all areas)
python3 tools/check_flipper.py -q --json  # one line / JSON
python3 tools/flipper_mock.py --demo      # protocol conversation on this machine
curl -s http://127.0.0.1:8082/api/flipper | python3 -m json.tool
sudo journalctl -u loki.service -n 100 --no-pager | grep -i flipper
```

## 10. Safety and legal

The Flipper Zero is a radio tool: Sub-GHz, NFC, IR and RFID operations can
interact with other people's devices, tags, remotes and networks. **Only read
or transmit against devices, tags and networks you own or have written
permission to test**, and follow the radio regulations of your country (there
are frequency, power and duty-cycle limits; some sub-GHz bands are
restricted). Capturing credentials or replaying signals against systems you
are not authorised to test may be illegal.

The Flipper Companion FAP, the bridge plugin and the rest of the tooling are
**installed by you**, on your own hardware. Loki is provided **"as is"**, for
education and lawful use, with no warranty of any kind, and the author is
**not responsible for anything that happens after install** — not for what
you transmit, capture, replay or do with the data. Nothing here is legal
advice. Read [LICENSE](../LICENSE), [NOTICE.md](../NOTICE.md),
[docs/LEGAL.md](LEGAL.md), the case-law notes in
[docs/CASELAW.md](CASELAW.md), and the Krawl honeypot guide
[docs/KRAWL.md](KRAWL.md).

---

Related reading: [docs/flipper-inventory.md](flipper-inventory.md) ·
[flipper/loki_companion/PROTOCOL.md](../flipper/loki_companion/PROTOCOL.md) ·
[docs/SETUP.md](SETUP.md) · [docs/control_plane.md](control_plane.md) ·
[docs/companions.md](companions.md) · [README.md](../README.md) ·
[tools/README.md](../tools/README.md)
