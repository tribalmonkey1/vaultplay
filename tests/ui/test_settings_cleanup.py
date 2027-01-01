"""Exercise the real settings controls and library search with a disposable library."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

tmp = tempfile.TemporaryDirectory()
root = Path(tmp.name)
os.environ.update(HOME=tmp.name, VAULTPLAY_CONFIG_DIR=tmp.name,
                  VAULTPLAY_DB_PATH=str(root / "test.db"), VAULTPLAY_CACHE_DIR=str(root / "cache"),
                  QT_QPA_PLATFORM="offscreen", QT_QPA_PLATFORMTHEME="generic")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from PyQt6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton
import db
from catalog import metadata
from storage import shared_library
from db.settings import enabled_search_fields
from ui.library.filter import FilterState
from ui.library.sorting import LibrarySortFilterMixin
from ui.settings.settings_view import SettingsView


class SettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication([])
        db.init_db()
        cls.gid = db.upsert_game("Dead Space", str(root / "Dead Space"), "Dead Space",
                                 "folder", None, 1, "portable", "PC")
        cls.cover = root / "cache" / "cover_custom.png"
        cls.cover.parent.mkdir(exist_ok=True)
        cls.cover.write_bytes(b"my cover")
        db.upsert_metadata(cls.gid, {
            "title": "Dead Space", "developer": "Motive", "publisher": "Electronic Arts",
            "steam_app_id": 1693980, "description": "Ishimura", "cover_url": str(cls.cover),
        }, protected={"title", "cover_url"})
        db.add_tag_to_game(cls.gid, db.get_or_create_tag("Horror")["id"])
        db.set_trailer(cls.gid, "https://example.org/trailer", "manual", manual_override=True)
        db.set_setting("nas_auto_mount", "true")  # retained from an older configuration
        with patch.object(SettingsView, "_refresh_player_status"):
            cls.view = SettingsView()
            cls.view.load_settings()

    def test_controls_and_reloading(self):
        labels = {w.text() for w in self.view.findChildren(QLabel)}
        self.assertFalse(labels.intersection({"Search Title", "✓ Always On", "Accent Color",
                                             "Always searched — cannot be disabled", "Color Theme"}))
        self.assertTrue({"Search Developer", "Search Publisher", "Search Tags",
                         "Search Description"}.issubset(labels))
        hidden = {"theme", "accent_color", "show_filesize_on_tile", "nas_auto_mount",
                  "nas_connection_type", "default_prefix_mode"}
        self.assertFalse(hidden.intersection(self.view._widgets))
        self.assertEqual(db.get_setting("nas_auto_mount"), "true")
        db.set_setting("cache_path", str(root / "imported"))
        db.set_setting("scan_levels", "6")
        db.set_setting("last_scan_result", "One game")
        with patch.object(self.view, "_save") as save:
            self.view.load_settings()
        self.assertFalse(any(c.args[0] in ("cache_path", "scan_levels") for c in save.call_args_list))
        self.assertEqual(self.view._widgets["cache_path"].text, str(root / "imported"))
        self.assertEqual(self.view._widgets["scan_levels"].value(), 6)
        self.assertEqual(self.view._last_scan_desc_lbl.text(), "One game")
        self.assertIn("1/1", self.view.trailer_stats_lbl.text())

    def test_search(self):
        library = LibrarySortFilterMixin()
        library._all_games = db.get_games_for_library()

        def matches(query):
            library._filter_state = FilterState(search=query)
            return [game["id"] for game in library._filtered_games()]

        self.assertEqual(enabled_search_fields(), ["developer", "publisher"])
        for field in enabled_search_fields():
            self.view._widgets["search_scope_" + field].toggle()
        with patch("db.games.search_extra", side_effect=AssertionError("unnecessary search")):
            self.assertEqual(matches("deadspace"), [self.gid])
            self.assertEqual(matches("motive"), [])
        self.assertIn("in title.", library._search_empty_message("x"))
        for field, term in (("developer", "motive"), ("publisher", "electronic"),
                            ("tags", "horror"), ("description", "ishimura")):
            switch = self.view._widgets["search_scope_" + field]
            self.assertEqual(matches(term), [])
            switch.toggle()
            self.assertEqual(enabled_search_fields(), [field])
            self.assertIn(field, library._search_empty_message("x"))
            self.assertEqual(matches(term), [self.gid])
            switch.toggle()

    def test_smart_rules_survive_renames(self):
        from ui.library.smart_collection_dialog import SmartCollectionDialog
        tag = db.get_or_create_tag("Couch")
        db.add_tag_to_game(self.gid, tag["id"])
        rules = {"all_tags":["couch"], "search":"deadspace"}
        cid = db.create_smart_collection("Weekend", rules)
        db.rename_tag(tag["id"], "Living Room")
        self.assertEqual(db.get_game_ids_in_collection(cid), [self.gid])
        self.assertTrue(db.preview_collection(rules))  # older export
        self.assertFalse(db.preview_collection({"exclude_tags":["Couch"]}))
        self.assertTrue(db.preview_collection({"any_tags":["Living Room"]}))
        db.set_setting("search_scope_description", "true")
        with patch.object(self.view, "get_filter_state", create=True, return_value=FilterState(search="ishimura")):
            dlg = SmartCollectionDialog(self.view)
            dlg._copy_filters()
            self.assertEqual(dlg.results.count(), 1)
            cid = db.create_smart_collection("Plot", dlg.rules)
            db.set_setting("search_scope_description", "false")
            self.assertEqual(db.get_game_ids_in_collection(cid), [self.gid])
            dlg.close()

    def test_clear_downloads(self):
        url = "https://example.org/art.jpg?size=large"
        download = metadata._cache_path_for_url(url)
        download.write_bytes(b"image")
        db.cache_art(url, str(download))
        other = root / shared_library.DIRECTORY / metadata._cache_filename(url + "2")
        other.parent.mkdir(exist_ok=True)
        other.write_bytes(b"shared")
        db.cache_art(url + "2", str(other))
        link = metadata._cache_path_for_url(url + "3")
        link.symlink_to(other)
        db.cache_art(url + "3", str(link))
        unregistered = metadata._cache_path_for_url(url + "4")
        unregistered.write_bytes(b"unknown")
        db.cache_art(url + "5", str(self.cover))
        self.assertEqual(db.get_cache_size_bytes(), 5)
        before = dict(db.get_game(self.gid))
        button = next(b for b in self.view.findChildren(QPushButton) if b.text() == "Clear Downloads…")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel) as ask:
            button.click()
            self.assertEqual(ask.call_args.args[-1], QMessageBox.StandardButton.Cancel)
            self.assertTrue(download.exists())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            button.click()
        end = time.monotonic() + 3
        while "Removed" not in self.view._cache_size_row.desc_label.text() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(.01)
        self.assertIn("Removed 1 image", self.view._cache_size_row.desc_label.text())
        self.assertFalse(download.exists())
        self.assertEqual(db.get_cache_size_bytes(), 0)
        with db.get_connection() as conn:
            self.assertIsNone(conn.execute("SELECT url FROM art_cache WHERE url=?", (url,)).fetchone())
        self.assertEqual(dict(db.get_game(self.gid)), before)
        self.assertTrue(db.get_trailer(self.gid)["manual_override"])
        self.assertEqual(self.cover.read_bytes(), b"my cover")
        self.assertEqual(other.read_bytes(), b"shared")
        self.assertTrue(link.is_symlink())
        self.assertTrue(unregistered.exists())
        with patch.dict(os.environ, VAULTPLAY_CACHE_DIR=str(other.parent)):
            with self.assertRaises(ValueError):
                db.clear_metadata_cache()
        self.assertTrue(other.exists())


if __name__ == "__main__":
    unittest.main()
