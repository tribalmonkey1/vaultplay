"""Same-named games told apart by a year in the folder name: "Dead Space
(2008)" gets the original, "Dead Space (2023)" the remake. Without a year,
matching is unchanged."""
import os, sys, tempfile, datetime
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t)
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db; db.init_db()
from catalog import gamematch as g, metadata as md
real_steam_search = md.steam_search_app_id
ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")
ts = lambda y: int(datetime.datetime(y, 6, 1).timestamp())

check("years read from names", [g.name_year(n) for n in ("Dead Space (2008)", "Dead Space (2023)", "prey(2017)-(65935)",
      "Dead.Space.2008-RELOADED", "Dead Space", "Battlefield 1942", "Cyberpunk 2077")],
      [2008, 2023, 2017, 2008, None, None, None])

# SteamGridDB lists both as "Dead Space" (remake first, as sites often do)
SG = [{"id": 23, "name": "Dead Space", "release_date": ts(2023)},
      {"id": 8, "name": "Dead Space", "release_date": ts(2008)},
      {"id": 11, "name": "Dead Space 2", "release_date": ts(2011)}]
md._sgdb_autocomplete = lambda q, key: SG
check("SGDB: (2008) → the original", md.sgdb_search("Dead Space", "K", 2008)["id"], 8)
check("SGDB: (2023) → the remake", md.sgdb_search("Dead Space", "K", 2023)["id"], 23)
check("SGDB: no year → unchanged (site's first)", md.sgdb_search("Dead Space", "K")["id"], 23)
check("SGDB: a year never pulls in a worse name match", md.sgdb_search("Dead Space", "K", 2011)["id"], 23)
SG[:] = [{"id": 23, "name": "Dead Space"}, {"id": 8, "name": "Dead Space (2008)"}]      # year in the name instead
check("SGDB: '(2008)' in the site's name counts too", md.sgdb_search("Dead Space", "K", 2008)["id"], 8)

# whole fetch: two folders, two different games
SG[:] = [{"id": 23, "name": "Dead Space", "release_date": ts(2023)},
         {"id": 8, "name": "Dead Space", "release_date": ts(2008)}]
md.sgdb_get_art = lambda *a: {}
md.steam_search_app_id = lambda *a, **k: None
db.set_setting("trailer_auto_fetch", "false"); db.set_setting("steam_store_auto_fill", "false")
db.upsert_category("PC", "PC")
old = db.upsert_game("Dead Space (2008)", "/nas/PC/Dead Space (2008)", "Dead Space", "folder", None, 1, "portable", "PC")
new = db.upsert_game("Dead Space (2023)", "/nas/PC/Dead Space (2023)", "Dead Space", "folder", None, 1, "portable", "PC")
for gid in (old, new):
    md.fetch_metadata_for_game(gid, "K", "", "", "alternate")
check("folder 'Dead Space (2008)' matched the original", db.get_game(old)["sgdb_id"], 8)
check("folder 'Dead Space (2023)' matched the remake", db.get_game(new)["sgdb_id"], 23)

# IGDB picks by year too
md._igdb_token = lambda a, b: "tok"
md._igdb_query = lambda q, headers, pid: [{"name": "Dead Space", "first_release_date": ts(2023), "summary": "remake"},
                                          {"name": "Dead Space", "first_release_date": ts(2008), "summary": "original"}]
check("IGDB: (2008) → the original", md.igdb_search("Dead Space", "i", "s", None, year=2008)["description"], "original")
check("IGDB: no year → unchanged", md.igdb_search("Dead Space", "i", "s", None)["description"], "remake")
# Steam: both listed as plain "Dead Space", no dates in search results — the
# store page's release date decides (2023 remake listed first)
class _Resp:
    def __init__(self, items): self._i = items
    def raise_for_status(self): pass
    def json(self): return {"items": self._i}
    def close(self): pass
STEAM = [{"id": 1693980, "name": "Dead Space"}, {"id": 17470, "name": "Dead Space"},
         {"id": 47780, "name": "Dead Space 2"}]
md.SESSION.get = lambda url, params=None, timeout=None: _Resp(STEAM)
from catalog import steam_store
DATES = {1693980: "27 Jan, 2023", 17470: "20 Oct, 2008", 47780: "25 Jan, 2011"}
asked = []
steam_store.get_app_details = lambda aid: (asked.append(aid), {"release_date": {"date": DATES[aid]}})[1]
md.steam_search_app_id = real_steam_search
check("Steam: (2008) → app 17470", md.steam_search_app_id("Dead Space", year=2008), 17470)
check("Steam: (2023) → app 1693980", md.steam_search_app_id("Dead Space", year=2023), 1693980)
check("Steam: never looks up the 'Dead Space 2' page", 47780 in asked, False)
asked.clear()
check("Steam: no year → unchanged, no page lookups", (md.steam_search_app_id("Dead Space"), asked), (1693980, []))

print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
