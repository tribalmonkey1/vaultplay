"""Use only synthetic Wine prefixes and a disposable save root."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

tmp = tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name, VAULTPLAY_CONFIG_DIR=tmp.name, VAULTPLAY_DB_PATH=tmp.name + "/db")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db
from saves import save_backup as backup
from saves import save_layout as layout
from saves import save_restore as restore

db.init_db()


class Recovery(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp(dir=tmp.name))
        self.drive = base / "drive_c"
        self.live = self.drive / "users" / "steamuser" / "game"
        self.live.mkdir(parents=True)
        (self.live / "slot").write_text("live")
        self.root = base / "backups"
        self.saved = layout.main_dir(self.root, "Example")
        self.saved.mkdir(parents=True)
        (self.saved / "slot").write_text("old")
        self.previous = layout.replaced_dir(self.root, "Example")

    def test_live_link_requires_confirmation(self):
        db.set_setting("save_backup_enabled", "true")
        db.set_setting("save_backup_root", str(self.root))
        prefix = self.drive.parent
        gid = db.upsert_game("Example", str(prefix), "Example", "folder", None, 1, "portable", "PC")
        db.record_install(gid, str(prefix), str(prefix))
        restore.write_manifest(self.root, "Example", self.live)
        other = self.live.rename(self.live.with_name("character"))
        self.live.symlink_to(other)
        res = restore.auto_restore_after_install(gid)
        self.assertEqual(res["status"], "needs_confirm", res)
        self.assertEqual(self.live.resolve(), other)
        self.assertEqual((other/"slot").read_text(), "live")
        self.live.unlink()
        self.live.symlink_to(self.saved)
        self.assertEqual(restore.auto_restore_after_install(gid)["status"], "none")
        self.live.unlink()
        self.live.symlink_to(self.root/"missing")
        self.assertTrue(restore._needs_confirmation({"target":self.live, "canonical":self.saved}))

    def test_confirmed_overwrite_rolls_back(self):
        with self.assertRaises(backup.SaveMoveConflict):
            backup.move_and_link(self.live, self.root, "Example")
        for failure in ("symlink_to", "replace"):
            with patch.object(Path, failure, side_effect=OSError("test")), self.assertRaises(OSError):
                backup.move_and_link(self.live, self.root, "Example", True)
            self.assertFalse(self.live.is_symlink())
            self.assertEqual((self.live / "slot").read_text(), "live")
            self.assertEqual((self.saved / "slot").read_text(), "old")
        backup.move_and_link(self.live, self.root, "Example", True)
        self.assertTrue(self.live.is_symlink())
        self.assertEqual(next(self.previous.rglob("slot")).read_text(), "old")
        self.assertEqual((self.saved / "slot").read_text(), "live")
        self.assertEqual(restore.read_manifest(self.root, "Example")["source_rel"], "users/{USER}/game")

    def test_restore_failure_and_nested_paths(self):
        with patch.object(Path, "replace", side_effect=OSError("test")):
            self.assertFalse(restore.restore_main(self.saved, self.live, self.root, "Example")["ok"])
        self.assertEqual((self.live / "slot").read_text(), "live")
        self.assertFalse(restore.restore_main(self.saved, self.saved.parent, self.root, "Example")["ok"])
        self.assertFalse(restore.restore_main(self.saved / "missing", self.live, self.root, "Example")["ok"])
        result = restore.restore_main(self.saved, self.live, self.root, "Example")
        self.assertTrue(result["ok"])
        self.assertEqual((Path(result["moved_aside"]) / "slot").read_text(), "live")
        self.assertEqual((self.live / "slot").read_text(), "old")

    def test_merge_preserves_conflicts(self):
        (self.saved / "keep").write_text("another save")
        self.assertTrue(backup.repair_link(str(self.live), str(self.saved)))
        self.assertEqual((self.live / "slot").read_text(), "live")
        self.assertEqual((self.live / "keep").read_text(), "another save")
        self.assertEqual(next(self.previous.rglob("slot")).read_text(), "old")

    def test_legacy_extra_does_not_unlink_a_recreated_file(self):
        legacy = self.saved / "_extras" / "achievements.ini"
        legacy.parent.mkdir()
        legacy.write_text("backup")
        source = self.live / legacy.name
        source.write_text("new")
        migrated = backup._migrate_legacy_extra_canonical(legacy, str(source), self.root, "Example")
        self.assertEqual(migrated, layout.extras_dir(self.root, "Example") / source.name)
        self.assertEqual(migrated.read_text(), "backup")
        self.assertEqual(source.read_text(), "new")
        self.assertFalse(source.is_symlink())
        self.assertTrue(backup.repair_extra_file_link(str(source), str(migrated), self.previous))
        self.assertEqual(migrated.read_text(), "new")
        self.assertEqual(next(self.previous.rglob(source.name)).read_text(), "backup")

    def test_legacy_migration_rolls_back_when_relink_fails(self):
        legacy = self.saved / "_extras" / "stats.ini"
        legacy.parent.mkdir()
        legacy.write_text("progress")
        source = self.live / legacy.name
        source.symlink_to(legacy)
        with patch.object(Path, "replace", side_effect=OSError("test")):
            result = backup._migrate_legacy_extra_canonical(legacy, str(source), self.root, "Example")
        self.assertEqual(result, legacy)
        self.assertEqual(source.read_text(), "progress")
        result = backup._migrate_legacy_extra_canonical(legacy, str(source), self.root, "Example")
        self.assertEqual(source.resolve(), result)
        self.assertEqual(source.read_text(), "progress")

    def test_unsafe_manifests_and_stale_extra_record(self):
        path = restore.manifest_path(self.root, "Example")
        path.parent.mkdir(parents=True)
        (self.drive / "escape").symlink_to(self.root)
        for rel in (".", "/tmp/foo", "../other", "users/{USER}", "escape/other", 4):
            path.write_text(json.dumps({"source_rel": rel}))
            info = restore.find_restorable(self.root, "Example", self.drive, True)
            self.assertTrue(info["legacy_main"])
            self.assertIsNone(info["main"])
        src = self.live / "achievements.ini"
        src.write_text("old")
        saved = backup.move_and_link_file(src, self.root, "Example", self.drive)
        src.unlink()
        src.write_text("new")
        backup.move_and_link_file(src, self.root, "Example", self.drive, True)
        self.assertEqual(next(self.previous.rglob(src.name)).read_text(), "old")
        src.unlink()
        info = restore.find_restorable(self.root, "Example", self.drive, True)
        self.assertEqual(info["extras"][0]["canonical"], saved)
        self.assertTrue(restore.restore_extra(saved, src, self.root, "Example")["ok"])
        self.assertEqual(src.read_text(), "new")


if __name__ == "__main__":
    unittest.main()
