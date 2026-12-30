"""Render-quality tests for the Loki dragon animation.

Covers draw cost (under ~40 ms per 480x320 frame), cached background
layers, the limited palette and ink outline, smooth walk / idle motion,
deterministic seeding, safe areas above the status bar and right dock, and
the committed frame strip at docs/dragon_motion_strip.png.

Run "python -m tests.test_dragon_render --bench" for the timing table.
Measured on the Pi 4 (Python 3.13, Pillow 13, /dev/fb0 320x480 RGB565):
render median 7.9-12.0 ms, RGB565 present median 10.3 ms, render+present
median 22.6 ms (p95 29.9 ms) per 480x320 frame.
"""

from __future__ import annotations

import random
import statistics
import sys
import tempfile
import time
import unittest
from pathlib import Path

from PIL import Image

from dragon.animation import BACKGROUND_NAMES, DragonAnimator, motion_strip
from dragon.palette import palette_for
from dragon.state import DragonState

ROOT = Path(__file__).resolve().parents[1]
STRIP_PATH = ROOT / "docs" / "dragon_motion_strip.png"
W, H = 480, 320
INK = (18, 22, 34)
STATUS_TOP = H - 16  # one-line status bar reserved by LokiUI
DOCK_ZONE = (240, 0, W, 84)  # top-right chip dock: five 14 px chips + 2 px gaps
STRIP_FRAMES = [24 + 2 * index for index in range(8)]
STRIP_CROP = (110, 55, 370, 305)


def _rgba_pixels(image):
    data = image.tobytes()
    return (tuple(data[i:i + 4]) for i in range(0, len(data), 4))


def _ink_count(image):
    return sum(1 for p in _rgba_pixels(image) if p[3] == 255 and p[:3] == INK)


def _opaque_colors(image, box):
    return {p[:3] for p in _rgba_pixels(image.crop(box)) if p[3] == 255}


class DrawCostTests(unittest.TestCase):
    def test_median_frame_time_is_under_forty_ms_at_480x320(self):
        state = DragonState(xp=100, mood=80)
        for name in BACKGROUND_NAMES + ("transparent",):
            with self.subTest(background=name):
                cfg = {"width": W, "height": H, "background": name if name != "transparent" else "digital_rain"}
                if name == "transparent":
                    cfg["transparent"] = True
                animator = DragonAnimator(cfg)
                animator.render(state, 0)  # warm the background cache
                samples = []
                for frame in range(1, 13):
                    started = time.perf_counter()
                    animator.render(state, frame)
                    samples.append(time.perf_counter() - started)
                median = statistics.median(samples)
                self.assertLess(median, 0.040, f"{name}: {median * 1000:.1f} ms/frame")

    def test_present_conversion_is_under_forty_ms_at_480x320(self):
        from display import LokiDisplay

        state = DragonState(xp=100, mood=80)
        animator = DragonAnimator({"width": W, "height": H, "background": "digital_rain"})
        frames = [animator.render(state, frame) for frame in range(14)]
        with tempfile.TemporaryDirectory() as directory:
            fb_path = Path(directory) / "fb0"
            fb_path.write_bytes(b"")
            display = LokiDisplay(width=W, height=H, pixel_format="RGB565", framebuffer_path=str(fb_path))
            try:
                self.assertEqual(display.pixel_format, "RGB565")
                display.draw_frame(frames[0])
                samples = []
                for frame in frames[1:13]:
                    started = time.perf_counter()
                    display.draw_frame(frame)
                    samples.append(time.perf_counter() - started)
            finally:
                display.close()
        median = statistics.median(samples)
        self.assertLess(median, 0.040, f"present: {median * 1000:.1f} ms/frame")

    def test_static_background_layers_are_cached_between_frames(self):
        state = DragonState(xp=100, mood=80)
        animator = DragonAnimator({"width": W, "height": H, "background": "digital_rain"})
        animator.render(state, 0)
        base = animator._bg_bases["digital_rain"]
        tiles = animator._rain_tiles
        self.assertGreater(len(tiles), 0)
        for frame in range(16, 24):
            animator.render(state, frame)
        self.assertIs(animator._bg_bases["digital_rain"], base)
        self.assertIs(animator._rain_tiles, tiles)

        board = DragonAnimator({"width": W, "height": H, "background": "circuit_board"})
        board.render(state, 0)
        traces = board._circuit_traces
        self.assertGreater(len(traces), 0)
        board.render(state, 5)
        self.assertIs(board._circuit_traces, traces)
        self.assertEqual(len(board._bg_bases), 1)


class PaletteAndOutlineTests(unittest.TestCase):
    def _frame(self, mood=80, xp=100, frame=0):
        state = DragonState(xp=xp, mood=mood)
        animator = DragonAnimator(
            {"width": W, "height": H, "transparent": True, "plugin_overlay": False, "walk_enabled": False}
        )
        return state, animator, animator.render(state, frame)

    def test_sprite_uses_a_limited_palette_per_mood(self):
        for mood in (90, 60, 40, 10):
            with self.subTest(mood=mood):
                state, _, image = self._frame(mood=mood)
                allowed = set(palette_for(state.mood_name).values())
                colors = _opaque_colors(image, (0, 84, W, 270))
                self.assertTrue(colors <= allowed, colors - allowed)
                self.assertLessEqual(len(colors), 20)
                self.assertGreaterEqual(len(colors), 8)

    def test_outline_wraps_the_silhouette(self):
        for xp in (0, 10, 30, 100):
            with self.subTest(xp=xp):
                _, _, image = self._frame(xp=xp)
                pixels = image.load()
                rim = {INK, palette_for("content")["glow"]} if xp == 0 else {INK}
                rows = ink_rows = 0
                for y in range(84, 270):
                    for x in range(W):
                        if pixels[x, y][3] == 255:
                            rows += 1
                            if pixels[x, y][:3] in rim:
                                ink_rows += 1
                            break
                self.assertGreaterEqual(rows, 80)
                self.assertGreaterEqual(ink_rows / rows, 0.85)
                self.assertGreaterEqual(_ink_count(image), 900)


class MotionCoherenceTests(unittest.TestCase):
    def test_walk_pose_steps_by_at_most_one_pixel_and_eases(self):
        animator = DragonAnimator({"width": W, "height": H, "walk_seed": 7})
        poses = [animator._walk_pose(frame, "adult") for frame in range(0, 1600)]
        dx = [pose["dx"] for pose in poses]
        self.assertLessEqual(max(abs(b - a) for a, b in zip(dx, dx[1:])), 1)
        dy = [pose["bob"] + pose["squash"] for pose in poses]
        self.assertLessEqual(max(abs(b - a) for a, b in zip(dy, dy[1:])), 2)
        self.assertGreaterEqual(max(dy) - min(dy), 2)
        self.assertGreaterEqual(len({round(p["swing"], 2) for p in poses if p["walking"]}), 8)
        changes = 0
        for before, after in zip(poses, poses[1:]):
            if before["walking"] != after["walking"]:
                changes += 1
                boundary = before if before["walking"] else after
                self.assertEqual(boundary["bob"], 0)
                self.assertEqual(boundary["squash"], 0)
                self.assertAlmostEqual(boundary["swing"], 0.0, places=6)
                self.assertAlmostEqual(boundary["lift"], 0.0, places=6)
        self.assertGreaterEqual(changes, 4)

    def test_walking_dx_moves_one_way_inside_a_segment(self):
        animator = DragonAnimator({"width": W, "height": H, "walk_seed": 7})
        poses = [animator._walk_pose(frame, "adult") for frame in range(0, 800)]
        for before, after in zip(poses, poses[1:]):
            if before["walking"] and after["walking"] and before["facing"] == after["facing"]:
                if before["facing"] > 0:
                    self.assertGreaterEqual(after["dx"], before["dx"])
                else:
                    self.assertLessEqual(after["dx"], before["dx"])

    def test_walk_is_deterministic_for_a_seed(self):
        def sample(seed):
            animator = DragonAnimator({"width": W, "height": H, "walk_seed": seed})
            return [animator._walk_pose(frame, "juvenile") for frame in range(0, 600)]

        self.assertEqual(sample(7), sample(7))
        self.assertNotEqual(sample(7), sample(8))

    def test_two_animators_render_identical_frames(self):
        cfg = {"width": W, "height": H, "background": "digital_rain", "walk_seed": 3}
        state = DragonState(xp=100, mood=80)
        first = DragonAnimator({**cfg, "rng": random.Random(11)})
        second = DragonAnimator({**cfg, "rng": random.Random(11)})
        for frame in range(0, 60, 3):
            self.assertEqual(first.render(state, frame).tobytes(), second.render(state, frame).tobytes())

    def test_consecutive_frames_change_without_popping(self):
        state = DragonState(xp=100, mood=80)
        animator = DragonAnimator(
            {"width": W, "height": H, "background": "night", "plugin_overlay": False, "walk_enabled": False}
        )
        previous = animator.render(state, 0).convert("L").tobytes()
        budget = W * H * 0.08
        for frame in range(1, 25):
            current = animator.render(state, frame).convert("L").tobytes()
            changed = sum(1 for a, b in zip(previous, current) if a != b)
            self.assertGreater(changed, 0, f"frame {frame} identical to previous")
            self.assertLess(changed, budget, f"frame {frame} jumped {changed} px")
            previous = current


class SafeAreaTests(unittest.TestCase):
    def test_transparent_frames_clear_status_bar_and_dock(self):
        animator = DragonAnimator(
            {"width": W, "height": H, "transparent": True, "plugin_overlay": False, "walk_seed": 7}
        )
        for xp in (0, 10, 30, 100):
            state = DragonState(xp=xp, mood=80)
            for frame in range(0, 320, 8):
                with self.subTest(xp=xp, frame=frame):
                    alpha = animator.render(state, frame).getchannel("A")
                    self.assertIsNone(alpha.crop(DOCK_ZONE).getbbox())
                    self.assertIsNone(alpha.crop((0, STATUS_TOP, W, H)).getbbox())

    def test_alert_and_reactions_stay_above_status_bar(self):
        animator = DragonAnimator(
            {"width": W, "height": H, "transparent": True, "plugin_overlay": False, "walk_enabled": False}
        )
        state = DragonState(xp=100, mood=80)
        frame = animator.render(state, 4, alert="KRAWL ALERT: 3 traps")
        alpha = frame.getchannel("A")
        self.assertIsNone(alpha.crop((0, STATUS_TOP, W, H)).getbbox())
        self.assertEqual(frame.getpixel((2, 285))[3], 255)
        animator.start_reaction("tantrum", 2.0)
        alpha = animator.render(state, 4).getchannel("A")
        self.assertIsNone(alpha.crop((0, STATUS_TOP, W, H)).getbbox())
        animator.start_reaction("tickle", 2.0)
        alpha = animator.render(state, 4).getchannel("A")
        self.assertIsNone(alpha.crop((0, STATUS_TOP, W, H)).getbbox())

    def test_map_mode_keeps_the_dragon_above_the_panel(self):
        animator = DragonAnimator({"width": W, "height": H, "background": "night"})
        animator.set_attacker_map(lambda: {"entries": []})
        self.assertIsNotNone(animator._map_panel)
        panel_top = H - animator._map_panel.height
        for frame in range(0, 60, 5):
            animator.render(DragonState(xp=100, mood=80), frame)
            self.assertLess(animator._pose[1], panel_top)

    def test_custom_frame_sizes_render(self):
        for width, height in ((320, 240), (480, 320), (128, 96)):
            with self.subTest(size=(width, height)):
                animator = DragonAnimator({"width": width, "height": height, "transparent": True, "plugin_overlay": False})
                frame = animator.render(DragonState(xp=30, mood=70), 2)
                self.assertEqual(frame.size, (width, height))
                self.assertEqual(frame.mode, "RGBA")
                solid = DragonAnimator({"width": width, "height": height}).render(DragonState(xp=30, mood=70), 2)
                self.assertEqual(solid.size, (width, height))
                self.assertEqual(solid.mode, "RGB")


class FrameStripAndCompositingTests(unittest.TestCase):
    def test_transparent_frame_composites_over_a_backdrop(self):
        state = DragonState(xp=100, mood=80)
        animator = DragonAnimator(
            {"width": W, "height": H, "transparent": True, "plugin_overlay": False, "walk_enabled": False}
        )
        frame = animator.render(state, 12)
        self.assertEqual(frame.mode, "RGBA")
        backdrop = (30, 160, 120)
        canvas = Image.new("RGB", (W, H), backdrop)
        canvas.paste(frame, (0, 0), frame)
        self.assertEqual(canvas.getpixel((2, 300)), backdrop)
        self.assertNotEqual(canvas.getpixel((240, 200)), backdrop)
        shadow = [p for p in _rgba_pixels(frame) if p[3] == 120]
        self.assertGreater(len(shadow), 100)
        blended = next(
            canvas.getpixel((index % W, index // W))
            for index, p in enumerate(_rgba_pixels(frame))
            if p[3] == 120
        )
        self.assertNotEqual(blended, backdrop)
        self.assertNotEqual(blended, shadow[0][:3])

    def test_motion_strip_is_saved_and_matches_a_fresh_render(self):
        state = DragonState(xp=100, mood=80)
        animator = DragonAnimator({"width": W, "height": H, "background": "night", "plugin_overlay": False})
        strip = motion_strip(animator, state, frames=STRIP_FRAMES, cols=4, crop=STRIP_CROP)
        self.assertTrue(STRIP_PATH.exists(), "docs/dragon_motion_strip.png is missing")
        with Image.open(STRIP_PATH) as committed_file:
            committed = committed_file.convert("RGB")
        self.assertEqual(committed.size, strip.size)
        tile_w, tile_h = strip.size[0] // 4, strip.size[1] // 2
        self.assertEqual((tile_w, tile_h), (260, 250))
        tiles = []
        for row in range(2):
            for col in range(4):
                box = (col * tile_w, row * tile_h, (col + 1) * tile_w, (row + 1) * tile_h)
                tiles.append(committed.crop(box).tobytes())
        for index, (before, after) in enumerate(zip(tiles, tiles[1:]), start=1):
            self.assertNotEqual(before, after, f"strip tile {index} repeats the previous frame")
        differing = sum(1 for a, b in zip(strip.tobytes(), committed.tobytes()) if a != b)
        self.assertLess(differing / len(strip.tobytes()), 0.02)


def _ms_stats(samples_ms):
    ordered = sorted(samples_ms)
    p95 = ordered[min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))]
    return statistics.median(ordered), p95, ordered[-1]


def _time_frames(render_once, frames):
    samples = []
    for frame in range(1, frames + 1):
        started = time.perf_counter()
        render_once(frame)
        samples.append((time.perf_counter() - started) * 1000.0)
    return _ms_stats(samples)


def run_benchmark(frames: int = 40) -> dict:
    """Time the 480x320 draw path and print a small table (python -m tests.test_dragon_render --bench)."""
    state = DragonState(xp=100, mood=80)
    modes = [(name, {"background": name}) for name in BACKGROUND_NAMES]
    modes.append(("transparent", {"background": "digital_rain", "transparent": True}))
    print(f"480x320 dragon frame, {frames} frames per mode, ms/frame: median / p95 / max")
    results = {}
    for label, cfg in modes:
        animator = DragonAnimator({"width": W, "height": H, **cfg})
        animator.render(state, 0)
        stats = _time_frames(lambda frame: animator.render(state, frame), frames)
        results[label] = stats
        print(f"  render {label:<16} {stats[0]:6.2f} / {stats[1]:6.2f} / {stats[2]:6.2f}")
    try:
        from display import LokiDisplay
    except Exception as exc:
        print(f"  present skipped: display module unavailable ({exc})")
        return results
    display = LokiDisplay(width=W, height=H, pixel_format="RGB565", framebuffer_path="/dev/fb0", window=False)
    if getattr(display, "fb", None) is None:
        print("  present skipped: no framebuffer device on this machine")
        display.close()
        return results
    animator = DragonAnimator({"width": W, "height": H, "background": "digital_rain"})
    frames_ready = [animator.render(state, frame) for frame in range(0, frames + 1)]
    present = _time_frames(lambda frame: display.draw_frame(frames_ready[frame]), frames)
    total = _time_frames(lambda frame: display.draw_frame(animator.render(state, frame)), frames)
    results["present"] = present
    results["render+present"] = total
    print(
        f"  present -> {display.framebuffer_path} {display.pixel_format} "
        f"(RGB565 + fb write) {present[0]:6.2f} / {present[1]:6.2f} / {present[2]:6.2f}"
    )
    print(f"  render+present total            {total[0]:6.2f} / {total[1]:6.2f} / {total[2]:6.2f}")
    display.close()
    return results


if __name__ == "__main__":
    if "--bench" in sys.argv[1:]:
        run_benchmark()
    else:
        unittest.main()
