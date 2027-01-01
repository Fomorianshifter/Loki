# Loki Deployment Guide

How to get the C firmware onto a Raspberry Pi. The Python runtime has its own
git-based install in the [README](README.md#install-on-the-raspberry-pi); this
guide covers cross-compiling and copying the C binary.

## Target

| Item | Value |
|------|-------|
| Hardware | Raspberry Pi (ARMv7 / aarch64), Waveshare RS485 CAN HAT |
| OS | Raspberry Pi OS (Bookworm or newer) |
| Compiler | `arm-linux-gnueabihf-gcc` (armhf) or `aarch64-linux-gnu-gcc` (64-bit) |
| Output | `build/debug/loki_app` or `build/release/loki_app` |

## 1. Cross-compiler

```bash
sudo apt install -y gcc-arm-linux-gnueabihf   # Debian/Ubuntu host
arm-linux-gnueabihf-gcc --version
```

The Makefile picks `arm-linux-gnueabihf-gcc` automatically when it is on PATH.
Otherwise it falls back to `gcc`, or set `CC` explicitly:

```bash
make CC=aarch64-linux-gnu-gcc DEBUG=0
```

## 2. Build

```bash
make clean
make DEBUG=0          # release: build/release/loki_app
```

`make DEBUG=1` (the default) builds `build/debug/loki_app` with symbols and
debug logging. See [BUILD.md](BUILD.md) for compiler flags and logging.

## 3. Copy to the Pi

```bash
scp build/release/loki_app pi@raspberrypi.local:/home/pi/loki_app
scp build/release/loki_app loki@loki:/opt/loki/core/loki
```

The Python-side updater on the Pi repo (`loki@loki`, `/opt/loki`) is separate:
`./update.sh` there pulls the Python code and restarts `loki.service`; it does
not rebuild the C binary.

## 4. Run on the Pi

```bash
chmod +x /opt/loki/core/loki
sudo /opt/loki/core/loki
```

`sudo` is needed for GPIO, SPI and I2C access. The Python runtime is what the
systemd unit runs:

```bash
sudo systemctl restart loki.service
sudo journalctl -u loki.service -n 50
```

## 5. Verify

```bash
curl -s http://127.0.0.1:8082/api/status
```

Expect JSON with `stage`, `level`, `mood`, `cpu_temp`, `plugins`, and (when
enabled) `a2c_brain` and `capture_engines`. On the display you should see the
dragon and the bottom status bar.

## Windows one-shot build + copy

```powershell
.\build.ps1 -Mode release -Install -HostName raspberrypi.local -User pi
# or
build.bat release raspberrypi.local pi --install
```

See [BUILD_WINDOWS.md](BUILD_WINDOWS.md) for toolchain setup on Windows.

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `make: not recognized` on Windows | Use `build.ps1` / `build.bat`, or run `make` in WSL |
| `cannot find -lgpiod` | Install `libgpiod-dev` or build without `HAVE_LIBGPIOD=1` |
| `Permission denied` on `/dev/fb1` | Run with `sudo`, or set `[plugins.display] window = true` |
| Framebuffer missing | Check `[plugins.display] framebuffer_path` (default `/dev/fb1`) |
| Service exits at boot | `sudo journalctl -u loki.service -n 50`, check the path in `loki.service` (`/opt/loki`) |
| Pi web UI unreachable | Check `address` under `[ui.web]`; loopback listens on `127.0.0.1:8082` |
| SSH hangs during banner exchange | Power-cycle the Pi or `sudo systemctl restart ssh` from a console |

## Related

- [README.md](README.md) — Python runtime, plugins, CLI commands
- [BUILD.md](BUILD.md) — Makefile, logging, memory, retry, Doxygen
- [CONTRIBUTING.md](CONTRIBUTING.md) — code standards
- [RASPBERRY_PI_UART_SETUP.md](RASPBERRY_PI_UART_SETUP.md) — UART + RS-485 wiring
