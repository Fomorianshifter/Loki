# Krawl honeypot: what ships, what it does, how to run it

Krawl is Loki's optional web honeypot and attacker map. It is a separate service —
[Krawl](https://github.com/BlessedRebuS/Krawl) in `standalone` mode, a small HTTP
server on port 5000 that answers every request with decoy pages and logs who
knocked. Loki does not embed Krawl: `plugins/krawl_honeypot.py` polls it
read-only and turns what it records into the game — the `krawl` screen page,
the KRAWL tools tile and dock chip, the scared-dragon alert, the attacker map
and companion XP.

| | |
| --- | --- |
| Service | Krawl standalone — Docker image `ghcr.io/blessedrebus/krawl:latest`, or a native Python ≥ 3.13 virtualenv |
| Installed by | `./loki-setup --with-krawl`, `./loki-setup --all` or `./loki-setup krawl` → `scripts/setup_krawl_pi.sh` |
| Install dir | `/opt/krawl` |
| Ports | Krawl `5000/tcp` on `0.0.0.0`; Loki web UI stays on `8082` |
| Loki config | `[main.plugins.krawl_honeypot]` in `config.toml` (optional `[plugins.krawl_honeypot]` overrides) |
| Metrics | `http://127.0.0.1:5000/<dashboard_secret_path>/metrics` (shipped default `/loki-krawl/metrics`) |
| Data | `/opt/krawl/data/krawl.db` (Docker) or `/opt/krawl/src/data/krawl.db` (native) |
| Deployment files | `deploy/krawl/config.yaml`, `deploy/krawl/docker-compose.yml`, `deploy/krawl/krawl.env.example` — see [deploy/krawl/README.md](../deploy/krawl/README.md) |

Contents: [What it does and does not do](#what-it-does-and-does-not-do) ·
[How it fits the game](#how-it-fits-the-game) · [Install](#install-loki-setup---with-krawl) ·
[Start / stop / status](#start-stop-and-status) · [Loki config](#loki-configuration-mainpluginskrawl_honeypot) ·
[Krawl config](#krawl-configuration-deploykrawlconfigyaml) · [Tarpit and rate limits](#tarpit-delay-and-rate-limit-tuning) ·
[Reading the data](#reading-the-data-shared_statekrawl_map-and-the-krawl-page) · [Logs](#what-it-logs-and-where) ·
[Retention and privacy](#retention-and-privacy) · [Legal note](#legal-note) ·
[Troubleshooting](#troubleshooting) · [Quick reference](#quick-reference)

## What ships

| Piece | File | What it does |
| --- | --- | --- |
| Poller plugin | `plugins/krawl_honeypot.py` | Plugin `krawl_honeypot` (auto-discovered from `plugins/`, on by default): polls the metrics URL on a background thread, detects new triggers, drives the scared-dragon alert, publishes the status snapshot and the KRAWL chip, owns the map feed |
| Attacker map feed | `dragon/attacker_feed.py` | `AttackerMapFeed`: reads saved attacker locations from Krawl's dashboard API (read-only SQLite fallback), sanitises entries, tracks pulses |
| Screen page | `loki_ui.py` (`_render_krawl_page`) | The `krawl` page: world map + recent-entry list |
| Tile, roster, chip | `loki_tiles.py` (`_tile_krawl`), `loki_ui.py` (`_plugin_row`) | `KRAWL` tools tile, plugin roster row, dock chip |
| Web | `web_ui.py`, `templates/krawl_map.js`, `templates/index.html` | `/api/status["krawl"]`, `/api/krawl/map`, `/api/krawl/land`; the dashboard **Krawl** tab |
| Installer | `scripts/setup_krawl_pi.sh` | Installs Krawl to `/opt/krawl`, writes the secret into Loki's config |
| Deployment files | `deploy/krawl/` | Config, compose file and env template — [deploy/krawl/README.md](../deploy/krawl/README.md) |
| Tests | `tests/test_krawl_honeypot.py`, `tests/test_attacker_map.py` | Parser, alert logic, poller, chip, scared dragon, map feed, web routes |

## What it does and does not do

**It is logs and decoys only.** Krawl is a web server that answers whatever
is sent to it with decoy pages, decoy links, fake error codes and (when a
form field matches) fake logins; it writes down the request and moves on.

- **No outbound to visitors.** Krawl never connects back to the client, never
  scans, and never sends anything except the HTTP response to the request it
  just got. Loki's half is read-only polling: `GET` on the metrics endpoint
  every `poll_interval_seconds` (10 s) and `GET` on the Krawl dashboard API
  (`/api/live-attacks`, `/api/all-ips`) for map entries. The SQLite fallback
  opens the database `?mode=ro` with `PRAGMA query_only = ON`, so Loki never
  writes to it.
- **Outbound calls that do exist** (all visible in `deploy/krawl/config.yaml`
  and `docker-compose.yml`):
  - Krawl geolocates attacker IPs itself through **ip-api.com** (country, ASN
    and flags — see the `enrichment` comment). `enrichment.vpndetection_enabled:
    false` by default; if you opt in, lookups go to VPNDetection.
  - The **map tiles** are downloaded by the viewer's browser from
    `map.tile_url` (Esri dark canvas, keyless) — not by the Pi. The tile URL
    and colours live in `templates/krawl_map.js` / `deploy/krawl/config.yaml`.
  - **No LLM calls** unless you turn them on: `ai.enabled: false` in
    `deploy/krawl/config.yaml` and `KRAWL_AI_ENABLED=false` in
    `docker-compose.yml` and in the generated `krawl.env`. If enabled, `ai`
    uses OpenRouter or OpenAI with `ai.api_key` and caps at `ai.max_daily_requests`
    (100).
  - `banlist.sources` is commented out and `banlist.export_path` is empty;
    `canary.token_url` is `null`; `backups.enabled` is `false`.
- **It does not touch the radio, capture engines or handshakes.** No monitor
  mode, no Wi-Fi interface required: it is just HTTP on port 5000.
- **It cannot crash Loki.** Krawl being offline, slow or returning junk only
  sets `online: false` and `last_error`; the chip reads `KRAWL offline` and
  the `krawl` page says so. Every poll is wrapped and the poller is a daemon
  thread (`on_stop` joins it for 2 s).
- **It is optional.** A plain `./loki-setup` (no flags) does not install it
  and nothing else in Loki requires it. See [How it fits the game-only install](#how-it-fits-the-game-only-install).

## How it fits the game

| Where | What you see |
| --- | --- |
| `krawl` screen page | Header `KRAWL  online · N hits · M creds · K on map`, the world map on the left (56 % of the width) with a marker per located entry (a ring while `pulse` is live), and the recent-entry list on the right: `1.2.3.4 Berlin DE 5req 12s` → `ip  place  5req 12s` (`Nreq` only when requests > 0, age in `s/m/h`). Overflow reads `+N more attackers`. Status messages: `krawl map off — waiting for map data`, `krawl offline — waiting for attacker hits`, `no attacker locations yet`, or the map error text. Tiny screens (< 240×140) get a plain list page instead of the map. |
| Scared dragon | A new `honeypot_triggers`, `attack_detections` or `credentials_captured` count fires `show_scared_alert("KRAWL ALERT: N traps, N attacks, N logins", alert_seconds)` on the dragon animation plugin (default 12 s). One-shot alerts still show on any page. Throttled by `cooldown_seconds` (default 30 s). |
| KRAWL tools tile | `RUN` + `online · N hits` / `M creds captured`; `FB` + `honeypot offline` / `start krawl on :5000` when offline, or `honeypot not reporting` when the plugin state is absent. |
| Plugin roster row | `RUN  krawl_honeypot  online · N hits · M creds` or `FB  honeypot offline  > start krawl on http://127.0.0.1:5000`. |
| Dock chip | `KRAWL online N hits M creds` or `KRAWL offline` (colour `(255, 150, 140)`; removed when the plugin is disabled). |
| Companions | Voice `krawl`: `+1` useful and `xp_krawl` × min(max(Δhits, Δcreds), 10) XP (default `xp_krawl` 2, so 2–20 XP per tick; first sighting is a silent baseline) — see [companions.md](companions.md). The companion's `useful` increment pays the AI brain `reward_companion` (0.3). |
| Dashboard | The **Krawl** tab: the same map on a canvas (polled every 5 s from `/api/krawl/map`, land rings from `/api/krawl/land`, Esri tiles, red `attacker` / amber `bad_crawler` / blue `local` dots), a recent-attacker list and a local-addresses box. |

## Install: `./loki-setup --with-krawl`

`krawl` is an **optional** step of `loki-setup` (id `krawl`). It runs only when
you ask for it:

```bash
./loki-setup --with-krawl      # run the optional krawl step with the default steps
./loki-setup --all             # every step including the optional ones
./loki-setup krawl             # just the krawl step
```

All three run `bash scripts/setup_krawl_pi.sh` from the repo. What the script
does, in order:

1. Picks a method: **Docker** when `docker` and `docker compose` (v2) are
   available, otherwise **native** (`KRAWL_METHOD=docker|native` overrides).
2. Creates `/opt/krawl/{data,logs,backups}` and copies
   `deploy/krawl/config.yaml` → `/opt/krawl/config.yaml`.
3. Writes `/opt/krawl/krawl.env` (mode `600`) with a fresh
   `KRAWL_DASHBOARD_PASSWORD` (18-byte URL-safe token unless you set one) and
   `KRAWL_DASHBOARD_SECRET_PATH` (default `/loki-krawl`), plus `KRAWL_MODE=standalone`,
   `KRAWL_PORT=5000`, `KRAWL_AI_ENABLED=false`, `KRAWL_METRICS_ENABLED=true`,
   `CONFIG_LOCATION=/opt/krawl/config.yaml`.
4. **Docker:** copies `docker-compose.yml` and `krawl.env` to `/opt/krawl`,
   `chown -R 1000:1000` on `data`/`logs`, pulls
   `ghcr.io/blessedrebus/krawl:latest` and runs `docker compose ... up -d`
   (container name `loki-krawl`, `network_mode: host`, `restart: unless-stopped`).
   **Native:** needs Python ≥ 3.13; apt-installs `python3-venv python3-dev
   build-essential git`, shallow-clones `https://github.com/BlessedRebuS/Krawl.git`
   into `/opt/krawl/src`, copies the config there, builds `/opt/krawl/venv`, adds
   the system user `krawl`, chowns `/opt/krawl` to it and installs
   `/etc/systemd/system/loki-krawl.service` (uvicorn on `0.0.0.0:5000`,
   `--workers 1 --limit-concurrency 64 --backlog 64`, `MemoryMax=768M`),
   then `systemctl enable --now loki-krawl.service`.
5. Updates `dashboard_secret_path` in the `[main.plugins.krawl_honeypot]`
   section of `/opt/loki/config.toml` (falls back to `<repo>/config.toml`) so
   Loki polls the right path. If no `config.toml` is found it prints the value
   to set yourself.
6. Waits up to 30 × 2 s for `http://127.0.0.1:5000/<secret>/metrics` and
   prints the dashboard path, dashboard password and metrics URL.

Environment overrides for the script:

| Variable | Default | Meaning |
| --- | --- | --- |
| `KRAWL_METHOD` | `docker` if available, else `native` | `docker` or `native` |
| `KRAWL_INSTALL_DIR` | `/opt/krawl` | Where Krawl is installed |
| `LOKI_DIR` | `/opt/loki` | Loki checkout whose `config.toml` gets `dashboard_secret_path` |
| `KRAWL_DASHBOARD_SECRET_PATH` | `loki-krawl` | Dashboard + metrics path segment (no leading slash needed) |
| `KRAWL_DASHBOARD_PASSWORD` | generated | Krawl dashboard password (also written to `krawl.env`) |

After the script, restart Loki so it rereads the secret path:

```bash
sudo systemctl restart loki.service
```

**Docker by hand** (without the script) — from the repo root:

```bash
sudo mkdir -p /opt/krawl && sudo cp deploy/krawl/config.yaml deploy/krawl/docker-compose.yml /opt/krawl/
sudo cp deploy/krawl/krawl.env.example /opt/krawl/krawl.env   # then edit the password!
sudo chmod 600 /opt/krawl/krawl.env
sudo docker compose -f /opt/krawl/docker-compose.yml --project-directory /opt/krawl up -d
```

Then set `dashboard_secret_path` in `[main.plugins.krawl_honeypot]` to match
`KRAWL_DASHBOARD_SECRET_PATH` (default `loki-krawl`) and restart `loki.service`.
The compose file reads `./krawl.env` next to it (`env_file`) and mounts
`./config.yaml` read-only at `/app/config.yaml`.

## Start, stop and status

| Task | Docker | Native |
| --- | --- | --- |
| Is it running? | `sudo docker ps --filter name=loki-krawl` | `sudo systemctl status loki-krawl.service` |
| Logs | `sudo docker logs -f loki-krawl` | `sudo journalctl -u loki-krawl.service -f` |
| Restart (after a `config.yaml` edit) | `sudo docker restart loki-krawl` | `sudo systemctl restart loki-krawl.service` |
| Stop / start | `sudo docker stop loki-krawl` / `sudo docker start loki-krawl` | `sudo systemctl stop loki-krawl.service` / `sudo systemctl start loki-krawl.service` |
| Boot behaviour | `restart: unless-stopped` (Docker daemon must be enabled) | `systemctl enable` done by the installer |
| Remove the containers | `sudo docker compose -f /opt/krawl/docker-compose.yml --project-directory /opt/krawl down` | — |

Loki side:

| Task | Command |
| --- | --- |
| Restart Loki after a Loki config or secret change | `sudo systemctl restart loki.service` |
| Live Loki logs (the `[Krawl]` lines) | `sudo journalctl -u loki.service -f` |
| Metrics endpoint check | `curl -s http://127.0.0.1:5000/loki-krawl/metrics \| head -n 20` |
| Loki status JSON (Basic auth from `[ui.web]`) | `curl -s -u login:login http://127.0.0.1:8082/api/status` → `"krawl": {...}` |
| Map JSON | `curl -s -u login:login http://127.0.0.1:8082/api/krawl/map` |
| Turn off just Loki's poller | `enabled = false` in `[main.plugins.krawl_honeypot]`, restart Loki — the chip disappears, the tile shows `FB` |

To uninstall: stop and disable the service (native: `sudo systemctl disable --now
loki-krawl.service && sudo systemctl daemon-reload && sudo rm
/etc/systemd/system/loki-krawl.service`) or remove the containers (Docker:
`... down`), then `sudo rm -rf /opt/krawl` (that deletes the captured data).
Remove `dashboard_secret_path` or set `enabled = false` in Loki's config if you
want the poller off.

## Loki configuration: `[main.plugins.krawl_honeypot]`

All keys live under `[main.plugins.krawl_honeypot]` in `config.toml` (that is
the table shipped in `config.example.toml`). A `[plugins.krawl_honeypot]` table,
when present, overrides matching keys; unknown keys are ignored. Bad values
(non-numeric, negative, below the minimum) fall back to the default.

| Key | Default | Range / notes | Meaning |
| --- | --- | --- | --- |
| `enabled` | `true` | `enabled = false` in either table makes `main.py` skip the plugin; chip gone, tile shows `FB honeypot not reporting` | Turn the poller off without touching Krawl |
| `url` | `"http://127.0.0.1:5000"` | base URL or the full `.../metrics` URL | Where Krawl listens |
| `dashboard_secret_path` | `""` | must match Krawl `dashboard.secret_path` / `KRAWL_DASHBOARD_SECRET_PATH`; shipped example `"loki-krawl"` | Prefix added when building the metrics URL |
| `poll_interval_seconds` | `10` | ≥ 1 | How often metrics are fetched |
| `timeout_seconds` | `3` | ≥ 0.2 | HTTP timeout for metrics and map requests |
| `cooldown_seconds` | `30` | ≥ 0 | Minimum gap between two scared-dragon alerts |
| `alert_seconds` | `12` | ≥ 1 | How long the scared alert stays on screen |
| `map_enabled` | `true` | bool | `false` skips the map feed entirely (KRAWL page: `krawl map off — waiting for map data`) |
| `map_on_screen` | `true` | bool | Legacy bottom map strip on the dragon scene; only used when `pages` has no `krawl` page |
| `map_limit` | `40` | 5–100 | Maximum entries in `shared_state["krawl_map"]` and on the KRAWL page |
| `map_db_path` | `""` | path to a readable Krawl SQLite file | Preferred first path for the read-only DB fallback |

```toml
[main.plugins.krawl_honeypot]
enabled = true
url = "http://127.0.0.1:5000"
dashboard_secret_path = "loki-krawl"   # must match Krawl's dashboard.secret_path
poll_interval_seconds = 10
timeout_seconds = 3
cooldown_seconds = 30
alert_seconds = 12
# optional (code defaults shown):
# map_enabled = true
# map_on_screen = true
# map_limit = 40
# map_db_path = ""
```

**How the metrics URL is built** (`build_metrics_url`):

- `url` ending in `/metrics` → used as-is;
- `dashboard_secret_path` set → `<url>/<secret>/metrics` (or `<url>/metrics` if
  the url already ends in `/<secret>`);
- no secret → `<url>/metrics` (Loki logs a warning on start:
  `[Krawl] dashboard_secret_path is empty; metrics URL is ...`).

The map feed's base URL is that metrics URL minus the trailing `/metrics`, so
with the defaults it calls `http://127.0.0.1:5000/loki-krawl/api/live-attacks`
and `.../api/all-ips`.

`map_on_screen` note: `main.py` clears the map strip on the dragon scene when
`ui.pages` contains `"krawl"` (the shipped `pages = ["scene","brain","tools","krawl"]`),
because the map lives on the KRAWL page. If you remove `krawl` from `pages`
the dragon draws the bottom map strip again (provided `map_on_screen` is true).

## Krawl configuration (`deploy/krawl/config.yaml`)

`scripts/setup_krawl_pi.sh` copies `deploy/krawl/config.yaml` to
`/opt/krawl/config.yaml` (Docker mounts it read-only at `/app/config.yaml`;
native copies it to `/opt/krawl/src/config.yaml`). Edit the copy in
`/opt/krawl` for your box and restart Krawl. `mode: standalone` (SQLite +
in-memory) is the only mode the installer deploys.

| Section / key | Shipped value | What it controls |
| --- | --- | --- |
| `mode` | `standalone` | `standalone` (SQLite) or `scalable` (PostgreSQL + Redis — not deployed by the script) |
| `postgres` / `redis` | `localhost:5432` / `localhost:6379` | Only used in `scalable` mode |
| `server.port` | `5000` | Krawl's HTTP port |
| `server.delay` | `100` | Base response delay in milliseconds added to answers |
| `server.server_header` / `server.server_headers` | `null` / list | Fake server header; `null` picks one of the list at random |
| `server.proxy_headers` | `[CF-Connecting-IP, X-Forwarded-For, X-Real-IP]` | Headers that carry the real client IP behind a proxy |
| `dashboard.secret_path` | `"/loki-krawl"` | Path prefix for the dashboard and `/metrics` (`null` = random; must start with `/`) |
| `dashboard.password` | `null` | Dashboard password; also `KRAWL_DASHBOARD_PASSWORD` (the installer writes a random one to `krawl.env`) |
| `dashboard.cache_warmup` / `warmup_pages` / `warmup_aggregation` | `false` / `10` / `false` | Pre-compute dashboard data instead of querying per request |
| `dashboard.top_n_min_count` | `5` | Hides top paths / user agents below this many accesses (1 disables) |
| `dashboard.domain_map_host_limit` | `200` | Max hostnames drawn for a domain link map (1–2000) |
| `dashboard.branding` (`name`, `url`, `logo`, `show_version`, `contact`) | `Krawl`, GitHub URL, `null`, `true`, `null` | Top-left wordmark on the dashboard |
| `metrics.enabled` | `true` | Exposes `/<dashboard_secret_path>/metrics`; when `false` the endpoint returns 404 and Loki shows `HTTP 404` |
| `logging.level` | `DEBUG` | DEBUG, INFO, WARNING, ERROR, CRITICAL — `DEBUG` is chatty; `INFO` is fine for a long-running Pi |
| `database.path` | `"data/krawl.db"` | SQLite path relative to Krawl's working directory (see [Where the data lives](#what-it-logs-and-where)) |
| `database.persist_suspicious_only` | `false` | `true` logs only suspicious requests (IP counters still count every request) |
| `retention.*` | see [retention](#retention-and-privacy) | How long data lives |
| `ipv6.ignore` / `ipv6.purge_existing` | `false` / `false` | Drop IPv6 (still logged to stdout, never persisted/banned/exported); purge deletes existing IPv6 rows at the 03:00 cleanup (irreversible, needs `ignore`) |
| `ignored_ips` | see [privacy](#retention-and-privacy) | Single IPs or CIDRs never tracked, banned or exported |
| `behavior.probability_error_codes` / `behavior.error_codes` | `0` / `[400, 401, 403, 404, 500, 502, 503]` | 0–100 % chance a trap page picks one of those error codes |
| `credentials.username_fields` / `credentials.password_fields` | `[username, user, login, email, log, userid, account]` / `[password, pass, passwd, pwd, passphrase]` | A POST/PUT carrying any of these form fields is logged as a credential attempt |
| `analyzer.*` | see file | Scoring thresholds and weights (attacker / good_crawler / bad_crawler / regular_user); TLSH payload clustering: `tlsh_enabled` `true`, `tlsh_cluster_threshold` `150`, `tlsh_campaign_min_events` `10`; `referer_enabled` `true` |
| `detection.yara_rules_path` / `detection.responses_path` | `rules` / `responses` | YARA rules and the fake responses for detected attacks |
| `links.*` | `5–15` chars, `5–10` per page, `max_counter: 10` | Generated decoy links (length, count per page, alphabet) |
| `crawl.infinite_pages_for_malicious` / `crawl.max_pages_limit` / `crawl.ban_duration_seconds` | `true` / `250` / `600` | Crawler loop limits and ban duration |
| `tasks.*` | e.g. `analyze_ips_batch: 2000`, `cleanup_batch: 1000` | Rows per scheduled run — "defaults are sized for a 256Mi pod" per the file's comment |
| `tarpit.enabled` / `tarpit.delay_seconds` | `false` / `5` | Opt-in slow responses + random text for crawlers — see [tuning](#tarpit-delay-and-rate-limit-tuning) |
| `ai.enabled` / `ai.provider` / `ai.api_key` / `ai.model` / `ai.timeout` / `ai.max_daily_requests` | `false` / `openrouter` / `""` / `""` / `300` / `100` | Optional LLM-composed decoy pages (also `ai.reasoning.enabled` `false`, `ai.reasoning.effort` `medium`, `ai.prompt`) |
| `map.tile_url` / `map.attribution` / `map.api_key` / `map.api_key_param` | Esri dark canvas / Esri credit / `""` / `api_key` | Basemap for the dashboard map (the browser fetches tiles) |
| `enrichment.vpndetection_enabled` / `enrichment.vpndetection_api_key` | `false` / `""` | Opt-in extra lookup per attacker IP (IPv4 only, only IPs seen after it is on) |
| `banlist.export_path` / `banlist.sources` / `banlist.refresh_interval` | empty / commented out / `3600` | Public banlist export (unauthenticated when set) and upstream banlist fetches |
| `deception.import_pages` | `true` | Imports `src/templates/deception` at startup |
| `canary.token_url` / `canary.token_tries` | `null` / `10` | Optional canary token URL |
| `backups.enabled` / `path` / `cron` | `false` / `backups` / `*/30 * * * *` | Scheduled backups |
| `custom_template_path` | commented out | Optional custom honeypot page (`{counter}` / `{content}` placeholders) |

Environment variables (in `/opt/krawl/krawl.env`, mode `600`) override the
matching config values: `KRAWL_MODE`, `KRAWL_PORT`, `KRAWL_AI_ENABLED`,
`KRAWL_METRICS_ENABLED`, `CONFIG_LOCATION`, `KRAWL_DASHBOARD_SECRET_PATH`,
`KRAWL_DASHBOARD_PASSWORD`; the file also documents `KRAWL_MAP_API_KEY`,
`KRAWL_MAP_API_KEY_PARAM`, `KRAWL_VPNDETECTION_ENABLED` and
`KRAWL_VPNDETECTION_API_KEY`. The Docker image also takes
`KRAWL_UVICORN_LIMIT_CONCURRENCY` and `KRAWL_UVICORN_BACKLOG` (both `64` in
`docker-compose.yml`).

## Tarpit, delay and rate-limit tuning

The shipped config has **no per-IP request-rate key**. What exists to slow
visitors down, keep the Pi comfortable and cap runaway loops:

| Knob | Default | Effect |
| --- | --- | --- |
| `server.delay` | `100` ms | Base delay added to every response. Raise to slow everything (e.g. `250`–`500` on a Pi); lower to `0` if you want fast trap pages. |
| `tarpit.enabled` + `tarpit.delay_seconds` | `false` / `5` s | Opt-in: trap crawlers with slow responses and random text — an extra `delay_seconds` per response while active. The real "tarpit" knob. |
| `behavior.probability_error_codes` + `behavior.error_codes` | `0` / list | Share of trap pages that pick a fake 4xx/5xx instead of a page. |
| `crawl.max_pages_limit` / `crawl.infinite_pages_for_malicious` / `crawl.ban_duration_seconds` | `250` / `true` / `600` | How far a crawler loop may wander before it is cut off, and how long a banned IP stays banned (10 min). |
| `ai.max_daily_requests` / `ai.timeout` | `100` / `300` | Hard daily cap and timeout for the optional LLM pages (if `ai.enabled`). |
| `tasks.*` | `2000`/`500`/`1000`… | Rows per scheduled task run — lower them if memory is tight, raise them if a backlog never drains. |
| Uvicorn concurrency — Docker env `KRAWL_UVICORN_LIMIT_CONCURRENCY` / `KRAWL_UVICORN_BACKLOG`; native unit `--limit-concurrency 64 --backlog 64 --workers 1` | `64` / `64` | Concurrent in-flight requests and listen backlog. Lower for a small Pi, raise for a busy VPS. |
| Container / unit memory — `mem_limit: 768m` (compose) / `MemoryMax=768M` (native unit) | `768 MB` | Hard memory ceiling; Krawl is restarted or throttled by the OS beyond it. |
| Loki side: `poll_interval_seconds` / `timeout_seconds` / `cooldown_seconds` / `alert_seconds` / `map_limit` | `10` / `3` / `30` / `12` / `40` | How hard Loki polls Krawl and how often the dragon may be scared. |

Map refresh cadence inside the feed is fixed in code: recent locations are
re-fetched at most every 30 s (`RECENT_REFRESH_SECONDS`), and an entry's
`pulse` ring lasts 20 s (`PULSE_SECONDS`).

If you expose Krawl on a public address, put it behind a reverse proxy or
firewall rule set for connection limits — the knobs above only shape what
Krawl answers.

## Reading the data: `shared_state["krawl_map"]` and the KRAWL page

### `shared_state["krawl"]` / `shared_state["krawl_honeypot"]`

Published every tick by the plugin (`on_tick` writes `shared_state["krawl"]`);
`main.py` copies the same snapshot into `frame_state["krawl_honeypot"]`.
`/api/status` exposes the same block under `"krawl"` (built from `krawl` then
`krawl_honeypot`).

```json
{
  "enabled": true,
  "online": true,
  "total_attacks": 6,
  "honeypot_triggers": 4,
  "credentials_captured": 1,
  "attackers": 3,
  "accesses": 6,
  "last_trigger": 1798765432.12,
  "last_error": null,
  "alert_active": false,
  "alert_message": ""
}
```

| Field | Meaning |
| --- | --- |
| `enabled` | Config flag the plugin was created with |
| `online` | Last metrics fetch succeeded |
| `total_attacks` | `krawl_attack_detections_total` summed over all `attack_type` labels |
| `honeypot_triggers` | `krawl_honeypot_triggers_total` |
| `credentials_captured` | `krawl_credentials_captured_total` |
| `attackers` | `krawl_clients_total{category="attacker"}` gauge |
| `accesses` | `krawl_accesses_total` |
| `last_trigger` | Wall-clock time (`time.time()`) of the last sample where one of the three trigger counters rose, or `null` |
| `last_error` | `"HTTP 404"`, `"HTTP 500"`, the URLError reason, or another short message; `null` when online |
| `alert_active` | `true` while the scared alert window (`alert_seconds` since the last alert) is open |
| `alert_message` | `"KRAWL ALERT: N traps, N attacks, N logins"` from the last alert, `""` before one |

The plugin also parses `krawl_unique_ips_total` and `krawl_honeypot_ips_total`
into its sample; only the fields above are kept in the published snapshot.

Alert rules worth knowing: the **first** good sample is a silent baseline
(no alert, `last_trigger` stays `null`); an alert fires when
`honeypot_triggers`, `attack_detections` or `credentials_captured` rises since
the last sample, at most once per `cooldown_seconds`; any of the three going
**down** (Krawl restart) rebases the baseline with no alert.

### `shared_state["krawl_map"]`

`main.py` calls `krawl_honeypot.map_snapshot()` at most every 0.5 s and puts the
result into `shared_state["krawl_map"]` (the KRAWL page reads it; the web
route `/api/krawl/map` calls the same snapshot).

```json
{
  "enabled": true,
  "online": true,
  "source": "api",
  "error": "",
  "updated": 1798765432.5,
  "version": 12,
  "entries": [
    {
      "ip": "203.0.113.7",
      "city": "Berlin",
      "country": "DE",
      "lat": 52.52,
      "lon": 13.405,
      "local": false,
      "requests": 5,
      "category": "attacker",
      "last_seen": 1798765400.0,
      "label": "Berlin, DE",
      "age": 32,
      "pulse": 2.4
    }
  ]
}
```

| Field | Meaning |
| --- | --- |
| `enabled` | `false` when `map_enabled = false` (or the plugin is disabled): `entries` is empty and the KRAWL page shows `krawl map off — waiting for map data` |
| `online` | The map source answered |
| `source` | `"api"` (Krawl dashboard API) or `"database"` (read-only SQLite fallback); `""` when failed |
| `error` | Empty when online; otherwise `"Krawl is unreachable"`, `"Krawl returned HTTP N"`, `"Krawl requires a login for locations"` (401/403), `"Krawl locations are unavailable"` |
| `updated` / `version` | Epoch of the last store; `version` bumps when entries change or online flips |
| `entries[].ip` | Normalised IP (IPv4-mapped IPv6 folded to IPv4) |
| `entries[].city` / `country` | Cleaned text (city ≤ 40 chars, 2-letter country code) — empty for `local` entries |
| `entries[].lat` / `lon` | Coordinates from Krawl; `null` for local entries and when unknown |
| `entries[].local` | Private/loopback/link-local/CGNAT address (see the network list below): shown as `local` with no coordinates |
| `entries[].requests` | `total_requests` from Krawl |
| `entries[].category` | `attacker`, `bad_crawler`, `timed_out` are hostile; rows that triggered a honeypot are forced to `attacker` |
| `entries[].last_seen` | Epoch seconds (naive-UTC timestamps are detected and converted) |
| `entries[].label` | `"City, CC"`, `"City"`, `"CC"`, `"Unknown location"` or `"local"` |
| `entries[].age` | Seconds since `last_seen` at snapshot time (added on every `snapshot()` call) |
| `entries[].pulse` | Seconds since the entry's `(last_seen, requests)` changed, for ≤ 20 s, else `null` |

Where the entries come from (`dragon/attacker_feed.py`):

1. `GET <base>/api/live-attacks?limit=<map_limit>` — everything there is
   treated as hostile.
2. `GET <base>/api/all-ips?page_size=<map_limit>&sort_by=last_seen&sort_order=desc`
   — kept rows: `has_triggered_honeypot`, or category `attacker`/`bad_crawler`/`timed_out`,
   or a local address with an unknown category. Refreshed at most every 30 s
   (or immediately when live hits changed).
3. If both calls fail, read `ip_stats` from the SQLite file read-only, trying
   `map_db_path` first when set, then `/opt/krawl/src/data/krawl.db` and
   `/opt/krawl/data/krawl.db` (`ip`, `latitude`, `longitude` required; other
   columns optional).
4. Otherwise `online: false` with the error above. The previous entries stay
   in the snapshot.

Local networks (`is_local_ip`): `0.0.0.0/8`, `10.0.0.0/8`, `100.64.0.0/10`,
`127.0.0.0/8`, `169.254.0.0/16`, `172.16.0.0/12`, `192.168.0.0/16`, `::1/128`,
`fc00::/7`, `fe80::/10`. Responses are capped at 512 KiB.

### The KRAWL page on the screen

On the 480×320 TFT the page is header + world map (left) + entry list (right),
as described in [How it fits the game](#how-it-fits-the-game). The device
pager shows it as the 4th page (`◀ 4/4 krawl ▶`) when `[plugins.display] pages`
contains `"krawl"` (the shipped default is `["scene","brain","tools","krawl"]`;
aliases `map` and `crawl` resolve to `krawl`; a config still carrying the old
three-page default is upgraded to include it). `ui.page_lines("krawl")` returns
the lines drawn last frame.

### The dashboard

- **Krawl tab:** `<section id="pane-krawl">` with `<section id="kmap-card">`;
  `templates/krawl_map.js` polls `/api/krawl/map` every 5 s (paused while the
  tab is hidden), loads `/api/krawl/land` once (`{"scale": 2, "rings": [...]}`
  from `dragon/world_land.py` — cached for a day), and draws Esri tiles with
  `attacker` `#ff5c52`, `bad_crawler` `#f2a63b`, `local` `#60a5fa`. Meta line:
  `N recent attackers`, or the error plus `· showing last known data`;
  the empty state says `No located attackers yet`.
- All three routes sit behind the same Basic auth and allowed-client check as
  the rest of the web UI (`[ui.web]` `username`/`password`, port `8082`).

## What it logs and where

**Loki's lines** (logger `loki.krawl`, INFO to journald via
`loki.service`):

| Message | When |
| --- | --- |
| `[Krawl] polling <url> every <n>s` | Plugin start |
| `[Krawl] dashboard_secret_path is empty; metrics URL is <url>` | Warning when no secret is set and the url is not a `/metrics` URL |
| `[Krawl] metrics unreachable: <reason>` | Online → offline transition (warning); repeats are debug only |
| `[Krawl] scared dragon alert: <msg>` | An alert fired |
| `[Krawl] disabled in config; skipping start` | `enabled = false` |
| `[Krawl] stopped` | Plugin stop |
| `[Krawl] attacker map could not start` / `could not attach the attacker map to the screen` / `poll failed` / `dragon alert failed` | Exception paths (with traceback) |

Read them with `sudo journalctl -u loki.service -f` or the dashboard's Logs
panel (the in-memory ring buffer, `shared_state["logs"]`, resets on restart).

**Krawl's logs:** `sudo docker logs -f loki-krawl` (json-file driver, 10 MB ×
3 in `docker-compose.yml`) or `sudo journalctl -u loki-krawl.service -f`.
`logging.level` is `DEBUG` in the shipped `config.yaml`; set `INFO` if the
journal gets noisy. The Docker deployment mounts `/opt/krawl/logs` at
`/app/logs`; the native unit runs with `WorkingDirectory=/opt/krawl/src`.

**Where the data lives:**

| Item | Docker | Native |
| --- | --- | --- |
| SQLite database (`database.path: data/krawl.db`) | `/opt/krawl/data/krawl.db` (volume `./data:/app/data`) | `/opt/krawl/src/data/krawl.db` (working dir `/opt/krawl/src`) |
| Logs dir | `/opt/krawl/logs` (volume `./logs:/app/logs`) | `/opt/krawl/src` working dir; logs go to journald |
| Config | `/opt/krawl/config.yaml` (read-only mount) | `/opt/krawl/src/config.yaml` and `/opt/krawl/config.yaml` (`setup` copies both) |
| Env file | `/opt/krawl/krawl.env` (mode 600) | `/opt/krawl/krawl.env` (mode 600; `EnvironmentFile` of the unit) |
| Unit / container | container `loki-krawl` | `/etc/systemd/system/loki-krawl.service` |

Loki's plugin keeps **no state file**: the alert baseline is in memory, so a
Loki restart re-baselines silently (no replay of old hits).

## Retention and privacy

`retention` in `deploy/krawl/config.yaml` — durations accept `12h`, `30d`,
`2w`, `6m`, `1y`:

| Key | Shipped value | What it removes |
| --- | --- | --- |
| `non-suspicious` | `30d` | Non-suspicious logs, clean IPs and their category history |
| `recheck-suspicious` | `30d` | Age at which suspicious logs are re-checked against current rules |
| `re-evaluate-interval` | `5d` | Re-score IPs whose last analysis is older than this |
| `uninteresting` | `7d` | Random-path GETs from crawlers |
| `overall` | `null` | Hard cap on ALL data, attack evidence included; `null` = keep forever |

Privacy notes:

- **What gets stored.** Access rows and IP stats (with the geolocation Krawl
  fetched for public IPs), credential attempts when a POST/PUT uses one of the
  `credentials.*` field names, captured payload metadata and TLSH hashes,
  YARA detections. `database.persist_suspicious_only: false` means every
  request is persisted; set it `true` to store only suspicious ones (the IP
  counters still count everything).
- **LAN addresses are tracked on purpose in this copy.** `ignored_ips` holds
  `127.0.0.0/8`, `169.254.0.0/16`, `0.0.0.0/8`, `100.64.0.0/10`, `::1/128`,
  `fc00::/7`, `fe80::/10` only — the file's comment notes that Krawl's default
  also ignores `10/8`, `172.16/12` and `192.168/16` and that they were left
  out so home-lab scanners on the LAN show up (as `local` entries, without
  coordinates). Add those three back if you do not want LAN hosts logged, or
  keep port 5000 off your LAN (`ipv6.ignore: true` does the same for IPv6).
- **Who sees what.** Krawl itself sends attacker IPs to ip-api.com for
  geolocation (and to VPNDetection only if `enrichment.vpndetection_enabled`
  is turned on). The map tiles are fetched by the browser viewing the
  dashboard from Esri (`map.tile_url`). Loki never calls out to the internet
  for Krawl: it only talks to `url` on the local machine.
- **Permissions.** `/opt/krawl/krawl.env` is mode `600`; the native install
  runs as the `krawl` system user and owns `/opt/krawl`; the Docker install
  chowns `data` and `logs` to `1000:1000`; Krawl's SQLite file is private to
  its user (`mode 600` per `dragon/attacker_feed.py`), which is why Loki asks
  the dashboard API first and only falls back to reading the file when it can.
- **Never commit the data.** `deploy/krawl/data/`, `deploy/krawl/logs/`,
  `deploy/krawl/backups/`, `krawl.env` and `*.db` are gitignored, and
  `tools/repo_audit.py` flags them (see [RELEASE.md](RELEASE.md)). Backups
  (`backups.enabled: false`) write under `backups` next to the data.
- **Turning it off for a while:** stop the service (above) and/or set
  `enabled = false` in `[main.plugins.krawl_honeypot]`; delete the DB with
  `sudo rm /opt/krawl/data/krawl.db` (Docker) or `/opt/krawl/src/data/krawl.db`
  (native) when you want the history gone.

## Legal note

The same notice as the rest of Loki applies — read [LEGAL.md](LEGAL.md)
(short version [NOTICE.md](../NOTICE.md)): everything is provided "as is",
for lawful use, and the operator is responsible for how and where the
honeypot runs. A honeypot records other people's IP addresses, request paths
and anything they type into the decoy forms, so:

- Run it on hardware and networks you own or are allowed to monitor; an
  internet-facing honeypot attracts exactly the traffic you are inviting.
  Authorised testing (your own lab, an engagement, a CTF range) is the safe
  way to learn the stack — the notice is explicit that permission is the
  difference between a demo and a case file.
- The laws the notice maps out for logging traffic and access (18 U.S.C.
  § 1030 CFAA, § 2511 ECPA, § 2701 stored communications, the UK Computer
  Misuse Act 1990, and their equivalents elsewhere) all apply to honeypot
  capture too. Nothing in this guide is legal advice.
- Captured credentials are evidence of someone's attempt, not your accounts:
  do not reuse them. `banlist.export_path` is an unauthenticated public
  download when set — leave it empty unless you mean it.
- If Krawl runs on a VPS, check the provider's acceptable-use rules first.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Chip reads `KRAWL offline`; `/api/status` → `krawl.last_error` = `"HTTP 404"` | `dashboard_secret_path` ≠ Krawl `dashboard.secret_path` / `KRAWL_DASHBOARD_SECRET_PATH`, or `metrics.enabled` is false (404) | Make them match; `curl -s http://127.0.0.1:5000/loki-krawl/metrics \| head` and check the secret in both `config.toml` and `/opt/krawl/krawl.env`; restart Loki |
| `last_error` = `"Krawl is unreachable"` or a URLError reason | Krawl is stopped, not on the port, or a firewall blocks localhost | `docker ps --filter name=loki-krawl` / `systemctl status loki-krawl.service`; `ss -ltnp \| grep 5000`; check Krawl logs |
| `last_error` = `"Krawl returned HTTP 500"` (or any 5xx) | Krawl itself failed | Read `loki-krawl` logs; restart it; check disk space for `krawl.db` |
| Tools tile `FB honeypot not reporting` / no `KRAWL` chip | Plugin not loaded or disabled | Check `[main.plugins.krawl_honeypot] enabled` and `[plugins.krawl_honeypot] enabled`; restart `loki.service`; look for `[Krawl]` lines in the journal |
| KRAWL page says `krawl map off — waiting for map data` | `map_enabled = false` or plugin disabled | Set `map_enabled = true`; restart Loki |
| KRAWL page says `krawl offline — waiting for attacker hits` / header `offline` | Metrics fetch is failing (above) | Fix `last_error` |
| Header `online`, page says `no attacker locations yet` | Krawl has no located entries yet (private IPs become `local` entries; some wait for geolocation) | Send a request from a public-IP host, or wait for Krawl's enrichment; check `/api/krawl/map` |
| Map error `"Krawl requires a login for locations"` | Krawl's dashboard API answered 401/403 for `/api/live-attacks` or `/api/all-ips` | Loki tries the read-only SQLite fallback (`/opt/krawl/src/data/krawl.db`, `/opt/krawl/data/krawl.db`); if that file is not readable, set `map_db_path` to a readable copy or leave the map on the error state |
| No scared alert even though hits arrive | First sample is a baseline; or within `cooldown_seconds`; or Krawl restarted (counter reset rebases) | Wait for the next rise after the cooldown; check `last_trigger` / `alert_active` |
| Dragon does not react to alerts | `loki_animation` disabled or dragon not on the scene | `[plugins.loki_animation] enabled = true` and `[plugins.display] scene` includes the dragon (`both`) |
| No `krawl` page on the TFT | `[plugins.display] pages` has no `krawl` (or alias `map`/`crawl`) | Use the shipped `pages = ["scene", "brain", "tools", "krawl"]`; a legacy 3-page default upgrades automatically |
| `setup_krawl_pi.sh`: `Krawl needs Python 3.13 or newer` | Native method on an older Python | Use Docker (`KRAWL_METHOD=docker`) or a newer OS release |
| `setup_krawl_pi.sh`: `Metrics endpoint did not respond yet` | Krawl still starting, wrong port, or compose pull failed | `docker logs loki-krawl` / `journalctl -u loki-krawl.service`; re-run `./loki-setup krawl` |
| `[KRAWL] dashboard_secret_path was not found in <file>` | Loki's `config.toml` has no `[main.plugins.krawl_honeypot]` table/key | Copy the `[main.plugins.krawl_honeypot]` block from `config.example.toml` and set `dashboard_secret_path` |
| Port 5000 already in use | Another service | Change `server.port` in `/opt/krawl/config.yaml`, `KRAWL_PORT` in `/opt/krawl/krawl.env` (and the compose env / native unit command), and `[main.plugins.krawl_honeypot] url` in Loki; restart both |
| Krawl eating memory / CPU | DEBUG logging, big retention, slow tarpit, big batches | `logging.level` `INFO`; set `retention.overall`; tune `tasks.*`; lower concurrency; the 768 MB limit is the backstop |

## How it fits the game-only install

- The default `./loki-setup` run (and a plain clone + `python main.py`) never
  runs the `krawl` step: `krawl` is the only step marked optional, and is
  opt-in via `--with-krawl`, `--all` or naming it (`./loki-setup krawl`).
- Without Krawl installed the plugin still loads (`enabled` is true by
  default) and simply stays offline: chip `KRAWL offline`, tile `FB honeypot
  offline` / `start krawl on :5000`, KRAWL page `krawl offline — waiting for
  attacker hits`. No crash, no error spam (the unreachable warning is logged
  once per online→offline transition; repeats are debug).
- Set `enabled = false` in `[main.plugins.krawl_honeypot]` if you want the
  chip and polling gone entirely on a game-only box.
- Krawl never installs anything into the game path, and uninstalling it
  (`sudo rm -rf /opt/krawl` + the systemd/docker cleanup above) leaves Loki
  on the offline behaviour above.
- If you later want the capture-engine side instead, that is a different
  stack: see [README.md](../README.md) and [SETUP.md](SETUP.md).

## Quick reference

| Thing | Value |
| --- | --- |
| Krawl HTTP (trap server) | `http://<pi>:5000/` |
| Krawl dashboard | `http://<pi>:5000/loki-krawl/` (password in `/opt/krawl/krawl.env`) |
| Krawl metrics | `http://127.0.0.1:5000/loki-krawl/metrics` |
| Loki dashboard Krawl tab | `http://<pi>:8082/#krawl` |
| Loki JSON | `/api/status` → `krawl`; `/api/krawl/map`; `/api/krawl/land` |
| Loki config | `[main.plugins.krawl_honeypot]` in `config.toml` (see `config.example.toml`) |
| Loki state | `shared_state["krawl"]`, `shared_state["krawl_honeypot"]`, `shared_state["krawl_map"]` |
| Install | `./loki-setup --with-krawl` → `scripts/setup_krawl_pi.sh` → `/opt/krawl` |
| Native unit | `loki-krawl.service` (`/etc/systemd/system/loki-krawl.service`) |
| Docker container | `loki-krawl` (`deploy/krawl/docker-compose.yml` → `/opt/krawl/docker-compose.yml`) |
| DB (Docker / native) | `/opt/krawl/data/krawl.db` / `/opt/krawl/src/data/krawl.db` |
| Env file | `/opt/krawl/krawl.env` (mode 600) |

## Related docs

- [deploy/krawl/README.md](../deploy/krawl/README.md) — the deployment files in this repo and how they map to `/opt/krawl`.
- [SETUP.md](SETUP.md) — `./loki-setup` steps and flags (section 8 — Krawl honeypot).
- [LEGAL.md](LEGAL.md) / [NOTICE.md](../NOTICE.md) — creator, liability and use disclaimer.
- [companions.md](companions.md) — how Krawl hits turn into quips, XP and the AI reward.
- [screenshots/README.md](screenshots/README.md) — `pages/krawl.png` and the demo data behind it.
- [RELEASE.md](RELEASE.md) — what must never be committed (Krawl DB, logs, `krawl.env`).
- [README.md](../README.md) — the game and the rest of the plugin stack.
