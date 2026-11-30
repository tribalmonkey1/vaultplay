"""db.tags — split from the former monolithic db.py (code unchanged)."""


import logging
import sqlite3
from typing import Optional


log = logging.getLogger(__name__)


from db.core import get_connection


# ── Tags ──────────────────────────────────────────────────────────────────
# Spec: Notion → Features → Fully Planned → Tags.
#
# Global pool: one "horror" tag shared across every game regardless of
# category. Sources: auto-imported from IGDB genres during metadata fetch
# (see metadata.sync_tags_from_genres()), or user-created via the game
# detail tag input / metadata editor.

def _normalize_tag_name(name: str) -> str:
    return (name or "").strip()


def resolve_tag_rename(name: str) -> str:
    """Follow tag_renames to the canonical name for a tag, if one exists."""
    name = _normalize_tag_name(name)
    with get_connection() as conn:
        row = conn.execute(
            "SELECT canonical FROM tag_renames WHERE original=?", (name,)
        ).fetchone()
    return row["canonical"] if row else name


def get_tag_by_name(name: str) -> Optional[sqlite3.Row]:
    name = _normalize_tag_name(name)
    with get_connection() as conn:
        return conn.execute("SELECT * FROM tags WHERE name=?", (name,)).fetchone()


def get_or_create_tag(name: str, *, auto_import: bool = False) -> Optional[sqlite3.Row]:
    """
    Resolve a tag by canonical name (via tag_renames), creating it if it
    doesn't exist yet.

    auto_import=True (IGDB genre import path): if the resolved tag is
    suppressed (user-deleted), returns None and creates nothing — per spec,
    "future auto-imports that would create this tag are silently blocked."
    Never un-suppresses a tag; only Settings → Tags → Reinstate does that.

    auto_import=False (user explicitly typed/picked a tag): a suppressed
    tag is still returned/attachable rather than blocked — the user typing
    the exact name of a previously-deleted tag reads as a deliberate
    re-creation, not an auto-import resurrection. This does NOT clear the
    suppressed flag itself, so it stays out of future auto-import until
    explicitly reinstated. Undecided edge case in the spec — revisit if
    this proves surprising in practice.
    """
    canonical = resolve_tag_rename(name)
    if not canonical:
        return None
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM tags WHERE name=?", (canonical,)).fetchone()
        if row:
            if auto_import and row["suppressed"]:
                return None
            return row
        conn.execute("INSERT INTO tags (name, suppressed) VALUES (?, 0)", (canonical,))
        return conn.execute("SELECT * FROM tags WHERE name=?", (canonical,)).fetchone()


def add_tag_to_game(game_id: int, tag_id: int):
    with get_connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO game_tags (game_id, tag_id) VALUES (?, ?)",
            (game_id, tag_id)
        )


def remove_tag_from_game(game_id: int, tag_id: int):
    """Removes only this game's association. The tag itself still exists
    globally — see delete_tag() to remove a tag from every game."""
    with get_connection() as conn:
        conn.execute(
            "DELETE FROM game_tags WHERE game_id=? AND tag_id=?",
            (game_id, tag_id)
        )


def get_tags_for_game(game_id: int) -> list:
    with get_connection() as conn:
        return conn.execute("""
            SELECT t.* FROM tags t
            JOIN game_tags gt ON gt.tag_id = t.id
            WHERE gt.game_id = ? AND t.suppressed = 0
            ORDER BY t.name COLLATE NOCASE
        """, (game_id,)).fetchall()


def get_all_tags(include_suppressed: bool = False) -> list:
    """Non-suppressed tags with a live usage count, for the sidebar and
    Settings → Tags. include_suppressed=True is used by the Settings page's
    active-tags list rendering path (it queries suppressed separately via
    get_suppressed_tags() below, so this flag is mostly for completeness)."""
    where = "" if include_suppressed else "WHERE t.suppressed = 0"
    with get_connection() as conn:
        return conn.execute(f"""
            SELECT t.*, COUNT(gt.game_id) AS usage_count
            FROM tags t
            LEFT JOIN game_tags gt ON gt.tag_id = t.id
            {where}
            GROUP BY t.id
            ORDER BY t.name COLLATE NOCASE
        """).fetchall()


def get_suppressed_tags() -> list:
    with get_connection() as conn:
        return conn.execute(
            "SELECT * FROM tags WHERE suppressed=1 ORDER BY name COLLATE NOCASE"
        ).fetchall()


def rename_tag(tag_id: int, new_name: str):
    """
    Global rename — updates the tag's own name and remembers the mapping so
    a future auto-import of the OLD name resolves to the new canonical name
    instead of creating a duplicate. Games keeping the tag need no change
    (game_tags references tag_id, never name).
    """
    new_name = _normalize_tag_name(new_name)
    if not new_name:
        return
    with get_connection() as conn:
        row = conn.execute("SELECT name FROM tags WHERE id=?", (tag_id,)).fetchone()
        if not row or row["name"] == new_name:
            return
        old_name = row["name"]
        conn.execute("UPDATE tags SET name=? WHERE id=?", (new_name, tag_id))
        conn.execute("""
            INSERT INTO tag_renames (original, canonical) VALUES (?, ?)
            ON CONFLICT(original) DO UPDATE SET canonical = excluded.canonical
        """, (old_name, new_name))
        # Re-point any earlier rename chain that resolved TO the old name —
        # otherwise a rename-of-a-rename would leave a stale intermediate
        # canonical value in tag_renames.
        conn.execute(
            "UPDATE tag_renames SET canonical=? WHERE canonical=?",
            (new_name, old_name)
        )


def delete_tag(tag_id: int) -> int:
    """
    Removes this tag from every game and marks it suppressed so future
    auto-imports don't silently recreate it. Returns the number of games it
    was removed from, for the confirmation prompt's game count.
    """
    with get_connection() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM game_tags WHERE tag_id=?", (tag_id,)
        ).fetchone()
        count = row["n"] if row else 0
        conn.execute("DELETE FROM game_tags WHERE tag_id=?", (tag_id,))
        conn.execute("UPDATE tags SET suppressed=1 WHERE id=?", (tag_id,))
        return count


def reinstate_tag(tag_id: int):
    """Un-suppresses a tag so it can be auto-created again on future
    metadata fetches. Does NOT retroactively re-add it to any game."""
    with get_connection() as conn:
        conn.execute("UPDATE tags SET suppressed=0 WHERE id=?", (tag_id,))


def get_games_with_all_tags(tag_ids: list) -> set:
    """
    Group C tag filter — AND logic, per spec: a game must have ALL of
    tag_ids to match. Empty input returns an empty set; callers should
    treat 'no tags selected' as 'no tag filter' and skip calling this.
    """
    if not tag_ids:
        return set()
    placeholders = ",".join("?" * len(tag_ids))
    with get_connection() as conn:
        rows = conn.execute(f"""
            SELECT game_id FROM game_tags
            WHERE tag_id IN ({placeholders})
            GROUP BY game_id
            HAVING COUNT(DISTINCT tag_id) = ?
        """, (*tag_ids, len(tag_ids))).fetchall()
    return {r["game_id"] for r in rows}
