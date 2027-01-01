"""End-to-end tracker discovery over fake HTTP, including rolling RSS windows."""
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

tmp = tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name, VAULTPLAY_CONFIG_DIR=tmp.name, QT_QPA_PLATFORM="offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import requests
from PyQt6 import sip
from PyQt6.QtWidgets import QApplication, QLineEdit, QPushButton
import db
from tracking import tracker_rss
from tracking import version_check as vc
from tracking import version_checker as workers
from wishlist import wishlist_store as ws
from wishlist import wishlist_tracking as wt

app = QApplication([])
BASE = "https://site.example/games"
RSS = "https://site.example/feed"
PAGE = "<article>Version 1.23</article>"


def xml(*entries):
    return "<rss><channel>" + "".join(
        f"<item><guid>{guid}</guid><title>{title}</title><link>{link}</link></item>"
        for guid, title, link in entries) + "</channel></rss>"


class Response:
    encoding = "utf-8"
    history = ()

    def __init__(self, url, body):
        self.url = url
        self.status_code = body if isinstance(body, int) else 200
        self.body = str(body).encode()

    def iter_content(self, chunk_size):
        yield self.body

    def close(self):
        pass


class TrackerRSS(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(dir=tmp.name)
        os.environ["VAULTPLAY_DB_PATH"] = self.folder + "/db"
        db.init_db()
        db.upsert_category("PC")
        db.set_setting("steamdb_feed_enabled", "false")
        self.stamp = tracker_rss.now()
        self.enterContext(patch.object(tracker_rss, 'now', lambda: self.stamp))
        self.enterContext(patch.object(tracker_rss, "_previews", {}))
        self.pages = {}
        self.calls = []
        self.paced = []
        self.enterContext(patch.object(vc.request_pacing, "wait_turn", self.paced.append))
        self.enterContext(patch.object(vc.SESSION, "get", self.get))
        self.enterContext(patch.object(tracker_rss.SESSION, "get", self.get))

    def tomorrow(self):
        self.stamp += tracker_rss.DAY + 2

    def get(self, url, **kwargs):
        self.calls.append(url)
        body = self.pages.get(url, 404)
        if isinstance(body, Exception):
            raise body
        return Response(url, body)

    def game(self, title, category="PC"):
        return db.upsert_game(title, f"/nas/{category}/{title}", title, "folder", None,
                              1, "portable", category)

    def site(self, rss=RSS, base=BASE, platform="pc"):
        return db.get_or_create_version_site_by_base_url(
            base, suffix="-page/", auto_track=True, platform=platform, rss_url=rss)["id"]

    def run_worker(self, worker):
        self.calls.clear()
        self.paced.clear()
        counts = []
        worker.finished.connect(lambda *args: counts.append(args))
        worker.run()
        self.assertEqual(self.paced, self.calls)
        self.assertEqual(len(counts), 1)
        return counts[0]

    def test_feed_evidence_uses_snapshot_time_and_expires_on_page_change(self):
        from datetime import datetime, timezone
        self.site()
        gid = self.game("Alpha")
        self.pages[RSS] = xml(("alpha", "Alpha – v2.0", BASE + "/alpha-page/"))
        self.run_worker(workers.VersionAutoTrackWorker([gid]))
        first, = tracker_rss.matches(gid)
        stamp = datetime.fromtimestamp(self.stamp, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        self.assertEqual(first["checked"], stamp)
        self.stamp += 21 * 3600
        self.run_worker(workers.VersionCheckWorker())
        cached, = tracker_rss.matches(gid)
        self.assertEqual(cached["checked"], stamp)
        self.assertNotIn(RSS, self.calls)
        db.update_version_tracker_result(first["id"], "ok", dotted_version="3.0")
        self.assertFalse(tracker_rss.matches(gid))
        self.run_worker(workers.VersionCheckWorker())
        self.assertFalse(tracker_rss.matches(gid))

    def test_first_lookup_uses_one_feed_then_only_searches_for_misses(self):
        sid = self.site()
        games = [self.game(t) for t in ("Alpha", "Hades II", "Hades", "Another", "Offline")]
        self.pages[BASE + "/alpha-page/"] = PAGE
        self.pages[BASE + "/offline-page/"] = 503
        self.pages[RSS] = xml(("1", "Hades 2 – v1.2 + DLC", BASE + "/post-78/?id=1"),
                              ("2", "Another", "/games/special/"),
                              ("3", "Offline", "/games/never/"))
        self.pages[BASE + "/post-78/?id=1"] = PAGE
        self.pages[BASE + "/special/"] = PAGE
        with patch.object(tracker_rss, "Feed", wraps=tracker_rss.Feed) as parse:
            counts = self.run_worker(workers.VersionAutoTrackWorker(games))
            self.assertEqual(parse.call_count, 1)
        self.assertEqual(counts, (4, 5, 0))
        self.assertEqual(self.calls[0], RSS)
        self.assertCountEqual(self.calls[1:], [BASE + "/alpha-page/", BASE + "/hades-page/"])
        self.assertEqual(db.get_trackers_for_game(games[4])[0]["source_url"], BASE + "/never/")
        self.assertEqual([g["id"] for g in db.get_rss_candidates_for_site(sid)], [games[2]])
        tracker = db.get_trackers_for_game(games[1])[0]
        self.assertEqual((tracker["source_url"], tracker["dotted_version"]),
                         (BASE + "/post-78/?id=1", "1.2"))
        self.run_worker(workers.VersionCheckWorker())
        self.assertEqual(self.calls, [])
        self.assertFalse(db.get_trackers_for_game(games[2]))

    def test_one_url_for_two_platforms_even_if_search_succeeds(self):
        self.site()
        db.upsert_category("Switch")
        db.set_category_platform("Switch", "switch")
        self.site(base="https://site.example/switch", platform="switch")
        self.pages[RSS] = xml(("a","Other",""))
        self.pages[BASE + "/found-page/"] = PAGE
        self.run_worker(workers.VersionAutoTrackWorker([self.game("Found")]))
        self.assertEqual(self.calls, [RSS, BASE + "/found-page/"])
        self.tomorrow()
        self.pages[RSS] = xml(("a", "Alpha", "/games/alpha-special/"),
                              ("b", "Beta", "/switch/beta-special/"))
        self.pages[BASE + "/alpha-special/"] = PAGE
        self.pages["https://site.example/switch/beta-special/"] = PAGE
        ids = [self.game("Alpha"), self.game("Beta", "Switch")]
        self.assertEqual(self.run_worker(workers.VersionAutoTrackWorker(ids)), (2, 2, 0))
        self.assertEqual(self.calls, [RSS])

    def test_failed_feed_falls_back_for_new_titles_only(self):
        sid = self.site()
        self.pages[RSS] = 503
        self.pages[BASE + "/first-page/"] = PAGE
        self.game("First")
        self.assertEqual(self.run_worker(workers.VersionBackfillWorker(sid)), (1, 1, 1))
        self.assertEqual(self.calls, [RSS, BASE + "/first-page/"])
        self.run_worker(workers.VersionAutoTrackWorker([self.game("Second")]))
        self.assertEqual(self.calls, [BASE + "/second-page/"])
        self.run_worker(workers.VersionCheckWorker())
        self.assertEqual(self.calls, [])

    def test_first_wishlist_and_backfill_check_share_cached_matches(self):
        sid = self.site()
        db.set_setting("wishlist_path", self.folder)
        item = ws.add_item("Alpha")
        self.pages[RSS] = xml(("1", "Alpha v1.5", "/games/alpha-custom/"),
                              ("2", "Beta v2.0", "/games/beta-custom/"))
        self.run_worker(workers.WishlistTrackWorker())
        self.assertEqual(self.calls, [RSS])
        self.assertEqual(wt.latest_version(ws.get_item(item["id"])), "v1.5")
        beta = self.game("Beta")
        self.run_worker(workers.VersionBackfillWorker(sid))
        self.assertEqual(self.calls, [])
        self.assertEqual(db.get_trackers_for_game(beta)[0]["source_url"], BASE + "/beta-custom/")

    def test_small_scan_does_not_skip_older_misses(self):
        self.site()
        self.pages[RSS] = xml(("a", "One", ""))
        self.run_worker(workers.VersionAutoTrackWorker([self.game("Old")]))
        with db.get_connection() as c:
            c.execute("UPDATE version_rss_cache SET attempted_at=attempted_at-86401")
            c.execute("UPDATE version_autotrack_log SET last_attempted_at=datetime('now','-2 days')")
        self.pages[RSS] = xml(("b", "Two", ""))
        self.run_worker(workers.VersionAutoTrackWorker([self.game("New")]))
        self.assertCountEqual(self.calls, [BASE + "/new-page/", RSS, BASE + "/old-page/"])
        self.run_worker(workers.VersionCheckWorker())
        self.assertEqual(self.calls, [])

    def test_scans_during_a_check_keep_every_game(self):
        from ui.window.updates import MainWindowUpdatesMixin
        window = MainWindowUpdatesMixin()
        window._pending_new_game_ids = []
        window._version_worker_running = True
        window._start_auto_track([1, 2])
        window._start_auto_track([2, 3])
        window._version_worker_running = False
        with patch.object(window, "_run_version_worker") as start:
            window._start_auto_track()
            window._start_auto_track()
        start.assert_called_once()
        self.assertEqual(start.call_args.args[0]._new_game_ids, [1, 2, 3])

    def test_ten_entries_daily_overlap_then_gap_only_checks_old_pages(self):
        self.site()
        games = [self.game(name) for name in ("Alpha", "Beta", "Gamma")]
        for name in ("alpha", "beta", "gamma"):
            self.pages[BASE + "/" + name + "-page/"] = PAGE
        self.pages[RSS] = xml(*[(str(i), f"Game {i}", "") for i in range(1, 11)])
        self.run_worker(workers.VersionAutoTrackWorker(games))
        db.init_db()
        db.set_setting("version_check_interval_hours", "168")
        self.assertEqual(workers.get_next_check_delay_ms(), 86400000)
        self.stamp += 86399
        self.run_worker(workers.VersionCheckWorker())
        self.assertEqual(self.calls, [])
        self.stamp += 1
        self.pages[RSS] = xml(("10", "Alpha v2.0", BASE + "/alpha-page/"),
                              *[(str(i), f"Game {i}", "") for i in range(11, 20)])
        self.run_worker(workers.VersionCheckWorker(rss_only=True))
        self.assertEqual(self.calls, [RSS])
        self.assertEqual(db.get_trackers_for_game(games[0])[0]["dotted_version"], "2.0")
        self.tomorrow()
        with db.get_connection() as c:
            c.execute("UPDATE version_trackers SET last_checked_at=datetime(?, 'unixepoch') "
                      "WHERE game_id=?", (self.stamp - 60, games[1]))
        self.pages[RSS] = xml(*[(str(i), f"Game {i}", "") for i in range(20, 30)])
        self.run_worker(workers.VersionCheckWorker())
        self.assertCountEqual(self.calls, [RSS, BASE + "/alpha-page/", BASE + "/gamma-page/"])
        self.run_worker(workers.VersionCheckWorker())
        self.assertEqual(self.calls, [])

    def test_scan_fetch_before_timer_still_reaches_existing_trackers(self):
        sid = self.site()
        alpha = self.game("Alpha")
        self.pages[BASE + "/alpha-page/"] = PAGE
        self.pages[RSS] = xml(("1", "Other", "/games/other"))
        self.run_worker(workers.VersionAutoTrackWorker([alpha]))
        db.set_setting("version_check_interval_hours", "168")
        self.assertEqual(workers.get_next_check_delay_ms(), 86400000)
        self.tomorrow()
        self.pages[RSS] = xml(("1", "Other", "/games/other"),
                              ("2", "Alpha v3.0", BASE + "/alpha-page/"))
        self.run_worker(workers.VersionAutoTrackWorker([self.game("New")]))
        self.assertEqual(self.calls.count(RSS), 1)
        db.init_db()
        self.assertEqual(workers.get_next_check_delay_ms(), 0)
        self.run_worker(workers.VersionCheckWorker(rss_only=True))
        self.assertEqual(self.calls, [])
        self.assertEqual(db.get_trackers_for_game(alpha)[0]["dotted_version"], "3.0")
        self.assertEqual(db.rss_window(sid, "library"), {"1", "2"})
        self.assertEqual(workers.get_next_check_delay_ms(), 86400000)
        db.update_version_site(sid, rss_url="")
        self.run_worker(workers.VersionCheckWorker())
        self.assertEqual(self.calls, [BASE + "/alpha-page/"])

    def test_full_gap_skips_saved_links_with_feed_matches(self):
        self.site()
        self.pages[BASE + "/alpha-page/"] = PAGE
        self.pages[RSS] = xml(("1", "Other", "/games/other"))
        alpha = self.game("Alpha")
        self.run_worker(workers.VersionAutoTrackWorker([alpha]))
        self.tomorrow()
        self.pages[BASE + "/alpha-page/"] = "<article>Version 4.0</article>"
        for guid, title in (("2", "Alpha v3.0"), ("3", "Alpha v3.0"), ("4", "Alpha")):
            self.pages[RSS] = xml((guid, title, BASE + "/alpha-page/"))
            self.run_worker(workers.VersionCheckWorker())
            self.assertEqual(self.calls, [RSS])
            self.assertEqual(db.get_trackers_for_game(alpha)[0]["dotted_version"], "3.0")
            self.tomorrow()

    def test_corrected_name_uses_cached_listing_before_repeating_search(self):
        self.site()
        game = self.game("Original")
        self.pages[RSS] = xml(("a", "Corrected v3.1", BASE + "/custom"))
        self.run_worker(workers.VersionAutoTrackWorker([game]))
        self.assertFalse(db.get_trackers_for_game(game))
        with db.get_connection() as conn:
            conn.execute("UPDATE games SET display_name='Corrected' WHERE id=?", (game,))
        self.run_worker(workers.VersionCheckWorker())
        self.assertEqual(self.calls, [])
        self.assertEqual(db.get_trackers_for_game(game)[0]["source_url"], BASE + "/custom")

    def test_overlap_and_turnover_across_restarts(self):
        sid = self.site()
        alpha, beta = self.game("Alpha"), self.game("Beta")
        self.pages[RSS] = xml(("a", "First", ""), ("b", "Second", ""))
        self.assertEqual(self.run_worker(workers.VersionBackfillWorker(sid)), (0, 2, 0))
        self.assertEqual(self.calls.count(RSS), 1)
        self.assertTrue(workers.get_next_check_delay_ms() > 0)
        db.init_db()
        self.tomorrow()
        self.pages[RSS] = xml(("c", "Third", ""), ("b", "Renamed post", ""))
        self.run_worker(workers.VersionCheckWorker())
        self.assertEqual(self.calls, [RSS])
        self.assertEqual(db.rss_window(sid, "library"), {"b", "c"})
        self.tomorrow()
        self.pages[RSS] = xml(("d", "Alpha", "/games/d/"), ("e", "Other", ""))
        self.pages[BASE + "/d/"] = self.pages[BASE + "/beta-page/"] = PAGE
        self.assertEqual(self.run_worker(workers.VersionCheckWorker()), (2, 2, 0))
        self.assertCountEqual(self.calls, [RSS, BASE + "/beta-page/"])
        self.assertTrue(all(db.get_trackers_for_game(g) for g in (alpha, beta)))
        self.run_worker(workers.VersionCheckWorker())
        self.assertNotIn(RSS, self.calls)

    def test_bad_feed_keeps_window_but_bad_page_does_not_repeat_a_gap(self):
        sid = self.site()
        self.game("Alpha")
        self.game("Beta")
        self.pages[RSS] = xml(("a", "First", ""))
        self.run_worker(workers.VersionBackfillWorker(sid))
        for body in (503, requests.Timeout(), "<rss>", "<html/>", xml(),
                     '<!DOCTYPE rss><rss><item><guid>bad</guid></item></rss>'):
            self.tomorrow()
            self.pages[RSS] = body
            self.assertEqual(self.run_worker(workers.VersionCheckWorker()), (0, 2, 1))
            self.assertEqual(self.calls, [RSS])
            self.assertEqual(db.rss_window(sid, "library"), {"a"})
        self.tomorrow()
        self.pages[RSS] = xml(("b", "Latest", ""))
        self.pages[BASE + "/alpha-page/"] = 503
        self.assertEqual(self.run_worker(workers.VersionCheckWorker()), (0, 2, 1))
        self.assertIn(BASE + "/alpha-page/", self.calls)
        self.assertEqual(db.rss_window(sid, "library"), {"b"})
        self.tomorrow()
        self.pages[BASE + "/alpha-page/"] = PAGE
        self.pages[RSS] = xml(("b", "Latest", ""), ("c", "Next", ""))
        self.run_worker(workers.VersionCheckWorker())
        self.assertEqual(self.calls, [RSS])
        self.assertEqual(db.rss_window(sid, "library"), {"b", "c"})

    def test_feed_without_guids_and_bad_links(self):
        sid = self.site()
        self.game("Alpha")
        self.game("Beta")
        self.pages[RSS] = xml(("", "Alpha II", "/games/alpha-ii/"),
                              ("", "Alpha", "/games/alpha-ii/"),
                              ("", "Beta", "https://other.example/beta"))
        self.run_worker(workers.VersionBackfillWorker(sid))
        self.assertEqual(db.rss_window(sid, "library"),
                         {"/games/alpha-ii/", "https://other.example/beta"})
        self.assertCountEqual(self.calls, [BASE + "/alpha-page/", BASE + "/beta-page/", RSS])
        self.tomorrow()
        with patch.object(vc, "MAX_RESPONSE_BYTES", 16):
            self.assertEqual(self.run_worker(workers.VersionCheckWorker()), (0, 2, 1))
            self.assertEqual(self.calls, [RSS])

    def test_failed_feed_is_not_a_gap_and_consumes_one_request(self):
        sid = self.site()
        self.game("Alpha")
        self.pages[RSS] = xml(("a", "Earlier", ""))
        self.run_worker(workers.VersionBackfillWorker(sid))
        with db.get_connection() as conn:
            conn.execute("UPDATE version_autotrack_log SET last_attempted_at=datetime('now', '-31 days')")
        self.tomorrow()
        self.pages[RSS] = 503
        self.pages[BASE + "/alpha-page/"] = PAGE
        self.assertEqual(self.run_worker(workers.VersionCheckWorker()), (0, 1, 1))
        self.assertEqual(self.calls, [RSS])
        self.run_worker(workers.VersionCheckWorker())
        self.assertEqual(self.calls, [])

    def test_eligibility_and_no_feed(self):
        sid = self.site(rss="")
        db.upsert_category("Switch")
        db.set_category_platform("Switch", "switch")
        db.upsert_category("Hidden")
        db.set_category_blacklisted("Hidden", True)
        for title, category in (("Alpha", "PC"), ("Beta", "Switch"), ("Gamma", "Hidden")):
            self.game(title, category)
        self.run_worker(workers.VersionBackfillWorker(sid))
        self.assertEqual(self.calls, [BASE + "/alpha-page/"])
        self.assertIsNone(workers.get_next_check_delay_ms())
        self.run_worker(workers.VersionCheckWorker())
        self.assertFalse(self.calls)
        self.game("Never searched")
        db.update_version_site(sid, rss_url=RSS)
        self.pages[RSS] = xml(("1", "Never searched", "/games/new/"),
                              ("2", "Alpha", "https://other.example/x"),
                              ("3", "Beta", "/games/beta/"), ("4", "Gamma", "/games/gamma/"))
        self.run_worker(workers.VersionCheckWorker())
        self.assertEqual(self.calls.count(RSS), 1)
        self.assertFalse(set(self.calls) - {RSS, BASE + "/alpha-page/"})
        db.update_version_site(sid, rss_url="")
        self.assertFalse(db.rss_window(sid, "library"))
        self.run_worker(workers.VersionCheckWorker())
        self.assertFalse(self.calls)

    def test_shared_library_and_wishlist_batch(self):
        sid = self.site()
        self.site(base="https://site.example/switch", platform="switch")
        db.set_setting("wishlist_path", self.folder)
        self.game("Alpha")
        beta = ws.add_item("Beta")
        ws.add_item("Extra")
        ws.add_item("Future", release_date="TBA")
        self.pages[RSS] = xml(("a", "A", ""))
        library = workers.VersionBackfillWorker(sid)
        self.run_worker(library)
        self.assertEqual(self.calls.count(RSS), 1)
        wishlist = workers.WishlistTrackWorker()
        wishlist.rss = library.rss
        self.run_worker(wishlist)
        self.assertCountEqual(self.calls, [BASE + "/beta-page/", BASE + "/extra-page/"])
        self.assertTrue(wt.awaiting_rss(ws.get_item(beta["id"]), db.get_version_sites()[0]))
        self.tomorrow()
        self.pages[RSS] = xml(("a", "A", ""), ("b", "Beta v1.23", "/games/by-id/"))
        self.pages[BASE + "/by-id/"] = PAGE
        self.run_worker(workers.WishlistTrackWorker())
        self.assertEqual(self.calls, [RSS])
        item = ws.get_item(beta["id"])
        self.assertEqual(wt.latest_version(item), "v1.23")
        copy = self.game("Beta")
        self.assertEqual(wt.carry_to_game(item, copy), 1)
        self.assertEqual(db.get_trackers_for_game(copy)[0]["source_url"], BASE + "/by-id/")
        self.tomorrow()
        self.pages[RSS] = xml(("c", "C", ""))
        self.run_worker(workers.WishlistTrackWorker())
        self.assertCountEqual(self.calls, [RSS, BASE + "/extra-page/", BASE + "/by-id/"])
        self.assertEqual(db.rss_window(sid, "library"), {"a"})

    def test_preview_uses_unsaved_url_and_reuses_feed_after_save(self):
        from ui.tracking.rss_preview import RssPreviewDialog
        from ui.settings.settings_view import SettingsView
        from PyQt6.QtTest import QTest

        def open_preview(panel):
            button = next(b for b in panel.findChildren(QPushButton) if b.text() == "Test RSS Feed")
            self.assertTrue(button.isEnabled())
            button.click()
            dialog = app.activeModalWidget()
            self.assertIsInstance(dialog, RssPreviewDialog)
            for _ in range(250):
                if not dialog.status.text().startswith("Reading"):
                    break
                QTest.qWait(10)
            return dialog

        self.pages[RSS] = xml(("1", "Hades II – v1.23", BASE + "/hades-ii/"),
                              ("2", "Alpha", "https://other.example/alpha"))
        view = SettingsView()
        self.addCleanup(sip.delete, view)
        view._ver_new_base.setText(BASE)
        view._ver_new_rss.setText(RSS)
        dialog = open_preview(view)
        self.assertIn("Live feed", dialog.status.text())
        from ui.tracking.rss_preview import feed_time
        self.assertIn(feed_time(self.stamp), dialog.status.text())
        self.assertEqual(dialog.proxy.rowCount(), 2)
        self.assertEqual([dialog.proxy.index(0, i).data() for i in range(5)],
                         ["Hades II", "1.23", "—", "—", "Usable"])
        dialog.search.setText("alpha")
        self.assertEqual(dialog.proxy.rowCount(), 1)
        self.assertEqual(dialog.proxy.index(0, 4).data(), "Unmatched")
        dialog.accept()
        self.assertEqual(self.calls, [RSS])
        self.assertFalse(db.get_version_sites())
        with db.get_connection() as conn:
            for table in ("version_rss_windows", "version_rss_cache", "version_trackers"):
                self.assertFalse(conn.execute(f"SELECT * FROM {table}").fetchall())
        view._on_add_formula_site()
        self.stamp += 120
        self.run_worker(workers.VersionCheckWorker())
        self.assertEqual(self.calls, [])
        site, = db.get_version_sites()
        row = view._ver_sites_layout.itemAt(0).widget()
        dialog = open_preview(row)
        self.assertIn("Cached feed", dialog.status.text())
        self.assertIn(feed_time(self.stamp - 120), dialog.status.text())
        dialog.accept()
        self.assertEqual(self.calls, [])
        edit = next(e for e in row.findChildren(QLineEdit) if e.text() == RSS)
        edit.setText(RSS + "?token=private")
        dialog = open_preview(row)
        self.assertIn("HTTP 404", dialog.status.text())
        self.assertNotIn("private", dialog.status.text())
        dialog.reject()
        self.assertEqual(db.get_version_sites()[0]["rss_url"], RSS)
        self.assertEqual(db.rss_window(site["id"], "library"), {"1", "2"})

    def test_newer_daily_snapshot_wins_over_an_unsaved_preview(self):
        self.pages[RSS] = xml(("1", "Original", BASE + "/original"))
        tracker_rss.preview_feed(RSS)
        self.stamp += 60
        self.pages[RSS] = xml(("2", "New", BASE + "/new"))
        with patch.object(tracker_rss, "_previews", {}):
            tracker_rss.daily_feed(RSS)
        self.stamp += 60
        self.assertEqual(tracker_rss.daily_feed(RSS).ids, {"2"})
        self.assertEqual(self.calls, [RSS, RSS])

    def test_bad_preview_can_retry_without_reserving_daily_fetch(self):
        for body in ("<html/>", xml(), requests.Timeout("private")):
            self.pages[RSS] = body
            with self.assertRaises(tracker_rss.FeedError) as err:
                tracker_rss.preview_feed(RSS)
            self.assertNotIn("private", str(err.exception))
        self.pages[RSS] = xml(("1", "Game", BASE + "/game"))
        feed, cached = tracker_rss.preview_feed(RSS)
        self.assertFalse(cached)
        self.assertEqual(feed.ids, {"1"})

    def test_settings_save_clear_and_validate(self):
        from ui.settings.settings_view import SettingsView
        view = SettingsView()
        self.addCleanup(sip.delete, view)
        view._ver_new_base.setText(BASE)
        view._ver_new_rss.setText("file:///invalid")
        view._on_add_formula_site()
        self.assertFalse(db.get_version_sites())
        view._ver_new_rss.setText(RSS)
        view._on_add_formula_site()
        site, = db.get_version_sites()
        self.assertEqual((site["label"], site["rss_url"]), ("site.example", RSS))
        _, status = view._rss_status_labels[site["id"]]
        self.assertIn("never been checked", status.text())
        row = view._ver_sites_layout.itemAt(0).widget()
        edit = next(e for e in row.findChildren(QLineEdit) if e.text() == RSS)
        save = next(b for b in row.findChildren(QPushButton) if b.text() == "Save Site")
        edit.setText("bad")
        self.assertTrue(status.isHidden())
        save.click()
        self.assertEqual(db.get_version_sites()[0]["rss_url"], RSS)
        edit.clear()
        save.click()
        self.assertEqual(db.get_version_sites()[0]["rss_url"], "")
        self.assertTrue(status.isHidden())

    def test_saved_feed_timestamps_follow_polls_and_content_changes(self):
        from ui.settings.settings_view import SettingsView
        from ui.tracking.rss_preview import feed_time
        sid = self.site()
        view = SettingsView()
        self.addCleanup(sip.delete, view)
        _, label = view._rss_status_labels[sid]

        def check():
            view._on_version_check_done(*self.run_worker(workers.VersionCheckWorker()))
            return db.rss_site_statuses()[sid]

        initial = self.stamp
        self.pages[RSS] = xml(("1", "Alpha v1.2", BASE + "/alpha"))
        self.assertEqual(check()["updated_at"], initial)
        self.assertIn(feed_time(initial), label.text())
        self.stamp += 300
        self.assertEqual(check()["attempted_at"], initial)
        self.assertFalse(self.calls)
        self.tomorrow()
        self.assertEqual(check()["updated_at"], initial)
        self.assertIn(feed_time(self.stamp), label.text())
        self.assertIn(feed_time(initial), label.text())
        good = self.stamp
        self.tomorrow()
        self.pages[RSS] = 503
        self.assertEqual(check()["last_success_at"], good)
        self.assertIn("Check failed", label.text())
        self.assertIn(feed_time(self.stamp), label.text())
        self.assertIn(feed_time(good), label.text())
        db.init_db()
        self.assertIsNone(tracker_rss.daily_feed(RSS))
        self.assertEqual(self.calls, [RSS])
        self.tomorrow()
        self.pages[RSS] = xml(("1", "Alpha v1.3", BASE + "/alpha"))
        self.assertEqual(check()["updated_at"], self.stamp)
        self.assertNotIn("Check failed", label.text())
        self.assertIn(feed_time(self.stamp), label.text())

    def test_old_database_survives_migration_and_transaction_rollback(self):
        os.environ["VAULTPLAY_DB_PATH"] = self.folder + "/legacy"
        with db.get_connection() as conn:
            conn.executescript("""
                CREATE TABLE version_sites (id INTEGER PRIMARY KEY, label TEXT, base_url TEXT,
                                            suffix TEXT, auto_track_new_games INTEGER);
                INSERT INTO version_sites VALUES (5, 'Original', 'https://legacy.example', '/', 1);
                CREATE TABLE version_rss_cache (url TEXT PRIMARY KEY, attempted_at INTEGER, entries TEXT);
                INSERT INTO version_rss_cache VALUES ('https://site.example/feed', 12345, '[]');
            """)
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")
        db.init_db()
        db.init_db()
        with self.assertRaises(RuntimeError):
            with db.get_connection() as conn:
                conn.execute("UPDATE version_sites SET rss_url='https://example.com/feed'")
                raise RuntimeError()
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")
        site, = db.get_version_sites()
        self.assertEqual((site["id"], site["label"], site["rss_url"]), (5, "Original", ""))
        db.update_version_site(5, rss_url=RSS)
        self.assertEqual(db.rss_site_statuses()[5]["last_success_at"], 12345)
        self.assertEqual(db.rss_site_statuses()[5]["updated_at"], 12345)
        db.save_rss_window(db.get_version_sites()[0], "library", {"a"})
        db.delete_version_site(5)
        self.assertFalse(db.rss_window(5, "library"))


if __name__ == "__main__":
    unittest.main()
