import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
import sys,os,tempfile; t=tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t,VAULTPLAY_DB_PATH=t+'/v.db',HOME=t)
sys.path.insert(0,_SRC); import db; db.init_db()
import steamdb_patches as sp, version_check as vc
ok=True
def check(label, got, want):
    global ok
    good = got==want; ok &= good
    print(("PASS " if good else "FAIL ")+label, "" if good else f"got={got!r} want={want!r}")
FEED = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>SteamDB Builds for Phantom Blade Zero</title>
<item><title>Phantom Blade Zero — Patch Notes (Version 1.0304629)</title><link>https://steamdb.info/patchnotes/26936481/</link><guid>https://steamdb.info/patchnotes/26936481/</guid><pubDate>Sat, 28 Nov 2026 05:37:00 +0000</pubDate></item>
<item><title>Phantom Blade Zero — Patch Notes (Version 1.0302256)</title><link>https://steamdb.info/patchnotes/26367565/</link></item>
<item><title>Reason and Madness</title><link>https://steamdb.info/patchnotes/26266538/</link></item>
<item><title>Phantom Blade Zero update for 27 October 2026</title><guid isPermaLink="false">https://steamdb.info/patchnotes/26213077/</guid></item>
<item><title>Bad item, no build</title><link>https://example.com/x</link></item>
</channel></rss>"""
items = sp.parse_feed(FEED)
check("parse builds", [i["build"] for i in items], ["26936481","26367565","26266538","26213077"])
check("parse versions", [i["version"] for i in items], ["1.0304629","1.0302256",None,None])
check("bad xml -> []", sp.parse_feed("<html>cloudflare"), [])

def game(name):
    gid=db.upsert_game(name,f"/nas/PC/{name}",name,"folder",None,1,"portable","PC")
    with db.get_connection() as c:
        c.execute("INSERT INTO metadata (game_id, steam_app_id) VALUES (?,2272360) ON CONFLICT(game_id) DO UPDATE SET steam_app_id=2272360",(gid,))
    return gid
g=game("PBZ")
db.record_scanned_nas_version(g,"PBZ/pbz Build 26367565.rar",None,"26367565",None,None)
g_both=game("Both")
db.record_scanned_nas_version(g_both,"Both/b v1.2 Build 99.rar","1.2","99",None,None)
cands={r["game_id"] for r in db.get_steamdb_link_candidates()}
check("candidates: build-only yes, full pair no", (g in cands, g_both in cands), (True, False))

sp.fetch_feed = lambda appid: items
fetched, added = sp.sync()
check("sync links pairs", (fetched, added), (1, 2))
check("throttled on 2nd run", sp.sync(), (0, 0))
check("build-only NAS now has version", db.fill_version_equivalents(g, db.get_nas_version(g))["dotted"], "1.0302256")
# user pair is never overwritten
db.link_version_pair(g, "9.9", "26936481")
db.link_version_pair(g, "1.0304629", "26936481", keep_existing=True)
check("existing pair kept", db.fill_version_equivalents(g, {"plain":"26936481"})["dotted"], "9.9")
db.link_version_pair(g, "1.0304629", "26936481")  # restore

# tracker reporting a code only
check("find_versions code", [x for x in vc.find_versions("<h1>Phantom Blade Zero v302256-17280</h1>") if x[1]=="code"], [("302256","code")])
check("resolve code", db.resolve_version_code(g,"302256"), ("1.0302256","26367565"))
check("short code no match", db.resolve_version_code(g,"2256"), None)
site=db.get_or_create_version_site_by_base_url("https://site.example", label="S", suffix="", auto_track=True)
tid=db.add_version_tracker(g, site["id"], "/pbz")
tid = tid if isinstance(tid,int) else db.get_trackers_for_game(g)[0]["id"]
db.update_version_tracker_result(tid,"ok",version_codes=["302256"])
tr=db.get_trackers_for_game(g)[0]
check("tracker code -> version+build", (tr["dotted_version"],tr["plain_version"]), ("1.0302256","26367565"))
ids=db.get_game_update_ids()
check("no update when tracker = NAS", g in ids["tracker"], False)
db.update_version_tracker_result(tid,"ok",version_codes=["304629","17280"])
check("newer code -> update available", g in db.get_game_update_ids()["tracker"], True)
# bulk filter agrees with per-game compare
best=db.get_best_versions_for_game(g); nas=db.get_nas_version(g)
check("bulk == per-game", db.compare_version_dicts(g,best,nas)>0, True)
# NAS newer than installed via a linked version
db.record_install(g,"/tmp/pbz",None,"portable","","","native")
db.set_installed_version_manual(g,"1.0302256",None)
db.record_scanned_nas_version(g,"PBZ/pbz Build 26936481.rar",None,"26936481",None,None)
check("NAS newer via link (bulk)", g in db.get_game_update_ids()["nas"], True)
check("NAS newer via link (per-game)", db.nas_newer_than_installed(g), True)
# app-comments filter
html='<div class="title">Game v1.3</div><div class="app-comments app-comments__strict"><div class="app-comment"><span>v1.9 when</span></div></div><div class="x app-comments-foo">v2.0</div>'
check("app-comments removed", vc.find_versions(html), [("1.3","dotted")])
print("ALL PASS" if ok else "SOME FAILED")
