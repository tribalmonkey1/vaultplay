"""Choose characters and review a profile's notes and independent history."""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                             QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout)

from saves import save_profiles
from ui.background import submit
from ui.saves.save_history_dialog import SaveHistoryDialog
from ui.style import accent_button_style, review_list_style, COLORS
from ui.widgets import NoScrollComboBox


CLOUD_TIP = ("Turn off cloud sync for this game before playing. Steam Cloud or another sync "
             "service could replace this character with a different save.")


def _text(value):
    label = QLabel(value)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


def _profile_label(row):
    tags = []
    if row["active"]:
        tags.append("Active")
    if row["default"]:
        tags.append("Default")
    if row["manual"]:
        tags.append("Protected")
    elif row["automatic"]:
        tags.append("Protected by default")
    if not row["available"]:
        tags.append("Unavailable")
    return "   ·   ".join([row["name"], *tags])


class ProfileEditor(QDialog):
    def __init__(self, parent, row=None, duplicate=False, keep_default=False):
        super().__init__(parent)
        self.resize(460, 295)
        self.setWindowTitle("Duplicate profile" if duplicate else "Edit profile" if row else "New profile")
        layout = QVBoxLayout(self)
        if keep_default:
            verb = f"Copy {row['name']} into a new profile." if duplicate else "Create an empty profile."
            help_text = verb + " Your default stays active. Choose the new profile as default or switch to Ask to play it."
        elif duplicate:
            help_text = f"Copy the current files from {row['name']} and switch to the copy. Its history starts separately."
        elif row:
            help_text = "Changing a name or note leaves the save files and history in place."
        else:
            help_text = "Create an empty save folder and switch to it. Your current character stays backed up."
        layout.addWidget(_text(help_text))
        if duplicate or not row:
            warning = _text("Recommended   ·   " + CLOUD_TIP)
            warning.setStyleSheet(f"color:{COLORS['accent']}; padding:6px 0;")
            layout.addWidget(warning)
        self.name = QLineEdit()
        self.name.setMaxLength(80)
        self.name.setPlaceholderText("Profile name")
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText("Character, class, progress, next quest…")
        if row:
            self.name.setText(row["name"] + (" copy" if duplicate else ""))
            self.notes.setPlainText(row["notes"])
            self.name.selectAll()
        layout.addWidget(self.name)
        layout.addWidget(self.notes)
        row_layout = QHBoxLayout()
        layout.addLayout(row_layout)
        row_layout.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        row_layout.addWidget(cancel)
        confirm = QPushButton("Duplicate and switch" if duplicate else "Save changes" if row else "Create and switch")
        if keep_default:
            confirm.setText("Duplicate" if duplicate else "Create profile")
        confirm.setStyleSheet(accent_button_style())
        confirm.setEnabled(bool(self.name.text().strip()))
        self.name.textChanged.connect(lambda s: confirm.setEnabled(bool(s.strip())))
        confirm.clicked.connect(self.accept)
        row_layout.addWidget(confirm)


class SaveProfilesDialog(QDialog):
    def __init__(self, game, parent=None):
        super().__init__(parent)
        self.gid = game["id"]
        self.busy = False
        self.changed = False
        self.setWindowTitle("Save profiles")
        self.resize(720, 610)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        title = _text(game["title"] or game["display_name"] or game["folder_name"])
        title.setStyleSheet("font-size:21px; font-weight:700;")
        layout.addWidget(title)
        self.current = _text("")
        self.current.setStyleSheet(f"color:{COLORS['accent']}; font-weight:600;")
        layout.addWidget(self.current)
        launch = QHBoxLayout()
        layout.addLayout(launch)
        self.launch_label = _text("When I play this game")
        launch.addWidget(self.launch_label)
        self.default = NoScrollComboBox()
        self.default.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.default.setToolTip("Applies only to this game on this PC. A single profile launches without asking.")
        self.default.activated.connect(self._change_default)
        launch.addWidget(self.default, 1)
        self.default_help = _text("Always use switches to that profile and protects the others. "
                                  "Choose Ask to release automatic protection. Manual locks stay on.")
        layout.addWidget(self.default_help)
        self.shortcut = QCheckBox("Launch the desktop shortcut through VaultPlay")
        self.shortcut.setToolTip("Use this game's profile picker, default and protection checks. "
                                 "VaultPlay keeps third-party shortcuts separate.")
        self.shortcut.clicked.connect(self._shortcut_changed)
        layout.addWidget(self.shortcut)
        self.shortcut_note = _text("Direct shortcuts and cloud sync can change protected saves.")
        layout.addWidget(self.shortcut_note)
        self.list = QListWidget()
        self.list.setStyleSheet(review_list_style())
        self.list.currentRowChanged.connect(self._selected)
        layout.addWidget(self.list, 1)
        self.notes = QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setMaximumHeight(80)
        layout.addWidget(self.notes)
        self.folder = _text("")
        self.folder.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.folder.setStyleSheet(f"color:{COLORS['text_muted']};")
        layout.addWidget(self.folder)
        tools = QHBoxLayout()
        layout.addLayout(tools)
        self.create = QPushButton("Start fresh…")
        self.copy = QPushButton("Duplicate…")
        self.edit = QPushButton("Name and notes…")
        self.history = QPushButton("Save history…")
        self.protect = QPushButton("Protect")
        for btn in (self.create, self.copy, self.edit, self.history, self.protect):
            tools.addWidget(btn)
        self.create.clicked.connect(lambda: self._edit("fresh"))
        self.copy.clicked.connect(lambda: self._edit("copy"))
        self.edit.clicked.connect(lambda: self._edit("edit"))
        self.history.clicked.connect(self._history)
        self.protect.clicked.connect(self._toggle_protection)
        layout.addWidget(_text("Switching changes the linked save folder only. Close the game first. "
                               "External cloud sync can replace local saves. Check its settings before playing."))
        self.status = _text("")
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.delete_profile = QPushButton("Delete profile…")
        self.delete_profile.clicked.connect(self._delete)
        actions.addWidget(self.delete_profile)
        actions.addStretch()
        self.close_btn = QPushButton("Done")
        self.close_btn.clicked.connect(self.accept)
        self.activate = QPushButton("Switch profile")
        self.activate.setStyleSheet(accent_button_style())
        self.activate.clicked.connect(self._switch)
        actions.addWidget(self.close_btn)
        actions.addWidget(self.activate)
        layout.addLayout(actions)
        self._reload()

    def _reload(self, select=None):
        self.list.clear()
        self.rows = save_profiles.profiles(self.gid)
        from launch import profile_shortcut
        import db
        game = db.get_game(self.gid)
        active_shortcut = bool(profile_shortcut.token_for(self.gid))
        self.shortcut.setChecked(active_shortcut)
        self.shortcut.setEnabled(bool(game and game["is_installed"] and game["launch_cmd"]))
        self.shortcut_note.setText(
            "Set up the launcher in Manage Install first. Direct shortcuts skip protection."
            if not self.shortcut.isEnabled() else
            "VaultPlay checks the profile before launch. Other shortcuts and cloud sync can still change files."
            if active_shortcut else "Direct shortcuts and cloud sync can change protected saves.")
        active = next(row for row in self.rows if row["active"])
        self.current.setText(f"Active profile   ·   {active['name']}")
        self.default.clear()
        self.default.addItem("Ask which profile to use", None)
        self.default.setVisible(len(self.rows) > 1)
        self.launch_label.setVisible(len(self.rows) > 1)
        self.default_help.setVisible(len(self.rows) > 1)
        for row in self.rows:
            self.list.addItem(_profile_label(row))
            if row["available"] and not row["manual"]:
                self.default.addItem("Always use " + row["name"], row["id"])
        key = next((row["id"] for row in self.rows if row["default"]), None)
        self.default.setCurrentIndex(max(0, self.default.findData(key)))
        self.list.setCurrentRow(next((i for i, row in enumerate(self.rows)
                                      if row["id"] == (select or active["id"])), 0))

    def _selected(self, i):
        if i < 0:
            return
        row = self.rows[i]
        self.notes.setPlainText(row["notes"] or "No notes yet.")
        self.folder.setText(str(row["path"]))
        self.activate.setEnabled(save_profiles.playable(row) and not row["active"])
        self.protect.setText("Unprotect…" if row["manual"] else "Keep locked…" if row["automatic"] else "Protect…")
        self.protect.setEnabled(row["available"])
        self.protect.setToolTip("Protected saves cannot be played, replaced or rolled back in VaultPlay. "
                                "Duplicate one to play a separate copy.")
        self.history.setEnabled(row["available"])
        self.copy.setEnabled(row["available"])
        reason = ("Switch to another profile first." if row["active"] else
                  "Choose Ask to remove automatic protection." if row["automatic"] or row["default"] else
                  "Remove protection first." if row["manual"] else
                  "Check the backup location." if not row["available"] else "")
        self.delete_profile.setEnabled(not reason and len(self.rows) > 1)
        self.delete_profile.setToolTip(reason or "Delete this profile and its save history.")

    def _delete(self):
        row = self.rows[self.list.currentRow()]
        message = (f"Permanently delete “{row['name']}”?\n\nThis removes its save files, notes "
                   f"and all dated backups from\n{row['path']}\n\nThis cannot be undone.")
        box = QMessageBox(QMessageBox.Icon.Warning, "Delete save profile", message,
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        if box.exec() == QMessageBox.StandardButton.Yes:
            self._run(lambda: save_profiles.delete(self.gid, row["id"], expected_name=row["name"],
                                                    expected_path=row["path"]))

    def _shortcut_changed(self, checked):
        from launch import profile_shortcut
        if not checked and QMessageBox.question(
                self, "Use a direct shortcut?",
                "The shortcut will skip profile selection and protection. Continue?",
                defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            self.shortcut.setChecked(True)
            return
        self._run(lambda: profile_shortcut.configure(self.gid, checked))

    def _change_default(self, index):
        key = self.default.itemData(index)
        self._run(lambda: save_profiles.set_default(self.gid, key),
                  self.rows[self.list.currentRow()]["id"])

    def _toggle_protection(self):
        row = self.rows[self.list.currentRow()]
        key = row["id"]
        lock = not row["manual"]
        if lock:
            message = (f"Protect “{row['name']}”? VaultPlay will back up changed progress and block "
                       "play, replacement and rollback. Duplicate it to play a copy.\n\n"
                       "Direct shortcuts and cloud sync can still change files. Use the VaultPlay "
                       "shortcut option in Save profiles to check protection before launching.")
            if self.default.currentData() == key:
                message += "\n\nThis will also clear the game's default profile."
        else:
            message = f"Remove protection from “{row['name']}”? Playing and restoring can change its saves."
            if row["automatic"]:
                message = "Remove the manual lock? Your current default will still protect this profile."
        if QMessageBox.question(self, "Save protection", message,
                                defaultButton=QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self._run(lambda: save_profiles.set_protected(self.gid, key, lock), key)

    def _edit(self, action):
        row = self.rows[self.list.currentRow()] if action != "fresh" else None
        editor = ProfileEditor(self, row, action == "copy",
                               keep_default=action != "edit" and bool(self.default.currentData()))
        if not editor.exec():
            return
        name = editor.name.text().strip()
        notes = editor.notes.toPlainText()
        if action == "edit":
            self._run(lambda: save_profiles.edit(self.gid, row["id"], name, notes), row["id"])
        else:
            origin = row["id"] if row else None
            self._run(lambda: save_profiles.create(self.gid, name, notes, copy_from=origin))

    def _switch(self):
        key = self.rows[self.list.currentRow()]["id"]
        self._run(lambda: save_profiles.switch(self.gid, key))

    def _run(self, operation, select=None):
        self.busy = True
        self.select = select
        self.setEnabled(False)
        self.status.setText("Verifying saves…")
        submit(operation, self._done)

    def _done(self, result, error):
        self.busy = False
        self.setEnabled(True)
        self.changed |= not bool(error)
        # Only creation returns a new profile ID. The launch preference is independent of the link.
        try:
            self._reload(self.select or result)
            message = "Profile created. " + CLOUD_TIP if result else "Saved."
            target = self.default.currentData()
            if target and not any(row["active"] and row["id"] == target for row in self.rows):
                name = next(row["name"] for row in self.rows if row["id"] == target)
                message += f" Play will switch to your default, “{name}”."
            self.status.setText(error or message)
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))
            for button in (self.create, self.edit, self.history, self.copy, self.activate, self.default,
                           self.protect, self.delete_profile):
                button.setEnabled(False)

    def _history(self):
        row = self.rows[self.list.currentRow()]
        SaveHistoryDialog(row["path"], self, profile=row, game_id=self.gid).exec()

    def reject(self):
        if not self.busy:
            super().reject()


class LaunchProfileDialog(QDialog):
    """Select a playable profile without touching the link until Play is confirmed."""
    def __init__(self, game, rows, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Choose a save profile")
        self.resize(500, 390)
        self.rows = rows
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        title = _text(game["title"] or game["display_name"] or game["folder_name"])
        title.setStyleSheet("font-size:20px; font-weight:700;")
        layout.addWidget(title)
        layout.addWidget(_text("Choose a save profile for this session."))
        self.list = QListWidget()
        self.list.setStyleSheet(review_list_style())
        layout.addWidget(self.list, 1)
        self.notes = QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setMaximumHeight(68)
        layout.addWidget(self.notes)
        self.remember = QCheckBox("Always use this profile for this game on this PC")
        layout.addWidget(self.remember)
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.play = QPushButton("Play")
        self.play.setDefault(True)
        self.play.setStyleSheet(accent_button_style())
        self.play.clicked.connect(self.accept)
        buttons.addWidget(self.play)
        layout.addLayout(buttons)
        selected = -1
        for i, row in enumerate(rows):
            self.list.addItem(_profile_label(row))
            if not save_profiles.playable(row):
                self.list.item(i).setFlags(Qt.ItemFlag.NoItemFlags)
            elif selected < 0 or row["active"]:
                selected = i
        self.list.currentRowChanged.connect(self._select)
        self.list.setCurrentRow(selected)
        self.list.setFocus()

    def _select(self, index):
        notes = self.rows[index]["notes"] if index >= 0 else ""
        self.notes.setPlainText(notes or "No notes yet.")
        self.play.setEnabled(index >= 0 and save_profiles.playable(self.rows[index]))


class _SwitchProgress(QDialog):
    """Wait for a verified backup without freezing the window or allowing a second launch."""
    def __init__(self, parent, game_id, key):
        super().__init__(parent)
        self.setWindowTitle("Save profiles")
        self.error = ""
        QVBoxLayout(self).addWidget(_text("Backing up progress and switching profiles…"))
        self.setMinimumWidth(360)
        submit(lambda: save_profiles.switch(game_id, key), self._done)

    def _done(self, result, error):
        self.error = error
        self.accept()

    def reject(self):
        # The switch cannot be cancelled between publishing the link and persisting it.
        pass


def prepare_launch(parent, game):
    """Return the selected ID, None for unmanaged saves, or False for cancellation."""
    gid = game["id"]
    rows, key = save_profiles.launch_choices(gid)
    if not rows:
        return None
    remember = False
    if key is None:
        chooser = LaunchProfileDialog(game, rows, parent)
        accepted = chooser.exec()
        index = chooser.list.currentRow()
        remember = chooser.remember.isChecked()
        chooser.deleteLater()
        if not accepted or index < 0 or not save_profiles.playable(rows[index]):
            return False
        key = rows[index]["id"]
    if next(row["id"] for row in rows if row["active"]) != key:
        progress = _SwitchProgress(parent, gid, key)
        progress.exec()
        progress.deleteLater()
        if progress.error:
            raise ValueError(progress.error)
        if parent._game_id == gid:
            parent.load_game(gid)
    save_profiles.check_launch(gid, key)
    if remember:
        save_profiles.set_default(gid, key)
    return key
