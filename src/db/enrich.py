"""db.enrich — split from the former monolithic db.py (code unchanged)."""


import json
import logging
from typing import Optional


log = logging.getLogger(__name__)


from db.core import get_connection


def update_protondb(game_id: int, tier: str, recommended_proton: str,
                    total_reports: int = 0, internal_id: int = None,
                    version_counts: dict = None, expected_app_id: int = None,
                    compatibility_sample=None, shared_stamp=None):
    """
    Store ProtonDB compatibility data for a game.
    version_counts: dict mapping canonical version key -> report count,
                    e.g. {"GE-Proton 9.4": 31, "experimental": 12}
    internal_id:    cached hash used to build the reports URL; safe to cache
                    indefinitely (old hashes remain valid even as counts change).
    """
    counts_json = json.dumps(version_counts) if version_counts else None
    with get_connection() as conn:
        # All fetch paths (including manual metadata refreshes) share this
        # write. Compare against the tier at commit time, not a batch snapshot.
        conn.execute("BEGIN IMMEDIATE")
        previous = conn.execute("""
            SELECT m.protondb_tier, m.recommended_proton
            FROM metadata m JOIN games g ON g.id=m.game_id WHERE m.game_id=?
        """, (game_id,)).fetchone()
        result = conn.execute("""
            INSERT INTO metadata (game_id, protondb_tier, recommended_proton,
                                  protondb_reports, protondb_fetched_at,
                                  protondb_internal_id, protondb_version_counts)
            SELECT ?, ?, ?, ?, COALESCE(datetime(?, 'unixepoch'), datetime('now')), ?, ?
            WHERE ? IS NULL OR EXISTS (
                SELECT 1 FROM metadata WHERE game_id=? AND steam_app_id=?
            )
            ON CONFLICT(game_id) DO UPDATE SET
                protondb_tier           = excluded.protondb_tier,
                recommended_proton      = excluded.recommended_proton,
                protondb_reports        = excluded.protondb_reports,
                protondb_fetched_at     = excluded.protondb_fetched_at,
                protondb_internal_id    = COALESCE(excluded.protondb_internal_id,
                                                   metadata.protondb_internal_id),
                protondb_version_counts = excluded.protondb_version_counts
        """, (game_id, tier, recommended_proton, total_reports, shared_stamp,
              internal_id, counts_json, expected_app_id, game_id, expected_app_id))
        if not result.rowcount:
            return False
        if shared_stamp is not None:
            conn.execute("DELETE FROM compatibility_samples WHERE game_id=?", (game_id,))
        elif compatibility_sample is not None and expected_app_id:
            conn.execute("""
                INSERT INTO compatibility_samples (game_id, steam_app_id, fetched_at, reports)
                VALUES (?, ?, datetime('now'), ?)
                ON CONFLICT(game_id) DO UPDATE SET steam_app_id=excluded.steam_app_id,
                    fetched_at=excluded.fetched_at, reports=excluded.reports
            """, (game_id, expected_app_id, json.dumps(compatibility_sample)))
        changes = []
        if previous and previous[0] and tier and previous[0].casefold() != tier.casefold():
            changes.append(f"{previous[0].title()} → {tier.title()}")
        if previous and previous[0] and previous[1] != recommended_proton:
            changes.append(f"Runner: {previous[1] or 'no clear choice'} → {recommended_proton or 'no clear choice'}")
        if changes:
            conn.execute("""UPDATE metadata SET proton_change=date('now','localtime') || ' · ' || ?
                            WHERE game_id=?""", (" · ".join(changes), game_id))
        return True


def _console_platform_ids() -> list:
    from emulation import platforms
    return [p for p in platforms.PLATFORM_IDS if not platforms.is_pc(p)]


def get_games_for_protondb(*, missing_only=False, due_days=0, installed_only=False) -> list:
    """Select eligible PC games once for a whole refresh or a missing-data pass."""
    consoles = _console_platform_ids()
    marks = ",".join("?" * len(consoles)) or "''"
    with get_connection() as conn:
        return conn.execute(f"""
            SELECT g.id, g.display_name, g.folder_name, m.steam_app_id, m.protondb_tier,
                   m.protondb_internal_id, m.protondb_fetched_at
            FROM active_games g
            JOIN metadata m ON m.game_id = g.id
            LEFT JOIN categories c ON c.folder_name = g.category
            WHERE m.steam_app_id > 0
              AND (? = 0 OR m.protondb_tier IS NULL)
              AND (? = 0 OR (g.proton_excluded=0 AND COALESCE(c.blacklisted,0)=0
                   AND m.protondb_fetched_at IS NOT NULL
                   AND m.protondb_fetched_at <= datetime('now', ?)
                   AND (?=0 OR EXISTS(SELECT 1 FROM installs i WHERE i.game_id=g.id))))
              AND COALESCE(c.platform_type, 'pc') NOT IN ({marks})
            ORDER BY m.protondb_fetched_at ASC
        """, (missing_only, due_days, f"-{int(due_days)} days", installed_only, *consoles)).fetchall()


def get_games_missing_protondb() -> list:
    return get_games_for_protondb(missing_only=True)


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
              AND game_id IN (SELECT g.id FROM active_games g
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
            WHERE excluded.trailer_manual_override=1 OR metadata.trailer_manual_override=0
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
            SELECT g.*, m.steam_app_id, m.gog_product_id, m.release_date, m.developer, m.publisher, m.screenshots,
                   COALESCE(m.title, g.display_name, g.folder_name) AS title
            FROM active_games g
            LEFT JOIN metadata m ON m.game_id = g.id
            WHERE (m.trailer_url IS NULL OR m.trailer_url = '')
              AND (m.trailer_manual_override IS NULL OR m.trailer_manual_override = 0)
        """).fetchall()


_DETAIL_FIELDS = ("description", "developer", "publisher", "release_date", "genres")


def get_games_missing_steam_details(*, include_features=False) -> list:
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
            FROM active_games g
            JOIN metadata m ON m.game_id = g.id
            WHERE m.steam_app_id IS NOT NULL AND m.steam_app_id != 0
              AND (   (? AND m.store_features IS NULL) OR ((m.description IS NULL OR TRIM(m.description) = '') AND NOT EXISTS (
                        SELECT 1 FROM shared_payloads p WHERE p.game_id=g.id AND p.description=1))
                   OR m.developer    IS NULL OR TRIM(m.developer)    = ''
                   OR m.publisher    IS NULL OR TRIM(m.publisher)    = ''
                   OR m.release_date IS NULL OR TRIM(m.release_date) = ''
                   OR m.genres       IS NULL OR TRIM(m.genres) IN ('', '[]'))
        """, (include_features,)).fetchall()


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
            FROM active_games g
            LEFT JOIN metadata m ON m.game_id = g.id
            WHERE m.game_id IS NOT NULL
              AND (   ((m.description IS NULL OR TRIM(m.description) = '') AND NOT EXISTS (
                        SELECT 1 FROM shared_payloads p WHERE p.game_id=g.id AND p.description=1))
                   OR m.developer    IS NULL OR TRIM(m.developer)    = ''
                   OR m.publisher    IS NULL OR TRIM(m.publisher)    = ''
                   OR m.release_date IS NULL OR TRIM(m.release_date) = ''
                   OR m.genres       IS NULL OR TRIM(m.genres) IN ('', '[]'))
        """).fetchall()


def fill_metadata_gaps(game_id: int, fields: dict, *, expected_revision=..., app_id=...) -> list:
    """Merge public facts and fill empty fields and tags in one guarded transaction."""
    from db.tags import reconcile_tags
    from catalog.store_extras import decode
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT CASE WHEN EXISTS (SELECT 1 FROM shared_payloads p "
            "WHERE p.game_id=metadata.game_id AND p.description=1) THEN 'shared' ELSE description END "
            "AS description, developer, publisher, ip_holder, cover_url, release_date, genres, "
            "locked_fields, revision, steam_app_id, store_features FROM metadata WHERE game_id=?",
            (game_id,)).fetchone()
        if (not row or (expected_revision is not ... and row["revision"] != expected_revision)
                or (app_id is not ... and row["steam_app_id"] != app_id)):
            return []
        locked = set(json.loads(row["locked_fields"] or "[]"))
        updates = {}
        for col in _DETAIL_FIELDS + ("ip_holder", "cover_url"):
            new = fields.get(col)
            if col in locked or not new:
                continue
            if row[col] is None or str(row[col]).strip() in ("", "[]"):
                updates[col] = json.dumps(new) if col == "genres" and not isinstance(new, str) else new
        previous = decode(row["store_features"])
        facts = {**previous, **decode(fields.get("store_features"))}
        if facts != previous:
            updates["store_features"] = json.dumps(facts)
        if updates:
            sets = ", ".join(f"{c} = ?" for c in updates)
            conn.execute(f"UPDATE metadata SET {sets}, fetched_at=datetime('now') WHERE game_id=?",
                         (*updates.values(), game_id))
            if "description" in updates:
                from db.games import index_description
                index_description(conn, game_id, updates["description"])
            if "genres" in updates or "store_features" in updates:
                reconcile_tags(conn, game_id, updates)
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
    from db.games import get_game
    row = get_game(game_id)
    if not row or not row["media_gallery"]:
        return []
    try:
        data = json.loads(row["media_gallery"])
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, TypeError):
        return []
