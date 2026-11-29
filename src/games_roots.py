"""
games_roots.py - where each category's games actually live.

By default a category is scanned from its own folder under the NAS Games Path
(<NAS>/<category>). Some platforms keep their games one level down - the NUT
server that sends games to a Switch needs <NAS>/Switch/titles - so those get a
default subfolder (DEFAULT_SUBFOLDER). Settings -> Games Folders can override
any category's folder with an explicit path, so a restructure never needs a
code change.

The override is stored in categories.games_path ('' = use the default). The
column is added on first use, so no separate migration step is needed.
"""
import logging
import os
from pathlib import Path
from typing import List, Optional, Tuple

import db

log = logging.getLogger(__name__)

# platform id -> subfolder of the category folder that holds the games.
# Only used when that subfolder actually exists; otherwise the category folder
# itself is scanned, so a flat Switch folder keeps working too.
DEFAULT_SUBFOLDER = {
    "switch": "titles",
}


def _ensure_column(conn) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(categories)").fetchall()}
    if "games_path" not in cols:
        conn.execute(
            "ALTER TABLE categories ADD COLUMN games_path TEXT NOT NULL DEFAULT ''")


def get_games_path(folder: str) -> str:
    """The user's explicit games folder for a category ('' = default)."""
    with db.get_connection() as conn:
        _ensure_column(conn)
        row = conn.execute(
            "SELECT games_path FROM categories WHERE folder_name=?", (folder,)
        ).fetchone()
    return ((row[0] if row else "") or "").strip()


def set_games_path(folder: str, path: str) -> None:
    with db.get_connection() as conn:
        _ensure_column(conn)
        conn.execute(
            "UPDATE categories SET games_path=? WHERE folder_name=?",
            ((path or "").strip(), folder))


def list_categories() -> List[dict]:
    """Every category with its platform and games_path, in sidebar order."""
    with db.get_connection() as conn:
        _ensure_column(conn)
        rows = conn.execute(
            "SELECT folder_name, display_name, blacklisted, platform_type, games_path "
            "FROM categories ORDER BY sort_order, folder_name").fetchall()
    return [{
        "folder_name": r[0],
        "display_name": r[1] or r[0],
        "blacklisted": bool(r[2]),
        "platform_type": r[3] or "pc",
        "games_path": (r[4] or "").strip(),
    } for r in rows]


def default_subfolder(platform: Optional[str]) -> str:
    return DEFAULT_SUBFOLDER.get(platform or "", "")


def _find_subdir(parent: Path, name: str) -> Optional[Path]:
    """parent/name, matching the folder name case-insensitively."""
    direct = parent / name
    if direct.is_dir():
        return direct
    try:
        for e in os.scandir(parent):
            if e.name.lower() == name.lower() and e.is_dir(follow_symlinks=False):
                return Path(e.path)
    except OSError:
        pass
    return None


def resolve_root(cat_path, folder: str,
                 platform: Optional[str] = None) -> Tuple[Optional[Path], str]:
    """(folder to scan for this category's games, note).
    The folder is None when the user's explicit path doesn't exist - the caller
    should report `note` and skip the category rather than silently scan
    somewhere else."""
    cat_path = Path(cat_path)
    custom = get_games_path(folder)
    if custom:
        p = Path(os.path.expanduser(custom))
        if not p.is_absolute():
            p = cat_path / p
        if p.is_dir():
            return p, f"{folder}: using games folder {p}"
        return None, (f"{folder}: games folder not found: {p} "
                      "(Settings -> Games Folders)")
    sub = default_subfolder(platform)
    if sub:
        d = _find_subdir(cat_path, sub)
        if d is not None:
            return d, f"{folder}: using default '{sub}' folder"
    return cat_path, ""


def default_hint(nas_path: str, folder: str, platform: Optional[str]) -> str:
    """Text only (no disk access): where a category is scanned by default."""
    base = os.path.join(nas_path or "<NAS Games Path>", folder)
    sub = default_subfolder(platform)
    if sub:
        return f"{os.path.join(base, sub)}  (or {base} if that folder is missing)"
    return base


def check_text(nas_path: str, folder: str, platform: Optional[str],
               custom: str) -> Tuple[str, bool]:
    """(message, ok) after actually looking at the disk."""
    if not nas_path:
        return "NAS Games Path isn't set", False
    cat_path = Path(nas_path) / folder
    if custom:
        p = Path(os.path.expanduser(custom))
        if not p.is_absolute():
            p = cat_path / p
        return (f"✓ {p}", True) if p.is_dir() else (f"✗ not found: {p}", False)
    if not cat_path.is_dir():
        return f"✗ category folder not found: {cat_path}", False
    root, _note = resolve_root(cat_path, folder, platform)
    return (f"✓ {root}", True) if root is not None else ("✗ not found", False)
