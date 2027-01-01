# Loki Companion — Flipper Zero app (`loki_companion`)

The Flipper Zero side of the Loki companion. It opens a USB CDC serial link to
Loki, shows the link/battery/counters on the Flipper screen, and gives Loki ten
controls: **Scan, Sub-GHz, NFC, IR, RFID, Feed, Play, Sync, Status/Ping, Back**.
Radio actions run on the Flipper itself and report what they detect as `EVENT`
frames; the menu items also send `CMD` frames up to Loki.

| | |
|---|---|
| appid | `loki_companion` |
| name / category | `Loki Companion` / `Tools` |
| entry point | `loki_companion_app` |
| version / icon | 1.0 / `assets/icon/loki_companion.png` (10x10 PNG) |
| built against | Flipper firmware 1.5.1 SDK (API 88.2, target F7) |

## What it does

- **Status screen** — Loki link state, battery, current state, counters
  (events sent, commands received, ACKs ok/err), last event, last command and a
  short toast line.
- **Menu (OK on the status screen)** — `Scan`, `Sub-GHz`, `NFC`, `IR`, `RFID`,
  `Feed`, `Play`, `Sync`, `Status / Ping`, `Back`.
- **Radio probes** — real presence/RSSI checks on the Flipper radios; a detection
  is emitted as `LOKI|EVENT|kind=<kind>|name=<name>|id=<n>` (see `PROTOCOL.md`).
- **Feedback** — every menu action, event and ACK blinks the LED green/red and
  gives a short vibration; the top line shows the toast for ~2 s.
- **USB CDC link at 115200 8N1** — newline-delimited `LOKI|...` frames, both
  directions. The app takes the CDC port from the CLI shell while it is open
  and gives it back on exit.

## Screen

```
LOKI   * LINK            87%      <- title, link dot, battery (87%+ = charging)
state scanning                    <- idle | scanning | subghz | nfc | ir | rfid | feed | play | sync | ping
e3 c2 a2/0                        <- events sent, commands received, ACKs ok/err
E nfc NFC-Field #3                <- last EVENT sent
C rx scan #2                      <- last command (rx = from Loki, tx = sent to Loki, ack #n ok/err)
OK menu  BACK exit                <- or a 2 s toast such as "evt nfc #3" / "ack #2 ok"
```

Link indicator: filled dot + `LINK` = the host has spoken; circle + `WAIT` = the
host opened the port (DTR) but nothing received yet; `unlinked` = no host.

Buttons on the status screen: `OK` opens the menu, `Left` sends **feed**
immediately, `Right` sends **play**, `Back` exits the app. Inside the menu,
`Back` returns to the status screen.

## Controls

| Menu item | Sends to Loki | Flipper state | What the Flipper does locally |
|---|---|---|---|
| Scan | `LOKI\|CMD\|action=scan\|id=<n>` | `scanning` (6 s) | Sub-GHz 433.92 MHz RSSI + NFC field + RFID field probes |
| Sub-GHz | `...action=subghz...` | `subghz` (6 s) | CC1101 RX at 433.92 MHz OOK; RSSI above −78 dBm -> `EVENT kind=subghz name=SubGHz-433` |
| NFC | `...action=nfc...` | `nfc` (6 s) | NFC field detect -> `EVENT kind=nfc name=NFC-Field` |
| IR | `...action=ir...` | `ir` (6 s) | IR async capture; a burst that ends in silence -> `EVENT kind=ir name=IR-Signal` |
| RFID | `...action=rfid...` | `rfid` (6 s) | 125 kHz field detect -> `EVENT kind=rfid name=RFID-<kHz>kHz` |
| Feed | `...action=feed...` | `feed` (1.5 s) | LED + vibro (and Loki feeds the dragon when it handles the CMD) |
| Play | `...action=play...` | `play` (1.5 s) | LED + vibro (and Loki plays when it handles the CMD) |
| Sync | `...action=sync...` | `sync` (1.5 s) | also emits `HELLO` + `STATUS` right away |
| Status / Ping | `...action=ping...` | `ping` (1.5 s) | also emits `STATUS` |
| Back | — | — | returns to the status screen |

Loki can drive the same actions from its side: send
`LOKI|CMD|action=<action>|id=<n>`; the Flipper starts the activity and answers
`LOKI|ACK|id=<n>|ok=1` (`ok=0` for an unknown action). Each EVENT kind has a
900 ms cooldown; events stop when the 6 s window closes and the state returns
to `idle`.

## Build

Requirements: [uFBT](https://docs.flipper.net/development/cli) (`pip install ufbt`)
with a release SDK new enough for API 88.2 (firmware 1.5.1). `ufbt update --channel=release`
installs it. The same sources also compile cleanly against the 1.4.3 SDK (API
87.1): a FAP built with the 1.5.1 SDK declares API 88.2 and wants firmware
1.5.1 or newer, so on an older release (`ufbt update --local
flipper-z-f7-sdk-1.4.3.zip`, or your firmware's channel) rebuild it with
that firmware's SDK.

From the repo root:

```sh
tools/build_fap.sh            # builds flipper/loki_companion/dist/loki_companion.fap
tools/build_fap.sh --check    # host syntax check + protocol self-test, no SDK needed
tools/build_fap.sh --clean    # remove dist/ first
```

Or from the app directory directly:

```sh
cd flipper/loki_companion
ufbt                           # -> dist/loki_companion.fap
ufbt launch                    # build, upload and start on a connected Flipper
```

If `ufbt` is not installed (or no SDK is available), `tools/build_fap.sh` says so
clearly and falls back to a syntax check of every C file (against a small SDK
interface shim) plus the `loki_protocol.c` self-test when a host compiler that
can link is present.

### Install on the Flipper

- **With USB:** plug the Flipper in, run `cd flipper/loki_companion && ufbt launch`.
- **From SD card:** copy `dist/loki_companion.fap` to `apps/Tools/loki_companion.fap`
  on the Flipper SD card (or via qFlipper), then open it from
  `Apps -> Tools -> Loki Companion`.

## Connect and use

1. Plug the Flipper into the Loki host (Pi or PC) with a USB-C data cable.
2. On the Flipper open `Apps -> Tools -> Loki Companion`. The screen starts on
   the status screen and switches USB to the single CDC serial port.
3. On the Loki host, connect the serial port at **115200 8N1**: usually
   `/dev/ttyACM0` on the Pi or `COM<n>` on Windows (the Flipper CDC is VID
   `0483`, PID `5740`). With the Loki bridge plugin running, the Flipper gets a
   `LOKI|HELLO|1|loki` greeting, answers with
   `LOKI|HELLO|app=loki_companion|fw=<version>`, and the dot turns solid (`LINK`).
4. Press `OK` for the menu and pick an action, or use `Left` = feed and
   `Right` = play from the status screen. After a menu pick the app returns to
   the status screen so you can watch the state and the reply. Watch the
   counter row and toast line to see the link working.
5. `Back` from the status screen exits the app; the CLI serial shell returns.

While the app is open the Flipper CLI (`flipper` command shell) is not
available on the same port — that is expected, the app owns the CDC interface.
Baud rate does not change the USB link speed; 115200 8N1 is the convention the
Loki side uses when it opens the port.

## Wire protocol

Frames are newline-terminated ASCII lines starting with `LOKI|`:

```
Flipper -> Loki   LOKI|HELLO|app=loki_companion|fw=<ver>
Flipper -> Loki   LOKI|EVENT|kind=<subghz|nfc|ir|rfid>|name=<name>|id=<n>
either direction  LOKI|CMD|action=<scan|subghz|nfc|ir|rfid|feed|play|sync|ping|status>|id=<n>
reply             LOKI|ACK|id=<n>|ok=1          (ok=0 = rejected/unknown action)
Flipper -> Loki   LOKI|STATUS|battery=<pct>|state=<idle|scanning|...>
```

`PROTOCOL.md` in this directory is the full contract: timing, state names,
action table, positional fallbacks the parser accepts (for bridges that send
`LOKI|CMD|<id>|<action>|<payload>`), and an example session.

## Files

| File | Purpose |
|---|---|
| `application.fam` | Flipper app manifest (appid `loki_companion`, entry `loki_companion_app`, category `Tools`, icon) |
| `loki_companion.c` | Entry point, status screen, menu, activity/probe engine, LED/vibro feedback |
| `loki_link.c` / `loki_link.h` | USB CDC takeover (from the CLI VCP), callbacks, worker thread, TX chunking, HELLO/STATUS timers |
| `loki_protocol.c` / `loki_protocol.h` | Pure C frame builders + lenient parser (no SDK dependencies) |
| `selftest/loki_protocol_selftest.c` | Host self-test: exact contract frames, parsing, positional forms, junk input |
| `assets/icon/loki_companion.png` | 10x10 app icon |
| `PROTOCOL.md` | Wire protocol contract |
| `dist/loki_companion.fap` | Build output (not tracked) |

## Notes and limits

- The radio probes are deliberately light: Sub-GHz is a fixed-frequency RSSI
  check, NFC/RFID are field detectors, IR reports a captured burst. No protocol
  decoding, no saving captures to the SD card.
- Sub-GHz uses the internal CC1101 (`cc1101_int`); an external board is not
  addressed.
- `feed` and `play` are requests to Loki (`CMD`), confirmed by Loki's `ACK`; the
  Flipper shows its own LED/vibro pulse and `feed`/`play` state while waiting.
- The Flipper's event ids and command ids are separate counters, each starting
  at 1 for every app launch.
- If the host never reads (DTR never rises and no frame arrives), TX stays
  queued and the screen shows `unlinked`.
- Leaving the app (**Back**) stops whatever radio probe the last activity left
  running — the NFC HAL is released, the RFID and IR timers are stopped and the
  Sub-GHz radio is put to idle/sleep — and hands the USB CDC port back to the
  CLI shell.
