"""ui.mw_updates — MainWindow: version-tracker checks and the AppImage self-update
check (split from main_window.py, code unchanged)."""
from utils import utcnow as _utcnow
import logging
import db
import version_checker as vc_mod
import version_check
import update_check
from ui.mw_workers import UpdateCheckWorker
log = logging.getLogger(__name__)


class MainWindowUpdatesMixin:
    """Methods of MainWindow; mixed into it."""

        # "Not This Time" — no-op, will be offered again next scan.

    # ── Version checking ──────────────────────────────────────────────────────

    def _version_worker_busy(self) -> bool:
        """Return True if any version worker is currently running."""
        return self._version_worker_running

    def _on_version_worker_done(self, found: int, checked: int, errors: int):
        """
        Shared completion handler for all three version workers.
        Clears the running guard, shows a status message, re-arms the timer,
        and consumes any pending auto-track pass that was deferred.
        """
        # Notifications — version_update: per spec, this fires specifically
        # after VersionCheckWorker (the recurring/manual "Check All Now"
        # pass over every existing tracker), not the auto-track or backfill
        # workers — those only ever create NEW trackers, they don't
        # re-confirm whether an already-tracked game now has a newer
        # version than what's on the NAS. Checked before the shared
        # cleanup below clears self._version_worker.
        if isinstance(self._version_worker, vc_mod.VersionCheckWorker):
            try:
                game_ids = self._compute_games_with_version_updates()
                db.upsert_version_update_notification(game_ids)
                self.library_view.refresh_notification_badge()
            except Exception as e:
                log.warning("Notifications: version_update check failed: %s", e)

        self._version_worker_running = False
        self._version_worker = None

        if checked > 0:
            msg = f"✓ Version check done — {found} updated"
            if errors:
                msg += f", {errors} error(s)"
            self.library_view.show_status(msg, timeout=4000)

        # Notify settings page if it's watching
        try:
            if hasattr(self.settings_view, "_on_version_check_done"):
                self.settings_view._on_version_check_done(found, checked, errors)
        except Exception:
            log.debug("_on_version_worker_done: ignored error", exc_info=True)

        # Re-arm recurring timer for the next cycle
        self._arm_version_check_timer()

        # Run any deferred auto-track pass now that the worker slot is free
        if self._pending_new_game_ids:
            ids = self._pending_new_game_ids
            self._pending_new_game_ids = []
            self._start_auto_track(ids)

    def _compute_games_with_version_updates(self) -> list:
        """
        Notifications — version_update: "tracker_version > nas_version for
        any game." Compares each tracked game's best-known tracker version
        (db.get_best_versions_for_game — the highest value across all of
        that game's trackers) against the base game's own NAS-detected
        version (db.get_nas_version), per format bucket (dotted/plain/date
        are never compared cross-bucket — same rule version_check.py and
        db.py already follow everywhere else). A game only counts if both
        sides have a value in the SAME bucket to compare — an unknown NAS
        version isn't treated as "behind".
        Returns a sorted list of game_ids with a genuine update available.
        """
        game_ids = set()
        try:
            tracked_game_ids = {t["game_id"] for t in db.get_all_trackers()}
        except Exception:
            return []
        for game_id in tracked_game_ids:
            try:
                best = db.get_best_versions_for_game(game_id)
                nas  = db.get_nas_version(game_id)
                if best.get("dotted") and nas.get("dotted") and \
                        version_check.sort_key(best["dotted"]) > version_check.sort_key(nas["dotted"]):
                    game_ids.add(game_id)
                    continue
                if best.get("plain") and nas.get("plain") and \
                        version_check.sort_key(best["plain"]) > version_check.sort_key(nas["plain"]):
                    game_ids.add(game_id)
                    continue
                if best.get("date") and nas.get("date") and \
                        version_check.date_sort_key(best["date"]) > version_check.date_sort_key(nas["date"]):
                    game_ids.add(game_id)
                    continue
            except Exception:
                continue
        return sorted(game_ids)

    def _start_auto_track(self, game_ids: list = None):
        """
        Start the auto-track pass for new games.
        If game_ids is None, consumes self._pending_new_game_ids.
        No-ops if a version worker is already running (stores ids for later).
        """
        if game_ids is None:
            game_ids = self._pending_new_game_ids
            self._pending_new_game_ids = []

        if not game_ids:
            return

        if self._version_worker_busy():
            # Defer — _on_version_worker_done will consume pending ids
            self._pending_new_game_ids = game_ids
            log.debug("_start_auto_track: version worker busy, deferring %d ids",
                      len(game_ids))
            return

        self._version_worker_running = True
        worker = vc_mod.VersionAutoTrackWorker(game_ids)
        worker.progress.connect(self._on_version_progress)
        worker.finished.connect(self._on_version_worker_done)
        worker.finished.connect(lambda f, c, e: worker.deleteLater())
        self._version_worker = worker
        worker.start()
        log.info("VersionAutoTrackWorker started for %d new games", len(game_ids))

    def _start_version_check(self, manual: bool = False):
        """
        Start the recurring background recheck (or manual Check All Now).
        No-ops if a version worker is already running.
        """
        if self._version_worker_busy():
            if manual:
                self.library_view.show_status(
                    "Version check already running…", timeout=3000)
            return

        self._version_worker_running = True
        self.library_view.show_status("Checking for version updates…")
        worker = vc_mod.VersionCheckWorker()
        worker.progress.connect(self._on_version_progress)
        worker.finished.connect(self._on_version_worker_done)
        worker.finished.connect(lambda f, c, e: worker.deleteLater())
        self._version_worker = worker
        worker.start()
        log.info("VersionCheckWorker started (manual=%s)", manual)

    def start_version_backfill(self, site_id: int):
        """
        Start a backfill pass for a specific site.
        Called from Settings → Version Tracking's Backfill button.
        No-ops if a version worker is already running.
        """
        if self._version_worker_busy():
            self.library_view.show_status(
                "Version check already running…", timeout=3000)
            return

        self._version_worker_running = True
        self.library_view.show_status("Running version backfill…")
        worker = vc_mod.VersionBackfillWorker(site_id)
        worker.progress.connect(self._on_version_progress)
        worker.finished.connect(self._on_version_worker_done)
        worker.finished.connect(lambda f, c, e: worker.deleteLater())
        self._version_worker = worker
        worker.start()
        log.info("VersionBackfillWorker started for site_id=%d", site_id)

    def _on_version_progress(self, current: int, total: int, message: str):
        self.library_view.show_status(f"{message}  ({current}/{total})")

    def _arm_version_check_timer(self):
        """
        Compute remaining time until next check and arm the one-shot timer.
        Called on startup and after every completed check.
        """
        self._version_check_timer.stop()
        delay_ms = vc_mod.get_next_check_delay_ms()
        if delay_ms is None:
            log.debug("Version check auto disabled — timer not armed")
            return
        log.info("Version check timer armed: %.1f minutes",
                 delay_ms / 60000)
        self._version_check_timer.start(delay_ms)

    def _on_version_check_timer(self):
        """Fired by the recurring timer — start a background recheck."""
        log.info("Version check timer fired")
        self._start_version_check(manual=False)

    # ── AppImage Self-Update Check ────────────────────────────────────────────

    def _start_update_check(self):
        """
        Silent background check against GitHub, run on every launch. Never
        blocks startup (it's a QThread) and never surfaces anything on
        failure — a failed check just does nothing, per spec.
        """
        worker = UpdateCheckWorker()
        worker.finished.connect(self._on_update_check_done)
        worker.finished.connect(lambda _r: worker.deleteLater())
        self._update_check_worker = worker
        worker.start()

    def _on_update_check_done(self, release):
        """
        Shared completion handler for the silent launch check. Records the
        result in settings either way (so Settings → About can show it
        without forcing a fresh check), and — only when a newer version
        exists and its version hasn't been explicitly dismissed before —
        fires the app_update notification. Manual checks from Settings →
        About do NOT go through this method; see SettingsView._on_manual_check_done,
        which always shows the result and never touches skipped_app_version.
        """
        if release is None:
            return  # failed check — do nothing silently, per spec

        db.set_setting("update_check_last_at", _utcnow().isoformat())
        current_version = self.settings_view.APP_VERSION

        if update_check.is_update_available(current_version, release["tag"]):
            db.set_setting("update_available_tag", release["tag"])
            db.set_setting("update_available_date", release["release_date"])
            db.set_setting("update_available_url", release.get("download_url") or "")

            version = update_check.normalize_tag(release["tag"])
            skipped = db.get_setting("skipped_app_version", "")
            if version != skipped:
                message = f"VaultPlay v{version} is available"
                if release["release_date"]:
                    message += f" (released {release['release_date']})"
                message += ". Click to view in Settings → About."
                db.add_notification(
                    "app_update", f"Update Available: v{version}", message,
                    game_id=None, dedup=True)
                self.library_view.refresh_notification_badge()
        else:
            # Current build is up to date — clear any stale "update available"
            # settings left over from a previous check (e.g. before this
            # exact build was installed via a self-update).
            db.set_setting("update_available_tag", "")
            db.set_setting("update_available_date", "")
            db.set_setting("update_available_url", "")

        # If Settings → About happens to be open (or gets opened later),
        # let it reflect what this check just found without re-checking.
        try:
            if hasattr(self.settings_view, "_on_update_check_result"):
                self.settings_view._on_update_check_result(release, current_version)
        except Exception as e:
            log.debug("Settings About page refresh after update check failed: %s", e)
