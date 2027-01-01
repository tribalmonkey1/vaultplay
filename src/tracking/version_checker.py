"""Qt workers for version tracking. Scans, backfills and scheduled library
checks share one worker slot. Wishlist checks can run alongside them.
All tracker and RSS requests share request_pacing.
"""
from core.utils import utcnow as _utcnow
from core.utils import safe_get as _safe_get
import logging
import datetime
import time
from typing import Optional

from PyQt6.QtCore import QThread, pyqtSignal

import db
from tracking import request_pacing
from tracking import tracker_rss
from tracking import version_check as vc

log = logging.getLogger(__name__)

# Spacing between requests lives in request_pacing (per website + overall).
CHECK_DELAY_SECONDS = request_pacing.GLOBAL_GAP_SECONDS


def _numeral_pref_key(site_id) -> str:
    return f"version_site_numerals.{site_id}"


def check_formula_site(names, site, strict: bool = False) -> tuple:
    """Check a formula site for one game, trying each of its names (matched
    title, then cleaned folder name — version_check.tracking_names) in their
    roman/arabic numeral variants (version_check.slug_attempts) until a page
    exists.
    Returns (result, path) for the attempt that decided it: the first "ok",
    the first "error" (retried next run), or the last "no_match". A working
    variant's numeral style is remembered for this site and tried first next
    time; the path that worked is what the tracker stores."""
    pref = db.get_setting(_numeral_pref_key(site["id"]), "")
    if isinstance(names, str):
        names = [names]
    attempts, seen = [], set()
    def add(name, must_mention=None):
        for slug, style in vc.slug_attempts(name, pref):
            if slug not in seen:
                seen.add(slug)
                attempts.append((slug, style, must_mention))
    for name in names:
        add(name)
    # then the main title alone ("Atelier Ryza 2" for "…: Lost Legends & the
    # Secret Fairy") — accepted only if that page mentions the subtitle
    if not strict:      # (a wishlist title is typed in full: no shortening)
        for name in names:
            split = vc.subtitle_split(name)
            if split:
                add(split[0], must_mention=split[1])
    if not attempts:
        return {"status": "no_match"}, None
    for slug, style, must in attempts:      # each request is paced per website
        path = f"/{slug}"
        url = vc.build_url(site["base_url"], path, site["suffix"] or "")
        result = vc.check_tracker({"id": None, "source_url": url}, is_formula_site=True,
                                  must_mention=must, **({"strict": True} if strict else {}))
        if result["status"] == "ok":
            if style and style != pref:
                db.set_setting(_numeral_pref_key(site["id"]), style)
            break
        if result["status"] == "error":
            break
    return result, path


class _Searches:
    """One feed window per site, shared by saved pages and missing games."""

    def __init__(self, batch, scope):
        self.batch = batch
        self.scope = scope
        self.windows = {}
        # A failed page lookup must not turn a successful feed into another
        # gap tomorrow. Only an incomplete local pass holds the window back.
        self.failed = set()

    def _window(self, site):
        sid = site["id"]
        if sid not in self.windows:
            feed = self.batch.get(site["rss_url"])
            old = db.rss_window(sid, self.scope)
            gap = bool(feed and old and not tracker_rss.overlaps(old, feed.ids))
            if gap:
                log.info("RSS window replaced for %s — rechecking older %s games",
                         site["label"], self.scope)
            self.windows[sid] = (site, feed, gap)
        return self.windows[sid]

    def finish(self, *, full=True):
        for sid, (site, feed, _) in self.windows.items():
            if feed and sid not in self.failed and (full or not db.rss_window(sid, self.scope)):
                db.save_rss_window(site, self.scope, feed.ids)
        return sum(feed is None for _, feed, _ in self.windows.values())

    def lookup(self, names, site, *, first=False, known=None, last=None):
        """Try RSS first, then visit the site for new names or gap recovery.
        A quiet feed never clears a saved page, version, or hypervisor flag.
        """
        wishlist = self.scope == "wishlist"
        if not site["rss_url"]:
            return check_formula_site(names, site, strict=wishlist)
        _, feed, gap = self._window(site)
        match = feed.match(site, names, known) if feed else None
        if match:
            path, versions, hv = match
            observed = "|".join(versions.get(k) or "" for k in ("dotted", "plain", "date"))
            reason = getattr(feed, "reason", "Feed")
            if getattr(feed, "cached", False):
                reason += " · Cached"
            changed = not known
            if known:
                # RSS may mention only a dotted version or only a build. Keep
                # the other formats and never regress on an older listing.
                versions, changed = _merge_reading(versions, known)
            expected = "|".join(versions.get(k) or "" for k in ("dotted", "plain", "date"))
            info = (reason, getattr(feed, "title", names[0]), feed.checked_at,
                    observed, site["rss_url"], expected)
            if changed or (hv and not known["hypervisor"]):
                return {
                    "rss_info": info, "status": "ok", "source_url": known["source_url"] if known else
                    vc.build_url(site["base_url"], path, ""),
                    "exact_path": known["is_manual"] if known else True,
                    "hypervisor": hv or bool(known and known["hypervisor"]),
                    **{k + "_version": v for k, v in versions.items()},
                }, path
            if not wishlist and "id" in known.keys():
                # Never credit an older cached entry with a newer page reading.
                if all(not v or v == known[k + "_version"]
                       for k, v in zip(("dotted", "plain", "date"), observed.split("|"))):
                    tracker_rss.save_match(known["id"], info)
            # A listing covers the game even when it has no version or the
            # reading is unchanged. Only absent games need gap recovery.
            return None, path
        # A failed feed can still fall back for a new title. It never counts
        # as a lost window for the rest of the library.
        if not first and (not gap or tracker_rss.recent(last)):
            return None, None
        if known:
            result = vc.check_tracker(known, is_formula_site=wishlist, strict=wishlist)
            result["exact_path"] = known["is_manual"]
            return result, known["path"]
        return check_formula_site(names, site, strict=wishlist)


def _merge_reading(versions, known):
    merged = {}
    changed = False
    for key, value in versions.items():
        old = known[key + "_version"]
        sort = vc.date_sort_key if key == "date" else vc.sort_key
        if value and (not old or sort(value) > sort(old)):
            merged[key] = value
            changed = True
        else:
            merged[key] = old
    return merged, changed


def _record_reading(tracker_id, result):
    db.update_version_tracker_result(
        tracker_id=tracker_id, status=result["status"],
        dotted_version=result.get("dotted_version"), plain_version=result.get("plain_version"),
        date_version=result.get("date_version"), version_codes=result.get("version_codes"),
        hypervisor=result.get("hypervisor"), error_msg=result.get("error_msg"))
    if result.get("rss_info"):
        tracker_rss.save_match(tracker_id, result["rss_info"])


def _library_jobs(sites, candidates=None):
    """Search new candidates first. Any poll must also cover all prior misses
    for that site, or a small scan could advance the window past an older game."""
    jobs = []
    for site in sites:
        sid = site["id"]
        fresh = candidates(sid) if candidates else []
        if site["rss_url"]:
            # A 30-day-old miss still uses RSS while its title hasn't changed.
            fresh = [g for g in fresh if g["log_result"] != "no_match"
                     or g["log_key"] != vc.tracking_key(g)]
        jobs.extend((game, site, True) for game in fresh)
        if site["rss_url"] and site["auto_track_new_games"]:
            seen = {g["id"] for g in fresh}
            for game in db.get_rss_candidates_for_site(sid):
                if game["id"] not in seen:
                    renamed = game["log_key"] != vc.tracking_key(game)
                    jobs.append((game, site, renamed))
    return jobs


def _discover(worker, jobs, label, offset=0, *, tracked=(), sites=None):
    """Shared scan, backfill and scheduled discovery path."""
    searches = _Searches(worker.rss, "library")
    found = checked = errors = 0
    # Only the daily/full pass can advance a previous library window.
    # A scan or backfill can establish the initial baseline.
    if sites:
        for site in sites.values():
            searches._window(site)
    total = offset + len(jobs) + len(tracked)
    rot = request_pacing.Rotation(jobs, host=lambda j: request_pacing.host_of(j[1]["base_url"]))
    next_progress = 0
    for i, (game, site, first) in enumerate(rot, offset + 1):
        title = game["title"] or game["display_name"] or game["folder_name"]
        # RSS-only lookups can finish by the thousands in a second. Each
        # progress signal also refreshes the site counts in the backfill UI.
        if not site["rss_url"] or i == total or time.monotonic() >= next_progress:
            worker.progress.emit(i, total, f"{label} {i}/{total} — {title} @ {site['label']}")
            next_progress = time.monotonic() + 0.25
        checked += 1
        try:
            result, path = searches.lookup(vc.tracking_names(game), site, first=first,
                                           last=game["last_attempted_at"])
            if result is None:
                continue
            if result["status"] == "ok":
                tracker = db.add_version_tracker(game["id"], site["id"], path,
                                                 is_manual=result.get("exact_path", False))
                _record_reading(tracker["id"], result)
                found += 1
            elif result["status"] == "no_match":
                db.log_autotrack_attempt(game["id"], site["id"], "no_match",
                                         vc.tracking_key(game))
            else:
                errors += 1
                log.warning("%s error: %s @ %s — %s", label, title, site["label"],
                            result.get("error_msg"))
        except Exception:
            searches.failed.add(site["id"])
            errors += 1
            log.exception("%s failed: %s @ %s", label, title, site["label"])
    for tracker in tracked:
        checked += 1
        site = sites[tracker["site_id"]]
        try:
            result, _ = searches.lookup(vc.tracking_names(tracker), site, known=tracker,
                                        last=tracker["last_checked_at"])
            if result:
                _record_reading(tracker["id"], result)
                found += result["status"] == "ok"
                errors += result["status"] == "error"
        except Exception:
            errors += 1
            searches.failed.add(site["id"])
            log.exception("RSS check failed for tracker %s", tracker["id"])
    if tracked:
        worker.progress.emit(total, total, f"RSS — checked {len(tracked)} tracked games")
    return found, checked, errors + searches.finish(full=sites is not None)


class _VersionWorker(QThread):
    progress = pyqtSignal(int, int, str)
    finished = pyqtSignal(int, int, int)

    def __init__(self):
        super().__init__()
        self.rss = tracker_rss.Batch()
        self.failure = ""

    def run(self):
        # Every exit must release the shared worker slot and its UI controls.
        try:
            result = self._run()
        except Exception as exc:
            log.warning("%s failed", type(self).__name__, exc_info=True)
            self.failure = str(exc) or type(exc).__name__
            result = (0, 0, 1)
        self.finished.emit(*result)


class VersionAutoTrackWorker(_VersionWorker):
    """Look up newly scanned games on each applicable formula site."""

    def __init__(self, new_game_ids: list):
        super().__init__()
        self._new_game_ids = list(new_game_ids)

    def _run(self):
        sites = [s for s in db.get_version_sites() if s["auto_track_new_games"]]
        jobs = _library_jobs(sites, lambda sid: db.get_unattempted_new_games_for_site(
            sid, self._new_game_ids))
        return _discover(self, jobs, "Auto-track")


def backfill_jobs(site_id):
    """Used by both the confirmation dialog and the worker."""
    sites = [s for s in db.get_version_sites() if s["id"] == site_id]
    return _library_jobs(sites, db.get_backfill_candidates_for_site)


class VersionBackfillWorker(_VersionWorker):
    """Apply the same discovery rules to an existing library for one site."""

    def __init__(self, site_id: int):
        super().__init__()
        self._site_id = site_id

    def _run(self):
        return _discover(self, backfill_jobs(self._site_id), "Backfill")


# ── WishlistTrackWorker ───────────────────────────────────────────────────────

def wishlist_items_due() -> list:
    """Wishlist items whose tracker check is due (wishlist_tracking.is_due),
    or [] when the wishlist isn't set up / no formula sites exist."""
    from wishlist import wishlist_store
    from wishlist import wishlist_tracking as wt
    try:
        if not wishlist_store.is_configured():
            return []
        sites = [s for s in db.get_version_sites() if s["auto_track_new_games"]]
        if not sites:
            return []
        out = []
        for it in wishlist_store.get_items():
            covered = [s for s in sites if wt.site_covers(it, s)]
            if covered and wt.is_due(it):
                out.append(it)
            elif wt.can_check(it) and any(wt.awaiting_rss(it, s) for s in covered):
                # Only poll the RSS sites. Leave other sites' schedules alone.
                out.append(dict(it, _rss_only=True))
        return out
    except Exception:
        log.warning("Wishlist tracker: couldn't read the wishlist", exc_info=True)
        return []


def wishlist_items_now(item_ids: list) -> list:
    """These wishlist items, to check now whatever their schedule (Refresh
    Metadata) — if they're out (or might be) and a tracker covers one of
    their platforms."""
    from wishlist import wishlist_store
    from wishlist import wishlist_tracking as wt
    sites = [s for s in db.get_version_sites() if s["auto_track_new_games"]]
    out = []
    for iid in item_ids:
        it = wishlist_store.get_item(iid)
        if it and wt.can_check(it) and any(wt.site_covers(it, s) for s in sites):
            out.append(dict(it, _force=True))
    return out


class WishlistTrackWorker(_VersionWorker):
    """
    Looks up due wishlist items (wishlist_tracking.is_due) on the formula
    sites for their platforms. The same RSS and gap rules apply as in the
    library. Save each item once all of its sites have finished.

    finished(found, checked, errors): found = items found for a platform
    for the first time.
    """
    def __init__(self, items: Optional[list] = None):
        super().__init__()
        self._items = items

    def _run(self):
        from wishlist import wishlist_store
        from wishlist import wishlist_tracking as wt
        items = self._items if self._items is not None else wishlist_items_due()
        sites = [s for s in db.get_version_sites() if s["auto_track_new_games"]]
        if not items or not sites:
            return 0, 0, 0
        searches = _Searches(self.rss, "wishlist")
        ops = [(it, s) for it in items for s in sites if wt.site_covers(it, s)
               and (not it.get("_rss_only") or wt.awaiting_rss(it, s))]
        left = {}
        for it, _s in ops:
            left[it["id"]] = left.get(it["id"], 0) + 1
        results = {it["id"]: [] for it in items}
        found = checked = errors = 0
        log.info("Wishlist tracker: %d item(s), %d site lookup(s)", len(left), len(ops))
        rot = request_pacing.Rotation(
            ops, host=lambda op: request_pacing.host_of(op[1]["base_url"]))
        for i, (item, site) in enumerate(rot):
            title = item["title"]
            self.progress.emit(i + 1, len(ops),
                               f"Wishlist tracker {i + 1}/{len(ops)} — {title} @ {site['label']}")
            known = wt.hit_for_site(item, site["base_url"])
            try:
                if known and known.get("url") and not site["rss_url"]:
                    path = known.get("path")
                    res = vc.check_tracker({"id": None, "source_url": known["url"]},
                                           is_formula_site=True, strict=True)
                    res["exact_path"] = known.get("exact_path", False)
                else:
                    saved = wt.saved_page(known)
                    res, path = searches.lookup(
                        [title], site, first=not wt.awaiting_rss(item, site),
                        known=saved, last=wt.site_checked_at(item, site, known))
            except Exception as e:
                searches.failed.add(site["id"])
                res, path = {"status": "error", "error_msg": str(e)}, None
            checked += 1
            if res and res["status"] == "error":
                errors += 1
                log.warning("Wishlist tracker error: %s @ %s — %s",
                            title, site["label"], res.get("error_msg"))
            elif res and res["status"] == "ok":
                log.info("Wishlist tracker hit: %s @ %s → dotted=%s plain=%s date=%s",
                         title, site["label"], res.get("dotted_version"),
                         res.get("plain_version"), res.get("date_version"))
            if res is not None:  # Avoid rewriting the shared file on a quiet feed.
                results[item["id"]].append(
                    ({"base_url": site["base_url"], "label": site["label"],
                      "title": title, "platform": site["platform"] or "pc"}, path, res))
            left[item["id"]] -= 1
            if left[item["id"]] == 0 and results[item["id"]]:
                first = {"hit": []}

                def _apply(tr, rs=results[item["id"]], keep=wt.item_platforms(item)):
                    first["hit"] = wt.apply_results(tr, rs, keep_platforms=keep,
                                                    rss_only=item.get("_rss_only", False))
                if not wishlist_store.update_tracker(item["id"], _apply):
                    errors += 1
                    searches.failed.update(searches.windows)
                    log.warning("Wishlist tracker: couldn't save the result for '%s'", title)
                elif first["hit"]:
                    found += 1
        errors += searches.finish(full=not any(it.get("_force") for it in items))
        log.info("Wishlist tracker done: %d first hit(s), %d check(s), %d error(s)",
                 found, checked, errors)
        return found, checked, errors


# ── VersionCheckWorker ────────────────────────────────────────────────────────

class VersionCheckWorker(_VersionWorker):
    """Poll daily RSS, plus ordinary pages and SteamDB when those are due."""

    def __init__(self, rss_only=False):
        super().__init__()
        self.rss_only = rss_only

    def _run(self):
        from tracking import steamdb_patches as sdb
        try:
            feeds = [] if self.rss_only else sdb.plan_feeds()
        except Exception:
            log.exception("VersionCheckWorker: planning SteamDB feeds failed")
            feeds = []
        sites = {s["id"]: s for s in db.get_version_sites()
                 if s["auto_track_new_games"] and s["rss_url"]}
        tracked, trackers = [], []
        for tracker in db.get_all_trackers():
            if tracker["site_id"] in sites:
                tracked.append(tracker)
            elif not self.rss_only:
                trackers.append(tracker)
        pending = _library_jobs(sites.values())
        total = len(feeds) + len(trackers) + len(pending) + len(tracked)
        log.info("VersionCheckWorker: %d trackers, %d SteamDB feeds", len(trackers), len(feeds))

        # One rotation over every website, SteamDB included, so consecutive
        # requests go to different sites (request_pacing). A game's trackers
        # wait until its SteamDB feed has been read, so release codes and
        # build/version links are in place when their results are saved.
        steamdb_host = request_pacing.host_of(sdb.FEED_URL)
        feed_pending: dict = {}                 # game_id -> pending feed count
        for _, games in feeds:
            for c in games:
                feed_pending[c["game_id"]] = feed_pending.get(c["game_id"], 0) + 1

        def release(games):
            for c in games:
                feed_pending[c["game_id"]] -= 1

        jobs = [("feed", f) for f in feeds] + [("tracker", t) for t in trackers]
        rot = request_pacing.Rotation(
            jobs,
            host=lambda j: steamdb_host if j[0] == "feed"
                           else request_pacing.host_of(j[1]["source_url"]),
            ready=lambda j: j[0] == "feed" or feed_pending.get(j[1]["game_id"], 0) <= 0)

        found = checked = errors = 0
        fetched = linked = 0
        for i, (kind, item) in enumerate(rot):
            if kind == "feed":
                appid, games = item
                self.progress.emit(i + 1, total,
                                   f"Checking {i+1}/{total} — SteamDB builds: {games[0]['title']}")
                try:
                    n = sdb.process_feed(appid, games)
                    if n is not None:
                        fetched += 1
                        linked += n
                except sdb.RateLimited:
                    # leave SteamDB alone for the rest of the run
                    skipped = rot.drop_host(steamdb_host)
                    total -= len(skipped)
                    for skipped_kind, skipped_item in skipped:
                        if skipped_kind == "feed":
                            release(skipped_item[1])
                except Exception:
                    log.exception("SteamDB feed for app %s failed", appid)
                release(games)
                continue

            tracker = item
            title = _safe_get(tracker, "title") or _safe_get(tracker, "display_name") or ""
            site_label = _safe_get(tracker, "label") or ""
            self.progress.emit(i + 1, total,
                               f"Checking {i+1}/{total} — {title} @ {site_label}")
            checked += 1
            try:
                result = vc.check_tracker(tracker, is_formula_site=False)
                status = result["status"]
                _record_reading(tracker["id"], result)
            except Exception:
                errors += 1
                log.warning("Tracker %s failed", tracker["id"], exc_info=True)
                continue
            if status == "ok":
                found += 1
            elif status == "error":
                errors += 1

        if sites:
            extra, polled, failed = _discover(self, pending, "RSS", total - len(pending) - len(tracked),
                                              tracked=tracked, sites=sites)
            db.rss_library_complete(site["rss_url"] for site in sites.values())
            found += extra
            checked += polled
            errors += failed
        if fetched:
            log.info("VersionCheckWorker: SteamDB feeds %d, new links %d", fetched, linked)
        if not self.rss_only and (total or db.get_setting("version_check_last_run_at")):
            db.set_setting("version_check_last_run_at", _utcnow().isoformat())
        log.info("VersionCheckWorker done: found=%d checked=%d errors=%d",
                 found, checked, errors)
        # SteamDB links can change which games have updates even when no
        # tracker was checked, so count feeds as "checked" for the refresh.
        return found, checked or fetched, errors


# ── Timer helpers ─────────────────────────────────────────────────────────────

def get_next_check_delay_ms() -> Optional[int]:
    if db.get_setting("version_check_auto", "true") != "true":
        return None
    delays = [regular_delay_ms(), tracker_rss.due_in_ms()]
    return min((d for d in delays if d is not None), default=None)


def regular_delay_ms() -> Optional[int]:
    """
    Compute how many milliseconds until the next background recheck should fire.

    Returns:
        None         — version_check_auto is disabled, don't arm any timer
        0            — overdue or first-ever run (but NOT a true first-ever run
                       with no last_run_at — see note), fire immediately
        positive int — arm a QTimer for this many milliseconds

    First-ever-run rule (from spec):
        If last_run_at is blank AND this is the app's first launch after a scan
        has run (i.e. there ARE trackers in the DB), stamp last_run_at to now
        and return the full interval — don't fire immediately, because the
        new-game auto-track pass already ran on the first scan and we don't
        want to hammer sites twice in quick succession.

        A feed can discover the very first tracker, even if all searches
        have missed so far.
    """
    if db.get_setting("version_check_auto", "true") != "true":
        return None

    try:
        interval_hours = int(
            db.get_setting("version_check_interval_hours", "24"))
    except (ValueError, TypeError):
        interval_hours = 24

    interval_ms = max(1, interval_hours) * 3600 * 1000

    last_run_str = db.get_setting("version_check_last_run_at", "")

    if not last_run_str:
        # First-ever run
        if not _has_scheduled_checks():
            return None  # nothing to check yet
        # Stamp now and arm for the full interval
        db.set_setting("version_check_last_run_at",
                       _utcnow().isoformat())
        return interval_ms

    try:
        last_run = datetime.datetime.fromisoformat(
            last_run_str.replace("T", " ")[:19])
    except (ValueError, TypeError):
        # Unparseable timestamp — fire immediately
        return 0

    elapsed_ms = int(
        (_utcnow() - last_run).total_seconds() * 1000)
    remaining  = interval_ms - elapsed_ms

    return max(0, remaining)


def _has_scheduled_checks() -> bool:
    with db.get_connection() as conn:
        return bool(conn.execute("""
            SELECT EXISTS(SELECT 1 FROM version_trackers)
                OR EXISTS(SELECT 1 FROM version_sites
                          WHERE auto_track_new_games=1 AND rss_url!='')
        """).fetchone()[0])


def estimate_check_seconds(op_count: int) -> int:
    """
    Estimate total seconds for op_count individual HTTP checks.
    Uses CHECK_DELAY_SECONDS between checks plus a ~2s average fetch time.
    """
    return int(op_count * (CHECK_DELAY_SECONDS + 2.0))
