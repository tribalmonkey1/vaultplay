"""Persistence and deduplication for the library and wishlist bell."""

import json
import sqlite3
from typing import Optional

from db.core import get_connection


def add_notification(type: str, title: str, message: str,
                     game_id: Optional[int] = None, dedup: bool = True) -> int:
    """Keep one unread row per type and game, updating changed details.
    Point-in-time events (e.g. scan summaries) pass dedup=False."""
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        return _add(conn, type, title, message, game_id, dedup)


def _add(conn, kind, title, message, game_id=None, dedup=True):
    if dedup:
        existing = conn.execute("""
            SELECT id, title, message FROM notifications
            WHERE type=? AND is_read=0 AND game_id IS ?
        """, (kind, game_id)).fetchone()
        if existing:
            if (existing["title"], existing["message"]) != (title, message):
                conn.execute("""
                    UPDATE notifications SET title=?, message=?, created_at=datetime('now')
                    WHERE id=?
                """, (title, message, existing["id"]))
            return existing["id"]
    return conn.execute("""
        INSERT INTO notifications (game_id, type, title, message)
        VALUES (?, ?, ?, ?)
    """, (game_id, kind, title, message)).lastrowid


def add_scan_notifications(new, corrupted, nas_updates):
    """Commit scan alerts and their version markers together in one batch."""
    from db.versions import mark_nas_update_notified
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if new:
            _add(conn, "scan_summary", "Scan Complete",
                 f"Scan found {new} new game{'s' if new != 1 else ''}.", dedup=False)
        for archive in corrupted:
            gid = archive["game_id"]
            if conn.execute("SELECT 1 FROM active_games WHERE id=?", (gid,)).fetchone():
                _add(conn, "corrupted_archive", "Archive listing unavailable",
                     f"Run Verify Archive to check for damage, missing tools or a password. {archive['nas_path']}", gid)
        for gid, title, nas, installed in nas_updates:
            if mark_nas_update_notified(gid, nas, conn=conn):
                _add(conn, "nas_update", f"Update on your NAS: {title}",
                     f"{nas} is on your NAS (installed: {installed}).", gid, dedup=False)


def sync_app_update_notification(version="", message=""):
    """Keep just the current release, preserving read status across launches."""
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        skipped = conn.execute(
            "SELECT value FROM settings WHERE key='skipped_app_version'").fetchone()
        if not version or (skipped and skipped[0] == version):
            conn.execute("DELETE FROM notifications WHERE type='app_update'")
            return
        title = f"Update Available: v{version}"
        existing = conn.execute("""
            SELECT id FROM notifications WHERE type='app_update' AND title=?
            ORDER BY id DESC LIMIT 1
        """, (title,)).fetchone()
        conn.execute("DELETE FROM notifications WHERE type='app_update' AND id IS NOT ?",
                     (existing[0] if existing else None,))
        if not existing:
            _add(conn, "app_update", title, message, dedup=False)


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
    with get_connection() as conn:
        # Commit the fingerprint with the row. If the write fails, a later
        # check must still be able to notify about the same games.
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        try:
            prev_ids = sorted(json.loads(row["value"])) if row else []
        except (TypeError, ValueError):
            prev_ids = []
        if ids_sorted == prev_ids:
            return
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                     (key, json.dumps(ids_sorted)))
        if not ids_sorted:
            return

        n = len(ids_sorted)
        title = "Version Updates Available"
        message = ("1 game has a version update available." if n == 1
                   else f"{n} games have version updates available.")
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


# Hide a removed game's alerts along with its other data. Undo restores
# both their visibility and their original read state.
_VISIBLE = "(game_id IS NULL OR game_id IN (SELECT id FROM active_games))"


def get_notifications(limit: int = 50) -> list:
    """Return notifications newest-first, most recent `limit` rows."""
    with get_connection() as conn:
        return conn.execute(f"""
            SELECT * FROM notifications WHERE {_VISIBLE} ORDER BY created_at DESC, id DESC LIMIT ?
        """, (limit,)).fetchall()


def open_notification_page(limit: int = 50) -> list:
    """Take a snapshot and mark only its rows read in the same transaction.
    Prioritize unread rows so older alerts can surface on the next open.
    Return the original read flags for highlighting.
    """
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(f"""
            SELECT * FROM notifications WHERE {_VISIBLE}
            ORDER BY is_read, created_at DESC, id DESC LIMIT ?
        """, (limit,)).fetchall()
        conn.executemany("UPDATE notifications SET is_read=1 WHERE id=?",
                         ((r["id"],) for r in rows if not r["is_read"]))
        return rows


def get_notification_by_id(notification_id: int) -> Optional[sqlite3.Row]:
    with get_connection() as conn:
        return conn.execute(
            f"SELECT * FROM notifications WHERE id=? AND {_VISIBLE}", (notification_id,)
        ).fetchone()


def get_unread_count() -> int:
    with get_connection() as conn:
        row = conn.execute(
            f"SELECT COUNT(*) AS n FROM notifications WHERE is_read=0 AND {_VISIBLE}"
        ).fetchone()
        return row["n"] if row else 0


def mark_all_read() -> None:
    """Explicitly acknowledge every notification, including older pages."""
    with get_connection() as conn:
        conn.execute(f"UPDATE notifications SET is_read=1 WHERE is_read=0 AND {_VISIBLE}")


def _skip_app_release(conn, notification_id=None):
    from core.update_check import extract_version_from_title
    row = conn.execute("""
        SELECT title FROM notifications WHERE type='app_update' AND (? IS NULL OR id=?)
        ORDER BY id DESC LIMIT 1
    """, (notification_id, notification_id)).fetchone()
    version = extract_version_from_title(row[0]) if row else None
    if version:
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('skipped_app_version', ?)",
                     (version,))


def dismiss_notification(notification_id: int) -> None:
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _skip_app_release(conn, notification_id)
        conn.execute("DELETE FROM notifications WHERE id=?", (notification_id,))


def clear_all_notifications() -> None:
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _skip_app_release(conn)
        conn.execute("DELETE FROM notifications")
