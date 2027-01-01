# Loki Companion wire protocol

The Loki Companion Flipper app (appid `loki_companion`) talks to Loki over the
Flipper's USB CDC virtual COM port.

- **Transport:** USB CDC (single CDC interface, `usb_cdc_single`), opened by the host at **115200 8N1**.
- **Framing:** one ASCII frame per line, terminated by `\n`. Every frame starts with `LOKI|` and its fields are `|`-separated `key=value` pairs.
- **Who talks first:** either side. The Flipper greets on port open (DTR) and repeats every 2 s until it hears anything from the host; a host `HELLO` is answered immediately.
- While the app is open it owns the CDC port (the CLI shell is detached) and hands it back to the CLI when it exits.
- Exiting the app (**Back**) also stops any radio probe still running (NFC released, RFID/IR timers stopped, Sub-GHz idle/sleep); no further `EVENT` or `STATUS` frames are sent after that.

## Frames

| Frame (exact shape) | Direction | When |
|---|---|---|
| `LOKI\|HELLO\|app=loki_companion\|fw=<ver>` | Flipper -> Loki | Port opened (DTR), every 2 s until the host answers, reply to a host `HELLO`, and on `sync` / `ping` |
| `LOKI\|EVENT\|kind=<kind>\|name=<name>\|id=<id>` | Flipper -> Loki | A local radio detection during an active radio activity |
| `LOKI\|CMD\|action=<action>\|id=<n>` | either direction | A command. The sender picks `id`; the receiver answers with `ACK` echoing it |
| `LOKI\|ACK\|id=<n>\|ok=1` | reply | Response to a `CMD`: `ok=1` accepted, `ok=0` for a rejected/unknown action |
| `LOKI\|STATUS\|battery=<pct>\|state=<state>` | Flipper -> Loki | Every 3 s, immediately on a state change, and after answering `HELLO` |

### HELLO

```
LOKI|HELLO|app=loki_companion|fw=1.5.1
```

- `app` is always `loki_companion`.
- `fw` is the Flipper firmware version (`version_get_version(NULL)`), sanitised to `[A-Za-z0-9._-]` (anything else becomes `_`), e.g. `1.5.1` or `1.5.1_dev_`.

### EVENT

```
LOKI|EVENT|kind=subghz|name=SubGHz-433|id=3
```

- `kind` is one of `subghz`, `nfc`, `rfid`, `ir`.
- `name` is a short token-safe label:

| kind | name | detected as |
|---|---|---|
| `subghz` | `SubGHz-433` | 433.92 MHz OOK RX, RSSI above -78 dBm |
| `nfc` | `NFC-Field` | NFC reader field present |
| `rfid` | `RFID-<kHz>kHz` (e.g. `RFID-125kHz`) | 125 kHz field present |
| `ir` | `IR-Signal` | burst of IR edges followed by silence |

- `id` is the Flipper's event counter (starts at 1, +1 per emitted event).
- Events are only emitted during a radio activity (the 6 s window after a `scan`, `subghz`, `nfc`, `rfid` or `ir` command); each kind has a 900 ms cooldown so one burst does not flood the link.

### CMD

```
LOKI|CMD|action=scan|id=7
```

Actions and what the Flipper does with them:

| `action` | Flipper state while active | Window | Local behaviour |
|---|---|---|---|
| `scan` | `scanning` | 6 s | Sub-GHz + NFC + RFID probes together |
| `subghz` | `subghz` | 6 s | 433.92 MHz RSSI probe |
| `nfc` | `nfc` | 6 s | NFC field-detect probe |
| `rfid` | `rfid` | 6 s | 125 kHz field-detect probe |
| `ir` | `ir` | 6 s | IR edge capture + silence-timeout probe |
| `feed` | `feed` | 1.5 s | LED/vibro feedback only |
| `play` | `play` | 1.5 s | LED/vibro feedback only |
| `sync` | `sync` | 1.5 s | also emits `HELLO` and `STATUS` |
| `ping` | `ping` | 1.5 s | also emits `STATUS` |
| `status` | `ping` | 1.5 s | also emits `STATUS` |

- **Loki -> Flipper:** an accepted action is answered with `LOKI|ACK|id=<n>|ok=1`; an unknown or empty action with `LOKI|ACK|id=<n>|ok=0`. The action starts the matching activity and the Flipper screen shows the new state.
- **Flipper -> Loki:** a menu item sends `LOKI|CMD|action=<action>|id=<n>` with the Flipper's own counter (starts at 1). On the status screen `OK` opens the menu, `Left` sends `feed`, `Right` sends `play`, `Back` exits. The Flipper starts the same local activity, shows the host's `ACK` (`ack #n ok` / `ack #n err`) and counts it.

The Flipper always sends the key=value form above. Its parser also accepts the positional forms some Loki builds use, so both work on the wire:

| Positional form | Equivalent key=value form |
|---|---|
| `LOKI\|CMD\|<id>\|<action>\|<payload>` | `LOKI\|CMD\|action=<action>\|id=<id>` |
| `LOKI\|ACK\|<id>\|<ok or err>\|<message>` | `LOKI\|ACK\|id=<id>\|ok=1` |
| `LOKI\|STATUS\|<state>\|<battery>` | `LOKI\|STATUS\|battery=<battery>\|state=<state>` |
| `LOKI\|HELLO\|<proto>\|<peer>\|<app>\|<battery>` | `LOKI\|HELLO\|app=loki_companion\|fw=<ver>` |

### ACK

```
LOKI|ACK|id=7|ok=1
LOKI|ACK|id=8|ok=0
```

`id` echoes the `CMD` id. `ok=1` means the action was accepted, `ok=0` means it was rejected.

### STATUS

```
LOKI|STATUS|battery=87|state=scanning
```

- `battery` is the Flipper battery percentage (0-100).
- `state` is one of: `idle`, `scanning`, `subghz`, `nfc`, `ir`, `rfid`, `feed`, `play`, `sync`, `ping`.
- Sent every 3 s while the host is present, immediately when the state changes, and once after answering a host `HELLO`.

## Timing

| Constant | Value |
|---|---|
| Baud rate (host port setting) | 115200 8N1 |
| Radio activity window | 6000 ms |
| Feed/play/sync/ping window | 1500 ms |
| STATUS period | 3000 ms |
| HELLO retry while unanswered | 2000 ms |
| EVENT cooldown per kind | 900 ms |
| Worker tick | ~100 ms |
| Max line length | 159 bytes (longer lines are dropped) |

## Parser rules (Flipper side)

- A frame must start with `LOKI|` (a bare `HELLO|...` without the prefix is also accepted). `\r` and `\n` are stripped; empty lines are ignored.
- Fields are `key=value` in any order. Unknown keys are ignored.
- Positional fallbacks (table above) are accepted for `CMD`, `ACK`, `STATUS` and `HELLO`.
- A line with an unknown frame type or garbage is ignored silently; a frame longer than 159 bytes is dropped.
- `battery` is only accepted in 0-100; `id` must be a decimal number.

## Example session

```
Flipper                                        Loki
  --> LOKI|HELLO|app=loki_companion|fw=1.5.1
  <-- LOKI|HELLO|1|loki
  --> LOKI|STATUS|battery=87|state=idle

  <-- LOKI|CMD|action=scan|id=1
  --> LOKI|ACK|id=1|ok=1
  --> LOKI|STATUS|battery=87|state=scanning
  --> LOKI|EVENT|kind=nfc|name=NFC-Field|id=1
  --> LOKI|STATUS|battery=86|state=idle

  --> LOKI|CMD|action=feed|id=1
  <-- LOKI|ACK|id=1|ok=1
  --> LOKI|STATUS|battery=86|state=feed
  --> LOKI|STATUS|battery=86|state=idle

  <-- LOKI|CMD|9|play|
  --> LOKI|ACK|id=9|ok=1
```

(The last exchange uses the positional `CMD` form, which the Flipper accepts the
same as `LOKI|CMD|action=play|id=9`.)
