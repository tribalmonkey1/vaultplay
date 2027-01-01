"""
ui/wishlist/wishlist_dialog.py — Add/Edit Wishlist Item dialog for VaultPlay

Spec: Notion → Features → Fully Planned → Wishlist.

Modeled on edit_metadata_dialog.py's structure (SectionBox pattern, single
scrollable QDialog). Fields: Title (required), Developer/Publisher/Genres
(optional freetext, added so the Game Detail page's wishlist mode has the
same info-card shape a real game does), Release Date (freetext, optional),
Notes (optional), Trailer URL (optional — any video page; Steam/GOG/
YouTube search results will fill this automatically in a future pass, but
every trailer set from this dialog today is a manual, user-pinned choice —
see wishlist_store.py's trailer_url/trailer_source/trailer_manual_override
fields), Cover art (dual URL/Upload, same pattern as Edit Metadata's
_ArtField, plus a "Browse SteamGridDB…" button reusing
cover_art_picker_dialog.CoverArtPickerDialog in search-name-only mode).

Unlike Edit Metadata's art fields, an "Upload" pick here is copied into
the SHARED <wishlist_path>/wishlist_art/ folder (via wishlist_store.py),
not the local ~/.config/vaultplay/cache — so it's visible from any
machine pointed at the same shared folder. See wishlist_store.py's module
docstring for why.

One dialog instance handles both Add (item=None) and Edit (item=dict,
from wishlist_store.get_items()) — same "one dialog, optional initial
row" shape used elsewhere in this codebase isn't quite precedented, but
mirrors EditMetadataDialog's always-there-is-an-existing-row assumption
closely enough that duplicating the whole dialog for Add vs. Edit would
just be two near-identical copies of the same form.
"""

from ui.widgets import SectionBox
from ui.catalog.art_field import ArtFieldBase, field_row as _field_row
import logging
from typing import Optional

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QLineEdit,
    QTextEdit, QWidget, QFrame, QScrollArea, QMenu,
)
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont

import db
from wishlist import wishlist_store
from ui.style import COLORS, accent_button_style

log = logging.getLogger(__name__)

_LABEL_BASE = "background: transparent; border: none;"


# ── Cover art field ────────────────────────────────────────────────────────

class _WishlistArtField(ArtFieldBase):
    """
    Cover art picker like Edit Metadata's _ArtField, but an "Upload" pick is
    copied into the SHARED <wishlist_path>/wishlist_art/ folder (see
    wishlist_store.py) instead of the local cache, and resolve_value()
    returns a path relative to wishlist_path for uploads.

    initial_cover_url is whatever's stored in the item's cover_url field
    already — either a URL or a "wishlist_art/<uuid>.ext" relative path.
    Wishlist entries carry no sgdb_id/steam_app_id, so SteamGridDB is
    searched by the current title only.
    """

    def __init__(self, initial_cover_url: str, title_provider,
                 sgdb_key: str, parent=None):
        super().__init__(
            "cover", initial_cover_url,
            context_provider=lambda: {
                "sgdb_id": None, "steam_app_id": None,
                "title": (title_provider() or "").strip(),
            },
            sgdb_key=sgdb_key, parent=parent)

    def _resolve_local(self, value: str) -> Optional[str]:
        if wishlist_store.is_local_art_path(value):
            return wishlist_store.resolve_cover_path(value) or ""
        return None

    def resolve_value(self) -> tuple[str, Optional[str]]:
        """
        Returns (cover_url_to_store, error_message). error_message is
        None on success. Value to store:
          - URL mode: whatever's in the text field (blank → "")
          - Upload mode + a NEW file picked this session: copy it into
            wishlist_art/ now and return the resulting relative path. If
            the copy fails (e.g. wishlist_path unreachable right now),
            returns ("", error_message) — caller should block Save.
          - Upload mode + nothing new picked: keep the original value
            as-is (already a wishlist_art/... path, or blank).
        """
        if self.url_radio.isChecked():
            return self.url_edit.text().strip(), None
        if self._new_upload_path:
            rel = wishlist_store.copy_art_into_wishlist(self._new_upload_path)
            if rel is None:
                return "", ("Could not copy the image into the Wishlist folder — "
                           "check that the Wishlist location in Settings → Paths "
                           "is reachable.")
            return rel, None
        return self._initial_value or "", None


# ── Main dialog ───────────────────────────────────────────────────────────────

class _StayOpenMenu(QMenu):
    """Ticking a platform keeps the menu open, so several can be picked."""

    def mouseReleaseEvent(self, e):
        a = self.activeAction()
        if a is not None and a.isCheckable():
            a.trigger()
            return
        super().mouseReleaseEvent(e)


class PlatformPicker(QPushButton):
    """"PC, Switch ▾" — a menu of every platform, any number ticked. At
    least one stays ticked (unticking the last puts PC back)."""

    def __init__(self, selected: list, parent=None):
        super().__init__(parent)
        from emulation import platforms as plat
        self._order = [pid for pid, _l in plat.PLATFORMS]
        self._sel = [p for p in self._order if p in (selected or [])] or [plat.PC]
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # Looks like the text fields beside it (style.py's QLineEdit). A push
        # button with a menu ignores padding for its own text, so the text is
        # a label inside it with the fields' 12 px inset.
        self.setStyleSheet(f"""
            QPushButton {{ background: {COLORS['surface']}; border: 1px solid {COLORS['border']};
                          border-radius: 8px; padding: 7px 12px; }}
            QPushButton:hover, QPushButton:focus {{ border-color: rgba(255,255,255,0.18); }}
            QPushButton::menu-indicator {{ subcontrol-position: right center; right: 12px; }}
        """)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(13, 0, 32, 0)          # 12 px padding + 1 px border; room for ▾
        self._label = QLabel()
        self._label.setStyleSheet(
            f"color: {COLORS['text']}; font-size: 13px; background: transparent; border: none;")
        self._label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._label)
        self.setMinimumHeight(QLineEdit().sizeHint().height())
        self._menu = _StayOpenMenu(self)
        self._menu.setStyleSheet(f"""
            QMenu {{ background: {COLORS['surface2']}; border: 1px solid {COLORS['border']};
                    border-radius: 8px; padding: 4px 0; color: {COLORS['text']}; }}
            QMenu::item {{ padding: 5px 22px 5px 10px; }}
            QMenu::item:selected {{ background: {COLORS['surface3']}; }}
        """)
        self._actions = {}
        for pid, label in plat.PLATFORMS:
            a = self._menu.addAction(label)
            a.setCheckable(True)
            a.setChecked(pid in self._sel)
            a.toggled.connect(lambda on, p=pid: self._toggle(p, on))
            self._actions[pid] = a
        self.setMenu(self._menu)
        self._refresh()

    def _toggle(self, pid: str, on: bool):
        if on and pid not in self._sel:
            self._sel.append(pid)
        elif not on and pid in self._sel:
            self._sel.remove(pid)
        if not self._sel:                        # never none: back to PC
            self._sel = ["pc"]
            a = self._actions["pc"]
            a.blockSignals(True)
            a.setChecked(True)
            a.blockSignals(False)
        self._sel.sort(key=self._order.index)
        self._refresh()

    def _refresh(self):
        from emulation import platforms as plat
        self._label.setText(", ".join(plat.platform_label(p) for p in self._sel))

    def text(self) -> str:
        return self._label.text()

    def selected(self) -> list:
        return list(self._sel)


_HINT_TONES = {"gold": "#e8c76a", "green": "#4ade80", "blue": "#8fb0f5",
               "muted": "#9ca3af", "red": "#f87171"}


def release_hint_html(text: str) -> str:
    """The release-date field's live reading: "Read as: Summer 2029 —
    Tracker checks start Jun 21, 2029 …"."""
    import html
    from catalog import release_dates
    head, detail, tone = release_dates.describe(release_dates.read(text))
    return (f'<span style="color:{_HINT_TONES.get(tone, "#9ca3af")}; font-weight:600">'
            f'{html.escape(head)}</span> '
            f'<span style="color:#c4c8d2">\u2014 {html.escape(detail)}</span>')


class WishlistItemDialog(QDialog):
    """
    item=None → Add mode. item=a dict from wishlist_store.get_items() →
    Edit mode, pre-filled. Emits `saved` with the item's id on success.
    """
    saved = pyqtSignal(str)   # wishlist item id

    def _update_release_hint(self, *_):
        self.release_hint.setText(release_hint_html(self.release_edit.text()))

    def __init__(self, item: Optional[dict] = None, parent=None):
        super().__init__(parent)
        self._item_id = item.get("id") if item else None
        is_edit = item is not None

        self.setWindowTitle("Edit Wishlist Item" if is_edit else "Add to Wishlist")
        self.setModal(True)
        self.setMinimumWidth(520)
        self.setFixedWidth(540)
        self.setStyleSheet(f"QDialog {{ background: {COLORS['surface']}; }}")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        body = QWidget()
        body.setStyleSheet(f"background: {COLORS['surface']};")
        body_l = QVBoxLayout(body)
        body_l.setContentsMargins(20, 18, 20, 16)
        body_l.setSpacing(12)

        # ── Basic Info ────────────────────────────────────────────────────────
        basic_box = SectionBox("Details")

        self.title_edit = QLineEdit(item.get("title", "") if item else "")
        self.title_edit.setPlaceholderText("Game title")
        basic_box.add(_field_row("Title", self.title_edit))

        self.developer_edit = QLineEdit(item.get("developer", "") if item else "")
        self.developer_edit.setPlaceholderText("Optional")
        basic_box.add(_field_row("Developer", self.developer_edit))

        self.publisher_edit = QLineEdit(item.get("publisher", "") if item else "")
        self.publisher_edit.setPlaceholderText("Optional")
        basic_box.add(_field_row("Publisher", self.publisher_edit))

        self.release_edit = QLineEdit(item.get("release_date", "") if item else "")
        self.release_edit.setPlaceholderText(
            "e.g. March 2027, Dec 4th 2026, summer 2029, Q3 2028 — or blank if out")
        basic_box.add(_field_row("Release Date", self.release_edit))
        # How the date was read, and when tracker checks start — live, so a
        # date read wrong (or not at all) shows while typing
        self.release_hint = QLabel()
        self.release_hint.setWordWrap(True)
        self.release_hint.setFont(QFont("DM Sans", 9))
        self.release_hint.setContentsMargins(110, 0, 0, 2)
        self.release_hint.setStyleSheet("background: transparent; border: none;")
        basic_box.add(self.release_hint)
        self.release_edit.textChanged.connect(self._update_release_hint)
        self._update_release_hint()
        # Platforms it's wanted on: tracker sites are only asked about games
        # on their platform. None set (older items) = PC.
        from wishlist import wishlist_tracking
        self._platforms = (wishlist_tracking.item_platforms(item) if item else ["pc"])
        self.platforms_btn = PlatformPicker(self._platforms)
        basic_box.add(_field_row("Platforms", self.platforms_btn))

        genres_list = (item.get("genres") or []) if item else []
        self.genres_edit = QLineEdit(", ".join(genres_list))
        self.genres_edit.setPlaceholderText("Action, RPG, Adventure (optional)")
        basic_box.add(_field_row("Genres", self.genres_edit))

        body_l.addWidget(basic_box)

        # ── Notes ─────────────────────────────────────────────────────────────
        notes_box = SectionBox("Notes")
        self.notes_edit = QTextEdit()
        self.notes_edit.setPlainText(item.get("notes", "") if item else "")
        self.notes_edit.setFixedHeight(80)
        self.notes_edit.setStyleSheet(f"""
            QTextEdit {{
                background: {COLORS['surface3']};
                border: 1px solid {COLORS['border']};
                border-radius: 6px;
                color: {COLORS['text']};
                padding: 6px 8px;
            }}
        """)
        notes_box.add(self.notes_edit)
        body_l.addWidget(notes_box)

        # ── Trailer ───────────────────────────────────────────────────────────
        # Any video page URL — Steam, GOG, YouTube, whatever. Setting this here
        # always counts as a manual pin (trailer_source="manual",
        # trailer_manual_override=True — see wishlist_store.py) so a future
        # automatic-detection pass never silently overwrites it, same "user's
        # explicit choice always wins" rule install_tag_override and
        # version_trackers.is_manual already establish elsewhere in this app.
        trailer_box = SectionBox("Trailer")
        self.trailer_edit = QLineEdit(item.get("trailer_url", "") if item else "")
        self.trailer_edit.setFont(QFont("DM Mono", 10))
        self.trailer_edit.setPlaceholderText(
            "https://… (Steam, GOG, YouTube, or any video page — optional)")
        self.trailer_edit.setStyleSheet(f"color: {COLORS['accent2']};")
        trailer_box.add(self.trailer_edit)
        body_l.addWidget(trailer_box)

        # ── Cover art ─────────────────────────────────────────────────────────
        art_box = SectionBox("Cover Art")
        sgdb_key = db.get_setting("sgdb_api_key", "")
        self.art_field = _WishlistArtField(
            item.get("cover_url", "") if item else "",
            title_provider=lambda: self.title_edit.text(),
            sgdb_key=sgdb_key,
        )
        art_box.add(self.art_field)
        body_l.addWidget(art_box)

        self._status_lbl = QLabel("")
        self._status_lbl.setFont(QFont("DM Sans", 10))
        self._status_lbl.setStyleSheet(f"color: {COLORS['danger']}; {_LABEL_BASE}")
        self._status_lbl.setWordWrap(True)
        self._status_lbl.hide()
        body_l.addWidget(self._status_lbl)
        body_l.addStretch()

        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        # ── Footer ────────────────────────────────────────────────────────────
        footer = QWidget()
        footer.setStyleSheet(
            f"background: {COLORS['surface']}; border-top: 1px solid {COLORS['border']};")
        foot_l = QHBoxLayout(footer)
        foot_l.setContentsMargins(20, 12, 20, 12)
        foot_l.addStretch()
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)
        foot_l.addWidget(self.cancel_btn)
        self.save_btn = QPushButton("Save")
        self.save_btn.setStyleSheet(accent_button_style())
        self.save_btn.clicked.connect(self._on_save)
        foot_l.addWidget(self.save_btn)
        root.addWidget(footer)

    def _show_error(self, message: str):
        self._status_lbl.setText(message)
        self._status_lbl.setStyleSheet(f"color: {COLORS['danger']}; {_LABEL_BASE}")
        self._status_lbl.show()

    def _on_save(self):
        title = self.title_edit.text().strip()
        if not title:
            self._show_error("Title is required.")
            return

        if not wishlist_store.is_configured():
            self._show_error(
                "No Wishlist location configured — set one in Settings → Paths first.")
            return

        cover_url, art_err = self.art_field.resolve_value()
        if art_err:
            self._show_error(art_err)
            return

        release_date = self.release_edit.text().strip()
        notes = self.notes_edit.toPlainText().strip()
        developer = self.developer_edit.text().strip()
        publisher = self.publisher_edit.text().strip()
        genres = [g.strip() for g in self.genres_edit.text().split(",") if g.strip()]

        trailer_url = self.trailer_edit.text().strip()
        trailer_source = "manual" if trailer_url else ""
        trailer_manual_override = bool(trailer_url)
        old = wishlist_store.get_item(self._item_id) if self._item_id else None
        if old and trailer_url and trailer_url == (old.get("trailer_url") or "").strip():
            # unchanged: an automatically found trailer stays automatic
            trailer_source = old.get("trailer_source") or trailer_source
            trailer_manual_override = bool(old.get("trailer_manual_override"))

        plats = self.platforms_btn.selected()
        if self._item_id:
            # fields changed here stop counting as auto-filled; a new title
            # clears what was found for the old one and fetches again
            from wishlist import wishlist_enrich
            extra = wishlist_enrich.fields_after_edit(old or {}, {
                "title": title, "release_date": release_date, "cover_url": cover_url,
                "developer": developer, "publisher": publisher, "genres": genres,
                "trailer_url": trailer_url})
            ok = wishlist_store.update_item(
                self._item_id, title=title, release_date=release_date,
                notes=notes, cover_url=cover_url,
                trailer_url=trailer_url, trailer_source=trailer_source,
                trailer_manual_override=trailer_manual_override,
                developer=developer, publisher=publisher, genres=genres,
                platforms=plats)
            if ok:
                # (after the dialog's own values: a cleared auto field wins
                # over the old value the dialog still had)
                if trailer_url != (old or {}).get("trailer_url", ""):
                    extra["trailer_thumbnail"] = ""     # belonged to the old trailer
                wishlist_store.update_item(self._item_id, extra=extra)
        else:
            new_item = wishlist_store.add_item(
                title=title, release_date=release_date, notes=notes,
                cover_url=cover_url,
                trailer_url=trailer_url, trailer_source=trailer_source,
                trailer_manual_override=trailer_manual_override,
                developer=developer, publisher=publisher, genres=genres,
                platforms=plats)
            ok = new_item is not None
            if ok:
                self._item_id = new_item["id"]

        if not ok:
            self._show_error(
                "Could not save — check that the Wishlist location in "
                "Settings → Paths is still reachable.")
            return

        # art / details / trailer for whatever's still blank, in the background
        try:
            from wishlist import wishlist_enrich
            wishlist_enrich.start([self._item_id])
        except Exception:
            pass
        self.saved.emit(self._item_id)
        self.accept()
