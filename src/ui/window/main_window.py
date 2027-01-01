"""
ui/window/main_window.py — VaultPlay main application window

Hosts:
  - Left sidebar (filters, NAS status)
  - Stacked content area (Library, Game Detail, Settings)
  - Background worker threads for scanning and metadata fetching
  - Refresh / scan controls
"""


import logging
from typing import Optional

from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QHBoxLayout, QVBoxLayout,
    QStackedWidget
)
from PyQt6.QtCore import QThread, QThreadPool, QTimer, pyqtSignal

import db
from launch import playtime as playtime_mod
from wishlist import wishlist_store

from ui.library.library_view import LibraryView
from ui.settings.setup_wizard import SetupWizard
from ui.detail.game_detail import GameDetailView
from ui.settings.settings_view import SettingsView
from ui.wishlist.wishlist_view import WishlistView
from ui.style import STYLESHEET
from ui.window.library import MainWindowLibraryMixin
from ui.window.updates import MainWindowUpdatesMixin
from ui.window.playtime import MainWindowPlaytimeMixin
from ui.window.controller import MainWindowControllerMixin
from ui.window.widgets import ControllerHintBar
from ui.window.workers import BulkMetadataWorker, MetadataWorker, ProtonDBWorker, ScanWorker, UpdateCheckWorker
from ui.window.sidebar import Sidebar

log = logging.getLogger(__name__)


# ── Main Window ───────────────────────────────────────────────────────────────


class MainWindow(MainWindowLibraryMixin, MainWindowUpdatesMixin, MainWindowPlaytimeMixin, MainWindowControllerMixin, QMainWindow):
    # Controller Support — emits the connected controller's name, or "" when
    # none is connected (Settings' status label binds to this).
    controller_status_changed = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        db.init_db()

        # One-time: move PC save backups under <Save Backup location>/PC/.
        self._layout_msg = ""
        try:
            from saves import save_layout
            self._layout_msg = save_layout.run_startup_migration()
        except Exception:
            log.exception("Save backup folder reorganisation failed")

        self.setWindowTitle("VaultPlay")
        self.setMinimumSize(1100, 700)
        self.resize(1280, 800)

        self.setStyleSheet(STYLESHEET)

        central = QWidget()
        self.setCentralWidget(central)
        outer_layout = QVBoxLayout(central)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        row = QWidget()
        root_layout = QHBoxLayout(row)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # Sidebar
        self.sidebar = Sidebar()
        # Live NAS indicator: background check every 10 s (ui.window.nas_monitor)
        from ui.window.nas_monitor import NasMonitor
        self.nas_monitor = NasMonitor(self)
        self.nas_monitor.status_changed.connect(self.sidebar.set_nas_status)
        self.nas_monitor.start()
        self.sidebar.filter_changed.connect(self._on_filter_changed)
        self.sidebar.settings_requested.connect(self._show_settings)
        self.sidebar.collection_selected.connect(self._on_collection_selected)
        self.sidebar.new_collection_requested.connect(self._on_new_collection_requested)
        self.sidebar.collection_rename_requested.connect(self._on_collection_rename_requested)
        self.sidebar.collection_delete_requested.connect(self._on_collection_delete_requested)
        self.sidebar.collection_lock_toggle_requested.connect(
            self._on_collection_lock_toggle_requested)
        self.sidebar.collection_move_requested.connect(self._on_collection_move_requested)
        self.sidebar.tag_filter_changed.connect(self._on_tag_filter_changed)
        self.sidebar.completion_filter_changed.connect(self._on_completion_filter_changed)
        self.sidebar.wishlist_requested.connect(self._show_wishlist)
        root_layout.addWidget(self.sidebar)

        # Content stack
        self.stack = QStackedWidget()
        root_layout.addWidget(self.stack, 1)

        outer_layout.addWidget(row, 1)

        # Controller Support — slim bottom legend, shown only while a
        # controller is connected (see _on_ctrl_connected/_on_ctrl_disconnected
        # below). Spans the full window width, so it lives in outer_layout
        # below `row` rather than inside root_layout alongside the sidebar.
        self.controller_hint_bar = ControllerHintBar()
        outer_layout.addWidget(self.controller_hint_bar)

        # Views
        self.library_view = LibraryView()
        self.library_view.add_installed_btn.clicked.connect(self.review_installs)
        self.library_view.game_selected.connect(self._show_game_detail)
        self.library_view.refresh_requested.connect(self._start_scan)
        # When a tile context menu changes favorite/hidden state, reload library
        self.library_view.game_state_changed.connect(self._on_game_state_changed)
        # When a tile context menu requests version tracking dialog
        self.library_view.track_versions_requested.connect(
            self._open_version_tracker_dialog)
        # When a tile context menu requests the Edit Metadata dialog
        self.library_view.edit_metadata_requested.connect(
            self._open_edit_metadata_dialog)
        # Notifications — dropdown panel row clicked, dispatch navigation
        self.library_view.notification_navigate_requested.connect(
            self._on_notification_navigate)
        # Collections / Playlists — membership changed from inside a tile's
        # context menu (toggle/create/remove-from-active); refresh sidebar
        # badges to match.
        self.library_view.collections_changed.connect(self._refresh_collections_sidebar)
        # Multi-Select & Bulk Tile Actions — "Refresh Metadata" bulk action.
        self.library_view.bulk_metadata_refresh_requested.connect(
            self._start_bulk_metadata_refresh)

        self.detail_view = GameDetailView()
        # Shared by both the Library and Wishlist flows (see
        # load_wishlist_item() on the detail view) — a single
        # back_requested signal, routed to whichever page it was actually
        # opened from. See _detail_return_target below and _on_detail_back().
        self.detail_view.back_requested.connect(self._on_detail_back)
        self.detail_view.install_finished.connect(self._on_install_finished)
        self.detail_view.collections_changed.connect(self._refresh_collections_sidebar)
        # Wishlist mode's Edit/Remove actions on the detail page change the
        # shared wishlist file — refresh the sidebar badge the same way
        # WishlistView.changed already does for its own add/edit/remove/reorder.
        self.detail_view.wishlist_changed.connect(self._refresh_wishlist_sidebar)

        self.settings_view = SettingsView()
        self.settings_view.back_requested.connect(self._show_library)
        self.settings_view.nas_path_changed.connect(self._on_nas_path_changed)
        self.settings_view.rescan_requested.connect(self._on_rescan_requested)
        self.settings_view.full_rescan_requested.connect(lambda path: self._start_scan(path, full=True))
        self.settings_view.reload_requested.connect(self._load_library)
        self.settings_view.bulk_metadata_refresh_requested.connect(
            lambda ids: self._start_bulk_metadata_refresh(ids, rematch=True))
        # Controller Support (Phase B) — live-updates Settings' "Detected
        # Controller" status label on connect/disconnect.
        self.controller_status_changed.connect(
            self.settings_view._on_controller_status_changed)

        self.wishlist_view = WishlistView()
        self.wishlist_view.back_requested.connect(self._show_library)
        self.wishlist_view.changed.connect(self._refresh_wishlist_sidebar)
        # Plain tile click — open the Game Detail page for this item
        # instead of the edit dialog (see ui/detail/game_detail.py's
        # load_wishlist_item() and _show_wishlist_item_detail() below).
        self.wishlist_view.item_selected.connect(self._show_wishlist_item_detail)
        # same progress strip, bell and notifications as the library pages
        self.wishlist_view.attach_library(self.library_view)
        self.wishlist_view.refresh_requested.connect(lambda: self._start_wishlist_tracking())
        # "looks like X from your wishlist" — banner's Review, header's Check NAS
        self.wishlist_view.review_matches_requested.connect(
            lambda: self._review_wishlist_matches())
        self.wishlist_view.recheck_nas_requested.connect(self._recheck_wishlist_on_nas)

        self.stack.addWidget(self.library_view)   # index 0
        self.stack.addWidget(self.detail_view)    # index 1
        self.stack.addWidget(self.settings_view)  # index 2
        self.stack.addWidget(self.wishlist_view)  # index 3

        # Controller: remember which page Settings was opened from so Start
        # (pressed again in Settings) can return there.
        self._ctrl_cur_index = 0
        self._ctrl_return_index = None
        self._ctrl_return_zone = None
        self._ctrl_bg_input = False
        self.stack.currentChanged.connect(self._on_stack_changed_ctrl)

        # Workers
        self._scan_worker:   ScanWorker    | None = None
        self._meta_worker:   MetadataWorker | None = None
        self._proton_worker: ProtonDBWorker | None = None
        self._update_check_worker: UpdateCheckWorker | None = None
        self._bulk_meta_worker: BulkMetadataWorker | None = None

        # Version tracking workers — ONE shared running guard across all four
        # entry points (auto-track, recheck, check-all-now, backfill).
        self._version_worker: QThread | None = None
        self._version_worker_running: bool   = False

        # Playtime watchers — keyed by game_id so we never double-track
        self._playtime_watchers: dict[int, playtime_mod.PlaytimeWatcher] = {}

        # Currently Playing Indicator — single "live" game tracked across
        # sidebar/tile-overlay/launch-button/Force Quit. Multiple watchers
        # can technically be running at once (each still recorded to DB
        # correctly via _playtime_watchers above), but the UI surfaces are
        # all spec'd around one game at a time — see _set_currently_playing.
        self._currently_playing_game_id: Optional[int] = None
        self._pool = QThreadPool.globalInstance()

        # Controller Support — see the "Controller Support" section at the
        # bottom of this class. _ctrl_zone: None (rings hidden, until the
        # first controller input), "sidebar", or "content".
        self.controller_watcher = None
        self._ctrl_zone: Optional[str] = None
        self._controller_name: str = ""

        # Detail page back-routing — GameDetailView is shared between the
        # Library flow (_show_game_detail) and the Wishlist flow
        # (_show_wishlist_item_detail), but only ever emits ONE
        # back_requested signal, with no notion of which flow opened it.
        # This tracks which page to return to when that fires — see
        # _on_detail_back(). Both entry points set this themselves, so it
        # only needs a safe default here.
        self._detail_return_target: str = "library"   # "library" | "wishlist"

        # Connect game_launched from detail view
        self.detail_view.game_launched.connect(self._on_game_launched)
        self.detail_view.force_quit_requested.connect(self._on_force_quit_requested)
        self.sidebar.playing_indicator.clicked.connect(self._show_game_detail)

        # Recurring version check timer (persisted across restarts)
        from PyQt6.QtCore import QTimer as _QTimer
        self._version_check_timer = _QTimer(self)
        self._version_check_timer.setSingleShot(True)
        self._version_check_timer.timeout.connect(self._on_version_check_timer)
        # Wishlist tracker checks: each item has its own 2-week clock, so
        # this only asks every few hours whether any are due (cheap)
        self._wishlist_track_timer = _QTimer(self)
        self._wishlist_track_timer.setInterval(6 * 3600 * 1000)
        self._wishlist_track_timer.timeout.connect(self._start_wishlist_tracking)
        from wishlist import wishlist_enrich
        if wishlist_enrich.hub is not None:
            wishlist_enrich.hub.item_updated.connect(self._on_wishlist_item_enriched)
            # same progress strip as a scan / version check
            wishlist_enrich.hub.progress.connect(
                lambda i, n, msg: self.library_view.show_status(msg))
            wishlist_enrich.hub.finished.connect(self._on_wishlist_meta_done)
            wishlist_enrich.hub.trackers_wanted.connect(self._start_wishlist_tracking)

        self._pending_scan = None  # follow-up path or Full Rescan requested mid-scan
        # IDs of games found in the most recent scan, for auto-track pass
        self._pending_new_game_ids: list = []

        # Controller round 2 (on-screen keyboard, letter bar, pad-aware dialogs)
        try:
            import ui.controller_ext as _cx
            _cx.install(self)
        except Exception:
            log.exception("[CONTROLLER] round-2 extensions failed to load")

        from PyQt6.QtGui import QKeySequence, QShortcut
        self.fullscreen_shortcut = QShortcut(QKeySequence("F11"), self)
        self.fullscreen_shortcut.activated.connect(lambda: self.set_controller_fullscreen(not self.isFullScreen()))
        if db.get_setting("controller_fullscreen", "false") == "true":
            _QTimer.singleShot(0, lambda: self.set_controller_fullscreen(True))

        self._scan_timer = QTimer(self)
        self._scan_timer.timeout.connect(self._background_scan)
        self._scan_due = False
        self.nas_monitor.status_changed.connect(self._scan_reconnected)

        # Show setup wizard on first run
        if db.get_setting("first_run_complete", "false") == "false":
            QTimer.singleShot(200, self._show_setup_wizard)
        else:
            self._initial_load()

    # ── Views ─────────────────────────────────────────────────────────────────

    def _show_setup_wizard(self):
        wizard = SetupWizard(self)
        wizard.setup_complete.connect(self._on_wizard_complete)
        wizard.exec()
        # Reload settings view so it reflects whatever the wizard saved
        self.settings_view.load_settings()
        self._initial_load()

    def _on_wizard_complete(self, nas_path: str):
        log.info("Setup wizard complete. NAS path: %s", nas_path)
        self.nas_monitor.check_now()
        # Never clear here: re-running the wizard on an existing library
        # must not wipe it. The scan upserts and flags missing games.
        self._start_scan(nas_path, clear_first=False)

    def schedule_scans(self):
        self._scan_timer.stop()
        self._scan_due = False
        minutes = db.get_setting("scan_interval_minutes", "30")
        if minutes in ("15", "30", "60"):
            self._scan_timer.start(int(minutes) * 60_000)

    def _scan_reconnected(self, state, path):
        if state == "connected" and self._scan_due:
            self._background_scan()

    def _background_scan(self):
        self._scan_due = self.nas_monitor.state != "connected"
        if not self._scan_due and self._scan_worker is None:
            self._start_scan()

    def _initial_load(self):
        """Render the library from the DB before starting any background scan."""
        self.schedule_scans()
        self._proton_schedule = QTimer(self)
        self._proton_schedule.timeout.connect(self._check_proton_due)
        self._proton_schedule.start(15 * 60_000)
        QTimer.singleShot(45_000, self._check_proton_due)
        self._load_library()

        if getattr(self, "_layout_msg", ""):
            QTimer.singleShot(
                2500, lambda m=self._layout_msg: self.library_view.show_status(m, timeout=8000))

        from library import library_tools
        if library_tools.interrupted():
            QTimer.singleShot(1000, self._review_interrupted)

        # Wishlist — populate the sidebar's count badge on startup.
        # Independent of everything else here (reads straight from the
        # shared wishlist file, not the games DB).
        self._refresh_wishlist_sidebar()
        # Hits another PC found while this one was off → this PC's bell;
        # then check whatever's due once startup has settled
        QTimer.singleShot(3000, self._announce_wishlist_hits)
        QTimer.singleShot(60_000, self._start_wishlist_tracking)
        self._wishlist_track_timer.start()

        # Currently Playing Indicator — restart-reattachment. Must happen
        # after the library is loaded (needs db.get_all_games()) but
        # doesn't depend on the scan below, so it's safe to run regardless
        # of whether a scan is about to be queued.
        self._reattach_running_games()

        # Surface possible installs for review without changing install records.
        QTimer.singleShot(1200, self._discover_installs)

        # Weekly: remove cached images nothing uses any more (background)
        def _prune():
            import threading
            from catalog import metadata as meta_mod
            threading.Thread(target=meta_mod.maybe_prune_cache_weekly,
                             name="cache-prune", daemon=True).start()
        QTimer.singleShot(90_000, _prune)

        nas_path = db.get_setting("nas_path", "")
        if nas_path and nas_path.strip() not in ("", "/"):
            if db.get_setting("scan_on_launch", "true") == "true":
                self._start_scan(nas_path)
        else:
            self.library_view.show_status(
                "Go to Settings → NAS Connection to configure your library.",
                timeout=0
            )

        # Games that never got metadata (e.g. after a data problem) get
        # fetched even when no scan runs this launch.
        QTimer.singleShot(4000, self._maybe_fetch_missing_metadata)

        # Arm the persisted version check timer now that the app is loaded
        self._arm_version_check_timer()

        # AppImage Self-Update Check — silent background check, every launch.
        self._start_update_check()

        # Controller Support — optional; silently does nothing if pysdl2/SDL2
        # aren't installed or "controller_enabled" is off.
        self._apply_controller_setting()

    def _review_interrupted(self):
        from ui.library.library_tools import review
        review(self, "recovery")

    def _maybe_fetch_missing_metadata(self):
        if self._meta_worker and self._meta_worker.isRunning():
            return
        try:
            if db.get_games_missing_metadata():
                self._start_metadata_fetch()
        except Exception as e:
            log.debug("Missing-metadata check failed: %s", e)

    def _discover_installs(self):
        from ui.background import submit
        from install.install_discovery import discover
        if getattr(self, "_discovering", False):
            self._rediscover = True
            return
        self._discovering = True
        submit(discover, self._discovered_installs)

    def _discovered_installs(self, result, error):
        self._discovering = False
        if error:
            log.warning("Install discovery failed: %s", error)
        count = len(result[1]) if result else 0
        self.library_view.add_installed_btn.setText(f"Add Installed ({count})" if count else "Add Installed")
        if getattr(self, "_rediscover", False):
            self._rediscover = False
            self._discover_installs()

    def review_installs(self):
        from ui.install.discovery_dialog import DiscoveryDialog
        dialog = DiscoveryDialog(self)
        dialog.exec()
        if dialog.added:
            self._load_library()
        dialog.deleteLater()
        self._discover_installs()

    def _on_rescan_requested(self, path: str):
        if path == "__metadata__":
            log.info("Manual metadata fetch requested")
            self._start_metadata_fetch()
        elif path and path.strip() not in ("", "/"):
            self._start_scan(path, queue_if_busy=True)

    def _on_nas_path_changed(self, path: str):
        """Called when NAS path Apply is clicked or blacklist toggled.

        Changing the path NEVER clears the library: games present at both
        paths are kept (with their metadata/installs), new ones are added,
        and ones missing from the new path are flagged missing_from_nas.
        """
        if path == "__reload__":
            self._load_library()
        else:
            self.nas_monitor.check_now()
            self._start_scan(path, queue_if_busy=True)

    def _show_library(self):
        # See Sidebar.clear_wishlist_highlight()'s docstring — this is the
        # "← Back to Library" bar on the Wishlist page, which bypasses
        # Sidebar's own click handlers entirely, so the Wishlist row would
        # otherwise stay highlighted here with nothing else picked either.
        self.sidebar.clear_wishlist_highlight()
        self._load_library()
        self.stack.setCurrentIndex(0)

    def _show_game_detail(self, game_id: int):
        self._detail_return_target = "library"
        self.detail_view.load_game(game_id)
        self.stack.setCurrentIndex(1)
        # Entered with the gamepad (focus ring was on the tiles)? Hand the ring
        # to the detail page, otherwise it is invisible and Down appears stuck.
        if self._ctrl_zone in ("content", "header"):
            self._ctrl_set_zone("content")

    def _show_wishlist_item_detail(self, item_id: str):
        """WishlistView.item_selected → open the Game Detail page in
        wishlist mode for this item (see game_detail.py's
        load_wishlist_item())."""
        self._detail_return_target = "wishlist"
        self.detail_view.load_wishlist_item(item_id)
        self.stack.setCurrentIndex(1)
        if self._ctrl_zone in ("content", "header"):
            self._ctrl_set_zone("content")

    def _on_detail_back(self):
        """GameDetailView.back_requested — routes to whichever page
        actually opened the detail view, since that single signal carries
        no context of its own. See _detail_return_target."""
        if self._detail_return_target == "wishlist":
            self._show_wishlist()
        else:
            self._show_library()

    def _show_settings(self):
        self.settings_view.load_settings()
        self.stack.setCurrentIndex(2)

    def _show_wishlist(self):
        # No game/settings argument to pass through — WishlistView reloads
        # itself from its own showEvent() the moment it becomes the
        # current stack widget, same as switching to it via any other path.
        self.stack.setCurrentIndex(3)

    def _refresh_wishlist_sidebar(self):
        """Sync the sidebar's Wishlist row count badge with the shared
        wishlist file. Safe to call anytime — cheap, and wishlist_store
        itself never raises. Called at startup, after any local
        add/edit/remove/reorder (via WishlistView.changed), and after the
        acquired-game auto-match flow below."""
        new = 0
        try:
            if wishlist_store.is_configured():
                items = wishlist_store.get_items()
                count = len(items)
                if db.get_setting("wishlist_sidebar_new_badge", "true") == "true":
                    from wishlist import wishlist_tracking
                    new = sum(1 for it in items if wishlist_tracking.is_new(it))
            else:
                count = 0
        except Exception:
            count = 0
        self.sidebar.update_wishlist_count(count, new)


    def closeEvent(self, event):
        try:
            self.nas_monitor.stop()
        except Exception:
            pass
        self._stop_controller()
        # Stop every worker/watcher BEFORE widgets are destroyed — destroying a
        # running QThread aborts the process. Games keep running; their
        # playtime watchers re-attach on next start.
        for w in list(self._playtime_watchers.values()):
            try:
                w.request_abort()
            except Exception:
                pass
        try:
            from core import thread_guard
            thread_guard.shutdown_all()
        except Exception as e:
            log.warning("Thread shutdown failed: %s", e)
        super().closeEvent(event)


