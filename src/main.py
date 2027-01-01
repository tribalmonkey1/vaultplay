#!/usr/bin/env python3
"""
VaultPlay — NAS Game Launcher
Entry point
"""

import sys
import os
import resource
import time
import logging
from pathlib import Path

# ── Raise file descriptor limit immediately ───────────────────────────────────
try:
    _soft, _hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (min(_hard, 65536), _hard))
except Exception:
    pass

# ── Set absolute paths via environment variables BEFORE any other import ──────
_CONFIG_DIR = Path.home() / ".config" / "vaultplay"
_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
os.environ["VAULTPLAY_CONFIG_DIR"] = str(_CONFIG_DIR)
os.environ["VAULTPLAY_DB_PATH"]    = str(_CONFIG_DIR / "vaultplay.db")
os.environ["VAULTPLAY_CACHE_DIR"]  = str(_CONFIG_DIR / "cache")
(_CONFIG_DIR / "cache").mkdir(parents=True, exist_ok=True)

# ── Fix sys.path BEFORE any local imports ────────────────────────────────────
# The AppImage runtime sets $APPDIR to the squashfs mount point.
# All app source files are at $APPDIR/usr/bin/
_appdir = os.environ.get("APPDIR", "")
if _appdir:
    _appdir_bin = os.path.join(_appdir, "usr", "bin")
    if _appdir_bin not in sys.path:
        sys.path.insert(0, _appdir_bin)

# Fallback: use __file__ location
_here = os.path.dirname(os.path.abspath(__file__))
if _here not in sys.path:
    sys.path.insert(0, _here)
try:
    _real = os.path.dirname(os.path.realpath(__file__))
    if _real not in sys.path:
        sys.path.insert(0, _real)
except Exception:
    pass

# ── Logging ───────────────────────────────────────────────────────────────────
LOG_DIR = _CONFIG_DIR
# vaultplay.log is capped: 5 MB, then rolled to vaultplay.log.1 … .3 (≈20 MB
# at most). Before, it was appended to forever at DEBUG level.
from logging.handlers import RotatingFileHandler
_file_handler = RotatingFileHandler(LOG_DIR / "vaultplay.log", maxBytes=5 * 1024 * 1024,
                                    backupCount=3, encoding="utf-8")
logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout), _file_handler]
)
# One line per HTTP request (every tracker page, feed, image) is noise in the
# log; warnings and errors from these libraries still come through.
for _noisy in ("urllib3", "requests", "PIL", "asyncio"):
    logging.getLogger(_noisy).setLevel(logging.INFO)
log = logging.getLogger("vaultplay")

# A hard crash (segfault in Qt or a C library) leaves no Python traceback in
# the normal log. faulthandler prints each thread's Python stack at that
# moment — to the terminal when there is one, else to crash.log beside
# vaultplay.log (the AppImage / menu launch has no terminal).
import faulthandler
try:
    if sys.stderr is not None and sys.stderr.isatty():
        faulthandler.enable(all_threads=True)
    else:
        _crash_log = open(LOG_DIR / "crash.log", "a", encoding="utf-8")
        _crash_log.write(f"\n=== VaultPlay started {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
        _crash_log.flush()
        faulthandler.enable(file=_crash_log, all_threads=True)
except Exception:
    pass

# ── Inline debug helpers (no separate module needed) ─────────────────────────
_APP_START = time.monotonic()

def _log_phase(phase: str, detail: str = ""):
    elapsed = time.monotonic() - _APP_START
    msg = f"[PHASE +{elapsed:.3f}s] {phase}"
    if detail:
        msg += f" — {detail}"
    log.info(msg)
    print(msg, flush=True)

def _print_system_info():
    import platform, sqlite3
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    lines = [
        "",
        "  ⬡ VaultPlay startup diagnostics",
        f"  Platform:   {platform.platform()}",
        f"  Python:     {platform.python_version()}",
        f"  SQLite:     {sqlite3.sqlite_version}",
        f"  FD limit:   soft={soft}  hard={hard}",
        f"  AppImage:   {bool(os.environ.get('APPIMAGE'))}",
        f"  APPDIR:     {_appdir or 'not set'}",
        f"  DB path:    {os.environ.get('VAULTPLAY_DB_PATH')}",
        f"  Cache:      {os.environ.get('VAULTPLAY_CACHE_DIR')}",
        f"  sys.path:   {sys.path[:3]}",
        "",
    ]
    for line in lines:
        print(line, flush=True)
        if line.strip():
            log.info(line.strip())

# ── Now safe to import local modules ─────────────────────────────────────────
# A yt-dlp auto-updated into ~/.local/share/vaultplay/ytdlp (see
# ytdlp_support.py) must win over the AppImage's bundled copy — before
# anything imports yt_dlp.
try:
    from media import ytdlp_support
    ytdlp_support.activate_user_lib()
except Exception as _e:
    log.warning("yt-dlp user copy not activated: %s", _e)
import db
from core.paths import asset_dirs
from storage import dbsafety
from ui.window.main_window import MainWindow


def _load_app_icon():
    """
    Build the application QIcon from the assets folder (icon_16/32/48/128 +
    icon.png at 256). Searches the AppImage layout first, then a flattened
    layout, then the source checkout (vaultplay/assets next to vaultplay/src).
    Returns an empty QIcon (and logs a warning) if nothing is found.
    """
    from PyQt6.QtGui import QIcon

    candidates = asset_dirs()
    for d in candidates:
        if (d / "icon.png").exists():
            icon = QIcon()
            for name in ("icon_16.png", "icon_32.png", "icon_48.png",
                         "icon_128.png", "icon.png"):
                p = d / name
                if p.exists():
                    icon.addFile(str(p))
            log.info("App icon loaded from %s", d)
            return icon

    log.warning("App icon not found in any of: %s", [str(c) for c in candidates])
    return QIcon()


def _log_unhandled(exc_type, exc, tb):
    """An exception escaping a Qt slot makes PyQt6 abort the whole process
    unless sys.excepthook is replaced. Log it (with traceback) and keep the
    app running instead — one broken button shouldn't take the session down."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, tb)
        return
    log.error("Unhandled exception", exc_info=(exc_type, exc, tb))


def main():
    sys.excepthook = _log_unhandled
    _print_system_info()
    _log_phase("main() start")

    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtCore import QCoreApplication
    from PyQt6.QtGui import QFont

    QCoreApplication.setApplicationName("VaultPlay")
    QCoreApplication.setOrganizationName("VaultPlay")

    # Set argv[0] to "vaultplay" before QApplication is constructed.
    # Qt uses argv[0] as the X11 WM_CLASS instance name — without this it
    # reports "main.py" which confuses KDE's window grouping (it matches
    # VaultPlay to other Python apps instead of the VaultPlay .desktop entry).
    sys.argv[0] = "vaultplay"

    from core import thread_guard
    thread_guard.install()   # track every QThread so shutdown can stop them all

    # Settings → Appearance → Master UI Scale: Qt's own scale factor, which
    # only takes effect before the QApplication exists (so: next start).
    # Multiplies any QT_SCALE_FACTOR the user already set themselves.
    try:
        from ui import scaling as _scaling
        _master = _scaling.master_env_factor()
        if abs(_master - 1.0) > 0.001:
            _cur = float(os.environ.get("QT_SCALE_FACTOR", "1") or 1)
            os.environ["QT_SCALE_FACTOR"] = f"{_cur * _master:.3f}"
            log.info("Master UI scale: QT_SCALE_FACTOR=%s", os.environ["QT_SCALE_FACTOR"])
    except Exception as _e:
        log.warning("Master UI scale not applied: %s", _e)

    import re
    from launch import profile_shortcut
    token = (sys.argv[2] if len(sys.argv) == 3 and sys.argv[1] == "--launch-profile"
             and re.fullmatch(r"[a-f0-9]{32}", sys.argv[2]) else None)
    app = QApplication(sys.argv)
    if token and profile_shortcut.forward(token):
        return
    app.aboutToQuit.connect(thread_guard.shutdown_all)
    from ui import scaling as _scaling_mod
    _scaling_mod.install()
    # in-app trailer player: free every libmpv instance before teardown
    def _stop_video_players():
        try:
            from ui.detail.video_player import shutdown_all as _vp_shutdown
            _vp_shutdown()
        except Exception:
            pass
    app.aboutToQuit.connect(_stop_video_players)
    app.setApplicationDisplayName("VaultPlay")
    # setDesktopFileName links this process to the .desktop file so KDE/
    # Wayland can match the taskbar entry, pinning, and icon. It must match
    # the .desktop file's name (minus extension) EXACTLY, case-sensitive:
    # the file is vaultplay.desktop, so this is "vaultplay".
    app.setDesktopFileName("vaultplay")
    # Window/taskbar icon for every window and dialog. Needed when running
    # from source (no installed launcher) and as a fallback everywhere else.
    app.setWindowIcon(_load_app_icon())
    app.setFont(QFont("DM Sans", 11))
    # The mouse wheel scrolls pages, never a dropdown/number box under it
    from ui import wheel_guard
    wheel_guard.install(app)

    # Snapshot the DB BEFORE anything can touch it this session. Skipped if
    # a backup was already taken within the last 6 hours so rapid restarts
    # don't rotate good backups out. Never raises.
    _log_phase("DB backup")
    dbsafety.backup_now("startup", min_interval_s=6 * 3600)

    _log_phase("DB init")
    db.init_db()

    _log_phase("MainWindow create")
    window = MainWindow()
    window.show()
    profile_shortcut.listen(window)
    if token and db.get_setting("first_run_complete", "false") == "true":
        from PyQt6.QtCore import QTimer
        QTimer.singleShot(0, lambda: profile_shortcut.launch(window, token))
    _log_phase("Window shown — entering event loop")

    code = app.exec()
    thread_guard.shutdown_all()
    # Leave without Python's normal teardown: freeing PyQt objects during
    # interpreter shutdown can segfault (sip_api_get_address). Everything has
    # been saved and the threads stopped by this point.
    try:
        logging.shutdown()
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    os._exit(code)


if __name__ == "__main__":
    main()
