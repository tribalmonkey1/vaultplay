import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
import sys,os,tempfile,time; t=tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t,VAULTPLAY_DB_PATH=t+'/v.db',HOME=t,QT_QPA_PLATFORM="offscreen")
sys.path.insert(0,_SRC); import db; db.init_db()
import request_pacing as rp, version_check as vc, steamdb_patches as sp, version_checker as vk
rp.HOST_GAP_SECONDS=0.3; rp.GLOBAL_GAP_SECONDS=0.05
ok=True
def check(label, got, want):
    global ok
    good = got==want; ok &= good
    print(("PASS " if good else "FAIL ")+label, "" if good else f"got={got!r} want={want!r}")
log=[]   # (time, host, what)
real_wait=rp.wait_turn
def fake_check(row, is_formula_site=False):
    real_wait(row["source_url"]); log.append((time.monotonic(), rp.host_of(row["source_url"]), row["id"]))
    return {"status":"ok","dotted_version":"1.0","plain_version":None,"date_version":None,"error_msg":None,"version_codes":[]}
vc.check_tracker=fake_check
sites=[db.get_or_create_version_site_by_base_url(u, label=u, suffix="", auto_track=False) for u in ("https://www.pcsite.example","https://switch.example","https://other.example")]
games=[]
for i in range(12):
    g=db.upsert_game(f"G{i}",f"/nas/PC/G{i}",f"G{i}","folder",None,1,"portable","PC"); games.append(g)
    with db.get_connection() as c: c.execute("INSERT INTO metadata (game_id, steam_app_id, current_version_dotted) VALUES (?,?,?)",(g,1000+i,"1.0"))
    # 8 trackers on pcsite, 3 on switch, 1 on other — lopsided like a real library
    site = sites[0] if i<8 else sites[1] if i<11 else sites[2]
    db.add_version_tracker(g, site["id"], f"/g{i}")
feed_games=set(games[:3])   # three games get SteamDB feeds (their trackers are empty -> candidates)
def fake_fetch(appid):
    real_wait(sp.FEED_URL.format(appid=appid)); log.append((time.monotonic(),"steamdb.info",f"feed{appid}"))
    return []
sp.fetch_feed=fake_fetch
from PyQt6.QtCore import QCoreApplication; app=QCoreApplication([])
w=vk.VersionCheckWorker(); res=[]
w.finished.connect(lambda *a: res.append(a))
rp._reset_for_tests(); t0=time.monotonic(); w.run(); el=time.monotonic()-t0
hosts=[h for _,h,_ in log]
print("order:", " ".join(h.split(".")[0] for h in hosts), f"({el:.1f}s)")
feeds=[x for x in log if str(x[2]).startswith("feed")]
check("all 12 trackers checked", res[0][1], 12)
check("SteamDB feeds fetched (empty-tracker games)", len(feeds)>0, True)
same=[hosts[i]==hosts[i+1] for i in range(len(hosts)-1)]
gaps=[]
last={}
for tm,h,_ in log:
    if h in last: gaps.append(tm-last[h])
    last[h]=tm
check("no site hit faster than its gap", min(gaps)>=rp.HOST_GAP_SECONDS-0.01, True)
diff_first=[hosts[i]!=hosts[i+1] for i in range(min(8,len(hosts)-1))]
check("first requests alternate between sites", all(diff_first), True)
# feed before its game's tracker
pos={x[2]:i for i,x in enumerate(log)}
tr_ids={tr["game_id"]:tr["id"] for tr in db.get_all_trackers()}
order_ok=all(pos[f"feed{1000+games.index(g)}"] < pos[tr_ids[g]] for g in games if f"feed{1000+games.index(g)}" in pos)
check("each game's feed read before its tracker", order_ok, True)
# naive timing for comparison: old way = 0.5s fixed (scaled 0.05) but per-host would be forced to 0.3 for 8 pcsite in a row
check(f"run time near the busiest site's minimum ({el:.2f}s)", el < (8*rp.HOST_GAP_SECONDS)+1.0, True)
# 429 mid-run: SteamDB dropped, trackers continue
log.clear(); db.set_setting(sp.COOLDOWN_SETTING,"")
with db.get_connection() as c: c.execute("UPDATE version_trackers SET dotted_version=NULL")
for i in range(12): db.set_setting(sp._setting_key(1000+i),"")
n=[0]
def limited(appid):
    n[0]+=1
    if n[0]==2: raise sp.RateLimited(3600)
    log.append((time.monotonic(),"steamdb.info",f"feed{appid}")); return []
sp.fetch_feed=limited
res.clear(); rp._reset_for_tests(); w.run()
check("429: SteamDB stops after 2 tries", n[0], 2)
check("429: every tracker still checked", res[0][1], 12)
# Rotation unit: held-back job doesn't block its site; deadlock-free
rot=rp.Rotation([("a",1),("a",2),("b",3)], host=lambda j:j[0], ready=lambda j: j[1]!=1)
check("held-back job skipped, then run last", [j[1] for j in rot], [2,3,1])
print("ALL PASS" if ok else "SOME FAILED")
