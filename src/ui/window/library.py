"""ui.window.library — MainWindow: library loading, collections, scanning, bulk
metadata refresh and wishlist auto-match (split from main_window.py, code unchanged)."""
from collections import Counter
from core.utils import safe_get as _safe_get
import logging
from PyQt6.QtWidgets import (
    QMessageBox
)
from PyQt6.QtCore import QTimer
from core.qt_threads import keep_until_finished
import db
from storage import dbsafety
from wishlist import wishlist_store
from ui.style import COLORS
from ui.window.workers import BulkMetadataWorker
from ui.window.workers import MetadataWorker
from ui.window.workers import ProtonDBWorker
from ui.window.workers import ScanWorker
log = logging.getLogger(__name__)


class MainWindowLibraryMixin:
    """Methods of MainWindow; mixed into it."""

    # ── Library loading ───────────────────────────────────────────────────────

    def _load_library(self, reset_scroll: bool = True):
        """
        Pull tile data once for the library grid, list and sidebar.

        reset_scroll=False preserves the current scroll position — used by
        _on_game_state_changed() so a favorite/hide/bulk action from a
        tile's context menu doesn't bounce the whole grid back to the top.
        """
        games = db.get_games_for_library()

        # Counts for sidebar badges.
        # all_count excludes hidden games (they only appear in the Hidden view).
        hidden      = sum(1 for g in games if _safe_get(g, "is_hidden", 0))
        visible     = [g for g in games if not _safe_get(g, "is_hidden", 0)]
        all_count   = len(visible)
        installed   = sum(1 for g in visible if g["is_installed"])
        uninstalled = all_count - installed
        favorites   = sum(1 for g in visible if _safe_get(g, "is_favorite", 0))
        try:
            upd = db.get_game_update_ids()
            update_ids = upd["tracker"] | upd["nas"]
            update_newer = upd.get("newer", {})
        except Exception:
            log.warning("Updates Available: computing failed", exc_info=True)
            upd = None
            update_ids = set()
            update_newer = {}
        updates = sum(1 for g in visible if g["id"] in update_ids)
        missing = sum(1 for g in visible if _safe_get(g, "missing_from_nas", 0))

        categories = db.get_categories()
        visible_by_category = Counter(_safe_get(g, "category") for g in visible)
        cat_counts = {}
        for cat in categories:
            folder  = cat["folder_name"]
            display = cat["display_name"]
            count   = visible_by_category[folder]
            if count > 0:
                cat_counts[folder] = (display, count)

        self.sidebar.update_counts(all_count, installed, uninstalled,
                                   cat_counts, favorites=favorites, hidden=hidden,
                                   active_category=self.library_view.get_filter_state().category,
                                   updates=updates, missing=missing)
        self.sidebar.update_tags(db.get_all_tags())

        # If the active category was just blacklisted its sidebar row is gone —
        # drop the stale filter so the grid doesn't sit empty with no way back.
        _active_cat = self.library_view.get_filter_state().category
        if _active_cat and _active_cat not in {c["folder_name"] for c in categories}:
            self.library_view.set_filter_state(
                self.library_view.get_filter_state().with_category(None))
            self.library_view.set_page_title("All Games")

        self.library_view.load_games(games, reset_scroll=reset_scroll,
                                     update_ids=update_ids, update_newer=update_newer)
        self._refresh_collections_sidebar()
        return upd

    def _on_filter_changed(self, key: str):
        self.stack.setCurrentIndex(0)
        self.library_view.apply_filter(key)
        if key.startswith("cat:"):
            folder = key[4:]
            if not folder:
                # Category was deselected (Sidebar._on_item_clicked's toggle-off) —
                # apply_filter() already set an appropriate Library-based title.
                return
            # Set the page title to the category's display name (not the raw folder name)
            cats = db.get_categories()
            for c in cats:
                if c["folder_name"] == folder:
                    self.library_view.set_page_title(c["display_name"])
                    return
            # Fallback to folder name if display name not found
            self.library_view.set_page_title(folder)

    def _on_tag_filter_changed(self, tag_ids):
        self.stack.setCurrentIndex(0)
        self.library_view.set_filter_state(
            self.library_view.get_filter_state().with_tags(tag_ids))

    def _on_completion_filter_changed(self, value):
        self.stack.setCurrentIndex(0)
        self.library_view.set_filter_state(
            self.library_view.get_filter_state().with_completion(value))

    # ── Collections / Playlists ────────────────────────────────────────────────

    def _refresh_collections_sidebar(self):
        active = self.library_view.get_filter_state().collection
        self.sidebar.update_collections(db.get_collections(), active_collection_id=active)

    def _on_collection_selected(self, collection_id: int, name: str):
        self.stack.setCurrentIndex(0)
        self.library_view.apply_filter(f"coll:{collection_id}")
        self.library_view.set_page_title(name)
        self._refresh_collections_sidebar()

    def _on_new_collection_requested(self):
        from PyQt6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, "New Collection", "Collection name:")
        name = name.strip()
        if ok and name:
            db.create_collection(name)
            self._refresh_collections_sidebar()

    def _on_collection_rename_requested(self, collection_id: int, name: str):
        db.rename_collection(collection_id, name)
        self._refresh_collections_sidebar()
        fs = self.library_view.get_filter_state()
        if fs.collection == collection_id:
            self.library_view.set_page_title(name)

    def _on_collection_delete_requested(self, collection_id: int, name: str):
        reply = QMessageBox.question(
            self, "Delete Collection",
            f"Delete '{name}'? Games will not be removed from your library.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if reply != QMessageBox.StandardButton.Yes:
            return
        db.delete_collection(collection_id)
        fs = self.library_view.get_filter_state()
        if fs.collection == collection_id:
            self.sidebar._on_item_clicked("all")
        self._refresh_collections_sidebar()

    def _on_collection_lock_toggle_requested(self, collection_id: int):
        coll = db.get_collection(collection_id)
        if not coll:
            return
        db.set_collection_game_order_locked(
            collection_id, not coll["game_order_locked"])
        self._refresh_collections_sidebar()
        # If the library header's Lock B button is showing this same
        # collection right now, refresh it too so a lock toggled from the
        # sidebar's right-click menu is immediately reflected there as well.
        fs = self.library_view.get_filter_state()
        if fs.collection == collection_id:
            self.library_view._refresh_collection_header()

    def _on_collection_move_requested(self, collection_id: int, direction: int):
        colls = list(db.get_collections())
        ids = [c["id"] for c in colls]
        idx = ids.index(collection_id) if collection_id in ids else -1
        new_idx = idx + direction
        if idx < 0 or not (0 <= new_idx < len(ids)):
            return
        ids[idx], ids[new_idx] = ids[new_idx], ids[idx]
        db.reorder_collections(ids)
        self._refresh_collections_sidebar()

    # ── Scanning ──────────────────────────────────────────────────────────────

    def _start_scan(self, nas_path: str = "", clear_first: bool = False, *,
                    queue_if_busy=False, full=False, target=None, selected=None):
        if not nas_path:
            nas_path = db.get_setting("nas_path", "")
        if not nas_path or nas_path.strip() in ("", "/"):
            self.library_view.show_status(
                "NAS path not configured. Go to Settings → NAS Connection.")
            return

        if self._scan_worker is not None:
            # Coalesce settings changes into one follow-up on the latest path.
            # Repeated library clicks need no second scan.
            if target:
                self.library_view.show_status("A scan is already running. Try again when it finishes.")
            if queue_if_busy or full:
                self._pending_scan = (nas_path, full or bool(self._pending_scan and self._pending_scan[1]))
            return
        if full:
            db.set_setting("scan_force_full", "true")

        if clear_first:
            # No built-in caller requests this any more (a path change now
            # reconciles instead), but if one does, snapshot the DB first so
            # it is always recoverable from <config>/backups.
            dbsafety.backup_now("before_clear")
            self.library_view.show_status("Clearing library…")
            db.clear_all_games()
            self._load_library()

        # Tell the library view a scan is running → keeps refresh btn locked
        self.library_view.set_scan_running(True)
        self.library_view.show_status("Scanning NAS…")

        self._scan_worker = ScanWorker(nas_path, target, selected)
        self._scan_worker.progress.connect(self._on_scan_progress)
        self._scan_worker.finished.connect(self._on_scan_done)
        keep_until_finished(self._scan_worker)
        self._scan_worker.start()

    def _on_scan_progress(self, current: int, total: int, name: str):
        self.library_view.show_status(f"Scanning… {current}/{total} — {name}")

    def _on_scan_done(self, result: dict):
        self._scan_worker = None
        self.library_view.set_scan_running(False)
        self.nas_monitor.check_now()
        try:
            self._apply_scan_results(result)
        finally:
            if self._pending_scan:
                path, full = self._pending_scan
                self._pending_scan = None
                self._start_scan(path, full=full)

    def _apply_scan_results(self, result: dict):
        new = result.get("new", 0)
        total = result.get("total", 0)
        errors = result.get("errors", [])
        flagged = (result.get("reconcile") or {}).get("flagged", 0)
        if errors and not total:
            msg = f"Scan failed — {errors[0]}"
        else:
            msg = f"Scan complete — {total} games found"
            if new:
                msg += f", {new} new"
            if flagged:
                msg += f", {flagged} missing from NAS"
            if errors:
                msg += f", {len(errors)} error(s) — {errors[0]}"

        self.library_view.show_status(msg, timeout=8000 if errors else 4000)
        if hasattr(self.settings_view, "_last_scan_desc_lbl"):
            self.settings_view._last_scan_desc_lbl.setText(msg)
        if errors and not total:
            return

        updates = self._load_library(reset_scroll=False)
        try:
            from ui.tracking.version_edit_dialog import format_version
            nas_alerts = []
            if updates and total and not errors:
                nas_alerts = [(gid, title, format_version(nas, plat), format_version(inst, plat))
                              for gid, title, plat, nas, inst in updates["nas_alerts"]]
            corrupted = result.get("corrupted_games", [])
            if new or corrupted or nas_alerts:
                db.add_scan_notifications(new, corrupted, nas_alerts)
            # A reconciliation can also remove an unread alert via ON DELETE.
            self.library_view.refresh_notification_badge()
        except Exception:
            log.warning("Could not publish scan notifications", exc_info=True)

        # Orphaned installs whose game row only just got (re)created by this
        # scan can be adopted now.
        if target := result.get("target"):
            QTimer.singleShot(2000, lambda: self._start_metadata_fetch(target, result.get("selection")))
        else:
            QTimer.singleShot(500, self._discover_installs)
            # Recheck eligibility in case another fetch just finished.
            QTimer.singleShot(2000, self._maybe_fetch_missing_metadata)

        # Fire auto-track pass for new games, independent of the metadata chain.
        # Stored here so the pass can be deferred if a version worker is already
        # running — it will be consumed by _on_version_worker_done().
        new_game_ids = result.get("new_game_ids", [])
        if new_game_ids:
            self._pending_new_game_ids.extend(new_game_ids)
            QTimer.singleShot(1000, self._start_auto_track)
            # Wishlist — Acquired-Game Auto-Match: independent of the
            # version-tracking auto-track pass above (both are separate
            # consumers of the same new_game_ids list), staggered slightly
            # later just so the two don't pop dialogs/status text at
            # exactly the same moment.
            QTimer.singleShot(
                1500, lambda ids=list(new_game_ids): self._check_wishlist_matches(ids))

    def cancel_metadata(self):
        for worker in (self._meta_worker, self._bulk_meta_worker):
            if worker and worker.isRunning():
                worker.cancelled = True
                worker.requestInterruption()
        self.settings_view.meta_status_lbl.setText("Stopping after the current game…")
        self.library_view.show_status("Stopping after the current game…")

    def _metadata_busy(self, busy):
        self.settings_view.stop_fetch.setVisible(busy)
        self.settings_view.fetch_meta_btn.setEnabled(not busy)
        self.library_view.cancel_fetch.setVisible(busy)

    def _start_metadata_fetch(self, target=None, selected=None):
        if self._meta_worker and self._meta_worker.isRunning():
            return
        if self._bulk_meta_worker and self._bulk_meta_worker.isRunning():
            return
        self._metadata_busy(True)
        self._meta_worker = MetadataWorker()
        self._meta_worker.target = target
        self._meta_worker.selected = selected
        self._meta_worker.progress.connect(self._on_meta_progress)
        self._meta_worker.game_updated.connect(self._on_game_metadata_updated)
        self._meta_worker.finished.connect(self._on_meta_done)
        keep_until_finished(self._meta_worker)
        self._meta_worker.start()

    def _on_game_metadata_updated(self, game_id: int):
        """Called after each individual game's metadata is saved.
        Updates the tile's cover art immediately without a full library reload."""
        self.library_view.refresh_tile(game_id)

    def _on_meta_progress(self, current: int, total: int, name: str):
        self.library_view.show_status(f"Fetching metadata… {current}/{total} — {name}")

    def _on_meta_done(self, count: int):
        worker, self._meta_worker = self._meta_worker, None
        self.metadata_report = (getattr(worker, "results", []), getattr(worker, "rematch", False))
        log.info("Metadata fetch complete: %d games updated", count)
        self._load_library(reset_scroll=False)
        self.library_view.refresh_notification_badge()
        if count:
            self.library_view.show_status(
                f"✓ Metadata updated for {count} game(s)", timeout=5000)
        else:
            self.library_view.show_status(
                "Metadata fetch complete — no new data found", timeout=4000)
        try:
            if hasattr(self.settings_view, "fetch_meta_btn"):
                self.settings_view.fetch_meta_btn.setEnabled(True)
                self.settings_view.fetch_meta_btn.setText("Fetch Now")
                self.settings_view.meta_status_lbl.setText(
                    f"✓ Done — {count} game(s) updated")
                self.settings_view.meta_status_lbl.setStyleSheet("color: #4ade80;")
        except Exception:
            log.debug("_on_meta_done: ignored error", exc_info=True)

        self._metadata_busy(False)
        if getattr(worker, "cancelled", False):
            message = f"Stopped. Kept {count} completed updates."
            self.settings_view.meta_status_lbl.setText(message)
            self.library_view.show_status(message, timeout=5000)
            return
        # Chain ProtonDB fetch after metadata completes
        if count and not getattr(worker, "target", None) and db.get_setting("protondb_auto_fetch", "true") == "true":
            from PyQt6.QtCore import QTimer
            QTimer.singleShot(1000, self._start_protondb_fetch)

    # ── Multi-Select & Bulk Tile Actions — Refresh Metadata ──────────────────

    def _start_bulk_metadata_refresh(self, game_ids: list, rematch=False):
        if not game_ids:
            return
        if any(w and w.isRunning() for w in (self._meta_worker, self._bulk_meta_worker)):
            self.library_view.show_status(
                "A metadata refresh is already running…", timeout=3000)
            return

        self.library_view.show_status(f"Refreshing metadata for {len(game_ids)} game(s)…")
        self._metadata_busy(True)
        self._bulk_meta_worker = BulkMetadataWorker(game_ids, rematch)
        keep_until_finished(self._bulk_meta_worker)
        self._bulk_meta_worker.progress.connect(self._on_bulk_meta_progress)
        self._bulk_meta_worker.game_updated.connect(self.library_view.refresh_tile)
        self._bulk_meta_worker.finished.connect(self._on_bulk_meta_done)
        self._bulk_meta_worker.start()
        log.info("BulkMetadataWorker started for %d game(s)", len(game_ids))

    def _on_bulk_meta_progress(self, current: int, total: int, name: str):
        self.library_view.show_status(f"Refreshing metadata… {current}/{total} — {name}")

    def _on_bulk_meta_done(self, count: int):
        self._metadata_busy(False)
        worker, self._bulk_meta_worker = self._bulk_meta_worker, None
        self.metadata_report = (getattr(worker, "results", []), getattr(worker, "rematch", False))
        self.settings_view.meta_status_lbl.setText(f"{count} games updated")
        self._load_library(reset_scroll=False)
        self.library_view.refresh_notification_badge()
        if getattr(worker, "cancelled", False):
            self.library_view.show_status(f"Stopped. Kept {count} completed updates.", timeout=5000)
        elif count:
            self.library_view.show_status(
                f"✓ Metadata refreshed for {count} game(s)", timeout=4000)
        else:
            self.library_view.show_status(
                "Metadata refresh complete — no data found", timeout=4000)

    def _check_proton_due(self):
        import time
        interval = db.get_setting("proton_recheck_days", "0")
        if interval not in ("7", "30", "90", "180"):
            return
        if any(w and w.isRunning() for w in (self._meta_worker, self._bulk_meta_worker, self._proton_worker)):
            return
        last = db.get_setting("last_proton_recheck", "0")
        now = int(time.time())
        if last.isdecimal() and 0 <= now - int(last) < 86400:
            return
        db.set_setting("last_proton_recheck", str(now))
        self._start_protondb_fetch(due_days=int(interval))

    def _start_protondb_fetch(self, refresh_all=False, due_days=0):
        if self._proton_worker is not None:
            if refresh_all and not self._proton_worker.refresh_all:
                self._proton_refresh_pending = True
                self.settings_view.pdb_status_lbl.setText("Queued after the current ProtonDB fetch…")
            return
        self.library_view.show_status("Fetching ProtonDB compatibility data…")
        worker = ProtonDBWorker(refresh_all=refresh_all, due_days=due_days)
        self._proton_worker = worker
        worker.progress.connect(self._on_proton_progress)
        if refresh_all:
            worker.progress.connect(self.settings_view.pdb_status_lbl.setText)
        worker.finished.connect(self._on_proton_done)
        keep_until_finished(worker)
        worker.start()

    def _on_proton_progress(self, message: str):
        self.library_view.show_status(message)

    def _on_proton_done(self, count: int):
        worker, self._proton_worker = self._proton_worker, None
        if worker.failure:
            msg = f"ProtonDB refresh failed — {worker.failure}"
        elif worker.total:
            msg = f"ProtonDB — {count} of {worker.total} game(s) updated"
            if count < worker.total:
                msg += ". Kept previous data for unsuccessful lookups."
        else:
            msg = "ProtonDB — no eligible games to refresh"
        self.library_view.show_status(msg, timeout=5000)
        if worker.refresh_all:
            self.settings_view._on_pdb_refresh_done(msg, bool(worker.failure or count < worker.total))
        if count and self.detail_view.isVisible() and self.detail_view._game_id:
            self.detail_view.refresh_proton_notice()
        if getattr(self, "_proton_refresh_pending", False):
            self._proton_refresh_pending = False
            self._start_protondb_fetch(refresh_all=True)

    def _on_install_finished(self, game_id: int):
        from library import library_tools
        if (game := db.get_game(game_id)) and game["is_installed"]:
            library_tools.dismiss(game_id)
        self._load_library()

    def _on_game_state_changed(self, game_id: int):
        """
        Called when a tile context menu changes favorite or hidden state
        (or a bulk action runs across a multi-selection). Reloads library
        data and sidebar counts in place, WITHOUT resetting scroll — a
        hidden/unfavorited game just vanishes from the grid and the games
        after it shift up to fill the gap, instead of bouncing the whole
        view back to the top.
        """
        self._load_library(reset_scroll=False)

    def _on_notification_navigate(self, type_: str, game_id):
        """
        Notifications dropdown panel — a row was clicked. Dispatch per type,
        per spec:
          version_update      → Updates Available filter.
          scan_summary         → Recently Added filter (spec allows this
                                 since the filter already exists in this app).
          app_update            → Settings → About (AppImage Self-Update Check).
          protondb_change / save_backup_failed / corrupted_archive
                                → game detail page for game_id.
        Routes through Sidebar._on_item_clicked() rather than calling
        library_view.apply_filter() directly, so the sidebar's own active-item
        highlighting stays in sync with wherever this navigation lands.
        """
        if type_ in ("version_update", "scan_summary"):
            key = "updates" if type_ == "version_update" else "recent"
            self.stack.setCurrentIndex(0)
            if not self.sidebar.items[key].active:
                self.sidebar._on_item_clicked(key)
        elif type_ == "app_update":
            self._show_settings()
            self.settings_view.show_about()
        elif type_ == "wishlist_nas_match":
            self.sidebar._on_item_clicked("wishlist")
            self._review_wishlist_matches()
        elif type_ == "wishlist_tracker_hit":
            self.sidebar._on_item_clicked("wishlist")
            self.wishlist_view.set_filter("hits")
        elif type_ in ("protondb_change", "save_backup_failed", "corrupted_archive",
                       "nas_update") and game_id is not None:
            self._show_game_detail(game_id)

    def _open_version_tracker_dialog(self, game_id: int):
        """Open the VersionTrackerDialog for a specific game."""
        from ui.tracking.version_tracker_dialog import VersionTrackerDialog
        dlg = VersionTrackerDialog(game_id, parent=self)
        dlg.versions_updated.connect(self._on_versions_updated)
        dlg.exec()

    def _on_versions_updated(self, game_id: int):
        """
        Called when VersionTrackerDialog writes new version data.
        If the game detail view is currently showing this game, reload it
        so the version rows in the info card update immediately.
        """
        self._load_library(reset_scroll=False)
        if (self.stack.currentIndex() == 1 and
                self.detail_view._game_id == game_id):
            self.detail_view.load_game(game_id)

    def _open_edit_metadata_dialog(self, game_id: int, *, choose=False):
        """Open the EditMetadataDialog for a specific game (tile context menu entry point)."""
        from ui.catalog.edit_metadata_dialog import EditMetadataDialog
        dlg = EditMetadataDialog(game_id, parent=self)
        dlg.saved.connect(self._on_metadata_saved)
        if choose:
            from PyQt6.QtCore import QTimer
            QTimer.singleShot(0, dlg._on_pick_from_steam)
        return dlg.exec()

    def _on_metadata_saved(self, game_id: int):
        """
        Called when EditMetadataDialog writes new metadata. Reloads the
        library (tiles show title/cover art/sort order) and, if the game
        detail view is currently showing this game, reloads it too — same
        pattern _on_versions_updated() above uses.
        """
        self._load_library(reset_scroll=False)
        self.library_view.refresh_notification_badge()
        if (self.stack.currentIndex() == 1 and
                self.detail_view._game_id == game_id):
            self.detail_view.load_game(game_id)

    # ── Wishlist — Acquired-Game Auto-Match ──────────────────────────────────

    def _check_wishlist_matches(self, new_game_ids: list):
        """
        Fires after every scan that found new games — matches each
        newly-scanned game's title against the wishlist (see
        wishlist_store.find_acquired_matches(), which is word-based and
        deliberately strict), queues the un-ignored matches and announces
        them however Settings → NAS → Wishlist says (pop-up / banner / bell).
        No-ops immediately if the wishlist isn't configured.
        """
        if not wishlist_store.is_configured() or not new_game_ids:
            return
        from wishlist import wishlist_matches
        try:
            wanted = set(new_game_ids)
            games = [g for g in db.get_all_games() if g["id"] in wanted]
            new = wishlist_matches.add_pending(wishlist_matches.find_for_games(games))
        except Exception as e:
            log.warning("Wishlist: acquired-match check failed: %s", e)
            return
        self._announce_wishlist_matches(new)

    def _announce_wishlist_matches(self, new: list, force_popup: bool = False):
        """Tell the user about newly queued matches on each enabled channel.
        force_popup: the user asked (Check NAS / Review), so show the dialog
        whatever the pop-up setting says."""
        from wishlist import wishlist_matches
        if new and wishlist_matches.channel_on("bell"):
            wishlist_matches.notify_bell(len(new))
            try:
                self.library_view.refresh_notification_badge()
            except Exception:
                pass
        self.wishlist_view.update_match_banner()
        if new and (force_popup or wishlist_matches.channel_on("popup")):
            self._review_wishlist_matches(new)

    def _review_wishlist_matches(self, matches: list = None):
        """The side-by-side dialog for each match (default: everything
        queued). Bell row, Wishlist banner and Check NAS all end up here."""
        from wishlist import wishlist_matches
        from ui.wishlist.wishlist_match_dialog import WishlistMatchDialog
        if matches is None:
            matches = wishlist_matches.get_pending()
        if not matches or getattr(self, "_match_dialog_open", False):
            return
        self._match_dialog_open = True
        changed = [False]

        def _decided(match, action):
            try:
                if action == "remove":
                    wishlist_matches.remove_from_wishlist(match)
                    changed[0] = True
                elif action == "ignore":
                    wishlist_matches.ignore(match)
                else:
                    wishlist_matches.resolve(match)   # Check NAS finds it again
            except Exception:
                log.warning("Wishlist: acting on a match failed", exc_info=True)
        try:
            dlg = WishlistMatchDialog(matches, parent=self)
            dlg.decided.connect(_decided)
            dlg.exec()
        finally:
            self._match_dialog_open = False
        if not wishlist_matches.get_pending():
            wishlist_matches.clear_notification()
            try:
                self.library_view.refresh_notification_badge()
            except Exception:
                pass
        self.wishlist_view.update_match_banner()
        if changed[0]:
            self._refresh_wishlist_sidebar()
            if self.stack.currentIndex() == 3:
                self.wishlist_view.refresh()

    def _recheck_wishlist_on_nas(self):
        """Wishlist page → Check NAS: match the whole library, then review."""
        from wishlist import wishlist_matches
        try:
            found, new = wishlist_matches.recheck_library()
        except Exception as e:
            log.warning("Wishlist: NAS recheck failed: %s", e)
            QMessageBox.warning(self, "Check NAS", f"Couldn't check: {e}")
            return
        pending = wishlist_matches.get_pending()
        if not pending:
            QMessageBox.information(
                self, "Check NAS",
                "None of your wishlist items match a game in your library.")
            self.wishlist_view.update_match_banner()
            return
        if new and wishlist_matches.channel_on("bell"):
            wishlist_matches.notify_bell(len(new))
        self.wishlist_view.update_match_banner()
        self._review_wishlist_matches(pending)
