"""Optional listing feeds for formula trackers. A batch belongs to one check,
including its wishlist pass. One daily request per feed, coordinated on the share when connected.
"""
from collections import defaultdict
import hashlib
import html
import json
import time
from datetime import datetime, timezone
import logging
import re
import threading
from typing import NamedTuple
from urllib.parse import unquote, urljoin, urlsplit
import xml.etree.ElementTree as ET

import requests

import db
from storage import network_cache
from tracking import request_pacing
from tracking import version_check as vc

log = logging.getLogger(__name__)

# Keep sequel numbers and subtitles. Strip only recognizable post decorations.
_POST_NUMBER = re.compile(r"^#\d+\s+(?:HYPERVISOR\s+)?", re.I)
_VERSION = re.compile(r" (?:[-–—|:] *)?[\[(]? *(?:v(?:ersion)?[.:]? *\d|build *#?\d)", re.I)


# Keep the page checker's retry policy separate. Even a read timeout uses
# the daily feed request, so let the next scheduled poll handle recovery.
SESSION = requests.Session()
SESSION.headers.update(vc.SESSION.headers)
DAY = 24 * 3600
_fetch_lock = threading.Lock()
_retry_after = {}


def now():
    return int(time.time())


def recent(stamp):
    """Both SQLite UTC and ISO wishlist timestamps are in use."""
    if not stamp:
        return False
    try:
        when = datetime.fromisoformat(stamp)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return 0 <= now() - when.timestamp() < DAY
    except (ValueError, TypeError):
        return False


def due_in_ms():
    attempts = db.rss_last_attempts()
    if not attempts:
        return None
    current = now()
    remaining = min(max(_retry_after.get(url, 0) - current,
                        t + DAY - current if t and t <= current + 300 else 0)
                    for url, t in attempts.items())
    return max(0, remaining * 1000)


class Listing(NamedTuple):
    identity: str
    slug: str
    link: str
    versions: dict
    hypervisor: bool
    name: str = ""  # Earlier cached rows only have a slug.


def _entries(xml):
    root = ET.fromstring(xml, parser=ET.XMLParser(target=_FeedTree()))
    if root.tag.split("}")[-1].lower() not in ("rss", "rdf"):
        raise ValueError("Expected an RSS document")
    for item in root.findall(".//{*}item"):
        title = " ".join(html.unescape(item.findtext("{*}title", "")).split())
        guid = item.findtext("{*}guid", "").strip()
        link = item.findtext("{*}link", "").strip()
        if not link and guid.startswith(("https://", "http://")):
            link = guid
        if not title:
            continue
        # Keep only the listing fields we use, never the entire XML document.
        name = _VERSION.split(_POST_NUMBER.sub("", title), maxsplit=1)[0].strip()
        slug = vc.slugify_game_name(name)
        if not slug:
            continue
        text = title
        if not _VERSION.search(title):
            desc = re.sub(r"<[^>]*>", " ", item.findtext("{*}description", "")[:1024])
            desc = html.unescape(desc).strip()
            text = title + " " + desc.splitlines()[0] if desc else title
        matches = vc.find_versions("<p>" + html.escape(text) + "</p>")
        versions = vc.highest_per_format(matches)
        yield Listing(guid or link or title, slug, link, versions, "HYPERVISOR" in title.upper(), name)


class Feed:
    """Index one snapshot for all titles and platforms using this URL."""

    def __init__(self, entries, checked_at=None):
        self.entries = entries
        self.checked_at = checked_at
        self.ids = set()
        self.by_slug = defaultdict(list)
        self.by_link = {}
        self.labels = {}
        for identity, slug, link, versions, hv, title in entries:
            self.ids.add(identity)
            self.labels.setdefault((link, slug), title)
            self.labels.setdefault(link, title)
            self.by_slug[slug].append((link, versions, hv))
            if link:
                self.by_link.setdefault(link, (versions, hv))

    def match(self, site, names, known=None):
        """Prefer the saved URL. Never replace a known path with a guessed one."""
        if known and known["source_url"] in self.by_link:
            versions, hv = self.by_link[known["source_url"]]
            self.reason = "Saved URL"
            self.title = self.labels.get(known["source_url"], "")
            return known["path"], versions, hv
        for name in names:
            for slug, _ in vc.slug_attempts(name):
                for link, versions, hv in self.by_slug.get(slug, ()):
                    path = _matching_path(site["base_url"], link, slug)
                    if path or (known and not link):
                        self.reason = "Title in feed"
                        self.title = self.labels.get((link, slug), name)
                        return known["path"] if known else path, versions, hv
        return None


class _FeedTree(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError("DTDs are not supported in tracker feeds")


def _site_path(base_url, link):
    """Only build requests under the configured base, including its path."""
    if not link or "\\" in link:
        return None
    try:
        base = urlsplit(base_url)
        page = urlsplit(urljoin(base_url.rstrip("/") + "/", link))
        if (page.scheme not in ("http", "https") or page.username is not None
                or page.port != base.port
                or request_pacing.host_of(page.geturl()) != request_pacing.host_of(base_url)):
            return None
        prefix = base.path.rstrip("/")
        if not page.path.startswith(prefix + "/"):
            return None
        path = page.path[len(prefix):]
        if (path.startswith("//") or (path == "/" and not page.query)
                or ".." in unquote(path).split("/")):
            return None
        return path + ("?" + page.query if page.query else "")
    except ValueError:
        return None


def _matching_path(base_url, link, slug):
    path = _site_path(base_url, link)
    if path and not vc._redirected_to_other_sequel("/" + slug, path):
        return path
    return None


def link_status(item, base_url):
    if not item.link:
        return "Missing"
    if not base_url:
        return "No base URL"
    return "Usable" if _matching_path(base_url, item.link, item.slug) else "Unmatched"


class FeedError(Exception):
    """A user-facing diagnostic. Keep private subscription URLs out of errors."""


def fetch(url):
    if vc.validate_url(url):
        raise FeedError("Enter an RSS URL starting with http:// or https://.")
    try:
        request_pacing.wait_turn(url)
        resp = SESSION.get(url, timeout=vc.TIMEOUT_SECONDS, stream=True,
                           headers={"Accept": "application/rss+xml, application/xml, */*;q=0.5"})
        if resp.status_code != 200:
            resp.close()
            raise FeedError(f"The feed returned HTTP {resp.status_code}. Check the URL and access.")
        feed = Feed(list(_entries(vc.read_response(resp))))
    except requests.Timeout as exc:
        raise FeedError("The feed took too long to respond.") from exc
    except requests.RequestException as exc:
        raise FeedError("Could not reach the feed. Check the URL and connection.") from exc
    except (ET.ParseError, ValueError, LookupError) as exc:
        raise FeedError("Expected valid RSS XML. Check that this is the feed URL, "
                        f"within the {vc.MAX_RESPONSE_BYTES // 1024**2} MB limit.") from exc
    if not feed.ids:
        raise FeedError("The feed contains no readable game titles.")
    return feed


# Unsaved previews stay in memory. Reuse a successful test if the user then
# saves the site and the scheduler starts immediately.
_previews = {}


def _identity(value):
    return "sha256:" + hashlib.sha256(value.encode()).hexdigest()


def overlaps(old, new):
    # Switching between shared and standalone mode must not simulate a feed gap.
    return (not old.isdisjoint(new) or any(_identity(x) in new for x in old)
            or any(_identity(x) in old for x in new))


def _share_listing(item):
    # Keep the feed address, opaque GUIDs, credentials and subscription tokens private.
    link = item.link
    try:
        parts = urlsplit(link)
        if parts.username is not None or parts.scheme not in ("", "https", "http"):
            link = ""
        else:
            query = parts.query if re.fullmatch(r"(?:p|page_id|id)=\d+", parts.query) else ""
            link = parts._replace(query=query, fragment="").geturl()
    except ValueError:
        link = ""
    return item._replace(identity=_identity(item.identity), link=link)


def _decode_shared(entries):
    if not isinstance(entries, list) or not entries:
        raise ValueError("Invalid feed")
    result = []
    for row in entries:
        item = Listing(*row)
        if (not all(isinstance(value, str) for value in (item.identity, item.slug, item.link, item.name))
                or not isinstance(item.hypervisor, bool) or not isinstance(item.versions, dict)
                or set(item.versions) - {"dotted", "plain", "date"}
                or any(v is not None and not isinstance(v, str) for v in item.versions.values())):
            raise ValueError("Invalid listing")
        result.append(item)
    return result


def sync_shared_feeds():
    """Adopt current local results on connect without spending a web request."""
    errors = 0
    with db.get_connection() as conn:
        urls = [row[0] for row in conn.execute("""
            SELECT DISTINCT rss_url FROM version_sites WHERE rss_url!='' AND auto_track_new_games=1
        """)]
    for url in urls:
        try:
            with _fetch_lock, network_cache.slot("feeds", url) as record:
                if record is None:
                    break
                current = now()
                if record.fresh(DAY, current):
                    db.note_shared_rss(url, record.stamp, record.data.get("success"), record.data.get("updated"))
                elif record.stamp is None:
                    refresh, cached, stamp = db.reserve_rss(url, current, DAY, preview=True)
                    if not refresh and cached:
                        _write_entries(record, _decode_shared(json.loads(cached)), stamp)
                        db.note_shared_rss(url, stamp, stamp, record.data["updated"])
                    elif not refresh:
                        record.write(dict(success=None, updated=None, digest=None), stamp)
        except (OSError, ValueError, TypeError, KeyError):
            errors += 1
            log.warning("Could not sync an RSS snapshot")
    return errors


def _write_entries(record, rows, stamp):
    entries = [_share_listing(item) for item in rows]
    digest = _identity(json.dumps(entries, sort_keys=True))
    prior = record.data or {}
    updated = prior.get("updated") if digest == prior.get("digest") else stamp
    record.write(dict(entries=entries, digest=digest, success=stamp, updated=updated), stamp)


def _shared_snapshot(record, url, preview):
    current = now()
    reused = record.fresh(DAY, current)
    if not reused:
        previous = record.data or {}
        # Publish the attempt before doing I/O. A timeout or even an interrupted
        # process cannot cause another computer to repeat today's poll.
        status = {k: previous.get(k) for k in ("success", "updated", "digest")}
        cached = None
        if record.stamp is None:
            # Connect an existing PC without repeating its standalone check.
            refresh, cached, stamp = db.reserve_rss(url, current, DAY, preview=True)
            if not refresh:
                reused, current = True, stamp
        record.write(status, current)
        try:
            if not reused or cached:
                rows = _decode_shared(json.loads(cached)) if cached else fetch(url).entries
                _write_entries(record, rows, current)
        finally:
            if not preview:
                db.note_shared_rss(url, current, record.data["success"], record.data["updated"])
    elif not preview:
        db.note_shared_rss(url, record.stamp, record.data.get("success"), record.data.get("updated"))
    if record.data.get("success") != record.stamp:
        raise FeedError("Today's shared feed check failed. The next scheduled check will retry.")
    return Feed(_decode_shared(record.data["entries"]), record.stamp), reused


def _snapshot(url, *, preview):
    with _fetch_lock:
        try:
            with network_cache.slot("feeds", url) as record:
                if record is not None:
                    _retry_after.pop(url, None)
                    return _shared_snapshot(record, url, preview)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            if not preview:
                _retry_after[url] = now() + 300
            raise FeedError("Shared feed unavailable. Check the shared library folder.") from exc
        current = now()
        previous = _previews.pop(url, None)
        if previous and 0 <= current - previous[0] < DAY:
            stamp, feed = previous
        else:
            stamp, feed = current, None
        # Another process may have checked this feed since it was previewed.
        # Compare its reservation with the current time, not the preview time.
        refresh, cached, stamp = db.reserve_rss(url, current, DAY, preview=preview, fetched_at=stamp)
        if not refresh:
            if not cached:
                raise FeedError("Today's feed check failed. The next scheduled check will retry.")
            try:
                return Feed([Listing(*row) for row in json.loads(cached)], stamp), True
            except (ValueError, TypeError) as exc:
                raise FeedError("Today's cached feed could not be read.") from exc
        reused = feed is not None
        if not reused:
            feed = fetch(url)
            feed.checked_at = stamp
        if preview:
            if len(_previews) >= 4:
                _previews.pop(next(iter(_previews)))
            _previews[url] = (stamp, feed)
        else:
            db.cache_rss(url, stamp, feed.entries)
        return feed, reused


def preview_feed(url):
    """Return (feed, cached) without changing the site, trackers or windows."""
    return _snapshot(url, preview=True)


def daily_feed(url):
    try:
        feed, cached = _snapshot(url, preview=False)
        feed.cached = cached
        return feed
    except FeedError as exc:
        log.warning("Tracker RSS: %s", exc)
        return None


class Batch:
    """Reuse one index even when the wishlist and library run concurrently."""

    def __init__(self):
        self._feeds = {}
        self._lock = threading.Lock()

    def get(self, url):
        with self._lock:
            if url not in self._feeds:
                self._feeds[url] = daily_feed(url)
            return self._feeds[url]

def save_match(tid, info):
    """Associate evidence only with the exact release and feed that produced it."""
    reason, title, *source = info
    with db.get_connection() as conn:
        row = conn.execute("""SELECT t.*,s.rss_url FROM version_trackers t
                              JOIN version_sites s ON s.id=t.site_id WHERE t.id=?""", (tid,)).fetchone()
        if not row:
            return
        release = release_key(row)
        stamp, observed, feed_url, expected = source or (now(), release, row["rss_url"], release)
        if release != expected or feed_url != row["rss_url"]:
            return
        conn.execute("""INSERT INTO rss_matches(tracker_id,reason,title,checked,release,observed,feed_url)
            VALUES (?,?,?,datetime(?,'unixepoch'),?,?,?)
            ON CONFLICT(tracker_id) DO UPDATE SET reason=excluded.reason,
            title=excluded.title,checked=excluded.checked,release=excluded.release,
            observed=excluded.observed,feed_url=excluded.feed_url""",
            (tid, reason, title, stamp, release, observed, feed_url))


def matches(gid):
    with db.get_connection() as conn:
        return conn.execute("""SELECT t.*,r.reason,r.title,r.checked,r.observed,r.dismissed,s.label
            FROM version_trackers t JOIN rss_matches r ON t.id=r.tracker_id
            JOIN version_sites s ON t.site_id=s.id WHERE t.game_id=? AND s.rss_url=r.feed_url
            AND s.rss_url!='' AND r.release =
              (COALESCE(t.dotted_version,'')||'|'||COALESCE(t.plain_version,'')||'|'||COALESCE(t.date_version,''))
            ORDER BY s.label""", (gid,)).fetchall()


def release_key(row):
    return "|".join(row[f + "_version"] or "" for f in ("dotted", "plain", "date"))


def dismiss(row):
    import db
    key = release_key(row)
    with db.get_connection() as conn:
        conn.execute("UPDATE rss_matches SET dismissed=? WHERE tracker_id=?",
                     (None if row["dismissed"] == key else key, row["id"]))
