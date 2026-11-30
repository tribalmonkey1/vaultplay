"""db.game_collections — split from the former monolithic db.py (code unchanged)."""


import logging
import sqlite3
from typing import Optional


log = logging.getLogger(__name__)


from db.core import get_connection


# ── Collections / Playlists ───────────────────────────────────────────────────
# Spec: Notion → Features → Fully Planned → Collections / Playlists.
#
# Two locks, both default UNLOCKED:
#   Lock A (collections.sort_order, toggled via the collections_sidebar_locked
#           setting) — sidebar collection ordering.
#   Lock B (collections.game_order_locked, per-collection)
#     — in-collection game ordering.
#
# New collections are always appended to the bottom of the sidebar list;
# new games added to a collection are always appended to the end of that
# collection's game order — the curated order is never disrupted by an
# addition (see add_game_to_collection() / create_collection()).

def get_collections() -> list:
    """Return all collections ordered by sidebar sort_order, for sidebar display."""
    with get_connection() as conn:
        return conn.execute(
            "SELECT * FROM collections ORDER BY sort_order, id"
        ).fetchall()


def get_collection(collection_id: int) -> Optional[sqlite3.Row]:
    with get_connection() as conn:
        return conn.execute(
            "SELECT * FROM collections WHERE id=?", (collection_id,)
        ).fetchone()


def create_collection(name: str) -> int:
    """Create a new collection, appended to the end of the sidebar order —
    'new collections appear at the bottom by default' per spec."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(sort_order), -1) AS m FROM collections"
        ).fetchone()
        next_order = (row["m"] if row and row["m"] is not None else -1) + 1
        cur = conn.execute(
            "INSERT INTO collections (name, sort_order) VALUES (?, ?)",
            (name, next_order)
        )
        return cur.lastrowid


def create_collection_with_game(name: str, game_id: int) -> int:
    """'+ New Collection…' inline creation from the Add to Collection
    submenu — creates the collection and adds the game in one step."""
    collection_id = create_collection(name)
    add_game_to_collection(collection_id, game_id)
    return collection_id


def rename_collection(collection_id: int, name: str):
    name = name.strip()
    if not name:
        return
    with get_connection() as conn:
        conn.execute(
            "UPDATE collections SET name=? WHERE id=?", (name, collection_id)
        )


def delete_collection(collection_id: int):
    """Delete a collection. Cascades to collection_games only — games
    themselves are never removed from the library ('Games will not be
    removed from your library' per the confirmation dialog copy)."""
    with get_connection() as conn:
        conn.execute("DELETE FROM collections WHERE id=?", (collection_id,))


def set_collection_game_order_locked(collection_id: int, locked: bool):
    """Lock B toggle — per-collection game-order lock."""
    with get_connection() as conn:
        conn.execute(
            "UPDATE collections SET game_order_locked=? WHERE id=?",
            (1 if locked else 0, collection_id)
        )


def reorder_collections(ordered_ids: list):
    """Persist a new sidebar order (Lock A) — ordered_ids is the FULL list
    of collection ids in their new display order."""
    with get_connection() as conn:
        for i, cid in enumerate(ordered_ids):
            conn.execute(
                "UPDATE collections SET sort_order=? WHERE id=?", (i, cid)
            )


def get_collection_game_count(collection_id: int) -> int:
    """Live count for the sidebar's game-count badge — includes hidden
    games (the badge reflects true membership; hidden games are only
    excluded from the collection's rendered tile view, per spec)."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM collection_games WHERE collection_id=?",
            (collection_id,)
        ).fetchone()
        return row["n"] if row else 0


def get_collection_ids_for_game(game_id: int) -> set:
    """Return the set of collection_ids this game currently belongs to —
    used to render checkmarks in the 'Add to Collection' submenu."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT collection_id FROM collection_games WHERE game_id=?",
            (game_id,)
        ).fetchall()
        return {r["collection_id"] for r in rows}


def add_game_to_collection(collection_id: int, game_id: int):
    """Append a game to the end of a collection's sort_order. No-op if the
    game is already a member (this is what makes the submenu's 'click an
    unchecked collection to add' safe to call blindly)."""
    with get_connection() as conn:
        existing = conn.execute(
            "SELECT 1 FROM collection_games WHERE collection_id=? AND game_id=?",
            (collection_id, game_id)
        ).fetchone()
        if existing:
            return
        row = conn.execute(
            "SELECT COALESCE(MAX(sort_order), -1) AS m FROM collection_games "
            "WHERE collection_id=?",
            (collection_id,)
        ).fetchone()
        next_order = (row["m"] if row and row["m"] is not None else -1) + 1
        conn.execute(
            "INSERT INTO collection_games (collection_id, game_id, sort_order) "
            "VALUES (?, ?, ?)",
            (collection_id, game_id, next_order)
        )


def remove_game_from_collection(collection_id: int, game_id: int):
    with get_connection() as conn:
        conn.execute(
            "DELETE FROM collection_games WHERE collection_id=? AND game_id=?",
            (collection_id, game_id)
        )


def get_game_ids_in_collection(collection_id: int) -> list:
    """Return game_ids in this collection's custom sort_order (ascending) —
    the authoritative Custom Order used when viewing the collection."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT game_id FROM collection_games WHERE collection_id=? "
            "ORDER BY sort_order, game_id",
            (collection_id,)
        ).fetchall()
        return [r["game_id"] for r in rows]


def reorder_games_in_collection(collection_id: int, ordered_game_ids: list):
    """Persist a new in-collection game order (Lock B). Caller passes the
    FULL new order for this collection."""
    with get_connection() as conn:
        for i, gid in enumerate(ordered_game_ids):
            conn.execute(
                "UPDATE collection_games SET sort_order=? "
                "WHERE collection_id=? AND game_id=?",
                (i, collection_id, gid)
            )


def get_collections_for_tile_menu() -> list:
    """Lightweight (id, name) list for building the 'Add to Collection'
    submenu — avoids pulling sort_order/game_order_locked the menu doesn't
    need."""
    with get_connection() as conn:
        return conn.execute(
            "SELECT id, name FROM collections ORDER BY sort_order, id"
        ).fetchall()
