#!/usr/bin/env python3
"""Main loop for Loki.

- display init with preview-window / terminal fallback
- plugin discovery, lifecycle calls guarded against exceptions
- shared_state aggregation for /api/status and renderers
- clean shutdown on Ctrl+C
"""

import collections
import importlib.util
import logging
import socket
import sys
import threading
import time
import traceback
import os
import subprocess
from pathlib import Path

import loki_recovery

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("loki")

# Configurable values
PLUGINS_DIR = "plugins"
MAIN_LOOP_SLEEP = 0.0167  # seconds (60 FPS = ~16.67ms per frame for responsive UI)

LOG_BUFFER_SIZE = 50
PLUGIN_LOAD_ERRORS: dict[str, str] = {}
_INTERACTION_MESSAGES = {
    "feed": "fed Loki",
    "play": "played with Loki",
    "care": "cared for Loki",
    "talk": "talked to Loki",
    "rest": "let Loki rest",
}


class RingBufferLogHandler(logging.Handler):
    """Keep the most recent formatted log lines for the web dashboard."""

    def __init__(self, maxlen=LOG_BUFFER_SIZE):
        super().__init__()
        self.records = collections.deque(maxlen=maxlen)
        self._buffer_lock = threading.Lock()

    def emit(self, record):
        try:
            line = self.format(record)
        except Exception:
            line = record.getMessage()
        with self._buffer_lock:
            self.records.append(line)

    def snapshot(self):
        with self._buffer_lock:
            return list(self.records)


_log_buffer = None


def install_log_buffer():
    """Attach one ring-buffer handler to the root logger and return it."""
    global _log_buffer
    if _log_buffer is None:
        handler = RingBufferLogHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logging.getLogger().addHandler(handler)
        _log_buffer = handler
    return _log_buffer


def dragon_snapshot(plugin):
    """Return the dragon plugin's JSON-serialisable state, or None."""
    if plugin is None:
        return None
    try:
        snapshot = getattr(plugin, "state", None)
    except Exception:
        logger.debug("Reading dragon state failed", exc_info=True)
        return None
    return snapshot if isinstance(snapshot, dict) else None


def make_interact_handler(plugin):
    """Build a thread-safe callback that runs a companion interaction.

    The callback returns the updated dragon snapshot plus the interaction
    result and a short feedback message, or None when the dragon is not
    ready yet.
    """
    def interact_handler(kind):
        before = dragon_snapshot(plugin) or {}
        result = plugin.interact(kind)
        if result is None:
            return None
        after = dragon_snapshot(plugin) or {}
        payload = dict(after)
        try:
            gained = int(after.get("xp", 0)) - int(before.get("xp", 0))
        except (TypeError, ValueError):
            gained = 0
        action = _INTERACTION_MESSAGES.get(kind, kind)
        payload["kind"] = kind
        payload["result"] = result
        payload["xp_gained"] = gained
        payload["message"] = f"+{gained} XP \u2014 {action}!"
        return payload

    return interact_handler


def plugin_screen_lines(plugins, modules=None):
    """Short lines naming the plugins that are running, plus ones that failed."""
    running = sorted(plugins)
    lines = []
    if running:
        lines.append("Plugins: " + ", ".join(running))
    else:
        lines.append("Plugins: none running")
    for name in sorted(PLUGIN_LOAD_ERRORS):
        if name not in plugins:
            lines.append(f"{name}: not loaded")
    return lines[:3]


def plugin_status_list(plugins):
    """Describe loaded plugins for the dashboard as {name, status} entries."""
    entries = []
    for name, plugin in plugins.items():
        status = "active"
        if name == "loki_animation" and dragon_snapshot(plugin) is None:
            status = "idle"
        entries.append({"name": name, "status": status})
    return entries


def publish_web_state(shared_state, plugins, log_buffer=None):
    """Expose dragon status, the interaction handler, plugins, and logs."""
    dragon_plugin = plugins.get("loki_animation")
    if dragon_plugin is not None and callable(getattr(dragon_plugin, "interact", None)):
        shared_state["interact_handler"] = make_interact_handler(dragon_plugin)
        shared_state["loki_animation_plugin"] = dragon_plugin
    snapshot = dragon_snapshot(dragon_plugin)
    if snapshot is not None:
        shared_state["dragon"] = snapshot
    shared_state["plugins"] = plugin_status_list(plugins)
    if log_buffer is not None:
        shared_state["logs"] = log_buffer.snapshot()


def publish_scene_state(shared_state, ui):
    """Merge the compositor's scene and options into shared_state.

    web_ui reads themes.scene / themes.scenes (and scene_options) for the
    dashboard Scene picker and the /api/stats scene block, so the picker and
    /api/status["ui"] report the same scene and the same option list.
    """
    state = getattr(ui, "state", None)
    if not isinstance(state, dict):
        return
    options = getattr(ui, "scene_options", None)
    if not isinstance(options, (list, tuple)):
        options = []
    themes_state = shared_state.get("themes")
    merged = dict(themes_state) if isinstance(themes_state, dict) else {}
    if "scene" in state:
        merged["scene"] = state.get("scene")
    if options:
        merged["scenes"] = [str(item) for item in options]
        shared_state["scene_options"] = list(merged["scenes"])
    if merged:
        shared_state["themes"] = merged


def get_config_path():
    return Path(os.environ.get("LOKI_CONFIG_PATH", str(Path(__file__).with_name("config.toml"))))


def web_ui_binding(web_config, environ=None):
    """Resolve the web UI host and port from [ui.web] plus environment overrides.

    Local preview runners pick a free port and export PORT/HOST to the app;
    those win over config.toml so the server answers on the port the runner
    probes. Invalid overrides are ignored.
    """
    env = os.environ if environ is None else environ
    host = web_config.get("address") or "127.0.0.1"
    port = web_config.get("port", 8080)

    env_host = (env.get("HOST") or "").strip()
    if env_host:
        try:
            from web_ui import _validate_host
            _validate_host(env_host)
        except Exception:
            logger.warning("Ignoring unsupported HOST environment value %r", env_host)
        else:
            host = env_host

    raw_port = (env.get("PORT") or "").strip()
    if raw_port:
        try:
            env_port = int(raw_port)
        except ValueError:
            env_port = None
        if env_port is not None and 0 < env_port < 65536:
            port = env_port
        else:
            logger.warning("Ignoring invalid PORT environment value %r", raw_port)
    return host, port


BOARD_PROFILES = ("rpi_zero_2w", "rpi4")
DEVICE_TREE_MODEL_PATHS = (
    Path("/proc/device-tree/model"),
    Path("/sys/firmware/devicetree/base/model"),
)


def read_device_tree_model():
    """Return the board model string, or an empty string when not on a Pi."""
    for path in DEVICE_TREE_MODEL_PATHS:
        try:
            model = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        model = model.replace("\x00", "").strip()
        if model:
            return model
    return ""


def detect_board(model=None):
    """Map a device-tree model string to rpi4 or rpi_zero_2w, else None."""
    text = read_device_tree_model() if model is None else str(model)
    lowered = text.replace("\x00", "").strip().lower()
    if "raspberry pi 4" in lowered or "raspberry pi compute module 4" in lowered:
        return "rpi4"
    if "zero 2" in lowered:
        return "rpi_zero_2w"
    return None


def resolve_board(config, model=None):
    """Resolve build.board selector to rpi4 or rpi_zero_2w.

    board = "auto" detects the running board. Unknown hosts fall back to rpi4,
    which matches the top-level [build.board] defaults.
    """
    board = {}
    if isinstance(config, dict):
        build = config.get("build", {})
        if isinstance(build, dict) and isinstance(build.get("board"), dict):
            board = build["board"]
    selector = board.get("board", "auto")
    if isinstance(selector, str):
        selector = selector.strip().lower()
    else:
        selector = "auto"
    if selector in BOARD_PROFILES:
        return selector
    detected = detect_board(model)
    if detected in BOARD_PROFILES:
        return detected
    return "rpi4"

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


def _resolve_plugins_dir():
    """Find the built-in plugins directory.

    Prefer PLUGINS_DIR relative to the current working directory, and fall
    back to the plugins folder next to this file when main.py is launched
    from somewhere else, such as the home directory.
    """
    configured = Path(PLUGINS_DIR)
    if configured.is_dir():
        return configured
    if not configured.is_absolute():
        beside_main = Path(__file__).resolve().parent / configured
        if beside_main.is_dir():
            return beside_main
    return configured


def _short_error(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}".strip()
    return text[:120]


def discover_plugins(custom_dir=None):
    """
    Discover built-in and configured custom plugin modules by listing files.
    Returns dict name -> module instance (module object).
    """
    plugins = {}
    PLUGIN_LOAD_ERRORS.clear()
    p = _resolve_plugins_dir()
    if p.is_dir():
        for py in p.glob("*.py"):
            name = py.stem
            if name.startswith("_"):
                continue
            try:
                mod = _load_plugin_from_path(py, f"{PLUGINS_DIR}.{name}")
                plugins[name] = mod
            except Exception as exc:
                PLUGIN_LOAD_ERRORS[name] = _short_error(exc)
                logger.error("Failed to import plugin module %s:\n%s", name, traceback.format_exc())
    else:
        logger.warning("Plugins directory not found: %s", p)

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
    if not isinstance(plugin_configs, dict):
        plugin_configs = {}
    main_section = (config or {}).get("main", {})
    main_plugins = main_section.get("plugins", {}) if isinstance(main_section, dict) else {}
    if not isinstance(main_plugins, dict):
        main_plugins = {}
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
        if name == "krawl_honeypot":
            # Krawl is configured under [main.plugins.krawl_honeypot].
            # Pass the full config so the plugin can read that table, and honor
            # enabled = false there without changing how other plugins load.
            main_cfg = main_plugins.get(name, {})
            if isinstance(main_cfg, dict) and main_cfg.get("enabled") is False:
                logger.info("Plugin %s disabled in config; skipping", name)
                continue
            if isinstance(cfg, dict) and cfg.get("enabled") is False:
                logger.info("Plugin %s disabled in config; skipping", name)
                continue
            try:
                instances[name] = plugin_class(config or {})
            except Exception:
                logger.exception("Failed to instantiate plugin %s", name)
            continue
        if isinstance(cfg, dict) and cfg.get("enabled") is False:
            logger.info("Plugin %s disabled in config; skipping", name)
            continue
        if name == "loki_animation":
            cfg = {"plugin": cfg, "dragon": (config or {}).get("dragon", {}), "plugins": plugin_configs, "display": (config or {}).get("display", {})}
        try:
            instances[name] = plugin_class(cfg)
        except Exception:
            logger.exception("Failed to instantiate plugin %s", name)

    return instances

def attach_web_plugins(plugins, web_ui):
    """Give plugins that add HTTP routes (loki_controls) the running web UI.

    Called right after instantiate_plugins(); a plugin opts in by defining
    attach_web(web_ui).  Returns the names of the plugins that had the hook.
    Never raises.
    """
    if web_ui is None or not isinstance(plugins, dict):
        return []
    attached = []
    for name, plugin in plugins.items():
        if callable(getattr(plugin, "attach_web", None)):
            safe_call("attach_web", name, plugin, web_ui)
            attached.append(name)
    return attached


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
    fb_dev = (
        display_config.get("framebuffer_path")
        or display_config.get("device")
        or "auto"
    )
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

    def __init__(self, config, shared_state, display, ui, web_ui=None):
        self.config = config
        self.shared_state = shared_state
        self.display = display
        self.ui = ui
        # The running ConfigWebUI (None when [ui.web] is disabled): plugins
        # that add HTTP routes (loki_controls) read it from here in on_start.
        self.web_ui = web_ui

    def register_renderer(self, name, fn, priority=50):
        if self.ui is not None:
            self.ui.register_renderer(name, fn, priority=priority)

    def unregister_renderer(self, name):
        if self.ui is not None:
            self.ui.unregister_renderer(name)


_HOST_IP_CACHE = {"at": None, "ips": []}
_HOST_IP_TTL = 30.0


def host_ipv4s(now=None):
    """Best-effort non-loopback IPv4 addresses of this host (cached 30 s).

    The UDP connect picks the outbound interface without sending a packet;
    getaddrinfo adds any other addresses for the hostname.  Never raises.
    """
    now = time.monotonic() if now is None else float(now)
    cached_at = _HOST_IP_CACHE.get("at")
    if cached_at is not None and cached_at <= now and (now - cached_at) < _HOST_IP_TTL:
        return list(_HOST_IP_CACHE.get("ips") or [])
    ips = []
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("10.255.255.255", 1))
            address = sock.getsockname()[0]
            if address and not address.startswith("127.") and address not in ips:
                ips.append(address)
        finally:
            sock.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = info[4][0]
            if address and not address.startswith("127.") and address not in ips:
                ips.append(address)
    except OSError:
        pass
    _HOST_IP_CACHE["at"] = now
    _HOST_IP_CACHE["ips"] = ips
    return list(ips)


def _system_stats():
    """Best-effort CPU temp/load, RAM and host IPs for the dashboard/UI."""
    stats = {"cpu_temp": None, "cpu_load": None, "ram": None, "ram_pct": None}
    ips = host_ipv4s()
    stats["ips"] = ips
    stats["ip"] = ips[0] if ips else ""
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


def project_venv_python(repo=None):
    """Path to the project's .venv interpreter, or None when absent."""
    root = Path(repo) if repo is not None else Path(__file__).resolve().parent
    rels = ("Scripts/python.exe",) if os.name == "nt" else ("bin/python3", "bin/python")
    for rel in rels:
        candidate = root / ".venv" / rel
        if candidate.is_file():
            return candidate
    return None


def interpreter_has_pillow(executable=None):
    """True when *executable* (default: this interpreter) can import Pillow."""
    if executable is None:
        try:
            import PIL  # noqa: F401
            return True
        except Exception:
            return False
    try:
        completed = subprocess.run(
            [str(executable), "-c", "import PIL"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
        return completed.returncode == 0
    except Exception:
        return False


def prepare_launch_environment(argv=None, env=None, executable=None, repo=None,
                               has_pillow=None, execve=None):
    """Make sudo / system-python launches behave like the venv service run.

    * under sudo, keep the invoking user's state directory (HOME) and record
      SUDO_UID/SUDO_GID so lock/state files are chowned back afterwards;
    * when this interpreter has no Pillow but the project .venv does, re-exec
      into .venv's python once (LOKI_REEXEC=1 prevents loops).

    Returns a small summary dict; calls os.execve (replaced in tests) when it
    re-execs and never returns in that case.
    """
    env = os.environ if env is None else env
    exe = sys.executable if executable is None else str(executable)
    args = list(sys.argv if argv is None else argv)
    check = interpreter_has_pillow if has_pillow is None else has_pillow
    info = {
        "home": str(env.get("HOME", "")),
        "sudo_home_redirected": False,
        "venv_python": "",
        "reexeced": False,
    }

    is_root = os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() == 0
    sudo_user = str(env.get("SUDO_USER") or "").strip()
    if is_root and sudo_user and sudo_user != "root" and not env.get("LOKI_STATE_DIR") and not env.get("XDG_DATA_HOME"):
        home = ""
        uid = env.get("SUDO_UID")
        gid = env.get("SUDO_GID")
        try:
            import pwd
            entry = pwd.getpwnam(sudo_user)
            home = entry.pw_dir
            uid = str(entry.pw_uid)
            gid = str(entry.pw_gid)
        except Exception:
            home = "/home/" + sudo_user
        root_home = "/root"
        try:
            import pwd as _pwd
            root_home = _pwd.getpwuid(0).pw_dir or root_home
        except Exception:
            pass
        current = str(env.get("HOME") or "").rstrip("/\\")
        if home and (not current or current == root_home.rstrip("/\\")):
            env["HOME"] = home
            env["LOKI_SUDO_HOME"] = home
            info["home"] = home
            info["sudo_home_redirected"] = True
        if uid:
            env["LOKI_SUDO_UID"] = str(uid)
        if gid:
            env["LOKI_SUDO_GID"] = str(gid)

    current_has_pillow = check(None if (executable is None or exe == sys.executable) else exe)
    if not current_has_pillow and env.get("LOKI_REEXEC") != "1":
        venv_py = project_venv_python(repo)
        if venv_py is not None:
            info["venv_python"] = str(venv_py)
            if str(venv_py) != exe and check(str(venv_py)):
                env["LOKI_REEXEC"] = "1"
                env["LOKI_LAUNCH_PYTHON"] = exe
                env["VIRTUAL_ENV"] = str(venv_py.parent.parent)
                info["reexeced"] = True
                runner = os.execve if execve is None else execve
                runner(str(venv_py), [str(venv_py), *args], env)
                return info
    return info


@loki_recovery.guarded_main
def main():
    from loki_config import load_config

    # config.toml (or config.example.toml on a fresh clone) plus the optional
    # gitignored config.local.toml overlay that holds real keys.
    config_file = get_config_path()
    config = load_config(config_file)

    resolved_board = resolve_board(config)
    logger.info("Board profile: %s", resolved_board)

    shared_state = {}
    log_buffer = install_log_buffer()
    web_ui = None
    web_config = config.get("ui", {}).get("web", {})
    if web_config.get("enabled", False):
        try:
            from web_ui import ConfigWebUI
            ui_host, ui_port = web_ui_binding(web_config)
            web_ui = ConfigWebUI(
                config_file,
                shared_state=shared_state,
                host=ui_host,
                port=ui_port,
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

    # Plugins that add HTTP routes to the web UI (loki_controls) attach here,
    # explicitly, instead of relying on finding main()'s web_ui local.
    attach_web_plugins(plugins, web_ui)

    themes_plugin = plugins.get("themes")
    if web_ui is not None and themes_plugin is not None and callable(getattr(themes_plugin, "switch", None)):
        web_ui.set_theme_switcher(themes_plugin.switch)

    krawl_plugin = plugins.get("krawl_honeypot")
    dragon_plugin = plugins.get("loki_animation")
    if krawl_plugin is not None and callable(getattr(krawl_plugin, "bind_dragon", None)):
        try:
            krawl_plugin.bind_dragon(dragon_plugin)
        except Exception:
            logger.exception("Failed to bind Krawl honeypot to the dragon")

    map_source = getattr(krawl_plugin, "map_snapshot", None)
    if web_ui is not None and callable(map_source):
        web_ui.krawl_map_source = map_source

    # Initialize display (safe) and one shared UI compositor for all plugins.
    display = init_display(config)
    # Paint the boot splash now so a slow/failed plugin start never leaves the
    # TFT white; the same session paints a crash frame or enters safe mode.
    loki_recovery.display_ready(display, config, config_path=config_file)
    if importlib.util.find_spec("PIL") is None:
        # loki_recovery paints this with its Pillow-free raw frame; without
        # this check the loop would spin silently and leave the TFT white.
        raise RuntimeError(
            "Pillow is not installed for %s - run .venv/bin/python3 main.py "
            "(main.py re-execs into .venv automatically) or ./loki-setup"
            % sys.executable
        )
    try:
        from loki_ui import LokiUI

        ui = LokiUI(display, config=config)
    except Exception:
        logger.exception("Failed to create shared UI compositor")
        raise
    if web_ui is not None and ui is not None:
        web_ui.set_screen_source(ui)
        set_scene = getattr(ui, "set_scene", None)
        set_scene_switcher = getattr(web_ui, "set_scene_switcher", None)
        if callable(set_scene) and callable(set_scene_switcher):
            try:
                set_scene_switcher(set_scene)
            except Exception:
                logger.exception("Failed to wire the scene switcher")
    if ui is not None:
        # The stats/tools pages read live plugin state straight from shared_state.
        attach_state = getattr(ui, "set_shared_state", None)
        if callable(attach_state):
            try:
                attach_state(shared_state)
            except Exception:
                logger.exception("Failed to attach shared state to UI")
        start_touch = getattr(ui, "start_touch", None)
        if callable(start_touch):
            try:
                start_touch()
            except Exception:
                logger.exception("Failed to start touch page reader")
    if ui is not None and dragon_plugin is not None:
        # The Krawl attacker map has its own KRAWL page now: stop the dragon
        # from drawing the bottom map strip on the game screen.
        pages = getattr(ui, "pages", None)
        if isinstance(pages, (list, tuple)) and "krawl" in pages:
            detach_map = getattr(dragon_plugin, "set_attacker_map", None)
            if callable(detach_map):
                try:
                    detach_map(None)
                except Exception:
                    logger.exception("Failed to move the attacker map off the dragon scene")
    context = LokiContext(config, shared_state, display, ui, web_ui=web_ui)

    # Call on_start for each plugin (safe); plugins draw through the shared UI.
    for name, plugin in plugins.items():
        logger.info("Starting plugin %s", name)
        safe_call("on_start", name, plugin, context)

    if dragon_plugin is not None and callable(getattr(dragon_plugin, "set_plugin_summary", None)):
        screen_size = None
        animator = getattr(dragon_plugin, "_animator", None)
        if animator is not None:
            screen_size = (animator.width, animator.height)
        try:
            dragon_plugin.set_plugin_summary(plugin_screen_lines(plugins), screen_size)
        except Exception:
            logger.exception("Failed to set plugin summary on the display")

    publish_web_state(shared_state, plugins, log_buffer)

    # KRAWL page map snapshot, refreshed at most every 0.5 s.
    krawl_map_snapshot = None
    krawl_map_at = float("-inf")
    # FEED/PLAY taps (screen) and POST /api/pet/* append to this list; keep
    # the same list object alive across frame swaps so pet_actions can drain it.
    pending_pet_actions = shared_state.get("pet_actions")
    if not isinstance(pending_pet_actions, list):
        pending_pet_actions = []
    shared_state["pet_actions"] = pending_pet_actions

    # Main loop: aggregate plugin states and call on_tick.
    # Reuse the same shared_state dict the web UI holds a reference to so
    # /api/status always sees live data.
    try:
        logger.info("Entering main loop (60 FPS)")
        while True:
            # Build this frame's state in a local dict, then swap it into the
            # shared dict in place (overwrite first, then drop stale keys) so
            # /api/status and /api/stats never read a half-built frame state.
            frame_state = {}
            frame_state["system"] = _system_stats()
            frame_state["plugins"] = [
                {"name": name, "status": "active"} for name in plugins
            ]
            for name, plugin in plugins.items():
                # If plugin has a 'state' attribute, include it
                try:
                    st = getattr(plugin, "state", None)
                    if st is not None:
                        frame_state[name] = st
                except Exception:
                    logger.debug("Reading state from plugin %s failed", name)

            # Keep one pet_actions queue list alive across frames (unless a
            # pet_actions plugin publishes its own list as its state).
            if isinstance(frame_state.get("pet_actions"), list):
                pending_pet_actions = frame_state["pet_actions"]
            else:
                frame_state["pet_actions"] = pending_pet_actions

            # Publish the Krawl attacker map snapshot for the KRAWL page.
            if callable(map_source):
                now_map = time.monotonic()
                if krawl_map_snapshot is None or (now_map - krawl_map_at) >= 0.5:
                    krawl_map_at = now_map
                    try:
                        snapshot = map_source()
                    except Exception:
                        logger.debug("Krawl map snapshot failed", exc_info=True)
                        snapshot = None
                    if isinstance(snapshot, dict):
                        krawl_map_snapshot = snapshot
                if krawl_map_snapshot is not None:
                    frame_state["krawl_map"] = krawl_map_snapshot

            # Call on_tick for each plugin with this frame's state
            for name, plugin in plugins.items():
                safe_call("on_tick", name, plugin, frame_state)

            rendered = False
            if ui is not None:
                # Render one composited frame (highest-priority renderer +
                # widgets + status bar) into the shared display, before the
                # web snapshot is published so /api/status includes it.
                try:
                    rendered = bool(ui.render())
                    frame_state["ui"] = ui.state
                except Exception:
                    rendered = False
                    logger.exception("Shared UI render failed")
            # A UI that keeps failing to compose/write gets an on-TFT error
            # frame instead of a frozen or white screen; a working one stops
            # the boot splash and marks this boot healthy.  Also runs when no
            # UI exists so a headless loop still reports NO SCREEN FRAME.
            loki_recovery.watch_render(ui, rendered)
            if ui is not None:
                publish_scene_state(frame_state, ui)

            publish_web_state(frame_state, plugins, log_buffer)
            shared_state.update(frame_state)
            for stale in [key for key in shared_state if key not in frame_state]:
                del shared_state[stale]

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
    prepare_launch_environment()
    main()

