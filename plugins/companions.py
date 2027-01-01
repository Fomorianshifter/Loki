"""Theme companions for Loki: every theme's character is a pet with a job.

Six screen themes (lair, rick_and_morty, adventure_land, cyber, space,
forest - themes.THEMES) each have one companion with a name, a role and a
status voice:

    lair           Ember  Hoard Keeper   cave bat who counts cracked passwords
    rick_and_morty Rick   Lab Chief      mad scientist who reads the potfile
    adventure_land Finn   Quest Scout    hero who tracks the loot + quests
    cyber          Volt   Grid Engineer  neon-grid bot who watches the engines
    space          Cosmo  Sky Scout      saucer alien who watches the airwaves
    forest         Hoot   Night Watch    owl who calls out handshakes in the dark

The companion follows the active theme (or a fixed one from
[plugins.companions] theme), narrates what Loki is doing and reacts to live
events. Every tick it publishes on the frame state (main.py swaps it into
the shared state):

    shared_state["companion"] = {
        "id", "name", "role", "tagline", "theme", "theme_label", "color",
        "useful",      # monotonic count of help events (a2c_brain +0.3 each)
        "acts",        # monotonic count of things the companion did/spoke
        "level", "xp", "xp_next",
        "mood", "mood_score",
        "line",        # the status bubble text right now
        "voice",       # voice category that produced line ("crack", "feed",
                       #   "doing", "status_running", "idle", ...)
        "speaking",    # True while line is a fresh quip (< line_seconds old)
        "line_ts", "line_seconds", "doing", "active_theme", "profile",
        "brain": {"actor", "updates", "value", "best"},   # only when
                       # shared_state["companion_brain"] is present
        "updated",
    }
    shared_state["companion_action"]   # callable(action, result) -> {...}
    shared_state["companions"]         # plugin state: snapshot + catalogue

Inputs (all optional, each tolerated when absent or malformed):

* shared_state["themes"]["active"]        -> which companion is on screen
* shared_state["capture_engines"]         -> cracks, handshakes, engines
* shared_state["metasploit_queue"]        -> handshake events
* shared_state["bettercap"] / a2c_brain observation -> new APs / clients
* shared_state["krawl"]                   -> Krawl hits / creds
* shared_state["loki_controls"]["live"]   -> "doing" status + "last_event"
* shared_state["companion_brain"]         -> A3C actor bots' suggestion
* shared_state["companion_action"]        -> pet_actions calls this with
                                             (action, result) on FEED / PLAY
* shared_state["companion_actions"]       -> fallback queue of {"action",
                                             "ts", "source"} drained in place

Config ([plugins.companions], every key optional - no table is needed):

    enabled          true
    theme            ""            # "" follows the active theme; or a theme
                                   #   / companion name ("cyber", "volt")
    persist          true
    state_path       "~/.local/share/loki/companions.json"
    xp_per_level     10
    line_seconds     6.0           # a quip stays "speaking" this long
    announce_controls true         # quip on loki_controls last_event
    seen_limit       512           # remembered cracks / events / controls
    xp_crack 10, xp_handshake 3, xp_engine_up 4, xp_engine_down 2,
    xp_new_ap 1, xp_krawl 2, xp_control 1, xp_brain 1, xp_feed 1, xp_play 2
"""

from __future__ import annotations

import copy
import json
import logging
import math
import os
import threading
import time
from pathlib import Path

logger = logging.getLogger("loki.companions")

try:
    from plugins.base import Plugin
except Exception:
    class Plugin:  # type: ignore[no-redef]
        def __init__(self, config=None):
            self.config = config

        def on_start(self, loki):
            pass

        def on_tick(self, state):
            pass

        def on_stop(self):
            pass


DEFAULT_STATE_PATH = "~/.local/share/loki/companions.json"
DEFAULT_THEME = "lair"
DEFAULT_XP_PER_LEVEL = 10
DEFAULT_LINE_SECONDS = 6.0
DEFAULT_SEEN_LIMIT = 512
MOOD_START = 60.0

XP_DEFAULTS: dict[str, int] = {
    "xp_crack": 10,
    "xp_handshake": 3,
    "xp_engine_up": 4,
    "xp_engine_down": 2,
    "xp_new_ap": 1,
    "xp_krawl": 2,
    "xp_control": 1,
    "xp_brain": 1,
    "xp_feed": 1,
    "xp_play": 2,
}

VOICE_KEYS: tuple[str, ...] = (
    "boot", "idle", "doing", "status_running", "status_degraded",
    "status_cracks", "crack", "handshake", "engine_up", "engine_down",
    "discovery", "krawl", "feed", "play", "interact", "level", "control",
    "brain",
)

THEME_LABELS: dict[str, str] = {
    "lair": "Lair",
    "rick_and_morty": "Rick and Morty",
    "adventure_land": "Adventure Land",
    "cyber": "Cyber",
    "space": "Space",
    "forest": "Forest",
}

_THEME_ALIASES: dict[str, str] = {
    "default": "lair", "dragon": "lair", "cave": "lair", "ember": "lair",
    "rick": "rick_and_morty", "morty": "rick_and_morty",
    "rickmorty": "rick_and_morty", "rickandmorty": "rick_and_morty",
    "adventure": "adventure_land", "adventureland": "adventure_land",
    "adventure_time": "adventure_land", "adventuretime": "adventure_land",
    "candy": "adventure_land", "finn": "adventure_land", "jake": "adventure_land",
    "synthwave": "cyber", "neon": "cyber", "cyberpunk": "cyber",
    "volt": "cyber", "robot": "cyber",
    "galaxy": "space", "alien": "space", "cosmo": "space",
    "woods": "forest", "nature": "forest", "hoot": "forest", "owl": "forest",
}

COMPANIONS: dict[str, dict] = {
    "lair": {
        "theme": "lair",
        "id": "ember",
        "name": "Ember",
        "role": "Hoard Keeper",
        "tagline": "A cave bat who counts every cracked password in the dragon's hoard.",
        "color": (255, 170, 72),
        "voice": {
            "boot": (
                "Ember the Hoard Keeper flutters onto watch — show me the shinies!",
                "Ember spreads her wings over the hoard. Let's count the gold.",
            ),
            "idle": (
                "Quiet cave... no shinies yet.",
                "The hoard's safe — nothing rattling out there.",
                "Ember listens. Just drips and embers.",
            ),
            "doing": (
                "{doing} — Ember keeps the lantern lit!",
                "Eyes on the hoard while {doing}.",
            ),
            "status_running": (
                "{running}/{total} engines guarding the hoard.",
                "{running} of {total} engines on the gold — embers warm.",
            ),
            "status_degraded": (
                "{degraded} engines on stand-in; {running}/{total} live guards.",
                "{running}/{total} live and {degraded} stand-ins — the hoard's a bit thinner.",
            ),
            "status_cracks": (
                "{cracks} passwords in the hoard — ooh, shiny!",
                "Hoard tally: {cracks} cracked passwords.",
            ),
            "crack": (
                "Ooh, shiny! {ssid}: {passwd} joins the hoard! ({count})",
                "New loot — {ssid} cracked, password {passwd}. {count} in the pile!",
            ),
            "handshake": (
                "A fresh handshake rolls in from {source} — into the pile!",
                "Handshake captured by {source}! Ember tucks it away.",
            ),
            "engine_up": (
                "{engine} wakes up — {running}/{total} guarding the gold!",
                "{engine} is up! The hoard's safer ({running}/{total}).",
            ),
            "engine_down": (
                "Hsss — {engine} went dark! Only {running}/{total} on watch.",
                "{engine} dropped! Guard the hoard ({running}/{total}).",
            ),
            "discovery": (
                "New scents in the cave — {new} fresh signal(s)!",
                "{new} new signals fluttered in — Ember smells them.",
            ),
            "krawl": (
                "{hits} attackers sniffing the hoard — {creds} creds lifted safe!",
                "Krawl visitors: {hits} hits, {creds} creds tucked away.",
            ),
            "feed": (
                "Munch! Ember shares a snack — thanks!",
                "Crunch crunch — the Hoard Keeper approves.",
            ),
            "play": (
                "Wheee! Chase the laser — Ember's in!",
                "A game! The hoard can wait.",
            ),
            "interact": (
                "Ember tilts her head at you and squeaks.",
            ),
            "level": (
                "Ember grows shinier — Level {level}!",
                "Level {level}! The Hoard Keeper's collection is legendary.",
            ),
            "control": (
                "{text} — done and dusted, Ember saw it.",
                "Heard that: {text}. Back to the gold.",
            ),
            "brain": (
                "{suggestion} — says the little bat chorus.",
                "The chorus whispers: {suggestion}",
            ),
        },
    },
    "rick_and_morty": {
        "theme": "rick_and_morty",
        "id": "rick",
        "name": "Rick",
        "role": "Lab Chief",
        "tagline": "Mad scientist who reads the potfile like a lab report.",
        "color": (120, 240, 128),
        "voice": {
            "boot": (
                "Rick's in the lab. Burp. Let's science.",
                "Lab Chief online. Somebody hand me a beaker.",
            ),
            "idle": (
                "Nothing's blowing up. Suspicious.",
                "The lab's idle, Morty. Go run a scan.",
                "Zero anomalies. I hate it.",
            ),
            "doing": (
                "{doing} — yeah, I'm watching it, Morty.",
                "Lab log: {doing}. Try to keep up.",
            ),
            "status_running": (
                "{running}/{total} engines running — barely a disaster.",
                "{running} of {total} engines alive. Science marches on.",
            ),
            "status_degraded": (
                "{degraded} stand-ins, {running}/{total} real. That's the budget, Morty.",
                "{running}/{total} live and {degraded} stand-ins — fix it on the tools page.",
            ),
            "status_cracks": (
                "{cracks} cracks in the potfile. Science works.",
                "Potfile holds {cracks} passwords. You're welcome.",
            ),
            "crack": (
                "Boom! {ssid}: {passwd}. That's what science looks like, Morty! ({count})",
                "{ssid} cracked — password's {passwd}. {count} total. You're welcome.",
            ),
            "handshake": (
                "Fresh handshake from {source} — into the lab.",
                "Got a handshake ({source}). Handshakes are just science with extra steps.",
            ),
            "engine_up": (
                "{engine} is online. {running}/{total}. See? Not a bomb.",
                "{engine} booted — {running}/{total} engines. I'm a genius.",
            ),
            "engine_down": (
                "{engine} flatlined. {running}/{total} left. Don't touch anything.",
                "Great, {engine} died. {running}/{total} still running.",
            ),
            "discovery": (
                "{new} new signals — the spectrum's doing stuff, Morty.",
                "Sensors picked up {new} new thing(s). Probably harmless.",
            ),
            "krawl": (
                "{hits} Krawl hits, {creds} creds. Probably C-137. Probably.",
                "{hits} visitors on the honeypot, {creds} creds saved.",
            ),
            "feed": (
                "You're feeding the bat? Sure, Morty, whatever.",
                "Snack acquired. BURP.",
            ),
            "play": (
                "Playtime. Great. Try not to break the lab.",
                "Fine, one game. Then we science.",
            ),
            "interact": (
                "Rick raises one eyebrow at you over the beaker.",
            ),
            "level": (
                "Level {level}. I'm a genius, obviously.",
                "Level {level} — the lab chief's promotion, effective immediately.",
            ),
            "control": (
                "{text}. Wow. Riveting.",
                "Yeah, I saw: {text}.",
            ),
            "brain": (
                "The lab says: {suggestion}",
                "{suggestion} — obviously.",
            ),
        },
    },
    "adventure_land": {
        "theme": "adventure_land",
        "id": "finn",
        "name": "Finn",
        "role": "Quest Scout",
        "tagline": "Hero who turns every reward tick and crack into quest progress.",
        "color": (92, 168, 236),
        "voice": {
            "boot": (
                "Finn the Quest Scout, ready for adventure!",
                "Backpack on! Finn's here — let's go!",
            ),
            "idle": (
                "All quiet in Adventure Land... who wants a quest?",
                "No monsters, no captures. Jake's napping anyway.",
                "Quest log's empty. Time to explore!",
            ),
            "doing": (
                "{doing} — adventure's on the move!",
                "Finn's on it: {doing}!",
            ),
            "status_running": (
                "{running}/{total} engines on the quest!",
                "{running} of {total} heroes out adventuring.",
            ),
            "status_degraded": (
                "{degraded} stand-in squad members, {running}/{total} heroes live.",
                "{running}/{total} heroes up, {degraded} sidekicks on stand-in.",
            ),
            "status_cracks": (
                "{cracks} passwords in the loot bag — awesome!",
                "Loot check: {cracks} cracked passwords!",
            ),
            "crack": (
                "Jake! We cracked {ssid} — the password is {passwd}! ({count})",
                "Quest complete: {ssid}: {passwd}! {count} in the bag.",
            ),
            "handshake": (
                "A wild handshake appeared! ({source})",
                "Handshake from {source} — got it!",
            ),
            "engine_up": (
                "{engine} joined the party! {running}/{total} heroes!",
                "{engine} is up! {running}/{total} on the team.",
            ),
            "engine_down": (
                "Oh no, {engine} tripped! {running}/{total} still adventuring.",
                "{engine} went down! Keep going — {running}/{total} left.",
            ),
            "discovery": (
                "{new} new signals spotted — onward!",
                "{new} new thing(s) on the map. Adventure!",
            ),
            "krawl": (
                "{hits} Krawl attackers! {creds} creds saved — let's go!",
                "Honeypot caught {hits} visitors and {creds} creds — nice!",
            ),
            "feed": (
                "Nom nom! Thanks for the snack — Adventure Time!",
                "Finn's hunger is full — math!",
            ),
            "play": (
                "Yeah! Play time with Loki!",
                "Adventure! Best day ever!",
            ),
            "interact": (
                "Finn throws a fist bump your way!",
            ),
            "level": (
                "Level {level}! Finn leveled up!",
                "Level {level} — new quest unlocked!",
            ),
            "control": (
                "Whoa, {text}! Cool!",
                "Finn heard: {text}!",
            ),
            "brain": (
                "Finn's plan: {suggestion}",
                "{suggestion} — let's do it!",
            ),
        },
    },
    "cyber": {
        "theme": "cyber",
        "id": "volt",
        "name": "Volt",
        "role": "Grid Engineer",
        "tagline": "Neon-grid bot who keeps every capture engine powered and honest.",
        "color": (96, 236, 255),
        "voice": {
            "boot": (
                "VOLT online. Grid link established.",
                "Neon-grid unit Volt booting — systems nominal.",
            ),
            "idle": (
                "Grid idle. No packets, no noise.",
                "Standby — grid quiet.",
                "All systems quiet. Awaiting signal.",
            ),
            "doing": (
                "Live: {doing}",
                "Grid feed — {doing}",
            ),
            "status_running": (
                "GRID {running}/{total} engines online.",
                "Nominal: {running}/{total} nodes up.",
            ),
            "status_degraded": (
                "{degraded} nodes on stand-in; {running}/{total} live. Fix on tools page.",
                "Warn: {running}/{total} live, {degraded} stand-ins.",
            ),
            "status_cracks": (
                "Keyring: {cracks} cracked — grid secured.",
                "Vault holds {cracks} keys.",
            ),
            "crack": (
                "DECRYPT OK: {ssid} -> {passwd} [{count}]",
                "Access granted: {ssid}: {passwd}. Logged. ({count})",
            ),
            "handshake": (
                "Handshake captured via {source}. Packet locked.",
                "Capture locked: {source}.",
            ),
            "engine_up": (
                "NODE UP: {engine} ({running}/{total})",
                "{engine} connected — {running}/{total} online.",
            ),
            "engine_down": (
                "NODE DOWN: {engine} — {running}/{total} remain.",
                "Alert: {engine} offline ({running}/{total}).",
            ),
            "discovery": (
                "{new} new nodes detected on the grid.",
                "Scan delta: {new} new signal(s).",
            ),
            "krawl": (
                "INTRUSION: {hits} Krawl hits, {creds} creds shielded.",
                "Firewall report: {hits} hits, {creds} creds safe.",
            ),
            "feed": (
                "Power cell topped up. Thanks!",
                "Fuel +1. Volt approves.",
            ),
            "play": (
                "Fun subroutine running — let's go!",
                "Play mode engaged.",
            ),
            "interact": (
                "Volt blinks its antenna light at you.",
            ),
            "level": (
                "FIRMWARE UPGRADE — Level {level}.",
                "Level {level} reached. Grid Engineer upgraded.",
            ),
            "control": (
                "ACK: {text}",
                "Command logged: {text}",
            ),
            "brain": (
                "A3C says: {suggestion}",
                "Subroutine: {suggestion}",
            ),
        },
    },
    "space": {
        "theme": "space",
        "id": "cosmo",
        "name": "Cosmo",
        "role": "Sky Scout",
        "tagline": "Saucer alien who watches the attackers and the airwaves.",
        "color": (132, 230, 130),
        "voice": {
            "boot": (
                "Cosmo descends! Greetings, Earthling!",
                "Saucer parked. Cosmo is watching from orbit!",
            ),
            "idle": (
                "The sky is quiet... too quiet, out there.",
                "Orbit steady. Waiting for Earth signals.",
                "Cosmo sees stars. No handshakes yet.",
            ),
            "doing": (
                "Earthling is {doing} — Cosmo watches!",
                "Beam on: {doing}",
            ),
            "status_running": (
                "{running}/{total} engines circling the planet!",
                "{running} of {total} probes in orbit.",
            ),
            "status_degraded": (
                "{degraded} saucer stand-ins, {running}/{total} real engines!",
                "{running}/{total} probes live, {degraded} stand-ins — fix on tools page!",
            ),
            "status_cracks": (
                "{cracks} Earth secrets unlocked!",
                "Cosmo's collection: {cracks} Earth passwords!",
            ),
            "crack": (
                "ZAP! {ssid} unlocked — {passwd}! ({count} secrets)",
                "Earthlings use {passwd} for {ssid}?! Fascinating! ({count})",
            ),
            "handshake": (
                "Earth handshake beamed up! ({source})",
                "Cosmo grabbed a handshake from {source}!",
            ),
            "engine_up": (
                "{engine} lights up! {running}/{total} engines in orbit!",
                "{engine} beams up — {running}/{total} probes flying.",
            ),
            "engine_down": (
                "{engine} went dark — {running}/{total} still orbiting.",
                "Uh-oh, {engine} fell from orbit! {running}/{total} left.",
            ),
            "discovery": (
                "{new} new Earth signals detected!",
                "Cosmo's antenna tingles: {new} new signal(s)!",
            ),
            "krawl": (
                "{hits} Krawl intruders! {creds} Earth creds protected!",
                "Cosmo zaps the tally: {hits} hits, {creds} creds safe!",
            ),
            "feed": (
                "Mmm, Earth snacks! Thank you!",
                "Cosmo eats! Crunch crunch!",
            ),
            "play": (
                "Cosmo loves Earth games! Wheee!",
                "Play beam activated!",
            ),
            "interact": (
                "Cosmo waves three fingers at you.",
            ),
            "level": (
                "Cosmo evolves! Level {level}!",
                "Level {level} — Cosmo's antenna grows brighter!",
            ),
            "control": (
                "Ooh! {text}!",
                "Cosmo saw: {text}",
            ),
            "brain": (
                "Cosmo's plan: {suggestion}",
                "{suggestion} — beam it up!",
            ),
        },
    },
    "forest": {
        "theme": "forest",
        "id": "hoot",
        "name": "Hoot",
        "role": "Night Watch",
        "tagline": "Owl on the branch who calls out every handshake in the dark.",
        "color": (250, 220, 110),
        "voice": {
            "boot": (
                "Hoot. Night Watch on the branch.",
                "The owl settles in. Hoo knows what the night holds.",
            ),
            "idle": (
                "The woods are still. No handshakes tonight.",
                "Hoo waits. All quiet in the trees.",
                "Only crickets on the wire.",
            ),
            "doing": (
                "{doing} — Hoot keeps watch.",
                "The owl notes: {doing}",
            ),
            "status_running": (
                "{running}/{total} engines stirring in the dark.",
                "{running} of {total} engines awake in the trees.",
            ),
            "status_degraded": (
                "{degraded} stand-ins hooting; {running}/{total} true engines.",
                "{running}/{total} live, {degraded} stand-ins in the shadows.",
            ),
            "status_cracks": (
                "{cracks} passwords tucked in the nest.",
                "The nest holds {cracks} cracked passwords.",
            ),
            "crack": (
                "Hoo-hoo! {ssid}: {passwd} — another secret in the nest ({count}).",
                "The owl sees all: {ssid} cracked, {passwd}. ({count})",
            ),
            "handshake": (
                "A handshake rustles the leaves ({source}).",
                "Hoot hears a handshake from {source}.",
            ),
            "engine_up": (
                "{engine} wakes — {running}/{total} watching the wood.",
                "{engine} stirs. {running}/{total} on watch.",
            ),
            "engine_down": (
                "{engine} sleeps. {running}/{total} still on watch.",
                "Hoo... {engine} has gone quiet ({running}/{total}).",
            ),
            "discovery": (
                "{new} new lights between the trees.",
                "The owl spots {new} new signal(s) in the dark.",
            ),
            "krawl": (
                "Hoo — {hits} Krawl visitors, {creds} creds kept safe.",
                "Trespassers: {hits} hits, {creds} creds hidden in the nest.",
            ),
            "feed": (
                "A morsel for Hoot. Hoot approves.",
                "Hoo-hoo, thank you.",
            ),
            "play": (
                "Hoot flutters — playtime!",
                "A game? The owl is in.",
            ),
            "interact": (
                "Hoot blinks slowly at you.",
            ),
            "level": (
                "Wiser now — Level {level}.",
                "Level {level}. The owl's eyes glow gold.",
            ),
            "control": (
                "Hoo: {text}.",
                "The owl notes: {text}",
            ),
            "brain": (
                "Hoot's counsel: {suggestion}",
                "{suggestion}, says the owl.",
            ),
        },
    },
}


# ---------------------------------------------------------------------------
# Small helpers

def _as_bool(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
    return default


def _as_int(value, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default


def _as_float(value, default: float) -> float:
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return number


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, float(value)))


def _scalar(value):
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return value[:80]
    return None


class _Blank(dict):
    def __missing__(self, key):
        return ""


def _fmt(template: str, values: dict) -> str:
    try:
        return str(template).format_map(_Blank(values or {})).strip()
    except (ValueError, IndexError, AttributeError):
        return str(template)


def normalize_theme_key(value) -> str | None:
    """Canonical theme name for a theme alias, companion id or companion name."""
    key = str(value or "").strip().lower().replace(" ", "_").replace("-", "_")
    if not key:
        return None
    if key in COMPANIONS:
        return key
    if key in _THEME_ALIASES:
        return _THEME_ALIASES[key]
    try:
        from themes import normalize_theme as _themes_normalize

        found = _themes_normalize(value)
        if found in COMPANIONS:
            return found
    except Exception:
        pass
    return None


def companion_for_theme(theme) -> dict:
    """Return the companion spec for a theme name/alias (fallback: lair)."""
    return COMPANIONS[normalize_theme_key(theme) or DEFAULT_THEME]


def theme_label(theme) -> str:
    key = normalize_theme_key(theme) or DEFAULT_THEME
    try:
        from themes import theme_label as _themes_label

        return str(_themes_label(key))
    except Exception:
        return THEME_LABELS.get(key, key)


def _action_kind(action) -> str:
    text = str(action or "").strip().lower()
    if text in ("feed", "snack", "eat", "food") or "feed" in text:
        return "feed"
    if text in ("play", "game", "fetch", "laser") or "play" in text:
        return "play"
    return "interact"


def _engine_bucket(view) -> str:
    if not isinstance(view, dict):
        return "down"
    status = str(view.get("status") or "").strip().lower()
    state = str(view.get("state") or "").strip().upper()
    try:
        standin = bool(view.get("standin"))
    except Exception:
        standin = False
    if status == "disabled":
        return "off"
    if status == "degraded" or standin:
        return "standin"
    if status in ("running", "ok", "idle", "waiting"):
        return "up"
    if status in ("hardware", "optional"):
        return "off"
    if state == "RUN":
        return "up"
    if state == "DEGR":
        return "standin"
    if state == "HW":
        return "off"
    return "down"


def _is_handshake_event(event) -> bool:
    if not isinstance(event, dict):
        return False
    eid = str(event.get("id") or "")
    if eid.startswith("handshake:"):
        return True
    if eid.startswith("crack:"):
        return False
    kind = str(event.get("kind") or event.get("type") or "").strip().lower()
    if kind == "handshake":
        return True
    return bool(event.get("pcap") and not event.get("crack_key") and not event.get("passwd"))


def _handshake_id(event: dict) -> str:
    for key in ("id", "pcap", "file", "name"):
        value = event.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _parse_control_event(event) -> tuple[str, str]:
    """Return (event_id, text) from loki_controls live.last_event."""
    if isinstance(event, dict):
        text = ""
        for key in ("text", "line", "message", "label", "title", "kind",
                    "action", "name", "event", "reason", "detail", "status"):
            value = event.get(key)
            if isinstance(value, str) and value.strip():
                text = value.strip()
                break
        eid = ""
        for key in ("id", "event_id", "ts", "at", "time"):
            value = event.get(key)
            if isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value).strip():
                eid = str(value).strip()
                break
        if not eid:
            eid = text
        return eid, text
    if isinstance(event, (str, int, float)) and not isinstance(event, bool):
        text = str(event).strip()
        return text, text
    return "", ""


def _suggestion_text(actor: dict) -> str:
    for key in ("suggestion", "quip", "line", "text"):
        value = actor.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:120]
        if isinstance(value, dict):
            for inner in ("line", "text", "quip", "suggestion", "label"):
                got = value.get(inner)
                if isinstance(got, str) and got.strip():
                    return got.strip()[:120]
    value = actor.get("last_action")
    if isinstance(value, str) and value.strip():
        return value.strip()[:120]
    return ""


def _mood_name(score: float) -> str:
    if score >= 85:
        return "thrilled"
    if score >= 70:
        return "happy"
    if score >= 55:
        return "content"
    if score >= 40:
        return "restless"
    return "worried"


# ---------------------------------------------------------------------------
# The plugin

class CompanionPlugin(Plugin):
    """Publishes shared_state["companion"]: name, role, status voice and XP."""

    def __init__(self, config=None):
        super().__init__(config)
        cfg = config if isinstance(config, dict) else {}
        self.enabled = _as_bool(cfg.get("enabled", True), True)
        requested = cfg.get("theme", cfg.get("active"))
        self.configured_theme = normalize_theme_key(requested)
        if requested not in (None, "") and self.configured_theme is None:
            logger.warning("[Companions] unknown theme/companion %r; following the active theme", requested)
        self.persist = _as_bool(cfg.get("persist", True), True)
        self.state_path = str(cfg.get("state_path") or DEFAULT_STATE_PATH)
        self.xp_per_level = max(1, _as_int(cfg.get("xp_per_level"), DEFAULT_XP_PER_LEVEL))
        self.line_seconds = max(0.0, _as_float(cfg.get("line_seconds"), DEFAULT_LINE_SECONDS))
        self.announce_controls = _as_bool(cfg.get("announce_controls", True), True)
        self.seen_limit = max(16, _as_int(cfg.get("seen_limit"), DEFAULT_SEEN_LIMIT))
        self.xp: dict[str, int] = {}
        for key, default in XP_DEFAULTS.items():
            self.xp[key] = max(0, _as_int(cfg.get(key), default))

        self._clock = time.time
        self._lock = threading.RLock()
        self._root = None
        self._started = False
        self._dirty = False

        self._profiles: dict[str, dict] = {}
        self._seen_cracks: list[str] = []
        self._seen_crack_set: set[str] = set()
        self._seen_handshakes: list[str] = []
        self._seen_handshake_set: set[str] = set()
        self._seen_controls: list[str] = []
        self._seen_control_set: set[str] = set()

        self._engine_state: dict[str, str] = {}
        self._engines_baselined = False
        self._running_baselined = False
        self._prev_running = 0
        self._capture_baselined = False
        self._handshake_baselined = False
        self._krawl_baselined = False
        self._prev_hits = 0
        self._prev_creds = 0
        self._prev_ap: int | None = None
        self._prev_clients: int | None = None
        self._brain_sig = None

        self._active_theme: str | None = None
        self._quip: dict | None = None
        self._voice_cursor: dict[tuple[str, str], int] = {}
        self._public: dict = {}
        # One stable bound-method object so shared_state["companion_action"]
        # keeps its identity between frames (pet_actions keeps it too).
        self._hook = self._on_companion_action

    # ------------------------------------------------------------------
    # Lifecycle

    def on_start(self, loki) -> None:
        if not self.enabled:
            logger.info("[Companions] disabled in config")
            return
        self._root = getattr(loki, "shared_state", None) if loki is not None else None
        if self.persist:
            self._load()
        with self._lock:
            self._started = True
            if isinstance(self._root, dict):
                self._root["companion_action"] = self._hook
        logger.info(
            "[Companions] started (active=%s companions=%s)",
            self.configured_theme or "auto",
            ", ".join(spec["id"] for spec in COMPANIONS.values()),
        )

    def on_tick(self, shared_state) -> None:
        if not self.enabled or not isinstance(shared_state, dict):
            return
        with self._lock:
            try:
                self._in_tick(shared_state)
            except Exception:
                logger.debug("[Companions] tick failed", exc_info=True)
        if self.persist and self._dirty:
            with self._lock:
                self._save()

    def on_stop(self) -> None:
        with self._lock:
            if self.enabled and self.persist and self._dirty:
                self._save()
            self._dirty = False
            self._started = False
        logger.info("[Companions] stopped")

    @property
    def state(self) -> dict:
        return copy.deepcopy(self._public)

    # ------------------------------------------------------------------
    # Public action API (pet_actions FEED / PLAY hand-off)

    def _on_companion_action(self, action, result=None):
        if not self.enabled:
            return {"ok": False}
        try:
            return self.apply_action(action, result)
        except Exception:
            logger.debug("[Companions] companion_action failed", exc_info=True)
            return {"ok": False}

    def apply_action(self, action, result=None) -> dict:
        """Apply one FEED / PLAY (or any) interaction; never raises for callers."""
        if not self.enabled:
            return {"ok": False}
        source = ""
        if isinstance(result, dict):
            raw_source = result.get("source")
            if isinstance(raw_source, str):
                source = raw_source
        with self._lock:
            outcome = self._apply_locked(action, source=source, now=float(self._clock()))
        if self.persist:
            with self._lock:
                self._save()
        return outcome

    def _apply_locked(self, action, source: str = "", now: float | None = None) -> dict:
        if now is None:
            now = float(self._clock())
        theme = self._active_theme or self.configured_theme or DEFAULT_THEME
        spec = COMPANIONS[theme]
        profile = self._profile(theme)
        kind = _action_kind(action)
        xp_gain = self.xp["xp_feed"] if kind == "feed" else (
            self.xp["xp_play"] if kind == "play" else 1
        )
        level_before = self._level(profile["xp"])
        profile["xp"] = int(profile["xp"]) + int(xp_gain)
        profile["acts"] = int(profile["acts"]) + 1
        profile["mood_score"] = _clamp(
            profile["mood_score"] + {"feed": 4.0, "play": 6.0}.get(kind, 2.0)
        )
        level_after = self._level(profile["xp"])
        values = self._base_values(spec, profile)
        values["level"] = level_after
        line = self._pick_voice(spec, kind, values, rotate=True)
        self._quip = {"line": line, "key": kind, "ts": now}
        self._dirty = True
        return {
            "ok": True,
            "action": kind,
            "line": line,
            "name": spec["name"],
            "id": spec["id"],
            "source": str(source or ""),
            "xp_gained": int(xp_gain),
            "level": level_after,
            "level_up": level_after > level_before,
            "useful": self._total_useful(),
            "acts": self._total_acts(),
            "ts": now,
        }

    # ------------------------------------------------------------------
    # One tick

    def _in_tick(self, frame: dict) -> None:
        now = float(self._clock())
        root = self._root if isinstance(self._root, dict) else None

        themes = self._block(frame, root, "themes")
        active_theme = None
        if themes:
            active_theme = normalize_theme_key(themes.get("active") or themes.get("theme"))
        theme = self.configured_theme or active_theme or self._active_theme or DEFAULT_THEME
        spec = COMPANIONS[theme]
        profile = self._profile(theme)
        first = self._active_theme is None
        switched = self._active_theme is not None and theme != self._active_theme
        self._active_theme = theme

        if first or switched:
            self._boot(spec, profile, now)

        self._drain_queues(frame, root, now)

        tel = self._read_telemetry(frame, root)
        tel["active_theme"] = active_theme or theme
        events, brain_block = self._collect_events(tel, spec, profile)

        level_before = self._level(profile["xp"])
        total_xp = sum(int(ev.get("xp", 0)) for ev in events)
        if total_xp:
            profile["xp"] = int(profile["xp"]) + total_xp
        for ev in events:
            profile["useful"] = int(profile["useful"]) + int(ev.get("useful", 0))
            profile["acts"] = int(profile["acts"]) + int(ev.get("acts", 1))
            profile["mood_score"] = _clamp(profile["mood_score"] + float(ev.get("mood", 0.0)))
        level_after = self._level(profile["xp"])
        if level_after > level_before:
            events.append({
                "key": "level", "priority": 45, "useful": 0, "acts": 1, "xp": 0,
                "mood": 5.0, "extra": {"level": level_after},
            })
        if events:
            self._dirty = True
            chosen = events[0]
            for ev in events[1:]:
                if ev["priority"] < chosen["priority"]:
                    chosen = ev
            values = self._base_values(spec, profile, tel)
            values.update(chosen.get("extra") or {})
            values["level"] = level_after
            line = self._pick_voice(spec, chosen["key"], values, rotate=True)
            self._quip = {"line": line, "key": chosen["key"], "ts": now}

        speaking = False
        line = ""
        voice_key = "idle"
        if self._quip and (now - float(self._quip.get("ts", now))) < self.line_seconds:
            line = str(self._quip.get("line") or "")
            voice_key = str(self._quip.get("key") or "idle")
            speaking = bool(line)
        if not speaking:
            voice_key, extra = self._status(tel)
            values = self._base_values(spec, profile, tel)
            values.update(extra)
            line = self._pick_status(spec, voice_key, values)

        total_useful = self._total_useful()
        total_acts = self._total_acts()
        level = self._level(profile["xp"])
        snapshot = {
            "id": spec["id"],
            "name": spec["name"],
            "role": spec["role"],
            "tagline": spec["tagline"],
            "theme": theme,
            "theme_label": theme_label(theme),
            "color": list(spec["color"]),
            "useful": total_useful,
            "acts": total_acts,
            "level": level,
            "xp": int(profile["xp"]),
            "xp_next": self._xp_next(profile["xp"]),
            "mood": _mood_name(profile["mood_score"]),
            "mood_score": int(round(profile["mood_score"])),
            "line": line,
            "voice": voice_key,
            "speaking": speaking,
            "line_ts": float(self._quip.get("ts", now)) if self._quip else now,
            "line_seconds": float(self.line_seconds),
            "doing": str(tel.get("doing") or ""),
            "active_theme": tel.get("active_theme") or theme,
            "profile": {
                "useful": int(profile["useful"]),
                "acts": int(profile["acts"]),
                "xp": int(profile["xp"]),
                "level": level,
                "xp_next": self._xp_next(profile["xp"]),
            },
            "updated": now,
        }
        if brain_block is not None:
            snapshot["brain"] = brain_block

        public = dict(snapshot)
        public["enabled"] = True
        public["summary"] = "%s · %s · L%d · %s" % (spec["name"], spec["role"], level, line)
        public["catalog"] = [
            {"id": s["id"], "name": s["name"], "role": s["role"], "theme": t}
            for t, s in COMPANIONS.items()
        ]
        self._public = public

        frame["companion"] = snapshot
        frame["companion_action"] = self._hook
        frame["companions"] = self.state

    # ------------------------------------------------------------------
    # Boot / switch

    def _boot(self, spec: dict, profile: dict, now: float) -> None:
        profile["acts"] = int(profile["acts"]) + 1
        line = self._pick_voice(spec, "boot", self._base_values(spec, profile), rotate=True)
        self._quip = {"line": line, "key": "boot", "ts": now}
        self._dirty = True

    # ------------------------------------------------------------------
    # Telemetry

    @staticmethod
    def _block(frame, root, key: str) -> dict:
        """First holder that carries key wins; a bad/empty value means absent."""
        for holder in (frame, root):
            if isinstance(holder, dict) and key in holder:
                value = holder.get(key)
                if isinstance(value, dict) and value:
                    return value
                return {}
        return {}

    def _read_telemetry(self, frame: dict, root) -> dict:
        tel: dict = {
            "capture": False,
            "running": 0, "total": 0, "degraded": 0, "engines": {},
            "cracks": [], "handshakes": [], "iface": "",
            "doing": "", "control_event": None,
            "brain": None, "delta_ap": 0, "delta_clients": 0,
            "bettercap": None,
            "krawl": False, "hits": 0, "creds": 0,
        }
        capture = self._block(frame, root, "capture_engines")
        if capture:
            summary = capture.get("summary") if isinstance(capture.get("summary"), dict) else {}
            engines = capture.get("engines") if isinstance(capture.get("engines"), dict) else {}
            tel["iface"] = str(capture.get("iface") or "")
            tel["capture"] = bool(summary or engines)
            buckets: dict[str, str] = {}
            for name, view in engines.items():
                if isinstance(name, str) and name:
                    buckets[name] = _engine_bucket(view)
            tel["engines"] = buckets
            if summary:
                tel["running"] = max(0, _as_int(summary.get("running"), 0))
                tel["degraded"] = max(0, _as_int(summary.get("degraded"), 0))
                tel["total"] = max(0, _as_int(summary.get("total"), len(buckets)))
            else:
                tel["running"] = sum(1 for b in buckets.values() if b == "up")
                tel["degraded"] = sum(1 for b in buckets.values() if b == "standin")
                tel["total"] = len(buckets)
            raw_cracks = capture.get("cracks")
            if not isinstance(raw_cracks, list):
                raw_cracks = summary.get("cracks")
            if isinstance(raw_cracks, list):
                tel["cracks"] = [c for c in raw_cracks if isinstance(c, dict)]
            queue = capture.get("metasploit_queue")
            if not isinstance(queue, list):
                queue = frame.get("metasploit_queue") if isinstance(frame, dict) else None
            if not isinstance(queue, list) and isinstance(root, dict):
                queue = root.get("metasploit_queue")
            if isinstance(queue, list):
                tel["handshakes"] = [ev for ev in queue if isinstance(ev, dict)]
        else:
            dp = self._block(frame, root, "display-password")
            if dp and not dp.get("demo"):
                # Display-password publishes from boot ("waiting") so the
                # first appearance is still a baseline, not a surprise crack.
                tel["capture"] = True
                ssid = dp.get("ssid")
                passwd = dp.get("passwd")
                if isinstance(ssid, str) and ssid and isinstance(passwd, str) and passwd:
                    tel["cracks"] = [{
                        "ssid": ssid, "passwd": passwd, "key": ssid + "|" + passwd,
                        "source": str(dp.get("source") or "display-password"),
                    }]

        bettercap = self._block(frame, root, "bettercap")
        if bettercap:
            tel["bettercap"] = {
                "ap": max(0, _as_int(bettercap.get("ap_count"), 0)),
                "clients": max(0, _as_int(bettercap.get("client_count"), 0)),
            }
        a2c = self._block(frame, root, "a2c_brain")
        if a2c:
            obs = a2c.get("observation")
            if isinstance(obs, dict):
                tel["delta_ap"] = max(0, _as_int(obs.get("delta_ap"), 0))
                tel["delta_clients"] = max(0, _as_int(obs.get("delta_clients"), 0))

        krawl = self._block(frame, root, "krawl") or self._block(frame, root, "krawl_honeypot")
        if krawl:
            tel["krawl"] = True
            tel["hits"] = max(0, _as_int(krawl.get("honeypot_triggers"), 0))
            tel["creds"] = max(0, _as_int(krawl.get("credentials_captured"), 0))

        controls = self._block(frame, root, "loki_controls")
        if controls:
            live = controls.get("live") if isinstance(controls.get("live"), dict) else {}
            doing = live.get("doing")
            if not isinstance(doing, str):
                doing = controls.get("doing") if isinstance(controls.get("doing"), str) else ""
            tel["doing"] = doing.strip()
            last = live.get("last_event") if "last_event" in live else controls.get("last_event")
            if self.announce_controls and last is not None:
                ev_id, ev_text = _parse_control_event(last)
                if ev_id:
                    tel["control_event"] = {
                        "id": ev_id,
                        "text": ev_text or tel["doing"] or "control event",
                    }

        brain = self._block(frame, root, "companion_brain")
        if brain:
            tel["brain"] = brain
        return tel

    # ------------------------------------------------------------------
    # Events

    def _collect_events(self, tel: dict, spec: dict, profile: dict) -> tuple[list[dict], dict | None]:
        events: list[dict] = []
        weights = self.xp
        brain_block = None

        if tel["capture"]:
            pairs: list[tuple[str, dict]] = []
            in_tick: set[str] = set()
            for crack in tel["cracks"]:
                key = crack.get("key")
                if not isinstance(key, str) or not key:
                    key = "%s|%s" % (crack.get("ssid", ""), crack.get("passwd", ""))
                if not key or key in in_tick:
                    continue
                in_tick.add(key)
                pairs.append((key, crack))
            if not self._capture_baselined:
                self._capture_baselined = True
                for key, _ in pairs:
                    self._remember(self._seen_cracks, self._seen_crack_set, key)
            else:
                for key, crack in reversed(pairs):
                    if key in self._seen_crack_set:
                        continue
                    self._remember(self._seen_cracks, self._seen_crack_set, key)
                    events.append({
                        "key": "crack", "priority": 10, "useful": 1, "acts": 1,
                        "xp": weights["xp_crack"], "mood": 15.0,
                        "extra": {
                            "ssid": str(crack.get("ssid") or "?"),
                            "passwd": str(crack.get("passwd") or "?"),
                            "count": len(self._seen_crack_set),
                        },
                    })

            hs_events = [ev for ev in tel["handshakes"] if _is_handshake_event(ev)]
            if not self._handshake_baselined:
                self._handshake_baselined = True
                for ev in hs_events:
                    hid = _handshake_id(ev)
                    if hid:
                        self._remember(self._seen_handshakes, self._seen_handshake_set, hid)
            else:
                for ev in hs_events:
                    hid = _handshake_id(ev)
                    if not hid or hid in self._seen_handshake_set:
                        continue
                    self._remember(self._seen_handshakes, self._seen_handshake_set, hid)
                    events.append({
                        "key": "handshake", "priority": 40, "useful": 1, "acts": 1,
                        "xp": weights["xp_handshake"], "mood": 3.0,
                        "extra": {"source": str(ev.get("source") or "capture")},
                    })

            self._collect_engine_events(tel, events)

        if tel.get("krawl"):
            if not self._krawl_baselined:
                self._krawl_baselined = True
                self._prev_hits, self._prev_creds = tel["hits"], tel["creds"]
            else:
                delta_hits = max(0, tel["hits"] - self._prev_hits)
                delta_creds = max(0, tel["creds"] - self._prev_creds)
                self._prev_hits, self._prev_creds = tel["hits"], tel["creds"]
                if delta_hits or delta_creds:
                    events.append({
                        "key": "krawl", "priority": 50, "useful": 1, "acts": 1,
                        "xp": weights["xp_krawl"] * min(max(delta_hits, delta_creds), 10),
                        "mood": 4.0,
                        "extra": {"hits": tel["hits"], "creds": tel["creds"]},
                    })

        bc = tel.get("bettercap")
        if isinstance(bc, dict):
            if self._prev_ap is None:
                self._prev_ap, self._prev_clients = bc["ap"], bc["clients"]
            else:
                delta = max(0, bc["ap"] - self._prev_ap) + max(0, bc["clients"] - self._prev_clients)
                self._prev_ap, self._prev_clients = bc["ap"], bc["clients"]
                if delta:
                    events.append({
                        "key": "discovery", "priority": 70, "useful": 1, "acts": 1,
                        "xp": weights["xp_new_ap"] * min(delta, 10), "mood": 2.0,
                        "extra": {"new": delta},
                    })
        elif tel["delta_ap"] or tel["delta_clients"]:
            delta = tel["delta_ap"] + tel["delta_clients"]
            events.append({
                "key": "discovery", "priority": 70, "useful": 1, "acts": 1,
                "xp": weights["xp_new_ap"] * min(delta, 10), "mood": 2.0,
                "extra": {"new": delta},
            })

        control = tel.get("control_event")
        if isinstance(control, dict) and control.get("id"):
            cid = str(control["id"])
            if cid not in self._seen_control_set:
                self._remember(self._seen_controls, self._seen_control_set, cid)
                events.append({
                    "key": "control", "priority": 60, "useful": 1, "acts": 1,
                    "xp": weights["xp_control"], "mood": 1.0,
                    "extra": {"text": str(control.get("text") or "control update")},
                })

        brain = tel.get("brain")
        if isinstance(brain, dict):
            actors_raw = brain.get("actors")
            actors = [a for a in actors_raw if isinstance(a, dict)] if isinstance(actors_raw, list) else []
            chosen = None
            chosen_weight = None
            for actor in actors:
                weight = _as_float(actor.get("weight"), 0.0)
                if chosen is None or weight > chosen_weight:
                    chosen, chosen_weight = actor, weight
            actor_id = ""
            actor_name = ""
            suggestion = ""
            if chosen is not None:
                raw_id = chosen.get("id")
                actor_id = str(raw_id) if raw_id not in (None, "") else str(chosen.get("name") or "")
                actor_name = str(chosen.get("name") or actor_id)
                suggestion = _suggestion_text(chosen)
            if not actor_id:
                actor_id = str(brain.get("actor") or "")
            brain_block = {
                "actor": actor_id,
                "updates": max(0, _as_int(brain.get("updates"), 0)),
                "value": _scalar(brain.get("value")),
                "best": _scalar(brain.get("best")),
            }
            if suggestion:
                sig = (actor_id, suggestion)
                if sig != self._brain_sig:
                    self._brain_sig = sig
                    events.append({
                        "key": "brain", "priority": 80, "useful": 0, "acts": 1,
                        "xp": weights["xp_brain"], "mood": 2.0,
                        "extra": {"suggestion": suggestion, "actor": actor_name or actor_id},
                    })

        return events, brain_block

    def _collect_engine_events(self, tel: dict, events: list[dict]) -> None:
        weights = self.xp
        engines = tel.get("engines") or {}
        if engines:
            if not self._engines_baselined:
                self._engines_baselined = True
                self._engine_state = dict(engines)
                return
            prev = self._engine_state
            for name in sorted(engines):
                new_bucket = engines[name]
                old_bucket = prev.get(name)
                if old_bucket == new_bucket:
                    continue
                prev[name] = new_bucket
                if old_bucket is None:
                    continue
                if new_bucket == "up" and old_bucket != "up":
                    events.append({
                        "key": "engine_up", "priority": 30, "useful": 1, "acts": 1,
                        "xp": weights["xp_engine_up"], "mood": 5.0,
                        "extra": {"engine": name},
                    })
                elif old_bucket == "up" and new_bucket in ("standin", "down", "off"):
                    events.append({
                        "key": "engine_down", "priority": 20, "useful": 1, "acts": 1,
                        "xp": weights["xp_engine_down"], "mood": -8.0,
                        "extra": {"engine": name},
                    })
            return
        running = tel["running"]
        if not self._running_baselined:
            self._running_baselined = True
            self._prev_running = running
            return
        delta = running - self._prev_running
        self._prev_running = running
        if delta > 0:
            events.append({
                "key": "engine_up", "priority": 30, "useful": 1, "acts": 1,
                "xp": weights["xp_engine_up"] * min(delta, 10), "mood": 5.0,
                "extra": {"engine": "an engine"},
            })
        elif delta < 0:
            events.append({
                "key": "engine_down", "priority": 20, "useful": 1, "acts": 1,
                "xp": weights["xp_engine_down"], "mood": -8.0,
                "extra": {"engine": "an engine"},
            })

    # ------------------------------------------------------------------
    # Status voice

    def _status(self, tel: dict) -> tuple[str, dict]:
        if tel.get("doing"):
            return "doing", {"doing": tel["doing"]}
        if tel.get("degraded", 0) > 0:
            return "status_degraded", {}
        if tel.get("running", 0) > 0:
            return "status_running", {}
        if self._seen_crack_set and (tel.get("capture") or self._capture_baselined):
            return "status_cracks", {}
        return "idle", {}

    def _pick_status(self, spec: dict, key: str, values: dict) -> str:
        lines = spec["voice"].get(key) or spec["voice"]["idle"]
        sig = "|".join(str(values.get(k, "")) for k in
                       ("doing", "running", "total", "degraded", "cracks", "iface"))
        index = (sum(ord(ch) for ch in sig) + len(key)) % len(lines)
        return _fmt(lines[index], values)

    def _pick_voice(self, spec: dict, key: str, values: dict, rotate: bool = False) -> str:
        lines = spec["voice"].get(key) or spec["voice"].get("idle") or ("...",)
        if rotate:
            cursor_key = (spec["id"], key)
            index = self._voice_cursor.get(cursor_key, 0)
            self._voice_cursor[cursor_key] = index + 1
            template = lines[index % len(lines)]
        else:
            template = lines[0]
        return _fmt(template, values)

    def _base_values(self, spec: dict, profile: dict, tel: dict | None = None) -> dict:
        tel = tel if isinstance(tel, dict) else {}
        return {
            "name": spec["name"],
            "role": spec["role"],
            "id": spec["id"],
            "ssid": "?",
            "passwd": "?",
            "count": len(self._seen_crack_set),
            "cracks": len(self._seen_crack_set),
            "running": _as_int(tel.get("running"), 0),
            "total": _as_int(tel.get("total"), 0),
            "degraded": _as_int(tel.get("degraded"), 0),
            "hits": _as_int(tel.get("hits"), 0),
            "creds": _as_int(tel.get("creds"), 0),
            "source": "capture",
            "engine": "engine",
            "doing": str(tel.get("doing") or ""),
            "text": "",
            "suggestion": "",
            "actor": "",
            "new": 0,
            "level": self._level(profile["xp"]),
            "iface": str(tel.get("iface") or ""),
            "mood": _mood_name(profile["mood_score"]),
        }

    # ------------------------------------------------------------------
    # FEED / PLAY queue fallback (pet_actions)

    def _drain_queues(self, frame: dict, root, now: float) -> None:
        queues = []
        seen_ids: set[int] = set()
        for holder in (frame, root):
            if not isinstance(holder, dict):
                continue
            queue = holder.get("companion_actions")
            if isinstance(queue, list) and id(queue) not in seen_ids:
                seen_ids.add(id(queue))
                queues.append(queue)
        for queue in queues:
            if not queue:
                continue
            try:
                batch = list(queue)
                del queue[: len(batch)]
            except Exception:
                continue
            for entry in batch:
                if isinstance(entry, dict):
                    action = entry.get("action") or entry.get("kind") or entry.get("name")
                    source = entry.get("source") or ""
                elif isinstance(entry, str):
                    action = entry
                    source = ""
                else:
                    continue
                if not isinstance(action, str) or not action.strip():
                    continue
                self._apply_locked(action, source=str(source), now=now)

    # ------------------------------------------------------------------
    # Profiles / totals

    def _profile(self, theme) -> dict:
        key = normalize_theme_key(theme) or DEFAULT_THEME
        cid = COMPANIONS[key]["id"]
        profile = self._profiles.get(cid)
        if not isinstance(profile, dict):
            profile = {"xp": 0, "useful": 0, "acts": 0, "mood_score": MOOD_START}
            self._profiles[cid] = profile
        return profile

    def _total_useful(self) -> int:
        return sum(int(p.get("useful", 0)) for p in self._profiles.values() if isinstance(p, dict))

    def _total_acts(self) -> int:
        return sum(int(p.get("acts", 0)) for p in self._profiles.values() if isinstance(p, dict))

    def _level(self, xp) -> int:
        return 1 + max(0, int(xp)) // self.xp_per_level

    def _xp_next(self, xp) -> int:
        return self._level(xp) * self.xp_per_level

    def _remember(self, items: list, seen: set, key: str) -> None:
        if not isinstance(key, str) or not key or key in seen:
            return
        seen.add(key)
        items.append(key)
        if len(items) > self.seen_limit:
            overflow = len(items) - self.seen_limit
            for old in items[:overflow]:
                seen.discard(old)
            del items[:overflow]
        self._dirty = True

    # ------------------------------------------------------------------
    # Persistence

    def _state_file(self) -> Path:
        return Path(os.path.expanduser(self.state_path))

    def _load(self) -> None:
        try:
            raw = self._state_file().read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        profiles = data.get("profiles")
        if isinstance(profiles, dict):
            for cid, prof in profiles.items():
                if not isinstance(cid, str) or not isinstance(prof, dict):
                    continue
                if cid not in {spec["id"] for spec in COMPANIONS.values()}:
                    continue
                self._profiles[cid] = {
                    "xp": max(0, _as_int(prof.get("xp"), 0)),
                    "useful": max(0, _as_int(prof.get("useful"), 0)),
                    "acts": max(0, _as_int(prof.get("acts"), 0)),
                    "mood_score": _clamp(_as_float(prof.get("mood_score"), MOOD_START)),
                }
        for field, items, seen in (
            ("seen_cracks", self._seen_cracks, self._seen_crack_set),
            ("seen_handshakes", self._seen_handshakes, self._seen_handshake_set),
            ("seen_controls", self._seen_controls, self._seen_control_set),
        ):
            values = data.get(field)
            if not isinstance(values, list):
                continue
            for item in values[-self.seen_limit:]:
                if isinstance(item, str) and item and item not in seen:
                    seen.add(item)
                    items.append(item)

    def _save(self) -> None:
        if not self.persist:
            self._dirty = False
            return
        payload = {
            "version": 1,
            "updated": time.time(),
            "profiles": {cid: dict(prof) for cid, prof in self._profiles.items()},
            "seen_cracks": self._seen_cracks[-self.seen_limit:],
            "seen_handshakes": self._seen_handshakes[-self.seen_limit:],
            "seen_controls": self._seen_controls[-self.seen_limit:],
        }
        try:
            path = self._state_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            logger.debug("[Companions] could not save state to %s", self.state_path, exc_info=True)
        self._dirty = False


Plugin = CompanionPlugin  # type: ignore[misc]

__all__ = [
    "COMPANIONS",
    "CompanionPlugin",
    "DEFAULT_STATE_PATH",
    "DEFAULT_THEME",
    "MOOD_START",
    "Plugin",
    "VOICE_KEYS",
    "XP_DEFAULTS",
    "companion_for_theme",
    "normalize_theme_key",
    "theme_label",
]
