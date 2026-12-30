# Loki

Loki is a dragon companion for a **Raspberry Pi** with a **3.5" ILI9486 480x320 TFT** display and a **Waveshare RS485 CAN HAT**. A Python runtime loads plugins, grows Loki from an egg through hatchling, juvenile, and adult stages, draws the dragon on the display, and serves a local web dashboard. Wi-Fi capture plugins add a Pwnagotchi-style stack: a cracked-password card, an A2C "AI brain", and an auto-started supervisor for 13 capture engines (bettercap, hcxdumptool, kismet, wifite, airgeddon, marauder, gps, hcxtools, hashcat, wpa-sec, onlinehashcrack, wigle, webgpsmap).

The repo also carries the C hardware layer (HAL modules and drivers for SPI/I2C/UART/GPIO, TFT, SD card, flash, EEPROM, RS-485/CAN, Flipper Zero UART) and its build scripts.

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

### 3. State and log directories

```bash
sudo mkdir -p /var/lib/loki /var/log/loki /etc/loki/conf.d
sudo chown -R "$USER:$USER" /var/lib/loki /var/log/loki /etc/loki
```

### 4. Capture engines (optional)

```bash
bash tools/install_capture_engines.sh   # apt-installs the engines, clones wifite2 + airgeddon
```

Marauder is ESP32 firmware on the Flipper devboard (`/dev/ttyUSB0`), not an apt package. Set the monitor-capable interface in `[plugins.capture_engines] iface` (default `wlan1`) and any API keys/email under `[plugins.capture_engines.engines.*]`. Engines whose binary is missing show as `missing` in the panel, the bottom status bar, and `/api/status["capture_engines"]`; the rest keep running.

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
python3 tools/preflight.py                    # one line per engine + report
python3 tools/preflight.py --json             # full JSON report on stdout
python3 tools/preflight.py --quiet            # summary line only (systemd)
python3 tools/preflight.py --strict           # exit 1 if anything is missing
```

What provisioning installs: `bettercap hcxdumptool hcxtools kismet wifite hashcat gpsd gpsd-clients aircrack-ng reaver pixiewps iw python3-pip git`
via apt (`DEBIAN_FRONTEND=noninteractive`, already-installed packages skipped).
Debian 13 (trixie) no longer packages `kismet`; when `apt-cache policy kismet`
has no candidate, the script adds Kismet's own apt repo for the running release
codename (`https://www.kismetwireless.net/repos/apt/release/<codename>`, key in
`/usr/share/keyrings/kismet-archive-keyring.gpg`, list in
`/etc/apt/sources.list.d/kismet.list`) and retries. wifite2 and airgeddon are
cloned to `/opt/wifite2` and `/opt/airgeddon` and linked into
`/usr/local/bin`, and `qrcode dpkt requests` go in via
`pip install --user --break-system-packages` (plus into `/opt/loki/.venv` when
it exists, since a venv does not see `--user` packages). Marauder is ESP32
firmware on the Flipper devboard, so it is never apt-installed; preflight
checks its serial port instead.

`preflight.py` records every engine in the report (`ok`, `missing`,
`unconfigured`, `firmware`, `disabled`) and checks the radios:

| Check | What it proves | Status values |
|-------|----------------|---------------|
| `interface` | `[plugins.capture_engines] iface` is in monitor mode (`iw dev <iface> info`); `present` lists the interfaces that do exist | `ok`, `not-monitor`, `present`, `absent`, `unknown` |
| `gpsd` | gpsd accepts connections on `127.0.0.1:2947` (`gpsd_host` / `gpsd_port` or `LOKI_GPSD_HOST` / `LOKI_GPSD_PORT`) | `ok`, `unreachable` |
| `esp32` | `/dev/ttyUSB0` (or `[plugins.capture_engines.engines.marauder] port`) or another `/dev/ttyUSB*` / `/dev/ttyACM*` device exists | `ok`, `absent` |

Every non-`ok` engine carries its `fallback` in the report — e.g. `hcxdumptool`
missing still leaves bettercap capturing, `marauder` waiting is fine while the
Wi-Fi engines run. A stamp in `~/.local/share/loki/provision.stamp` records the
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
  pip-installed; preflight reported 9/13 engines ready. The next run hit the
  fast path (0 s, "already provisioned") and only re-ran preflight; `--force`
  re-ran apt, git pull and pip in 99 s.
- Debian 13 has no `kismet` package: with the repo fallback the `--force` run
  printed `added the Kismet apt repo for trixie`, installed Kismet 2026.10.R1
  from `kismetwireless.net`, and the report went to 10/13 — the other three
  are the two cloud helpers (`wpa_sec`, `onlinehashcrack` without an API key /
  email) and `marauder` (no ESP32 on `/dev/ttyUSB0`).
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
| `update.sh` with another checkout/unit | `LOKI_DIR=/path LOKI_SERVICE=other.service ./update.sh` |

`update.sh` runs `git pull --ff-only`, reinstalls dependencies if `requirements.txt` changed, reinstalls `loki.service` if the unit changed, then restarts the service.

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
| Switch theme (saved for next start) | `python3 -m themes --set rick_and_morty` |
| Show saved theme | `python3 -m themes --show` |

### Tests and code generation

| Task | Command |
|------|---------|
| Full unit test suite | `python3 -m unittest discover -s tests` |
| One test file | `python3 -m unittest tests.test_capture_engines` |
| Regenerate C headers from `config.toml` | `python3 tools/gen_config.py` |
| Install capture engines | `bash tools/install_capture_engines.sh` |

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

Other code can call `plugin.interact("talk")` (or `care`, `play`, `feed`, `rest`) on the `loki_animation` plugin instance. See [`DRAGON_SETUP.md`](DRAGON_SETUP.md) for the config reference.

```bash
python3 -m dragon.demo --status
python3 -m dragon.demo --care talk --gif loki.gif
```

## Plugins

Built-in plugins in `plugins/`:

- `loki_animation.py` — dragon growth, state, animation.
- `display-password.py` — Pwnagotchi-style cracked-network card (set `[plugins.display-password] demo = true` to preview).
- `ai_brain.py` — A2C actor-critic brain: picks scan / channel_hop / focus_ap / idle / cooldown from telemetry, draws a badge + policy card.
- `capture_engines.py` — supervises and auto-starts the 13 capture engines.
- `themes.py` — paints the scene behind the dragon (see Themes below).

A module loads when it defines a `Plugin` class. File names may contain hyphens (`display-password.py`). Extra plugins go in `custom_plugins` (`[main]`); a custom plugin can set `PLUGIN_NAME`. Toggle any plugin with `[plugins.<name>] enabled = true|false`.

## Screen compositor

`loki_ui.LokiUI` owns the single display. The screen is a small page layer on top of a scene switch, so the display shows exactly what `config.toml` names and never swaps on its own unless `rotate_seconds > 0`.

### Scene (`[plugins.display] scene`)

| Value | What the scene page draws |
|-------|---------------------------|
| `"theme"` (default) | Theme backdrop only — the dragon is hidden, so a stock config shows the theme alone. |
| `"dragon"` | Dragon frame over black, no theme backdrop. |
| `"both"` | Theme backdrop + transparent dragon frame on top. |
| `"rotate"` | Cycles `theme` → `dragon` → `both` every `rotate_seconds` (stays on `theme` when `rotate_seconds = 0`). |

The dragon only appears when `[plugins.loki_animation] enabled = true` (its renderer is registered) and the scene includes it. The cracked-AP card (`display-password`, priority ≥ 60) and one-shot dragon alerts (Krawl `scared`/`alert`) remain temporary interrupts on top of any page. A transparent RGBA renderer without a special name still composites over the backdrop.

Switch the scene without a restart from the dashboard **Scene** picker: it posts `name` (one of `theme`, `dragon`, `both`, `rotate`; form or JSON `{"name": ...}`) to `/api/scene`, which calls `LokiUI.set_scene()` and answers `{"active": "<scene>"}` (400 for an unknown name). The live choice lasts until restart — `[plugins.display] scene` in `config.toml` is the value the compositor boots with.

### Pages (`[plugins.display] pages`, `start_page`, `touch_swipe`)

| Page | Contents |
|------|----------|
| `scene` | The scene chosen above (theme / dragon / both). |
| `stats` | Capture engines (run / fb / opt / hw counts and one line per engine), cracks, AI brain, Krawl and the chips summary. |
| `tools` | Every engine and plugin with its state `RUN` / `FB` / `OPT` / `HW`, a non-blank reason, and a one-step fix (`> command`) when not `RUN`. |

Touchscreen input (same device as `dragon/touch.py`, `touch_device = "auto"`): **swipe left** = next page, **swipe right** = previous page, **tap** = next page (`touch_swipe = false` turns gestures off; `start_touch()` is called by `main.py`). Pages auto-advance every `rotate_seconds` only when `rotate_seconds > 0`; with `0` (default) the screen never swaps on its own. The chip dock stays visible on every page, and every plugin's info lives on at least one page, so no panel is hidden permanently.

The tools page and chips never print `missing` or `unconfigured`: states map to `RUN`, `FB` (fallback / needs a fix step), `OPT` (works locally; one command enables cloud upload) and `HW` (hardware-only ESP32), and counts read e.g. `CAP 12 run 1 opt`.

### Config keys and defaults (`[plugins.display]`)

| Key | Default | Meaning |
|-----|---------|---------|
| `scene` | `"theme"` | Scene page content: `theme`, `dragon`, `both`, or `rotate`. |
| `rotate_seconds` | `0` | Seconds between automatic page/scene switches; `0` disables switching. |
| `pages` | `["scene", "stats", "tools"]` | Pages reachable by swipe/tap/rotation (order matters). |
| `start_page` | `"scene"` | Page shown first (`scene`, `stats`, `tools`, or index `0`–`2`). |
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
- **Plugin dock** (top-right, `[plugins.display] dock = true`): one chip per plugin — `AI L scan 64% r+0.12`, `CAP 12 run 1 opt`, `KRAWL online ...`, `THEME rick_and_morty`, and `PW SSID: pass` when a crack exists. Chips are measured against the real font, right-aligned past the midpoint, and stacked with a 2px gap, so they never overlap the dragon HUD (top-left) or each other. Plugin code calls `ui.set_chip(name, text, color)` / `ui.remove_chip(name)`.
- **Page indicator** (bottom-left above the status bar): `1/3 scene`.
- **Status bar** (bottom 16px): `CAP 5 run 4 fb 3 opt 1 hw | crack ...`.

`/api/status["ui"]` carries `page`, `pages`, `scene`, `active_scene`, `active_renderer`, `start_page`, `touch_swipe`, `rotate_seconds`, `chips` and `status`. `ui.scene` is the configured scene (`rotate` stays `rotate`) while `ui.active_scene` is the frame being drawn right now (the current phase of `rotate`); `ui.active_renderer` is the renderer that owns the last frame (`themes`, `loki_animation`, `themes+loki_animation`, `stats`, `tools`, or an interrupt such as `display-password`). `main.py` publishes the same values as `shared_state["themes"]["scene"]`, `shared_state["themes"]["scenes"]` (plus `scene_options`), which `/api/stats` reports under `themes` and `scene` so the dashboard picker and `/api/status` always agree.

When the dock is active the dragon skips its own top-right plugin box (`[plugins.loki_animation] plugin_overlay = true` pins it back on).

## Themes (environments)

`themes.py` + `plugins/themes.py` paint a full 480x320 cartoon scene behind the dragon, all drawn in code (no image files):

| Theme | Scene |
|-------|-------|
| `lair` | Dark cave with embers (default fallback) |
| `rick_and_morty` | Garage + green portal swirl + Rick and Morty |
| `adventure_land` | Candy hills, castle, hero in bear hat + yellow dog |
| `cyber` | Neon sun, skyline, perspective grid + robot |
| `space` | Ringed planet, moon, saucer + green alien |
| `forest` | Pines, campfire + owl |

Switch any of these ways:
- **Dashboard**: the **Theme** dropdown on `http://127.0.0.1:8082` switches live (POST `/api/theme`, form field `name`).
- **Settings editor**: `[plugins.themes] active = "adventure_land"` on `/config` (applies on restart).
- **CLI**: `python3 -m themes --set adventure_land` (saved to `state_path`, wins over config `active`).

Config (`[plugins.themes]`): `enabled`, `active`, `rotate = 0` (seconds between auto-rotations; 0 = stay), `state_path = "~/.local/share/loki/theme.txt"`. Aliases work too: `rick`, `adventure time`, `synthwave`, `woods`.

## Web UI

`web_ui.py` serves loopback at `http://127.0.0.1:8082` (`address` / `port` under `[ui.web]`).

| Path | Purpose |
|------|---------|
| `/` | Dashboard (`templates/index.html`) |
| `/api/status` | JSON status used by the dashboard |
| `/config` | CSRF-protected `config.toml` editor (secrets hidden) |
| `/screen.png` | PNG of the latest composited Loki frame (live mirror for headless use) |
| `/api/theme` | `POST name=<theme>` switches the active theme live |

The dashboard shows a live mirror of Loki's screen (refreshed every ~0.7 s from `/screen.png`), the Theme dropdown, companion stats (stage, level, mood, hunger, water, XP bar), system stats (CPU temp, load, RAM), plugins, and logs. The mirror works headless: it is the same frame the TFT/framebuffer gets.

`/api/status` returns `stage`, `level`, `xp`, `xp_next`, `mood`, `hunger`, `water`, `cpu_temp`, `cpu_load`, `ram`, `ram_pct`, `plugins`, plus `ai_brain`, `capture_engines`, `themes`, `krawl` and `ui` (`rendered`, `renderers`, `chips`, `active_renderer`, `status`, `page`, `pages`, `scene`, `active_scene`, `start_page`, `touch_swipe`, `rotate_seconds`) when those plugins are enabled. The dashboard refreshes every 2 s.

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
- `[plugins.ai_brain]` — A2C brain
- `[build.board]`, `[build.pinout]` — build-time C settings, generated into `board_config.h`, `pinout.h`, `config.h` by `python3 tools/gen_config.py`

## A2C brain

`plugins/ai_brain.py` is a stdlib-only A2C loop (softmax policy + linear value baseline).

1. Enable `[plugins.ai_brain] enabled = true` and `learning = true`.
2. Start Loki with `python3 main.py`.
3. State saves atomically to `state_path` (`~/.local/share/loki/a2c_state.json`) every `save_every_steps` decisions and on shutdown; it reloads on start.
4. Inference only: `learning = false`. Deterministic argmax: `deterministic = true`.
5. Tuning keys: `decision_interval`, `gamma`, `actor_lr`, `critic_lr`, `temperature`, `entropy_beta`, `epsilon`, `seed`, `reward_clip`, `advantage_clip`, `max_update`, `weight_limit`.

It reads `shared_state["bettercap"]` (AP/client counts, errors, last HTTP status) when a Bettercap plugin is running and otherwise falls back to `shared_state["capture_engines"]["summary"]` (failed/error engine counts). It publishes `shared_state["ai_brain"]` — action, probabilities, confidence, reward, value, steps, source, observation deltas — exposed as `/api/status["ai_brain"]`.

On screen: a top-right dock chip (`AI I scan 64% r+0.12`; `I` inference / `L` learning) via `show_overlay`, plus a policy-bar card renderer at `render_priority` (default 4, below the capture panel and dragon; its bars start at y=100 on 320px-tall screens so the % column clears the dock). Turn either off with `panel = false` / `show_overlay = false`.

## Capture engines

`plugins/capture_engines.py` supervises the toolchain and starts every installed engine at boot (`[plugins.capture_engines] enabled = true`, `auto_start = true`):

- **Daemons** (restart with backoff while `restart = true`): bettercap, hcxdumptool, kismet, wifite, airgeddon, marauder, gps.
- **Periodic:** hcxtools (captures → hashcat `.22000`), hashcat.
- **Built-in helpers:** wpa-sec, onlinehashcrack, wigle, webgpsmap.

Captures land in `run_dir` (default `~/.local/share/loki/captures`).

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
├── loki_ui.py            # shared screen compositor
├── display.py            # framebuffer / Tk preview wrapper
├── dragon/               # dragon state, leveling, animation, CLI demo
├── themes.py             # theme scenes + `python3 -m themes` CLI
├── plugins/              # loki_animation, display-password, ai_brain, capture_engines, themes
├── tests/                # unit tests
├── config.toml           # master configuration
├── loki.service          # systemd unit
├── update.sh             # Pi pull + restart
├── start.sh              # manual wlan1 monitor + launch
├── diagnose.sh           # Pi diagnostics to /var/log/loki_diagnostics.log
├── network/              # systemd-networkd USB profile
├── tools/                # gen_config.py, install_capture_engines.sh, update_pi.ps1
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
- [`tools/README.md`](tools/README.md) — config header generation

## License

MIT. See [`LICENSE`](LICENSE).
