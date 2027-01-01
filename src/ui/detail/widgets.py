"""ui.detail.widgets — small Game Detail page widgets and formatting helpers
(split from game_detail.py, code unchanged)."""
from core.utils import utcnow as _utcnow
from ui.widgets import scope_transparent
from PyQt6.QtWidgets import (QSizePolicy,
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFrame
)
from PyQt6.QtCore import (
    Qt, pyqtSignal
)
from PyQt6.QtGui import (
    QFont
)
from ui.style import COLORS, tooltip_css


class _TagChip(QFrame):
    """One removable pill-shaped tag chip on the game detail page's Tags
    card. Purely a display widget — GameDetailView owns the actual
    add/remove DB calls (see _on_tag_remove_clicked)."""
    filtered = pyqtSignal(int)
    remove_clicked = pyqtSignal(int)   # tag_id

    def __init__(self, tag_id: int, name: str, parent=None):
        super().__init__(parent)
        self.tag_id = tag_id
        self.setStyleSheet("""
            QFrame {
                background: rgba(232,199,106,0.10);
                border: 1px solid rgba(232,199,106,0.3);
                border-radius: 12px;
            }
        """)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 3, 6, 3)
        layout.setSpacing(6)

        name_lbl = QPushButton(name.replace("&", "&&"))
        name_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        name_lbl.clicked.connect(lambda: self.filtered.emit(tag_id))
        name_lbl.setFont(QFont("DM Sans", 10))
        name_lbl.setStyleSheet(f"color: {COLORS['accent']}; background: transparent; border: none;")
        layout.addWidget(name_lbl)

        remove_btn = QPushButton("✕")
        remove_btn.setFixedSize(16, 16)
        remove_btn.setFont(QFont("DM Sans", 8))
        remove_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        remove_btn.setToolTip("Manage this tag")
        remove_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; border: none;
                color: {COLORS['accent']}; padding: 0;
            }}
            QPushButton:hover {{ color: {COLORS['danger']}; }}
        """)
        remove_btn.clicked.connect(lambda: self.remove_clicked.emit(self.tag_id))
        layout.addWidget(remove_btn)


def _format_version_dict(v: dict, platform: str = "pc") -> str:
    """A version dict (db.get_nas_version() / get_installed_version() shape)
    for display: "v1.6.23508 · Build 28572959" (Switch: "Update v1966080"),
    a date version, or "Unknown" — never a blank row."""
    from ui.tracking.version_edit_dialog import format_version
    return format_version(v, platform)


def _parse_wine_bin(launch_cmd: str) -> str:
    """
    Extract the Wine or Proton binary name from a launch command string.

    Thin wrapper around installer.parse_wine_bin_from_cmd() — that copy is
    the single source of truth (it also has to stay in sync with
    launch_options.py's list of command wrappers, e.g. "gamemoderun", that
    can precede the real env/wine/proton invocation). Kept as a
    module-level function here rather than inlined at call sites purely so
    existing call sites in this file don't need to change.

    This value is passed to PlaytimeWatcher so it can choose the correct
    wait strategy (proc.wait() for Proton, wineserver --wait for Wine), and
    to _maybe_snapshot_before_launch() so Save Backup snapshots/diffs the
    correct directory (pfx/drive_c for Proton vs. drive_c for plain Wine).
    Never hardcode "wine" here — the binary changes based on what was
    configured at install time.
    """
    from install import installer as install_mod
    return install_mod.parse_wine_bin_from_cmd(launch_cmd)


def _hex_rgba(color: str, alpha: float) -> str:
    """'#rrggbb' -> 'rgba(r, g, b, alpha)' (anything else is returned as-is)."""
    c = color.lstrip("#")
    if color.startswith("#") and len(c) == 6:
        return f"rgba({int(c[0:2], 16)}, {int(c[2:4], 16)}, {int(c[4:6], 16)}, {alpha})"
    return color


def _install_tag_label(tag: str) -> tuple[str, str, str]:
    """Returns (display_label, color, bg_color) for an install tag."""
    return {
        "installer": ("Installer",  "#5b8dee", "rgba(91,141,238,0.10)"),
        "portable":  ("Portable",   "#e8c76a", "rgba(232,199,106,0.10)"),
        "iso":       ("ISO",        "#b55be8", "rgba(181,91,232,0.10)"),
        "emulator":  ("Emulated",   "#4ade80", "rgba(74,222,128,0.10)"),
    }.get(tag or "", ("Unknown", "#6b7280", "rgba(107,114,128,0.10)"))


class _WrapLabel(QLabel):
    """A word-wrapping QLabel that asks for the height its wrapped text
    needs. A plain one in a QHBoxLayout keeps a one-line height, so a value
    that wraps ("Platinum  (153 reports)" on a narrow card) spills above and
    below the row and gets cut off."""

    def resizeEvent(self, e):
        super().resizeEvent(e)
        need = self.heightForWidth(self.width())
        if need > 0 and need != self.minimumHeight():
            self.setMinimumHeight(need)


class _InfoRow(QWidget):
    def __init__(self, label: str, value: str, mono: bool = False,
                warn: bool = False, highlight: bool = False, parent=None):
        super().__init__(parent)
        # Single outer layout to avoid double-parenting issues
        outer = QVBoxLayout(self)
        outer.setSpacing(0)
        outer.setContentsMargins(0, 0, 0, 0)

        content = QWidget()
        scope_transparent(content)
        row = QHBoxLayout(content)
        row.setContentsMargins(0, 6, 0, 6)
        row.setSpacing(8)

        lbl = QLabel(label)
        lbl.setFont(QFont("DM Sans", 11))
        lbl.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
        # At least 95px so short labels line up; longer ones ("Installed
        # Build") grow to fit instead of being cut off.
        lbl.setMinimumWidth(95)
        lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)

        val = _WrapLabel(value)
        val.setFont(QFont("DM Mono" if mono else "DM Sans", 10 if mono else 11))
        if warn:
            val.setStyleSheet(
                f"color: {COLORS['danger']}; font-weight: 500; background: transparent;")
        elif highlight:
            val.setStyleSheet(
                f"color: {COLORS['accent']}; font-weight: 600; background: transparent;")
        else:
            val.setStyleSheet(
                f"color: {COLORS['accent2']}; background: transparent;" if mono
                else f"color: {COLORS['text']}; font-weight: 500; background: transparent;"
            )
        val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        val.setWordWrap(True)

        row.addWidget(lbl)
        row.addWidget(val, 1)
        outer.addWidget(content)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background: {COLORS['border']}; border: none;")
        outer.addWidget(sep)


HV_RED = "#f87171"


def hv_badge_html() -> str:
    """The red "HV" after a version: the tracker page flags HYPERVISOR."""
    return (f'&nbsp;&nbsp;<span style="color:{HV_RED}; font-weight:700;">HV</span>')


class _LinkRow(QWidget):
    """Info card row whose value is rich text with links that open in the
    browser (wishlist tracker rows: "NEW  v1.0.3 · Site A"), wrapping when
    narrow, with an optional small note under it ("checked 3 days ago")."""

    def __init__(self, label: str, html_value: str, note: str = "", parent=None):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setSpacing(0)
        outer.setContentsMargins(0, 0, 0, 0)
        content = QWidget()
        scope_transparent(content)
        row = QHBoxLayout(content)
        row.setContentsMargins(0, 6, 0, 4 if note else 6)
        row.setSpacing(8)
        lbl = QLabel(label)
        lbl.setFont(QFont("DM Sans", 11))
        lbl.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
        lbl.setMinimumWidth(95)
        lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        row.addWidget(lbl)
        col = QVBoxLayout()
        col.setSpacing(1)
        col.setContentsMargins(0, 0, 0, 0)
        val = _WrapLabel(html_value)
        val.setTextFormat(Qt.TextFormat.RichText)
        val.setOpenExternalLinks(True)
        val.setFont(QFont("DM Mono", 10))
        val.setStyleSheet(f"color: {COLORS['text']}; background: transparent;")
        val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        val.setWordWrap(True)
        col.addWidget(val)
        self.value_label = val
        if note:
            n = QLabel(note)
            n.setFont(QFont("DM Mono", 8))
            n.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
            n.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            col.addWidget(n)
        row.addLayout(col, 1)
        outer.addWidget(content)
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background: {COLORS['border']}; border: none;")
        outer.addWidget(sep)


class _VersionRow(QWidget):
    """
    Info card row for "Latest (v)" and "Latest (build)" version data.
    Shows the version value (or "Unknown") with a small staleness note.
    When a source URL is known, the value is rendered as a clickable link.
    """
    def __init__(self, label: str, value: str,
                 source_url: str = None, checked_at: str = None,
                 parent=None, hypervisor: bool = False):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setSpacing(0)
        outer.setContentsMargins(0, 0, 0, 0)

        content = QWidget()
        scope_transparent(content)
        row = QHBoxLayout(content)
        row.setContentsMargins(0, 6, 0, 4)
        row.setSpacing(8)

        lbl = QLabel(label)
        lbl.setFont(QFont("DM Sans", 11))
        lbl.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
        lbl.setMinimumWidth(95)
        lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        row.addWidget(lbl)

        val_col = QVBoxLayout()
        val_col.setSpacing(1)
        val_col.setContentsMargins(0, 0, 0, 0)

        is_unknown = (value == "Unknown" or not value)
        val_color  = COLORS["text_muted"] if is_unknown else COLORS["text"]

        hv = hv_badge_html() if (hypervisor and not is_unknown) else ""
        if source_url and not is_unknown:
            # Clickable link
            val_lbl = QLabel(
                f'<a href="{source_url}" style="color:{COLORS["accent2"]};'
                f' text-decoration:underline;">{value}</a>{hv}'
            )
            val_lbl.setOpenExternalLinks(True)
            if hv:
                val_lbl.setToolTip("The tracker page says this release needs HYPERVISOR privileges")
        elif hv:
            val_lbl = QLabel(f'<span style="color:{val_color}; font-weight:500;">{value}</span>{hv}')
            val_lbl.setStyleSheet("QLabel { background: transparent; }" + tooltip_css())
            val_lbl.setToolTip("The tracker page says this release needs HYPERVISOR privileges")
        else:
            val_lbl = QLabel(value)
            val_lbl.setStyleSheet(
                f"color: {val_color}; font-weight: 500; background: transparent;")

        val_lbl.setFont(QFont("DM Mono", 10))
        val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        val_col.addWidget(val_lbl)

        # Staleness note
        if checked_at and not is_unknown:
            import datetime
            try:
                dt = datetime.datetime.fromisoformat(
                    str(checked_at).replace("T", " ")[:19])
                delta = (_utcnow() - dt).days
                if delta == 0:
                    age = "checked today"
                elif delta == 1:
                    age = "checked 1 day ago"
                else:
                    age = f"checked {delta} days ago"
                age_lbl = QLabel(age)
                age_lbl.setFont(QFont("DM Mono", 8))
                age_lbl.setStyleSheet(
                    f"color: {COLORS['text_muted']}; background: transparent;")
                age_lbl.setAlignment(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                val_col.addWidget(age_lbl)
            except (ValueError, TypeError):
                pass

        row.addLayout(val_col, 1)
        outer.addWidget(content)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background: {COLORS['border']}; border: none;")
        outer.addWidget(sep)


def checked_note(checked_at) -> str:
    """'checked today' / 'checked 1 day ago' / 'checked 3 days ago', or ''."""
    import datetime
    try:
        dt = datetime.datetime.fromisoformat(str(checked_at).replace("T", " ")[:19])
    except (TypeError, ValueError):
        return ""
    days = (_utcnow() - dt).days
    return ("checked today" if days <= 0 else
            "checked 1 day ago" if days == 1 else f"checked {days} days ago")


def tracker_entry_text(e: dict, platform: str = "pc") -> str:
    """What a tracker's page shows: "v1.0.3 · Build 15541", "?" when the
    game's page is there but doesn't say which version, or why there's
    nothing — "Not found", "Check failed", "Not checked yet"."""
    if e.get("dotted") or e.get("plain") or e.get("date"):
        return _format_version_dict(e, platform)
    if e.get("status") == "ok":
        return "?"
    return {"no_match": "Not found", "error": "Check failed"}.get(
        e.get("status"), "Not checked yet")


class _ChevronButton(QPushButton):
    """Small flat button with a drawn chevron: down when closed, up when
    open (drawn, not a font glyph, so it looks the same everywhere)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(22, 20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 4px; }"
            "QPushButton:hover { background: rgba(255,255,255,0.08); }")

    def paintEvent(self, e):
        super().paintEvent(e)
        from PyQt6.QtGui import QPainter, QPen, QColor
        from PyQt6.QtCore import QPointF
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(COLORS["text_muted"] if not self.underMouse() else COLORS["text"]))
        pen.setWidthF(1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        cx, cy, w, h = self.width() / 2, self.height() / 2, 4.0, 2.5
        if self.isChecked():
            p.drawPolyline([QPointF(cx - w, cy + h), QPointF(cx, cy - h), QPointF(cx + w, cy + h)])
        else:
            p.drawPolyline([QPointF(cx - w, cy - h), QPointF(cx, cy + h), QPointF(cx + w, cy - h)])
        p.end()


# Lists the user opened, by key — kept open when the same page reloads
# (a favorite toggle, a check finishing); every list starts closed.
_EXPANDED_TRACKERS: set = set()


class TrackerList(QWidget):
    """Info card row listing every tracker and the version its page shows,
    newest first. Only the newest shows until the chevron next to the label
    drops down the rest. entries: [{"text", "url", "hv", "note", "muted"}]
    in display order. new: a gold NEW before the top one (wishlist)."""

    def __init__(self, label: str, entries: list, key: str = "",
                 new: bool = False, parent=None):
        super().__init__(parent)
        self._key = key
        outer = QVBoxLayout(self)
        outer.setSpacing(0)
        outer.setContentsMargins(0, 0, 0, 0)

        top = QWidget()
        scope_transparent(top)
        row = QHBoxLayout(top)
        row.setContentsMargins(0, 6, 0, 4)
        row.setSpacing(4)
        lbl = QLabel(label)
        lbl.setFont(QFont("DM Sans", 11))
        lbl.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
        lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        row.addWidget(lbl, 0, Qt.AlignmentFlag.AlignTop)
        self.toggle_btn = None
        if len(entries) > 1:
            self.toggle_btn = _ChevronButton()
            row.addWidget(self.toggle_btn, 0, Qt.AlignmentFlag.AlignTop)
        row.addSpacing(4)
        first = entries[0] if entries else {"text": "Unknown", "muted": True}
        row.addLayout(self._value_col(first, new), 1)
        outer.addWidget(top)

        self.more = None
        if self.toggle_btn is not None:
            self.more = QWidget()
            scope_transparent(self.more)
            mv = QVBoxLayout(self.more)
            mv.setContentsMargins(0, 0, 0, 4)
            mv.setSpacing(0)
            for e in entries[1:]:
                r = QHBoxLayout()
                r.setContentsMargins(0, 3, 0, 3)
                r.addStretch()
                r.addLayout(self._value_col(e, False), 1)
                mv.addLayout(r)
            outer.addWidget(self.more)
            # visibility only once it's in this row (a parentless shown
            # widget becomes a window of its own)
            open_ = key in _EXPANDED_TRACKERS
            self.toggle_btn.setChecked(open_)
            self.more.setVisible(open_)
            self._set_tip()
            self.toggle_btn.toggled.connect(self._on_toggled)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background: {COLORS['border']}; border: none;")
        outer.addWidget(sep)

    def _set_tip(self):
        n = self.more.layout().count()
        self.toggle_btn.setToolTip(
            "Show only the newest" if self.toggle_btn.isChecked()
            else f"Show all trackers ({n} more)")

    def _on_toggled(self, on: bool):
        self.more.setVisible(on)
        if self._key:
            (_EXPANDED_TRACKERS.add if on else _EXPANDED_TRACKERS.discard)(self._key)
        self._set_tip()

    @staticmethod
    def _value_col(e: dict, new: bool) -> QVBoxLayout:
        import html
        col = QVBoxLayout()
        col.setSpacing(1)
        col.setContentsMargins(0, 0, 0, 0)
        text = html.escape(e.get("text") or "")
        if e.get("muted"):
            body = f'<span style="color:{COLORS["text_muted"]};">{text}</span>'
        elif e.get("url"):
            body = (f'<a href="{html.escape(e["url"], quote=True)}" style="color:{COLORS["accent2"]};'
                    f' text-decoration:underline;">{text}</a>')
        else:
            body = f'<span style="color:{COLORS["text"]};">{text}</span>'
        if e.get("hv"):
            body += hv_badge_html()
        if new:
            body = (f'<span style="color:{COLORS["accent"]}; font-weight:600;">NEW</span>'
                    f'&nbsp;&nbsp;{body}')
        val = _WrapLabel(body)
        val.setTextFormat(Qt.TextFormat.RichText)
        val.setOpenExternalLinks(True)
        val.setFont(QFont("DM Mono", 10))
        # scoped, plus the tooltip's own look: an unscoped "background:
        # transparent" would leave the hover tooltip with no fill
        val.setStyleSheet("QLabel { background: transparent; }" + tooltip_css())
        val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        val.setWordWrap(True)
        if e.get("hv"):
            val.setToolTip("The tracker page says this release needs HYPERVISOR privileges")
        elif e.get("tip"):
            val.setToolTip(e["tip"])
        col.addWidget(val)
        if e.get("note"):
            n = QLabel(e["note"])
            n.setFont(QFont("DM Mono", 8))
            n.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
            n.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            col.addWidget(n)
        return col
