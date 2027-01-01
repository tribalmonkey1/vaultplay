"""Regression tests for title ambiguity and conflicting store identifiers."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

tmp = tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name, VAULTPLAY_CONFIG_DIR=tmp.name, VAULTPLAY_DB_PATH=tmp.name + "/db")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import db
from catalog import gamematch
from catalog import metadata
from catalog import steam_store
from ui.catalog.match_review_dialog import find_mismatches

db.init_db()
db.set_setting("trailer_auto_fetch", "false")


class Identity(unittest.TestCase):
    def test_tied_titles_use_exact_year_first(self):
        items = ["Game (2022)", "Game II (2023)", "Game (2023)"]
        self.assertEqual(gamematch.best_title_match("Game", items, year=2023)[0], items[2])
        self.assertEqual(gamematch.best_title_match("Game", items[:2], year=2023)[0], items[0])
        with patch.object(steam_store, "get_app_details") as get, \
                patch.object(metadata, "_steam_search_items", return_value=[{"name":"Game", "id":5}]):
            self.assertEqual(metadata.steam_search_app_id("Game", year=2008), 5)
            get.assert_not_called()

    def test_supplements_and_packages(self):
        for suffix in ("Demo", "Official Soundtrack", " - Dedicated Server", "DLC", "Artbook"):
            self.assertIsNone(gamematch.best_title_match("Game", ["Game " + suffix])[0])
        self.assertEqual(gamematch.best_title_match("Game Demo", ["Game Demo"])[0], "Game Demo")
        with patch.object(metadata.SESSION, "get") as get:
            get.return_value.json.return_value = {"items":[
                {"name":"A Sample", "type":"bundle", "id":1},
                {"name":"A Sample", "type":"sub", "id":2},
                {"name":"A Sample Demo", "type":"app", "id":3}]}
            self.assertIsNone(metadata.steam_search_app_id("A Sample"))

    def test_picker_only_checks_ambiguous_names(self):
        items = [{"id":n, "name":name} for n, name in enumerate(["Game Demo", "Game", "Game", "Game 2"])]
        with patch.object(metadata, "_steam_search_items", return_value=items), \
                patch.object(steam_store, "get_app_details", side_effect=lambda n: {
                    "developers":["Studio"], "release_date":{"date":str(2000+n)}}) as get:
            rows = metadata.steam_search_results("Game")
            self.assertEqual([r["id"] for r in rows], [1,2,3,0])
            self.assertEqual(rows[0]["context"], "2001 · Studio")
            self.assertEqual(get.call_count, 2)

    def test_verified_local_id(self):
        path = Path(tempfile.mkdtemp(dir=tmp.name))
        game = {"nas_path": str(path), "platform_type":"pc"}
        hint = path / "steam_appid.txt"
        with patch.object(steam_store, "get_app_details") as page:
            for invalid in ("", "480", "-1", "1234567891234", "42 + extra"):
                hint.write_text(invalid)
                self.assertIsNone(metadata._local_steam_id(game, "Dead Space", 2008))
            hint.write_text("17470\n")
            self.assertIsNone(metadata._local_steam_id(dict(game, platform_type="ps2"), "Dead Space", 2008))
            page.assert_not_called()
            for details in ({"name":"Dead Space 2"}, {"name":"Dead Space", "type":"dlc"},
                            {"name":"Dead Space", "release_date":{"date":"January 2023"}}):
                page.return_value = details
                self.assertIsNone(metadata._local_steam_id(game, "Dead Space", 2008))
            page.return_value = {"name":"Dead Space", "type":"game", "release_date":{"date":"2008"}}
            self.assertEqual(metadata._local_steam_id(game, "Dead Space", 2008), 17470)

    def test_explicit_page_beats_folder_and_rejects_conflicting_details(self):
        gid = db.upsert_game("Game", "/not-a-real-dir/Game", "Game", "folder", None, 1, "portable", "PC")
        db.upsert_metadata(gid, {"steam_app_id":32, "sgdb_id":7, "title":"Game"})
        db.set_trailer(gid, "https://example.org/old", "steam")
        db.set_media_gallery(gid, [{"url":"https://example.org/old"}])
        with patch.object(metadata, "sgdb_search", side_effect=AssertionError("name search")), \
                patch.object(metadata, "sgdb_game_by_steam", return_value={"id":7, "name":"Correct"}) as sg, \
                patch.object(metadata, "sgdb_get_art", return_value={"cover_url":"new"}), \
                patch.object(metadata, "sgdb_get_art_by_steam", return_value={}), \
                patch.object(metadata, "igdb_search", return_value={"title":"Wrong", "steam_app_id":32,
                                                                    "description":"Bad"}), \
                patch.object(steam_store, "get_app_details", return_value={"short_description":"Good"}):
            self.assertTrue(metadata.fetch_metadata_for_game(gid, "k", "i", "s", "alternate",
                                                             force_steam_app_id=42, fetch_protondb=False))
            sg.assert_called_once_with(42, "k")
            row = db.get_game(gid)
            self.assertEqual((row["steam_app_id"], row["title"], row["description"]), (42, "Correct", "Good"))
            self.assertFalse(row["trailer_url"])
            self.assertFalse(row["media_gallery"])

    def test_port_year_and_uncertain_matches(self):
        title = "Resident Evil 4 (2005)"
        gid = db.upsert_game(title, "/test/re4", title, "folder", None, 1, "portable", "PC")
        db.upsert_metadata(gid, {"title":title, "release_date":"February 27, 2014", "steam_app_id":254700})
        self.assertNotIn(gid, [r["id"] for r, _ in find_mismatches()])
        self.assertTrue(gamematch.year_conflict(2023, "2023", title))
        other = db.upsert_game("Duplicated", "/test/dup", "Duplicated", "folder", None, 1, "portable", "PC")
        matches = [dict(id=88, name="Duplicated"), dict(id=99, name="Duplicated (2006)")]
        with patch.object(metadata, "_steam_search_items", return_value=matches), \
                patch.object(steam_store, "get_app_details", return_value={"name":"Duplicated"}):
            self.assertTrue(metadata.fetch_metadata_for_game(other, "", "", "", "", fetch_protondb=False))
            self.assertIn(other, [r["id"] for r, _ in find_mismatches()])
            self.assertTrue(metadata.fetch_metadata_for_game(other, "", "", "", "",
                            force_steam_app_id=88, fetch_protondb=False))
            self.assertNotIn(other, [r["id"] for r, _ in find_mismatches()])

    def test_review_same_title_year_conflict(self):
        gid = db.upsert_game("Dead Space (2008)", "/test/Dead Space", "Dead Space", "folder",
                             None, 1, "portable", "PC")
        db.upsert_metadata(gid, {"title":"Dead Space", "release_date":"January 2023"})
        issues = {r["id"]:r["reason"] for r, _ in find_mismatches()}
        self.assertIn("2008", issues[gid])


if __name__ == "__main__":
    unittest.main()
