"""ui.game_tile — one Library grid tile (GameTile), its cover loader and cover
pixmap helper (split from library_view.py, code unchanged)."""
from ui.grid_reorder import start_tile_drag
from utils import safe_get as _safe_get
import logging
from functools import lru_cache
import subprocess
from pathlib import Path
from typing import Optional
from PyQt6.QtWidgets import (
    QLabel, QFrame, QMessageBox
)
from PyQt6.QtCore import (
    Qt, pyqtSignal, QTimer, QRunnable, pyqtSlot, QObject, QPoint
)
from PyQt6.QtGui import (QPixmap,
    QFont, QFontMetrics, QPainter, QColor
)
import db
import gamematch
import metadata as meta_mod
from ui.style import COLORS, tooltip_css, menu_style, preselect_first_action
from ui.tile_paint import TILE_PAD, paint_tile_body, paint_tile_border, paint_version_strip
log = logging.getLogger(__name__)


# Collections / Playlists — drag-and-drop in-collection reordering.
# Custom MIME type carrying the dragged game's id as UTF-8 bytes; shared
# between GameTile (drag source) and LibraryView's canvas (drop target).
_GAME_DRAG_MIME = "application/x-vaultplay-game-id"


TILE_WIDTHS = {"small": 130, "medium": 160, "large": 200}   # the old presets
# Settings → Appearance → Tile Size is a slider (tile width in px); the
# setting used to hold "small"/"medium"/"large", which still map through.
TILE_MIN, TILE_MAX, TILE_DEFAULT = 100, 320, 160


def tile_width(value=None) -> int:
    """Library tile width in px from the tile_size setting (or `value`)."""
    if value is None:
        try:
            import db
            value = db.get_setting("tile_size", str(TILE_DEFAULT))
        except Exception:
            value = TILE_DEFAULT
    v = str(value).strip().lower()
    if v in TILE_WIDTHS:
        return TILE_WIDTHS[v]
    try:
        return max(TILE_MIN, min(TILE_MAX, int(float(v))))
    except (TypeError, ValueError):
        return TILE_DEFAULT


# ── Async image loader ────────────────────────────────────────────────────────

class ImageSignals(QObject):
    loaded = pyqtSignal(int, str)   # game_id, local_path


class CoverImageLoader(QRunnable):
    def __init__(self, game_id: int, url: str):
        super().__init__()
        self.game_id = game_id
        self.url     = url
        self.signals = ImageSignals()
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self):
        try:
            path = meta_mod.download_art(self.url)
            if path:
                self.signals.loaded.emit(self.game_id, path)
        except Exception as e:
            log.debug("CoverImageLoader failed for %s: %s", self.url, e)


# ── Game tile ─────────────────────────────────────────────────────────────────

@lru_cache(maxsize=50000)
def _group_key(title: str) -> str:
    return gamematch.group_key(title)


# Footer under the cover art (the title strip). The grid sizes rows from this
# — through footer_height(), which grows it with Settings → Interface Scale
# → Tile Title.
FOOTER_H = 36


def footer_height() -> int:
    from ui import scaling
    return max(FOOTER_H, round(FOOTER_H * scaling.factor("scale_tile_title")))


def _badge_font(f: QFont) -> QFont:
    """A cover badge's font at Settings → Interface Scale → Tile Badges."""
    from ui import scaling
    return scaling.scaled_font(f, "scale_tile_badge")
_PAD = TILE_PAD   # title inset left/right


class GameTile(QFrame):
    # game_id, Qt.KeyboardModifier — modifiers are what let LibraryView tell
    # a plain click from a modifier-held click (multi-select entry) or a
    # shift-held click (range select) apart, without GameTile itself needing
    # to know anything about selection policy — see Multi-Select & Bulk Tile
    # Actions.
    clicked        = pyqtSignal(int, object)
    state_changed  = pyqtSignal(int)   # game_id — emitted after context menu action
    track_versions = pyqtSignal(int)   # game_id — open VersionTrackerDialog
    edit_metadata  = pyqtSignal(int)   # game_id — open EditMetadataDialog
    refresh_metadata = pyqtSignal(int) # game_id — re-match from the folder name
    # Multi-Select & Bulk Tile Actions
    long_press_triggered = pyqtSignal(int)             # game_id — held past the configured duration
    bulk_menu_requested  = pyqtSignal(int, QPoint)      # game_id, global pos — right-click while selected
    # Collections / Playlists
    collection_toggled = pyqtSignal(int, int, bool)  # game_id, collection_id, now_in
    collection_created = pyqtSignal(int, str)         # game_id, new_collection_name
    removed_from_active_collection = pyqtSignal(int)  # game_id

    def __init__(self, game, tile_width: int = 160, parent=None,
                 is_playing_fn=None, active_collection_fn=None,
                 is_selected_fn=None, multi_select_active_fn=None,
                 long_press_enabled_fn=None, long_press_ms_fn=None,
                 variants_fn=None, copy_label_fn=None):
        super().__init__(parent)
        self.game_id     = game["id"]
        # variants_fn(game_id) -> [(variant_game_id, platform_label, is_installed,
        #                           is_favorite, is_hidden), ...]
        # The other-platform copies of this game (same title on PC, PS1, …)
        # when the All Games view shows them as one tile. Called fresh on
        # every rebind/menu, never cached (tiles are pooled).
        self._variants_fn = variants_fn
        # copy_label_fn(game_id) -> str | None: a short label (NAS version,
        # or folder name) when another copy of this game in the same
        # category is on screen, so the two tiles can be told apart.
        self._copy_label_fn = copy_label_fn
        self.tile_width  = tile_width
        # Zero-arg-per-call callable: is_playing_fn(game_id) -> bool.
        # Bound once at construction (tiles are pooled/reused across many
        # different games — see LibraryView._tile_pool — so this must be
        # re-invoked on every _apply_game() rebind, never cached as a
        # fixed bool). Passed in by LibraryView rather than read from a
        # module-level global so pooled tiles always reflect the CURRENT
        # currently-playing game, even after being reused for a different
        # one. None (e.g. tiles built without this wiring) just means the
        # overlay never shows — safe default.
        self._is_playing_fn = is_playing_fn
        # Zero-arg-per-call callable: active_collection_fn() -> (collection_id,
        # name) | (None, None) — whichever collection the library is
        # CURRENTLY viewing, if any. Same "call it fresh every rebind, never
        # cache" contract as is_playing_fn above — a pooled tile reused while
        # the user is inside a collection view must reflect that, not
        # whatever was true when the tile was first constructed. None means
        # the "Remove from [Collection]" menu item never appears.
        self._active_collection_fn = active_collection_fn

        # Multi-Select & Bulk Tile Actions — zero/one-arg callables re-invoked
        # on every interaction and every pool rebind (same "never cache"
        # contract as is_playing_fn/active_collection_fn above), so a pooled
        # tile reused for a different game always reflects the CURRENT
        # selection state and CURRENT selection-method setting, not whatever
        # was true when the tile was first constructed.
        self._is_selected_fn         = is_selected_fn
        self._multi_select_active_fn = multi_select_active_fn
        self._long_press_enabled_fn  = long_press_enabled_fn
        self._long_press_ms_fn       = long_press_ms_fn
        self._selected = False

        # Collections / Playlists — drag-and-drop in-collection reordering.
        # Disabled by default; LibraryView turns this on per-tile only while
        # viewing an unlocked collection (see set_drag_enabled() and
        # LibraryView._collection_reorder_enabled()/_update_tiles_drag_enabled()).
        # Outside that context tiles behave exactly as before — a plain
        # click-to-open, no drag detection at all.
        self._drag_enabled = False
        self._press_pos: Optional[QPoint] = None
        self._press_modifiers = Qt.KeyboardModifier.NoModifier
        self._drag_started = False
        self._DRAG_THRESHOLD = 10   # px of mouse movement before a press counts as a drag

        # Multi-Select long-press timer — one per tile, reused across pool
        # rebinds (stopped/reset in _apply_game(), same pattern as the drag
        # state above). Only started on press when the configured selection
        # method includes long-press AND the tile isn't currently drag-capable
        # (collection-reorder drag takes precedence over long-press-to-select
        # in that narrow context — see mousePressEvent()).
        self._long_press_timer = QTimer(self)
        self._long_press_timer.setSingleShot(True)
        self._long_press_timer.timeout.connect(self._on_long_press_timeout)
        self._long_press_fired = False

        # Controller Support — keyboard/gamepad focus ring. Separate from
        # :hover (mouse only) and from _selected (multi-select). Driven by
        # LibraryView.set_focused() calls; see _restyle().
        self._focused = False

        cover_h = int(tile_width * 1.5)
        tile_h  = cover_h + footer_height()
        self._cover_h = cover_h
        from ui import scaling
        self.style_key = scaling.tile_signature()   # pools rebuild when it changes
        self._version_strip = ""
        self._strip_font = scaling.scaled_font(QFont("DM Mono", 8), "scale_tile_version")

        self.setFixedSize(tile_width, tile_h)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.DefaultContextMenu)
        self.setMouseTracking(True)

        # The tile is painted in one go (paintEvent): one rounded shape clips
        # the cover and the footer, the border is drawn last on top — so the
        # art, the title strip and the outline always line up. The stylesheet
        # is scoped to this widget only (an unscoped QFrame rule would also
        # hit every QLabel badge inside it).
        self.setObjectName("gameTile")
        self.setStyleSheet("#gameTile { background: transparent; border: none; }"
                           + tooltip_css())
        self._title_font = scaling.scaled_font(QFont("DM Sans", 10, QFont.Weight.Medium),
                                               "scale_tile_title")
        self._ph_font = QFont("DM Sans", 11, QFont.Weight.DemiBold)
        self._title = ""
        self._title_elided = ""
        self._cover_pix: Optional[QPixmap] = None
        self._has_cover = False
        self._hover = False

        # ── Badge overlays ────────────────────────────────────────────────────
        # Created once and reused across rebinds — toggled via show()/hide()
        # rather than being torn down and recreated, since setStyleSheet()
        # parsing is one of the more expensive things Qt does per-widget and
        # this class gets rebound frequently while scrolling under
        # virtualization (see LibraryView's tile pool).
        self.badge_installed = QLabel("Installed", parent=self)
        self.badge_installed.setFont(_badge_font(QFont("DM Mono", 8)))
        self.badge_installed.setStyleSheet(f"""
            QLabel {{
                background: rgba(74,222,128,0.15);
                border: 1px solid rgba(74,222,128,0.4);
                border-radius: 4px;
                color: {COLORS['installed']};
                padding: 2px 6px;
            }}
        """)
        self.badge_installed.adjustSize()
        self.badge_installed.move(tile_width - self.badge_installed.width() - 8, 8)
        self.badge_installed.hide()

        # Folder/file no longer on the NAS (games.missing_from_nas). The tile
        # stays so you can see it, uninstall it or remove it from the library.
        self.badge_missing = QLabel("Missing", parent=self)
        self.badge_missing.setFont(_badge_font(QFont("DM Mono", 8)))
        self.badge_missing.setToolTip("No longer on your NAS")
        self.badge_missing.setStyleSheet(f"""
            QLabel {{
                background: rgba(248,113,113,0.18);
                border: 1px solid rgba(248,113,113,0.55);
                border-radius: 4px;
                color: {COLORS['danger']};
                padding: 2px 6px;
            }}
        """)
        self.badge_missing.setStyleSheet(self.badge_missing.styleSheet() + tooltip_css())
        self.badge_missing.adjustSize()
        self.badge_missing.hide()

        # Which copy this is, when the same game sits twice in one category.
        self.badge_copy = QLabel("", parent=self)
        self.badge_copy.setFont(_badge_font(QFont("DM Mono", 8)))
        self.badge_copy.setStyleSheet(f"""
            QLabel {{
                background: rgba(13,15,20,0.82);
                border: 1px solid {COLORS['border']};
                border-radius: 4px;
                color: {COLORS['text']};
                padding: 2px 6px;
            }}
        """)
        self.badge_copy.setStyleSheet(self.badge_copy.styleSheet() + tooltip_css())
        self.badge_copy.hide()

        self.badge_favorite = QLabel("★", parent=self)
        self.badge_favorite.setFont(_badge_font(QFont("DM Sans", 11)))
        self.badge_favorite.setStyleSheet(f"""
            QLabel {{
                background: rgba(232,199,106,0.18);
                border: 1px solid rgba(232,199,106,0.45);
                border-radius: 4px;
                color: {COLORS['accent']};
                padding: 1px 5px;
            }}
        """)
        self.badge_favorite.adjustSize()
        self.badge_favorite.move(8, 8)
        self.badge_favorite.hide()

        # "Now Playing" overlay — banner across the lower portion of the
        # cover art. Created once and reused across rebinds like the
        # badges above, toggled via update_playing_overlay() rather than
        # torn down/recreated for the same performance reason (see the
        # badge comment above this).
        self.playing_overlay = QLabel("▶  NOW PLAYING", parent=self)
        self.playing_overlay.setFont(_badge_font(QFont("Rajdhani", 10, QFont.Weight.Bold)))
        self.playing_overlay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.playing_overlay.setStyleSheet("""
            QLabel {
                background: rgba(232,199,106,0.88);
                color: #0d0f14;
                letter-spacing: 1px;
                padding: 5px 0;
            }
        """)
        self.playing_overlay.setFixedWidth(tile_width)
        self.playing_overlay.adjustSize()
        self.playing_overlay.move(0, cover_h - self.playing_overlay.height())
        self.playing_overlay.hide()

        # Multi-Select & Bulk Tile Actions — checkmark overlay. Bottom-left
        # of the cover, above the playing-overlay strip, so it never
        # collides with badge_favorite (top-left) or badge_installed
        # (top-right). Toggled via set_selected(); the tile's own border
        # also changes there for a stronger "this one's picked" signal.
        self.selection_badge = QLabel("✓", parent=self)
        self.selection_badge.setFont(_badge_font(QFont("DM Sans", 11, QFont.Weight.Bold)))
        self.selection_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        _sb = max(22, round(22 * scaling.factor("scale_tile_badge")))
        self.selection_badge.setFixedSize(_sb, _sb)
        self.selection_badge.setStyleSheet(f"""
            QLabel {{
                background: {COLORS['accent']};
                border-radius: {_sb // 2}px;
                color: #0d0f14;
            }}
        """)
        self.selection_badge.move(8, cover_h - _sb - 8)
        self.selection_badge.hide()

        self._apply_game(game)

    def update_playing_overlay(self, is_playing: bool):
        self.playing_overlay.setVisible(is_playing)

    def _apply_game(self, game):
        """
        Bind this tile to a (possibly different) game row. Used both for
        initial construction and for reuse via LibraryView's tile pool —
        keeping this as a single code path means pooled tiles and freshly
        constructed tiles always end up in an identical state.
        """
        self.game_id       = game["id"]
        self._is_favorite  = bool(_safe_get(game, "is_favorite", 0))
        self._is_hidden    = bool(_safe_get(game, "is_hidden",   0))
        variants = self._variants_fn(self.game_id) if self._variants_fn else []
        self._is_installed = (bool(game["is_installed"])
                              or any(v[2] for v in variants))

        title = game["title"] or game["display_name"] or game["folder_name"]
        self._title = title
        self._title_elided = QFontMetrics(self._title_font).elidedText(
            title, Qt.TextElideMode.ElideRight, self.tile_width - 2 * _PAD)
        tip = title
        if len(variants) > 1:
            tip += "\nAvailable on: " + " · ".join(v[1] for v in variants)
        self.setToolTip(tip)

        self.badge_installed.setVisible(self._is_installed)
        missing = bool(_safe_get(game, "missing_from_nas", 0))
        self.badge_missing.setVisible(missing)
        if missing:
            y = 8 + (self.badge_installed.height() + 4 if self._is_installed else 0)
            self.badge_missing.move(self.tile_width - self.badge_missing.width() - 8, y)
        label = self._copy_label_fn(self.game_id) if self._copy_label_fn else None
        if label:
            fm = self.badge_copy.fontMetrics()
            self.badge_copy.setText(fm.elidedText(label, Qt.TextElideMode.ElideMiddle,
                                                  self.tile_width - 32))
            self.badge_copy.setToolTip(label)
            self.badge_copy.adjustSize()
            cover_h = self._cover_h
            self.badge_copy.move(self.tile_width - self.badge_copy.width() - 8,
                                 cover_h - 26 - self.badge_copy.height() - 6)
            self.badge_copy.show()
        else:
            self.badge_copy.hide()
        self.badge_favorite.setVisible(self._is_favorite or any(v[3] for v in variants))

        # Re-check playing state on every rebind (not just construction) —
        # this is what makes the overlay correct for a pooled tile that
        # just got reused for a different game. See __init__'s comment on
        # _is_playing_fn for why this can't be a cached bool.
        is_playing = bool(self._is_playing_fn and self._is_playing_fn(self.game_id))
        self.update_playing_overlay(is_playing)

        # Multi-Select — re-check on every rebind, not just construction,
        # same reasoning as is_playing above: a pooled tile reused for a
        # different game must reflect THAT game's selection state.
        is_selected = bool(self._is_selected_fn and self._is_selected_fn(self.game_id))
        self.set_selected(is_selected)

        # Reset cover to the placeholder — a stale pixmap from whatever game
        # previously occupied this pooled tile must never show, even briefly.
        # Only touch styling if this tile actually had a real cover showing;
        # a tile that was already on the placeholder needs no CSS re-parse.
        self._cover_pix = None
        self._has_cover = False
        self._hover = self.underMouse()
        self.update()

        # Defensive reset — a pooled tile should never carry a stale
        # in-progress drag/press state from whatever game it was last bound
        # to. set_drag_enabled() is called again by the caller right after
        # every rebind (see LibraryView._update_visible_tiles()), so this
        # only guards against an interrupted drag, not normal drag-state
        # setup.
        self._press_pos = None
        self._drag_started = False
        self._long_press_timer.stop()
        self._long_press_fired = False

    def set_selected(self, selected: bool):
        """
        Multi-Select & Bulk Tile Actions — toggle this tile's "picked"
        visual: the accent checkmark badge plus an accent border on the
        tile itself. Safe to call on every rebind (see _apply_game()) since
        it no-ops when the visual state already matches, same perf
        reasoning as the badge/cover-reset guards elsewhere in this class.
        """
        if self._selected == selected:
            return
        self._selected = selected
        self.selection_badge.setVisible(selected)
        self._restyle()

    def set_focused(self, focused: bool):
        """
        Controller Support — show/hide the 2px accent focus ring (with a
        faint accent tint so it stays distinguishable from a multi-select
        border, which is the same accent color). No-ops when unchanged so
        it is cheap to call on every tile rebind.
        """
        if self._focused == focused:
            return
        self._focused = focused
        self._restyle()

    def _restyle(self):
        """Selected / focused / hovered all change only what paintEvent draws."""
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
        footer = paint_tile_body(p, self.rect(), self._cover_h, self._cover_pix,
                                 self._title, focused=self._focused)
        p.setFont(self._title_font)
        p.setPen(QColor(COLORS["text"]))
        p.drawText(footer.adjusted(_PAD, 0, -_PAD, 0),
                   int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                   self._title_elided)
        if self._version_strip:
            paint_version_strip(p, self.width(), self._cover_h, self._version_strip,
                                self._strip_font)
        paint_tile_border(p, self.rect(), selected=self._selected,
                          focused=self._focused, hover=self._hover)
        p.end()

    def set_version_strip(self, text: str):
        """Green "↑ v1.4.2" along the bottom of the cover — the newer version
        an Updates Available game can go to ("" hides it)."""
        if text != self._version_strip:
            self._version_strip = text or ""
            self.update()

    def set_cover_pixmap(self, pixmap: QPixmap):
        """
        Apply an already-scaled-and-cropped cover pixmap. Scaling/cropping is
        done once by LibraryView (see _build_cover_pixmap()) and cached by
        game_id, so a tile revisited while scrolling back and forth never
        re-decodes or re-scales the image — this just swaps a pixmap in.
        """
        self._cover_pix = pixmap if pixmap is not None and not pixmap.isNull() else None
        self._has_cover = self._cover_pix is not None
        self.update()

    def set_drag_enabled(self, enabled: bool):
        """
        Collections / Playlists — turn drag-to-reorder on/off for this tile.
        Called by LibraryView on every rebind/construction, reflecting
        whether the library is currently viewing an UNLOCKED collection
        (see LibraryView._collection_reorder_enabled()). When disabled,
        mouse handling is completely unchanged from a plain click-to-open
        tile — no drag detection overhead outside a collection view.
        """
        if self._drag_enabled == enabled:
            return
        self._drag_enabled = enabled
        self.setCursor(Qt.CursorShape.OpenHandCursor if enabled
                       else Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        # Every click now resolves on release rather than press — needed so
        # a real click, a drag-reorder, and a long-press can all start
        # identically and only diverge once (and if) the mouse moves past
        # _DRAG_THRESHOLD or the long-press timer fires. The timing
        # difference between "on press" and "on release" for a genuine
        # click is imperceptible; see mouseMoveEvent()/mouseReleaseEvent().
        self._press_pos = event.position().toPoint()
        self._press_modifiers = event.modifiers()
        self._drag_started = False
        self._long_press_fired = False
        # Long-press competes with collection drag-reorder only in the
        # narrow window where both are active (viewing an unlocked
        # collection) — drag-reorder wins there, since holding+moving in
        # that context reads as "I'm curating order," not "I'm selecting."
        # Modifier-click multi-select entry still works in that context
        # regardless, since it doesn't depend on this timer at all.
        if (not self._drag_enabled and self._long_press_enabled_fn
                and self._long_press_enabled_fn()):
            ms = self._long_press_ms_fn() if self._long_press_ms_fn else 500
            self._long_press_timer.start(ms)

    def mouseMoveEvent(self, event):
        if self._press_pos is None:
            return
        moved = (event.position().toPoint() - self._press_pos).manhattanLength()
        if moved >= self._DRAG_THRESHOLD:
            self._long_press_timer.stop()   # real movement cancels a long-press
        if not self._drag_enabled or self._drag_started:
            return
        if not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        if moved < self._DRAG_THRESHOLD:
            return
        self._drag_started = True
        self._start_drag()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._long_press_timer.stop()
        fired_long_press = self._long_press_fired
        self._long_press_fired = False
        if self._drag_enabled and self._drag_started:
            # A real reorder drag happened — suppress the click entirely,
            # same as before.
            self._press_pos = None
            self._drag_started = False
            return
        if not fired_long_press and self._press_pos is not None:
            # Neither a drag nor a long-press claimed this press — a
            # genuine click. LibraryView decides what a click means right
            # now (open detail, toggle selection, enter multi-select, or
            # range-select) based on modifiers and current mode.
            self.clicked.emit(self.game_id, self._press_modifiers)
        self._press_pos = None
        self._drag_started = False

    def _on_long_press_timeout(self):
        """Fires only if the press is still live and hasn't moved past the
        drag threshold (mouseMoveEvent() stops this timer the moment that
        happens) — see LibraryView._on_tile_long_press() for what a fired
        long-press actually does."""
        if self._press_pos is None:
            return
        self._long_press_fired = True
        self.long_press_triggered.emit(self.game_id)

    def _start_drag(self):
        """Collections / Playlists — drag this tile's game_id; the reorder
        itself happens on the drop side (LibraryView._on_canvas_drop())."""
        start_tile_drag(self, _GAME_DRAG_MIME, str(self.game_id).encode("utf-8"))

    def contextMenuEvent(self, event):
        if self._multi_select_active_fn and self._multi_select_active_fn():
            # Multi-select is active — right-click never shows the normal
            # per-game menu here. An unselected tile blocks the menu
            # entirely (right-clicking a tile you haven't picked isn't a
            # meaningful "act on my selection" gesture); a selected tile
            # opens the bulk menu, built by LibraryView since it needs the
            # whole selection's state, not just this one tile's.
            if not self._selected:
                event.ignore()
                return
            self.bulk_menu_requested.emit(self.game_id, event.globalPos())
            return

        self.show_context_menu(event.globalPos())

    def show_context_menu(self, global_pos, controller: bool = False):
        """
        Build and show this tile's normal per-game menu at global_pos.
        Split out of contextMenuEvent() (Controller Support) so the Y /
        Triangle button can open the exact same menu the mouse's
        right-click does — see LibraryView.controller_context_menu().
        Multi-select gating stays in contextMenuEvent()/LibraryView, not here.
        """
        from PyQt6.QtWidgets import QMenu
        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                padding: 4px 0;
                color: {COLORS['text']};
            }}
            QMenu::item {{
                padding: 7px 20px 7px 14px;
                font-size: 12px;
            }}
            QMenu::item:selected {{
                background: {COLORS['surface3']};
                border-radius: 4px;
            }}
            QMenu::item:disabled {{
                color: {COLORS['text_muted']};
            }}
            QMenu::separator {{
                height: 1px;
                background: {COLORS['border']};
                margin: 3px 8px;
            }}
        """)

        # ── Open directories — only shown/enabled when there's somewhere to
        # open. Install dir only exists for installed games; archive dir is
        # resolved fresh at click time (see _open_archive_directory) since
        # the lightweight library query this tile was built from doesn't
        # carry nas_path.
        # When this tile stands for the same game on several platforms
        # (All Games view), each directory entry becomes a per-platform submenu.
        variants = self._variants_fn(self.game_id) if self._variants_fn else []
        multi = len(variants) > 1
        open_install_action = None
        install_target = self.game_id
        install_actions = {}
        if multi:
            inst = [v for v in variants if v[2]]
            if len(inst) == 1:
                open_install_action = menu.addAction("📁  Open Install Directory")
                install_target = inst[0][0]
            elif inst:
                sub = menu.addMenu("📁  Open Install Directory")
                for vid, label, *_ in inst:
                    install_actions[sub.addAction(label)] = vid
        elif self._is_installed:
            open_install_action = menu.addAction("📁  Open Install Directory")
        open_archive_action = None
        archive_actions = {}
        if multi:
            sub = menu.addMenu("🗄  Open Archive Directory")
            for vid, label, *_ in variants:
                archive_actions[sub.addAction(label)] = vid
        else:
            open_archive_action = menu.addAction("🗄  Open Archive Directory")

        multi_actions = {}      # action -> (kind, game_id, arg)  [multi-platform tiles]
        edit_meta_action = refresh_meta_action = fav_action = hide_action = track_action = None
        new_collection_action = remove_from_active_action = None
        collection_actions = {}
        if multi:
            self._add_multi_platform_actions(menu, variants, multi_actions)
        else:
            # Metadata
            menu.addSeparator()
            edit_meta_action = menu.addAction("✏️  Edit Metadata…")
            refresh_meta_action = menu.addAction("🔄  Refresh Metadata")

            # Favorite / Hide
            menu.addSeparator()
            if self._is_favorite:
                fav_action = menu.addAction("★  Remove from Favorites")
            else:
                fav_action = menu.addAction("☆  Add to Favorites")
            if self._is_hidden:
                hide_action = menu.addAction("👁  Unhide Game")
            else:
                hide_action = menu.addAction("⊘  Hide Game")

            # Version tracking
            menu.addSeparator()
            track_action = menu.addAction("🔔  Track Version Updates…")

            # ── Collections ──────────────────────────────────────────────────────
            menu.addSeparator()
            active_collection_id, active_collection_name = (
                self._active_collection_fn() if self._active_collection_fn else (None, None)
            )

            remove_from_active_action = None
            if active_collection_id is not None:
                remove_from_active_action = menu.addAction(
                    f"➖  Remove from {active_collection_name}")

            add_to_collection_menu = menu.addMenu("➕  Add to Collection")
            member_ids = db.get_collection_ids_for_game(self.game_id)
            collections = db.get_collections_for_tile_menu()
            collection_actions = {}
            for c in collections:
                is_member = c["id"] in member_ids
                label = ("✓  " if is_member else "") + c["name"]
                act = add_to_collection_menu.addAction(label)
                collection_actions[act] = (c["id"], is_member)
            add_to_collection_menu.addSeparator()
            new_collection_action = add_to_collection_menu.addAction("+ New Collection…")

        menu.setStyleSheet(menu_style())
        if controller:
            preselect_first_action(menu)
        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if chosen in multi_actions:
            self._run_multi_action(*multi_actions[chosen])
        elif open_install_action is not None and chosen == open_install_action:
            self._open_install_directory(install_target)
        elif chosen in install_actions:
            self._open_install_directory(install_actions[chosen])
        elif open_archive_action is not None and chosen == open_archive_action:
            self._open_archive_directory(self.game_id)
        elif chosen in archive_actions:
            self._open_archive_directory(archive_actions[chosen])
        elif chosen == edit_meta_action:
            self.edit_metadata.emit(self.game_id)
        elif chosen == refresh_meta_action:
            self.refresh_metadata.emit(self.game_id)
        elif chosen == fav_action:
            db.set_favorite(self.game_id, not self._is_favorite)
            self.state_changed.emit(self.game_id)
        elif chosen == hide_action:
            db.set_hidden(self.game_id, not self._is_hidden)
            self.state_changed.emit(self.game_id)
        elif chosen == track_action:
            self.track_versions.emit(self.game_id)
        elif remove_from_active_action is not None and chosen == remove_from_active_action:
            self.removed_from_active_collection.emit(self.game_id)
        elif chosen == new_collection_action:
            from PyQt6.QtWidgets import QInputDialog
            name, ok = QInputDialog.getText(self, "New Collection", "Collection name:")
            name = name.strip()
            if ok and name:
                self.collection_created.emit(self.game_id, name)
        elif chosen in collection_actions:
            collection_id, was_member = collection_actions[chosen]
            self.collection_toggled.emit(self.game_id, collection_id, not was_member)

    # ── Multi-platform tiles: per-platform submenus ─────────────────────────
    def _add_multi_platform_actions(self, menu, variants, out: dict):
        """Edit / Favorite / Hide / Track / Collections for a tile that stands
        for the same game on several platforms: each becomes a submenu with
        one entry per platform, so the action hits exactly the copy you pick."""
        menu.addSeparator()
        sub = menu.addMenu("✏️  Edit Metadata…")
        for vid, label, *_ in variants:
            out[sub.addAction(label)] = ("edit", vid, None)
        sub = menu.addMenu("🔄  Refresh Metadata")
        for vid, label, *_ in variants:
            out[sub.addAction(label)] = ("refresh", vid, None)

        menu.addSeparator()
        sub = menu.addMenu("☆  Favorites")
        for vid, label, _inst, fav, _hid in variants:
            text = f"{label}  —  " + ("★  Remove from Favorites" if fav else "☆  Add to Favorites")
            out[sub.addAction(text)] = ("fav", vid, not fav)
        sub = menu.addMenu("⊘  Hide Game")
        for vid, label, _inst, _fav, hid in variants:
            text = f"{label}  —  " + ("👁  Unhide" if hid else "⊘  Hide")
            out[sub.addAction(text)] = ("hide", vid, not hid)

        menu.addSeparator()
        sub = menu.addMenu("🔔  Track Version Updates…")
        for vid, label, *_ in variants:
            out[sub.addAction(label)] = ("track", vid, None)

        menu.addSeparator()
        coll_menu = menu.addMenu("➕  Add to Collection")
        collections = db.get_collections_for_tile_menu()
        for vid, label, *_ in variants:
            plat = coll_menu.addMenu(label)
            member_ids = db.get_collection_ids_for_game(vid)
            for c in collections:
                is_member = c["id"] in member_ids
                act = plat.addAction(("✓  " if is_member else "") + c["name"])
                out[act] = ("coll", vid, (c["id"], not is_member))
            plat.addSeparator()
            out[plat.addAction("+ New Collection…")] = ("coll_new", vid, None)

    def _run_multi_action(self, kind: str, vid: int, arg):
        if kind == "edit":
            self.edit_metadata.emit(vid)
        elif kind == "refresh":
            self.refresh_metadata.emit(vid)
        elif kind == "fav":
            db.set_favorite(vid, arg)
            self.state_changed.emit(vid)
        elif kind == "hide":
            db.set_hidden(vid, arg)
            self.state_changed.emit(vid)
        elif kind == "track":
            self.track_versions.emit(vid)
        elif kind == "coll":
            self.collection_toggled.emit(vid, arg[0], arg[1])
        elif kind == "coll_new":
            from PyQt6.QtWidgets import QInputDialog
            name, ok = QInputDialog.getText(self, "New Collection", "Collection name:")
            name = name.strip()
            if ok and name:
                self.collection_created.emit(vid, name)

    # ── Open directory actions ───────────────────────────────────────────────
    # Mirrors ui/cogwheel_menu.py's CogwheelButton._open_folder()/_open_path()
    # pattern exactly, so behavior (xdg-open, missing-folder messaging) is
    # identical regardless of which entry point the user used. Re-fetches
    # the full game row here rather than widening the lightweight library
    # query (db.get_games_for_library() deliberately skips install_path/
    # nas_path for every tile — see its docstring) since this only runs
    # once, on an explicit user action.

    def _open_install_directory(self, game_id=None):
        game = db.get_game(game_id if game_id is not None else self.game_id)
        if not game:
            return
        install_path = (game["install_path"] or "").strip()
        if not install_path or not Path(install_path).exists():
            QMessageBox.information(
                self, "Open Folder",
                "Install folder not found. It may have been moved or deleted.")
            return
        self._open_path(install_path)

    def _open_archive_directory(self, game_id=None):
        game = db.get_game(game_id if game_id is not None else self.game_id)
        if not game:
            return
        nas_path = (game["nas_path"] or "").strip()
        if not nas_path or not Path(nas_path).exists():
            QMessageBox.information(
                self, "Open Folder",
                "Archive folder not found on the NAS. It may be unreachable or moved.")
            return
        # A single-file game (loose .gba, one .zip) -> open the folder holding it.
        p = Path(nas_path)
        self._open_path(str(p.parent if p.is_file() else p))

    def _open_path(self, path: str):
        try:
            subprocess.Popen(["xdg-open", path])
        except Exception as e:
            QMessageBox.warning(self, "Open Folder", f"Could not open folder:\n{e}")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _build_cover_pixmap(local_path: str, tile_w: int) -> Optional[QPixmap]:
    """
    Load, scale, and center-crop a cover image file into a QPixmap sized for
    a tile_w-wide grid tile. Pulled out as a standalone function (rather than
    living inside GameTile) so LibraryView can build it once and cache it by
    game_id — a tile scrolled back into view reuses the cached pixmap
    directly instead of re-decoding and re-scaling the source image file.
    Returns None if the file can't be loaded as an image.
    """
    pix = QPixmap(local_path)
    if pix.isNull():
        return None
    th = int(tile_w * 1.5)
    scaled = pix.scaled(
        tile_w, th,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation
    )
    x = (scaled.width()  - tile_w) // 2
    y = (scaled.height() - th) // 2
    return scaled.copy(x, y, tile_w, th)
