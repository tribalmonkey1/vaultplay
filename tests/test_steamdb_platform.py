import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
import sys,os,tempfile; t=tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t,VAULTPLAY_DB_PATH=t+'/v.db',HOME=t)
sys.path.insert(0,_SRC); import db; db.init_db()
from db import schema
ok=True
def check(label, got, want):
    global ok
    good = got==want; ok &= good
    print(("PASS " if good else "FAIL ")+label, "" if good else f"got={got!r} want={want!r}")
def game(name, cat, platform):
    if platform:
        db.upsert_category(cat, cat); db.set_category_platform(cat, platform)
    gid=db.upsert_game(name,f"/nas/{cat}/{name}",name,"folder",None,1,"portable",cat)
    with db.get_connection() as c: c.execute("INSERT INTO metadata (game_id, steam_app_id) VALUES (?,4242)",(gid,))
    db.record_scanned_nas_version(gid,f"{name} v1.0.rar","1.0",None,None,None)
    return gid
pc=game("PcGame","PC","pc"); sw=game("SwGame","Switch","switch"); ps=game("PsGame","PS4","ps4"); unc=game("NoCat","Misc",None)
names={r["title"] for r in db.get_steamdb_link_candidates()}
check("PC + uncategorized are candidates", {"PcGame","NoCat"} <= names, True)
check("Switch and PS4 are not", {"SwGame","PsGame"} & names, set())
# source tag
db.link_version_pair(pc,"1.0","26000000",keep_existing=True,source="steamdb")
db.link_version_pair(pc,"0.9","25000000")
with db.get_connection() as c: rows=dict(c.execute("SELECT plain_value, source FROM version_equivalences WHERE game_id=?",(pc,)).fetchall())
check("steamdb pairs tagged, others not", rows, {"26000000":"steamdb","25000000":None})
# simulate yesterday's pollution, then re-run the one-time cleanup
for plain in ("26978849","27061036","65536","131072"):
    db.link_version_pair(sw,"1.0."+plain[-1],plain)
with db.get_connection() as c: c.execute("DELETE FROM settings WHERE key='migr_console_steam_pairs_v1'")
schema._ensure_equivalence_source()
with db.get_connection() as c:
    left=sorted(r[0] for r in c.execute("SELECT plain_value FROM version_equivalences WHERE game_id=?",(sw,)))
    pc_left=c.execute("SELECT COUNT(*) FROM version_equivalences WHERE game_id=?",(pc,)).fetchone()[0]
check("Switch: Steam builds removed, update numbers kept", left, ["131072","65536"])
check("PC pairs untouched", pc_left, 2)
db.link_version_pair(sw,"9.9","12345")
schema._ensure_equivalence_source()
with db.get_connection() as c: n=c.execute("SELECT COUNT(*) FROM version_equivalences WHERE game_id=? AND plain_value='12345'",(sw,)).fetchone()[0]
check("cleanup runs only once", n, 1)
print("ALL PASS" if ok else "SOME FAILED")
