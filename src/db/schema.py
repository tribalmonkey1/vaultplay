"""db.schema — split from the former monolithic db.py (code unchanged)."""


import json
import logging
import re
import sqlite3
from pathlib import Path

from emulation import emulators
from emulation import platforms

log = logging.getLogger(__name__)


from db.core import CONFIG_DIR, get_connection, log


def init_db():
    """Create all tables if they don't exist."""
    with get_connection() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS games (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                folder_name     TEXT NOT NULL,   -- unique per (category, folder_name), see idx_games_category_folder
                nas_path        TEXT NOT NULL,
                display_name    TEXT,
                file_type       TEXT,   -- 'rar', '7zip', 'loose', 'installer'
                archive_name    TEXT,   -- primary archive filename if compressed
                size_bytes      INTEGER DEFAULT 0,
                install_tag     TEXT,   -- 'installer' | 'portable' | 'iso'
                install_tag_override INTEGER DEFAULT 0,  -- 1 if user manually set
                first_seen      TEXT DEFAULT (datetime('now')),
                category        TEXT,           -- subfolder name e.g. "PC", "3ds"
                last_scanned    TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS metadata (
                game_id              INTEGER PRIMARY KEY REFERENCES games(id) ON DELETE CASCADE,
                sgdb_id              INTEGER,
                igdb_id              INTEGER,
                steam_app_id         INTEGER,
                title                TEXT,
                description          TEXT,
                developer            TEXT,
                publisher            TEXT,
                ip_holder            TEXT,
                release_date         TEXT,
                genres               TEXT,
                cover_url            TEXT,
                hero_url             TEXT,
                logo_url             TEXT,
                screenshots          TEXT,
                protondb_tier        TEXT,
                protondb_reports     INTEGER DEFAULT 0,
                recommended_proton   TEXT,
                protondb_fetched_at  TEXT,
                protondb_internal_id INTEGER,   -- cached hash for reports URL
                protondb_version_counts TEXT,   -- JSON: {"GE-Proton 9.4": 31, ...}
                fetched_at           TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS installs (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                game_id         INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                install_path    TEXT NOT NULL,
                wine_prefix     TEXT,
                install_method  TEXT,   -- 'lutris' or 'steam'
                exe_path        TEXT,   -- path to the game's launch exe
                game_path       TEXT,   -- chosen install path (portables)
                launcher_type   TEXT,   -- 'direct' or 'script'
                desktop_path    TEXT,   -- path to generated .desktop file
                script_path     TEXT,   -- path to generated launch script
                launch_cmd      TEXT,   -- full shell command to launch the game
                launch_cwd      TEXT,   -- working directory for launch_cmd
                launch_icon     TEXT,   -- path to best available icon PNG
                installed_at    TEXT DEFAULT (datetime('now')),
                UNIQUE(game_id)
            );

            CREATE TABLE IF NOT EXISTS settings (
                key             TEXT PRIMARY KEY,
                value           TEXT
            );

            CREATE TABLE IF NOT EXISTS art_cache (
                url             TEXT PRIMARY KEY,
                local_path      TEXT NOT NULL,
                cached_at       TEXT DEFAULT (datetime('now'))
            );

            -- Only media in an automatic catalog record may enter the NAS cache.
            CREATE TABLE IF NOT EXISTS shared_media (
                game_id INTEGER NOT NULL REFERENCES metadata(game_id) ON DELETE CASCADE,
                digest TEXT NOT NULL,
                PRIMARY KEY(game_id, digest)
            );
            CREATE INDEX IF NOT EXISTS shared_media_lookup ON shared_media(digest);
            CREATE TABLE IF NOT EXISTS shared_record_state (
                game_id INTEGER PRIMARY KEY REFERENCES metadata(game_id) ON DELETE CASCADE,
                fingerprint TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS shared_field_state (
                game_id INTEGER PRIMARY KEY REFERENCES metadata(game_id) ON DELETE CASCADE,
                record_key TEXT NOT NULL,
                hashes TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS shared_payloads (
                game_id INTEGER PRIMARY KEY REFERENCES metadata(game_id) ON DELETE CASCADE,
                record_key TEXT NOT NULL,
                description INTEGER NOT NULL,
                screenshots INTEGER NOT NULL,
                media_gallery INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS categories (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                folder_name     TEXT NOT NULL UNIQUE,  -- e.g. "PC", "3ds"
                display_name    TEXT NOT NULL,          -- user-editable label
                blacklisted     INTEGER DEFAULT 0,      -- 1 = skip scan + hide
                sort_order      INTEGER DEFAULT 0,
                platform_type   TEXT NOT NULL DEFAULT 'pc'  -- see platforms.py
            );

            CREATE TABLE IF NOT EXISTS compatibility_samples (
                game_id INTEGER PRIMARY KEY REFERENCES metadata(game_id) ON DELETE CASCADE,
                steam_app_id INTEGER NOT NULL,
                fetched_at TEXT NOT NULL,
                reports TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS compatibility_tests (
                id INTEGER PRIMARY KEY,
                game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                result TEXT NOT NULL,
                runner TEXT NOT NULL,
                hardware TEXT NOT NULL,
                options TEXT NOT NULL,
                notes TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS compatibility_tests_game ON compatibility_tests(game_id);

            CREATE TABLE IF NOT EXISTS game_state (
                game_id             INTEGER PRIMARY KEY REFERENCES games(id) ON DELETE CASCADE,
                is_favorite         INTEGER NOT NULL DEFAULT 0,   -- 1 = favorited
                is_hidden           INTEGER NOT NULL DEFAULT 0,   -- 1 = hidden from library
                completion_status   TEXT    NOT NULL DEFAULT 'unplayed',
                    -- 'unplayed' | 'in_progress' | 'completed' | 'abandoned'
                playtime_minutes    INTEGER NOT NULL DEFAULT 0,   -- total tracked playtime
                last_played         TEXT,                         -- ISO datetime or NULL
                sort_name           TEXT,                         -- user override for sort; NULL = use title
                -- Save Backup feature: canonical backup path and the
                -- in-Wine-prefix path it's symlinked from. Both NULL until
                -- Flow 1 (first play after install) successfully links a save.
                save_path           TEXT,
                save_source_path    TEXT,
                default_save_profile TEXT, -- stable profile ID, NULL asks when multiple exist
                -- Launch Options feature: JSON blob of overrides-from-default
                -- only. NULL = no overrides, use static defaults. See
                -- launch_options.py and the _migrate_db() comment above.
                launch_options       TEXT,
                -- Per-Game Notes feature: plain freetext, unlimited length.
                -- NULL = no notes. See get_notes()/set_notes() below.
                notes                TEXT
            );

            CREATE TABLE IF NOT EXISTS game_save_extras (
                game_id        INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                source_path    TEXT NOT NULL,
                canonical_path TEXT NOT NULL,
                PRIMARY KEY (game_id, source_path)
            );

            -- ── Version tracking ──────────────────────────────────────────────────────
            -- version_sites: one row per tracked source site (label, URL template).
            -- Normalized so editing a base_url fixes every game's constructed URL at once.
            CREATE TABLE IF NOT EXISTS version_sites (
                id                   INTEGER PRIMARY KEY AUTOINCREMENT,
                label                TEXT NOT NULL,
                base_url             TEXT NOT NULL,
                suffix               TEXT DEFAULT '',
                rss_url              TEXT NOT NULL DEFAULT '',
                auto_track_new_games INTEGER DEFAULT 0,  -- 1 = formula site, applied to all new games
                created_at           TEXT DEFAULT (datetime('now'))
            );

            -- Per-URL daily request budget shared by all sites and workers.
            CREATE TABLE IF NOT EXISTS version_rss_cache (
                url TEXT PRIMARY KEY,
                attempted_at INTEGER NOT NULL,
                last_success_at INTEGER,
                updated_at INTEGER,
                pending_library INTEGER NOT NULL DEFAULT 0,
                entries TEXT
            );

            -- Library and wishlist workers can run independently. Neither
            -- should advance the other one's last successfully checked feed.
            CREATE TABLE IF NOT EXISTS version_rss_windows (
                site_id  INTEGER NOT NULL REFERENCES version_sites(id) ON DELETE CASCADE,
                scope    TEXT NOT NULL,
                item_ids TEXT NOT NULL,
                PRIMARY KEY (site_id, scope)
            );

            -- version_trackers: one row per (game, site) pair.
            -- Stored version values are the page's reading at the last successful check.
            -- Source URL is never stored; always computed as base_url + path + suffix.
            CREATE TABLE IF NOT EXISTS version_trackers (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                game_id         INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                site_id         INTEGER NOT NULL REFERENCES version_sites(id) ON DELETE CASCADE,
                path            TEXT NOT NULL DEFAULT '',
                is_manual       INTEGER DEFAULT 0,  -- 1 = complete path (pasted or RSS); never
                                                     -- append the site's formula suffix
                last_checked_at TEXT,
                last_status     TEXT,       -- 'ok' | 'no_match' | 'error'
                last_error      TEXT,
                dotted_version  TEXT,       -- dotted version at the last successful check
                plain_version   TEXT,       -- build / update number at the last successful check
                date_version    TEXT,       -- date-based version at the last successful check
                created_at      TEXT DEFAULT (datetime('now')),
                UNIQUE(game_id, site_id)
            );

            -- Pending searches. A confirmed miss can be monitored via the site's RSS feed.
            CREATE TABLE IF NOT EXISTS version_autotrack_log (
                game_id           INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                site_id           INTEGER NOT NULL REFERENCES version_sites(id) ON DELETE CASCADE,
                last_attempted_at TEXT,
                last_result       TEXT,     -- 'no_match' | 'error'
                PRIMARY KEY (game_id, site_id)
            );

            -- version_equivalences: inert scaffolding for future current_version feature.
            -- Records that a specific plain build number is the same actual build as a
            -- specific dotted version — manual, per-game, case-by-case. Not used yet.
            CREATE TABLE IF NOT EXISTS version_equivalences (
                game_id      INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                plain_value  TEXT NOT NULL,
                dotted_value TEXT NOT NULL,
                created_at   TEXT DEFAULT (datetime('now')),
                PRIMARY KEY (game_id, plain_value)
            );

            -- game_addons: updates, installable DLC, bonus content, and crackfixes
            -- found alongside a game's base archive — either as subfolders or as
            -- loose sibling archives at the same level as the base archive.
            -- One row per detected addon file/folder. addon_type determines how
            -- it's handled: 'update' and 'installable_dlc' go through the normal
            -- install pipeline (base -> updates -> installable_dlc -> crackfix);
            -- 'crackfix' always applies, no version gating; 'bonus' never auto-
            -- installs, it's a manual extract action only.
            -- Version columns: at most ONE of the three is ever populated per row
            -- (dotted/plain/date are different, non-comparable numbering schemes —
            -- see version_check.py's detect_version()).
            CREATE TABLE IF NOT EXISTS game_addons (
                id                       INTEGER PRIMARY KEY AUTOINCREMENT,
                game_id                  INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                addon_type               TEXT NOT NULL,   -- 'update' | 'installable_dlc' | 'bonus' | 'crackfix'
                nas_path                 TEXT NOT NULL,
                archive_name             TEXT,
                file_type                TEXT,
                size_bytes               INTEGER DEFAULT 0,
                detected_version_dotted  TEXT,
                detected_version_plain   TEXT,
                detected_version_date    TEXT,
                installed                INTEGER DEFAULT 0,
                installed_at             TEXT,
                first_seen               TEXT DEFAULT (datetime('now')),
                last_scanned             TEXT DEFAULT (datetime('now')),
                UNIQUE(game_id, nas_path, archive_name)
            );

            -- notifications: bell-icon feed in the library header. game_id is NULL for
            -- system-level notifications (scan_summary and the grouped version_update
            -- row). See add_notification() / upsert_version_update_notification() below
            -- for the dedup rules per type. No _migrate_db() entry needed — CREATE TABLE
            -- IF NOT EXISTS is sufficient since this is a brand-new table.
            CREATE TABLE IF NOT EXISTS notifications (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                game_id     INTEGER REFERENCES games(id) ON DELETE CASCADE,
                type        TEXT NOT NULL,
                title       TEXT NOT NULL,
                message     TEXT NOT NULL,
                is_read     INTEGER NOT NULL DEFAULT 0,
                created_at  TEXT DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS notifications_by_read_time
                ON notifications(is_read, created_at DESC, id DESC);

            -- collections / collection_games: user-created ordered lists of
            -- games (Collections / Playlists feature). ON DELETE CASCADE on
            -- both FKs means removing a game from the library automatically
            -- drops it from every collection, and deleting a collection
            -- drops all of its game associations — neither ever touches the
            -- games table itself.
            CREATE TABLE IF NOT EXISTS collections (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                name                TEXT NOT NULL,
                sort_order          INTEGER DEFAULT 0,
                game_order_locked   INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS smart_collections (
                collection_id INTEGER PRIMARY KEY REFERENCES collections(id) ON DELETE CASCADE,
                rules TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS collection_games (
                collection_id  INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
                game_id        INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                sort_order     INTEGER DEFAULT 0,
                PRIMARY KEY (collection_id, game_id)
            );

            -- tags / game_tags / tag_renames: user-defined + IGDB-auto-imported
            -- tags. Global pool across all games/categories. See Notion →
            -- Features → Fully Planned → Tags for full spec.
            CREATE TABLE IF NOT EXISTS tags (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                name        TEXT NOT NULL UNIQUE,
                suppressed  INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS game_tags (
                game_id  INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                tag_id   INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
                PRIMARY KEY (game_id, tag_id)
            );

            CREATE TABLE IF NOT EXISTS tag_renames (
                original   TEXT NOT NULL UNIQUE,
                canonical  TEXT NOT NULL
            );
        """)
    _migrate_db()
    _rekey_games_per_category()
    with get_connection() as conn:
        conn.executescript("""
            CREATE VIEW IF NOT EXISTS active_games AS SELECT * FROM games WHERE removed_at IS NULL;
            CREATE TABLE IF NOT EXISTS rss_matches (
                tracker_id INTEGER PRIMARY KEY REFERENCES version_trackers(id) ON DELETE CASCADE,
                reason TEXT, title TEXT, checked TEXT, dismissed TEXT);
            CREATE TRIGGER IF NOT EXISTS reset_feed_match AFTER UPDATE OF path ON version_trackers
            WHEN OLD.path IS NOT NEW.path
            BEGIN
                DELETE FROM rss_matches WHERE tracker_id=NEW.id;
            END;
            CREATE TRIGGER IF NOT EXISTS reset_feed_dismissal AFTER UPDATE OF dotted_version,plain_version,date_version ON version_trackers
            WHEN OLD.dotted_version IS NOT NEW.dotted_version OR OLD.plain_version IS NOT NEW.plain_version
              OR OLD.date_version IS NOT NEW.date_version
            BEGIN
                UPDATE rss_matches SET dismissed=NULL WHERE tracker_id=NEW.id;
            END;
            CREATE TABLE IF NOT EXISTS rejected_trailers (
                game_id INTEGER REFERENCES games(id) ON DELETE CASCADE, url TEXT, PRIMARY KEY(game_id,url));
            CREATE TABLE IF NOT EXISTS search_terms (
                game_id INTEGER PRIMARY KEY REFERENCES games(id) ON DELETE CASCADE, terms TEXT);
            CREATE TABLE IF NOT EXISTS scan_facts (
                game_id INTEGER PRIMARY KEY REFERENCES games(id) ON DELETE CASCADE,
                signature TEXT NOT NULL, platform TEXT, facts TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS archive_checks (
                game_id INTEGER PRIMARY KEY REFERENCES games(id) ON DELETE CASCADE,
                signature TEXT NOT NULL, result TEXT NOT NULL, checked_at INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS install_jobs (
                game_id INTEGER PRIMARY KEY REFERENCES games(id) ON DELETE CASCADE,
                pid INTEGER, stage TEXT, destination TEXT, temp TEXT, started TEXT DEFAULT CURRENT_TIMESTAMP);
        """)
        fields = {r[1] for r in conn.execute("PRAGMA table_info(rss_matches)")}
        for name in ("release", "observed", "feed_url"):
            if name not in fields:
                conn.execute(f"ALTER TABLE rss_matches ADD COLUMN {name} TEXT")
    _ensure_lookup_indexes()
    _ensure_version_site_platforms()
    _ensure_equivalence_source()
    _init_default_settings()
    from db.enrich import clear_console_protondb
    n = clear_console_protondb()      # ProtonDB is PC-only (cheap when nothing to do)
    if n:
        import logging
        logging.getLogger(__name__).info("Cleared ProtonDB data from %d console game(s)", n)


def _ensure_equivalence_source():
    """version_equivalences.source: 'steamdb' for pairs read from SteamDB's
    patch feed, NULL for pairs typed by hand or read from a file name — so
    feed pairs can be told apart and removed if ever needed.

    One-time cleanup (setting migr_console_steam_pairs_v1): the first SteamDB
    release also looked at console games that have a Steam app ID (metadata
    finds one by name), linking Steam builds to e.g. a Switch copy. Switch
    update numbers are always multiples of 65536, so a Switch pair whose
    number isn't one came from Steam and is removed."""
    with get_connection() as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(version_equivalences)")}
        if "source" not in cols:
            conn.execute("ALTER TABLE version_equivalences ADD COLUMN source TEXT")
        done = conn.execute(
            "SELECT 1 FROM settings WHERE key='migr_console_steam_pairs_v1'").fetchone()
        if done:
            return
        cur = conn.execute("""
            DELETE FROM version_equivalences
            WHERE game_id IN (
                    SELECT g.id FROM games g
                    JOIN categories c ON c.folder_name = g.category
                    WHERE c.platform_type IN ('switch', 'switch2'))
              AND (plain_value GLOB '*[^0-9]*' OR CAST(plain_value AS INTEGER) % 65536 <> 0)
        """)
        if cur.rowcount:
            import logging
            logging.getLogger(__name__).info(
                "Removed %d Steam build pairs from Switch games", cur.rowcount)
        conn.execute("INSERT OR REPLACE INTO settings (key, value) "
                     "VALUES ('migr_console_steam_pairs_v1', '1')")


def _ensure_version_site_platforms():
    """Which platform each tracker site is for. A link table (not a column)
    so a site can later cover several platforms without a data migration —
    the UI currently offers one platform per site. Sites that predate this
    are PC sites."""
    with get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS version_site_platforms (
                site_id  INTEGER NOT NULL REFERENCES version_sites(id) ON DELETE CASCADE,
                platform TEXT NOT NULL,
                PRIMARY KEY (site_id, platform)
            )""")
        conn.execute("""
            INSERT OR IGNORE INTO version_site_platforms (site_id, platform)
            SELECT id, 'pc' FROM version_sites
            WHERE id NOT IN (SELECT site_id FROM version_site_platforms)""")


def _ensure_lookup_indexes():
    """Indexes for lookups by a column that isn't the first in its table's
    key (collections of a game, games with a tag, trackers/notifications of a
    game). They also make ON DELETE CASCADE cleanup of a game cheap. Safe to
    run every start: IF NOT EXISTS."""
    with get_connection() as conn:
        for name, table, col in (
                ("idx_collection_games_game", "collection_games", "game_id"),
                ("idx_game_tags_tag", "game_tags", "tag_id"),
                ("idx_version_trackers_game", "version_trackers", "game_id"),
                ("idx_version_trackers_site", "version_trackers", "site_id"),
                ("idx_autotrack_site_result", "version_autotrack_log", "site_id, last_result"),
                ("idx_notifications_game", "notifications", "game_id")):
            try:
                conn.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table}({col})")
            except Exception:
                log.warning("could not create index %s", name, exc_info=True)


def _rekey_games_per_category():
    """Make a game's identity (category, folder_name) instead of folder_name.

    games.folder_name used to be UNIQUE on its own, so the same title in two
    platform folders (e.g. PC/Final Fantasy IX and PS1/Final Fantasy IX) was
    ONE row: scanning the second silently overwrote the first. SQLite can't
    drop a column constraint in place, so for an old database the games table
    is rebuilt (ids, and therefore every child row, are preserved) and a
    UNIQUE index on (category, folder_name) is added. Safe to run repeatedly.
    """
    conn = get_connection()
    try:
        conn.isolation_level = None          # manual transaction control
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='games'"
        ).fetchone()
        if not row or not row["sql"]:
            return
        pat = re.compile(r"(folder_name\s+TEXT\s+NOT\s+NULL)\s+UNIQUE", re.I)
        if pat.search(row["sql"]):
            try:
                from storage import dbsafety
                dbsafety.backup_now("before_games_rekey")
            except Exception:
                log.warning("pre-migration backup (before_games_rekey) FAILED; continuing without it", exc_info=True)
            new_sql = pat.sub(r"\1", row["sql"], count=1)
            new_sql = re.sub(
                r"^\s*CREATE\s+TABLE\s+(IF\s+NOT\s+EXISTS\s+)?[\"`\[]?games[\"`\]]?",
                "CREATE TABLE games_new", new_sql, count=1, flags=re.I)
            extra = [r["sql"] for r in conn.execute(
                "SELECT sql FROM sqlite_master WHERE tbl_name='games' "
                "AND type IN ('index','trigger') AND sql IS NOT NULL")]
            # foreign_keys must be OFF while the parent table is dropped,
            # or ON DELETE CASCADE would wipe every child row.
            conn.execute("PRAGMA foreign_keys=OFF")
            try:
                conn.execute("BEGIN")
                conn.execute("DROP TABLE IF EXISTS games_new")
                conn.execute(new_sql)
                conn.execute("INSERT INTO games_new SELECT * FROM games")
                conn.execute("DROP TABLE games")
                conn.execute("ALTER TABLE games_new RENAME TO games")
                for stmt in extra:
                    conn.execute(stmt)
                bad = conn.execute("PRAGMA foreign_key_check").fetchall()
                if bad:
                    raise sqlite3.IntegrityError(
                        f"foreign_key_check failed after games rebuild: {len(bad)} rows")
                conn.execute("COMMIT")
                log.info("games table rebuilt: identity is now (category, folder_name)")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN")
        conn.execute("UPDATE games SET category='' WHERE category IS NULL")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_games_category_folder "
                     "ON games(category, folder_name)")
        conn.execute("COMMIT")
    finally:
        conn.close()


def _init_default_settings():
    from db.settings import SEARCH_FIELDS
    defaults = {
        "nas_path":              "",
        "scan_on_launch":        "true",
        "scan_interval_minutes": "30",
        "install_path":          str(Path.home() / "Games"),
        "tmp_path":              str(Path.home() / "Games" / ".tmp"),
        "wine_prefix_root":      str(Path.home() / ".local" / "share" / "wineprefixes"),
        "auto_cleanup_tmp":      "true",
        "default_install_method":"lutris",
        "wine_version":          "wine-ge",
        "auto_detect_redists":   "true",
        "always_common_bundle":  "false",
        "sgdb_api_key":          "",
        "igdb_client_id":        "",
        "igdb_client_secret":    "",
        "sgdb_art_style":        "alternate",
        "tile_size":             "160",     # px (old values small/medium/large still read)
        # Green tracker-version strip on tiles (Settings → Appearance)
        "tile_version_wishlist": "true",
        "tile_version_updates":  "true",
        # Interface Scale (ui/scaling.py) — whole percentages, per PC
        "ui_scale":                 "100",
        "scale_sidebar_width":      "100",
        "scale_sidebar_text":       "100",
        "scale_header":             "100",
        "scale_settings_text":      "100",
        "scale_notifications_text": "100",
        "scale_tile_title":         "100",
        "scale_tile_badge":         "100",
        "scale_tile_version":       "100",
        "scale_tile_footer":        "100",
        "scale_detail_header":      "100",
        "scale_detail_tags":        "100",
        "scale_detail_media":       "100",
        "scale_detail_about":       "100",
        "scale_detail_panel_width": "100",
        "scale_detail_info":        "100",
        "scale_detail_library":     "100",
        "scale_detail_notes":       "100",
        # "Looks like X from your wishlist" — how a NAS match is announced
        # (any combination). See wishlist_matches.py.
        "wishlist_match_popup":     "true",
        "wishlist_match_banner":    "true",
        "wishlist_match_bell":      "true",
        **{"search_scope_" + field: default for field, default in SEARCH_FIELDS.items()},
        "install_paths":          "[\"~/Games\"]",  # JSON list of paths
        "cache_path":            str(CONFIG_DIR / "cache"),
        "default_proton_version":  "proton-experimental",
        "protondb_auto_fetch":     "true",
        "first_run_complete":      "false",
        "wine_drive_mapping":      "auto",   # 'auto' | 'winetricks_default'
        "wine_scan_run_media":     "true",   # scan /run/media/<user>/ for drive mapping
        "wine_scan_mnt":           "false",  # scan /mnt/ for drive mapping
        "recently_added_days":     "14",     # window for "Recently Added" filter
        "version_check_auto":           "true",  # run recurring version check
        "version_check_interval_hours": "24",    # how often to recheck
        "version_check_last_run_at":    "",      # ISO datetime of last full recheck run
        "save_backup_enabled":          "false", # opt-in — off by default
        "save_backup_root":             str(Path.home() / "Documents" / "Game Saves"),
        # Wishlist — shared NAS folder path. Stored here purely as a config
        # value; the wishlist data itself lives in a JSON file at this path
        # (see wishlist_store.py), never in this SQLite DB, since SQLite
        # over SMB/NFS isn't safe for two machines to share.
        "wishlist_path":                "",
        # AppImage Self-Update Check — see update_check.py
        "skipped_app_version":          "",  # version the user dismissed the launch notification for
        "update_check_last_at":         "",  # ISO datetime of the last successful check (auto or manual)
        "update_available_tag":         "",  # raw GitHub tag of the latest known newer release, e.g. "v0.4.0"
        "update_available_date":        "",  # that release's human-formatted date, e.g. "July 17, 2026"
        "update_available_url":         "",  # direct .AppImage asset download URL for that release
        # Collections / Playlists — Lock A (sidebar collection order).
        # Lock B (per-collection game order) lives on the collections row
        # itself (game_order_locked column), not here — see the collections
        # table. Both locks default UNLOCKED per spec.
        "collections_sidebar_locked":   "false",
        # Multi-Select & Bulk Tile Actions — how a tile enters multi-select.
        # 'long_press' | 'modifier' | 'both'. selection_long_press_ms only
        # matters when long_press is in effect; selection_modifier_key only
        # matters when modifier is in effect. See ui/library/library_view.py's
        # LibraryView._selection_settings()-style helpers and
        # ui/settings/settings_view.py's Appearance → Selection section.
        "selection_method":            "both",
        "selection_long_press_ms":     "500",
        "selection_modifier_key":      "ctrl",   # 'ctrl' | 'alt' | 'meta'
        # Collapsible Sidebar Groups — persisted per-group collapse state.
        # All groups start expanded ("false") by default on first launch.
        # Completion Status conflict (flagged 2026-08-03) resolved 2026-08-28
        # as option (b): migrated into the sidebar as a real group, replacing
        # the header dropdown that previously lived in library_view.py.
        "sidebar_library_collapsed":    "false",
        "sidebar_categories_collapsed": "false",
        "sidebar_tags_collapsed":       "false",
        "sidebar_completion_collapsed": "false",
        # Automatic Trailer Detection — see trailers.py. Gates the
        # metadata-pipeline hook only; the Settings backfill action (not
        # yet built) and any future wishlist-side detection pass will read
        # this same setting.
        "trailer_auto_fetch":           "true",
        # In-app trailer playback — see ui/detail/video_player.py. Per PC (this DB),
        # not the shared wishlist. trailer_autoplay_muted only applies while
        # trailer_autoplay is on.
        "trailer_autoplay":             "false",
        "trailer_autoplay_muted":       "true",
        "trailer_hw_decoding":          "false",
        "trailer_volume":               "80",
        "ytdlp_auto_update":            "true",
        # Game page header over the banner (ui/detail/detail_media.py HEADER_DEFAULTS)
        "header_overlay_style":         "fade",
        "header_fade_start":            "15",
        "header_fade_end":              "100",
        "header_fade_from":             "0",
        "header_fade_to":               "100",
        "steam_store_auto_fill":        "true",
        # More metadata sources — see rawg.py / gamematch.py. rawg_api_key is
        # a free key from rawg.io; RAWG only runs when one is set.
        "rawg_api_key":                 "",
        "rawg_auto_fill":               "true",
        "igdb_platform_filter":         "true",
    }
    with get_connection() as conn:
        for key, value in defaults.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                (key, value)
            )


def _migrate_db():
    """Add any missing columns to existing databases (safe to run repeatedly)."""
    with get_connection() as conn:
        # metadata table migrations
        meta_cols = {row[1] for row in conn.execute("PRAGMA table_info(metadata)").fetchall()}
        for col, sql in [
            ("review_steam_id", "ALTER TABLE metadata ADD COLUMN review_steam_id INTEGER"),
            ("revision", "ALTER TABLE metadata ADD COLUMN revision INTEGER NOT NULL DEFAULT 0"),
            ("locked_fields", "ALTER TABLE metadata ADD COLUMN locked_fields TEXT"),
            ("pending_fields", "ALTER TABLE metadata ADD COLUMN pending_fields TEXT"),
            ("store_features", "ALTER TABLE metadata ADD COLUMN store_features TEXT"),
            ("gog_product_id", "ALTER TABLE metadata ADD COLUMN gog_product_id INTEGER"),
            ("proton_change", "ALTER TABLE metadata ADD COLUMN proton_change TEXT"),
            ("protondb_tier",           "ALTER TABLE metadata ADD COLUMN protondb_tier TEXT"),
            ("protondb_reports",        "ALTER TABLE metadata ADD COLUMN protondb_reports INTEGER DEFAULT 0"),
            ("recommended_proton",      "ALTER TABLE metadata ADD COLUMN recommended_proton TEXT"),
            ("protondb_fetched_at",     "ALTER TABLE metadata ADD COLUMN protondb_fetched_at TEXT"),
            ("steam_app_id",            "ALTER TABLE metadata ADD COLUMN steam_app_id INTEGER"),
            ("protondb_internal_id",    "ALTER TABLE metadata ADD COLUMN protondb_internal_id INTEGER"),
            ("protondb_version_counts", "ALTER TABLE metadata ADD COLUMN protondb_version_counts TEXT"),
            # 1 after a save from Edit Metadata — the mismatch finder leaves
            # those unticked; a re-match from the folder name resets it to 0
            ("user_edited",             "ALTER TABLE metadata ADD COLUMN user_edited INTEGER DEFAULT 0"),
            # current_version_* — the base game's own NAS-detected version,
            # refreshed on every scan (not just at install time). Was
            # inert scaffolding until Update & DLC Install Support wired it
            # up via scanner.py's per-scan base-version detection. Three
            # columns, not one, for the same reason game_addons and
            # installs.installed_version_* use three — dotted/plain/date
            # are different, non-comparable numbering schemes, at most one
            # populated per game at a time.
            ("current_version_dotted",  "ALTER TABLE metadata ADD COLUMN current_version_dotted TEXT"),
            ("current_version_plain",   "ALTER TABLE metadata ADD COLUMN current_version_plain TEXT"),
            ("current_version_date",    "ALTER TABLE metadata ADD COLUMN current_version_date TEXT"),
            # Automatic Trailer Detection & Media Gallery (Fully Planned,
            # see trailers.py) — trailer_url/trailer_source mirror the
            # shape wishlist_store.py already shipped 2026-09-13 for
            # wishlist items, so the Game Detail page's trailer-reading
            # code works identically for both. trailer_manual_override
            # plays the same "never let auto-detection silently overwrite
            # an explicit user choice" role games.install_tag_override and
            # version_trackers.is_manual already play elsewhere. media_gallery
            # is the ordered {type,url,thumbnail_url,source,label} list for
            # the planned Steam-style carousel — NULL/empty until that ships.
            ("trailer_url",             "ALTER TABLE metadata ADD COLUMN trailer_url TEXT"),
            ("trailer_source",          "ALTER TABLE metadata ADD COLUMN trailer_source TEXT"),
            ("trailer_manual_override", "ALTER TABLE metadata ADD COLUMN trailer_manual_override INTEGER DEFAULT 0"),
            ("media_gallery",           "ALTER TABLE metadata ADD COLUMN media_gallery TEXT"),
            # NAS version details: nas_version_manual = the user set it by hand
            # (kept until nas_version_source — the file/folder name it was read
            # from — changes); nas_dlc_count from a "(xG+yU+zD)" tag;
            # nas_update_notified = the NAS version last announced as newer
            # than the installed one (so each new version notifies once).
            ("nas_version_manual",      "ALTER TABLE metadata ADD COLUMN nas_version_manual INTEGER DEFAULT 0"),
            ("nas_version_source",      "ALTER TABLE metadata ADD COLUMN nas_version_source TEXT"),
            ("nas_dlc_count",           "ALTER TABLE metadata ADD COLUMN nas_dlc_count INTEGER"),
            ("nas_update_notified",     "ALTER TABLE metadata ADD COLUMN nas_update_notified TEXT"),
        ]:
            if col not in meta_cols:
                conn.execute(sql)
        conn.execute("""
            CREATE TRIGGER IF NOT EXISTS metadata_revision
            AFTER UPDATE OF title,description,developer,publisher,release_date,ip_holder,
                genres,cover_url,hero_url,logo_url,screenshots,steam_app_id,igdb_id,
                sgdb_id,gog_product_id,store_features,user_edited,locked_fields ON metadata
            BEGIN
                UPDATE metadata SET revision=revision+1 WHERE game_id=NEW.game_id;
            END
        """)
        tag_cols = {r[1] for r in conn.execute("PRAGMA table_info(game_tags)")}
        for name, spec in (("personal", "INTEGER NOT NULL DEFAULT 1"),
                           ("sources", "TEXT NOT NULL DEFAULT ''")):
            if name not in tag_cols:
                conn.execute(f"ALTER TABLE game_tags ADD COLUMN {name} {spec}")
        conn.execute("""CREATE TABLE IF NOT EXISTS ignored_tags (
            game_id INTEGER REFERENCES games(id) ON DELETE CASCADE,
            tag_id INTEGER REFERENCES tags(id) ON DELETE CASCADE,
            PRIMARY KEY(game_id,tag_id))""")
        # Recommendations and the reports endpoint belong to the Steam app.
        conn.execute("""
            CREATE TRIGGER IF NOT EXISTS reset_protondb_on_app_change
            AFTER UPDATE OF steam_app_id ON metadata
            WHEN OLD.steam_app_id IS NOT NEW.steam_app_id
            BEGIN
                UPDATE metadata SET protondb_tier=NULL, protondb_reports=0,
                    recommended_proton=NULL, protondb_fetched_at=NULL,
                    protondb_internal_id=NULL, protondb_version_counts=NULL
                WHERE game_id=NEW.game_id;
            END
        """)
        conn.execute("""
            CREATE TRIGGER IF NOT EXISTS clear_compatibility_sample
            AFTER UPDATE OF steam_app_id, protondb_version_counts ON metadata
            WHEN OLD.steam_app_id IS NOT NEW.steam_app_id OR NEW.protondb_version_counts IS NULL
            BEGIN
                DELETE FROM compatibility_samples WHERE game_id=NEW.game_id;
            END
        """)
        # A local edit or rematch supersedes the corresponding shared fields.
        for field in ("description", "screenshots", "media_gallery"):
            conn.execute(f"""
                CREATE TRIGGER IF NOT EXISTS detach_shared_{field}
                AFTER UPDATE OF {field} ON metadata
                BEGIN
                    UPDATE shared_payloads SET {field}=0 WHERE game_id=NEW.game_id;
                END
            """)
        conn.execute("""
            CREATE TRIGGER IF NOT EXISTS detach_shared_match
            AFTER UPDATE OF steam_app_id, sgdb_id, igdb_id ON metadata
            WHEN OLD.steam_app_id IS NOT NEW.steam_app_id OR OLD.sgdb_id IS NOT NEW.sgdb_id
                 OR OLD.igdb_id IS NOT NEW.igdb_id
            BEGIN
                DELETE FROM shared_payloads WHERE game_id=NEW.game_id;
            END
        """)
        # games table migrations
        game_cols = {row[1] for row in conn.execute("PRAGMA table_info(games)").fetchall()}
        for col, sql in [
            ("removed_at", "ALTER TABLE games ADD COLUMN removed_at TEXT"),
            ("proton_excluded", "ALTER TABLE games ADD COLUMN proton_excluded INTEGER DEFAULT 0"),
            ("install_tag",          "ALTER TABLE games ADD COLUMN install_tag TEXT"),
            ("install_tag_override", "ALTER TABLE games ADD COLUMN install_tag_override INTEGER DEFAULT 0"),
            ("category",             "ALTER TABLE games ADD COLUMN category TEXT"),
            # Update & DLC Install Support additions:
            ("update_patch_mode",    "ALTER TABLE games ADD COLUMN update_patch_mode TEXT DEFAULT 'incremental'"),
            ("missing_from_nas",     "ALTER TABLE games ADD COLUMN missing_from_nas INTEGER DEFAULT 0"),
        ]:
            if col not in game_cols:
                conn.execute(sql)
        if not any(r[1] == "games_path" for r in conn.execute("PRAGMA table_info(categories)")):
            conn.execute("ALTER TABLE categories ADD COLUMN games_path TEXT NOT NULL DEFAULT ''")
        # categories.platform — which console (or PC) a category belongs to.
        # Existing rows get a best-effort guess from the folder name ONCE, when
        # the column is first added; anything unrecognized stays 'pc'. After
        # that the value is only ever changed by the user (Settings ->
        # Categories), never by a scan.
        cat_cols = {row[1] for row in conn.execute("PRAGMA table_info(categories)").fetchall()}
        if "platform" in cat_cols and "platform_type" not in cat_cols:
            # Early builds called this column "platform" - keep the values.
            conn.execute("ALTER TABLE categories RENAME COLUMN platform TO platform_type")
        elif "platform_type" not in cat_cols:
            conn.execute("ALTER TABLE categories ADD COLUMN platform_type TEXT NOT NULL DEFAULT 'pc'")
            for row in conn.execute("SELECT folder_name FROM categories").fetchall():
                conn.execute(
                    "UPDATE categories SET platform_type=? WHERE folder_name=?",
                    (platforms.guess_platform(row["folder_name"]), row["folder_name"])
                )
        # emulator_config - one row per NON-PC platform (keyed by platform, not
        # by category: two category folders on the same platform share one
        # config). Seeded with the spec's default ROM extensions and a bare
        # "{rom}" argument template; emulator paths start blank. INSERT OR
        # IGNORE means a user's edits are never overwritten, and a platform
        # added later just gets its row on the next start.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS emulator_config (
                platform_type      TEXT PRIMARY KEY,  -- matches categories.platform_type
                emulator_path      TEXT,              -- path to the emulator binary
                pkg_tool_path      TEXT,              -- PS4 only: ShadPs4Plus PKG Extractor
                args_template      TEXT,              -- e.g. "{rom}" or "-fullscreen {rom}"
                rom_extensions     TEXT,              -- JSON list, e.g. [".nsp", ".xci"]
                save_path_template TEXT,              -- placeholder, unused for now
                save_notes         TEXT               -- placeholder, unused for now
            )
        """)
        # emulator_id - WHICH emulator the user picked for the platform (a
        # catalog id from emulators.CATALOG, 'custom', or '' = not chosen).
        # When the column is first added, existing rows are backfilled ONCE
        # with the spec's default emulator for that platform; after that only
        # the user (Settings -> Emulation) changes it.
        _ec_cols = {row[1] for row in conn.execute("PRAGMA table_info(emulator_config)").fetchall()}
        _ec_new_col = "emulator_id" not in _ec_cols
        if _ec_new_col:
            conn.execute("ALTER TABLE emulator_config ADD COLUMN emulator_id TEXT NOT NULL DEFAULT ''")
        for _pid in emulators.EMULATOR_PLATFORMS:
            conn.execute(
                "INSERT OR IGNORE INTO emulator_config "
                "(platform_type, emulator_path, pkg_tool_path, args_template, "
                " rom_extensions, save_path_template, save_notes, emulator_id) "
                "VALUES (?, '', '', ?, ?, '', '', ?)",
                (_pid, emulators.DEFAULT_ARGS,
                 json.dumps(emulators.default_extensions(_pid)),
                 emulators.default_emulator_id(_pid))
            )
            if _ec_new_col:
                conn.execute(
                    "UPDATE emulator_config SET emulator_id=? "
                    "WHERE platform_type=? AND emulator_id=''",
                    (emulators.default_emulator_id(_pid), _pid)
                )
        # The install-type override is retired: a chosen type must never be
        # permanent, so every rescan re-detects it. Clear any stale flags.
        conn.execute("UPDATE games SET install_tag_override=0 WHERE install_tag_override=1")
        # installs table migrations
        install_cols = {row[1] for row in conn.execute("PRAGMA table_info(installs)").fetchall()}
        for col, sql in [
            ("profile_token", "ALTER TABLE installs ADD COLUMN profile_token TEXT"),
            ("launch_cmd",  "ALTER TABLE installs ADD COLUMN launch_cmd TEXT"),
            ("launch_cwd",  "ALTER TABLE installs ADD COLUMN launch_cwd TEXT"),
            ("launch_icon", "ALTER TABLE installs ADD COLUMN launch_icon TEXT"),
            # Update & DLC Install Support additions — "what version is
            # actually installed right now", distinct from metadata's
            # current_version_* ("best version seen on the NAS"). Seeded
            # from the base archive's own detected version at install time;
            # cleared automatically when the install row is removed.
            ("installed_version_dotted", "ALTER TABLE installs ADD COLUMN installed_version_dotted TEXT"),
            ("installed_version_plain",  "ALTER TABLE installs ADD COLUMN installed_version_plain TEXT"),
            ("installed_version_date",   "ALTER TABLE installs ADD COLUMN installed_version_date TEXT"),
            # Cogwheel Menu additions:
            # proton_version — the version key (e.g. "ge-proton-10.5") last used to
            # launch this game, so "Change Proton Version" has something to show as
            # current and installer.regenerate_launch() knows what to resolve from.
            # Blank for installs made before this existed — falls back to
            # default_proton_version the same way the original install did.
            ("proton_version", "ALTER TABLE installs ADD COLUMN proton_version TEXT DEFAULT ''"),
            # redists — JSON list of winetricks verbs last (re)installed into this
            # prefix, so the Cogwheel's "Edit Redistributables" dialog has something
            # to pre-check instead of starting from steamdb's auto-detect every time.
            ("redists", "ALTER TABLE installs ADD COLUMN redists TEXT DEFAULT '[]'"),
            # redists_failed — JSON list of verbs that were requested but
            # failed to install, so Manage Install can flag them.
            ("redists_failed", "ALTER TABLE installs ADD COLUMN redists_failed TEXT DEFAULT '[]'"),
        ]:
            if col not in install_cols:
                conn.execute(sql)
        # init_db creates missing tables on both new and existing databases.
        # Only older tables need column migrations here.
        gs_cols = {row[1] for row in conn.execute("PRAGMA table_info(game_state)").fetchall()}
        for col, sql in [
            ("save_path",        "ALTER TABLE game_state ADD COLUMN save_path TEXT"),
            ("save_source_path", "ALTER TABLE game_state ADD COLUMN save_source_path TEXT"),
            ("default_save_profile", "ALTER TABLE game_state ADD COLUMN default_save_profile TEXT"),
            # Launch Options feature — JSON blob of ONLY the overrides that
            # differ from launch_options.py's static defaults. NULL means
            # "no overrides, use all static defaults" — never a full-state
            # dump, so a future change to a static default doesn't require
            # rewriting every game's stored row.
            ("launch_options",   "ALTER TABLE game_state ADD COLUMN launch_options TEXT"),
            # Per-Game Notes feature — plain freetext, unlimited length.
            # NULL = no notes (never an empty string — saving an emptied
            # field clears back to NULL, see set_notes()). Survives
            # uninstall like every other game_state column.
            ("notes",            "ALTER TABLE game_state ADD COLUMN notes TEXT"),
        ]:
            if col not in gs_cols:
                conn.execute(sql)
        site_cols = {row[1] for row in conn.execute("PRAGMA table_info(version_sites)")}
        if "rss_url" not in site_cols:
            conn.execute("ALTER TABLE version_sites ADD COLUMN rss_url TEXT NOT NULL DEFAULT ''")
        rss_cols = {r[1] for r in conn.execute("PRAGMA table_info(version_rss_cache)")}
        if "pending_library" not in rss_cols:
            conn.execute("ALTER TABLE version_rss_cache ADD COLUMN pending_library INTEGER NOT NULL DEFAULT 0")
        for column in ("last_success_at", "updated_at"):
            if column not in rss_cols:
                conn.execute(f"ALTER TABLE version_rss_cache ADD COLUMN {column} INTEGER")
                conn.execute(f"UPDATE version_rss_cache SET {column}=attempted_at WHERE entries IS NOT NULL")
        conn.execute("""
            CREATE TRIGGER IF NOT EXISTS reset_version_rss
            AFTER UPDATE OF rss_url, base_url ON version_sites
            WHEN NEW.rss_url != OLD.rss_url OR NEW.base_url != OLD.base_url
            BEGIN
                DELETE FROM version_rss_windows WHERE site_id = NEW.id;
            END
        """)
        vt_cols = {row[1] for row in conn.execute("PRAGMA table_info(version_trackers)").fetchall()}
        if "date_version" not in vt_cols:
            conn.execute("ALTER TABLE version_trackers ADD COLUMN date_version TEXT")
        if "is_manual" not in vt_cols:
            conn.execute("ALTER TABLE version_trackers ADD COLUMN is_manual INTEGER DEFAULT 0")
        # the tracker page flags the release as needing HYPERVISOR privileges
        if "hypervisor" not in vt_cols:
            conn.execute("ALTER TABLE version_trackers ADD COLUMN hypervisor INTEGER DEFAULT 0")
        # version_autotrack_log.tried_key — which names a "not on this site"
        # was based on (version_check.tracking_key); a changed key, or 30 days
        # passing, makes the game worth asking about again.
        al_cols = {row[1] for row in conn.execute("PRAGMA table_info(version_autotrack_log)").fetchall()}
        if al_cols and "tried_key" not in al_cols:
            conn.execute("ALTER TABLE version_autotrack_log ADD COLUMN tried_key TEXT")
