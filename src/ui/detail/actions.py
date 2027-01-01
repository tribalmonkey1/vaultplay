"""ui.detail.actions — GameDetailView: wishlist actions, tags, notes, and the Library
card (favorite, hide, completion, collections, edit metadata) (split from game_detail.py, code unchanged)."""
import logging
from PyQt6.QtWidgets import (
    QMessageBox
)
from PyQt6.QtCore import (
    QStringListModel
)
import db
from wishlist import wishlist_store
from ui.style import (COLORS, menu_style, preselect_first_action)
from ui.detail.widgets import _TagChip
log = logging.getLogger(__name__)


class GameDetailActionsMixin:
    """Methods of GameDetailView; mixed into it."""

    # ── Wishlist mode actions ────────────────────────────────────────────────

    def _on_wishlist_refresh_clicked(self):
        """Refresh Metadata for the wishlist item on this page; the page
        reloads when it's done (MainWindow, via wishlist_enrich.hub)."""
        if not self._wishlist_item_id:
            return
        from wishlist import wishlist_enrich
        if wishlist_enrich.refresh([self._wishlist_item_id]) is not None:
            self.wishlist_refresh_btn.setEnabled(False)
            self.wishlist_refresh_btn.setText("🔄  Refreshing…")

    def _on_wishlist_edit_clicked(self):
        if not self._wishlist_item_id:
            return
        item = wishlist_store.get_item(self._wishlist_item_id)
        if not item:
            return
        from ui.wishlist.wishlist_dialog import WishlistItemDialog
        dlg = WishlistItemDialog(item=item, parent=self)
        dlg.saved.connect(self._on_wishlist_item_saved)
        dlg.exec()

    def _on_wishlist_item_saved(self, item_id: str):
        self.load_wishlist_item(item_id)
        self.wishlist_changed.emit()

    def _on_wishlist_remove_clicked(self):
        if not self._wishlist_item_id:
            return
        item = wishlist_store.get_item(self._wishlist_item_id)
        title = item.get("title") if item else "this item"
        reply = QMessageBox.question(
            self, "Remove from Wishlist",
            f"Remove '{title}' from your wishlist?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if reply != QMessageBox.StandardButton.Yes:
            return
        wishlist_store.remove_item(self._wishlist_item_id)
        self.wishlist_changed.emit()
        # The item no longer exists to display — same "hand off to
        # whichever page opened this one" back-routing a normal back-button
        # click uses (MainWindow._on_detail_back() sends this to the
        # Wishlist page, which refreshes itself on becoming visible again).
        self.back_requested.emit()

    def _refresh_tags_display(self):
        """Rebuild the tag chip row and the add-tag autocomplete list from
        DB for whichever game is currently loaded. Called after load_game()
        and after any add/remove so the card reflects the current state
        without a full page reload."""
        while self.tags_chip_layout.count():
            item = self.tags_chip_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        try:
            current_tags = db.get_tags_for_game(self._game_id) if self._game_id else []
        except Exception:
            current_tags = []

        self.tags_empty_lbl.setVisible(not current_tags)
        self.tags_scroll.setVisible(bool(current_tags))

        for tag in current_tags:
            chip = _TagChip(tag["id"], tag["name"])
            chip.setToolTip(("My tag   " if tag["personal"] else "") + tag["sources"].replace(",", ", "))
            chip.filtered.connect(self._filter_tag)
            chip.remove_clicked.connect(self._on_tag_remove_clicked)
            self.tags_chip_layout.addWidget(chip)
        self.tags_chip_layout.addStretch()

        try:
            all_names = [t["name"] for t in db.get_all_tags()]
        except Exception:
            all_names = []
        self._tag_completer.setModel(None)
        self._tag_completer.setModel(QStringListModel(all_names, self._tag_completer))

    def _filter_tag(self, tid):
        sidebar = self.window().sidebar
        self.window()._load_library(reset_scroll=False)
        sidebar._active_tag_ids.clear()
        sidebar._on_tag_toggled(tid, True)
        sidebar.update_tags(db.get_all_tags())

    def _on_tag_add(self):
        if not self._game_id:
            return
        name = self.tag_input.text().strip()
        if not name:
            return
        tag = db.get_or_create_tag(name, auto_import=False)
        if not tag:
            return
        if tag["suppressed"]:
            from PyQt6.QtWidgets import QMessageBox
            if QMessageBox.question(self, "Hidden tag", "Reinstate this tag for the library?") != QMessageBox.StandardButton.Yes:
                return
            db.reinstate_tag(tag["id"])
        db.add_tag_to_game(self._game_id, tag["id"])
        self.tag_input.clear()
        self._refresh_tags_display()
        self.install_finished.emit(self._game_id)

    def _on_tag_remove_clicked(self, tag_id: int):
        if not self._game_id:
            return
        from PyQt6.QtWidgets import QMenu
        from PyQt6.QtGui import QCursor
        menu = QMenu(self)
        hide = menu.addAction("Hide for this game")
        keep = menu.addAction("Keep as my tag")
        everywhere = menu.addAction("Hide everywhere…")
        chosen = menu.exec(QCursor.pos())
        if chosen == hide:
            db.remove_tag_from_game(self._game_id, tag_id)
        elif chosen == keep:
            db.add_tag_to_game(self._game_id, tag_id)
        elif chosen == everywhere:
            from PyQt6.QtWidgets import QMessageBox
            if QMessageBox.question(self, "Hide tag", "Remove this tag from all games and block future imports?") != QMessageBox.StandardButton.Yes:
                return
            db.delete_tag(tag_id)
        else:
            return
        self._refresh_tags_display()
        self.install_finished.emit(self._game_id)

    def _on_notes_edit_save_clicked(self):
        """
        Toggle button: Edit switches the notes field to editable; Save
        persists the current text and switches back to read-only. Save
        target depends on mode: a real game writes through db.set_notes()
        (empty/whitespace-only saves as NULL — see that function); a
        wishlist item writes through wishlist_store.update_item() instead
        (empty saves as "" — wishlist_store.py's own convention, see
        update_item()'s docstring).
        """
        if self.notes_edit.isReadOnly():
            self.notes_edit.setReadOnly(False)
            self.notes_edit.setFocus()
            self.notes_edit_btn.setText("💾  Save")
        else:
            text = self.notes_edit.toPlainText()
            if self._mode == "wishlist" and self._wishlist_item_id:
                wishlist_store.update_item(self._wishlist_item_id, notes=text)
                self.wishlist_changed.emit()
            elif self._mode == "game" and self._game_id is not None:
                db.set_notes(self._game_id, text)
            self.notes_edit.setReadOnly(True)
            self.notes_edit_btn.setText("✎  Edit")

    def _update_library_buttons(self, game):
        """Sync fav_btn and hide_btn labels/styles with current game_state."""
        try:
            is_fav    = bool(game["is_favorite"]) if "is_favorite" in game.keys() else False
            is_hidden = bool(game["is_hidden"])   if "is_hidden"   in game.keys() else False
        except (TypeError, KeyError):
            gs = db.get_game_state(self._game_id)
            is_fav    = bool(gs["is_favorite"]) if gs else False
            is_hidden = bool(gs["is_hidden"])   if gs else False

        # Favorite button
        if is_fav:
            self.fav_btn.setText("★  Unfavorite")
            self.fav_btn.setStyleSheet(f"""
                QPushButton {{
                    background: rgba(232,199,106,0.12);
                    border: 1px solid rgba(232,199,106,0.5);
                    border-radius: 8px;
                    color: {COLORS['accent']};
                    padding: 7px 10px;
                    font-weight: 600;
                }}
                QPushButton:hover {{
                    background: rgba(232,199,106,0.20);
                }}
            """)
        else:
            self.fav_btn.setText("☆  Favorite")
            self.fav_btn.setStyleSheet(f"""
                QPushButton {{
                    background: {COLORS['surface2']};
                    border: 1px solid {COLORS['border']};
                    border-radius: 8px;
                    color: {COLORS['text_muted']};
                    padding: 7px 10px;
                }}
                QPushButton:hover {{
                    color: {COLORS['accent']};
                    border-color: rgba(232,199,106,0.4);
                    background: rgba(232,199,106,0.06);
                }}
            """)

        # Hide button
        if is_hidden:
            self.hide_btn.setText("👁  Unhide")
            self.hide_btn.setStyleSheet(f"""
                QPushButton {{
                    background: rgba(107,114,128,0.15);
                    border: 1px solid rgba(107,114,128,0.4);
                    border-radius: 8px;
                    color: {COLORS['text_dim']};
                    padding: 7px 10px;
                    font-weight: 600;
                }}
                QPushButton:hover {{
                    background: rgba(107,114,128,0.25);
                    color: {COLORS['text']};
                }}
            """)
        else:
            self.hide_btn.setText("⊘  Hide")
            self.hide_btn.setStyleSheet(f"""
                QPushButton {{
                    background: {COLORS['surface2']};
                    border: 1px solid {COLORS['border']};
                    border-radius: 8px;
                    color: {COLORS['text_muted']};
                    padding: 7px 10px;
                }}
                QPushButton:hover {{
                    color: {COLORS['text_dim']};
                    background: {COLORS['surface3']};
                }}
            """)

    def _on_favorite_clicked(self):
        if not self._game_id:
            return
        gs = db.get_game_state(self._game_id)
        currently_fav = bool(gs["is_favorite"]) if gs else False
        db.set_favorite(self._game_id, not currently_fav)
        # Reload detail view and notify main window
        self.load_game(self._game_id)
        self.install_finished.emit(self._game_id)

    def _on_hide_clicked(self):
        if not self._game_id:
            return
        gs = db.get_game_state(self._game_id)
        currently_hidden = bool(gs["is_hidden"]) if gs else False
        db.set_hidden(self._game_id, not currently_hidden)
        # Reload detail view and notify main window
        self.load_game(self._game_id)
        self.install_finished.emit(self._game_id)

    def _on_completion_status_changed(self, index: int):
        """
        Persist the dropdown's new value to game_state.completion_status.
        Does NOT call load_game() here — that would rebuild (and briefly
        re-emit currentIndexChanged on) the very combo the user just
        interacted with. install_finished is reused as the general
        "something changed, refresh library" signal (same pattern as
        favorite/hide above) so sidebar counts and any Group D filter
        elsewhere pick up the change without touching this page's own
        widgets.
        """
        if not self._game_id:
            return
        status = self.completion_combo.currentData()
        if not status:
            return
        try:
            db.set_completion_status(self._game_id, status)
            self.play_summary.setText(self._play_details + self.completion_combo.currentText())
        except Exception as e:
            log.warning("Could not set completion status for game %d: %s",
                       self._game_id, e)
            return
        self.install_finished.emit(self._game_id)

    def _on_remove_missing_clicked(self):
        """Remove a game whose folder/file is gone from the NAS."""
        if not self._game_id:
            return
        from PyQt6.QtWidgets import QMessageBox
        game = db.get_game(self._game_id)
        if not game:
            return
        title = game["title"] or game["display_name"] or game["folder_name"]
        msg = (f"Remove “{title}” from your library?\n\n"
               "Restore it anytime in Settings → Scan & Cache → Recently Removed. "
               "Files and personal data are kept.")
        if game["is_installed"]:
            msg += ("\n\nIt's still installed: the installed files stay on disk, but "
                    "VaultPlay will no longer list or launch it. To delete the files, "
                    "use Uninstall first.")
        reply = QMessageBox.question(
            self, "Remove from Library", msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if reply != QMessageBox.StandardButton.Yes:
            return
        gid = self._game_id
        from library import library_tools
        library_tools.remove([gid])
        self.install_finished.emit(gid)   # MainWindow reloads the library + counts
        self.back_requested.emit()

    def _on_edit_versions_clicked(self):
        """Edit the NAS / installed version (and build) by hand."""
        if not self._game_id:
            return
        from ui.tracking.version_edit_dialog import VersionEditDialog
        dlg = VersionEditDialog(self._game_id, parent=self)
        if dlg.exec() == VersionEditDialog.DialogCode.Accepted:
            self.load_game(self._game_id)

    def _on_track_versions_clicked(self):
        """Open the VersionTrackerDialog for this game."""
        if not self._game_id:
            return
        from ui.tracking.version_tracker_dialog import VersionTrackerDialog
        dlg = VersionTrackerDialog(self._game_id, parent=self)
        dlg.versions_updated.connect(lambda gid: self.load_game(gid))
        dlg.exec()

    def _on_edit_metadata_clicked(self):
        """Open the EditMetadataDialog for this game."""
        if not self._game_id:
            return
        from ui.catalog.edit_metadata_dialog import EditMetadataDialog
        dlg = EditMetadataDialog(self._game_id, parent=self)
        dlg.saved.connect(self._on_metadata_edited)
        dlg.exec()

    def _on_metadata_edited(self, game_id: int):
        """
        Reload this page and notify the main window to refresh the library —
        same pattern _on_completion_status_changed()/_on_cogwheel_changed()
        already use for "something changed elsewhere, refresh everything."
        """
        self.load_game(game_id)
        self.install_finished.emit(game_id)

    def _on_add_to_collection_clicked(self, _checked=False, controller=False):
        """
        Library Card's "Add to Collection…" button — same submenu content
        as GameTile's right-click "Add to Collection" (checkmarks per
        collection + inline "+ New Collection…"), popped up under the
        button since the game detail page has no context-menu surface to
        piggyback on the way the tile grid does.
        """
        if not self._game_id:
            return
        from PyQt6.QtWidgets import QMenu, QInputDialog
        menu = QMenu(self)
        member_ids = db.get_collection_ids_for_game(self._game_id)
        collections = db.get_collections_for_tile_menu()
        actions = {}
        for c in collections:
            is_member = c["id"] in member_ids
            label = ("✓  " if is_member else "") + c["name"]
            act = menu.addAction(label)
            actions[act] = (c["id"], is_member)
        menu.addSeparator()
        new_action = menu.addAction("+ New Collection…")
        menu.setStyleSheet(menu_style())
        if controller:
            preselect_first_action(menu)

        chosen = menu.exec(self.add_to_collection_btn.mapToGlobal(
            self.add_to_collection_btn.rect().bottomLeft()))

        if chosen == new_action:
            name, ok = QInputDialog.getText(self, "New Collection", "Collection name:")
            name = name.strip()
            if ok and name:
                db.create_collection_with_game(name, self._game_id)
                self.collections_changed.emit()
        elif chosen in actions:
            collection_id, was_member = actions[chosen]
            if was_member:
                db.remove_game_from_collection(collection_id, self._game_id)
            else:
                db.add_game_to_collection(collection_id, self._game_id)
            self.collections_changed.emit()
