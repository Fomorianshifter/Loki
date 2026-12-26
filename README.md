# Loki

Loki is a dragon companion that runs on a **Raspberry Pi Zero 2W** with a **Waveshare 2.13" V4 e-Paper** display (250x122). A Python runtime loads plugins, grows the dragon from an egg through hatchling, juvenile, and adult stages, draws the dragon animation on the e-Paper, and serves a local web dashboard.

The repository also contains the C hardware layer (HAL modules and device drivers for the display, SD card, flash, EEPROM, and a Flipper Zero over UART) and the scripts used to build it.

## Hardware

| Item | Value |
|------|-------|
| Board | Raspberry Pi Zero 2W |
| Display | Waveshare 2.13" V4 e-Paper |
| Resolution | 250x122 |
| Display type in `config.toml` | `waveshare213inb_v4` |

Display settings live under `[ui.display]` and the animation size under `[dragon.animation]` in `config.toml`:

```toml
[ui.display]
enabled = true
rotation = 90
type = "waveshare213inb_v4"
backend = "spi"
width = 250
height = 122

[dragon.animation]
width = 250
height = 122
fps = 10
```

## Quick start

Use Python 3.11 or newer (the web UI reads `config.toml` with `tomllib`).

```bash
git clone https://github.com/Beaucephus710/Loki.git
cd Loki
python3 -m pip install -r requirements.txt
python3 main.py
```

`requirements.txt` installs Pillow, which the framebuffer renderer and dragon animation use. On Raspberry Pi OS, `sudo apt install python3-pil` works as well. Without Pillow, Loki still starts the web UI and plugins that do not draw, and display rendering falls back safely.

Run the test suite with:

```bash
python3 -m unittest discover -s tests
```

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
- **Persistence:** state is saved to the `state_path` in `[dragon]` (currently `/var/lib/loki/dragon_state.json`).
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
