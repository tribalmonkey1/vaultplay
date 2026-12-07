"""ui.settings_p_scan — Settings page methods (split from settings_view.py, code unchanged)."""


from ui.widgets import SettingsToggle
from utils import safe_get as _safe_get
import logging

from PyQt6.QtWidgets import (
    QLabel, QComboBox, QScrollArea
)
from PyQt6.QtGui import QFont

import db
import dbsafety
import scanner
from ui.style import COLORS

log = logging.getLogger(__name__)

from ui.settings_widgets import (ActionButton, PathEdit, SectionHeader, SettingsRow)

class ScanCachePageMixin:
    """Methods for this Settings page; mixed into SettingsView."""

    # ── Scan & Cache ──────────────────────────────────────────────────────────

    def _build_scan_page(self) -> QScrollArea:
        scroll, layout = self._scrollable_page("Scan & Cache")
        layout.addWidget(SectionHeader("Library Scanning"))

        scan_toggle = SettingsToggle(db.get_setting("scan_on_launch", "true") == "true")
        scan_toggle.changed.connect(lambda v: self._save("scan_on_launch", "true" if v else "false"))
        self._make_setting_row(layout, "scan_on_launch",
                               "Scan on App Launch",
                               "Automatically check for new games when the app opens",
                               scan_toggle)

        interval_combo = QComboBox()
        for label, val in [("Every 15 min", "15"), ("Every 30 min", "30"),
                            ("Every hour", "60"), ("Never", "0")]:
            interval_combo.addItem(label, val)
        idx = interval_combo.findData(db.get_setting("scan_interval_minutes", "30"))
        interval_combo.setCurrentIndex(max(0, idx))
        interval_combo.currentIndexChanged.connect(
            lambda: self._save("scan_interval_minutes", interval_combo.currentData())
        )
        self._make_setting_row(layout, "scan_interval_minutes",
                               "Background Scan Interval",
                               "How often to check for new games while the app is running",
                               interval_combo)

        workers_combo = QComboBox()
        _cur_workers = db.get_setting("scan_workers", "8") or "8"
        _opts = [("1 (one at a time)", "1"), ("2", "2"), ("4", "4"), ("6", "6"),
                 ("8 (default)", "8"), ("12", "12"), ("16", "16")]
        if _cur_workers not in [v for _l, v in _opts]:
            _opts.append((_cur_workers, _cur_workers))
        for label, val in _opts:
            workers_combo.addItem(label, val)
        workers_combo.setCurrentIndex(max(0, workers_combo.findData(_cur_workers)))
        workers_combo.currentIndexChanged.connect(
            lambda: self._save("scan_workers", workers_combo.currentData())
        )
        self._make_setting_row(layout, "scan_workers",
                               "Parallel Scan Workers",
                               "How many game folders are scanned at the same time. "
                               "Higher is faster on a NAS; lower it (or use 1) if the NAS "
                               "or network struggles during a scan. Applies from the next scan.",
                               workers_combo)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Library Filters"))

        recent_combo = QComboBox()
        for label, val in [("7 days",  "7"),
                            ("14 days", "14"),
                            ("30 days", "30"),
                            ("60 days", "60"),
                            ("90 days", "90")]:
            recent_combo.addItem(label, val)
        idx = recent_combo.findData(db.get_setting("recently_added_days", "14"))
        recent_combo.setCurrentIndex(max(0, idx))
        recent_combo.currentIndexChanged.connect(
            lambda: self._save("recently_added_days", recent_combo.currentData())
        )
        self._make_setting_row(layout, "recently_added_days",
                               "\"Recently Added\" Window",
                               "How far back the Recently Added sidebar filter looks",
                               recent_combo)

        scan_now_row = SettingsRow("Last Scan", "")
        scan_now_btn = ActionButton("Scan Now")
        scan_now_btn.clicked.connect(lambda: self._trigger_scan_now(scan_now_row))
        scan_now_row.add_control(scan_now_btn)
        layout.addWidget(scan_now_row)

        self._last_scan_desc_lbl = QLabel(
            db.get_setting("last_scan_result", "Never scanned")
        )
        self._last_scan_desc_lbl.setFont(QFont("DM Sans", 10))
        self._last_scan_desc_lbl.setStyleSheet(f"color: {COLORS['text_muted']}; padding: 0 0 8px 0;")
        layout.addWidget(self._last_scan_desc_lbl)

        full_rescan_row = SettingsRow(
            "Full Rescan",
            "A normal scan skips games whose files haven't changed. A full rescan "
            "re-reads every game (it also runs by itself once a week).")
        full_rescan_btn = ActionButton("Full Rescan")

        def _full_rescan():
            nas = db.get_setting("nas_path", "")
            if nas and nas.strip() not in ("", "/"):
                db.set_setting("scan_force_full", "true")
                self.rescan_requested.emit(nas)

        full_rescan_btn.clicked.connect(lambda: _full_rescan())
        full_rescan_row.add_control(full_rescan_btn)
        layout.addWidget(full_rescan_row)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Metadata (Cover Art & Game Info)"))

        meta_explain = QLabel(
            "Metadata (cover art, descriptions, release dates) is fetched automatically "
            "after each scan — but only if a SteamGridDB API key is configured in API Keys. "
            "It runs in the background and does not block the UI. You can also trigger it "
            "manually below for any games that are still missing art."
        )
        meta_explain.setFont(QFont("DM Sans", 11))
        meta_explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 4px;")
        meta_explain.setWordWrap(True)
        layout.addWidget(meta_explain)

        self.meta_status_lbl = QLabel("")
        self.meta_status_lbl.setFont(QFont("DM Mono", 9))
        self.meta_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")

        meta_row = SettingsRow(
            "Fetch Missing Metadata",
            "Runs SteamGridDB (and IGDB if configured) for all games without art/info."
        )
        self.fetch_meta_btn = ActionButton("Fetch Now")
        self.fetch_meta_btn.clicked.connect(self._trigger_metadata_fetch)
        meta_row.add_control(self.fetch_meta_btn)
        layout.addWidget(meta_row)
        layout.addWidget(self.meta_status_lbl)

        review_row = SettingsRow(
            "Find Mismatched Games",
            "Lists games whose title doesn't fit their folder name (e.g. matched to "
            "the wrong game) so you can re-match them from the folder name."
        )
        review_btn = ActionButton("Review…")
        review_btn.clicked.connect(self._open_match_review)
        review_row.add_control(review_btn)
        layout.addWidget(review_row)

        # ── Trailers (Automatic Trailer Detection & Media Gallery) ────────────
        # Spec: Notion → Features → Fully Planned → Automatic Trailer
        # Detection & Media Gallery. Mirrors the ProtonDB/Redistributables
        # self-contained-QThread-in-this-file pattern above rather than the
        # Metadata section's "delegate to MainWindow via rescan_requested"
        # pattern, since this doesn't need anything MainWindow owns.
        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Trailers"))

        trailer_explain = QLabel(
            "Trailers are found automatically after each scan (Steam first, "
            "then GOG, then a YouTube search) — but only if the "
            "\"Auto-fetch Trailers\" toggle below is on. Runs in the "
            "background. A manually-set trailer (Edit Metadata → Browse "
            "Trailers…) is never overwritten by this pass."
        )
        trailer_explain.setFont(QFont("DM Sans", 11))
        trailer_explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 4px;")
        trailer_explain.setWordWrap(True)
        layout.addWidget(trailer_explain)

        trailer_auto_toggle = SettingsToggle(
            db.get_setting("trailer_auto_fetch", "true") == "true")
        trailer_auto_toggle.changed.connect(
            lambda v: self._save("trailer_auto_fetch", "true" if v else "false"))
        self._make_setting_row(layout, "trailer_auto_fetch",
                               "Auto-fetch Trailers",
                               "Detect a trailer (Steam \u2192 GOG \u2192 YouTube) after "
                               "metadata is fetched for each new game.",
                               trailer_auto_toggle)

        # ── In-app playback (ui/video_player.py) — per PC ────────────────
        autoplay_toggle = SettingsToggle(
            db.get_setting("trailer_autoplay", "false") == "true")
        self._make_setting_row(layout, "trailer_autoplay",
                               "Autoplay Trailers",
                               "Start playing the selected trailer automatically when "
                               "a game's page opens or a trailer thumbnail is picked. "
                               "Off: trailers play when you click them.",
                               autoplay_toggle)
        self.autoplay_muted_toggle = SettingsToggle(
            db.get_setting("trailer_autoplay_muted", "true") == "true")
        self.autoplay_muted_toggle.changed.connect(
            lambda v: self._save("trailer_autoplay_muted", "true" if v else "false"))
        self._make_setting_row(layout, "trailer_autoplay_muted",
                               "Mute Autoplayed Trailers",
                               "Autoplayed trailers start muted (click 🔇 to unmute). "
                               "Only available while Autoplay Trailers is on — a "
                               "trailer you click always plays with sound.",
                               self.autoplay_muted_toggle)
        self._autoplay_toggle = autoplay_toggle

        def _on_autoplay(v):
            self._save("trailer_autoplay", "true" if v else "false")
            self._sync_trailer_toggles()
        autoplay_toggle.changed.connect(_on_autoplay)
        self._sync_trailer_toggles()

        hw_toggle = SettingsToggle(
            db.get_setting("trailer_hw_decoding", "false") == "true")
        hw_toggle.changed.connect(
            lambda v: self._save("trailer_hw_decoding", "true" if v else "false"))
        self._make_setting_row(layout, "trailer_hw_decoding",
                               "Hardware Video Decoding",
                               "Decode trailers on the GPU (VA-API / NVDEC / VDPAU) "
                               "instead of the CPU. Off by default — trailers are "
                               "cheap to decode in software. Applies to the next "
                               "trailer played.",
                               hw_toggle)

        ytdlp_toggle = SettingsToggle(
            db.get_setting("ytdlp_auto_update", "true") == "true")
        ytdlp_toggle.changed.connect(
            lambda v: self._save("ytdlp_auto_update", "true" if v else "false"))
        self._make_setting_row(layout, "ytdlp_auto_update",
                               "Keep yt-dlp Updated",
                               "YouTube and GOG trailers are played through yt-dlp, "
                               "which YouTube breaks every few months. When on, "
                               "VaultPlay checks for a new yt-dlp every few days and "
                               "whenever a YouTube trailer fails, and installs it "
                               "into ~/.local/share/vaultplay (the AppImage itself "
                               "is never changed).",
                               ytdlp_toggle)

        ytdlp_row = SettingsRow(
            "Player Components",
            "What in-app playback is using on this PC.")
        self.ytdlp_status_lbl = QLabel("")
        self.ytdlp_status_lbl.setFont(QFont("DM Mono", 9))
        self.ytdlp_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.ytdlp_status_lbl.setWordWrap(True)
        self.ytdlp_update_btn = ActionButton("Update yt-dlp")
        self.ytdlp_update_btn.clicked.connect(self._trigger_ytdlp_update)
        ytdlp_row.add_control(self.ytdlp_status_lbl)
        ytdlp_row.add_control(self.ytdlp_update_btn)
        layout.addWidget(ytdlp_row)
        self._refresh_player_status()

        self.trailer_stats_lbl = QLabel("")
        self.trailer_stats_lbl.setFont(QFont("DM Mono", 9))
        self.trailer_stats_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self._refresh_trailer_stats()

        trailer_stats_row = SettingsRow(
            "Library Coverage",
            "How many games in your library have a trailer on record.")
        trailer_stats_row.add_control(self.trailer_stats_lbl)
        layout.addWidget(trailer_stats_row)

        trailer_backfill_row = SettingsRow(
            "Fetch Missing Trailers",
            "Runs trailer detection for every game that doesn't have one yet "
            "(and hasn't had one manually pinned) — the one-time catch-up "
            "for games that were already in your library before this "
            "feature existed.")
        self.trailer_backfill_btn = ActionButton("Fetch Now")
        self.trailer_backfill_btn.clicked.connect(self._trigger_trailer_backfill)
        trailer_backfill_row.add_control(self.trailer_backfill_btn)
        layout.addWidget(trailer_backfill_row)

        self.trailer_status_lbl = QLabel("")
        self.trailer_status_lbl.setFont(QFont("DM Mono", 9))
        self.trailer_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        layout.addWidget(self.trailer_status_lbl)

        # ── Steam Store Data (fills gaps IGDB left) ───────────────────────────
        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Steam Store Data"))

        steam_explain = QLabel(
            "Games with a Steam App ID get any missing description, developer, "
            "publisher, release date and genres filled in from their Steam "
            "store page. It only fills EMPTY fields — nothing IGDB (or you) "
            "already set is ever overwritten."
        )
        steam_explain.setFont(QFont("DM Sans", 11))
        steam_explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 4px;")
        steam_explain.setWordWrap(True)
        layout.addWidget(steam_explain)

        steam_fill_toggle = SettingsToggle(
            db.get_setting("steam_store_auto_fill", "true") == "true")
        steam_fill_toggle.changed.connect(
            lambda v: self._save("steam_store_auto_fill", "true" if v else "false"))
        self._make_setting_row(layout, "steam_store_auto_fill",
                               "Auto-fill from Steam",
                               "Fill empty details from the Steam store page "
                               "whenever metadata is fetched for a game.",
                               steam_fill_toggle)

        self.steam_fill_stats_lbl = QLabel("")
        self.steam_fill_stats_lbl.setFont(QFont("DM Mono", 9))
        self.steam_fill_stats_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self._refresh_steam_fill_stats()

        steam_fill_stats_row = SettingsRow(
            "Missing Details",
            "Steam-linked games still missing a description, developer, "
            "publisher, release date or genres.")
        steam_fill_stats_row.add_control(self.steam_fill_stats_lbl)
        layout.addWidget(steam_fill_stats_row)

        steam_fill_row = SettingsRow(
            "Fill Missing Details from Steam",
            "One-time catch-up for games already in your library: checks "
            "each Steam-linked game and fills only its empty fields. Some "
            "games (older or delisted) may have nothing on Steam to add.")
        self.steam_fill_btn = ActionButton("Fill Now")
        self.steam_fill_btn.clicked.connect(self._trigger_steam_fill)
        steam_fill_row.add_control(self.steam_fill_btn)
        layout.addWidget(steam_fill_row)

        self.steam_fill_status_lbl = QLabel("")
        self.steam_fill_status_lbl.setFont(QFont("DM Mono", 9))
        self.steam_fill_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.steam_fill_status_lbl.setWordWrap(True)
        layout.addWidget(self.steam_fill_status_lbl)

        # ── More Metadata Sources (IGDB platform matching + RAWG) ─────────────
        layout.addSpacing(24)
        layout.addWidget(SectionHeader("More Metadata Sources"))

        more_explain = QLabel(
            "Order of use for each game: IGDB first, then Steam (PC games with "
            "a Steam ID), then RAWG for anything still empty. Each source only "
            "fills EMPTY fields, so turning one off just means fewer gaps get "
            "filled — nothing already set is ever overwritten. RAWG needs a "
            "free API key (Settings \u2192 API Keys)."
        )
        more_explain.setFont(QFont("DM Sans", 11))
        more_explain.setStyleSheet(f"color: {COLORS['text_muted']}; padding-bottom: 4px;")
        more_explain.setWordWrap(True)
        layout.addWidget(more_explain)

        igdb_plat_toggle = SettingsToggle(
            db.get_setting("igdb_platform_filter", "true") == "true")
        igdb_plat_toggle.changed.connect(
            lambda v: self._save("igdb_platform_filter", "true" if v else "false"))
        self._make_setting_row(layout, "igdb_platform_filter",
                               "Match IGDB by platform",
                               "For console games, search IGDB only within the game's "
                               "own platform (from its library category folder, e.g. "
                               "PS2, Switch, 3ds) so it doesn't match a different "
                               "release. Falls back to an unfiltered search if nothing "
                               "is found. Applies the next time metadata is fetched.",
                               igdb_plat_toggle)

        rawg_toggle = SettingsToggle(
            db.get_setting("rawg_auto_fill", "true") == "true")
        rawg_toggle.changed.connect(
            lambda v: self._save("rawg_auto_fill", "true" if v else "false"))
        self._make_setting_row(layout, "rawg_auto_fill",
                               "Auto-fill from RAWG",
                               "Fill still-empty details from RAWG whenever metadata is "
                               "fetched (only when a RAWG API key is set).",
                               rawg_toggle)

        self.rawg_stats_lbl = QLabel("")
        self.rawg_stats_lbl.setFont(QFont("DM Mono", 9))
        self.rawg_stats_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self._refresh_rawg_stats()

        rawg_stats_row = SettingsRow(
            "Missing Details (all games)",
            "Games in your library still missing a description, developer, "
            "publisher, release date or genres, from any source.")
        rawg_stats_row.add_control(self.rawg_stats_lbl)
        layout.addWidget(rawg_stats_row)

        rawg_fill_row = SettingsRow(
            "Fill Missing Details from RAWG",
            "One-time catch-up: looks up each game with missing details on RAWG "
            "(matching its title, and its platform for console games) and fills "
            "only the empty fields. Skips a game when RAWG has no exact "
            "title match rather than guessing.")
        self.rawg_fill_btn = ActionButton("Fill Now")
        self.rawg_fill_btn.clicked.connect(self._trigger_rawg_fill)
        rawg_fill_row.add_control(self.rawg_fill_btn)
        layout.addWidget(rawg_fill_row)

        self.rawg_fill_status_lbl = QLabel("")
        self.rawg_fill_status_lbl.setFont(QFont("DM Mono", 9))
        self.rawg_fill_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.rawg_fill_status_lbl.setWordWrap(True)
        layout.addWidget(self.rawg_fill_status_lbl)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Metadata Cache"))

        cache_path_edit = PathEdit(db.get_setting("cache_path",
                                                   str(db.CONFIG_DIR / "cache")))
        cache_path_edit.changed.connect(lambda v: self._save("cache_path", v))
        self._make_setting_row(layout, "cache_path", "Cache Location",
                               "Where artwork and metadata are stored locally",
                               cache_path_edit)

        size_bytes = db.get_cache_size_bytes()
        cache_size_row = SettingsRow("Cache Size",
                                     scanner.format_size(size_bytes) + " currently cached")
        prune_btn = ActionButton("Remove Unused")
        prune_btn.setToolTip("Delete cached images nothing in the library or wishlist "
                             "uses any more (also runs automatically once a week)")
        prune_btn.clicked.connect(lambda: self._prune_cache(cache_size_row))
        cache_size_row.add_control(prune_btn)
        clear_btn = ActionButton("Clear & Re-fetch", danger=True)
        clear_btn.clicked.connect(self._clear_cache)
        cache_size_row.add_control(clear_btn)
        layout.addWidget(cache_size_row)

        layout.addSpacing(24)
        layout.addWidget(SectionHeader("Database"))

        db_row = SettingsRow(
            "Clear Entire Database",
            "Wipes all games, metadata, categories, art cache, and settings. "
            "Use this if you need a completely fresh start. The app will restart "
            "its configuration from scratch."
        )
        db_clear_btn = ActionButton("Clear Database", danger=True)
        db_clear_btn.clicked.connect(self._clear_database)
        db_row.add_control(db_clear_btn)
        layout.addWidget(db_row)

        layout.addStretch()
        return scroll

    def _trigger_scan_now(self, row: SettingsRow):
        nas_path = db.get_setting("nas_path", "")
        if nas_path and nas_path.strip() not in ("", "/"):
            # Rescan only — do NOT clear the DB (preserves blacklist etc.)
            self.rescan_requested.emit(nas_path)

    def _prune_cache(self, row):
        from PyQt6.QtWidgets import QApplication
        from PyQt6.QtCore import Qt
        import metadata as meta_mod
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            res = meta_mod.prune_unused_cache()
        finally:
            QApplication.restoreOverrideCursor()
        size_txt = scanner.format_size(db.get_cache_size_bytes()) + " currently cached"
        if res is None:
            note = " — couldn't check the wishlist (is its folder reachable?), nothing removed"
        else:
            note = f" — removed {res[0]} unused image(s), {scanner.format_size(res[1])}"
        if row.desc_label is not None:
            row.desc_label.setText(size_txt + note)

    def _clear_cache(self):
        try:
            db.clear_metadata_cache()
        except ValueError as e:
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.warning(self, "Cache not cleared", str(e))

    def _trigger_metadata_fetch(self):
        sgdb_key = db.get_setting("sgdb_api_key", "")
        if not sgdb_key:
            self.meta_status_lbl.setText(
                "⚠ No SteamGridDB API key configured — go to API Keys first")
            self.meta_status_lbl.setStyleSheet(f"color: {COLORS['danger']};")
            return
        self.fetch_meta_btn.setEnabled(False)
        self.fetch_meta_btn.setText("Fetching…")
        self.meta_status_lbl.setText("Starting metadata fetch…")
        self.meta_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.rescan_requested.emit("__metadata__")

    def _open_match_review(self):
        from ui.match_review_dialog import MatchReviewDialog
        dlg = MatchReviewDialog(self)
        dlg.refresh_requested.connect(self.bulk_metadata_refresh_requested)
        dlg.exec()

    # ── Trailer playback ──────────────────────────────────────────────────────

    def _sync_trailer_toggles(self):
        """Mute-on-autoplay can only be changed while autoplay is on. Also
        called from load_settings() after values are reloaded."""
        if hasattr(self, "_autoplay_toggle"):
            self.autoplay_muted_toggle.setEnabled(self._autoplay_toggle.isChecked())

    def _refresh_player_status(self):
        """libmpv + yt-dlp status line. The yt-dlp half runs `--version`
        at most once, so it's filled on a worker thread."""
        if not hasattr(self, "ytdlp_status_lbl"):
            return
        self.ytdlp_status_lbl.setText("checking…")
        from PyQt6.QtCore import QThread, pyqtSignal as _Signal
        from qt_threads import keep_until_finished

        class _Status(QThread):
            done = _Signal(str)

            def run(self):
                parts = []
                for fn in ("mpv", "ytdlp"):
                    try:
                        if fn == "mpv":
                            import mpv_loader
                            parts.append(mpv_loader.describe())
                        else:
                            import ytdlp_support
                            parts.append(ytdlp_support.status_text())
                    except Exception as e:
                        parts.append(f"{fn}: {e}")
                self.done.emit(" · ".join(parts))

        w = _Status()
        w.done.connect(self.ytdlp_status_lbl.setText)
        keep_until_finished(w)
        w.start()

    def _trigger_ytdlp_update(self):
        from PyQt6.QtCore import QThread, pyqtSignal as _Signal
        from qt_threads import keep_until_finished

        class _Update(QThread):
            done = _Signal(bool, str)

            def run(self):
                import ytdlp_support
                changed, msg = ytdlp_support.update(force=False)
                self.done.emit(changed, msg)

        self.ytdlp_update_btn.setEnabled(False)
        self.ytdlp_update_btn.setText("Updating…")

        def _done(changed, msg):
            from PyQt6.QtCore import QTimer
            self._refresh_player_status()
            self.ytdlp_status_lbl.setToolTip(msg)
            self.ytdlp_update_btn.setText(
                "Updated ✓" if changed else
                ("Up to date ✓" if "newest" in msg else "Update failed"))
            QTimer.singleShot(4000, lambda: (
                self.ytdlp_update_btn.setEnabled(True),
                self.ytdlp_update_btn.setText("Update yt-dlp")))
            logging.getLogger(__name__).info("Settings: %s", msg)

        w = _Update()
        w.done.connect(_done)
        keep_until_finished(w)
        w.start()

    # ── Trailer backfill ──────────────────────────────────────────────────────

    def _refresh_trailer_stats(self):
        """Live count of games with a trailer on record vs. total library
        size, for the Library Coverage row. Cheap — a single COUNT query,
        safe to call from load_settings() every time the page is opened."""
        if not hasattr(self, "trailer_stats_lbl"):
            return
        try:
            with db.get_connection() as conn:
                row = conn.execute(
                    "SELECT COUNT(*) AS total, "
                    "COUNT(CASE WHEN m.trailer_url IS NOT NULL AND m.trailer_url != '' "
                    "THEN 1 END) AS with_trailer "
                    "FROM games g LEFT JOIN metadata m ON m.game_id = g.id"
                ).fetchone()
            total = row["total"] or 0
            with_trailer = row["with_trailer"] or 0
            if total == 0:
                self.trailer_stats_lbl.setText("No games scanned yet")
                self.trailer_stats_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
            else:
                self.trailer_stats_lbl.setText(f"{with_trailer}/{total} games have a trailer")
                self.trailer_stats_lbl.setStyleSheet(
                    "color: #4ade80;" if with_trailer == total
                    else f"color: {COLORS['text_muted']};")
        except Exception:
            self.trailer_stats_lbl.setText("—")
            self.trailer_stats_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")

    def _refresh_steam_fill_stats(self):
        """How many Steam-linked games still have an empty detail field.
        Cheap single query; called on page load and live during the backfill."""
        if not hasattr(self, "steam_fill_stats_lbl"):
            return
        try:
            n = len(db.get_games_missing_steam_details())
        except Exception:
            self.steam_fill_stats_lbl.setText("")
            return
        self.steam_fill_stats_lbl.setText(
            f"{n} game(s) missing details" if n else "All Steam-linked games complete")
        self.steam_fill_stats_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']};" if n else "color: #4ade80;")

    def _refresh_rawg_stats(self):
        """Games (any source) still missing a detail field — updated live
        during the RAWG backfill and on page load."""
        if not hasattr(self, "rawg_stats_lbl"):
            return
        try:
            n = len(db.get_games_missing_details())
        except Exception:
            self.rawg_stats_lbl.setText("")
            return
        self.rawg_stats_lbl.setText(
            f"{n} game(s) missing details" if n else "No games missing details")
        self.rawg_stats_lbl.setStyleSheet(
            f"color: {COLORS['text_muted']};" if n else "color: #4ade80;")

    def _trigger_rawg_fill(self):
        """'Fill Missing Details from RAWG' — same self-contained-QThread
        shape as the Steam/trailer backfills. ~2 RAWG requests per game
        (search + detail), 0.3s apart; stops early on a rejected key."""
        from PyQt6.QtCore import QThread, pyqtSignal as _Signal

        key = db.get_setting("rawg_api_key", "").strip()
        if not key:
            self.rawg_fill_status_lbl.setText(
                "Add your RAWG API key first (Settings \u2192 API Keys \u2192 RAWG).")
            return

        class _Worker(QThread):
            status = _Signal(str)
            found  = _Signal()
            done   = _Signal(int, int, int, str)  # games_updated, fields, checked, error

            def run(self):
                import time as _time
                try:
                    import metadata as meta_mod
                    import rawg
                    games = db.get_games_missing_details()
                except Exception as e:
                    self.done.emit(0, 0, 0, str(e))
                    return
                total = len(games)
                games_updated = fields_filled = checked = 0
                for i, g in enumerate(games):
                    title = _safe_get(g, "title") or ""
                    self.status.emit(f"Looking up\u2026 {i + 1}/{total} \u2014 {title}")
                    try:
                        filled = meta_mod.fill_missing_from_rawg(
                            g["id"], title, _safe_get(g, "category"), key)
                    except rawg.RawgAuthError as e:
                        self.done.emit(games_updated, fields_filled, checked, str(e))
                        return
                    checked += 1
                    if filled:
                        games_updated += 1
                        fields_filled += len(filled)
                        self.found.emit()
                    _time.sleep(0.3)
                self.done.emit(games_updated, fields_filled, checked, "")

        self.rawg_fill_btn.setEnabled(False)
        self.rawg_fill_btn.setText("Working\u2026")
        self.rawg_fill_status_lbl.setText("Starting\u2026")
        self.rawg_fill_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self._rawg_fill_worker = _Worker()
        self._rawg_fill_worker.status.connect(self.rawg_fill_status_lbl.setText)
        self._rawg_fill_worker.found.connect(self._refresh_rawg_stats)
        self._rawg_fill_worker.done.connect(self._on_rawg_fill_done)
        self._rawg_fill_worker.start()

    def _on_rawg_fill_done(self, games_updated: int, fields_filled: int,
                           checked: int, error: str):
        self.rawg_fill_btn.setEnabled(True)
        self.rawg_fill_btn.setText("Fill Now")
        if error:
            self.rawg_fill_status_lbl.setText(
                f"\u2717 Stopped after {checked} game(s): {error}")
            self.rawg_fill_status_lbl.setStyleSheet("color: #f87171;")
        elif checked == 0:
            self.rawg_fill_status_lbl.setText("Nothing to do \u2014 no game is missing details.")
        elif games_updated:
            self.rawg_fill_status_lbl.setText(
                f"\u2713 Done \u2014 filled {fields_filled} field(s) across "
                f"{games_updated} of {checked} game(s) checked.")
            self.rawg_fill_status_lbl.setStyleSheet("color: #4ade80;")
        else:
            self.rawg_fill_status_lbl.setText(
                f"Done \u2014 checked {checked} game(s); RAWG had no exact title match "
                "or nothing new to add.")
        self._refresh_rawg_stats()

    def _trigger_steam_fill(self):
        """'Fill Missing Details from Steam' — same self-contained-QThread
        shape as the trailer backfill below. One cached Steam request per
        game (steam_store.get_app_details()), 0.5s apart to stay well under
        Steam's appdetails rate limit."""
        from PyQt6.QtCore import QThread, pyqtSignal as _Signal

        class _Worker(QThread):
            status = _Signal(str)
            found  = _Signal()
            done   = _Signal(int, int, int)   # games_updated, fields_filled, checked

            def run(self):
                import time as _time
                try:
                    import metadata as meta_mod
                    games = db.get_games_missing_steam_details()
                except Exception as e:
                    self.status.emit(f"\u2717 Error: {e}")
                    self.done.emit(0, 0, 0)
                    return
                total = len(games)
                games_updated = fields_filled = 0
                for i, g in enumerate(games):
                    title = _safe_get(g, "title") or ""
                    self.status.emit(f"Filling\u2026 {i + 1}/{total} \u2014 {title}")
                    filled = meta_mod.fill_missing_from_steam(
                        g["id"], g["steam_app_id"])
                    if filled:
                        games_updated += 1
                        fields_filled += len(filled)
                        self.found.emit()
                    _time.sleep(0.5)
                self.done.emit(games_updated, fields_filled, total)

        self.steam_fill_btn.setEnabled(False)
        self.steam_fill_btn.setText("Working\u2026")
        self.steam_fill_status_lbl.setText("Starting\u2026")
        self.steam_fill_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self._steam_fill_worker = _Worker()
        self._steam_fill_worker.status.connect(self.steam_fill_status_lbl.setText)
        self._steam_fill_worker.found.connect(self._refresh_steam_fill_stats)
        self._steam_fill_worker.done.connect(self._on_steam_fill_done)
        self._steam_fill_worker.start()

    def _on_steam_fill_done(self, games_updated: int, fields_filled: int, checked: int):
        self.steam_fill_btn.setEnabled(True)
        self.steam_fill_btn.setText("Fill Now")
        if checked == 0:
            self.steam_fill_status_lbl.setText("Nothing to do \u2014 no Steam-linked game is missing details.")
        elif games_updated:
            self.steam_fill_status_lbl.setText(
                f"\u2713 Done \u2014 filled {fields_filled} field(s) across "
                f"{games_updated} of {checked} game(s) checked.")
            self.steam_fill_status_lbl.setStyleSheet("color: #4ade80;")
        else:
            self.steam_fill_status_lbl.setText(
                f"Done \u2014 checked {checked} game(s); Steam had nothing new to add "
                "(or couldn't be reached \u2014 check your connection).")
        self._refresh_steam_fill_stats()

    def _trigger_trailer_backfill(self):
        """
        'Fetch Missing Trailers' — same self-contained-QThread-in-this-file
        shape as _refresh_all_protondb() above (not the Metadata section's
        delegate-to-MainWindow pattern), since trailer detection needs
        nothing MainWindow owns. Iterates db.get_games_missing_trailer()
        (already excludes manually-pinned trailers) and calls
        trailers.detect_trailer_for_game() per game, same 0.4s-per-request
        politeness spirit as metadata.py's own batch loop.
        """
        from PyQt6.QtCore import QThread, pyqtSignal as _Signal

        class _Worker(QThread):
            status = _Signal(str)
            found  = _Signal()      # one game just got a trailer (live coverage refresh)
            done   = _Signal(int)   # games_updated count

            def run(self):
                import time as _time
                try:
                    import trailers as trailers_mod
                except Exception as e:
                    self.status.emit(f"\u2717 Could not load trailers module: {e}")
                    self.done.emit(0)
                    return

                try:
                    games = db.get_games_missing_trailer()
                except Exception as e:
                    self.status.emit(f"\u2717 Error: {e}")
                    self.done.emit(0)
                    return

                total = len(games)
                if total == 0:
                    self.done.emit(0)
                    return

                trailers_mod.reset_diagnostics()
                count = 0
                for i, g in enumerate(games):
                    title = _safe_get(g, "title") or _safe_get(g, "display_name") or ""
                    self.status.emit(f"Fetching\u2026 {i + 1}/{total} \u2014 {title}")
                    try:
                        result = trailers_mod.detect_trailer_for_game(
                            _safe_get(g, "steam_app_id"),
                            title,
                            _safe_get(g, "developer") or "",
                            _safe_get(g, "publisher") or "",
                            trailers_mod.release_year(_safe_get(g, "release_date")),
                        )
                        if result:
                            db.set_trailer(g["id"], result["url"], result["source"],
                                           manual_override=False)
                            count += 1
                            self.found.emit()

                        # Media gallery too — built whether or not a trailer
                        # was found, since Steam screenshots (or the existing
                        # IGDB ones) are still worth showing in the carousel.
                        import json as _json
                        try:
                            igdb_shots = _json.loads(_safe_get(g, "screenshots") or "[]")
                            if not isinstance(igdb_shots, list):
                                igdb_shots = []
                        except (TypeError, ValueError):
                            igdb_shots = []
                        gallery = trailers_mod.build_media_gallery(
                            _safe_get(g, "steam_app_id"), igdb_shots, result)
                        if gallery:
                            db.set_media_gallery(g["id"], gallery)
                    except Exception as e:
                        import logging
                        logging.getLogger(__name__).warning(
                            "Trailer backfill failed for game %s: %s", title, e)
                    _time.sleep(0.4)

                self.done.emit(count)

        self.trailer_backfill_btn.setEnabled(False)
        self.trailer_backfill_btn.setText("Fetching\u2026")
        self.trailer_status_lbl.setText("Starting\u2026")
        self.trailer_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")

        self._trailer_worker = _Worker()
        self._trailer_worker.status.connect(self.trailer_status_lbl.setText)
        # Library Coverage ticks up live as trailers are found, instead of
        # only refreshing when the page is reopened.
        self._trailer_worker.found.connect(self._refresh_trailer_stats)
        self._trailer_worker.done.connect(self._on_trailer_backfill_done)
        self._trailer_worker.start()

    def _on_trailer_backfill_done(self, count: int):
        self.trailer_backfill_btn.setEnabled(True)
        self.trailer_backfill_btn.setText("Fetch Now")
        try:
            import trailers as _tr
            detail = _tr.diagnostics_summary()
        except Exception:
            detail = ""
        if count:
            self.trailer_status_lbl.setText(
                f"\u2713 Done \u2014 {count} game(s) got a trailer.  {detail}")
            self.trailer_status_lbl.setStyleSheet("color: #4ade80;")
        else:
            self.trailer_status_lbl.setText(
                "Done \u2014 no trailers found for the games checked.  " + detail)
            self.trailer_status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        self.trailer_status_lbl.setWordWrap(True)
        self._refresh_trailer_stats()

    def _clear_database(self):
        from PyQt6.QtWidgets import QMessageBox
        reply = QMessageBox.question(
            self,
            "Clear Entire Database",
            "This will wipe ALL games, metadata, categories, art, and settings. Are you sure? This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel
        )
        if reply == QMessageBox.StandardButton.Yes:
            # Last-resort safety net: keep a restorable snapshot even for an
            # explicit wipe (see <config>/backups/).
            dbsafety.backup_now("before_clear_database")
            db.clear_database()
            # Reload settings UI to reflect cleared state
            self.load_settings()
            if hasattr(self, "cat_list_layout"):
                self._refresh_category_list()
