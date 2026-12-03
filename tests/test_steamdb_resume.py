import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
import sys,os,tempfile; t=tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t,VAULTPLAY_DB_PATH=t+'/v.db',HOME=t)
sys.path.insert(0,_SRC); import db; db.init_db()
import steamdb_patches as sp, request_pacing as rp
rp.HOST_GAP_SECONDS=0; rp.GLOBAL_GAP_SECONDS=0
from datetime import datetime, timedelta, timezone
ok=True
def check(label, got, want):
    global ok
    good = got==want; ok &= good
    print(("PASS " if good else "FAIL ")+label, "" if good else f"got={got!r} want={want!r}")
for i in range(10):
    g=db.upsert_game(f"Game {i:02d}",f"/nas/PC/{i}",f"Game {i:02d}","folder",None,1,"portable","PC")
    with db.get_connection() as c: c.execute("INSERT INTO metadata (game_id, steam_app_id) VALUES (?,?)",(g,100+i))
    db.record_scanned_nas_version(g,f"g Build {i}.rar",None,str(i),None,None)
def advance(hours):
    """Pretend time passed: shift every stored fetch time and the cooldown back."""
    with db.get_connection() as c:
        for k,v in c.execute("SELECT key,value FROM settings WHERE key LIKE 'steamdb_feed_checked.%'").fetchall():
            when,_,n=v.partition("|")
            c.execute("UPDATE settings SET value=? WHERE key=?",((datetime.fromisoformat(when)-timedelta(hours=hours)).isoformat()+"|"+n,k))
    db.set_setting(sp.COOLDOWN_SETTING,"")
calls=[]
def limited(appid):
    calls.append(appid)
    if len(today)>=4: raise sp.RateLimited(3600)
    today.append(appid)
    return [{"build":"1","version":"1.0","title":""}]     # names a version -> due again daily
sp.fetch_feed=limited
seen=set(); days=[]
for day in range(1,7):
    today=[]; sp.sync(); seen|=set(today); days.append(today[:]); advance(24)
for d,x in enumerate(days,1): print(f"day {d}: fetched {x}")
check("every app fetched within 3 days", set(days[0]+days[1]+days[2]), set(range(100,110)))
check("no app starved: every app re-fetched by day 6", set(days[3]+days[4]+days[5]) , set(range(100,110)))
# failing feed moves to the back, retried after 6h not first every run
for i in range(10): db.set_setting(sp._setting_key(100+i),"")
def failing(appid):
    calls.append(appid); return None if appid==100 else []
sp.fetch_feed=failing; calls.clear(); sp.sync()
order1=list(calls); calls.clear(); advance(7); sp.sync()
check("failed app 100 retried after 6h", 100 in calls, True)
advance(1); calls.clear(); sp.sync()
check("...but not again an hour later", 100 in calls, False)
print("ALL PASS" if ok else "SOME FAILED")
