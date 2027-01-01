"""Only disposable save trees and Wine prefixes."""
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

tmp = tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name, VAULTPLAY_CONFIG_DIR=tmp.name)
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import db
from saves import save_backup
from saves import save_history
from saves import save_profiles as profiles
from saves import save_restore


class Profiles(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(dir=tmp.name))
        os.environ["VAULTPLAY_DB_PATH"] = str(self.base / "test.db")
        db.init_db()
        self.root = self.base / "backup"
        db.set_setting("save_backup_enabled", "true")
        db.set_setting("save_backup_root", str(self.root))
        self.prefix = self.base / "prefix"
        self.source = self.prefix / "pfx/drive_c/users/steamuser/Game/Saves"
        self.source.mkdir(parents=True)
        self.slot = self.source / "slot"
        self.slot.write_text("Level 99")
        self.gid = db.upsert_game("Dragon", str(self.base), "Dragon", "folder", None, 20, "portable", "PC")
        db.record_install(self.gid, str(self.base / "game"), str(self.prefix), exe_path="/test/synthetic.exe")
        self.original = save_backup.move_and_link(self.source, self.root, "Dragon")
        db.set_save_paths(self.gid, str(self.original), str(self.source))

    def test_independent_histories_and_notes(self):
        self.assertFalse(profiles.catalog_dir(self.original).exists())
        profiles.edit(self.gid, "original", "Warrior", "Level 99\nPost-game")
        key = profiles.create(self.gid, "Mage", "New playthrough")
        self.assertTrue(self.source.is_symlink())
        self.assertFalse(self.slot.exists())
        other = self.source.resolve()
        self.assertEqual(Path(db.get_save_paths(self.gid)["save_path"]), other)
        self.assertEqual((self.original / "slot").read_text(), "Level 99")
        self.slot.write_text("Level 1")
        first = save_history.snapshot(other)
        self.slot.write_text("Level 4")
        profiles.switch(self.gid, "original")
        self.assertEqual(self.slot.read_text(), "Level 99")
        self.assertEqual(len(save_history.versions(self.original)), 1)
        self.assertEqual(len(save_history.versions(other)), 2)
        profiles.restore_version(self.gid, key, first)
        self.assertEqual(self.slot.read_text(), "Level 99")
        profiles.switch(self.gid, key)
        self.assertEqual(self.slot.read_text(), "Level 1")
        self.assertEqual(profiles.active_name(self.gid), "Mage")
        self.assertEqual(profiles.profiles(self.gid)[0]["notes"], "Level 99\nPost-game")
        profiles.edit(self.gid, key, "Mage / alt", "Act II")
        self.assertEqual(self.source.resolve(), other)
        self.assertEqual(profiles.active_name(self.gid), "Mage / alt")
        with self.assertRaises(ValueError):
            profiles.edit(self.gid, key, "WARRIOR", "conflicting")
        self.assertEqual(profiles.active_name(self.gid), "Mage / alt")

    def test_delete_inactive_and_restore_on_index_failure(self):
        def remove():
            profiles.delete(self.gid, "original", expected_name="Original save", expected_path=self.original)
        with self.assertRaises(ValueError):
            remove()
        key = profiles.create(self.gid, "Mage")
        self.slot.write_text("New character")
        _, history = save_history._paths(self.original)
        profiles.set_default(self.gid, key)
        with self.assertRaises(ValueError):
            remove()
        profiles.set_default(self.gid, None)
        profiles.set_protected(self.gid, "original", True)
        with self.assertRaises(ValueError):
            remove()
        profiles.set_protected(self.gid, "original", False)
        with patch.object(profiles, "_persist", side_effect=OSError("disk full")), self.assertRaises(OSError):
            remove()
        self.assertTrue(history.is_dir())
        self.assertEqual((self.original / "slot").read_text(), "Level 99")
        with patch("launch.playtime.running_game_pids", return_value={1}), self.assertRaises(ValueError):
            remove()
        remove()
        self.assertFalse(self.original.exists())
        self.assertFalse(history.exists())
        self.assertEqual(self.slot.read_text(), "New character")
        self.assertEqual(profiles.launch_choices(self.gid)[1], key)
        profiles.check_launch(self.gid, key)
        shutil.rmtree(self.prefix)
        (self.prefix / "pfx/drive_c").mkdir(parents=True)
        self.assertEqual(save_restore.auto_restore_after_install(self.gid)["status"], "restored")
        self.assertEqual(self.slot.read_text(), "New character")

    def test_duplicate_is_independent(self):
        key = profiles.create(self.gid, "Copy", copy_from="original")
        self.assertEqual(self.slot.read_text(), "Level 99")
        self.slot.write_text("Level 100")
        profiles.switch(self.gid, "original")
        self.assertEqual(self.slot.read_text(), "Level 99")
        profiles.switch(self.gid, key)
        self.assertEqual(self.slot.read_text(), "Level 100")

    def test_launch_selection_is_per_game_and_survives_renames(self):
        self.assertEqual(profiles.launch_choices(self.gid), ([], None))
        profiles.edit(self.gid, "original", "Warrior", "")
        self.assertEqual(profiles.launch_choices(self.gid)[1], "original")
        mage = profiles.create(self.gid, "Mage")
        self.assertIsNone(profiles.launch_choices(self.gid)[1])
        profiles.set_default(self.gid, mage)
        with self.assertRaises(ValueError):
            profiles.switch(self.gid, "original")
        profiles.edit(self.gid, mage, "Wizard", "")
        self.assertEqual(profiles.launch_choices(self.gid)[1], mage)
        with self.assertRaises(ValueError):
            profiles.check_launch(self.gid, "original")
        other = db.upsert_game("Second", str(self.base), "Second", "folder", None, 20, "portable", "PC")
        self.assertIsNone(profiles.default_profile(other))
        with self.assertRaises(ValueError):
            profiles.set_default(self.gid, "unrecognized")
        profiles.set_default(self.gid, None)
        self.assertIsNone(profiles.launch_choices(self.gid)[1])

    def test_automatic_protection_follows_the_default_and_preserves_manual_locks(self):
        other = profiles.create(self.gid, "Second")
        profiles.set_default(self.gid, "original")
        self.assertEqual(self.slot.read_text(), "Level 99")
        self.assertTrue(profiles.profiles(self.gid)[1]["automatic"])
        third = profiles.create(self.gid, "Third")
        self.assertEqual(self.slot.read_text(), "Level 99")
        self.assertTrue(profiles.profiles(self.gid)[2]["protected"])
        with self.assertRaises(ValueError):
            profiles.restore_version(self.gid, third, "anything")
        profiles.set_protected(self.gid, other, True)
        profiles.set_default(self.gid, third)
        self.assertFalse(self.slot.exists())
        self.assertTrue(profiles.profiles(self.gid)[0]["protected"])
        profiles.set_default(self.gid, None)
        self.assertEqual([r["protected"] for r in profiles.profiles(self.gid)], [False, True, False])
        profiles.switch(self.gid, "original")
        self.assertEqual(self.slot.read_text(), "Level 99")

    def test_existing_library_gets_launch_preference_without_losing_link(self):
        profiles.create(self.gid, "Mage")
        before = db.get_save_paths(self.gid)
        with db.get_connection() as conn:
            conn.execute("ALTER TABLE game_state DROP COLUMN default_save_profile")
        db.init_db()
        self.assertEqual(db.get_save_paths(self.gid), before)
        self.assertIsNone(profiles.launch_choices(self.gid)[1])
        profiles.set_default(self.gid, "original")
        self.assertEqual(profiles.default_profile(self.gid), "original")

    def test_protection_rejects_launch_and_replacement_but_permits_copy(self):
        profiles.set_protected(self.gid, "original", True)
        self.assertTrue(profiles.profiles(self.gid)[0]["protected"])
        version = save_history.versions(self.original)[0]["id"]
        with self.assertRaises(ValueError):
            profiles.check_launch(self.gid)
        with self.assertRaises(ValueError):
            profiles.launch_choices(self.gid)
        with self.assertRaises(ValueError):
            profiles.restore_version(self.gid, "original", version)
        incoming = self.base / "incoming"
        incoming.mkdir()
        (incoming / "slot").write_text("Other")
        with self.assertRaises(ValueError):
            save_backup.move_and_link(incoming, self.root, "Dragon", overwrite_confirmed=True, game_id=self.gid)
        self.assertEqual((incoming / "slot").read_text(), "Other")
        copy = profiles.create(self.gid, "Continue playing", copy_from="original")
        profiles.check_launch(self.gid, copy)
        self.slot.write_text("Level 100")
        profiles.edit(self.gid, "original", "Warrior", "Finished")
        with self.assertRaises(ValueError):
            profiles.set_default(self.gid, "original")
        with self.assertRaises(ValueError):
            profiles.switch(self.gid, "original")
        profiles.set_protected(self.gid, "original", False)
        profiles.switch(self.gid, "original")
        self.assertEqual(self.slot.read_text(), "Level 99")

    def test_protected_or_unavailable_default_never_auto_launches(self):
        key = profiles.create(self.gid, "Mage")
        profiles.set_default(self.gid, key)
        profiles.set_protected(self.gid, key, True)
        self.assertIsNone(profiles.default_profile(self.gid))
        self.assertIsNone(profiles.launch_choices(self.gid)[1])
        # Another PC could protect a default without updating this database.
        db.set_default_save_profile(self.gid, key)
        self.assertIsNone(profiles.launch_choices(self.gid)[1])
        profiles.set_protected(self.gid, key, False)
        destination = self.source.resolve()
        profiles.set_default(self.gid, None)
        profiles.switch(self.gid, "original")
        db.set_default_save_profile(self.gid, key)
        destination.rename(destination.with_suffix(".offline"))
        self.assertIsNone(profiles.launch_choices(self.gid)[1])

    def test_cannot_lock_a_running_game_or_unverified_save(self):
        with patch("launch.playtime.running_game_pids", return_value={1}), self.assertRaises(ValueError):
            profiles.set_protected(self.gid, "original", True)
        with patch.object(save_history, "snapshot", side_effect=OSError("No space")), self.assertRaises(OSError):
            profiles.set_protected(self.gid, "original", True)
        self.assertFalse(profiles.profiles(self.gid)[0]["protected"])

    def test_running_or_unexpected_links_refuse_switch(self):
        key = profiles.create(self.gid, "B")
        with patch("launch.playtime.running_game_pids", return_value={"synthetic": 999}):
            with self.assertRaises(ValueError):
                profiles.switch(self.gid, "original")
        self.assertEqual(profiles.active_name(self.gid), "B")
        self.source.unlink()
        self.source.mkdir()
        self.slot.write_text("Unexpected progress")
        with self.assertRaises(ValueError):
            profiles.switch(self.gid, "original")
        with self.assertRaises(ValueError):
            profiles.check_launch(self.gid)
        self.assertEqual(self.slot.read_text(), "Unexpected progress")
        self.assertEqual(profiles.profiles(self.gid)[1]["id"], key)

    def test_rollback_if_record_cannot_be_persisted(self):
        profiles.create(self.gid, "B")
        old = self.source.resolve()
        with patch.object(db, "set_save_paths", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                profiles.switch(self.gid, "original")
        self.assertEqual(self.source.resolve(), old)
        self.assertEqual(profiles.active_name(self.gid), "B")
        profiles.check_launch(self.gid)

    def test_relink_keeps_unrecognized_progress_separate(self):
        profiles.create(self.gid, "Mage")
        target = self.source.resolve()
        self.slot.write_text("Mage level 5")
        self.source.unlink()
        self.source.mkdir()
        self.slot.write_text("Unknown character")
        with self.assertRaises(ValueError):
            profiles.relink(self.gid, self.source, self.original)
        aside = profiles.relink(self.gid, self.source, target)
        self.assertEqual((Path(aside) / "slot").read_text(), "Unknown character")
        self.assertEqual(self.slot.read_text(), "Mage level 5")
        self.assertEqual((self.original / "slot").read_text(), "Level 99")
        profiles.check_launch(self.gid)

    def test_empty_profile_survives_new_prefix_and_reinstall(self):
        profiles.create(self.gid, "B")
        other = self.source.resolve()
        shutil.rmtree(self.prefix)
        (self.prefix / "pfx/drive_c").mkdir(parents=True)
        res = save_restore.auto_restore_after_install(self.gid)
        self.assertEqual(res["status"], "restored", res)
        self.assertEqual(self.source.resolve(), other)
        self.assertFalse(self.slot.exists())
        self.slot.write_text("Mage")
        profiles.switch(self.gid, "original")
        self.assertEqual(self.slot.read_text(), "Level 99")

    def test_manual_backup_and_missing_target(self):
        key = profiles.create(self.gid, "B")
        other = self.source.resolve()
        self.source.unlink()
        self.source.mkdir()
        self.slot.write_text("Replacement for B")
        selected = save_backup.move_and_link(self.source, self.root, "Dragon", game_id=self.gid)
        self.assertEqual(other, selected)
        self.assertEqual((self.original / "slot").read_text(), "Level 99")
        profiles.switch(self.gid, "original")
        other.rename(other.with_suffix(".gone"))
        other.symlink_to(self.original, target_is_directory=True)
        with self.assertRaises(ValueError):
            profiles.switch(self.gid, key)
        self.assertEqual(self.source.resolve(), self.original)

    def test_index_write_failure_keeps_original(self):
        with patch("saves.save_layout.write_atomic", side_effect=OSError("disk full")), self.assertRaises(OSError):
            profiles.create(self.gid, "B")
        self.assertEqual(self.source.resolve(), self.original)
        self.assertEqual(self.slot.read_text(), "Level 99")
        self.assertEqual(len(profiles.profiles(self.gid)), 1)


if __name__ == "__main__":
    unittest.main()
