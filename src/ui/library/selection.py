"""ui.library.selection — LibraryView: multi-select and bulk tile actions
(split from library_view.py, code unchanged)."""
from core.utils import safe_get as _safe_get
from PyQt6.QtCore import (
    Qt
)
import db
from ui.style import menu_style, preselect_first_action
from ui.library.filter import COMPLETION_FILTER_OPTIONS


class LibrarySelectionMixin:
    """Methods of LibraryView; mixed into it."""

    # ── Multi-Select & Bulk Tile Actions ─────────────────────────────────────

    def _selection_method(self) -> str:
        return db.get_setting("selection_method", "both")

    def _long_press_enabled(self) -> bool:
        return self._selection_method() in ("long_press", "both")

    def _modifier_enabled(self) -> bool:
        return self._selection_method() in ("modifier", "both")

    def _long_press_ms(self) -> int:
        try:
            return max(50, int(db.get_setting("selection_long_press_ms", "500")))
        except (TypeError, ValueError):
            return 500

    def _configured_modifier_flag(self):
        key = db.get_setting("selection_modifier_key", "ctrl")
        return {
            "ctrl": Qt.KeyboardModifier.ControlModifier,
            "alt":  Qt.KeyboardModifier.AltModifier,
            "meta": Qt.KeyboardModifier.MetaModifier,
        }.get(key, Qt.KeyboardModifier.ControlModifier)

    def _is_multi_select_active(self) -> bool:
        return self._multi_select_active

    def _is_game_selected(self, game_id: int) -> bool:
        return game_id in self._selected_game_ids

    def _on_tile_clicked(self, game_id: int, modifiers):
        """
        Single dispatch point for every tile click, routed here instead of
        straight to game_selected — what a click MEANS depends on whether
        multi-select is active and which modifier (if any) was held.
        """
        if self._multi_select_active:
            if modifiers & Qt.KeyboardModifier.ShiftModifier:
                self._range_select(game_id)
            else:
                self._toggle_selection(game_id)
            return
        if self._modifier_enabled() and (modifiers & self._configured_modifier_flag()):
            self._enter_multi_select(game_id)
            return
        entries = self._variant_entries(game_id)
        if len(entries) > 1:
            chosen = self._choose_variant(game_id, entries)
            if chosen is not None:
                self.game_selected.emit(chosen)
            return
        self.game_selected.emit(game_id)

    def _on_tile_long_press(self, game_id: int):
        if self._multi_select_active:
            # Already selecting — a long-press on another tile is just as
            # useful as a plain toggle-click here, so treat it the same
            # rather than no-op-ing.
            self._toggle_selection(game_id)
            return
        self._enter_multi_select(game_id)

    def _on_tile_bulk_menu_requested(self, game_id: int, global_pos):
        self._show_bulk_menu(global_pos)

    def _enter_multi_select(self, game_id: int):
        self._multi_select_active = True
        self._selected_game_ids = {game_id}
        self._last_selected_game_id = game_id
        self._sync_tile_selection_visuals()
        self._update_selection_bar()

    def _toggle_selection(self, game_id: int):
        if game_id in self._selected_game_ids:
            self._selected_game_ids.discard(game_id)
        else:
            self._selected_game_ids.add(game_id)
        self._last_selected_game_id = game_id
        if not self._selected_game_ids:
            self._exit_multi_select()
            return
        self._sync_tile_selection_visuals()
        self._update_selection_bar()

    def _range_select(self, game_id: int):
        """Shift+click while in multi-select — select every game between
        the last-interacted tile and this one, in the currently filtered
        order. Falls back to a plain toggle if there's no usable anchor
        (first click after entering multi-select some other way, or the
        anchor scrolled out of the current filtered set entirely)."""
        ids_in_order = [g["id"] for g in self._filtered]
        if (self._last_selected_game_id is None
                or self._last_selected_game_id not in ids_in_order
                or game_id not in ids_in_order):
            self._toggle_selection(game_id)
            return
        i1 = ids_in_order.index(self._last_selected_game_id)
        i2 = ids_in_order.index(game_id)
        lo, hi = min(i1, i2), max(i1, i2)
        for gid in ids_in_order[lo:hi + 1]:
            self._selected_game_ids.add(gid)
        self._last_selected_game_id = game_id
        self._sync_tile_selection_visuals()
        self._update_selection_bar()

    def _clear_selection(self):
        self._exit_multi_select()

    def _exit_multi_select(self):
        had_selection = bool(self._selected_game_ids) or self._multi_select_active
        self._multi_select_active = False
        self._selected_game_ids = set()
        self._last_selected_game_id = None
        if had_selection:
            self._sync_tile_selection_visuals()
            self._update_selection_bar()

    def _sync_tile_selection_visuals(self):
        for gid, tile in self._tiles_by_game_id.items():
            tile.set_selected(gid in self._selected_game_ids)

    def _update_selection_bar(self):
        n = len(self._selected_game_ids)
        if self._multi_select_active and n > 0:
            self.selection_count_lbl.setText(f"{n} selected")
            self.selection_bar.show()
        else:
            self.selection_bar.hide()

    def _on_selection_actions_clicked(self):
        pos = self.selection_actions_btn.mapToGlobal(
            self.selection_actions_btn.rect().bottomLeft())
        self._show_bulk_menu(pos)

    # ── Bulk actions ──────────────────────────────────────────────────────

    def _show_bulk_menu(self, global_pos, controller: bool = False):
        from PyQt6.QtWidgets import QMenu

        game_ids = set(self._selected_game_ids)
        if not game_ids:
            return
        games = [g for g in self._all_games if g["id"] in game_ids]
        n = len(game_ids)

        menu = QMenu(self)
        header_action = menu.addAction(f"{n} game{'s' if n != 1 else ''} selected")
        header_action.setEnabled(False)
        menu.addSeparator()

        # action -> what clicking it does
        handlers = {}
        self._bulk_menu_flags(menu, games, game_ids, handlers)
        self._bulk_menu_collections(menu, game_ids, handlers)
        menu.addSeparator()
        self._bulk_menu_status(menu, game_ids, handlers)
        handlers[menu.addAction("Add tag…")] = lambda: self._bulk_tag(game_ids, True)
        handlers[menu.addAction("Remove tag…")] = lambda: self._bulk_tag(game_ids, False)
        menu.addSeparator()
        from ui.library.library_tools import verify_games
        handlers[menu.addAction("Verify Archives…")] = lambda: verify_games(self, sorted(game_ids))
        handlers[menu.addAction("🔄  Refresh Metadata")] = lambda: (
            self.bulk_metadata_refresh_requested.emit(list(game_ids)),
            self._clear_selection())

        menu.setStyleSheet(menu_style())
        if controller:
            preselect_first_action(menu)
        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        handler = handlers.get(chosen)
        if handler is not None:
            handler()

    # ── bulk menu sections ────────────────────────────────────────────────────

    def _bulk_menu_flags(self, menu, games, game_ids, handlers):
        """Favorite / Hide — each offered only when some selected game can
        change that way."""
        def then_finish(fn):
            def run():
                fn()
                self._finish_bulk_action()
            return run

        any_not_fav    = any(not _safe_get(g, "is_favorite", 0) for g in games)
        any_fav        = any(_safe_get(g, "is_favorite", 0) for g in games)
        any_not_hidden = any(not _safe_get(g, "is_hidden", 0) for g in games)
        any_hidden     = any(_safe_get(g, "is_hidden", 0) for g in games)

        if any_not_fav:
            handlers[menu.addAction("☆  Add to Favorites")] = \
                lambda: self._bulk_add_favorites(game_ids)
        if any_fav:
            handlers[menu.addAction("★  Remove from Favorites")] = \
                then_finish(lambda: self._bulk_set_favorite(game_ids, False))
        if any_not_fav or any_fav:
            menu.addSeparator()

        if any_not_hidden:
            handlers[menu.addAction("⊘  Hide")] = \
                then_finish(lambda: self._bulk_set_hidden(game_ids, True))
        if any_hidden:
            handlers[menu.addAction("👁  Unhide")] = \
                then_finish(lambda: self._bulk_set_hidden(game_ids, False))
        if any_not_hidden or any_hidden:
            menu.addSeparator()

    def _bulk_menu_collections(self, menu, game_ids, handlers):
        """Add to Collection (tri-state labels), New Collection…, and Remove
        from the collection being viewed."""
        n = len(game_ids)
        add_coll_menu = menu.addMenu("➕  Add to Collection")
        collections = db.get_collections_for_tile_menu()
        # One membership lookup per selected game (not per game × per
        # collection).
        membership_by_game = {gid: db.get_collection_ids_for_game(gid) for gid in game_ids}
        for c in collections:
            count = sum(1 for gid in game_ids if c["id"] in membership_by_game[gid])
            if count == 0:
                label = c["name"]
            elif count == n:
                label = "✓  " + c["name"]
            else:
                # Mixed selection — some but not all of the selected games
                # are already in this collection. Clicking brings it to
                # "all in" (adds the missing ones) rather than "all out" —
                # the same convention a tri-state checkbox usually follows.
                label = f"◐  {c['name']}  ({count}/{n})"
            act = add_coll_menu.addAction(label)
            handlers[act] = (lambda cid=c["id"], all_in=(count == n):
                             self._bulk_toggle_collection(game_ids, cid, all_in))
        add_coll_menu.addSeparator()
        handlers[add_coll_menu.addAction("+ New Collection…")] = \
            lambda: self._bulk_new_collection(game_ids)

        if self._filter_state.collection is not None:
            act = menu.addAction(f"➖  Remove from {self.page_title.text()}")
            handlers[act] = lambda: self._bulk_remove_from_collection(
                game_ids, self._filter_state.collection)

    def _bulk_menu_status(self, menu, game_ids, handlers):
        status_menu = menu.addMenu("✓  Set Completion Status")
        for label, value in COMPLETION_FILTER_OPTIONS[1:]:   # skip "All Statuses"
            handlers[status_menu.addAction(label)] = \
                lambda v=value: self._bulk_set_status(game_ids, v)

    # ── bulk actions ──────────────────────────────────────────────────────────

    def _bulk_toggle_collection(self, game_ids, cid, all_in: bool):
        """All already in → take them all out; otherwise put them all in."""
        for gid in game_ids:
            if all_in:
                db.remove_game_from_collection(cid, gid)
            else:
                db.add_game_to_collection(cid, gid)
        self._finish_bulk_action(collections_touched=True)

    def _bulk_new_collection(self, game_ids):
        from PyQt6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, "New Collection", "Collection name:")
        name = name.strip()
        if ok and name:
            cid = db.create_collection(name)
            for gid in game_ids:
                db.add_game_to_collection(cid, gid)
            self._finish_bulk_action(collections_touched=True)

    def _bulk_remove_from_collection(self, game_ids, cid):
        for gid in game_ids:
            db.remove_game_from_collection(cid, gid)
        self._finish_bulk_action(collections_touched=True)

    def _bulk_tag(self, game_ids, adding):
        from PyQt6.QtWidgets import QInputDialog, QMessageBox
        name, ok = QInputDialog.getItem(self, "Add tag" if adding else "Remove tag",
            "Tag", [t["name"] for t in db.get_all_tags()], 0, adding)
        if not ok or not name.strip():
            return
        tag = db.get_or_create_tag(name)
        if tag["suppressed"]:
            if QMessageBox.question(self, "Hidden tag", "Reinstate this tag?") != QMessageBox.StandardButton.Yes:
                return
            db.reinstate_tag(tag["id"])
        for gid in game_ids:
            (db.add_tag_to_game if adding else db.remove_tag_from_game)(gid, tag["id"])
        self._finish_bulk_action()

    def _bulk_set_status(self, game_ids, status):
        for gid in game_ids:
            db.set_completion_status(gid, status)
        self._finish_bulk_action()

    def _bulk_add_favorites(self, game_ids: set):
        """
        Favorites and hidden are mutually exclusive (db.set_favorite()
        auto-unhides). Bulk-favoriting a selection that includes hidden
        games would silently unhide them, so — unlike bulk Hide, which
        already silently unfavorites elsewhere in the app with no warning —
        this direction gets a confirmation naming exactly how many hidden
        games are affected.
        """
        from PyQt6.QtWidgets import QMessageBox
        games = [g for g in self._all_games if g["id"] in game_ids]
        hidden_count = sum(1 for g in games if _safe_get(g, "is_hidden", 0))
        if hidden_count:
            reply = QMessageBox.question(
                self, "Add to Favorites",
                f"{hidden_count} hidden game{'s' if hidden_count != 1 else ''} in your "
                "selection will be automatically unhidden in order to be favorited. "
                "Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if reply != QMessageBox.StandardButton.Yes:
                return
        self._bulk_set_favorite(game_ids, True)
        self._finish_bulk_action()

    def _bulk_set_favorite(self, game_ids, value: bool):
        for gid in game_ids:
            db.set_favorite(gid, value)

    def _bulk_set_hidden(self, game_ids, value: bool):
        for gid in game_ids:
            db.set_hidden(gid, value)

    def _finish_bulk_action(self, collections_touched: bool = False):
        """
        Shared wrap-up for every bulk action except Refresh Metadata (which
        has its own async completion path — see bulk_metadata_refresh_requested).
        Clears the selection (a "select, act, done" workflow — see the
        feature's implementation notes) and tells MainWindow to reload.
        game_state_changed's game_id argument is ignored by MainWindow's
        handler (it just calls _load_library() unconditionally), so 0 is a
        safe filler here — same signal every single-tile favorite/hide
        action already reuses.
        """
        self._clear_selection()
        self.game_state_changed.emit(0)
        if collections_touched:
            self.collections_changed.emit()
