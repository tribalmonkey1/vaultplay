"""'Assassin's Creed - Directors Cut' matches Steam's "Assassin's Creed™:
Director's Cut Edition" (through Steam's search + SteamGridDB's lookup by
Steam App ID when SGDB's own search misses), and trailers of other games in
a series ("Splinter Cell Blacklist" for "Tom Clancy's Splinter Cell") are
never auto-picked."""
import os, sys, tempfile
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t)
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db; db.init_db()
from catalog import gamematch as g, metadata as md
from media import trailers
ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")

check("Director's Cut dropped for the plainer search",
      g.search_name_variants("Assassin's Creed - Directors Cut"), ["Assassin's Creed - Directors Cut", "Assassin's Creed"])
check("…only at the end of a name", g.search_name_variants("Final Cut Pro Sim"), ["Final Cut Pro Sim"])

# SGDB search misses it (only knows the base game under that name); Steam finds it
md._sgdb_autocomplete = lambda q, key: [{"id": 1, "name": "Assassin's Creed"}]
steam_q = []
def steam(q, also=None, judge_by=None):
    steam_q.append(q)
    return 15100 if "assassin" in q.lower() else None
md.steam_search_app_id = steam
md.sgdb_game_by_steam = lambda app, key: {"id": 777, "name": "Assassin's Creed: Director's Cut Edition"} if app == 15100 else None
md.sgdb_get_art = lambda *a: {"cover_url": "ac.png"}
meta = {}
md._meta_from_sgdb(meta, "Assassin's Creed - Directors Cut", "K", "alternate", None)
check("not matched to the base game", meta.get("sgdb_id") != 1, True)
check("matched through Steam App ID 15100", (meta.get("sgdb_id"), meta.get("steam_app_id"), meta.get("cover_url")),
      (777, 15100, "ac.png"))
check("title from SteamGridDB", meta.get("title"), "Assassin's Creed: Director's Cut Edition")
check("Steam searched only once (found on the first name)", steam_q, ["Assassin's Creed - Directors Cut"])
# a pinned Steam App ID is used directly when the name search misses
meta = {}; steam_q.clear()
md._meta_from_sgdb(meta, "Assassin's Creed - Directors Cut", "K", "alternate", 15100)
check("pinned App ID: SGDB lookup by it, no Steam search", (meta.get("sgdb_id"), steam_q), (777, []))
# Steam finds nothing either: no match, nothing invented
md.steam_search_app_id = lambda q, also=None, judge_by=None: None
meta = {}
md._meta_from_sgdb(meta, "Totally Unknown Game", "K", "alternate", None)
check("no Steam result: no match", meta, {})

# Steam's real search, faked: the full name finds nothing, the plainer
# "Assassin's Creed" returns the whole series — results must be judged
# against the FULL name, so Black Flag Resynced (fits "Assassin's Creed") loses
import importlib
md = importlib.reload(md)
STEAM = {"Assassin's Creed": [{"id": 3999530, "name": "Assassin's Creed Black Flag Resynced"},
                              {"id": 289650, "name": "Assassin's Creed Unity"},
                              {"id": 15100, "name": "Assassin's Creed\u2122: Director's Cut Edition"}]}
class SResp:
    def __init__(s, items): s.items = items
    def raise_for_status(s): pass
    def json(s): return {"items": s.items}
    def close(s): pass
md.SESSION.get = lambda url, params=None, **k: SResp(STEAM.get((params or {}).get("term"), []))
check("Steam fallback: Director's Cut Edition, not Black Flag Resynced",
      md._steam_id_by_search("Assassin's Creed - Directors Cut"), 15100)
# what really happened: Steam returns nothing for the name as written, and
# the plain "Assassin's Creed" list doesn't include the Director's Cut —
# but "Assassin's Creed Director's Cut" (apostrophe restored) finds it
asked = []
STEAM = {"Assassin's Creed": [{"id": 3999530, "name": "Assassin's Creed Black Flag Resynced"},
                              {"id": 289650, "name": "Assassin's Creed Unity"}],
         "Assassin's Creed Director's Cut": [{"id": 15100, "name": "Assassin's Creed\u2122: Director's Cut Edition"}]}
def sget(url, params=None, **k):
    asked.append((params or {}).get("term")); return SResp(STEAM.get((params or {}).get("term"), []))
from catalog import steam_store
steam_store._cache.clear()  # a new simulated Steam catalog
md.SESSION.get = sget
check("Steam: found with the apostrophe restored", md._steam_id_by_search("Assassin's Creed - Directors Cut"), 15100)
check("…spellings tried in order", asked, ["Assassin's Creed - Directors Cut", "Assassin's Creed Directors Cut",
                                          "Assassin's Creed Director's Cut"])
# the whole path, as it really is: SGDB files app 15100 under plain
# "Assassin's Creed" — the title should still say Director's Cut Edition
md._sgdb_autocomplete = lambda q, key: [{"id": 1, "name": "Assassin's Creed"}]
md.sgdb_game_by_steam = lambda app, key: {"id": 1, "name": "Assassin's Creed"} if app == 15100 else None
md.sgdb_get_art = lambda *a: {"cover_url": "ac.png"}
meta = {}
md._meta_from_sgdb(meta, "Assassin's Creed - Directors Cut", "K", "alternate", None)
check("found through Steam: title is Steam's (without ™)",
      (meta.get("title"), meta.get("steam_app_id"), meta.get("sgdb_id")),
      ("Assassin's Creed: Director's Cut Edition", 15100, 1))
meta = {}
md._meta_from_sgdb(meta, "Assassin's Creed - Directors Cut", "K", "alternate", 15100)
check("pinned App ID (no Steam search): SGDB's name", meta.get("title") in ("Assassin's Creed",
      "Assassin's Creed: Director's Cut Edition"), True)
steam_store._cache.clear()
del STEAM["Assassin's Creed Director's Cut"]          # DC not on Steam's results at all
check("…and when only other series games come back: no match (not a wrong one)",
      md._steam_id_by_search("Assassin's Creed - Directors Cut"), None)

# trailers: other games of the series sink and are never auto-picked
T = "Tom Clancy's Splinter Cell"
videos = ["Tom Clancy's Splinter Cell: Deathwatch | Official Trailer | Netflix",
          "Splinter Cell Blacklist | World Premiere Trailer [NORTH AMERICA]",
          "Tom Clancy's Splinter Cell (2002) Xbox Trailer",
          "Splinter Cell Conviction - E3 trailer",
          "Splinter Cell Blacklist | First Gameplay Demo",
          "Original Splinter Cell Intro HD"]
check("other games of the series flagged", [g.different_title(T, v) for v in videos],
      [True, True, False, True, True, False])
# a fake yt-dlp (search_youtube_candidates imports it at search time)
import types
queries = []
def extract_info(q, download=False):
    queries.append(q)
    return {"entries": [{"id": f"v{i}", "title": v, "channel": "c"} for i, v in enumerate(videos)]}
sys.modules["yt_dlp"] = types.SimpleNamespace(
    YoutubeDL=lambda opts=None: types.SimpleNamespace(extract_info=extract_info))
trailers.time.sleep = lambda s: None
cands = trailers.search_youtube_candidates(T, "Ubisoft", "Ubisoft", "2002")
check("top pick is the 2002 trailer", cands[0]["title"], "Tom Clancy's Splinter Cell (2002) Xbox Trailer")
check("other games of the series at the bottom",
      [c["title"] for c in cands[-4:]].count("Splinter Cell Conviction - E3 trailer"), 1)
check("auto-pick takes the 2002 trailer", trailers.fetch_youtube_trailer(T, "Ubisoft", "Ubisoft", "2002")["title"],
      "Tom Clancy's Splinter Cell (2002) Xbox Trailer")
check("searched with the year too", any("2002 trailer" in q for q in queries), True)
check("release year parsed", (trailers.release_year("November 17, 2002"), trailers.release_year(None)), ("2002", ""))
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
