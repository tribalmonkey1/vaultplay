"""db.notifications — split from the former monolithic db.py (code unchanged)."""


import json
import logging
import sqlite3
from typing import Optional


log = logging.getLogger(__name__)


from db.core import get_connection
from db.settings import get_setting, set_setting


# ── Notifications ───────────────────────────────────────────────────────────
# Spec: Notion → Features → Fully Planned → Notifications.
#
# Five types: version_update (grouped, game_id=NULL, update-in-place — see
# upsert_version_update_notification()), protondb_change / save_backup_failed /
# corrupted_archive (individual per game, deduped against unread rows of the
# same type+game), scan_summary (system-level, always a fresh row — a
# point-in-time event with no "same as before" to compare against).
#
# Read vs dismissed are separate concepts (per spec): mark_all_read() just
# flips is_read so the badge resets while the row still shows in the panel;
# dismiss_notification() actually deletes the row.

def add_notification(type: str, title: str, message: str,
                     game_id: Optional[int] = None, dedup: bool = True) -> Optional[int]:
    """
    Insert a notification row.

    dedup=True (default): only inserts if there's no existing UNREAD notification
    of the same type for the same game_id — this is what keeps protondb_change,
    save_backup_failed, and corrupted_archive from piling up duplicates while an
    existing one is still unread. Returns that existing row's id instead of
    inserting a new one.

    dedup=False: always inserts a fresh row — used for scan_summary, which is a
    point-in-time event with no natural "same as before" to compare against.

    Not used for the grouped version_update type — see
    upsert_version_update_notification() below for that update-in-place case.

    Returns the notification id (existing or newly created).
    """
    with get_connection() as conn:
        if dedup:
            # "game_id IS ?" (not "=") so this also matches correctly when
            # game_id is None (system-level notifications) — SQLite's "=" never
            # matches NULL, "IS" does.
            existing = conn.execute(
                "SELECT id FROM notifications WHERE type=? AND is_read=0 AND game_id IS ?",
                (type, game_id)
            ).fetchone()
            if existing:
                return existing["id"]
        cur = conn.execute("""
            INSERT INTO notifications (game_id, type, title, message, is_read)
            VALUES (?, ?, ?, ?, 0)
        """, (game_id, type, title, message))
        return cur.lastrowid


def upsert_version_update_notification(game_ids: list) -> None:
    """
    Grouped version_update notification — ONE aggregate row ("N games have
    version updates available"), game_id=NULL, updated in place rather than
    duplicated. Per spec: "only update if the set of games with updates
    actually changed."

    Since the notifications table itself carries no fingerprint column, the
    last-seen game-id set is tracked in a settings key
    (notif_version_update_ids) — same pattern as version_check_last_run_at
    elsewhere in this file for small pieces of cross-session state that don't
    warrant their own column.

    No-ops entirely if the set is identical to last time (including staying
    empty). If the set is newly empty (no games have updates anymore), any
    existing grouped notification is left as history rather than deleted —
    this function only ever creates or updates, never removes.
    """
    ids_sorted = sorted(set(game_ids))
    key = "notif_version_update_ids"
    try:
        prev_ids = sorted(json.loads(get_setting(key, "[]")))
    except (json.JSONDecodeError, TypeError, ValueError):
        prev_ids = []

    if ids_sorted == prev_ids:
        return

    set_setting(key, json.dumps(ids_sorted))

    if not ids_sorted:
        return

    n = len(ids_sorted)
    title = "Version Updates Available"
    message = f"{n} game{'s' if n != 1 else ''} have version updates available."

    with get_connection() as conn:
        existing = conn.execute("""
            SELECT id FROM notifications
            WHERE type='version_update' AND game_id IS NULL
            ORDER BY created_at DESC LIMIT 1
        """).fetchone()
        if existing:
            conn.execute("""
                UPDATE notifications
                SET title=?, message=?, is_read=0, created_at=datetime('now')
                WHERE id=?
            """, (title, message, existing["id"]))
        else:
            conn.execute("""
                INSERT INTO notifications (game_id, type, title, message, is_read)
                VALUES (NULL, 'version_update', ?, ?, 0)
            """, (title, message))


def get_notifications(limit: int = 50) -> list:
    """Return notifications newest-first, most recent `limit` rows."""
    with get_connection() as conn:
        return conn.execute("""
            SELECT * FROM notifications ORDER BY created_at DESC, id DESC LIMIT ?
        """, (limit,)).fetchall()


def get_notification_by_id(notification_id: int) -> Optional[sqlite3.Row]:
    """
    Return a single notifications row by id, or None.

    Used when a caller needs to know a notification's type/title before
    dismissing it — specifically AppImage Self-Update Check's app_update
    type, where dismissing the notification must record that version as
    skipped_app_version (see ui/library_view.py's NotificationPanel._on_dismiss).
    """
    with get_connection() as conn:
        return conn.execute(
            "SELECT * FROM notifications WHERE id=?", (notification_id,)
        ).fetchone()


def get_unread_count() -> int:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM notifications WHERE is_read=0"
        ).fetchone()
        return row["n"] if row else 0


def mark_all_read() -> None:
    """Flip every unread notification to read — badge resets to 0. Rows are
    NOT deleted; see dismiss_notification()/clear_all_notifications() for
    that. Called when the notification dropdown panel opens."""
    with get_connection() as conn:
        conn.execute("UPDATE notifications SET is_read=1 WHERE is_read=0")


def dismiss_notification(notification_id: int) -> None:
    """Permanently remove one notification (the panel's per-row ✕ button)."""
    with get_connection() as conn:
        conn.execute("DELETE FROM notifications WHERE id=?", (notification_id,))


def clear_all_notifications() -> None:
    """Permanently remove every notification (the panel's 'Clear all' button)."""
    with get_connection() as conn:
        conn.execute("DELETE FROM notifications")
