"""Exercise the real settings controls and setup wizard against temporary libraries."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

tmp = tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name, QT_QPA_PLATFORM="offscreen", VAULTPLAY_CONFIG_DIR=tmp.name)
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db
from launch import compatibility
from catalog import metadata
from install import redists
from storage import shared_library as catalog
from tracking import tracker_rss
from ui.settings.setup_wizard import SetupWizard
from ui.settings.shared_library_section import SharedLibrarySection

app = QApplication([])
PICTURE = "https://shared.akamai.steamstatic.com/test.jpg"
URL = "https://example.com/list"


def wait(done):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not done():
        app.processEvents()
        time.sleep(.01)
    assert done(), "Database operation timed out"
    app.processEvents()


class Modes(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(dir=tmp.name))
        self.games = self.base / "Games"
        self.share = self.base / "Shared"
        self.share.mkdir()
        (self.games / "PC" / "Game").mkdir(parents=True)
        os.environ.update(VAULTPLAY_DB_PATH=str(self.base / "test.db"),
                          VAULTPLAY_CONFIG_DIR=str(self.base), VAULTPLAY_CACHE_DIR=str(self.base / "cache"))
        db.init_db()
        self.gid = db.upsert_game("Game", str(self.games / "PC/Game"), "Game", "folder", None, 1, "portable", "PC")
        db.upsert_metadata(self.gid, {"title":"Game", "steam_app_id":42, "description":"Details",
                                      "screenshots":[PICTURE]})
        db.set_notes(self.gid, "private")
        db.set_save_paths(self.gid, "/test/backup", "/test/save")

    def test_wizard_connect_then_settings_local_and_back(self):
        wiz = SetupWizard()
        self.assertTrue(wiz.database.local.isChecked())
        self.assertTrue(wiz.database.path_row.isHidden())
        wiz.nas_edit.setText(str(self.games))
        wiz.database.network.click()
        wiz._next()
        self.assertEqual(wiz.pages.currentIndex(), 0)
        self.assertIn("folder", wiz.nas_status.text())
        wiz.database.folder.edit.setText(str(self.share))
        for _ in range(4):
            wiz._next()
        self.assertEqual(wiz.pages.currentIndex(), 4)
        self.assertIn("Shared on network", wiz.review_box.text())
        self.assertIn(str(self.share), wiz.review_box.text())
        self.assertIsNone(catalog.location())
        done = []
        wiz.setup_complete.connect(lambda path: done.append((path, catalog.location())))
        wiz._next()
        wait(lambda: bool(done))
        self.assertEqual(done, [(str(self.games), self.share / catalog.DIRECTORY)])
        self.assertTrue(SetupWizard().database.shared())
        shared_path = Path(catalog.materialize(PICTURE, "images", lambda p: p.write_bytes(b"picture")))
        section = SharedLibrarySection()
        self.assertTrue(section.database.shared())
        section.database.local.click()
        self.assertIsNotNone(catalog.location())
        section.sync.click()
        wait(section.isEnabled)
        self.assertIsNone(catalog.location(), section.status.text())
        self.assertTrue(shared_path.is_file())
        self.assertEqual(Path(db.get_cached_art(PICTURE)).read_bytes(), b"picture")
        self.share.rename(self.base / "unmounted")
        with patch.object(catalog, "_read", side_effect=AssertionError("network")):
            row = db.get_game(self.gid)
            self.assertEqual(row["description"], "Details")
            self.assertEqual(json.loads(row["screenshots"]), [PICTURE])
            self.assertEqual(db.get_save_paths(self.gid)["save_path"], "/test/backup")
            self.assertFalse(SetupWizard().database.shared())
        section.database.network.click()
        section.sync.click()
        wait(section.isEnabled)
        self.assertIsNone(catalog.location())
        self.assertFalse(self.share.exists())
        section.database.folder.edit.setText(str(self.base / "unmounted"))
        section.sync.click()
        wait(section.isEnabled)
        self.assertEqual(catalog.location(), self.base / "unmounted" / catalog.DIRECTORY)
        self.assertEqual(db.get_game(self.gid)["description"], "Details")
        section.close()

    def test_failed_switch_preserves_linked_data(self):
        root = catalog.connect(self.share)
        catalog.sync()
        path = next((root / "games").glob("*.json"))
        raw = path.read_bytes()
        path.write_bytes(b"invalid")
        with self.assertRaises(ValueError):
            catalog.make_local()
        self.assertEqual(catalog.location(), root)
        path.write_bytes(raw)
        self.assertEqual(db.get_game(self.gid)["description"], "Details")

    def test_local_keeps_daily_cache_and_reports(self):
        db.get_or_create_version_site_by_base_url("https://example.com", suffix="", auto_track=True,
                                                  platform="pc", rss_url=URL)
        db.update_protondb(self.gid, "gold", "9.0", 1, 12, {"9.0":1}, expected_app_id=42,
            compatibility_sample=[dict(result="Works", layer="9.0", issues=[], options=[])])
        catalog.connect(self.share)
        catalog.sync(seed=True)
        item = tracker_rss.Listing("1", "game", "/game", {"plain":"12345"}, False, "Game")
        with patch.object(tracker_rss, "fetch", return_value=tracker_rss.Feed([item])) as get, \
                patch.object(redists, "_query_steamcmd", return_value=["openal"]):
            tracker_rss.daily_feed(URL)
            redists.refresh_single_game(42)
            catalog.make_local()
            self.share.rename(self.base / "unmounted")
            self.assertEqual(tracker_rss.daily_feed(URL).entries[0].name, "Game")
            get.assert_called_once()
            self.assertEqual(compatibility.cached(self.gid)[0][0]["layer"], "9.0")
            self.assertEqual(redists.lookup(42), ["openal"])


if __name__ == "__main__":
    unittest.main()
