"""Regression checks for recovery and cleanup, with a disposable library."""
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

home = tempfile.TemporaryDirectory()
os.environ.update(HOME=home.name, VAULTPLAY_CONFIG_DIR=home.name,
                  VAULTPLAY_DB_PATH=home.name + "/db.sqlite")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import db
from storage import dbsafety
from library import games_roots
from install.install_files import put_folder
from install import installer
from library import scan_reconcile
from install import uninstall_guard


class Integrity(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir=home.name))
        self.nas = self.root / "source"
        self.games = self.root / "local"
        os.environ.update(VAULTPLAY_CONFIG_DIR=str(self.root),
                          VAULTPLAY_DB_PATH=str(self.root / "library.db"))
        db.init_db()
        db.upsert_category("PC")
        db.set_install_paths([str(self.games)])

    def game(self, name="Example", cat="PC", archive=False):
        folder = self.nas / cat / name
        folder.mkdir(parents=True)
        return db.upsert_game(name, str(folder), name,
                              "zip" if archive else "folder",
                              "game.zip" if archive else None, 20,
                              "portable" if cat == "PC" else "emulator", cat)

    def test_indexed_scope_boundaries(self):
        from library import scan_reconcile
        games = [dict(category="PC", folder_name=str(i), nas_path="/pc/" + path, file_type="folder")
                 for i, path in enumerate(("skip", "skip/sub/game", "skipper", "ok", "../other"))]
        games.append(dict(games[2], file_type="local"))
        scope = {"target":"/pc", "skipped":["/pc/skip"], "selection":[["PC",str(i)] for i in range(3)]}
        self.assertEqual(list(scan_reconcile._scoped_games(games, scope)), [games[2]])
        scope["selection"] = []
        self.assertEqual(list(scan_reconcile._scoped_games(games, scope)), [])

    def test_invalid_restore_preserves_library(self):
        gid = self.game()
        path = self.root / "not a real backup.db"
        self.assertFalse(dbsafety.restore_backup(path))
        self.assertFalse(path.exists())
        with sqlite3.connect(path) as unrelated:
            unrelated.execute("CREATE TABLE example (id INTEGER)")
        unrelated.close()
        self.assertFalse(dbsafety.restore_backup(path))
        path.write_bytes(b"broken")
        self.assertFalse(dbsafety.restore_backup(path))
        self.assertIsNotNone(db.get_game(gid))
        self.assertEqual(dbsafety.list_backups(), [])

    def test_recovery_point_required_and_rotation_safe(self):
        db.set_setting("example", "original")
        first = dbsafety.backup_now()
        db.set_setting("example", "latest")
        second = dbsafety.backup_now()
        self.assertNotEqual(first, second)
        self.assertEqual(set(dbsafety.list_backups()), {first, second})
        with patch.object(dbsafety, "backup_now", return_value=None):
            self.assertFalse(dbsafety.restore_backup(first))
        self.assertEqual(db.get_setting("example"), "latest")
        with patch.object(dbsafety, "MAX_BACKUPS", 1):
            self.assertTrue(dbsafety.restore_backup(first))
        self.assertEqual(db.get_setting("example"), "original")
        recovery, = dbsafety.list_backups()
        self.assertIn("before_restore", recovery.name)
        self.assertTrue(dbsafety.restore_backup(recovery))
        self.assertEqual(db.get_setting("example"), "latest")

    def test_scan_keeps_personal_data_without_playtime(self):
        keep = [self.game(name) for name in ("Notes", "Sort", "Save", "Extra", "Tag")]
        db.set_notes(keep[0], "chapter three")
        db.set_sort_name(keep[1], "Custom")
        db.set_save_paths(keep[2], save_source_path="saves")
        db.add_save_extra_path(keep[3], "achievements", "backup")
        db.add_tag_to_game(keep[4], db.get_or_create_tag("Shared")["id"])
        duplicate = self.game("Unused")
        current = self.game("Present")
        self.assertFalse(db.merge_renamed_game(current, keep[0]))
        result = scan_reconcile.reconcile_missing(str(self.nas), {
            "total": 1, "seen": [("PC", "Present")], "categories": ["PC"]})
        self.assertEqual(result["superseded_deleted_ids"], {duplicate})
        for gid in keep:
            self.assertTrue(db.get_game(gid)["missing_from_nas"])
            self.assertFalse(db.delete_unused_game(gid))
        self.assertFalse(db.get_game(current)["missing_from_nas"])

    def test_protected_folders_and_shared_shortcuts(self):
        gid = self.game()
        sibling = self.game("Other")
        shortcut = self.root / "shared.desktop"
        db.record_install(sibling, str(self.games / "Other"), "",
                          exe_path=str(self.games / "Extra" / "start.exe"),
                          desktop_path=str(shortcut))
        db.set_setting("save_backup_root", str(self.root / "saves"))
        custom = self.root / "external"
        games_roots.set_games_path("PC", str(custom))
        for path in (self.nas / "PC" / "Example", self.nas, custom / "game",
                     self.root / "saves" / "manual", self.games, self.games / "Extra",
                     self.games / "Other" / "child", shortcut, Path("relative/path")):
            self.assertTrue(uninstall_guard.block_reason(str(path), gid), str(path))
        self.assertIsNone(uninstall_guard.block_reason(str(self.games / "Example"), gid))
        with patch.object(db, "get_install_paths", side_effect=OSError("unavailable")):
            self.assertTrue(uninstall_guard.block_reason(str(self.games / "Example"), gid))

    def test_failed_uninstall_can_retry_without_losing_the_shortcut(self):
        from PyQt6.QtWidgets import QDialog
        from ui.detail.launch import GameDetailLaunchMixin
        gid = self.game()
        folder = self.games / "Example"
        folder.mkdir(parents=True)
        shortcut = self.root / "Example.desktop"
        shortcut.touch()
        db.record_install(gid, str(folder), "", desktop_path=str(shortcut))
        view = Mock(_game_id=gid)
        with patch("ui.install.uninstall_dialog.UninstallDialog") as dialog, \
             patch("ui.detail.launch.QMessageBox.warning") as warning:
            dlg = dialog.return_value
            dlg.exec.return_value = QDialog.DialogCode.Accepted
            dlg.remove_record.return_value = dlg.delete_files.return_value = True
            dlg.delete_prefix.return_value = False
            with patch("ui.detail.launch.shutil.rmtree", side_effect=PermissionError("busy")):
                GameDetailLaunchMixin._on_uninstall_clicked(view)
            warning.assert_called_once()
            self.assertTrue(db.get_game(gid)["is_installed"])
            self.assertTrue(shortcut.exists())
            GameDetailLaunchMixin._on_uninstall_clicked(view)
        self.assertFalse(folder.exists())
        self.assertFalse(shortcut.exists())
        self.assertFalse(db.get_game(gid)["is_installed"])

    def test_failed_reinstall_preserves_existing_game(self):
        db.upsert_category("PS1")
        db.set_category_platform("PS1", "ps1")

        def broken(source, archive, kind, folder, progress):
            folder.mkdir(parents=True)
            (folder / "partial").write_bytes(b"x")
            return False

        for cat in ("PC", "PS1"):
            gid = self.game(cat, cat, archive=True)
            dest = self.games / cat
            dest.mkdir(parents=True)
            (dest / "old").write_bytes(b"original")
            with patch.object(installer, "extract_archive", side_effect=broken), \
                 patch.object(installer, "_resolve_install_wine"):
                result = installer.run_install(gid, {"game_path": str(self.games)})
            self.assertFalse(result["success"])
            self.assertIn("Extraction failed", result["error"])
            self.assertFalse(result["tmp_path"])
            self.assertEqual((dest / "old").read_bytes(), b"original")
            self.assertFalse((dest / "partial").exists())
        self.assertFalse(list(self.games.glob(".vaultplay-*")))

    def test_empty_replacement_rollback_and_success(self):
        gid = self.game()
        dest = self.games / "Example"
        dest.mkdir(parents=True)
        (dest / "good").touch()
        self.assertTrue(put_folder(dest, gid, lambda folder: folder.mkdir()))
        self.assertTrue((dest / "good").exists())

        def populate(folder):
            folder.mkdir()
            (folder / "replacement").touch()

        rename = Path.rename
        def fail_swap(src, target):
            if src.name == "new":
                raise OSError("rename failed")
            return rename(src, target)

        with patch.object(Path, "rename", fail_swap), self.assertRaises(OSError):
            put_folder(dest, gid, populate)
        self.assertTrue((dest / "good").exists())
        self.assertIsNone(put_folder(dest, gid, populate))
        self.assertTrue((dest / "replacement").exists())
        self.assertFalse((dest / "good").exists())
        self.assertEqual(list(self.games.iterdir()), [dest])

    def test_alert_is_retried_if_notification_write_failed(self):
        with db.get_connection() as conn:
            conn.execute("""CREATE TRIGGER fail_insert BEFORE INSERT ON notifications
                            BEGIN SELECT RAISE(ABORT, 'simulated failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            db.upsert_version_update_notification([42])
        with db.get_connection() as conn:
            conn.execute("DROP TRIGGER fail_insert")
        db.upsert_version_update_notification([42])
        self.assertEqual(db.get_unread_count(), 1)
        self.assertIn("1 game has", db.get_notifications()[0]["message"])
        db.mark_all_read()
        db.upsert_version_update_notification([42, 42])
        self.assertEqual(db.get_unread_count(), 0)
        db.upsert_version_update_notification([42, 3])
        self.assertEqual(db.get_unread_count(), 1)
        self.assertEqual(len(db.get_notifications()), 1)


if __name__ == "__main__":
    unittest.main()
