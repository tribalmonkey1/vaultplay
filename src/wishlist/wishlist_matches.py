"""
wishlist_matches.py — "X looks like Y from your wishlist"

A game that turns up on the NAS and matches a wishlist item is queued here
(per PC, in the settings DB) until the user decides: Remove from Wishlist,
Not This Time, or Keep — Don't Ask Again. How a new match is announced is
up to the user (Settings → NAS → Wishlist), any combination of:

    wishlist_match_popup   the side-by-side dialog, right away
    wishlist_match_banner  a banner on the Wishlist page until it's decided
    wishlist_match_bell    a notification in the bell

Matching itself is wishlist_store.find_acquired_matches() (word-based,
deliberately strict); recheck_library() runs it over the whole library for
the Wishlist page's "Check NAS" button.
"""
from __future__ import annotations

import json
import logging

import db
from wishlist import wishlist_store

log = logging.getLogger(__name__)

PENDING_KEY = "wishlist_pending_matches"
NOTIF_TYPE = "wishlist_nas_match"


def _key(m: dict) -> tuple:
    return (m.get("wishlist_id"), m.get("folder_name"))


def _load() -> list:
    try:
        v = json.loads(db.get_setting(PENDING_KEY, "[]") or "[]")
        return [m for m in v if isinstance(m, dict) and m.get("wishlist_id")]
    except Exception:
        return []


def _save(items: list):
    db.set_setting(PENDING_KEY, json.dumps(items))


def channel_on(name: str) -> bool:
    """name: 'popup' | 'banner' | 'bell'."""
    return db.get_setting(f"wishlist_match_{name}", "true") == "true"


def _ignored_pairs() -> set:
    try:
        return {(e.get("wishlist_id"), e.get("folder_name"))
                for e in wishlist_store.load().get("ignored_matches", [])}
    except Exception:
        return set()


def get_pending() -> list:
    """Undecided matches whose wishlist item and library game both still
    exist and that haven't been marked Don't Ask Again (on any PC)."""
    items = _load()
    if not items:
        return []
    try:
        wl_ids = {i["id"] for i in wishlist_store.get_items()}
        folders = {g["folder_name"]: g["id"] for g in db.get_all_games()}
    except Exception:
        log.debug("wishlist matches: could not validate pending list", exc_info=True)
        return items
    ignored = _ignored_pairs()
    live = []
    for m in items:
        if (m["wishlist_id"] in wl_ids and m.get("folder_name") in folders
                and _key(m) not in ignored):
            m = dict(m, game_id=folders[m["folder_name"]])
            live.append(m)
    if len(live) != len(items):
        _save([{k: v for k, v in m.items() if k != "game_id"} for m in live])
    return live


def add_pending(matches: list) -> list:
    """Queue matches; returns the ones that weren't already queued."""
    cur = _load()
    have = {_key(m) for m in cur}
    new = []
    for m in matches:
        if _key(m) in have:
            continue
        rec = {k: m.get(k) for k in ("wishlist_id", "wishlist_title", "folder_name",
                                      "scanned_title", "confidence")}
        cur.append(rec)
        have.add(_key(m))
        new.append(rec)
    if new:
        cur.sort(key=lambda r: 0 if r.get("confidence") == "exact" else 1)
        _save(cur)
    return new


def resolve(match: dict):
    """Drop a match from the queue (and its bell notification once the
    queue is empty)."""
    cur = [m for m in _load() if _key(m) != _key(match)]
    _save(cur)
    if not cur:
        clear_notification()


def notify_bell(n_new: int):
    """One bell row for the whole queue (kept current, not one per match)."""
    pending = get_pending()
    if not pending:
        return
    if len(pending) == 1:
        m = pending[0]
        title = "Wishlist game on your NAS"
        msg = f"'{m['scanned_title']}' looks like '{m['wishlist_title']}' from your wishlist."
    else:
        title = f"{len(pending)} wishlist games on your NAS"
        msg = "Some new games on your NAS look like items on your wishlist."
    try:
        from db.notifications import _add
        with db.get_connection() as conn:
            conn.execute("DELETE FROM notifications WHERE type=?", (NOTIF_TYPE,))
            _add(conn, NOTIF_TYPE, title, msg, dedup=False)
    except Exception:
        log.debug("wishlist matches: bell notification failed", exc_info=True)


def clear_notification():
    try:
        with db.get_connection() as conn:
            conn.execute("DELETE FROM notifications WHERE type=?", (NOTIF_TYPE,))
    except Exception:
        log.debug("wishlist matches: clearing notification failed", exc_info=True)


def find_for_games(games) -> list:
    titles = {g["folder_name"]: (g["title"] or g["display_name"] or g["folder_name"])
              for g in games}
    if not titles:
        return []
    return wishlist_store.find_acquired_matches(titles)


def recheck_library() -> tuple:
    """Match every library game against the wishlist.
    Returns (all matches found, the ones newly queued)."""
    if not wishlist_store.is_configured():
        return [], []
    found = find_for_games(db.get_all_games())
    return found, add_pending(found)


def remove_from_wishlist(match: dict):
    """Remove from Wishlist: trackers the wishlist found go to the library
    game, then the item leaves the wishlist (restorable for 30 days)."""
    try:
        from wishlist import wishlist_tracking
        item = wishlist_store.get_item(match["wishlist_id"])
        game = next((g for g in db.get_all_games()
                     if g["folder_name"] == match["folder_name"]), None)
        if item and game:
            wishlist_tracking.carry_to_game(item, game["id"])
    except Exception:
        log.warning("Wishlist: carrying trackers over failed", exc_info=True)
    wishlist_store.remove_item(match["wishlist_id"])
    resolve(match)


def ignore(match: dict):
    """Keep — Don't Ask Again (shared with every PC via the wishlist file)."""
    wishlist_store.add_ignored_match(match["wishlist_id"], match["folder_name"])
    resolve(match)
