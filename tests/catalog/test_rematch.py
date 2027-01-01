import sys,os,tempfile; t=tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t,VAULTPLAY_DB_PATH=t+'/v.db',HOME=t,QT_QPA_PLATFORM="offscreen")
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db
db.init_db()
from catalog import metadata as md
ok=True
def check(label, got, want):
    global ok
    good = got==want; ok &= good
    print(("PASS " if good else "FAIL ")+label, "" if good else f"got={got!r} want={want!r}")
db.set_setting("steam_store_auto_fill","false"); db.set_setting("protondb_auto_fetch","false")
db.set_setting("trailer_auto_fetch","false")
md.sgdb_get_art_by_steam = lambda *a: {}
md.sgdb_game_by_steam = lambda *a: None
def mk(folder):
    g=db.upsert_game(folder,f"/nas/PC/{folder}",folder,"folder",None,1,"portable","PC")
    db.upsert_metadata(g,{"sgdb_id":999,"steam_app_id":3219630,"title":"GAME","cover_url":"http://x/game-cover.png","hero_url":"http://x/game-hero.png","screenshots":["http://x/s.png"]})
    with db.get_connection() as c: c.execute("UPDATE metadata SET protondb_tier='gold', protondb_reports=12 WHERE game_id=?",(g,))
    return g
M=lambda g: dict(db.get_connection().execute("SELECT title, sgdb_id, steam_app_id, cover_url, hero_url, protondb_tier, user_edited FROM metadata WHERE game_id=?",(g,)).fetchone())
# 1. refresh finds the right game
bg3=mk("game-baldurs.gate.iii-(89470)")
db.set_metadata_user_edited(bg3, True)
md.sgdb_search=lambda name,key: {"id":123,"name":"Baldur's Gate 3"} if "baldurs gate iii" in name else None
md.sgdb_get_art=lambda sid,key,style: {"cover_url":"http://x/bg3.png"} if sid==123 else {}
md.steam_search_app_id=lambda name, also=None, **k: 1086940 if "Baldur" in name else None
check("re-matched", md.fetch_metadata_for_game(bg3,"key","","","alternate",rematch=True), True)
m=M(bg3)
check("title/ids replaced", (m["title"],m["sgdb_id"],m["steam_app_id"]), ("Baldur's Gate 3",123,1086940))
check("old art gone (new cover, old hero cleared)", (m["cover_url"],m["hero_url"]), ("http://x/bg3.png",None))
check("old ProtonDB rating cleared", m["protondb_tier"], None)
check("user_edited reset", m["user_edited"], 0)
# 2. refresh finds nothing
doom=mk("game-doom.the.dark.ages-(60827)")
check("no match keeps current metadata", md.fetch_metadata_for_game(doom,"key","","","alternate",rematch=True), False)
m=M(doom)
check("existing title kept", m["title"], "GAME")
check("existing ids/art kept", (m["sgdb_id"],m["steam_app_id"],m["cover_url"]), (999,3219630,"http://x/game-cover.png"))
# 3. same game, no new art -> your art kept
md.sgdb_search=lambda name,key: {"id":123,"name":"Baldur's Gate 3"}
md.sgdb_get_art=lambda sid,key,style: {}
db.upsert_metadata(bg3,{"sgdb_id":123,"steam_app_id":1086940,"title":"Baldur's Gate 3","cover_url":"file:///my-own.png"})
md.fetch_metadata_for_game(bg3,"key","","","alternate")
check("same match keeps your picked art", M(bg3)["cover_url"], "file:///my-own.png")
# 4. mismatch finder
from ui.catalog.match_review_dialog import find_mismatches
good=db.upsert_game("Crysis Warhead","/nas/PC/cw","Crysis Warhead","folder",None,1,"portable","PC")
db.upsert_metadata(good,{"title":"Crysis Warhead"})
g2=mk("game-saints.row.2-(9656)")
edited=mk("command and conquer generals deluxe edition"); db.set_metadata_user_edited(edited, True)
found={r["id"]:(round(s,2), r["user_edited"]) for r,s in find_mismatches()}
check("GAME tiles listed", g2 in found, True)
check("good match not listed", good in found or bg3 in found, False)
check("edited game listed but flagged", found.get(edited,(0,0))[1], 1)
print("ALL PASS" if ok else "SOME FAILED")
