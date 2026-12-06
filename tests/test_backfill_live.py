"""Settings → Version Tracking: a running backfill updates each site's
"N trackers" and the status line live, without reopening the page."""
import os, sys, tempfile
os.environ["QT_QPA_PLATFORM"] = "offscreen"
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t)
sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")))
import db; db.init_db()
ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")
from PyQt6.QtWidgets import QApplication, QLabel
from PyQt6.QtCore import QObject, pyqtSignal
app = QApplication([])
from ui.settings_view import SettingsView
sv = SettingsView()
sv.load_settings() if hasattr(sv, "load_settings") else None
site = db.get_or_create_version_site_by_base_url("https://s", "S")
sv._refresh_version_sites()
lbl = sv._site_count_lbls[site["id"]]
check("before: 0 trackers", lbl.text(), "0 trackers")
class W(QObject):
    progress = pyqtSignal(int, int, str); finished = pyqtSignal(int, int, int)
w = W()
class MW:
    def start_version_backfill(self, sid): return w
sv.window = lambda: MW()
import ui.settings_p_versions as m
db.get_backfill_candidates_for_site = lambda sid: [1, 2]
from PyQt6.QtWidgets import QMessageBox
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Ok)
sv._on_backfill_site(site["id"], "S")
db.upsert_category("PC", "PC")
g = db.upsert_game("G", "/n/G", "G", "folder", None, 1, "portable", "PC")
db.add_version_tracker(g, site["id"], "/g")
w.progress.emit(2, 2, "Backfill 2/2 — H")
check("a tracker added → count and progress update live", (lbl.text(), sv.ver_status_lbl.text()), ("1 tracker", "Backfill 2/2 — H"))
w.finished.emit(1, 2, 0)
check("done → summary", sv.ver_status_lbl.text(), "✓ Backfill done — 1 found of 2 checked")
sv._refresh_version_sites()
check("list rebuilt meanwhile: no crash on the old labels", (sv._refresh_site_counts(), True)[1], True)
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
