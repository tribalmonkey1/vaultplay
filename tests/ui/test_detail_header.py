"""Game detail header: title/cover/buttons over the banner, the chip row
gone, and the two Title Background styles (Bottom fade with adjustable
start/end/strength, Frosted glass panel) from Settings → Appearance."""
import os, sys, tempfile, time
os.environ["QT_QPA_PLATFORM"] = "offscreen"
t = tempfile.mkdtemp()
os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t)
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db; db.init_db()
from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QPixmap, QColor, QImage
app = QApplication([])
ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")
def pump(s=0.2):
    e = time.time() + s
    while time.time() < e:
        app.processEvents(); time.sleep(0.02)

from ui.detail import detail_media as dm
cfg = dm.header_config()
check("defaults: bottom fade, 15% → 100%, strength 0% → 100%",
      (cfg["header_overlay_style"], cfg["header_fade_start"], cfg["header_fade_end"],
       cfg["header_fade_from"], cfg["header_fade_to"]), ("fade", 15, 100, 0, 100))

def alpha_at(cfg, y_frac, h=400):
    img = QImage(10, h, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(QColor(0, 0, 0, 0))
    from PyQt6.QtGui import QPainter
    p = QPainter(img); p.fillRect(img.rect(), dm.fade_gradient(h, cfg)); p.end()
    return round(QColor.fromRgba(img.pixel(5, min(h - 1, int(h * y_frac)))).alpha() / 255, 2)
check("default fade matches the approved mockup (0 / 45% / 88% / 100%)",
      [alpha_at(cfg, f) for f in (0.10, 0.42, 0.72, 0.995)], [0.0, 0.45, 0.88, 1.0])
custom = dict(cfg, header_fade_start=35, header_fade_end=60, header_fade_from=35, header_fade_to=60)
check("custom 35%→60% at strength 35%→60%: held above the start, and below the end",
      [alpha_at(custom, f) for f in (0.10, 0.35, 0.80)], [0.35, 0.35, 0.6])

from ui.detail.game_detail import GameDetailView
dv = GameDetailView(); dv.resize(1400, 900); dv.show()
dv._mode = "game"; dv._apply_mode_visibility()
dv.title_label.setText("Age of Empires: Definitive Edition")
dv.install_btn.show(); dv.locate_btn.show(); pump()
check("title, cover and buttons are inside the banner",
      [dv.hero.isAncestorOf(w) for w in (dv.title_label, dv.cover_img, dv.install_btn,
                                         dv.locate_btn, dv.launch_btn, dv.cogwheel_btn)],
      [True] * 6)
check("the chip row is gone from the page", dv._chips_holder.isVisibleTo(dv), False)
check("title fits on one line when there's room",
      dv.title_label.height() < 2 * dv.title_label.fontMetrics().height(), True)
check("controller: header buttons are the first row", dv._ctrl_rows()[0], [dv.install_btn, dv.locate_btn])
dv._mode = "wishlist"; dv._apply_mode_visibility(); pump()
check("wishlist items get no install buttons", dv.header_actions.isVisibleTo(dv), False)

# ── controller navigation around the new header ────────────────────────────
from PyQt6.QtWidgets import QComboBox
dv._mode = "game"; dv._apply_mode_visibility()
dv.install_btn.hide(); dv.locate_btn.hide()
for b in (dv.launch_btn, dv.cogwheel_btn, dv.uninstall_btn): b.show()
check("Uninstall sits in the header, right of the cogwheel",
      (dv.hero.isAncestorOf(dv.uninstall_btn),
       dv.uninstall_btn.mapTo(dv, dv.uninstall_btn.rect().topLeft()).x() >
       dv.cogwheel_btn.mapTo(dv, dv.cogwheel_btn.rect().topLeft()).x()), (True, True))
dv.media_gallery.set_items([{"type": "image", "url": "file:///x.jpg", "thumbnail_url": None, "label": "Shot"}])
dv.media_gallery.show(); dv._screenshots_title.show()
dv.completion_combo = QComboBox(); dv.right_layout.insertWidget(0, dv.completion_combo)
dv.remove_missing_btn.hide(); dv.open_folder_btn.hide()
pump()
rows = dv._ctrl_rows()
check("header row: Launch, cogwheel, Uninstall", rows[0], [dv.launch_btn, dv.cogwheel_btn, dv.uninstall_btn])
check("no tracker-list targets; Add to Collection is followed by Notes",
      [r[0] for r in rows[-2:]], [dv.add_to_collection_btn, dv.notes_edit_btn])
dv._ctrl_focus_visible = True
def at(w): dv._ctrl_focused_widget = w
def move(d): dv.controller_move(d); return dv._ctrl_focused_widget
at(dv.launch_btn); dv._ctrl_apply_focus()
check("focus ring visible on the gold Launch button (white ring)",
      "border: 2px solid #ffffff" in dv.launch_btn.styleSheet(), True)
g = dv.media_gallery
check("Launch → down → carousel", move("down"), g)
check("carousel → up → Launch", move("up"), dv.launch_btn)
at(dv.uninstall_btn); check("Uninstall → down → carousel", move("down"), g)
check("carousel → down → Completion Status", move("down"), dv.completion_combo)
check("Completion → up → carousel", move("up"), g)
check("carousel → right → Completion Status", move("right"), dv.completion_combo)
check("Completion → left → carousel", move("left"), g)
at(dv.add_to_collection_btn); check("Add to Collection → down → Notes", move("down"), dv.notes_edit_btn)

# ── tile size slider ───────────────────────────────────────────────────────
from ui.library.game_tile import tile_width
check("tile size: old presets still read; px values clamp",
      [tile_width(v) for v in ("small", "medium", "large", "185", "40", "999", "junk")],
      [130, 160, 200, 185, 100, 320, 160])

from ui.settings.settings_view import SettingsView
sv = SettingsView(); sv.resize(1100, 900)
reloads = []
sv.reload_requested.connect(lambda: reloads.append(1))
sv.tile_slider.setValue(212); sv._commit_tile_size()
check("tile slider saves px (snapped to 5) and rebuilds the library",
      (db.get_setting("tile_size"), len(reloads)), ("210", 1))
sv._commit_tile_size()
check("…but not again when unchanged", len(reloads), 1)
check("fade sliders enabled for Bottom fade", sv._fade_sliders["header_fade_start"].isEnabled(), True)
sl = {k: w.slider for k, w in sv._fade_sliders.items()}
sl["header_fade_start"].setValue(35); sl["header_fade_end"].setValue(60)
sl["header_fade_from"].setValue(35); sl["header_fade_to"].setValue(60)
cfg = dm.header_config()
check("sliders save and apply live",
      (db.get_setting("header_fade_start"), cfg["header_fade_end"], cfg["header_fade_from"], cfg["header_fade_to"]),
      ("35", 60, 35, 60))
sl["header_fade_start"].setValue(80)
check("start can't pass the end (the end moves along)",
      (sl["header_fade_start"].value(), sl["header_fade_end"].value()), (80, 81))
sv._reset_fade_sliders()
cfg = dm.header_config()
check("reset to defaults", (cfg["header_fade_start"], cfg["header_fade_end"], cfg["header_fade_from"],
                            cfg["header_fade_to"]), (15, 100, 0, 100))
combo = sv._widgets["header_overlay_style"]
combo.setCurrentIndex(combo.findData("glass"))
check("glass style saved; fade sliders greyed out",
      (dm.header_config()["header_overlay_style"], sv._fade_sliders["header_fade_to"].isEnabled()),
      ("glass", False))
dv._mode = "game"; dv._apply_mode_visibility(); pump()
check("glass mode pads the panel (the glass needs room around the text)",
      dv.hero_content.layout().contentsMargins().left(), 18)
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
