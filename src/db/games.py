"""db.games — split from the former monolithic db.py (code unchanged)."""


import json
import logging
import sqlite3
from typing import Optional


log = logging.getLogger(__name__)


from db.core import get_connection


# ── Game helpers ──────────────────────────────────────────────────────────────

def upsert_game(folder_name: str, nas_path: str, display_name: str,
                file_type: str, archive_name: Optional[str],
                size_bytes: int, install_tag: str,
                category: str = "") -> int:
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO games
                (folder_name, nas_path, display_name, file_type, archive_name,
                 size_bytes, install_tag, category, last_scanned)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
            ON CONFLICT(category, folder_name) DO UPDATE SET
                nas_path     = excluded.nas_path,
                display_name = excluded.display_name,
                file_type    = excluded.file_type,
                archive_name = excluded.archive_name,
                size_bytes   = excluded.size_bytes,
                install_tag  = excluded.install_tag,
                category     = excluded.category,
                last_scanned = datetime('now')
        """, (folder_name, nas_path, display_name, file_type,
              archive_name, size_bytes, install_tag, category or ""))
        row = conn.execute(
            "SELECT id FROM games WHERE category=? AND folder_name=?",
            (category or "", folder_name)
        ).fetchone()
        game_id = row["id"]
        # Ensure a game_state row exists — INSERT OR IGNORE preserves any
        # existing user data (favorites, playtime, etc.) across rescans.
        conn.execute(
            "INSERT OR IGNORE INTO game_state (game_id) VALUES (?)",
            (game_id,)
        )
        return game_id


def get_all_games() -> list:
    with get_connection() as conn:
        return conn.execute("""
            SELECT g.*, g.install_tag, m.title, m.description, m.developer, m.publisher,
                   m.ip_holder, m.release_date, m.genres, m.cover_url,
                   m.hero_url, m.logo_url, m.screenshots, m.sgdb_id, m.igdb_id,
                   m.steam_app_id, m.protondb_tier, m.protondb_reports,
                   m.recommended_proton, m.protondb_version_counts,
                   m.trailer_url, m.trailer_source, m.trailer_manual_override,
                   i.install_path, i.wine_prefix, i.install_method, i.exe_path,
                   i.game_path, i.launcher_type, i.desktop_path, i.script_path,
                   i.launch_cmd, i.launch_cwd, i.launch_icon,
                   (i.id IS NOT NULL) AS is_installed,
                   COALESCE(gs.is_hidden,         0)          AS is_hidden,
                   COALESCE(gs.completion_status, 'unplayed') AS completion_status,
                   COALESCE(gs.playtime_minutes,  0)          AS playtime_minutes,
                   gs.last_played,
                   gs.sort_name
            FROM games g
            LEFT JOIN metadata m    ON m.game_id  = g.id
            LEFT JOIN installs i    ON i.game_id  = g.id
            LEFT JOIN game_state gs ON gs.game_id = g.id
            ORDER BY COALESCE(m.title, g.display_name) COLLATE NOCASE
        """).fetchall()


def get_games_for_library() -> list:
    """
    Lightweight query for the library tile grid.
    Only fetches what is needed to render tiles and apply filters.
    Skips description, screenshots, hero_url, logo_url, genres, etc.
    Includes game_state columns so the filter layer can use them without
    a second query per game.
    """
    with get_connection() as conn:
        return conn.execute("""
            SELECT
                g.id,
                g.folder_name,
                g.display_name,
                g.size_bytes,
                g.category,
                g.install_tag,
                g.first_seen,
                g.missing_from_nas,
                m.current_version_dotted AS nas_dotted,
                m.current_version_plain  AS nas_plain,
                COALESCE(m.title, g.display_name, g.folder_name) AS title,
                m.cover_url,
                m.developer,
                m.publisher,
                (i.id IS NOT NULL) AS is_installed,
                COALESCE(gs.sort_name,
                         m.title,
                         g.display_name,
                         g.folder_name)             AS sort_key,
                COALESCE(gs.is_favorite,     0)     AS is_favorite,
                COALESCE(gs.is_hidden,       0)     AS is_hidden,
                COALESCE(gs.completion_status, 'unplayed') AS completion_status,
                COALESCE(gs.playtime_minutes, 0)    AS playtime_minutes,
                gs.last_played
            FROM games g
            LEFT JOIN metadata m   ON m.game_id  = g.id
            LEFT JOIN installs i   ON i.game_id  = g.id
            LEFT JOIN game_state gs ON gs.game_id = g.id
            ORDER BY COALESCE(gs.sort_name,
                              m.title,
                              g.display_name,
                              g.folder_name) COLLATE NOCASE
        """).fetchall()


def get_game(game_id: int) -> Optional[sqlite3.Row]:
    with get_connection() as conn:
        return conn.execute("""
            SELECT g.*, g.install_tag, m.title, m.description, m.developer, m.publisher,
                   m.ip_holder, m.release_date, m.genres, m.cover_url,
                   m.hero_url, m.logo_url, m.screenshots, m.sgdb_id, m.igdb_id,
                   m.steam_app_id, m.protondb_tier, m.protondb_reports,
                   m.recommended_proton, m.protondb_version_counts,
                   m.trailer_url, m.trailer_source, m.trailer_manual_override,
                   m.media_gallery,
                   i.install_path, i.wine_prefix, i.install_method, i.exe_path,
                   i.game_path, i.launcher_type, i.desktop_path, i.script_path,
                   i.launch_cmd, i.launch_cwd, i.launch_icon,
                   i.proton_version, i.redists, i.redists_failed,
                   (i.id IS NOT NULL) AS is_installed,
                   COALESCE(gs.is_favorite,       0)          AS is_favorite,
                   COALESCE(gs.is_hidden,         0)          AS is_hidden,
                   COALESCE(gs.completion_status, 'unplayed') AS completion_status,
                   COALESCE(gs.playtime_minutes,  0)          AS playtime_minutes,
                   gs.last_played,
                   gs.sort_name
            FROM games g
            LEFT JOIN metadata m    ON m.game_id  = g.id
            LEFT JOIN installs i    ON i.game_id  = g.id
            LEFT JOIN game_state gs ON gs.game_id = g.id
            WHERE g.id = ?
        """, (game_id,)).fetchone()


def get_games_missing_metadata() -> list:
    with get_connection() as conn:
        return conn.execute("""
            SELECT g.* FROM games g
            LEFT JOIN metadata m ON m.game_id = g.id
            LEFT JOIN categories c ON c.folder_name = g.category
            WHERE (m.game_id IS NULL
                   OR (m.title IS NULL AND m.sgdb_id IS NULL
                       AND m.igdb_id IS NULL AND m.steam_app_id IS NULL))
              AND (c.blacklisted IS NULL OR c.blacklisted = 0)
        """).fetchall()


_ART_KEEP = """cover_url    = COALESCE(excluded.cover_url, metadata.cover_url),
                hero_url     = COALESCE(excluded.hero_url,  metadata.hero_url),
                logo_url     = COALESCE(excluded.logo_url,  metadata.logo_url),
                screenshots  = COALESCE(excluded.screenshots, metadata.screenshots),"""
_ART_REPLACE = """cover_url    = excluded.cover_url,
                hero_url     = excluded.hero_url,
                logo_url     = excluded.logo_url,
                screenshots  = excluded.screenshots,"""


def upsert_metadata(game_id: int, data: dict, replace_art: bool = False):
    """Save fetched/edited metadata. Art (cover/hero/logo/screenshots) normally
    keeps the old value when the new one is empty, so art you picked
    survives a refresh that finds none. replace_art=True writes the new
    values as-is — used when a refresh matched a DIFFERENT game (or none),
    whose old art would otherwise stay on the tile."""
    def _to_json(v):
        """Accept already-serialized strings or lists."""
        if v is None:
            return "[]"
        if isinstance(v, str):
            return v   # already serialized
        return json.dumps(v)

    with get_connection() as conn:
        conn.execute("""
            INSERT INTO metadata
                (game_id, sgdb_id, igdb_id, steam_app_id, title, description, developer,
                 publisher, ip_holder, release_date, genres, cover_url,
                 hero_url, logo_url, screenshots, fetched_at)
            VALUES (:game_id, :sgdb_id, :igdb_id, :steam_app_id, :title, :description,
                    :developer, :publisher, :ip_holder, :release_date,
                    :genres, :cover_url, :hero_url, :logo_url, :screenshots,
                    datetime('now'))
            ON CONFLICT(game_id) DO UPDATE SET
                sgdb_id      = excluded.sgdb_id,
                igdb_id      = excluded.igdb_id,
                steam_app_id = excluded.steam_app_id,
                title        = excluded.title,
                description  = excluded.description,
                developer    = excluded.developer,
                publisher    = excluded.publisher,
                ip_holder    = excluded.ip_holder,
                release_date = excluded.release_date,
                genres       = excluded.genres,
                {art}
                fetched_at   = datetime('now')
        """.replace("{art}", _ART_REPLACE if replace_art else _ART_KEEP), {
            "game_id":      game_id,
            "sgdb_id":      data.get("sgdb_id"),
            "igdb_id":      data.get("igdb_id"),
            "steam_app_id": data.get("steam_app_id"),
            "title":        data.get("title"),
            "description":  data.get("description"),
            "developer":    data.get("developer"),
            "publisher":    data.get("publisher"),
            "ip_holder":    data.get("ip_holder"),
            "release_date": data.get("release_date"),
            "genres":       _to_json(data.get("genres")),
            "cover_url":    data.get("cover_url"),
            "hero_url":     data.get("hero_url"),
            "logo_url":     data.get("logo_url"),
            "screenshots":  _to_json(data.get("screenshots")),
        })


# ── missing-from-NAS helpers ───────────────────────────────────────────────────
# Base games are flagged, never auto-deleted, on a scan that no longer finds
# their NAS folder — deleting outright would cascade away installs/metadata/
# game_state (favorites, playtime, completion), which would be a silent data
# loss if the NAS was just temporarily unreachable. game_addons rows don't
# have this risk (nothing references them), so those ARE safe to auto-prune —
# see prune_stale_addons() above.

def set_game_missing_from_nas(game_id: int, missing: bool):
    with get_connection() as conn:
        conn.execute(
            "UPDATE games SET missing_from_nas=? WHERE id=?",
            (1 if missing else 0, game_id)
        )


def merge_renamed_game(old_id: int, new_id: int) -> None:
    """
    A game's folder/file was renamed on the NAS: the scan saw the old path
    vanish and registered the new name as a new game (new_id). Keep the
    original row — and everything attached to it (playtime, favorites,
    collections, tags, installs, trackers, metadata) — and move the new
    name/path onto it. The duplicate row is deleted; its freshly scanned
    addons move over, and so does its metadata when the old row never matched
    anything. NAS version info is re-applied by the caller (so the
    "manual until the file changes" rule sees the new name).
    """
    with get_connection() as conn:
        new = conn.execute("SELECT * FROM games WHERE id=?", (new_id,)).fetchone()
        old = conn.execute("SELECT * FROM games WHERE id=?", (old_id,)).fetchone()
        if not new or not old:
            return
        conn.execute("DELETE FROM game_addons WHERE game_id=?", (old_id,))
        conn.execute("UPDATE game_addons SET game_id=? WHERE game_id=?", (old_id, new_id))
        # The old name never matched anything (e.g. "FF3_AFFEGD_00_trim") but
        # the new one did: keep the new match (art, description, trailer,
        # genre tags) rather than dropping it with the duplicate row.
        om = conn.execute("""SELECT sgdb_id, igdb_id, steam_app_id, user_edited
                             FROM metadata WHERE game_id=?""", (old_id,)).fetchone()
        old_unmatched = om is None or not (om["sgdb_id"] or om["igdb_id"] or om["steam_app_id"]
                                           or om["user_edited"])
        has_new = conn.execute("SELECT 1 FROM metadata WHERE game_id=?", (new_id,)).fetchone()
        if old_unmatched and has_new:
            conn.execute("DELETE FROM metadata WHERE game_id=?", (old_id,))
            conn.execute("UPDATE metadata SET game_id=? WHERE game_id=?", (old_id, new_id))
            conn.execute("""INSERT OR IGNORE INTO game_tags (game_id, tag_id)
                            SELECT ?, tag_id FROM game_tags WHERE game_id=?""", (old_id, new_id))
        conn.execute("DELETE FROM games WHERE id=?", (new_id,))
        install_tag = old["install_tag"] if old["install_tag_override"] else new["install_tag"]
        conn.execute("""
            UPDATE games SET folder_name=?, nas_path=?, display_name=?, file_type=?,
                   archive_name=?, size_bytes=?, install_tag=?, missing_from_nas=0,
                   last_scanned=datetime('now')
            WHERE id=?""",
            (new["folder_name"], new["nas_path"], new["display_name"], new["file_type"],
             new["archive_name"], new["size_bytes"], install_tag, old_id))


def game_has_user_data(game_id: int) -> bool:
    """True if the user did anything with this game that a re-scan can't
    rebuild: installed it, played it, favorited or hid it, set a completion
    status, put it in a collection, set up a version tracker or edited its
    metadata by hand."""
    with get_connection() as conn:
        for sql in ("SELECT 1 FROM installs WHERE game_id=?",
                    "SELECT 1 FROM collection_games WHERE game_id=?",
                    "SELECT 1 FROM version_trackers WHERE game_id=?",
                    "SELECT 1 FROM metadata WHERE game_id=? AND COALESCE(user_edited, 0) = 1"):
            if conn.execute(sql, (game_id,)).fetchone():
                return True
        st = conn.execute("""SELECT is_favorite, is_hidden, playtime_minutes, completion_status
                             FROM game_state WHERE game_id=?""", (game_id,)).fetchone()
    return bool(st and (st["is_favorite"] or st["is_hidden"]
                        or (st["playtime_minutes"] or 0) > 0
                        or (st["completion_status"] or "unplayed") != "unplayed"))


def delete_game(game_id: int) -> None:
    with get_connection() as conn:
        conn.execute("DELETE FROM games WHERE id=?", (game_id,))


def get_metadata_match(game_id: int):
    """(sgdb_id, igdb_id, steam_app_id, title, user_edited) of the stored
    match, or None if the game has no metadata row."""
    with get_connection() as conn:
        return conn.execute(
            "SELECT sgdb_id, igdb_id, steam_app_id, title, "
            "COALESCE(user_edited, 0) AS user_edited FROM metadata WHERE game_id=?",
            (game_id,)).fetchone()


def clear_match_extras(game_id: int) -> None:
    """After a refresh matched a different game (or none): drop the old
    game's ProtonDB data, which belongs to its Steam app ID."""
    with get_connection() as conn:
        conn.execute("""
            UPDATE metadata SET protondb_tier=NULL, protondb_reports=0,
                   recommended_proton=NULL, protondb_fetched_at=NULL,
                   protondb_internal_id=NULL, protondb_version_counts=NULL
            WHERE game_id=?""", (game_id,))


# ── Platform copies (one tile, several platform folders) ──────────────────────
# The library shows copies of the same game in different platform folders
# (PC + PSP "Ys SEVEN") as one tile, grouped by gamematch.group_key of the
# title. Facts about the game itself are shared between them when edited;
# art, Steam App ID and trailer stay per copy.

SHARED_INFO_FIELDS = ("title", "description", "developer", "publisher",
                      "ip_holder", "release_date", "genres")


def get_platform_copies(game_id: int) -> list:
    """The same game's copies in OTHER platform folders, as
    [(game_id, category)] — what the library merges into this game's tile."""
    import gamematch
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT g.id, g.category,
                   COALESCE(m.title, g.display_name, g.folder_name) AS title
            FROM games g LEFT JOIN metadata m ON m.game_id = g.id""").fetchall()
    me = next((r for r in rows if r["id"] == game_id), None)
    if me is None:
        return []
    key = gamematch.group_key(me["title"] or "")
    if not key:
        return []
    return [(r["id"], r["category"]) for r in rows
            if r["id"] != game_id and (r["category"] or "") != (me["category"] or "")
            and gamematch.group_key(r["title"] or "") == key]


def share_game_info(game_ids: list, data: dict, sort_name: Optional[str]) -> None:
    """Copy the shared facts (SHARED_INFO_FIELDS + sort name) onto other
    copies, marking them hand-edited like the copy the user edited. Art,
    Steam App ID, trailer and everything else are left as they are."""
    vals = {f: data.get(f) for f in SHARED_INFO_FIELDS}
    if isinstance(vals["genres"], list):
        vals["genres"] = json.dumps(vals["genres"])
    cols = ", ".join(SHARED_INFO_FIELDS)
    marks = ", ".join(":" + f for f in SHARED_INFO_FIELDS)
    sets = ", ".join(f"{f} = excluded.{f}" for f in SHARED_INFO_FIELDS)
    with get_connection() as conn:
        for gid in game_ids:
            conn.execute(f"""
                INSERT INTO metadata (game_id, {cols}) VALUES (:game_id, {marks})
                ON CONFLICT(game_id) DO UPDATE SET {sets}, user_edited = 1""",
                {**vals, "game_id": gid})
            conn.execute("UPDATE metadata SET user_edited = 1 WHERE game_id = ?", (gid,))
            conn.execute("""
                INSERT INTO game_state (game_id, sort_name) VALUES (?, ?)
                ON CONFLICT(game_id) DO UPDATE SET sort_name = excluded.sort_name""",
                (gid, sort_name))


def set_metadata_user_edited(game_id: int, edited: bool) -> None:
    with get_connection() as conn:
        conn.execute("UPDATE metadata SET user_edited=? WHERE game_id=?",
                     (1 if edited else 0, game_id))


def get_match_review_rows() -> list:
    """Every game with a metadata title, for the mismatch finder:
    id, folder_name, category, title, steam_app_id, user_edited."""
    with get_connection() as conn:
        return conn.execute("""
            SELECT g.id, g.folder_name, g.category, m.title, m.steam_app_id,
                   COALESCE(m.user_edited, 0) AS user_edited
            FROM games g JOIN metadata m ON m.game_id = g.id
            WHERE m.title IS NOT NULL AND m.title <> ''
            ORDER BY g.category, g.folder_name COLLATE NOCASE
        """).fetchall()
