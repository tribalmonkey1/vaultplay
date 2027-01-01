"""Drive the real header, settings buttons and worker callbacks offscreen."""
from unittest.mock import patch
from unittest import TestCase

import os
import time
import traceback

from _app_harness import errors, nas, pump, step, tmp, w
import db
from launch import protondb
from library import scan_reconcile
from tracking import version_checker
from wishlist import wishlist_enrich
from core.qt_threads import live_count


def until(done):
    end = time.monotonic() + 5
    while not done() and time.monotonic() < end:
        pump(0.02)
    assert done(), errors
    pump(0.03)


def exercise():
    lib, settings, wish = w.library_view, w.settings_view, w.wishlist_view
    until(lambda: not w._scan_worker and not w._version_worker)
    db.clear_all_notifications()
    db.set_setting("version_check_auto", "false")
    db.set_setting("steamdb_feed_enabled", "false")
    w._version_check_timer.stop()

    step("Missing path and failed scan release the refresh button")
    db.set_setting("nas_path", "")
    lib.refresh_btn.click()
    assert not lib.refresh_btn._spinning and lib.refresh_btn.isEnabled()
    assert "not configured" in lib.status_bar.text()
    db.set_setting("nas_path", str(nas))
    with TestCase().assertLogs("ui.window.workers", level="WARNING"), \
         patch.object(scan_reconcile, "scan_and_reconcile", side_effect=OSError("share offline")):
        lib.refresh_btn.click()
        until(lambda: w._scan_worker is None)
    assert "Scan failed" in lib.status_bar.text() and "share offline" in lib.status_bar.text()
    assert not lib.refresh_btn._spinning and lib.refresh_btn.isEnabled()
    assert db.get_unread_count() == 0

    step("Repeated clicks coalesce, Full Rescan still runs")
    calls = []

    def scan(path, progress_callback):
        calls.append((path, db.get_setting("scan_force_full", "false")))
        db.set_setting("scan_force_full", "false")
        return {"total": 3, "new": 0}

    with patch.object(scan_reconcile, "scan_and_reconcile", side_effect=scan):
        lib.refresh_btn.click()
        assert lib.refresh_btn._spinning and not lib.refresh_btn.isEnabled()
        lib.refresh_btn.click()
        lib._on_refresh()
        settings.full_rescan_requested.emit(str(nas))
        settings.full_rescan_requested.emit(str(nas))
        until(lambda: w._scan_worker is None)
    assert calls == [(str(nas), "false"), (str(nas), "true")], calls
    assert lib.refresh_btn.isEnabled() and not lib.refresh_btn._spinning

    step("Manual ProtonDB refresh records changes on the game page only")
    games = db.get_all_games()
    gid = next(g["id"] for g in games if g["category"] == "PC")
    console = next(g["id"] for g in games if g["category"] == "PS1")
    for game in (gid, console):
        db.upsert_metadata(game, {"title": "Example", "steam_app_id": 123})
        db.update_protondb(game, "silver", "")
    with patch.object(protondb, "fetch_counts", return_value={}) as counts, \
         patch.object(protondb, "fetch_summary", return_value={"tier": "gold", "total_reports": 6}) as summary:
        settings.pdb_refresh_btn.click()
        until(settings.pdb_refresh_btn.isEnabled)
        counts.assert_called_once()
        summary.assert_called_once_with(123)
    assert "1 of 1" in settings.pdb_status_lbl.text()
    assert db.get_game(gid)["protondb_tier"] == "gold"
    assert db.get_game(console)["protondb_tier"] == "silver"
    assert not db.get_notifications()
    assert lib.notification_bell.badge.isHidden() and wish.notification_bell.badge.isHidden()
    w.detail_view.load_game(gid)
    assert "Silver → Gold" in w.detail_view.extras.change.text()
    with patch.object(protondb, "fetch_counts", return_value={}), \
         patch.object(protondb, "fetch_summary", return_value=None):
        settings.pdb_refresh_btn.click()
        until(settings.pdb_refresh_btn.isEnabled)
    assert "0 of 1" in settings.pdb_status_lbl.text()
    assert db.get_game(gid)["protondb_tier"] == "gold"
    assert db.get_unread_count() == 0

    step("Check All Now queues behind RSS-only work and reuses its batch")
    active = version_checker.VersionCheckWorker(rss_only=True)
    w._version_worker = active
    w._version_worker_running = True
    with patch.object(version_checker.VersionCheckWorker, "_run", return_value=(0, 0, 0)) as run:
        settings.ver_check_all_btn.click()
        assert not settings.ver_check_all_btn.isEnabled()
        assert "queued" in settings.ver_status_lbl.text()
        w._on_version_worker_done(0, 0, 0)
        assert w._version_worker.rss is active.rss and not w._version_worker.rss_only
        assert not settings.ver_check_all_btn.isEnabled()
        w._start_version_check(manual=True)
        until(settings.ver_check_all_btn.isEnabled)
        run.assert_called_once()
    assert "no games" in settings.ver_status_lbl.text()
    with TestCase().assertLogs("tracking.version_checker", level="WARNING"), \
         patch.object(version_checker.VersionCheckWorker, "_run", side_effect=OSError("read failed")):
        settings.ver_check_all_btn.click()
        until(settings.ver_check_all_btn.isEnabled)
    assert "read failed" in settings.ver_status_lbl.text() and not w._version_worker_busy()

    step("One wishlist metadata job, busy until both jobs end")
    db.set_setting("wishlist_path", str(tmp))
    until(lambda: not wishlist_enrich._active)
    with patch.object(wishlist_enrich, "start", wraps=wishlist_enrich.start) as start:
        wish.refresh_btn.click()
        wish.refresh_btn.click()
        start.assert_called_once()
        wish.set_busy(True, "trackers")
        until(lambda: not wishlist_enrich._active)
        assert wish.refresh_btn._spinning and not wish.refresh_btn.isEnabled()
        wish.set_busy(False, "trackers")
        assert not wish.refresh_btn._spinning and wish.refresh_btn.isEnabled()

    step("Notification navigation is idempotent")
    for _ in range(2):
        w._on_notification_navigate("scan_summary", None)
        assert w.sidebar.items["recent"].active
    until(lambda: not live_count())
    assert not errors, errors


try:
    exercise()
except BaseException:
    traceback.print_exc()
    print(errors, flush=True)
    os._exit(1)
print("Refresh actions passed", flush=True)
os._exit(0)
