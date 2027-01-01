"""White-screen fixes: sudo/system-python launch, Pillow-free raw frames."""

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import display as display_module
import loki_recovery as lr
import loki_ui
import main


class RawFrameFallbackTests(unittest.TestCase):
    def setUp(self):
        self._saved = (lr.Image, lr.ImageDraw, lr.ImageFont)
        lr.Image = None
        lr.ImageDraw = None
        lr.ImageFont = None
        self.addCleanup(self._restore)

    def _restore(self):
        lr.Image, lr.ImageDraw, lr.ImageFont = self._saved

    def test_builders_return_raw_frames_without_pillow(self):
        boot = lr.build_boot_frame(1.0)
        err = lr.build_error_frame("LOKI CRASHED", "No module named PIL", "main.py:1",
                                   {"when": "now", "repo": "/opt/loki", "pillow": False,
                                    "interpreter": "/usr/bin/python3"})
        safe = lr.build_safe_frame({"failures": 1, "max_failures": 3, "config_ok": True,
                                    "config_path": "/opt/loki/config.toml"})
        for frame in (boot, err, safe):
            self.assertIsInstance(frame, lr.RawFrame)
            self.assertEqual(frame.size, (480, 320))
            self.assertEqual(len(frame.rgb), 480 * 320 * 3)
            self.assertTrue(any(byte not in (0, 14, 10, 12, 6, 8, 18) for byte in frame.rgb[:12000]))
        self.assertNotEqual(lr.build_boot_frame(0.0).rgb, lr.build_boot_frame(4.0).rgb)

    def test_raw_error_frame_has_red_header_and_body_text(self):
        err = lr.build_error_frame("LOKI CRASHED", "boom", "f.py:1", {"pillow": False})
        top = err.rgb[: 480 * 12 * 3]
        reds = sum(1 for i in range(0, len(top), 3) if top[i] > 150 and top[i + 1] < 80)
        self.assertGreater(reds, 200)
        self.assertNotEqual(len(set(err.rgb[480 * 40 * 3:])), 0)

    def test_raw_frame_paints_through_draw_raw_rgb(self):
        class RawDisplay:
            def __init__(self):
                self.calls = []

            def draw_raw_rgb(self, rgb, width, height):
                self.calls.append((len(rgb), width, height))
                return True

        disp = RawDisplay()
        frame = lr.build_error_frame("X", "boom", "", {})
        self.assertTrue(lr.paint_frame(disp, frame))
        self.assertEqual(disp.calls, [(480 * 320 * 3, 480, 320)])

    def test_session_paint_writes_raw_frame_to_real_rgb565_framebuffer(self):
        with tempfile.TemporaryDirectory() as tmp:
            fb_path = Path(tmp) / "fb.bin"
            fb_path.write_bytes(b"")
            disp = display_module.LokiDisplay(width=32, height=24, pixel_format="RGB565",
                                              framebuffer_path=str(fb_path), window=False)
            frame = lr.RawFrame(32, 24, bytearray([255, 0, 0]) * (32 * 24))
            self.assertTrue(lr.paint_frame(disp, frame))
            disp.close()
            data = fb_path.read_bytes()
            self.assertTrue(data)
            self.assertNotEqual(set(data[:64]), {0})


class DisplayRawRgbTests(unittest.TestCase):
    def _display(self, fmt, bpp_test=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "fb.bin"
        path.write_bytes(b"")
        disp = display_module.LokiDisplay(width=2, height=2, pixel_format=fmt,
                                          framebuffer_path=str(path), window=False)
        return disp, path

    def test_rgb565_raw_rgb_packing(self):
        disp, path = self._display("RGB565")
        # red, green, blue, white
        rgb = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 255])
        self.assertTrue(disp.draw_raw_rgb(rgb, 2, 2))
        disp.close()
        data = path.read_bytes()
        self.assertEqual(len(data), 8)
        self.assertEqual(data[0:2], bytes([0x00, 0xF8]))
        self.assertEqual(data[2:4], bytes([0xE0, 0x07]))
        self.assertEqual(data[4:6], bytes([0x1F, 0x00]))
        self.assertEqual(data[6:8], bytes([0xFF, 0xFF]))

    def test_bgra_and_rgb_raw_packing(self):
        disp, path = self._display("BGRA")
        self.assertTrue(disp.draw_raw_rgb(bytes([10, 20, 30]), 1, 1))
        disp.close()
        self.assertEqual(path.read_bytes()[:4], bytes([30, 20, 10, 255]))
        disp, path = self._display("RGB")
        self.assertTrue(disp.draw_raw_rgb(bytes([1, 2, 3, 4, 5, 6]), 2, 1))
        disp.close()
        self.assertEqual(path.read_bytes()[:6], bytes([1, 2, 3, 4, 5, 6]))

    def test_draw_raw_rgb_without_framebuffer_is_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nope"
            disp = display_module.LokiDisplay(width=2, height=2, framebuffer_path=str(missing), window=False)
            self.assertFalse(disp.draw_raw_rgb(b"\x00" * 12, 2, 2))


class LaunchEnvironmentTests(unittest.TestCase):
    def _fake_repo(self, root):
        if os.name == "nt":
            venv = Path(root) / ".venv" / "Scripts" / "python.exe"
        else:
            venv = Path(root) / ".venv" / "bin" / "python3"
        venv.parent.mkdir(parents=True, exist_ok=True)
        venv.write_text("#!/bin/sh\n", encoding="utf-8")
        return venv

    def test_project_venv_python_found_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(main.project_venv_python(tmp))
            venv = self._fake_repo(tmp)
            self.assertEqual(main.project_venv_python(tmp), venv)

    def test_reexecs_into_venv_when_current_python_lacks_pillow(self):
        with tempfile.TemporaryDirectory() as tmp:
            venv = self._fake_repo(tmp)
            env = {}
            calls = []

            def fake_execve(path, argv, environment):
                calls.append((path, list(argv), dict(environment)))

            info = main.prepare_launch_environment(
                argv=["main.py"], env=env, executable="python",
                repo=tmp,
                has_pillow=lambda exe: exe is not None and str(exe) != "python",
                execve=fake_execve,
            )
            self.assertTrue(info["reexeced"])
            self.assertEqual(len(calls), 1)
            path, argv, child_env = calls[0]
            self.assertEqual(path, str(venv))
            self.assertEqual(argv[0], str(venv))
            self.assertIn("main.py", argv)
            self.assertEqual(child_env["LOKI_REEXEC"], "1")
            self.assertEqual(child_env["LOKI_LAUNCH_PYTHON"], "python")
            self.assertEqual(child_env["VIRTUAL_ENV"], str(venv.parent.parent))

    def test_no_reexec_when_pillow_present_or_already_reexeced(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._fake_repo(tmp)
            calls = []
            plain = main.prepare_launch_environment(
                argv=["main.py"], env={}, executable="python", repo=tmp,
                has_pillow=lambda exe: True, execve=lambda *a: calls.append(a),
            )
            self.assertFalse(plain["reexeced"])
            loop = main.prepare_launch_environment(
                argv=["main.py"], env={"LOKI_REEXEC": "1"}, executable="python", repo=tmp,
                has_pillow=lambda exe: exe is None and False, execve=lambda *a: calls.append(a),
            )
            self.assertFalse(loop["reexeced"])
            self.assertEqual(calls, [])

    def test_no_reexec_when_venv_also_lacks_pillow(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._fake_repo(tmp)
            calls = []
            info = main.prepare_launch_environment(
                argv=["main.py"], env={}, executable="python", repo=tmp,
                has_pillow=lambda exe: False, execve=lambda *a: calls.append(a),
            )
            self.assertFalse(info["reexeced"])
            self.assertEqual(calls, [])

    def test_sudo_redirects_root_home_to_invoking_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"SUDO_USER": "loki", "SUDO_UID": "1000", "SUDO_GID": "1000", "HOME": "/root"}
            with mock.patch.object(main.os, "name", "posix"), \
                    mock.patch.object(main.os, "geteuid", lambda: 0, create=True):
                info = main.prepare_launch_environment(
                    argv=["main.py"], env=env, executable="python", repo=tmp,
                    has_pillow=lambda exe: True, execve=lambda *a: None,
                )
            self.assertTrue(info["sudo_home_redirected"])
            self.assertEqual(env["HOME"], "/home/loki")
            self.assertEqual(env["LOKI_SUDO_UID"], "1000")
            self.assertEqual(env["LOKI_SUDO_GID"], "1000")

    def test_sudo_keeps_explicit_state_dir_and_user_home(self):
        env = {"SUDO_USER": "loki", "HOME": "/home/loki", "LOKI_STATE_DIR": "/tmp/state"}
        with mock.patch.object(main.os, "name", "posix"), \
                mock.patch.object(main.os, "geteuid", lambda: 0, create=True):
            info = main.prepare_launch_environment(
                argv=["main.py"], env=env, executable="python",
                has_pillow=lambda exe: True, execve=lambda *a: None,
            )
        self.assertFalse(info["sudo_home_redirected"])
        self.assertEqual(env["HOME"], "/home/loki")

    def test_main_with_missing_pillow_raises_instead_of_looping_silently(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.toml"
            cfg.write_text("[ui.web]\nenabled = false\n", encoding="utf-8")
            fake_display = mock.Mock()
            with (
                mock.patch.object(main, "get_config_path", return_value=cfg),
                mock.patch.object(main, "init_display", return_value=fake_display),
                mock.patch.object(main.loki_recovery, "display_ready"),
                mock.patch.object(main.loki_recovery, "run_guarded", lambda fn, *a, **k: fn(*a, **k)),
                mock.patch("main.importlib.util.find_spec", return_value=None),
                mock.patch.object(main, "discover_plugins", return_value={}),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    main.main.__wrapped__()
            self.assertIn("Pillow", str(ctx.exception))
            self.assertIn(".venv", str(ctx.exception))

    def test_lokiui_render_reports_missing_pillow_in_last_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            fb = Path(tmp) / "fb.bin"
            fb.write_bytes(b"")
            disp = display_module.LokiDisplay(width=64, height=48, pixel_format="RGB",
                                              framebuffer_path=str(fb), window=False)
            ui = loki_ui.LokiUI(disp, width=64, height=48, fps=60)
            with mock.patch.object(loki_ui, "Image", None):
                self.assertFalse(ui.render(force=True))
            self.assertIn("Pillow", ui.last_error or "")
            disp.close()

    def test_chown_state_dir_is_noop_for_non_root(self):
        if os.name == "nt" or not hasattr(os, "geteuid"):
            self.skipTest("POSIX only")
        self.assertEqual(lr.chown_state_dir("/nonexistent", {"LOKI_SUDO_UID": "1000"}), 0)


class DiagnoseLaunchTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location(
            "diagnose_white_launch", _REPO_ROOT / "tools" / "diagnose_white.py")
        self.dw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.dw)

    def test_sudo_root_home_warns_with_fix(self):
        checks = []
        self.dw._check_launch(checks, _REPO_ROOT, {"SUDO_USER": "loki", "HOME": "/root"})
        self.assertEqual(checks[0]["level"], self.dw.WARN)
        self.assertIn("sudo", checks[0]["title"].lower())

    def test_plain_launch_passes(self):
        checks = []
        self.dw._check_launch(checks, _REPO_ROOT, {"HOME": "/home/loki"})
        self.assertEqual(checks[0]["level"], self.dw.PASS)

    def test_find_venv_python(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(self.dw._find_venv_python(tmp))
            venv = Path(tmp) / ".venv"
            rel = "Scripts/python.exe" if os.name == "nt" else "bin/python3"
            target = venv / rel
            target.parent.mkdir(parents=True)
            target.write_text("x", encoding="utf-8")
            self.assertEqual(self.dw._find_venv_python(tmp), target)


if __name__ == "__main__":
    unittest.main()
