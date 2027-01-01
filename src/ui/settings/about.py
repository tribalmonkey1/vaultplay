"""ui.settings.about — Settings page methods (split from settings_view.py, code unchanged)."""


from core.utils import utcnow as _utcnow
import logging
from pathlib import Path

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QScrollArea
)
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont

import db
from core import desktop_integration
from core import update_check
from ui.style import COLORS, accent_button_style

log = logging.getLogger(__name__)

from ui.settings.widgets import (ActionButton, SectionHeader, SettingsRow)

class AboutPageMixin:
    """Methods for this Settings page; mixed into SettingsView."""

    def _open_personal_data(self, mode: str):
        from ui.settings.personal_data_dialog import PersonalDataDialog
        dlg = PersonalDataDialog(mode, parent=self)
        if mode == "import" and not dlg.load_file():
            return
        dlg.exec()
        if dlg.imported:
            # imported Interface Scale values apply now (the master on restart)
            from ui import scaling
            scaling.reset_cache()
            for area in scaling.AREA_KEYS:
                scaling.reapply_area(area)
            scaling.apply_sidebar_width()
            # the settings pages show the old values; the library its old data
            self.reload_requested.emit()
            try:
                self.load_settings()
            except Exception:
                log.debug("reloading settings pages after import failed", exc_info=True)

    def _build_about_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("About VaultPlay")

        version = self.APP_VERSION

        ver_box = QWidget()
        ver_box.setObjectName("aboutVerBox")
        ver_box.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        ver_box.setStyleSheet(
            f"#aboutVerBox {{ background: {COLORS['surface2']};"
            f" border: 1px solid {COLORS['border']}; border-radius: 10px; }}")
        ver_l = QVBoxLayout(ver_box)
        ver_l.setContentsMargins(20, 16, 20, 16)
        ver_l.setSpacing(6)

        ver_title = QLabel(f"VaultPlay  v{version}")
        ver_title.setFont(QFont("Rajdhani", 18, QFont.Weight.Bold))
        ver_title.setStyleSheet(f"color: {COLORS['accent']}; background: transparent;")
        ver_l.addWidget(ver_title)

        status_lbl = QLabel("Pre-release — In active development")
        status_lbl.setFont(QFont("DM Mono", 10))
        status_lbl.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
        ver_l.addWidget(status_lbl)

        layout.addWidget(ver_box)
        layout.addSpacing(20)

        # ── Desktop integration (AppImage only) ──────────────────────────────
        if update_check.is_running_as_appimage():
            layout.addWidget(SectionHeader("Desktop Integration"))
            self._menu_row = SettingsRow(
                "Application Menu",
                "Adds VaultPlay to your launcher / app menu with its icon, "
                "pointing at this AppImage. Updates keep the entry working; "
                "if you move the AppImage, come back here to repair it.")
            self.menu_add_btn = ActionButton("Add to Application Menu")
            self.menu_add_btn.clicked.connect(self._on_menu_add_clicked)
            self.menu_remove_btn = ActionButton("Remove", danger=True)
            self.menu_remove_btn.clicked.connect(self._on_menu_remove_clicked)
            self._menu_row.add_control(self.menu_add_btn)
            self._menu_row.add_control(self.menu_remove_btn)
            layout.addWidget(self._menu_row)

            self.menu_status_lbl = QLabel("")
            self.menu_status_lbl.setFont(QFont("DM Mono", 9))
            self.menu_status_lbl.setWordWrap(True)
            layout.addWidget(self.menu_status_lbl)
            self._refresh_menu_integration()
            layout.addSpacing(12)

        # ── Your Data: export / import (ui/settings/personal_data_dialog.py) ─────────
        layout.addWidget(SectionHeader("Your Data"))
        data_row = SettingsRow(
            "Export / Import",
            "Your library data (playtime, completion, favorites, tags, notes, "
            "collections), settings and API keys, version trackers and install setup "
            "in one file — a backup, or a way to move to another PC. Importing "
            "re-creates missing Wine prefixes and restores backed-up saves.")
        export_btn = ActionButton("Export…")
        export_btn.clicked.connect(lambda: self._open_personal_data("export"))
        import_btn = ActionButton("Import…")
        import_btn.clicked.connect(lambda: self._open_personal_data("import"))
        data_row.add_control(export_btn)
        data_row.add_control(import_btn)
        layout.addWidget(data_row)
        layout.addSpacing(12)

        # ── AppImage Self-Update Check ───────────────────────────────────────
        layout.addWidget(SectionHeader("Updates"))

        if not update_check.is_running_as_appimage():
            appimage_note = QLabel(
                "Running from source, not a packaged AppImage — checking for "
                "updates still works, but downloading and restarting to update "
                "require the AppImage build."
            )
            appimage_note.setFont(QFont("DM Sans", 10))
            appimage_note.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 6px;")
            appimage_note.setWordWrap(True)
            layout.addWidget(appimage_note)

        last_checked_row = SettingsRow(
            "Last Checked", "When VaultPlay last checked GitHub for a newer release")
        self.update_last_checked_lbl = QLabel("Never")
        self.update_last_checked_lbl.setFont(QFont("DM Mono", 9))
        self.update_last_checked_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        last_checked_row.add_control(self.update_last_checked_lbl)
        layout.addWidget(last_checked_row)

        check_row = SettingsRow(
            "Check for Updates",
            "VaultPlay also checks silently in the background on every launch "
            "and shows a notification if a newer version is found.")
        self.check_updates_btn = ActionButton("Check for Updates")
        self.check_updates_btn.clicked.connect(self._on_check_updates_clicked)
        check_row.add_control(self.check_updates_btn)
        layout.addWidget(check_row)

        self.update_status_lbl = QLabel("")
        self.update_status_lbl.setFont(QFont("DM Mono", 9))
        self.update_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.update_status_lbl.setWordWrap(True)
        layout.addWidget(self.update_status_lbl)

        update_action_row = QHBoxLayout()
        update_action_row.setContentsMargins(0, 4, 0, 12)
        update_action_row.setSpacing(10)

        self.download_update_btn = ActionButton("↓  Download Update")
        self.download_update_btn.clicked.connect(self._on_download_update_clicked)
        self.download_update_btn.hide()
        update_action_row.addWidget(self.download_update_btn)

        self.restart_update_btn = QPushButton("Restart to Update")
        self.restart_update_btn.setFont(QFont("Rajdhani", 12, QFont.Weight.Bold))
        self.restart_update_btn.setStyleSheet(accent_button_style())
        self.restart_update_btn.clicked.connect(self._on_restart_to_update_clicked)
        self.restart_update_btn.hide()
        update_action_row.addWidget(self.restart_update_btn)

        update_action_row.addStretch()
        layout.addLayout(update_action_row)

        self._update_worker           = None
        self._download_worker         = None
        self._downloaded_appimage_path = None
        self._refresh_update_status_from_settings()

        layout.addSpacing(4)
        self._changelog_header = SectionHeader("What's New")
        layout.addWidget(self._changelog_header)

        # ── In-App Changelog — Pull From GitHub ─────────────────────────────
        # Replaces the old hand-maintained Python list below (kept just above
        # this point in git history for reference — see the Project Log entry
        # "In-App Changelog — Pull From GitHub"). Content now comes straight
        # from whatever's typed into the release description box on GitHub at
        # publish time, fetched via update_check.get_changelog() (1-hour
        # in-process cache) and rendered with update_check.render_changelog_html().
        self.changelog_lbl = QLabel("Loading changelog…")
        self.changelog_lbl.setFont(QFont("DM Sans", 11))
        self.changelog_lbl.setStyleSheet(f"color: {COLORS['text_dim']};")
        self.changelog_lbl.setWordWrap(True)
        self.changelog_lbl.setTextFormat(Qt.TextFormat.RichText)
        self.changelog_lbl.setOpenExternalLinks(True)
        layout.addWidget(self.changelog_lbl)

        self._changelog_worker = None
        self._start_changelog_fetch()

        layout.addStretch()
        return scroll

    # ── Desktop integration ──────────────────────────────────────────────────

    def _refresh_menu_integration(self, message: str = "", ok: bool = True):
        """Sync the Application Menu buttons + status line with what's on disk."""
        st = desktop_integration.status()
        path = desktop_integration.desktop_file_path()
        if st == desktop_integration.INSTALLED:
            self.menu_add_btn.hide()
            self.menu_remove_btn.show()
            text, color = f"✓ In your application menu ({path})", "#4ade80"
        elif st == desktop_integration.STALE:
            self.menu_add_btn.setText("Repair Menu Entry")
            self.menu_add_btn.show()
            self.menu_remove_btn.show()
            target = desktop_integration.installed_exec_target() or "an unknown location"
            appimage = desktop_integration.current_appimage() or ""
            if target and appimage and desktop_integration._same_file(target, appimage):
                text = ("The menu entry's icon can't be found, so the task bar may show "
                        "no icon for VaultPlay. Repair it to fix the icon.")
            else:
                text = (f"The existing menu entry launches {target}, not this AppImage. "
                        "Repair it to point here.")
            color = COLORS["accent"]
        else:
            self.menu_add_btn.setText("Add to Application Menu")
            self.menu_add_btn.show()
            self.menu_remove_btn.hide()
            text, color = "Not in your application menu.", COLORS["text_muted"]
        if message:   # result of a button press wins over the plain status
            text, color = ((f"✓ {message}", "#4ade80") if ok
                           else (f"✗ {message}", COLORS["danger"]))
        self.menu_status_lbl.setText(text)
        self.menu_status_lbl.setStyleSheet(f"color: {color};")

    def _on_menu_add_clicked(self):
        ok, msg = desktop_integration.install()
        self._refresh_menu_integration(msg, ok)

    def _on_menu_remove_clicked(self):
        ok, msg = desktop_integration.uninstall()
        self._refresh_menu_integration(msg, ok)

    def _start_changelog_fetch(self, force_refresh: bool = False):
        """
        Kick off a background fetch of the latest release's notes for the
        changelog section. force_refresh=True bypasses update_check.py's
        1-hour cache — used after a manual "Check for Updates" click, where
        the person has just explicitly signaled they want fresh data.
        """
        if self._changelog_worker and self._changelog_worker.isRunning():
            return

        from PyQt6.QtCore import QThread, pyqtSignal as _Signal

        class _ChangelogWorker(QThread):
            done = _Signal(object)   # dict | None

            def __init__(self, force):
                super().__init__()
                self._force = force

            def run(self):
                self.done.emit(update_check.get_changelog(force_refresh=self._force))

        self._changelog_worker = _ChangelogWorker(force_refresh)
        self._changelog_worker.done.connect(self._on_changelog_fetched)
        self._changelog_worker.start()

    def _on_changelog_fetched(self, release):
        if release is None:
            self.changelog_lbl.setText(
                "Couldn't load the changelog — check your internet connection. "
                "The full history is always available on GitHub.")
            self.changelog_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
            return

        tag = update_check.normalize_tag(release.get("tag", ""))
        date = release.get("release_date", "")
        header_text = f"What's New — v{tag}" if tag else "What's New"
        if date:
            header_text += f"  ({date})"
        self._changelog_header.findChild(QLabel).setText(header_text.upper())

        body_html = update_check.render_changelog_html(release.get("body", ""))
        if not body_html:
            body_html = ("<p>No release notes were written for this version. "
                        f"See the full release on <a href=\"{release.get('html_url', '')}\">GitHub</a>.</p>")
        self.changelog_lbl.setStyleSheet(f"color: {COLORS['text_dim']};")
        self.changelog_lbl.setText(body_html)

    # ── AppImage Self-Update Check ────────────────────────────────────────────
    # Manual check + download run as small local QThread workers, matching the
    # existing convention in this file (see _refresh_all_protondb / _start_redist_refresh
    # above). The silent launch-time check is a separate worker owned by
    # MainWindow (see main_window.UpdateCheckWorker) — this page only reflects
    # whatever the most recent check (either one) wrote to settings.

    def _refresh_update_status_from_settings(self):
        """
        Populate the Updates section from whatever the last check (auto or
        manual) recorded in settings, so opening this page shows current
        state without forcing a fresh network call.
        """
        last_at = db.get_setting("update_check_last_at", "")
        if last_at:
            import datetime
            try:
                dt = datetime.datetime.fromisoformat(last_at.replace("T", " ")[:19])
                delta = (_utcnow() - dt).total_seconds()
                if delta < 60:
                    label = "Just now"
                elif delta < 3600:
                    label = f"{int(delta // 60)} minute(s) ago"
                elif delta < 86400:
                    label = f"{int(delta // 3600)} hour(s) ago"
                else:
                    label = f"{int(delta // 86400)} day(s) ago"
            except (ValueError, TypeError):
                label = last_at
            self.update_last_checked_lbl.setText(label)
        else:
            self.update_last_checked_lbl.setText("Never")

        tag  = db.get_setting("update_available_tag", "")
        date = db.get_setting("update_available_date", "")
        # Defensive re-check: only trust the cached "update available" flag if
        # it's still actually newer than this exact build — covers the case
        # where the cached value is stale from before a self-update already
        # replaced this AppImage with that version.
        if tag and update_check.is_update_available(self.APP_VERSION, tag):
            version = update_check.normalize_tag(tag)
            text = f"Update available: v{version}"
            if date:
                text += f"  (released {date})"
            self.update_status_lbl.setText(text)
            self.update_status_lbl.setStyleSheet(f"color: {COLORS['accent']};")
            self.download_update_btn.setVisible(update_check.is_running_as_appimage())
            self.restart_update_btn.hide()
        else:
            self.update_status_lbl.setText("")
            self.download_update_btn.hide()
            self.restart_update_btn.hide()

    def _on_update_check_result(self, release, current_version: str):
        """Called by MainWindow right after the silent launch-time check
        completes, so this page reflects it immediately if it's open. No-op
        if the widgets don't exist yet (page never built) — load_settings()
        already guards this the same way for the general reload path."""
        if hasattr(self, "update_last_checked_lbl"):
            self._refresh_update_status_from_settings()

    def _on_check_updates_clicked(self):
        if self._update_worker and self._update_worker.isRunning():
            return

        self.check_updates_btn.setEnabled(False)
        self.check_updates_btn.setText("Checking…")
        self.update_status_lbl.setText("Checking GitHub for a newer release…")
        self.update_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.download_update_btn.hide()
        self.restart_update_btn.hide()

        from PyQt6.QtCore import QThread, pyqtSignal as _Signal

        class _Worker(QThread):
            done = _Signal(object)   # dict | None

            def run(self):
                self.done.emit(update_check.fetch_latest_release())

        self._update_worker = _Worker()
        self._update_worker.done.connect(self._on_manual_check_done)
        self._update_worker.start()

    def _on_manual_check_done(self, release):
        """
        Manual check ALWAYS shows the result, regardless of skipped_app_version
        — skipping only ever suppresses the launch-time notification (see
        update_check.py / main_window._on_update_check_done), never this page.
        No notification is created here either — manual checks are silent by
        design, per spec.
        """
        self.check_updates_btn.setEnabled(True)
        self.check_updates_btn.setText("Check for Updates")

        if release is None:
            self.update_status_lbl.setText(
                "✗ Could not reach GitHub — check your internet connection and try again.")
            self.update_status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
            return

        # This fetch already has the latest release data in hand — feed it into
        # the changelog cache too and re-render, rather than making the person
        # wait for a second, separate fetch (update_check.get_changelog() would
        # otherwise just serve its own up-to-an-hour-old cache here).
        update_check.cache_changelog_release(release)
        if hasattr(self, "changelog_lbl"):
            self._on_changelog_fetched(release)

        db.set_setting("update_check_last_at", _utcnow().isoformat())

        if update_check.is_update_available(self.APP_VERSION, release["tag"]):
            db.set_setting("update_available_tag", release["tag"])
            db.set_setting("update_available_date", release["release_date"])
            db.set_setting("update_available_url", release.get("download_url") or "")
            self._refresh_update_status_from_settings()
        else:
            db.set_setting("update_available_tag", "")
            db.set_setting("update_available_date", "")
            db.set_setting("update_available_url", "")
            self.update_status_lbl.setText("You're up to date.")
            self.update_status_lbl.setStyleSheet("color: #4ade80;")
            self.download_update_btn.hide()
            self.restart_update_btn.hide()
            self.update_last_checked_lbl.setText("Just now")

    def _on_download_update_clicked(self):
        if self._download_worker and self._download_worker.isRunning():
            return

        url = db.get_setting("update_available_url", "")
        if not url:
            self.update_status_lbl.setText(
                "✗ No download URL on record — click Check for Updates again.")
            self.update_status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
            return

        appimage_path = update_check.current_appimage_path()
        if not appimage_path:
            self.update_status_lbl.setText("✗ Not running as an AppImage — can't self-update.")
            self.update_status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
            return

        dest = Path(appimage_path).parent / "VaultPlay-new.AppImage"
        self._downloaded_appimage_path = str(dest)

        self.download_update_btn.setEnabled(False)
        self.download_update_btn.setText("Downloading…")
        self.update_status_lbl.setText("Downloading update…")
        self.update_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")

        from PyQt6.QtCore import QThread, pyqtSignal as _Signal

        class _DlWorker(QThread):
            progress = _Signal(int, int)   # downloaded_bytes, total_bytes
            done     = _Signal(bool, str)  # success, error_msg

            def run(self):
                ok, err = update_check.download_update(
                    url, dest, progress_cb=lambda d, t: self.progress.emit(d, t))
                self.done.emit(ok, err)

        self._download_worker = _DlWorker()
        self._download_worker.progress.connect(self._on_download_progress)
        self._download_worker.done.connect(self._on_download_done)
        self._download_worker.start()

    def _on_download_progress(self, downloaded: int, total: int):
        mb_done = downloaded / 1024 / 1024
        if total:
            pct = int(downloaded / total * 100)
            self.update_status_lbl.setText(f"Downloading update… {pct}%  ({mb_done:.1f} MB)")
        else:
            self.update_status_lbl.setText(f"Downloading update… {mb_done:.1f} MB")

    def _on_download_done(self, success: bool, error_msg: str):
        self.download_update_btn.setEnabled(True)
        self.download_update_btn.setText("↓  Download Update")

        if success:
            self.update_status_lbl.setText("✓ Download complete — ready to restart and update.")
            self.update_status_lbl.setStyleSheet("color: #4ade80;")
            self.download_update_btn.hide()
            self.restart_update_btn.show()
            return

        from PyQt6.QtWidgets import QMessageBox
        msg = QMessageBox(self)
        msg.setWindowTitle("Download Failed")
        msg.setText("The update download failed.")
        msg.setInformativeText(
            f"{error_msg}\n\n"
            "Retry (resumes from where it stopped), or cancel and discard "
            "the partial download?")
        retry_btn  = msg.addButton("Retry", QMessageBox.ButtonRole.AcceptRole)
        msg.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        msg.setDefaultButton(retry_btn)
        msg.setStyleSheet(
            f"QMessageBox {{ background: {COLORS['surface']}; color: {COLORS['text']}; }}")
        msg.exec()

        if msg.clickedButton() == retry_btn:
            self._on_download_update_clicked()
        else:
            try:
                if self._downloaded_appimage_path and Path(self._downloaded_appimage_path).exists():
                    Path(self._downloaded_appimage_path).unlink()
            except OSError as e:
                log.warning("Could not remove partial download: %s", e)
            self.update_status_lbl.setText("Download cancelled.")
            self.update_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")

    def _on_restart_to_update_clicked(self):
        """
        Launches the detached updater script (see update_check.launch_self_update)
        and quits the app. The script itself waits for this process to fully
        exit before renaming VaultPlay-new.AppImage over the running AppImage
        and relaunching it — see update_check.py's _UPDATER_SCRIPT for why
        that ordering guarantees only one instance ever runs at once.
        """
        if not self._downloaded_appimage_path or not Path(self._downloaded_appimage_path).exists():
            self.update_status_lbl.setText("✗ Downloaded file not found — download again.")
            self.update_status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
            return

        target = update_check.current_appimage_path()
        if not target:
            self.update_status_lbl.setText("✗ Not running as an AppImage — can't self-update.")
            self.update_status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
            return

        ok = update_check.launch_self_update(self._downloaded_appimage_path, target)
        if not ok:
            self.update_status_lbl.setText(
                "✗ Could not start the updater — try again, or update manually.")
            self.update_status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
            return

        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance()
        if app:
            app.quit()
