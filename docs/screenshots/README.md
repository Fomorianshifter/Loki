# Screenshots

Real 480x320 frames of Loki's screen, captured from the real UI code - no mock-ups.

Every PNG in this folder is one composite of `LokiUI` (480x320, the ILI9486
panel size) produced by [`scripts/capture_screenshots.py`](../../scripts/capture_screenshots.py):
the stock `config.toml` boots the real plugins (`main.discover_plugins` /
`main.instantiate_plugins`), a deterministic demo run drives them through
`on_tick()`, and the frames are painted by the compositor's own paths - the
theme backdrops, the v2 dragon sprite, the tools tile grid, the page
renderers, the chip dock, the companion nameplate / bubble / actor dots, the
SCAN / MSF / FIX / CRK pills, the FEED / PLAY buttons, the status bar and the
page strip. Every word in a shot is drawn by LokiUI.

![The four pages](overview.png)

## Pages (swipe, tap, or use the arrows on the page strip)

| | |
|---|---|
| **scene** - theme + dragon + companion + FEED / PLAY + control pills | **brain** - AI reward breakdown, observation, probs, pet, engines |
| ![scene](pages/scene.png) | ![brain](pages/brain.png) |
| **tools** - one tile per plugin + the engine / plugin roster | **krawl** - attacker world map + recent entries |
| ![tools](pages/tools.png) | ![krawl](pages/krawl.png) |

The shot states: 15 engines (10 run, 4 Python stand-in, 1 hardware slot:
marauder), 6 cracked networks in `handshakes/hashcat.potfile`, a LAN address
of 10.0.0.42, CPU 47.2 C / 12 %, RAM 41 % (190 / 460 MB), an adult Loki
(XP 88, happy), and 5 Krawl attackers on the map.

## Themes - one companion each

![Themes](themes/overview.png)

| Theme | Companion | Shot |
|---|---|---|
| Lair | Ember - Hoard Keeper | [themes/lair.png](themes/lair.png) |
| Rick and Morty | Rick - Lab Chief | [themes/rick-and-morty.png](themes/rick-and-morty.png) |
| Adventure Land | Finn - Quest Scout | [themes/adventure-land.png](themes/adventure-land.png) |
| Cyber | Volt - Grid Engineer | [themes/cyber.png](themes/cyber.png) |
| Space | Cosmo - Sky Scout | [themes/space.png](themes/space.png) |
| Forest | Hoot - Night Watch | [themes/forest.png](themes/forest.png) |

The scene bubble shows the live control line
(`cracking handshakes · 10/15 engines · +0.50 · 7 cracks`), the nameplate
shows the companion, its role and `A3C upd N`, and the four actor-bot dots
mark the companion brain's bots (the top-weight bot is bigger).

## Companions - each one speaking on a fresh crack

![Companions](companions/overview.png)

| Companion | Theme | Shot |
|---|---|---|
| Ember | Lair | [companions/ember.png](companions/ember.png) |
| Rick | Rick and Morty | [companions/rick.png](companions/rick.png) |
| Finn | Adventure Land | [companions/finn.png](companions/finn.png) |
| Volt | Cyber | [companions/volt.png](companions/volt.png) |
| Cosmo | Space | [companions/cosmo.png](companions/cosmo.png) |
| Hoot | Forest | [companions/hoot.png](companions/hoot.png) |

Each shot is the instant after one more network cracked: the dragon roars
(RAWR!), the status bar names the new crack, and the companion's own crack
line sits in the status bubble.

## Extras

| | |
|---|---|
| **Cracked access point card** - the full-screen interrupt on the scene page | **FEED reaction** - tap FEED: "Nom nom!", berry, crumbs, toast |
| ![cracked](extras/cracked-access-point.png) | ![feed](extras/feed-reaction.png) |
| **PLAY reaction** - tap PLAY: hop, ball, "Wheee!", toast | **Dragon life stages** - egg, hatchling, juvenile, adult |
| ![play](extras/play-reaction.png) | ![stages](extras/dragon-stages.png) |

## Regenerating

```bash
python scripts/capture_screenshots.py              # rewrite this folder
python scripts/capture_screenshots.py --check      # compare with the files on disk (exit 1 on drift)
python scripts/capture_screenshots.py --list       # list every frame name
python scripts/capture_screenshots.py --only pages # just one group
```

Needs Python 3.11+ with Pillow. The generator is read-only towards the repo
(the only files it writes are the PNGs) and never touches your state: every
state file it boots with (a2c_state.json, pet_state.json, companions.json,
companion_brain.json, dragon_state.json, theme.txt, captures/, badusb
payloads dir) lives in a throw-away temp directory that is deleted at the end.

Three things are pinned so the gallery is identical on every machine:

- **Demo data** - the LAN IP, CPU temperature / load, RAM, the engine states
  (10 run / 4 stand-in / 1 hardware of 15), the cracks, the Krawl attackers
  and Loki's XP are constants at the top of the script (`DEMO_*`,
  `ENGINES_DEMO`, `SCENARIO_CRACKS`, `KRAWL_ENTRIES`).
- **Fonts** - the script pins Pillow's bundled scalable font so the frames do
  not depend on which system fonts exist; `--system-fonts` lets the UI pick
  installed fonts instead. (Pillow 10.1+ is needed for that bundled scalable
  font; an older Pillow falls back to its 6x11 bitmap font, so `--check` will
  report drift there.)
- **Clocks and RNG** - ai_brain / companion_brain seeds, the dragon blink RNG,
  the dragon frame numbers and the reaction ages are fixed, so `--check`
  reports every frame pixel-identical.

Notes for reading the shots:

- The scene / theme / companion frames are taken with the cracked-AP card
  standing down: whenever a crack is on show, the priority-60
  `display-password` renderer replaces the scene page with that card (it is
  [extras/cracked-access-point.png](extras/cracked-access-point.png)); the
  PASSWORD chip and the PASSWORD tile stay live in every shot.
- `extras/feed-reaction.png` and `extras/play-reaction.png` are real
  `LokiUI.press_scene_button("feed" | "play")` taps (toast + dragon reaction +
  bubble reaction).
- `extras/dragon-stages.png` is four full scene frames at XP 0 / 12 / 40 / 88
  on the Lair theme - the HUD top-left names the stage, level and XP.
- The overview sheets are plain grids of the frames above; nothing is added
  to them (no captions, no titles, no watermarks).

## Files

| Path | Frame |
|---|---|
| `overview.png` | 2x2 grid: scene, brain, tools, krawl |
| `pages/scene.png` | scene page - dragon, theme, companion, FEED/PLAY, pills |
| `pages/brain.png` | brain page - reward +8.80 breakdown, observation, probs, pet |
| `pages/tools.png` | tools page - 13 plugin tiles + roster of 15 engines and 12 plugins |
| `pages/krawl.png` | krawl page - attacker map, 5 entries, counts |
| `themes/overview.png` | 2x3 grid of the six theme scenes |
| `themes/<theme>.png` | scene page per theme (lair, rick-and-morty, adventure-land, cyber, space, forest) |
| `companions/overview.png` | 2x3 grid of the six companion crack shots |
| `companions/<name>.png` | ember, rick, finn, volt, cosmo, hoot - fresh crack quip + roar |
| `extras/cracked-access-point.png` | cracked-AP card: SSID CafeNet, password latte |
| `extras/feed-reaction.png` | FEED tap: eat reaction, "Nom nom!", toast |
| `extras/play-reaction.png` | PLAY tap: hop + ball reaction, "Wheee!", toast |
| `extras/dragon-stages.png` | 2x2 grid: egg -> hatchling -> juvenile -> adult |
