"""Review possible installs one at a time. Browsing and dismissal are read-only."""
import json
from pathlib import Path

from PyQt6.QtWidgets import (QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel,
                             QLineEdit, QListWidget, QMessageBox, QPushButton, QVBoxLayout)

import db
from install import install_discovery
from ui.background import submit
from ui.style import accent_button_style, review_list_style
from ui.install.locate_game_dialog import LocateGameDialog


class DiscoveryDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Add Installed")
        self.resize(700, 510)
        self.added = False
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Select a Windows game to review its executable, Wine prefix and shortcut."))
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.paths = QListWidget()
        self.paths.setStyleSheet(review_list_style())
        layout.addWidget(self.paths)
        self.game = QComboBox()
        self.title = QLineEdit()
        self.title.setPlaceholderText("Name for the new library game")
        self.info = QLabel()
        self.info.setWordWrap(True)
        for widget in (self.game, self.title, self.info):
            layout.addWidget(widget)
        self.game.currentIndexChanged.connect(lambda i: self.title.setVisible(i == 0))
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.browse = QPushButton("Browse another folder…")
        self.skip = QPushButton("Ignore folder")
        self.review = QPushButton("Review && add…")
        self.review.setStyleSheet(accent_button_style())
        close = QPushButton("Done")
        actions.addWidget(self.browse)
        actions.addWidget(self.skip)
        actions.addStretch()
        actions.addWidget(close)
        actions.addWidget(self.review)
        self.browse.clicked.connect(self._browse)
        self.skip.clicked.connect(self._skip)
        self.review.clicked.connect(self._review)
        close.clicked.connect(self.accept)
        self.paths.currentRowChanged.connect(self._selected)
        self.rows = []
        self._scan()

    def _browse(self):
        path = QFileDialog.getExistingDirectory(self, "Choose an installed game")
        if path:
            self._scan(path)

    def _scan(self, path=None):
        self.manual = path
        self.status.setText("Looking for games…")
        for btn in (self.browse, self.review, self.skip):
            btn.setEnabled(False)
        self.paths.setEnabled(False)
        submit(lambda: install_discovery.discover(path, include_ignored=True), self._ready)

    def _ready(self, result, error):
        self.browse.setEnabled(True)
        self.paths.setEnabled(True)
        self.paths.clear()
        games, self.rows = result or ([], [])
        self.games = {g["id"]: g for g in games}
        self.game.clear()
        self.game.addItem("Add as a new local PC game", None)
        for game in games:
            self.game.addItem(f"{game['title']}  ·  {game['category']}", game["id"])
        self._render()
        if error:
            self.status.setText(error)
        elif self.manual and not self.rows:
            self.status.setText("This folder is already installed or unavailable.")

    def _render(self):
        self.paths.clear()
        ignored = install_discovery.ignored_paths()
        count = len(self.rows)
        self.status.setText(f"{count} possible {'install' if count == 1 else 'installs'}"
                            "  ·  Ignored folders are shown for manual review.")
        for row in self.rows:
            self.paths.addItem(("Ignored  ·  " if row["path"] in ignored else "") + row["path"])
        self.paths.setCurrentRow(0)
        self._selected(self.paths.currentRow())
        if not self.rows:
            self.status.setText("No new installs detected. Browse to a game folder to add it manually.")

    def _selected(self, i):
        for widget in (self.game, self.skip, self.review, self.title):
            widget.setEnabled(i >= 0)
        if i < 0:
            self.info.clear()
            self.title.clear()
            return
        row = self.rows[i]
        self.game.setCurrentIndex(max(0, self.game.findData(row["game_id"])))
        self.title.setText(Path(row["path"]).name)
        self.info.setText(f"Wine prefix   {row['prefix'] or 'Choose or create during review'}\n"
                          f"Shortcut   {row['desktop'] or 'No unique match'}")

    def _skip(self):
        row = self.rows.pop(self.paths.currentRow())
        paths = install_discovery.ignored_paths() | {row["path"]}
        db.set_setting("ignored_install_paths", json.dumps(sorted(paths)))
        self._render()

    def _review(self):
        row = self.rows[self.paths.currentRow()]
        gid = self.game.currentData()
        if gid:
            game = dict(db.get_game(gid))
            if game.get("is_installed"):
                QMessageBox.warning(self, "Already installed", "This game already has an install.")
                return
        else:
            title = self.title.text().strip()
            if not title:
                self.title.setFocus()
                return
            game = dict(id=None, title=title, display_name=title, folder_name=Path(row["path"]).name)
        if LocateGameDialog(game, self, row).exec():
            self.added = True
            self._scan()
