"""
ui.detail.video_player — in-app trailer playback (embedded libmpv).

VideoPlayer is a plain QWidget that libmpv renders into through its
*software* render API (MPV_RENDER_API_TYPE_SW): mpv decodes + scales each
frame into a QImage owned by this widget, and paintEvent just blits it.
Chosen over the OpenGL render API on purpose:
  * no GL context in the main window — adding a QOpenGLWidget to an
    already-shown window forces Qt to recreate it with GL compositing,
    and VaultPlay's whole UI would then composite through the GPU;
  * identical behaviour on X11, Wayland and the AppImage's forced xcb,
    and it runs under QT_QPA_PLATFORM=offscreen (tests);
  * the GPU isn't touched at all unless "Hardware video decoding" is on
    (then mpv decodes on the GPU and copies frames back — auto-copy-safe).

Sources:
  * Steam trailers are HLS/DASH stream URLs — handed straight to mpv.
  * YouTube / GOG (GOG videos are YouTube links) go through
    ytdlp_support.resolve() on a worker thread first, which returns a
    ≤1080p video stream plus its separate audio stream; mpv plays the pair
    together (`audio-files`).

Fullscreen moves the widget into its own top-level window and back.
"""
from __future__ import annotations

import ctypes
import logging
from typing import Optional

from PyQt6.QtCore import (
    Qt, QTimer, QThread, QRectF, QPointF, pyqtSignal, QEvent
)
from PyQt6.QtGui import (
    QImage, QPainter, QColor, QFont, QPixmap, QBrush, QPolygonF, QPen, QKeyEvent
)
from PyQt6.QtWidgets import (
    QWidget, QHBoxLayout, QVBoxLayout, QLabel, QSlider, QPushButton,
    QSizePolicy, QStyle, QStyleOptionSlider
)

from ui.style import COLORS

log = logging.getLogger(__name__)

# libmpv/render.h — the SW render params python-mpv doesn't map
_SW_SIZE, _SW_FORMAT, _SW_STRIDE, _SW_POINTER = 17, 18, 19, 20

_all_players: list = []      # for shutdown_all() at app exit


def shutdown_all():
    """Terminate every libmpv instance (connected to aboutToQuit) so no mpv
    thread is left running while Python tears down."""
    for p in list(_all_players):
        try:
            p.shutdown()
        except Exception:
            pass


def _fmt_time(sec) -> str:
    try:
        s = max(0, int(sec or 0))
    except (TypeError, ValueError):
        s = 0
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 \
        else f"{s // 60}:{s % 60:02d}"


def _setting(key: str, default: str) -> str:
    try:
        import db
        return db.get_setting(key, default)
    except Exception:
        return default


def _save_setting(key: str, value: str):
    try:
        import db
        db.set_setting(key, value)
    except Exception:
        pass


class _ResolveWorker(QThread):
    """ytdlp_support.resolve() off the GUI thread."""
    resolved = pyqtSignal(int, dict)
    failed = pyqtSignal(int, str)

    def __init__(self, token: int, url: str):
        super().__init__()
        self._token = token
        self._url = url

    def run(self):
        try:
            from media import ytdlp_support
            from storage import shared_library
            if shared_library.direct_video(self._url):
                info = {"video": shared_library.playback_url(self._url)}
            else:
                info = ytdlp_support.resolve(self._url)
            self.resolved.emit(self._token, info)
        except Exception as e:
            self.failed.emit(self._token, str(e) or type(e).__name__)


_BAR_CSS = f"""
QWidget#vpBar {{ background: rgba(13,15,20,0.82); border-radius: 8px; }}
QPushButton {{
    background: transparent; color: #ffffff; border: none;
    font-family: 'DM Sans'; font-size: 15px; padding: 2px 6px; min-width: 26px;
}}
QPushButton:hover {{ color: {COLORS['accent']}; }}
QLabel {{ color: rgba(255,255,255,0.85); background: transparent;
          font-family: 'DM Mono'; font-size: 11px; }}
QSlider::groove:horizontal {{ height: 4px; background: rgba(255,255,255,0.22);
                              border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {COLORS['accent']}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: #ffffff; width: 12px; height: 12px;
                              margin: -4px 0; border-radius: 6px; }}
"""


class _ClickSlider(QSlider):
    """A slider that jumps straight to where it's clicked (then keeps
    dragging from there) — a plain QSlider only steps a page toward the
    click, so the timeline couldn't be clicked to skip ahead."""

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.maximum() > self.minimum():
            opt = QStyleOptionSlider()
            self.initStyleOption(opt)
            handle = self.style().subControlRect(
                QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderHandle, self)
            pos = event.position().toPoint()
            if not handle.contains(pos):
                groove = self.style().subControlRect(
                    QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderGroove, self)
                span = max(1, groove.width() - handle.width())
                x = pos.x() - groove.x() - handle.width() // 2
                v = QStyle.sliderValueFromPosition(self.minimum(), self.maximum(),
                                                   max(0, min(span, x)), span)
                self.setValue(v)
                # The handle is now under the cursor: the normal press below
                # grabs it, so a click seeks on release and a click-and-hold
                # drags from the new spot.
        super().mousePressEvent(event)


_CLOSE_CSS = f"""
QPushButton {{
    background: rgba(13,15,20,0.75); color: #ffffff; border: none;
    border-radius: 15px; font-family: 'DM Sans'; font-size: 14px;
}}
QPushButton:hover {{ background: rgba(13,15,20,0.92); color: {COLORS['accent']}; }}
"""


class _ControlBar(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("vpBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(_BAR_CSS)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 4)
        lay.setSpacing(6)

        def btn(text, tip):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            return b

        self.play_btn = btn("▶", "Play / pause (Space)")
        self.time_lbl = QLabel("0:00 / 0:00")
        self.seek = _ClickSlider(Qt.Orientation.Horizontal)
        self.seek.setRange(0, 1000)
        self.seek.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.seek.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.mute_btn = btn("🔊", "Mute (M)")
        self.volume = _ClickSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setFixedWidth(80)
        self.volume.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.fs_btn = btn("⛶", "Fullscreen (F / double-click)")
        # fullscreen sits bottom-right; close is its own button in the
        # video's top-right corner (VideoPlayer.close_btn)
        for w in (self.play_btn, self.time_lbl, self.seek, self.mute_btn,
                  self.volume, self.fs_btn):
            lay.addWidget(w)


class VideoPlayer(QWidget):
    """Embedded trailer player. play(url) starts it; closed fires when the
    user stops it (✕, or stop() from the owner)."""

    closed = pyqtSignal()
    open_external_requested = pyqtSignal(str)   # error state: "Open externally"
    playback_started = pyqtSignal()

    _frame_ready = pyqtSignal()
    _prop = pyqtSignal(str, object)
    _end_file = pyqtSignal(int, str)            # reason, message
    _file_loaded = pyqtSignal()

    BAR_H = 38

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(320, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self._mpv_mod = None
        self._player = None
        self._ctx = None
        self._img: Optional[QImage] = None
        self._has_frame = False
        self._url = ""
        self._poster: Optional[QPixmap] = None
        self._state = "idle"          # idle | resolving | loading | playing | paused | ended | error
        self._error = ""
        self._last_log_error = ""
        self._duration = 0.0
        self._position = 0.0
        self._seeking = False
        self._token = 0
        self._worker = None
        self._fs_win: Optional[QWidget] = None
        self._home: Optional[QWidget] = None
        self._reparenting = False
        self._buffering = False
        self._sw_format = b"bgra"

        self._bar = _ControlBar(self)
        self._bar.play_btn.clicked.connect(self.toggle_pause)
        self._bar.mute_btn.clicked.connect(self.toggle_mute)
        self._bar.fs_btn.clicked.connect(self.toggle_fullscreen)
        self.close_btn = QPushButton("✕", self)
        self.close_btn.setToolTip("Stop and close the player")
        self.close_btn.setFixedSize(30, 30)
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_btn.setStyleSheet(_CLOSE_CSS)
        self.close_btn.clicked.connect(self.stop)
        self.close_btn.hide()
        self._bar.seek.sliderPressed.connect(self._on_seek_pressed)
        self._bar.seek.sliderReleased.connect(self._on_seek_released)
        self._bar.seek.sliderMoved.connect(self._on_seek_moved)
        self._bar.volume.valueChanged.connect(self._on_volume_changed)
        self._bar.volume.sliderReleased.connect(
            lambda: _save_setting("trailer_volume", str(self._bar.volume.value())))
        self._bar.volume.setValue(self._saved_volume())
        self._bar.hide()
        self.close_btn.hide()

        self._ext_btn = QPushButton("Open in external player", self)
        self._ext_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ext_btn.setStyleSheet(
            f"QPushButton {{ background: {COLORS['accent']}; color: #fff; border: none;"
            " border-radius: 6px; padding: 7px 14px; font-family: 'DM Sans'; }")
        self._ext_btn.clicked.connect(lambda: self.open_external_requested.emit(self._url))
        self._ext_btn.hide()

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(2500)
        self._hide_timer.timeout.connect(self._auto_hide_bar)

        self._frame_ready.connect(self._on_frame_ready)
        self._prop.connect(self._on_prop)
        self._end_file.connect(self._on_end_file)
        self._file_loaded.connect(self._on_file_loaded)
        _all_players.append(self)

    # ── public API ───────────────────────────────────────────────────────

    @staticmethod
    def backend_available() -> bool:
        from media import mpv_loader
        return mpv_loader.available()

    def is_active(self) -> bool:
        """Something is loaded/playing/paused (not idle or closed)."""
        return self._state not in ("idle",)

    def is_playing(self) -> bool:
        return self._state == "playing"

    def is_fullscreen(self) -> bool:
        return self._fs_win is not None

    def set_poster(self, pix: Optional[QPixmap]):
        """Still shown while the stream loads (the gallery's thumbnail)."""
        self._poster = pix if pix is not None and not pix.isNull() else None
        self.update()

    def play(self, url: str, muted: bool = False):
        url = (url or "").strip()
        if not url:
            return
        self._token += 1
        self._url = url
        self._has_frame = False
        self._duration = self._position = 0.0
        self._error = ""
        self._ext_btn.hide()
        if not self._ensure_player():
            self._fail("In-app playback isn't available (libmpv couldn't be loaded).")
            return
        self._player.mute = bool(muted)
        self._sync_mute_btn()
        try:     # Settings → Hardware Video Decoding, applied per play
            self._player["hwdec"] = ("auto-copy-safe"
                                     if _setting("trailer_hw_decoding", "false") == "true"
                                     else "no")
        except Exception:
            pass
        from media import ytdlp_support
        from storage import shared_library
        if ytdlp_support.is_resolvable(url) or (shared_library.direct_video(url)
                                                and _setting(shared_library.SETTING, "")):
            self._set_state("resolving")
            self._player.command("stop")
            from core.qt_threads import keep_until_finished
            w = _ResolveWorker(self._token, url)
            w.resolved.connect(self._on_resolved)
            w.failed.connect(self._on_resolve_failed)
            keep_until_finished(w)
            self._worker = w
            w.start()
        else:
            self._load_stream(url, None, {})
        self._show_bar()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def stop(self):
        """Stop playback, leave fullscreen and tell the owner (closed)."""
        was_active = self.is_active()
        self._token += 1
        if self._fs_win is not None:
            self.set_fullscreen(False)
        if self._player is not None:
            try:
                self._player.command("stop")
            except Exception:
                pass
        self._has_frame = False
        self._set_state("idle")
        self._ext_btn.hide()
        self._bar.hide()
        self.close_btn.hide()
        if was_active:
            self.closed.emit()

    def pause(self):
        if self._player is not None and self._state == "playing":
            self._player.pause = True

    def toggle_pause(self):
        if self._player is None:
            return
        if self._state == "ended":
            self._player.command("seek", 0, "absolute")
            self._player.pause = False
            return
        if self._state in ("playing", "paused"):
            self._player.pause = not self._player.pause
        self._show_bar()

    def toggle_mute(self):
        if self._player is not None:
            self._player.mute = not self._player.mute
            self._sync_mute_btn()
        self._show_bar()

    def seek_relative(self, seconds: float):
        if self._player is not None and self._state in ("playing", "paused", "ended"):
            try:
                self._player.command("seek", seconds, "relative")
            except Exception:
                pass
        self._show_bar()

    def change_volume(self, delta: int):
        v = self._bar.volume
        v.setValue(v.value() + delta)
        _save_setting("trailer_volume", str(v.value()))

    def toggle_fullscreen(self):
        self.set_fullscreen(self._fs_win is None)

    def set_fullscreen(self, on: bool):
        if on and self._fs_win is None:
            self._home = self.parentWidget()
            screen = self.window().screen()
            win = QWidget(None, Qt.WindowType.Window)
            win.setWindowTitle("VaultPlay — Trailer")
            win.setProperty("vaultplayTrailerFullscreen", True)   # mw_controller
            win.setStyleSheet("background: #000;")
            lay = QVBoxLayout(win)
            lay.setContentsMargins(0, 0, 0, 0)
            win.installEventFilter(self)
            self._fs_win = win
            self._reparenting = True
            self.setParent(win)
            lay.addWidget(self)
            self._reparenting = False
            if screen is not None:
                win.setScreen(screen)
                win.setGeometry(screen.geometry())
            win.showFullScreen()
            self.show()
            self.setFocus(Qt.FocusReason.OtherFocusReason)
        elif not on and self._fs_win is not None:
            win, self._fs_win = self._fs_win, None
            win.removeEventFilter(self)
            home = self._home
            if home is not None:
                self._reparenting = True
                self.setParent(home)
                if home.layout() is not None:
                    home.layout().addWidget(self)
                self._reparenting = False
                self.show()
            win.hide()
            win.deleteLater()
            self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._bar.fs_btn.setText("🗗" if self._fs_win else "⛶")
        self._render_now()

    def shutdown(self):
        """Free libmpv for good (app exit / widget destruction)."""
        self._token += 1
        ctx, self._ctx = self._ctx, None
        player, self._player = self._player, None
        if ctx is not None:
            try:
                ctx.update_cb = None
                ctx.free()
            except Exception:
                pass
        if player is not None:
            try:
                player.terminate()
            except Exception:
                pass
        if self in _all_players:
            _all_players.remove(self)

    # ── libmpv ───────────────────────────────────────────────────────────

    def _ensure_player(self) -> bool:
        if self._player is not None:
            return True
        from media import mpv_loader
        m = mpv_loader.get()
        if m is None:
            return False
        try:
            import locale
            locale.setlocale(locale.LC_NUMERIC, "C")    # libmpv requires it
            hw = _setting("trailer_hw_decoding", "false") == "true"
            player = m.MPV(
                vo="libmpv",
                hwdec="auto-copy-safe" if hw else "no",
                keep_open="yes",
                idle="yes",
                osc=False,
                input_default_bindings=False,
                input_vo_keyboard=False,
                terminal=False,
                ytdl=False,
                cache="yes",
                demuxer_max_bytes="64MiB",
                audio_client_name="VaultPlay",
                volume=self._bar.volume.value(),
                log_handler=self._mpv_log,
                loglevel="warn",
            )
            ctx = m.MpvRenderContext(player, "sw")
            ctx.update_cb = self._frame_ready.emit
            for name in ("time-pos", "duration", "pause", "eof-reached", "mute",
                         "paused-for-cache"):
                player.observe_property(name, lambda n, v: self._prop.emit(n, v))

            @player.event_callback("end-file")
            def _ef(event):
                try:
                    d = event.data
                    self._end_file.emit(int(d.reason), str(getattr(d, "error", "")))
                except Exception:
                    pass

            @player.event_callback("file-loaded")
            def _fl(_event):
                self._file_loaded.emit()

            self._mpv_mod, self._player, self._ctx = m, player, ctx
            return True
        except Exception as e:
            log.warning("video_player: couldn't start libmpv: %s", e, exc_info=True)
            self._player = self._ctx = None
            return False

    def _mpv_log(self, level, component, message):
        msg = f"{component}: {message.strip()}"
        if level in ("error", "fatal"):
            self._last_log_error = message.strip()
            log.warning("mpv %s", msg)
        else:
            log.debug("mpv %s", msg)

    def _load_stream(self, url: str, audio: Optional[str], headers: dict):
        self._set_state("loading")
        # Set as player properties (reset every load) rather than per-file
        # loadfile options: header values contain commas, which the
        # options string can't carry.
        ua = headers.get("User-Agent") or headers.get("user-agent") or ""
        extra = [f"{k}: {v}" for k, v in headers.items()
                 if k.lower() != "user-agent" and "\n" not in str(v)]
        self._last_log_error = ""
        try:
            p = self._player
            p["audio-files"] = [audio] if audio else []
            p["http-header-fields"] = extra
            if ua:
                p["user-agent"] = ua
            p.pause = False
            p.loadfile(url, "replace")
        except Exception as e:
            self._fail(f"Couldn't start playback: {e}")

    # ── worker / mpv callbacks (GUI thread) ──────────────────────────────

    def _on_resolved(self, token: int, info: dict):
        if token != self._token or self._player is None:
            return
        self._load_stream(info["video"], info.get("audio"), info.get("headers") or {})

    def _on_resolve_failed(self, token: int, message: str):
        if token != self._token:
            return
            self._fail(f"Couldn't load this trailer — {message}")

    def _on_file_loaded(self):
        if self._state in ("loading",):
            self._set_state("playing")
            self.playback_started.emit()

    def _on_end_file(self, reason: int, err: str):
        # 4 = error (MPV_END_FILE_REASON_ERROR); EOF is handled via
        # eof-reached because keep-open holds the last frame.
        if reason == 4 and self._state in ("loading", "playing", "paused"):
            self._fail("Couldn't play this video" +
                       (f" — {self._last_log_error}" if self._last_log_error else "."))

    def _on_prop(self, name: str, value):
        if self._player is None:
            return
        if name == "time-pos" and value is not None:
            self._position = float(value)
            self._sync_time()
        elif name == "duration" and value is not None:
            self._duration = float(value)
            self._sync_time()
        elif name == "pause":
            if self._state in ("playing", "paused"):
                self._set_state("paused" if value else "playing")
            elif self._state == "ended" and value is False:
                self._set_state("playing")
        elif name == "eof-reached":
            if value and self._state in ("playing", "paused"):
                self._set_state("ended")
        elif name == "mute":
            self._sync_mute_btn()
        elif name == "paused-for-cache":
            self._buffering = bool(value)
            self.update()

    def _on_frame_ready(self):
        ctx = self._ctx
        if ctx is None:
            return
        try:
            if ctx.update():
                self._render_now()
        except Exception as e:
            log.debug("video_player: update failed: %s", e)

    def _render_now(self):
        ctx, m = self._ctx, self._mpv_mod
        if ctx is None or m is None or self._state in ("idle", "resolving", "error"):
            return
        dpr = self.devicePixelRatioF()
        w = max(2, int(self.width() * dpr)) & ~1
        h = max(2, int(self.height() * dpr)) & ~1
        if self._img is None or self._img.width() != w or self._img.height() != h:
            self._img = QImage(w, h, QImage.Format.Format_RGB32)
            self._img.fill(QColor(0, 0, 0))
        self._img.setDevicePixelRatio(dpr)
        size = (ctypes.c_int * 2)(w, h)
        # "bgra": mpv writes alpha=255. "bgr0" leaves the pad byte at 0,
        # which Qt's RGB32 blit copies into the backing store as alpha —
        # see-through video on a translucent (e.g. Wayland ARGB) surface.
        fmt = ctypes.c_char_p(self._sw_format)
        stride = ctypes.c_size_t(self._img.bytesPerLine())
        bits = self._img.bits()
        params = (m.MpvRenderParam * 5)()
        params[0].type_id, params[0].data = _SW_SIZE, ctypes.cast(size, ctypes.c_void_p)
        params[1].type_id, params[1].data = _SW_FORMAT, ctypes.cast(fmt, ctypes.c_void_p)
        params[2].type_id, params[2].data = _SW_STRIDE, ctypes.cast(ctypes.pointer(stride),
                                                                    ctypes.c_void_p)
        params[3].type_id, params[3].data = _SW_POINTER, ctypes.c_void_p(int(bits))
        params[4].type_id = 0
        try:
            m._mpv_render_context_render(ctx.handle, params)
            if self._state in ("playing", "paused", "ended", "loading"):
                self._has_frame = True
        except Exception as e:
            if self._sw_format == b"bgra":
                log.info("video_player: libmpv has no bgra output, using bgr0 (%s)", e)
                self._sw_format = b"bgr0"
                return self._render_now()
            log.debug("video_player: render failed: %s", e)
        self.update()

    # ── state / UI ───────────────────────────────────────────────────────

    def _set_state(self, state: str):
        self._state = state
        self._bar.play_btn.setText("❚❚" if state == "playing" else
                                   ("↻" if state == "ended" else "▶"))
        if state in ("paused", "ended"):
            self._show_bar(stay=True)
        elif state == "playing":
            self._show_bar()
        self.update()

    def _fail(self, message: str):
        log.info("video_player: %s (%s)", message, self._url)
        self._error = message
        if self._player is not None:
            try:
                self._player.command("stop")
            except Exception:
                pass
        self._has_frame = False
        self._set_state("error")
        self._bar.hide()
        self.close_btn.hide()
        self._layout_overlays()
        self._ext_btn.show()
        self._ext_btn.raise_()

    def _sync_time(self):
        self._bar.time_lbl.setText(f"{_fmt_time(self._position)} / {_fmt_time(self._duration)}")
        if not self._seeking and self._duration > 0:
            self._bar.seek.blockSignals(True)
            self._bar.seek.setValue(int(1000 * self._position / self._duration))
            self._bar.seek.blockSignals(False)

    def _sync_mute_btn(self):
        muted = bool(self._player is not None and self._player.mute)
        self._bar.mute_btn.setText("🔇" if muted else "🔊")

    @staticmethod
    def _saved_volume() -> int:
        try:
            return max(0, min(100, int(_setting("trailer_volume", "80"))))
        except ValueError:
            return 80

    def _on_volume_changed(self, v: int):
        if self._player is not None:
            self._player.volume = v
            if v > 0 and self._player.mute:
                self._player.mute = False
        self._show_bar()

    def _on_seek_pressed(self):
        self._seeking = True

    def _on_seek_moved(self, v: int):
        if self._player is not None and self._duration > 0:
            try:
                self._player.command("seek", v / 10.0, "absolute-percent+keyframes")
            except Exception:
                pass

    def _on_seek_released(self):
        self._seeking = False
        if self._player is not None and self._duration > 0:
            try:
                self._player.command("seek", self._bar.seek.value() / 10.0, "absolute-percent")
            except Exception:
                pass

    def _show_bar(self, stay: bool = False):
        if self._state in ("idle", "error"):
            return
        self._layout_overlays()
        self._bar.show()
        self._bar.raise_()
        self.close_btn.show()
        self.close_btn.raise_()
        if stay or self._state != "playing":
            self._hide_timer.stop()
        else:
            self._hide_timer.start()

    def _auto_hide_bar(self):
        if self._state == "playing" and not (self._bar.underMouse()
                                             or self.close_btn.underMouse()):
            self._bar.hide()
            self.close_btn.hide()
            if self._fs_win is not None:
                self.setCursor(Qt.CursorShape.BlankCursor)

    def _layout_overlays(self):
        m = 10
        self._bar.setGeometry(m, self.height() - self.BAR_H - m,
                              max(0, self.width() - 2 * m), self.BAR_H)
        self.close_btn.move(self.width() - self.close_btn.width() - m, m)
        self._ext_btn.adjustSize()
        self._ext_btn.move((self.width() - self._ext_btn.width()) // 2,
                           self.height() // 2 + 26)

    # ── Qt events ────────────────────────────────────────────────────────

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout_overlays()
        self._render_now()

    def mouseMoveEvent(self, event):
        self.unsetCursor()
        self._show_bar()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._state in (
                "playing", "paused", "ended"):
            self.toggle_pause()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._state in (
                "playing", "paused", "ended"):
            self.toggle_pause()          # undo the first click's toggle
            self.toggle_fullscreen()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event):
        if self._state in ("playing", "paused") and self._fs_win is not None:
            self.change_volume(5 if event.angleDelta().y() > 0 else -5)
            event.accept()
            return
        event.ignore()       # let the detail page scroll

    def keyPressEvent(self, event: QKeyEvent):
        k = event.key()
        if k == Qt.Key.Key_Space:
            self.toggle_pause()
        elif k == Qt.Key.Key_F:
            self.toggle_fullscreen()
        elif k == Qt.Key.Key_Escape and self._fs_win is not None:
            self.set_fullscreen(False)
        elif k == Qt.Key.Key_M:
            self.toggle_mute()
        elif k == Qt.Key.Key_Left:
            self.seek_relative(-5)
        elif k == Qt.Key.Key_Right:
            self.seek_relative(5)
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    def eventFilter(self, obj, event):
        if obj is self._fs_win and event.type() == QEvent.Type.Close:
            QTimer.singleShot(0, lambda: self.set_fullscreen(False))
            event.ignore()
            return True
        return super().eventFilter(obj, event)

    def hideEvent(self, event):
        # Leaving the page (or the window minimised) pauses — never keep
        # playing audio for a page nobody's looking at.
        if not self._reparenting and self._fs_win is None \
                and not self.window().isMinimized():
            self.pause()
        super().hideEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = self.rect()
        if self._has_frame and self._img is not None and self._state != "error":
            p.drawImage(QRectF(r), self._img)
        else:
            p.fillRect(r, QColor(0, 0, 0))
            if self._poster is not None:
                pw, ph = self._poster.width(), self._poster.height()
                s = min(r.width() / pw, r.height() / ph)
                tw, th = pw * s, ph * s
                p.drawPixmap(QRectF((r.width() - tw) / 2, (r.height() - th) / 2, tw, th),
                             self._poster, QRectF(self._poster.rect()))
            p.fillRect(r, QColor(0, 0, 0, 150))
        text = ""
        if self._state == "resolving":
            text = "Getting video…"
        elif self._state == "loading" or (self._state == "playing" and self._buffering):
            text = "Loading…"
        elif self._state == "error":
            text = self._error
        if text:
            p.setPen(QColor(255, 255, 255, 230))
            p.setFont(QFont("DM Sans", 11))
            box = QRectF(24, 0, r.width() - 48, r.height())
            p.drawText(box, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, text)
        if self._state in ("paused", "ended") and self._has_frame:
            self._paint_center_glyph(p, self._state == "ended")
        p.end()

    def _paint_center_glyph(self, p: QPainter, replay: bool):
        cx, cy = self.width() / 2, self.height() / 2
        rad = 32
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor(13, 15, 20, 170)))
        p.drawEllipse(QPointF(cx, cy), rad, rad)
        p.setPen(QPen(QColor(255, 255, 255, 235), 2))
        if replay:
            p.setFont(QFont("DM Sans", 22))
            p.drawText(QRectF(cx - rad, cy - rad, 2 * rad, 2 * rad),
                       Qt.AlignmentFlag.AlignCenter, "↻")
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor(255, 255, 255, 235)))
            t = rad * 0.5
            p.drawPolygon(QPolygonF([QPointF(cx - t * 0.45, cy - t),
                                     QPointF(cx - t * 0.45, cy + t),
                                     QPointF(cx + t * 0.95, cy)]))
