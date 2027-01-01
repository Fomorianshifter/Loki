# Theme companions

Every screen theme in `themes.py` has a pet companion with a name, a job and a
status voice. The companion follows the active theme (or a fixed one from
`[plugins.companions] theme`), narrates what Loki is doing on the scene
page's nameplate and status bubble, reacts to FEED / PLAY, and earns XP for
real Loki events (cracks, handshakes, engines coming up or dropping, new
signals, Krawl hits, control events).

Code: `plugins/companions.py` (plugin `companions`, auto-discovered by
`main.py`). Tests: `tests/test_companions.py`.

## The six companions

| Theme | Companion | Role | Voice | Colour (accent) |
| --- | --- | --- | --- | --- |
| `lair` | **Ember** | Hoard Keeper | cave bat who counts every cracked password in the dragon's hoard; greedy, cosy, "ooh, shiny!" | `(255, 170, 72)` |
| `rick_and_morty` | **Rick** | Lab Chief | mad scientist who reads the potfile like a lab report; sardonic, "that's science, Morty" | `(120, 240, 128)` |
| `adventure_land` | **Finn** | Quest Scout | hero who turns reward ticks and cracks into quest progress; upbeat | `(92, 168, 236)` |
| `cyber` | **Volt** | Grid Engineer | neon-grid bot who keeps the capture engines powered and honest; clipped, technical | `(96, 236, 255)` |
| `space` | **Cosmo** | Sky Scout | saucer alien who watches attackers and airwaves; wide-eyed, "greetings, Earthling" | `(132, 230, 130)` |
| `forest` | **Hoot** | Night Watch | owl on the branch who calls out every handshake in the dark; calm, owlish | `(250, 220, 110)` |

Theme aliases resolve too (`rick`, `adventure_time`, `cyberpunk`,
`galaxy`/`alien`, `woods`/`nature`, `dragon`/`cave`), as do companion ids
and names (`ember`, `volt`, `cosmo`, ...). Unknown values fall back to
`lair` (Ember) and log a warning.

## What the status voice says

Each tick the companion picks one line. Priority:

1. **Fresh quip** - an event that just happened (`voice` = `crack`,
   `engine_down`, `engine_up`, `handshake`, `level`, `krawl`, `control`,
   `discovery`, `brain`, `feed`, `play`, `interact`, `boot`). Stays on screen
   for `line_seconds` (default 6 s) while `speaking` is true, so it can be
   read.
2. **Live control status** - when `shared_state["loki_controls"]["live"]["doing"]`
   is present (e.g. `scanning wlan1`, `running msfconsole`, `idle`), it becomes
   the status line (`voice` = `doing`). Without `loki_controls` the
   companion's own status voice below is used.
3. **Status voice** - `status_degraded` (stand-ins running),
   `status_running` (`running/total` engines), `status_cracks` (passwords in
   the hoard) or `idle`.

Event priority (lowest number wins the bubble when several happen in one
tick; every event still pays):

| Voice | Trigger | `useful` | XP (default) | Priority |
| --- | --- | --- | --- | --- |
| `crack` | new crack in `capture_engines["cracks"]` / `summary.cracks` (or `display-password`) | +1 each | `xp_crack` 10 | 10 |
| `engine_down` | an engine left `up` (degraded / stand-in / off / stopped), or `summary.running` fell | +1 | `xp_engine_down` 2 | 20 |
| `engine_up` | an engine became `up` (running/ok/idle/waiting, not a stand-in), or `summary.running` rose | +1 | `xp_engine_up` 4 | 30 |
| `handshake` | new `handshake:*` event in `metasploit_queue` | +1 | `xp_handshake` 3 | 40 |
| `level` | companion level crossed (`1 + xp // xp_per_level`) | 0 | 0 | 45 |
| `krawl` | `krawl.honeypot_triggers` / `credentials_captured` rose | +1 | `xp_krawl` 2 per new hit | 50 |
| `control` | new `loki_controls["live"]["last_event"]` id (dict with `id` / `text`, or a plain string) | +1 per event id | `xp_control` 1 | 60 |
| `discovery` | `bettercap` `ap_count`/`client_count` rose, or `a2c_brain.observation` `delta_ap`/`delta_clients` | +1 | `xp_new_ap` 1 per new signal | 70 |
| `brain` | `companion_brain` top-weight actor's `suggestion` changed | 0 | `xp_brain` 1 | 80 |
| `feed` / `play` | FEED / PLAY hand-off from `pet_actions` | 0 (`acts` +1) | `xp_feed` 1 / `xp_play` 2 | - |

The first tick that sees a capture block (`capture_engines` or
`display-password`) adopts the cracks, handshakes and engine states already
there as a silent baseline, so a boot or restart never replays old news.
`krawl` and `bettercap` counts are baselined the same way. Control events are
never baselined: a new event id always quips once.

## Counters, levels, mood

- `useful` - monotonic count of help events (table above). `a2c_brain`
  rewards `shared_state["companion"]["useful"]` at +0.3 per new increment
  (`[plugins.a2c_brain] reward_companion`), paid once, carried forward when the
  block is absent. It is a total across all companions, so switching themes
  never makes it go backwards.
- `acts` - monotonic count of things the companion did or said (boot lines,
  events, control/brain quips, FEED/PLAY reactions).
- `level` = `1 + xp // xp_per_level`, `xp_next` = `level * xp_per_level`.
  XP and mood are per companion; `profile` carries the active companion's own
  `useful` / `acts` / `xp`.
- `mood_score` starts at 60 and moves with events (crack +15, engine up +5,
  engine down -8, handshake +3, Krawl +4, feed +4, play +6, level +5, ...),
  clamped 0-100. `mood` is `thrilled` (>=85), `happy` (>=70), `content`
  (>=55), `restless` (>=40) or `worried`.

## shared_state contract

Published on the frame state every tick (main.py swaps it into the shared
state):

~~~python
shared_state["companion"] = {
    "id": "ember", "name": "Ember", "role": "Hoard Keeper",
    "tagline": "A cave bat who counts every cracked password in the dragon's hoard.",
    "theme": "lair", "theme_label": "Lair", "color": [255, 170, 72],
    "useful": 3, "acts": 7,
    "level": 2, "xp": 14, "xp_next": 20,
    "mood": "happy", "mood_score": 80,
    "line": "Ooh, shiny! CafeNet: latte joins the hoard! (2)",
    "voice": "crack",          # category that produced line
    "speaking": True,          # line is a fresh quip (< line_seconds)
    "line_ts": 1790000000.0, "line_seconds": 6.0,
    "doing": "scanning wlan1", # loki_controls live doing ("" when absent)
    "active_theme": "lair",
    "profile": {"useful": 3, "acts": 7, "xp": 14, "level": 2, "xp_next": 20},
    "updated": 1790000000.0,
    # only while shared_state["companion_brain"] is present:
    "brain": {"actor": "runner", "updates": 12, "value": 1.5, "best": 4.2},
}
shared_state["companion_action"]  # callable(action, result) -> result dict
shared_state["companions"]        # plugin state: the same snapshot plus
                                  # "enabled": True, "summary": "Name · Role · L1 · line",
                                  # "catalog": [{"id","name","role","theme"}, ...]
~~~

`shared_state["companions"]` is what the TOOLS page tile (`loki_tiles.py`)
shows: title `COMPANIONS`, body = `line`.

### Web API (`/api/state`, `/api/status`, `/api/stats`)

`web_ui.ConfigWebUI._status_snapshot()` (served as both `/api/state` and
`/api/status`) and `/api/stats` carry the two blocks, JSON-safe (odd values
become `null`, nothing non-serialisable leaks through):

- `theme_companion` - the `shared_state["companion"]` snapshot (`id`, `name`,
  `role`, `tagline`, `theme`, `line`, `voice`, `speaking`, `level`, `xp`,
  `mood`, `useful`, `acts`, `brain`, ...); `{}` when
  `plugins/companions.py` is off or not loaded.
- `companions` - the `shared_state["companions"]` plugin state (same fields
  plus `enabled`, `summary` and `catalog`); `{}` when absent.

They are named `theme_companion` / `companions` rather than `companion`
because `/api/stats` already uses `companion` for the dragon's stage /
level / xp block (the dashboard's Companion card reads `data.companion.level`
as the dragon's level). `/api/stats` exposes the theme companion under
`theme_companion` too, and both blocks are cached with the rest of the stats
snapshot so a mid-frame read never flickers.

### FEED / PLAY hand-off

`plugins/pet_actions.py` offers every applied action once to
`shared_state["companion_action"]` with `(action, result)` (`result` is
`{"ok", "action", "ts", "source", "xp_gained", "message", "fed", "plays"}`).
The hook answers `{"ok": True, "action", "line", "name", "id", "source", "xp_gained", "level", "level_up", "useful", "acts", "ts"}`
so pet_actions does not queue it. If no hook is callable (or it raises or
answers `ok: False`), pet_actions appends `{"action", "ts", "source"}` to
`shared_state["companion_actions"]`; the companion drains that list in place
each tick (bare action strings are accepted; junk entries are skipped).
`feed` / `play` react with the companion's own line, +1 `acts`, +XP and mood;
any other action gets the generic `interact` line. pet_actions also copies
`shared_state["companion"]["name"]` into `shared_state["pet"]["companion"]`.

### Optional A3C brain input (`plugins/companion_brain.py`)

When `shared_state["companion_brain"]` is a dict
(`{actors: [{id, name, weight, probs, last_action, tries, wins, bonus, suggestion}], value, advantage, updates, lr, best, updated}`):

- the highest-`weight` actor's `suggestion` becomes a `brain` quip once per
  change of `(actor id, suggestion)` (a string, or a dict with `line`/`text`/`quip`);
  `last_action` is the fallback when `suggestion` is empty;
- `companion["brain"]` = `{"actor": <chosen id>, "updates": <int>, "value": <scalar>, "best": <scalar>}`
  is copied whenever the block is a dict (malformed values become `""` / `0` / `None`);
- when `companion_brain` is absent (or not a dict) there is no `brain` key and
  rule-based behaviour is unchanged.

### Optional control plane input (`loki_controls`)

`shared_state["loki_controls"]["live"]`:

- `doing` - candidate status line (`"scanning wlan1"`,
  `"running msfconsole"`, `"idle"`); shown whenever no fresh quip is speaking.
  Without `loki_controls` the companion's state-based status voice is used.
- `last_event` - a dict (`id` / `event_id` / `ts`, and `text` / `message` /
  `kind` / `action` / ...) or a plain string. A new event id emits one
  `control` quip (`{"text"}`, falling back to `doing`) and bumps `useful` once;
  the same id never pays twice. `announce_controls = false` disables the quip
  while keeping `doing`.

## Config (`[plugins.companions]`, every key optional)

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | `false` disables the plugin (it publishes nothing). |
| `theme` | `""` | `""` follows `themes.active`; or pin a theme/companion (`"cyber"`, `"volt"`). |
| `persist` | `true` | Save progress / seen sets to `state_path`. |
| `state_path` | `~/.local/share/loki/companions.json` | Atomic JSON store. |
| `xp_per_level` | `10` | XP per companion level (min 1). |
| `line_seconds` | `6.0` | How long a quip stays `speaking`. |
| `announce_controls` | `true` | Quip on new `loki_controls` last_event ids. |
| `seen_limit` | `512` | Cap on remembered cracks / handshakes / control ids (min 16). |
| `xp_crack` | `10` | XP per new crack. |
| `xp_handshake` | `3` | XP per new handshake. |
| `xp_engine_up` / `xp_engine_down` | `4` / `2` | XP per engine transition. |
| `xp_new_ap` | `1` | XP per new AP/client signal (max 10 per tick). |
| `xp_krawl` | `2` | XP per new Krawl hit/cred (max 10 per tick). |
| `xp_control` | `1` | XP per new control event. |
| `xp_brain` | `1` | XP per new brain suggestion quip. |
| `xp_feed` / `xp_play` | `1` / `2` | XP per FEED / PLAY hand-off. |

Bad values fall back to the defaults (negative XP clamps to 0). The shipped
`config.toml` carries this table as `[plugins.companions]` with exactly
these defaults (`enabled = true`, `theme = ""`, the XP weights above), so
there is one place to tune it; no table at all is needed either - the
defaults apply out of the box.

## Persistence

`~/.local/share/loki/companions.json` (atomic temp + replace):

~~~json
{
  "version": 1,
  "updated": 1790000000.0,
  "profiles": {"ember": {"xp": 14, "useful": 3, "acts": 7, "mood_score": 80}},
  "seen_cracks": ["CafeNet|latte"],
  "seen_handshakes": ["handshake:bettercap.pcap"],
  "seen_controls": ["evt-1"]
}
~~~

Corrupt or missing files are ignored; engine baselines are not persisted, so
every boot starts from the engines' current state without replaying them.

## Adding or renaming a companion

Add a theme key to `COMPANIONS` in `plugins/companions.py` with `theme`, `id`,
`name`, `role`, `tagline`, `color` and a `voice` dict covering every key in
`VOICE_KEYS` (`boot`, `idle`, `doing`, `status_running`, `status_degraded`,
`status_cracks`, `crack`, `handshake`, `engine_up`, `engine_down`,
`discovery`, `krawl`, `feed`, `play`, `interact`, `level`, `control`, `brain`).
Templates may use `{ssid}`, `{passwd}`, `{count}`, `{cracks}`, `{running}`,
`{total}`, `{degraded}`, `{hits}`, `{creds}`, `{source}`, `{engine}`, `{doing}`,
`{text}`, `{suggestion}`, `{actor}`, `{new}`, `{level}`, `{iface}`; unknown
placeholders render empty instead of raising. Add the theme to
`_THEME_ALIASES` if it needs extra aliases. `tests/test_companions.py` checks
every companion has a name, role and all voice categories.
