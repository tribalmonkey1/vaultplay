"""
redists.py — Redistributable data management for VaultPlay

Manages ~/.config/vaultplay/redists.json — a per-game map of
Steam App ID → winetricks verbs, built from SteamCMD depot data.

SteamCMD is optional. If not installed, the file can be imported
from another machine that has it.

Public API:
    get_redists_path()            → Path to redists.json
    load_redists()                → {app_id_str: [verbs]}
    lookup(steam_app_id)          → list[str] | None
    refresh_single_game(app_id)   → list[str] | None  (one game, writes immediately)
    refresh_missing(progress_cb)  → int  (games updated)
    refresh_all(progress_cb)      → int  (games updated)
    export_redists(dest_path)     → bool
    import_redists(src_path)      → (added, updated)
    get_stats()                   → dict
    is_steamcmd_available()       → bool
    estimate_refresh_seconds(n)   → int

Single-game vs. batch:
    refresh_single_game() is the one place that actually queries SteamCMD for
    a Steam App ID and writes the result into redists.json. Both the batch
    loop (_run_refresh, used by refresh_missing/refresh_all) and any external
    single-game caller (e.g. Edit Metadata's "Steam App ID changed" re-fetch)
    go through it, so there's a single source of truth for "check one game
    and store the result" instead of duplicating that logic per caller.
"""


import json
import logging
import shutil
import threading
import time
from pathlib import Path
from typing import Optional, Callable

import db
from storage import network_cache
from install.redist_depots import query_steamcmd, KNOWN_REDIST_DEPOTS

DEPOT_VERBS = frozenset(v for values in KNOWN_REDIST_DEPOTS.values() for v in values)


def _shared_depots(record):
    if record.data:
        verbs = record.data.get("depots")
        if isinstance(verbs, list) and all(isinstance(v, str) and v in DEPOT_VERBS for v in verbs):
            return verbs
    return None


log = logging.getLogger(__name__)

# Seconds per game measured from a real 649-game SteamCMD run (~16 minutes)
_SECONDS_PER_GAME = 1.48

_write_lock = threading.Lock()


# ── Paths ─────────────────────────────────────────────────────────────────────

def get_redists_path() -> Path:
    """Return the writable redists.json path in the VaultPlay config directory."""
    return db._resolve_config_dir() / "redists.json"


# ── Load / save ───────────────────────────────────────────────────────────────

def load_redists() -> dict:
    """Load redists.json. Returns {} if not found."""
    path = get_redists_path()
    if not path.exists():
        return {}
    try:
        with open(path) as f:
            return json.load(f)
    except Exception as e:
        log.warning("redists: could not load %s: %s", path, e)
        return {}


def save_redists(data: dict):
    """Write redists.json atomically."""
    path = get_redists_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # load_redists() treats an unreadable file as {}, so `data` may be missing
    # everything that was in it. Keep the old file instead of overwriting it.
    if path.exists():
        try:
            with open(path) as f:
                json.load(f)
        except Exception as e:
            aside = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
            log.error("redists: %s is unreadable (%s) — kept as %s", path, e, aside.name)
            try:
                path.replace(aside)
            except OSError:
                pass
    tmp = path.with_suffix(".tmp")
    try:
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2, sort_keys=True)
        tmp.replace(path)
        log.debug("redists: saved %d entries to %s", len(data), path)
    except Exception as e:
        log.error("redists: save failed: %s", e)
        try:
            tmp.unlink()
        except Exception:
            log.debug("save_redists: ignored error", exc_info=True)


# ── Lookup ────────────────────────────────────────────────────────────────────

def lookup(steam_app_id: int) -> Optional[list]:
    """
    Look up redistributables for a Steam App ID.
    Returns list of verbs (may be empty = confirmed no redists),
    or None if the app ID is not in the file at all.
    """
    if network_cache.configured():
        record = network_cache.read("dependencies", int(steam_app_id))
        if (verbs := _shared_depots(record)) is not None:
            return verbs
    data = load_redists()
    key = str(steam_app_id)
    if key in data:
        return data[key]
    return None


# ── SteamCMD ──────────────────────────────────────────────────────────────────

def is_steamcmd_available() -> bool:
    return shutil.which("steamcmd") is not None


def estimate_refresh_seconds(game_count: int) -> int:
    """Estimate how long a refresh will take in seconds."""
    return int(game_count * _SECONDS_PER_GAME)


def _query_steamcmd(steam_app_id: int) -> Optional[list]:
    return query_steamcmd(steam_app_id, shutil.which("steamcmd"))


def _store_updates(updates):
    # A batch can take minutes. Merge just its changes into the latest file.
    if updates:
        with _write_lock:
            save_redists({**load_redists(), **updates})


def refresh_single_game(steam_app_id: int, title: str = "", *, _updates=None) -> Optional[list]:
    """Return [] for a confirmed empty result, None if no answer was available."""
    try:
        with network_cache.slot("dependencies", int(steam_app_id)) as record:
            if record is not None and (cached := _shared_depots(record)) is not None:
                checked = record.data.get("depot_stamp", record.stamp)
                if type(checked) is int and -300 <= time.time() - checked < network_cache.DAY:
                    return cached
            verbs = _query_steamcmd(steam_app_id)
            if record is not None and verbs is not None:
                # Stronger evidence replaces previously inferred requirements.
                if any(v not in DEPOT_VERBS for v in verbs):
                    return None
                record.write({"depots": verbs})
                return verbs
    except (OSError, ValueError):
        log.warning("Shared dependency record unavailable", exc_info=True)
        return None
    if verbs is None:
        return None
    if _updates is None:
        _store_updates({str(steam_app_id): verbs})
    else:
        _updates[str(steam_app_id)] = verbs
    log.info("redists: app %d (%s) → %s", steam_app_id, title or "?", verbs)
    return verbs


def seed_shared_depots():
    """Publish only known Steam depot verbs from existing matching library entries."""
    data = load_redists()
    if not data:
        return 0
    path = get_redists_path()
    stamp = int(path.stat().st_mtime)
    errors = 0
    for game in _get_games_for_refresh(False):
        app_id = game["steam_app_id"]
        verbs = data.get(str(app_id))
        if not isinstance(verbs, list) or not all(isinstance(v, str) and v in DEPOT_VERBS for v in verbs):
            continue
        try:
            with network_cache.slot("dependencies", app_id) as record:
                if record is None:
                    break
                if _shared_depots(record) is None:
                    record.write({"depots": verbs}, stamp)
        except (ValueError, OSError):
            errors += 1
            log.warning("Could not sync Steam depots for app %s", app_id, exc_info=True)
    return errors


def _get_games_for_refresh(missing_only: bool) -> list:
    """
    Return list of (game_id, title, steam_app_id) for games to refresh.
    missing_only=True: only games not yet in redists.json
    missing_only=False: all games with a steam_app_id
    """
    with db.get_connection() as conn:
        rows = conn.execute("""
            SELECT
                MIN(g.id) AS game_id,
                COALESCE(m.title, g.display_name, g.folder_name) AS title,
                m.steam_app_id
            FROM active_games g
            LEFT JOIN metadata m ON m.game_id = g.id
            LEFT JOIN categories c ON c.folder_name = g.category
            WHERE m.steam_app_id > 0 AND COALESCE(c.platform_type, 'pc') = 'pc'
            GROUP BY m.steam_app_id
            ORDER BY title COLLATE NOCASE
        """).fetchall()

    games = [dict(r) for r in rows]

    if missing_only:
        data = load_redists()
        games = [g for g in games if str(g["steam_app_id"]) not in data]
        if network_cache.configured():
            from storage.shared_library import location
            existing = network_cache.existing(location(), "dependencies", (g["steam_app_id"] for g in games))
            games = [g for g in games if g["steam_app_id"] not in existing or
                     _shared_depots(network_cache.read("dependencies", g["steam_app_id"])) is None]

    return games


def _run_refresh(games: list,
                 progress_cb: Optional[Callable] = None) -> int:
    """
    Core refresh loop — queries SteamCMD for each game and updates redists.json.
    progress_cb(current, total, title) — called before each game.
    Returns number of games successfully processed.
    """
    if not games:
        return 0

    updates = {}
    count = 0

    for i, game in enumerate(games):
        title  = game["title"]
        app_id = game["steam_app_id"]

        if progress_cb:
            try:
                progress_cb(i + 1, len(games), title)
            except Exception:
                pass

        if refresh_single_game(app_id, title, _updates=updates) is None:
            continue
        count += 1
        if len(updates) >= 10:
            _store_updates(updates)
            updates.clear()

    _store_updates(updates)
    log.info("redists: refresh complete — %d games processed", count)
    return count


def refresh_missing(progress_cb: Optional[Callable] = None) -> int:
    """
    Fetch redistributable data for all PC games not yet in redists.json.
    Returns number of games processed.
    """
    if not is_steamcmd_available():
        log.info("redists: steamcmd not available — skipping refresh")
        return 0
    games = _get_games_for_refresh(missing_only=True)
    log.info("redists: refresh_missing — %d games to process", len(games))
    return _run_refresh(games, progress_cb)


def refresh_all(progress_cb: Optional[Callable] = None) -> int:
    """
    Re-fetch redistributable data for ALL PC games with a Steam App ID.
    Overwrites existing entries.
    Returns number of games processed.
    """
    if not is_steamcmd_available():
        log.info("redists: steamcmd not available — skipping refresh")
        return 0
    games = _get_games_for_refresh(missing_only=False)
    log.info("redists: refresh_all — %d games to process", len(games))
    return _run_refresh(games, progress_cb)


# ── Export / import ───────────────────────────────────────────────────────────

def export_redists(dest_path: Path) -> bool:
    """
    Copy redists.json to dest_path.
    Returns True on success.
    """
    src = get_redists_path()
    if not src.exists():
        log.warning("redists: export — no redists.json to export")
        return False
    try:
        shutil.copy2(src, dest_path)
        log.info("redists: exported to %s", dest_path)
        return True
    except Exception as e:
        log.error("redists: export failed: %s", e)
        return False


def import_redists(src_path: Path) -> tuple:
    """
    Merge an external redists.json into the local one.
    Import wins for every entry it contains — imported data is assumed
    to be newer/more complete. Entries only in the local file are preserved.

    Returns (added, updated) counts.
    """
    try:
        with open(src_path) as f:
            incoming = json.load(f)
    except Exception as e:
        log.error("redists: import failed to read %s: %s", src_path, e)
        return 0, 0

    existing = load_redists()
    added = updated = 0

    for key, verbs in incoming.items():
        if key not in existing:
            added += 1
        elif existing[key] != verbs:
            updated += 1
        existing[key] = verbs

    save_redists(existing)
    log.info("redists: imported %s — %d added, %d updated", src_path, added, updated)
    return added, updated


# ── Stats ─────────────────────────────────────────────────────────────────────

def get_stats() -> dict:
    """
    Return stats about the current redists.json for display in settings.
    {
        'total':      int,   total entries
        'with_data':  int,   entries with at least one verb
        'empty':      int,   entries confirmed as having no redists
        'missing':    int,   PC games with steam_app_id not in file
        'path':       str,   path to the file
        'exists':     bool,
        'file_size':  int,   bytes
    }
    """
    path = get_redists_path()
    data = load_redists()

    total     = len(data)
    with_data = sum(1 for v in data.values() if v)
    empty     = total - with_data

    # Count PC games with steam_app_id not yet in the file
    try:
        missing = sum(str(g["steam_app_id"]) not in data
                      for g in _get_games_for_refresh(False))
    except Exception:
        missing = 0

    return {
        "total":     total,
        "with_data": with_data,
        "empty":     empty,
        "missing":   missing,
        "path":      str(path),
        "exists":    path.exists(),
        "file_size": path.stat().st_size if path.exists() else 0,
    }
