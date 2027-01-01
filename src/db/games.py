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
                   m.steam_app_id, m.gog_product_id, m.store_features, m.user_edited, m.revision, m.locked_fields, m.pending_fields,
                   m.proton_change, m.protondb_fetched_at, m.protondb_tier, m.protondb_reports,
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
            FROM active_games g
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
                g.size_bytes, g.nas_path,
                g.category,
                COALESCE(c.platform_type, 'pc') AS platform_type,
                g.install_tag,
                g.first_seen,
                g.missing_from_nas,
                m.current_version_dotted AS nas_dotted,
                m.current_version_plain  AS nas_plain,
                COALESCE(m.title, g.display_name, g.folder_name) AS title,
                m.cover_url, m.release_date, m.protondb_tier,
                json_extract(CASE WHEN json_valid(m.store_features) THEN m.store_features END,'$.Metacritic') AS critic_score,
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
            FROM active_games g
            LEFT JOIN categories c ON c.folder_name = g.category
            LEFT JOIN metadata m   ON m.game_id  = g.id
            LEFT JOIN installs i   ON i.game_id  = g.id
            LEFT JOIN game_state gs ON gs.game_id = g.id
            ORDER BY COALESCE(gs.sort_name,
                              m.title,
                              g.display_name,
                              g.folder_name) COLLATE NOCASE
        """).fetchall()


def get_game(game_id: int) -> Optional[sqlite3.Row | dict]:
    with get_connection() as conn:
        row = conn.execute("""
            SELECT g.*, g.install_tag, c.platform_type, m.game_id AS metadata_game_id, m.review_steam_id,
                   m.title, m.description, m.developer, m.publisher,
                   m.ip_holder, m.release_date, m.genres, m.cover_url,
                   m.hero_url, m.logo_url, m.screenshots, m.sgdb_id, m.igdb_id,
                   m.steam_app_id, m.gog_product_id, m.store_features, m.user_edited, m.revision, m.locked_fields, m.pending_fields,
                   m.proton_change, m.protondb_fetched_at, m.protondb_tier, m.protondb_reports,
                   m.recommended_proton, m.protondb_version_counts, m.protondb_internal_id,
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
            FROM active_games g
            LEFT JOIN categories c  ON c.folder_name = g.category
            LEFT JOIN metadata m    ON m.game_id  = g.id
            LEFT JOIN installs i    ON i.game_id  = g.id
            LEFT JOIN game_state gs ON gs.game_id = g.id
            WHERE g.id = ?
        """, (game_id,)).fetchone()
        ref = conn.execute("""
            SELECT p.*, s.fingerprint, a.value AS base FROM shared_payloads p
            JOIN shared_record_state s ON s.game_id=p.game_id
            JOIN settings a ON a.key='shared_library_path' AND a.value!=''
            WHERE p.game_id=? AND (p.description OR p.screenshots OR p.media_gallery)
        """, (game_id,)).fetchone() if row else None
    if ref:
        from storage import shared_library
        return shared_library.with_payload(row, ref)
    return row


def get_games_missing_metadata() -> list:
    with get_connection() as conn:
        return conn.execute("""
            SELECT g.* FROM active_games g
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


EDITABLE = ("title", "description", "developer", "publisher", "release_date", "ip_holder",
            "genres", "screenshots", "cover_url", "hero_url", "logo_url")


def locks(row):
    row = dict(row)
    if row.get("locked_fields") is None:
        return set(EDITABLE) if row.get("user_edited") else set()
    return set(json.loads(row["locked_fields"])).intersection(EDITABLE)


def pending_auto(row):
    """Released local edits remain private until an automatic value replaces them."""
    return set(json.loads(dict(row).get("pending_fields") or "[]")).intersection(EDITABLE)


def upsert_metadata(game_id: int, data: dict, replace_art: bool = False, *,
                    expected_revision=..., protected=None, pending=(), reset=False, reconcile=False):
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
        if expected_revision is not ...:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute("SELECT revision FROM metadata WHERE game_id=?", (game_id,)).fetchone()
            if (current[0] if current else None) != expected_revision:
                raise ValueError("This game changed during lookup. Reopen it to review the latest changes.")
            if not conn.execute("SELECT 1 FROM active_games WHERE id=?", (game_id,)).fetchone():
                raise ValueError("Game is no longer in the library.")
        conn.execute("""
            INSERT INTO metadata
                (game_id, sgdb_id, igdb_id, steam_app_id, store_features, gog_product_id, title, description, developer,
                 publisher, ip_holder, release_date, genres, cover_url,
                 hero_url, logo_url, screenshots, fetched_at)
            VALUES (:game_id, :sgdb_id, :igdb_id, :steam_app_id, :store_features, :gog_product_id, :title, :description,
                    :developer, :publisher, :ip_holder, :release_date,
                    :genres, :cover_url, :hero_url, :logo_url, :screenshots,
                    datetime('now'))
            ON CONFLICT(game_id) DO UPDATE SET
                sgdb_id      = excluded.sgdb_id,
                igdb_id      = excluded.igdb_id,
                store_features = CASE WHEN metadata.steam_app_id IS excluded.steam_app_id
                    THEN COALESCE(excluded.store_features,metadata.store_features)
                    ELSE excluded.store_features END,
                gog_product_id = COALESCE(excluded.gog_product_id, metadata.gog_product_id),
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
            "store_features": _to_json(data.get("store_features")) if data.get("store_features") else None,
            "gog_product_id": data.get("gog_product_id"),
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
        index_description(conn, game_id, data.get("description"))
        if "_review_steam_id" in data:
            conn.execute("UPDATE metadata SET review_steam_id=? WHERE game_id=?",
                         (data["_review_steam_id"], game_id))
        if protected is not None:
            conn.execute("UPDATE metadata SET locked_fields=?,pending_fields=?,user_edited=? WHERE game_id=?",
                         (json.dumps(sorted(protected)), json.dumps(sorted(pending)),
                          int(bool(protected or pending)), game_id))
        if reset:
            _clear_extras(conn, game_id)
            conn.execute("UPDATE metadata SET gog_product_id=? WHERE game_id=?",
                         (data.get("gog_product_id"), game_id))
        if reconcile:
            from db.tags import reconcile_tags
            reconcile_tags(conn, game_id, data, reset)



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


def merge_renamed_game(old_id: int, new_id: int) -> bool:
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
        conn.execute("BEGIN IMMEDIATE")
        if old_id == new_id or _has_personal_data(conn, new_id):
            return False
        new = conn.execute("SELECT * FROM active_games WHERE id=?", (new_id,)).fetchone()
        old = conn.execute("SELECT * FROM active_games WHERE id=?", (old_id,)).fetchone()
        if not new or not old:
            return False
        conn.execute("DELETE FROM game_addons WHERE game_id=?", (old_id,))
        conn.execute("UPDATE game_addons SET game_id=? WHERE game_id=?", (old_id, new_id))
        # Keep the new relative paths and signature when seeding a share.
        conn.execute("DELETE FROM scan_facts WHERE game_id=?", (old_id,))
        conn.execute("UPDATE scan_facts SET game_id=? WHERE game_id=?", (old_id, new_id))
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

        return True


def _has_personal_data(conn, game_id):
    # A game_state row exists even for a brand-new game. Only meaningful
    # values count. Tags have no provenance, so preserve all assignments.
    return bool(conn.execute("""
        SELECT EXISTS(SELECT 1 FROM installs WHERE game_id=:id)
            OR EXISTS(SELECT 1 FROM collection_games WHERE game_id=:id)
            OR EXISTS(SELECT 1 FROM game_tags WHERE game_id=:id)
            OR EXISTS(SELECT 1 FROM game_save_extras WHERE game_id=:id)
            OR EXISTS(SELECT 1 FROM compatibility_tests WHERE game_id=:id)
            OR EXISTS(SELECT 1 FROM version_trackers WHERE game_id=:id)
            OR EXISTS(SELECT 1 FROM install_jobs WHERE game_id=:id)
            OR EXISTS(SELECT 1 FROM games WHERE id=:id
                      AND (removed_at IS NOT NULL OR proton_excluded OR update_patch_mode!='incremental'))
            OR EXISTS(SELECT 1 FROM metadata WHERE game_id=:id
                      AND (user_edited OR trailer_manual_override OR nas_version_manual))
            OR EXISTS(SELECT 1 FROM game_state WHERE game_id=:id AND (
                is_favorite OR is_hidden OR playtime_minutes > 0 OR last_played IS NOT NULL
                OR completion_status != 'unplayed' OR notes != '' OR sort_name != ''
                OR save_path != '' OR save_source_path != '' OR launch_options NOT IN ('', '{}')
            ))
    """, {"id": game_id}).fetchone()[0])


def game_has_user_data(game_id: int) -> bool:
    """Whether automatic cleanup would discard personal data."""
    with get_connection() as conn:
        return _has_personal_data(conn, game_id)


def delete_unused_game(game_id: int) -> bool:
    """Keep the state check and automatic deletion in one write transaction."""
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if _has_personal_data(conn, game_id):
            return False
        return conn.execute("DELETE FROM games WHERE id=?", (game_id,)).rowcount > 0


def delete_game(game_id: int) -> None:
    with get_connection() as conn:
        conn.execute("DELETE FROM games WHERE id=?", (game_id,))


def clear_match_extras(game_id: int) -> None:
    """After a refresh matched a different game (or none): drop the old
    game's ProtonDB data, which belongs to its Steam app ID."""
    with get_connection() as conn:
        _clear_extras(conn, game_id)


def _clear_extras(conn, game_id):
    conn.execute("""
            UPDATE metadata SET protondb_tier=NULL, protondb_reports=0,
                   recommended_proton=NULL, protondb_fetched_at=NULL, proton_change=NULL,
                   protondb_internal_id=NULL, protondb_version_counts=NULL,
                   media_gallery=NULL,
                   trailer_url=CASE WHEN trailer_manual_override THEN trailer_url END,
                   trailer_source=CASE WHEN trailer_manual_override THEN trailer_source END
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
    from catalog import gamematch
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT g.id, g.category,
                   COALESCE(m.title, g.display_name, g.folder_name) AS title
            FROM active_games g LEFT JOIN metadata m ON m.game_id = g.id""").fetchall()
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
            conn.execute("UPDATE metadata SET user_edited = 1,locked_fields=NULL WHERE game_id = ?", (gid,))
            conn.execute("""
                INSERT INTO game_state (game_id, sort_name) VALUES (?, ?)
                ON CONFLICT(game_id) DO UPDATE SET sort_name = excluded.sort_name""",
                (gid, sort_name))


def set_metadata_user_edited(game_id: int, edited: bool) -> None:
    with get_connection() as conn:
        conn.execute("UPDATE metadata SET user_edited=?,locked_fields=NULL,pending_fields=NULL WHERE game_id=?",
                     (1 if edited else 0, game_id))


def get_match_review_rows() -> list:
    """Every game with a metadata title, for the mismatch finder:
    id, folder_name, category, title, steam_app_id, user_edited."""
    with get_connection() as conn:
        return conn.execute("""
            SELECT g.id, g.folder_name, g.archive_name, g.category, m.title, m.release_date, m.steam_app_id,
                   m.review_steam_id, COALESCE(m.user_edited, 0) AS user_edited
            FROM active_games g JOIN metadata m ON m.game_id = g.id
            WHERE m.title IS NOT NULL AND m.title <> ''
            ORDER BY g.category, g.folder_name COLLATE NOCASE
        """).fetchall()

def index_description(conn, gid, description):
    # Keep search terms locally even when the full text lives on the share.
    import re
    terms = " ".join(dict.fromkeys(re.findall(r"\w+", (description or "").casefold())))
    conn.execute("INSERT OR REPLACE INTO search_terms VALUES (?,?)", (gid, terms))


def library_matcher(text, fields, *, conn=None):
    """The tile filter and saved collections must agree on the same search."""
    from catalog.gamematch import search_matches
    from core.utils import safe_get
    extra = set()
    if "tags" in fields or "description" in fields:
        extra = search_extra(text, "tags" in fields, "description" in fields, conn=conn)
    names = [k for k in ("developer", "publisher") if k in fields]

    def matches(game):
        return (game["id"] in extra
                or search_matches(text, game["title"] or game["display_name"] or "")
                or any(search_matches(text, safe_get(game, name) or "") for name in names))
    return matches


def search_extra(text, tags, descriptions, *, conn=None):
    from contextlib import nullcontext
    import re
    words = re.findall(r"\w+", text.casefold())
    ids = set()
    with (nullcontext(conn) if conn is not None else get_connection()) as conn:
        if tags:
            ids.update(r[0] for r in conn.execute("""SELECT gt.game_id FROM game_tags gt JOIN tags t
                ON t.id=gt.tag_id WHERE t.suppressed=0 AND instr(lower(t.name),lower(?))""", (text,)))
        if descriptions and words:
            sql = " AND ".join("instr(COALESCE(s.terms,lower(m.description)),?)" for _ in words[:32])
            ids.update(r[0] for r in conn.execute("SELECT m.game_id FROM metadata m LEFT JOIN search_terms s "
                                                  "ON s.game_id=m.game_id WHERE " + sql, words[:32]))
    return ids
