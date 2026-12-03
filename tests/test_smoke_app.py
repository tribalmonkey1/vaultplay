import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
"""Headless integration smoke test: real MainWindow, fake NAS, no network."""
import os, sys, tempfile, traceback, time, faulthandler
from pathlib import Path
faulthandler.enable()
tmp = Path(tempfile.mkdtemp(prefix="vpsmoke"))
os.environ.update(QT_QPA_PLATFORM="offscreen", HOME=str(tmp/"home"),
                  VAULTPLAY_CONFIG_DIR=str(tmp/"cfg"), VAULTPLAY_DB_PATH=str(tmp/"cfg/vaultplay.db"),
                  VAULTPLAY_CACHE_DIR=str(tmp/"cfg/cache"), XDG_DATA_HOME=str(tmp/"home/.local/share"))
(tmp/"home").mkdir(); (tmp/"cfg").mkdir()
nas = tmp/"nas"
for cat, games in {"PC": ["Final Fantasy IX", "Half-Life 2", "Game $5 Edition"],
                   "PS1": ["Final Fantasy IX", "Crash Bandicoot"]}.items():
    for g in games:
        d = nas/cat/g; d.mkdir(parents=True)
        (d/("setup.exe" if cat=="PC" else f"{g}.chd")).write_bytes(b"x"*1024)
SRC = _SRC
sys.path.insert(0, SRC)
# --- no network ---
import requests
def _nonet(*a, **k): raise requests.ConnectionError("offline (smoke test)")
requests.Session.request = _nonet; requests.request = _nonet
import subprocess
_real_popen = subprocess.Popen
class _NoPopen:
    def __init__(self, *a, **k): self.args=a; self.returncode=0; self.pid=0
    def poll(self): return 0
    def wait(self, *a, **k): return 0
    def communicate(self, *a, **k): return (b"", b"")
    def kill(self): pass
    terminate = kill
subprocess.Popen = _NoPopen
errors = []
def hook(t, v, tb):
    errors.append("".join(traceback.format_exception(t, v, tb)))
sys.excepthook = hook
import threading
threading.excepthook = lambda a: errors.append("".join(traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback)))
import logging
class H(logging.Handler):
    def emit(self, r):
        if r.levelno >= logging.ERROR: errors.append("LOG " + r.name + ": " + r.getMessage() + ("\n"+"".join(traceback.format_exception(*r.exc_info)) if r.exc_info else ""))
logging.basicConfig(level=logging.WARNING); logging.getLogger().addHandler(H())

from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox, QMenu
from PyQt6.QtCore import QTimer, QCoreApplication
app = QApplication(["vaultplay"])
# never block on modal dialogs / menus
QDialog.exec = lambda self: (self.show(), app.processEvents(), self.close(), 0)[-1]
QMessageBox.exec = lambda self: 0
for n in ("warning","information","critical","question"):
    setattr(QMessageBox, n, staticmethod(lambda *a, **k: QMessageBox.StandardButton.No))
QMenu.exec = lambda self, *a, **k: None

def pump(sec=0.5):
    end = time.time()+sec
    while time.time() < end:
        app.processEvents(); time.sleep(0.01)

import db, thread_guard
thread_guard.install()
db.init_db()
db.set_setting("nas_path", str(nas)); db.set_setting("setup_complete", "true"); db.set_setting("first_run_complete","true")
from ui.main_window import MainWindow
step = lambda s: print("==>", s, flush=True)
step("MainWindow"); w = MainWindow(); w.show(); pump(1)
import scanner
step("scan"); res = scanner.scan_nas(str(nas)); print("   scan result keys:", sorted(res)[:12])
for c in db.get_all_categories():
    name = c["folder_name"] if "folder_name" in c.keys() else c[0]
    try: db.set_category_platform(name, "pc" if name=="PC" else "ps1")
    except Exception as e: errors.append(f"set_category_platform {name}: {e}")
res = scanner.scan_nas(str(nas))
games = db.get_all_games(); print("   games:", [(g["category"], g["folder_name"]) for g in games])
lv = getattr(w, "library_view", None) or getattr(w, "library", None)
step("library refresh")
for meth in ("refresh", "reload", "_rebuild"):
    if lv is not None and hasattr(lv, meth):
        try: getattr(lv, meth)(); break
        except TypeError: pass
pump(1)
step("game detail for each game")
for g in games:
    try:
        w._show_game_detail(g["id"])
        pump(0.3)
    except Exception: errors.append(traceback.format_exc())
step("settings pages")
sv = getattr(w, "settings_view", None)
if sv:
    for i in range(sv.nav_list.count() if hasattr(sv, "nav_list") else 12):
        try: sv._show_page(i); pump(0.2)
        except Exception: errors.append(traceback.format_exc())
step("library tile menus")
try:
    from PyQt6.QtCore import QPoint
    tiles = [t for t in lv.findChildren(object) if hasattr(t, "game_id")] if lv else []
    print("   tiles:", len(tiles))
    for t in tiles[:6]:
        for m in ("contextMenuEvent",):
            pass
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
step("cogwheel")
try:
    from ui.cogwheel_menu import CogwheelMenu
    tryit_c = CogwheelMenu
except Exception: tryit_c=None
step("dialogs")
gid = games[0]["id"]
def tryit(label, fn):
    print("   dialog:", label, flush=True)
    try: fn(); pump(0.3)
    except Exception: errors.append(f"[{label}]\n"+traceback.format_exc())
from ui.uninstall_dialog import UninstallDialog
tryit("uninstall", lambda: UninstallDialog("x", str(nas), str(tmp), files_block="Also used by Y.", prefix_block=None).exec())
from ui.edit_metadata_dialog import EditMetadataDialog
tryit("edit metadata", lambda: EditMetadataDialog(gid).exec())
from ui.install_dialog import InstallDialog
tryit("install dialog", lambda: InstallDialog(dict(db.get_game(gid))).exec())
from ui.locate_game_dialog import LocateGameDialog
tryit("locate", lambda: LocateGameDialog(dict(db.get_game(gid))).exec())
from ui.wishlist_dialog import WishlistItemDialog
tryit("wishlist", lambda: WishlistItemDialog().exec())
import ui.cogwheel_menu as cm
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
