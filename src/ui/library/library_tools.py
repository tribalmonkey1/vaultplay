"""Review local library operations without modifying any source game files."""
from pathlib import Path
import re

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
                             QTreeWidget, QTreeWidgetItem, QMessageBox, QComboBox,
                             QLineEdit, QPlainTextEdit, QApplication)

from library import archive_checks
import db
from library import library_tools
from library import scanner
from ui.background import submit
from core.utils import config_dir


class Review(QDialog):
    def __init__(self, parent, title, hint, headers):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(870, 490)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 22, 22, 22)
        layout.setSpacing(12)
        self.hint = QLabel(hint)
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(headers)
        self.tree.setAlternatingRowColors(True)
        self.tree.setColumnWidth(0, 260)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        layout.addWidget(self.tree)
        self.buttons = QHBoxLayout()
        layout.addLayout(self.buttons)
        self.buttons.addStretch()
        self.close_btn = self.button("Close", self.reject)

    def button(self, text, fn):
        button = QPushButton(text)
        button.clicked.connect(fn)
        self.buttons.insertWidget(0, button)
        return button

    def add(self, values, gid, parent=None):
        item = QTreeWidgetItem(parent or self.tree, [str(x or "") for x in values])
        item.setData(0, Qt.ItemDataRole.UserRole, gid)
        for i, value in enumerate(values):
            item.setToolTip(i, str(value or ""))
        return item

    def ids(self):
        return list(dict.fromkeys(gid for item in self.tree.selectedItems()
                                  if (gid := item.data(0, Qt.ItemDataRole.UserRole))))


def review(parent, kind):
    window = parent.window()
    if kind == "duplicates":
        dialog = Review(parent, "Possible duplicates",
            "Compare platform, version and path before deciding. Matching names and sizes do not prove identical files.",
            ["Game", "Platform", "Version", "Size", "Path"])
        for reason, games in library_tools.duplicates():
            group = dialog.add([reason], None)
            group.setFirstColumnSpanned(True)
            for game in games:
                dialog.add([game["title"], game["platform"], game["version"],
                            scanner.format_size(game["size_bytes"] or 0), game["nas_path"]], game["id"], group)
        dialog.tree.expandAll()

        def remove():
            ids = dialog.ids()
            if ids and QMessageBox.question(dialog, "Remove selected entries?",
                    f"Move {len(ids)} entries to Recently Removed? All files will stay on disk.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Yes:
                library_tools.remove(ids)
                window._load_library()
                dialog.accept()
        dialog.button("Move to Recently Removed", remove)
    elif kind == "removed":
        dialog = Review(parent, "Recently Removed",
            "Restore library entries including playtime, tags, installs and tracker settings. Their files stay in place.",
            ["Game", "Category", "Removed", "Path"])
        for row in library_tools.removed():
            dialog.add([row["title"], row["category"], row["removed"], row["nas_path"]], row["id"])
        dialog.tree.setColumnWidth(2, 165)

        def undo(purge):
            ids = dialog.ids()
            if not ids:
                return
            if purge and QMessageBox.question(dialog, "Permanently delete library data?",
                    f"Delete {len(ids)} records including playtime, tags and install settings? "
                    "This cannot be undone. Game files and save profiles stay on disk.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
                return
            library_tools.undo(ids, purge=purge)
            window._load_library()
            for item in dialog.tree.selectedItems():
                dialog.tree.takeTopLevelItem(dialog.tree.indexOfTopLevelItem(item))
        dialog.button("Forget permanently…", lambda: undo(True))
        dialog.button("Undo removal", lambda: undo(False))
    else:
        dialog = Review(parent, "Interrupted installations",
            "Check the destination for finished files. Locate an existing game or restart installation after closing any remaining installer. Dismiss keeps all files.",
            ["Game", "Last stage", "Destination", "Temporary folder"])
        for row in library_tools.interrupted():
            dialog.add([row["title"], row["stage"], row["destination"], row["temp"]], row["game_id"])

        def dismiss():
            for gid in dialog.ids():
                library_tools.dismiss(gid)
            dialog.accept()
        dialog.button("Dismiss", dismiss)

    def open_game(action=None):
        ids = dialog.ids()
        if len(ids) == 1 and db.get_game(ids[0]):
            dialog.accept()
            window._show_game_detail(ids[0])
            if action:
                getattr(window.detail_view, action)()
    if kind != "removed":
        dialog.button("Open game", lambda: open_game())
        dialog.tree.itemDoubleClicked.connect(lambda *_: open_game())
    if kind == "recovery":
        dialog.button("Retry…", lambda: open_game("_on_install_clicked"))
        dialog.button("Locate game…", lambda: open_game("_on_locate_clicked"))
    if not dialog.tree.topLevelItemCount():
        dialog.hint.setText("No entries to review.")
    dialog.exec()
    dialog.deleteLater()


class VerifyDialog(Review):
    def __init__(self, parent, ids):
        super().__init__(parent, "Verify archives",
            "Checks archive contents without extracting them. Unchanged files reuse the most recent result.",
            ["Game", "Result"])
        self.items = {}
        for gid in ids:
            self.items[gid] = self.add([str(gid), "Waiting"], gid)
        self.again = self.button("Force retest", lambda: self.start(ids, True))
        self.stop = self.button("Stop after current", self.cancel)
        self.start(ids, False)

    def start(self, ids, force):
        self.force = force
        self.pending = iter(ids)
        self.again.setEnabled(False)
        self.stop.setEnabled(True)
        self.busy = True
        self.advance()

    def cancel(self):
        self.pending = iter(())
        self.stop.setEnabled(False)
        self.hint.setText("Stopping after the current archive…")

    def reject(self):
        if self.busy:
            self.cancel()
        else:
            super().reject()

    def advance(self):
        gid = next(self.pending, None)
        if gid is None:
            self.busy = False
            self.again.setEnabled(True)
            self.stop.setEnabled(False)
            self.hint.setText("Finished. Force retest reads all selected archives again.")
            return
        self.current = self.items[gid]
        self.current.setText(1, "Checking…")
        self.tree.scrollToItem(self.current)

        def verify():
            game = db.get_game(gid)
            title = game["title"] or game["display_name"] if game else str(gid)
            try:
                return title, archive_checks.check(gid, run=True, force=self.force)
            except OSError as exc:
                return title, f"Unavailable · {exc}"
        submit(verify, self.done_one)

    def done_one(self, result, error):
        if result:
            self.current.setText(0, result[0])
        self.current.setText(1, error or result[1])
        self.advance()


def verify_games(parent, ids):
    dialog = VerifyDialog(parent, list(ids))
    dialog.exec()
    dialog.deleteLater()


def redact(text):
    text = re.sub(r"(?i)(https?://)[^/\s@]+@", r"\1[hidden]@", text)
    text = re.sub(r"(?i)(https?://[^\s?]+)\?[^\s]+", r"\1?[hidden]", text)
    text = re.sub(r"(?i)((?:bearer|authorization|api[_ -]?key|token|secret|password)[\s:=]+)[^\n]+",
                  r"\1[hidden]", text)
    return text.replace(str(Path.home()), "~")


class LogViewer(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("VaultPlay logs")
        self.resize(970, 580)
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self.file = QComboBox()
        self.level = QComboBox()
        self.level.addItems(["All levels", "Warnings and errors", "Errors"])
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter by game, subsystem or text…")
        for widget in (self.file, self.level, self.search):
            bar.addWidget(widget)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(self.text)
        layout.addWidget(QLabel("Latest 512 KiB · Common secrets are masked. Review before sharing."))
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.lines = []
        for label, fn in (("Refresh", self.reload), ("Copy filtered", self.copy),
                          ("Export…", self.export), ("Open log folder", self.folder), ("Close", self.reject)):
            button = QPushButton(label)
            button.clicked.connect(fn)
            actions.addWidget(button)
        self.file.currentIndexChanged.connect(self.read)
        self.search.textChanged.connect(self.filter)
        self.level.currentIndexChanged.connect(self.filter)
        self.reload()

    def reload(self):
        root = Path(config_dir())
        last = self.file.currentText()
        self.file.blockSignals(True)
        self.file.clear()
        paths = [root / "vaultplay.log", root / "crash.log", *sorted(root.glob("vaultplay.log.[123]")),
                 *sorted((root / "game_logs").glob("*.log"))]
        for path in paths:
            if path.is_file() and not path.is_symlink():
                self.file.addItem(path.name, str(path))
        self.file.setCurrentIndex(max(0, self.file.findText(last)))
        self.file.blockSignals(False)
        self.read()

    def read(self):
        try:
            with Path(self.file.currentData() or "").open("rb") as f:
                f.seek(max(0, f.seek(0, 2) - 524288))
                self.lines = redact(f.read(524288).decode(errors="replace")).splitlines()
        except OSError:
            self.lines = ["No log available."]
        self.filter()

    def filter(self):
        term = self.search.text().casefold()
        level = self.level.currentIndex()
        self.text.setPlainText("\n".join(line for line in self.lines if term in line.casefold()
            and (not level or "[ERROR]" in line or "[CRITICAL]" in line or
                 (level == 1 and "[WARNING]" in line))))
        self.text.verticalScrollBar().setValue(self.text.verticalScrollBar().maximum())

    def copy(self):
        QApplication.clipboard().setText(self.text.toPlainText())

    def export(self):
        from PyQt6.QtWidgets import QFileDialog
        path, _ = QFileDialog.getSaveFileName(self, "Save filtered log", "vaultplay-report.txt")
        if path:
            try:
                Path(path).write_text(self.text.toPlainText(), encoding="utf-8")
            except OSError as exc:
                QMessageBox.warning(self, "Export failed", str(exc))

    def folder(self):
        path = self.file.currentData()
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).parent)))
