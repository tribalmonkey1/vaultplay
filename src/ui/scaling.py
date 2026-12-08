"""
ui/scaling.py — Interface scaling (Settings → Appearance → Interface Scale).

Two layers:

* MASTER — ui_scale (%), applied through Qt's own QT_SCALE_FACTOR before
  the QApplication exists (see main.py), so it scales literally everything
  — text, spacing, icons, tiles. Takes effect on the next start.

* PER AREA — sidebar, header, settings, notifications: text (and the
  fixed sizes that hold it — row heights, icon buttons, the sidebar's and
  settings menu's widths) scaled live on top of the master. A widget joins
  an area by being inside a widget marked with mark_area(w, "sidebar").
  Nothing else in those areas had to change: one app-wide event filter
  scales each widget's own font (the point size its code set) the moment
  it's first polished — so rows built later (sidebar categories, new
  notifications, settings rows) are covered too — and re-applies when a
  slider moves.

* TILES — the tile title, the badges on the cover (NEW HIT, installed...),
  the green tracker version strip and the wishlist tile's bottom line are
  read by the tile classes themselves through factor().

Every value is stored as a whole percentage in the settings DB (per PC).
"""
from __future__ import annotations

import logging
from typing import Optional

from PyQt6.QtCore import QObject, QEvent, Qt
from PyQt6.QtWidgets import QApplication, QWidget

log = logging.getLogger(__name__)

# key: (label, description, default %, min %, max %)
SCALES = {
    "ui_scale":                 ("Master UI Scale",
                                 "Scales the whole interface — text, spacing, icons and "
                                 "tiles. Applies after restarting VaultPlay. The settings "
                                 "below fine-tune each part on top of it.", 100, 75, 250),
    "scale_sidebar_width":      ("Sidebar Width", "Width of the left sidebar.", 100, 70, 250),
    "scale_sidebar_text":       ("Sidebar Text", "Text, icons and row height in the sidebar.",
                                 100, 70, 250),
    "scale_header":             ("Header", "The bar above the library and wishlist: title, "
                                 "sort box, search box, bell and refresh buttons.", 100, 70, 250),
    "scale_settings_text":      ("Settings Text", "Text and controls on these Settings pages.",
                                 100, 70, 250),
    "scale_notifications_text": ("Notifications Text", "Text in the notifications panel.",
                                 100, 70, 250),
    "scale_tile_title":         ("Tile Title", "Game title under every tile (library, "
                                 "wishlist, restore).", 100, 70, 250),
    "scale_tile_badge":         ("Tile Badges", "Labels on the cover art: NEW HIT, installed, "
                                 "favorite, missing.", 100, 70, 300),
    "scale_tile_version":       ("Tile Version Strip", "The green tracker version along the "
                                 "bottom of the cover (wishlist and Updates Available).",
                                 100, 70, 300),
    "scale_tile_footer":        ("Wishlist Tile Footer", "The line under a wishlist tile's "
                                 "title: New: PC, release date, Out — checking...", 100, 70, 300),
    # ── game page ──
    "scale_detail_header":      ("Title Card", "Cover, title, developer line and the Install / "
                                 "Launch buttons over the banner (the banner grows with it).",
                                 100, 70, 200),
    "scale_detail_tags":        ("Tags", "The tag chips and the Add a tag box.", 100, 70, 250),
    "scale_detail_media":       ("Media Carousel", "Size of the trailer / screenshot viewer "
                                 "and its thumbnails.", 100, 60, 200),
    "scale_detail_about":       ("About This Game", "The game's description text.",
                                 100, 70, 250),
    "scale_detail_panel_width": ("Side Panel Width", "Width of the column with Game Info, "
                                 "Library and Notes.", 100, 80, 200),
    "scale_detail_info":        ("Game Info", "Text in the Game Info card.", 100, 70, 250),
    "scale_detail_library":     ("Library Card", "Text and buttons in the Library card.",
                                 100, 70, 250),
    "scale_detail_notes":       ("Notes", "Text in the Notes card.", 100, 70, 250),
}

# Settings → Appearance → Interface Scale shows a sub-heading before these
GROUP_STARTS = {"scale_tile_title": "Tiles", "scale_detail_header": "Game Page"}

AREA_KEYS = {
    "sidebar": "scale_sidebar_text",
    "header": "scale_header",
    "settings": "scale_settings_text",
    "notifications": "scale_notifications_text",
    "detail_header": "scale_detail_header",
    "detail_tags": "scale_detail_tags",
    "detail_about": "scale_detail_about",
    "detail_info": "scale_detail_info",
    "detail_library": "scale_detail_library",
    "detail_notes": "scale_detail_notes",
}

_P_AREA = "vpScaleArea"        # set on an area's root
_P_BASE = "vpBasePt"           # a widget's unscaled point size
_P_APPLIED = "vpAppliedPt"     # what we last set it to
_P_BASE_PX = "vpBasePx"        # unscaled px size when a stylesheet sets the font
_QSS_MARK = "/*vp-scale*/"      # our font-size rule appended to a widget's sheet
_P_BASE_W = "vpBaseW"
_P_BASE_H = "vpBaseH"
_P_TRACKED = "vpTrackedArea"
NO_SIZE = "vpNoSizeScale"      # set True on a widget whose size must stay put

_cache: dict = {}
_filter: Optional["_ScaleFilter"] = None


# ── values ─────────────────────────────────────────────────────────────────────

def percent(key: str) -> int:
    if key not in _cache:
        default, lo, hi = SCALES[key][2], SCALES[key][3], SCALES[key][4]
        try:
            import db
            v = int(float(db.get_setting(key, str(default))))
        except Exception:
            v = default
        _cache[key] = max(lo, min(hi, v))
    return _cache[key]


def factor(key: str) -> float:
    return percent(key) / 100.0


def set_percent(key: str, value: int):
    """Save a scale and apply it now (master: on next start)."""
    lo, hi = SCALES[key][3], SCALES[key][4]
    value = max(lo, min(hi, int(value)))
    try:
        import db
        db.set_setting(key, str(value))
    except Exception:
        pass
    _cache[key] = value
    for area, k in AREA_KEYS.items():
        if k == key:
            reapply_area(area)
    if key == "scale_sidebar_width":
        apply_sidebar_width()
    _run_hooks(key)


# ── change hooks: sizes a widget computes itself (banner, media viewer) ──────

_hooks: dict = {}


def on_change(key: str, fn):
    """Call fn() whenever `key` changes (after it's saved)."""
    _hooks.setdefault(key, []).append(fn)


def _run_hooks(key: str):
    for fn in list(_hooks.get(key, [])):
        try:
            fn()
        except RuntimeError:            # its widget is gone
            _hooks[key].remove(fn)
        except Exception:
            log.debug("scale hook for %s failed", key, exc_info=True)


_master_at_start: Optional[float] = None


def master_env_factor_at_start() -> float:
    """The master scale this run started with (main.py records it)."""
    return _master_at_start if _master_at_start is not None else master_env_factor()


def master_env_factor() -> float:
    """For main.py, before QApplication exists: the master scale read
    straight from the settings DB (1.0 if anything's off)."""
    try:
        import db
        v = int(float(db.get_setting("ui_scale", "100")))
        lo, hi = SCALES["ui_scale"][3], SCALES["ui_scale"][4]
        f = max(lo, min(hi, v)) / 100.0
    except Exception:
        f = 1.0
    global _master_at_start
    if _master_at_start is None:
        _master_at_start = f
    return f


def scaled_font(font, key: str):
    """A copy of `font` with its size multiplied by the given tile scale."""
    from PyQt6.QtGui import QFont
    f = QFont(font)
    k = factor(key)
    if f.pointSizeF() > 0:
        f.setPointSizeF(f.pointSizeF() * k)
    elif f.pixelSize() > 0:
        f.setPixelSize(max(1, round(f.pixelSize() * k)))
    return f


def tile_signature() -> tuple:
    """Changes whenever anything that shapes a tile does (pools key on it)."""
    return tuple(percent(k) for k in ("scale_tile_title", "scale_tile_badge",
                                      "scale_tile_version", "scale_tile_footer"))


# ── areas ──────────────────────────────────────────────────────────────────────

def mark_area(widget: QWidget, area: str):
    """Everything inside `widget` scales with that area's setting."""
    widget.setProperty(_P_AREA, area)
    install()
    _track_tree(widget, area)


def _area_of(w: QWidget) -> Optional[str]:
    while w is not None:
        a = w.property(_P_AREA)
        if a:
            return a
        w = w.parentWidget()
    return None


def _track_tree(root: QWidget, area: str):
    for w in [root] + root.findChildren(QWidget):
        if _area_of(w) == area:
            _track(w, area)


def _track(w: QWidget, area: str):
    """Record w's base font/size (first time) and apply the area factor."""
    if w.property(_P_TRACKED) is None:
        w.setProperty(_P_TRACKED, area)
        is_root = bool(w.property(_P_AREA))
        if w.testAttribute(Qt.WidgetAttribute.WA_SetFont) or is_root:
            pt = w.font().pointSizeF()
            if pt > 0:
                w.setProperty(_P_BASE, pt)
        if not is_root and not w.property(NO_SIZE):
            if w.minimumWidth() == w.maximumWidth() and w.minimumWidth() > 0:
                w.setProperty(_P_BASE_W, w.minimumWidth())
            if w.minimumHeight() == w.maximumHeight() and w.minimumHeight() > 0:
                w.setProperty(_P_BASE_H, w.minimumHeight())
    _apply(w, factor(AREA_KEYS[area]))


def _qss_px(w: QWidget) -> int:
    """>0 when a stylesheet decides this widget's font (font-size: Npx in its
    own sheet or the app's) — setFont() can't change it then."""
    f = w.font()
    return f.pixelSize() if f.pointSizeF() <= 0 and f.pixelSize() > 0 else 0


def _apply(w: QWidget, k: float):
    sheet = w.styleSheet()
    if _QSS_MARK not in sheet:
        px = _qss_px(w)
        if px:
            w.setProperty(_P_BASE_PX, px)
    base_px = w.property(_P_BASE_PX)
    if base_px:
        # scale through the widget's own sheet: a rule appended last wins
        # over an equal one earlier in it, and over the app stylesheet
        plain = sheet.split(_QSS_MARK)[0].rstrip()
        if abs(k - 1.0) < 1e-6:
            new = plain
        else:
            cls = w.metaObject().className()
            new = (plain + "\n" if plain else "") + \
                f"{_QSS_MARK}{cls} {{ font-size: {max(1, round(int(base_px) * k))}px; }}"
        if new != sheet:
            w.setStyleSheet(new)
    base = w.property(_P_BASE)
    if base and not base_px:
        target = round(float(base) * k, 2)
        if w.property(_P_APPLIED) != target:
            w.setProperty(_P_APPLIED, target)
            f = w.font()
            f.setPointSizeF(target)
            w.setFont(f)
    bw, bh = w.property(_P_BASE_W), w.property(_P_BASE_H)
    if bw:
        w.setFixedWidth(max(1, round(int(bw) * k)))
    if bh:
        w.setFixedHeight(max(1, round(int(bh) * k)))


def reapply_area(area: str):
    k = factor(AREA_KEYS[area])
    app = QApplication.instance()
    if app is None:
        return
    for w in app.allWidgets():
        try:
            if w.property(_P_TRACKED) == area:
                _apply(w, k)
        except RuntimeError:
            pass
    for w in app.allWidgets():
        try:
            if w.property(_P_AREA) == area:
                w.updateGeometry()
                w.update()
        except RuntimeError:
            pass


# ── sidebar width ──────────────────────────────────────────────────────────────

_sidebars: list = []


def register_sidebar(sidebar: QWidget, base_width: int):
    sidebar.setProperty("vpSidebarBaseW", base_width)
    _sidebars.append(sidebar)
    apply_sidebar_width()


def apply_sidebar_width():
    k = factor("scale_sidebar_width")
    for sb in list(_sidebars):
        try:
            sb.setFixedWidth(round(int(sb.property("vpSidebarBaseW")) * k))
        except RuntimeError:
            _sidebars.remove(sb)


# ── the event filter ───────────────────────────────────────────────────────────

class _ScaleFilter(QObject):
    """Polish: a widget about to be shown for the first time joins its area.
    FontChange: code set a new font on a tracked widget (a bold toggle, a
    rebuilt label) — that becomes its new base."""

    def eventFilter(self, obj, event):
        t = event.type()
        # Polish: first time a widget is styled. Show: catches widgets that
        # were polished before being put into an area (a row built
        # parentless, then added to the sidebar — its count pill etc.)
        if t in (QEvent.Type.Polish, QEvent.Type.Show) and isinstance(obj, QWidget) \
                and obj.property(_P_TRACKED) is None:
            area = _area_of(obj)
            if area:
                _track(obj, area)
        elif t == QEvent.Type.StyleChange and isinstance(obj, QWidget):
            # code replaced the widget's stylesheet (dropping our size rule)
            area = obj.property(_P_TRACKED)
            if area and obj.property(_P_BASE_PX) and _QSS_MARK not in obj.styleSheet():
                obj.setProperty(_P_BASE_PX, None)
                _apply(obj, factor(AREA_KEYS[area]))
        elif t == QEvent.Type.FontChange and isinstance(obj, QWidget):
            area = obj.property(_P_TRACKED)
            if area and obj.testAttribute(Qt.WidgetAttribute.WA_SetFont):
                cur = round(obj.font().pointSizeF(), 2)
                if cur > 0 and cur != obj.property(_P_APPLIED):
                    obj.setProperty(_P_BASE, cur)
                    obj.setProperty(_P_APPLIED, None)
                    _apply(obj, factor(AREA_KEYS[area]))
        return False


def install():
    global _filter
    app = QApplication.instance()
    if _filter is None and app is not None:
        _filter = _ScaleFilter(app)
        app.installEventFilter(_filter)


def reset_cache():
    """Tests / imports: re-read every value from the DB."""
    _cache.clear()
