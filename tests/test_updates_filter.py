import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
exec(open(_os.path.join(_HERE, "_app_harness.py")).read())
import db
gids=[g["id"] for g in db.get_games_for_library()][:3]
print("games:", len(db.get_games_for_library()))
g=gids[0]
db.record_scanned_nas_version(g,"x v1.0.rar","1.0",None,None,None)
site=db.get_or_create_version_site_by_base_url("https://site.example", label="S", suffix="", auto_track=True)
db.add_version_tracker(g, site["id"], "/x")
tid=db.get_trackers_for_game(g)[0]["id"]
db.update_version_tracker_result(tid,"ok",dotted_version="1.1")
w._load_library(); pump(0.5)
print("sidebar count:", w.sidebar.items["updates"]._count if hasattr(w.sidebar.items["updates"],"_count") else w.sidebar.items["updates"].text() if hasattr(w.sidebar.items["updates"],"text") else "?")
w.sidebar._on_item_clicked("updates"); pump(0.5)
lv=w.library_view
print("title:", lv.page_title.text(), "| shown:", [x["id"] for x in lv._filtered_games()], "expect", [g])
w._on_notification_navigate("version_update", None); pump(0.3)
print("after notif nav still updates:", w.sidebar.items["updates"].active, lv.page_title.text())
w.sidebar.grab().save(_os.path.join(str(tmp), "sidebar.png"))
print("ERRORS:", len(errors) if "errors" in dir() else "?")
sys.stdout.flush(); os._exit(0)
