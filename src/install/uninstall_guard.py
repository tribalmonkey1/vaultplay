"""
uninstall_guard.py — refuse uninstall deletes that would take out more than
one game.

The Uninstall dialog runs shutil.rmtree() on the install folder / Wine prefix
stored in the installs table. Those paths are usually per-game, but they can
be edited (Cogwheel → paths, Locate Game, a shared prefix picked by hand), so
before deleting we check that the folder is not:

  * a container folder: /, home, an install root (Settings → Paths), a
    console install root, the Wine prefix root, the NAS games path; or
  * the same as, inside, or a parent of another installed game's folder or
    prefix.

block_reason() returns a short human-readable reason, or None when the delete
is safe. It never raises: if the check itself fails, it blocks.
"""
import logging
import os
from pathlib import Path
from typing import List, Optional

import db
from library import games_roots

log = logging.getLogger(__name__)


def _res(p) -> Optional[Path]:
    if not p or not str(p).strip():
        return None
    return Path(os.path.expanduser(str(p).strip())).resolve()


def _container_folders() -> List[Path]:
    home = Path.home().resolve()
    out = [Path("/"), home, home.parent, db._resolve_config_dir().resolve(),
           db._resolve_db_path().resolve()]
    out += [p for p in map(_res, db.get_install_paths()) if p]
    out.append(_res(db.get_setting("wine_prefix_root")) or home / ".local/share/wineprefixes")
    with db.get_connection() as conn:
        for r in conn.execute(
                "SELECT value FROM settings WHERE key LIKE 'console_install_path.%'"):
            p = _res(r["value"])
            if p:
                out.append(p)
    return out


def _protected_sources(game_id):
    """Even a subfolder of a source library or a save backup is off limits."""
    nas = _res(db.get_setting("nas_path"))
    yield nas
    yield (db._resolve_config_dir() / "backups").resolve()
    yield _res(db.get_setting("wishlist_path"))
    from storage.shared_library import DIRECTORY, SETTING
    share = _res(db.get_setting(SETTING))
    if share:
        yield share / DIRECTORY
    yield _res(db.get_setting("save_backup_root", str(Path.home() / "Documents/Game Saves")))
    for category in games_roots.list_categories():
        if category["games_path"]:
            custom = Path(category["games_path"]).expanduser()
            if custom.is_absolute():
                yield custom.resolve()
            elif nas:
                yield (nas / category["folder_name"] / custom).resolve()
    with db.get_connection() as conn:
        game = conn.execute("SELECT nas_path FROM games WHERE id=?", (game_id,)).fetchone()
    if game:
        yield _res(game["nas_path"])


def _overlaps(a: Path, b: Path) -> bool:
    return a == b or a in b.parents or b in a.parents


def block_reason(path: str, game_id: int) -> Optional[str]:
    """Why deleting `path` (an install folder or Wine prefix of game_id) is
    unsafe, or None if it only belongs to this game."""
    try:
        if path and not Path(path).expanduser().is_absolute():
            return "The recorded path is relative."
        target = _res(path)
        if target is None:
            return "No path recorded."
        if len(target.parts) < 3:
            return f"{target} is too close to the top of the filesystem."
        for c in _container_folders():
            if target == c or target in c.parents:
                return (f"{target} is a shared folder (it holds other games or "
                        "settings), not this game's own folder.")
        for source in _protected_sources(game_id):
            if source and _overlaps(target, source):
                return f"{target} overlaps a protected library or backup folder ({source})."
        sharing = []
        with db.get_connection() as conn:
            rows = conn.execute("""
                SELECT i.game_id, i.install_path, i.wine_prefix, i.game_path,
                       i.exe_path, i.desktop_path, i.script_path,
                       COALESCE(NULLIF(m.title,''), g.display_name, g.folder_name) AS name
                FROM installs i
                LEFT JOIN games g    ON g.id = i.game_id
                LEFT JOIN metadata m ON m.game_id = i.game_id
                WHERE i.game_id != ?""", (game_id,)).fetchall()
        for r in rows:
            for other in (r["install_path"], r["wine_prefix"], r["game_path"],
                          r["exe_path"], r["desktop_path"], r["script_path"]):
                o = _res(other)
                if o and _overlaps(target, o):
                    sharing.append(r["name"] or f"game {r['game_id']}")
                    break
        if sharing:
            names = ", ".join(sorted(set(sharing))[:3])
            more = len(set(sharing)) - 3
            if more > 0:
                names += f" and {more} more"
            return f"Also used by {names}."
        return None
    except Exception as e:
        log.warning("uninstall guard check failed for %s: %s", path, e)
        return f"Couldn't verify this folder is safe to delete ({e})."
