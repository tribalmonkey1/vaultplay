import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
import os, sys, tempfile
from pathlib import Path
tmp=Path(tempfile.mkdtemp())
os.environ.update(HOME=str(tmp), VAULTPLAY_CONFIG_DIR=str(tmp/"cfg"), VAULTPLAY_DB_PATH=str(tmp/"cfg/v.db"))
(tmp/"cfg").mkdir()
sys.path.insert(0,_SRC)
import db, scan_reconcile as sr; db.init_db()
nas=tmp/"nas"; pc=nas/"PC"
def mk(folder, *files):
    d=pc/folder; d.mkdir(parents=True, exist_ok=True)
    for f in files: (d/f).write_bytes(b"x"*50)
mk("Alan Wake Remastered","awr.part1.rar","awr.part2.rar"); mk("Balatro","b.zip"); mk("Doom","d.zip"); mk("Hades","h.zip")
db.set_setting("nas_path",str(nas))
def scan():
    r=sr.scan_and_reconcile(str(nas)); return r
def rows(): return sorted((g["folder_name"], g["id"], bool(g["missing_from_nas"])) for g in db.get_all_games())
ok=True
def check(label, cond):
    global ok; ok&=bool(cond); print(("PASS " if cond else "FAIL ")+label)
scan()
aw=[g for g in db.get_all_games() if g["folder_name"]=="Alan Wake Remastered"][0]["id"]
# user data on the original: playtime + collection + manual version
db.add_playtime(aw, 30) if hasattr(db,"add_playtime") else None
with db.get_connection() as c: c.execute("INSERT OR REPLACE INTO game_state(game_id, playtime_minutes) VALUES(?,30)",(aw,))
db.create_collection_with_game("To play", aw)
db.set_nas_version_manual(aw,"1.7","123456")
# 1) rename folder -> v2.4
(pc/"Alan Wake Remastered").rename(pc/"Alan Wake Remastered v2.4")
r=scan()
print("  ", rows(), "reconcile:", r.get("reconcile"), "new:", r.get("new"))
g=db.get_game(aw)
check("rename keeps original id + new folder", g and g["folder_name"]=="Alan Wake Remastered v2.4")
check("only one Alan Wake row", sum(1 for x in rows() if x[0].startswith("Alan"))==1)
check("not counted as a new game", r.get("new")==0 and aw not in (r.get("new_game_ids") or []))
check("playtime + collection kept", (g["playtime_minutes"]==30) and aw in db.get_game_ids_in_collection(db.get_collections_for_tile_menu()[0]["id"]))
check("new folder version replaced manual", db.get_nas_version_info(aw)["dotted"]=="2.4" and not db.get_nas_version_info(aw)["manual"])
# 2) rename back + versioned archives
(pc/"Alan Wake Remastered v2.4").rename(pc/"Alan Wake Remastered")
for p in (pc/"Alan Wake Remastered").iterdir(): p.rename(p.with_name(p.name.replace("awr","Alan Wake Remastered v3.0")))
r=scan()
check("rename back + v3.0 archive: same id, v3.0", db.get_game(aw)["folder_name"]=="Alan Wake Remastered" and db.get_nas_version_info(aw)["dotted"]=="3.0")
check("still one Alan Wake row", sum(1 for x in rows() if x[0].startswith("Alan"))==1)
# 3) ghost left by the old version (simulate pre-fix duplicate): add a row whose folder doesn't exist
gid=db.upsert_game("Alan Wake Remastered v2.4", str(pc/"Alan Wake Remastered v2.4"), "Alan Wake Remastered","folder",None,1,"portable","PC")
r=scan()
check("pre-fix ghost duplicate removed", db.get_game(gid) is None and r["reconcile"]["ghosts_removed"]==1)
# ghost WITH user data is kept (flagged missing)
gid2=db.upsert_game("Balatro v1.0", str(pc/"Balatro v1.0"), "Balatro","folder",None,1,"portable","PC")
db.set_favorite(gid2, True)
scan()
check("ghost with user data kept, flagged missing", db.get_game(gid2) is not None and db.get_game(gid2)["missing_from_nas"])
# 4) ambiguous: two vanish with same title? not possible in one category; deleted game with no new twin -> just flagged
import shutil; shutil.rmtree(pc/"Doom")
scan()
d=[g for g in db.get_all_games() if g["folder_name"]=="Doom"]
check("deleted game (no rename) stays, flagged missing", d and d[0]["missing_from_nas"])
# 5) different titles are never merged: remove Hades, add Hades II in same scan
hid=[g for g in db.get_all_games() if g["folder_name"]=="Hades"][0]["id"]
shutil.rmtree(pc/"Hades"); mk("Hades II","h2.zip")
scan()
check("Hades -> Hades II not merged", db.get_game(hid) is not None and db.get_game(hid)["folder_name"]=="Hades")
print("ALL PASS" if ok else "SOME FAILED")
