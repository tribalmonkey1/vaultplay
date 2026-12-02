"""ui.lib_selection — LibraryView: multi-select and bulk tile actions
(split from library_view.py, code unchanged)."""
from utils import safe_get as _safe_get
from PyQt6.QtCore import (
    Qt
)
import db
from ui.style import COLORS, menu_style, preselect_first_action
from ui.lib_filter import COMPLETION_FILTER_OPTIONS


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
        from PyQt6.QtWidgets import QMenu, QInputDialog

        game_ids = set(self._selected_game_ids)
        if not game_ids:
            return
        games = [g for g in self._all_games if g["id"] in game_ids]
        n = len(game_ids)

        any_not_fav    = any(not _safe_get(g, "is_favorite", 0) for g in games)
        any_fav        = any(_safe_get(g, "is_favorite", 0) for g in games)
        any_not_hidden = any(not _safe_get(g, "is_hidden", 0) for g in games)
        any_hidden     = any(_safe_get(g, "is_hidden", 0) for g in games)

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
            QMenu::item:disabled {{ color: {COLORS['text_muted']}; }}
            QMenu::separator {{ height: 1px; background: {COLORS['border']}; margin: 3px 8px; }}
        """)

        header_action = menu.addAction(f"{n} game{'s' if n != 1 else ''} selected")
        header_action.setEnabled(False)
        menu.addSeparator()

        fav_add_action    = menu.addAction("☆  Add to Favorites")    if any_not_fav    else None
        fav_remove_action = menu.addAction("★  Remove from Favorites") if any_fav       else None
        if fav_add_action or fav_remove_action:
            menu.addSeparator()

        hide_action   = menu.addAction("⊘  Hide")   if any_not_hidden else None
        unhide_action = menu.addAction("👁  Unhide") if any_hidden     else None
        if hide_action or unhide_action:
            menu.addSeparator()

        add_coll_menu = menu.addMenu("➕  Add to Collection")
        collections = db.get_collections_for_tile_menu()
        # One membership lookup per selected game (not per game × per
        # collection) — see the module's tri-state note below.
        membership_by_game = {gid: db.get_collection_ids_for_game(gid) for gid in game_ids}
        coll_actions = {}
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
            coll_actions[act] = c["id"]
        add_coll_menu.addSeparator()
        new_coll_action = add_coll_menu.addAction("+ New Collection…")

        remove_from_active_action = None
        if self._filter_state.collection is not None:
            remove_from_active_action = menu.addAction(
                f"➖  Remove from {self.page_title.text()}")

        menu.addSeparator()
        status_menu = menu.addMenu("✓  Set Completion Status")
        status_actions = {}
        for label, value in COMPLETION_FILTER_OPTIONS[1:]:   # skip "All Statuses"
            act = status_menu.addAction(label)
            status_actions[act] = value

        menu.addSeparator()
        refresh_meta_action = menu.addAction("🔄  Refresh Metadata")

        menu.setStyleSheet(menu_style())
        if controller:
            preselect_first_action(menu)
        chosen = menu.exec(global_pos)
        if chosen is None:
            return

        if chosen == fav_add_action:
            self._bulk_add_favorites(game_ids)
        elif chosen == fav_remove_action:
            self._bulk_set_favorite(game_ids, False)
            self._finish_bulk_action()
        elif chosen == hide_action:
            self._bulk_set_hidden(game_ids, True)
            self._finish_bulk_action()
        elif chosen == unhide_action:
            self._bulk_set_hidden(game_ids, False)
            self._finish_bulk_action()
        elif chosen == new_coll_action:
            name, ok = QInputDialog.getText(self, "New Collection", "Collection name:")
            name = name.strip()
            if ok and name:
                cid = db.create_collection(name)
                for gid in game_ids:
                    db.add_game_to_collection(cid, gid)
                self._finish_bulk_action(collections_touched=True)
        elif chosen in coll_actions:
            cid = coll_actions[chosen]
            count = sum(1 for gid in game_ids if cid in membership_by_game[gid])
            if count == n:
                for gid in game_ids:
                    db.remove_game_from_collection(cid, gid)
            else:
                for gid in game_ids:
                    db.add_game_to_collection(cid, gid)
            self._finish_bulk_action(collections_touched=True)
        elif remove_from_active_action is not None and chosen == remove_from_active_action:
            cid = self._filter_state.collection
            for gid in game_ids:
                db.remove_game_from_collection(cid, gid)
            self._finish_bulk_action(collections_touched=True)
        elif chosen in status_actions:
            status = status_actions[chosen]
            for gid in game_ids:
                db.set_completion_status(gid, status)
            self._finish_bulk_action()
        elif chosen == refresh_meta_action:
            self.bulk_metadata_refresh_requested.emit(list(game_ids))
            self._clear_selection()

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
