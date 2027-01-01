"""Shared per-game launch controls for Install and Manage Install."""

import logging
import shlex

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QCheckBox, QSpinBox,
    QLineEdit, QFrame, QPushButton, QMessageBox, QSlider, QGridLayout, QListWidget, QStackedWidget
)
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont

from launch import launch_options as lo
from ui.style import COLORS
from ui.widgets import NoScrollComboBox

log = logging.getLogger(__name__)

_LABEL_BASE = "background: transparent; border: none;"


def _label(text: str, muted: bool = False, wrap: bool = False) -> QLabel:
    lbl = QLabel(text)
    lbl.setFont(QFont("DM Sans", 10))
    lbl.setStyleSheet(f"color: {COLORS['text_muted'] if muted else COLORS['text']}; {_LABEL_BASE}")
    if wrap:
        lbl.setWordWrap(True)
    return lbl


class _MiniGroup(QFrame):
    """Small bordered sub-section within the Launch Options widget — one per
    logical group (Renderer, Overlay, GameMode, FSR, ...)."""

    def __init__(self, title: str = "", parent=None):
        super().__init__(parent)
        self.setStyleSheet(f"""
            QFrame {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
            }}""")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(12, 10, 12, 10)
        self._layout.setSpacing(6)
        if title:
            lbl = QLabel(title.upper())
            lbl.setFont(QFont("DM Mono", 8))
            lbl.setWordWrap(True)
            lbl.setStyleSheet(
                f"color: {COLORS['text_muted']}; letter-spacing: 1.5px; {_LABEL_BASE}")
            self._layout.addWidget(lbl)

    def add(self, widget):
        self._layout.addWidget(widget)
        return widget

    def add_row(self, *widgets):
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        for w in widgets:
            row.addWidget(w)
        row.addStretch()
        self._layout.addLayout(row)
        return row


def _checkbox(text: str, tooltip: str = "") -> QCheckBox:
    cb = QCheckBox(text)
    cb.setFont(QFont("DM Sans", 10))
    cb.setStyleSheet(f"QCheckBox {{ color: {COLORS['text']}; background: transparent; }}")
    if tooltip:
        cb.setToolTip(tooltip)
    return cb


def _grey_out(cb: QCheckBox, reason: str):
    """Force a checkbox OFF and disable it, with a tooltip explaining why."""
    cb.setChecked(False)
    cb.setEnabled(False)
    cb.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips)
    cb.setToolTip(reason)
    cb.setStyleSheet(f"QCheckBox {{ color: {COLORS['text_muted']}; background: transparent; }}")


class LaunchOptionsSection(QWidget):
    """
    Full Launch Options form. `changed` fires on any widget edit so a host
    dialog can e.g. enable its own Apply/Save button.
    """
    changed = pyqtSignal()
    # Reset, like edits, takes effect only when the host commits the form.
    reset_done = pyqtSignal()

    def __init__(self, game_id: int, parent=None):
        super().__init__(parent)
        self._game_id = game_id
        self._is_proton = True   # caller should call set_is_proton() right after construction

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        effective = lo.get_effective_options(game_id)

        # ── Renderer group (mutually exclusive) ─────────────────────────────
        self.renderer_box = _MiniGroup("Wine DLL preference")
        self.dxvk_cb = _checkbox(
            "Prefer DXVK", "Prefer native D3D9–11 and DXGI libraries when installed in this Wine prefix.")
        self.vkd3d_cb = _checkbox(
            "Prefer VKD3D-Proton", "Prefer native D3D12 libraries when installed in this Wine prefix.")
        self.dxvk_cb.toggled.connect(lambda v: v and self.vkd3d_cb.setChecked(False))
        self.vkd3d_cb.toggled.connect(lambda v: v and self.dxvk_cb.setChecked(False))
        self.renderer_box.add_row(self.dxvk_cb, self.vkd3d_cb)

        # ── Overlay group (mutually exclusive) ──────────────────────────────
        overlay_box = _MiniGroup("Performance Overlay")
        self.dxvk_hud_cb = _checkbox(
            "DXVK HUD",
            "Show frame rate, GPU load and DXVK version when the game uses DXVK.")
        self.mangohud_cb = _checkbox(
            "MangoHud",
            "Shows a detailed performance overlay in-game (FPS, temperatures, "
            "frame time, VRAM). Requires MangoHud to be installed on your system.")
        self.dxvk_hud_cb.toggled.connect(lambda v: v and self.mangohud_cb.setChecked(False))
        self.mangohud_cb.toggled.connect(lambda v: v and self.dxvk_hud_cb.setChecked(False))
        if not lo.mangohud_installed():
            _grey_out(self.mangohud_cb, "MangoHud is not installed on this system.")
        overlay_box.add_row(self.dxvk_hud_cb, self.mangohud_cb)
        self.hud_checks = {}
        for key, name in lo.HUD_DETAILS.items():
            cb = _checkbox(name, f"Include {name.lower()} in DXVK_HUD")
            self.hud_checks["hud_" + key] = cb
        hud = list(self.hud_checks.values())
        overlay_box.add_row(*hud[:2])
        overlay_box.add_row(*hud[2:])
        self.dxvk_hud_cb.toggled.connect(self._update_hud)

        graphics = _MiniGroup("Graphics")
        self.limit_fps_cb = _checkbox(
            "Limit frame rate", "Request an FPS limit in DXVK and VKD3D-Proton.")
        self.fps_limit = QSpinBox()
        self.fps_limit.setRange(1, 1000)
        self.fps_limit.setSuffix(" FPS")
        self.limit_fps_cb.toggled.connect(self.fps_limit.setEnabled)
        graphics.add_row(self.limit_fps_cb, self.fps_limit)
        self.switches = {}
        self._add_switches(graphics, lo.GRAPHICS_SWITCHES)

        # ── GameMode ─────────────────────────────────────────────────────────
        gamemode_box = _MiniGroup()
        self.gamemode_cb = _checkbox(
            "GameMode",
            "Tells the system to prioritize this game's CPU usage while it's "
            "running. Safe to leave on for all games — has no downsides.")
        if not lo.gamemode_installed():
            _grey_out(self.gamemode_cb, "GameMode is not installed on this system.")
        gamemode_box.add(self.gamemode_cb)

        # ── FSR ──────────────────────────────────────────────────────────────
        fsr_box = _MiniGroup("FSR")
        self.fsr_cb = _checkbox(
            "Enable FSR",
            "Renders the game at a lower resolution and upscales it to your "
            "screen resolution, improving performance. Works on AMD, Nvidia, "
            "and Intel Arc GPUs. Only effective when the game runs in "
            "fullscreen at a resolution lower than your display's native "
            "resolution.")
        sharp_lbl = _label("Sharpness")
        self.fsr_sharpness = QSlider(Qt.Orientation.Horizontal)
        self.fsr_sharpness.setRange(0, 5)
        self.fsr_sharpness.setFixedWidth(120)
        self.fsr_sharpness_value_lbl = _label("2", muted=True)
        self.fsr_sharpness_value_lbl.setFixedWidth(14)
        self.fsr_sharpness.valueChanged.connect(
            lambda v: self.fsr_sharpness_value_lbl.setText(str(v)))
        fsr_box.add_row(self.fsr_cb)
        fsr_box.add_row(sharp_lbl, self.fsr_sharpness, self.fsr_sharpness_value_lbl)

        # ── Sync ─────────────────────────────────────────────────────────────
        sync_box = _MiniGroup()
        self.disable_sync_cb = _checkbox(
            "Disable FSync/ESync (compatibility fix)",
            "FSync and ESync reduce CPU overhead while the game is running. "
            "They are enabled by default and improve performance on modern "
            "systems. Only disable this if a game crashes or has issues — "
            "it is a compatibility fix, not a performance improvement.")
        sync_box.add(self.disable_sync_cb)

        # ── Audio latency ────────────────────────────────────────────────────
        audio_box = _MiniGroup("Audio Latency Fix")
        self.audio_fix_cb = _checkbox(
            "Enable audio latency fix",
            "Fixes crackling or choppy audio in some games by adding a small "
            "audio buffer delay. Only enable this if you are experiencing "
            "audio problems — it is not something you should use by default.")
        ms_lbl = _label("Latency (ms)")
        self.audio_latency_ms = QSpinBox()
        self.audio_latency_ms.setRange(1, 1000)
        self.audio_latency_ms.setFixedWidth(64)
        audio_box.add_row(self.audio_fix_cb)
        audio_box.add_row(ms_lbl, self.audio_latency_ms)

        gpu_box = _MiniGroup("GPU Selection")
        self.nvidia_prime_cb = _checkbox("Use dedicated NVIDIA graphics")
        self.dri_prime_cb = _checkbox("Use dedicated AMD graphics")
        for cb, other in ((self.nvidia_prime_cb, self.dri_prime_cb),
                          (self.dri_prime_cb, self.nvidia_prime_cb)):
            cb.toggled.connect(lambda v, other=other: v and other.setChecked(False))
            gpu_box.add(cb)

        # ── Proton-only options (hidden entirely for plain Wine) ───────────────
        self.proton_only_box = _MiniGroup("Proton-Only Options")
        self.large_addr_cb = _checkbox(
            "Large Address Aware",
            "Allows 32-bit games to access more than 2GB of RAM. Only useful "
            "for older 32-bit games that run out of memory.")
        self.wined3d_cb = _checkbox(
            "Use WineD3D (OpenGL)",
            "Forces the game to use Wine's built-in DirectX translation "
            "instead of DXVK. Use this as a compatibility fallback if a game "
            "crashes or has graphical issues with DXVK enabled.")
        self.proton_only_box.add(self.large_addr_cb)
        self.proton_only_box.add(self.wined3d_cb)
        self._add_switches(self.proton_only_box, lo.PROTON_SWITCHES)
        self.wined3d_cb.toggled.connect(self._update_hud)

        # Games without engine metadata can use an explicit per-game selection.
        self._detected_engine = None
        self.engine_checks = {}
        self._effective_engine_args = {}
        self.engine_box = _MiniGroup("Engine Arguments")
        self.engine_combo = NoScrollComboBox()
        self.engine_combo.addItem("Automatic", "")
        for key, name in lo.ENGINES.items():
            self.engine_combo.addItem(name, key)
        self.engine_box.add(self.engine_combo)
        self.engine_grid = QGridLayout()
        self.engine_box._layout.addLayout(self.engine_grid)
        self.engine_combo.currentIndexChanged.connect(self._rebuild_engine_checks)

        # ── Free-text fields ─────────────────────────────────────────────────
        text_box = _MiniGroup("Advanced")
        env_lbl = _label("Environment Variables", muted=True)
        env_lbl.setToolTip(
            "Advanced: add environment variables that are set before the "
            "game launches. Format: KEY=VALUE KEY2=VALUE2.")
        self.env_vars_edit = QLineEdit()
        self.env_vars_edit.setFont(QFont("DM Mono", 10))
        self.env_vars_edit.setPlaceholderText("KEY=VALUE KEY2=VALUE2")
        self.env_vars_edit.setStyleSheet(f"color: {COLORS['accent2']};")
        text_box.add(_label("Custom variables override the settings above. Quote values containing spaces.",
                            muted=True, wrap=True))
        text_box.add(env_lbl)
        text_box.add(self.env_vars_edit)

        args_lbl = _label("Launch Arguments", muted=True)
        args_lbl.setToolTip(
            "Advanced: add command-line arguments passed directly to the "
            "game. Check the game's documentation for supported arguments.")
        self.launch_args_edit = QLineEdit()
        self.launch_args_edit.setFont(QFont("DM Mono", 10))
        self.launch_args_edit.setPlaceholderText("-arg1 -arg2")
        self.launch_args_edit.setStyleSheet(f"color: {COLORS['accent2']};")
        text_box.add(args_lbl)
        text_box.add(self.launch_args_edit)

        # ── Reset to Defaults ────────────────────────────────────────────────
        self._blocked = lo.hardware_limits()
        for key, cb in {**self.switches, "nvidia_prime": self.nvidia_prime_cb,
                        "dri_prime": self.dri_prime_cb}.items():
            if key in self._blocked:
                _grey_out(cb, "Your hardware does not support this option. " + self._blocked[key])

        pages = QHBoxLayout()
        root.addLayout(pages)
        self.nav = QListWidget()
        self.nav.setFixedWidth(160)
        self.nav.setStyleSheet("""
            QListWidget { background: transparent; border: none; }
            QListWidget::item { padding: 10px 8px; border-radius: 6px; }
            QListWidget::item:selected { background: #393326; color: #ffda78; }
        """)
        self.panels = QStackedWidget()
        pages.addWidget(self.nav)
        pages.addWidget(self.panels, 1)
        for name, groups in (
                ("Graphics", (self.renderer_box, graphics, overlay_box)),
                ("Performance", (gpu_box, gamemode_box, fsr_box, sync_box)),
                ("Audio", (audio_box,)), ("Proton", (self.proton_only_box,)),
                ("Engine arguments", (self.engine_box,)), ("Advanced", (text_box,))):
            self.nav.addItem(name)
            page = QWidget()
            col = QVBoxLayout(page)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(8)
            for group in groups:
                col.addWidget(group)
            col.addStretch()
            self.panels.addWidget(page)
        self.nav.currentRowChanged.connect(self.panels.setCurrentIndex)
        self.nav.setCurrentRow(0)
        self.preview_btn = QPushButton("Preview launch options")
        self.preview_btn.setCheckable(True)
        self.preview = _label("", muted=True, wrap=True)
        self.preview.setTextFormat(Qt.TextFormat.PlainText)
        self.preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.preview.hide()
        self.preview_btn.toggled.connect(self._preview)
        self.changed.connect(self._preview)
        root.addWidget(self.preview_btn)
        root.addWidget(self.preview)

        reset_row = QHBoxLayout()
        reset_row.setContentsMargins(0, 4, 0, 0)
        reset_hint = _label(
            "Clears every launch option above for this game (renderer, overlay, "
            "env vars, arguments…). Save to rebuild the launcher.",
            muted=True, wrap=True)
        reset_row.addWidget(reset_hint, 1)
        self.reset_btn = QPushButton("Reset Launch Options")
        self.reset_btn.setToolTip(
            "Reset all launch options for this game back to the defaults. "
            "You'll be asked to confirm.")
        self.reset_btn.setFont(QFont("DM Sans", 10))
        self.reset_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                border: 1px solid rgba(248,113,113,0.3);
                border-radius: 6px;
                color: {COLORS['danger']};
                padding: 5px 12px;
            }}
            QPushButton:hover {{
                background: rgba(248,113,113,0.08);
            }}
        """)
        self.reset_btn.clicked.connect(self._on_reset_clicked)
        reset_row.addWidget(self.reset_btn)
        root.addLayout(reset_row)

        self.load(effective)
        self.set_is_proton(self._is_proton)
        self._wire_change_signals()

    # ── Wiring ────────────────────────────────────────────────────────────────

    def _preview(self):
        self.preview.setVisible(self.preview_btn.isChecked())
        if not self.preview_btn.isChecked():
            return
        try:
            spec = lo.build_command(self.collect(), is_proton=self._is_proton,
                                    engine=self._detected_engine)
            command = [f"{k}={v}" for k, v in spec["env"].items()]
            if spec["wrap_gamemode"]:
                command.append("gamemoderun")
            command.extend(["<game>", *spec["args"]])
            self.preview.setText(shlex.join(command))
        except ValueError as exc:
            self.preview.setText(str(exc))

    def _add_switches(self, box, switches):
        for opt in switches:
            cb = _checkbox(opt.label, f"{opt.help}\n{opt.variable}={opt.value}")
            self.switches[opt.key] = cb
            box.add(cb)

    def _update_hud(self):
        active = not (self._is_proton and self.wined3d_cb.isChecked())
        self.dxvk_hud_cb.setEnabled(active)
        for cb in self.hud_checks.values():
            cb.setEnabled(active and self.dxvk_hud_cb.isChecked())

    def _wire_change_signals(self):
        checks = [
            self.dxvk_cb, self.vkd3d_cb, self.dxvk_hud_cb, self.mangohud_cb,
            self.gamemode_cb, self.fsr_cb, self.disable_sync_cb,
            self.audio_fix_cb, self.large_addr_cb, self.wined3d_cb, self.limit_fps_cb,
            *self.hud_checks.values(), *self.switches.values(),
        ]
        for cb in (self.nvidia_prime_cb, self.dri_prime_cb):
            if cb is not None:
                checks.append(cb)
        for cb in checks:
            cb.toggled.connect(self.changed)
        self.fsr_sharpness.valueChanged.connect(self.changed)
        self.audio_latency_ms.valueChanged.connect(self.changed)
        self.fps_limit.valueChanged.connect(self.changed)
        self.engine_combo.currentIndexChanged.connect(self.changed)
        self.env_vars_edit.textChanged.connect(self.changed)
        self.launch_args_edit.textChanged.connect(self.changed)

    # ── Public API ────────────────────────────────────────────────────────────

    def set_is_proton(self, is_proton: bool):
        """Call whenever the host dialog's Proton/Wine selection changes."""
        self._is_proton = is_proton
        self.nav.item(3).setHidden(not is_proton)
        if not is_proton and self.nav.currentRow() == 3:
            self.nav.setCurrentRow(0)
        self._preview()
        self.proton_only_box.setVisible(is_proton)
        self.renderer_box.setVisible(not is_proton)
        self._update_hud()

    def set_engine(self, engine_raw: str | None):
        self._detected_engine = lo.normalize_engine(engine_raw)
        name = lo.ENGINES.get(self._detected_engine, "unknown")
        self.engine_combo.setItemText(0, f"Automatic ({name})")
        self._rebuild_engine_checks()

    def _rebuild_engine_checks(self):
        self._effective_engine_args.update(
            {flag: cb.isChecked() for flag, cb in self.engine_checks.items()})
        while self.engine_grid.count():
            cb = self.engine_grid.takeAt(0).widget()
            cb.hide()
            cb.deleteLater()
        self.engine_checks.clear()
        engine = self.engine_combo.currentData() or self._detected_engine
        for i, flag in enumerate(lo.engine_args_for(engine)):
            cb = _checkbox(flag)
            self.engine_checks[flag] = cb
            cb.toggled.connect(lambda on, f=flag: self._engine_toggled(f, on))
            cb.setChecked(bool(self._effective_engine_args.get(flag)))
            self.engine_grid.addWidget(cb, i // 2, i % 2)

    def _engine_toggled(self, flag, on):
        if on:
            for group in lo.ENGINE_GROUPS:
                if flag in group:
                    for other in group:
                        if other != flag and other in self.engine_checks:
                            self.engine_checks[other].setChecked(False)
        self.changed.emit()

    def load(self, effective: dict):
        """Push an effective-options dict into the widgets."""
        self._loaded = dict(effective)
        self.limit_fps_cb.setChecked(bool(effective.get("limit_fps")))
        self.fps_limit.setValue(effective.get("fps_limit", 60))
        self.fps_limit.setEnabled(self.limit_fps_cb.isChecked())
        for key, cb in {**self.hud_checks, **self.switches}.items():
            cb.setChecked(key not in self._blocked and bool(effective.get(key)))
        idx = self.engine_combo.findData(effective.get("engine_override", ""))
        self.engine_combo.setCurrentIndex(max(0, idx))
        self.dxvk_cb.setChecked(bool(effective.get("dxvk")))
        self.vkd3d_cb.setChecked(bool(effective.get("vkd3d")))
        self.dxvk_hud_cb.setChecked(bool(effective.get("dxvk_hud")))
        if self.mangohud_cb.isEnabled():
            self.mangohud_cb.setChecked(bool(effective.get("mangohud")))
        if self.gamemode_cb.isEnabled():
            self.gamemode_cb.setChecked(bool(effective.get("gamemode")))
        self.fsr_cb.setChecked(bool(effective.get("fsr")))
        self.fsr_sharpness.setValue(int(effective.get("fsr_sharpness", 2)))
        self.disable_sync_cb.setChecked(bool(effective.get("disable_sync")))
        self.audio_fix_cb.setChecked(bool(effective.get("audio_latency_fix")))
        self.audio_latency_ms.setValue(int(effective.get("audio_latency_ms", 60)))
        if "nvidia_prime" not in self._blocked:
            self.nvidia_prime_cb.setChecked(bool(effective.get("nvidia_prime")))
        if "dri_prime" not in self._blocked:
            self.dri_prime_cb.setChecked(bool(effective.get("dri_prime")))
        self.large_addr_cb.setChecked(bool(effective.get("large_address_aware")))
        self.wined3d_cb.setChecked(bool(effective.get("use_wined3d")))
        self.env_vars_edit.setText(effective.get("env_vars", "") or "")
        self.launch_args_edit.setText(effective.get("launch_args", "") or "")

        # Cached so set_engine() can restore checked state onto whatever
        # flag checkboxes it (re)builds — engine_checks may not exist yet
        # (or may belong to a different engine) at the moment load() runs.
        self._effective_engine_args = dict(effective.get("engine_args") or {})
        for flag, cb in self.engine_checks.items():
            cb.setChecked(bool(self._effective_engine_args.get(flag)))

    def _tool_choice(self, key, checkbox):
        # Do not erase a preference when the tool is temporarily unavailable.
        return checkbox.isChecked() if checkbox.isEnabled() else self._loaded.get(key, False)

    def collect(self) -> dict:
        """Read current widget state into an effective-options-shaped dict."""
        return {
            **{k: cb.isChecked() for k, cb in self.hud_checks.items()},
            **{k: self._tool_choice(k, cb) for k, cb in self.switches.items()},
            "limit_fps":             self.limit_fps_cb.isChecked(),
            "fps_limit":             self.fps_limit.value(),
            "engine_override":       self.engine_combo.currentData(),
            "dxvk":                 self.dxvk_cb.isChecked(),
            "vkd3d":                self.vkd3d_cb.isChecked(),
            "dxvk_hud":              self.dxvk_hud_cb.isChecked(),
            "mangohud":              self._tool_choice("mangohud", self.mangohud_cb),
            "gamemode":              self._tool_choice("gamemode", self.gamemode_cb),
            "fsr":                   self.fsr_cb.isChecked(),
            "fsr_sharpness":         self.fsr_sharpness.value(),
            "disable_sync":          self.disable_sync_cb.isChecked(),
            "audio_latency_fix":     self.audio_fix_cb.isChecked(),
            "audio_latency_ms":      self.audio_latency_ms.value(),
            "nvidia_prime":          self._tool_choice("nvidia_prime", self.nvidia_prime_cb),
            "dri_prime":             self._tool_choice("dri_prime", self.dri_prime_cb),
            "large_address_aware":   self.large_addr_cb.isChecked(),
            "use_wined3d":           self.wined3d_cb.isChecked(),
            "engine_args":           {k: cb.isChecked() for k, cb in self.engine_checks.items()},
            "env_vars":              self.env_vars_edit.text().strip(),
            "launch_args":           self.launch_args_edit.text().strip(),
        }

    def validated_options(self):
        options = self.collect()
        lo.parse_advanced(options)
        return options

    def _on_reset_clicked(self):
        confirm = QMessageBox(self)
        confirm.setWindowTitle("Reset Launch Options")
        confirm.setText("Reset all launch options to defaults?")
        confirm.setInformativeText(
            "This clears every custom launch option for this game — "
            "renderer, overlay, sync, GPU, and any custom arguments. "
            "The change takes effect when you save.")
        confirm.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        confirm.setDefaultButton(QMessageBox.StandardButton.Cancel)
        confirm.setStyleSheet(
            f"QMessageBox {{ background: {COLORS['surface']}; color: {COLORS['text']}; }}")
        if confirm.exec() != QMessageBox.StandardButton.Yes:
            return
        self.load(lo.resolve_defaults())
        self.changed.emit()
        self.reset_done.emit()
