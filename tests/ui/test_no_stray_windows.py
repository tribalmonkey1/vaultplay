"""No stray windows: building the main window, its start-up timers, and
opening every page (Settings, Library, Wishlist) never shows a top-level
window other than the main one. A widget made visible before it's added to
its parent becomes a window of its own for a moment — on X11/XWayland (the
AppImage) that's a small empty "VaultPlay" window. On failure the call stack
that showed each one is printed."""
import os, sys, tempfile, time, traceback
from pathlib import Path
tmp = Path(tempfile.mkdtemp(prefix="vpprobe"))
os.environ.update(QT_QPA_PLATFORM="offscreen", HOME=str(tmp/"home"),
                  VAULTPLAY_CONFIG_DIR=str(tmp/"cfg"), VAULTPLAY_DB_PATH=str(tmp/"cfg/vaultplay.db"),
                  VAULTPLAY_CACHE_DIR=str(tmp/"cfg/cache"), XDG_DATA_HOME=str(tmp/"home/.local/share"))
(tmp/"home").mkdir(); (tmp/"cfg").mkdir()
nas = tmp/"nas"
for cat, games in {"PC": ["Half-Life 2", "Dead Space (2008)"], "Switch": ["Zelda"], "PS1": ["Crash"]}.items():
    for g in games:
        d = nas/cat/g; d.mkdir(parents=True); (d/"setup.exe").write_bytes(b"x"*1024)
SOURCE = Path(__file__).resolve().parents[2] / "src"
sys.path.insert(0, str(SOURCE))
import requests
def _nonet(*a, **k): raise requests.ConnectionError("offline")
requests.Session.request = _nonet; requests.request = _nonet
from PyQt6.QtWidgets import QApplication, QWidget, QDialog, QMessageBox, QMenu
from PyQt6.QtCore import QObject, QEvent, Qt
app = QApplication(["vaultplay"])
QMenu.exec = lambda self, *a, **k: None
QDialog.exec = lambda self: 0
QMessageBox.exec = lambda self: 0
for n in ("warning","information","critical","question"):
    setattr(QMessageBox, n, staticmethod(lambda *a, **k: QMessageBox.StandardButton.No))
import subprocess
class _NoPopen:
    def __init__(self, *a, **k): self.returncode=0; self.pid=0
    def poll(self): return 0
    def wait(self, *a, **k): return 0
    def communicate(self, *a, **k): return (b"", b"")
    def kill(self): pass
    terminate = kill
subprocess.Popen = _NoPopen

SEEN = []
class Spy(QObject):
    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow():
            wt = obj.windowType()
            if wt in (Qt.WindowType.Popup, Qt.WindowType.ToolTip):
                return False
            if type(obj).__name__ in ("MainWindow",):
                return False
            stack = [l for l in traceback.format_stack()[:-1] if str(SOURCE) + "/" in l]
            txt = ""
            try: txt = obj.text()
            except Exception: pass
            SEEN.append((type(obj).__name__, txt[:60], obj.size().width(), obj.size().height(), stack[-4:]))
        return False
spy = Spy(); app.installEventFilter(spy)

def pump(sec):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents(); time.sleep(0.01)

import db
db.init_db()
db.set_setting("nas_path", str(nas)); db.set_setting("setup_complete", "true"); db.set_setting("first_run_complete", "true")
wl = tmp/"wl"; wl.mkdir(); db.set_setting("wishlist_path", str(wl))
from wishlist import wishlist_store as ws
ws.add_item("Divinity"); ws.add_item("Hades II", release_date="2025")
from library import scanner; scanner.scan_nas(str(nas))
for c in db.get_all_categories():
    n = c["folder_name"]
    try: db.set_category_platform(n, {"PC": "pc", "Switch": "switch", "PS1": "ps1"}.get(n, "pc"))
    except Exception: pass

from ui.window.main_window import MainWindow
pass
w = MainWindow(); w.show(); pump(2)
pump(4)
for name, fn in [("settings", w._show_settings), ("library", w._show_library), ("wishlist", w._show_wishlist),
                 ("settings again", w._show_settings), ("library again", w._show_library)]:
    fn(); pump(1)
ok = not SEEN
print(("PASS " if ok else "FAIL ") + f"start-up and every page show no stray windows ({len(SEEN)} found)")
for name, txt, ww, hh, st in SEEN:
    print(f"   {name} {txt!r} {ww}x{hh}")
    for l in st: print("      " + l.strip().replace("\n", " | "))
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
