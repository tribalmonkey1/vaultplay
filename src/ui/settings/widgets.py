"""ui.settings.widgets — shared Settings widgets (split from settings_view.py, code unchanged)."""

from ui.widgets import scope_transparent
import logging
from pathlib import Path

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFrame, QLineEdit, QFileDialog
)
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtGui import QFont

import db
from ui.style import COLORS

log = logging.getLogger(__name__)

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
        content.setObjectName("settingCard")
        content.setStyleSheet(f"QWidget#settingCard {{ background:{COLORS['surface']};"
                              f" border:1px solid {COLORS['border']}; border-radius:8px; }}")
        row_layout = QHBoxLayout(content)
        row_layout.setContentsMargins(14, 12, 14, 12)
        row_layout.setSpacing(16)

        info = QVBoxLayout()
        info.setSpacing(2)
        info.setContentsMargins(0, 0, 0, 0)

        lbl = QLabel(label)
        lbl.setFont(QFont("DM Sans", 13, QFont.Weight.Medium))
        lbl.setStyleSheet(f"color: {COLORS['text']}; background: transparent;")
        info.addWidget(lbl)

        self.desc_label = None
        if description:
            desc = QLabel(description)
            self.desc_label = desc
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

        outer.addSpacing(6)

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
        browse.setStyleSheet("padding: 1px;")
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
        scope_transparent(self)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(6)

        # Rows container
        self.rows_widget = QWidget()
        scope_transparent(self.rows_widget)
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
            from library import scanner
            n = scanner.reclassify_category(
                self._folder, should_stop=self.isInterruptionRequested)
        except Exception:
            import logging
            logging.getLogger(__name__).exception(
                "[SETTINGS] reclassify failed for %s", self._folder)
        self.done.emit(self._folder, n)
