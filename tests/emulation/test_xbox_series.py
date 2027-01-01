"""Xbox Series X/S: recognized as a category platform and a wishlist
platform, with an emulator row ready (Custom…) for when an emulator exists.
Also: tracker-line tooltips have their own background."""
import os, sys, tempfile
os.environ["QT_QPA_PLATFORM"] = "offscreen"
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t)
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db; db.init_db()
from emulation import platforms, emulators
from catalog import gamematch
ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")

folders = ["Xbox Series X|S", "Xbox Series X", "Xbox Series S", "XSX", "Series X", "xbox-series"]
check("category folders → Xbox Series", {f: platforms.guess_platform(f) for f in folders},
      {f: "xboxseries" for f in folders})
check("…while Xbox / Xbox 360 stay theirs",
      (platforms.guess_platform("Xbox"), platforms.guess_platform("Xbox 360")), ("xbox", "xbox360"))
check("label, console (no Wine/Proton)", (platforms.platform_label("xboxseries"), platforms.is_console("xboxseries")),
      ("Xbox Series X/S", True))
check("offered in the platform lists (categories, wishlist, tracker sites)",
      "xboxseries" in [p for p, _ in platforms.PLATFORMS], True)
check("metadata lookups use the Xbox Series platform",
      (gamematch.igdb_platform_id("Xbox Series X|S"), gamematch.rawg_platform_names("XSX")),
      (169, ["Xbox Series S/X"]))

cfg = db.get_emulator_config("xboxseries")
check("emulator row seeded on start", (cfg is not None, cfg and cfg["args_template"]), (True, "{rom}"))
check("not inert: Not chosen / Custom… offered", [c[1] for c in emulators.choices_for("xboxseries")],
      ["Not chosen", "Custom…"])
check("a note says why it's empty", "No Xbox Series X/S emulator exists yet" in emulators.platform_note("xboxseries"), True)
db.set_emulator_config("xboxseries", emulator_id="custom", emulator_path="/opt/xs/emu",
                       args_template="-f {rom}", rom_extensions=".xvc")
cfg = db.get_emulator_config("xboxseries")
check("Custom path, args and file types can be saved",
      (cfg["emulator_id"], cfg["emulator_path"], cfg["args_template"], db.get_rom_extensions("xboxseries")),
      ("custom", "/opt/xs/emu", "-f {rom}", [".xvc"]))

db.upsert_category("Xbox Series X|S", "Xbox Series X|S")
check("a new category gets the platform", db.get_category_platform("Xbox Series X|S"), "xboxseries")

from wishlist import wishlist_store, wishlist_tracking as wt
check("wishlist item on Xbox Series", wt.item_platforms({"platforms": ["xboxseries"]}), ["xboxseries"])

from PyQt6.QtWidgets import QApplication
app = QApplication([])
from ui.detail.widgets import TrackerList
from PyQt6.QtWidgets import QLabel
tl = TrackerList("Latest", [{"text": "?", "url": "https://s/x", "tip": "The page is there but doesn't say which version"},
                            {"text": "v1.0", "url": "https://s/y", "hv": True}], key="t")
tips = [l for l in tl.findChildren(QLabel) if l.toolTip()]
check("tracker lines with a tooltip carry the tooltip's own background",
      [("QToolTip" in l.styleSheet(), l.styleSheet().lstrip().startswith("QLabel {")) for l in tips],
      [(True, True), (True, True)])

print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
