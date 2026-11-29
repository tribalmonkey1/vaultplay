"""
ui/osk.py — controller on-screen keyboard (pure PyQt6, no focus stealing).

Edits the target QLineEdit / QTextEdit directly, so the real field keeps
focus and its textChanged signals (live search filtering etc.) fire normally.
Driven by ControllerExt via handle(action, arg).
"""
from PyQt6.QtCore import Qt, QRectF, QEvent, QPoint, pyqtSignal
from PyQt6.QtGui import QPainter, QColor, QFont, QPen, QKeyEvent, QTextCursor
from PyQt6.QtWidgets import QWidget, QApplication, QLineEdit

from ui import controller_icons as icons

try:
    from ui.style import COLORS
except Exception:  # pragma: no cover
    COLORS = {}


def _c(k, d):
    return QColor(COLORS.get(k, d))


ROWS = [list("1234567890"), list("qwertyuiop"), list("asdfghjkl'"), list("zxcvbnm,.-")]
SHIFTED = dict(zip("1234567890'" ",.-", '!@#$%^&*()"' ";:_"))
SHIFTED.update({"'": '"', ",": ";", ".": ":", "-": "_"})
BOTTOM = [("Shift", "shift", 1.5), ("Space", "space", 4.0), ("Del", "bksp", 1.5),
          ("Clear", "clear", 1.5), ("Done", "done", 1.5)]
LEGEND = [("a", "Type"), ("b", "Close"), ("x", "Delete"), ("y", "Space"),
          ("start", "Enter"), ("lb", "Shift"), ("lt", "◂"), ("rt", "▸")]
KEY_H, GAP, HEAD_H, FOOT_H = 58, 8, 58, 46


class OSK(QWidget):
    closed = pyqtSignal(object, bool)   # target, submitted

    def __init__(self, target, parent=None, anchor=None):
        # A plain child widget of the main window (not a separate OS window):
        # compositors such as Wayland ignore client-side window positioning,
        # which is what left the keyboard floating mid-screen.
        super().__init__(anchor or parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.t = target
        self._anchor = anchor
        self._shift = not self._text()          # capitalise the first letter
        self._r, self._c = 1, 0
        self._rects = []
        self._done = False
        host = anchor or (parent.window() if parent is not None else QApplication.activeWindow())
        w = min(1120, (host.width() if host else 900) - 40)
        self.resize(max(640, w), HEAD_H + 5 * (KEY_H + GAP) + FOOT_H + 14)
        self._layout()

    # ── target adapter ────────────────────────────────────────────────
    def _text(self):
        t = self.t
        return t.text() if isinstance(t, QLineEdit) else t.toPlainText()

    def _pos(self):
        t = self.t
        return t.cursorPosition() if isinstance(t, QLineEdit) else t.textCursor().position()

    def _ins(self, s):
        t = self.t
        if isinstance(t, QLineEdit):
            t.insert(s)
        else:
            t.insertPlainText(s)

    def _bksp(self):
        t = self.t
        if isinstance(t, QLineEdit):
            t.backspace()
        else:
            cur = t.textCursor(); cur.deletePreviousChar(); t.setTextCursor(cur)

    def _caret(self, d):
        t = self.t
        if isinstance(t, QLineEdit):
            t.cursorBackward(False) if d < 0 else t.cursorForward(False)
        else:
            t.moveCursor(QTextCursor.MoveOperation.Left if d < 0
                         else QTextCursor.MoveOperation.Right)

    def _enter(self):
        t = self.t
        if isinstance(t, QLineEdit):
            for et in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                QApplication.sendEvent(t, QKeyEvent(et, Qt.Key.Key_Return,
                                                    Qt.KeyboardModifier.NoModifier))
            self.close_osk(True)
        else:
            self._ins("\n")

    # ── layout / paint ────────────────────────────────────────────────
    def _layout(self):
        w = self.width() - 24
        self._rects = []
        y = HEAD_H
        for row in ROWS:
            kw = (w - GAP * (len(row) - 1)) / len(row)
            self._rects.append([(QRectF(12 + i * (kw + GAP), y, kw, KEY_H), k)
                                for i, k in enumerate(row)])
            y += KEY_H + GAP
        tot = sum(f for _l, _k, f in BOTTOM)
        unit = (w - GAP * (len(BOTTOM) - 1)) / tot
        x, line = 12, []
        for label, key, f in BOTTOM:
            line.append((QRectF(x, y, unit * f, KEY_H), key))
            x += unit * f + GAP
        self._rects.append(line)

    def _label(self, key):
        if key in ("shift", "space", "bksp", "clear", "done"):
            return {"shift": "⇧ Shift", "space": "Space", "bksp": "⌫ Del",
                    "clear": "Clear", "done": "✓ Done"}[key]
        if self._shift:
            return SHIFTED.get(key, key.upper())
        return key

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        accent = _c("accent", "#e8c76a")
        p.setBrush(_c("surface", "#14161a")); p.setPen(QPen(accent, 2))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 12, 12)
        f = QFont("DM Sans", 16)
        p.setFont(f); p.setPen(_c("text", "#f0f0f0"))
        txt, pos = self._text().replace("\n", " ⏎ "), self._pos()
        shown = txt[:pos] + "▏" + txt[pos:]
        fm = p.fontMetrics()
        shown = fm.elidedText(shown, Qt.TextElideMode.ElideLeft, self.width() - 40)
        p.drawText(QRectF(18, 4, self.width() - 36, HEAD_H - 8),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, shown)
        kf = QFont("DM Sans", 16); p.setFont(kf)
        for ri, row in enumerate(self._rects):
            for ci, (r, key) in enumerate(row):
                sel = (ri, ci) == (self._r, self._c)
                lit = key == "shift" and self._shift
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(accent if sel else (_c("surface3", "#33363d") if lit
                                                else _c("surface2", "#22252b")))
                p.drawRoundedRect(r, 7, 7)
                p.setPen(QColor("#15171b") if sel else (accent if lit else _c("text", "#f0f0f0")))
                p.drawText(r, Qt.AlignmentFlag.AlignCenter, self._label(key))
        x, y = 18, self.height() - FOOT_H + 4
        lf = QFont("DM Mono", 11); p.setFont(lf); p.setPen(_c("text_muted", "#9aa0aa"))
        for name, text in LEGEND:
            pm = icons.pixmap(name, 26)
            p.drawPixmap(int(x), int(y), pm)
            x += pm.width() + 4
            tw = p.fontMetrics().horizontalAdvance(text)
            p.drawText(int(x), int(y) + 19, text)
            x += tw + 18
        p.end()

    # ── behaviour ─────────────────────────────────────────────────────
    def popup_show(self):
        host = self.parentWidget()
        if host is not None:
            bottom = host.height()
            bar = getattr(host, "controller_hint_bar", None)
            if bar is not None and bar.isVisible():       # never cover the button prompts
                bottom = bar.mapTo(host, QPoint(0, 0)).y()
            self.move((host.width() - self.width()) // 2, max(0, bottom - self.height() - 6))
        self.show(); self.raise_()

    def top_global(self) -> int:
        return self.mapToGlobal(QPoint(0, 0)).y()

    def close_osk(self, submitted=False):
        if self._done:
            return
        self._done = True
        t = self.t
        self.close()
        self.closed.emit(t, submitted)

    def _move(self, d):
        row = self._rects[self._r]
        if d in ("left", "right"):
            self._c = (self._c + (1 if d == "right" else -1)) % len(row)
        else:
            cx = row[self._c][0].center().x()
            nr = max(0, min(len(self._rects) - 1, self._r + (1 if d == "down" else -1)))
            if nr != self._r:
                self._r = nr
                self._c = min(range(len(self._rects[nr])),
                              key=lambda i: abs(self._rects[nr][i][0].center().x() - cx))
        self.update()

    def _press(self):
        key = self._rects[self._r][self._c][1]
        if key == "shift":
            self._shift = not self._shift
        elif key == "space":
            self._ins(" ")
        elif key == "bksp":
            self._bksp()
        elif key == "clear":
            self.t.clear()
        elif key == "done":
            self.close_osk(False)
        else:
            self._ins(SHIFTED.get(key, key.upper()) if self._shift else key)
            if self._shift and len(self._text()) > 0:
                self._shift = False
        self.update()

    def handle(self, action, arg=None) -> bool:
        try:
            if action == "direction":
                self._move(arg)
            elif action == "activate":
                self._press()
            elif action == "back":
                self.close_osk(False)
            elif action == "letters":          # X
                self._bksp()
            elif action == "context_menu":     # Y
                self._ins(" ")
            elif action == "open_settings":    # Start
                self._enter()
            elif action == "page_prev":        # LB
                self._shift = not self._shift
            elif action == "favorite":         # LT
                self._caret(-1)
            elif action == "collection":       # RT
                self._caret(1)
        except RuntimeError:                   # target widget was destroyed
            self.close_osk(False)
        self.update()
        return True
