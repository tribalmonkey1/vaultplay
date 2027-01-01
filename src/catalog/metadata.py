"""
metadata.py — SteamGridDB + IGDB metadata fetcher for VaultPlay

Uses a single SQLite connection per fetch session to avoid file descriptor
exhaustion. HTTP connections are limited via pool adapter.
"""


import os
import re
import logging
import datetime
from contextvars import ContextVar
import time
import hashlib
import tempfile
from storage import shared_library
from storage import network_cache
import resource
from pathlib import Path
from typing import Optional

import requests
import requests.adapters

import db

log = logging.getLogger(__name__)

# Raise file descriptor limit
try:
    _soft, _hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (min(_hard, 65536), _hard))
except Exception:
    pass

# Single shared HTTP session with strict pool limits
SESSION = requests.Session()
SESSION.headers["User-Agent"] = "VaultPlay/1.0"
# Cover art downloads run on up to 8 threads at once (LibraryView's thread
# pool); a smaller pool makes urllib3 discard connections ("Connection pool
# is full") and pay a new TLS handshake for each extra download.
_adapter = requests.adapters.HTTPAdapter(
    pool_connections=4, pool_maxsize=8, max_retries=1
)
SESSION.mount("https://", _adapter)
SESSION.mount("http://", _adapter)

SGDB_BASE = "https://www.steamgriddb.com/api/v2"
IGDB_BASE  = "https://api.igdb.com/v4"
_igdb_token_cache: dict = {}


# ── Tags — IGDB genre auto-import normalization ────────────────────────────
# Maps raw IGDB genre strings to canonical tag names. Unmapped genres are
# imported as-is (trimmed) — most IGDB genre names read fine as a tag
# on their own; only these are known to want a shorter/cleaner form.
GENRE_TAG_MAP = {
    "Role-playing (RPG)":              "RPG",
    "Hack and slash/Beat 'em up":      "beat-em-up",
    "Turn-based strategy (TBS)":       "turn-based-strategy",
    "Real Time Strategy (RTS)":        "RTS",
    "Point-and-click":                 "point-and-click",
    "Quiz/Trivia":                     "trivia",
    "Card & Board Game":               "card-game",
    "Visual Novel":                    "visual-novel",
}


def _normalize_genre_to_tag(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        return ""
    return GENRE_TAG_MAP.get(raw, raw)


def sync_tags_from_genres(game_id: int, genres: list):
    from db.tags import reconcile_tags
    with db.get_connection() as conn:
        reconcile_tags(conn, game_id, {"genres": genres})


# ── Cache dir ──────────────────────────────────────────────────────────────────

def _cache_dir(*, create=True) -> Path:
    env = os.environ.get("VAULTPLAY_CACHE_DIR")
    if env:
        path = Path(env)
    else:
        try:
            path = Path(db.get_setting("cache_path", "") or db.CONFIG_DIR / "cache")
        except Exception:
            log.debug("_cache_dir: ignored error", exc_info=True)
            path = db.CONFIG_DIR / "cache"
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def _cache_filename(url: str) -> str:
    ext = Path(url.split("?")[0]).suffix or ".jpg"
    return hashlib.md5(url.encode()).hexdigest() + ext


def _cache_path_for_url(url: str) -> Path:
    return _cache_dir() / _cache_filename(url)


# ── Unused cache cleanup ───────────────────────────────────────────────────────

_CACHE_NAME_RE = re.compile(r"^[0-9a-f]{32}\.[A-Za-z0-9]{1,5}$")   # our md5-named files
CACHE_PRUNE_MIN_AGE_HOURS = 24


def referenced_art_urls() -> Optional[set]:
    """Every image URL something still shows: library covers, heroes, logos
    and screenshots, and wishlist covers. None if that can't be known for
    sure (the wishlist file is unreachable or unreadable) — then nothing
    may be pruned."""
    import json
    urls = set()
    with db.get_connection() as conn:
        for r in conn.execute("SELECT cover_url, hero_url, logo_url, screenshots FROM metadata"):
            urls.update(u for u in (r["cover_url"], r["hero_url"], r["logo_url"]) if u)
            try:
                urls.update(u for u in json.loads(r["screenshots"] or "[]") if isinstance(u, str))
            except (ValueError, TypeError):
                pass
    try:
        from wishlist import wishlist_store
        status = wishlist_store.location_status()
        if status == "missing":
            return None                       # NAS-hosted wishlist offline
        if status == "ok":
            path = wishlist_store._wishlist_file()
            if path and path.exists():
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)       # raises → we don't know → skip
                for it in (data.get("items") or []):
                    if isinstance(it, dict) and it.get("cover_url"):
                        urls.add(it["cover_url"])
            urls.update(wishlist_store.removed_item_urls())   # still restorable
    except Exception:
        log.info("cache cleanup skipped: the wishlist couldn't be read", exc_info=True)
        return None
    return urls


def prune_unused_cache(min_age_hours: float = CACHE_PRUNE_MIN_AGE_HOURS) -> Optional[tuple]:
    """Delete cached images nothing uses any more (e.g. the old art of a game
    that was re-matched). Only VaultPlay's own md5-named files are touched,
    and only ones older than min_age_hours (an image a refresh just
    downloaded but hasn't saved yet stays). Returns (files, bytes) removed,
    or None if skipped."""
    import time as _time
    referenced = referenced_art_urls()
    if referenced is None:
        return None
    keep = {_cache_filename(u) for u in referenced}
    try:
        with db.get_connection() as conn:
            rows = conn.execute("SELECT url, local_path FROM art_cache").fetchall()
        keep.update(Path(r["local_path"]).name for r in rows if r["url"] in referenced)
        stale_rows = [r["url"] for r in rows if r["url"] not in referenced]
    except Exception:
        log.warning("cache cleanup: art_cache unreadable — skipped", exc_info=True)
        return None
    cutoff = _time.time() - min_age_hours * 3600
    files = size = 0
    for f in _cache_dir().iterdir():
        try:
            if (f.is_file() and _CACHE_NAME_RE.match(f.name) and f.name not in keep
                    and f.stat().st_mtime < cutoff):
                sz = f.stat().st_size
                f.unlink()
                files += 1
                size += sz
        except OSError:
            continue
    if stale_rows:
        with db.get_connection() as conn:
            conn.executemany("DELETE FROM art_cache WHERE url=?", [(u,) for u in stale_rows])
    log.info("Cache cleanup: removed %d unused image(s), %.1f MB", files, size / 1e6)
    return files, size


def maybe_prune_cache_weekly():
    """Background, at most once a week (called a while after start-up)."""
    from datetime import datetime, timedelta, timezone
    last = db.get_setting("cache_pruned_at", "")
    try:
        if last and datetime.now(timezone.utc) - datetime.fromisoformat(last) < timedelta(days=7):
            return
    except ValueError:
        pass
    if prune_unused_cache() is not None:
        db.set_setting("cache_pruned_at", datetime.now(timezone.utc).isoformat(timespec="seconds"))


# ── Art download ───────────────────────────────────────────────────────────────

def download_art(url: str, *, search_art=False) -> Optional[str]:
    """
    Resolve a local override, registered shared asset or local cached download.

    If `url` is actually an already-local absolute file path (e.g. one
    saved by Edit Metadata's "Upload" mode, or a manually-added
    screenshot copied in the same way), return it directly — no network
    fetch, nothing to cache, it's already sitting on disk. Without this,
    every call site that treats metadata.cover_url/hero_url/logo_url/
    screenshots entries as fetchable URLs (library tiles, game detail's
    hero/cover/screenshots) would hand a bare filesystem path to
    requests.get(), which raises an invalid-URL error that the broad
    except below swallows — the art would just silently never appear.
    """
    if not url or (search_art and not shared_library.steam_capsule(url)):
        return None
    try:
        p = Path(url)
        if p.is_absolute() and p.is_file():
            return str(p)
    except (OSError, ValueError):
        pass
    def download(path):
        resp = SESSION.get(url, timeout=15, stream=True)
        try:
            resp.raise_for_status()
            with path.open("wb") as f:
                for chunk in resp.iter_content(8192):
                    f.write(chunk)
            if not path.stat().st_size:
                raise ValueError("Empty image response")
        finally:
            resp.close()

    try:
        try:
            shared = shared_library.materialize(url, "images", download, search_art=search_art)
        except OSError:
            return db.get_cached_art(url, local_only=True)
        if shared:
            return shared
        cached = db.get_cached_art(url, local_only=True)
        if cached:
            return cached
        local_path = _cache_path_for_url(url)
        with tempfile.TemporaryDirectory(dir=local_path.parent) as tmp:
            stage = Path(tmp) / "image"
            download(stage)
            stage.replace(local_path)
        try:
            db.cache_art(url, str(local_path))
        except Exception:
            log.debug("art cache write failed for %s", url, exc_info=True)
        return str(local_path)
    except Exception as e:
        log.debug("download_art failed for %s: %s", url, e)
        return None


# ── SGDB ───────────────────────────────────────────────────────────────────────

def _sgdb_headers(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


def _sgdb_autocomplete(name: str, key: str) -> list:
    return network_cache.public("sgdb-search", name.casefold(), lambda: _sgdb_results(name, key) or None) or []


def _sgdb_results(name, key):
    try:
        resp = SESSION.get(
            f"{SGDB_BASE}/search/autocomplete/{requests.utils.quote(name)}",
            headers=_sgdb_headers(key), timeout=10
        )
        resp.raise_for_status()
        data = resp.json()
        resp.close()
        if data.get("success") and data.get("data"):
            return list(data["data"])
    except Exception as e:
        log.warning("SGDB search failed for '%s': %s", name, e)
    return []


def sgdb_game_by_steam(app_id: int, key: str) -> Optional[dict]:
    return network_cache.public("sgdb-steam", app_id, lambda: _request_sgdb_game(app_id, key))


def _request_sgdb_game(app_id, key):
    """The SteamGridDB game for a Steam App ID ({"id", "name", …}), or None."""
    try:
        resp = SESSION.get(f"{SGDB_BASE}/games/steam/{int(app_id)}",
                           headers=_sgdb_headers(key), timeout=10)
        if resp.status_code == 404:
            resp.close()
            return None
        resp.raise_for_status()
        data = resp.json()
        resp.close()
        if data.get("success") and isinstance(data.get("data"), dict) and data["data"].get("id"):
            return data["data"]
    except Exception as e:
        log.warning("SGDB lookup by Steam App ID %s failed: %s", app_id, e)
    return None


def _steam_id_by_search(search_name: str, alt_name: Optional[str] = None,
                        year: Optional[int] = None) -> Optional[int]:
    """Steam store search with the name and its plainer spellings (edition
    words / "Director's Cut" dropped) — every result judged against the FULL
    name (and the archive's name), never the plainer search term: "Assassin's
    Creed Black Flag Resynced" fits "Assassin's Creed" but not "Assassin's
    Creed - Directors Cut"."""
    judge = [n for n in (search_name, alt_name) if n]
    tried = set()
    for q in _steam_query_spellings(search_name) + ([alt_name] if alt_name else []):
        if not q or q.lower() in tried:
            continue
        tried.add(q.lower())
        sid = (steam_search_app_id(q, judge_by=judge, year=year) if year
               else steam_search_app_id(q, judge_by=judge))
        if sid:
            if q != search_name:
                log.info("Steam search: '%s' found as '%s'", search_name, q)
            return sid
    return None


def _possessives(text: str) -> str:
    """'Directors Cut' → "Director's Cut", "Baldurs Gate" → "Baldur's Gate":
    a word ending in s, followed by another word, gets its apostrophe back
    (Steam's search is literal about it). Words already with one, short
    words, and -ss/-us/-is endings are left alone."""
    words = text.split()
    out = []
    for i, w in enumerate(words):
        core = w.rstrip(":,")
        if (i + 1 < len(words) and len(core) >= 5 and core.lower().endswith("s")
                and not re.search(r"(ss|us|is|'s|\u2019s)$", core.lower()) and core.isalpha()):
            w = core[:-1] + "'s" + w[len(core):]
        out.append(w)
    return " ".join(out)


def _steam_query_spellings(name: str) -> list:
    """Spellings to try on Steam's (literal) store search, most exact first:
    as is; without " - " / ":"; with apostrophes restored; then the plainer
    name (edition / "Director's Cut" dropped). Results are always judged
    against the real name, so a spelling that's wrong only costs a search."""
    from catalog import gamematch
    plain = re.sub(r"\s*(?:\s-\s|\s\u2013\s|:)\s*", " ", name or "").strip()
    out = []
    for q in (name, plain, _possessives(plain)) + tuple(gamematch.search_name_variants(name)[1:2]):
        if q and q not in out:
            out.append(q)
    return out


def _sgdb_year(r) -> Optional[int]:
    """A SteamGridDB search result's release year (its release_date is a
    Unix timestamp), or None."""
    try:
        ts = r.get("release_date")
        if ts:
            return datetime.datetime.utcfromtimestamp(int(ts)).year
    except Exception:
        pass
    return None


def sgdb_search(name: str, key: str, year: Optional[int] = None) -> Optional[dict]:
    """The SteamGridDB game that best fits `name` (gamematch scoring), or
    None if nothing fits well enough. Searches the name as given, then
    without edition words and with '&' for 'and' (gamematch.
    search_name_variants) until a result matches exactly. `year` (from the
    folder name, "Dead Space (2008)") picks between results that fit the
    name equally well."""
    from catalog import gamematch
    seen, candidates = set(), []
    best, score = None, 0.0
    for q in gamematch.search_name_variants(name):
        for r in _sgdb_autocomplete(q, key):
            if r.get("id") not in seen:
                seen.add(r.get("id"))
                candidates.append(r)
        best, score = gamematch.best_title_match(name, candidates,
                                                 name=lambda r: r.get("name"),
                                                 year=year, year_of=_sgdb_year)
        if score >= 0.99 and not year:
            break                    # with a year, the plainer searches may hold the right release
    if best is None:
        # e.g. "1080 Avalanche": the site lists it as "1080° Avalanche" and
        # may not return it for "1080" — search the words, judge by the name
        for q in gamematch.fallback_queries(name):
            for r in _sgdb_autocomplete(q, key):
                if r.get("id") not in seen:
                    seen.add(r.get("id"))
                    candidates.append(r)
            best, score = gamematch.best_title_match(name, candidates,
                                                     name=lambda r: r.get("name"),
                                                     year=year, year_of=_sgdb_year)
            if best is not None:
                log.info("SGDB: '%s' found by searching '%s'", name, q)
    if best is None:
        log.info("SGDB: no good match for '%s' (best %.2f of %d results: %s)", name, score,
                 len(candidates), ", ".join(r.get("name", "?") for r in candidates[:5]))
    else:
        log.debug("SGDB: '%s' → '%s' (%.2f)", name, best.get("name"), score)
    return best


def _steam_app_year(item) -> Optional[int]:
    """A Steam search result's release year, from its store page (cached by
    steam_store, so the winner's page isn't fetched twice). Only asked for
    results that tie on the name."""
    try:
        from catalog import steam_store
        det = steam_store.get_app_details(int(item["id"])) or {}
        m = re.search(r"(19|20)\d\d", (det.get("release_date") or {}).get("date") or "")
        return int(m.group(0)) if m else None
    except Exception:
        return None


def _steam_search_items(title: str) -> list[dict]:
    """Cache candidates, never the winner. Year and edition scoring are per game."""
    from catalog import steam_store
    term = " ".join(title.split())
    if not term:
        return []

    def fetch():
        resp = SESSION.get("https://store.steampowered.com/api/storesearch/",
                           params={"term": term, "cc": "US", "l": "en"}, timeout=10)
        try:
            resp.raise_for_status()
            rows = resp.json()["items"]
        finally:
            resp.close()
        items = []
        for item in rows:
            try:
                app_id = int(item["id"])
                if not 0 < app_id < 2**32 or not isinstance(item.get("name"), str):
                    continue
                # Package and bundle IDs are not Steam App IDs.
                if str(item.get("type") or "app").lower() not in ("app", "game"):
                    continue
                items.append({"id": app_id, "name": item["name"],
                              "tiny_image": shared_library.steam_capsule(item.get("tiny_image"))})
            except (TypeError, KeyError, ValueError):
                continue
        return items

    return steam_store.shared_query(("search", term.casefold()),
                                    lambda: network_cache.public("steam-search", term.casefold(), fetch))


# Automatic lookups can run on several workers at once. Keep uncertainty
# scoped to the current fetch, never to a global list of Steam IDs.
_ambiguous_steam_id = ContextVar("ambiguous_steam_id", default=None)


def steam_search_app_id(game_title: str, also: Optional[str] = None,
                        judge_by: Optional[list] = None,
                        year: Optional[int] = None) -> Optional[int]:
    """
    Search Steam's store search API to find the Steam App ID for a game.
    No API key required. Returns the App ID integer, or None if no result
    fits well enough.

    Uses: store.steampowered.com/api/storesearch/?term={name}&cc=US&l=en
    Each result is scored against `game_title` (and `also`, e.g. the cleaned
    folder name) with gamematch.best_title_match; the best one wins.
    `year` (from the folder name) picks between results with the same name —
    Steam lists the 2008 Dead Space and the 2023 remake both as "Dead Space".
    """
    try:
        items = _steam_search_items(game_title)
        if not items:
            log.info("Steam search: no results at all for '%s'", game_title)
            return None
        from catalog import gamematch
        # judge_by: when game_title is only a plainer search term ("Assassin's
        # Creed" for "… - Directors Cut"), results are judged against the real
        # name(s) instead — never against the shortened term, which every
        # longer title of the series would fit
        best, score = gamematch.best_title_match(judge_by or [game_title, also], items,
                                                 name=lambda i: i.get("name"),
                                                 year=year, year_of=_steam_app_year)
        if best is None:
            log.info("Steam search: no good match for '%s' (best %.2f: %s)", game_title,
                     score, ", ".join(i.get("name", "?") for i in items[:5]))
            return None
        if not year:
            key = gamematch.group_key(best["name"], keep_editions=True)
            if any(r["id"] != best["id"] and gamematch.group_key(r["name"], keep_editions=True) == key
                   for r in items):
                _ambiguous_steam_id.set(int(best["id"]))
        _LAST_STEAM_NAME[int(best["id"])] = best.get("name") or ""
        return int(best["id"])
    except Exception as e:
        log.debug("Steam store search failed for '%s': %s", game_title, e)
    return None


# Steam's own name for App IDs found by steam_search_app_id (e.g. 15100 →
# "Assassin's Creed™: Director's Cut Edition"), used as the title when a game
# was found through Steam — SteamGridDB files some under a plainer name.
_LAST_STEAM_NAME: dict = {}


def _clean_store_name(name: str) -> str:
    """Steam's name without trademark marks: "Assassin's Creed™: Director's
    Cut Edition" → "Assassin's Creed: Director's Cut Edition"."""
    return re.sub(r"\s+", " ", re.sub(r"[\u2122\u00ae\u00a9]", "", name or "")).strip()


def steam_result_context(app_id):
    from catalog import steam_store
    fields = steam_store.extract_fields(steam_store.get_app_details(app_id) or {})
    return " · ".join(v for v in (fields.get("release_date"), fields.get("developer")) if v)


def steam_search_results(game_title: str, limit: int = 20, *, broaden=False, strict=False,
                         live=False, enrich=True, cancelled=None) -> list[dict]:
    """
    Search Steam's store search API and return the raw result rows, for
    Edit Metadata's "Pick from Steam" picker — as opposed to
    steam_search_app_id() above, which only returns the first match's
    App ID for the automated metadata-fetch flow. No API key required.

    Include the matching query and optional context for duplicate names.
    Strict mode distinguishes an unavailable search from an empty one.
    While typing, limit suggestions to the literal query.
    """
    try:
        from catalog import gamematch
        words = re.findall(r"[\w’']+", game_title)
        main = [w for w in words if w.casefold() not in {
            "a", "the", "of", "edition", "hd", "complete", "collection", "definitive", "remastered", "game"}]
        terms = _steam_query_spellings(game_title) + [" ".join(main), " ".join(main[:4]), " ".join(main[:1])]
        found, tried = {}, set()
        for term in ([game_title] if live else terms):
            if cancelled and cancelled():
                return []
            if not term.strip() or term.casefold() in tried:
                continue
            tried.add(term.casefold())
            for row in _steam_search_items(term):
                found.setdefault(row["id"], dict(row, query=term))
            if found and (not broaden or len(found) >= limit):
                break
        rows = list(found.values())
        query_key = gamematch.group_key(game_title, keep_editions=True)
        def rank(row):
            name = row["name"]
            key = gamematch.group_key(name, keep_editions=True)
            addon = bool(re.search(r"\s[-|–—]\s", name) and not re.search(r"\s[-|–—]\s", game_title))
            return (not gamematch.unexpected_extra(game_title, name),
                    key == query_key, key.startswith(query_key + " ") and not addon,
                    gamematch.title_match_score(game_title, name))
        rows.sort(key=rank, reverse=True)
        rows = rows[:limit]
        # Only ambiguous names warrant extra store lookups. This runs in the
        # picker worker and shares the normal appdetails cache with the fetch.
        keys = [gamematch.group_key(row["name"], keep_editions=True) for row in rows]
        duplicates = [row for row, key in zip(rows, keys) if keys.count(key) > 1]
        for row in duplicates[:4]:
            if cancelled and cancelled():
                return []
            if enrich:
                row["context"] = steam_result_context(row["id"])
            else:
                row["needs_context"] = True
        return rows
    except Exception as e:
        if strict:
            raise
        log.debug("Steam store search (results) failed for '%s': %s", game_title, e)
    return []


def sgdb_get_art(sgdb_id: int, key: str, style_pref: str = "alternate") -> dict:
    """One cover/hero/logo for a SteamGridDB game id."""
    return _sgdb_art(f"game/{sgdb_id}", key, style_pref)


def sgdb_get_art_by_steam(steam_app_id: int, key: str, style_pref: str = "alternate") -> dict:
    """One cover/hero/logo for the SGDB game linked to a Steam app — SGDB can
    hold duplicate entries for a game, and the one a name search finds may
    have no art."""
    return _sgdb_art(f"steam/{steam_app_id}", key, style_pref)


def _sgdb_images(endpoint, path, key):
    """Share provider choices across styles and pickers. Keep the user's selection local."""
    params = {"dimensions": "600x900"} if endpoint == "grids" else {}

    def request():
        response = SESSION.get(f"{SGDB_BASE}/{endpoint}/{path}", headers=_sgdb_headers(key),
                               params=params, timeout=10)
        try:
            response.raise_for_status()
            data = response.json()
        finally:
            response.close()
        if data.get("success") and isinstance(data.get("data"), list):
            return [{field: item.get(field) for field in ("id", "url", "thumb", "style", "width", "height")}
                    for item in data["data"] if isinstance(item, dict) and item.get("url")]
        return None

    try:
        return network_cache.public("sgdb-images", [endpoint, path, params], request, 7 * network_cache.DAY) or []
    except Exception as exc:
        from catalog.refresh_report import note
        note("Rate limited" if getattr(getattr(exc, "response", None), "status_code", None) == 429
             else "Unavailable")
        log.warning("SGDB %s fetch failed for %s: %s", endpoint, path, exc)
        return []


def _sgdb_art(path: str, key: str, style_pref: str) -> dict:
    art = {}
    for kind, endpoint in ART_ENDPOINT_BY_KIND.items():
        choices = _sgdb_images(endpoint, path, key)
        preferred = next((i for i in choices if style_pref in (i.get("style") or "")), None)
        chosen = preferred or (choices[0] if choices else {})
        art[kind + "_url"] = chosen.get("url")
    return art


def _art_via_steam(metadata: dict, sgdb_key: str, style_pref: str,
                   force_steam_app_id=None) -> None:
    """Fill cover/hero/logo still missing from the SGDB game linked to the
    Steam App ID — the same fallback the art picker's Browse uses. SGDB can
    have a duplicate, art-less entry under the same name (Deathbound), and
    the name search may land on that one."""
    sid = force_steam_app_id or metadata.get("steam_app_id")
    missing = [k for k in ("cover_url", "hero_url", "logo_url") if not metadata.get(k)]
    if not (sgdb_key and sid and missing):
        return
    art = sgdb_get_art_by_steam(sid, sgdb_key, style_pref)
    filled = [k for k in missing if art.get(k)]
    for k in filled:
        metadata[k] = art[k]
    if filled:
        log.info("SGDB: %s for '%s' found by Steam App ID %s (none under SGDB id %s)",
                 ", ".join(k.replace("_url", "") for k in filled),
                 metadata.get("title"), sid, metadata.get("sgdb_id"))


# Art endpoint per kind — used by sgdb_get_art_options() below, for the
# Manual Cover Art Picker's browse grid (ui/catalog/cover_art_picker_dialog.py).
ART_ENDPOINT_BY_KIND = {
    "cover": "grids",
    "hero":  "heroes",
    "logo":  "logos",
}


def sgdb_get_art_options(kind: str, key: str,
                          sgdb_id: Optional[int] = None,
                          steam_app_id: Optional[int] = None,
                          search_name: Optional[str] = None) -> dict:
    """
    Fetch every available SGDB image of one kind (cover/hero/logo) for a
    game, for the Manual Cover Art Picker's browse grid.

    Unlike sgdb_get_art() above — which picks ONE best-guess image per art
    type for the automated metadata fetch (fetch_metadata_for_game) — this
    returns the FULL result list so the picker dialog can show a browsable
    grid instead of silently choosing for the user.

    Resolution order — first one that resolves an id wins, the rest are
    never tried:
        1. sgdb_id       — exact match via /{endpoint}/game/{id}
        2. steam_app_id  — SGDB's Steam-platform lookup via
                            /{endpoint}/steam/{steam_app_id}, no search needed
        3. search_name   — autocomplete search (sgdb_search), first hit's id

    Returns:
        {
            "images": [
                {"id", "url", "thumb", "style", "width", "height"}, ...
            ],
            "resolved_sgdb_id": int | None,
            "source": str,   # human-readable, e.g. "SteamGridDB ID",
                              # "Steam App ID", "search: “Hollow Knight”"
        }

    Never raises — returns {"images": [], "resolved_sgdb_id": None,
    "source": "..."} on any failure or if `kind` is invalid, same
    never-raise contract as the rest of this module's SGDB helpers.
    """
    endpoint = ART_ENDPOINT_BY_KIND.get(kind)
    if not endpoint:
        return {"images": [], "resolved_sgdb_id": None, "source": "invalid kind"}

    images = None
    resolved_id = sgdb_id
    source = ""

    if resolved_id:
        images = _sgdb_images(endpoint, f"game/{resolved_id}", key)
        source = "SteamGridDB ID"

    if not images and steam_app_id:
        images = _sgdb_images(endpoint, f"steam/{steam_app_id}", key)
        if images:
            source = "Steam App ID"

    if not images and search_name:
        match = sgdb_search(search_name, key)
        if match:
            resolved_id = match["id"]
            images = _sgdb_images(endpoint, f"game/{resolved_id}", key)
            source = f"search: \u201c{search_name}\u201d"

    if not images:
        return {"images": [], "resolved_sgdb_id": resolved_id,
                "source": source or "no match"}

    results = []
    for item in images:
        results.append({
            "id":     item.get("id"),
            "url":    item.get("url"),
            "thumb":  item.get("thumb") or item.get("url"),
            "style":  item.get("style") or "",
            "width":  item.get("width") or 0,
            "height": item.get("height") or 0,
        })
    return {"images": results, "resolved_sgdb_id": resolved_id, "source": source}


# ── IGDB ───────────────────────────────────────────────────────────────────────

def _igdb_token(client_id: str, client_secret: str) -> Optional[str]:
    global _igdb_token_cache
    if _igdb_token_cache.get("expires_at", 0) > time.time():
        return _igdb_token_cache.get("token")
    try:
        resp = requests.post(
            "https://id.twitch.tv/oauth2/token",
            params={"client_id": client_id, "client_secret": client_secret,
                    "grant_type": "client_credentials"}, timeout=10
        )
        resp.raise_for_status()
        j = resp.json()
        resp.close()
        _igdb_token_cache = {
            "token": j["access_token"],
            "expires_at": time.time() + j["expires_in"] - 60,
        }
        return j["access_token"]
    except Exception as e:
        log.warning("IGDB auth failed: %s", e)
    return None


def _igdb_query(name: str, headers: dict, platform_id: Optional[int]) -> list:
    safe = (name or "").replace("\\", " ").replace('"', " ")
    where = f"where platforms = ({platform_id}); " if platform_id else ""
    query = (
        f'search "{safe}"; '
        f'fields name,summary,first_release_date,involved_companies.company.name,'
        f'involved_companies.developer,involved_companies.publisher,'
        f'genres.name,screenshots.url,external_games.uid,external_games.category,cover.url,'
        f'themes.name,game_modes.name,keywords.name,player_perspectives.name,game_engines.name,'
        f'franchises.name,aggregated_rating,aggregated_rating_count; '
        f'{where}limit 5;'
    )
    resp = SESSION.post(f"{IGDB_BASE}/games", headers=headers,
                        data=query, timeout=15)
    resp.raise_for_status()
    results = resp.json()
    resp.close()
    return results or []


def igdb_search(name: str, client_id: str, client_secret: str,
                platform_id: Optional[int] = None, year: Optional[int] = None) -> Optional[dict]:
    """
    platform_id: IGDB platform id (see gamematch.igdb_platform_id()) — when
    given, the search is restricted to that platform first (so a PS2 game
    doesn't match its PC port or a different release), falling back to an
    unfiltered search if that finds nothing, so a wrong/unknown platform id
    can never make a game that used to match stop matching.
    Among up to 5 results the best-fitting title wins (gamematch scoring);
    if none fits well enough, no IGDB data is used.
    """
    def query(term, platform):
        def request():
            token = _igdb_token(client_id, client_secret)
            if not token:
                return None
            headers = {"Client-ID": client_id, "Authorization": f"Bearer {token}",
                       "Content-Type": "text/plain"}
            return _igdb_query(term, headers, platform)
        return network_cache.public("igdb-v2", [term.casefold(), platform], request, 7*network_cache.DAY)

    try:
        from catalog import gamematch

        def igdb_year(r):
            ts = r.get("first_release_date")
            return datetime.datetime.utcfromtimestamp(ts).year if ts else None

        def pick(results):
            return gamematch.best_title_match(name, results or [],
                                              name=lambda r: r.get("name"),
                                              year=year, year_of=igdb_year)[0]
        game = pick(query(name, platform_id)) if platform_id else None
        if game is None:
            game = pick(query(name, None))
        for q in (gamematch.fallback_queries(name) if game is None else []):
            game = pick(query(q, platform_id)) if platform_id else None
            if game is None:
                game = pick(query(q, None))
            if game is not None:
                log.info("IGDB: '%s' found by searching '%s'", name, q)
        if game is None:
            log.info("IGDB: no good match for '%s'", name)
            return None
        def credits(role):
            return ", ".join(dict.fromkeys(ic["company"]["name"] for ic in game.get("involved_companies", [])
                if ic.get(role) and ic.get("company", {}).get("name"))) or None
        developer, publisher = credits("developer"), credits("publisher")
        facts = {label: [item["name"] for item in game.get(key, []) if item.get("name")]
                 for label, key in (("Themes", "themes"), ("Modes", "game_modes"), ("Keywords", "keywords"),
                    ("Perspectives", "player_perspectives"), ("Engines", "game_engines"), ("Franchises", "franchises"))}
        if game.get("aggregated_rating"):
            facts["IGDB rating"] = f"{game['aggregated_rating']:.1f}/100 ({game.get('aggregated_rating_count', 0)})"
        cover = game.get("cover", {}).get("url", "").replace("t_thumb", "t_cover_big")
        if cover.startswith("//"):
            cover = "https:" + cover
        release_date = None
        if game.get("first_release_date"):
            release_date = datetime.datetime.utcfromtimestamp(
                game["first_release_date"]
            ).strftime("%B %d, %Y")
        screenshots = []
        for ss in game.get("screenshots", [])[:6]:
            url = ss.get("url", "")
            if url.startswith("//"):
                url = "https:" + url
            url = url.replace("t_thumb", "t_screenshot_big")
            screenshots.append(url)

        # Extract Steam App ID from external_games (category 1 = Steam)
        steam_app_id = None
        for eg in game.get("external_games", []):
            if eg.get("category") == 1:
                try:
                    steam_app_id = int(eg["uid"])
                except (KeyError, TypeError, ValueError):
                    pass
                break

        return {
            "igdb_id":      game.get("id"),
            "title":        game.get("name"),
            "description":  game.get("summary"),
            "developer":    developer,
            "publisher":    publisher,
            "store_features": facts,
            "cover_url": cover or None,
            "release_date": release_date,
            "genres":       [g["name"] for g in game.get("genres", [])],
            "screenshots":  screenshots,
            "steam_app_id": steam_app_id,   # None if not on Steam
        }
    except Exception as e:
        log.warning("IGDB search failed for '%s': %s", name, e)
    return None


# ── ProtonDB ───────────────────────────────────────────────────────────────────

from launch import protondb as protondb_mod


# ── Main fetch function ────────────────────────────────────────────────────────

def fetch_metadata_for_game(game_id: int, sgdb_key: str, igdb_id_key: str,
                             igdb_secret: str, style_pref: str,
                             force_steam_app_id: Optional[int] = None, *,
                             fetch_protondb: bool = True, rematch=False, preview=False,
                             cancelled=None, progress=None) -> bool:
    """
    Fetch metadata for one game. All API keys passed in (read once by caller).

    force_steam_app_id: when given, skips the title-based Steam-search
    auto-discovery step and pins metadata["steam_app_id"] to this value
    instead. Edit Metadata uses that ID for artwork and rejects details
    tied to a different Steam page. Automatic discovery can also verify a
    steam_appid.txt hint against the folder title and release year.

    Pipeline: SGDB (art, Steam ID) → IGDB (details) → Steam store and RAWG
    (fill gaps only) → save → tags → ProtonDB → trailer and media gallery.

    Returns True if metadata was saved.
    """
    from catalog.refresh_report import note
    from library.scanner import clean_folder_name
    try:
        game = db.get_game(game_id)
    except Exception as e:
        log.error("DB error loading game %d: %s", game_id, e)
        return False

    if not game:
        return False

    search_name = clean_folder_name(game["folder_name"])
    if not search_name:
        search_name = game["display_name"] or game["folder_name"]
    category = game["category"] if "category" in game.keys() else None
    alt_name = _archive_search_name(game, search_name)
    _ambiguous_steam_id.set(None)
    year = _name_year_hint(game)          # "Dead Space (2008)" → 2008

    old = game if game["metadata_game_id"] is not None else None
    original = dict(game)
    if (original.get("user_edited") and original.get("locked_fields") is None
            and not force_steam_app_id and not rematch):
        note("Protected")
        # A manual edit owns the match and its artwork. Only fill blank store fields.
        sid = original.get("steam_app_id")
        if sid and db.get_setting("steam_store_auto_fill", "true") == "true":
            return bool(fill_missing_from_steam(game_id, sid))
        return False
    metadata: dict = {}
    # An ordinary refresh uses the existing association. A deliberate
    # re-match can use a new local hint or search for a different product.
    previous_id = original.get("steam_app_id") if not rematch else None
    linked_id = force_steam_app_id or previous_id or _local_steam_id(original, search_name, year)
    from emulation import platforms
    from catalog import store_extras
    pc = platforms.is_pc(original.get("platform_type"))
    if (not linked_id and not sgdb_key and pc
            and db.get_setting("steam_store_auto_fill", "true") == "true"):
        linked_id = _steam_id_by_search(search_name, alt_name, year)
    if linked_id:
        metadata["steam_app_id"] = linked_id
    if force_steam_app_id:
        from catalog import steam_store
        page = steam_store.get_app_details(force_steam_app_id) or {}
        if page.get("type", "game") != "game" or str(page.get("steam_appid", force_steam_app_id)) != str(force_steam_app_id):
            return False
        if page.get("name"):
            search_name = _clean_store_name(page["name"])
            metadata["title"] = search_name
            metadata["_steam_verified"] = True
            alt_name = None
            from catalog import gamematch
            year = gamematch.name_year((page.get("release_date") or {}).get("date", ""))
    if cancelled and cancelled():
        return False
    if progress:
        progress("Artwork")
    if sgdb_key:
        _meta_from_sgdb(metadata, search_name, sgdb_key, style_pref, linked_id, alt_name, year)
    if cancelled and cancelled():
        return False
    if progress:
        progress("IGDB")
    if igdb_id_key and igdb_secret:
        _meta_from_igdb(metadata, metadata.get("title", search_name) if linked_id else search_name,
                        category, igdb_id_key, igdb_secret, linked_id, alt_name, year)
    if cancelled and cancelled():
        return False
    _art_via_steam(metadata, sgdb_key, style_pref, linked_id)
    if progress:
        progress("Store details")
    if force_steam_app_id:
        metadata["_steam_page"] = page
    _meta_fill_gaps(metadata, search_name, category, linked_id)
    metadata.pop("_steam_page", None)

    if cancelled and cancelled():
        note("Cancelled")
        return False
    if pc:
        prior_gog = original.get("gog_product_id")
        switching = (rematch or force_steam_app_id) and (
            not original.get("steam_app_id") or original["steam_app_id"] != metadata.get("steam_app_id"))
        if switching and prior_gog:
            if metadata.get("title") and store_extras.compatible_gog(
                    prior_gog, metadata["title"], metadata.get("release_date")):
                metadata["gog_product_id"] = prior_gog
        else:
            store_extras.fill_gog(metadata, original, search_name)
        if metadata.get("title") and db.get_setting("opencritic_enabled", "false") == "true":
            score = store_extras.critic_score(metadata["title"], metadata.get("steam_app_id"), metadata.setdefault("store_features", {}))
            if score:
                metadata.setdefault("store_features", {})["OpenCritic"] = score
    # Capture only provider values before filling gaps from the personal row.
    public = dict(metadata)
    if old and not rematch and not force_steam_app_id:
        if not metadata or (old["steam_app_id"] and not metadata.get("steam_app_id")):
            return False
        # A temporary provider miss must not invalidate an existing match.
        if previous_id:
            if not any(v for k, v in metadata.items() if k != "steam_app_id"):
                return False
            for field in ("title", "description", "developer", "publisher", "ip_holder", "release_date",
                          "genres", "screenshots"):
                if original.get(field) and not metadata.get(field):
                    metadata[field] = original[field]
        for field in ("sgdb_id", "igdb_id"):
            if old[field] and not metadata.get(field) and old["steam_app_id"] == metadata.get("steam_app_id"):
                metadata[field] = old[field]
    if not metadata.get("cover_url") and isinstance(metadata.get("screenshots"), list) and metadata["screenshots"]:
        metadata["cover_url"] = metadata["screenshots"][0]
    if not metadata or (cancelled and cancelled()):
        return False
    if force_steam_app_id:
        # An ID by itself is not proof that this product exists.
        if not metadata.get("title") or not (metadata.get("_steam_verified") or metadata.get("sgdb_id")):
            return False
        metadata["steam_app_id"] = force_steam_app_id
    if rematch and not metadata.get("title"):
        return False
    if force_steam_app_id and metadata.get("_steam_verified") and page.get("name"):
        metadata["title"] = search_name
    if not metadata.get("title"):
        metadata["title"] = search_name
    changed = _match_changed(old, metadata, sgdb_key)
    if pc and switching and prior_gog and metadata.get("gog_product_id") != prior_gog:
        changed = True
    store_extras.merge(metadata, original.get("store_features") if not changed else None)
    from db.games import locks
    protected = locks(original)
    if (rematch or (force_steam_app_id and changed)) and original.get("locked_fields") is None:
        # Legacy edits have no per-field attribution. Keep personal art.
        protected = {k for k in protected if k.endswith("_url") and
                     (original.get(k) or "").startswith(("/", "file:"))}
    if not changed and old:
        for k in ("title", "description", "developer", "publisher", "release_date", "genres", "screenshots",
                  "sgdb_id", "igdb_id", "gog_product_id"):
            if not metadata.get(k) and original.get(k):
                metadata[k] = original[k]
    for k in protected:
        metadata[k] = original.get(k)
    if force_steam_app_id or rematch or not previous_id:
        ambiguous = _ambiguous_steam_id.get()
        if original.get("review_steam_id") or (ambiguous and ambiguous == metadata.get("steam_app_id")):
            metadata["_review_steam_id"] = None if force_steam_app_id else ambiguous
    candidate = (game_id, metadata, original, changed, search_name, protected, public)
    if preview:
        return candidate
    if progress:
        progress("Saving")
    import json
    def differs(key, value):
        prior = original.get(key)
        if isinstance(value, (list,dict)) and isinstance(prior, str):
            try:
                prior = json.loads(prior)
            except ValueError:
                return True
        return prior != value
    changed_fields = any(differs(k, v) for k, v in metadata.items() if not k.startswith("_"))
    ok = apply_candidate(candidate, fetch_protondb)
    if not ok:
        note("Failed")
    else:
        note("Updated" if changed or changed_fields else "Unchanged")
    return ok


def apply_candidate(candidate, fetch_protondb=True):
    game_id, metadata, original, changed, search_name, protected, public = candidate
    from db.games import pending_auto
    pending = {key for key in pending_auto(original) if not changed and not public.get(key)}
    saved = _save_fetched_metadata(game_id, metadata, original, changed, search_name, protected, pending)
    if saved is None:
        return False
    _, screenshots_for_gallery = saved
    steam_app_id = metadata.get("steam_app_id")
    if fetch_protondb:
        _fetch_protondb_if_auto(game_id, steam_app_id)
    _detect_trailer_and_gallery(game_id, steam_app_id, metadata, search_name,
                                screenshots_for_gallery)
    if protected or pending or original.get("trailer_manual_override"):
        shared_library.publish_provider_values(game_id, public)
    else:
        shared_library.publish(game_id)
    return True


# ── fetch_metadata_for_game() steps ───────────────────────────────────────────

def _local_steam_id(game, search_name, year):
    """Treat an adjacent App ID as a hint. Never trust a generic placeholder or a conflicting title."""
    from catalog import gamematch
    from emulation import platforms
    from catalog import steam_store
    if not platforms.is_pc(game.get("platform_type")) or db.get_setting("steam_store_auto_fill", "true") != "true":
        return None
    roots = [game.get("nas_path"), game.get("install_path")]
    if game.get("exe_path"):
        roots.append(Path(game["exe_path"]).parent)
    candidates = set()
    for root in set(roots):
        if not root or not Path(root).is_absolute():
            continue
        path = Path(root) / "steam_appid.txt"
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 32:
                continue
            with path.open("rb") as stream:
                raw = stream.read(33).strip()
            if re.fullmatch(rb"[0-9]{1,10}", raw) and 0 < int(raw) < 2**32 and int(raw) != 480:
                candidates.add(int(raw))
        except OSError:
            continue
    if len(candidates) != 1:
        return None
    app_id = candidates.pop()
    details = steam_store.get_app_details(app_id) or {}
    title = details.get("name")
    if (details.get("type", "game") != "game" or not isinstance(title, str)
            or details.get("steam_appid", app_id) != app_id
            or gamematch.unexpected_extra(search_name, title)
            or gamematch.title_match_score(search_name, title) < gamematch.MATCH_THRESHOLD
            or gamematch.year_conflict(year, (details.get("release_date") or {}).get("date"), title)):
        return None
    _LAST_STEAM_NAME[app_id] = title
    return app_id


def _name_year_hint(game) -> Optional[int]:
    """A release year written in the folder or main archive name ("Dead
    Space (2008)") — picks between same-named games (the 2008 original vs
    the 2023 remake)."""
    from catalog import gamematch
    for key in ("folder_name", "archive_name"):
        try:
            y = gamematch.name_year(game[key] or "")
        except (KeyError, IndexError):
            y = None
        if y:
            return y
    return None


def _archive_search_name(game, search_name: str) -> Optional[str]:
    """The game's main archive name, cleaned like a folder name, as a second
    name to search when the folder name finds nothing — e.g. a typo in the
    folder ("Ys IX Monstrum Pox") but not in the archive
    ("game-ys.ix.monstrum.nox-(56082).rar"). Only when it's a different but
    close name (shares most of the words), so a generic "data.rar" can never
    pull in an unrelated game."""
    from library.scanner import clean_folder_name
    from catalog import gamematch
    try:
        archive = game["archive_name"] or ""
    except (KeyError, IndexError):
        return None
    stem = re.sub(r"\.[A-Za-z0-9]{1,4}$", "", archive)         # .rar / .7z / .zip
    stem = re.sub(r"\.part\d+$", "", stem, flags=re.I)         # multi-part sets
    alt = clean_folder_name(stem) if stem else ""
    if not alt or gamematch.search_keys(alt) == gamematch.search_keys(search_name):
        return None
    if gamematch.title_match_score(search_name, alt) < 0.5:
        return None
    return alt


def _meta_from_sgdb(metadata: dict, search_name: str, sgdb_key: str,
                    style_pref: str, force_steam_app_id, alt_name: Optional[str] = None,
                    year: Optional[int] = None):
    """SteamGridDB: id, name, art; plus the Steam App ID via Steam's store
    search (SGDB's API doesn't expose it). alt_name (the archive's name) is
    searched only if search_name finds nothing."""
    if force_steam_app_id:
        match = sgdb_game_by_steam(force_steam_app_id, sgdb_key)
    else:
        match = sgdb_search(search_name, sgdb_key, year) if year else sgdb_search(search_name, sgdb_key)
    if not match and not force_steam_app_id and alt_name:
        match = sgdb_search(alt_name, sgdb_key, year) if year else sgdb_search(alt_name, sgdb_key)
        if match:
            log.info("SGDB: '%s' found by its archive name '%s'", search_name, alt_name)
    via_steam = force_steam_app_id
    if not match and not force_steam_app_id:
        # SGDB's search didn't return it under this name (e.g. "Assassin's
        # Creed - Directors Cut" is "…™: Director's Cut Edition" there).
        # Steam's store search is more forgiving; SGDB can then look the game
        # up by its Steam App ID. A pinned App ID is used directly.
        via_steam = (_steam_id_by_search(search_name, alt_name, year) if year
                                           else _steam_id_by_search(search_name, alt_name))
        if via_steam:
            match = sgdb_game_by_steam(via_steam, sgdb_key)
            if match:
                log.info("SGDB: '%s' found through Steam App ID %d ('%s')",
                         search_name, via_steam, match.get("name"))
            metadata["steam_app_id"] = via_steam   # Steam store data still fills in
    if not match:
        log.info("No SGDB match for '%s'", search_name)
        return
    sgdb_id = match["id"]
    metadata["sgdb_id"] = sgdb_id
    if not metadata.get("title"):
        # found through Steam: Steam's name says exactly which release it is
        # (SGDB files app 15100 under plain "Assassin's Creed")
        steam_name = _clean_store_name(_LAST_STEAM_NAME.get(via_steam, "")) if via_steam else ""
        metadata["title"] = steam_name or match.get("name", search_name)
    metadata.update(sgdb_get_art(sgdb_id, sgdb_key, style_pref))

    if force_steam_app_id or via_steam:
        return      # pinned by the user, or already found above
    game_name = match.get("name", search_name)
    year = year or _sgdb_year(match)
    steam_id = (steam_search_app_id(game_name, also=search_name, year=year) if year
                else steam_search_app_id(game_name, also=search_name))
    if steam_id:
        metadata["steam_app_id"] = steam_id
        log.debug("Steam search: '%s' → steam_app_id=%d", game_name, steam_id)
    else:
        log.debug("Steam search: no App ID found for '%s'", game_name)


def _meta_from_igdb(metadata: dict, search_name: str, category, igdb_id_key: str,
                    igdb_secret: str, force_steam_app_id, alt_name: Optional[str] = None,
                    year: Optional[int] = None):
    """IGDB details and fallback art. Doesn't replace a
    Steam App ID SGDB already found or the user pinned."""
    platform_id = None
    try:
        if db.get_setting("igdb_platform_filter", "true") == "true":
            from catalog import gamematch
            platform_id = gamematch.igdb_platform_id(category)
    except Exception as e:
        log.debug("IGDB platform lookup failed: %s", e)
    kw = {"year": year} if year else {}
    igdb_data = igdb_search(search_name, igdb_id_key, igdb_secret, platform_id, **kw)
    if not igdb_data and alt_name:
        igdb_data = igdb_search(alt_name, igdb_id_key, igdb_secret, platform_id, **kw)
    if not igdb_data:
        log.info("No IGDB match for '%s'", search_name)
        return
    app_id = force_steam_app_id or metadata.get("steam_app_id")
    if app_id and igdb_data.get("steam_app_id") and igdb_data["steam_app_id"] != app_id:
        log.info("Skipping details for a different Steam App ID (%s vs %s)", igdb_data["steam_app_id"], app_id)
        return
    for k, v in igdb_data.items():
        if v is None or (k in ("cover_url", "hero_url", "logo_url") and metadata.get(k)):
            continue
        if k == "steam_app_id" and (force_steam_app_id or metadata.get("steam_app_id")):
            continue
        metadata[k] = v


def _meta_fill_gaps(metadata: dict, search_name: str, category, force_steam_app_id):
    """Steam store page, then RAWG — each only fills fields still empty,
    never overwrites. RAWG needs a key; no key / toggle off = no call."""
    steam_id_now = force_steam_app_id or metadata.get("steam_app_id")
    if steam_id_now and db.get_setting("steam_store_auto_fill", "true") == "true":
        try:
            from catalog import steam_store
            filled = steam_store.fill_gaps(metadata, steam_id_now)
            if filled:
                log.info("Steam store data filled %s for '%s'",
                         ", ".join(filled), search_name)
        except Exception as e:
            log.warning("Steam store fill failed for '%s': %s", search_name, e)

    rawg_key = db.get_setting("rawg_api_key", "").strip()
    if rawg_key and db.get_setting("rawg_auto_fill", "true") == "true":
        try:
            from catalog import rawg
            filled = rawg.fill_gaps(
                metadata, metadata.get("title") or search_name, rawg_key, category)
            if filled:
                log.info("RAWG filled %s for '%s'", ", ".join(filled), search_name)
        except Exception as e:      # incl. RawgAuthError — never block a scan
            log.warning("RAWG fill failed for '%s': %s", search_name, e)


def _match_changed(old, metadata: dict, sgdb_key: str) -> bool:
    """Did this fetch land on a different game than before (or on none)?
    Then the old game's art, Steam ID and ProtonDB data must go, not linger
    on the tile — e.g. dozens of games once matched to one called "GAME"."""
    if old is None:
        return False
    if old["steam_app_id"]:
        return old["steam_app_id"] != metadata.get("steam_app_id")
    key = "sgdb_id" if sgdb_key else "igdb_id"
    return (old[key] or None) != (metadata.get(key) or None)


def _save_fetched_metadata(game_id: int, metadata: dict, old, changed: bool,
                           search_name: str, protected, pending):
    """Store it (lists as JSON). Returns (genres, screenshots) as lists for
    the tag sync and media gallery, or None if saving failed."""
    import json
    metadata.setdefault("genres", [])
    metadata.setdefault("screenshots", [])
    genres = metadata["genres"]
    screenshots = metadata["screenshots"]
    if isinstance(screenshots, str):
        screenshots = json.loads(screenshots or "[]")
    try:
        db.upsert_metadata(game_id, metadata, replace_art=changed, reset=changed,
                           expected_revision=old.get("revision"), protected=protected, pending=pending, reconcile=True)
        log.info("Metadata saved for '%s'", metadata.get("title", search_name))
    except Exception as e:
        log.error("Failed to save metadata for game %d: %s", game_id, e)
        return None
    return genres, screenshots


def _fetch_protondb_if_auto(game_id: int, steam_app_id):
    """Only with a real Steam App ID — sgdb_id is SteamGridDB's own ID, not
    Steam's."""
    if not steam_app_id:
        return
    try:
        auto = db.get_setting("protondb_auto_fetch", "true") == "true"
    except Exception:
        auto = True
    if auto:
        try:
            protondb_mod.fetch_and_store(game_id)
        except Exception as e:
            log.warning("ProtonDB fetch failed for game %d: %s", game_id, e)


def _detect_trailer_and_gallery(game_id: int, steam_app_id, metadata: dict,
                                search_name: str, screenshots: list):
    """Automatic trailer detection + media gallery (see trailers.py).
    steam_app_id may be None — GOG/YouTube detection works from the title.

    A manual trailer pick is respected here, not inside trailers.py: this is
    the one place in the normal pipeline that could clobber it. The pin only
    protects that one video slot — the gallery (Steam's other movies and
    screenshots) is still built around it."""
    if db.get_setting("trailer_auto_fetch", "true") != "true":
        return
    try:
        from media import trailers as trailers_mod
        existing = db.get_trailer(game_id)
        trailer = None
        if not existing["manual_override"]:
            trailer = trailers_mod.detect_trailer_for_game(
                steam_app_id,
                metadata.get("title") or search_name,
                metadata.get("developer") or "",
                metadata.get("publisher") or "",
                trailers_mod.release_year(metadata.get("release_date")),
                **({"gog_product_id": metadata["gog_product_id"]} if metadata.get("gog_product_id") else {}),
            )
            with db.get_connection() as conn:
                ignored = {r[0] for r in conn.execute("SELECT url FROM rejected_trailers WHERE game_id=?", (game_id,))}
            if trailer and trailer["url"] in ignored:
                trailer = None
            if trailer:
                db.set_trailer(game_id, trailer["url"], trailer["source"],
                               manual_override=False)
        effective = trailer
        if not effective and existing["url"]:
            effective = {"url": existing["url"], "source": existing["source"]}
        gallery = trailers_mod.build_media_gallery(steam_app_id, screenshots, effective)
        if gallery:
            db.set_media_gallery(game_id, gallery)
    except Exception as e:
        log.warning("Trailer/media gallery detection failed for game %d: %s",
                    game_id, e)


def fill_missing_from_steam(game_id: int, steam_app_id: int) -> list:
    """
    Backfill for ONE already-scanned game: pull description / developer /
    publisher / release date / genres from Steam's store data and write only
    the columns that are currently empty (db.fill_metadata_gaps()). Newly
    filled genres also feed the auto-tag sync, same as a normal fetch.
    Returns the list of columns filled ([] if nothing new / Steam had
    nothing / request failed). Never raises.
    """
    try:
        from catalog import steam_store
        from catalog import store_extras
        before = dict(db.get_game(game_id))
        details = steam_store.get_app_details(steam_app_id)
        fields = steam_store.extract_fields(details)
        if details:
            features = store_extras.steam_features(details, steam_app_id)
            if db.get_setting("opencritic_enabled", "false") == "true":
                score = store_extras.critic_score(details.get("name"), steam_app_id, features)
                if score:
                    features["OpenCritic"] = score
            fields["store_features"] = features
            fields["cover_url"] = details.get("header_image")
        else:
            return []
        filled = db.fill_metadata_gaps(game_id, fields, expected_revision=before["revision"], app_id=steam_app_id)
        if filled:
            if before["user_edited"] or before["trailer_manual_override"]:
                shared_library.publish_provider_values(game_id, dict(fields, title=details.get("name"),
                                                                    steam_app_id=steam_app_id))
            else:
                shared_library.publish(game_id)
        return filled
    except Exception as e:
        log.warning("Steam store backfill failed for game %s: %s", game_id, e)
        return []


def fill_missing_from_rawg(game_id: int, title: str, category: Optional[str],
                           api_key: str) -> list:
    """
    Backfill for ONE already-scanned game from RAWG: writes only the columns
    that are currently empty (db.fill_metadata_gaps()). Returns the columns
    filled ([] if no confident match / nothing new). Lets rawg.RawgAuthError
    propagate so a batch can stop on a bad key; swallows everything else.
    """
    from catalog import rawg
    before = dict(db.get_game(game_id))
    try:
        fields = rawg.fetch_fields(title, api_key, category)
    except rawg.RawgAuthError:
        raise
    except Exception as e:
        log.warning("RAWG backfill failed for game %s: %s", game_id, e)
        return []
    if not fields:
        return []
    filled = db.fill_metadata_gaps(game_id, fields, expected_revision=before["revision"],
                                   app_id=before["steam_app_id"])
    if filled:
        shared_library.publish(game_id)
    return filled


def fetch_all_missing(progress_callback=None, game_done_callback=None, cancelled=None, target=None, results=None, selected=None) -> int:
    """
    Fetch metadata for all games missing it.
    progress_callback(current, total, name) — called before each game
    game_done_callback(game_id) — called after each game's metadata is saved
    Shared records can be reused without an API key.
    """
    # Read all settings once before starting
    try:
        sgdb_key    = db.get_setting("sgdb_api_key", "")
        igdb_id_key = db.get_setting("igdb_client_id", "")
        igdb_secret = db.get_setting("igdb_client_secret", "")
        style_pref  = db.get_setting("sgdb_art_style", "alternate")
    except Exception as e:
        log.error("Could not read API settings: %s", e)
        return 0

    # Scoped scans use lookup_turn for each matching game instead of
    # traversing the entire shared catalog.
    imported = 0 if target else shared_library.try_sync(missing=True)

    try:
        games = db.get_games_missing_metadata()
        if target:
            games = [g for g in games if Path(g["nas_path"]).is_relative_to(target)]
        if selected is not None:
            allowed = set(selected)
            games = [g for g in games if (g["category"] or "",g["folder_name"]) in allowed]
    except Exception as e:
        log.error("Could not load games list: %s", e)
        return 0

    log.info("[METADATA] Starting fetch for %d games (SGDB=%s, IGDB=%s)",
             len(games), bool(sgdb_key), bool(igdb_id_key and igdb_secret))
    _meta_t0 = time.monotonic()
    count = 0

    for i, game in enumerate(games):
        if cancelled and cancelled():
            break
        try:
            display = game["display_name"] or game["folder_name"]
        except Exception:
            display = f"game_{i}"

        if progress_callback:
            try:
                progress_callback(i + 1, len(games), display)
            except Exception:
                log.debug("progress callback raised", exc_info=True)

        try:
            _t0 = time.monotonic()
            from catalog import refresh_report
            with refresh_report.record(results, game["id"], display) as events, shared_library.lookup_turn(game["id"]) as shared:
                ok = shared or fetch_metadata_for_game(
                    game["id"], sgdb_key, igdb_id_key, igdb_secret, style_pref,
                    cancelled=cancelled, progress=lambda stage: progress_callback and
                        progress_callback(i+1, len(games), f"{display} · {stage}"))
                if shared:
                    events.add("Shared cache")
                if not ok and "Protected" not in events:
                    events.add("Cancelled" if cancelled and cancelled() else "Unmatched")
            _ms = (time.monotonic() - _t0) * 1000
            if ok:
                count += 1
                log.debug("[METADATA] %-40s  \u2713 %.0f ms", display[:40], _ms)
                if game_done_callback:
                    try:
                        game_done_callback(game["id"])
                    except Exception:
                        log.debug("game_done callback raised", exc_info=True)
            else:
                log.debug("[METADATA] %-40s  \u2013 no data (%.0f ms)", display[:40], _ms)
        except Exception as e:
            log.error("[METADATA] %-40s  \u2717 %s", display[:40], e)

        # Rate limiting: be polite to APIs and allow file descriptors to close
        time.sleep(0.4)

    elapsed = time.monotonic() - _meta_t0
    log.info("[METADATA] Complete: %d/%d succeeded in %.1f s (%.2f s/game avg)",
             count, len(games), elapsed,
             elapsed / len(games) if games else 0)
    return count + imported
