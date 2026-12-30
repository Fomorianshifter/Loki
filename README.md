# Loki

Loki is a dragon companion for **Raspberry Pi** with a **3.5" RPi Display (480x320 TFT LCD, ILI9486 / XPT2046 touch)** and **Waveshare RS485 CAN HAT** pass-through. A Python runtime loads plugins, grows Loki from an egg through hatchling, juvenile, and adult stages, draws the dragon animation on the display, and serves a local web dashboard.

The repository also includes the C hardware layer (HAL modules and device drivers for SPI/I2C/UART/GPIO, TFT display, SD card, flash, EEPROM, RS-485/CAN pass-through, and Flipper Zero UART) and its build scripts.

## Hardware

| Item | Value |
|------|-------|
| Board | Raspberry Pi (with Waveshare RS485 CAN HAT pass-through) |
| Display | 3.5" RPi Display TFT LCD (ILI9486 / XPT2046 touch) |
| Resolution | 480x320 (RGB565 on `/dev/fb1`) |
| Display type in `config.toml` | `ili9486` |

Display settings live under `[ui.display]` and the animation size under `[dragon.animation]` in `config.toml`:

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

## Installation (Raspberry Pi)

Requires Raspberry Pi OS (Bookworm or newer) with Python 3.11+ (`tomllib` is in the standard library).

### 1. Enable SPI, I2C, and UART

```bash
sudo raspi-config
```

Under **Interface Options**:
- Enable **SPI** (required for the 3.5" ILI9486 TFT LCD and MCP2515 CAN controller).
- Enable **I2C** (if using an EEPROM or I2C sensors).
- Enable **Serial Port** hardware and disable the serial login shell (if connecting a Flipper Zero or RS-485 HAT on `/dev/serial0`).

Reboot after enabling interfaces:

```bash
sudo reboot
```

### 2. Install system packages and copy or clone Loki

You can drag and drop the `Loki` folder onto your Raspberry Pi (for example into `/opt/loki`), or clone it directly:

```bash
sudo apt update
sudo apt install -y git python3-venv python3-pil
sudo git clone https://github.com/Fomorianshifter/Loki.git /opt/loki
sudo chown -R "$USER:$USER" /opt/loki
cd /opt/loki
```

### 3. Create the virtual environment and install dependencies

```bash
python3 -m venv /opt/loki/.venv
/opt/loki/.venv/bin/pip install --upgrade pip
/opt/loki/.venv/bin/pip install -r requirements.txt
```

`requirements.txt` installs Pillow for the framebuffer renderer and dragon animation. Without Pillow, Loki still starts the web UI and non-display plugins, and display rendering falls back safely.

### 4. Create state and log directories

```bash
sudo mkdir -p /var/lib/loki /var/log/loki /etc/loki/conf.d
sudo chown -R "$USER:$USER" /var/lib/loki /var/log/loki /etc/loki
```

### 5. Run manually or install as a systemd service

Test a manual run first:

```bash
/opt/loki/.venv/bin/python3 /opt/loki/main.py
```

To run Loki automatically at boot with `systemd`:

```bash
sudo cp /opt/loki/loki.service /etc/systemd/system/loki.service
sudo systemctl daemon-reload
sudo systemctl enable --now loki.service
sudo systemctl status loki.service
```

Verify the local dashboard API is responding:

```bash
curl -s http://127.0.0.1:8082/api/status
```

### Local development & tests

```bash
git clone https://github.com/Fomorianshifter/Loki.git
cd Loki
python3 -m pip install -r requirements.txt
python3 -m unittest discover -s tests
python3 main.py
```

## CLI commands

| Task | Command |
|------|---------|
| Run Loki manually | `/opt/loki/.venv/bin/python3 /opt/loki/main.py` |
| Run with a custom config | `LOKI_CONFIG_PATH=/etc/loki/config.toml /opt/loki/.venv/bin/python3 /opt/loki/main.py` |
| Start / stop / restart service | `sudo systemctl start|stop|restart loki.service` |
| View live service logs | `sudo journalctl -u loki.service -f` |
| Check dashboard status API | `curl -s http://127.0.0.1:8082/api/status` |
| Check dragon growth status | `python3 -m dragon.demo --status` |
| Feed / play / talk / rest (CLI) | `python3 -m dragon.demo --care feed play talk rest` |
| Export dragon PNG / animated GIF | `python3 -m dragon.demo --png loki.png --gif loki.gif` |
| Regenerate C headers from `config.toml` | `python3 tools/gen_config.py` |
| Build C firmware (debug / release) | `make` / `make DEBUG=0` |
| Run Raspberry Pi diagnostics | `bash diagnose.sh` |
| Run unit test suite | `python3 -m unittest discover -s tests` |

## Runtime

`main.py` is the entry point:

1. Loads `config.toml` (or the file named by `LOKI_CONFIG_PATH`).
2. Starts the web UI when `[ui.web].enabled` is true.
3. Discovers plugin modules in `plugins/` and in the `custom_plugins` directory from `[main]`.
4. Creates a plugin instance for each module that defines a `Plugin` class, unless that plugin is set to `enabled = false`.
5. Opens the display, falling back to a no-op terminal display when the framebuffer is missing or not permitted.
6. Calls `on_start`, then repeatedly collects each plugin's `state` into the shared state used by `/api/status` and calls `on_tick`.
7. On shutdown, calls `on_stop`, closes the display, and stops the web UI.

## Dragon egg, leveling, care, and animation

The dragon lives in `dragon/` and is driven by the `loki_animation` plugin (`plugins/loki_animation.py`).

- **Stages:** Loki starts as an egg (level 0) and grows to hatchling (level 1), juvenile (level 2), and adult (level 3). Default XP thresholds are 5, 25, and 75.
- **Care:** interactions are `care`, `talk`, `play`, `feed`, and `rest`. Each awards XP and mood. `feed` lowers hunger, `play` spends energy, and `rest` restores energy.
- **Mood:** `happy`, `content`, `sleepy`, or `grumpy`, based on the mood score. Hunger, energy, and mood slowly decay while Loki is left alone.
- **Persistence:** state is saved to the `state_path` in `[dragon]` (`/var/lib/loki/dragon_state.json`).
- **Animation:** `dragon/animation.py` draws asset-free Pillow frames for the current stage and mood. The plugin renders them in a background thread at the configured FPS and sends them to the display when a framebuffer is available.

Other code can award XP by calling `plugin.interact("talk")` (or `care`, `play`, `feed`, `rest`) on the `loki_animation` plugin instance.

Preview the dragon without hardware:

```bash
python3 -m dragon.demo --status
python3 -m dragon.demo --care talk --gif loki.gif
```

See [`DRAGON_SETUP.md`](DRAGON_SETUP.md) for the dragon configuration reference.

## Plugins

Plugins are Python files. Built-in plugins are in `plugins/`:

- `plugins/loki_animation.py`: dragon growth, state, and animation.
- `plugins/display-password.py`: Pwnagotchi-style plugin that shows cracked network passwords on the display.
- `plugins/ai_brain.py`: A2C actor-critic brain that picks scan/channel-hop/focus/idle/cooldown actions from telemetry and shows a badge + policy card on the shared screen.
- `plugins/capture_engines.py`: supervises and auto-starts the capture engines (bettercap, hcxdumptool, kismet, wifite, airgeddon, marauder, gps, hcxtools, hashcat, wpa-sec, onlinehashcrack, wigle, webgpsmap).

A plugin module is loaded when it defines a `Plugin` class. File names may contain hyphens, such as `display-password.py`. Extra plugins can be dropped into the directory set by `custom_plugins` under `[main]` in `config.toml`; a custom plugin can set `PLUGIN_NAME` to choose its name. Enable or disable a plugin with `[plugins.<name>] enabled = true|false`.

## Web UI dashboard

The web UI is served by `web_ui.py`. By default it listens on loopback at `http://127.0.0.1:8082`, as set by `address` and `port` under `[ui.web]`.

| Path | Purpose |
|------|---------|
| `/` | Dashboard from `templates/index.html` |
| `/api/status` | JSON status used by the dashboard |
| `/config` | CSRF-protected editor for `config.toml` (secrets are hidden) |

The dashboard shows:

- **Companion:** stage, level, mood, hunger, water, and an XP progress bar
- **System:** CPU temperature, CPU load, and RAM
- **Plugins:** the plugins reported in the shared state
- **Logs:** a log panel

`/api/status` returns `stage`, `level`, `xp`, `xp_next`, `mood`, `hunger`, `water`, `cpu_temp`, `cpu_load`, `ram`, `ram_pct`, and `plugins`. The dashboard refreshes it every two seconds.

To reach the UI from another computer over USB, use the same USB-network addresses as a typical Pwnagotchi setup: Loki is `10.0.0.2` and the computer is `10.0.0.1`. Set `address = "10.0.0.2"` under `[ui.web]`, install the included systemd-networkd profile once, then restart networking:

```bash
sudo install -D -m 644 network/loki-usb0.network /etc/systemd/network/10-loki-usb0.network
sudo systemctl enable --now systemd-networkd
sudo systemctl restart systemd-networkd
```

Give the computer's USB Ethernet interface the static address `10.0.0.1/24` and open `http://10.0.0.2:8082`:

```bash
sudo ip address replace 10.0.0.1/24 dev <usb-interface>
sudo ip link set <usb-interface> up
```

The UI accepts connections only from loopback or that USB subnet. If the configured USB address is not assigned to a local interface, Loki logs a warning and serves the UI on `127.0.0.1` instead. After saving changes in the editor, restart Loki to apply them.

Configure the WPA-SEC plugin key outside the repository:

```bash
export LOKI_WPA_SEC_API_KEY="your-key"
python3 main.py
```

## Configuration

`config.toml` is the single master configuration:

- `[main]`, `[main.auth]`, `[main.network]`, `[main.plugins]`: runtime and plugin settings, including `custom_plugins`
- `[ui]`, `[ui.web]`, `[ui.display]`: interface, web UI, and display settings
- `[dragon]`, `[dragon.animation]`: dragon state and animation size
- `[plugins.loki_animation]`, `[plugins.display]`: plugin and framebuffer settings
- `[build.board]`, `[build.pinout]`: build-time C settings

The C headers are generated from the `[build.*]` sections:

```bash
python3 tools/gen_config.py
```

This writes `board_config.h`, `pinout.h`, and `config.h`.

## Capture engines

`plugins/capture_engines.py` supervises the capture toolchain and starts every
installed engine automatically at boot (set `[plugins.capture_engines] enabled = true`
and `auto_start = true`):

- **Daemons:** bettercap, hcxdumptool, kismet, wifite, airgeddon, marauder, gps
  (auto-restarted with backoff while `restart = true`).
- **Periodic:** hcxtools (converts captures to hashcat `.22000`) and hashcat.
- **Built-in helpers:** wpa-sec, onlinehashcrack, wigle, webgpsmap.

Any engine whose binary is missing shows as `missing` in the engine panel, the
bottom status bar (`CAP 0 run/13 | 9 missing`) and
`/api/status["capture_engines"]`, and the rest keep running. On the Pi:

```bash
bash tools/install_capture_engines.sh   # apt-installs the engines + clones wifite2/airgeddon
sudo systemctl restart loki
```

Set the monitor-capable interface in `[plugins.capture_engines] iface` and the
optional keys/email under `[plugins.capture_engines.engines.*]`.

## A2C AI brain (Pwnagotchi-style adaptive loop)

Loki includes a local actor-critic plugin at `plugins/ai_brain.py` that runs
a lightweight A2C loop (softmax policy + linear value baseline, stdlib only).

1. Enable telemetry and the AI brain in `config.toml`:
   - `[plugins.bettercap].enabled = true`
   - `[plugins.ai_brain].enabled = true` and `.learning = true`
2. Start Loki normally with `python3 main.py`.
3. Training state is saved atomically to `~/.local/share/loki/a2c_state.json`
   every `save_every_steps` decisions (and on shutdown), and reloaded on start.
4. Inference only: `[plugins.ai_brain].learning = false`.
   Deterministic argmax: `[plugins.ai_brain].deterministic = true`.
5. Tuning keys: `decision_interval`, `gamma`, `actor_lr`, `critic_lr`,
   `temperature`, `entropy_beta`, `epsilon`, `seed`, `reward_clip`,
   `advantage_clip`, `max_update`, `weight_limit`.

The brain reads `shared_state["bettercap"]` (AP/client counts, error count,
last HTTP status) and falls back to `shared_state["capture_engines"]["summary"]`
(failed/error engine count) when Bettercap is absent. It publishes
`shared_state["ai_brain"]` with the current action, action probabilities,
confidence, reward, value, step count and observation deltas, exposed as
`/api/status["ai_brain"]`.

On the shared screen it draws a one-line badge (`AI I scan 64% r+0.12`, `I`
inference / `L` learning) via `show_overlay`, plus a full policy-bar card
renderer at `render_priority` (default 4, so the capture panel and dragon keep
the frame unless they return nothing). Set `panel = false` or
`show_overlay = false` to turn either off.

## Updating Loki on the Raspberry Pi

`update.sh` pulls the latest code, refreshes `requirements.txt` if it changed,
reinstalls `loki.service` if the unit changed, and restarts the service:

```bash
ssh loki@loki.local
cd /opt/loki && ./update.sh
```

Set `LOKI_DIR` if the clone lives somewhere other than `/opt/loki`, and
`LOKI_SERVICE` to target a different systemd unit.

## Building the C firmware

```bash
make            # debug build in build/debug/loki_app
make DEBUG=0    # release build in build/release/loki_app
make clean
```

On Windows, use `build.ps1` or `build.bat`. See [`BUILD.md`](BUILD.md) and [`BUILD_WINDOWS.md`](BUILD_WINDOWS.md).

## Repository layout

```text
Loki/
├── main.py               # Python runtime entry point
├── web_ui.py             # web dashboard, status API, and config editor
├── templates/index.html  # dashboard page
├── display.py            # framebuffer display wrapper
├── dragon/               # dragon state, leveling, and animation
├── plugins/              # Python plugins
├── tests/                # Python unit tests
├── config.toml           # master configuration
├── loki.service          # systemd service unit
├── tools/gen_config.py   # generates C headers from config.toml
├── main.c, system.c      # C entry point and system lifecycle
├── loki_life.c           # C life-cycle system
├── gpio/spi/i2c/uart/pwm # C hardware abstraction modules
├── *_driver.c            # C device drivers
└── Makefile
```

## Documentation

- [`DRAGON_SETUP.md`](DRAGON_SETUP.md): dragon growth system and configuration
- [`BUILD.md`](BUILD.md): build details
- [`BUILD_WINDOWS.md`](BUILD_WINDOWS.md): Windows builds
- [`DEPLOYMENT.md`](DEPLOYMENT.md): cross-compile, deploy to a Raspberry Pi, and run Loki as a systemd service
- [`CONTRIBUTING.md`](CONTRIBUTING.md): contributing guidelines

## License

MIT License. See [`LICENSE`](LICENSE).
