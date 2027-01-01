"""
steamdb_patches.py — link Steam build IDs and version numbers from SteamDB's
patch-notes RSS feed (https://steamdb.info/api/PatchnotesRSS/?appid=N).

Each feed item is one Steam build: its link is .../patchnotes/<BuildID>/ and
its title or description carries the developer's patch title, which often
names the version ("Hotfix Update 1.0.3 (SteamDB Build 27061036)"). Every item that has
both becomes a version_equivalences pair for the game, so:

  * a NAS/installed version that only has a build (or only a version) gets
    the other half filled in wherever versions are compared or shown, and
  * a tracker that reports only the other half still compares, and
  * a tracker's release code ("v302256-17280") can be matched to the version
    it stands for (db.resolve_version_code).

Pairs already stored (typed by hand or read from a file name) are never
overwritten — the feed only adds what's missing.

Runs inside every version check (VersionCheckWorker, rotating with the
tracker pages), only for games where a link could change something (see
db.get_steamdb_link_candidates). Each Steam app is fetched once per run even
if several games share it, then again after FEED_REFRESH_HOURS — or
FEED_REFRESH_NO_VERSION_HOURS if its feed named no versions last time.
Feeds are taken longest-waiting first, so a run cut short resumes next time.

SteamDB rate-limits (HTTP 429): the run stops there and SteamDB is left
alone until the time it asks for (capped at RATE_LIMIT_MAX_HOURS); the
tracker checks carry on regardless.
"""

import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Optional

import db
from storage import network_cache

log = logging.getLogger(__name__)

FEED_URL = "https://steamdb.info/api/PatchnotesRSS/?appid={appid}"
FEED_REFRESH_HOURS = 20              # once per daily check cycle
FEED_REFRESH_NO_VERSION_HOURS = 24 * 7   # feeds whose titles name no version
FEED_TIMEOUT_SECONDS = 15
FEED_RETRY_FAILED_HOURS = 6         # feed that errored (network, bad reply)
RATE_LIMIT_DEFAULT_HOURS = 1         # 429 without a usable Retry-After
RATE_LIMIT_MAX_HOURS = 12
ENABLED_SETTING = "steamdb_feed_enabled"
COOLDOWN_SETTING = "steamdb_feed_cooldown_until"


class RateLimited(Exception):
    """SteamDB answered 429. .seconds = how long it asked us to wait."""
    def __init__(self, seconds: float):
        super().__init__(f"rate limited for {seconds:.0f}s")
        self.seconds = seconds


_session = None


def _get_session():
    """SteamDB's own session: same browser user agent as the trackers, but
    no automatic retries at all — a 429 must come straight back to sync()."""
    global _session
    if _session is None:
        import requests
        from tracking import version_check as vc
        _session = requests.Session()
        _session.headers.update(vc.SESSION.headers)
        adapter = requests.adapters.HTTPAdapter(max_retries=0)
        _session.mount("https://", adapter)
    return _session

_BUILD_IN_URL_RE = re.compile(r"/patchnotes/(\d{4,})")
_BUILD_IN_TEXT_RE = re.compile(r"\bbuild\s*(?:id)?\s*[:#]?\s*(\d{4,})\b", re.I)


def _setting_key(appid) -> str:
    return f"steamdb_feed_checked.{appid}"


def is_enabled() -> bool:
    return db.get_setting(ENABLED_SETTING, "true") == "true"


# ── Parsing ───────────────────────────────────────────────────────────────────

def _item_build(link: str, guid: str, title: str, desc: str) -> Optional[str]:
    for s in (link, guid):
        m = _BUILD_IN_URL_RE.search(s or "")
        if m:
            return m.group(1)
    for s in (title, desc):
        m = _BUILD_IN_TEXT_RE.search(s or "")
        if m:
            return m.group(1)
    return None


def _title_version(title: str) -> Optional[str]:
    """Highest dotted version named in a patch title, or None. Uses the
    tracker's version patterns but not its exclude list — patch titles say
    "Patch Notes", which tracker pages filter out."""
    from tracking import version_check as vc
    found = []
    for pattern, fmt in vc.VERSION_PATTERNS:
        if fmt != "dotted":
            continue
        for m in pattern.finditer(title or ""):
            raw = m.group(1).strip()
            if raw and not vc._looks_like_date(raw):
                found.append((raw, "dotted"))
    return vc.highest_per_format(found).get("dotted")


def parse_feed(xml_text) -> list:
    """[{"build", "version", "title"}] for each feed item that has a build ID.
    "version" is None when the patch title doesn't name one ("No title",
    "Reason and Madness")."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        log.warning("[STEAMDB] feed is not valid XML: %s", e)
        return []
    out = []
    for item in root.iter("item"):
        def txt(tag):
            el = item.find(tag)
            return (el.text or "").strip() if el is not None else ""
        title = txt("title")
        desc = re.sub(r"<[^>]+>", " ", txt("description"))
        build = _item_build(txt("link"), txt("guid"), title, desc)
        if not build:
            continue
        # SteamDB titles are often generic ("… update for 1 December 2026")
        # with the patch name in the description ("Hotfix Update 1.0.3
        # (SteamDB Build 27061036)"), so check both, title first.
        version = _title_version(title) or _title_version(desc)
        out.append({"build": build, "version": version, "title": title})
    return out


# ── Fetching ──────────────────────────────────────────────────────────────────

def _retry_after_seconds(resp) -> float:
    raw = (resp.headers.get("Retry-After") or "").strip()
    if raw.isdigit():
        secs = float(raw)
    else:
        try:
            from email.utils import parsedate_to_datetime
            secs = (parsedate_to_datetime(raw) - datetime.now(timezone.utc)).total_seconds()
        except Exception:
            secs = RATE_LIMIT_DEFAULT_HOURS * 3600
    return max(60.0, min(secs, RATE_LIMIT_MAX_HOURS * 3600))


def fetch_feed(appid: int) -> Optional[list]:
    """Parsed feed items, or None if it couldn't be fetched.
    Raises RateLimited on HTTP 429."""
    url = FEED_URL.format(appid=int(appid))
    from tracking import request_pacing
    request_pacing.wait_turn(url)
    try:
        resp = _get_session().get(
            url, timeout=FEED_TIMEOUT_SECONDS,
            headers={"Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.5"})
    except Exception as e:
        log.warning("[STEAMDB] %s: %s", url, e)
        return None
    if resp.status_code == 429:
        raise RateLimited(_retry_after_seconds(resp))
    if resp.status_code != 200:
        log.warning("[STEAMDB] %s: HTTP %s", url, resp.status_code)
        return None
    items = parse_feed(resp.content)     # bytes: the XML declares its encoding
    log.info("[STEAMDB] app %s: %d builds, %d with a version", appid, len(items),
             sum(1 for i in items if i["version"]))
    return items


# ── Linking ───────────────────────────────────────────────────────────────────

def link_game_from_items(game_id: int, items: list) -> int:
    """Store a version↔build pair for each item that has both. Returns the
    number of pairs added (existing pairs are left alone)."""
    added = 0
    for it in items:
        if it.get("version") and it.get("build"):
            if db.link_version_pair(game_id, it["version"], it["build"],
                                    keep_existing=True, source="steamdb"):
                added += 1
    return added


def _last_fetch(appid) -> tuple:
    """(when, result) from "<ISO time>|<versions found or 'err'>", or
    (None, "") if this app's feed has never been fetched."""
    raw = db.get_setting(_setting_key(appid), "")
    when_s, _, n = raw.partition("|")
    try:
        return datetime.fromisoformat(when_s), n
    except ValueError:
        return None, ""


def _due(appid) -> bool:
    """True if this app's feed should be fetched again: never fetched, or
    older than its refresh time (longer for feeds that named no versions,
    shorter for ones that failed)."""
    when, n = _last_fetch(appid)
    if when is None:
        return True
    hours = (FEED_RETRY_FAILED_HOURS if n == "err"
             else FEED_REFRESH_NO_VERSION_HOURS if n == "0"
             else FEED_REFRESH_HOURS)
    return datetime.now(timezone.utc) - when >= timedelta(hours=hours)


def _cooling_down() -> bool:
    raw = db.get_setting(COOLDOWN_SETTING, "")
    try:
        return bool(raw) and datetime.now(timezone.utc) < datetime.fromisoformat(raw)
    except ValueError:
        return False


def plan_feeds(force: bool = False) -> list:
    """[(appid, [candidate rows])] to fetch this run — one entry per Steam
    app, however many games share it. Empty when disabled or cooling down
    after a 429."""
    if not is_enabled():
        return []
    if _cooling_down():
        log.info("[STEAMDB] skipped: rate-limited until %s", db.get_setting(COOLDOWN_SETTING, ""))
        return []
    apps: dict = {}
    for c in db.get_steamdb_link_candidates():
        apps.setdefault(c["steam_app_id"], []).append(c)
    todo = [(appid, games) for appid, games in apps.items() if force or _due(appid)]
    # Longest-waiting first: never-fetched apps, then the oldest fetch. A run
    # cut short by a 429 therefore resumes where it stopped next time, and
    # apps that come due again daily can't keep crowding out the rest.
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    todo.sort(key=lambda a: _last_fetch(a[0])[0] or epoch)
    return todo


def _daily_items(appid):
    """Share SteamDB build pairs by app and respect the service-wide cooldown."""
    with network_cache.slot("patches", int(appid)) as record:
        if record is None:
            return fetch_feed(appid)
        if record.fresh():
            items = record.data.get("items")
            if isinstance(items, list) and all(
                    isinstance(item, dict) and isinstance(item.get("build"), str)
                    and item["build"].isdigit() and len(item["build"]) <= 32
                    and "version" in item and (item["version"] is None or
                        isinstance(item["version"], str) and len(item["version"]) <= 128)
                    for item in items):
                return items
            return None
        # Coordinate different games as well. A 429 on one machine pauses
        # requests on the others without denying reads of cached pairs.
        with network_cache.slot("cooldowns", "steamdb") as cooldown:
            if cooldown is None:
                return None
            if cooldown.data:
                until = cooldown.data.get("until", 0)
                if type(until) in (int, float):
                    delay = until - datetime.now(timezone.utc).timestamp()
                    if delay > 0:
                        raise RateLimited(min(delay, RATE_LIMIT_MAX_HOURS * 3600))
            record.write({})
            try:
                items = fetch_feed(appid)
            except RateLimited as exc:
                cooldown.write({"until": datetime.now(timezone.utc).timestamp() + exc.seconds})
                raise
            if items is not None:
                record.write({"items": [dict(build=i["build"], version=i.get("version")) for i in items]},
                             record.stamp)
            return items


def process_feed(appid, games: list) -> Optional[int]:
    """Fetch one app's feed and link it to each of its games. Returns the
    number of pairs added, or None if the feed couldn't be fetched. On a 429
    it records the cooldown and re-raises RateLimited."""
    try:
        items = _daily_items(appid)
    except (OSError, ValueError):
        log.warning("Shared SteamDB feed unavailable", exc_info=True)
        items = None
    except RateLimited as e:
        until = datetime.now(timezone.utc) + timedelta(seconds=e.seconds)
        db.set_setting(COOLDOWN_SETTING, until.isoformat(timespec="seconds"))
        log.warning("[STEAMDB] rate-limited — pausing SteamDB until %s",
                    until.isoformat(timespec="minutes"))
        raise
    if items is None:
        # Record the attempt so a failing feed moves to the back of the queue
        # and is retried after FEED_RETRY_FAILED_HOURS, not first every run.
        db.set_setting(_setting_key(appid),
                       f"{datetime.now(timezone.utc).isoformat(timespec='seconds')}|err")
        return None
    n_versions = sum(1 for it in items if it["version"])
    db.set_setting(_setting_key(appid),
                   f"{datetime.now(timezone.utc).isoformat(timespec='seconds')}|{n_versions}")
    added = 0
    for c in games:
        n = link_game_from_items(c["game_id"], items)
        if n:
            added += n
            log.info("[STEAMDB] %s: linked %d version/build pairs", c["title"], n)
    return added


def sync(progress=None, force: bool = False) -> tuple:
    """Fetch every planned feed on its own (no trackers in between). The
    version check runs these inside its rotation instead; this is for
    callers that only want the SteamDB step. Returns (fetched, added)."""
    todo = plan_feeds(force)
    fetched = added = 0
    for i, (appid, games) in enumerate(todo):
        if progress:
            progress(i + 1, len(todo), f"SteamDB builds {i + 1}/{len(todo)} — {games[0]['title']}")
        try:
            n = process_feed(appid, games)
        except RateLimited:
            break
        if n is not None:
            fetched += 1
            added += n
    return fetched, added
