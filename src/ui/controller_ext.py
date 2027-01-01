"""
ui/controller_ext.py — controller round 2, installed at runtime by
MainWindow (see the one-line hook added by patch p09).

  * input-mode tracking  — "pad" after any controller input, "kbm" after real
                           keyboard / mouse / wheel input
  * pad-aware dialogs    — QMessageBox buttons get A/B/X/Y glyphs and A/B/X/Y
                           press them; text fields open the on-screen keyboard
  * on-screen keyboard   — opens when a text field is activated by the pad
  * X letter bar         — vertical A–Z jump list for the library grid
  * cursor ring          — white outer ring marking the controller's tile
                           while multi-select is active
  * hint bar             — rebuilt with button glyphs; shown only in pad mode
Everything is best-effort: any failure is logged and the original behaviour
carries on.
"""
import logging

from PyQt6.QtCore import Qt, QObject, QEvent, QTimer, QSize, QRectF, QPoint
from PyQt6.QtGui import QPainter, QColor, QFont, QPen, QIcon
from PyQt6.QtWidgets import (QApplication, QWidget, QLabel, QMessageBox, QLineEdit,
                             QInputDialog, QDialogButtonBox,
                             QTextEdit, QPlainTextEdit, QAbstractSpinBox)

from ui import controller_icons as icons
from ui.osk import OSK

try:
    from ui.style import COLORS
except Exception:  # pragma: no cover
    COLORS = {}

log = logging.getLogger(__name__)


def _col(k, d):
    return QColor(COLORS.get(k, d))


def _alive(w) -> bool:
    try:
        return w is not None and w.isVisible()
    except RuntimeError:
        return False


def is_text_input(w) -> bool:
    if isinstance(w, QLineEdit):
        return (not w.isReadOnly()) and not isinstance(w.parentWidget(), QAbstractSpinBox)
    return isinstance(w, (QTextEdit, QPlainTextEdit)) and not w.isReadOnly()


# ── Letter jump bar (X) ───────────────────────────────────────────────────

_LETTERS = ["#"] + [chr(c) for c in range(65, 91)]


def _gname(g) -> str:
    for k in ("title", "display_name", "folder_name"):
        try:
            v = g[k]
            if v:
                return str(v)
        except (KeyError, IndexError, TypeError):
            pass
    return ""


def _letter_of(name: str) -> str:
    for ch in name:
        if ch.isalnum():
            return ch.upper() if ch.isalpha() and ch.upper() in _LETTERS else "#"
    return "#"


class LetterBar(QWidget):
    W = 132

    def __init__(self, lv):
        super().__init__(lv)
        self.lv = lv
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        games = list(getattr(lv, "_filtered", []) or [])
        if games and isinstance(games[0], int):
            byid = {g["id"]: g for g in getattr(lv, "_all_games", [])}
            games = [byid.get(i, {}) for i in games]
        self.first = {}
        for i, g in enumerate(games):
            self.first.setdefault(_letter_of(_gname(g)), i)
        self.avail = [l for l in _LETTERS if l in self.first]
        self.bar = lv.scroll.verticalScrollBar()
        self.saved = (self.bar.value(), self._cur_index())
        self.idx = 0
        cur = self.saved[1]
        if cur is not None and cur < len(games):
            L = _letter_of(_gname(games[cur]))
            if L in self.avail:
                self.idx = self.avail.index(L)
        self.reposition()
        self.show(); self.raise_()

    def _cur_index(self):
        try:
            return self.lv._focus_index()
        except Exception:
            return None

    def reposition(self):
        h = min(self.lv.height() - 24, 27 * 22 + 70)
        self.resize(self.W, max(200, h))
        self.move(self.lv.width() - self.W - 26, max(8, (self.lv.height() - self.height()) // 2))

    def _focus(self, i):
        lv = self.lv
        if i is None:
            return
        try:
            lv._set_focused_index(i, ensure=False)
        except Exception:
            try:
                lv._focused_game_id = lv._filtered[i]["id"]
            except Exception:
                log.debug("_focus: ignored error", exc_info=True)

    def jump(self):
        i = self.first.get(self.avail[self.idx]) if self.avail else None
        if i is None:
            return
        self._focus(i)
        try:
            self.bar.setValue(int((i // max(1, self.lv._cols)) * self.lv._row_h))
        except Exception:
            log.debug("jump: ignored error", exc_info=True)
        self.update()

    def handle(self, action, arg=None):
        """Returns "confirm", "cancel" or None."""
        if action == "direction":
            if arg in ("up", "down") and self.avail:
                self.idx = max(0, min(len(self.avail) - 1, self.idx + (1 if arg == "down" else -1)))
                self.jump()
            elif arg == "right":
                return "confirm"
        elif action in ("activate", "letters"):
            return "confirm"
        elif action == "back":
            return "cancel"
        return None

    def cancel(self):
        val, idx = self.saved
        self._focus(idx)
        self.bar.setValue(val)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        accent = _col("accent", "#e8c76a")
        p.setBrush(QColor(15, 16, 20, 235)); p.setPen(QPen(accent, 2))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 12, 12)
        cur = self.avail[self.idx] if self.avail else ""
        # big preview letter
        p.setPen(accent); p.setFont(QFont("Rajdhani", 44, QFont.Weight.Bold))
        p.drawText(QRectF(6, 10, 80, 80), Qt.AlignmentFlag.AlignCenter, cur)
        # letter column
        col_x, top, bottom = self.W - 44, 12, self.height() - 70
        rh = max(12.0, min(22.0, (bottom - top) / len(_LETTERS)))
        p.setFont(QFont("DM Mono", 10))
        for i, L in enumerate(_LETTERS):
            r = QRectF(col_x, top + i * rh, 34, rh)
            if L == cur:
                p.setBrush(accent); p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(r.adjusted(0, 1, 0, -1), 5, 5)
                p.setPen(QColor("#15171b"))
            else:
                p.setPen(_col("text", "#f0f0f0") if L in self.first
                         else QColor(255, 255, 255, 55))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, L)
        # legend
        p.setFont(QFont("DM Mono", 9)); p.setPen(_col("text_muted", "#9aa0aa"))
        y = self.height() - 56
        for name, text in (("a", "Go"), ("b", "Cancel")):
            p.drawPixmap(14, y, icons.pixmap(name, 20))
            p.drawText(40, y + 15, text)
            y += 26
        p.end()


class _CursorRing(QWidget):
    def __init__(self, parent, color=None):
        super().__init__(parent)
        self._color = color or QColor(255, 255, 255, 235)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(self._color, 3))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5), 12, 12)
        p.end()


# ── Main extension object ─────────────────────────────────────────────────

_HINTS = [(["a"], "Select"), (["b"], "Back"), (["x"], "Letters"), (["y"], "Menu"),
          (["lb", "rb"], "Sidebar / Content"), (["lt", "rt"], "Favorite / Collection"),
          (["rs"], "Scroll"), (["start"], "Settings"), (["back"], "Search")]


class ControllerExt(QObject):
    def __init__(self, mw):
        super().__init__(mw)
        self.mw = mw
        self.mode = "kbm"
        self.osk = None
        self.letters = None
        self._last = QPoint(-100, -100)

        self._orig_action = mw._on_ctrl_action
        mw._on_ctrl_action = self.on_action
        self._orig_start = mw._start_controller
        mw._start_controller = self._start
        self._orig_conn = mw._on_ctrl_connected
        mw._on_ctrl_connected = self._connected

        QApplication.instance().installEventFilter(self)
        self._rebuild_hints()
        self.ring = _CursorRing(mw)
        self.sel_row = False
        self.sel_idx = 0
        self.sel_ring = _CursorRing(mw.library_view.selection_bar, _col("accent", "#e8c76a"))
        self._patch_tile_style()
        self._ring_timer = QTimer(self)
        self._ring_timer.timeout.connect(self._sync_ring)
        self._ring_timer.start(60)
        if getattr(mw, "controller_watcher", None) is not None:
            self._hook_watcher(mw.controller_watcher)

    # ── wiring ────────────────────────────────────────────────────────
    def _start(self):
        self._orig_start()
        self._hook_watcher(getattr(self.mw, "controller_watcher", None))

    def _hook_watcher(self, w):
        if w is not None and hasattr(w, "button_x"):
            w.button_x.connect(self._on_x)

    def _on_x(self):
        self.mw._on_ctrl_action("letters")

    def _connected(self, name):
        self.set_mode("pad")
        self._orig_conn(name)
        self._apply_hint()

    def _patch_tile_style(self):
        """While the pad is moving a cursor through a multi-selection, an
        UNselected tile must not wear the gold border (that means 'selected');
        the white cursor ring marks it instead."""
        try:
            from ui.library.game_tile import GameTile
        except Exception:
            return
        if getattr(GameTile, "_cx_patched", False) or not hasattr(GameTile, "_restyle"):
            return
        orig, ext = GameTile._restyle, self

        def _restyle(tile):
            orig(tile)
            neutral = ext._tile_neutral(tile)
            tile._cx_neutral = neutral
            if neutral:
                tile.setStyleSheet(
                    "QFrame { background: %s; border: 1px solid %s; border-radius: 10px; }"
                    % (COLORS.get("surface", "#14161a"), COLORS.get("border", "#2a2d34")))
        GameTile._restyle = _restyle
        GameTile._cx_patched = True

    def _tile_neutral(self, tile):
        try:
            fn = tile._multi_select_active_fn
            return (self.mode == "pad" and tile._focused and not tile._selected
                    and bool(fn and fn()))
        except Exception:
            return False

    def _fw(self):
        return QApplication.focusWidget() or self.mw.focusWidget()

    def _active_ok(self):
        mw = self.mw
        allowed = getattr(mw, "_ctrl_bg_allowed", None)
        bg = allowed() if allowed is not None else bool(getattr(mw, "_ctrl_bg_input", False))
        return mw.isActiveWindow() or bg

    # ── input mode ────────────────────────────────────────────────────
    def set_mode(self, m):
        if m == self.mode:
            return
        self.mode = m
        self._apply_hint()
        hook = getattr(self.mw, "_ctrl_input_mode_changed", None)
        if hook is not None:
            hook(m)
        for w in QApplication.topLevelWidgets():
            if isinstance(w, (QMessageBox, QInputDialog)) and w.isVisible():
                (self.decorate if m == "pad" else self.undecorate)(w)

    def _apply_hint(self):
        bar = getattr(self.mw, "controller_hint_bar", None)
        if bar is not None:
            bar.setVisible(self.mode == "pad" and bool(self.mw.controller_name()))

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t == QEvent.Type.Show:
            if isinstance(obj, (QMessageBox, QInputDialog)) and self.mode == "pad":
                self.decorate(obj)
                if isinstance(obj, QInputDialog):
                    QTimer.singleShot(60, lambda d=obj: self._auto_osk(d))
        elif t in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick,
                   QEvent.Type.Wheel, QEvent.Type.KeyPress, QEvent.Type.MouseMove):
            if ev.spontaneous():
                if t == QEvent.Type.MouseMove:
                    pos = ev.globalPosition().toPoint()
                    if (pos - self._last).manhattanLength() < 4:
                        return False
                    self._last = pos
                self.set_mode("kbm")
        return False

    # ── dialogs ───────────────────────────────────────────────────────
    @staticmethod
    def _buttons_of(dlg):
        if isinstance(dlg, QMessageBox):
            return [(b, dlg.buttonRole(b).name) for b in dlg.buttons()], dlg.defaultButton()
        box = dlg.findChild(QDialogButtonBox)
        if box is None:
            return [], None
        return [(b, box.buttonRole(b).name) for b in box.buttons()], None

    def _map_of(self, dlg):
        """button-key -> button, derived from roles (stateless: Python wrappers of
        dialogs Qt creates itself, e.g. QMessageBox.question(), don't persist)."""
        pairs, dflt = self._buttons_of(dlg)
        m, rest = {}, []
        for b, r in pairs:
            if r in ("AcceptRole", "YesRole") and "a" not in m:
                m["a"] = b
            elif r in ("RejectRole", "NoRole") and "b" not in m:
                m["b"] = b
            else:
                rest.append(b)
        rest.sort(key=lambda b: b is not dflt)
        for k in ("a", "x", "y"):
            if rest and k not in m:
                m[k] = rest.pop(0)
        return m

    def decorate(self, dlg):
        if dlg.property("cx_pad"):
            return
        for k, b in self._map_of(dlg).items():
            b.setProperty("cx_orig_icon", b.icon())
            b.setIcon(icons.icon(k, 24)); b.setIconSize(QSize(24, 24))
        dlg.setProperty("cx_pad", True)

    def undecorate(self, dlg):
        if not dlg.property("cx_pad"):
            return
        for b in self._map_of(dlg).values():
            ic = b.property("cx_orig_icon")
            b.setIcon(ic if ic is not None else QIcon())
        dlg.setProperty("cx_pad", False)

    def _msg_action(self, msg, action):
        self.decorate(msg)
        m = self._map_of(msg)
        key = {"activate": "a", "letters": "x", "context_menu": "y"}.get(action)
        if action == "back":
            b = m.get("b") or (m["a"] if len(m) == 1 else None)
            (b.click() if b else msg.reject())
        elif key and key in m:
            m[key].click()

    # ── on-screen keyboard ────────────────────────────────────────────
    def open_osk(self, target):
        if _alive(self.osk):
            return
        self.osk = OSK(target, self.mw, anchor=self.mw)
        self.osk.closed.connect(self._osk_closed)
        self.osk.popup_show()

    def _auto_osk(self, dlg):
        """A text-entry dialog opened with the pad: bring the keyboard up."""
        try:
            if self.mode != "pad" or not _alive(dlg) or _alive(self.osk):
                return
            le = dlg.findChild(QLineEdit)
            if le is None or not is_text_input(le):
                return
            le.setFocus()
            self.open_osk(le)
            top = self.osk.top_global()
            over = dlg.frameGeometry().bottom() - (top - 10)
            if over > 0:                      # nudge the dialog clear (X11 only; harmless elsewhere)
                dlg.move(dlg.x(), max(0, dlg.y() - over))
        except Exception:
            log.exception("[CONTROLLER] auto osk")

    def _dlg_action(self, dlg, action):
        self.decorate(dlg)
        m = self._map_of(dlg)
        fw = QApplication.focusWidget() or dlg.focusWidget()
        if action == "activate":
            if is_text_input(fw) and not (fw.text() if isinstance(fw, QLineEdit)
                                          else fw.toPlainText()):
                self.open_osk(fw)               # nothing typed yet: A = type
            elif "a" in m:
                m["a"].click()
            elif is_text_input(fw):
                self.open_osk(fw)
        elif action == "back":
            (m["b"].click() if "b" in m else dlg.reject())
        elif action == "letters" and "x" in m:
            m["x"].click()
        elif action == "context_menu" and "y" in m:
            m["y"].click()

    def _osk_closed(self, target, submitted):
        self.osk = None
        try:
            if QApplication.activeModalWidget() is None:
                target.clearFocus()
                mw = self.mw
                if target is getattr(mw.library_view, "search_box", None) \
                        and mw.stack.currentIndex() == 0:
                    cw = mw.library_view
                    if cw.controller_has_targets():
                        mw._ctrl_set_zone("content")
        except Exception:
            log.exception("[CONTROLLER] osk close")

    # ── letter bar ────────────────────────────────────────────────────
    def open_letters(self):
        mw = self.mw
        lv = mw.library_view
        if mw.stack.currentIndex() != 0 or not getattr(lv, "_filtered", None):
            return
        if mw._ctrl_zone != "content":
            mw._ctrl_set_zone("content")
        self.letters = LetterBar(lv)
        self.letters.jump()

    def close_letters(self, cancel):
        lb, self.letters = self.letters, None
        if lb is None:
            return
        if cancel:
            lb.cancel()
        lb.hide(); lb.deleteLater()

    # ── dispatch ──────────────────────────────────────────────────────
    def on_action(self, action, arg=None):
        gate = getattr(self.mw, "_ctrl_input_ignored", None)
        if gate is not None and gate():
            return                      # unfocused + background off / game running
        self.set_mode("pad")
        try:
            if self._handle(action, arg):
                return
        except Exception:
            log.exception("[CONTROLLER] ext handler failed")
        if action == "letters":
            return                      # X does nothing in the original dispatcher
        popup = QApplication.activePopupWidget()
        modal = QApplication.activeModalWidget()
        before = self._fw()
        self._orig_action(action, arg)
        if popup is None and modal is None and action in ("activate", "focus_search"):
            after = self._fw()
            if after is not before and is_text_input(after):
                self.open_osk(after)

    def _handle(self, action, arg) -> bool:
        if _alive(self.osk):
            return self.osk.handle(action, arg)
        self.osk = None
        if self.letters is not None:
            res = self.letters.handle(action, arg)
            if res:
                self.close_letters(cancel=(res == "cancel"))
            return True
        popup = QApplication.activePopupWidget()
        if popup is not None:
            return action == "letters"
        modal = QApplication.activeModalWidget()
        if modal is not None:
            if isinstance(modal, QMessageBox):
                if action in ("activate", "back", "letters", "context_menu"):
                    self._msg_action(modal, action)
                return True
            if isinstance(modal, QInputDialog):
                if action in ("activate", "back", "letters", "context_menu"):
                    self._dlg_action(modal, action)
                return action != "direction"
            fw = QApplication.focusWidget() or modal.focusWidget()
            if action == "activate" and is_text_input(fw):
                self.open_osk(fw)
                return True
            return action == "letters"
        if action == "letters":
            if self._active_ok():
                self.open_letters()
            return True
        if not self._active_ok():
            return False
        mw, lv = self.mw, self.mw.library_view
        if action == "focus_search":                      # Select/Back button
            mw.stack.setCurrentIndex(0)
            mw._ctrl_set_zone(None)
            self._exit_sel_row()
            lv.search_box.setFocus()
            self.open_osk(lv.search_box)
            return True
        if mw._ctrl_zone == "header" and mw.stack.currentIndex() == 0:
            if self.sel_row and not lv.selection_bar.isVisible():
                self._exit_sel_row()
            if self.sel_row:
                return self._sel_action(action, arg)
            if (action == "direction" and arg == "down" and lv.selection_bar.isVisible()):
                self._enter_sel_row()
                return True
            if action == "activate" and lv._HDR_NAMES[lv._hdr_idx] == "search":
                lv.search_box.setFocus()
                self.open_osk(lv.search_box)
                return True
        return False

    # ── selection-bar row (Actions / Clear Selection) ─────────────────
    def _enter_sel_row(self):
        lv = self.mw.library_view
        self.sel_row, self.sel_idx = True, 0
        lv.controller_header_set_visible(False)
        self._place_sel_ring()

    def _exit_sel_row(self, back_to_header=False):
        if not self.sel_row:
            return
        self.sel_row = False
        self.sel_ring.hide()
        if back_to_header:
            self.mw.library_view.controller_header_set_visible(True)

    def _place_sel_ring(self):
        lv = self.mw.library_view
        b = lv.selection_actions_btn if self.sel_idx == 0 else lv.selection_clear_btn
        self.sel_ring.setGeometry(b.geometry().adjusted(-4, -4, 4, 4))
        self.sel_ring.show(); self.sel_ring.raise_()

    def _sel_action(self, action, arg):
        mw, lv = self.mw, self.mw.library_view
        if action == "direction":
            if arg in ("left", "right"):
                self.sel_idx = 0 if arg == "left" else 1
                self._place_sel_ring()
            elif arg == "up":
                self._exit_sel_row(back_to_header=True)
            else:
                self._exit_sel_row()
                mw._ctrl_set_zone("content")
            return True
        if action == "activate":
            if self.sel_idx == 0:
                lv._on_selection_actions_clicked()
            else:
                lv._clear_selection()
                self._exit_sel_row()
                mw._ctrl_set_zone("content")
            return True
        if action == "back":
            self._exit_sel_row()
            mw._ctrl_set_zone("content")
            return True
        self._exit_sel_row()
        return False

    # ── cursor ring (multi-select clarity) ────────────────────────────
    def _sync_ring(self):
        try:
            mw, lv = self.mw, self.mw.library_view
            if self.sel_row and (mw._ctrl_zone != "header" or not lv.selection_bar.isVisible()):
                self._exit_sel_row()
            tile = lv._tiles_by_game_id.get(lv._focused_game_id)
            if tile is not None and getattr(tile, "_cx_neutral", False) != self._tile_neutral(tile):
                tile._restyle()
            show = (self.mode == "pad" and mw.stack.currentIndex() == 0
                    and mw._ctrl_zone == "content"
                    and getattr(lv, "_multi_select_active", False))
            if not show or tile is None or not tile.isVisible():
                self.ring.hide()
                return
            par = tile.parentWidget()
            if self.ring.parent() is not par:
                self.ring.setParent(par)
            self.ring.setGeometry(tile.geometry().adjusted(-4, -4, 4, 4))
            self.ring.show(); self.ring.raise_()
        except Exception:
            self.ring.hide()

    # ── hint bar ──────────────────────────────────────────────────────
    def _rebuild_hints(self):
        bar = getattr(self.mw, "controller_hint_bar", None)
        lay = bar.layout() if bar is not None else None
        if lay is None:
            return
        while lay.count():
            it = lay.takeAt(0)
            if it.widget() is not None:
                it.widget().deleteLater()
        style = (f"color: {COLORS.get('text_muted', '#9aa0aa')}; "
                 "background: transparent; border: none;")
        for names, text in _HINTS:
            for n in names:
                ic = QLabel(); ic.setPixmap(icons.pixmap(n, 20)); ic.setStyleSheet(style)
                lay.addWidget(ic)
            t = QLabel(text); t.setFont(QFont("DM Mono", 9)); t.setStyleSheet(style)
            lay.addWidget(t)
            lay.addSpacing(8)
        lay.addStretch()
        bar.setFixedHeight(32)


def install(mw):
    if getattr(mw, "_cx", None) is None:
        mw._cx = ControllerExt(mw)
    return mw._cx
