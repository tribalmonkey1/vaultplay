"""
ui/library/library_view.py — Game library tile grid for VaultPlay

Rendering approach: VIRTUALIZED grid (replaces the old trickle-load approach).

  - Tiles are NOT managed by a QLayout. QGridLayout has no virtualization
    support, and a layout-per-tile approach doesn't scale — every tile has
    to exist as a widget the whole time the library is loaded.
  - Instead, a single fixed-size "canvas" QWidget sits inside the
    QScrollArea. Its size is computed once from the full filtered game
    count (rows * tile height), and every tile is a plain child widget of
    the canvas, positioned directly with setGeometry().
  - Only tiles that fall within the current viewport (plus a small buffer
    of rows above/below, for smooth scrolling) are ever instantiated.
    Scrolling diffs the "wanted" index range against the currently-live
    tile pool: tiles that scrolled out get deleted, tiles that scrolled in
    get created.
  - Because the canvas size never changes while tiles are created/destroyed
    (only on filter change, resize, or tile-size change), there is nothing
    for QScrollArea to recalculate mid-scroll — this is the property that
    made virtualization worth trying as an alternative to the old
    trickle-based renderer.
  - Cover art still loads asynchronously per visible tile, same as before.
"""


from ui.widgets import NoScrollComboBox
from ui.grid_reorder import ReorderCanvas
import logging
from typing import Optional

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QScrollArea, QStackedWidget,
    QLabel, QPushButton, QLineEdit, QMenu, QSlider, QTreeWidget, QTreeWidgetItem, QHeaderView
)
from PyQt6.QtCore import (
    Qt, pyqtSignal, QTimer, QThreadPool
)
from PyQt6.QtGui import (QPixmap,
    QFont, QShortcut, QKeySequence
)

import db
from ui.style import COLORS
from ui.library.sorting import LibrarySortFilterMixin
from ui.library.collections import LibraryCollectionsMixin
from ui.library.grid import LibraryGridMixin
from ui.library.selection import LibrarySelectionMixin
from ui.library.controller import LibraryControllerMixin
from ui.library.game_tile import GameTile, tile_width
from ui.library.filter import FilterState
from ui.library.notifications import NotificationBell, NotificationPanel
from ui.library.widgets import SpinButton, _CollectionTitleLabel, _HeaderRing

log = logging.getLogger(__name__)


# The virtualized grid's positioning surface (see LibraryView's docstring):
# tiles are placed with setGeometry(), and drops are forwarded to LibraryView
# for in-collection reordering.
_LibraryCanvas = ReorderCanvas


class LibraryView(LibrarySortFilterMixin, LibraryCollectionsMixin, LibraryGridMixin, LibrarySelectionMixin, LibraryControllerMixin, QWidget):
    game_selected             = pyqtSignal(int)
    refresh_requested         = pyqtSignal(str)
    game_state_changed        = pyqtSignal(int)   # game_id — favorite/hide from tile
    track_versions_requested  = pyqtSignal(int)   # game_id — open VersionTrackerDialog
    edit_metadata_requested   = pyqtSignal(int)   # game_id — open EditMetadataDialog
    # Notifications — re-emitted from NotificationPanel.notification_clicked
    # so MainWindow can dispatch navigation per type (see
    # MainWindow._on_notification_navigate). game_id is None for types with
    # no single associated game (scan_summary, version_update).
    notification_navigate_requested = pyqtSignal(str, object)   # type, game_id
    # mirrored by the Wishlist page, so both show the same progress strip
    # and bell count: status_changed(text, shown), badge_changed(unread)
    status_changed = pyqtSignal(str, bool)
    badge_changed = pyqtSignal(int)
    # Collections / Playlists — re-emitted upward so MainWindow can refresh
    # the sidebar's game-count badges after membership changes made from
    # inside a tile's context menu (toggle/create/remove-from-active).
    collections_changed       = pyqtSignal()
    # Multi-Select & Bulk Tile Actions — "Refresh Metadata" bulk action.
    # MainWindow owns the SGDB/IGDB keys and the actual fetch worker (same
    # split as refresh_requested/track_versions_requested above), so this
    # just hands up the list of game_ids to refresh.
    bulk_metadata_refresh_requested = pyqtSignal(list)   # list[int]

    # Canvas layout constants — mirror the old outer_layout margins/spacing
    # so the grid looks the same as before.
    MARGIN_LEFT   = 28
    MARGIN_TOP    = 24
    MARGIN_RIGHT  = 28
    MARGIN_BOTTOM = 28
    ROW_SPACING   = 16
    COL_SPACING   = 16
    # Extra rows rendered above/below the visible viewport so tiles are
    # already in place (and their art already loading) before they scroll
    # into view, rather than popping in right at the edge. Kept modest
    # deliberately — with many columns (wide/maximized windows) each extra
    # buffer row costs a full row's worth of tiles, and tile reuse + the
    # cover pixmap cache make popping a tile in right at the edge cheap
    # enough that a large buffer isn't needed to stay smooth.
    BUFFER_ROWS   = 2

    def __init__(self, parent=None):
        super().__init__(parent)
        self._all_games    : list = []
        self._filtered      : list = []
        self._filter_state : FilterState = FilterState()

        # index into self._filtered -> live GameTile. Only tiles currently
        # within [first_index, last_index] (viewport + buffer) exist here.
        self._tiles: dict[int, GameTile] = {}
        # game_id -> live GameTile, maintained in lockstep with self._tiles.
        # CoverImageLoader completions arrive keyed by game_id (often in bursts —
        # a whole row's worth, ~cols of them, scrolling in at once), and were
        # previously found by scanning every live tile; this makes that O(1).
        self._tiles_by_game_id: dict[int, GameTile] = {}
        # All Games view: representative game id -> every platform copy of it
        self._variants_by_rep: dict[int, list] = {}
        self._cat_label_cache = None

        # Tiles that scrolled out of range are hidden and parked here for
        # reuse rather than destroyed — recreating a GameTile from scratch
        # (QFrame + setStyleSheet parsing + child widgets) on every scroll
        # tick was the main source of scroll lag. Reusing a pooled tile via
        # GameTile._apply_game() skips almost all of that cost. Capped so a
        # brief huge-viewport moment (e.g. maximizing) can't leak widgets.
        self._tile_pool: list = []
        self._TILE_POOL_MAX = 400
        self._pool_tile_w: Optional[int] = None   # tile width the pool was built at

        # game_id -> pre-scaled, pre-cropped QPixmap sized for the CURRENT
        # tile width. Scrolling back over a game you've already seen this
        # session skips the disk-cache lookup, the CoverImageLoader thread-pool
        # round trip, AND the QPixmap scale/crop — this is the biggest win
        # for repeated back-and-forth scrolling. Bounded + roughly LRU via
        # _cover_cache_get()/_cover_cache_put() below so it can't grow
        # unbounded on a 1000+ game library. Cleared whenever tile size
        # changes, since cached pixmaps are scaled for the old size.
        self._cover_cache: dict[int, QPixmap] = {}
        self._COVER_CACHE_MAX = 600
        self._cover_cache_tile_w: Optional[int] = None

        # Coalesces bursts of QScrollBar.valueChanged (fired many times per
        # frame during a fast drag/kinetic scroll) into at most one
        # _update_visible_tiles() call per event-loop tick.
        self._scroll_update_pending = False

        self._cols       : int = 1
        self._tile_w      : int = 160
        self._tile_h      : int = 0
        self._row_h       : int = 0
        self._total_rows  : int = 0

        self._scan_running : bool = False

        # Currently Playing Indicator — persistent state, not a one-shot
        # "find the tile and toggle it" action. Required because the grid
        # is virtualized (see class docstring): the currently-playing
        # game's tile may not exist as a live widget at all when playback
        # starts (scrolled out of view), so GameTile._apply_game() checks
        # this via _is_game_playing() every time a tile is bound/rebound,
        # rather than this class reaching into the tile pool once at
        # launch time. Driven by MainWindow via set_currently_playing().
        self._currently_playing_game_id: Optional[int] = None

        self._pool = QThreadPool.globalInstance()
        # 4 was tuned for narrower grids. A wide/maximized window can have
        # 10+ columns, so a single row scrolling into view needs that many
        # cover fetches at once — with only 4 workers, most of a new row
        # sat queued and popped in staggered rather than together. These are
        # I/O-bound (disk cache check, occasional network fetch) rather than
        # CPU-heavy, so raising this costs little.
        self._pool.setMaxThreadCount(8)

        self._resize_timer = QTimer()
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(150)
        self._resize_timer.timeout.connect(self._on_resize_settled)

        # Debounces search-as-you-type — without this, every keystroke ran a
        # full filter + tile release/repopulate pass immediately. Same
        # pattern as the resize debounce above.
        self._pending_search_text = ""
        self._search_timer = QTimer()
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(150)
        self._search_timer.timeout.connect(self._apply_pending_search)

        # Multi-Select & Bulk Tile Actions — selection lives here rather
        # than on any tile, since tiles are pooled/virtualized and a
        # selected game's tile may not even exist as a live widget right
        # now (scrolled out of view). Mirrors the Currently Playing
        # Indicator's game_id-keyed-state approach for the same reason.
        self._multi_select_active: bool = False
        self._selected_game_ids: set = set()
        # Anchor for shift+click range selection — the last tile clicked
        # (toggled, entered-via, or ranged-to) while in multi-select mode.
        self._last_selected_game_id: Optional[int] = None

        # Collections / Playlists — in-collection drag-and-drop reordering.
        # _drag_insert_index is the grid index (row-major, same numbering
        # as self._filtered) the dragged tile would land at if dropped
        # right now — None means no drag is currently over the canvas.
        # Only ever non-None while _collection_reorder_enabled() is True.
        self._drag_insert_index: Optional[int] = None
        self._autoscroll_direction = 0   # -1 up, 0 idle, +1 down
        self._AUTOSCROLL_MARGIN = 40     # px from a viewport edge that triggers scrolling
        self._AUTOSCROLL_STEP   = 18     # px nudged per autoscroll tick
        self._autoscroll_timer = QTimer(self)
        self._autoscroll_timer.setInterval(30)
        self._autoscroll_timer.timeout.connect(self._autoscroll_tick)

        # Controller Support — focus is tracked by game_id (not by tile
        # widget) because the grid is virtualized and tiles are pooled;
        # the ring is (re)applied whenever a tile is bound. Ring only
        # shows while MainWindow says the content zone owns controller
        # focus (set_controller_focus_visible()).
        self._focused_game_id: Optional[int] = None
        self._controller_focus_visible: bool = False

        self._build_ui()

        # Multi-Select & Bulk Tile Actions — Escape clears the current
        # selection and exits multi-select. WindowShortcut context (the
        # default) means it only fires while this window has focus, so it
        # won't steal Escape from a modal dialog opened on top.
        self._escape_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._escape_shortcut.activated.connect(self._clear_selection)

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── Header ────────────────────────────────────────────────────────────
        header = QWidget()
        header.setObjectName("libraryHeader")
        header.setStyleSheet(f"QWidget#libraryHeader {{background:{COLORS['bg']};"
                             f"border-bottom:1px solid {COLORS['border']};}}")
        self._header = header
        from ui import scaling
        scaling.mark_area(header, "header")     # Settings → Interface Scale → Header
        self._hdr_ring = _HeaderRing(header)
        self._hdr_idx = 0
        self._hdr_visible = False
        rows = QVBoxLayout(header)
        rows.setContentsMargins(24, 12, 24, 12)
        rows.setSpacing(10)
        header_layout = QHBoxLayout()
        rows.addLayout(header_layout)
        tools = QHBoxLayout()
        rows.addLayout(tools)
        tools.setSpacing(8)
        header_layout.setSpacing(10)

        self.page_title = _CollectionTitleLabel("All Games")
        self.page_title.setFont(QFont("Rajdhani", 18, QFont.Weight.DemiBold))
        self.page_title.clicked.connect(self._on_title_clicked)
        header_layout.addWidget(self.page_title)
        self.match_count = QLabel()
        self.match_count.setStyleSheet(f"background: {COLORS['surface3']}; color: {COLORS['text']};"
                                       "padding: 3px 8px; border-radius: 10px; border: none;")
        header_layout.addWidget(self.match_count)

        # Lock B (per-collection game-order lock) toggle — only shown while
        # actively viewing a collection (see _refresh_collection_header()).
        # Reordering games within a collection isn't built as live drag (see
        # Collections / Playlists' documented ↑/↓-buttons-instead-of-drag
        # scope decision) so this toggle currently only records intent for
        # a future reorder UI — clicking it still persists immediately via
        # db.set_collection_game_order_locked() so the state is correct and
        # visible (also editable from the sidebar's right-click menu) the
        # moment that UI exists.
        self.collection_lock_btn = QPushButton("")
        self.collection_lock_btn.setFont(QFont("DM Sans", 10))
        self.collection_lock_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.collection_lock_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 6px;
                color: {COLORS['text_muted']};
                padding: 4px 10px;
            }}
            QPushButton:hover {{
                color: {COLORS['text']};
                background: {COLORS['surface3']};
            }}
        """)
        self.collection_lock_btn.clicked.connect(self._on_collection_lock_btn_clicked)
        self.collection_lock_btn.hide()
        header_layout.addWidget(self.collection_lock_btn)

        # Missing from NAS view only: remove every listed game in one go.
        self.remove_missing_btn = QPushButton("Remove All from Library")
        self.remove_missing_btn.setFont(QFont("DM Sans", 10))
        self.remove_missing_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.remove_missing_btn.setToolTip(
            "Remove every game listed here from your library — they're no "
            "longer on your NAS")
        self.remove_missing_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['surface2']};
                border: 1px solid rgba(248,113,113,0.35);
                border-radius: 6px;
                color: {COLORS['danger']};
                padding: 4px 10px;
            }}
            QPushButton:hover {{ background: rgba(248,113,113,0.12); }}
        """)
        self.remove_missing_btn.clicked.connect(self._on_remove_all_missing)
        self.remove_missing_btn.hide()
        header_layout.addWidget(self.remove_missing_btn)

        header_layout.addStretch()

        # Sort Library — sits left of the completion filter and search box.
        # Layout conflict (flagged 2026-08-03 when Completion Status's Group D
        # combo landed in this same spot) resolved as: sort dropdown, then
        # completion filter, then search — both combos left of search, sort
        # first since it's the more frequently-reached-for of the two.
        self.sort_combo = NoScrollComboBox()
        self.sort_combo.setFont(QFont("DM Sans", 10))
        self.sort_combo.setFixedWidth(148)
        self.sort_combo.currentIndexChanged.connect(self._on_sort_changed)
        filters = QPushButton("Filters")
        menu = QMenu(filters)
        for key, label in (("all", "All games"), ("installed", "Installed"),
                           ("uninstalled", "Not installed"), ("favorites", "Favorites"),
                           ("recent", "Recently added"), ("updates", "Updates available")):
            menu.addAction(label).triggered.connect(lambda _, k=key: self._quick_filter(k))
        filters.setMenu(menu)
        tools.addWidget(filters)
        self.add_installed_btn = QPushButton("Add Installed")
        self.add_installed_btn.setToolTip("Review detected games or choose a folder on another drive")
        tools.addWidget(self.add_installed_btn)
        self.smart_btn = QPushButton("✦  Smart Collection")
        self.smart_btn.clicked.connect(self._smart_collection)
        tools.addWidget(self.smart_btn)
        tools.addStretch()
        tools.addWidget(self.sort_combo)
        self.list_btn = QPushButton("☷  List")
        self.list_btn.setCheckable(True)
        self.list_btn.setChecked(db.get_setting("library_layout", "grid") == "list")
        self.list_btn.toggled.connect(self._toggle_layout)
        tools.addWidget(self.list_btn)
        from ui.library.game_tile import tile_width, TILE_MIN, TILE_MAX
        self.zoom = QSlider(Qt.Orientation.Horizontal)
        self.zoom.setRange(TILE_MIN, TILE_MAX)
        self.zoom.setFixedWidth(100)
        self.zoom.setValue(tile_width())
        self.zoom.setToolTip("Cover size")
        self.zoom.setStyleSheet(f"""
            QSlider::groove:horizontal {{background:{COLORS['surface3']}; height:4px; border-radius:2px;}}
            QSlider::sub-page:horizontal {{background:{COLORS['accent']}; border-radius:2px;}}
            QSlider::handle:horizontal {{background:{COLORS['accent']}; width:14px; margin:-5px 0; border-radius:7px;}}
            QSlider::handle:horizontal:disabled {{background:{COLORS['text_muted']};}}
        """)
        self.zoom.setEnabled(not self.list_btn.isChecked())
        self.zoom_timer = QTimer(self)
        self.zoom_timer.setSingleShot(True)
        self.zoom_timer.timeout.connect(self._commit_zoom)
        self.zoom.valueChanged.connect(lambda _: self.zoom_timer.start(120))
        tools.addWidget(QLabel("−"))
        tools.addWidget(self.zoom)
        tools.addWidget(QLabel("+"))
        self._refresh_sort_combo()

        # Group D filter (completion status) previously lived here as a
        # header combo box. Collapsible Sidebar Groups (resolved 2026-08-28
        # as option b) migrated it into the sidebar as a real collapsible
        # group instead — see ui/window/main_window.py's Sidebar completion-status
        # section and MainWindow._on_completion_filter_changed(), which
        # calls set_filter_state()...with_completion(value) the same way
        # this combo used to. COMPLETION_FILTER_OPTIONS stays defined below
        # since the sidebar reuses it for its own item list.

        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("Search games…")
        self.search_box.setFixedWidth(220)
        self.search_box.textChanged.connect(self._on_search)
        header_layout.addWidget(self.search_box)

        # Notifications bell — next to the refresh button, per spec.
        self.notification_bell = NotificationBell()
        self.notification_bell.clicked.connect(self._on_notification_bell_clicked)
        header_layout.addWidget(self.notification_bell)
        self._notification_panel = NotificationPanel()
        self._notification_panel.notification_clicked.connect(self._on_notification_row_clicked)
        self._notification_panel.state_changed.connect(self.refresh_notification_badge)
        self.refresh_notification_badge()

        self.refresh_btn = SpinButton()
        self.refresh_btn.setFixedSize(36, 36)
        self.refresh_btn.setToolTip("Refresh library from NAS")
        self.refresh_btn.clicked.connect(self._on_refresh)
        header_layout.addWidget(self.refresh_btn)
        root.addWidget(header)

        # ── Selection bar — Multi-Select & Bulk Tile Actions ────────────────
        # Hidden whenever nothing is selected; shown the moment multi-select
        # is entered. "Actions ▾" opens the same bulk menu a right-click on
        # a selected tile does — a mouse-only, non-context-menu way to reach
        # bulk actions, and the natural home for the "how do I act on my
        # selection without right-clicking" question the feature planning
        # left open.
        self.selection_bar = QWidget()
        self.selection_bar.setFixedHeight(40)
        self.selection_bar.setStyleSheet("""
            background: rgba(232,199,106,0.08);
            border-bottom: 1px solid rgba(232,199,106,0.25);
        """)
        sel_l = QHBoxLayout(self.selection_bar)
        sel_l.setContentsMargins(28, 0, 28, 0)
        sel_l.setSpacing(10)

        self.selection_count_lbl = QLabel("0 selected")
        self.selection_count_lbl.setFont(QFont("DM Sans", 11, QFont.Weight.Medium))
        self.selection_count_lbl.setStyleSheet(
            f"color: {COLORS['accent']}; background: transparent; border: none;")
        sel_l.addWidget(self.selection_count_lbl)
        sel_l.addStretch()

        self.selection_actions_btn = QPushButton("Actions ▾")
        self.selection_actions_btn.setFont(QFont("DM Sans", 10))
        self.selection_actions_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.selection_actions_btn.clicked.connect(self._on_selection_actions_clicked)
        sel_l.addWidget(self.selection_actions_btn)

        self.selection_clear_btn = QPushButton("Clear Selection")
        self.selection_clear_btn.setFont(QFont("DM Sans", 10))
        self.selection_clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.selection_clear_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                border: 1px solid rgba(255,255,255,0.15);
                border-radius: 6px;
                color: {COLORS['text_muted']};
                padding: 5px 12px;
            }}
            QPushButton:hover {{ color: {COLORS['text']}; }}
        """)
        self.selection_clear_btn.clicked.connect(self._clear_selection)
        sel_l.addWidget(self.selection_clear_btn)

        self.selection_bar.hide()
        root.addWidget(self.selection_bar)

        # ── Status bar — fixed height so it never expands ─────────────────────
        self.status_bar = QLabel("")
        self.status_bar.setFont(QFont("DM Mono", 9))
        self.status_bar.setFixedHeight(28)
        self.status_bar.setStyleSheet(f"""
            background: {COLORS['surface2']};
            color: {COLORS['text_muted']};
            padding: 0px 28px;
            border-bottom: 1px solid {COLORS['border']};
        """)
        self.status_bar.hide()
        self.cancel_fetch = QPushButton("Stop metadata refresh")
        self.cancel_fetch.hide()
        self.cancel_fetch.clicked.connect(lambda: self.window().cancel_metadata())
        status_row = QHBoxLayout()
        status_row.addWidget(self.status_bar, 1)
        status_row.addWidget(self.cancel_fetch)
        root.addLayout(status_row)

        # ── Scroll area + fixed-size canvas ────────────────────────────────────
        # No layout is ever installed on the canvas — tiles are positioned
        # directly with setGeometry(). The canvas is resized to its final
        # full-content size up front (see _rebuild()), so creating/removing
        # tiles as the user scrolls never changes the canvas geometry and
        # never triggers a scrollbar/viewport recalculation.
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.scroll.setStyleSheet(f"background: {COLORS['bg']}; border: none;")
        self.scroll.verticalScrollBar().valueChanged.connect(self._on_scrolled)

        self.canvas = _LibraryCanvas(self)
        self.canvas.setStyleSheet(f"background: {COLORS['bg']};")
        self.scroll.setWidget(self.canvas)

        # Empty state — its own stack page so it cleanly replaces the scroll
        # area instead of trying to overlay it inside one layout slot.
        self.empty_label = QLabel(
            "No games found.\n"
            "Configure your NAS path in Settings to get started."
        )
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setFont(QFont("DM Sans", 13))
        self.empty_label.setStyleSheet(
            f"color: {COLORS['text_muted']}; padding: 60px; background: {COLORS['bg']};"
        )

        empty_page = QWidget()
        empty_page.setStyleSheet(f"background: {COLORS['bg']};")
        empty_layout = QVBoxLayout(empty_page)
        empty_layout.setContentsMargins(0, 0, 0, 0)
        empty_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(self.empty_label)
        self._empty_page = empty_page

        self._content_stack = QStackedWidget()
        self._content_stack.addWidget(self.scroll)      # index 0
        self._content_stack.addWidget(empty_page)        # index 1
        self.game_list = QTreeWidget()
        self.game_list.setHeaderLabels(["Game", "Platform", "Installation", "Time played"])
        self.game_list.setRootIsDecorated(False)
        self.game_list.setUniformRowHeights(True)
        self.game_list.setAlternatingRowColors(True)
        self.game_list.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.game_list.setStyleSheet(f"QTreeWidget {{background:{COLORS['bg']}; alternate-background-color:{COLORS['surface']}; border:0;}}"
                                     "QTreeWidget::item {padding:10px;}"
                                     f"QHeaderView::section {{padding:8px; background:{COLORS['surface2']}; border:0;}}")
        self.game_list.itemActivated.connect(lambda item, _: self._on_tile_clicked(
            item.data(0, Qt.ItemDataRole.UserRole), Qt.KeyboardModifier.NoModifier))
        self._content_stack.addWidget(self.game_list)
        root.addWidget(self._content_stack, 1)

        self._status_timer = QTimer()
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(self._hide_status)

    # ── Public API ────────────────────────────────────────────────────────────

    def _quick_filter(self, key):
        sidebar = self.window().sidebar
        if key in sidebar.items and not sidebar.items[key].active:
            sidebar._on_item_clicked(key)

    def _smart_collection(self):
        from ui.library.smart_collection_dialog import SmartCollectionDialog
        dialog = SmartCollectionDialog(self)
        if dialog.exec():
            # Show the same set the user just reviewed, even if filters were active.
            sidebar = self.window().sidebar
            sidebar._on_item_clicked("all")
            sidebar._active_tag_ids.clear()
            sidebar.update_tags(db.get_all_tags())
            sidebar._active_completion_value = None
            for item, value in sidebar._completion_items.values():
                item.active = value is None
            self.search_box.clear()
            self._search_timer.stop()
            from ui.library.filter import FilterState
            self._filter_state = FilterState()
            self.window()._on_collection_selected(dialog.collection_id, dialog.name.text().strip())
        dialog.deleteLater()

    def _commit_zoom(self):
        value = self.zoom.value()
        db.set_setting("tile_size", str(value))
        settings = getattr(self.window(), "settings_view", None)
        if settings:
            settings.tile_slider.setValue(value)
        self._rebuild()

    def _toggle_layout(self, use_list):
        db.set_setting("library_layout", "list" if use_list else "grid")
        self.zoom.setEnabled(not use_list)
        if self._multi_select_active:
            self._clear_selection()
        self._rebuild()

    def _render_list(self, reset_scroll):
        self._clear_tiles()
        self._content_stack.setCurrentWidget(self.game_list)
        bar = self.game_list.verticalScrollBar()
        scroll = bar.value()
        self.game_list.clear()
        items = []
        for game in self._filtered:
            minutes = int(game["playtime_minutes"] or 0)
            variants = self._variant_entries(game["id"])
            platform = " / ".join(v[1] for v in variants) or game["category"] or "PC"
            installed = game["is_installed"] or any(v[2] for v in variants)
            item = QTreeWidgetItem([game["title"], platform,
                                    "Installed" if installed else "Not installed",
                                    f"{minutes // 60}h {minutes % 60}m"])
            item.setData(0, Qt.ItemDataRole.UserRole, game["id"])
            items.append(item)
        self.game_list.addTopLevelItems(items)
        if not reset_scroll:
            bar.setValue(scroll)

    def load_games(self, games: list, reset_scroll: bool = True,
                   update_ids: frozenset = None, update_newer: dict = None):
        """update_ids: games with an update available (the "Updates
        Available" filter); None keeps the previous set. update_newer:
        {game_id: ("tracker"|"nas", version dict)} — what the update is to,
        for the version strip on those tiles."""
        self._all_games = games
        if update_ids is not None:
            self._update_ids = frozenset(update_ids)
        if update_newer is not None:
            self._update_newer = dict(update_newer)
        self._cat_label_cache = None
        self._rebuild(reset_scroll=reset_scroll)

    def _update_versions_enabled(self):
        return (self._filter_state.sidebar_key == "updates"
                and db.get_setting("tile_version_updates", "true") == "true")

    def _update_strip_text(self, game, *, enabled=None) -> str:
        """The green "↑ v1.4.2" on a tile in Updates Available (Settings →
        Appearance → Version on Updates Available tiles); "" elsewhere."""
        if enabled is None:
            enabled = self._update_versions_enabled()
        if not enabled:
            return ""
        hit = getattr(self, "_update_newer", {}).get(game["id"])
        if not hit:
            return ""
        where, ver = hit
        try:
            from ui.detail.widgets import _format_version_dict
            platform = (game["platform_type"] if "platform_type" in game.keys()
                        else db.get_game_platform(game["id"]))
            text = _format_version_dict(ver or {}, platform or "pc")
        except Exception:
            return ""
        if not text or text == "Unknown":
            return ""
        return f"↑ {text}" + ("  on NAS" if where == "nas" else "")

    def apply_filter(self, key: str):
        """
        Set the Group A (Library) or Group B (Category) sidebar selection.

        Accepts the same string keys as before ("all", "installed",
        "uninstalled", "cat:<folder>", "coll:<id>") plus Group A keys
        ("favorites", "recent", "hidden"). Per Filter Composability, Group A
        (Library) and Group B (Category) are independent axes — selecting
        one must never clear the other. with_sidebar()/with_category()
        already implement that (each preserves the field it doesn't own),
        so this just delegates to them instead of rebuilding FilterState
        from scratch and accidentally dropping whichever field the caller
        wasn't setting. A bare "cat:" key (empty folder) means Category was
        deselected back to "no category filter" — see Sidebar._on_item_clicked()
        in ui/window/main_window.py, which is the only place that key shape is built.
        """
        # Multi-Select — real navigation (a different sidebar view) clears
        # any active selection, same "reset on navigation" precedent
        # elsewhere in this file. Search/completion-status narrowing within
        # the SAME view deliberately does NOT clear it — see
        # set_filter_state()'s callers.
        self._clear_selection()
        if key.startswith("cat:"):
            folder = key[4:]
            self._filter_state = self._filter_state.with_category(folder or None)
        elif key.startswith("coll:"):
            collection_id = int(key[5:])
            self._filter_state = self._filter_state.with_collection(collection_id)
            # Real display name is set by the caller (MainWindow) via
            # set_page_title() right after this call — same pattern
            # already used for categories in MainWindow._on_filter_changed().
            self._update_page_title()
            self._refresh_sort_combo()
            self._rebuild(reset_scroll=True)
            return
        else:
            self._filter_state = self._filter_state.with_sidebar(key)
        self._update_page_title()
        self._refresh_sort_combo()
        self._rebuild(reset_scroll=True)


    # ── Notifications ─────────────────────────────────────────────────────

    def refresh_notification_badge(self):
        """Sync the bell's unread-count badge with the DB. Safe to call
        anytime — cheap COUNT(*) query."""
        n = db.get_unread_count()
        self.notification_bell.set_count(n)
        self.badge_changed.emit(n)

    def _on_notification_bell_clicked(self, anchor=None):
        """Open the notifications panel under the bell — this page's, or
        `anchor` (the Wishlist page's bell shares this panel)."""
        panel = self._notification_panel
        bell = anchor if isinstance(anchor, QWidget) else self.notification_bell
        pos = bell.mapToGlobal(bell.rect().bottomRight())
        pos.setX(pos.x() - panel.width())
        panel.move(pos)
        panel.show()

    def _on_notification_row_clicked(self, type_: str, game_id):
        self.notification_navigate_requested.emit(type_, game_id)


    # ── Resize handling ───────────────────────────────────────────────────────

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_header_ring()
        if self._all_games:
            self._resize_timer.start()

    def _on_resize_settled(self):
        if not self._all_games or not self._filtered:
            return

        tile_w    = tile_width()
        avail_w   = max(1, self.scroll.viewport().width()
                         - self.MARGIN_LEFT - self.MARGIN_RIGHT)
        new_cols  = max(1, (avail_w + self.COL_SPACING) // (tile_w + self.COL_SPACING))

        if new_cols == self._cols and tile_w == self._tile_w:
            # Column count and tile size unchanged (e.g. just the scrollbar
            # gutter appearing/disappearing) — only the canvas width needs
            # to track the viewport; tile positions stay exactly as they
            # are, no rebuild needed.
            self.canvas.setFixedSize(self.scroll.viewport().width(), self.canvas.height())
            return

        # Column count or tile size genuinely changed — full regeometry.
        # This is cheap under virtualization (only visible tiles get
        # recreated), unlike the old trickle renderer where this had to be
        # guarded against with a width-delta threshold to avoid flicker.
        self._rebuild(reset_scroll=False)

    # ── Refresh button ────────────────────────────────────────────────────────

    def _on_refresh(self):
        if not self._scan_running:
            self.refresh_requested.emit(db.get_setting("nas_path", ""))
