"""Additional public store facts. Never interpret a GOG product ID as a Steam ID."""
import json
import logging
import re
from pathlib import Path

from catalog import gamematch
from storage import network_cache
from catalog import steam_store

log = logging.getLogger(__name__)


LISTS = ("tags", "Community", "Themes", "Modes", "Keywords", "Perspectives", "Engines",
         "Franchises", "RAWG tags", "Stores", "Platforms")
TEXT = ("Languages", "Age", "Website", "Overview", "Steam reviews", "IGDB rating", "RAWG rating",
        "ESRB", "Average playtime", "OpenCritic tier", "OpenCritic link", "Free", "Native Linux",
        "Price (US)", "OpenCritic reviews")


def _optional(app_id):
    import db
    out = {}
    def reviews():
        with steam_store.SESSION.get(f"https://store.steampowered.com/appreviews/{app_id}",
                params={"json": 1, "language": "all", "num_per_page": 0}, timeout=10) as resp:
            resp.raise_for_status()
            summary = resp.json()["query_summary"]
            return {"Steam reviews": f"{summary['review_score_desc']} ({int(summary['total_reviews']):,})"}
    def community():
        with steam_store.SESSION.get(f"https://store.steampowered.com/app/{app_id}/",
                                    params={"l":"english"}, timeout=10) as resp:
            resp.raise_for_status()
            tags = re.search(r"InitAppTagModal\(\s*\d+\s*,\s*(\[.+?\])\s*,", resp.text, re.S)
            if tags:
                return {"Community": [item["name"] for item in json.loads(tags[1])[:30]]}
    for key, fetch in (("steam_reviews", reviews), ("steam_community", community)):
        if db.get_setting(key, "false") == "true":
            try:
                out.update(network_cache.public(key, app_id, fetch, 7*network_cache.DAY) or {})
            except Exception as exc:
                log.warning("%s unavailable: %s", key, exc)
    return out


def steam_features(details, app_id=None):
    if not details:
        return {}
    tags = set()
    for cat in details.get("categories") or []:
        if not isinstance(cat, dict):
            continue
        name = str(cat.get("description", "")).casefold().replace("-", " ")
        if "single player" in name:
            tags.add("single-player")
        if any(word in name for word in ("multi player", "multiplayer", "pvp", "co op", "coop", "split screen")):
            tags.add("multiplayer")
        if "co op" in name or "coop" in name:
            tags.add("co-op")
            if any(x in name for x in ("local", "split screen", "shared screen")):
                tags.add("local co-op")
            if "online" in name:
                tags.add("online co-op")
        if "split screen" in name:
            tags.add("split-screen")
        if "controller support" in name:
            tags.add("full controller support" if "full" in name else "partial controller support")
        if "remote play together" in name:
            tags.add("remote play together")
    if details.get("controller_support") == "full":
        tags.add("full controller support")
    out = {"tags": sorted(tags)} if tags or "categories" in details else {}
    if app_id:
        out.update(_optional(app_id))
    for field, name in (("supported_languages", "Languages"), ("required_age", "Age"),
                        ("website", "Website"), ("detailed_description", "Overview")):
        if details.get(field):
            out[name] = steam_store._plain(str(details[field]))[:3000]
    if "is_free" in details:
        out["Free"] = "Yes" if details["is_free"] else "No"
    price = details.get("price_overview") or {}
    if price.get("currency") == "USD" and price.get("final_formatted"):
        out["Price (US)"] = price["final_formatted"]
    platforms = details.get("platforms") or {}
    if platforms:
        out["Platforms"] = [k.title() for k,v in platforms.items() if v]
        out["Native Linux"] = "Yes" if platforms.get("linux") else "No"
    for source, key, label in (("metacritic", "score", "Metacritic"),
                               ("achievements", "total", "Achievements")):
        item = details.get(source)
        if isinstance(item, dict) and type(item.get(key)) is int:
            out[label] = item[key]
    for source, label in (("pc_requirements", "Windows"), ("linux_requirements", "Linux")):
        req = details.get(source)
        if isinstance(req, dict):
            for name in ("minimum", "recommended"):
                if isinstance(req.get(name), str) and req[name]:
                    out[f"{label} {name}"] = steam_store._plain(req[name])[:3000]
    return out


def decode(raw):
    try:
        obj = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(obj, dict):
            return {}
        allowed = ("Metacritic", "OpenCritic", "Achievements", "Windows minimum", "Windows recommended",
                   "Linux minimum", "Linux recommended")
        out = {k: v for k, v in obj.items() if k in allowed + TEXT and isinstance(v, (int, str))
               and len(str(v)) <= 3000}
        for label in LISTS:
            if isinstance(obj.get(label), list):
                out[label] = [s.strip() for s in obj[label][:64] if isinstance(s, str) and 0 < len(s.strip()) <= 128]
        return out
    except (ValueError, TypeError):
        return {}


def gog_hint(game):
    """Use GOG-specific marker files first. Unlabelled numeric suffixes are ambiguous."""
    ids = set()
    for field in ("nas_path", "install_path"):
        root = game.get(field)
        if root:
            for item in Path(root).glob("goggame-*.info"):
                if match := re.fullmatch(r"goggame-(\d{1,12})\.info", item.name, re.I):
                    ids.add(int(match[1]))
    if ids:
        return ids.pop() if len(ids) == 1 else None
    for text in (game.get("folder_name"), game.get("archive_name")):
        if not text:
            continue
        match = re.search(r"(?i)\bgog(?:game)?[ _.-]*(\d{4,12})\b", text)
        if not match and "gog" in (str(game.get("category")) + text).lower():
            match = re.search(r"-\((\d{4,12})\)", text)
            if match and 1970 <= int(match[1]) <= 2099:
                continue
        if match:
            return int(match[1])
    return None


def gog_details(product):
    from media import trailers
    if type(product) is not int or not 0 < product < 10**12:
        raise ValueError("Enter a numeric GOG product ID.")
    with network_cache.slot("gog", product) as record:
        if record and record.fresh(30 * network_cache.DAY):
            return record.data
        with trailers.SESSION.get(trailers.GOG_PRODUCT_URL.format(id=product),
                                   params={"expand": "description,screenshots"}, timeout=12) as response:
            response.raise_for_status()
            data = response.json()
        if int(data.get("id") or product) != product or not data.get("title"):
            raise ValueError("GOG returned no matching product.")
        desc = data.get("description") or {}
        facts = dict(title=data["title"], release_date=str(data.get("release_date") or "")[:10],
                     genres=[g["name"] for g in data.get("genres") or [] if isinstance(g, dict) and g.get("name")],
                     description=steam_store._plain(desc.get("full") or desc.get("lead") or ""))
        image = (data.get("images") or {}).get("logo2x") or ""
        if image.startswith("//"):
            image = "https:" + image
        if image.startswith("https://"):
            facts["cover_url"] = image
        shots = [s.get("image") or s.get("url") for s in data.get("screenshots") or [] if isinstance(s,dict)]
        facts["screenshots"] = [s for s in shots if isinstance(s,str) and s.startswith("https://")][:10]
        if record:
            record.write(facts)
        return facts


def compatible_gog(product, title, release_date):
    """Recheck a previous GOG link before carrying it across a Steam correction."""
    try:
        facts = gog_details(int(product))
        name = facts["title"]
        return (gamematch.title_match_score(title, name) >= 0.85
                and not gamematch.unexpected_extra(title, name)
                and not gamematch.year_conflict(gamematch.name_year(release_date or ""), facts.get("release_date")))
    except Exception as exc:
        log.warning("Could not confirm previous GOG product %s: %s", product, exc)
        return False


def fill_gog(metadata, game, title):
    explicit = game.get("gog_product_id")
    hint = explicit or gog_hint(game)
    is_gog = "gog" in (str(game.get("category")) + str(game.get("folder_name"))).lower()
    name = re.sub(r"(?i)\bgog\b", "", title).strip()
    year = gamematch.name_year(game.get("folder_name") or "")
    for fallback in (False, True):
        try:
            if fallback:
                if explicit or not (is_gog or hint):
                    return
                from media import trailers
                product = network_cache.public("gog-title", name.casefold(),
                    lambda: {"id": trailers._gog_search_product_id(name)}).get("id")
                if product == hint:
                    return
            else:
                product = hint
            if not product:
                continue
            facts = gog_details(int(product))
            if not explicit and (gamematch.title_match_score(name, facts["title"]) < 0.85
                    or gamematch.unexpected_extra(name, facts["title"])
                    or gamematch.year_conflict(year, facts.get("release_date"))):
                continue
            metadata["gog_product_id"] = int(product)
            for k in ("title", "release_date", "genres", "description", "screenshots", "cover_url"):
                if not metadata.get(k) and facts.get(k):
                    metadata[k] = facts[k]
            return
        except Exception as exc:
            log.warning("GOG identification failed for %s: %s", title, exc)


def critic_score(title, steam_id, extras=None):
    """Optional lookup. Reject ambiguous names and keep a monthly shared result."""
    if not title:
        return None
    try:
        with network_cache.slot("critic", [title.casefold(), steam_id]) as record:
            if record and record.fresh(30 * network_cache.DAY):
                if extras is not None:
                    extras.update(decode(record.data.get("extras")))
                return record.data.get("score")
            with steam_store.SESSION.get("https://api.opencritic.com/api/game/search",
                                         params={"criteria": title}, timeout=10) as resp:
                resp.raise_for_status()
                candidates = resp.json()
            exact = [g for g in candidates if g.get("name", "").casefold() == title.casefold()]
            linked = [g for g in candidates if steam_id and any(
                str(item.get("externalId")) == str(steam_id) and "steam" in str(item).casefold()
                for item in g.get("externalLinks") or [])]
            matches = linked or exact
            score = None
            more = {}
            if len(matches) == 1:
                gid = int(matches[0]["id"])
                with steam_store.SESSION.get(f"https://api.opencritic.com/api/game/{gid}", timeout=10) as resp:
                    resp.raise_for_status()
                    detail = resp.json()
                raw = detail.get("topCriticScore") or detail.get("score")
                if type(raw) in (int, float) and 0 < raw <= 100:
                    score = round(raw)
                    more = decode({"OpenCritic tier": detail.get("tier"),
                                   "OpenCritic reviews": detail.get("numReviews"),
                                   "OpenCritic link": f"https://opencritic.com/game/{int(gid)}"})
                    if extras is not None:
                        extras.update(more)
            if record:
                record.write(dict(score=score, extras=more))
            return score
    except Exception as exc:
        log.warning("OpenCritic lookup skipped for %s: %s", title, exc)
        return None

def merge(metadata, previous=None):
    facts = decode(previous)
    facts.update(decode(metadata.get("store_features")))
    if facts:
        metadata["store_features"] = facts
