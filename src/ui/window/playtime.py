"""ui.window.playtime — MainWindow: playtime tracking, the Currently Playing indicator
and post-play save backup (split from main_window.py, code unchanged)."""
from core.utils import utcnow as _utcnow
import datetime
import logging
from pathlib import Path
from typing import Optional
from PyQt6.QtWidgets import (
    QMessageBox
)
from PyQt6.QtGui import QPixmap
import db
from launch import playtime as playtime_mod
from saves import save_backup
from ui.library.game_tile import CoverImageLoader as _CoverImageLoader
from ui.saves.save_backup_dialog import SaveBackupDialog
log = logging.getLogger(__name__)


class MainWindowPlaytimeMixin:
    """Methods of MainWindow; mixed into it."""

    # ── Playtime tracking ─────────────────────────────────────────────────────

    def _on_game_launched(self, game_id: int, proc, wine_bin: str,
                          wine_prefix: str):
        """
        Start a PlaytimeWatcher for a game that was just launched.
        Ignores the launch if a watcher is already running for this game
        (i.e. the game is still open from a previous launch click).
        The watcher removes itself from _playtime_watchers when it finishes,
        so a subsequent launch after the game closes works normally.
        """
        if game_id in self._playtime_watchers:
            existing = self._playtime_watchers[game_id]
            if existing.isRunning():
                log.info(
                    "[PLAYTIME] Ignoring duplicate launch for game_id=%d "
                    "(watcher already running)", game_id)
                return
            # Watcher finished but wasn't cleaned up yet — remove it
            del self._playtime_watchers[game_id]

        watcher = playtime_mod.PlaytimeWatcher(
            game_id     = game_id,
            proc        = proc,
            wine_bin    = wine_bin,
            wine_prefix = wine_prefix,
            parent      = self,
        )
        self._register_watcher(game_id, watcher, _utcnow())

    def _register_watcher(self, game_id: int, watcher: playtime_mod.PlaytimeWatcher,
                          started_at: datetime.datetime):
        """
        Shared registration path for both a fresh launch (_on_game_launched)
        and a restart-reattached process (_reattach_running_games) — wires
        up the watcher's signals, starts it, and updates the Currently
        Playing Indicator state. started_at may be in the past for a
        reattached process (elapsed time already accumulated).
        """
        def finished():
            # A queued signal from the previous session can arrive after relaunch.
            if self._playtime_watchers.get(game_id) is watcher:
                del self._playtime_watchers[game_id]

        watcher.session_ended.connect(self._on_session_ended)
        watcher.finished.connect(finished)
        watcher.finished.connect(watcher.deleteLater)
        self._playtime_watchers[game_id] = watcher
        watcher.start()
        self._set_currently_playing(game_id, started_at)
        log.info("[PLAYTIME] Watcher started for game_id=%d", game_id)

    # ── Currently Playing Indicator ───────────────────────────────────────────

    def _set_currently_playing(self, game_id: Optional[int],
                               started_at: Optional[datetime.datetime] = None):
        """
        Single source of truth for "which game is currently playing" —
        propagates to the sidebar indicator, the library tile overlay, and
        the game detail page's launch button / Force Quit visibility.
        Pass game_id=None to clear (game closed or force-quit).
        """
        self._currently_playing_game_id = game_id
        self.library_view.set_currently_playing(game_id)
        self.detail_view.set_currently_playing(game_id)

        if game_id is None:
            self.sidebar.playing_indicator.hide_playing()
            return

        game = db.get_game(game_id)
        title = ((game["title"] or game["display_name"] or game["folder_name"])
                 if game else f"Game {game_id}")
        self.sidebar.playing_indicator.show_playing(
            game_id, title, started_at or _utcnow())

        cover_url = game["cover_url"] if game else None
        if cover_url:
            loader = _CoverImageLoader(game_id, cover_url)
            loader.signals.loaded.connect(self._on_playing_cover_loaded)
            self._pool.start(loader)

    def _on_playing_cover_loaded(self, game_id: int, local_path: str):
        # Ignore a late-arriving load for a game that's no longer the one
        # showing in the indicator (e.g. it closed and a different game
        # started before this download finished).
        if game_id != self.sidebar.playing_indicator.current_game_id():
            return
        pix = QPixmap(local_path)
        if not pix.isNull():
            self.sidebar.playing_indicator.set_cover_pixmap(pix)

    def _on_force_quit_requested(self, game_id: int):
        """Cogwheel → Force Quit. Kills the tracked process; the watcher's
        own wait loop (already blocked on it) detects the exit and records
        the session normally — see PlaytimeWatcher.request_kill()."""
        watcher = self._playtime_watchers.get(game_id)
        if watcher and watcher.isRunning():
            watcher.request_kill()
        else:
            log.warning("[PLAYTIME] Force Quit requested for game_id=%d but "
                       "no active watcher was found", game_id)

    def _reattach_running_games(self):
        """Reattach the single currently playing indicator after an app restart."""
        try:
            games = db.get_install_launches()
            running = playtime_mod.running_game_pids(g["exe_path"].strip() for g in games)
        except Exception as e:
            log.warning("[PLAYTIME] Reattach scan: could not load games: %s", e)
            return

        from install import installer as install_mod

        for game in games:
            game_id = game["id"]
            exe_path = game["exe_path"].strip()
            pid = running.get(exe_path)
            if not pid or game_id in self._playtime_watchers or not Path(exe_path).exists():
                continue

            elapsed = playtime_mod.proc_start_elapsed_seconds(pid) or 0.0
            wine_bin = install_mod.parse_wine_bin_from_cmd(game["launch_cmd"] or "")
            wine_prefix = game["wine_prefix"] or ""

            attached_proc = playtime_mod.AttachedProcess(pid)
            watcher = playtime_mod.PlaytimeWatcher(
                game_id=game_id, proc=attached_proc, wine_bin=wine_bin,
                wine_prefix=wine_prefix, elapsed_seconds=elapsed, parent=self)
            started_at = (_utcnow()
                         - datetime.timedelta(seconds=elapsed))
            self._register_watcher(game_id, watcher, started_at)
            log.info("[PLAYTIME] Reattached to running game_id=%d "
                     "(pid=%d, elapsed=%.0fs)", game_id, pid, elapsed)
            break

    def _on_session_ended(self, game_id: int, minutes: int):
        """
        Called when a PlaytimeWatcher finishes.
        Refreshes the detail view if it's currently showing this game
        so the updated playtime and last-played rows appear immediately.
        """
        if self._currently_playing_game_id == game_id:
            self._set_currently_playing(None)

        if minutes > 0:
            log.info("[PLAYTIME] Session recorded: game_id=%d  %d min",
                     game_id, minutes)
            # Auto-flip Completion Status unplayed → in_progress. Piggybacks
            # on PlaytimeWatcher's own MIN_SESSION_MINUTES gate — minutes > 0
            # here already means the session cleared that bar, so no separate
            # threshold check is needed.
            if self._maybe_flip_to_in_progress(game_id):
                self._load_library()
        else:
            log.info("[PLAYTIME] Session too short, not recorded: game_id=%d",
                     game_id)

        # Achievements/Stats/Leaderboards Auto-Backup — runs independently
        # of the main Save Backup flow below, and regardless of whether the
        # main save folder has already been linked (unlike the main flow,
        # this needs no pre-launch snapshot — see _sync_save_extras()).
        self._sync_save_extras(game_id)

        # Save Backup Flow 1 — run regardless of whether playtime met the
        # minimum threshold to be recorded; even a short session can have
        # written a save. No-ops immediately if the feature is off, the
        # game is already linked, or no pre-launch snapshot was taken.
        self._maybe_run_save_backup_flow(game_id)
        if db.get_setting("save_backup_enabled", "false") == "true":
            folder = db.get_save_paths(game_id).get("save_path")
            if folder:
                from ui.background import submit
                from saves import save_history

                def saved(stamp, error):
                    if error:
                        self._notify_save_backup_failed(game_id, Path(folder).name, OSError(error))
                    elif stamp:
                        self.library_view.show_status("Saved a new backup version", timeout=3000)

                submit(lambda: save_history.snapshot(folder), saved)

        # Refresh detail view if it's showing this game
        if (self.stack.currentIndex() == 1 and
                self.detail_view._game_id == game_id):
            self.detail_view.load_game(game_id)

    def _maybe_flip_to_in_progress(self, game_id: int) -> bool:
        """
        Auto-flip completion_status from 'unplayed' to 'in_progress' once a
        session has actually been recorded (called only when minutes > 0,
        i.e. PlaytimeWatcher.MIN_SESSION_MINUTES was already cleared — no
        separate threshold check needed here).

        Never overrides a status the user set themselves — a game already
        'in_progress', 'completed', or 'abandoned' is left exactly as-is.
        This only ever moves a game out of the default 'unplayed' state,
        the same one-directional nudge the feature spec describes.

        Returns True if the status was actually changed, so the caller
        knows whether a library refresh is worth doing.
        """
        try:
            gs = db.get_game_state(game_id)
            status = gs["completion_status"] if gs else "unplayed"
        except Exception as e:
            log.warning("[COMPLETION] Could not read game_state for game_id=%d: %s",
                       game_id, e)
            return False

        if status != "unplayed":
            return False

        try:
            db.set_completion_status(game_id, "in_progress")
        except Exception as e:
            log.warning("[COMPLETION] Could not auto-flip completion status "
                       "for game_id=%d: %s", game_id, e)
            return False

        log.info("[COMPLETION] game_id=%d auto-flipped unplayed → in_progress "
                 "after a recorded play session", game_id)
        return True

    # ── Save Backup ───────────────────────────────────────────────────────────

    def _maybe_run_save_backup_flow(self, game_id: int):
        """
        Post-play Save Backup detection (Flow 1 — see save_backup.py).
        No-ops immediately if: the feature is disabled, this game is
        already linked (save_source_path set — Flow 2 territory, not
        implemented yet), or no pending snapshot was persisted for this
        game (meaning no snapshot was taken at launch — e.g. the feature
        was toggled on mid-session, or the game has no wine_prefix).
        """
        if db.get_setting("save_backup_enabled", "false") != "true":
            return

        game = db.get_game(game_id)
        if not game:
            return

        try:
            existing = db.get_save_paths(game_id)
        except Exception:
            existing = {"save_source_path": None}
        if existing.get("save_source_path"):
            return  # already linked

        pending = save_backup.load_pending_snapshot(game["folder_name"])
        if not pending:
            return

        actual_prefix = Path(pending["prefix_path"])
        snapshot      = pending["snapshot"]
        title = game["title"] or game["display_name"] or game["folder_name"]

        # Fast path: known common save locations — high-confidence, but
        # NOT exclusive, and no longer automatically ranked above every
        # diff candidate regardless of content. A known-location match
        # used to both skip the diff scan entirely AND get a flat top
        # score — that's what let a fuzzy-matched but otherwise
        # signal-free folder (e.g. a Unity engine's own native log
        # folder, which merely happens to share the game's title) both
        # hide AND, once that was fixed, still outrank the game's actual
        # save data sitting somewhere the known-location patterns don't
        # cover (a Goldberg/RUNE-style ".../<appid>/remote/savedata"
        # folder, confirmed real 2026-09-13/09-14). Both sources are now
        # always computed, scored through the same signals (see
        # save_backup._score_candidate_folder()), and merged into one
        # list sorted by score — a known-location match only wins when it
        # actually looks more like a save than the alternatives, not
        # merely by virtue of being a known-location match.
        drive_c = actual_prefix / "drive_c"
        known = save_backup.scan_known_locations(actual_prefix, title)
        known_candidates = (
            save_backup.candidates_from_known_locations(known, drive_c, title)
            if known else []
        )

        changed = save_backup.diff_snapshot(actual_prefix, snapshot)
        kept, filtered = save_backup.filter_noise(changed, drive_c)
        if filtered:
            log.debug("[SAVE BACKUP] Filtered %d noise file(s) for game_id=%d: %s",
                      len(filtered), game_id,
                      [str(f) for f in filtered[:20]])
        # Achievements/stats/leaderboards files are tracked and backed
        # up automatically and unconditionally (see _sync_save_extras()
        # below) — excluded here so one no longer shows up as (or gets
        # folded into) a competing save-folder candidate the user has
        # to choose between picking and backing up their real save.
        always_backup, kept = save_backup.partition_always_backup_files(kept)
        if always_backup:
            log.debug("[SAVE BACKUP] %d always-backup file(s) excluded from "
                      "save candidate ranking (handled separately): %s",
                      len(always_backup), [f.name for f in always_backup])
        diff_candidates = save_backup.rank_candidate_folders(kept, drive_c, title)

        # Merge, deduping by path (a folder the known-location scan
        # already surfaced doesn't need to appear twice even if the diff
        # also picked it up — the known-location entry wins the dedup
        # since it already carries the extra confidence bonus), then sort
        # the WHOLE combined list by score so the most save-like folder is
        # always first regardless of which source found it.
        known_paths = {c["path"] for c in known_candidates}
        candidates = known_candidates + [
            c for c in diff_candidates if c["path"] not in known_paths
        ]
        candidates.sort(key=lambda c: (-c["score"], -c["file_count"]))

        if not candidates:
            log.debug("[SAVE BACKUP] No changed save folders detected for "
                      "game_id=%d (%s)", game_id, title)
            save_backup.delete_pending_snapshot(game["folder_name"])
            return

        dlg = SaveBackupDialog(title, candidates, parent=self)
        if dlg.exec() != SaveBackupDialog.DialogCode.Accepted:
            # Skipped — save_source_path stays unset, so Flow 1 runs again
            # the next time this game is played.
            log.info("[SAVE BACKUP] User skipped backup prompt for game_id=%d (%s)",
                     game_id, title)
            save_backup.delete_pending_snapshot(game["folder_name"])
            return

        chosen = dlg.chosen_path()
        save_backup.delete_pending_snapshot(game["folder_name"])
        if not chosen:
            return

        save_root = db.get_setting(
            "save_backup_root", str(Path.home() / "Documents" / "Game Saves"))
        self._apply_save_backup(game_id, game["folder_name"], Path(chosen), Path(save_root))

    def _sync_save_extras(self, game_id: int):
        """
        Achievements/Stats/Leaderboards Auto-Backup — thin UI wrapper
        around the shared save_backup.sync_extra_files(), which owns the
        actual scan/link/repair logic. Kept as one shared implementation
        (rather than duplicated here) so this automatic post-session call
        site and the Cogwheel's manual "Back Up Save Now" trigger (see
        CogwheelButton._manual_backup_save) always behave identically —
        this method only adds the status-bar message on top.

        Runs every session regardless of whether the main save is linked
        yet, is already linked, or has no pending snapshot at all — the
        only gate is the save_backup_enabled setting, checked inside
        sync_extra_files() itself.
        """
        linked = save_backup.sync_extra_files(game_id)
        if linked:
            names = ", ".join(p.name for p in linked)
            self.library_view.show_status(f"✓ Auto-backed up: {names}", timeout=4000)

    def _apply_save_backup(self, game_id: int, folder_name: str,
                           chosen_folder: Path, save_root: Path):
        """Move the user-chosen folder to the canonical save path and
        record the link in game_state. Handles the overwrite-conflict
        confirmation if a previous backup already exists at that path."""
        try:
            canonical = save_backup.move_and_link(chosen_folder, save_root, folder_name, game_id=game_id)
        except save_backup.SaveMoveConflict as e:
            # A backup already exists (typical after a fresh install). The
            # default is to KEEP it and restore it into this folder — never
            # to overwrite it with the brand-new save.
            box = QMessageBox(self)
            box.setWindowTitle("Save Backup")
            box.setText("You already have a backed-up save for this game.")
            box.setInformativeText(
                f"Backup: {e.canonical_path}\n\n"
                "Use your existing backup to continue your progress, or "
                "replace it with the save you just created? Whichever you "
                "don't choose is kept in a “_replaced” folder, not deleted.")
            use_btn = box.addButton("Use My Existing Backup",
                                    QMessageBox.ButtonRole.AcceptRole)
            rep_btn = box.addButton("Replace Backup With New Save",
                                    QMessageBox.ButtonRole.DestructiveRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(use_btn)
            box.exec()
            clicked = box.clickedButton()
            if clicked == use_btn:
                from saves import save_restore
                r = save_restore.adopt_existing_backup(
                    game_id, folder_name, chosen_folder, save_root)
                if r.get("ok"):
                    self.library_view.show_status(
                        "✓ Restored your existing save backup", timeout=5000)
                else:
                    self.library_view.show_status(
                        f"⚠ Restore failed: {r.get('error')}", timeout=6000)
                return
            if clicked != rep_btn:
                log.info("[SAVE BACKUP] User cancelled conflict prompt for game_id=%d", game_id)
                return
            try:
                canonical = save_backup.move_and_link(
                    chosen_folder, save_root, folder_name, overwrite_confirmed=True, game_id=game_id)
            except Exception as e2:
                log.error("[SAVE BACKUP] move_and_link failed after overwrite confirm: %s", e2)
                self.library_view.show_status(f"⚠ Save Backup failed: {e2}", timeout=6000)
                self._notify_save_backup_failed(game_id, folder_name, e2)
                return
        except Exception as e:
            log.error("[SAVE BACKUP] move_and_link failed: %s", e)
            self.library_view.show_status(f"⚠ Save Backup failed: {e}", timeout=6000)
            self._notify_save_backup_failed(game_id, folder_name, e)
            return

        db.set_save_paths(game_id, save_path=str(canonical), save_source_path=str(chosen_folder))
        log.info("[SAVE BACKUP] Linked game_id=%d: %s → %s", game_id, chosen_folder, canonical)
        self.library_view.show_status(f"✓ Save backed up to {canonical}", timeout=5000)

    def _notify_save_backup_failed(self, game_id: int, folder_name: str, error: Exception):
        """Notifications — save_backup_failed. Deduped in db.add_notification()
        against any unread save_backup_failed already showing for this game."""
        db.add_notification(
            "save_backup_failed", "Save Backup Failed",
            f"Could not back up save for {folder_name}: {error}",
            game_id=game_id, dedup=True)
        self.library_view.refresh_notification_badge()
