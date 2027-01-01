"""Shared path mapping review for Settings and first-time setup."""
from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QTableWidget,
    QComboBox, QLineEdit, QPushButton, QDialogButtonBox, QFileDialog,
    QHeaderView, QPlainTextEdit)
from storage import import_paths


class PathReview(QDialog):
    def __init__(self, parent, data, sections, mappings):
        super().__init__(parent)
        self.setWindowTitle("Remap imported directories")
        self.resize(850, 570)
        self.data, self.sections = data, sections
        self.suggestions = import_paths.suggestions(data)
        layout = QVBoxLayout(self)
        hint = QLabel("Choose an old mount or type any old folder. Select its new location. "
                      "Subfolders follow the most specific rule. Files are not moved. "
                      "Mount your game, prefix and save folders first.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Previous directory", "New directory", ""])
        for col in (0,1):
            self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table)
        buttons = QHBoxLayout()
        for title, action in (("Add mapping", lambda: self.add()), ("Remove row", self.remove),
                              ("Preview changes", self.preview)):
            button = QPushButton(title)
            button.clicked.connect(action)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        layout.addWidget(self.report)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Apply)
        box.rejected.connect(self.reject)
        self.apply = box.button(QDialogButtonBox.StandardButton.Apply)
        self.apply.clicked.connect(self.accept)
        layout.addWidget(box)
        for old, new in mappings or [("", "")]:
            self.add(old, new)
        self.invalidate()

    def invalidate(self):
        self.report.setPlainText("Preview changes to enable Apply. You can still cancel before importing.")
        self.apply.setEnabled(False)

    def remove(self):
        self.table.removeRow(self.table.currentRow())
        self.invalidate()

    def add(self, old="", new=""):
        row = self.table.rowCount()
        self.table.insertRow(row)
        source = QComboBox()
        source.setEditable(True)
        source.addItems(self.suggestions)
        source.setEditText(old)
        target = QLineEdit(new)
        browse = QPushButton("Browse…")
        def choose():
            path = QFileDialog.getExistingDirectory(self, "New location", target.text())
            if path:
                target.setText(path)
        browse.clicked.connect(choose)
        for col, widget in enumerate((source,target,browse)):
            self.table.setCellWidget(row,col,widget)
        source.currentTextChanged.connect(self.invalidate)
        target.textChanged.connect(self.invalidate)
        self.invalidate()

    def preview(self):
        mappings = [(self.table.cellWidget(i,0).currentText(), self.table.cellWidget(i,1).text())
                    for i in range(self.table.rowCount())]
        try:
            _, changes, rebuild, _ = import_paths.plan(self.data, self.sections, mappings)
        except Exception as exc:
            self.report.setPlainText(str(exc))
            return
        self.mappings = [(a,b) for a,b in mappings if a and b and a!=b]
        self.report.setPlainText(f"{len(changes)} path changes · {len(rebuild)} affected games\n" +
            "\n".join(f"{field}    {old} → {new}" for field,old,new in changes))
        self.apply.setEnabled(True)
