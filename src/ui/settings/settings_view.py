"""
ui/settings/settings_view.py — Settings screen for VaultPlay

Settings pages share a searchable sidebar and save controls as they change.
"""


from ui.widgets import SettingsToggle
import logging
from core.paths import resource_dirs

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFrame, QLineEdit, QComboBox, QSpinBox, QStackedWidget, QScrollArea
)
from PyQt6.QtCore import Qt, pyqtSignal, QSignalBlocker
from PyQt6.QtGui import QFont

import db
from ui.style import COLORS

log = logging.getLogger(__name__)

from ui.settings.widgets import SettingsRow, PathEdit
from ui.settings.nas import NasPathsPageMixin
from ui.settings.categories import CategoriesPageMixin
from ui.settings.emulation import EmulationPageMixin
from ui.settings.folders import GamesFoldersPageMixin
from ui.settings.tags import TagsPageMixin
from ui.settings.wine import ApiWinePageMixin
from ui.settings.appearance import AppearancePageMixin
from ui.settings.scan import ScanCachePageMixin
from ui.settings.versions import VersionTrackingPageMixin
from ui.settings.about import AboutPageMixin
from ui.settings.controller import ControllerPageMixin


# ── App version ────────────────────────────────────────────────────────────
# Single source of truth: the VERSION file at the app root, written by the
# release workflow from the git tag at build time (see
# .github/workflows/release.yml + scripts/build_appimage.sh, which copy it
# into AppDir/usr/bin/VERSION so it ships inside the AppImage). Falls back
# to "0.0.0-dev" when running straight from a source checkout with no
# VERSION file present — the normal dev workflow.

def _load_app_version() -> str:
    for root in resource_dirs():
        p = root / "VERSION"
        try:
            if p.exists():
                v = p.read_text().strip()
                if v:
                    return v
        except OSError:
            continue
    return "0.0.0-dev"

class SettingsView(
    NasPathsPageMixin,
    CategoriesPageMixin,
    EmulationPageMixin,
    GamesFoldersPageMixin,
    TagsPageMixin,
    ApiWinePageMixin,
    AppearancePageMixin,
    ScanCachePageMixin,
    VersionTrackingPageMixin,
    AboutPageMixin,
    ControllerPageMixin,
    QWidget,
):
    back_requested    = pyqtSignal()
    nas_path_changed  = pyqtSignal(str)   # new NAS path → reconcile the library
    rescan_requested  = pyqtSignal(str)   # same path → rescan only, no clear
    full_rescan_requested = pyqtSignal(str)
    reload_requested  = pyqtSignal()      # just refresh library display, no scan
    bulk_metadata_refresh_requested = pyqtSignal(list)   # game ids to re-match

    def __init__(self, parent=None):
        super().__init__(parent)
        self._widgets = {}   # key → widget for reading values
        # Controller Support (Phase B) — the ring always tracks the active
        # nav page (self._current_page), so there's no separate focus index
        # to keep in sync; _show_page() is the one place that paints it.
        self._ctrl_focus_visible = False
        # Controller Support — two focus levels: the nav list itself, and
        # (once the user dives in with "right") the current page's own
        # controls, navigated via Qt's native focus chain. See
        # controller_move()/_focus_first_in_page() below.
        self._ctrl_in_content = False
        # One FocusRing overlay per page's QScrollArea (see ui/focus_ring.py)
        self._rings = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Back bar
        back_bar = QWidget()
        back_bar.setFixedHeight(44)
        back_bar.setStyleSheet(f"background: {COLORS['surface']}; border-bottom: 1px solid {COLORS['border']};")
        back_layout = QHBoxLayout(back_bar)
        back_layout.setContentsMargins(20, 0, 20, 0)
        back_btn = QPushButton("← Back to Library")
        back_btn.setFont(QFont("DM Sans", 11))
        back_btn.setStyleSheet(f"""
            QPushButton {{ background: transparent; border: none; color: {COLORS['text_muted']}; padding: 0; }}
            QPushButton:hover {{ color: {COLORS['text']}; }}
        """)
        back_btn.clicked.connect(self.back_requested)
        back_layout.addWidget(back_btn)
        back_layout.addStretch()
        self.search_settings = QLineEdit()
        self.search_settings.setClearButtonEnabled(True)
        self.search_settings.setPlaceholderText("Find a setting…")
        self.search_settings.setFixedWidth(242)
        back_layout.addWidget(self.search_settings)
        root.addWidget(back_bar)

        # Main two-column layout
        main = QHBoxLayout()
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(0)
        root.addLayout(main, 1)

        # Left nav
        self.nav = QWidget()
        self.nav.setFixedWidth(208)
        self.nav.setStyleSheet(f"background: {COLORS['surface']}; border-right: 1px solid {COLORS['border']};")
        nav_layout = QVBoxLayout(self.nav)
        nav_layout.setContentsMargins(8, 12, 8, 12)
        nav_layout.setSpacing(3)

        self._nav_items = []
        self._pages_stack = QStackedWidget()

        nav_defs = [
            ("🗄  NAS Connection", self._build_nas_page),
            ("📁  Paths",          self._build_paths_page),
            ("🗂  Categories",     self._build_categories_page),
            ("\U0001F579  Emulation",      self._build_emulation_page),
            ("\U0001F4C2  Games Folders", self._build_games_folders_page),
            ("🏷  Tags",           self._build_tags_page),
            ("🔑  API Keys",       self._build_api_page),
            ("🍷  Wine / Lutris",  self._build_wine_page),
            ("🎨  Appearance",     self._build_appearance_page),
            ("🔄  Scan & Cache",   self._build_scan_page),
            ("🔔  Version Tracking", self._build_version_tracking_page),
            ("🎮  Controller",      self._build_controller_page),
            ("ℹ  About",           self._build_about_page),
        ]

        for i, (label, builder) in enumerate(nav_defs):
            btn = QPushButton(label.split("  ", 1)[-1].replace("&", "&&"))
            btn.setFont(QFont("DM Sans", 11))
            btn.setCheckable(False)
            btn.setProperty("page_idx", i)
            btn.clicked.connect(lambda _, idx=i: self._show_page(idx))
            btn.setStyleSheet(self._nav_style(False))
            self._nav_items.append(btn)
            nav_layout.addWidget(btn)
            page = builder()
            self._pages_stack.addWidget(page)

        # About is always the last nav item — stored so app_update
        # notification clicks (see main_window._on_notification_navigate)
        # can jump straight to it via show_about() below.
        self._about_page_index = len(nav_defs) - 1

        nav_layout.addStretch()
        self.nav_scroll = QScrollArea()
        self.nav_scroll.setWidget(self.nav)
        self.nav_scroll.setFixedWidth(222)
        self.nav_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.nav_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav_scroll.setWidgetResizable(True)
        self.nav_scroll.setStyleSheet(f"background:{COLORS['surface']};")
        main.addWidget(self.nav_scroll)
        self.search_settings.textChanged.connect(self._search_settings)
        main.addWidget(self._pages_stack, 1)

        self._current_page = 0
        self._show_page(0)

        # Settings → Appearance → Interface Scale → Settings Text
        from ui import scaling
        scaling.mark_area(self, "settings")

    def load_settings(self):
        """Reload all widget values from DB."""
        s = db.get_all_settings()
        for key, widget in self._widgets.items():
            # Unsaved toggles already hold their declared defaults.
            if key not in s and isinstance(widget, SettingsToggle):
                continue
            val = s.get(key, "")
            if isinstance(widget, QLineEdit):
                widget.setText(val)
            elif isinstance(widget, PathEdit) and key in s:
                with QSignalBlocker(widget.edit):
                    widget.edit.setText(val)
            elif isinstance(widget, QSpinBox) and key in s and val.isdecimal():
                with QSignalBlocker(widget):
                    widget.setValue(int(val))
            elif isinstance(widget, SettingsToggle):
                widget.set_checked(val == "true")
            elif isinstance(widget, QComboBox):
                idx = widget.findData(val)
                if idx >= 0:
                    widget.setCurrentIndex(idx)
        if hasattr(self, "_sync_trailer_toggles"):
            self._sync_trailer_toggles()      # mute-on-autoplay follows autoplay
        if hasattr(self, "_sync_fade_enabled"):
            self._sync_fade_enabled()         # fade sliders only for "Bottom fade"
        if getattr(self, "_scale_sliders", None):
            from ui import scaling
            for key, sl in self._scale_sliders.items():
                sl.setValue(scaling.percent(key))   # (only commits on user action)

        # Refresh NAS path edit (stored as instance var, not in _widgets)
        if hasattr(self, "nas_path_edit"):
            self.nas_path_edit.setText(s.get("nas_path", ""))

        # Refresh API key edits
        if hasattr(self, "_api_key_edits"):
            for key, edit in self._api_key_edits.items():
                edit.setText(s.get(key, ""))

        # Refresh install path list
        if hasattr(self, "path_list_widget"):
            self.path_list_widget.refresh()

        # Refresh category list
        if hasattr(self, "cat_list_layout"):
            self._refresh_category_list()

        # Refresh tags list
        if hasattr(self, "tags_active_layout"):
            self._refresh_tags_list()

        # Refresh emulator list
        if hasattr(self, "emu_list_layout"):
            self._refresh_emulation_list()

        # Refresh games folders list
        if hasattr(self, "gf_list_layout"):
            self._refresh_games_folders()

        # Refresh last scan result label
        if hasattr(self, "_last_scan_desc_lbl"):
            self._last_scan_desc_lbl.setText(s.get("last_scan_result", "Never scanned"))

        # Refresh ProtonDB status label
        self._refresh_pdb_status_label()

        # Refresh redistributables status
        self._refresh_steamcmd_status()
        self._refresh_redist_stats()

        # Refresh version tracking status
        self._refresh_version_status_label()
        if hasattr(self, "_ver_sites_container"):
            self._refresh_version_sites()

        # Refresh trailer detection status
        self._refresh_steam_fill_stats()
        self._refresh_rawg_stats()
        self._refresh_trailer_stats()

        # Refresh AppImage Self-Update Check status
        if hasattr(self, "update_last_checked_lbl"):
            self._refresh_update_status_from_settings()

        # Refresh Controller status (connect/disconnect may have happened
        # while this page wasn't the one showing)
        self._refresh_controller_status()

    def show_about(self):
        """Jump directly to the About page — used when an app_update
        notification is clicked (see main_window._on_notification_navigate)."""
        self.search_settings.clear()
        self._show_page(self._about_page_index)

    def _search_settings(self, text):
        words = text.casefold().split()
        first = None
        for i, btn in enumerate(self._nav_items):
            page = self._pages_stack.widget(i)
            labels = page.findChildren(QLabel)
            matches = [w for w in labels if all(word in w.text().casefold() for word in words)]
            match = bool(matches) or all(word in btn.text().casefold() for word in words)
            btn.setVisible(match)
            if match and first is None:
                first = i
                if words:
                    self._show_page(i)
                    if matches and isinstance(page, QScrollArea):
                        page.ensureWidgetVisible(matches[0])
        self.search_settings.setToolTip("No matching settings" if first is None else "")
        self.search_settings.setStyleSheet(f"border:1px solid {COLORS['danger']};" if first is None else "")

    def _show_page(self, idx: int):
        if idx != self._current_page:
            # Controller Support — a focused control from the PREVIOUS
            # page is meaningless (and may soon be hidden/destroyed) once
            # we've actually switched pages; a same-page call (used just
            # to repaint the nav ring after diving in/out of content)
            # must NOT reset this.
            self._ctrl_in_content = False
            if self._pages_stack.widget(idx) is self._scan_page:
                self._refresh_cache_size()
        self.nav_scroll.ensureWidgetVisible(self._nav_items[idx])
        self._current_page = idx
        self._pages_stack.setCurrentIndex(idx)
        if not self._ctrl_in_content:
            self._ctrl_hide_rings()
        for i, btn in enumerate(self._nav_items):
            nav_focused = (self._ctrl_focus_visible
                          and not self._ctrl_in_content and i == idx)
            btn.setStyleSheet(self._nav_style(i == idx, focused=nav_focused))

    def _nav_style(self, active: bool, focused: bool = False) -> str:
        if active:
            base = f"""
                QPushButton {{
                    background: rgba(232,199,106,0.13);
                    border: none;
                    border-left: 2px solid {COLORS['accent']};
                    color: {COLORS['accent']};
                    padding: 10px 14px; border-radius: 7px;
                    text-align: left;
                    font-weight: 500;
                }}
            """
        else:
            base = f"""
                QPushButton {{
                    background: transparent;
                    border: none;
                    border-left: 2px solid transparent;
                    color: {COLORS['text_muted']};
                    padding: 10px 14px; border-radius: 7px;
                    text-align: left;
                }}
                QPushButton:hover {{
                    background: {COLORS['surface2']};
                    color: {COLORS['text']};
                }}
            """
        if focused:
            # Controller Support (Phase B) — overlaid last so it wins the
            # cascade; a full border reads clearly as "focused" without
            # needing to preserve the active row's border-left-only look.
            base += f"QPushButton {{ border: 2px solid {COLORS['accent']}; }}"
        return base

    def _scrollable_page(self, title: str) -> tuple[QScrollArea, QVBoxLayout]:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        container = QWidget()
        container.setStyleSheet(f"background: {COLORS['bg']};")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(32, 26, 32, 32)
        layout.setSpacing(0)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        title_lbl = QLabel(title)
        title_lbl.setFont(QFont("Rajdhani", 22, QFont.Weight.Bold))
        title_lbl.setStyleSheet(f"color: {COLORS['text']};")
        layout.addWidget(title_lbl)
        layout.addSpacing(16)

        scroll.setWidget(container)
        return scroll, layout

    def _make_setting_row(self, layout, key: str, label: str, desc: str,
                          widget: QWidget):
        row = SettingsRow(label, desc)
        row.add_control(widget)
        layout.addWidget(row)
        self._widgets[key] = widget

    def _save(self, key: str, value: str):
        db.set_setting(key, value)

    # ── About / Version ──────────────────────────────────────────────────────
    APP_VERSION = _load_app_version()
