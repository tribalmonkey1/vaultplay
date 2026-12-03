import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
import sys,os,tempfile,time,threading; t=tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t,VAULTPLAY_DB_PATH=t+'/v.db',HOME=t)
sys.path.insert(0,_SRC); import db; db.init_db()
import steamdb_patches as sp, version_check as vc
sp.FEED_DELAY_SECONDS=0
ok=True
def check(label, got, want):
    global ok
    good = got==want; ok &= good
    print(("PASS " if good else "FAIL ")+label, "" if good else f"got={got!r} want={want!r}")
def game(name, appid):
    gid=db.upsert_game(name,f"/nas/PC/{name}",name,"folder",None,1,"portable","PC")
    with db.get_connection() as c:
        c.execute("INSERT INTO metadata (game_id, steam_app_id) VALUES (?,?) ON CONFLICT(game_id) DO UPDATE SET steam_app_id=excluded.steam_app_id",(gid,appid))
    return gid
site=db.get_or_create_version_site_by_base_url("https://s.example", label="S", suffix="", auto_track=True)
def tracker(g, **v):
    tid=db.add_version_tracker(g, site["id"], f"/{g}")["id"]
    if v: db.update_version_tracker_result(tid,"ok",**v)
# candidate cases
a=game("NasBuildOnly",1); db.record_scanned_nas_version(a,"a Build 5.rar",None,"5",None,None)
b=game("FullPair",2);     db.record_scanned_nas_version(b,"b v1.0 Build 5.rar","1.0","5",None,None); tracker(b,dotted_version="1.1")
c=game("SameBucket",3);   db.record_scanned_nas_version(c,"c v1.0.rar","1.0",None,None,None)
d=game("CrossBucket",4);  db.record_scanned_nas_version(d,"d v1.0.rar","1.0",None,None,None)
e=game("EmptyTracker",5); db.record_scanned_nas_version(e,"e v1.0 Build 9.rar","1.0","9",None,None); tracker(e)
f=game("NoNasTracker",6); tracker(f,dotted_version="2.0")
s1=game("SharedA",7); db.record_scanned_nas_version(s1,"s Build 5.rar",None,"5",None,None)
s2=game("SharedB",7); db.record_scanned_nas_version(s2,"s2 Build 6.rar",None,"6",None,None)
# c: NAS dotted-only is one-sided too -> candidate by rule 1. Make c's tracker same bucket and NAS full to test rule 3 properly:
db.record_scanned_nas_version(c,"c v1.0 Build 1.rar","1.0","1",None,None); tracker(c,dotted_version="1.1")
db.record_scanned_nas_version(d,"d v1.0 Build 1.rar","1.0","1",None,None)
db.set_nas_version_manual(d,"1.0",None) if hasattr(db,"set_nas_version_manual") else None
names={r["title"] for r in db.get_steamdb_link_candidates()}
print("candidates:", sorted(names))
check("full pair + same-bucket tracker skipped", {"FullPair","SameBucket"} & names, set())
check("build-only NAS, empty tracker, shared app included", {"NasBuildOnly","EmptyTracker","SharedA","SharedB"} <= names, True)
check("tracker but no NAS version skipped", "NoNasTracker" in names, False)
# dedupe + versions-aware refresh
calls=[]
def fake(appid):
    calls.append(appid)
    return [{"build":"5","version":"1.0","title":""},{"build":"6","version":"1.1","title":""}] if appid==7 else [{"build":"9","version":None,"title":""}]
sp.fetch_feed=fake
fetched,added=sp.sync()
check("each app fetched once", sorted(calls), sorted(set(calls)))
check("shared app linked to both games", (db.fill_version_equivalents(s1,{"plain":"5"})["dotted"], db.fill_version_equivalents(s2,{"plain":"6"})["dotted"]), ("1.0","1.1"))
calls.clear(); sp.sync(); check("nothing refetched right away", calls, [])
from datetime import datetime, timedelta, timezone
old=(datetime.now(timezone.utc)-timedelta(days=2)).isoformat(timespec="seconds")
for app in (1,7): db.set_setting(sp._setting_key(app), old+"|"+("2" if app==7 else "0"))
calls.clear(); sp.sync()
check("after 2 days: feed with versions refetched, no-version feed waits a week", sorted(calls), [7])
# 429 stops the run and sets a cooldown
for app in (1,5,7): db.set_setting(sp._setting_key(app), "")
calls.clear()
def limited(appid):
    calls.append(appid)
    if len(calls)==2: raise sp.RateLimited(3600)
    return []
sp.fetch_feed=limited
sp.sync()
check("stops at first 429", len(calls), 2)
calls.clear(); sp.sync(); check("then skips SteamDB during cooldown", calls, [])
# real HTTP: 429 + Retry-After 3600 returns immediately (shared + SteamDB sessions)
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(429); self.send_header("Retry-After","3600"); self.end_headers()
    def log_message(self,*a): pass
srv=HTTPServer(("127.0.0.1",0),H); threading.Thread(target=srv.serve_forever,daemon=True).start()
url=f"http://127.0.0.1:{srv.server_port}/x"
t0=time.time(); r=vc.check_tracker({"id":None,"source_url":url}); el=time.time()-t0
check(f"tracker page 429 returns fast ({el:.2f}s), status error", (el<5, r["status"]), (True,"error"))
import importlib; importlib.reload(sp); sp.FEED_URL=url+"?a={appid}"
db.set_setting(sp.COOLDOWN_SETTING,"")
sess=sp._get_session(); sess.mount("http://", __import__("requests").adapters.HTTPAdapter(max_retries=0))
t0=time.time()
try: sp.fetch_feed(1); got="no raise"
except sp.RateLimited as e: got=round(e.seconds)
check(f"SteamDB 429 raises at once ({time.time()-t0:.2f}s) with Retry-After", got, 3600)
print("ALL PASS" if ok else "SOME FAILED")
