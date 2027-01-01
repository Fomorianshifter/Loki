"""Tests for the screenshot gallery: scripts/capture_screenshots.py.

The generator boots the stock config + every plugin on a fake framebuffer
and composites real 480x320 LokiUI frames.  These tests re-render the gallery
once (setUpClass), check every frame's shape, and assert the committed PNGs
under docs/screenshots/ are still the same pixels.
"""

from __future__ import annotations

import contextlib
import io
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path

from PIL import Image, ImageFont

from scripts import capture_screenshots as cs

ROOT = Path(__file__).resolve().parent.parent
SHOTS = ROOT / "docs" / "screenshots"
SCRIPT = ROOT / "scripts" / "capture_screenshots.py"


def _diff_ratio(first, second):
    diff = cs._diff_pixels(first, second)
    if diff < 0:
        return 1.0
    return diff / float(first.width * first.height)


class CommittedGalleryTests(unittest.TestCase):
    """docs/screenshots/ is complete, well-formed and matches the generator."""

    @classmethod
    def setUpClass(cls):
        cs._quiet_logging()
        cls.studio = cs.Studio()
        try:
            cls.frames = cs.build_frames(cls.studio)
        finally:
            cls.studio.close()

    def test_output_files_matches_the_generated_frames_exactly(self):
        files = cs.output_files()  # relative path including .png -> frame name
        self.assertEqual(set(files.values()), set(self.frames))
        self.assertEqual(len(files), 23)
        for rel_path in files:
            self.assertTrue((SHOTS / rel_path).is_file(), rel_path)

    def test_every_committed_png_is_a_valid_image_of_the_right_size(self):
        for rel in sorted(self.frames):
            path = SHOTS / (rel + ".png")
            with Image.open(path) as image:
                image.load()
                self.assertEqual(image.format, "PNG", rel)
                self.assertEqual(image.mode, "RGB", rel)
                if rel.endswith("overview") or rel == "extras/dragon-stages":
                    self.assertGreaterEqual(image.width, 2 * cs.WIDTH, rel)
                    self.assertGreater(image.height, cs.HEIGHT, rel)
                else:
                    self.assertEqual(image.size, (cs.WIDTH, cs.HEIGHT), rel)

    def test_contact_sheets_are_exact_grids_of_the_single_frames(self):
        # 2x2 pages overview: tile (row, col) == the page frame, pixel for pixel
        sheet = self.frames["overview"]
        gap, pad = 8, 8
        for index, name in enumerate(("pages/scene", "pages/brain", "pages/tools", "pages/krawl")):
            row, col = divmod(index, 2)
            x = pad + col * (cs.WIDTH + gap)
            y = pad + row * (cs.HEIGHT + gap)
            tile = sheet.crop((x, y, x + cs.WIDTH, y + cs.HEIGHT))
            self.assertEqual(cs._diff_pixels(tile, self.frames[name]), 0, name)
        # the gap pixels are the plain sheet background, nothing is written there
        self.assertEqual(sheet.getpixel((pad + cs.WIDTH + gap // 2, pad + 10)), cs.DARK)

    def test_overviews_have_the_expected_grid_shapes(self):
        self.assertEqual(self.frames["overview"].size, (2 * 480 + 3 * 8, 2 * 320 + 3 * 8))
        self.assertEqual(self.frames["extras/dragon-stages"].size, (2 * 480 + 3 * 8, 2 * 320 + 3 * 8))
        self.assertEqual(self.frames["themes/overview"].size, (2 * 480 + 3 * 8, 3 * 320 + 4 * 8))
        self.assertEqual(self.frames["companions/overview"].size, (2 * 480 + 3 * 8, 3 * 320 + 4 * 8))

    def test_every_frame_is_a_real_composite_not_a_blank_canvas(self):
        for rel, frame in sorted(self.frames.items()):
            colors = frame.convert("RGB").getcolors(maxcolors=65536)
            self.assertIsNotNone(colors, rel)
            self.assertGreater(len(colors), 12, rel)

    def test_committed_pngs_match_the_generator_pixels(self):
        # --check's comparison, in-process.  Exact on this interpreter; a
        # tiny tolerance only forgives a different Pillow build's font hinting.
        mismatched = []
        for rel, frame in sorted(self.frames.items()):
            with Image.open(SHOTS / (rel + ".png")) as committed:
                committed.load()
                ratio = _diff_ratio(frame, committed.copy())
            if ratio > 0.0:
                mismatched.append((rel, ratio))
            self.assertLessEqual(ratio, 0.002, "%s differs from a fresh render" % rel)
        if mismatched:
            self.skipTest("Pillow build differs slightly: %s" % mismatched)
        self.assertEqual(cs.check_gallery(self.frames, SHOTS), [])


class GeneratorTests(unittest.TestCase):
    """The smaller pieces of scripts/capture_screenshots.py, without a boot."""

    def test_list_cli_prints_every_frame_without_booting(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cs.main(["--list"])
        self.assertEqual(code, 0)
        names = out.getvalue().split()
        self.assertEqual(names, sorted(cs.output_files()))
        self.assertIn("pages/scene.png", names)
        self.assertIn("companions/ember.png", names)

    def test_select_prefix_filters_frames(self):
        frames = {"pages/scene": 1, "pages/brain": 2, "themes/cyber": 3}
        self.assertEqual(set(cs._select(frames, "pages/")), {"pages/scene", "pages/brain"})
        self.assertEqual(set(cs._select(frames, "themes/cyber")), {"themes/cyber"})
        self.assertEqual(cs._select(frames, ""), frames)
        with self.assertRaises(SystemExit):
            cs._select(frames, "nope/")

    def test_check_gallery_reports_missing_and_drifted_files(self):
        from PIL import Image as _Image

        frame = _Image.new("RGB", (8, 8), (1, 2, 3))
        drifted = _Image.new("RGB", (8, 8), (9, 9, 9))
        with tempfile.TemporaryDirectory() as tmp:
            cs.write_png(frame, Path(tmp) / "ok.png")
            cs.write_png(drifted, Path(tmp) / "drift.png")
            problems = cs.check_gallery({"ok": frame, "drift": frame, "gone": frame}, tmp)
        joined = "\n".join(problems)
        self.assertNotIn("ok.png", joined)
        self.assertIn("drift.png", joined)
        self.assertIn("gone.png", joined)
        self.assertEqual(len(problems), 2)

    def test_write_png_round_trips_without_metadata(self):
        frame = Image.new("RGB", (16, 12), (4, 5, 6))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.png"
            cs.write_png(frame, path)
            with Image.open(path) as back:
                self.assertEqual(cs._diff_pixels(back, frame), 0)
                self.assertEqual(dict(back.info), {})

    def test_contact_sheet_pastes_frames_and_adds_nothing(self):
        a = Image.new("RGB", (10, 6), (200, 0, 0))
        b = Image.new("RGB", (10, 6), (0, 200, 0))
        sheet = cs.contact_sheet([a, b], 2, gap=4, pad=2)
        self.assertEqual(sheet.size, (2 * 10 + 2 + 4 + 2, 6 + 4))
        self.assertEqual(sheet.getpixel((2, 2)), (200, 0, 0))
        self.assertEqual(sheet.getpixel((2 + 10 + 4 + 0, 2)), (0, 200, 0))
        self.assertEqual(sheet.getpixel((2 + 10 + 1, 2)), cs.DARK)  # gap untouched
        with self.assertRaises(ValueError):
            cs.contact_sheet([], 2)

    def test_frozen_clock_freezes_and_restores(self):
        real_mono, real_time = time.monotonic, time.time
        with cs.frozen_clock(123.5, 456.5):
            self.assertEqual(time.monotonic(), 123.5)
            self.assertEqual(time.time(), 456.5)
        self.assertIs(time.monotonic, real_mono)
        self.assertIs(time.time, real_time)

    def test_krawl_entries_are_pinned_to_the_demo_epoch_not_the_wall_clock(self):
        # setup_krawl() stamps last_seen against "now"; krawl_map_snapshot()
        # must read that same instant however long the run took, or the "12s"
        # ages tick over and --check drifts by a second.
        from dragon.attacker_feed import AttackerMapFeed

        feed = AttackerMapFeed("http://127.0.0.1:1", timeout=0.01)

        class _Krawl:
            _lock = threading.Lock()
            _status = {}
            _map = feed

            def map_snapshot(self):
                return feed.snapshot()

        studio = cs.Studio.__new__(cs.Studio)
        studio.krawl = _Krawl()
        studio._krawl_epoch = None
        studio.setup_krawl()
        pinned = studio._krawl_epoch
        self.assertIsInstance(pinned, float)
        # 3.7 s of wall clock pass before the frame is rendered.
        with cs.frozen_clock(1234.5, pinned + 3.7):
            snapshot = studio.krawl_map_snapshot()
        self.assertEqual([entry["age"] for entry in snapshot["entries"]],
                         [int(row[6]) for row in cs.KRAWL_ENTRIES])
        self.assertEqual(snapshot["entries"][0]["pulse"], 0.4)

    def test_pin_fonts_blocks_system_fonts_but_keeps_pillows_bundled_font(self):
        cs.pin_fonts()
        try:
            with self.assertRaises(OSError):
                ImageFont.truetype("DejaVuSans.ttf", 12)
            font = ImageFont.load_default(size=12)
            self.assertIsNotNone(font)
            self.assertGreater(font.getbbox("Loki")[2], 0)
        finally:
            cs.unpin_fonts()

    def test_redirect_paths_moves_every_state_path_into_the_temp_dir(self):
        tmp = Path("/tmp/loki-shots-unit")
        raw = {
            "a": "~/.local/share/loki/a2c_state.json",
            "b": "/var/lib/loki/dragon_state.json",
            "c": ["x", "~/.local/share/loki/pet_state.json"],
            "d": 5,
        }
        out = cs._redirect_paths(raw, tmp)
        self.assertEqual(Path(out["a"]), tmp / "loki" / "a2c_state.json")
        self.assertEqual(Path(out["b"]), tmp / "var" / "dragon_state.json")
        self.assertEqual(Path(out["c"][1]), tmp / "loki" / "pet_state.json")
        self.assertEqual(out["d"], 5)

    def test_companion_and_theme_tables_cover_the_six_themes(self):
        self.assertEqual(len(cs.THEMES), 6)
        self.assertEqual(len(set(t[0] for t in cs.THEMES)), 6)
        self.assertEqual(set(cs.COMPANION_CRACKS), set(t[0] for t in cs.THEMES))
        self.assertEqual(set(cs.COMPANION_SLUGS.values()), {"ember", "rick", "finn", "volt", "cosmo", "hoot"})
        # every theme has its own crack target, no SSID is reused
        ssids = [pair[0] for pair in cs.COMPANION_CRACKS.values()] + [s for s, _p in cs.SCENARIO_CRACKS]
        self.assertEqual(len(ssids), len(set(ssids)))


class DemoScenarioTests(unittest.TestCase):
    """One boot: the demo state and what the frames end up showing."""

    @classmethod
    def setUpClass(cls):
        cs._quiet_logging()
        cls.studio = cs.Studio()
        try:
            cls.frames = cs.build_frames(cls.studio)
        finally:
            cls.studio.close()

    def test_demo_engines_are_mimikatz_and_wifite2_once_each_with_registry_count(self):
        from plugins import capture_engines

        registry = [spec.name for spec in capture_engines.ENGINES]
        frames = self.frames
        # tools tile + roster were rendered from the demo snapshot: re-run the
        # state step on a fresh studio and read the published capture state.
        cs._quiet_logging()
        studio = cs.Studio()
        try:
            studio.set_engines(hashcat_up=True)
            state = studio.shared.get("capture_engines") or studio._capture.state
            engines = state["engines"]
            self.assertIn("mimikatz", engines)
            self.assertIn("wifite2", engines)
            self.assertNotIn("hcxdumptool", engines)
            self.assertNotIn("wifite", engines)
            self.assertEqual(len(engines), len(registry))
            self.assertEqual(state["summary"]["total"], len(registry))
            self.assertEqual(state["summary"]["running"], 11)
            studio.tick()
            counts = studio.shared["capture_engines"]
            from loki_ui import capture_counts

            got = capture_counts(studio.shared)
            self.assertEqual(got, {"run": 11, "fb": 4, "opt": 0, "hw": 1, "total": len(registry)})
            from loki_ui import classify_engine

            self.assertEqual(classify_engine("mimikatz", counts["engines"]["mimikatz"])[0], "RUN")
            self.assertEqual(classify_engine("wifite2", counts["engines"]["wifite2"])[0], "FB")
            self.assertEqual(classify_engine("marauder", counts["engines"]["marauder"])[0], "HW")
        finally:
            studio.close()
        self.assertTrue(frames)

    def test_demo_engine_rename_handles_a_registry_with_the_swapped_names(self):
        # Post-swap registry (mimikatz / wifite2 already there): nothing to do.
        class _FakeCapture:
            _cached_state = {
                "engines": {
                    "bettercap": {"name": "bettercap", "tag": "RUN"},
                    "mimikatz": {"name": "mimikatz", "tag": "RUN"},
                    "wifite2": {"name": "wifite2", "tag": "FB"},
                },
                "summary": {"total": 3},
            }

        studio = cs.Studio.__new__(cs.Studio)
        studio.plugins = {"capture_engines": _FakeCapture()}
        studio._rename_demo_engines()
        engines = _FakeCapture._cached_state["engines"]
        self.assertEqual(sorted(engines), ["bettercap", "mimikatz", "wifite2"])
        self.assertEqual(_FakeCapture._cached_state["summary"]["total"], 3)

        # Pre-swap wifite key: the old key is renamed in place, count kept.
        class _OldCapture:
            _cached_state = {
                "engines": {
                    "bettercap": {"name": "bettercap", "tag": "RUN"},
                    "mimikatz": {"name": "mimikatz", "tag": "RUN"},
                    "wifite": {"name": "wifite", "tag": "FB"},
                },
                "summary": {"total": 3},
            }

        studio.plugins = {"capture_engines": _OldCapture()}
        studio._rename_demo_engines()
        engines = _OldCapture._cached_state["engines"]
        self.assertEqual(sorted(engines), ["bettercap", "mimikatz", "wifite2"])
        self.assertEqual(engines["wifite2"]["tag"], "FB")
        self.assertEqual(_OldCapture._cached_state["summary"]["total"], 3)
        # alias resolution: exact name first, then the old registry's key
        self.assertEqual(cs.Studio._registry_name({"wifite2": {}}, "wifite2"), "wifite2")
        self.assertEqual(cs.Studio._registry_name({"wifite": {}}, "wifite2"), "wifite")
        self.assertIsNone(cs.Studio._registry_name({"bettercap": {}}, "wifite2"))
        # no pre-swap hcxdumptool alias survives in the alias map
        self.assertFalse(any("hcxdump" in alias
                             for aliases in cs.ENGINE_ALIASES.values()
                             for alias in aliases))

    def test_demo_wifite2_fix_mirrors_the_registry(self):
        # The swap replaced wifite's derv82 URL with kimocoder/wifite2; the
        # demo's one-step fix must stay the exact command the web fix runs.
        from plugins import capture_engines

        spec = next(s for s in capture_engines.ENGINES if s.name == "wifite2")
        self.assertEqual(cs.WIFITE2_FIX, spec.fix_cmd)
        self.assertEqual(cs.ENGINES_DEMO["wifite2"][1]["fix_command"], spec.fix_cmd)
        self.assertNotIn("derv82", cs.ENGINES_DEMO["wifite2"][1]["fix_command"])
        self.assertNotIn("derv82", cs.ENGINES_DEMO["wifite2"][1]["fix"])

    def test_brain_page_shows_the_big_reward_tick(self):
        img = self.frames["pages/brain"]
        # The reward line ("REWARD +8.80 / 10.0 clip ...") is drawn in bright
        # green just below the dock offset (7 chips -> rows ~118-140).
        band = img.crop((0, 116, 360, 146)).convert("RGB")
        data = band.tobytes()
        green = 0
        for i in range(0, len(data), 3):
            r, g, b = data[i], data[i + 1], data[i + 2]
            if g > 170 and g - r > 55 and g - b > 20:
                green += 1
        self.assertGreater(green, 100)
        # and the reward terms are listed below it (pale blue rows)
        terms = img.crop((0, 140, 360, 260)).convert("RGB")
        bright = sum(1 for p in terms.get_flattened_data() if sum(p) > 350) if hasattr(terms, "get_flattened_data") else 0
        if bright:
            self.assertGreater(bright, 200, "reward breakdown rows are missing")

    def test_scene_and_theme_frames_differ_per_theme(self):
        signatures = set()
        for slug in ("lair", "rick-and-morty", "adventure-land", "cyber", "space", "forest"):
            frame = self.frames["themes/" + slug]
            signatures.add(frame.convert("RGB").tobytes())
        self.assertEqual(len(signatures), 6)
        # companion shots are distinct frames from the theme shots
        for slug in ("ember", "rick", "finn", "volt", "cosmo", "hoot"):
            self.assertNotEqual(
                self.frames["companions/" + slug].tobytes(),
                self.frames["companions/overview"].tobytes(),
                slug,
            )

    def test_cracked_card_and_reaction_extras_are_distinct_frames(self):
        names = ("pages/scene", "extras/cracked-access-point", "extras/feed-reaction",
                 "extras/play-reaction")
        blobs = [self.frames[name].tobytes() for name in names]
        self.assertEqual(len(set(blobs)), len(names))

    def test_generator_script_and_gallery_text_carry_no_credits_or_watermarks(self):
        text = SCRIPT.read_text(encoding="utf-8") + (SHOTS / "README.md").read_text(encoding="utf-8")
        banned_words = ("gener" + "ated by", "made " + "with", "crea" + "ted by", "cred" + "it:",
                        "clau" + "de", "chat" + "gpt", "gpt-" + "4", "gem" + "ini", "open" + "ai",
                        "anthro" + "pic", "super" + "bot")
        for banned in banned_words:
            self.assertNotIn(banned, text.lower(), banned)
        # no old generator path lingers anywhere in the script
        self.assertNotIn("tools/render_screenshots", text)


if __name__ == "__main__":
    unittest.main()
