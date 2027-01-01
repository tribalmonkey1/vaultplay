"""Optional media sharing for computers with the same mounted game library."""
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QMessageBox, QRadioButton

import db
from storage import shared_library as catalog
from ui.background import submit
from ui.settings.widgets import PathEdit, SettingsRow, ActionButton
from ui.widgets import SettingsToggle
from ui.style import COLORS


class DatabaseChoice(QWidget):
    """The configured path is the single source of truth, including on upgrades."""
    changed = pyqtSignal()

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        current = db.get_setting(catalog.SETTING, "")
        options = QWidget()
        options.setStyleSheet(f"""
            QWidget {{background:transparent;}}
            QRadioButton {{color:{COLORS['text']}; spacing:8px; font-size:13px;}}
            QRadioButton::indicator {{width:12px; height:12px; border-radius:7px;
                                     border:1px solid {COLORS['text_muted']};}}
            QRadioButton::indicator:checked {{background:{COLORS['accent']};
                                              border-color:{COLORS['accent']};}}
            QRadioButton:checked {{color:{COLORS['accent']};}}
        """)
        buttons = QVBoxLayout(options)
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(10)
        self.local = QRadioButton("Fully local")
        self.network = QRadioButton("Shared on network")
        buttons.addWidget(self.local)
        buttons.addWidget(self.network)
        (self.network if current else self.local).setChecked(True)
        self.row = SettingsRow("Library database", "Choose where to store game information.")
        self.row.add_control(options)
        layout.addWidget(self.row)
        self.path_row = SettingsRow("Shared folder", "Choose the same writable, mounted folder on each PC.")
        self.folder = PathEdit(current, "Select an existing folder")
        self.path_row.add_control(self.folder)
        layout.addWidget(self.path_row)
        self.network.toggled.connect(self._update)
        self.folder.changed.connect(lambda: self.changed.emit())
        self._update()

    def shared(self):
        return self.network.isChecked()

    def path(self):
        return self.folder.text.strip() if self.shared() else ""

    def _update(self):
        self.path_row.setVisible(self.shared())
        if self.shared():
            message = ("Share game details, media, ProtonDB reports, dependencies and tracker results. "
                       "Each feed is checked once every 24 hours across PCs. Custom art, installs and "
                       "save profiles stay separate.")
        elif db.get_setting(catalog.SETTING, ""):
            message = ("Copy shared game details, images and reports back to this PC. Keep the share "
                       "mounted until the transfer finishes. Other PCs keep their copies.")
        else:
            message = ("Store game details, artwork and lookup results on this PC. "
                       "Your games can still be on a network drive.")
        self.row.desc_label.setText(message)
        self.changed.emit()


class SharedLibrarySection(QWidget):
    synced = pyqtSignal()

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.database = DatabaseChoice()
        layout.addWidget(self.database)
        self.video_row = SettingsRow("Cache direct trailers",
                          "On first play, save supported MP4 and WebM trailers up to 512 MiB on the share. "
                          "Playback waits for the download. YouTube and adaptive trailers stream normally.")
        toggle = SettingsToggle(db.get_setting("shared_library_videos", "false") == "true")
        toggle.changed.connect(lambda on: db.set_setting("shared_library_videos", "true" if on else "false"))
        self.video_row.add_control(toggle)
        layout.addWidget(self.video_row)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        self.sync = ActionButton("Connect and sync")
        self.free = ActionButton("Free local copies…")
        buttons.addWidget(self.sync)
        buttons.addWidget(self.free)
        self.review = ActionButton("Review matches…")
        self.review.clicked.connect(self._review)
        self._reviews = []
        buttons.addWidget(self.review)
        buttons.addStretch()
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setStyleSheet(f"color:{COLORS['text_muted']};")
        layout.addWidget(self.status)
        self.sync.clicked.connect(self._sync)
        self.free.clicked.connect(self._free)
        self.database.changed.connect(self._buttons)
        self._buttons()

    def _buttons(self):
        value = self.database.path()
        current = db.get_setting(catalog.SETTING, "")
        shared = self.database.shared()
        self.video_row.setVisible(shared)
        self.free.setVisible(shared and bool(current) and current == value)
        self.review.setVisible(bool(self._reviews) and current == value and shared)
        self.sync.setEnabled(bool(value) if shared else bool(current))
        if shared:
            self.sync.setText("Sync now" if current and current == value else "Connect and sync")
        else:
            self.sync.setText("Switch to fully local" if current else "Using local database")
        active = f"Active database · {current}" if current else "Active database · Fully local"
        if shared != bool(current) or value != current:
            active += "   ·   Change pending"
        self.status.setText(active)

    def _sync(self):
        path = self.database.path()
        shared = self.database.shared()

        def run():
            if not shared:
                return catalog.make_local()
            if path != db.get_setting(catalog.SETTING, ""):
                catalog.connect(path)
            return catalog.sync(seed=True)

        self.setEnabled(False)
        self.status.setText("Syncing games, reports, tracker results and media…" if shared else
                            "Copying shared records and images to this PC…")
        submit(run, self._done)

    def _review(self):
        if not self._reviews:
            return
        conflict = self._reviews[0]
        box = QMessageBox(self)
        box.setWindowTitle("Review shared game match")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(f"{conflict['folder']}\n\nThis PC · {conflict['local']}\n"
                    f"Shared · {conflict['shared']}\n\nChoose which public record to keep. "
                    "Publishing changes the shared match for other computers.")
        local = box.addButton("Publish this PC’s match", QMessageBox.ButtonRole.ActionRole)
        shared = box.addButton("Use shared match", QMessageBox.ButtonRole.ActionRole)
        if len(self._reviews) > 1:
            later = box.addButton("Review later", QMessageBox.ButtonRole.ActionRole)
        else:
            later = None
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel)
        box.exec()
        if later is not None and box.clickedButton() is later:
            self._reviews.append(self._reviews.pop(0))
            self.status.setText("Next match to review · " + self._reviews[0]["folder"])
            return
        if box.clickedButton() not in (local, shared):
            return
        choice = "local" if box.clickedButton() is local else "shared"
        self.setEnabled(False)

        def done(result, error):
            self.setEnabled(True)
            self._reviews.pop(0)
            self._buttons()
            self.status.setText(error or f"Match {result}. Remaining matches to review · {len(self._reviews)}")
            self.synced.emit()

        submit(lambda: catalog.resolve_conflict(conflict, choice), done)

    def _free(self):
        if QMessageBox.question(self, "Free local copies",
                "Remove matching cached images and trailer previews from this PC after comparing their "
                "contents with the share? Offline artwork may be unavailable until downloaded again.",
                defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.setEnabled(False)
        self.status.setText("Checking local copies against the shared library…")
        submit(catalog.free_local_copies, self._done)

    def _done(self, result, error):
        self.setEnabled(True)
        if isinstance(result, dict):
            self._reviews = result.get("reviews", [])
        elif isinstance(result, int):
            self._reviews = []
        self.database._update()
        if error:
            self.status.setText(error + " " + self.status.text())
        elif isinstance(result, int):
            self.status.setText(f"Fully local · {result} game records copied. Shared files are unchanged.")
            self.synced.emit()
        elif isinstance(result, tuple):
            self.status.setText(f"Removed {result[0]} matching local files · {result[1]/1048576:.1f} MiB freed")
        else:
            self.status.setText(f"Imported {result['imported']} · Published {result['published']} · "
                                f"Already synced {result['current']} · Copied {result['copies']} media files · "
                                f"Conflicts {result['conflicts']} · Errors {result['errors']}")
            self.synced.emit()
