"""ui.library.grid — LibraryView: the virtualized tile grid, cover cache and the
Currently Playing overlay (split from library_view.py, code unchanged)."""
from core.utils import safe_get as _safe_get
import logging
from typing import Optional
from PyQt6.QtCore import (
    QTimer
)
from PyQt6.QtGui import QPixmap
import db
from ui.library.game_tile import GameTile
from ui.library.game_tile import CoverImageLoader
from ui.library.game_tile import tile_width, footer_height
from ui.library.game_tile import _build_cover_pixmap
log = logging.getLogger(__name__)


class LibraryGridMixin:
    """Methods of LibraryView; mixed into it."""

    # ── Virtualized grid ──────────────────────────────────────────────────────

    def _rebuild(self, reset_scroll: bool = False):
        """
        Full refilter + regeometry pass. Called on load, filter/search change,
        tile-size change, and column-count-affecting resizes.

        Computes the canvas size for the ENTIRE filtered list up front (so
        the scrollbar range is correct immediately), clears any currently
        live tiles, then populates only the tiles that fall in the current
        viewport (+ buffer).
        """
        self._filtered = self._filtered_games()
        self.match_count.setText(str(len(self._filtered)))
        self.match_count.setToolTip("Visible games. The sidebar counts each platform copy separately.")
        self.list_btn.setText("▦  Grid" if self.list_btn.isChecked() else "☷  List")
        if not self.zoom_timer.isActive() and not self.zoom.isSliderDown():
            self.zoom.blockSignals(True)
            self.zoom.setValue(tile_width())
            self.zoom.blockSignals(False)
        # Update tiles share one setting for the whole grid, including tiles
        # created later while scrolling through this filter.
        self._show_update_versions = self._update_versions_enabled()

        if (self._focused_game_id is not None
                and not any(g["id"] == self._focused_game_id for g in self._filtered)):
            # e.g. a game was un-favorited inside the Favorites view: land on
            # the tile now occupying that spot instead of losing the ring.
            if self._controller_focus_visible and self._filtered:
                near = min(getattr(self, "_last_focus_idx", 0), len(self._filtered) - 1)
                self._focused_game_id = self._filtered[near]["id"]
            else:
                self._focused_game_id = None

        if not self._filtered:
            self._clear_tiles()
            if self._filter_state.collection is not None:
                # Distinguish "nothing in this collection at all" from
                # "this collection has games, but none pass the other
                # active filters (search, completion, hidden, etc.)" —
                # per spec these are two different messages.
                if db.get_collection_game_count(self._filter_state.collection) == 0:
                    self.empty_label.setText("No games in this collection yet.")
                else:
                    self.empty_label.setText(
                        "No games in this collection match the current filters."
                    )
            elif self._filter_state.search:
                self.empty_label.setText(
                    self._search_empty_message(self._filter_state.search))
            else:
                self.empty_label.setText(
                    "No games found.\n"
                    "Use Add Installed or choose a library folder in Settings."
                )
            self._content_stack.setCurrentWidget(self._empty_page)
            return

        if self.list_btn.isChecked():
            self._render_list(reset_scroll)
            return
        self._content_stack.setCurrentWidget(self.scroll)

        self._tile_w = tile_width()
        self._tile_h = int(self._tile_w * 1.5) + footer_height()
        from ui import scaling
        style_key = (self._tile_w, scaling.tile_signature())
        self._row_h  = self._tile_h + self.ROW_SPACING

        # (keyed on the tile scales too: a tile's fonts and footer are fixed
        # in __init__ as well)
        if self._pool_tile_w is not None and self._pool_tile_w != style_key:
            # Pooled tiles were built at the old tile size (GameTile locks
            # its size in __init__) — they can't be resized via _apply_game,
            # so drop them rather than risk handing out a wrong-size tile.
            for tile in self._tile_pool:
                tile.deleteLater()
            self._tile_pool.clear()
        self._pool_tile_w = style_key

        if self._cover_cache_tile_w != self._tile_w:
            # Cached pixmaps are scaled/cropped for the old tile width —
            # wrong size to reuse, so drop them rather than risk showing a
            # mis-scaled cover.
            self._cover_cache.clear()
            self._cover_cache_tile_w = self._tile_w

        avail_w    = max(1, self.scroll.viewport().width()
                          - self.MARGIN_LEFT - self.MARGIN_RIGHT)
        self._cols = max(1, (avail_w + self.COL_SPACING)
                          // (self._tile_w + self.COL_SPACING))
        self._total_rows = -(-len(self._filtered) // self._cols)  # ceil div

        canvas_w = self.scroll.viewport().width()
        canvas_h = (self.MARGIN_TOP
                    + self._total_rows * self._tile_h
                    + max(0, self._total_rows - 1) * self.ROW_SPACING
                    + self.MARGIN_BOTTOM)
        self.canvas.setFixedSize(canvas_w, canvas_h)

        self._clear_tiles()
        if reset_scroll:
            self.scroll.verticalScrollBar().setValue(0)

        self._update_visible_tiles()
        if self._controller_focus_visible and self._focused_game_id is not None:
            # e.g. returning from the detail page rebuilds the grid and
            # resets scroll — keep the controller-focused tile on screen.
            idx = self._focus_index()
            if idx is not None:
                self._ensure_index_visible(idx)

    def _clear_tiles(self):
        """
        Used on full rebuild (filter change, tile-size change, column-count
        change) where every tile position is about to be recomputed anyway.
        Sends everything to the pool rather than destroying it outright, so
        a filter switch doesn't throw away perfectly reusable widgets.
        """
        for tile in self._tiles.values():
            self._release_tile(tile)
        self._tiles.clear()

    def _release_tile(self, tile: "GameTile"):
        """Hide a tile and either pool it for reuse or destroy it if the pool is full."""
        tile.hide()
        tile.set_focused(False)
        self._tiles_by_game_id.pop(tile.game_id, None)
        # A tile's size is fixed when it's built, so one built for another tile
        # size must never be pooled (after a tile-size change the old on-screen
        # tiles are released here, after _rebuild() has already emptied the pool).
        if (tile.tile_width == self._tile_w and tile.style_key == self._pool_tile_w[1]
                and len(self._tile_pool) < self._TILE_POOL_MAX):
            self._tile_pool.append(tile)
        else:
            tile.deleteLater()

    def _on_scrolled(self, _value: int):
        if not self._filtered:
            return
        if self._scroll_update_pending:
            return
        self._scroll_update_pending = True
        QTimer.singleShot(0, self._deferred_scroll_update)

    def _deferred_scroll_update(self):
        self._scroll_update_pending = False
        if self._filtered:
            self._update_visible_tiles()

    def _tile_pos(self, index: int) -> tuple[int, int]:
        row = index // self._cols
        col = index % self._cols
        x = self.MARGIN_LEFT + col * (self._tile_w + self.COL_SPACING)
        y = self.MARGIN_TOP + row * self._row_h
        return x, y

    def _update_visible_tiles(self):
        """
        Diff the currently-live tile pool against the index range implied by
        the current scroll position (+ BUFFER_ROWS on each side). Tiles that
        fell out of range are deleted; tiles newly in range are created.
        """
        if self.list_btn.isChecked() or not self._filtered or self._cols <= 0 or self._row_h <= 0:
            return

        vp_top    = self.scroll.verticalScrollBar().value()
        vp_height = self.scroll.viewport().height()
        vp_bottom = vp_top + vp_height

        first_row = max(0, (vp_top - self.MARGIN_TOP) // self._row_h - self.BUFFER_ROWS)
        last_row  = (vp_bottom - self.MARGIN_TOP) // self._row_h + self.BUFFER_ROWS
        last_row  = min(self._total_rows - 1, max(int(first_row), int(last_row)))
        first_row = min(int(first_row), last_row)

        first_index = first_row * self._cols
        last_index  = min(len(self._filtered) - 1, (last_row + 1) * self._cols - 1)

        wanted = set(range(first_index, last_index + 1)) if last_index >= first_index else set()

        # Return tiles that scrolled out of range to the pool
        for idx in list(self._tiles.keys()):
            if idx not in wanted:
                self._release_tile(self._tiles.pop(idx))

        # Populate tiles that scrolled into range — reuse a pooled tile
        # (just rebinds its content, no widget construction) when one is
        # available, only building a fresh GameTile as a last resort.
        for idx in sorted(wanted):
            if idx in self._tiles:
                continue
            game = self._filtered[idx]

            tile = None
            while self._tile_pool and tile is None:
                tile = self._tile_pool.pop()
                if (tile.tile_width != self._tile_w        # built for another size
                        or tile.style_key != self._pool_tile_w[1]):
                    tile.deleteLater()
                    tile = None
            if tile is not None:
                tile._apply_game(game)
            else:
                tile = GameTile(game, self._tile_w, parent=self.canvas,
                                is_playing_fn=self._is_game_playing,
                                active_collection_fn=self._active_collection_info,
                                is_selected_fn=self._is_game_selected,
                                multi_select_active_fn=self._is_multi_select_active,
                                long_press_enabled_fn=self._long_press_enabled,
                                long_press_ms_fn=self._long_press_ms,
                                variants_fn=self._variant_entries,
                                copy_label_fn=self._copy_label)
                tile.clicked.connect(self._on_tile_clicked)
                tile.long_press_triggered.connect(self._on_tile_long_press)
                tile.bulk_menu_requested.connect(self._on_tile_bulk_menu_requested)
                tile.state_changed.connect(self.game_state_changed)
                tile.track_versions.connect(self.track_versions_requested)
                tile.edit_metadata.connect(self.edit_metadata_requested)
                tile.refresh_metadata.connect(
                    lambda gid: self.bulk_metadata_refresh_requested.emit([gid]))
                tile.collection_toggled.connect(self._on_collection_toggled)
                tile.collection_created.connect(self._on_collection_created_from_tile)
                tile.removed_from_active_collection.connect(
                    self._on_removed_from_active_collection)

            tile.set_version_strip(self._update_strip_text(game, enabled=self._show_update_versions))
            x, y = self._tile_pos(idx)
            tile.setGeometry(x, y, self._tile_w, self._tile_h)
            tile.set_drag_enabled(self._collection_reorder_enabled())
            tile.show()
            self._tiles[idx] = tile
            self._tiles_by_game_id[tile.game_id] = tile
            tile.set_focused(self._controller_focus_visible
                             and tile.game_id == self._focused_game_id)

            cached_pixmap = self._cover_cache_get(game["id"])
            if cached_pixmap is not None:
                tile.set_cover_pixmap(cached_pixmap)
            else:
                cover_url = _safe_get(game, "cover_url")
                if cover_url:
                    loader = CoverImageLoader(game["id"], cover_url)
                    loader.signals.loaded.connect(self._on_image_loaded)
                    self._pool.start(loader)

    def _cover_cache_get(self, game_id: int) -> Optional[QPixmap]:
        pix = self._cover_cache.pop(game_id, None)
        if pix is not None:
            self._cover_cache[game_id] = pix   # re-insert → most-recently-used
        return pix

    def _cover_cache_put(self, game_id: int, pixmap: QPixmap):
        self._cover_cache[game_id] = pixmap
        if len(self._cover_cache) > self._COVER_CACHE_MAX:
            # dicts preserve insertion order — the first key is the
            # least-recently-used one thanks to the re-insert in
            # _cover_cache_get() above.
            self._cover_cache.pop(next(iter(self._cover_cache)))

    def _on_image_loaded(self, game_id: int, local_path: str):
        pixmap = _build_cover_pixmap(local_path, self._tile_w)
        if pixmap is None:
            return
        self._cover_cache_put(game_id, pixmap)
        tile = self._tiles_by_game_id.get(game_id)
        if tile is not None:
            tile.set_cover_pixmap(pixmap)

    # ── Currently Playing Indicator ──────────────────────────────────────────

    def _is_game_playing(self, game_id: int) -> bool:
        return game_id == self._currently_playing_game_id

    def set_currently_playing(self, game_id: Optional[int]):
        """
        Update which game (if any) shows the "Now Playing" tile overlay.
        Only the two potentially-affected tiles (the previous one, if any,
        and the new one, if any) are touched directly here — every other
        live or pooled tile picks up the correct state automatically the
        next time it's bound via GameTile._apply_game(), so there's no
        need to walk the whole visible set on every call.
        """
        old = self._currently_playing_game_id
        if old == game_id:
            return
        self._currently_playing_game_id = game_id
        for gid in (old, game_id):
            if gid is None:
                continue
            tile = self._tiles_by_game_id.get(gid)
            if tile is not None:
                tile.update_playing_overlay(self._is_game_playing(gid))

    def refresh_tile(self, game_id: int):
        """
        Called after a single game's metadata is saved.
        If the tile is currently visible, fetches its cover art immediately.
        """
        if game_id not in self._tiles_by_game_id:
            return
        try:
            with db.get_connection() as conn:
                row = conn.execute(
                    "SELECT cover_url FROM metadata WHERE game_id=?", (game_id,)
                ).fetchone()
            if row and row["cover_url"]:
                loader = CoverImageLoader(game_id, row["cover_url"])
                loader.signals.loaded.connect(self._on_image_loaded)
                self._pool.start(loader)
        except Exception as e:
            log.debug("refresh_tile failed for %d: %s", game_id, e)
