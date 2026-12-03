"""
metadata.py — SteamGridDB + IGDB metadata fetcher for VaultPlay

Uses a single SQLite connection per fetch session to avoid file descriptor
exhaustion. HTTP connections are limited via pool adapter.
"""


import os
import re
import logging
import datetime
import time
import hashlib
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
    """
    Auto-import IGDB genres as tags. Each genre is normalized via
    GENRE_TAG_MAP, then resolved through db.tag_renames (handled inside
    db.get_or_create_tag), then attached to the game. A suppressed
    (user-deleted) tag is never silently recreated — get_or_create_tag(...,
    auto_import=True) returns None for those, which this just skips.
    Never raises — a failed tag sync shouldn't fail the whole metadata fetch.
    """
    if not genres:
        return
    for raw_genre in genres:
        try:
            canonical = _normalize_genre_to_tag(raw_genre)
            if not canonical:
                continue
            tag = db.get_or_create_tag(canonical, auto_import=True)
            if tag:
                db.add_tag_to_game(game_id, tag["id"])
        except Exception as e:
            log.debug("Tags: could not sync genre %r for game %d: %s",
                      raw_genre, game_id, e)


# ── Cache dir ──────────────────────────────────────────────────────────────────

def _cache_dir() -> Path:
    env = os.environ.get("VAULTPLAY_CACHE_DIR")
    if env:
        p = Path(env)
        p.mkdir(parents=True, exist_ok=True)
        return p
    try:
        s = db.get_setting("cache_path", "")
        if s:
            p = Path(s)
            p.mkdir(parents=True, exist_ok=True)
            return p
    except Exception:
        log.debug("_cache_dir: ignored error", exc_info=True)
    p = Path.home() / ".config" / "vaultplay" / "cache"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _cache_path_for_url(url: str) -> Path:
    ext = Path(url.split("?")[0]).suffix or ".jpg"
    fname = hashlib.md5(url.encode()).hexdigest() + ext
    return _cache_dir() / fname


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
        import wishlist_store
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
    keep = {_cache_path_for_url(u).name for u in referenced}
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

def download_art(url: str) -> Optional[str]:
    """
    Download artwork to local cache. Returns local path or None.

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
    if not url:
        return None
    try:
        p = Path(url)
        if p.is_absolute() and p.is_file():
            return str(p)
    except (OSError, ValueError):
        pass
    try:
        cached = db.get_cached_art(url)
        if cached:
            return cached
    except Exception:
        log.debug("art cache lookup failed for %s", url, exc_info=True)

    local_path = _cache_path_for_url(url)
    try:
        resp = SESSION.get(url, timeout=15, stream=True)
        resp.raise_for_status()
        with open(local_path, "wb") as f:
            for chunk in resp.iter_content(8192):
                f.write(chunk)
        resp.close()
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


def sgdb_search(name: str, key: str) -> Optional[dict]:
    """The SteamGridDB game that best fits `name` (gamematch scoring), or
    None if nothing fits well enough. Searches the name as given, then
    without edition words and with '&' for 'and' (gamematch.
    search_name_variants) until a result matches exactly."""
    import gamematch
    seen, candidates = set(), []
    best, score = None, 0.0
    for q in gamematch.search_name_variants(name):
        for r in _sgdb_autocomplete(q, key):
            if r.get("id") not in seen:
                seen.add(r.get("id"))
                candidates.append(r)
        best, score = gamematch.best_title_match(name, candidates,
                                                 name=lambda r: r.get("name"))
        if score >= 0.99:
            break
    if best is None:
        log.info("SGDB: no good match for '%s' (best %.2f of %d results: %s)", name, score,
                 len(candidates), ", ".join(r.get("name", "?") for r in candidates[:5]))
    else:
        log.debug("SGDB: '%s' → '%s' (%.2f)", name, best.get("name"), score)
    return best


def steam_search_app_id(game_title: str, also: Optional[str] = None) -> Optional[int]:
    """
    Search Steam's store search API to find the Steam App ID for a game.
    No API key required. Returns the App ID integer, or None if no result
    fits well enough.

    Uses: store.steampowered.com/api/storesearch/?term={name}&cc=US&l=en
    Each result is scored against `game_title` (and `also`, e.g. the cleaned
    folder name) with gamematch.best_title_match; the best one wins.
    """
    try:
        resp = SESSION.get(
            "https://store.steampowered.com/api/storesearch/",
            params={"term": game_title, "cc": "US", "l": "en"},
            timeout=10
        )
        resp.raise_for_status()
        data = resp.json()
        resp.close()
        items = [i for i in data.get("items", []) if "id" in i]
        if not items:
            return None
        import gamematch
        best, score = gamematch.best_title_match([game_title, also], items,
                                                 name=lambda i: i.get("name"))
        if best is None:
            log.info("Steam search: no good match for '%s' (best %.2f: %s)", game_title,
                     score, ", ".join(i.get("name", "?") for i in items[:5]))
            return None
        return int(best["id"])
    except Exception as e:
        log.debug("Steam store search failed for '%s': %s", game_title, e)
    return None


def steam_search_results(game_title: str, limit: int = 10) -> list[dict]:
    """
    Search Steam's store search API and return the raw result rows, for
    Edit Metadata's "Pick from Steam" picker — as opposed to
    steam_search_app_id() above, which only returns the first match's
    App ID for the automated metadata-fetch flow. No API key required.

    Returns a list of {"id": int, "name": str, "tiny_image": str|None}
    dicts (may be empty on no results / failure — never raises).
    """
    try:
        resp = SESSION.get(
            "https://store.steampowered.com/api/storesearch/",
            params={"term": game_title, "cc": "US", "l": "en"},
            timeout=10
        )
        resp.raise_for_status()
        data = resp.json()
        resp.close()
        items = data.get("items", [])[:limit]
        results = []
        for item in items:
            if "id" not in item:
                continue
            try:
                results.append({
                    "id": int(item["id"]),
                    "name": item.get("name", ""),
                    "tiny_image": item.get("tiny_image"),
                })
            except (TypeError, ValueError):
                continue
        return results
    except Exception as e:
        log.debug("Steam store search (results) failed for '%s': %s", game_title, e)
    return []


def sgdb_get_art(sgdb_id: int, key: str, style_pref: str = "alternate") -> dict:
    art = {"cover_url": None, "hero_url": None, "logo_url": None}
    for endpoint, art_key, params in [
        ("grids",  "cover_url", "?dimensions=600x900"),
        ("heroes", "hero_url",  ""),
        ("logos",  "logo_url",  ""),
    ]:
        try:
            resp = SESSION.get(
                f"{SGDB_BASE}/{endpoint}/game/{sgdb_id}{params}",
                headers=_sgdb_headers(key), timeout=10
            )
            resp.raise_for_status()
            data = resp.json()
            resp.close()
            if data.get("success") and data.get("data"):
                items = data["data"]
                chosen = next(
                    (i for i in items if style_pref in (i.get("style") or "")),
                    items[0]
                )
                art[art_key] = chosen.get("url")
        except Exception as e:
            log.warning("SGDB %s fetch failed for id %d: %s", endpoint, sgdb_id, e)
    return art


# Art endpoint per kind — used by sgdb_get_art_options() below, for the
# Manual Cover Art Picker's browse grid (ui/cover_art_picker_dialog.py).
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

    headers = _sgdb_headers(key)
    params = {"dimensions": "600x900"} if kind == "cover" else {}

    def _fetch(url: str):
        try:
            resp = SESSION.get(url, headers=headers, params=params, timeout=10)
            resp.raise_for_status()
            data = resp.json()
            resp.close()
            if data.get("success"):
                return data.get("data", [])
        except Exception as e:
            log.warning("SGDB %s fetch failed for %s: %s", endpoint, url, e)
        return None

    images = None
    resolved_id = sgdb_id
    source = ""

    if resolved_id:
        images = _fetch(f"{SGDB_BASE}/{endpoint}/game/{resolved_id}")
        source = "SteamGridDB ID"

    if not images and steam_app_id:
        images = _fetch(f"{SGDB_BASE}/{endpoint}/steam/{steam_app_id}")
        if images:
            source = "Steam App ID"

    if not images and search_name:
        match = sgdb_search(search_name, key)
        if match:
            resolved_id = match["id"]
            images = _fetch(f"{SGDB_BASE}/{endpoint}/game/{resolved_id}")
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
            "style":  item.get("style", ""),
            "width":  item.get("width", 0),
            "height": item.get("height", 0),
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
        f'genres.name,screenshots.url,external_games.uid,external_games.category; '
        f'{where}limit 5;'
    )
    resp = SESSION.post(f"{IGDB_BASE}/games", headers=headers,
                        data=query, timeout=15)
    resp.raise_for_status()
    results = resp.json()
    resp.close()
    return results or []


def igdb_search(name: str, client_id: str, client_secret: str,
                platform_id: Optional[int] = None) -> Optional[dict]:
    """
    platform_id: IGDB platform id (see gamematch.igdb_platform_id()) — when
    given, the search is restricted to that platform first (so a PS2 game
    doesn't match its PC port or a different release), falling back to an
    unfiltered search if that finds nothing, so a wrong/unknown platform id
    can never make a game that used to match stop matching.
    Among up to 5 results the best-fitting title wins (gamematch scoring);
    if none fits well enough, no IGDB data is used.
    """
    token = _igdb_token(client_id, client_secret)
    if not token:
        return None
    headers = {
        "Client-ID": client_id,
        "Authorization": f"Bearer {token}",
        "Content-Type": "text/plain",
    }
    try:
        import gamematch

        def pick(results):
            return gamematch.best_title_match(name, results or [],
                                              name=lambda r: r.get("name"))[0]
        game = pick(_igdb_query(name, headers, platform_id)) if platform_id else None
        if game is None:
            game = pick(_igdb_query(name, headers, None))
        if game is None:
            log.info("IGDB: no good match for '%s'", name)
            return None
        developer = publisher = None
        for ic in game.get("involved_companies", []):
            cname = ic.get("company", {}).get("name", "")
            if ic.get("developer") and not developer:
                developer = cname
            if ic.get("publisher") and not publisher:
                publisher = cname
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
            "ip_holder":    developer or publisher,
            "release_date": release_date,
            "genres":       [g["name"] for g in game.get("genres", [])],
            "screenshots":  screenshots,
            "steam_app_id": steam_app_id,   # None if not on Steam
        }
    except Exception as e:
        log.warning("IGDB search failed for '%s': %s", name, e)
    return None


# ── ProtonDB ───────────────────────────────────────────────────────────────────

import protondb as protondb_mod


# ── Main fetch function ────────────────────────────────────────────────────────

def fetch_metadata_for_game(game_id: int, sgdb_key: str, igdb_id_key: str,
                             igdb_secret: str, style_pref: str,
                             force_steam_app_id: Optional[int] = None) -> bool:
    """
    Fetch metadata for one game. All API keys passed in (read once by caller).

    force_steam_app_id: when given, skips the title-based Steam-search
    auto-discovery step and pins metadata["steam_app_id"] to this value
    instead. Used by Edit Metadata's "Steam App ID changed" flow — the
    user has already told us the correct App ID directly (typed it, or
    picked it via the Steam search picker), so the title-based SGDB/IGDB
    search should still run to refresh title/art/description/genres, but
    a title-search auto-guess must never silently override that explicit
    choice. None (the default) preserves the original scan-time behavior
    used by fetch_all_missing().

    Returns True if metadata was saved.
    """
    from scanner import clean_folder_name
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

    old = db.get_metadata_match(game_id)    # the previous match, if any
    metadata: dict = {}

    # ── SGDB ──────────────────────────────────────────────────────────────────
    if sgdb_key:
        match = sgdb_search(search_name, sgdb_key)
        if match:
            sgdb_id = match["id"]
            metadata["sgdb_id"] = sgdb_id
            if not metadata.get("title"):
                metadata["title"] = match.get("name", search_name)
            art = sgdb_get_art(sgdb_id, sgdb_key, style_pref)
            metadata.update(art)

            if not force_steam_app_id:
                # Look up the actual Steam App ID using Steam's store search
                # API. SGDB's API does not expose the Steam App ID in any
                # endpoint. Skipped entirely when force_steam_app_id is set —
                # see the docstring above for why.
                game_name = match.get("name", search_name)
                steam_id = steam_search_app_id(game_name, also=search_name)
                if steam_id:
                    metadata["steam_app_id"] = steam_id
                    log.debug("Steam search: '%s' → steam_app_id=%d", game_name, steam_id)
                else:
                    log.debug("Steam search: no App ID found for '%s'", game_name)
        else:
            log.info("No SGDB match for '%s'", search_name)

    # ── IGDB ──────────────────────────────────────────────────────────────────
    if igdb_id_key and igdb_secret:
        _platform_id = None
        try:
            if db.get_setting("igdb_platform_filter", "true") == "true":
                import gamematch
                _platform_id = gamematch.igdb_platform_id(
                    game["category"] if "category" in game.keys() else None)
        except Exception as e:
            log.debug("IGDB platform lookup failed: %s", e)
        igdb_data = igdb_search(search_name, igdb_id_key, igdb_secret, _platform_id)
        if igdb_data:
            for k, v in igdb_data.items():
                if v is not None and k not in ("cover_url", "hero_url", "logo_url"):
                    # Don't overwrite steam_app_id if SGDB already found it,
                    # or if it's pinned by force_steam_app_id (handled below
                    # regardless, but skip here too so the intent is clear).
                    if k == "steam_app_id" and (force_steam_app_id or metadata.get("steam_app_id")):
                        continue
                    metadata[k] = v
        else:
            log.info("No IGDB match for '%s'", search_name)

    # ── Steam store data (fills gaps only) ────────────────────────────────────
    # IGDB is the primary source; Steam's own store page fills whatever it
    # left empty (description / developer / publisher / release date /
    # genres) — never overwrites a value that's already there. Runs for
    # any game with a Steam App ID, however it was discovered (SGDB search,
    # IGDB external_games, or pinned via force_steam_app_id).
    _steam_id_now = force_steam_app_id or metadata.get("steam_app_id")
    if _steam_id_now and db.get_setting("steam_store_auto_fill", "true") == "true":
        try:
            import steam_store
            _filled = steam_store.fill_gaps(metadata, _steam_id_now)
            if _filled:
                log.info("Steam store data filled %s for '%s'",
                         ", ".join(_filled), search_name)
        except Exception as e:
            log.warning("Steam store fill failed for '%s': %s", search_name, e)

    # ── RAWG (fills remaining gaps, only if a key is configured) ──────────────
    # Runs last, after IGDB and Steam, and — like Steam — only fills fields
    # that are still empty. No key / toggle off = no network call at all.
    _rawg_key = db.get_setting("rawg_api_key", "").strip()
    if _rawg_key and db.get_setting("rawg_auto_fill", "true") == "true":
        try:
            import rawg
            _cat = game["category"] if "category" in game.keys() else None
            _filled = rawg.fill_gaps(
                metadata, metadata.get("title") or search_name, _rawg_key, _cat)
            if _filled:
                log.info("RAWG filled %s for '%s'", ", ".join(_filled), search_name)
        except Exception as e:      # incl. RawgAuthError — never block a scan
            log.warning("RAWG fill failed for '%s': %s", search_name, e)

    # Did this fetch land on a different game than before (or on none)? Then
    # the old game's art, Steam ID and ProtonDB data must go, not linger on
    # the tile — e.g. dozens of games matched to one called "GAME" before
    # folder names were cleaned properly.
    if old is not None:
        key = "sgdb_id" if sgdb_key else "igdb_id"
        changed = (old[key] or None) != (metadata.get(key) or None)
    else:
        changed = False

    if not metadata:
        if old is None or not changed:
            return False
        log.info("Refresh found no match for '%s' — clearing the old match ('%s')",
                 search_name, old["title"])

    if not metadata.get("title"):
        metadata["title"] = search_name

    if force_steam_app_id:
        # Always wins, regardless of anything SGDB/IGDB discovered above —
        # this is the one field the user explicitly told us via Edit
        # Metadata, and it must never be silently replaced by a title-search
        # guess.
        metadata["steam_app_id"] = force_steam_app_id

    import json
    metadata.setdefault("genres", [])
    metadata.setdefault("screenshots", [])

    # Captured before the json.dumps below overwrites metadata["genres"]
    # with a serialized string — sync_tags_from_genres() needs the list.
    genres_for_tags = metadata["genres"] if isinstance(metadata["genres"], list) else []
    # Same reason for screenshots — the media gallery's IGDB fallback needs
    # the raw URL list, not the JSON string metadata["screenshots"] becomes.
    screenshots_for_gallery = (metadata["screenshots"]
                               if isinstance(metadata["screenshots"], list) else [])

    # Convert lists to JSON strings for storage
    if isinstance(metadata.get("genres"), list):
        metadata["genres"] = json.dumps(metadata["genres"])
    if isinstance(metadata.get("screenshots"), list):
        metadata["screenshots"] = json.dumps(metadata["screenshots"])

    try:
        db.upsert_metadata(game_id, metadata, replace_art=changed)
        if changed:
            db.clear_match_extras(game_id)
            log.info("Re-matched '%s': '%s' → '%s'", search_name,
                     old["title"], metadata.get("title"))
        if old is not None:
            db.set_metadata_user_edited(game_id, False)
        log.info("Metadata saved for '%s'", metadata.get("title", search_name))
    except Exception as e:
        log.error("Failed to save metadata for game %d: %s", game_id, e)
        return False

    # ── Tags — auto-import IGDB genres ──────────────────────────────────────
    sync_tags_from_genres(game_id, genres_for_tags)

    # ── ProtonDB ──────────────────────────────────────────────────────────────
    # Only fetch if we have a real Steam App ID — sgdb_id is SteamGridDB's
    # internal ID and is NOT the same as a Steam App ID.
    steam_app_id = metadata.get("steam_app_id")
    if steam_app_id:
        try:
            auto = db.get_setting("protondb_auto_fetch", "true") == "true"
        except Exception:
            auto = True
        if auto:
            try:
                protondb_mod.fetch_and_store(game_id)
            except Exception as e:
                log.warning("ProtonDB fetch failed for game %d: %s", game_id, e)

    # ── Automatic Trailer Detection ──────────────────────────────────────────
    # See trailers.py / Notion → Features → Fully Planned → Automatic
    # Trailer Detection & Media Gallery. Chained in right after ProtonDB —
    # same "per-game, once the rest of metadata is in hand" spot that
    # fetch was already chained into, so this runs automatically on the
    # existing Scan → Metadata → ProtonDB pipeline with no separate trigger.
    # steam_app_id may be None here (unlike ProtonDB, GOG/YouTube detection
    # can still work from title alone) — detect_trailer_for_game() handles
    # that itself.
    #
    # Manual overrides are respected here, not inside trailers.py: this is
    # the one and only place in the normal pipeline that could clobber a
    # user's explicit pick, so the check belongs at this call site — same
    # division of responsibility db.set_trailer()'s docstring describes.
    if db.get_setting("trailer_auto_fetch", "true") == "true":
        try:
            import trailers as trailers_mod
            existing_trailer = db.get_trailer(game_id)
            trailer_result = None
            if not existing_trailer["manual_override"]:
                trailer_result = trailers_mod.detect_trailer_for_game(
                    steam_app_id,
                    metadata.get("title") or search_name,
                    metadata.get("developer") or "",
                    metadata.get("publisher") or "",
                )
                if trailer_result:
                    db.set_trailer(
                        game_id, trailer_result["url"], trailer_result["source"],
                        manual_override=False)

            # Media gallery — built whether or not the primary trailer slot
            # above was skipped for a manual pin: a pin only protects that
            # one video slot, not the rest of the gallery (Steam's other
            # movies and screenshots still populate around it).
            effective_trailer = trailer_result
            if not effective_trailer and existing_trailer["url"]:
                effective_trailer = {"url": existing_trailer["url"],
                                     "source": existing_trailer["source"]}
            gallery = trailers_mod.build_media_gallery(
                steam_app_id, screenshots_for_gallery, effective_trailer)
            if gallery:
                db.set_media_gallery(game_id, gallery)
        except Exception as e:
            log.warning("Trailer/media gallery detection failed for game %d: %s",
                        game_id, e)

    return True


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
        import steam_store
        fields = steam_store.fetch_fields(steam_app_id)
        if not fields:
            return []
        filled = db.fill_metadata_gaps(game_id, fields)
        if "genres" in filled:
            try:
                sync_tags_from_genres(game_id, fields.get("genres") or [])
            except Exception as e:
                log.debug("tag sync after Steam fill failed for %d: %s", game_id, e)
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
    import rawg
    try:
        fields = rawg.fetch_fields(title, api_key, category)
    except rawg.RawgAuthError:
        raise
    except Exception as e:
        log.warning("RAWG backfill failed for game %s: %s", game_id, e)
        return []
    if not fields:
        return []
    filled = db.fill_metadata_gaps(game_id, fields)
    if "genres" in filled:
        try:
            sync_tags_from_genres(game_id, fields.get("genres") or [])
        except Exception as e:
            log.debug("tag sync after RAWG fill failed for %d: %s", game_id, e)
    return filled


def fetch_all_missing(progress_callback=None, game_done_callback=None) -> int:
    """
    Fetch metadata for all games missing it.
    progress_callback(current, total, name) — called before each game
    game_done_callback(game_id) — called after each game's metadata is saved
    Only runs if SGDB key is configured.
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

    if not sgdb_key:
        log.info("No SGDB API key — skipping metadata fetch")
        return 0

    try:
        games = db.get_games_missing_metadata()
    except Exception as e:
        log.error("Could not load games list: %s", e)
        return 0

    log.info("[METADATA] Starting fetch for %d games (SGDB=%s, IGDB=%s)",
             len(games), bool(sgdb_key), bool(igdb_id_key and igdb_secret))
    _meta_t0 = time.monotonic()
    count = 0

    for i, game in enumerate(games):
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
            ok = fetch_metadata_for_game(
                game["id"], sgdb_key, igdb_id_key, igdb_secret, style_pref
            )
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
    return count
