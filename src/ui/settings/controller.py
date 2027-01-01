"""ui.settings.controller — Settings page methods (split from settings_view.py, code unchanged)."""


from ui.widgets import SettingsToggle, scope_transparent
import logging

from PyQt6.QtWidgets import (
    QWidget, QLabel, QComboBox, QScrollArea, QAbstractButton,
    QApplication, QGridLayout
)
from PyQt6.QtCore import Qt, QPoint
from PyQt6.QtGui import QFont

import db
from ui.style import COLORS

log = logging.getLogger(__name__)

from ui.settings.widgets import (SectionHeader, SettingsRow)

class ControllerPageMixin:
    """Methods for this Settings page; mixed into SettingsView."""

    # ── Controller ────────────────────────────────────────────────────────

    _CONTROLLER_BUTTON_MAP = [
        ("D-pad / Left Stick", "Move between items"),
        ("A", "Select / confirm"),
        ("B", "Back / cancel"),
        ("A (hold)", "Multi-select a tile (like a mouse long-press)"),
        ("Y", "Open the right-click menu for a tile or sidebar collection"),
        ("LT", "Add the focused game (or selection) to favorites"),
        ("RT", "Add the focused game (or selection) to a collection"),
        ("LB", "Jump to the sidebar"),
        ("RB", "Toggle between the library and the header bar \u2014 sort, search, notifications, scan (left/right to choose, A to use)"),
        ("Right Stick", "Scroll the current page (Up/Down then continue from there)"),
        ("Start", "Open Settings; press again to return to where you were"),
        ("Back / Select", "Jump to the header bar"),
    ]

    def _build_controller_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Controller")
        layout.addWidget(SectionHeader("Gamepad Navigation"))

        explain = QLabel(
            "Navigate the library, sidebar, and this settings page with a "
            "connected gamepad. Uses SDL2's gamecontroller mappings, so "
            "most Xbox, PlayStation, and Switch Pro controllers work "
            "without extra setup."
        )
        explain.setFont(QFont("DM Sans", 11))
        explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        explain.setWordWrap(True)
        layout.addWidget(explain)

        self.fullscreen = SettingsToggle(db.get_setting("controller_fullscreen", "false") == "true")
        self.fullscreen.changed.connect(lambda enabled: self.window().set_controller_fullscreen(enabled))
        self._make_setting_row(layout, "controller_fullscreen", "Fullscreen mode",
                               "Start fullscreen with gamepad focus and navigation hints. Press F11 to toggle.",
                               self.fullscreen)
        # Button reference table
        table = QWidget()
        scope_transparent(table)
        grid = QGridLayout(table)
        grid.setContentsMargins(0, 4, 0, 12)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(6)
        for row, (button, action) in enumerate(self._CONTROLLER_BUTTON_MAP):
            btn_lbl = QLabel(button)
            btn_lbl.setFont(QFont("DM Mono", 10, QFont.Weight.DemiBold))
            btn_lbl.setStyleSheet(f"color: {COLORS['accent']}; background: transparent;")
            btn_lbl.setFixedWidth(150)
            grid.addWidget(btn_lbl, row, 0, Qt.AlignmentFlag.AlignTop)

            action_lbl = QLabel(action)
            action_lbl.setFont(QFont("DM Sans", 10))
            action_lbl.setStyleSheet(f"color: {COLORS['text_dim']}; background: transparent;")
            action_lbl.setWordWrap(True)
            grid.addWidget(action_lbl, row, 1)
        layout.addWidget(table)

        enabled = db.get_setting("controller_enabled", "true") == "true"
        ctrl_toggle = SettingsToggle(enabled)

        def _on_toggle(v):
            self._save("controller_enabled", "true" if v else "false")
            try:
                main_win = self.window()
                if hasattr(main_win, "_apply_controller_setting"):
                    main_win._apply_controller_setting()
            except Exception:
                log.debug("_on_toggle: ignored error", exc_info=True)
            self._refresh_controller_status()

        ctrl_toggle.changed.connect(_on_toggle)
        self._make_setting_row(layout, "controller_enabled",
                               "Enable Controller Support",
                               "Turn off to stop VaultPlay from reading gamepad "
                               "input entirely.",
                               ctrl_toggle)

        bg_toggle = SettingsToggle(
            db.get_setting("controller_background_input", "false") == "true")

        def _on_bg_toggle(v):
            self._save("controller_background_input", "true" if v else "false")
            try:
                main_win = self.window()
                if hasattr(main_win, "_apply_controller_setting"):
                    main_win._apply_controller_setting()
            except Exception:
                log.debug("_on_bg_toggle: ignored error", exc_info=True)

        bg_toggle.changed.connect(_on_bg_toggle)
        self._make_setting_row(layout, "controller_background_input",
                               "Controller works when window is unfocused",
                               "Keep reading gamepad input while another window "
                               "has focus (e.g. while a game is running). Off by "
                               "default so a game's own controller input doesn't "
                               "also drive VaultPlay.",
                               bg_toggle)

        status_row = SettingsRow(
            "Detected Controller",
            "Updates automatically when a controller connects or disconnects.")
        self.controller_status_lbl = QLabel("")
        self.controller_status_lbl.setFont(QFont("DM Mono", 9))
        status_row.add_control(self.controller_status_lbl)
        layout.addWidget(status_row)
        self._refresh_controller_status()

        pysdl2_note = QLabel(
            "Requires the pysdl2 Python package plus libSDL2 itself. On "
            "Arch, libSDL2 is the `sdl2` pacman package (you likely "
            "already have it); pysdl2 is the separate Python binding and "
            "isn't in the official repos, so install it with `pip install "
            "pysdl2 --break-system-packages` (an AUR package, "
            "python-pysdl2, also exists if you'd rather not use pip "
            "directly). If either piece is missing, this toggle has no "
            "effect — the app runs exactly as it does without a "
            "controller."
        )
        pysdl2_note.setFont(QFont("DM Sans", 10))
        pysdl2_note.setStyleSheet(f"color: {COLORS['text_muted']}; padding-top: 8px;")
        pysdl2_note.setWordWrap(True)
        layout.addWidget(pysdl2_note)

        layout.addStretch()
        return scroll

    def _refresh_controller_status(self):
        if not hasattr(self, "controller_status_lbl"):
            return
        name = ""
        try:
            main_win = self.window()
            if hasattr(main_win, "controller_name"):
                name = main_win.controller_name()
        except Exception:
            log.debug("_refresh_controller_status: ignored error", exc_info=True)
        if name:
            self.controller_status_lbl.setText(f"● {name}")
            self.controller_status_lbl.setStyleSheet("color: #4ade80;")
        else:
            self.controller_status_lbl.setText("○ Not connected")
            self.controller_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")

    def _on_controller_status_changed(self, name: str):
        """Connected by MainWindow to its own controller_status_changed
        signal (see main_window.py) — live-updates the status label on
        connect/disconnect while this page may or may not be the one
        currently showing. No-op if the page was never built yet."""
        self._refresh_controller_status()

    # ── Controller Support (gamepad navigation) ─────────────────────────────
    # Two focus levels. Level 1 (the default): up/down move between nav
    # items, switching the page as focus moves — there's nothing further
    # to confirm on A at this level. Pressing "right" DIVES into the
    # current page's own controls (level 2): up/down walk every focusable
    # control on that page in the order it was built (Qt's native focus
    # chain, scoped to that page's own widgets so it can never leak focus
    # into the sidebar or another page), and "left" (or B) steps back out
    # to the nav list. A toggles/clicks/opens whatever's focused at level 2.

    @staticmethod
    def _is_descendant(widget, ancestor) -> bool:
        p = widget
        while p is not None:
            if p is ancestor:
                return True
            p = p.parentWidget()
        return False

    def _current_page_container(self):
        """The QWidget actually holding this page's controls (the inner
        container handed to QScrollArea.setWidget() by _scrollable_page()),
        or None if the current stack page isn't a QScrollArea built that way."""
        page = self._pages_stack.currentWidget()
        if isinstance(page, QScrollArea):
            return page.widget()
        return None

    def _focusable_descendants(self, container) -> list:
        """Every control inside `container` that can take keyboard focus,
        sorted into VISUAL reading order (top-to-bottom, then left-to-
        right within a row). Qt's own child order isn't reliable for that
        on pages whose rows are rebuilt dynamically (install paths,
        categories, tags — new rows are appended after the page's static
        controls no matter where they sit on screen), so position is
        measured directly instead. Controls whose vertical centers are
        within a few pixels of each other count as the same row, so a
        text field and its Browse button side by side stay left-to-right.
        Explicitly scoped to `container`'s own descendants (never the
        whole window) so this can never wander into the sidebar or
        another page's controls."""
        items = []
        for w in container.findChildren(QWidget):
            if (w.focusPolicy() != Qt.FocusPolicy.NoFocus
                    and w.isVisibleTo(container) and w.isEnabled()):
                pos = w.mapTo(container, QPoint(0, 0))
                items.append((pos.y() + w.height() // 2, pos.x(), w))
        items.sort(key=lambda t: (t[0], t[1]))

        rows = []   # each: [anchor_center_y, [(x, widget), ...]]
        for cy, x, w in items:
            if rows and abs(cy - rows[-1][0]) <= 12:
                rows[-1][1].append((x, w))
            else:
                rows.append([cy, [(x, w)]])
        return [w for _cy, row in rows
                for _x, w in sorted(row, key=lambda t: t[0])]

    # Controls whose vertical centers are within this many px share a row.
    _CTRL_ROW_TOL = 12

    @staticmethod
    def _pick_neighbor(rects: dict, cur, direction: str, row_tol: int = 12):
        """
        Pure geometry: given {key: (x, y, w, h)} for every focusable control
        and the key of the current one, return the key to move to (or None).

          left / right : stay on the SAME row, nearest control on that side.
          up / down    : go to the nearest row above/below, and within that
                         row pick the control that best lines up with the
                         current one (largest horizontal overlap, else the
                         nearest centre). So a name field moves to the next
                         name field, and a button column stays a button
                         column, instead of walking across each row.
        """
        if cur not in rects:
            return None
        x, y, w, h = rects[cur]
        cx, cy = x + w / 2.0, y + h / 2.0

        def cen(k):
            kx, ky, kw, kh = rects[k]
            return kx + kw / 2.0, ky + kh / 2.0

        others = [k for k in rects if k != cur]
        if direction in ("left", "right"):
            same = [k for k in others if abs(cen(k)[1] - cy) <= row_tol]
            if direction == "right":
                side = [k for k in same if cen(k)[0] > cx]
                return min(side, key=lambda k: cen(k)[0]) if side else None
            side = [k for k in same if cen(k)[0] < cx]
            return max(side, key=lambda k: cen(k)[0]) if side else None

        if direction == "down":
            below = [k for k in others if cen(k)[1] > cy + row_tol]
            if not below:
                return None
            row_y = min(cen(k)[1] for k in below)
            row = [k for k in below if abs(cen(k)[1] - row_y) <= row_tol]
        elif direction == "up":
            above = [k for k in others if cen(k)[1] < cy - row_tol]
            if not above:
                return None
            row_y = max(cen(k)[1] for k in above)
            row = [k for k in above if abs(cen(k)[1] - row_y) <= row_tol]
        else:
            return None

        def score(k):
            kx, ky, kw, kh = rects[k]
            overlap = max(0.0, min(x + w, kx + kw) - max(x, kx))
            return (-overlap, abs(cen(k)[0] - cx))
        return min(row, key=score)

    def _ctrl_neighbor(self, fw, cands: list, direction: str, body):
        """Map the focused widget (or the candidate that contains it, e.g.
        a spin box's inner line edit) onto _pick_neighbor() geometry."""
        cur = fw
        while cur is not None and cur not in cands:
            cur = cur.parentWidget()
        if cur is None:
            return None
        rects = {}
        for w in cands:
            p = w.mapTo(body, QPoint(0, 0))
            rects[w] = (p.x(), p.y(), w.width(), w.height())
        return self._pick_neighbor(rects, cur, direction, self._CTRL_ROW_TOL)

    def _focus_first_in_page(self) -> bool:
        body = self._current_page_container()
        if body is None:
            return False
        cands = self._focusable_descendants(body)
        if not cands:
            return False
        self._ctrl_focus(cands[0])
        return True

    def _ctrl_ring(self):
        page = self._pages_stack.currentWidget()
        if not isinstance(page, QScrollArea):
            return None
        ring = self._rings.get(page)
        if ring is None:
            from ui.focus_ring import FocusRing
            ring = self._rings[page] = FocusRing(page)
        return ring

    def _ctrl_focus(self, widget):
        widget.setFocus(Qt.FocusReason.OtherFocusReason)
        self._ctrl_scroll_into_view(widget)
        ring = self._ctrl_ring()
        if ring is not None:
            ring.show_for(widget)

    def _ctrl_hide_rings(self):
        for ring in getattr(self, "_rings", {}).values():
            ring.clear()

    def _ctrl_scroll_into_view(self, widget):
        page = self._pages_stack.currentWidget()
        if isinstance(page, QScrollArea):
            try:
                page.ensureWidgetVisible(widget, 20, 60)
            except Exception:
                log.debug("_ctrl_scroll_into_view: ignored error", exc_info=True)

    def controller_has_targets(self) -> bool:
        return bool(self._nav_items)

    def controller_focus_default(self) -> bool:
        if not self._nav_items:
            return False
        self.search_settings.clear()
        self._ctrl_focus_visible = True
        self._ctrl_in_content = False
        self._show_page(self._current_page)
        return True

    def controller_move(self, direction: str) -> bool:
        if not self._ctrl_in_content:
            if direction in ("up", "down"):
                if not self._nav_items:
                    return False
                i = self._current_page + (-1 if direction == "up" else 1)
                if not (0 <= i < len(self._nav_items)):
                    return False
                self._show_page(i)
                return True
            if direction == "right" and self._focus_first_in_page():
                self._ctrl_in_content = True
                self._show_page(self._current_page)   # repaint — drop the nav ring
                return True
            return False

        # ── Level 2: inside the page's own controls ─────────────────────────
        body = self._current_page_container()
        fw = QApplication.focusWidget()
        if body is None or fw is None or not self._is_descendant(fw, body):
            # Focus drifted somewhere unexpected (e.g. the page was
            # rebuilt out from under it) — fall back to the nav list
            # rather than getting stuck.
            self._ctrl_in_content = False
            self._show_page(self._current_page)
            return self.controller_move(direction)

        if direction not in ("left", "right", "up", "down"):
            return False
        cands = self._focusable_descendants(body)
        target = self._ctrl_neighbor(fw, cands, direction, body)
        if target is not None:
            self._ctrl_focus(target)
            return True
        if direction == "left":
            # Nothing further left on this row — step back out to the
            # settings page list.
            fw.clearFocus()
            self._ctrl_in_content = False
            self._show_page(self._current_page)
            return True
        return False

    def controller_activate(self):
        if not self._ctrl_in_content:
            return   # moving focus already switched the page — nothing to confirm
        fw = QApplication.focusWidget()
        if fw is None:
            return
        if isinstance(fw, SettingsToggle):
            fw.toggle()
        elif isinstance(fw, QComboBox):
            fw.showPopup()
        elif isinstance(fw, QAbstractButton) and fw.isEnabled():
            fw.click()

    def controller_back(self) -> bool:
        """B while focus is inside a page's own controls — step back out
        to the nav list instead of leaving Settings entirely. Returns
        False (unconsumed) when focus was already on the nav list, so
        MainWindow's normal 'B leaves this page' handling applies."""
        if not self._ctrl_in_content:
            return False
        fw = QApplication.focusWidget()
        if fw is not None:
            fw.clearFocus()
        self._ctrl_in_content = False
        self._show_page(self._current_page)
        return True

    def controller_scroll(self, delta: int):
        """Right-stick scroll — applies to whichever page is current,
        regardless of focus level."""
        page = self._pages_stack.currentWidget()
        if isinstance(page, QScrollArea):
            bar = page.verticalScrollBar()
            bar.setValue(bar.value() + delta)

    def set_controller_focus_visible(self, visible: bool):
        self._ctrl_focus_visible = visible
        if not visible and self._ctrl_in_content:
            fw = QApplication.focusWidget()
            if fw is not None:
                fw.clearFocus()
            self._ctrl_in_content = False
        self._show_page(self._current_page)
