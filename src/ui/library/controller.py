"""ui.library.controller — LibraryView: controller/gamepad navigation of the grid and
header (split from library_view.py, code unchanged)."""
from core.utils import safe_get as _safe_get
from typing import Optional
from PyQt6.QtCore import (
    Qt
)
import db
from ui.style import menu_style, preselect_first_action


class LibraryControllerMixin:
    """Methods of LibraryView; mixed into it."""

    # ── Controller Support (gamepad navigation) ───────────────────────────────
    # Driven by MainWindow (see its _on_ctrl_* handlers). Focus is a game_id
    # and grid math runs against self._filtered / self._cols, so it works
    # for every game in the filtered list — including rows that are
    # currently virtualized away — and scrolls the target into view.

    def controller_has_targets(self) -> bool:
        return bool(self._filtered)

    def _focus_index(self) -> Optional[int]:
        if self._focused_game_id is None:
            return None
        for i, g in enumerate(self._filtered):
            if g["id"] == self._focused_game_id:
                return i
        return None

    def _first_visible_index(self) -> int:
        """Index of the first tile in the top fully-visible row."""
        if self._row_h <= 0 or self._cols <= 0:
            return 0
        top = self.scroll.verticalScrollBar().value()
        row = max(0, -(-(top - self.MARGIN_TOP) // self._row_h))   # ceil div
        return min(row * self._cols, max(0, len(self._filtered) - 1))

    def _ensure_index_visible(self, idx: int):
        if self._cols <= 0 or self._row_h <= 0:
            return
        row = idx // self._cols
        bar = self.scroll.verticalScrollBar()
        if row == 0:
            if bar.value() > 0:
                bar.setValue(0)
            return
        pad = self.ROW_SPACING
        tile_top = self.MARGIN_TOP + row * self._row_h
        tile_bottom = tile_top + self._tile_h
        vp_h = self.scroll.viewport().height()
        top = bar.value()
        if tile_top - pad < top:
            bar.setValue(max(0, tile_top - pad))
        elif tile_bottom + pad > top + vp_h:
            bar.setValue(tile_bottom + pad - vp_h)

    def _set_focused_index(self, idx: int, ensure: bool = True):
        if not self._filtered or not (0 <= idx < len(self._filtered)):
            return
        new_id = self._filtered[idx]["id"]
        old_id = self._focused_game_id
        self._last_focus_idx = idx
        self._focused_game_id = new_id
        for gid in (old_id, new_id):
            tile = self._tiles_by_game_id.get(gid) if gid is not None else None
            if tile is not None:
                tile.set_focused(self._controller_focus_visible and gid == new_id)
        if ensure:
            self._ensure_index_visible(idx)

    def set_controller_focus_visible(self, visible: bool):
        """Show/hide the focus ring (content zone gained/lost controller focus)."""
        if visible and self.list_btn.isChecked():
            self.list_btn.setChecked(False)
        self._controller_focus_visible = visible
        if self._focused_game_id is not None:
            tile = self._tiles_by_game_id.get(self._focused_game_id)
            if tile is not None:
                tile.set_focused(visible)

    def controller_focus_default(self) -> bool:
        """Give the grid controller focus: keep the previously focused tile
        if it's still in the filtered list, else the first visible one."""
        if not self._filtered:
            return False
        if self.list_btn.isChecked():
            self.list_btn.setChecked(False)
        self._controller_focus_visible = True
        idx = self._focus_index()
        if idx is None:
            idx = self._first_visible_index()
        self._set_focused_index(idx)
        return True

    def controller_move(self, direction: str) -> bool:
        """Move focus one tile in `direction`. No wrap-around; a move that
        would leave the grid is ignored. Returns True if focus moved."""
        if not self._filtered:
            return False
        self._follow_scroll_focus()
        idx = self._focus_index()
        if idx is None:
            return self.controller_focus_default()
        n, cols = len(self._filtered), max(1, self._cols)
        target = None
        if direction == "left":
            if idx % cols > 0:
                target = idx - 1
        elif direction == "right":
            if idx % cols < cols - 1 and idx + 1 < n:
                target = idx + 1
        elif direction == "up":
            if idx - cols >= 0:
                target = idx - cols
        elif direction == "down":
            if idx + cols < n:
                target = idx + cols
            elif idx // cols < (n - 1) // cols:
                target = n - 1   # row below exists but is shorter — clamp to its last tile
        if target is None:
            return False
        self._set_focused_index(target)
        return True

    def controller_activate(self):
        """A / Cross — same as clicking the focused tile (opens the detail
        page, or toggles selection while multi-select is active)."""
        if self._focused_game_id is None or self._focus_index() is None:
            return
        self._on_tile_clicked(self._focused_game_id, Qt.KeyboardModifier.NoModifier)

    def controller_context_menu(self):
        """Y / Triangle — the focused tile's right-click menu (or the bulk
        menu, if that tile is part of an active multi-selection)."""
        gid = self._focused_game_id
        if gid is None:
            return
        tile = self._tiles_by_game_id.get(gid)
        if tile is None:
            return
        pos = tile.mapToGlobal(tile.rect().center())
        if self._multi_select_active:
            if gid in self._selected_game_ids:
                self._show_bulk_menu(pos, controller=True)
            return
        tile.show_context_menu(pos, controller=True)

    def _follow_scroll_focus(self):
        """If the focused tile has scrolled off screen, move focus to the
        nearest on-screen tile in the same column (no scroll-back jump)."""
        idx = self._focus_index()
        if idx is None or self._cols <= 0 or self._row_h <= 0 or not self._filtered:
            return
        bar = self.scroll.verticalScrollBar()
        top = bar.value()
        vp_h = self.scroll.viewport().height()
        last_row_idx = max(0, self._total_rows - 1)
        first_full = max(0, -(-(top - self.MARGIN_TOP) // self._row_h))
        last_full = (top + vp_h - self._tile_h - self.MARGIN_TOP) // self._row_h
        if last_full < first_full:          # viewport shorter than one row
            first_full = last_full = max(0, (top - self.MARGIN_TOP) // self._row_h)
        first_full = min(first_full, last_row_idx)
        last_full = max(0, min(last_full, last_row_idx))
        row, col = divmod(idx, self._cols)
        if first_full <= row <= last_full:
            return
        new_row = first_full if row < first_full else last_full
        new_idx = min(new_row * self._cols + col, len(self._filtered) - 1)
        self._set_focused_index(new_idx, ensure=False)

    def _controller_target_ids(self):
        gid = self._focused_game_id
        if self._multi_select_active and self._selected_game_ids:
            return set(self._selected_game_ids)
        if gid is None or self._focus_index() is None:
            return set()
        return {gid}

    def _controller_anchor(self):
        tile = self._tiles_by_game_id.get(self._focused_game_id)
        if tile is not None:
            return tile.mapToGlobal(tile.rect().center())
        return self.mapToGlobal(self.rect().center())

    def controller_long_press(self):
        """A held — same as a mouse long-press on the focused tile."""
        gid = self._focused_game_id
        if gid is None or self._focus_index() is None:
            return
        self._on_tile_long_press(gid)

    def controller_favorite(self):
        """LT — toggle favorite on the focused tile (or the whole selection)."""
        ids = self._controller_target_ids()
        if not ids:
            return
        games = [g for g in self._all_games if g["id"] in ids]
        if not games:
            return
        any_not_fav = any(not _safe_get(g, "is_favorite", 0) for g in games)
        if self._multi_select_active:
            if any_not_fav:
                self._bulk_add_favorites(ids)
            else:
                self._bulk_set_favorite(ids, False)
                self._finish_bulk_action()
            return
        gid = next(iter(ids))
        db.set_favorite(gid, any_not_fav)
        self.show_status("★  Added to Favorites" if any_not_fav
                         else "☆  Removed from Favorites", timeout=2000)
        self.game_state_changed.emit(gid)

    def controller_collection(self):
        """RT — pick a collection for the focused tile (or whole selection)."""
        from PyQt6.QtWidgets import QMenu, QInputDialog
        ids = self._controller_target_ids()
        if not ids:
            return
        n = len(ids)
        membership = {gid: db.get_collection_ids_for_game(gid) for gid in ids}
        menu = QMenu(self)
        menu.setStyleSheet(menu_style())
        acts = {}
        for c in db.get_collections_for_tile_menu():
            count = sum(1 for gid in ids if c["id"] in membership[gid])
            if count == 0:
                label = c["name"]
            elif count == n:
                label = "✓  " + c["name"]
            else:
                label = "◐  %s  (%d/%d)" % (c["name"], count, n)
            acts[menu.addAction(label)] = (c["id"], count)
        if acts:
            menu.addSeparator()
        new_act = menu.addAction("+ New Collection…")
        preselect_first_action(menu)
        chosen = menu.exec(self._controller_anchor())
        if chosen is None:
            return
        touched = None
        if chosen == new_act:
            name, ok = QInputDialog.getText(self, "New Collection", "Collection name:")
            name = name.strip()
            if not (ok and name):
                return
            cid = db.create_collection(name)
            for gid in ids:
                db.add_game_to_collection(cid, gid)
            touched = cid
        else:
            cid, count = acts[chosen]
            for gid in ids:
                if count == n:
                    db.remove_game_from_collection(cid, gid)
                else:
                    db.add_game_to_collection(cid, gid)
            touched = cid
        if self._multi_select_active:
            self._finish_bulk_action(collections_touched=True)
            return
        self.collections_changed.emit()
        if self._filter_state.collection == touched:
            self._rebuild(reset_scroll=False)

    # ── Header zone (sort / search / notifications / refresh) ───────────
    _HDR_NAMES = ("sort", "search", "bell", "refresh")

    def _hdr_widgets(self):
        return [self.sort_combo, self.search_box,
                self.notification_bell, self.refresh_btn]

    def _position_header_ring(self):
        ring = getattr(self, "_hdr_ring", None)
        if ring is None or not getattr(self, "_hdr_visible", False):
            return
        target = self._hdr_widgets()[self._hdr_idx]
        ring.setGeometry(target.geometry().adjusted(-3, -3, 3, 3))
        ring.raise_()
        ring.show()

    def controller_header_set_visible(self, visible: bool):
        self._hdr_visible = visible
        if visible:
            self._position_header_ring()
        else:
            self._hdr_ring.hide()

    def controller_header_focus_item(self, name: str):
        if name in self._HDR_NAMES:
            self._hdr_idx = self._HDR_NAMES.index(name)
            self._position_header_ring()

    def controller_header_move(self, direction: str):
        step = -1 if direction == "left" else 1 if direction == "right" else 0
        self._hdr_idx = max(0, min(len(self._HDR_NAMES) - 1, self._hdr_idx + step))
        self._position_header_ring()

    def controller_header_activate(self):
        name = self._HDR_NAMES[self._hdr_idx]
        if name == "sort":
            self.sort_combo.showPopup()
        elif name == "search":
            self.search_box.setFocus()
        elif name == "bell":
            self._on_notification_bell_clicked()
            self._notification_panel.nav_select(0)
        elif name == "refresh":
            if not self._scan_running:
                self._on_refresh()

    def controller_back(self) -> bool:
        """B / Circle while on the library page. Clears an active
        multi-selection; returns True if it consumed the press."""
        if self._multi_select_active:
            self._clear_selection()
            return True
        return False

    def controller_scroll(self, delta: int):
        """Right-stick scroll (see controller.py). Independent of the
        D-pad focus ring above — scrolls the virtualized grid's viewport
        directly, which _on_scrolled() already turns into a visible-tile
        refresh the normal way."""
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.value() + delta)
        self._follow_scroll_focus()
