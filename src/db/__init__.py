"""
db — SQLite database layer for VaultPlay.
All persistent state: games, metadata, settings, install records.

This package replaces the former single db.py. Every public (and the few
private) names are re-exported here, so `import db; db.get_game(...)` works
exactly as before.
"""

# ── AppImage path fix ─────────────────────────────────────────────────────────
import sys as _sys, os as _os
_appdir = _os.environ.get("APPDIR", "")
if _appdir:
    _bin = _os.path.join(_appdir, "usr", "bin")
    if _bin not in _sys.path:
        _sys.path.insert(0, _bin)
_here = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))  # src/
if _here not in _sys.path:
    _sys.path.insert(0, _here)
# Also add parent (for ui/ subpackage files to find top-level modules)
_parent = _os.path.dirname(_here)
if _parent not in _sys.path:
    _sys.path.insert(0, _parent)
# ─────────────────────────────────────────────────────────────────────────────

from db.core import (
    CONFIG_DIR,
    DB_PATH,
    _resolve_config_dir,
    _resolve_db_path,
    get_connection,
)  # noqa: F401
from db.schema import (
    _init_default_settings,
    _migrate_db,
    _rekey_games_per_category,
    init_db,
)  # noqa: F401
from db.settings import (
    get_all_settings,
    get_install_paths,
    get_setting,
    set_install_paths,
    set_setting,
)  # noqa: F401
from db.maintenance import (
    _CACHE_MARKER,
    _empty_cache_dir,
    cache_art,
    clear_all_games,
    clear_database,
    clear_metadata_cache,
    get_cache_size_bytes,
    get_cached_art,
)  # noqa: F401
from db.categories import (
    count_blacklisted_games,
    count_games_in_category,
    get_all_categories,
    get_blacklisted_categories,
    get_categories,
    get_category_platform,
    get_game_platform,
    get_games_in_category,
    is_game_category_blacklisted,
    is_game_pc,
    purge_blacklisted_games,
    rename_category,
    set_category_blacklisted,
    set_category_platform,
    update_game_classification,
    upsert_category,
    upsert_category_safe,
)  # noqa: F401
from db.games import (
    get_all_games,
    get_game,
    get_games_for_library,
    get_games_missing_metadata,
    get_missing_games,
    set_game_missing_from_nas,
    upsert_game,
    upsert_metadata,
)  # noqa: F401
from db.installs import (
    _INSTALL_UPDATABLE_COLS,
    get_install_redists,
    get_installed_version,
    record_install,
    register_manual_install,
    remove_install,
    set_installed_version,
    set_update_patch_mode,
    update_install_fields,
)  # noqa: F401
from db.play_state import (
    VALID_COMPLETION_STATUSES,
    _ensure_save_extras_table,
    add_playtime,
    add_save_extra_path,
    get_game_state,
    get_launch_option_overrides,
    get_notes,
    get_save_extra_paths,
    get_save_paths,
    set_completion_status,
    set_favorite,
    set_hidden,
    set_launch_option_overrides,
    set_notes,
    set_save_paths,
    set_sort_name,
)  # noqa: F401
from db.emulator_cfg import (
    _EMULATOR_TEXT_COLS,
    _emulator_cfg_from_row,
    get_all_emulator_configs,
    get_emulator_config,
    get_rom_extensions,
    set_emulator_config,
)  # noqa: F401
from db.versions import (
    _base_url_to_label,
    _normalize_base_url,
    add_version_tracker,
    count_trackers_for_site,
    delete_version_site,
    get_all_trackers,
    get_backfill_candidates_for_site,
    get_best_versions_for_game,
    get_dotted_equivalent_for_plain,
    get_nas_version,
    get_or_create_version_site_by_base_url,
    get_trackers_for_game,
    get_unattempted_new_games_for_site,
    get_version_sites,
    log_autotrack_attempt,
    remove_version_tracker,
    set_nas_version,
    set_version_equivalence,
    update_version_site,
    update_version_tracker_result,
)  # noqa: F401
from db.addons import (
    VALID_ADDON_TYPES,
    delete_addon,
    get_addons_for_game,
    mark_addon_installed,
    prune_stale_addons,
    upsert_addon,
)  # noqa: F401
from db.notifications import (
    add_notification,
    clear_all_notifications,
    dismiss_notification,
    get_notification_by_id,
    get_notifications,
    get_unread_count,
    mark_all_read,
    upsert_version_update_notification,
)  # noqa: F401
from db.game_collections import (
    add_game_to_collection,
    create_collection,
    create_collection_with_game,
    delete_collection,
    get_collection,
    get_collection_game_count,
    get_collection_ids_for_game,
    get_collections,
    get_collections_for_tile_menu,
    get_game_ids_in_collection,
    remove_game_from_collection,
    rename_collection,
    reorder_collections,
    reorder_games_in_collection,
    set_collection_game_order_locked,
)  # noqa: F401
from db.tags import (
    _normalize_tag_name,
    add_tag_to_game,
    delete_tag,
    get_all_tags,
    get_games_with_all_tags,
    get_or_create_tag,
    get_suppressed_tags,
    get_tag_by_name,
    get_tags_for_game,
    reinstate_tag,
    remove_tag_from_game,
    rename_tag,
    resolve_tag_rename,
)  # noqa: F401
from db.enrich import (
    _DETAIL_FIELDS,
    fill_metadata_gaps,
    get_games_missing_details,
    get_games_missing_protondb,
    get_games_missing_steam_details,
    get_games_missing_trailer,
    get_media_gallery,
    get_trailer,
    reset_protondb_data,
    set_media_gallery,
    set_trailer,
    update_protondb,
)  # noqa: F401
