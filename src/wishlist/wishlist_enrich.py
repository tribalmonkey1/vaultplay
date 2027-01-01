"""
wishlist_enrich.py — fetch metadata, art and a trailer for wishlist items.

Runs the library's own metadata steps (SteamGridDB art, Steam store page,
IGDB, RAWG, then Steam → GOG → YouTube for a trailer) on a wishlist title,
and fills ONLY fields the item still has blank — anything typed in the
dialog is never replaced.

    when you add a game        fetched right away
    when you change its title  what was auto-filled for the old title is
                               cleared (unless you edited it) and fetched again
    while something's missing  tried again every 2 weeks (alongside the
                               tracker checks) — a game announced early often
                               gets art, a store page and a trailer later
    when nothing's missing     never fetched again
    Refresh Metadata           fetched now, whatever the schedule, and what
                               was auto-filled is replaced (a wrong match gets
                               fixed); typed fields stay. A refresh that finds
                               nothing at all changes nothing.

State, in the item's "meta" dict of the shared wishlist.json:

    {"tried_at":    ISO time of the last attempt,
     "tried_title": the title it was for (a new title → fetch again now),
     "auto":        [fields that were filled automatically],
     "sgdb_id", "steam_app_id": what it matched,
     "gallery_tried_title": title the media gallery was last built for}

Media gallery: the item's "media_gallery" holds the same list library games
keep in their media_gallery column (every Steam trailer + screenshot, or
IGDB screenshots) so the detail page shows wishlist items in the same
carousel/player. Built on any fetch that has a Steam App ID, and once for
items matched before galleries existed (gallery_tried_title) — never on the
2-week retry loop by itself. The primary trailer isn't stored in it; the
page puts trailer_url first.
"""
import datetime
import logging
from typing import Optional

from catalog import release_dates

log = logging.getLogger(__name__)

RETRY_DAYS = 14
# item field → metadata dict key it comes from
FIELDS = {"cover_url": "cover_url", "hero_url": "hero_url", "description": "description",
          "developer": "developer", "publisher": "publisher", "genres": "genres",
          "release_date": "release_date"}
_LIST_FIELDS = ("genres", "media_gallery")


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _parse(ts) -> Optional[datetime.datetime]:
    try:
        return datetime.datetime.fromisoformat(str(ts)[:19]) if ts else None
    except ValueError:
        return None


def meta(item) -> dict:
    m = item.get("meta") if isinstance(item, dict) else None
    return m if isinstance(m, dict) else {}


def _blank(v) -> bool:
    return v is None or v == "" or v == [] or (isinstance(v, str) and not v.strip())


def _trailer_wanted(item) -> bool:
    import db
    return (not (item.get("trailer_url") or "").strip()
            and not item.get("trailer_manual_override")
            and db.get_setting("trailer_auto_fetch", "true") == "true")


def _gallery_wanted(item) -> bool:
    """No gallery yet, a Steam match to build one from, and not already
    tried for this title (a game with no Steam media isn't retried)."""
    m = meta(item)
    return (_blank(item.get("media_gallery")) and bool(m.get("steam_app_id"))
            and m.get("gallery_tried_title") != (item.get("title") or "").strip())


def missing(item) -> list:
    """Fields still blank that a fetch could fill (trailer included)."""
    out = [f for f in FIELDS if _blank(item.get(f))]
    if _trailer_wanted(item):
        out.append("trailer_url")
    if _gallery_wanted(item):
        out.append("media_gallery")
    return out


def is_due(item, now: Optional[datetime.datetime] = None) -> bool:
    """Something's missing, and it's never been tried for this title, or
    the last try was 2+ weeks ago."""
    title = (item.get("title") or "").strip()
    if not title or not missing(item):
        return False
    m = meta(item)
    if m.get("tried_title") != title:
        return True
    last = _parse(m.get("tried_at"))
    return last is None or (now or _now()) - last >= datetime.timedelta(days=RETRY_DAYS)


def _igdb_category(item) -> Optional[str]:
    """Narrow IGDB to the item's platform only when it has exactly one
    console platform (several, or PC: search every platform)."""
    from emulation import platforms as plat
    from wishlist import wishlist_tracking as wt
    ps = wt.item_platforms(item)
    return plat.platform_label(ps[0]) if len(ps) == 1 and ps[0] != plat.PC else None


def refreshable(item) -> list:
    """Fields a forced refresh may (re)fill: the missing ones plus whatever
    was auto-filled before."""
    want = missing(item)
    for f in meta(item).get("auto") or []:
        if f not in want and (f in FIELDS or f in ("trailer_url", "media_gallery")):
            if f == "trailer_url" and item.get("trailer_manual_override"):
                continue
            want.append(f)
    return want


def fetch(item, force: bool = False) -> dict:
    """Look the item's title up everywhere the library does. Returns the
    values found for fields it's missing (force: or auto-filled before),
    plus "sgdb_id" / "steam_app_id" — never raises."""
    import db
    from catalog import metadata as md
    title = (item.get("title") or "").strip()
    want = refreshable(item) if force else missing(item)
    found: dict = {}
    if not title or not want:
        return found
    r = release_dates.read(item.get("release_date", ""))
    year = r.start.year if r.start else None
    sgdb_key = db.get_setting("sgdb_api_key", "")
    style = db.get_setting("sgdb_art_style", "alternate")
    igdb_id = db.get_setting("igdb_client_id", "")
    igdb_secret = db.get_setting("igdb_client_secret", "")
    category = _igdb_category(item)
    m: dict = {}
    rejected = []
    try:
        # SteamGridDB (art) — only if it's this exact game: the library's
        # matching lets a short folder name find "Name: Subtitle", but a
        # wishlist title is typed in full ("Divinity" isn't "Divinity:
        # Original Sin - Enhanced Edition")
        sid = None
        if sgdb_key:
            s: dict = {}
            md._meta_from_sgdb(s, title, sgdb_key, style, None, None, year)
            if s.get("sgdb_id") and same_title(title, s.get("title")):
                m.update({k: s[k] for k in ("sgdb_id", "cover_url", "hero_url", "logo_url")
                          if s.get(k)})
            elif s.get("sgdb_id"):
                rejected.append(f"SteamGridDB '{s.get('title')}'")
            sid = s.get("steam_app_id")
        # IGDB (details)
        if igdb_id and igdb_secret:
            i: dict = {}
            md._meta_from_igdb(i, title, category, igdb_id, igdb_secret, None, None, year)
            if i.get("title") and same_title(title, i["title"]):
                sid = sid or i.get("steam_app_id")
                m.update({k: v for k, v in i.items() if k not in ("title", "steam_app_id")})
            elif i.get("title"):
                rejected.append(f"IGDB '{i['title']}'")
        # Steam (App ID → store page, art fallback, trailer) — same check
        if sid:
            name = steam_name(sid)
            if same_title(title, name):
                m["steam_app_id"] = sid
            else:
                rejected.append(f"Steam '{name or sid}'")
        md._art_via_steam(m, sgdb_key, style)
        if m.get("steam_app_id") and db.get_setting("steam_store_auto_fill", "true") == "true":
            from catalog import steam_store
            steam_store.fill_gaps(m, m["steam_app_id"])
        # (RAWG isn't used here: it doesn't say which game it matched, so a
        # wrong one couldn't be caught)
    except Exception:
        log.warning("Wishlist metadata: fetching '%s' failed", title, exc_info=True)
    # A typed release date says roughly when it comes out: a match released
    # years before that is an older game of the same name
    if r.start and m.get("release_date"):
        got = release_dates.read(str(m["release_date"])).start
        if got and got.year < r.start.year - 1:
            rejected.append(f"released {got.year}, wanted {r.start.year}")
            m = {}
    if rejected:
        log.info("Wishlist metadata: '%s' — not this game: %s", title, "; ".join(rejected))
    for field, key in FIELDS.items():
        v = m.get(key)
        if field in want and not _blank(v):
            found[field] = list(v) if field == "genres" else v
    if "trailer_url" in want and db.get_setting("trailer_auto_fetch", "true") == "true":
        try:
            from media import trailers
            t = trailers.detect_trailer_for_game(
                m.get("steam_app_id"), title,
                found.get("developer") or item.get("developer") or "",
                found.get("publisher") or item.get("publisher") or "",
                str(year or trailers.release_year(found.get("release_date") or "")))
            if t and t.get("url"):
                found["trailer_url"] = t["url"]
                found["trailer_source"] = t.get("source") or ""
                found["trailer_thumbnail"] = t.get("thumbnail") or ""   # Steam videos have no YouTube frame
        except Exception:
            log.warning("Wishlist metadata: trailer for '%s' failed", title, exc_info=True)
    for k in ("sgdb_id", "steam_app_id"):
        if m.get(k):
            found[k] = m[k]
    if rejected and not found:
        found["_rejected"] = True      # looked fine, but only other games turned up
        return found
    # Media gallery — every Steam trailer + screenshot (or IGDB shots), the
    # same list a library game gets. A forced refresh only trusts this
    # fetch's match, never the old one it may be replacing.
    sid = m.get("steam_app_id") or (None if force else meta(item).get("steam_app_id"))
    shots = m.get("screenshots") if isinstance(m.get("screenshots"), list) else []
    if ("media_gallery" in want or _blank(item.get("media_gallery"))) and (sid or shots):
        try:
            from media import trailers
            gallery = trailers.build_media_gallery(sid, shots, None)
            trailer = (found.get("trailer_url") or item.get("trailer_url") or "").strip()
            # only worth keeping if it shows more than the one trailer already saved
            if any(g.get("type") == "image" or g.get("url") != trailer for g in gallery):
                found["media_gallery"] = gallery
            if sid:
                found["_gallery_tried"] = True
        except Exception:
            log.warning("Wishlist metadata: media gallery for '%s' failed", title, exc_info=True)
    return found


def same_title(typed: str, found: Optional[str]) -> bool:
    """Is this result the game typed — the same words, give or take
    punctuation, accents, apostrophes, "&"/"and", numerals (II = 2) and
    edition words ("Deluxe Edition")? A subtitle the typed title doesn't
    have means a different game: "Elden Ring" ≠ "Elden Ring Nightreign"."""
    from catalog import gamematch
    if not found:
        return False
    return gamematch._match_tokens(typed, False) == gamematch._match_tokens(found, False)


def steam_name(app_id) -> str:
    """The Steam store's name for an app (cached by the search / store page)."""
    try:
        from catalog import metadata as md
        name = md._LAST_STEAM_NAME.get(app_id)
        if name:
            return md._clean_store_name(name)
        from catalog import steam_store
        return (steam_store.get_app_details(int(app_id)) or {}).get("name") or ""
    except Exception:
        return ""


def apply(item_id: str, title: str, found: dict, now: Optional[datetime.datetime] = None,
          force: bool = False) -> list:
    """Save a fetch into the shared file: fills fields that are STILL blank
    there (an edit made meanwhile, here or on another PC, wins) and records
    the attempt. Skipped if the title changed meanwhile. force (Refresh
    Metadata): auto-filled fields are replaced too — or cleared if this
    fetch found no value for them — unless it found nothing at all. Returns
    the fields it filled."""
    from wishlist import wishlist_store
    stamp = (now or _now()).isoformat(timespec="seconds")
    filled: list = []

    def _apply(data):
        for it in data["items"]:
            if it.get("id") != item_id:
                continue
            if (it.get("title") or "").strip() != title:
                return                     # renamed while fetching: that fetch is stale
            m = it.get("meta") if isinstance(it.get("meta"), dict) else {}
            auto = list(m.get("auto") or [])
            replace = set(auto) if force and found else set()   # incl. "_rejected": only other games
            for field in list(FIELDS) + ["trailer_url", "media_gallery"]:
                v = found.get(field)
                if field in replace:
                    if field == "trailer_url" and it.get("trailer_manual_override"):
                        continue
                    if _blank(v):           # the new match has none: drop the old one
                        it[field] = [] if field in _LIST_FIELDS else ""
                        if field == "trailer_url":
                            it["trailer_source"] = ""
                            it["trailer_thumbnail"] = ""
                        auto.remove(field)
                        continue
                    if field == "trailer_url":
                        it["trailer_source"] = found.get("trailer_source") or ""
                        it["trailer_thumbnail"] = found.get("trailer_thumbnail") or ""
                    if it.get(field) != v:
                        filled.append(field)
                    it[field] = v
                    continue
                if _blank(v) or not _blank(it.get(field)):
                    continue
                if field == "trailer_url":
                    if it.get("trailer_manual_override"):
                        continue
                    it["trailer_source"] = found.get("trailer_source") or ""
                    it["trailer_thumbnail"] = found.get("trailer_thumbnail") or ""
                it[field] = v
                filled.append(field)
                if field not in auto:
                    auto.append(field)
            m.update(tried_at=stamp, tried_title=title, auto=auto)
            if found.get("_gallery_tried"):
                m["gallery_tried_title"] = title
            for k in ("sgdb_id", "steam_app_id"):
                if found.get(k):
                    m[k] = found[k]
                elif replace:
                    m.pop(k, None)
            it["meta"] = m
            return

    wishlist_store._read_modify_write(_apply)
    if filled:
        log.info("Wishlist metadata: '%s' got %s", title, ", ".join(filled))
    else:
        log.info("Wishlist metadata: nothing new found for '%s'", title)
    return filled


def fields_after_edit(old: dict, new_values: dict) -> dict:
    """What to save when the dialog edits an item: fields the user changed
    stop counting as auto-filled; a new title clears every still-auto field
    (it was found for the old title) and resets the fetch so it runs again.
    Returns extra field values to save alongside the dialog's own, plus a
    "meta" entry."""
    m = dict(meta(old))
    auto = [f for f in (m.get("auto") or [])
            if f not in new_values or new_values[f] == old.get(f)]   # user edits are theirs
    extra: dict = {}
    if (new_values.get("title") or "").strip() != (old.get("title") or "").strip():
        for f in auto:
            extra[f] = [] if f in _LIST_FIELDS else ""
            if f == "trailer_url":
                extra["trailer_source"] = ""
                extra["trailer_thumbnail"] = ""
        auto = []
        m.pop("tried_at", None)
        m.pop("tried_title", None)
        m.pop("gallery_tried_title", None)
        m.pop("sgdb_id", None)
        m.pop("steam_app_id", None)
    m["auto"] = auto
    extra["meta"] = m
    return extra


# ── Background worker ─────────────────────────────────────────────────────────

def items_due() -> list:
    """Wishlist items whose metadata fetch is due (is_due)."""
    from wishlist import wishlist_store
    try:
        if not wishlist_store.is_configured():
            return []
        return [it for it in wishlist_store.get_items() if is_due(it)]
    except Exception:
        log.warning("Wishlist metadata: couldn't read the wishlist", exc_info=True)
        return []


try:
    from PyQt6.QtCore import QThread, pyqtSignal

    class WishlistMetaWorker(QThread):
        """Fetches metadata/art/trailer for the given wishlist item ids (or
        every due item), one at a time, saving each as it finishes.
        item_done(id) after each save; finished(filled_items) at the end."""
        item_done = pyqtSignal(str)
        progress = pyqtSignal(int, int, str)
        finished = pyqtSignal(int)

        def __init__(self, item_ids: Optional[list] = None, force: bool = False):
            super().__init__()
            self._ids = item_ids
            self._force = force

        def run(self):
            from wishlist import wishlist_store
            try:
                if self._ids is None:
                    items = [it for it in items_due() if it["id"] not in _refreshing]
                else:
                    by_id = {it["id"]: it for it in wishlist_store.get_items()}
                    items = [by_id[i] for i in self._ids if i in by_id
                             and (self._force or is_due(by_id[i]))]
            except Exception:
                log.warning("Wishlist metadata: could not load items", exc_info=True)
                items = []
            filled_items = 0
            self._looked = len(items)
            for n, it in enumerate(items, 1):
                title = (it.get("title") or "").strip()
                self.progress.emit(n, len(items), f"Wishlist metadata {n}/{len(items)} — {title}")
                try:
                    found = fetch(it, force=self._force)
                    if apply(it["id"], title, found, force=self._force):
                        filled_items += 1
                except Exception:
                    log.warning("Wishlist metadata: '%s' failed", title, exc_info=True)
                if self._force:
                    _refreshing.discard(it["id"])           # before pages reload
                self.item_done.emit(it["id"])
            self.finished.emit(filled_items)
except ImportError:          # no Qt (scripts / tests without it)
    pass


# ── Starting fetches from the UI ──────────────────────────────────────────────

try:
    from PyQt6.QtCore import QObject

    class _Hub(QObject):
        """item_updated(id): a fetch finished for this item — pages showing
        it refresh (MainWindow connects it)."""
        item_updated = pyqtSignal(str)
        busy_changed = pyqtSignal(int)       # active metadata batches (0 = done)
        progress = pyqtSignal(int, int, str)  # i, n, "Wishlist metadata 3/82 — Title"
        finished = pyqtSignal(int, int, bool)  # games updated, games looked at, was a refresh
        trackers_wanted = pyqtSignal(list)    # Refresh Metadata done: check these now too

    hub = _Hub()
except (ImportError, NameError):
    hub = None

_active = set()          # metadata workers, owned by the UI thread
_refreshing: set = set()  # item ids explicitly being refreshed


def refresh(item_ids: list):
    """Refresh selected games once each, including tracker checks after metadata."""
    ids = [i for i in dict.fromkeys(item_ids) if i and i not in _refreshing]
    if not ids:
        return None
    _refreshing.update(ids)
    return start(ids, force=True)


def start(item_ids: Optional[list] = None, force: bool = False):
    """Allow only one due-items pass. Connect cleanup before starting even a
    one-item run, which can finish immediately when the item was removed."""
    if item_ids is None and any(w._ids is None for w in _active):
        return None
    w = WishlistMetaWorker(item_ids, force=force)
    if hub is not None:
        w.item_done.connect(hub.item_updated)
        w.progress.connect(hub.progress)

    def _done(count):
        _active.discard(w)
        if force:
            _refreshing.difference_update(item_ids or [])
        if hub is not None:
            hub.finished.emit(count, w._looked, force)
            if force and item_ids:
                hub.trackers_wanted.emit(list(item_ids))
            hub.busy_changed.emit(len(_active))

    w.finished.connect(_done)
    from core.qt_threads import keep_until_finished
    keep_until_finished(w)
    _active.add(w)
    if hub is not None:
        hub.busy_changed.emit(len(_active))
    w.start()
    return w
