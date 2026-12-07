"""First-run setup wizard: five steps; folders unchecked on the Categories
step are blacklisted BEFORE the first scan (so it never walks them), with
platforms set; metadata keys / install / wishlist / launch options saved."""
import os, sys, tempfile
os.environ["QT_QPA_PLATFORM"] = "offscreen"
t = tempfile.mkdtemp()
os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t)
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "src")))
import db; db.init_db()
from PyQt6.QtWidgets import QApplication
app = QApplication([])
ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")

nas = os.path.join(t, "NAS")
for d in ("PC", "Switch", "GBA", "Emulators", "Tools", "Misc"):
    os.makedirs(os.path.join(nas, d, "Some Game"))
from ui.setup_wizard import SetupWizard, suggest_skip
check("tool-ish folder names are suggested for skipping",
      [suggest_skip(n) for n in ("Emulators", "Tools", "Scripts", "BIOS", "PC", "Switch", "Gamecube")],
      [True, True, True, True, False, False, False])

w = SetupWizard()
w._next()
check("an empty NAS path doesn't get past step 1", w.pages.currentIndex(), 0)
w.nas_edit.setText(nas); w._next()
check("step 2 lists every top-level NAS folder",
      sorted(r.folder for r in w._cat_rows), ["Emulators", "GBA", "Misc", "PC", "Switch", "Tools"])
rows = {r.folder: r for r in w._cat_rows}
check("suggestions pre-applied", (rows["Emulators"].include.isChecked(), rows["Tools"].include.isChecked(),
                                  rows["Switch"].include.isChecked()), (False, False, True))
check("platform guessed per folder", rows["Switch"].platform.currentData(), "switch")
rows["Misc"].include.setChecked(False)
rows["GBA"].platform.setCurrentIndex(rows["GBA"].platform.findData("ds"))
w._next()
w.sgdb_edit.setText("SGDBKEY"); w.rawg_edit.setText("RAWGKEY")
w._next()
w.install_edit.setText(os.path.join(t, "Installs"))
w.wishlist_edit.setText(os.path.join(t, "Shared"))
w.scan_launch_toggle.toggle()
w._next()
check("review step shows the summary", "skipped: Emulators, Misc, Tools" in w.review_box.text(), True)
done = []
w.setup_complete.connect(done.append)
w._next()      # Save and Start Scan
check("finish emits the NAS path", done, [nas])
cats = {c["folder_name"]: c for c in db.get_all_categories()}
check("unchecked folders are blacklisted before any scan",
      sorted(n for n, c in cats.items() if c["blacklisted"]), ["Emulators", "Misc", "Tools"])
check("platform choice saved", cats["GBA"]["platform_type"], "ds")
check("settings saved",
      (db.get_setting("nas_path"), db.get_setting("sgdb_api_key"), db.get_setting("rawg_api_key"),
       db.get_setting("wishlist_path"), db.get_setting("scan_on_launch"),
       db.get_setting("first_run_complete")),
      (nas, "SGDBKEY", "RAWGKEY", os.path.join(t, "Shared"), "false", "true"))
import scanner
res = scanner.scan_nas(nas)
check("the first scan only walks the included folders",
      sorted(res.get("categories") or []), ["GBA", "PC", "Switch"])
w2 = SetupWizard(); w2.nas_edit.setText(nas); w2._next()
rows2 = {r.folder: r for r in w2._cat_rows}
check("re-running the wizard keeps earlier choices",
      (rows2["Misc"].include.isChecked(), rows2["GBA"].platform.currentData()), (False, "ds"))
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
