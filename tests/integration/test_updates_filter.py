import os
import sys
from _app_harness import errors, pump, w, tmp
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
from unittest.mock import patch
game = next(row for row in lv._all_games if row["id"] == g)
with patch.object(db, "get_connection", side_effect=AssertionError("per-tile query")):
    assert "1.1" in lv._update_strip_text(game, enabled=lv._show_update_versions)
db.set_setting("tile_version_updates", "false")
lv._rebuild()
assert lv._update_strip_text(game, enabled=lv._show_update_versions) == ""
print("title:", lv.page_title.text(), "| shown:", [x["id"] for x in lv._filtered_games()], "expect", [g])
w._on_notification_navigate("version_update", None); pump(0.3)
print("after notif nav still updates:", w.sidebar.items["updates"].active, lv.page_title.text())
w.sidebar.grab().save(os.path.join(str(tmp), "sidebar.png"))
print("ERRORS:", len(errors) if "errors" in dir() else "?")
sys.stdout.flush(); os._exit(0)
