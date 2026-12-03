import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
import sys,os,tempfile; t=tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t,VAULTPLAY_DB_PATH=t+'/v.db',HOME=t)
sys.path.insert(0,_SRC); import db; db.init_db()
ok=True
def check(label, got, want):
    global ok
    good = got==want; ok &= good
    print(("PASS " if good else "FAIL ")+label, "" if good else f"got={got!r} want={want!r}")
g=db.upsert_game("G","/nas/PC/G","G","folder",None,1,"portable","PC")
site=db.get_or_create_version_site_by_base_url("https://site.example", label="S", suffix="-dl", auto_track=True)
tid=db.add_version_tracker(g, site["id"], "/g")["id"]
T=lambda: tuple(db.get_trackers_for_game(g)[0][k] for k in ("dotted_version","plain_version","date_version","last_status"))
db.update_version_tracker_result(tid,"ok",dotted_version="144.5")
db.update_version_tracker_result(tid,"ok",dotted_version="2.5")
check("lower reading replaces wrong value", T(), ("2.5",None,None,"ok"))
db.update_version_tracker_result(tid,"ok",dotted_version="2.6",plain_version="123")
db.update_version_tracker_result(tid,"ok",dotted_version="2.6")
check("value page no longer shows is cleared", T(), ("2.6",None,None,"ok"))
db.update_version_tracker_result(tid,"no_match")
check("no_match keeps values", T(), ("2.6",None,None,"no_match"))
db.update_version_tracker_result(tid,"error",error_msg="timeout")
check("error keeps values", T(), ("2.6",None,None,"error"))
db.update_version_tracker_result(tid,"ok",version_codes=["99999"])
check("unresolved code-only reading keeps values", T(), ("2.6",None,None,"ok"))
# linked-version URL respects manual trackers (no doubled suffix)
tid2=db.add_version_tracker(g, site["id"], "/g-dl", is_manual=True)["id"]
db.update_version_tracker_result(tid2,"ok",plain_version="500")
db.link_version_pair(g,"3.0","500")
best=db.get_best_versions_for_game(g)
check("linked build wins as version", best["dotted"], "3.0")
check("its URL has no doubled suffix", best["dotted_url"], "https://site.example/g-dl")
# formula (non-manual) tracker URL gets the suffix
g2=db.upsert_game("H","/nas/PC/H","H","folder",None,1,"portable","PC")
t3=db.add_version_tracker(g2, site["id"], "/h")["id"]; db.update_version_tracker_result(t3,"ok",dotted_version="1.0")
check("formula URL keeps suffix", db.get_best_versions_for_game(g2)["dotted_url"], "https://site.example/h-dl")
print("ALL PASS" if ok else "SOME FAILED")
