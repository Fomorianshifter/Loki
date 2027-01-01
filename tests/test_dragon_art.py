"""Tests for the v2 dragon art, reactions, stages and plugin cue wiring.

The sprite art lives in plugins/dragon_art.py and is drawn through
dragon.animation.DragonAnimator; plugins/loki_animation.py turns shared-state
cues (pet anim, new cracks, stage-ups, explicit dragon_reaction) into
reactions and publishes an ``anim`` state dict with the drawn bbox.
"""

from __future__ import annotations

import tempfile
import time
import types
import unittest
from pathlib import Path

from PIL import ImageFont

from dragon.animation import DragonAnimator
from dragon.palette import palette_for
from dragon.state import DragonState
from plugins import dragon_art as art

ROOT = Path(__file__).resolve().parents[1]
W, H = 480, 320
FONT = ImageFont.load_default()
ALL_MOODS = (90, 60, 40, 10)


def _opaque_colors(image, box=(0, 84, W, 270)):
    data = image.tobytes()
    colors = set()
    for index in range(0, len(data), 4):
        if data[index + 3] == 255:
            pixel = index // 4
            if box[1] <= pixel // W < box[3] and box[0] <= pixel % W < box[2]:
                colors.add(tuple(data[index:index + 3]))
    return colors


def _alpha_clear(image, box):
    return image.getchannel("A").crop(box).getbbox() is None


class ReactionVocabularyTests(unittest.TestCase):
    def test_reaction_kinds_cover_eat_play_roar_blink(self):
        for kind in ("eat", "play", "roar", "blink", "tickle", "tantrum"):
            self.assertIn(kind, art.REACTION_KINDS)
            self.assertGreater(art.reaction_seconds(kind), 0.0)

    def test_aliases_normalise(self):
        self.assertEqual(art.normalize_reaction("feed"), "eat")
        self.assertEqual(art.normalize_reaction("  FEAST "), None)
        self.assertEqual(art.normalize_reaction("rawr"), "roar")
        self.assertEqual(art.normalize_reaction("pounce"), "play")
        self.assertEqual(art.normalize_reaction("wink"), "blink")
        self.assertEqual(art.normalize_reaction("eat"), "eat")
        self.assertIsNone(art.normalize_reaction("dance"))
        self.assertIsNone(art.normalize_reaction(None))
        self.assertIsNone(art.normalize_reaction(7))

    def test_stage_profiles_grow_in_features(self):
        hatch = art.stage_profile("hatchling")
        juv = art.stage_profile("juvenile")
        adult = art.stage_profile("adult")
        self.assertTrue(hatch["shell"])
        self.assertFalse(juv["shell"])
        self.assertFalse(adult["shell"])
        self.assertLess(hatch["horn"], juv["horn"])
        self.assertLess(juv["horn"], adult["horn"])
        self.assertLess(hatch["wing"], adult["wing"])
        self.assertLess(hatch["crest"], adult["crest"])
        self.assertEqual(hatch["crest"], 0)
        self.assertEqual(juv["crest"], 1)
        self.assertEqual(adult["crest"], 2)
        self.assertGreaterEqual(adult["plates"], juv["plates"])
        self.assertEqual(art.stage_profile("unknown"), adult)


class EggArtTests(unittest.TestCase):
    def _egg(self, xp, frame=0):
        state = DragonState(xp=xp, mood=65)
        animator = DragonAnimator(
            {"width": W, "height": H, "transparent": True, "plugin_overlay": False, "walk_enabled": False}
        )
        return state, animator, animator.render(state, frame)

    def test_egg_progress_tracks_hatch_threshold(self):
        self.assertEqual(art.egg_progress(DragonState(xp=0)), 0.0)
        self.assertAlmostEqual(art.egg_progress(DragonState(xp=2)), 0.4, places=3)
        self.assertEqual(art.egg_progress(DragonState(xp=50)), 1.0)

    def test_cracks_grow_with_xp(self):
        _, _, fresh = self._egg(0)
        _, _, cracked = self._egg(4)
        crack = palette_for("content")["egg_crack"]
        self.assertNotIn(crack, _opaque_colors(fresh, (0, 0, W, H)))
        self.assertIn(crack, _opaque_colors(cracked, (0, 0, W, H)))
        self.assertNotEqual(fresh.tobytes(), cracked.tobytes())

    def test_egg_wobbles_with_progress_and_anim_state_reports_it(self):
        state_low, anim_low, _ = self._egg(0, 3)
        state_high, anim_high, _ = self._egg(4, 3)
        anim_low.render(state_low, 3)
        anim_high.render(state_high, 3)
        self.assertEqual(anim_low.anim_state()["name"], "egg")
        self.assertEqual(anim_high.anim_state()["name"], "egg_hope")
        self.assertIsNotNone(anim_low.anim_state()["bbox"])
        self.assertEqual(anim_low.anim_state()["bbox"], anim_low._bbox)


class StageLookTests(unittest.TestCase):
    def _render(self, xp, mood=80, frame=6):
        state = DragonState(xp=xp, mood=mood)
        animator = DragonAnimator(
            {"width": W, "height": H, "transparent": True, "plugin_overlay": False, "walk_enabled": False}
        )
        image = animator.render(state, frame)
        return state, animator, image

    def test_stage_sprites_use_only_palette_colours_and_20_at_most(self):
        for mood in ALL_MOODS:
            for xp in (0, 10, 30, 100):
                with self.subTest(mood=mood, xp=xp):
                    state, _, image = self._render(xp, mood)
                    allowed = set(palette_for(state.mood_name).values())
                    colors = _opaque_colors(image)
                    self.assertTrue(colors <= allowed, colors - allowed)
                    self.assertLessEqual(len(colors), 20)
                    self.assertGreaterEqual(len(colors), 6)

    def test_bbox_grows_stage_by_stage(self):
        heights = {}
        widths = {}
        for xp, stage in ((10, "hatchling"), (30, "juvenile"), (100, "adult")):
            state, animator, image = self._render(xp)
            self.assertEqual(state.stage, stage)
            info = animator.anim_state()
            x0, y0, x1, y1 = info["bbox"]
            self.assertEqual(info["body_bbox"], info["bbox"])
            self.assertTrue(0 <= x0 < x1 <= W)
            self.assertTrue(0 <= y0 < y1 <= H)
            self.assertTrue(_alpha_clear(image, (0, 0, 1, H)))
            self.assertTrue(_alpha_clear(image, (W - 1, 0, W, H)))
            heights[stage] = y1 - y0
            widths[stage] = x1 - x0
        self.assertLess(heights["hatchling"], heights["juvenile"])
        self.assertLess(heights["juvenile"], heights["adult"])
        self.assertLess(widths["hatchling"], widths["adult"])

    def test_hatchling_has_eggshell_cap_colour_adult_lacks(self):
        _, _, hatch = self._render(10)
        _, _, adult = self._render(100)
        egg = palette_for("happy")["egg"]
        self.assertIn(egg, _opaque_colors(hatch, (0, 0, W, H)))
        self.assertNotIn(egg, _opaque_colors(adult, (0, 0, W, H)))


class ReactionRenderTests(unittest.TestCase):
    def _animator(self, **extra):
        cfg = {"width": W, "height": H, "transparent": True, "plugin_overlay": False, "walk_enabled": False}
        cfg.update(extra)
        return DragonAnimator(cfg)

    def test_start_reaction_accepts_new_kinds_and_aliases(self):
        animator = self._animator()
        self.assertEqual(animator.start_reaction("feed"), "eat")
        self.assertEqual(animator.current_reaction()[0], "eat")
        self.assertEqual(animator.start_reaction("rawr", 1.0), "roar")
        self.assertEqual(animator.current_reaction()[0], "roar")
        self.assertEqual(animator.start_reaction("play"), "play")
        self.assertEqual(animator.start_reaction("blink"), "blink")
        self.assertIsNone(animator.start_reaction("dance"))
        self.assertEqual(animator.current_reaction()[0], "blink")

    def test_each_reaction_changes_the_frame_and_stays_in_the_safe_area(self):
        state = DragonState(xp=100, mood=80)
        calm_animator = self._animator()
        calm = calm_animator.render(state, 6)
        self.assertEqual(calm_animator.anim_state()["name"], "idle")
        for kind in ("tickle", "tantrum", "eat", "play", "roar", "blink"):
            with self.subTest(kind=kind):
                animator = self._animator()
                self.assertEqual(animator.start_reaction(kind, 2.0), kind)
                image = animator.render(state, 6)
                self.assertNotEqual(image.tobytes(), calm.tobytes())
                self.assertEqual(animator.anim_state()["name"], kind)
                self.assertEqual(animator.anim_state()["reaction"], kind)
                self.assertTrue(_alpha_clear(image, (0, H - 16, W, H)))
                self.assertTrue(_alpha_clear(image, (240, 0, W, 84)))
                # Every sprite/FX shape is an exact palette colour; the only
                # off-palette pixels are Pillow's anti-aliased caption glyphs.
                allowed = set(palette_for(state.mood_name).values())
                data = image.tobytes()
                excess = 0
                excess_colors = set()
                for index in range(0, len(data), 4):
                    if data[index + 3] != 255:
                        continue
                    pixel = index // 4
                    if not (84 <= pixel // W < 270):
                        continue
                    color = tuple(data[index:index + 3])
                    if color not in allowed:
                        excess += 1
                        excess_colors.add(color)
                self.assertLessEqual(len(excess_colors), 24)
                self.assertLess(excess, 260)

    def test_reaction_fx_extends_bbox_but_body_stays_put(self):
        state = DragonState(xp=100, mood=80)
        animator = self._animator()
        animator.render(state, 6)
        calm = animator.anim_state()
        animator.start_reaction("roar", 2.0)
        animator.render(state, 6)
        roaring = animator.anim_state()
        # the roar lean shifts the body by a couple of pixels at most
        for before, after in zip(calm["body_bbox"], roaring["body_bbox"]):
            self.assertLessEqual(abs(after - before), 6)
        self.assertNotEqual(roaring["bbox"], roaring["body_bbox"])

    def test_reaction_expires_back_to_idle(self):
        state = DragonState(xp=100, mood=80)
        animator = self._animator()
        calm = animator.render(state, 6).tobytes()
        animator.start_reaction("eat", 0.25)
        self.assertNotEqual(animator.render(state, 6).tobytes(), calm)
        time.sleep(0.3)
        self.assertEqual(animator.current_reaction(), (None, 0.0))
        self.assertEqual(animator.render(state, 6).tobytes(), calm)
        self.assertEqual(animator.anim_state()["name"], "idle")

    def test_anim_names_for_walk_sleep_blink_and_scared(self):
        # walk
        walking = self._animator(walk_enabled=True, walk_seed=7)
        state = DragonState(xp=100, mood=80)
        for frame in range(0, 60):
            walking.render(state, frame)
            if walking.anim_state()["name"] == "walk":
                break
        self.assertEqual(walking.anim_state()["name"], "walk")
        self.assertTrue(walking.anim_state()["walking"])
        self.assertIn(walking.anim_state()["facing"], (-1, 1))
        # sleep
        sleepy = self._animator()
        sleepy.render(DragonState(xp=100, mood=40), 2)
        self.assertEqual(sleepy.anim_state()["name"], "sleep")
        # periodic blink
        blinking = self._animator(blink_enabled=True, rng=__import__("random").Random(7))
        start = blinking.blink_starts_through(400)[0]
        blinking.render(state, start)
        self.assertEqual(blinking.anim_state()["name"], "blink")
        # scared alert overrides everything
        scared = self._animator()
        scared.start_reaction("play", 2.0)
        scared.render(state, 2, alert="KRAWL ALERT")
        self.assertEqual(scared.anim_state()["name"], "scared")

    def test_stages_keep_smooth_idle_motion(self):
        budget = W * H * 0.08
        for xp in (10, 30, 100):
            with self.subTest(xp=xp):
                animator = DragonAnimator(
                    {"width": W, "height": H, "background": "night", "plugin_overlay": False, "walk_enabled": False}
                )
                state = DragonState(xp=xp, mood=80)
                previous = animator.render(state, 0).convert("L").tobytes()
                for frame in range(1, 25):
                    current = animator.render(state, frame).convert("L").tobytes()
                    changed = sum(1 for a, b in zip(previous, current) if a != b)
                    self.assertGreater(changed, 0, f"frame {frame} identical")
                    self.assertLess(changed, budget, f"frame {frame} jumped {changed} px")
                    previous = current


class _PlainUi:
    """Minimal UI stand-in so LokiAnimationPlugin starts without a display."""

    def __init__(self):
        self.renderers = {}

    def register_renderer(self, name, fn, priority=50):
        self.renderers[name] = fn

    def unregister_renderer(self, name):
        self.renderers.pop(name, None)


class PluginCueTests(unittest.TestCase):
    def _plugin(self, **dragon_extra):
        from plugins.loki_animation import LokiAnimationPlugin

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        state_path = Path(directory.name) / "dragon.json"
        plugin = LokiAnimationPlugin(
            {
                "plugin": {"enabled": True},
                "dragon": {
                    "enabled": True,
                    "persist": True,
                    "state_path": str(state_path),
                    "animation": {"width": 96, "height": 64, "fps": 30},
                    **dragon_extra,
                },
                "display": {"touch_enabled": False, "background": "digital_rain"},
            }
        )
        shared = {}
        plugin.on_start(types.SimpleNamespace(ui=_PlainUi(), display=None, shared_state=shared))
        self.addCleanup(plugin.on_stop)
        return plugin, shared

    def test_pet_anim_and_anim_until_start_eat_and_play_once(self):
        plugin, shared = self._plugin()
        animator = plugin._animator
        now = time.time()
        shared["pet"] = {"anim": "eat", "anim_until": now + 1.6, "last_action": "feed"}
        plugin.on_tick(shared)
        kind, _age = animator.current_reaction()
        self.assertEqual(kind, "eat")
        started = animator._reaction_started
        plugin.on_tick(shared)  # same cue again: must not restart
        self.assertEqual(animator._reaction_started, started)
        self.assertAlmostEqual(animator._reaction_seconds, 1.6, delta=0.4)

        shared["pet"] = {"anim": "play", "anim_until": time.time() + 1.2, "last_action": "play"}
        plugin.on_tick(shared)
        self.assertEqual(animator.current_reaction()[0], "play")
        self.assertAlmostEqual(animator._reaction_seconds, 1.2, delta=0.4)

    def test_pet_anim_without_until_fires_once_per_action(self):
        plugin, shared = self._plugin()
        animator = plugin._animator
        shared["pet"] = {"anim": "eat", "last_ts": 100.0, "actions": 1}
        plugin.on_tick(shared)
        self.assertEqual(animator.current_reaction()[0], "eat")
        started = animator._reaction_started
        plugin.on_tick(shared)
        self.assertEqual(animator._reaction_started, started)
        shared["pet"] = {"anim": "play", "last_ts": 101.0, "actions": 2}
        plugin.on_tick(shared)
        self.assertEqual(animator.current_reaction()[0], "play")

    def test_stale_or_empty_pet_does_not_trigger(self):
        plugin, shared = self._plugin()
        animator = plugin._animator
        shared["pet"] = {"anim": "", "anim_until": time.time() - 5.0, "last_action": "feed"}
        plugin.on_tick(shared)
        self.assertEqual(animator.current_reaction(), (None, 0.0))
        shared["pet"] = {"last_action": "play"}
        plugin.on_tick(shared)
        self.assertEqual(animator.current_reaction(), (None, 0.0))

    def test_new_crack_triggers_roar_once(self):
        plugin, shared = self._plugin()
        animator = plugin._animator
        shared["capture_engines"] = {"summary": {"crack_count": 0, "cracks": []}}
        plugin.on_tick(shared)
        self.assertEqual(animator.current_reaction(), (None, 0.0))
        shared["capture_engines"] = {"summary": {"crack_count": 1, "cracks": [{"ssid": "Cafe", "key": "Cafe|tea"}]}}
        plugin.on_tick(shared)
        self.assertEqual(animator.current_reaction()[0], "roar")
        started = animator._reaction_started
        plugin.on_tick(shared)
        self.assertEqual(animator._reaction_started, started)
        # list-only form (no crack_count)
        shared["capture_engines"] = {"cracks": [{"ssid": "Cafe"}, {"ssid": "Bar"}]}
        plugin.on_tick(shared)
        self.assertEqual(animator.current_reaction()[0], "roar")

    def test_stage_up_triggers_hatch_hop_then_roar(self):
        plugin, shared = self._plugin()
        animator = plugin._animator
        plugin.on_tick(shared)
        self.assertEqual(animator.current_reaction(), (None, 0.0))
        with plugin._lock:
            plugin._state.xp = 5  # hatchling
        plugin.on_tick(shared)
        self.assertEqual(animator.current_reaction()[0], "play")
        with plugin._lock:
            plugin._state.xp = 25  # juvenile
        plugin.on_tick(shared)
        self.assertEqual(animator.current_reaction()[0], "roar")

    def test_explicit_dragon_reaction_cue(self):
        plugin, shared = self._plugin()
        animator = plugin._animator
        shared["dragon_reaction"] = "rawr"
        plugin.on_tick(shared)
        self.assertEqual(animator.current_reaction()[0], "roar")
        started = animator._reaction_started
        plugin.on_tick(shared)
        self.assertEqual(animator._reaction_started, started)
        shared["dragon_reaction"] = {"kind": "eat", "seconds": 0.5, "ts": 1}
        plugin.on_tick(shared)
        self.assertEqual(animator.current_reaction()[0], "eat")
        self.assertAlmostEqual(animator._reaction_seconds, 0.5, delta=0.01)
        shared["dragon_reaction"] = "not-a-reaction"
        plugin.on_tick(shared)
        self.assertEqual(animator.current_reaction()[0], "eat")
        self.assertEqual(plugin.start_reaction("play"), "play")
        self.assertEqual(animator.current_reaction()[0], "play")
        self.assertIsNone(plugin.start_reaction("nope"))

    def test_state_publishes_anim_dict_and_bbox(self):
        plugin, shared = self._plugin()
        deadline = time.monotonic() + 3.0
        state = None
        while time.monotonic() < deadline:
            state = plugin.state
            if state and state.get("bbox"):
                break
            time.sleep(0.02)
        self.assertIsNotNone(state)
        self.assertIn("anim", state)
        anim = state["anim"]
        self.assertEqual(anim["sprite"], "v2")
        self.assertEqual(anim["name"], "egg")  # fresh state starts as an egg
        self.assertIn("eat", anim["reactions"])
        bbox = state["bbox"]
        self.assertEqual(len(bbox), 4)
        self.assertTrue(0 <= bbox[0] < bbox[2] <= 96)
        self.assertTrue(0 <= bbox[1] < bbox[3] <= 64)
        self.assertEqual(state["body_bbox"], anim["body_bbox"])
        self.assertEqual(state["current_reaction"], "")

        # During a reaction the published anim name follows it and the bbox
        # grows by the effects while the body box stays put.
        with plugin._lock:
            plugin._state.xp = 100  # adult
        plugin.start_reaction("roar", 2.0)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            state = plugin.state
            if state and state["anim"]["name"] == "roar" and state["bbox"] != state["body_bbox"]:
                break
            time.sleep(0.02)
        self.assertEqual(state["anim"]["name"], "roar")
        self.assertEqual(state["current_reaction"], "roar")
        self.assertNotEqual(state["bbox"], state["body_bbox"])

try:
    from loki_ui import _rects_overlap, scene_dragon_anim, scene_dragon_rect
    from tests.test_scene_switch import THEME_COLOR, _make_ui, _theme_background
except Exception:  # pragma: no cover - discover -s tests puts tests/ on sys.path
    from loki_ui import _rects_overlap, scene_dragon_anim, scene_dragon_rect
    from test_scene_switch import THEME_COLOR, _make_ui, _theme_background


class OverlayContractTests(unittest.TestCase):
    """The v2 dragon and the companion overlay share one real LokiUI.

    Regression guard for the full stack: plugins/loki_animation.py must
    publish state["bbox"] / state["anim"] (from DragonAnimator.anim_state)
    so loki_ui.scene_dragon_rect / scene_dragon_anim place the companion
    nameplate, status bubble, actor dots and control pills clear of the
    drawn sprite - at rest and during a reaction whose effects grow the box.
    """

    W, H = 480, 320

    def _boot(self):
        from plugins.loki_animation import LokiAnimationPlugin

        display, ui = _make_ui(
            width=self.W,
            height=self.H,
            scene="both",
            pages=["scene", "brain", "tools", "krawl"],
            status_bar=False,
        )
        ui.set_background(_theme_background())
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        plugin = LokiAnimationPlugin(
            {
                "plugin": {"enabled": True},
                "dragon": {
                    "enabled": True,
                    "persist": True,
                    "state_path": str(Path(directory.name) / "dragon.json"),
                    "animation": {
                        "width": self.W,
                        "height": self.H,
                        "fps": 30,
                        "walk_enabled": False,
                        "blink_enabled": False,
                    },
                },
                "display": {"touch_enabled": False, "background": "night"},
            }
        )
        shared = {
            "companion": {
                "id": "alien",
                "name": "Alien",
                "theme": "cyber",
                "level": 3,
                "mood": "happy",
                "useful": 4,
                "acts": 2,
                "line": "Ready to help",
                "brain": {"actor": "a1", "updates": 12, "value": 0.42, "best": 3},
            },
            "companion_brain": {
                "updates": 12,
                "actors": [
                    {
                        "id": "a%d" % index,
                        "name": name,
                        "weight": weight,
                        "tries": index + 1,
                        "last_action": "scan",
                        "suggestion": "x",
                    }
                    for index, (name, weight) in enumerate(
                        (("Scout", 0.2), ("Breaker", 0.55), ("Fixer", 0.15), ("Krawler", 0.10))
                    )
                ],
            },
            "loki_controls": {
                "actions": [
                    {"id": "scan", "label": "Scan", "short": "SCAN", "enabled": True, "active": True},
                    {"id": "msf", "label": "MSF", "short": "MSF", "enabled": True, "active": False},
                    {"id": "fix", "label": "Fix", "short": "FIX", "enabled": False, "active": False},
                    {"id": "crack", "label": "Crack", "short": "CRK", "enabled": True, "active": False},
                ],
                "live": {"doing": "scanning", "engines_running": 5, "engines_total": 14, "reward": 3.85},
            },
        }
        ui.set_shared_state(shared)
        plugin.on_start(types.SimpleNamespace(ui=ui, display=display, shared_state=shared))
        self.addCleanup(plugin.on_stop)
        self.display, self.ui, self.plugin, self.shared = display, ui, plugin, shared

    def _wait_state(self, predicate, timeout=4.0):
        deadline = time.monotonic() + timeout
        state = None
        while time.monotonic() < deadline:
            state = self.plugin.state
            if state and state.get("bbox") and predicate(state):
                return state
            time.sleep(0.02)
        self.fail("plugin state never matched (last anim=%r)" % (state and state.get("anim")))

    def _render(self, state):
        self.shared["loki_animation"] = state
        self.ui.render(now=50.0, force=True)
        return self.ui.state.get("companion") or {}

    def _assert_clear(self, comp, label):
        box = comp["dragon_bbox"]
        self.assertIsNotNone(box, label)
        self.assertEqual(box, list(self.shared["loki_animation"]["bbox"]))
        self.assertIsNotNone(comp.get("nameplate"), label)
        for key in ("nameplate", "bubble"):
            rect = comp.get(key)
            if rect is not None:
                self.assertFalse(
                    _rects_overlap(rect, box), "%s: %s %r overlaps dragon %r" % (label, key, rect, box)
                )
        for dot in comp.get("dots") or []:
            dot_rect = (dot["x"] - 4, dot["y"] - 4, dot["x"] + 4, dot["y"] + 4)
            self.assertFalse(_rects_overlap(dot_rect, box), "%s: dot %r overlaps %r" % (label, dot, box))
        for name, rect in (self.ui.state.get("control_buttons") or {}).items():
            self.assertFalse(_rects_overlap(rect, box), "%s: control %s %r overlaps %r" % (label, name, rect, box))

    def test_real_plugin_bbox_and_anim_reach_the_overlay(self):
        self._boot()
        state = self._wait_state(lambda s: s["anim"]["name"] in ("egg", "egg_hope", "idle", "walk", "blink"))
        comp = self._render(state)
        # The overlay helpers read the real published state...
        self.assertEqual(scene_dragon_rect(self.shared), tuple(state["bbox"]))
        self.assertEqual(scene_dragon_anim(self.shared), state["anim"]["name"])
        self.assertEqual(comp.get("dragon_bbox"), list(state["bbox"]))
        self.assertEqual(comp.get("dragon_anim"), state["anim"]["name"])
        self._assert_clear(comp, "idle")
        # ...and the v2 sprite really was composited onto the scene frame.
        frame = self.display.frames[-1].convert("RGB")
        x0, y0, x1, y1 = state["bbox"]
        palette = set(palette_for(state["mood"]).values())
        drawn = sum(
            1
            for y in range(y0, y1)
            for x in range(x0, x1)
            if frame.getpixel((x, y)) in palette and frame.getpixel((x, y)) != THEME_COLOR
        )
        self.assertGreater(drawn, 300)

    def test_reaction_roar_and_feed_cue_keep_the_overlay_clear(self):
        self._boot()
        self._wait_state(lambda s: s["anim"]["name"] in ("egg", "egg_hope", "idle", "walk", "blink"))
        with self.plugin._lock:
            self.plugin._state.xp = 100  # adult
        self.plugin.on_tick(self.shared)  # stage-up (egg -> adult) roars once
        self.assertEqual(self.plugin._animator.current_reaction()[0], "roar")
        self.assertEqual(self.plugin.start_reaction("roar", 2.0), "roar")
        state = self._wait_state(lambda s: s["anim"]["name"] == "roar" and s["bbox"] != s["body_bbox"])
        comp = self._render(state)
        self.assertEqual(scene_dragon_rect(self.shared), tuple(state["bbox"]))
        self.assertEqual(scene_dragon_anim(self.shared), "roar")
        self.assertEqual(comp.get("dragon_anim"), "roar")
        self._assert_clear(comp, "roar fx")

        # FEED cue written by pet_actions: pet["anim"]="eat" + anim_until.
        now = time.time()
        self.shared["pet"] = {"anim": "eat", "anim_until": now + 1.2, "last_ts": now, "actions": 1}
        self.plugin.on_tick(self.shared)
        state = self._wait_state(lambda s: s["anim"]["name"] == "eat")
        comp = self._render(state)
        self.assertEqual(comp.get("dragon_anim"), "eat")
        self._assert_clear(comp, "eat")


if __name__ == "__main__":
    unittest.main()
