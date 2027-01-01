"""
ui/install/cogwheel_menu.py — Cogwheel Menu for VaultPlay (game detail view)

Spec: Notion → Features → Fully Planned → Cogwheel Menu.

v1 SCOPE — see the feature's Notion page for the full spec and what's
deferred. Built now:
    - Manage Install dialog (single page, stacked sections — matches
      install_dialog.py's layout): Proton/Wine version + Redistributables
      + Launch Options, one combined Apply. All default to whatever is
      CURRENTLY applied, not blank/first-item.
    - Per-game Launch Options, shared with Install. Apply updates the
      saved overrides and the generated launch command together.
    - Open in file manager
    - Save Files section (back up now, relink, open directory) — only
      when Save Backup is enabled
    - Manual registration / path-repair fields (exe path, Wine prefix,
      install directory) for installs VaultPlay didn't detect itself
    - Launch with Debug Log — captures stdout/stderr to a timestamped,
      5MB-capped per-game log file (see debug_launch.py). Shown only when
      a Play button would be available (is_detected), same gate
      game_detail.py uses. Dispatched through game_detail.py's
      _launch_game(debug=True) so playtime tracking and the snapshot/
      launch_cmd/.desktop fallback chain all behave identically to a
      normal launch — only where stdout/stderr goes differs.
    - Force Quit — shown only while this specific game is currently
      running (see Currently Playing Indicator). Kills the tracked
      process via MainWindow's PlaytimeWatcher.request_kill(); the
      watcher's own wait loop, already blocked on that process, detects
      the exit and records the session exactly as a normal quit.

Per spec: this button/menu only appears when a game is installed. There
is no cogwheel for uninstalled games — do not add one.
"""

from ui.widgets import NoScrollComboBox, SectionBox, scope_transparent
from core.utils import safe_get as _safe_get
import json
import logging
import subprocess
from pathlib import Path

from PyQt6.QtWidgets import (
    QMenu, QPushButton, QDialog, QVBoxLayout, QHBoxLayout, QLabel,
    QLineEdit, QComboBox, QCheckBox, QWidget, QFileDialog, QMessageBox,
    QScrollArea, QFrame, QTabWidget
)
from PyQt6.QtCore import Qt, pyqtSignal, QThread, QPoint, QRectF
from PyQt6.QtGui import QFont, QPainter, QBrush, QColor, QPainterPath, QTransform

import db
from install import installer as install_mod
from launch import protondb as protondb_mod
from saves import save_backup
from ui.style import COLORS, accent_button_style
from ui.install.launch_options_section import LaunchOptionsSection

log = logging.getLogger(__name__)

COMMON_REDISTS = install_mod.COMMON_REDISTS

# Every bare QLabel below gets this explicit style. Relying on the app-wide
# STYLESHEET (set on MainWindow, not QApplication) to cascade into modal
# dialogs is NOT reliable — confirmed: labels without this showed up as a
# visible bordered box in testing. Every other dialog in this codebase
# already sets this explicitly per-label; match that convention here too.
_LABEL_BASE = "background: transparent; border: none;"


def _label(text: str, muted: bool = False, wrap: bool = False) -> QLabel:
    lbl = QLabel(text)
    lbl.setFont(QFont("DM Sans", 10))
    color = COLORS["text_muted"] if muted else COLORS["text"]
    lbl.setStyleSheet(f"color: {color}; {_LABEL_BASE}")
    if wrap:
        lbl.setWordWrap(True)
    return lbl


def _browse_row(initial: str, placeholder: str, is_dir: bool = True) -> tuple[QWidget, QLineEdit]:
    """Build a QLineEdit + Browse button row. Returns (row_widget, edit)."""
    row = QWidget()
    scope_transparent(row)
    l = QHBoxLayout(row)
    l.setContentsMargins(0, 0, 0, 0)
    l.setSpacing(6)

    edit = QLineEdit(initial)
    edit.setFont(QFont("DM Mono", 10))
    edit.setPlaceholderText(placeholder)
    edit.setStyleSheet(f"color: {COLORS['accent2']};")
    l.addWidget(edit, 1)

    btn = QPushButton("Browse…")
    def _browse():
        if is_dir:
            p = QFileDialog.getExistingDirectory(row, "Select Folder", edit.text() or str(Path.home()))
        else:
            p, _ = QFileDialog.getOpenFileName(row, "Select File", edit.text() or str(Path.home()))
        if p:
            edit.setText(p)
    btn.clicked.connect(_browse)
    l.addWidget(btn)

    return row, edit


# ── Installation paths dialog (manual registration / path repair) ─────────────

class InstallPathsDialog(QDialog):
    """
    Set/repair the executable path, Wine prefix, and install directory for
    a game's install record. Used both for the Cogwheel's warning state
    (VaultPlay didn't detect this install — e.g. installed by hand or via
    Lutris/Steam directly) and as a general repair tool if paths ever go
    stale (moved files, renamed prefix, etc).
    """
    saved = pyqtSignal(int)   # game_id

    def __init__(self, game, parent=None):
        super().__init__(parent)
        self._game_id = game["id"]
        title = game["title"] or game["display_name"] or game["folder_name"]
        self.setWindowTitle(f"Installation Paths — {title}")
        self.setModal(True)
        self.setMinimumWidth(520)
        self.setStyleSheet(f"QDialog {{ background: {COLORS['surface']}; }}")

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        exe_path     = _safe_get(game, "exe_path", "") or ""
        wine_prefix  = _safe_get(game, "wine_prefix", "") or ""
        install_path = _safe_get(game, "install_path", "") or ""

        if not exe_path or not Path(exe_path).exists():
            warn = _label(
                "⚠  VaultPlay doesn't have a valid executable on record for "
                "this install. Fill in the fields below so it can be launched "
                "and managed normally.", wrap=True)
            warn.setFont(QFont("DM Sans", 10))
            warn.setStyleSheet(
                f"color: {COLORS['accent']}; background: rgba(232,199,106,0.08);"
                " border: none; border-radius: 6px; padding: 8px 10px;")
            root.addWidget(warn)

        self._exe_edit = self._prefix_edit = self._install_edit = None
        for label_text, initial, is_dir in [
            ("Executable (.exe)", exe_path, False),
            ("Wine Prefix Directory", wine_prefix, True),
            ("Install Directory", install_path, True),
        ]:
            lbl = QLabel(label_text.upper())
            lbl.setFont(QFont("DM Mono", 8))
            lbl.setStyleSheet(f"color: {COLORS['text_muted']}; letter-spacing: 1px; {_LABEL_BASE}")
            root.addWidget(lbl)
            row, edit = _browse_row(initial, label_text, is_dir=is_dir)
            root.addWidget(row)
            if label_text.startswith("Executable"):
                self._exe_edit = edit
            elif label_text.startswith("Wine Prefix"):
                self._prefix_edit = edit
            else:
                self._install_edit = edit

        self._status_lbl = _label("")
        self._status_lbl.setWordWrap(True)
        root.addWidget(self._status_lbl)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)
        save_btn = QPushButton("Save")
        save_btn.setStyleSheet(accent_button_style())
        save_btn.clicked.connect(self._on_save)
        btn_row.addWidget(save_btn)
        root.addLayout(btn_row)

    def _on_save(self):
        exe = self._exe_edit.text().strip()
        prefix = self._prefix_edit.text().strip()
        install_path = self._install_edit.text().strip()

        warnings = []
        if exe and not Path(exe).exists():
            warnings.append("executable path doesn't exist")
        if prefix and not Path(prefix).exists():
            warnings.append("Wine prefix path doesn't exist")
        if warnings:
            self._status_lbl.setText("⚠ " + "; ".join(warnings) + " — saved anyway.")
            self._status_lbl.setStyleSheet(f"color: {COLORS['accent']}; {_LABEL_BASE}")

        old_game = db.get_game(self._game_id)
        db.register_manual_install(
            self._game_id, exe_path=exe, wine_prefix=prefix, install_path=install_path)
        self._refresh_launch_data(exe, prefix, old_game)
        self.saved.emit(self._game_id)
        self.accept()

    def _refresh_launch_data(self, new_exe: str, new_prefix: str, old_game):
        """
        The Play button runs the stored launch_cmd, not exe_path — so after
        the exe/prefix changes that command (and the .desktop) must be
        rebuilt, otherwise the old exe keeps launching. If it can't be
        rebuilt, the stale command is cleared so it can't run the wrong thing.
        """
        old_exe = (_safe_get(old_game, "exe_path", "") or "").strip() if old_game else ""
        old_prefix = (_safe_get(old_game, "wine_prefix", "") or "").strip() if old_game else ""
        old_cmd = (_safe_get(old_game, "launch_cmd", "") or "").strip() if old_game else ""
        changed = (new_exe != old_exe) or (new_prefix != old_prefix)

        if new_exe and Path(new_exe).exists() and (changed or not old_cmd):
            game = db.get_game(self._game_id)
            version = _detect_current_proton_value(game)
            result = install_mod.regenerate_launch(
                self._game_id, version, ignore_shortcuts=True)
            if result.get("success"):
                return
            log.warning("regenerate_launch after path change failed: %s",
                        result.get("error"))
            db.update_install_fields(
                self._game_id, launch_cmd="", launch_cwd="", desktop_path="")
            QMessageBox.warning(
                self, "Launch command not updated",
                f"Paths were saved, but the launch command couldn't be "
                f"rebuilt:\n{result.get('error')}\n\nThe old command was "
                "cleared so it can't run the wrong file. Try Manage Install → Apply.")
        elif changed and old_cmd:
            db.update_install_fields(
                self._game_id, launch_cmd="", launch_cwd="", desktop_path="")


# ── Section box (mirrors ui/install/install_dialog.py's SectionBox styling) ──────────


# ── Manage Install dialog: Proton/Wine + Redistributables, one page ──────────
# Per user preference: NOT tabbed — both sections stacked on one scrollable
# page with a single combined Apply, matching install_dialog.py's layout
# style. Unlike InstallDialog, this deliberately omits install type, Wine
# prefix path, and the cleanup-tmp toggle — none of that is relevant once a
# game is already installed; those live in InstallPathsDialog / are simply
# not applicable here.

def _detect_current_proton_value(game) -> str:
    """
    Figure out which installed-version 'value' key this game is ACTUALLY
    running with right now, for defaulting the picker. Priority:
      1. installs.proton_version, if this install was made/changed after
         that column existed and got recorded.
      2. Parsed out of the stored launch_cmd (installs made before the
         column existed still have a launch_cmd encoding the real binary).
      3. default_proton_version setting.
      4. "" — caller falls back to combo index 0, but this should be rare.
    Never silently defaults to whatever sorts first without at least
    attempting 1-3 — that's what produced the "looks like System Wine but
    isn't really" bug.
    """
    stored = (_safe_get(game, "proton_version", "") or "").strip()
    if stored:
        return stored

    launch_cmd = _safe_get(game, "launch_cmd", "") or ""
    wine_bin = install_mod.parse_wine_bin_from_cmd(launch_cmd)
    detected = protondb_mod.find_version_value_for_binary(wine_bin)
    if detected:
        return detected

    return db.get_setting("default_proton_version", "")


def _currently_applied_redists(game_id: int, wine_prefix: str) -> set:
    """Read the installed verbs, excluding unverified requests and failures."""
    if wine_prefix and Path(wine_prefix).exists():
        return set(install_mod.normalize_redists(
            list(install_mod.get_installed_redists(Path(wine_prefix)))))
    return set()


class _ManageApplyWorker(QThread):
    """
    Runs both actions in sequence on a background thread: rewrites the
    launch command for the selected Proton/Wine version, then (re)installs
    the selected redistributables. Combined into one worker so a single
    Apply click on the single-page dialog produces one status result
    instead of the caller juggling two separate async operations.
    """
    stage    = pyqtSignal(str)   # short status text, shown live in the dialog
    finished = pyqtSignal(dict)  # {"launch": {...}, "redist": {...}}

    def __init__(self, game_id: int, proton_version: str,
                 redists: list | None, force: bool, launch_options: dict):
        super().__init__()
        self._game_id = game_id
        self._proton_version = proton_version
        self._redists = redists
        self._force = force
        self._launch_options = launch_options

    def run(self):
        launch_result = {}
        redist_result = {"skipped": True}
        try:
            self.stage.emit("Applying launch options…")
            launch_result = install_mod.regenerate_launch(
                self._game_id, self._proton_version, launch_options=self._launch_options)
            if launch_result.get("success") and self._redists is not None:
                self.stage.emit("Installing redistributables…")
                redist_result = install_mod.rerun_redists(
                    self._game_id, self._redists, force=self._force,
                    progress_cb=lambda stage, pct, msg: self.stage.emit(msg))
        except Exception as exc:
            log.exception("Manage Install failed")
            if launch_result:
                redist_result = {"success": False, "error": str(exc)}
            else:
                launch_result = {"success": False, "error": str(exc)}
        self.finished.emit({"launch": launch_result, "redist": redist_result})


class ManageInstallDialog(QDialog):
    """Edit a PC game's runner, dependencies and launch options together."""
    changed = pyqtSignal(int)   # game_id

    def __init__(self, game, parent=None):
        super().__init__(parent)
        self._game_id = game["id"]
        self._worker: _ManageApplyWorker | None = None

        title = game["title"] or game["display_name"] or game["folder_name"]
        self.setWindowTitle(f"Manage Install — {title}")
        self.setModal(True)
        # Resizable: the user can widen it; content wraps/shrinks instead of clipping.
        self.setMinimumWidth(480)
        self.resize(820, 700)
        self.setStyleSheet(f"QDialog {{ background: {COLORS['surface']}; }}")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._game = dict(game)
        heading = QLabel(f"Manage Install   /   {title}")
        heading.setTextFormat(Qt.TextFormat.PlainText)
        heading.setStyleSheet("font-size: 21px; font-weight: 700; padding: 18px 24px; background: transparent;")
        root.addWidget(heading)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        def tab(label, panel):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            body = QWidget()
            body_l = QVBoxLayout(body)
            body_l.setContentsMargins(20, 12, 20, 12)
            body_l.addWidget(panel)
            body_l.addStretch()
            scroll.setWidget(body)
            self.tabs.addTab(scroll, label)

        # ── Proton / Wine Version ─────────────────────────────────────────────
        current = _detect_current_proton_value(game)
        versions = protondb_mod.get_versions_for_ui()

        # ProtonDB community-recommendation data — same source install_dialog.py
        # uses to mark its top-voted pick. Loaded here too so Manage Install's
        # picker isn't a flat, unranked list — the recommended version should
        # be just as visible when changing it later as it was at first install.
        self._version_counts, self._sample_size, self._top_canonical = protondb_mod.recommendations(game)

        matched_label = next((lbl for lbl, val in versions if val == current), "")
        tier = _safe_get(game, "protondb_tier", "") or ""
        reports = _safe_get(game, "protondb_reports", 0) or 0
        sub_parts = []
        if tier:
            tier_label, _ = protondb_mod.tier_display(tier)
            sub_parts.append(f"ProtonDB: {tier_label} ({reports} reports)")
        if matched_label:
            sub_parts.append(f"currently: {matched_label}")

        proton_box = SectionBox("Proton / Wine Version",
                                subtitle="  ·  ".join(sub_parts) or None)
        self.proton_combo = NoScrollComboBox()
        # Long version names must not force the dialog wider than the screen.
        self.proton_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.proton_combo.setMinimumContentsLength(16)
        self.proton_combo.setFont(QFont("DM Sans", 11))
        if not versions:
            self.proton_combo.addItem("No versions found — install via ProtonUp-Qt", "")
        else:
            for i, (label, value) in enumerate(versions):
                canonical = protondb_mod.canonical_for_value(value, self._version_counts)
                count = self._version_counts.get(canonical, 0) if canonical else 0
                is_top = bool(canonical) and canonical == self._top_canonical and count > 0
                if is_top:
                    display = f"{label}  ·  {count} reports  ✦"
                elif count:
                    display = f"{label}  ·  {count} reports"
                else:
                    display = label
                self.proton_combo.addItem(display, value)
                if is_top:
                    self.proton_combo.setItemData(
                        i, QColor("#e8c76a"), Qt.ItemDataRole.ForegroundRole)
            idx = self.proton_combo.findData(current)
            if idx >= 0:
                self.proton_combo.setCurrentIndex(idx)
        proton_box.add(self.proton_combo)

        # Note line under the combo — mirrors install_dialog.py's proton_note:
        # green "Most reported by the community…" when the current selection
        # IS the top pick, muted "N reports · top choice has M" otherwise,
        # hidden entirely when there's no report data for the selection at all.
        self.proton_note = QLabel("")
        self.proton_note.setFont(QFont("DM Sans", 10))
        self.proton_note.setWordWrap(True)
        proton_box.add(self.proton_note)
        self._update_proton_note()

        if summary := protondb_mod.layer_summary(game):
            detail = proton_box.add(QLabel(summary))
            detail.setWordWrap(True)
        from ui.install.compatibility_dialog import open_report
        reports = proton_box.add(QPushButton("Compatibility reports…"))
        reports.clicked.connect(lambda: open_report(self, self._game))
        tab("Runner", proton_box)

        # ── Redistributables ─────────────────────────────────────────────────
        applied = _currently_applied_redists(self._game_id, _safe_get(game, "wine_prefix", ""))
        try:
            failed_prev = set(install_mod.normalize_redists(
                json.loads(_safe_get(game, "redists_failed") or "[]")))
        except (TypeError, ValueError):
            failed_prev = set()
        wanted = set(install_mod.normalize_redists(
            db.get_install_redists(self._game_id))) | failed_prev
        self._wanted = wanted
        missing = {v for v in wanted if v in COMMON_REDISTS and v not in applied}

        redist_sub = f"{len(applied & set(COMMON_REDISTS))} applied"
        if missing:
            redist_sub += f"  ·  {len(missing)} absent from the Winetricks record"
        redist_box = SectionBox("Dependencies")
        self.dependency_note = redist_box.add(QLabel(redist_sub))
        self.dependency_note.setWordWrap(True)
        self.check_deps = redist_box.add(QPushButton("Detect missing dependencies"))
        self.check_deps.clicked.connect(lambda: self._detect_dependencies(True))
        self._checks: dict[str, QCheckBox] = {}
        grid_w = QWidget()
        scope_transparent(grid_w, border=True, children=("QCheckBox",))
        grid_l = QHBoxLayout(grid_w)
        grid_l.setContentsMargins(0, 0, 0, 0)
        col1, col2 = QVBoxLayout(), QVBoxLayout()
        col1.setSpacing(4)
        col2.setSpacing(4)
        for i, verb in enumerate(COMMON_REDISTS):
            is_applied = verb in applied
            is_missing = verb in missing
            suffix = ("   ✓ applied" if is_applied
                      else "   · unverified" if is_missing else "")
            cb = QCheckBox(verb + suffix)
            cb.setFont(QFont("DM Mono", 10))
            cb.setChecked(is_applied)
            color = ("#4ade80" if is_applied
                     else COLORS['danger'] if is_missing else COLORS['text_dim'])
            cb.setStyleSheet(f"color: {color};")
            self._checks[verb] = cb
            (col1 if i % 2 == 0 else col2).addWidget(cb)
        grid_l.addLayout(col1)
        grid_l.addLayout(col2)
        redist_box.add(grid_w)

        self._applied_redists = applied.intersection(self._checks)
        self._dependency_controls = grid_w
        self.force_check = QCheckBox("Force reinstall changes (even if already installed)")
        self.force_check.setFont(QFont("DM Sans", 10))
        self.force_check.setChecked(False)
        redist_box.add(self.force_check)
        tab("Dependencies", redist_box)

        # ── Launch Options ───────────────────────────────────────────────────
        launch_opts_box = SectionBox("Launch Options")
        self.launch_opts = LaunchOptionsSection(self._game_id)
        self.launch_opts.set_is_proton(
            protondb_mod.uses_proton(self.proton_combo.currentData()))
        self.launch_opts.set_engine(_safe_get(game, "engine"))
        self.launch_opts.reset_done.connect(self._on_launch_opts_reset)
        launch_opts_box.add(self.launch_opts)
        tab("Launch Options", launch_opts_box)

        self.proton_combo.currentIndexChanged.connect(self._on_proton_combo_changed)

        self._status_lbl = _label("")
        self._status_lbl.setWordWrap(True)
        self._status_lbl.setMargin(8)
        root.addWidget(self._status_lbl)

        # ── Footer ────────────────────────────────────────────────────────────
        footer = QWidget()
        footer.setStyleSheet(
            f"background: {COLORS['surface']}; border-top: 1px solid {COLORS['border']};")
        foot_l = QHBoxLayout(footer)
        foot_l.setContentsMargins(20, 12, 20, 12)
        foot_l.setSpacing(10)
        foot_l.addStretch()

        self.close_btn = QPushButton("Close")
        self.close_btn.clicked.connect(self.accept)
        foot_l.addWidget(self.close_btn)

        self.apply_btn = QPushButton("Apply changes")
        self.apply_btn.setStyleSheet(accent_button_style())
        self.apply_btn.clicked.connect(self._on_apply)
        foot_l.addWidget(self.apply_btn)
        root.addWidget(footer)

        if self._game.get("steam_app_id"):
            self._detect_dependencies(False)

    def reject(self):
        if not self._worker or not self._worker.isRunning():
            super().reject()

    def _detect_dependencies(self, explain):
        from install import install_checks
        from ui.background import submit
        self._explain = explain
        self.check_deps.setEnabled(False)
        self.dependency_note.setText("Checking dependency records…")
        game = self._game

        def detect():
            hints = install_checks.dependencies(game)
            actual = _currently_applied_redists(game["id"], _safe_get(game, "wine_prefix", ""))
            return hints, actual

        submit(detect, self._dependencies_ready)

    def _dependencies_ready(self, result, error):
        self.check_deps.setEnabled(True)
        if error:
            self.dependency_note.setText(f"Dependency lookup failed — {error}")
            return
        (suggested, source), applied = result
        # Update untouched controls when an external tool edited the prefix.
        for verb, cb in self._checks.items():
            if cb.isChecked() == (verb in self._applied_redists):
                cb.setChecked(verb in applied)
        self._applied_redists = applied.intersection(self._checks)
        missing = ((set(suggested) | self._wanted) & self._checks.keys()) - self._applied_redists
        for verb, cb in self._checks.items():
            installed = verb in self._applied_redists
            cb.setText(verb + ("   ✓ applied" if installed else "   · suggested" if verb in missing else ""))
            color = "installed" if installed else "accent" if verb in missing else "text_dim"
            cb.setStyleSheet(f"color: {COLORS[color]};")
        self.dependency_note.setText(
            f"{source} · {len(missing)} suggestions absent from the Winetricks record. "
            "Other installers may already supply these. Select items to install.")
        if missing and self._explain:
            from ui.install.dependency_help import offer
            offer(self, self._game, missing, "Suggested dependencies absent from the Winetricks record")

    def _on_proton_combo_changed(self, _index: int):
        self.launch_opts.set_is_proton(
            protondb_mod.uses_proton(self.proton_combo.currentData()))
        self._update_proton_note()

    def _update_proton_note(self):
        """
        Sync the community-recommendation note under the Proton/Wine combo
        with whatever is currently selected — mirrors
        install_dialog.InstallDialog._on_proton_selection_changed(), minus
        the "not installed" branch (every item here is already installed).
        """
        value = self.proton_combo.currentData()
        if not value:
            self.proton_note.setText("")
            self.proton_note.setVisible(False)
            return

        canonical = protondb_mod.canonical_for_value(value, self._version_counts)
        count = self._version_counts.get(canonical, 0) if canonical else 0

        if canonical and canonical == self._top_canonical and count:
            count_str = (f"{count} of {self._sample_size} most recent reports"
                        if self._sample_size else f"{count} reports")
            text  = f"Most reported by the community  ·  {count_str}"
            color = "#4ade80"
        elif count:
            top_count = self._version_counts.get(self._top_canonical, 0) if self._top_canonical else 0
            if self._sample_size:
                text = (f"{count} of {self._sample_size} most recent reports  ·  "
                        f"top choice has {top_count} reports")
            else:
                text = f"{count} reports  ·  top choice has {top_count} reports"
            color = COLORS["text_muted"]
        else:
            text = ""
            color = COLORS["text_muted"]

        self.proton_note.setText(text)
        self.proton_note.setStyleSheet(f"color: {color}; {_LABEL_BASE}")
        self.proton_note.setVisible(bool(text))

    def _on_launch_opts_reset(self):
        self._status_lbl.setText(
            "Launch options reset — click Apply to save and regenerate the launcher.")
        self._status_lbl.setStyleSheet(f"color: {COLORS['accent']}; {_LABEL_BASE}")

    def _on_apply(self):
        proton_value = self.proton_combo.currentData()
        if not proton_value:
            self._status_lbl.setText("No Proton/Wine version selected.")
            self._status_lbl.setStyleSheet(f"color: {COLORS['danger']}; {_LABEL_BASE}")
            return

        selected_redists = [v for v, cb in self._checks.items() if cb.isChecked()]

        try:
            options = self.launch_opts.validated_options()
        except ValueError as exc:
            self._status_lbl.setText(str(exc))
            self._status_lbl.setStyleSheet(f"color: {COLORS['danger']}; {_LABEL_BASE}")
            return

        # A launch-only edit must not run winetricks or rewrite the dependency list.
        if not self.force_check.isChecked() and set(selected_redists) == self._applied_redists:
            selected_redists = None
        self._dependency_controls.setEnabled(False)
        self.force_check.setEnabled(False)
        self.launch_opts.setEnabled(False)
        self.proton_combo.setEnabled(False)
        self.apply_btn.setEnabled(False)
        self.close_btn.setEnabled(False)
        self._status_lbl.setText("Applying…")
        self._status_lbl.setStyleSheet(f"color: {COLORS['text_muted']}; {_LABEL_BASE}")

        self._worker = _ManageApplyWorker(
            self._game_id, proton_value, selected_redists, self.force_check.isChecked(), options)
        self._worker.stage.connect(self._on_stage)
        self._worker.finished.connect(self._on_done)
        from core.qt_threads import keep_until_finished
        keep_until_finished(self._worker).start()

    def _on_stage(self, message: str):
        self._status_lbl.setText(message)
        self._status_lbl.setStyleSheet(f"color: {COLORS['text_muted']}; {_LABEL_BASE}")

    def _on_done(self, result: dict):
        self.apply_btn.setEnabled(True)
        self.close_btn.setEnabled(True)
        self._dependency_controls.setEnabled(True)
        self.force_check.setEnabled(True)
        self.launch_opts.setEnabled(True)
        self.proton_combo.setEnabled(True)

        launch_result = result.get("launch", {})
        redist_result = result.get("redist", {})
        parts = []
        is_error = False

        if launch_result.get("success"):
            parts.append("✓ Proton/Wine + launch options applied")
        else:
            is_error = True
            parts.append(f"✗ Proton/Wine: {launch_result.get('error', 'failed')}")

        if redist_result.get("skipped"):
            pass
        elif redist_result.get("success"):
            failed = redist_result.get("failed") or []
            if failed:
                parts.append("⚠ Redistributables failed: " + ", ".join(failed))
            else:
                self._applied_redists = {v for v, cb in self._checks.items() if cb.isChecked()}
                parts.append("✓ Redistributables applied")
        else:
            is_error = True
            parts.append(f"✗ Redistributables: {redist_result.get('error', 'failed')}")

        self._status_lbl.setText("   ".join(parts))
        self._status_lbl.setStyleSheet(
            f"color: {COLORS['danger'] if is_error else '#4ade80'}; {_LABEL_BASE}")
        if not redist_result.get("skipped"):
            self._detect_dependencies(False)
        self.changed.emit(self._game_id)


# ── Cogwheel button + menu ────────────────────────────────────────────────────

class CogwheelButton(QPushButton):
    """
    Small icon button that builds and shows the Cogwheel Menu for the
    currently-loaded game. Caller (game_detail.py) is responsible for
    calling set_game() whenever the displayed game changes, and for
    reloading the page when game_changed fires.
    """
    game_changed = pyqtSignal(int)   # game_id — something was modified, reload
    # Cogwheel → "Launch with Debug Log". This button has no launch machinery of its
    # own (that lives in game_detail.py's _launch_game()), so it just asks the caller
    # to run it in debug mode — see game_detail.py's _on_debug_launch_requested().
    debug_launch_requested = pyqtSignal(int)   # game_id
    # Cogwheel → "Force Quit". Like debug launch above, this button has no
    # process-killing machinery of its own — MainWindow owns the actual
    # PlaytimeWatcher/proc handle (see Currently Playing Indicator).
    force_quit_requested = pyqtSignal(int)   # game_id

    def __init__(self, parent=None):
        super().__init__("", parent)
        self._game_id: int | None = None
        # Set via set_playing() by GameDetailView, which is told by
        # MainWindow whenever the running-game state changes. Controls
        # whether "Force Quit" appears in the menu at all.
        self._is_playing: bool = False
        self.setFixedSize(38, 38)
        self.setToolTip("Manage install")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
            }}
            QPushButton:hover {{
                border-color: rgba(232,199,106,0.4);
                background: rgba(232,199,106,0.06);
            }}
        """)
        self.clicked.connect(self._show_menu)

    def set_game(self, game_id: int):
        self._game_id = game_id

    def set_playing(self, is_playing: bool):
        self._is_playing = is_playing

    # ── Icon painting (hand-drawn gear, see _GearIcon docstring) ─────────────

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(COLORS["accent"]) if self.underMouse() else QColor(COLORS["text_dim"])

        rim_r     = 6.5   # gear body radius
        hole_r    = 3.0   # punched-out center hole
        tooth_len = 3.0   # how far each tooth sticks out past the rim
        tooth_w   = 4.4   # tooth width
        corner_r  = 1.3   # rounded tooth corners — matches the reference's
                          # soft rounded-tooth look, not sharp/blocky
        n_teeth   = 6

        # Rim + all teeth unioned into one silhouette, then the center hole
        # subtracted out via real boolean path ops — this is what makes it
        # read as a hollow gear (like the reference) instead of a solid
        # blob or, with the wrong proportions, a sun. Using subtracted()
        # rather than painting a background-colored circle over the middle
        # also means the hole is genuinely transparent — it shows whatever
        # is actually behind the button (hover highlight included) instead
        # of a hardcoded fill that could mismatch.
        gear = QPainterPath()
        gear.addEllipse(QRectF(-rim_r, -rim_r, rim_r * 2, rim_r * 2))

        tooth = QPainterPath()
        tooth.addRoundedRect(
            QRectF(-tooth_w / 2, -(rim_r + tooth_len), tooth_w, tooth_len + 1.5),
            corner_r, corner_r)

        for i in range(n_teeth):
            t = QTransform()
            t.rotate(360 / n_teeth * i)
            gear = gear.united(t.map(tooth))

        hole = QPainterPath()
        hole.addEllipse(QRectF(-hole_r, -hole_r, hole_r * 2, hole_r * 2))
        gear = gear.subtracted(hole)

        p.translate(self.width() / 2, self.height() / 2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(color))
        p.drawPath(gear)
        p.end()

    # ── Menu construction ────────────────────────────────────────────────────

    def _show_menu(self):
        if self._game_id is None:
            return
        game = db.get_game(self._game_id)
        if not game or not game["is_installed"]:
            return  # per spec: cogwheel never shows for uninstalled games

        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                padding: 4px 0;
                color: {COLORS['text']};
            }}
            QMenu::item {{ padding: 7px 20px 7px 14px; font-size: 12px; }}
            QMenu::item:selected {{ background: {COLORS['surface3']}; border-radius: 4px; }}
            QMenu::separator {{ height: 1px; background: {COLORS['border']}; margin: 3px 8px; }}
        """)

        exe_path = (game["exe_path"] or "").strip()
        wine_prefix = (game["wine_prefix"] or "").strip()
        is_detected = bool(exe_path and Path(exe_path).exists())

        if not is_detected:
            warn_action = menu.addAction("⚠  Not fully set up — fix paths…")
            warn_action.triggered.connect(lambda: self._open_install_paths(game))
            menu.addSeparator()

        if wine_prefix and Path(wine_prefix).exists():
            manage_action = menu.addAction("Manage Install…  (Proton, Redistributables)")
            manage_action.setEnabled(not self._is_playing)
            manage_action.triggered.connect(lambda: self._open_manage_install(game))
            detect_action = menu.addAction("Detect Executable…")
            detect_action.triggered.connect(lambda: self._detect_executable(game))

        # "Launch with Debug Log" — only shown when a Play button would actually be
        # available (same is_detected gate game_detail.py uses to show/hide Launch),
        # since there's nothing to debug-launch otherwise. Separate from the normal
        # Play button — this is the only path that captures stdout/stderr to a log
        # file. Normal Play only reports missing libraries. See debug_launch.py.
        if is_detected:
            debug_launch_action = menu.addAction("🐞  Launch with Debug Log")
            debug_launch_action.setEnabled(not self._is_playing)
            debug_launch_action.triggered.connect(
                lambda: self.debug_launch_requested.emit(self._game_id))

        # "Force Quit" — only shown while this specific game is currently
        # running (Currently Playing Indicator). Killing the tracked
        # process is enough; the PlaytimeWatcher already blocked waiting
        # on it detects the exit and records the session exactly as a
        # normal quit would — see playtime.PlaytimeWatcher.request_kill().
        if self._is_playing:
            force_quit_action = menu.addAction("⛔  Force Quit")
            force_quit_action.triggered.connect(
                lambda: self.force_quit_requested.emit(self._game_id))
            menu.addSeparator()

        folder_action = menu.addAction("Open in File Manager")
        folder_action.setEnabled(bool(game["install_path"]))
        folder_action.triggered.connect(lambda: self._open_folder(game))

        # ── Save Files section — only when Save Backup is enabled ────────────
        if db.get_setting("save_backup_enabled", "false") == "true":
            menu.addSeparator()
            save_menu = menu.addMenu("Save Files")
            self._build_save_files_menu(save_menu, game)

        menu.addSeparator()
        paths_action = menu.addAction("Set Executable / Prefix / Install Paths…")
        paths_action.triggered.connect(lambda: self._open_install_paths(game))

        # Launch Options now lives inside Manage Install, above.
        # Launch with Debug Log and Force Quit are both wired in above.

        menu.exec(self.mapToGlobal(QPoint(0, self.height() + 4)))

    def _build_save_files_menu(self, save_menu: QMenu, game):
        game_id = game["id"]
        save_paths = db.get_save_paths(game_id)
        source_path = save_paths.get("save_source_path")
        save_path   = save_paths.get("save_path")
        diag = save_backup.diagnose_source_path(source_path, save_path)

        profiles = save_menu.addAction("Save profiles…")
        profiles.setEnabled(not self._is_playing)
        profiles.triggered.connect(lambda: self.open_profiles(game))
        backup_action = save_menu.addAction(
            "Back Up Save Now…" if diag == "unset" else "Re-Link Save Location…")
        backup_action.setEnabled(not self._is_playing)
        backup_action.triggered.connect(lambda: self._manual_backup_save(game))

        relink_action = save_menu.addAction("Relink to Backup")
        relink_action.setEnabled(not self._is_playing and diag in ("missing", "plain_folder", "wrong_symlink"))
        relink_action.triggered.connect(lambda: self._relink_save(game, source_path, save_path))

        restore_action = save_menu.addAction("Restore from Backup…")
        restore_action.setEnabled(not self._is_playing)
        restore_action.triggered.connect(lambda: self._restore_from_backup(game))

        history = save_menu.addAction("Save history…")
        history.setEnabled(bool(save_path) and not self._is_playing)
        history.triggered.connect(lambda: self.open_profiles(game, history=True))

        open_action = save_menu.addAction("Open Save Backup Directory")
        open_action.setEnabled(bool(save_path and Path(save_path).exists()))
        open_action.triggered.connect(lambda: self._open_path(save_path))

    # ── Action handlers ──────────────────────────────────────────────────────

    def open_profiles(self, game, history=False):
        from saves import save_profiles
        from ui.saves.save_profiles_dialog import SaveProfilesDialog
        from ui.saves.save_history_dialog import SaveHistoryDialog

        if not game or self._is_playing:
            return
        gid = game["id"]
        if db.get_setting("save_backup_enabled", "false") != "true":
            root = db.get_setting("save_backup_root", str(Path.home() / "Documents" / "Game Saves"))
            if QMessageBox.question(self, "Enable Save Backup",
                    f"Profiles use Save Backup. Enable it for VaultPlay?\n\nBackup location\n{root}\n\n"
                    "You can change the location in Settings → Paths before continuing.",
                    defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
            db.set_setting("save_backup_enabled", "true")
            settings = getattr(self.window(), "settings_view", None)
            if settings:
                settings._widgets["save_backup_enabled"].setChecked(True)
        if not db.get_save_paths(gid)["save_path"]:
            if QMessageBox.question(self, "Link your current save",
                    "Select the folder containing this game's current saves. VaultPlay will back it up "
                    "and keep it as your original profile. Choose the folder now?",
                    defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
            self._manual_backup_save(game)
            if not db.get_save_paths(gid)["save_path"]:
                return
        try:
            if history:
                entry = next(row for row in save_profiles.profiles(gid) if row["active"])
                dialog = SaveHistoryDialog(entry["path"], self, profile=entry, game_id=gid)
            else:
                dialog = SaveProfilesDialog(game, self)
            dialog.exec()
            if getattr(dialog, "changed", False):
                self.game_changed.emit(gid)
            dialog.deleteLater()
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Save profiles", str(exc))

    def _detect_executable(self, game):
        """Re-diff the Wine prefix against the baseline recorded when it was
        created and offer the exes that have appeared since (e.g. after a
        downloader-style installer fetched the real client)."""
        from ui.install.exe_picker_dialog import ExePickerDialog
        prefix_path = Path(game["wine_prefix"])
        actual = prefix_path / "pfx" if (prefix_path / "pfx").is_dir() else prefix_path
        baseline = install_mod.load_prefix_baseline(prefix_path.name)
        candidates = []
        intro = ""
        if baseline is None:
            intro = ("No install baseline was recorded for this prefix (it was "
                     "created before this feature, or outside VaultPlay), so "
                     "there's nothing to compare against. Browse for the exe.")
        else:
            candidates = install_mod.find_new_prefix_exes(actual, baseline)
            if not candidates:
                intro = ("No new executables have appeared in this prefix since "
                         "it was created. If a launcher is still downloading "
                         "the game, let it finish and try again — or browse.")
        start = str(actual / "drive_c") if (actual / "drive_c").exists() else ""
        dlg = ExePickerDialog(candidates, start_dir=start, intro=intro, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.selected_path():
            return
        result = install_mod.apply_detected_exe(game["id"], dlg.selected_path())
        if result.get("success"):
            QMessageBox.information(
                self, "Detect Executable", "✓ Executable set and launch command rebuilt.")
            self.game_changed.emit(game["id"])
        else:
            QMessageBox.warning(
                self, "Detect Executable", f"Couldn't apply it:\n{result.get('error')}")

    def _open_install_paths(self, game):
        dlg = InstallPathsDialog(game, parent=self)
        dlg.saved.connect(self.game_changed)
        dlg.exec()

    def _open_manage_install(self, game):
        dlg = ManageInstallDialog(game, parent=self)
        dlg.changed.connect(self.game_changed)
        dlg.exec()

    def _open_folder(self, game):
        install_path = (game["install_path"] or "").strip()
        if not install_path or not Path(install_path).exists():
            QMessageBox.information(
                self, "Open Folder",
                "Install folder not found. It may have been moved or deleted.")
            return
        self._open_path(install_path)

    def _open_path(self, path: str):
        if not path:
            return
        try:
            subprocess.Popen(["xdg-open", path])
        except Exception as e:
            QMessageBox.warning(self, "Open Folder", f"Could not open folder:\n{e}")

    def _manual_backup_save(self, game):
        """
        Manual variant of Save Backup's Flow 1 — the user points VaultPlay
        directly at the folder holding saves (inside the Wine prefix)
        instead of waiting for the automatic post-play detection to fire.
        Reuses move_and_link()'s conflict handling so this can never
        silently clobber an existing backup, same guarantee the automatic
        flow gives.

        Also runs the Achievements/Stats/Leaderboards Auto-Backup sync
        (save_backup.sync_extra_files() — the same shared implementation
        MainWindow._sync_save_extras() calls after every play session)
        unconditionally, before the folder picker even opens. "Back Up
        Save Now" is the one explicit "check my backups" moment for this
        game — there's no reason to make the user wait for a full play
        session to end just to pick up an achievements file that's
        already sitting there. Runs regardless of what happens with the
        folder picker below, including if the user cancels it.
        """
        game_id = game["id"]
        wine_prefix = (game["wine_prefix"] or "").strip()
        if not wine_prefix or not Path(wine_prefix).exists():
            QMessageBox.warning(self, "Save Files",
                                "Wine prefix not found — set it first.")
            return

        launch_cmd = _safe_get(game, "launch_cmd", "") or ""
        wine_bin = install_mod.parse_wine_bin_from_cmd(launch_cmd)
        actual_prefix = install_mod._resolve_actual_prefix(Path(wine_prefix), wine_bin)
        start_dir = str(actual_prefix / "drive_c") if (actual_prefix / "drive_c").exists() \
            else str(actual_prefix)

        linked_extras = save_backup.sync_extra_files(game_id)

        chosen = QFileDialog.getExistingDirectory(
            self, "Select the folder containing this game's save files", start_dir)
        if not chosen:
            if linked_extras:
                names = ", ".join(p.name for p in linked_extras)
                QMessageBox.information(
                    self, "Save Files", f"✓ Also auto-backed up: {names}")
                self.game_changed.emit(game_id)
            return

        save_root = Path(db.get_setting(
            "save_backup_root", str(Path.home() / "Documents" / "Game Saves")))

        try:
            canonical = save_backup.move_and_link(Path(chosen), save_root, game["folder_name"], game_id=game_id)
        except save_backup.SaveMoveConflict as e:
            box = QMessageBox(self)
            box.setWindowTitle("Save Files")
            box.setText("You already have a backed-up save for this game.")
            box.setInformativeText(
                f"Backup: {e.canonical_path}\n\n"
                "Use your existing backup (the folder you picked is linked to it), "
                "or replace the backup with what's in the folder you picked? "
                "Whichever you don't choose is kept in a “_replaced” folder.")
            use_btn = box.addButton("Use My Existing Backup", QMessageBox.ButtonRole.AcceptRole)
            rep_btn = box.addButton("Replace Backup", QMessageBox.ButtonRole.DestructiveRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(use_btn)
            box.exec()
            clicked = box.clickedButton()
            if clicked == use_btn:
                from saves import save_restore
                r = save_restore.adopt_existing_backup(game_id, game["folder_name"], Path(chosen), save_root)
                if r.get("ok"):
                    QMessageBox.information(self, "Save Files", "✓ Linked to your existing backup.")
                    self.game_changed.emit(game_id)
                else:
                    QMessageBox.warning(self, "Save Files", f"Restore failed:\n{r.get('error')}")
                return
            if clicked != rep_btn:
                return
            try:
                canonical = save_backup.move_and_link(
                    Path(chosen), save_root, game["folder_name"], overwrite_confirmed=True, game_id=game_id)
            except Exception as e2:
                QMessageBox.warning(self, "Save Files", f"Backup failed:\n{e2}")
                return
        except Exception as e:
            QMessageBox.warning(self, "Save Files", f"Backup failed:\n{e}")
            return

        db.set_save_paths(game_id, save_path=str(canonical), save_source_path=str(chosen))
        from ui.background import submit
        from saves import save_history
        submit(lambda: save_history.snapshot(canonical),
               lambda _, error: QMessageBox.warning(self, "Save history", error) if error else None)
        msg = f"✓ Save backed up to:\n{canonical}"
        if linked_extras:
            names = ", ".join(p.name for p in linked_extras)
            msg += f"\n\nAlso auto-backed up: {names}"
        QMessageBox.information(self, "Save Files", msg)
        self.game_changed.emit(game_id)

    def _restore_from_backup(self, game):
        """Manual trigger for the same restore offer shown before launch."""
        wine_prefix = (game["wine_prefix"] or "").strip()
        if not wine_prefix or not Path(wine_prefix).exists():
            QMessageBox.warning(self, "Save Files", "Wine prefix not found — set it first.")
            return
        wine_bin = install_mod.parse_wine_bin_from_cmd(_safe_get(game, "launch_cmd", "") or "")
        # The offer logic lives on GameDetailView (needs db + dialogs); reuse it.
        host = self.parent()
        while host is not None and not hasattr(host, "_offer_save_restore"):
            host = host.parent()
        if host is None:
            return
        if host._offer_save_restore(game, wine_bin, wine_prefix, manual=True):
            self.game_changed.emit(game["id"])

    def _relink_save(self, game, source_path, save_path):
        if not source_path or not save_path:
            return
        from saves import save_profiles
        try:
            if save_profiles.managed(save_path):
                name = save_profiles.active_name(game["id"])
                if QMessageBox.question(self, "Relink save profile",
                        f"Reconnect “{name}” to the game? Any separate local save folder will "
                        "be moved into the backup drive's _replaced folder for recovery.",
                        defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                    return
                aside = save_profiles.relink(game["id"], source_path, save_path)
                detail = f"\n\nPrevious files kept in\n{aside}" if aside else ""
                QMessageBox.information(self, "Save Files", f"Reconnected “{name}”.{detail}")
                self.game_changed.emit(game["id"])
                return
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Save profile unavailable", str(exc))
            return
        ok = save_backup.repair_link(source_path, save_path)
        if ok:
            QMessageBox.information(self, "Save Files", "✓ Save location relinked.")
            self.game_changed.emit(game["id"])
        else:
            QMessageBox.warning(
                self, "Save Files",
                "Couldn't relink automatically. Check the app log for details.")
