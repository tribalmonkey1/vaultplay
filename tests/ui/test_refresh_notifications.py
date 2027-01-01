"""Notification delivery, deduplication and recovery with a scratch library."""
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

home = tempfile.TemporaryDirectory()
os.environ.update(HOME=home.name, VAULTPLAY_CONFIG_DIR=home.name)
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import db
from wishlist import wishlist_tracking as wt
from core.utils import utcnow


class NotificationTests(unittest.TestCase):
    def setUp(self):
        os.environ["VAULTPLAY_DB_PATH"] = tempfile.mkdtemp(dir=home.name) + "/test.db"
        db.init_db()
        db.upsert_category("PC")
        self.gid = db.upsert_game("Example", "/nas/PC/Example", "Example", "folder",
                                  None, 12, "portable", "PC")
        db.upsert_metadata(self.gid, {"title": "Example", "steam_app_id": 123})

    def fail_inserts(self, enabled=True):
        with db.get_connection() as conn:
            if enabled:
                conn.execute("""CREATE TRIGGER fail_insert BEFORE INSERT ON notifications
                                BEGIN SELECT RAISE(ABORT, 'disk full'); END""")
            else:
                conn.execute("DROP TRIGGER fail_insert")

    def test_panel_acknowledges_just_the_displayed_page(self):
        for i in range(54):
            db.add_notification("scan_summary", str(i), "", dedup=False)
        first = db.open_notification_page()
        self.assertEqual([int(r["title"]) for r in first], list(range(53, 3, -1)))
        self.assertTrue(all(not r["is_read"] for r in first))
        self.assertEqual(db.get_unread_count(), 4)
        db.add_notification("scan_summary", "later", "", dedup=False)
        second = db.open_notification_page()
        self.assertEqual([r["title"] for r in second if not r["is_read"]],
                         ["later", "3", "2", "1", "0"])
        self.assertEqual(db.get_unread_count(), 0)

    def test_release_read_replaced_skipped_and_installed(self):
        db.sync_app_update_notification("1.2.3", "release")
        db.open_notification_page()
        db.sync_app_update_notification("1.2.3", "release")
        self.assertEqual(db.get_unread_count(), 0)
        db.sync_app_update_notification("1.2.4", "new")
        db.sync_app_update_notification("1.2.5", "newest")
        self.assertEqual(db.get_unread_count(), 1)
        row, = db.get_notifications()
        self.assertIn("1.2.5", row["title"])
        db.dismiss_notification(row["id"])
        db.sync_app_update_notification("1.2.5", "newest")
        self.assertFalse(db.get_notifications())
        db.sync_app_update_notification("1.2.6", "next")
        db.clear_all_notifications()
        db.sync_app_update_notification("1.2.6", "next")
        self.assertFalse(db.get_notifications())
        db.sync_app_update_notification("1.2.7", "newer")
        self.assertEqual(db.get_unread_count(), 1)
        db.sync_app_update_notification()
        self.assertFalse(db.get_notifications())

    def test_nas_version_marker_commits_with_alert(self):
        db.record_install(self.gid, "/tmp/example", None, "portable", "", "", "native")
        db.set_installed_version_manual(self.gid, "1.1", None)
        db.set_nas_version_manual(self.gid, "1.2", None)
        updates = db.get_game_update_ids()
        gid, title, platform, nas, inst = updates["nas_alerts"][0]
        self.assertEqual((gid, title, platform, nas["dotted"], inst["dotted"]),
                         (self.gid, "Example", "pc", "1.2", "1.1"))
        batch = [(gid, title, "v1.2", "v1.1")]
        self.fail_inserts()
        with self.assertRaises(sqlite3.IntegrityError):
            db.add_scan_notifications(0, [], batch)
        self.fail_inserts(False)
        db.add_scan_notifications(0, [], batch)
        db.mark_all_read()
        db.add_scan_notifications(0, [], batch)
        row, = db.get_notifications()
        self.assertEqual((row["type"], row["game_id"], row["is_read"]), ("nas_update", gid, 1))
        db.set_game_missing_from_nas(gid, True)
        self.assertFalse(db.get_game_update_ids()["nas_alerts"])

    def test_tier_change_is_atomic_and_reports_latest_transition(self):
        def rate(tier, app_id=123):
            return db.update_protondb(self.gid, tier, "", expected_app_id=app_id)
        rate("silver")
        rate("Silver")
        self.assertFalse(rate("gold", 999))
        self.assertFalse(db.get_notifications())
        self.fail_inserts()
        rate("gold")
        rate("platinum")
        self.assertIn("Gold → Platinum", db.get_game(self.gid)["proton_change"])
        self.assertFalse(db.get_notifications())
        self.fail_inserts(False)
        rate("gold")
        self.assertIn("Platinum → Gold", db.get_game(self.gid)["proton_change"])
        self.assertEqual(db.get_unread_count(), 0)

    def test_wishlist_retry_and_reconnect(self):
        hit = {"platform": "pc", "dotted": "1.2", "found_at": utcnow().isoformat()}
        items = [{"id": str(i), "title": f"Game {i}", "platforms": ["pc"],
                  "tracker": {"hits": {"https://site.example": hit}}} for i in range(15)]
        self.fail_inserts()
        with self.assertRaises(sqlite3.IntegrityError):
            wt.notify_new_hits(items)
        self.fail_inserts(False)
        with patch.object(db, "get_version_sites", wraps=db.get_version_sites) as sites:
            self.assertEqual(wt.notify_new_hits(items), 15)
            self.assertLessEqual(sites.call_count, 1)
        self.assertEqual(wt.notify_new_hits([]), 0)
        self.assertEqual(wt.notify_new_hits(items), 0)
        self.assertEqual(len(db.get_notifications()), 1)

    def test_removed_game_cannot_block_other_scan_alerts(self):
        broken = [{"game_id": 400, "nas_path": "removed"},
                  {"game_id": self.gid, "nas_path": "first"}]
        db.add_scan_notifications(1, broken, [])
        broken[1]["nas_path"] = "renamed"
        db.add_scan_notifications(0, broken, [])
        rows = {r["type"]: r for r in db.get_notifications()}
        self.assertEqual(db.get_unread_count(), 2)
        self.assertIn("renamed", rows["corrupted_archive"]["message"])


if __name__ == "__main__":
    unittest.main()
