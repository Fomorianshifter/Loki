# Loki setup guide — one command after clone

This is the in-depth install guide for Loki: the dragon companion for a
Raspberry Pi with a 3.5" ILI9486 480×320 TFT display that also runs a
Pwnagotchi-style Wi-Fi capture stack, a BadUSB Ducky Script runner, a Flipper
Zero companion and an A2C "brain" you can watch on the screen and in the web
dashboard.

Everything optional is installed by one command from the repo root:

```bash
./loki-setup            # or: bash loki-setup
```

It is idempotent — re-run it any time; anything already installed is skipped.
It runs on Raspberry Pi OS / Debian / Kali (any apt-based Linux) and degrades
gracefully everywhere else (no apt, no systemd, Windows/Mac preview).

> **White TFT after install?** Run ``sudo bash scripts/loki-recover.sh`` and
> then ``LOKI_SAFE_MODE=1 sudo systemctl restart loki``. See
> [White screen after install](#11-white-screen-after-install).

> **Game first.** A fresh clone is Loki the game (themes, dragon, companions)
> plus the passive Krawl honeypot — no capture tools. `./loki-setup --game-only`
> installs just what the game screen needs (`dirs`, `venv`, `config`, `service`,
> `verify` — no base-apt, engine, BadUSB or Krawl downloads; its unit comments
> out boot-time engine provisioning). `./loki-setup tools` adds the capture
> engines later (`engines` + `verify`), and `./loki-setup krawl` the optional
> Krawl honeypot deploy. `./loki-setup --list` prints the nine steps and the
> `tools` command.
>
> **Liability.** The tools are installed by you, on your own machine. Use them
> only on networks and devices you own or have written permission to test. The
> author is not responsible for anything that happens after install. See
> [LICENSE](../LICENSE), [NOTICE.md](../NOTICE.md), [docs/LEGAL.md](LEGAL.md),
> [docs/CASELAW.md](CASELAW.md) and [docs/KRAWL.md](KRAWL.md).

---

## Contents

1. [Before you start](#1-before-you-start)
2. [Quick start on the Pi](#2-quick-start-on-the-pi)
3. [What the command does — the nine steps](#3-what-the-command-does--the-nine-steps)
4. [Flags and environment variables](#4-flags-and-environment-variables)
5. [The capture engines (16)](#5-the-capture-engines-16)
6. [config.toml: validated, atomic copy](#6-configtoml-validated-atomic-copy)
7. [BadUSB: gadget mode + payloads](#7-badusb-gadget-mode--payloads)
8. [Krawl honeypot (optional)](#8-krawl-honeypot-optional)
9. [After install: service, updates, logs](#9-after-install-service-updates-logs)
10. [Verify the install](#10-verify-the-install)
11. [White screen after install](#11-white-screen-after-install)
12. [Without hardware (Windows / Mac / Linux preview)](#12-without-hardware-windows--mac--linux-preview)
13. [Doing it by hand](#13-doing-it-by-hand-what-loki-setup-automates)
14. [Where things live](#14-where-things-live)
15. [FAQ](#15-faq)
16. [Flipper Zero companion](#16-flipper-zero-companion)

---

## 1. Before you start

| You need | Why |
|---|---|
| Raspberry Pi 4 (or Zero 2 W), 64-bit Raspberry Pi OS **Bookworm** or newer (Debian 13 *trixie* is what Loki is developed on) | `tomllib` needs Python 3.11+; the capture stack targets Debian |
| 3.5" ILI9486/XPT2046 TFT on SPI + Waveshare RS485 CAN HAT | the screen and the dragon |
| A monitor-mode Wi-Fi adapter on ``wlan1`` (or set ``[plugins.capture_engines] iface``) | the capture engines |
| Internet on the first run | apt / git / pip / the guarded Metasploit installer |
| Python 3.11+ (`python3` + `python3-venv`), `git` | Loki itself (the setup command installs them if apt has them) |

You do **not** need any API keys. Loki ships without keys, accounts, e-mail
addresses or MACs — the cloud helpers (`wpa_sec`, `onlinehashcrack`, `wigle`)
simply stay idle until you fill in your own values on your own machine: put
them in your own ``config.toml`` and keep that file out of git (a local branch
or an untracked copy). **Never commit your keys back to the repo.**

Everything the setup command installs is installed on *your* device, at your
request, by the tooling in this repository (`tools/install_capture_engines.sh`,
`tools/provision_engines.sh`). You are responsible for how you use it.

## 2. Quick start on the Pi

```bash
sudo apt update && sudo apt install -y git
sudo git clone https://github.com/Fomorianshifter/Loki.git /opt/loki
sudo chown -R "$USER:$USER" /opt/loki
cd /opt/loki
./loki-setup                # ~10–20 min on the first run; re-runs take seconds
```

No `chmod` needed if you run it as ``bash loki-setup``; the file is committed
executable, so ``./loki-setup`` works after a git clone.

Game-only first? `./loki-setup --game-only`, then `./loki-setup tools` when you
want the capture engines, `./loki-setup krawl` for the Krawl deployment, and
`./loki-setup badusb` for the BadUSB gadget. See the note at the top of this
guide.

Cloned somewhere else (``~/Loki``, ``/srv/loki`` …)? Run ``./loki-setup`` from
that checkout anyway — the service unit is rewritten to your path, and
`loki-setup`` is linked into ``/usr/local/bin`` so you can type `loki-setup`
from anywhere after that. Cloning to ``/opt/loki`` is still the simplest
choice and matches the stock ``loki.service``.

The first run ends with a table of every step, the `Next` block, and this
line — remember it:

```text
White TFT after install? Run: sudo bash scripts/loki-recover.sh  then: LOKI_SAFE_MODE=1 sudo systemctl restart loki
```

Useful variations:

```bash
./loki-setup --list                  # what the steps are
./loki-setup --dry-run               # print every command + write, change nothing
./loki-setup --with-krawl            # also install the optional Krawl honeypot
./loki-setup --no-msf                # skip the ~390 MiB Rapid7 Metasploit download
./loki-setup --skip badusb,base      # leave steps out
./loki-setup config engines          # run only the named steps
./loki-setup config                  # re-validate config.toml (repairs a truncated file)
./loki-setup config --config-source /path/to/good-config.toml
./loki-setup --force                 # redo what already looks done (recreate .venv, --force provision)
```

## 3. What the command does — the nine steps

Run in this order. Any step can be named on its own (``./loki-setup config``)
or skipped (``--skip dirs``).

| # | Step | What it does | Needs root? |
|---|------|--------------|-------------|
| 1 | ``dirs`` | Creates ``/var/lib/loki``, ``/var/log/loki``, ``/etc/loki/conf.d`` (from ``[main]`` in config.toml) and ``~/.local/share/loki/badusb/payloads`` | yes (`sudo`) |
| 2 | ``base`` | apt-installs the base packages that are missing: ``git python3-venv python3-pip python3-pil python3-tk curl ca-certificates gnupg iw`` (skips entirely when apt-get is absent or ``--no-apt``) | yes |
| 3 | ``venv`` | Creates ``.venv/`` and installs ``requirements.txt`` (Pillow, requests) plus `pyserial`, then proves ``import PIL, requests`` works. ``--force`` recreates the venv | no |
| 4 | ``config`` | Validates ``config.toml`` (TOML parse + required tables), writes atomically, keeps backups, repairs a truncated file from `git HEAD:config.toml`` or ``--config-source`` | no |
| 5 | ``engines`` | Runs ``tools/install_capture_engines.sh`` (full: apt, git, pip, source fallbacks, Marauder CLI, guarded Rapid7 Metasploit) and then ``tools/provision_engines.sh`` (stamp + preflight). ``--no-apt`` skips the first and passes ``--no-apt``; ``--no-msf`` passes ``LOKI_MSF_INSTALL=0`` / ``--no-msf``; ``--force`` passes ``--force`` | yes |
| 6 | ``badusb`` | Creates the user payload folder, adds ``dtoverlay=dwc2,dr_mode=peripheral`` to ``/boot/firmware/config.txt`` and ``modules-load=dwc2`` to ``/boot/firmware/cmdline.txt`` (once, with ``.loki.bak`` backups), runs ``scripts/setup_badusb_gadget.sh`` when configfs is available, reports bundled payloads | yes |
| 7 | ``krawl`` *(optional)* | Runs ``scripts/setup_krawl_pi.sh`` (Krawl honeypot beside Loki: Docker when available, else a native Python venv + ``loki-krawl.service``). Only runs with ``--with-krawl``, ``--all`` or ``./loki-setup krawl`` | asks for `sudo` itself |
| 8 | ``service`` | Renders ``loki.service`` with this checkout's path (substitutes ``/opt/loki``), installs it to ``/etc/systemd/system/loki.service``, `systemctl daemon-reload``, ``enable``, ``restart``, and links ``loki-setup`` into ``/usr/local/bin`` | yes |
| 9 | ``verify`` | Runs ``tools/engine_ids.py --check``, ``tools/preflight.py`` and ``tools/selfcheck.py -q`` and reports what failed | no |

Two shortcuts sit on top of the nine steps: `./loki-setup --game-only` runs
only `dirs`, `venv`, `config`, `service` and `verify` (the game screen, with no
capture tools), and `./loki-setup tools` runs `engines` then `verify` (install
the capture engines on demand later).

Step 5 can take a while on a fresh Pi (apt update, Kismet's own apt repo on
Debian 13, wifite2 + airgeddon clones, the Rapid7 Metasploit installer which
is ~390 MiB on arm64, and source-build fallbacks if apt had no candidate).
Interrupted? Just run ``./loki-setup`` again — every step is safe to re-run.

Every service start also runs the unit's two ``ExecStartPre`` steps
(`tools/provision_engines.sh --quiet``, `tools/preflight.py --quiet``), so a
pulled engine addition is installed/verified on the next restart even without
`loki-setup``.

## 4. Flags and environment variables

### Flags

| Flag | Meaning |
|---|---|
| ``--list`` | Print the steps and exit |
| ``--game-only`` | Game screen first: run only ``dirs``, ``venv``, ``config``, ``service`` and ``verify`` (no base-apt, engines, BadUSB or Krawl; the unit skips boot-time engine provisioning). Cannot be combined with ``--with-krawl`` / ``--all`` |
| ``--dry-run``, `-n` | Print every command and file write; execute nothing, write nothing |
| ``--skip STEP[,STEP]`` | Leave steps out (repeatable) |
| ``--all`` | Include optional steps (Krawl) |
| ``--with-krawl`` | Run the optional ``krawl`` step |
| ``--force``, `-f` | Redo work that looks done (recreate ``.venv``, pass ``--force`` to provision) |
| ``--no-apt`` | Skip apt-based work and pass ``--no-apt`` to ``provision_engines.sh`` |
| ``--no-msf`` | Skip the Rapid7 Metasploit installer |
| ``--no-sudo`` | Never call sudo (same as ``LOKI_NO_SUDO=1``) |
| ``--no-service`` | Do not install or (re)start the systemd unit (still links the command) |
| ``--no-link`` | Do not link ``loki-setup`` into the bin dir |
| ``--quiet``, `-q` | Less output (also passes ``--quiet`` to provision) |
| ``--config PATH`` | config.toml to validate/install (default ``<repo>/config.toml``) |
| ``--config-source PATH`` | Validated template to install over ``--config`` |
| ``--venv-dir DIR`` | Virtualenv directory (default ``<repo>/.venv``) |
| ``--unit-dir DIR`` | systemd unit directory (default ``/etc/systemd/system``) |
| ``--bin-dir DIR`` | Where the ``loki-setup`` link goes (default ``/usr/local/bin``) |
| ``--repo DIR`` | Loki checkout to set up (default: the checkout holding ``tools/loki_setup.py``) |
| ``--version`` / ``--help`` | Version / full help (includes the white-TFT recovery line) |
| ``STEP …`` | Positional step ids to run only those steps (``./loki-setup config engines``), or the command ``tools`` (``engines`` + ``verify``, install the capture engines on demand) |

### Environment

| Variable | Effect |
|---|---|
| ``LOKI_NO_SUDO=1`` | Never call sudo |
| ``LOKI_STATE_DIR`` | State dir (default ``~/.local/share/loki``); badusb payloads live in ``$LOKI_STATE_DIR/badusb/payloads`` |
| ``LOKI_SETUP_REPO`` | Repo dir (same as ``--repo``) |
| ``LOKI_SETUP_UNIT_DIR`` / ``LOKI_SETUP_BIN_DIR`` | Unit dir / bin dir (same as the flags) |
| ``LOKI_SETUP_SYSTEMD_DIR`` | Directory that proves systemd is running (default ``/run/systemd/system``; tests point it elsewhere) |
| ``LOKI_SETUP_SYSROOT`` | Prefix for system paths (`/var/lib/loki`, `/boot`, `/sys` …) — staged installs and tests |
| ``LOKI_SETUP_PYTHON`` / ``LOKI_PYTHON`` | Interpreter used to create the venv / to run the launcher |
| ``LOKI_MSF_TIMEOUT``, ``LOKI_MSF_INSTALL=0`` | Passed straight to the engine installers (Metasploit budget / kill switch) |

## 5. The capture engines (16)

The engine roster is `ENGINES` in ``plugins/capture_engines.py`` (16 engines: 8
daemons, 4 periodic, 4 helpers); its generated mirror ``tools/engine_ids.txt``
is what the installers, ``preflight.py`` and the web fix catalog read. ``python3 tools/engine_ids.py --list`` prints the
authoritative list and ``python3 tools/engine_ids.py --check`` proves the
manifest still agrees with the plugin.

**hcxdumptool is removed** from the roster — it is not installed and not
supervised any more; the 16 engines in the table are the full set. **The
mimikatz clone under ``/opt/loki/mimikatz`` now launches automatically on
boot**: the supervisor discovers the gentilkiwi/mimikatz clone in the checkout
(or any directory under ``/opt/loki``), runs its ``x64/mimikatz.exe`` through
``wine64``/``wine`` when present and shows it as the ``mimikatz clone`` row in
the tools list — no manual launch step.

| Engine | Binary | Mode | Where it comes from |
|---|---|---|---|
| ``bettercap`` | `bettercap` | daemon | apt, else ``go install`` / GitHub release zip; loads caplets from the bundled ``caplets/`` folder (CAPSPATH; guide ``caplets/LOKI.md``) |
| ``kismet`` | `kismet` | daemon | apt, else Kismet's own apt repo on Debian 13, else source build |
| ``wifite2`` | ``wifite`` + ``wifite2`` | daemon | apt ``wifite`` (the wifite2 line on Debian 13), else ``kimocoder/wifite2`` git clone in ``/opt`` with a launcher wrapper in ``/usr/local/bin/wifite2``, else pip |
| ``airgeddon`` | ``airgeddon`` / ``airgeddon.sh`` | daemon | git clone in ``/opt`` linked to ``/usr/local/bin`` |
| ``airodump`` | `airodump-ng` | daemon | apt package ``aircrack-ng``, else source build |
| ``metasploit`` | `msfconsole` | daemon | ``metasploit-framework`` via apt where packaged (Kali), else Rapid7's guarded ``msfupdate.erb`` installer (needs `gnupg`, `curl`/`wget`, ``apt-get``) |
| ``mimikatz`` | ``mimikatz`` / ``mimikatz.exe`` / ``pypykatz`` | periodic | A git clone of gentilkiwi/mimikatz in the checkout (``/opt/loki/mimikatz``) is discovered at runtime: its ``x64/mimikatz.exe`` (or ``Win32/``) runs through ``wine64``/``wine`` when present and shows as a ``mimikatz clone`` row in the tools list; a source-only clone falls through. Kali apt ``mimikatz`` when offered, else ``pip install --user pypykatz`` (the pure-Python parser). It reads LSASS minidumps and SAM+SYSTEM hives dropped in ``<run_dir>/loot`` and appends ``account:secret`` pairs to ``handshakes/mimikatz.potfile``; without a binary the stand-in reports how many loot items are waiting |
| ``marauder`` | `marauder` | daemon (hardware) | ESP32 firmware on the Flipper devboard — not an apt package; the installer drops the host ``marauder`` CLI (`tools/marauder_cli.py``) and the ESP32Marauder repo; flash the `.bin` with esptool |
| ``gps`` | `gpspipe` | daemon | apt ``gpsd`` ``gpsd-clients`` |
| ``hcxtools`` | `hcxpcapngtool` | periodic | apt ``hcxtools``, else source |
| ``hashcat`` | `hashcat` | periodic | apt, else source build |
| ``wpa_sec`` | — (built-in helper) | helper | cloud-optional: set your wpa-sec key in ``config.toml`` |
| ``onlinehashcrack`` | — (built-in helper) | helper | cloud-optional: set your e-mail in ``config.toml`` |
| ``webgpsmap`` | — (built-in helper) | helper | local map helper |
| ``wigle`` | — (built-in helper) | helper | cloud-optional: set your Wigle key in ``config.toml`` |
| ``h4x_tools`` | ``h4x-tools`` / ``h4xtools.py`` | periodic | git clone of vil/H4X-Tools in ``/opt/loki/h4x-tools`` (or the checkout's ``h4x-tools/``) + ``.venv`` and ``requirements.txt``; the installer clones it and writes the ``h4x-tools`` wrapper — see [docs/H4X_TOOLS.md](H4X_TOOLS.md) |

Until a binary exists its slot runs a Python stand-in, so Loki (and the A2C
brain reward) still works — a missing tool never blocks boot. Engines whose
binary is missing show as ``missing`` / ``degraded`` in the panel, the tools
page and ``/api/status["capture_engines"]``. Metasploit's Python stand-in says
`not msfconsole`.

Extra pip modules installed by the engine installers for the plugins:
`qrcode dpkt requests pyserial` (the venv step adds `pyserial` too).

## 6. config.toml: validated, atomic copy

The `config` step can never leave a truncated file behind — a half-written
config.toml used to make ``main.py`` fail on `tomllib.load` at boot (the
"white screen" case). It works like this:

1. **Validate the candidate first** with `tomllib`: it must parse, and must
   contain ``[main]``, ``[ui]``, ``[plugins.display]`` and ``[plugins.a2c_brain]``;
   ``[plugins.display] scene`` must be one of ``theme / dragon / both / rotate``,
   `rotate_seconds` numeric, `reward_clip` a positive number, `pages` a list.
   (Same hard rules ``tools/selfcheck.py`` applies.)
2. **Write to a temp file in the same directory**, fsync, **re-read and
   validate the temp file**, then `os.replace` it over config.toml
   (atomic on POSIX and Windows).
3. **Re-read the file that landed** and validate it again; if anything is off
   the step fails loudly.

What happens in each case:

| On disk | You pass | Result |
|---|---|---|
| valid | — | ``valid`` — nothing written |
| valid | ``--config-source other.toml`` (valid, different) | old file saved as ``config.toml.bak-<timestamp>``, new file installed (``installed``) |
| valid | ``--config-source`` (valid, identical) | ``valid`` — nothing written |
| missing / broken (truncated, invalid TOML, missing tables) | — | `git HEAD:config.toml`` is validated and restored; the broken file is kept as ``config.toml.broken-<timestamp>`` (``repaired``) |
| missing / broken | ``--config-source good.toml`` | validated source is installed; broken file kept as ``config.toml.broken-<timestamp>`` (``repaired``) |
| valid | ``--config-source`` that is invalid | step **fails**; the good config is untouched |
| broken | nothing valid to restore from | step **fails**; the broken file is untouched (pass ``--config-source``) |

``--dry-run`` reports ``would-install`` / ``would-repair`` without touching
the disk. To check a config without writing: ``./loki-setup config --dry-run``.
To validate any path: ``./loki-setup config --config /path/config.toml --dry-run``.

Your keys are yours: keep them in your own copy of ``config.toml`` on a local
branch (or an untracked checkout) — never in the tracked ``config.toml``.

## 7. BadUSB: gadget mode + payloads

The ``badusb`` step prepares both halves of the BadUSB stack:

**1. USB HID gadget (Pi 4 / Zero, USB-C power/data port).** The Pi must boot in
USB peripheral mode. The step edits the two boot files (once, idempotent,
backup ``*.loki.bak``):

* ``/boot/firmware/config.txt`` (older images: ``/boot/config.txt``) gains
  ``dtoverlay=dwc2,dr_mode=peripheral``
* ``/boot/firmware/cmdline.txt`` gains ``modules-load=dwc2`` on its single line

Then it runs ``sudo bash scripts/setup_badusb_gadget.sh`` (also safe by hand),
which creates the `loki` configfs gadget with a boot-keyboard HID function and
binds it to the first UDC, exposing ``/dev/hidg0``. **Reboot once** after the
boot-file edits, then re-run ``./loki-setup badusb`` (or the gadget script) to
bind ``/dev/hidg0``. Without ``/dev/hidg0`` (or with ``simulate = true``) the
plugin runs in **simulation**: same script, timing and progress on the page,
no keystrokes sent.

**2. Payloads.** The bundled Ducky Script library lives in
`payloads/badusb/`` (shipped with the repo; the tools page and the ``/badusb``
page list it as `bundled``). Your own ``.duck``/`.txt`` files go in
``~/.local/share/loki/badusb/payloads`` (created by the step; override with
``[plugins.badusb] payloads_dir``) and override a bundled payload with the same
name. Save, edit, delete payloads from the **/badusb** page
(``POST /api/badusb/payloads``) or drop files into the folder — the list
reloads every 2 s and before each run. The full catalog of all 392 bundled payloads (title, OS, risk, requires, usage and keystrokes per category) is [`badusb-payloads.md`](badusb-payloads.md); `python3 tools/badusb_catalog.py --list` lists and filters the library and `--check` validates every payload with the plugin's own compiler.

**Safety switch.** A payload never runs while the switch is SAFE: arm it from
the page (``POST /api/badusb/arm {"armed": true}`` or the plugin's `arm`
command), one arm = one run, an unused arm expires after ``arm_timeout``
seconds (default 60), **STOP** cancels a running payload, and an optional
``safety_gpio`` pin (``[plugins.badusb]``) blocks runs while the hardware
interlock is off. Refusals come back as ``{ok: false, code, error}``:
`not_armed`, `safety_switch_open`, `busy`, `unknown_payload`, `invalid_payload`,
`device_error`.

Supported script lines: ``REM``, ``DELAY ms``, ``DEFAULT_DELAY ms``, ``STRING text``,
``STRINGLN text``, ``REPEAT n``, single keys (ENTER, TAB, ESC, BACKSPACE, DELETE,
SPACE, CAPSLOCK, arrows, HOME/END, INSERT, PAGEUP/PAGEDOWN, PRINTSCREEN, MENU,
PAUSE, F1–F12) and combos such as ``GUI r``, ``CTRL ALT DELETE``,
``CTRL-SHIFT-ESC``. Invalid lines are reported per line in
`payloads[].error`` and the payload is refused instead of half-typed.

## 8. Krawl honeypot (optional)

Krawl is a separate web honeypot Loki can poll (it feeds the KRAWL page, the
attacker map and the krawl/companion rewards). It is **not** installed by
default:

```bash
./loki-setup --with-krawl      # or: ./loki-setup krawl
```

This runs ``scripts/setup_krawl_pi.sh``: Docker Compose when Docker is present,
otherwise a native Python 3.13 virtualenv and the ``loki-krawl.service`` unit,
on port 5000 next to Loki, and writes the dashboard secret into your
``config.toml``. Overrides: ``KRAWL_METHOD``, ``KRAWL_INSTALL_DIR``,
``KRAWL_DASHBOARD_PASSWORD``. Without Krawl the KRAWL page shows its offline
status and the rest of Loki works normally. Full guide:
[docs/KRAWL.md](KRAWL.md).

## 9. After install: service, updates, logs

```bash
sudo systemctl status loki.service          # is it up?
sudo journalctl -u loki.service -f          # live logs
sudo systemctl restart loki.service         # apply code / config changes
curl -s http://127.0.0.1:8082/api/status    # status JSON (web UI on :8082)
```

The unit installed by the ``service`` step is your repo's ``loki.service`` with
``/opt/loki`` rewritten to this checkout. Its ``ExecStartPre`` lines run
``tools/provision_engines.sh --quiet`` and ``tools/preflight.py --quiet`` on
every start (fast path when nothing changed, exit 0 even when a tool is
missing).

Update later:

```bash
cd /opt/loki && ./update.sh                              # pull + restart (reinstalls deps if requirements changed)
cd /opt/loki && git pull --ff-only && sudo systemctl restart loki.service
./loki-setup                                             # re-run after an update; skips what is installed
```

From Windows: ``powershell -ExecutionPolicy Bypass -File .\tools\update_pi.ps1``.

## 10. Verify the install

```bash
python3 tools/engine_ids.py --check     # manifest matches plugins/capture_engines.py ENGINES
python3 tools/preflight.py              # one line per engine + radio checks (writes ~/.local/share/loki/preflight.json)
python3 tools/selfcheck.py              # read-only: engines, UI knobs, simulated A2C-brain reward tick
python3 tools/selfcheck.py -q           # one summary line
python3 tools/selfcheck.py --json       # full JSON report
python3 tools/check_flipper.py          # Flipper Zero stack: FAP, build script, plugin, mock, tile, UI, web, brain, replay, docs
```

``preflight.py`` exit code stays 0 even with engines missing (``--strict``
turns missing/unconfigured engines into exit 1). ``selfcheck.py`` exits 1 on a
hard problem: broken config.toml, ``rotate_seconds != 0``, missing/unwritable
handshakes dir, or plugins that cannot be imported. ``verify`` (step 9 of
`loki-setup``) runs all three.

For the Flipper Zero stack run ``python3 tools/check_flipper.py`` (exit 0 when
every area passes, 1 when a check fails, 2 on a usage error; flags ``--json``,
``-q``, ``--only AREA``, ``--list-checks``, ``--root PATH``).

On the device: the scene page (theme + dragon) is the boot screen; the bottom
strip shows ``◀ 1/4 scene ▶`` and arrows/swipes move between **scene → brain →
tools → krawl** (the screen never auto-ticks: ``rotate_seconds = 0``). The
tools page tiles show every plugin with its coordinates (PASSWORD, MEMTEMP, IP,
ENGINES, A2C BRAIN, KRAWL, THEME, LOKI, PET ACTIONS …). The web dashboard
(`http://<pi-ip>:8082/`) mirrors the same four pages.

## 11. White screen after install

If the TFT stays white (or the service will not stay up) after install:

```bash
sudo bash scripts/loki-recover.sh                  # diagnose + repair + restart
LOKI_SAFE_MODE=1 sudo systemctl restart loki       # or boot straight into safe mode
sudo bash scripts/loki-recover.sh --check          # read-only report (exit 1 if unhealthy)
sudo bash scripts/loki-recover.sh --logs           # last crash report + journal tail
```

`scripts/loki-recover.sh`` is the recovery helper shipped in this repo;
``LOKI_SAFE_MODE=1`` starts Loki without the risky display/boot paths so the
web dashboard and logs come up and you can fix things from there. Then:

```bash
sudo journalctl -u loki.service -n 100 --no-pager   # what failed at boot?
python3 -c "import tomllib; tomllib.load(open('/opt/loki/config.toml','rb')); print('config ok')"
./loki-setup config --dry-run                       # validate (and show what repair would do)
./loki-setup config                                 # repair from git HEAD if it is truncated/broken
./loki-setup verify                                 # engines, preflight, selfcheck
```

Common causes and fixes:

| Symptom | Cause | Fix |
|---|---|---|
| White TFT right after install | truncated/broken ``config.toml`` (``tomllib`` crash at boot) | ``./loki-setup config`` — repairs from `git HEAD:config.toml``, keeping ``config.toml.broken-<ts>`` |
| White TFT, config ok | display / boot path issue | ``sudo bash scripts/loki-recover.sh`` then ``LOKI_SAFE_MODE=1 sudo systemctl restart loki`` |
| ``systemctl status`` says failed | see journal | ``sudo journalctl -u loki.service -n 100 --no-pager`` |
| "No module named PIL" | venv never got Pillow | ``./loki-setup venv`` (needs network or Pillow in `python3-pil``) |
| ``python -m venv failed`` | `python3-venv`` missing | ``sudo apt install python3-venv`` or ``./loki-setup base`` then ``./loki-setup venv`` |
| pip: Could not find a version | offline / no PyPI | reconnect and re-run ``./loki-setup venv`` (the screen still runs without Pillow via the web UI) |
| kismet "unavailable" in apt | Debian 13 dropped the package | the installers add Kismet's own apt repo (`https://www.kismetwireless.net/repos/apt/release`), then source build |
| Metasploit download very slow / failed | Rapid7 omnibus is ~390 MiB | skip it: ``./loki-setup --no-msf`` or retry; the Python stand-in keeps the slot running, re-run ``./loki-setup engines`` later |
| No ``/dev/hidg0`` | Pi not in USB peripheral mode yet | add the dwc2 lines (``./loki-setup badusb``), reboot, re-run ``./loki-setup badusb`` |
| ``systemd not running here`` | container / WSL / preview box | run by hand: ``.venv/bin/python3 main.py`` |
| Old ``/opt/loki`` paths in unit | cloned elsewhere | ``./loki-setup service`` rewrites the unit to this checkout |

## 12. Without hardware (Windows / Mac / Linux preview)

The setup command also works for a dev box (no apt, no systemd: those steps
skip with a note):

```bash
git clone https://github.com/Fomorianshifter/Loki.git
cd Loki
./loki-setup --skip base,engines,badusb,service     # venv + config + verify
.venv/bin/python3 main.py                           # or: python main.py (a Tk preview window opens)
```

Without a framebuffer, ``main.py`` opens a Tk window (or the no-op terminal
display); the web dashboard is on ``http://127.0.0.1:8082/`` (set
``[ui.web] address = "0.0.0.0"`` to reach it from the LAN).

## 13. Doing it by hand (what ``./loki-setup`` automates)

```bash
sudo apt update && sudo apt install -y git python3-venv python3-pil curl gnupg
sudo mkdir -p /var/lib/loki /var/log/loki /etc/loki/conf.d ~/.local/share/loki/badusb/payloads
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pyserial
bash tools/install_capture_engines.sh && bash tools/provision_engines.sh
sudo bash scripts/setup_badusb_gadget.sh
sudo cp loki.service /etc/systemd/system/loki.service && sudo systemctl daemon-reload
sudo systemctl enable --now loki.service
python3 tools/preflight.py && python3 tools/selfcheck.py
```

(``./loki-setup`` additionally validates + atomically installs config.toml,
rewrites the unit for a non-``/opt/loki`` checkout, links ``loki-setup`` on
PATH and backs up the boot files before editing them.)

## 14. Where things live

| Path | What |
|---|---|
| ``/opt/loki`` (or your checkout) | code, ``.venv``, `config.toml``, ``loki-setup``, ``payloads/badusb/`` |
| ``/etc/systemd/system/loki.service`` | the installed unit (paths for this checkout) |
| ``/var/lib/loki`` | dragon state (`dragon_state.json``), runtime state |
| ``/var/log/loki`` | log directory |
| ``/etc/loki/conf.d/`` | the config directory named by ``[main] confd`` (created by the ``dirs`` step) |
| ``~/.local/share/loki`` | preflight report (`preflight.json``), `provision.stamp``, captures (`captures/`), pet/companion state, ``badusb/payloads/`` |
| ``/usr/local/bin/loki-setup`` | link to this checkout's ``loki-setup`` |

(The service runs as root, so its `~` is ``/root``; by hand as `loki` it is
``/home/loki``.)

## 15. FAQ

**Does the repo contain API keys or my data?** No. Everything optional is
installed on your device by the setup command; API keys stay in your local
``config.toml`` (never commit it).

**Is it safe to re-run?** Yes. Every step skips what is already done; use
``--force`` to redo. Use ``--dry-run`` to see what would happen.

**Why is it called "loki-setup" and not a `pip`/`apt` package?** It is a script
in the repo you just cloned (``./loki-setup``, launcher for
``tools/loki_setup.py``). After the ``service`` step it is also linked into
``/usr/local/bin/loki-setup``.

**How do I see the screen without touching the Pi?** The dashboard mirrors the
device pages (Scene / Brain / Tools / Krawl) at ``http://<pi-ip>:8082/``.

## 16. Flipper Zero companion

Loki can drive a **Flipper Zero** through the **Loki Companion FAP** on the
Flipper and the **Flipper bridge plugin** (`plugins/flipper.py`, on by default
— `loki-setup` has no extra step for it). The full guide is
[`docs/FLIPPER.md`](FLIPPER.md); the asset list is
[`docs/flipper-inventory.md`](flipper-inventory.md) and the line protocol is
[`flipper/loki_companion/PROTOCOL.md`](../flipper/loki_companion/PROTOCOL.md).

### 16.1 Build and install the Flipper app (once)

```bash
python3 -m pip install --user ufbt
ufbt update --channel=release    # SDK for official firmware (the app targets 1.5.1 / API 88.2)
bash tools/build_fap.sh          # ufbt build in flipper/loki_companion/ -> dist/loki_companion.fap
bash tools/build_fap.sh --check  # host syntax check + protocol self-test (no SDK needed)
```

Copy `loki_companion.fap` to `apps/Tools/` on the Flipper's SD card (qFlipper:
File manager → SD Card → apps/Tools, or copy it by hand — any folder under
`apps/` works, e.g. `apps/Loki/`), **restart the Flipper** (Back / power-cycle)
and open **Apps → Tools → Loki Companion** (the launcher category comes from
`fap_category="Tools"` in the FAP manifest). `ufbt launch` from
`flipper/loki_companion/` also builds, uploads and starts the app on a connected
Flipper. The app targets firmware 1.5.1 (API 88.2): run `ufbt update
--channel=release` (or your firmware's channel) before building.

1. Plug a USB-C **data** cable from the Flipper into a USB port on the Pi. The
   app exposes a USB CDC serial port at 115200 8N1 (`/dev/ttyACM0` on the Pi,
   `COM*` on Windows; `ls /dev/ttyACM*`).
2. Give your user serial access (once): `sudo usermod -aG dialout "$USER"`,
   then log out/in (or reboot).
3. Optional wireless: `pip install bleak`, then set `transport = "ble"` and
   `ble_address = "AA:BB:CC:DD:EE:FF"` under `[plugins.flipper]`.

### 16.2 Configure and verify

`[plugins.flipper]` is enabled by default; add the table to `config.toml` only
to change a key:

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | load the bridge plugin (`false` → tile says "disabled in config") |
| `port` | `"auto"` | serial port; `"auto"` scans `/dev/ttyACM*`, `/dev/ttyUSB*`, `COM*` |
| `baud` | `115200` | serial baud rate (the FAP speaks 115200 8N1) |
| `transport` | `"auto"` | `auto` / `usb` / `ble` / `mock` (`auto` = serial first, then BLE if `ble_address` is set) |
| `poll_interval` | `0.25` | seconds between serial reads |
| `reconnect_seconds` | `5.0` | first retry delay; doubles up to 8× (max 300 s) |
| `event_limit` | `64` | newest events kept in `shared_state["flipper_events"]` |
| `mock` | `false` | use the in-process mock Flipper (no hardware) |
| `ble_address` | `""` | optional BLE UART address (needs `bleak`) |
| `max_queue` | `64` | bound on `flipper_queue` (commands queued while offline) |

```bash
sudo systemctl restart loki.service
curl -s http://127.0.0.1:8082/api/flipper | python3 -m json.tool | head -30
curl -s -X POST -H 'Content-Type: application/json' -d '{"action": "scan"}' \
     http://127.0.0.1:8082/api/flipper/action
python3 tools/check_flipper.py            # static contract check of the whole stack
python3 tools/flipper_mock.py --demo      # protocol conversation without hardware
```

On the **tools** page tap the **FLIPPER** tile to open its overlay (SCAN,
SUBGHZ, NFC, IR, RFID, FEED, PLAY, SYNC, X); the dashboard **Tools** pane has
the same Flipper card. Every button also exists on the web API:
`GET /api/flipper` (snapshot, events, queue, actions) and
`POST /api/flipper/action` (`{"action": "scan"}` or form `action=scan`; more
ids: `status`, `ping`).

### 16.3 Brain keys the Flipper adds

Under `[plugins.a2c_brain]` (all optional; defaults shown):

| Key | Default | Effect |
| --- | --- | --- |
| `reward_flipper_event` | `2.0` | paid once per new Flipper event id (persisted `seen_flipper`) |
| `reward_flipper_new_type` | `0.5` | paid once per Flipper event type seen for the first time |
| `reward_curiosity` | `0.02` | × new event kinds × curiosity level (level starts 1.0) |
| `curiosity_decay` | `0.9` | curiosity level is multiplied by this every scored tick |
| `penalty_idle_with_targets` | `0.05` | extra idle penalty while an AP, client or Flipper event is pending |
| `flipper_seen_limit` | `512` | remembered Flipper event ids (dedupe survives restarts) |
| `mask_idle_when_targets` | `true` | remove `idle` from the policy while targets are pending |
| `mask_cooldown_when_degraded` | `true` | remove `cooldown` while engines are degraded / erroring |

The reward breakdown gains the terms `flipper` and `curiosity`, the observation
gains `flipper_connected`, `flipper_battery`, `flipper_events`,
`delta_flipper_events`, `flipper_new_types`, `flipper_event_rate`,
`targets_present`, `engine_health` and `curiosity`, and the state file moves to
v4 (`seen_flipper`, `seen_kinds`, `curiosity_level`).

Other new `[plugins.a2c_brain]` keys in the same release:

| Key | Default | Effect |
| --- | --- | --- |
| `reward_mimikatz_cred` | `1.5` | per new mimikatz/pypykatz credential (once ever, `seen_mimikatz`; `mimikatz_seen_limit` = 512) |
| `reward_krawl_hit` | `0.2` | per new Krawl honeypot hit |
| `reward_krawl_cred` | `0.5` | per new Krawl captured credential |
| `reward_tools_ready` | `0.75` | once when the running engine count reaches `tools_ready_threshold` (3) |
| `adaptive_lr` | `true` | anneal the learning rate every update (`lr_decay` = 0.999, floor `lr_min_scale` = 0.25) |
| `reward_norm` | `true` | train on reward / max(`reward_norm_floor` = 0.05, EMA × `reward_norm_alpha` = 0.01) |
| `entropy_decay` | `0.9999` | entropy-bonus scale fades per update, floor `entropy_min` = 0.002 |

The reward breakdown's `terms` include `mimikatz`, `krawl` and `tools_ready`
(alongside `flipper` and `curiosity`); the state exposes `lr_scale`. These
faster-learning keys change only the A2C update — the published reward and
breakdown stay the same.

### 16.4 Experience replay and best-brain checkpoints

`plugins/experience_replay.py` (all optional keys under
`[plugins.companion_brain]`):

| Key | Default | Effect |
| --- | --- | --- |
| `replay_enabled` | `true` | record transitions, sample batches, checkpoint |
| `replay_path` | `~/.local/share/loki/experience_replay.jsonl` | bounded JSONL transition log |
| `replay_capacity` | `500` | records kept (oldest evicted first) |
| `replay_batch_size` (alias `replay_batch`) | `4` | transitions per offline mini-batch |
| `replay_interval` | `30.0` | seconds between batches (0 = record only) |
| `replay_idle_seconds` | `0.0` | > 0: only replay while idle that long |
| `replay_alpha` | `1.0` | sampling weight = priority ** alpha |
| `replay_rare_boost` | `3.0` | boost for `cracks` / `flipper` / high-reward rows |
| `replay_reward_weight` | `1.0` | reward contribution to priority |
| `replay_rare_reward_threshold` | `1.0` | reward ≥ this counts as rare |
| `rollout_window` | `20` | ticks in the rolling-reward window |
| `restore_drop_pct` | `0.35` | restore best when the rolling reward drops this far (> 1 = percent) |
| `checkpoint_path` | `<state>.best.json` | best-brain checkpoint file |
| `checkpoint_prev_path` | `<state>.best.prev.json` | rotated previous best (the only copy is never overwritten) |

Code defaults are shown; the shipped `config.example.toml` sets
`replay_capacity = 5000`, `replay_batch = 16`, `rollout_window = 50` and
`restore_drop_pct = 0.35`.

See [docs/FLIPPER.md](FLIPPER.md#7-how-flipper-events-train-the-brain) for the
full walkthrough and troubleshooting (port busy, permission denied, FAP not
listed, protocol/firmware mismatch, no events, mock mode).

