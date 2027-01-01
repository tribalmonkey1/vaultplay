import os
import sys
import traceback

from _app_harness import errors, pump, step, exercise_pages, nas, tmp
import db
from core import thread_guard

games, lv = exercise_pages()
step("library tile menus")
try:
    from PyQt6.QtCore import QPoint
    tiles = [t for t in lv.findChildren(object) if hasattr(t, "game_id")] if lv else []
    print("   tiles:", len(tiles))
    for t in tiles[:6]:
        for name in ("_show_context_menu","_on_tile_context_menu","_open_tile_menu","show_context_menu"):
            f = getattr(lv, name, None)
            if f:
                try: f(t.game_id, QPoint(0,0))
                except TypeError:
                    try: f(t, QPoint(0,0))
                    except Exception: errors.append(traceback.format_exc())
                except Exception: errors.append(traceback.format_exc())
                break
except Exception: errors.append(traceback.format_exc())
pump(0.5)
step("dialogs")
gid = games[0]["id"]
def tryit(label, fn):
    print("   dialog:", label, flush=True)
    try: fn(); pump(0.3)
    except Exception: errors.append(f"[{label}]\n"+traceback.format_exc())
from ui.install.uninstall_dialog import UninstallDialog
tryit("uninstall", lambda: UninstallDialog("x", str(nas), str(tmp), files_block="Also used by Y.", prefix_block=None).exec())
from ui.catalog.edit_metadata_dialog import EditMetadataDialog
tryit("edit metadata", lambda: EditMetadataDialog(gid).exec())
from ui.install.install_dialog import InstallDialog
tryit("install dialog", lambda: InstallDialog(dict(db.get_game(gid))).exec())
from ui.install.locate_game_dialog import LocateGameDialog
tryit("locate", lambda: LocateGameDialog(dict(db.get_game(gid))).exec())
from ui.wishlist.wishlist_dialog import WishlistItemDialog
tryit("wishlist", lambda: WishlistItemDialog().exec())
import ui.install.cogwheel_menu as cm
CW=[c for n,c in vars(cm).items() if isinstance(c,type) and n in ("ManageInstallDialog","CogwheelDialog","CogwheelMenuDialog") or (n.endswith("Dialog") and "game" in str(getattr(c.__init__,"__code__",None) and c.__init__.__code__.co_varnames[:2]))]
print("   cogwheel classes:", [c.__name__ for c in CW])
for gg in games:
    for C in CW:
        tryit("%s %s/%s" % (C.__name__, gg["category"], gg["folder_name"]), lambda C=C, gg=gg: C(dict(db.get_game(gg["id"]))).exec())
from PyQt6.QtGui import QContextMenuEvent
from PyQt6.QtCore import QPoint
tiles=[t for t in lv.findChildren(object) if hasattr(t,"contextMenuEvent") and hasattr(t,"game_id")]
for t in tiles:
    tryit("ctxmenu %s" % t.game_id, lambda t=t: t.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(5,5), QPoint(5,5))))
    tryit("click %s" % t.game_id, lambda t=t: (t.clicked.emit(t.game_id, __import__("PyQt6.QtCore",fromlist=["Qt"]).Qt.KeyboardModifier.NoModifier) if hasattr(t,"clicked") else None))
print("pump..",flush=True); pump(1)
print("shutdown..",flush=True); thread_guard.shutdown_all(); print("done",flush=True)
print("\n==== ERRORS:", len(errors))
seen=set()
for e in errors:
    k=e.strip().splitlines()[-1][:200]
    if k in seen: continue
    seen.add(k); print("-"*60); print(e[-2500:])
sys.stdout.flush(); os._exit(0)
