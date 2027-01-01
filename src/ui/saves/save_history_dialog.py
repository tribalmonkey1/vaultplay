"""Review dated save versions without changing the prefix link."""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QListWidget, QLabel, QPushButton, QMessageBox
from saves import save_history
from ui.background import submit
from ui.style import accent_button_style


class SaveHistoryDialog(QDialog):
    def __init__(self, folder, parent=None, *, platform=None, profile=None, game_id=None):
        super().__init__(parent)
        self.folder = folder
        self.platform = platform
        self.profile = profile
        self.game_id = game_id
        self.busy = False
        self.setWindowTitle("Save history")
        self.resize(530, 410)
        layout = QVBoxLayout(self)
        caption = QLabel()
        caption.setTextFormat(Qt.TextFormat.PlainText)
        caption.setText((profile["name"] if profile else "Save versions") + " · newest first")
        caption.setWordWrap(True)
        layout.addWidget(caption)
        if platform:
            warning = QLabel("Manual versions include this emulator’s entire shared save folder. "
                             "Restoring affects every game in the folder. Close the emulator first.")
            warning.setWordWrap(True)
            layout.addWidget(warning)
        self.rows = QListWidget()
        layout.addWidget(self.rows)
        self.note = QLabel()
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.backup = QPushButton("Save version now")
        self.backup.clicked.connect(lambda: self._start(save_history.snapshot))
        actions.addWidget(self.backup)
        actions.addStretch()
        self.rollback = QPushButton("Restore selected…")
        self.rollback.setStyleSheet(accent_button_style())
        self.rollback.clicked.connect(self._restore)
        actions.addWidget(self.rollback)
        self._reload()

    def _reload(self):
        self.rows.clear()
        try:
            self.entries = save_history.versions(self.folder)
        except (ValueError, OSError) as exc:
            self.entries = []
            self.note.setText(str(exc))
        else:
            self.note.setText(f"Keeps {save_history.KEEP} changed saves. Restoring also backs up current progress.")
        for v in self.entries:
            self.rows.addItem(f"{v['date']}     ·     {v['size'] / 1048576:.2f} MiB")
        protected = self.profile and self.profile.get("protected")
        if protected:
            self.note.setText("This profile is protected. Check the default and manual lock in Save profiles before restoring.")
        self.rollback.setEnabled(bool(self.entries) and not protected)
        self.rows.setCurrentRow(0)

    def _restore(self):
        if self.rows.currentRow() < 0:
            return
        item = self.entries[self.rows.currentRow()]
        scope = "all games in this emulator folder" if self.platform else "this game"
        if self.profile:
            scope = f"profile “{self.profile['name']}”"
        if QMessageBox.question(self, "Restore save", f"Restore {scope} from {item['date']}? "
                                "Your current save will be backed up first.",
                                defaultButton=QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            if self.profile:
                from saves import save_profiles
                self._start(lambda _: save_profiles.restore_version(self.game_id, self.profile["id"], item["id"]))
            else:
                self._start(lambda folder: save_history.restore(folder, item["id"]))

    def _start(self, operation):
        if self.platform:
            from emulation import console_saves
            if console_saves._running(self.platform):
                self.note.setText("Close the emulator before changing save history.")
                return
        self.busy = True
        self.rollback.setEnabled(False)
        self.backup.setEnabled(False)
        self.note.setText("Verifying save files…")
        submit(lambda: operation(self.folder), self._done)

    def _done(self, result, error):
        self.busy = False
        self.backup.setEnabled(True)
        self._reload()
        if error:
            self.note.setText(error)
        elif not result:
            self.note.setText("No changes to back up.")
        else:
            self.note.setText("Save verified. History updated.")

    def reject(self):
        if not self.busy:
            super().reject()
