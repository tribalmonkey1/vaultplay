import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
exec(open(_os.path.join(_HERE, "_app_harness.py")).read())
import db
g=[x["id"] for x in db.get_games_for_library() if x["category"]=="PC"][0]
db.record_scanned_nas_version(g,"x Build 26367565.rar",None,"26367565",None,None)
db.link_version_pair(g,"1.0302256","26367565")
site=db.get_or_create_version_site_by_base_url("https://site.example", label="S", suffix="", auto_track=True)
tid=db.add_version_tracker(g, site["id"], "/x")["id"]
db.update_version_tracker_result(tid,"ok",dotted_version="1.0304629")
w._show_game_detail(g); pump(0.8)
gd=w.game_detail if hasattr(w,"game_detail") else [c for c in w.findChildren(object) if type(c).__name__=="GameDetailView"][0]
card=gd.info_card_layout.parentWidget()
card.grab().save(_os.path.join(str(tmp), "detail_after_split.png"))
print("rows:", gd.info_card_layout.count(), "ERRORS:", len(errors))
sys.stdout.flush(); os._exit(0)
