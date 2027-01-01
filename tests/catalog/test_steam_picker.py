"""Headless matching UI and public capsule cache regression tests."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

tmp = tempfile.TemporaryDirectory()
base = Path(tmp.name)
os.environ.update(HOME=tmp.name, VAULTPLAY_CONFIG_DIR=tmp.name, QT_QPA_PLATFORM="offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QDialog
import db
from catalog import metadata
from storage import shared_library
from catalog import steam_store
from ui.catalog.steam_picker import SteamAppPickerDialog
from ui.style import STYLESHEET

app = QApplication([])
app.setStyleSheet(STYLESHEET)


class Picker(unittest.TestCase):
    def setUp(self):
        self.jobs = []
        self.enterContext(patch("ui.catalog.steam_picker.submit",
                                side_effect=lambda work, done: self.jobs.append((work, done))))

    def dialog(self):
        dialog = SteamAppPickerDialog("Example", current_id=128)
        self.addCleanup(dialog.close)
        dialog.show()
        app.processEvents()
        return dialog

    def test_choices(self):
        dlg = self.dialog()
        self.jobs[0][1]([dict(id=128, name="Example", context="2007 · One", price=2),
                         dict(id=129, name="Example", context="2025 · Two")], "")
        app.processEvents()
        self.assertFalse(dlg.use_btn.isEnabled())
        self.assertEqual(dlg._group.checkedId(), -1)
        one, two = [dlg._results_layout.itemAt(i).widget() for i in range(2)]
        self.assertEqual(one.thumb.width(), 148)
        self.assertGreaterEqual(one.height(), 68)
        self.assertTrue(any("Current match" in s.text() for s in one.findChildren(QLabel)))
        with patch("ui.catalog.steam_picker.QDesktopServices.openUrl") as link:
            two.store.click()
            self.assertEqual(link.call_args.args[0].toString(), "https://store.steampowered.com/app/129/")
            self.assertFalse(dlg.use_btn.isEnabled())
        QTest.mouseClick(two.title, Qt.MouseButton.LeftButton)
        self.assertTrue(two.property("picked"))
        self.assertTrue(dlg.use_btn.isEnabled())
        dlg.manual_edit.setText("900")
        self.assertEqual(dlg._group.checkedId(), -1)
        QTest.mouseClick(one.thumb, Qt.MouseButton.LeftButton)
        self.assertEqual(dlg.manual_edit.text(), "")
        self.assertEqual(dlg.result(), QDialog.DialogCode.Rejected)
        dlg.use_btn.click()
        self.assertEqual(dlg.selected_app_id(), 128)

    def test_lazy_and_cancel(self):
        dlg = self.dialog()
        results = [dict(id=i, name="Example", tiny_image=str(i), needs_context=i < 2) for i in range(18)]
        with patch("ui.catalog.steam_picker.QThreadPool.globalInstance") as pool:
            self.jobs.pop()[1](results, "")
            QTest.qWait(70)
            loaded = pool.return_value.start.call_count
            self.assertTrue(0 < loaded < len(results), loaded)
            self.assertFalse(dlg.use_btn.isEnabled())
            self.jobs.pop()[1]("2005 · Studio", "")
            self.assertIn("2005", dlg._results_layout.itemAt(0).widget().details.text())
            bar = dlg._scroll.verticalScrollBar()
            bar.setValue(bar.maximum())
            QTest.qWait(70)
            self.assertGreater(pool.return_value.start.call_count, loaded)
            work, ready = self.jobs.pop()
            dlg._edited("New game")
            with patch.object(metadata, "steam_result_context") as get:
                work()
                get.assert_not_called()
            ready("stale", "")
            self.assertFalse(dlg._results)

    def test_rank_base_games_first(self):
        names = ["Hand of Doom", "DOOM", "DOOM - Weapon Pack", "DOOM + DOOM II", "DOOM 3"]
        with patch.object(metadata, "_steam_search_items", return_value=[
                dict(id=i, name=n) for i,n in enumerate(names)]):
            rows = metadata.steam_search_results("DOOM")
            self.assertEqual(rows[0]["name"], "DOOM")
            self.assertEqual({row["name"] for row in rows[1:3]}, {"DOOM + DOOM II", "DOOM 3"})

    def test_search_lifecycle(self):
        dlg = self.dialog()
        dlg.search.selectAll()
        QTest.keyClicks(dlg.search, "Updated")
        self.jobs[0][1]([dict(id=1, name="Example")], "")
        self.assertFalse(dlg._results)
        self.assertEqual(len(self.jobs), 1)
        QTest.qWait(700)
        self.assertEqual(len(self.jobs), 2)
        with patch.object(metadata, "_steam_search_items", return_value=[]) as search:
            self.assertEqual(self.jobs[-1][0](), [])
            search.assert_called_once_with("Updated")
        self.jobs[-1][1](None, "timeout")
        self.assertEqual(dlg.search_btn.text(), "Retry")
        QTest.keyClick(dlg.search, Qt.Key.Key_Return)
        self.assertEqual(len(self.jobs), 3)
        dlg.manual_edit.setText("202")
        self.jobs[-1][1]([dict(id=12, name="Updated")], "")
        self.assertEqual(dlg._group.checkedId(), -1)
        dlg.use_btn.click()
        self.assertEqual(dlg.selected_app_id(), 202)

    def test_capsule_and_search_share(self):
        url = "https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/123/capsule_184x69.jpg"
        mount = base / "share"
        mount.mkdir()
        resp = Mock()
        resp.json.return_value = {"items": [{"id":123, "name":"Example", "tiny_image":url, "price":123}]}
        resp.iter_content.return_value = [b"fake image"]
        with patch.object(metadata.SESSION, "get", return_value=resp) as get:
            for n in (1, 2):
                os.environ["VAULTPLAY_DB_PATH"] = str(base / f"computer{n}.db")
                db.init_db()
                steam_store._cache.clear()
                shared_library.connect(mount)
                row, = metadata.steam_search_results("Example")
                self.assertNotIn("price", row)
                path = Path(metadata.download_art(row["tiny_image"], search_art=True))
                self.assertTrue(path.is_relative_to(mount))
                self.assertEqual(path.read_bytes(), b"fake image")
                self.assertIsNone(metadata.download_art(str(path), search_art=True))
            self.assertEqual(get.call_count, 2)


if __name__ == "__main__":
    unittest.main()
