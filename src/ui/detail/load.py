"""ui.detail.load — GameDetailView: loading a game or wishlist item into the page,
plus art/trailer/gallery loading (split from game_detail.py, code unchanged)."""
from core.utils import utcnow as _utcnow
from ui.widgets import NoScrollComboBox
import logging
from emulation import platforms
from core.utils import safe_get as _safe_get
import json
from pathlib import Path
from PyQt6.QtWidgets import (
    QWidget, QHBoxLayout, QLabel
)
from PyQt6.QtCore import (
    Qt
)
from PyQt6.QtGui import (
    QPixmap, QFont
)
import db
from library import scanner
from launch import protondb as protondb_mod
from emulation import console_games
from saves import save_backup
from wishlist import wishlist_store
from ui.style import COLORS
from ui.detail.detail_media import ImageLoader
from ui.detail.widgets import _InfoRow
from ui.detail.widgets import _VersionRow
from ui.detail.widgets import _LinkRow
from ui.detail.widgets import TrackerList, tracker_entry_text, checked_note
from ui.detail.detail_media import _WishlistArtLoader
from ui.detail.widgets import _format_version_dict
from ui.detail.widgets import _hex_rgba
from ui.detail.widgets import _install_tag_label

log = logging.getLogger(__name__)

# Matches db.VALID_COMPLETION_STATUSES — (value, display label) in display order.
COMPLETION_STATUS_OPTIONS = [
    ("unplayed",    "Unplayed"),
    ("in_progress", "In Progress"),
    ("completed",   "Completed"),
    ("abandoned",   "Abandoned"),
]


def _tracker_links_html(info: dict, is_new: bool) -> str:
    """'NEW  v1.0.3 · Site A' — each site's version and name one link to the
    page it was found on (like a library game's Latest row); NEW in gold."""
    import html
    from ui.detail.widgets import hv_badge_html
    parts = []
    for link in info.get("links") or []:
        version, site, url = link[:3]
        hv = hv_badge_html() if len(link) > 3 and link[3] else ""
        text = html.escape(" · ".join(x for x in (version or "Found", site) if x))
        if url:
            parts.append(f'<a href="{html.escape(url, quote=True)}" style="color:{COLORS["accent2"]};'
                         f' text-decoration:underline;">{text}</a>{hv}')
        else:
            parts.append(text + hv)
    new = (f'<span style="color:{COLORS["accent"]}; font-weight:600;">NEW</span>&nbsp;&nbsp;'
           if is_new else "")
    return new + "<br>".join(parts)


def _tracker_entry(t: dict, platform: str) -> dict:
    """A tracker (db.get_tracker_versions_for_game() / wishlist
    platform_entries() shape) as a TrackerList line: its version linked to
    the page, red HV, and "Site · checked 3 days ago" under it."""
    has = bool(t.get("dotted") or t.get("plain") or t.get("date"))
    page = has or t.get("status") == "ok"       # "?": page there, no version on it
    note = " · ".join(x for x in (t.get("label"), checked_note(t.get("checked_at"))) if x)
    return {"text": tracker_entry_text(t, platform), "url": t.get("url") if page else "",
            "hv": page and bool(t.get("hypervisor")), "note": note, "muted": not page,
            "tip": "" if has or not page else "The page is there but doesn't say which version"}


def _checked_note(checked_at) -> str:
    """'checked today' / 'checked 3 days ago' for the last tracker check."""
    import datetime
    try:
        dt = datetime.datetime.fromisoformat(str(checked_at)[:19])
    except (TypeError, ValueError):
        return ""
    days = (_utcnow() - dt).days
    return ("checked today" if days <= 0 else
            "checked 1 day ago" if days == 1 else f"checked {days} days ago")


def build_gallery_items(raw_gallery, trailer_url, trailer_source=None,
                        trailer_thumbnail=None, raw_screenshots=None) -> list:
    """
    The media gallery list for the detail page — shared by library games
    and wishlist items, so both get the same carousel and player:
      1. The stored gallery (Steam movies + screenshots, or whatever
         trailers.build_media_gallery() produced), if any — a JSON string
         (db column) or an already-decoded list (wishlist item).
      2. The primary trailer_url is always forced to the FRONT as the
         first video — covers a manual pin made after the gallery was
         last built, and items that got a trailer before a gallery existed
         for them.
      3. If there are no images at all, fall back to the IGDB screenshots
         (raw_screenshots — library games' old Screenshots data source).
    """
    items: list = []
    if raw_gallery:
        try:
            parsed = json.loads(raw_gallery) if isinstance(raw_gallery, str) else raw_gallery
            if isinstance(parsed, list):
                items = [dict(i) for i in parsed
                         if isinstance(i, dict) and i.get("url")]
        except (TypeError, ValueError):
            items = []

    trailer_url = (trailer_url or "").strip()
    if trailer_url:
        existing = next((i for i in items if i.get("url") == trailer_url), None)
        if existing is not None:
            items.remove(existing)
            primary = existing
        else:
            primary = {
                "type": "video", "url": trailer_url,
                "thumbnail_url": (trailer_thumbnail or "").strip() or None,
                "source": trailer_source or "manual",
                "label": "Trailer",
            }
        primary["type"] = "video"
        if not primary.get("thumbnail_url") and trailer_thumbnail:
            primary["thumbnail_url"] = trailer_thumbnail
        items.insert(0, primary)

    if raw_screenshots and not any(i.get("type") == "image" for i in items):
        try:
            shots = (json.loads(raw_screenshots)
                     if isinstance(raw_screenshots, str)
                     else (raw_screenshots or []))
            if not isinstance(shots, list):
                shots = []
        except (TypeError, ValueError):
            shots = []
        for n, url in enumerate(shots[:12]):
            if url:
                items.append({
                    "type": "image", "url": url, "thumbnail_url": url,
                    "source": "igdb", "label": f"Screenshot {n + 1}",
                })
    return items


class GameDetailLoadMixin:
    """Methods of GameDetailView; mixed into it."""

    # ── Load game ─────────────────────────────────────────────────────────────

    def load_game(self, game_id: int):
        # Reset art only when switching to a different game/mode; a reload of
        # the same game (favorite toggle etc.) keeps its art without flicker.
        _switching = (self._mode != "game" or self._game_id != game_id)
        self._mode = "game"
        self._wishlist_item_id = None
        self._wishlist_art_token = None
        if _switching:
            self._reset_art()
            self._hero_url_expected = ""
            self._cover_url_expected = ""
        self._game_id = game_id
        self._apply_mode_visibility()
        _keep_focus = None if _switching else self._ctrl_name_of(self._ctrl_focused_widget)
        self._ctrl_focused_widget = None

        game = db.get_game(game_id)
        if not game:
            return

        pc = not console_games.is_console_game(game)
        self.compatibility_btn.setVisible(pc)
        self.profiles_btn.setVisible(pc and bool(game["is_installed"]))
        self.profiles_btn.setText("Save profiles")
        self.profiles_btn.setToolTip("Manage linked characters and backups")
        self._load_game_info(game)
        self._load_action_buttons(game, game_id)
        self._load_media(game)
        self._load_notes_and_tags(game_id)
        self.extras.load(dict(game), pc)
        self._ctrl_restore_focus(_keep_focus)

    def _load_game_info(self, game):
        self._load_header(game)
        self._load_info_rows(game)
        self._load_version_rows(game, game["id"])
        self._load_save_backup_row(game["id"])
        self._load_completion_row(game)

    def _load_header(self, game) -> None:
        """Title, developer line, tag chips and description."""
        title = game["title"] or game["display_name"] or game["folder_name"]
        self.title_label.setText(title)

        # Developer line
        dev_parts = []
        if game["developer"]:
            dev_parts.append(f"Developed by {game['developer']}")
        if game["publisher"] and game["publisher"] != game["developer"]:
            dev_parts.append(f"Published by {game['publisher']}")
        self.dev_label.setText(" · ".join(dev_parts) if dev_parts else "")

        # Tags
        while self.tags_layout.count():
            item = self.tags_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if game["genres"]:
            try:
                genres = json.loads(game["genres"]) if isinstance(game["genres"], str) else game["genres"]
                for g in genres[:3]:
                    t = self._tag(g, COLORS["accent2"],
                                  "rgba(91,141,238,0.08)")
                    self.tags_layout.addWidget(t)
            except Exception:
                pass

        if game["release_date"]:
            self.tags_layout.addWidget(self._tag(str(game["release_date"])[:4]))

        # Install tag badge (installer / portable / iso)
        try:
            raw_tag = game["install_tag"]
        except (IndexError, KeyError):
            raw_tag = None
        if raw_tag:
            tag_lbl, tag_color, tag_bg = _install_tag_label(raw_tag)
            t = QLabel(tag_lbl)
            t.setFont(QFont("DM Mono", 9))
            t.setStyleSheet(
                "QLabel { color: " + tag_color + "; background: " + tag_bg + "; "
                "border: 1px solid " + _hex_rgba(tag_color, 0.35) + "; "
                "border-radius: 4px; padding: 2px 8px; }"
            )
            self.tags_layout.addWidget(t)

        if game["is_installed"]:
            t = self._tag("● Installed", COLORS["installed"], "rgba(74,222,128,0.07)")
            self.tags_layout.addWidget(t)
        if _safe_get(game, "missing_from_nas", 0):
            t = self._tag("⚠ Missing from NAS", COLORS["danger"], "rgba(248,113,113,0.08)")
            t.setToolTip("This game's folder or file is no longer on your NAS.")
            self.tags_layout.addWidget(t)

        # ProtonDB badge — PC games only
        is_pc_game = platforms.is_pc(db.get_game_platform(game["id"]))
        try:
            tier = game["protondb_tier"] if (game["protondb_tier"] and is_pc_game) else None
        except (IndexError, KeyError):
            tier = None
        if tier:
            label, color = protondb_mod.tier_display(tier)
            # Build background from color with low opacity
            bg = f"rgba({int(color[1:3],16)},{int(color[3:5],16)},{int(color[5:7],16)},0.10)"
            border = f"rgba({int(color[1:3],16)},{int(color[3:5],16)},{int(color[5:7],16)},0.35)"
            t = self._tag(f"ProtonDB: {label}", color, bg)
            t.setStyleSheet(f"""
                QLabel {{
                    color: {color};
                    background: {bg};
                    border: 1px solid {border};
                    border-radius: 4px;
                    padding: 2px 8px;
                    font-family: 'DM Mono';
                    font-size: 9px;
                }}
            """)
            self.tags_layout.addWidget(t)

        self.tags_layout.addStretch()

        # Description
        self.desc_label.setText(
            game["description"] or "No description available."
        )

    def _load_info_rows(self, game) -> None:
        """Info card: base rows, playtime and last played."""
        # Info card rows
        while self.info_card_layout.count() > 1:  # keep section title
            item = self.info_card_layout.takeAt(1)
            if item.widget():
                item.widget().deleteLater()

        # ProtonDB row
        proton_row_val = None
        _pc = platforms.is_pc(db.get_game_platform(game["id"]))
        try:
            _ptier = game["protondb_tier"] if _pc else None
            _prep  = game["protondb_reports"] or 0
        except (IndexError, KeyError):
            _ptier = None
            _prep  = 0
        if _ptier:
            label, _ = protondb_mod.tier_display(_ptier)
            proton_row_val = f"{label}  ({_prep} reports)"
        try:
            rec = game["recommended_proton"] if _pc else None
        except (IndexError, KeyError):
            rec = None
        if rec:
            proton_rec_val = protondb_mod.proton_version_label(rec)
        else:
            proton_rec_val = None

        try:
            raw_tag = game["install_tag"]
        except (IndexError, KeyError):
            raw_tag = None
        tag_display = _install_tag_label(raw_tag)[0] if raw_tag else None

        info_rows = [
            ("Developer",    game["developer"]),
            ("Publisher",    game["publisher"]),
            ("IP Holder",    game["ip_holder"]),
            ("Release Date", game["release_date"]),
            ("Genre",        ", ".join(json.loads(game["genres"])) if game["genres"] else None),
            ("GOG ID", str(game["gog_product_id"]) if game["gog_product_id"] else None),
            ("Install Type", tag_display),
            ("ProtonDB",     proton_row_val),
            ("Best Proton",  proton_rec_val),
            ("NAS Size",     scanner.format_size(game["size_bytes"] or 0) if game["file_type"] != "local" else None),
        ]
        from catalog import store_extras
        facts = store_extras.decode(dict(game).get("store_features"))
        for field in (*store_extras.TEXT, *store_extras.LISTS[1:]):
            if value := facts.get(field):
                info_rows.append((field, ", ".join(value) if isinstance(value, list) else str(value)))
        if game["is_installed"]:
            if game["proton_version"]:
                info_rows.append(("Runner", game["proton_version"]))
            if game["wine_prefix"]:
                prefix_name = Path(game["wine_prefix"]).name
                info_rows.append(("Wine Prefix", prefix_name))
            if game["exe_path"]:
                info_rows.append(("Exe Path", game["exe_path"]))

        for label, value in info_rows:
            if value:
                row = _InfoRow(label, value, mono=(label == "Wine Prefix"))
                if label == "ProtonDB":
                    row.setToolTip(protondb_mod.layer_summary(game))
                self.info_card_layout.addWidget(row)

        # ── Playtime row ──────────────────────────────────────────────────────
        try:
            playtime_mins = int(_safe_get(game, "playtime_minutes", 0) or 0)
        except (TypeError, ValueError):
            playtime_mins = 0
        last_played = _safe_get(game, "last_played")

        from launch.playtime import format_playtime
        playtime_str = format_playtime(playtime_mins)
        lp_str = "Never"

        if last_played:
            try:
                import datetime as _dt
                dt = _dt.datetime.fromisoformat(
                    str(last_played).replace("T", " ")[:19])
                delta = (_utcnow() - dt).days
                if delta == 0:
                    lp_str = "Today"
                elif delta == 1:
                    lp_str = "Yesterday"
                else:
                    lp_str = f"{delta} days ago"

            except (ValueError, TypeError):
                pass

        status = (game["completion_status"] or "unplayed").replace("_", " ").title()
        self._play_details = f"Playtime   {playtime_str}       │       Last played   {lp_str}       │       Status   "
        self.play_summary.setText(self._play_details + status)

    def _load_version_rows(self, game, game_id: int) -> None:
        """Info card: tracker, NAS and installed version rows."""
        # ── Version trackers ─────────────────────────────────────────────────
        # Every tracker and what its page shows, newest first; only the
        # newest until the chevron opens the rest. Always shown, even with
        # no trackers ("Unknown") — a clear hook to add some.
        try:
            trackers = db.get_tracker_versions_for_game(game_id)
        except Exception:
            log.exception("tracker versions for game %s", game_id)
            trackers = []
        tplat = db.get_category_platform(_safe_get(game, "category"))
        tl = TrackerList("Latest", [_tracker_entry(t, tplat) for t in trackers],
                         key=f"game:{game_id}")
        self.tracker_lists = [tl]
        self.info_card_layout.addWidget(tl)

        # ── NAS Version / Installed Version (Update & DLC Install Support) ─────
        # Distinct from Latest(v)/Latest(build) above, which come from the
        # web version tracker (a scraped page). These reflect what the
        # scanner itself detected directly from the NAS archive/exe/folder
        # name (NAS Version, refreshed on every scan), and what's actually
        # installed right now (Installed Version, set at install time /
        # after applying an update) — always shown, "Unknown" fallback,
        # never a blank row.
        # Version and build get a row each so both fit the narrow info card.
        platform = db.get_category_platform(_safe_get(game, "category"))
        from ui.tracking.version_edit_dialog import build_label
        blabel = build_label(platform)
        try:
            nas_version = db.get_nas_version_info(game_id)
        except Exception:
            nas_version = {"dotted": None, "plain": None, "date": None,
                           "manual": False, "dlc_count": None}

        _LINKED_TIP = ("Paired with the other half of this release — from "
                       "SteamDB's patch notes or a version and build you entered.")

        def add_pair_rows(prefix, v, manual=False):
            # Fill a missing version or build from a linked pair, marked 🔗.
            try:
                filled = db.fill_version_equivalents(game_id, v)
            except Exception:
                filled = v
            linked = {k for k in ("dotted", "plain") if filled.get(k) and not v.get(k)}
            v = filled
            ver_only = {k: v.get(k) for k in ("dotted", "date")}
            text = _format_version_dict(ver_only, platform)
            if text == "Unknown" and v.get("plain"):
                text = None        # build only: the build row says it all
            if text is not None:
                row = _InfoRow(f"{prefix} Version", text + ("  ✎" if manual else "")
                               + ("  🔗" if "dotted" in linked else ""))
                if manual:
                    row.setToolTip("Set by hand. Kept until the file or folder "
                                   "on your NAS changes.")
                elif "dotted" in linked:
                    row.setToolTip(_LINKED_TIP)
                self.info_card_layout.addWidget(row)
            if v.get("plain"):
                val = v["plain"] if platforms.is_pc(platform) else f"v{v['plain']}"
                row = _InfoRow(f"{prefix} {blabel.replace(' no.', '')}",
                               val + ("  🔗" if "plain" in linked else ""))
                if "plain" in linked:
                    row.setToolTip(_LINKED_TIP)
                self.info_card_layout.addWidget(row)

        missing = bool(_safe_get(game, "missing_from_nas", 0))
        if missing:
            row = _InfoRow("NAS Status", "Missing from NAS", warn=True)
            row.setToolTip(f"Not found at:\n{_safe_get(game, 'nas_path') or ''}")
            self.info_card_layout.addWidget(row)
        add_pair_rows("NAS", nas_version, manual=nas_version.get("manual", False))
        if nas_version.get("dlc_count") is not None:
            self.info_card_layout.addWidget(
                _InfoRow("DLC on NAS", str(nas_version["dlc_count"])))

        if game["is_installed"]:
            try:
                installed_version = db.get_installed_version(game_id)
            except Exception:
                installed_version = {"dotted": None, "plain": None, "date": None}
            add_pair_rows("Installed", installed_version)
            try:
                if db.nas_newer_than_installed(game_id):
                    upd = _InfoRow("Update", "⬆ Newer on NAS", highlight=True)
                    upd.setToolTip(f"NAS: {_format_version_dict(nas_version, platform)}\n"
                                   f"Installed: {_format_version_dict(installed_version, platform)}")
                    self.info_card_layout.addWidget(upd)
            except Exception:
                log.debug("NAS/installed comparison failed", exc_info=True)

    def _load_save_backup_row(self, game_id: int) -> None:
        """Info card: save-backup link status."""
        # ── Save Backup status ─────────────────────────────────────────────────
        # Linking happens automatically after the first play session when
        # the feature is enabled in Settings → Paths (Flow 1). On every
        # later view of this page, the symlink is re-checked (Flow 2's
        # cheap check, see save_backup.check_link_status) so a broken link
        # is visible here even without launching the game.
        if db.get_setting("save_backup_enabled", "false") == "true":
            try:
                save_paths = db.get_save_paths(game_id)
            except Exception:
                save_paths = {"save_path": None, "save_source_path": None}
            link_status = save_backup.check_link_status(
                save_paths.get("save_source_path"), save_paths.get("save_path"))
            if link_status == "ok":
                from saves import save_profiles
                try:
                    profile = save_profiles.active_name(game_id, include_protection=True)
                except (OSError, ValueError, RuntimeError):
                    profile = "Check profile index"
                if profile:
                    self.info_card_layout.addWidget(_InfoRow("Active profile", profile))
                    self.profiles_btn.setToolTip(f"Active profile · {profile}")
                    short = profile if len(profile) <= 22 else profile[:21] + "…"
                    self.profiles_btn.setText("Profile · " + short.replace("&", "&&"))
                save_row = _InfoRow("Save Backup", save_paths["save_path"], mono=True)
            elif link_status == "broken":
                save_row = _InfoRow(
                    "Save Backup",
                    f"⚠ Link broken (was: {save_paths.get('save_path')})",
                    warn=True)
            else:
                save_row = _InfoRow("Save Backup", "Not yet linked")
            self.info_card_layout.addWidget(save_row)

    def _load_completion_row(self, game) -> None:
        """Info card: completion status picker (always last)."""
        # ── Completion Status ──────────────────────────────────────────────────
        # Always last in the info card, per the Game Detail UI Layout spec.
        # Rebuilt every load_game() call (info_card_layout is cleared above),
        # same as every other row in this card.
        completion_row = QWidget()
        # Scoped: an unscoped sheet cascades into the combo's popup list and
        # made the dropdown transparent.
        completion_row.setObjectName("completionRow")
        completion_row.setStyleSheet("#completionRow { background: transparent; }")
        cr_layout = QHBoxLayout(completion_row)
        cr_layout.setContentsMargins(0, 10, 0, 0)
        cr_layout.setSpacing(8)

        cr_label = QLabel("Completion Status")
        cr_label.setFont(QFont("DM Sans", 11))
        cr_label.setStyleSheet(f"color: {COLORS['text_muted']}; background: transparent;")
        cr_layout.addWidget(cr_label)
        cr_layout.addStretch()

        self.completion_combo = NoScrollComboBox()
        self.completion_combo.setFont(QFont("DM Sans", 10))
        self.completion_combo.setFixedWidth(140)
        for value, label in COMPLETION_STATUS_OPTIONS:
            self.completion_combo.addItem(label, value)
        current_status = _safe_get(game, "completion_status", "unplayed") or "unplayed"
        idx = self.completion_combo.findData(current_status)
        if idx >= 0:
            self.completion_combo.setCurrentIndex(idx)
        # Connected after setCurrentIndex so restoring the saved value above
        # doesn't itself fire a redundant write back to the DB.
        self.completion_combo.currentIndexChanged.connect(self._on_completion_status_changed)
        cr_layout.addWidget(self.completion_combo)

        self.info_card_layout.addWidget(completion_row)

    def _load_action_buttons(self, game, game_id: int) -> None:
        """Install / play / uninstall / missing buttons."""
        # Install tag info
        try:
            raw_tag2 = game["install_tag"]
        except (IndexError, KeyError):
            raw_tag2 = None
        if raw_tag2:
            tag_lbl2, _, _ = _install_tag_label(raw_tag2)
            self.tag_info_label.setText(f"Detected type: {tag_lbl2}")
        else:
            self.tag_info_label.setText("")

        # Install / launch button state
        self.exe_missing_label.hide()
        self.open_folder_btn.hide()
        self.uninstall_btn.hide()

        if game["is_installed"]:
            self.install_btn.hide()
            self.locate_btn.hide()
            self.cogwheel_btn.set_game(game_id)
            if console_games.is_console_game(game):
                self.cogwheel_btn.hide()   # its actions are Wine/Proton-only
            else:
                self.cogwheel_btn.show()
                self.manage_btn.show()
            exe = (game["exe_path"] or "").strip()
            if exe and Path(exe).exists():
                self.launch_btn.show()
                self._launch_btn_available = True
                self.exe_missing_label.hide()
                self.open_folder_btn.hide()
            else:
                self._launch_btn_available = False
                # Installed but exe path missing or stale — cogwheel's
                # "Set Executable / Prefix / Install Paths…" is the fix.
                self.launch_btn.hide()
                self.exe_missing_label.show()
                install_path = (game["install_path"] or "").strip()
                if install_path:
                    self.open_folder_btn.show()
            self.uninstall_btn.show()
        else:
            self.install_btn.setVisible(game["file_type"] != "local")
            self.locate_btn.show()
            self.launch_btn.hide()
            self.cogwheel_btn.hide()
            self._launch_btn_available = False

        # The right-column card now only holds the launcher-missing warning
        # and its Open Folder button — shown only when that applies.
        self.install_card.setVisible(not self.exe_missing_label.isHidden())

        # Folder/file gone from the NAS: nothing to install from (Locate Game
        # still works for an existing install), and offer to remove it.
        missing = bool(_safe_get(game, "missing_from_nas", 0))
        self.install_btn.setEnabled(not missing)
        self.install_btn.setToolTip(
            "This game is no longer on your NAS, so it can't be installed." if missing else "")
        self.remove_missing_btn.setVisible(missing)

        # Currently Playing Indicator — apply after the block above so it
        # can override "▶ Launch Game" → "Playing..." if this game happens
        # to already be running (e.g. navigating to it while it's playing,
        # or reattachment on app restart already having set the state
        # before this page was ever loaded).
        self._update_launch_button_state()

        # Update library action buttons (favorite / hide)
        self._update_library_buttons(game)

    def _load_media(self, game) -> None:
        """Media gallery, hero and cover art, trailer."""
        # Media gallery — trailers + screenshots in one carousel. The title
        # is hidden outright when there's nothing to show (a game with no
        # trailer AND no screenshots), rather than leaving an empty section.
        self.media_gallery.set_items(self._build_gallery_items(game))
        self._screenshots_title.setVisible(self.media_gallery.has_items())

        # Async load hero + cover
        new_hero = game["hero_url"] or ""
        new_cover = game["cover_url"] or ""
        if new_hero != self._hero_url_expected:
            # URL changed (e.g. edited metadata) — drop the old hero.
            self.hero._bg_pix = None
            self.hero.update()
        if new_cover != self._cover_url_expected:
            self._reset_art_cover_only()
        self._hero_url_expected = new_hero
        self._cover_url_expected = new_cover

        if new_hero:
            loader = ImageLoader(new_hero)
            loader.signals.loaded.connect(self._on_hero_loaded)
            self._pool.start(loader)

        if new_cover:
            loader = ImageLoader(new_cover)
            loader.signals.loaded.connect(self._on_cover_loaded)
            self._pool.start(loader)


    def _load_notes_and_tags(self, game_id: int) -> None:
        """Notes (reset to read-only) and the tag editor."""
        # ── Notes ─────────────────────────────────────────────────────────────
        # Always reset to read-only view mode on load — a fresh page load
        # should never land mid-edit, even if the user had it open for a
        # different game last time this widget was reused.
        try:
            saved_notes = db.get_notes(game_id)
        except Exception:
            saved_notes = None
        self.notes_edit.setPlainText(saved_notes or "")
        self.notes_edit.setReadOnly(True)
        self.notes_edit_btn.setText("✎  Edit")

        # ── Tags ──────────────────────────────────────────────────────────────
        self.tag_input.clear()
        self._refresh_tags_display()

    # ── Load wishlist item ───────────────────────────────────────────────────

    def load_wishlist_item(self, item_id: str):
        """
        Wishlist mode — populates the same page shell load_game() uses,
        from wishlist_store.py instead of db.py, with every section that
        has no wishlist-side equivalent hidden by _apply_mode_visibility()
        (called first — see that method's docstring for the full list).
        """
        self._mode = "wishlist"
        self._wishlist_item_id = item_id
        self._hero_url_expected = ""
        self._cover_url_expected = ""
        self._wishlist_art_token = object()
        self._apply_mode_visibility()
        self._ctrl_focused_widget = None

        self._game_id = None
        item = wishlist_store.get_item(item_id)
        if not item:
            return
        from wishlist import wishlist_enrich
        busy = item_id in wishlist_enrich._refreshing
        self.wishlist_refresh_btn.setEnabled(not busy)
        self.wishlist_refresh_btn.setText("🔄  Refreshing…" if busy else "🔄  Refresh Metadata")

        title = item.get("title") or "(untitled)"
        self.title_label.setText(title)

        dev_parts = []
        developer = item.get("developer") or ""
        publisher = item.get("publisher") or ""
        if developer:
            dev_parts.append(f"Developed by {developer}")
        if publisher and publisher != developer:
            dev_parts.append(f"Published by {publisher}")
        self.dev_label.setText(" · ".join(dev_parts) if dev_parts else "")

        # Tags row: genres + release date + a "Wishlist" badge, mirroring
        # load_game()'s genre/release/status-badge row as closely as a
        # wishlist item's smaller data set allows.
        while self.tags_layout.count():
            titem = self.tags_layout.takeAt(0)
            if titem.widget():
                titem.widget().deleteLater()

        for g in (item.get("genres") or [])[:3]:
            t = self._tag(g, COLORS["accent2"], "rgba(91,141,238,0.08)")
            self.tags_layout.addWidget(t)

        release_date = (item.get("release_date") or "").strip()
        if release_date:
            self.tags_layout.addWidget(self._tag(release_date))

        self.tags_layout.addWidget(
            self._tag("🌟 Wishlist", COLORS["accent"], "rgba(232,199,106,0.10)"))
        self.tags_layout.addStretch()

        # ── Info card — just release date + genres (the fields a wishlist
        # item actually has); everything install/playtime/version/ProtonDB
        # related has no wishlist-side source and is skipped entirely
        # rather than shown as a row of "Unknown"s.
        while self.info_card_layout.count() > 1:
            citem = self.info_card_layout.takeAt(1)
            if citem.widget():
                citem.widget().deleteLater()

        from wishlist import wishlist_tracking
        wanted = wishlist_tracking.item_platforms(item)
        info_rows = [
            ("Developer",    developer),
            ("Publisher",    publisher),
            ("Release Date", release_date),
            ("Genre",        ", ".join(item.get("genres") or [])),
            ("Platforms",    ", ".join(platforms.platform_label(p) for p in wanted)),
        ]
        for label, value in info_rows:
            if value:
                row = _InfoRow(label, value)
                self.info_card_layout.addWidget(row)
        # What the trackers found, per platform — e.g. out on Switch now,
        # PC still to come
        # Each platform: every tracker that found it, newest first; only the
        # newest until the chevron opens the rest.
        found = wishlist_tracking.platform_entries(item)
        new_ps = set(wishlist_tracking.new_platforms(item))
        self.tracker_lists = []
        for p in wanted:
            label = f"Tracker · {platforms.platform_label(p)}"
            if found.get(p):
                tl = TrackerList(label, [_tracker_entry(e, p) for e in found[p]],
                                 key=f"wish:{item_id}:{p}", new=p in new_ps)
                self.tracker_lists.append(tl)
                self.info_card_layout.addWidget(tl)
            else:
                self.info_card_layout.addWidget(_InfoRow(label, "Not found yet"))

        # ── Cover / hero — a wishlist item only has one image, used for both.
        self.cover_img.setPixmap(QPixmap())
        self.cover_img.setStyleSheet(f"""
            background: {COLORS['surface2']};
            border: 2px solid rgba(255,255,255,0.12);
            border-radius: 8px;
        """)
        self.hero._bg_pix = None
        self.hero.update()
        cover_url = item.get("cover_url") or ""
        hero_url = item.get("hero_url") or ""
        if cover_url:
            _tok = self._wishlist_art_token
            loader = _WishlistArtLoader(cover_url)
            loader.signals.loaded.connect(
                lambda path, _t=_tok, _h=bool(hero_url): self._on_wishlist_art_loaded(path, not _h)
                if _t is self._wishlist_art_token else None)
            self._pool.start(loader)
        if hero_url:          # fetched wide art: the banner, cover stays the cover
            _tok = self._wishlist_art_token
            hl = _WishlistArtLoader(hero_url)
            hl.signals.loaded.connect(
                lambda path, _t=_tok: self.hero.set_image(path)
                if _t is self._wishlist_art_token else None)
            self._pool.start(hl)

        # ── About — a fetched (or later typed) description
        desc = (item.get("description") or "").strip()
        self._about_title.setVisible(bool(desc))
        self.desc_label.setVisible(bool(desc))
        if desc:
            self.desc_label.setText(desc)

        # ── Media — the same gallery + in-app player as a library game: the
        # item's trailer first, then its stored gallery (all Steam trailers
        # and screenshots, saved by wishlist_enrich on a metadata fetch).
        self.media_gallery.set_items(build_gallery_items(
            item.get("media_gallery"), item.get("trailer_url"),
            item.get("trailer_source"), item.get("trailer_thumbnail")))
        self._screenshots_title.setVisible(self.media_gallery.has_items())

        # ── Notes ─────────────────────────────────────────────────────────────
        self.notes_edit.setPlainText(item.get("notes") or "")
        self.notes_edit.setReadOnly(True)
        self.notes_edit_btn.setText("✎  Edit")

    def _on_wishlist_art_loaded(self, local_path: str, as_hero: bool = True):
        pix = QPixmap(local_path)
        if pix.isNull():
            return
        scaled = pix.scaled(110, 165,
                            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                            Qt.TransformationMode.SmoothTransformation)
        self.cover_img.setPixmap(scaled)
        self.cover_img.setStyleSheet("""
            border: 2px solid rgba(255,255,255,0.15);
            border-radius: 8px;
        """)
        if as_hero:
            self.hero.set_image(local_path)

    def _on_hero_loaded(self, url: str, local_path: str):
        if self._mode != "game" or url != self._hero_url_expected:
            return   # stale load for a previously viewed game
        self.hero.set_image(local_path)

    def _on_cover_loaded(self, url: str, local_path: str):
        if self._mode != "game" or url != self._cover_url_expected:
            return   # stale load for a previously viewed game
        pix = QPixmap(local_path)
        if not pix.isNull():
            scaled = pix.scaled(110, 165,
                                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                Qt.TransformationMode.SmoothTransformation)
            self.cover_img.setPixmap(scaled)
            self.cover_img.setStyleSheet("""
                border: 2px solid rgba(255,255,255,0.15);
                border-radius: 8px;
            """)

    def _build_gallery_items(self, game) -> list:
        """Media gallery list for a real game — see build_gallery_items()."""
        return build_gallery_items(
            _safe_get(game, "media_gallery"), _safe_get(game, "trailer_url"),
            _safe_get(game, "trailer_source"), None, _safe_get(game, "screenshots"))
