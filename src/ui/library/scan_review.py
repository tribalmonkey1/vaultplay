"""Select additions and explicitly ignore individual games on this computer."""
import json
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QTreeWidget, QTreeWidgetItem, QCheckBox,
                             QDialogButtonBox, QLabel)
import db
from library import scanner


def review(parent, result):
    dialog = QDialog(parent)
    dialog.resize(860, 520)
    dialog.setWindowTitle("Review targeted scan")
    layout = QVBoxLayout(dialog)
    layout.addWidget(QLabel("Tick games to scan. Unticked entries are skipped once. Ignore hides them on this PC."))
    existing = QCheckBox(f"Show existing games ({len(result['existing'])})")
    existing.setChecked(not result["new"])
    layout.addWidget(existing)
    tree = QTreeWidget()
    tree.setHeaderLabels(["Category / game", "Folder or file", "Largest file", "Direct size", "Ignore"])
    layout.addWidget(tree)
    groups, rows = {}, {}
    checked, off = Qt.CheckState.Checked, Qt.CheckState.Unchecked
    for section in ("new", "existing"):
        for key in result[section]:
            category, name = key
            group = (section, category)
            if group not in groups:
                top = QTreeWidgetItem(tree, [category + " · " + section])
                top.setFlags(top.flags() | Qt.ItemFlag.ItemIsAutoTristate | Qt.ItemFlag.ItemIsUserCheckable)
                top.setExpanded(True)
                groups[group] = top
            file, size = result.get("details", {}).get(key, ("", 0))
            item = QTreeWidgetItem(groups[group], [scanner.folder_display_name(name), name, file,
                                                   scanner.format_size(size) if size else ""])
            item.setCheckState(0, checked)
            item.setCheckState(4, off)
            rows[key] = item
    def toggle(show):
        for (section, _), group in groups.items():
            if section == "existing":
                group.setHidden(not show)
    existing.toggled.connect(toggle)
    toggle(existing.isChecked())
    tree.setColumnWidth(0, 230)
    tree.setColumnWidth(1, 220)
    tree.setColumnWidth(2, 180)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
    buttons.addButton("Scan selected", QDialogButtonBox.ButtonRole.AcceptRole)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    if not dialog.exec():
        return set()
    visible = {key: item for key, item in rows.items() if not item.parent().isHidden()}
    ignored = [key for key, item in visible.items() if item.checkState(4) == checked]
    if ignored:
        previous = json.loads(db.get_setting("scan_ignored", "[]"))
        db.set_setting("scan_ignored", json.dumps(previous + ignored))
    return {key for key, item in visible.items() if item.checkState(0) == checked and key not in ignored}

def clean_titles(parent):
    from ui.library.library_tools import Review
    dialog = Review(parent, "Clean unmatched titles",
        "Select the updated display names to use. Game folders and store matches stay unchanged.",
        ["Current", "Proposed", "Folder"])
    edits = {}
    for game in db.get_games_missing_metadata():
        title = scanner.folder_display_name(game["folder_name"])
        if title and title != game["display_name"]:
            edits[game["id"]] = (title, game["display_name"])
            dialog.add([game["display_name"], title, game["folder_name"]], game["id"])
    if not edits:
        dialog.hint.setText("No unmatched titles need cleanup.")

    def apply():
        with db.get_connection() as conn:
            for gid in dialog.ids():
                title, old = edits[gid]
                conn.execute("""UPDATE games SET display_name=? WHERE id=? AND display_name IS ?
                    AND NOT EXISTS (SELECT 1 FROM metadata WHERE game_id=games.id AND
                    (user_edited=1 OR title IS NOT NULL OR steam_app_id IS NOT NULL))""", (title,gid,old))
        dialog.accept()
        parent.window()._load_library(reset_scroll=False)
    dialog.button("Apply selected", apply)
    dialog.exec()
