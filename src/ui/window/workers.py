"""ui.window.workers — MainWindow's background QThread workers (scan, metadata,
ProtonDB, update check) (split from main_window.py, code unchanged)."""
import logging
import time
from PyQt6.QtCore import QThread, pyqtSignal
import db
from library import scan_reconcile
from catalog import metadata as meta_mod
from launch import protondb as protondb_mod
from core import update_check
log = logging.getLogger(__name__)


# ── Background workers ────────────────────────────────────────────────────────

class ScanWorker(QThread):
    progress     = pyqtSignal(int, int, str)
    finished     = pyqtSignal(dict)

    def __init__(self, nas_path: str, target=None, selected=None):
        super().__init__()
        self.nas_path = nas_path
        self.target = target
        self.selected = selected

    def run(self):
        import time
        log.info("[PHASE] ScanWorker.run() — %s", self.nas_path)
        t0 = time.monotonic()
        # scan_and_reconcile never clears anything: it upserts what it finds,
        # then flags games whose NAS folder is gone (and un-flags returned ones).
        try:
            result = scan_reconcile.scan_and_reconcile(
                self.nas_path, progress_callback=self.progress.emit,
                **({"target": self.target, "selected": self.selected} if self.target else {}))
        except Exception as exc:
            log.warning("NAS scan failed", exc_info=True)
            result = {"errors": [str(exc) or type(exc).__name__]}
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
        try:
            self.results = []
            count = meta_mod.fetch_all_missing(results=self.results,
                progress_callback=lambda cur, tot, name: self.progress.emit(cur, tot, name),
                game_done_callback=lambda gid: self.game_updated.emit(gid),
                cancelled=self.isInterruptionRequested,
                **({"target": self.target, "selected": self.selected} if getattr(self, "target", None) else {}),
            )
        except Exception:
            log.exception("Missing metadata refresh failed")
            count = 0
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

    def __init__(self, game_ids: list, rematch=False):
        super().__init__()
        self.results = []
        self.rematch = rematch
        self._game_ids = list(game_ids)

    def run(self):
        try:
            self._process()
        except Exception:
            log.exception("Bulk metadata refresh failed")
            self.finished.emit(0)

    def _process(self):
        sgdb_key    = db.get_setting("sgdb_api_key", "")
        igdb_id_key = db.get_setting("igdb_client_id", "")
        igdb_secret = db.get_setting("igdb_client_secret", "")
        style_pref  = db.get_setting("sgdb_art_style", "alternate")

        total = len(self._game_ids)
        count = 0
        log.info("[BULK METADATA] Starting refresh for %d selected game(s)", total)

        for i, game_id in enumerate(self._game_ids):
            if self.isInterruptionRequested():
                break
            game = db.get_game(game_id)
            display = (game["title"] or game["display_name"] or game["folder_name"]) \
                      if game else f"game_{game_id}"
            self.progress.emit(i + 1, total, display)
            try:
                from catalog import refresh_report
                with refresh_report.record(self.results, game_id, display) as events:
                    ok = meta_mod.fetch_metadata_for_game(
                        game_id, sgdb_key, igdb_id_key, igdb_secret, style_pref, rematch=self.rematch,
                        cancelled=self.isInterruptionRequested,
                        progress=lambda stage: self.progress.emit(i+1, total, f"{display} · {stage}"))
                    if not ok and "Protected" not in events:
                        events.add("Cancelled" if self.isInterruptionRequested() else "Unmatched")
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
    """One counts request per batch. Failed lookups leave cached data intact."""
    progress = pyqtSignal(str)
    finished = pyqtSignal(int)

    def __init__(self, refresh_all=False, due_days=0):
        super().__init__()
        self.refresh_all = refresh_all
        self.due_days = due_days
        self.total = 0
        self.failure = ""

    def run(self):
        count = 0
        try:
            if self.due_days:
                games = db.get_games_for_protondb(due_days=self.due_days,
                    installed_only=db.get_setting("proton_installed_only", "false") == "true")
            else:
                games = db.get_games_for_protondb(missing_only=not self.refresh_all)
            self.total = len(games)
            if games:
                self.progress.emit(f"Fetching ProtonDB data for {self.total} games…")
                counts = protondb_mod.fetch_counts() or {}
                for i, game in enumerate(games, 1):
                    title = game["display_name"] or game["folder_name"]
                    self.progress.emit(f"Fetching ProtonDB data… {i}/{self.total} — {title}")
                    if self.isInterruptionRequested():
                        break
                    kwargs = {"max_age": self.due_days * 86400} if self.due_days else {}
                    if protondb_mod.fetch_and_store(game["id"], counts=counts, **kwargs):
                        count += 1
                    time.sleep(0.5 if self.due_days else 0.05)
        except Exception as exc:
            log.warning("ProtonDB refresh failed", exc_info=True)
            self.failure = str(exc) or type(exc).__name__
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
