"""db.enrich — split from the former monolithic db.py (code unchanged)."""


import json
import logging
from typing import Optional


log = logging.getLogger(__name__)


from db.core import get_connection


def update_protondb(game_id: int, tier: str, recommended_proton: str,
                    total_reports: int = 0, internal_id: int = None,
                    version_counts: dict = None):
    """
    Store ProtonDB compatibility data for a game.
    version_counts: dict mapping canonical version key -> report count,
                    e.g. {"GE-Proton 9.4": 31, "experimental": 12}
    internal_id:    cached hash used to build the reports URL; safe to cache
                    indefinitely (old hashes remain valid even as counts change).
    """
    counts_json = json.dumps(version_counts) if version_counts else None
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO metadata (game_id, protondb_tier, recommended_proton,
                                  protondb_reports, protondb_fetched_at,
                                  protondb_internal_id, protondb_version_counts)
            VALUES (?, ?, ?, ?, datetime('now'), ?, ?)
            ON CONFLICT(game_id) DO UPDATE SET
                protondb_tier           = excluded.protondb_tier,
                recommended_proton      = excluded.recommended_proton,
                protondb_reports        = excluded.protondb_reports,
                protondb_fetched_at     = datetime('now'),
                protondb_internal_id    = COALESCE(excluded.protondb_internal_id,
                                                   metadata.protondb_internal_id),
                protondb_version_counts = excluded.protondb_version_counts
        """, (game_id, tier, recommended_proton, total_reports,
              internal_id, counts_json))


def _console_platform_ids() -> list:
    import platforms
    return [p for p in platforms.PLATFORM_IDS if not platforms.is_pc(p)]


def get_games_missing_protondb() -> list:
    """PC games that have a steam_app_id but no ProtonDB data yet (ProtonDB
    is about running Windows games through Proton — consoles never need it)."""
    consoles = _console_platform_ids()
    marks = ",".join("?" * len(consoles)) or "''"
    with get_connection() as conn:
        return conn.execute(f"""
            SELECT g.*, m.sgdb_id, m.steam_app_id, m.protondb_tier,
                   m.protondb_internal_id
            FROM games g
            LEFT JOIN metadata m   ON m.game_id = g.id
            LEFT JOIN categories c ON c.folder_name = g.category
            WHERE m.steam_app_id IS NOT NULL
              AND m.protondb_tier IS NULL
              AND COALESCE(c.platform_type, 'pc') NOT IN ({marks})
        """, consoles).fetchall()


def clear_console_protondb() -> int:
    """Remove ProtonDB data from games on a console platform (fetched before
    ProtonDB was limited to PC, or before a category was set to a console).
    Returns how many games were cleared."""
    consoles = _console_platform_ids()
    if not consoles:
        return 0
    marks = ",".join("?" * len(consoles))
    with get_connection() as conn:
        cur = conn.execute(f"""
            UPDATE metadata SET protondb_tier = NULL, protondb_reports = 0,
                   recommended_proton = NULL, protondb_fetched_at = NULL,
                   protondb_internal_id = NULL, protondb_version_counts = NULL
            WHERE protondb_tier IS NOT NULL
              AND game_id IN (SELECT g.id FROM games g
                              JOIN categories c ON c.folder_name = g.category
                              WHERE c.platform_type IN ({marks}))""", consoles)
        return cur.rowcount


# ── Automatic Trailer Detection & Media Gallery (Fully Planned) ──────────────
# Mirrors update_protondb()/get_games_missing_protondb() immediately above —
# same shape, same "store the fetch result, expose a missing-data query for
# the metadata pipeline and a future Settings backfill action" pattern. See
# trailers.py for the actual Steam/GOG/YouTube detection logic; nothing here
# talks to the network.

def set_trailer(game_id: int, url: Optional[str], source: Optional[str],
                manual_override: bool = False):
    """
    Store the resolved trailer for a game. Creates the metadata row if one
    doesn't exist yet (e.g. called before SGDB/IGDB metadata has ever been
    fetched), same defensive pattern set_nas_version() already uses.

    manual_override: True once the user has explicitly picked/pinned a
    trailer (direct paste or the future picker dialog) — callers (the
    metadata pipeline hook, the Settings backfill action) MUST check
    get_trailer(game_id)["manual_override"] before calling this with an
    automatically-detected result, the same "never silently overwrite an
    explicit user choice" rule install_tag_override and
    version_trackers.is_manual already enforce elsewhere in this file.
    This function itself does not enforce that — it just stores whatever
    it's given, same division of responsibility update_protondb() has with
    its callers.
    """
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO metadata (game_id, trailer_url, trailer_source, trailer_manual_override)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(game_id) DO UPDATE SET
                trailer_url             = excluded.trailer_url,
                trailer_source          = excluded.trailer_source,
                trailer_manual_override = excluded.trailer_manual_override
        """, (game_id, url, source, 1 if manual_override else 0))


def get_trailer(game_id: int) -> dict:
    """
    Return {"url": str|None, "source": str|None, "manual_override": bool}
    for a game. All-None/False if never set (e.g. detection hasn't run
    yet, or found nothing) — never raises.
    """
    with get_connection() as conn:
        row = conn.execute("""
            SELECT trailer_url, trailer_source, trailer_manual_override
            FROM metadata WHERE game_id=?
        """, (game_id,)).fetchone()
    if not row:
        return {"url": None, "source": None, "manual_override": False}
    return {
        "url":             row["trailer_url"],
        "source":          row["trailer_source"],
        "manual_override": bool(row["trailer_manual_override"]),
    }


def get_games_missing_trailer() -> list:
    """
    Games with no trailer_url set yet, for the metadata-pipeline hook
    (per-game, gated on trailer_auto_fetch) and the planned Settings
    "Fetch Missing Trailers" backfill action (bulk, for games that already
    had metadata fetched before this feature existed). Excludes nothing
    else — unlike get_games_missing_protondb(), a game doesn't need a
    steam_app_id to be a candidate, since GOG/YouTube detection work from
    the title alone.
    """
    with get_connection() as conn:
        return conn.execute("""
            SELECT g.*, m.steam_app_id, m.developer, m.publisher, m.screenshots,
                   COALESCE(m.title, g.display_name, g.folder_name) AS title
            FROM games g
            LEFT JOIN metadata m ON m.game_id = g.id
            WHERE (m.trailer_url IS NULL OR m.trailer_url = '')
              AND (m.trailer_manual_override IS NULL OR m.trailer_manual_override = 0)
        """).fetchall()


_DETAIL_FIELDS = ("description", "developer", "publisher", "release_date", "genres")


def get_games_missing_steam_details() -> list:
    """
    Games that have a Steam App ID but are still missing at least one of
    description / developer / publisher / release date / genres — the
    candidates for the Settings "Fill Missing Details from Steam" backfill
    (and the count shown beside it). Games with no Steam ID can't be
    filled from Steam and are not listed.
    """
    with get_connection() as conn:
        return conn.execute("""
            SELECT g.id,
                   COALESCE(m.title, g.display_name, g.folder_name) AS title,
                   m.steam_app_id
            FROM games g
            JOIN metadata m ON m.game_id = g.id
            WHERE m.steam_app_id IS NOT NULL AND m.steam_app_id != 0
              AND (   m.description  IS NULL OR TRIM(m.description)  = ''
                   OR m.developer    IS NULL OR TRIM(m.developer)    = ''
                   OR m.publisher    IS NULL OR TRIM(m.publisher)    = ''
                   OR m.release_date IS NULL OR TRIM(m.release_date) = ''
                   OR m.genres       IS NULL OR TRIM(m.genres) IN ('', '[]'))
        """).fetchall()


def get_games_missing_details() -> list:
    """
    EVERY game (Steam-linked or not) still missing at least one of
    description / developer / publisher / release date / genres — the
    candidates for the RAWG "Fill Now" backfill. Includes category so the
    lookup can match on the game's platform.
    """
    with get_connection() as conn:
        return conn.execute("""
            SELECT g.id, g.category,
                   COALESCE(m.title, g.display_name, g.folder_name) AS title,
                   g.folder_name, m.steam_app_id
            FROM games g
            LEFT JOIN metadata m ON m.game_id = g.id
            WHERE m.game_id IS NOT NULL
              AND (   m.description  IS NULL OR TRIM(m.description)  = ''
                   OR m.developer    IS NULL OR TRIM(m.developer)    = ''
                   OR m.publisher    IS NULL OR TRIM(m.publisher)    = ''
                   OR m.release_date IS NULL OR TRIM(m.release_date) = ''
                   OR m.genres       IS NULL OR TRIM(m.genres) IN ('', '[]'))
        """).fetchall()


def fill_metadata_gaps(game_id: int, fields: dict) -> list:
    """
    Fill ONLY the empty description/developer/publisher/ip_holder/
    release_date/genres columns for a game from `fields`; anything that
    already has a value is untouched (unlike upsert_metadata(), which
    rewrites every column). Returns the list of column names written.
    """
    wanted = _DETAIL_FIELDS + ("ip_holder",)
    with get_connection() as conn:
        row = conn.execute(
            "SELECT description, developer, publisher, ip_holder, "
            "release_date, genres FROM metadata WHERE game_id = ?",
            (game_id,)).fetchone()
        if not row:
            return []
        updates = {}
        for col in wanted:
            new = fields.get(col)
            if not new:
                continue
            cur = row[col]
            if cur is None or str(cur).strip() in ("", "[]"):
                updates[col] = json.dumps(new) if col == "genres" and \
                    not isinstance(new, str) else new
        if updates:
            sets = ", ".join(f"{c} = ?" for c in updates)
            conn.execute(f"UPDATE metadata SET {sets} WHERE game_id = ?",
                         (*updates.values(), game_id))
        return list(updates)


def set_media_gallery(game_id: int, items: list):
    """
    Store the ordered media-gallery list for a game (planned Steam-style
    carousel — see trailers.py / the Automatic Trailer Detection & Media
    Gallery spec). items: list of {"type": "video"|"image", "url",
    "thumbnail_url", "source", "label"} dicts, already in display order.
    Creates the metadata row if one doesn't exist yet.
    """
    payload = json.dumps(items) if items else None
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO metadata (game_id, media_gallery) VALUES (?, ?)
            ON CONFLICT(game_id) DO UPDATE SET
                media_gallery = excluded.media_gallery
        """, (game_id, payload))


def get_media_gallery(game_id: int) -> list:
    """Return the stored media-gallery list for a game, or [] if never
    set / unparseable. Never raises."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT media_gallery FROM metadata WHERE game_id=?", (game_id,)
        ).fetchone()
    if not row or not row["media_gallery"]:
        return []
    try:
        data = json.loads(row["media_gallery"])
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, TypeError):
        return []
