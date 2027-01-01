"""ui.window.widgets — MainWindow's controller hint bar and Now Playing indicator
(split from main_window.py, code unchanged)."""
from core.utils import utcnow as _utcnow
import datetime
from typing import Optional
from PyQt6.QtWidgets import (
    QWidget, QHBoxLayout, QVBoxLayout, QLabel
)
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont, QPixmap
from ui.style import COLORS


# ── Currently Playing Indicator (sidebar widget) ──────────────────────────────

class ControllerHintBar(QWidget):
    """
    Slim, always-the-same button legend pinned to the bottom of the
    window, shown only while a controller is connected and controller
    support is enabled — a glanceable reminder of what each button does,
    visible no matter which page is showing. The full reference table
    lives on Settings → Controller; this is just the quick-glance version.
    Shown/hidden by MainWindow — see _on_ctrl_connected()/
    _on_ctrl_disconnected()/_stop_controller().
    """
    _HINTS = [
        ("A", "Select / hold: multi"), ("B", "Back"), ("Y", "Menu"),
        ("LT", "Favorite"), ("RT", "Collection"),
        ("LB / RB", "Sidebar / Content / Header"), ("Start", "Settings"),
        ("Right Stick", "Scroll"),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(28)
        self.setStyleSheet(
            f"background: {COLORS['surface']}; border-top: 1px solid {COLORS['border']};")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 0, 16, 0)
        layout.setSpacing(18)
        for button, action in self._HINTS:
            chip = QLabel(f"{button}  {action}")
            chip.setFont(QFont("DM Mono", 9))
            chip.setStyleSheet(
                f"color: {COLORS['text_muted']}; background: transparent; border: none;")
            layout.addWidget(chip)
        layout.addStretch()
        self.hide()


class PlayingIndicator(QWidget):
    """
    Sidebar widget shown only while a game is running — cover thumbnail,
    "Playing" label, game title, and a live HH:MM:SS timer. Completely
    hidden (no placeholder, no reserved space) when nothing is playing.
    Clicking it navigates to that game's detail page.

    Driven entirely by MainWindow, which owns the actual PlaytimeWatcher/
    running-game state — this widget just renders whatever it's told via
    show_playing()/hide_playing()/set_cover_pixmap().
    """
    clicked = pyqtSignal(int)   # game_id

    def __init__(self, parent=None):
        super().__init__(parent)
        self._game_id: Optional[int] = None
        self._started_at: Optional[datetime.datetime] = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet("""
            QWidget {
                background: rgba(232,199,106,0.08);
                border: 1px solid rgba(232,199,106,0.35);
                border-radius: 8px;
            }
        """)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        self.cover_label = QLabel()
        self.cover_label.setFixedSize(34, 48)
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_label.setStyleSheet(
            f"background: {COLORS['surface3']}; border-radius: 4px; border: none;")
        layout.addWidget(self.cover_label)

        text_col = QVBoxLayout()
        text_col.setSpacing(1)
        text_col.setContentsMargins(0, 0, 0, 0)

        playing_lbl = QLabel("▶  PLAYING")
        playing_lbl.setFont(QFont("DM Mono", 7))
        playing_lbl.setStyleSheet(
            f"color: {COLORS['accent']}; letter-spacing: 1.5px; background: transparent; border: none;")
        text_col.addWidget(playing_lbl)

        self.title_lbl = QLabel("")
        self.title_lbl.setFont(QFont("DM Sans", 10, QFont.Weight.Medium))
        self.title_lbl.setStyleSheet(
            f"color: {COLORS['text']}; background: transparent; border: none;")
        text_col.addWidget(self.title_lbl)

        self.timer_lbl = QLabel("00:00:00")
        self.timer_lbl.setFont(QFont("DM Mono", 9))
        self.timer_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']}; background: transparent; border: none;")
        text_col.addWidget(self.timer_lbl)

        layout.addLayout(text_col, 1)

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(1000)
        self._tick_timer.timeout.connect(self._tick)

        self.hide()

    def show_playing(self, game_id: int, title: str, started_at: datetime.datetime):
        self._game_id = game_id
        self._started_at = started_at
        elided = self.title_lbl.fontMetrics().elidedText(
            title, Qt.TextElideMode.ElideRight, 120)
        self.title_lbl.setText(elided)
        self.title_lbl.setToolTip(title)
        self.cover_label.setPixmap(QPixmap())
        self._tick()
        self._tick_timer.start()
        self.show()

    def hide_playing(self):
        self._tick_timer.stop()
        self._game_id = None
        self._started_at = None
        self.hide()

    def set_cover_pixmap(self, pixmap: QPixmap):
        scaled = pixmap.scaled(
            34, 48, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation)
        self.cover_label.setPixmap(scaled)

    def current_game_id(self) -> Optional[int]:
        return self._game_id

    def _tick(self):
        if not self._started_at:
            return
        elapsed = _utcnow() - self._started_at
        total = max(0, int(elapsed.total_seconds()))
        h, rem = divmod(total, 3600)
        m, s = divmod(rem, 60)
        self.timer_lbl.setText(f"{h:02d}:{m:02d}:{s:02d}")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._game_id is not None:
            self.clicked.emit(self._game_id)
        super().mousePressEvent(event)
