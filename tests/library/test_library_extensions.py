"""Synthetic archives and independent PC databases. No external requests or real installs."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

tmp = tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name, VAULTPLAY_CONFIG_DIR=tmp.name, VAULTPLAY_DB_PATH=tmp.name + "/db")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from library import archive_checks
import db
from install import installer
from library import library_tools
from catalog import metadata
from storage import personal_data
from saves import save_layout
from saves import save_profiles
from saves import save_restore
from library import scan_reconcile
from library import scanner
from storage import shared_library
from catalog import steam_store
from catalog import store_extras
from ui.window.workers import BulkMetadataWorker


class Extensions(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir=tmp.name))
        self.share = self.root / "share"
        self.share.mkdir()
        self.nas = self.root / "Library"
        self.folder = self.nas / "PC" / "Example"
        self.folder.mkdir(parents=True)
        self.zip = self.folder / "Game v1.2.zip"
        with zipfile.ZipFile(self.zip, "w") as archive:
            archive.writestr("_CommonRedist/DirectX/DXSETUP.exe", b"x")
            archive.writestr("Example.exe", b"example-game")
        self.pc("one")
        blocker = patch("requests.Session.request", side_effect=AssertionError("Unexpected network"))
        self.net = blocker.start()
        self.addCleanup(blocker.stop)

    def pc(self, name):
        os.environ["VAULTPLAY_DB_PATH"] = str(self.root / (name + ".db"))
        db.init_db()
        db.set_setting("trailer_auto_fetch", "false")
        db.set_setting("protondb_auto_fetch", "false")

    def game(self, name="Example"):
        return db.upsert_game(name, str(self.folder), name, "zip", self.zip.name, 1, "portable", "PC")

    def scan(self, target=None):
        result = scan_reconcile.scan_and_reconcile(str(self.nas), target=target)
        self.assertEqual(result["errors"], [])
        return result

    def test_two_pcs_one_classification_and_integrity_test(self):
        shared_library.connect(self.share)
        with zipfile.ZipFile(self.folder / "Update v2.0.zip", "w") as z:
            z.writestr("update.exe", b"patch")
        self.scan()
        g = db.get_all_games()[0]
        self.assertEqual(g["install_tag"], "portable")
        self.assertEqual(g["archive_name"], self.zip.name)
        self.assertTrue(archive_checks.check(g["id"], run=True).startswith("Verified"))
        self.pc("two")
        shared_library.connect(self.share)
        self.nas = Path(shutil.copytree(self.nas, self.root / "AnotherMount"))
        with patch.object(scanner, "classify_folder", side_effect=AssertionError("Reopened game")), \
             patch.object(scanner, "_peek_archive_exes", side_effect=AssertionError("Reopened add-on")), \
             patch.object(archive_checks, "test", side_effect=AssertionError("Retested")):
            self.scan()
            g = db.get_all_games()[0]
            addon, = db.get_addons_for_game(g["id"])
            self.assertTrue(Path(addon["nas_path"]).is_relative_to(self.nas))
            self.assertTrue(archive_checks.check(g["id"], run=True).startswith("Verified"))
            self.scan()
        arc = self.nas / "PC" / "Example" / self.zip.name
        arc.write_bytes(arc.read_bytes().replace(b"example-game", b"changed-game"))
        with patch.object(scanner, "classify_folder", wraps=scanner.classify_folder) as classify:
            self.scan()
            self.assertEqual(classify.call_count, 1)
        self.assertIn("changed", archive_checks.check(g["id"]))
        self.assertTrue(archive_checks.check(g["id"], run=True).startswith("Corrupted"))

    def test_classify_across_formats_and_check_parts(self):
        (self.folder / "Patch.rar").write_bytes(b"p")
        self.assertEqual(scanner.classify_folder(self.folder)["archive_name"], self.zip.name)
        for name in ("x.7z.001", "x.7z.003", "x.part1.rar", "x.part3.rar"):
            (self.folder / name).touch()
        for name in ("x.7z.001", "x.part1.rar"):
            self.assertTrue(archive_checks.volumes(self.folder / name)[1])

    @unittest.skipUnless(shutil.which("7z"), "7-Zip is optional")
    def test_real_multipart_7z(self):
        archive = self.folder / "example.7z"
        source = self.root / "setup.exe"
        source.write_bytes(bytes(range(256)) * 8)
        subprocess.run(["7z", "a", "-mx=0", "-v1k", str(archive), str(source)],
                       check=True, capture_output=True)
        first = self.folder / "example.7z.001"
        self.assertEqual(archive_checks.test(first), archive_checks.GOOD)
        self.assertEqual(scanner.classify_folder(self.folder)["install_tag"], "installer")
        middle = self.folder / "example.7z.002"
        middle.rename(self.root / middle.name)
        self.assertTrue(archive_checks.volumes(first)[1])

    def test_target_and_reversible_removal(self):
        other = self.nas / "PC" / "Elsewhere"
        other.mkdir()
        (other / "game.exe").touch()
        self.scan()
        gid = next(g["id"] for g in db.get_all_games() if g["folder_name"] == "Elsewhere")
        db.set_notes(gid, "keep")
        other.rename(self.root / "moved")
        self.scan(self.folder)
        self.assertFalse(db.get_game(gid)["missing_from_nas"])
        self.scan()
        self.assertTrue(db.get_game(gid)["missing_from_nas"])
        db.add_notification("nas_update", "Example", "check", game_id=gid)
        self.assertEqual(library_tools.remove([gid], missing_only=True), 1)
        self.assertIsNone(db.get_game(gid))
        self.assertFalse(db.get_notifications())
        self.assertFalse(db.get_unread_count())
        self.assertFalse(db.delete_unused_game(gid))
        (self.root / "moved").rename(other)
        self.scan()
        self.assertIsNone(db.get_game(gid))
        library_tools.undo([gid])
        self.assertEqual(db.get_unread_count(), 1)
        self.assertEqual(db.get_notes(gid), "keep")
        self.scan()
        self.assertFalse(db.get_game(gid)["missing_from_nas"])
        with self.assertRaises(ValueError):
            self.scan(self.root)

    def test_keyless_store_tags_protected_match_and_suggestions(self):
        gid = self.game()
        details = {"name": "Example", "categories": [{"description":"Shared/Split Screen Co-op"}],
                   "metacritic": {"score": 91}, "achievements": {"total": 40}}
        with patch.object(metadata, "_steam_id_by_search", return_value=100), \
             patch.object(steam_store, "get_app_details", return_value=details) as lookup:
            self.assertTrue(metadata.fetch_metadata_for_game(gid, "", "", "", "alternate"))
            lookup.assert_called_once_with(100)
        tags = {t["name"] for t in db.get_tags_for_game(gid)}
        self.assertTrue({"multiplayer", "local co-op", "split-screen"} <= tags)
        self.assertEqual(json.loads(db.get_game(gid)["store_features"])["Metacritic"], 91)
        with patch.object(metadata, "_steam_id_by_search", side_effect=AssertionError("Repeated title search")), \
             patch.object(steam_store, "get_app_details", return_value=None):
            self.assertFalse(metadata.fetch_metadata_for_game(gid, "", "", "", "alternate"))
            self.assertEqual(db.get_game(gid)["title"], "Example")
        db.upsert_metadata(gid, {"title":"Pinned","steam_app_id": 100,"cover_url":"custom"})
        db.set_metadata_user_edited(gid, True)
        with patch.object(steam_store, "get_app_details", return_value=None), \
             patch.object(metadata, "sgdb_search") as sg:
            BulkMetadataWorker([gid]).run()
            sg.assert_not_called()
        g = db.get_game(gid)
        self.assertEqual((g["title"],g["steam_app_id"],g["cover_url"],g["user_edited"]), ("Pinned",100,"custom",1))
        other = self.game("Related")
        metadata.sync_tags_from_genres(other, ["multiplayer"])
        self.assertEqual(library_tools.related(gid)[0]["id"], other)
        db.upsert_metadata(other, {"title":"Pinned","steam_app_id":100})
        self.assertEqual(len(library_tools.duplicates()), 1)
        self.assertFalse(library_tools.related(gid))
        self.net.assert_not_called()

    def test_proton_due_and_detail_changes(self):
        g = self.game()
        db.upsert_metadata(g, {"title":"Example","steam_app_id":100})
        db.update_protondb(g,"gold","8.0")
        self.assertFalse(db.get_games_for_protondb(due_days=7))
        with db.get_connection() as c:
            c.execute("UPDATE metadata SET protondb_fetched_at=datetime('now','-8 days')")
        self.assertTrue(db.get_games_for_protondb(due_days=7))
        self.assertFalse(db.get_games_for_protondb(due_days=7, installed_only=True))
        with db.get_connection() as c:
            c.execute("UPDATE games SET proton_excluded=1")
        self.assertFalse(db.get_games_for_protondb(due_days=7))
        db.update_protondb(g,"gold","9.0")
        self.assertIn("8.0 → 9.0", db.get_game(g)["proton_change"])
        self.assertFalse(db.get_notifications())

    def test_gog_and_recovery(self):
        game = {"folder_name":"Example-(124569)", "nas_path": str(self.folder)}
        self.assertIsNone(store_extras.gog_hint(game))
        (self.folder / "goggame-123456.info").touch()
        facts = {}
        with patch.object(store_extras,"gog_details",return_value={"title":"Example"}):
            store_extras.fill_gog(facts, game, "Example")
        self.assertEqual(facts["gog_product_id"], 123456)
        self.assertNotIn("steam_app_id", facts)
        gid = self.game()
        def fail(gid, options, cb):
            cb("Extracting", 10, "started")
            raise RuntimeError("interrupted")
        with self.assertRaises(RuntimeError):
            library_tools.tracked_install(fail, gid, {}, None)
        self.assertEqual(library_tools.interrupted()[0]["stage"], "Extracting")
        library_tools.dismiss(gid)
        self.assertFalse(library_tools.interrupted())
        self.assertTrue(self.zip.exists())

    def test_trailers_use_gog_association(self):
        from media import trailers
        gid = self.game()
        db.upsert_metadata(gid, {"title":"Example", "gog_product_id":123456})
        row, = db.get_games_missing_trailer()
        self.assertEqual(row["gog_product_id"], 123456)
        with patch.object(trailers, "_gog_search_product_id", side_effect=AssertionError("Repeated title search")), \
             patch.object(trailers.SESSION, "get") as request:
            request.return_value.json.return_value = {"videos":[{"youtube_id":"example"}]}
            data = trailers.detect_trailer_for_game(None, "Example", gog_product_id=row["gog_product_id"])
            self.assertEqual(data["source"], "gog")
            self.assertIn("123456", request.call_args.args[0])

    def test_seed_scanned_library_after_connecting(self):
        self.scan()
        gid = db.get_all_games()[0]["id"]
        archive_checks.check(gid, run=True)
        shared_library.connect(self.share)
        self.assertEqual(shared_library.sync(seed=True)["errors"], 0)
        self.pc("second")
        shared_library.connect(self.share)
        with patch.object(scanner, "classify_folder", side_effect=AssertionError("Rescanned")), \
             patch.object(archive_checks, "test", side_effect=AssertionError("Retested")):
            self.scan()
            gid = db.get_all_games()[0]["id"]
            self.assertTrue(archive_checks.check(gid, run=True).startswith("Verified"))

    def test_retry_preserves_partial_extraction_and_unrelated_files(self):
        gid = self.game()
        db.set_setting("tmp_path", str(self.root / "scratch"))
        ctx = installer._InstallCtx(gid, db.get_game(gid), {"install_tag":"installer"}, None)
        ctx.tmp_path.mkdir(parents=True)
        partial = ctx.tmp_path / "setup.exe"
        partial.write_bytes(b"partial")
        self.assertIsNone(installer._extract_install_source(ctx))
        self.assertNotEqual(ctx.source_path, partial.parent)
        self.assertEqual((ctx.source_path / "Example.exe").read_bytes(), b"example-game")
        portable = installer._InstallCtx(gid, db.get_game(gid), {}, None)
        portable.source_path = self.folder
        with patch.object(installer, "_install_pending_addons", return_value={"failed":[]}), \
             patch.object(installer, "_record_installed_version"), patch.object(db, "record_install"):
            installer._finish_install(portable, None, [], {}, {})
        self.assertEqual(partial.read_bytes(), b"partial")
        self.assertFalse(any(k.startswith("tmp_complete:") for k in personal_data.export_data()["settings"]))

    def test_restore_reports_shortcut_failures(self):
        gid = self.game()
        exe = self.root / "Game.exe"
        exe.touch()
        db.set_setting("wine_prefix_root", str(self.root / "prefixes"))
        db.record_install(gid, str(self.root), "", exe_path=str(exe))
        def create(path, **kwargs):
            path.mkdir(parents=True)
            (path / "system.reg").touch()
            return True
        with patch.object(installer, "create_wine_prefix", side_effect=create), \
             patch.object(installer, "map_all_drives"), \
             patch.object(installer, "create_direct_desktop", side_effect=OSError("read only")), \
             patch.object(installer, "_extract_launch_info", return_value=("wine game.exe", str(self.root), "")):
            report = personal_data.restore_installs([gid])
        self.assertEqual(report["prefixes_created"], ["Example"])
        self.assertFalse(report["launchers"])
        self.assertIn("read only", report["errors"][0])
        self.assertTrue(Path(db.get_game(gid)["wine_prefix"]).is_dir())

    def test_first_run_restore(self):
        gid = self.game()
        exe = self.root / "Game.exe"
        exe.touch()
        prefix = self.root / "Wine"
        live = prefix / "drive_c/users/player/MyGame"
        root = self.root / "Backup"
        saved = save_layout.main_dir(root, "Example")
        saved.mkdir(parents=True)
        (saved / "save").write_text("character")
        db.set_save_paths(gid, str(saved), str(live))
        db.set_setting("save_backup_root", str(root))
        db.set_setting("save_backup_enabled", "true")
        db.record_install(gid, str(self.root), str(prefix), exe_path=str(exe))
        db.create_smart_collection("Ready", {"installed":True})
        save_restore.write_manifest(root, "Example", live)
        export = personal_data.export_data()
        self.pc("restore")
        report = personal_data.import_data(export)
        def initialize(path, **kwargs):
            live.parent.mkdir(parents=True)
            (path / "system.reg").touch()
            return True
        with patch.object(installer,"create_wine_prefix",side_effect=initialize), \
             patch.object(installer, "map_all_drives"), \
             patch.object(installer, "APPS_DIR", self.root / "launchers"), \
             patch.object(installer,"_extract_launch_info",return_value=("wine game.exe", str(self.root), "")):
            results = personal_data.restore_installs(report["installs"])
        self.assertFalse(results["errors"], results)
        self.assertTrue(live.is_symlink(), results)
        self.assertEqual(live.resolve(), saved.resolve())
        self.assertTrue(Path(db.get_game(report["installs"][0])["desktop_path"]).is_file())
        self.assertTrue(db.get_collections()[0]["rules"])
        restored_gid = report["installs"][0]
        mage = save_profiles.create(restored_gid, "Mage", "Act 2")
        (live / "save").write_text("mage")
        save_profiles.set_default(restored_gid, mage)
        export_two = personal_data.export_data()
        # Simulate a clean OS with the games and save backup drive intact.
        prefix.rename(self.root / "old-Wine")
        self.pc("named-save")
        installed = personal_data.import_data(export_two)["installs"]
        with patch.object(installer, "create_wine_prefix", side_effect=initialize), \
             patch.object(installer, "map_all_drives"), \
             patch.object(installer, "APPS_DIR", self.root / "launchers"), \
             patch.object(installer, "_extract_launch_info", return_value=("wine game.exe", str(self.root), "")):
            results = personal_data.restore_installs(installed)
        self.assertFalse(results["errors"], results)
        self.assertEqual(save_profiles.default_profile(installed[0]), mage)
        self.assertEqual(save_profiles.active_name(installed[0]), "Mage")
        self.assertEqual((live / "save").read_text(), "mage")
        self.assertEqual((saved / "save").read_text(), "character")
        self.pc("installs-only")
        self.assertTrue(personal_data.import_data(export, ("installs",))["installs"])


if __name__ == "__main__":
    unittest.main()
