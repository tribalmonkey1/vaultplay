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


def upsert_metadata(game_id: int, data: dict):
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
                cover_url    = COALESCE(excluded.cover_url, metadata.cover_url),
                hero_url     = COALESCE(excluded.hero_url,  metadata.hero_url),
                logo_url     = COALESCE(excluded.logo_url,  metadata.logo_url),
                screenshots  = COALESCE(excluded.screenshots, metadata.screenshots),
                fetched_at   = datetime('now')
        """, {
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


def get_missing_games() -> list:
    """Return games currently flagged missing_from_nas, for the Missing filter."""
    with get_connection() as conn:
        return conn.execute("""
            SELECT g.*, COALESCE(m.title, g.display_name, g.folder_name) AS title
            FROM games g
            LEFT JOIN metadata m ON m.game_id = g.id
            WHERE g.missing_from_nas = 1
            ORDER BY title COLLATE NOCASE
        """).fetchall()
