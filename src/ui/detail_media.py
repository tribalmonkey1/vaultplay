"""ui.detail_media — Game Detail page media widgets: hero banner, trailer thumbnail,
media gallery and their async image loaders (split from game_detail.py, code unchanged)."""
from ui.widgets import scope_transparent
import logging
import re
import shutil
import subprocess
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QScrollArea,
    QFrame, QSizePolicy
)
from PyQt6.QtCore import (
    Qt, pyqtSignal, QRunnable, QThreadPool, pyqtSlot, QObject, QPointF,
    QRectF
)
from PyQt6.QtGui import (
    QPixmap, QFont, QColor, QPainter, QLinearGradient, QBrush, QPolygonF,
    QPainterPath, QPen
)
import metadata as meta_mod
import wishlist_store
from ui.style import COLORS
log = logging.getLogger(__name__)

_YOUTUBE_ID_RE = re.compile(
    r"(?:youtube\.com/(?:watch\?v=|embed/|shorts/)|youtu\.be/)([A-Za-z0-9_-]{6,})"
)

# ── Media gallery (Automatic Trailer Detection & Media Gallery) ──────────────
# Spec: Notion → Features → Fully Planned → Automatic Trailer Detection &
# Media Gallery. Replaces the old plain Screenshots grid for real library
# games: one Steam-store-style carousel — a big preview area on top, a
# horizontally scrollable thumbnail strip underneath mixing trailers and
# screenshots, click a thumbnail to swap the preview.
#
# Items come from db.get_media_gallery() (see trailers.build_media_gallery()):
#   {"type": "video"|"image", "url", "thumbnail_url", "source", "label"}
# Clicking a VIDEO item's big preview opens it with xdg-open, exactly like
# TrailerThumbnail does for wishlist items — no in-app playback yet. Wishlist
# mode keeps the single TrailerThumbnail and never shows this widget.

_GALLERY_SOURCE_LABELS = {
    "steam": "Steam", "gog": "GOG", "youtube": "YouTube",
    "manual": "Pinned", "igdb": "IGDB",
}


class ImageSignals(QObject):
    loaded = pyqtSignal(str, str)   # url, local_path


class ImageLoader(QRunnable):
    def __init__(self, url: str):
        super().__init__()
        self.url = url
        self.signals = ImageSignals()

    @pyqtSlot()
    def run(self):
        path = meta_mod.download_art(self.url)
        if path:
            self.signals.loaded.emit(self.url, path)


class _WishlistArtSignals(QObject):
    loaded = pyqtSignal(str)   # local_path


class _WishlistArtLoader(QRunnable):
    """
    Resolves a wishlist item's cover_url the same way wishlist_view.py's
    own _ThumbLoader does — either a wishlist_art/... path (resolved
    against this machine's current wishlist_path, no network) or a plain
    URL (downloaded+cached via metadata.download_art(), same as every
    other art field in the app). Kept as its own small loader here rather
    than importing wishlist_view.py's, matching this codebase's existing
    convention of each file owning its own near-identical loader class.
    """
    def __init__(self, cover_value: str):
        super().__init__()
        self.cover_value = cover_value
        self.signals = _WishlistArtSignals()

    @pyqtSlot()
    def run(self):
        try:
            if wishlist_store.is_local_art_path(self.cover_value):
                resolved = wishlist_store.resolve_cover_path(self.cover_value)
            else:
                resolved = meta_mod.download_art(self.cover_value)
            if resolved:
                self.signals.loaded.emit(resolved)
        except Exception as e:
            log.debug("_WishlistArtLoader failed for %s: %s", self.cover_value, e)


def _youtube_thumbnail_url(url: str) -> str | None:
    """
    Best-effort thumbnail URL for a YouTube link, using the well-known
    predictable img.youtube.com pattern — no API call needed, just a
    regex pull of the video id out of the usual URL shapes. Returns None
    for anything that doesn't look like a YouTube URL (Steam/GOG videos
    aren't YouTube-hosted the same way, and a fully generic video page has
    no thumbnail VaultPlay can derive on its own). This is a stopgap for
    manually-pasted trailer links only — once automatic Steam/GOG/YouTube
    detection exists (see trailers.py, planned), that pipeline will supply
    a real thumbnail URL directly and this heuristic won't be needed for
    those cases.
    """
    if not url:
        return None
    m = _YOUTUBE_ID_RE.search(url)
    if not m:
        return None
    return f"https://img.youtube.com/vi/{m.group(1)}/hqdefault.jpg"


class TrailerThumbnail(QLabel):
    """
    Clickable video thumbnail with a centered play-button overlay —
    mirrors a Steam store page's trailer tile (thumbnail loads, clicking
    opens the video). No in-app playback yet: clicking always opens the
    URL externally via xdg-open, the same thing the wishlist tile's old
    on-cover trailer badge did. This is the one call site that changes
    when in-app playback is eventually built — see the Notion Wishlist /
    Game Detail Redesign pages for that still-open decision.

    Hidden entirely (see set_trailer()) when there's no trailer to show —
    callers don't need to guard visibility themselves.
    """

    WIDTH  = 440
    HEIGHT = 248   # 16:9

    def __init__(self, parent=None):
        super().__init__(parent)
        self._url = ""
        self._pix: QPixmap | None = None
        self.setFixedSize(self.WIDTH, self.HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            f"background: {COLORS['surface2']}; border: 1px solid {COLORS['border']};"
            " border-radius: 8px;")

    def set_trailer(self, url: str):
        """Show/hide and reset for a (possibly blank) trailer URL. Caller
        is responsible for kicking off thumbnail loading separately (see
        game_detail.py's _load_trailer_thumbnail()) once this returns."""
        self._url = (url or "").strip()
        self._pix = None
        self.setVisible(bool(self._url))
        self.update()

    def set_thumbnail_pixmap(self, pix: QPixmap):
        if pix.isNull():
            return
        scaled = pix.scaled(
            self.WIDTH, self.HEIGHT,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation)
        x = max(0, (scaled.width() - self.WIDTH) // 2)
        y = max(0, (scaled.height() - self.HEIGHT) // 2)
        self._pix = scaled.copy(x, y, self.WIDTH, self.HEIGHT)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._pix is not None:
            painter.drawPixmap(0, 0, self._pix)
        else:
            painter.fillRect(self.rect(), QColor(COLORS["surface2"]))
        # Dark scrim so the play glyph reads clearly over any thumbnail.
        painter.fillRect(self.rect(), QColor(0, 0, 0, 90))

        cx, cy = self.width() // 2, self.height() // 2
        r = 30
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(255, 255, 255, 235)))
        painter.drawEllipse(QPointF(cx, cy), r, r)
        tri = QPolygonF([
            QPointF(cx - 10, cy - 15),
            QPointF(cx - 10, cy + 15),
            QPointF(cx + 16, cy),
        ])
        painter.setBrush(QBrush(QColor(COLORS["bg"])))
        painter.drawPolygon(tri)
        painter.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._url:
            _open_video(self._url)
            event.accept()
            return
        super().mousePressEvent(event)


class HeroBanner(QLabel):
    """Fixed-height label that shows a blurred/dark hero image with gradient overlay."""

    HEIGHT = 340

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(self.HEIGHT)
        self._bg_pix = None
        self.setStyleSheet(f"background: {COLORS['surface2']};")

    def set_image(self, local_path: str):
        pix = QPixmap(local_path)
        if not pix.isNull():
            self._bg_pix = pix.scaled(
                self.width() or 1280,
                self.HEIGHT,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation
            )
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        if self._bg_pix:
            # Centre crop
            x = (self._bg_pix.width() - self.width()) // 2
            painter.drawPixmap(0, 0, self._bg_pix, max(0, x), 0, self.width(), self.HEIGHT)
        else:
            painter.fillRect(self.rect(), QColor(COLORS["surface2"]))

        # Gradient overlay bottom → top
        grad = QLinearGradient(0, 0, 0, self.HEIGHT)
        grad.setColorAt(0.0,  QColor(13, 15, 20, 50))
        grad.setColorAt(0.45, QColor(13, 15, 20, 130))
        grad.setColorAt(1.0,  QColor(13, 15, 20, 255))
        painter.fillRect(self.rect(), grad)
        painter.end()


def _open_video(url: str):
    """
    Open a trailer URL externally. Steam trailers are now HLS (.m3u8) / DASH
    (.mpd) streams, which a browser won't play and xdg-open often has no
    handler for — so try a real media player first, then fall back to the
    Steam store page (parsed from the CDN path), then plain xdg-open.
    """
    url = url or ""
    base = url.split("?", 1)[0].lower()
    if base.endswith((".m3u8", ".mpd")):
        for player in ("mpv", "vlc", "celluloid", "haruna", "smplayer", "ffplay"):
            exe = shutil.which(player)
            if not exe:
                continue
            try:
                args = [exe, url]
                if player == "ffplay":
                    args = [exe, "-autoexit", url]
                subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
                return
            except Exception as e:
                log.debug("Player %s failed for %s: %s", player, url, e)
        m = re.search(r"/store_trailers/(\d+)/", url)
        if m:
            url = f"https://store.steampowered.com/app/{m.group(1)}"
    try:
        subprocess.Popen(["xdg-open", url])
    except Exception as e:
        log.warning("Could not open trailer URL %s: %s", url, e)


def _cover_crop(pix: QPixmap, w: int, h: int) -> QPixmap:
    """Scale pix to fill w×h (keeping aspect ratio) and center-crop the overflow."""
    scaled = pix.scaled(
        max(1, w), max(1, h),
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation)
    x = max(0, (scaled.width() - w) // 2)
    y = max(0, (scaled.height() - h) // 2)
    return scaled.copy(x, y, w, h)


def _paint_play_button(p: QPainter, w: int, h: int, radius: int = 34):
    """Dim overlay + white circle + dark triangle, centered on a w×h area —
    same look TrailerThumbnail paints, as a plain helper so the gallery
    preview doesn't need to embed that widget."""
    p.fillRect(0, 0, w, h, QColor(0, 0, 0, 70))
    cx, cy = w / 2, h / 2
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(QColor(255, 255, 255, 235)))
    p.drawEllipse(QPointF(cx, cy), radius, radius)
    p.setBrush(QBrush(QColor(13, 15, 20, 230)))
    t = radius * 0.5
    p.drawPolygon(QPolygonF([
        QPointF(cx - t * 0.45, cy - t),
        QPointF(cx - t * 0.45, cy + t),
        QPointF(cx + t * 0.95, cy),
    ]))


class _GalleryPreview(QWidget):
    """The big preview area. Height follows the width at 16:9 (capped), and
    the image is scaled to FIT inside it with its aspect ratio preserved —
    never stretched or cropped — centered on a dark panel, like Steam's own
    media viewer."""
    clicked = pyqtSignal()
    MAX_HEIGHT = 480
    MIN_HEIGHT = 220

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(self.MAX_HEIGHT)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._pix: QPixmap | None = None
        self._is_video = False
        self._scaled: QPixmap | None = None
        self._scaled_key = None
        self._ring = False   # Controller Support focus ring


    def set_content(self, pix, is_video: bool):
        self._pix = pix
        self._is_video = is_video
        self._scaled_key = None
        self.setCursor(Qt.CursorShape.PointingHandCursor if is_video
                       else Qt.CursorShape.ArrowCursor)
        self.update()

    def resizeEvent(self, event):
        h = max(self.MIN_HEIGHT, min(self.MAX_HEIGHT, int(event.size().width() * 9 / 16)))
        if h != self.height():
            self.setFixedHeight(h)
        super().resizeEvent(event)

    def _image_rect(self):
        """Where the (aspect-preserving) image sits inside the widget."""
        w, h = self.width(), self.height()
        if self._pix is None or self._pix.isNull():
            return QRectF(0, 0, w, h)
        pw, ph = self._pix.width(), self._pix.height()
        scale = min(w / pw, h / ph)
        iw, ih = pw * scale, ph * scale
        return QRectF((w - iw) / 2, (h - ih) / 2, iw, ih)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0, 0, w, h), 10, 10)
        p.setClipPath(clip)
        p.fillRect(self.rect(), QColor(COLORS["surface2"]))

        if self._pix is not None and not self._pix.isNull():
            r = self._image_rect()
            tw, th = max(1, round(r.width())), max(1, round(r.height()))
            key = (self._pix.cacheKey(), tw, th)
            if key != self._scaled_key:
                # Scaling a 1080p screenshot is not free — only redo it when
                # the image or the widget size actually changed.
                self._scaled = self._pix.scaled(
                    tw, th, Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.SmoothTransformation)
                self._scaled_key = key
            p.drawPixmap(round(r.x()), round(r.y()), self._scaled)
        elif not self._is_video:
            p.setPen(QColor(COLORS["text_muted"]))
            p.setFont(QFont("DM Mono", 9))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Loading…")

        if self._is_video:
            _paint_play_button(p, w, h)

        p.setClipping(False)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if self._ring:
            p.setPen(QPen(QColor(COLORS["accent"]), 3))
            p.drawRoundedRect(QRectF(1.5, 1.5, w - 3, h - 3), 10, 10)
        else:
            p.setPen(QPen(QColor(255, 255, 255, 20), 1))
            p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 10, 10)
        p.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._is_video:
            self.clicked.emit()
        super().mousePressEvent(event)


class _GalleryThumb(QWidget):
    """One thumbnail in the strip. Video items get a small corner TRAILER
    badge so they're distinguishable from screenshots at a glance; unselected
    thumbnails are slightly dimmed, the selected one gets an accent border."""
    clicked = pyqtSignal(int)   # index into the gallery's item list
    W, H = 160, 90

    def __init__(self, index: int, is_video: bool, parent=None):
        super().__init__(parent)
        self._index = index
        self._is_video = is_video
        self._pix: QPixmap | None = None
        self._selected = False
        self._focus = False
        self._quiet = False
        self.setFixedSize(self.W, self.H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_image(self, pix: QPixmap):
        self._pix = _cover_crop(pix, self.W, self.H)
        self.update()

    def set_selected(self, selected: bool):
        if self._selected != selected:
            self._selected = selected
            self.update()

    def set_focus(self, on: bool):
        if self._focus != on:
            self._focus = on
            self.update()

    def set_quiet(self, on: bool):
        '''Gallery ring is showing: the selected thumb keeps only a faint outline.'''
        if self._quiet != on:
            self._quiet = on
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0, 0, self.W, self.H), 6, 6)
        p.setClipPath(clip)

        p.fillRect(self.rect(), QColor(COLORS["surface2"]))
        if self._pix is not None:
            p.drawPixmap(0, 0, self._pix)
        if not self._selected:
            p.fillRect(self.rect(), QColor(13, 15, 20, 95))

        if self._is_video:
            p.setFont(QFont("DM Mono", 7, QFont.Weight.DemiBold))
            text = "▶ TRAILER"
            tw = p.fontMetrics().horizontalAdvance(text) + 10
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor(13, 15, 20, 200)))
            p.drawRoundedRect(QRectF(5, 5, tw, 15), 4, 4)
            p.setPen(QColor(255, 255, 255, 235))
            p.drawText(QRectF(5, 5, tw, 15), Qt.AlignmentFlag.AlignCenter, text)

        p.setClipping(False)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if self._selected:
            pw = 4 if self._focus else 2
            if self._quiet and not self._focus:
                pw = 1
                p.setPen(QPen(QColor(255, 255, 255, 45), pw))
            else:
                p.setPen(QPen(QColor(COLORS["accent"]), pw))
            p.drawRoundedRect(QRectF(pw / 2, pw / 2, self.W - pw, self.H - pw), 6, 6)
        else:
            p.setPen(QPen(QColor(255, 255, 255, 20), 1))
            p.drawRoundedRect(QRectF(0.5, 0.5, self.W - 1, self.H - 1), 6, 6)
        p.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._index)
        super().mousePressEvent(event)


class _HorizontalScrollArea(QScrollArea):
    """A QScrollArea whose mouse wheel scrolls HORIZONTALLY — the thumbnail
    strip has no vertical content, so a plain wheel over it should move
    through the strip rather than being swallowed. Falls through to normal
    (page) scrolling when the strip has nothing to scroll."""

    def wheelEvent(self, event):
        bar = self.horizontalScrollBar()
        if bar.maximum() > 0:
            bar.setValue(bar.value() - event.angleDelta().y())
            event.accept()
        else:
            event.ignore()


class _GalleryRing(QWidget):
    '''Single accent ring drawn around the whole gallery (big preview +
    thumbnail strip) while it has controller focus.'''
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(COLORS["accent"]), 3))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5), 12, 12)
        p.end()


class MediaGalleryWidget(QWidget):
    """
    Steam-style media gallery: big preview + scrollable thumbnail strip.
    Self-contained — call set_items() with the gallery list and it handles
    its own async image loading, selection, and click-to-open. Hides itself
    when there's nothing to show.
    """

    # Preview tops out at 480px tall at 16:9 = ~854 wide; the whole widget
    # (preview + thumbnail strip + caption) is capped to that width so the
    # strip scrolls instead of the section stretching across the page with
    # empty bars either side of the image.
    MAX_WIDTH = 854

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMaximumWidth(self.MAX_WIDTH)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._items: list = []
        self._thumbs: list = []
        self._pix_cache: dict = {}      # url -> raw loaded QPixmap
        self._requested: set = set()    # urls with a load already in flight/done
        self._current = -1
        self._inner = False      # controller: stepping through the thumbnails
        self._ctrl_on = False    # controller focus on this widget
        self._pool = QThreadPool.globalInstance()

        root = QVBoxLayout(self)
        root.setContentsMargins(5, 5, 5, 5)   # room for the focus ring
        root.setSpacing(10)

        self.preview = _GalleryPreview()
        self.preview.clicked.connect(self._on_preview_clicked)
        root.addWidget(self.preview)

        self.strip_scroll = _HorizontalScrollArea()
        self.strip_scroll.setWidgetResizable(True)
        self.strip_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.strip_scroll.setFixedHeight(_GalleryThumb.H + 34)
        self.strip_scroll.setMinimumWidth(0)
        self.strip_scroll.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.strip_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.strip_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # Chunky horizontal scrollbar (easy to grab and drag) — the default
        # one was only a few px tall and hard to hit.
        self.strip_scroll.setStyleSheet("""
            QScrollArea { background: transparent; border: none; }
            QScrollBar:horizontal {
                height: 16px; margin: 4px 0 0 0;
                background: rgba(255,255,255,0.06); border-radius: 6px;
            }
            QScrollBar::handle:horizontal {
                min-width: 48px; background: rgba(255,255,255,0.30);
                border-radius: 6px;
            }
            QScrollBar::handle:horizontal:hover { background: rgba(255,255,255,0.50); }
            QScrollBar::handle:horizontal:pressed { background: rgba(255,255,255,0.65); }
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
                width: 0; height: 0; background: none; border: none;
            }
            QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
                background: none;
            }
        """)

        self.strip_body = QWidget()
        scope_transparent(self.strip_body)
        self.strip_layout = QHBoxLayout(self.strip_body)
        self.strip_layout.setContentsMargins(0, 0, 0, 6)
        self.strip_layout.setSpacing(8)
        self.strip_layout.addStretch()
        self.strip_scroll.setWidget(self.strip_body)
        root.addWidget(self.strip_scroll)

        self.caption = QLabel("")
        self.caption.setFont(QFont("DM Mono", 9))
        self.caption.setStyleSheet(
            f"color: {COLORS['text_muted']}; background: transparent;")
        root.addWidget(self.caption)

        self._ring = _GalleryRing(self)
        self.hide()

    # ── Public API ────────────────────────────────────────────────────────

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._ring.setGeometry(self.rect())
        self._ring.raise_()

    def has_items(self) -> bool:
        return bool(self._items)

    # ── Controller Support ────────────────────────────────────────────────

    def controller_step(self, delta: int) -> bool:
        """Select the previous/next gallery item. False at either end."""
        i = self._current + delta
        if not (0 <= i < len(self._items)):
            return False
        self._select(i)
        return True

    def controller_activate(self):
        """A: outside inner mode, step INTO the thumbnails. Inside, a video
        plays; on a screenshot A steps back out (B always does)."""
        if not self._inner:
            self.set_inner(True)
            return
        if (0 <= self._current < len(self._items)
                and self._items[self._current].get("type") == "video"):
            self._on_preview_clicked()
        else:
            self.set_inner(False)

    def is_inner(self) -> bool:
        return self._inner

    def set_inner(self, inner: bool):
        self._inner = bool(inner) and self._ctrl_on and self.has_items()
        self._apply_ring()

    def _apply_ring(self):
        self._ring.setGeometry(self.rect())
        self._ring.setVisible(self._ctrl_on and not self._inner and self.has_items())
        if self._ring.isVisible():
            self._ring.raise_()
        for i, t in enumerate(self._thumbs):
            t.set_focus(self._ctrl_on and self._inner and i == self._current)
            t.set_quiet(self._ctrl_on and not self._inner)

    def set_controller_focused(self, on: bool):
        self._ctrl_on = on
        if not on:
            self._inner = False
        self._apply_ring()

    def clear(self):
        for t in self._thumbs:
            self.strip_layout.removeWidget(t)
            t.deleteLater()
        self._thumbs = []
        self._items = []
        self._pix_cache.clear()
        self._requested.clear()
        self._current = -1
        self._inner = False
        self.preview.set_content(None, False)
        self.caption.setText("")
        self.hide()

    def set_items(self, items: list):
        self.clear()
        valid = [i for i in (items or []) if isinstance(i, dict) and i.get("url")]
        if not valid:
            return
        self._items = valid
        for idx, item in enumerate(valid):
            thumb = _GalleryThumb(idx, item.get("type") == "video")
            thumb.clicked.connect(self._select)
            self._thumbs.append(thumb)
            self.strip_layout.insertWidget(idx, thumb)
            self._request(self._thumb_url(item))
        self.show()
        self._select(0)

    # ── Internals ─────────────────────────────────────────────────────────

    @staticmethod
    def _thumb_url(item: dict):
        """URL to use for an item's thumbnail: its own thumbnail_url, else
        (videos) a YouTube-derived thumbnail when the video URL is a YouTube
        one, else (images) the image itself. None when nothing's available —
        the thumb just keeps its plain placeholder."""
        t = item.get("thumbnail_url")
        if t:
            return t
        if item.get("type") == "video":
            return _youtube_thumbnail_url(item.get("url") or "")
        return item.get("url")

    def _request(self, url):
        if not url or url in self._pix_cache or url in self._requested:
            return
        self._requested.add(url)
        loader = ImageLoader(url)
        loader.signals.loaded.connect(self._on_loaded)
        self._pool.start(loader)

    def _on_loaded(self, url: str, local_path: str):
        pix = QPixmap(local_path)
        if pix.isNull():
            return
        self._pix_cache[url] = pix
        for idx, item in enumerate(self._items):
            if self._thumb_url(item) == url and idx < len(self._thumbs):
                self._thumbs[idx].set_image(pix)
        if 0 <= self._current < len(self._items):
            self._refresh_preview()

    def _select(self, index: int):
        if not (0 <= index < len(self._items)):
            return
        self._current = index
        for i, t in enumerate(self._thumbs):
            t.set_selected(i == index)
        self._apply_ring()
        item = self._items[index]
        if item.get("type") != "video":
            # Full-size image is loaded lazily, only for the one being
            # viewed — the strip itself only ever downloads thumbnails.
            self._request(item.get("url"))
        self._refresh_preview()
        self.strip_scroll.ensureWidgetVisible(self._thumbs[index], 40, 0)

        label = item.get("label") or ("Trailer" if item.get("type") == "video"
                                      else "Screenshot")
        source = _GALLERY_SOURCE_LABELS.get(item.get("source") or "", "")
        text = f"{label}   ·   {source}" if source else label
        if item.get("type") == "video":
            text += "   ·   click to watch"
        self.caption.setText(text)

    def _refresh_preview(self):
        item = self._items[self._current]
        if item.get("type") == "video":
            pix = self._pix_cache.get(self._thumb_url(item))
            self.preview.set_content(pix, True)
        else:
            pix = (self._pix_cache.get(item.get("url"))
                   or self._pix_cache.get(self._thumb_url(item)))
            self.preview.set_content(pix, False)

    def _on_preview_clicked(self):
        if not (0 <= self._current < len(self._items)):
            return
        item = self._items[self._current]
        if item.get("type") != "video":
            return
        _open_video(item["url"])
