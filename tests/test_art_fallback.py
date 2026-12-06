"""SGDB matched an art-less duplicate entry (Deathbound): the fetch fills the
missing cover/hero/logo from the SGDB game linked to the Steam App ID, as the
art picker's Browse does. Art that was found is never replaced."""
import os, sys, tempfile
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t)
sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")))
import db; db.init_db()
import metadata as md
ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")

class _Resp:
    def __init__(self, data): self._d = data
    def raise_for_status(self): pass
    def json(self): return {"success": True, "data": self._d}
    def close(self): pass
ART = {}            # "grids/game/1" → [items]
calls = []
def fake_get(url, headers=None, params=None, timeout=None):
    path = url.split("/api/v2/")[-1].split("?")[0]
    calls.append(path)
    return _Resp(ART.get(path, []))
md.SESSION.get = fake_get
md.sgdb_search = lambda name, key, year=None: {"id": 1, "name": "Deathbound"}
md.steam_search_app_id = lambda *a, **k: 1277130
db.set_setting("trailer_auto_fetch", "false"); db.set_setting("steam_store_auto_fill", "false")
db.set_setting("protondb_auto_fetch", "false")
db.upsert_category("PC", "PC")
def run(folder):
    gid = db.upsert_game(folder, "/nas/PC/" + folder, folder, "folder", None, 1, "portable", "PC")
    calls.clear()
    md.fetch_metadata_for_game(gid, "K", "", "", "alternate")
    return db.get_game(gid)

# duplicate entry 1 has nothing; the Steam-linked entry has all three
ART.update({"grids/steam/1277130": [{"url": "c.png"}], "heroes/steam/1277130": [{"url": "h.png"}],
            "logos/steam/1277130": [{"url": "l.png"}]})
g = run("Deathbound")
check("art-less SGDB entry: cover/hero/logo come via Steam App ID",
      (g["cover_url"], g["hero_url"], g["logo_url"]), ("c.png", "h.png", "l.png"))
check("…and the SGDB match itself is kept", g["sgdb_id"], 1)

# only the hero is missing under the matched id → only the hero is filled; found art kept
ART.clear()
ART.update({"grids/game/1": [{"url": "own_c.png"}], "logos/game/1": [{"url": "own_l.png"}],
            "grids/steam/1277130": [{"url": "c.png"}], "heroes/steam/1277130": [{"url": "h.png"}]})
g = run("Deathbound Two")
check("partial: own cover/logo kept, missing hero filled",
      (g["cover_url"], g["hero_url"], g["logo_url"]), ("own_c.png", "h.png", "own_l.png"))

# everything found under the matched id → no Steam lookups at all
ART.clear()
ART.update({"grids/game/1": [{"url": "a"}], "heroes/game/1": [{"url": "b"}], "logos/game/1": [{"url": "c"}]})
g = run("Deathbound Three")
check("full art: no extra Steam-ID requests", [c for c in calls if "/steam/" in c], [])
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
