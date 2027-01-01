"""
ui/settings/setup_wizard.py — First-run setup wizard for VaultPlay

Shown once on a fresh install (and re-runnable). Five short steps — only
what's worth deciding BEFORE the first scan; everything else stays in
Settings:

  1. Library     — games folder and local or shared database
  2. Categories  — every top-level folder on that path, each included or
                   skipped (= blacklisted, so the first scan never walks it:
                   tools, emulators, scripts, BIOS dumps...) and which
                   platform it is for
  3. Metadata    — SteamGridDB / IGDB / RAWG keys (all optional)
  4. This PC     — install folder, shared wishlist folder, scan on launch,
                   controller support
  5. Review      — a summary, then Save and Start Scan

Saves directly to the settings DB; sets first_run_complete=true on finish
or skip. setup_complete(nas_path) fires on finish, which starts the scan.
"""

import os
import re
import shutil
from pathlib import Path
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QWidget, QFrame, QFileDialog, QScrollArea, QStackedWidget,
    QCheckBox
)
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont

import db
from emulation import platforms
from storage import shared_library
from ui.settings.shared_library_section import DatabaseChoice
from ui.background import submit
from ui.style import COLORS, accent_button_style
from ui.widgets import scope_transparent, SettingsToggle, NoScrollComboBox

# Folder names that usually hold tools rather than games — pre-unchecked
# in step 2 (a suggestion only; the user decides).
_NOT_GAMES_RE = re.compile(
    r"(tool|utilit|emulator|emu\b|script|bios|firmware|driver|patch|mod(s|ding)?\b|"
    r"trainer|redist|installer|iso tools|setup files|backup tool)", re.I)

STEPS = ("Library", "Categories", "Metadata", "This PC", "Review")

_INPUT_CSS = f"color: {COLORS['accent2']}; padding: 8px 14px;"
_GHOST_BTN = f"""
    QPushButton {{
        background: transparent; border: none;
        color: {COLORS['text_muted']}; padding: 0 4px;
    }}
    QPushButton:hover {{ color: {COLORS['text']}; }}
"""
_SECONDARY_BTN = f"""
    QPushButton {{
        background: {COLORS['surface2']}; border: 1px solid {COLORS['border']};
        border-radius: 8px; color: {COLORS['text']}; padding: 9px 18px;
    }}
    QPushButton:hover {{ background: {COLORS['surface3']}; }}
"""


def suggest_skip(folder_name: str) -> bool:
    return bool(_NOT_GAMES_RE.search(folder_name or ""))


class _CategoryRow(QFrame):
    """One NAS folder in step 2: include checkbox + platform."""

    def __init__(self, folder: str, include: bool, platform: str, suggested: bool):
        super().__init__()
        self.folder = folder
        self.setObjectName("wizCatRow")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 6, 10, 6)
        lay.setSpacing(12)
        self.include = QCheckBox(folder)
        self.include.setChecked(include)
        self.include.setFont(QFont("DM Sans", 12))
        self.include.setToolTip("Unchecked = blacklisted: never scanned, hidden "
                                "from the library (change it any time in "
                                "Settings → Categories)")
        lay.addWidget(self.include, 1)
        self.hint = QLabel("looks like tools" if suggested else "")
        self.hint.setFont(QFont("DM Mono", 9))
        self.hint.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
        lay.addWidget(self.hint)
        self.platform = NoScrollComboBox()
        for pid, plabel in platforms.PLATFORMS:
            self.platform.addItem(plabel, pid)
        self.platform.setCurrentIndex(max(0, self.platform.findData(platform)))
        self.platform.setMinimumWidth(170)
        self.platform.setToolTip("Which platform this folder's games are for")
        lay.addWidget(self.platform)
        self.include.toggled.connect(self._restyle)
        self._restyle()

    def _restyle(self):
        on = self.include.isChecked()
        self.platform.setEnabled(on)
        self.setStyleSheet(
            f"#wizCatRow {{ background: {COLORS['surface2'] if on else 'rgba(248,113,113,0.05)'};"
            f" border: 1px solid {COLORS['border'] if on else 'rgba(248,113,113,0.25)'};"
            " border-radius: 8px; }"
            f" QCheckBox {{ color: {COLORS['text'] if on else COLORS['text_muted']};"
            " background: transparent; }")


class SetupWizard(QDialog):
    setup_complete = pyqtSignal(str)   # emits the NAS path

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Welcome to VaultPlay")
        self.setModal(True)
        self.setMinimumSize(720, 680)
        self.resize(780, 740)
        self.setStyleSheet(f"QDialog {{ background: {COLORS['surface']}; }}")
        self._changing_database = False
        self._cat_rows: list = []
        self._cats_for_path = None      # path the category list was built for

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── Header: logo, subtitle, step indicator ───────────────────────
        hdr = QWidget()
        hdr.setStyleSheet(f"background: {COLORS['bg']};")
        hdr_l = QVBoxLayout(hdr)
        hdr_l.setContentsMargins(48, 32, 48, 22)
        hdr_l.setSpacing(8)
        logo = QLabel("⬡  VAULTPLAY")
        logo.setFont(QFont("Rajdhani", 26, QFont.Weight.Bold))
        logo.setStyleSheet(f"color: {COLORS['accent']}; letter-spacing: 3px;")
        hdr_l.addWidget(logo)
        subtitle = QLabel("A few choices before the first scan — everything else "
                          "can be tuned later in Settings.")
        subtitle.setFont(QFont("DM Sans", 13))
        subtitle.setStyleSheet(f"color: {COLORS['text_muted']};")
        subtitle.setWordWrap(True)
        hdr_l.addWidget(subtitle)
        steps_row = QHBoxLayout()
        steps_row.setSpacing(6)
        steps_row.setContentsMargins(0, 10, 0, 0)
        self._step_lbls = []
        for i, name in enumerate(STEPS):
            lbl = QLabel(f"{i + 1}  {name}")
            lbl.setFont(QFont("DM Sans", 10, QFont.Weight.Medium))
            self._step_lbls.append(lbl)
            steps_row.addWidget(lbl)
            if i < len(STEPS) - 1:
                sep = QLabel("—")
                sep.setStyleSheet(f"color: {COLORS['text_muted']};")
                steps_row.addWidget(sep)
        steps_row.addStretch()
        hdr_l.addLayout(steps_row)
        root.addWidget(hdr)

        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {COLORS['border']}; border: none;")
        root.addWidget(line)

        # ── Pages ────────────────────────────────────────────────────────
        self.pages = QStackedWidget()
        self.pages.addWidget(self._page(self._build_library))
        self.pages.addWidget(self._page(self._build_categories))
        self.pages.addWidget(self._page(self._build_metadata))
        self.pages.addWidget(self._page(self._build_this_pc))
        self.pages.addWidget(self._page(self._build_review))
        root.addWidget(self.pages, 1)

        # ── Footer ───────────────────────────────────────────────────────
        footer = QWidget()
        footer.setStyleSheet(
            f"background: {COLORS['surface']}; border-top: 1px solid {COLORS['border']};")
        foot_l = QHBoxLayout(footer)
        foot_l.setContentsMargins(48, 16, 48, 16)
        foot_l.setSpacing(12)
        skip_btn = QPushButton("Skip for now")
        skip_btn.setStyleSheet(_GHOST_BTN)
        skip_btn.setToolTip("Save what's filled in, don't scan yet")
        skip_btn.clicked.connect(self._skip)
        foot_l.addWidget(skip_btn)
        foot_l.addStretch()
        self.back_btn = QPushButton("←  Back")
        self.back_btn.setStyleSheet(_SECONDARY_BTN)
        self.back_btn.clicked.connect(lambda: self._go(self.pages.currentIndex() - 1))
        foot_l.addWidget(self.back_btn)
        self.next_btn = QPushButton("Next  →")
        self.next_btn.setFont(QFont("Rajdhani", 14, QFont.Weight.Bold))
        self.next_btn.setStyleSheet(accent_button_style())
        self.next_btn.clicked.connect(self._next)
        foot_l.addWidget(self.next_btn)
        root.addWidget(footer)

        # kept for callers/tests that knew the old one-page wizard
        self.finish_btn = self.next_btn
        self._go(0)

    # ── Page scaffolding ─────────────────────────────────────────────────

    def _page(self, build) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setStyleSheet(f"background: {COLORS['surface']};")
        lay = QVBoxLayout(body)
        lay.setContentsMargins(48, 28, 48, 24)
        lay.setSpacing(16)
        build(lay)
        lay.addStretch()
        scroll.setWidget(body)
        return scroll

    def _section(self, title: str, desc: str = "") -> QWidget:
        w = QWidget()
        scope_transparent(w)
        l = QVBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 2)
        l.setSpacing(5)
        t = QLabel(title)
        t.setFont(QFont("DM Sans", 13, QFont.Weight.Medium))
        t.setStyleSheet(f"color: {COLORS['text']};")
        t.setWordWrap(True)
        l.addWidget(t)
        if desc:
            d = QLabel(desc)
            d.setFont(QFont("DM Sans", 11))
            d.setStyleSheet(f"color: {COLORS['text_muted']};")
            d.setWordWrap(True)
            d.setTextFormat(Qt.TextFormat.PlainText)
            l.addWidget(d)
        return w

    def _line_edit(self, value: str, placeholder: str = "", secret: bool = False) -> QLineEdit:
        e = QLineEdit(value)
        e.setFont(QFont("DM Mono", 11))
        e.setPlaceholderText(placeholder)
        e.setMinimumHeight(38)
        e.setStyleSheet(_INPUT_CSS)
        if secret:
            e.setEchoMode(QLineEdit.EchoMode.Password)
        return e

    def _path_row(self, lay, edit: QLineEdit, title: str):
        row = QHBoxLayout()
        row.addWidget(edit, 1)
        btn = QPushButton("Browse…")
        btn.clicked.connect(lambda: self._browse(edit, title))
        row.addWidget(btn)
        lay.addLayout(row)

    def _toggle_row(self, lay, title: str, desc: str, toggle) -> None:
        row = QHBoxLayout()
        row.setSpacing(16)
        row.addWidget(self._section(title, desc), 1)
        row.addWidget(toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(row)

    def _browse(self, edit: QLineEdit, title: str):
        p = QFileDialog.getExistingDirectory(self, title, edit.text() or str(Path.home()))
        if p:
            edit.setText(p)

    # ── Step 1: Library ──────────────────────────────────────────────────

    def _import_setup(self):
        from ui.settings.personal_data_dialog import PersonalDataDialog
        dialog = PersonalDataDialog("import", self)
        if not dialog.load_file():
            return
        dialog.exec()
        if not dialog.imported:
            return
        # Populate the review pages from the restored settings, so Finish
        # cannot overwrite imported paths or credentials with opening defaults.
        self._cats_for_path = None
        for edit, key in ((self.nas_edit, "nas_path"), (self.wishlist_edit, "wishlist_path"),
                          (self.sgdb_edit, "sgdb_api_key"), (self.rawg_edit, "rawg_api_key"),
                          (self.igdb_id_edit, "igdb_client_id"), (self.igdb_secret_edit, "igdb_client_secret")):
            edit.setText(db.get_setting(key, ""))
        self._set_install_folders(db.get_install_paths())
        for toggle, key in ((self.scan_launch_toggle, "scan_on_launch"),
                            (self.controller_toggle, "controller_enabled")):
            toggle.setChecked(db.get_setting(key, "true") == "true")
        path = db.get_setting(shared_library.SETTING, "")
        self.database.folder.edit.setText(path)
        (self.database.network if path else self.database.local).setChecked(True)
        self.nas_status.setStyleSheet(f"color:{COLORS['text']};")
        self.nas_status.setText("Import complete. Review the restored paths before scanning.")

    def _build_library(self, lay):
        restore = QPushButton("Import a VaultPlay backup…")
        restore.setToolTip("Restore a trusted personal data export, installed games and save links.")
        restore.clicked.connect(self._import_setup)
        lay.addWidget(restore)
        lay.addWidget(self._section(
            "Where are your games stored?",
            "Choose a local or mounted games folder. Each folder directly inside it becomes "
            "a library category. Choose which ones to scan on the next step."))
        self.nas_edit = self._line_edit(db.get_setting("nas_path", ""), "/mnt/Games")
        self._path_row(lay, self.nas_edit, "Select Games Folder")
        self.database = DatabaseChoice()
        lay.addWidget(self.database)
        self.nas_status = QLabel("")
        self.nas_status.setWordWrap(True)
        self.nas_status.setTextFormat(Qt.TextFormat.PlainText)
        self.nas_status.setFont(QFont("DM Sans", 10))
        self.nas_status.setStyleSheet("color: transparent;")
        lay.addWidget(self.nas_status)
        self.nas_edit.textChanged.connect(lambda _t: self.nas_status.setText(""))

        lay.addSpacing(8)
        lay.addWidget(self._section(
            "Not mounted yet?",
            "Mount your NAS share first (Settings → NAS Connection can mount it "
            "on every launch once VaultPlay is set up), or use Skip for now and "
            "come back to this wizard later."))

    def _browse_nas(self):        # kept for compatibility
        self._browse(self.nas_edit, "Select NAS Games Folder")

    def _validate_nas(self) -> bool:
        path = self.nas_edit.text().strip()
        path = os.path.expanduser(path)
        if not os.path.isabs(path) or os.path.realpath(path) == "/":
            self.nas_status.setText("⚠  Please enter a valid games folder")
            self.nas_status.setStyleSheet(f"color: {COLORS['danger']};")
            return False
        if not os.path.isdir(path) or not os.access(path, os.R_OK | os.X_OK):
            self.nas_status.setText(f"⚠  Folder not found or inaccessible: {path}")
            self.nas_status.setStyleSheet(f"color: {COLORS['danger']};")
            return False
        if self.database.shared():
            try:
                shared_library.validate_folder(self.database.path())
            except (ValueError, OSError, RuntimeError) as exc:
                self._database_error(str(exc))
                return False
        self.nas_edit.setText(path)
        self.nas_status.setText(f"✓  Connected: {path}")
        self.nas_status.setStyleSheet("color: #4ade80;")
        return True

    def _database_error(self, message):
        self.nas_status.setText(message)
        self.nas_status.setStyleSheet(f"color: {COLORS['danger']};")
        self._go(0)

    # ── Step 2: Categories ───────────────────────────────────────────────

    def _build_categories(self, lay):
        lay.addWidget(self._section(
            "Which folders hold games?",
            "Uncheck folders that don't — tools, emulators, scripts, BIOS files. "
            "Unchecked folders are blacklisted: the scan never looks inside them "
            "and they stay out of your library. Set each folder's platform so "
            "console games use the right emulator and PC games use Wine/Proton."))
        self.cat_summary = QLabel("")
        self.cat_summary.setFont(QFont("DM Sans", 10))
        self.cat_summary.setStyleSheet(f"color: {COLORS['text_muted']};")
        lay.addWidget(self.cat_summary)
        bulk = QHBoxLayout()
        for text, val in (("Include all", True), ("Skip all", False)):
            b = QPushButton(text)
            b.setStyleSheet(_GHOST_BTN)
            b.clicked.connect(lambda _c, v=val: [r.include.setChecked(v) for r in self._cat_rows])
            bulk.addWidget(b)
        bulk.addStretch()
        lay.addLayout(bulk)
        add = QPushButton("+ Add games directory…")
        add.clicked.connect(self._add_source)
        lay.addWidget(add)
        self.cat_list = QVBoxLayout()
        self.cat_list.setSpacing(6)
        lay.addLayout(self.cat_list)

    def _nas_folders(self, path: str) -> list:
        try:
            return sorted((e.name for e in os.scandir(path)
                           if e.is_dir(follow_symlinks=False) and not e.name.startswith(".")),
                          key=str.lower)
        except OSError:
            return []

    def _populate_categories(self):
        path = self.nas_edit.text().strip()
        if path == self._cats_for_path:
            return
        self._cats_for_path = path
        while self.cat_list.count():
            item = self.cat_list.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._cat_rows = []
        existing = {}
        try:
            existing = {c["folder_name"]: c for c in db.get_all_categories()}
        except Exception:
            pass
        folders = self._nas_folders(path)
        folders.extend(k for k, row in existing.items() if k not in folders and
                       Path(row["games_path"] or "").is_absolute())
        for name in folders:
            known = existing.get(name)
            if known is not None:          # re-running the wizard: keep choices
                include = not known["blacklisted"]
                plat = known["platform_type"] or platforms.guess_platform(name)
                suggested = False
            else:
                suggested = suggest_skip(name)
                include = not suggested
                plat = platforms.guess_platform(name)
            row = _CategoryRow(name, include, plat, suggested)
            row.source = known["games_path"] if known else ""
            if row.source:
                row.hint.setText("Custom path")
                row.hint.setToolTip(row.source)
            row.include.toggled.connect(self._update_cat_summary)
            self.cat_list.addWidget(row)
            self._cat_rows.append(row)
        if not folders:
            empty = QLabel("No folders found in that path — the scan will run as is, "
                           "and you can blacklist categories later in Settings → "
                           "Categories.")
            empty.setWordWrap(True)
            empty.setStyleSheet(f"color: {COLORS['text_muted']};")
            self.cat_list.addWidget(empty)
        self._update_cat_summary()

    def _add_source(self):
        from PyQt6.QtWidgets import QMessageBox
        value = QFileDialog.getExistingDirectory(self, "Folder containing games for one category")
        if not value:
            return
        path = Path(value).resolve()
        root = Path(self.nas_edit.text()).resolve()
        used = [Path(row.source or root / row.folder).resolve() for row in self._cat_rows]
        if (path == Path("/") or path == root or any(
                path.is_relative_to(p) or p.is_relative_to(path) for p in used)):
            QMessageBox.warning(self, "Games directory", "Choose a separate directory outside the existing categories.")
            return
        names = {r.folder.casefold() for r in self._cat_rows}
        name = path.name
        number = 2
        while name.casefold() in names:
            name = f"{path.name} ({number})"
            number += 1
        row = _CategoryRow(name, True, platforms.guess_platform(path.name), False)
        row.source = str(path)
        row.hint.setText("Custom path")
        row.hint.setToolTip(str(path))
        row.include.toggled.connect(self._update_cat_summary)
        self.cat_list.addWidget(row)
        self._cat_rows.append(row)
        self._update_cat_summary()

    def _update_cat_summary(self, *_):
        n = len(self._cat_rows)
        inc = sum(r.include.isChecked() for r in self._cat_rows)
        self.cat_summary.setText(
            f"{n} folder{'s' if n != 1 else ''} found · {inc} to scan · "
            f"{n - inc} skipped" if n else "")

    # ── Step 3: Metadata ─────────────────────────────────────────────────

    def _build_metadata(self, lay):
        lay.addWidget(self._section(
            "Cover art and game info (all optional)",
            "Steam details work without a key. Optional keys add artwork and release "
            "dates during the scan. Leave any blank — you can add them later in "
            "Settings → API Keys and refresh metadata then."))
        lay.addWidget(self._section(
            "SteamGridDB — cover art, banners, logos",
            "steamgriddb.com → Profile → Preferences → API."))
        self.sgdb_edit = self._line_edit(db.get_setting("sgdb_api_key", ""),
                                         "API key (recommended)")
        lay.addWidget(self.sgdb_edit)
        lay.addSpacing(6)
        lay.addWidget(self._section(
            "IGDB — descriptions, release dates, genres",
            "Register a free app at dev.twitch.tv for a Client ID and Secret."))
        self.igdb_id_edit = self._line_edit(db.get_setting("igdb_client_id", ""), "Client ID")
        lay.addWidget(self.igdb_id_edit)
        self.igdb_secret_edit = self._line_edit(db.get_setting("igdb_client_secret", ""),
                                                "Client Secret", secret=True)
        lay.addWidget(self.igdb_secret_edit)
        lay.addSpacing(6)
        lay.addWidget(self._section(
            "RAWG — fills in what IGDB doesn't have",
            "Free key from rawg.io/apidocs (personal use)."))
        self.rawg_edit = self._line_edit(db.get_setting("rawg_api_key", ""), "API key")
        lay.addWidget(self.rawg_edit)

    # ── Step 4: This PC ──────────────────────────────────────────────────

    def _set_install_folders(self, paths):
        for row, edit in list(self.extra_paths.items()):
            self._remove_install_folder(row)
        self.install_edit.setText(paths[0] if paths else str(Path.home() / "Games"))
        for path in paths[1:]:
            self._add_install_folder(path)

    def _remove_install_folder(self, row):
        self.extra_paths.pop(row)
        self.install_rows.removeWidget(row)
        row.deleteLater()

    def _add_install_folder(self, value=""):
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        edit = self._line_edit(value)
        self.extra_paths[row] = edit
        layout.addWidget(edit, 1)
        browse = QPushButton("Browse…")
        browse.clicked.connect(lambda: self._browse(edit, "Select Install Folder"))
        layout.addWidget(browse)
        remove = QPushButton("Remove")
        remove.clicked.connect(lambda: self._remove_install_folder(row))
        layout.addWidget(remove)
        self.install_rows.addWidget(row)

    def _install_edits(self):
        return [self.install_edit, *self.extra_paths.values()]

    def _build_this_pc(self, lay):
        lay.addWidget(self._section(
            "Where should games be installed on this PC?",
            "The first folder is the default. VaultPlay checks all folders for existing games."))
        self.install_edit = self._line_edit("")
        self._path_row(lay, self.install_edit, "Select Install Folder")
        self.install_rows = QVBoxLayout()
        lay.addLayout(self.install_rows)
        self.extra_paths = {}
        self._set_install_folders(db.get_install_paths())
        add = QPushButton("+ Add install folder")
        add.clicked.connect(lambda: self._add_install_folder())
        lay.addWidget(add)
        lay.addSpacing(6)
        lay.addWidget(self._section(
            "Shared wishlist folder (optional)",
            "To share one wishlist between PCs, point every PC at the same folder "
            "on the NAS. Leave blank to skip wishlist setup."))
        self.wishlist_edit = self._line_edit(db.get_setting("wishlist_path", ""),
                                             "e.g. /mnt/GoldenNAS/VaultPlay  (not inside the Games folder)")
        self._path_row(lay, self.wishlist_edit, "Select Wishlist Folder")
        lay.addSpacing(10)
        self.path_status = QLabel()
        self.path_status.setWordWrap(True)
        self.path_status.setStyleSheet(f"color:{COLORS['danger']};")
        lay.addWidget(self.path_status)
        self.scan_launch_toggle = SettingsToggle(
            db.get_setting("scan_on_launch", "true") == "true")
        self._toggle_row(lay, "Scan the library on launch",
                         "Picks up games added to the NAS since last time.",
                         self.scan_launch_toggle)
        self.controller_toggle = SettingsToggle(
            db.get_setting("controller_enabled", "true") == "true")
        self._toggle_row(lay, "Controller support",
                         "Navigate VaultPlay with a gamepad (D-pad / stick, A, B).",
                         self.controller_toggle)

    # ── Step 5: Review ───────────────────────────────────────────────────

    def _build_review(self, lay):
        lay.addWidget(self._section(
            "Ready to go",
            "This is what will be saved. Save and Start Scan builds your library "
            "— the first scan can take a while on a big NAS, and you can use "
            "VaultPlay while it runs."))
        self.review_box = QLabel("")
        self.review_box.setFont(QFont("DM Sans", 12))
        self.review_box.setWordWrap(True)
        self.review_box.setTextFormat(Qt.TextFormat.RichText)
        self.review_box.setStyleSheet(
            f"color: {COLORS['text']}; background: {COLORS['surface2']};"
            f" border: 1px solid {COLORS['border']}; border-radius: 10px; padding: 16px 18px;")
        lay.addWidget(self.review_box)

    def _validate_destinations(self):
        self.path_status.clear()
        seen = set()
        for edit in [*self._install_edits(), self.wishlist_edit]:
            name = "wishlist" if edit is self.wishlist_edit else "install"
            value = os.path.expanduser(edit.text().strip())
            if not value and edit is self.wishlist_edit:
                continue
            target = Path(value)
            existing = target
            while not existing.exists() and existing != existing.parent:
                existing = existing.parent
            if (not target.is_absolute() or os.path.realpath(target) == "/" or
                    not existing.is_dir() or not os.access(existing, os.W_OK | os.X_OK)):
                self.path_status.setText(f"Choose a writable, absolute {name} folder.")
                return False
            if name == "install":
                real = os.path.realpath(target)
                if real in seen:
                    self.path_status.setText("Each install folder must be different.")
                    return False
                seen.add(real)
            edit.setText(value)
            if edit is self.install_edit:
                try:
                    self.free = f"{shutil.disk_usage(existing).free / 1024**3:.1f} GiB free"
                except OSError:
                    self.free = "Space unknown"
        return True

    def _refresh_review(self):
        from html import escape
        inc = [r.folder for r in self._cat_rows if r.include.isChecked()]
        skip = [r.folder for r in self._cat_rows if not r.include.isChecked()]
        sources = [n for n, on in (
            ("SteamGridDB", self.sgdb_edit.text().strip()),
            ("IGDB", self.igdb_id_edit.text().strip() and self.igdb_secret_edit.text().strip()),
            ("RAWG", self.rawg_edit.text().strip())) if on]
        muted = COLORS["text_muted"]

        def line(label, value):
            return (f"<p style='margin:0 0 8px 0'><span style='color:{muted}'>"
                    f"{escape(label)}</span><br>{value}</p>")
        rows = [
            line("Games folder", escape(self.nas_edit.text().strip() or "—")),
            line("Library database", (self.database.network.text() if self.database.shared() else self.database.local.text()) +
                 (" · " + escape(self.database.path()) if self.database.shared() else "")),
            line("Categories", f"{len(inc)} to scan" + (
                f" · skipped: {escape(', '.join(skip))}" if skip else "")),
            *[line(r.folder, escape(r.source)) for r in self._cat_rows if r.source and r.include.isChecked()],
            line("Metadata sources", escape(", ".join(sources)) if sources
                 else "Shared catalog" if self.database.shared() else "No API keys configured"),
            line("Install folders", "<br>".join(escape(e.text().strip()) for e in self._install_edits())
                 + " · " + getattr(self, "free", "") + "<br>Review detected games with Add Installed."),
            line("Shared wishlist", escape(self.wishlist_edit.text().strip() or "not configured")),
            line("On launch", ("scan the library" if self.scan_launch_toggle.isChecked()
                               else "don't scan") + " · controller "
                 + ("on" if self.controller_toggle.isChecked() else "off")),
        ]
        self.review_box.setText("".join(rows))

    # ── Navigation ───────────────────────────────────────────────────────

    def _go(self, idx: int):
        idx = max(0, min(len(STEPS) - 1, idx))
        if idx == 1:
            self._populate_categories()
        if idx == len(STEPS) - 1:
            self._refresh_review()
        self.pages.setCurrentIndex(idx)
        self.back_btn.setVisible(idx > 0)
        self.next_btn.setText("Save and Start Scan  →" if idx == len(STEPS) - 1 else "Next  →")
        for i, lbl in enumerate(self._step_lbls):
            color = (COLORS["accent"] if i == idx else
                     COLORS["text"] if i < idx else COLORS["text_muted"])
            lbl.setStyleSheet(f"color: {color};")

    def _next(self):
        idx = self.pages.currentIndex()
        if idx == 0 and not self._validate_nas():
            return
        if idx == 3 and not self._validate_destinations():
            return
        if idx == len(STEPS) - 1:
            self._finish()
            return
        self._go(idx + 1)

    # ── Saving ───────────────────────────────────────────────────────────

    def _save_categories(self):
        """Register every folder from step 2 before the scan runs, so the
        scan skips the unchecked ones from the very first pass."""
        if not self._cat_rows:
            return
        existing = {}
        try:
            existing = {c["folder_name"]: c for c in db.get_all_categories()}
        except Exception:
            pass
        purge = False
        for i, row in enumerate(self._cat_rows):
            name = row.folder
            if row.include.isChecked():
                db.upsert_category(name, sort_order=i)
                db.set_category_blacklisted(name, False)
                if row.source:
                    from library import games_roots
                    games_roots.set_games_path(name, row.source)
                plat = row.platform.currentData()
                if plat and platforms.is_valid_platform(plat):
                    db.set_category_platform(name, plat)
            else:
                was = existing.get(name)
                db.upsert_category_safe(name, sort_order=i)
                db.set_category_blacklisted(name, True)
                if was is not None and not was["blacklisted"]:
                    purge = True          # re-run: entries already scanned
        if purge:
            # same rule as Settings → Categories: blacklisted entries are
            # removed (installed ones kept), with a backup first
            try:
                from storage import dbsafety
                dbsafety.backup_now("before_purge")
                db.purge_blacklisted_games()
            except Exception:
                pass

    def _save(self):
        nas = self.nas_edit.text().strip()
        install = self.install_edit.text().strip()
        if nas and self._validate_nas():
            nas = self.nas_edit.text()
            db.set_setting("nas_path", nas)
        for key, edit in (("sgdb_api_key", self.sgdb_edit),
                          ("igdb_client_id", self.igdb_id_edit),
                          ("igdb_client_secret", self.igdb_secret_edit),
                          ("rawg_api_key", self.rawg_edit)):
            v = edit.text().strip()
            if v:
                db.set_setting(key, v)
        if install and self._validate_destinations():
            install = self.install_edit.text()
            db.set_setting("install_path", install)
            db.set_install_paths([e.text() for e in self._install_edits()])
            db.set_setting("wishlist_path", self.wishlist_edit.text().strip())
        db.set_setting("scan_on_launch", "true" if self.scan_launch_toggle.isChecked() else "false")
        db.set_setting("controller_enabled",
                       "true" if self.controller_toggle.isChecked() else "false")
        if self._cats_for_path is not None and self._cats_for_path == nas:
            self._save_categories()
        db.set_setting("first_run_complete", "true")

    def _finish(self):
        if not self._validate_nas():
            self._go(0)
            return
        if not self._validate_destinations():
            self._go(3)
            return
        self._apply_database(start_scan=True)

    def _skip(self):
        self._apply_database(start_scan=False)

    def _apply_database(self, *, start_scan):
        self._start_scan = start_scan
        target = self.database.path()
        if self.database.shared() and not target:
            if start_scan:
                self._database_error("Select a shared database folder.")
                return
            # Skip keeps the existing mode if the folder was left blank.
            target = db.get_setting(shared_library.SETTING, "")
        if target == db.get_setting(shared_library.SETTING, ""):
            self._database_ready(None, "")
            return
        self._changing_database = True
        self.setEnabled(False)
        self.next_btn.setText("Preparing database…")

        def change():
            if target:
                shared_library.connect(target)
                shared_library.sync(seed=True)
            else:
                shared_library.make_local()

        submit(change, self._database_ready)

    def _database_ready(self, result, error):
        self._changing_database = False
        self.setEnabled(True)
        if error:
            self._database_error(error)
            return
        self._save()
        if self._start_scan:
            self.accept()
            self.setup_complete.emit(self.nas_edit.text().strip())
        else:
            self.reject()

    def reject(self):
        if not self._changing_database:
            super().reject()
