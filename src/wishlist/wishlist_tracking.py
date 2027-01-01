"""
wishlist_tracking.py — version-tracker checks for wishlist items.

Each wishlist item is looked up on the formula tracker sites (the ones that
auto-track new library games) for ITS platforms — a Switch tracker is never
asked about a PC-only game — by its title, once it's out (or could be),
going by its typed release date (release_dates.py):

    not out yet / TBA / unreadable   not checked
    out, or no date                  every 2 weeks
    out 6+ months, never found       monthly

State lives in the item's "tracker" dict in the shared wishlist.json, so
every PC sees the same hits and nobody checks an item another PC just did:

    {"checked_at":       ISO time of the last completed check,
     "first_checked_at": ISO time of the first one,
     "first_hit_at":     ISO time a tracker first had it ("" = never),
     "misses": {<normalized site>: [platform, title] searched without a hit},
     "hits": {<site base url>: {"label", "platform", "path", "url", "dotted",
                                "plain", "date", "found_at"}}}

An item's platforms are its "platforms" list (none = PC, as for library
games). A platform's hit is "new" for 7 days after it's first found, on
every PC — so two people sharing the wishlist both get to see it, and a game
found on Switch first is new again when its PC release turns up. Each PC
also gets one bell notification per (item, platform), remembered in its own
settings.
"""
import datetime
import json
import logging
from typing import Optional

from catalog import release_dates

log = logging.getLogger(__name__)

INTERVAL_DAYS = 14
SLOW_INTERVAL_DAYS = 30
SLOW_AFTER_DAYS = 182          # ~6 months out without a hit → monthly
NEW_DAYS = 7
NOTIFY_WITHIN_DAYS = 30        # a PC opened after a long break isn't flooded
_NOTIFIED_KEY = "wishlist_tracker_notified"


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _parse(ts) -> Optional[datetime.datetime]:
    try:
        return datetime.datetime.fromisoformat(str(ts)[:26]) if ts else None
    except ValueError:
        return None


def item_platforms(item) -> list:
    """The item's platforms; none set (older items) means PC."""
    from emulation import platforms as plat
    ps = item.get("platforms") if isinstance(item, dict) else None
    ps = [p for p in (ps or []) if plat.is_valid_platform(p)]
    return ps or [plat.PC]


def site_covers(item, site) -> bool:
    """Does this tracker site cover one of the item's platforms?"""
    try:
        sp = site["platform"]
    except (KeyError, IndexError, TypeError):
        sp = None
    return (sp or "pc") in item_platforms(item)


def _site_platforms() -> dict:
    """This PC's sites: normalized base url → platform (for hits saved
    before hits recorded their platform)."""
    try:
        import db
        return {_norm(s["base_url"]): s["platform"] or "pc" for s in db.get_version_sites()}
    except Exception:
        return {}


def hit_platform(base_url: str, hit: dict, sites: Optional[dict] = None) -> str:
    p = hit.get("platform") if isinstance(hit, dict) else None
    if p:
        return p
    sites = _site_platforms() if sites is None else sites
    return sites.get(_norm(base_url), "pc")


def tracker(item) -> dict:
    tr = item.get("tracker") if isinstance(item, dict) else None
    return tr if isinstance(tr, dict) else {}


def _all_hits(item) -> dict:
    h = tracker(item).get("hits")
    return h if isinstance(h, dict) else {}


def hits(item, sites=None) -> dict:
    """Hits on the item's platforms (one dropped from the item no longer
    counts)."""
    want = set(item_platforms(item))
    out = {}
    for base, h in _all_hits(item).items():
        if not isinstance(h, dict):
            continue
        if "platform" not in h and sites is None:
            sites = _site_platforms()
        if hit_platform(base, h, sites or {}) in want:
            out[base] = h
    return out


def platform_hits(item, sites=None) -> dict:
    """{platform: {"version", "found_at", "sites": [labels], "links":
    [(version, site label, page url, hypervisor)], "hypervisor"}} — what was
    found for each of the item's platforms, in the item's platform order.
    hypervisor: a tracker page flags the release as needing HYPERVISOR."""
    from tracking import version_check as vc
    by = {}
    if sites is None:
        sites = _site_platforms() if any(isinstance(h, dict) and not h.get("platform")
                                         for h in _all_hits(item).values()) else {}
    for base, h in hits(item, sites).items():
        by.setdefault(hit_platform(base, h, sites), []).append(h)
    out = {}
    for p in item_platforms(item):
        hs = by.get(p)
        if not hs:
            continue
        found = min((h.get("found_at") or "") for h in hs) or ""
        pc = p == "pc"          # HYPERVISOR flags only mean something for PC
        out[p] = {"version": _best_version(hs, vc), "found_at": found,
                  "sites": [h.get("label") or "" for h in hs],
                  "links": [(_best_version([h], vc), h.get("label") or "", h.get("url") or "",
                             pc and bool(h.get("hypervisor"))) for h in hs],
                  # HV from the tracker(s) whose version is the one shown
                  "hypervisor": pc and any(h.get("hypervisor") for h in hs
                                           if _best_version([h], vc) == _best_version(hs, vc))}
    return out


def platform_entries(item) -> dict:
    """{platform: [tracker entries, newest version first]} for the item's
    platforms that have hits — same entry shape and order as a library
    game's trackers (db.sort_tracker_versions). HV only counts on PC."""
    import db
    sites = _site_platforms()
    checked = tracker(item).get("checked_at")
    by = {}
    for base, h in hits(item).items():
        p = hit_platform(base, h, sites)
        by.setdefault(p, []).append({
            "label": h.get("label") or "", "url": h.get("url") or "",
            "dotted": h.get("dotted"), "plain": h.get("plain"), "date": h.get("date"),
            "hypervisor": p == "pc" and bool(h.get("hypervisor")),
            "checked_at": checked, "found_at": h.get("found_at"), "status": "ok"})
    return {p: db.sort_tracker_versions(by[p]) for p in item_platforms(item) if p in by}


def _best_version(hs: list, vc) -> str:
    dotted = [h["dotted"] for h in hs if h.get("dotted")]
    if dotted:
        return "v" + max(dotted, key=vc.sort_key).lstrip("vV")
    plain = [h["plain"] for h in hs if h.get("plain")]
    if plain:
        return "Build " + max(plain, key=vc.sort_key)
    dates = [h["date"] for h in hs if h.get("date")]
    return max(dates) if dates else ""


def hit_summary(item) -> str:
    """Short text for the tile's version strip: "Switch v1.0.3", or
    "Switch + PC" when found for more than one platform."""
    from emulation import platforms as plat
    ph = platform_hits(item)
    if not ph:
        return ""
    if len(ph) == 1:
        p, info = next(iter(ph.items()))
        return f"{plat.platform_label(p)} {info['version'] or '?'}".strip()
    return " + ".join(plat.platform_label(p) for p in ph)


def hit_hypervisor(item) -> bool:
    """A tracker page for one of its platforms flags HYPERVISOR."""
    return any(i.get("hypervisor") for i in platform_hits(item).values())


def hit_lines(item) -> list:
    """One line per platform found: "Switch: v1.0.3 (Site A, found Dec 4)"."""
    from emulation import platforms as plat
    out = []
    for p, info in platform_hits(item).items():
        when = _parse(info["found_at"])
        bits = ", ".join(x for x in [", ".join(s for s in info["sites"] if s),
                                     f"found {when:%b} {when.day}" if when else ""] if x)
        out.append(f"{plat.platform_label(p)}: {info['version'] or 'found'}"
                   + (" · HYPERVISOR" if info.get("hypervisor") else "")
                   + (f" ({bits})" if bits else ""))
    return out


def _norm(base_url: str) -> str:
    try:
        import db
        return db._normalize_base_url(base_url or "")
    except Exception:
        return (base_url or "").rstrip("/").lower()


def hit_for_site(item, base_url: str) -> Optional[dict]:
    """The stored hit for this site, matching its address loosely (another
    PC may have written it with a trailing slash or different case)."""
    want = _norm(base_url)
    for base, h in hits(item).items():
        if _norm(base) == want:
            return h
    return None


def has_hit(item) -> bool:
    return bool(hits(item))


def new_platforms(item, now: Optional[datetime.datetime] = None) -> list:
    """Platforms first found on a tracker within the last 7 days."""
    now = now or _now()
    out = []
    for p, info in platform_hits(item).items():
        first = _parse(info["found_at"])
        if first and now - first < datetime.timedelta(days=NEW_DAYS):
            out.append(p)
    return out


def is_new(item, now: Optional[datetime.datetime] = None) -> bool:
    """A platform of it was first found on a tracker within the last 7 days."""
    return bool(new_platforms(item, now))


def interval_days(item, now: Optional[datetime.datetime] = None) -> int:
    """2 weeks; monthly once it's been out (or checked) 6+ months unfound."""
    if has_hit(item):
        return INTERVAL_DAYS
    now = now or _now()
    since = []
    r = release_dates.read(item.get("release_date", ""))
    if r.start:
        since.append(datetime.datetime.combine(r.start, datetime.time()))
    first = _parse(tracker(item).get("first_checked_at"))
    if first:
        since.append(first)
    if since and now - max(since) >= datetime.timedelta(days=SLOW_AFTER_DAYS):
        return SLOW_INTERVAL_DAYS
    return INTERVAL_DAYS


def can_check(item, now: Optional[datetime.datetime] = None) -> bool:
    return bool((item.get("title") or "").strip()) and release_dates.is_out(
        release_dates.read(item.get("release_date", "")), (now or _now()).date()) is True


def awaiting_rss(item, site) -> bool:
    """Another site's check (or a network error) isn't evidence of a miss."""
    if not site["rss_url"]:
        return False
    if hit_for_site(item, site["base_url"]):
        return True
    misses = tracker(item).get("misses") or {}
    return bool(isinstance(misses, dict)
                and misses.get(_norm(site["base_url"])) == [site["platform"] or "pc", item["title"]])


def saved_page(hit):
    """Adapt a shared wishlist hit to the same shape as a library tracker."""
    if not hit or not hit.get("url"):
        return None
    return {"id": None, "path": hit.get("path"), "source_url": hit["url"],
            "is_manual": hit.get("exact_path", False), "hypervisor": hit.get("hypervisor"),
            **{k + "_version": hit.get(k) for k in ("dotted", "plain", "date")}}


def site_checked_at(item, site, hit):
    tr = tracker(item)
    times = tr.get("site_checked_at") or {}
    return times.get(_norm(site["base_url"])) or (hit or {}).get("found_at") or tr.get("checked_at")


def is_due(item, now: Optional[datetime.datetime] = None) -> bool:
    """Should this item be checked now?"""
    now = now or _now()
    if not can_check(item, now):
        return False                       # not out yet, TBA, or unreadable
    last = _parse(tracker(item).get("checked_at"))
    if any(not h.get("strict") for h in _all_hits(item).values() if isinstance(h, dict)):
        return True     # found before redirects were checked strictly: check again now
    return last is None or now - last >= datetime.timedelta(days=interval_days(item, now))


def latest_version(item, platform: Optional[str] = None) -> str:
    """The highest version the trackers report ("v1.0.3", "Build 15541", or
    "") — for one platform, or across all; dotted versions first, as on a
    library game's info card."""
    from tracking import version_check as vc
    sites = _site_platforms()
    hs = [h for b, h in hits(item).items()
          if platform is None or hit_platform(b, h, sites) == platform]
    return _best_version(hs, vc)


def apply_results(tr: dict, results: list, now: Optional[datetime.datetime] = None,
                  keep_platforms: Optional[list] = None, *, rss_only: bool = False) -> list:
    """Record one completed check of an item into its tracker dict. results:
    [(site_row_like, path, check_result)] — site rows carry base_url, label,
    platform. Returns the platforms found for the FIRST time. An item whose
    every site errored isn't marked checked, so it's retried next time
    instead of waiting two weeks. keep_platforms: hits for any other
    platform (one taken off the item) are dropped."""
    now = now or _now()
    stamp = now.isoformat(timespec="seconds")
    if results and all(r["status"] == "error" for _s, _p, r in results):
        return []
    sites = _site_platforms()
    old = tr.get("hits") if isinstance(tr.get("hits"), dict) else {}
    had = {hit_platform(b, h, sites) for b, h in old.items() if isinstance(h, dict)}
    if not rss_only:
        tr["checked_at"] = stamp
    tr.setdefault("first_checked_at", stamp)
    h = tr.get("hits") if isinstance(tr.get("hits"), dict) else {}
    misses = tr.get("misses") if isinstance(tr.get("misses"), dict) else {}
    for site, path, res in results:
        base = _norm(site["base_url"])
        if res["status"] != "error":
            tr.setdefault("site_checked_at", {})[base] = stamp
        if res["status"] == "no_match" and res.get("page_found"):
            # the game's page, with no version on it: still a hit ("?")
            res = {**res, "status": "ok", "dotted_version": None,
                   "plain_version": None, "date_version": None}
        if res["status"] == "no_match":
            if site.get("title"):
                misses[base] = [site.get("platform") or "pc", site["title"]]
            # the page it was found on is now someone else's (or a site's
            # guess): the hit goes
            for b in [b for b in h if _norm(b) == _norm(site["base_url"])]:
                del h[b]
            continue
        if res["status"] != "ok":
            continue      # an error keeps the last hit (retried next time)
        misses.pop(base, None)
        key = next((b for b in h if _norm(b) == _norm(site["base_url"])), site["base_url"])
        prev = h.get(key) or {}
        h[key] = {"label": site.get("label") or key, "platform": site.get("platform") or "pc",
                  "path": path, "strict": True,
                  "exact_path": bool(res.get("exact_path")),
                  # only PC trackers' flags count
                  "hypervisor": bool(res.get("hypervisor"))
                  and (site.get("platform") or "pc") == "pc",
                  "url": res.get("source_url") or "",
                  "dotted": res.get("dotted_version"), "plain": res.get("plain_version"),
                  "date": res.get("date_version"),
                  "found_at": prev.get("found_at") or stamp}
    if keep_platforms is not None:
        h = {b: x for b, x in h.items() if hit_platform(b, x, sites) in keep_platforms}
    tr["hits"] = h
    tr["misses"] = misses
    now_have = {hit_platform(b, x, sites) for b, x in h.items()}
    if h and not tr.get("first_hit_at"):
        tr["first_hit_at"] = stamp
    tr.setdefault("first_hit_at", "")
    return sorted(now_have - had)


# ── Per-PC notifications ──────────────────────────────────────────────────────

def notify_new_hits(items: list, now: Optional[datetime.datetime] = None) -> int:
    """Bell notification on THIS PC for each (item, platform) hit it hasn't
    announced yet — the check may have run on another PC. One grouped
    notification per call. Returns how many (item, platform) hits it
    announced."""
    import db
    now = now or _now()
    if not items:
        # A disconnected share can look like an empty wishlist. Keep the
        # per-PC markers so reconnecting won't announce everything again.
        return 0
    sites = _site_platforms()
    readings = [(it, platform_hits(it, sites)) for it in items]
    with db.get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT value FROM settings WHERE key=?", (_NOTIFIED_KEY,)).fetchone()
        try:
            seen = json.loads(row[0]) if row else {}
        except (TypeError, ValueError):
            seen = {}
        if not isinstance(seen, dict):
            seen = {}
        return _publish_hits(conn, readings, seen, now, row[0] if row else "")


def _publish_hits(conn, readings, seen, now, previous):
    from db.notifications import _add
    from emulation import platforms as plat
    fresh = []                     # (item, [platforms])
    versions = {}
    for it, ph in readings:
        if not ph:
            continue
        prev = seen.get(it.get("id"))
        if not isinstance(prev, dict):
            # older record (one string per item): everything found then was shown
            prev = {p: "" for p in ph} if prev else {}
        new = []
        for p, info in ph.items():
            if p in prev:
                continue
            prev[p] = info["found_at"]
            when = _parse(info["found_at"])
            if when and now - when <= datetime.timedelta(days=NOTIFY_WITHIN_DAYS):
                new.append(p)
        seen[it["id"]] = prev
        if new:
            fresh.append((it, new))
            versions = ph
    ids = {it.get("id") for it, _ in readings}
    seen = {k: v for k, v in seen.items() if k in ids}      # items that left the wishlist
    serialized = json.dumps(seen)
    if serialized != previous:
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                     (_NOTIFIED_KEY, serialized))
    if not fresh:
        return 0
    names = lambda ps: " and ".join(plat.platform_label(p) for p in ps)
    if len(fresh) == 1:
        it, ps = fresh[0]
        title = f"{it['title']} is on a tracker for {names(ps)}"
        vers = [f"{plat.platform_label(p)} {versions[p]['version']}" for p in ps
                if versions[p]["version"]]
        message = (("Latest " + ", ".join(vers) + " \u00b7 ") if vers else "") + \
            "open it in your Wishlist"
    else:
        title = f"{len(fresh)} wishlist games found on trackers"
        parts = [f"{it['title']} ({', '.join(plat.platform_label(p) for p in ps)})"
                 for it, ps in fresh]
        message = ", ".join(parts[:6]) + (f" and {len(parts) - 6} more" if len(parts) > 6 else "")
    _add(conn, "wishlist_tracker_hit", title, message, dedup=False)
    log.info("Wishlist tracker: notified %s", "; ".join(
        f"{it['title']} ({', '.join(ps)})" for it, ps in fresh))
    return sum(len(ps) for _it, ps in fresh)


# ── When the game arrives in the library ─────────────────────────────────────

def carry_to_game(item, game_id: int) -> int:
    """A wishlist item became a library game: give the game the tracker
    pages the wishlist already found for that game's platform, on sites this
    PC has, so the library doesn't search again. Returns how many trackers
    it added."""
    import db
    added = 0
    try:
        sites = {db._normalize_base_url(s["base_url"]): s for s in db.get_version_sites()}
        have = {t["site_id"] for t in db.get_trackers_for_game(game_id)}
    except Exception as e:
        log.warning("Wishlist tracker: couldn't read trackers for game %s: %s", game_id, e)
        return 0
    try:
        game_platform = db.get_game_platform(game_id) or "pc"
    except Exception:
        game_platform = "pc"
    site_plat = _site_platforms()
    for base, h in hits(item).items():
        if hit_platform(base, h, site_plat) != game_platform:
            continue          # the Switch page doesn't belong to the PC copy
        site = sites.get(db._normalize_base_url(base))
        if not site or site["id"] in have or not h.get("path"):
            continue
        try:
            t = db.add_version_tracker(game_id, site["id"], h["path"],
                                       is_manual=bool(h.get("exact_path")))
            db.update_version_tracker_result(
                tracker_id=t["id"], status="ok", dotted_version=h.get("dotted"),
                plain_version=h.get("plain"), date_version=h.get("date"),
                hypervisor=bool(h.get("hypervisor")))
            have.add(site["id"])
            added += 1
        except Exception as e:
            log.warning("Wishlist tracker: couldn't carry %s to game %s: %s", base, game_id, e)
    if added:
        log.info("Wishlist tracker: '%s' brought %d tracker(s) to the library",
                 item.get("title"), added)
    return added
