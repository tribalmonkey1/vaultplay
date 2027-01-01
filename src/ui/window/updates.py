"""ui.window.updates — MainWindow: version-tracker checks and the AppImage self-update
check (split from main_window.py, code unchanged)."""
from core.utils import utcnow as _utcnow
from core.qt_threads import keep_until_finished
import logging
import db
from tracking import version_checker as vc_mod
from core import update_check
from ui.window.workers import UpdateCheckWorker
log = logging.getLogger(__name__)


class MainWindowUpdatesMixin:
    """Methods of MainWindow; mixed into it."""

    # ── Version checking ──────────────────────────────────────────────────────

    def _version_worker_busy(self) -> bool:
        """Return True if any version worker is currently running."""
        return self._version_worker_running

    def _on_version_worker_done(self, found: int, checked: int, errors: int):
        """Finish this pass before consuming any deferred manual or scan work."""
        worker, self._version_worker = self._version_worker, None
        self._version_worker_running = False
        check = isinstance(worker, vc_mod.VersionCheckWorker)
        try:
            # A failed comparison must not reset the last notified set to empty.
            updates = self._load_library(reset_scroll=False) if checked else None
            if check and not worker.failure:
                if not checked:
                    updates = db.get_game_update_ids()
                if updates is not None:
                    db.upsert_version_update_notification(updates["tracker_alerts"])
                    self.library_view.refresh_notification_badge()
        except Exception:
            log.warning("Could not refresh tracker results", exc_info=True)

        if worker.failure:
            msg = f"Version check failed — {worker.failure}"
        elif errors:
            msg = f"Version check — {checked} checked, {errors} error(s)"
        elif checked:
            msg = f"Version check — {checked} checked, {found} matched"
        else:
            msg = "Version check complete — no games to check"
        if check or checked or errors or isinstance(worker, vc_mod.VersionBackfillWorker):
            self.library_view.show_status(msg, timeout=5000)

        if getattr(self, "_manual_check_pending", False):
            self._manual_check_pending = False
            self._start_version_check(manual=True, rss=worker.rss)
            return

        try:
            if hasattr(self.settings_view, "_on_version_check_done"):
                if check:
                    self.settings_view._on_version_check_done(found, checked, errors, worker.failure)
                else:
                    self.settings_view._refresh_site_counts()
                    self.settings_view._refresh_rss_status()
        except Exception:
            log.warning("Could not refresh version settings", exc_info=True)

        if worker.failure and check:
            # A failure before the last-run timestamp is saved leaves the
            # regular timer overdue. Avoid an immediate, unbounded retry loop.
            self._arm_version_check_timer(minimum_ms=300_000)
        else:
            self._arm_version_check_timer()
        if self._pending_new_game_ids:
            self._start_auto_track()
        else:
            from PyQt6.QtCore import QTimer
            QTimer.singleShot(0, lambda rss=worker.rss: self._start_wishlist_tracking(rss=rss))

    # ── Wishlist tracker checks ──────────────────────────────────────────────

    def _start_wishlist_tracking(self, item_ids=None, *, rss=None):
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
                from wishlist import wishlist_enrich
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
        # A chained or concurrent wishlist pass uses the same parsed feed.
        worker.rss = rss or getattr(self._version_worker, "rss", worker.rss)
        worker.progress.connect(lambda i, n, msg: self.library_view.show_status(msg))
        worker.finished.connect(self._on_wishlist_track_done)
        keep_until_finished(worker)   # deleted once run() has really returned
        self._wishlist_worker = worker
        if hasattr(self, "wishlist_view"):
            self.wishlist_view.set_busy(True, "trackers")
        worker.start()
        log.info("WishlistTrackWorker started for %d item(s)", len(items))

    def _on_wishlist_track_done(self, found: int, checked: int, errors: int):
        worker, self._wishlist_worker = self._wishlist_worker, None
        if hasattr(self, "wishlist_view"):
            self.wishlist_view.set_busy(False, "trackers")
        settings = getattr(self, "settings_view", None)
        if hasattr(settings, "_refresh_rss_status"):
            settings._refresh_rss_status()
        self._announce_wishlist_hits()
        if worker.failure:
            self.library_view.show_status(f"Wishlist check failed — {worker.failure}", timeout=5000)
        elif errors:
            self.library_view.show_status(
                f"Wishlist trackers — {checked} checked, {found} new hit(s), {errors} error(s)",
                timeout=5000)
        elif checked:
            self.library_view.show_status(
                f"✓ Wishlist trackers checked — {found} new hit(s)", timeout=4000)
        pending = getattr(self, "_wishlist_track_pending", [])
        if pending:
            self._wishlist_track_pending = []
            self._start_wishlist_tracking(pending, rss=worker.rss)

    def _on_wishlist_meta_done(self, updated: int, looked: int, was_refresh: bool):
        """A wishlist metadata run ended: say so in the progress strip (only
        if it showed progress — a quiet scheduled run with nothing due says
        nothing)."""
        if looked:
            self.library_view.show_status(
                f"✓ Wishlist metadata {'refreshed' if was_refresh else 'checked'} — "
                f"{updated} of {looked} game{'s' if looked != 1 else ''} updated", timeout=4000)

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
        from wishlist import wishlist_store
        from wishlist import wishlist_tracking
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

    def _run_version_worker(self, worker):
        self._version_worker_running = True
        wishlist = getattr(self, "_wishlist_worker", None)
        if wishlist is not None:
            worker.rss = wishlist.rss
        worker.progress.connect(self._on_version_progress)
        worker.finished.connect(self._on_version_worker_done)
        keep_until_finished(worker)   # deleted once run() has really returned
        self._version_worker = worker
        worker.start()

    def _start_auto_track(self, game_ids: list = None):
        """Keep every scan's new games until the library worker slot is free."""
        if game_ids:
            self._pending_new_game_ids.extend(game_ids)
        if self._version_worker_busy() or not self._pending_new_game_ids:
            return

        game_ids = list(dict.fromkeys(self._pending_new_game_ids))
        self._pending_new_game_ids = []
        worker = vc_mod.VersionAutoTrackWorker(game_ids)
        self._run_version_worker(worker)
        log.info("VersionAutoTrackWorker started for %d new games", len(game_ids))

    def _start_version_check(self, manual: bool = False, *, rss=None):
        """Join an active full check or queue one behind narrower work."""
        if self._version_worker_busy():
            if manual:
                active = self._version_worker
                if isinstance(active, vc_mod.VersionCheckWorker) and not active.rss_only:
                    return "Version check already running…"
                self._manual_check_pending = True
                return "Full check queued after the current task…"
            return

        self.library_view.show_status("Checking for version updates…")
        worker = vc_mod.VersionCheckWorker(rss_only=not manual and vc_mod.regular_delay_ms() != 0)
        if rss is not None:
            worker.rss = rss
        self._run_version_worker(worker)
        log.info("VersionCheckWorker started (manual=%s)", manual)
        return "Checking versions…"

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

        self.library_view.show_status("Running version backfill…")
        worker = vc_mod.VersionBackfillWorker(site_id)
        self._run_version_worker(worker)
        log.info("VersionBackfillWorker started for site_id=%d", site_id)
        return worker

    def _on_version_progress(self, current: int, total: int, message: str):
        self.library_view.show_status(f"{message}  ({current}/{total})")

    def _arm_version_check_timer(self, minimum_ms=0):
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
        self._version_check_timer.start(max(minimum_ms, delay_ms))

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
            message = f"VaultPlay v{version} is available"
            if release["release_date"]:
                message += f" (released {release['release_date']})"
            message += ". Click to view in Settings → About."
            db.sync_app_update_notification(version, message)
        else:
            # Current build is up to date — clear any stale "update available"
            # settings left over from a previous check (e.g. before this
            # exact build was installed via a self-update).
            db.set_setting("update_available_tag", "")
            db.set_setting("update_available_date", "")
            db.set_setting("update_available_url", "")
            db.sync_app_update_notification()
        self.library_view.refresh_notification_badge()

        # If Settings → About happens to be open (or gets opened later),
        # let it reflect what this check just found without re-checking.
        try:
            if hasattr(self.settings_view, "_on_update_check_result"):
                self.settings_view._on_update_check_result(release, current_version)
        except Exception as e:
            log.debug("Settings About page refresh after update check failed: %s", e)
