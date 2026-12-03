import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
exec(open(_os.path.join(_HERE, "_app_harness.py")).read())
import db
w._load_library(); pump(0.3)
sb=w.sidebar; it=sb.items["missing"]; lv=w.library_view
print("none missing -> entry visible:", it.parentWidget().isVisible())
gid=[g["id"] for g in db.get_games_for_library()][0]
db.set_game_missing_from_nas(gid, True); w._load_library(); pump(0.3)
print("one missing  -> visible:", it.parentWidget().isVisible(), "count pill:", it.count_w.text(), it._pill_kind())
sb._on_item_clicked("missing"); pump(0.3)
print("viewing      -> title:", lv.page_title.text(), "| shown:", [g["id"] for g in lv._filtered_games()], "expect", [gid])
sb.grab().save(_os.path.join(str(tmp), "sidebar_missing.png"))
db.set_game_missing_from_nas(gid, False); w._load_library(); pump(0.5)
print("found again  -> visible:", it.parentWidget().isVisible(), "| active now:", [k for k,i in sb.items.items() if i.active], "| title:", lv.page_title.text())
print("ERRORS:", len(errors))
sys.stdout.flush(); os._exit(0)
