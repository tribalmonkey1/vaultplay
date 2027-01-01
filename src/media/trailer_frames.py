"""
trailer_frames.py — a real still for trailers whose thumbnail is black.

Steam's 'thumbnail' for a movie is often its very first frame, and trailers
usually open on black (fade-in, logo card), so the gallery showed a black
tile and a black preview. frame_for(url) grabs a frame from partway into
the video itself with a throw-away, invisible libmpv (vo=image writes one
JPEG and quits), trying later positions if that one is dark too, and caches
the result in $VAULTPLAY_CACHE_DIR/trailer_frames/ so it's only done once
per trailer. Blocking — call it from a worker thread.

Only direct streams (Steam HLS/DASH/mp4) are handled; YouTube/GOG trailers
have proper YouTube thumbnails.
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

POSITIONS = ("30%", "50%", "15%", "70%")
DARK_MEAN = 32           # average luminance (0-255) below this = "black frame"
_lock = threading.Lock()  # one extraction at a time (each is a libmpv instance)
_failed: set = set()      # urls that couldn't be grabbed this session


def is_dark(image) -> bool:
    """True if a QImage/QPixmap is (nearly) black — mean luminance of a
    tiny downscale, so fade-in frames and letterboxed black cards count."""
    try:
        from PyQt6.QtGui import QImage, QPixmap
        from PyQt6.QtCore import Qt
        img = image.toImage() if isinstance(image, QPixmap) else image
        if img is None or img.isNull():
            return True
        small = img.scaled(32, 18, Qt.AspectRatioMode.IgnoreAspectRatio,
                           Qt.TransformationMode.SmoothTransformation
                           ).convertToFormat(QImage.Format.Format_RGB32)
        total = 0
        for y in range(small.height()):
            for x in range(small.width()):
                c = small.pixel(x, y)
                total += (299 * ((c >> 16) & 255) + 587 * ((c >> 8) & 255) + 114 * (c & 255)) // 1000
        return total / (small.width() * small.height()) < DARK_MEAN
    except Exception:
        return False


def _cache_dir() -> Path:
    base = os.environ.get("VAULTPLAY_CACHE_DIR") or os.path.expanduser("~/.config/vaultplay/cache")
    return Path(base) / "trailer_frames"


def cached_path(url: str) -> Path:
    key = hashlib.sha1((url or "").split("?", 1)[0].encode("utf-8", "replace")).hexdigest()
    return _cache_dir() / f"{key}.jpg"


def frame_for(url: str, timeout: float = 25.0) -> Optional[str]:
    """Path of a cached, non-dark still from the trailer at `url`, or None."""
    if not url:
        return None
    from storage import shared_library
    shared = shared_library.cached(url, "frames")
    if shared:
        return shared
    out = cached_path(url)
    if out.is_file():
        return str(out)
    if url in _failed:
        return None
    from media import mpv_loader
    m = mpv_loader.get()
    if m is None:
        return None
    with _lock:
        if out.is_file():
            return str(out)
        from PyQt6.QtGui import QImage
        best = None
        tmp = Path(tempfile.mkdtemp(prefix="vp-frame-"))
        try:
            for i, pos in enumerate(POSITIONS):
                d = tmp / str(i)
                d.mkdir()
                player = None
                try:
                    player = m.MPV(vo="image", ao="null", aid="no", sid="no",
                                   start=pos, frames=1, hr_seek="yes",
                                   vo_image_format="jpg", vo_image_outdir=str(d),
                                   ytdl=False, idle="yes", keep_open="no",
                                   terminal=False, input_default_bindings=False,
                                   osc=False, hwdec="no", cache="yes")
                    player.play(url)
                    player.wait_for_playback(timeout=timeout)
                except Exception as e:
                    log.debug("trailer_frames: %s at %s: %s", url, pos, e)
                finally:
                    if player is not None:
                        try:
                            player.terminate()
                        except Exception:
                            pass
                files = sorted(d.glob("*.jpg"))
                if not files:
                    continue
                if best is None:
                    best = files[0]          # dark is still better than nothing
                if not is_dark(QImage(str(files[0]))):
                    best = files[0]
                    break
            if best is None:
                _failed.add(url)
                return None
            try:
                shared = shared_library.materialize(url, "frames", lambda path: shutil.copyfile(best, path))
            except OSError:
                return None
            if shared:
                return shared
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(best), str(out))
            return str(out)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
