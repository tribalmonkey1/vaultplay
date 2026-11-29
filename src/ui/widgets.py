"""
ui/widgets.py — small widgets shared by several dialogs/views.

SectionBox, NoScrollComboBox and SettingsToggle used to be copy-pasted into
cogwheel_menu, install_dialog, edit_metadata_dialog, wishlist_dialog,
game_detail, library_view and settings_view. Keep ONE copy here.
"""
from PyQt6.QtWidgets import QComboBox, QFrame, QLabel, QVBoxLayout, QWidget
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QPainter, QPen

from ui.style import COLORS

# Bare QLabels inside dialogs need this explicitly (the app-wide stylesheet
# doesn't reliably cascade into modal dialogs).
_LABEL_BASE = "background: transparent; border: none;"


class NoScrollComboBox(QComboBox):
    """QComboBox that ignores scroll-wheel events so scrolling a page never
    silently changes the selected value."""
    def wheelEvent(self, event):
        event.ignore()


class SectionBox(QFrame):
    """Rounded card with an optional UPPERCASE title and optional subtitle."""

    def __init__(self, title=None, parent=None, subtitle=None):
        super().__init__(parent)
        self.setStyleSheet(f"""
            QFrame {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 10px;
            }}""")
        self._inner = QVBoxLayout(self)
        self._inner.setContentsMargins(16, 12, 16, 14)
        self._inner.setSpacing(10)
        if title:
            lbl = QLabel(title.upper())
            lbl.setFont(QFont("DM Mono", 8))
            lbl.setWordWrap(True)   # long titles wrap instead of running off-screen
            lbl.setStyleSheet(
                f"color: {COLORS['text_muted']}; letter-spacing: 2px;"
                f" {_LABEL_BASE}")
            self._inner.addWidget(lbl)
        if subtitle:
            sub = QLabel(subtitle)
            sub.setFont(QFont("DM Sans", 10))
            sub.setWordWrap(True)
            sub.setStyleSheet(f"color: {COLORS['text_muted']}; {_LABEL_BASE}")
            self._inner.addWidget(sub)

    def add(self, widget):
        self._inner.addWidget(widget)
        return widget

    def inner_layout(self):
        return self._inner

    def add_separator(self):
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background: {COLORS['border']}; border: none;")
        self._inner.addWidget(sep)


class SettingsToggle(QWidget):
    """Pill-shaped on/off toggle (self-painted, keyboard/controller focusable).

    Both naming styles are supported: isChecked()/setChecked() and the
    `checked` property / set_checked(). Programmatic set does not emit
    `changed`."""
    changed = pyqtSignal(bool)

    def __init__(self, checked: bool = False, parent=None):
        super().__init__(parent)
        self.setFixedSize(44, 24)
        self._checked = checked
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # Opt into Qt's focus chain (plain QWidget defaults to NoFocus, which
        # makes the toggle invisible to controller/tab traversal).
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QColor(COLORS["accent"]) if self._checked else QColor("#3a3f52")
        p.setBrush(QBrush(track))
        p.setPen(QPen(QColor("#555a70"), 1))
        p.drawRoundedRect(0, 0, 44, 24, 12, 12)
        knob = QColor("#ffffff") if self._checked else QColor("#aaaaaa")
        p.setBrush(QBrush(knob))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(23 if self._checked else 3, 3, 18, 18)
        p.end()

    def toggle(self):
        self._checked = not self._checked
        self.update()
        self.changed.emit(self._checked)

    def mousePressEvent(self, event):
        self.toggle()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.toggle()
        else:
            super().keyPressEvent(event)

    @property
    def checked(self) -> bool:
        return self._checked

    def set_checked(self, val: bool):
        self._checked = val
        self.update()

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, val: bool):
        self.set_checked(val)
