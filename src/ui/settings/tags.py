"""ui.settings.tags — Settings page methods (split from settings_view.py, code unchanged)."""


from ui.widgets import scope_transparent
import logging

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QScrollArea
)
from PyQt6.QtGui import QFont

import db
from ui.style import COLORS

log = logging.getLogger(__name__)

from ui.settings.widgets import (SectionHeader)

class TagsPageMixin:
    """Methods for this Settings page; mixed into SettingsView."""

    # ── Tags ─────────────────────────────────────────────────────────────────

    def _build_tags_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Tags")

        desc = QLabel(
            "Personal tags stay visible on this PC. You can still search for tags hidden from the sidebar."
        )
        desc.setFont(QFont("DM Sans", 11))
        desc.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 12px;")
        desc.setWordWrap(True)
        layout.addWidget(desc)
        from ui.widgets import SettingsToggle
        layout.addWidget(SectionHeader("Sidebar filters"))
        for key, label, default in (("tags_popular", "Most used first", "false"),
                                    ("tags_keywords", "Show rare IGDB keywords", "false"),
                                    ("tags_community", "Show Steam community tags", "true"),
                                    ("tags_rawg", "Show RAWG tags", "true")):
            control = SettingsToggle(db.get_setting(key, default) == "true")
            control.changed.connect(lambda enabled, k=key: self._sidebar_tags(k, enabled))
            self._make_setting_row(layout, key, label, "", control)


        layout.addWidget(SectionHeader("Active Tags"))

        self.tags_active_container = QWidget()
        scope_transparent(self.tags_active_container)
        self.tags_active_layout = QVBoxLayout(self.tags_active_container)
        self.tags_active_layout.setContentsMargins(0, 0, 0, 0)
        self.tags_active_layout.setSpacing(6)
        layout.addWidget(self.tags_active_container)

        layout.addSpacing(20)
        layout.addWidget(SectionHeader("Suppressed Tags"))

        suppressed_note = QLabel(
            "Deleted tags stay listed here so they can be brought back. "
            "Reinstating a tag does not retroactively re-add it to any "
            "game — it just allows it to be created again (manually, or "
            "via IGDB auto-import) going forward."
        )
        suppressed_note.setFont(QFont("DM Sans", 10))
        suppressed_note.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 6px;")
        suppressed_note.setWordWrap(True)
        layout.addWidget(suppressed_note)

        self.tags_suppressed_container = QWidget()
        scope_transparent(self.tags_suppressed_container)
        self.tags_suppressed_layout = QVBoxLayout(self.tags_suppressed_container)
        self.tags_suppressed_layout.setContentsMargins(0, 0, 0, 0)
        self.tags_suppressed_layout.setSpacing(6)
        layout.addWidget(self.tags_suppressed_container)

        self._refresh_tags_list()

        layout.addStretch()
        return scroll

    def _sidebar_tags(self, key, enabled):
        self._save(key, "true" if enabled else "false")
        if hasattr(self.window(), "sidebar"):
            self.window().sidebar.update_tags(db.get_all_tags())

    def _refresh_tags_list(self):
        # Active tags
        while self.tags_active_layout.count():
            item = self.tags_active_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        active = db.get_all_tags()
        if not active:
            empty = QLabel("Add tags on a game page or fetch metadata to see tags here.")
            empty.setFont(QFont("DM Sans", 11))
            empty.setStyleSheet(f"color: {COLORS['text_muted']};")
            empty.setWordWrap(True)
            self.tags_active_layout.addWidget(empty)
        else:
            for tag in active:
                self.tags_active_layout.addWidget(self._make_active_tag_row(tag))

        # Suppressed tags
        while self.tags_suppressed_layout.count():
            item = self.tags_suppressed_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        suppressed = db.get_suppressed_tags()
        if not suppressed:
            empty2 = QLabel("No suppressed tags.")
            empty2.setFont(QFont("DM Sans", 11))
            empty2.setStyleSheet(f"color: {COLORS['text_muted']};")
            self.tags_suppressed_layout.addWidget(empty2)
        else:
            for tag in suppressed:
                self.tags_suppressed_layout.addWidget(self._make_suppressed_tag_row(tag))

    def _make_active_tag_row(self, tag) -> QWidget:
        row = QWidget()
        row.setStyleSheet(f"""
            QWidget {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
            }}
        """)
        row_l = QHBoxLayout(row)
        row_l.setContentsMargins(12, 8, 8, 8)
        row_l.setSpacing(8)

        name_edit = QLineEdit(tag["name"])
        name_edit.setFont(QFont("DM Sans", 11))
        name_edit.setStyleSheet(f"color: {COLORS['text']}; min-width: 160px;")
        name_edit.editingFinished.connect(
            lambda tid=tag["id"], e=name_edit, old=tag["name"]:
                self._on_rename_tag(tid, e.text().strip(), old)
        )
        row_l.addWidget(name_edit, 1)

        count = tag["usage_count"] or 0
        count_lbl = QLabel(f"{count} game{'s' if count != 1 else ''}")
        count_lbl.setFont(QFont("DM Mono", 9))
        count_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']}; background: transparent; border: none;")
        row_l.addWidget(count_lbl)

        delete_btn = QPushButton("✕ Delete")
        delete_btn.setFont(QFont("DM Sans", 10))
        delete_btn.setStyleSheet(f"""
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
        delete_btn.clicked.connect(
            lambda _, tid=tag["id"], name=tag["name"], n=count: self._on_delete_tag(tid, name, n)
        )
        row_l.addWidget(delete_btn)

        return row

    def _make_suppressed_tag_row(self, tag) -> QWidget:
        row = QWidget()
        row.setStyleSheet(f"""
            QWidget {{
                background: rgba(107,114,128,0.06);
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
            }}
        """)
        row_l = QHBoxLayout(row)
        row_l.setContentsMargins(12, 8, 8, 8)
        row_l.setSpacing(8)

        name_lbl = QLabel(tag["name"])
        name_lbl.setFont(QFont("DM Sans", 11))
        name_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']}; background: transparent; border: none;")
        row_l.addWidget(name_lbl, 1)

        reinstate_btn = QPushButton("↺  Reinstate")
        reinstate_btn.setFont(QFont("DM Sans", 10))
        reinstate_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['surface3']};
                border: 1px solid {COLORS['border']};
                border-radius: 6px; color: {COLORS['text_dim']};
                padding: 4px 10px;
            }}
            QPushButton:hover {{
                color: {COLORS['accent']};
                border-color: rgba(232,199,106,0.4);
            }}
        """)
        reinstate_btn.clicked.connect(
            lambda _, tid=tag["id"]: self._on_reinstate_tag(tid)
        )
        row_l.addWidget(reinstate_btn)

        return row

    def _on_rename_tag(self, tag_id: int, new_name: str, old_name: str = None):
        # editingFinished fires on every focus loss, even with no edit — and
        # this handler rebuilds the whole tag list, which destroys the very
        # widget being navigated (and kicked the controller focus out).
        if old_name is not None and new_name == old_name:
            return
        if not new_name:
            self._refresh_tags_list()   # revert the blanked edit back to its old name
            return
        db.rename_tag(tag_id, new_name)
        self._refresh_tags_list()
        self.reload_requested.emit()

    def _on_delete_tag(self, tag_id: int, name: str, usage_count: int):
        from PyQt6.QtWidgets import QMessageBox
        msg = QMessageBox(self)
        msg.setWindowTitle("Delete Tag")
        msg.setText(f"Delete tag '{name}'?")
        if usage_count:
            msg.setInformativeText(
                f"This will remove it from {usage_count} game"
                f"{'s' if usage_count != 1 else ''}. It also won't be "
                "auto-imported again from IGDB genres until you reinstate "
                "it below. This cannot be undone.")
        else:
            msg.setInformativeText(
                "This tag isn't attached to any game currently. It won't "
                "be auto-imported again from IGDB genres until reinstated.")
        msg.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        msg.setDefaultButton(QMessageBox.StandardButton.Cancel)
        msg.setStyleSheet(
            f"QMessageBox {{ background: {COLORS['surface']}; "
            f"color: {COLORS['text']}; }}")
        if msg.exec() != QMessageBox.StandardButton.Yes:
            return
        db.delete_tag(tag_id)
        self._refresh_tags_list()
        self.reload_requested.emit()

    def _on_reinstate_tag(self, tag_id: int):
        db.reinstate_tag(tag_id)
        self._refresh_tags_list()
