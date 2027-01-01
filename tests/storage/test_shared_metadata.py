"""Edit Metadata on a game with copies in other platform folders (PC + PSP
"Ys SEVEN", one tile): the game's facts and sort name go to every copy; art,
Steam App ID and trailer stay per copy; unticking the box edits only one."""
import os, sys, tempfile, json
t = tempfile.mkdtemp()
os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t, QT_QPA_PLATFORM="offscreen")
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db; db.init_db()
from PyQt6.QtWidgets import QApplication, QMessageBox
app = QApplication([])
from ui.catalog.edit_metadata_dialog import EditMetadataDialog

ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")

for cat, plat in (("PC", "pc"), ("PSP", "psp"), ("PS4", "ps4")):
    db.upsert_category(cat, cat); db.set_category_platform(cat, plat)
pc  = db.upsert_game("Ys VII-(15191)", "/nas/PC/Ys VII", "Ys VII", "rar", "ys.seven.rar", 1, "installer", "PC")
psp = db.upsert_game("Ys Seven", "/nas/PSP/Ys Seven.iso", "Ys Seven", "iso", None, 1, "emulator", "PSP")
ys8 = db.upsert_game("Ys VIII", "/nas/PS4/Ys VIII", "Ys VIII", "folder", None, 1, "emulator", "PS4")
pc2 = db.upsert_game("Ys Seven (copy)", "/nas/PC/Ys Seven copy", "Ys Seven", "folder", None, 1, "portable", "PC")
db.upsert_metadata(pc,  {"title": "Ys SEVEN", "developer": "Nihon Falcom", "steam_app_id": 220, "cover_url": "pc.png", "genres": ["RPG"]})
db.upsert_metadata(psp, {"title": "Ys Seven", "developer": "Falcom", "cover_url": "psp.png", "genres": []})
db.upsert_metadata(ys8, {"title": "Ys VIII: Lacrimosa of DANA", "cover_url": "ys8.png"})

check("copies of the PC game", sorted(db.get_platform_copies(pc)), [(psp, "PSP")])
check("copies of the PSP game", sorted(db.get_platform_copies(psp)), sorted([(pc, "PC"), (pc2, "PC")]))
check("Ys VIII has none", db.get_platform_copies(ys8), [])

d = EditMetadataDialog(pc)
check("checkbox shown, ticked, names PSP", (d.share_chk is not None, d.share_chk.isChecked(), "PSP" in d.share_chk.text()), (True, True, True))
d.sort_name_edit.setText("Ys 07")
d.developer_edit.setText("Nihon Falcom Corp")
d.publisher_edit.setText("XSEED Games")
d.release_date_edit.setText("August 30, 2017")
d.genres_edit.setText("Action, RPG")
d.desc_edit.setPlainText("Adol's adventure.")
d._on_save()
g = db.get_game(psp)
check("PSP got the facts", (g["title"], g["developer"], g["publisher"], g["release_date"], json.loads(g["genres"]), g["description"]),
      ("Ys SEVEN", "Nihon Falcom Corp", "XSEED Games", "August 30, 2017", ["Action", "RPG"], "Adol's adventure."))
check("PSP got the sort name", g["sort_name"], "Ys 07")
check("PSP kept its own art and Steam ID", (g["cover_url"], g["steam_app_id"]), ("psp.png", None))
check("PC kept its art and Steam ID", (db.get_game(pc)["cover_url"], db.get_game(pc)["steam_app_id"]), ("pc.png", 220))
with db.get_connection() as c:
    check("PSP marked hand-edited", c.execute("SELECT user_edited FROM metadata WHERE game_id=?", (psp,)).fetchone()[0], 1)
check("Ys VIII untouched", (db.get_game(ys8)["developer"], db.get_game(ys8)["sort_name"]), (None, None))

d = EditMetadataDialog(pc)
d.share_chk.setChecked(False)
d.developer_edit.setText("Only PC")
d._on_save()
check("unticked: PSP unchanged", db.get_game(psp)["developer"], "Nihon Falcom Corp")
check("unticked: PC changed", db.get_game(pc)["developer"], "Only PC")

d = EditMetadataDialog(ys8)
check("no copies: no checkbox", d.share_chk, None)

# Steam App ID change: this copy is re-fetched; only the sort name is shared
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
d = EditMetadataDialog(pc)
started = []
d._preview = lambda app_id: started.append(app_id)
d.steam_id_edit.setText("999")
d.sort_name_edit.setText("Ys 7")
d.developer_edit.setText("SHOULD NOT SPREAD")
d._on_save()
check("preview started", started, [999])
check("preview alone makes no edits", db.get_game(psp)["sort_name"], "Ys 07")
d._on_refetch_done(True, "")
check("refetch: PSP sort name shared", db.get_game(psp)["sort_name"], "Ys 7")
check("refetch: PSP facts not overwritten", db.get_game(psp)["developer"], "Nihon Falcom Corp")
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
