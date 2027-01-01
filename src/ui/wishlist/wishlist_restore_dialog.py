"""
ui/wishlist/wishlist_restore_dialog.py — Bring back removed wishlist items

Shows a tile for every item that left the wishlist and is still kept
(wishlist_store.get_removed_items(): 30 days, and always the 20 most recent).
Tick the ones to bring back; they're re-added with their original
details/cover, at the bottom of the priority list.
"""

import datetime
import logging

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame, QWidget,
    QScrollArea, QCheckBox, QGridLayout, QMessageBox
)
from PyQt6.QtCore import Qt, pyqtSignal, QRunnable, QThreadPool, pyqtSlot, QObject
from PyQt6.QtGui import QPixmap, QFont, QPainter

from catalog import metadata as meta_mod
from wishlist import wishlist_store
from ui.style import COLORS, accent_button_style
from ui.library.tile_paint import TILE_PAD, crop_cover, paint_tile_body, paint_tile_border

log = logging.getLogger(__name__)

COL_SPACING = 14


def _tile_w() -> int:
    """Same width as the library and wishlist tiles (Settings → Appearance
    → Tile Size)."""
    from ui.library.game_tile import tile_width
    return tile_width()


class _Sig(QObject):
    loaded = pyqtSignal(str, str)   # item_id, local_path


class _CoverLoader(QRunnable):
    def __init__(self, item_id: str, cover_value: str):
        super().__init__()
        self.item_id = item_id
        self.cover_value = cover_value
        self.signals = _Sig()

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
            log.debug("restore dialog cover load failed: %s", e)


class _RestoreTile(QFrame):
    """A wishlist entry found in a backup: painted like the library tiles
    (ui/library/tile_paint.py), with a checkbox and the backup date in the footer.
    Click anywhere to tick it; ticked = gold outline."""
    toggled = pyqtSignal()
    FOOTER_H = 62           # at the default text size; grows with the tile title scale

    def __init__(self, record: dict, parent=None):
        super().__init__(parent)
        from ui import scaling
        TILE_W = _tile_w()
        self._tile_w = TILE_W
        self.item = record["item"]
        self._cover_h = int(TILE_W * 1.5)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("restoreTile")
        self.setStyleSheet("#restoreTile { background: transparent; border: none; }")
        self._cover_pix = None
        self._hover = False
        title = self.item.get("title") or "(untitled)"
        self._title = title

        self.check = QCheckBox(self)
        self.check.setFont(scaling.scaled_font(self.check.font(), "scale_tile_title"))
        self.check.setText(
            self.check.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight,
                                                TILE_W - 2 * TILE_PAD - 24))
        self.check.setToolTip(title)
        self.check.setStyleSheet(f"QCheckBox {{ color: {COLORS['text']}; background: transparent; }}")
        self.check.toggled.connect(self._on_check)

        when = ""
        if record.get("removed_at"):
            fmt = lambda ts: datetime.datetime.fromtimestamp(ts).strftime("%b %d")
            when = f"removed {fmt(record['removed_at'])}"
            until = record.get("kept_until")
            when += f"\nuntil {fmt(until)}" if until else "\nkept (recent)"
        self.sub = QLabel(when, self)
        self.sub.setToolTip("Removed items are kept for 30 days, and the 20 most "
                            "recently removed are always kept.")
        self.sub.setFont(scaling.scaled_font(QFont("DM Mono", 8), "scale_tile_footer"))
        self.sub.setStyleSheet(f"QLabel {{ color: {COLORS['text_muted']}; background: transparent; }}")

        # footer content, vertically centred in the strip under the cover
        self.check.adjustSize()
        self.sub.adjustSize()
        block = self.check.height() + (2 + self.sub.height() if self.sub.text() else 0)
        footer_h = max(self.FOOTER_H, block + 14)
        self.setFixedSize(TILE_W, self._cover_h + footer_h)
        top = self._cover_h + (footer_h - block) // 2
        self.check.setGeometry(TILE_PAD - 2, top, TILE_W - 2 * TILE_PAD + 4, self.check.height())
        self.sub.move(TILE_PAD, top + self.check.height() + 2)
        self.sub.setVisible(bool(self.sub.text()))

    def _on_check(self, on: bool):
        self.update()
        self.toggled.emit()

    def is_checked(self) -> bool:
        return self.check.isChecked()

    def set_checked(self, on: bool):
        self.check.setChecked(on)

    def set_cover(self, path: str):
        pix = QPixmap(path)
        if pix.isNull():
            return
        self._cover_pix = crop_cover(pix, self._tile_w, self._cover_h)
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
        paint_tile_body(p, self.rect(), self._cover_h, self._cover_pix, self._title)
        paint_tile_border(p, self.rect(), selected=self.check.isChecked(), hover=self._hover)
        p.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.check.toggle()


class WishlistRestoreDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._tiles: list = []
        self._restored = 0
        self._pool = QThreadPool.globalInstance()
        self._gen = 0   # bumps on every rebuild so stale cover loads are ignored

        self.setWindowTitle("Restore Wishlist Items")
        self.setModal(True)
        self._cols = 0
        tw = _tile_w()
        # four tiles across at the library's tile size (more if it's widened)
        self.resize(48 + 4 * tw + 3 * COL_SPACING + 24, max(640, int(tw * 1.5) * 2 + 260))
        self.setStyleSheet(f"QDialog {{ background: {COLORS['surface']}; }}")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        hdr = QWidget()
        hl = QVBoxLayout(hdr)
        hl.setContentsMargins(24, 20, 24, 10)
        hl.setSpacing(6)
        t = QLabel("Restore removed items")
        t.setFont(QFont("Rajdhani", 18, QFont.Weight.Bold))
        hl.addWidget(t)
        sub = QLabel("Items removed from your wishlist are kept here for 30 days "
                     "(the 20 most recent are always kept). Tick the ones to bring back.")
        sub.setWordWrap(True)
        sub.setFont(QFont("DM Sans", 11))
        sub.setStyleSheet(f"color: {COLORS['text_muted']};")
        hl.addWidget(sub)

        root.addWidget(hdr)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.body = QWidget()
        self.grid = QGridLayout(self.body)
        self.grid.setContentsMargins(24, 8, 24, 16)
        self.grid.setSpacing(COL_SPACING)
        self.scroll.setWidget(self.body)
        root.addWidget(self.scroll, 1)

        self.empty = QLabel("")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        self.empty.setStyleSheet(f"color: {COLORS['text_muted']}; padding: 40px;")
        root.addWidget(self.empty)

        footer = QWidget()
        footer.setObjectName("restoreFooter")
        footer.setStyleSheet(
            f"#restoreFooter {{ background: {COLORS['surface']};"
            f" border-top: 1px solid {COLORS['border']}; }}")
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(24, 12, 24, 12)
        self.all_btn = QPushButton("Select all")
        self.all_btn.clicked.connect(self._select_all)
        fl.addWidget(self.all_btn)
        self.count_lbl = QLabel("")
        self.count_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        fl.addWidget(self.count_lbl)
        fl.addStretch()
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        fl.addWidget(close)
        self.restore_btn = QPushButton("Restore Selected")
        self.restore_btn.setStyleSheet(accent_button_style())
        self.restore_btn.clicked.connect(self._do_restore)
        fl.addWidget(self.restore_btn)
        root.addWidget(footer)

        self._populate()

    def restored_count(self) -> int:
        return self._restored

    def _populate(self):
        self._gen += 1
        for t in self._tiles:
            t.deleteLater()
        self._tiles = []
        records = wishlist_store.get_removed_items()
        gen = self._gen
        for i, rec in enumerate(records):
            tile = _RestoreTile(rec)
            tile.toggled.connect(self._update_footer)
            self._tiles.append(tile)
            cover = rec["item"].get("cover_url") or ""
            if cover:
                ld = _CoverLoader(rec["item"]["id"], cover)
                ld.signals.loaded.connect(
                    lambda iid, path, t=tile, g=gen: t.set_cover(path) if g == self._gen else None)
                self._pool.start(ld)
        self._cols = 0
        self._reflow()
        has = bool(self._tiles)
        self.scroll.setVisible(has)
        self.empty.setVisible(not has)
        if not has:
            self.empty.setText("Nothing to restore — no items have been removed from "
                               "your wishlist in the last 30 days.")
        self.all_btn.setEnabled(has)
        self._update_footer()

    def _reflow(self):
        """Lay the tiles out in as many columns as fit the dialog's width."""
        if not self._tiles:
            return
        tw = self._tiles[0].width()
        m = self.grid.contentsMargins()
        avail = self.scroll.viewport().width() - m.left() - m.right()
        cols = max(1, (avail + COL_SPACING) // (tw + COL_SPACING))
        if cols == self._cols:
            return
        self._cols = cols
        for t in self._tiles:
            self.grid.removeWidget(t)
        for i, t in enumerate(self._tiles):
            self.grid.addWidget(t, i // cols, i % cols,
                                alignment=Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow()

    def showEvent(self, event):
        super().showEvent(event)
        self._cols = 0
        self._reflow()

    def _selected(self) -> list:
        return [t for t in self._tiles if t.is_checked()]

    def _update_footer(self):
        n = len(self._selected())
        self.count_lbl.setText(f"{n} selected" if self._tiles else "")
        self.restore_btn.setEnabled(n > 0)

    def _select_all(self):
        on = not all(t.is_checked() for t in self._tiles)
        for t in self._tiles:
            t.set_checked(on)

    def _do_restore(self):
        items = [t.item for t in self._selected()]
        if not items:
            return
        n = wishlist_store.restore_items(items)
        if n == 0:
            QMessageBox.warning(self, "Restore", "Could not write the wishlist — "
                                "check that the wishlist folder is reachable.")
            return
        self._restored += n
        self._populate()
