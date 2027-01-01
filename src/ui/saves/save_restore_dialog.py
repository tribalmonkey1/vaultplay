"""
ui/saves/save_restore_dialog.py — "We found your backed-up save" prompt.

Shown before a game launches when VaultPlay finds a backup (saves and/or
achievements) that isn't linked into this prefix yet — typically after a fresh
install or a recreated Wine prefix. Pure UI; see save_restore.restore_all().

Result: exec() == Accepted → restore what's ticked.
        self.never is True → user chose "Don't ask again for this game".
"""
import datetime
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QCheckBox, QPushButton, QFrame,
)

from ui.style import COLORS, accent_button_style

_BASE = "background: transparent; border: none;"


def _link_details(item):
    target = Path(item["target"])
    if not target.is_symlink():
        return ""

    def describe(path):
        try:
            when = datetime.datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            return f"{path}  ({when})"
        except OSError:
            return f"{path}  (unavailable)"

    try:
        current = target.parent / target.readlink()
    except OSError:
        current = target
    return f"\nCurrent link → {describe(current)}\nRestore from → {describe(Path(item['canonical']))}"


class SaveRestoreDialog(QDialog):
    def __init__(self, title: str, info: dict, parent=None):
        super().__init__(parent)
        self.never = False
        self.setWindowTitle("Restore Your Backup")
        self.setModal(True)
        self.setMinimumWidth(500)
        self.resize(580, 10)
        self.setStyleSheet(f"QDialog {{ background: {COLORS['surface']}; }}")

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 16)
        root.setSpacing(12)

        head = QLabel(f"Found your backed-up progress for <b>{title}</b>")
        head.setWordWrap(True)
        head.setFont(QFont("DM Sans", 13))
        head.setStyleSheet(f"color: {COLORS['text']}; {_BASE}")
        root.addWidget(head)

        sub = QLabel(
            "Review these locations before restoring. A save link will point to the selected "
            "backup. Its previous destination stays intact. Local files are moved to the "
            "backup’s _replaced folder.")
        sub.setWordWrap(True)
        sub.setFont(QFont("DM Sans", 10))
        sub.setStyleSheet(f"color: {COLORS['text_muted']}; {_BASE}")
        root.addWidget(sub)

        box = QFrame()
        box.setStyleSheet(
            f"QFrame {{ background: {COLORS['surface2']}; border: 1px solid "
            f"{COLORS['border']}; border-radius: 10px; }}")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(16, 12, 16, 14)
        bl.setSpacing(10)

        self.main_cb = self.extras_cb = None
        m = info.get("main")
        if m:
            when = ""
            if m.get("newest"):
                when = ", last changed " + datetime.datetime.fromtimestamp(
                    m["newest"]).strftime("%b %d %Y")
            self.main_cb = self._opt(
                bl, "Save game",
                f"{m['files']} file(s){when}\n→ {m['target']}" + _link_details(m))
        ex = info.get("extras") or []
        if ex:
            names = ", ".join(e["name"] for e in ex[:6]) + ("…" if len(ex) > 6 else "")
            self.extras_cb = self._opt(
                bl, "Achievements / stats", f"{len(ex)} file(s): {names}" + "".join(_link_details(e) for e in ex))
        root.addWidget(box)

        row = QHBoxLayout()
        never = QPushButton("Don't ask again for this game")
        never.clicked.connect(self._never)
        row.addWidget(never)
        row.addStretch()
        later = QPushButton("Not now")
        later.clicked.connect(self.reject)
        row.addWidget(later)
        go = QPushButton("Restore")
        go.setStyleSheet(accent_button_style())
        later.setDefault(True)
        go.clicked.connect(self.accept)
        row.addWidget(go)
        root.addLayout(row)

    def _opt(self, layout, text, detail):
        cb = QCheckBox(text)
        cb.setChecked(True)
        cb.setFont(QFont("DM Sans", 11))
        cb.setStyleSheet(f"color: {COLORS['text']}; {_BASE}")
        layout.addWidget(cb)
        d = QLabel(detail)
        d.setTextFormat(Qt.TextFormat.PlainText)
        d.setWordWrap(True)
        d.setFont(QFont("DM Mono", 9))
        d.setContentsMargins(26, 0, 0, 0)
        d.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        d.setStyleSheet(f"color: {COLORS['text_muted']}; {_BASE}")
        layout.addWidget(d)
        return cb

    def _never(self):
        self.never = True
        self.reject()

    def want_main(self) -> bool:
        return bool(self.main_cb and self.main_cb.isChecked())

    def want_extras(self) -> bool:
        return bool(self.extras_cb and self.extras_cb.isChecked())


def run_post_install_restore(game_id: int, parent=None) -> str:
    """
    Called by the Install and Locate Game dialogs once the install record
    exists. Restores the backed-up save + _extras automatically when nothing
    is in the way; asks (SaveRestoreDialog) when real data already sits at a
    destination. Returns a short summary string ('' = nothing to report).
    Runs on the UI thread.
    """
    import db
    from saves import save_restore
    res = save_restore.auto_restore_after_install(game_id)
    if res["status"] == "needs_confirm":
        game = db.get_game(game_id)
        title = (game["title"] or game["display_name"] or game["folder_name"]) if game else "this game"
        dlg = SaveRestoreDialog(title, res["info"], parent=parent)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            r = save_restore.restore_all(
                game_id, res["folder_name"], res["save_root"], res["info"],
                dlg.want_main(), dlg.want_extras())
            res.update(main=r["main"], extras=r["extras"],
                       errors=r["errors"], moved_aside=r["moved_aside"])
            res["status"] = "restored"
        else:
            if dlg.never:
                db.set_setting(f"save_restore_declined_{game_id}", "true")
            res["status"] = "declined"
    return save_restore.describe_result(res)
