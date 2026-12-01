"""ui.mw_workers — MainWindow's background QThread workers (scan, metadata,
ProtonDB, update check) (split from main_window.py, code unchanged)."""
import logging
import time
from PyQt6.QtCore import QThread, pyqtSignal
import db
import scan_reconcile
import metadata as meta_mod
import protondb as protondb_mod
import update_check
log = logging.getLogger(__name__)


# ── Background workers ────────────────────────────────────────────────────────

class ScanWorker(QThread):
    progress     = pyqtSignal(int, int, str)
    finished     = pyqtSignal(dict)

    def __init__(self, nas_path: str):
        super().__init__()
        self.nas_path = nas_path

    def run(self):
        import time
        log.info("[PHASE] ScanWorker.run() — %s", self.nas_path)
        t0 = time.monotonic()
        # scan_and_reconcile never clears anything: it upserts what it finds,
        # then flags games whose NAS folder is gone (and un-flags returned ones).
        result = scan_reconcile.scan_and_reconcile(
            self.nas_path,
            progress_callback=lambda cur, tot, name: self.progress.emit(cur, tot, name)
        )
        log.info("[SCAN WORKER] Finished in %.1f s — %s",
                 time.monotonic() - t0, result)
        self.finished.emit(result)


class MetadataWorker(QThread):
    progress     = pyqtSignal(int, int, str)
    finished     = pyqtSignal(int)
    game_updated = pyqtSignal(int)   # game_id — emitted after each game's metadata saved

    def run(self):
        import time
        log.info("[PHASE] MetadataWorker.run()")
        t0 = time.monotonic()
        count = meta_mod.fetch_all_missing(
            progress_callback=lambda cur, tot, name: self.progress.emit(cur, tot, name),
            game_done_callback=lambda gid: self.game_updated.emit(gid),
        )
        log.info("[META WORKER] Finished in %.1f s — %d games updated",
                 time.monotonic() - t0, count)
        self.finished.emit(count)


class BulkMetadataWorker(QThread):
    """
    Multi-Select & Bulk Tile Actions — "Refresh Metadata" on a specific set
    of selected games. Unlike MetadataWorker above (which only ever
    processes games MISSING metadata, via meta_mod.fetch_all_missing()),
    this always re-fetches every game it's given, selected or not — the
    whole point of choosing this action is "these already have data, but
    I want it refreshed."
    """
    progress     = pyqtSignal(int, int, str)
    finished     = pyqtSignal(int)
    game_updated = pyqtSignal(int)   # game_id — emitted after each game's metadata saved

    def __init__(self, game_ids: list):
        super().__init__()
        self._game_ids = list(game_ids)

    def run(self):
        sgdb_key    = db.get_setting("sgdb_api_key", "")
        igdb_id_key = db.get_setting("igdb_client_id", "")
        igdb_secret = db.get_setting("igdb_client_secret", "")
        style_pref  = db.get_setting("sgdb_art_style", "alternate")

        if not sgdb_key:
            log.info("[BULK METADATA] No SGDB API key — skipping")
            self.finished.emit(0)
            return

        total = len(self._game_ids)
        count = 0
        log.info("[BULK METADATA] Starting refresh for %d selected game(s)", total)

        for i, game_id in enumerate(self._game_ids):
            game = db.get_game(game_id)
            display = (game["title"] or game["display_name"] or game["folder_name"]) \
                      if game else f"game_{game_id}"
            self.progress.emit(i + 1, total, display)
            try:
                ok = meta_mod.fetch_metadata_for_game(
                    game_id, sgdb_key, igdb_id_key, igdb_secret, style_pref)
                if ok:
                    count += 1
                    self.game_updated.emit(game_id)
            except Exception as e:
                log.error("[BULK METADATA] %s failed: %s", display, e)
            # Same rate-limit spirit as MetadataWorker's underlying
            # fetch_all_missing() — be polite to APIs between requests.
            time.sleep(0.4)

        log.info("[BULK METADATA] Complete: %d/%d succeeded", count, total)
        self.finished.emit(count)


class ProtonDBWorker(QThread):
    progress = pyqtSignal(str)
    finished = pyqtSignal(int)   # count updated
    # Notifications — protondb_change: emitted whenever a game's tier after
    # this fetch differs from what it was immediately before. Old tier is
    # captured per-game right before its own fetch_and_store() call, so this
    # correctly reflects real transitions rather than "None → Gold" for a
    # game that simply never had data before (this worker only processes
    # games from get_games_missing_protondb(), so in practice a genuine
    # transition here is rare — the manual "Refresh ProtonDB Data" flow in
    # settings_view.py is where real tier changes are actually observed —
    # but the comparison is correct either way and costs nothing extra).
    tier_changed = pyqtSignal(int, str, str)   # game_id, old_tier, new_tier

    def run(self):
        import time as _time
        import db as _db

        # Fetch counts.json once, then process all games in a batch.
        # counts.json is a global file — one fetch gives the salt values
        # used to compute internal hashes for all games.
        games = _db.get_games_missing_protondb()
        if not games:
            self.finished.emit(0)
            return

        game_ids = [g["id"] for g in games]
        self.progress.emit(
            f"Fetching ProtonDB data for {len(game_ids)} games…")

        # Fetch counts once for the whole batch
        counts = protondb_mod.fetch_counts()
        if not counts:
            self.progress.emit(
                "⚠ Could not fetch ProtonDB counts.json — "
                "will use cached hashes only")

        count = 0
        for i, game in enumerate(games):
            self.progress.emit(
                f"Fetching ProtonDB data… {i+1}/{len(game_ids)} — "
                f"{game['display_name'] or ''}")
            old_tier = None
            try:
                old_tier = game["protondb_tier"]
            except (IndexError, KeyError):
                pass
            result = protondb_mod.fetch_and_store(game["id"], counts=counts)
            if result:
                count += 1
                new_tier = result.get("tier")
                if old_tier and new_tier and old_tier != new_tier:
                    self.tier_changed.emit(game["id"], old_tier, new_tier)
            _time.sleep(0.05)
        self.finished.emit(count)


class UpdateCheckWorker(QThread):
    """
    Silent background check against GitHub on every launch — see
    AppImage Self-Update Check. Runs update_check.fetch_latest_release() off
    the UI thread and hands the raw result (or None on any failure) back to
    MainWindow._on_update_check_done(), which decides what to do with it.
    Deliberately has no progress signal — this is a single fire-and-forget
    network call, not a multi-step operation.
    """
    finished = pyqtSignal(object)   # dict | None — see update_check.fetch_latest_release()

    def run(self):
        self.finished.emit(update_check.fetch_latest_release())
