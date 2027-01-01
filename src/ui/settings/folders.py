"""ui.settings.folders — Settings page methods (split from settings_view.py, code unchanged)."""


from ui.widgets import scope_transparent
import logging
from pathlib import Path

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QScrollArea, QFileDialog, QApplication
)
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont

import db
from emulation import platforms
from ui.style import COLORS

log = logging.getLogger(__name__)

from ui.settings.widgets import (ActionButton, SectionHeader, _ReclassifyWorker)

class GamesFoldersPageMixin:
    """Methods for this Settings page; mixed into SettingsView."""

    # -- Games Folders -----------------------------------------------------------

    def _build_games_folders_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Games Folders")

        desc = QLabel(
            "Where each category's games are scanned from. By default that is "
            "the category's own folder under the NAS Games Path - and for "
            "Switch, its \"titles\" subfolder (the layout a NUT server needs) "
            "when that folder exists. If you ever restructure, type or browse "
            "to the new folder here: an absolute path, or one relative to the "
            "category folder. Leave a field empty to use the default. "
            "Changes apply on the next scan."
        )
        desc.setFont(QFont("DM Sans", 11))
        desc.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 12px;")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        bar = QHBoxLayout()
        bar.setSpacing(12)
        self.gf_check_btn = ActionButton("Check folders")
        self.gf_check_btn.setToolTip("Look at the disk and show whether each folder exists")
        self.gf_check_btn.clicked.connect(self._gf_check_all)
        bar.addWidget(self.gf_check_btn)
        self.gf_rescan_btn = ActionButton("Rescan now")
        self.gf_rescan_btn.clicked.connect(self._gf_rescan)
        bar.addWidget(self.gf_rescan_btn)
        self.gf_msg_lbl = QLabel("")
        self.gf_msg_lbl.setFont(QFont("DM Sans", 10))
        self.gf_msg_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.gf_msg_lbl.setWordWrap(True)
        bar.addWidget(self.gf_msg_lbl, 1)
        layout.addLayout(bar)

        layout.addWidget(SectionHeader("Categories"))

        self.gf_list_container = QWidget()
        scope_transparent(self.gf_list_container)
        self.gf_list_layout = QVBoxLayout(self.gf_list_container)
        self.gf_list_layout.setContentsMargins(0, 0, 0, 0)
        self.gf_list_layout.setSpacing(10)
        layout.addWidget(self.gf_list_container)

        self._gf_cards = []
        self._refresh_games_folders()

        layout.addStretch()
        return scroll

    def _refresh_games_folders(self):
        from library import games_roots
        while self.gf_list_layout.count():
            item = self.gf_list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._gf_cards = []
        try:
            cats = games_roots.list_categories()
        except Exception as e:
            log.warning("Games Folders: could not read categories: %s", e)
            cats = []
        if not cats:
            empty = QLabel("No categories yet. Set the NAS Games Path and run a scan first.")
            empty.setFont(QFont("DM Sans", 11))
            empty.setStyleSheet(f"color: {COLORS['text_muted']};")
            self.gf_list_layout.addWidget(empty)
            return
        nas = db.get_setting("nas_path", "")
        for cat in cats:
            self.gf_list_layout.addWidget(self._make_games_folder_card(cat, nas))

    def _make_games_folder_card(self, cat: dict, nas: str) -> QWidget:
        import os
        from library import games_roots
        folder = cat["folder_name"]
        pid = cat["platform_type"]
        state = {"saved": cat["games_path"]}

        card = QWidget()
        card.setObjectName("gfCard")
        card.setStyleSheet(f"""
            QWidget#gfCard {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
            }}
        """)
        v = QVBoxLayout(card)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(8)

        def _plain(lbl, color, size=9, mono=True):
            lbl.setFont(QFont("DM Mono" if mono else "DM Sans", size))
            lbl.setStyleSheet(f"color: {color}; background: transparent; border: none;")
            return lbl

        head = QHBoxLayout()
        head.setSpacing(10)
        title_text = cat["display_name"] + ("  (blacklisted)" if cat["blacklisted"] else "")
        title = QLabel(title_text)
        title.setFont(QFont("DM Sans", 12, QFont.Weight.Medium))
        title.setStyleSheet(f"color: {COLORS['text']}; background: transparent; border: none;")
        head.addWidget(title)
        head.addStretch()
        head.addWidget(_plain(QLabel(platforms.platform_label(pid)), COLORS["text_muted"]))
        v.addLayout(head)

        row = QHBoxLayout()
        row.setSpacing(6)
        edit = QLineEdit(state["saved"])
        edit.setFont(QFont("DM Mono", 10))
        edit.setStyleSheet(f"color: {COLORS['accent2']};")
        edit.setPlaceholderText("Default")
        row.addWidget(edit, 1)
        browse = QPushButton("…")
        browse.setFixedSize(30, 30)
        browse.setFont(QFont("DM Sans", 12))
        browse.setToolTip("Browse…")
        row.addWidget(browse)
        reset = ActionButton("Use default")
        row.addWidget(reset)
        v.addLayout(row)

        status = _plain(QLabel(""), COLORS["text_muted"], size=9)
        status.setWordWrap(True)
        v.addWidget(status)

        def _show_default():
            status.setText("Default: " + games_roots.default_hint(nas, folder, pid))
            status.setStyleSheet(
                f"color: {COLORS['text_muted']}; background: transparent; border: none;")

        def _show_custom():
            status.setText("Scanning: " + state["saved"])
            status.setStyleSheet(
                f"color: {COLORS['text_muted']}; background: transparent; border: none;")

        (_show_custom if state["saved"] else _show_default)()

        def _commit():
            # editingFinished fires on every focus loss; write only on a real change.
            text = edit.text().strip()
            if text == state["saved"]:
                return
            games_roots.set_games_path(folder, text)
            state["saved"] = text
            (_show_custom if text else _show_default)()
            self.gf_msg_lbl.setText("Saved. Rescan for it to take effect.")

        def _browse():
            cur = os.path.expanduser(edit.text().strip() or nas or "")
            start = cur if cur and os.path.isdir(cur) else str(Path.home())
            picked = QFileDialog.getExistingDirectory(
                self, f"Games folder for {cat['display_name']}", start)
            if picked:
                edit.setText(picked)
                _commit()

        def _reset():
            edit.setText("")
            _commit()

        edit.editingFinished.connect(_commit)
        browse.clicked.connect(_browse)
        reset.clicked.connect(_reset)

        self._gf_cards.append({
            "folder": folder, "pid": pid, "status": status,
            "saved": lambda s=state: s["saved"],
        })
        return card

    def _gf_check_all(self):
        from library import games_roots
        nas = db.get_setting("nas_path", "")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            for c in getattr(self, "_gf_cards", []):
                text, ok = games_roots.check_text(nas, c["folder"], c["pid"], c["saved"]())
                c["status"].setText(text)
                c["status"].setStyleSheet(
                    f"color: {'#4ade80' if ok else COLORS['danger']}; "
                    "background: transparent; border: none;")
        finally:
            QApplication.restoreOverrideCursor()

    def _gf_rescan(self):
        nas = db.get_setting("nas_path", "")
        if nas and nas.strip() not in ("", "/"):
            self.rescan_requested.emit(nas)
            self.gf_msg_lbl.setText("Scan started…")
        else:
            self.gf_msg_lbl.setText("Set the NAS Games Path first (NAS Connection).")

    # -- Re-classify a category's games after its platform changes -------------

    def _start_reclassify(self, folder: str):
        """Games already scanned into this category keep their old install type
        until the next scan - re-classify them now, off the UI thread."""
        from PyQt6.QtWidgets import QApplication
        workers = getattr(self, "_reclass_workers", None)
        if workers is None:
            workers = self._reclass_workers = []
        w = _ReclassifyWorker(folder, self)
        w.done.connect(self._on_reclassify_done)

        def _cleanup(w=w):
            if w in self._reclass_workers:
                self._reclass_workers.remove(w)
            w.deleteLater()
        w.finished.connect(_cleanup)
        app = QApplication.instance()
        if app is not None:
            # Never let the app exit with this thread still running.
            app.aboutToQuit.connect(
                lambda w=w: (w.requestInterruption(), w.wait(3000)))
        workers.append(w)
        w.start()

    def _on_reclassify_done(self, folder: str, count: int):
        self.reload_requested.emit()
