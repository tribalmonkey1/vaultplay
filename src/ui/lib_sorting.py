"""ui.lib_sorting — LibraryView: sort dropdown, filtering, and collapsing the same
game on several platforms into one tile (split from library_view.py, code unchanged)."""
from utils import safe_get as _safe_get
from PyQt6.QtGui import QCursor
import logging
import db
import platforms
import gamematch
from ui.style import menu_style, preselect_first_action
from ui.lib_filter import FilterState
from ui.lib_filter import SORT_OPTIONS_STANDARD
from ui.lib_filter import _filter_recent
from ui.game_tile import _group_key

log = logging.getLogger(__name__)


class LibrarySortFilterMixin:
    """Methods of LibraryView; mixed into it."""

    # ── Sort Library ──────────────────────────────────────────────────────

    def _sort_options_for_current_view(self) -> list:
        """Custom Order only makes sense — and only appears — while actively
        viewing a collection; never in standard library views."""
        if self._filter_state.collection is not None:
            return [("Custom Order", "custom")] + SORT_OPTIONS_STANDARD
        return list(SORT_OPTIONS_STANDARD)

    def _refresh_sort_combo(self):
        """Rebuild the sort dropdown's item list for the current view
        (adding/removing Custom Order) and sync its selection to
        filter_state.sort, without firing _on_sort_changed."""
        self.sort_combo.blockSignals(True)
        self.sort_combo.clear()
        for label, value in self._sort_options_for_current_view():
            self.sort_combo.addItem(label, value)
        idx = self.sort_combo.findData(self._filter_state.sort)
        self.sort_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.sort_combo.blockSignals(False)

    def _on_sort_changed(self, _index: int):
        value = self.sort_combo.currentData()
        if value is None or value == self._filter_state.sort:
            return
        self._filter_state = self._filter_state.with_sort(value)
        # A full rebuild recreates every visible tile via
        # _update_visible_tiles(), which already calls set_drag_enabled()
        # per tile from _collection_reorder_enabled() — so switching sort
        # in/out of "custom" picks up the correct drag-handle visibility
        # for free, no separate call needed here.
        self._rebuild(reset_scroll=True)

    @staticmethod
    def _sort_games(games: list, sort_key: str) -> list:
        """
        Apply one of SORT_OPTIONS_STANDARD's sort keys to an already-filtered
        game list. "custom" is a deliberate no-op — Custom Order for a
        collection is established earlier in _filtered_games() (Group B',
        via collection_games.sort_order) and must be left exactly as-is here.

        Games with no playtime / no last-played date always sort to the
        bottom, A→Z among themselves, for both playtime and last-played
        sorts — per spec. Ties within a sort are left in whatever relative
        order they arrived in (Python's sort is stable) — no secondary sort
        is required.
        """
        def title_key(g):
            # sequels in number order: "Ys SEVEN", "Ys VIII", "Ys IX", "Ys X"
            return gamematch.sort_title(_safe_get(g, "sort_key") or _safe_get(g, "title") or "")

        if sort_key == "az":
            return sorted(games, key=title_key)
        if sort_key == "za":
            return sorted(games, key=title_key, reverse=True)

        if sort_key in ("playtime_desc", "playtime_asc"):
            has_time = [g for g in games if (_safe_get(g, "playtime_minutes", 0) or 0) > 0]
            no_time  = [g for g in games if not (_safe_get(g, "playtime_minutes", 0) or 0) > 0]
            has_time.sort(key=lambda g: _safe_get(g, "playtime_minutes", 0) or 0,
                          reverse=(sort_key == "playtime_desc"))
            no_time.sort(key=title_key)
            return has_time + no_time

        if sort_key in ("last_played_desc", "last_played_asc"):
            played   = [g for g in games if _safe_get(g, "last_played")]
            unplayed = [g for g in games if not _safe_get(g, "last_played")]
            played.sort(key=lambda g: _safe_get(g, "last_played") or "",
                       reverse=(sort_key == "last_played_desc"))
            unplayed.sort(key=title_key)
            return played + unplayed

        if sort_key in ("added_desc", "added_asc"):
            # first_seen is "YYYY-MM-DD HH:MM:SS", so string order == time
            # order. Games found in the same scan share a timestamp; sorting
            # A→Z first and relying on sort stability keeps those ties
            # alphabetical in both directions. Undated games go last.
            dated   = sorted((g for g in games if _safe_get(g, "first_seen")), key=title_key)
            undated = sorted((g for g in games if not _safe_get(g, "first_seen")), key=title_key)
            dated.sort(key=lambda g: str(_safe_get(g, "first_seen")).replace("T", " ")[:19],
                       reverse=(sort_key == "added_desc"))
            return dated + undated

        return games   # "custom" (see docstring) or anything unrecognized

    def set_filter_state(self, state: FilterState):
        """
        Replace the entire filter state at once.
        Used by future cogwheel menu / tag filter / completion filter UI.
        """
        self._filter_state = state
        self._update_page_title()
        self._refresh_sort_combo()
        self._rebuild(reset_scroll=True)

    def get_filter_state(self) -> FilterState:
        """Return the current filter state (read-only copy)."""
        return FilterState(
            sidebar_key=self._filter_state.sidebar_key,
            category=self._filter_state.category,
            collection=self._filter_state.collection,
            completion=self._filter_state.completion,
            search=self._filter_state.search,
            tags=self._filter_state.tags,
            sort=self._filter_state.sort,
        )

    def set_page_title(self, title: str):
        self.page_title.setText(title)
        self._refresh_collection_header()

    def _update_page_title(self):
        """Sync the header title with current filter state."""
        fs = self._filter_state
        btn = getattr(self, "remove_missing_btn", None)
        if btn is not None:
            btn.setVisible(fs.sidebar_key == "missing")
        if fs.category:
            # Caller is responsible for setting the display name via
            # set_page_title() after resolving from DB, as before.
            self._refresh_collection_header()
            return
        if fs.collection is not None:
            # Real collection name is set by the caller (MainWindow) via
            # set_page_title() right after apply_filter("coll:<id>") —
            # same pattern already used for categories. set_page_title()
            # already calls _refresh_collection_header(), so nothing
            # further to do here beyond leaving the current text alone
            # until that call lands.
            self._refresh_collection_header()
            return
        titles = {
            "all":         "All Games",
            "installed":   "Installed",
            "uninstalled": "Not Installed",
            "favorites":   "Favorites",
            "recent":      "Recently Added",
            "updates":     "Updates Available",
            "missing":     "Missing from NAS",
            "hidden":      "Hidden Games",
        }
        if fs.sidebar_key in titles:
            self.page_title.setText(titles[fs.sidebar_key])
        self._refresh_collection_header()

    def _on_remove_all_missing(self):
        """Missing from NAS view: remove every listed game from the library
        (what the detail page's Remove does, for all of them at once)."""
        from PyQt6.QtWidgets import QMessageBox
        games = [g for g in self._filtered_games() if _safe_get(g, "missing_from_nas", 0)]
        if not games:
            return
        n = len(games)
        installed = sum(1 for g in games if g["is_installed"])
        msg = (f"Remove {n} game{'s' if n != 1 else ''} from your library?\n\n"
               "They're no longer on your NAS. Their playtime, collections, tags "
               "and version info in VaultPlay are removed too.")
        if installed:
            msg += (f"\n\n{installed} {'is' if installed == 1 else 'are'} still installed: "
                    "the installed files stay on disk, but VaultPlay will no longer "
                    "list or launch them. To delete the files, uninstall those first.")
        reply = QMessageBox.question(
            self, "Remove from Library", msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if reply != QMessageBox.StandardButton.Yes:
            return
        removed = 0
        for g in games:
            row = db.get_game(g["id"])
            # only games still flagged missing (a scan may have found one again)
            if row is not None and _safe_get(row, "missing_from_nas", 0):
                db.delete_game(g["id"])
                removed += 1
        log.info("Removed %d missing game(s) from the library", removed)
        if removed:
            self.game_state_changed.emit(games[0]["id"])   # reload library + counts

    # ── Filtering ─────────────────────────────────────────────────────────────

    def _filtered_games(self) -> list:
        """
        Apply FilterState to self._all_games and return the matching subset.

        Group A (sidebar_key) and Group B (category) are AND-ed.
        Group D (completion) is AND-ed on top of those.
        Search is AND-ed last.

        Hidden games are excluded from every view except sidebar_key == "hidden".
        """
        fs    = self._filter_state
        games = self._all_games

        # ── Hidden gate ───────────────────────────────────────────────────────
        # Must come first: "hidden" view shows ONLY hidden; everything else
        # excludes hidden entirely.
        if fs.sidebar_key == "hidden":
            games = [g for g in games if _safe_get(g, "is_hidden", 0)]
        else:
            games = [g for g in games if not _safe_get(g, "is_hidden", 0)]

        # ── Group A — sidebar quick-filter ────────────────────────────────────
        if fs.sidebar_key == "installed":
            games = [g for g in games if g["is_installed"]]
        elif fs.sidebar_key == "uninstalled":
            games = [g for g in games if not g["is_installed"]]
        elif fs.sidebar_key == "favorites":
            games = [g for g in games if _safe_get(g, "is_favorite", 0)]
        elif fs.sidebar_key == "recent":
            games = _filter_recent(games)
        elif fs.sidebar_key == "updates":
            ids = getattr(self, "_update_ids", frozenset())
            games = [g for g in games if g["id"] in ids]
        elif fs.sidebar_key == "missing":
            games = [g for g in games if _safe_get(g, "missing_from_nas", 0)]
        # "all" and "hidden" require no additional pass here

        # ── Group B — category ────────────────────────────────────────────────
        if fs.category:
            games = [g for g in games if _safe_get(g, "category") == fs.category]

        # ── Group B' — collection ────────────────────────────────────────────
        # Mutually exclusive with category (sidebar picks one or the other —
        # see FilterState.with_category()/with_collection()). Membership AND
        # order both come from collection_games — the filtered intersection
        # PRESERVES the collection's relative order (e.g. saved order
        # 3-1-5-2-4, only 3/5/4 pass other filters → shown as 3-5-4). This
        # must run before the search pass below — search is a pure filter
        # and doesn't touch order, and since list.sort() is stable, ordering
        # here and filtering afterward keeps collection order intact all the
        # way to the final result; no later pass in this method re-sorts.
        if fs.collection is not None:
            ordered_ids = db.get_game_ids_in_collection(fs.collection)
            order_index = {gid: i for i, gid in enumerate(ordered_ids)}
            games = [g for g in games if g["id"] in order_index]
            games.sort(key=lambda g: order_index[g["id"]])

        # ── Group C — tags (AND logic) ────────────────────────────────────────
        if fs.tags:
            matching_ids = db.get_games_with_all_tags(list(fs.tags))
            games = [g for g in games if g["id"] in matching_ids]

        # ── Group D — completion status ───────────────────────────────────────
        if fs.completion:
            games = [g for g in games
                     if _safe_get(g, "completion_status", "unplayed") == fs.completion]

        # ── Search ────────────────────────────────────────────────────────────
        # Title is always searched. Developer/Publisher are togglable in
        # Settings → Appearance → Library → Search Scope (default: both ON).
        # OR logic across whichever fields are currently active. Tags and
        # Genres are intentionally excluded — Tags gets its own dedicated
        # search in the Tags sidebar section (see Search Scope Expansion spec).
        if fs.search:
            # Punctuation, accents, case and spacing are ignored:
            # "fear" finds F.E.A.R., "baldurs" finds Baldur's Gate.
            from gamematch import search_matches
            q = fs.search
            search_developer = db.get_setting("search_scope_developer", "true") == "true"
            search_publisher = db.get_setting("search_scope_publisher", "true") == "true"

            def _matches_search(g):
                if search_matches(q, g["title"] or g["display_name"] or ""):
                    return True
                if search_developer and search_matches(q, _safe_get(g, "developer") or ""):
                    return True
                if search_publisher and search_matches(q, _safe_get(g, "publisher") or ""):
                    return True
                return False

            games = [g for g in games if _matches_search(g)]

        # ── Sort Library ─────────────────────────────────────────────────────
        # Always applied last. For a collection left on Custom Order this is
        # a deliberate no-op (see _sort_games()) — the collection ordering
        # established above (Group B') is what's kept.
        games = self._sort_games(games, fs.sort)

        # ── Same game on several platforms → one tile (All Games only) ───────
        # With a platform/collection filter active every copy is shown on its
        # own, so the PC filter opens the PC game and the PS1 filter the PS1.
        if fs.sidebar_key == "all" and not fs.category and fs.collection is None:
            games = self._collapse_platform_variants(games)
        else:
            self._variants_by_rep = {}

        self._copy_labels = self._compute_copy_labels(games)
        return games

    def _compute_copy_labels(self, games: list) -> dict:
        """{game_id: label} for games that appear more than once in the same
        category under the same title (e.g. a buggy early build kept next to
        the patched one): label = NAS version, or the folder name if the
        version isn't known. Empty for everything else."""
        from ui.version_edit_dialog import format_version
        groups: dict = {}
        for g in games:
            key = ((_safe_get(g, "category") or ""),
                   (g["title"] or g["display_name"] or g["folder_name"] or "").strip().lower())
            groups.setdefault(key, []).append(g)
        labels, plat_cache = {}, {}
        for (cat, _t), members in groups.items():
            if len(members) < 2:
                continue
            if cat not in plat_cache:
                try:
                    plat_cache[cat] = db.get_category_platform(cat)
                except Exception:
                    plat_cache[cat] = "pc"
            for g in members:
                v = format_version({"dotted": _safe_get(g, "nas_dotted"),
                                    "plain": _safe_get(g, "nas_plain")}, plat_cache[cat])
                labels[g["id"]] = v if v != "Unknown" else g["folder_name"]
        return labels

    def _copy_label(self, game_id: int):
        return getattr(self, "_copy_labels", {}).get(game_id)

    # ── Multi-platform games ─────────────────────────────────────────────────

    def _category_label(self, category: str) -> str:
        if self._cat_label_cache is None:
            try:
                self._cat_label_cache = {
                    c["folder_name"]: (c["display_name"] or c["folder_name"])
                    for c in db.get_all_categories()}
            except Exception:
                self._cat_label_cache = {}
        return self._cat_label_cache.get(category) or category or "Other"

    def _collapse_platform_variants(self, games: list) -> list:
        """Merge copies of the same title that live in DIFFERENT platform
        folders into one entry (the PC copy is the representative when there
        is one). Two copies in the same platform folder stay separate."""
        buckets: dict = {}
        placed: dict = {}
        for g in games:
            key = _group_key(g["title"] or g["display_name"] or g["folder_name"])
            cat = _safe_get(g, "category") or ""
            lists = buckets.setdefault(key, [])
            for lst in lists:
                if all((_safe_get(m, "category") or "") != cat for m in lst):
                    lst.append(g)
                    placed[g["id"]] = lst
                    break
            else:
                lst = [g]
                lists.append(lst)
                placed[g["id"]] = lst

        pc_cache: dict = {}

        def _is_pc(cat):
            if cat not in pc_cache:
                try:
                    pc_cache[cat] = platforms.is_pc(db.get_category_platform(cat))
                except Exception:
                    pc_cache[cat] = False
            return pc_cache[cat]

        out, emitted, variants = [], set(), {}
        for g in games:
            lst = placed[g["id"]]
            if id(lst) in emitted:
                continue
            emitted.add(id(lst))
            if len(lst) == 1:
                out.append(lst[0])
                continue
            rep = next((m for m in lst if _is_pc(_safe_get(m, "category") or "")), lst[0])
            variants[rep["id"]] = lst
            out.append(rep)
        self._variants_by_rep = variants
        return out

    def _variant_entries(self, game_id: int) -> list:
        """[(game_id, platform_label, is_installed, is_favorite, is_hidden)]
        for a tile that stands
        for several platform copies; [] for an ordinary tile."""
        lst = self._variants_by_rep.get(game_id)
        if not lst or len(lst) < 2:
            return []
        # Representative (the PC copy when there is one) first, rest A–Z.
        ordered = [m for m in lst if m["id"] == game_id] + sorted(
            (m for m in lst if m["id"] != game_id),
            key=lambda m: self._category_label(_safe_get(m, "category") or "").lower())
        return [(m["id"], self._category_label(_safe_get(m, "category") or ""),
                 bool(m["is_installed"]),
                 bool(_safe_get(m, "is_favorite", 0)),
                 bool(_safe_get(m, "is_hidden", 0))) for m in ordered]

    def _choose_variant(self, game_id: int, entries: list):
        """Popup asking which platform's copy to open. Returns the chosen
        game id, or None if dismissed."""
        from PyQt6.QtWidgets import QMenu
        menu = QMenu(self)
        menu.setStyleSheet(menu_style())
        header = menu.addAction("Open which version?")
        header.setEnabled(False)
        menu.addSeparator()
        actions = {}
        for vid, label, installed, *_ in entries:
            actions[menu.addAction(label + ("   ✓ installed" if installed else ""))] = vid
        tile = self._tiles_by_game_id.get(game_id)
        pos = (tile.mapToGlobal(tile.rect().center()) if tile is not None
               else QCursor.pos())
        preselect_first_action(menu)
        chosen = menu.exec(pos)
        return actions.get(chosen)

    def _on_search(self, text: str):
        self._pending_search_text = text
        self._search_timer.start()

    def _apply_pending_search(self):
        self._filter_state = self._filter_state.with_search(self._pending_search_text)
        self._rebuild(reset_scroll=True)

    def _search_empty_message(self, term: str) -> str:
        """
        Build the "no results" message for an active search term, reflecting
        exactly which fields are currently in scope (Search Scope Expansion) —
        Title is always included; Developer/Publisher only if enabled in
        Settings → Appearance → Library → Search Scope.
        """
        fields = ["title"]
        if db.get_setting("search_scope_developer", "true") == "true":
            fields.append("developer")
        if db.get_setting("search_scope_publisher", "true") == "true":
            fields.append("publisher")

        if len(fields) == 1:
            fields_str = fields[0]
        elif len(fields) == 2:
            fields_str = f"{fields[0]} and {fields[1]}"
        else:
            fields_str = f"{', '.join(fields[:-1])}, or {fields[-1]}"

        return f"No games matching '{term}' in {fields_str}."
