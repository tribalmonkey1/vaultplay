"""
ui/install/emulator_assist_dialog.py - finish installing a game INSIDE its emulator
(Azahar .cia, Vita3K .vpk). The file has been copied; the person installs it from the
emulator's menu, then presses Continue and VaultPlay finds the installed title.
"""
import logging
import subprocess

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont, QDesktopServices
from PyQt6.QtCore import QUrl
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QMessageBox,
)

from emulation import console_assist
from emulation import platforms
from ui.style import COLORS

log = logging.getLogger(__name__)
_BASE = "background: transparent; border: none;"

_STEPS = {
    "3ds": "In Azahar choose  File → Install CIA…  and pick the file(s) below.",
    "vita": "In Vita3K choose  File → Install .vpk…  and pick the file(s) below.",
}


class EmulatorAssistDialog(QDialog):
    def __init__(self, game_id: int, assist: dict, dest: str, parent=None):
        super().__init__(parent)
        self._gid = game_id
        self._assist = assist
        self._dest = dest
        self.result_info = None
        self.setWindowTitle("Finish installing")
        self.setModal(True)
        self.setMinimumWidth(520)
        self.setStyleSheet(f"QDialog {{ background: {COLORS['surface']}; }}")
        plat = assist["platform"]
        name = assist["name"]

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 16)
        root.setSpacing(12)

        # launch_file: the game itself is already installed (it launches from
        # its file) and only extras — DLC / updates — go into the emulator.
        extras_only = bool(assist.get("launch_file"))
        head = QLabel(f"The game is installed. Now add its DLC in <b>{name}</b>"
                      if extras_only else f"One more step: install it in <b>{name}</b>")
        head.setFont(QFont("DM Sans", 13))
        head.setWordWrap(True)
        head.setStyleSheet(f"color: {COLORS['text']}; {_BASE}")
        root.addWidget(head)

        how = QLabel((f"{platforms.platform_label(plat)} DLC and updates live inside {name} "
                      f"itself. {_STEPS.get(plat, '')} Then come back and press Continue — "
                      "or Not now to play without them for now.")
                     if extras_only else
                     f"{platforms.platform_label(plat)} games live inside {name} itself. "
                     f"{_STEPS.get(plat, '')} Then come back and press Continue.")
        how.setFont(QFont("DM Sans", 10))
        how.setWordWrap(True)
        how.setStyleSheet(f"color: {COLORS['text_muted']}; {_BASE}")
        root.addWidget(how)

        self.files = QLabel("")
        self.files.setFont(QFont("DM Mono", 9))
        self.files.setWordWrap(True)
        self.files.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.files.setStyleSheet(f"color: {COLORS['text']}; {_BASE}")
        root.addWidget(self.files)

        self.status = QLabel("")
        self.status.setFont(QFont("DM Sans", 10))
        self.status.setWordWrap(True)
        self.status.setStyleSheet(f"color: {COLORS['accent']}; {_BASE}")
        root.addWidget(self.status)

        row = QHBoxLayout()
        self.open_emu = QPushButton(f"Open {name}")
        self.open_emu.clicked.connect(self._open_emulator)
        self.open_emu.setEnabled(bool(assist.get("emulator")))
        row.addWidget(self.open_emu)
        self.open_dir = QPushButton("Show files")
        self.open_dir.clicked.connect(self._open_folder)
        row.addWidget(self.open_dir)
        row.addStretch()
        self.cancel_btn = QPushButton("Not now")
        self.cancel_btn.clicked.connect(self.reject)
        row.addWidget(self.cancel_btn)
        self.go_btn = QPushButton("Continue")
        self.go_btn.setDefault(True)
        self.go_btn.clicked.connect(self._continue)
        row.addWidget(self.go_btn)
        root.addLayout(row)
        self._render()

    def _render(self):
        lines = []
        for it in self._assist["items"]:
            mark = "✓" if it.get("target") else "•"
            tid = f"  [{it['title_id']}]" if it.get("title_id") else ""
            lines.append(f"{mark} {it['label']}{tid}")
        self.files.setText("\n".join(lines))

    def _open_emulator(self):
        try:
            subprocess.Popen(self._assist["emulator"], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            QMessageBox.warning(self, "Open emulator", f"Could not start it: {e}")

    def _open_folder(self):
        from pathlib import Path
        p = Path(self._dest)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(p if p.is_dir() else p.parent)))

    def _continue(self):
        res = console_assist.complete(self._gid, self._assist, self._dest)
        self._render()
        if not res.get("success"):
            self.status.setText(res.get("error") or "Not installed yet.")
            return
        if res.get("warning"):
            QMessageBox.information(self, "Installed", res["warning"])
        self.result_info = res
        self.accept()
