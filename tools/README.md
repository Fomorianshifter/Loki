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

## Capture-engine tools (15 engines)

`ENGINES` in `plugins/capture_engines.py` is the roster: 15 engines — 8
daemons (bettercap, kismet, wifite2, airgeddon, airodump, metasploit,
marauder, gps), 3 periodic (hcxtools, hashcat, mimikatz) and 4 helpers
(wpa_sec, onlinehashcrack, wigle, webgpsmap).

| Tool | What it does |
|------|--------------|
| `tools/provision_engines.sh` | Installs missing engines (apt + git + pip + preflight); required binaries come from `tools/engine_ids.txt`. Flags: `--quiet`/`-q`, `--force`/`-f`, `--no-apt`, `--no-msf`, `--no-git`, `--no-pip`, `--report PATH`, `--list-engines`. The guarded Rapid7 installer is capped by `LOKI_MSF_TIMEOUT` (300 s under systemd, 900 s by hand). |
| `tools/preflight.py` | Verifies every engine plus the monitor interface, gpsd and the ESP32 port; writes `~/.local/share/loki/preflight.json`. Flags: `--json`, `--quiet`, `--strict`, `--list-engines`, `--no-report`, `--report PATH`, `--config PATH`. |
| `tools/engine_ids.py` | Canonical engine id manifest (`tools/engine_ids.txt`, generated from `ENGINES`, read by preflight and the installers). Flags: `--list` (default), `--count`, `--tsv`, `--write`, `--check`, `--from-plugin`, `--manifest PATH`. |
| `tools/selfcheck.py` | Read-only pre-trust check on the Pi: engine binaries/processes/stand-ins, the resolved `bettercap.pcap` path and writability, UI knobs (`scene`, `rotate_seconds`, `start_page`, `pages`, `reward_clip`, `learning`), and a simulated `A2CBrainPlugin` reward tick broken into terms. Flags: `--json`, `-q`, `--config PATH`, `--action NAME`. Exit 0 = no hard problem; 1 = broken `config.toml`, `rotate_seconds != 0`, missing/unwritable handshakes dir, or plugins that cannot be imported; 2 = usage error. No sudo, no network, no repo writes. |
| `tools/install_capture_engines.sh` | Standalone installer for all 15 engines, including Metasploit (`metasploit-framework` via apt, else Rapid7's `msfupdate.erb` installer), wifite2 (kimocoder/wifite2 clone + launcher wrapper) and mimikatz (the gentilkiwi/mimikatz clone's `x64/mimikatz.exe` via a `wine` wrapper, Kali apt, else `pypykatz` via pip). Flags: `--auto`, `--quiet`, `--list-engines`. |
| `tools/marauder_cli.py` | Host-side `marauder` CLI for the ESP32 Marauder engine: `marauder --port COM3 --command scanall` opens the serial port (pyserial, else raw handle), sends the command and streams the board output; a missing port falls back to the first serial device (COM ports from the Windows SERIALCOMM key, `/dev/ttyUSB*`, `/dev/ttyACM*`). `--list` prints the ports; exit 2 when no port opens. |
| `tools/loki_setup.py` | Core of the repo-root `loki-setup` launcher: one command after clone installs dirs, base apt packages, `.venv` + `requirements.txt` (+ `pyserial`), a validated `config.toml`, all 15 engines (via the two scripts above), the BadUSB gadget + payload folder, the optional Krawl honeypot, the path-rewritten `loki.service` and the `/usr/local/bin/loki-setup` link, then verifies. Flags: `--list`, `--dry-run`, `--skip`, `--all`, `--with-krawl`, `--force`, `--no-apt`, `--no-msf`, `--no-sudo`, `--no-service`, `--no-link`, `--quiet`, `--config`, `--config-source`, `--venv-dir`, `--unit-dir`, `--bin-dir`, `--repo`, `--version`. |
| `tools/gen_config.py` | Regenerates `board_config.h`, `pinout.h` and `config.h` from `config.toml`. |

## BadUSB tools

| Tool | What it does |
|------|--------------|
| `tools/badusb_catalog.py` | Reads `payloads/badusb/`, validates every payload's 5-line header and DuckyScript with the same compiler the plugin uses, and regenerates or checks `docs/badusb-payloads.md`. Flags: `--list`, `--category`, `--risk`, `--os`, `--json`, `--write`, `--check` (exit 1 when the catalog drifts or a payload is invalid, 2 on a usage error). |

## One-command setup (`loki-setup`)

`./loki-setup` (repo root; bash launcher for `tools/loki_setup.py`) installs
every optional tool after `git clone`: state dirs, base apt packages, `.venv` +
`requirements.txt` (+ `pyserial`), the validated `config.toml` copy, all 15
capture engines (`tools/install_capture_engines.sh` + `tools/provision_engines.sh`),
the BadUSB HID gadget (`scripts/setup_badusb_gadget.sh` + dwc2 boot lines) and
payload folder, the optional Krawl honeypot (`--with-krawl`), the path-rewritten
`loki.service` (enable + restart) and a `/usr/local/bin/loki-setup` link, then
runs `tools/engine_ids.py --check`, `tools/preflight.py` and `tools/selfcheck.py -q`.

`loki-setup --list` shows the nine steps (`dirs base venv config engines badusb
krawl service verify`); name steps to run a subset or use `--skip`. Flags:
`--dry-run`, `--force`, `--no-apt`, `--no-msf`, `--no-sudo`, `--no-service`,
`--no-link`, `--quiet`, `--config PATH`, `--config-source PATH`, `--venv-dir`,
`--unit-dir`, `--bin-dir`, `--repo`, `--all`, `--with-krawl`.

`config` validates the TOML (parse + `[main]`, `[ui]`, `[plugins.display]`,
`[plugins.ai_brain]`) before and after an atomic replace, keeps
`config.toml.bak-<timestamp>`, and repairs a truncated file from
`git HEAD:config.toml` (kept as `config.toml.broken-<timestamp>`).

White TFT after install? Run `sudo bash scripts/loki-recover.sh`, then
`LOKI_SAFE_MODE=1 sudo systemctl restart loki`. See `docs/SETUP.md`.

## Release audit (secrets, local state, config.toml)

| Tool | What it does |
|------|--------------|
| `tools/repo_audit.py` | Pre-push gate: scans the release tree (tracked + untracked-not-ignored, or every file outside git) for API keys/tokens (`SECRET_RULES`), secret values in `.toml`/config-like files (`config-secret`), local state (`handshakes/`, `*.pcap`, `*.22000`, `*_state.json`, `config.local.toml`, `.env`, `krawl.env`, `*.pem`, `*.db`, `logs/` ...), invalid `.toml` / missing `config.toml`, and reports local user paths / tracked binaries / >2 MB files as non-blocking review notes. Flags: `--json`, `-q`, `--history` (scan `git log -p --all` for secrets/state ever added), `--include-ignored`, `--strict`, `--root PATH`. Exit 0 clean, 1 findings, 2 usage error. Read-only, stdlib only, masks secrets in its output. |
| `loki_config.py` | Config loader used by `main.py` and `tools/preflight.py`: reads `config.toml` (or `config.example.toml` when the real file is missing on a fresh clone) and deep-merges the gitignored `config.local.toml` (or `$LOKI_CONFIG_LOCAL`) over it, so real keys never live in the tracked file. `config.local.toml.example` is the template. |
| `.githooks/pre-commit` | Optional local hook: `git config core.hooksPath .githooks` runs `tools/repo_audit.py -q` before every commit. CI runs the same audit with `--history` in `.github/workflows/audit.yml`. |

Full release procedure (what never ships, where keys go, incident recovery,
screenshots/docs checks): `docs/RELEASE.md`.
