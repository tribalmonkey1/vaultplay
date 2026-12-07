"""
mpv_loader.py — import python-mpv against a libmpv that actually exists.

python-mpv locates libmpv with ctypes.util.find_library('mpv'), which only
searches the system's linker paths — it can never see the copy bundled in
the AppImage (usr/lib). load() tries, in order:

  1. $VAULTPLAY_LIBMPV            explicit override (a full .so path)
  2. the system libmpv            newest codecs, matches the host's libs
  3. the AppImage's bundled copy  $APPDIR/usr/lib/libmpv.so.*

For each candidate, find_library is pointed at that exact file just for the
duration of `import mpv`. The first one that imports wins; get() returns the
module (or None) and error() says why nothing worked.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import glob
import logging
import os
import sys

log = logging.getLogger(__name__)

_mpv = None
_tried = False
_error = ""
_lib_path = ""


def _candidates() -> list:
    out = []
    env = os.environ.get("VAULTPLAY_LIBMPV", "").strip()
    if env:
        out.append(env)
    try:
        sys_lib = ctypes.util.find_library("mpv")    # runs ldconfig/gcc
    except Exception:
        sys_lib = None
    if sys_lib:
        out.append(sys_lib)
    appdir = os.environ.get("APPDIR", "")
    if appdir:
        out += sorted(glob.glob(os.path.join(appdir, "usr", "lib", "libmpv.so.*")),
                      reverse=True)
    return list(dict.fromkeys(out))


def get():
    """The python-mpv module, or None if no usable libmpv was found."""
    global _mpv, _tried, _error, _lib_path
    if _tried:
        return _mpv
    _tried = True
    errors = []
    real_find = ctypes.util.find_library
    for path in _candidates():
        try:
            if os.sep in path:
                ctypes.CDLL(path, mode=getattr(os, "RTLD_GLOBAL", 0))
            ctypes.util.find_library = (
                lambda name, _p=path, _f=real_find: _p if name == "mpv" else _f(name))
            sys.modules.pop("mpv", None)
            import mpv  # noqa: F401  (python-mpv)
            _mpv = mpv
            _lib_path = path
            log.info("mpv_loader: using libmpv %s", path)
            break
        except Exception as e:      # OSError (lib), AttributeError (too old), ImportError
            errors.append(f"{path}: {e}")
            sys.modules.pop("mpv", None)
        finally:
            ctypes.util.find_library = real_find
    if _mpv is None:
        if not _candidates():
            _error = "libmpv not found"
        else:
            _error = "; ".join(errors)[:400] or "libmpv not found"
        try:
            import mpv  # noqa: F401
        except ImportError:
            _error = "python-mpv not installed"
        except Exception:
            pass
        sys.modules.pop("mpv", None)
        log.warning("mpv_loader: in-app video unavailable — %s", _error)
    return _mpv


def describe() -> str:
    """Which libmpv in-app playback will use — WITHOUT loading it (for the
    Settings status line; loading pulls in ~200 libraries)."""
    appdir = os.environ.get("APPDIR", "")
    if _tried:
        if _mpv is None:
            return "libmpv failed to load — trailers open externally"
        return "libmpv ✓ (bundled)" if appdir and _lib_path.startswith(appdir) \
            else "libmpv ✓ (system)"
    c = _candidates()
    if not c:
        return "libmpv missing — trailers open in an external player"
    return "libmpv ✓ (bundled)" if appdir and c[0].startswith(appdir) else "libmpv ✓ (system)"


def available() -> bool:
    return get() is not None


def error() -> str:
    get()
    return _error


def library_path() -> str:
    get()
    return _lib_path
