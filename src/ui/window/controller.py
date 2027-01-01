"""ui.window.controller — MainWindow: controller/gamepad support — zones, signal slots,
dispatch and popup/modal driving (split from main_window.py, code unchanged)."""
import logging
from typing import Optional
from PyQt6.QtWidgets import (
    QApplication, QLineEdit, QAbstractButton, QDialog,
    QAbstractItemView
)
from PyQt6.QtCore import Qt, QEvent
from PyQt6.QtGui import QKeyEvent
import db
log = logging.getLogger(__name__)


class MainWindowControllerMixin:
    """Methods of MainWindow; mixed into it."""

    # ── Controller Support (Phase A: sidebar + library grid) ─────────────────
    # controller.py's ControllerWatcher thread emits abstract navigation
    # signals; everything below turns them into focus moves. Scope so far:
    # sidebar, library grid, back navigation, Start → Settings, Select →
    # search. Game Detail / Settings-nav focus is Phase B (the "content"
    # zone is a no-op on those pages for now). Purely additive: with no
    # controller connected nothing here ever runs.

    def set_controller_fullscreen(self, enabled):
        db.set_setting("controller_fullscreen", "true" if enabled else "false")
        self.settings_view.fullscreen.setChecked(enabled)
        if enabled:
            if not self.isFullScreen():
                self._was_maximized = self.isMaximized()
            self.showFullScreen()
            self._ctrl_set_zone("content" if self._ctrl_content_widget() else "sidebar")
        elif getattr(self, "_was_maximized", False):
            self.showMaximized()
        else:
            self.showNormal()

    def controller_name(self) -> str:
        return self._controller_name

    def _apply_controller_setting(self):
        """Start/stop the watcher to match settings key 'controller_enabled'
        (default on). Safe to call repeatedly — Settings calls this after
        its toggle changes."""
        enabled = db.get_setting("controller_enabled", "true") == "true"
        self._ctrl_bg_input = (
            db.get_setting("controller_background_input", "false") == "true")
        if self.controller_watcher is not None:
            try:
                self.controller_watcher.long_press_ms = int(
                    db.get_setting("selection_long_press_ms", "500"))
            except (TypeError, ValueError):
                pass
        if enabled and self.controller_watcher is None:
            self._start_controller()
        elif not enabled and self.controller_watcher is not None:
            self._stop_controller()

    def _game_is_running(self) -> bool:
        """True while any game VaultPlay is tracking is still running (a live
        PlaytimeWatcher - covers fresh launches and games re-attached after a
        restart)."""
        try:
            return any(w.isRunning() for w in list(self._playtime_watchers.values()))
        except Exception:
            return False

    def _ctrl_bg_allowed(self) -> bool:
        """May the controller drive VaultPlay while another app has focus?
        Only if the user turned on background input AND no game is running -
        otherwise button presses meant for the game (A, Start...) would also
        click things in VaultPlay behind it."""
        return bool(self._ctrl_bg_input) and not self._game_is_running()

    def _ctrl_window_active(self) -> bool:
        """The main window is focused — or a trailer playing fullscreen in
        its own window (ui.detail.video_player), which still belongs to this page."""
        if self.isActiveWindow():
            return True
        aw = QApplication.activeWindow()
        return bool(aw is not None and aw.property("vaultplayTrailerFullscreen"))

    def _ctrl_input_ignored(self) -> bool:
        """True when a pad input must be dropped outright: VaultPlay isn't the
        focused application and background input isn't allowed right now."""
        return QApplication.activeWindow() is None and not self._ctrl_bg_allowed()

    def _start_controller(self):
        try:
            from core import controller as controller_mod
        except Exception as e:
            log.info("[CONTROLLER] controller module unavailable: %s", e)
            return
        if not controller_mod.is_available():
            log.info("[CONTROLLER] pysdl2 not installed — controller navigation disabled")
            return
        w = controller_mod.ControllerWatcher(parent=self)
        # Bound methods (not lambdas) so PyQt delivers these on the GUI
        # thread via a queued connection.
        w.direction.connect(self._on_ctrl_direction)
        w.activate.connect(self._on_ctrl_activate)
        w.back.connect(self._on_ctrl_back)
        w.context_menu.connect(self._on_ctrl_context_menu)
        w.page_prev.connect(self._on_ctrl_page_prev)
        w.page_next.connect(self._on_ctrl_page_next)
        w.scroll.connect(self._on_ctrl_scroll)
        w.open_settings.connect(self._on_ctrl_open_settings)
        w.focus_search.connect(self._on_ctrl_focus_search)
        w.activate_long.connect(self._on_ctrl_activate_long)
        w.favorite.connect(self._on_ctrl_favorite)
        w.collection.connect(self._on_ctrl_collection)
        try:
            w.long_press_ms = int(db.get_setting("selection_long_press_ms", "500"))
        except (TypeError, ValueError):
            pass
        w.controller_connected.connect(self._on_ctrl_connected)
        w.controller_disconnected.connect(self._on_ctrl_disconnected)
        self.controller_watcher = w
        w.start()
        log.info("[CONTROLLER] ControllerWatcher started")

    def _stop_controller(self):
        w = self.controller_watcher
        if w is None:
            return
        self.controller_watcher = None
        w.stop()
        w.deleteLater()
        self._ctrl_set_zone(None)
        self.controller_hint_bar.hide()
        if self._controller_name:
            self._controller_name = ""
            self.controller_status_changed.emit("")

    # ── Signal slots (all funnel into _on_ctrl_action) ───────────────────

    def _on_ctrl_direction(self, d: str):    self._on_ctrl_action("direction", d)

    def _on_ctrl_activate(self):             self._on_ctrl_action("activate")

    def _on_ctrl_back(self):                 self._on_ctrl_action("back")

    def _on_ctrl_context_menu(self):         self._on_ctrl_action("context_menu")

    def _on_ctrl_page_prev(self):            self._on_ctrl_action("page_prev")

    def _on_ctrl_page_next(self):            self._on_ctrl_action("page_next")

    def _on_ctrl_open_settings(self):        self._on_ctrl_action("open_settings")

    def _on_ctrl_focus_search(self):         self._on_ctrl_action("focus_search")

    def _on_ctrl_activate_long(self):        self._on_ctrl_action("activate_long")

    def _on_ctrl_favorite(self):             self._on_ctrl_action("favorite")

    def _on_ctrl_collection(self):           self._on_ctrl_action("collection")

    def _on_ctrl_scroll(self, delta: int):
        """Right stick — scrolls whatever page is currently showing,
        independent of the D-pad/sidebar zone model above (no "zone"
        gating here: the stick should scroll the visible page regardless
        of whether focus is currently on the sidebar or the content)."""
        if not self._ctrl_window_active() and not self._ctrl_bg_allowed():
            return
        target = self._ctrl_scroll_target()
        if target is not None and hasattr(target, "controller_scroll"):
            target.controller_scroll(delta)

    def _ctrl_scroll_target(self):
        """Like _ctrl_content_widget(), but also includes the Wishlist
        page — scrolling only needs a QScrollArea to nudge, not the full
        D-pad focus API the Wishlist grid doesn't have yet."""
        return {0: self.library_view, 1: self.detail_view,
                2: self.settings_view, 3: self.wishlist_view
                }.get(self.stack.currentIndex())

    def _on_ctrl_connected(self, name: str):
        self._controller_name = name
        log.info("[CONTROLLER] Connected: %s", name)
        self.library_view.show_status(f"🎮 Controller connected: {name}", timeout=3000)
        self.controller_hint_bar.show()
        self.controller_status_changed.emit(name)

    def _on_ctrl_disconnected(self):
        self._controller_name = ""
        log.info("[CONTROLLER] Disconnected")
        self._ctrl_set_zone(None)
        self.controller_hint_bar.hide()
        self.library_view.show_status("🎮 Controller disconnected", timeout=3000)
        self.controller_status_changed.emit("")

    # ── Dispatch ──────────────────────────────────────────────────────────

    def _on_ctrl_action(self, action: str, arg=None):
        # Hard stop before anything else (even popup/modal routing): another app
        # has focus and background input is off - or a game is running.
        if self._ctrl_input_ignored():
            return
        # Order matters: an open menu/popup or modal dialog must receive
        # the input, never the window underneath it (otherwise A would
        # open a game while a context menu is showing).
        popup = QApplication.activePopupWidget()
        if popup is not None:
            self._ctrl_drive_popup(popup, action, arg)
            return
        modal = QApplication.activeModalWidget()
        if modal is not None:
            self._ctrl_drive_modal(modal, action, arg)
            return
        # Ignore input while another window (e.g. a running game) has focus —
        # SDL reads the pad even when VaultPlay isn't the active window; only
        # act on it then if the user enabled 'controller works unfocused'.
        if not self._ctrl_window_active() and not self._ctrl_bg_allowed():
            return

        if action == "open_settings":
            self._ctrl_toggle_settings()
            return
        if action == "focus_search":
            if self._ctrl_zone == "header" and self.stack.currentIndex() == 0:
                self._ctrl_set_zone("content")
                return
            self.stack.setCurrentIndex(0)
            self._ctrl_enter_header("search")
            return
        if action == "back":
            self._ctrl_back()
            return
        if action == "page_prev":
            self._ctrl_set_zone("sidebar")
            return
        if action == "page_next":
            if self._ctrl_zone == "content" and self.stack.currentIndex() == 0:
                self._ctrl_enter_header()
                return
            if self._ctrl_zone == "header":
                self._ctrl_set_zone("content")
                return
            cw = self._ctrl_content_widget()
            if cw is not None and cw.controller_has_targets():
                self._ctrl_set_zone("content")
            return

        # LT / RT / long-press A only act once the focus ring is awake.
        if action in ("activate_long", "favorite", "collection"):
            if self._ctrl_zone == "content":
                cw = self._ctrl_content_widget()
                fn = getattr(cw, {"activate_long": "controller_long_press",
                                  "favorite": "controller_favorite",
                                  "collection": "controller_collection"}[action], None)
                if fn is not None:
                    fn()
            return

        # direction / activate / context_menu: first input just wakes the
        # focus ring up (console-style) instead of also acting.
        if self._ctrl_zone is None:
            self._ctrl_wake()
            return

        if self._ctrl_zone == "header":
            self._ctrl_header_action(action, arg)
            return

        if action == "direction":
            if self._ctrl_zone == "sidebar":
                self.sidebar.controller_move(arg)
            else:
                cw = self._ctrl_content_widget()
                if cw is not None:
                    cw.controller_move(arg)
        elif action == "activate":
            if self._ctrl_zone == "sidebar":
                self.sidebar.controller_activate()
            else:
                cw = self._ctrl_content_widget()
                if cw is not None:
                    cw.controller_activate()
        elif action == "context_menu":
            if self._ctrl_zone == "sidebar":
                self.sidebar.controller_context_menu()
            elif self._ctrl_zone == "content" and self.stack.currentIndex() == 0:
                self.library_view.controller_context_menu()

    def _ctrl_content_widget(self):
        """The current stack page's controller_* target, or None for a
        page with no Phase A/B support (the Wishlist grid isn't gamepad-
        navigable yet)."""
        idx = self.stack.currentIndex()
        if idx == 0:
            return self.library_view
        if idx == 1:
            return self.detail_view
        if idx == 2:
            return self.settings_view
        return None

    def _ctrl_wake(self):
        fw = QApplication.focusWidget()
        if isinstance(fw, QLineEdit):
            fw.clearFocus()   # e.g. leaving the search box after Select
        cw = self._ctrl_content_widget()
        if cw is not None and cw.controller_has_targets():
            self._ctrl_set_zone("content")
        else:
            self._ctrl_set_zone("sidebar")

    def _ctrl_input_mode_changed(self, mode: str):
        """Controller focus rings only make sense while the controller is in
        use: switching to mouse/keyboard hides whichever ring is showing
        (sidebar, header, the page's own focus, Settings); picking the
        controller up again brings the same one back where it was."""
        try:
            idx = self.stack.currentIndex()
            zone = getattr(self, "_ctrl_zone", None)
            if mode == "kbm":
                self._ctrl_hidden_ring = (idx, zone)
                self.sidebar.controller_set_focus_visible(False)
                self.library_view.controller_header_set_visible(False)
                if idx == 2:
                    self.settings_view.set_controller_focus_visible(False)
                elif zone == "content":
                    cw = self._ctrl_content_widget()
                    if cw is not None:
                        cw.set_controller_focus_visible(False)
                return
            hidden = getattr(self, "_ctrl_hidden_ring", None)
            self._ctrl_hidden_ring = None
            if hidden is None or hidden[0] != idx:
                return                  # page changed meanwhile: nothing to restore
            if idx == 2:
                self.settings_view.set_controller_focus_visible(True)
            elif zone == "sidebar":
                self.sidebar.controller_set_focus_visible(True)
            elif zone == "header":
                self.library_view.controller_header_set_visible(True)
            elif zone == "content":
                cw = self._ctrl_content_widget()
                if cw is not None:
                    cw.set_controller_focus_visible(True)
        except Exception:
            log.debug("_ctrl_input_mode_changed: ignored error", exc_info=True)

    def _ctrl_set_zone(self, zone: Optional[str]):
        self._ctrl_zone = zone
        self.library_view.controller_header_set_visible(zone == "header")
        if zone == "sidebar":
            self.sidebar.controller_focus_default()
        else:
            self.sidebar.controller_set_focus_visible(False)
        # Only ever touch the widget matching the PAGE ACTUALLY SHOWING —
        # not every content widget indiscriminately. A page that was never
        # loaded this session (e.g. the detail view, before any game has
        # been opened) can have incomplete internal state, and calling
        # into it anyway was the root cause of a real crash (pressing LB
        # on the Settings page with the detail page never having been
        # visited — see game_detail.py's completion_combo guard).
        cw = self._ctrl_content_widget()
        if cw is None:
            return
        if zone == "content":
            cw.controller_focus_default()
        else:
            cw.set_controller_focus_visible(False)

    def _ctrl_back(self):
        idx = self.stack.currentIndex()
        if idx == 1:
            # Carousel inner mode: B steps out of it first.
            if self.detail_view.controller_back():
                return
            self._on_detail_back()
            return
        if idx == 2:
            # Settings has its own two-level focus (nav list, then a
            # page's own controls) — B should step back OUT of a page's
            # controls to the nav list first, only actually leaving
            # Settings once focus was already on the nav list.
            if self.settings_view.controller_back():
                return
            self._show_library()
            return
        if idx == 3:
            self._show_library()
            return
        fw = QApplication.focusWidget()
        if isinstance(fw, QLineEdit):
            fw.clearFocus()
            return
        if self._ctrl_zone == "header":
            self._ctrl_set_zone("content")
            return
        self.library_view.controller_back()

    # ── Menus / dialogs ───────────────────────────────────────────────────

    def _ctrl_send_tab(self, target, backward: bool):
        key = Qt.Key.Key_Backtab if backward else Qt.Key.Key_Tab
        mods = (Qt.KeyboardModifier.ShiftModifier if backward
                else Qt.KeyboardModifier.NoModifier)
        for etype in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            QApplication.sendEvent(target, QKeyEvent(etype, key, mods))

    def _on_stack_changed_ctrl(self, index: int):
        if index == 2 and self._ctrl_cur_index != 2:
            self._ctrl_return_index = self._ctrl_cur_index
        self._ctrl_cur_index = index

    def _ctrl_toggle_settings(self):
        '''Start: open Settings; Start again returns to the previous page
        (without reloading it) and restores the previous focus zone.'''
        if self.stack.currentIndex() != 2:
            self._ctrl_return_zone = self._ctrl_zone
            self._show_settings()
            return
        try:
            self.settings_view.set_controller_focus_visible(False)
        except Exception:
            log.debug("_ctrl_toggle_settings: ignored error", exc_info=True)
        back = self._ctrl_return_index if self._ctrl_return_index in (0, 1, 3) else 0
        self.stack.setCurrentIndex(back)
        zone = self._ctrl_return_zone
        if zone == "content":
            # Re-show the ring where it was instead of resetting to the default row.
            self._ctrl_zone = "content"
            self.sidebar.controller_set_focus_visible(False)
            cw = self._ctrl_content_widget()
            if cw is not None:
                cw.set_controller_focus_visible(True)
        else:
            self._ctrl_set_zone(zone)

    def _ctrl_enter_header(self, item=None):
        self._ctrl_set_zone("header")
        if item:
            self.library_view.controller_header_focus_item(item)

    def _ctrl_header_action(self, action: str, arg):
        lv = self.library_view
        fw = QApplication.focusWidget()
        typing = isinstance(fw, QLineEdit)
        if action == "direction":
            if typing:
                fw.clearFocus()
            if arg in ("left", "right"):
                lv.controller_header_move(arg)
            elif arg == "down":
                self._ctrl_set_zone("content")
        elif action == "activate":
            if typing:
                fw.clearFocus()
            else:
                lv.controller_header_activate()

    def _ctrl_drive_popup(self, popup, action: str, arg):
        """Route input into an open QMenu / popup panel as key presses."""
        keys = {"up": Qt.Key.Key_Up, "down": Qt.Key.Key_Down,
                "left": Qt.Key.Key_Left, "right": Qt.Key.Key_Right}
        key = None
        if action == "direction":
            key = keys.get(arg)
        elif action == "activate":
            key = Qt.Key.Key_Return
        elif action in ("back", "context_menu"):
            key = Qt.Key.Key_Escape
        if key is None:
            return
        # A combo box's dropdown is a container frame wrapping a list
        # view; real key presses land on that view (via the popup's focus
        # widget), not on the frame itself — sending them to the frame
        # opens the popup fine but never moves or confirms anything. A
        # QMenu/plain popup has no item view inside it and just gets the
        # keys directly; a QCompleter popup IS the view, so findChild()
        # (which excludes self) correctly falls through to `popup`.
        target = (popup.focusWidget()
                  or popup.findChild(QAbstractItemView)
                  or popup)
        for etype in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            QApplication.sendEvent(
                target, QKeyEvent(etype, key, Qt.KeyboardModifier.NoModifier))

    def _ctrl_drive_modal(self, modal, action: str, arg):
        """Minimal modal-dialog support: B closes, D-pad moves focus, A
        presses the focused button. Full per-dialog control is Phase-B/v2."""
        if action == "back":
            if isinstance(modal, QDialog):
                modal.reject()
            return
        fw = QApplication.focusWidget() or modal
        if action == "direction":
            # focusNextChild()/focusPreviousChild() are protected and raise
            # RuntimeError on widgets Qt created itself — use Tab/Backtab.
            if isinstance(fw, QLineEdit) and arg in ("left", "right"):
                return
            self._ctrl_send_tab(fw, backward=arg in ("up", "left"))
        elif action == "activate":
            if isinstance(fw, QAbstractButton):
                fw.click()
            else:
                for etype in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                    QApplication.sendEvent(fw, QKeyEvent(
                        etype, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
