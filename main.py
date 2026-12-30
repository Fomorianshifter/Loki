#!/usr/bin/env python3
"""Main loop for Loki.

- display init with preview-window / terminal fallback
- plugin discovery, lifecycle calls guarded against exceptions
- shared_state aggregation for /api/status and renderers
- clean shutdown on Ctrl+C
"""

import importlib.util
import logging
import sys
import time
import traceback
import os
from pathlib import Path

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("loki")

# Configurable values
PLUGINS_DIR = "plugins"
MAIN_LOOP_SLEEP = 0.0167  # seconds (60 FPS = ~16.67ms per frame for responsive UI)

def get_config_path():
    return Path(os.environ.get("LOKI_CONFIG_PATH", str(Path(__file__).with_name("config.toml"))))

def _load_plugin_from_path(py, module_name):
    """
    Load a plugin module from a file path. Returns the module object.
    Loading by path (rather than dotted import) tolerates file names that are
    not valid Python identifiers, e.g. ``display-password.py``.
    """
    spec = importlib.util.spec_from_file_location(module_name, py)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load plugin from {py}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    return mod


def discover_plugins(custom_dir=None):
    """
    Discover built-in and configured custom plugin modules by listing files.
    Returns dict name -> module instance (module object).
    """
    plugins = {}
    p = Path(PLUGINS_DIR)
    if p.exists():
        for py in p.glob("*.py"):
            name = py.stem
            if name.startswith("_"):
                continue
            try:
                mod = _load_plugin_from_path(py, f"{PLUGINS_DIR}.{name}")
                plugins[name] = mod
            except Exception:
                logger.error("Failed to import plugin module %s:\n%s", name, traceback.format_exc())
    else:
        logger.warning("Plugins directory not found: %s", PLUGINS_DIR)

    if custom_dir:
        custom_path = Path(custom_dir).expanduser()
        for py in custom_path.glob("*.py"):
            name = py.stem
            if name.startswith("_"):
                continue
            module_name = f"_loki_custom_{name}"
            try:
                mod = _load_plugin_from_path(py, module_name)
                plugins[getattr(mod, "PLUGIN_NAME", name)] = mod
            except Exception:
                logger.error("Failed to import custom plugin module %s:\n%s", name, traceback.format_exc())
    return plugins

def instantiate_plugins(modules, config=None):
    plugin_configs = (config or {}).get("plugins", {})
    instances = {}

    # modules is expected to be a dict mapping name -> module
    if isinstance(modules, dict):
        iterable = list(modules.items())
    else:
        # fallback: build (name, module) pairs for a list of modules
        iterable = []
        for m in modules or []:
            name = getattr(m, "PLUGIN_NAME", None)
            if not name:
                name = getattr(m, "__name__", None)
                if name:
                    name = name.rsplit(".", 1)[-1]
            if not name:
                name = getattr(m, "__file__", "unknown").split("/")[-1].split(".")[0]
            iterable.append((name, m))

    for name, module in iterable:
        if name in {"base", "__init__"}:
            continue
        plugin_class = getattr(module, "Plugin", None)
        if not plugin_class:
            continue
        cfg = plugin_configs.get(name, {})
        if isinstance(cfg, dict) and cfg.get("enabled") is False:
            logger.info("Plugin %s disabled in config; skipping", name)
            continue
        if name == "loki_animation":
            cfg = {"plugin": cfg, "dragon": (config or {}).get("dragon", {}), "plugins": plugin_configs}
        try:
            instances[name] = plugin_class(cfg)
        except Exception:
            logger.exception("Failed to instantiate plugin %s", name)

    return instances

def safe_call(method_name, plugin_name, plugin_obj, *args, **kwargs):
    """
    Call plugin method safely and log exceptions.
    """
    method = getattr(plugin_obj, method_name, None)
    if not callable(method):
        return None
    try:
        return method(*args, **kwargs)
    except Exception:
        logger.error("Plugin %s.%s failed:\n%s", plugin_name, method_name, traceback.format_exc())
        return None

class DisplayFallback:
    """
    Minimal fallback display object used when framebuffer cannot be opened.
    Renderers should detect absence of fb and use terminal or no-op.
    """
    def __init__(self):
        self.mode = "terminal"
    def write(self, *args, **kwargs):
        # no-op or simple print
        pass
    def close(self):
        pass

def _display_config(config):
    """Merge the display sections of the config into one flat dict."""
    merged = {}
    if not isinstance(config, dict):
        return merged
    ui = config.get("ui")
    plugins_section = config.get("plugins")
    for section in (
        config.get("display"),
        ui.get("display") if isinstance(ui, dict) else None,
        plugins_section.get("display") if isinstance(plugins_section, dict) else None,
    ):
        if isinstance(section, dict):
            merged.update(section)
    return merged


def init_display(config):
    """
    Try to open framebuffer device from config or default. On failure, return fallback.
    """
    display_config = _display_config(config)
    fb_dev = display_config.get("framebuffer_path") or display_config.get("device", "/dev/fb1")
    try:
        # Import lazily so the configuration UI and non-display plugins still
        # work on headless installations where Pillow is not installed.
        from display import init_display as create_display

        _display = create_display(display_config)
        if getattr(_display, "fb", None) is not None:
            logger.info(
                "Opened framebuffer device %s",
                getattr(_display, "framebuffer_path", None) or fb_dev,
            )
        elif getattr(_display, "available", False):
            logger.info("Framebuffer %s unavailable; showing output in preview window", fb_dev)
        else:
            logger.warning(
                "Framebuffer device %s not found; falling back to terminal display", fb_dev
            )
        return _display
    except PermissionError:
        logger.warning("Permission denied opening framebuffer %s; falling back to terminal display", fb_dev)
        return DisplayFallback()
    except FileNotFoundError:
        logger.warning("Framebuffer device %s not found; falling back to terminal display", fb_dev)
        return DisplayFallback()
    except Exception:
        logger.error("Unexpected error opening framebuffer %s:\n%s", fb_dev, traceback.format_exc())
        return DisplayFallback()
class LokiContext:
    """Runtime handed to every plugin's `on_start`.

    Gives plugins access to the single shared display/UI compositor so their
    output actually lands on screen instead of each plugin inventing its own
    window (or silently doing nothing because it only knew pwnagotchi's UI).
    """

    def __init__(self, config, shared_state, display, ui):
        self.config = config
        self.shared_state = shared_state
        self.display = display
        self.ui = ui

    def register_renderer(self, name, fn, priority=50):
        if self.ui is not None:
            self.ui.register_renderer(name, fn, priority=priority)

    def unregister_renderer(self, name):
        if self.ui is not None:
            self.ui.unregister_renderer(name)


def _system_stats():
    """Best-effort CPU temp/load and RAM for the dashboard (Linux; None elsewhere)."""
    stats = {"cpu_temp": None, "cpu_load": None, "ram": None, "ram_pct": None}
    try:
        load = os.getloadavg()[0]
        stats["cpu_load"] = round(100.0 * load / max(1, os.cpu_count() or 1), 1)
    except (OSError, AttributeError):
        pass
    try:
        with open("/sys/class/thermal/thermal_zone0/temp", encoding="ascii") as handle:
            stats["cpu_temp"] = round(int(handle.read().strip()) / 1000.0, 1)
    except (OSError, ValueError):
        pass
    try:
        meminfo = {}
        with open("/proc/meminfo", encoding="ascii") as handle:
            for line in handle:
                key, _, rest = line.partition(":")
                meminfo[key] = rest.split()[0]
        total = int(meminfo["MemTotal"])
        available = int(meminfo["MemAvailable"])
        used = total - available
        stats["ram"] = f"{used / 1024:.0f} / {total / 1024:.0f} MB"
        stats["ram_pct"] = round(100.0 * used / total, 1)
    except (OSError, KeyError, ValueError, IndexError):
        pass
    return stats


def main():
    import tomllib

    config_file = get_config_path()
    with config_file.open("rb") as config_stream:
        config = tomllib.load(config_stream)

    shared_state = {}
    web_ui = None
    web_config = config.get("ui", {}).get("web", {})
    if web_config.get("enabled", False):
        try:
            from web_ui import ConfigWebUI
            web_ui = ConfigWebUI(
                config_file,
                shared_state=shared_state,
                host=web_config.get("address") or "127.0.0.1",
                port=web_config.get("port", 8080),
            )
            if hasattr(web_ui, "start"):
                web_ui.start()
            logger.info("Web UI started on http://%s:%d", web_ui.host, web_ui.port)
        except Exception:
            logger.exception("Failed to start Web UI")

    custom_plugins_dir = config.get("main", {}).get("custom_plugins", "/opt/loki/custom_plugins")
    wordlist_path = config.get("main", {}).get("wordlist", "/opt/loki/wordlist.txt")

    logger.info("Using plugin directory: %s", custom_plugins_dir)
    logger.info("Using wordlist for checks: %s", wordlist_path)

    # Discover and import plugin modules
    try:
        modules = discover_plugins(custom_dir=custom_plugins_dir)
    except Exception:
        logger.exception("Failed to discover plugins")
        modules = {}

    logger.info("Discovered plugin modules: %s", list(modules.keys()))

    # Instantiate plugin objects with per-plugin config
    plugins = instantiate_plugins(modules, config)

    themes_plugin = plugins.get("themes")
    if web_ui is not None and themes_plugin is not None and callable(getattr(themes_plugin, "switch", None)):
        web_ui.set_theme_switcher(themes_plugin.switch)

    # Initialize display (safe) and one shared UI compositor for all plugins.
    display = init_display(config)
    try:
        from loki_ui import LokiUI

        ui = LokiUI(display, config=config)
    except Exception:
        logger.exception("Failed to create shared UI compositor")
        ui = None
    if web_ui is not None and ui is not None:
        web_ui.set_screen_source(ui)
    context = LokiContext(config, shared_state, display, ui)

    # Call on_start for each plugin (safe); plugins draw through the shared UI.
    for name, plugin in plugins.items():
        logger.info("Starting plugin %s", name)
        safe_call("on_start", name, plugin, context)

    # Main loop: aggregate plugin states and call on_tick.
    # Reuse the same shared_state dict the web UI holds a reference to so
    # /api/status always sees live data.
    try:
        logger.info("Entering main loop (60 FPS)")
        while True:
            # Build shared_state from plugin instances that expose .state
            shared_state.clear()
            shared_state["system"] = _system_stats()
            shared_state["plugins"] = [
                {"name": name, "status": "active"} for name in plugins
            ]
            for name, plugin in plugins.items():
                # If plugin has a 'state' attribute, include it
                try:
                    st = getattr(plugin, "state", None)
                    if st is not None:
                        shared_state[name] = st
                except Exception:
                    logger.debug("Reading state from plugin %s failed", name)

            # Call on_tick for each plugin with shared_state
            for name, plugin in plugins.items():
                safe_call("on_tick", name, plugin, shared_state)

            if ui is not None:
                # Render one composited frame (highest-priority renderer +
                # widgets + status bar) into the shared display.
                try:
                    ui.render()
                    shared_state["ui"] = ui.state
                except Exception:
                    logger.exception("Shared UI render failed")

            # Sleep a short while; keep this outside plugin calls
            time.sleep(MAIN_LOOP_SLEEP)
    except KeyboardInterrupt:
        logger.info("Shutdown requested by user (KeyboardInterrupt)")
    except Exception:
        logger.error("Unhandled exception in main loop:\n%s", traceback.format_exc())
    finally:
        # Call on_stop for each plugin
        logger.info("Stopping plugins")
        for name, plugin in plugins.items():
            safe_call("on_stop", name, plugin)
        # Close display if it has close method or is a file
        if ui is not None:
            try:
                ui.close()
            except Exception:
                logger.debug("Error closing UI: %s", traceback.format_exc())
        try:
            if hasattr(display, "close"):
                display.close()
        except Exception:
            logger.debug("Error closing display: %s", traceback.format_exc())
        if web_ui:
            web_ui.stop()
        logger.info("Shutdown complete")

if __name__ == "__main__":
    main()
