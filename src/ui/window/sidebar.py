"""ui.window.sidebar — the main window's left sidebar (filters, categories, collections,
tags, completion status) (split from main_window.py, code unchanged)."""
from typing import Optional
from PyQt6.QtWidgets import (
    QWidget, QHBoxLayout, QVBoxLayout, QLabel,
    QPushButton, QFrame, QLineEdit, QScrollArea
)
import math
from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QPoint, QPointF, QRectF
from PyQt6.QtGui import QFont, QColor, QPainter, QPainterPath, QPen, QPolygonF
import db
from ui.library.filter import COMPLETION_FILTER_OPTIONS
from ui.style import COLORS, menu_style, preselect_first_action
from ui.window.widgets import PlayingIndicator


# ── Sidebar ───────────────────────────────────────────────────────────────────

# Sidebar palette: a touch lighter than text_dim/text_muted so labels and
# counts pass 4.5:1 contrast on the sidebar background.
_SB_LABEL = "#c3c8d2"
_SB_MUTED = "#8b93a1"
_PILL_QSS = ("QLabel#sb_pill {{ background: {bg}; color: {fg}; border-radius: 9px;"
             " padding: 0px 7px; {extra} }}")


def _pill_style(kind: str) -> str:
    """Count pill: "" normal, "active" (row selected), "alert" (a count you
    act on — Updates Available)."""
    if kind == "active":
        return _PILL_QSS.format(bg="rgba(232,199,106,0.18)", fg=COLORS["accent"], extra="")
    if kind == "alert":
        return _PILL_QSS.format(bg=COLORS["accent"], fg=COLORS["bg"], extra="font-weight: 600;")
    return _PILL_QSS.format(bg="rgba(255,255,255,0.06)", fg=COLORS["text_dim"], extra="")


class _CountPill(QLabel):
    def __init__(self, parent=None):
        super().__init__("", parent)
        self.setObjectName("sb_pill")
        self.setFont(QFont("DM Mono", 8))
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedHeight(18)
        self.setMinimumWidth(28)

    def set_count(self, count: int, kind: str = ""):
        self.setVisible(bool(count))
        self.setText(f"{count:,}" if count else "")
        self.setStyleSheet(_pill_style(kind))

    def set_text_pill(self, text: str):
        """A word pill ("1 new") in the gold alert style."""
        self.setVisible(True)
        self.setText(text)
        self.setStyleSheet(_pill_style("alert"))


class _SidebarIcon(QWidget):
    """Line icon for a Library entry, drawn with QPainter (no emoji font
    needed) on a 24-unit grid, like the notification bell."""

    def __init__(self, name: str, parent=None):
        super().__init__(parent)
        self._name = name
        self._color = QColor(_SB_MUTED)
        self.setFixedSize(16, 16)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_color(self, color: str):
        self._color = QColor(color)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(self.width() / 24, self.height() / 24)
        pen = QPen(self._color, 1.9)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        n = self._name
        P = QPointF
        if n == "all":
            for x, y in ((3, 3), (14, 3), (3, 14), (14, 14)):
                p.drawRoundedRect(QRectF(x, y, 7, 7), 1.2, 1.2)
        elif n in ("installed", "uninstalled"):
            p.drawLine(P(12, 3), P(12, 15))
            p.drawPolyline(QPolygonF([P(7, 10), P(12, 15), P(17, 10)]))
            p.drawLine(P(4, 20.5), P(20, 20.5))
            if n == "uninstalled":
                p.drawLine(P(3.5, 3.5), P(20.5, 20.5))
        elif n == "favorites":
            pts = []
            for i in range(10):
                r = 9.5 if i % 2 == 0 else 4.2
                a = math.radians(-90 + i * 36)
                pts.append(P(12 + r * math.cos(a), 12.6 + r * math.sin(a)))
            p.drawPolygon(QPolygonF(pts))
        elif n == "recent":
            p.drawEllipse(QRectF(3, 3, 18, 18))
            p.drawPolyline(QPolygonF([P(12, 7), P(12, 12), P(15.5, 14)]))
        elif n == "updates":
            p.drawLine(P(12, 20), P(12, 4.5))
            p.drawPolyline(QPolygonF([P(5, 11.5), P(12, 4.5), P(19, 11.5)]))
        elif n == "hidden":
            eye = QPainterPath()
            eye.moveTo(2.5, 12)
            eye.cubicTo(6, 5.5, 18, 5.5, 21.5, 12)
            eye.cubicTo(18, 18.5, 6, 18.5, 2.5, 12)
            p.drawPath(eye)
            p.drawEllipse(QRectF(9.5, 9.5, 5, 5))
            p.drawLine(P(3.5, 3.5), P(20.5, 20.5))
        elif n == "missing":
            tri = QPainterPath()
            tri.moveTo(12, 3.5)
            tri.lineTo(21.5, 20)
            tri.lineTo(2.5, 20)
            tri.closeSubpath()
            p.drawPath(tri)
            p.drawLine(P(12, 9.5), P(12, 14))
            p.drawPoint(P(12, 17))
        elif n == "wishlist":
            heart = QPainterPath()
            heart.moveTo(12, 20.5)
            heart.cubicTo(5, 15.5, 2.5, 11.5, 2.5, 8.5)
            heart.cubicTo(2.5, 5.5, 4.8, 3.5, 7.5, 3.5)
            heart.cubicTo(9.5, 3.5, 11, 4.6, 12, 6.3)
            heart.cubicTo(13, 4.6, 14.5, 3.5, 16.5, 3.5)
            heart.cubicTo(19.2, 3.5, 21.5, 5.5, 21.5, 8.5)
            heart.cubicTo(21.5, 11.5, 19, 15.5, 12, 20.5)
            p.drawPath(heart)
        p.end()


class SidebarItem(QWidget):
    """One single-select sidebar row: optional line icon, label, count pill.
    Styles are scoped to this row's own id (#sb_item) — an unscoped
    "QWidget { … }" rule here used to cascade into the label and count,
    each drawing its own rounded border (the stray ")" marks)."""
    clicked = pyqtSignal(str)  # emits the filter key

    # A count on these rows is something to act on: gold pill when > 0
    ALERT_KEYS = frozenset({"updates", "missing"})

    def __init__(self, label: str, key: str, count: int = 0, parent=None,
                 icon: Optional[str] = None):
        super().__init__(parent)
        self.key     = key
        self._active = False
        self._focused = False   # Controller Support focus ring
        self._hover = False
        self._count = count
        self.setObjectName("sb_item")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(30)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 0, 8, 0)
        layout.setSpacing(8)

        self.icon_w = _SidebarIcon(icon) if icon else None
        if self.icon_w:
            layout.addWidget(self.icon_w)

        self.label_w = QLabel(label)
        self.label_w.setFont(QFont("DM Sans", 10))

        self.count_w = _CountPill()

        layout.addWidget(self.label_w, 1)
        layout.addWidget(self.count_w)

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._update_style()

    @property
    def active(self):
        return self._active

    @active.setter
    def active(self, val: bool):
        self._active = val
        self._update_style()

    def set_focused(self, focused: bool):
        """Controller Support — 2px accent focus ring on this row only."""
        if self._focused == focused:
            return
        self._focused = focused
        self._update_style()

    def _pill_kind(self) -> str:
        if self.key in self.ALERT_KEYS and self._count:
            return "alert"
        return "active" if self._active else ""

    def _update_style(self):
        if self._active:
            bg = "rgba(232,199,106,0.09)"
        elif self._hover:
            bg = "rgba(255,255,255,0.04)"
        else:
            bg = "transparent"
        border = (f"border: 2px solid {COLORS['accent']};" if self._focused
                  else "border: 2px solid transparent;")
        self.setStyleSheet(f"#sb_item {{ background: {bg}; border-radius: 6px; {border} }}")
        fg = COLORS["accent"] if self._active else _SB_LABEL
        self.label_w.setStyleSheet(f"color: {fg}; background: transparent;")
        if self.icon_w:
            self.icon_w.set_color(COLORS["accent"] if self._active else _SB_MUTED)
        self._show_pill()

    def update_count(self, count: int, text: str = ""):
        """text: shown in a gold pill instead of the count ("1 new")."""
        self._count = count
        self._pill_text = text
        self._show_pill()

    def _show_pill(self):
        text = getattr(self, "_pill_text", "")
        if text:
            self.count_w.set_text_pill(text)
        else:
            self.count_w.set_count(self._count, self._pill_kind())

    def enterEvent(self, event):
        self._hover = True
        self._update_style()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self._update_style()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.key)


class TagChipItem(QWidget):
    """One toggleable tag row in the sidebar's Tags group — unlike
    SidebarItem (single-select Library/Category filters), any number of
    these can be active at once (Group C, AND logic — see Tags spec).
    Same look as SidebarItem: scoped row style and a count pill."""
    toggled = pyqtSignal(int, bool)   # tag_id, now_active

    def __init__(self, tag_id: int, name: str, count: int, parent=None):
        super().__init__(parent)
        self.tag_id = tag_id
        self._active = False
        self._focused = False   # Controller Support focus ring
        self._count = count
        self.setObjectName("tag_chip_item")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(28)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 0, 8, 0)
        layout.setSpacing(8)
        self.label_w = QLabel(name)
        self.label_w.setFont(QFont("DM Sans", 10))
        self.count_w = _CountPill()
        layout.addWidget(self.label_w, 1)
        layout.addWidget(self.count_w)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._update_style()

    def _update_style(self):
        bg = "rgba(232,199,106,0.09)" if self._active else "transparent"
        border = (f"border: 2px solid {COLORS['accent']};" if self._focused
                  else "border: 2px solid transparent;")
        self.setStyleSheet(f"#tag_chip_item {{ background: {bg}; border-radius: 6px; {border} }}")
        fg = COLORS["accent"] if self._active else _SB_LABEL
        self.label_w.setStyleSheet(f"color: {fg}; background: transparent;")
        self.count_w.set_count(self._count, "active" if self._active else "")

    def set_active(self, val: bool):
        self._active = val
        self._update_style()

    def set_focused(self, focused: bool):
        if self._focused == focused:
            return
        self._focused = focused
        self._update_style()

    def toggle(self):
        self._active = not self._active
        self._update_style()
        self.toggled.emit(self.tag_id, self._active)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.toggle()


class CollapsibleSectionHeader(QWidget):
    """
    Clickable section header for a collapsible sidebar group (Collapsible
    Sidebar Groups feature). Shows a chevron (⌄ expanded / › collapsed) plus
    the group title. Purely a display + click-toggle widget — Sidebar owns
    the actual content-widget show/hide and settings persistence, since the
    same header shape is reused for every group (Library, Categories, Tags,
    Completion Status).
    """
    toggled = pyqtSignal(bool)   # now_collapsed

    def __init__(self, title: str, collapsed: bool = False, parent=None):
        super().__init__(parent)
        self._collapsed = collapsed
        self._focused = False   # Controller Support focus ring
        self.setObjectName("ctrl_header")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 6, 16, 4)
        layout.setSpacing(6)

        self.chevron = QLabel()
        self.chevron.setFixedWidth(12)
        self.chevron.setFont(QFont("DM Sans", 9))
        self.chevron.setStyleSheet(f"color: {_SB_MUTED}; background: transparent;")
        layout.addWidget(self.chevron)

        self.title_lbl = QLabel(title.upper())
        self.title_lbl.setFont(QFont("DM Mono", 8))
        self.title_lbl.setStyleSheet(
            f"color: {_SB_MUTED}; letter-spacing: 2px; background: transparent;")
        layout.addWidget(self.title_lbl, 1)

        self._update_chevron()

    def _update_chevron(self):
        self.chevron.setText("›" if self._collapsed else "⌄")

    def toggle(self):
        self._collapsed = not self._collapsed
        self._update_chevron()
        self.toggled.emit(self._collapsed)

    def set_focused(self, focused: bool):
        """Controller Support — ring so a gamepad user can land on a group
        header and expand/collapse it with A."""
        if self._focused == focused:
            return
        self._focused = focused
        self.setStyleSheet(
            f"#ctrl_header {{ border: 2px solid {COLORS['accent']}; border-radius: 6px; }}"
            if focused else "")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.toggle()
        super().mousePressEvent(event)


class Sidebar(QWidget):
    filter_changed = pyqtSignal(str)
    tag_filter_changed = pyqtSignal(object)   # frozenset[int]
    # Collapsible Sidebar Groups / Completion Status — emits the selected
    # completion value ("unplayed"/"in_progress"/"completed"/"abandoned")
    # or None for "All Statuses". Independent AND filter (Group D), same as
    # the header dropdown it replaces — never exclusive with Group A/B.
    completion_filter_changed = pyqtSignal(object)
    settings_requested = pyqtSignal()
    # Wishlist — own top-level page, not a Library filter (see
    # MainWindow._show_wishlist()). Deliberately a separate signal from
    # filter_changed rather than piggybacking on that string-key mechanism
    # — see _on_item_clicked() below for how the two stay mutually
    # exclusive in the highlighting.
    wishlist_requested = pyqtSignal()
    # Collections / Playlists
    collection_selected              = pyqtSignal(int, str)  # collection_id, name
    new_collection_requested         = pyqtSignal()
    collection_rename_requested      = pyqtSignal(int, str)  # collection_id, new_name
    collection_delete_requested      = pyqtSignal(int, str)  # collection_id, name
    collection_lock_toggle_requested = pyqtSignal(int)       # collection_id
    collection_move_requested        = pyqtSignal(int, int)  # collection_id, direction (-1/+1)

    # Group A (Library) row keys — used by _on_item_clicked() to tell a
    # Library click apart from a Category click without touching the
    # other group's highlighting. See Filter Composability: Group A and
    # Group B are independent single-select axes, not one shared radio group.
    _LIBRARY_GROUP_KEYS = frozenset(
        {"all", "installed", "uninstalled", "favorites", "recent", "updates",
         "missing", "hidden"})

    def __init__(self, parent=None):
        super().__init__(parent)
        # Settings → Appearance → Interface Scale: width and text/row size
        from ui import scaling
        scaling.register_sidebar(self, 220)
        scaling.mark_area(self, "sidebar")
        # The background cascades on purpose (children rely on it instead of
        # the app's darker QWidget background); the border must NOT — as a
        # selector-less rule it gave every label in the sidebar its own 1px
        # right border, the stray "|" before each count.
        self.setObjectName("sidebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            f"QWidget {{ background: {COLORS['surface']}; }}"
            f"#sidebar {{ border-right: 1px solid {COLORS['border']}; }}")

        # The groups (title … Completion Status) live in a scroll area so that
        # expanding Tags/Categories never squeezes the rows below their natural
        # height; the playing indicator and NAS/Settings footer stay pinned
        # below it (added to `outer`, not `layout`).
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._scroll = QScrollArea()
        self._scroll.setObjectName("sidebarScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("#sidebarScroll { background: transparent; border: none; }")
        self._scroll.viewport().setAutoFillBackground(False)
        body = QWidget()
        body.setObjectName("sidebarBody")
        body.setStyleSheet("#sidebarBody { background: transparent; border: none; }")
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 16, 0, 0)
        layout.setSpacing(0)
        self._scroll.setWidget(body)
        outer.addWidget(self._scroll, 1)

        # App title
        title_container = QWidget()
        title_layout = QHBoxLayout(title_container)
        title_layout.setContentsMargins(16, 0, 16, 16)
        self.title_label = QLabel("⬡  VAULTPLAY")
        self.title_label.setFont(QFont("Rajdhani", 16, QFont.Weight.Bold))
        self.title_label.setStyleSheet(f"color: {COLORS['accent']}; letter-spacing: 2px;")
        title_layout.addWidget(self.title_label)
        layout.addWidget(title_container)

        # Library section — Collapsible Sidebar Groups
        self.library_container = QWidget()
        self.library_layout = QVBoxLayout(self.library_container)
        self.library_layout.setContentsMargins(0, 0, 0, 0)
        self.library_layout.setSpacing(0)
        self.items: dict[str, SidebarItem] = {}
        self._add_item(self.library_layout, "All Games",       "all",         0)
        self._add_item(self.library_layout, "Installed",        "installed",   0)
        self._add_item(self.library_layout, "Not Installed",    "uninstalled", 0)
        self._add_item(self.library_layout, "Favorites",        "favorites",   0)
        self._add_item(self.library_layout, "Recently Added",   "recent",      0)
        self._add_item(self.library_layout, "Updates Available", "updates",  0)
        self.items["updates"].setToolTip(
            "Games where a version tracker shows a newer version than your NAS "
            "copy, or your NAS copy is newer than what's installed")
        self._add_item(self.library_layout, "Missing from NAS", "missing",     0)
        self.items["missing"].setToolTip(
            "Games whose file or folder wasn't found on the NAS in the last scan. "
            "Only shown while there are any.")
        self.items["missing"].parentWidget().hide()    # until a scan finds some
        self._add_item(self.library_layout, "Hidden",           "hidden",      0)
        self._add_collapsible_group(layout, "Library", "library", self.library_container)

        # Wishlist — own top-level page (not a Library filter), so it's a
        # single always-visible row rather than living inside the Library
        # collapsible group above. Reuses SidebarItem/the same self.items
        # highlighting bookkeeping every Library/Category/Collection row
        # already participates in — see _on_item_clicked()'s special case
        # for the "wishlist" key — so selecting it correctly un-highlights
        # whatever else was active, and navigating back to a Library filter
        # correctly un-highlights it in turn.
        self._add_item(layout, "Wishlist", "wishlist", 0)

        # Genre section — Collapsible Sidebar Groups
        self.genre_container = QWidget()
        self.genre_layout = QVBoxLayout(self.genre_container)
        self.genre_layout.setContentsMargins(0, 0, 0, 0)
        self.genre_layout.setSpacing(0)
        self._add_collapsible_group(layout, "Categories", "categories", self.genre_container)

        # Collections section — same static (non-collapsible) style as
        # Categories above. A truly collapsible group is spec'd but depends
        # on the not-yet-built Collapsible Sidebar Groups feature; this
        # mirrors Categories' existing non-collapsible section instead of
        # guessing at that feature's eventual shape.
        self.collections_label = self._add_section_label(layout, "Collections")
        self.collections_container = QWidget()
        self.collections_layout = QVBoxLayout(self.collections_container)
        self.collections_layout.setContentsMargins(0, 0, 0, 0)
        self.collections_layout.setSpacing(0)
        layout.addWidget(self.collections_container)

        new_collection_container = QWidget()
        nc_layout = QHBoxLayout(new_collection_container)
        nc_layout.setContentsMargins(16, 4, 16, 8)
        new_collection_btn = QPushButton("+ New Collection")
        new_collection_btn.setFont(QFont("DM Sans", 10))
        new_collection_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                border: 1px dashed rgba(255,255,255,0.15);
                border-radius: 6px;
                color: {COLORS['text_muted']};
                padding: 5px 8px;
                text-align: left;
            }}
            QPushButton:hover {{
                border-color: {COLORS['accent']};
                color: {COLORS['accent']};
            }}
        """)
        new_collection_btn.clicked.connect(self._on_new_collection_clicked)
        nc_layout.addWidget(new_collection_btn)
        layout.addWidget(new_collection_container)

        # Tags section — Group C filter (AND logic), wrapped as a
        # collapsible group (Collapsible Sidebar Groups). Search box lives
        # INSIDE the collapsible container along with the chip list, per
        # spec — collapsing the group hides the search box too, but its
        # typed text is preserved (just a QLineEdit under a hidden parent,
        # never destroyed) and restored on expand.
        self.tags_group_container = QWidget()
        tgc_layout = QVBoxLayout(self.tags_group_container)
        tgc_layout.setContentsMargins(0, 0, 0, 0)
        tgc_layout.setSpacing(0)

        self.tags_search = QLineEdit()
        self.tags_search.setPlaceholderText("Filter tags…")
        self.tags_search.setFont(QFont("DM Sans", 9))
        self.tags_search.textChanged.connect(self._on_tags_search_changed)
        tags_search_container = QWidget()
        tsc_l = QHBoxLayout(tags_search_container)
        tsc_l.setContentsMargins(16, 2, 16, 4)
        tsc_l.addWidget(self.tags_search)
        tgc_layout.addWidget(tags_search_container)

        self.tags_container = QWidget()
        self.tags_layout = QVBoxLayout(self.tags_container)
        self.tags_layout.setContentsMargins(0, 0, 0, 0)
        self.tags_layout.setSpacing(0)
        tgc_layout.addWidget(self.tags_container)

        self._tag_items: dict[int, TagChipItem] = {}
        self._active_tag_ids: set = set()

        self._add_collapsible_group(layout, "Tags", "tags", self.tags_group_container)

        # Completion Status section — Collapsible Sidebar Groups, resolved
        # 2026-08-28 as option (b): migrated into the sidebar as a real
        # group (replacing library_view.py's header dropdown), matching
        # this feature's original spec rather than leaving Completion
        # Status as a header-only control. Independent AND filter (Group D)
        # — clicking one of these never touches Group A/B/C selection.
        self.completion_container = QWidget()
        self.completion_layout = QVBoxLayout(self.completion_container)
        self.completion_layout.setContentsMargins(0, 0, 0, 0)
        self.completion_layout.setSpacing(0)
        self._completion_items: dict[str, tuple] = {}   # key -> (SidebarItem, value)
        self._active_completion_value = None
        for label, value in COMPLETION_FILTER_OPTIONS:
            key = f"status:{value or 'all'}"
            item = SidebarItem(label, key, 0)
            item.clicked.connect(self._on_completion_item_clicked)
            self._completion_items[key] = (item, value)
            container = QWidget()
            cl = QHBoxLayout(container)
            cl.setContentsMargins(8, 0, 8, 0)
            cl.addWidget(item)
            self.completion_layout.addWidget(container)
        # "All Statuses" active by default — matches the dropdown's old default.
        self._completion_items["status:all"][0].active = True
        self._add_collapsible_group(
            layout, "Completion Status", "completion", self.completion_container)

        layout.addStretch()

        # Currently Playing Indicator — always present in the layout, but
        # hidden (no reserved space beyond its own margins) unless a game
        # is running. See PlayingIndicator and MainWindow._set_currently_playing.
        self.playing_indicator = PlayingIndicator()
        pi_container = QWidget()
        pi_layout = QHBoxLayout(pi_container)
        pi_layout.setContentsMargins(8, 0, 8, 8)
        pi_layout.addWidget(self.playing_indicator)
        outer.addWidget(pi_container)

        # Status bar at bottom
        status_frame = QFrame()
        status_frame.setObjectName("sidebarStatus")
        status_frame.setStyleSheet(
            f"#sidebarStatus {{ border-top: 1px solid {COLORS['border']}; background: transparent; }}")
        status_layout = QVBoxLayout(status_frame)
        status_layout.setContentsMargins(16, 12, 16, 12)
        status_layout.setSpacing(4)

        self.nas_status = QLabel("● NAS: Not connected")
        self.nas_status.setFont(QFont("DM Mono", 9))
        self.nas_status.setStyleSheet(f"color: {COLORS['text_muted']}; border: none;")
        status_layout.addWidget(self.nas_status)

        settings_btn = QPushButton("⚙  Settings")
        settings_btn.setFont(QFont("DM Sans", 10))
        settings_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                border: 1px solid {COLORS['border']};
                border-radius: 6px;
                color: {COLORS['text_muted']};
                padding: 6px 10px;
                text-align: left;
            }}
            QPushButton:hover {{
                background: {COLORS['surface2']};
                color: {COLORS['text']};
            }}
        """)
        settings_btn.clicked.connect(self.settings_requested)
        status_layout.addWidget(settings_btn)

        outer.addWidget(status_frame)

        # Activate 'all' by default
        self.items["all"].active = True
        self._current = "all"

        # Controller Support — focused row is tracked by KEY (not widget),
        # since category/collection/tag rows are destroyed and rebuilt on
        # every refresh.
        self._ctrl_focus_key: Optional[str] = None
        self._ctrl_focus_visible: bool = False

    def clear_wishlist_highlight(self):
        """Deactivate the Wishlist row's highlight without touching any
        other row. Wishlist is a separate top-level page, not a Library/
        Category filter, so nothing else in this class's normal branches
        ever clears its `active` flag on its own — every path that
        navigates away from the Wishlist page needs to call this
        explicitly, or the row stays highlighted alongside whatever gets
        clicked next. Called from every non-wishlist branch of
        _on_item_clicked()/_on_collection_item_clicked() below, and from
        MainWindow._show_library() for the "← Back to Library" bar on the
        Wishlist page, which bypasses this class's click handlers
        entirely."""
        wishlist_item = self.items.get("wishlist")
        if wishlist_item is not None:
            wishlist_item.active = False

    def _add_collapsible_group(self, layout, title: str, setting_key: str,
                               content_widget: QWidget) -> CollapsibleSectionHeader:
        """
        Wrap content_widget in a collapsible group: a clickable chevron
        header above it. Collapse state is read from (and persisted to)
        settings key f"sidebar_{setting_key}_collapsed" — all groups start
        expanded ("false") by default, per Collapsible Sidebar Groups spec.
        """
        collapsed = db.get_setting(f"sidebar_{setting_key}_collapsed", "false") == "true"
        header = CollapsibleSectionHeader(title, collapsed=collapsed)

        def _on_toggle(now_collapsed: bool, key=setting_key, cw=content_widget):
            cw.setVisible(not now_collapsed)
            db.set_setting(f"sidebar_{key}_collapsed", "true" if now_collapsed else "false")

        header.toggled.connect(_on_toggle)
        layout.addWidget(header)
        layout.addWidget(content_widget)
        # Visibility only once it's in the sidebar: made visible while it has
        # no parent, a widget becomes a window of its own — at start-up that
        # was one small empty "VaultPlay" window per group on X11.
        content_widget.setVisible(not collapsed)
        return header

    def _add_section_label(self, layout, text):
        lbl = QLabel(text.upper())
        lbl.setFont(QFont("DM Mono", 8))
        lbl.setStyleSheet(f"color: {_SB_MUTED}; letter-spacing: 2px; padding: 4px 16px 4px 16px;")
        layout.addWidget(lbl)
        return lbl

    # Library entries get a line icon (SidebarItem draws it); other rows none.
    _ITEM_ICONS = frozenset({"all", "installed", "uninstalled", "favorites",
                             "recent", "updates", "missing", "hidden", "wishlist"})

    def _add_item(self, layout, label, key, count):
        item = SidebarItem(label, key, count,
                           icon=key if key in self._ITEM_ICONS else None)
        item.clicked.connect(self._on_item_clicked)
        self.items[key] = item
        container = QWidget()
        cl = QHBoxLayout(container)
        cl.setContentsMargins(8, 0, 8, 0)
        cl.addWidget(item)
        layout.addWidget(container)

    def _on_item_clicked(self, key: str):
        """
        Library (Group A) and Category/Collection (Group B) are independent
        single-select groups — clicking in one must never touch the other's
        highlighting or filter value, so e.g. "Installed" (Group A) and
        "PC" (Group B) can be active at the same time. Clicking an
        already-active item deselects it (Group A -> "All Games", Group B
        -> no category) — Category has no separate "All Categories" pill,
        so this toggle is the only way to clear it once picked.
        """
        if key == "wishlist":
            for k, item in self.items.items():
                item.active = (k == "wishlist")
            self._current = key
            self.wishlist_requested.emit()
            return

        # Any click outside the wishlist branch above is navigation AWAY
        # from the Wishlist page (even if Wishlist wasn't actually the
        # page showing) — always safe to clear, and this is the fix for
        # the Wishlist row staying highlighted after picking e.g. Hidden.
        self.clear_wishlist_highlight()

        was_active = bool(self.items.get(key) and self.items[key].active)

        if key.startswith("cat:"):
            new_key = "cat:" if was_active else key   # "cat:" (no folder) = clear category
            for k, item in self.items.items():
                if k.startswith("cat:") or k.startswith("coll:"):
                    item.active = (k == new_key)
        else:
            new_key = "all" if was_active else key
            for k, item in self.items.items():
                if k in self._LIBRARY_GROUP_KEYS:
                    item.active = (k == new_key)

        self._current = new_key
        self.filter_changed.emit(new_key)

    def update_counts(self, all_count, installed, uninstalled, cat_counts: dict,
                      favorites: int = 0, hidden: int = 0,
                      active_category: Optional[str] = None, updates: int = 0,
                      missing: int = 0):
        """
        cat_counts: {folder_name: (display_name, count)}
        active_category: the currently-selected Group B folder name (from
        LibraryView.get_filter_state().category), if any — category rows
        are destroyed and recreated below on every call, so without this
        the currently-active category would visually lose its highlight
        on every scan/metadata refresh even though the filter itself
        (which lives in LibraryView's FilterState, not here) stays applied.
        """
        self._schedule_ctrl_focus_apply()
        self.items["all"].update_count(all_count)
        self.items["installed"].update_count(installed)
        self.items["uninstalled"].update_count(uninstalled)

        # Update favorites/hidden counts if those items exist
        if "favorites" in self.items:
            self.items["favorites"].update_count(favorites)
        if "hidden" in self.items:
            self.items["hidden"].update_count(hidden)
        if "updates" in self.items:
            self.items["updates"].update_count(updates)
        if "missing" in self.items:
            # Only shown while something is missing; viewing it when the last
            # one is removed (or found again) drops back to All Games.
            item = self.items["missing"]
            item.update_count(missing)
            item.parentWidget().setVisible(missing > 0)
            if not missing and item.active:
                QTimer.singleShot(0, lambda: self._on_item_clicked("all"))

        # Rebuild category items
        self._clear_layout(self.genre_layout)
        # Remove old category keys
        for k in list(self.items.keys()):
            if k.startswith("cat:"):
                del self.items[k]

        for folder, (display, count) in cat_counts.items():
            key = f"cat:{folder}"
            item = SidebarItem(display, key, count)
            item.active = (folder == active_category)
            item.clicked.connect(self._on_item_clicked)
            self.items[key] = item
            container = QWidget()
            cl = QHBoxLayout(container)
            cl.setContentsMargins(8, 0, 8, 0)
            cl.addWidget(item)
            self.genre_layout.addWidget(container)

    @staticmethod
    def _clear_layout(layout):
        while layout.count():
            it = layout.takeAt(0)
            w = it.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def update_wishlist_count(self, count: int, new: int = 0):
        """Item count — or "N new" (gold) while wishlist games have fresh
        tracker hits, when that's switched on in Settings."""
        if "wishlist" in self.items:
            self.items["wishlist"].update_count(count, f"{new} new" if new else "")

    # ── Controller Support (gamepad navigation) ───────────────────────────
    # Focusable rows: SidebarItem (Library/Wishlist/Categories/Collections/
    # Completion), TagChipItem, and CollapsibleSectionHeader (so a collapsed
    # group can be expanded). Chain order = visual top-to-bottom; anything
    # hidden — a collapsed group's rows, tags filtered out by the tag
    # search box — is skipped automatically via isVisibleTo().

    @staticmethod
    def _ctrl_key_of(w) -> str:
        if isinstance(w, SidebarItem):
            return w.key
        if isinstance(w, TagChipItem):
            return f"tag:{w.tag_id}"
        return f"hdr:{w.title_lbl.text()}"

    def _ctrl_widgets(self) -> list:
        return self.findChildren((SidebarItem, TagChipItem, CollapsibleSectionHeader))

    def _ctrl_chain(self) -> list:
        seen, chain = set(), []
        rows = []
        for w in self._ctrl_widgets():
            if not w.isVisibleTo(self):
                continue
            rows.append((w.mapTo(self, QPoint(0, 0)).y(), w))
        rows.sort(key=lambda r: r[0])
        for _y, w in rows:
            k = self._ctrl_key_of(w)
            if k in seen:
                continue   # transient duplicate while a deleteLater()'d row lingers
            seen.add(k)
            chain.append(w)
        return chain

    def _schedule_ctrl_focus_apply(self):
        # Rows are rebuilt by update_counts/update_tags/update_collections —
        # re-apply the ring once the rebuild (and the deferred deletes) settle.
        QTimer.singleShot(0, self._apply_ctrl_focus)

    def _apply_ctrl_focus(self):
        widgets = self._ctrl_widgets()
        keys = {self._ctrl_key_of(w) for w in widgets}
        if self._ctrl_focus_key not in keys:
            self._ctrl_focus_key = None
        focused = None
        for w in widgets:
            is_focused = (self._ctrl_focus_visible
                          and self._ctrl_key_of(w) == self._ctrl_focus_key)
            w.set_focused(is_focused)
            if is_focused:
                focused = w
        if focused is not None:
            # Keep the controller-focused row on screen now that the sidebar scrolls.
            self._scroll.ensureWidgetVisible(focused, 0, 24)

    def controller_set_focus_visible(self, visible: bool):
        self._ctrl_focus_visible = visible
        self._apply_ctrl_focus()

    def controller_focus_default(self):
        """Give the sidebar controller focus: keep the previous row if it's
        still reachable, else the currently active filter row, else the top."""
        chain = self._ctrl_chain()
        if not chain:
            return
        keys = [self._ctrl_key_of(w) for w in chain]
        if self._ctrl_focus_key not in keys:
            self._ctrl_focus_key = self._current if self._current in keys else keys[0]
        self._ctrl_focus_visible = True
        self._apply_ctrl_focus()

    def controller_move(self, direction: str):
        if direction not in ("up", "down"):
            return
        chain = self._ctrl_chain()
        if not chain:
            return
        keys = [self._ctrl_key_of(w) for w in chain]
        if self._ctrl_focus_key not in keys:
            self.controller_focus_default()
            return
        i = keys.index(self._ctrl_focus_key) + (-1 if direction == "up" else 1)
        if not (0 <= i < len(keys)):
            return
        self._ctrl_focus_key = keys[i]
        self._apply_ctrl_focus()

    def controller_activate(self):
        for w in self._ctrl_chain():
            if self._ctrl_key_of(w) != self._ctrl_focus_key:
                continue
            if isinstance(w, SidebarItem):
                w.clicked.emit(w.key)      # same signal a mouse press emits
            else:
                w.toggle()                 # tag chip / group header
            return

    # ── Tags ──────────────────────────────────────────────────────────────

    def controller_context_menu(self) -> bool:
        key = self._ctrl_focus_key or ""
        if not key.startswith("coll:"):
            return False
        try:
            coll = db.get_collection(int(key[5:]))
        except (ValueError, TypeError):
            return False
        if not coll:
            return False
        w = self.items.get(key)
        pos = (w.mapToGlobal(QPoint(w.width() // 2, w.height() // 2))
               if w is not None else None)
        self._show_collection_menu(coll, pos, controller=True)
        return True

    def _on_tags_search_changed(self, text: str):
        from catalog.gamematch import search_matches
        q = text.strip()
        for tid, item in self._tag_items.items():
            # punctuation/accents/case ignored, like the library search
            item.parentWidget().setVisible(search_matches(q, item.label_w.text()) if q
                else tid in self._active_tag_ids or tid not in self._secondary_tags)

    def update_tags(self, tags: list):
        """tags: list of sqlite3.Row from db.get_all_tags() (id/name/usage_count)."""
        self._schedule_ctrl_focus_apply()
        self._clear_layout(self.tags_layout)
        self._tag_items.clear()

        if not tags:
            empty = QLabel("No tags yet")
            empty.setFont(QFont("DM Sans", 9))
            empty.setStyleSheet(f"color: {COLORS['text_muted']}; padding: 2px 16px;")
            self.tags_layout.addWidget(empty)
            return

        self._secondary_tags = set()
        hidden_sources = {source for key, source in (("tags_community","Community"), ("tags_rawg","RAWG"))
                          if db.get_setting(key, "true") != "true"}
        hide_rare = db.get_setting("tags_keywords", "false") != "true"
        if db.get_setting("tags_popular", "false") == "true":
            tags = sorted(tags, key=lambda t: -t["usage_count"])
        for tag in tags:
            raw = dict(tag)
            sources = set((raw.get("sources") or "").split(",")) - hidden_sources
            if hide_rare and raw["usage_count"] < 2:
                sources.discard("IGDB keywords")
            if not raw.get("personal") and (not sources or not raw["usage_count"]):
                self._secondary_tags.add(tag["id"])
            item = TagChipItem(tag["id"], tag["name"], tag["usage_count"])
            item.set_active(tag["id"] in self._active_tag_ids)
            item.toggled.connect(self._on_tag_toggled)
            container = QWidget()
            cl = QHBoxLayout(container)
            cl.setContentsMargins(8, 0, 8, 0)
            cl.addWidget(item)
            self.tags_layout.addWidget(container)
            self._tag_items[tag["id"]] = item
        self._on_tags_search_changed(self.tags_search.text())

    def _on_tag_toggled(self, tag_id: int, now_active: bool):
        if now_active:
            self._active_tag_ids.add(tag_id)
        else:
            self._active_tag_ids.discard(tag_id)
        self.tag_filter_changed.emit(frozenset(self._active_tag_ids))

    # ── Completion Status (Collapsible Sidebar Groups) ────────────────────

    def _on_completion_item_clicked(self, key: str):
        """
        Single-select within the Completion Status group only — deliberately
        does NOT touch self.items (Group A/B/B' selection), since completion
        status is an independent AND filter (Group D), same relationship the
        header dropdown it replaces always had.
        """
        entry = self._completion_items.get(key)
        if not entry:
            return
        value = entry[1]
        for item, _v in self._completion_items.values():
            item.active = (item is entry[0])
        self._active_completion_value = value
        self.completion_filter_changed.emit(value)

    # ── Collections / Playlists ──────────────────────────────────────────────

    def _on_new_collection_clicked(self):
        self.new_collection_requested.emit()

    def _on_collection_item_clicked(self, key: str, collection_id: int, name: str):
        """Mirrors _on_item_clicked()'s category branch — Collections and
        Categories share one mutually-exclusive Group B selection,
        independent of Library (Group A), which is left untouched here.
        Collection rows aren't wired through _on_item_clicked itself since
        they need to emit collection_selected (id + name), not a bare
        filter key string."""
        self.clear_wishlist_highlight()
        for k, item in self.items.items():
            if k.startswith("cat:") or k.startswith("coll:"):
                item.active = (k == key)
        self._current = key
        self.collection_selected.emit(collection_id, name)

    def update_collections(self, collections: list, active_collection_id=None):
        """
        collections: list of sqlite3.Row from db.get_collections(), each
        with .id/.name/.sort_order/.game_order_locked. Rebuilds the sidebar
        Collections section from scratch — cheap, small list, same
        rebuild-on-every-change approach the Categories section already uses.
        """
        self._schedule_ctrl_focus_apply()
        self._clear_layout(self.collections_layout)
        for k in list(self.items.keys()):
            if k.startswith("coll:"):
                del self.items[k]

        if not collections:
            empty = QLabel("No collections yet")
            empty.setFont(QFont("DM Sans", 9))
            empty.setStyleSheet(f"color: {COLORS['text_muted']}; padding: 2px 16px;")
            self.collections_layout.addWidget(empty)
            return

        for i, coll in enumerate(collections):
            row = self._build_collection_row(
                coll, i, len(collections),
                active=(coll["id"] == active_collection_id))
            self.collections_layout.addWidget(row)

    def _build_collection_row(self, coll, index: int, total: int, active: bool) -> QWidget:
        key = f"coll:{coll['id']}"
        count = db.get_collection_game_count(coll["id"])
        item = SidebarItem(("✦  " if coll["rules"] else "") + coll["name"], key, count)
        item.active = active
        item.clicked.connect(
            lambda _k, cid=coll["id"], name=coll["name"], key=key:
                self._on_collection_item_clicked(key, cid, name))
        self.items[key] = item

        container = QWidget()
        cl = QHBoxLayout(container)
        cl.setContentsMargins(8, 0, 8, 0)
        cl.setSpacing(2)
        cl.addWidget(item, 1)

        item.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        item.customContextMenuRequested.connect(
            lambda _pos, c=coll: self._show_collection_menu(c))

        return container

    def _show_collection_menu(self, coll, pos=None, controller: bool = False):
        from PyQt6.QtWidgets import QMenu, QInputDialog
        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                padding: 4px 0;
                color: {COLORS['text']};
            }}
            QMenu::item {{ padding: 7px 20px 7px 14px; font-size: 12px; }}
            QMenu::item:selected {{ background: {COLORS['surface3']}; border-radius: 4px; }}
            QMenu::separator {{ height: 1px; background: {COLORS['border']}; margin: 3px 8px; }}
        """)
        rename_action = menu.addAction("Rename")
        lock_label = ("Unlock Game Order" if coll["game_order_locked"]
                      else "Lock Game Order")
        lock_action = menu.addAction(lock_label)
        lock_action.setVisible(not coll["rules"])
        menu.addSeparator()
        up_action = menu.addAction("↑ Move Up")
        down_action = menu.addAction("↓ Move Down")
        menu.addSeparator()
        delete_action = menu.addAction("Delete")

        menu.setStyleSheet(menu_style())
        if controller:
            preselect_first_action(menu)
        chosen = menu.exec(pos if pos is not None else self.cursor().pos())
        if chosen == rename_action:
            name, ok = QInputDialog.getText(
                self, "Rename Collection", "Name:", text=coll["name"])
            name = name.strip()
            if ok and name:
                self.collection_rename_requested.emit(coll["id"], name)
        elif chosen == lock_action:
            self.collection_lock_toggle_requested.emit(coll["id"])
        elif chosen == up_action:
            self.collection_move_requested.emit(coll["id"], -1)
        elif chosen == down_action:
            self.collection_move_requested.emit(coll["id"], 1)
        elif chosen == delete_action:
            self.collection_delete_requested.emit(coll["id"], coll["name"])

    _NAS_STATES = {
        # state: (text, colour, tooltip)
        "connected":    ("● NAS connected", "installed", "{path} — checked every 10 seconds"),
        "disconnected": ("○ NAS: Disconnected", "danger",
                         "{path} isn't reachable (missing, or an empty unmounted folder)"),
        "unresponsive": ("◌ NAS: Not responding", "accent",
                         "{path} didn't answer in 5 seconds — the network mount may be hung"),
        "unconfigured": ("○ NAS: Not set up", "text_muted", "Set the NAS path in Settings → NAS"),
    }

    def set_nas_status(self, state: str, path: str = ""):
        """Live NAS indicator (ui.window.nas_monitor.NasMonitor drives it)."""
        text, colour, tip = self._NAS_STATES.get(state, self._NAS_STATES["disconnected"])
        self.nas_status.setText(text.format(path=path))
        self.nas_status.setToolTip(tip.format(path=path or "The NAS path"))
        self.nas_status.setStyleSheet(f"color: {COLORS[colour]}; border: none;")

    def set_nas_connected(self, connected: bool, address: str = ""):
        self.set_nas_status("connected" if connected else "disconnected", address)
