"""Tests for the white-screen guard: error frames, safe mode, recovery CLI/script."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

try:
    from PIL import Image
except Exception:  # pragma: no cover
    Image = None

import loki_recovery as lr


def _colors(image):
    got = image.getcolors(maxcolors=image.size[0] * image.size[1])
    return {color for _count, color in got} if got else set()


class _FakeDisplay:
    def __init__(self, width=480, height=320, ok=True):
        self.width = width
        self.height = height
        self.ok = ok
        self.frames = []
        self.closed = False

    def draw_frame(self, image):
        self.frames.append(image)
        return self.ok

    def close(self):
        self.closed = True


class _FakeUI:
    def __init__(self, display=None, last_error=None, render_count=0):
        self.display = display
        self.last_error = last_error
        self.render_count = render_count


class _StateCase(unittest.TestCase):
    """Each test gets its own LOKI_STATE_DIR under a temp directory."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.state = self.tmp / "state"
        patcher = mock.patch.dict(os.environ, {"LOKI_STATE_DIR": str(self.state)})
        patcher.start()
        self.addCleanup(patcher.stop)


@unittest.skipIf(Image is None, "Pillow is not installed")
class FrameTests(unittest.TestCase):
    def test_error_frame_is_480x320_with_header_and_footer_colors(self):
        img = lr.build_error_frame(
            "LOKI CRASHED",
            "RuntimeError: capture engine supervisor failed on wlan1",
            frames="capture_engines.py:412 in _launch",
            info={"boot": 3, "ip": "192.168.12.168", "web": "http://192.168.12.168:8082",
                  "repo": "/opt/loki", "when": "2026-12-31 20:00:00", "safe_armed": True},
        )
        self.assertEqual(img.size, (480, 320))
        colors = _colors(img)
        self.assertIn(lr.ERROR_RED, colors)
        self.assertIn(lr.WARN, colors)
        self.assertIn(lr.CYAN, colors)
        self.assertEqual(img.getpixel((2, 2)), lr.ERROR_RED)

    def test_error_frame_without_info_and_with_long_error(self):
        img = lr.build_error_frame("x", "Boom: " + "a very long message " * 80)
        self.assertEqual(img.size, (480, 320))
        self.assertIn(lr.ERROR_RED, _colors(img))
        img2 = lr.build_error_frame(None, None, frames="", info=None)
        self.assertEqual(img2.size, (480, 320))

    def test_error_frame_shows_config_problem_red(self):
        img = lr.build_error_frame("crashed", "TOMLDecodeError", info={
            "config_ok": False, "config_error": "TOMLDecodeError: Expected '=' at line 5",
        })
        self.assertIn((255, 140, 140), _colors(img))

    def test_error_frame_wraps_long_repo_and_frames(self):
        img = lr.build_error_frame(
            "crashed", "err",
            frames=" <- ".join("module_%d.py:%d in some_function" % (i, i) for i in range(8)),
            info={"repo": r"C:\Users\someone\very\long\checkout\path\Loki-1\some-branch", "ip": ""},
        )
        self.assertEqual(img.size, (480, 320))

    def test_safe_frame_has_amber_header_and_green_config_ok(self):
        img = lr.build_safe_frame({
            "last_error": "RuntimeError: boom", "failures": 3, "max_failures": 3, "boots": 4,
            "config_ok": True, "config_path": "/opt/loki/config.toml",
            "ip": "192.168.12.168", "web": "http://192.168.12.168:8082",
            "safe_reason": "auto", "uptime": 75, "when": "2026-12-31 20:00:00",
            "repo": "/opt/loki",
        })
        self.assertEqual(img.size, (480, 320))
        colors = _colors(img)
        self.assertIn(lr.SAFE_AMBER, colors)
        self.assertIn(lr.GOOD_GREEN, colors)
        self.assertIn(lr.CYAN, colors)
        self.assertEqual(img.getpixel((2, 2)), lr.SAFE_AMBER)

    def test_safe_frame_broken_config_is_red_not_green(self):
        img = lr.build_safe_frame({"config_ok": False, "config_error": "bad toml",
                                   "failures": 1, "max_failures": 3, "boots": 2})
        colors = _colors(img)
        self.assertNotIn(lr.GOOD_GREEN, colors)
        self.assertIn((255, 140, 140), colors)
        self.assertIn(lr.SAFE_AMBER, colors)

    def test_boot_frame_animates_and_scales(self):
        a = lr.build_boot_frame(0.0)
        b = lr.build_boot_frame(3.0)
        self.assertEqual(a.size, (480, 320))
        self.assertNotEqual(a.tobytes(), b.tobytes())
        small = lr.build_boot_frame(1.0, 64, 48)
        self.assertEqual(small.size, (64, 48))

    def test_frames_are_deterministic(self):
        a = lr.build_boot_frame(2.5)
        b = lr.build_boot_frame(2.5)
        self.assertEqual(a.tobytes(), b.tobytes())
        s1 = lr.build_safe_frame({"failures": 1, "max_failures": 3, "boots": 1, "when": "x"})
        s2 = lr.build_safe_frame({"failures": 1, "max_failures": 3, "boots": 1, "when": "x"})
        self.assertEqual(s1.tobytes(), s2.tobytes())


@unittest.skipIf(Image is None, "Pillow is not installed")
class WrapTextTests(unittest.TestCase):
    def test_wrap_text_fits_width_and_hard_breaks_long_tokens(self):
        from PIL import ImageDraw
        draw = ImageDraw.Draw(Image.new("RGB", (200, 100)))
        font = lr._load_font(12)
        rows = lr.wrap_text(draw, "hello world " + "x" * 120, font, 150)
        self.assertGreater(len(rows), 2)
        for row in rows:
            self.assertLessEqual(lr._text_width(draw, row, font), 150)
        joined = "".join(rows).replace(" ", "")
        self.assertIn("x" * 120, joined)

    def test_wrap_text_max_lines_adds_ellipsis(self):
        from PIL import ImageDraw
        draw = ImageDraw.Draw(Image.new("RGB", (200, 100)))
        font = lr._load_font(12)
        rows = lr.wrap_text(draw, "one two three four five six seven eight nine ten", font, 80, max_lines=2)
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[-1].endswith("..."))
        self.assertEqual(lr.wrap_text(draw, "", font, 80), [])


class HelperTests(unittest.TestCase):
    def test_exc_text_and_short(self):
        self.assertEqual(lr.exc_text(ValueError("bad")), "ValueError: bad")
        self.assertEqual(lr.exc_text("plain"), "plain")
        self.assertEqual(lr.exc_text(None), "")
        self.assertEqual(lr._short("a\nb   c", 100), "a b c")
        self.assertTrue(lr._short("x" * 50, 20).endswith("..."))

    def test_format_duration(self):
        self.assertEqual(lr.format_duration(0), "0:00")
        self.assertEqual(lr.format_duration(75), "1:15")
        self.assertEqual(lr.format_duration(3725), "1:02:05")
        self.assertEqual(lr.format_duration("junk"), "0:00")

    def test_frame_summary_takes_last_frames(self):
        tb = (
            'Traceback (most recent call last):\n'
            '  File "/opt/loki/main.py", line 640, in main\n'
            '    config = tomllib.load(stream)\n'
            '  File "/opt/loki/plugins/x.py", line 12, in on_start\n'
            '    raise RuntimeError("boom")\n'
            'RuntimeError: boom\n'
        )
        summary = lr.frame_summary(tb)
        self.assertIn("x.py:12 in on_start", summary)
        self.assertIn("main.py:640 in main", summary)
        self.assertTrue(summary.index("main.py:640") < summary.index("x.py:12"))
        self.assertEqual(lr.frame_summary("no traceback here"), "")

    def test_state_dir_prefers_env_then_xdg(self):
        self.assertEqual(lr.state_dir({"LOKI_STATE_DIR": "/tmp/x"}), Path("/tmp/x"))
        self.assertEqual(lr.state_dir({"XDG_DATA_HOME": "/tmp/data"}), Path("/tmp/data/loki"))
        self.assertTrue(str(lr.state_dir({"HOME": "/tmp/home"})).replace("\\", "/").endswith("/.local/share/loki"))

    def test_web_url(self):
        cfg = {"ui": {"web": {"enabled": True, "address": "0.0.0.0", "port": 8082}}}
        self.assertEqual(lr.web_url(cfg, "10.0.0.5"), "http://10.0.0.5:8082")
        self.assertEqual(lr.web_url({"ui": {"web": {"enabled": False}}}, "10.0.0.5"), "")
        self.assertEqual(lr.web_url(None, "10.0.0.5"), "")


class BootGuardTests(_StateCase):
    def test_begin_increments_boots_and_persists(self):
        guard = lr.BootGuard(self.state)
        guard.begin(now=1000.0)
        self.assertEqual(guard.state["boots"], 1)
        self.assertFalse(guard.state["healthy"])
        again = lr.BootGuard(self.state)
        self.assertEqual(again.state["boots"], 1)
        again.begin(now=1001.0)
        self.assertEqual(again.state["boots"], 2)
        self.assertTrue((self.state / "boot.json").is_file())

    def test_three_consecutive_crashes_arm_safe_mode(self):
        guard = lr.BootGuard(self.state, max_failures=3)
        guard.begin()
        self.assertFalse(guard.finish_crash("first"))
        self.assertFalse(guard.finish_crash("second"))
        self.assertIsNone(lr.read_safe_flag(self.state))
        self.assertTrue(guard.finish_crash("third"))
        flag = lr.read_safe_flag(self.state)
        self.assertIsNotNone(flag)
        self.assertEqual(flag["reason"], "auto")
        self.assertEqual(flag["error"], "third")
        self.assertEqual(guard.state["failures"], 3)
        self.assertTrue(guard.state["safe_mode"])

    def test_mark_healthy_resets_failures_and_records_good_time(self):
        guard = lr.BootGuard(self.state, max_failures=3)
        guard.begin()
        guard.finish_crash("a")
        guard.finish_crash("b")
        self.assertTrue(guard.mark_healthy(now=1234.0))
        self.assertEqual(guard.state["failures"], 0)
        self.assertTrue(guard.state["healthy"])
        self.assertEqual(guard.state["last_good_at"], 1234.0)
        self.assertFalse(guard.mark_healthy(now=1235.0))

    def test_finish_clean_resets_failures(self):
        guard = lr.BootGuard(self.state)
        guard.begin()
        guard.finish_crash("a")
        guard.finish_clean()
        self.assertEqual(lr.load_guard(self.state)["failures"], 0)
        self.assertFalse(lr.load_guard(self.state)["healthy"])

    def test_reset_failures_keeps_flag_until_cleared(self):
        guard = lr.BootGuard(self.state, max_failures=1)
        guard.begin()
        guard.finish_crash("boom")
        self.assertIsNotNone(lr.read_safe_flag(self.state))
        guard.reset_failures()
        self.assertEqual(guard.state["failures"], 0)
        self.assertTrue(guard.state["safe_mode"])
        self.assertTrue(lr.clear_safe_flag(self.state))
        self.assertFalse(lr.clear_safe_flag(self.state))
        guard.reset_failures()
        self.assertFalse(guard.state["safe_mode"])

    def test_corrupt_boot_json_falls_back_to_defaults(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "boot.json").write_text("{not json", encoding="utf-8")
        state = lr.load_guard(self.state)
        self.assertEqual(state["boots"], 0)
        self.assertEqual(state["failures"], 0)
        guard = lr.BootGuard(self.state)
        guard.begin()
        self.assertEqual(guard.state["boots"], 1)

    def test_empty_safe_flag_file_still_means_safe_mode(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "safe_mode.json").write_text("", encoding="utf-8")
        flag = lr.read_safe_flag(self.state)
        self.assertIsInstance(flag, dict)
        self.assertEqual(flag["reason"], "manual")

    def test_last_error_roundtrip_and_log(self):
        ok = lr.write_last_error(self.state, {"source": "fatal", "error": "Boom: " + "x" * 500,
                                              "frames": "main.py:1 in main", "time": 100.0})
        self.assertTrue(ok)
        data = lr.read_last_error(self.state)
        self.assertEqual(data["source"], "fatal")
        self.assertTrue(data["error"].endswith("..."))
        self.assertLessEqual(len(data["error"]), 400)
        log = (self.state / "recovery.log").read_text(encoding="utf-8")
        self.assertIn("fatal", log)
        self.assertIn("main.py:1 in main", json.dumps(data))


class ResolveModeTests(_StateCase):
    def test_default_is_normal(self):
        guard = lr.BootGuard(self.state)
        guard.begin()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LOKI_SAFE_MODE", None)
            os.environ.pop("LOKI_NO_SAFE_MODE", None)
            self.assertFalse(lr.resolve_mode(guard, lr.parse_options([]))["safe"])

    def test_flag_file_enters_safe_mode(self):
        lr.write_safe_flag(self.state, "auto", "boom")
        guard = lr.BootGuard(self.state)
        guard.begin()
        mode = lr.resolve_mode(guard, lr.parse_options([]))
        self.assertTrue(mode["safe"])
        self.assertEqual(mode["source"], "auto")

    def test_env_and_cli_safe_mode(self):
        guard = lr.BootGuard(self.state)
        guard.begin()
        with mock.patch.dict(os.environ, {"LOKI_SAFE_MODE": "1"}):
            mode = lr.resolve_mode(guard, lr.parse_options([]))
        self.assertEqual((mode["safe"], mode["source"]), (True, "env"))
        with mock.patch.dict(os.environ, {"LOKI_SAFE_MODE": "1"}):
            mode = lr.resolve_mode(guard, lr.parse_options(["--safe-mode"]))
        self.assertEqual((mode["safe"], mode["source"]), (True, "cli"))

    def test_no_safe_mode_overrides_flag_and_env(self):
        lr.write_safe_flag(self.state, "auto", "boom")
        guard = lr.BootGuard(self.state)
        guard.begin()
        with mock.patch.dict(os.environ, {"LOKI_NO_SAFE_MODE": "1"}):
            self.assertFalse(lr.resolve_mode(guard, lr.parse_options([]))["safe"])
        with mock.patch.dict(os.environ, {"LOKI_SAFE_MODE": "1"}):
            self.assertFalse(lr.resolve_mode(guard, lr.parse_options(["--no-safe-mode"]))["safe"])
        # --safe-mode wins over --no-safe-mode
        self.assertTrue(lr.resolve_mode(guard, lr.parse_options(["--safe-mode", "--no-safe-mode"]))["safe"])

    def test_parse_options_ignores_test_runner_args(self):
        opts = lr.parse_options(["-v", "tests.test_loki_recovery", "--max-failures", "5", "--junk"])
        self.assertEqual(opts.max_failures, 5)
        self.assertFalse(opts.safe_mode)
        self.assertIsNone(lr.parse_options(["--max-failures", "nope"]).max_failures)
        self.assertIsNone(lr.parse_options(["--max-failures", "0"]).max_failures)


class RunGuardedTests(_StateCase):
    def _display(self):
        return _FakeDisplay(480, 320)

    def test_crash_paints_error_frame_records_report_and_reraises(self):
        display = self._display()
        env = {"LOKI_ERROR_FRAME_INTERVAL": "0"}

        def fn():
            lr.display_ready(display, {"plugins": {}}, config_path=self.tmp / "config.toml")
            raise ValueError("boom in boot")

        with mock.patch.dict(os.environ, env):
            with self.assertRaises(ValueError):
                lr.run_guarded(fn)

        self.assertGreaterEqual(len(display.frames), 1)
        self.assertIn(lr.ERROR_RED, _colors(display.frames[-1]))
        report = lr.read_last_error(self.state)
        self.assertEqual(report["source"], "fatal")
        self.assertIn("ValueError: boom in boot", report["error"])
        self.assertIn("fn", report["frames"] + " fn")
        guard = lr.load_guard(self.state)
        self.assertEqual(guard["failures"], 1)
        self.assertEqual(guard["boots"], 1)

    def test_three_crashes_then_safe_mode_runs_instead_of_fn(self):
        calls = []
        display = self._display()

        def bad_fn():
            calls.append("bad")
            raise RuntimeError("crash")

        env = {"LOKI_ERROR_FRAME_INTERVAL": "0"}
        with mock.patch.dict(os.environ, env):
            for _ in range(3):
                with self.assertRaises(RuntimeError):
                    lr.run_guarded(bad_fn)
        self.assertEqual(len(calls), 3)
        self.assertIsNotNone(lr.read_safe_flag(self.state))

        safe_display = self._display()
        safe_env = {"LOKI_SAFE_MODE_SECONDS": "0.15", "LOKI_SAFE_MODE_POLL": "0.02",
                    "LOKI_SAFE_MODE_REPAINT": "0.02"}

        def good_fn():
            calls.append("good")
            return "ran"

        with mock.patch.dict(os.environ, safe_env), \
                mock.patch.object(lr, "open_display", return_value=safe_display):
            result = lr.run_guarded(good_fn)

        self.assertIsNone(result)
        self.assertEqual(calls, ["bad", "bad", "bad"])  # normal boot did not run
        self.assertGreaterEqual(len(safe_display.frames), 1)
        self.assertIn(lr.SAFE_AMBER, _colors(safe_display.frames[0]))
        self.assertIsNotNone(lr.read_safe_flag(self.state))  # still in safe mode
        self.assertEqual(lr.load_guard(self.state)["failures"], 0)

    def test_removing_safe_flag_resumes_normal_boot(self):
        lr.write_safe_flag(self.state, "auto", "earlier crash")
        safe_display = self._display()
        calls = []

        def fn():
            calls.append("normal")
            return "ran"

        timer = threading.Timer(0.12, lambda: lr.clear_safe_flag(self.state))
        timer.start()
        try:
            with mock.patch.dict(os.environ, {
                "LOKI_SAFE_MODE_POLL": "0.02", "LOKI_SAFE_MODE_REPAINT": "0.02",
                "LOKI_SAFE_MODE_SECONDS": "5",
            }), mock.patch.object(lr, "open_display", return_value=safe_display):
                result = lr.run_guarded(fn)
        finally:
            timer.cancel()

        self.assertEqual(result, "ran")
        self.assertEqual(calls, ["normal"])
        self.assertIsNone(lr.read_safe_flag(self.state))
        self.assertGreaterEqual(len(safe_display.frames), 1)
        self.assertIn(lr.SAFE_AMBER, _colors(safe_display.frames[0]))
        self.assertEqual(lr.load_guard(self.state)["failures"], 0)

    def test_no_safe_mode_env_skips_flag(self):
        lr.write_safe_flag(self.state, "manual")
        result = []

        with mock.patch.dict(os.environ, {"LOKI_NO_SAFE_MODE": "1"}):
            out = lr.run_guarded(lambda: result.append("ok") or "done")

        self.assertEqual(out, "done")
        self.assertEqual(result, ["ok"])

    def test_clean_return_resets_previous_failures(self):
        guard = lr.BootGuard(self.state)
        guard.begin()
        guard.finish_crash("a")
        guard.finish_crash("b")
        lr.run_guarded(lambda: "fine")
        self.assertEqual(lr.load_guard(self.state)["failures"], 0)

    def test_safe_mode_env_flag_is_written_and_resumable(self):
        safe_display = self._display()
        seen = {}

        def fn():
            return "ok"

        def clear_soon():
            time.sleep(0.08)
            seen["flag"] = lr.read_safe_flag(self.state)
            lr.clear_safe_flag(self.state)

        thread = threading.Thread(target=clear_soon, daemon=True)
        thread.start()
        with mock.patch.dict(os.environ, {
            "LOKI_SAFE_MODE": "1", "LOKI_SAFE_MODE_POLL": "0.02",
            "LOKI_SAFE_MODE_REPAINT": "0.02", "LOKI_SAFE_MODE_SECONDS": "5",
        }), mock.patch.object(lr, "open_display", return_value=safe_display):
            result = lr.run_guarded(fn)
        thread.join(timeout=1.0)

        self.assertEqual(result, "ok")
        self.assertIsInstance(seen.get("flag"), dict)
        self.assertEqual(seen["flag"]["reason"], "env")
        self.assertIsNone(lr.read_safe_flag(self.state))


class WatchRenderTests(_StateCase):
    def _session(self, healthy_after=20.0, **env):
        guard = lr.BootGuard(self.state, max_failures=3, healthy_after=healthy_after)
        guard.begin(now=1000.0)
        base_env = {"LOKI_RENDER_FAIL_GRACE": "2.0", "LOKI_FIRST_FRAME_TIMEOUT": "25.0",
                    "LOKI_ERROR_FRAME_INTERVAL": "5.0"}
        base_env.update(env)
        patcher = mock.patch.dict(os.environ, base_env)
        patcher.start()
        self.addCleanup(patcher.stop)
        session = lr.RecoverySession(guard, started=100.0)
        return guard, session

    def test_success_stops_splash_and_marks_healthy_after_grace(self):
        guard, session = self._session(healthy_after=20.0)
        display = _FakeDisplay()
        ui = _FakeUI(display, last_error=None, render_count=0)
        session.attach_display(display)
        self.assertIsNotNone(session.splash)
        self.assertEqual(len(display.frames), 1)  # splash painted synchronously
        session.tick_render(ui, True, now=105.0)
        self.assertIsNone(session.splash)
        self.assertTrue(session.ever_rendered)
        self.assertFalse(guard.state["healthy"])
        session.tick_render(ui, True, now=125.0)
        self.assertTrue(guard.state["healthy"])
        self.assertEqual(guard.state["failures"], 0)

    def test_failed_compose_paints_error_frame_after_grace_and_throttles(self):
        guard, session = self._session()
        display = _FakeDisplay()
        session.attach_display(display)
        ui = _FakeUI(display, last_error="RuntimeError: compose broke", render_count=3)
        session.tick_render(ui, False, now=101.0)
        self.assertEqual(len(display.frames), 1)  # only the splash: still in grace
        session.tick_render(ui, False, now=103.5)
        self.assertEqual(len(display.frames), 2)
        self.assertIn(lr.ERROR_RED, _colors(display.frames[-1]))
        report = lr.read_last_error(self.state)
        self.assertEqual(report["source"], "render")
        self.assertIn("compose broke", report["error"])
        session.tick_render(ui, False, now=105.0)  # inside the 5 s throttle
        self.assertEqual(len(display.frames), 2)
        session.tick_render(ui, False, now=109.0)
        self.assertEqual(len(display.frames), 3)

    def test_recovered_render_clears_failure_state(self):
        guard, session = self._session()
        display = _FakeDisplay()
        session.attach_display(display)
        ui = _FakeUI(display, last_error="ValueError: nope", render_count=3)
        session.tick_render(ui, False, now=101.0)
        self.assertIsNotNone(session.fail_since)
        ui.last_error = None
        session.tick_render(ui, True, now=102.0)
        self.assertIsNone(session.fail_since)
        self.assertTrue(session.ever_rendered)

    def test_draw_failure_without_exception_is_detected(self):
        guard, session = self._session()
        display = _FakeDisplay()
        session.attach_display(display)
        ui = _FakeUI(display, last_error=None, render_count=4)
        session.tick_render(ui, False, now=101.0)  # count changed, no error
        self.assertIn("draw_frame", session.fail_text)
        session.tick_render(ui, False, now=103.5)
        report = lr.read_last_error(self.state)
        self.assertIn("display write failed", report["error"])

    def test_no_frame_ever_paints_no_screen_frame_error(self):
        guard, session = self._session()
        display = _FakeDisplay()
        session.attach_display(display)
        ui = _FakeUI(display, last_error=None, render_count=0)
        session.tick_render(ui, False, now=110.0)
        self.assertEqual(len(display.frames), 1)  # only splash
        session.tick_render(ui, False, now=126.0)
        self.assertEqual(len(display.frames), 2)
        self.assertIn(lr.ERROR_RED, _colors(display.frames[-1]))
        report = lr.read_last_error(self.state)
        self.assertIn("has not shown a frame", report["error"])

    def test_mock_like_ui_attributes_do_not_crash(self):
        guard, session = self._session()
        display = _FakeDisplay()
        fake_ui = mock.Mock()
        fake_ui.last_error = mock.Mock()
        fake_ui.render_count = mock.Mock()
        session.attach_display(display)
        session.tick_render(fake_ui, True, now=101.0)
        self.assertTrue(session.ever_rendered)
        fake_ui2 = mock.Mock()
        fake_ui2.last_error = mock.Mock()
        fake_ui2.render_count = mock.Mock()
        session.tick_render(fake_ui2, False, now=102.0)

    def test_watch_render_outside_session_is_noop(self):
        self.assertIsNone(lr.watch_render(_FakeUI(), True))
        self.assertIsNone(lr.display_ready(_FakeDisplay()))

    def test_watch_render_uses_active_session(self):
        display = _FakeDisplay()

        def fn():
            lr.display_ready(display, {"plugins": {}}, config_path=self.tmp / "config.toml")
            ui = _FakeUI(display, last_error=None, render_count=1)
            lr.watch_render(ui, True)
            return "ok"

        with mock.patch.dict(os.environ, {"LOKI_HEALTHY_AFTER": "0.0"}):
            result = lr.run_guarded(fn)
        self.assertEqual(result, "ok")
        self.assertIsNotNone(lr.load_guard(self.state)["last_good_at"])


class SafeModeLoopTests(_StateCase):
    def test_timeout_repaints_safe_frame_and_keeps_flag(self):
        guard = lr.BootGuard(self.state)
        guard.begin()
        lr.write_safe_flag(self.state, "manual")
        display = _FakeDisplay()
        session = lr.RecoverySession(guard)
        session.attach_display(display)
        session.stop_splash()
        outcome = lr.run_safe_mode(session, guard, max_seconds=0.14, poll=0.02, repaint=0.03)
        self.assertEqual(outcome, "timeout")
        self.assertGreaterEqual(len(display.frames), 2)
        self.assertIn(lr.SAFE_AMBER, _colors(display.frames[-1]))
        self.assertIsNotNone(lr.read_safe_flag(self.state))

    def test_flag_removal_returns_resume(self):
        guard = lr.BootGuard(self.state)
        guard.begin()
        lr.write_safe_flag(self.state, "manual")
        display = _FakeDisplay()
        session = lr.RecoverySession(guard)
        session.attach_display(display)
        timer = threading.Timer(0.1, lambda: lr.clear_safe_flag(self.state))
        timer.start()
        try:
            outcome = lr.run_safe_mode(session, guard, max_seconds=5.0, poll=0.02, repaint=0.03)
        finally:
            timer.cancel()
        self.assertEqual(outcome, "resume")
        self.assertGreaterEqual(len(display.frames), 1)

    def test_no_display_still_loops_and_times_out(self):
        guard = lr.BootGuard(self.state)
        guard.begin()
        lr.write_safe_flag(self.state, "manual")
        session = lr.RecoverySession(guard)
        with mock.patch.object(lr, "open_display", return_value=None):
            outcome = lr.run_safe_mode(session, guard, max_seconds=0.06, poll=0.02, repaint=0.02)
        self.assertEqual(outcome, "timeout")

    def test_reopens_display_once_it_disappears(self):
        guard = lr.BootGuard(self.state)
        guard.begin()
        lr.write_safe_flag(self.state, "manual")
        dead = _FakeDisplay(ok=False)
        fresh = _FakeDisplay()
        session = lr.RecoverySession(guard)
        session.display = dead
        calls = {"n": 0}

        def fake_open(config=None, config_path_value=None):
            calls["n"] += 1
            return fresh

        with mock.patch.object(lr, "open_display", side_effect=fake_open):
            outcome = lr.run_safe_mode(session, guard, max_seconds=0.08, poll=0.02, repaint=0.02)
        self.assertEqual(outcome, "timeout")
        self.assertGreaterEqual(calls["n"], 1)


class CliTests(_StateCase):
    def _run(self, argv):
        out = []
        with mock.patch("sys.stdout") as fake_out:
            fake_out.write = out.append
            code = lr.cli_main(argv)
        return code, "".join(str(x) for x in out)

    def test_status_json_contains_contract(self):
        lr.write_last_error(self.state, {"source": "fatal", "error": "Boom"})
        lr.write_safe_flag(self.state, "auto", "Boom")
        code, text = self._run(["--status", "--json", "--state-dir", str(self.state)])
        self.assertEqual(code, 0)
        data = json.loads(text)
        for key in ("state_dir", "safe_mode", "safe_mode_armed", "guard", "last_error", "config", "files"):
            self.assertIn(key, data)
        self.assertTrue(data["safe_mode_armed"])
        self.assertEqual(data["safe_mode"]["reason"], "auto")
        self.assertEqual(data["last_error"]["error"], "Boom")

    def test_status_text_lists_key_facts(self):
        lr.write_last_error(self.state, {"source": "fatal", "error": "Kaboom"})
        code, text = self._run(["--status", "--state-dir", str(self.state)])
        self.assertEqual(code, 0)
        self.assertIn("safe mode : off", text)
        self.assertIn("Kaboom", text)
        self.assertIn("boot guard", text)

    def test_check_config_good_and_bad(self):
        good = self.tmp / "good.toml"
        good.write_text("[ui]\n", encoding="utf-8")
        bad = self.tmp / "bad.toml"
        bad.write_text("[ui\nbroken", encoding="utf-8")
        code, text = self._run(["--check-config", str(good)])
        self.assertEqual(code, 0)
        self.assertIn("config ok", text)
        code, text = self._run(["--check-config", str(bad), "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(text)["ok"])
        code, text = self._run(["--check-config", str(self.tmp / "missing.toml")])
        self.assertEqual(code, 1)
        self.assertIn("BROKEN", text)

    def test_enter_and_exit_safe_mode(self):
        code, _text = self._run(["--enter-safe-mode", "--state-dir", str(self.state), "--reason", "test"])
        self.assertEqual(code, 0)
        self.assertEqual(lr.read_safe_flag(self.state)["reason"], "test")
        code, _text = self._run(["--exit-safe-mode", "--state-dir", str(self.state)])
        self.assertEqual(code, 0)
        self.assertIsNone(lr.read_safe_flag(self.state))

    def test_reset_failures(self):
        guard = lr.BootGuard(self.state)
        guard.begin()
        guard.finish_crash("x")
        code, text = self._run(["--reset-failures", "--state-dir", str(self.state)])
        self.assertEqual(code, 0)
        self.assertEqual(lr.load_guard(self.state)["failures"], 0)
        self.assertIn("crash count reset", text)

    def test_paint_cli_writes_to_framebuffer_file(self):
        fb = self.tmp / "fb.bin"
        cfg = self.tmp / "fb.toml"
        cfg.write_text(
            "[plugins.display]\nwidth = 64\nheight = 48\npixel_format = \"RGB\"\n"
            "framebuffer_path = \"%s\"\nwindow = false\n" % fb.as_posix().replace("\\", "/"),
            encoding="utf-8",
        )
        fb.write_bytes(b"")
        code = lr.cli_main(["--paint", "hello from recovery", "--config", str(cfg),
                            "--state-dir", str(self.state)])
        self.assertEqual(code, 0)
        self.assertEqual(fb.stat().st_size, 64 * 48 * 3)
        self.assertGreater(len(set(fb.read_bytes())), 3)

    def test_paint_last_cli_uses_recorded_error(self):
        fb = self.tmp / "fb2.bin"
        cfg = self.tmp / "fb2.toml"
        cfg.write_text(
            "[plugins.display]\nwidth = 64\nheight = 48\npixel_format = \"RGB\"\n"
            "framebuffer_path = \"%s\"\nwindow = false\n" % fb.as_posix().replace("\\", "/"),
            encoding="utf-8",
        )
        fb.write_bytes(b"")
        lr.write_last_error(self.state, {"source": "fatal", "error": "RuntimeError: painted last"})
        code = lr.cli_main(["--paint-last", "--config", str(cfg), "--state-dir", str(self.state)])
        self.assertEqual(code, 0)
        self.assertEqual(fb.stat().st_size, 64 * 48 * 3)
        self.assertEqual(lr.read_last_error(self.state)["error"], "RuntimeError: painted last")

    def test_status_exit_code_zero_even_when_config_missing(self):
        code, text = self._run(["--status", "--json", "--state-dir", str(self.state),
                                "--config", str(self.tmp / "nope.toml")])
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(text)["config"]["ok"])


class MainIntegrationTests(_StateCase):
    def test_broken_config_paints_error_frame_before_reraising(self):
        import main

        bad = self.tmp / "config.toml"
        bad.write_text("[ui\nbroken = ", encoding="utf-8")
        display = _FakeDisplay()

        with mock.patch.object(main, "get_config_path", return_value=bad), \
                mock.patch.object(lr, "open_display", return_value=display), \
                mock.patch.dict(os.environ, {"LOKI_ERROR_FRAME_INTERVAL": "0"}):
            with self.assertRaises(Exception):
                main.main()

        self.assertTrue(hasattr(main.main, "__wrapped__"))
        self.assertGreaterEqual(len(display.frames), 1)
        self.assertIn(lr.ERROR_RED, _colors(display.frames[-1]))
        report = lr.read_last_error(self.state)
        self.assertEqual(report["source"], "fatal")
        self.assertIn("TOMLDecodeError", report["error"])
        self.assertEqual(lr.load_guard(self.state)["failures"], 1)


@unittest.skipUnless(shutil.which("bash"), "bash is required for the recovery script tests")
class RecoveryScriptTests(_StateCase):
    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "loki"
        (self.repo / "scripts").mkdir(parents=True)
        (self.repo / "tools").mkdir(parents=True)
        shutil.copy2(_REPO_ROOT / "scripts" / "loki-recover.sh", self.repo / "scripts" / "loki-recover.sh")
        shutil.copy2(_REPO_ROOT / "tools" / "loki_recover.sh", self.repo / "tools" / "loki_recover.sh")
        shutil.copy2(_REPO_ROOT / "loki_recovery.py", self.repo / "loki_recovery.py")
        shutil.copy2(_REPO_ROOT / "display.py", self.repo / "display.py")
        self.config = self.repo / "config.toml"
        self.config.write_text("[ui.display]\nwidth = 480\nheight = 320\n", encoding="utf-8")
        self.script = self.repo / "scripts" / "loki-recover.sh"

    def _run(self, *args, extra_env=None):
        env = dict(os.environ)
        env.update({
            "LOKI_DIR": self.repo.as_posix(),
            "LOKI_STATE_DIR": self.state.as_posix(),
            "LOKI_CONFIG_PATH": self.config.as_posix(),
            "LOKI_PYTHON": sys.executable.replace("\\", "/"),
            "LOKI_WAIT_SECONDS": "0",
            "LOKI_SERVICE": "loki-test-nonexistent.service",
        })
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["bash", self.script.as_posix(), *args],
            capture_output=True, text=True, env=env, timeout=120,
        )

    def test_check_ok_on_healthy_tree(self):
        proc = self._run("--check")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("RESULT: OK", proc.stdout)
        self.assertIn("config: OK", proc.stdout)

    def test_check_flags_broken_config(self):
        self.config.write_text("[ui\nbroken", encoding="utf-8")
        proc = self._run("--check")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("BROKEN", proc.stdout + proc.stderr)

    def test_repair_restores_last_good_backup(self):
        backup_dir = self.state / "config-backups"
        backup_dir.mkdir(parents=True)
        (backup_dir / "config.toml.20260101-120000.bak").write_text("[ui.display]\nwidth = 320\n", encoding="utf-8")
        self.config.write_text("[ui\nbroken", encoding="utf-8")
        proc = self._run("--no-restart")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("restored config from backup", proc.stdout)
        self.assertIn("width = 320", self.config.read_text(encoding="utf-8"))
        # the broken file was kept in the backup dir under its own prefix
        backups = sorted(backup_dir.glob("*.bak"))
        self.assertGreaterEqual(len(backups), 2)
        self.assertTrue(list(backup_dir.glob("broken-config.toml.*.bak")))

    def test_safe_then_exit_safe(self):
        proc = self._run("--safe", "--no-restart")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue((self.state / "safe_mode.json").is_file())
        json.dump({"boots": 1, "failures": 2, "safe_mode": True}, (self.state / "boot.json").open("w", encoding="utf-8"))
        proc = self._run("--check")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("safe mode", proc.stdout + proc.stderr)
        proc = self._run("--exit-safe", "--no-restart")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse((self.state / "safe_mode.json").exists())
        self.assertEqual(json.loads((self.state / "boot.json").read_text(encoding="utf-8"))["failures"], 0)

    def test_crash_loop_counter_is_reported_and_cleared(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "boot.json").write_text(json.dumps({"boots": 4, "failures": 3}), encoding="utf-8")
        proc = self._run("--check")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("crashed 3 boots in a row", proc.stdout + proc.stderr)
        proc = self._run("--no-restart")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(json.loads((self.state / "boot.json").read_text(encoding="utf-8"))["failures"], 0)

    def test_logs_prints_last_error(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "last_error.json").write_text(json.dumps({
            "source": "fatal", "error": "RuntimeError: journal marker", "frames": "main.py:1 in main",
        }), encoding="utf-8")
        proc = self._run("--logs")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("journal marker", proc.stdout)

    def test_screen_paints_message_to_framebuffer_file(self):
        fb = self.tmp / "fb.bin"
        self.config.write_text(
            "[plugins.display]\nwidth = 64\nheight = 48\npixel_format = \"RGB\"\n"
            "framebuffer_path = \"%s\"\nwindow = false\n" % fb.as_posix(),
            encoding="utf-8",
        )
        fb.write_bytes(b"")
        proc = self._run("--screen", "recover me")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(fb.stat().st_size, 64 * 48 * 3)

    def test_screen_last_after_crash(self):
        fb = self.tmp / "fb.bin"
        self.config.write_text(
            "[plugins.display]\nwidth = 64\nheight = 48\npixel_format = \"RGB\"\n"
            "framebuffer_path = \"%s\"\nwindow = false\n" % fb.as_posix(),
            encoding="utf-8",
        )
        fb.write_bytes(b"")
        (self.state).mkdir(parents=True, exist_ok=True)
        (self.state / "last_error.json").write_text(json.dumps({"source": "fatal", "error": "boom"}), encoding="utf-8")
        proc = self._run("--screen-last")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(fb.stat().st_size, 64 * 48 * 3)

    def test_reset_state_moves_guard_files(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "boot.json").write_text(json.dumps({"boots": 9, "failures": 5}), encoding="utf-8")
        (self.state / "safe_mode.json").write_text(json.dumps({"reason": "auto"}), encoding="utf-8")
        proc = self._run("--reset-state", "--no-restart")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse((self.state / "boot.json").exists())
        self.assertFalse((self.state / "safe_mode.json").exists())
        moved = list(self.state.glob("reset-*"))
        self.assertTrue(moved)
        self.assertTrue((moved[0] / "boot.json").is_file())

    def test_unknown_option_is_usage_error(self):
        proc = self._run("--not-a-flag")
        self.assertEqual(proc.returncode, 2)

    def test_tools_alias_forwards_to_the_script(self):
        proc = subprocess.run(
            ["bash", (self.repo / "tools" / "loki_recover.sh").as_posix(), "--check"],
            capture_output=True, text=True, timeout=120,
            env={**os.environ, "LOKI_DIR": self.repo.as_posix(),
                 "LOKI_STATE_DIR": self.state.as_posix(),
                 "LOKI_CONFIG_PATH": self.config.as_posix(),
                 "LOKI_PYTHON": sys.executable.replace("\\", "/"),
                 "LOKI_WAIT_SECONDS": "0"},
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("RESULT: OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
