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

`loki_ui.LokiUI` owns the single display. Renderers are priority-ordered: cracked-AP card → dragon animation → capture engine panel → AI brain policy card. A theme backdrop draws underneath, and an RGBA renderer (the dragon, `[plugins.loki_animation] transparent = true`) is composited on top of it instead of replacing it.

On top of whichever renderer wins:
- **Plugin dock** (top-right, `[plugins.display] dock = true`): one chip per plugin — `AI L scan 64% r+0.12`, `CAP 0 run/13 | 9 missing`, `KRAWL online ...`, `THEME rick_and_morty`, and `PW SSID: pass` when a crack exists. Chips are measured against the real font, right-aligned past the midpoint, and stacked with a 2px gap, so they never overlap the dragon HUD (top-left) or each other. Plugin code calls `ui.set_chip(name, text, color)` / `ui.remove_chip(name)`.
- **Panel rotation** (`[plugins.display] rotate_seconds = 10`): every N seconds the next renderer that returns a frame takes the full screen (dragon → capture engines panel → AI brain card, plus the cracked-AP card when there is a crack). `0` restores highest-priority-only. The dock stays visible on every panel.
- **Status bar** (bottom 16px): `CAP 0 run/13 | 9 missing | crack ...`.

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

`/api/status` returns `stage`, `level`, `xp`, `xp_next`, `mood`, `hunger`, `water`, `cpu_temp`, `cpu_load`, `ram`, `ram_pct`, `plugins`, plus `ai_brain`, `capture_engines`, `themes`, `krawl` and `ui` (`rendered`, `renderers`, `chips`, `active_renderer`, `status`) when those plugins are enabled. The dashboard refreshes every 2 s.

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
