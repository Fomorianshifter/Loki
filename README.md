# Loki

> [!WARNING]
> **For legal auditing of your own devices. DO NOT USE ON SOMEONE'S NETWORK WITHOUT PERMISSION.**

Loki is a dragon companion for a **Raspberry Pi** with a **3.5" ILI9486 480x320 TFT** display. A Python runtime loads plugins, grows Loki from an egg through hatchling, juvenile, and adult stages, draws the dragon on the display, and serves a local web dashboard. Wi-Fi capture plugins add a Pwnagotchi-style stack: a cracked-password card, an A2C brain, and an auto-started supervisor for 16 capture engines (bettercap, kismet, wifite2, airgeddon, airodump, metasploit, mimikatz, marauder, gps, hcxtools, hashcat, wpa-sec, onlinehashcrack, wigle, webgpsmap, h4x_tools).

The repo also carries the C hardware layer (HAL modules and drivers for SPI/I2C/UART/GPIO, TFT, SD card, flash, EEPROM, RS-485/CAN, Flipper Zero UART) and its build scripts.

## Game first, tools later

**A fresh clone is Loki the game first**: themes, the dragon, companions and the passive Krawl honeypot. No capture tools are installed until you ask for them. Run `./loki-setup --game-only` for the game — it runs only `dirs`, `venv`, `config`, `service` and `verify`, with no base-apt, capture-engine, BadUSB or Krawl downloads, and its service unit comments out the boot-time engine provisioning so the first boot goes straight to the game screen. Later, `./loki-setup tools` installs the capture engines on demand (`engines` + `verify`), and `./loki-setup krawl` installs the optional Krawl honeypot deploy. `./loki-setup --list` prints the nine steps and both shortcuts. Everything beyond the game is installed by you on your own machine: use the tools only on networks you own or have written permission to test, and the author is not responsible for anything that happens after install. See [LICENSE](LICENSE), [NOTICE.md](NOTICE.md), [docs/LEGAL.md](docs/LEGAL.md), [docs/CASELAW.md](docs/CASELAW.md) and [docs/KRAWL.md](docs/KRAWL.md).

## Creator, Liability and Use Disclaimer

> [!IMPORTANT]
> **Creator: Fomorianshifter (GitHub [Fomorianshifter](https://github.com/Fomorianshifter)).** Loki is provided **"as is"**, for education and lawful use, with no warranty of any kind. The creator is **not responsible or liable for any third party's actions, installations, modifications, misuse or consequences**. The repo ships the game and optional tooling only: it carries no API keys, no captured handshakes and no third-party tools, and whoever clones, installs or runs those tools or any BadUSB payload does so at their own risk and owns full responsibility for complying with the law in their jurisdiction. Nothing here is legal advice.

The detailed notice, with the case-law sources behind each clause, is in [docs/LEGAL.md](docs/LEGAL.md) and the short version is [NOTICE.md](NOTICE.md); the licence is [LICENSE](LICENSE), the case-law notes are [docs/CASELAW.md](docs/CASELAW.md), and the Krawl honeypot guide is [docs/KRAWL.md](docs/KRAWL.md). **Tools are user-installed:** the capture engines, Flipper Zero app and BadUSB payloads are installed by you after cloning (`./loki-setup tools`); use them only on networks and devices you own or have written permission to test — the author is not responsible for anything that happens after install.

## Screenshots

Real 480x320 frames of the screen, composited by `LokiUI` from the real plugins (`scripts/capture_screenshots.py` regenerates them; `--check` verifies them pixel for pixel).

![Loki's four pages: scene, brain, tools, krawl](docs/screenshots/overview.png)

| | |
|---|---|
| ![scene](docs/screenshots/pages/scene.png) **scene** — theme + dragon + companion + FEED/PLAY + control pills | ![brain](docs/screenshots/pages/brain.png) **brain** — reward breakdown, observation, probs, pet |
| ![tools](docs/screenshots/pages/tools.png) **tools** — one tile per plugin + engine/plugin roster | ![krawl](docs/screenshots/pages/krawl.png) **krawl** — attacker world map + entries |

Six themes, one companion each — Lair (Ember), Mick and Rorty (Mick), Quest Land (Fenn), Cyber (Volt), Space (Cosmo), Forest (Hoot):

![Themes and companions](docs/screenshots/themes/overview.png)

More in [`docs/screenshots/`](docs/screenshots/) ([gallery](docs/screenshots/README.md)): each companion's crack quip ([`companions/overview.png`](docs/screenshots/companions/overview.png)), the cracked-AP card, the FEED / PLAY reactions and the dragon life stages (egg, hatchling, juvenile, adult).

## Hardware

| Item | Value |
|------|-------|
| Board | Raspberry Pi (Waveshare RS485 CAN HAT pass-through) |
| Display | 3.5" RPi Display TFT LCD (ILI9486 / XPT2046 touch) |
| Resolution | 480x320 (RGB565 on `/dev/fb1`) |
| Display type in `config.toml` | `ili9486` |

Display lives under `[ui.display]`, animation size under `[dragon.animation]`:

```toml
[ui.display]
enabled = true
rotation = 90
type = "ili9486"
backend = "spi"
width = 480
height = 320

[dragon.animation]
width = 480
height = 320
fps = 10
```

## Install on the Raspberry Pi

Needs Raspberry Pi OS (Bookworm or newer) and Python 3.11+ (`tomllib` is stdlib).

### 1. Enable SPI, I2C, UART

```bash
sudo raspi-config
```

Under **Interface Options**:
- **SPI** — 3.5" ILI9486 TFT and MCP2515 CAN controller.
- **I2C** — EEPROM or I2C sensors.
- **Serial Port** — hardware serial on, login shell off (Flipper Zero or RS-485 HAT on `/dev/serial0`).

Then `sudo reboot`.

### 2. Clone and install

```bash
sudo apt update
sudo apt install -y git python3-venv python3-pil
sudo git clone https://github.com/Fomorianshifter/Loki.git /opt/loki
sudo chown -R "$USER:$USER" /opt/loki
cd /opt/loki
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

`requirements.txt` installs Pillow for the framebuffer renderer and dragon animation. Without Pillow, the web UI and non-display plugins still start, and display rendering falls back to a no-op.

### 2b. One-command setup: `./loki-setup`

After the clone above, one command installs every optional tool — the `.venv` +
requirements, a validated `config.toml`, every capture engine (apt / git / pip +
guarded Metasploit), the BadUSB HID gadget + payload folder, the systemd unit
(rewritten to your checkout path) and a `loki-setup` link on PATH — then verifies
the result:

```bash
cd /opt/loki && ./loki-setup        # or: bash loki-setup
```

**Game first:** `./loki-setup --game-only` installs just what the game screen
needs (`dirs`, `venv`, `config`, `service`, `verify` — no base-apt, engine,
BadUSB or Krawl downloads; the unit skips boot-time engine provisioning). Add
the capture engines later with `./loki-setup tools` (`engines` + `verify`), and
the optional Krawl honeypot deploy with `./loki-setup krawl`. Run
`./loki-setup --list` to see the nine steps, the `tools` command and the
`--game-only` mode.

It is idempotent (re-run it after an update) and safe to preview with `--dry-run`.
Useful flags: `--list`, `--dry-run`, `--with-krawl` (optional Krawl honeypot),
`--no-msf` (skip the ~390 MiB Rapid7 download), `--skip badusb,base`,
`./loki-setup config` (re-validate / repair config.toml), `--config-source FILE`.
The `config` step validates the TOML before and after an atomic write, keeps the
old file as `config.toml.bak-<timestamp>`, and restores a truncated config from
`git HEAD:config.toml` (kept as `config.toml.broken-<timestamp>`) — a truncated
config can never be written, so it cannot boot to a white screen. Full
step-by-step guide, flags, engine roster and troubleshooting:
[`docs/SETUP.md`](docs/SETUP.md).

**White TFT after install?** Run `sudo bash scripts/loki-recover.sh`, then
`LOKI_SAFE_MODE=1 sudo systemctl restart loki`. Running `sudo python3 main.py`
by hand now re-execs into `.venv/bin/python3` when Pillow is missing, keeps
the sudo user's state dir, and paints a Pillow-free fallback frame instead of
staying white (stop `loki.service` first if it is running; see
[docs/recovery.md](docs/recovery.md#running-mainpy-by-hand-including-with-sudo)).

### 3. State and log directories

```bash
sudo mkdir -p /var/lib/loki /var/log/loki /etc/loki/conf.d
sudo chown -R "$USER:$USER" /var/lib/loki /var/log/loki /etc/loki
```

### 4. Capture engines (optional)

```bash
bash tools/install_capture_engines.sh   # installs all 16 engines (apt + git + pip + metasploit + H4X-Tools fallback)
```

It installs every engine in the roster: apt packages, a `wifite2` clone (kimocoder/wifite2) + an `airgeddon` clone, `qrcode dpkt requests pyserial` via pip, Mimikatz (`mimikatz` from apt where offered, else the pure-Python `pypykatz` via pip), and Metasploit (`msfconsole`) from `metasploit-framework` or, where apt has no such package, Rapid7's omnibus installer (`msfupdate.erb`). Until `msfconsole` exists the metasploit slot runs a Python scan stand-in (`plugins/capture_engines.py`).

Marauder is ESP32 firmware on the Flipper devboard (`/dev/ttyUSB0`, or the first serial port — `COM3`, `COM5` — on Windows), not an apt package: the installer downloads the ESP32Marauder repo (its `Release Bins/` folder holds the flasher `.bin`) and installs the host-side `marauder` CLI (`tools/marauder_cli.py`) that sends `--command scanall` over the serial console; the supervisor launches it with the detected port (`--port` from `[plugins.capture_engines.engines.marauder] port` when it exists, else the first serial device). Flash the board with esptool + the `.bin` to turn it into a real Marauder. Set the monitor-capable interface in `[plugins.capture_engines] iface` (default `wlan1`) and any API keys/email under `[plugins.capture_engines.engines.*]`. Engines whose binary is missing show as `missing` in the panel, the bottom status bar, and `/api/status["capture_engines"]`; the rest keep running.

### 5. Run it

Test by hand first:

```bash
/opt/loki/.venv/bin/python3 /opt/loki/main.py
```

Then install the systemd service:

```bash
sudo cp /opt/loki/loki.service /etc/systemd/system/loki.service
sudo systemctl daemon-reload
sudo systemctl enable --now loki.service
sudo systemctl status loki.service
curl -s http://127.0.0.1:8082/api/status
```

Preview Loki on Windows/Mac/Linux without hardware (a Tk window opens when the framebuffer is missing):

```bash
git clone https://github.com/Fomorianshifter/Loki.git
cd Loki
python -m pip install -r requirements.txt
python main.py
```

## First boot on the Pi

`loki.service` runs two `ExecStartPre` steps before `main.py`:
`tools/provision_engines.sh --quiet` installs every capture engine, then
`tools/preflight.py --quiet` verifies them and writes
`~/.local/share/loki/preflight.json`. Both are idempotent, take the fast path
on later boots, and exit 0 even when a tool is absent — a missing tool is
recorded in the report together with the fallback that still runs. The unit is
ordered `After=network.target` only (`Wants=network-online.target`):
`After=network-online.target` held Loki back ~4 minutes on this Wi-Fi-only Pi
while `systemd-networkd-wait-online` waited for the unused ethernet port.

```bash
# Same steps the service runs, by hand
sudo bash tools/provision_engines.sh          # apt + git + pip + preflight
sudo bash tools/provision_engines.sh --force  # redo apt / git / pip anyway
sudo bash tools/provision_engines.sh --no-apt # skip the apt step
sudo bash tools/provision_engines.sh --no-msf # skip the Rapid7 Metasploit installer
python3 tools/preflight.py                    # one line per engine + report
python3 tools/preflight.py --json             # full JSON report on stdout
python3 tools/preflight.py --quiet            # summary line only (systemd)
python3 tools/preflight.py --strict           # exit 1 if anything is missing
bash tools/provision_engines.sh --list-engines # engine ids from tools/engine_ids.txt
python3 tools/selfcheck.py                    # read-only: engines + UI knobs + simulated reward tick
python3 tools/selfcheck.py --json             # same report as JSON on stdout
python3 tools/selfcheck.py -q                 # one summary line
python3 tools/selfcheck.py --action idle      # action for the simulated reward tick
python3 tools/selfcheck.py --config /path/to/config.toml
```

`tools/selfcheck.py` is the read-only check to run on the Pi before trusting the reward on screen: for every engine it reports whether the binary is on PATH, whether a daemon is in the process table, and whether a Python stand-in is serving the slot; it reads back the resolved `bettercap.pcap` path and proves its directory is writable with a transient `.selfcheck-*` probe; it echoes the UI knobs (`scene`, `rotate_seconds`, `start_page`, `pages`, `reward_clip`, `learning`) and runs a simulated reward tick through the real `A2CBrainPlugin` (live `summary.running`, cracks already in the potfiles, one engine coming up when one is down, one new crack), broken into per-term contributions so a 0 reward traces to the input that was zero. It needs no sudo, touches no network, starts/stops nothing and writes nothing inside the repo. Exit 0 = no hard problem (engines without a native binary are warnings, they have stand-ins), 1 = broken `config.toml`, `rotate_seconds != 0` (the screen would auto-cycle), a missing/unwritable handshakes directory, or plugins that cannot be imported, 2 = usage error.

What provisioning installs: `bettercap hcxtools kismet wifite hashcat metasploit-framework gpsd gpsd-clients aircrack-ng reaver pixiewps iw python3-pip git curl ca-certificates gnupg`
via apt (the last three feed the Rapid7 Metasploit installer) (`DEBIAN_FRONTEND=noninteractive`, already-installed packages skipped).
Debian 13 (trixie) no longer packages `kismet`; when `apt-cache policy kismet`
has no candidate, the script adds Kismet's own apt repo for the running release
codename (`https://www.kismetwireless.net/repos/apt/release/<codename>`, key in
`/usr/share/keyrings/kismet-archive-keyring.gpg`, list in
`/etc/apt/sources.list.d/kismet.list`) and retries. wifite2 (kimocoder/wifite2)
and airgeddon are cloned to `/opt/wifite2` and `/opt/airgeddon`; a `wifite2`
launcher wrapper and an `airgeddon` link go into `/usr/local/bin`. Mimikatz
uses `mimikatz` from apt when the distro offers it (Kali); elsewhere a git
clone of gentilkiwi/mimikatz in the checkout (`/opt/loki/mimikatz`) is used
when it carries `x64/mimikatz.exe` and `wine64`/`wine` is on PATH (a
`mimikatz` wrapper runs `wine <exe> "$@"`), else `pypykatz` (the pure-Python
mimikatz: LSASS minidumps + registry hives) is pip-installed and linked as
`pypykatz`. `qrcode dpkt requests` go in via
`pip install --user --break-system-packages` (plus into `/opt/loki/.venv` when
it exists, since a venv does not see `--user` packages). Metasploit (`msfconsole`): `metasploit-framework` via apt where the distro packages it (Kali), else
Rapid7's omnibus installer (`msfupdate.erb`), which both
`tools/provision_engines.sh` and `tools/install_capture_engines.sh` run as a
guarded fallback; until `msfconsole` exists the slot runs a Python scan
stand-in. Marauder is ESP32
firmware on the Flipper devboard, so it is never apt-installed; preflight
checks its serial port instead.

`preflight.py` records every engine in the report (`ok`, `missing`,
`unconfigured`, `firmware`, `disabled`) and checks the radios:

| Check | What it proves | Status values |
|-------|----------------|---------------|
| `interface` | `[plugins.capture_engines] iface` is in monitor mode (`iw dev <iface> info`); `present` lists the interfaces that do exist | `ok`, `not-monitor`, `present`, `absent`, `unknown` |
| `gpsd` | gpsd accepts connections on `127.0.0.1:2947` (`gpsd_host` / `gpsd_port` or `LOKI_GPSD_HOST` / `LOKI_GPSD_PORT`) | `ok`, `unreachable` |
| `esp32` | `/dev/ttyUSB0` (or `[plugins.capture_engines.engines.marauder] port`) or another `/dev/ttyUSB*` / `/dev/ttyACM*` device exists | `ok`, `absent` |

Every non-`ok` engine carries its `fallback` in the report — e.g. `mimikatz`
missing still leaves the loot queue reported by the Python stand-in and the
`mimikatz.potfile` intact, `marauder` waiting is fine while the Wi-Fi engines
run. A stamp in `~/.local/share/loki/provision.stamp` records the
missing-tool set, so apt/git/pip only run again when the tool set changes,
`--force` is passed, or — for a tool that could not be installed — after 60
minutes. Put the capture interface in monitor mode with `start.sh` or:

```bash
sudo ip link set wlan1 down
sudo iw dev wlan1 set type monitor
sudo ip link set wlan1 up
```

### Verified on the Pi (Raspberry Pi 4, Debian 13 trixie, 2026-12-30)

- First `sudo bash tools/provision_engines.sh` run: 255 s. apt installed
  bettercap, wifite, hashcat, gpsd/gpspipe, aircrack-ng/airmon-ng, reaver and
  pixiewps (hcxtools was already there); wifite2 and airgeddon cloned to
  `/opt` and linked in `/usr/local/bin`; `qrcode`, `dpkt`, `requests`
  pip-installed; preflight reported 9 ready. That run finished before
  metasploit and mimikatz joined the roster — with the current 16-engine list
  a fresh provision installs `msfconsole` too. The next run hit the
  fast path (0 s, "already provisioned") and only re-ran preflight; `--force`
  re-ran apt, git pull and pip in 99 s.
- Debian 13 has no `kismet` package: with the repo fallback the `--force` run
  printed `added the Kismet apt repo for trixie`, installed Kismet 2026.10.R1
  from `kismetwireless.net`, and the report went to 10 ready — the
  rest are the two cloud helpers (`wpa_sec`, `onlinehashcrack` without an API
  key / email), `marauder` (no ESP32 on `/dev/ttyUSB0`) and `metasploit`
  (not installed in that run; a fresh provision adds `msfconsole`).
- `systemctl restart loki.service`: 0.8 s, both `ExecStartPre` lines
  `status=0`, report rewritten at `/root/.local/share/loki/preflight.json`
  (the service runs as root; by hand as `loki` it lands in
  `/home/loki/.local/share/loki/`).
- Real reboot: `ExecStartPre` ran at boot (provision 1 s, preflight <1 s, both
  `status=0`), Loki was active ~2 s after boot and the web UI answered.
- `python3 -m unittest tests.test_preflight` on the Pi: 26 tests pass.

## CLI commands

Every command below runs from the repo root. `python3` = your Python 3.11+; on the Pi use `/opt/loki/.venv/bin/python3`.

### Run and operate

| Task | Command |
|------|---------|
| Run Loki | `python3 main.py` |
| Run with a custom config | `LOKI_CONFIG_PATH=/etc/loki/config.toml python3 main.py` |
| Start / stop / restart service | `sudo systemctl start|stop|restart loki.service` |
| Follow service logs | `sudo journalctl -u loki.service -f` |
| Dashboard status JSON | `curl -s http://127.0.0.1:8082/api/status` |
| Pi diagnostics | `bash diagnose.sh` (writes `/var/log/loki_diagnostics.log`) |
| Apply local `config.toml` edits | restart `loki.service` (or `python3 main.py`) |

### Update Loki

| Task | Command |
|------|---------|
| Pull + restart on the Pi (from the Pi) | `ssh loki@loki "cd /opt/loki && ./update.sh"` |
| Pull + restart on the Pi (from Windows) | `powershell -ExecutionPolicy Bypass -File .\tools\update_pi.ps1` |
| Pull by hand, then restart the service | `cd /opt/loki && git pull --ff-only && sudo systemctl restart loki.service` |
| `update.sh` with another checkout/unit | `LOKI_DIR=/path LOKI_SERVICE=other.service ./update.sh` |

`update.sh` runs `git pull --ff-only`, reinstalls dependencies if `requirements.txt` changed, reinstalls `loki.service` if the unit changed, then restarts the service. Every service start re-runs the unit's two `ExecStartPre` steps — `tools/provision_engines.sh --quiet` and `tools/preflight.py --quiet` — so an update that adds an engine (metasploit, airodump) is installed and verified on the restart that follows the pull. A bare `git pull` in `/opt/loki` does not reload the running Python process until `sudo systemctl restart loki.service` (or `./update.sh`) runs.

### Dragon tools

| Task | Command |
|------|---------|
| Show status + write `loki_preview.png` | `python3 -m dragon.demo --status` |
| Apply one or more interactions | `python3 -m dragon.demo --care feed play talk rest` |
| Export PNG and animated GIF | `python3 -m dragon.demo --care talk --png loki.png --gif loki.gif` |
| Read only a specific config | `python3 -m dragon.demo --status --config /opt/loki/config.toml` |
| Preview without touching state | `python3 -m dragon.demo --status --no-persist` |
| Any option list | `python3 -m dragon.demo --help` |
| List themes | `python3 -m themes --list` |
| Switch theme (saved for next start) | `python3 -m themes --set mick_and_rorty` |
| Show saved theme | `python3 -m themes --show` |

### Tests and code generation

| Task | Command |
|------|---------|
| Full unit test suite | `python3 -m unittest discover -s tests` |
| One test file | `python3 -m unittest tests.test_capture_engines` |
| Regenerate C headers from `config.toml` | `python3 tools/gen_config.py` |
| Install capture engines | `bash tools/install_capture_engines.sh` |
| Engine preflight (same as `ExecStartPre`) | `python3 tools/preflight.py` / `python3 tools/preflight.py --strict` |
| List engines / check the manifest | `python3 tools/engine_ids.py` / `python3 tools/engine_ids.py --check` |
| Self-check before trusting the reward (read-only) | `python3 tools/selfcheck.py` (`--json`, `-q`, `--config PATH`, `--action NAME`) |
| Check the Flipper Zero stack (contracts) | `python3 tools/check_flipper.py` (`--json`, `-q`, `--only AREA`, `--list-checks`, `--root PATH`) |

### Build the C firmware

| Task | Command |
|------|---------|
| Debug build (`build/debug/loki_app`) | `make` or `make DEBUG=1` |
| Release build (`build/release/loki_app`) | `make DEBUG=0` |
| Clean build output | `make clean` |
| Windows build (PowerShell) | `.\build.ps1 -Mode debug` / `.\build.ps1 -Mode release` |
| Windows build + deploy | `.\build.ps1 -Mode release -Install -HostName raspberrypi.local -User pi` |
| Windows CMD build | `build.bat release raspberrypi.local pi --install` |

See [`BUILD.md`](BUILD.md) and [`BUILD_WINDOWS.md`](BUILD_WINDOWS.md).

## Runtime

`main.py` is the entry point:

1. Loads `config.toml` (or the file named by `LOKI_CONFIG_PATH`).
2. Starts the web UI when `[ui.web].enabled` is true.
3. Discovers plugin modules in `plugins/` and in `custom_plugins` from `[main]`.
4. Instantiates each module that defines a `Plugin` class unless `[plugins.<name>] enabled = false`.
5. Opens the display, falling back to a preview window or a no-op terminal display when the framebuffer is missing or not permitted.
6. Calls `on_start`, then loops: collects each plugin's `state` into the shared state used by `/api/status`, calls `on_tick`, renders one composited frame through `loki_ui.LokiUI`.
7. On shutdown calls `on_stop`, closes the UI/display, and stops the web UI.

## Dragon egg, leveling, care, animation

The dragon lives in `dragon/` and is driven by the `loki_animation` plugin (`plugins/loki_animation.py`).

- **Stages:** egg (level 0) → hatchling (1) → juvenile (2) → adult (3). Default XP thresholds: 5, 25, 75.
- **Care:** `care`, `talk`, `play`, `feed`, `rest`. Each awards XP and mood; `feed` lowers hunger, `play` spends energy, `rest` restores it.
- **Mood:** `happy`, `content`, `sleepy`, `grumpy`, from the mood score. Hunger, energy and mood decay while ignored.
- **Persistence:** `state_path` under `[dragon]` (default `/var/lib/loki/dragon_state.json`).
- **Animation:** `dragon/animation.py` draws asset-free Pillow frames for the current stage and mood; the plugin renders them at the configured FPS.
- **Sprite art (v2):** `plugins/dragon_art.py` draws the asset-free Pillow sprite (palette colours only, `dragon/palette.py`, ≤ 20 per frame). Stages look different, not just bigger: the hatchling wears its broken eggshell cap with nub horns and stubby wings, the juvenile has real horns, a crest fin and three-finger wings, the adult has curved ribbed horns, a double crest, a chest gem and a flame tail barb. The egg cracks and wobbles with XP toward the 5 XP hatch.
- **Motion:** layered breathing (belly and head out of phase), wing tips trailing the wrists, joint-lagged tail sway, drifting pupils, periodic blinks, the wander walk and the sleepy droop — pure functions of the frame counter (same frame → same pixels). `docs/dragon_motion_strip.png` is the committed frame strip (`dragon.animation.motion_strip`).
- **Reactions:** `eat` (berry to the mouth, chomps, crumbs, hearts), `play` (pounce after a bouncing ball), `roar` (spread wings, sound rings, embers), `tickle` (happy-eye sparkles), `tantrum` (stamps and steam), `blink`; aliases `feed` → `eat`, `rawr` → `roar`, `pounce` → `play`, `wink` → `blink`. Start one with `DragonAnimator.start_reaction(kind, seconds=None)` or `plugin.start_reaction(...)`; default durations: eat 1.7 s, play 1.5 s, roar 2.2 s, tickle 1.6 s, tantrum 4 s, blink 0.32 s.
- **Reaction cues (`plugins/loki_animation.py` `on_tick`):** `shared_state["pet"]["anim"]` + `pet["anim_until"]` from FEED/PLAY → `eat`/`play`; a new crack in `capture_engines` → `roar`; a stage-up → `play` for the hatch, `roar` for later stages; an explicit `shared_state["dragon_reaction"]` (`"rawr"` or `{"kind", "seconds", "ts"}`) → that reaction. Each cue fires once. `plugin.state` also carries `anim` (`name`, `reaction`, `frame`, `facing`, `walking`, `sprite: "v2"`, `reactions`, `bbox`, `body_bbox`) plus top-level `bbox` / `body_bbox` (pixel sprite box `[x0, y0, x1, y1]`; reaction effects grow `bbox`), `current_reaction`, `frame`, `facing` and `walking` — the scene companion overlay reads `bbox` / `anim` (`loki_ui.scene_dragon_rect` / `scene_dragon_anim`) to keep its nameplate, bubble, actor dots and control pills off the dragon.

Other code can call `plugin.interact("talk")` (or `care`, `play`, `feed`, `rest`) on the `loki_animation` plugin instance. See [`DRAGON_SETUP.md`](DRAGON_SETUP.md) for the config reference.

```bash
python3 -m dragon.demo --status
python3 -m dragon.demo --care talk --gif loki.gif
```

## Plugins

Built-in plugins in `plugins/`:

- `loki_animation.py` — dragon growth, state, animation.
- `display-password.py` — Pwnagotchi-style cracked-network card (set `[plugins.display-password] demo = true` to preview).
- `a2c_brain.py` — A2C actor-critic brain: picks scan / channel_hop / focus_ap / idle / cooldown from telemetry, draws a badge + policy card.
- `companion_brain.py` — A3C actor bots that try moves and learn from the A2C brain's reward: `actors` little bots (default 3) share one softmax policy over 8 moves (crack, sweep, wake, krawl, strike, feed, play, watch) and a linear critic; the top-weight bot speaks through the theme companion and really acts on its move (feed/play → `pet_action`, sweep/wake/strike/crack → `control_action`). Publishes `shared_state["companion_brain"]` and `/api/status["companion_brain"]` (see `docs/companions.md` and Companion A3C brain below).
- `capture_engines.py` — supervises and auto-starts the 16 capture engines.
- `themes.py` — paints the scene behind the dragon (see Themes below).
- `companions.py` — theme companions: every theme's character is a pet with a name, a role and a status voice (`lair` Ember · Hoard Keeper, `mick_and_rorty` Mick · Lab Chief, `quest_land` Fenn · Quest Scout, `cyber` Volt · Grid Engineer, `space` Cosmo · Sky Scout, `forest` Hoot · Night Watch). It follows the active theme (or `[plugins.companions] theme`), narrates cracks, handshakes, engines, Krawl hits, FEED / PLAY and control events, shows on the scene nameplate and the `COMPANIONS` tools tile, and publishes `shared_state["companion"]` / `shared_state["companions"]`; its `useful` count pays the A2C brain `reward_companion` (+0.3 per increment). Full guide: `docs/companions.md`.
- `krawl_honeypot.py` — polls a Krawl web honeypot's metrics, alerts the dragon on new triggers and feeds the Krawl attacker map.
- `pet_actions.py` — owns FEED / PLAY for every front door: the scene-page touch buttons (`LokiUI.press_scene_button`), the dashboard Feed/Play buttons and any `POST /api/interact` with `kind` `feed`/`play`, and `POST /api/pet/feed` / `POST /api/pet/play`. All of them call the published `shared_state["pet_action"]("feed"|"play")`, which applies the action synchronously and returns `{ok, action, ts, source, xp_gained, message, fed, plays, pet}`; the HTTP endpoints reply with that same object (falling back to queueing `{"action", "ts"}` into `shared_state["pet_actions"]` only when no plugin hook is published, e.g. plugin disabled). The plugin drains `shared_state["pet_actions"]` (`{"action": "feed"|"play", "ts", "source"}` entries) on every tick, relays each action once through the dragon's `interact_handler` / `loki_animation` plugin when running (its own state persists), else a local model with the same numbers: FEED = hunger −25, mood +4, XP +1; PLAY = energy −10, mood +6, XP +2. It publishes `shared_state["pet"]`: monotonic `fed` / `plays` / `actions` counters, `mood` (`happy` / `content` / `sleepy` / `grumpy`), `mood_score` 0–100 (mirrors the dragon's numeric `mood_score` from `loki_animation.state` while attached — including time decay — instead of adding its own delta), `xp`, `xp_next`, `level` 0–3, `stage` (`egg` / `hatchling` / `juvenile` / `adult`), `title`, `hunger` 0–100 (0 = full), `energy` 0–100, `last_action`, `last_message`, `last_ts`, `updated`, `driver` (`dragon` / `local`), `queue`, `dropped`, `ignored` and `journal` (last 8 `{action, ts, source, xp_gained}`). Enabled by default; the shipped `[plugins.pet_actions]` table in `config.toml` carries `enabled = true`, `persist = true`, `state_path = "~/.local/share/loki/pet_state.json"`, `max_queue = 64`, `journal_size = 8` (every key optional). Companion hand-off: after each applied action it calls `shared_state["companion_action"](action, result)` when that is callable (a hook that raises, returns `False`, or answers `{"ok": False}` falls back), otherwise it appends `{"action", "ts", "source"}` to the bounded `shared_state["companion_actions"]` list (newest `max_queue` entries kept, republished every frame) — never both — and copies `shared_state["companion"]["name"]` into `shared_state["pet"]["companion"]` when present. Animation hint: an applied action also puts `shared_state["pet"]["anim"]` = `"eat"` (feed) or `"play"` (play) into the snapshots for one tick (cleared after the tick publishes, not persisted) and `shared_state["pet"]["anim_until"]` = the action `ts` + 1.6 s (feed) / +1.2 s (play) as a longer epoch deadline the dragon may read for its reaction.
- `badusb.py` — BadUSB Ducky Script runner behind a safety switch, with its own `/badusb` page (see BadUSB below).
- `flipper.py` — Flipper Zero bridge: talks to the Loki Companion FAP over USB CDC serial, BLE UART or the built-in mock; publishes `shared_state["flipper"]`, `["flipper_events"]`, `["flipper_queue"]` and `["flipper_action"]`; drives the FLIPPER tools tile + overlay and `/api/flipper` (see Flipper Zero below and `docs/FLIPPER.md`).
- `h4x_tools.py` — H4X-Tools (OSINT kit) companion: finds a [vil/H4X-Tools](https://github.com/vil/H4X-Tools) clone, publishes `shared_state["h4x_tools"]` and the `shared_state["h4x_tools_action"](name, payload)` runner (`tools`, `ip`, `whois`, `port`, `wifi`, `wifi_vault`, `local_users`, `fake_info`), and drives the **H4X-TOOLS** tile (guide: [docs/H4X_TOOLS.md](docs/H4X_TOOLS.md)).
- `memtemp.py` — CPU temperature/load + RAM readout (`/sys/class/thermal`, `/proc/meminfo`); publishes `shared_state["memtemp"]` (`cpu_temp`, `cpu_temp_f`, `scale`, `cpu_load`, `ram_pct`, `ram`, `line`, `chip`, `ip`, `ips`, `hostname`), fills `shared_state["system"]["ip"|"ips"|"hostname"]` and draws the dock chips `CPU 47.2C 12% · RAM 41%` and `IP 10.0.0.42`. Enabled by default; optional `[plugins.memtemp]`: `enabled = true`, `scale = "celsius"` (or `fahrenheit`), `chip = true`, `ip = true`, `update_interval = 1.0`, `ip_interval = 15.0` (the legacy `[main.plugins.memtemp]` table only contributes `scale`/`orientation` and is not a kill switch — `[plugins.memtemp] enabled = false` is).

A module loads when it defines a `Plugin` class. File names may contain hyphens (`display-password.py`). Extra plugins go in `custom_plugins` (`[main]`); a custom plugin can set `PLUGIN_NAME`. Toggle any plugin with `[plugins.<name>] enabled = true|false`.

## Flipper Zero

Loki's Flipper Zero stack is a companion app on the Flipper plus a bridge plugin in Loki:

| Piece | Path |
|---|---|
| Loki Companion FAP (C, ufbt) + line protocol | `flipper/loki_companion/` (`PROTOCOL.md`, `application.fam`) |
| Asset inventory (restored Flipper UART driver, config, FAP, tools) | `docs/flipper-inventory.md` |
| Full connect/build/use guide | [`docs/FLIPPER.md`](docs/FLIPPER.md) |
| Bridge plugin / mock / contract check | `plugins/flipper.py`, `tools/flipper_mock.py`, `tools/check_flipper.py` |
| Build helper | `tools/build_fap.sh` |

Quick start:

1. Build the FAP once and copy it to the Flipper's SD card (`apps/Tools/loki_companion.fap` — any folder under `apps/` works, e.g. `apps/Loki/loki_companion.fap`), then restart the Flipper:

   ```bash
   python3 -m pip install --user ufbt && ufbt update --channel=release
   bash tools/build_fap.sh
   ```

   Copy `flipper/loki_companion/dist/loki_companion.fap` to `apps/Tools/` on the SD card with qFlipper (File manager → `SD Card/apps/Tools/`) or by hand, restart the Flipper, and open **Apps → Tools → Loki Companion**. `cd flipper/loki_companion && ufbt launch` also builds, uploads and starts it.
2. Connect the Flipper to the Pi with a USB-C **data** cable (it enumerates as `/dev/ttyACM0`, 115200 8N1), and give your user serial access: `sudo usermod -aG dialout "$USER"` then log out/in.
3. `[plugins.flipper]` is on by default (`enabled = true`, `port = "auto"`, `baud = 115200`, `transport = "auto"`; optional `ble_address` + `bleak` for BLE, `mock = true` for a hardware-free mock Flipper). Restart Loki: `sudo systemctl restart loki.service`.
4. On the Loki **tools** page tap the **FLIPPER** tile (RUN when connected, FB for mock/standby, OPT when disabled) to open the controls overlay: **SCAN, SUBGHZ, NFC, IR, RFID, FEED, PLAY, SYNC** (+ **X** to close). The dashboard **Tools** pane has the same Flipper card; `ui.state["flipper"]` carries the overlay state and button rects.
5. Web: `GET /api/flipper` returns the snapshot, events and queue; `POST /api/flipper/action` with `{"action": "scan"}` (or `action=scan`) runs one of `scan, subghz, nfc, ir, rfid, feed, play, sync, status, ping` — or queues it (202) while the bridge is offline.

Every new Flipper event pays the A2C brain: `reward_flipper_event` (+2.0 per new event id, paid once ever in the persisted `seen_flipper` set), `reward_flipper_new_type` (+0.5 per new event type) and `reward_curiosity` (+0.02 × the decaying curiosity level per new event kind); `idle` is masked while a Flipper event / AP / client is pending and `cooldown` while engines are degraded. Events also feed the companion brain's experience replay (`plugins/experience_replay.py`: prioritized sampling of cracks/flipper rows, best-brain checkpoint + auto-restore). See [How Flipper events train the brain](docs/FLIPPER.md#7-how-flipper-events-train-the-brain). Mock mode needs no hardware: `python3 tools/flipper_mock.py --demo` (see `tools/flipper_mock.py --help`). Verify the whole stack with `python3 tools/check_flipper.py`.

## Screen compositor

`loki_ui.LokiUI` owns the single display. The screen is a small page layer on top of a scene switch, so the display shows exactly what `config.toml` names and never swaps on its own unless `rotate_seconds > 0`.

### Scene (`[plugins.display] scene`)

| Value | What the scene page draws |
|-------|---------------------------|
| `"theme"` (code default) | Theme backdrop only — the dragon is hidden. Shipped `config.toml` uses `"both"`, not this. |
| `"dragon"` | Dragon frame over black, no theme backdrop. |
| `"both"` | Theme backdrop + transparent dragon frame on top. |
| `"rotate"` | Cycles `theme` → `dragon` → `both` every `rotate_seconds` (stays on `theme` when `rotate_seconds = 0`). |

The dragon only appears when `[plugins.loki_animation] enabled = true` (its renderer is registered) and the scene includes it. The cracked-AP card (`display-password`, priority ≥ 60) is a temporary interrupt on the `scene` page only (the `brain`/`tools`/`krawl` pages stay visible; the `PASSWORD` tile and `PW` chip show the crack there); one-shot dragon alerts (Krawl `scared`/`alert`) still show on any page. A transparent RGBA renderer without a special name still composites over the backdrop.

Switch the scene without a restart from the dashboard **Scene** picker: it posts `name` (one of `theme`, `dragon`, `both`, `rotate`; form or JSON `{"name": ...}`) to `/api/scene`, which calls `LokiUI.set_scene()` and answers `{"active": "<scene>"}` (400 for an unknown name). The live choice lasts until restart — `[plugins.display] scene` in `config.toml` is the value the compositor boots with. The shipped `config.toml` boots with `scene = "both"`, `start_page = "scene"` and `rotate_seconds = 0`, so the dragon-over-theme scene is the boot page and the screen never ticks to another scene or page on its own.

### Pages (`[plugins.display] pages`, `start_page`, `touch_swipe`)

| Page | Contents |
|------|----------|
| `scene` | The scene chosen above (theme / dragon / both) plus the **FEED** and **PLAY** touch buttons bottom-left. Tapping a button calls `shared_state["pet_action"]` with `"feed"` or `"play"` when the `pet_actions` plugin is running (the same call the dashboard Feed/Play buttons make through `POST /api/interact`), otherwise appends `{"action", "ts", "source": "screen"}` to `shared_state["pet_actions"]`; a ~2.5 s toast confirms. Button hit rects are `LokiUI.state["buttons"]` = `{"feed": [x0, y0, x1, y1], "play": [...]}`. The scene also draws the live control plane from `shared_state["loki_controls"]`: the status line (`doing · R/T engines · +reward · N cracks`, in the companion status bubble) and up to 4 pills (SCAN, MSF, FIX, CRK) with their hit rects in `LokiUI.state["control_buttons"]` and parsed rows in `LokiUI.state["controls"]`. A pill tap calls `shared_state["control_action"](id, source="screen")` (or appends `{"id", "ts", "source": "screen"}` to `shared_state["control_queue"]` when the hook is absent), toasts the result for ~2.5 s and lands in `LokiUI.state["control_action"]`; controls are hit-tested before the arrow zones and page advance. See [`docs/control_plane.md`](docs/control_plane.md). The theme-companion overlay draws the **nameplate** (name · role · L2 · help N · `A3C upd N`), the **status bubble** (FEED/PLAY reaction > fresh quip while `speaking` > live control line > companion `line`), up to 4 actor-bot dots (top-weight bot haloed) and the pills, all kept clear of the dragon `bbox` and slid left of the top-right chip dock (`_dock_rect`) so the chips never paint over them; the snapshot is `LokiUI.state["companion"]` = `{id, name, role, theme, color, level, useful, acts, line, voice, speaking, status, reaction, nameplate, bubble, dots, actors, actor_count, brain, dragon_bbox, dragon_anim}` (`null` when there is no companion, controls or companion-brain data). |
| `brain` | The A2C brain's reward breakdown: `REWARD +x.xx / 10.0 clip` (plus `capped`, `value`, `reason`), one line per reward term from `reward_breakdown`, the observation counts, action probabilities and hint, plus the pet snapshot and chips summary. The legacy page name `stats` is an alias for `brain`. |
| `tools` | Plugin tile grid (PASSWORD, MEMTEMP, IP, ENGINES, A2C BRAIN, KRAWL, THEME, LOKI, then any other loaded plugin) with each tile's screen coordinates in `LokiUI.state["tiles"]`, plus a two-column roster of every engine and plugin with its state `RUN` / `FB` / `OPT` / `HW`, a non-blank reason, and a one-step fix (`> command`) when not `RUN`. |
| `krawl` | The Krawl attacker crawl map (left) with its recent-entry list (right), from `shared_state["krawl_map"]` (published by `main.py`); header `KRAWL online` (or `offline`) `· N hits · M creds · K on map`. The dragon scene no longer draws the map strip while a `krawl` page exists. |

Touchscreen input (same device as `dragon/touch.py`, `touch_device = "auto"`): **swipe left** = next page, **swipe right** = previous page, **tap** = next page (`touch_swipe = false` turns gestures off; `start_touch()` is called by `main.py`, and touch taps carry their release pixel as `("tap", x, y)`). On the `scene` page a tap inside a FEED/PLAY button presses that action; in the bottom strip a tap within 20 px of the left edge goes back a page and within 20 px of the right edge goes forward; anywhere else the tap advances. `LokiUI.tap_at(x, y)` does that hit test. Pages auto-advance every `rotate_seconds` only when `rotate_seconds > 0`; with `0` (default) the screen never swaps on its own. The chip dock stays visible on every page, and every plugin's info lives on at least one page, so no panel is hidden permanently.

The bottom strip is the page indicator plus direction arrows: a left-pointing triangle at the left edge (x 4–12), the `n/N page` label centred, and a right-pointing triangle at the right edge (`width - 13` to `width - 5`), drawn in `(150, 180, 220)` 12 px above the content bottom (with the status bar on, that is y = height - 30 on a 320 px screen, clear of the 16 px bar) — e.g. `◀ 1/4 scene ▶`. It appears whenever there is more than one page, and `LokiUI.state["page_arrows"]` carries the two triangle vertex lists (`left`, `right`). On the shipped config the boot page is `scene`; swipe/tap steps `scene → brain → tools → krawl → scene`. Page aliases: `stats` / `a2c` → `brain`, `map` / `crawl` → `krawl`, `game` → `scene`; the old three-page default `["scene", "stats", "tools"]` upgrades to the four-page default so the krawl page is reachable.

The tools page and chips never print `missing` or `unconfigured`: states map to `RUN`, `FB` (fallback / needs a fix step), `OPT` (works locally; one command enables cloud upload) and `HW` (hardware-only ESP32), and counts read e.g. `CAP 12 run 1 opt`.

### Config keys and defaults (`[plugins.display]`)

| Key | Default | Meaning |
|-----|---------|---------|
| `scene` | `"theme"` | Scene page content: `theme`, `dragon`, `both`, or `rotate` (code default `theme`; shipped `config.toml` sets `both`). |
| `rotate_seconds` | `0` | Seconds between automatic page/scene switches; `0` disables switching. |
| `pages` | `["scene", "brain", "tools", "krawl"]` | Pages reachable by swipe/tap/rotation (order matters; legacy `stats` alias → `brain`). |
| `start_page` | `"scene"` | Page shown first (`scene`, `brain`, `tools`, `krawl`, or index `0`–`3`). |
| `touch_swipe` | `true` | Touch gestures switch pages (swipe left/right, tap advances). |
| `touch_device` | `"auto"` | Touchscreen event device; `auto` scans `/dev/input` for XPT2046/ADS7846. |
| `dock` | `true` | Top-right chip dock (one auto-stacked chip per plugin, never overlapping). |
| `status_bar` | `true` | Bottom 16 px status line. |
| `fps` | `10` | Compositor frame rate (0 = capped at 10). |
| `width` / `height` | `480` / `320` | Compositor frame size. |
| `window` | `true` | Tk preview window when no framebuffer is available. |
| `framebuffer_path` | `"auto"` | Framebuffer device (or `auto`). |
| `pixel_format` | `"RGB565"` | Panel pixel format for the framebuffer. |

On top of the page:
- **Plugin dock** (top-right, `[plugins.display] dock = true`): one chip per plugin — `A2C L scan 64% r+0.12`, `CAP 12 run 1 opt`, `KRAWL online ...`, `THEME mick_and_rorty`, and `PW SSID: pass` when a crack exists. Geometry: chips are 14 px tall, right-aligned to `width - 4` (at most `width // 2 - 4` wide, ellipsized to fit), start at y = 4 and stack downward with a 2 px gap. They are measured against the real font, so they stay clear of the dragon HUD (top-left) and each other, and list pages start their rows below the dock (`4 + visible * 16 + 2`). Plugin code calls `ui.set_chip(name, text, color)` / `ui.remove_chip(name)`.
- **Page indicator + direction arrows** (bottom strip above the status bar): `◀ 1/4 scene ▶` — triangle at x 4–12, centred `n/N page` label, triangle at `width - 13`…`width - 5`, colour `(150, 180, 220)`; the vertex lists are `LokiUI.state["page_arrows"]["left"]` / `["right"]`.
- **Scene buttons** (scene page, bottom-left): rounded **FEED** and **PLAY** buttons — 64 px wide on screens ≥ 320 px (54 px below), 22 px tall, 6 px gap, starting at x = 6 and sitting 4 px above the page strip/status bar — with their hit rects in `LokiUI.state["buttons"]`; a press runs the action and shows a toast for 2.5 s (`LokiUI.state["pet_action"]` keeps the last result).
- **Tools tile grid** (tools page, `loki_tiles.render_tiles()`): fixed order display-password (`PASSWORD`), memtemp (`MEMTEMP`), network (`IP`), capture_engines (`ENGINES`), a2c_brain (`A2C BRAIN`), krawl_honeypot (`KRAWL`), themes (`THEME`), loki_animation (`LOKI`), badusb (`BADUSB`: `ARMED 43s` / `SAFE · HID|sim` / `RUN <name> 12/40`, library size or `queue N`; tapping it opens the payload browser overlay), flipper (`FLIPPER`: link + battery + newest event; tag `RUN` when connected, `FB` for mock/standby, `OPT` when disabled; tapping it opens the Flipper controls overlay — SCAN, SUBGHZ, NFC, IR, RFID, FEED, PLAY, SYNC and X — state in `LokiUI.state["flipper"]`, last result in `ui.state["last_flipper_action"]`), h4x-tools (`H4X-TOOLS`: build / tool count / deps / last action; `RUN`/`FB`/`OPT`; `shared_state["h4x_tools"]`), then one tile per extra enabled plugin (e.g. `pet_actions` with `fed N · plays M`, `metasploit_auto`). Each tile is `{id, title, tag, color, lines, text, x, y, w, h, col, row, cols, rows, page}`; the rendered list is `LokiUI.state["tiles"]` and `tile_at(x, y)` hit-tests it. Layout: 4 px margin/gap, 2 columns up to 8 tiles, else 3 (4 when rows would drop under 26 px), inside the space above the page strip + status bar; when the top-right chip dock is up the grid starts at the top (y = 4) and is inset on the right by `LokiUI._dock_width(chips)` (`render_tiles()`/`layout_tiles()` take `right=`), falling back to starting below the whole dock strip only when the dock cannot be measured. On the stock 480x320 boot (6 chips, 11 fixed tiles + `pet_actions` = 12 tiles) that is 3 columns x 4 rows (~109x51 px each). Tile data reads `shared_state["display-password"]` (`active`, `waiting`, `ssid`, `passwd`, `line`, `cracked`), `shared_state["memtemp"]` (`cpu_temp`, `cpu_load`, `ram`, `ram_pct`), `shared_state["system"]` (`ip`, `ips`, `hostname`), `shared_state["capture_engines"]`, `shared_state["a2c_brain"]`, `shared_state["krawl_honeypot"]`, `shared_state["themes"]`, `shared_state["loki_animation"]`, `shared_state["badusb"]`, `shared_state["flipper"]` / `shared_state["flipper_events"]` and `shared_state["pet"]`.
- **Status bar** (bottom 16px): `CAP 5 run 4 fb 3 opt 1 hw | crack ...`.
- **Cracked-AP card** (`display-password`, renderer priority 60): a full-screen interrupt over the `scene` page when a crack exists (the `brain`/`tools`/`krawl` pages keep their content; the `PASSWORD` tile and `PW` chip show the crack there) — green `CRACKED ACCESS POINT` header band, `SSID`, `PASSWORD` (large yellow text), `RSSI` / `SRC`, and a Wi-Fi QR code on the right when `qrcode` is installed. It reads cracks from `shared_state["capture_engines"]["cracks"]` (plus any `*potfile*` in the shakedir), so it works without pwnagotchi; with no cracks `render()` returns `None` and the page underneath shows. The one-line text is also a dock chip (`PW SSID: pass`) instead of a free-floating text element, so it cannot overlap the captions or status bar. `[plugins.display-password] demo = true` previews the card.

`LokiUI.state` (published as `shared_state["ui"]`) carries `page`, `pages`, `page_arrows`, `buttons`, `tiles`, `badusb`, `pet_action`, `scene`, `active_scene`, `active_renderer`, `start_page`, `touch_swipe`, `rotate_seconds`, `chips`, `dock`, `display_available` and `status`; `/api/status["ui"]` exposes `rendered`, `renderers`, `chips`, `active_renderer`, `status`, `page`, `pages`, `scene`, `active_scene`, `start_page`, `touch_swipe`, `rotate_seconds`, `tiles`, `buttons` and `badusb` (overlay state while the browser is open on the tools page). `ui.scene` is the configured scene (`rotate` stays `rotate`) while `ui.active_scene` is the frame being drawn right now (the current phase of `rotate`); `ui.active_renderer` is the renderer that owns the last frame (`themes`, `loki_animation`, `themes+loki_animation`, `brain`, `tools`, `krawl`, or an interrupt such as `display-password`). `main.py` publishes the same values as `shared_state["themes"]["scene"]`, `shared_state["themes"]["scenes"]` (plus `scene_options`), which `/api/stats` reports under `themes` and `scene` so the dashboard picker and `/api/status` always agree.

When the dock is active the dragon skips its own top-right plugin box (`[plugins.loki_animation] plugin_overlay = true` pins it back on).

## Themes (environments)

`themes.py` + `plugins/themes.py` paint a full 480x320 cartoon scene behind the dragon, all drawn in code (no image files):

| Theme | Scene |
|-------|-------|
| `lair` | Dark cave with embers (default fallback) |
| `mick_and_rorty` | Garage + green portal swirl + Mick and Rorty |
| `quest_land` | Candy hills, castle, hero in bear hat + yellow dog |
| `cyber` | Neon sun, skyline, perspective grid + robot |
| `space` | Ringed planet, moon, saucer + green alien |
| `forest` | Pines, campfire + owl |

Each theme's character is also Loki's companion with a name, a role and a
status voice (the companion follows the active theme unless `[plugins.companions]`
pins one; full guide in `docs/companions.md`):

| Theme | Companion | Role | Voice |
|-------|-----------|------|-------|
| `lair` | Ember | Hoard Keeper | cave bat who counts every cracked password in the dragon's hoard |
| `mick_and_rorty` | Mick | Lab Chief | mad scientist who reads the potfile like a lab report |
| `quest_land` | Fenn | Quest Scout | hero who turns reward ticks and cracks into quest progress |
| `cyber` | Volt | Grid Engineer | neon-grid bot who keeps the capture engines powered and honest |
| `space` | Cosmo | Sky Scout | saucer alien who watches attackers and airwaves |
| `forest` | Hoot | Night Watch | owl who calls out every handshake in the dark |

Switch any of these ways:
- **Dashboard**: the **Theme** dropdown on `http://127.0.0.1:8082` switches live (POST `/api/theme`, form field `name`).
- **Settings editor**: `[plugins.themes] active = "quest_land"` on `/config` (applies on restart).
- **CLI**: `python3 -m themes --set quest_land` (saved to `state_path`, wins over config `active`).

Config (`[plugins.themes]`): `enabled`, `active`, `rotate = 0` (seconds between auto-rotations; 0 = stay), `state_path = "~/.local/share/loki/theme.txt"`. Aliases work too: `mick`, `adventure time`, `synthwave`, `woods`.

## Web UI

`web_ui.py` serves loopback at `http://127.0.0.1:8082` (`address` / `port` under `[ui.web]`).

| Path | Purpose |
|------|---------|
| `/` | Dashboard (`templates/index.html`) |
| `/api/status` | JSON status used by the dashboard |
| `/config` | CSRF-protected `config.toml` editor (secrets hidden) |
| `/badusb` | BadUSB page: payload picker with search + category filter, safety switch (arm), editor, run queue, recent runs (`templates/badusb.html`) |
| `/api/badusb` | `GET` live BadUSB state: `armed`, `arm_remaining`, `physical`, `backend` (`hid`/`simulation`), `payloads` (each with `category` + `tags`), `categories`, `queue`, `queue_active`, `history` |
| `/api/badusb/payloads` | `GET` filtered payload library: query `q` (text/tag), `category` (`none` = uncategorized), `tag`, `source` (`bundled`/`user`), `valid` (`1`/`0`), `limit` → `{count, total, categories, tags, payloads}` |
| `/api/badusb/arm`, `/disarm`, `/run`, `/stop` | `POST` JSON: `{"armed": true|false}`, `{"id": "<payload>"}`; `/run` fails with `400 not_armed` while the safety switch is SAFE |
| `/api/badusb/queue`, `/queue/remove`, `/queue/clear`, `/run-queue` | `POST` JSON: `{"id": "<payload>"}` (or `{"ids": [...]}`) appends to the run queue; `{"index": 0}` or `{"id": "..."}` removes one; `/queue/clear` empties it; `/run-queue` spends one arm on the whole queue (`400 not_armed` / `400 empty_queue` / `409 busy`) |
| `/api/badusb/payloads`, `/payloads/delete` | `POST` JSON `{"name", "description", "script", "category", "tags"}` saves a `.duck` into the payloads folder; `{"id"}` deletes a saved payload (bundled ones are read-only) |
| `/screen.png` | PNG of the latest composited Loki frame (live mirror for headless use) |
| `/api/theme` | `POST name=<theme>` switches the active theme live |
| `/api/interact` | `POST {"kind": "feed"\|"play"\|"care"\|"talk"\|"rest"}` — `feed`/`play` run through `pet_actions` (`shared_state["pet_action"]`, one dragon relay, counts `fed`/`plays`, reply carries `xp_gained`, `message`, `fed`, `plays`, `pet`); the other kinds go straight to the dragon `interact_handler` |
| `/api/pet/feed`, `/api/pet/play` | `POST` — FEED / PLAY through `pet_actions`: applied synchronously when the plugin runs and the reply is its full result (`{ok, action, ts, source, xp_gained, message, fed, plays, pet}`); with no hook the action is queued and the reply is `{ok, action, ts}` |
| `/api/controls` | `GET` — live control plane snapshot: `{ok, ready, source, updated, actions, live, queue, queue_len, history, last_result, last_event}` (`ready` is false until `loki_controls` is running) |
| `/api/live` | `GET` — the scene status line fields: `{ok, ready, source, updated, doing, live}` |
| `/api/control/<id>` | `GET` describes one control (`scan`, `msf`, `fix`, `crack`); `POST` runs it now through `shared_state["control_action"]` (`source="api"`) and returns the result, or answers `202 {ok, queued: true}` and appends to `shared_state["control_queue"]` when the plugin is not up yet; 404 unknown, 400 missing id; `POST /api/control` takes JSON `{"id": "scan"}` or form `id=scan` |
| `/api/flipper` | `GET` — Flipper Zero bridge snapshot: `{ok, flipper, events, actions, queue, queue_len, hook, connected, via}` (the `shared_state["flipper"]` snapshot, the newest events, the 8 action ids/labels, the offline queue, and `via` = `hook` or `queue`) |
| `/api/flipper/action` | `POST` JSON `{"action": "scan"}` or form `action=scan` — ids `scan`, `subghz`, `nfc`, `ir`, `rfid`, `feed`, `play`, `sync` (+ `status`, `ping`); runs `shared_state["flipper_action"]` (`{"via": "hook"}`), or queues the action in `flipper_queue` and answers `202 {"queued": true, "via": "queue"}` when the bridge plugin is not up yet; 400 for a missing action |

The dashboard shows a live mirror of Loki's screen (refreshed every ~0.7 s from `/screen.png`), the Theme dropdown, companion stats (stage, level, mood, hunger, water, XP bar), system stats (CPU temp, load, RAM), plugins, and logs. The dashboard pager mirrors the device pages in order — Scene (live mirror + FEED/PLAY), Brain, Tools, Krawl (attacker map) — and `const PAGES` in `templates/index.html` matches `loki_ui.DEFAULT_PAGES`. The mirror works headless: it is the same frame the TFT/framebuffer gets.

`/api/status` returns `stage`, `level`, `xp`, `xp_next`, `mood`, `hunger`, `water`, `cpu_temp`, `cpu_load`, `ram`, `ram_pct`, `plugins`, plus `a2c_brain`, `capture_engines`, `themes`, `krawl`, `pet` (the `shared_state["pet"]` block: `fed`, `plays`, `mood`, `mood_score`, `xp`, `stage`, `title`, `hunger`, `energy`, `driver`, `journal`…), `flipper` (the Flipper Zero bridge snapshot) and `flipper_events`, and `ui` (`rendered`, `renderers`, `chips`, `active_renderer`, `status`, `page`, `pages`, `scene`, `active_scene`, `start_page`, `touch_swipe`, `rotate_seconds`, `tiles`, `buttons`, `control_buttons`, `controls`, `control_action`, `companion`) when those plugins are enabled (`companion` is the JSON-safe scene overlay snapshot — `nameplate` / `bubble` / `dots` rects, `status`, `reaction`, `actors`, `dragon_bbox`, also served by `/api/state`; `null` until the overlay has drawn). The dashboard refreshes every 2 s.

Over USB, Loki uses the usual Pwnagotchi addresses: Loki `10.0.0.2`, computer `10.0.0.1`. Set `address = "10.0.0.2"` under `[ui.web]`, install the networkd profile, restart networking, give the computer's USB interface `10.0.0.1/24`, then open `http://10.0.0.2:8082`:

```bash
sudo install -D -m 644 network/loki-usb0.network /etc/systemd/network/10-loki-usb0.network
sudo systemctl enable --now systemd-networkd
sudo systemctl restart systemd-networkd
sudo ip address replace 10.0.0.1/24 dev <usb-interface>
sudo ip link set <usb-interface> up
```

The UI accepts loopback or that USB subnet only. If the configured USB address is not on a local interface, Loki logs a warning and serves on `127.0.0.1`. Restart Loki after saving changes in the editor. Keep the WPA-SEC key out of the repo:

```bash
export LOKI_WPA_SEC_API_KEY="your-key"
python3 main.py
```

## Configuration

`config.toml` is the single master config:

- `[main]`, `[main.auth]`, `[main.network]`, `[main.plugins]` — runtime and plugin loader settings (`custom_plugins`, `wordlist`)
- `[ui]`, `[ui.web]`, `[ui.display]` — interface, web UI, display
- `[dragon]`, `[dragon.animation]` — dragon state and animation size
- `[plugins.loki_animation]`, `[plugins.display]`, `[plugins.display-password]` — display and plugin settings
- `[plugins.capture_engines]` (+ `.engines.*`) — capture engine supervisor
- `[plugins.a2c_brain]` — A2C brain
- `[plugins.metasploit_auto]` — optional Metasploit auto-dispatch hook read by the A2C brain (`enabled`, `reward_success`, `reward_queued`; only active if a `plugins/metasploit_auto.py` module is present)
- `[plugins.pet_actions]` — FEED/PLAY queue, pet model and `shared_state["pet"]` (`enabled`, `persist`, `state_path`, `max_queue`, `journal_size`)
- `[plugins.companions]` — theme companions: `enabled`, `theme`, `persist`, `state_path`, `xp_per_level`, `line_seconds`, `announce_controls`, `seen_limit` and the XP weights `xp_crack`, `xp_handshake`, `xp_engine_up`, `xp_engine_down`, `xp_new_ap`, `xp_krawl`, `xp_control`, `xp_brain`, `xp_feed`, `xp_play` (see `docs/companions.md`)
- `[plugins.companion_brain]` — companion A3C learner: `enabled`, `lr`, `gamma`, `actors`, `epsilon`, `reward_scale` plus `temperature`, `advantage_clip`, `critic_lr`, `weight_limit`, `specialty`, `act`, `act_seconds`, `max_queue`, `persist`, `state_path`, `save_every`, `seed`, and the replay/checkpoint keys `replay_enabled`, `replay_path`, `replay_capacity`, `replay_batch_size` (alias `replay_batch`), `replay_interval`, `replay_idle_seconds`, `replay_alpha`, `replay_rare_boost`, `replay_reward_weight`, `replay_rare_reward_threshold`, `rollout_window`, `restore_drop_pct`, `checkpoint_path`, `checkpoint_prev_path` (see Companion A3C brain and Experience replay below)
- `[plugins.badusb]` — BadUSB runner: `payloads_dir`, `use_bundled`, `device` (`/dev/hidg0`), `simulate`, `arm_timeout`, `safety_gpio` / `safety_gpio_active`, `press_delay_ms`, `interkey_delay_ms`, `default_delay_ms`, `max_script_bytes`, `max_queue` (run-queue length cap, 1–64, default 16)
- `[plugins.flipper]` — Flipper Zero bridge: `enabled`, `port` (`auto` or e.g. `/dev/ttyACM0` / `COM5`), `baud` (115200), `transport` (`auto` / `usb` / `ble` / `mock`), `poll_interval` (0.25), `reconnect_seconds` (5.0), `event_limit` (64), `mock` (false), `ble_address`, `max_queue` (64) (see Flipper Zero above and `docs/FLIPPER.md`)
- `[plugins.h4x_tools]` — H4X-Tools plugin: `enabled`, `clone_dir`, `clone_dirs`, `clone_discovery`, `python`, `out_dir`, `refresh_interval` (5.0), `action_timeout` (25.0), `keep_outputs` (12), `state_dir`, `vault_dir`, `vault_events` (see `docs/H4X_TOOLS.md`)
- `[plugins.memtemp]` — CPU temp/load + RAM + IP readout for the tools tiles and dock chips
- `[build.board]`, `[build.pinout]` — build-time C settings, generated into `board_config.h`, `pinout.h`, `config.h` by `python3 tools/gen_config.py`

## A2C brain

`plugins/a2c_brain.py` is a stdlib-only A2C loop (softmax policy + linear value baseline).

1. Enable `[plugins.a2c_brain] enabled = true` and `learning = true`.
2. Start Loki with `python3 main.py`.
3. State saves atomically to `state_path` (`~/.local/share/loki/a2c_state.json`) every `save_every_steps` decisions and on shutdown; it reloads on start.
4. Inference only: `learning = false`. Deterministic argmax: `deterministic = true`.
5. Tuning keys: `decision_interval`, `gamma`, `actor_lr`, `critic_lr`, `temperature`, `entropy_beta`, `epsilon`, `seed`, `reward_clip`, `advantage_clip`, `max_update`, `weight_limit`, plus the reward weights `reward_crack`, `reward_engine_up`, `reward_engine_running`, `reward_new_ap`, `reward_new_client`, `penalty_new_error`, `reward_error_recovery`, `penalty_passive`, `penalty_passive_streak`, `penalty_http_error`, `reward_focus_ap`, `reward_hop_ap`, `penalty_hop_empty`, `penalty_repeat`, `repeat_no_result`, `reward_pet_fed`, `reward_pet_plays`, `reward_companion`, `reward_flipper_event`, `reward_flipper_new_type`, `reward_curiosity` (with `curiosity_decay`), `penalty_idle_with_targets`, `seen_cracks_limit`, `flipper_seen_limit`, `mask_idle_when_targets`, `mask_cooldown_when_degraded`, `reward_mimikatz_cred`, `reward_krawl_hit`, `reward_krawl_cred`, `reward_tools_ready`, `tools_ready_threshold`, `mimikatz_seen_limit`, plus the faster-learning keys `adaptive_lr`, `lr_decay`, `lr_min_scale`, `reward_norm`, `reward_norm_alpha`, `reward_norm_floor`, `entropy_decay` and `entropy_min`.

Telemetry: `shared_state["capture_engines"]` always contributes the live engine count (`summary.running`) and the `cracks` list (even when a `bettercap` block is present); `shared_state["bettercap"]` (AP/client counts, error count, last HTTP status) supplies the discovery/error fields when a Bettercap plugin publishes it, otherwise `summary.error` + `summary.failed` from `capture_engines` do (`source` reads `bettercap`, `capture_engines` or `none`). The first decision pays 0 (nothing to compare yet); after that every decision scores the previous action. Every weight is a config key under `[plugins.a2c_brain]` (defaults below), the terms are summed, a healthy-stack floor applies, then the total is clamped to ±`reward_clip` (`10.0`):

| Reward term | Config key | Default | When it pays |
|-------------|-----------|---------|--------------|
| New AP | `reward_new_ap` | +0.3 each | `ap_count` rises (0.10 × the 3.0 capture anchor) |
| New client | `reward_new_client` | +0.15 each | `client_count` rises (0.05 × anchor) |
| New error | `penalty_new_error` | −0.25 each | `error_count` rises |
| Recovered error | `reward_error_recovery` | +0.15 each | `error_count` falls |
| New crack | `reward_crack` | +3.0 each | a crack's `ssid` + `passwd` key has never been paid (the 1.00 anchor) |
| Engine comes up | `reward_engine_up` | +0.5 each | `running` rises |
| Engine running | `reward_engine_running` | +0.05 each | every tick while engines are `running` |
| Focus AP (clients) | `reward_focus_ap` | +0.15 | `focus_ap` while a `bettercap` block reports ≥ 1 client (0.05 × anchor) |
| Hop (APs seen) | `reward_hop_ap` | +0.06 | `channel_hop` while a `bettercap` block reports ≥ 1 AP (0.02 × anchor) |
| Hop (empty) | `penalty_hop_empty` | −0.06 | `channel_hop` with no APs reported; `bettercap` telemetry only (0.02 × anchor) |
| Idle | `penalty_passive` | −0.15 | the scored action was `idle` (`cooldown` is free backoff: 0.00); 0.05 × anchor |
| HTTP error | `penalty_http_error` | −0.08 | last HTTP status ≥ 400 |
| Passive twice in a row | `penalty_passive_streak` | −0.15 | current and previous action are both `idle`/`cooldown` |
| Repeat, no result | `penalty_repeat` | −0.15 | the same action is picked `repeat_no_result` (5) ticks in a row with no other term paying (0.05 × anchor) |
| Pet fed | `reward_pet_fed` | +0.5 each | `shared_state["pet"]["fed"]` increments (a FEED action) |
| Pet played | `reward_pet_plays` | +0.1 each | `shared_state["pet"]["plays"]` increments (a PLAY action) |
| Companion help | `reward_companion` | +0.3 each | `shared_state["companion"]["useful"]` increments (a companion help event); the `companion` term is left out of the breakdown until a companion block has been seen |
| Flipper event | `reward_flipper_event` | +2.0 each | a Flipper event id never paid before (deduped in the persisted `seen_flipper` set, newest `flipper_seen_limit` = 512 ids) |
| New Flipper type | `reward_flipper_new_type` | +0.5 each | a Flipper event `type` seen for the first time |
| Curiosity | `reward_curiosity` | +0.02 × level | a new Flipper/AP event kind is observed (the `curiosity` term = `reward_curiosity` × new kinds × level); the level starts at 1.0 and is multiplied by `curiosity_decay` (0.9) each scored tick |
| Mimikatz credential | `reward_mimikatz_cred` | +1.5 each | a new `account:secret` key from the mimikatz/pypykatz potfile (`handshakes/mimikatz.potfile`), paid once ever (persisted `seen_mimikatz`, newest `mimikatz_seen_limit` = 512 keys) |
| Krawl hit | `reward_krawl_hit` | +0.2 each | a new Krawl honeypot hit (`shared_state["krawl_honeypot"]` / `["krawl"]`) |
| Krawl credential | `reward_krawl_cred` | +0.5 each | a new Krawl captured credential |
| Tools ready | `reward_tools_ready` | +0.75 once | the running engine count newly reaches `tools_ready_threshold` (default 3) |

Penalty keys are positive magnitudes in `config.toml` (`penalty_new_error = 0.25`) and are subtracted from the sum; the Default column above shows each term's signed contribution.

Flipper Zero events come from `shared_state["flipper"]` / `shared_state["flipper_events"]` (published by `plugins/flipper.py`). Each new event id pays `reward_flipper_event` once ever (persisted in the state file v4 with `seen_flipper` + `seen_kinds` and `curiosity_level`), a new event type pays `reward_flipper_new_type`, and a new kind pays `reward_curiosity` × the curiosity level, which decays by `curiosity_decay` every scored tick. The observation block gains `flipper_connected`, `flipper_battery`, `flipper_events`, `delta_flipper_events`, `flipper_new_types`, `flipper_event_rate`, `targets_present`, `engine_health`, `curiosity`, `mimikatz_creds`, `delta_mimikatz_creds`, `krawl_hits`, `krawl_creds`, `delta_krawl_hits`, `delta_krawl_creds`, `tools_ready`, `lr_scale` and `reward_mean`; the state also carries `masked_actions`, `action_mask`, `curiosity_level` and `lr_scale`. **Action masking** (`mask_idle_when_targets = true`, `mask_cooldown_when_degraded = true`): `idle` is removed from the policy while an AP, client or Flipper event is pending (where it also pays the extra `penalty_idle_with_targets` = 0.05), and `cooldown` is removed while engines are degraded; probabilities are renormalised over the allowed actions. The reward breakdown's `terms` include `flipper` and `curiosity`.

The same release adds three more reward rows — `mimikatz` (`reward_mimikatz_cred` = 1.5 per new credential from `handshakes/mimikatz.potfile`, deduped in `seen_mimikatz` / `mimikatz_seen_limit` = 512), `krawl` (`reward_krawl_hit` = 0.2 per new hit, `reward_krawl_cred` = 0.5 per new captured credential) and `tools_ready` (`reward_tools_ready` = 0.75 once when the running engine count reaches `tools_ready_threshold` = 3) — plus faster-learning switches that change only the A2C update, never the published reward: `adaptive_lr` (true; the learning-rate scale starts at 1.0, multiplies by `lr_decay` = 0.999 every update — again on an advantage spike — and never drops below `lr_min_scale` = 0.25), `reward_norm` (true; trains on `reward / max(reward_norm_floor = 0.05, EMA |reward|)` with `reward_norm_alpha` = 0.01) and `entropy_decay` (0.9999 per update, floor `entropy_min` = 0.002). The state exposes `lr_scale`.

The tuned defaults follow a safe-tuning chart: the single capture (`reward_crack = 3.0`) is the 1.00 anchor and the dense rows are its 0.10 / 0.05 / 0.02 / −0.02 / −0.05 ratios × 3.0, so one capture always outweighs a run of small rewards. The AP targeting rows (`reward_focus_ap`, `reward_hop_ap`, `penalty_hop_empty`) only pay while a `bettercap` block supplies AP/client counts (the `capture_engines` fallback has no AP feed, so they stay 0 there); `cooldown` is free, `idle` pays `penalty_passive`, and the `repeat` term lands every `repeat_no_result` same-action no-result ticks. Learning defaults: `deterministic = false`, `learning = true`, `gamma = 0.97`, `actor_lr = 0.05`, `critic_lr = 0.10`, `entropy_beta = 0.01` (`learning_rate` / `ent_coef` / `vf_coef` / `n_steps` / `max_grad_norm` from a generic RL chart map to those keys, to the critic step, or to `advantage_clip` / `max_update` / `weight_limit`; the 0.0003 learning-rate target is for a neural net — this linear 8-feature actor-critic converges at 0.05 and would crawl at 3e-4).

A crack is identified by its `ssid|passwd` key (or a `crack["key"]` when present) and compared with the persistent `seen_cracks` set stored in the state file (state version 3), not just the previous tick — so each crack pays +3.0 once ever, even across restarts, and the set keeps the newest `seen_cracks_limit` (default 1024) keys. **Healthy-stack floor:** while at least one engine is running, the pre-clamp total is lifted to the running-engine drip (`reward_engine_running` × running) if penalties would otherwise pull it below, so a healthy stack never nets 0.

Pet counters come from `shared_state["pet"]` (`fed` / `plays`, published by `plugins/pet_actions.py`): each new `fed` pays +0.5 and each new `plays` pays +0.1, paid once per increment no matter how many land in one tick. Every front door increments them exactly once — a scene-page FEED/PLAY tap, a dashboard Feed/Play button (`POST /api/interact`), and `POST /api/pet/feed|play` — because all three call `shared_state["pet_action"]` (or append to `shared_state["pet_actions"]` when the hook is absent).

Every reward tick also publishes `shared_state["reward_signal"]` = `{"total": <clamped reward>, "pre_clamp": <pre-clamp sum>, "terms": {...}, "ts": <epoch seconds>}` (overwritten each tick, mirrored on the persistent shared state) for learners such as `plugins/companion_brain.py`; when that module is importable and `[plugins.companion_brain]` is enabled, the brain calls its `observe(shared, signal)` hook (or `drain(state)` when `observe` is absent) after each tick, swallowing import errors and hook failures.

`shared_state["a2c_brain"]` carries `reward_breakdown` = `{terms, pre_clamp, total, capped, clip, reward_clip, healthy, reason, metasploit}`: `terms` holds `cracks`, `engines_up`, `engines_running`, `discovery` (AP + client), `errors` (new error, recovery, HTTP ≥ 400), `targeting` (focus_ap / channel_hop when bettercap reports APs and clients), `passive` (idle + passive streak), `repeat` (same action × `repeat_no_result` with no result), `metasploit_actions`, `pet`, `companion` (only once a companion block has been seen), `flipper`, `curiosity`, `mimikatz`, `krawl`, `tools_ready`, `floor`; `capped` is true when `reward_clip` changed the sum; `reason` is `ok`, `capped`, `healthy_floor` or `baseline` (the first tick, reward 0); `metasploit` = `{module, enabled, drained, successful, queued, failed, reward}`. It is mirrored in `observation["reward_breakdown"]` (forwarded by `/api/status["a2c_brain"]`) and in `reward_terms`, alongside action, probabilities, confidence, last reward, value, steps, source, hint and the observation (`ap_count`, `client_count`, `error_count`, `delta_ap`, `delta_clients`, `running_count`, `crack_count`, `delta_cracks`, `seen_crack_count`, `pet_fed`, `pet_plays`, `delta_pet_fed`, `delta_pet_plays`, `companion_useful`, `delta_companion_useful`, `flipper_connected`, `flipper_battery`, `flipper_events`, `delta_flipper_events`, `flipper_new_types`, `flipper_event_rate`, `targets_present`, `engine_health`, `curiosity`). The state also carries `masked_actions`, `action_mask` and `curiosity_level`. If an optional `plugins/metasploit_auto.py` module is importable and `[plugins.metasploit_auto]` is enabled (`auto_dispatch = true`, `dispatch_interval = 5.0`, `max_queue = 4`, `max_active = 1`, `default_module = "auxiliary/scanner/smb/smb_version"`), its `drain(shared_state)` runs each tick and pays `reward_success` (1.0) per success and `reward_queued` (0.25) per queued action under `metasploit_actions`; with the module absent the term is 0.

On screen: a top-right dock chip (`A2C I scan 64% r+0.12`; `I` inference / `L` learning) via `show_overlay`, plus a policy-bar card renderer at `render_priority` (default 4, below the capture panel and dragon; its bars start at y=100 on 320px-tall screens so the % column clears the dock). Turn either off with `panel = false` / `show_overlay = false`.

### Companion A3C brain (`[plugins.companion_brain]`)

`plugins/companion_brain.py` is a miniature asynchronous advantage actor-critic (stdlib only) that learns from the reward above. Every A2C-brain reward tick calls its `observe(shared, signal)` hook (`drain(state)` is the fallback) and `on_tick` also reads `shared_state["reward_signal"]`; a signal object is never learned twice, so `updates` tracks the A2C brain's `steps` one for one.

- **Actors**: `actors` little bots (default 3, 1–8 — Scout, Snoop, Spark, Snack, ...; 2–3 keeps the Pi's RAM in check, more only on the desktop), each born with a specialty prior over the moves and its own exploration rate (`epsilon` × 0.5–1.0).
- **Shared policy + critic**: a linear softmax policy `theta` over the 8 moves — `crack`, `sweep`, `wake`, `krawl`, `strike`, `feed`, `play`, `watch` — reads a 7-feature context built from the reward terms (`bias`, `cracks`, `engines_up`, `engines_running`, `pet`, `discovery`, `helper` = `metasploit_actions` + `companion`). A linear critic `V(x)` predicts the reward, so the one-step advantage is the TD error `delta = r + gamma * V(x') - V(x)`, clipped to ±`advantage_clip`; every bot pushes an advantage-weighted policy-gradient step into the shared `theta` and the critic learns from the same `delta`.
- **Real moves** (top-weight bot only, at most once per `act_seconds`): `feed` / `play` go through `shared_state["pet_action"]` (or append to `shared_state["pet_actions"]` when that hook is absent, capped at `max_queue`); `sweep → control_action("scan")`, `wake → "fix"`, `strike → "msf"`, `crack → "crack"` (source `companion`, only when `shared_state["control_action"]` is callable, see `docs/control_plane.md`). `krawl` and `watch` stay spoken suggestions; every move has a ≤120-char context-aware suggestion.

Config (`[plugins.companion_brain]`, every key optional — the shipped table sets `enabled = true`, `lr = 0.05`, `gamma = 0.97`, `actors = 3`, `epsilon = 0.2`, `reward_scale = 1.0`): `temperature` (1.0), `advantage_clip` (3.0), `critic_lr` (null = 2 × `lr`), `weight_limit` (8.0; the critic gets 4 × that), `specialty` (1.0), `act` (true), `act_seconds` (15.0), `max_queue` (8), `persist` (true), `state_path` (`~/.local/share/loki/companion_brain.json`, XDG-aware; atomic save every `save_every` (10) updates and on stop), `seed` (null). Bad numbers clamp to safe ranges; a corrupt or mismatched state file is ignored.

Published as `shared_state["companion_brain"]` and `/api/status["companion_brain"]`: `actors` = `[{id, name, weight, probs, last_action, tries, wins, bonus, suggestion, epsilon}]` (`weight` is the probability that bot gave its move, so the top-weight bot is the one the companion voices and the scene highlights), `value`, `advantage`, `delta`, `updates`, `lr`, `gamma`, `epsilon`, `reward_scale`, `best` (move with the best shrunk mean advantage `adv / (n + 3)`, else the policy favourite), `top` (actor id), `probs`, `moves`, `reward`, `acted`, `last_act` (`{action, move, actor, name, ts, ok, via, [message], [label]}`), `summary` (the one-line tools-tile text, e.g. `A3C upd 12 · best feed · top Snack 21%`) and `updated`. `plugins/companions.py` turns the top bot's `suggestion` into a `brain` quip once per `(actor, suggestion)` change and copies `companion["brain"] = {actor, updates, value, best}`; the scene draws up to 4 actor dots and highlights the top-weight one.

### Experience replay and best-brain checkpoints (`plugins/experience_replay.py`)

`plugins/experience_replay.py` (stdlib only) records one transition per A2C-brain reward tick from `companion_brain` — `{ts, reward, raw_reward, terms, action, actor, context, next_context, value, advantage, updates, id, priority, rare}` — into a bounded JSONL file (`replay_path`, default `~/.local/share/loki/experience_replay.jsonl`, `replay_capacity` records, atomic writes, corrupt lines skipped) and replays prioritized mini-batches: a row's sampling weight is `priority ** replay_alpha` with `priority = 1 + replay_reward_weight * max(0, reward) + replay_rare_boost * rare_score`, where `rare_score` counts positive reward terms named `cracks` or containing `flipper` (plus the reward itself when it reaches `replay_rare_reward_threshold`). The best brain is checkpointed on the rolling reward over `rollout_window` ticks; when the rolling reward later falls more than `restore_drop_pct` below the best, the best checkpoint is restored (falling back to the rotated `.prev.json` copy, so the only copy is never overwritten). All keys live under `[plugins.companion_brain]` and are optional (code defaults shown; the shipped `config.example.toml` sets `replay_capacity = 5000`, `replay_batch = 16`, `rollout_window = 50`, `restore_drop_pct = 0.35`): `replay_enabled` (true), `replay_path`, `replay_capacity` (500), `replay_batch_size` / `replay_batch` (4), `replay_interval` (30.0 s), `replay_idle_seconds` (0.0), `replay_alpha` (1.0), `replay_rare_boost` (3.0), `replay_reward_weight` (1.0), `replay_rare_reward_threshold` (1.0), `rollout_window` (20), `restore_drop_pct` (0.35; values > 1 are read as percent), `checkpoint_path` (default `<state>.best.json`), `checkpoint_prev_path` (default `<state>.best.prev.json`). State is published as `shared_state["experience_replay"]` (`enabled, size, capacity, recorded, replayed, best_reward, rolling_reward, restored, last_batch, path`), and the companion-brain snapshot carries `replay`, `best` and `rollout`. Full write-up: [docs/FLIPPER.md](docs/FLIPPER.md#7-how-flipper-events-train-the-brain).

## BadUSB

`plugins/badusb.py` turns Ducky Script into 8-byte boot-keyboard HID reports and writes them to the USB HID gadget device (default `/dev/hidg0`). Open **`/badusb`** (linked from the dashboard and stats headers) to pick a payload, arm the safety switch and run it.

**Safety switch.** A payload never runs while the switch is SAFE:

- Arm from the page toggle (`POST /api/badusb/arm {"armed": true}`) or `plugin.command("arm")`.
- One arm = one run: the switch drops back to SAFE the moment a run starts, and an unused arm expires after `arm_timeout` seconds (default 60, clamped 5–3600).
- **Run queue.** Queue payloads (`POST /api/badusb/queue`) and run them with `POST /api/badusb/run-queue` (or the **QGO** button in the screen browser). One arm covers the whole queue pass: the next payload starts as the previous one finishes cleanly, until the queue is empty. A failed or stopped payload, or a disarm, pauses the queue with the rest still queued.
- Cancel a running payload with **STOP** (`POST /api/badusb/stop`); the switch stays SAFE and any queue drain pauses.
- Optional hardware interlock: set `safety_gpio = <BCM pin>` under `[plugins.badusb]` and `run()` refuses while the pin's value file (`/sys/class/gpio/gpioN/value`, or `safety_gpio_path`) is not active — `safety_gpio_active = "high"` (default) means `1`, `"low"` means `0`. An unreadable pin counts as OFF. A blocked run does not use up the arm.
- Refusals come back as `{"ok": false, "code": ..., "error": ...}`: `not_armed`, `safety_switch_open`, `busy`, `unknown_payload`, `invalid_payload`, `device_error`, `queue_full`, `not_queued`, `empty_queue`.

**Flipper Zero copy.** `python3 tools/flipper_badusb.py --write` converts all 392 payloads into Flipper BadUSB scripts in `flipper/badusb/*.txt` and packs `flipper/loki_badusb.zip` (contains `badusb/`); copy the folder to the Flipper SD card (or unzip at its root) and run from Apps -> BadUSB. `--check` validates every line against the Flipper 1.5.x command/keycode tables (`CMD` -> `GUI`, single-letter keys lowercased). Details: [docs/FLIPPER.md](docs/FLIPPER.md#34-badusb-scripts-on-the-flipper-sd-card).

**Payloads.** 392 bundled payloads live in `payloads/badusb/` (categories `win`, `mac`, `linux`, `loki`, `recon`, `sec`, `prank`, `demo`; the legacy ids `hello-notepad`, `lock-screen`, `system-info-win`, `linux-terminal-banner`, `wifi-key-win` are kept). The full catalog, title / OS / risk / requires / usage per payload, is [`docs/badusb-payloads.md`](docs/badusb-payloads.md); `python3 tools/badusb_catalog.py --list` filters the library and `--check` validates it with the plugin's own compiler. your own `.duck`/`.txt` files live in `payloads_dir` (`~/.local/share/loki/badusb/payloads`) and override a bundled payload with the same file name. Bundled payloads start with a 5-line header: `REM TITLE: <title>`, `REM OS: <target os>`, `REM RISK: <low|medium|high> - <note>`, `REM REQUIRES: ...`, `REM USAGE: ...`; the description is the first plain `REM <text>` line (or the TITLE value), and each record carries `title`, `description`, `os`, `risk`, `risk_level`, `requires`, `usage`, `category`, `tags`. Optional `REM CATEGORY: sec | TAGS: wifi, creds` lines (or one key per line) are still parsed. Without a CATEGORY line the category comes from the `<category>-<slug>` filename prefix (`win`, `mac`, `linux`, `pi`, `loki`, `recon`, `sec`, `prank`, `demo`; legacy names `hello-notepad`→demo, `lock-screen`/`system-info-win`/`wifi-key-win`→win) and is `general` when unknown. Save payloads from the page editor (`POST /api/badusb/payloads`, optional `category` + `tags`) or drop files in the folder; the reload is signature-guarded — unchanged files are never re-read or recompiled, and a changed file is picked up on the next 2 s tick and before each run. Bundled payloads cannot be deleted — edit one and save it under your own name.

**Screen: BADUSB tile + payload browser.** The tools page carries a **BADUSB** tile (9th fixed tile): `ARMED 43s` / `SAFE · HID|sim` / `RUN <payload> 12/40` plus the library size (`N scripts · M cats`) or `queue N`. Tap the tile to open the payload browser overlay (tools page): one row per payload (name, `CATEGORY` + `RISK` level + `#tags`, description; selected row outlined), `<` / `>` move the selection, the `ALL/SEC/...` button cycles the category filter (incl. `OTHER` for uncategorized), `ARM`/`SAFE` toggles the switch, `RUN`/`STOP`, `+Q` queues the selected payload, `QGO` runs the queue, `X` closes. The page strip arrows still switch pages (and close the browser); a bare tap inside the browser keeps it open. Overlay state and hit rects are published in `ui.state["badusb"]` (`open`, `index`, `selected`, `category`, `categories`, `count`, `total`, `rows`, `buttons`, `message`, `queue_len`, `queue_active`) and passed through to `/api/status["ui"]["badusb"]`.
**Script commands.** `REM`, `DELAY ms`, `DEFAULT_DELAY ms`, `STRING text` (US layout: letters, digits, shifted symbols, space/tab), `STRINGLN text` (STRING + ENTER), `REPEAT n`, single keys (`ENTER`, `TAB`, `ESC`, `BACKSPACE`, `DELETE`, `SPACE`, `CAPSLOCK`, arrows, `HOME`/`END`, `INSERT`, `PAGEUP`/`PAGEDOWN`, `PRINTSCREEN`, `MENU`, `PAUSE`, `F1`–`F12`), and combos like `GUI r`, `CTRL ALT DELETE`, `CTRL-SHIFT-ESC` (`CTRL`/`CONTROL`, `SHIFT`, `ALT`, `GUI`/`WINDOWS`/`WIN`/`CMD`/`SUPER`, plus `RIGHT_*` variants). Unknown lines and unsupported characters are reported per line in `payloads[].error` and the payload is marked invalid instead of running.

**HID gadget on the Pi.** Put the Pi 4 / Zero USB port in peripheral mode (`dtoverlay=dwc2,dr_mode=peripheral` in `/boot/firmware/config.txt`, `modules-load=dwc2` in `/boot/firmware/cmdline.txt`), reboot, then run once:

```bash
sudo bash scripts/setup_badusb_gadget.sh
```

It creates the `loki` configfs gadget with a boot-keyboard HID function and binds it to the first UDC, exposing `/dev/hidg0`. Without that device (or with `simulate = true`) the plugin runs in **simulation**: the same script, timing and progress on the page, no keystrokes sent. The page badges show which backend is active.

**Shared state.** `shared_state["badusb"]` is the snapshot (`armed`, `armed_until`, `arm_remaining`, `disarm_reason`, `physical`, `can_run`, `backend`, `device`, `device_present`, `running`, `current`, `last_result`, `history`, `payloads` with `category`/`tags`, `categories`, `total_payloads`, `queue`, `queue_len`, `queue_active`, `max_queue`, `payloads_dir`); `shared_state["badusb_command"]` is `command(action, payload)` with actions `state`, `arm`, `disarm`, `run`, `stop`, `enqueue` (`queue`), `dequeue`, `clear_queue`, `run_queue`, `save`, `delete`, `refresh`; `/api/status["badusb"]` carries a compact summary (incl. `queue_len`, `queue_active`, `current`).

## Capture engines

`plugins/capture_engines.py` supervises the toolchain and starts every installed engine at boot (`[plugins.capture_engines] enabled = true`, `auto_start = true`):

- **Daemons** (8; restart with backoff while `restart = true`): bettercap, kismet, wifite2, airgeddon, airodump, metasploit, marauder, gps.
- **Periodic** (4): hcxtools (captures → hashcat `.22000`), hashcat, mimikatz, h4x_tools.
- **Built-in helpers** (4): wpa-sec, onlinehashcrack (cloud-optional: need an API key / email to upload), wigle, webgpsmap.

That is all 16 engines. **hcxdumptool is removed** — it is not part of the roster, not installed and not supervised any more; the 16 engines above are the full set. **H4X-Tools** (`h4x_tools`, periodic, every 600 s, **boot-due**: runs at once on boot) runs `<python> <clone>/h4xtools.py --list-tools --no-internet-check` from a [vil/H4X-Tools](https://github.com/vil/H4X-Tools) clone (`/opt/loki/h4x-tools`, auto-discovered; `clone_dir` overrides), writing `<run_dir>/h4x/h4x_tools_catalog.json` and `h4x_tools_last.txt`; the `h4x_tools` plugin adds the H4X-TOOLS tile and the `h4x_tools_action` runner; with default `auto_run = true` it queues a baseline (`tools, local_users, wifi, wifi_vault, fake_info, ip`) in a background thread once the clone is ready and runs an `ip` lookup for each new public attacker IP Krawl maps, persisted in `h4x_tools_state.json` — install, actions and troubleshooting are in [docs/H4X_TOOLS.md](docs/H4X_TOOLS.md). **The mimikatz clone under `/opt/loki/mimikatz` now launches automatically on boot**: the supervisor discovers the gentilkiwi/mimikatz clone in the checkout (or any directory under `/opt/loki`), runs its `x64/mimikatz.exe` through `wine64`/`wine` when present, and shows it as the `mimikatz clone` row in the tools list — no manual launch step. Airodump runs `airodump-ng --band abg --output-format pcap --write <run_dir>/handshakes/airodump --write-interval 30 <iface>` (options from `[plugins.capture_engines.engines.airodump]`; the interface is the trailing positional argument because `-i` is `--ivs` and clashes with the pcap output), rewriting `airodump-01.cap` in the handshakes dir for hcxtools/hashcat to pick up; the binary comes from the `aircrack-ng` package. Metasploit runs `msfconsole -q -x "<script>"` with `eval` from `[plugins.capture_engines.engines.metasploit]` (default `workspace -a loki`); a missing trailing `sleep N` keepalive is appended (3600 s) and any `sleep` is clamped to 1–86400 s so the console stays alive and recycles cleanly. While `msfconsole` is absent a Python scan stand-in (`not msfconsole`) keeps its slot running. Bettercap's default eval writes handshakes to `<run_dir>/handshakes/bettercap.pcap` and turns `wifi.recon on; net.probe on`. The supervisor also collects structured handshake/crack events — one per capture file (`handshake:<file>`) and one per crack (`crack:<ssid>|<passwd>`), deduplicated by id — writes the newest 64 to `<run_dir>/handshakes/metasploit_queue.json` and publishes them as `shared_state["metasploit_queue"]` for an optional Metasploit automation module. **Wifite2** (`wifite2`) runs `wifite --interface <iface> --kill --no-crack` (binary `wifite`, or `wifite2`; extra flags from `[plugins.capture_engines.engines.wifite2] args`) — apt's `wifite` package on Debian 13 is the wifite2 line, and the installer falls back to cloning kimocoder/wifite2 with a launcher wrapper in `/usr/local/bin/wifite2`. **Mimikatz** (`mimikatz`) is the Windows credential loot parser: drop an LSASS minidump (`*.dmp`) or a `SAM`+`SYSTEM`(+`SECURITY`) hive set into `<run_dir>/loot` (or `loot_dir`), and each new item is parsed once — `mimikatz` console (`sekurlsa::minidump` + `sekurlsa::logonpasswords`/`ekeys`, `lsadump::sam`, `lsadump::secrets`) or the `pypykatz` CLI (`lsa minidump` / `registry`) — with the `account:secret` pairs appended to `<run_dir>/handshakes/mimikatz.potfile` (so they show up in the cracks feed) and the parsed loot remembered in `<run_dir>/mimikatz_seen.json`. A git clone of gentilkiwi/mimikatz in the checkout (`/opt/loki/mimikatz`, or any directory under `/opt/loki`; `clone_dir`/`clone_dirs` overrides, `clone_discovery = false` turns it off) is discovered at runtime: its `x64/mimikatz.exe` (or `Win32/mimikatz.exe`, any `*/mimikatz.exe` in the clone) is launched through `wine64`/`wine` when present (`wine` config key overrides), and it appears in the tools list as a `mimikatz clone` row plus `shared_state["capture_engines"]["mimikatz_clone"]` and the engine record's `clone`/`binary_source`. A source-only clone is reported as such and `pypykatz` or the Python stand-in takes over. Without a binary the Python stand-in reports how many loot items are waiting (and what the clone is missing). Captures land in `run_dir` (default `~/.local/share/loki/captures`). **bettercap caplets:** the repo `caplets/` folder bundles 140 caplets on 2027-01-01 - the official bettercap/caplets tree at the root (30: `hstshijack/hstshijack`, `http-ui`, `netmon`, `massdeauth`, `download-autopwn/download-autopwn`, ...), 105 more from 24 community repos under `caplets/community/<owner>--<repo>/`, and 5 Loki presets (`loki-autostart`, `loki-wifi-recon`, `loki-handshake-hunt`, `loki-dashboard`, `loki-caplets`). Sources and commit hashes are in `caplets/SOURCES.json` and every file is listed in `caplets/INDEX.md` (guide: `caplets/LOKI.md`). The bettercap engine puts `caplets/` on `CAPSPATH` when it launches, so `caplets.show` / `-caplet <name>` resolve from any working directory; set `caplet = "hstshijack/hstshijack"` (or another name) under `[plugins.capture_engines.engines.bettercap]` to load one on every start, and `caplets_dir` overrides the folder. `python3 tools/caplets.py --list|--search|--show|--check` browses them; `--sync` copies the folder to `~/caplets`.

## Building the C firmware

```bash
make            # debug build in build/debug/loki_app
make DEBUG=0    # release build in build/release/loki_app
make clean
```

On Windows use `build.ps1` or `build.bat`. Details in [`BUILD.md`](BUILD.md), [`BUILD_WINDOWS.md`](BUILD_WINDOWS.md), [`DEPLOYMENT.md`](DEPLOYMENT.md).

## Repository layout

```text
Loki/
├── main.py               # Python runtime entry point
├── web_ui.py             # dashboard, status API, config editor
├── templates/index.html  # dashboard page
├── templates/badusb.html # BadUSB payloads + safety switch page (+ badusb.js)
├── loki_ui.py            # shared screen compositor
├── display.py            # framebuffer / Tk preview wrapper
├── dragon/               # dragon state, leveling, animation, CLI demo
├── themes.py             # theme scenes + `python3 -m themes` CLI
├── loki_tiles.py         # coordinate-tagged plugin tiles for the tools page
├── plugins/              # loki_animation, display-password, a2c_brain, capture_engines, companions, companion_brain, loki_controls, themes, krawl_honeypot, pet_actions, memtemp, badusb, flipper, h4x_tools, experience_replay, dragon_art, _standins
├── payloads/badusb/      # bundled .duck payloads (user payloads live in payloads_dir)
├── flipper/loki_companion/ # Loki Companion FAP source (application.fam, C sources, PROTOCOL.md)
├── scripts/              # setup_krawl_pi.sh, setup_badusb_gadget.sh, capture_screenshots.py, loki-recover.sh
├── docs/screenshots/     # 480x320 screen gallery (README.md + PNGs, regenerated by the script)
├── tests/                # unit tests
├── config.toml           # master configuration
├── loki.service          # systemd unit
├── update.sh             # Pi pull + restart
├── loki-setup            # one-command setup after clone (tools/loki_setup.py; see docs/SETUP.md)
├── loki_recovery.py      # boot guard, crash frame, safe mode (see docs/recovery.md)
├── loki_control_api.py   # /api/controls, /api/live, /api/control/<id> (see docs/control_plane.md)
├── NOTICE.md             # short creator / liability notice (full text: docs/LEGAL.md)
├── start.sh              # manual wlan1 monitor + launch
├── diagnose.sh           # Pi diagnostics to /var/log/loki_diagnostics.log
├── network/              # systemd-networkd USB profile
├── tools/                # gen_config.py, loki_setup.py, preflight.py, provision_engines.sh, engine_ids.py/.txt, selfcheck.py, install_capture_engines.sh, badusb_catalog.py, build_fap.sh, flipper_mock.py, check_flipper.py, diagnose_white.py, marauder_cli.py, repo_audit.py, update_pi.ps1
├── main.c, system.c      # C entry point and lifecycle
├── loki_life.c           # C life-cycle system
├── gpio/spi/i2c/uart/pwm # C hardware abstraction modules
├── *_driver.c            # C device drivers
└── Makefile
```

## Documentation

- [`DRAGON_SETUP.md`](DRAGON_SETUP.md) — dragon growth and config reference
- [`BUILD.md`](BUILD.md) — C build, logging, memory, retry, Doxygen
- [`BUILD_WINDOWS.md`](BUILD_WINDOWS.md) — Windows/Mac/Linux build tools
- [`DEPLOYMENT.md`](DEPLOYMENT.md) — cross-compile and deploy the C binary
- [`RASPBERRY_PI_UART_SETUP.md`](RASPBERRY_PI_UART_SETUP.md) — UART + RS-485
- [`CONTRIBUTING.md`](CONTRIBUTING.md) — contributing guidelines
- [`INTEGRATION_GUIDE.md`](INTEGRATION_GUIDE.md), [`SUBMODULE_GUIDE.md`](SUBMODULE_GUIDE.md), [`VERSION_COMPATIBILITY.md`](VERSION_COMPATIBILITY.md) — using Loki as a submodule
- [`tools/README.md`](tools/README.md) — config header generation and the capture-engine tools (provision, preflight, selfcheck)
- [`docs/SETUP.md`](docs/SETUP.md) — one-command setup guide: `./loki-setup` steps, flags, the capture-engine roster, config validation and troubleshooting
- [`docs/companions.md`](docs/companions.md) — theme companions, their jobs, quirks and the companion brain / control-plane inputs
- [`docs/control_plane.md`](docs/control_plane.md) — live control plane: `shared_state["loki_controls"]`, the SCAN/MSF/FIX/CRK scene pills and action queue, `/api/controls` / `/api/live` / `/api/control/<id>`
- [`docs/FLIPPER.md`](docs/FLIPPER.md) — connect, build and use the Flipper Zero companion: hardware hookup (USB CDC serial / BLE), FAP build + install, `[plugins.flipper]`, the FLIPPER tile/overlay, `/api/flipper`, action reference, brain rewards/curiosity/replay, troubleshooting
- [`docs/H4X_TOOLS.md`](docs/H4X_TOOLS.md) — H4X-Tools OSINT kit (engine #16 `h4x_tools` + the `h4x_tools` plugin): what it is, install/clone, the 8 real actions, outputs and vault mirror, troubleshooting
- [`docs/flipper-inventory.md`](docs/flipper-inventory.md) — Flipper Zero assets kept and restored in the repo (C UART driver, FAP, mock, tools, config)
- [`flipper/loki_companion/PROTOCOL.md`](flipper/loki_companion/PROTOCOL.md) — the `LOKI|` line protocol between the Loki Companion FAP and `plugins/flipper.py`

- [docs/LEGAL.md](docs/LEGAL.md) — creator, liability and use disclaimer with the case-law sources behind it (short version: [NOTICE.md](NOTICE.md))
- [LICENSE](LICENSE) — MIT licence · [NOTICE.md](NOTICE.md) — short creator / liability notice · [docs/CASELAW.md](docs/CASELAW.md) — the case-law notes behind the liability clauses
- [docs/KRAWL.md](docs/KRAWL.md) — the Krawl honeypot guide: what ships, how to run it (`./loki-setup --with-krawl`, `--all` or `./loki-setup krawl`) and how Loki's game uses it
- [docs/RELEASE.md](docs/RELEASE.md) — release checklist before pushing to GitHub: no keys or local state, python3 tools/repo_audit.py, screenshots and docs
- [`docs/badusb-payloads.md`](docs/badusb-payloads.md) — generated catalog of the 392 bundled DuckyScript payloads, one table per category (title, OS, risk, requires, usage, keystrokes)
- [`docs/recovery.md`](docs/recovery.md) — white-screen recovery: boot guard, crash frame, safe mode, `scripts/loki-recover.sh`, `tools/diagnose_white.py`
- [`docs/screenshots/README.md`](docs/screenshots/README.md) — screenshot gallery and how to regenerate it with `scripts/capture_screenshots.py`

## License

MIT. See [`LICENSE`](LICENSE). Scope, liability and credit terms are in [`NOTICE.md`](NOTICE.md).
