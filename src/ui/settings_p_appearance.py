"""ui.settings_p_appearance — Settings page methods (split from settings_view.py, code unchanged)."""


from ui.widgets import SettingsToggle, scope_transparent
import logging

from PyQt6.QtWidgets import (
    QWidget, QHBoxLayout, QLabel, QPushButton, QLineEdit,
    QComboBox, QScrollArea, QSlider
)
from PyQt6.QtGui import (
    QFont, QPainter, QColor, QLinearGradient, QPixmap, QPainterPath
)
from PyQt6.QtCore import Qt, QRectF, QPointF, QEvent, QTimer

import db
from ui.style import COLORS

log = logging.getLogger(__name__)

from ui.settings_widgets import (ActionButton, SectionHeader, SettingsRow)

_SLIDER_CSS = f"""
QSlider::groove:horizontal {{ height: 4px; background: rgba(255,255,255,0.15);
                              border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {COLORS['accent']}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: #ffffff; width: 14px; height: 14px;
                              margin: -5px 0; border-radius: 7px; }}
QSlider::groove:horizontal:disabled {{ background: rgba(255,255,255,0.06); }}
QSlider::sub-page:horizontal:disabled {{ background: rgba(255,255,255,0.15); }}
QSlider::handle:horizontal:disabled {{ background: #555a70; }}
"""


class _PercentSlider(QWidget):
    """0–100 % slider with its value shown beside it."""

    def __init__(self, value: int, parent=None):
        super().__init__(parent)
        scope_transparent(self)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setFixedWidth(200)
        self.slider.setStyleSheet(_SLIDER_CSS)
        self.slider.setValue(int(value))
        self.value_lbl = QLabel(f"{int(value)}%")
        self.value_lbl.setFont(QFont("DM Mono", 10))
        self.value_lbl.setFixedWidth(40)
        self.value_lbl.setStyleSheet(f"color: {COLORS['text']}; background: transparent;")
        self.slider.valueChanged.connect(lambda v: self.value_lbl.setText(f"{v}%"))
        lay.addWidget(self.slider)
        lay.addWidget(self.value_lbl)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() != QEvent.Type.EnabledChange or not hasattr(self, "value_lbl"):
            return
        self.value_lbl.setStyleSheet(
            f"color: {COLORS['text'] if self.isEnabled() else COLORS['text_muted']};"
            " background: transparent;")


class HeaderStylePreview(QWidget):
    """Live preview of the Game Page Header setting: a deliberately bright
    test banner (the hard case for white text) with the chosen shading and
    a sample title/cover/button, painted with the same code the page uses."""

    W, H = 440, 200

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(self.W, self.H)
        self._banner = self._make_banner()
        from ui.detail_media import blurred
        self._blur = blurred(self._banner)

    def _make_banner(self) -> QPixmap:
        pix = QPixmap(self.W, self.H)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        g = QLinearGradient(0, 0, self.W, self.H)
        g.setColorAt(0.0, QColor("#fffdf8"))
        g.setColorAt(0.45, QColor("#f7f1e5"))
        g.setColorAt(1.0, QColor("#ebe0cb"))
        p.fillRect(pix.rect(), g)
        p.setPen(Qt.PenStyle.NoPen)
        for color, rect, rad in (
                ("#ffecaa", QRectF(18, 14, 60, 60), 30),
                ("#ffffff", QRectF(150, 40, 130, 52), 8),
                ("#e2cdb2", QRectF(170, 92, 110, 90), 0),
                ("#faf8f4", QRectF(300, 30, 120, 60), 8),
                ("#efc29c", QRectF(320, 90, 100, 90), 0)):
            p.setBrush(QColor(color))
            p.drawRoundedRect(rect, rad, rad)
        p.end()
        return pix

    def paintEvent(self, event):
        from ui import detail_media as dm
        cfg = dm.header_config()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), 10, 10)
        p.setClipPath(clip)
        p.drawPixmap(0, 0, self._banner)
        glass = cfg["header_overlay_style"] == "glass"
        cover = QRectF(26, self.H - 26 - 74, 50, 74)
        if glass:
            p.fillRect(self.rect(), dm.join_gradient(self.H, depth=40))
            dm.paint_glass_panel(p, QRectF(16, self.H - 16 - 94, 270, 94), self._blur)
        else:
            p.fillRect(self.rect(), dm.fade_gradient(self.H, cfg))
        p.setBrush(QColor("#a27a3c"))
        p.setPen(QColor("#c99a4a"))
        p.drawRoundedRect(cover, 4, 4)
        p.setPen(QColor("#ffffff"))
        p.setFont(QFont("Rajdhani", 17, QFont.Weight.Bold))
        p.drawText(QPointF(90, self.H - 74), "Game Title")
        p.setPen(QColor("#d1d5db"))
        p.setFont(QFont("DM Sans", 8))
        p.drawText(QPointF(90, self.H - 58), "Developed by Studio · Published by Publisher")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(COLORS["accent"]))
        p.drawRoundedRect(QRectF(90, self.H - 48, 84, 22), 5, 5)
        p.setPen(QColor("#000000"))
        p.setFont(QFont("Rajdhani", 8, QFont.Weight.Bold))
        p.drawText(QRectF(90, self.H - 48, 84, 22), Qt.AlignmentFlag.AlignCenter, "INSTALL GAME")
        p.end()


class AppearancePageMixin:
    """Methods for this Settings page; mixed into SettingsView."""

    # ── Appearance    # ── Appearance ────────────────────────────────────────────────────────────

    def _tiles_per_row(self, w: int):
        """How many tiles of width w fit across the library right now."""
        try:
            lv = self.window().library_view
            avail = lv.scroll.viewport().width() - lv.MARGIN_LEFT - lv.MARGIN_RIGHT
            if avail < 200:
                return None
            return max(1, (avail + lv.COL_SPACING) // (w + lv.COL_SPACING))
        except Exception:
            return None

    def _on_tile_slider_moved(self, v: int):
        v = int(round(v / 5.0) * 5)
        n = self._tiles_per_row(v)
        self.tile_size_lbl.setText(f"{v} px" + (f"  ·  {n} per row" if n else ""))

    def _on_tile_slider_action(self, _action):
        if not self.tile_slider.isSliderDown():
            QTimer.singleShot(0, self._commit_tile_size)   # after the value lands

    def _commit_tile_size(self):
        v = int(round(self.tile_slider.value() / 5.0) * 5)
        if db.get_setting("tile_size", "") == str(v):
            return
        self._save("tile_size", str(v))
        self.reload_requested.emit()     # rebuild the grid at the new size

    def _build_interface_scale_section(self, layout):
        """Settings → Appearance → Interface Scale: a master scale (next
        start) plus per-part sliders (live). See ui/scaling.py."""
        from ui import scaling
        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Interface Scale"))
        self._scale_sliders = {}

        def _commit(key, value):
            if scaling.percent(key) == value:
                return
            scaling.set_percent(key, value)
            if key.startswith("scale_tile_"):
                self.reload_requested.emit()    # rebuild tiles at the new size
            elif key == "ui_scale":
                self._scale_restart_lbl.setVisible(
                    value != round(scaling.master_env_factor_at_start() * 100))

        for key, (label, desc, default, lo, hi) in scaling.SCALES.items():
            if key in scaling.GROUP_STARTS:
                sub = QLabel(scaling.GROUP_STARTS[key])
                sub.setFont(QFont("DM Sans", 12, QFont.Weight.DemiBold))
                sub.setStyleSheet(f"color: {COLORS['text_dim']}; background: transparent;"
                                  " padding: 14px 0 2px 0;")
                layout.addWidget(sub)
            row = SettingsRow(label, desc)
            box = QWidget()
            scope_transparent(box)
            bl = QHBoxLayout(box)
            bl.setContentsMargins(0, 0, 0, 0)
            bl.setSpacing(10)
            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(lo, hi)
            sl.setSingleStep(5)
            sl.setPageStep(10)
            sl.setFixedWidth(200)
            sl.setStyleSheet(_SLIDER_CSS)
            sl.setValue(scaling.percent(key))
            val = QLabel(f"{sl.value()}%")
            val.setFont(QFont("DM Mono", 10))
            val.setMinimumWidth(48)
            val.setStyleSheet(f"color: {COLORS['text']}; background: transparent;")
            reset = QPushButton("Reset")
            reset.setToolTip(f"Back to {default}%")
            reset.setCursor(Qt.CursorShape.PointingHandCursor)
            bl.addWidget(sl)
            bl.addWidget(val)
            bl.addWidget(reset)
            row.add_control(box)
            layout.addWidget(row)
            self._scale_sliders[key] = sl
            sl.valueChanged.connect(lambda v, l=val: l.setText(f"{v}%"))
            # apply on release (a live re-scale on every step is heavy), and
            # straight away for keyboard / controller / wheel steps
            sl.sliderReleased.connect(lambda k=key, s=sl: _commit(k, s.value()))
            sl.actionTriggered.connect(
                lambda _a, k=key, s=sl: None if s.isSliderDown()
                else QTimer.singleShot(0, lambda: _commit(k, s.value())))
            reset.clicked.connect(
                lambda _c=False, k=key, s=sl, d=default: (s.setValue(d), _commit(k, d)))
            if key == "ui_scale":
                self._scale_restart_lbl = QLabel("Restart VaultPlay to apply the master scale.")
                self._scale_restart_lbl.setFont(QFont("DM Sans", 10))
                self._scale_restart_lbl.setStyleSheet(
                    f"color: {COLORS['accent']}; background: transparent; padding-left: 4px;")
                self._scale_restart_lbl.setVisible(
                    scaling.percent("ui_scale") != round(scaling.master_env_factor_at_start() * 100))
                layout.addWidget(self._scale_restart_lbl)

    def _build_header_style_section(self, layout):
        """Game Page Header: how the banner is shaded behind the title,
        cover and buttons laid over it (see ui/detail_media.py)."""
        from ui import detail_media as dm
        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Game Page Header"))
        cfg = dm.header_config()

        style_combo = QComboBox()
        for label, val in [("Bottom fade", "fade"), ("Frosted glass panel", "glass")]:
            style_combo.addItem(label, val)
        style_combo.setCurrentIndex(max(0, style_combo.findData(cfg["header_overlay_style"])))
        self._make_setting_row(layout, "header_overlay_style", "Title Background",
                               "How the banner is shaded so the title and buttons over "
                               "it stay readable on light art. Bottom fade: a dark "
                               "gradient up from the bottom (adjustable below). Frosted "
                               "glass panel: a blurred, tinted panel behind just the "
                               "title area.",
                               style_combo)

        preview_row = SettingsRow("Preview", "On a deliberately bright banner — the "
                                  "hardest case for white text.")
        self.header_preview = HeaderStylePreview()
        self.header_preview.setProperty("vpNoSizeScale", True)   # a fixed-size picture
        preview_row.add_control(self.header_preview)
        layout.addWidget(preview_row)

        specs = [
            ("header_fade_start", "Fade Starts At",
             "Where the fade begins, measured down from the top of the banner."),
            ("header_fade_end", "Fade Ends At",
             "Where the fade reaches its end strength (100% = the bottom edge)."),
            ("header_fade_from", "Starting Strength",
             "Darkness where the fade begins. 0% = banner untouched, 100% = solid "
             "page colour."),
            ("header_fade_to", "Ending Strength",
             "Darkness where the fade ends (and below it)."),
        ]
        self._fade_sliders = {}
        for key, label, desc in specs:
            ps = _PercentSlider(cfg[key])
            row = SettingsRow(label, desc)
            row.add_control(ps)
            layout.addWidget(row)
            self._fade_sliders[key] = ps
            ps.slider.valueChanged.connect(lambda v, k=key: self._on_fade_slider(k, v))

        reset_row = SettingsRow("Reset Fade", "Put the four fade settings back to "
                                "their defaults (15% → 100%, strength 0% → 100%).")
        reset_btn = ActionButton("Reset to Defaults")
        reset_btn.clicked.connect(self._reset_fade_sliders)
        reset_row.add_control(reset_btn)
        layout.addWidget(reset_row)
        self._fade_reset_btn = reset_btn

        def _on_style(_i):
            self._save("header_overlay_style", style_combo.currentData())
            self._header_style_changed()
        style_combo.currentIndexChanged.connect(_on_style)
        self._sync_fade_enabled()

    def _on_fade_slider(self, key: str, value: int):
        sl = {k: w.slider for k, w in self._fade_sliders.items()}
        # keep start < end: the other one moves out of the way
        if key == "header_fade_start" and value >= sl["header_fade_end"].value():
            if value >= 100:
                sl["header_fade_start"].setValue(99)
                return
            sl["header_fade_end"].setValue(value + 1)
        elif key == "header_fade_end" and value <= sl["header_fade_start"].value():
            if value <= 0:
                sl["header_fade_end"].setValue(1)
                return
            sl["header_fade_start"].setValue(value - 1)
        self._save(key, str(sl[key].value()))
        self._header_style_changed()

    def _reset_fade_sliders(self):
        from ui import detail_media as dm
        for key, w in self._fade_sliders.items():
            w.slider.blockSignals(True)
            w.slider.setValue(dm.HEADER_DEFAULTS[key])
            w.value_lbl.setText(f"{dm.HEADER_DEFAULTS[key]}%")
            w.slider.blockSignals(False)
            self._save(key, str(dm.HEADER_DEFAULTS[key]))
        self._header_style_changed()

    def _sync_fade_enabled(self):
        """The fade controls only apply to the Bottom fade style."""
        if not hasattr(self, "_fade_sliders"):
            return
        from ui import detail_media as dm
        fade = dm.header_config()["header_overlay_style"] == "fade"
        for w in self._fade_sliders.values():
            w.setEnabled(fade)
        self._fade_reset_btn.setEnabled(fade)

    def _header_style_changed(self):
        from ui import detail_media as dm
        dm.header_config_changed()       # repaints any open game page too
        self._sync_fade_enabled()
        self.header_preview.update()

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

        # Tile width in px (was three presets). Saved and applied to the
        # library when the slider is released, not on every step — a
        # resize rebuilds the whole grid.
        from ui.game_tile import tile_width, TILE_MIN, TILE_MAX
        tile_row = SettingsRow("Tile Size",
                               "Width of the game tiles in the library grid — fit "
                               "them to your display. Applies when you let go.")
        tile_box = QWidget()
        scope_transparent(tile_box)
        tb = QHBoxLayout(tile_box)
        tb.setContentsMargins(0, 0, 0, 0)
        tb.setSpacing(10)
        self.tile_slider = QSlider(Qt.Orientation.Horizontal)
        self.tile_slider.setRange(TILE_MIN, TILE_MAX)
        self.tile_slider.setSingleStep(5)
        self.tile_slider.setPageStep(20)
        self.tile_slider.setFixedWidth(220)
        self.tile_slider.setStyleSheet(_SLIDER_CSS)
        self.tile_slider.setValue(tile_width())
        self.tile_size_lbl = QLabel("")
        self.tile_size_lbl.setFont(QFont("DM Mono", 10))
        self.tile_size_lbl.setMinimumWidth(130)
        self.tile_size_lbl.setStyleSheet(f"color: {COLORS['text']}; background: transparent;")
        tb.addWidget(self.tile_slider)
        tb.addWidget(self.tile_size_lbl)
        tile_row.add_control(tile_box)
        layout.addWidget(tile_row)
        self.tile_slider.valueChanged.connect(self._on_tile_slider_moved)
        self.tile_slider.sliderReleased.connect(self._commit_tile_size)
        # keyboard / controller / wheel changes have no "release"
        self.tile_slider.actionTriggered.connect(self._on_tile_slider_action)
        self._on_tile_slider_moved(self.tile_slider.value())

        filesize_toggle = SettingsToggle(db.get_setting("show_filesize_on_tile", "false") == "true")
        filesize_toggle.changed.connect(lambda v: self._save("show_filesize_on_tile", "true" if v else "false"))
        self._make_setting_row(layout, "show_filesize_on_tile",
                               "Show File Size on Tile",
                               "Display NAS archive size below title on each tile",
                               filesize_toggle)

        for key, title, desc in (
            ("tile_version_wishlist", "Version Strip on Wishlist Tiles",
             "Green strip along the bottom of a wishlist cover with the version a "
             "tracker found (✓ Switch v1.0.3)."),
            ("tile_version_updates", "Version Strip on Updates Available Tiles",
             "Same strip on tiles in Updates Available, showing the newer version "
             "(from a tracker, or a newer copy found on your NAS)."),
        ):
            tg = SettingsToggle(db.get_setting(key, "true") == "true")
            tg.changed.connect(lambda v, k=key: (self._save(k, "true" if v else "false"),
                                                 self.reload_requested.emit()))
            self._make_setting_row(layout, key, title, desc, tg)

        self._build_interface_scale_section(layout)

        self._build_header_style_section(layout)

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
