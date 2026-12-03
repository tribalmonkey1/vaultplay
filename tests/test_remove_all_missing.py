import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
exec(open(_os.path.join(_HERE, "_app_harness.py")).read())
import db
from unittest import mock
from PyQt6.QtWidgets import QMessageBox
w._load_library(); pump(0.3)
lv=w.library_view; sb=w.sidebar; btn=lv.remove_missing_btn
ids=[g["id"] for g in db.get_games_for_library()]
print("total games:", len(ids), "| All Games: button visible:", btn.isVisible())
for g in ids[:3]: db.set_game_missing_from_nas(g, True)
db.record_install(ids[0], "/tmp/x", None, "portable", "", "", "native")
w._load_library(); pump(0.3)
sb._on_item_clicked("missing"); pump(0.3)
print("Missing view: button visible:", btn.isVisible(), "| listed:", len(lv._filtered_games()))
captured={}
def fake_q(parent, title, text, *a, **k):
    captured["text"]=text; return QMessageBox.StandardButton.Yes
# one of the listed games is found again between listing and confirming
db.set_game_missing_from_nas(ids[2], False)
with mock.patch.object(QMessageBox, "question", side_effect=fake_q):
    btn.click(); pump(0.5)
print("dialog mentions 3 games + 1 installed:", "Remove 3 games" in captured.get("text",""), "1 is still installed" in captured.get("text",""))
left={g["id"] for g in db.get_games_for_library()}
print("removed the 2 still missing:", ids[0] not in left and ids[1] not in left, "| kept the one found again:", ids[2] in left)
print("after: entry hidden:", not sb.items["missing"].parentWidget().isVisible(), "| view:", lv.page_title.text(), "| button visible:", btn.isVisible())
print("ERRORS:", len(errors))
sys.stdout.flush(); os._exit(0)
