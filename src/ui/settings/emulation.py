"""ui.settings.emulation — Settings page methods (split from settings_view.py, code unchanged)."""


from ui.widgets import scope_transparent
import logging
from pathlib import Path

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QComboBox, QScrollArea, QFileDialog
)
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont

import db
from emulation import platforms
from emulation import emulators
from ui.style import COLORS

log = logging.getLogger(__name__)

from ui.settings.widgets import (ActionButton, FilePathEdit, SectionHeader)

class EmulationPageMixin:
    """Methods for this Settings page; mixed into SettingsView."""

    # ── Emulation ─────────────────────────────────────────────────────────────────────

    def _build_emulation_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Emulation")

        desc = QLabel(
            "One entry per console, shared by every category set to that "
            "platform. Pick which emulator to use — VaultPlay then looks for "
            "it on this computer (PATH, Flatpak, AppImages in Applications / "
            "Downloads / Emulators folders) and fills in the program path. "
            "Choose Custom for anything else; the path can also be a command "
            "such as \"flatpak run <app-id>\". {rom} in the arguments is "
            "replaced with the game's path when it launches. Changes save as "
            "soon as you leave a field."
        )
        desc.setFont(QFont("DM Sans", 11))
        desc.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 12px;")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        bar = QHBoxLayout()
        bar.setSpacing(12)
        self.emu_detect_all_btn = ActionButton("Detect all emulators")
        self.emu_detect_all_btn.setToolTip(
            "Look for every chosen emulator that has no path yet. Paths you "
            "already set are never changed.")
        self.emu_detect_all_btn.clicked.connect(self._emu_detect_all)
        bar.addWidget(self.emu_detect_all_btn)
        self.emu_detect_all_lbl = QLabel("")
        self.emu_detect_all_lbl.setFont(QFont("DM Sans", 10))
        self.emu_detect_all_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.emu_detect_all_lbl.setWordWrap(True)
        bar.addWidget(self.emu_detect_all_lbl, 1)
        layout.addLayout(bar)

        layout.addWidget(SectionHeader("Platforms"))

        self.emu_list_container = QWidget()
        scope_transparent(self.emu_list_container)
        self.emu_list_layout = QVBoxLayout(self.emu_list_container)
        self.emu_list_layout.setContentsMargins(0, 0, 0, 0)
        self.emu_list_layout.setSpacing(10)
        layout.addWidget(self.emu_list_container)

        self._refresh_emulation_list()

        layout.addStretch()
        return scroll

    def _refresh_emulation_list(self):
        while self.emu_list_layout.count():
            item = self.emu_list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for cfg in db.get_all_emulator_configs():
            self.emu_list_layout.addWidget(self._make_emulation_card(cfg))

    @staticmethod
    def _emu_path_status(path: str, inert: bool = False) -> tuple:
        """(text, color) for the status badge. Advisory only - nothing is
        blocked by it. Understands plain paths, commands on PATH and
        'flatpak run <id>'."""
        text, level = emulators.command_status(path, inert)
        color = {"ok": "#4ade80", "warn": COLORS["accent"],
                 "bad": COLORS["danger"]}.get(level, COLORS["text_muted"])
        return text, color

    @staticmethod
    def _emu_args_warning(args: str) -> str:
        if args.strip() and "{rom}" not in args:
            return ("⚠ No {rom} in the arguments — the game's path "
                    "won't be passed to the emulator.")
        if not args.strip():
            return ("⚠ Arguments are empty — the game's path "
                    "won't be passed to the emulator.")
        return ""

    def _make_emulation_card(self, cfg: dict) -> QWidget:
        pid = cfg["platform_type"]
        inert = emulators.is_inert(pid)
        current_id = cfg.get("emulator_id", "") or ""

        card = QWidget()
        card.setObjectName("emuCard")
        card.setStyleSheet(f"""
            QWidget#emuCard {{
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
        title = QLabel(platforms.platform_label(pid))
        title.setFont(QFont("DM Sans", 12, QFont.Weight.Medium))
        title.setStyleSheet(f"color: {COLORS['text']}; background: transparent; border: none;")
        head.addWidget(title)
        head.addStretch()
        status_text, status_color = self._emu_path_status(cfg["emulator_path"], inert)
        status = _plain(QLabel(status_text), status_color)
        head.addWidget(status)
        v.addLayout(head)

        def _row(label_text, widget):
            r = QHBoxLayout()
            r.setSpacing(10)
            r.setContentsMargins(0, 0, 0, 0)
            r.addWidget(_plain(QLabel(label_text), COLORS["text_muted"]))
            r.itemAt(0).widget().setFixedWidth(118)
            r.addWidget(widget, 1)
            v.addLayout(r)

        def _text_edit(value, placeholder=""):
            e = QLineEdit(value)
            e.setFont(QFont("DM Mono", 10))
            e.setPlaceholderText(placeholder)
            e.setStyleSheet(f"color: {COLORS['accent2']};")
            return e

        # Which emulator. The saved choice is set BEFORE the signal is
        # connected, so building the card never writes anything.
        combo = QComboBox()
        combo.setFont(QFont("DM Sans", 10))
        combo.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        for eid, label in emulators.choices_for(pid):
            combo.addItem(label, eid)
        combo.setCurrentIndex(max(0, combo.findData(current_id)))
        _row("Emulator", combo)

        note_text = emulators.choice_note(pid, current_id)
        choice_note = _plain(QLabel(note_text), COLORS["text_muted"], size=10, mono=False)
        choice_note.setWordWrap(True)
        v.addWidget(choice_note)
        # only after it has a parent: a parentless widget made visible becomes
        # its own window for a moment (a small empty "VaultPlay" window on X11)
        choice_note.setVisible(bool(note_text))

        path_edit = FilePathEdit(
            cfg["emulator_path"],
            "Path to the program, or a command like: flatpak run <app-id>")
        detect_btn = ActionButton("Detect")
        detect_btn.setToolTip("Look for the chosen emulator on this computer")
        path_holder = QWidget()
        scope_transparent(path_holder)
        ph = QHBoxLayout(path_holder)
        ph.setContentsMargins(0, 0, 0, 0)
        ph.setSpacing(6)
        ph.addWidget(path_edit, 1)
        ph.addWidget(detect_btn)
        _row("Program", path_holder)

        detect_lbl = _plain(QLabel(""), COLORS["text_muted"], size=10, mono=False)
        detect_lbl.setWordWrap(True)
        detect_lbl.setVisible(False)
        v.addWidget(detect_lbl)

        ui = {"pid": pid, "inert": inert, "combo": combo, "note_lbl": choice_note,
              "path_edit": path_edit, "detect_btn": detect_btn,
              "detect_lbl": detect_lbl, "status": status}
        detect_btn.setEnabled(not inert and emulators.get_entry(pid, current_id) is not None)

        combo.currentIndexChanged.connect(lambda _i, u=ui: self._emu_on_choice(u))
        path_edit.committed.connect(lambda text, u=ui: self._emu_on_path(u, text))
        detect_btn.clicked.connect(
            lambda _=False, u=ui: self._emu_detect_one(u, clear_if_missing=False))

        widgets = [combo, path_edit.edit, path_edit.browse_btn, detect_btn]

        if pid == "ps4":
            pkg_edit = FilePathEdit(cfg["pkg_tool_path"], "Path to ShadPs4Plus PKG Extractor")
            pkg_edit.committed.connect(
                lambda text, p=pid: self._emu_commit(p, "pkg_tool_path", text))
            _row("PKG extractor", pkg_edit)
            widgets += [pkg_edit.edit, pkg_edit.browse_btn]

        # Where this console's games are copied to when installed.
        from emulation import console_games as _cg
        _inst_saved = {"v": _cg.get_platform_install_path(pid)}
        inst_edit = _text_edit(
            _inst_saved["v"], "Default: the install paths in Settings → Paths")
        inst_btn = QPushButton("…")
        inst_btn.setFixedSize(30, 30)
        inst_btn.setFont(QFont("DM Sans", 12))
        inst_btn.setToolTip("Browse…")
        inst_holder = QWidget()
        scope_transparent(inst_holder)
        ih = QHBoxLayout(inst_holder)
        ih.setContentsMargins(0, 0, 0, 0)
        ih.setSpacing(6)
        ih.addWidget(inst_edit, 1)
        ih.addWidget(inst_btn)
        _row("Copy games to", inst_holder)

        def _commit_inst(p=pid, e=inst_edit, st=_inst_saved):
            # editingFinished fires on every focus loss; write only on a change.
            text = e.text().strip()
            if text != st["v"]:
                _cg.set_platform_install_path(p, text)
                st["v"] = text

        def _browse_inst(p=pid, e=inst_edit):
            import os
            cur = os.path.expanduser(e.text().strip())
            start = cur if cur and os.path.isdir(cur) else str(Path.home())
            picked = QFileDialog.getExistingDirectory(
                self, f"Where to copy {platforms.platform_label(p)} games", start)
            if picked:
                e.setText(picked)
                _commit_inst()

        inst_edit.editingFinished.connect(_commit_inst)
        inst_btn.clicked.connect(_browse_inst)

        # Console save backup: the emulator's save folder is moved into the
        # Save Backup location and linked back, like PC game saves.
        from emulation import console_saves as _cs
        from PyQt6.QtWidgets import QMessageBox
        if _cs.supports(pid) and not inert:
            sv_saved = {"v": _cs.get_override(pid)}
            sv_edit = _text_edit(sv_saved["v"], "Detected automatically - or type a folder")
            sv_btn = QPushButton("…")
            sv_btn.setFixedSize(30, 30)
            sv_btn.setFont(QFont("DM Sans", 12))
            sv_btn.setToolTip("Browse…")
            sv_holder = QWidget()
            scope_transparent(sv_holder)
            sh = QHBoxLayout(sv_holder)
            sh.setContentsMargins(0, 0, 0, 0)
            sh.setSpacing(6)
            sh.addWidget(sv_edit, 1)
            sh.addWidget(sv_btn)
            _row("Save folder", sv_holder)
            bk_saved = {"v": _cs.get_backup_override(pid)}
            bk_edit = _text_edit(
                bk_saved["v"],
                f"Default: <Save Backup location>/{_cs.default_backup_label(pid)}")
            _row("Backup folder", bk_edit)

            def _bk_commit(p=pid, e=bk_edit, st=bk_saved):
                text = e.text().strip()
                if text != st["v"]:
                    _cs.set_backup_override(p, text)
                    st["v"] = text
                _sv_refresh()

            bk_edit.editingFinished.connect(_bk_commit)
            widgets.append(bk_edit)
            sv_lbl = _plain(QLabel(""), COLORS["text_muted"], size=9, mono=False)
            sv_lbl.setWordWrap(True)
            v.addWidget(sv_lbl)
            sv_act = ActionButton("Back up && link saves")
            sv_row = QHBoxLayout()
            sv_row.addStretch()
            history = ActionButton("Save history…")
            history.setToolTip("Manual versions of this emulator’s shared save folder")
            sv_row.addWidget(history)
            sv_row.addWidget(sv_act)
            v.addLayout(sv_row)

            def _sv_refresh(p=pid, lbl=sv_lbl, b=sv_act):
                st = _cs.status(p)
                lbl.setText(st["message"])
                ok = st["state"] == "linked"
                lbl.setStyleSheet(
                    f"color: {'#4ade80' if ok else COLORS['text_muted']}; "
                    "background: transparent; border: none;")
                lbl.setVisible(bool(st["message"]))
                b.setEnabled(st["state"] in ("ready", "missing_link", "conflict"))
                history.setEnabled(ok and bool(st["dst"]) and Path(st["dst"]).is_dir())

            def _sv_history():
                from ui.saves.save_history_dialog import SaveHistoryDialog
                state = _cs.status(pid)
                if state["state"] != "linked" or not Path(state["dst"]).is_dir():
                    _sv_refresh()
                    return
                SaveHistoryDialog(state["dst"], self, platform=pid).exec()

            history.clicked.connect(_sv_history)

            def _sv_commit(p=pid, e=sv_edit, st=sv_saved):
                text = e.text().strip()
                if text != st["v"]:
                    _cs.set_override(p, text)
                    st["v"] = text
                _sv_refresh()

            def _sv_browse(p=pid, e=sv_edit):
                import os
                cur = os.path.expanduser(e.text().strip())
                found = _cs.find_save_dir(p)
                start = cur if cur and os.path.isdir(cur) else (
                    str(found[0].parent) if found else str(Path.home()))
                picked = QFileDialog.getExistingDirectory(
                    self, f"{platforms.platform_label(p)} save folder", start)
                if picked:
                    e.setText(picked)
                    _sv_commit()

            def _sv_run(p=pid):
                res = _cs.link(p)
                if res["state"] == "conflict":
                    ans = QMessageBox.question(
                        self, "Save backup",
                        res["message"] + "\n\nKeep the backup and link to it? "
                        "Your current folder is kept next to it, renamed "
                        "(nothing is deleted).")
                    if ans == QMessageBox.StandardButton.Yes:
                        res = _cs.link(p, prefer="backup")
                    else:
                        _sv_refresh()
                        return
                if not res["ok"]:
                    QMessageBox.warning(self, "Save backup", res["message"])
                _sv_refresh()

            sv_edit.editingFinished.connect(_sv_commit)
            sv_btn.clicked.connect(_sv_browse)
            sv_act.clicked.connect(lambda _=False: _sv_run())
            combo.currentIndexChanged.connect(lambda _=0: _sv_refresh())
            _sv_refresh()
            widgets += [sv_edit, sv_btn, sv_act]

        args_edit = _text_edit(cfg["args_template"], "{rom}")
        _row("Arguments", args_edit)
        args_warn = _plain(QLabel(self._emu_args_warning(cfg["args_template"])),
                           COLORS["accent"], size=9, mono=False)
        args_warn.setWordWrap(True)
        v.addWidget(args_warn)
        args_warn.setVisible(bool(args_warn.text()))     # after it has a parent (see above)

        ext_edit = _text_edit(emulators.format_extensions(cfg["rom_extensions"]),
                              ".ext, .ext")
        _row("ROM file types", ext_edit)
        widgets += [args_edit, ext_edit]

        args_edit.editingFinished.connect(
            lambda p=pid, e=args_edit, w=args_warn: self._emu_on_args(p, e, w))
        ext_edit.editingFinished.connect(
            lambda p=pid, e=ext_edit: self._emu_on_extensions(p, e))

        note = emulators.platform_note(pid)
        if note:
            note_lbl = _plain(QLabel(note), COLORS["text_muted"], size=10, mono=False)
            note_lbl.setWordWrap(True)
            v.addWidget(note_lbl)

        if not inert:
            reset_row = QHBoxLayout()
            reset_row.addStretch()
            reset_btn = ActionButton("Reset arguments && file types")
            reset_btn.clicked.connect(
                lambda _=False, p=pid, a=args_edit, e=ext_edit, w=args_warn:
                    self._emu_reset_defaults(p, a, e, w))
            reset_row.addWidget(reset_btn)
            v.addLayout(reset_row)
            widgets.append(reset_btn)

        if inert:
            for w in widgets:
                w.setEnabled(False)

        return card

    def _emu_commit(self, pid: str, field: str, value) -> bool:
        """Write one emulator_config field, but only if it actually changed.
        Returns True if something was written."""
        cfg = db.get_emulator_config(pid)
        if cfg is None:
            return False
        if field == "rom_extensions":
            new = emulators.parse_extensions(value)
        else:
            new = (value or "").strip()
        if cfg.get(field) == new:
            return False
        db.set_emulator_config(pid, **{field: new})
        return True

    def _emu_refresh_status(self, ui):
        text, color = self._emu_path_status(ui["path_edit"].text.strip(), ui["inert"])
        ui["status"].setText(text)
        ui["status"].setStyleSheet(
            f"color: {color}; background: transparent; border: none;")

    def _emu_set_detect_msg(self, ui, text: str, ok: bool):
        lbl = ui["detect_lbl"]
        lbl.setText(text)
        lbl.setStyleSheet(
            f"color: {'#4ade80' if ok else COLORS['accent']}; "
            "background: transparent; border: none;")
        lbl.setVisible(bool(text))

    def _emu_on_path(self, ui, text):
        self._emu_commit(ui["pid"], "emulator_path", text)
        self._emu_refresh_status(ui)
        ui["detect_lbl"].setVisible(False)

    def _emu_on_choice(self, ui):
        """The user picked a different emulator: save it, then look for it."""
        pid = ui["pid"]
        eid = ui["combo"].currentData() or ""
        if not self._emu_commit(pid, "emulator_id", eid):
            return
        note = emulators.choice_note(pid, eid)
        ui["note_lbl"].setText(note)
        ui["note_lbl"].setVisible(bool(note))
        is_catalog = emulators.get_entry(pid, eid) is not None
        ui["detect_btn"].setEnabled(is_catalog and not ui["inert"])
        if not is_catalog:
            # "Not chosen" / "Custom": nothing to look for; keep whatever path is set.
            ui["detect_lbl"].setVisible(False)
            return
        # The old path belonged to the previous emulator, so replace it with
        # what we find - or clear it if we find nothing.
        self._emu_detect_one(ui, clear_if_missing=True)

    def _emu_detect_one(self, ui, clear_if_missing: bool):
        pid = ui["pid"]
        cfg = db.get_emulator_config(pid) or {}
        eid = cfg.get("emulator_id", "")
        entry = emulators.get_entry(pid, eid)
        if entry is None:
            return
        from PyQt6.QtWidgets import QApplication
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            emulators.clear_detection_cache()
            found = emulators.detect_emulator(pid, eid)
        finally:
            QApplication.restoreOverrideCursor()
        if found:
            self._emu_commit(pid, "emulator_path", found["command"])
            ui["path_edit"].set_text(found["command"])
            self._emu_set_detect_msg(
                ui, f"Found {entry['name']} ({found['source']}).", True)
        else:
            if clear_if_missing:
                self._emu_commit(pid, "emulator_path", "")
                ui["path_edit"].set_text("")
            self._emu_set_detect_msg(
                ui, f"Couldn't find {entry['name']} automatically. Use Browse…, "
                    "or type its path (Flatpak: flatpak run <app-id>).", False)
        self._emu_refresh_status(ui)

    def _emu_detect_all(self):
        """Fill in the path for every chosen emulator that has none yet.
        A path that is already set is never overwritten."""
        from PyQt6.QtWidgets import QApplication
        found_n, missing, kept = 0, [], 0
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            emulators.clear_detection_cache()
            for cfg in db.get_all_emulator_configs():
                pid = cfg["platform_type"]
                entry = emulators.get_entry(pid, cfg.get("emulator_id", ""))
                if entry is None:
                    continue
                if cfg["emulator_path"].strip():
                    kept += 1
                    continue
                found = emulators.detect_emulator(pid, entry["id"])
                if found:
                    db.set_emulator_config(pid, emulator_path=found["command"])
                    found_n += 1
                else:
                    missing.append(f"{platforms.platform_label(pid)} ({entry['name']})")
        finally:
            QApplication.restoreOverrideCursor()
        self._refresh_emulation_list()
        parts = [f"Found {found_n}."]
        if kept:
            parts.append(f"{kept} already had a path.")
        if missing:
            parts.append("Not found: " + ", ".join(missing) + ".")
        self.emu_detect_all_lbl.setText(" ".join(parts))

    def _emu_on_args(self, pid, edit, warn_lbl):
        self._emu_commit(pid, "args_template", edit.text())
        warn_lbl.setText(self._emu_args_warning(edit.text()))
        warn_lbl.setVisible(bool(warn_lbl.text()))

    def _emu_on_extensions(self, pid, edit):
        self._emu_commit(pid, "rom_extensions", edit.text())
        # Show what was actually stored (lowercased, dots added, de-duplicated).
        tidy = emulators.format_extensions(edit.text())
        if tidy != edit.text():
            edit.setText(tidy)

    def _emu_reset_defaults(self, pid, args_edit, ext_edit, warn_lbl):
        """Put this platform's arguments and ROM file types back to the
        shipped defaults. Does not touch the emulator choice or path."""
        db.set_emulator_config(
            pid,
            args_template=emulators.DEFAULT_ARGS,
            rom_extensions=emulators.default_extensions(pid),
        )
        args_edit.setText(emulators.DEFAULT_ARGS)
        ext_edit.setText(emulators.format_extensions(emulators.default_extensions(pid)))
        warn_lbl.setText("")
        warn_lbl.setVisible(False)
