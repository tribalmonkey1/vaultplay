"""
ui/install/console_install_dialog.py - install dialog for emulated (console) games.

Much simpler than InstallDialog: pick where on this computer the game goes,
press Install. The game is copied/extracted there and counts as installed.
"""
import logging
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QComboBox,
    QProgressBar, QMessageBox,
)

import db
from emulation import console_games
from emulation import platforms
from library import scanner
from ui.style import COLORS

log = logging.getLogger(__name__)
_BASE = "background: transparent; border: none;"


class _Worker(QThread):
    progress = pyqtSignal(str, int, str)
    done = pyqtSignal(dict)

    def __init__(self, game_id: int, game_path: str, parent=None):
        super().__init__(parent)
        self._gid = game_id
        self._path = game_path

    def run(self):
        try:
            from install import installer
            res = installer.run_install(
                self._gid, {"game_path": self._path, "install_tag": "emulator"},
                lambda s, p, m: self.progress.emit(s, int(p), m))
        except Exception as e:      # never let the thread die silently
            log.exception("console install failed")
            res = {"success": False, "error": str(e), "install_path": "",
                   "exe_path": "", "warning": ""}
        self.done.emit(res)


class ConsoleInstallDialog(QDialog):
    install_finished = pyqtSignal(int)   # game_id

    def __init__(self, game: dict, parent=None):
        super().__init__(parent)
        self._game = game
        self._gid = game["id"]
        self._worker = None
        self.setWindowTitle("Install Game")
        self.setModal(True)
        self.setMinimumWidth(500)
        self.setStyleSheet(f"QDialog {{ background: {COLORS['surface']}; }}")

        plat = db.get_game_platform(self._gid)
        plat_label = platforms.platform_label(plat)
        title = game.get("title") or game.get("display_name") or game.get("folder_name")

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 16)
        root.setSpacing(12)

        head = QLabel(f"Install <b>{title}</b>")
        head.setFont(QFont("DM Sans", 13))
        head.setWordWrap(True)
        head.setStyleSheet(f"color: {COLORS['text']}; {_BASE}")
        root.addWidget(head)

        size = scanner.format_size(game.get("size_bytes") or 0)
        sub = QLabel(f"{plat_label} game · {size}. The game is copied to this "
                     "computer and played with your emulator — nothing else "
                     "is installed.")
        sub.setFont(QFont("DM Sans", 10))
        sub.setWordWrap(True)
        sub.setStyleSheet(f"color: {COLORS['text_muted']}; {_BASE}")
        root.addWidget(sub)

        lbl = QLabel("Install to")
        lbl.setFont(QFont("DM Sans", 10))
        lbl.setStyleSheet(f"color: {COLORS['text_muted']}; {_BASE}")
        root.addWidget(lbl)
        self.path_combo = QComboBox()
        self.path_combo.setFont(QFont("DM Mono", 10))
        # This console's own location (Settings -> Emulation) comes first.
        own = console_games.get_platform_install_path(plat)
        if own:
            self.path_combo.addItem(own)
        for p in db.get_install_paths():
            if self.path_combo.findText(p) < 0:
                self.path_combo.addItem(p)
        if self.path_combo.count() == 0:
            self.path_combo.addItem(str(Path.home() / "Games"))
        root.addWidget(self.path_combo)

        self.emu_note = QLabel("")
        self.emu_note.setFont(QFont("DM Sans", 10))
        self.emu_note.setWordWrap(True)
        self.emu_note.setStyleSheet(f"color: {COLORS['accent']}; {_BASE}")
        cfg = db.get_emulator_config(plat) or {}
        if not (cfg.get("emulator_path") or "").strip():
            self.emu_note.setText(
                f"No emulator is set for {plat_label} yet. You can still "
                "install; set it in Settings → Emulation before playing.")
        else:
            self.emu_note.hide()
        root.addWidget(self.emu_note)

        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        self.bar.hide()
        root.addWidget(self.bar)
        self.status = QLabel("")
        self.status.setFont(QFont("DM Mono", 9))
        self.status.setWordWrap(True)
        self.status.setStyleSheet(f"color: {COLORS['text_muted']}; {_BASE}")
        root.addWidget(self.status)

        row = QHBoxLayout()
        row.addStretch()
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)
        row.addWidget(self.cancel_btn)
        self.go_btn = QPushButton("Install")
        self.go_btn.setDefault(True)
        self.go_btn.clicked.connect(self._start)
        row.addWidget(self.go_btn)
        root.addLayout(row)

    # ── actions ──────────────────────────────────────────────────────────
    def _busy(self, busy: bool):
        for w in (self.path_combo, self.cancel_btn, self.go_btn):
            w.setEnabled(not busy)
        self.bar.setVisible(busy)

    def _start(self):
        self._busy(True)
        self.bar.setValue(0)
        self.status.setText("Starting…")
        self._worker = _Worker(self._gid, self.path_combo.currentText(), self)
        self._worker.progress.connect(self._on_progress)
        self._worker.done.connect(self._on_done)
        self._worker.start()

    def _on_progress(self, _stage, pct, msg):
        self.bar.setValue(max(0, min(100, pct)))
        self.status.setText(msg)

    def _on_done(self, res: dict):
        self._busy(False)
        if not res.get("success"):
            self.status.setText("")
            QMessageBox.warning(self, "Install failed",
                                res.get("error") or "The install failed.")
            return
        if res.get("assist"):
            from ui.install.emulator_assist_dialog import EmulatorAssistDialog
            dlg = EmulatorAssistDialog(self._gid, res["assist"], res["install_path"], self)
            # The game itself is already recorded when only its DLC needs the
            # emulator, so "Not now" still finishes the install.
            if dlg.exec() or res["assist"].get("launch_file"):
                self.install_finished.emit(self._gid)
                self.accept()
            return
        if res.get("warning"):
            QMessageBox.information(self, "Installed", res["warning"])
        self.install_finished.emit(self._gid)
        self.accept()

    def reject(self):
        if self._worker is not None and self._worker.isRunning():
            return      # can't cancel mid-copy; avoid half-states
        super().reject()
