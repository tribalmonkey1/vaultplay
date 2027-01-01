"""Regression coverage for installed games, launch checks, history and smart rules."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

home = tempfile.TemporaryDirectory()
os.environ.update(HOME=home.name, VAULTPLAY_CONFIG_DIR=home.name)
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import db
from install import install_checks
from install import install_discovery
from install import installer
from launch import launch_options
from launch import protondb
from saves import save_history
from library import scan_reconcile


class Features(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir=home.name))
        os.environ["VAULTPLAY_DB_PATH"] = str(self.root / "library.db")
        db.init_db()
        db.upsert_category("PC")
        self.gid = db.upsert_game("Path of Exile", str(self.root), "Path of Exile", "folder",
                                  None, 12, "portable", "PC")
        self.folder = self.root / "Games" / "pathofexile"
        self.folder.mkdir(parents=True)
        self.exe = self.folder / "PathOfExile.exe"
        self.exe.touch()
        db.set_install_paths([str(self.folder.parent)])
        db.set_setting("wine_prefix_root", str(self.root / "prefixes"))
        self.enterContext(patch.object(installer, "APPS_DIR", self.root / "shortcuts"))

    def test_discovery_ignores_non_games_and_stops_after_adoption(self):
        prefix = self.root / "prefixes" / "poe"
        prefix.mkdir(parents=True)
        (prefix / "system.reg").touch()
        (self.folder.parent / "Photos").mkdir()
        installer.APPS_DIR.mkdir()
        desktop = installer.APPS_DIR / "unknown.desktop"
        desktop.write_text(f"[Desktop Entry]\nName=Test\nExec=wine \"{self.exe}\"\n")
        available, found = install_discovery.discover()
        self.assertEqual(len(available), 1)
        self.assertEqual(found, [dict(path=str(self.folder), game_id=self.gid,
                                      prefix=str(prefix), desktop=str(desktop))])
        self.assertFalse(db.get_game(self.gid)["is_installed"])
        db.set_setting("ignored_install_paths", json.dumps([str(self.folder)]))
        self.assertFalse(install_discovery.discover()[1])
        self.assertEqual(install_discovery.discover(self.folder)[1], found)
        db.record_install(self.gid, str(self.folder), str(prefix))
        self.assertFalse(install_discovery.discover(self.folder)[1])

    def test_ambiguous_prefix_and_folder_outside_library(self):
        for title in ("Path of Exile", "PathOfExile"):
            path = self.root / "prefixes" / title
            path.mkdir(parents=True)
            (path / "system.reg").touch()
        self.assertEqual(install_discovery.discover()[1][0]["prefix"], "")
        other = self.root / "Another game"
        other.mkdir()
        self.assertIsNone(install_discovery.discover(other)[1][0]["game_id"])
        gid = install_discovery.new_local_game("New Game", str(other))
        other.rmdir()
        scan_reconcile.reconcile_missing(self.root, {"total": 1, "new_game_ids": []})
        self.assertFalse(db.get_game(gid)["missing_from_nas"])

    def test_preview_never_writes_and_membership_updates(self):
        rules = {"installed": 0, "favorite": 1}
        db.set_favorite(self.gid, True)
        self.assertEqual([r["id"] for r in db.preview_collection(rules)], [self.gid])
        self.assertEqual(db.get_collections(), [])
        cid = db.create_smart_collection("Install next", rules)
        self.assertEqual(db.get_game_ids_in_collection(cid), [self.gid])
        self.assertEqual(db.get_collections_for_tile_menu(), [])
        db.set_favorite(self.gid, False)
        self.assertEqual(db.get_collection_game_count(cid), 0)
        db.delete_collection(cid)
        with db.get_connection() as conn:
            self.assertIsNone(conn.execute("SELECT * FROM smart_collections").fetchone())

    def test_verified_rollback_and_recovery(self):
        game_save = self.folder / "slot1"
        game_save.write_bytes(b"first")
        stamp = save_history.snapshot(self.folder)
        self.assertIsNone(save_history.snapshot(self.folder))
        self.assertIn("-", save_history.versions(self.folder)[0]["date"])
        game_save.write_bytes(b"second")
        safety = save_history.restore(self.folder, stamp)
        self.assertEqual(game_save.read_bytes(), b"first")
        save_history.restore(self.folder, safety)
        self.assertEqual(game_save.read_bytes(), b"second")
        history = self.folder.parent / ".vaultplay-history" / self.folder.name
        (history / stamp / "data" / game_save.name).write_bytes(b"corrupted")
        with self.assertRaises(ValueError):
            save_history.restore(self.folder, stamp)
        self.assertEqual(game_save.read_bytes(), b"second")
        (self.folder / "link").symlink_to(game_save)
        with self.assertRaises(ValueError):
            save_history.snapshot(self.folder)

    def test_history_retention(self):
        with patch.object(save_history, "KEEP", 2):
            for n in range(4):
                self.exe.write_text(str(n))
                save_history.snapshot(self.folder)
        self.assertEqual(len(save_history.versions(self.folder)), 2)

    def test_reports_distinguish_negative_and_custom(self):
        reports = [{"responses": {"protonVersion": "10.0-4", **r}} for r in [
            {}, {"variant": "experimental"}, {"variant": "custom", "customProtonVersion": "GE-Proton11-4-x86_64"},
            {"variant": "custom", "notes": {"variant": "Proton-CachyOS"}},
            {"variant": "custom", "customProtonVersion": "GE-Proton11-2", "startsPlay": "no"},
            {"verdict": "no"}, {"variant": "native"}]]
        raw, votes = protondb.layer_counts(reports)
        self.assertEqual(raw, {"10.0": 2, "GE-Proton 11": 2, "CachyOS": 1, "experimental": 1, "native": 1})
        self.assertEqual(votes, {"10.0": 1, "GE-Proton 11": 1, "experimental": 1})
        with patch.object(protondb, "_compute_hash", return_value=123), \
             patch.object(protondb, "fetch_reports", return_value=reports) as fetch:
            protondb._reports_for_app(99, 22, {"reports": 1, "timestamp": 2})
            fetch.assert_called_once_with(123, 99)

    def test_dependency_log_and_disk_budget(self):
        messages = ["err:module:import_dll Library MSVCP140.dll (which is needed by foo) not found",
                    "error while loading shared libraries: libGL.so.1: cannot open shared object file",
                    "info: Library abc.dll loaded"]
        found = list(install_checks.missing_libraries(messages))
        self.assertEqual(found, ["msvcp140.dll", "libgl.so.1"])
        summary, path = install_checks.diagnostic(db.get_game(self.gid), found, "Missing DLLs")
        self.assertIn(summary, Path(path).read_text())
        db.set_setting("tmp_path", str(self.root))
        rows = install_checks.estimate(dict(size_bytes=100, file_type="zip"), "installer",
                                       self.folder, self.root / "new", 50)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["need"], 500 + install_checks.GIB)

    def test_pci_fallback_filters_non_graphics_devices(self):
        for code in ("0x030000", "0x040000"):
            device = self.root / code
            device.mkdir()
            (device / "class").write_text(code)
            (device / "vendor").write_text("0x10de")
        self.assertEqual(launch_options._pci_graphics(self.root), [{"name": "0x030000", "vendor": "nvidia"}])


if __name__ == "__main__":
    unittest.main()
