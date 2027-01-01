"""ui.detail.controller — GameDetailView: controller/gamepad navigation
(split from game_detail.py, code unchanged)."""
from PyQt6.QtWidgets import (
    QPushButton, QComboBox
)
from ui.style import COLORS
from ui.detail.detail_media import MediaGalleryWidget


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
        # the header's Install / Locate / Launch + cogwheel + Uninstall — top
        # of the page
        if self._mode == "game":
            row = [w for w in (self.install_btn, self.locate_btn, self.launch_btn,
                               self.manage_btn, self.cogwheel_btn, self.uninstall_btn) if ok(w)]
            if row:
                rows.append(row)
        # the media carousel (trailers play in place) — both modes
        if self.media_gallery.isVisibleTo(self) and self.media_gallery.has_items():
            rows.append([self.media_gallery])
        if self._mode == "game":
            if hasattr(self, "completion_combo"):
                rows.append([self.completion_combo])
            row = [w for w in (self.fav_btn, self.hide_btn) if ok(w)]
            if row:
                rows.append(row)
            for w in (self.track_versions_btn, self.edit_versions_btn, self.edit_metadata_btn,
                      self.add_to_collection_btn, self.remove_missing_btn):
                if ok(w):
                    rows.append([w])
            tools = [w for w in (self.compatibility_btn, self.profiles_btn) if ok(w)]
            if tools:
                rows.append(tools)
            if ok(self.open_folder_btn):
                rows.append([self.open_folder_btn])
        else:
            for w in (self.wishlist_edit_btn, self.wishlist_remove_btn):
                if ok(w):
                    rows.append([w])
        # (the info card's tracker-list chevrons are deliberately not
        # controller targets)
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
            # On a gold (accent) button — Install / Launch — a gold ring is
            # invisible; use white there.
            ring = "#ffffff" if f"background: {COLORS['accent']}" in base else COLORS["accent"]
            widget.setStyleSheet(
                base + mark + "\n%s { border: 2px solid %s; }" % (selector, ring))
        elif mark in widget.styleSheet():
            widget.setStyleSheet(base)

    def _ctrl_apply_focus(self):
        for row in self._ctrl_rows():
            for w in row:
                self._ctrl_style_widget(
                    w, self._ctrl_focus_visible and w is self._ctrl_focused_widget)
        if (self._ctrl_focus_visible and self._ctrl_focused_widget is not None
                and self.scroll.isAncestorOf(self._ctrl_focused_widget)):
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
        if g.player is not None and g.player.is_fullscreen():
            # fullscreen trailer: left/right seek, up/down volume
            if direction in ("left", "right"):
                g.player.seek_relative(-5 if direction == "left" else 5)
            else:
                g.player.change_volume(5 if direction == "up" else -5)
            return True
        pos = self._ctrl_find_position(rows, self._ctrl_focused_widget)
        if pos is None:
            self._ctrl_focused_widget = rows[0][0]
            self._ctrl_apply_focus()
            return True
        r, c = pos
        g_row = next((i for i, row in enumerate(rows) if row and row[0] is g), None)
        if self._ctrl_focused_widget is g:
            if g.is_inner():
                # Inside the thumbnails: left/right change the big preview.
                if direction in ("left", "right"):
                    return g.controller_step(-1 if direction == "left" else 1)
                return False
            if direction == "left":
                return False
            if direction == "right":
                # Outside: Right goes to the right-hand column (Completion
                # Status first) — the same place Down goes.
                direction = "down"
        if direction == "left":
            if c <= 0:
                # From the right-hand column (everything below the carousel)
                # Left goes back to the carousel.
                if g_row is not None and r > g_row:
                    self._ctrl_focused_widget = g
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
        g = self.media_gallery
        if g.player is not None and g.player.is_fullscreen():
            g.player.toggle_pause()
            return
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
        '''B: stop a playing trailer first (leaving fullscreen with it),
        then leave the carousel's inner (thumbnail) mode.'''
        g = self.media_gallery
        if g.stop_video():
            return True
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
                   "locate_btn", "launch_btn", "manage_btn", "cogwheel_btn", "open_folder_btn",
                   "uninstall_btn", "wishlist_edit_btn", "wishlist_remove_btn",
                   "compatibility_btn", "profiles_btn", "notes_edit_btn")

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
