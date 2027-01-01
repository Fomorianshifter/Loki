"""Tests for the scene companion overlay (loki_ui.py).

Covers the live companion nameplate, status bubble, actor-bot dots,
FEED/PLAY reactions and the loki_controls pills + hit-testing on the scene
page, including the "missing/malformed keys render exactly as today" rule.
"""

import copy
import json
import time
import types
import unittest

from loki_ui import (
    ACTOR_DOT_COLORS,
    COMPANION_BUBBLE_FILL,
    COMPANION_PANEL_EDGE,
    COMPANION_PANEL_FILL,
    COMPANION_TEXT,
    CONTROL_PILL_ACTIVE_FILL,
    CONTROL_PILL_EDGE,
    CONTROL_PILL_FILL,
    CONTROL_PILL_OFF_EDGE,
    MAX_ACTOR_DOTS,
    MAX_CONTROL_PILLS,
    _avoid_rect,
    _avoid_rects,
    _rects_overlap,
    _scene_actors,
    _scene_brain_text,
    scene_companion,
    scene_controls,
    scene_dragon_anim,
    scene_dragon_rect,
    scene_live_text,
)

try:
    from tests.test_scene_switch import (
        DRAGON_COLOR,
        SHARED,
        _dragon_renderer,
        _make_ui,
        _theme_background,
    )
except Exception:  # pragma: no cover - discover -s tests puts tests/ on sys.path
    from test_scene_switch import (
        DRAGON_COLOR,
        SHARED,
        _dragon_renderer,
        _make_ui,
        _theme_background,
    )


def _shared(**overrides):
    data = copy.deepcopy(SHARED)
    data.update(copy.deepcopy(overrides))
    return data


def _companion(**overrides):
    block = {
        "id": "alien",
        "name": "Alien",
        "theme": "cyber",
        "level": 3,
        "mood": "happy",
        "useful": 4,
        "acts": 2,
        "line": "Ready to help",
        "brain": {"actor": "a1", "updates": 12, "value": 0.42, "best": 3},
    }
    block.update(overrides)
    return block


def _actors(count=4):
    weights = [0.2, 0.55, 0.15, 0.10, 0.05]
    names = ["Scout", "Breaker", "Fixer", "Krawler", "Fifth"]
    return [
        {
            "id": f"a{i}",
            "name": names[i],
            "weight": weights[i],
            "tries": i + 1,
            "last_action": ["scan", "msf", "fix", "krawl", "idle"][i],
            "suggestion": "x",
        }
        for i in range(count)
    ]


def _controls(**overrides):
    block = {
        "actions": [
            {"id": "scan", "label": "Scan", "short": "SCAN", "enabled": True, "active": True},
            {"id": "msf", "label": "MSF", "short": "MSF", "enabled": True, "active": False},
            {"id": "fix", "label": "Fix", "short": "FIX", "enabled": False, "active": False},
            {"id": "crack", "label": "Crack", "short": "CRK", "enabled": True, "active": False},
            {"id": "extra", "label": "Extra", "short": "EX", "enabled": True, "active": False},
        ],
        "live": {
            "doing": "scanning",
            "engines_running": 5,
            "engines_total": 14,
            "reward": 3.85,
            "cracks": 0,
            "ip": "10.0.0.42",
            "temp": 47.2,
            "last_event": "scan started",
        },
    }
    block.update(overrides)
    return block


def _scene_ui(shared, width=480, height=320, **display_cfg):
    cfg = {
        "scene": "theme",
        "pages": ["scene", "brain", "tools", "krawl"],
        "status_bar": False,
    }
    cfg.update(display_cfg)
    display, ui = _make_ui(width=width, height=height, **cfg)
    ui.set_background(_theme_background())
    ui.register_renderer("loki_animation", _dragon_renderer(), priority=10)
    ui.set_shared_state(shared)
    ui.render(now=50.0, force=True)
    return display, ui


def _center(rect):
    return ((rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2)


class SceneCompanionPureTests(unittest.TestCase):
    def test_scene_companion_returns_none_for_missing_or_malformed_blocks(self):
        for shared in (
            {},
            {"companion": None},
            {"companion": {}},
            {"companion": 42},
            {"companion": "   "},
            {"companion": {"brain": []}},
            {"companion_brain": "junk"},
            {"companion_brain": {"actors": "nope"}},
            {"companion_brain": {"actors": [None, "x", 3]}},
            {"companion": {"name": 123, "brain": {"updates": "abc", "value": float("nan")}}},
        ):
            self.assertIsNone(scene_companion(shared), shared)

    def test_scene_companion_reads_fields_and_falls_back_to_theme_name(self):
        shared = _shared(
            companion={"id": "alien", "name": "Alien", "level": "3", "useful": 4,
                       "acts": [1, 2], "line": "  hi   there "},
            companion_brain={"updates": 12, "value": 0.5, "actors": _actors(2)},
        )
        comp = scene_companion(shared)
        self.assertEqual(comp["name"], "Alien")
        self.assertEqual(comp["level"], 3)
        self.assertEqual(comp["useful"], 4)
        self.assertEqual(comp["acts"], 2)
        self.assertEqual(comp["line"], "hi there")
        self.assertEqual(comp["brain"]["updates"], 12)
        self.assertEqual(comp["brain"]["actor"], "a1")  # top-weight fallback
        self.assertEqual(len(comp["actors"]), 2)
        self.assertEqual(comp["theme"], "rick_and_morty")

        # No name in companion -> theme label from shared_state["themes"].
        comp2 = scene_companion(_shared(companion={"theme": "cyber"}))
        self.assertEqual(comp2["name"], "Rick And Morty")

        # companion_brain alone still yields a companion (fallback name).
        comp3 = scene_companion(_shared(companion_brain={"updates": 3, "actors": _actors(1)}))
        self.assertEqual(comp3["name"], "Rick And Morty")
        self.assertEqual(comp3["brain"]["updates"], 3)

    def test_scene_brain_text_and_actor_summary(self):
        self.assertEqual(_scene_brain_text({"updates": 12}), "A3C upd 12")
        self.assertEqual(_scene_brain_text({"updates": 0, "actor": "a1"}), "A3C upd 0")
        self.assertEqual(_scene_brain_text({"actor": "a1"}), "A3C a1")
        self.assertEqual(_scene_brain_text({}), "A3C")
        self.assertEqual(_scene_brain_text(None), "")

        actors, total = _scene_actors({"actors": _actors(5)})
        self.assertEqual(total, 5)
        self.assertEqual(len(actors), MAX_ACTOR_DOTS)
        self.assertEqual([a["top"] for a in actors], [False, True, False, False])
        self.assertEqual(actors[1]["weight"], 0.55)
        self.assertEqual(actors[1]["tries"], 2)
        self.assertEqual(actors[1]["last_action"], "msf")

        # probs fallback, junk skipped, ties pick the first actor.
        actors2, total2 = _scene_actors(
            {"actors": [None, {"id": "b", "probs": [0.1, 0.9]}, {"id": "c", "probs": [0.1, 0.9]}]}
        )
        self.assertEqual(total2, 3)
        self.assertEqual([a["id"] for a in actors2], ["b", "c"])
        self.assertEqual([a["top"] for a in actors2], [True, False])

    def test_scene_controls_parses_actions_and_live(self):
        actions, live = scene_controls({"loki_controls": _controls()})
        self.assertEqual([a["id"] for a in actions][:4], ["scan", "msf", "fix", "crack"])
        self.assertEqual(actions[0]["active"], True)
        self.assertEqual(actions[2]["enabled"], False)
        self.assertEqual(live["doing"], "scanning")
        self.assertEqual(live["engines_running"], 5)
        self.assertEqual(live["reward"], 3.85)

        # Bad entries dropped, duplicate ids deduped, short/label fallbacks.
        actions2, live2 = scene_controls(
            {
                "loki_controls": {
                    "actions": [
                        None,
                        {"id": ""},
                        {"id": 7},
                        {"id": "go", "label": "Go Now"},
                        {"id": "go", "short": "DUP"},
                        {"id": "scan", "short": "scan"},
                    ],
                    "live": {"doing": 3, "engines_running": "lots", "engines_total": 14, "reward": "x"},
                }
            }
        )
        self.assertEqual([a["id"] for a in actions2], ["go", "scan"])
        self.assertEqual(actions2[0]["short"], "GO NOW")
        self.assertEqual(actions2[0]["label"], "Go Now")
        self.assertEqual(actions2[1]["short"], "SCAN")
        self.assertEqual(live2, {})  # unusable numeric/string values dropped
        self.assertEqual(scene_controls({"loki_controls": "junk"}), ([], {}))
        self.assertEqual(scene_controls({}), ([], {}))

    def test_scene_live_text_formats_example_line(self):
        self.assertEqual(
            scene_live_text({"doing": "scanning", "engines_running": 5, "engines_total": 14, "reward": 3.85}),
            "scanning · 5/14 engines · +3.85",
        )
        self.assertEqual(
            scene_live_text({"engines_running": 0, "engines_total": 14, "reward": -0.05}),
            "0/14 engines · -0.05",
        )
        self.assertEqual(scene_live_text({"doing": "idle", "cracks": 2}), "idle · 2 cracks")
        self.assertEqual(scene_live_text({"engines_total": 0}), "")
        self.assertEqual(scene_live_text(None), "")


class SceneOverlayRenderTests(unittest.TestCase):
    def test_missing_and_malformed_keys_render_exactly_as_today(self):
        base_display, base_ui = _scene_ui(_shared())
        baseline = base_display.frames[-1].tobytes()
        self.assertIsNone(base_ui.state["companion"])
        self.assertEqual(base_ui.state["controls"], [])
        self.assertEqual(base_ui.state["control_buttons"], {})

        variants = [
            {"companion": None},
            {"companion": {}},
            {"companion": "  "},
            {"companion": 7},
            {"companion": {"brain": []}, "companion_brain": {"actors": "nope"}},
            {"companion_brain": "junk"},
            {"loki_controls": "junk"},
            {"loki_controls": {"actions": "nope", "live": []}},
            {"loki_controls": {"actions": [None, {}, {"id": ""}], "live": {"doing": 5}}},
        ]
        for extra in variants:
            display, ui = _scene_ui(_shared(**extra))
            self.assertEqual(display.frames[-1].tobytes(), baseline, extra)
            self.assertIsNone(ui.state["companion"], extra)
            self.assertEqual(ui.state["controls"], [], extra)
            self.assertEqual(ui.state["control_buttons"], {}, extra)

    def test_companion_nameplate_brain_text_and_state_exposure(self):
        shared = _shared(companion=_companion(), companion_brain={"updates": 12, "actors": _actors(4)})
        base_display, _ = _scene_ui(_shared())
        display, ui = _scene_ui(shared)
        frame = display.frames[-1]
        self.assertNotEqual(frame.tobytes(), base_display.frames[-1].tobytes())

        state = ui.state
        comp = state["companion"]
        self.assertEqual(comp["name"], "Alien")
        self.assertEqual(comp["theme"], "cyber")
        self.assertEqual(comp["level"], 3)
        self.assertEqual(comp["useful"], 4)
        self.assertEqual(comp["brain"], {"actor": "a1", "updates": 12, "value": 0.42, "best": 3})
        self.assertEqual(comp["actor_count"], 4)

        # Nameplate sits bottom-right above the page strip, clear of FEED/PLAY.
        x0, y0, x1, y1 = comp["nameplate"]
        self.assertLessEqual(y1, 320 - 4 - 12 - 2)  # above the page strip
        self.assertGreaterEqual(y1, 320 - 4 - 12 - 6)
        self.assertGreaterEqual(x0, state["buttons"]["play"][2] + 6)
        self.assertLessEqual(x1, 480 - 4)
        self.assertGreater(x1 - x0, 100)
        self.assertIn(frame.getpixel((x0 + 2, (y0 + y1) // 2)), (COMPANION_PANEL_FILL, COMPANION_PANEL_EDGE))
        self.assertIn(COMPANION_PANEL_EDGE, {frame.getpixel((x, y0)) for x in range(x0, x1 + 1)})

        # "A3C upd 12" is real pixels: changing updates changes the nameplate.
        other = _shared(
            companion=_companion(brain={"actor": "a1", "value": 0.42, "best": 3}),
            companion_brain={"updates": 99, "actors": _actors(4)},
        )
        display2, ui2 = _scene_ui(other)
        self.assertEqual(ui2.state["companion"]["brain"]["updates"], 99)
        differs = any(
            frame.getpixel((x, y)) != display2.frames[-1].getpixel((x, y))
            for x in range(x0, x1 + 1)
            for y in range(y0, y1 + 1)
        )
        self.assertTrue(differs)

        # JSON-safe and scene-page only.
        json.dumps(state)
        ui.set_page("brain")
        ui.render(now=51.0, force=True)
        self.assertIsNone(ui.state["companion"])
        self.assertEqual(ui.state["control_buttons"], {})


    def test_w20_style_companion_snapshot_role_color_and_speaking(self):
        snapshot = {
            "id": "ember",
            "name": "Ember",
            "role": "Hoard Keeper",
            "tagline": "Keeps the loot warm",
            "theme": "lair",
            "theme_label": "Lair",
            "color": [255, 150, 60],
            "useful": 2,
            "acts": 1,
            "level": 4,
            "xp": 12,
            "xp_next": 30,
            "mood": "happy",
            "mood_score": 80,
            "line": "Guarding the hoard.",
            "voice": "status_running",
            "speaking": True,
            "line_ts": 0.0,
            "line_seconds": 6.0,
            "doing": "scanning",
            "updated": 123.0,
        }
        display, ui = _scene_ui(_shared(companion=snapshot))
        comp = ui.state["companion"]
        self.assertEqual(comp["role"], "Hoard Keeper")
        self.assertEqual(comp["tagline"], "Keeps the loot warm")
        self.assertEqual(comp["color"], [255, 150, 60])
        self.assertEqual(comp["voice"], "status_running")
        self.assertTrue(comp["speaking"])
        self.assertEqual(comp["doing"], "scanning")
        self.assertEqual((comp["xp"], comp["xp_next"], comp["mood_score"]), (12, 30, 80))
        self.assertEqual(comp["status"], "Guarding the hoard.")
        x0, y0, x1, y1 = comp["nameplate"]
        top_edge = {display.frames[-1].getpixel((x, y0)) for x in range(x0 + 10, x1 - 10)}
        self.assertIn((255, 150, 60), top_edge)  # theme accent outlines the nameplate
        # Malformed colour is ignored (falls back to the default outline).
        bad = dict(snapshot, color=["red", 1, 2])
        display2, ui2 = _scene_ui(_shared(companion=bad))
        self.assertIsNone(ui2.state["companion"]["color"])
        b0, by0, b1, _by1 = ui2.state["companion"]["nameplate"]
        self.assertIn(
            COMPANION_PANEL_EDGE,
            {display2.frames[-1].getpixel((x, by0)) for x in range(b0 + 10, b1 - 10)},
        )

    def test_actor_bot_dots_top_weight_highlighted(self):
        shared = _shared(companion=_companion(), companion_brain={"updates": 12, "actors": _actors(5)})
        display, ui = _scene_ui(shared)
        frame = display.frames[-1]
        comp = ui.state["companion"]
        self.assertEqual(len(comp["actors"]), MAX_ACTOR_DOTS)
        self.assertEqual(comp["actor_count"], 5)
        self.assertEqual(len(comp["dots"]), MAX_ACTOR_DOTS)
        nameplate = comp["nameplate"]
        for dot in comp["dots"]:
            self.assertLess(dot["y"], nameplate[1])  # near/above the nameplate
            self.assertGreater(dot["x"], 240)  # bottom-right cluster
            self.assertLessEqual(dot["x"] + 4, 480)

        top = [d for d in comp["dots"] if d["top"]]
        self.assertEqual(len(top), 1)
        self.assertEqual(top[0]["id"], "a1")
        self.assertEqual(top[0]["r"], 3)
        self.assertEqual(frame.getpixel((top[0]["x"], top[0]["y"])), ACTOR_DOT_COLORS[1])
        self.assertEqual(frame.getpixel((top[0]["x"] - 3, top[0]["y"])), COMPANION_TEXT)

        other = [d for d in comp["dots"] if not d["top"]]
        self.assertEqual(other[0]["r"], 2)
        dimmed = tuple(int(c * 0.72) for c in ACTOR_DOT_COLORS[0])
        self.assertEqual(frame.getpixel((other[0]["x"], other[0]["y"])), dimmed)

    def test_status_bubble_live_line_preferred_over_companion_line(self):
        shared = _shared(
            companion=_companion(line="Ready to help"),
            companion_brain={"updates": 12, "actors": _actors(4)},
            loki_controls=_controls(),
        )
        display, ui = _scene_ui(shared)
        comp = ui.state["companion"]
        self.assertEqual(comp["status"], "scanning · 5/14 engines · +3.85")
        self.assertEqual(comp["reaction"], "")
        bx0, by0, bx1, by1 = comp["bubble"]
        self.assertLessEqual(by1, comp["nameplate"][1] - 2)
        self.assertLessEqual(bx1, 480 - 4)
        self.assertEqual(
            display.frames[-1].getpixel((bx0 + 3, (by0 + by1) // 2)),
            COMPANION_BUBBLE_FILL,
            "bubble fill",
        )

        # Without live data the companion's own line is the status bubble.
        quiet = _shared(companion=_companion(line="Ready to help"))
        _d, quiet_ui = _scene_ui(quiet)
        self.assertEqual(quiet_ui.state["companion"]["status"], "Ready to help")
        self.assertIsNotNone(quiet_ui.state["companion"]["bubble"])

        # Doing beats the companion line even when engines/reward are absent.
        doing = _shared(
            companion=_companion(line="Ready to help"),
            loki_controls={"actions": [], "live": {"doing": "running msfconsole"}},
        )
        _d, doing_ui = _scene_ui(doing)
        self.assertEqual(doing_ui.state["companion"]["status"], "running msfconsole")

    def test_control_pills_layout_highlight_and_state(self):
        shared = _shared(
            companion=_companion(),
            companion_brain={"updates": 12, "actors": _actors(4)},
            loki_controls=_controls(),
        )
        display, ui = _scene_ui(shared)
        frame = display.frames[-1]
        state = ui.state
        self.assertEqual(len(state["control_buttons"]), MAX_CONTROL_PILLS)
        self.assertNotIn("extra", state["control_buttons"])
        controls = {c["id"]: c for c in state["controls"]}
        self.assertEqual(list(controls), ["scan", "msf", "fix", "crack", "extra"])
        self.assertTrue(controls["scan"]["drawn"])
        self.assertFalse(controls["extra"]["drawn"])
        self.assertTrue(controls["scan"]["active"])
        self.assertFalse(controls["fix"]["enabled"])

        play = state["buttons"]["play"]
        plate = state["companion"]["nameplate"]
        strip_top = 320 - 4 - 12
        for action_id, rect in state["control_buttons"].items():
            x0, y0, x1, y1 = rect
            self.assertEqual(y1, play[3])
            self.assertEqual(y0, play[3] - 18)
            self.assertGreaterEqual(x0, play[2] + 6)
            self.assertLessEqual(x1, plate[0] - 4)
            self.assertLess(y1, strip_top)  # clear of the page arrows
            self.assertTrue(controls[action_id]["drawn"])
        # No pill overlaps another or the nameplate.
        rects = sorted(state["control_buttons"].values())
        for left, right in zip(rects, rects[1:]):
            self.assertLess(left[2], right[0])

        # Active pill is filled with the accent, normal/disabled use their edges.
        scan = state["control_buttons"]["scan"]
        msf = state["control_buttons"]["msf"]
        fix = state["control_buttons"]["fix"]
        self.assertEqual(frame.getpixel((scan[0] + 4, (scan[1] + scan[3]) // 2)), CONTROL_PILL_ACTIVE_FILL)
        self.assertEqual(frame.getpixel((msf[0] + 4, (msf[1] + msf[3]) // 2)), CONTROL_PILL_FILL)
        self.assertEqual(frame.getpixel((msf[0], (msf[1] + msf[3]) // 2)), CONTROL_PILL_EDGE)
        self.assertEqual(frame.getpixel((fix[0], (fix[1] + fix[3]) // 2)), CONTROL_PILL_OFF_EDGE)

    def test_controls_without_companion_and_reserved_plate_slot(self):
        shared = _shared(loki_controls=_controls())
        base_display, _ = _scene_ui(_shared())
        display, ui = _scene_ui(shared)
        self.assertIsNone(ui.state["companion"])
        self.assertEqual(len(ui.state["control_buttons"]), MAX_CONTROL_PILLS)
        self.assertNotEqual(display.frames[-1].tobytes(), base_display.frames[-1].tobytes())
        state = ui.state
        for rect in state["control_buttons"].values():
            self.assertLess(rect[3], 320 - 4 - 12)
            self.assertLessEqual(rect[2], 480 - 6)

    def test_small_screen_skips_overlay_without_raising(self):
        shared = _shared(
            companion=_companion(),
            companion_brain={"updates": 12, "actors": _actors(4)},
            loki_controls=_controls(),
        )
        display, ui = _scene_ui(shared, width=64, height=48)
        self.assertIsNone(ui.state["companion"])
        self.assertEqual(ui.state["controls"], [])
        self.assertEqual(ui.state["control_buttons"], {})
        self.assertEqual(ui.state["buttons"], {})

        ui.set_shared_state(None)
        ui.render(now=52.0, force=True)
        self.assertIsNone(ui.state["companion"])

    def test_status_bar_shifts_overlay_above_the_bar(self):
        shared = _shared(
            companion=_companion(),
            companion_brain={"updates": 12, "actors": _actors(4)},
            loki_controls=_controls(),
        )
        _display, ui = _scene_ui(shared, status_bar=True)
        ui.set_status("CAP 5 run")
        ui.render(now=53.0, force=True)
        state = ui.state
        strip_top = 320 - 18 - 12
        self.assertLessEqual(state["buttons"]["play"][3], strip_top - 4)
        self.assertLessEqual(state["companion"]["nameplate"][3], strip_top - 2)
        for rect in state["control_buttons"].values():
            self.assertLessEqual(rect[3], strip_top - 4)
        self.assertLess(state["companion"]["bubble"][3], state["companion"]["nameplate"][1])


class SceneOverlayTapTests(unittest.TestCase):
    def _tap_shared(self, **extra):
        shared = _shared(
            companion=_companion(),
            companion_brain={"updates": 12, "actors": _actors(4)},
            loki_controls=_controls(),
            pet_actions=[],
        )
        shared.update(extra)
        return shared

    def test_tap_control_calls_control_action_hook_once_with_source(self):
        calls = []

        def control_action(action_id, source=None):
            calls.append((action_id, source))
            return {"ok": True, "message": f"{action_id} started"}

        shared = self._tap_shared(control_action=control_action)
        _display, ui = _scene_ui(shared)
        rect = ui.state["control_buttons"]["msf"]
        self.assertEqual(ui.tap_at(*_center(rect)), "msf started")
        self.assertEqual(calls, [("msf", "screen")])
        self.assertEqual(ui.state["page"], "scene")
        self.assertEqual(ui.state["control_action"], {"id": "msf", "ok": True, "message": "msf started"})
        self.assertEqual(shared.get("control_queue"), None)

        # One-argument hooks are accepted too; a raising hook never breaks taps.
        one_arg = []
        shared["control_action"] = lambda action_id: one_arg.append(action_id)
        _d, ui2 = _scene_ui(shared)
        ui2.tap_at(*_center(ui2.state["control_buttons"]["scan"]))
        self.assertEqual(one_arg, ["scan"])

        def boom(action_id):
            raise RuntimeError("nope")

        shared["control_action"] = boom
        _d, ui3 = _scene_ui(shared)
        message = ui3.tap_at(*_center(ui3.state["control_buttons"]["fix"]))
        self.assertEqual(message, "FIX: no control hook yet")
        self.assertEqual(ui3.state["page"], "scene")

    def test_tap_control_appends_to_control_queue_when_no_hook(self):
        shared = self._tap_shared()
        _display, ui = _scene_ui(shared)
        rect = ui.state["control_buttons"]["crack"]
        before = time.time()
        message = ui.tap_at(*_center(rect))
        self.assertTrue(message)
        queue = shared.get("control_queue")
        self.assertIsInstance(queue, list)
        self.assertEqual(len(queue), 1)
        entry = queue[0]
        self.assertEqual(entry["id"], "crack")
        self.assertEqual(entry["source"], "screen")
        self.assertIsInstance(entry["ts"], float)
        self.assertGreaterEqual(entry["ts"], before)
        self.assertEqual(ui.state["page"], "scene")
        self.assertEqual(ui.state["control_action"]["id"], "crack")

        # Second tap reuses the same queue list; feeds stay a separate queue.
        ui.tap_at(*_center(ui.state["control_buttons"]["scan"]))
        self.assertEqual([e["id"] for e in shared["control_queue"]], ["crack", "scan"])
        self.assertEqual(shared["pet_actions"], [])

    def test_tap_priority_feed_then_controls_then_arrows_then_advance(self):
        pet_calls = []
        control_calls = []

        def pet_action(kind):
            pet_calls.append(kind)
            return {"ok": True, "action": kind, "message": f"Loki {kind} +1 XP"}

        shared = self._tap_shared(
            pet_action=pet_action,
            control_action=lambda action_id: control_calls.append(action_id) or {"ok": True},
        )
        _display, ui = _scene_ui(shared)

        feed = ui.state["buttons"]["feed"]
        self.assertEqual(ui.tap_at(*_center(feed)), "Loki feed +1 XP")
        self.assertEqual(pet_calls, ["feed"])
        self.assertEqual(control_calls, [])

        msf = ui.state["control_buttons"]["msf"]
        ui.tap_at(*_center(msf))
        self.assertEqual(control_calls, ["msf"])
        self.assertEqual(ui.state["page"], "scene")

        # Right arrow zone still advances; left arrow goes back (no pill there).
        self.assertEqual(ui.tap_at(474, 310), "brain")
        self.assertEqual(ui.state["page"], "brain")
        ui.render(now=52.0, force=True)
        self.assertEqual(ui.state["control_buttons"], {})
        self.assertEqual(ui.state["controls"], [])
        self.assertEqual(ui.tap_at(6, 310), "scene")
        self.assertEqual(ui.state["page"], "scene")
        ui.render(now=53.0, force=True)
        self.assertIn("msf", ui.state["control_buttons"])

        # Middle of the screen (not a pill) advances as before.
        self.assertEqual(ui.tap_at(240, 150), "brain")

    def test_feed_play_reaction_bubble_prefers_fresh_companion_line_and_expires(self):
        shared = self._tap_shared()
        _display, ui = _scene_ui(shared)
        self.assertEqual(ui.state["companion"]["status"], "scanning · 5/14 engines · +3.85")

        def pet_action(kind):
            block = shared["companion"]
            block["line"] = "Nom nom, thanks!" if kind == "feed" else "Wheee!"
            return {"ok": True, "action": kind, "message": f"Loki {kind} +1 XP"}

        shared["pet_action"] = pet_action
        feed = ui.state["buttons"]["feed"]
        ui.tap_at(*_center(feed))
        now = time.monotonic()
        ui.render(now=now, force=True)
        comp = ui.state["companion"]
        self.assertEqual(comp["reaction"], "Nom nom, thanks!")
        self.assertEqual(comp["status"], "Nom nom, thanks!")
        self.assertEqual(comp["bubble"][3], comp["nameplate"][1] - 4)

        # After the reaction window the live status line is back.
        ui.render(now=now + 10.0, force=True)
        comp = ui.state["companion"]
        self.assertEqual(comp["reaction"], "")
        self.assertEqual(comp["status"], "scanning · 5/14 engines · +3.85")

        # Unchanged companion line -> the action's own message is the reaction.
        def plain_action(kind):
            return {"ok": True, "action": kind, "message": "Loki chased the laser! +2 XP"}

        shared["pet_action"] = plain_action
        shared["companion"]["line"] = "Ready to help"
        ui.render(now=time.monotonic(), force=True)
        play = ui.state["buttons"]["play"]
        ui.tap_at(*_center(play))
        ui.render(now=time.monotonic(), force=True)
        self.assertEqual(ui.state["companion"]["reaction"], "Loki chased the laser! +2 XP")

    def test_external_pet_action_shows_reaction_bubble_without_a_tap(self):
        shared = self._tap_shared()
        _display, ui = _scene_ui(shared)
        shared["pet"] = {"last_ts": time.time(), "last_message": "Loki munched a snack! +1 XP"}
        ui.render(now=50.0 + 0.001, force=True)
        comp = ui.state["companion"]
        self.assertEqual(comp["reaction"], "Loki munched a snack! +1 XP")
        self.assertEqual(comp["status"], "Loki munched a snack! +1 XP")

        # Old messages (persisted from a previous boot) never show.
        shared["pet"] = {"last_ts": time.time() - 60, "last_message": "old"}
        ui.render(now=50.0 + 0.002, force=True)
        self.assertEqual(ui.state["companion"]["reaction"], "")
        self.assertEqual(ui.state["companion"]["status"], "scanning · 5/14 engines · +3.85")

    def test_failed_feed_without_hook_keeps_status_line(self):
        shared = self._tap_shared()
        shared.pop("pet_actions", None)
        _display, ui = _scene_ui(shared)
        ui.tap_at(*_center(ui.state["buttons"]["feed"]))
        ui.render(now=time.monotonic(), force=True)
        comp = ui.state["companion"]
        self.assertEqual(comp["reaction"], "")
        self.assertEqual(comp["status"], "scanning · 5/14 engines · +3.85")

    def test_real_pet_actions_plugin_with_companion_handoff(self):
        from plugins.pet_actions import PetActionsPlugin

        root = {}
        plugin = PetActionsPlugin({"persist": False})
        plugin.on_start(types.SimpleNamespace(shared_state=root))
        delivered = []

        def companion_action(action, result):
            delivered.append((action, result.get("xp_gained")))
            root["companion"]["line"] = "Nom nom!" if action == "feed" else "Zoomies!"
            root["companion"]["useful"] += 1
            return {"ok": True}

        root["companion"] = _companion(name="Alien", useful=0)
        root["companion_action"] = companion_action
        root["companion_brain"] = {"updates": 12, "actors": _actors(4)}
        root["loki_controls"] = _controls()
        _display, ui = _scene_ui(root)
        self.assertEqual(ui.state["companion"]["name"], "Alien")

        message = ui.tap_at(*_center(ui.state["buttons"]["feed"]))
        self.assertIn("munched", message)
        self.assertEqual(root["pet"]["fed"], 1)
        self.assertEqual(root["pet"]["companion"], "Alien")
        self.assertEqual(delivered, [("feed", 1)])
        ui.render(now=time.monotonic(), force=True)
        comp = ui.state["companion"]
        self.assertEqual(comp["reaction"], "Nom nom!")
        self.assertEqual(comp["useful"], 1)

        ui.tap_at(*_center(ui.state["buttons"]["play"]))
        ui.render(now=time.monotonic(), force=True)
        self.assertEqual(root["pet"]["plays"], 1)
        self.assertEqual(ui.state["companion"]["reaction"], "Zoomies!")


class SceneDragonAvoidanceTests(unittest.TestCase):
    def _dragon_scene(self, shared, calls=None, scene="both"):
        display, ui = _make_ui(
            width=480,
            height=320,
            scene=scene,
            pages=["scene", "brain", "tools", "krawl"],
            status_bar=False,
        )
        ui.set_background(_theme_background())
        ui.register_renderer("loki_animation", _dragon_renderer(calls), priority=10)
        ui.set_shared_state(shared)
        ui.render(now=50.0, force=True)
        return display, ui

    def test_scene_dragon_rect_and_anim_read_bbox_and_anim_forms(self):
        self.assertEqual(scene_dragon_rect({"loki_animation": {"bbox": [10, 20, 100, 80]}}), (10, 20, 100, 80))
        self.assertEqual(
            scene_dragon_rect({"loki_animation": {"bbox": {"x": 10, "y": 20, "w": 90, "h": 60}}}),
            (10, 20, 100, 80),
        )
        self.assertEqual(scene_dragon_rect({"dragon": {"x": 5, "y": 6, "w": 20, "h": 30}}), (5, 6, 25, 36))
        self.assertEqual(
            scene_dragon_rect({"loki_animation": {"anim": {"name": "eat", "bbox": [1, 2, 30, 40]}}}),
            (1, 2, 30, 40),
        )
        self.assertEqual(
            scene_dragon_rect({"loki_animation": {"bounds": {"x0": 3, "y0": 4, "x1": 50, "y1": 60}}}),
            (3, 4, 50, 60),
        )
        self.assertIsNone(scene_dragon_rect({}))
        self.assertIsNone(scene_dragon_rect({"loki_animation": {"bbox": "nope"}}))
        self.assertIsNone(scene_dragon_rect({"loki_animation": {"bbox": [1, 2, 0, 4]}}))
        self.assertEqual(scene_dragon_anim({"loki_animation": {"anim": "eat"}}), "eat")
        self.assertEqual(scene_dragon_anim({"loki_animation": {"anim": {"name": "roar"}}}), "roar")
        self.assertEqual(scene_dragon_anim({"loki_animation": {"anim": 7}}), "")
        self.assertEqual(scene_dragon_anim({}), "")

        # _avoid_rect: default position, left shift, then above the box.
        box = (200, 40, 300, 280)
        self.assertEqual(_avoid_rect((10, 10, 60, 25), box), (10, 10, 60, 25))
        self.assertEqual(_avoid_rect((260, 100, 320, 115), box), (197 - 60, 100, 197, 115))
        self.assertEqual(_avoid_rect((260, 260, 380, 275), box), (77, 260, 197, 275))  # left
        self.assertEqual(_avoid_rect((100, 260, 300, 275), box), (100, 22, 300, 37))  # above
        self.assertIsNone(_avoid_rect((0, 0, 480, 320), box))

    def test_center_dragon_bbox_bubble_moves_above_and_nameplate_stays_put(self):
        shared = _shared(
            companion=_companion(),
            companion_brain={"updates": 12, "actors": _actors(4)},
            loki_controls=_controls(),
        )
        shared["loki_animation"] = dict(shared["loki_animation"], bbox=[120, 40, 360, 272], anim="eat")
        calls = []
        display, ui = self._dragon_scene(shared, calls)
        self.assertEqual(calls, ["dragon"])  # the dragon still renders once
        comp = ui.state["companion"]
        self.assertEqual(comp["dragon_bbox"], [120, 40, 360, 272])
        self.assertEqual(comp["dragon_anim"], "eat")
        self.assertIsNotNone(comp["bubble"])
        self.assertIsNotNone(comp["nameplate"])
        self.assertFalse(_rects_overlap(comp["bubble"], [120, 40, 360, 272]))
        self.assertFalse(_rects_overlap(comp["nameplate"], [120, 40, 360, 272]))
        for dot in comp["dots"]:
            self.assertFalse(
                _rects_overlap((dot["x"] - 4, dot["y"] - 4, dot["x"] + 4, dot["y"] + 4), [120, 40, 360, 272]),
                dot,
            )
        for rect in ui.state["control_buttons"].values():
            self.assertFalse(_rects_overlap(rect, [120, 40, 360, 272]))
        # Not vacuous: the bubble really is above the box top (40).
        self.assertLessEqual(comp["bubble"][3], 40 - 3)
        self.assertGreaterEqual(comp["bubble"][1], 2)

    def test_tall_dragon_box_lifts_nameplate_bubble_and_pills_clear(self):
        shared = _shared(
            companion=_companion(),
            companion_brain={"updates": 12, "actors": _actors(4)},
            loki_controls=_controls(),
        )
        box = [100, 40, 400, 296]
        shared["loki_animation"] = dict(shared["loki_animation"], bbox=box)
        calls = []
        display, ui = self._dragon_scene(shared, calls)
        self.assertEqual(calls, ["dragon"])
        comp = ui.state["companion"]
        self.assertIsNotNone(comp["nameplate"])
        self.assertFalse(_rects_overlap(comp["nameplate"], box))
        self.assertLessEqual(comp["nameplate"][3], box[1] - 3)
        if comp["bubble"] is not None:
            self.assertFalse(_rects_overlap(comp["bubble"], box))
        for rect in ui.state["control_buttons"].values():
            self.assertFalse(_rects_overlap(rect, box))
        # The pills are still tappable where they were drawn.
        queue = shared.setdefault("control_queue", [])
        rect = ui.state["control_buttons"]["msf"]
        ui.tap_at(*_center(rect))
        self.assertEqual([entry["id"] for entry in queue], ["msf"])
        self.assertEqual(ui.state["page"], "scene")

    def test_dragon_renders_once_and_feed_play_reach_interact_handler(self):
        interactions = []
        shared = _shared(
            companion=_companion(),
            companion_brain={"updates": 12, "actors": _actors(4)},
            loki_controls=_controls(),
        )
        shared.pop("pet_actions", None)
        shared["interact_handler"] = lambda kind: (
            interactions.append(kind) or {"message": f"dragon {kind}"}
        )
        calls = []
        display, ui = self._dragon_scene(shared, calls)
        self.assertEqual(calls, ["dragon"])
        self.assertEqual(display.frames[-1].getpixel((0, 0)), DRAGON_COLOR)
        self.assertEqual(ui.tap_at(*_center(ui.state["buttons"]["feed"])), "dragon feed")
        self.assertEqual(interactions, ["feed"])
        ui.render(now=50.5, force=True)
        self.assertEqual(ui.state["companion"]["reaction"], "dragon feed")
        self.assertEqual(calls, ["dragon", "dragon"])
        self.assertEqual(ui.tap_at(*_center(ui.state["buttons"]["play"])), "dragon play")
        self.assertEqual(interactions, ["feed", "play"])

        # Malformed dragon boxes/anim values are ignored, never clipped.
        weird = _shared(companion=_companion(), loki_controls=_controls())
        weird["loki_animation"] = dict(weird["loki_animation"], bbox="oops", anim={"weird": True})
        display2, ui2 = self._dragon_scene(weird, [])
        self.assertIsNone(ui2.state["companion"]["dragon_bbox"])
        self.assertEqual(ui2.state["companion"]["dragon_anim"], "")
        self.assertIsNotNone(ui2.state["companion"]["nameplate"])

    def test_avoid_rects_slides_left_of_the_dock_after_lifting_above_the_dragon(self):
        # The stock 480x320 boot: egg bbox [171,99,309,277] 1px under the
        # bottom-right nameplate, 6-chip dock rows 4..98 in the top-right.
        plate = (308, 270, 476, 288)
        dragon = (171, 99, 309, 277)
        dock = (342, 4, 480, 98)
        placed = _avoid_rects(plate, (dragon, dock))
        self.assertIsNotNone(placed)
        self.assertEqual(placed[3], 96)  # lifted just above the dragon top (99)
        self.assertFalse(_rects_overlap(placed, dragon))
        self.assertFalse(_rects_overlap(placed, dock))
        self.assertLessEqual(placed[2], dock[0] - 3)
        self.assertEqual(placed[2] - placed[0], plate[2] - plate[0])  # same width
        # Already clear: unchanged; unplaceable: None; falsy avoids skipped.
        self.assertEqual(_avoid_rects((10, 10, 60, 25), (dragon, dock, None)), (10, 10, 60, 25))
        self.assertIsNone(_avoid_rects((0, 0, 480, 320), (dragon, dock)))


class SceneDockAvoidanceTests(unittest.TestCase):
    """Stock-config boot geometry: 6 dock chips over a lifted nameplate."""

    CHIPS = [
        ("memtemp", "CPU 47C 12% · RAM 41%"),
        ("ip", "IP 10.0.0.42"),
        ("themes", "THEME cyber"),
        ("capture", "CAP 5 run"),
        ("a2c", "A2C scan 64%"),
        ("krawl", "KRAWL ok"),
    ]

    def _boot_ui(self):
        shared = _shared(
            companion=_companion(
                name="Volt", role="Grid Engineer", line="Cracked CafeNet: latte!",
                speaking=True, voice="crack", color=[96, 236, 255],
            ),
            companion_brain={"updates": 12, "actors": _actors(4)},
            loki_controls=_controls(),
        )
        shared["loki_animation"] = dict(
            shared["loki_animation"], bbox=[171, 99, 309, 277], anim="idle"
        )
        display, ui = _make_ui(
            width=480,
            height=320,
            scene="theme",
            pages=["scene", "brain", "tools", "krawl"],
            status_bar=True,
        )
        ui.set_background(_theme_background())
        ui.register_renderer("loki_animation", _dragon_renderer(), priority=10)
        ui.set_shared_state(shared)
        ui.set_status("reward +3.85 · 5/14 engines")
        for name, text in self.CHIPS:
            ui.set_chip(name, text)
        ui.render(now=50.0, force=True)
        return display, ui

    def test_lifted_nameplate_bubble_dots_and_pills_clear_the_chip_dock(self):
        display, ui = self._boot_ui()
        comp = ui.state["companion"]
        self.assertIsNotNone(comp)
        chip_pairs = [(name, {"text": text}) for name, text in self.CHIPS]
        dock = ui._dock_rect(chip_pairs)
        self.assertEqual(dock, (ui.width - ui._dock_width(chip_pairs), 4, 480, 98))
        self.assertGreater(dock[0], 300)
        self.assertIsNotNone(comp["nameplate"])
        self.assertIsNotNone(comp["bubble"])
        for rect in (comp["nameplate"], comp["bubble"]):
            self.assertFalse(_rects_overlap(rect, dock), ("dock", rect, dock))
            self.assertFalse(_rects_overlap(rect, comp["dragon_bbox"]), ("dragon", rect))
        self.assertLessEqual(comp["nameplate"][2], dock[0] - 3)
        self.assertLessEqual(comp["bubble"][2], dock[0] - 3)
        self.assertEqual(len(comp["dots"]), MAX_ACTOR_DOTS)
        for dot in comp["dots"]:
            box = (dot["x"] - 4, dot["y"] - 4, dot["x"] + 4, dot["y"] + 4)
            self.assertFalse(_rects_overlap(box, dock), dot)
            self.assertFalse(_rects_overlap(box, comp["dragon_bbox"]), dot)
        self.assertEqual(len(ui.state["control_buttons"]), MAX_CONTROL_PILLS)
        for rect in ui.state["control_buttons"].values():
            self.assertFalse(_rects_overlap(rect, dock), rect)
            self.assertFalse(_rects_overlap(rect, comp["dragon_bbox"]), rect)
            self.assertFalse(_rects_overlap(rect, comp["nameplate"]), rect)
        # The dock really paints last and stays intact: the first chip's box
        # fill is still the chip fill, not the nameplate/bubble fill.
        frame = display.frames[-1]
        self.assertEqual(frame.getpixel((dock[0] + 4, dock[1] + 7)), (10, 16, 28))
        # ...and the nameplate accent is drawn where the plate is.
        plate = comp["nameplate"]
        top_edge = {frame.getpixel((x, plate[1])) for x in range(plate[0] + 10, plate[2] - 10)}
        self.assertIn((96, 236, 255), top_edge)

    def test_real_plugins_drive_nameplate_bubble_controls_and_feed_reaction(self):
        # Real companions + companion_brain + loki_controls + pet_actions on
        # the scene (main-loop frame swap semantics), 480x320, status bar on.
        from plugins.companion_brain import CompanionBrainPlugin
        from plugins.companions import CompanionPlugin
        from plugins.loki_controls import LokiControlsPlugin
        from plugins.pet_actions import PetActionsPlugin

        root = {"themes": {"active": "cyber", "label": "Cyber"}}
        loki = types.SimpleNamespace(shared_state=root, ui=None)
        plugins = {}
        for name, plugin in (
            ("companion_brain", CompanionBrainPlugin({"persist": False, "act": False})),
            ("companions", CompanionPlugin({"persist": False})),
            ("loki_controls", LokiControlsPlugin({"api": False})),
            ("pet_actions", PetActionsPlugin({"persist": False})),
        ):
            plugins[name] = plugin
            plugin.on_start(loki)
            self.addCleanup(plugin.on_stop)

        def tick(now):
            frame = {
                "system": {},
                "plugins": [{"name": n, "status": "active"} for n in plugins],
                "themes": root["themes"],
            }
            for name, plugin in plugins.items():
                state = getattr(plugin, "state", None)
                if state is not None:
                    frame[name] = state
            for name, plugin in plugins.items():
                plugin.on_tick(frame)
            root.update(frame)
            for stale in [key for key in list(root) if key not in frame and key != "themes"]:
                del root[stale]

        display, ui = _make_ui(
            width=480, height=320, scene="theme",
            pages=["scene", "brain", "tools", "krawl"], status_bar=True,
        )
        ui.set_background(_theme_background())
        ui.register_renderer("loki_animation", _dragon_renderer(), priority=10)
        ui.set_shared_state(root)
        for i in range(3):
            tick(float(i + 1))
            ui.render(now=float(i + 1) + 0.1, force=True)

        comp = ui.state["companion"]
        self.assertIsNotNone(comp)
        self.assertEqual(comp["name"], "Volt")  # the cyber theme companion
        self.assertEqual(comp["role"], "Grid Engineer")
        self.assertGreaterEqual(comp["actor_count"], 1)
        self.assertEqual(len(comp["actors"]), min(comp["actor_count"], MAX_ACTOR_DOTS))
        self.assertIsNotNone(comp["nameplate"])
        self.assertIsNotNone(comp["bubble"])
        self.assertIn("scan", ui.state["control_buttons"])
        self.assertEqual([c["id"] for c in ui.state["controls"]][0], "scan")

        # FEED through the real pet_actions -> companion hand-off.
        ui.tap_at(*_center(ui.state["buttons"]["feed"]))
        self.assertEqual(root["pet"]["fed"], 1)
        ui.render(now=4.2, force=True)
        self.assertTrue(ui.state["companion"]["reaction"])
        tick(4.3)
        ui.render(now=4.3, force=True)
        comp = ui.state["companion"]
        self.assertTrue(comp["speaking"])
        self.assertEqual(comp["voice"], "feed")
        self.assertTrue(comp["line"])
        self.assertEqual(root["companion"]["voice"], "feed")

        # A control pill tap goes through loki_controls' real control_action.
        scan = ui.state["control_buttons"]["scan"]
        ui.tap_at(*_center(scan))
        self.assertEqual(ui.state["control_action"]["id"], "scan")
        self.assertTrue(ui.state["control_action"]["ok"])
        event = root["loki_controls"]["live"]["last_event"]
        self.assertEqual(event["action"], "scan")
        self.assertEqual(event["source"], "screen")

    def test_speaking_quip_outranks_live_line_until_it_stops_speaking(self):
        speaking = _shared(
            companion=_companion(line="Cracked CafeNet: latte!", speaking=True, voice="crack"),
            companion_brain={"updates": 12, "actors": _actors(4)},
            loki_controls=_controls(),
        )
        _d, ui = _scene_ui(speaking)
        self.assertEqual(ui.state["companion"]["status"], "Cracked CafeNet: latte!")
        self.assertEqual(ui.state["companion"]["reaction"], "")
        quiet = _shared(
            companion=_companion(line="Cracked CafeNet: latte!", speaking=False),
            companion_brain={"updates": 12, "actors": _actors(4)},
            loki_controls=_controls(),
        )
        _d2, ui2 = _scene_ui(quiet)
        self.assertEqual(ui2.state["companion"]["status"], "scanning · 5/14 engines · +3.85")


if __name__ == "__main__":
    unittest.main()
