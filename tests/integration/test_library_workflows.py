"""Exercise the real review dialogs, fullscreen, list view and Settings offscreen."""
from pathlib import Path
from unittest.mock import patch

import os
import time
import traceback

from _app_harness import app, errors, nas, pump, step, tmp, w, _real_popen
from PyQt6.QtWidgets import QMessageBox
import subprocess
import sys
import db
from install import installer
from launch import protondb
from ui.install.discovery_dialog import DiscoveryDialog
from ui.install.locate_game_dialog import LocateGameDialog
from ui.library.smart_collection_dialog import SmartCollectionDialog
from ui.settings.setup_wizard import SetupWizard
from ui.install.dependency_help import offer
from core.qt_threads import live_count


def until(done):
    end = time.monotonic() + 5
    while not done() and time.monotonic() < end:
        pump(0.02)
    assert done(), errors
    pump(.04)


def exercise():
    w._load_library()
    lib = w.library_view
    lib.list_btn.click()
    assert lib.game_list.topLevelItemCount() == len(lib._filtered) > 0
    lib.list_btn.click()
    assert lib._content_stack.currentWidget() == lib.scroll
    w.set_controller_fullscreen(True)
    assert w.isFullScreen() and lib._controller_focus_visible
    w.set_controller_fullscreen(False)
    assert not w.isFullScreen()
    w._show_game_detail(lib._filtered[0]["id"])
    assert w.detail_view.neighbors[1].isEnabled()
    w.detail_view.neighbors[1].click()
    assert w.detail_view._game_id == lib._filtered[1]["id"]
    w._show_settings()
    w.settings_view.search_settings.setText("Fullscreen")
    assert w.settings_view._current_page == 11
    w.settings_view.search_settings.clear()
    w.stack.setCurrentIndex(0)

    preview = SmartCollectionDialog(w)
    preview.inputs["installed"].setCurrentIndex(2)
    preview.name.setText("Backlog")
    assert preview.results.count() and not db.get_collections()
    preview.create.click()
    w._on_collection_selected(preview.collection_id, "Backlog")
    assert lib._filtered and lib.collection_lock_btn.isHidden()

    games = tmp / "games"
    external = games / "Outside Library"
    external.mkdir(parents=True)
    exe = external / "Example.exe"
    exe.touch()
    prefix = tmp / "prefixes" / "outsidelibrary"
    prefix.mkdir(parents=True)
    (prefix / "system.reg").touch()
    db.set_setting("wine_prefix_root", str(prefix.parent))
    db.set_install_paths([str(games), str(tmp / "drive2")])
    wiz = SetupWizard()
    wiz.nas_edit.setText(str(exe))
    assert not wiz._validate_nas()
    wiz.nas_edit.setText(str(nas))
    wiz.install_edit.setText(str(games))
    wiz._save()
    assert db.get_install_paths() == [str(games), str(tmp / "drive2")]
    before = len(db.get_all_games())
    review = DiscoveryDialog(w)
    review.show()
    until(lambda: review.paths.isEnabled())
    assert review.paths.count() == 1 and review.title.text() == external.name
    assert review.rows[0]["prefix"] == str(prefix)
    review.review.click()  # Harness cancels the locate dialog
    assert len(db.get_all_games()) == before
    installer.APPS_DIR.mkdir(parents=True, exist_ok=True)
    original = installer.APPS_DIR / "Outside Library.desktop"
    original.write_text("[Desktop Entry]\nName=Existing\nExec=original\n")
    game = dict(id=None, title=external.name, display_name=external.name, folder_name=external.name)
    with patch.object(protondb, "get_versions_for_ui", return_value=[]), \
         patch.object(installer, "extract_exe_icon", return_value=""), \
         patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
        dlg = LocateGameDialog(game, w, review.rows[0])
        assert dlg._exe == str(exe)
        dlg._go()
        until(lambda: not dlg._busy)
        assert game["id"], dlg.msg_label.text()
    assert db.get_game(game["id"])["is_installed"]
    assert original.read_text().endswith("Exec=original\n")
    assert game["id"] not in db.get_game_ids_in_collection(preview.collection_id)
    review.close()

    clipboard = app.clipboard()
    clipboard.setText("old")
    offer(w, db.get_game(game["id"]), ["missing.dll"], "Test")
    assert clipboard.text() == "old"
    with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes):
        offer(w, db.get_game(game["id"]), ["missing.dll"], "Test")
    assert "missing.dll" in clipboard.text() and Path(clipboard.text().splitlines()[-1]).is_file()
    step("Both launch modes deliver a missing library to the copy prompt")
    w._show_game_detail(game["id"])
    error = "err:module:import_dll Library MSVCP140.dll (which is needed by Example.exe) not found"
    command = [sys.executable, "-c", f"import sys; print({error!r},file=sys.stderr)"]
    with patch.object(subprocess, "Popen", _real_popen), \
         patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes):
        for debug in (False, True):
            clipboard.clear()
            process = w.detail_view._spawn_process(command, cwd=str(tmp), shell=False,
                                                   debug=debug, folder_name="Example")
            assert process.wait(timeout=5) == 0
            until(lambda: "msvcp140.dll" in clipboard.text())
            log_path = Path(clipboard.text().splitlines()[-1])
            assert log_path.is_file() and "msvcp140.dll" in log_path.read_text()
    until(lambda: not live_count())
    assert not errors, errors


try:
    exercise()
except BaseException:
    traceback.print_exc()
    print(errors, flush=True)
    os._exit(1)
print("Library workflows passed", flush=True)
os._exit(0)
