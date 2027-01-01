"""ui.detail.launch — GameDetailView: install, locate, launch, save snapshot/restore,
open folder and uninstall (split from game_detail.py, code unchanged)."""
import logging
import os
import shutil
import subprocess
from pathlib import Path
from PyQt6.QtWidgets import (
    QMessageBox
)
import db
from launch import protondb as protondb_mod
from emulation import console_games
from saves import save_backup
from ui.install.install_dialog import InstallDialog
from ui.detail.widgets import _parse_wine_bin
log = logging.getLogger(__name__)


class GameDetailLaunchMixin:
    """Methods of GameDetailView; mixed into it."""

    # ── Currently Playing Indicator ──────────────────────────────────────────

    def set_currently_playing(self, game_id):
        """
        Called by MainWindow whenever the running-game state changes
        (launch, restart-reattachment, session end, or Force Quit). Only
        actually touches this page's widgets if the change is relevant to
        whichever game is currently loaded here — matches
        LibraryView.set_currently_playing()'s "only touch what's affected"
        approach.
        """
        old = self._currently_playing_game_id
        if old == game_id:
            return
        self._currently_playing_game_id = game_id
        if self._game_id is not None and self._game_id in (old, game_id):
            self._update_launch_button_state()

    def _update_launch_button_state(self):
        """
        Reflects whether the currently-loaded game is the one currently
        playing. Only meaningful when the launch button would otherwise be
        shown at all (installed + exe present) — an exe-missing or
        not-installed game has nothing to disable here.
        """
        is_playing = (self._game_id is not None
                     and self._game_id == self._currently_playing_game_id)
        self.cogwheel_btn.set_playing(is_playing)
        self.manage_btn.setEnabled(not is_playing)
        self.profiles_btn.setEnabled(not is_playing)

        if not getattr(self, "_launch_btn_available", False):
            return

        if is_playing:
            self.launch_btn.setText("Playing...")
            self.launch_btn.setEnabled(False)
        else:
            self.launch_btn.setText("▶  Play")
            self.launch_btn.setEnabled(True)

    def _on_install_clicked(self):
        if not self._game_id:
            return
        game = db.get_game(self._game_id)
        if not game:
            return
        # Convert sqlite3.Row to plain dict so InstallDialog can use .get()
        game_dict = dict(game)
        if console_games.is_console_game(game_dict):
            from ui.install.console_install_dialog import ConsoleInstallDialog
            cdlg = ConsoleInstallDialog(game_dict, parent=self)
            cdlg.install_finished.connect(self._on_install_finished)
            cdlg.exec()
            return
        dlg = InstallDialog(game_dict, parent=self)
        dlg.install_finished.connect(self._on_install_finished)
        dlg.exec()

    def _on_locate_clicked(self):
        """Open the Locate Game dialog (adopt an existing install)."""
        if not self._game_id:
            return
        game = db.get_game(self._game_id)
        if not game:
            return
        if console_games.is_console_game(game):
            self._locate_console_game(game)
            return
        from ui.install.locate_game_dialog import LocateGameDialog
        dlg = LocateGameDialog(dict(game), parent=self)
        if dlg.exec():
            self.load_game(self._game_id)
            self.install_finished.emit(self._game_id)

    def _locate_console_game(self, game):
        """'Already installed? Locate Game…' for an emulated game: pick the
        game FILE (Switch .xci/.nsp/.nsz, a ROM, ...), or the game FOLDER on
        consoles whose games are folders (PS3, Wii U)."""
        from PyQt6.QtWidgets import QFileDialog
        plat = db.get_game_platform(self._game_id)
        start = console_games.default_install_root(plat)
        if not os.path.isdir(start):
            start = str(Path.home())
        if console_games.picks_folder(plat):
            picked = QFileDialog.getExistingDirectory(
                self, "Pick the game's folder", start)
        else:
            picked, _f = QFileDialog.getOpenFileName(
                self, "Pick the game file", start, console_games.rom_filter(plat))
        if not picked:
            return
        res = console_games.adopt_existing(self._game_id, picked)
        if not res.get("success"):
            QMessageBox.warning(self, "Locate Game", res.get("error") or "Failed.")
            return
        if not res.get("exe_path"):
            QMessageBox.information(
                self, "Located",
                "Registered as installed, but no game file was found there "
                "to launch.")
        self.load_game(self._game_id)
        self.install_finished.emit(self._game_id)

    def _maybe_snapshot_before_launch(self, game, wine_bin: str, wine_prefix: str):
        """
        Save Backup pre-launch hook, covering all three flows:

        Flow 1 (not yet linked — save_source_path unset, or the canonical
        backup itself is gone): snapshot the Wine prefix's drive_c before
        launch so the post-play diff (main_window._maybe_run_save_backup_flow)
        has a baseline to compare against. Persisted to disk immediately
        via save_backup.save_pending_snapshot() so it survives the app
        being closed before the user responds to the post-play prompt.

        Flow 2 (already linked): a cheap check via
        save_backup.diagnose_source_path() for whether the symlink is
        still intact.

        Flow 3 (already linked, but the symlink isn't intact — most
        commonly because the Wine prefix was deleted and recreated):
        "missing" and "plain_folder" are repaired automatically via
        save_backup.repair_link() with no confirmation needed — see that
        function's docstring for why that's safe. "wrong_symlink" (an
        existing symlink pointing somewhere else entirely) is surprising
        enough that the user is asked before anything is touched, per
        spec. If a repair is attempted and fails, this falls back to the
        same warning Flow 2 always showed for a broken link.

        Never blocks or fails the launch — any error here is logged and
        swallowed, since a missed backup opportunity for one session is
        far better than a broken launch.
        """
        if db.get_setting("save_backup_enabled", "false") != "true":
            return
        if not wine_prefix:
            return
        try:
            # Fresh install / recreated prefix: offer to restore the backup
            # BEFORE the game runs, so it starts from the user's progress.
            self._offer_save_restore(game, wine_bin, wine_prefix)

            existing = db.get_save_paths(self._game_id)
            source_path = existing.get("save_source_path")
            save_path   = existing.get("save_path")
            diag = save_backup.diagnose_source_path(source_path, save_path)
            log.debug("[SAVE BACKUP] Pre-launch check for game_id=%d (%s): diag=%s",
                      self._game_id, game["folder_name"], diag)

            if diag == "ok":
                # Back-fill the restore manifest for saves linked before it
                # existed, so a future fresh install can restore automatically.
                try:
                    from saves import save_restore
                    _root = Path(db.get_setting(
                        "save_backup_root", str(Path.home() / "Documents" / "Game Saves")))
                    if save_restore.read_manifest(_root, game["folder_name"]) is None:
                        save_restore.write_manifest(_root, game["folder_name"], source_path)
                except Exception as _e:
                    log.debug("[SAVE RESTORE] manifest backfill skipped: %s", _e)
                # Preserve progress from before the first launch with history enabled.
                from saves import save_history
                if not save_history.versions(save_path):
                    save_history.snapshot(save_path)
                return

            if diag == "canonical_missing":
                # Backup itself is gone (e.g. user deleted it directly).
                # Nothing to restore from — per spec, launch normally.
                # Not re-triggering Flow 1: this game WAS linked, and
                # silently starting a brand-new detection pass here could
                # surprise the user with a second, unrelated backup link
                # for the same game. Left as-is (visible as "Link Broken"
                # on the detail page) until the user decides what to do.
                log.warning(
                    "[SAVE BACKUP] Canonical save path missing for game_id=%d "
                    "(%s, was: %s) — launching without managing saves this "
                    "session", self._game_id, game["folder_name"], save_path)
                return

            if diag in ("missing", "plain_folder"):
                ok = save_backup.repair_link(source_path, save_path)
                if ok:
                    log.info(
                        "[SAVE BACKUP] Flow 3: auto-repaired link for "
                        "game_id=%d (%s)", self._game_id, game["folder_name"])
                else:
                    self._warn_broken_save_link(game, source_path, save_path)
                return

            if diag == "wrong_symlink":
                current_target = save_backup.current_symlink_target(source_path) or "(unreadable)"
                msg = QMessageBox(self)
                msg.setWindowTitle("Save Backup — Unexpected Save Link")
                msg.setText(
                    "The save location for this game currently points "
                    "somewhere unexpected.")
                msg.setInformativeText(
                    f"Currently points to:\n{current_target}\n\n"
                    f"Expected to point to your backed-up save at:\n{save_path}\n\n"
                    "This can happen if something else changed it since "
                    "VaultPlay last linked it. Relink it to your backed-up "
                    "save, or leave it as-is?"
                )
                relink_btn = msg.addButton("Relink to Backup", QMessageBox.ButtonRole.AcceptRole)
                leave_btn  = msg.addButton("Leave As Is", QMessageBox.ButtonRole.RejectRole)
                msg.setDefaultButton(leave_btn)
                msg.exec()
                if msg.clickedButton() == relink_btn:
                    ok = save_backup.repair_link(source_path, save_path)
                    if ok:
                        log.info(
                            "[SAVE BACKUP] Flow 3: relinked game_id=%d (%s) "
                            "after user confirmed overwrite of unexpected "
                            "symlink", self._game_id, game["folder_name"])
                    else:
                        self._warn_broken_save_link(game, source_path, save_path)
                else:
                    log.info(
                        "[SAVE BACKUP] User left unexpected symlink as-is "
                        "for game_id=%d (%s)", self._game_id, game["folder_name"])
                return

            # diag == "unset" — Flow 1 path, not linked yet
            from install import installer as install_mod
            actual_prefix = install_mod._resolve_actual_prefix(Path(wine_prefix), wine_bin)
            snapshot = save_backup.snapshot_prefix(actual_prefix)
            save_backup.save_pending_snapshot(game["folder_name"], snapshot, actual_prefix)
            log.debug("[SAVE BACKUP] Pre-launch snapshot taken for %s (%d files)",
                      game["folder_name"], len(snapshot))
        except Exception as e:
            log.warning("[SAVE BACKUP] Pre-launch check/snapshot failed: %s", e)

    def _offer_save_restore(self, game, wine_bin: str, wine_prefix: str,
                            manual: bool = False) -> bool:
        """
        Look for a backup (main save and/or achievements/stats) that exists in
        the Save Backup folder but isn't linked into this game's prefix, and
        offer to restore it. See save_restore.py for why this was missing.
        manual=True (Cogwheel → Restore from Backup) ignores "don't ask again"
        and reports when there is nothing to restore. Returns True if anything
        was restored. Never raises.
        """
        try:
            from saves import save_restore
            from install import installer as install_mod
            gid = self._game_id
            if not manual and db.get_setting(f"save_restore_declined_{gid}", "") == "true":
                return False

            save_root = Path(db.get_setting(
                "save_backup_root", str(Path.home() / "Documents" / "Game Saves")))
            actual = install_mod._resolve_actual_prefix(Path(wine_prefix), wine_bin)
            drive_c = actual / "drive_c"
            if not drive_c.exists():
                return False
            proton = Path(wine_bin or "").name == "proton"
            info = save_restore.find_restorable(
                save_root, game["folder_name"], drive_c, proton, gid)

            # The main save is only restorable when it isn't linked yet.
            paths = db.get_save_paths(gid)
            if (info["main"] and str(info["main"]["target"]) == paths.get("save_source_path")
                    and save_backup.diagnose_source_path(paths.get("save_source_path"), paths.get("save_path")) == "ok"):
                info["main"] = None

            if not info["main"] and not info["extras"]:
                if manual:
                    msg = "Nothing to restore — your backup is already linked."
                    if info.get("legacy_main"):
                        msg = ("A backup exists, but it was made before VaultPlay recorded "
                               "where it belongs, so it can't be placed automatically.\n\n"
                               "Use Save Files → Re-Link Save Location… and pick this game's "
                               "save folder — choose “Use my existing backup” when asked.")
                    QMessageBox.information(self, "Restore from Backup", msg)
                return False

            from ui.saves.save_restore_dialog import SaveRestoreDialog
            title = game["title"] or game["display_name"] or game["folder_name"]
            dlg = SaveRestoreDialog(title, info, parent=self)
            if dlg.exec() != SaveRestoreDialog.DialogCode.Accepted:
                if dlg.never:
                    db.set_setting(f"save_restore_declined_{gid}", "true")
                return False

            res = save_restore.restore_all(
                gid, game["folder_name"], save_root, info,
                dlg.want_main(), dlg.want_extras())
            if res["errors"]:
                QMessageBox.warning(self, "Restore from Backup",
                                    "Some items could not be restored:\n\n" + "\n".join(res["errors"]))
            did = bool(res["main"] or res["extras"])
            if did:
                log.info("[SAVE RESTORE] game_id=%d restored main=%s extras=%s",
                         gid, res["main"], res["extras"])
            return did
        except Exception as e:
            log.warning("[SAVE RESTORE] restore offer failed: %s", e)
            return False

    def _warn_broken_save_link(self, game, source_path, save_path):
        """Shared fallback warning: shown when a broken link couldn't be
        auto-repaired (Flow 3 repair_link() failed) or, previously, for
        every broken-link case before Flow 3 existed."""
        log.warning(
            "[SAVE BACKUP] Link broken for game_id=%d (%s): expected %s "
            "→ %s — game will write a new, unlinked save this session",
            self._game_id, game["folder_name"], source_path, save_path)
        QMessageBox.warning(
            self, "Save Backup — Link Broken",
            "The linked save folder for this game is missing or has "
            "changed, and VaultPlay couldn't automatically fix it:\n\n"
            f"{source_path}\n\n"
            "The game will still launch, but it will write a NEW save at "
            "that location instead of using your backed-up save at:\n\n"
            f"{save_path}\n\n"
            "Check the app log for details, or restore the save manually."
        )

    def _spawn_process(self, cmd, *, shell: bool, cwd, env=None,
                       debug: bool, folder_name: str):
        """Share dependency diagnostics with both normal and verbose launches."""
        from launch import debug_launch
        gid = self._game_id

        def diagnose(libraries):
            self.dependency_error.emit(gid, libraries)

        if debug:
            return debug_launch.launch_with_debug_log(
                cmd, cwd=cwd, env=env, shell=shell, folder_name=folder_name, diagnose=diagnose)
        proc = subprocess.Popen(cmd, shell=shell, cwd=cwd, env=env, stderr=subprocess.PIPE)
        debug_launch.monitor_errors(proc, diagnose)
        return proc

    def _report_dependencies(self, gid, libraries):
        from ui.install.dependency_help import offer
        game = db.get_game(gid)
        if game:
            offer(self, game, libraries, "Missing libraries reported by the launcher")

    def _launch_game(self, debug: bool = False):
        """
        Launch the installed game via Wine/Proton with its saved prefix.

        debug=True routes the process's stdout/stderr through debug_launch.py's
        per-game log file instead of the terminal — triggered only from the
        Cogwheel's "Launch with Debug Log" action (see _on_debug_launch_requested
        below). The normal Play button always calls this with debug=False and never
        logs, per the Per-Game Debug Launch Logs spec.
        """
        if not self._game_id:
            return
        game = db.get_game(self._game_id)
        if not game:
            return

        if console_games.is_console_game(game):
            try:
                from install import installer as _inst
                argv, cwd = console_games.launch_spec(self._game_id)
                proc = self._spawn_process(
                    argv, shell=False, cwd=cwd, env=_inst._clean_subprocess_env(),
                    debug=debug, folder_name=game["folder_name"])
                log.info("Launched console game via emulator: %s (cwd=%s)", argv, cwd)
                # "emulator" is not a proton binary and the prefix is empty, so
                # PlaytimeWatcher simply waits on this process.
                self.game_launched.emit(self._game_id, proc, "emulator", "")
            except console_games.LaunchError as e:
                QMessageBox.warning(self, "Launch Error", str(e))
            except Exception as e:
                QMessageBox.warning(self, "Launch Error",
                                    f"Could not start the emulator:\n{e}")
            return

        folder_name  = game["folder_name"]
        exe_path     = (game["exe_path"]     or "").strip()
        wine_prefix  = (game["wine_prefix"]  or "").strip()
        desktop_path = (game["desktop_path"] or "").strip()

        # Resolve the character once for Play and Debug, before any launch fallback.
        from saves import save_profiles
        from ui.saves.save_profiles_dialog import prepare_launch
        try:
            selected = prepare_launch(self, game)
            if selected is False or self._game_id != game["id"]:
                return
        except Exception as exc:
            QMessageBox.warning(self, "Save profile unavailable", str(exc))
            return

        def ready_to_play(wine_bin):
            nonlocal selected
            self._maybe_snapshot_before_launch(game, wine_bin, wine_prefix)
            # Restore offers can change the link. Never start a different or
            # protected character, including on the .desktop and exe paths.
            try:
                if selected is None:
                    # A first restore may just have linked a backup with multiple characters.
                    selected = prepare_launch(self, game)
                    if selected is False:
                        return False
                else:
                    save_profiles.check_launch(game["id"], selected)
            except Exception as exc:
                QMessageBox.warning(self, "Save profile unavailable", str(exc))
                return False
            return self._game_id == game["id"]

        # Preferred path: use stored launch_cmd and launch_cwd directly.
        # These are set by _extract_launch_info at install time and never
        # depend on the .desktop file being present on disk.
        launch_cmd = (game["launch_cmd"] or "").strip() if "launch_cmd" in game.keys() else ""
        launch_cwd = (game["launch_cwd"] or "").strip() if "launch_cwd" in game.keys() else ""

        if launch_cmd:
            try:
                cwd      = launch_cwd if (launch_cwd and Path(launch_cwd).exists()) else None
                wine_bin = _parse_wine_bin(launch_cmd)
                if not ready_to_play(wine_bin):
                    return
                proc     = self._spawn_process(
                    launch_cmd, shell=True, cwd=cwd,
                    debug=debug, folder_name=folder_name)
                log.info("Launched game %s (cwd=%s wine_bin=%s debug=%s)",
                         self._game_id, cwd, wine_bin, debug)
                self.game_launched.emit(
                    self._game_id, proc, wine_bin, wine_prefix)
                return
            except Exception as e:
                log.warning("launch_cmd failed: %s — falling back to .desktop", e)

        # Legacy fallback: parse .desktop file (for games installed before
        # launch_cmd was added, or where launch_cmd is blank).
        if desktop_path and Path(desktop_path).exists():
            try:
                from storage.dbsafety import parse_desktop
                shortcut = parse_desktop(Path(desktop_path))
                # A profile launcher points back to this method through VaultPlay.
                # Never recurse into it or follow a different game's shortcut.
                exec_line = (shortcut.get("Exec") if shortcut.get("X-VaultPlay-Profile") != "true"
                             and shortcut.get("X-VaultPlay-Owner", str(game["id"])) == str(game["id"])
                             else None)
                cwd_line = shortcut.get("Path")
                if exec_line:
                    cwd      = cwd_line if (cwd_line and Path(cwd_line).exists()) else None
                    wine_bin = _parse_wine_bin(exec_line)
                    if not ready_to_play(wine_bin):
                        return
                    proc     = self._spawn_process(
                        exec_line, shell=True, cwd=cwd,
                        debug=debug, folder_name=folder_name)
                    log.info("Launched game %s via shortcut (cwd=%s wine_bin=%s debug=%s)",
                             self._game_id, cwd, wine_bin, debug)
                    self.game_launched.emit(
                        self._game_id, proc, wine_bin, wine_prefix)
                    return
            except Exception as e:
                log.warning(".desktop exec failed: %s — falling back to exe", e)

        # Fallback: reconstruct the launch command from stored data
        if not exe_path or not Path(exe_path).exists():
            QMessageBox.warning(
                self, "Launch Error",
                f"Game executable not found:\n{exe_path or '(not set)'}\n\n"
                "Try reinstalling the game, or open the game folder and "
                "run the .exe manually."
            )
            return

        try:
            from install import installer as install_mod
            stored_version = game["proton_version"] or db.get_setting("default_proton_version", "")
            wine_bin = install_mod._resolve_wine_bin(
                protondb_mod.get_version_path(stored_version)
            ) if stored_version else "wine"
            prefix_path = Path(wine_prefix) if wine_prefix else None
            if prefix_path:
                env = install_mod._build_wine_env(wine_bin, prefix_path)
            else:
                env = {**os.environ}
            if Path(wine_bin).name == "proton":
                cmd = [wine_bin, "run", exe_path]
            else:
                cmd = [wine_bin, exe_path]
            from launch import launch_options
            fragments = launch_options.build_command(
                launch_options.get_effective_options(self._game_id),
                is_proton=Path(wine_bin).name == "proton", engine=install_mod._game_engine(game))
            env.update(fragments["env"])
            cmd.extend(fragments["args"])
            if fragments["wrap_gamemode"]:
                cmd.insert(0, "gamemoderun")
            if not ready_to_play(wine_bin):
                return
            proc = self._spawn_process(
                cmd, shell=False, cwd=str(Path(exe_path).parent), env=env,
                debug=debug, folder_name=folder_name)
            log.info("Launched: %s %s (WINEPREFIX=%s debug=%s)",
                     wine_bin, exe_path, wine_prefix, debug)
            self.game_launched.emit(self._game_id, proc, wine_bin, wine_prefix)
        except Exception as e:
            QMessageBox.warning(self, "Launch Error", f"Could not launch game:\n{e}")

    def _on_launch_clicked(self):
        self._launch_game(debug=False)

    def _on_debug_launch_requested(self, game_id: int):
        """
        Cogwheel → "Launch with Debug Log". The Cogwheel button is always scoped to
        whichever game is currently loaded on this page, so game_id should always
        equal self._game_id — the check is just a safety net against a stale signal.
        """
        if game_id != self._game_id:
            return
        self._launch_game(debug=True)

    def _on_open_folder(self):
        """Open the game's install folder in the file manager."""
        if not self._game_id:
            return
        game = db.get_game(self._game_id)
        if not game:
            return
        install_path = (game["install_path"] or "").strip()
        if not install_path or not Path(install_path).exists():
            QMessageBox.information(
                self, "Open Folder",
                "Install folder not found. The game may have been moved or deleted."
            )
            return
        try:
            _target = install_path
            if Path(install_path).is_file():
                _target = str(Path(install_path).parent)
            subprocess.Popen(["xdg-open", _target])
        except Exception as e:
            QMessageBox.warning(self, "Open Folder",
                                f"Could not open folder:\n{e}")

    def _on_uninstall_clicked(self):
        """Single-window uninstall: ui/install/uninstall_dialog.py asks what to remove
        (record/shortcut, game files, Wine prefix) with checkboxes."""
        if not self._game_id:
            return
        game = db.get_game(self._game_id)
        if not game:
            return

        title        = game["title"] or game["display_name"] or game["folder_name"]
        install_path = (game["install_path"] or "").strip()
        wine_prefix  = (game["wine_prefix"]  or "").strip()
        desktop_path = (game["desktop_path"] or "").strip()
        script_path  = (game["script_path"]  or "").strip()

        from PyQt6.QtWidgets import QDialog
        from ui.install.uninstall_dialog import UninstallDialog
        from install import uninstall_guard
        dlg = UninstallDialog(
            title, install_path, wine_prefix, parent=self,
            show_prefix=not console_games.is_console_game(game),
            files_block=uninstall_guard.block_reason(install_path, self._game_id)
            if install_path else None,
            prefix_block=uninstall_guard.block_reason(wine_prefix, self._game_id)
            if wine_prefix else None)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        errors = []

        if dlg.delete_files() and install_path and Path(install_path).exists():
            why = uninstall_guard.block_reason(install_path, self._game_id)
            try:
                if why:
                    raise OSError(why)
                if Path(install_path).is_file():
                    Path(install_path).unlink()   # a single-file console game
                else:
                    shutil.rmtree(install_path)
                log.info("Deleted game files: %s", install_path)
            except Exception as e:
                errors.append(f"Could not delete game files:\n{e}")

        if dlg.delete_prefix() and wine_prefix and Path(wine_prefix).exists():
            why = uninstall_guard.block_reason(wine_prefix, self._game_id)
            try:
                if why:
                    raise OSError(why)
                shutil.rmtree(wine_prefix)
                log.info("Deleted Wine prefix: %s", wine_prefix)
            except Exception as e:
                errors.append(f"Could not delete Wine prefix:\n{e}")

        # Keep the record and shortcuts available for a retry on failure.
        if dlg.remove_record() and not errors:
            for p in (desktop_path, script_path):
                if not p or not Path(p).exists():
                    continue
                reason = uninstall_guard.block_reason(p, self._game_id)
                if reason:
                    log.info("Keeping shortcut %s: %s", p, reason)
                    continue
                try:
                    Path(p).unlink()
                except OSError as e:
                    errors.append(f"Could not remove {p}: {e}")
            if not errors:
                try:
                    db.remove_install(self._game_id)
                except Exception as e:
                    errors.append(f"Could not remove the install record:\n{e}")

        if errors:
            QMessageBox.warning(self, "Uninstall", "\n\n".join(errors))

        self.load_game(self._game_id)
        self.install_finished.emit(self._game_id)

    def _on_install_finished(self, game_id: int):
        self.load_game(game_id)
        self.install_finished.emit(game_id)

    def _on_cogwheel_changed(self, game_id: int):
        """Any Cogwheel Menu action (Proton change, redists, path repair,
        save relink) can change info shown on this page — just reload."""
        self.load_game(game_id)
        self.install_finished.emit(game_id)
