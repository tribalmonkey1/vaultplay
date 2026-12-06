"""ui.settings_p_wine — Settings page methods (split from settings_view.py, code unchanged)."""


from ui.widgets import SettingsToggle, scope_transparent
from utils import safe_get as _safe_get
import logging
from pathlib import Path

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QComboBox, QScrollArea
)
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont

import db
import protondb as protondb_mod
from ui.style import COLORS

log = logging.getLogger(__name__)

from ui.settings_widgets import (ActionButton, SectionHeader, SettingsRow)

class ApiWinePageMixin:
    """Methods for this Settings page; mixed into SettingsView."""

    # ── API Keys ──────────────────────────────────────────────────────────────

    def _build_api_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("API Keys")

        layout.addWidget(SectionHeader("SteamGridDB"))
        def _test_sgdb(key):
            import requests as _req
            try:
                r = _req.get("https://www.steamgriddb.com/api/v2/search/autocomplete/test",
                             headers={"Authorization": f"Bearer {key}"}, timeout=8)
                if r.status_code == 200:
                    return True, "Valid key — SteamGridDB connected"
                elif r.status_code == 401:
                    return False, "Invalid key (401 Unauthorized)"
                else:
                    return False, f"Unexpected response: {r.status_code}"
            except Exception as e:
                return False, f"Connection error: {e}"

        self._api_key_row(layout, "sgdb_api_key",
                          "API Key",
                          "Used for cover art, hero banners, logos and icons.  steamgriddb.com → Profile → API",
                          test_fn=_test_sgdb)
        art_combo = QComboBox()
        for label, val in [("Alternate / Fan Art", "alternate"),
                            ("Official", "official"),
                            ("Any", "")]:
            art_combo.addItem(label, val)
        idx = art_combo.findData(db.get_setting("sgdb_art_style", "alternate"))
        art_combo.setCurrentIndex(max(0, idx))
        art_combo.currentIndexChanged.connect(
            lambda: self._save("sgdb_art_style", art_combo.currentData())
        )
        self._make_setting_row(layout, "sgdb_art_style",
                               "Preferred Art Style",
                               "Which style of cover art to prefer when multiple are available",
                               art_combo)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("IGDB  (optional — enables descriptions, dates, genres)"))
        self._api_key_row(layout, "igdb_client_id",
                          "Client ID",
                          "From dev.twitch.tv — register your app for free")
        self._api_key_row(layout, "igdb_client_secret",
                          "Client Secret",
                          "Required alongside Client ID", secret=True)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("RAWG  (optional — fills descriptions, dates, genres IGDB lacks)"))
        self._api_key_row(layout, "rawg_api_key",
                          "API Key",
                          "Free key from rawg.io/apidocs (\u201cGet API Key\u201d) — "
                          "personal/hobby use, 20,000 requests/month. "
                          "Nothing to submit or get approved.", secret=True)

        layout.addStretch()
        return scroll

    def _api_key_row(self, layout, key, label, desc, secret=False, test_fn=None):
        row_widget = QWidget()
        scope_transparent(row_widget)
        row_l = QVBoxLayout(row_widget)
        row_l.setContentsMargins(0, 0, 0, 0)
        row_l.setSpacing(4)

        input_row = QHBoxLayout()
        input_row.setContentsMargins(0, 0, 0, 0)
        input_row.setSpacing(8)

        edit = QLineEdit(db.get_setting(key, ""))
        edit.setFont(QFont("DM Mono", 10))
        edit.setStyleSheet(f"color: {COLORS['accent2']}; min-width: 200px;")
        edit.setPlaceholderText("Not configured")
        if secret:
            edit.setEchoMode(QLineEdit.EchoMode.Password)
        input_row.addWidget(edit, 1)

        # Store so load_settings() can update this field
        if not hasattr(self, "_api_key_edits"):
            self._api_key_edits = {}
        self._api_key_edits[key] = edit

        apply_btn = QPushButton("Apply")
        apply_btn.setFont(QFont("DM Sans", 10, QFont.Weight.Medium))
        apply_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['accent']}; border: none;
                border-radius: 5px; color: #000;
                padding: 5px 12px; font-weight: 600;
            }}
            QPushButton:hover {{ background: #f0d47a; }}
        """)

        status_lbl = QLabel("")
        status_lbl.setFont(QFont("DM Sans", 10))
        status_lbl.setStyleSheet("color: transparent; background: transparent;")

        def _apply_key():
            v = edit.text().strip()
            self._save(key, v)
            if test_fn and v:
                status_lbl.setText("Testing…")
                status_lbl.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
                ok, msg = test_fn(v)
                if ok:
                    status_lbl.setText(f"✓ {msg}")
                    status_lbl.setStyleSheet("color: #4ade80; background: transparent;")
                else:
                    status_lbl.setText(f"✗ {msg}")
                    status_lbl.setStyleSheet(f"color: {COLORS['danger']}; background: transparent;")
            elif v:
                status_lbl.setText("✓ Saved")
                status_lbl.setStyleSheet("color: #4ade80; background: transparent;")
            else:
                status_lbl.setText("Cleared")
                status_lbl.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")

        apply_btn.clicked.connect(_apply_key)
        input_row.addWidget(apply_btn)
        row_l.addLayout(input_row)
        row_l.addWidget(status_lbl)

        self._make_setting_row(layout, key, label, desc, row_widget)

    # ── Wine ─────────────────────────────────────────────────────────────────

    def _build_wine_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Wine")

        # Explanation
        explain = QLabel(
            "VaultPlay installs games using Wine prefixes. Each game gets its own "
            "isolated prefix at ~/.local/share/wineprefixes/<name>. The prefix is "
            "created with wineboot and redists installed via winetricks."
        )
        explain.setFont(QFont("DM Sans", 11))
        explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        explain.setWordWrap(True)
        layout.addWidget(explain)

        layout.addWidget(SectionHeader("Defaults"))

        prefix_combo = QComboBox()
        for label, val in [("New prefix per game (recommended)", "per_game"),
                            ("Use default ~/.wine (shared)", "default")]:
            prefix_combo.addItem(label, val)
        idx = prefix_combo.findData(db.get_setting("default_prefix_mode", "per_game"))
        prefix_combo.setCurrentIndex(max(0, idx))
        prefix_combo.currentIndexChanged.connect(
            lambda: self._save("default_prefix_mode", prefix_combo.currentData())
        )
        self._make_setting_row(layout, "default_prefix_mode",
                               "Default Wine Prefix Mode",
                               "Per-game prefixes keep games isolated from each other.",
                               prefix_combo)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Wine Drives"))
        drives_note = QLabel(
            "New Wine prefixes map your external drives as D:, E:, ... Wine reads "
            "every mapped drive when it starts, so a failing disk can make installs "
            "hang. Turn a drive off to keep it out of Wine. The list comes from the "
            "system mount table - nothing is read from the drives themselves."
        )
        drives_note.setFont(QFont("DM Sans", 11))
        drives_note.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        drives_note.setWordWrap(True)
        layout.addWidget(drives_note)
        drives_holder = QWidget()
        drives_lay = QVBoxLayout(drives_holder)
        drives_lay.setContentsMargins(0, 0, 0, 0)
        drives_lay.setSpacing(0)
        layout.addWidget(drives_holder)

        def _toggle_drive(path, mapped):
            import installer as _inst
            ex = set(_inst.excluded_mounts())
            if mapped:
                ex.discard(path)
            else:
                ex.add(path)
            _inst.set_excluded_mounts(ex)
            if not mapped:
                _inst.unmap_excluded_drives()

        def _fill_drives():
            import installer as _inst
            while drives_lay.count():
                item = drives_lay.takeAt(0)
                w = item.widget()
                if w is not None:
                    w.setParent(None)
                    w.deleteLater()
            mounts = _inst.list_candidate_mounts()
            excluded = set(_inst.excluded_mounts())
            if not mounts:
                empty = QLabel("No external drives found under /run/media, /mnt or /media.")
                empty.setFont(QFont("DM Sans", 11))
                empty.setStyleSheet(f"color: {COLORS['text_muted']};")
                drives_lay.addWidget(empty)
                return
            for mpath, fstype in mounts:
                toggle = SettingsToggle(str(mpath) not in excluded)
                toggle.changed.connect(lambda v, p=str(mpath): _toggle_drive(p, v))
                row = SettingsRow(mpath.name, f"{mpath}  ({fstype}) - map as a Wine drive")
                row.add_control(toggle)
                drives_lay.addWidget(row)

        drives_refresh = QPushButton("Refresh drive list")
        drives_refresh.clicked.connect(lambda _=False: _fill_drives())
        layout.addWidget(drives_refresh, alignment=Qt.AlignmentFlag.AlignLeft)
        _fill_drives()

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Installed Proton / Wine Versions"))

        ver_note = QLabel(
            "Detected from ~/.local/share/lutris/runners/wine/, "
            "~/.steam/root/compatibilitytools.d/, and Steam's compatibilitytools.d. "
            "Install more versions using ProtonUp-Qt (recommended) or Lutris."
        )
        ver_note.setFont(QFont("DM Sans", 11))
        ver_note.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        ver_note.setWordWrap(True)
        layout.addWidget(ver_note)

        # Show detected versions
        self.wine_versions_list = QWidget()
        scope_transparent(self.wine_versions_list)
        self._wine_ver_layout = QVBoxLayout(self.wine_versions_list)
        self._wine_ver_layout.setContentsMargins(0, 0, 0, 0)
        self._wine_ver_layout.setSpacing(4)
        self._refresh_wine_versions()
        layout.addWidget(self.wine_versions_list)

        refresh_ver_row = SettingsRow("", "")
        refresh_ver_btn = ActionButton("Refresh Detected Versions")
        refresh_ver_btn.clicked.connect(lambda: self._refresh_wine_versions())
        refresh_ver_row.add_control(refresh_ver_btn)
        layout.addWidget(refresh_ver_row)

        # Default version selector
        layout.addSpacing(16)
        self.default_wine_combo = QComboBox()
        self.default_wine_combo.setMinimumWidth(280)
        self._populate_wine_combo()
        self.default_wine_combo.currentIndexChanged.connect(
            lambda: self._save("default_proton_version",
                               self.default_wine_combo.currentData() or "")
        )
        self._make_setting_row(layout, "default_proton_version",
                               "Default Version (no ProtonDB data)",
                               "Used when ProtonDB has no recommendation for a game.",
                               self.default_wine_combo)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Redistributables"))

        detect_toggle = SettingsToggle(
            db.get_setting("auto_detect_redists", "true") == "true")
        detect_toggle.changed.connect(
            lambda v: self._save("auto_detect_redists", "true" if v else "false"))
        self._make_setting_row(layout, "auto_detect_redists",
                               "Auto-detect Required Redists via SteamDB",
                               "Query Steam API for depot-based redistributable requirements "
                               "when installing a game that has a Steam App ID.",
                               detect_toggle)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("ProtonDB"))

        protondb_explain = QLabel(
            "ProtonDB data is fetched live from protondb.com for each game that has a "
            "Steam App ID. Per-game community report counts are stored locally and shown "
            "in the install dialog so you can see which Proton version the community "
            "recommends and make your own choice. No API key required."
        )
        protondb_explain.setFont(QFont("DM Sans", 11))
        protondb_explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        protondb_explain.setWordWrap(True)
        layout.addWidget(protondb_explain)

        protondb_toggle = SettingsToggle(
            db.get_setting("protondb_auto_fetch", "true") == "true")
        protondb_toggle.changed.connect(
            lambda v: self._save("protondb_auto_fetch", "true" if v else "false"))
        self._make_setting_row(layout, "protondb_auto_fetch",
                               "Auto-fetch ProtonDB Compatibility",
                               "Fetch tier and per-version report counts after metadata "
                               "is retrieved. Runs in the background. No API key required.",
                               protondb_toggle)

        # Last fetched status
        pdb_status_row = SettingsRow(
            "Last Fetched",
            "When ProtonDB data was last refreshed for your library.")
        self.pdb_last_fetched_lbl = QLabel("")
        self.pdb_last_fetched_lbl.setFont(QFont("DM Mono", 9))
        self.pdb_last_fetched_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self._refresh_pdb_status_label()
        pdb_status_row.add_control(self.pdb_last_fetched_lbl)
        layout.addWidget(pdb_status_row)

        refresh_pdb_row = SettingsRow(
            "Refresh ProtonDB Data",
            "Re-fetches tier and per-version report counts for all games with a "
            "Steam App ID. Clears existing ProtonDB data first so everything is "
            "pulled fresh from protondb.com.")
        self.pdb_refresh_btn = ActionButton("Refresh Now")
        self.pdb_refresh_btn.clicked.connect(self._refresh_all_protondb)
        refresh_pdb_row.add_control(self.pdb_refresh_btn)
        layout.addWidget(refresh_pdb_row)

        self.pdb_status_lbl = QLabel("")
        self.pdb_status_lbl.setFont(QFont("DM Mono", 9))
        self.pdb_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        layout.addWidget(self.pdb_status_lbl)

        # ── Redistributables ──────────────────────────────────────────────────
        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Redistributables"))

        redist_explain = QLabel(
            "VaultPlay builds a per-game redistributable list from SteamCMD depot "
            "data and stores it in redists.json in your config folder. This file "
            "can be exported and imported to share data with another machine that "
            "doesn't have SteamCMD installed."
        )
        redist_explain.setFont(QFont("DM Sans", 11))
        redist_explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 8px;")
        redist_explain.setWordWrap(True)
        layout.addWidget(redist_explain)

        # SteamCMD status
        steamcmd_row = SettingsRow("SteamCMD", "Required for fetching redistributable data")
        self.steamcmd_status_lbl = QLabel("")
        self.steamcmd_status_lbl.setFont(QFont("DM Mono", 9))
        self._refresh_steamcmd_status()
        steamcmd_row.add_control(self.steamcmd_status_lbl)
        layout.addWidget(steamcmd_row)

        # File stats
        redist_stats_row = SettingsRow("redists.json", "Current redistributable data file")
        self.redist_stats_lbl = QLabel("")
        self.redist_stats_lbl.setFont(QFont("DM Mono", 9))
        self.redist_stats_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self._refresh_redist_stats()
        redist_stats_row.add_control(self.redist_stats_lbl)
        layout.addWidget(redist_stats_row)

        # Refresh missing
        refresh_missing_row = SettingsRow(
            "Fetch Missing Data",
            "Runs SteamCMD for all PC games not yet in redists.json. "
            "Skips games already processed.")
        self.redist_missing_btn = ActionButton("Fetch Missing")
        self.redist_missing_btn.clicked.connect(self._refresh_redists_missing)
        refresh_missing_row.add_control(self.redist_missing_btn)
        layout.addWidget(refresh_missing_row)

        # Refresh all
        refresh_all_row = SettingsRow(
            "Refresh All Data",
            "Re-runs SteamCMD for every PC game with a Steam App ID. "
            "Overwrites existing entries with fresh data.")
        self.redist_all_btn = ActionButton("Refresh All")
        self.redist_all_btn.clicked.connect(self._refresh_redists_all)
        refresh_all_row.add_control(self.redist_all_btn)
        layout.addWidget(refresh_all_row)

        self.redist_status_lbl = QLabel("")
        self.redist_status_lbl.setFont(QFont("DM Mono", 9))
        self.redist_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        layout.addWidget(self.redist_status_lbl)

        # Export / Import
        layout.addSpacing(8)
        export_row = SettingsRow(
            "Export redists.json",
            "Save a copy to share with another machine.")
        export_btn = ActionButton("Export…")
        export_btn.clicked.connect(self._export_redists)
        export_row.add_control(export_btn)
        layout.addWidget(export_row)

        import_row = SettingsRow(
            "Import redists.json",
            "Load data from another machine. Imported entries overwrite local ones.")
        import_btn = ActionButton("Import…")
        import_btn.clicked.connect(self._import_redists)
        import_row.add_control(import_btn)
        layout.addWidget(import_row)

        self.redist_import_lbl = QLabel("")
        self.redist_import_lbl.setFont(QFont("DM Mono", 9))
        self.redist_import_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        layout.addWidget(self.redist_import_lbl)

        layout.addStretch()
        return scroll

    def _refresh_wine_versions(self):
        while self._wine_ver_layout.count():
            item = self._wine_ver_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        versions = protondb_mod.get_versions_for_ui()
        if not versions:
            lbl = QLabel("No Proton/Wine versions found. Install via ProtonUp-Qt.")
            lbl.setFont(QFont("DM Sans", 11))
            lbl.setStyleSheet(f"color: {COLORS['danger']};")
            self._wine_ver_layout.addWidget(lbl)
        else:
            for label, value in versions:
                row = QWidget()
                row.setStyleSheet(
                    f"background: {COLORS['surface2']}; border: 1px solid {COLORS['border']};"
                    f" border-radius: 6px;")
                rl = QHBoxLayout(row)
                rl.setContentsMargins(12, 6, 12, 6)
                name_lbl = QLabel(label)
                name_lbl.setFont(QFont("DM Mono", 10))
                name_lbl.setStyleSheet(
                    f"color: {COLORS['accent2']}; background: transparent; border: none;")
                rl.addWidget(name_lbl, 1)
                self._wine_ver_layout.addWidget(row)
        # Also refresh the combo
        self._populate_wine_combo()

    def _populate_wine_combo(self):
        if not hasattr(self, "default_wine_combo"):
            return
        # Block signals so repopulating doesn't fire currentIndexChanged and
        # overwrite the saved setting with whatever item lands at index 0.
        self.default_wine_combo.blockSignals(True)
        self.default_wine_combo.clear()
        versions = protondb_mod.get_versions_for_ui()
        current = db.get_setting("default_proton_version", "")
        if not versions:
            self.default_wine_combo.addItem("No versions found", "")
        else:
            for label, value in versions:
                self.default_wine_combo.addItem(label, value)
            idx = self.default_wine_combo.findData(current)
            if idx >= 0:
                self.default_wine_combo.setCurrentIndex(idx)
        self.default_wine_combo.blockSignals(False)

    def _refresh_pdb_status_label(self):
        """Update the last-fetched label from DB."""
        if not hasattr(self, "pdb_last_fetched_lbl"):
            return
        try:
            # Find most recent protondb_fetched_at across all metadata rows
            with db.get_connection() as conn:
                row = conn.execute(
                    "SELECT MAX(protondb_fetched_at) AS last_at, "
                    "COUNT(CASE WHEN protondb_tier IS NOT NULL THEN 1 END) AS with_data, "
                    "COUNT(CASE WHEN steam_app_id IS NOT NULL THEN 1 END) AS eligible "
                    "FROM metadata"
                ).fetchone()
            if row and row["last_at"]:
                last_at = row["last_at"][:16].replace("T", " ")
                with_data = row["with_data"] or 0
                eligible  = row["eligible"] or 0
                self.pdb_last_fetched_lbl.setText(
                    f"{last_at}  ·  {with_data}/{eligible} games have data")
                self.pdb_last_fetched_lbl.setStyleSheet("color: #4ade80;")
            else:
                self.pdb_last_fetched_lbl.setText("Never fetched")
                self.pdb_last_fetched_lbl.setStyleSheet(
                    f"color: {COLORS['text_muted']};")
        except Exception:
            self.pdb_last_fetched_lbl.setText("—")
            self.pdb_last_fetched_lbl.setStyleSheet(
                f"color: {COLORS['text_muted']};")

    def _refresh_all_protondb(self):
        from PyQt6.QtCore import QThread, pyqtSignal as _Signal

        class _Worker(QThread):
            status = _Signal(str)
            done   = _Signal(int)   # games_updated count

            def run(self):
                try:
                    import time as _time

                    # No up-front wipe: fetch_and_store() always refetches and
                    # overwrites, and a failed fetch now keeps the old data
                    # (wiping first left nothing behind when offline).
                    games    = db.get_all_games()
                    import platforms
                    eligible = [g for g in games if _safe_get(g, "steam_app_id")
                                and platforms.is_pc(db.get_game_platform(g["id"]))]
                    total    = len(eligible)
                    count    = 0

                    self.status.emit(
                        f"Fetching ProtonDB data for {total} games…")

                    # Fetch counts.json once for the whole batch
                    counts = protondb_mod.fetch_counts()
                    if not counts:
                        self.status.emit(
                            "⚠ Could not fetch ProtonDB counts.json — "
                            "will use cached hashes only")

                    for g in eligible:
                        result = protondb_mod.fetch_and_store(g["id"], counts=counts)
                        if result:
                            count += 1
                        self.status.emit(
                            f"Fetching… {count}/{total} — "
                            f"{_safe_get(g, 'display_name') or ''}")
                        _time.sleep(0.05)

                    self.done.emit(count)
                except Exception as e:
                    import logging
                    logging.getLogger(__name__).error(
                        "ProtonDB refresh failed: %s", e)
                    self.status.emit(f"✗ Error: {e}")
                    self.done.emit(0)

        self.pdb_refresh_btn.setEnabled(False)
        self.pdb_refresh_btn.setText("Refreshing…")
        self.pdb_status_lbl.setText("Starting…")
        self.pdb_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")

        self._pdb_worker = _Worker()
        self._pdb_worker.status.connect(self.pdb_status_lbl.setText)
        self._pdb_worker.done.connect(self._on_pdb_refresh_done)
        self._pdb_worker.start()

    def _on_pdb_refresh_done(self, count: int):
        self.pdb_status_lbl.setText(
            f"✓ Done — {count} game(s) updated")
        self.pdb_status_lbl.setStyleSheet("color: #4ade80;")
        self.pdb_refresh_btn.setText("Refresh Now")
        self.pdb_refresh_btn.setEnabled(True)
        self._refresh_pdb_status_label()

    # ── Redistributables helpers ──────────────────────────────────────────────

    def _refresh_steamcmd_status(self):
        if not hasattr(self, "steamcmd_status_lbl"):
            return
        import redists as redists_mod
        if redists_mod.is_steamcmd_available():
            import shutil
            path = shutil.which("steamcmd")
            self.steamcmd_status_lbl.setText("● Detected at " + str(path))
            self.steamcmd_status_lbl.setStyleSheet("color: #4ade80;")
        else:
            self.steamcmd_status_lbl.setText(
                "○ Not installed  (sudo pacman -S steamcmd)")
            self.steamcmd_status_lbl.setStyleSheet(
                f"color: {COLORS['text_muted']};")

    def _refresh_redist_stats(self):
        if not hasattr(self, "redist_stats_lbl"):
            return
        try:
            import redists as redists_mod
            stats = redists_mod.get_stats()
            if not stats["exists"]:
                self.redist_stats_lbl.setText("No file yet")
                self.redist_stats_lbl.setStyleSheet(
                    f"color: {COLORS['text_muted']};")
            else:
                size_kb = stats["file_size"] / 1024
                text = (str(stats["total"]) + " entries  ·  " +
                        str(stats["with_data"]) + " with data  ·  " +
                        str(stats["missing"]) + " missing  ·  " +
                        str(round(size_kb, 1)) + " KB")
                self.redist_stats_lbl.setText(text)
                self.redist_stats_lbl.setStyleSheet(
                    "color: #4ade80;" if stats["missing"] == 0
                    else f"color: {COLORS['text_muted']};")
        except Exception:
            log.debug("redist stats failed", exc_info=True)
            self.redist_stats_lbl.setText("Error reading stats")
            self.redist_stats_lbl.setStyleSheet(
                f"color: {COLORS['danger']};")

    def _refresh_redists_missing(self):
        import redists as redists_mod
        if not redists_mod.is_steamcmd_available():
            self.redist_status_lbl.setText(
                "✗ SteamCMD not installed — cannot fetch data")
            self.redist_status_lbl.setStyleSheet(
                f"color: {COLORS['danger']};")
            return
        stats = redists_mod.get_stats()
        if stats["missing"] == 0:
            self.redist_status_lbl.setText(
                "✓ All games already have data — nothing to fetch")
            self.redist_status_lbl.setStyleSheet("color: #4ade80;")
            return
        est_secs = redists_mod.estimate_refresh_seconds(stats["missing"])
        est_mins = round(est_secs / 60, 1)
        self._start_redist_refresh(missing_only=True, estimated_mins=est_mins)

    def _refresh_redists_all(self):
        import redists as redists_mod
        if not redists_mod.is_steamcmd_available():
            self.redist_status_lbl.setText(
                "✗ SteamCMD not installed — cannot fetch data")
            self.redist_status_lbl.setStyleSheet(
                f"color: {COLORS['danger']};")
            return
        stats = redists_mod.get_stats()
        total = stats["total"] + stats["missing"]
        est_secs = redists_mod.estimate_refresh_seconds(total)
        est_mins = round(est_secs / 60, 1)
        self._start_redist_refresh(missing_only=False, estimated_mins=est_mins)

    def _start_redist_refresh(self, missing_only: bool, estimated_mins: float):
        from PyQt6.QtWidgets import QMessageBox

        action = "fetch missing" if missing_only else "refresh all"
        reply = QMessageBox.question(
            self,
            "Fetch Redistributable Data",
            "VaultPlay will run SteamCMD to " + action + " redistributable "
            "data for your library.\n\n"
            "Estimated time: ~" + str(estimated_mins) + " minutes\n\n"
            "The app will remain usable while this runs in the background.",
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Ok
        )
        if reply != QMessageBox.StandardButton.Ok:
            return

        from PyQt6.QtCore import QThread
        from PyQt6.QtCore import pyqtSignal as _Signal

        class _Worker(QThread):
            status = _Signal(str)
            done   = _Signal(int)

            def __init__(self, missing_only):
                super().__init__()
                self._missing_only = missing_only

            def run(self):
                import redists as _redists
                fn = _redists.refresh_missing if self._missing_only \
                     else _redists.refresh_all
                count = fn(
                    progress_cb=lambda cur, tot, name:
                        self.status.emit(
                            "Fetching… " + str(cur) + "/" + str(tot) +
                            " — " + name)
                )
                self.done.emit(count)

        self.redist_missing_btn.setEnabled(False)
        self.redist_all_btn.setEnabled(False)
        self.redist_status_lbl.setText("Starting SteamCMD…")
        self.redist_status_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']};")

        self._redist_worker = _Worker(missing_only)
        self._redist_worker.status.connect(self.redist_status_lbl.setText)
        self._redist_worker.done.connect(self._on_redist_refresh_done)
        self._redist_worker.start()

    def _on_redist_refresh_done(self, count: int):
        self.redist_status_lbl.setText(
            "✓ Done — " + str(count) + " game(s) processed")
        self.redist_status_lbl.setStyleSheet("color: #4ade80;")
        self.redist_missing_btn.setEnabled(True)
        self.redist_all_btn.setEnabled(True)
        self._refresh_redist_stats()

    def _export_redists(self):
        from PyQt6.QtWidgets import QFileDialog
        import redists as redists_mod
        if not redists_mod.get_redists_path().exists():
            self.redist_import_lbl.setText(
                "✗ No redists.json to export — run a fetch first")
            self.redist_import_lbl.setStyleSheet(
                f"color: {COLORS['danger']};")
            return
        dest, _ = QFileDialog.getSaveFileName(
            self,
            "Export redists.json",
            str(Path.home() / "redists.json"),
            "JSON files (*.json)"
        )
        if not dest:
            return
        ok = redists_mod.export_redists(Path(dest))
        if ok:
            self.redist_import_lbl.setText("✓ Exported to " + dest)
            self.redist_import_lbl.setStyleSheet("color: #4ade80;")
        else:
            self.redist_import_lbl.setText("✗ Export failed")
            self.redist_import_lbl.setStyleSheet(
                f"color: {COLORS['danger']};")

    def _import_redists(self):
        from PyQt6.QtWidgets import QFileDialog
        import redists as redists_mod
        src, _ = QFileDialog.getOpenFileName(
            self,
            "Import redists.json",
            str(Path.home()),
            "JSON files (*.json)"
        )
        if not src:
            return
        added, updated = redists_mod.import_redists(Path(src))
        self.redist_import_lbl.setText(
            "✓ Import complete — " + str(added) + " added, " +
            str(updated) + " updated")
        self.redist_import_lbl.setStyleSheet("color: #4ade80;")
        self._refresh_redist_stats()
