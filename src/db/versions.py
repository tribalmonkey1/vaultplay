"""db.versions — split from the former monolithic db.py (code unchanged)."""


import json
import logging
import sqlite3
from typing import Optional


log = logging.getLogger(__name__)


from db.core import get_connection


# ── Version tracking helpers ──────────────────────────────────────────────────

def _normalize_base_url(url: str) -> str:
    """
    Normalize a site base_url for deduplication matching.
    Scheme-agnostic: http and https are treated as the same site.
    Strips leading 'www.', trailing slash, lowercases everything.
    Returns the normalized form WITHOUT a scheme prefix so that
    http://example.com and https://example.com both map to the same key.
    """
    import re as _re
    url = url.strip()
    # Strip scheme entirely for matching purposes
    m = _re.match(r'^https?://(?:www\.)?(.+)', url, _re.IGNORECASE)
    if m:
        rest = m.group(1).rstrip("/")
        return rest.lower()
    # No scheme — normalize as-is
    return url.lower().removeprefix("www.").rstrip("/")


def get_version_sites() -> list:
    """Return all version_sites rows ordered by label, each with its
    `platform` (one per site for now; see version_site_platforms)."""
    with get_connection() as conn:
        return conn.execute("""
            SELECT s.*, COALESCE(
                (SELECT platform FROM version_site_platforms p
                 WHERE p.site_id = s.id ORDER BY platform LIMIT 1), 'pc') AS platform
            FROM version_sites s ORDER BY s.label COLLATE NOCASE
        """).fetchall()


def get_site_platform(site_id: int) -> str:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT platform FROM version_site_platforms WHERE site_id=? "
            "ORDER BY platform LIMIT 1", (site_id,)).fetchone()
    return row["platform"] if row else "pc"


def set_site_platform(site_id: int, platform: str) -> None:
    """Make `platform` this site's (only) platform."""
    with get_connection() as conn:
        conn.execute("DELETE FROM version_site_platforms WHERE site_id=?", (site_id,))
        conn.execute("INSERT INTO version_site_platforms (site_id, platform) VALUES (?, ?)",
                     (site_id, platform or "pc"))


# SQL fragment: the game aliased `g` is on a platform this site (param) covers.
_GAME_ON_SITE_PLATFORM = """
    COALESCE((SELECT c2.platform_type FROM categories c2
              WHERE c2.folder_name = g.category), 'pc')
    IN (SELECT platform FROM version_site_platforms WHERE site_id = ?)"""


def game_on_site_platform(game_id: int, site_id: int) -> bool:
    with get_connection() as conn:
        return conn.execute(
            f"SELECT 1 FROM active_games g WHERE g.id=? AND {_GAME_ON_SITE_PLATFORM}",
            (game_id, site_id)).fetchone() is not None


def get_or_create_version_site_by_base_url(base_url: str, label: str = "",
                                            suffix: str = "",
                                            auto_track: bool = False,
                                            platform: str = "pc",
                                            rss_url: str = "") -> sqlite3.Row:
    """
    Look up a version_sites row by normalized base_url.
    If found, return it (ignoring label/suffix/auto_track — caller uses the
    existing row as-is; those fields are only written on creation).
    If not found, create and return a new row.

    Normalization: lowercase scheme+host, strip leading www., strip trailing slash,
    treat http/https as the same site (stores whichever scheme was passed).
    """
    norm = _normalize_base_url(base_url)
    with get_connection() as conn:
        # Match against all sites' normalized base_urls
        rows = conn.execute("SELECT * FROM version_sites").fetchall()
        for row in rows:
            if _normalize_base_url(row["base_url"]) == norm:
                return row
        # Not found — create
        display_label = label or _base_url_to_label(base_url)
        conn.execute("""
            INSERT INTO version_sites (label, base_url, suffix, auto_track_new_games, rss_url)
            VALUES (?, ?, ?, ?, ?)
        """, (display_label, base_url.rstrip("/"), suffix,
              1 if auto_track else 0, rss_url.strip()))
        row = conn.execute(
            "SELECT * FROM version_sites WHERE id=last_insert_rowid()"
        ).fetchone()
        conn.execute("INSERT OR IGNORE INTO version_site_platforms (site_id, platform) "
                     "VALUES (?, ?)", (row["id"], platform or "pc"))
        return row


def _base_url_to_label(base_url: str) -> str:
    """Derive a human-readable label from a base_url (e.g. 'https://example.com' → 'example.com')."""
    import re as _re
    m = _re.match(r'^https?://(?:www\.)?([^/]+)', base_url, _re.IGNORECASE)
    return m.group(1) if m else base_url


def update_version_site(site_id: int, label: str = None, base_url: str = None,
                        suffix: str = None, auto_track_new_games: bool = None,
                        rss_url: str = None):
    """Update one or more fields of a version_sites row. None = leave unchanged."""
    updates = []
    params  = []
    if label is not None:
        updates.append("label=?"); params.append(label)
    if base_url is not None:
        updates.append("base_url=?"); params.append(base_url.rstrip("/"))
    if suffix is not None:
        updates.append("suffix=?"); params.append(suffix)
    if rss_url is not None:
        updates.append("rss_url=?")
        params.append(rss_url.strip())
    if auto_track_new_games is not None:
        updates.append("auto_track_new_games=?")
        params.append(1 if auto_track_new_games else 0)
    if not updates:
        return
    params.append(site_id)
    with get_connection() as conn:
        conn.execute(
            f"UPDATE version_sites SET {', '.join(updates)} WHERE id=?",
            params
        )


def rss_window(site_id: int, scope: str) -> set:
    with get_connection() as conn:
        row = conn.execute("SELECT item_ids FROM version_rss_windows WHERE site_id=? AND scope=?",
                           (site_id, scope)).fetchone()
        return set(json.loads(row["item_ids"])) if row else set()


def reserve_rss(url, now, interval, *, preview=False, fetched_at=None):
    """Read today's snapshot. A preview must not reserve a production poll."""
    with get_connection() as conn:
        if not preview:
            conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM version_rss_cache WHERE url=?", (url,)).fetchone()
        if row and 0 <= now - row["attempted_at"] < interval:
            # Retain the previous snapshot for change detection across failures,
            # but never serve yesterday's listings as today's successful poll.
            valid = row["last_success_at"] == row["attempted_at"]
            return False, row["entries"] if valid else None, row["attempted_at"]
        stamp = now if fetched_at is None else fetched_at
        if not preview:
            conn.execute("""
                INSERT INTO version_rss_cache (url, attempted_at) VALUES (?, ?)
                ON CONFLICT(url) DO UPDATE SET attempted_at=excluded.attempted_at, pending_library=0
            """, (url, stamp))
        return True, None, stamp


def cache_rss(url, now, entries):
    with get_connection() as conn:
        # A scan or wishlist refresh can get today's feed before the library
        # timer. Make the library consume that snapshot before starting a new day.
        conn.execute("""
            UPDATE version_rss_cache SET
              updated_at=CASE WHEN entries IS :entries THEN updated_at ELSE :now END,
              entries=:entries, last_success_at=:now, pending_library=EXISTS(
                SELECT 1 FROM version_sites s WHERE s.rss_url=:url
                AND (EXISTS(SELECT 1 FROM version_trackers t WHERE t.site_id=s.id)
                  OR EXISTS(SELECT 1 FROM version_autotrack_log l WHERE l.site_id=s.id))
            ) WHERE url=:url AND attempted_at=:now
        """, {"entries": json.dumps(entries), "url": url, "now": now})


def note_shared_rss(url, attempted, success, updated):
    """Store local scheduling state only. Re-reading a snapshot never re-arms it."""
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO version_rss_cache (url, attempted_at, last_success_at, updated_at, pending_library)
            VALUES (:url, :attempted, :success, :updated, :success IS :attempted AND EXISTS(
                SELECT 1 FROM version_sites s WHERE s.rss_url=:url
                AND (EXISTS(SELECT 1 FROM version_trackers t WHERE t.site_id=s.id)
                  OR EXISTS(SELECT 1 FROM version_autotrack_log l WHERE l.site_id=s.id))
            ))
            ON CONFLICT(url) DO UPDATE SET
              pending_library=CASE WHEN attempted_at=excluded.attempted_at
                THEN pending_library ELSE excluded.pending_library END,
              attempted_at=excluded.attempted_at, last_success_at=excluded.last_success_at,
              updated_at=excluded.updated_at, entries=NULL
        """, dict(url=url, attempted=attempted, success=success, updated=updated))


def rss_site_statuses():
    """Read timestamps for the settings page without loading the feed bodies."""
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT s.id, s.rss_url, r.attempted_at, r.last_success_at, r.updated_at
            FROM version_sites s LEFT JOIN version_rss_cache r ON r.url=s.rss_url
            WHERE s.auto_track_new_games=1 AND s.rss_url!=''
        """)
        return {r["id"]: r for r in rows}


def rss_library_complete(urls):
    with get_connection() as conn:
        conn.executemany("UPDATE version_rss_cache SET pending_library=0 WHERE url=?",
                         [(url,) for url in set(urls)])


def rss_last_attempts():
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT DISTINCT s.rss_url,
                   CASE WHEN r.pending_library THEN 0 ELSE r.attempted_at END AS attempted_at
            FROM version_sites s
            LEFT JOIN version_rss_cache r ON r.url = s.rss_url
            WHERE s.auto_track_new_games=1 AND s.rss_url!=''
        """)
        return {r["rss_url"]: r["attempted_at"] for r in rows}


def save_rss_window(site, scope: str, item_ids: set):
    """Ignore a stale response if the site was deleted or edited during the run."""
    if not item_ids:
        return
    with get_connection() as conn:
        conn.execute("""
            INSERT OR REPLACE INTO version_rss_windows (site_id, scope, item_ids)
            SELECT id, ?, ? FROM version_sites WHERE id=? AND rss_url=? AND base_url=?
        """, (scope, json.dumps(sorted(item_ids)), site["id"], site["rss_url"], site["base_url"]))


def delete_version_site(site_id: int):
    """
    Delete a version_sites row. Cascades to version_trackers and
    version_autotrack_log rows for this site via ON DELETE CASCADE.
    Caller should confirm the cascade count before calling.
    """
    with get_connection() as conn:
        conn.execute("DELETE FROM version_sites WHERE id=?", (site_id,))


def count_trackers_for_site(site_id: int) -> int:
    """Return how many version_trackers rows reference this site (for deletion warning)."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM version_trackers WHERE site_id=?", (site_id,)
        ).fetchone()
        return row["n"] if row else 0


def add_version_tracker(game_id: int, site_id: int, path: str,
                        is_manual: bool = False) -> sqlite3.Row:
    """
    Create or update a version_trackers row for this (game, site) pair.
    If the row already exists (UNIQUE constraint), the path is updated and
    previously stored version values are reset — because a path change means
    the old versions came from a different page entirely.

    is_manual: True for an exact path from RSS or a human directly pasting/editing a
    URL (AddTrackerSection, TrackerRow's Save & Recheck) — False when the
    caller is a formula/auto-track worker building a slug-based path
    (VersionAutoTrackWorker, VersionBackfillWorker). Controls whether the
    SITE's configured `suffix` gets appended when computing source_url (see
    get_trackers_for_game()/get_all_trackers()) — a manually-typed URL
    already represents the complete intended path; appending a formula
    site's suffix on top of it produces a broken, duplicated URL when the
    same base_url happens to already exist as a formula site for other
    games (confirmed real bug: a manually-added tracker producing
    ".../clair-obscur-expedition-33-download/-download/"). Set on every
    call, not just creation, so re-editing a tracker's path correctly
    re-asserts manual intent even if it was formula-created originally.
    Returns the row after upsert.
    """
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO version_trackers (game_id, site_id, path, is_manual)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(game_id, site_id) DO UPDATE SET
                path           = excluded.path,
                is_manual      = excluded.is_manual,
                -- Editing the path invalidates any previously-found version
                -- (the old value was from a different URL).
                dotted_version = NULL,
                plain_version  = NULL,
                date_version   = NULL,
                last_status    = NULL,
                last_error     = NULL,
                last_checked_at = NULL
        """, (game_id, site_id, path, 1 if is_manual else 0))
        # A later manual removal shouldn't put this game back on the RSS watch list.
        conn.execute("DELETE FROM version_autotrack_log WHERE game_id=? AND site_id=?",
                     (game_id, site_id))
        return conn.execute("""
            SELECT * FROM version_trackers
            WHERE game_id=? AND site_id=?
        """, (game_id, site_id)).fetchone()


def remove_version_tracker(tracker_id: int):
    """Delete a specific tracker row by its primary key."""
    with get_connection() as conn:
        conn.execute("DELETE FROM version_trackers WHERE id=?", (tracker_id,))


def update_version_tracker_result(tracker_id: int, status: str,
                                   dotted_version: Optional[str] = None,
                                   plain_version:  Optional[str] = None,
                                   date_version:   Optional[str] = None,
                                   error_msg:      Optional[str] = None,
                                   version_codes:  Optional[list] = None,
                                   hypervisor:     Optional[bool] = None):
    """
    Record the result of a version check.

    - last_status, last_error, last_checked_at always update.
    - On 'ok' the stored values become what the page shows now — all three
      together, so a value the page no longer shows is cleared. A wrong
      value (an install size read as a version) is corrected by the next
      check instead of sticking. The "Latest" version across all of a
      game's trackers is still the highest (get_best_versions_for_game).
    - An 'ok' that yielded only release codes nothing matched leaves the
      stored values alone (no usable reading).
    - On 'error' or 'no_match', stored values are left as-is.
    - If tracker_id no longer exists (deleted while checking), no-op.
    - hypervisor: on 'ok', whether the page flags HYPERVISOR (None leaves it).
    """
    from tracking import version_check as _vc
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM version_trackers WHERE id=?", (tracker_id,)
        ).fetchone()
        if not row:
            return  # deleted mid-check — no-op

        # A release code ("v302256" for Steam's 1.0302256) that matches one
        # of the game's linked versions stands for that version and build.
        if status == "ok" and version_codes:
            for code in version_codes:
                hit = resolve_version_code(row["game_id"], code, conn=conn)
                if hit and (not dotted_version
                            or _vc.sort_key(hit[0]) > _vc.sort_key(dotted_version)):
                    dotted_version, plain_version = hit

        values = (row["dotted_version"], row["plain_version"], row["date_version"])
        if status == "ok" and (dotted_version or plain_version or date_version):
            values = (dotted_version, plain_version, date_version)

        conn.execute("""
            UPDATE version_trackers
            SET last_status     = ?,
                last_error      = ?,
                last_checked_at = datetime('now'),
                dotted_version  = ?,
                plain_version   = ?,
                date_version    = ?
            WHERE id = ?
        """, (status, error_msg, *values, tracker_id))
        if status == "ok" and hypervisor is not None:
            # only PC trackers' flags count (a console site's page isn't
            # about this PC copy's privileges)
            sp = conn.execute("SELECT platform FROM version_site_platforms WHERE site_id=?",
                              (row["site_id"],)).fetchone()
            if sp and (sp["platform"] or "pc") != "pc":
                hypervisor = False
            conn.execute("UPDATE version_trackers SET hypervisor=? WHERE id=?",
                         (1 if hypervisor else 0, tracker_id))


def get_trackers_for_game(game_id: int) -> list:
    """Return all version_trackers rows for a game, joined with site info."""
    with get_connection() as conn:
        return conn.execute("""
            SELECT vt.*, vs.label, vs.base_url, vs.suffix,
                   (vs.base_url || vt.path ||
                    CASE WHEN vt.is_manual = 1 THEN '' ELSE vs.suffix END
                   ) AS source_url
            FROM version_trackers vt
            JOIN version_sites vs ON vs.id = vt.site_id
            WHERE vt.game_id = ?
            ORDER BY vs.label COLLATE NOCASE
        """, (game_id,)).fetchall()


def get_all_trackers(include_blacklisted: bool = False) -> list:
    """
    Return all version_trackers rows joined with site and game info.
    Excludes games in blacklisted categories unless include_blacklisted=True.
    Used by the recurring recheck worker and Check All Now.
    """
    blacklist_clause = "" if include_blacklisted else """
        AND (c.blacklisted IS NULL OR c.blacklisted = 0)
    """
    with get_connection() as conn:
        return conn.execute(f"""
            SELECT vt.*, vs.label, vs.base_url, vs.suffix,
                   (vs.base_url || vt.path ||
                    CASE WHEN vt.is_manual = 1 THEN '' ELSE vs.suffix END
                   ) AS source_url,
                   g.folder_name, g.display_name, g.category,
                   COALESCE(m.title, g.display_name, g.folder_name) AS title
            FROM version_trackers vt
            JOIN version_sites vs ON vs.id  = vt.site_id
            JOIN active_games g          ON g.id   = vt.game_id
            LEFT JOIN metadata m  ON m.game_id = g.id
            LEFT JOIN categories c ON c.folder_name = g.category
            WHERE 1=1 {blacklist_clause}
            ORDER BY title COLLATE NOCASE
        """).fetchall()



# A "not on this site" answer is only trusted while the game is still looked
# up by the same names, and for NO_MATCH_RETRY_DAYS — sites add pages later.
NO_MATCH_RETRY_DAYS = 30


def log_autotrack_attempt(game_id: int, site_id: int, result: str,
                          tried_key: Optional[str] = None):
    """
    Record a 'no_match' or 'error' result from the auto-track pass, with the
    names it was based on (version_check.tracking_key). A 'no_match' holds
    off further attempts for this pair until those names change or
    NO_MATCH_RETRY_DAYS pass; 'error' entries are retried on the next scan.
    """
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO version_autotrack_log
                (game_id, site_id, last_attempted_at, last_result, tried_key)
            VALUES (?, ?, datetime('now'), ?, ?)
            ON CONFLICT(game_id, site_id) DO UPDATE SET
                last_attempted_at = datetime('now'),
                last_result       = excluded.last_result,
                tried_key         = excluded.tried_key
        """, (game_id, site_id, result, tried_key))


def _worth_asking(row) -> bool:
    """Not (still) confirmed absent from this site: no recent 'no_match' for
    the names the game is looked up by now."""
    from tracking import version_check
    if row["log_result"] != "no_match":
        return True
    if (row["log_key"] or "") != version_check.tracking_key(row):
        return True                      # matched / renamed / cleaned since
    return bool(row["log_stale"])        # older than NO_MATCH_RETRY_DAYS


_CANDIDATE_SELECT = """
    SELECT g.id, g.folder_name, g.display_name, g.category,
           m.title AS title,
           l.last_result AS log_result, l.tried_key AS log_key, l.last_attempted_at,
           (l.last_attempted_at IS NULL
            OR l.last_attempted_at < datetime('now', ?)) AS log_stale
    FROM active_games g
    LEFT JOIN metadata m   ON m.game_id = g.id
    LEFT JOIN categories c ON c.folder_name = g.category
    LEFT JOIN version_autotrack_log l ON l.game_id = g.id AND l.site_id = ?
    WHERE (c.blacklisted IS NULL OR c.blacklisted = 0)
      AND COALESCE(c.platform_type, 'pc') IN
          (SELECT platform FROM version_site_platforms WHERE site_id = ?)
      AND g.id NOT IN (SELECT game_id FROM version_trackers WHERE site_id = ?)
"""


def get_rss_candidates_for_site(site_id: int) -> list:
    """Only games already searched for and still absent on this platform."""
    with get_connection() as conn:
        return conn.execute(_CANDIDATE_SELECT + " AND l.last_result='no_match'",
                            (f"-{NO_MATCH_RETRY_DAYS} days", site_id, site_id, site_id)).fetchall()


def get_unattempted_new_games_for_site(site_id: int,
                                        new_game_ids: list) -> list:
    """
    Filter a list of new game IDs to those that should be auto-tracked
    for this site: not already tracked there, and not confirmed absent
    (_worth_asking). Excludes games in blacklisted categories, and games on
    a platform the site isn't set up for (see version_site_platforms).
    Rows carry title (matched, may be None), display_name and folder_name —
    version_check.tracking_names() turns them into names to try.
    """
    if not new_game_ids:
        return []
    placeholders = ",".join("?" * len(new_game_ids))
    with get_connection() as conn:
        rows = conn.execute(_CANDIDATE_SELECT + f" AND g.id IN ({placeholders})",
                            (f"-{NO_MATCH_RETRY_DAYS} days", site_id, site_id, site_id,
                             *new_game_ids)).fetchall()
    return [r for r in rows if _worth_asking(r)]


def get_backfill_candidates_for_site(site_id: int) -> list:
    """
    All library games worth checking against this site (Backfill Library):
    not already tracked there, not confirmed absent (_worth_asking), not in a
    blacklisted category, on a platform the site covers.
    """
    with get_connection() as conn:
        rows = conn.execute(
            _CANDIDATE_SELECT + " ORDER BY COALESCE(m.title, g.display_name, g.folder_name) COLLATE NOCASE",
            (f"-{NO_MATCH_RETRY_DAYS} days", site_id, site_id, site_id)).fetchall()
    return [r for r in rows if _worth_asking(r)]


# ── NAS version helpers (metadata.current_version_*) ──────────────────────────
# The base game's own detected version, refreshed on every scan — distinct
# from installed_version_* on `installs` (what's actually installed right
# now) and from game_addons' detected_version_* (updates/DLC/crackfix, not
# the base game). This is "what version is sitting on the NAS right now",
# regardless of whether the game is installed at all.

def set_nas_version(game_id: int, dotted: Optional[str] = None,
                    plain: Optional[str] = None, date: Optional[str] = None):
    """
    Upsert the base game's NAS-detected version into metadata. Called by
    scanner.py on every scan pass, not just at install time — this is a
    plain overwrite (not monotonic like installed_version_*), since it
    represents "what's on the NAS right now" and should track a NAS
    replacement (e.g. Derrick's Dave the Diver incident) faithfully rather
    than remembering a stale higher value.
    Only the field(s) passed are written — passing None for a field leaves
    it unchanged, matching set_installed_version()'s partial-update contract.
    Creates the metadata row if one doesn't exist yet (e.g. metadata hasn't
    been fetched from SGDB/IGDB for this game).
    """
    updates = []
    params  = []
    if dotted is not None:
        updates.append("current_version_dotted=?"); params.append(dotted)
    if plain is not None:
        updates.append("current_version_plain=?"); params.append(plain)
    if date is not None:
        updates.append("current_version_date=?"); params.append(date)
    if not updates:
        return
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO metadata (game_id) VALUES (?)
            ON CONFLICT(game_id) DO NOTHING
        """, (game_id,))
        params.append(game_id)
        conn.execute(
            f"UPDATE metadata SET {', '.join(updates)} WHERE game_id=?",
            params
        )


def get_nas_version(game_id: int) -> dict:
    """
    Return {"dotted": str|None, "plain": str|None, "date": str|None} for
    the base game's NAS-detected version. All None if never detected
    (e.g. this game's archive/exe/folder name carries no version signal at
    all — a real, expected case, not an error).
    """
    with get_connection() as conn:
        row = conn.execute("""
            SELECT current_version_dotted, current_version_plain, current_version_date
            FROM metadata WHERE game_id=?
        """, (game_id,)).fetchone()
    if not row:
        return {"dotted": None, "plain": None, "date": None}
    return {
        "dotted": row["current_version_dotted"],
        "plain":  row["current_version_plain"],
        "date":   row["current_version_date"],
    }


# ── NAS / installed version pairs (version + build) ───────────────────────────
# A base game's NAS version can be a dotted version ("1.6.23508"), a plain
# build / Switch update number ("28572959" / "1966080"), or both — both means
# they describe the same release, and that pair is recorded in
# version_equivalences so a tracker reporting only one of them still compares.

_VERSION_KEYS = ("dotted", "plain", "date")


def link_version_pair(game_id: int, dotted: Optional[str], plain: Optional[str],
                      keep_existing: bool = False, source: Optional[str] = None) -> bool:
    """Record that `plain` (build / update no.) and `dotted` are one release.
    keep_existing=True leaves a build that's already linked alone (used by
    the SteamDB feed, so pairs the user typed or a file name gave win).
    Returns True if a row was added or changed."""
    if not (dotted and plain):
        return False
    conflict = ("DO NOTHING" if keep_existing
                else "DO UPDATE SET dotted_value=excluded.dotted_value, source=excluded.source")
    with get_connection() as conn:
        cur = conn.execute(f"""
            INSERT INTO version_equivalences (game_id, plain_value, dotted_value, source)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(game_id, plain_value) {conflict}
        """, (game_id, plain, dotted, source))
        return cur.rowcount > 0


def get_steamdb_link_candidates() -> list:
    """Games where pairing builds with versions from SteamDB's patch feed
    could change something — a Steam app ID, not in a blacklisted category,
    and at least one of:
      * the NAS or installed version has only one of version/build
      * a tracker has no stored value yet (its page may only show a release
        code like "v302256-17280", which needs a linked version to resolve)
      * a tracker and the NAS copy share no bucket (tracker shows only
        builds, NAS knows only the version, or the other way round)
    Only PC games: metadata finds a Steam app ID by name for any game, so a
    Switch copy of a game that's also on Steam has one too — but Steam's
    builds and versions aren't the Switch release's.
    Rows: game_id, steam_app_id, title."""
    from emulation import platforms
    has = "COALESCE({0}, '') <> ''".format
    one_sided = "(({0}) <> ({1}))"
    nas_d, nas_p = has("m.current_version_dotted"), has("m.current_version_plain")
    inst_d, inst_p = has("i.installed_version_dotted"), has("i.installed_version_plain")
    vt_d, vt_p, vt_t = (has("vt.dotted_version"), has("vt.plain_version"),
                        has("vt.date_version"))
    with get_connection() as conn:
        rows = conn.execute(f"""
            SELECT g.id AS game_id, m.steam_app_id, c.platform_type,
                   COALESCE(m.title, g.display_name, g.folder_name) AS title
            FROM active_games g
            JOIN metadata m ON m.game_id = g.id
            LEFT JOIN installs i ON i.game_id = g.id
            LEFT JOIN categories c ON c.folder_name = g.category
            WHERE m.steam_app_id IS NOT NULL AND m.steam_app_id > 0
              AND (c.blacklisted IS NULL OR c.blacklisted = 0)
              AND ({one_sided.format(nas_d, nas_p)}
                   OR (i.game_id IS NOT NULL AND {one_sided.format(inst_d, inst_p)})
                   OR EXISTS (
                        SELECT 1 FROM version_trackers vt
                        WHERE vt.game_id = g.id
                          AND (NOT ({vt_d} OR {vt_p} OR {vt_t})
                               OR (({nas_d} OR {nas_p})
                                   AND ({vt_d} OR {vt_p})
                                   AND NOT (({vt_d} AND {nas_d}) OR ({vt_p} AND {nas_p}))))))
            ORDER BY title COLLATE NOCASE
        """).fetchall()
    return [r for r in rows if platforms.is_pc(r["platform_type"])]

def resolve_version_code(game_id: int, code: str, conn=None) -> Optional[tuple]:
    """(dotted, build) for a release code like "302256" (from "v302256-17280")
    when one of the game's linked versions ends with it after its last dot —
    Steam's "1.0302256". Codes under 5 digits never match (too ambiguous).
    Returns the highest such version, or None."""
    if not code or len(code) < 5 or not code.isdigit():
        return None
    sql = ("SELECT plain_value, dotted_value FROM version_equivalences "
           "WHERE game_id=? AND dotted_value LIKE ?")
    args = (game_id, f"%.%{code}")
    if conn is None:
        with get_connection() as c:
            rows = c.execute(sql, args).fetchall()
    else:
        rows = conn.execute(sql, args).fetchall()
    hits = [(r["dotted_value"], r["plain_value"]) for r in rows
            if r["dotted_value"].rsplit(".", 1)[-1].endswith(code)]
    if not hits:
        return None
    from tracking import version_check as vc
    return max(hits, key=lambda h: (vc.sort_key(h[0]), int(h[1]) if h[1].isdigit() else 0))



def record_scanned_nas_version(game_id: int, source: str, dotted: Optional[str],
                               plain: Optional[str], date: Optional[str],
                               dlc_count: Optional[int]) -> bool:
    """
    Store what a scan read from the game's file/folder name (`source`).
    A manual NAS version is kept until `source` changes (a newer download
    replaced the file); after that the scan's values win again — unless the
    new name carries no version at all, in which case the manual value stays.
    Detected values are written as a set (a stale build never sticks to a
    new version). Returns True if anything changed.
    """
    new = {"dotted": dotted, "plain": plain, "date": date}
    has_version = any(new.values())
    with get_connection() as conn:
        conn.execute("INSERT INTO metadata (game_id) VALUES (?) ON CONFLICT(game_id) DO NOTHING",
                     (game_id,))
        row = conn.execute("""
            SELECT current_version_dotted AS dotted, current_version_plain AS plain,
                   current_version_date AS date, nas_version_manual AS manual,
                   nas_version_source AS source, nas_dlc_count AS dlc
            FROM metadata WHERE game_id=?""", (game_id,)).fetchone()
        old = {k: row[k] for k in _VERSION_KEYS}
        manual = bool(row["manual"])
        same_file = row["source"] is None or row["source"] == source
        if manual and (same_file or not has_version):
            # Keep the user's values; just remember which file they belong to.
            if row["source"] != source or row["dlc"] != dlc_count:
                conn.execute("UPDATE metadata SET nas_version_source=?, nas_dlc_count=? "
                             "WHERE game_id=?", (source, dlc_count, game_id))
            return False
        if not has_version and same_file:
            # Same file and nothing readable this time (or the first scan
            # since source tracking): keep what's stored rather than wiping
            # it. Values are only cleared when the file itself changed.
            new = old
        changed = (new != old or row["source"] != source or row["dlc"] != dlc_count
                   or manual)
        if changed:
            conn.execute("""
                UPDATE metadata SET current_version_dotted=?, current_version_plain=?,
                       current_version_date=?, nas_version_source=?, nas_dlc_count=?,
                       nas_version_manual=0
                WHERE game_id=?""",
                (new["dotted"], new["plain"], new["date"], source, dlc_count, game_id))
    if changed:
        link_version_pair(game_id, new["dotted"], new["plain"])
        log.info("NAS version for game_id=%d (%s): %s", game_id, source,
                 " / ".join(x for x in (new["dotted"], new["plain"], new["date"]) if x)
                 or "none")
    return changed


def set_nas_version_manual(game_id: int, dotted: Optional[str], plain: Optional[str]) -> None:
    """User-entered NAS version/build (either may be None to clear it)."""
    with get_connection() as conn:
        conn.execute("INSERT INTO metadata (game_id) VALUES (?) ON CONFLICT(game_id) DO NOTHING",
                     (game_id,))
        conn.execute("""
            UPDATE metadata SET current_version_dotted=?, current_version_plain=?,
                   current_version_date=NULL, nas_version_manual=1
            WHERE game_id=?""", (dotted or None, plain or None, game_id))
    link_version_pair(game_id, dotted, plain)


def set_installed_version_manual(game_id: int, dotted: Optional[str], plain: Optional[str]) -> None:
    """User-entered installed version/build (overwrites all three columns)."""
    with get_connection() as conn:
        conn.execute("""
            UPDATE installs SET installed_version_dotted=?, installed_version_plain=?,
                   installed_version_date=NULL
            WHERE game_id=?""", (dotted or None, plain or None, game_id))
    link_version_pair(game_id, dotted, plain)


def seed_installed_from_nas(game_id: int, only_if_empty: bool = False) -> bool:
    """Set the installed version to the NAS version (what was just installed).
    Returns True if a NAS version existed and was copied."""
    nas = get_nas_version(game_id)
    if not any(nas.values()):
        return False
    with get_connection() as conn:
        if only_if_empty:
            row = conn.execute("""
                SELECT installed_version_dotted, installed_version_plain, installed_version_date
                FROM installs WHERE game_id=?""", (game_id,)).fetchone()
            if not row or any(row):
                return False
        conn.execute("""
            UPDATE installs SET installed_version_dotted=?, installed_version_plain=?,
                   installed_version_date=?
            WHERE game_id=?""", (nas["dotted"], nas["plain"], nas["date"], game_id))
    return True


def get_nas_version_info(game_id: int) -> dict:
    """NAS version plus {"manual": bool, "dlc_count": int|None}."""
    with get_connection() as conn:
        row = conn.execute("""
            SELECT current_version_dotted, current_version_plain, current_version_date,
                   nas_version_manual, nas_dlc_count
            FROM metadata WHERE game_id=?""", (game_id,)).fetchone()
    if not row:
        return {"dotted": None, "plain": None, "date": None, "manual": False, "dlc_count": None}
    return {"dotted": row["current_version_dotted"], "plain": row["current_version_plain"],
            "date": row["current_version_date"], "manual": bool(row["nas_version_manual"]),
            "dlc_count": row["nas_dlc_count"]}



def nas_newer_than_installed(game_id: int) -> bool:
    from db.installs import get_installed_version
    inst = get_installed_version(game_id)
    if not any(inst.values()):
        return False
    return compare_version_dicts(game_id, get_nas_version(game_id), inst) > 0


def mark_nas_update_notified(game_id: int, version_label: str, *, conn=None) -> bool:
    """Claim one NAS version, optionally in the caller's notification transaction."""
    if conn is None:
        with get_connection() as conn:
            return mark_nas_update_notified(game_id, version_label, conn=conn)
    return conn.execute("""
        UPDATE metadata SET nas_update_notified=?
        WHERE game_id=? AND nas_update_notified IS NOT ?
    """, (version_label, game_id, version_label)).rowcount > 0


# ── Shared version comparison ─────────────────────────────────────────────────
# One set of rules for everything that compares versions — the detail page's
# "Latest" rows, NAS vs installed, the Updates Available filter and the
# version-update notification:
#   * a value is dotted (1.6.2), plain (build / Switch update no.) or date
#   * buckets are never compared with each other; dotted first, then plain,
#     then date, using only buckets both sides have — so the same version
#     with a newer build still counts as newer
#   * a version and build recorded as one release (version_equivalences)
#     fill in each other's missing half before comparing


def _bucket_keys() -> tuple:
    from tracking import version_check as vc   # local: version_check imports db
    return (("dotted", vc.sort_key), ("plain", vc.sort_key), ("date", vc.date_sort_key))


def _safe_key(key, value):
    try:
        return key(value)
    except Exception:
        return None


def _equiv_maps(rows) -> tuple:
    """({build: version}, {version: highest build}) from (plain_value,
    dotted_value) rows of one game."""
    from tracking import version_check as vc
    p2d, d2p = {}, {}
    for plain, dotted in rows:
        p2d[plain] = dotted
        cur = d2p.get(dotted)
        if cur is None or vc.sort_key(plain) > vc.sort_key(cur):
            d2p[dotted] = plain
    return p2d, d2p


def _load_equiv_maps(game_id: int, conn=None) -> tuple:
    sql = "SELECT plain_value, dotted_value FROM version_equivalences WHERE game_id=?"
    if conn is None:
        with get_connection() as c:
            rows = c.execute(sql, (game_id,)).fetchall()
    else:
        rows = conn.execute(sql, (game_id,)).fetchall()
    return _equiv_maps((r["plain_value"], r["dotted_value"]) for r in rows)


def _fill(v: dict, maps: tuple) -> dict:
    """Copy of `v` with a missing dotted/plain filled in from a linked pair."""
    if bool(v.get("dotted")) == bool(v.get("plain")):
        return dict(v)
    p2d, d2p = maps
    v = dict(v)
    if v.get("plain"):
        v["dotted"] = p2d.get(v["plain"])
    else:
        v["plain"] = d2p.get(v["dotted"])
    return v


def _compare_filled(a: dict, b: dict) -> int:
    """1 if `a` is newer than `b`, -1 if older, 0 if equal or not comparable."""
    for k, key in _bucket_keys():
        if a.get(k) and b.get(k):
            ka, kb = _safe_key(key, a[k]), _safe_key(key, b[k])
            if ka is None or kb is None:
                return 0
            if ka != kb:
                return 1 if ka > kb else -1
    return 0


def _best_of_trackers(rows, p2d: dict) -> dict:
    """Highest dotted/plain/date across tracker rows, with the winning row
    for each: {"dotted": (value, row) | None, ...}. A build that's linked to
    a version also counts as that version. Ties go to the most recently
    checked row, then the lowest id."""
    best = {"dotted": None, "plain": None, "date": None}
    keys = dict(_bucket_keys())

    def offer(k, value, row):
        if not value:
            return
        kv = _safe_key(keys[k], value)
        if kv is None:
            return
        rank = (kv, row["last_checked_at"] or "", -row["id"])
        if best[k] is None or rank > best[k][2]:
            best[k] = (value, row, rank)

    for r in rows:
        offer("dotted", r["dotted_version"], r)
        if r["plain_version"]:
            offer("dotted", p2d.get(r["plain_version"]), r)
        offer("plain", r["plain_version"], r)
        offer("date", r["date_version"], r)
    return {k: (v[0], v[1]) if v else None for k, v in best.items()}


def _tracker_cmp(a: dict, b: dict):
    """Like _compare_filled(), but None when the two share no bucket at all
    (nothing to compare), so "equal" and "can't tell" stay apart."""
    shared = False
    for k, key in _bucket_keys():
        if a.get(k) and b.get(k):
            ka, kb = _safe_key(key, a[k]), _safe_key(key, b[k])
            if ka is None or kb is None:
                continue
            shared = True
            if ka != kb:
                return 1 if ka > kb else -1
    return 0 if shared else None


def sort_tracker_versions(entries: list, maps: tuple = None) -> list:
    """Tracker entries ({"dotted", "plain", "date", "hypervisor",
    "checked_at", "label", ...}) newest version first:
      * one with a version above one without
      * newer version first (same rules as compare_version_dicts; a linked
        version/build pair fills in the missing half)
      * the same version: the page NOT flagged HYPERVISOR first
      * otherwise (same, or nothing to compare): most recently checked,
        then by name"""
    from functools import cmp_to_key
    maps = maps or ({}, {})
    rows = [(_fill(e, maps), e) for e in entries]

    def has(f):
        return any(f.get(k) for k in ("dotted", "plain", "date"))

    def cmp(x, y):
        (fa, a), (fb, b) = x, y
        if has(fa) != has(fb):
            return -1 if has(fa) else 1
        c = _tracker_cmp(fa, fb)
        if c:
            return -c
        if c == 0 and bool(a.get("hypervisor")) != bool(b.get("hypervisor")):
            return 1 if a.get("hypervisor") else -1
        ca, cb = a.get("checked_at") or "", b.get("checked_at") or ""
        if ca != cb:
            return -1 if ca > cb else 1
        la, lb = str(a.get("label") or "").lower(), str(b.get("label") or "").lower()
        return (la > lb) - (la < lb)

    return [e for _f, e in sorted(rows, key=cmp_to_key(cmp))]


def get_tracker_versions_for_game(game_id: int) -> list:
    """Every tracker of a game with what its page shows, newest version
    first (sort_tracker_versions): [{"id", "label", "url", "dotted",
    "plain", "date", "hypervisor", "checked_at", "status"}]. status is the
    last check's: 'ok' | 'no_match' | 'error' | None (not checked yet)."""
    rows = get_trackers_for_game(game_id)
    entries = [{"id": r["id"],
                "label": r["label"] or _base_url_to_label(r["base_url"] or ""),
                "url": r["source_url"],
                "dotted": r["dotted_version"], "plain": r["plain_version"],
                "date": r["date_version"],
                "hypervisor": bool(r["hypervisor"]),
                "checked_at": r["last_checked_at"],
                "status": r["last_status"]} for r in rows]
    return sort_tracker_versions(entries, _load_equiv_maps(game_id))


def get_best_versions_for_game(game_id: int) -> dict:
    """
    Highest version across all of a game's trackers, per bucket:
        {"dotted", "plain", "date",                 -- values or None
         "dotted_url", "plain_url", "date_url",     -- page each came from
         "dotted_checked_at", ...}                   -- when it was checked
         "dotted_hypervisor", ...}                   -- that page flags HYPERVISOR
    """
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT vt.id, vt.dotted_version, vt.plain_version, vt.date_version,
                   vt.last_checked_at, vt.hypervisor,
                   (vs.base_url || vt.path ||
                    CASE WHEN vt.is_manual = 1 THEN '' ELSE vs.suffix END
                   ) AS source_url
            FROM version_trackers vt
            JOIN version_sites vs ON vs.id = vt.site_id
            WHERE vt.game_id = ?
        """, (game_id,)).fetchall()
        p2d, _ = _load_equiv_maps(game_id, conn)
    out = {}
    for k, hit in _best_of_trackers(rows, p2d).items():
        out[k] = hit[0] if hit else None
        out[f"{k}_url"] = hit[1]["source_url"] if hit else None
        out[f"{k}_checked_at"] = hit[1]["last_checked_at"] if hit else None
        # the page that version came from flags HYPERVISOR
        out[f"{k}_hypervisor"] = bool(hit and hit[1]["hypervisor"])
    return out


def fill_version_equivalents(game_id: int, v: dict) -> dict:
    """Copy of `v` with a missing dotted/plain filled in from a linked pair."""
    if bool(v.get("dotted")) == bool(v.get("plain")):
        return dict(v)
    return _fill(v, _load_equiv_maps(game_id))


def compare_version_dicts(game_id: int, a: dict, b: dict) -> int:
    """1 if `a` is newer than `b`, -1 if older, 0 if equal or not comparable
    (rules above)."""
    maps = _load_equiv_maps(game_id)
    return _compare_filled(_fill(a, maps), _fill(b, maps))


def get_game_update_ids() -> dict:
    """Games with an update available: {"tracker": {ids}, "nas": {ids}}.
      tracker — a version tracker reports something newer than the NAS copy
      nas     — the NAS copy is newer than what's installed
    Same rules as compare_version_dicts(), in bulk (four queries), so it's
    cheap enough for every library refresh. Used by the Updates Available
    filter and the version-update notification."""
    with get_connection() as conn:
        trackers = conn.execute("""
            SELECT t.id, t.game_id, t.dotted_version, t.plain_version, t.date_version,
                   t.last_checked_at, COALESCE(c.blacklisted, 0) AS blacklisted
            FROM version_trackers t JOIN active_games g ON g.id=t.game_id
            LEFT JOIN categories c ON c.folder_name=g.category
            LEFT JOIN rss_matches r ON r.tracker_id=t.id
            WHERE r.dismissed IS NULL OR r.dismissed !=
              (COALESCE(t.dotted_version,'')||'|'||COALESCE(t.plain_version,'')||'|'||COALESCE(t.date_version,''))
        """).fetchall()
        equivs = conn.execute(
            "SELECT game_id, plain_value, dotted_value FROM version_equivalences").fetchall()
        nas_rows = conn.execute(
            "SELECT game_id, current_version_dotted, current_version_plain, "
            "current_version_date FROM metadata").fetchall()
        inst_rows = conn.execute("""
            SELECT i.game_id, i.installed_version_dotted, i.installed_version_plain,
                   i.installed_version_date, g.missing_from_nas, c.blacklisted,
                   COALESCE(c.platform_type, 'pc') AS platform,
                   COALESCE(NULLIF(m.title, ''), g.display_name, g.folder_name) AS title
            FROM installs i JOIN active_games g ON g.id=i.game_id
            LEFT JOIN metadata m ON m.game_id=i.game_id
            LEFT JOIN categories c ON c.folder_name=g.category
        """).fetchall()

    pairs: dict = {}
    for r in equivs:
        pairs.setdefault(r["game_id"], []).append((r["plain_value"], r["dotted_value"]))
    maps = {gid: _equiv_maps(rows) for gid, rows in pairs.items()}
    no_maps = ({}, {})
    by_game: dict = {}
    for r in trackers:
        by_game.setdefault(r["game_id"], []).append(r)
    nas = {r["game_id"]: {"dotted": r["current_version_dotted"],
                          "plain": r["current_version_plain"],
                          "date": r["current_version_date"]} for r in nas_rows}

    # "newer": {game_id: (where, version dict)} — the version the update is
    # TO ("tracker": the trackers' best, "nas": the NAS copy), for the green
    # version strip on Updates Available tiles.
    # Reuse the same comparison and versions for the bell and the grid.
    out = {"tracker": set(), "nas": set(), "newer": {},
           "tracker_alerts": set(), "nas_alerts": []}
    for gid, rows in by_game.items():
        m = maps.get(gid, no_maps)
        best = {k: (hit[0] if hit else None)
                for k, hit in _best_of_trackers(rows, m[0]).items()}
        if _compare_filled(_fill(best, m), _fill(nas.get(gid, {}), m)) > 0:
            out["tracker"].add(gid)
            if not rows[0]["blacklisted"]:
                out["tracker_alerts"].add(gid)
            out["newer"][gid] = ("tracker", best)
    for r in inst_rows:
        inst = {"dotted": r["installed_version_dotted"],
                "plain": r["installed_version_plain"],
                "date": r["installed_version_date"]}
        if not any(inst.values()):
            continue
        m = maps.get(r["game_id"], no_maps)
        if _compare_filled(_fill(nas.get(r["game_id"], {}), m), _fill(inst, m)) > 0:
            out["nas"].add(r["game_id"])
            if not r["blacklisted"] and not r["missing_from_nas"]:
                out["nas_alerts"].append((r["game_id"], r["title"], r["platform"],
                                          nas[r["game_id"]], inst))
            out["newer"].setdefault(r["game_id"], ("nas", nas.get(r["game_id"], {})))
    return out
