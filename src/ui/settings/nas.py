"""ui.settings.nas — Settings page methods (split from settings_view.py, code unchanged)."""


from ui.widgets import SettingsToggle
import logging
from pathlib import Path

from PyQt6.QtWidgets import (
    QLabel, QPushButton, QLineEdit, QScrollArea
)
from PyQt6.QtGui import QFont

import db
from ui.style import COLORS

log = logging.getLogger(__name__)

from ui.settings.widgets import (ActionButton, InstallPathList, PathEdit, SectionHeader, SettingsRow)

class NasPathsPageMixin:
    """Methods for this Settings page; mixed into SettingsView."""

    # ── NAS Connection ────────────────────────────────────────────────────────

    def _build_nas_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("NAS Connection")

        layout.addWidget(SectionHeader("Connection"))

        # NAS path with Apply button and confirmation label
        nas_current = db.get_setting("nas_path", "")
        self.nas_path_edit = QLineEdit(nas_current)
        self.nas_path_edit.setFont(QFont("DM Mono", 10))
        self.nas_path_edit.setStyleSheet(f"color: {COLORS['accent2']}; min-width: 240px;")
        self.nas_path_edit.setPlaceholderText("/mnt/Games")
        nas_edit = self.nas_path_edit  # local alias for closures below

        nas_apply_btn = QPushButton("Apply")
        nas_apply_btn.setFont(QFont("DM Sans", 11, QFont.Weight.Medium))
        nas_apply_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['accent']};
                border: none; border-radius: 6px;
                color: #000; padding: 6px 16px; font-weight: 600;
            }}
            QPushButton:hover {{ background: #f0d47a; }}
        """)

        nas_confirm = QLabel("")
        nas_confirm.setFont(QFont("DM Sans", 10))
        nas_confirm.setStyleSheet("color: #4ade80; background: transparent;")

        def _apply_nas_path():
            import os
            v = nas_edit.text().strip()
            if not v:
                nas_confirm.setText("⚠ Path is empty — not saved")
                nas_confirm.setStyleSheet(f"color: {COLORS['danger']}; background: transparent;")
                return
            if v == "/":
                nas_confirm.setText("⚠ Cannot use root (/) as NAS path")
                nas_confirm.setStyleSheet(f"color: {COLORS['danger']}; background: transparent;")
                return
            # Test connection immediately
            if os.path.exists(v) and os.path.isdir(v):
                nas_confirm.setText(f"✓ Connected: {v}")
                nas_confirm.setStyleSheet("color: #4ade80; background: transparent;")
            else:
                nas_confirm.setText(f"⚠ Path not found: {v} — saved anyway")
                nas_confirm.setStyleSheet(f"color: {COLORS['accent']}; background: transparent;")
            old_path = db.get_setting("nas_path", "")
            self._save("nas_path", v)
            if v != old_path:
                self.nas_path_changed.emit(v)

        nas_apply_btn.clicked.connect(_apply_nas_path)

        nas_row = SettingsRow("NAS Games Path",
            "Choose a mounted folder. Applying a new path starts a library scan.")
        nas_row.add_control(nas_edit)
        nas_row.add_control(nas_apply_btn)
        layout.addWidget(nas_row)
        layout.addWidget(nas_confirm)

        status_row = SettingsRow("Connection test", "Check whether VaultPlay can read the folder above.")
        self.nas_status_label = QLabel("Not tested")
        self.nas_status_label.setFont(QFont("DM Mono", 10))
        self.nas_status_label.setStyleSheet(f"color: {COLORS['text_muted']};")
        test_btn = ActionButton("Test Connection")
        test_btn.clicked.connect(lambda: self._test_nas_connection(nas_edit.text()))
        status_row.add_control(self.nas_status_label)
        status_row.add_control(test_btn)
        layout.addWidget(status_row)

        # NOTE: the NAS path is applied ONLY by the Apply button (or Enter in
        # the field, below). It used to also apply on editingFinished, which
        # Qt fires whenever the field merely LOSES FOCUS — even with the text
        # unchanged — so just tabbing/controller-navigating past this field
        # re-emitted nas_path_changed and triggered a library rescan. That
        # was the root cause of the library being wiped.
        nas_edit.returnPressed.connect(_apply_nas_path)

        from ui.settings.shared_library_section import SharedLibrarySection
        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Database and media"))
        self.shared_library = SharedLibrarySection()
        self.shared_library.synced.connect(lambda: self.nas_path_changed.emit("__reload__"))
        layout.addWidget(self.shared_library)
        layout.addStretch()
        return scroll

    def _test_nas_connection(self, path: str):
        import os
        if not path:
            self.nas_status_label.setText("No path configured")
            self.nas_status_label.setStyleSheet(f"color: {COLORS['text_muted']};")
            return
        ok = os.path.exists(path) and os.path.isdir(path)
        if ok:
            try:
                entries = len([e for e in os.scandir(path)])
                self.nas_status_label.setText(f"● Connected · {entries} entries")
                self.nas_status_label.setStyleSheet(f"color: {COLORS['installed']};")
            except Exception as e:
                self.nas_status_label.setText(f"Error: {e}")
                self.nas_status_label.setStyleSheet(f"color: {COLORS['danger']};")
        else:
            self.nas_status_label.setText("○ Not reachable")
            self.nas_status_label.setStyleSheet(f"color: {COLORS['danger']};")

    # ── Paths ─────────────────────────────────────────────────────────────────

    def _build_paths_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Paths")

        layout.addWidget(SectionHeader("Game Install Paths"))

        path_desc = QLabel(
            "These paths appear as options in the install dialog when installing "
            "portable games. Add as many as you like (e.g. different drives or "
            "partitions). The first path is the default."
        )
        path_desc.setFont(QFont("DM Sans", 11))
        path_desc.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        path_desc.setWordWrap(True)
        layout.addWidget(path_desc)

        # The path list widget
        self.path_list_widget = InstallPathList()
        self.path_list_widget.paths_changed.connect(
            lambda paths: db.set_install_paths(paths)
        )
        self.path_list_widget.paths_changed.connect(lambda _: self.window()._discover_installs())
        layout.addWidget(self.path_list_widget)
        review = QPushButton("Add Installed…")
        review.clicked.connect(lambda: self.window().review_installs())
        layout.addWidget(review)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Other Paths"))

        for key, label, desc in [
            ("tmp_path", "Temp / Extraction Path",
             "Where archives are extracted before install. Cleaned up automatically if enabled."),
        ]:
            pe = PathEdit(db.get_setting(key, ""), label)
            pe.changed.connect(lambda v, k=key: self._save(k, v))
            self._make_setting_row(layout, key, label, desc, pe)

        cleanup_toggle = SettingsToggle(
            db.get_setting("auto_cleanup_tmp", "true") == "true")
        cleanup_toggle.changed.connect(
            lambda v: self._save("auto_cleanup_tmp", "true" if v else "false"))
        self._make_setting_row(layout, "auto_cleanup_tmp",
                               "Auto-cleanup Temp Files",
                               "Delete extracted archives after a successful install",
                               cleanup_toggle)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Save Backup"))

        save_explain = QLabel(
            "After the first play session, VaultPlay can move saves to your backup folder "
            "and link them back into the Wine prefix. Removing the prefix then leaves the saves intact."
        )
        save_explain.setFont(QFont("DM Sans", 11))
        save_explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        save_explain.setWordWrap(True)
        layout.addWidget(save_explain)

        save_toggle = SettingsToggle(
            db.get_setting("save_backup_enabled", "false") == "true")
        save_toggle.changed.connect(
            lambda v: self._save("save_backup_enabled", "true" if v else "false"))
        self._make_setting_row(layout, "save_backup_enabled",
                               "Enable Save Backup",
                               "Detect and back up save files after each play session",
                               save_toggle)

        save_root_edit = PathEdit(
            db.get_setting("save_backup_root",
                          str(Path.home() / "Documents" / "Game Saves")),
            "Save Backup Location")
        save_root_edit.changed.connect(lambda v: self._save("save_backup_root", v))
        self._make_setting_row(layout, "save_backup_root",
                               "Save Backup Location",
                               "Where backed-up saves are stored, organized as "
                               "PC/Saves, including hidden profile and history folders. "
                               "This is separate from the shared game catalog.",
                               save_root_edit)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Wishlist"))

        wishlist_path_edit = PathEdit(
            db.get_setting("wishlist_path", ""), "Wishlist Location")
        wishlist_path_edit.changed.connect(lambda v: self._save("wishlist_path", v))
        self._make_setting_row(layout, "wishlist_path",
                               "Wishlist Location",
                               "Choose the same folder on each PC to share the wishlist and its cover art.",
                               wishlist_path_edit)

        # When a game on the NAS looks like a wishlist item — any combination
        for key, title, desc in (
            ("wishlist_match_popup", "Wishlist Match: Pop-up",
             "Ask right away, with the NAS game and the wishlist item side by side."),
            ("wishlist_match_banner", "Wishlist Match: Wishlist Banner",
             "Show a banner on the Wishlist page until you decide."),
            ("wishlist_match_bell", "Wishlist Match: Notification",
             "Add a notification to the bell."),
        ):
            tg = SettingsToggle(db.get_setting(key, "true") == "true")
            tg.changed.connect(lambda v, k=key: self._save(k, "true" if v else "false"))
            self._make_setting_row(layout, key, title, desc, tg)

        layout.addStretch()
        return scroll
