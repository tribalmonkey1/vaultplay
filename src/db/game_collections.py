"""db.game_collections — split from the former monolithic db.py (code unchanged)."""


import json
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
            "SELECT c.*, s.rules FROM collections c LEFT JOIN smart_collections s ON s.collection_id=c.id ORDER BY sort_order, id"
        ).fetchall()


def get_collection(collection_id: int) -> Optional[sqlite3.Row]:
    with get_connection() as conn:
        return conn.execute(
            "SELECT c.*, s.rules FROM collections c LEFT JOIN smart_collections s ON s.collection_id=c.id WHERE id=?", (collection_id,)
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
        rules = _rules(conn, collection_id)
        if rules is not None:
            return None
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
        rules = _rules(conn, collection_id)
        if rules is not None:
            return len(_matches(conn, rules))
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM collection_games WHERE collection_id=? AND game_id IN (SELECT id FROM active_games)",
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
        rules = _rules(conn, collection_id)
        if rules is not None:
            return None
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
        rules = _rules(conn, collection_id)
        if rules is not None:
            return [row["id"] for row in _matches(conn, rules)]
        rows = conn.execute(
            "SELECT game_id FROM collection_games WHERE collection_id=? AND game_id IN (SELECT id FROM active_games) "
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
            "SELECT id, name FROM collections WHERE id NOT IN (SELECT collection_id FROM smart_collections) ORDER BY sort_order, id"
        ).fetchall()


def _rules(conn, collection_id):
    row = conn.execute("SELECT rules FROM smart_collections WHERE collection_id=?",
                       (collection_id,)).fetchone()
    return json.loads(row[0]) if row else None


def _matches(conn, rules):
    where = ["COALESCE(gs.is_hidden, 0)=0"]
    params = []
    for key, expr in (
        ("tier", "lower(m.protondb_tier)"),
        ("linux", """json_extract(CASE WHEN json_valid(m.store_features) THEN m.store_features END,'$."Native Linux"')"""),
        ("category", "g.category"),
        ("installed", "(i.id IS NOT NULL)"),
        ("played", "(COALESCE(gs.playtime_minutes,0)>0)"),
        ("favorite", "COALESCE(gs.is_favorite,0)"),
        ("status", "COALESCE(gs.completion_status,'unplayed')"),
    ):
        if rules.get(key) is not None:
            where.append(expr + "=?")
            params.append(rules[key])
    aliases = None
    for mode in ("all_tags", "any_tags", "exclude_tags"):
        names = rules.get(mode) or []
        if names:
            if aliases is None:
                aliases = {old.casefold():new for old,new in conn.execute(
                    "SELECT original, canonical FROM tag_renames")}
            names = list(dict.fromkeys(aliases.get(name.casefold(), name) for name in names))
            marks = ",".join("?" * len(names))
            clause = f"""(SELECT count(DISTINCT t.id) FROM game_tags gt JOIN tags t ON t.id=gt.tag_id
                           WHERE gt.game_id=g.id AND t.suppressed=0 AND t.name COLLATE NOCASE IN ({marks}))"""
            where.append(clause + {"all_tags": f"={len(names)}", "any_tags": ">0", "exclude_tags": "=0"}[mode])
            params.extend(names)
    rows = conn.execute("""
        SELECT g.id, COALESCE(NULLIF(m.title,''),g.display_name,g.folder_name) AS title, g.category,
               g.display_name, m.developer, m.publisher
        FROM active_games g LEFT JOIN metadata m ON m.game_id=g.id
        LEFT JOIN game_state gs ON gs.game_id=g.id
        LEFT JOIN installs i ON i.game_id=g.id
        WHERE """ + " AND ".join(where) + " ORDER BY title COLLATE NOCASE", params).fetchall()
    if rules.get("search"):
        from db.games import library_matcher
        matches = library_matcher(rules["search"], rules.get("search_fields", []), conn=conn)
        return [row for row in rows if matches(row)]
    return rows


def preview_collection(rules):
    with get_connection() as conn:
        return _matches(conn, rules)


def create_smart_collection(name, rules):
    if not name.strip() or not rules:
        raise ValueError("Choose a name and at least one rule.")
    with get_connection() as conn:
        cid = conn.execute("""INSERT INTO collections(name,sort_order,game_order_locked)
            SELECT ?, COALESCE(MAX(sort_order),-1)+1, 1 FROM collections""", (name.strip(),)).lastrowid
        conn.execute("INSERT INTO smart_collections(collection_id, rules) VALUES (?,?)",
                     (cid, json.dumps(rules)))
        return cid
