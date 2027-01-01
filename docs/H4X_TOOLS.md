# H4X-Tools (OSINT kit) — `h4x_tools` engine + `h4x_tools` plugin

[H4X-Tools](https://github.com/vil/H4X-Tools) by Vili (@vil) is a modular,
terminal-based toolkit for OSINT, reconnaissance and scraping, built in Python
(3.10+) for Linux and Windows, GPL-3.0.  Loki treats it as capture engine
**#16** (`h4x_tools`, periodic) and ships `plugins/h4x_tools.py`, which
publishes a snapshot for the **H4X-TOOLS** tile and a callable that runs the
real tool flags.

Facts this integration is built on (repository checked 2027-01-01, default
branch `master`, latest commit `d1d62d8`):

| Item | Value |
| --- | --- |
| Repository | https://github.com/vil/H4X-Tools — clone `https://github.com/vil/H4X-Tools.git` |
| Entry point | `h4xtools.py` (run with the clone's `.venv` python or `python3`) |
| Layout | `h4xtools.py`, `tools/` (18 tool modules + `base.py`, auto-discovered), `utils/`, `helper/`, `resources/wordlist.txt`, `requirements.txt`, `setup.sh` / `setup.bat` |
| Requirements | `colorama ddgs phonenumbers requests PySocks beautifulsoup4 urllib3 whoisdomain git+https://github.com/diezo/Ensta.git snscrape faker holehe ignorant httpx aiohttp psutil maigret` |
| Version string | short git commit of the clone (`git rev-parse --short HEAD`), fallback `26` |
| Non-interactive CLI | `h4xtools.py --list-tools --no-internet-check` prints the catalog and exits; `--help`, `--version`, `-v`, `--debug`; direct-run tool flags below |
| Outputs | `scraped_data/` exports (TXT/CSV/JSON) for scrape tools, proxy settings in `$HOME/.config/h4x-tools/config.json` |
| Loki outputs | `<run_dir>/h4x/h4x_tools_catalog.json`, `h4x_tools_last.txt`, `<action>-<stamp>.txt`; `<run_dir>/h4x-standin.json`; `<run_dir>/logs/h4x_tools.log` |

The 18 bundled tools (id — name — first CLI alias):

| # | id | Tool | Flag |
| --- | --- | --- | --- |
| 01 | `ig_scrape` | Ig Scrape (guest / sessionid) | `--igscrape` |
| 02 | `web_reconnaissance` | Web Reconnaissance (7 dork modes) | `--webrecon` |
| 03 | `phone_lookup` | Phone Lookup | `--phone` |
| 04 | `ip_lookup` | IP Lookup (ipinfo.io geo) | `--ip` |
| 05 | `username_search` | Username Search (Maigret) | `--username` |
| 06 | `email_search` | Email Search (holehe) | `--email` |
| 07 | `leak_search` | Leak Search (Hudson Rock, Dark Radar, VantaPrism, ProxyNova) | `--leak` |
| 08 | `port_scanner` | Port Scanner (50 threads, `--port-range N`) | `--port` |
| 09 | `whois_lookup` | WhoIs Lookup | `--whois` |
| 10 | `fake_info_generator` | Fake Info Generator (Faker) | `--fake-info` |
| 11 | `web_scrape` | Web Scrape | `--webscrape` |
| 12 | `wifi_finder` | Wi-Fi Finder (nmcli / netsh) | `--wifi-finder` |
| 13 | `wifi_vault` | Wi-Fi Vault (saved Wi-Fi passwords) | `--wifi-vault` |
| 14 | `dir_buster` | Dir Buster | `--dirbuster` |
| 15 | `bluetooth_scanner` | Bluetooth Scanner (bluetoothctl, Linux) | `--bluetooth` |
| 16 | `local_users` | Local Users | `--local-users` |
| 17 | `git_scrape` | Git Scrape (secrets / identities in history) | `--git` |
| 18 | `proxy_manager` | Proxy Manager | `--proxy-manager` |

## Install

### Automatic (recommended)

```sh
cd /opt/loki                              # the Loki checkout (the Pi keeps it in /opt/loki)
bash tools/install_capture_engines.sh     # manual: clone, venv, pip, wrapper
```

`tools/provision_engines.sh` (systemd `ExecStartPre` on boot) does the same
on demand:

* **clone** — `git clone --depth 1 https://github.com/vil/H4X-Tools.git`
  into `$LOKI_OPT_DIR/h4x-tools` (`/opt/h4x-tools` on the Pi) by
  provision, or `$LOKI_SRC_ROOT/h4x-tools` (`/opt/loki-engines/h4x-tools`)
  by the manual installer, unless a clone is already found.
  `tools/install_capture_engines.sh --auto` (boot self-heal) reuses an
  existing clone but never clones or pip-installs.
* **venv + requirements** — `python3 -m venv .venv` and
  `.venv/bin/pip install -r requirements.txt` (manual runs, capped by
  `LOKI_H4X_PIP_TIMEOUT`, default 600 s in the installer / 300 s in
  provision).  A boot-time provision defers the pip step unless
  `LOKI_H4X_PIP=1`.
* **wrapper** — `/usr/local/bin/h4x-tools` (and `h4x-tools.cmd` under
  MSYS): `cd <clone> && exec "<python>" "<clone>/h4xtools.py" "$@"`.  The
  wrapper is the `h4x-tools` binary on PATH, so preflight, selfcheck and
  the engine row see it.

Kill switches / overrides:

| Variable | Effect |
| --- | --- |
| `LOKI_SKIP_H4X_TOOLS=1` | skip the whole step in both scripts |
| `LOKI_H4X_DIR=/path` | explicit clone directory (also used as clone target) |
| `LOKI_H4X_PIP_TIMEOUT` | seconds allowed for the requirements install |
| `LOKI_H4X_PIP=1` | allow the pip install during a boot-time provision |
| `LOKI_SKIP_PIP=1` | no venv / pip at all (clone + wrapper only) |

### By hand

```sh
git clone https://github.com/vil/H4X-Tools.git /opt/loki/h4x-tools
cd /opt/loki/h4x-tools
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python h4xtools.py --list-tools --no-internet-check   # smoke test
```

Then restart Loki (`sudo systemctl restart loki`).  A clone anywhere in
`/opt/loki`, `/opt` (including `/opt/h4x-tools` and
`/opt/loki-engines/h4x-tools`), `~`, `~/Downloads`, `~/Desktop`,
`~/Documents` or the checkout Loki runs from is found automatically;
otherwise set `[plugins.capture_engines.engines.h4x_tools] clone_dir =
"/path"`.

## How Loki runs it

### Engine #16 — `h4x_tools` (periodic, every 600 s)

`[plugins.capture_engines.engines.h4x_tools]`:

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | turn the periodic job off |
| `auto_start` | `true` | start with Loki |
| `boot_due` | `true` | run at once on boot / first tick, then every `interval` (catalog ready before anything else needs it) |
| `interval` | `600` | seconds between runs |
| `args` | `["--list-tools", "--no-internet-check"]` | flags for `h4xtools.py` (list, or shell string) |
| `bin` | `""` | explicit launcher (default: clone entry, then `h4x-tools` on PATH) |
| `clone_dir` / `clone_dirs` | auto | extra clone roots |
| `clone_discovery` | `true` | `false` turns the clone search off |
| `python` | clone `.venv` | interpreter override |
| `out_dir` | `<run_dir>/h4x` | where the catalog / last output are written |

The default run executes:

```
<python> <clone>/h4xtools.py --list-tools --no-internet-check
```

The supervisor captures stdout to `<run_dir>/logs/h4x_tools.log`; the
post-run step then parses the `Available Tools:` block and writes:

* `<run_dir>/h4x/h4x_tools_catalog.json` —
  `{updated, rc, ok, build, count, tools: [{index, name, aliases, description}]}`
* `<run_dir>/h4x/h4x_tools_last.txt` — the raw output of the last run
  (ANSI stripped, capped 32 KB)

and reports `H4X-Tools <build>: 18 tools -> h4x/h4x_tools_catalog.json` (or
`H4X-Tools exited <rc>: <first error> — see logs/h4x_tools.log`) in the
engine row.  Set `args = ["--wifi-finder", "--no-internet-check"]` (or
`["--local-users", "--no-internet-check"]`, `["--ip", "example.com",
"--no-internet-check"]`, ...) to make the periodic job run a different real
flag each cycle.

**No clone / no python** → the Python stand-in activates (never reported as
missing): the row reads `STAND-IN — Python stand-in (not h4xtools): no
H4X-Tools clone found — git clone https://github.com/vil/H4X-Tools
/opt/loki/h4x-tools`, writes `<run_dir>/h4x-standin.json` (the marker
`tools/selfcheck.py` looks for) and re-probes with backoff so a later clone
is picked up without a restart.

### Plugin `h4x_tools` and the H4X-TOOLS tile

`plugins/h4x_tools.py` publishes `shared_state["h4x_tools"]` every tick:

| Field | Meaning |
| --- | --- |
| `available` | clone found, `h4xtools.py` present and an interpreter exists |
| `found`, `path`, `entry`, `python`, `venv`, `git`, `launchable`, `via`, `source` | clone / interpreter details |
| `version` | clone build (short git hash) from the catalog or `.git` |
| `deps` | `true` when `colorama` imports in that interpreter (gates start-up) |
| `tools`, `tool_ids` | tool count / ids (catalog, else static scan of `tools/*.py`) |
| `last_run` | epoch of the newest catalog refresh or action |
| `last_result` | one-line result (catalog run or last action message) |
| `lines` | up to 3 tile lines |
| `actions` | `[{id, label, target, help, enabled}]` for the 8 actions |
| `last_action` | newest action result dict (`ok, rc, args, lines, message, output_file, duration, source`) |
| `running`, `out_dir`, `catalog_file`, `catalog`, `summary`, `state` / `tag`, `error`, `updated` | status |

The **H4X-TOOLS** tile (`loki_tiles.py`, id `h4x-tools`) shows
`build <rev> · N tools · <clone>` + the last result.  Tags: **RUN** when the
clone is launchable and deps are present, **FB** when the clone needs python /
deps or no clone exists (stand-in), **OPT** when the plugin is disabled or has
not reported.  The tools roster gets a `h4x-tools clone` row (from
`build_tools_snapshot`) plus the `h4x_tools` plugin row.

`[plugins.h4x_tools]` config (all optional, plugin ON by default):
`enabled`, `clone_dir`, `clone_dirs`, `clone_discovery`, `python`,
`out_dir`, `refresh_interval` (5.0 s), `action_timeout` (25.0 s),
`keep_outputs` (12), `state_dir`, `vault_dir`, `vault_events` (see Outputs),
plus the automatic-run keys below.

### Automatic run (side by side with the rest of Loki)

By default H4X-Tools drives itself in a background thread (`h4x-auto`)
so it runs alongside the capture engines without blocking the 60 fps loop:

* **Baseline once** - as soon as the clone is available the first time:
  `auto_actions = ["tools", "local_users", "wifi", "wifi_vault", "fake_info", "ip"]`
  are queued in order.  Target actions get the host IP from
  `shared_state["system"]["ip"]` (or `auto_target = "host"` overrides it; the
  `ip` action is skipped when no target is known).
* **New attacker lookups** - every `auto_target_cooldown` seconds (20 s) the
  thread reads public IPs from `shared_state["krawl_map"]["entries"]`; each IP
  not seen before queues `auto_target_actions` (default `["ip"]`, at most 4
  lookups per scan) with `{"target": <ip>}` and source `auto-target`.
* **Persisted** - `auto_ran` + `seen_targets` live in
  `<state_dir>/h4x_tools_state.json` (`state_path` overrides; `persist = false`
  disables writing) so a restart never re-runs the baseline or repeats a
  lookup.
* **Visible** - the snapshot gains `auto = {enabled, running, baseline_done,
  queue_len, queue, progress, seen_targets, actions, target_actions}`; the
  last 8 results (action, target, ok, message, ts, source) are in `progress`.
  Output files + the vault mirror are written exactly as for hook actions.

Config keys: `auto_run` (true), `auto_actions` (list or space/comma string),
`auto_target_actions` (default `["ip"]`, set `[]` to turn lookups off),
`auto_target` (default: system IP), `auto_target_cooldown` (20.0 s),
`persist` (true), `state_path` (`<state_dir>/h4x_tools_state.json`).
`auto_run = false` keeps the plugin manual-only (hook/API actions still work).

## Actions — `shared_state["h4x_tools_action"](name, payload=None)`

Each action runs `[python] h4xtools.py <flags>` in the clone directory
(stdin closed, `--no-internet-check` appended so the startup socket check is
skipped), bounded by `action_timeout` (port: 60 s), and writes the output to
`<run_dir>/h4x/<action>-<stamp>.txt` (newest `keep_outputs` kept).  It
returns `{ok, action, label, rc, args, ts, duration, source, lines (last 8),
line_count, output_file, message}`.

| Action | Aliases | Flags it runs | Payload |
| --- | --- | --- | --- |
| `tools` | `list`, `catalog` | `--list-tools --no-internet-check` | — |
| `ip` | — | `--ip <target> --no-internet-check` | host or IP |
| `whois` | — | `--whois <target> --no-internet-check` | domain |
| `port` | `port_scanner`, `portscan` | `--port <target> --port-range <n> --no-internet-check` | host/IP, or `{"target": "...", "range": 100}` |
| `wifi` | `wifi_finder` | `--wifi-finder --no-internet-check` | — |
| `wifi_vault` | `vault`, `wifi-vault` | `--wifi-vault --no-internet-check` | — |
| `local_users` | `users` | `--local-users --no-internet-check` | — |
| `fake_info` | `fake`, `fake-info` | `--fake-info --no-internet-check` | — |

Example (from a plugin, the web console, or a Python one-liner with access to
the shared state dict):

```python
hook = shared["h4x_tools_action"]
hook("ip", "example.com")            # -> ok, rc, message, lines, output_file
hook("port", {"target": "192.168.1.10", "range": 200})
hook("tools")                        # catalog refresh, no network
```

`h4x_tools_action` also accepts `target=` and `source=` keywords.  Unknown
names return `{ok: False, error: "unknown action ..."}`; a missing target
returns `{ok: False, error: "ip needs a target (host or IP)..."}`; a missing
clone returns `{ok: False, error: "unavailable", message: "H4X-Tools not
available — <fix>"}`.  The action list may also be called as a method on the
plugin (`plugin.action("whois", "example.com")`).

## Outputs and the vault mirror

Everything H4X-Tools produces lands under **`<run_dir>/h4x`** (default
`~/.local/share/loki/captures/h4x`):

| File | Written by | Content |
| --- | --- | --- |
| `h4x_tools_catalog.json` | periodic engine (`_after_h4x_tools`) | `{updated, rc, ok, build, count, tools: [{index, name, aliases, description}]}` |
| `h4x_tools_last.txt` | periodic engine | raw stdout of the last run (ANSI stripped, 32 KB cap) |
| `<action>-<stamp>.txt` | plugin actions | full stdout/stderr of that action (64 KB cap; newest `keep_outputs` kept) |
| `../h4x-standin.json` | stand-in | `{found, path, version, tools, python, detail}` when no native run is active |
| `../logs/h4x_tools.log` | supervisor | append-only output of the periodic runs |

`shared_state["h4x_tools"]` exposes the stable paths for other plugins
(the vault collector):

* `run_dir` (same as `out_dir`) — `<run_dir>/h4x`
* `outputs` — newest files there: `h4x_tools_catalog.json`,
  `h4x_tools_last.txt`, then `<action>-<stamp>.txt` newest first (max 12)
* `catalog_file`, `vault_dir`, `last_action.output_file`

After every refresh the plugin mirrors the catalog, the last-run text and the
newest action file into **`<state>/vault/events/h4x/`** (state =
`~/.local/share/loki`, so `~/.local/share/loki/vault/events/h4x/`) with a
`latest.json` summary:

```json
{
  "updated": 1767225600.0,
  "source": "h4x_tools",
  "run_dir": "/home/loki/.local/share/loki/captures/h4x",
  "outputs": [".../h4x/h4x_tools_catalog.json", ".../h4x/ip-20270101-120000.txt"],
  "copied": [".../vault/events/h4x/h4x_tools_catalog.json", ".../vault/events/h4x/ip-20270101-120000.txt"],
  "last_run": 1767225600.0,
  "last_result": "tools: 18 listed",
  "last_action": {"action": "ip", "ok": true, "rc": 0, "message": "...", "output_file": "..."},
  "available": true,
  "version": "d1d62d8",
  "tools": 18
}
```

The mirror is skipped until something has been produced (no empty vault
folders), is best-effort (an unwritable vault never breaks a run), and can be
turned off or redirected with `[plugins.h4x_tools] vault_events = false`,
`vault_dir = "/path"` or `state_dir = "/path"`.  Vault files are copies,
never symlinks.

## Run it by hand

```sh
h4x-tools                                   # interactive menu (exit / quit to close)
h4x-tools --list-tools --no-internet-check  # catalog
h4x-tools --ip example.com --no-internet-check
h4x-tools --whois example.com --no-internet-check
h4x-tools --port 192.168.1.10 --port-range 1000
h4x-tools --wifi-finder
h4x-tools --local-users
h4x-tools --username some_handle --debug
```

The wrapper is the same as `.venv/bin/python /opt/loki/h4x-tools/h4xtools.py`.
The interactive menu is fine for exploring; Loki never leaves a process
waiting on stdin (the supervisor closes stdin, so tools that would prompt get
their flags or fail fast).

## Checks

```sh
python tools/engine_ids.py --check          # 16 engines in sync (h4x_tools last)
python tools/preflight.py --list-engines    # includes h4x_tools
python tools/preflight.py --quiet           # ok / missing row: h4x_tools
python tools/selfcheck.py -q                # engine row + h4x-standin.json marker
python -m unittest tests.test_h4x_tools -v  # dedicated tests
```

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| Engine row `STAND-IN — ... no H4X-Tools clone found` | no clone on any root | `bash tools/install_capture_engines.sh` or `git clone https://github.com/vil/H4X-Tools.git /opt/loki/h4x-tools` |
| Row shows `exit 1: ModuleNotFoundError: No module named 'colorama'` | requirements not installed | `cd /opt/loki/h4x-tools && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt` |
| Tile **FB** `deps missing` | `colorama` not importable by the chosen python | same pip install; re-check with `.venv/bin/python -c "import colorama"` |
| `clone ... needs python3/.venv` | no `python3` on PATH and no `.venv` | `sudo apt-get install -y python3-venv python3-pip` |
| Action says `ip needs a target` | payload omitted | pass the host/domain as `payload` (or `{"target": ...}`) |
| Action `port` times out | scan larger than the budget | lower the range or raise `action_timeout` |
| `--wifi-finder` / `--wifi-vault` empty on the Pi | `nmcli` missing or Wi-Fi not managed by NetworkManager | install NetworkManager or use `--wifi-vault` on a desktop; on Windows the tools use `netsh` |
| `ig_scrape` / `leak_search` / `username_search` slow or rate-limited | third-party sites (Instagram, Maigret, Hudson Rock, ...) | raise `action_timeout`; the toolkit's Proxy Manager (`--proxy-manager`) or ProxyChains |
| pip install fails on the Pi | no network / missing build tools | run again later; the clone + wrapper stay, stand-in reports why |
| Interactive menu hangs under Loki | stdin is closed for supervised runs | use direct flags (`args` / actions), not the menu |
| Clone not detected after moving it | 1 s clone cache + roots list | put it in one of the roots or set `clone_dir`; restart Loki |

## Notes

* The clone is GPL-3.0 third-party software — it is not vendored in this
  repository; the installer clones it on the machine, as with wifite2 and
  mimikatz.  No H4X-Tools output is shipped.
* Several tools contact third-party services (ipinfo.io, Instagram, Hudson
  Rock, Dark Radar, VantaPrism, ProxyNova, Maigret sites, holehe, WHOIS
  servers, ddgs).  `--no-internet-check` only skips the startup reachability
  probe; each tool still needs network access to work.  `tools`, `wifi`,
  `wifi_vault`, `local_users` and `fake_info` work offline.
* Only use the OSINT / scrapers / Wi-Fi vault on systems and accounts you own
  or have written permission to test (see `NOTICE.md` and `docs/LEGAL.md`).
