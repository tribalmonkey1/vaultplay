"""A preview and the saved dynamic collection share the same query."""
from PyQt6.QtWidgets import (QDialog, QFormLayout, QLineEdit, QListWidget, QLabel,
                             QPushButton, QDialogButtonBox, QVBoxLayout, QMessageBox)
from ui.widgets import NoScrollComboBox
import db
from ui.style import accent_button_style, review_list_style


class SmartCollectionDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Smart Collection")
        self.resize(540, 650)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Games join or leave automatically when they match all selected rules."))
        form = QFormLayout()
        layout.addLayout(form)
        self.name = QLineEdit()
        self.name.setPlaceholderText("Collection name")
        form.addRow("Name", self.name)
        games = db.get_games_for_library()
        self.inputs = {}
        for key, label, items in (
            ("category", "Category", [(x, x) for x in sorted({g["category"] for g in games if g["category"]})]),
            ("installed", "Installation", [("Installed", 1), ("Not installed", 0)]),
            ("played", "Playtime", [("Played", 1), ("Never played", 0)]),
            ("status", "Completion", [(x.replace("_", " ").title(), x) for x in
                                      sorted({g["completion_status"] for g in games})]),
            ("tier", "ProtonDB", [(tier.title(), tier) for tier in ("platinum","gold","silver","bronze","borked")]),
            ("linux", "Native Linux", [("Yes", "Yes"), ("No", "No")]),
            ("favorite", "Favorites", [("Favorites only", 1), ("Exclude favorites", 0)]),
        ):
            combo = NoScrollComboBox()
            combo.addItem("Any", None)
            for text, value in items:
                combo.addItem(text, value)
            form.addRow(label, combo)
            self.inputs[key] = combo
            combo.currentIndexChanged.connect(self._preview)
        self.terms = {}
        self.search_fields = []
        for key, label in (("all_tags", "All tags"), ("any_tags", "Any tags"),
                           ("exclude_tags", "Exclude tags"), ("search", "Search")):
            entry = QLineEdit()
            if key != "search":
                entry.setPlaceholderText("Comma-separated tag names")
            self.terms[key] = entry
            form.addRow(label, entry)
            entry.textChanged.connect(self._preview)
        self.scope = QLabel("Search includes titles.")
        self.scope.setWordWrap(True)
        form.addRow(self.scope)
        if hasattr(parent, "get_filter_state"):
            copy = QPushButton("Use current library filters")
            copy.clicked.connect(self._copy_filters)
            form.addRow(copy)
        self.summary = QLabel()
        self.results = QListWidget()
        self.results.setStyleSheet(review_list_style())
        layout.addWidget(self.summary)
        layout.addWidget(self.results)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.create = QPushButton("Create collection")
        self.create.setStyleSheet(accent_button_style())
        buttons.addButton(self.create, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self._create)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.name.textChanged.connect(self._valid)
        self._preview()

    def _copy_filters(self):
        state = self.parent().get_filter_state()
        rules = {"status": state.completion, "category": state.category}
        if state.sidebar_key in ("installed", "uninstalled"):
            rules["installed"] = int(state.sidebar_key == "installed")
        if state.sidebar_key == "favorites":
            rules["favorite"] = 1
        for key, combo in self.inputs.items():
            combo.setCurrentIndex(max(0, combo.findData(rules.get(key))))
        self.terms["all_tags"].setText(", ".join(t["name"] for t in db.get_all_tags() if t["id"] in state.tags))
        from db.settings import enabled_search_fields
        self.search_fields = enabled_search_fields()
        self.scope.setText("Search includes " + ", ".join(["titles", *self.search_fields]) + ".")
        self.terms["search"].setText(state.search or "")
        self._preview()

    def _valid(self):
        self.create.setEnabled(bool(self.rules and self.name.text().strip()))

    def _preview(self):
        self.rules = {k: c.currentData() for k, c in self.inputs.items() if c.currentData() is not None}
        for key, entry in self.terms.items():
            value = entry.text().strip()
            if value:
                self.rules[key] = value if key == "search" else list(dict.fromkeys(
                    x.strip().casefold() for x in value.split(",") if x.strip()))
        if self.rules.get("search") and self.search_fields:
            self.rules["search_fields"] = self.search_fields
        games = db.preview_collection(self.rules)
        self.summary.setText(f"Review matches   ·   {len(games)} games")
        self.results.clear()
        self.results.addItems([f"{g['title']}    ·    {g['category']}" for g in games])
        self._valid()

    def _create(self):
        try:
            self.collection_id = db.create_smart_collection(self.name.text(), self.rules)
        except Exception as exc:
            QMessageBox.warning(self, "Could not create collection", str(exc))
            return
        self.accept()
