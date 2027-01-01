"""
ui/wishlist/wishlist_match_dialog.py — "Is this the game from your wishlist?"

The game found on the NAS and the wishlist item it matched, side by side —
same tiles and size as the library — each labelled with where it is, so a
false match is obvious at a glance. Three answers (see wishlist_matches):
Remove from Wishlist, Not This Time, Keep — Don't Ask Again.

With several matches queued the dialog steps through them ("1 of 3").
"""
from __future__ import annotations

import logging

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QWidget
)
from PyQt6.QtCore import Qt, QRunnable, QThreadPool, pyqtSignal, pyqtSlot, QObject
from PyQt6.QtGui import QFont, QPainter, QPixmap

import db
from catalog import metadata as meta_mod
from wishlist import wishlist_store
from ui.style import COLORS, accent_button_style
from ui.library.tile_paint import TILE_PAD, crop_cover, paint_tile_body, paint_tile_border

log = logging.getLogger(__name__)

REMOVE, LATER, IGNORE = "remove", "later", "ignore"


class _Sig(QObject):
    loaded = pyqtSignal(str)


class _Loader(QRunnable):
    def __init__(self, value: str, wishlist: bool):
        super().__init__()
        self.value, self.wishlist = value, wishlist
        self.signals = _Sig()

    @pyqtSlot()
    def run(self):
        try:
            if self.wishlist and wishlist_store.is_local_art_path(self.value):
                path = wishlist_store.resolve_cover_path(self.value)
            else:
                path = meta_mod.download_art(self.value)
            if path:
                self.signals.loaded.emit(path)
        except Exception as e:
            log.debug("match dialog cover load failed: %s", e)


class _MatchTile(QWidget):
    """Cover + title, painted like a library tile at the library's size."""

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        from ui.library.game_tile import tile_width, footer_height
        from ui import scaling
        self._w = tile_width()
        self._cover_h = int(self._w * 1.5)
        self.setFixedSize(self._w, self._cover_h + footer_height())
        self._title = title
        self._pix = None
        self._font = scaling.scaled_font(QFont("DM Sans", 10, QFont.Weight.Medium),
                                         "scale_tile_title")
        self.setToolTip(title)

    def set_cover(self, path: str):
        pix = QPixmap(path)
        if not pix.isNull():
            self._pix = crop_cover(pix, self._w, self._cover_h)
            self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        foot = paint_tile_body(p, self.rect(), self._cover_h, self._pix, self._title)
        p.setClipping(False)
        p.setFont(self._font)
        p.setPen(Qt.GlobalColor.white)
        text = p.fontMetrics().elidedText(self._title, Qt.TextElideMode.ElideRight,
                                          self._w - 2 * TILE_PAD)
        p.drawText(foot.adjusted(TILE_PAD, 0, -TILE_PAD, 0),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
        paint_tile_border(p, self.rect(), selected=False, hover=False)
        p.end()


def _side(where: str, colour: str, tile: _MatchTile, detail: str) -> QWidget:
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(8)
    tag = QLabel(where)
    tag.setFont(QFont("DM Mono", 9, QFont.Weight.Bold))
    tag.setAlignment(Qt.AlignmentFlag.AlignCenter)
    tag.setStyleSheet(f"color: {colour}; background: transparent; letter-spacing: 1px;")
    lay.addWidget(tag)
    lay.addWidget(tile, 0, Qt.AlignmentFlag.AlignHCenter)
    # the tile's footer already names the game; under it: where it lives
    if detail:
        d = QLabel(detail)
        d.setWordWrap(True)
        d.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        d.setFont(QFont("DM Mono", 9))
        d.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
        d.setFixedWidth(tile.width() + 60)
        d.setToolTip(detail)
        lay.addWidget(d, 0, Qt.AlignmentFlag.AlignHCenter)
    lay.addStretch()
    return w


class WishlistMatchDialog(QDialog):
    """Steps through `matches`; decided(match, action) fires for each
    answer (action: REMOVE / LATER / IGNORE)."""
    decided = pyqtSignal(dict, str)

    def __init__(self, matches: list, parent=None):
        super().__init__(parent)
        self._matches = list(matches)
        self._i = 0
        self._pool = QThreadPool.globalInstance()
        self._gen = 0
        self.setWindowTitle("Wishlist Match Found")
        self.setModal(True)
        self.setStyleSheet(f"QDialog {{ background: {COLORS['surface']}; }}")

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 18)
        root.setSpacing(14)
        self.head = QLabel("")
        self.head.setFont(QFont("Rajdhani", 18, QFont.Weight.Bold))
        self.head.setWordWrap(True)
        self.head.setStyleSheet(f"color: {COLORS['text']}; background: transparent;")
        root.addWidget(self.head)
        self.sub = QLabel("")
        self.sub.setWordWrap(True)
        self.sub.setFont(QFont("DM Sans", 11))
        self.sub.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
        root.addWidget(self.sub)

        self.pair = QHBoxLayout()
        self.pair.setSpacing(24)
        root.addLayout(self.pair, 1)

        btns = QHBoxLayout()
        self.count_lbl = QLabel("")
        self.count_lbl.setFont(QFont("DM Mono", 10))
        self.count_lbl.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
        btns.addWidget(self.count_lbl)
        btns.addStretch()
        self.ignore_btn = QPushButton("Keep — Don't Ask Again")
        self.ignore_btn.setToolTip("Leave it on the wishlist and never pair these two again "
                                   "(on any PC sharing this wishlist).")
        self.later_btn = QPushButton("Not This Time")
        self.later_btn.setToolTip("Decide later — Check NAS on the Wishlist page finds it again.")
        self.remove_btn = QPushButton("Remove from Wishlist")
        self.remove_btn.setStyleSheet(accent_button_style())
        self.remove_btn.setToolTip("You got it — take it off the wishlist (restorable for "
                                   "30 days). Version trackers move to the library game.")
        for b, act in ((self.ignore_btn, IGNORE), (self.later_btn, LATER),
                       (self.remove_btn, REMOVE)):
            b.clicked.connect(lambda _c=False, a=act: self._answer(a))
            btns.addWidget(b)
        root.addLayout(btns)
        self._show()

    def _clear_pair(self):
        while self.pair.count():
            it = self.pair.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

    def _show(self):
        self._gen += 1
        gen = self._gen
        m = self._matches[self._i]
        exact = m.get("confidence", "exact") == "exact"
        verb = "looks like" if exact else "might be"
        self.head.setText(f"New on your NAS: {m['scanned_title']}")
        self.sub.setText(f"It {verb} '{m['wishlist_title']}' from your wishlist. "
                         "Remove it from your wishlist?")
        n = len(self._matches)
        self.count_lbl.setText(f"{self._i + 1} of {n}" if n > 1 else "")
        self._clear_pair()

        game = None
        try:
            game = next((g for g in db.get_all_games()
                         if g["folder_name"] == m["folder_name"]), None)
        except Exception:
            pass
        nas_tile = _MatchTile(m["scanned_title"])
        nas_detail = m["folder_name"]
        if game is not None:
            try:
                cat = game["category"] if "category" in game.keys() else ""
                if cat:
                    nas_detail = f"{cat} / {m['folder_name']}"
                if "nas_path" in game.keys() and game["nas_path"]:
                    nas_detail = game["nas_path"]
                with db.get_connection() as conn:
                    row = conn.execute("SELECT cover_url FROM metadata WHERE game_id=?",
                                       (game["id"],)).fetchone()
                if row and row["cover_url"]:
                    ld = _Loader(row["cover_url"], wishlist=False)
                    ld.signals.loaded.connect(
                        lambda p, t=nas_tile, g=gen: t.set_cover(p) if g == self._gen else None)
                    self._pool.start(ld)
            except Exception:
                log.debug("match dialog: library cover lookup failed", exc_info=True)

        item = wishlist_store.get_item(m["wishlist_id"]) or {}
        wl_tile = _MatchTile(m["wishlist_title"])
        if item.get("cover_url"):
            ld = _Loader(item["cover_url"], wishlist=True)
            ld.signals.loaded.connect(
                lambda p, t=wl_tile, g=gen: t.set_cover(p) if g == self._gen else None)
            self._pool.start(ld)
        plats = item.get("platforms") or ([item["platform"]] if item.get("platform") else [])
        wl_detail = ", ".join(str(p) for p in plats if p)

        self.pair.addStretch()
        self.pair.addWidget(_side("ON YOUR NAS", COLORS.get("success", "#5be89c"),
                                  nas_tile, nas_detail))
        eq = QLabel("≈" if exact else "?")
        eq.setFont(QFont("DM Sans", 28, QFont.Weight.Bold))
        eq.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
        self.pair.addWidget(eq, 0, Qt.AlignmentFlag.AlignVCenter)
        self.pair.addWidget(_side("ON YOUR WISHLIST", COLORS['accent'],
                                  wl_tile, wl_detail or "Wishlist item"))
        self.pair.addStretch()
        # "close" matches are plausible-but-uncertain: default to the safe choice
        (self.remove_btn if exact else self.later_btn).setDefault(True)
        (self.later_btn if exact else self.remove_btn).setDefault(False)
        self.adjustSize()

    def _answer(self, action: str):
        self.decided.emit(self._matches[self._i], action)
        self._i += 1
        if self._i >= len(self._matches):
            self.accept()
        else:
            self._show()
