# Config generation tools

`config.toml` (repo root) is the **single source of truth** for board settings
and pin assignments used by the C firmware.

The three C headers are generated from it and should not be edited by hand:

| Generated file | Contents |
|----------------|----------|
| `board_config.h` | Frequencies, capacities, timing, feature flags |
| `pinout.h` | GPIO / SPI / I2C / UART pin assignments |
| `config.h` | Umbrella `#include` pulling in the two above |

## Editing configuration

1. Change the value in `config.toml`.
2. Run `python3 tools/gen_config.py`.
3. Rebuild the firmware (`make`).

## TOML section guide

| Section | Emits |
|---------|-------|
| `[build.board]` | Numeric/string settings as C literals |
| `[build.board.hex]` | Integers as `0x…` hex in C |
| `[build.board.raw]` | Values as raw C identifiers (no quotes) |
| `[build.pinout]` | Pin numbers |
| `[build.pinout.hex]` | Pin-related hex constants (e.g. I2C addresses) |
| `[build.pinout.raw]` | Chip-select / alias macros (`TFT_CS`, etc.) |

## Regenerating headers

```bash
python3 tools/gen_config.py
```

Requires Python 3.11+ (uses `tomllib`). Writes `board_config.h`, `pinout.h`
and `config.h` to the repo root and prints a short confirmation. The Makefile
does not run the generator; invoke it yourself before `make`.

## Adding a new setting

1. Add the key/value pair to the right `[build.*]` section in `config.toml`.
2. Run `python3 tools/gen_config.py`.
3. The new `#define` appears in the relevant generated header with the same
   name as the TOML key and the converted value.

## Boot-time provisioning

`tools/provision_engines.sh` installs every capture engine (apt packages —
adding Kismet's own apt repo when Debian 13 has no kismet candidate —
wifite2 + airgeddon in `/opt`, `pip --user` modules) and then runs
`tools/preflight.py`, which verifies each engine plus the monitor-mode
interface, gpsd and the ESP32 serial port and writes
`~/.local/share/loki/preflight.json`. Both run from `loki.service`
`ExecStartPre`, are safe to re-run, and exit 0 even when a tool is absent
(see "First boot on the Pi" in the main README).
