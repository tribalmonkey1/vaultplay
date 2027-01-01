"""db.maintenance — split from the former monolithic db.py (code unchanged)."""


import logging
import os
import stat
from pathlib import Path
from typing import Optional


log = logging.getLogger(__name__)


from db.core import CONFIG_DIR, get_connection, log
from db.schema import init_db
from db.settings import get_setting


_CACHE_MARKER = ".vaultplay-cache"


def _empty_cache_dir(cache: Path) -> None:
    """Empty the art-cache folder (and recreate it), refusing anything that
    doesn't look like a VaultPlay cache.

    `cache_path` is a free-text user setting. Previously the clear functions
    ran shutil.rmtree() on whatever it held, so pointing it at e.g. ~ or a
    games folder and pressing 'Clear cache' (or a NAS-path change) would
    delete that folder. Now we only ever delete the folder's CONTENTS, and
    only when it is the default cache, carries our marker file, is empty, or
    is plainly named like a cache. Raises ValueError otherwise."""
    import shutil
    try:
        target = Path(os.path.expanduser(str(cache))).resolve()
    except OSError as e:
        raise ValueError(f"Bad cache location: {e}")
    home = Path.home().resolve()
    config = CONFIG_DIR.resolve()
    default = (config / "cache")
    protected = {Path("/"), home, config, config.parent, home.parent}
    if target in protected or len(target.parts) < 3:
        raise ValueError(f"Refusing to clear {target}: not a cache folder.")
    from storage.shared_library import DIRECTORY, SETTING
    share = get_setting(SETTING, "")
    if DIRECTORY in target.parts or (target / DIRECTORY).exists() or (
            share and (Path(share).resolve() == target or target in Path(share).resolve().parents)):
        raise ValueError("The local cache cannot include the shared library.")
    save_root = get_setting("save_backup_root", "") or str(home / "Documents/Game Saves")
    backups = Path(save_root).expanduser().resolve()
    if (target == backups or target in backups.parents or backups in target.parents
            or ".vaultplay-profiles" in target.parts or ".vaultplay-history" in target.parts):
        raise ValueError("The local cache cannot overlap save backups or profiles.")
    nas = (get_setting("nas_path", "") or "").strip()
    if nas:
        nr = Path(os.path.expanduser(nas)).resolve()
        if target == nr or nr in target.parents or target in nr.parents:
            raise ValueError(f"Refusing to clear {target}: it overlaps the "
                             "NAS game folder.")
    if target.exists():
        if not target.is_dir():
            raise ValueError(f"{target} is not a folder.")
        looks_ok = (target == default
                    or (target / _CACHE_MARKER).exists()
                    or "cache" in target.name.lower()
                    or not any(target.iterdir()))
        if not looks_ok:
            raise ValueError(
                f"Refusing to clear {target}: it has files in it and doesn't "
                "look like a VaultPlay cache folder. Choose a dedicated, "
                "empty folder for the cache.")
        for child in target.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                try:
                    child.unlink()
                except OSError:
                    pass
    target.mkdir(parents=True, exist_ok=True)
    try:
        (target / _CACHE_MARKER).touch()
    except OSError:
        pass


def clear_all_games():
    """Remove all games and their metadata/installs. Called when NAS path changes."""
    with get_connection() as conn:
        conn.execute("DELETE FROM installs")
        conn.execute("DELETE FROM metadata")
        conn.execute("DELETE FROM art_cache")
        conn.execute("DELETE FROM game_addons")
        conn.execute("DELETE FROM games")
        conn.execute("DELETE FROM categories")
    _empty_cache_dir(Path(get_setting("cache_path", str(CONFIG_DIR / "cache"))))


def clear_database():
    """
    Nuclear option: wipe everything including settings, then re-init.
    Used by the 'Clear Database' button in settings.
    """
    # Check the configured backup and shared paths before dropping settings.
    _empty_cache_dir(CONFIG_DIR / "cache")
    with get_connection() as conn:
        conn.executescript("""
            DROP TABLE IF EXISTS installs;
            DROP TABLE IF EXISTS art_cache;
            DROP TABLE IF EXISTS version_trackers;
            DROP TABLE IF EXISTS version_autotrack_log;
            DROP TABLE IF EXISTS version_rss_windows;
            DROP TABLE IF EXISTS version_rss_cache;
            DROP TABLE IF EXISTS version_equivalences;
            DROP TABLE IF EXISTS version_sites;
            DROP TABLE IF EXISTS game_addons;
            DROP TABLE IF EXISTS metadata;
            DROP TABLE IF EXISTS game_save_extras;
            DROP TABLE IF EXISTS game_state;
            DROP TABLE IF EXISTS games;
            DROP TABLE IF EXISTS categories;
            DROP TABLE IF EXISTS emulator_config;
            DROP TABLE IF EXISTS settings;
        """)
    # Re-initialize
    init_db()


def cache_art(url: str, local_path: str):
    try:
        with get_connection() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO art_cache (url, local_path) VALUES (?, ?)",
                (url, local_path)
            )
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning("cache_art failed: %s", e)


def get_cached_art(url: str, *, local_only=False) -> Optional[str]:
    try:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT local_path FROM art_cache WHERE url=?", (url,)
            ).fetchone()
            if row and os.path.exists(row["local_path"]):
                return row["local_path"]
        if not local_only:
            from storage import shared_library
            return shared_library.cached(url)
    except Exception:
        log.debug("art cache lookup failed", exc_info=True)
    return None


def _local_downloads():
    """Yield only regular, URL-named images registered in this PC's cache."""
    from catalog.metadata import _cache_dir, _cache_filename
    from storage.shared_library import DIRECTORY

    root = _cache_dir(create=False)
    if root.is_symlink() or DIRECTORY in root.resolve().parts:
        raise ValueError("Choose a local cache folder outside the shared library.")
    with get_connection() as conn:
        records = conn.execute("SELECT url, local_path FROM art_cache").fetchall()
    for url, local in records:
        if not local or not url or not url.startswith(("https://", "http://")):
            continue
        path = Path(local)
        if path.parent != root or path.name != _cache_filename(url):
            continue
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode):
            yield url, path, info.st_size


def get_cache_size_bytes() -> int:
    return sum(size for _, _, size in _local_downloads())


def clear_metadata_cache() -> int:
    """Discard local downloads, preserving game details and imported artwork."""
    removed = []
    try:
        for url, path, _ in _local_downloads():
            try:
                path.unlink()
            except FileNotFoundError:
                continue
            removed.append((url, str(path)))
    finally:
        if removed:
            with get_connection() as conn:
                conn.executemany("DELETE FROM art_cache WHERE url=? AND local_path=?", removed)
    return len(removed)
