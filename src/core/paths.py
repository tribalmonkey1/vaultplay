"""Locations shared by source checkouts and the AppImage runtime."""
import os
from pathlib import Path


# main.py lives in src/ in a checkout and in usr/bin/ in an AppImage.
SOURCE_DIR = Path(__file__).resolve().parents[1]


def resource_dirs() -> tuple[Path, ...]:
    """Look beside main.py in a bundle and one level above it in a checkout."""
    appdir = os.environ.get("APPDIR")
    roots = [Path(appdir) / "usr/bin"] if appdir else []
    roots.extend((SOURCE_DIR, SOURCE_DIR.parent))
    return tuple(dict.fromkeys(roots))


def asset_dirs() -> tuple[Path, ...]:
    roots = [root / "assets" for root in resource_dirs()]
    appdir = os.environ.get("APPDIR")
    if appdir:
        roots.insert(1, Path(appdir) / "usr/share/vaultplay/assets")
    return tuple(roots)
