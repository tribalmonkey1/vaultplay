"""Two independent PCs, a single mounted catalog and mocked web services."""
import json
import multiprocessing
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

tmp = tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name, VAULTPLAY_CONFIG_DIR=tmp.name)
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import db
from launch import compatibility
from storage import network_cache
from launch import protondb
from install import redists
from storage import shared_library
from install import steamdb
from tracking import steamdb_patches as patches
from tracking import tracker_rss as rss
from tracking import version_check as vc

URL = "https://example.com/rss?token=secret"
ENTRY = rss.Listing("private-guid", "game", "https://example.com/game?token=secret",
                    {"dotted": "1.23"}, False, "Game")


def poll(db_path, log, gate):
    os.environ["VAULTPLAY_DB_PATH"] = str(db_path)

    def fetch(url):
        with log.open("a") as out:
            out.write("GET\n")
        time.sleep(.1)
        return rss.Feed([ENTRY])

    with patch.object(rss, "fetch", fetch):
        gate.wait(5)
        assert rss.daily_feed(URL).entries[0].name == "Game"


class SharedQueries(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(dir=tmp.name))
        self.mount = self.base / "mount"
        self.mount.mkdir()
        for name in ("a", "b"):
            self.pc(name)
            db.init_db()
            self.root = shared_library.connect(self.mount)
            db.get_or_create_version_site_by_base_url("https://example.com", suffix="", auto_track=True,
                                                      platform="pc", rss_url=URL)
            self.gid = db.upsert_game("Game", f"/{name}/Game", "Game", "folder", None, 1, "portable", "PC")
            db.upsert_metadata(self.gid, {"title": "Game", "steam_app_id": 42})
        self.pc("a")
        self.start = int(time.time())

    def pc(self, name):
        os.environ["VAULTPLAY_DB_PATH"] = str(self.base / (name + ".db"))
        os.environ["VAULTPLAY_CONFIG_DIR"] = str(self.base / name)

    def test_connect_reuses_existing_data_without_new_requests(self):
        db.set_setting(shared_library.SETTING, "")
        db.reserve_rss(URL, self.start, rss.DAY)
        db.cache_rss(URL, self.start, [ENTRY])
        db.update_protondb(self.gid, "gold", "9.0", 55, 12, {"9.0":1}, expected_app_id=42,
            compatibility_sample=[dict(result="Works", layer="9.0", issues=[], options=["skip_launcher"],
                                       notes="private", contributor="private")])
        redists.save_redists({"42":["vcrun2013"]})
        with patch.object(rss, "fetch", side_effect=AssertionError("web")), \
                patch.object(protondb, "fetch_summary", side_effect=AssertionError("web")):
            shared_library.connect(self.mount)
            self.assertEqual(shared_library.sync(seed=True)["errors"], 0)
            self.pc("b")
            self.assertEqual(shared_library.sync(seed=True)["errors"], 0)
            self.assertEqual(db.get_game(self.gid)["recommended_proton"], "9.0")
            self.assertEqual(compatibility.cached(self.gid)[0][0]["layer"], "9.0")
            self.assertEqual(redists.lookup(42), ["vcrun2013"])
            self.assertEqual(redists._get_games_for_refresh(True), [])
            self.assertEqual(rss.daily_feed(URL).checked_at, self.start)
        for path in self.root.rglob("*.json"):
            self.assertNotIn("private", path.read_text())

    def test_process_race(self):
        ctx = multiprocessing.get_context("fork")
        gate = ctx.Barrier(2)
        log = self.base / "requests"
        workers = [ctx.Process(target=poll, args=(self.base / (n + ".db"), log, gate)) for n in ("a", "b")]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(10)
            self.assertEqual(worker.exitcode, 0)
        self.assertEqual(log.read_text().splitlines(), ["GET"])

    def test_rss_preview_daily_unchanged_gap_and_privacy(self):
        with patch.object(rss, "now", return_value=self.start) as now, \
                patch.object(rss, "fetch", return_value=rss.Feed([ENTRY])) as fetch:
            original, reused = rss.preview_feed(URL)
            self.assertFalse(reused)
            self.assertTrue(rss.overlaps({ENTRY.identity}, original.ids))
            self.pc("b")
            current = rss.daily_feed(URL)
            self.assertEqual(original.ids, current.ids)
            self.assertEqual(current.entries[0].link, "https://example.com/game")
            self.assertEqual(current.checked_at, self.start)
            self.assertTrue(rss.preview_feed(URL)[1])
            with db.get_connection() as conn:
                self.assertIsNone(conn.execute("SELECT entries FROM version_rss_cache").fetchone()[0])
            fetch.assert_called_once()
            now.return_value += rss.DAY
            self.pc("a")
            rss.daily_feed(URL)
            self.pc("b")
            rss.daily_feed(URL)
            self.assertEqual(fetch.call_count, 2)
            status = next(iter(db.rss_site_statuses().values()))
            self.assertEqual(status["updated_at"], self.start)
            self.assertEqual(status["attempted_at"], self.start + rss.DAY)
            fetch.return_value = rss.Feed([ENTRY._replace(identity="new", name="Other")])
            now.return_value += rss.DAY
            self.assertFalse(rss.overlaps(original.ids, rss.daily_feed(URL).ids))
            self.assertEqual(fetch.call_count, 3)
        raw = next((self.root / "feeds").glob("*.json")).read_text()
        self.assertNotIn("secret", raw)
        self.assertNotIn("private-guid", raw)

    def test_failed_daily_attempt_and_unmounted_share(self):
        with patch.object(rss, "fetch", side_effect=rss.FeedError("failed")) as fetch:
            self.assertIsNone(rss.daily_feed(URL))
            self.pc("b")
            self.assertIsNone(rss.daily_feed(URL))
            self.mount.rename(self.base / "away")
            with self.assertRaises(rss.FeedError):
                rss.preview_feed(URL)
            self.assertIsNone(rss.daily_feed(URL))
            fetch.assert_called_once()
            self.assertFalse(self.mount.exists())

    def test_patch_feeds_share_builds_and_cooldown(self):
        item = {"version":"1.0", "build":"123456"}
        with patch.object(patches, "fetch_feed", side_effect=[[item], patches.RateLimited(120)]) as get:
            self.assertEqual(patches._daily_items(42), [item])
            with self.assertRaises(patches.RateLimited):
                patches._daily_items(43)
            self.pc("b")
            self.assertEqual(patches._daily_items(42), [item])
            with self.assertRaises(patches.RateLimited):
                patches._daily_items(44)
            self.assertEqual(get.call_count, 2)

    def test_tracker_identity_and_failure(self):
        tracker = {"source_url": URL}
        good = dict(status="ok", dotted_version="1.2", hypervisor=True, version_codes=["123"])
        with patch.object(vc, "_check_tracker", return_value=good) as check:
            vc.check_tracker(tracker)
            self.pc("b")
            result = vc.check_tracker(tracker)
            self.assertEqual(result["dotted_version"], "1.2")
            self.assertEqual(result["source_url"], URL)
            self.assertTrue(result["hypervisor"])
            check.assert_called_once()
            check.return_value = {"status": "error", "error_msg": "failed"}
            vc.check_tracker(tracker, strict=True)
            vc.check_tracker(tracker, strict=True)
            self.assertEqual(check.call_count, 3)
        self.assertNotIn("secret", next((self.root / "trackers").glob("*.json")).read_text())

    def test_compatibility_and_private_data(self):
        report = dict(contributor={"id": "private"}, device={"gpu": "Test GPU"},
                      responses=dict(protonVersion="Proton 9.0-4", works="yes",
                                     launchOptions="secret=foo %command% --launcher-skip"))
        with patch.object(protondb, "_fetch_counts", return_value={"reports": 22, "timestamp": 40}) as counts, \
             patch.object(protondb, "fetch_summary", return_value={"tier":"gold", "total_reports":1}) as summary, \
             patch.object(protondb, "_reports_for_app", return_value=([report], 22)) as fetch:
            for name in ("a", "b"):
                self.pc(name)
                self.assertEqual(protondb.fetch_and_store_batch([self.gid]), 1)
                self.assertEqual(db.get_game(self.gid)["recommended_proton"], "9.0")
                rows, checked = compatibility.cached(self.gid)
                self.assertEqual(rows[0]["options"], ["skip_launcher"])
                self.assertTrue(checked)
                with db.get_connection() as conn:
                    self.assertFalse(conn.execute("SELECT * FROM compatibility_samples").fetchall())
            summary.assert_called_once()
            fetch.assert_called_once()
            counts.assert_called_once()
        text = next((self.root / "protondb").glob("*.json")).read_text()
        self.assertNotIn("secret", text)
        self.assertNotIn("private", text)
        db.upsert_metadata(self.gid, {"steam_app_id": 555, "title": "Rematched"})
        self.assertEqual(compatibility.cached(self.gid), ([], ""))

    def test_depot_and_requirements(self):
        with patch.object(redists, "_query_steamcmd", side_effect=[[], ["vcrun2013"]]) as cmd, \
             patch("catalog.steam_store.get_app_details", return_value={"pc_requirements":{"minimum":"DirectX 12"}}) as get:
            for name in ("a", "b"):
                self.pc(name)
                self.assertEqual(redists.refresh_single_game(42), [])
                self.assertEqual(steamdb.detect_redists_for_game(42)["verbs"], ["d3dcompiler_47"])
                self.assertEqual(redists.refresh_single_game(43), ["vcrun2013"])
                self.assertEqual(steamdb.detect_redists_for_game(43)["verbs"], ["vcrun2013"])
            self.assertEqual(cmd.call_count, 2)
            get.assert_called_once()
            with network_cache.slot("dependencies", 43) as record:
                record.write({"verbs":["unknown command"], "depots":["unknown command"]})
            with patch.object(steamdb, "_lookup_appinfo_vdf", return_value=None):
                self.assertEqual(steamdb.detect_redists_for_game(43)["verbs"], ["d3dcompiler_47"])


if __name__ == "__main__":
    unittest.main()
