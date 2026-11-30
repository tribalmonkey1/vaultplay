"""ui.settings_p_appearance — Settings page methods (split from settings_view.py, code unchanged)."""


from ui.widgets import SettingsToggle, scope_transparent
import logging

from PyQt6.QtWidgets import (
    QWidget, QHBoxLayout, QLabel, QPushButton, QLineEdit,
    QComboBox, QScrollArea
)
from PyQt6.QtGui import QFont

import db
from ui.style import COLORS

log = logging.getLogger(__name__)

from ui.settings_widgets import (SectionHeader, SettingsRow)

class AppearancePageMixin:
    """Methods for this Settings page; mixed into SettingsView."""

    # ── Appearance    # ── Appearance ────────────────────────────────────────────────────────────

    def _build_appearance_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Appearance")
        layout.addWidget(SectionHeader("Theme"))

        theme_combo = QComboBox()
        for label, val in [("Dark", "dark"), ("Light (coming soon)", "light")]:
            theme_combo.addItem(label, val)
        self._make_setting_row(layout, "theme", "Color Theme",
                               "App color scheme", theme_combo)

        # Accent swatches
        accent_row = SettingsRow("Accent Color", "Primary highlight color")
        swatches_widget = QWidget()
        scope_transparent(swatches_widget, border=True)
        sw_layout = QHBoxLayout(swatches_widget)
        sw_layout.setContentsMargins(0, 0, 0, 0)
        sw_layout.setSpacing(8)

        current_accent = db.get_setting("accent_color", "#e8c76a")
        for color in ["#e8c76a", "#5b8dee", "#e85b8d", "#5be89c", "#e8795b", "#b55be8"]:
            swatch = QPushButton()
            swatch.setFixedSize(24, 24)
            selected_style = "border: 2px solid white; transform: scale(1.1);" if color == current_accent else ""
            swatch.setStyleSheet(f"""
                QPushButton {{
                    background: {color};
                    border-radius: 12px;
                    border: 2px solid {'white' if color == current_accent else 'transparent'};
                }}
                QPushButton:hover {{ border: 2px solid rgba(255,255,255,0.6); }}
            """)
            swatch.clicked.connect(lambda _, c=color: self._pick_accent(c))
            sw_layout.addWidget(swatch)
            self._widgets[f"swatch_{color}"] = swatch

        accent_row.add_control(swatches_widget)
        layout.addWidget(accent_row)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Library"))

        size_combo = QComboBox()
        for label, val in [("Small", "small"), ("Medium", "medium"), ("Large", "large")]:
            size_combo.addItem(label, val)
        idx = size_combo.findData(db.get_setting("tile_size", "medium"))
        size_combo.setCurrentIndex(max(0, idx))
        size_combo.currentIndexChanged.connect(
            lambda: self._save("tile_size", size_combo.currentData())
        )
        self._make_setting_row(layout, "tile_size", "Tile Size",
                               "How large game tiles appear in the library grid",
                               size_combo)

        filesize_toggle = SettingsToggle(db.get_setting("show_filesize_on_tile", "false") == "true")
        filesize_toggle.changed.connect(lambda v: self._save("show_filesize_on_tile", "true" if v else "false"))
        self._make_setting_row(layout, "show_filesize_on_tile",
                               "Show File Size on Tile",
                               "Display NAS archive size below title on each tile",
                               filesize_toggle)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Search Scope"))

        search_scope_note = QLabel(
            "The library search box always matches the title. Optionally "
            "include these fields too — matching any enabled field shows the game."
        )
        search_scope_note.setFont(QFont("DM Sans", 11))
        search_scope_note.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 4px;")
        search_scope_note.setWordWrap(True)
        layout.addWidget(search_scope_note)

        title_always_row = SettingsRow("Search Title", "Always searched — cannot be disabled")
        title_always_lbl = QLabel("✓ Always On")
        title_always_lbl.setFont(QFont("DM Sans", 10, QFont.Weight.Medium))
        title_always_lbl.setStyleSheet("color: #4ade80; background: transparent;")
        title_always_row.add_control(title_always_lbl)
        layout.addWidget(title_always_row)

        dev_search_toggle = SettingsToggle(
            db.get_setting("search_scope_developer", "true") == "true")
        dev_search_toggle.changed.connect(
            lambda v: self._save("search_scope_developer", "true" if v else "false"))
        self._make_setting_row(layout, "search_scope_developer",
                               "Search Developer",
                               "Include the developer field when matching search terms",
                               dev_search_toggle)

        pub_search_toggle = SettingsToggle(
            db.get_setting("search_scope_publisher", "true") == "true")
        pub_search_toggle.changed.connect(
            lambda v: self._save("search_scope_publisher", "true" if v else "false"))
        self._make_setting_row(layout, "search_scope_publisher",
                               "Search Publisher",
                               "Include the publisher field when matching search terms",
                               pub_search_toggle)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Selection"))

        selection_note = QLabel(
            "Controls how you enter multi-select mode on the library grid, "
            "for acting on several games at once (favorite, hide, add to "
            "collection, set completion status, refresh metadata)."
        )
        selection_note.setFont(QFont("DM Sans", 11))
        selection_note.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 4px;")
        selection_note.setWordWrap(True)
        layout.addWidget(selection_note)

        method_combo = QComboBox()
        for label, val in [("Long Press", "long_press"),
                            ("Modifier Key", "modifier"),
                            ("Both", "both")]:
            method_combo.addItem(label, val)
        idx = method_combo.findData(db.get_setting("selection_method", "both"))
        method_combo.setCurrentIndex(max(0, idx))
        self._make_setting_row(layout, "selection_method",
                               "Selection Method",
                               "How to enter multi-select mode on a game tile",
                               method_combo)

        long_press_ms_edit = QLineEdit(db.get_setting("selection_long_press_ms", "500"))
        long_press_ms_edit.setFont(QFont("DM Mono", 10))
        long_press_ms_edit.setFixedWidth(80)
        long_press_ms_edit.setStyleSheet(f"color: {COLORS['accent2']};")
        long_press_row = SettingsRow("Long Press Duration",
                                     "Milliseconds to hold before multi-select activates")
        long_press_row.add_control(long_press_ms_edit)
        layout.addWidget(long_press_row)
        self._widgets["selection_long_press_ms"] = long_press_ms_edit

        modifier_combo = QComboBox()
        for label, val in [("Ctrl", "ctrl"), ("Alt", "alt"), ("Meta", "meta")]:
            modifier_combo.addItem(label, val)
        idx2 = modifier_combo.findData(db.get_setting("selection_modifier_key", "ctrl"))
        modifier_combo.setCurrentIndex(max(0, idx2))
        modifier_row = SettingsRow("Modifier Key",
                                   "Held while clicking a tile to enter multi-select")
        modifier_row.add_control(modifier_combo)
        layout.addWidget(modifier_row)
        self._widgets["selection_modifier_key"] = modifier_combo

        def _save_long_press_ms():
            text = long_press_ms_edit.text().strip()
            if text.isdigit() and int(text) > 0:
                self._save("selection_long_press_ms", text)
            else:
                long_press_ms_edit.setText(db.get_setting("selection_long_press_ms", "500"))
        long_press_ms_edit.editingFinished.connect(_save_long_press_ms)

        modifier_combo.currentIndexChanged.connect(
            lambda: self._save("selection_modifier_key", modifier_combo.currentData()))

        def _update_selection_rows_visibility():
            method = method_combo.currentData()
            long_press_row.setVisible(method in ("long_press", "both"))
            modifier_row.setVisible(method in ("modifier", "both"))

        def _on_method_changed():
            self._save("selection_method", method_combo.currentData())
            _update_selection_rows_visibility()

        method_combo.currentIndexChanged.connect(_on_method_changed)
        _update_selection_rows_visibility()

        layout.addStretch()
        return scroll

    def _pick_accent(self, color: str):
        self._save("accent_color", color)
        # Update swatch borders
        for c in ["#e8c76a", "#5b8dee", "#e85b8d", "#5be89c", "#e8795b", "#b55be8"]:
            w = self._widgets.get(f"swatch_{c}")
            if w:
                border = "white" if c == color else "transparent"
                w.setStyleSheet(f"""
                    QPushButton {{
                        background: {c};
                        border-radius: 12px;
                        border: 2px solid {border};
                    }}
                    QPushButton:hover {{ border: 2px solid rgba(255,255,255,0.6); }}
                """)
