"""ui.gd_controller — GameDetailView: controller/gamepad navigation
(split from game_detail.py, code unchanged)."""
from PyQt6.QtWidgets import (
    QPushButton, QComboBox
)
from ui.style import COLORS
from ui.detail_media import MediaGalleryWidget


class GameDetailControllerMixin:
    """Methods of GameDetailView; mixed into it."""

    # ── Controller Support (gamepad navigation) ─────────────────────────────
    # Real 2D layout, not a flat list — Favorite/Hide and Launch/Cogwheel
    # actually sit side by side on the page, so each "row" below is a list
    # of 1+ widgets laid out left-to-right. Up/down move between rows
    # (clamping to a shorter row's last column rather than losing focus);
    # left/right move within the current row only. B is handled by
    # MainWindow._ctrl_back() directly (it calls back_requested itself),
    # so the back button is deliberately not included here.
    #
    # completion_combo is rebuilt fresh by load_game() on every call (see
    # that method) rather than created once in __init__ like every other
    # widget referenced below — it doesn't exist at all until a game has
    # actually been loaded, so every read of it here is guarded.

    def _ctrl_rows(self) -> list:
        def ok(w):
            return w.isVisibleTo(self) and w.isEnabled()

        rows = []
        if self._mode == "game":
            if self.media_gallery.isVisibleTo(self) and self.media_gallery.has_items():
                rows.append([self.media_gallery])
            if hasattr(self, "completion_combo"):
                rows.append([self.completion_combo])
            row = [w for w in (self.fav_btn, self.hide_btn) if ok(w)]
            if row:
                rows.append(row)
            for w in (self.track_versions_btn, self.edit_versions_btn, self.edit_metadata_btn,
                      self.add_to_collection_btn, self.remove_missing_btn):
                if ok(w):
                    rows.append([w])
            if ok(self.install_btn):
                rows.append([self.install_btn])
            if ok(self.locate_btn):
                rows.append([self.locate_btn])
            row = [w for w in (self.launch_btn, self.cogwheel_btn) if ok(w)]
            if row:
                rows.append(row)
            for w in (self.open_folder_btn, self.uninstall_btn):
                if ok(w):
                    rows.append([w])
        else:
            for w in (self.wishlist_edit_btn, self.wishlist_remove_btn):
                if ok(w):
                    rows.append([w])
        # the info card's tracker-list chevrons
        for tl in getattr(self, "tracker_lists", None) or []:
            try:
                b = tl.toggle_btn
                if b is not None and ok(b):
                    rows.append([b])
            except RuntimeError:     # list already deleted by a reload
                pass
        rows.append([self.notes_edit_btn])
        return rows

    @staticmethod
    def _ctrl_find_position(rows, widget):
        for r, row in enumerate(rows):
            if widget in row:
                return r, row.index(widget)
        return None

    def _ctrl_style_widget(self, widget, focused: bool):
        if isinstance(widget, MediaGalleryWidget):
            widget.set_controller_focused(focused)
            return
        mark = "/*vp-ring*/"
        base = widget.styleSheet().split(mark)[0]
        if focused:
            selector = "QComboBox" if isinstance(widget, QComboBox) else "QPushButton"
            widget.setStyleSheet(
                base + mark + "\n%s { border: 2px solid %s; }" % (selector, COLORS["accent"]))
        elif mark in widget.styleSheet():
            widget.setStyleSheet(base)

    def _ctrl_apply_focus(self):
        for row in self._ctrl_rows():
            for w in row:
                self._ctrl_style_widget(
                    w, self._ctrl_focus_visible and w is self._ctrl_focused_widget)
        if self._ctrl_focus_visible and self._ctrl_focused_widget is not None:
            self.scroll.ensureWidgetVisible(self._ctrl_focused_widget, 20, 60)

    def controller_has_targets(self) -> bool:
        return bool(self._ctrl_rows())

    def controller_focus_default(self) -> bool:
        rows = self._ctrl_rows()
        if not rows:
            return False
        self._ctrl_focus_visible = True
        if self._ctrl_find_position(rows, self._ctrl_focused_widget) is None:
            self._ctrl_focused_widget = rows[0][0]
        self._ctrl_apply_focus()
        return True

    def controller_move(self, direction: str) -> bool:
        rows = self._ctrl_rows()
        if not rows:
            return False
        g = self.media_gallery
        if self._ctrl_focused_widget is g:
            if g.is_inner():
                # Inside the thumbnails: left/right change the big preview.
                if direction in ("left", "right"):
                    return g.controller_step(-1 if direction == "left" else 1)
                return False
            if direction == "right":
                # Outside: Right jumps to the info / install column.
                if len(rows) > 1:
                    self._ctrl_focused_widget = rows[1][0]
                    self._ctrl_apply_focus()
                    return True
                return False
            if direction in ("left", "up"):
                return False
        pos = self._ctrl_find_position(rows, self._ctrl_focused_widget)
        if pos is None:
            self._ctrl_focused_widget = rows[0][0]
            self._ctrl_apply_focus()
            return True
        r, c = pos
        if direction == "left":
            if c <= 0:
                if r > 0 and rows[0] and rows[0][0] is self.media_gallery:
                    self._ctrl_focused_widget = self.media_gallery
                    self._ctrl_apply_focus()
                    return True
                return False
            c -= 1
        elif direction == "right":
            if c >= len(rows[r]) - 1:
                return False
            c += 1
        elif direction in ("up", "down"):
            nr = r + (-1 if direction == "up" else 1)
            if not (0 <= nr < len(rows)):
                return False
            r = nr
            c = min(c, len(rows[r]) - 1)   # shorter row — clamp, don't lose focus
        else:
            return False
        self._ctrl_focused_widget = rows[r][c]
        self._ctrl_apply_focus()
        return True

    def controller_activate(self):
        w = self._ctrl_focused_widget
        if w is None:
            return
        if w is self.media_gallery:
            w.controller_activate()
            return
        if isinstance(w, QComboBox):
            w.showPopup()
        elif isinstance(w, QPushButton) and w.isEnabled():
            w.click()

    def set_controller_focus_visible(self, visible: bool):
        self._ctrl_focus_visible = visible
        self._ctrl_apply_focus()

    def controller_back(self) -> bool:
        '''B: leave the carousel's inner (thumbnail) mode first.'''
        g = self.media_gallery
        if self._ctrl_focused_widget is g and g.is_inner():
            g.set_inner(False)
            return True
        return False

    def controller_favorite(self):
        if self._mode == "game" and self._game_id:
            self._on_favorite_clicked()

    def controller_collection(self):
        if self._mode == "game" and self._game_id:
            self._on_add_to_collection_clicked(controller=True)

    _CTRL_NAMES = ("media_gallery", "fav_btn", "hide_btn", "track_versions_btn", "edit_versions_btn",
                   "edit_metadata_btn", "add_to_collection_btn", "remove_missing_btn", "install_btn",
                   "locate_btn", "launch_btn", "cogwheel_btn", "open_folder_btn",
                   "uninstall_btn", "wishlist_edit_btn", "wishlist_remove_btn",
                   "notes_edit_btn")

    def _ctrl_name_of(self, w):
        if w is None:
            return None
        if w is getattr(self, "completion_combo", None):
            return "completion_combo"
        for n in self._CTRL_NAMES:
            if getattr(self, n, None) is w:
                return n
        return None

    def _ctrl_restore_focus(self, name):
        if name:
            w = getattr(self, name, None)
            if w is not None and self._ctrl_find_position(self._ctrl_rows(), w) is not None:
                self._ctrl_focused_widget = w
        self._ctrl_apply_focus()

    def controller_scroll(self, delta: int):
        """Right-stick scroll (see controller.py) — applies to this page's
        own QScrollArea regardless of whether the D-pad focus ring is
        currently showing on it."""
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.value() + delta)
