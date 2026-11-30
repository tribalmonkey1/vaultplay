"""db.categories — split from the former monolithic db.py (code unchanged)."""


import logging
from typing import Optional

import platforms

log = logging.getLogger(__name__)


from db.core import get_connection


def get_categories() -> list:
    """Return ONLY non-blacklisted categories for sidebar display."""
    with get_connection() as conn:
        return conn.execute(
            "SELECT * FROM categories WHERE blacklisted=0 "
            "ORDER BY sort_order, display_name COLLATE NOCASE"
        ).fetchall()


def get_all_categories() -> list:
    """Return ALL categories including blacklisted ones (for settings UI)."""
    with get_connection() as conn:
        return conn.execute(
            "SELECT * FROM categories ORDER BY sort_order, display_name COLLATE NOCASE"
        ).fetchall()


def upsert_category(folder_name: str, display_name: str = "", sort_order: int = 0):
    """Add or update a non-blacklisted category."""
    display_name = display_name or folder_name
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO categories (folder_name, display_name, sort_order, blacklisted, platform_type)
            VALUES (?, ?, ?, 0, ?)
            ON CONFLICT(folder_name) DO UPDATE SET
                display_name = CASE WHEN categories.display_name = categories.folder_name
                                    THEN excluded.display_name
                                    ELSE categories.display_name END,
                sort_order   = excluded.sort_order
        """, (folder_name, display_name, sort_order,
              platforms.guess_platform(folder_name)))


def upsert_category_safe(folder_name: str, sort_order: int = 0):
    """
    Register a category without touching its blacklisted flag.
    Used for blacklisted categories so they appear in settings but stay blacklisted.
    """
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO categories (folder_name, display_name, sort_order, blacklisted, platform_type)
            VALUES (?, ?, ?, 1, ?)
            ON CONFLICT(folder_name) DO UPDATE SET
                sort_order = excluded.sort_order
        """, (folder_name, folder_name, sort_order,
              platforms.guess_platform(folder_name)))


def rename_category(folder_name: str, new_display_name: str):
    with get_connection() as conn:
        conn.execute(
            "UPDATE categories SET display_name=? WHERE folder_name=?",
            (new_display_name, folder_name)
        )


def set_category_blacklisted(folder_name: str, blacklisted: bool):
    with get_connection() as conn:
        conn.execute(
            "UPDATE categories SET blacklisted=? WHERE folder_name=?",
            (1 if blacklisted else 0, folder_name)
        )


def set_category_platform(folder_name: str, platform: str):
    """Associate a category with a platform id from platforms.PLATFORMS."""
    if not platforms.is_valid_platform(platform):
        raise ValueError(f"Invalid platform: {platform!r}")
    with get_connection() as conn:
        conn.execute(
            "UPDATE categories SET platform_type=? WHERE folder_name=?",
            (platform, folder_name)
        )


def get_category_platform(folder_name: Optional[str]) -> str:
    """Platform id for a category folder. Unknown/missing category -> 'pc',
    so uncategorized games keep the existing Wine/Proton behavior."""
    if not folder_name:
        return platforms.PC
    with get_connection() as conn:
        row = conn.execute(
            "SELECT platform_type FROM categories WHERE folder_name=?", (folder_name,)
        ).fetchone()
    p = row["platform_type"] if row else None
    return p if platforms.is_valid_platform(p) else platforms.PC


def get_game_platform(game_id: int) -> str:
    """Platform id for a game, via its category."""
    with get_connection() as conn:
        row = conn.execute("""
            SELECT c.platform_type FROM games g
            LEFT JOIN categories c ON c.folder_name = g.category
            WHERE g.id = ?
        """, (game_id,)).fetchone()
    p = row["platform_type"] if row else None
    return p if platforms.is_valid_platform(p) else platforms.PC


def is_game_pc(game_id: int) -> bool:
    """The one check later steps use to decide PC flow vs. emulation flow."""
    return platforms.is_pc(get_game_platform(game_id))


def count_blacklisted_games(folder_name: Optional[str] = None) -> dict:
    """
    Count games in blacklisted categories (or in one specific blacklisted
    category). Returns {"purgeable": int, "installed": int}. Installed
    entries are never purged (see purge_blacklisted_games()).
    """
    where = "c.blacklisted = 1"
    params = []
    if folder_name is not None:
        where += " AND g.category = ?"
        params.append(folder_name)
    with get_connection() as conn:
        row = conn.execute(f"""
            SELECT
                COUNT(CASE WHEN i.id IS NULL     THEN 1 END) AS purgeable,
                COUNT(CASE WHEN i.id IS NOT NULL THEN 1 END) AS installed
            FROM games g
            JOIN categories c ON c.folder_name = g.category
            LEFT JOIN installs i ON i.game_id = g.id
            WHERE {where}
        """, params).fetchone()
    return {"purgeable": row["purgeable"] or 0, "installed": row["installed"] or 0}


def count_games_in_category(folder_name: str) -> dict:
    """Same shape as count_blacklisted_games(), but for a category that
    isn't flagged blacklisted yet (used for the pre-blacklist confirmation)."""
    with get_connection() as conn:
        row = conn.execute("""
            SELECT
                COUNT(CASE WHEN i.id IS NULL     THEN 1 END) AS purgeable,
                COUNT(CASE WHEN i.id IS NOT NULL THEN 1 END) AS installed
            FROM games g
            LEFT JOIN installs i ON i.game_id = g.id
            WHERE g.category = ?
        """, (folder_name,)).fetchone()
    return {"purgeable": row["purgeable"] or 0, "installed": row["installed"] or 0}


def purge_blacklisted_games(folder_name: Optional[str] = None) -> int:
    """
    Delete games in blacklisted categories (or one specific blacklisted
    category). Foreign keys cascade to metadata, game_state, game_addons,
    game_tags, collection_games, version_trackers and notifications.

    Games with an installs row are SKIPPED — deleting them would orphan the
    .desktop file / Wine prefix on disk. Returns rows deleted. The caller is
    responsible for dbsafety.backup_now() first.
    """
    where = "c.blacklisted = 1"
    params = []
    if folder_name is not None:
        where += " AND g.category = ?"
        params.append(folder_name)
    with get_connection() as conn:
        cur = conn.execute(f"""
            DELETE FROM games
            WHERE id IN (
                SELECT g.id
                FROM games g
                JOIN categories c ON c.folder_name = g.category
                WHERE {where}
                  AND NOT EXISTS (SELECT 1 FROM installs i WHERE i.game_id = g.id)
            )
        """, params)
        return cur.rowcount


def get_blacklisted_categories() -> set:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT folder_name FROM categories WHERE blacklisted=1"
        ).fetchall()
        return {r["folder_name"] for r in rows}


# -- Helpers for scanner.reclassify_category() --------------------------------

def get_games_in_category(folder_name: str) -> list:
    """(id, folder_name, nas_path) for every game already in a category."""
    with get_connection() as conn:
        return conn.execute(
            "SELECT id, folder_name, nas_path FROM games WHERE category=?",
            (folder_name,)
        ).fetchall()


def update_game_classification(game_id: int, file_type: str,
                               archive_name, size_bytes: int, install_tag: str):
    """Overwrite how a game was classified (no other column is touched).
    Used when a category's platform changes, so the games already scanned get
    the right install_tag without waiting for a full rescan."""
    with get_connection() as conn:
        conn.execute(
            "UPDATE games SET file_type=?, archive_name=?, size_bytes=?, "
            "install_tag=?, install_tag_override=0 WHERE id=?",
            (file_type, archive_name, size_bytes, install_tag, game_id)
        )


def is_game_category_blacklisted(game_id: int) -> bool:
    """
    Return True if the game's category is currently blacklisted.
    Used by VersionTrackerDialog to block checks on blacklisted games.
    """
    with get_connection() as conn:
        row = conn.execute("""
            SELECT c.blacklisted
            FROM games g
            LEFT JOIN categories c ON c.folder_name = g.category
            WHERE g.id = ?
        """, (game_id,)).fetchone()
        if not row:
            return False
        return bool(row["blacklisted"])
