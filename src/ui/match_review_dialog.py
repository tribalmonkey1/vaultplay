"""
ui.match_review_dialog — "Find Mismatched Games" (Settings → Scan → Metadata).

Scores every game's current metadata title against its cleaned folder name
(gamematch.title_match_score, the same scoring the metadata search uses) and
lists the poor matches, worst first, with a tick box each. "Refresh Selected"
re-matches the ticked games from their folder names via the library's bulk
Refresh Metadata.

Games whose metadata was saved from Edit Metadata (a hand edit — the title
may differ from the folder on purpose) are listed but start unticked.
"""

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView,
)

import db
import gamematch
from scanner import clean_folder_name
from ui.style import COLORS, accent_button_style


def find_mismatches() -> list:
    """[(row, score)] for games whose title fits their folder name poorly,
    worst first."""
    out = []
    for r in db.get_match_review_rows():
        name = clean_folder_name(r["folder_name"])
        if not name:
            continue
        score = gamematch.title_match_score(name, r["title"])
        if score < gamematch.MATCH_THRESHOLD:
            out.append((r, score))
    out.sort(key=lambda x: (x[1], x[0]["folder_name"].lower()))
    return out


class MatchReviewDialog(QDialog):
    refresh_requested = pyqtSignal(list)    # game ids to re-match

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Find Mismatched Games")
        self.resize(860, 560)
        self.setStyleSheet(f"QDialog {{ background: {COLORS['bg']}; }}"
                           f"QLabel {{ color: {COLORS['text']}; }}")
        rows = find_mismatches()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)

        intro = QLabel(
            f"{len(rows)} game{'s' if len(rows) != 1 else ''} whose title doesn't fit "
            "the folder name well. Ticked games are searched again from their folder "
            "name and get the best match — or, if nothing fits, their old match is "
            "cleared. Games you edited in Edit Metadata start unticked."
            if rows else "Every game's title fits its folder name — nothing to fix.")
        intro.setWordWrap(True)
        intro.setFont(QFont("DM Sans", 11))
        intro.setStyleSheet(f"color: {COLORS['text_muted']};")
        lay.addWidget(intro)

        self.table = QTableWidget(len(rows), 3)
        self.table.setHorizontalHeaderLabels(["Folder", "Current title", "Category"])
        self.table.verticalHeader().hide()
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setStyleSheet(f"""
            QTableWidget {{ background: {COLORS['surface']}; color: {COLORS['text']};
                            border: 1px solid {COLORS['border']}; border-radius: 6px;
                            gridline-color: {COLORS['border']}; }}
            QHeaderView::section {{ background: {COLORS['surface2']}; color: {COLORS['text_muted']};
                                    border: none; padding: 6px; }}
            QTableWidget::indicator {{ width: 14px; height: 14px; border-radius: 3px;
                                       border: 1px solid {COLORS['text_muted']};
                                       background: {COLORS['surface2']}; }}
            QTableWidget::indicator:checked {{ background: {COLORS['accent']};
                                               border-color: {COLORS['accent']}; }}
        """)
        self._ids = []
        for i, (r, score) in enumerate(rows):
            self._ids.append(r["id"])
            folder = QTableWidgetItem(r["folder_name"])
            folder.setFlags(folder.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            folder.setCheckState(Qt.CheckState.Unchecked if r["user_edited"]
                                 else Qt.CheckState.Checked)
            folder.setToolTip(f"Searches for: {clean_folder_name(r['folder_name'])}")
            title = QTableWidgetItem(r["title"] + ("   ✎ edited" if r["user_edited"] else ""))
            title.setToolTip(f"Match score {score:.2f}")
            self.table.setItem(i, 0, folder)
            self.table.setItem(i, 1, title)
            self.table.setItem(i, 2, QTableWidgetItem(r["category"] or ""))
        self.table.itemChanged.connect(self._update_count)
        lay.addWidget(self.table, 1)

        foot = QHBoxLayout()
        all_btn = QPushButton("Tick All")
        all_btn.clicked.connect(lambda: self._set_all(True))
        none_btn = QPushButton("Untick All")
        none_btn.clicked.connect(lambda: self._set_all(False))
        foot.addWidget(all_btn)
        foot.addWidget(none_btn)
        foot.addStretch()
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.reject)
        foot.addWidget(close_btn)
        self.go_btn = QPushButton()
        self.go_btn.setStyleSheet(accent_button_style())
        self.go_btn.clicked.connect(self._on_go)
        foot.addWidget(self.go_btn)
        lay.addLayout(foot)
        self._update_count()

    def selected_ids(self) -> list:
        return [gid for i, gid in enumerate(self._ids)
                if self.table.item(i, 0).checkState() == Qt.CheckState.Checked]

    def _set_all(self, on: bool):
        state = Qt.CheckState.Checked if on else Qt.CheckState.Unchecked
        self.table.blockSignals(True)
        for i in range(self.table.rowCount()):
            self.table.item(i, 0).setCheckState(state)
        self.table.blockSignals(False)
        self._update_count()

    def _update_count(self, *_):
        n = len(self.selected_ids())
        self.go_btn.setText(f"Refresh Selected ({n})")
        self.go_btn.setEnabled(n > 0)

    def _on_go(self):
        ids = self.selected_ids()
        if ids:
            self.refresh_requested.emit(ids)
            self.accept()
