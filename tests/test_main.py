import tempfile
import threading
import time
import types
import unittest
import os
import sys
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parent.parent

if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import main
from dragon.state import DragonState
from plugins.loki_animation import LokiAnimationPlugin


class _DummyPlugin:
    def __init__(self, config=None):
        self.config = config or {}


class PluginLoaderTests(unittest.TestCase):
    def test_list_module_names_are_normalized(self):
        module = types.SimpleNamespace(Plugin=_DummyPlugin, __name__="plugins.a2c_brain")
        named_module = types.SimpleNamespace(
            Plugin=_DummyPlugin, __name__="plugins.other", PLUGIN_NAME="custom_name"
        )

        instances = main.instantiate_plugins(
            [module, named_module],
            {"plugins": {"a2c_brain": {"value": 1}, "custom_name": {"value": 2}}},
        )

        self.assertEqual(set(instances), {"a2c_brain", "custom_name"})
        self.assertEqual(instances["a2c_brain"].config, {"value": 1})
        self.assertEqual(instances["custom_name"].config, {"value": 2})

    def test_discover_plugins_loads_custom_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin_path = Path(directory) / "custom_plugin.py"
            plugin_path.write_text(
                "PLUGIN_NAME = 'custom_named_plugin'\n"
                "class Plugin:\n"
                "    pass\n"
            )
            modules = main.discover_plugins(directory)

        self.assertIn("custom_named_plugin", modules)
        self.assertTrue(hasattr(modules["custom_named_plugin"], "Plugin"))

    def test_discover_plugins_handles_hyphenated_filenames(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin_path = Path(directory) / "display-password.py"
            plugin_path.write_text(
                "class Plugin:\n"
                "    pass\n"
            )
            with mock.patch.object(main, "PLUGINS_DIR", directory):
                modules = main.discover_plugins()

        self.assertIn("display-password", modules)
        self.assertTrue(hasattr(modules["display-password"], "Plugin"))

    def _run_main_with_web_config(self, config_text):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text(config_text)
            fake_ui = mock.Mock()
            with (
                mock.patch.dict(os.environ, {"PORT": "", "HOST": ""}),
                mock.patch.object(main, "get_config_path", return_value=config_path),
                mock.patch("web_ui.ConfigWebUI", return_value=fake_ui) as web_ui_class,
                mock.patch.object(main, "discover_plugins", return_value={}),
                mock.patch.object(main, "init_display", return_value=mock.Mock()),
                mock.patch.object(main.time, "sleep", side_effect=KeyboardInterrupt),
            ):
                main.main()
        return web_ui_class.call_args

    def test_web_server_uses_configured_address(self):
        call = self._run_main_with_web_config(
            '[ui.web]\nenabled = true\naddress = "10.0.0.3"\nport = 9000\n'
        )
        self.assertEqual(call.kwargs["host"], "10.0.0.3")
        self.assertEqual(call.kwargs["port"], 9000)

    def test_web_server_empty_address_uses_loopback_default(self):
        call = self._run_main_with_web_config(
            '[ui.web]\nenabled = true\naddress = ""\nport = 9000\n'
        )
        self.assertEqual(call.kwargs["host"], "127.0.0.1")

    def test_web_server_binding_prefers_port_and_host_environment(self):
        config = {"address": "0.0.0.0", "port": 8082}
        host, port = main.web_ui_binding(
            config, environ={"PORT": "54123", "HOST": "127.0.0.1"}
        )
        self.assertEqual((host, port), ("127.0.0.1", 54123))

    def test_web_server_binding_ignores_invalid_environment_values(self):
        config = {"address": "0.0.0.0", "port": 8082}
        for environ in (
            {"PORT": "not-a-port"},
            {"PORT": "70000"},
            {"PORT": "0"},
            {"HOST": "8.8.8.8"},
            {"HOST": "example.com", "PORT": "-5"},
        ):
            with self.subTest(environ=environ):
                self.assertEqual(
                    main.web_ui_binding(config, environ=environ),
                    ("0.0.0.0", 8082),
                )

    def test_main_honors_preview_port_and_host_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text(
                '[ui.web]\nenabled = true\naddress = "0.0.0.0"\nport = 8082\n'
            )
            fake_ui = mock.Mock()
            with (
                mock.patch.dict(os.environ, {"PORT": "54123", "HOST": "127.0.0.1"}),
                mock.patch.object(main, "get_config_path", return_value=config_path),
                mock.patch("web_ui.ConfigWebUI", return_value=fake_ui) as web_ui_class,
                mock.patch.object(main, "discover_plugins", return_value={}),
                mock.patch.object(main, "init_display", return_value=mock.Mock()),
                mock.patch.object(main.time, "sleep", side_effect=KeyboardInterrupt),
            ):
                main.main()

        self.assertEqual(web_ui_class.call_args.kwargs["host"], "127.0.0.1")
        self.assertEqual(web_ui_class.call_args.kwargs["port"], 54123)

    def test_interaction_saves_in_mutation_order(self):
        class BlockingStore:
            def __init__(self):
                self.first_save_started = threading.Event()
                self.release_first_save = threading.Event()
                self.snapshots = []

            def save(self, state):
                if not self.first_save_started.is_set():
                    self.first_save_started.set()
                    self.release_first_save.wait(timeout=2)
                self.snapshots.append(state.interactions)

        plugin = LokiAnimationPlugin({})
        plugin._state = DragonState(last_updated=time.time())
        store = BlockingStore()
        plugin._store = store
        first = threading.Thread(target=plugin.interact, args=("care",))
        second_started = threading.Event()

        def second_interaction():
            second_started.set()
            plugin.interact("talk")

        first.start()
        self.assertTrue(store.first_save_started.wait(timeout=2))
        second = threading.Thread(target=second_interaction)
        second.start()
        self.assertTrue(second_started.wait(timeout=2))
        try:
            time.sleep(0.05)
            self.assertEqual(plugin._state.interactions, 1)
        finally:
            store.release_first_save.set()
            first.join(timeout=2)
            second.join(timeout=2)

        self.assertEqual(store.snapshots, [1, 2])

    def test_loki_animation_plugin_starts_renders_and_stops_headlessly(self):
        rendered = threading.Event()
        plugin = LokiAnimationPlugin(
            {
                "plugin": {"enabled": True},
                "dragon": {
                    "enabled": True,
                    "persist": False,
                    "animation": {"width": 96, "height": 64, "fps": 30},
                },
            }
        )

        with (
            mock.patch("plugins.loki_animation._get_display", return_value=None),
            mock.patch(
                "dragon.animation.DragonAnimator.render",
                side_effect=lambda *_args: rendered.set(),
            ),
        ):
            plugin.on_start(None)
            try:
                self.assertTrue(rendered.wait(timeout=2))
                self.assertEqual(plugin.state["stage"], "egg")
                self.assertIsNotNone(plugin.interact("talk"))
                self.assertEqual(plugin.state["interactions"], 1)
            finally:
                thread = plugin._thread
                plugin.on_stop()

        self.assertIsNotNone(thread)
        self.assertFalse(thread.is_alive())

    def test_discover_plugins_works_outside_repo_root(self):
        previous = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            try:
                os.chdir(directory)
                modules = main.discover_plugins()
            finally:
                os.chdir(previous)

        self.assertIn("loki_animation", modules)
        self.assertTrue(hasattr(modules["loki_animation"], "Plugin"))


class WebStatePublishTests(unittest.TestCase):
    def test_dragon_snapshot_includes_hunger_and_xp_next(self):
        plugin = LokiAnimationPlugin({})
        plugin._state = DragonState(xp=0, hunger=20, last_updated=time.time())
        snapshot = plugin.state
        self.assertEqual(snapshot["hunger"], 20)
        self.assertEqual(snapshot["xp_next"], 5)
        self.assertIn("water", snapshot)
        self.assertEqual(snapshot["interactions"], 0)

    def test_publish_web_state_exposes_handler_plugins_and_logs(self):
        plugin = LokiAnimationPlugin({})
        plugin._state = DragonState(xp=0, hunger=20, last_updated=time.time())
        plugin._store = None
        buffer = main.RingBufferLogHandler()
        buffer.setFormatter(main.logging.Formatter("%(message)s"))
        record = main.logging.LogRecord("loki", main.logging.INFO, __file__, 1, "hello loki", (), None)
        buffer.emit(record)

        shared = {}
        plugins = {"loki_animation": plugin, "display-password": object()}
        main.publish_web_state(shared, plugins, buffer)

        self.assertEqual(shared["dragon"]["hunger"], 20)
        self.assertEqual(
            shared["plugins"],
            [
                {"name": "loki_animation", "status": "active"},
                {"name": "display-password", "status": "active"},
            ],
        )
        self.assertEqual(shared["logs"], ["hello loki"])
        result = shared["interact_handler"]("feed")
        self.assertIsNotNone(result)
        self.assertEqual(result["interactions"], 1)
        self.assertIn("fed Loki", result["message"])
        self.assertLess(result["hunger"], 20)

    def test_interact_handler_returns_none_before_start(self):
        plugin = LokiAnimationPlugin({})
        handler = main.make_interact_handler(plugin)
        self.assertIsNone(handler("talk"))
    def test_loki_animation_plugin_draws_via_available_window_display(self):
        drawn = threading.Event()

        class _WindowDisplay:
            fb = None
            available = True

            def draw_frame(self, image):
                drawn.set()
                return True

            def close(self):
                pass

        plugin = LokiAnimationPlugin(
            {
                "plugin": {"enabled": True},
                "dragon": {
                    "enabled": True,
                    "persist": False,
                    "animation": {"width": 96, "height": 64, "fps": 30},
                },
            }
        )

        with mock.patch("display.init_display", return_value=_WindowDisplay()):
            plugin.on_start(None)
            try:
                self.assertTrue(drawn.wait(timeout=2))
            finally:
                plugin.on_stop()

    def test_display_config_merges_plugin_and_ui_sections(self):
        merged = main._display_config(
            {
                "ui": {"display": {"width": 480, "height": 320}},
                "plugins": {
                    "display": {"pixel_format": "RGB565", "window": True}
                },
            }
        )
        self.assertEqual(
            merged,
            {
                "width": 480,
                "height": 320,
                "pixel_format": "RGB565",
                "window": True,
            },
        )


class SharedUIRuntimeTests(unittest.TestCase):
    def test_main_passes_context_with_shared_ui_and_renders_frames(self):
        seen = {}

        class _RecordingPlugin:
            def __init__(self, config=None):
                self.config = config

            def on_start(self, loki):
                seen["loki"] = loki

            def on_tick(self, state):
                seen["state"] = state

        module = types.SimpleNamespace(Plugin=_RecordingPlugin, __name__="plugins.demo")
        fake_ui = mock.Mock()
        fake_ui.state = {"rendered": 1, "renderers": [], "status": ""}
        fake_ui.render = mock.Mock(return_value=True)
        fake_display = mock.Mock()
        fake_display.available = True

        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text("[plugins.demo]\nenabled = true\n")
            with (
                mock.patch.object(main, "get_config_path", return_value=config_path),
                mock.patch.object(main, "discover_plugins", return_value={"demo": module}),
                mock.patch.object(main, "init_display", return_value=fake_display),
                mock.patch("loki_ui.LokiUI", return_value=fake_ui),
                mock.patch.object(main.time, "sleep", side_effect=KeyboardInterrupt),
            ):
                main.main()

        self.assertIsInstance(seen["loki"], main.LokiContext)
        self.assertIs(seen["loki"].ui, fake_ui)
        self.assertIs(seen["loki"].display, fake_display)
        self.assertIn("ui", seen["state"])
        fake_ui.render.assert_called()
        fake_ui.close.assert_called_once()

    def test_loki_animation_publishes_frames_to_shared_ui_without_new_display(self):
        from loki_ui import LokiUI

        class _WindowDisplay:
            fb = object()
            available = True

            def __init__(self):
                self.frames = []

            def draw_frame(self, image):
                self.frames.append(image)
                return True

            def close(self):
                pass

        display = _WindowDisplay()
        ui = LokiUI(display, width=96, height=64, fps=100)
        context = main.LokiContext({}, {}, display, ui)
        plugin = LokiAnimationPlugin(
            {
                "plugin": {"enabled": True},
                "dragon": {
                    "enabled": True,
                    "persist": False,
                    "animation": {"width": 96, "height": 64, "fps": 30},
                },
            }
        )

        with mock.patch("plugins.loki_animation._get_display") as own_display:
            plugin.on_start(context)
            try:
                self.assertIn("loki_animation", ui._renderers)
                own_display.assert_not_called()
                deadline = time.monotonic() + 2
                image = None
                while time.monotonic() < deadline:
                    image = plugin._ui_frame(96, 64)
                    if image is not None:
                        break
                    time.sleep(0.01)
                self.assertIsNotNone(image)
                self.assertTrue(ui.render(now=1.0, force=True))
                self.assertEqual(len(display.frames), 1)
            finally:
                plugin.on_stop()

        self.assertNotIn("loki_animation", ui._renderers)

    def test_loki_context_register_renderer_forwards_or_noops(self):
        ui = mock.Mock()
        context = main.LokiContext({}, {}, None, ui)
        context.register_renderer("demo", lambda w, h: None, priority=7)
        ui.register_renderer.assert_called_once()
        args, kwargs = ui.register_renderer.call_args
        self.assertEqual(args[0], "demo")
        self.assertEqual(kwargs["priority"], 7)
        context.unregister_renderer("demo")
        ui.unregister_renderer.assert_called_once_with("demo")

        empty = main.LokiContext({}, {}, None, None)
        empty.register_renderer("demo", lambda w, h: None)
        empty.unregister_renderer("demo")


if __name__ == "__main__":
    unittest.main()
