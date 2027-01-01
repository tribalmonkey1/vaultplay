"""db.play_state — split from the former monolithic db.py (code unchanged)."""


import json
import logging
import sqlite3
from typing import Optional


log = logging.getLogger(__name__)


from db.core import get_connection


# ── game_state helpers ────────────────────────────────────────────────────────

def get_game_state(game_id: int) -> Optional[sqlite3.Row]:
    """Return the game_state row for a game, or None if not found."""
    with get_connection() as conn:
        return conn.execute(
            "SELECT * FROM game_state WHERE game_id=?", (game_id,)
        ).fetchone()


def set_favorite(game_id: int, favorite: bool):
    """
    Mark or unmark a game as a favorite.
    Favorites and hidden are mutually exclusive — favoriting a hidden game
    un-hides it automatically.
    """
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO game_state (game_id, is_favorite, is_hidden)
            VALUES (?, ?, 0)
            ON CONFLICT(game_id) DO UPDATE SET
                is_favorite = excluded.is_favorite,
                is_hidden   = CASE WHEN excluded.is_favorite = 1
                                   THEN 0
                                   ELSE game_state.is_hidden END
        """, (game_id, 1 if favorite else 0))


def set_hidden(game_id: int, hidden: bool):
    """
    Mark or unmark a game as hidden.
    Hiding a favorited game un-favorites it automatically.
    """
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO game_state (game_id, is_hidden, is_favorite)
            VALUES (?, ?, 0)
            ON CONFLICT(game_id) DO UPDATE SET
                is_hidden   = excluded.is_hidden,
                is_favorite = CASE WHEN excluded.is_hidden = 1
                                   THEN 0
                                   ELSE game_state.is_favorite END
        """, (game_id, 1 if hidden else 0))


VALID_COMPLETION_STATUSES = frozenset({"unplayed", "in_progress", "completed", "abandoned"})


def set_completion_status(game_id: int, status: str):
    """
    Set the completion status for a game.
    status must be one of: 'unplayed', 'in_progress', 'completed', 'abandoned'.
    """
    if status not in VALID_COMPLETION_STATUSES:
        raise ValueError(f"Invalid completion status: {status!r}. "
                         f"Must be one of {sorted(VALID_COMPLETION_STATUSES)}")
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO game_state (game_id, completion_status)
            VALUES (?, ?)
            ON CONFLICT(game_id) DO UPDATE SET
                completion_status = excluded.completion_status
        """, (game_id, status))


def add_playtime(game_id: int, minutes: int):
    """
    Add minutes to a game's total playtime and update last_played to now.
    minutes must be positive. Silently ignored if zero or negative.
    """
    if minutes <= 0:
        return
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO game_state (game_id, playtime_minutes, last_played)
            VALUES (?, ?, datetime('now'))
            ON CONFLICT(game_id) DO UPDATE SET
                playtime_minutes = game_state.playtime_minutes + excluded.playtime_minutes,
                last_played      = datetime('now')
        """, (game_id, minutes))


def set_sort_name(game_id: int, sort_name: Optional[str]):
    """
    Set or clear a custom sort name override for a game.
    Pass None to revert to automatic title-based sorting.
    """
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO game_state (game_id, sort_name)
            VALUES (?, ?)
            ON CONFLICT(game_id) DO UPDATE SET
                sort_name = excluded.sort_name
        """, (game_id, sort_name))


# ── Per-Game Notes helpers ──────────────────────────────────────────────────────
# Plain freetext, unlimited length, stored in game_state.notes. NULL = no
# notes at all. Survives uninstall — game_state is never deleted when a
# game is uninstalled, only when the game itself is removed from the NAS
# and its games row is deleted (cascades).

def get_notes(game_id: int) -> Optional[str]:
    """Return the stored notes text for a game, or None if never set."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT notes FROM game_state WHERE game_id=?", (game_id,)
        ).fetchone()
    return row["notes"] if row else None


def set_notes(game_id: int, notes: Optional[str]):
    """
    Save notes text for a game. An empty/whitespace-only string is stored
    as NULL (clears any existing notes) rather than as an empty string —
    this keeps "no notes" a single, unambiguous state matching
    get_notes()'s None return and the placeholder-text UI behavior.
    """
    value = notes.strip() if notes else None
    value = value if value else None
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO game_state (game_id, notes)
            VALUES (?, ?)
            ON CONFLICT(game_id) DO UPDATE SET
                notes = excluded.notes
        """, (game_id, value))


# ── Launch Options helpers ─────────────────────────────────────────────────────
# Storage contract: game_state.launch_options holds ONLY the keys that differ
# from launch_options.py's static/computed defaults — never a full snapshot.
# NULL/empty column = no overrides at all. See launch_options.py for the
# default values, merge logic, and command-construction that consumes this.

def get_launch_option_overrides(game_id: int) -> dict:
    """
    Return the raw stored overrides dict for a game (NOT merged with
    defaults — see launch_options.get_effective_options() for that).
    Returns {} if the game has no overrides stored yet, or if the stored
    JSON is unparseable (never raises — a corrupt blob should fall back to
    defaults, not crash the caller).
    """
    with get_connection() as conn:
        row = conn.execute(
            "SELECT launch_options FROM game_state WHERE game_id=?", (game_id,)
        ).fetchone()
    if not row or not row["launch_options"]:
        return {}
    try:
        data = json.loads(row["launch_options"])
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def set_launch_option_overrides(game_id: int, overrides: dict):
    """
    Store the overrides dict for a game, replacing whatever was there
    before (callers pass the full diff-from-defaults dict — this is not a
    partial-update merge like update_install_fields()). Passing an empty
    dict stores NULL, restoring the "no overrides" state rather than an
    empty-but-present '{}' string, so get_launch_option_overrides() and a
    fresh game read the same way.
    """
    with get_connection() as conn:
        write_launch_overrides(conn, game_id, overrides)


def write_launch_overrides(conn, game_id, overrides):
    """Commit launcher settings in the same transaction as the command."""
    conn.execute("""
        INSERT INTO game_state (game_id, launch_options) VALUES (?, ?)
        ON CONFLICT(game_id) DO UPDATE SET launch_options = excluded.launch_options
    """, (game_id, json.dumps(overrides) if overrides else None))


# ── Save Backup helpers ────────────────────────────────────────────────────────

def set_default_save_profile(game_id: int, key: Optional[str]):
    """A launch preference belongs to the game on this PC, separate from its current link."""
    with get_connection() as conn:
        result = conn.execute("UPDATE game_state SET default_save_profile=? WHERE game_id=?",
                              (key, game_id))
        if not result.rowcount:
            raise ValueError("This game no longer has a linked save.")


def get_save_paths(game_id: int) -> dict:
    """
    Return {"save_path": str|None, "save_source_path": str|None} for a game.
    save_path is the canonical backed-up location; save_source_path is the
    in-Wine-prefix path that's symlinked to it. Both None if Save Backup
    has never successfully linked a save for this game.
    """
    with get_connection() as conn:
        row = conn.execute(
            "SELECT save_path, save_source_path FROM game_state WHERE game_id=?",
            (game_id,)
        ).fetchone()
    if not row:
        return {"save_path": None, "save_source_path": None}
    return {"save_path": row["save_path"], "save_source_path": row["save_source_path"]}


def set_save_paths(game_id: int, save_path: Optional[str] = None,
                   save_source_path: Optional[str] = None, *, default_profile=None):
    """
    Set the canonical save path and/or the in-prefix symlink source path
    for a game. Only the field(s) passed are written — None leaves that
    column unchanged, matching set_installed_version()'s partial-update
    contract elsewhere in this file.
    """
    updates = []
    params  = []
    if save_path is not None:
        updates.append("save_path=?"); params.append(save_path)
    if save_source_path is not None:
        updates.append("save_source_path=?"); params.append(save_source_path)
    if default_profile is not None:
        updates.append("default_save_profile=?")
        params.append(default_profile)
    if not updates:
        return
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO game_state (game_id) VALUES (?)
            ON CONFLICT(game_id) DO NOTHING
        """, (game_id,))
        params.append(game_id)
        conn.execute(
            f"UPDATE game_state SET {', '.join(updates)} WHERE game_id=?",
            params
        )


# ── Save extras (achievements/stats/leaderboards) helpers ─────────────────────

def get_save_extra_paths(game_id: int) -> list:
    """[{'source_path', 'canonical_path'}, ...] for a game's linked extra files."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT source_path, canonical_path FROM game_save_extras WHERE game_id=?",
            (game_id,)).fetchall()
    return [{"source_path": r["source_path"], "canonical_path": r["canonical_path"]}
            for r in rows]


def add_save_extra_path(game_id: int, source_path: str, canonical_path: str):
    """Record (or update) one linked extra file."""
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO game_save_extras (game_id, source_path, canonical_path)
            VALUES (?, ?, ?)
            ON CONFLICT(game_id, source_path) DO UPDATE SET
                canonical_path = excluded.canonical_path
        """, (game_id, source_path, canonical_path))
