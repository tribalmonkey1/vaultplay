"""
ui/tracking/version_edit_dialog.py — edit a game's NAS and installed version by hand.

Each side has two fields that describe the same release: a version
("1.6.23508") and a build number — or, for Switch and other consoles, the
update number from the dump's [v1966080] tag. Saving both links them
(db.link_version_pair), so a tracker that reports only one of them can still
be compared.

A manual NAS version is kept until the NAS file/folder name changes (see
db.record_scanned_nas_version); a side is only written if its fields were
changed, so opening and closing the dialog never marks anything as manual.
"""
import re
from typing import Optional, Tuple

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QLineEdit,
                             QPushButton, QVBoxLayout)

import db
from emulation import platforms
from ui.catalog.art_field import LABEL_BASE, field_row
from ui.style import COLORS, accent_button_style
from ui.widgets import SectionBox

_DOTTED_RE = re.compile(r"^\d+(?:\.\d+)*[a-zA-Z]?$")


def build_label(platform: str) -> str:
    """What the plain number is called on this platform."""
    return "Build" if platforms.is_pc(platform) else "Update no."


def format_version(v: dict, platform: str = "pc") -> str:
    """'v1.6.23508 · Build 28572959', 'v1.6.0 · Update v1966080', a date, or
    'Unknown'."""
    parts = []
    if v.get("dotted"):
        d = v["dotted"]
        parts.append(d if d[:1].isalpha() else f"v{d}")
    if v.get("plain"):
        parts.append(f"Build {v['plain']}" if platforms.is_pc(platform)
                     else f"Update v{v['plain']}")
    if not parts and v.get("date"):
        parts.append(v["date"])
    return " · ".join(parts) or "Unknown"


def parse_dotted(text: str) -> Tuple[Optional[str], Optional[str]]:
    """(value, error). Accepts '1.6.23508', 'v1.6.23508', blank."""
    t = (text or "").strip()
    t = re.sub(r"^v(?=\d)", "", t, flags=re.IGNORECASE)
    if not t:
        return None, None
    if not _DOTTED_RE.match(t):
        return None, f"“{text.strip()}” isn't a version like 1.6.23508"
    return t, None


def parse_plain(text: str, label: str) -> Tuple[Optional[str], Optional[str]]:
    """(value, error). Accepts '28572959', 'Build 28572959', 'v1966080', blank."""
    t = (text or "").strip()
    t = re.sub(r"^(build|update)\s*[:#]?\s*", "", t, flags=re.IGNORECASE)
    t = re.sub(r"^v(?=\d)", "", t, flags=re.IGNORECASE)
    if not t:
        return None, None
    if not t.isdigit():
        return None, f"{label} should be a whole number, e.g. 28572959"
    return str(int(t)), None


class VersionEditDialog(QDialog):
    def __init__(self, game_id: int, parent=None):
        super().__init__(parent)
        self._game_id = game_id
        game = db.get_game(game_id)
        self._platform = db.get_category_platform(game["category"] if game else None)
        self._installed = bool(game and game["is_installed"])
        self._nas = db.get_nas_version_info(game_id)
        self._inst = db.get_installed_version(game_id) if self._installed else {}
        blabel = build_label(self._platform)
        title = (game["title"] or game["display_name"] or game["folder_name"]) if game else ""

        self.setWindowTitle(f"Edit Versions — {title}")
        self.setModal(True)
        self.setFixedWidth(520)
        self.setStyleSheet(f"QDialog {{ background: {COLORS['surface']}; }}")

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        def pair_box(heading, values, enabled, note):
            box = SectionBox(heading)
            ver = QLineEdit(values.get("dotted") or "")
            ver.setPlaceholderText("e.g. 1.6.23508" if platforms.is_pc(self._platform)
                                   else "e.g. 1.6.0")
            plain = QLineEdit(values.get("plain") or "")
            plain.setPlaceholderText("e.g. 28572959" if platforms.is_pc(self._platform)
                                     else "e.g. 1966080 (from [v1966080])")
            for w in (ver, plain):
                w.setFont(QFont("DM Mono", 10))
                w.setEnabled(enabled)
            box.add(field_row("Version", ver))
            box.add(field_row(blabel, plain))
            if note:
                lbl = QLabel(note)
                lbl.setWordWrap(True)
                lbl.setFont(QFont("DM Sans", 9))
                lbl.setStyleSheet(f"color: {COLORS['text_muted']}; {LABEL_BASE}")
                box.add(lbl)
            root.addWidget(box)
            return ver, plain

        nas_note = ("Set by hand. Kept until the file or folder on your NAS changes."
                    if self._nas.get("manual") else
                    "Read from the file or folder name on your NAS. If you change it, "
                    "your value is kept until that file or folder changes.")
        if self._nas.get("date") and not (self._nas.get("dotted") or self._nas.get("plain")):
            nas_note += f"  Detected date version: {self._nas['date']}."
        self.nas_ver, self.nas_plain = pair_box("On your NAS", self._nas, True, nas_note)

        inst_note = (None if self._installed else
                     "Not installed. When you install it, this is set to the NAS version.")
        self.inst_ver, self.inst_plain = pair_box(
            "Installed", self._inst, self._installed, inst_note)

        hint = QLabel("Fill in both fields when you know them (e.g. from SteamDB's "
                      f"patches tab): the version and {blabel.lower()} are saved as a pair.")
        hint.setWordWrap(True)
        hint.setFont(QFont("DM Sans", 9))
        hint.setStyleSheet(f"color: {COLORS['text_muted']}; {LABEL_BASE}")
        root.addWidget(hint)

        self.error_lbl = QLabel("")
        self.error_lbl.setWordWrap(True)
        self.error_lbl.setFont(QFont("DM Sans", 10))
        self.error_lbl.setStyleSheet(f"color: {COLORS['danger']}; {LABEL_BASE}")
        self.error_lbl.hide()
        root.addWidget(self.error_lbl)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        btns.addWidget(cancel)
        self.save_btn = QPushButton("Save")
        self.save_btn.setStyleSheet(accent_button_style())
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self._on_save)
        btns.addWidget(self.save_btn)
        root.addLayout(btns)

    def _read(self, ver_edit, plain_edit):
        d, e1 = parse_dotted(ver_edit.text())
        p, e2 = parse_plain(plain_edit.text(), build_label(self._platform))
        return d, p, (e1 or e2)

    def _on_save(self):
        nd, np_, err = self._read(self.nas_ver, self.nas_plain)
        idv, ip, err2 = (self._read(self.inst_ver, self.inst_plain)
                         if self._installed else (None, None, None))
        err = err or err2
        if err:
            self.error_lbl.setText(err)
            self.error_lbl.show()
            return
        if (nd, np_) != (self._nas.get("dotted"), self._nas.get("plain")):
            db.set_nas_version_manual(self._game_id, nd, np_)
        if self._installed and (idv, ip) != (self._inst.get("dotted"), self._inst.get("plain")):
            db.set_installed_version_manual(self._game_id, idv, ip)
        self.accept()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._on_save()
            return
        super().keyPressEvent(event)
