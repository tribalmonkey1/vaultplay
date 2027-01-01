"""
ui/wishlist/wishlist_view.py — Wishlist page for VaultPlay

Spec: Notion → Features → Fully Planned → Wishlist.

Own top-level page (not a Library filter) — swapped into MainWindow.stack
the same way library_view/detail_view/settings_view are. Grid of
lightweight WishlistTile widgets — deliberately NOT GameTile (no install
badge, no favorite star, no "Now Playing" overlay) and NOT virtualized
the way library_view.py's grid is, since wishlist lists are expected to
be small.

Drag-and-drop reorder uses ui/grid_reorder.py, the same canvas, drop-index
math and insertion-line indicator as the Library's in-collection reorder
(own MIME type, and no "is this collection locked" gate: the whole Wishlist
grid is always reorderable, since priority order is the only order this
view has, per spec).

Since the backing store is a shared NAS file another machine may also be
editing (see wishlist_store.py), this view polls wishlist.json's mtime
every few seconds while it's the visible page and reloads on change —
not real-time push, just a short poll (see refresh()/_poll_for_changes()).

Tile click behavior: a plain click opens the Game Detail page (see
ui/detail/game_detail.py's load_wishlist_item()) so a wishlist entry reads the
same way an owned game does, rather than jumping straight to the edit
form — the edit form is still one right-click ("Edit…") away, or the
"✏️ Edit Wishlist Item…" button on the detail page itself. This tile no
longer shows its own on-cover trailer badge — the trailer, if any, is
now surfaced on the Game Detail page instead (see TrailerThumbnail there).

Backups: wishlist_store keeps automatic backups; the "↩ Restore…" header
button opens ui/wishlist/wishlist_restore_dialog.py to bring back removed items.
"""

import logging
from typing import Optional

from PyQt6.QtWidgets import (
    QLineEdit,
    QWidget, QVBoxLayout, QHBoxLayout, QScrollArea, QLabel, QPushButton,
    QFrame, QMenu, QMessageBox
)
from PyQt6.QtCore import (
    Qt, pyqtSignal, QTimer, QRunnable, QThreadPool, pyqtSlot, QObject, QPoint, QRectF
)
from PyQt6.QtGui import QPixmap, QFont, QFontMetrics, QPainter, QColor


# Chip colors per tone (release_dates.tile_chip / tracker hit)
_TONE_FG = {"gold": "#e8c76a", "green": "#4ade80",
            "blue": "#8fb0f5", "muted": "#9ca3af", "red": "#f87171"}


def item_group(item: dict) -> str:
    """Filter group: 'hits' (found on a tracker), 'checking' (out or no
    date — being checked), 'waiting' (not out yet), 'unchecked' (TBA or a
    date that can't be read)."""
    if wishlist_tracking.has_hit(item):
        return "hits"
    out = release_dates.is_out(release_dates.read(item.get("release_date", "")))
    return {True: "checking", False: "waiting"}.get(out, "unchecked")

import db
from catalog import metadata as meta_mod
from catalog import release_dates
from wishlist import wishlist_store
from wishlist import wishlist_tracking
from ui.style import COLORS, accent_button_style, tooltip_css
from ui.library.tile_paint import TILE_PAD, paint_tile_body, paint_tile_border, paint_version_strip
from ui.grid_reorder import (ReorderCanvas, drop_index_at, move_item,
                             paint_insert_line, start_tile_drag)
from ui.wishlist.wishlist_dialog import WishlistItemDialog
from ui.widgets import NoScrollComboBox
from ui.library.notifications import NotificationBell
from ui.library.widgets import SpinButton, _CollectionTitleLabel
from ui.wishlist.wishlist_restore_dialog import WishlistRestoreDialog

log = logging.getLogger(__name__)

_WISHLIST_DRAG_MIME = "application/x-vaultplay-wishlist-id"


# ── Async cover loader ────────────────────────────────────────────────────────

class _ThumbSignals(QObject):
    loaded = pyqtSignal(str, str)   # item_id, local_path


class _ThumbLoader(QRunnable):
    """Resolves either a URL (download+cache via metadata.download_art(),
    same as every other art field in the app) or a wishlist_art/... local
    path (resolved against this machine's own wishlist_path, no network
    needed)."""

    def __init__(self, item_id: str, cover_value: str):
        super().__init__()
        self.item_id = item_id
        self.cover_value = cover_value
        self.signals = _ThumbSignals()

    @pyqtSlot()
    def run(self):
        try:
            if wishlist_store.is_local_art_path(self.cover_value):
                resolved = wishlist_store.resolve_cover_path(self.cover_value)
            else:
                resolved = meta_mod.download_art(self.cover_value)
            if resolved:
                self.signals.loaded.emit(self.item_id, resolved)
        except Exception as e:
            log.debug("_ThumbLoader failed for %s: %s", self.cover_value, e)


# ── Wishlist tile ──────────────────────────────────────────────────────────────

def _refresh_metadata(item_ids: list):
    """Refresh Metadata for these wishlist items (wishlist_enrich.refresh)."""
    from wishlist import wishlist_enrich
    wishlist_enrich.refresh(item_ids)


def _short_day(ts) -> str:
    """'2026-12-04T17:00:00' → 'Dec 4'."""
    try:
        import datetime
        d = datetime.datetime.fromisoformat(str(ts)[:19])
        return f"{d:%b} {d.day}"
    except (TypeError, ValueError):
        return ""


class WishlistTile(QFrame):
    # Left-click opens the Game Detail page (see ui/detail/game_detail.py's
    # load_wishlist_item()) — a wishlist entry now reads the same way an
    # owned game does. There's no separate "nothing else useful to do"
    # rationale needed anymore now that the detail page exists; edit stays
    # reachable via right-click or the detail page's own Edit button.
    clicked          = pyqtSignal(str)   # item_id
    edit_requested   = pyqtSignal(str)   # item_id
    remove_requested = pyqtSignal(str)   # item_id

    def __init__(self, item: dict, tile_width: int, parent=None):
        super().__init__(parent)
        self.item_id    = item["id"]
        self.tile_width = tile_width
        self._press_pos: Optional[QPoint] = None
        self._drag_started = False
        self._DRAG_THRESHOLD = 10

        cover_h = int(tile_width * 1.5)
        tile_h  = cover_h + self.footer_height()
        self._cover_h = cover_h

        self.setFixedSize(tile_width, tile_h)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.DefaultContextMenu)
        # Painted like a library tile (ui/library/tile_paint.py); stylesheet scoped
        # to this widget so it can't leak onto anything inside it.
        self.setObjectName("wishlistTile")
        self.setStyleSheet("#wishlistTile { background: transparent; border: none; }"
                           + tooltip_css())
        self._title_font, self._chip_font, self._strip_font, self._new_font = self.fonts()
        self._title = self._title_elided = self._chip = ""
        self._cover_pix: Optional[QPixmap] = None
        self._hover = False

        self._apply_item(item)

    @staticmethod
    def fonts() -> tuple:
        """(title, footer line, version strip, NEW HIT) at Settings →
        Appearance → Interface Scale's tile sizes."""
        from ui import scaling
        return (scaling.scaled_font(QFont("DM Sans", 10, QFont.Weight.Medium), "scale_tile_title"),
                scaling.scaled_font(QFont("DM Mono", 8), "scale_tile_footer"),
                scaling.scaled_font(QFont("DM Mono", 8), "scale_tile_version"),
                scaling.scaled_font(QFont("DM Mono", 7, QFont.Weight.Bold), "scale_tile_badge"))

    @classmethod
    def footer_height(cls) -> int:
        """Room under the cover for the title and the footer line (44 px at
        the default sizes; grows with their scales)."""
        title_f, chip_f, _s, _n = cls.fonts()
        need = QFontMetrics(title_f).height() + 4 + QFontMetrics(chip_f).height() + 4 + 14
        return max(44, need)

    def _apply_item(self, item: dict):
        self.item_id = item["id"]
        title = item.get("title") or "(untitled)"
        self._title = title
        self._title_elided = QFontMetrics(self._title_font).elidedText(
            title, Qt.TextElideMode.ElideRight, self.tile_width - 2 * TILE_PAD)
        release = (item.get("release_date") or "").strip()
        # tracker state: NEW for a week after the first hit, version strip
        from emulation import platforms as plat
        new_ps = wishlist_tracking.new_platforms(item)
        self._new = bool(new_ps)
        self._version = wishlist_tracking.hit_summary(item)      # "Switch v1.0.3" / "Switch + PC"
        self._hv = wishlist_tracking.hit_hypervisor(item)       # red "HV" after it
        if wishlist_tracking.has_hit(item):
            ph = wishlist_tracking.platform_hits(item)
            if new_ps:
                chip_text = "New: " + ", ".join(plat.platform_label(p) for p in new_ps)
            else:
                chip_text = "Found " + _short_day(min(i["found_at"] for i in ph.values()))
            tone = "gold" if self._new else "green"
            missing = [plat.platform_label(p) for p in wishlist_tracking.item_platforms(item)
                       if p not in ph]
            tip = "\n".join(wishlist_tracking.hit_lines(item)) + (
                f"\nNot found yet: {', '.join(missing)}" if missing else "")
        else:
            chip_text, tone = release_dates.tile_chip(release)
            tip = release_dates.describe(release_dates.read(release))[1]
        self._chip_fg = _TONE_FG.get(tone, _TONE_FG["muted"])
        self._chip = QFontMetrics(self._chip_font).elidedText(
            chip_text, Qt.TextElideMode.ElideRight, self.tile_width - 2 * TILE_PAD - 10)
        self.setToolTip(title + (f"\nReleases: {release}" if release else "") + f"\n{tip}")
        self.update()

    def set_cover_pixmap(self, pixmap: QPixmap):
        self._cover_pix = pixmap if pixmap is not None and not pixmap.isNull() else None
        self.update()

    def enterEvent(self, event):
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        footer = paint_tile_body(p, self.rect(), self._cover_h, self._cover_pix, self._title)
        inner = footer.adjusted(TILE_PAD, 0, -TILE_PAD, 0)
        p.setFont(self._title_font)
        p.setPen(QColor(COLORS["text"]))
        if self._chip:
            # title on top, release chip under it
            title_h = QFontMetrics(self._title_font).height()
            fm = QFontMetrics(self._chip_font)
            chip_h = fm.height() + 4
            top = footer.top() + (footer.height() - title_h - 4 - chip_h) / 2
            p.drawText(QRectF(inner.left(), top, inner.width(), title_h),
                       int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                       self._title_elided)
            chip = QRectF(inner.left(), top + title_h + 4,
                          fm.horizontalAdvance(self._chip) + 10, chip_h)
            p.setPen(Qt.PenStyle.NoPen)
            fg = QColor(self._chip_fg)
            bg = QColor(fg)
            bg.setAlpha(28)
            p.setBrush(bg)
            p.drawRoundedRect(chip, 4, 4)
            p.setFont(self._chip_font)
            p.setPen(fg)
            p.drawText(chip, int(Qt.AlignmentFlag.AlignCenter), self._chip)
        else:
            p.drawText(inner, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                       self._title_elided)
        self._paint_tracker_marks(p)
        paint_tile_border(p, self.rect(), hover=self._hover, selected=self._new)
        p.end()

    def _paint_tracker_marks(self, p: QPainter):
        """On the cover: the tracker's version along the bottom, and a
        NEW HIT label for a week after the first hit."""
        w = self.width()
        if self._version:
            # (one platform: "Switch v1.0.3"; several: "Switch + PC" — the
            # tooltip and the game's page list each one). Settings →
            # Appearance can turn the strip off.
            if db.get_setting("tile_version_wishlist", "true") == "true":
                paint_version_strip(p, w, self._cover_h, "✓ " + self._version,
                                    self._strip_font, hv=self._hv)
        if self._new:
            f = self._new_font
            fm = QFontMetrics(f)
            label = "NEW HIT"
            box = QRectF(8, 8, fm.horizontalAdvance(label) + 12, fm.height() + 6)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(COLORS["accent"]))
            p.drawRoundedRect(box, 4, 4)
            p.setFont(f)
            p.setPen(QColor(COLORS["bg"]))
            p.drawText(box, int(Qt.AlignmentFlag.AlignCenter), label)

    # ── Click vs. drag ────────────────────────────────────────────────────────

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._press_pos = event.position().toPoint()
        self._drag_started = False

    def mouseMoveEvent(self, event):
        if self._press_pos is None or self._drag_started:
            return
        if not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        moved = (event.position().toPoint() - self._press_pos).manhattanLength()
        if moved < self._DRAG_THRESHOLD:
            return
        self._drag_started = True
        self._start_drag()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._drag_started:
            self._press_pos = None
            self._drag_started = False
            return
        if self._press_pos is not None:
            self.clicked.emit(self.item_id)
        self._press_pos = None

    def _start_drag(self):
        start_tile_drag(self, _WISHLIST_DRAG_MIME, self.item_id.encode("utf-8"))

    def contextMenuEvent(self, event):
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
        edit_action = menu.addAction("✏️  Edit…")
        sub = menu.addMenu("🔄  Refresh Metadata")
        sub.setStyleSheet(menu.styleSheet())
        refresh_one = sub.addAction("This Game")
        refresh_all = sub.addAction("All Wishlist Games")
        menu.addSeparator()
        remove_action = menu.addAction("✕  Remove from Wishlist")
        chosen = menu.exec(event.globalPos())
        if chosen == edit_action:
            self.edit_requested.emit(self.item_id)
        elif chosen == remove_action:
            self.remove_requested.emit(self.item_id)
        elif chosen == refresh_one:
            _refresh_metadata([self.item_id])
        elif chosen == refresh_all:
            _refresh_metadata([it["id"] for it in wishlist_store.get_items()])


# ── Canvas (drag/drop target + insertion-line paint) ──────────────────────────

# Same drop-accepting positioning surface the Library grid uses.
_WishlistCanvas = ReorderCanvas


# ── Main view ─────────────────────────────────────────────────────────────────

_FILTER_QSS = f"""
    QPushButton {{
        background: {COLORS['surface']}; border: 1px solid rgba(255,255,255,0.09);
        border-radius: 14px; color: #c4c8d2; padding: 5px 13px;
    }}
    QPushButton:hover {{ background: {COLORS['surface2']}; }}
    QPushButton:checked {{
        background: rgba(232,199,106,0.14); border: 1px solid rgba(232,199,106,0.55);
        color: {COLORS['accent']};
    }}
"""


# Sort options (same dropdown as the library's): key → label
WISHLIST_SORTS = (("manual", "Your Order"), ("az", "A → Z"), ("za", "Z → A"),
                  ("release", "Release Date"), ("added", "Recently Added"),
                  ("hits", "Tracker Hits First"))


def _release_sort_key(item: dict):
    """Out / soonest first; no date, TBA and unreadable dates last."""
    import datetime
    r = release_dates.read(item.get("release_date", ""))
    if r.kind == release_dates.OUT:
        return (0, datetime.date.min)
    if r.start:
        return (0, r.start)
    return (1, datetime.date.max)


def sort_items(items: list, key: str) -> list:
    """The wishlist in the chosen order — "manual" is the file's own order
    (drag to reorder)."""
    from catalog import gamematch
    title = lambda it: gamematch.sort_title(it.get("title") or "").lower()
    if key == "az":
        return sorted(items, key=title)
    if key == "za":
        return sorted(items, key=title, reverse=True)
    if key == "release":
        return sorted(items, key=lambda it: (_release_sort_key(it), title(it)))
    if key == "added":
        return sorted(items, key=lambda it: it.get("created_at") or "", reverse=True)
    if key == "hits":
        return sorted(items, key=lambda it: (not wishlist_tracking.is_new(it),
                                             not wishlist_tracking.has_hit(it), title(it)))
    return list(items)


def matches_search(item: dict, query: str) -> bool:
    """Title (and developer/publisher) contains the query, ignoring case,
    accents and punctuation — "baldurs gate" finds "Baldur's Gate", "fear"
    finds "F.E.A.R." — the library search's rules."""
    from catalog import gamematch
    q_sp, q_cp = gamematch.search_keys(query)
    if not q_cp:
        return True
    for field in ("title", "developer", "publisher"):
        sp, cp = gamematch.search_keys(item.get(field) or "")
        if q_sp in sp or q_cp in cp:
            return True
    return False


class WishlistView(QWidget):
    back_requested = pyqtSignal()
    # Emitted after any local add/edit/remove/reorder so MainWindow can
    # refresh the sidebar's wishlist count badge — same "something
    # changed elsewhere, refresh" pattern install_finished/
    # collections_changed already establish on the other views.
    changed = pyqtSignal()
    # Emitted when a tile is plain-clicked — MainWindow opens the Game
    # Detail page for this item (see ui/detail/game_detail.py's
    # load_wishlist_item()) rather than this view opening the edit dialog
    # itself. Right-click "Edit…" still goes straight to the dialog via
    # _on_tile_edit_requested below.
    item_selected = pyqtSignal(str)   # item_id
    # header refresh: MainWindow also checks whichever trackers are due
    refresh_requested = pyqtSignal()
    # wishlist ↔ NAS matches (MainWindow._review_wishlist_matches /
    # _recheck_wishlist_on_nas in ui/window/library.py)
    review_matches_requested = pyqtSignal()
    recheck_nas_requested = pyqtSignal()

    MARGIN_LEFT   = 28
    MARGIN_TOP    = 24
    MARGIN_RIGHT  = 28
    MARGIN_BOTTOM = 28
    ROW_SPACING   = 16
    COL_SPACING   = 16
    @property
    def TILE_W(self) -> int:
        """Same width as library tiles (Settings → Appearance → Tile Size)."""
        from ui.library.game_tile import tile_width
        return tile_width()

    POLL_INTERVAL_MS = 4000   # short poll for another machine's edits — see module docstring
    _NOTE = "Trackers checked every 2 weeks once a game is out"
    FILTERS = (("all", "All"), ("hits", "Tracker hits"), ("checking", "Checking"),
               ("waiting", "Not out yet"), ("unchecked", "Not checked"))

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items: list = []
        self._tiles: dict[str, WishlistTile] = {}
        self._cover_cache: dict[str, QPixmap] = {}
        self._cols   = 1
        self._tile_h = 0
        self._row_h  = 0
        self._last_mtime: Optional[float] = None
        self._drag_insert_index: Optional[int] = None
        self._pool = QThreadPool.globalInstance()

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(self.POLL_INTERVAL_MS)
        self._poll_timer.timeout.connect(self._poll_for_changes)

        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(150)
        self._resize_timer.timeout.connect(self._rebuild)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(self._rebuild)

        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── Header ────────────────────────────────────────────────────────────
        header = QWidget()
        header.setStyleSheet(
            f"background: {COLORS['bg']}; border-bottom: 1px solid {COLORS['border']};")
        header_l = QHBoxLayout(header)
        header_l.setContentsMargins(28, 16, 28, 16)
        header_l.setSpacing(10)
        from ui import scaling
        scaling.mark_area(header, "header")     # Settings → Interface Scale → Header

        # the library pages' own title label — same font, same height, so
        # this header (and its bottom line) matches theirs exactly
        title_lbl = _CollectionTitleLabel("Wishlist")
        title_lbl.setFont(QFont("Rajdhani", 18, QFont.Weight.DemiBold))
        header_l.addWidget(title_lbl)
        self.page_title = title_lbl
        header_l.addStretch()

        self.restore_btn = QPushButton("↩  Restore…")
        self.restore_btn.setFont(QFont("DM Sans", 11))
        self.restore_btn.setToolTip(
            "Bring back wishlist items that were removed — picks from automatic backups")
        self.restore_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                color: {COLORS['text_muted']};
                padding: 7px 14px;
            }}
            QPushButton:hover {{ background: {COLORS['surface2']}; color: {COLORS['text']}; }}
            QPushButton:disabled {{ color: {COLORS['text_muted']}; opacity: 0.5; }}
        """)
        self.restore_btn.clicked.connect(self._on_restore_clicked)
        self.restore_btn.setFixedHeight(36)        # as tall as the sort box / bell / refresh
        header_l.addWidget(self.restore_btn)

        self.check_nas_btn = QPushButton("🔎  Check NAS")
        self.check_nas_btn.setFont(self.restore_btn.font())
        self.check_nas_btn.setStyleSheet(self.restore_btn.styleSheet())
        self.check_nas_btn.setFixedHeight(36)
        self.check_nas_btn.setToolTip(
            "Look through your whole library for games that match wishlist items "
            "(new matches are also checked after every scan)")
        self.check_nas_btn.clicked.connect(self.recheck_nas_requested.emit)
        header_l.addWidget(self.check_nas_btn)

        self.add_btn = QPushButton("➕  Add to Wishlist")
        self.add_btn.setFont(QFont("DM Sans", 11, QFont.Weight.Medium))
        self.add_btn.setStyleSheet(accent_button_style())
        self.add_btn.clicked.connect(self._on_add_clicked)
        self.add_btn.setFixedHeight(36)
        header_l.addWidget(self.add_btn)
        header_l.addSpacing(14)

        # Same controls, in the same order, as the library pages' header
        self.sort_combo = NoScrollComboBox()
        self.sort_combo.setFont(QFont("DM Sans", 10))
        self.sort_combo.setFixedWidth(170)
        for key, label in WISHLIST_SORTS:
            self.sort_combo.addItem(label, key)
        saved = db.get_setting("wishlist_sort", "manual")
        idx = max(0, self.sort_combo.findData(saved))
        self.sort_combo.setCurrentIndex(idx)
        self.sort_combo.currentIndexChanged.connect(self._on_sort_changed)
        header_l.addWidget(self.sort_combo)

        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("Search wishlist…")
        self.search_box.setFixedWidth(220)
        self.search_box.textChanged.connect(lambda _t: self._search_timer.start())
        header_l.addWidget(self.search_box)

        # the library's notifications — same unread count, same panel
        self.notification_bell = NotificationBell()
        header_l.addWidget(self.notification_bell)

        self._busy_sources = set()
        self.refresh_btn = SpinButton()
        self.refresh_btn.setFixedSize(36, 36)
        self.refresh_btn.setToolTip(
            "Refresh the wishlist: re-read it from the NAS, fetch missing art / details / "
            "trailers and check trackers that are due")
        self.refresh_btn.clicked.connect(self._on_refresh_clicked)
        header_l.addWidget(self.refresh_btn)
        root.addWidget(header)

        # ── Progress strip — mirrors the library's (scans, version checks,
        # wishlist refreshes all report there), so it looks and reads the same
        self.status_bar = QLabel("")
        self.status_bar.setFont(QFont("DM Mono", 9))
        self.status_bar.setFixedHeight(28)
        self.status_bar.setStyleSheet(f"""
            background: {COLORS['surface2']};
            color: {COLORS['text_muted']};
            padding: 0px 28px;
            border-bottom: 1px solid {COLORS['border']};
        """)
        self.status_bar.hide()
        root.addWidget(self.status_bar)

        # ── "N wishlist games are on your NAS" — Settings → NAS → Wishlist
        self.match_banner = QWidget()
        self.match_banner.setObjectName("matchBanner")
        self.match_banner.setStyleSheet(
            "#matchBanner { background: rgba(91,232,156,0.10);"
            " border-bottom: 1px solid rgba(91,232,156,0.35); }")
        mb = QHBoxLayout(self.match_banner)
        mb.setContentsMargins(28, 8, 28, 8)
        mb.setSpacing(12)
        self.match_banner_lbl = QLabel("")
        self.match_banner_lbl.setFont(QFont("DM Sans", 11))
        self.match_banner_lbl.setStyleSheet(f"color: {COLORS['text']}; background: transparent;")
        mb.addWidget(self.match_banner_lbl, 1)
        review = QPushButton("Review")
        review.setStyleSheet(accent_button_style())
        review.setCursor(Qt.CursorShape.PointingHandCursor)
        review.clicked.connect(self.review_matches_requested.emit)
        mb.addWidget(review)
        self.match_banner.hide()
        root.addWidget(self.match_banner)

        # ── Filter: tracker hits and where each item stands ──────────────
        fbar = QWidget()
        fbar.setStyleSheet(
            f"background: {COLORS['bg']}; border-bottom: 1px solid {COLORS['border']};")
        fbar_l = QHBoxLayout(fbar)
        fbar_l.setContentsMargins(28, 10, 28, 10)
        fbar_l.setSpacing(8)
        self._filter = "all"
        self._filter_btns: dict = {}
        for key, label in self.FILTERS:
            b = QPushButton(label)
            b.setCheckable(True)
            b.setFont(QFont("DM Sans", 10))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(_FILTER_QSS)
            b.clicked.connect(lambda _c=False, k=key: self.set_filter(k))
            fbar_l.addWidget(b)
            self._filter_btns[key] = (b, label)
        self._filter_btns["all"][0].setChecked(True)
        fbar_l.addStretch()
        note = QLabel(self._NOTE)
        note.setFont(QFont("DM Sans", 9))
        note.setStyleSheet(f"color: {COLORS['text_dim']}; background: transparent; border: none;")
        fbar_l.addWidget(note)
        self._note = note
        from wishlist import wishlist_enrich
        if wishlist_enrich.hub is not None:
            wishlist_enrich.hub.busy_changed.connect(self._on_refresh_busy)
        root.addWidget(fbar)
        self._filter_bar = fbar

        # ── Inline status message — shown instead of the grid when
        # wishlist_path is unconfigured or unreachable ─────────────────────
        self.status_label = QLabel("")
        self.status_label.setFont(QFont("DM Sans", 12))
        self.status_label.setStyleSheet(f"color: {COLORS['text_muted']}; padding: 60px;")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setWordWrap(True)
        self.status_label.hide()
        root.addWidget(self.status_label)

        # ── Scroll area + canvas ─────────────────────────────────────────────
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet(f"background: {COLORS['bg']}; border: none;")

        self.canvas = _WishlistCanvas(self)
        self.canvas.setStyleSheet(f"background: {COLORS['bg']};")
        self.scroll.setWidget(self.canvas)
        root.addWidget(self.scroll, 1)

        self.empty_label = QLabel(
            "Your wishlist is empty. Add games you want to get later.",
            parent=self.canvas)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setFont(QFont("DM Sans", 13))
        self.empty_label.setStyleSheet(
            f"color: {COLORS['text_muted']}; background: transparent;")
        self.empty_label.hide()

    # ── Visibility-driven polling ─────────────────────────────────────────────

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self._poll_timer.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._poll_timer.stop()

    def refresh(self):
        """Public entry point — called by MainWindow whenever this page
        becomes the active stack widget (mirrors load_games()/load_game()/
        load_settings() elsewhere), and by showEvent() above."""
        self._last_mtime = wishlist_store.get_mtime()
        self._rebuild()
        self.update_match_banner()

    def update_match_banner(self):
        """Show the banner while matches wait for a decision (if enabled)."""
        try:
            from wishlist import wishlist_matches
            pending = (wishlist_matches.get_pending()
                       if wishlist_matches.channel_on("banner")
                       and wishlist_store.is_configured() else [])
        except Exception:
            pending = []
        if len(pending) == 1:
            m = pending[0]
            self.match_banner_lbl.setText(
                f"✓  '{m['scanned_title']}' on your NAS looks like "
                f"'{m['wishlist_title']}' from your wishlist.")
        elif pending:
            self.match_banner_lbl.setText(
                f"✓  {len(pending)} games on your NAS look like items on your wishlist.")
        self.match_banner.setVisible(bool(pending))

    def _on_refresh_busy(self, n: int):
        """A Refresh Metadata finished its last game: show the results (its
        progress is in the strip, like any other refresh)."""
        self.set_busy(bool(n))
        if not n:
            self._rebuild()

    # ── Header: sort, search, bell, refresh, progress strip ──────────────

    def _sort_key(self) -> str:
        return self.sort_combo.currentData() or "manual"

    def _can_reorder(self) -> bool:
        return (self._filter == "all" and self._sort_key() == "manual"
                and not self.search_box.text().strip())

    def _on_sort_changed(self, _i=None):
        db.set_setting("wishlist_sort", self._sort_key())
        self._rebuild()

    def attach_library(self, library_view):
        """Share the library's progress strip, bell count and notifications
        panel, so this page shows exactly what the others do."""
        self._library = library_view
        library_view.status_changed.connect(self._mirror_status)
        library_view.badge_changed.connect(self.notification_bell.set_count)
        self.notification_bell.clicked.connect(
            lambda: library_view._on_notification_bell_clicked(self.notification_bell))
        self.notification_bell.set_count(db.get_unread_count())
        if library_view.status_bar.isVisible() or library_view.status_bar.text():
            self._mirror_status(library_view.status_bar.text(),
                                not library_view.status_bar.isHidden())

    def _mirror_status(self, text: str, shown: bool):
        self.status_bar.setText(text)
        self.status_bar.setVisible(shown)

    def set_busy(self, busy: bool, source="metadata"):
        """Metadata and tracker lookups can overlap. Both must finish."""
        if busy:
            self._busy_sources.add(source)
        else:
            self._busy_sources.discard(source)
        self.refresh_btn.setEnabled(not self._busy_sources)
        if self._busy_sources:
            self.refresh_btn.start_spin()
        else:
            self.refresh_btn.stop_spin()

    def _on_refresh_clicked(self):
        """Read the share once here. MainWindow coordinates both background jobs."""
        if self._busy_sources:
            return
        self.refresh()
        self.changed.emit()
        if wishlist_store.location_status() == "ok":
            if hasattr(self, "_library"):
                self._library.show_status("Wishlist reloaded", timeout=3000)
            self.refresh_requested.emit()

    def set_filter(self, key: str):
        """Show only one group of items (item_group); 'all' shows every item
        and is the only view where drag-to-reorder works."""
        if key not in self._filter_btns:
            key = "all"
        self._filter = key
        for k, (b, _label) in self._filter_btns.items():
            b.setChecked(k == key)
        self._rebuild()

    def _update_filter_labels(self, items: list):
        groups = [item_group(it) for it in items]
        new = any(wishlist_tracking.is_new(it) for it in items)
        for key, (b, label) in self._filter_btns.items():
            n = len(items) if key == "all" else groups.count(key)
            dot = "●  " if key == "hits" and new else ""
            b.setText(f"{dot}{label}  {n}")
            b.setToolTip("Drag to reorder works in All" if key != "all" else "")

    def _poll_for_changes(self):
        mtime = wishlist_store.get_mtime()
        if mtime != self._last_mtime:
            self._last_mtime = mtime
            self._rebuild()
            self.changed.emit()      # sidebar count / "new" pill

    # ── Rebuild ────────────────────────────────────────────────────────────

    def _rebuild(self):
        status = wishlist_store.location_status()
        self._filter_bar.setVisible(status == "ok")
        if status != "ok":
            self._clear_tiles()
            self.scroll.hide()
            self.add_btn.setEnabled(False)
            self.restore_btn.setEnabled(False)
            if status == "unconfigured":
                self.status_label.setText(
                    "Set a Wishlist location in Settings → Paths to get started.")
            else:
                self.status_label.setText(
                    "Wishlist location not reachable:\n"
                    f"{wishlist_store.get_wishlist_path()}\n\n"
                    "Check that the shared folder is mounted, or update the "
                    "path in Settings → Paths.")
            self.status_label.show()
            return

        self.status_label.hide()
        self.scroll.show()
        self.add_btn.setEnabled(True)
        self.restore_btn.setEnabled(True)

        all_items = wishlist_store.get_items()
        self._update_filter_labels(all_items)
        q = self.search_box.text().strip()
        shown = [it for it in all_items
                 if (self._filter == "all" or item_group(it) == self._filter)
                 and (not q or matches_search(it, q))]
        self._items = sort_items(shown, self._sort_key())
        self._clear_tiles()

        avail_w = max(1, self.scroll.viewport().width()
                      - self.MARGIN_LEFT - self.MARGIN_RIGHT)
        self._cols   = max(1, (avail_w + self.COL_SPACING)
                           // (self.TILE_W + self.COL_SPACING))
        tile_w       = self.TILE_W
        from ui import scaling
        sig = (tile_w, scaling.tile_signature())
        if getattr(self, "_layout_sig", None) != sig:
            self._cover_cache.clear()       # cropped for the old tile size
            self._layout_sig = sig
        cover_h      = int(tile_w * 1.5)
        self._tile_h = cover_h + WishlistTile.footer_height()
        self._row_h  = self._tile_h + self.ROW_SPACING

        if not self._items:
            q = self.search_box.text().strip()
            self.empty_label.setText(
                f"No wishlist games match \u201c{q}\u201d." if q else
                "Your wishlist is empty. Add games you want to get later."
                if self._filter == "all" else "Nothing here right now.")
            self.canvas.setFixedSize(self.scroll.viewport().size())
            self.empty_label.setGeometry(0, 0, self.canvas.width(), self.canvas.height())
            self.empty_label.show()
            return
        self.empty_label.hide()

        total_rows = -(-len(self._items) // self._cols)   # ceil div
        canvas_w = self.scroll.viewport().width()
        canvas_h = (self.MARGIN_TOP
                    + total_rows * self._tile_h
                    + max(0, total_rows - 1) * self.ROW_SPACING
                    + self.MARGIN_BOTTOM)
        self.canvas.setFixedSize(canvas_w, canvas_h)

        for idx, item in enumerate(self._items):
            tile = WishlistTile(item, self.TILE_W, parent=self.canvas)
            tile.clicked.connect(self._on_tile_selected)
            tile.edit_requested.connect(self._on_tile_edit_requested)
            tile.remove_requested.connect(self._on_remove_requested)
            x, y = self._tile_pos(idx)
            tile.setGeometry(x, y, self.TILE_W, self._tile_h)
            tile.show()
            self._tiles[item["id"]] = tile

            cover = item.get("cover_url") or ""
            cached = self._cover_cache.get(item["id"])
            if cached is not None:
                tile.set_cover_pixmap(cached)
            elif cover:
                loader = _ThumbLoader(item["id"], cover)
                loader.signals.loaded.connect(self._on_cover_loaded)
                self._pool.start(loader)

    def _tile_pos(self, index: int) -> tuple[int, int]:
        row = index // self._cols
        col = index % self._cols
        x = self.MARGIN_LEFT + col * (self.TILE_W + self.COL_SPACING)
        y = self.MARGIN_TOP + row * self._row_h
        return x, y

    def _clear_tiles(self):
        for tile in self._tiles.values():
            tile.deleteLater()
        self._tiles.clear()

    def _on_cover_loaded(self, item_id: str, local_path: str):
        pix = QPixmap(local_path)
        if pix.isNull():
            return
        th = int(self.TILE_W * 1.5)
        scaled = pix.scaled(
            self.TILE_W, th,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation)
        x = max(0, (scaled.width() - self.TILE_W) // 2)
        y = max(0, (scaled.height() - th) // 2)
        cropped = scaled.copy(x, y, self.TILE_W, th)
        self._cover_cache[item_id] = cropped
        tile = self._tiles.get(item_id)
        if tile is not None:
            tile.set_cover_pixmap(cropped)

    # ── Add / Select / Edit / Remove / Restore ────────────────────────────

    def _on_add_clicked(self):
        dlg = WishlistItemDialog(item=None, parent=self)
        dlg.saved.connect(self._on_item_saved)
        dlg.exec()

    def _on_restore_clicked(self):
        """Diff the automatic backups against the live wishlist and let the
        user pick which removed items to bring back."""
        dlg = WishlistRestoreDialog(parent=self)
        dlg.exec()
        if dlg.restored_count():
            self._last_mtime = wishlist_store.get_mtime()
            self._rebuild()
            self.changed.emit()

    def _on_tile_selected(self, item_id: str):
        """Plain left-click on a tile — hand off to MainWindow to open the
        Game Detail page for this wishlist item."""
        self.item_selected.emit(item_id)

    def _on_tile_edit_requested(self, item_id: str):
        """Right-click → 'Edit…' — opens the edit form directly, bypassing
        the detail page (same dialog the detail page's own Edit button
        also opens)."""
        item = wishlist_store.get_item(item_id)
        if not item:
            return
        dlg = WishlistItemDialog(item=item, parent=self)
        dlg.saved.connect(self._on_item_saved)
        dlg.exec()

    def _on_item_saved(self, item_id: str):
        self._cover_cache.pop(item_id, None)   # cover may have changed
        self._last_mtime = wishlist_store.get_mtime()
        self._rebuild()
        self.changed.emit()

    def _on_remove_requested(self, item_id: str):
        item  = wishlist_store.get_item(item_id)
        title = item.get("title") if item else "this item"
        reply = QMessageBox.question(
            self, "Remove from Wishlist",
            f"Remove '{title}' from your wishlist?\n\n"
            "You can bring it back later with Restore….",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if reply != QMessageBox.StandardButton.Yes:
            return
        wishlist_store.remove_item(item_id)
        self._cover_cache.pop(item_id, None)
        self._last_mtime = wishlist_store.get_mtime()
        self._rebuild()
        self.changed.emit()

    # ── Drag-and-drop reorder ──────────────────────────────────────────────
    # Whole-grid reorder, always active (no Lock-B-style gate) — priority
    # order is the only order this view has, per spec. Mirrors
    # library_view.py's collection-reorder drop math almost exactly.

    def _drop_index_at(self, pos) -> int:
        return drop_index_at(
            pos, len(self._items), self._cols, self._row_h, self.TILE_W,
            self.MARGIN_LEFT, self.MARGIN_TOP, self.COL_SPACING)

    def _on_canvas_drag_enter(self, event):
        # reordering a filtered / searched / sorted view would scramble the order
        if not self._can_reorder() or not event.mimeData().hasFormat(_WISHLIST_DRAG_MIME):
            event.ignore()
            return
        event.acceptProposedAction()

    def _on_canvas_drag_move(self, event):
        if not event.mimeData().hasFormat(_WISHLIST_DRAG_MIME):
            event.ignore()
            self._drag_insert_index = None
            return
        event.acceptProposedAction()
        self._drag_insert_index = self._drop_index_at(event.position().toPoint())
        self.canvas.update()

    def _on_canvas_drag_leave(self, event):
        self._drag_insert_index = None
        self.canvas.update()

    def _on_canvas_drop(self, event):
        if not self._can_reorder() or not event.mimeData().hasFormat(_WISHLIST_DRAG_MIME):
            event.ignore()
            self._drag_insert_index = None
            self.canvas.update()
            return

        try:
            dragged_id = bytes(event.mimeData().data(_WISHLIST_DRAG_MIME)).decode("utf-8")
        except UnicodeDecodeError:
            event.ignore()
            self._drag_insert_index = None
            self.canvas.update()
            return

        current_order = [i["id"] for i in self._items]
        if dragged_id not in current_order:
            event.ignore()
            self._drag_insert_index = None
            self.canvas.update()
            return

        current_order = move_item(
            current_order, dragged_id, self._drop_index_at(event.position().toPoint()))

        wishlist_store.reorder_items(current_order)

        event.acceptProposedAction()
        self._drag_insert_index = None
        self._last_mtime = wishlist_store.get_mtime()
        self._rebuild()
        self.changed.emit()

    def _paint_drag_indicator(self, canvas_widget):
        paint_insert_line(
            canvas_widget, self._drag_insert_index, self._cols, self.TILE_W,
            self._tile_h, self._row_h, self.MARGIN_LEFT, self.MARGIN_TOP,
            self.COL_SPACING)

    # ── Controller Support ────────────────────────────────────────────────

    def controller_scroll(self, delta: int):
        """Right-stick scroll (see controller.py). The Wishlist grid has
        no D-pad focus support yet (not part of Phase A/B), but scrolling
        it with the stick works the same as every other page."""
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.value() + delta)

    # ── Resize ────────────────────────────────────────────────────────────

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._resize_timer.start()
