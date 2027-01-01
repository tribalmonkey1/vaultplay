"""
ui/detail/game_detail.py — Game detail page for VaultPlay

Shows:
  - Hero banner image (async loaded)
  - Cover thumbnail
  - Title, tags, developer info
  - Full description
  - Screenshot grid (async loaded)
  - Metadata info card (right column)
  - Install / Launch card (right column)
"""


from ui.widgets import scope_transparent
import logging

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QFrame, QSizePolicy, QTextEdit, QLineEdit, QCompleter,
    QGraphicsDropShadowEffect
)
from PyQt6.QtCore import (
    Qt, pyqtSignal, QThreadPool
)
from PyQt6.QtGui import (
    QPixmap, QFont, QColor
)

import db
from ui.style import (COLORS, accent_button_style)
from ui.install.cogwheel_menu import CogwheelButton
from ui.detail.load import GameDetailLoadMixin
from ui.detail.actions import GameDetailActionsMixin
from ui.detail.launch import GameDetailLaunchMixin
from ui.detail.controller import GameDetailControllerMixin
from ui.detail.detail_media import HeroBanner, MediaGalleryWidget

log = logging.getLogger(__name__)


class GameDetailView(GameDetailLoadMixin, GameDetailActionsMixin, GameDetailLaunchMixin, GameDetailControllerMixin, QWidget):
    back_requested    = pyqtSignal()
    install_finished  = pyqtSignal(int)   # game_id
    # Emitted after a successful launch — main window starts PlaytimeWatcher.
    # Carries everything the watcher needs: game_id, Popen handle, wine_bin, wine_prefix.
    # Using object type for proc since PyQt6 can't signal with subprocess.Popen directly.
    dependency_error = pyqtSignal(int, list)
    game_launched     = pyqtSignal(int, object, str, str)  # game_id, proc, wine_bin, wine_prefix
    # Cogwheel → "Force Quit", re-emitted upward since this view doesn't own
    # the PlaytimeWatcher/proc handle needed to actually kill anything —
    # MainWindow does (see CogwheelButton.force_quit_requested).
    force_quit_requested = pyqtSignal(int)   # game_id
    # Collections / Playlists — emitted after Add to Collection… changes
    # membership, so MainWindow can refresh the sidebar's game-count badges
    # (same "something changed elsewhere, refresh" pattern install_finished
    # already establishes for favorite/hide/completion-status changes).
    collections_changed = pyqtSignal()
    # Wishlist mode — emitted after the Edit Wishlist Item dialog saves, or
    # after Remove from Wishlist, so MainWindow can refresh the sidebar's
    # Wishlist count badge (mirrors WishlistView.changed's role for the
    # Wishlist grid page itself).
    wishlist_changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._game_id = None
        self.dependency_error.connect(self._report_dependencies)
        # Wishlist mode — see load_wishlist_item(). "game" (default) reads
        # from the games/metadata/installs/game_state tables via db.py as
        # this class always has; "wishlist" reads from wishlist_store.py
        # instead and hides every section that has no wishlist-side
        # equivalent (install/launch, playtime, tags, collections,
        # completion status, version tracking, ProtonDB). Checked by
        # _apply_mode_visibility() and the notes-save/back-button-label
        # branches below rather than threaded through every method
        # individually.
        self._mode = "game"                 # "game" | "wishlist"
        self._wishlist_item_id: str | None = None
        self._pool = QThreadPool.globalInstance()
        # Currently Playing Indicator — set via set_currently_playing() by
        # MainWindow, which owns the actual PlaytimeWatcher/running state.
        # None = no game currently running (the common case).
        self._currently_playing_game_id: int | None = None

        # Controller Support (Phase B) — focus is tracked by widget
        # reference, not index: these buttons persist for the page's
        # whole lifetime (shown/hidden, never destroyed/recreated), unlike
        # the virtualized library grid, so a plain reference is safe here.
        # Only the right column's primary action buttons + the completion
        # status combo are gamepad-reachable; deep per-row controls (tag
        # chips, screenshots, collection submenu) stay mouse-only for now.
        self._ctrl_focused_widget = None
        self._ctrl_focus_visible = False
        self._ctrl_orig_style: dict = {}   # id(widget) -> its original styleSheet

        # Stale-art guards: the URL each async art load is currently allowed
        # to paint. A loader finishing for any other URL (e.g. the previous
        # game's) is ignored, and load_game()/load_wishlist_item() reset the
        # hero + cover up front so a game with no art shows none.
        self._hero_url_expected = ""
        self._cover_url_expected = ""
        self._wishlist_art_token = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Back button bar
        back_bar = QWidget()
        back_bar.setFixedHeight(44)
        back_bar.setStyleSheet(f"background: {COLORS['surface']}; border-bottom: 1px solid {COLORS['border']};")
        back_layout = QHBoxLayout(back_bar)
        back_layout.setContentsMargins(20, 0, 20, 0)

        self.back_btn = QPushButton("← Back to Library")
        self.back_btn.setFont(QFont("DM Sans", 11))
        self.back_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                border: none;
                color: {COLORS['text_muted']};
                padding: 0;
            }}
            QPushButton:hover {{ color: {COLORS['text']}; }}
        """)
        self.back_btn.clicked.connect(self.back_requested)
        back_layout.addWidget(self.back_btn)
        back_layout.addStretch()
        self.compatibility_btn = QPushButton("Compatibility reports")
        self.compatibility_btn.clicked.connect(self._compatibility)
        back_layout.addWidget(self.compatibility_btn)
        self.profiles_btn = QPushButton("Save profiles")
        self.profiles_btn.clicked.connect(lambda: self.cogwheel_btn.open_profiles(db.get_game(self._game_id)))
        back_layout.addWidget(self.profiles_btn)
        self.neighbors = {}
        for delta, icon, tip in ((-1, "‹", "Previous game"), (1, "›", "Next game")):
            button = QPushButton(icon)
            button.setToolTip(tip)
            button.setStyleSheet(f"QPushButton {{padding:0; font-size:22px; border:1px solid {COLORS['border']};}}"
                                 f"QPushButton:hover {{color:{COLORS['accent']};}}")
            button.setFixedSize(34, 32)
            button.clicked.connect(lambda _, d=delta: self._neighbor(d))
            self.neighbors[delta] = button
            back_layout.addWidget(button)
        root.addWidget(back_bar)

        # Scrollable body
        scroll = QScrollArea()
        self.scroll = scroll   # Controller Support — right-stick scroll target
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        body = QWidget()
        body.setStyleSheet(f"background: {COLORS['bg']};")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        # Hero banner. The cover, title, developer line and the Install /
        # Launch (+ cogwheel) / Locate buttons are laid OVER its bottom-left
        # (HeroBanner.set_overlay_panel); how the banner is shaded so white
        # text stays readable is Settings → Appearance → Game Page Header.
        self.hero = HeroBanner()
        body_layout.addWidget(self.hero)
        self.play_summary = QLabel()
        self.play_summary.setStyleSheet(f"color:{COLORS['text']}; padding:14px 32px;"
                                       f"border-bottom:1px solid {COLORS['border']};")
        body_layout.addWidget(self.play_summary)

        self.hero_content = QWidget()          # the overlay panel
        scope_transparent(self.hero_content)
        hero_content_layout = QHBoxLayout(self.hero_content)
        hero_content_layout.setSpacing(24)

        self.cover_img = QLabel()
        self.cover_img.setFixedSize(110, 165)
        self.cover_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_img.setStyleSheet(f"""
            background: {COLORS['surface2']};
            border: 2px solid rgba(255,255,255,0.12);
            border-radius: 8px;
        """)
        hero_content_layout.addWidget(self.cover_img, 0, Qt.AlignmentFlag.AlignBottom)

        meta_widget = QWidget()
        scope_transparent(meta_widget)
        meta_layout = QVBoxLayout(meta_widget)
        meta_layout.setContentsMargins(0, 0, 0, 0)
        meta_layout.setSpacing(6)
        meta_layout.addStretch(1)

        def _text_shadow(w):
            fx = QGraphicsDropShadowEffect(w)
            fx.setBlurRadius(14)
            fx.setOffset(0, 2)
            fx.setColor(QColor(0, 0, 0, 140))
            w.setGraphicsEffect(fx)

        self.title_label = QLabel("")
        self.title_label.setFont(QFont("Rajdhani", 30, QFont.Weight.Bold))
        self.title_label.setStyleSheet("color: #ffffff; background: transparent;")
        self.title_label.setWordWrap(True)
        self.title_label.setMaximumWidth(900)
        _text_shadow(self.title_label)
        meta_layout.addWidget(self.title_label)

        # The old chip row (genres / year / install type / ProtonDB) is no
        # longer shown — the Game Info card has all of it. The loaders still
        # fill this hidden holder, so nothing else had to change.
        self._chips_holder = QWidget()
        self._chips_holder.hide()
        self.tags_layout = QHBoxLayout(self._chips_holder)
        self.tags_layout.setSpacing(6)
        self.tags_layout.setContentsMargins(0, 0, 0, 0)

        self.dev_label = QLabel("")
        self.dev_label.setFont(QFont("DM Sans", 11))
        self.dev_label.setStyleSheet("color: #d1d5db; background: transparent;")
        _text_shadow(self.dev_label)
        meta_layout.addWidget(self.dev_label)

        # Install / Locate (not installed) or Launch + cogwheel (installed) —
        # created with the install card below, placed here.
        self.header_actions = QWidget()
        scope_transparent(self.header_actions)
        self.header_actions_layout = QHBoxLayout(self.header_actions)
        self.header_actions_layout.setContentsMargins(0, 8, 0, 0)
        self.header_actions_layout.setSpacing(10)
        meta_layout.addWidget(self.header_actions)

        hero_content_layout.addWidget(meta_widget, 1)
        self.hero.set_overlay_panel(self.hero_content)

        # Main two-column body
        main_section = QWidget()
        main_section.setStyleSheet(f"background: {COLORS['bg']};")
        main_layout = QHBoxLayout(main_section)
        main_layout.setContentsMargins(32, 20, 32, 32)
        main_layout.setSpacing(24)
        main_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # Left column
        left = QWidget()
        left.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.left_layout = QVBoxLayout(left)
        self.left_layout.setContentsMargins(0, 0, 0, 0)
        self.left_layout.setSpacing(0)



        # ── Tags — left column, above the media carousel ─────────────────────
        # A plain section like Media / About (not a card): title, then the
        # chips with the add field beside them. Still called tags_card so
        # _apply_mode_visibility() and the loaders didn't have to change.
        self.tags_card = QWidget()
        scope_transparent(self.tags_card)
        tags_card_layout = QVBoxLayout(self.tags_card)
        tags_card_layout.setContentsMargins(0, 0, 0, 0)
        tags_card_layout.setSpacing(0)
        self._section_title(tags_card_layout, "Tags")
        tags_line = QHBoxLayout()
        tags_line.setContentsMargins(0, 0, 0, 0)
        tags_line.setSpacing(10)

        # Horizontally-scrolling chip row — keeps the card's height fixed
        # regardless of how many tags a game has, rather than wrapping and
        # growing the whole right column.
        self.tags_scroll = QScrollArea()
        self.tags_scroll.setWidgetResizable(True)
        self.tags_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.tags_scroll.setFixedHeight(34)
        self.tags_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.tags_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.tags_chip_row = QWidget()
        scope_transparent(self.tags_chip_row)
        self.tags_chip_layout = QHBoxLayout(self.tags_chip_row)
        self.tags_chip_layout.setContentsMargins(0, 0, 0, 0)
        self.tags_chip_layout.setSpacing(6)
        self.tags_chip_layout.addStretch()
        self.tags_scroll.setWidget(self.tags_chip_row)
        tags_line.addWidget(self.tags_scroll, 1)

        self.tags_empty_lbl = QLabel("No tags yet.")
        self.tags_empty_lbl.setFont(QFont("DM Sans", 10))
        self.tags_empty_lbl.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
        tags_line.addWidget(self.tags_empty_lbl, 1)

        tag_add_row = QHBoxLayout()
        tag_add_row.setContentsMargins(0, 0, 0, 0)
        tag_add_row.setSpacing(6)

        self.tag_input = QLineEdit()
        self.tag_input.setFixedWidth(220)
        self.tag_input.setFont(QFont("DM Sans", 10))
        self.tag_input.setPlaceholderText("Add a tag…")
        self.tag_input.returnPressed.connect(self._on_tag_add)
        self._tag_completer = QCompleter([])
        self._tag_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.tag_input.setCompleter(self._tag_completer)
        tag_add_row.addWidget(self.tag_input, 0)

        tag_add_btn = QPushButton("+")
        tag_add_btn.setFixedSize(34, 34)
        tag_add_btn.setToolTip("Add tag")
        tag_add_btn.setFont(QFont("DM Sans", 13, QFont.Weight.Bold))
        # (the app-wide button padding would leave no room for the "+")
        tag_add_btn.setStyleSheet(
            f"QPushButton {{ padding: 0; color: {COLORS['text']}; background: {COLORS['surface2']};"
            f" border: 1px solid {COLORS['border']}; border-radius: 6px; }}"
            f"QPushButton:hover {{ background: {COLORS['surface3']}; }}")
        tag_add_btn.clicked.connect(self._on_tag_add)
        tag_add_row.addWidget(tag_add_btn)

        tags_line.addLayout(tag_add_row)
        tags_card_layout.addLayout(tags_line)

        self.left_layout.addWidget(self.tags_card)
        self.left_layout.addSpacing(24)


        # Trailers + screenshots in one carousel with in-app playback (see
        # MediaGalleryWidget) — the same widget for library games and
        # wishlist items. The attribute keeps its old _screenshots_title
        # name; the label text is what changed. Each load path shows it
        # only when there's something in the gallery.
        self._screenshots_title = self._section_title(self.left_layout, "Media")
        self.media_gallery = MediaGalleryWidget()
        # Left-aligned and capped at MediaGalleryWidget.MAX_WIDTH: the row's
        # trailing stretch soaks up whatever the gallery can't use.
        self._gallery_row = QWidget()
        _gallery_row_lay = QHBoxLayout(self._gallery_row)
        _gallery_row_lay.setContentsMargins(0, 0, 0, 0)
        _gallery_row_lay.setSpacing(0)
        _gallery_row_lay.addWidget(self.media_gallery, 1)
        _gallery_row_lay.addStretch(0)
        self.left_layout.addWidget(self._gallery_row)
        self.left_layout.addSpacing(28)

        # About This Game sits BELOW the media carousel (real-game mode only;
        # hidden in wishlist mode by _apply_mode_visibility()).
        self._about_title = self._section_title(self.left_layout, "About This Game")
        self.desc_label = QLabel("No description available.")
        self.desc_label.setFont(QFont("DM Sans", 12))
        self.desc_label.setStyleSheet(f"color: {COLORS['text_dim']}; line-height: 1.7;")
        self.desc_label.setWordWrap(True)
        self.left_layout.addWidget(self.desc_label)
        # RAWG's free-tier terms require an active link back to RAWG wherever
        # its data is shown. Only visible when a RAWG key is configured and
        # auto-fill is on (i.e. when RAWG data could be on the page).
        self.rawg_credit = QLabel(
            '<a href="https://rawg.io" style="color: inherit;">'
            'Some game details provided by RAWG</a>')
        self.rawg_credit.setFont(QFont("DM Sans", 9))
        self.rawg_credit.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.rawg_credit.setOpenExternalLinks(True)
        self.rawg_credit.setContentsMargins(0, 6, 0, 0)
        self.rawg_credit.hide()
        self.left_layout.addWidget(self.rawg_credit)
        self.left_layout.addSpacing(24)
        from ui.detail.detail_extras import GameExtras
        self.extras = GameExtras(self)
        self.left_layout.addWidget(self.extras)
        self.left_layout.addStretch()

        # Right column
        right = QWidget()
        self._right_col = right
        right.setFixedWidth(300)
        right.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.right_layout = QVBoxLayout(right)
        self.right_layout.setContentsMargins(0, 0, 0, 0)
        self.right_layout.setSpacing(14)
        self.right_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # Info card
        self.info_card = QFrame()
        self.info_card.setObjectName("info_card")
        # scoped to the card: an unscoped QFrame rule also boxes every
        # QLabel inside it (QLabel is a QFrame)
        self.info_card.setStyleSheet(f"""
            QFrame#info_card {{
                background: {COLORS['surface']};
                border: 1px solid {COLORS['border']};
                border-radius: 12px;
            }}
        """)
        self.info_card_layout = QVBoxLayout(self.info_card)
        self.info_card_layout.setContentsMargins(16, 14, 16, 14)
        self.info_card_layout.setSpacing(0)
        self._section_title(self.info_card_layout, "Game Info")
        self.right_layout.addWidget(self.info_card)

        # Library actions card (favorite + hide, or — in wishlist mode —
        # Edit Wishlist Item / Remove from Wishlist; see
        # _apply_mode_visibility())
        self.library_card = QFrame()
        self.library_card.setObjectName("library_card")
        # scoped to the card: an unscoped QFrame rule also boxes every
        # QLabel inside it (QLabel is a QFrame)
        self.library_card.setStyleSheet(f"""
            QFrame#library_card {{
                background: {COLORS['surface']};
                border: 1px solid {COLORS['border']};
                border-radius: 12px;
            }}
        """)
        library_card_layout = QVBoxLayout(self.library_card)
        library_card_layout.setContentsMargins(16, 14, 16, 14)
        library_card_layout.setSpacing(8)
        self._section_title(library_card_layout, "Library")

        lib_btn_row = QHBoxLayout()
        lib_btn_row.setSpacing(8)
        lib_btn_row.setContentsMargins(0, 0, 0, 0)

        self.fav_btn = QPushButton("☆  Favorite")
        self.fav_btn.setFont(QFont("DM Sans", 11))
        self.fav_btn.setCheckable(False)
        self.fav_btn.clicked.connect(self._on_favorite_clicked)
        lib_btn_row.addWidget(self.fav_btn)

        self.hide_btn = QPushButton("⊘  Hide")
        self.hide_btn.setFont(QFont("DM Sans", 11))
        self.hide_btn.setCheckable(False)
        self.hide_btn.clicked.connect(self._on_hide_clicked)
        lib_btn_row.addWidget(self.hide_btn)

        library_card_layout.addLayout(lib_btn_row)

        self.track_versions_btn = QPushButton("🔔  Track Version Updates…")
        self.track_versions_btn.setFont(QFont("DM Sans", 11))
        self.track_versions_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                color: {COLORS['text_muted']};
                padding: 7px 10px;
                text-align: left;
            }}
            QPushButton:hover {{
                color: {COLORS['text']};
                background: {COLORS['surface3']};
            }}
        """)
        self.track_versions_btn.clicked.connect(self._on_track_versions_clicked)
        library_card_layout.addWidget(self.track_versions_btn)
        self.edit_versions_btn = QPushButton("🏷  Edit Versions…")
        self.edit_versions_btn.setFont(QFont("DM Sans", 11))
        self.edit_versions_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                color: {COLORS['text_muted']};
                padding: 7px 10px;
                text-align: left;
            }}
            QPushButton:hover {{
                color: {COLORS['text']};
                background: {COLORS['surface3']};
            }}
        """)
        self.edit_versions_btn.clicked.connect(self._on_edit_versions_clicked)
        library_card_layout.addWidget(self.edit_versions_btn)

        self.edit_metadata_btn = QPushButton("✏️  Edit Metadata…")
        self.edit_metadata_btn.setFont(QFont("DM Sans", 11))
        self.edit_metadata_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                color: {COLORS['text_muted']};
                padding: 7px 10px;
                text-align: left;
            }}
            QPushButton:hover {{
                color: {COLORS['text']};
                background: {COLORS['surface3']};
            }}
        """)
        self.edit_metadata_btn.clicked.connect(self._on_edit_metadata_clicked)
        library_card_layout.addWidget(self.edit_metadata_btn)

        self.add_to_collection_btn = QPushButton("➕  Add to Collection…")
        self.add_to_collection_btn.setFont(QFont("DM Sans", 11))
        self.add_to_collection_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                color: {COLORS['text_muted']};
                padding: 7px 10px;
                text-align: left;
            }}
            QPushButton:hover {{
                color: {COLORS['text']};
                background: {COLORS['surface3']};
            }}
        """)
        self.add_to_collection_btn.clicked.connect(self._on_add_to_collection_clicked)
        library_card_layout.addWidget(self.add_to_collection_btn)

        # Only shown when the game's folder/file is no longer on the NAS.
        self.remove_missing_btn = QPushButton("🗑  Remove from Library…")
        self.remove_missing_btn.setFont(QFont("DM Sans", 11))
        self.remove_missing_btn.setToolTip("This game is no longer on your NAS")
        self.remove_missing_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(248,113,113,0.08);
                border: 1px solid rgba(248,113,113,0.45);
                border-radius: 8px;
                color: {COLORS['danger']};
                padding: 7px 10px;
                text-align: left;
            }}
            QPushButton:hover {{ background: rgba(248,113,113,0.16); }}
        """)
        self.remove_missing_btn.clicked.connect(self._on_remove_missing_clicked)
        self.remove_missing_btn.hide()
        library_card_layout.addWidget(self.remove_missing_btn)

        # ── Wishlist-mode actions — same card, different buttons. Built
        # here (not lazily) so _apply_mode_visibility() can just toggle
        # .show()/.hide() like every other mode-gated widget rather than
        # constructing/destroying widgets on every load.
        self.wishlist_edit_btn = QPushButton("✏️  Edit Wishlist Item…")
        self.wishlist_edit_btn.setFont(QFont("DM Sans", 11))
        self.wishlist_edit_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                color: {COLORS['text_muted']};
                padding: 7px 10px;
                text-align: left;
            }}
            QPushButton:hover {{
                color: {COLORS['text']};
                background: {COLORS['surface3']};
            }}
        """)
        self.wishlist_edit_btn.clicked.connect(self._on_wishlist_edit_clicked)
        library_card_layout.addWidget(self.wishlist_edit_btn)

        # Same look as Edit; fetches art / details / trailer again now
        self.wishlist_refresh_btn = QPushButton("🔄  Refresh Metadata")
        self.wishlist_refresh_btn.setFont(QFont("DM Sans", 11))
        self.wishlist_refresh_btn.setStyleSheet(self.wishlist_edit_btn.styleSheet())
        self.wishlist_refresh_btn.clicked.connect(self._on_wishlist_refresh_clicked)
        library_card_layout.addWidget(self.wishlist_refresh_btn)

        self.wishlist_remove_btn = QPushButton("✕  Remove from Wishlist")
        self.wishlist_remove_btn.setFont(QFont("DM Sans", 11))
        self.wishlist_remove_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                border: 1px solid rgba(248,113,113,0.3);
                border-radius: 8px;
                color: {COLORS['danger']};
                padding: 7px 10px;
                text-align: left;
            }}
            QPushButton:hover {{
                background: rgba(248,113,113,0.08);
                border-color: {COLORS['danger']};
                color: #fca5a5;
            }}
        """)
        self.wishlist_remove_btn.clicked.connect(self._on_wishlist_remove_clicked)
        library_card_layout.addWidget(self.wishlist_remove_btn)

        self.right_layout.addWidget(self.library_card)

        # Install card
        self.install_card = QFrame()
        self.install_card.setObjectName("install_card")
        # scoped to the card: an unscoped QFrame rule also boxes every
        # QLabel inside it (QLabel is a QFrame)
        self.install_card.setStyleSheet(f"""
            QFrame#install_card {{
                background: {COLORS['surface']};
                border: 1px solid {COLORS['border']};
                border-radius: 12px;
            }}
        """)
        install_card_layout = QVBoxLayout(self.install_card)
        install_card_layout.setContentsMargins(16, 14, 16, 16)
        install_card_layout.setSpacing(10)
        # No title / "Detected type" any more: the card only appears when
        # there's something to act on (the launcher-missing warning and its
        # Open Folder button) — see _load_action_buttons().

        # Tag info label (shows detected type)
        self.tag_info_label = QLabel("")      # kept for old callers; never shown
        self.tag_info_label.hide()

        self.install_btn = QPushButton("↓  Install Game")
        self.install_btn.setFont(QFont("Rajdhani", 13, QFont.Weight.Bold))
        self.install_btn.setStyleSheet(accent_button_style())
        self.install_btn.setMinimumHeight(44)
        self.install_btn.clicked.connect(self._on_install_clicked)
        self.header_actions_layout.addWidget(self.install_btn)

        # Already have it set up outside VaultPlay (or lost the DB entry)?
        # Re-create the install record from an existing install folder,
        # wine prefix and/or .desktop file. Only visible when not installed.
        self.locate_btn = QPushButton("📂  Already installed? Locate Game…")
        self.locate_btn.setFont(QFont("DM Sans", 11))
        # near-opaque so it reads over any banner
        self.locate_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(26,30,42,0.92);
                border: 1px solid rgba(255,255,255,0.12);
                border-radius: 8px;
                color: #d1d5db;
                padding: 8px 16px;
                min-height: 26px;
            }}
            QPushButton:hover {{
                color: {COLORS['text']};
                background: {COLORS['surface3']};
            }}
        """)
        self.locate_btn.clicked.connect(self._on_locate_clicked)
        self.header_actions_layout.addWidget(self.locate_btn)

        # Launch button + Cogwheel Menu button, side by side (Blizzard-style —
        # see Cogwheel Menu spec). Cogwheel only ever shows for installed
        # games, launch-detected or not (the warning state still needs it,
        # to fix paths for an install VaultPlay didn't detect itself).
        launch_row = self.header_actions_layout    # header, beside Install/Locate

        self.launch_btn = QPushButton("▶  Play")
        self.launch_btn.setFont(QFont("Rajdhani", 13, QFont.Weight.Bold))
        self.launch_btn.setStyleSheet(accent_button_style())
        self.launch_btn.setMinimumHeight(44)
        self.launch_btn.setMinimumWidth(138)
        self.launch_btn.clicked.connect(self._on_launch_clicked)
        self.launch_btn.hide()
        launch_row.addWidget(self.launch_btn, 0)

        self.manage_btn = QPushButton("Manage Install")
        self.manage_btn.setMinimumHeight(44)
        self.manage_btn.clicked.connect(lambda: self.cogwheel_btn._open_manage_install(db.get_game(self._game_id)))
        self.manage_btn.hide()
        launch_row.addWidget(self.manage_btn)
        self.cogwheel_btn = CogwheelButton()
        self.cogwheel_btn.game_changed.connect(self._on_cogwheel_changed)
        self.cogwheel_btn.debug_launch_requested.connect(self._on_debug_launch_requested)
        self.cogwheel_btn.force_quit_requested.connect(self.force_quit_requested)
        self.cogwheel_btn.hide()
        self.cogwheel_btn.setFixedSize(44, 44)      # match the Launch button's height
        launch_row.addWidget(self.cogwheel_btn, 0)
        launch_row.addStretch(1)

        # Shown when game is installed but exe_path is empty/missing
        self.exe_missing_label = QLabel(
            "⚠ Launch exe not detected — open the game folder to run manually."
        )
        self.exe_missing_label.setFont(QFont("DM Sans", 10))
        self.exe_missing_label.setStyleSheet(
            f"color: {COLORS['accent']}; background: transparent;")
        self.exe_missing_label.setWordWrap(True)
        self.exe_missing_label.hide()
        install_card_layout.addWidget(self.exe_missing_label)

        self.open_folder_btn = QPushButton("📁  Open Game Folder")
        self.open_folder_btn.setFont(QFont("DM Sans", 11))
        self.open_folder_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                color: {COLORS['text_muted']};
                padding: 8px 14px;
            }}
            QPushButton:hover {{
                color: {COLORS['text']};
                background: {COLORS['surface3']};
            }}
        """)
        self.open_folder_btn.clicked.connect(self._on_open_folder)
        self.open_folder_btn.hide()
        install_card_layout.addWidget(self.open_folder_btn)

        # In the header, right of the cogwheel. Near-opaque so it reads
        # over any banner.
        self.uninstall_btn = QPushButton("✕  Uninstall")
        self.uninstall_btn.setFont(QFont("DM Sans", 11))
        self.uninstall_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(26,30,42,0.92);
                border: 1px solid rgba(248,113,113,0.45);
                border-radius: 8px;
                color: {COLORS['danger']};
                padding: 7px 16px;
                min-height: 28px;
            }}
            QPushButton:hover {{
                background: rgba(248,113,113,0.08);
                border-color: {COLORS['danger']};
                color: #fca5a5;
            }}
        """)
        self.uninstall_btn.clicked.connect(self._on_uninstall_clicked)
        self.uninstall_btn.hide()
        self.header_actions_layout.insertWidget(
            self.header_actions_layout.count() - 1, self.uninstall_btn)

        self.right_layout.addWidget(self.install_card)

        # ── Notes Card — last in the right column, per Game Detail UI ──────────
        # Layout spec (the newer, cross-feature-aware source of truth —
        # supersedes Per-Game Notes' own older "inside the Info Card" note).
        # Plain freetext, no formatting/markdown. Starts read-only showing
        # either the saved text or a muted placeholder; Edit switches it to
        # an editable QTextEdit and the button becomes Save.
        self.notes_card = QFrame()
        self.notes_card.setObjectName("notes_card")
        # scoped to the card: an unscoped QFrame rule also boxes every
        # QLabel inside it (QLabel is a QFrame)
        self.notes_card.setStyleSheet(f"""
            QFrame#notes_card {{
                background: {COLORS['surface']};
                border: 1px solid {COLORS['border']};
                border-radius: 12px;
            }}
        """)
        notes_card_layout = QVBoxLayout(self.notes_card)
        notes_card_layout.setContentsMargins(16, 14, 16, 14)
        notes_card_layout.setSpacing(8)
        self._section_title(notes_card_layout, "Notes")

        self.notes_edit = QTextEdit()
        self.notes_edit.setFixedHeight(120)
        self.notes_edit.setReadOnly(True)
        self.notes_edit.setPlaceholderText("Add notes…")
        self.notes_edit.setStyleSheet(f"""
            QTextEdit {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                color: {COLORS['text']};
                padding: 8px 10px;
                font-family: 'DM Sans';
                font-size: 12px;
            }}
        """)
        notes_card_layout.addWidget(self.notes_edit)

        self.notes_edit_btn = QPushButton("✎  Edit")
        self.notes_edit_btn.setFont(QFont("DM Sans", 11))
        self.notes_edit_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                color: {COLORS['text_muted']};
                padding: 7px 14px;
            }}
            QPushButton:hover {{
                color: {COLORS['text']};
                background: {COLORS['surface3']};
            }}
        """)
        self.notes_edit_btn.clicked.connect(self._on_notes_edit_save_clicked)
        notes_card_layout.addWidget(self.notes_edit_btn)

        self.right_layout.addWidget(self.notes_card)

        # Interface Scale → Game Page (ui/scaling.py): each part scales its
        # own text and fixed sizes; the banner and media viewer resize
        # themselves (HeroBanner / MediaGalleryWidget.apply_scale).
        from ui import scaling
        scaling.mark_area(self.hero_content, "detail_header")
        scaling.mark_area(self.tags_card, "detail_tags")
        for w in (self._about_title, self.desc_label, self.rawg_credit):
            scaling.mark_area(w, "detail_about")
        scaling.mark_area(self.info_card, "detail_info")
        scaling.mark_area(self.library_card, "detail_library")
        scaling.mark_area(self.install_card, "detail_library")
        scaling.mark_area(self.notes_card, "detail_notes")
        scaling.on_change("scale_detail_panel_width", self._apply_panel_width)
        self._apply_panel_width()

        main_layout.addWidget(left, 1)
        main_layout.addWidget(right, 0, Qt.AlignmentFlag.AlignTop)

        body_layout.addWidget(main_section, 1)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

    def _apply_panel_width(self):
        from ui import scaling
        self._right_col.setFixedWidth(round(300 * scaling.factor("scale_detail_panel_width")))

    def _section_title(self, layout, text: str) -> QLabel:
        lbl = QLabel(text.upper())
        lbl.setFont(QFont("DM Mono", 9, QFont.Weight.DemiBold))
        lbl.setStyleSheet(f"color: {COLORS['text_muted']}; letter-spacing: 2px; "
                          "padding: 0 0 8px 0; background: transparent;")
        layout.addWidget(lbl)
        return lbl

    def _tag(self, text: str, color: str = None, bg: str = None) -> QLabel:
        tag = QLabel(text)
        tag.setFont(QFont("DM Mono", 9))
        c = color or COLORS["text_dim"]
        b = bg or "rgba(255,255,255,0.07)"
        # Use setStyleSheet with simple concatenation to avoid f-string parse issues
        tag.setStyleSheet(
            "QLabel { color: " + c + "; background: " + b + "; "
            "border: 1px solid rgba(255,255,255,0.1); "
            "border-radius: 4px; padding: 2px 8px; }"
        )
        return tag

    # ── Mode-gated visibility ─────────────────────────────────────────────

    def refresh_proton_notice(self):
        if self._mode != "game" or not self._game_id:
            return
        game = db.get_game(self._game_id)
        if game:
            # Refresh the badge and the info card without reloading media
            # or replacing notes being edited.
            self._load_game_info(game)
            self.extras.show_changes(game)

    def _compatibility(self):
        from ui.install.compatibility_dialog import open_report
        if self._game_id:
            open_report(self, db.get_game(self._game_id), detail=True)

    def _neighbor(self, delta, navigate=True):
        library = getattr(self.window(), "library_view", None)
        if not library or self._mode != "game":
            return False
        ids = [g["id"] for g in library._filtered]
        if self._game_id not in ids:
            return False
        index = ids.index(self._game_id) + delta
        if not 0 <= index < len(ids):
            return False
        if navigate:
            library.game_selected.emit(ids[index])
        return True

    def _apply_mode_visibility(self):
        """
        Show/hide every section that only makes sense for one of the two
        modes. Called once per load, right after self._mode is set, before
        either load path populates its own content — keeps "what's visible
        in this mode" defined in exactly one place instead of scattered
        across load_game()/load_wishlist_item().
        """
        is_game = (self._mode == "game")

        self.manage_btn.hide()
        self.play_summary.setVisible(is_game)
        self.compatibility_btn.hide()
        self.profiles_btn.hide()
        for delta, button in self.neighbors.items():
            button.setVisible(is_game)
            button.setEnabled(self._neighbor(delta, False))
        self.back_btn.setText("← Back to Library" if is_game else "← Back to Wishlist")

        # Library card: favorite/hide/track/edit-metadata/add-to-collection
        # vs. edit-wishlist-item/remove-from-wishlist.
        self.fav_btn.setVisible(is_game)
        self.hide_btn.setVisible(is_game)
        self.track_versions_btn.setVisible(is_game)
        self.edit_versions_btn.setVisible(is_game)
        if not is_game:
            self.remove_missing_btn.hide()
        self.edit_metadata_btn.setVisible(is_game)
        self.add_to_collection_btn.setVisible(is_game)
        self.wishlist_edit_btn.setVisible(not is_game)
        self.wishlist_refresh_btn.setVisible(not is_game)
        self.wishlist_remove_btn.setVisible(not is_game)

        # Sections with no wishlist-side equivalent at all.
        self.tags_card.setVisible(is_game)
        self.extras.setVisible(is_game)
        if not is_game:
            self.install_card.hide()          # game mode: _load_action_buttons decides
        self.header_actions.setVisible(is_game)
        self._about_title.setVisible(is_game)
        self.desc_label.setVisible(is_game)
        try:
            _rawg_on = bool(db.get_setting("rawg_api_key", "").strip()) and \
                db.get_setting("rawg_auto_fill", "true") == "true"
        except Exception:
            _rawg_on = False
        self.rawg_credit.setVisible(is_game and _rawg_on)

    def _reset_art(self):
        """Clear hero + cover back to the empty placeholder. Called on every
        load so a game with no art never inherits the previous page's art."""
        self.hero._bg_pix = None
        self.hero.update()
        self.cover_img.setPixmap(QPixmap())
        self.cover_img.setStyleSheet(f"""
            background: {COLORS['surface2']};
            border: 2px solid rgba(255,255,255,0.12);
            border-radius: 8px;
        """)

    def _reset_art_cover_only(self):
        self.cover_img.setPixmap(QPixmap())
        self.cover_img.setStyleSheet(f"""
            background: {COLORS['surface2']};
            border: 2px solid rgba(255,255,255,0.12);
            border-radius: 8px;
        """)


