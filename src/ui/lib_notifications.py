"""ui.lib_notifications — the Library header's notification bell and dropdown panel
(split from library_view.py, code unchanged)."""
from utils import utcnow as _utcnow
from ui.widgets import scope_transparent
from utils import safe_get as _safe_get
import datetime
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QScrollArea, QLabel,
    QPushButton, QFrame
)
from PyQt6.QtCore import (
    Qt, pyqtSignal, QRectF, QPointF
)
from PyQt6.QtGui import QFont, QPainter, QPainterPath, QPen, QColor
import db
from ui.style import COLORS

# ── Notifications (bell icon + dropdown panel) ────────────────────────────────
# Spec: Notion → Features → Fully Planned → Notifications.

_NOTIF_TYPE_ICONS = {
    "version_update":     "🔄",
    "protondb_change":    "🎮",
    "save_backup_failed": "⚠️",
    "scan_summary":       "📦",
    "corrupted_archive":  "🗄",
    "app_update":         "⬆️",
    "nas_update":         "📥",
    "wishlist_tracker_hit": "🎯",
    "wishlist_nas_match": "✅",
}


def _relative_time(created_at) -> str:
    """'3 minutes ago' / '2 hours ago' / '5 days ago' style label, matching
    the age-formatting convention already used elsewhere (game_detail.py's
    _VersionRow, main_window.py's last-played row)."""
    if not created_at:
        return ""
    try:
        dt = datetime.datetime.fromisoformat(str(created_at).replace("T", " ")[:19])
    except (ValueError, TypeError):
        return ""
    secs = (_utcnow() - dt).total_seconds()
    if secs < 60:
        return "just now"
    mins = int(secs // 60)
    if mins < 60:
        return f"{mins} minute{'s' if mins != 1 else ''} ago"
    hours = mins // 60
    if hours < 24:
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    days = hours // 24
    return f"{days} day{'s' if days != 1 else ''} ago"


class NotificationBell(QPushButton):
    """
    Bell icon button for the library header — opens the notifications
    dropdown panel. The bell is drawn with QPainter (like the refresh
    button's arrow) rather than the 🔔 emoji, which needs an emoji font the
    system may not have. The unread-count badge is a small child QLabel in
    the top-right corner, inside the button (children are clipped to it).
    """

    def __init__(self, parent=None):
        super().__init__("", parent)
        self.setFixedSize(36, 36)
        self.setToolTip("Notifications")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['surface']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                color: {COLORS['text_muted']};
            }}
            QPushButton:hover {{
                color: {COLORS['text']};
                border-color: rgba(255,255,255,0.15);
            }}
        """)
        self.badge = QLabel("", parent=self)
        self.badge.setFont(QFont("DM Mono", 8, QFont.Weight.Bold))
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setStyleSheet(f"""
            QLabel {{
                background: {COLORS['accent']};
                color: #000;
                border-radius: 8px;
            }}
        """)
        self.badge.hide()

    def set_count(self, count: int):
        if count <= 0:
            self.badge.hide()
            return
        text = str(count) if count <= 99 else "99+"
        self.badge.setText(text)
        self.badge.adjustSize()
        bh = max(16, round(16 * self.height() / 36.0))
        w = max(bh, self.badge.sizeHint().width() + 6)
        self.badge.setFixedSize(w, bh)
        self.badge.move(self.width() - w - 1, 1)
        self.badge.show()
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(COLORS["text"] if self.underMouse() else COLORS["text_muted"])
        p.translate(self.width() / 2, self.height() / 2 + 0.5)
        p.scale(min(self.width(), self.height()) / 36.0, min(self.width(), self.height()) / 36.0)
        pen = QPen(color, 1.8)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        # Bell: flared rim, straight sides, round dome.
        body = QPainterPath()
        body.moveTo(-7.5, 5.0)
        body.cubicTo(-5.8, 3.4, -5.6, 1.0, -5.6, -1.5)
        body.arcTo(QRectF(-5.6, -7.1, 11.2, 11.2), 180, -180)
        body.cubicTo(5.6, 1.0, 5.8, 3.4, 7.5, 5.0)
        body.closeSubpath()
        p.drawPath(body)
        p.drawLine(QPointF(0, -7.1), QPointF(0, -8.4))       # top loop
        p.drawArc(QRectF(-2.2, 4.6, 4.4, 4.0), 180 * 16, 180 * 16)   # clapper
        p.end()


class _NotificationRow(QFrame):
    """One row in the notifications dropdown panel."""
    dismissed   = pyqtSignal(int)          # notification id
    clicked_row = pyqtSignal(str, object)  # type, game_id (may be None)

    def __init__(self, notif, parent=None):
        super().__init__(parent)
        self._id = notif["id"]
        self._type = notif["type"]
        self._game_id = _safe_get(notif, "game_id")
        is_read = bool(notif["is_read"])

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        bg = COLORS["surface2"] if is_read else "rgba(232,199,106,0.07)"
        border = COLORS["border"] if is_read else "rgba(232,199,106,0.25)"
        self._bg_c, self._border_c = bg, border
        self.setStyleSheet(f"""
            QFrame {{
                background: {bg};
                border: 1px solid {border};
                border-radius: 8px;
            }}
        """)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 8, 8)
        layout.setSpacing(8)

        icon = QLabel(_NOTIF_TYPE_ICONS.get(self._type, "•"))
        icon.setFont(QFont("DM Sans", 12))
        icon.setFixedWidth(20)
        icon.setStyleSheet("background: transparent; border: none;")
        layout.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        text_col.setContentsMargins(0, 0, 0, 0)

        title_lbl = QLabel(notif["title"])
        title_lbl.setFont(QFont("DM Sans", 10, QFont.Weight.DemiBold))
        title_lbl.setStyleSheet(f"color: {COLORS['text']}; background: transparent; border: none;")
        title_lbl.setWordWrap(True)
        text_col.addWidget(title_lbl)

        msg_lbl = QLabel(notif["message"] or "")
        msg_lbl.setFont(QFont("DM Sans", 9))
        msg_lbl.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent; border: none;")
        msg_lbl.setWordWrap(True)
        text_col.addWidget(msg_lbl)

        time_lbl = QLabel(_relative_time(notif["created_at"]))
        time_lbl.setFont(QFont("DM Mono", 8))
        time_lbl.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent; border: none;")
        text_col.addWidget(time_lbl)

        layout.addLayout(text_col, 1)

        dismiss_btn = QPushButton("✕")
        dismiss_btn.setFixedSize(20, 20)
        dismiss_btn.setFont(QFont("DM Sans", 9))
        dismiss_btn.setToolTip("Dismiss")
        dismiss_btn.setStyleSheet(f"""
            QPushButton {{ background: transparent; border: none; color: {COLORS['text_muted']}; }}
            QPushButton:hover {{ color: {COLORS['danger']}; }}
        """)
        dismiss_btn.clicked.connect(lambda: self.dismissed.emit(self._id))
        layout.addWidget(dismiss_btn, 0, Qt.AlignmentFlag.AlignTop)

    def set_selected(self, selected: bool):
        border = COLORS["accent"] if selected else self._border_c
        bg = "rgba(232,199,106,0.16)" if selected else self._bg_c
        width = 2 if selected else 1
        self.setStyleSheet(
            "QFrame { background: %s; border: %dpx solid %s; border-radius: 8px; }"
            % (bg, width, border))

    def activate(self):
        self.clicked_row.emit(self._type, self._game_id)

    def dismiss(self):
        self.dismissed.emit(self._id)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked_row.emit(self._type, self._game_id)
        super().mousePressEvent(event)


class NotificationPanel(QWidget):
    """
    Dropdown panel shown below the bell icon. A frameless Popup window so it
    closes automatically when the user clicks anywhere outside it (Qt's
    built-in behavior for Qt.WindowType.Popup — no manual focus-out handling
    needed).

    notification_clicked(type, game_id): re-emitted upward so LibraryView
    can dispatch navigation per type (see LibraryView._on_notification_clicked).
    state_changed: emitted after anything that could change the unread count
    (open/read, dismiss, clear all) so the bell badge can be refreshed.
    """
    notification_clicked = pyqtSignal(str, object)
    state_changed         = pyqtSignal()

    PANEL_WIDTH = 440
    PANEL_MAX_HEIGHT = 600      # taller lists scroll

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setFixedWidth(self.PANEL_WIDTH)
        from ui import scaling
        scaling.mark_area(self, "notifications")   # Settings → Interface Scale
        self.setStyleSheet(f"""
            QWidget {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 10px;
            }}
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QWidget()
        scope_transparent(header, border=True)
        h_l = QHBoxLayout(header)
        h_l.setContentsMargins(14, 10, 10, 10)
        h_l.setSpacing(8)

        title = QLabel("Notifications")
        title.setFont(QFont("DM Sans", 12, QFont.Weight.DemiBold))
        title.setStyleSheet(f"color: {COLORS['text']}; background: transparent; border: none;")
        h_l.addWidget(title)
        h_l.addStretch()

        clear_btn = QPushButton("Clear all")
        clear_btn.setFont(QFont("DM Sans", 9))
        clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_btn.setStyleSheet(f"""
            QPushButton {{ background: transparent; border: none; color: {COLORS['text_muted']}; padding: 2px 4px; }}
            QPushButton:hover {{ color: {COLORS['danger']}; }}
        """)
        clear_btn.clicked.connect(self._on_clear_all)
        h_l.addWidget(clear_btn)
        layout.addWidget(header)
        self._header = header

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background: {COLORS['border']}; border: none;")
        layout.addWidget(sep)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.list_body = QWidget()
        scope_transparent(self.list_body)
        self.list_layout = QVBoxLayout(self.list_body)
        self.list_layout.setContentsMargins(6, 6, 6, 6)
        self.list_layout.setSpacing(4)
        self.list_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(self.list_body)
        layout.addWidget(self.scroll)

    def refresh(self):
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        notifs = db.get_notifications()
        if not notifs:
            empty = QLabel("No notifications")
            empty.setFont(QFont("DM Sans", 10))
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet(
                f"color: {COLORS['text_muted']}; background: transparent; "
                "border: none; padding: 24px 0;")
            self.list_layout.addWidget(empty)
            self._fit_height()
            return

        for n in notifs:
            row = _NotificationRow(n)
            row.dismissed.connect(self._on_dismiss)
            row.clicked_row.connect(self._on_row_clicked)
            self.list_layout.addWidget(row)
        self._fit_height()

    def _fit_height(self):
        """Size the panel to its rows (measured at the real width, so wrapped
        messages count in full), up to PANEL_MAX_HEIGHT; longer lists scroll.
        Runs after every refresh — the popup is sized before showEvent fills
        it, so without this it kept the empty list's height. Rows are summed
        one by one because the list's layout hasn't recalculated yet here."""
        m = self.list_layout.contentsMargins()

        def list_height(width: int) -> int:
            inner = width - m.left() - m.right()
            ws = [self.list_layout.itemAt(i).widget()
                  for i in range(self.list_layout.count())]
            ws = [w for w in ws if w is not None]
            hs = [(w.heightForWidth(inner) if w.hasHeightForWidth() else -1)
                  for w in ws]
            hs = [h if h > 0 else w.sizeHint().height() for h, w in zip(hs, ws)]
            return (sum(hs) + self.list_layout.spacing() * max(0, len(hs) - 1)
                    + m.top() + m.bottom())

        from ui import scaling
        k = scaling.factor("scale_notifications_text")
        panel_w = round(self.PANEL_WIDTH * k)
        max_h = round(self.PANEL_MAX_HEIGHT * k)
        self.setFixedWidth(panel_w)
        body_w = panel_w - 2                                 # panel border
        header_h = self._header.sizeHint().height() + 1      # + separator
        list_h = list_height(body_w)
        if header_h + list_h + 2 > max_h:
            # a vertical scrollbar will take width — measure without it
            list_h = list_height(body_w - self.scroll.verticalScrollBar().sizeHint().width())
        self.setFixedHeight(min(max_h, header_h + list_h + 2))

    def showEvent(self, event):
        super().showEvent(event)
        # Build the list reflecting the CURRENT read/unread state first, so
        # anything unread is visibly highlighted the moment the user opens
        # the panel — then mark everything read so the badge clears and a
        # future re-open shows these as already-seen.
        self._nav_sel = -1
        self.refresh()
        db.mark_all_read()
        self.state_changed.emit()

    def _rows(self) -> list:
        out = []
        for i in range(self.list_layout.count()):
            w = self.list_layout.itemAt(i).widget()
            if isinstance(w, _NotificationRow):
                out.append(w)
        return out

    def nav_select(self, index: int):
        rows = self._rows()
        if not rows:
            self._nav_sel = -1
            return
        self._nav_sel = max(0, min(index, len(rows) - 1))
        for i, r in enumerate(rows):
            r.set_selected(i == self._nav_sel)
        self.scroll.ensureWidgetVisible(rows[self._nav_sel])

    def keyPressEvent(self, event):
        key = event.key()
        rows = self._rows()
        sel = getattr(self, "_nav_sel", -1)
        if key == Qt.Key.Key_Down:
            self.nav_select(sel + 1)
        elif key == Qt.Key.Key_Up:
            self.nav_select(max(0, sel - 1))
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if 0 <= sel < len(rows):
                rows[sel].activate()
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_Delete):
            if 0 <= sel < len(rows):
                rows[sel].dismiss()
                self.nav_select(sel)
        elif key in (Qt.Key.Key_Escape, Qt.Key.Key_Left):
            self.hide()
        else:
            super().keyPressEvent(event)

    def _on_dismiss(self, notif_id: int):
        # AppImage Self-Update Check: dismissing an app_update notification
        # skips that version's notification on future launch checks (manual
        # checks in Settings → About are unaffected — see update_check.py).
        notif = db.get_notification_by_id(notif_id)
        if notif and notif["type"] == "app_update":
            import update_check
            version = update_check.extract_version_from_title(notif["title"])
            if version:
                db.set_setting("skipped_app_version", version)
        db.dismiss_notification(notif_id)
        self.refresh()
        self.state_changed.emit()

    def _on_clear_all(self):
        db.clear_all_notifications()
        self.refresh()
        self.state_changed.emit()

    def _on_row_clicked(self, type_: str, game_id):
        self.notification_clicked.emit(type_, game_id)
        self.hide()
