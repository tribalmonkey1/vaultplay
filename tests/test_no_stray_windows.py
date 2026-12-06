"""Opening Settings never shows a stray top-level window: every widget is
added to its page before it's made visible (a parentless widget made visible
becomes its own little "VaultPlay" window — visible on X11/XWayland, which the
AppImage uses)."""
import os, sys, tempfile
os.environ["QT_QPA_PLATFORM"] = "offscreen"
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t)
sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")))
import db; db.init_db()
from PyQt6.QtWidgets import QApplication, QWidget
from PyQt6.QtCore import QObject, QEvent
app = QApplication([])
from ui.settings_view import SettingsView
sv = SettingsView(); sv.resize(1200, 800); sv.show()
for _ in range(5): app.processEvents()

shown = []
class Spy(QObject):
    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow() \
                and obj is not sv and obj.windowType().name not in ("Popup", "ToolTip"):
            shown.append(f"{type(obj).__name__} {getattr(obj, 'text', lambda: '')()!r}"[:80])
        return False
spy = Spy(); app.installEventFilter(spy)
for _ in range(3):                      # every open of Settings rebuilds its lists
    sv.load_settings()
    for _ in range(5): app.processEvents()
ok = not shown
print(("PASS " if ok else "FAIL ") + "opening Settings shows no stray windows", "" if ok else shown[:5])
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
