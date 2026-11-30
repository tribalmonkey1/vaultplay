"""
ui/settings_view.py — Settings screen for VaultPlay

Six sections navigable via left nav:
  NAS Connection / Paths / API Keys / Wine+Lutris / Appearance / Scan & Cache
All settings save immediately on change.
"""


# ── AppImage path fix ─────────────────────────────────────────────────────────
import sys as _sys, os as _os
_appdir = _os.environ.get("APPDIR", "")
if _appdir:
    _bin = _os.path.join(_appdir, "usr", "bin")
    if _bin not in _sys.path:
        _sys.path.insert(0, _bin)
_here = _os.path.dirname(_os.path.abspath(__file__))
if _here not in _sys.path:
    _sys.path.insert(0, _here)
# Also add parent (for ui/ subpackage files to find top-level modules)
_parent = _os.path.dirname(_here)
if _parent not in _sys.path:
    _sys.path.insert(0, _parent)
# ─────────────────────────────────────────────────────────────────────────────

from utils import utcnow as _utcnow
from ui.widgets import SettingsToggle
from utils import safe_get as _safe_get
import logging
from pathlib import Path

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFrame, QLineEdit, QComboBox, QStackedWidget, QScrollArea,
    QFileDialog, QSizePolicy, QCheckBox, QAbstractButton, QApplication,
    QGridLayout
)
from PyQt6.QtCore import Qt, pyqtSignal, QTimer, QPoint
from PyQt6.QtGui import QFont, QColor

import json
import db
import dbsafety
import platforms
import emulators
import protondb as protondb_mod
import scanner
import update_check
from ui.style import COLORS, accent_button_style

log = logging.getLogger(__name__)


# ── App version ────────────────────────────────────────────────────────────
# Single source of truth: the VERSION file at the app root, written by the
# release workflow from the git tag at build time (see
# .github/workflows/release.yml + scripts/build_appimage.sh, which copy it
# into AppDir/usr/bin/VERSION so it ships inside the AppImage). Falls back
# to "0.0.0-dev" when running straight from a source checkout with no
# VERSION file present — the normal dev workflow.

def _load_app_version() -> str:
    candidates = []
    appdir = _os.environ.get("APPDIR", "")
    if appdir:
        candidates.append(Path(appdir) / "usr" / "bin" / "VERSION")
    # Dev/source run: this file lives at src/ui/settings_view.py, so
    # parent.parent is src/ — VERSION isn't there, it's one level above
    # that at the repo root, hence parent.parent.parent below. Both are
    # checked since AppImage builds flatten ui/ alongside VERSION under
    # usr/bin/, while a source checkout keeps the repo-root VERSION file
    # two directories up from this file.
    candidates.append(Path(__file__).resolve().parent.parent / "VERSION")
    candidates.append(Path(__file__).resolve().parent.parent.parent / "VERSION")
    for p in candidates:
        try:
            if p.exists():
                v = p.read_text().strip()
                if v:
                    return v
        except OSError:
            continue
    return "0.0.0-dev"


# ── Small reusable widgets ────────────────────────────────────────────────────

class SettingsRow(QWidget):
    def __init__(self, label: str, description: str = "", parent=None):
        super().__init__(parent)
        # Single outer vertical layout: [content row] + [separator]
        outer = QVBoxLayout(self)
        outer.setSpacing(0)
        outer.setContentsMargins(0, 0, 0, 0)

        # Content row
        content = QWidget()
        content.setStyleSheet("background: transparent;")
        row_layout = QHBoxLayout(content)
        row_layout.setContentsMargins(0, 12, 0, 12)
        row_layout.setSpacing(16)

        info = QVBoxLayout()
        info.setSpacing(2)
        info.setContentsMargins(0, 0, 0, 0)

        lbl = QLabel(label)
        lbl.setFont(QFont("DM Sans", 13, QFont.Weight.Medium))
        lbl.setStyleSheet(f"color: {COLORS['text']}; background: transparent;")
        info.addWidget(lbl)

        if description:
            desc = QLabel(description)
            desc.setFont(QFont("DM Sans", 10))
            desc.setStyleSheet(
                f"color: {COLORS['text_muted']}; background: transparent;")
            desc.setWordWrap(True)
            info.addWidget(desc)

        row_layout.addLayout(info, 1)

        self.control_layout = QHBoxLayout()
        self.control_layout.setContentsMargins(0, 0, 0, 0)
        self.control_layout.setSpacing(6)
        row_layout.addLayout(self.control_layout)

        outer.addWidget(content)

        # Separator
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFixedHeight(1)
        sep.setStyleSheet("background: rgba(255,255,255,0.04); border: none;")
        outer.addWidget(sep)

    def add_control(self, widget: QWidget):
        self.control_layout.addWidget(widget)


class PathEdit(QWidget):
    changed = pyqtSignal(str)

    def __init__(self, value: str = "", placeholder: str = "", parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.edit = QLineEdit(value)
        self.edit.setPlaceholderText(placeholder)
        self.edit.setFont(QFont("DM Mono", 10))
        self.edit.setStyleSheet(f"color: {COLORS['accent2']}; min-width: 220px;")
        self.edit.textChanged.connect(self.changed)
        layout.addWidget(self.edit)

        browse = QPushButton("…")
        browse.setFixedSize(30, 30)
        browse.setFont(QFont("DM Sans", 12))
        browse.setToolTip("Browse…")
        browse.clicked.connect(self._browse)
        layout.addWidget(browse)

    def _browse(self):
        path = QFileDialog.getExistingDirectory(self, "Select Folder",
                                                self.edit.text())
        if path:
            self.edit.setText(path)

    @property
    def text(self) -> str:
        return self.edit.text()


class SectionHeader(QWidget):
    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 4)
        layout.setSpacing(0)

        lbl = QLabel(text.upper())
        lbl.setFont(QFont("DM Mono", 9))
        lbl.setStyleSheet(f"color: {COLORS['text_muted']}; letter-spacing: 2px;")
        layout.addWidget(lbl)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"background: {COLORS['border']}; border: none; max-height: 1px;")
        layout.addWidget(sep)


class FilePathEdit(QWidget):
    """Line edit + Browse button for picking a single FILE (an emulator
    binary). `committed` fires with the new text only when the value actually
    changed - after typing + leaving the field, or after browsing - because
    editingFinished fires on every focus loss, changed or not."""
    committed = pyqtSignal(str)

    def __init__(self, value: str = "", placeholder: str = "", parent=None):
        super().__init__(parent)
        self._saved = value or ""
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.edit = QLineEdit(self._saved)
        self.edit.setPlaceholderText(placeholder)
        self.edit.setFont(QFont("DM Mono", 10))
        self.edit.setStyleSheet(f"color: {COLORS['accent2']};")
        self.edit.editingFinished.connect(self._on_finished)
        layout.addWidget(self.edit, 1)

        self.browse_btn = QPushButton("\u2026")
        self.browse_btn.setFixedSize(30, 30)
        self.browse_btn.setFont(QFont("DM Sans", 12))
        self.browse_btn.setToolTip("Browse\u2026")
        self.browse_btn.clicked.connect(self._browse)
        layout.addWidget(self.browse_btn)

    def _browse(self):
        import os
        current = os.path.expanduser(self.edit.text().strip())
        start = os.path.dirname(current) if current and os.path.isdir(os.path.dirname(current)) \
            else str(Path.home())
        path, _ = QFileDialog.getOpenFileName(self, "Select Emulator", start)
        if path:
            self.edit.setText(path)
            self._on_finished()

    def set_text(self, value: str):
        """Show a value set by code (e.g. auto-detect) WITHOUT emitting
        `committed` - the caller has already saved it."""
        self._saved = (value or "").strip()
        self.edit.setText(self._saved)

    def _on_finished(self):
        text = self.edit.text().strip()
        if text != self._saved:
            self._saved = text
            self.committed.emit(text)

    @property
    def text(self) -> str:
        return self.edit.text()


class ActionButton(QPushButton):
    def __init__(self, text: str, danger: bool = False, parent=None):
        super().__init__(text, parent)
        self.setFont(QFont("DM Sans", 11))
        color = COLORS["danger"] if danger else COLORS["text_dim"]
        border = "rgba(248,113,113,0.3)" if danger else COLORS["border"]
        hover_bg = "rgba(248,113,113,0.08)" if danger else COLORS["surface3"]
        self.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['surface2']};
                border: 1px solid {border};
                border-radius: 6px;
                color: {color};
                padding: 6px 14px;
            }}
            QPushButton:hover {{
                background: {hover_bg};
                color: {'#fca5a5' if danger else COLORS['text']};
            }}
        """)


# ── Multi-path list widget ────────────────────────────────────────────────────

class InstallPathList(QWidget):
    """
    Editable list of install paths.
    Shows each path as a row with a remove button.
    Has an Add button at the bottom with a browse dialog.
    """
    paths_changed = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(6)

        # Rows container
        self.rows_widget = QWidget()
        self.rows_widget.setStyleSheet("background: transparent;")
        self.rows_layout = QVBoxLayout(self.rows_widget)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(6)
        self._layout.addWidget(self.rows_widget)

        # Add button
        add_btn = QPushButton("📁  Add Install Path")
        add_btn.setFont(QFont("DM Sans", 11))
        add_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['surface2']};
                border: 1px dashed rgba(255,255,255,0.15);
                border-radius: 8px;
                color: {COLORS['text_muted']};
                padding: 8px 16px;
                text-align: left;
            }}
            QPushButton:hover {{
                border-color: {COLORS['accent']};
                color: {COLORS['accent']};
            }}
        """)
        add_btn.clicked.connect(self._add_path)
        self._layout.addWidget(add_btn)

        self.refresh()

    def refresh(self):
        """Reload paths from DB and rebuild rows."""
        while self.rows_layout.count():
            item = self.rows_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for path in db.get_install_paths():
            self._add_row(path)

    def _add_row(self, path: str):
        is_first = self.rows_layout.count() == 0
        paths    = db.get_install_paths()
        is_last  = (len(paths) > 0 and path == paths[-1])

        row = QWidget()
        row.setStyleSheet(f"""
            QWidget {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
            }}
        """)
        row_l = QHBoxLayout(row)
        row_l.setContentsMargins(12, 8, 8, 8)
        row_l.setSpacing(6)

        # Default star
        star = QLabel("★" if is_first else "  ")
        star.setFont(QFont("DM Sans", 12))
        star.setFixedWidth(18)
        star.setStyleSheet(
            f"color: {COLORS['accent']}; background: transparent; border: none;"
            if is_first else
            "color: transparent; background: transparent; border: none;"
        )
        star.setToolTip("Default path" if is_first else "")
        row_l.addWidget(star)

        path_lbl = QLabel(path)
        path_lbl.setFont(QFont("DM Mono", 10))
        path_lbl.setStyleSheet(
            f"color: {COLORS['accent2']}; background: transparent; border: none;")
        row_l.addWidget(path_lbl, 1)

        def _icon_btn(label, tip, fg, hover_fg, hover_border):
            b = QPushButton(label)
            b.setFixedHeight(28)
            b.setMinimumWidth(36)
            b.setToolTip(tip)
            b.setStyleSheet(f"""
                QPushButton {{
                    background: {COLORS['surface3']};
                    border: 1px solid {COLORS['border']};
                    border-radius: 4px;
                    color: {fg};
                    font-size: 13px;
                    padding: 0 6px;
                }}
                QPushButton:hover {{
                    background: {COLORS['surface']};
                    color: {hover_fg};
                    border-color: {hover_border};
                }}
            """)
            return b

        if not is_first:
            up = _icon_btn("↑ Up", "Move up (higher priority)",
                           COLORS['text_muted'], COLORS['text'], "rgba(255,255,255,0.25)")
            up.clicked.connect(lambda _, p=path: self._move_up(p))
            row_l.addWidget(up)

        if not is_last:
            dn = _icon_btn("↓ Down", "Move down (lower priority)",
                           COLORS['text_muted'], COLORS['text'], "rgba(255,255,255,0.25)")
            dn.clicked.connect(lambda _, p=path: self._move_down(p))
            row_l.addWidget(dn)

        rm = _icon_btn("✕ Remove", "Remove this path",
                       COLORS['danger'], "#fca5a5", "#f87171")
        rm.clicked.connect(lambda _, p=path: self._remove_path(p))
        row_l.addWidget(rm)

        self.rows_layout.addWidget(row)

    def _add_path(self):
        from PyQt6.QtWidgets import QFileDialog
        start = db.get_install_paths()[0] if db.get_install_paths() else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Select Install Path", start)
        if chosen:
            paths = db.get_install_paths()
            if chosen not in paths:
                paths.append(chosen)
                db.set_install_paths(paths)
                self.refresh()
                self.paths_changed.emit(paths)

    def _remove_path(self, path: str):
        paths = db.get_install_paths()
        if path in paths:
            paths.remove(path)
            if not paths:
                paths = [str(Path.home() / "Games")]
            db.set_install_paths(paths)
            self.refresh()
            self.paths_changed.emit(paths)

    def _move_up(self, path: str):
        paths = db.get_install_paths()
        idx = paths.index(path) if path in paths else -1
        if idx > 0:
            paths[idx - 1], paths[idx] = paths[idx], paths[idx - 1]
            db.set_install_paths(paths)
            self.refresh()
            self.paths_changed.emit(paths)

    def _move_down(self, path: str):
        paths = db.get_install_paths()
        idx = paths.index(path) if path in paths else -1
        if 0 <= idx < len(paths) - 1:
            paths[idx], paths[idx + 1] = paths[idx + 1], paths[idx]
            db.set_install_paths(paths)
            self.refresh()
            self.paths_changed.emit(paths)


# ── Settings View ─────────────────────────────────────────────────────────────


from PyQt6.QtCore import QThread as _QThread, pyqtSignal as _pyqtSignal


class _ReclassifyWorker(_QThread):
    """Runs scanner.reclassify_category() for one category off the UI thread."""
    done = _pyqtSignal(str, int)   # folder, games updated (-1 = failed)

    def __init__(self, folder: str, parent=None):
        super().__init__(parent)
        self._folder = folder

    def run(self):
        n = -1
        try:
            import scanner
            n = scanner.reclassify_category(
                self._folder, should_stop=self.isInterruptionRequested)
        except Exception:
            import logging
            logging.getLogger(__name__).exception(
                "[SETTINGS] reclassify failed for %s", self._folder)
        self.done.emit(self._folder, n)


class SettingsView(QWidget):
    back_requested    = pyqtSignal()
    nas_path_changed  = pyqtSignal(str)   # new NAS path → clear DB + rescan
    rescan_requested  = pyqtSignal(str)   # same path → rescan only, no clear
    reload_requested  = pyqtSignal()      # just refresh library display, no scan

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
        root.addWidget(back_bar)

        # Main two-column layout
        main = QHBoxLayout()
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(0)
        root.addLayout(main, 1)

        # Left nav
        self.nav = QWidget()
        self.nav.setFixedWidth(200)
        self.nav.setStyleSheet(f"background: {COLORS['surface']}; border-right: 1px solid {COLORS['border']};")
        nav_layout = QVBoxLayout(self.nav)
        nav_layout.setContentsMargins(0, 20, 0, 20)
        nav_layout.setSpacing(0)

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
            btn = QPushButton(label)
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
        main.addWidget(self.nav)
        main.addWidget(self._pages_stack, 1)

        self._current_page = 0
        self._show_page(0)

    def load_settings(self):
        """Reload all widget values from DB."""
        s = db.get_all_settings()
        for key, widget in self._widgets.items():
            val = s.get(key, "")
            if isinstance(widget, QLineEdit):
                widget.setText(val)
            elif isinstance(widget, SettingsToggle):
                widget.set_checked(val == "true")
            elif isinstance(widget, QComboBox):
                idx = widget.findData(val)
                if idx >= 0:
                    widget.setCurrentIndex(idx)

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
        if hasattr(self, "_last_scan_row"):
            if hasattr(self, "_last_scan_desc_lbl"):
                self._last_scan_desc_lbl.setText(
                    db.get_setting("last_scan_result", "Never scanned")
                )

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
        self._show_page(self._about_page_index)

    def _show_page(self, idx: int):
        if idx != self._current_page:
            # Controller Support — a focused control from the PREVIOUS
            # page is meaningless (and may soon be hidden/destroyed) once
            # we've actually switched pages; a same-page call (used just
            # to repaint the nav ring after diving in/out of content)
            # must NOT reset this.
            self._ctrl_in_content = False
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
                    background: rgba(232,199,106,0.05);
                    border: none;
                    border-left: 2px solid {COLORS['accent']};
                    color: {COLORS['accent']};
                    padding: 10px 20px;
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
                    padding: 10px 20px;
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
        layout.setContentsMargins(48, 36, 48, 48)
        layout.setSpacing(0)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        title_lbl = QLabel(title)
        title_lbl.setFont(QFont("Rajdhani", 22, QFont.Weight.Bold))
        title_lbl.setStyleSheet(f"color: {COLORS['text']};")
        layout.addWidget(title_lbl)
        layout.addSpacing(28)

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

    # ── NAS Connection ────────────────────────────────────────────────────────

    def _build_nas_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("NAS Connection")

        layout.addWidget(SectionHeader("Connection"))

        # NAS path with Apply button and confirmation label
        nas_current = db.get_setting("nas_path", "")
        self.nas_path_edit = QLineEdit(nas_current)
        self.nas_path_edit.setFont(QFont("DM Mono", 10))
        self.nas_path_edit.setStyleSheet(f"color: {COLORS['accent2']}; min-width: 240px;")
        self.nas_path_edit.setPlaceholderText("/mnt/Games")
        nas_edit = self.nas_path_edit  # local alias for closures below

        nas_apply_btn = QPushButton("Apply")
        nas_apply_btn.setFont(QFont("DM Sans", 11, QFont.Weight.Medium))
        nas_apply_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['accent']};
                border: none; border-radius: 6px;
                color: #000; padding: 6px 16px; font-weight: 600;
            }}
            QPushButton:hover {{ background: #f0d47a; }}
        """)

        nas_confirm = QLabel("")
        nas_confirm.setFont(QFont("DM Sans", 10))
        nas_confirm.setStyleSheet("color: #4ade80; background: transparent;")

        def _apply_nas_path():
            import os
            v = nas_edit.text().strip()
            if not v:
                nas_confirm.setText("⚠ Path is empty — not saved")
                nas_confirm.setStyleSheet(f"color: {COLORS['danger']}; background: transparent;")
                return
            if v == "/":
                nas_confirm.setText("⚠ Cannot use root (/) as NAS path")
                nas_confirm.setStyleSheet(f"color: {COLORS['danger']}; background: transparent;")
                return
            # Test connection immediately
            if os.path.exists(v) and os.path.isdir(v):
                nas_confirm.setText(f"✓ Connected: {v}")
                nas_confirm.setStyleSheet("color: #4ade80; background: transparent;")
            else:
                nas_confirm.setText(f"⚠ Path not found: {v} — saved anyway")
                nas_confirm.setStyleSheet(f"color: {COLORS['accent']}; background: transparent;")
            old_path = db.get_setting("nas_path", "")
            self._save("nas_path", v)
            if v != old_path:
                self.nas_path_changed.emit(v)
            # Show Scan Now prompt
            scan_prompt.setVisible(True)

        nas_apply_btn.clicked.connect(_apply_nas_path)

        nas_row = SettingsRow("NAS Games Path",
            "Path to your games folder on the NAS (e.g. /mnt/GoldenNAS/Games). "
            "Click Apply to save — the library will rescan automatically.")
        nas_row.add_control(nas_edit)
        nas_row.add_control(nas_apply_btn)
        layout.addWidget(nas_row)
        layout.addWidget(nas_confirm)

        scan_prompt = QWidget()
        scan_prompt.setVisible(False)
        scan_prompt.setStyleSheet("background: transparent;")
        sp_l = QHBoxLayout(scan_prompt)
        sp_l.setContentsMargins(0, 4, 0, 0)
        sp_l.setSpacing(10)
        sp_lbl = QLabel("Library not yet scanned for this path.")
        sp_lbl.setFont(QFont("DM Sans", 11))
        sp_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        sp_l.addWidget(sp_lbl)
        scan_now_btn = QPushButton("Scan Now")
        scan_now_btn.setFont(QFont("DM Sans", 11, QFont.Weight.Medium))
        scan_now_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['accent']}; border: none;
                border-radius: 6px; color: #000;
                padding: 5px 16px; font-weight: 600;
            }}
            QPushButton:hover {{ background: #f0d47a; }}
        """)
        def _scan_now():
            nas = nas_edit.text().strip()
            if nas and nas != "/":
                self.rescan_requested.emit(nas)
                scan_prompt.setVisible(False)
                nas_confirm.setText("✓ Scan started…")
        scan_now_btn.clicked.connect(_scan_now)
        sp_l.addWidget(scan_now_btn)
        sp_l.addStretch()
        layout.addWidget(scan_prompt)

        conn_combo = QComboBox()
        conn_combo.setFixedWidth(160)
        for label, val in [("SMB Share", "smb"), ("NFS Share", "nfs"), ("Local Mount", "local")]:
            conn_combo.addItem(label, val)
        idx = conn_combo.findData(db.get_setting("nas_connection_type", "smb"))
        conn_combo.setCurrentIndex(max(0, idx))
        conn_combo.currentIndexChanged.connect(
            lambda: self._save("nas_connection_type", conn_combo.currentData())
        )
        self._make_setting_row(layout, "nas_connection_type", "Connection Type",
                               "How the NAS is accessed on this machine", conn_combo)

        mount_toggle = SettingsToggle(db.get_setting("nas_auto_mount", "false") == "true")
        mount_toggle.changed.connect(lambda v: self._save("nas_auto_mount", "true" if v else "false"))
        self._make_setting_row(layout, "nas_auto_mount", "Auto-Mount on Launch",
                               "Mount the NAS share automatically when the app starts", mount_toggle)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Connection Status"))

        status_row = SettingsRow("Status", "Last scan result")
        self.nas_status_label = QLabel("Not tested")
        self.nas_status_label.setFont(QFont("DM Mono", 10))
        self.nas_status_label.setStyleSheet(f"color: {COLORS['text_muted']};")
        test_btn = ActionButton("Test Connection")
        test_btn.clicked.connect(lambda: self._test_nas_connection(nas_edit.text()))
        status_row.add_control(self.nas_status_label)
        status_row.add_control(test_btn)
        layout.addWidget(status_row)

        # NOTE: the NAS path is applied ONLY by the Apply button (or Enter in
        # the field, below). It used to also apply on editingFinished, which
        # Qt fires whenever the field merely LOSES FOCUS — even with the text
        # unchanged — so just tabbing/controller-navigating past this field
        # re-emitted nas_path_changed and triggered a library rescan. That
        # was the root cause of the library being wiped.
        nas_edit.returnPressed.connect(_apply_nas_path)

        layout.addStretch()
        return scroll

    def _test_nas_connection(self, path: str):
        import os
        if not path:
            self.nas_status_label.setText("No path configured")
            self.nas_status_label.setStyleSheet(f"color: {COLORS['text_muted']};")
            return
        ok = os.path.exists(path) and os.path.isdir(path)
        if ok:
            try:
                entries = len([e for e in os.scandir(path)])
                self.nas_status_label.setText(f"● Connected · {entries} entries")
                self.nas_status_label.setStyleSheet(f"color: {COLORS['installed']};")
            except Exception as e:
                self.nas_status_label.setText(f"Error: {e}")
                self.nas_status_label.setStyleSheet(f"color: {COLORS['danger']};")
        else:
            self.nas_status_label.setText("○ Not reachable")
            self.nas_status_label.setStyleSheet(f"color: {COLORS['danger']};")

    # ── Paths ─────────────────────────────────────────────────────────────────

    def _build_paths_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Paths")

        layout.addWidget(SectionHeader("Game Install Paths"))

        path_desc = QLabel(
            "These paths appear as options in the install dialog when installing "
            "portable games. Add as many as you like (e.g. different drives or "
            "partitions). The first path is the default."
        )
        path_desc.setFont(QFont("DM Sans", 11))
        path_desc.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        path_desc.setWordWrap(True)
        layout.addWidget(path_desc)

        # The path list widget
        self.path_list_widget = InstallPathList()
        self.path_list_widget.paths_changed.connect(
            lambda paths: db.set_install_paths(paths)
        )
        layout.addWidget(self.path_list_widget)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Other Paths"))

        for key, label, desc in [
            ("tmp_path", "Temp / Extraction Path",
             "Where archives are extracted before install. Cleaned up automatically if enabled."),
        ]:
            pe = PathEdit(db.get_setting(key, ""), label)
            pe.changed.connect(lambda v, k=key: self._save(k, v))
            self._make_setting_row(layout, key, label, desc, pe)

        cleanup_toggle = SettingsToggle(
            db.get_setting("auto_cleanup_tmp", "true") == "true")
        cleanup_toggle.changed.connect(
            lambda v: self._save("auto_cleanup_tmp", "true" if v else "false"))
        self._make_setting_row(layout, "auto_cleanup_tmp",
                               "Auto-cleanup Temp Files",
                               "Delete extracted archives after a successful install",
                               cleanup_toggle)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Wine"))

        wine_prefix_info = QLabel(
            "Wine prefixes are always created at: ~/.local/share/wineprefixes/<prefix_name>"
        )
        wine_prefix_info.setFont(QFont("DM Mono", 10))
        wine_prefix_info.setStyleSheet(
            f"color: {COLORS['accent2']}; padding: 8px 0;")
        layout.addWidget(wine_prefix_info)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Save Backup"))

        save_explain = QLabel(
            "When enabled, VaultPlay watches a game's Wine prefix the first "
            "time it's played, detects which folder holds the save data, "
            "moves it to the location below, and leaves a symlink behind so "
            "the game keeps saving normally. This protects your save from "
            "being lost if the Wine prefix is ever deleted (e.g. reinstalling "
            "with a different Proton version) and makes it easy to sync "
            "separately (Syncthing, etc.). Off by default."
        )
        save_explain.setFont(QFont("DM Sans", 11))
        save_explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        save_explain.setWordWrap(True)
        layout.addWidget(save_explain)

        save_toggle = SettingsToggle(
            db.get_setting("save_backup_enabled", "false") == "true")
        save_toggle.changed.connect(
            lambda v: self._save("save_backup_enabled", "true" if v else "false"))
        self._make_setting_row(layout, "save_backup_enabled",
                               "Enable Save Backup",
                               "Detect and back up save files after each play session",
                               save_toggle)

        save_root_edit = PathEdit(
            db.get_setting("save_backup_root",
                          str(Path.home() / "Documents" / "Game Saves")),
            "Save Backup Location")
        save_root_edit.changed.connect(lambda v: self._save("save_backup_root", v))
        self._make_setting_row(layout, "save_backup_root",
                               "Save Backup Location",
                               "Where backed-up saves are stored, organized as "
                               "<location>/PC/<game folder name>/",
                               save_root_edit)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Wishlist"))

        wishlist_explain = QLabel(
            "The wishlist is stored as a file on a shared folder (e.g. the "
            "same NAS your games live on) rather than in this app's own "
            "database, so multiple people can see and edit the same "
            "wishlist from their own machines. Point every machine that "
            "should share a wishlist at the same folder."
        )
        wishlist_explain.setFont(QFont("DM Sans", 11))
        wishlist_explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        wishlist_explain.setWordWrap(True)
        layout.addWidget(wishlist_explain)

        wishlist_path_edit = PathEdit(
            db.get_setting("wishlist_path", ""), "Wishlist Location")
        wishlist_path_edit.changed.connect(lambda v: self._save("wishlist_path", v))
        self._make_setting_row(layout, "wishlist_path",
                               "Wishlist Location",
                               "Shared folder where wishlist.json and any "
                               "uploaded cover art are stored",
                               wishlist_path_edit)

        layout.addStretch()
        return scroll

    # ── Categories ───────────────────────────────────────────────────────────

    def _build_categories_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Categories")

        desc = QLabel(
            "Each subfolder inside your NAS Games path becomes a category filter "
            "in the sidebar. You can rename categories for display purposes, "
            "blacklist them to hide them from the library and skip them during scanning, "
            "and set which platform each one is for. PC categories use Wine/Proton; "
            "every other platform is treated as an emulated console."
        )
        desc.setFont(QFont("DM Sans", 11))
        desc.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 12px;")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        layout.addWidget(SectionHeader("Category List"))

        self.cat_list_container = QWidget()
        self.cat_list_container.setStyleSheet("background: transparent;")
        self.cat_list_layout = QVBoxLayout(self.cat_list_container)
        self.cat_list_layout.setContentsMargins(0, 0, 0, 0)
        self.cat_list_layout.setSpacing(6)
        layout.addWidget(self.cat_list_container)

        self._refresh_category_list()

        layout.addSpacing(16)
        purge_row = SettingsRow(
            "Remove Blacklisted Entries",
            "Deletes library entries that belong to blacklisted categories "
            "(left over from scans before they were blacklisted). Installed "
            "entries are kept. A database backup is taken first.")
        purge_btn = ActionButton("Remove Now", danger=True)
        purge_btn.clicked.connect(self._purge_blacklisted_now)
        purge_row.add_control(purge_btn)
        layout.addWidget(purge_row)

        layout.addWidget(QLabel(""))  # spacer
        note = QLabel("Rescan your library after making changes here.")
        note.setFont(QFont("DM Sans", 10))
        note.setStyleSheet(f"color: {COLORS['text_muted']};")
        layout.addWidget(note)

        layout.addStretch()
        return scroll

    def _refresh_category_list(self):
        while self.cat_list_layout.count():
            item = self.cat_list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        cats = db.get_all_categories()
        if not cats:
            empty = QLabel("No categories found yet. Run a scan first.")
            empty.setFont(QFont("DM Sans", 11))
            empty.setStyleSheet(f"color: {COLORS['text_muted']};")
            self.cat_list_layout.addWidget(empty)
            return

        active = [c for c in cats if not c["blacklisted"]]
        blisted = [c for c in cats if c["blacklisted"]]

        if active:
            lbl = QLabel("ACTIVE")
            lbl.setFont(QFont("DM Mono", 8))
            lbl.setStyleSheet(f"color: {COLORS['text_muted']}; letter-spacing: 2px; padding: 4px 0 2px 0;")
            self.cat_list_layout.addWidget(lbl)
            for cat in active:
                self.cat_list_layout.addWidget(self._make_category_row(cat))

        if blisted:
            lbl2 = QLabel("BLACKLISTED — skipped during scan, hidden from sidebar")
            lbl2.setFont(QFont("DM Mono", 8))
            lbl2.setStyleSheet(f"color: {COLORS['danger']}; letter-spacing: 1px; padding: 8px 0 2px 0;")
            self.cat_list_layout.addWidget(lbl2)
            for cat in blisted:
                self.cat_list_layout.addWidget(self._make_category_row(cat))

    def _make_category_row(self, cat) -> QWidget:
        is_blacklisted = bool(cat["blacklisted"])
        folder = cat["folder_name"]
        display = cat["display_name"]

        row = QWidget()
        row.setStyleSheet(f"""
            QWidget {{
                background: {'rgba(248,113,113,0.06)' if is_blacklisted else COLORS['surface2']};
                border: 1px solid {'rgba(248,113,113,0.3)' if is_blacklisted else COLORS['border']};
                border-radius: 8px;
            }}
        """)
        row_l = QHBoxLayout(row)
        row_l.setContentsMargins(12, 8, 8, 8)
        row_l.setSpacing(8)

        # Folder name (fixed)
        folder_lbl = QLabel(folder)
        folder_lbl.setFont(QFont("DM Mono", 9))
        folder_lbl.setFixedWidth(140)
        folder_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']}; background: transparent; border: none;")
        row_l.addWidget(folder_lbl)

        # Editable display name
        name_edit = QLineEdit(display)
        name_edit.setFont(QFont("DM Sans", 11))
        name_edit.setStyleSheet(f"color: {COLORS['text']}; min-width: 160px;")
        name_edit.setPlaceholderText("Display name…")
        name_edit.editingFinished.connect(
            lambda f=folder, e=name_edit, d=display:
                self._on_rename_category(f, e.text().strip() or f, d)
        )
        row_l.addWidget(name_edit, 1)

        # Platform (PC or a console). The current value is set BEFORE the
        # signal is connected, so building the row never writes anything.
        plat_combo = QComboBox()
        plat_combo.setFont(QFont("DM Sans", 10))
        plat_combo.setFixedWidth(120)
        plat_combo.setToolTip("Which platform this category is for")
        for pid, plabel in platforms.PLATFORMS:
            plat_combo.addItem(plabel, pid)
        current_platform = _safe_get(cat, "platform_type", platforms.PC)
        plat_combo.setCurrentIndex(max(0, plat_combo.findData(current_platform)))
        plat_combo.currentIndexChanged.connect(
            lambda _, f=folder, c=plat_combo: self._on_platform_changed(f, c.currentData())
        )
        row_l.addWidget(plat_combo)

        # Blacklist toggle button
        bl_btn = QPushButton("🚫 Blacklisted" if is_blacklisted else "Blacklist")
        bl_btn.setFont(QFont("DM Sans", 10))
        bl_btn.setCheckable(False)
        if is_blacklisted:
            bl_btn.setStyleSheet(f"""
                QPushButton {{
                    background: rgba(248,113,113,0.15);
                    border: 1px solid rgba(248,113,113,0.4);
                    border-radius: 6px; color: {COLORS['danger']};
                    padding: 4px 10px;
                }}
                QPushButton:hover {{
                    background: rgba(248,113,113,0.08);
                }}
            """)
        else:
            bl_btn.setStyleSheet(f"""
                QPushButton {{
                    background: {COLORS['surface3']};
                    border: 1px solid {COLORS['border']};
                    border-radius: 6px; color: {COLORS['text_muted']};
                    padding: 4px 10px;
                }}
                QPushButton:hover {{
                    color: {COLORS['danger']};
                    border-color: rgba(248,113,113,0.4);
                }}
            """)
        bl_btn.clicked.connect(
            lambda _, f=folder, bl=is_blacklisted: self._toggle_blacklist(f, not bl)
        )
        row_l.addWidget(bl_btn)

        return row

    def _on_rename_category(self, folder: str, new_name: str, old_display: str):
        """editingFinished fires on every focus loss, changed or not — only
        write when the display name was actually edited."""
        if new_name == (old_display or folder):
            return
        db.rename_category(folder, new_name)

    def _on_platform_changed(self, folder: str, platform: str):
        """currentIndexChanged only fires on a real change (the initial value is
        set before it's connected), so this writes only when the user picks
        something different. No list rebuild - the combo is already correct."""
        if not platform:
            return
        db.set_category_platform(folder, platform)
        self.reload_requested.emit()
        self._start_reclassify(folder)

    def _toggle_blacklist(self, folder_name: str, blacklist: bool):
        if not blacklist:
            db.set_category_blacklisted(folder_name, False)
            self._refresh_category_list()
            self.reload_requested.emit()
            return

        counts = db.count_games_in_category(folder_name)
        purgeable, installed = counts["purgeable"], counts["installed"]

        if purgeable or installed:
            from PyQt6.QtWidgets import QMessageBox
            msg = QMessageBox(self)
            msg.setWindowTitle("Blacklist Category")
            msg.setText(f"Blacklist '{folder_name}'?")
            info = (f"{purgeable} entr{'y' if purgeable == 1 else 'ies'} in this "
                    "category will be removed from your library. A database "
                    "backup is taken first.")
            if installed:
                info += (f"\n\n{installed} installed entr"
                         f"{'y' if installed == 1 else 'ies'} will be kept — "
                         "uninstall them normally if you want them gone.")
            msg.setInformativeText(info)
            msg.setStandardButtons(
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
            msg.setDefaultButton(QMessageBox.StandardButton.Cancel)
            msg.setStyleSheet(
                f"QMessageBox {{ background: {COLORS['surface']}; "
                f"color: {COLORS['text']}; }}")
            if msg.exec() != QMessageBox.StandardButton.Yes:
                return

        db.set_category_blacklisted(folder_name, True)
        if purgeable:
            dbsafety.backup_now("before_purge")
            removed = db.purge_blacklisted_games(folder_name)
            log.info("Blacklisted '%s' — purged %d entries", folder_name, removed)

        self._refresh_category_list()
        # Tell main window to reload library display
        self.reload_requested.emit()

    def _purge_blacklisted_now(self):
        """Catch-up for entries left over from scans before a category was
        blacklisted."""
        from PyQt6.QtWidgets import QMessageBox
        counts = db.count_blacklisted_games()
        if not counts["purgeable"]:
            QMessageBox.information(self, "Remove Blacklisted Entries",
                                    "Nothing to remove.")
            return
        info = f"{counts['purgeable']} entries will be removed from your library."
        if counts["installed"]:
            info += f"\n{counts['installed']} installed entries will be kept."
        info += "\nA database backup is taken first."
        reply = QMessageBox.question(
            self, "Remove Blacklisted Entries", info,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if reply != QMessageBox.StandardButton.Yes:
            return
        dbsafety.backup_now("before_purge")
        removed = db.purge_blacklisted_games()
        QMessageBox.information(self, "Remove Blacklisted Entries",
                                f"Removed {removed} entries.")
        self.reload_requested.emit()

    # ── Emulation ─────────────────────────────────────────────────────────────────────

    def _build_emulation_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Emulation")

        desc = QLabel(
            "One entry per console, shared by every category set to that "
            "platform. Pick which emulator to use — VaultPlay then looks for "
            "it on this computer (PATH, Flatpak, AppImages in Applications / "
            "Downloads / Emulators folders) and fills in the program path. "
            "Choose Custom for anything else; the path can also be a command "
            "such as \"flatpak run <app-id>\". {rom} in the arguments is "
            "replaced with the game's path when it launches. Changes save as "
            "soon as you leave a field."
        )
        desc.setFont(QFont("DM Sans", 11))
        desc.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 12px;")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        bar = QHBoxLayout()
        bar.setSpacing(12)
        self.emu_detect_all_btn = ActionButton("Detect all emulators")
        self.emu_detect_all_btn.setToolTip(
            "Look for every chosen emulator that has no path yet. Paths you "
            "already set are never changed.")
        self.emu_detect_all_btn.clicked.connect(self._emu_detect_all)
        bar.addWidget(self.emu_detect_all_btn)
        self.emu_detect_all_lbl = QLabel("")
        self.emu_detect_all_lbl.setFont(QFont("DM Sans", 10))
        self.emu_detect_all_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.emu_detect_all_lbl.setWordWrap(True)
        bar.addWidget(self.emu_detect_all_lbl, 1)
        layout.addLayout(bar)

        layout.addWidget(SectionHeader("Platforms"))

        self.emu_list_container = QWidget()
        self.emu_list_container.setStyleSheet("background: transparent;")
        self.emu_list_layout = QVBoxLayout(self.emu_list_container)
        self.emu_list_layout.setContentsMargins(0, 0, 0, 0)
        self.emu_list_layout.setSpacing(10)
        layout.addWidget(self.emu_list_container)

        self._refresh_emulation_list()

        layout.addStretch()
        return scroll

    def _refresh_emulation_list(self):
        while self.emu_list_layout.count():
            item = self.emu_list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for cfg in db.get_all_emulator_configs():
            self.emu_list_layout.addWidget(self._make_emulation_card(cfg))

    @staticmethod
    def _emu_path_status(path: str, inert: bool = False) -> tuple:
        """(text, color) for the status badge. Advisory only - nothing is
        blocked by it. Understands plain paths, commands on PATH and
        'flatpak run <id>'."""
        text, level = emulators.command_status(path, inert)
        color = {"ok": "#4ade80", "warn": COLORS["accent"],
                 "bad": COLORS["danger"]}.get(level, COLORS["text_muted"])
        return text, color

    @staticmethod
    def _emu_args_warning(args: str) -> str:
        if args.strip() and "{rom}" not in args:
            return ("⚠ No {rom} in the arguments — the game's path "
                    "won't be passed to the emulator.")
        if not args.strip():
            return ("⚠ Arguments are empty — the game's path "
                    "won't be passed to the emulator.")
        return ""

    def _make_emulation_card(self, cfg: dict) -> QWidget:
        pid = cfg["platform_type"]
        inert = emulators.is_inert(pid)
        current_id = cfg.get("emulator_id", "") or ""

        card = QWidget()
        card.setObjectName("emuCard")
        card.setStyleSheet(f"""
            QWidget#emuCard {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
            }}
        """)
        v = QVBoxLayout(card)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(8)

        def _plain(lbl, color, size=9, mono=True):
            lbl.setFont(QFont("DM Mono" if mono else "DM Sans", size))
            lbl.setStyleSheet(f"color: {color}; background: transparent; border: none;")
            return lbl

        head = QHBoxLayout()
        head.setSpacing(10)
        title = QLabel(platforms.platform_label(pid))
        title.setFont(QFont("DM Sans", 12, QFont.Weight.Medium))
        title.setStyleSheet(f"color: {COLORS['text']}; background: transparent; border: none;")
        head.addWidget(title)
        head.addStretch()
        status_text, status_color = self._emu_path_status(cfg["emulator_path"], inert)
        status = _plain(QLabel(status_text), status_color)
        head.addWidget(status)
        v.addLayout(head)

        def _row(label_text, widget):
            r = QHBoxLayout()
            r.setSpacing(10)
            r.setContentsMargins(0, 0, 0, 0)
            r.addWidget(_plain(QLabel(label_text), COLORS["text_muted"]))
            r.itemAt(0).widget().setFixedWidth(118)
            r.addWidget(widget, 1)
            v.addLayout(r)

        def _text_edit(value, placeholder=""):
            e = QLineEdit(value)
            e.setFont(QFont("DM Mono", 10))
            e.setPlaceholderText(placeholder)
            e.setStyleSheet(f"color: {COLORS['accent2']};")
            return e

        # Which emulator. The saved choice is set BEFORE the signal is
        # connected, so building the card never writes anything.
        combo = QComboBox()
        combo.setFont(QFont("DM Sans", 10))
        combo.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        for eid, label in emulators.choices_for(pid):
            combo.addItem(label, eid)
        combo.setCurrentIndex(max(0, combo.findData(current_id)))
        _row("Emulator", combo)

        note_text = emulators.choice_note(pid, current_id)
        choice_note = _plain(QLabel(note_text), COLORS["text_muted"], size=10, mono=False)
        choice_note.setWordWrap(True)
        choice_note.setVisible(bool(note_text))
        v.addWidget(choice_note)

        path_edit = FilePathEdit(
            cfg["emulator_path"],
            "Path to the program, or a command like: flatpak run <app-id>")
        detect_btn = ActionButton("Detect")
        detect_btn.setToolTip("Look for the chosen emulator on this computer")
        path_holder = QWidget()
        path_holder.setStyleSheet("background: transparent;")
        ph = QHBoxLayout(path_holder)
        ph.setContentsMargins(0, 0, 0, 0)
        ph.setSpacing(6)
        ph.addWidget(path_edit, 1)
        ph.addWidget(detect_btn)
        _row("Program", path_holder)

        detect_lbl = _plain(QLabel(""), COLORS["text_muted"], size=10, mono=False)
        detect_lbl.setWordWrap(True)
        detect_lbl.setVisible(False)
        v.addWidget(detect_lbl)

        ui = {"pid": pid, "inert": inert, "combo": combo, "note_lbl": choice_note,
              "path_edit": path_edit, "detect_btn": detect_btn,
              "detect_lbl": detect_lbl, "status": status}
        detect_btn.setEnabled(not inert and emulators.get_entry(pid, current_id) is not None)

        combo.currentIndexChanged.connect(lambda _i, u=ui: self._emu_on_choice(u))
        path_edit.committed.connect(lambda text, u=ui: self._emu_on_path(u, text))
        detect_btn.clicked.connect(
            lambda _=False, u=ui: self._emu_detect_one(u, clear_if_missing=False))

        widgets = [combo, path_edit.edit, path_edit.browse_btn, detect_btn]

        if pid == "ps4":
            pkg_edit = FilePathEdit(cfg["pkg_tool_path"], "Path to ShadPs4Plus PKG Extractor")
            pkg_edit.committed.connect(
                lambda text, p=pid: self._emu_commit(p, "pkg_tool_path", text))
            _row("PKG extractor", pkg_edit)
            widgets += [pkg_edit.edit, pkg_edit.browse_btn]

        # Where this console's games are copied to when installed.
        import console_games as _cg
        _inst_saved = {"v": _cg.get_platform_install_path(pid)}
        inst_edit = _text_edit(
            _inst_saved["v"], "Default: the install paths in Settings → Paths")
        inst_btn = QPushButton("…")
        inst_btn.setFixedSize(30, 30)
        inst_btn.setFont(QFont("DM Sans", 12))
        inst_btn.setToolTip("Browse…")
        inst_holder = QWidget()
        inst_holder.setStyleSheet("background: transparent;")
        ih = QHBoxLayout(inst_holder)
        ih.setContentsMargins(0, 0, 0, 0)
        ih.setSpacing(6)
        ih.addWidget(inst_edit, 1)
        ih.addWidget(inst_btn)
        _row("Copy games to", inst_holder)

        def _commit_inst(p=pid, e=inst_edit, st=_inst_saved):
            # editingFinished fires on every focus loss; write only on a change.
            text = e.text().strip()
            if text != st["v"]:
                _cg.set_platform_install_path(p, text)
                st["v"] = text

        def _browse_inst(p=pid, e=inst_edit):
            import os
            cur = os.path.expanduser(e.text().strip())
            start = cur if cur and os.path.isdir(cur) else str(Path.home())
            picked = QFileDialog.getExistingDirectory(
                self, f"Where to copy {platforms.platform_label(p)} games", start)
            if picked:
                e.setText(picked)
                _commit_inst()

        inst_edit.editingFinished.connect(_commit_inst)
        inst_btn.clicked.connect(_browse_inst)

        # Console save backup: the emulator's save folder is moved into the
        # Save Backup location and linked back, like PC game saves.
        import console_saves as _cs
        from PyQt6.QtWidgets import QMessageBox
        if _cs.supports(pid) and not inert:
            sv_saved = {"v": _cs.get_override(pid)}
            sv_edit = _text_edit(sv_saved["v"], "Detected automatically - or type a folder")
            sv_btn = QPushButton("…")
            sv_btn.setFixedSize(30, 30)
            sv_btn.setFont(QFont("DM Sans", 12))
            sv_btn.setToolTip("Browse…")
            sv_holder = QWidget()
            sv_holder.setStyleSheet("background: transparent;")
            sh = QHBoxLayout(sv_holder)
            sh.setContentsMargins(0, 0, 0, 0)
            sh.setSpacing(6)
            sh.addWidget(sv_edit, 1)
            sh.addWidget(sv_btn)
            _row("Save folder", sv_holder)
            bk_saved = {"v": _cs.get_backup_override(pid)}
            bk_edit = _text_edit(
                bk_saved["v"],
                f"Default: <Save Backup location>/{_cs.default_backup_label(pid)}")
            _row("Backup folder", bk_edit)

            def _bk_commit(p=pid, e=bk_edit, st=bk_saved):
                text = e.text().strip()
                if text != st["v"]:
                    _cs.set_backup_override(p, text)
                    st["v"] = text
                _sv_refresh()

            bk_edit.editingFinished.connect(_bk_commit)
            widgets.append(bk_edit)
            sv_lbl = _plain(QLabel(""), COLORS["text_muted"], size=9, mono=False)
            sv_lbl.setWordWrap(True)
            v.addWidget(sv_lbl)
            sv_act = ActionButton("Back up && link saves")
            sv_row = QHBoxLayout()
            sv_row.addStretch()
            sv_row.addWidget(sv_act)
            v.addLayout(sv_row)

            def _sv_refresh(p=pid, lbl=sv_lbl, b=sv_act):
                st = _cs.status(p)
                lbl.setText(st["message"])
                ok = st["state"] == "linked"
                lbl.setStyleSheet(
                    f"color: {'#4ade80' if ok else COLORS['text_muted']}; "
                    "background: transparent; border: none;")
                lbl.setVisible(bool(st["message"]))
                b.setEnabled(st["state"] in ("ready", "missing_link", "conflict"))

            def _sv_commit(p=pid, e=sv_edit, st=sv_saved):
                text = e.text().strip()
                if text != st["v"]:
                    _cs.set_override(p, text)
                    st["v"] = text
                _sv_refresh()

            def _sv_browse(p=pid, e=sv_edit):
                import os
                cur = os.path.expanduser(e.text().strip())
                found = _cs.find_save_dir(p)
                start = cur if cur and os.path.isdir(cur) else (
                    str(found[0].parent) if found else str(Path.home()))
                picked = QFileDialog.getExistingDirectory(
                    self, f"{platforms.platform_label(p)} save folder", start)
                if picked:
                    e.setText(picked)
                    _sv_commit()

            def _sv_run(p=pid):
                res = _cs.link(p)
                if res["state"] == "conflict":
                    ans = QMessageBox.question(
                        self, "Save backup",
                        res["message"] + "\n\nKeep the backup and link to it? "
                        "Your current folder is kept next to it, renamed "
                        "(nothing is deleted).")
                    if ans == QMessageBox.StandardButton.Yes:
                        res = _cs.link(p, prefer="backup")
                    else:
                        _sv_refresh()
                        return
                if not res["ok"]:
                    QMessageBox.warning(self, "Save backup", res["message"])
                _sv_refresh()

            sv_edit.editingFinished.connect(_sv_commit)
            sv_btn.clicked.connect(_sv_browse)
            sv_act.clicked.connect(lambda _=False: _sv_run())
            combo.currentIndexChanged.connect(lambda _=0: _sv_refresh())
            _sv_refresh()
            widgets += [sv_edit, sv_btn, sv_act]

        args_edit = _text_edit(cfg["args_template"], "{rom}")
        _row("Arguments", args_edit)
        args_warn = _plain(QLabel(self._emu_args_warning(cfg["args_template"])),
                           COLORS["accent"], size=9, mono=False)
        args_warn.setWordWrap(True)
        args_warn.setVisible(bool(args_warn.text()))
        v.addWidget(args_warn)

        ext_edit = _text_edit(emulators.format_extensions(cfg["rom_extensions"]),
                              ".ext, .ext")
        _row("ROM file types", ext_edit)
        widgets += [args_edit, ext_edit]

        args_edit.editingFinished.connect(
            lambda p=pid, e=args_edit, w=args_warn: self._emu_on_args(p, e, w))
        ext_edit.editingFinished.connect(
            lambda p=pid, e=ext_edit: self._emu_on_extensions(p, e))

        note = emulators.platform_note(pid)
        if note:
            note_lbl = _plain(QLabel(note), COLORS["text_muted"], size=10, mono=False)
            note_lbl.setWordWrap(True)
            v.addWidget(note_lbl)

        if not inert:
            reset_row = QHBoxLayout()
            reset_row.addStretch()
            reset_btn = ActionButton("Reset arguments && file types")
            reset_btn.clicked.connect(
                lambda _=False, p=pid, a=args_edit, e=ext_edit, w=args_warn:
                    self._emu_reset_defaults(p, a, e, w))
            reset_row.addWidget(reset_btn)
            v.addLayout(reset_row)
            widgets.append(reset_btn)

        if inert:
            for w in widgets:
                w.setEnabled(False)

        return card

    def _emu_commit(self, pid: str, field: str, value) -> bool:
        """Write one emulator_config field, but only if it actually changed.
        Returns True if something was written."""
        cfg = db.get_emulator_config(pid)
        if cfg is None:
            return False
        if field == "rom_extensions":
            new = emulators.parse_extensions(value)
        else:
            new = (value or "").strip()
        if cfg.get(field) == new:
            return False
        db.set_emulator_config(pid, **{field: new})
        return True

    def _emu_refresh_status(self, ui):
        text, color = self._emu_path_status(ui["path_edit"].text.strip(), ui["inert"])
        ui["status"].setText(text)
        ui["status"].setStyleSheet(
            f"color: {color}; background: transparent; border: none;")

    def _emu_set_detect_msg(self, ui, text: str, ok: bool):
        lbl = ui["detect_lbl"]
        lbl.setText(text)
        lbl.setStyleSheet(
            f"color: {'#4ade80' if ok else COLORS['accent']}; "
            "background: transparent; border: none;")
        lbl.setVisible(bool(text))

    def _emu_on_path(self, ui, text):
        self._emu_commit(ui["pid"], "emulator_path", text)
        self._emu_refresh_status(ui)
        ui["detect_lbl"].setVisible(False)

    def _emu_on_choice(self, ui):
        """The user picked a different emulator: save it, then look for it."""
        pid = ui["pid"]
        eid = ui["combo"].currentData() or ""
        if not self._emu_commit(pid, "emulator_id", eid):
            return
        note = emulators.choice_note(pid, eid)
        ui["note_lbl"].setText(note)
        ui["note_lbl"].setVisible(bool(note))
        is_catalog = emulators.get_entry(pid, eid) is not None
        ui["detect_btn"].setEnabled(is_catalog and not ui["inert"])
        if not is_catalog:
            # "Not chosen" / "Custom": nothing to look for; keep whatever path is set.
            ui["detect_lbl"].setVisible(False)
            return
        # The old path belonged to the previous emulator, so replace it with
        # what we find - or clear it if we find nothing.
        self._emu_detect_one(ui, clear_if_missing=True)

    def _emu_detect_one(self, ui, clear_if_missing: bool):
        pid = ui["pid"]
        cfg = db.get_emulator_config(pid) or {}
        eid = cfg.get("emulator_id", "")
        entry = emulators.get_entry(pid, eid)
        if entry is None:
            return
        from PyQt6.QtWidgets import QApplication
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            emulators.clear_detection_cache()
            found = emulators.detect_emulator(pid, eid)
        finally:
            QApplication.restoreOverrideCursor()
        if found:
            self._emu_commit(pid, "emulator_path", found["command"])
            ui["path_edit"].set_text(found["command"])
            self._emu_set_detect_msg(
                ui, f"Found {entry['name']} ({found['source']}).", True)
        else:
            if clear_if_missing:
                self._emu_commit(pid, "emulator_path", "")
                ui["path_edit"].set_text("")
            self._emu_set_detect_msg(
                ui, f"Couldn't find {entry['name']} automatically. Use Browse…, "
                    "or type its path (Flatpak: flatpak run <app-id>).", False)
        self._emu_refresh_status(ui)

    def _emu_detect_all(self):
        """Fill in the path for every chosen emulator that has none yet.
        A path that is already set is never overwritten."""
        from PyQt6.QtWidgets import QApplication
        found_n, missing, kept = 0, [], 0
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            emulators.clear_detection_cache()
            for cfg in db.get_all_emulator_configs():
                pid = cfg["platform_type"]
                entry = emulators.get_entry(pid, cfg.get("emulator_id", ""))
                if entry is None:
                    continue
                if cfg["emulator_path"].strip():
                    kept += 1
                    continue
                found = emulators.detect_emulator(pid, entry["id"])
                if found:
                    db.set_emulator_config(pid, emulator_path=found["command"])
                    found_n += 1
                else:
                    missing.append(f"{platforms.platform_label(pid)} ({entry['name']})")
        finally:
            QApplication.restoreOverrideCursor()
        self._refresh_emulation_list()
        parts = [f"Found {found_n}."]
        if kept:
            parts.append(f"{kept} already had a path.")
        if missing:
            parts.append("Not found: " + ", ".join(missing) + ".")
        self.emu_detect_all_lbl.setText(" ".join(parts))

    def _emu_on_args(self, pid, edit, warn_lbl):
        self._emu_commit(pid, "args_template", edit.text())
        warn_lbl.setText(self._emu_args_warning(edit.text()))
        warn_lbl.setVisible(bool(warn_lbl.text()))

    def _emu_on_extensions(self, pid, edit):
        self._emu_commit(pid, "rom_extensions", edit.text())
        # Show what was actually stored (lowercased, dots added, de-duplicated).
        tidy = emulators.format_extensions(edit.text())
        if tidy != edit.text():
            edit.setText(tidy)

    def _emu_reset_defaults(self, pid, args_edit, ext_edit, warn_lbl):
        """Put this platform's arguments and ROM file types back to the
        shipped defaults. Does not touch the emulator choice or path."""
        db.set_emulator_config(
            pid,
            args_template=emulators.DEFAULT_ARGS,
            rom_extensions=emulators.default_extensions(pid),
        )
        args_edit.setText(emulators.DEFAULT_ARGS)
        ext_edit.setText(emulators.format_extensions(emulators.default_extensions(pid)))
        warn_lbl.setText("")
        warn_lbl.setVisible(False)

    # -- Games Folders -----------------------------------------------------------

    def _build_games_folders_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Games Folders")

        desc = QLabel(
            "Where each category's games are scanned from. By default that is "
            "the category's own folder under the NAS Games Path - and for "
            "Switch, its \"titles\" subfolder (the layout a NUT server needs) "
            "when that folder exists. If you ever restructure, type or browse "
            "to the new folder here: an absolute path, or one relative to the "
            "category folder. Leave a field empty to use the default. "
            "Changes apply on the next scan."
        )
        desc.setFont(QFont("DM Sans", 11))
        desc.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 12px;")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        bar = QHBoxLayout()
        bar.setSpacing(12)
        self.gf_check_btn = ActionButton("Check folders")
        self.gf_check_btn.setToolTip("Look at the disk and show whether each folder exists")
        self.gf_check_btn.clicked.connect(self._gf_check_all)
        bar.addWidget(self.gf_check_btn)
        self.gf_rescan_btn = ActionButton("Rescan now")
        self.gf_rescan_btn.clicked.connect(self._gf_rescan)
        bar.addWidget(self.gf_rescan_btn)
        self.gf_msg_lbl = QLabel("")
        self.gf_msg_lbl.setFont(QFont("DM Sans", 10))
        self.gf_msg_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.gf_msg_lbl.setWordWrap(True)
        bar.addWidget(self.gf_msg_lbl, 1)
        layout.addLayout(bar)

        layout.addWidget(SectionHeader("Categories"))

        self.gf_list_container = QWidget()
        self.gf_list_container.setStyleSheet("background: transparent;")
        self.gf_list_layout = QVBoxLayout(self.gf_list_container)
        self.gf_list_layout.setContentsMargins(0, 0, 0, 0)
        self.gf_list_layout.setSpacing(10)
        layout.addWidget(self.gf_list_container)

        self._gf_cards = []
        self._refresh_games_folders()

        layout.addStretch()
        return scroll

    def _refresh_games_folders(self):
        import games_roots
        while self.gf_list_layout.count():
            item = self.gf_list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._gf_cards = []
        try:
            cats = games_roots.list_categories()
        except Exception as e:
            log.warning("Games Folders: could not read categories: %s", e)
            cats = []
        if not cats:
            empty = QLabel("No categories yet. Set the NAS Games Path and run a scan first.")
            empty.setFont(QFont("DM Sans", 11))
            empty.setStyleSheet(f"color: {COLORS['text_muted']};")
            self.gf_list_layout.addWidget(empty)
            return
        nas = db.get_setting("nas_path", "")
        for cat in cats:
            self.gf_list_layout.addWidget(self._make_games_folder_card(cat, nas))

    def _make_games_folder_card(self, cat: dict, nas: str) -> QWidget:
        import os
        import games_roots
        folder = cat["folder_name"]
        pid = cat["platform_type"]
        state = {"saved": cat["games_path"]}

        card = QWidget()
        card.setObjectName("gfCard")
        card.setStyleSheet(f"""
            QWidget#gfCard {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
            }}
        """)
        v = QVBoxLayout(card)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(8)

        def _plain(lbl, color, size=9, mono=True):
            lbl.setFont(QFont("DM Mono" if mono else "DM Sans", size))
            lbl.setStyleSheet(f"color: {color}; background: transparent; border: none;")
            return lbl

        head = QHBoxLayout()
        head.setSpacing(10)
        title_text = cat["display_name"] + ("  (blacklisted)" if cat["blacklisted"] else "")
        title = QLabel(title_text)
        title.setFont(QFont("DM Sans", 12, QFont.Weight.Medium))
        title.setStyleSheet(f"color: {COLORS['text']}; background: transparent; border: none;")
        head.addWidget(title)
        head.addStretch()
        head.addWidget(_plain(QLabel(platforms.platform_label(pid)), COLORS["text_muted"]))
        v.addLayout(head)

        row = QHBoxLayout()
        row.setSpacing(6)
        edit = QLineEdit(state["saved"])
        edit.setFont(QFont("DM Mono", 10))
        edit.setStyleSheet(f"color: {COLORS['accent2']};")
        edit.setPlaceholderText("Default")
        row.addWidget(edit, 1)
        browse = QPushButton("…")
        browse.setFixedSize(30, 30)
        browse.setFont(QFont("DM Sans", 12))
        browse.setToolTip("Browse…")
        row.addWidget(browse)
        reset = ActionButton("Use default")
        row.addWidget(reset)
        v.addLayout(row)

        status = _plain(QLabel(""), COLORS["text_muted"], size=9)
        status.setWordWrap(True)
        v.addWidget(status)

        def _show_default():
            status.setText("Default: " + games_roots.default_hint(nas, folder, pid))
            status.setStyleSheet(
                f"color: {COLORS['text_muted']}; background: transparent; border: none;")

        def _show_custom():
            status.setText("Scanning: " + state["saved"])
            status.setStyleSheet(
                f"color: {COLORS['text_muted']}; background: transparent; border: none;")

        (_show_custom if state["saved"] else _show_default)()

        def _commit():
            # editingFinished fires on every focus loss; write only on a real change.
            text = edit.text().strip()
            if text == state["saved"]:
                return
            games_roots.set_games_path(folder, text)
            state["saved"] = text
            (_show_custom if text else _show_default)()
            self.gf_msg_lbl.setText("Saved. Rescan for it to take effect.")

        def _browse():
            cur = os.path.expanduser(edit.text().strip() or nas or "")
            start = cur if cur and os.path.isdir(cur) else str(Path.home())
            picked = QFileDialog.getExistingDirectory(
                self, f"Games folder for {cat['display_name']}", start)
            if picked:
                edit.setText(picked)
                _commit()

        def _reset():
            edit.setText("")
            _commit()

        edit.editingFinished.connect(_commit)
        browse.clicked.connect(_browse)
        reset.clicked.connect(_reset)

        self._gf_cards.append({
            "folder": folder, "pid": pid, "status": status,
            "saved": lambda s=state: s["saved"],
        })
        return card

    def _gf_check_all(self):
        import games_roots
        nas = db.get_setting("nas_path", "")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            for c in getattr(self, "_gf_cards", []):
                text, ok = games_roots.check_text(nas, c["folder"], c["pid"], c["saved"]())
                c["status"].setText(text)
                c["status"].setStyleSheet(
                    f"color: {'#4ade80' if ok else COLORS['danger']}; "
                    "background: transparent; border: none;")
        finally:
            QApplication.restoreOverrideCursor()

    def _gf_rescan(self):
        nas = db.get_setting("nas_path", "")
        if nas and nas.strip() not in ("", "/"):
            self.rescan_requested.emit(nas)
            self.gf_msg_lbl.setText("Scan started…")
        else:
            self.gf_msg_lbl.setText("Set the NAS Games Path first (NAS Connection).")

    # -- Re-classify a category's games after its platform changes -------------

    def _start_reclassify(self, folder: str):
        """Games already scanned into this category keep their old install type
        until the next scan - re-classify them now, off the UI thread."""
        from PyQt6.QtWidgets import QApplication
        workers = getattr(self, "_reclass_workers", None)
        if workers is None:
            workers = self._reclass_workers = []
        w = _ReclassifyWorker(folder, self)
        w.done.connect(self._on_reclassify_done)

        def _cleanup(w=w):
            if w in self._reclass_workers:
                self._reclass_workers.remove(w)
            w.deleteLater()
        w.finished.connect(_cleanup)
        app = QApplication.instance()
        if app is not None:
            # Never let the app exit with this thread still running.
            app.aboutToQuit.connect(
                lambda w=w: (w.requestInterruption(), w.wait(3000)))
        workers.append(w)
        w.start()

    def _on_reclassify_done(self, folder: str, count: int):
        self.reload_requested.emit()

    # ── Tags ─────────────────────────────────────────────────────────────────

    def _build_tags_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Tags")

        desc = QLabel(
            "Tags are shared across every game regardless of category. New "
            "tags are auto-imported from IGDB genres during metadata fetch, "
            "or added manually from a game's detail page. Rename a tag to "
            "relabel it everywhere it's used; delete a tag to remove it "
            "from every game and stop it from being auto-imported again."
        )
        desc.setFont(QFont("DM Sans", 11))
        desc.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 12px;")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        layout.addWidget(SectionHeader("Active Tags"))

        self.tags_active_container = QWidget()
        self.tags_active_container.setStyleSheet("background: transparent;")
        self.tags_active_layout = QVBoxLayout(self.tags_active_container)
        self.tags_active_layout.setContentsMargins(0, 0, 0, 0)
        self.tags_active_layout.setSpacing(6)
        layout.addWidget(self.tags_active_container)

        layout.addSpacing(20)
        layout.addWidget(SectionHeader("Suppressed Tags"))

        suppressed_note = QLabel(
            "Deleted tags stay listed here so they can be brought back. "
            "Reinstating a tag does not retroactively re-add it to any "
            "game — it just allows it to be created again (manually, or "
            "via IGDB auto-import) going forward."
        )
        suppressed_note.setFont(QFont("DM Sans", 10))
        suppressed_note.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 6px;")
        suppressed_note.setWordWrap(True)
        layout.addWidget(suppressed_note)

        self.tags_suppressed_container = QWidget()
        self.tags_suppressed_container.setStyleSheet("background: transparent;")
        self.tags_suppressed_layout = QVBoxLayout(self.tags_suppressed_container)
        self.tags_suppressed_layout.setContentsMargins(0, 0, 0, 0)
        self.tags_suppressed_layout.setSpacing(6)
        layout.addWidget(self.tags_suppressed_container)

        self._refresh_tags_list()

        layout.addStretch()
        return scroll

    def _refresh_tags_list(self):
        # Active tags
        while self.tags_active_layout.count():
            item = self.tags_active_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        active = db.get_all_tags()
        if not active:
            empty = QLabel("No tags yet — tags appear here once auto-imported "
                           "from IGDB genres or added on a game's detail page.")
            empty.setFont(QFont("DM Sans", 11))
            empty.setStyleSheet(f"color: {COLORS['text_muted']};")
            empty.setWordWrap(True)
            self.tags_active_layout.addWidget(empty)
        else:
            for tag in active:
                self.tags_active_layout.addWidget(self._make_active_tag_row(tag))

        # Suppressed tags
        while self.tags_suppressed_layout.count():
            item = self.tags_suppressed_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        suppressed = db.get_suppressed_tags()
        if not suppressed:
            empty2 = QLabel("No suppressed tags.")
            empty2.setFont(QFont("DM Sans", 11))
            empty2.setStyleSheet(f"color: {COLORS['text_muted']};")
            self.tags_suppressed_layout.addWidget(empty2)
        else:
            for tag in suppressed:
                self.tags_suppressed_layout.addWidget(self._make_suppressed_tag_row(tag))

    def _make_active_tag_row(self, tag) -> QWidget:
        row = QWidget()
        row.setStyleSheet(f"""
            QWidget {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
            }}
        """)
        row_l = QHBoxLayout(row)
        row_l.setContentsMargins(12, 8, 8, 8)
        row_l.setSpacing(8)

        name_edit = QLineEdit(tag["name"])
        name_edit.setFont(QFont("DM Sans", 11))
        name_edit.setStyleSheet(f"color: {COLORS['text']}; min-width: 160px;")
        name_edit.editingFinished.connect(
            lambda tid=tag["id"], e=name_edit, old=tag["name"]:
                self._on_rename_tag(tid, e.text().strip(), old)
        )
        row_l.addWidget(name_edit, 1)

        count = tag["usage_count"] or 0
        count_lbl = QLabel(f"{count} game{'s' if count != 1 else ''}")
        count_lbl.setFont(QFont("DM Mono", 9))
        count_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']}; background: transparent; border: none;")
        row_l.addWidget(count_lbl)

        delete_btn = QPushButton("✕ Delete")
        delete_btn.setFont(QFont("DM Sans", 10))
        delete_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['surface3']};
                border: 1px solid {COLORS['border']};
                border-radius: 6px; color: {COLORS['text_muted']};
                padding: 4px 10px;
            }}
            QPushButton:hover {{
                color: {COLORS['danger']};
                border-color: rgba(248,113,113,0.4);
            }}
        """)
        delete_btn.clicked.connect(
            lambda _, tid=tag["id"], name=tag["name"], n=count: self._on_delete_tag(tid, name, n)
        )
        row_l.addWidget(delete_btn)

        return row

    def _make_suppressed_tag_row(self, tag) -> QWidget:
        row = QWidget()
        row.setStyleSheet(f"""
            QWidget {{
                background: rgba(107,114,128,0.06);
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
            }}
        """)
        row_l = QHBoxLayout(row)
        row_l.setContentsMargins(12, 8, 8, 8)
        row_l.setSpacing(8)

        name_lbl = QLabel(tag["name"])
        name_lbl.setFont(QFont("DM Sans", 11))
        name_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']}; background: transparent; border: none;")
        row_l.addWidget(name_lbl, 1)

        reinstate_btn = QPushButton("↺  Reinstate")
        reinstate_btn.setFont(QFont("DM Sans", 10))
        reinstate_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['surface3']};
                border: 1px solid {COLORS['border']};
                border-radius: 6px; color: {COLORS['text_dim']};
                padding: 4px 10px;
            }}
            QPushButton:hover {{
                color: {COLORS['accent']};
                border-color: rgba(232,199,106,0.4);
            }}
        """)
        reinstate_btn.clicked.connect(
            lambda _, tid=tag["id"]: self._on_reinstate_tag(tid)
        )
        row_l.addWidget(reinstate_btn)

        return row

    def _on_rename_tag(self, tag_id: int, new_name: str, old_name: str = None):
        # editingFinished fires on every focus loss, even with no edit — and
        # this handler rebuilds the whole tag list, which destroys the very
        # widget being navigated (and kicked the controller focus out).
        if old_name is not None and new_name == old_name:
            return
        if not new_name:
            self._refresh_tags_list()   # revert the blanked edit back to its old name
            return
        db.rename_tag(tag_id, new_name)
        self._refresh_tags_list()
        self.reload_requested.emit()

    def _on_delete_tag(self, tag_id: int, name: str, usage_count: int):
        from PyQt6.QtWidgets import QMessageBox
        msg = QMessageBox(self)
        msg.setWindowTitle("Delete Tag")
        msg.setText(f"Delete tag '{name}'?")
        if usage_count:
            msg.setInformativeText(
                f"This will remove it from {usage_count} game"
                f"{'s' if usage_count != 1 else ''}. It also won't be "
                "auto-imported again from IGDB genres until you reinstate "
                "it below. This cannot be undone.")
        else:
            msg.setInformativeText(
                "This tag isn't attached to any game currently. It won't "
                "be auto-imported again from IGDB genres until reinstated.")
        msg.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        msg.setDefaultButton(QMessageBox.StandardButton.Cancel)
        msg.setStyleSheet(
            f"QMessageBox {{ background: {COLORS['surface']}; "
            f"color: {COLORS['text']}; }}")
        if msg.exec() != QMessageBox.StandardButton.Yes:
            return
        db.delete_tag(tag_id)
        self._refresh_tags_list()
        self.reload_requested.emit()

    def _on_reinstate_tag(self, tag_id: int):
        db.reinstate_tag(tag_id)
        self._refresh_tags_list()

    # ── API Keys ──────────────────────────────────────────────────────────────

    def _build_api_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("API Keys")

        layout.addWidget(SectionHeader("SteamGridDB"))
        def _test_sgdb(key):
            import requests as _req
            try:
                r = _req.get("https://www.steamgriddb.com/api/v2/search/autocomplete/test",
                             headers={"Authorization": f"Bearer {key}"}, timeout=8)
                if r.status_code == 200:
                    return True, "Valid key — SteamGridDB connected"
                elif r.status_code == 401:
                    return False, "Invalid key (401 Unauthorized)"
                else:
                    return False, f"Unexpected response: {r.status_code}"
            except Exception as e:
                return False, f"Connection error: {e}"

        self._api_key_row(layout, "sgdb_api_key",
                          "API Key",
                          "Used for cover art, hero banners, logos and icons.  steamgriddb.com → Profile → API",
                          test_fn=_test_sgdb)
        art_combo = QComboBox()
        for label, val in [("Alternate / Fan Art", "alternate"),
                            ("Official", "official"),
                            ("Any", "")]:
            art_combo.addItem(label, val)
        idx = art_combo.findData(db.get_setting("sgdb_art_style", "alternate"))
        art_combo.setCurrentIndex(max(0, idx))
        art_combo.currentIndexChanged.connect(
            lambda: self._save("sgdb_art_style", art_combo.currentData())
        )
        self._make_setting_row(layout, "sgdb_art_style",
                               "Preferred Art Style",
                               "Which style of cover art to prefer when multiple are available",
                               art_combo)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("IGDB  (optional — enables descriptions, dates, genres)"))
        self._api_key_row(layout, "igdb_client_id",
                          "Client ID",
                          "From dev.twitch.tv — register your app for free")
        self._api_key_row(layout, "igdb_client_secret",
                          "Client Secret",
                          "Required alongside Client ID", secret=True)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("RAWG  (optional — fills descriptions, dates, genres IGDB lacks)"))
        self._api_key_row(layout, "rawg_api_key",
                          "API Key",
                          "Free key from rawg.io/apidocs (\u201cGet API Key\u201d) — "
                          "personal/hobby use, 20,000 requests/month. "
                          "Nothing to submit or get approved.", secret=True)

        layout.addStretch()
        return scroll

    def _api_key_row(self, layout, key, label, desc, secret=False, test_fn=None):
        row_widget = QWidget()
        row_widget.setStyleSheet("background: transparent;")
        row_l = QVBoxLayout(row_widget)
        row_l.setContentsMargins(0, 0, 0, 0)
        row_l.setSpacing(4)

        input_row = QHBoxLayout()
        input_row.setContentsMargins(0, 0, 0, 0)
        input_row.setSpacing(8)

        edit = QLineEdit(db.get_setting(key, ""))
        edit.setFont(QFont("DM Mono", 10))
        edit.setStyleSheet(f"color: {COLORS['accent2']}; min-width: 200px;")
        edit.setPlaceholderText("Not configured")
        if secret:
            edit.setEchoMode(QLineEdit.EchoMode.Password)
        input_row.addWidget(edit, 1)

        # Store so load_settings() can update this field
        if not hasattr(self, "_api_key_edits"):
            self._api_key_edits = {}
        self._api_key_edits[key] = edit

        apply_btn = QPushButton("Apply")
        apply_btn.setFont(QFont("DM Sans", 10, QFont.Weight.Medium))
        apply_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['accent']}; border: none;
                border-radius: 5px; color: #000;
                padding: 5px 12px; font-weight: 600;
            }}
            QPushButton:hover {{ background: #f0d47a; }}
        """)

        status_lbl = QLabel("")
        status_lbl.setFont(QFont("DM Sans", 10))
        status_lbl.setStyleSheet("color: transparent; background: transparent;")

        def _apply_key():
            v = edit.text().strip()
            self._save(key, v)
            if test_fn and v:
                status_lbl.setText("Testing…")
                status_lbl.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
                ok, msg = test_fn(v)
                if ok:
                    status_lbl.setText(f"✓ {msg}")
                    status_lbl.setStyleSheet("color: #4ade80; background: transparent;")
                else:
                    status_lbl.setText(f"✗ {msg}")
                    status_lbl.setStyleSheet(f"color: {COLORS['danger']}; background: transparent;")
            elif v:
                status_lbl.setText("✓ Saved")
                status_lbl.setStyleSheet("color: #4ade80; background: transparent;")
            else:
                status_lbl.setText("Cleared")
                status_lbl.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")

        apply_btn.clicked.connect(_apply_key)
        input_row.addWidget(apply_btn)
        row_l.addLayout(input_row)
        row_l.addWidget(status_lbl)

        self._make_setting_row(layout, key, label, desc, row_widget)

    # ── Wine ─────────────────────────────────────────────────────────────────

    def _build_wine_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Wine")

        # Explanation
        explain = QLabel(
            "VaultPlay installs games using Wine prefixes. Each game gets its own "
            "isolated prefix at ~/.local/share/wineprefixes/<name>. The prefix is "
            "created with wineboot and redists installed via winetricks."
        )
        explain.setFont(QFont("DM Sans", 11))
        explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        explain.setWordWrap(True)
        layout.addWidget(explain)

        layout.addWidget(SectionHeader("Defaults"))

        prefix_combo = QComboBox()
        for label, val in [("New prefix per game (recommended)", "per_game"),
                            ("Use default ~/.wine (shared)", "default")]:
            prefix_combo.addItem(label, val)
        idx = prefix_combo.findData(db.get_setting("default_prefix_mode", "per_game"))
        prefix_combo.setCurrentIndex(max(0, idx))
        prefix_combo.currentIndexChanged.connect(
            lambda: self._save("default_prefix_mode", prefix_combo.currentData())
        )
        self._make_setting_row(layout, "default_prefix_mode",
                               "Default Wine Prefix Mode",
                               "Per-game prefixes keep games isolated from each other.",
                               prefix_combo)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Wine Drives"))
        drives_note = QLabel(
            "New Wine prefixes map your external drives as D:, E:, ... Wine reads "
            "every mapped drive when it starts, so a failing disk can make installs "
            "hang. Turn a drive off to keep it out of Wine. The list comes from the "
            "system mount table - nothing is read from the drives themselves."
        )
        drives_note.setFont(QFont("DM Sans", 11))
        drives_note.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        drives_note.setWordWrap(True)
        layout.addWidget(drives_note)
        drives_holder = QWidget()
        drives_lay = QVBoxLayout(drives_holder)
        drives_lay.setContentsMargins(0, 0, 0, 0)
        drives_lay.setSpacing(0)
        layout.addWidget(drives_holder)

        def _toggle_drive(path, mapped):
            import installer as _inst
            ex = set(_inst.excluded_mounts())
            if mapped:
                ex.discard(path)
            else:
                ex.add(path)
            _inst.set_excluded_mounts(ex)
            if not mapped:
                _inst.unmap_excluded_drives()

        def _fill_drives():
            import installer as _inst
            while drives_lay.count():
                item = drives_lay.takeAt(0)
                w = item.widget()
                if w is not None:
                    w.setParent(None)
                    w.deleteLater()
            mounts = _inst.list_candidate_mounts()
            excluded = set(_inst.excluded_mounts())
            if not mounts:
                empty = QLabel("No external drives found under /run/media, /mnt or /media.")
                empty.setFont(QFont("DM Sans", 11))
                empty.setStyleSheet(f"color: {COLORS['text_muted']};")
                drives_lay.addWidget(empty)
                return
            for mpath, fstype in mounts:
                toggle = SettingsToggle(str(mpath) not in excluded)
                toggle.changed.connect(lambda v, p=str(mpath): _toggle_drive(p, v))
                row = SettingsRow(mpath.name, f"{mpath}  ({fstype}) - map as a Wine drive")
                row.add_control(toggle)
                drives_lay.addWidget(row)

        drives_refresh = QPushButton("Refresh drive list")
        drives_refresh.clicked.connect(lambda _=False: _fill_drives())
        layout.addWidget(drives_refresh, alignment=Qt.AlignmentFlag.AlignLeft)
        _fill_drives()

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Installed Proton / Wine Versions"))

        ver_note = QLabel(
            "Detected from ~/.local/share/lutris/runners/wine/, "
            "~/.steam/root/compatibilitytools.d/, and Steam's compatibilitytools.d. "
            "Install more versions using ProtonUp-Qt (recommended) or Lutris."
        )
        ver_note.setFont(QFont("DM Sans", 11))
        ver_note.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        ver_note.setWordWrap(True)
        layout.addWidget(ver_note)

        # Show detected versions
        self.wine_versions_list = QWidget()
        self.wine_versions_list.setStyleSheet("background: transparent;")
        self._wine_ver_layout = QVBoxLayout(self.wine_versions_list)
        self._wine_ver_layout.setContentsMargins(0, 0, 0, 0)
        self._wine_ver_layout.setSpacing(4)
        self._refresh_wine_versions()
        layout.addWidget(self.wine_versions_list)

        refresh_ver_row = SettingsRow("", "")
        refresh_ver_btn = ActionButton("Refresh Detected Versions")
        refresh_ver_btn.clicked.connect(lambda: self._refresh_wine_versions())
        refresh_ver_row.add_control(refresh_ver_btn)
        layout.addWidget(refresh_ver_row)

        # Default version selector
        layout.addSpacing(16)
        self.default_wine_combo = QComboBox()
        self.default_wine_combo.setMinimumWidth(280)
        self._populate_wine_combo()
        self.default_wine_combo.currentIndexChanged.connect(
            lambda: self._save("default_proton_version",
                               self.default_wine_combo.currentData() or "")
        )
        self._make_setting_row(layout, "default_proton_version",
                               "Default Version (no ProtonDB data)",
                               "Used when ProtonDB has no recommendation for a game.",
                               self.default_wine_combo)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Redistributables"))

        detect_toggle = SettingsToggle(
            db.get_setting("auto_detect_redists", "true") == "true")
        detect_toggle.changed.connect(
            lambda v: self._save("auto_detect_redists", "true" if v else "false"))
        self._make_setting_row(layout, "auto_detect_redists",
                               "Auto-detect Required Redists via SteamDB",
                               "Query Steam API for depot-based redistributable requirements "
                               "when installing a game that has a Steam App ID.",
                               detect_toggle)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("ProtonDB"))

        protondb_explain = QLabel(
            "ProtonDB data is fetched live from protondb.com for each game that has a "
            "Steam App ID. Per-game community report counts are stored locally and shown "
            "in the install dialog so you can see which Proton version the community "
            "recommends and make your own choice. No API key required."
        )
        protondb_explain.setFont(QFont("DM Sans", 11))
        protondb_explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        protondb_explain.setWordWrap(True)
        layout.addWidget(protondb_explain)

        protondb_toggle = SettingsToggle(
            db.get_setting("protondb_auto_fetch", "true") == "true")
        protondb_toggle.changed.connect(
            lambda v: self._save("protondb_auto_fetch", "true" if v else "false"))
        self._make_setting_row(layout, "protondb_auto_fetch",
                               "Auto-fetch ProtonDB Compatibility",
                               "Fetch tier and per-version report counts after metadata "
                               "is retrieved. Runs in the background. No API key required.",
                               protondb_toggle)

        # Last fetched status
        pdb_status_row = SettingsRow(
            "Last Fetched",
            "When ProtonDB data was last refreshed for your library.")
        self.pdb_last_fetched_lbl = QLabel("")
        self.pdb_last_fetched_lbl.setFont(QFont("DM Mono", 9))
        self.pdb_last_fetched_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self._refresh_pdb_status_label()
        pdb_status_row.add_control(self.pdb_last_fetched_lbl)
        layout.addWidget(pdb_status_row)

        refresh_pdb_row = SettingsRow(
            "Refresh ProtonDB Data",
            "Re-fetches tier and per-version report counts for all games with a "
            "Steam App ID. Clears existing ProtonDB data first so everything is "
            "pulled fresh from protondb.com.")
        self.pdb_refresh_btn = ActionButton("Refresh Now")
        self.pdb_refresh_btn.clicked.connect(self._refresh_all_protondb)
        refresh_pdb_row.add_control(self.pdb_refresh_btn)
        layout.addWidget(refresh_pdb_row)

        self.pdb_status_lbl = QLabel("")
        self.pdb_status_lbl.setFont(QFont("DM Mono", 9))
        self.pdb_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        layout.addWidget(self.pdb_status_lbl)

        # ── Redistributables ──────────────────────────────────────────────────
        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Redistributables"))

        redist_explain = QLabel(
            "VaultPlay builds a per-game redistributable list from SteamCMD depot "
            "data and stores it in redists.json in your config folder. This file "
            "can be exported and imported to share data with another machine that "
            "doesn't have SteamCMD installed."
        )
        redist_explain.setFont(QFont("DM Sans", 11))
        redist_explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        redist_explain.setWordWrap(True)
        layout.addWidget(redist_explain)

        # SteamCMD status
        steamcmd_row = SettingsRow("SteamCMD", "Required for fetching redistributable data")
        self.steamcmd_status_lbl = QLabel("")
        self.steamcmd_status_lbl.setFont(QFont("DM Mono", 9))
        self._refresh_steamcmd_status()
        steamcmd_row.add_control(self.steamcmd_status_lbl)
        layout.addWidget(steamcmd_row)

        # File stats
        redist_stats_row = SettingsRow("redists.json", "Current redistributable data file")
        self.redist_stats_lbl = QLabel("")
        self.redist_stats_lbl.setFont(QFont("DM Mono", 9))
        self.redist_stats_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self._refresh_redist_stats()
        redist_stats_row.add_control(self.redist_stats_lbl)
        layout.addWidget(redist_stats_row)

        # Refresh missing
        refresh_missing_row = SettingsRow(
            "Fetch Missing Data",
            "Runs SteamCMD for all PC games not yet in redists.json. "
            "Skips games already processed.")
        self.redist_missing_btn = ActionButton("Fetch Missing")
        self.redist_missing_btn.clicked.connect(self._refresh_redists_missing)
        refresh_missing_row.add_control(self.redist_missing_btn)
        layout.addWidget(refresh_missing_row)

        # Refresh all
        refresh_all_row = SettingsRow(
            "Refresh All Data",
            "Re-runs SteamCMD for every PC game with a Steam App ID. "
            "Overwrites existing entries with fresh data.")
        self.redist_all_btn = ActionButton("Refresh All")
        self.redist_all_btn.clicked.connect(self._refresh_redists_all)
        refresh_all_row.add_control(self.redist_all_btn)
        layout.addWidget(refresh_all_row)

        self.redist_status_lbl = QLabel("")
        self.redist_status_lbl.setFont(QFont("DM Mono", 9))
        self.redist_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        layout.addWidget(self.redist_status_lbl)

        # Export / Import
        layout.addSpacing(8)
        export_row = SettingsRow(
            "Export redists.json",
            "Save a copy to share with another machine.")
        export_btn = ActionButton("Export…")
        export_btn.clicked.connect(self._export_redists)
        export_row.add_control(export_btn)
        layout.addWidget(export_row)

        import_row = SettingsRow(
            "Import redists.json",
            "Load data from another machine. Imported entries overwrite local ones.")
        import_btn = ActionButton("Import…")
        import_btn.clicked.connect(self._import_redists)
        import_row.add_control(import_btn)
        layout.addWidget(import_row)

        self.redist_import_lbl = QLabel("")
        self.redist_import_lbl.setFont(QFont("DM Mono", 9))
        self.redist_import_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        layout.addWidget(self.redist_import_lbl)

        layout.addStretch()
        return scroll

    def _refresh_wine_versions(self):
        import protondb as protondb_mod
        while self._wine_ver_layout.count():
            item = self._wine_ver_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        versions = protondb_mod.get_versions_for_ui()
        if not versions:
            lbl = QLabel("No Proton/Wine versions found. Install via ProtonUp-Qt.")
            lbl.setFont(QFont("DM Sans", 11))
            lbl.setStyleSheet(f"color: {COLORS['danger']};")
            self._wine_ver_layout.addWidget(lbl)
        else:
            for label, value in versions:
                row = QWidget()
                row.setStyleSheet(
                    f"background: {COLORS['surface2']}; border: 1px solid {COLORS['border']};"
                    f" border-radius: 6px;")
                rl = QHBoxLayout(row)
                rl.setContentsMargins(12, 6, 12, 6)
                name_lbl = QLabel(label)
                name_lbl.setFont(QFont("DM Mono", 10))
                name_lbl.setStyleSheet(
                    f"color: {COLORS['accent2']}; background: transparent; border: none;")
                rl.addWidget(name_lbl, 1)
                self._wine_ver_layout.addWidget(row)
        # Also refresh the combo
        self._populate_wine_combo()

    def _populate_wine_combo(self):
        import protondb as protondb_mod
        if not hasattr(self, "default_wine_combo"):
            return
        # Block signals so repopulating doesn't fire currentIndexChanged and
        # overwrite the saved setting with whatever item lands at index 0.
        self.default_wine_combo.blockSignals(True)
        self.default_wine_combo.clear()
        versions = protondb_mod.get_versions_for_ui()
        current = db.get_setting("default_proton_version", "")
        if not versions:
            self.default_wine_combo.addItem("No versions found", "")
        else:
            for label, value in versions:
                self.default_wine_combo.addItem(label, value)
            idx = self.default_wine_combo.findData(current)
            if idx >= 0:
                self.default_wine_combo.setCurrentIndex(idx)
        self.default_wine_combo.blockSignals(False)

    def _refresh_pdb_status_label(self):
        """Update the last-fetched label from DB."""
        if not hasattr(self, "pdb_last_fetched_lbl"):
            return
        try:
            # Find most recent protondb_fetched_at across all metadata rows
            with db.get_connection() as conn:
                row = conn.execute(
                    "SELECT MAX(protondb_fetched_at) AS last_at, "
                    "COUNT(CASE WHEN protondb_tier IS NOT NULL THEN 1 END) AS with_data, "
                    "COUNT(CASE WHEN steam_app_id IS NOT NULL THEN 1 END) AS eligible "
                    "FROM metadata"
                ).fetchone()
            if row and row["last_at"]:
                last_at = row["last_at"][:16].replace("T", " ")
                with_data = row["with_data"] or 0
                eligible  = row["eligible"] or 0
                self.pdb_last_fetched_lbl.setText(
                    f"{last_at}  ·  {with_data}/{eligible} games have data")
                self.pdb_last_fetched_lbl.setStyleSheet("color: #4ade80;")
            else:
                self.pdb_last_fetched_lbl.setText("Never fetched")
                self.pdb_last_fetched_lbl.setStyleSheet(
                    f"color: {COLORS['text_muted']};")
        except Exception:
            self.pdb_last_fetched_lbl.setText("—")
            self.pdb_last_fetched_lbl.setStyleSheet(
                f"color: {COLORS['text_muted']};")

    def _refresh_all_protondb(self):
        import protondb as protondb_mod
        from PyQt6.QtCore import QThread, pyqtSignal as _Signal

        class _Worker(QThread):
            status = _Signal(str)
            done   = _Signal(int)   # games_updated count

            def run(self):
                try:
                    import time as _time

                    # Clear existing ProtonDB data so everything is fetched fresh.
                    # protondb_internal_id is intentionally preserved — old hashes
                    # remain valid and save a counts.json fetch per game.
                    db.reset_protondb_data()

                    games    = db.get_all_games()
                    eligible = [g for g in games if _safe_get(g, "steam_app_id")]
                    total    = len(eligible)
                    count    = 0

                    self.status.emit(
                        f"Fetching ProtonDB data for {total} games…")

                    # Fetch counts.json once for the whole batch
                    counts = protondb_mod.fetch_counts()
                    if not counts:
                        self.status.emit(
                            "⚠ Could not fetch ProtonDB counts.json — "
                            "will use cached hashes only")

                    for g in eligible:
                        result = protondb_mod.fetch_and_store(g["id"], counts=counts)
                        if result:
                            count += 1
                        self.status.emit(
                            f"Fetching… {count}/{total} — "
                            f"{_safe_get(g, 'display_name') or ''}")
                        _time.sleep(0.05)

                    self.done.emit(count)
                except Exception as e:
                    import logging
                    logging.getLogger(__name__).error(
                        "ProtonDB refresh failed: %s", e)
                    self.status.emit(f"✗ Error: {e}")
                    self.done.emit(0)

        self.pdb_refresh_btn.setEnabled(False)
        self.pdb_refresh_btn.setText("Refreshing…")
        self.pdb_status_lbl.setText("Starting…")
        self.pdb_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")

        self._pdb_worker = _Worker()
        self._pdb_worker.status.connect(self.pdb_status_lbl.setText)
        self._pdb_worker.done.connect(self._on_pdb_refresh_done)
        self._pdb_worker.start()

    def _on_pdb_refresh_done(self, count: int):
        self.pdb_status_lbl.setText(
            f"✓ Done — {count} game(s) updated")
        self.pdb_status_lbl.setStyleSheet("color: #4ade80;")
        self.pdb_refresh_btn.setText("Refresh Now")
        self.pdb_refresh_btn.setEnabled(True)
        self._refresh_pdb_status_label()

    # ── Redistributables helpers ──────────────────────────────────────────────

    def _refresh_steamcmd_status(self):
        if not hasattr(self, "steamcmd_status_lbl"):
            return
        import redists as redists_mod
        if redists_mod.is_steamcmd_available():
            import shutil
            path = shutil.which("steamcmd")
            self.steamcmd_status_lbl.setText("● Detected at " + str(path))
            self.steamcmd_status_lbl.setStyleSheet("color: #4ade80;")
        else:
            self.steamcmd_status_lbl.setText(
                "○ Not installed  (sudo pacman -S steamcmd)")
            self.steamcmd_status_lbl.setStyleSheet(
                f"color: {COLORS['text_muted']};")

    def _refresh_redist_stats(self):
        if not hasattr(self, "redist_stats_lbl"):
            return
        try:
            import redists as redists_mod
            stats = redists_mod.get_stats()
            if not stats["exists"]:
                self.redist_stats_lbl.setText("No file yet")
                self.redist_stats_lbl.setStyleSheet(
                    f"color: {COLORS['text_muted']};")
            else:
                size_kb = stats["file_size"] / 1024
                text = (str(stats["total"]) + " entries  ·  " +
                        str(stats["with_data"]) + " with data  ·  " +
                        str(stats["missing"]) + " missing  ·  " +
                        str(round(size_kb, 1)) + " KB")
                self.redist_stats_lbl.setText(text)
                self.redist_stats_lbl.setStyleSheet(
                    "color: #4ade80;" if stats["missing"] == 0
                    else f"color: {COLORS['text_muted']};")
        except Exception as e:
            self.redist_stats_lbl.setText("Error reading stats")
            self.redist_stats_lbl.setStyleSheet(
                f"color: {COLORS['danger']};")

    def _refresh_redists_missing(self):
        import redists as redists_mod
        if not redists_mod.is_steamcmd_available():
            self.redist_status_lbl.setText(
                "✗ SteamCMD not installed — cannot fetch data")
            self.redist_status_lbl.setStyleSheet(
                f"color: {COLORS['danger']};")
            return
        stats = redists_mod.get_stats()
        if stats["missing"] == 0:
            self.redist_status_lbl.setText(
                "✓ All games already have data — nothing to fetch")
            self.redist_status_lbl.setStyleSheet("color: #4ade80;")
            return
        est_secs = redists_mod.estimate_refresh_seconds(stats["missing"])
        est_mins = round(est_secs / 60, 1)
        self._start_redist_refresh(missing_only=True, estimated_mins=est_mins)

    def _refresh_redists_all(self):
        import redists as redists_mod
        if not redists_mod.is_steamcmd_available():
            self.redist_status_lbl.setText(
                "✗ SteamCMD not installed — cannot fetch data")
            self.redist_status_lbl.setStyleSheet(
                f"color: {COLORS['danger']};")
            return
        stats = redists_mod.get_stats()
        total = stats["total"] + stats["missing"]
        est_secs = redists_mod.estimate_refresh_seconds(total)
        est_mins = round(est_secs / 60, 1)
        self._start_redist_refresh(missing_only=False, estimated_mins=est_mins)

    def _start_redist_refresh(self, missing_only: bool, estimated_mins: float):
        from PyQt6.QtWidgets import QMessageBox
        import redists as redists_mod

        action = "fetch missing" if missing_only else "refresh all"
        reply = QMessageBox.question(
            self,
            "Fetch Redistributable Data",
            "VaultPlay will run SteamCMD to " + action + " redistributable "
            "data for your library.\n\n"
            "Estimated time: ~" + str(estimated_mins) + " minutes\n\n"
            "The app will remain usable while this runs in the background.",
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Ok
        )
        if reply != QMessageBox.StandardButton.Ok:
            return

        from PyQt6.QtCore import QThread
        from PyQt6.QtCore import pyqtSignal as _Signal

        class _Worker(QThread):
            status = _Signal(str)
            done   = _Signal(int)

            def __init__(self, missing_only):
                super().__init__()
                self._missing_only = missing_only

            def run(self):
                import redists as _redists
                fn = _redists.refresh_missing if self._missing_only \
                     else _redists.refresh_all
                count = fn(
                    progress_cb=lambda cur, tot, name:
                        self.status.emit(
                            "Fetching… " + str(cur) + "/" + str(tot) +
                            " — " + name)
                )
                self.done.emit(count)

        self.redist_missing_btn.setEnabled(False)
        self.redist_all_btn.setEnabled(False)
        self.redist_status_lbl.setText("Starting SteamCMD…")
        self.redist_status_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']};")

        self._redist_worker = _Worker(missing_only)
        self._redist_worker.status.connect(self.redist_status_lbl.setText)
        self._redist_worker.done.connect(self._on_redist_refresh_done)
        self._redist_worker.start()

    def _on_redist_refresh_done(self, count: int):
        self.redist_status_lbl.setText(
            "✓ Done — " + str(count) + " game(s) processed")
        self.redist_status_lbl.setStyleSheet("color: #4ade80;")
        self.redist_missing_btn.setEnabled(True)
        self.redist_all_btn.setEnabled(True)
        self._refresh_redist_stats()

    def _export_redists(self):
        from PyQt6.QtWidgets import QFileDialog
        import redists as redists_mod
        if not redists_mod.get_redists_path().exists():
            self.redist_import_lbl.setText(
                "✗ No redists.json to export — run a fetch first")
            self.redist_import_lbl.setStyleSheet(
                f"color: {COLORS['danger']};")
            return
        dest, _ = QFileDialog.getSaveFileName(
            self,
            "Export redists.json",
            str(Path.home() / "redists.json"),
            "JSON files (*.json)"
        )
        if not dest:
            return
        ok = redists_mod.export_redists(Path(dest))
        if ok:
            self.redist_import_lbl.setText("✓ Exported to " + dest)
            self.redist_import_lbl.setStyleSheet("color: #4ade80;")
        else:
            self.redist_import_lbl.setText("✗ Export failed")
            self.redist_import_lbl.setStyleSheet(
                f"color: {COLORS['danger']};")

    def _import_redists(self):
        from PyQt6.QtWidgets import QFileDialog
        import redists as redists_mod
        src, _ = QFileDialog.getOpenFileName(
            self,
            "Import redists.json",
            str(Path.home()),
            "JSON files (*.json)"
        )
        if not src:
            return
        added, updated = redists_mod.import_redists(Path(src))
        self.redist_import_lbl.setText(
            "✓ Import complete — " + str(added) + " added, " +
            str(updated) + " updated")
        self.redist_import_lbl.setStyleSheet("color: #4ade80;")
        self._refresh_redist_stats()

    # ── Appearance    # ── Appearance ────────────────────────────────────────────────────────────

    def _build_appearance_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Appearance")
        layout.addWidget(SectionHeader("Theme"))

        theme_combo = QComboBox()
        for label, val in [("Dark", "dark"), ("Light (coming soon)", "light")]:
            theme_combo.addItem(label, val)
        self._make_setting_row(layout, "theme", "Color Theme",
                               "App color scheme", theme_combo)

        # Accent swatches
        accent_row = SettingsRow("Accent Color", "Primary highlight color")
        swatches_widget = QWidget()
        swatches_widget.setStyleSheet("background: transparent; border: none;")
        sw_layout = QHBoxLayout(swatches_widget)
        sw_layout.setContentsMargins(0, 0, 0, 0)
        sw_layout.setSpacing(8)

        current_accent = db.get_setting("accent_color", "#e8c76a")
        for color in ["#e8c76a", "#5b8dee", "#e85b8d", "#5be89c", "#e8795b", "#b55be8"]:
            swatch = QPushButton()
            swatch.setFixedSize(24, 24)
            selected_style = "border: 2px solid white; transform: scale(1.1);" if color == current_accent else ""
            swatch.setStyleSheet(f"""
                QPushButton {{
                    background: {color};
                    border-radius: 12px;
                    border: 2px solid {'white' if color == current_accent else 'transparent'};
                }}
                QPushButton:hover {{ border: 2px solid rgba(255,255,255,0.6); }}
            """)
            swatch.clicked.connect(lambda _, c=color: self._pick_accent(c))
            sw_layout.addWidget(swatch)
            self._widgets[f"swatch_{color}"] = swatch

        accent_row.add_control(swatches_widget)
        layout.addWidget(accent_row)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Library"))

        size_combo = QComboBox()
        for label, val in [("Small", "small"), ("Medium", "medium"), ("Large", "large")]:
            size_combo.addItem(label, val)
        idx = size_combo.findData(db.get_setting("tile_size", "medium"))
        size_combo.setCurrentIndex(max(0, idx))
        size_combo.currentIndexChanged.connect(
            lambda: self._save("tile_size", size_combo.currentData())
        )
        self._make_setting_row(layout, "tile_size", "Tile Size",
                               "How large game tiles appear in the library grid",
                               size_combo)

        filesize_toggle = SettingsToggle(db.get_setting("show_filesize_on_tile", "false") == "true")
        filesize_toggle.changed.connect(lambda v: self._save("show_filesize_on_tile", "true" if v else "false"))
        self._make_setting_row(layout, "show_filesize_on_tile",
                               "Show File Size on Tile",
                               "Display NAS archive size below title on each tile",
                               filesize_toggle)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Search Scope"))

        search_scope_note = QLabel(
            "The library search box always matches the title. Optionally "
            "include these fields too — matching any enabled field shows the game."
        )
        search_scope_note.setFont(QFont("DM Sans", 11))
        search_scope_note.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 4px;")
        search_scope_note.setWordWrap(True)
        layout.addWidget(search_scope_note)

        title_always_row = SettingsRow("Search Title", "Always searched — cannot be disabled")
        title_always_lbl = QLabel("✓ Always On")
        title_always_lbl.setFont(QFont("DM Sans", 10, QFont.Weight.Medium))
        title_always_lbl.setStyleSheet("color: #4ade80; background: transparent;")
        title_always_row.add_control(title_always_lbl)
        layout.addWidget(title_always_row)

        dev_search_toggle = SettingsToggle(
            db.get_setting("search_scope_developer", "true") == "true")
        dev_search_toggle.changed.connect(
            lambda v: self._save("search_scope_developer", "true" if v else "false"))
        self._make_setting_row(layout, "search_scope_developer",
                               "Search Developer",
                               "Include the developer field when matching search terms",
                               dev_search_toggle)

        pub_search_toggle = SettingsToggle(
            db.get_setting("search_scope_publisher", "true") == "true")
        pub_search_toggle.changed.connect(
            lambda v: self._save("search_scope_publisher", "true" if v else "false"))
        self._make_setting_row(layout, "search_scope_publisher",
                               "Search Publisher",
                               "Include the publisher field when matching search terms",
                               pub_search_toggle)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Selection"))

        selection_note = QLabel(
            "Controls how you enter multi-select mode on the library grid, "
            "for acting on several games at once (favorite, hide, add to "
            "collection, set completion status, refresh metadata)."
        )
        selection_note.setFont(QFont("DM Sans", 11))
        selection_note.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 4px;")
        selection_note.setWordWrap(True)
        layout.addWidget(selection_note)

        method_combo = QComboBox()
        for label, val in [("Long Press", "long_press"),
                            ("Modifier Key", "modifier"),
                            ("Both", "both")]:
            method_combo.addItem(label, val)
        idx = method_combo.findData(db.get_setting("selection_method", "both"))
        method_combo.setCurrentIndex(max(0, idx))
        self._make_setting_row(layout, "selection_method",
                               "Selection Method",
                               "How to enter multi-select mode on a game tile",
                               method_combo)

        long_press_ms_edit = QLineEdit(db.get_setting("selection_long_press_ms", "500"))
        long_press_ms_edit.setFont(QFont("DM Mono", 10))
        long_press_ms_edit.setFixedWidth(80)
        long_press_ms_edit.setStyleSheet(f"color: {COLORS['accent2']};")
        long_press_row = SettingsRow("Long Press Duration",
                                     "Milliseconds to hold before multi-select activates")
        long_press_row.add_control(long_press_ms_edit)
        layout.addWidget(long_press_row)
        self._widgets["selection_long_press_ms"] = long_press_ms_edit

        modifier_combo = QComboBox()
        for label, val in [("Ctrl", "ctrl"), ("Alt", "alt"), ("Meta", "meta")]:
            modifier_combo.addItem(label, val)
        idx2 = modifier_combo.findData(db.get_setting("selection_modifier_key", "ctrl"))
        modifier_combo.setCurrentIndex(max(0, idx2))
        modifier_row = SettingsRow("Modifier Key",
                                   "Held while clicking a tile to enter multi-select")
        modifier_row.add_control(modifier_combo)
        layout.addWidget(modifier_row)
        self._widgets["selection_modifier_key"] = modifier_combo

        def _save_long_press_ms():
            text = long_press_ms_edit.text().strip()
            if text.isdigit() and int(text) > 0:
                self._save("selection_long_press_ms", text)
            else:
                long_press_ms_edit.setText(db.get_setting("selection_long_press_ms", "500"))
        long_press_ms_edit.editingFinished.connect(_save_long_press_ms)

        modifier_combo.currentIndexChanged.connect(
            lambda: self._save("selection_modifier_key", modifier_combo.currentData()))

        def _update_selection_rows_visibility():
            method = method_combo.currentData()
            long_press_row.setVisible(method in ("long_press", "both"))
            modifier_row.setVisible(method in ("modifier", "both"))

        def _on_method_changed():
            self._save("selection_method", method_combo.currentData())
            _update_selection_rows_visibility()

        method_combo.currentIndexChanged.connect(_on_method_changed)
        _update_selection_rows_visibility()

        layout.addStretch()
        return scroll

    def _pick_accent(self, color: str):
        self._save("accent_color", color)
        # Update swatch borders
        for c in ["#e8c76a", "#5b8dee", "#e85b8d", "#5be89c", "#e8795b", "#b55be8"]:
            w = self._widgets.get(f"swatch_{c}")
            if w:
                border = "white" if c == color else "transparent"
                w.setStyleSheet(f"""
                    QPushButton {{
                        background: {c};
                        border-radius: 12px;
                        border: 2px solid {border};
                    }}
                    QPushButton:hover {{ border: 2px solid rgba(255,255,255,0.6); }}
                """)

    # ── Scan & Cache ──────────────────────────────────────────────────────────

    def _build_scan_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Scan & Cache")
        layout.addWidget(SectionHeader("Library Scanning"))

        scan_toggle = SettingsToggle(db.get_setting("scan_on_launch", "true") == "true")
        scan_toggle.changed.connect(lambda v: self._save("scan_on_launch", "true" if v else "false"))
        self._make_setting_row(layout, "scan_on_launch",
                               "Scan on App Launch",
                               "Automatically check for new games when the app opens",
                               scan_toggle)

        interval_combo = QComboBox()
        for label, val in [("Every 15 min", "15"), ("Every 30 min", "30"),
                            ("Every hour", "60"), ("Never", "0")]:
            interval_combo.addItem(label, val)
        idx = interval_combo.findData(db.get_setting("scan_interval_minutes", "30"))
        interval_combo.setCurrentIndex(max(0, idx))
        interval_combo.currentIndexChanged.connect(
            lambda: self._save("scan_interval_minutes", interval_combo.currentData())
        )
        self._make_setting_row(layout, "scan_interval_minutes",
                               "Background Scan Interval",
                               "How often to check for new games while the app is running",
                               interval_combo)

        workers_combo = QComboBox()
        _cur_workers = db.get_setting("scan_workers", "8") or "8"
        _opts = [("1 (one at a time)", "1"), ("2", "2"), ("4", "4"), ("6", "6"),
                 ("8 (default)", "8"), ("12", "12"), ("16", "16")]
        if _cur_workers not in [v for _l, v in _opts]:
            _opts.append((_cur_workers, _cur_workers))
        for label, val in _opts:
            workers_combo.addItem(label, val)
        workers_combo.setCurrentIndex(max(0, workers_combo.findData(_cur_workers)))
        workers_combo.currentIndexChanged.connect(
            lambda: self._save("scan_workers", workers_combo.currentData())
        )
        self._make_setting_row(layout, "scan_workers",
                               "Parallel Scan Workers",
                               "How many game folders are scanned at the same time. "
                               "Higher is faster on a NAS; lower it (or use 1) if the NAS "
                               "or network struggles during a scan. Applies from the next scan.",
                               workers_combo)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Library Filters"))

        recent_combo = QComboBox()
        for label, val in [("7 days",  "7"),
                            ("14 days", "14"),
                            ("30 days", "30"),
                            ("60 days", "60"),
                            ("90 days", "90")]:
            recent_combo.addItem(label, val)
        idx = recent_combo.findData(db.get_setting("recently_added_days", "14"))
        recent_combo.setCurrentIndex(max(0, idx))
        recent_combo.currentIndexChanged.connect(
            lambda: self._save("recently_added_days", recent_combo.currentData())
        )
        self._make_setting_row(layout, "recently_added_days",
                               "\"Recently Added\" Window",
                               "How far back the Recently Added sidebar filter looks",
                               recent_combo)

        scan_now_row = SettingsRow("Last Scan", "")
        scan_now_btn = ActionButton("Scan Now")
        scan_now_btn.clicked.connect(lambda: self._trigger_scan_now(scan_now_row))
        scan_now_row.add_control(scan_now_btn)
        layout.addWidget(scan_now_row)

        self._last_scan_desc_lbl = QLabel(
            db.get_setting("last_scan_result", "Never scanned")
        )
        self._last_scan_desc_lbl.setFont(QFont("DM Sans", 10))
        self._last_scan_desc_lbl.setStyleSheet(f"color: {COLORS['text_muted']}; padding: 0 0 8px 0;")
        layout.addWidget(self._last_scan_desc_lbl)

        full_rescan_row = SettingsRow(
            "Full Rescan",
            "A normal scan skips games whose files haven't changed. A full rescan "
            "re-reads every game (it also runs by itself once a week).")
        full_rescan_btn = ActionButton("Full Rescan")

        def _full_rescan():
            nas = db.get_setting("nas_path", "")
            if nas and nas.strip() not in ("", "/"):
                db.set_setting("scan_force_full", "true")
                self.rescan_requested.emit(nas)

        full_rescan_btn.clicked.connect(lambda: _full_rescan())
        full_rescan_row.add_control(full_rescan_btn)
        layout.addWidget(full_rescan_row)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Metadata (Cover Art & Game Info)"))

        meta_explain = QLabel(
            "Metadata (cover art, descriptions, release dates) is fetched automatically "
            "after each scan — but only if a SteamGridDB API key is configured in API Keys. "
            "It runs in the background and does not block the UI. You can also trigger it "
            "manually below for any games that are still missing art."
        )
        meta_explain.setFont(QFont("DM Sans", 11))
        meta_explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 4px;")
        meta_explain.setWordWrap(True)
        layout.addWidget(meta_explain)

        self.meta_status_lbl = QLabel("")
        self.meta_status_lbl.setFont(QFont("DM Mono", 9))
        self.meta_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")

        meta_row = SettingsRow(
            "Fetch Missing Metadata",
            "Runs SteamGridDB (and IGDB if configured) for all games without art/info."
        )
        self.fetch_meta_btn = ActionButton("Fetch Now")
        self.fetch_meta_btn.clicked.connect(self._trigger_metadata_fetch)
        meta_row.add_control(self.fetch_meta_btn)
        layout.addWidget(meta_row)
        layout.addWidget(self.meta_status_lbl)

        # ── Trailers (Automatic Trailer Detection & Media Gallery) ────────────
        # Spec: Notion → Features → Fully Planned → Automatic Trailer
        # Detection & Media Gallery. Mirrors the ProtonDB/Redistributables
        # self-contained-QThread-in-this-file pattern above rather than the
        # Metadata section's "delegate to MainWindow via rescan_requested"
        # pattern, since this doesn't need anything MainWindow owns.
        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Trailers"))

        trailer_explain = QLabel(
            "Trailers are found automatically after each scan (Steam first, "
            "then GOG, then a YouTube search) — but only if the "
            "\"Auto-fetch Trailers\" toggle below is on. Runs in the "
            "background. A manually-set trailer (Edit Metadata → Browse "
            "Trailers…) is never overwritten by this pass."
        )
        trailer_explain.setFont(QFont("DM Sans", 11))
        trailer_explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 4px;")
        trailer_explain.setWordWrap(True)
        layout.addWidget(trailer_explain)

        trailer_auto_toggle = SettingsToggle(
            db.get_setting("trailer_auto_fetch", "true") == "true")
        trailer_auto_toggle.changed.connect(
            lambda v: self._save("trailer_auto_fetch", "true" if v else "false"))
        self._make_setting_row(layout, "trailer_auto_fetch",
                               "Auto-fetch Trailers",
                               "Detect a trailer (Steam \u2192 GOG \u2192 YouTube) after "
                               "metadata is fetched for each new game.",
                               trailer_auto_toggle)

        self.trailer_stats_lbl = QLabel("")
        self.trailer_stats_lbl.setFont(QFont("DM Mono", 9))
        self.trailer_stats_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self._refresh_trailer_stats()

        trailer_stats_row = SettingsRow(
            "Library Coverage",
            "How many games in your library have a trailer on record.")
        trailer_stats_row.add_control(self.trailer_stats_lbl)
        layout.addWidget(trailer_stats_row)

        trailer_backfill_row = SettingsRow(
            "Fetch Missing Trailers",
            "Runs trailer detection for every game that doesn't have one yet "
            "(and hasn't had one manually pinned) — the one-time catch-up "
            "for games that were already in your library before this "
            "feature existed.")
        self.trailer_backfill_btn = ActionButton("Fetch Now")
        self.trailer_backfill_btn.clicked.connect(self._trigger_trailer_backfill)
        trailer_backfill_row.add_control(self.trailer_backfill_btn)
        layout.addWidget(trailer_backfill_row)

        self.trailer_status_lbl = QLabel("")
        self.trailer_status_lbl.setFont(QFont("DM Mono", 9))
        self.trailer_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        layout.addWidget(self.trailer_status_lbl)

        # ── Steam Store Data (fills gaps IGDB left) ───────────────────────────
        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Steam Store Data"))

        steam_explain = QLabel(
            "Games with a Steam App ID get any missing description, developer, "
            "publisher, release date and genres filled in from their Steam "
            "store page. It only fills EMPTY fields — nothing IGDB (or you) "
            "already set is ever overwritten."
        )
        steam_explain.setFont(QFont("DM Sans", 11))
        steam_explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 4px;")
        steam_explain.setWordWrap(True)
        layout.addWidget(steam_explain)

        steam_fill_toggle = SettingsToggle(
            db.get_setting("steam_store_auto_fill", "true") == "true")
        steam_fill_toggle.changed.connect(
            lambda v: self._save("steam_store_auto_fill", "true" if v else "false"))
        self._make_setting_row(layout, "steam_store_auto_fill",
                               "Auto-fill from Steam",
                               "Fill empty details from the Steam store page "
                               "whenever metadata is fetched for a game.",
                               steam_fill_toggle)

        self.steam_fill_stats_lbl = QLabel("")
        self.steam_fill_stats_lbl.setFont(QFont("DM Mono", 9))
        self.steam_fill_stats_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self._refresh_steam_fill_stats()

        steam_fill_stats_row = SettingsRow(
            "Missing Details",
            "Steam-linked games still missing a description, developer, "
            "publisher, release date or genres.")
        steam_fill_stats_row.add_control(self.steam_fill_stats_lbl)
        layout.addWidget(steam_fill_stats_row)

        steam_fill_row = SettingsRow(
            "Fill Missing Details from Steam",
            "One-time catch-up for games already in your library: checks "
            "each Steam-linked game and fills only its empty fields. Some "
            "games (older or delisted) may have nothing on Steam to add.")
        self.steam_fill_btn = ActionButton("Fill Now")
        self.steam_fill_btn.clicked.connect(self._trigger_steam_fill)
        steam_fill_row.add_control(self.steam_fill_btn)
        layout.addWidget(steam_fill_row)

        self.steam_fill_status_lbl = QLabel("")
        self.steam_fill_status_lbl.setFont(QFont("DM Mono", 9))
        self.steam_fill_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.steam_fill_status_lbl.setWordWrap(True)
        layout.addWidget(self.steam_fill_status_lbl)

        # ── More Metadata Sources (IGDB platform matching + RAWG) ─────────────
        layout.addSpacing(24)
        layout.addWidget(SectionHeader("More Metadata Sources"))

        more_explain = QLabel(
            "Order of use for each game: IGDB first, then Steam (PC games with "
            "a Steam ID), then RAWG for anything still empty. Each source only "
            "fills EMPTY fields, so turning one off just means fewer gaps get "
            "filled — nothing already set is ever overwritten. RAWG needs a "
            "free API key (Settings \u2192 API Keys)."
        )
        more_explain.setFont(QFont("DM Sans", 11))
        more_explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 4px;")
        more_explain.setWordWrap(True)
        layout.addWidget(more_explain)

        igdb_plat_toggle = SettingsToggle(
            db.get_setting("igdb_platform_filter", "true") == "true")
        igdb_plat_toggle.changed.connect(
            lambda v: self._save("igdb_platform_filter", "true" if v else "false"))
        self._make_setting_row(layout, "igdb_platform_filter",
                               "Match IGDB by platform",
                               "For console games, search IGDB only within the game's "
                               "own platform (from its library category folder, e.g. "
                               "PS2, Switch, 3ds) so it doesn't match a different "
                               "release. Falls back to an unfiltered search if nothing "
                               "is found. Applies the next time metadata is fetched.",
                               igdb_plat_toggle)

        rawg_toggle = SettingsToggle(
            db.get_setting("rawg_auto_fill", "true") == "true")
        rawg_toggle.changed.connect(
            lambda v: self._save("rawg_auto_fill", "true" if v else "false"))
        self._make_setting_row(layout, "rawg_auto_fill",
                               "Auto-fill from RAWG",
                               "Fill still-empty details from RAWG whenever metadata is "
                               "fetched (only when a RAWG API key is set).",
                               rawg_toggle)

        self.rawg_stats_lbl = QLabel("")
        self.rawg_stats_lbl.setFont(QFont("DM Mono", 9))
        self.rawg_stats_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self._refresh_rawg_stats()

        rawg_stats_row = SettingsRow(
            "Missing Details (all games)",
            "Games in your library still missing a description, developer, "
            "publisher, release date or genres, from any source.")
        rawg_stats_row.add_control(self.rawg_stats_lbl)
        layout.addWidget(rawg_stats_row)

        rawg_fill_row = SettingsRow(
            "Fill Missing Details from RAWG",
            "One-time catch-up: looks up each game with missing details on RAWG "
            "(matching its title, and its platform for console games) and fills "
            "only the empty fields. Skips a game when RAWG has no exact "
            "title match rather than guessing.")
        self.rawg_fill_btn = ActionButton("Fill Now")
        self.rawg_fill_btn.clicked.connect(self._trigger_rawg_fill)
        rawg_fill_row.add_control(self.rawg_fill_btn)
        layout.addWidget(rawg_fill_row)

        self.rawg_fill_status_lbl = QLabel("")
        self.rawg_fill_status_lbl.setFont(QFont("DM Mono", 9))
        self.rawg_fill_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.rawg_fill_status_lbl.setWordWrap(True)
        layout.addWidget(self.rawg_fill_status_lbl)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Metadata Cache"))

        cache_path_edit = PathEdit(db.get_setting("cache_path",
                                                   str(db.CONFIG_DIR / "cache")))
        cache_path_edit.changed.connect(lambda v: self._save("cache_path", v))
        self._make_setting_row(layout, "cache_path", "Cache Location",
                               "Where artwork and metadata are stored locally",
                               cache_path_edit)

        size_bytes = db.get_cache_size_bytes()
        cache_size_row = SettingsRow("Cache Size",
                                     scanner.format_size(size_bytes) + " currently cached")
        clear_btn = ActionButton("Clear & Re-fetch", danger=True)
        clear_btn.clicked.connect(self._clear_cache)
        cache_size_row.add_control(clear_btn)
        layout.addWidget(cache_size_row)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Database"))

        db_row = SettingsRow(
            "Clear Entire Database",
            "Wipes all games, metadata, categories, art cache, and settings. "
            "Use this if you need a completely fresh start. The app will restart "
            "its configuration from scratch."
        )
        db_clear_btn = ActionButton("Clear Database", danger=True)
        db_clear_btn.clicked.connect(self._clear_database)
        db_row.add_control(db_clear_btn)
        layout.addWidget(db_row)

        layout.addStretch()
        return scroll

    def _trigger_scan_now(self, row: SettingsRow):
        nas_path = db.get_setting("nas_path", "")
        if nas_path and nas_path.strip() not in ("", "/"):
            # Rescan only — do NOT clear the DB (preserves blacklist etc.)
            self.rescan_requested.emit(nas_path)

    def _clear_cache(self):
        try:
            db.clear_metadata_cache()
        except ValueError as e:
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.warning(self, "Cache not cleared", str(e))

    def _trigger_metadata_fetch(self):
        sgdb_key = db.get_setting("sgdb_api_key", "")
        if not sgdb_key:
            self.meta_status_lbl.setText(
                "⚠ No SteamGridDB API key configured — go to API Keys first")
            self.meta_status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
            return
        self.fetch_meta_btn.setEnabled(False)
        self.fetch_meta_btn.setText("Fetching…")
        self.meta_status_lbl.setText("Starting metadata fetch…")
        self.meta_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.rescan_requested.emit("__metadata__")

    # ── Trailer backfill ──────────────────────────────────────────────────────

    def _refresh_trailer_stats(self):
        """Live count of games with a trailer on record vs. total library
        size, for the Library Coverage row. Cheap — a single COUNT query,
        safe to call from load_settings() every time the page is opened."""
        if not hasattr(self, "trailer_stats_lbl"):
            return
        try:
            with db.get_connection() as conn:
                row = conn.execute(
                    "SELECT COUNT(*) AS total, "
                    "COUNT(CASE WHEN m.trailer_url IS NOT NULL AND m.trailer_url != '' "
                    "THEN 1 END) AS with_trailer "
                    "FROM games g LEFT JOIN metadata m ON m.game_id = g.id"
                ).fetchone()
            total = row["total"] or 0
            with_trailer = row["with_trailer"] or 0
            if total == 0:
                self.trailer_stats_lbl.setText("No games scanned yet")
                self.trailer_stats_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
            else:
                self.trailer_stats_lbl.setText(f"{with_trailer}/{total} games have a trailer")
                self.trailer_stats_lbl.setStyleSheet(
                    "color: #4ade80;" if with_trailer == total
                    else f"color: {COLORS['text_muted']};")
        except Exception:
            self.trailer_stats_lbl.setText("—")
            self.trailer_stats_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")

    def _refresh_steam_fill_stats(self):
        """How many Steam-linked games still have an empty detail field.
        Cheap single query; called on page load and live during the backfill."""
        if not hasattr(self, "steam_fill_stats_lbl"):
            return
        try:
            n = len(db.get_games_missing_steam_details())
        except Exception:
            self.steam_fill_stats_lbl.setText("")
            return
        self.steam_fill_stats_lbl.setText(
            f"{n} game(s) missing details" if n else "All Steam-linked games complete")
        self.steam_fill_stats_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']};" if n else "color: #4ade80;")

    def _refresh_rawg_stats(self):
        """Games (any source) still missing a detail field — updated live
        during the RAWG backfill and on page load."""
        if not hasattr(self, "rawg_stats_lbl"):
            return
        try:
            n = len(db.get_games_missing_details())
        except Exception:
            self.rawg_stats_lbl.setText("")
            return
        self.rawg_stats_lbl.setText(
            f"{n} game(s) missing details" if n else "No games missing details")
        self.rawg_stats_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']};" if n else "color: #4ade80;")

    def _trigger_rawg_fill(self):
        """'Fill Missing Details from RAWG' — same self-contained-QThread
        shape as the Steam/trailer backfills. ~2 RAWG requests per game
        (search + detail), 0.3s apart; stops early on a rejected key."""
        from PyQt6.QtCore import QThread, pyqtSignal as _Signal

        key = db.get_setting("rawg_api_key", "").strip()
        if not key:
            self.rawg_fill_status_lbl.setText(
                "Add your RAWG API key first (Settings \u2192 API Keys \u2192 RAWG).")
            return

        class _Worker(QThread):
            status = _Signal(str)
            found  = _Signal()
            done   = _Signal(int, int, int, str)  # games_updated, fields, checked, error

            def run(self):
                import time as _time
                try:
                    import metadata as meta_mod
                    import rawg
                    games = db.get_games_missing_details()
                except Exception as e:
                    self.done.emit(0, 0, 0, str(e))
                    return
                total = len(games)
                games_updated = fields_filled = checked = 0
                for i, g in enumerate(games):
                    title = _safe_get(g, "title") or ""
                    self.status.emit(f"Looking up\u2026 {i + 1}/{total} \u2014 {title}")
                    try:
                        filled = meta_mod.fill_missing_from_rawg(
                            g["id"], title, _safe_get(g, "category"), key)
                    except rawg.RawgAuthError as e:
                        self.done.emit(games_updated, fields_filled, checked, str(e))
                        return
                    checked += 1
                    if filled:
                        games_updated += 1
                        fields_filled += len(filled)
                        self.found.emit()
                    _time.sleep(0.3)
                self.done.emit(games_updated, fields_filled, checked, "")

        self.rawg_fill_btn.setEnabled(False)
        self.rawg_fill_btn.setText("Working\u2026")
        self.rawg_fill_status_lbl.setText("Starting\u2026")
        self.rawg_fill_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self._rawg_fill_worker = _Worker()
        self._rawg_fill_worker.status.connect(self.rawg_fill_status_lbl.setText)
        self._rawg_fill_worker.found.connect(self._refresh_rawg_stats)
        self._rawg_fill_worker.done.connect(self._on_rawg_fill_done)
        self._rawg_fill_worker.start()

    def _on_rawg_fill_done(self, games_updated: int, fields_filled: int,
                           checked: int, error: str):
        self.rawg_fill_btn.setEnabled(True)
        self.rawg_fill_btn.setText("Fill Now")
        if error:
            self.rawg_fill_status_lbl.setText(
                f"\u2717 Stopped after {checked} game(s): {error}")
            self.rawg_fill_status_lbl.setStyleSheet("color: #f87171;")
        elif checked == 0:
            self.rawg_fill_status_lbl.setText("Nothing to do \u2014 no game is missing details.")
        elif games_updated:
            self.rawg_fill_status_lbl.setText(
                f"\u2713 Done \u2014 filled {fields_filled} field(s) across "
                f"{games_updated} of {checked} game(s) checked.")
            self.rawg_fill_status_lbl.setStyleSheet("color: #4ade80;")
        else:
            self.rawg_fill_status_lbl.setText(
                f"Done \u2014 checked {checked} game(s); RAWG had no exact title match "
                "or nothing new to add.")
        self._refresh_rawg_stats()

    def _trigger_steam_fill(self):
        """'Fill Missing Details from Steam' — same self-contained-QThread
        shape as the trailer backfill below. One cached Steam request per
        game (steam_store.get_app_details()), 0.5s apart to stay well under
        Steam's appdetails rate limit."""
        from PyQt6.QtCore import QThread, pyqtSignal as _Signal

        class _Worker(QThread):
            status = _Signal(str)
            found  = _Signal()
            done   = _Signal(int, int, int)   # games_updated, fields_filled, checked

            def run(self):
                import time as _time
                try:
                    import metadata as meta_mod
                    games = db.get_games_missing_steam_details()
                except Exception as e:
                    self.status.emit(f"\u2717 Error: {e}")
                    self.done.emit(0, 0, 0)
                    return
                total = len(games)
                games_updated = fields_filled = 0
                for i, g in enumerate(games):
                    title = _safe_get(g, "title") or ""
                    self.status.emit(f"Filling\u2026 {i + 1}/{total} \u2014 {title}")
                    filled = meta_mod.fill_missing_from_steam(
                        g["id"], g["steam_app_id"])
                    if filled:
                        games_updated += 1
                        fields_filled += len(filled)
                        self.found.emit()
                    _time.sleep(0.5)
                self.done.emit(games_updated, fields_filled, total)

        self.steam_fill_btn.setEnabled(False)
        self.steam_fill_btn.setText("Working\u2026")
        self.steam_fill_status_lbl.setText("Starting\u2026")
        self.steam_fill_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self._steam_fill_worker = _Worker()
        self._steam_fill_worker.status.connect(self.steam_fill_status_lbl.setText)
        self._steam_fill_worker.found.connect(self._refresh_steam_fill_stats)
        self._steam_fill_worker.done.connect(self._on_steam_fill_done)
        self._steam_fill_worker.start()

    def _on_steam_fill_done(self, games_updated: int, fields_filled: int, checked: int):
        self.steam_fill_btn.setEnabled(True)
        self.steam_fill_btn.setText("Fill Now")
        if checked == 0:
            self.steam_fill_status_lbl.setText("Nothing to do \u2014 no Steam-linked game is missing details.")
        elif games_updated:
            self.steam_fill_status_lbl.setText(
                f"\u2713 Done \u2014 filled {fields_filled} field(s) across "
                f"{games_updated} of {checked} game(s) checked.")
            self.steam_fill_status_lbl.setStyleSheet("color: #4ade80;")
        else:
            self.steam_fill_status_lbl.setText(
                f"Done \u2014 checked {checked} game(s); Steam had nothing new to add "
                "(or couldn't be reached \u2014 check your connection).")
        self._refresh_steam_fill_stats()

    def _trigger_trailer_backfill(self):
        """
        'Fetch Missing Trailers' — same self-contained-QThread-in-this-file
        shape as _refresh_all_protondb() above (not the Metadata section's
        delegate-to-MainWindow pattern), since trailer detection needs
        nothing MainWindow owns. Iterates db.get_games_missing_trailer()
        (already excludes manually-pinned trailers) and calls
        trailers.detect_trailer_for_game() per game, same 0.4s-per-request
        politeness spirit as metadata.py's own batch loop.
        """
        from PyQt6.QtCore import QThread, pyqtSignal as _Signal

        class _Worker(QThread):
            status = _Signal(str)
            found  = _Signal()      # one game just got a trailer (live coverage refresh)
            done   = _Signal(int)   # games_updated count

            def run(self):
                import time as _time
                try:
                    import trailers as trailers_mod
                except Exception as e:
                    self.status.emit(f"\u2717 Could not load trailers module: {e}")
                    self.done.emit(0)
                    return

                try:
                    games = db.get_games_missing_trailer()
                except Exception as e:
                    self.status.emit(f"\u2717 Error: {e}")
                    self.done.emit(0)
                    return

                total = len(games)
                if total == 0:
                    self.done.emit(0)
                    return

                trailers_mod.reset_diagnostics()
                count = 0
                for i, g in enumerate(games):
                    title = _safe_get(g, "title") or _safe_get(g, "display_name") or ""
                    self.status.emit(f"Fetching\u2026 {i + 1}/{total} \u2014 {title}")
                    try:
                        result = trailers_mod.detect_trailer_for_game(
                            _safe_get(g, "steam_app_id"),
                            title,
                            _safe_get(g, "developer") or "",
                            _safe_get(g, "publisher") or "",
                        )
                        if result:
                            db.set_trailer(g["id"], result["url"], result["source"],
                                           manual_override=False)
                            count += 1
                            self.found.emit()

                        # Media gallery too — built whether or not a trailer
                        # was found, since Steam screenshots (or the existing
                        # IGDB ones) are still worth showing in the carousel.
                        import json as _json
                        try:
                            igdb_shots = _json.loads(_safe_get(g, "screenshots") or "[]")
                            if not isinstance(igdb_shots, list):
                                igdb_shots = []
                        except (TypeError, ValueError):
                            igdb_shots = []
                        gallery = trailers_mod.build_media_gallery(
                            _safe_get(g, "steam_app_id"), igdb_shots, result)
                        if gallery:
                            db.set_media_gallery(g["id"], gallery)
                    except Exception as e:
                        import logging
                        logging.getLogger(__name__).warning(
                            "Trailer backfill failed for game %s: %s", title, e)
                    _time.sleep(0.4)

                self.done.emit(count)

        self.trailer_backfill_btn.setEnabled(False)
        self.trailer_backfill_btn.setText("Fetching\u2026")
        self.trailer_status_lbl.setText("Starting\u2026")
        self.trailer_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")

        self._trailer_worker = _Worker()
        self._trailer_worker.status.connect(self.trailer_status_lbl.setText)
        # Library Coverage ticks up live as trailers are found, instead of
        # only refreshing when the page is reopened.
        self._trailer_worker.found.connect(self._refresh_trailer_stats)
        self._trailer_worker.done.connect(self._on_trailer_backfill_done)
        self._trailer_worker.start()

    def _on_trailer_backfill_done(self, count: int):
        self.trailer_backfill_btn.setEnabled(True)
        self.trailer_backfill_btn.setText("Fetch Now")
        try:
            import trailers as _tr
            detail = _tr.diagnostics_summary()
        except Exception:
            detail = ""
        if count:
            self.trailer_status_lbl.setText(
                f"\u2713 Done \u2014 {count} game(s) got a trailer.  {detail}")
            self.trailer_status_lbl.setStyleSheet("color: #4ade80;")
        else:
            self.trailer_status_lbl.setText(
                "Done \u2014 no trailers found for the games checked.  " + detail)
            self.trailer_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.trailer_status_lbl.setWordWrap(True)
        self._refresh_trailer_stats()

    def _clear_database(self):
        from PyQt6.QtWidgets import QMessageBox
        reply = QMessageBox.question(
            self,
            "Clear Entire Database",
            "This will wipe ALL games, metadata, categories, art, and settings. Are you sure? This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel
        )
        if reply == QMessageBox.StandardButton.Yes:
            # Last-resort safety net: keep a restorable snapshot even for an
            # explicit wipe (see <config>/backups/).
            dbsafety.backup_now("before_clear_database")
            db.clear_database()
            # Reload settings UI to reflect cleared state
            self.load_settings()
            if hasattr(self, "cat_list_layout"):
                self._refresh_category_list()

    # ── Version Tracking ──────────────────────────────────────────────────────

    def _build_version_tracking_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Version Tracking")

        # ── Auto-check settings ───────────────────────────────────────────────
        layout.addWidget(SectionHeader("Automatic Checking"))

        auto_toggle = SettingsToggle(
            db.get_setting("version_check_auto", "true") == "true")
        auto_toggle.changed.connect(
            lambda v: self._save("version_check_auto", "true" if v else "false"))
        self._make_setting_row(
            layout, "version_check_auto",
            "Auto-check for Updates",
            "Periodically recheck all tracked pages for new version numbers",
            auto_toggle)

        interval_combo = QComboBox()
        for lbl, val in [("Every 12 hours", "12"), ("Every 24 hours", "24"),
                          ("Every 48 hours", "48"), ("Every 7 days", "168")]:
            interval_combo.addItem(lbl, val)
        idx = interval_combo.findData(
            db.get_setting("version_check_interval_hours", "24"))
        interval_combo.setCurrentIndex(max(0, idx))
        interval_combo.currentIndexChanged.connect(
            lambda: self._save("version_check_interval_hours",
                               interval_combo.currentData()))
        self._make_setting_row(
            layout, "version_check_interval_hours",
            "Check Interval",
            "How often to recheck all tracked pages in the background",
            interval_combo)

        # ── Status + manual trigger ───────────────────────────────────────────
        layout.addSpacing(16)
        layout.addWidget(SectionHeader("Status"))

        status_row = SettingsRow("Last Check", "When all trackers were last rechecked")
        self.ver_last_run_lbl = QLabel("")
        self.ver_last_run_lbl.setFont(QFont("DM Mono", 9))
        self._refresh_version_status_label()
        status_row.add_control(self.ver_last_run_lbl)
        layout.addWidget(status_row)

        check_all_row = SettingsRow(
            "Check All Now",
            "Recheck every tracked page immediately")
        self.ver_check_all_btn = ActionButton("Check All Now")
        self.ver_check_all_btn.clicked.connect(self._on_check_all_now)
        check_all_row.add_control(self.ver_check_all_btn)
        layout.addWidget(check_all_row)

        self.ver_status_lbl = QLabel("")
        self.ver_status_lbl.setFont(QFont("DM Mono", 9))
        self.ver_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        layout.addWidget(self.ver_status_lbl)

        # ── Site management ───────────────────────────────────────────────────
        layout.addSpacing(16)
        layout.addWidget(SectionHeader("Tracked Sites"))

        site_desc = QLabel(
            "Sites listed here are used to look up version numbers. "
            "Formula sites (marked ★) automatically check all new games "
            "using a slugified URL pattern. Manual sites are game-specific "
            "and managed via the right-click menu on any game tile."
        )
        site_desc.setFont(QFont("DM Sans", 11))
        site_desc.setStyleSheet(
            f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        site_desc.setWordWrap(True)
        layout.addWidget(site_desc)

        # Sites list container — rebuilt by _refresh_version_sites()
        self._ver_sites_container = QWidget()
        self._ver_sites_container.setStyleSheet("background: transparent;")
        self._ver_sites_layout = QVBoxLayout(self._ver_sites_container)
        self._ver_sites_layout.setContentsMargins(0, 0, 0, 0)
        self._ver_sites_layout.setSpacing(8)
        layout.addWidget(self._ver_sites_container)

        self._refresh_version_sites()

        layout.addSpacing(8)
        layout.addWidget(SectionHeader("Add Formula Site"))

        formula_desc = QLabel(
            "A formula site constructs a URL for each game using its slugified "
            "name. Provide a base URL, a path prefix, and a suffix. "
            "The full URL will be: base_url + prefix + slug + suffix.\n"
            "Example: base='https://pcgamingwiki.com' prefix='/wiki/' suffix=''"
        )
        formula_desc.setFont(QFont("DM Sans", 10))
        formula_desc.setStyleSheet(
            f"color: {COLORS['text_muted']}; padding-bottom: 6px;")
        formula_desc.setWordWrap(True)
        layout.addWidget(formula_desc)

        # Add formula site form
        form_widget = QWidget()
        form_widget.setStyleSheet(f"""
            QWidget {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
            }}
        """)
        form_l = QVBoxLayout(form_widget)
        form_l.setContentsMargins(14, 12, 14, 12)
        form_l.setSpacing(8)

        for field_name, placeholder, attr in [
            ("Label",    "PCGamingWiki",                 "_ver_new_label"),
            ("Base URL", "https://pcgamingwiki.com",     "_ver_new_base"),
            ("Prefix",   "/wiki/",                       "_ver_new_prefix"),
            ("Suffix",   "(leave blank if not needed)",  "_ver_new_suffix"),
        ]:
            row_l = QHBoxLayout()
            row_l.setSpacing(10)
            row_l.setContentsMargins(0, 0, 0, 0)
            name_lbl = QLabel(field_name)
            name_lbl.setFont(QFont("DM Mono", 9))
            name_lbl.setFixedWidth(68)
            name_lbl.setStyleSheet(
                f"color: {COLORS['text_muted']}; background: transparent; border: none;")
            edit = QLineEdit()
            edit.setFont(QFont("DM Mono", 10))
            edit.setPlaceholderText(placeholder)
            edit.setStyleSheet(f"""
                QLineEdit {{
                    background: {COLORS['surface3']};
                    border: 1px solid {COLORS['border']};
                    border-radius: 5px;
                    color: {COLORS['accent2']};
                    padding: 4px 8px;
                }}
                QLineEdit:focus {{ border-color: rgba(255,255,255,0.2); }}
            """)
            setattr(self, attr, edit)
            row_l.addWidget(name_lbl)
            row_l.addWidget(edit, 1)
            form_l.addLayout(row_l)

        add_site_row = QHBoxLayout()
        add_site_row.setContentsMargins(0, 4, 0, 0)
        add_site_row.setSpacing(10)
        add_site_row.addStretch()

        self._ver_add_result_lbl = QLabel("")
        self._ver_add_result_lbl.setFont(QFont("DM Mono", 9))
        self._ver_add_result_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']}; background: transparent; border: none;")
        add_site_row.addWidget(self._ver_add_result_lbl)

        add_site_btn = ActionButton("Add Formula Site")
        add_site_btn.clicked.connect(self._on_add_formula_site)
        add_site_row.addWidget(add_site_btn)
        form_l.addLayout(add_site_row)
        layout.addWidget(form_widget)

        layout.addStretch()
        return scroll

    def _refresh_version_sites(self):
        """Rebuild the site list widget from DB."""
        while self._ver_sites_layout.count():
            item = self._ver_sites_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        sites = db.get_version_sites()
        if not sites:
            empty = QLabel("No sites configured yet.")
            empty.setFont(QFont("DM Sans", 11))
            empty.setStyleSheet(f"color: {COLORS['text_muted']};")
            self._ver_sites_layout.addWidget(empty)
            return

        for site in sites:
            self._ver_sites_layout.addWidget(self._make_site_row(site))

    def _make_site_row(self, site) -> QWidget:
        """Build one site management row."""
        is_formula = bool(site["auto_track_new_games"])
        n_trackers = db.count_trackers_for_site(site["id"])

        row = QWidget()
        row.setStyleSheet(f"""
            QWidget {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
            }}
        """)
        row_l = QVBoxLayout(row)
        row_l.setContentsMargins(14, 10, 14, 10)
        row_l.setSpacing(6)

        # Top: label (editable) + formula badge + tracker count
        top = QHBoxLayout()
        top.setSpacing(8)
        top.setContentsMargins(0, 0, 0, 0)

        label_edit = QLineEdit(site["label"])
        label_edit.setFont(QFont("DM Sans", 11, QFont.Weight.Medium))
        label_edit.setStyleSheet(f"""
            QLineEdit {{
                background: transparent;
                border: none;
                border-bottom: 1px solid {COLORS['border']};
                color: {COLORS['text']};
                padding: 2px 0;
            }}
            QLineEdit:focus {{
                border-bottom-color: rgba(255,255,255,0.3);
            }}
        """)
        label_edit.setPlaceholderText("Site label…")
        top.addWidget(label_edit, 1)

        if is_formula:
            badge = QLabel("★ formula")
            badge.setFont(QFont("DM Mono", 8))
            badge.setStyleSheet(f"""
                color: {COLORS['accent']};
                background: rgba(232,199,106,0.10);
                border: 1px solid rgba(232,199,106,0.3);
                border-radius: 4px;
                padding: 1px 6px;
            """)
            top.addWidget(badge)

        count_lbl = QLabel(f"{n_trackers} tracker{'s' if n_trackers != 1 else ''}")
        count_lbl.setFont(QFont("DM Mono", 9))
        count_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']}; background: transparent; border: none;")
        top.addWidget(count_lbl)
        row_l.addLayout(top)

        # Base URL (read-only display)
        url_lbl = QLabel(site["base_url"] + (site["suffix"] or ""))
        url_lbl.setFont(QFont("DM Mono", 9))
        url_lbl.setStyleSheet(
            f"color: {COLORS['accent2']}; background: transparent; border: none;")
        url_lbl.setWordWrap(False)
        row_l.addWidget(url_lbl)

        # Buttons row
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.setContentsMargins(0, 0, 0, 0)

        save_btn = ActionButton("Save Label")
        save_btn.clicked.connect(
            lambda _, sid=site["id"], e=label_edit:
            self._on_save_site_label(sid, e.text().strip()))
        btn_row.addWidget(save_btn)

        if is_formula:
            backfill_btn = ActionButton("Backfill Library…")
            backfill_btn.clicked.connect(
                lambda _, sid=site["id"], slbl=site["label"]:
                self._on_backfill_site(sid, slbl))
            btn_row.addWidget(backfill_btn)

        btn_row.addStretch()

        delete_btn = ActionButton("Delete", danger=True)
        delete_btn.clicked.connect(
            lambda _, sid=site["id"], slbl=site["label"], n=n_trackers:
            self._on_delete_site(sid, slbl, n))
        btn_row.addWidget(delete_btn)

        row_l.addLayout(btn_row)
        return row

    def _refresh_version_status_label(self):
        """Update the last-checked timestamp label from DB."""
        if not hasattr(self, "ver_last_run_lbl"):
            return
        import datetime
        last_run = db.get_setting("version_check_last_run_at", "")
        if not last_run:
            self.ver_last_run_lbl.setText("Never")
            self.ver_last_run_lbl.setStyleSheet(
                f"color: {COLORS['text_muted']}; font-family: 'DM Mono'; font-size: 9px;")
            return
        try:
            dt = datetime.datetime.fromisoformat(
                last_run.replace("T", " ")[:19])
            delta = (_utcnow() - dt).days
            if delta == 0:
                label = "Today"
                color = "#4ade80"
            elif delta == 1:
                label = "Yesterday"
                color = COLORS["text_muted"]
            else:
                label = f"{delta} days ago"
                color = COLORS["text_muted"]
            self.ver_last_run_lbl.setText(label)
            self.ver_last_run_lbl.setStyleSheet(
                f"color: {color}; font-family: 'DM Mono'; font-size: 9px;")
        except (ValueError, TypeError):
            self.ver_last_run_lbl.setText("—")

    def _on_check_all_now(self):
        """Trigger Check All Now via main window's version check entry point."""
        try:
            main_win = self.window()
            if hasattr(main_win, "_start_version_check"):
                self.ver_check_all_btn.setEnabled(False)
                self.ver_check_all_btn.setText("Checking…")
                self.ver_status_lbl.setText("Starting version check…")
                self.ver_status_lbl.setStyleSheet(
                    f"color: {COLORS['text_muted']};")
                main_win._start_version_check(manual=True)
            else:
                self.ver_status_lbl.setText(
                    "⚠ Could not reach main window — restart the app.")
        except Exception as e:
            self.ver_status_lbl.setText(f"✗ Error: {e}")

    def _on_version_check_done(self, found: int, checked: int, errors: int):
        """
        Called by MainWindow._on_version_worker_done() when a check completes.
        Updates the settings page status without requiring a full reload.
        """
        self.ver_check_all_btn.setEnabled(True)
        self.ver_check_all_btn.setText("Check All Now")
        msg = f"✓ Done — {found} updated, {checked} checked"
        if errors:
            msg += f", {errors} error(s)"
        self.ver_status_lbl.setText(msg)
        self.ver_status_lbl.setStyleSheet("color: #4ade80;")
        self._refresh_version_status_label()

    def _on_add_formula_site(self):
        """Create a new formula site from the add-site form fields."""
        label  = self._ver_new_label.text().strip()
        base   = self._ver_new_base.text().strip().rstrip("/")
        prefix = self._ver_new_prefix.text().strip()
        suffix = self._ver_new_suffix.text().strip()

        if not base:
            self._set_add_result("✗ Base URL is required", "error")
            return

        import version_check as _vc
        err = _vc.validate_url(base)
        if err:
            self._set_add_result(f"✗ {err}", "error")
            return

        # The prefix becomes part of the path template.
        # Stored in version_sites.suffix as the path prefix so that
        # build_url(base_url, "/" + slug, suffix=prefix_suffix) works.
        # We store it as: base_url = host, suffix = prefix (goes before slug).
        # Actually align with how db.get_or_create works:
        #   base_url = the site root (host only)
        #   auto-track workers build: base_url + "/" + slug + suffix
        # So for PCGamingWiki with prefix "/wiki/" the suffix should be "/wiki/"
        # and workers prepend it: base_url + suffix + slug.
        # Redefine: store prefix as part of base_url so it's baked in.
        # e.g. base="https://pcgamingwiki.com" prefix="/wiki/" →
        #   stored base_url = "https://pcgamingwiki.com/wiki" (no trailing slash)
        #   workers build: base_url + "/" + slug + suffix

        # Combine base + prefix into base_url (strip trailing slashes)
        prefix_clean = prefix.lstrip("/").rstrip("/")
        if prefix_clean:
            stored_base = base + "/" + prefix_clean
        else:
            stored_base = base

        site = db.get_or_create_version_site_by_base_url(
            base_url   = stored_base,
            label      = label or _vc._base_url_to_label(base),
            suffix     = suffix,
            auto_track = True,
        )

        # Clear form
        for attr in ("_ver_new_label", "_ver_new_base",
                     "_ver_new_prefix", "_ver_new_suffix"):
            getattr(self, attr).clear()

        self._set_add_result(f"✓ Site '{site['label']}' added", "good")
        self._refresh_version_sites()

    def _set_add_result(self, text: str, style: str):
        colors = {"good": "#4ade80", "error": COLORS["danger"],
                  "muted": COLORS["text_muted"]}
        self._ver_add_result_lbl.setText(text)
        self._ver_add_result_lbl.setStyleSheet(
            f"color: {colors.get(style, COLORS['text_muted'])};"
            " background: transparent; border: none;")

    def _on_save_site_label(self, site_id: int, new_label: str):
        if not new_label:
            return
        db.update_version_site(site_id, label=new_label)
        self._refresh_version_sites()

    def _on_delete_site(self, site_id: int, label: str, n_trackers: int):
        from PyQt6.QtWidgets import QMessageBox
        msg = QMessageBox(self)
        msg.setWindowTitle("Delete Site")
        msg.setText(f"Delete site '{label}'?")
        if n_trackers > 0:
            msg.setInformativeText(
                f"This will also delete {n_trackers} tracker "
                f"{'rows' if n_trackers != 1 else 'row'} and all stored "
                f"version data for this site. This cannot be undone.")
        else:
            msg.setInformativeText("This site has no trackers.")
        msg.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        msg.setDefaultButton(QMessageBox.StandardButton.Cancel)
        msg.setStyleSheet(
            f"QMessageBox {{ background: {COLORS['surface']}; "
            f"color: {COLORS['text']}; }}")
        if msg.exec() == QMessageBox.StandardButton.Yes:
            db.delete_version_site(site_id)
            self._refresh_version_sites()

    def _on_backfill_site(self, site_id: int, label: str):
        """Start a backfill pass via main window."""
        from PyQt6.QtWidgets import QMessageBox
        import version_checker as vc_mod
        candidates = db.get_backfill_candidates_for_site(site_id)
        n = len(candidates)
        if n == 0:
            QMessageBox.information(
                self, "Backfill",
                f"No new candidates found for '{label}'.\n"
                "All library games have either been checked or confirmed absent.")
            return
        est_secs = vc_mod.estimate_check_seconds(n)
        est_mins = round(est_secs / 60, 1)
        reply = QMessageBox.question(
            self, "Backfill Library",
            f"Check {n} game{'s' if n != 1 else ''} against '{label}'?\n\n"
            f"Estimated time: ~{est_mins} minutes\n"
            "Games already tracked or confirmed absent will be skipped.",
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Ok)
        if reply != QMessageBox.StandardButton.Ok:
            return
        try:
            main_win = self.window()
            if hasattr(main_win, "start_version_backfill"):
                main_win.start_version_backfill(site_id)
                self.ver_status_lbl.setText(
                    f"Backfill started for '{label}'…")
                self.ver_status_lbl.setStyleSheet(
                    f"color: {COLORS['text_muted']};")
            else:
                self.ver_status_lbl.setText(
                    "⚠ Could not reach main window — restart the app.")
        except Exception as e:
            self.ver_status_lbl.setText(f"✗ Error: {e}")

    # ── About / Version ──────────────────────────────────────────────────────
    APP_VERSION = _load_app_version()

    def _build_about_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("About VaultPlay")

        version = self.APP_VERSION

        ver_box = QWidget()
        ver_box.setStyleSheet(
            f"background: {COLORS['surface2']}; border: 1px solid {COLORS['border']};"
            f" border-radius: 10px;")
        ver_l = QVBoxLayout(ver_box)
        ver_l.setContentsMargins(20, 16, 20, 16)
        ver_l.setSpacing(6)

        ver_title = QLabel(f"VaultPlay  v{version}")
        ver_title.setFont(QFont("Rajdhani", 18, QFont.Weight.Bold))
        ver_title.setStyleSheet(f"color: {COLORS['accent']};")
        ver_l.addWidget(ver_title)

        status_lbl = QLabel("Pre-release — In active development")
        status_lbl.setFont(QFont("DM Mono", 10))
        status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        ver_l.addWidget(status_lbl)

        layout.addWidget(ver_box)
        layout.addSpacing(20)

        # ── AppImage Self-Update Check ───────────────────────────────────────
        layout.addWidget(SectionHeader("Updates"))

        if not update_check.is_running_as_appimage():
            appimage_note = QLabel(
                "Running from source, not a packaged AppImage — checking for "
                "updates still works, but downloading and restarting to update "
                "require the AppImage build."
            )
            appimage_note.setFont(QFont("DM Sans", 10))
            appimage_note.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 6px;")
            appimage_note.setWordWrap(True)
            layout.addWidget(appimage_note)

        last_checked_row = SettingsRow(
            "Last Checked", "When VaultPlay last checked GitHub for a newer release")
        self.update_last_checked_lbl = QLabel("Never")
        self.update_last_checked_lbl.setFont(QFont("DM Mono", 9))
        self.update_last_checked_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        last_checked_row.add_control(self.update_last_checked_lbl)
        layout.addWidget(last_checked_row)

        check_row = SettingsRow(
            "Check for Updates",
            "VaultPlay also checks silently in the background on every launch "
            "and shows a notification if a newer version is found.")
        self.check_updates_btn = ActionButton("Check for Updates")
        self.check_updates_btn.clicked.connect(self._on_check_updates_clicked)
        check_row.add_control(self.check_updates_btn)
        layout.addWidget(check_row)

        self.update_status_lbl = QLabel("")
        self.update_status_lbl.setFont(QFont("DM Mono", 9))
        self.update_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.update_status_lbl.setWordWrap(True)
        layout.addWidget(self.update_status_lbl)

        update_action_row = QHBoxLayout()
        update_action_row.setContentsMargins(0, 4, 0, 12)
        update_action_row.setSpacing(10)

        self.download_update_btn = ActionButton("↓  Download Update")
        self.download_update_btn.clicked.connect(self._on_download_update_clicked)
        self.download_update_btn.hide()
        update_action_row.addWidget(self.download_update_btn)

        self.restart_update_btn = QPushButton("Restart to Update")
        self.restart_update_btn.setFont(QFont("Rajdhani", 12, QFont.Weight.Bold))
        self.restart_update_btn.setStyleSheet(accent_button_style())
        self.restart_update_btn.clicked.connect(self._on_restart_to_update_clicked)
        self.restart_update_btn.hide()
        update_action_row.addWidget(self.restart_update_btn)

        update_action_row.addStretch()
        layout.addLayout(update_action_row)

        self._update_worker           = None
        self._download_worker         = None
        self._downloaded_appimage_path = None
        self._refresh_update_status_from_settings()

        layout.addSpacing(4)
        self._changelog_header = SectionHeader("What's New")
        layout.addWidget(self._changelog_header)

        # ── In-App Changelog — Pull From GitHub ─────────────────────────────
        # Replaces the old hand-maintained Python list below (kept just above
        # this point in git history for reference — see the Project Log entry
        # "In-App Changelog — Pull From GitHub"). Content now comes straight
        # from whatever's typed into the release description box on GitHub at
        # publish time, fetched via update_check.get_changelog() (1-hour
        # in-process cache) and rendered with update_check.render_changelog_html().
        self.changelog_lbl = QLabel("Loading changelog…")
        self.changelog_lbl.setFont(QFont("DM Sans", 11))
        self.changelog_lbl.setStyleSheet(f"color: {COLORS['text_dim']};")
        self.changelog_lbl.setWordWrap(True)
        self.changelog_lbl.setTextFormat(Qt.TextFormat.RichText)
        self.changelog_lbl.setOpenExternalLinks(True)
        layout.addWidget(self.changelog_lbl)

        self._changelog_worker = None
        self._start_changelog_fetch()

        layout.addStretch()
        return scroll

    def _start_changelog_fetch(self, force_refresh: bool = False):
        """
        Kick off a background fetch of the latest release's notes for the
        changelog section. force_refresh=True bypasses update_check.py's
        1-hour cache — used after a manual "Check for Updates" click, where
        the person has just explicitly signaled they want fresh data.
        """
        if self._changelog_worker and self._changelog_worker.isRunning():
            return

        from PyQt6.QtCore import QThread, pyqtSignal as _Signal

        class _ChangelogWorker(QThread):
            done = _Signal(object)   # dict | None

            def __init__(self, force):
                super().__init__()
                self._force = force

            def run(self):
                self.done.emit(update_check.get_changelog(force_refresh=self._force))

        self._changelog_worker = _ChangelogWorker(force_refresh)
        self._changelog_worker.done.connect(self._on_changelog_fetched)
        self._changelog_worker.start()

    def _on_changelog_fetched(self, release):
        if release is None:
            self.changelog_lbl.setText(
                "Couldn't load the changelog — check your internet connection. "
                "The full history is always available on GitHub.")
            self.changelog_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
            return

        tag = update_check.normalize_tag(release.get("tag", ""))
        date = release.get("release_date", "")
        header_text = f"What's New — v{tag}" if tag else "What's New"
        if date:
            header_text += f"  ({date})"
        self._changelog_header.findChild(QLabel).setText(header_text.upper())

        body_html = update_check.render_changelog_html(release.get("body", ""))
        if not body_html:
            body_html = ("<p>No release notes were written for this version. "
                        f"See the full release on <a href=\"{release.get('html_url', '')}\">GitHub</a>.</p>")
        self.changelog_lbl.setStyleSheet(f"color: {COLORS['text_dim']};")
        self.changelog_lbl.setText(body_html)

    # ── AppImage Self-Update Check ────────────────────────────────────────────
    # Manual check + download run as small local QThread workers, matching the
    # existing convention in this file (see _refresh_all_protondb / _start_redist_refresh
    # above). The silent launch-time check is a separate worker owned by
    # MainWindow (see main_window.UpdateCheckWorker) — this page only reflects
    # whatever the most recent check (either one) wrote to settings.

    def _refresh_update_status_from_settings(self):
        """
        Populate the Updates section from whatever the last check (auto or
        manual) recorded in settings, so opening this page shows current
        state without forcing a fresh network call.
        """
        last_at = db.get_setting("update_check_last_at", "")
        if last_at:
            import datetime
            try:
                dt = datetime.datetime.fromisoformat(last_at.replace("T", " ")[:19])
                delta = (_utcnow() - dt).total_seconds()
                if delta < 60:
                    label = "Just now"
                elif delta < 3600:
                    label = f"{int(delta // 60)} minute(s) ago"
                elif delta < 86400:
                    label = f"{int(delta // 3600)} hour(s) ago"
                else:
                    label = f"{int(delta // 86400)} day(s) ago"
            except (ValueError, TypeError):
                label = last_at
            self.update_last_checked_lbl.setText(label)
        else:
            self.update_last_checked_lbl.setText("Never")

        tag  = db.get_setting("update_available_tag", "")
        date = db.get_setting("update_available_date", "")
        # Defensive re-check: only trust the cached "update available" flag if
        # it's still actually newer than this exact build — covers the case
        # where the cached value is stale from before a self-update already
        # replaced this AppImage with that version.
        if tag and update_check.is_update_available(self.APP_VERSION, tag):
            version = update_check.normalize_tag(tag)
            text = f"Update available: v{version}"
            if date:
                text += f"  (released {date})"
            self.update_status_lbl.setText(text)
            self.update_status_lbl.setStyleSheet(f"color: {COLORS['accent']};")
            self.download_update_btn.setVisible(update_check.is_running_as_appimage())
            self.restart_update_btn.hide()
        else:
            self.update_status_lbl.setText("")
            self.download_update_btn.hide()
            self.restart_update_btn.hide()

    def _on_update_check_result(self, release, current_version: str):
        """Called by MainWindow right after the silent launch-time check
        completes, so this page reflects it immediately if it's open. No-op
        if the widgets don't exist yet (page never built) — load_settings()
        already guards this the same way for the general reload path."""
        if hasattr(self, "update_last_checked_lbl"):
            self._refresh_update_status_from_settings()

    def _on_check_updates_clicked(self):
        if self._update_worker and self._update_worker.isRunning():
            return

        self.check_updates_btn.setEnabled(False)
        self.check_updates_btn.setText("Checking…")
        self.update_status_lbl.setText("Checking GitHub for a newer release…")
        self.update_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.download_update_btn.hide()
        self.restart_update_btn.hide()

        from PyQt6.QtCore import QThread, pyqtSignal as _Signal

        class _Worker(QThread):
            done = _Signal(object)   # dict | None

            def run(self):
                self.done.emit(update_check.fetch_latest_release())

        self._update_worker = _Worker()
        self._update_worker.done.connect(self._on_manual_check_done)
        self._update_worker.start()

    def _on_manual_check_done(self, release):
        """
        Manual check ALWAYS shows the result, regardless of skipped_app_version
        — skipping only ever suppresses the launch-time notification (see
        update_check.py / main_window._on_update_check_done), never this page.
        No notification is created here either — manual checks are silent by
        design, per spec.
        """
        self.check_updates_btn.setEnabled(True)
        self.check_updates_btn.setText("Check for Updates")

        if release is None:
            self.update_status_lbl.setText(
                "✗ Could not reach GitHub — check your internet connection and try again.")
            self.update_status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
            return

        # This fetch already has the latest release data in hand — feed it into
        # the changelog cache too and re-render, rather than making the person
        # wait for a second, separate fetch (update_check.get_changelog() would
        # otherwise just serve its own up-to-an-hour-old cache here).
        update_check.cache_changelog_release(release)
        if hasattr(self, "changelog_lbl"):
            self._on_changelog_fetched(release)

        import datetime
        db.set_setting("update_check_last_at", _utcnow().isoformat())

        if update_check.is_update_available(self.APP_VERSION, release["tag"]):
            db.set_setting("update_available_tag", release["tag"])
            db.set_setting("update_available_date", release["release_date"])
            db.set_setting("update_available_url", release.get("download_url") or "")
            self._refresh_update_status_from_settings()
        else:
            db.set_setting("update_available_tag", "")
            db.set_setting("update_available_date", "")
            db.set_setting("update_available_url", "")
            self.update_status_lbl.setText("You're up to date.")
            self.update_status_lbl.setStyleSheet("color: #4ade80;")
            self.download_update_btn.hide()
            self.restart_update_btn.hide()
            self.update_last_checked_lbl.setText("Just now")

    def _on_download_update_clicked(self):
        if self._download_worker and self._download_worker.isRunning():
            return

        url = db.get_setting("update_available_url", "")
        if not url:
            self.update_status_lbl.setText(
                "✗ No download URL on record — click Check for Updates again.")
            self.update_status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
            return

        appimage_path = update_check.current_appimage_path()
        if not appimage_path:
            self.update_status_lbl.setText("✗ Not running as an AppImage — can't self-update.")
            self.update_status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
            return

        dest = Path(appimage_path).parent / "VaultPlay-new.AppImage"
        self._downloaded_appimage_path = str(dest)

        self.download_update_btn.setEnabled(False)
        self.download_update_btn.setText("Downloading…")
        self.update_status_lbl.setText("Downloading update…")
        self.update_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")

        from PyQt6.QtCore import QThread, pyqtSignal as _Signal

        class _DlWorker(QThread):
            progress = _Signal(int, int)   # downloaded_bytes, total_bytes
            done     = _Signal(bool, str)  # success, error_msg

            def run(self):
                ok, err = update_check.download_update(
                    url, dest, progress_cb=lambda d, t: self.progress.emit(d, t))
                self.done.emit(ok, err)

        self._download_worker = _DlWorker()
        self._download_worker.progress.connect(self._on_download_progress)
        self._download_worker.done.connect(self._on_download_done)
        self._download_worker.start()

    def _on_download_progress(self, downloaded: int, total: int):
        mb_done = downloaded / 1024 / 1024
        if total:
            pct = int(downloaded / total * 100)
            self.update_status_lbl.setText(f"Downloading update… {pct}%  ({mb_done:.1f} MB)")
        else:
            self.update_status_lbl.setText(f"Downloading update… {mb_done:.1f} MB")

    def _on_download_done(self, success: bool, error_msg: str):
        self.download_update_btn.setEnabled(True)
        self.download_update_btn.setText("↓  Download Update")

        if success:
            self.update_status_lbl.setText("✓ Download complete — ready to restart and update.")
            self.update_status_lbl.setStyleSheet("color: #4ade80;")
            self.download_update_btn.hide()
            self.restart_update_btn.show()
            return

        from PyQt6.QtWidgets import QMessageBox
        msg = QMessageBox(self)
        msg.setWindowTitle("Download Failed")
        msg.setText("The update download failed.")
        msg.setInformativeText(
            f"{error_msg}\n\n"
            "Retry (resumes from where it stopped), or cancel and discard "
            "the partial download?")
        retry_btn  = msg.addButton("Retry", QMessageBox.ButtonRole.AcceptRole)
        cancel_btn = msg.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        msg.setDefaultButton(retry_btn)
        msg.setStyleSheet(
            f"QMessageBox {{ background: {COLORS['surface']}; color: {COLORS['text']}; }}")
        msg.exec()

        if msg.clickedButton() == retry_btn:
            self._on_download_update_clicked()
        else:
            try:
                if self._downloaded_appimage_path and Path(self._downloaded_appimage_path).exists():
                    Path(self._downloaded_appimage_path).unlink()
            except OSError as e:
                log.warning("Could not remove partial download: %s", e)
            self.update_status_lbl.setText("Download cancelled.")
            self.update_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")

    def _on_restart_to_update_clicked(self):
        """
        Launches the detached updater script (see update_check.launch_self_update)
        and quits the app. The script itself waits for this process to fully
        exit before renaming VaultPlay-new.AppImage over the running AppImage
        and relaunching it — see update_check.py's _UPDATER_SCRIPT for why
        that ordering guarantees only one instance ever runs at once.
        """
        if not self._downloaded_appimage_path or not Path(self._downloaded_appimage_path).exists():
            self.update_status_lbl.setText("✗ Downloaded file not found — download again.")
            self.update_status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
            return

        target = update_check.current_appimage_path()
        if not target:
            self.update_status_lbl.setText("✗ Not running as an AppImage — can't self-update.")
            self.update_status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
            return

        ok = update_check.launch_self_update(self._downloaded_appimage_path, target)
        if not ok:
            self.update_status_lbl.setText(
                "✗ Could not start the updater — try again, or update manually.")
            self.update_status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
            return

        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance()
        if app:
            app.quit()

    # ── Controller ────────────────────────────────────────────────────────

    _CONTROLLER_BUTTON_MAP = [
        ("D-pad / Left Stick", "Move between items"),
        ("A", "Select / confirm"),
        ("B", "Back / cancel"),
        ("A (hold)", "Multi-select a tile (like a mouse long-press)"),
        ("Y", "Open the right-click menu for a tile or sidebar collection"),
        ("LT", "Add the focused game (or selection) to favorites"),
        ("RT", "Add the focused game (or selection) to a collection"),
        ("LB", "Jump to the sidebar"),
        ("RB", "Toggle between the library and the header bar \u2014 sort, search, notifications, scan (left/right to choose, A to use)"),
        ("Right Stick", "Scroll the current page (Up/Down then continue from there)"),
        ("Start", "Open Settings; press again to return to where you were"),
        ("Back / Select", "Jump to the header bar"),
    ]

    def _build_controller_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Controller")
        layout.addWidget(SectionHeader("Gamepad Navigation"))

        explain = QLabel(
            "Navigate the library, sidebar, and this settings page with a "
            "connected gamepad. Uses SDL2's gamecontroller mappings, so "
            "most Xbox, PlayStation, and Switch Pro controllers work "
            "without extra setup."
        )
        explain.setFont(QFont("DM Sans", 11))
        explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        explain.setWordWrap(True)
        layout.addWidget(explain)

        # Button reference table
        table = QWidget()
        table.setStyleSheet("background: transparent;")
        grid = QGridLayout(table)
        grid.setContentsMargins(0, 4, 0, 12)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(6)
        for row, (button, action) in enumerate(self._CONTROLLER_BUTTON_MAP):
            btn_lbl = QLabel(button)
            btn_lbl.setFont(QFont("DM Mono", 10, QFont.Weight.DemiBold))
            btn_lbl.setStyleSheet(f"color: {COLORS['accent']}; background: transparent;")
            btn_lbl.setFixedWidth(150)
            grid.addWidget(btn_lbl, row, 0, Qt.AlignmentFlag.AlignTop)

            action_lbl = QLabel(action)
            action_lbl.setFont(QFont("DM Sans", 10))
            action_lbl.setStyleSheet(f"color: {COLORS['text_dim']}; background: transparent;")
            action_lbl.setWordWrap(True)
            grid.addWidget(action_lbl, row, 1)
        layout.addWidget(table)

        enabled = db.get_setting("controller_enabled", "true") == "true"
        ctrl_toggle = SettingsToggle(enabled)

        def _on_toggle(v):
            self._save("controller_enabled", "true" if v else "false")
            try:
                main_win = self.window()
                if hasattr(main_win, "_apply_controller_setting"):
                    main_win._apply_controller_setting()
            except Exception:
                pass
            self._refresh_controller_status()

        ctrl_toggle.changed.connect(_on_toggle)
        self._make_setting_row(layout, "controller_enabled",
                               "Enable Controller Support",
                               "Turn off to stop VaultPlay from reading gamepad "
                               "input entirely.",
                               ctrl_toggle)

        bg_toggle = SettingsToggle(
            db.get_setting("controller_background_input", "false") == "true")

        def _on_bg_toggle(v):
            self._save("controller_background_input", "true" if v else "false")
            try:
                main_win = self.window()
                if hasattr(main_win, "_apply_controller_setting"):
                    main_win._apply_controller_setting()
            except Exception:
                pass

        bg_toggle.changed.connect(_on_bg_toggle)
        self._make_setting_row(layout, "controller_background_input",
                               "Controller works when window is unfocused",
                               "Keep reading gamepad input while another window "
                               "has focus (e.g. while a game is running). Off by "
                               "default so a game's own controller input doesn't "
                               "also drive VaultPlay.",
                               bg_toggle)

        status_row = SettingsRow(
            "Detected Controller",
            "Updates automatically when a controller connects or disconnects.")
        self.controller_status_lbl = QLabel("")
        self.controller_status_lbl.setFont(QFont("DM Mono", 9))
        status_row.add_control(self.controller_status_lbl)
        layout.addWidget(status_row)
        self._refresh_controller_status()

        pysdl2_note = QLabel(
            "Requires the pysdl2 Python package plus libSDL2 itself. On "
            "Arch, libSDL2 is the `sdl2` pacman package (you likely "
            "already have it); pysdl2 is the separate Python binding and "
            "isn't in the official repos, so install it with `pip install "
            "pysdl2 --break-system-packages` (an AUR package, "
            "python-pysdl2, also exists if you'd rather not use pip "
            "directly). If either piece is missing, this toggle has no "
            "effect — the app runs exactly as it does without a "
            "controller."
        )
        pysdl2_note.setFont(QFont("DM Sans", 10))
        pysdl2_note.setStyleSheet(f"color: {COLORS['text_muted']}; padding-top: 8px;")
        pysdl2_note.setWordWrap(True)
        layout.addWidget(pysdl2_note)

        layout.addStretch()
        return scroll

    def _refresh_controller_status(self):
        if not hasattr(self, "controller_status_lbl"):
            return
        name = ""
        try:
            main_win = self.window()
            if hasattr(main_win, "controller_name"):
                name = main_win.controller_name()
        except Exception:
            pass
        if name:
            self.controller_status_lbl.setText(f"● {name}")
            self.controller_status_lbl.setStyleSheet("color: #4ade80;")
        else:
            self.controller_status_lbl.setText("○ Not connected")
            self.controller_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")

    def _on_controller_status_changed(self, name: str):
        """Connected by MainWindow to its own controller_status_changed
        signal (see main_window.py) — live-updates the status label on
        connect/disconnect while this page may or may not be the one
        currently showing. No-op if the page was never built yet."""
        self._refresh_controller_status()

    # ── Controller Support (gamepad navigation) ─────────────────────────────
    # Two focus levels. Level 1 (the default): up/down move between nav
    # items, switching the page as focus moves — there's nothing further
    # to confirm on A at this level. Pressing "right" DIVES into the
    # current page's own controls (level 2): up/down walk every focusable
    # control on that page in the order it was built (Qt's native focus
    # chain, scoped to that page's own widgets so it can never leak focus
    # into the sidebar or another page), and "left" (or B) steps back out
    # to the nav list. A toggles/clicks/opens whatever's focused at level 2.

    @staticmethod
    def _is_descendant(widget, ancestor) -> bool:
        p = widget
        while p is not None:
            if p is ancestor:
                return True
            p = p.parentWidget()
        return False

    def _current_page_container(self):
        """The QWidget actually holding this page's controls (the inner
        container handed to QScrollArea.setWidget() by _scrollable_page()),
        or None if the current stack page isn't a QScrollArea built that way."""
        page = self._pages_stack.currentWidget()
        if isinstance(page, QScrollArea):
            return page.widget()
        return None

    def _focusable_descendants(self, container) -> list:
        """Every control inside `container` that can take keyboard focus,
        sorted into VISUAL reading order (top-to-bottom, then left-to-
        right within a row). Qt's own child order isn't reliable for that
        on pages whose rows are rebuilt dynamically (install paths,
        categories, tags — new rows are appended after the page's static
        controls no matter where they sit on screen), so position is
        measured directly instead. Controls whose vertical centers are
        within a few pixels of each other count as the same row, so a
        text field and its Browse button side by side stay left-to-right.
        Explicitly scoped to `container`'s own descendants (never the
        whole window) so this can never wander into the sidebar or
        another page's controls."""
        items = []
        for w in container.findChildren(QWidget):
            if (w.focusPolicy() != Qt.FocusPolicy.NoFocus
                    and w.isVisibleTo(container) and w.isEnabled()):
                pos = w.mapTo(container, QPoint(0, 0))
                items.append((pos.y() + w.height() // 2, pos.x(), w))
        items.sort(key=lambda t: (t[0], t[1]))

        rows = []   # each: [anchor_center_y, [(x, widget), ...]]
        for cy, x, w in items:
            if rows and abs(cy - rows[-1][0]) <= 12:
                rows[-1][1].append((x, w))
            else:
                rows.append([cy, [(x, w)]])
        return [w for _cy, row in rows
                for _x, w in sorted(row, key=lambda t: t[0])]

    # Controls whose vertical centers are within this many px share a row.
    _CTRL_ROW_TOL = 12

    @staticmethod
    def _pick_neighbor(rects: dict, cur, direction: str, row_tol: int = 12):
        """
        Pure geometry: given {key: (x, y, w, h)} for every focusable control
        and the key of the current one, return the key to move to (or None).

          left / right : stay on the SAME row, nearest control on that side.
          up / down    : go to the nearest row above/below, and within that
                         row pick the control that best lines up with the
                         current one (largest horizontal overlap, else the
                         nearest centre). So a name field moves to the next
                         name field, and a button column stays a button
                         column, instead of walking across each row.
        """
        if cur not in rects:
            return None
        x, y, w, h = rects[cur]
        cx, cy = x + w / 2.0, y + h / 2.0

        def cen(k):
            kx, ky, kw, kh = rects[k]
            return kx + kw / 2.0, ky + kh / 2.0

        others = [k for k in rects if k != cur]
        if direction in ("left", "right"):
            same = [k for k in others if abs(cen(k)[1] - cy) <= row_tol]
            if direction == "right":
                side = [k for k in same if cen(k)[0] > cx]
                return min(side, key=lambda k: cen(k)[0]) if side else None
            side = [k for k in same if cen(k)[0] < cx]
            return max(side, key=lambda k: cen(k)[0]) if side else None

        if direction == "down":
            below = [k for k in others if cen(k)[1] > cy + row_tol]
            if not below:
                return None
            row_y = min(cen(k)[1] for k in below)
            row = [k for k in below if abs(cen(k)[1] - row_y) <= row_tol]
        elif direction == "up":
            above = [k for k in others if cen(k)[1] < cy - row_tol]
            if not above:
                return None
            row_y = max(cen(k)[1] for k in above)
            row = [k for k in above if abs(cen(k)[1] - row_y) <= row_tol]
        else:
            return None

        def score(k):
            kx, ky, kw, kh = rects[k]
            overlap = max(0.0, min(x + w, kx + kw) - max(x, kx))
            return (-overlap, abs(cen(k)[0] - cx))
        return min(row, key=score)

    def _ctrl_neighbor(self, fw, cands: list, direction: str, body):
        """Map the focused widget (or the candidate that contains it, e.g.
        a spin box's inner line edit) onto _pick_neighbor() geometry."""
        cur = fw
        while cur is not None and cur not in cands:
            cur = cur.parentWidget()
        if cur is None:
            return None
        rects = {}
        for w in cands:
            p = w.mapTo(body, QPoint(0, 0))
            rects[w] = (p.x(), p.y(), w.width(), w.height())
        return self._pick_neighbor(rects, cur, direction, self._CTRL_ROW_TOL)

    def _focus_first_in_page(self) -> bool:
        body = self._current_page_container()
        if body is None:
            return False
        cands = self._focusable_descendants(body)
        if not cands:
            return False
        self._ctrl_focus(cands[0])
        return True

    def _ctrl_ring(self):
        page = self._pages_stack.currentWidget()
        if not isinstance(page, QScrollArea):
            return None
        ring = self._rings.get(page)
        if ring is None:
            from ui.focus_ring import FocusRing
            ring = self._rings[page] = FocusRing(page)
        return ring

    def _ctrl_focus(self, widget):
        widget.setFocus(Qt.FocusReason.OtherFocusReason)
        self._ctrl_scroll_into_view(widget)
        ring = self._ctrl_ring()
        if ring is not None:
            ring.show_for(widget)

    def _ctrl_hide_rings(self):
        for ring in getattr(self, "_rings", {}).values():
            ring.clear()

    def _ctrl_scroll_into_view(self, widget):
        page = self._pages_stack.currentWidget()
        if isinstance(page, QScrollArea):
            try:
                page.ensureWidgetVisible(widget, 20, 60)
            except Exception:
                pass

    def controller_has_targets(self) -> bool:
        return bool(self._nav_items)

    def controller_focus_default(self) -> bool:
        if not self._nav_items:
            return False
        self._ctrl_focus_visible = True
        self._ctrl_in_content = False
        self._show_page(self._current_page)
        return True

    def controller_move(self, direction: str) -> bool:
        if not self._ctrl_in_content:
            if direction in ("up", "down"):
                if not self._nav_items:
                    return False
                i = self._current_page + (-1 if direction == "up" else 1)
                if not (0 <= i < len(self._nav_items)):
                    return False
                self._show_page(i)
                return True
            if direction == "right" and self._focus_first_in_page():
                self._ctrl_in_content = True
                self._show_page(self._current_page)   # repaint — drop the nav ring
                return True
            return False

        # ── Level 2: inside the page's own controls ─────────────────────────
        body = self._current_page_container()
        fw = QApplication.focusWidget()
        if body is None or fw is None or not self._is_descendant(fw, body):
            # Focus drifted somewhere unexpected (e.g. the page was
            # rebuilt out from under it) — fall back to the nav list
            # rather than getting stuck.
            self._ctrl_in_content = False
            self._show_page(self._current_page)
            return self.controller_move(direction)

        if direction not in ("left", "right", "up", "down"):
            return False
        cands = self._focusable_descendants(body)
        target = self._ctrl_neighbor(fw, cands, direction, body)
        if target is not None:
            self._ctrl_focus(target)
            return True
        if direction == "left":
            # Nothing further left on this row — step back out to the
            # settings page list.
            fw.clearFocus()
            self._ctrl_in_content = False
            self._show_page(self._current_page)
            return True
        return False

    def controller_activate(self):
        if not self._ctrl_in_content:
            return   # moving focus already switched the page — nothing to confirm
        fw = QApplication.focusWidget()
        if fw is None:
            return
        if isinstance(fw, SettingsToggle):
            fw.toggle()
        elif isinstance(fw, QComboBox):
            fw.showPopup()
        elif isinstance(fw, QAbstractButton) and fw.isEnabled():
            fw.click()

    def controller_back(self) -> bool:
        """B while focus is inside a page's own controls — step back out
        to the nav list instead of leaving Settings entirely. Returns
        False (unconsumed) when focus was already on the nav list, so
        MainWindow's normal 'B leaves this page' handling applies."""
        if not self._ctrl_in_content:
            return False
        fw = QApplication.focusWidget()
        if fw is not None:
            fw.clearFocus()
        self._ctrl_in_content = False
        self._show_page(self._current_page)
        return True

    def controller_scroll(self, delta: int):
        """Right-stick scroll — applies to whichever page is current,
        regardless of focus level."""
        page = self._pages_stack.currentWidget()
        if isinstance(page, QScrollArea):
            bar = page.verticalScrollBar()
            bar.setValue(bar.value() + delta)

    def set_controller_focus_visible(self, visible: bool):
        self._ctrl_focus_visible = visible
        if not visible and self._ctrl_in_content:
            fw = QApplication.focusWidget()
            if fw is not None:
                fw.clearFocus()
            self._ctrl_in_content = False
        self._show_page(self._current_page)
