"""ui.library.collections — LibraryView: collection header, rename/lock, membership
changes and drag-to-reorder (split from library_view.py, code unchanged)."""
from ui.grid_reorder import (drop_index_at, move_item, paint_insert_line)
from PyQt6.QtCore import (
    Qt
)
import db
from ui.library.game_tile import _GAME_DRAG_MIME


class LibraryCollectionsMixin:
    """Methods of LibraryView; mixed into it."""

    # ── Collections / Playlists ──────────────────────────────────────────────

    def _refresh_collection_header(self):
        """
        Show/hide the Lock B toggle and the title's click-to-rename
        affordance based on whether a collection is currently active, and
        keep every live tile's drag-to-reorder state in sync with it.
        Called after anything that could change either (filter changes,
        set_page_title(), a lock toggle from the sidebar or the header).
        """
        fs = self._filter_state
        coll = db.get_collection(fs.collection) if fs.collection is not None else None
        self._smart_active = bool(coll and coll["rules"])
        if fs.collection is None or self._smart_active:
            self.collection_lock_btn.hide()
            self.page_title.setCursor(Qt.CursorShape.ArrowCursor)
            self.page_title.setToolTip("")
            self._update_tiles_drag_enabled()
            return

        locked = bool(coll["game_order_locked"]) if coll else False
        self.collection_lock_btn.setText(
            "🔒  Order Locked" if locked else "🔓  Order Unlocked")
        self.collection_lock_btn.setToolTip(
            "Click to unlock game reordering for this collection"
            if locked else
            "Click to lock game order for this collection")
        self.collection_lock_btn.show()

        self.page_title.setCursor(Qt.CursorShape.PointingHandCursor)
        self.page_title.setToolTip("Click to rename this collection")
        self._update_tiles_drag_enabled()

    def _on_title_clicked(self):
        """Library header title — click-to-rename, only meaningful while
        actively viewing a collection (see Collections / Playlists spec's
        'Collection Title / Rename' section)."""
        collection_id = self._filter_state.collection
        if collection_id is None:
            return
        from PyQt6.QtWidgets import QInputDialog
        coll = db.get_collection(collection_id)
        current_name = coll["name"] if coll else self.page_title.text()
        name, ok = QInputDialog.getText(
            self, "Rename Collection", "Name:", text=current_name)
        name = name.strip()
        if ok and name:
            db.rename_collection(collection_id, name)
            self.set_page_title(name)
            self.collections_changed.emit()

    def _on_collection_lock_btn_clicked(self):
        collection_id = self._filter_state.collection
        if collection_id is None:
            return
        coll = db.get_collection(collection_id)
        if not coll:
            return
        db.set_collection_game_order_locked(
            collection_id, not coll["game_order_locked"])
        self._refresh_collection_header()

    def _active_collection_info(self):
        """active_collection_fn contract for GameTile — see that class's
        docstring. Returns (collection_id, name) while a collection is
        being viewed, else (None, None)."""
        fs = self._filter_state
        if fs.collection is None or getattr(self, "_smart_active", False):
            return (None, None)
        return (fs.collection, self.page_title.text())

    def _on_collection_toggled(self, game_id: int, collection_id: int, now_in: bool):
        if now_in:
            db.add_game_to_collection(collection_id, game_id)
        else:
            db.remove_game_from_collection(collection_id, game_id)
        self.collections_changed.emit()
        if self._filter_state.collection == collection_id:
            self._rebuild(reset_scroll=False)

    def _on_collection_created_from_tile(self, game_id: int, name: str):
        db.create_collection_with_game(name, game_id)
        self.collections_changed.emit()

    def _on_removed_from_active_collection(self, game_id: int):
        collection_id = self._filter_state.collection
        if collection_id is None:
            return
        db.remove_game_from_collection(collection_id, game_id)
        self.collections_changed.emit()
        self._rebuild(reset_scroll=False)

    # ── Collections / Playlists — drag-and-drop in-collection reordering ────
    # Lock B target: reordering games WITHIN a collection. Implemented as
    # manual Qt drag-and-drop (QDrag/QMimeData) rather than a QAbstractItemView
    # drag mechanism, since the tile grid is virtualized — tiles are plain
    # child widgets positioned with setGeometry(), not a model/view — see
    # this file's module docstring. Only active while viewing a collection
    # that isn't Lock-B-locked (_collection_reorder_enabled()); everywhere
    # else tiles behave exactly as they did before this feature existed.

    def _collection_reorder_enabled(self) -> bool:
        fs = self._filter_state
        if fs.collection is None:
            return False
        if fs.sort != "custom":
            # Sort Library: drag-to-reorder only makes sense while actually
            # viewing the collection's own order. A non-custom sort is a
            # temporary view — the saved custom order underneath is left
            # untouched and reappears exactly as it was when the user
            # switches back to Custom Order (see _sort_games()'s no-op for
            # "custom" and Group B' in _filtered_games()).
            return False
        coll = db.get_collection(fs.collection)
        return bool(coll) and not bool(coll["game_order_locked"])

    def _update_tiles_drag_enabled(self):
        """Sync every currently-live tile's drag state with
        _collection_reorder_enabled() — called whenever that could have
        changed (filter switch, lock toggle) so a tile already on screen
        doesn't need to scroll out and back in to pick up the new state."""
        enabled = self._collection_reorder_enabled()
        for tile in self._tiles.values():
            tile.set_drag_enabled(enabled)

    def _drop_index_at(self, pos) -> int:
        """Canvas position -> 'insert before this index' in self._filtered."""
        return drop_index_at(
            pos, len(self._filtered), self._cols, self._row_h, self._tile_w,
            self.MARGIN_LEFT, self.MARGIN_TOP, self.COL_SPACING)

    def _on_canvas_drag_enter(self, event):
        if not self._collection_reorder_enabled() or not event.mimeData().hasFormat(_GAME_DRAG_MIME):
            event.ignore()
            return
        event.acceptProposedAction()

    def _on_canvas_drag_move(self, event):
        if not self._collection_reorder_enabled() or not event.mimeData().hasFormat(_GAME_DRAG_MIME):
            event.ignore()
            self._drag_insert_index = None
            self._stop_autoscroll()
            return
        event.acceptProposedAction()
        pos = event.position().toPoint()
        self._drag_insert_index = self._drop_index_at(pos)
        self._update_autoscroll(pos)
        self.canvas.update()

    def _on_canvas_drag_leave(self, event):
        self._drag_insert_index = None
        self._stop_autoscroll()
        self.canvas.update()

    def _on_canvas_drop(self, event):
        self._stop_autoscroll()
        collection_id = self._filter_state.collection

        if not self._collection_reorder_enabled() or not event.mimeData().hasFormat(_GAME_DRAG_MIME):
            event.ignore()
            self._drag_insert_index = None
            self.canvas.update()
            return

        try:
            dragged_game_id = int(bytes(event.mimeData().data(_GAME_DRAG_MIME)).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            event.ignore()
            self._drag_insert_index = None
            self.canvas.update()
            return

        current_order = [g["id"] for g in self._filtered]
        if dragged_game_id not in current_order:
            # Dropped a tile that isn't part of the currently-filtered
            # collection view at all (shouldn't normally happen — the
            # drag source is always one of these tiles) — no-op safely.
            event.ignore()
            self._drag_insert_index = None
            self.canvas.update()
            return

        current_order = move_item(
            current_order, dragged_game_id, self._drop_index_at(event.position().toPoint()))

        self._persist_collection_reorder(collection_id, current_order)

        event.acceptProposedAction()
        self._drag_insert_index = None
        self._rebuild(reset_scroll=False)

    def _persist_collection_reorder(self, collection_id: int, new_filtered_order: list):
        """
        Splice the just-reordered VISIBLE subsequence back into the
        collection's full stored order. Games excluded from view by another
        active filter (hidden, search, completion, etc.) never appear as
        drag targets, so their relative position must be left untouched —
        only the slots that held a visible game get overwritten, in the
        new order the user just dragged them into. Mirrors the same
        order-preserving-intersection idea _filtered_games() already uses
        the other direction (full order -> filtered view).
        """
        full = db.get_game_ids_in_collection(collection_id)
        visible_set = set(new_filtered_order)
        it = iter(new_filtered_order)
        result = [next(it) if gid in visible_set else gid for gid in full]
        db.reorder_games_in_collection(collection_id, result)

    def _paint_drag_indicator(self, canvas_widget):
        """Insertion line while a drag is over the canvas (see ReorderCanvas)."""
        paint_insert_line(
            canvas_widget, self._drag_insert_index, self._cols, self._tile_w,
            self._tile_h, self._row_h, self.MARGIN_LEFT, self.MARGIN_TOP,
            self.COL_SPACING)

    def _update_autoscroll(self, pos_in_canvas):
        """Start/stop/redirect the autoscroll timer based on how close the
        drag position is to the top/bottom edge of the scroll viewport —
        lets a drag reach rows currently scrolled out of view instead of
        being stuck wherever the drag started."""
        viewport = self.scroll.viewport()
        pos_in_viewport = self.canvas.mapTo(viewport, pos_in_canvas)
        y = pos_in_viewport.y()
        vp_h = viewport.height()

        if y < self._AUTOSCROLL_MARGIN:
            self._start_autoscroll(-1)
        elif y > vp_h - self._AUTOSCROLL_MARGIN:
            self._start_autoscroll(1)
        else:
            self._stop_autoscroll()

    def _start_autoscroll(self, direction: int):
        self._autoscroll_direction = direction
        if not self._autoscroll_timer.isActive():
            self._autoscroll_timer.start()

    def _stop_autoscroll(self):
        self._autoscroll_direction = 0
        self._autoscroll_timer.stop()

    def _autoscroll_tick(self):
        if self._autoscroll_direction == 0:
            self._stop_autoscroll()
            return
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.value() + self._autoscroll_direction * self._AUTOSCROLL_STEP)

    def _hide_status(self):
        self.status_bar.hide()
        self.status_changed.emit("", False)

    def show_status(self, message: str, timeout: int = 0):
        self.status_bar.setText(message)
        self.status_bar.show()
        self.status_changed.emit(message, True)
        self._status_timer.stop()
        if timeout:
            self._status_timer.start(timeout)

    def set_scan_running(self, running: bool):
        self._scan_running = running
        self.refresh_btn.setEnabled(not running)
        if running:
            self.refresh_btn.start_spin()
        else:
            self.refresh_btn.stop_spin()
