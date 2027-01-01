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
wifite2 (kimocoder/wifite2) + airgeddon in `/opt`, `pip --user` modules,
`metasploit-framework` where apt has it, else Rapid7's guarded `msfupdate.erb`
installer, and mimikatz — a gentilkiwi/mimikatz clone's `x64/mimikatz.exe`
wrapped for `wine`, the Kali apt package when offered, else `pypykatz` via
pip) and then runs `tools/preflight.py`, which verifies each
engine plus the monitor-mode interface, gpsd and the ESP32 serial port and
writes `~/.local/share/loki/preflight.json`. Both run from `loki.service`
`ExecStartPre`, are safe to re-run, and exit 0 even when a tool is absent
(see "First boot on the Pi" in the main README). After an update on the Pi
(`./update.sh`, or `git pull` + `sudo systemctl restart loki.service`) the
restart re-runs both steps, so a newly added engine is provisioned on boot.

## Capture-engine tools (16 engines)

`ENGINES` in `plugins/capture_engines.py` is the roster: 16 engines — 8
daemons (bettercap, kismet, wifite2, airgeddon, airodump, metasploit,
marauder, gps), 4 periodic (hcxtools, hashcat, mimikatz, h4x_tools) and 4 helpers
(wpa_sec, onlinehashcrack, wigle, webgpsmap). **hcxdumptool is removed** from
the roster (not installed, not supervised). A git clone of gentilkiwi/mimikatz
under `/opt/loki/mimikatz` is discovered at runtime and **launches
automatically on boot** through `wine64`/`wine` when present (it shows as the
`mimikatz clone` row in the tools list). A [vil/H4X-Tools](https://github.com/vil/H4X-Tools)
clone in `/opt/loki/h4x-tools` (or the checkout's `h4x-tools/`) is discovered
the same way: the installer clones it, builds a `.venv` and writes the
`h4x-tools` wrapper (guide: [docs/H4X_TOOLS.md](../docs/H4X_TOOLS.md)).

| Tool | What it does |
|------|--------------|
| `tools/provision_engines.sh` | Installs missing engines (apt + git + pip + preflight); required binaries come from `tools/engine_ids.txt`. Flags: `--quiet`/`-q`, `--force`/`-f`, `--no-apt`, `--no-msf`, `--no-git`, `--no-pip`, `--report PATH`, `--list-engines`. The guarded Rapid7 installer is capped by `LOKI_MSF_TIMEOUT` (300 s under systemd, 900 s by hand). |
| `tools/preflight.py` | Verifies every engine plus the monitor interface, gpsd and the ESP32 port; writes `~/.local/share/loki/preflight.json`. Flags: `--json`, `--quiet`, `--strict`, `--list-engines`, `--no-report`, `--report PATH`, `--config PATH`. |
| `tools/engine_ids.py` | Canonical engine id manifest (`tools/engine_ids.txt`, generated from `ENGINES`, read by preflight and the installers). Flags: `--list` (default), `--count`, `--tsv`, `--write`, `--check`, `--from-plugin`, `--manifest PATH`. |
| `tools/selfcheck.py` | Read-only pre-trust check on the Pi: engine binaries/processes/stand-ins, the resolved `bettercap.pcap` path and writability, UI knobs (`scene`, `rotate_seconds`, `start_page`, `pages`, `reward_clip`, `learning`), and a simulated `A2CBrainPlugin` reward tick broken into terms. Flags: `--json`, `-q`, `--config PATH`, `--action NAME`. Exit 0 = no hard problem; 1 = broken `config.toml`, `rotate_seconds != 0`, missing/unwritable handshakes dir, or plugins that cannot be imported; 2 = usage error. No sudo, no network, no repo writes. |
| `tools/install_capture_engines.sh` | Standalone installer for all 16 engines, including Metasploit (`metasploit-framework` via apt, else Rapid7's `msfupdate.erb` installer), wifite2 (kimocoder/wifite2 clone + launcher wrapper), mimikatz (the gentilkiwi/mimikatz clone's `x64/mimikatz.exe` via a `wine` wrapper, Kali apt, else `pypykatz` via pip) and h4x_tools (vil/H4X-Tools clone + `.venv`/requirements + `h4x-tools` wrapper). Flags: `--auto`, `--quiet`, `--list-engines`. |
| `tools/marauder_cli.py` | Host-side `marauder` CLI for the ESP32 Marauder engine: `marauder --port COM3 --command scanall` opens the serial port (pyserial, else raw handle), sends the command and streams the board output; a missing port falls back to the first serial device (COM ports from the Windows SERIALCOMM key, `/dev/ttyUSB*`, `/dev/ttyACM*`). `--list` prints the ports; exit 2 when no port opens. |
| `tools/loki_setup.py` | Core of the repo-root `loki-setup` launcher: one command after clone installs dirs, base apt packages, `.venv` + `requirements.txt` (+ `pyserial`), a validated `config.toml`, all 16 engines (via the two scripts above), the BadUSB gadget + payload folder, the optional Krawl honeypot, the path-rewritten `loki.service` and the `/usr/local/bin/loki-setup` link, then verifies. Modes: `--game-only` (just `dirs venv config service verify`), `tools` (the `engines verify` steps on demand), full install (no args). Flags: `--list`, `--dry-run`, `--skip`, `--all`, `--with-krawl`, `--force`, `--no-apt`, `--no-msf`, `--no-sudo`, `--no-service`, `--no-link`, `--quiet`, `--config`, `--config-source`, `--venv-dir`, `--unit-dir`, `--bin-dir`, `--repo`, `--version`. |
| `tools/caplets.py` | Lists/searches/shows the bundled bettercap caplets in `caplets/` (official + community + loki-*.cap presets), checks `caplets/INDEX.md` and `caplets/SOURCES.json`, and `--sync` copies the folder to `~/caplets`. Flags: `--list`, `--json`, `--search TEXT`, `--source official|loki|community`, `--show NAME`, `--write`, `--check`, `--sync [DIR]`. |
| `tools/gen_config.py` | Regenerates `board_config.h`, `pinout.h` and `config.h` from `config.toml`. |

## BadUSB tools

| Tool | What it does |
|------|--------------|
| `tools/badusb_catalog.py` | Reads `payloads/badusb/`, validates every payload's 5-line header and DuckyScript with the same compiler the plugin uses, and regenerates or checks `docs/badusb-payloads.md`. Flags: `--list`, `--category`, `--risk`, `--os`, `--json`, `--write`, `--check` (exit 1 when the catalog drifts or a payload is invalid, 2 on a usage error). |
| `tools/flipper_badusb.py` | Converts `payloads/badusb/*.duck` into Flipper Zero BadUSB `.txt` scripts in `flipper/badusb/` and packs `flipper/loki_badusb.zip` (contains `badusb/`). Validates every line against the Flipper 1.5.x command/keycode tables (CMD -> GUI, single-letter keys lowercased). Flags: `--list`, `--json`, `--write`, `--check`, `--out DIR`, `--zip PATH`. |

## One-command setup (`loki-setup`)

`./loki-setup` (repo root; bash launcher for `tools/loki_setup.py`) installs
every optional tool after `git clone`: state dirs, base apt packages, `.venv` +
`requirements.txt` (+ `pyserial`), the validated `config.toml` copy, all 16
capture engines (`tools/install_capture_engines.sh` + `tools/provision_engines.sh`),
the BadUSB HID gadget (`scripts/setup_badusb_gadget.sh` + dwc2 boot lines) and
payload folder, the optional Krawl honeypot (`--with-krawl`), the path-rewritten
`loki.service` (enable + restart) and a `/usr/local/bin/loki-setup` link, then
runs `tools/engine_ids.py --check`, `tools/preflight.py` and `tools/selfcheck.py -q`.

**Game first:** a fresh clone is Loki the game (themes, dragon, companions,
passive Krawl honeypot) with no capture tools. `./loki-setup --game-only` runs
only `dirs`, `venv`, `config`, `service` and `verify` (no base-apt, engine,
BadUSB or Krawl downloads; the installed unit comments out the boot-time
engine provisioning); `./loki-setup tools` later runs `engines` + `verify` to
add the capture engines on demand, and `./loki-setup krawl` runs the optional
Krawl honeypot deploy. `loki-setup --list` prints the nine steps, the `tools`
command and both modes. The tools are user-installed:
use them only on networks you own or have written permission to test; the
author is not responsible after install (see `LICENSE`, `NOTICE.md`,
`docs/LEGAL.md`, `docs/CASELAW.md`, `docs/KRAWL.md`).

`loki-setup --list` shows the nine steps (`dirs base venv config engines badusb
krawl service verify`) and the `tools` command; name steps to run a subset or
use `--skip`. Modes: `--game-only` (steps `dirs venv config service verify`
only), `tools` (`engines verify`), full install (no args). Flags: `--dry-run`,
`--force`, `--no-apt`, `--no-msf`, `--no-sudo`, `--no-service`, `--no-link`,
`--quiet`, `--config PATH`, `--config-source PATH`, `--venv-dir`, `--unit-dir`,
`--bin-dir`, `--repo`, `--all`, `--with-krawl` (`--with-krawl`/`--all` cannot
be combined with `--game-only`; run `./loki-setup krawl` later instead).

`config` validates the TOML (parse + `[main]`, `[ui]`, `[plugins.display]`,
`[plugins.a2c_brain]`) before and after an atomic replace, keeps
`config.toml.bak-<timestamp>`, and repairs a truncated file from
`git HEAD:config.toml` (kept as `config.toml.broken-<timestamp>`).

White TFT after install? Run `sudo bash scripts/loki-recover.sh`, then
`LOKI_SAFE_MODE=1 sudo systemctl restart loki`. See `docs/SETUP.md`.

## Flipper Zero tools

| Tool | What it does |
|------|--------------|
| `tools/build_fap.sh` | Builds the Loki Companion FAP (`flipper/loki_companion/`, `application.fam`, firmware 1.5.1 / API 88.2) with `ufbt` and leaves `loki_companion.fap` in `flipper/loki_companion/dist/` for the Flipper SD card (`apps/Tools/`, or any folder under `apps/`). Run `ufbt update --channel=release` (or your firmware's channel) once before the first build. Flags: `--check` (host syntax check + protocol self-test, no SDK needed), `--clean` (remove `dist/` first), `--help`. Exit 0 built/checks passed, 1 failed, 2 usage error. Without `ufbt` it only syntax-checks the C. See `docs/FLIPPER.md` and `flipper/loki_companion/PROTOCOL.md`. |
| `tools/flipper_badusb.py` | Converts `payloads/badusb/*.duck` to Flipper BadUSB `.txt` files in `flipper/badusb/` + `flipper/loki_badusb.zip` (copy to the SD card `badusb/` folder). `--write` regenerates, `--check` verifies, `--list` lists. See `docs/FLIPPER.md` section 3.4. |
| `tools/flipper_mock.py` | Mock Flipper Zero speaking the `LOKI\|` line protocol (library `MockFlipperDevice` / `MockSerial` + CLI). Flags: `--demo` (scripted host/FAP conversation), `--serve` (stdin host lines -> stdout FAP lines), `--emit TYPE[\|key=value...]` (queue an EVENT; repeatable), `--firmware`, `--app`, `--battery N`, `--state NAME`, `--no-auto-events`, `--help`. Used by `[plugins.flipper] mock = true`, `tests/test_flipper.py` and the contract check. |
| `tools/check_flipper.py` | Static/contract check for the whole Flipper Zero stack: areas `assets`, `fap`, `build`, `plugin`, `mock`, `tiles`, `ui`, `web`, `brain`, `replay`, `docs`, `roster`, `release` (legacy engine refs, mimikatz clone auto-start, legal docs, game-only setup, clean tree, release-set hygiene from `repo_audit` rules + `docs/REBUILD.md` setup commands). Flags: `--json`, `-q`, `--only AREA[,AREA]` (areas or check ids), `--list-checks`, `--root PATH`. Exit 0 all pass, 1 a check failed, 2 usage error. Read-only; no Flipper needed. |

Flipper config keys (`[plugins.flipper]`, all optional; the shipped
`config.example.toml` table sets the common ones and `ble_address` / `max_queue`
fall back to the defaults shown):
`enabled = true`, `port = "auto"`, `baud = 115200`, `transport = "auto"`
(`auto` / `usb` / `ble` / `mock`), `poll_interval = 0.25`,
`reconnect_seconds = 5.0`, `event_limit = 64`, `mock = false`,
`ble_address = ""`, `max_queue = 64`.

Brain keys the Flipper adds (`[plugins.a2c_brain]`): `reward_flipper_event = 2.0`,
`reward_flipper_new_type = 0.5`, `reward_curiosity = 0.02`,
`curiosity_decay = 0.9`, `penalty_idle_with_targets = 0.05`,
`flipper_seen_limit = 512`, `mask_idle_when_targets = true`,
`mask_cooldown_when_degraded = true`.

Also new in `[plugins.a2c_brain]` this release: `reward_mimikatz_cred = 1.5`,
`mimikatz_seen_limit = 512`, `reward_krawl_hit = 0.2`, `reward_krawl_cred = 0.5`,
`reward_tools_ready = 0.75`, `tools_ready_threshold = 3`, `adaptive_lr = true`,
`lr_decay = 0.999`, `lr_min_scale = 0.25`, `reward_norm = true`,
`reward_norm_alpha = 0.01`, `reward_norm_floor = 0.05`, `entropy_decay = 0.9999`,
`entropy_min = 0.002` (new breakdown terms `mimikatz`, `krawl`, `tools_ready`).

Replay + best-brain checkpoint keys the Flipper events feed
(`[plugins.companion_brain]`, `plugins/experience_replay.py`):
`replay_enabled = true`, `replay_path = "~/.local/share/loki/experience_replay.jsonl"`,
`replay_capacity = 500`, `replay_batch_size = 4` (alias `replay_batch`),
`replay_interval = 30.0`, `replay_idle_seconds = 0.0`, `replay_alpha = 1.0`,
`replay_rare_boost = 3.0`, `replay_reward_weight = 1.0`,
`replay_rare_reward_threshold = 1.0`, `rollout_window = 20`,
`restore_drop_pct = 0.35`, `checkpoint_path` (default `<state>.best.json`),
`checkpoint_prev_path` (default `<state>.best.prev.json`).

Full guide: `docs/FLIPPER.md`; asset list: `docs/flipper-inventory.md`;
protocol: `flipper/loki_companion/PROTOCOL.md`.

## Release audit (secrets, local state, config.toml)

| Tool | What it does |
|------|--------------|
| `tools/repo_audit.py` | Pre-push gate: scans the release tree (tracked + untracked-not-ignored, or every file outside git) for API keys/tokens (`SECRET_RULES`), secret values in `.toml`/config-like files (`config-secret`), local state (`handshakes/`, `*.pcap`, `*.22000`, `*_state.json`, `config.local.toml`, `.env`, `krawl.env`, `*.pem`, `*.db`, `logs/` ...), invalid `.toml` / missing `config.toml`, and reports local user paths / tracked binaries / >2 MB files as non-blocking review notes. Flags: `--json`, `-q`, `--history` (scan `git log -p --all` for secrets/state ever added), `--include-ignored`, `--strict`, `--root PATH`. Exit 0 clean, 1 findings, 2 usage error. Read-only, stdlib only, masks secrets in its output. |
| `loki_config.py` | Config loader used by `main.py` and `tools/preflight.py`: reads `config.toml` (or `config.example.toml` when the real file is missing on a fresh clone) and deep-merges the gitignored `config.local.toml` (or `$LOKI_CONFIG_LOCAL`) over it, so real keys never live in the tracked file. `config.local.toml.example` is the template. |
| `.githooks/pre-commit` | Optional local hook: `git config core.hooksPath .githooks` runs `tools/repo_audit.py -q` before every commit. CI runs the same audit with `--history` in `.github/workflows/audit.yml`. |

Full release procedure (what never ships, where keys go, incident recovery,
screenshots/docs checks): `docs/RELEASE.md`.
