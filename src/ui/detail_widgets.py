"""ui.detail_widgets — small Game Detail page widgets and formatting helpers
(split from game_detail.py, code unchanged)."""
from utils import utcnow as _utcnow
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
from ui.style import COLORS


class _TagChip(QFrame):
    """One removable pill-shaped tag chip on the game detail page's Tags
    card. Purely a display widget — GameDetailView owns the actual
    add/remove DB calls (see _on_tag_remove_clicked)."""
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

        name_lbl = QLabel(name)
        name_lbl.setFont(QFont("DM Sans", 10))
        name_lbl.setStyleSheet(f"color: {COLORS['accent']}; background: transparent; border: none;")
        layout.addWidget(name_lbl)

        remove_btn = QPushButton("✕")
        remove_btn.setFixedSize(16, 16)
        remove_btn.setFont(QFont("DM Sans", 8))
        remove_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        remove_btn.setToolTip("Remove tag")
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
    from ui.version_edit_dialog import format_version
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
    import installer as install_mod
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
            val_lbl.setStyleSheet("background: transparent;")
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
