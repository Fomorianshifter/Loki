# Live Loki control plane

The scene page shows the current companion as a live control panel: one status
line of what Loki is doing right now plus tappable pills (SCAN, MSF, FIX, CRK)
that run real capture actions. This page describes the data and HTTP API
behind it.

| Piece | File | What it does |
| --- | --- | --- |
| State mirror, action queue, actions | `plugins/loki_controls.py` | plugin `loki_controls` (auto-discovered, on by default): publishes `shared_state["loki_controls"]`, `shared_state["control_queue"]` and `shared_state["control_action"]` | 
| HTTP routes | `loki_control_api.py` | `/api/controls`, `/api/live`, `/api/control/<id>` on the normal web UI port |
| Scene pills / hit rects | `loki_ui.py` | reads `loki_controls`, draws the status line + up to 4 pills, exposes `ui.state["control_buttons"]` / `ui.state["controls"]` |
| Companion narration | `plugins/companions.py` | speaks `live.doing` as its status and quips once per `live.last_event.id` |
| Tests | `tests/test_loki_controls.py` | mirror, flags, actions, queue, frame swap, API functions, real HTTP + auth |

## Configuration — `[plugins.loki_controls]`

Every key is optional; with no table the plugin works with the defaults.

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | `false` makes `main.py` skip the plugin (no mirror, no API attach) |
| `actions` | `["scan", "msf", "fix", "crack"]` | pill order; unknown ids and duplicates are dropped, aliases resolve (`crk`→`crack`) |
| `hold_seconds` | `6.0` | how long a tap's `doing` phrase and `active` highlight last (0–60) |
| `max_queue` | `32` | bound on `control_queue`; oldest entries are dropped (1–512) |
| `history_size` | `12` | results kept in `loki_controls["history"]` (1–64) |
| `api` | `true` | attach the HTTP routes to the running web UI in `on_start` |
| `iface` | `""` | label override for the `doing` phrases (default: capture iface, else `wlan1`) |

Nothing else needs to change: `main.py` discovers `plugins/loki_controls.py` like every other plugin and, right after instantiating them, hands the running `ConfigWebUI` to every plugin that defines `attach_web(web_ui)` (`main.attach_web_plugins(plugins, web_ui)`); the same object is on `LokiContext.web_ui` for `on_start`. The plugin's `attach_web(web_ui)` calls `loki_control_api.attach_web_routes(web_ui)` (no `web_ui.py` edit). On a host that only calls `on_start`, it falls back to `loki_control_api.find_running_web_ui()` (looks for the `web_ui` local on the main thread); `loki_control_api.attach_web_routes(web_ui)` is the manual override. `api = false` turns all of it off.

## `shared_state["loki_controls"]`

Republished every tick into `frame_state` (so `main.py`'s stale-key cleanup never drops it) and mirrored on the root dict by `on_tick`.

```json
{
  "source": "loki_controls",
  "updated": 1798749186.99,
  "actions": [
    {"id": "scan",  "label": "Scan",  "short": "SCAN", "enabled": true,  "active": true},
    {"id": "msf",   "label": "MSF",   "short": "MSF",  "enabled": true,  "active": false},
    {"id": "fix",   "label": "Fix",   "short": "FIX",  "enabled": true,  "active": false},
    {"id": "crack", "label": "Crack", "short": "CRK",  "enabled": true,  "active": false}
  ],
  "live": {
    "doing": "scanning wlan1",
    "engines_running": 5, "engines_total": 14,
    "reward": 3.85, "cracks": 2,
    "ip": "10.0.0.42", "temp": 47.2,
    "last_event": {"id": "scan:1798749186990:7", "text": "scan: 5/15 engines",
                   "ok": true, "ts": 1798749186.99, "action": "scan", "source": "screen"},
    "action": "scan", "degraded": 2, "heal_pending": false, "iface": "wlan1", "queue": 0
  },
  "queue_len": 0,
  "history": [{"ok": true, "id": "scan", "label": "Scan", "message": "scan: 5/15 engines",
               "ts": 1798749186.99, "source": "screen"}],
  "last_result": {"ok": true, "id": "scan", "label": "Scan", "message": "scan: 5/15 engines",
                  "ts": 1798749186.99, "source": "screen"},
  "executed": 1, "dropped": 0, "ignored": 0
}
```

### `actions[]`

| Field | Meaning |
| --- | --- |
| `id` | `scan` / `msf` / `fix` / `crack` (aliases accepted on input: `crk`, `cracks`, `metasploit`, `heal`, `repair`, `scan_now`, …) |
| `label` / `short` | pill caption and the ≤8 char form the scene draws (`SCAN`, `MSF`, `FIX`, `CRK`) |
| `enabled` | `false` draws the dim pill: MSF when the metasploit engine is `disabled`, FIX when nothing is fixable and no heal is running, CRK when hashcat is disabled and there are no cracks |
| `active` | highlighted pill: the tap is inside its hold window, or the live state shows it working (brain action `scan`, real `msfconsole` running, self-heal pending, hashcat running) |

### `live`

| Field | Source | Notes |
| --- | --- | --- |
| `doing` | derived | always a non-empty ≤24 char phrase (below) |
| `engines_running`, `engines_total` | `capture_engines.summary` | omitted when there is no capture state (`total > 0` only) |
| `reward` | `a2c_brain.last_reward` | omitted when the brain is absent |
| `cracks` | `summary.crack_count` (fallback: `summary.cracks` / `cracks`) | omitted without capture state |
| `ip` | `system.ip` → `memtemp.ip` → first of `system.ips` / `memtemp.ips` | omitted when unknown |
| `temp` | `system.cpu_temp` → `memtemp.cpu_temp` | °C, omitted when unknown |
| `last_event` | last action | `null` before the first action; dict `{id, text, ok, ts, action, source}` afterwards |
| `action` | `a2c_brain.current_action` | e.g. `scan`, `idle`; omitted when absent |
| `degraded`, `heal_pending`, `iface`, `queue` | capture state | extras for dashboards |

`doing` phrases, in priority order:

1. the freshest held tap: `scanning <iface>`, `running msfconsole` / `starting msfconsole`, `healing engines`, `cracking handshakes` (for `hold_seconds`);
2. `healing engines` while `capture_engines.self_heal_pending` is true;
3. the A2C brain's current action: `scan`→`scanning <iface>`, `channel_hop`→`channel hopping`, `focus_ap`→`focusing AP`, `cooldown`→`cooling down`;
4. `cracking handshakes` while the hashcat engine is `running`;
5. `waiting for engines` when capture state exists but no engine is running;
6. `idle`.

## `control_action` and `control_queue`

`shared_state["control_action"]` is a stable callable (same object every tick):

```python
result = shared_state["control_action"]("scan", source="screen")
# {'ok': True, 'id': 'scan', 'label': 'Scan', 'message': 'scan: 5/15 engines',
#  'ts': 1798749186.99, 'source': 'screen'}
```

- Runs synchronously and never raises (a failing action returns `ok: False`,
  `message: "<id> failed: <Error>"`); unknown ids return `ok: False`, `error: "unknown"`.
- `source` is a free label stored on the result (`screen`, `api`, `companion`, `queue` …).
- Every call appends to `history` (bounded by `history_size`), sets `last_result`,
  replaces `live.last_event` (fresh `id` every call) and bumps `executed`.
- A successful tap sets the hold window so `doing` / `active` show it for `hold_seconds`.

`shared_state["control_queue"]` is a list of `{"id", "ts", "source"}` entries
(plain id strings also accepted). The plugin keeps one list object alive across
frames, publishes it every tick and drains it at the start of `on_tick` —
this is the fallback path a scene tap uses when `control_action` is absent,
and what the HTTP API appends to when the plugin has not started yet. Entries
over `max_queue` drop the oldest (`dropped` counter); malformed entries
bump `ignored`.

A scene tap (`loki_ui.press_scene_control`) calls
`control_action(id, source="screen")` when the callable is present, otherwise
appends `{"id", "ts", "source": "screen"}` to `control_queue`, then
toasts `result["message"]` for ~2.5 s and records it in
`ui.state["control_action"]`.

## What the four actions do

| Pill | Handler | Effect | Result messages |
| --- | --- | --- | --- |
| `SCAN` | `_do_scan` | sets `next_run = now` on degraded / waiting / restarting / hardware engines and calls the capture supervisor's `tick()` so they re-probe or relaunch immediately | `scan: R/T engines`, `scan started`, `scan requested` (no supervisor) |
| `MSF` | `_do_msf` | makes the metasploit engine due and ticks: launches `msfconsole` when the binary is now present, otherwise reports the stand-in state | `msfconsole running`, `msf: degraded`, `msf: starting`, `msf: metasploit disabled` (ok False) |
| `FIX` | `_do_fix` | starts the supervisor's self-heal (`_maybe_self_heal(names)`) for every fixable engine, clearing a finished heal thread first; if no installer path exists (non-Linux / auto_install off) it nudges + ticks instead | `fix: healing N engines`, `fix: already healing`, `fix: retrying N engines`, `nothing to fix`, `fix: no installer here` |
| `CRK` | `_do_crack` | sets `next_run = now` on the `hcxtools` and `hashcat` periodic engines and ticks (pcap → 22000 → potfile) | `crack: N cracked · queued`, `crack: N cracked`, `crack: queued for hashcat`, `crack: nothing to crack` (ok False) |

The supervisor is reached through the renderer registry the plugins already
share (`ui._renderers["capture_engines"]["fn"].__self__.supervisor`), or
explicitly with `plugin.attach_capture(supervisor)`. Without one, each action
still reports (`scan requested`, …) and the mirror still works from shared
state alone.

## HTTP API

Served on the same host/port as the web UI with the same client-address and
Basic-auth checks (`[ui.web] auth`); no extra token. JSON in, JSON out.

| Route | Body | Response |
| --- | --- | --- |
| `GET /api/controls` | — | `{ok, ready, source, updated, actions, live, queue, queue_len, history, last_result, last_event}` |
| `GET /api/live` | — | `{ok, ready, source, updated, doing, live}` — the scene status line |
| `GET /api/control/<id>` | — | `{ok, id, enabled, active, action}` (describes, never runs); 404 unknown |
| `POST /api/control/<id>` | optional JSON/form `{source}` | runs `control_action(id, source="api")` → 200 with the result dict; 404 unknown; 500 if the hook raises |
| `POST /api/control` | `{"id": "scan"}` (JSON) or `id=scan` (form) | same as above; 400 when the id is missing |

When the plugin is not loaded yet (no `control_action` in shared state) a
valid POST appends to `shared_state["control_queue"]` and answers **202**
`{ok, queued: true, id, queue_len}`; the plugin drains it on its first ticks.
`GET /api/controls` then reports `ready: false` and the queue preview.

`loki_control_api.attach_web_routes(web_ui)` does the wiring: before
`web_ui.start()` it wraps `web_ui._handler`; on a running server it swaps
`server.RequestHandlerClass` for a subclass whose `do_GET`/`do_POST` answer
the paths above and call `super()` for everything else. Calling it twice is
a no-op. In a normal boot `main.attach_web_plugins()` / `on_start` call it
for you (see Configuration).

```bash
curl -s http://127.0.0.1:8080/api/live
curl -s http://127.0.0.1:8080/api/controls
curl -s -X POST http://127.0.0.1:8080/api/control/scan
curl -s -X POST -H 'Content-Type: application/json' -d '{"id":"crack"}' http://127.0.0.1:8080/api/control
```

## Scene pills and the companion

- The scene renders the status line from `live` (`doing · R/T engines · +reward · N cracks`)
  and up to 4 pills from `actions` (label/short, active green, disabled dim).
  Rects land in `ui.state["control_buttons"]` and the parsed rows in
  `ui.state["controls"]`; taps are hit-tested before arrows / page advance.
- `plugins/companions.py` reads `live.doing` as its status voice and
  `live.last_event` (`id` + `text`) for its control quip, once per id.
- With no `loki_controls` in shared state both render/behave exactly as before.

## Quick checks

```bash
python -m unittest tests.test_loki_controls -v
python - <<'PY'
from loki_control_api import control_get
from plugins.loki_controls import LokiControlsPlugin
shared = {}
p = LokiControlsPlugin({}); p.on_start(type("L", (), {"shared_state": shared, "ui": None})())
p.on_tick({})
print(control_get("/api/controls", shared)[1]["actions"])
PY
```
