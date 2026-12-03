import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
exec(open(_os.path.join(_HERE, "_app_harness.py")).read())
import db
from PyQt6.QtWidgets import QLabel
g=[x["id"] for x in db.get_games_for_library()][0]
db.record_scanned_nas_version(g,"x v1.0.rar","1.0",None,None,None)
site=db.get_or_create_version_site_by_base_url("https://site.example", label="S", suffix="", auto_track=True)
tid=db.add_version_tracker(g, site["id"], "/x")["id"]; db.update_version_tracker_result(tid,"ok",dotted_version="1.1")
w._load_library(); pump(0.5)
sb=w.sidebar
it=sb.items["installed"]; it.set_focused(True); pump(0.1)
print("updates pill:", sb.items["updates"].count_w.text(), sb.items["updates"]._pill_kind(), "| zero-count pill hidden:", not sb.items["favorites"].count_w.isVisible())
bad=[c for c in sb.findChildren(QLabel) if "border-radius" in (c.styleSheet() or "") and c.objectName()!="sb_pill"]
print("labels with their own rounded border (old leak):", len(bad))
img=sb.grab(); img.save(_os.path.join(str(tmp), "sidebar_b.png")); print("size", img.width(), img.height(), "ERRORS:", len(errors))
sys.stdout.flush(); os._exit(0)
