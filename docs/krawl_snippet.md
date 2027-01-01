# Krawl snippet for README.md (for the docs pass)

Drop-in section for `README.md` — the links inside the paste block are root-relative as README links are (`docs/KRAWL.md`, `deploy/krawl/README.md`). Suggested spot: a new `## Krawl honeypot (optional)`
between `## Web UI` and `## Configuration` (or beside `## BadUSB` — either reads
fine). The fenced block below is paste-ready; the three list lines after it are
for the existing `## Documentation` and `## Configuration` lists.

Where every fact comes from: `plugins/krawl_honeypot.py`, `loki_ui.py`,
`loki_tiles.py`, `web_ui.py`, `scripts/setup_krawl_pi.sh`, `deploy/krawl/*` and
`docs/KRAWL.md`.

--- PASTE FROM HERE ---

## Krawl honeypot (optional)

[Krawl](https://github.com/BlessedRebuS/Krawl) is a separate web honeypot Loki can poll: decoy HTTP on port 5000 that logs whoever knocks, while `krawl_honeypot.py` turns its counters into the game. It ships as an optional step of the installer — a game-only install never runs it:

```bash
./loki-setup --with-krawl      # Krawl in /opt/krawl (Docker when available, else native venv + loki-krawl.service)
```

| Where | What you see |
| --- | --- |
| `krawl` screen page | Attacker world map + recent entries (`shared_state["krawl_map"]`), header `KRAWL online · N hits · M creds · K on map` |
| Scared dragon | A new `honeypot_triggers` / `attack_detections` / `credentials_captured` count → `KRAWL ALERT: N traps, N attacks, N logins` (12 s, throttled by `cooldown_seconds` 30 s) |
| KRAWL tile / dock chip | `online · N hits`, `M creds captured`; `KRAWL online N hits M creds` |
| Companions | `krawl` voice, `+1` useful, `xp_krawl` (2) XP per new hit → A2C brain `reward_companion` |
| Dashboard **Krawl** tab | The same map + recent attackers, polled from `/api/krawl/map` every 5 s |

Loki polls `http://127.0.0.1:5000/<dashboard_secret_path>/metrics` (default `/loki-krawl/metrics`) every `poll_interval_seconds` (10 s). Config is `[main.plugins.krawl_honeypot]` in `config.toml`: `enabled`, `url`, `dashboard_secret_path`, `poll_interval_seconds`, `timeout_seconds`, `cooldown_seconds`, `alert_seconds`, plus the optional `map_enabled`, `map_on_screen`, `map_limit`, `map_db_path`. It logs and serves decoys only — no outbound to visitors; with Krawl stopped (or `enabled = false`) Loki just shows `KRAWL offline` and the rest of the game carries on.

Full operator guide: [`docs/KRAWL.md`](docs/KRAWL.md) — install and start/stop, every Loki and Krawl key, tarpit and rate-limit tuning, what it logs and where, retention/privacy, legal note and troubleshooting. The deployment files (`config.yaml`, `docker-compose.yml`, `krawl.env.example`) are described in [`deploy/krawl/README.md`](deploy/krawl/README.md).

--- PASTE TO HERE ---

## Lines to add to the README lists

In `## Documentation` (next to `docs/SETUP.md` or `docs/control_plane.md`):

```markdown
- [`docs/KRAWL.md`](docs/KRAWL.md) — Krawl honeypot operator guide: install and start/stop, config keys, tarpit/rate-limit tuning, logs, privacy, troubleshooting
```

In `## Configuration` (one bullet among the `[plugins.*]` lines):

```markdown
- `[main.plugins.krawl_honeypot]` — Krawl honeypot poller: `enabled`, `url` (default `http://127.0.0.1:5000`), `dashboard_secret_path`, `poll_interval_seconds` (10), `timeout_seconds` (3), `cooldown_seconds` (30), `alert_seconds` (12), plus the optional `map_enabled`, `map_on_screen`, `map_limit` (40), `map_db_path`; `[plugins.krawl_honeypot]` overrides matching keys (see `docs/KRAWL.md`)
```

Optional small edit to the existing `## Plugins` bullet:

```markdown
- `krawl_honeypot.py` — polls a Krawl web honeypot's metrics, alerts the dragon on new triggers and feeds the Krawl attacker map (see [`docs/KRAWL.md`](docs/KRAWL.md) and `[main.plugins.krawl_honeypot]`)
```

Notes for the merge: `config.example.toml` already carries the seven
`[main.plugins.krawl_honeypot]` keys (`enabled`, `url`,
`dashboard_secret_path`, `poll_interval_seconds`, `timeout_seconds`,
`cooldown_seconds`, `alert_seconds`); the `map_*` keys are code defaults only.
The `## Web UI` section's `/api/status` sentence (`krawl` is already listed
among the blocks it returns) needs no change, and neither does section 8 of
`docs/SETUP.md` (it already covers the `--with-krawl` install — link
`docs/KRAWL.md` from it if you want).
