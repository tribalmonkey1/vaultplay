"""ui.library.filter — Library filter state, sort options and the Recently Added filter
(split from library_view.py, code unchanged)."""
from core.utils import utcnow as _utcnow
from core.utils import safe_get as _safe_get
from dataclasses import dataclass, field
from typing import Optional
import db


# Sort Library — (display label, FilterState.sort value), standard views.
# Collection views prepend ("Custom Order", "custom") — see
# LibraryView._sort_options_for_current_view().
SORT_OPTIONS_STANDARD = [
    ("A → Z",                     "az"),
    ("Z → A",                     "za"),
    ("Playtime (Most First)",     "playtime_desc"),
    ("Playtime (Least First)",    "playtime_asc"),
    ("Last Played (Recent First)", "last_played_desc"),
    ("Last Played (Oldest First)", "last_played_asc"),
    ("Date Added (Newest First)", "added_desc"),
    ("Date Added (Oldest First)", "added_asc"),
    ("Archive size (Largest)", "size_desc"), ("Archive size (Smallest)", "size_asc"),
    ("Metacritic", "critic"), ("ProtonDB", "tier"), ("Release year (Newest)", "year_desc"),
    ("Release year (Oldest)", "year_asc"),
]


# Group D filter — (display label, FilterState.completion value). None = no filter.
COMPLETION_FILTER_OPTIONS = [
    ("All Statuses", None),
    ("Unplayed",     "unplayed"),
    ("In Progress",  "in_progress"),
    ("Completed",    "completed"),
    ("Abandoned",    "abandoned"),
]


# ── Filter state ──────────────────────────────────────────────────────────────

def _default_sort(sidebar_key: str, collection: Optional[int] = None) -> str:
    """The sort a view starts on: Custom Order inside a collection, newest
    first for Recently Added (it's a "what's new" view), A→Z everywhere else."""
    if collection is not None:
        return "custom"
    if sidebar_key == "recent":
        return "added_desc"
    return "az"


@dataclass
class FilterState:
    """
    Composable filter applied to the library tile grid.

    Groups are AND-ed: a game must pass every active group to be shown.

    Group A — sidebar quick-filter (mutually exclusive):
        "all"         show all non-hidden games (default)
        "installed"   only installed games
        "uninstalled" only not-installed games
        "favorites"   only favorited games
        "recent"      recently added/scanned games (window controlled by
                      "recently_added_days" setting, default 14 days)
        "updates"     games with an update available (LibraryView._update_ids,
                      from db.get_game_update_ids on each library refresh)
        "missing"     games flagged missing_from_nas by the last scan (the
                      sidebar only shows this entry while there are any)

    Group B — category (folder name from NAS, e.g. "PC", "Switch"):
        None = no category filter

    Group B' — collection (Collections / Playlists feature):
        None = no collection filter
        Mutually exclusive with category — the sidebar picks one or the
        other, never both (selecting a collection clears category and
        vice versa — see with_category()/with_collection()).

    Group D — completion status:
        None = no completion filter
        One of: "unplayed", "in_progress", "completed", "abandoned"

    Search — substring match against title (case-insensitive):
        "" = no search filter

    Hidden games:
        Never shown unless sidebar_key == "hidden".
        Even "all" excludes hidden games.

    Sort (Sort Library feature) — one of SORT_OPTIONS_STANDARD's values, or
    "custom" (collections only, orders by collection_games.sort_order —
    see with_sort()'s docstring for the persistence rules). Defaults to
    "az" for most views, "added_desc" (newest first) for Recently Added, and
    "custom" when entering a collection —
    matching the sort dropdown's per-view default. Resets to that default
    on sidebar navigation (with_sidebar()/with_category()/with_collection());
    preserved across search/completion/tag changes and across a detail-page
    round trip, since those never touch sort at all.
    """
    sidebar_key:  str            = "all"
    category:     Optional[str]  = None
    collection:   Optional[int]  = None   # active collection id, or None
    completion:   Optional[str]  = None
    search:       str            = ""
    tags:         frozenset      = field(default_factory=frozenset)
    sort:         str            = "az"

    def page_title(self) -> str:
        """Return the header title appropriate for the current filter state."""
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
        base = titles.get(self.sidebar_key, self.sidebar_key)
        if self.category or self.collection:
            # Category/collection view — title is set by the caller from
            # the DB display name / collection name
            return base
        return base

    def with_sidebar(self, key: str) -> "FilterState":
        """Return a copy with sidebar_key changed. Resets sort to the
        standard-view default (A→Z) — sidebar navigation always resets sort,
        per Sort Library's persistence rules."""
        return FilterState(
            sidebar_key=key,
            category=self.category,
            collection=None,
            completion=self.completion,
            search=self.search,
            tags=self.tags,
            sort=_default_sort(key),
        )

    def with_category(self, cat: Optional[str]) -> "FilterState":
        """Return a copy with category changed. Clears collection — the two
        are mutually exclusive Group B selections. Resets sort to A→Z, same
        as with_sidebar() — picking a category is sidebar navigation."""
        return FilterState(
            sidebar_key=self.sidebar_key,
            category=cat,
            collection=None,
            completion=self.completion,
            search=self.search,
            tags=self.tags,
            sort=_default_sort(self.sidebar_key),
        )

    def with_collection(self, collection_id: Optional[int]) -> "FilterState":
        """Return a copy with collection changed. Clears category — the two
        are mutually exclusive Group B selections. Resets sort to Custom
        Order when entering a collection, or back to A→Z when leaving one
        (collection_id=None) — sidebar navigation always resets sort."""
        return FilterState(
            sidebar_key=self.sidebar_key,
            category=None,
            collection=collection_id,
            completion=self.completion,
            search=self.search,
            tags=self.tags,
            sort=_default_sort(self.sidebar_key, collection_id),
        )

    def with_completion(self, status: Optional[str]) -> "FilterState":
        """Return a copy with completion status changed. Sort is preserved —
        narrowing by completion status within the same view isn't sidebar
        navigation."""
        return FilterState(
            sidebar_key=self.sidebar_key,
            category=self.category,
            collection=self.collection,
            completion=status,
            search=self.search,
            tags=self.tags,
            sort=self.sort,
        )

    def with_search(self, text: str) -> "FilterState":
        """Return a copy with search text changed. Sort is preserved."""
        return FilterState(
            sidebar_key=self.sidebar_key,
            category=self.category,
            collection=self.collection,
            completion=self.completion,
            search=text,
            tags=self.tags,
            sort=self.sort,
        )

    def with_tags(self, tag_ids) -> "FilterState":
        """Return a copy with the active tag filter changed (Group C). Sort
        is preserved."""
        return FilterState(
            sidebar_key=self.sidebar_key,
            category=self.category,
            collection=self.collection,
            completion=self.completion,
            search=self.search,
            tags=frozenset(tag_ids),
            sort=self.sort,
        )

    def with_sort(self, sort: str) -> "FilterState":
        """Return a copy with sort changed — the sort dropdown's own
        handler. Nothing else about the view changes."""
        return FilterState(
            sidebar_key=self.sidebar_key,
            category=self.category,
            collection=self.collection,
            completion=self.completion,
            search=self.search,
            tags=self.tags,
            sort=sort,
        )


def _filter_recent(games: list) -> list:
    """
    Return games first_seen within the configured recently-added window.
    Window is controlled by the "recently_added_days" setting (default 14).
    Falls back to returning all games if the setting is missing or dates
    can't be parsed, so the filter is always safe to call.
    """
    import datetime
    try:
        days = int(db.get_setting("recently_added_days", "14"))
    except (ValueError, TypeError):
        days = 14
    cutoff = _utcnow() - datetime.timedelta(days=days)
    result = []
    for g in games:
        first_seen = _safe_get(g, "first_seen")
        if not first_seen:
            continue
        try:
            # SQLite stores datetimes as "YYYY-MM-DD HH:MM:SS"
            dt = datetime.datetime.fromisoformat(str(first_seen).replace("T", " ")[:19])
            if dt >= cutoff:
                result.append(g)
        except (ValueError, TypeError):
            pass
    return result
