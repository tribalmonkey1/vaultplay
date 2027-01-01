"""
ui/settings/personal_data_dialog.py — Settings → About → Your Data

Export: tick sections → save a .json. Import: pick a file → see what's in
it → tick sections → merge (personal_data.import_data), then, if installs
were imported, re-create missing Wine prefixes / launchers / saves in the
background (personal_data.restore_installs) with a progress bar.
"""
from __future__ import annotations

import datetime
import logging
from pathlib import Path

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QCheckBox,
    QFileDialog, QMessageBox, QProgressBar
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QFont

from storage import personal_data as pd
from ui.style import COLORS, accent_button_style

log = logging.getLogger(__name__)


def _counts_text(section: str, counts: dict) -> str:
    c = counts.get(section) or {}
    if section == "library":
        return (f"Playtime, completion, favorites, hidden, notes, manual edits — "
                f"{c.get('games', 0)} games · {c.get('tags', 0)} tags · "
                f"{c.get('collections', 0)} collections · {c.get('categories', 0)} categories")
    if section == "settings":
        return f"{c.get('settings', 0)} settings"
    if section == "trackers":
        return f"{c.get('sites', 0)} sites · {c.get('trackers', 0)} trackers"
    if section == "installs":
        return (f"Wine prefixes, Proton, redistributables, emulators — "
                f"{c.get('installs', 0)} installs · {c.get('emulators', 0)} emulators set up")
    return ""


class _RestoreWorker(QThread):
    progress = pyqtSignal(int, int, str)
    finished_report = pyqtSignal(dict)

    def __init__(self, game_ids: list, parent=None, mappings=(), rebuild=(), previous=None):
        super().__init__(parent)
        self._ids = game_ids
        self.mappings, self.rebuild, self.previous = mappings, rebuild, previous

    def run(self):
        try:
            rep = pd.restore_installs(self._ids, progress=self.progress.emit, mappings=self.mappings,
                                      rebuild=self.rebuild, previous=self.previous)
        except Exception as e:
            log.warning("restore_installs failed", exc_info=True)
            rep = {"errors": [str(e)]}
        self.finished_report.emit(rep)


class PersonalDataDialog(QDialog):
    """mode: 'export' | 'import'. After an import, .imported is True and
    .restart_needed says whether the master UI scale changed."""

    def __init__(self, mode: str, parent=None):
        super().__init__(parent)
        self.mode = mode
        self.imported = False
        self.restart_needed = False
        self._data = None
        self._worker = None
        self.setModal(True)
        self.setWindowTitle("Export Your Data" if mode == "export" else "Import Your Data")
        self.setMinimumWidth(620)
        self.setStyleSheet(f"QDialog {{ background: {COLORS['surface']}; }}"
                           f" QLabel, QCheckBox {{ color: {COLORS['text']}; }}")
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(10)
        head = QLabel(self.windowTitle())
        head.setFont(QFont("Rajdhani", 18, QFont.Weight.Bold))
        root.addWidget(head)
        self.sub = QLabel("")
        self.sub.setWordWrap(True)
        self.sub.setFont(QFont("DM Sans", 11))
        self.sub.setStyleSheet(f"color: {COLORS['text_muted']};")
        root.addWidget(self.sub)

        self.checks = {}
        self.counts = {}
        for s in pd.SECTIONS:
            cb = QCheckBox(pd.SECTION_LABELS[s])
            cb.setChecked(True)
            cb.setFont(QFont("DM Sans", 11))
            root.addWidget(cb)
            cnt = QLabel("")
            cnt.setFont(QFont("DM Mono", 9))
            cnt.setWordWrap(True)
            cnt.setStyleSheet(f"color: {COLORS['text_muted']}; padding-left: 26px;")
            root.addWidget(cnt)
            self.checks[s], self.counts[s] = cb, cnt
            cb.toggled.connect(self._sync)

        self.note = QLabel("")
        self.note.setWordWrap(True)
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setFont(QFont("DM Sans", 10))
        self.note.setStyleSheet(f"color: {COLORS['accent']};")
        root.addWidget(self.note)

        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.bar.hide()
        root.addWidget(self.bar)
        self.bar_lbl = QLabel("")
        self.bar_lbl.setFont(QFont("DM Mono", 9))
        self.bar_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.bar_lbl.hide()
        root.addWidget(self.bar_lbl)

        btns = QHBoxLayout()
        self.mappings = []
        if mode == "import":
            self.remap = QPushButton("Remap directories…")
            self.remap.clicked.connect(self._remap)
            btns.addWidget(self.remap)
        btns.addStretch()
        self.close_btn = QPushButton("Cancel")
        self.close_btn.clicked.connect(self.reject)
        btns.addWidget(self.close_btn)
        self.go_btn = QPushButton("Export…" if mode == "export" else "Import")
        self.go_btn.setStyleSheet(accent_button_style())
        self.go_btn.clicked.connect(self._export if mode == "export" else self._import)
        btns.addWidget(self.go_btn)
        root.addLayout(btns)

        if mode == "export":
            self.sub.setText("Saves your own VaultPlay data to one file you can keep as a "
                             "backup or import on another PC. Cover art and caches aren't "
                             "included — they download again.")
            summ = pd.summarize(pd.export_data())
            for s in pd.SECTIONS:
                self.counts[s].setText(_counts_text(s, summ))
        self._sync()

    # ── shared ──
    def _chosen(self) -> list:
        return [s for s, cb in self.checks.items() if cb.isChecked() and cb.isEnabled()]

    def _sync(self):
        chosen = self._chosen()
        notes = []
        if self.mode == "import":
            notes.append("Only import a trusted file. Review database sharing separately.")
        if "library" in chosen:
            notes.append("Includes Smart Collections, compatibility tests and save links. "
                         "Keep your save backup folder with its profiles and history separately.")
        if "settings" in chosen:
            notes.append("Settings include your API keys (SteamGridDB, IGDB, RAWG) — "
                         "keep the file private." if self.mode == "export" else
                         "Your settings (and API keys) will be replaced by the file's.")
        if self.mode == "import" and "installs" in chosen:
            notes.append("Missing Wine prefixes are re-created (with their drive mapping and "
                         "redistributables), launchers rebuilt and backed-up saves put back. "
                         "Games whose files aren't on this PC show as not installed — "
                         "installing them restores their saves.")
        self.note.setText("\n\n".join(notes))
        self.adjustSize()
        self.go_btn.setEnabled(bool(chosen) and (self.mode == "export" or self._data is not None))

    # ── export ──
    def _export(self):
        stamp = datetime.date.today().isoformat()
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Your Data", str(Path.home() / f"vaultplay-data-{stamp}.json"),
            "VaultPlay data (*.json)")
        if not path:
            return
        try:
            pd.write_export(path, self._chosen())
        except Exception as e:
            QMessageBox.warning(self, "Export Your Data", f"Couldn't export: {e}")
            return
        QMessageBox.information(self, "Export Your Data", f"Saved to\n{path}")
        self.accept()

    # ── import ──
    def load_file(self) -> bool:
        """Ask for the file; False if the user cancelled or it's not valid."""
        path, _ = QFileDialog.getOpenFileName(
            self.parent(), "Import Your Data", str(Path.home()), "VaultPlay data (*.json)")
        if not path:
            return False
        try:
            self._data = pd.read_file(path)
        except Exception as e:
            QMessageBox.warning(self.parent(), "Import Your Data", f"Couldn't read the file: {e}")
            return False
        summ = pd.summarize(self._data)
        when = self._data.get("exported_at", "")[:16].replace("T", " ")
        ver = self._data.get("app_version") or "?"
        self.sub.setText(f"{Path(path).name} — exported {when} from VaultPlay {ver}. "
                         "Tick what to bring in; it's merged into this PC's library "
                         "(playtime keeps the larger value, tags and collections are added to).")
        for s in pd.SECTIONS:
            has = self._data.get(s) is not None
            self.checks[s].setEnabled(has)
            self.checks[s].setChecked(has)
            self.counts[s].setText(_counts_text(s, summ) if has else "not in this file")
        self._sync()
        return True

    def _remap(self):
        from ui.settings.import_paths import PathReview
        if self._data is None:
            return
        dialog = PathReview(self, self._data, self._chosen(), self.mappings)
        if dialog.exec():
            self.mappings = dialog.mappings
            self.remap.setText(f"Remap directories ({len(self.mappings)})…")

    def _import(self):
        chosen = self._chosen()
        try:
            if self.mappings:
                from storage import import_paths
                _, changes, rebuild, _ = import_paths.plan(self._data, chosen, self.mappings)
                if not changes:
                    raise ValueError("None of these mappings apply to the selected sections.")
                if QMessageBox.question(self, "Apply directory changes",
                        f"Apply {len(changes)} path changes and import the selected sections? "
                        "Launchers and known links will be repaired for imported installations. "
                        "Existing game and backup folders must already be at the new locations.",
                        defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                    return
            rep = pd.import_data(self._data, chosen, mappings=self.mappings)
            self.remap.setEnabled(False)
        except Exception as e:
            log.warning("import failed", exc_info=True)
            QMessageBox.warning(self, "Import Your Data", f"Import failed: {e}")
            return
        self.imported = True
        self.restart_needed = rep.get("restart_needed", False)
        self._import_rep = rep
        for cb in self.checks.values():
            cb.setEnabled(False)
        self.go_btn.setEnabled(False)
        if rep.get("installs"):
            self.close_btn.setEnabled(False)
            self.bar.show()
            self.bar_lbl.show()
            self.bar.setRange(0, len(rep["installs"]))
            self._worker = _RestoreWorker(rep["installs"], self, self.mappings, rep["rebuild"], rep["previous"])
            self._worker.progress.connect(self._on_progress)
            self._worker.finished_report.connect(self._on_restored)
            self._worker.start()
        else:
            self._finish({})

    def _on_progress(self, done: int, total: int, title: str):
        self.bar.setValue(done)
        self.bar_lbl.setText(f"Setting up {title}…  ({done + 1} of {total})" if title else "")

    def _on_restored(self, rr: dict):
        self.bar.hide()
        self.bar_lbl.hide()
        self._finish(rr)

    def _finish(self, rr: dict):
        rep = self._import_rep
        lines = ["✓ Imported: " + ", ".join(s for s in rep["sections"]) + "."]
        if rep.get("games_added"):
            lines.append(f"{rep['games_added']} games added from the file — the next scan "
                         "updates them from your NAS.")
        def _names(xs):
            return ", ".join(xs[:6]) + ("…" if len(xs) > 6 else "")
        if rep.get("skipped_installs"):
            lines.append("Kept existing installations. Correct the paths or runners and retry the import.")
            rr["errors"] = rep["skipped_installs"] + rr.get("errors", [])
        if rr.get("prefixes_created"):
            lines.append(f"Wine prefix re-created for {len(rr['prefixes_created'])}: "
                         f"{_names(rr['prefixes_created'])}")
        if rr.get("launchers"):
            lines.append(f"Launchers rebuilt for {len(rr['launchers'])} games.")
        if rep.get("changes"):
            lines.append(f"Remapped {len(rep['changes'])} paths. The original export is unchanged.")
        if rr.get("saves"):
            lines.append(f"Saves restored for {len(rr['saves'])}: {_names(rr['saves'])}")
        if rr.get("saves_need_confirm"):
            lines.append("Check backup settings and save locations on the game page for "
                         + _names(rr["saves_need_confirm"]))
        if rr.get("missing_files"):
            lines.append("Not installed on this PC (game files not found) — install them "
                         f"to get their saves back: {_names(rr['missing_files'])}")
        if rr.get("errors"):
            lines.append("Problems found\n" + "\n".join(rr["errors"][:4]))
        if any(rr.get(k) for k in ("errors", "missing_files", "saves_need_confirm")):
            from PyQt6.QtWidgets import QPlainTextEdit
            report = QPlainTextEdit()
            report.setReadOnly(True)
            report.setMaximumHeight(130)
            report.setPlainText("\n".join(label + " · " + str(item) for key, label in (
                ("errors", "Error"), ("missing_files", "Files missing"),
                ("saves_need_confirm", "Review save location")) for item in rr.get(key, [])))
            self.layout().insertWidget(self.layout().count() - 1, report)
        if self.restart_needed:
            lines.append("Restart VaultPlay to apply the imported master UI scale.")
        self.note.setText("\n\n".join(lines))
        self.adjustSize()
        self.close_btn.setText("Close")
        self.close_btn.setEnabled(True)
        self.close_btn.clicked.disconnect()
        self.close_btn.clicked.connect(self.accept)

    def reject(self):
        if self._worker is not None and self._worker.isRunning():
            return              # setting up prefixes — let it finish
        super().reject()
