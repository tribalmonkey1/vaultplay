"""db.addons — split from the former monolithic db.py (code unchanged)."""


import logging
from typing import Optional


log = logging.getLogger(__name__)


from db.core import get_connection


# ── game_addons helpers (Update & DLC Install Support) ────────────────────────

VALID_ADDON_TYPES = frozenset({"update", "installable_dlc", "bonus", "crackfix"})


def upsert_addon(game_id: int, addon_type: str, nas_path: str,
                 archive_name: Optional[str], file_type: Optional[str],
                 size_bytes: int = 0,
                 detected_version_dotted: Optional[str] = None,
                 detected_version_plain: Optional[str] = None,
                 detected_version_date: Optional[str] = None) -> int:
    """
    Create or refresh a game_addons row. Called by scanner.py once per
    detected update/DLC/bonus/crackfix file or folder on every scan pass —
    upserting refreshes last_scanned, which is what prune_stale_addons()
    uses afterward to remove rows for anything no longer found on the NAS.

    Re-detecting a version on an existing row OVERWRITES the stored
    detected_version_* fields — unlike installed_version_* on `installs`,
    these represent "what's on the NAS right now", not a monotonic history.
    """
    if addon_type not in VALID_ADDON_TYPES:
        raise ValueError(f"Invalid addon_type: {addon_type!r}. "
                         f"Must be one of {sorted(VALID_ADDON_TYPES)}")
    with get_connection() as conn:
        if archive_name is None:
            # SQLite treats two NULLs as distinct in a unique index.
            existing = conn.execute("""SELECT id FROM game_addons WHERE game_id=?
                    AND nas_path=? AND archive_name IS NULL""", (game_id, nas_path)).fetchone()
            if existing:
                conn.execute("""UPDATE game_addons SET addon_type=?,file_type=?,size_bytes=?,
                    detected_version_dotted=?,detected_version_plain=?,detected_version_date=?,
                    last_scanned=datetime('now') WHERE id=?""", (addon_type, file_type, size_bytes,
                    detected_version_dotted, detected_version_plain, detected_version_date, existing[0]))
                return existing[0]
        conn.execute("""
            INSERT INTO game_addons
                (game_id, addon_type, nas_path, archive_name, file_type,
                 size_bytes, detected_version_dotted, detected_version_plain,
                 detected_version_date, last_scanned)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
            ON CONFLICT(game_id, nas_path, archive_name) DO UPDATE SET
                addon_type               = excluded.addon_type,
                file_type                = excluded.file_type,
                size_bytes                = excluded.size_bytes,
                detected_version_dotted   = excluded.detected_version_dotted,
                detected_version_plain    = excluded.detected_version_plain,
                detected_version_date     = excluded.detected_version_date,
                last_scanned               = datetime('now')
        """, (game_id, addon_type, nas_path, archive_name, file_type,
              size_bytes, detected_version_dotted, detected_version_plain,
              detected_version_date))
        row = conn.execute("""
            SELECT id FROM game_addons
            WHERE game_id=? AND nas_path=? AND archive_name IS ?
        """, (game_id, nas_path, archive_name)).fetchone()
        return row["id"]


def get_addons_for_game(game_id: int, addon_type: Optional[str] = None) -> list:
    """
    Return game_addons rows for a game, optionally filtered to one addon_type.
    Ordered by detected version where meaningful (updates/installable_dlc are
    typically consumed in ascending version order for incremental application —
    callers needing that order should sort using version_check.sort_key /
    date_sort_key on the appropriate column, since SQL text sort isn't correct
    for version comparison).
    """
    with get_connection() as conn:
        if addon_type:
            return conn.execute("""
                SELECT * FROM game_addons
                WHERE game_id=? AND addon_type=?
                ORDER BY archive_name COLLATE NOCASE
            """, (game_id, addon_type)).fetchall()
        return conn.execute("""
            SELECT * FROM game_addons
            WHERE game_id=?
            ORDER BY addon_type, archive_name COLLATE NOCASE
        """, (game_id,)).fetchall()


def mark_addon_installed(addon_id: int, installed: bool = True):
    with get_connection() as conn:
        conn.execute("""
            UPDATE game_addons
            SET installed = ?, installed_at = CASE WHEN ? THEN datetime('now') ELSE installed_at END
            WHERE id = ?
        """, (1 if installed else 0, 1 if installed else 0, addon_id))


def prune_stale_addons(game_id: int, scan_started_at: str):
    """
    Delete game_addons rows for this game whose last_scanned is older than
    scan_started_at — meaning the current scan pass upserted everything it
    found (refreshing last_scanned to "now") but this row wasn't touched,
    so its backing archive/folder is no longer on the NAS.

    scan_started_at should be an ISO datetime string captured by the caller
    BEFORE it began upserting this game's addons, so the comparison can't
    accidentally match rows the current pass just wrote.
    Safe to call unconditionally after each game's addon scan completes —
    nothing else references a game_addons row, so pruning is not risky the
    way deleting a `games` row would be (see set_game_missing_from_nas
    for why base games are flagged instead of deleted).
    """
    with get_connection() as conn:
        conn.execute("""
            DELETE FROM game_addons
            WHERE game_id = ? AND last_scanned < ?
        """, (game_id, scan_started_at))
