"""
db.py — SQLite database layer for VaultPlay
All persistent state: games, metadata, settings, install records
"""


# ── AppImage path fix ─────────────────────────────────────────────────────────
import sys as _sys, os as _os
_appdir = _os.environ.get("APPDIR", "")
if _appdir:
    _bin = _os.path.join(_appdir, "usr", "bin")
    if _bin not in _sys.path:
        _sys.path.insert(0, _bin)
_here = _os.path.dirname(_os.path.abspath(__file__))
if _here not in _sys.path:
    _sys.path.insert(0, _here)
# Also add parent (for ui/ subpackage files to find top-level modules)
_parent = _os.path.dirname(_here)
if _parent not in _sys.path:
    _sys.path.insert(0, _parent)
# ─────────────────────────────────────────────────────────────────────────────

import logging
import re
import sqlite3
import json
import os
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

import platforms
import emulators

# Use environment variables set by main.py at startup.
# This guarantees the same absolute path in every thread and every module,
# regardless of cwd, AppImage mount, or Python's idea of home directory.
def _resolve_config_dir() -> Path:
    env = os.environ.get("VAULTPLAY_CONFIG_DIR")
    if env:
        return Path(env)
    p = Path.home() / ".config" / "vaultplay"
    p.mkdir(parents=True, exist_ok=True)
    return p

def _resolve_db_path() -> Path:
    env = os.environ.get("VAULTPLAY_DB_PATH")
    if env:
        return Path(env)
    return _resolve_config_dir() / "vaultplay.db"

CONFIG_DIR = _resolve_config_dir()
DB_PATH    = _resolve_db_path()


def get_connection() -> sqlite3.Connection:
    """
    Always open a fresh connection using the env-var path.
    Safe to call from any thread.
    """
    db_path = _resolve_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(db_path),
        timeout=30,
        check_same_thread=False
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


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

            CREATE TABLE IF NOT EXISTS categories (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                folder_name     TEXT NOT NULL UNIQUE,  -- e.g. "PC", "3ds"
                display_name    TEXT NOT NULL,          -- user-editable label
                blacklisted     INTEGER DEFAULT 0,      -- 1 = skip scan + hide
                sort_order      INTEGER DEFAULT 0,
                platform_type   TEXT NOT NULL DEFAULT 'pc'  -- see platforms.py
            );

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
                -- Launch Options feature: JSON blob of overrides-from-default
                -- only. NULL = no overrides, use static defaults. See
                -- launch_options.py and the _migrate_db() comment above.
                launch_options       TEXT,
                -- Per-Game Notes feature: plain freetext, unlimited length.
                -- NULL = no notes. See get_notes()/set_notes() below.
                notes                TEXT
            );

            -- ── Version tracking ──────────────────────────────────────────────────────
            -- version_sites: one row per tracked source site (label, URL template).
            -- Normalized so editing a base_url fixes every game's constructed URL at once.
            CREATE TABLE IF NOT EXISTS version_sites (
                id                   INTEGER PRIMARY KEY AUTOINCREMENT,
                label                TEXT NOT NULL,
                base_url             TEXT NOT NULL,
                suffix               TEXT DEFAULT '',
                auto_track_new_games INTEGER DEFAULT 0,  -- 1 = formula site, applied to all new games
                created_at           TEXT DEFAULT (datetime('now'))
            );

            -- version_trackers: one row per (game, site) pair.
            -- Stored version values are monotonic — never regress to a lower value.
            -- Source URL is never stored; always computed as base_url + path + suffix.
            CREATE TABLE IF NOT EXISTS version_trackers (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                game_id         INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                site_id         INTEGER NOT NULL REFERENCES version_sites(id) ON DELETE CASCADE,
                path            TEXT NOT NULL DEFAULT '',
                is_manual       INTEGER DEFAULT 0,  -- 1 = human-entered URL/edit; never
                                                     -- append the site's formula suffix
                last_checked_at TEXT,
                last_status     TEXT,       -- 'ok' | 'no_match' | 'error'
                last_error      TEXT,
                dotted_version  TEXT,       -- highest dotted version EVER seen (monotonic)
                plain_version   TEXT,       -- highest plain/build-number version EVER seen (monotonic)
                date_version    TEXT,       -- highest date-based version EVER seen (chronologically monotonic)
                created_at      TEXT DEFAULT (datetime('now')),
                UNIQUE(game_id, site_id)
            );

            -- version_autotrack_log: prevents re-querying confirmed-absent (no_match) game/site pairs.
            -- 'error' results ARE retried next scan; 'no_match' results are not.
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
    _init_default_settings()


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
                import dbsafety
                dbsafety.backup_now("before_games_rekey")
            except Exception:
                pass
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
    defaults = {
        "nas_path":              "",
        "nas_connection_type":   "smb",
        "nas_auto_mount":        "false",
        "scan_on_launch":        "true",
        "scan_interval_minutes": "30",
        "install_path":          str(Path.home() / "Games"),
        "tmp_path":              str(Path.home() / "Games" / ".tmp"),
        "wine_prefix_root":      str(Path.home() / ".local" / "share" / "wineprefixes"),
        "auto_cleanup_tmp":      "true",
        "default_install_method":"lutris",
        "default_prefix_mode":   "per_game",
        "wine_version":          "wine-ge",
        "auto_detect_redists":   "true",
        "always_common_bundle":  "false",
        "sgdb_api_key":          "",
        "igdb_client_id":        "",
        "igdb_client_secret":    "",
        "sgdb_art_style":        "alternate",
        "theme":                 "dark",
        "accent_color":          "#e8c76a",
        "tile_size":             "medium",
        "show_filesize_on_tile": "false",
        "search_scope_developer": "true",   # Search Scope Expansion — dev field toggle
        "search_scope_publisher": "true",   # Search Scope Expansion — publisher field toggle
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
        # matters when modifier is in effect. See ui/library_view.py's
        # LibraryView._selection_settings()-style helpers and
        # ui/settings_view.py's Appearance → Selection section.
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
            ("protondb_tier",           "ALTER TABLE metadata ADD COLUMN protondb_tier TEXT"),
            ("protondb_reports",        "ALTER TABLE metadata ADD COLUMN protondb_reports INTEGER DEFAULT 0"),
            ("recommended_proton",      "ALTER TABLE metadata ADD COLUMN recommended_proton TEXT"),
            ("protondb_fetched_at",     "ALTER TABLE metadata ADD COLUMN protondb_fetched_at TEXT"),
            ("steam_app_id",            "ALTER TABLE metadata ADD COLUMN steam_app_id INTEGER"),
            ("protondb_internal_id",    "ALTER TABLE metadata ADD COLUMN protondb_internal_id INTEGER"),
            ("protondb_version_counts", "ALTER TABLE metadata ADD COLUMN protondb_version_counts TEXT"),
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
        ]:
            if col not in meta_cols:
                conn.execute(sql)
        # games table migrations
        game_cols = {row[1] for row in conn.execute("PRAGMA table_info(games)").fetchall()}
        for col, sql in [
            ("install_tag",          "ALTER TABLE games ADD COLUMN install_tag TEXT"),
            ("install_tag_override", "ALTER TABLE games ADD COLUMN install_tag_override INTEGER DEFAULT 0"),
            ("category",             "ALTER TABLE games ADD COLUMN category TEXT"),
            # Update & DLC Install Support additions:
            ("update_patch_mode",    "ALTER TABLE games ADD COLUMN update_patch_mode TEXT DEFAULT 'incremental'"),
            ("missing_from_nas",     "ALTER TABLE games ADD COLUMN missing_from_nas INTEGER DEFAULT 0"),
        ]:
            if col not in game_cols:
                conn.execute(sql)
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
        # game_state table — create if absent (existing DBs won't have it)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS game_state (
                game_id             INTEGER PRIMARY KEY REFERENCES games(id) ON DELETE CASCADE,
                is_favorite         INTEGER NOT NULL DEFAULT 0,
                is_hidden           INTEGER NOT NULL DEFAULT 0,
                completion_status   TEXT    NOT NULL DEFAULT 'unplayed',
                playtime_minutes    INTEGER NOT NULL DEFAULT 0,
                last_played         TEXT,
                sort_name           TEXT,
                save_path           TEXT,
                save_source_path    TEXT
            )
        """)
        # game_state table migrations — save_path / save_source_path were
        # added after the table already existed in earlier databases, so
        # they need their own ALTER (CREATE TABLE IF NOT EXISTS above
        # won't add columns to an existing table).
        gs_cols = {row[1] for row in conn.execute("PRAGMA table_info(game_state)").fetchall()}
        for col, sql in [
            ("save_path",        "ALTER TABLE game_state ADD COLUMN save_path TEXT"),
            ("save_source_path", "ALTER TABLE game_state ADD COLUMN save_source_path TEXT"),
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
        # Version tracking tables — create if absent (existing DBs won't have them)
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS version_sites (
                id                   INTEGER PRIMARY KEY AUTOINCREMENT,
                label                TEXT NOT NULL,
                base_url             TEXT NOT NULL,
                suffix               TEXT DEFAULT '',
                auto_track_new_games INTEGER DEFAULT 0,
                created_at           TEXT DEFAULT (datetime('now'))
            );
            CREATE TABLE IF NOT EXISTS version_trackers (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                game_id         INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                site_id         INTEGER NOT NULL REFERENCES version_sites(id) ON DELETE CASCADE,
                path            TEXT NOT NULL DEFAULT '',
                last_checked_at TEXT,
                last_status     TEXT,
                last_error      TEXT,
                dotted_version  TEXT,
                plain_version   TEXT,
                created_at      TEXT DEFAULT (datetime('now')),
                UNIQUE(game_id, site_id)
            );
            CREATE TABLE IF NOT EXISTS version_autotrack_log (
                game_id           INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                site_id           INTEGER NOT NULL REFERENCES version_sites(id) ON DELETE CASCADE,
                last_attempted_at TEXT,
                last_result       TEXT,
                PRIMARY KEY (game_id, site_id)
            );
            CREATE TABLE IF NOT EXISTS version_equivalences (
                game_id      INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                plain_value  TEXT NOT NULL,
                dotted_value TEXT NOT NULL,
                created_at   TEXT DEFAULT (datetime('now')),
                PRIMARY KEY (game_id, plain_value)
            );
            CREATE TABLE IF NOT EXISTS game_addons (
                id                       INTEGER PRIMARY KEY AUTOINCREMENT,
                game_id                  INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
                addon_type               TEXT NOT NULL,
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
        # version_trackers.date_version / is_manual — added after the table
        # already existed in earlier databases, so they need their own ALTER
        # (executescript's CREATE TABLE IF NOT EXISTS above won't add
        # columns to an existing table).
        vt_cols = {row[1] for row in conn.execute("PRAGMA table_info(version_trackers)").fetchall()}
        if "date_version" not in vt_cols:
            conn.execute("ALTER TABLE version_trackers ADD COLUMN date_version TEXT")
        if "is_manual" not in vt_cols:
            conn.execute("ALTER TABLE version_trackers ADD COLUMN is_manual INTEGER DEFAULT 0")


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


def reset_protondb_data():
    """
    Clear all stored ProtonDB data so the next refresh fetches everything fresh.
    Called automatically by 'Refresh ProtonDB Data' before re-fetching.
    Note: protondb_internal_id is intentionally preserved — old hashes remain
    valid and save a counts.json fetch for games we've already resolved.
    """
    with get_connection() as conn:
        conn.execute("""
            UPDATE metadata
            SET protondb_tier           = NULL,
                recommended_proton      = NULL,
                protondb_reports        = 0,
                protondb_version_counts = NULL,
                protondb_fetched_at     = NULL
        """)


def get_games_missing_protondb() -> list:
    """Return games that have a steam_app_id but no ProtonDB data yet."""
    with get_connection() as conn:
        return conn.execute("""
            SELECT g.*, m.sgdb_id, m.steam_app_id, m.protondb_tier,
                   m.protondb_internal_id
            FROM games g
            LEFT JOIN metadata m ON m.game_id = g.id
            WHERE m.steam_app_id IS NOT NULL
              AND m.protondb_tier IS NULL
        """).fetchall()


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


# ── Settings helpers ──────────────────────────────────────────────────────────

def get_setting(key: str, fallback: str = "") -> str:
    with get_connection() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else fallback


def set_setting(key: str, value: str):
    with get_connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (key, value)
        )


def get_all_settings() -> dict:
    with get_connection() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        return {row["key"]: row["value"] for row in rows}


_CACHE_MARKER = ".vaultplay-cache"


def _empty_cache_dir(cache: Path) -> None:
    """Empty the art-cache folder (and recreate it), refusing anything that
    doesn't look like a VaultPlay cache.

    `cache_path` is a free-text user setting. Previously the clear functions
    ran shutil.rmtree() on whatever it held, so pointing it at e.g. ~ or a
    games folder and pressing 'Clear cache' (or a NAS-path change) would
    delete that folder. Now we only ever delete the folder's CONTENTS, and
    only when it is the default cache, carries our marker file, is empty, or
    is plainly named like a cache. Raises ValueError otherwise."""
    import shutil
    try:
        target = Path(os.path.expanduser(str(cache))).resolve()
    except OSError as e:
        raise ValueError(f"Bad cache location: {e}")
    home = Path.home().resolve()
    config = CONFIG_DIR.resolve()
    default = (config / "cache")
    protected = {Path("/"), home, config, config.parent, home.parent}
    if target in protected or len(target.parts) < 3:
        raise ValueError(f"Refusing to clear {target}: not a cache folder.")
    nas = (get_setting("nas_path", "") or "").strip()
    if nas:
        nr = Path(os.path.expanduser(nas)).resolve()
        if target == nr or nr in target.parents or target in nr.parents:
            raise ValueError(f"Refusing to clear {target}: it overlaps the "
                             "NAS game folder.")
    if target.exists():
        if not target.is_dir():
            raise ValueError(f"{target} is not a folder.")
        looks_ok = (target == default
                    or (target / _CACHE_MARKER).exists()
                    or "cache" in target.name.lower()
                    or not any(target.iterdir()))
        if not looks_ok:
            raise ValueError(
                f"Refusing to clear {target}: it has files in it and doesn't "
                "look like a VaultPlay cache folder. Choose a dedicated, "
                "empty folder for the cache.")
        for child in target.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                try:
                    child.unlink()
                except OSError:
                    pass
    target.mkdir(parents=True, exist_ok=True)
    try:
        (target / _CACHE_MARKER).touch()
    except OSError:
        pass


def clear_all_games():
    """Remove all games and their metadata/installs. Called when NAS path changes."""
    with get_connection() as conn:
        conn.execute("DELETE FROM installs")
        conn.execute("DELETE FROM metadata")
        conn.execute("DELETE FROM art_cache")
        conn.execute("DELETE FROM game_addons")
        conn.execute("DELETE FROM games")
        conn.execute("DELETE FROM categories")
    _empty_cache_dir(Path(get_setting("cache_path", str(CONFIG_DIR / "cache"))))


def clear_database():
    """
    Nuclear option: wipe everything including settings, then re-init.
    Used by the 'Clear Database' button in settings.
    """
    import shutil
    # Drop and recreate all tables
    with get_connection() as conn:
        conn.executescript("""
            DROP TABLE IF EXISTS installs;
            DROP TABLE IF EXISTS art_cache;
            DROP TABLE IF EXISTS version_trackers;
            DROP TABLE IF EXISTS version_autotrack_log;
            DROP TABLE IF EXISTS version_equivalences;
            DROP TABLE IF EXISTS version_sites;
            DROP TABLE IF EXISTS game_addons;
            DROP TABLE IF EXISTS metadata;
            DROP TABLE IF EXISTS game_state;
            DROP TABLE IF EXISTS games;
            DROP TABLE IF EXISTS categories;
            DROP TABLE IF EXISTS emulator_config;
            DROP TABLE IF EXISTS settings;
        """)
    # Wipe art cache directory
    _empty_cache_dir(CONFIG_DIR / "cache")
    # Re-initialize
    init_db()


def get_categories() -> list:
    """Return ONLY non-blacklisted categories for sidebar display."""
    with get_connection() as conn:
        return conn.execute(
            "SELECT * FROM categories WHERE blacklisted=0 "
            "ORDER BY sort_order, display_name COLLATE NOCASE"
        ).fetchall()


def get_all_categories() -> list:
    """Return ALL categories including blacklisted ones (for settings UI)."""
    with get_connection() as conn:
        return conn.execute(
            "SELECT * FROM categories ORDER BY sort_order, display_name COLLATE NOCASE"
        ).fetchall()


def upsert_category(folder_name: str, display_name: str = "", sort_order: int = 0):
    """Add or update a non-blacklisted category."""
    display_name = display_name or folder_name
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO categories (folder_name, display_name, sort_order, blacklisted, platform_type)
            VALUES (?, ?, ?, 0, ?)
            ON CONFLICT(folder_name) DO UPDATE SET
                display_name = CASE WHEN categories.display_name = categories.folder_name
                                    THEN excluded.display_name
                                    ELSE categories.display_name END,
                sort_order   = excluded.sort_order
        """, (folder_name, display_name, sort_order,
              platforms.guess_platform(folder_name)))


def upsert_category_safe(folder_name: str, sort_order: int = 0):
    """
    Register a category without touching its blacklisted flag.
    Used for blacklisted categories so they appear in settings but stay blacklisted.
    """
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO categories (folder_name, display_name, sort_order, blacklisted, platform_type)
            VALUES (?, ?, ?, 1, ?)
            ON CONFLICT(folder_name) DO UPDATE SET
                sort_order = excluded.sort_order
        """, (folder_name, folder_name, sort_order,
              platforms.guess_platform(folder_name)))


def rename_category(folder_name: str, new_display_name: str):
    with get_connection() as conn:
        conn.execute(
            "UPDATE categories SET display_name=? WHERE folder_name=?",
            (new_display_name, folder_name)
        )


def set_category_blacklisted(folder_name: str, blacklisted: bool):
    with get_connection() as conn:
        conn.execute(
            "UPDATE categories SET blacklisted=? WHERE folder_name=?",
            (1 if blacklisted else 0, folder_name)
        )


def set_category_platform(folder_name: str, platform: str):
    """Associate a category with a platform id from platforms.PLATFORMS."""
    if not platforms.is_valid_platform(platform):
        raise ValueError(f"Invalid platform: {platform!r}")
    with get_connection() as conn:
        conn.execute(
            "UPDATE categories SET platform_type=? WHERE folder_name=?",
            (platform, folder_name)
        )


def get_category_platform(folder_name: Optional[str]) -> str:
    """Platform id for a category folder. Unknown/missing category -> 'pc',
    so uncategorized games keep the existing Wine/Proton behavior."""
    if not folder_name:
        return platforms.PC
    with get_connection() as conn:
        row = conn.execute(
            "SELECT platform_type FROM categories WHERE folder_name=?", (folder_name,)
        ).fetchone()
    p = row["platform_type"] if row else None
    return p if platforms.is_valid_platform(p) else platforms.PC


def get_game_platform(game_id: int) -> str:
    """Platform id for a game, via its category."""
    with get_connection() as conn:
        row = conn.execute("""
            SELECT c.platform_type FROM games g
            LEFT JOIN categories c ON c.folder_name = g.category
            WHERE g.id = ?
        """, (game_id,)).fetchone()
    p = row["platform_type"] if row else None
    return p if platforms.is_valid_platform(p) else platforms.PC


def is_game_pc(game_id: int) -> bool:
    """The one check later steps use to decide PC flow vs. emulation flow."""
    return platforms.is_pc(get_game_platform(game_id))


def count_blacklisted_games(folder_name: Optional[str] = None) -> dict:
    """
    Count games in blacklisted categories (or in one specific blacklisted
    category). Returns {"purgeable": int, "installed": int}. Installed
    entries are never purged (see purge_blacklisted_games()).
    """
    where = "c.blacklisted = 1"
    params = []
    if folder_name is not None:
        where += " AND g.category = ?"
        params.append(folder_name)
    with get_connection() as conn:
        row = conn.execute(f"""
            SELECT
                COUNT(CASE WHEN i.id IS NULL     THEN 1 END) AS purgeable,
                COUNT(CASE WHEN i.id IS NOT NULL THEN 1 END) AS installed
            FROM games g
            JOIN categories c ON c.folder_name = g.category
            LEFT JOIN installs i ON i.game_id = g.id
            WHERE {where}
        """, params).fetchone()
    return {"purgeable": row["purgeable"] or 0, "installed": row["installed"] or 0}


def count_games_in_category(folder_name: str) -> dict:
    """Same shape as count_blacklisted_games(), but for a category that
    isn't flagged blacklisted yet (used for the pre-blacklist confirmation)."""
    with get_connection() as conn:
        row = conn.execute("""
            SELECT
                COUNT(CASE WHEN i.id IS NULL     THEN 1 END) AS purgeable,
                COUNT(CASE WHEN i.id IS NOT NULL THEN 1 END) AS installed
            FROM games g
            LEFT JOIN installs i ON i.game_id = g.id
            WHERE g.category = ?
        """, (folder_name,)).fetchone()
    return {"purgeable": row["purgeable"] or 0, "installed": row["installed"] or 0}


def purge_blacklisted_games(folder_name: Optional[str] = None) -> int:
    """
    Delete games in blacklisted categories (or one specific blacklisted
    category). Foreign keys cascade to metadata, game_state, game_addons,
    game_tags, collection_games, version_trackers and notifications.

    Games with an installs row are SKIPPED — deleting them would orphan the
    .desktop file / Wine prefix on disk. Returns rows deleted. The caller is
    responsible for dbsafety.backup_now() first.
    """
    where = "c.blacklisted = 1"
    params = []
    if folder_name is not None:
        where += " AND g.category = ?"
        params.append(folder_name)
    with get_connection() as conn:
        cur = conn.execute(f"""
            DELETE FROM games
            WHERE id IN (
                SELECT g.id
                FROM games g
                JOIN categories c ON c.folder_name = g.category
                WHERE {where}
                  AND NOT EXISTS (SELECT 1 FROM installs i WHERE i.game_id = g.id)
            )
        """, params)
        return cur.rowcount


def get_blacklisted_categories() -> set:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT folder_name FROM categories WHERE blacklisted=1"
        ).fetchall()
        return {r["folder_name"] for r in rows}


def get_install_paths() -> list:
    """Return the list of configured install paths."""
    import json
    raw = get_setting("install_paths", '["~/Games"]')
    try:
        paths = json.loads(raw)
        return [os.path.expanduser(p) for p in paths]
    except Exception:
        return [os.path.expanduser("~/Games")]


def set_install_paths(paths: list):
    import json
    set_setting("install_paths", json.dumps(paths))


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


def record_install(game_id: int, install_path: str, wine_prefix: str,
                   install_method: str = "", exe_path: str = "",
                   game_path: str = "", launcher_type: str = "direct",
                   desktop_path: str = "", script_path: str = "",
                   launch_cmd: str = "", launch_cwd: str = "",
                   launch_icon: str = "", proton_version: str = ""):
    """
    proton_version: the version key (e.g. "ge-proton-10.5") the user picked
    in the Install dialog. Persisted here — rather than left for the
    Cogwheel Menu to reverse-parse out of launch_cmd later via
    installer.parse_wine_bin_from_cmd() + protondb.find_version_value_for_binary()
    — so "Manage Install" always defaults its picker to what was actually
    chosen at install time, not a best-effort guess (which can miss, e.g.
    when a launch wrapper like gamemoderun is prepended to launch_cmd).
    """
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO installs
                (game_id, install_path, wine_prefix, install_method, exe_path,
                 game_path, launcher_type, desktop_path, script_path,
                 launch_cmd, launch_cwd, launch_icon, proton_version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(game_id) DO UPDATE SET
                install_path   = excluded.install_path,
                wine_prefix    = excluded.wine_prefix,
                install_method = excluded.install_method,
                exe_path       = excluded.exe_path,
                game_path      = excluded.game_path,
                launcher_type  = excluded.launcher_type,
                desktop_path   = excluded.desktop_path,
                script_path    = excluded.script_path,
                launch_cmd     = excluded.launch_cmd,
                launch_cwd     = excluded.launch_cwd,
                launch_icon    = excluded.launch_icon,
                proton_version = excluded.proton_version,
                installed_at   = datetime('now')
        """, (game_id, install_path, wine_prefix, install_method, exe_path,
              game_path, launcher_type, desktop_path, script_path,
              launch_cmd, launch_cwd, launch_icon, proton_version))


def remove_install(game_id: int):
    with get_connection() as conn:
        conn.execute("DELETE FROM installs WHERE game_id=?", (game_id,))


# ── Cogwheel Menu helpers ─────────────────────────────────────────────────────

_INSTALL_UPDATABLE_COLS = frozenset({
    "install_path", "wine_prefix", "install_method", "exe_path", "game_path",
    "launcher_type", "desktop_path", "script_path", "launch_cmd", "launch_cwd",
    "launch_icon", "proton_version", "redists", "redists_failed",
})


def update_install_fields(game_id: int, **fields):
    """
    Partial-update one or more columns on the `installs` row for a game.
    Only the field(s) passed are written — matching set_save_paths() /
    set_installed_version()'s partial-update contract elsewhere in this file.
    `redists` may be passed as a list (auto-serialized to JSON) or a raw string.
    No-op if there's no installs row for this game (nothing to update yet) or
    if no recognized fields were passed.

    Used by the Cogwheel Menu: changing Proton version, editing the
    redistributables list, and manually filling in exe/prefix/install paths
    for a game VaultPlay didn't detect (manual registration warning state)
    all go through this single call site.
    """
    updates = []
    params  = []
    for key, value in fields.items():
        if key not in _INSTALL_UPDATABLE_COLS:
            continue
        if key in ("redists", "redists_failed") and isinstance(value, (list, tuple)):
            value = json.dumps(list(value))
        updates.append(f"{key}=?")
        params.append(value)
    if not updates:
        return
    params.append(game_id)
    with get_connection() as conn:
        conn.execute(
            f"UPDATE installs SET {', '.join(updates)} WHERE game_id=?",
            params
        )


def get_install_redists(game_id: int) -> list:
    """Return the stored redists list for a game's install, or [] if unset/unparseable."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT redists FROM installs WHERE game_id=?", (game_id,)
        ).fetchone()
    if not row or not row["redists"]:
        return []
    try:
        data = json.loads(row["redists"])
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


def register_manual_install(game_id: int, exe_path: str = "",
                            wine_prefix: str = "", install_path: str = "") -> None:
    """
    Register a game as installed outside VaultPlay's own install flow (e.g.
    installed by hand, or via Lutris/Steam directly). Creates the `installs`
    row with install_method='manual' if one doesn't already exist, so
    is_installed becomes true and the Cogwheel Menu's warning state can be
    used to fill in / correct the paths afterward.

    Blank fields are allowed — this can be called with nothing filled in yet
    just to flip is_installed on, matching the Cogwheel spec's "game IS
    installed but app doesn't detect it" case where the user registers first
    and fills in details after.
    """
    with get_connection() as conn:
        existing = conn.execute(
            "SELECT id FROM installs WHERE game_id=?", (game_id,)
        ).fetchone()
    if existing:
        update_install_fields(
            game_id,
            exe_path=exe_path, wine_prefix=wine_prefix, install_path=install_path,
        )
        return
    record_install(
        game_id=game_id,
        install_path=install_path,
        wine_prefix=wine_prefix,
        install_method="manual",
        exe_path=exe_path,
    )


# ── game_state helpers ────────────────────────────────────────────────────────

def get_game_state(game_id: int) -> Optional[sqlite3.Row]:
    """Return the game_state row for a game, or None if not found."""
    with get_connection() as conn:
        return conn.execute(
            "SELECT * FROM game_state WHERE game_id=?", (game_id,)
        ).fetchone()


def set_favorite(game_id: int, favorite: bool):
    """
    Mark or unmark a game as a favorite.
    Favorites and hidden are mutually exclusive — favoriting a hidden game
    un-hides it automatically.
    """
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO game_state (game_id, is_favorite, is_hidden)
            VALUES (?, ?, 0)
            ON CONFLICT(game_id) DO UPDATE SET
                is_favorite = excluded.is_favorite,
                is_hidden   = CASE WHEN excluded.is_favorite = 1
                                   THEN 0
                                   ELSE game_state.is_hidden END
        """, (game_id, 1 if favorite else 0))


def set_hidden(game_id: int, hidden: bool):
    """
    Mark or unmark a game as hidden.
    Hiding a favorited game un-favorites it automatically.
    """
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO game_state (game_id, is_hidden, is_favorite)
            VALUES (?, ?, 0)
            ON CONFLICT(game_id) DO UPDATE SET
                is_hidden   = excluded.is_hidden,
                is_favorite = CASE WHEN excluded.is_hidden = 1
                                   THEN 0
                                   ELSE game_state.is_favorite END
        """, (game_id, 1 if hidden else 0))


VALID_COMPLETION_STATUSES = frozenset({"unplayed", "in_progress", "completed", "abandoned"})

def set_completion_status(game_id: int, status: str):
    """
    Set the completion status for a game.
    status must be one of: 'unplayed', 'in_progress', 'completed', 'abandoned'.
    """
    if status not in VALID_COMPLETION_STATUSES:
        raise ValueError(f"Invalid completion status: {status!r}. "
                         f"Must be one of {sorted(VALID_COMPLETION_STATUSES)}")
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO game_state (game_id, completion_status)
            VALUES (?, ?)
            ON CONFLICT(game_id) DO UPDATE SET
                completion_status = excluded.completion_status
        """, (game_id, status))


def add_playtime(game_id: int, minutes: int):
    """
    Add minutes to a game's total playtime and update last_played to now.
    minutes must be positive. Silently ignored if zero or negative.
    """
    if minutes <= 0:
        return
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO game_state (game_id, playtime_minutes, last_played)
            VALUES (?, ?, datetime('now'))
            ON CONFLICT(game_id) DO UPDATE SET
                playtime_minutes = game_state.playtime_minutes + excluded.playtime_minutes,
                last_played      = datetime('now')
        """, (game_id, minutes))


def set_sort_name(game_id: int, sort_name: Optional[str]):
    """
    Set or clear a custom sort name override for a game.
    Pass None to revert to automatic title-based sorting.
    """
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO game_state (game_id, sort_name)
            VALUES (?, ?)
            ON CONFLICT(game_id) DO UPDATE SET
                sort_name = excluded.sort_name
        """, (game_id, sort_name))


# ── Per-Game Notes helpers ──────────────────────────────────────────────────────
# Plain freetext, unlimited length, stored in game_state.notes. NULL = no
# notes at all. Survives uninstall — game_state is never deleted when a
# game is uninstalled, only when the game itself is removed from the NAS
# and its games row is deleted (cascades).

def get_notes(game_id: int) -> Optional[str]:
    """Return the stored notes text for a game, or None if never set."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT notes FROM game_state WHERE game_id=?", (game_id,)
        ).fetchone()
    return row["notes"] if row else None


def set_notes(game_id: int, notes: Optional[str]):
    """
    Save notes text for a game. An empty/whitespace-only string is stored
    as NULL (clears any existing notes) rather than as an empty string —
    this keeps "no notes" a single, unambiguous state matching
    get_notes()'s None return and the placeholder-text UI behavior.
    """
    value = notes.strip() if notes else None
    value = value if value else None
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO game_state (game_id, notes)
            VALUES (?, ?)
            ON CONFLICT(game_id) DO UPDATE SET
                notes = excluded.notes
        """, (game_id, value))


# ── Launch Options helpers ─────────────────────────────────────────────────────
# Storage contract: game_state.launch_options holds ONLY the keys that differ
# from launch_options.py's static/computed defaults — never a full snapshot.
# NULL/empty column = no overrides at all. See launch_options.py for the
# default values, merge logic, and command-construction that consumes this.

def get_launch_option_overrides(game_id: int) -> dict:
    """
    Return the raw stored overrides dict for a game (NOT merged with
    defaults — see launch_options.get_effective_options() for that).
    Returns {} if the game has no overrides stored yet, or if the stored
    JSON is unparseable (never raises — a corrupt blob should fall back to
    defaults, not crash the caller).
    """
    with get_connection() as conn:
        row = conn.execute(
            "SELECT launch_options FROM game_state WHERE game_id=?", (game_id,)
        ).fetchone()
    if not row or not row["launch_options"]:
        return {}
    try:
        data = json.loads(row["launch_options"])
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def set_launch_option_overrides(game_id: int, overrides: dict):
    """
    Store the overrides dict for a game, replacing whatever was there
    before (callers pass the full diff-from-defaults dict — this is not a
    partial-update merge like update_install_fields()). Passing an empty
    dict stores NULL, restoring the "no overrides" state rather than an
    empty-but-present '{}' string, so get_launch_option_overrides() and a
    fresh game read the same way.
    """
    payload = json.dumps(overrides) if overrides else None
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO game_state (game_id, launch_options) VALUES (?, ?)
            ON CONFLICT(game_id) DO UPDATE SET
                launch_options = excluded.launch_options
        """, (game_id, payload))


# ── Save Backup helpers ────────────────────────────────────────────────────────

def get_save_paths(game_id: int) -> dict:
    """
    Return {"save_path": str|None, "save_source_path": str|None} for a game.
    save_path is the canonical backed-up location; save_source_path is the
    in-Wine-prefix path that's symlinked to it. Both None if Save Backup
    has never successfully linked a save for this game.
    """
    with get_connection() as conn:
        row = conn.execute(
            "SELECT save_path, save_source_path FROM game_state WHERE game_id=?",
            (game_id,)
        ).fetchone()
    if not row:
        return {"save_path": None, "save_source_path": None}
    return {"save_path": row["save_path"], "save_source_path": row["save_source_path"]}


def set_save_paths(game_id: int, save_path: Optional[str] = None,
                   save_source_path: Optional[str] = None):
    """
    Set the canonical save path and/or the in-prefix symlink source path
    for a game. Only the field(s) passed are written — None leaves that
    column unchanged, matching set_installed_version()'s partial-update
    contract elsewhere in this file.
    """
    updates = []
    params  = []
    if save_path is not None:
        updates.append("save_path=?"); params.append(save_path)
    if save_source_path is not None:
        updates.append("save_source_path=?"); params.append(save_source_path)
    if not updates:
        return
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO game_state (game_id) VALUES (?)
            ON CONFLICT(game_id) DO NOTHING
        """, (game_id,))
        params.append(game_id)
        conn.execute(
            f"UPDATE game_state SET {', '.join(updates)} WHERE game_id=?",
            params
        )


# ── Save extras (achievements/stats/leaderboards) helpers ─────────────────────

def _ensure_save_extras_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS game_save_extras (
            game_id        INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
            source_path    TEXT NOT NULL,
            canonical_path TEXT NOT NULL,
            PRIMARY KEY (game_id, source_path)
        )
    """)


def get_save_extra_paths(game_id: int) -> list:
    """[{'source_path', 'canonical_path'}, ...] for a game's linked extra files."""
    with get_connection() as conn:
        _ensure_save_extras_table(conn)
        rows = conn.execute(
            "SELECT source_path, canonical_path FROM game_save_extras WHERE game_id=?",
            (game_id,)).fetchall()
    return [{"source_path": r["source_path"], "canonical_path": r["canonical_path"]}
            for r in rows]


def add_save_extra_path(game_id: int, source_path: str, canonical_path: str):
    """Record (or update) one linked extra file."""
    with get_connection() as conn:
        _ensure_save_extras_table(conn)
        conn.execute("""
            INSERT INTO game_save_extras (game_id, source_path, canonical_path)
            VALUES (?, ?, ?)
            ON CONFLICT(game_id, source_path) DO UPDATE SET
                canonical_path = excluded.canonical_path
        """, (game_id, source_path, canonical_path))


# -- Emulator config (Settings -> Emulation) ----------------------------------
# One row per non-PC platform. See the emulator_config table in _migrate_db().

_EMULATOR_TEXT_COLS = frozenset({
    "emulator_path", "pkg_tool_path", "args_template",
    "save_path_template", "save_notes",
})


def _emulator_cfg_from_row(platform_type: str, row) -> dict:
    """Row -> plain dict, with sane fallbacks for a missing row or NULL cells."""
    cfg = {
        "platform_type":      platform_type,
        "emulator_id":        "",
        "emulator_path":      "",
        "pkg_tool_path":      "",
        "args_template":      emulators.DEFAULT_ARGS,
        "rom_extensions":     emulators.default_extensions(platform_type),
        "save_path_template": "",
        "save_notes":         "",
    }
    if row is None:
        return cfg
    for col in _EMULATOR_TEXT_COLS:
        if row[col] is not None:
            cfg[col] = row[col]
    try:
        if row["emulator_id"] is not None:
            cfg["emulator_id"] = row["emulator_id"]
    except (IndexError, KeyError):
        pass
    raw = row["rom_extensions"]
    if raw is not None:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                cfg["rom_extensions"] = emulators.parse_extensions(parsed)
        except (json.JSONDecodeError, TypeError):
            pass   # corrupt cell -> keep the defaults, never crash the caller
    return cfg


def get_emulator_config(platform_type: str) -> Optional[dict]:
    """Config dict for one platform, or None for PC / an unknown platform."""
    if platform_type not in emulators.EMULATOR_PLATFORMS:
        return None
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM emulator_config WHERE platform_type=?", (platform_type,)
        ).fetchone()
    return _emulator_cfg_from_row(platform_type, row)


def get_all_emulator_configs() -> list:
    """Config dicts for every non-PC platform, in dropdown order (including
    platforms with no emulator yet)."""
    with get_connection() as conn:
        rows = {r["platform_type"]: r
                for r in conn.execute("SELECT * FROM emulator_config").fetchall()}
    return [_emulator_cfg_from_row(pid, rows.get(pid))
            for pid in emulators.EMULATOR_PLATFORMS]


def set_emulator_config(platform_type: str, **fields):
    """
    Partial update of one platform's emulator config - only the fields passed
    are written. Accepted: emulator_path, pkg_tool_path, args_template,
    rom_extensions (a list, or text like ".gba, .gb"), save_path_template,
    save_notes. Raises ValueError for PC / an unknown platform or field.
    """
    if platform_type not in emulators.EMULATOR_PLATFORMS:
        raise ValueError(f"No emulator config for platform: {platform_type!r}")
    updates, params = [], []
    for key, value in fields.items():
        if key == "rom_extensions":
            value = json.dumps(emulators.parse_extensions(value))
        elif key == "emulator_id":
            value = (value or "").strip()
            if not emulators.is_valid_choice(platform_type, value):
                raise ValueError(
                    f"Unknown emulator {value!r} for platform {platform_type!r}")
        elif key in _EMULATOR_TEXT_COLS:
            value = (value or "").strip()
        else:
            raise ValueError(f"Unknown emulator_config field: {key!r}")
        updates.append(f"{key}=?")
        params.append(value)
    if not updates:
        return
    with get_connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO emulator_config (platform_type) VALUES (?)",
            (platform_type,)
        )
        params.append(platform_type)
        conn.execute(
            f"UPDATE emulator_config SET {', '.join(updates)} WHERE platform_type=?",
            params
        )


def get_rom_extensions(platform_type: str) -> list:
    """The platform's accepted ROM extensions (e.g. ['.gba', '.gb']); [] for PC."""
    cfg = get_emulator_config(platform_type)
    if not cfg:
        return []
    exts = list(cfg["rom_extensions"])
    return exts + [x for x in emulators.install_only_extensions(platform_type) if x not in exts]


# -- Helpers for scanner.reclassify_category() --------------------------------

def get_games_in_category(folder_name: str) -> list:
    """(id, folder_name, nas_path) for every game already in a category."""
    with get_connection() as conn:
        return conn.execute(
            "SELECT id, folder_name, nas_path FROM games WHERE category=?",
            (folder_name,)
        ).fetchall()


def update_game_classification(game_id: int, file_type: str,
                               archive_name, size_bytes: int, install_tag: str):
    """Overwrite how a game was classified (no other column is touched).
    Used when a category's platform changes, so the games already scanned get
    the right install_tag without waiting for a full rescan."""
    with get_connection() as conn:
        conn.execute(
            "UPDATE games SET file_type=?, archive_name=?, size_bytes=?, "
            "install_tag=?, install_tag_override=0 WHERE id=?",
            (file_type, archive_name, size_bytes, install_tag, game_id)
        )


def cache_art(url: str, local_path: str):
    try:
        with get_connection() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO art_cache (url, local_path) VALUES (?, ?)",
                (url, local_path)
            )
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning("cache_art failed: %s", e)


def get_cached_art(url: str) -> Optional[str]:
    try:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT local_path FROM art_cache WHERE url=?", (url,)
            ).fetchone()
            if row and os.path.exists(row["local_path"]):
                return row["local_path"]
    except Exception:
        pass
    return None


def get_cache_size_bytes() -> int:
    cache_path = Path(get_setting("cache_path", str(CONFIG_DIR / "cache")))
    if not cache_path.exists():
        return 0
    return sum(f.stat().st_size for f in cache_path.rglob("*") if f.is_file())


def clear_metadata_cache():
    """Remove all cached artwork files and art_cache records."""
    _empty_cache_dir(Path(get_setting("cache_path", str(CONFIG_DIR / "cache"))))
    with get_connection() as conn:
        conn.execute("DELETE FROM art_cache")
        conn.execute("DELETE FROM metadata")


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


def is_game_category_blacklisted(game_id: int) -> bool:
    """
    Return True if the game's category is currently blacklisted.
    Used by VersionTrackerDialog to block checks on blacklisted games.
    """
    with get_connection() as conn:
        row = conn.execute("""
            SELECT c.blacklisted
            FROM games g
            LEFT JOIN categories c ON c.folder_name = g.category
            WHERE g.id = ?
        """, (game_id,)).fetchone()
        if not row:
            return False
        return bool(row["blacklisted"])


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


# ── game_addons helpers (Update & DLC Install Support) ────────────────────────

VALID_ADDON_TYPES = frozenset({"update", "installable_dlc", "bonus", "crackfix"})


def upsert_addon(game_id: int, addon_type: str, nas_path: str,
                 archive_name: Optional[str], file_type: Optional[str],
                 size_bytes: int = 0,
                 detected_version_dotted: Optional[str] = None,
                 detected_version_plain: Optional[str] = None,
                 detected_version_date: Optional[str] = None) -> int:
    """
    Create or refresh a game_addons row. Called by scanner.py once per
    detected update/DLC/bonus/crackfix file or folder on every scan pass —
    upserting refreshes last_scanned, which is what prune_stale_addons()
    uses afterward to remove rows for anything no longer found on the NAS.

    Re-detecting a version on an existing row OVERWRITES the stored
    detected_version_* fields — unlike installed_version_* on `installs`,
    these represent "what's on the NAS right now", not a monotonic history.
    """
    if addon_type not in VALID_ADDON_TYPES:
        raise ValueError(f"Invalid addon_type: {addon_type!r}. "
                         f"Must be one of {sorted(VALID_ADDON_TYPES)}")
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO game_addons
                (game_id, addon_type, nas_path, archive_name, file_type,
                 size_bytes, detected_version_dotted, detected_version_plain,
                 detected_version_date, last_scanned)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
            ON CONFLICT(game_id, nas_path, archive_name) DO UPDATE SET
                addon_type               = excluded.addon_type,
                file_type                = excluded.file_type,
                size_bytes                = excluded.size_bytes,
                detected_version_dotted   = excluded.detected_version_dotted,
                detected_version_plain    = excluded.detected_version_plain,
                detected_version_date     = excluded.detected_version_date,
                last_scanned               = datetime('now')
        """, (game_id, addon_type, nas_path, archive_name, file_type,
              size_bytes, detected_version_dotted, detected_version_plain,
              detected_version_date))
        row = conn.execute("""
            SELECT id FROM game_addons
            WHERE game_id=? AND nas_path=? AND archive_name IS ?
        """, (game_id, nas_path, archive_name)).fetchone()
        return row["id"]


def get_addons_for_game(game_id: int, addon_type: Optional[str] = None) -> list:
    """
    Return game_addons rows for a game, optionally filtered to one addon_type.
    Ordered by detected version where meaningful (updates/installable_dlc are
    typically consumed in ascending version order for incremental application —
    callers needing that order should sort using version_check.sort_key /
    date_sort_key on the appropriate column, since SQL text sort isn't correct
    for version comparison).
    """
    with get_connection() as conn:
        if addon_type:
            return conn.execute("""
                SELECT * FROM game_addons
                WHERE game_id=? AND addon_type=?
                ORDER BY archive_name COLLATE NOCASE
            """, (game_id, addon_type)).fetchall()
        return conn.execute("""
            SELECT * FROM game_addons
            WHERE game_id=?
            ORDER BY addon_type, archive_name COLLATE NOCASE
        """, (game_id,)).fetchall()


def mark_addon_installed(addon_id: int, installed: bool = True):
    with get_connection() as conn:
        conn.execute("""
            UPDATE game_addons
            SET installed = ?, installed_at = CASE WHEN ? THEN datetime('now') ELSE installed_at END
            WHERE id = ?
        """, (1 if installed else 0, 1 if installed else 0, addon_id))


def prune_stale_addons(game_id: int, scan_started_at: str):
    """
    Delete game_addons rows for this game whose last_scanned is older than
    scan_started_at — meaning the current scan pass upserted everything it
    found (refreshing last_scanned to "now") but this row wasn't touched,
    so its backing archive/folder is no longer on the NAS.

    scan_started_at should be an ISO datetime string captured by the caller
    BEFORE it began upserting this game's addons, so the comparison can't
    accidentally match rows the current pass just wrote.
    Safe to call unconditionally after each game's addon scan completes —
    nothing else references a game_addons row, so pruning is not risky the
    way deleting a `games` row would be (see set_game_missing_from_nas
    for why base games are flagged instead of deleted).
    """
    with get_connection() as conn:
        conn.execute("""
            DELETE FROM game_addons
            WHERE game_id = ? AND last_scanned < ?
        """, (game_id, scan_started_at))


def delete_addon(addon_id: int):
    with get_connection() as conn:
        conn.execute("DELETE FROM game_addons WHERE id=?", (addon_id,))


# ── installed-version helpers (on `installs`, distinct from metadata's ────────
# ── current_version_* which represents "best version seen on the NAS") ────────

def set_installed_version(game_id: int, dotted: Optional[str] = None,
                          plain: Optional[str] = None,
                          date: Optional[str] = None):
    """
    Update the installed_version_* columns on `installs` after a base install
    or a successful update apply. Only touches the column(s) actually passed
    (None = leave that column unchanged) — callers pass whichever single
    field the winning detection populated, per detect_version()'s "at most
    one of dotted/plain/date" contract.
    No-op if there's no installs row for this game (nothing to update yet).
    """
    updates = []
    params  = []
    if dotted is not None:
        updates.append("installed_version_dotted=?"); params.append(dotted)
    if plain is not None:
        updates.append("installed_version_plain=?"); params.append(plain)
    if date is not None:
        updates.append("installed_version_date=?"); params.append(date)
    if not updates:
        return
    params.append(game_id)
    with get_connection() as conn:
        conn.execute(
            f"UPDATE installs SET {', '.join(updates)} WHERE game_id=?",
            params
        )


def get_installed_version(game_id: int) -> dict:
    """
    Return {"dotted": str|None, "plain": str|None, "date": str|None} for
    whatever's currently installed. All None if the game isn't installed,
    or if it was installed before this feature existed and nothing has
    triggered a re-detection yet.
    """
    with get_connection() as conn:
        row = conn.execute("""
            SELECT installed_version_dotted, installed_version_plain,
                   installed_version_date
            FROM installs WHERE game_id=?
        """, (game_id,)).fetchone()
    if not row:
        return {"dotted": None, "plain": None, "date": None}
    return {
        "dotted": row["installed_version_dotted"],
        "plain":  row["installed_version_plain"],
        "date":   row["installed_version_date"],
    }


def set_update_patch_mode(game_id: int, mode: str):
    """
    mode: 'incremental' (default — apply every pending update in version
    order, safe when unsure) or 'cumulative' (apply only the single highest
    pending update — an explicit opt-in optimization for games confirmed to
    ship full-replacement patches).
    """
    if mode not in ("incremental", "cumulative"):
        raise ValueError(f"Invalid update_patch_mode: {mode!r}")
    with get_connection() as conn:
        conn.execute(
            "UPDATE games SET update_patch_mode=? WHERE id=?",
            (mode, game_id)
        )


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


# ── Notifications ───────────────────────────────────────────────────────────
# Spec: Notion → Features → Fully Planned → Notifications.
#
# Five types: version_update (grouped, game_id=NULL, update-in-place — see
# upsert_version_update_notification()), protondb_change / save_backup_failed /
# corrupted_archive (individual per game, deduped against unread rows of the
# same type+game), scan_summary (system-level, always a fresh row — a
# point-in-time event with no "same as before" to compare against).
#
# Read vs dismissed are separate concepts (per spec): mark_all_read() just
# flips is_read so the badge resets while the row still shows in the panel;
# dismiss_notification() actually deletes the row.

def add_notification(type: str, title: str, message: str,
                     game_id: Optional[int] = None, dedup: bool = True) -> Optional[int]:
    """
    Insert a notification row.

    dedup=True (default): only inserts if there's no existing UNREAD notification
    of the same type for the same game_id — this is what keeps protondb_change,
    save_backup_failed, and corrupted_archive from piling up duplicates while an
    existing one is still unread. Returns that existing row's id instead of
    inserting a new one.

    dedup=False: always inserts a fresh row — used for scan_summary, which is a
    point-in-time event with no natural "same as before" to compare against.

    Not used for the grouped version_update type — see
    upsert_version_update_notification() below for that update-in-place case.

    Returns the notification id (existing or newly created).
    """
    with get_connection() as conn:
        if dedup:
            # "game_id IS ?" (not "=") so this also matches correctly when
            # game_id is None (system-level notifications) — SQLite's "=" never
            # matches NULL, "IS" does.
            existing = conn.execute(
                "SELECT id FROM notifications WHERE type=? AND is_read=0 AND game_id IS ?",
                (type, game_id)
            ).fetchone()
            if existing:
                return existing["id"]
        cur = conn.execute("""
            INSERT INTO notifications (game_id, type, title, message, is_read)
            VALUES (?, ?, ?, ?, 0)
        """, (game_id, type, title, message))
        return cur.lastrowid


def upsert_version_update_notification(game_ids: list) -> None:
    """
    Grouped version_update notification — ONE aggregate row ("N games have
    version updates available"), game_id=NULL, updated in place rather than
    duplicated. Per spec: "only update if the set of games with updates
    actually changed."

    Since the notifications table itself carries no fingerprint column, the
    last-seen game-id set is tracked in a settings key
    (notif_version_update_ids) — same pattern as version_check_last_run_at
    elsewhere in this file for small pieces of cross-session state that don't
    warrant their own column.

    No-ops entirely if the set is identical to last time (including staying
    empty). If the set is newly empty (no games have updates anymore), any
    existing grouped notification is left as history rather than deleted —
    this function only ever creates or updates, never removes.
    """
    ids_sorted = sorted(set(game_ids))
    key = "notif_version_update_ids"
    try:
        prev_ids = sorted(json.loads(get_setting(key, "[]")))
    except (json.JSONDecodeError, TypeError, ValueError):
        prev_ids = []

    if ids_sorted == prev_ids:
        return

    set_setting(key, json.dumps(ids_sorted))

    if not ids_sorted:
        return

    n = len(ids_sorted)
    title = "Version Updates Available"
    message = f"{n} game{'s' if n != 1 else ''} have version updates available."

    with get_connection() as conn:
        existing = conn.execute("""
            SELECT id FROM notifications
            WHERE type='version_update' AND game_id IS NULL
            ORDER BY created_at DESC LIMIT 1
        """).fetchone()
        if existing:
            conn.execute("""
                UPDATE notifications
                SET title=?, message=?, is_read=0, created_at=datetime('now')
                WHERE id=?
            """, (title, message, existing["id"]))
        else:
            conn.execute("""
                INSERT INTO notifications (game_id, type, title, message, is_read)
                VALUES (NULL, 'version_update', ?, ?, 0)
            """, (title, message))


def get_notifications(limit: int = 50) -> list:
    """Return notifications newest-first, most recent `limit` rows."""
    with get_connection() as conn:
        return conn.execute("""
            SELECT * FROM notifications ORDER BY created_at DESC, id DESC LIMIT ?
        """, (limit,)).fetchall()


def get_notification_by_id(notification_id: int) -> Optional[sqlite3.Row]:
    """
    Return a single notifications row by id, or None.

    Used when a caller needs to know a notification's type/title before
    dismissing it — specifically AppImage Self-Update Check's app_update
    type, where dismissing the notification must record that version as
    skipped_app_version (see ui/library_view.py's NotificationPanel._on_dismiss).
    """
    with get_connection() as conn:
        return conn.execute(
            "SELECT * FROM notifications WHERE id=?", (notification_id,)
        ).fetchone()


def get_unread_count() -> int:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM notifications WHERE is_read=0"
        ).fetchone()
        return row["n"] if row else 0


def mark_all_read() -> None:
    """Flip every unread notification to read — badge resets to 0. Rows are
    NOT deleted; see dismiss_notification()/clear_all_notifications() for
    that. Called when the notification dropdown panel opens."""
    with get_connection() as conn:
        conn.execute("UPDATE notifications SET is_read=1 WHERE is_read=0")


def dismiss_notification(notification_id: int) -> None:
    """Permanently remove one notification (the panel's per-row ✕ button)."""
    with get_connection() as conn:
        conn.execute("DELETE FROM notifications WHERE id=?", (notification_id,))


def clear_all_notifications() -> None:
    """Permanently remove every notification (the panel's 'Clear all' button)."""
    with get_connection() as conn:
        conn.execute("DELETE FROM notifications")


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


# ── Tags ──────────────────────────────────────────────────────────────────
# Spec: Notion → Features → Fully Planned → Tags.
#
# Global pool: one "horror" tag shared across every game regardless of
# category. Sources: auto-imported from IGDB genres during metadata fetch
# (see metadata.sync_tags_from_genres()), or user-created via the game
# detail tag input / metadata editor.

def _normalize_tag_name(name: str) -> str:
    return (name or "").strip()


def resolve_tag_rename(name: str) -> str:
    """Follow tag_renames to the canonical name for a tag, if one exists."""
    name = _normalize_tag_name(name)
    with get_connection() as conn:
        row = conn.execute(
            "SELECT canonical FROM tag_renames WHERE original=?", (name,)
        ).fetchone()
    return row["canonical"] if row else name


def get_tag_by_name(name: str) -> Optional[sqlite3.Row]:
    name = _normalize_tag_name(name)
    with get_connection() as conn:
        return conn.execute("SELECT * FROM tags WHERE name=?", (name,)).fetchone()


def get_or_create_tag(name: str, *, auto_import: bool = False) -> Optional[sqlite3.Row]:
    """
    Resolve a tag by canonical name (via tag_renames), creating it if it
    doesn't exist yet.

    auto_import=True (IGDB genre import path): if the resolved tag is
    suppressed (user-deleted), returns None and creates nothing — per spec,
    "future auto-imports that would create this tag are silently blocked."
    Never un-suppresses a tag; only Settings → Tags → Reinstate does that.

    auto_import=False (user explicitly typed/picked a tag): a suppressed
    tag is still returned/attachable rather than blocked — the user typing
    the exact name of a previously-deleted tag reads as a deliberate
    re-creation, not an auto-import resurrection. This does NOT clear the
    suppressed flag itself, so it stays out of future auto-import until
    explicitly reinstated. Undecided edge case in the spec — revisit if
    this proves surprising in practice.
    """
    canonical = resolve_tag_rename(name)
    if not canonical:
        return None
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM tags WHERE name=?", (canonical,)).fetchone()
        if row:
            if auto_import and row["suppressed"]:
                return None
            return row
        conn.execute("INSERT INTO tags (name, suppressed) VALUES (?, 0)", (canonical,))
        return conn.execute("SELECT * FROM tags WHERE name=?", (canonical,)).fetchone()


def add_tag_to_game(game_id: int, tag_id: int):
    with get_connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO game_tags (game_id, tag_id) VALUES (?, ?)",
            (game_id, tag_id)
        )


def remove_tag_from_game(game_id: int, tag_id: int):
    """Removes only this game's association. The tag itself still exists
    globally — see delete_tag() to remove a tag from every game."""
    with get_connection() as conn:
        conn.execute(
            "DELETE FROM game_tags WHERE game_id=? AND tag_id=?",
            (game_id, tag_id)
        )


def get_tags_for_game(game_id: int) -> list:
    with get_connection() as conn:
        return conn.execute("""
            SELECT t.* FROM tags t
            JOIN game_tags gt ON gt.tag_id = t.id
            WHERE gt.game_id = ? AND t.suppressed = 0
            ORDER BY t.name COLLATE NOCASE
        """, (game_id,)).fetchall()


def get_all_tags(include_suppressed: bool = False) -> list:
    """Non-suppressed tags with a live usage count, for the sidebar and
    Settings → Tags. include_suppressed=True is used by the Settings page's
    active-tags list rendering path (it queries suppressed separately via
    get_suppressed_tags() below, so this flag is mostly for completeness)."""
    where = "" if include_suppressed else "WHERE t.suppressed = 0"
    with get_connection() as conn:
        return conn.execute(f"""
            SELECT t.*, COUNT(gt.game_id) AS usage_count
            FROM tags t
            LEFT JOIN game_tags gt ON gt.tag_id = t.id
            {where}
            GROUP BY t.id
            ORDER BY t.name COLLATE NOCASE
        """).fetchall()


def get_suppressed_tags() -> list:
    with get_connection() as conn:
        return conn.execute(
            "SELECT * FROM tags WHERE suppressed=1 ORDER BY name COLLATE NOCASE"
        ).fetchall()


def rename_tag(tag_id: int, new_name: str):
    """
    Global rename — updates the tag's own name and remembers the mapping so
    a future auto-import of the OLD name resolves to the new canonical name
    instead of creating a duplicate. Games keeping the tag need no change
    (game_tags references tag_id, never name).
    """
    new_name = _normalize_tag_name(new_name)
    if not new_name:
        return
    with get_connection() as conn:
        row = conn.execute("SELECT name FROM tags WHERE id=?", (tag_id,)).fetchone()
        if not row or row["name"] == new_name:
            return
        old_name = row["name"]
        conn.execute("UPDATE tags SET name=? WHERE id=?", (new_name, tag_id))
        conn.execute("""
            INSERT INTO tag_renames (original, canonical) VALUES (?, ?)
            ON CONFLICT(original) DO UPDATE SET canonical = excluded.canonical
        """, (old_name, new_name))
        # Re-point any earlier rename chain that resolved TO the old name —
        # otherwise a rename-of-a-rename would leave a stale intermediate
        # canonical value in tag_renames.
        conn.execute(
            "UPDATE tag_renames SET canonical=? WHERE canonical=?",
            (new_name, old_name)
        )


def delete_tag(tag_id: int) -> int:
    """
    Removes this tag from every game and marks it suppressed so future
    auto-imports don't silently recreate it. Returns the number of games it
    was removed from, for the confirmation prompt's game count.
    """
    with get_connection() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM game_tags WHERE tag_id=?", (tag_id,)
        ).fetchone()
        count = row["n"] if row else 0
        conn.execute("DELETE FROM game_tags WHERE tag_id=?", (tag_id,))
        conn.execute("UPDATE tags SET suppressed=1 WHERE id=?", (tag_id,))
        return count


def reinstate_tag(tag_id: int):
    """Un-suppresses a tag so it can be auto-created again on future
    metadata fetches. Does NOT retroactively re-add it to any game."""
    with get_connection() as conn:
        conn.execute("UPDATE tags SET suppressed=0 WHERE id=?", (tag_id,))


def get_games_with_all_tags(tag_ids: list) -> set:
    """
    Group C tag filter — AND logic, per spec: a game must have ALL of
    tag_ids to match. Empty input returns an empty set; callers should
    treat 'no tags selected' as 'no tag filter' and skip calling this.
    """
    if not tag_ids:
        return set()
    placeholders = ",".join("?" * len(tag_ids))
    with get_connection() as conn:
        rows = conn.execute(f"""
            SELECT game_id FROM game_tags
            WHERE tag_id IN ({placeholders})
            GROUP BY game_id
            HAVING COUNT(DISTINCT tag_id) = ?
        """, (*tag_ids, len(tag_ids))).fetchall()
    return {r["game_id"] for r in rows}
