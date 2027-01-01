"""Steam and ProtonDB request sharing, detection and offline behavior."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

tmp = tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name, VAULTPLAY_CONFIG_DIR=tmp.name)
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db
from catalog import metadata
from launch import protondb
from install import redists
from install import redist_depots
from install import steamdb
from catalog import steam_store
from media import trailers


class Lookups(unittest.TestCase):
    def setUp(self):
        os.environ["VAULTPLAY_DB_PATH"] = tempfile.mkdtemp(dir=tmp.name) + "/library.db"
        db.init_db()
        db.upsert_category("Desktop")
        self.game = self.add_game("Title")
        steam_store._cache.clear()
        self.enterContext(patch.object(redists, "get_redists_path",
                                       return_value=Path(os.environ["VAULTPLAY_DB_PATH"] + ".json")))

    def add_game(self, name, category="Desktop", app_id=123):
        gid = db.upsert_game(name, "/games/" + name, name, "folder", None, 1, "portable", category)
        db.upsert_metadata(gid, {"title": name, "steam_app_id": app_id})
        return gid

    def test_shared_steam_queries(self):
        response = Mock(status_code=200)
        response.json.return_value = {"items": [{"name": "Title", "id": 123}]}
        with patch.object(metadata.SESSION, "get", return_value=response) as search:
            self.assertEqual(metadata.steam_search_app_id("Title"), 123)
            self.assertEqual(metadata.steam_search_results("  TITLE  ")[0]["id"], 123)
            search.assert_called_once()

        data = {"name": "Title", "pc_requirements": {"minimum": ".NET Framework 3.5"}}
        response.json.return_value = {"123": {"success": True, "data": data}}

        def request(*args, **kwargs):
            time.sleep(.03)
            return response

        with patch.object(steam_store.SESSION, "get", side_effect=request) as get:
            with ThreadPoolExecutor(6) as pool:
                self.assertEqual(list(pool.map(steam_store.get_app_details, [123]*6)), [data]*6)
            steam_store.fetch_fields(123)
            trailers.fetch_steam_trailer(123)
            trailers.fetch_steam_screenshots(123)
            self.assertEqual(steamdb.detect_redists_for_game(123)["verbs"], ["dotnet35"])
            get.assert_called_once()

    def test_recommendations(self):
        reports = [{"responses": {"protonVersion": version}} for version in
                   ["GE-Proton10-3", "GE-Proton 10.27", "Proton 9.0-4", None, {}, "native", "unknown"]]
        reports.append({"protonVersion": "Proton 9.0", "runs": False})
        counts, n = protondb.count_versions(reports)
        self.assertEqual((counts, n), ({"GE-Proton 10": 2, "9.0": 1}, 3))
        self.assertEqual(protondb.top_version(dict(counts, __sample__=3)), "GE-Proton 10")
        installed = [("Wine 9.0", "wine"), ("Proton 9.1", "other"),
                     ("GE-Proton 10.2", "old"), ("ge-proton-10.27", "latest")]
        self.assertIsNone(protondb.match_to_installed("9.0", installed))
        self.assertIsNone(protondb.match_to_installed("GE-Proton 1", installed))
        self.assertEqual(protondb.match_to_installed("GE-Proton 10", installed), "latest")
        self.assertEqual(protondb.get_steam_install_url("experimental"), ("steam://install/1493710", True))
        self.assertFalse(protondb.get_steam_install_url("GE-Proton 10.0")[1])
        self.assertFalse(protondb.get_steam_install_url("1.0")[1])
        runner = Path(tempfile.mkdtemp(dir=tmp.name))
        (runner / "proton").touch()
        self.assertFalse(protondb.runner_executable(runner))
        (runner / "proton").chmod(0o755)
        self.assertTrue(protondb.runner_executable(runner))

    def test_picker_normalizes_legacy_votes(self):
        counts, sample, best = protondb.recommendations({
            "protondb_version_counts": '{"GE-Proton 10.1":3,"GE-Proton10-10":2,"__sample__":5,"bad":20}',
            "recommended_proton": "bad"})
        self.assertEqual((counts, sample, best), ({"GE-Proton 10": 5}, 5, "GE-Proton 10"))
        installed = [("GE-Proton 10.9", "ge-proton-10.9"), ("GE-Proton 10.1", "ge-proton-10.1")]
        self.assertEqual(len(protondb.picker_items(installed, counts)), 2)
        self.assertEqual(protondb.match_to_installed(best, installed), "ge-proton-10.9")
        tags = [{"tag": "GE-Proton" + version, "download_url": "url"}
                for version in ("11-1", "10-3", "10-15")]
        self.assertEqual(protondb.best_ge_release(best, tags)["tag"], "GE-Proton10-15")

    def test_explicit_rematch_only_does_one_proton_lookup(self):
        from ui.catalog.edit_metadata_dialog import _RefetchWorker
        with patch.object(steam_store, "get_app_details", return_value={"name":"New"}), \
             patch.object(metadata, "_detect_trailer_and_gallery"), \
             patch.object(protondb, "fetch_and_store") as proton, \
             patch.object(redists, "refresh_single_game") as deps:
            _RefetchWorker(self.game, 999, "Title").run()
            proton.assert_called_once_with(self.game)
            deps.assert_called_once_with(999, "New")
            self.assertEqual(db.get_game(self.game)["steam_app_id"], 999)

    def test_protondb_cache_partial_failure_and_rematch(self):
        db.update_protondb(self.game, "gold", "9.0", 10, 88, {"9.0": 2})
        with patch.object(protondb, "fetch_summary", return_value={"tier": "silver", "total_reports": 11}), \
             patch.object(protondb, "fetch_reports", return_value=None) as get, \
             patch.object(protondb, "fetch_counts") as counts:
            result = protondb.fetch_and_store(self.game)
            get.assert_called_once_with(88, 123)
            counts.assert_not_called()
        self.assertEqual(result["recommended_proton"], "9.0")
        self.assertEqual(db.get_game(self.game)["protondb_tier"], "silver")
        db.upsert_metadata(self.game, {"title": "Changed", "steam_app_id": 999})
        self.assertFalse(db.update_protondb(self.game, "gold", "8.0", expected_app_id=123))
        game = db.get_game(self.game)
        for field in ("protondb_tier", "protondb_internal_id", "recommended_proton", "protondb_version_counts"):
            self.assertIsNone(game[field])
        with patch.object(protondb, "fetch_summary", return_value=None), \
             patch.object(protondb, "fetch_counts", return_value=None) as counts:
            self.assertEqual(protondb.fetch_and_store_batch([self.game, self.add_game("second")]), 0)
            counts.assert_called_once()
        self.assertIsNone(db.get_game(self.game)["protondb_tier"])

    def test_depot_boundaries_and_failures(self):
        parse = redist_depots.parse_redist_depots
        self.assertIsNone(parse('ERROR: App info not found'))
        self.assertIsNone(parse('"depots" { "228989" { "depotfromapp" "228980" }'))
        self.assertEqual(parse('"depots" {}'), [])
        self.assertEqual(parse('"depots" { "228981" {} "999" {"depotfromapp" "228980"} }'), [])
        self.assertEqual(parse('"depots" { "229020" {"depotfromapp" "228980"} '
                               '"229007" {"depotfromapp" "228980"} }'), ["openal", "dotnet48"])
        redists.save_redists({"123": ["openal"]})
        self.add_game("duplicate")
        db.upsert_category("Console")
        db.set_category_platform("Console", "psp")
        self.add_game("console", "Console", 234)
        with patch("shutil.which", return_value="steamcmd"), \
             patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("test", 30)) as run:
            self.assertEqual(redists.refresh_all(), 0)
            run.assert_called_once()
        self.assertEqual(redists.lookup(123), ["openal"])
        with patch.object(redists, "_query_steamcmd", return_value=[]):
            self.assertEqual(redists.refresh_single_game(123), [])
            self.assertEqual(redists.lookup(123), [])


if __name__ == "__main__":
    unittest.main()
