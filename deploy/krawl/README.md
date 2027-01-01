# Krawl deployment files

This folder holds the three files `scripts/setup_krawl_pi.sh` copies to
`/opt/krawl` when you install the optional Krawl honeypot (`./loki-setup --with-krawl`).
It is the deployment template, not the live config: edit `/opt/krawl/...` on
the Pi, not these files (unless you are changing what new installs get).

The full operator guide — what Krawl does, every config key, tarpit and
rate-limit tuning, logs, retention/privacy, legal note, troubleshooting — is
[docs/KRAWL.md](../../docs/KRAWL.md). Installation through `loki-setup` is
section 8 of [docs/SETUP.md](../../docs/SETUP.md).

| File | Installed as | What it is |
| --- | --- | --- |
| `config.yaml` | `/opt/krawl/config.yaml` — Docker mounts it read-only at `/app/config.yaml`; native also copies it to `/opt/krawl/src/config.yaml` | Krawl standalone config: `mode: standalone`, `server.port: 5000`, `dashboard.secret_path: "/loki-krawl"`, `metrics.enabled: true`, AI off (`ai.enabled: false`), tarpit off (`tarpit.enabled: false`, `delay_seconds: 5`), VPNDetection off, SQLite at `data/krawl.db`, retention `30d/30d/5d/7d` with `overall: null`, enrichment via ip-api.com (Esri map tiles for the dashboard) |
| `docker-compose.yml` | `/opt/krawl/docker-compose.yml` (Docker method only) | Service `krawl` — container `loki-krawl`, image `ghcr.io/blessedrebus/krawl:latest`, `network_mode: host`, `restart: unless-stopped`, `stop_grace_period: 45s`, `mem_limit: 768m`, `env_file: ./krawl.env`; mounts `./config.yaml:/app/config.yaml:ro`, `./data:/app/data`, `./logs:/app/logs`; `logging` json-file `max-size: 10m`, `max-file: 3`; environment `CONFIG_LOCATION=/app/config.yaml`, `KRAWL_MODE=standalone`, `KRAWL_PORT=5000`, `KRAWL_AI_ENABLED=false`, `KRAWL_METRICS_ENABLED=true`, `KRAWL_UVICORN_LIMIT_CONCURRENCY=64`, `KRAWL_UVICORN_BACKLOG=64` |
| `krawl.env.example` | Template for `/opt/krawl/krawl.env` (mode `600`, gitignored) | `KRAWL_DASHBOARD_SECRET_PATH=/loki-krawl` and `KRAWL_DASHBOARD_PASSWORD=change-me` — placeholders only |

## How they get installed

```bash
./loki-setup --with-krawl     # or: ./loki-setup krawl
```

runs `scripts/setup_krawl_pi.sh`, which:

1. Picks `docker` (when `docker` and `docker compose` v2 exist) or `native`,
   overridable with `KRAWL_METHOD=docker|native`.
2. Creates `/opt/krawl/data`, `/opt/krawl/logs`, `/opt/krawl/backups` and copies
   `config.yaml` there.
3. Writes `/opt/krawl/krawl.env` (mode `600`) — `KRAWL_DASHBOARD_SECRET_PATH`
   (default `/loki-krawl`), a generated `KRAWL_DASHBOARD_PASSWORD` (unless you
   pass one), `KRAWL_MODE=standalone`, `KRAWL_PORT=5000`,
   `KRAWL_AI_ENABLED=false`, `KRAWL_METRICS_ENABLED=true`,
   `CONFIG_LOCATION=/opt/krawl/config.yaml`.
4. **Docker:** copies `docker-compose.yml` and `krawl.env` to `/opt/krawl`,
   `chown -R 1000:1000` on `data` and `logs`, pulls the image and runs
   `docker compose … up -d` (container `loki-krawl`).
   **Native:** needs Python ≥ 3.13; clones
   `https://github.com/BlessedRebuS/Krawl.git` into `/opt/krawl/src`, builds
   `/opt/krawl/venv`, creates the `krawl` system user and installs
   `/etc/systemd/system/loki-krawl.service` (uvicorn `app:app` on
   `0.0.0.0:5000`, `--workers 1 --limit-concurrency 64 --backlog 64
   --no-server-header --no-access-log`, `MemoryMax=768M`, `Restart=on-failure`).
5. Sets `dashboard_secret_path` in the `[main.plugins.krawl_honeypot]` section
   of `/opt/loki/config.toml` (or `<repo>/config.toml`) to the same value.
6. Polls `http://127.0.0.1:5000/<secret>/metrics` for up to 60 s and prints
   the dashboard path, password and metrics URL.

Restart Loki afterwards: `sudo systemctl restart loki.service`.

Overrides for the installer: `KRAWL_METHOD` (`docker`/`native`),
`KRAWL_INSTALL_DIR` (default `/opt/krawl`), `LOKI_DIR` (default `/opt/loki`),
`KRAWL_DASHBOARD_SECRET_PATH` (default `loki-krawl`),
`KRAWL_DASHBOARD_PASSWORD` (default: generated `secrets.token_urlsafe(18)`).

## Docker by hand (without the script)

```bash
sudo mkdir -p /opt/krawl
sudo cp deploy/krawl/config.yaml deploy/krawl/docker-compose.yml /opt/krawl/
sudo cp deploy/krawl/krawl.env.example /opt/krawl/krawl.env
sudo nano /opt/krawl/krawl.env          # change KRAWL_DASHBOARD_PASSWORD (and the secret path if you like)
sudo chmod 600 /opt/krawl/krawl.env
sudo docker compose -f /opt/krawl/docker-compose.yml --project-directory /opt/krawl up -d
```

Then make Loki match: in `config.toml` set
`[main.plugins.krawl_honeypot] dashboard_secret_path = "loki-krawl"` (the value
without the leading slash), `url = "http://127.0.0.1:5000"`, and
`sudo systemctl restart loki.service`. `docker compose` reads `./krawl.env`
next to the compose file (`env_file`); without it `up` fails, so copy it from
`krawl.env.example` first.

## Ports and paths

| What | Docker | Native |
| --- | --- | --- |
| Krawl HTTP (decoy server + dashboard) | `0.0.0.0:5000` (`network_mode: host`) | `0.0.0.0:5000` (uvicorn `--host 0.0.0.0 --port 5000`) |
| Metrics | `http://127.0.0.1:5000/loki-krawl/metrics` | same |
| Dashboard | `http://<pi>:5000/loki-krawl/` (password in `krawl.env`) | same |
| Config | `/opt/krawl/config.yaml` → `/app/config.yaml` (ro) | `/opt/krawl/config.yaml` and `/opt/krawl/src/config.yaml` |
| Env file | `/opt/krawl/krawl.env` (600) | `/opt/krawl/krawl.env` (600, `EnvironmentFile`) |
| SQLite (`database.path: data/krawl.db`) | `/opt/krawl/data/krawl.db` (`./data:/app/data`) | `/opt/krawl/src/data/krawl.db` |
| Logs | `/opt/krawl/logs` (`./logs:/app/logs`) + `docker logs loki-krawl` (json-file 10 MB × 3) | `journalctl -u loki-krawl.service` |
| Unit / container | container `loki-krawl` (`restart: unless-stopped`) | `/etc/systemd/system/loki-krawl.service` |
| Loki web UI / API | `:8082` (`[ui.web] port`) | `:8082` |

## Environment variables

| Variable | Where | Meaning |
| --- | --- | --- |
| `KRAWL_DASHBOARD_SECRET_PATH` | `krawl.env`, `krawl.env.example` | Dashboard + metrics path segment (`/loki-krawl`); must equal Loki's `dashboard_secret_path` and `config.yaml` `dashboard.secret_path` |
| `KRAWL_DASHBOARD_PASSWORD` | `krawl.env`, `krawl.env.example` | Dashboard password (`change-me` in the example — never commit a real one) |
| `KRAWL_MODE` | `krawl.env`, compose environment | `standalone` |
| `KRAWL_PORT` | `krawl.env`, compose environment | `5000` |
| `KRAWL_AI_ENABLED` | `krawl.env`, compose environment | `false` (no LLM calls) |
| `KRAWL_METRICS_ENABLED` | `krawl.env`, compose environment | `true` — the `/<secret>/metrics` endpoint Loki polls |
| `CONFIG_LOCATION` | `krawl.env`, compose environment | `/opt/krawl/config.yaml` → `/app/config.yaml` inside the container |
| `KRAWL_UVICORN_LIMIT_CONCURRENCY`, `KRAWL_UVICORN_BACKLOG` | `docker-compose.yml` environment | `64` each — concurrent requests and listen backlog (`--limit-concurrency 64 --backlog 64` in the native unit) |
| `KRAWL_MAP_API_KEY`, `KRAWL_MAP_API_KEY_PARAM` | documented in `config.yaml` comments | Optional tile-provider key (`map.api_key` / `map.api_key_param`) |
| `KRAWL_VPNDETECTION_ENABLED`, `KRAWL_VPNDETECTION_API_KEY` | documented in `config.yaml` comments | Optional extra IP lookup (`enrichment.vpndetection_*`, off by default) |

## Knobs you are most likely to change in the deployed `config.yaml`

Edit `/opt/krawl/config.yaml` (or `/opt/krawl/src/config.yaml` for native, which
is the file Krawl actually reads) and restart Krawl (`sudo docker restart
loki-krawl` or `sudo systemctl restart loki-krawl.service`).

| Key | Shipped | Why change it |
| --- | --- | --- |
| `server.port` | `5000` | Move off 5000 (also update `KRAWL_PORT`, the compose environment / unit command, and Loki's `url`) |
| `server.delay` | `100` ms | Slow every response down or speed the trap pages up |
| `tarpit.enabled` / `tarpit.delay_seconds` | `false` / `5` s | Turn on the slow "tarpit" for crawlers and pick the extra delay |
| `retention.overall` and the other `retention.*` windows | `null` (`keep forever`), `30d/30d/5d/7d` | Cap how long captured data stays |
| `logging.level` | `DEBUG` | `INFO` for a quieter journal |
| `metrics.enabled` | `true` | Keep it `true` — Loki's KRAWL page and alerts depend on `/<secret>/metrics` (404 without it) |
| `ignored_ips` | loopback/link-local/CGNAT only | The RFC1918 ranges (`10/8`, `172.16/12`, `192.168/16`) were left out on purpose so LAN scanners show as `local` entries — add them back if you do not want LAN hosts tracked |
| `database.persist_suspicious_only` | `false` | `true` stores only suspicious requests (IP counters still count everything) |
| `ai.enabled` / `ai.api_key` / `ai.model` | `false` / `""` / `""` | Optional LLM-composed decoy pages (off by default; `ai.max_daily_requests` 100) |
| `enrichment.vpndetection_enabled` | `false` | Opt-in VPN/Tor lookup for attacker IPs |
| `banlist.export_path` | empty | Public unauthenticated banlist download when set — leave empty unless you mean it |

Every key, default and effect is tabulated in
[docs/KRAWL.md](../../docs/KRAWL.md#krawl-configuration-deploykrawlconfigyaml).

## Secrets: what stays out of git

- `krawl.env` (the real one, with the dashboard password) is gitignored, as
  are `deploy/krawl/data/`, `deploy/krawl/logs/` and `deploy/krawl/backups/`;
  only `krawl.env.example` ships (placeholders `loki-krawl` / `change-me`).
- `*.db`, `logs/` and `krawl.env` are flagged by `tools/repo_audit.py` — see
  [docs/RELEASE.md](../../docs/RELEASE.md) for the release checklist.
- The captured database holds attacker IPs, geolocation and credential
  attempts; treat `/opt/krawl/data/krawl.db` (Docker) or
  `/opt/krawl/src/data/krawl.db` (native) as sensitive and delete it when you
  no longer want the history.

## Related

- [docs/KRAWL.md](../../docs/KRAWL.md) — operator guide: what Krawl does and does not do, install/start/stop, config keys, tarpit and rate-limit tuning, reading `shared_state["krawl_map"]` and the KRAWL page, logs, retention/privacy, legal note, troubleshooting.
- [docs/SETUP.md](../../docs/SETUP.md) — `./loki-setup` guide (section 8 covers Krawl).
- [docs/RELEASE.md](../../docs/RELEASE.md) — what must never be committed.
- [scripts/setup_krawl_pi.sh](../../scripts/setup_krawl_pi.sh) — the installer that deploys these files.
