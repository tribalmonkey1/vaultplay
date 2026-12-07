"""
ytdlp_support.py — yt-dlp for in-app trailer playback.

Two jobs:

1. resolve(url)  — turn a YouTube (or GOG, which is YouTube underneath) page
   URL into direct stream URLs the embedded mpv player can open: a video
   stream up to 1080p plus its separate audio stream (YouTube only serves
   >360p as split video/audio; mpv plays the pair together via
   `audio-files`). Steam trailers never come through here — their HLS/DASH
   URLs are already direct streams.

2. update()      — keep yt-dlp current without touching the AppImage.
   YouTube breaks yt-dlp every few months and the copy frozen inside an
   AppImage would go stale, so newer yt-dlp + yt-dlp-ejs wheels are
   downloaded from PyPI into a user-writable folder
   ($XDG_DATA_HOME/vaultplay/ytdlp) which takes precedence over the
   bundled copy. Wheels are pure Python zips — no pip needed, which matters
   because the AppImage runs on the host's python3 that may not have pip.

Since yt-dlp 2025.11.12 YouTube needs a JavaScript runtime (Deno, Node,
QuickJS) plus the yt-dlp-ejs package to solve its player challenges. The
AppImage bundles Deno in usr/bin; any of the others found on PATH also
work. js_runtimes() lists what was found and every resolve passes them in.

Resolution always runs yt-dlp in a SUBPROCESS: an update installed mid-
session is picked up by the very next resolve (no stale module cache), and
a hung extractor can be timed out and killed without freezing VaultPlay.
"""
from __future__ import annotations

import datetime
import hashlib
import importlib.util
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

PACKAGES = ("yt-dlp", "yt-dlp-ejs")          # PyPI names, updated together
_STATE_FILE = "installed.json"
AUTO_CHECK_DAYS = 3                           # background update check interval
RESOLVE_TIMEOUT = 90

_update_lock = threading.Lock()
_updated_this_session = False


class ResolveError(RuntimeError):
    """yt-dlp couldn't produce a playable stream for this URL."""


# ── Locations ────────────────────────────────────────────────────────────────

def user_lib_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME", "").strip() or os.path.expanduser("~/.local/share")
    return Path(base) / "vaultplay" / "ytdlp"


def activate_user_lib():
    """Put the user-updated yt-dlp ahead of the bundled one on sys.path.
    Called once from main.py before anything imports yt_dlp, so the
    in-process YouTube *search* in trailers.py uses the updated copy too."""
    d = user_lib_dir()
    if (d / "yt_dlp").is_dir():
        p = str(d)
        if p not in sys.path:
            sys.path.insert(0, p)


def _appdir_bin() -> Optional[str]:
    appdir = os.environ.get("APPDIR", "")
    return os.path.join(appdir, "usr", "bin") if appdir else None


def _which(name: str) -> Optional[str]:
    extra = [p for p in (_appdir_bin(), "/usr/local/bin", "/usr/bin", "/bin",
                         os.path.expanduser("~/.local/bin"),
                         os.path.expanduser("~/.deno/bin")) if p]
    path = os.pathsep.join([os.environ.get("PATH", "")] + extra)
    return shutil.which(name, path=path)


def js_runtimes() -> list:
    """[(name, path)] of JS runtimes yt-dlp can use, best first."""
    found = []
    for name, exe in (("deno", "deno"), ("node", "node"), ("quickjs", "qjs"),
                      ("quickjs", "quickjs")):
        p = _which(exe)
        if p and not any(n == name for n, _ in found):
            found.append((name, p))
    return found


# ── Versions ─────────────────────────────────────────────────────────────────

def _vtuple(v: str) -> tuple:
    out = []
    for part in str(v or "").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out)


def _read_state() -> dict:
    try:
        return json.loads((user_lib_dir().parent / "ytdlp_state.json").read_text())
    except (OSError, ValueError):
        return {}


def _write_state(state: dict):
    try:
        p = user_lib_dir().parent / "ytdlp_state.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(state, indent=1))
    except OSError as e:
        log.debug("ytdlp: couldn't save state: %s", e)


def _dist_version(dist: str, search_path: Optional[list] = None) -> Optional[str]:
    try:
        from importlib import metadata
        for d in metadata.distributions(path=search_path or sys.path):
            name = (d.metadata.get("Name") or "").lower().replace("_", "-")
            if name == dist:
                return d.version
    except Exception:
        pass
    return None


def installed_version() -> Optional[str]:
    """yt-dlp version resolve() will use (user copy, else bundled/system
    module, else the CLI), or None if there's no yt-dlp at all."""
    d = user_lib_dir()
    if (d / "yt_dlp").is_dir():
        v = _dist_version("yt-dlp", [str(d)])
        if v:
            return v
    v = _dist_version("yt-dlp", [p for p in sys.path if p != str(d)])
    if v:
        return v
    exe = _which("yt-dlp")
    if exe:
        try:
            out = subprocess.run([exe, "--version"], capture_output=True, text=True,
                                 timeout=20, env=_cli_env())
            return (out.stdout or "").strip() or None
        except Exception:
            pass
    return None


def status_text() -> str:
    """One line for Settings: version, where it comes from, JS runtime."""
    v = installed_version()
    if not v:
        where = "not installed"
    elif (user_lib_dir() / "yt_dlp").is_dir():
        where = f"{v} (auto-updated copy)"
    elif importlib.util.find_spec("yt_dlp") is not None:
        where = f"{v} (bundled)"
    else:
        where = f"{v} (system)"
    rts = js_runtimes()
    rt = rts[0][0].capitalize() if rts else "no JS runtime — YouTube may fail"
    return f"yt-dlp {where} · {rt}"


# ── Updating ─────────────────────────────────────────────────────────────────

def _pypi_latest(dist: str, session) -> tuple:
    """(version, wheel_url, sha256) of the newest py3 wheel on PyPI."""
    r = session.get(f"https://pypi.org/pypi/{dist}/json", timeout=20)
    r.raise_for_status()
    data = r.json()
    ver = data["info"]["version"]
    for f in data.get("urls") or []:
        if f.get("packagetype") == "bdist_wheel" and f["filename"].endswith("-none-any.whl"):
            return ver, f["url"], (f.get("digests") or {}).get("sha256", "")
    raise RuntimeError(f"no pure-Python wheel for {dist} {ver}")


def update(force: bool = False) -> tuple:
    """Install the newest yt-dlp + yt-dlp-ejs into user_lib_dir() if they're
    newer than what's in use (force: reinstall regardless).
    Returns (changed: bool, message: str). Never raises."""
    global _updated_this_session
    import requests
    with _update_lock:
        state = _read_state()
        state["checked_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        try:
            s = requests.Session()
            s.headers["User-Agent"] = "VaultPlay/1.0"
            latest = {dist: _pypi_latest(dist, s) for dist in PACKAGES}
            cur = installed_version()
            ejs_ok = ((user_lib_dir() / "yt_dlp_ejs").is_dir()
                      or importlib.util.find_spec("yt_dlp_ejs") is not None)
            if not force and cur and ejs_ok and _vtuple(cur) >= _vtuple(latest["yt-dlp"][0]):
                _write_state(state)
                return False, f"yt-dlp {cur} is already the newest"
            target = user_lib_dir()
            target.parent.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix="ytdlp.", dir=target.parent))
            try:
                for dist, (ver, url, sha) in latest.items():
                    r = s.get(url, timeout=120)
                    r.raise_for_status()
                    blob = r.content
                    if sha and hashlib.sha256(blob).hexdigest() != sha:
                        raise RuntimeError(f"{dist} download failed its checksum")
                    whl = staging / "pkg.whl"
                    whl.write_bytes(blob)
                    with zipfile.ZipFile(whl) as z:
                        for name in z.namelist():
                            # wheels are flat package trees; refuse anything odd
                            if name.startswith("/") or ".." in Path(name).parts:
                                raise RuntimeError(f"bad path in {dist} wheel: {name}")
                        z.extractall(staging / "lib")
                    whl.unlink()
                # swap in atomically-ish: old → .old, new → target
                old = target.with_name("ytdlp.old")
                shutil.rmtree(old, ignore_errors=True)
                if target.exists():
                    target.rename(old)
                (staging / "lib").rename(target)
                shutil.rmtree(old, ignore_errors=True)
            finally:
                shutil.rmtree(staging, ignore_errors=True)
            state["installed"] = {d: v[0] for d, v in latest.items()}
            _write_state(state)
            _updated_this_session = True
            msg = f"Updated yt-dlp to {latest['yt-dlp'][0]}"
            log.info("ytdlp: %s", msg)
            return True, msg
        except Exception as e:
            _write_state(state)
            log.warning("ytdlp: update failed: %s", e)
            return False, f"Update failed: {e}"


def update_due() -> bool:
    last = _read_state().get("checked_at")
    try:
        when = datetime.datetime.fromisoformat(last) if last else None
    except ValueError:
        when = None
    return when is None or datetime.datetime.now() - when >= datetime.timedelta(days=AUTO_CHECK_DAYS)


def auto_update_enabled() -> bool:
    try:
        import db
        return db.get_setting("ytdlp_auto_update", "true") == "true"
    except Exception:
        return True


def maybe_update_in_background():
    """Kick off a quiet update check if one is due (and allowed)."""
    if not auto_update_enabled() or not update_due() or _update_lock.locked():
        return
    threading.Thread(target=update, name="ytdlp-update", daemon=True).start()


# ── Resolving ────────────────────────────────────────────────────────────────

def is_resolvable(url: str) -> bool:
    """URLs that need yt-dlp (anything that isn't already a media stream)."""
    base = (url or "").split("?", 1)[0].lower()
    if base.endswith((".m3u8", ".mpd", ".mp4", ".webm", ".mkv", ".mov")):
        return False
    return base.startswith(("http://", "https://"))


def _cli_env() -> dict:
    from utils import clean_subprocess_env
    return clean_subprocess_env()


def _command() -> tuple:
    """(argv prefix, env) for running yt-dlp, or (None, None)."""
    d = user_lib_dir()
    have_user = (d / "yt_dlp").is_dir()
    if have_user or importlib.util.find_spec("yt_dlp") is not None:
        env = dict(os.environ)
        # VaultPlay's own source dir is left out so none of its modules
        # (utils.py, metadata.py, ...) can shadow something yt-dlp imports.
        own = os.path.dirname(os.path.abspath(__file__))
        paths = ([str(d)] if have_user else []) + [
            p for p in sys.path if p and os.path.abspath(p) != own]
        env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(paths))
        return [sys.executable, "-m", "yt_dlp"], env
    exe = _which("yt-dlp")
    if exe:
        return [exe], _cli_env()
    return None, None


def _format_spec(max_height: int) -> str:
    h = int(max_height)
    # H.264 first (cheapest to decode in software), then anything ≤ h, then
    # a combined stream as the last resort.
    return (f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]/"
            f"bv*[height<={h}]+ba/b[height<={h}]/b")


def _run_resolve(url: str, max_height: int) -> dict:
    prefix, env = _command()
    if prefix is None:
        raise ResolveError("yt-dlp isn't installed")
    args = prefix + ["-J", "--no-playlist", "--no-warnings", "--no-progress",
                     "-f", _format_spec(max_height)]
    for name, path in js_runtimes():
        args += ["--js-runtimes", f"{name}:{path}"]
    args.append(url)
    try:
        proc = subprocess.run(args, capture_output=True, text=True,
                              timeout=RESOLVE_TIMEOUT, env=env,
                              cwd=tempfile.gettempdir())
    except subprocess.TimeoutExpired:
        raise ResolveError("yt-dlp timed out")
    if proc.returncode != 0 or not (proc.stdout or "").strip().startswith("{"):
        lines = [ln for ln in (proc.stderr or "").strip().splitlines() if ln.strip()]
        err = next((ln for ln in reversed(lines) if "ERROR" in ln), lines[-1] if lines else "")
        log.info("ytdlp: resolve failed for %s: %s", url, err)
        raise ResolveError(short_error(err) or f"yt-dlp exited {proc.returncode}")
    info = json.loads(proc.stdout)
    return _streams_from_info(info)


def short_error(err: str) -> str:
    """yt-dlp's one-line ERROR text, trimmed to something fit for the UI."""
    import re
    e = re.sub(r"^ERROR:\s*", "", (err or "").strip())
    e = re.sub(r"^\[[^\]]+\]\s*[\w-]+:\s*", "", e)          # "[youtube] id: "
    for cut in (" (caused by", "; please report", " please report"):
        if cut in e:
            e = e.split(cut, 1)[0]
    e = e.rstrip(" ;.")
    return (e[:157] + "…") if len(e) > 160 else e


def _streams_from_info(info: dict) -> dict:
    """{"video", "audio" (or None), "headers", "title"} from yt-dlp -J output."""
    req = info.get("requested_formats") or []
    video = audio = None
    headers = {}
    if req:
        for f in req:
            if (f.get("vcodec") or "none") != "none" and video is None:
                video = f
            elif (f.get("acodec") or "none") != "none" and audio is None:
                audio = f
        if video is None and req:
            video = req[0]
    else:
        video = info
    if not video or not video.get("url"):
        raise ResolveError("yt-dlp returned no stream URL")
    headers.update(video.get("http_headers") or info.get("http_headers") or {})
    return {
        "video": video["url"],
        "audio": audio.get("url") if audio and audio is not video else None,
        "headers": headers,
        "title": info.get("title") or "",
        "height": video.get("height"),
    }


def resolve(url: str, max_height: int = 1080) -> dict:
    """Direct stream URLs for a YouTube/GOG trailer. On failure, updates
    yt-dlp once per session (YouTube breakage is the usual cause) and
    retries. Raises ResolveError with a short human message."""
    if auto_update_enabled():
        maybe_update_in_background()
    try:
        return _run_resolve(url, max_height)
    except ResolveError as first:
        if not auto_update_enabled() or _updated_this_session:
            raise
        log.info("ytdlp: resolve failed (%s) — trying a yt-dlp update", first)
        changed, _msg = update()
        if not changed:
            raise
        return _run_resolve(url, max_height)
