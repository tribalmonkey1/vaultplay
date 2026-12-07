"""
ui/widgets.py — small widgets shared by several dialogs/views.

SectionBox, NoScrollComboBox and SettingsToggle used to be copy-pasted into
cogwheel_menu, install_dialog, edit_metadata_dialog, wishlist_dialog,
game_detail, library_view and settings_view. Keep ONE copy here.
"""
from PyQt6.QtWidgets import QComboBox, QFrame, QLabel, QVBoxLayout, QWidget
from PyQt6.QtCore import Qt, QRectF, pyqtSignal, QEvent
from PyQt6.QtGui import QBrush, QColor, QFont, QPainter, QPen

from itertools import count

from ui.style import COLORS

# Bare QLabels inside dialogs need this explicitly (the app-wide stylesheet
# doesn't reliably cascade into modal dialogs).
_LABEL_BASE = "background: transparent; border: none;"


_scope_ids = count()


def scope_transparent(widget, border=False, children=()):
    """Make *widget* (a container) transparent WITHOUT leaking into children.

    A bare `widget.setStyleSheet("background: transparent;")` is a universal
    rule: it cascades into every descendant, flattening child inputs, buttons
    and combo popups (the source of the see-through dropdown and the
    background-less Locate Game inputs). Scoping by objectName limits it to
    the widget itself. Use this for containers; plain QLabels are safe either
    way because the app-wide stylesheet already makes them transparent.

    `children`: type selectors (e.g. "QCheckBox") whose descendants should
    ALSO be transparent, for containers of bare checkboxes/radios that sit
    directly on the container's background."""
    name = widget.objectName() or f"vpT{next(_scope_ids)}"
    widget.setObjectName(name)
    extra = " border: none;" if border else ""
    sheet = f"#{name} {{ background: transparent;{extra} }}"
    for sel in children:
        sheet += f" #{name} {sel} {{ background: transparent; }}"
    widget.setStyleSheet(sheet)


class NoScrollComboBox(QComboBox):
    """QComboBox that ignores scroll-wheel events so scrolling a page never
    silently changes the selected value. Its popup list gets an explicit
    opaque style: a parent container with an unscoped `background:
    transparent` stylesheet otherwise cascades into the popup and makes it
    see-through."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.view().setStyleSheet(
            f"QAbstractItemView {{ background: {COLORS['surface2']};"
            f" border: 1px solid {COLORS['border']};"
            f" selection-background-color: {COLORS['surface3']};"
            f" color: {COLORS['text']}; padding: 4px; }}")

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

    _PAD = 3   # room for the focus ring (same geometry as ui/focus_ring.py)

    def __init__(self, checked: bool = False, parent=None, focus_ring: bool = False):
        """focus_ring=True makes the toggle draw its own controller/keyboard
        focus outline (same accent ring as ui/focus_ring.py). Use it in
        dialogs; Settings pages draw the ring with a FocusRing overlay."""
        super().__init__(parent)
        self._focus_ring = focus_ring
        self._show_ring = False
        self._off = self._PAD if focus_ring else 0
        self.setFixedSize(44 + 2 * self._off, 24 + 2 * self._off)
        self._checked = checked
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # Opt into Qt's focus chain (plain QWidget defaults to NoFocus, which
        # makes the toggle invisible to controller/tab traversal).
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        o = self._off
        # drawn for its 44x24 base; follows the widget when an interface
        # scale resizes it
        base_w = 44 + 2 * self._off
        if self.width() != base_w:
            sc = self.width() / base_w
            p.scale(sc, sc)
        if not self.isEnabled():
            # disabled (e.g. depends on another toggle that's off): greyed out
            p.setOpacity(0.35)
        track = QColor(COLORS["accent"]) if self._checked else QColor("#3a3f52")
        p.setBrush(QBrush(track))
        p.setPen(QPen(QColor("#555a70"), 1))
        p.drawRoundedRect(o, o, 44, 24, 12, 12)
        knob = QColor("#ffffff") if self._checked else QColor("#aaaaaa")
        p.setBrush(QBrush(knob))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(o + (23 if self._checked else 3), o + 3, 18, 18)
        if self._focus_ring and self._show_ring:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(COLORS["accent"]), 2))
            p.drawRoundedRect(QRectF(1, 1, self.width() - 2, self.height() - 2), 8, 8)
        p.end()

    def focusInEvent(self, event):
        # Ring for keyboard/controller focus only — not for a mouse click.
        self._show_ring = event.reason() != Qt.FocusReason.MouseFocusReason
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        self._show_ring = False
        self.update()
        super().focusOutEvent(event)

    def changeEvent(self, event):
        if event.type() == QEvent.Type.EnabledChange:
            self.setCursor(Qt.CursorShape.PointingHandCursor if self.isEnabled()
                           else Qt.CursorShape.ForbiddenCursor)
            self.update()
        super().changeEvent(event)

    def toggle(self):
        if not self.isEnabled():
            return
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
