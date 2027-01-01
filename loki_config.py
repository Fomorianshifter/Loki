"""Shared config loader: config.toml + optional gitignored local overlay.

The repo copy of config.toml ships placeholders only ("" / "change-me" /
"login" / "test"). Real API keys and personal settings belong in a
`config.local.toml` next to it: that file is gitignored, survives
`git pull` without conflicts, and is deep-merged over config.toml at load
time by :func:`load_config`.

Resolution order (later wins):

    config.toml  ->  config.local.toml (same directory)

Set `LOKI_CONFIG_LOCAL` to use a different overlay file instead (absolute or
relative path; it replaces the default config.local.toml lookup, it does not
stack with it). A missing or unreadable overlay never blocks boot: the base
config is returned unchanged and a warning goes to stderr.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

LOCAL_CONFIG_ENV = "LOKI_CONFIG_LOCAL"
LOCAL_CONFIG_NAME = "config.local.toml"
LOCAL_CONFIG_EXAMPLE_NAME = "config.local.toml.example"


def local_config_path(config_path):
    """Return the overlay path for *config_path* ($LOKI_CONFIG_LOCAL wins)."""
    override = (os.environ.get(LOCAL_CONFIG_ENV) or "").strip()
    if override:
        return Path(override).expanduser()
    base = Path(config_path).expanduser()
    return base.with_name(LOCAL_CONFIG_NAME)


def deep_merge(base, overlay):
    """Merge *overlay* over *base*: tables merge recursively, anything else wins.

    Returns a new dict; the inputs are not modified. Lists are replaced as a
    whole (so a local `pages = [...]` replaces the stock list).
    """
    if not isinstance(base, dict) or not isinstance(overlay, dict):
        return overlay
    merged = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def merge_local_config(config, config_path, path=None):
    """Deep-merge the local overlay that belongs to *config_path* over *config*.

    *path* overrides the overlay location (used by tests). Without an overlay
    file the original *config* object is returned unchanged. A corrupt or
    unreadable overlay is reported on stderr and skipped so it can never stop
    Loki from booting.
    """
    overlay_path = Path(path).expanduser() if path is not None else local_config_path(config_path)
    if not overlay_path.is_file():
        return config
    try:
        import tomllib

        with overlay_path.open("rb") as handle:
            overlay = tomllib.load(handle)
    except Exception as exc:  # corrupt local overlay must never block boot
        print(f"loki_config: ignoring unreadable overlay {overlay_path}: {exc}", file=sys.stderr)
        return config
    if not isinstance(overlay, dict):
        return config
    return deep_merge(config if isinstance(config, dict) else {}, overlay)


def load_config(config_path):
    """Load *config_path* (TOML) and deep-merge its config.local.toml overlay.

    A fresh clone has only config.example.toml: when the real config.toml is
    missing the example is loaded instead (with a note on stderr) so the app
    still boots before loki-setup config or a manual copy has run.
    """
    import tomllib

    path = Path(config_path).expanduser()
    if not path.is_file():
        example = path.with_name("config.example.toml")
        if example.is_file():
            print(
                "loki_config: %s is missing; using %s (copy it or run ./loki-setup config)"
                % (path.name, example.name),
                file=sys.stderr,
            )
            path = example
    with path.open("rb") as handle:
        config = tomllib.load(handle)
    # The local overlay always sits next to the requested config file, even
    # when the base fell back to config.example.toml.
    return merge_local_config(config, Path(config_path).expanduser())
