"""
ui/catalog/art_field.py — pieces shared by the art-picking dialogs.

  * ThumbLoader   — background download+cache of a remote image via
                    metadata.download_art() (used by Edit Metadata, the
                    Wishlist dialog, and the cover-art / trailer pickers).
  * field_row()   — fixed-width muted label + field, for form rows.
  * ArtFieldBase  — thumbnail + URL/Upload toggle + "Browse SteamGridDB…".
                    Edit Metadata's _ArtField and the Wishlist dialog's
                    _WishlistArtField subclass it and only supply where an
                    upload is stored (resolve_value) and how a stored local
                    value maps to a file on disk (_resolve_local).

Each of these used to be copied into every dialog that needed it.
"""
import logging
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QObject, QRunnable, Qt, QThreadPool, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QFont, QPixmap
from PyQt6.QtWidgets import (
    QButtonGroup, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QRadioButton, QVBoxLayout, QWidget,
)

from catalog import metadata as meta_mod
from ui.style import COLORS
from ui.widgets import scope_transparent

log = logging.getLogger(__name__)

LABEL_BASE = "background: transparent; border: none;"
IMAGE_FILTER = "Images (*.png *.jpg *.jpeg *.webp *.gif *.bmp)"
THUMB_W, THUMB_H = 120, 68


# ── Async thumbnail loader ───────────────────────────────────────────────────

class ThumbSignals(QObject):
    loaded = pyqtSignal(str)            # local_path
    loaded_for = pyqtSignal(str, str)   # url, local_path


class ThumbLoader(QRunnable):
    """Download (or fetch from cache) one remote image off the UI thread.
    Connect to signals.loaded(local_path), or signals.loaded_for(url,
    local_path) when one receiver handles several images."""

    def __init__(self, url: str, *, search_art=False, cancelled=None):
        super().__init__()
        self.url = url
        self.search_art = search_art
        self.cancelled = cancelled
        self.signals = ThumbSignals()
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self):
        try:
            if self.cancelled and self.cancelled():
                return
            path = (meta_mod.download_art(self.url, search_art=True) if self.search_art
                    else meta_mod.download_art(self.url))
            if path:
                self.signals.loaded.emit(path)
                self.signals.loaded_for.emit(self.url, path)
        except Exception as e:
            log.debug("ThumbLoader failed for %s: %s", self.url, e)


def crop_to(pix: QPixmap, w: int, h: int) -> QPixmap:
    """Scale to cover w×h, then centre-crop to exactly w×h."""
    scaled = pix.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        Qt.TransformationMode.SmoothTransformation)
    x = max(0, (scaled.width() - w) // 2)
    y = max(0, (scaled.height() - h) // 2)
    return scaled.copy(x, y, w, h)


def is_local_file(path_or_url: str) -> bool:
    """True if this is an existing absolute file path rather than a URL."""
    if not path_or_url:
        return False
    try:
        p = Path(path_or_url)
        return p.is_absolute() and p.is_file()
    except OSError:
        return False


# ── Form row ─────────────────────────────────────────────────────────────────

def field_row(label: str, widget: QWidget) -> QWidget:
    """Labeled row: fixed-width muted label + the field."""
    row = QWidget()
    scope_transparent(row)
    lay = QHBoxLayout(row)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(10)
    lbl = QLabel(label)
    lbl.setFont(QFont("DM Sans", 10))
    lbl.setFixedWidth(100)
    lbl.setStyleSheet(f"color: {COLORS['text_muted']}; {LABEL_BASE}")
    lay.addWidget(lbl)
    lay.addWidget(widget, 1)
    return row


# ── Art field ────────────────────────────────────────────────────────────────

class ArtFieldBase(QWidget):
    """
    One art slot: thumbnail preview + URL/Upload mode toggle + a
    "Browse SteamGridDB…" button that opens CoverArtPickerDialog.

    Subclasses implement:
      _resolve_local(value) -> str | None
          A stored/initial value that refers to a local file: return its
          absolute path ('' if it should be local but can't be found right
          now). Return None for a remote URL (loaded in the background).
      resolve_value()
          What to store on Save.
    """

    def __init__(self, kind: str, initial_value: str, context_provider=None,
                 sgdb_key: str = "", header: str = "", margins=(0, 0, 0, 0),
                 parent=None):
        super().__init__(parent)
        self._kind = kind
        self._initial_value = initial_value or ""
        self._new_upload_path: Optional[str] = None
        # Zero-arg callable -> {"sgdb_id", "steam_app_id", "title"}, read at
        # browse time so the picker sees unsaved edits to those fields.
        self._context_provider = context_provider or (lambda: {})
        self._sgdb_key = sgdb_key

        outer = QVBoxLayout(self)
        outer.setContentsMargins(*margins)
        outer.setSpacing(6)

        if header:
            hdr = QLabel(header.upper())
            hdr.setFont(QFont("DM Mono", 8))
            hdr.setStyleSheet(
                f"color: {COLORS['text_muted']}; letter-spacing: 1.5px; {LABEL_BASE}")
            outer.addWidget(hdr)

        row = QHBoxLayout()
        row.setSpacing(10)

        self.thumb = QLabel()
        self.thumb.setFixedSize(THUMB_W, THUMB_H)
        self.thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb.setStyleSheet(
            f"background: {COLORS['surface3']}; border: 1px solid {COLORS['border']};"
            " border-radius: 6px;")
        row.addWidget(self.thumb)

        controls = QVBoxLayout()
        controls.setSpacing(4)

        mode_row = QHBoxLayout()
        mode_row.setContentsMargins(0, 0, 0, 0)
        mode_row.setSpacing(12)
        self._group = QButtonGroup(self)
        self.url_radio = QRadioButton("URL")
        self.upload_radio = QRadioButton("Upload")
        self._group.addButton(self.url_radio, 0)
        self._group.addButton(self.upload_radio, 1)
        self.url_radio.toggled.connect(self._on_mode_toggled)
        mode_row.addWidget(self.url_radio)
        mode_row.addWidget(self.upload_radio)
        mode_row.addStretch()
        controls.addLayout(mode_row)

        self.url_edit = QLineEdit()
        self.url_edit.setFont(QFont("DM Mono", 9))
        self.url_edit.setPlaceholderText("https://…")
        self.url_edit.setStyleSheet(f"color: {COLORS['accent2']};")
        self.url_edit.editingFinished.connect(self._on_url_edited)
        controls.addWidget(self.url_edit)

        upload_row = QHBoxLayout()
        upload_row.setContentsMargins(0, 0, 0, 0)
        upload_row.setSpacing(8)
        self.upload_btn = QPushButton("Browse…")
        self.upload_btn.clicked.connect(self._on_browse)
        upload_row.addWidget(self.upload_btn)
        self.upload_status = QLabel("")
        self.upload_status.setFont(QFont("DM Sans", 9))
        self.upload_status.setStyleSheet(f"color: {COLORS['text_muted']}; {LABEL_BASE}")
        upload_row.addWidget(self.upload_status, 1)
        controls.addLayout(upload_row)

        self.sgdb_btn = QPushButton("Browse SteamGridDB…")
        self.sgdb_btn.clicked.connect(self._on_browse_sgdb)
        controls.addWidget(self.sgdb_btn)

        row.addLayout(controls, 1)
        outer.addLayout(row)

        # ── Initial state ────────────────────────────────────────────────────
        if self._resolve_local(self._initial_value) is not None:
            self.upload_radio.setChecked(True)
            self.upload_status.setText(Path(self._initial_value).name)
        else:
            self.url_radio.setChecked(True)
            self.url_edit.setText(self._initial_value)
        self._on_mode_toggled()

        if self._initial_value:
            self._load_thumb(self._initial_value)

    # ── hooks ────────────────────────────────────────────────────────────────
    def _resolve_local(self, value: str) -> Optional[str]:
        return value if is_local_file(value) else None

    def resolve_value(self):
        raise NotImplementedError

    # ── behaviour ────────────────────────────────────────────────────────────
    def _on_mode_toggled(self):
        is_url = self.url_radio.isChecked()
        self.url_edit.setVisible(is_url)
        self.upload_btn.setVisible(not is_url)
        self.upload_status.setVisible(not is_url)

    def _on_url_edited(self):
        text = self.url_edit.text().strip()
        if text:
            self._load_thumb(text)

    def _on_browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, f"Select {self._kind.title()} Image", str(Path.home()), IMAGE_FILTER)
        if not path:
            return
        self._new_upload_path = path
        self.upload_status.setText(Path(path).name)
        self._load_thumb(path)

    def _on_browse_sgdb(self):
        if not self._sgdb_key:
            QMessageBox.information(
                self, "SteamGridDB",
                "No SteamGridDB API key configured.\n"
                "Add one in Settings → API Keys, then try again.")
            return
        from ui.catalog.cover_art_picker_dialog import CoverArtPickerDialog
        dlg = CoverArtPickerDialog(
            kind=self._kind, context_provider=self._context_provider,
            sgdb_key=self._sgdb_key, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            url = dlg.selected_url()
            if url:
                self.url_radio.setChecked(True)
                self.url_edit.setText(url)
                self._load_thumb(url)

    def _load_thumb(self, value: str):
        """value may be a URL, a stored local value, or a freshly picked
        absolute path (an upload not yet saved)."""
        local = value if is_local_file(value) else self._resolve_local(value)
        if local is not None:
            if local:
                self._on_thumb_loaded(local)
            return
        loader = ThumbLoader(value)
        loader.signals.loaded.connect(self._on_thumb_loaded)
        QThreadPool.globalInstance().start(loader)

    def _on_thumb_loaded(self, local_path: str):
        pix = QPixmap(local_path)
        if not pix.isNull():
            self._set_thumb_pixmap(pix)

    def _set_thumb_pixmap(self, pix: QPixmap):
        self.thumb.setPixmap(crop_to(pix, THUMB_W, THUMB_H))
