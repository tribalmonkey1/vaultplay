"""db.versions — split from the former monolithic db.py (code unchanged)."""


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
    return url.lower().lstrip("www.").rstrip("/")


def get_version_sites() -> list:
    """Return all version_sites rows ordered by label."""
    with get_connection() as conn:
        return conn.execute(
            "SELECT * FROM version_sites ORDER BY label COLLATE NOCASE"
        ).fetchall()


def get_or_create_version_site_by_base_url(base_url: str, label: str = "",
                                            suffix: str = "",
                                            auto_track: bool = False) -> sqlite3.Row:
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
            INSERT INTO version_sites (label, base_url, suffix, auto_track_new_games)
            VALUES (?, ?, ?, ?)
        """, (display_label, base_url.rstrip("/"), suffix,
              1 if auto_track else 0))
        return conn.execute(
            "SELECT * FROM version_sites WHERE id=last_insert_rowid()"
        ).fetchone()


def _base_url_to_label(base_url: str) -> str:
    """Derive a human-readable label from a base_url (e.g. 'https://example.com' → 'example.com')."""
    import re as _re
    m = _re.match(r'^https?://(?:www\.)?([^/]+)', base_url, _re.IGNORECASE)
    return m.group(1) if m else base_url


def update_version_site(site_id: int, label: str = None, base_url: str = None,
                        suffix: str = None, auto_track_new_games: bool = None):
    """Update one or more fields of a version_sites row. None = leave unchanged."""
    updates = []
    params  = []
    if label is not None:
        updates.append("label=?"); params.append(label)
    if base_url is not None:
        updates.append("base_url=?"); params.append(base_url.rstrip("/"))
    if suffix is not None:
        updates.append("suffix=?"); params.append(suffix)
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

    is_manual: True when the caller is a human directly pasting/editing a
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
                                   error_msg:      Optional[str] = None):
    """
    Record the result of a version check.

    Rules:
    - last_status, last_error, last_checked_at always update.
    - dotted_version / plain_version / date_version update ONLY when
      status == 'ok' AND the new value is strictly higher than what's
      stored (monotonic — never regress).
    - On 'error' or 'no_match', stored version values are left as-is.
    - If tracker_id no longer exists (deleted while check was running), no-op.

    version_check.py's sort_key() is used for dotted/plain comparisons.
    date_version uses date_sort_key() instead — dates are chronological,
    NOT comparable via the same numeric-tuple logic as dotted versions
    (e.g. "14.08.2023" must not be read as major.minor.patch = 14.8.2023).
    """
    try:
        import version_check as _vc
        has_vc = True
    except ImportError:
        has_vc = False

    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM version_trackers WHERE id=?", (tracker_id,)
        ).fetchone()
        if not row:
            return  # deleted mid-check — no-op

        new_dotted = row["dotted_version"]
        new_plain  = row["plain_version"]
        try:
            new_date = row["date_version"]
        except (IndexError, KeyError):
            new_date = None  # older DB row from before this column existed

        if status == "ok" and has_vc:
            if dotted_version and (
                not new_dotted
                or _vc.sort_key(dotted_version) > _vc.sort_key(new_dotted)
            ):
                new_dotted = dotted_version
            if plain_version and (
                not new_plain
                or _vc.sort_key(plain_version) > _vc.sort_key(new_plain)
            ):
                new_plain = plain_version
            if date_version and (
                not new_date
                or _vc.date_sort_key(date_version) > _vc.date_sort_key(new_date)
            ):
                new_date = date_version
        elif status == "ok":
            # version_check not available — accept values as-is
            new_dotted = dotted_version or new_dotted
            new_plain  = plain_version  or new_plain
            new_date   = date_version   or new_date

        conn.execute("""
            UPDATE version_trackers
            SET last_status     = ?,
                last_error      = ?,
                last_checked_at = datetime('now'),
                dotted_version  = ?,
                plain_version   = ?,
                date_version    = ?
            WHERE id = ?
        """, (status, error_msg, new_dotted, new_plain, new_date, tracker_id))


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
            JOIN games g          ON g.id   = vt.game_id
            LEFT JOIN metadata m  ON m.game_id = g.id
            LEFT JOIN categories c ON c.folder_name = g.category
            WHERE 1=1 {blacklist_clause}
            ORDER BY title COLLATE NOCASE
        """).fetchall()


def get_best_versions_for_game(game_id: int) -> dict:
    """
    Compute the highest version seen across ALL trackers for a game,
    per format bucket.

    Returns:
        {
          "dotted": str | None,   -- highest dotted version found
          "plain":  str | None,   -- highest plain/build-number version found
          "date":   str | None,   -- highest date-based version found (chronological)
          "dotted_url":  str | None,  -- source URL for the dotted winner
          "plain_url":   str | None,  -- source URL for the plain winner
          "date_url":    str | None,  -- source URL for the date winner
          "dotted_checked_at": str | None,
          "plain_checked_at":  str | None,
          "date_checked_at":   str | None,
        }

    Tie-breaking (multiple trackers with identical highest value):
      prefer most recently checked (last_checked_at DESC), then lowest id.

    Also folds in version_equivalences: for each distinct plain value any
    tracker has reported, checks for a dotted equivalent and includes it
    as a candidate in the dotted comparison.
    """
    try:
        import version_check as _vc
        sort_key = _vc.sort_key
        date_sort_key = _vc.date_sort_key
    except ImportError:
        sort_key = lambda v: v  # fallback: lexicographic
        date_sort_key = lambda v: v

    with get_connection() as conn:
        rows = conn.execute("""
            SELECT vt.id, vt.dotted_version, vt.plain_version, vt.date_version,
                   vt.last_checked_at,
                   (vs.base_url || vt.path ||
                    CASE WHEN vt.is_manual = 1 THEN '' ELSE vs.suffix END
                   ) AS source_url
            FROM version_trackers vt
            JOIN version_sites vs ON vs.id = vt.site_id
            WHERE vt.game_id = ?
        """, (game_id,)).fetchall()

    best_dotted = best_plain = best_date = None
    best_dotted_url = best_plain_url = best_date_url = None
    best_dotted_checked = best_plain_checked = best_date_checked = None

    # Candidates: (value, url, checked_at, tracker_id)
    dotted_candidates: list[tuple] = []
    plain_candidates:  list[tuple] = []
    date_candidates:   list[tuple] = []

    for row in rows:
        if row["dotted_version"]:
            dotted_candidates.append((
                row["dotted_version"], row["source_url"],
                row["last_checked_at"], row["id"]
            ))
        if row["plain_version"]:
            plain_candidates.append((
                row["plain_version"], row["source_url"],
                row["last_checked_at"], row["id"]
            ))
        try:
            row_date = row["date_version"]
        except (IndexError, KeyError):
            row_date = None
        if row_date:
            date_candidates.append((
                row_date, row["source_url"],
                row["last_checked_at"], row["id"]
            ))

    # Fold in dotted equivalents for every plain value seen
    with get_connection() as conn:
        equiv_rows = conn.execute("""
            SELECT ve.plain_value, ve.dotted_value,
                   vt.last_checked_at,
                   (vs.base_url || vt.path || vs.suffix) AS source_url,
                   vt.id
            FROM version_equivalences ve
            JOIN version_trackers vt ON vt.game_id = ve.game_id
            JOIN version_sites vs    ON vs.id = vt.site_id
            WHERE ve.game_id = ?
              AND vt.plain_version = ve.plain_value
        """, (game_id,)).fetchall()
    for eq in equiv_rows:
        dotted_candidates.append((
            eq["dotted_value"], eq["source_url"],
            eq["last_checked_at"], eq["id"]
        ))

    # Pick best dotted: highest sort_key, tie-break by most recent checked then lowest id
    if dotted_candidates:
        best = max(
            dotted_candidates,
            key=lambda c: (sort_key(c[0]), c[2] or "", -c[3])
        )
        best_dotted, best_dotted_url, best_dotted_checked, _ = best

    # Pick best plain
    if plain_candidates:
        best = max(
            plain_candidates,
            key=lambda c: (sort_key(c[0]), c[2] or "", -c[3])
        )
        best_plain, best_plain_url, best_plain_checked, _ = best

    # Pick best date — chronological comparison, NOT the dotted sort_key
    if date_candidates:
        best = max(
            date_candidates,
            key=lambda c: (date_sort_key(c[0]), c[2] or "", -c[3])
        )
        best_date, best_date_url, best_date_checked, _ = best

    return {
        "dotted":            best_dotted,
        "plain":             best_plain,
        "date":              best_date,
        "dotted_url":        best_dotted_url,
        "plain_url":         best_plain_url,
        "date_url":          best_date_url,
        "dotted_checked_at": best_dotted_checked,
        "plain_checked_at":  best_plain_checked,
        "date_checked_at":   best_date_checked,
    }


def log_autotrack_attempt(game_id: int, site_id: int, result: str):
    """
    Record a 'no_match' or 'error' result from the auto-track pass.
    'no_match' entries suppress future auto-track attempts for this pair.
    'error' entries allow retry on the next scan.
    """
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO version_autotrack_log
                (game_id, site_id, last_attempted_at, last_result)
            VALUES (?, ?, datetime('now'), ?)
            ON CONFLICT(game_id, site_id) DO UPDATE SET
                last_attempted_at = datetime('now'),
                last_result       = excluded.last_result
        """, (game_id, site_id, result))


def get_unattempted_new_games_for_site(site_id: int,
                                        new_game_ids: list) -> list:
    """
    Filter a list of new game IDs to those that should be auto-tracked
    for this site: not already in version_trackers for this site, and
    not logged as 'no_match' in version_autotrack_log for this site.
    'error' entries ARE retried (not excluded here).
    Excludes games in blacklisted categories.
    """
    if not new_game_ids:
        return []
    placeholders = ",".join("?" * len(new_game_ids))
    with get_connection() as conn:
        rows = conn.execute(f"""
            SELECT g.id, g.folder_name, g.display_name, g.category,
                   COALESCE(m.title, g.display_name, g.folder_name) AS title
            FROM games g
            LEFT JOIN metadata m   ON m.game_id = g.id
            LEFT JOIN categories c ON c.folder_name = g.category
            WHERE g.id IN ({placeholders})
              AND (c.blacklisted IS NULL OR c.blacklisted = 0)
              AND g.id NOT IN (
                  SELECT game_id FROM version_trackers
                  WHERE site_id = ?
              )
              AND g.id NOT IN (
                  SELECT game_id FROM version_autotrack_log
                  WHERE site_id = ?
                    AND last_result = 'no_match'
              )
        """, (*new_game_ids, site_id, site_id)).fetchall()
    return list(rows)


def get_backfill_candidates_for_site(site_id: int) -> list:
    """
    Return all games that should be considered for backfill for this site:
    - Not already in version_trackers for this site
    - Not logged as 'no_match' in version_autotrack_log for this site
      ('error' entries ARE retried)
    - Not in a blacklisted category
    """
    with get_connection() as conn:
        return conn.execute("""
            SELECT g.id, g.folder_name, g.display_name, g.category,
                   COALESCE(m.title, g.display_name, g.folder_name) AS title
            FROM games g
            LEFT JOIN metadata m   ON m.game_id = g.id
            LEFT JOIN categories c ON c.folder_name = g.category
            WHERE (c.blacklisted IS NULL OR c.blacklisted = 0)
              AND g.id NOT IN (
                  SELECT game_id FROM version_trackers
                  WHERE site_id = ?
              )
              AND g.id NOT IN (
                  SELECT game_id FROM version_autotrack_log
                  WHERE site_id = ?
                    AND last_result = 'no_match'
              )
            ORDER BY COALESCE(m.title, g.display_name, g.folder_name) COLLATE NOCASE
        """, (site_id, site_id)).fetchall()


# ── version_equivalences helpers (inert scaffolding for future current_version) ──

def set_version_equivalence(game_id: int, plain_value: str, dotted_value: str):
    """
    Record that a specific plain build number corresponds to a specific
    dotted version for this game. Upserts in place if the plain_value
    already has a mapping (re-associating with a different dotted value).
    Not used until the current_version feature is built.
    """
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO version_equivalences (game_id, plain_value, dotted_value)
            VALUES (?, ?, ?)
            ON CONFLICT(game_id, plain_value) DO UPDATE SET
                dotted_value = excluded.dotted_value
        """, (game_id, plain_value, dotted_value))


def get_dotted_equivalent_for_plain(game_id: int,
                                     plain_value: str) -> Optional[str]:
    """
    Look up the confirmed dotted equivalent for a plain build number.
    Returns the dotted_value string if found, or None.
    Not used until the current_version feature is built.
    """
    with get_connection() as conn:
        row = conn.execute("""
            SELECT dotted_value FROM version_equivalences
            WHERE game_id=? AND plain_value=?
        """, (game_id, plain_value)).fetchone()
        return row["dotted_value"] if row else None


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
