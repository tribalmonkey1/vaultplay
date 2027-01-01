"""Interface Scale + wishlist↔NAS matches, in a real MainWindow:
- per-area text scales (sidebar, header, settings, notifications) apply live,
  sidebar width too; tile title / badge / version / footer scales resize
  library, wishlist and restore-dialog tiles; wishlist + restore tiles follow
  the library tile size
- version strip on Updates Available tiles (and its toggle)
- a NAS game matching a wishlist item: queued, announced on each enabled
  channel (pop-up side-by-side dialog, wishlist banner, bell), each answer
  does the right thing, Check NAS finds matches over the whole library."""
import os, sys, tempfile, time
from pathlib import Path
t = Path(tempfile.mkdtemp())
os.environ.update(QT_QPA_PLATFORM="offscreen", VAULTPLAY_CONFIG_DIR=str(t / "cfg"),
                  VAULTPLAY_DB_PATH=str(t / "v.db"), HOME=str(t))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import requests
requests.Session.request = lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError("offline"))
import db; db.init_db()
db.set_setting("first_run_complete", "true"); db.set_setting("setup_complete", "true")
wl = t / "wl"; wl.mkdir(); db.set_setting("wishlist_path", str(wl))
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox, QLabel
app = QApplication(["vaultplay"])
from ui import scaling
scaling.install()
shown = []
QMessageBox.exec = lambda self: 0
for n in ("warning", "information", "critical", "question"):
    setattr(QMessageBox, n, staticmethod(lambda *a, **k: QMessageBox.StandardButton.No))
ok = True
def check(label, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + label, "" if cond else extra)
def pump(s=0.2):
    end = time.time() + s
    while time.time() < end:
        app.processEvents(); time.sleep(0.01)

def add_game(folder, cat="PC"):
    with db.get_connection() as c:
        c.execute("INSERT OR IGNORE INTO categories (folder_name, display_name) VALUES (?, ?)", (cat, cat))
        return c.execute("INSERT INTO games (folder_name, nas_path, display_name, category) "
                         "VALUES (?, ?, ?, ?)", (folder, f"/nas/{cat}/{folder}", folder, cat)).lastrowid
gid = add_game("Hades II")
add_game("Celeste")

from ui.window.main_window import MainWindow
w = MainWindow(); w.resize(1500, 950); w.show(); pump(0.5)

# ── per-area scales ──
def area_font(root, name_hint=None):
    labels = [l for l in root.findChildren(QLabel) if l.text().strip()]
    return labels[0], labels[0].font().pointSizeF()
lbl, before = area_font(w.sidebar)
sb_w = w.sidebar.width()
scaling.set_percent("scale_sidebar_text", 150); pump()
check("sidebar text scales live", abs(lbl.font().pointSizeF() - before * 1.5) < 0.6,
      f"{before} -> {lbl.font().pointSizeF()}")
scaling.set_percent("scale_sidebar_width", 130); pump()
check("sidebar width scales", abs(w.sidebar.width() - round(sb_w * 1.3)) <= 2, f"{sb_w} -> {w.sidebar.width()}")
scaling.set_percent("scale_sidebar_text", 100); pump()
check("…and back", abs(lbl.font().pointSizeF() - before) < 0.3)
hb = w.library_view.notification_bell.width()
scaling.set_percent("scale_header", 140); pump()
check("header (bell) scales", w.library_view.notification_bell.width() > hb,
      f"{hb} -> {w.library_view.notification_bell.width()}")
scaling.set_percent("scale_header", 100); pump()

# ── tile sizes ──
from ui.library.game_tile import tile_width, footer_height
from ui.wishlist.wishlist_view import WishlistTile
db.set_setting("tile_size", "210")
check("wishlist tiles follow the library tile size", w.wishlist_view.TILE_W == tile_width() == 210)
fh, wfh = footer_height(), WishlistTile.footer_height()
scaling.set_percent("scale_tile_title", 160); scaling.set_percent("scale_tile_footer", 160)
check("tile footers grow with the title / footer scales",
      footer_height() > fh and WishlistTile.footer_height() > wfh)
from ui.wishlist.wishlist_restore_dialog import _RestoreTile
rt = _RestoreTile({"item": {"id": "x", "title": "Old game"}, "removed_at": time.time()})
check("restore dialog tiles are library-sized", rt.width() == 210)
scaling.set_percent("scale_tile_title", 100); scaling.set_percent("scale_tile_footer", 100)

# library reload uses the new width + signature (tiles rebuilt)
w._load_library(reset_scroll=False); pump(0.4)
tiles = list(w.library_view._tiles.values())
check("library tiles rebuilt at the new size", tiles and all(t.width() == 210 for t in tiles))

# ── Updates Available version strip ──
lv = w.library_view
lv._filter_state = lv._filter_state.with_sidebar("updates")
lv._update_newer = {gid: ("tracker", {"dotted": "1.2.3"})}
g = next(x for x in db.get_all_games() if x["id"] == gid)
try:
    txt = lv._update_strip_text(g)
except Exception as e:
    txt = f"ERR {e}"
check("Updates Available strip shows the newer version", "1.2.3" in (txt or ""), txt)
db.set_setting("tile_version_updates", "false")
check("…and its toggle hides it", not lv._update_strip_text(g))
db.set_setting("tile_version_updates", "true")

# ── wishlist ↔ NAS matches ──
from wishlist import wishlist_store as ws, wishlist_matches as wm
ws.add_item("Hades II"); ws.add_item("Silksong")
from ui.wishlist import wishlist_match_dialog as wmd
answers = []
def fake_exec(self):
    self.show(); pump(0.1)
    shown.append((self.head.text(), [l.text() for l in self.findChildren(QLabel)]))
    while answers and self._i < len(self._matches):
        self._answer(answers.pop(0))
    self.close(); return 0
wmd.WishlistMatchDialog.exec = fake_exec

answers[:] = ["later"]
w._check_wishlist_matches([gid]); pump()
check("pop-up shows the NAS game and the wishlist item side by side",
      shown and any("ON YOUR NAS" in s for s in shown[-1][1])
      and any("ON YOUR WISHLIST" in s for s in shown[-1][1]))
check("Not This Time: dropped from the queue", wm.get_pending() == [])

db.set_setting("wishlist_match_popup", "false")
w._check_wishlist_matches([gid]); pump()
check("pop-up off: no dialog", len(shown) == 1)
w.wishlist_view.update_match_banner()
check("banner on: shown on the wishlist page", not w.wishlist_view.match_banner.isHidden()
      and "Hades II" in w.wishlist_view.match_banner_lbl.text())
with db.get_connection() as c:
    bell = c.execute("SELECT COUNT(*) FROM notifications WHERE type='wishlist_nas_match'").fetchone()[0]
check("bell on: one notification", bell == 1)

answers[:] = ["ignore"]
w._on_notification_navigate("wishlist_nas_match", None); pump()
check("bell row opens the review dialog", len(shown) == 2)
check("Don't Ask Again: recorded, queue and bell cleared",
      ws.load()["ignored_matches"] and not wm.get_pending()
      and not db.get_connection().execute(
          "SELECT COUNT(*) FROM notifications WHERE type='wishlist_nas_match'").fetchone()[0])
w.wishlist_view.update_match_banner()
check("…banner hidden", w.wishlist_view.match_banner.isHidden())
w._check_wishlist_matches([gid]); pump()
check("ignored pair never comes back", wm.get_pending() == [])

# Check NAS: whole library
cid = add_game("Hollow Knight Silksong")
answers[:] = ["remove"]
db.set_setting("wishlist_match_banner", "false"); db.set_setting("wishlist_match_bell", "false")
w._recheck_wishlist_on_nas(); pump()
titles = [i["title"] for i in ws.get_items()]
check("Check NAS finds a match across the library and Remove works",
      len(shown) == 3 and "Silksong" not in titles, f"{titles} {len(shown)}")
w.wishlist_view.update_match_banner()
check("banner off: never shown", w.wishlist_view.match_banner.isHidden())

# ── sidebar count pills: categories / collections / tags too ──
from ui.window.sidebar import _CountPill
w._load_library(reset_scroll=False); pump(0.4)
scaling.set_percent("scale_sidebar_text", 150); pump()
pills = [p for p in w.sidebar.findChildren(_CountPill) if p.isVisible()]
cat_pills = [p for p in pills if p.parentWidget() and "cat" in str(getattr(p.parentWidget(), "key", ""))]
check("every visible sidebar count pill scales (incl. categories)",
      pills and cat_pills and all(abs(p.font().pointSizeF() - 12) < 0.3 for p in pills),
      [(getattr(p.parentWidget(), "key", "?"), p.font().pointSizeF()) for p in pills])
scaling.set_percent("scale_sidebar_text", 100); pump()

# ── game page parts ──
w._show_game_detail(gid); pump(0.6)
gd = w.detail_view
base = dict(title=gd.title_label.font().pointSizeF(), cover=gd.cover_img.width(),
            hero=gd.hero.height(), tag_in=gd.tag_input.width(),
            desc=gd.desc_label.font().pointSizeF(), panel=gd._right_col.width(),
            notes=gd.notes_edit.height())
inst_px = gd.install_btn.font().pixelSize()
info_lbls = [l for l in gd.info_card.findChildren(QLabel) if l.text().strip()]
info0 = [l.font().pointSizeF() for l in info_lbls]
for k in ("scale_detail_header", "scale_detail_tags", "scale_detail_about",
          "scale_detail_panel_width", "scale_detail_info", "scale_detail_notes",
          "scale_detail_media"):
    scaling.set_percent(k, 150)
pump()
check("title card: text, cover and banner scale",
      abs(gd.title_label.font().pointSizeF() - base["title"] * 1.5) < 0.6
      and gd.cover_img.width() == round(base["cover"] * 1.5)
      and gd.hero.height() == round(base["hero"] * 1.5), (base, gd.hero.height()))
check("buttons styled by a stylesheet font-size scale too",
      inst_px > 0 and gd.install_btn.font().pixelSize() == round(inst_px * 1.5),
      (inst_px, gd.install_btn.font().pixelSize()))
check("title card buttons aren't clipped",
      gd.locate_btn.isHidden() or gd.locate_btn.width() >= gd.locate_btn.sizeHint().width(),
      (gd.locate_btn.width(), gd.locate_btn.sizeHint().width()))
check("tags section scales", gd.tag_input.width() == round(base["tag_in"] * 1.5))
check("About text scales", abs(gd.desc_label.font().pointSizeF() - base["desc"] * 1.5) < 0.6)
check("side panel width scales", gd._right_col.width() == round(base["panel"] * 1.5))
check("Game Info text scales", info_lbls and all(
    abs(l.font().pointSizeF() - b * 1.5) < 0.6 for l, b in zip(info_lbls, info0)))
check("Notes box scales", gd.notes_edit.height() == round(base["notes"] * 1.5))
check("media carousel cap scales", gd.media_gallery.maximumWidth() == round(854 * 1.5))
for k in scaling.SCALES:
    if k.startswith("scale_detail_"):
        scaling.set_percent(k, 100)
pump()
check("…stylesheet font back to normal (rule removed)",
      gd.install_btn.font().pixelSize() == inst_px and "vp-scale" not in gd.install_btn.styleSheet())
check("…and all back", gd.hero.height() == base["hero"] and gd._right_col.width() == base["panel"]
      and abs(gd.title_label.font().pointSizeF() - base["title"]) < 0.3)

w.close()
print("ALL PASSED" if ok else "SOME FAILED")
sys.stdout.flush(); os._exit(0 if ok else 1)
