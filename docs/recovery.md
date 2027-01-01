# White-screen recovery

A Pi TFT with the backlight on but no frame written to /dev/fb0 shows a plain
white screen. Loki now guards against that in four layers, all in
`loki_recovery.py` (imported by `main.py`):

| Layer | What you see on the TFT | When |
| --- | --- | --- |
| Boot splash | `LOKI` + `booting... 0:12 - starting plugins` + crawling bar | Immediately after the display opens, until the first real UI frame |
| Error frame | Red `LOKI CRASHED` header, the exception, last traceback frames, recovery commands | An uncaught crash in `main()`, or a UI that keeps failing to compose/write for 2 s |
| No-frame frame | Red `NO SCREEN FRAME` header | 25 s pass and no frame was ever shown |
| Safe mode | Amber `LOKI SAFE MODE` screen with last error, config status, IP, crash count, exit command | Crash limit reached (3 consecutive crash boots) or safe mode requested |

The screen is repainted every second by the guard, so it never freezes
white while the process is alive.

## Running main.py by hand (including with sudo)

`sudo python3 main.py` now behaves like the venv service run:

* **Pillow missing for that Python** - `main.py` finds the project
  `.venv/bin/python3` (or `.venv/Scripts/python.exe` on Windows) and
  re-execs into it once (`LOKI_REEXEC=1` keeps that from looping). This is
  the usual `sudo python3 main.py` case on the Pi: the system python has no
  Pillow, the `.venv` does.
* **No Pillow anywhere** - before plugins start, `main.py` raises
  "Pillow is not installed for <python> - run .venv/bin/python3 main.py"; the
  guard paints that on the TFT. `loki_recovery.py` also has a Pillow-free
  5x7 bitmap fallback (raw RGB24 -> `LokiDisplay.draw_raw_rgb`) for the boot
  splash, crash frame and safe-mode frame, so the TFT never stays white even
  when `import PIL` fails. `LokiUI.render()` reports the missing Pillow in
  `last_error` and the render watch shows it after 2 s.
* **State under sudo** - when run as root via `sudo`, `main.py` redirects
  `HOME` to the invoking user's home (unless `LOKI_STATE_DIR` /
  `XDG_DATA_HOME` is set), so the game/brain state stays the same as the
  service user's; files created under the state dir are chowned back to
  `SUDO_UID`/`SUDO_GID` when the run exits.
* **Service also running** - stop it first (`sudo systemctl stop
  loki.service`), run `sudo python3 main.py` (or `sudo /opt/loki/.venv/bin/python3 main.py`),
  then `sudo systemctl start loki.service`. Two instances share the
  framebuffer and the second logs a port-8082 warning; it is not the way to
  view the TFT.

`python3 tools/diagnose_white.py` reports the launch interpreter, whether
`.venv` exists (and has Pillow), and a WARN when you run it as sudo with
root's `HOME` - the `fix:` line names the venv command.

## State files

Default directory: `$LOKI_STATE_DIR`, else `$XDG_DATA_HOME/loki`, else
`~/.local/share/loki` (the service runs as root, so on the Pi that is
`/root/.local/share/loki`; the recovery script searches both).

| File | Meaning |
| --- | --- |
| `boot.json` | Boot guard: `boots`, `failures` (consecutive crash boots), `healthy`, `last_good_at`, last error |
| `safe_mode.json` | Present while safe mode is armed (`reason`: `auto`, `manual`, `env`, `cli`; `error`) |
| `last_error.json` | Latest crash / render error report (`source`, `error`, `frames`, `traceback`) |
| `recovery.log` | One line per recorded error |
| `config-backups/` | Broken `config.toml` copies kept by the recovery script |

## The rules

* A boot becomes **healthy** after the UI has shown real frames for
  `LOKI_HEALTHY_AFTER` seconds (default 20) - the crash counter resets.
* Every uncaught crash in `main()` paints an error frame, writes
  `last_error.json` and increments `failures`. A clean exit (Ctrl+C) resets it.
* After `LOKI_MAX_FAILURES` (default 3) consecutive crash boots,
  `safe_mode.json` is written and the **next boot enters safe mode**: no
  plugins, no web UI, no dragon - just the diagnostic frame, repainted every
  second. Config, plugin state and dragon state are untouched.
* Removing `safe_mode.json` (the recovery script's `--exit-safe`) lets the
  same process resume a normal boot; the recovery script also restarts
  `loki.service` after clearing the flag.

## Recovery commands

Run over SSH on the Pi (or from a checkout):

```bash
python3 tools/diagnose_white.py               # read-only checklist of everything a frame needs
sudo bash scripts/loki-recover.sh             # diagnose + repair + clear safe mode + restart + verify
sudo bash scripts/loki-recover.sh --check     # read-only report; exit 1 if anything is wrong
sudo bash scripts/loki-recover.sh --safe      # arm safe mode + restart (diagnostic screen)
sudo bash scripts/loki-recover.sh --exit-safe # leave safe mode, reset crash counter, restart
sudo bash scripts/loki-recover.sh --logs      # last_error.json + recovery.log + journal tail
sudo bash scripts/loki-recover.sh --screen "message"   # paint a message on the TFT now
sudo bash scripts/loki-recover.sh --screen-last        # paint the last error frame now
sudo bash scripts/loki-recover.sh --reset-state        # move guard files aside (boot.json, safe_mode.json, last_error.json)
sudo bash scripts/loki-recover.sh --no-restart         # do everything except systemctl restart
```

`tools/loki_recover.sh` is a short alias for `scripts/loki-recover.sh` (same flags).

What the default repair run does, in order:

1. **Config** - parses `config.toml` with `tomllib`. If it is broken (or missing),
   the broken copy is saved to `<state>/config-backups/broken-config.toml.<stamp>.bak`
   and the newest valid backup in `config-backups/config.toml.*.bak`, then
   `git show HEAD:config.toml`, then `config.example.toml` is restored. API keys in
   the broken file stay in the backup.
2. **Python** - prefers `/opt/loki/.venv/bin/python3`, else `python3`/`python`.
   Checks `tomllib` (Python 3.11+), Pillow (pip-installs `requirements.txt`
   when missing) and compiles `main.py`, `loki_ui.py`, `display.py`, `web_ui.py`,
   `loki_recovery.py`.
3. **Guard** - prints safe mode, the crash streak and the last error.
4. **Repair** - when checks pass: removes `safe_mode.json` and resets the crash
   counter (`--safe` arms safe mode instead; problems block the clearing).
5. **Restart** - `systemctl restart loki.service` (skipped with `--no-restart` or
   when systemd is not available), waits `LOKI_WAIT_SECONDS` (default 5), checks the
   unit is active, prints the journal tail, and flags a crash report written
   right after the restart. If the unit cannot start it paints the reason on
   the TFT so the panel is not left white.

Exit codes: `0` healthy/recovered, `1` a problem remains, `2` usage error.

## diagnose_white.py

`tools/diagnose_white.py` is a read-only checklist: config parse, Python >= 3.11,
Pillow, core-module syntax, display settings, framebuffer candidates
(`/dev/fb0`, `/dev/fb1`, `LOKI_FRAMEBUFFER`, or `[plugins.display] framebuffer_path`),
sysfs size/bpp/blank state, `loki.service` state and recent journal errors,
safe mode flag, crash streak and last error. Each line is PASS / WARN / FAIL /
INFO with a `fix:` line; `--json` prints the same report as JSON
(`checks[].{id,level,title,detail,fix}`, `fail`, `warn`, `ok`, `verdict`).
Exit 0 = no FAIL, 1 = at least one FAIL. Flags: `--config PATH`,
`--state-dir DIR`, `--service NAME`, `--no-service`.

## Environment variables and flags

| Variable / flag | Default | Effect |
| --- | --- | --- |
| `LOKI_STATE_DIR` | `~/.local/share/loki` | Where boot.json / safe_mode.json / last_error.json live |
| `LOKI_SAFE_MODE=1` / `--safe-mode` | off | Force safe mode for this boot (flag file written) |
| `LOKI_NO_SAFE_MODE=1` / `--no-safe-mode` | off | Skip safe mode even when the flag file exists |
| `LOKI_MAX_FAILURES` / `--max-failures N` | 3 | Consecutive crash boots before safe mode arms |
| `LOKI_HEALTHY_AFTER` / `--healthy-after SEC` | 20 | Shown-frame seconds after which a boot counts as healthy |
| `LOKI_SAFE_MODE_SECONDS` | unlimited | Safe-mode loop time limit (used by tests) |
| `LOKI_SAFE_MODE_POLL` / `LOKI_SAFE_MODE_REPAINT` | 0.25 / 1.0 | Safe-mode flag poll and repaint interval (seconds) |
| `LOKI_RENDER_FAIL_GRACE` | 2.0 | Seconds a render error must persist before the error frame |
| `LOKI_FIRST_FRAME_TIMEOUT` | 25.0 | Seconds without any shown frame before the no-frame error |
| `LOKI_ERROR_FRAME_INTERVAL` | 5.0 | Minimum seconds between repainted error frames |
| `LOKI_PYTHON` | auto | Interpreter used by `scripts/loki-recover.sh` |
| `LOKI_WAIT_SECONDS` | 5 | Wait after `systemctl restart` before verifying |
| `LOKI_FRAMEBUFFER` | unset | Framebuffer path tried before /dev/fb0 (also honoured by `display.py`) |

## How main.py wires it

`main()` is wrapped with `@loki_recovery.guarded_main`: the wrapper counts the boot,
runs safe mode instead of `main()` when armed, paints the crash frame and re-raises on
failure. Inside the loop, `loki_recovery.display_ready(display, config, config_path=...)`
starts the boot splash right after `init_display()`, and
`loki_recovery.watch_render(ui, rendered)` runs after every `ui.render()`: a
successful frame stops the splash and marks the boot healthy; sustained
failures paint the error frame and record the reason in `last_error.json`.

## Typical white-screen session

```bash
ssh loki@loki
cd /opt/loki
python3 tools/diagnose_white.py            # see the FAIL line and its fix
sudo bash scripts/loki-recover.sh          # repair + restart; it paints or logs the reason
sudo journalctl -u loki.service -n 60 --no-pager   # if it still is not right
sudo bash scripts/loki-recover.sh --safe   # boot a stable diagnostic screen instead
```
