"""
ui/controller_icons.py — controller button glyphs.

Looks for your artwork first, falls back to a painted badge so the app
never shows a blank. Drop files in  assets/  named  ctrl_<name>.png  (or
.svg):  ctrl_a  ctrl_b  ctrl_x  ctrl_y  ctrl_lb  ctrl_rb  ctrl_lt  ctrl_rt
ctrl_start  ctrl_back  ctrl_ls  ctrl_rs  ctrl_ls_click  ctrl_rs_click
ctrl_dpad  ctrl_dpad_up  ctrl_dpad_down  ctrl_dpad_left  ctrl_dpad_right.
(assets/controller/<name>.png also works.)
"""
import os
from pathlib import Path

from PyQt6.QtCore import Qt, QRectF, QSize
from PyQt6.QtGui import QPixmap, QIcon, QPainter, QColor, QFont, QPen, QBrush

NAMES = ("a", "b", "x", "y", "lb", "rb", "lt", "rt", "start", "back",
         "ls", "rs", "ls_click", "rs_click", "dpad",
         "dpad_up", "dpad_down", "dpad_left", "dpad_right")

_FACE = {"a": "#5cba47", "b": "#e5483a", "x": "#3b82f6", "y": "#e8c76a"}
_TEXT = {"lb": "LB", "rb": "RB", "lt": "LT", "rt": "RT", "start": "Start",
         "back": "Back", "ls": "L", "rs": "R", "ls_click": "L3", "rs_click": "R3"}
_PILL = {"lb", "rb", "lt", "rt", "start", "back"}

_cache: dict = {}


def _roots():
    here = Path(__file__).resolve().parent
    roots = [here.parent / "assets", here.parent.parent / "assets",
             here / "assets", Path.cwd() / "assets"]
    appdir = os.environ.get("APPDIR", "")
    if appdir:
        roots.insert(0, Path(appdir) / "usr" / "bin" / "assets")
    return roots


def find(name: str):
    for root in _roots():
        for rel in (f"ctrl_{name}", f"controller/{name}", f"controller/ctrl_{name}"):
            for ext in (".png", ".svg"):
                f = root / (rel + ext)
                if f.is_file():
                    return f
    return None


def _painted(name: str, size: int) -> QPixmap:
    w = int(size * (2.3 if name in ("start", "back") else 1.6 if name in _PILL else 1))
    pm = QPixmap(w, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    r = QRectF(1, 1, w - 2, size - 2)
    if name.startswith("dpad"):
        t = size / 3
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#8a8f98"))
        p.drawRoundedRect(QRectF(t, 1, t, size - 2), 2, 2)
        p.drawRoundedRect(QRectF(1, t, size - 2, t), 2, 2)
        arm = {"dpad_up": QRectF(t, 1, t, t), "dpad_down": QRectF(t, size - 1 - t, t, t),
               "dpad_left": QRectF(1, t, t, t), "dpad_right": QRectF(size - 1 - t, t, t, t)}.get(name)
        if arm is not None:
            p.setBrush(QColor("#e8c76a")); p.drawRoundedRect(arm, 2, 2)
    else:
        if name in _FACE:
            p.setBrush(QColor("#1b1d22")); p.setPen(QPen(QColor(_FACE[name]), 2))
            p.drawEllipse(r)
        elif name in _PILL:
            p.setBrush(QColor("#3a3e47")); p.setPen(QPen(QColor("#6b7280"), 1))
            p.drawRoundedRect(r, size / 3, size / 3)
        else:
            p.setBrush(QColor("#2a2d34")); p.setPen(QPen(QColor("#8a8f98"), 2))
            p.drawEllipse(r)
        f = QFont(); f.setPixelSize(max(8, int(size * (0.42 if name in _PILL else 0.5))))
        f.setBold(True); p.setFont(f)
        p.setPen(QColor(_FACE.get(name, "#e5e7eb")))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, _TEXT.get(name, name.upper()))
    p.end()
    return pm


def pixmap(name: str, size: int = 24) -> QPixmap:
    key = (name, size)
    if key in _cache:
        return _cache[key]
    pm = None
    f = find(name)
    if f is not None:
        try:
            pm = QIcon(str(f)).pixmap(QSize(size * 4, size))
            if pm.isNull():
                pm = None
        except Exception:
            pm = None
    if pm is None:
        pm = _painted(name, size)
    _cache[key] = pm
    return pm


def icon(name: str, size: int = 24) -> QIcon:
    return QIcon(pixmap(name, size))
