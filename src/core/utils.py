"""
utils.py — small helpers shared across VaultPlay modules.

Each of these used to be copy-pasted into several files; keep ONE copy here.
"""
import datetime
import os
from pathlib import Path


def config_dir() -> Path:
    """VaultPlay's config folder: $VAULTPLAY_CONFIG_DIR (set by main.py) or
    ~/.config/vaultplay, created if missing."""
    env = os.environ.get("VAULTPLAY_CONFIG_DIR")
    if env:
        return Path(env)
    p = Path.home() / ".config" / "vaultplay"
    p.mkdir(parents=True, exist_ok=True)
    return p


def safe_get(row, key, default=None):
    """Read row[key] from a sqlite3.Row (or dict), returning `default` if the
    column is missing. sqlite3.Row has no .get(), and .get() on one raises
    AttributeError, so use this instead."""
    try:
        return row[key]
    except (IndexError, KeyError):
        return default


def utcnow() -> datetime.datetime:
    """Naive UTC 'now' — a drop-in for the deprecated datetime.utcnow().

    Deliberately NAIVE: timestamps are stored/compared as naive UTC ISO
    strings throughout the app, and mixing in aware datetimes would raise
    TypeError on comparison."""
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def wineserver_for(wine_bin: str) -> str:
    """The wineserver that belongs to `wine_bin`. A wineserver only talks to
    the Wine build it came from (others exit with a version mismatch), so a
    game on Wine-GE/Lutris Wine must use the one in that build's bin/ — the
    bare "wineserver" on PATH is the system Wine's. Falls back to PATH."""
    if wine_bin and os.sep in wine_bin:
        cand = Path(wine_bin).with_name("wineserver")
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return "wineserver"


def clean_subprocess_env() -> dict:
    """os.environ without the AppImage's bundled Python/libs (PYTHONHOME,
    LD_LIBRARY_PATH, ...) leaking into the user's own wine/winetricks/yt-dlp."""
    env = dict(os.environ)
    if env.get("APPDIR"):
        for k in ("PYTHONHOME", "PYTHONPATH", "LD_LIBRARY_PATH", "LD_PRELOAD"):
            env.pop(k, None)
    return env


def is_empty(v) -> bool:
    """True for None, blank/'[]' strings and empty lists/tuples (metadata
    'gap' detection)."""
    return v is None or (isinstance(v, str) and v.strip() in ("", "[]")) \
        or (isinstance(v, (list, tuple)) and not v)
