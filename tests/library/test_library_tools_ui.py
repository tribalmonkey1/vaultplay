"""First-run, review and recovery actions in a temporary offscreen library."""
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch
import zipfile

tmp = tempfile.TemporaryDirectory()
root = Path(tmp.name)
os.environ.update(HOME=tmp.name, VAULTPLAY_CONFIG_DIR=tmp.name,
                  VAULTPLAY_DB_PATH=str(root / "pc.db"), QT_QPA_PLATFORM="offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from PyQt6.QtWidgets import QApplication, QFileDialog, QWidget
from PyQt6.QtTest import QTest
import db
from library import library_tools
from catalog import metadata
from storage import personal_data
from ui.settings.personal_data_dialog import PersonalDataDialog
from core import qt_threads
from library import scanner
from ui.settings.setup_wizard import SetupWizard
from ui.library.library_tools import LogViewer, Review, VerifyDialog, review
from ui.detail.detail_extras import GameExtras

app = QApplication([])
db.init_db()
nas = root / "primary"
(nas / "PC" / "Another").mkdir(parents=True)
(nas / "PC" / "Another" / "game.exe").touch()
extra = root / "secondary" / "PC"
folder = extra / "Example"
folder.mkdir(parents=True)
with zipfile.ZipFile(folder / "game.zip", "w") as archive:
    archive.writestr("Example.exe", b"test")
wizard = SetupWizard()
wizard.nas_edit.setText(str(nas))
wizard._next()
assert wizard.pages.currentIndex() == 1
with patch.object(QFileDialog, "getExistingDirectory", return_value=str(extra)):
    wizard._add_source()
assert [r.folder for r in wizard._cat_rows] == ["PC", "PC (2)"]
wizard.install_edit.setText(str(root / "first"))
wizard._add_install_folder(str(root / "second"))
assert wizard._validate_destinations(), wizard.path_status.text()
wizard._save()
assert db.get_install_paths() == [str(root / "first"), str(root / "second")]
wizard2 = SetupWizard()
wizard2._next()
assert any(row.source == str(extra) for row in wizard2._cat_rows)
assert len(wizard2._install_edits()) == 2

preview = scanner.scan_nas(str(nas), target=extra, preview=True)
assert preview["new"] == [("PC (2)", "Example")], preview
assert not db.get_all_games()
result = scanner.scan_nas(str(nas), target=extra)
assert result["new"] == 1, result
gid = db.get_all_games()[0]["id"]
scanner.scan_nas(str(nas))
assert len(db.get_all_games()) == 2
with patch.object(metadata, "fetch_metadata_for_game", return_value=True) as fetch, \
     patch.object(metadata.shared_library, "try_sync", side_effect=AssertionError("global sync")):
    assert metadata.fetch_all_missing(target=extra) == 1
    assert fetch.call_args.args[0] == gid

parent = QWidget()
def wait():
    end = time.monotonic() + 5
    while qt_threads.live_count() and time.monotonic() < end:
        QTest.qWait(10)
    app.processEvents()
    assert not qt_threads.live_count()

verify = VerifyDialog(parent, [gid])
wait()
assert not verify.busy and verify.items[gid].text(1).startswith("Verified")
verify.again.click()
wait()
assert not verify.busy
verify.reject()
details = GameExtras(parent)
db.upsert_metadata(gid, {"title": "Example", "steam_app_id": 321})
details.load(dict(db.get_game(gid)), True)
wait()
assert "Verified" in details.archive.text()
details.excluded.click()
assert db.get_game(gid)["proton_excluded"]
other = next(g["id"] for g in db.get_all_games() if g["id"] != gid)
db.upsert_metadata(other, {"title": "Example", "steam_app_id": 321})
def inspect(dialog):
    assert dialog.tree.topLevelItem(0).childCount() == 2
    dialog.tree.topLevelItem(0).child(0).setSelected(True)
    assert len(dialog.ids()) == 1
with patch.object(Review, "exec", inspect):
    review(parent, "duplicates")

(root / "vaultplay.log").write_text("[INFO] token=private\n[WARNING] retry\n[ERROR] Example https://a.b/?key=secret\n")
logs = LogViewer(parent)
assert "[hidden]" in logs.text.toPlainText() and "private" not in logs.text.toPlainText()
logs.level.setCurrentIndex(2)
assert "[WARNING]" not in logs.text.toPlainText() and "secret" not in logs.text.toPlainText()
logs.search.setText("example")
assert "[ERROR] Example" in logs.text.toPlainText()
logs.search.setText("other")
assert logs.text.toPlainText() == ""
# Import through both dialogs on a fresh machine, then commit the wizard.
backup = root / "export.json"
db.set_setting("wishlist_path", str(root / "lists"))
personal_data.write_export(backup)
assert backup.stat().st_mode & 0o077 == 0
os.environ["VAULTPLAY_DB_PATH"] = str(root / "fresh.db")
db.init_db()
restored = SetupWizard()
def confirm(dialog):
    assert dialog.checks["installs"].isChecked()
    dialog.go_btn.click()
    assert dialog.imported and dialog.close_btn.isEnabled()
    dialog.close_btn.click()
with patch.object(QFileDialog, "getOpenFileName", return_value=(str(backup), "")), \
     patch.object(PersonalDataDialog, "exec", confirm):
    restored._import_setup()
assert restored.nas_edit.text() == str(nas)
restored._next()
assert any(row.source == str(extra) for row in restored._cat_rows)
assert len(restored._install_edits()) == 2
restored._go(4)
restored._finish()
assert db.get_setting("first_run_complete") == "true"
assert db.get_setting("wishlist_path") == str(root / "lists")
assert db.get_install_paths() == [str(root / "first"), str(root / "second")]
assert len(db.get_all_games()) == 2
assert db.get_game(gid)["proton_excluded"]
print("ALL PASS")
