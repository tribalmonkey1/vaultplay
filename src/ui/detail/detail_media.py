"""ui.detail.detail_media — Game Detail page media widgets: hero banner, the media
gallery (with in-app trailer playback, see ui.detail.video_player) and their async
image loaders (split from game_detail.py)."""
from ui.widgets import scope_transparent
import logging
import re
import weakref
from typing import Optional
import shutil
import subprocess
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QScrollArea,
    QFrame, QSizePolicy, QStackedLayout
)
from PyQt6.QtCore import (
    Qt, pyqtSignal, QRunnable, QThreadPool, pyqtSlot, QObject, QPointF,
    QRectF, QTimer, QEvent
)
from PyQt6.QtGui import (
    QPixmap, QFont, QColor, QPainter, QLinearGradient, QBrush, QPolygonF,
    QPainterPath, QPen
)
from catalog import metadata as meta_mod
from wishlist import wishlist_store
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
# Items come from db.get_media_gallery() (see trailers.build_media_gallery())
# for library games, and from the wishlist item's own "media_gallery" for
# wishlist items — both pages use this same widget:
#   {"type": "video"|"image", "url", "thumbnail_url", "source", "label"}
# Clicking a VIDEO item's big preview plays it IN PLACE of the preview
# (ui.detail.video_player.VideoPlayer, embedded libmpv). If libmpv can't be loaded
# at all, it falls back to the old external open (_open_video).
# Settings: trailer_autoplay (play the selected trailer automatically) and
# trailer_autoplay_muted (only meaningful while autoplay is on).

_GALLERY_SOURCE_LABELS = {
    "steam": "Steam", "gog": "GOG", "youtube": "YouTube",
    "manual": "Pinned", "igdb": "IGDB",
}


class _FrameSignals(QObject):
    ready = pyqtSignal(str, str)    # video url, local still path


class _FrameLoader(QRunnable):
    """trailer_frames.frame_for() off the GUI thread (black-thumbnail fix)."""
    def __init__(self, url: str):
        super().__init__()
        self.url = url
        self.signals = _FrameSignals()

    @pyqtSlot()
    def run(self):
        try:
            from media import trailer_frames
            path = trailer_frames.frame_for(self.url)
        except Exception as e:
            log.debug("frame grab failed for %s: %s", self.url, e)
            path = None
        self.signals.ready.emit(self.url, path or "")


_frame_pool = None


def _frame_thread_pool() -> QThreadPool:
    """One worker: each grab is a whole libmpv instance."""
    global _frame_pool
    if _frame_pool is None:
        _frame_pool = QThreadPool()
        _frame_pool.setMaxThreadCount(1)
    return _frame_pool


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


# ── Game page header: title over the banner ─────────────────────────────────
# The cover, title, developer line and Install/Launch buttons sit ON the
# banner (game_detail.py puts them in a panel inside HeroBanner). Two ways
# to keep white text readable on light banners — Settings → Appearance →
# Game Page Header:
#   "fade"  (A) a dark gradient up from the bottom; where it starts and ends
#           (% of the banner's height, from the top) and how strong it is at
#           each end (0 = untouched banner, 100 = solid page colour) are
#           adjustable. The curve between them keeps the default's shape.
#   "glass" (C) a blurred, tinted panel behind just the cover/title/buttons;
#           the rest of the banner stays untouched.
HEADER_DEFAULTS = {
    "header_overlay_style": "fade",
    "header_fade_start": 15,     # % from the top where the fade begins
    "header_fade_end": 100,      # % from the top where it reaches full strength
    "header_fade_from": 0,       # strength (%) at the start
    "header_fade_to": 100,       # strength (%) at the end
}
# Shape of the default fade (normalised position → share of the strength
# range). With the defaults this is exactly the approved mockup: 0 at 15 %,
# 45 % at 42 %, 88 % at 72 %, solid at the bottom.
_FADE_PROFILE = ((0.0, 0.0), (0.318, 0.45), (0.671, 0.88), (1.0, 1.0))
_PAGE_BG = (13, 15, 20)
_header_cfg = None
_banners = weakref.WeakSet()


def header_config() -> dict:
    """The header style settings (cached; header_config_changed() resets)."""
    global _header_cfg
    if _header_cfg is None:
        cfg = dict(HEADER_DEFAULTS)
        try:
            import db
            style = db.get_setting("header_overlay_style", "fade")
            cfg["header_overlay_style"] = style if style in ("fade", "glass") else "fade"
            for k in ("header_fade_start", "header_fade_end", "header_fade_from", "header_fade_to"):
                try:
                    cfg[k] = max(0, min(100, int(db.get_setting(k, str(HEADER_DEFAULTS[k])))))
                except (TypeError, ValueError):
                    pass
        except Exception:
            pass
        if cfg["header_fade_end"] <= cfg["header_fade_start"]:
            cfg["header_fade_end"] = min(100, cfg["header_fade_start"] + 1)
            cfg["header_fade_start"] = min(cfg["header_fade_start"], cfg["header_fade_end"] - 1)
        _header_cfg = cfg
    return _header_cfg


def header_config_changed():
    """Settings changed: re-read them and repaint every open header."""
    global _header_cfg
    _header_cfg = None
    for b in list(_banners):
        try:
            b.apply_header_style()
        except RuntimeError:       # widget already deleted
            pass


def fade_gradient(height: float, cfg: dict, top: float = 0.0) -> QLinearGradient:
    """Option A's gradient for a banner `height` px tall (starting at y=top).
    Above the start it holds the start strength; below the end, the end
    strength (pad spread)."""
    y0 = top + height * cfg["header_fade_start"] / 100.0
    y1 = top + height * cfg["header_fade_end"] / 100.0
    if y1 - y0 < 1:
        y1 = y0 + 1
    a0, a1 = cfg["header_fade_from"] / 100.0, cfg["header_fade_to"] / 100.0
    grad = QLinearGradient(0, y0, 0, y1)
    for pos, share in _FADE_PROFILE:
        alpha = max(0.0, min(1.0, a0 + (a1 - a0) * share))
        grad.setColorAt(pos, QColor(*_PAGE_BG, int(round(alpha * 255))))
    return grad


def join_gradient(height: float, top: float = 0.0, depth: float = 70.0) -> QLinearGradient:
    """Option C's only shading: the banner's bottom edge melts into the page."""
    grad = QLinearGradient(0, top + height - depth, 0, top + height)
    grad.setColorAt(0.0, QColor(*_PAGE_BG, 0))
    grad.setColorAt(1.0, QColor(*_PAGE_BG, 255))
    return grad


def blurred(pix: QPixmap, factor: int = 16) -> QPixmap:
    """Cheap, good-looking blur: shrink a lot, scale back up smoothly (twice)."""
    if pix is None or pix.isNull():
        return QPixmap()
    w, h = pix.width(), pix.height()
    small = pix.scaled(max(1, w // factor), max(1, h // factor),
                       Qt.AspectRatioMode.IgnoreAspectRatio,
                       Qt.TransformationMode.SmoothTransformation)
    mid = small.scaled(max(1, w // 4), max(1, h // 4),
                       Qt.AspectRatioMode.IgnoreAspectRatio,
                       Qt.TransformationMode.SmoothTransformation)
    return mid.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio,
                      Qt.TransformationMode.SmoothTransformation)


def paint_glass_panel(p: QPainter, rect: QRectF, blur_src: Optional[QPixmap],
                      src_offset: QPointF = QPointF(0, 0)):
    """Option C's panel: the (pre-blurred) banner behind `rect`, tinted dark,
    rounded, with a hairline border. blur_src is drawn so that its point
    src_offset lines up with the painter's origin."""
    path = QPainterPath()
    path.addRoundedRect(rect, 14, 14)
    p.save()
    p.setClipPath(path)
    if blur_src is not None and not blur_src.isNull():
        p.drawPixmap(rect, blur_src, rect.translated(src_offset))
    p.fillRect(rect, QColor(*_PAGE_BG, 190))   # ~75 %: subtitle stays ≥4.5:1 on white art
    p.restore()
    p.setPen(QPen(QColor(255, 255, 255, 26), 1))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)


class HeroBanner(QLabel):
    """The page header: the game's banner art, shaded per the header style
    setting, with the overlay panel (cover/title/buttons — see
    set_overlay_panel()) laid over its bottom-left."""

    BASE_HEIGHT = 360          # at Interface Scale → Game Page → Title Card 100%
    PANEL_MARGIN = 40          # panel inset from the banner's left/bottom edge

    @property
    def HEIGHT(self) -> int:
        from ui import scaling
        return round(self.BASE_HEIGHT * scaling.factor("scale_detail_header"))

    def apply_scale(self):
        """Title Card scale changed: the banner grows with the panel on it."""
        self.setFixedHeight(self.HEIGHT)
        self._rescale()
        self._blur_key = None
        if self._panel is not None:
            self.fit_panel()
            QTimer.singleShot(0, self.fit_panel)     # once the new fonts are laid out
        self.update()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(self.HEIGHT)
        from ui import scaling
        scaling.on_change("scale_detail_header", self.apply_scale)
        self._bg_pix = None          # banner, scaled to this widget (gd_load resets it)
        self._src_pix = None         # unscaled original, for rescaling on resize
        self._blur_pix = None
        self._blur_key = None
        self._panel: Optional[QWidget] = None
        # paintEvent draws everything; no unscoped stylesheet here — it
        # would cascade a background onto the overlay panel's children.
        scope_transparent(self)
        _banners.add(self)

    def set_overlay_panel(self, panel: QWidget):
        """Lay `panel` over the banner's bottom-left. Its contents margins
        are managed here (padding only in glass mode)."""
        self._panel = panel
        lay = QVBoxLayout(self)
        lay.setContentsMargins(self.PANEL_MARGIN - 8, 0, self.PANEL_MARGIN, 24)
        lay.addStretch(1)
        lay.addWidget(panel, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom)
        # word-wrapped labels report a narrow size hint, which would wrap
        # the title early — size the panel to its content (fit_panel) on
        # every text/visibility change inside it
        self._fit_pending = False
        for w in [panel] + panel.findChildren(QWidget):
            w.installEventFilter(self)
        self.apply_header_style()

    @staticmethod
    def _natural_width(w: QWidget) -> int:
        if isinstance(w, QLabel) and w.wordWrap() and w.text():
            return w.fontMetrics().horizontalAdvance(w.text()) + 8
        lay = w.layout()
        if lay is None:
            # a fixed-size widget (the cover) is as wide as it's fixed to
            return max(w.sizeHint().width(), w.minimumWidth())
        m = lay.contentsMargins()
        widths = []
        for i in range(lay.count()):
            cw = lay.itemAt(i).widget()
            if cw is not None and not cw.isHidden():
                widths.append(HeroBanner._natural_width(cw))
        if not widths:
            return w.sizeHint().width()
        sp = max(0, lay.spacing())
        inner = (sum(widths) + sp * (len(widths) - 1)) if isinstance(lay, QHBoxLayout) \
            else max(widths)
        return inner + m.left() + m.right()

    def fit_panel(self):
        self._fit_pending = False
        if self._panel is None:
            return
        avail = max(200, self.width() - 2 * self.PANEL_MARGIN)
        self._panel.setFixedWidth(min(avail, self._natural_width(self._panel)))
        self.update()

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Type.LayoutRequest, QEvent.Type.Show,
                            QEvent.Type.Hide) and not self._fit_pending:
            self._fit_pending = True
            QTimer.singleShot(0, self.fit_panel)
        return False

    def apply_header_style(self):
        if self._panel is not None and self._panel.layout() is not None:
            glass = header_config()["header_overlay_style"] == "glass"
            self._panel.layout().setContentsMargins(*((18, 18, 24, 18) if glass else (8, 0, 0, 0)))
            self.fit_panel()
        self.update()

    def set_image(self, local_path: str):
        pix = QPixmap(local_path)
        if not pix.isNull():
            self._src_pix = pix
            self._rescale()
            self.update()

    def _rescale(self):
        if self._src_pix is None:
            return
        self._bg_pix = self._src_pix.scaled(
            self.width() or 1280,
            self.HEIGHT,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._bg_pix is not None and self._src_pix is not None \
                and self._bg_pix.width() < self.width():
            self._rescale()
        if self._panel is not None:
            self.fit_panel()

    def _banner_crop_x(self) -> int:
        return max(0, (self._bg_pix.width() - self.width()) // 2) if self._bg_pix else 0

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._bg_pix:
            # Centre crop
            x = self._banner_crop_x()
            painter.drawPixmap(0, 0, self._bg_pix, x, 0, self.width(), self.HEIGHT)
        else:
            painter.fillRect(self.rect(), QColor(COLORS["surface2"]))

        cfg = header_config()
        if cfg["header_overlay_style"] == "glass":
            painter.fillRect(self.rect(), join_gradient(self.HEIGHT))
            if self._panel is not None and self._panel.isVisible():
                key = (id(self._bg_pix), self._bg_pix.cacheKey() if self._bg_pix else 0)
                if key != self._blur_key:
                    self._blur_key = key
                    self._blur_pix = blurred(self._bg_pix) if self._bg_pix else None
                paint_glass_panel(painter, QRectF(self._panel.geometry()),
                                  self._blur_pix, QPointF(self._banner_crop_x(), 0))
        else:
            painter.fillRect(self.rect(), fade_gradient(self.HEIGHT, cfg))
        painter.end()


def _open_video(url: str):
    """
    Open a trailer URL externally — the fallback when in-app playback isn't
    available (no libmpv), and the player error state's "Open in external
    player" button. Steam trailers are now HLS (.m3u8) / DASH (.mpd)
    streams, which a browser won't play and xdg-open often has no handler
    for — so try a real media player first, then fall back to the Steam
    store page (parsed from the CDN path), then plain xdg-open.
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
    drawn over a video item in the gallery preview."""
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
    BASE_MAX_HEIGHT = 480
    MIN_HEIGHT = 140

    @property
    def MAX_HEIGHT(self) -> int:
        return round(self.BASE_MAX_HEIGHT * _media_k())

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


def scaled_caption_font():
    from ui import scaling
    return scaling.scaled_font(QFont("DM Mono", 9), "scale_detail_media")


def _media_k() -> float:
    """Interface Scale → Game Page → Media Carousel."""
    from ui import scaling
    return scaling.factor("scale_detail_media")


class _GalleryThumb(QWidget):
    """One thumbnail in the strip. Video items get a small corner TRAILER
    badge so they're distinguishable from screenshots at a glance; unselected
    thumbnails are slightly dimmed, the selected one gets an accent border."""
    clicked = pyqtSignal(int)   # index into the gallery's item list
    BASE_W, BASE_H = 160, 90

    def __init__(self, index: int, is_video: bool, parent=None):
        super().__init__(parent)
        k = _media_k()
        self.W, self.H = round(self.BASE_W * k), round(self.BASE_H * k)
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
    BASE_MAX_WIDTH = 854

    @property
    def MAX_WIDTH(self) -> int:
        return round(self.BASE_MAX_WIDTH * _media_k())

    def apply_scale(self):
        """Media Carousel scale changed: viewer cap, thumbnails, strip."""
        self.setMaximumWidth(self.MAX_WIDTH)
        th = round(_GalleryThumb.BASE_H * _media_k())
        self.strip_scroll.setFixedHeight(th + 34)
        self.caption.setFont(scaled_caption_font())
        pw = self.preview.width()
        self.preview.setFixedHeight(max(self.preview.MIN_HEIGHT,
                                        min(self.preview.MAX_HEIGHT, int(pw * 9 / 16))))
        k = _media_k()
        for t in self._thumbs:                 # thumbnails at the new size
            t.W, t.H = round(t.BASE_W * k), round(t.BASE_H * k)
            t.setFixedSize(t.W, t.H)
        if self._items:
            self._refresh_all_images()
        self.updateGeometry()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMaximumWidth(self.MAX_WIDTH)
        from ui import scaling
        scaling.on_change("scale_detail_media", self.apply_scale)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._items: list = []
        self._thumbs: list = []
        self._pix_cache: dict = {}      # url -> raw loaded QPixmap
        self._requested: set = set()    # urls with a load already in flight/done
        # Black-thumbnail fix: video url -> still grabbed from the video
        # itself (trailer_frames), and the thumbnail urls found to be black.
        self._frame_pix: dict = {}
        self._frames_requested: set = set()
        self._dark_thumbs: set = set()
        self._current = -1
        self._inner = False      # controller: stepping through the thumbnails
        self._ctrl_on = False    # controller focus on this widget
        self._pool = QThreadPool.globalInstance()

        root = QVBoxLayout(self)
        root.setContentsMargins(5, 5, 5, 5)   # room for the focus ring
        root.setSpacing(10)

        # The big preview and the in-app player share one slot: the player
        # replaces the preview while a trailer plays (Steam-style), and the
        # preview comes back when it's closed or another item is picked.
        self.preview = _GalleryPreview()
        self.preview.clicked.connect(self._on_preview_clicked)
        self._stage = QWidget()
        scope_transparent(self._stage)
        self._stage_lay = QStackedLayout(self._stage)
        self._stage_lay.setContentsMargins(0, 0, 0, 0)
        self._stage_lay.addWidget(self.preview)
        self._player_holder = QWidget()      # VideoPlayer's home (fullscreen returns here)
        scope_transparent(self._player_holder)
        _ph = QVBoxLayout(self._player_holder)
        _ph.setContentsMargins(0, 0, 0, 0)
        self._stage_lay.addWidget(self._player_holder)
        self.player = None                   # ui.detail.video_player.VideoPlayer, created on first play
        self._playing_index = -1
        root.addWidget(self._stage)

        self.strip_scroll = _HorizontalScrollArea()
        self.strip_scroll.setWidgetResizable(True)
        self.strip_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.strip_scroll.setFixedHeight(round(_GalleryThumb.BASE_H * _media_k()) + 34)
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
        self.caption.setFont(scaled_caption_font())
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
        plays (A again pauses/resumes it); on a screenshot A steps back out
        (B stops a playing video first, then steps out)."""
        if not self._inner:
            self.set_inner(True)
            return
        if (0 <= self._current < len(self._items)
                and self._items[self._current].get("type") == "video"):
            if self.is_playing_video() and self._playing_index == self._current:
                self.player.toggle_pause()
            else:
                self._play_current(muted=False)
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
        self._stop_player()
        for t in self._thumbs:
            self.strip_layout.removeWidget(t)
            t.deleteLater()
        self._thumbs = []
        self._items = []
        self._pix_cache.clear()
        self._requested.clear()
        self._frame_pix.clear()
        self._dark_thumbs.clear()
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
            if item.get("type") == "video" and not self._thumb_url(item):
                self._request_frame(item.get("url"))     # no still at all
            self._request(self._thumb_url(item))
        self.show()
        self._select(0)

    # ── In-app playback ───────────────────────────────────────────────────

    def is_playing_video(self) -> bool:
        return self.player is not None and self.player.is_active()

    def stop_video(self) -> bool:
        """Stop a playing trailer (B on a controller). True if one was."""
        if self.is_playing_video():
            self._stop_player()
            return True
        return False

    def pause_video(self):
        if self.player is not None:
            self.player.pause()

    def _ensure_player(self):
        if self.player is not None:
            return self.player
        from ui.detail.video_player import VideoPlayer
        if not VideoPlayer.backend_available():
            return None
        self.player = VideoPlayer(self._player_holder)
        self._player_holder.layout().addWidget(self.player)
        self.player.closed.connect(self._on_player_closed)
        self.player.open_external_requested.connect(self._on_open_external)
        return self.player

    def _play_current(self, muted: bool = False):
        if not (0 <= self._current < len(self._items)):
            return
        item = self._items[self._current]
        if item.get("type") != "video":
            return
        player = self._ensure_player()
        if player is None:
            _open_video(item["url"])        # no libmpv: the old external open
            return
        player.set_poster(self._video_pix(item))
        self._playing_index = self._current
        self._stage_lay.setCurrentWidget(self._player_holder)
        player.play(item["url"], muted=muted)
        self._update_caption()

    def _stop_player(self):
        if self.player is not None and self.player.is_active():
            self.player.stop()                # emits closed → _on_player_closed
        self._playing_index = -1
        self._stage_lay.setCurrentWidget(self.preview)

    def _on_player_closed(self):
        self._playing_index = -1
        self._stage_lay.setCurrentWidget(self.preview)
        self._update_caption()

    def _on_open_external(self, url: str):
        self._stop_player()
        _open_video(url)

    @staticmethod
    def _autoplay_settings() -> tuple:
        """(autoplay, muted). Muted only applies while autoplay is on."""
        try:
            import db
            auto = db.get_setting("trailer_autoplay", "false") == "true"
            muted = db.get_setting("trailer_autoplay_muted", "true") == "true"
        except Exception:
            return False, True
        return auto, (auto and muted)

    def _maybe_autoplay(self, index: int):
        if index != self._current or self.is_playing_video():
            return
        if not (0 <= index < len(self._items)) or self._items[index].get("type") != "video":
            return
        auto, muted = self._autoplay_settings()
        if auto and self.isVisible():
            self._play_current(muted=muted)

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
        if any(i.get("type") == "video" and self._thumb_url(i) == url for i in self._items):
            from media import trailer_frames
            if trailer_frames.is_dark(pix):
                # Steam's thumbnail is often the trailer's black first frame
                self._dark_thumbs.add(url)
                for item in self._items:
                    if item.get("type") == "video" and self._thumb_url(item) == url:
                        self._request_frame(item.get("url"))
        self._refresh_all_images()

    def _refresh_all_images(self):
        for idx, item in enumerate(self._items):
            if idx >= len(self._thumbs):
                break
            pix = (self._video_pix(item) if item.get("type") == "video"
                   else self._pix_cache.get(self._thumb_url(item)))
            if pix is not None:
                self._thumbs[idx].set_image(pix)
        if 0 <= self._current < len(self._items):
            self._refresh_preview()

    def _video_pix(self, item: dict):
        """Still for a video item: a frame grabbed from the video if its own
        thumbnail is black (or missing), else that thumbnail; while a grab is
        running (or if it fails), the gallery's first screenshot — anything
        but a black tile."""
        url = item.get("url")
        frame = self._frame_pix.get(url)
        if frame is not None:
            return frame
        t = self._thumb_url(item)
        pix = self._pix_cache.get(t) if t else None
        if pix is not None and t not in self._dark_thumbs:
            return pix
        for other in self._items:
            if other.get("type") == "image":
                shot = self._pix_cache.get(self._thumb_url(other))
                if shot is not None:
                    return shot
        return pix

    def _request_frame(self, video_url):
        from media import ytdlp_support
        if (not video_url or video_url in self._frames_requested
                or ytdlp_support.is_resolvable(video_url)):    # YouTube: has real thumbs
            return
        self._frames_requested.add(video_url)
        loader = _FrameLoader(video_url)
        loader.signals.ready.connect(self._on_frame_ready)
        _frame_thread_pool().start(loader)

    def _on_frame_ready(self, video_url: str, path: str):
        self._frames_requested.discard(video_url)
        if not path or not any(i.get("url") == video_url for i in self._items):
            return
        pix = QPixmap(path)
        if pix.isNull():
            return
        from media import trailer_frames
        if trailer_frames.is_dark(pix):
            return                      # the whole video is dark: keep the screenshot
        self._frame_pix[video_url] = pix
        self._refresh_all_images()
        if self.player is not None and self._playing_index >= 0 and \
                self._items[self._playing_index].get("url") == video_url:
            self.player.set_poster(pix)

    def _select(self, index: int):
        if not (0 <= index < len(self._items)):
            return
        if index != self._playing_index:
            self._stop_player()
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
        self._update_caption()
        if item.get("type") == "video":
            # deferred: set_items() selects before the page is shown
            QTimer.singleShot(0, lambda i=index: self._maybe_autoplay(i))

    def _update_caption(self):
        if not (0 <= self._current < len(self._items)):
            self.caption.setText("")
            return
        item = self._items[self._current]
        label = item.get("label") or ("Trailer" if item.get("type") == "video"
                                      else "Screenshot")
        source = _GALLERY_SOURCE_LABELS.get(item.get("source") or "", "")
        text = f"{label}   ·   {source}" if source else label
        if item.get("type") == "video" and self._playing_index != self._current:
            text += "   ·   click to watch"
        self.caption.setText(text)

    def _refresh_preview(self):
        item = self._items[self._current]
        if item.get("type") == "video":
            self.preview.set_content(self._video_pix(item), True)
        else:
            pix = (self._pix_cache.get(item.get("url"))
                   or self._pix_cache.get(self._thumb_url(item)))
            self.preview.set_content(pix, False)

    def _on_preview_clicked(self):
        self._play_current(muted=False)
