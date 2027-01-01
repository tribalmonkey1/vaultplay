"""ui.settings.versions — Settings page methods (split from settings_view.py, code unchanged)."""


from core.utils import utcnow as _utcnow
from ui.widgets import SettingsToggle, scope_transparent
import logging

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QComboBox, QScrollArea
)
from PyQt6.QtGui import QFont

import db
from emulation import platforms
from ui.widgets import NoScrollComboBox
from ui.style import COLORS

log = logging.getLogger(__name__)

from ui.settings.widgets import (ActionButton, SectionHeader, SettingsRow)


def _tracker_count_text(n: int) -> str:
    return f"{n} tracker{'s' if n != 1 else ''}"

class VersionTrackingPageMixin:
    """Methods for this Settings page; mixed into SettingsView."""

    # ── Version Tracking ──────────────────────────────────────────────────────

    def _rearm_version_checks(self):
        main = self.window()
        if hasattr(main, "_version_check_timer"):
            main._arm_version_check_timer()

    def _save_version_schedule(self, key, value):
        self._save(key, value)
        self._rearm_version_checks()

    def _on_wishlist_badge_toggled(self, on: bool):
        self._save("wishlist_sidebar_new_badge", "true" if on else "false")
        try:
            self.window()._refresh_wishlist_sidebar()
        except Exception:
            pass

    def _build_version_tracking_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Version Tracking")

        # ── Auto-check settings ───────────────────────────────────────────────
        layout.addWidget(SectionHeader("Automatic Checking"))

        auto_toggle = SettingsToggle(
            db.get_setting("version_check_auto", "true") == "true")
        auto_toggle.changed.connect(
            lambda v: self._save_version_schedule("version_check_auto", "true" if v else "false"))
        self._make_setting_row(
            layout, "version_check_auto",
            "Auto-check for Updates",
            "Check RSS feeds daily and other trackers at the interval below",
            auto_toggle)

        interval_combo = QComboBox()
        for lbl, val in [("Every 12 hours", "12"), ("Every 24 hours", "24"),
                          ("Every 48 hours", "48"), ("Every 7 days", "168")]:
            interval_combo.addItem(lbl, val)
        idx = interval_combo.findData(
            db.get_setting("version_check_interval_hours", "24"))
        interval_combo.setCurrentIndex(max(0, idx))
        interval_combo.currentIndexChanged.connect(
            lambda: self._save_version_schedule("version_check_interval_hours",
                                                interval_combo.currentData()))
        self._make_setting_row(
            layout, "version_check_interval_hours",
            "Check Interval",
            "How often to check sites without RSS and the SteamDB patch feed",
            interval_combo)

        steamdb_toggle = SettingsToggle(
            db.get_setting("steamdb_feed_enabled", "true") == "true")
        steamdb_toggle.changed.connect(
            lambda v: self._save("steamdb_feed_enabled", "true" if v else "false"))
        self._make_setting_row(
            layout, "steamdb_feed_enabled",
            "Link Builds from SteamDB",
            "For games with a Steam app ID, read SteamDB's patch-notes feed to "
            "pair build IDs with version numbers, so a game you only know the "
            "build (or version) of still compares against trackers",
            steamdb_toggle)

        # Per PC (settings live in this PC's own database): one person may
        # want the sidebar pill, another just the bell notification
        wl_badge_toggle = SettingsToggle(
            db.get_setting("wishlist_sidebar_new_badge", "true") == "true")
        wl_badge_toggle.changed.connect(self._on_wishlist_badge_toggled)
        self._make_setting_row(
            layout, "wishlist_sidebar_new_badge",
            "Show New Wishlist Hits in Sidebar",
            "Show \u201c1 new\u201d next to Wishlist for a week after a wishlist game "
            "is first found on a tracker. The bell notification comes either way. "
            "This PC only",
            wl_badge_toggle)

        # ── Status + manual trigger ───────────────────────────────────────────
        layout.addSpacing(16)
        layout.addWidget(SectionHeader("Status"))

        status_row = SettingsRow("Last Check", "When the regular version check last ran")
        self.ver_last_run_lbl = QLabel("")
        self.ver_last_run_lbl.setFont(QFont("DM Mono", 9))
        self._refresh_version_status_label()
        status_row.add_control(self.ver_last_run_lbl)
        layout.addWidget(status_row)

        check_all_row = SettingsRow(
            "Check All Now",
            "Use today’s RSS listings and recover missed games. Connected PCs reuse shared results.")
        self.ver_check_all_btn = ActionButton("Check All Now")
        self.ver_check_all_btn.clicked.connect(self._on_check_all_now)
        check_all_row.add_control(self.ver_check_all_btn)
        layout.addWidget(check_all_row)

        self.ver_status_lbl = QLabel("")
        self.ver_status_lbl.setFont(QFont("DM Mono", 9))
        self.ver_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        layout.addWidget(self.ver_status_lbl)

        # ── Site management ───────────────────────────────────────────────────
        layout.addSpacing(16)
        layout.addWidget(SectionHeader("Tracked Sites"))

        site_desc = QLabel(
            "Formula sites (★) search for new games automatically. Right-click a game tile "
            "to add a manual tracker.\n"
            "With RSS, VaultPlay checks the daily feed first and only searches the site for "
            "new games the feed couldn't match. If no previous entries remain, it rechecks "
            "only games missing from the current feed that were last checked at least 24 hours ago."
        )
        site_desc.setFont(QFont("DM Sans", 11))
        site_desc.setStyleSheet(
            f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        site_desc.setWordWrap(True)
        layout.addWidget(site_desc)

        # Sites list container — rebuilt by _refresh_version_sites()
        self._ver_sites_container = QWidget()
        scope_transparent(self._ver_sites_container)
        self._ver_sites_layout = QVBoxLayout(self._ver_sites_container)
        self._ver_sites_layout.setContentsMargins(0, 0, 0, 0)
        self._ver_sites_layout.setSpacing(8)
        layout.addWidget(self._ver_sites_container)

        self._refresh_version_sites()

        layout.addSpacing(8)
        layout.addWidget(SectionHeader("Add Formula Site"))

        formula_desc = QLabel(
            "A formula site builds each game's page address from its name: "
            "base URL + game-name + suffix, with the name lowercased and "
            "words joined by \"-\". If a page isn't found, the name is tried "
            "again with roman numerals swapped for numbers (IX ↔ 9).\n"
            "Example: base='https://website.com/' suffix='-switch-nsp-xci-nsz' "
            "→ https://website.com/final-fantasy-ix-switch-nsp-xci-nsz"
        )
        formula_desc.setFont(QFont("DM Sans", 10))
        formula_desc.setStyleSheet(
            f"color: {COLORS['text_muted']}; padding-bottom: 6px;")
        formula_desc.setWordWrap(True)
        layout.addWidget(formula_desc)

        # Add formula site form
        form_widget = QWidget()
        form_widget.setStyleSheet(f"""
            QWidget {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
            }}
        """)
        form_l = QVBoxLayout(form_widget)
        form_l.setContentsMargins(14, 12, 14, 12)
        form_l.setSpacing(8)

        for field_name, placeholder, attr in [
            ("Label",    "PCGamingWiki",                 "_ver_new_label"),
            ("Base URL", "https://website.com/  (may include a path, e.g. /wiki/)", "_ver_new_base"),
            ("Suffix",   "e.g. -switch-nsp-xci-nsz (leave blank if not needed)", "_ver_new_suffix"),
            ("RSS URL",  "https://website.com/feed/ (optional)", "_ver_new_rss"),
        ]:
            row_l = QHBoxLayout()
            row_l.setSpacing(10)
            row_l.setContentsMargins(0, 0, 0, 0)
            name_lbl = QLabel(field_name)
            name_lbl.setFont(QFont("DM Mono", 9))
            name_lbl.setFixedWidth(68)
            name_lbl.setStyleSheet(
                f"color: {COLORS['text_muted']}; background: transparent; border: none;")
            edit = QLineEdit()
            edit.setFont(QFont("DM Mono", 10))
            edit.setPlaceholderText(placeholder)
            edit.setStyleSheet(f"""
                QLineEdit {{
                    background: {COLORS['surface3']};
                    border: 1px solid {COLORS['border']};
                    border-radius: 5px;
                    color: {COLORS['accent2']};
                    padding: 4px 8px;
                }}
                QLineEdit:focus {{ border-color: rgba(255,255,255,0.2); }}
            """)
            setattr(self, attr, edit)
            row_l.addWidget(name_lbl)
            row_l.addWidget(edit, 1)
            if attr == "_ver_new_rss":
                row_l.addWidget(self._rss_test_button(edit, self._ver_new_base.text))
            form_l.addLayout(row_l)

        plat_row = QHBoxLayout()
        plat_row.setSpacing(10)
        plat_row.setContentsMargins(0, 0, 0, 0)
        plat_lbl = QLabel("Platform")
        plat_lbl.setFont(QFont("DM Mono", 9))
        plat_lbl.setFixedWidth(68)
        plat_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']}; background: transparent; border: none;")
        self._ver_new_platform = self._make_platform_combo("pc")
        plat_row.addWidget(plat_lbl)
        plat_row.addWidget(self._ver_new_platform)
        plat_row.addStretch()
        form_l.addLayout(plat_row)

        add_site_row = QHBoxLayout()
        add_site_row.setContentsMargins(0, 4, 0, 0)
        add_site_row.setSpacing(10)
        add_site_row.addStretch()

        self._ver_add_result_lbl = QLabel("")
        self._ver_add_result_lbl.setFont(QFont("DM Mono", 9))
        self._ver_add_result_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']}; background: transparent; border: none;")
        add_site_row.addWidget(self._ver_add_result_lbl)

        add_site_btn = ActionButton("Add Formula Site")
        add_site_btn.clicked.connect(self._on_add_formula_site)
        add_site_row.addWidget(add_site_btn)
        form_l.addLayout(add_site_row)
        layout.addWidget(form_widget)

        layout.addStretch()
        return scroll

    def _refresh_version_sites(self):
        """Rebuild the site list widget from DB."""
        while self._ver_sites_layout.count():
            item = self._ver_sites_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._site_count_lbls = {}
        self._rss_status_labels = {}

        sites = db.get_version_sites()
        if not sites:
            empty = QLabel("No sites configured yet.")
            empty.setFont(QFont("DM Sans", 11))
            empty.setStyleSheet(f"color: {COLORS['text_muted']};")
            self._ver_sites_layout.addWidget(empty)
            return

        for site in sites:
            self._ver_sites_layout.addWidget(self._make_site_row(site))
        self._refresh_rss_status()

    def _refresh_rss_status(self):
        """Refresh saved feeds in place without discarding unsaved URL edits."""
        if not getattr(self, "_rss_status_labels", None):
            return
        from ui.tracking.rss_preview import feed_status
        statuses = db.rss_site_statuses()
        for sid, (edit, label) in self._rss_status_labels.items():
            status = statuses.get(sid)
            label.setText(feed_status(status) if status else "")
            label.setVisible(bool(status and status["rss_url"] == edit.text().strip()))
            label.setProperty("savedUrl", status["rss_url"] if status else "")

    def _make_site_row(self, site) -> QWidget:
        """Build one site management row."""
        is_formula = bool(site["auto_track_new_games"])
        n_trackers = db.count_trackers_for_site(site["id"])

        row = QWidget()
        row.setStyleSheet(f"""
            QWidget {{
                background: {COLORS['surface2']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
            }}
        """)
        row_l = QVBoxLayout(row)
        row_l.setContentsMargins(14, 10, 14, 10)
        row_l.setSpacing(6)

        # Top: label (editable) + formula badge + tracker count
        top = QHBoxLayout()
        top.setSpacing(8)
        top.setContentsMargins(0, 0, 0, 0)

        label_edit = QLineEdit(site["label"])
        label_edit.setFont(QFont("DM Sans", 11, QFont.Weight.Medium))
        label_edit.setStyleSheet(f"""
            QLineEdit {{
                background: transparent;
                border: none;
                border-bottom: 1px solid {COLORS['border']};
                color: {COLORS['text']};
                padding: 2px 0;
            }}
            QLineEdit:focus {{
                border-bottom-color: rgba(255,255,255,0.3);
            }}
        """)
        label_edit.setPlaceholderText("Site label…")
        top.addWidget(label_edit, 1)

        if is_formula:
            badge = QLabel("★ formula")
            badge.setFont(QFont("DM Mono", 8))
            badge.setStyleSheet(f"""
                color: {COLORS['accent']};
                background: rgba(232,199,106,0.10);
                border: 1px solid rgba(232,199,106,0.3);
                border-radius: 4px;
                padding: 1px 6px;
            """)
            top.addWidget(badge)

        plat_combo = self._make_platform_combo(site["platform"])
        plat_combo.setToolTip("Only games on this platform are tracked with this site")
        plat_combo.currentIndexChanged.connect(
            lambda _i, sid=site["id"], c=plat_combo: self._on_site_platform_changed(sid, c))
        top.addWidget(plat_combo)

        count_lbl = QLabel(_tracker_count_text(n_trackers))
        count_lbl.setFont(QFont("DM Mono", 9))
        count_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']}; background: transparent; border: none;")
        top.addWidget(count_lbl)
        self._site_count_lbls[site["id"]] = count_lbl
        row_l.addLayout(top)

        # Base URL (read-only display)
        url_lbl = QLabel(site["base_url"].rstrip("/") + "/<game-name>" + (site["suffix"] or ""))
        url_lbl.setToolTip("Each game's page: base URL + game-name + suffix")
        url_lbl.setFont(QFont("DM Mono", 9))
        url_lbl.setStyleSheet(
            f"color: {COLORS['accent2']}; background: transparent; border: none;")
        url_lbl.setWordWrap(False)
        row_l.addWidget(url_lbl)

        rss_edit = None
        if is_formula:
            rss_edit = QLineEdit(site["rss_url"])
            rss_edit.setPlaceholderText("Optional RSS URL")
            rss_edit.setToolTip("Leave blank to use only the formula search")
            rss_edit.setFont(QFont("DM Mono", 10))
            rss_edit.setStyleSheet(f"background: {COLORS['surface3']}; "
                                   f"color: {COLORS['accent2']}; padding: 4px 8px;")
            rss_row = QHBoxLayout()
            rss_label = QLabel("RSS URL")
            rss_label.setFont(QFont("DM Mono", 9))
            rss_label.setStyleSheet(f"color: {COLORS['text_dim']}; border: none;")
            rss_row.addWidget(rss_label)
            rss_row.addWidget(rss_edit, 1)
            rss_row.addWidget(self._rss_test_button(rss_edit, lambda: site["base_url"]))
            row_l.addLayout(rss_row)
            status = QLabel()
            status.setWordWrap(True)
            status.setStyleSheet(f"color: {COLORS['text_dim']}; border: none;")
            self._rss_status_labels[site["id"]] = (rss_edit, status)
            rss_edit.textChanged.connect(
                lambda text: status.setVisible(bool(text.strip()) and text.strip() == status.property("savedUrl")))
            row_l.addWidget(status)

        # Buttons row
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.setContentsMargins(0, 0, 0, 0)

        save_btn = ActionButton("Save Site" if is_formula else "Save Label")
        save_btn.clicked.connect(
            lambda _: self._on_save_site(site["id"], label_edit.text().strip(),
                                         rss_edit.text().strip() if rss_edit else None))
        btn_row.addWidget(save_btn)

        if is_formula:
            backfill_btn = ActionButton("Backfill Library…")
            backfill_btn.clicked.connect(
                lambda _: self._on_backfill_site(site["id"], label_edit.text()))
            btn_row.addWidget(backfill_btn)

        btn_row.addStretch()

        delete_btn = ActionButton("Delete", danger=True)
        delete_btn.clicked.connect(
            lambda _: self._on_delete_site(site["id"], label_edit.text(),
                                           db.count_trackers_for_site(site["id"])))
        btn_row.addWidget(delete_btn)

        row_l.addLayout(btn_row)
        return row

    def _refresh_version_status_label(self):
        """Update the last-checked timestamp label from DB."""
        if not hasattr(self, "ver_last_run_lbl"):
            return
        import datetime
        last_run = db.get_setting("version_check_last_run_at", "")
        if not last_run:
            self.ver_last_run_lbl.setText("Never")
            self.ver_last_run_lbl.setStyleSheet(
                f"color: {COLORS['text_muted']}; font-family: 'DM Mono'; font-size: 9px;")
            return
        try:
            dt = datetime.datetime.fromisoformat(
                last_run.replace("T", " ")[:19])
            delta = (_utcnow() - dt).days
            if delta == 0:
                label = "Today"
                color = "#4ade80"
            elif delta == 1:
                label = "Yesterday"
                color = COLORS["text_muted"]
            else:
                label = f"{delta} days ago"
                color = COLORS["text_muted"]
            self.ver_last_run_lbl.setText(label)
            self.ver_last_run_lbl.setStyleSheet(
                f"color: {color}; font-family: 'DM Mono'; font-size: 9px;")
        except (ValueError, TypeError):
            self.ver_last_run_lbl.setText("—")

    def _on_check_all_now(self):
        """Trigger Check All Now via main window's version check entry point."""
        try:
            main_win = self.window()
            if hasattr(main_win, "_start_version_check"):
                self.ver_check_all_btn.setEnabled(False)
                self.ver_check_all_btn.setText("Checking…")
                self.ver_status_lbl.setText("Starting version check…")
                self.ver_status_lbl.setStyleSheet(
                    f"color: {COLORS['text_muted']};")
                self.ver_status_lbl.setText(main_win._start_version_check(manual=True))
            else:
                self.ver_status_lbl.setText(
                    "⚠ Could not reach main window — restart the app.")
        except Exception as e:
            self.ver_check_all_btn.setEnabled(True)
            self.ver_check_all_btn.setText("Check All Now")
            self.ver_status_lbl.setText(f"✗ Error: {e}")

    def _on_version_check_done(self, found: int, checked: int, errors: int, failure=""):
        """
        Called by MainWindow._on_version_worker_done() when a check completes.
        Updates the settings page status without requiring a full reload.
        """
        self.ver_check_all_btn.setEnabled(True)
        self.ver_check_all_btn.setText("Check All Now")
        self._refresh_site_counts()
        self._refresh_rss_status()
        if failure:
            msg = f"Version check failed — {failure}"
        elif errors:
            msg = f"{checked} checked, {errors} error(s)"
        elif not checked:
            msg = "Check complete — no games to check"
        else:
            msg = f"✓ Done — {checked} checked, {found} matched"
        self.ver_status_lbl.setText(msg)
        color = COLORS["danger"] if errors else "#4ade80"
        self.ver_status_lbl.setStyleSheet(f"color: {color};")
        self._refresh_version_status_label()

    def _rss_test_button(self, edit, base_url):
        button = ActionButton("Test RSS Feed")
        button.setToolTip("Preview detected games and versions before saving. Reuses today’s feed.")
        button.setEnabled(bool(edit.text().strip()))
        edit.textChanged.connect(lambda text: button.setEnabled(bool(text.strip())))

        def preview():
            from ui.tracking.rss_preview import RssPreviewDialog
            RssPreviewDialog(edit.text().strip(), base_url().strip(), self).open()

        button.clicked.connect(preview)
        return button

    def _on_add_formula_site(self):
        """Create a new formula site from the add-site form fields."""
        label  = self._ver_new_label.text().strip()
        base   = self._ver_new_base.text().strip().rstrip("/")
        suffix = self._ver_new_suffix.text().strip()
        rss = self._ver_new_rss.text().strip()

        if not base:
            self._set_add_result("✗ Base URL is required", "error")
            return

        from tracking import version_check as _vc
        err = _vc.validate_url(base) or (rss and _vc.validate_url(rss))
        if err:
            self._set_add_result(f"✗ {err}", "error")
            return

        if any(db._normalize_base_url(s["base_url"]) == db._normalize_base_url(base)
               for s in db.get_version_sites()):
            self._set_add_result("Site already exists. Edit it above.", "error")
            return

        site = db.get_or_create_version_site_by_base_url(
            base_url   = base,
            label      = label,
            suffix     = suffix,
            rss_url    = rss,
            auto_track = True,
            platform   = self._ver_new_platform.currentData() or "pc",
        )

        # Clear form
        for attr in ("_ver_new_label", "_ver_new_base", "_ver_new_suffix", "_ver_new_rss"):
            getattr(self, attr).clear()

        self._set_add_result(f"✓ Site '{site['label']}' added", "good")
        self._refresh_version_sites()
        self._rearm_version_checks()

    def _make_platform_combo(self, current: str) -> NoScrollComboBox:
        combo = NoScrollComboBox()
        combo.setFont(QFont("DM Sans", 10))
        for pid, label in platforms.PLATFORMS:
            combo.addItem(label, pid)
        idx = combo.findData(current or "pc")
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        return combo

    def _on_site_platform_changed(self, site_id: int, combo):
        db.set_site_platform(site_id, combo.currentData() or "pc")

    def _set_add_result(self, text: str, style: str):
        colors = {"good": "#4ade80", "error": COLORS["danger"],
                  "muted": COLORS["text_muted"]}
        self._ver_add_result_lbl.setText(text)
        self._ver_add_result_lbl.setStyleSheet(
            f"color: {colors.get(style, COLORS['text_muted'])};"
            " background: transparent; border: none;")

    def _on_save_site(self, site_id: int, label: str, rss_url):
        from tracking import version_check
        err = rss_url and version_check.validate_url(rss_url)
        if not label or err:
            self.ver_status_lbl.setText(err or "Site label is required")
            self.ver_status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
            return
        db.update_version_site(site_id, label=label, rss_url=rss_url)
        self._refresh_rss_status()
        self.ver_status_lbl.setText(f"✓ Saved '{label}'")
        self.ver_status_lbl.setStyleSheet("color: #4ade80;")
        self._rearm_version_checks()

    def _on_delete_site(self, site_id: int, label: str, n_trackers: int):
        from PyQt6.QtWidgets import QMessageBox
        msg = QMessageBox(self)
        msg.setWindowTitle("Delete Site")
        msg.setText(f"Delete site '{label}'?")
        if n_trackers > 0:
            msg.setInformativeText(
                f"This will also delete {n_trackers} tracker "
                f"{'rows' if n_trackers != 1 else 'row'} and all stored "
                f"version data for this site. This cannot be undone.")
        else:
            msg.setInformativeText("This site has no trackers.")
        msg.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        msg.setDefaultButton(QMessageBox.StandardButton.Cancel)
        msg.setStyleSheet(
            f"QMessageBox {{ background: {COLORS['surface']}; "
            f"color: {COLORS['text']}; }}")
        if msg.exec() == QMessageBox.StandardButton.Yes:
            db.delete_version_site(site_id)
            self._refresh_version_sites()

    def _refresh_site_counts(self):
        """Update each site row's "N trackers" in place (one cheap COUNT
        per site), without rebuilding the list."""
        for sid, lbl in list(getattr(self, "_site_count_lbls", {}).items()):
            try:
                lbl.setText(_tracker_count_text(db.count_trackers_for_site(sid)))
            except RuntimeError:        # row rebuilt meanwhile
                self._site_count_lbls.pop(sid, None)

    def _on_backfill_progress(self, current: int, total: int, message: str):
        self._refresh_site_counts()
        self.ver_status_lbl.setText(f"{message}")

    def _on_backfill_finished(self, found: int, checked: int, errors: int):
        self._refresh_site_counts()
        self._refresh_rss_status()
        txt = f"✓ Backfill done — {found} found of {checked} checked"
        if errors:
            txt += f", {errors} error{'s' if errors != 1 else ''}"
        self.ver_status_lbl.setText(txt)

    def _on_backfill_site(self, site_id: int, label: str):
        """Start a backfill pass via main window."""
        from PyQt6.QtWidgets import QMessageBox
        from tracking import version_checker as vc_mod
        jobs = vc_mod.backfill_jobs(site_id)
        n = len(jobs)
        if n == 0:
            QMessageBox.information(
                self, "Backfill",
                f"No new candidates found for '{label}'.\n"
                "All library games have either been checked or confirmed absent.")
            return
        if jobs[0][1]["rss_url"]:
            detail = ("VaultPlay checks the shared daily RSS feed first. Only new titles "
                      "without a match and older games missed during a feed gap need site searches.")
        else:
            detail = f"Estimated time: ~{vc_mod.estimate_check_seconds(n) / 60:.1f} minutes"
        reply = QMessageBox.question(
            self, "Backfill Library",
            f"Check {n} game{'s' if n != 1 else ''} against '{label}'?\n\n{detail}",
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Ok)
        if reply != QMessageBox.StandardButton.Ok:
            return
        try:
            main_win = self.window()
            if hasattr(main_win, "start_version_backfill"):
                worker = main_win.start_version_backfill(site_id)
                if worker is None:
                    self.ver_status_lbl.setText(
                        "A version check is already running — try again when it's done.")
                    return
                self.ver_status_lbl.setText(
                    f"Backfill started for '{label}'…")
                self.ver_status_lbl.setStyleSheet(
                    f"color: {COLORS['text_muted']};")
                # Follow it live: tracker counts and progress update as
                # games are found, not only when the page is reopened.
                worker.progress.connect(self._on_backfill_progress)
                worker.finished.connect(self._on_backfill_finished)
            else:
                self.ver_status_lbl.setText(
                    "⚠ Could not reach main window — restart the app.")
        except Exception as e:
            self.ver_status_lbl.setText(f"✗ Error: {e}")
