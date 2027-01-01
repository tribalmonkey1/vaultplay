"""ui.settings.categories — Settings page methods (split from settings_view.py, code unchanged)."""


from ui.widgets import scope_transparent
from core.utils import safe_get as _safe_get
import logging

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QComboBox, QScrollArea
)
from PyQt6.QtGui import QFont

import db
from storage import dbsafety
from emulation import platforms
from ui.style import COLORS

log = logging.getLogger(__name__)

from ui.settings.widgets import (ActionButton, SectionHeader, SettingsRow)

class CategoriesPageMixin:
    """Methods for this Settings page; mixed into SettingsView."""

    # ── Categories ───────────────────────────────────────────────────────────

    def _build_categories_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Categories")

        desc = QLabel(
            "Each subfolder inside your NAS Games path becomes a category filter "
            "in the sidebar. You can rename categories for display purposes, "
            "blacklist them to hide them from the library and skip them during scanning, "
            "and set which platform each one is for. PC categories use Wine/Proton; "
            "every other platform is treated as an emulated console."
        )
        desc.setFont(QFont("DM Sans", 11))
        desc.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 12px;")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        layout.addWidget(SectionHeader("Category List"))

        self.cat_list_container = QWidget()
        scope_transparent(self.cat_list_container)
        self.cat_list_layout = QVBoxLayout(self.cat_list_container)
        self.cat_list_layout.setContentsMargins(0, 0, 0, 0)
        self.cat_list_layout.setSpacing(6)
        layout.addWidget(self.cat_list_container)

        self._refresh_category_list()

        layout.addSpacing(16)
        purge_row = SettingsRow(
            "Remove Blacklisted Entries",
            "Deletes library entries that belong to blacklisted categories "
            "(left over from scans before they were blacklisted). Installed "
            "entries are kept. A database backup is taken first.")
        purge_btn = ActionButton("Remove Now", danger=True)
        purge_btn.clicked.connect(self._purge_blacklisted_now)
        purge_row.add_control(purge_btn)
        layout.addWidget(purge_row)

        layout.addWidget(QLabel(""))  # spacer
        note = QLabel("Rescan your library after making changes here.")
        note.setFont(QFont("DM Sans", 10))
        note.setStyleSheet(f"color: {COLORS['text_muted']};")
        layout.addWidget(note)

        layout.addStretch()
        return scroll

    def _refresh_category_list(self):
        while self.cat_list_layout.count():
            item = self.cat_list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        cats = db.get_all_categories()
        if not cats:
            empty = QLabel("No categories found yet. Run a scan first.")
            empty.setFont(QFont("DM Sans", 11))
            empty.setStyleSheet(f"color: {COLORS['text_muted']};")
            self.cat_list_layout.addWidget(empty)
            return

        active = [c for c in cats if not c["blacklisted"]]
        blisted = [c for c in cats if c["blacklisted"]]

        if active:
            lbl = QLabel("ACTIVE")
            lbl.setFont(QFont("DM Mono", 8))
            lbl.setStyleSheet(f"color: {COLORS['text_muted']}; letter-spacing: 2px; padding: 4px 0 2px 0;")
            self.cat_list_layout.addWidget(lbl)
            for cat in active:
                self.cat_list_layout.addWidget(self._make_category_row(cat))

        if blisted:
            lbl2 = QLabel("BLACKLISTED — skipped during scan, hidden from sidebar")
            lbl2.setFont(QFont("DM Mono", 8))
            lbl2.setStyleSheet(f"color: {COLORS['danger']}; letter-spacing: 1px; padding: 8px 0 2px 0;")
            self.cat_list_layout.addWidget(lbl2)
            for cat in blisted:
                self.cat_list_layout.addWidget(self._make_category_row(cat))

    def _make_category_row(self, cat) -> QWidget:
        is_blacklisted = bool(cat["blacklisted"])
        folder = cat["folder_name"]
        display = cat["display_name"]

        row = QWidget()
        row.setStyleSheet(f"""
            QWidget {{
                background: {'rgba(248,113,113,0.06)' if is_blacklisted else COLORS['surface2']};
                border: 1px solid {'rgba(248,113,113,0.3)' if is_blacklisted else COLORS['border']};
                border-radius: 8px;
            }}
        """)
        row_l = QHBoxLayout(row)
        row_l.setContentsMargins(12, 8, 8, 8)
        row_l.setSpacing(8)

        # Folder name (fixed)
        folder_lbl = QLabel(folder)
        folder_lbl.setFont(QFont("DM Mono", 9))
        folder_lbl.setFixedWidth(140)
        folder_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']}; background: transparent; border: none;")
        row_l.addWidget(folder_lbl)

        # Editable display name
        name_edit = QLineEdit(display)
        name_edit.setFont(QFont("DM Sans", 11))
        name_edit.setStyleSheet(f"color: {COLORS['text']}; min-width: 160px;")
        name_edit.setPlaceholderText("Display name…")
        name_edit.editingFinished.connect(
            lambda f=folder, e=name_edit, d=display:
                self._on_rename_category(f, e.text().strip() or f, d)
        )
        row_l.addWidget(name_edit, 1)

        # Platform (PC or a console). The current value is set BEFORE the
        # signal is connected, so building the row never writes anything.
        plat_combo = QComboBox()
        plat_combo.setFont(QFont("DM Sans", 10))
        plat_combo.setFixedWidth(120)
        plat_combo.setToolTip("Which platform this category is for")
        for pid, plabel in platforms.PLATFORMS:
            plat_combo.addItem(plabel, pid)
        current_platform = _safe_get(cat, "platform_type", platforms.PC)
        plat_combo.setCurrentIndex(max(0, plat_combo.findData(current_platform)))
        plat_combo.currentIndexChanged.connect(
            lambda _, f=folder, c=plat_combo: self._on_platform_changed(f, c.currentData())
        )
        row_l.addWidget(plat_combo)

        # Blacklist toggle button
        bl_btn = QPushButton("🚫 Blacklisted" if is_blacklisted else "Blacklist")
        bl_btn.setFont(QFont("DM Sans", 10))
        bl_btn.setCheckable(False)
        if is_blacklisted:
            bl_btn.setStyleSheet(f"""
                QPushButton {{
                    background: rgba(248,113,113,0.15);
                    border: 1px solid rgba(248,113,113,0.4);
                    border-radius: 6px; color: {COLORS['danger']};
                    padding: 4px 10px;
                }}
                QPushButton:hover {{
                    background: rgba(248,113,113,0.08);
                }}
            """)
        else:
            bl_btn.setStyleSheet(f"""
                QPushButton {{
                    background: {COLORS['surface3']};
                    border: 1px solid {COLORS['border']};
                    border-radius: 6px; color: {COLORS['text_muted']};
                    padding: 4px 10px;
                }}
                QPushButton:hover {{
                    color: {COLORS['danger']};
                    border-color: rgba(248,113,113,0.4);
                }}
            """)
        bl_btn.clicked.connect(
            lambda _, f=folder, bl=is_blacklisted: self._toggle_blacklist(f, not bl)
        )
        row_l.addWidget(bl_btn)

        return row

    def _on_rename_category(self, folder: str, new_name: str, old_display: str):
        """editingFinished fires on every focus loss, changed or not — only
        write when the display name was actually edited."""
        if new_name == (old_display or folder):
            return
        db.rename_category(folder, new_name)

    def _on_platform_changed(self, folder: str, platform: str):
        """currentIndexChanged only fires on a real change (the initial value is
        set before it's connected), so this writes only when the user picks
        something different. No list rebuild - the combo is already correct."""
        if not platform:
            return
        db.set_category_platform(folder, platform)
        self.reload_requested.emit()
        self._start_reclassify(folder)

    def _toggle_blacklist(self, folder_name: str, blacklist: bool):
        if not blacklist:
            db.set_category_blacklisted(folder_name, False)
            self._refresh_category_list()
            self.reload_requested.emit()
            return

        counts = db.count_games_in_category(folder_name)
        purgeable, installed = counts["purgeable"], counts["installed"]

        if purgeable or installed:
            from PyQt6.QtWidgets import QMessageBox
            msg = QMessageBox(self)
            msg.setWindowTitle("Blacklist Category")
            msg.setText(f"Blacklist '{folder_name}'?")
            info = (f"{purgeable} entr{'y' if purgeable == 1 else 'ies'} in this "
                    "category will be removed from your library. A database "
                    "backup is taken first.")
            if installed:
                info += (f"\n\n{installed} installed entr"
                         f"{'y' if installed == 1 else 'ies'} will be kept — "
                         "uninstall them normally if you want them gone.")
            msg.setInformativeText(info)
            msg.setStandardButtons(
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
            msg.setDefaultButton(QMessageBox.StandardButton.Cancel)
            msg.setStyleSheet(
                f"QMessageBox {{ background: {COLORS['surface']}; "
                f"color: {COLORS['text']}; }}")
            if msg.exec() != QMessageBox.StandardButton.Yes:
                return

        db.set_category_blacklisted(folder_name, True)
        if purgeable:
            dbsafety.backup_now("before_purge")
            removed = db.purge_blacklisted_games(folder_name)
            log.info("Blacklisted '%s' — purged %d entries", folder_name, removed)

        self._refresh_category_list()
        # Tell main window to reload library display
        self.reload_requested.emit()

    def _purge_blacklisted_now(self):
        """Catch-up for entries left over from scans before a category was
        blacklisted."""
        from PyQt6.QtWidgets import QMessageBox
        counts = db.count_blacklisted_games()
        if not counts["purgeable"]:
            QMessageBox.information(self, "Remove Blacklisted Entries",
                                    "Nothing to remove.")
            return
        info = f"{counts['purgeable']} entries will be removed from your library."
        if counts["installed"]:
            info += f"\n{counts['installed']} installed entries will be kept."
        info += "\nA database backup is taken first."
        reply = QMessageBox.question(
            self, "Remove Blacklisted Entries", info,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if reply != QMessageBox.StandardButton.Yes:
            return
        dbsafety.backup_now("before_purge")
        removed = db.purge_blacklisted_games()
        QMessageBox.information(self, "Remove Blacklisted Entries",
                                f"Removed {removed} entries.")
        self.reload_requested.emit()
