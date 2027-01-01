#!/usr/bin/env python3
"""Render Loki's 480x320 TFT gallery from the real UI code (headless).

Every PNG under `docs/screenshots/` is a real frame of the Loki compositor
(`LokiUI`) at 480x320.  The stock `config.toml` boots the real plugin set
(`main.discover_plugins` + `main.instantiate_plugins`: themes,
loki_animation, companions, companion_brain, loki_controls, pet_actions,
capture_engines, a2c_brain, display-password, memtemp, krawl_honeypot,
badusb), a short deterministic demo run drives them through `on_tick()`,
and the frames are composited by `LokiUI._compose()` on a fake framebuffer
- the same code path that paints the Pi's ILI9486 panel (themes.render_theme,
dragon_art v2 sprite, loki_tiles.py tiles, the page renderers, the chip dock,
the companion nameplate/bubble/controls, FEED/PLAY buttons, status bar).

Usage::

    python scripts/capture_screenshots.py              # write docs/screenshots/
    python scripts/capture_screenshots.py --check      # render in memory and
                                                       # compare with files on disk
    python scripts/capture_screenshots.py --out DIR    # somewhere else
    python scripts/capture_screenshots.py --list       # names of every frame
    python scripts/capture_screenshots.py --only pages/

What is real and what is pinned
-------------------------------
* Real: config.toml -> plugins -> shared_state -> LokiUI -> PNG.
* Demo data (pinned so the gallery is the same on every machine):
    - LAN IP 10.0.0.42, host name 'loki', CPU 47.2 C / 12 %, RAM 41 %
      (190 / 460 MB) - instead of whatever the machine running this reports;
    - a capture scenario: 10 engines counted running (bettercap, mimikatz,
      kismet, airodump, hcxtools, hashcat + the 4 helpers), 4 Python stand-ins
      (wifite2, airgeddon, gps, metasploit), 1 hardware slot (marauder),
      6 cracked networks in handshakes/hashcat.potfile;
    - 5 Krawl attackers on the map (documentation IPs 203.0.113.0/24,
      198.51.100.0/24, 192.0.2.0/24 + one LAN client);
    - an adult Loki (XP 88, happy);
    - a2c_brain / companion_brain RNG seeded, decision_interval 0 so every
      tick of the demo is a learning step.
* Fonts are pinned to Pillow's bundled scalable font
  (`ImageFont.load_default(size=...)`) so the frames do not depend on which
  system fonts exist (the Pi's DejaVuSans.ttf vs a Windows box without it).
  Pass `--system-fonts` to let the UI pick system fonts instead (the output
  then only matches on machines with the same fonts installed).
* The generator never touches the user's state: every state file
  (a2c_state.json, pet_state.json, companions.json, companion_brain.json,
  dragon_state.json, theme.txt, captures/, badusb payloads dir) is redirected
  to a throw-away temp dir that is deleted when the run ends.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import logging
import os
import random
import shutil
import sys
import tempfile
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "docs" / "screenshots"
WIDTH, HEIGHT = 480, 320

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# ---------------------------------------------------------------------------
# Demo scenario constants (everything a viewer sees that is not the stock
# config lives here so the gallery can be re-tuned in one place).
# ---------------------------------------------------------------------------

DEMO_IP = "10.0.0.42"
DEMO_HOSTNAME = "loki"
DEMO_IFACE = "wlan1"
DEMO_TEMP_C = 47.2
DEMO_LOAD = 12.0
DEMO_MEM = {
    "total_mb": 460,
    "used_mb": 190,
    "available_mb": 270,
    "ram_pct": 41.3,
    "swap_total_mb": 1024,
    "swap_used_mb": 128,
    "swap_pct": 12.5,
}

#: potfile lines written for the main scenario (oldest first -> the last line
#: is the newest = the first entry parse_potfiles() returns).
SCENARIO_CRACKS = [
    ("HomeSweetHome", "hunter2"),
    ("BeanThere", "espresso"),
    ("LibraryGuest", "books123"),
    ("NeonGrid", "voltage"),
    ("NightOwlCafe", "moonlight"),
    ("CafeNet", "latte"),
]
HERO_CRACK = ("CafeNet", "latte")

#: one extra crack per companion, so each companion shot has a fresh quip.
COMPANION_CRACKS = {
    "lair": ("DragonHoard", "firefly"),
    "rick_and_morty": ("GarageLab", "wubbalubba"),
    "adventure_land": ("Treehouse", "swordfish"),
    "cyber": ("SynthWave", "neon42"),
    "space": ("Mothership", "stardust"),
    "forest": ("MossyOak", "hoot-hoot"),
}

#: theme key -> (companion name, role, file slug)
THEMES = [
    ("lair", "Ember", "Hoard Keeper", "lair"),
    ("rick_and_morty", "Rick", "Lab Chief", "rick-and-morty"),
    ("adventure_land", "Finn", "Quest Scout", "adventure-land"),
    ("cyber", "Volt", "Grid Engineer", "cyber"),
    ("space", "Cosmo", "Sky Scout", "space"),
    ("forest", "Hoot", "Night Watch", "forest"),
]
COMPANION_SLUGS = {"Ember": "ember", "Rick": "rick", "Finn": "finn", "Volt": "volt", "Cosmo": "cosmo", "Hoot": "hoot"}

#: Krawl attackers shown on the KRAWL page (ip, city, country, lat, lon,
#: requests, age seconds, category, local).
KRAWL_ENTRIES = [
    ("203.0.113.47", "Berlin", "DE", 52.52, 13.405, 18, 12, "attacker", False),
    ("198.51.100.23", "Ashburn", "US", 39.0438, -77.4874, 11, 47, "bad_crawler", False),
    ("192.0.2.88", "Tokyo", "JP", 35.6762, 139.6503, 7, 125, "attacker", False),
    ("203.0.113.9", "Sao Paulo", "BR", -23.5505, -46.6333, 4, 260, "attacker", False),
    ("10.0.0.15", "", "", None, None, 3, 45, "attacker", True),
]

#: capture-engine states for the demo: (status, fields).  summary.running
#: counts status in running/ok/idle/waiting -> 11 running of 16.
#: wifite2's one-step fix, mirrored from plugins/capture_engines.py so the
#: tools roster shows the same command the web fix button runs.
WIFITE2_FIX = (
    "sudo apt-get install -y wifite || (sudo git clone --depth 1 "
    "https://github.com/kimocoder/wifite2 /opt/wifite2 && printf "
    "'#!/bin/sh\\nexec python3 /opt/wifite2/wifite.py \"$@\"\\n' | "
    "sudo tee /usr/local/bin/wifite2 >/dev/null && sudo chmod +x "
    "/usr/local/bin/wifite2)"
)

ENGINES_DEMO = {
    "bettercap": ("running", {
        "pid": 412,
        "last_result": "wlan1 - 14 APs - 21 clients - handshakes/bettercap.pcap",
    }),
    "mimikatz": ("running", {
        "pid": 418,
        "last_result": "sekurlsa::logonpasswords -> 3 creds from lsass (mimikatz.log)",
    }),
    "kismet": ("running", {
        "pid": 433,
        "last_result": "wlan1 - kismet_server pid 433 - wardriving",
    }),
    "wifite2": ("degraded", {
        "standin": True,
        "last_result": "Python scan stand-in (not wifite2)",
        "fix": "install the native binary: " + WIFITE2_FIX,
        "fix_command": WIFITE2_FIX,
    }),
    "airgeddon": ("degraded", {
        "standin": True,
        "last_result": "Python scan stand-in (not airgeddon)",
    }),
    "airodump": ("running", {
        "pid": 441,
        "last_result": "wlan1 - 14 APs -> handshakes/airodump-01.cap",
    }),
    "marauder": ("hardware", {
        "last_result": "ESP32 Marauder devboard not attached at /dev/ttyUSB0",
    }),
    "metasploit": ("degraded", {
        "standin": True,
        "last_result": "Python scan stand-in (not msfconsole)",
    }),
    "gps": ("degraded", {
        "standin": True,
        "last_result": "Python GPS reader waiting for a fix",
    }),
    "hcxtools": ("running", {
        "last_result": "2 capture(s) -> 22000 hash ready",
    }),
    "hashcat": ("idle", {
        "last_result": "3 hashes queued - potfile has 6 cracks",
    }),
    "wpa_sec": ("ok", {
        "last_result": "local queue: 0 capture(s) pending (set api_key to upload)",
    }),
    "onlinehashcrack": ("ok", {
        "last_result": "local queue: 0 capture(s) pending (set email to upload)",
    }),
    "webgpsmap": ("ok", {
        "last_result": "6 cracks -> handshakes/webgpsmap.html",
    }),
    "wigle": ("ok", {
        "last_result": "exported 6 rows -> handshakes/wigle.csv",
    }),
    "h4x_tools": ("running", {
        "last_result": "H4X-Tools d1d62d8: 18 tools -> h4x/h4x_tools_catalog.json",
    }),
}

#: A tree whose engine registry still carries the pre-swap wifite key gets
#: the demo state's entry aliased and its row renamed (see _rename_demo_engines)
#: so the shots always read wifite2, once each, 16 engines total.
ENGINE_ALIASES = {
    "wifite2": ("wifite",),
}

#: baseline (before the event tick): hashcat is still recycling after the
#: first run -> summary.running is 9, then 10 after it comes up (engines_up).
HASHCAT_BASELINE = ("restarting", {
    "last_result": "recycling after clean exit (bounded keepalive sleep); relaunching automatically",
})

#: fake handshake captures so collect_metasploit_events() has something real
#: to queue on the tools/brain pages (24-byte pcap headers).
PCAP_FILES = {
    "bettercap.pcap": b"\xd4\xc3\xb2\xa1\x02\x00\x04\x00" + b"\x00" * 16,
    "mimikatz-01.pcap": b"\xd4\xc3\xb2\xa1\x02\x00\x04\x00" + b"\x00" * 16,
    "airodump-01.cap": b"\xd4\xc3\xb2\xa1\x02\x00\x04\x00" + b"\x00" * 16,
}

DARK = (8, 10, 18)
CAPTION_FG = (228, 238, 250)
CAPTION_ACCENT = (120, 235, 170)


# ---------------------------------------------------------------------------
# Small helpers: clock freezing, font pinning, image compare
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def frozen_clock(mono=None, epoch=None):
    """Freeze time.monotonic() / time.time() for deterministic rendering."""
    real_mono, real_time = time.monotonic, time.time
    if mono is not None:
        time.monotonic = lambda: mono  # type: ignore[assignment]
    if epoch is not None:
        time.time = lambda: epoch  # type: ignore[assignment]
    try:
        yield
    finally:
        time.monotonic, time.time = real_mono, real_time


_ORIG_TRUETYPE = None


def pin_fonts():
    """Make ImageFont.truetype fail -> Pillow's bundled scalable font."""
    global _ORIG_TRUETYPE
    from PIL import ImageFont

    if _ORIG_TRUETYPE is None:
        _ORIG_TRUETYPE = ImageFont.truetype

    original = _ORIG_TRUETYPE

    def _no_system_font(font=None, *args, **kwargs):
        # Pillow's load_default(size=...) feeds a BytesIO to truetype(); let
        # that through, block only system font names/paths.
        if isinstance(font, (str, bytes, os.PathLike)):
            raise OSError("system fonts pinned off (capture_screenshots.py)")
        return original(font, *args, **kwargs)

    ImageFont.truetype = _no_system_font


def unpin_fonts():
    global _ORIG_TRUETYPE
    if _ORIG_TRUETYPE is not None:
        from PIL import ImageFont

        ImageFont.truetype = _ORIG_TRUETYPE
        _ORIG_TRUETYPE = None


def _redirect_paths(value, tmp_root):
    if isinstance(value, str):
        loki_dir = str(tmp_root / "loki")
        var_dir = str(tmp_root / "var")
        return (
            value.replace("~/.local/share/loki", loki_dir)
            .replace("/var/lib/loki", var_dir)
        )
    if isinstance(value, dict):
        return {k: _redirect_paths(v, tmp_root) for k, v in value.items()}
    if isinstance(value, list):
        return [_redirect_paths(v, tmp_root) for v in value]
    return value


class _FakeDisplay:
    """Headless LokiDisplay stand-in: keeps the frames LokiUI pushes."""

    def __init__(self):
        self.frames = []
        self.fb = object()
        self.available = True
        self.closed = False

    def draw_frame(self, image):
        self.frames.append(image)
        return True

    def close(self):
        self.closed = True


def _quiet_logging():
    logging.basicConfig(level=logging.ERROR)
    for name in ("loki.ui", "loki.dragon", "loki.themes", "loki.controls",
                 "loki.krawl", "loki.companions", "loki.brain", "loki.anim",
                 "loki", "capture_engines", "a2c_brain", "memtemp"):
        logging.getLogger(name).setLevel(logging.CRITICAL)


# ---------------------------------------------------------------------------
# The studio: boots the real stock config + plugins on a fake framebuffer
# ---------------------------------------------------------------------------


class Studio:
    """One headless Loki boot + the demo scenario helpers."""

    def __init__(self, width=WIDTH, height=HEIGHT, system_fonts=False):
        self.width = int(width)
        self.height = int(height)
        self.system_fonts = bool(system_fonts)
        self._seq = 0
        self._pet_queue = []
        self._bettercap = None
        self._closed = False
        self._boot()

    # -- boot -----------------------------------------------------------

    def _boot(self):
        if not self.system_fonts:
            pin_fonts()
        self.tmp = Path(tempfile.mkdtemp(prefix="loki-shots-"))
        self._old_xdg = os.environ.get("XDG_DATA_HOME")
        os.environ["XDG_DATA_HOME"] = str(self.tmp)
        raw = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
        cfg = _redirect_paths(copy.deepcopy(raw), self.tmp)

        plugins_cfg = cfg.setdefault("plugins", {})
        display_cfg = plugins_cfg.setdefault("display", {})
        display_cfg.update({
            "scene": "both",
            "pages": ["scene", "brain", "tools", "krawl"],
            "start_page": "scene",
            "status_bar": True,
            "dock": True,
            "rotate_seconds": 0,
        })
        plugins_cfg.setdefault("themes", {}).update({
            "active": "rick_and_morty",
            "rotate": 0,
            "state_path": str(self.tmp / "loki" / "theme.txt"),
        })
        plugins_cfg.setdefault("a2c_brain", {}).update({
            "enabled": True,
            "learning": True,
            "deterministic": False,
            "seed": 11,
            "decision_interval": 0.0,
            "save_every_steps": 1000000,
            "state_path": str(self.tmp / "loki" / "a2c_state.json"),
        })
        plugins_cfg.setdefault("companion_brain", {}).update({
            "enabled": True,
            "seed": 7,
            "state_path": str(self.tmp / "loki" / "companion_brain.json"),
        })
        plugins_cfg.setdefault("companions", {}).update({
            "theme": "",
            "state_path": str(self.tmp / "loki" / "companions.json"),
        })
        plugins_cfg.setdefault("pet_actions", {}).update({
            "state_path": str(self.tmp / "loki" / "pet_state.json"),
        })
        plugins_cfg.setdefault("capture_engines", {}).update({
            "run_dir": str(self.tmp / "loki" / "captures"),
            "iface": DEMO_IFACE,
            "tick_interval": 1e9,       # supervisor.tick() stays out of the demo
            "auto_start": True,
            "restart": True,
        })
        plugins_cfg.setdefault("memtemp", {}).update({
            "scale": "celsius",
            "chip": True,
            "ip": True,
        })
        plugins_cfg.setdefault("badusb", {}).update({
            "payloads_dir": str(self.tmp / "loki" / "badusb" / "payloads"),
        })
        plugins_cfg.setdefault("loki_controls", {}).update({
            "hold_seconds": 3600.0,   # keep the control phrase steady in the demo
        })
        cfg.setdefault("dragon", {})["state_path"] = str(self.tmp / "var" / "dragon_state.json")
        self.cfg = cfg

        import main as loki_main
        from loki_ui import LokiUI

        self.main = loki_main
        self.display = _FakeDisplay()
        self.ui = LokiUI(self.display, config=cfg, width=self.width, height=self.height)
        mods = loki_main.discover_plugins(custom_dir=str(self.tmp / "custom_plugins"))
        self.plugins = loki_main.instantiate_plugins(mods, cfg)
        self.shared = {}
        ctx = loki_main.LokiContext(cfg, self.shared, self.display, self.ui, web_ui=None)
        self.ui.set_shared_state(self.shared)
        for name, plugin in self.plugins.items():
            loki_main.safe_call("on_start", name, plugin, ctx)

        # The dragon renders in a 10 fps thread; drive its frame counter by
        # hand instead so every screenshot picks an exact frame.
        self.dragon = self.plugins.get("loki_animation")
        if self.dragon is not None:
            self.dragon._stop_flag = True
            thread = getattr(self.dragon, "_thread", None)
            if thread is not None and thread.is_alive():
                thread.join(timeout=2.0)
            self.dragon._thread = None
            # The blink schedule draws from an unseeded RNG; seed it so the
            # same frame number always blinks (or doesn't) the same way.
            animator = getattr(self.dragon, "_animator", None)
            if animator is not None:
                animator._rng = random.Random(20261231)
                animator._blink_starts = []
        # Krawl polls a live server in a thread; stop it and feed the demo map.
        self.krawl = self.plugins.get("krawl_honeypot")
        if self.krawl is not None:
            self.krawl._stop.set()
            thread = getattr(self.krawl, "_thread", None)
            if thread is not None and thread.is_alive():
                # one poll may still be inside urlopen (3 s timeout) - wait it
                # out so its _mark_offline() cannot land after the demo map.
                thread.join(timeout=8.0)
            self.krawl._thread = None

        self._pin_memtemp()
        self._write_pcaps()
        self._pet_queue = []
        # Epoch the KRAWL demo entries were stamped at (see setup_krawl);
        # krawl_map_snapshot() pins "now" to it so the entry ages never tick.
        self._krawl_epoch = None

    def _pin_memtemp(self):
        """Point memtemp's readers at the demo Pi readings (CPU 47.2 C, ...)."""
        try:
            import plugins.memtemp as memtemp_mod
        except Exception:
            return
        host = {"hostname": DEMO_HOSTNAME, "ip": DEMO_IP, "iface": DEMO_IFACE,
                "ips": {DEMO_IFACE: DEMO_IP}}
        memtemp_mod.read_cpu_temp_c = lambda paths=None: DEMO_TEMP_C
        memtemp_mod.read_meminfo = lambda path=None: dict(DEMO_MEM)
        memtemp_mod.cpu_load_percent = lambda loadavg=None, cpus=None: DEMO_LOAD
        memtemp_mod.collect_host_info = lambda: dict(host, ips=dict(host["ips"]))
        plugin = self.plugins.get("memtemp")
        if plugin is not None:
            plugin.scale = "celsius"
            plugin.update_interval = 1e9
            plugin._last = float("-inf")
            plugin._last_ips = float("-inf")
            plugin._host = dict(host, ips=dict(host["ips"]))
            plugin._refresh()
            plugin._publish_chips()

    def _write_pcaps(self):
        folder = self.handshakes_dir
        folder.mkdir(parents=True, exist_ok=True)
        for name, payload in PCAP_FILES.items():
            path = folder / name
            if not path.exists():
                path.write_bytes(payload)

    # -- paths ----------------------------------------------------------

    @property
    def handshakes_dir(self):
        return self.tmp / "loki" / "captures" / "handshakes"

    @property
    def _capture(self):
        return self.plugins["capture_engines"]

    @property
    def _companions(self):
        return self.plugins.get("companions")

    @property
    def _display_password(self):
        return self.plugins.get("display-password")

    # -- main-loop tick -------------------------------------------------

    def tick(self):
        """One iteration of main.py's loop body (state gather -> on_tick ->
        composite -> publish), with publish_scene_state like main.py does."""
        self._seq += 1
        frame = {}
        frame["system"] = self.main._system_stats()
        frame["plugins"] = [{"name": n, "status": "active"} for n in self.plugins]
        for name, plugin in self.plugins.items():
            try:
                st = getattr(plugin, "state", None)
                if st is not None:
                    frame[name] = st
            except Exception:
                pass
        if not isinstance(frame.get("pet_actions"), list):
            frame["pet_actions"] = self._pet_queue
        else:
            self._pet_queue = frame["pet_actions"]
        snapshot = self.krawl_map_snapshot()
        if isinstance(snapshot, dict):
            frame["krawl_map"] = snapshot
        if self._bettercap is not None:
            frame["bettercap"] = dict(self._bettercap)
        for name, plugin in self.plugins.items():
            self.main.safe_call("on_tick", name, plugin, frame)
        tm = time.monotonic()
        self._push_dragon(self._seq)
        self.ui.render(now=tm, force=True)
        frame["ui"] = self.ui.state
        self.main.publish_scene_state(frame, self.ui)
        self.main.publish_web_state(frame, self.plugins, None)
        self.shared.update(frame)
        for stale in [k for k in self.shared if k not in frame]:
            del self.shared[stale]
        return frame

    # -- scenario knobs -------------------------------------------------

    def set_dragon(self, xp=None, mood=None, hunger=None, energy=None, interactions=None):
        plugin = self.dragon
        if plugin is None or plugin._state is None:
            return
        with plugin._lock:
            state = plugin._state
            if xp is not None:
                state.xp = int(xp)
            if mood is not None:
                state.mood = int(mood)
            if hunger is not None:
                state.hunger = int(hunger)
            if energy is not None:
                state.energy = int(energy)
            if interactions is not None:
                state.interactions = int(interactions)
            state.last_updated = time.time()

    def set_bettercap(self, ap_count, client_count, error_count=0, http_status=200):
        self._bettercap = {
            "ap_count": int(ap_count),
            "client_count": int(client_count),
            "error_count": int(error_count),
            "last_http_status": int(http_status),
        }

    @staticmethod
    def _registry_name(status, name):
        """The key this tree's engine registry uses for demo engine *name*."""
        if name in status:
            return name
        for alias in ENGINE_ALIASES.get(name, ()):
            if alias in status:
                return alias
        return None

    def _rename_demo_engines(self):
        """Show the swapped wifite2 name in the demo snapshot.

        A tree whose registry still carries the pre-swap wifite key gets the
        snapshot's engine row renamed in place (same record, same count:
        16 engines), so the shots never show the old name twice.
        """
        state = self._capture._cached_state
        engines = state.get("engines") if isinstance(state, dict) else None
        if not isinstance(engines, dict):
            return
        for name, aliases in ENGINE_ALIASES.items():
            if name in engines:
                continue
            for alias in aliases:
                if alias not in engines:
                    continue
                rebuilt = {}
                for key, value in engines.items():
                    if key == alias:
                        record = dict(value)
                        record["name"] = name
                        rebuilt[name] = record
                    else:
                        rebuilt[key] = value
                engines = rebuilt
                state["engines"] = engines
                break
        # keep the one-step fix wording steady across registry renames
        for name, (_status, fields) in ENGINES_DEMO.items():
            if "fix" not in fields:
                continue
            record = engines.get(name)
            if isinstance(record, dict):
                record["fix"] = fields["fix"]
                record["fix_command"] = fields.get("fix_command", "")
        summary = state.get("summary")
        if isinstance(summary, dict):
            summary["total"] = len(engines)

    def set_engines(self, hashcat_up=True):
        """Write the demo statuses into the real capture supervisor."""
        supervisor = getattr(self._capture, "supervisor", None)
        if supervisor is None:
            return
        table = dict(ENGINES_DEMO)
        if not hashcat_up:
            table["hashcat"] = HASHCAT_BASELINE
        status = supervisor._status
        for name, (state_name, fields) in table.items():
            target = self._registry_name(status, name)
            if target is None:
                continue
            record = status[target]
            record["status"] = state_name
            record["standin"] = bool(fields.get("standin", False))
            record["last_error"] = None
            record["pid"] = fields.get("pid")
            record["last_result"] = fields.get("last_result", "")
            record.pop("iface_missing", None)
            record["next_run"] = None
        self._capture._refresh()
        self._rename_demo_engines()

    def write_potfile(self, pairs):
        folder = self.handshakes_dir
        folder.mkdir(parents=True, exist_ok=True)
        text = "".join("%s:%s\n" % (ssid, passwd) for ssid, passwd in pairs)
        (folder / "hashcat.potfile").write_text(text, encoding="utf-8")

    def refresh_captures(self):
        """Re-read the potfile through the real supervisor -> cracks show up."""
        self._capture._refresh()
        self.pick_display_crack()

    def pick_display_crack(self, ssid=HERO_CRACK[0]):
        """Make the display-password card/tile show *ssid* (real cycle)."""
        plugin = self._display_password
        if plugin is None:
            return
        plugin._loki_state = {"capture_engines": self._capture.state}
        try:
            plugin.refresh(force=True)
            for _ in range(32):
                entry = plugin._lastpass if isinstance(plugin._lastpass, dict) else {}
                if str(entry.get("ssid", "")) == ssid:
                    break
                plugin.refresh(force=True)
        except Exception:
            logging.getLogger("loki.shots").debug("display-password refresh failed", exc_info=True)

    def pet_action(self, action):
        hook = self.shared.get("pet_action") if isinstance(self.shared, dict) else None
        if callable(hook):
            return hook(action)
        return None

    def setup_krawl(self, hits=7, creds=2, attackers=9, accesses=14, attacks=128):
        plugin = self.krawl
        if plugin is None:
            return
        now_epoch = time.time()
        self._krawl_epoch = now_epoch
        with plugin._lock:
            plugin._status.update({
                "enabled": True,
                "online": True,
                "total_attacks": int(attacks),
                "honeypot_triggers": int(hits),
                "credentials_captured": int(creds),
                "attackers": int(attackers),
                "accesses": int(accesses),
                "last_trigger": now_epoch - 18,
                "last_error": None,
            })
        feed = getattr(plugin, "_map", None)
        if feed is None:
            return
        entries = []
        for ip, city, country, lat, lon, requests, age, category, local in KRAWL_ENTRIES:
            entries.append({
                "ip": ip,
                "city": city,
                "country": country,
                "lat": lat,
                "lon": lon,
                "local": bool(local),
                "requests": int(requests),
                "category": category,
                "last_seen": now_epoch - int(age),
                "label": city or ("local" if local else ""),
            })
        with feed._lock:
            feed._snapshot.update({
                "enabled": True,
                "online": True,
                "source": "live",
                "error": "",
                "updated": now_epoch,
                "version": 9,
                "entries": entries,
            })
            feed._pulses = {"203.0.113.47": now_epoch - 0.4}

    def krawl_map_snapshot(self):
        if self.krawl is None:
            return None
        source = getattr(self.krawl, "map_snapshot", None)
        if not callable(source):
            return None
        try:
            epoch = getattr(self, "_krawl_epoch", None)
            if epoch is None:
                return source()
            # Pin "now" to the instant the demo entries were stamped: the
            # entries' ages ("12s", "47s", ...) and the pulse ring must not
            # tick with wall-clock time between setup_krawl() and whichever
            # frame renders them -- that made --check drift by a second
            # whenever the run crossed a second boundary.
            with frozen_clock(None, epoch):
                return source()
        except Exception:
            return None

    def switch_theme(self, theme):
        plugin = self.plugins.get("themes")
        if plugin is not None and callable(getattr(plugin, "switch", None)):
            plugin.switch(theme, persist=False)

    @contextlib.contextmanager
    def hidden_crack_card(self):
        """Stand the cracked-AP card down while a scene-like frame is taken.

        display-password's priority-60 renderer replaces the scene page with
        the full-screen card whenever a crack is on show (that card is its
        own shot, extras/cracked-access-point.png).  The theme / companion /
        FEED-PLAY frames want the dragon scene, so _lastpass is cleared for
        the render and put straight back afterwards; the PASSWORD chip stays.
        """
        plugin = self._display_password
        saved = getattr(plugin, "_lastpass", None) if plugin is not None else None
        if plugin is not None:
            plugin._lastpass = None
        try:
            yield
        finally:
            if plugin is not None:
                plugin._lastpass = saved

    def quieten_pet(self, seconds=30.0):
        """Age pet.last_ts so the 3.5 s dashboard FEED/PLAY message banner is
        over and the scene bubble falls back to the live control line."""
        plugin = self.plugins.get("pet_actions")
        if plugin is None:
            return
        with plugin._lock:
            try:
                if float(getattr(plugin, "_last_ts", 0.0) or 0.0) > 0.0:
                    plugin._last_ts = float(plugin._last_ts) - float(seconds)
            except (TypeError, ValueError):
                plugin._last_ts = 0.0

    def quieten_companion(self, seconds=3600.0):
        """Expire the companion's fresh quip so its bubble goes back to the
        live control line (speaking False -> status/live text)."""
        plugin = self._companions
        if plugin is None:
            return
        with plugin._lock:
            quip = getattr(plugin, "_quip", None)
            if isinstance(quip, dict):
                try:
                    quip["ts"] = float(quip.get("ts", 0.0)) - float(seconds)
                except (TypeError, ValueError):
                    quip["ts"] = 0.0

    def settle_scene(self):
        """Let the scene bubble fall back to the live control line
        ("doing - N/16 engines - +reward"): expire the companion's fresh quip
        and the recent-pet banner, tick, then flip the published snapshot to
        its non-speaking voice in case that tick queued another quip (the
        actor bots pick a new suggestion almost every tick)."""
        self.quieten_companion()
        self.quieten_pet()
        self.tick()
        self.quieten_companion()
        self.quieten_pet()
        comp = self.shared.get("companion")
        if isinstance(comp, dict):
            comp["speaking"] = False
        pet = self.shared.get("pet")
        if isinstance(pet, dict):
            pet["last_ts"] = 0.0
        # drop any FEED/PLAY toast + reaction banner left in the compositor
        self.ui._scene_reaction = None
        self.ui._toast = None

    # -- rendering ------------------------------------------------------

    def _push_dragon(self, frame_no):
        dragon = self.dragon
        if dragon is None:
            return
        animator = getattr(dragon, "_animator", None)
        state = getattr(dragon, "_state", None)
        if animator is None or state is None:
            return
        image = animator.render(state, int(frame_no), None)
        with dragon._frame_lock:
            dragon._latest_frame = image

    def set_reaction(self, kind, age=0.45, seconds=None):
        """Pin the dragon's current reaction + its exact age (seconds)."""
        dragon = self.dragon
        animator = getattr(dragon, "_animator", None) if dragon is not None else None
        if animator is None:
            return
        if kind is None:
            with animator._reaction_lock:
                animator._reaction = None
                animator._reaction_until = 0.0
            return
        if seconds is None:
            try:
                from plugins import dragon_art
                seconds = float(dragon_art.reaction_seconds(kind))
            except Exception:
                seconds = 1.6
        t = time.monotonic()
        with animator._reaction_lock:
            animator._reaction = kind
            animator._reaction_started = t - float(age)
            animator._reaction_until = t + max(0.1, float(seconds) - float(age))
            animator._reaction_seconds = float(seconds)

    def render(self, page="scene", frame_no=None, clock_offset=0.0, now=None):
        """Composite one frame of *page* at a frozen instant and return it."""
        if page is not None:
            self.ui.set_page(page)
        if frame_no is None:
            frame_no = self._seq
        tm = (time.monotonic() if now is None else now) + float(clock_offset)
        with frozen_clock(tm, time.time()):
            self._push_dragon(frame_no)
            self.ui.render(now=tm, force=True)
        return self.display.frames[-1].copy()

    def close(self):
        if self._closed:
            return
        self._closed = True
        for name, plugin in self.plugins.items():
            try:
                self.main.safe_call("on_stop", name, plugin)
            except Exception:
                pass
        try:
            self.ui.close()
        except Exception:
            pass
        if not self.system_fonts:
            unpin_fonts()
        if self._old_xdg is None:
            os.environ.pop("XDG_DATA_HOME", None)
        else:
            os.environ["XDG_DATA_HOME"] = self._old_xdg
        shutil.rmtree(self.tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# Contact sheets
# ---------------------------------------------------------------------------


def contact_sheet(images, cols, gap=8, pad=8, bg=DARK):
    """Compose real LokiUI frames into one grid.

    No captions, titles or credits are added: every word in the sheet is
    pixel-for-pixel the frame LokiUI drew (the chip, the page strip, the HUD).
    """
    from PIL import Image

    images = list(images)
    if not images:
        raise ValueError("contact_sheet needs at least one frame")
    cols = max(1, min(int(cols), len(images)))
    rows = (len(images) + cols - 1) // cols
    tile_w = max(img.width for img in images)
    tile_h = max(img.height for img in images)
    width = pad * 2 + cols * tile_w + (cols - 1) * gap
    height = pad * 2 + rows * tile_h + (rows - 1) * gap
    sheet = Image.new("RGB", (width, height), bg)
    for index, img in enumerate(images):
        row, col = divmod(index, cols)
        x = pad + col * (tile_w + gap)
        y = pad + row * (tile_h + gap)
        sheet.paste(img.convert("RGB"), (x, y))
    return sheet


# ---------------------------------------------------------------------------
# The gallery scenario
# ---------------------------------------------------------------------------


def build_frames(studio):
    """Run the deterministic demo once; return {relative name: PIL image}."""
    s = studio
    shots = {}

    # -- adult Loki, well fed and happy (XP 88 after the two pet actions) --
    s.set_dragon(xp=85, mood=80, hunger=20, energy=78, interactions=57)
    s.set_bettercap(12, 18)
    s.setup_krawl()
    s.write_potfile([])
    s.set_engines(hashcat_up=False)
    s.refresh_captures()
    s.tick()                               # tick A: baseline (reward 0.0)

    # -- event tick: hashcat comes up (9 -> 10 running), 2 APs + 3 clients
    #    appear, the first network cracks, Loki is fed and played with.
    s.set_engines(hashcat_up=True)
    s.set_bettercap(14, 21)
    s.write_potfile([HERO_CRACK])
    s.refresh_captures()
    s.pet_action("feed")
    s.pet_action("play")
    s.tick()                               # tick B: the big reward tick

    # BRAIN page: the reward breakdown right after that tick.
    shots["pages/brain"] = s.render("brain", frame_no=30)

    # -- the rest of the potfile arrives (6 cracks), Loki roars, the
    #    companion catches up on useful -> one more tick.
    s.write_potfile(SCENARIO_CRACKS)
    s.refresh_captures()
    s.tick()                               # tick C
    s.tick()                               # tick D (settled: companion pay)

    # -- SCENE page: clean adult dragon + live control line in the bubble.
    #    (the supervisor statuses are re-pinned: the companion brain's
    #    control action during the tick above nudged hashcat/marauder)
    s.set_engines(hashcat_up=True)
    s.tick()                               # companion voices the re-pin
    s.settle_scene()
    s.set_reaction(None)
    with s.hidden_crack_card():
        shots["pages/scene"] = s.render("scene", frame_no=40)

    # -- TOOLS page (the cracked PASSWORD tile is on it).
    shots["pages/tools"] = s.render("tools", frame_no=41)

    # -- KRAWL page: attacker map + entries.
    shots["pages/krawl"] = s.render("krawl", frame_no=42)

    # -- COMPANIONS: switch to each theme, crack one more network so the
    #    companion speaks its crack quip (roaring dragon).
    for theme, name, _role, _slug in THEMES:
        ssid, passwd = COMPANION_CRACKS[theme]
        s.switch_theme(theme)
        s.tick()
        lines = list(SCENARIO_CRACKS) + [(ssid, passwd)]
        s.write_potfile(lines)
        s.refresh_captures()
        s.tick()
        s.set_reaction("roar", age=0.42)
        with s.hidden_crack_card():
            shots["companions/" + COMPANION_SLUGS[name]] = s.render("scene", frame_no=52)

    # -- THEMES: same scene per theme, quiet companion -> live bubble.
    for index, (theme, _name, _role, slug) in enumerate(THEMES):
        s.switch_theme(theme)
        s.settle_scene()
        s.set_reaction(None)
        with s.hidden_crack_card():
            shots["themes/" + slug] = s.render("scene", frame_no=60 + index * 7)

    # -- EXTRAS: the cracked-AP card as it interrupts the scene page.
    s.switch_theme("rick_and_morty")
    s.tick()
    s.pick_display_crack(HERO_CRACK[0])
    s.tick()
    s.set_reaction(None)
    shots["extras/cracked-access-point"] = s.render("scene", frame_no=70)

    # -- EXTRAS: FEED and PLAY reactions (scene tap -> toast + eat/play FX).
    for kind in ("feed", "play"):
        s.ui.set_page("scene")
        s.set_reaction(None)
        tm = time.monotonic()
        with s.hidden_crack_card(), frozen_clock(tm, time.time()):
            s.ui.press_scene_button(kind)
            reaction = "eat" if kind == "feed" else "play"
            s.set_reaction(reaction, age=0.45)
            s._push_dragon(74)
            s.ui.render(now=tm + 0.12, force=True)
        shots["extras/%s-reaction" % kind] = s.display.frames[-1].copy()
        s.tick()                            # drain pet_actions state for the next

    # -- EXTRAS: dragon life stages on the LAIR theme (egg -> adult).  Each
    #    tile is a full LokiUI frame (its own HUD shows the stage, level, XP).
    s.switch_theme("lair")
    stage_frames = []
    for xp in (0, 12, 40, 88):
        s.set_dragon(xp=xp)
        s.settle_scene()
        s.set_reaction(None)
        with s.hidden_crack_card():
            stage_frames.append(s.render("scene", frame_no=80 + xp))
    shots["extras/dragon-stages"] = contact_sheet(stage_frames, 2)

    # -- overview contact sheets: plain grids of the frames above, nothing
    #    added (no captions, no titles).
    shots["overview"] = contact_sheet(
        [shots["pages/scene"], shots["pages/brain"], shots["pages/tools"], shots["pages/krawl"]], 2)
    shots["themes/overview"] = contact_sheet(
        [shots["themes/" + slug] for _theme, _name, _role, slug in THEMES], 2)
    shots["companions/overview"] = contact_sheet(
        [shots["companions/" + COMPANION_SLUGS[name]] for _theme, name, _role, _slug in THEMES], 2)
    return shots


# ---------------------------------------------------------------------------
# IO: write / compare / list
# ---------------------------------------------------------------------------


def output_files():
    """Relative output path -> gallery frame name for every written PNG."""
    files = {
        "overview.png": "overview",
        "pages/scene.png": "pages/scene",
        "pages/brain.png": "pages/brain",
        "pages/tools.png": "pages/tools",
        "pages/krawl.png": "pages/krawl",
        "themes/overview.png": "themes/overview",
        "companions/overview.png": "companions/overview",
        "extras/cracked-access-point.png": "extras/cracked-access-point",
        "extras/feed-reaction.png": "extras/feed-reaction",
        "extras/play-reaction.png": "extras/play-reaction",
        "extras/dragon-stages.png": "extras/dragon-stages",
    }
    for theme, _name, _role, slug in THEMES:
        files["themes/%s.png" % slug] = "themes/" + slug
    for _theme, name, _role, _slug in THEMES:
        files["companions/%s.png" % COMPANION_SLUGS[name]] = "companions/" + COMPANION_SLUGS[name]
    return files


def write_png(image, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(str(path), format="PNG", optimize=False)


def _diff_pixels(first, second):
    """Number of pixels that differ between two same-sized RGB images."""
    if first.size != second.size:
        return -1
    a = first.convert("RGB").tobytes()
    b = second.convert("RGB").tobytes()
    if a == b:
        return 0
    count = 0
    for i in range(0, len(a), 3):
        if a[i:i + 3] != b[i:i + 3]:
            count += 1
    return count


def check_gallery(frames, out_dir, only=None):
    """Compare rendered frames with the PNGs on disk -> list of problems."""
    from PIL import Image

    problems = []
    for rel, frame in sorted(frames.items()):
        if only and not rel.startswith(only):
            continue
        path = Path(out_dir) / (rel + ".png")
        if not path.is_file():
            problems.append("missing %s" % path)
            continue
        try:
            with Image.open(path) as committed:
                committed.load()
                image = committed.copy()
        except Exception as exc:
            problems.append("unreadable %s: %s" % (path, exc))
            continue
        diff = _diff_pixels(frame, image)
        if diff == 0:
            continue
        if diff < 0:
            problems.append("%s: size %s, rendered %s" % (path, image.size, frame.size))
        else:
            total = frame.width * frame.height
            problems.append("%s: %d pixel(s) differ (%.3f%%)" % (path, diff, 100.0 * diff / total))
    return problems


def _select(frames, only):
    if not only:
        return frames
    wanted = [rel for rel in frames if rel == only or rel.startswith(only) or rel.startswith(only.rstrip("/") + "/")]
    if not wanted:
        raise SystemExit("no screenshot matches --only %r (try --list)" % only)
    return {rel: frames[rel] for rel in wanted}


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Render Loki's 480x320 screenshots from the real UI code.",
        epilog="Exit codes: 0 ok / no drift, 1 drift or missing files (--check), 2 usage error.",
    )
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="output directory (default: docs/screenshots)")
    parser.add_argument("--check", action="store_true", help="render in memory and compare against --out (exit 1 on drift)")
    parser.add_argument("--list", action="store_true", help="list the frame names and exit")
    parser.add_argument("--only", default="", help="only frames whose name starts with this prefix")
    parser.add_argument("--system-fonts", action="store_true", help="use installed system fonts instead of Pillow's bundled one")
    args = parser.parse_args(argv)

    files = output_files()
    if args.list:
        for rel in sorted(files):
            print(rel)
        return 0

    _quiet_logging()
    studio = Studio(system_fonts=args.system_fonts)
    try:
        shots = build_frames(studio)
    finally:
        studio.close()

    selected = _select(shots, args.only)
    if args.check:
        problems = check_gallery(selected, args.out, only=None)
        if problems:
            for line in problems:
                print("DRIFT:", line)
            print("%d of %d frame(s) differ from %s - run: python scripts/capture_screenshots.py" % (
                len(problems), len(selected), args.out))
            return 1
        print("OK: %d frame(s) match %s" % (len(selected), args.out))
        return 0

    written = 0
    for rel, frame in sorted(selected.items()):
        write_png(frame, Path(args.out) / (rel + ".png"))
        written += 1
    print("wrote %d screenshot(s) to %s" % (written, args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
