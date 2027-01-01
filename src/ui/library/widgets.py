"""ui.library.widgets — small Library header widgets (split from library_view.py, code unchanged)."""
import math
from PyQt6.QtWidgets import (
    QWidget, QLabel, QPushButton
)
from PyQt6.QtCore import (
    Qt, pyqtSignal, QTimer, QPointF, QRectF
)
from PyQt6.QtGui import (QColor,
    QPainter, QPen, QBrush, QPolygonF
)
from ui.style import COLORS


class _CollectionTitleLabel(QLabel):
    """
    Plain QLabel has no click signal — this is the library header's page
    title (see LibraryView._build_ui()), which becomes clickable-to-rename
    only while a collection is actively being viewed (see
    LibraryView._on_title_clicked() / _refresh_collection_header()). Emits
    `clicked` unconditionally on every left-click; the handler itself is
    what no-ops when there's no active collection to rename, so this class
    stays a completely generic clickable label.
    """
    clicked = pyqtSignal()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


# ── Spinning scan/refresh button (Notifications feature) ─────────────────────
# Replaces the old text-cycling "↻"/"↺" refresh button. The U+21BB glyph does
# not render at all under this app's forced "DM Sans" font (confirmed in
# production), so the icon is hand-painted instead — a 270° arc with a small
# arrowhead, matching the hand-drawn-icon approach CogwheelButton already
# uses for its gear. Idle: static, text_muted. Spinning: same arc rotates
# continuously via a 16ms timer (~6°/tick, roughly one rotation per second),
# accent-colored while spinning.

class SpinButton(QPushButton):
    def __init__(self, parent=None):
        super().__init__("", parent)
        self._angle = 0
        self._spinning = False
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._on_tick)

    def start_spin(self):
        self._spinning = True
        self._timer.start()
        self.update()

    def stop_spin(self):
        self._spinning = False
        self._timer.stop()
        self._angle = 0
        self.update()

    def _on_tick(self):
        self._angle = (self._angle + 6) % 360
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(COLORS["accent"]) if self._spinning else QColor(COLORS["text_muted"])

        p.translate(self.width() / 2, self.height() / 2)
        if self._spinning:
            p.rotate(self._angle)

        r = min(self.width(), self.height()) / 2 - 7
        pen = QPen(color, 2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawArc(QRectF(-r, -r, r * 2, r * 2), 0, 270 * 16)

        # Arrowhead at the trailing end of the 270° arc.
        end_rad = math.radians(-270)
        tip = QPointF(r * math.cos(end_rad), -r * math.sin(end_rad))
        tangent = math.radians(-270 - 90)
        head = 4.0
        wing1 = QPointF(tip.x() + head * math.cos(tangent + 0.5),
                        tip.y() - head * math.sin(tangent + 0.5))
        wing2 = QPointF(tip.x() + head * math.cos(tangent - 0.5),
                        tip.y() - head * math.sin(tangent - 0.5))
        p.setBrush(QBrush(color))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(QPolygonF([tip, wing1, wing2]))
        p.end()


# ── Library View ──────────────────────────────────────────────────────────────

class _HeaderRing(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(COLORS["accent"]))
        pen.setWidth(2)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 9, 9)
        p.end()
