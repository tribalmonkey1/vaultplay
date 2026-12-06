"""ui.mw_updates — MainWindow: version-tracker checks and the AppImage self-update
check (split from main_window.py, code unchanged)."""
from utils import utcnow as _utcnow
from qt_threads import keep_until_finished
import logging
import db
import version_checker as vc_mod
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

        # New tracker results / SteamDB links can change which games have an
        # update — refresh the library so "Updates Available" is current.
        if checked > 0:
            try:
                self._load_library(reset_scroll=False)
            except Exception:
                log.debug("_on_version_worker_done: library refresh failed", exc_info=True)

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
        else:
            # then any wishlist items that came due while the slot was busy
            from PyQt6.QtCore import QTimer
            QTimer.singleShot(0, self._start_wishlist_tracking)

    # ── Wishlist tracker checks ──────────────────────────────────────────────

    def _start_wishlist_tracking(self, item_ids=None):
        """Check wishlist items that are due (out, and 2 weeks — or a month —
        since their last check, on any PC) — or, with item_ids (Refresh
        Metadata), those items now, whatever their schedule. Its own slot:
        it doesn't wait for a long library check (request_pacing spaces
        requests to each site across every worker, so running alongside is
        still gentle on the sites)."""
        if item_ids is None:
            # missing metadata / art / trailer: retried on the same schedule
            # (its own worker — it asks SteamGridDB/Steam/IGDB, not trackers)
            try:
                import wishlist_enrich
                wishlist_enrich.start()
            except Exception:
                log.warning("Wishlist metadata: couldn't start", exc_info=True)
        if getattr(self, "_wishlist_worker", None) is not None:
            if item_ids:        # after the current run
                self._wishlist_track_pending = list(
                    dict.fromkeys(getattr(self, "_wishlist_track_pending", []) + list(item_ids)))
            return
        items = (vc_mod.wishlist_items_due() if item_ids is None
                 else vc_mod.wishlist_items_now(item_ids))
        if not items:
            # still pick up hits another PC found, and let week-old "new"
            # marks expire from the sidebar
            self._announce_wishlist_hits()
            return
        worker = vc_mod.WishlistTrackWorker(items)
        worker.progress.connect(lambda i, n, msg: self.library_view.show_status(msg))
        worker.finished.connect(self._on_wishlist_track_done)
        keep_until_finished(worker)   # deleted once run() has really returned
        self._wishlist_worker = worker
        worker.start()
        log.info("WishlistTrackWorker started for %d item(s)", len(items))

    def _on_wishlist_track_done(self, found: int, checked: int, errors: int):
        self._wishlist_worker = None
        self._announce_wishlist_hits()
        if checked > 0:
            self.library_view.show_status(
                f"✓ Wishlist trackers checked — {found} new hit(s)"
                + (f", {errors} error(s)" if errors else ""), timeout=4000)
        pending = getattr(self, "_wishlist_track_pending", [])
        if pending:
            self._wishlist_track_pending = []
            self._start_wishlist_tracking(pending)

    def _on_wishlist_meta_done(self, updated: int, looked: int, was_refresh: bool):
        """A wishlist metadata run ended: say so in the progress strip (only
        if it showed progress — a quiet scheduled run with nothing due says
        nothing)."""
        if looked:
            self.library_view.show_status(
                f"✓ Wishlist metadata {'refreshed' if was_refresh else 'checked'} — "
                f"{updated} of {looked} game{'s' if looked != 1 else ''} updated", timeout=4000)
        try:
            self.wishlist_view.set_busy(False)
        except Exception:
            pass

    def _on_wishlist_item_enriched(self, item_id: str):
        """A metadata fetch saved something for a wishlist item: refresh the
        wishlist page and, if it's open, that item's page."""
        try:
            if self.stack.currentIndex() == 3:
                self.wishlist_view.refresh()
            dv = self.detail_view
            if (self.stack.currentIndex() == 1 and getattr(dv, "_mode", "") == "wishlist"
                    and dv._wishlist_item_id == item_id):
                dv.load_wishlist_item(item_id)
        except Exception:
            log.debug("refresh after wishlist metadata fetch failed", exc_info=True)

    def _announce_wishlist_hits(self):
        """This PC's bell notification for wishlist hits it hasn't shown yet
        (wherever the check ran), then the sidebar pill and the open
        wishlist page."""
        import wishlist_store
        import wishlist_tracking
        try:
            if wishlist_store.is_configured():
                if wishlist_tracking.notify_new_hits(wishlist_store.get_items()):
                    self.library_view.refresh_notification_badge()
        except Exception:
            log.warning("Wishlist tracker: notifying failed", exc_info=True)
        self._refresh_wishlist_sidebar()
        try:
            if self.stack.currentIndex() == 3:
                self.wishlist_view.refresh()
        except Exception:
            log.debug("wishlist refresh after tracker check failed", exc_info=True)

    def _compute_games_with_version_updates(self) -> list:
        """
        Notifications — version_update: games where a tracker reports a
        newer version than the NAS copy (db.get_game_update_ids, the same
        check as the Updates Available filter), excluding games in
        blacklisted categories. Sorted list of game_ids.
        """
        try:
            tracked = {t["game_id"] for t in db.get_all_trackers()}
            return sorted(db.get_game_update_ids()["tracker"] & tracked)
        except Exception:
            log.warning("version_update: computing updates failed", exc_info=True)
            return []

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
        keep_until_finished(worker)   # deleted once run() has really returned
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
        keep_until_finished(worker)   # deleted once run() has really returned
        self._version_worker = worker
        worker.start()
        log.info("VersionCheckWorker started (manual=%s)", manual)

    def start_version_backfill(self, site_id: int):
        """
        Start a backfill pass for a specific site.
        Called from Settings → Version Tracking's Backfill button.
        No-ops if a version worker is already running. Returns the worker
        started (so Settings can follow it live), or None.
        """
        if self._version_worker_busy():
            self.library_view.show_status(
                "Version check already running…", timeout=3000)
            return None

        self._version_worker_running = True
        self.library_view.show_status("Running version backfill…")
        worker = vc_mod.VersionBackfillWorker(site_id)
        worker.progress.connect(self._on_version_progress)
        worker.finished.connect(self._on_version_worker_done)
        keep_until_finished(worker)   # deleted once run() has really returned
        self._version_worker = worker
        worker.start()
        log.info("VersionBackfillWorker started for site_id=%d", site_id)
        return worker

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
        keep_until_finished(worker)   # deleted once run() has really returned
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
