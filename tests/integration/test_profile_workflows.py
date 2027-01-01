"""Exercise profile and compatibility UIs using an isolated library and a mocked runner."""
from pathlib import Path
from unittest.mock import patch
from PyQt6.QtWidgets import QDialog

# Exercise the real modal loop for the profile picker and background switch.
modal_exec = QDialog.exec

import os
import time
import traceback

from _app_harness import errors, pump, tmp, w
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QMessageBox
import db
from launch import compatibility
from launch import protondb
from saves import save_backup
from saves import save_profiles
from core.qt_threads import live_count
from ui.saves.save_profiles_dialog import (LaunchProfileDialog, ProfileEditor, SaveProfilesDialog,
                                     CLOUD_TIP, _SwitchProgress)
from ui.saves.save_history_dialog import SaveHistoryDialog
from PyQt6.QtWidgets import QLabel
from ui.install.compatibility_dialog import CompatibilityDialog, stage_in_editor
from ui.install.cogwheel_menu import ManageInstallDialog
from ui.install.install_dialog import InstallDialog


def until(done):
    end = time.monotonic() + 5
    while not done() and time.monotonic() < end:
        pump(.02)
    assert done(), errors
    pump(.03)


def launch_checks(game, dialog, folder):
    gid = game["id"]
    mage = dialog.rows[1]["id"]
    assert dialog.default.isVisible() and dialog.default.currentIndex() == 0
    for row in (None, dialog.rows[0]):
        editor = ProfileEditor(dialog, row, duplicate=bool(row))
        assert any(CLOUD_TIP in label.text() for label in editor.findChildren(QLabel))
        editor.close()
    dialog.default.activated.emit(2)
    until(lambda: not dialog.busy)
    assert save_profiles.default_profile(gid) == mage
    assert dialog.rows[0]["automatic"] and not dialog.activate.isEnabled()
    dialog.default.activated.emit(0)
    until(lambda: not dialog.busy)
    assert save_profiles.default_profile(gid) is None
    save_profiles.switch(gid, "original")
    dialog.close()

    view = w.detail_view
    view.blockSignals(True)  # No real playtime watcher.
    calls = []
    def choose(picker):
        calls.append("ask")
        assert picker.list.currentRow() == 0
        picker.list.setCurrentRow(1)
        if len(calls) == 1:
            QTimer.singleShot(0, picker.reject)
        else:
            picker.remember.setChecked(True)
            QTimer.singleShot(0, picker.play.click)
        return modal_exec(picker)

    with patch.object(_SwitchProgress, "exec", lambda self: modal_exec(self)), \
            patch.object(LaunchProfileDialog, "exec", choose), \
            patch.object(view, "_spawn_process") as spawn, patch.object(view, "_maybe_snapshot_before_launch"):
        view._on_launch_clicked()
        assert not spawn.called and (folder / "save").read_text() == "level 99"
        view._on_debug_launch_requested(gid)
        assert spawn.call_count == 1 and spawn.call_args.kwargs["debug"]
        assert save_profiles.default_profile(gid) == mage and not (folder / "save").exists()
        (folder / "save").write_text("mage level 4")
        with patch.object(save_profiles, "default_profile", return_value=None):
            save_profiles.switch(gid, "original")  # simulate an older installation with a stale link
        view._on_launch_clicked()
        assert spawn.call_count == 2 and not spawn.call_args.kwargs["debug"]
        assert (folder / "save").read_text() == "mage level 4"
        assert calls == ["ask", "ask"]
    # A profile-aware desktop entry uses exactly the same Play path.
    from launch import profile_shortcut
    from storage import dbsafety
    from install import installer
    import shlex
    from PyQt6.QtWidgets import QApplication
    db.update_install_fields(gid, launch_cmd="wine game.exe")
    with patch.object(installer, "APPS_DIR", folder.parent / "applications"):
        dialog._reload()
        dialog.shortcut.click()
        until(lambda: not dialog.busy)
        token = profile_shortcut.token_for(gid)
        assert token, dialog.status.text()
        path = Path(db.get_game(gid)["desktop_path"])
        entry = dbsafety.parse_desktop(path)
        assert shlex.split(entry["Exec"])[-2:] == ["--launch-profile", token]
        assert db.get_game(gid)["launch_cmd"] == "wine game.exe"
        with patch.object(view, "_spawn_process") as spawn, patch.object(view, "_maybe_snapshot_before_launch"), \
                patch.object(QMessageBox, "warning") as warning, patch.object(QApplication, "activeModalWidget", return_value=None):
            profile_shortcut.launch(w, token)
            assert spawn.call_count == 1, warning.call_args
            save_profiles.set_default(gid, None)
            with patch.object(LaunchProfileDialog, "exec", return_value=0) as ask:
                profile_shortcut.launch(w, token)
                ask.assert_called_once()
            assert spawn.call_count == 1
            save_profiles.set_protected(gid, mage, True)
            with patch.object(LaunchProfileDialog, "exec", return_value=0):
                profile_shortcut.launch(w, token)
            assert spawn.call_count == 1
            save_profiles.set_protected(gid, mage, False)
            profile_shortcut.configure(gid, False)
            assert dbsafety.parse_desktop(path)["Exec"] == "wine game.exe"
            profile_shortcut.launch(w, token)
            assert spawn.call_count == 1 and warning.called
    # A pre-launch restore can be the first time this PC encounters the profile list.
    save_profiles.set_default(gid, None)
    paths = db.get_save_paths(gid)
    db.set_save_paths(gid, "", "")
    with patch.object(view, "_maybe_snapshot_before_launch",
                      side_effect=lambda *_: db.set_save_paths(gid, **paths)), \
            patch.object(LaunchProfileDialog, "exec", return_value=0) as picker_exec, \
            patch.object(view, "_spawn_process") as spawn:
        view._on_launch_clicked()
        picker_exec.assert_called_once()
        spawn.assert_not_called()
    save_profiles.set_default(gid, mage)
    view.blockSignals(False)
    dialog.show()
    dialog._reload("original")
    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
        dialog.protect.click()
        until(lambda: not dialog.busy)
    assert dialog.rows[0]["protected"] and not dialog.activate.isEnabled()
    assert dialog.default.findData("original") < 0
    history = SaveHistoryDialog(dialog.rows[0]["path"], dialog, profile=dialog.rows[0], game_id=gid)
    assert history.entries and not history.rollback.isEnabled()
    picker = LaunchProfileDialog(game, dialog.rows, w)
    assert picker.list.currentRow() == 1 and not picker.list.item(0).flags()
    picker.close()


def exercise():
    w.resize(1240, 790)
    game_id = db.upsert_game("Dragons Dogma", str(tmp / "Dragons Dogma"),
                             "Dragon’s Dogma: Dark Arisen", "folder", None, 10, "portable", "PC")
    db.upsert_metadata(game_id, {"title": "Dragon’s Dogma: Dark Arisen", "steam_app_id": 367500})
    db.set_setting("save_backup_enabled", "true")
    db.set_setting("save_backup_root", str(tmp / "backup"))
    prefix = tmp / "wine"
    folder = prefix / "drive_c/users/steamuser/Game/Saves"
    folder.mkdir(parents=True)
    (folder / "save").write_text("level 99")
    original = save_backup.move_and_link(folder, tmp / "backup", "Dragons Dogma")
    db.set_save_paths(game_id, str(original), str(folder))
    exe = tmp / "game.exe"
    exe.touch()
    db.record_install(game_id, str(tmp), str(prefix), exe_path=str(exe), proton_version="system-wine")
    save_profiles.edit(game_id, "original", "Arisen • Level 99", "Post-game warrior. Keep this character for Bitterblack Isle.")
    game = db.get_game(game_id)
    single = SaveProfilesDialog(game, w)
    single.show()
    assert not single.default.isVisible()
    from ui.saves.save_profiles_dialog import prepare_launch
    with patch.object(LaunchProfileDialog, "exec", side_effect=AssertionError("single profile picker")):
        assert prepare_launch(w.detail_view, game) == "original"
    single.close()
    save_profiles.create(game_id, "New mage", "Second playthrough with a new vocation.")
    w._load_library()
    w._show_game_detail(game_id)
    game = db.get_game(game_id)
    assert w.detail_view.profiles_btn.isVisible() and "New mage" in w.detail_view.profiles_btn.text()
    dialog = SaveProfilesDialog(game, w)
    dialog.show()
    dialog.list.setCurrentRow(0)
    assert dialog.activate.isEnabled()
    dialog.activate.click()
    until(lambda: not dialog.busy)
    assert save_profiles.active_name(game_id) == "Arisen • Level 99"
    assert (folder / "save").read_text() == "level 99"
    dialog.list.setCurrentRow(1)
    assert "Second playthrough" in dialog.notes.toPlainText()
    launch_checks(game, dialog, folder)
    assert not dialog.delete_profile.isEnabled()
    save_profiles.set_default(game_id, None)
    temporary = save_profiles.create(game_id, "Temporary")
    save_profiles.switch(game_id, dialog.rows[1]["id"])
    dialog._reload(temporary)
    assert dialog.delete_profile.isEnabled()
    with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.No):
        dialog.delete_profile.click()
        assert not dialog.busy and len(save_profiles.profiles(game_id)) == 3
    def lock_before_yes():
        save_profiles.set_protected(game_id, temporary, True)
        return QMessageBox.StandardButton.Yes
    with patch.object(QMessageBox, "exec", side_effect=lock_before_yes):
        dialog.delete_profile.click()
        until(lambda: not dialog.busy)
        assert len(dialog.rows) == 3 and not dialog.delete_profile.isEnabled()
        assert "protected" in dialog.status.text()
    save_profiles.set_protected(game_id, temporary, False)
    dialog._reload(temporary)
    with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes):
        dialog.delete_profile.click()
        until(lambda: not dialog.busy)
        assert len(dialog.rows) == 2 and (folder / "save").read_text() == "mage level 4"
    dialog.close()

    sample = [{"device": "pc", "gpu": "NVIDIA GeForce RTX 4070", "cpu": "Ryzen 7 7800X3D",
               "gpuDriver": "NVIDIA", "kernel": "6.12", "os": "Linux", "ram": "32 GB",
               "date": "2026-12-12", "result": "Works", "issues": [],
               "layer": "GE-Proton 11", "options": ["skip_launcher", "disable_d3d11"]} for _ in range(3)]
    sample[-1] = dict(sample[-1], result="Failed", issues=["stability"], options=[])
    db.update_protondb(game_id, "gold", "GE-Proton 11", 100, 99, {"GE-Proton 11": 2},
                       expected_app_id=367500, compatibility_sample=sample)
    game = db.get_game(game_id)
    system = dict(gpus=[{"vendor":"nvidia", "name":"GeForce RTX 4070"}],
                  cpu="AMD Ryzen 7 7800X3D", os="Linux", kernel="6.12")
    versions = [{"label":"GE-Proton11-3", "value":"ge-proton11-3", "path": str(tmp / "runner")},
                {"label":"System Wine", "value":"system-wine", "path":"wine"}]
    with patch.object(compatibility, "hardware", return_value=system), \
            patch.object(protondb, "_get_cached_installed", return_value=versions), \
            patch.object(protondb, "fetch_and_store") as remote:
        report = CompatibilityDialog(game, w)
        report.show()
        until(lambda: report.system is not None)
        assert not remote.called
        assert "GE-Proton 11" in report.summary.text()
        assert report.reports.topLevelItemCount() == 3
        assert not report.review.isEnabled()
        report.pick.click()
        report.options["skip_launcher"].click()
        report.options["disable_d3d11"].click()
        assert report.review.isEnabled()
        report.notes.setPlainText("Stutter on startup")
        report.record.click()
        assert report.tests.topLevelItemCount() == 1
        assert "Stutter" in report.test_detail.text()
        report.close()
        before = db.get_launch_option_overrides(game_id)
        for cls in (ManageInstallDialog, InstallDialog):
            dlg = cls(dict(game), w)
            stage_in_editor(dlg, report.runner, ["skip_launcher", "disable_d3d11"])
            assert dlg.proton_combo.currentData() == "ge-proton11-3"
            assert dlg.launch_opts.collect()["launch_args"] == "--launcher-skip"
            assert dlg.launch_opts.collect()["disable_d3d11"]
            dlg.reject()
        assert db.get_launch_option_overrides(game_id) == before
        assert db.get_game(game_id)["proton_version"] == "system-wine"
    until(lambda: not live_count())
    assert not errors, errors


try:
    exercise()
except BaseException:
    traceback.print_exc()
    print(errors, flush=True)
    os._exit(1)
print("Profile and compatibility workflows passed", flush=True)
os._exit(0)
