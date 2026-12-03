"""
tile_paint.py — the one way a cover tile is drawn (library, wishlist, wishlist
restore), so they all look alike: a single rounded shape clips the cover art
and the footer strip under it, and the outline is drawn last on top, so art,
footer and border always line up.

    p = QPainter(widget)
    paint_tile_body(p, widget.rect(), cover_h, pixmap_or_None, placeholder_text)
    ... draw the footer's own content (title etc.) ...
    paint_tile_border(p, widget.rect(), selected=..., focused=..., hover=...)
"""
from PyQt6.QtCore import Qt, QRectF
from PyQt6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen

from ui.style import COLORS

TILE_RADIUS = 10
TILE_PAD = 10                     # footer text inset left/right
_PLACEHOLDER_FONT = QFont("DM Sans", 11, QFont.Weight.DemiBold)


def paint_tile_body(p: QPainter, rect, cover_h: int, cover_pix=None,
                    placeholder: str = "", focused: bool = False) -> QRectF:
    """Cover (art, or a placeholder naming the game) + footer background,
    clipped to the rounded tile. Leaves the clip on; returns the footer rect."""
    r = QRectF(rect)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    shape = QPainterPath()
    shape.addRoundedRect(r, TILE_RADIUS, TILE_RADIUS)
    p.setClipPath(shape)
    w = r.width()
    if cover_pix is not None and not cover_pix.isNull():
        p.drawPixmap(0, 0, cover_pix)
    else:
        grad = QLinearGradient(0, 0, 0, cover_h)
        grad.setColorAt(0.0, QColor(COLORS["surface3"]))
        grad.setColorAt(1.0, QColor(COLORS["surface2"]))
        p.fillRect(QRectF(0, 0, w, cover_h), grad)
        if placeholder:
            p.setFont(_PLACEHOLDER_FONT)
            p.setPen(QColor(COLORS["text_muted"]))
            p.drawText(QRectF(14, 14, w - 28, cover_h - 28),
                       int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap),
                       placeholder)
    footer = QRectF(0, cover_h, w, r.height() - cover_h)
    p.fillRect(footer, QColor(COLORS["surface"]))
    if focused:
        p.fillRect(footer, QColor(232, 199, 106, 26))
    p.fillRect(QRectF(0, cover_h, w, 1), QColor(255, 255, 255, 14))   # hairline
    return footer


def paint_tile_border(p: QPainter, rect, selected: bool = False,
                      focused: bool = False, hover: bool = False):
    """The outline, on top of everything, following the same rounded shape."""
    p.setClipping(False)
    if selected or focused:
        pen = QPen(QColor(COLORS["accent"]), 2)
    elif hover:
        pen = QPen(QColor(255, 255, 255, 60), 1)
    else:
        pen = QPen(QColor(255, 255, 255, 22), 1)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    half = pen.widthF() / 2
    p.drawRoundedRect(QRectF(rect).adjusted(half, half, -half, -half),
                      TILE_RADIUS - half, TILE_RADIUS - half)


def crop_cover(pix, w: int, h: int):
    """Scale-to-fill and centre-crop a cover to exactly w×h."""
    s = pix.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                   Qt.TransformationMode.SmoothTransformation)
    return s.copy(max(0, (s.width() - w) // 2), max(0, (s.height() - h) // 2), w, h)
