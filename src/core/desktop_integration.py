"""
desktop_integration.py — "Add to application menu" for the AppImage build.

An AppImage never registers itself with the desktop. This module does what
tools like Gear Lever / AppImageLauncher do, but only for VaultPlay and only
when the user asks (Settings → About):

  * write  $XDG_DATA_HOME/applications/vaultplay.desktop  (Exec = this AppImage)
  * copy   the bundled icons into $XDG_DATA_HOME/icons/hicolor/<size>/apps/
  * refresh the desktop / icon caches (best effort, detached)

The file name "vaultplay.desktop" matches QApplication.setDesktopFileName()
in main.py, so KDE/GNOME tie the running window to this entry.

Self-update (update_check.launch_self_update) replaces the AppImage in place,
so an entry written once stays valid across updates. If the user MOVES the
AppImage, status() reports "stale" and the About page offers to repair it.

Nothing here runs on its own and nothing here raises: every public function
returns (ok, message) or a plain status value.
"""
import logging
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Optional, Tuple

from core.paths import asset_dirs
from core.utils import clean_subprocess_env

log = logging.getLogger(__name__)

APP_ID   = "vaultplay"
APP_NAME = "VaultPlay"
ICON_SIZES = (16, 32, 48, 128, 256)
_MARKER  = "X-VaultPlay-Managed=true"

# status() values
NOT_APPIMAGE = "not_appimage"   # running from source — feature unavailable
NOT_INSTALLED = "not_installed"
INSTALLED    = "installed"      # entry exists and points at this AppImage
STALE        = "stale"          # entry exists but points somewhere else


# ── Paths ─────────────────────────────────────────────────────────────────────

def _data_home() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    return Path(xdg) if xdg else Path.home() / ".local" / "share"


def desktop_file_path() -> Path:
    return _data_home() / "applications" / f"{APP_ID}.desktop"


def _icon_dest(size: int) -> Path:
    return _data_home() / "icons" / "hicolor" / f"{size}x{size}" / "apps" / f"{APP_ID}.png"


def current_appimage() -> Optional[str]:
    """Path of the running .AppImage file (the runtime sets $APPIMAGE)."""
    p = os.environ.get("APPIMAGE", "").strip()
    return p or None


def _bundled_icon(size: int) -> Optional[Path]:
    """Find the icon for `size` inside the mounted AppImage ($APPDIR)."""
    appdir = os.environ.get("APPDIR", "").strip()
    candidates = []
    if appdir:
        candidates.append(Path(appdir) / "usr/share/icons/hicolor" / f"{size}x{size}" / "apps" / f"{APP_ID}.png")
    roots = asset_dirs()
    candidates.extend(root / f"icon_{size}.png" for root in roots)
    if size == 256:
        if appdir:
            candidates.extend((Path(appdir) / "usr/bin/assets/icon.png", Path(appdir) / f"{APP_ID}.png"))
        candidates.extend(root / "icon.png" for root in roots)
    for c in candidates:
        if c.is_file():
            return c
    return None


# ── .desktop Exec quoting (Desktop Entry Spec, "The Exec key") ───────────────

def _quote_exec_arg(path: str) -> str:
    """Quote one Exec argument. Inside double quotes, ", `, $ and \\ must be
    backslash-escaped; then the whole value is a 'string' whose own escaping
    turns each backslash into two. A literal % must be written %%."""
    inner = "".join("\\" + ch if ch in '"`$\\' else ch for ch in path)
    inner = inner.replace("\\", "\\\\").replace("%", "%%")
    return f'"{inner}"'


def _unquote_exec_arg(value: str) -> str:
    """Inverse of _quote_exec_arg for the first argument of an Exec line."""
    value = value.strip()
    if not value.startswith('"'):
        return value.split(" ", 1)[0].replace("%%", "%")
    out, i = [], 1
    s = value.replace("\\\\", "\\")          # undo string-level escaping
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s):
            out.append(s[i + 1]); i += 2; continue
        if ch == '"':
            break
        out.append(ch); i += 1
    return "".join(out).replace("%%", "%")


def game_exec_line(command: str) -> str:
    """Exec takes argv with desktop-entry escaping, not a shell command."""
    return " ".join(_quote_exec_arg(token) for token in shlex.split(command))


def game_shell_command(line: str) -> str:
    """Read our quoted argv format when re-adopting a game shortcut."""
    args = re.findall(r'"(?:[^"\\]|\\.)*"', line)
    if " ".join(args) != line:
        raise ValueError("Invalid VaultPlay shortcut arguments")
    return shlex.join(_unquote_exec_arg(arg) for arg in args)


def _read_entry() -> dict:
    """Parse the [Desktop Entry] group of our .desktop file (keys → values)."""
    try:
        text = desktop_file_path().read_text(encoding="utf-8")
    except OSError:
        return {}
    entry, in_group = {}, False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            in_group = (line == "[Desktop Entry]")
            continue
        if in_group and "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            entry[k.strip()] = v.strip()
    return entry


def installed_exec_target() -> Optional[str]:
    """The AppImage path the existing menu entry launches, or None."""
    exec_line = _read_entry().get("Exec")
    return _unquote_exec_arg(exec_line) if exec_line else None


def _same_file(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.realpath(a) == os.path.realpath(b)


def status() -> str:
    appimage = current_appimage()
    if not appimage:
        return NOT_APPIMAGE
    if not desktop_file_path().is_file():
        return NOT_INSTALLED
    target = installed_exec_target()
    if target and _same_file(target, appimage) and _icon_ok():
        return INSTALLED
    return STALE                      # moved AppImage, or an icon that won't resolve


def _icon_ok() -> bool:
    """The entry's Icon= is a file that exists (entries written before 0.6.1
    used the bare name, which KDE could fail to resolve — those get offered a
    repair)."""
    icon = _read_entry().get("Icon", "")
    return bool(icon) and os.path.isabs(icon) and os.path.isfile(icon)


# ── Install / remove ──────────────────────────────────────────────────────────

def _icon_value() -> str:
    """The Icon= value: the full path of the largest icon installed under
    ~/.local/share/icons — not the bare name "vaultplay". With a bare name the
    desktop has to find it through the icon theme (and its caches); when that
    lookup fails, KDE's task bar shows NO icon for the window instead of the
    one the app sets itself. A full path always resolves, and it lives outside
    the AppImage's temporary mount, so it survives updates and restarts."""
    for size in sorted(ICON_SIZES, reverse=True):
        p = _icon_dest(size)
        if p.is_file():
            return str(p)
    return APP_ID


def _desktop_text(appimage: str) -> str:
    return (
        "[Desktop Entry]\n"
        f"Name={APP_NAME}\n"
        "Comment=NAS Game Launcher — browse, manage and install your PC game library\n"
        f"Exec={_quote_exec_arg(appimage)} %U\n"
        f"TryExec={appimage}\n"
        f"Icon={_icon_value()}\n"
        "Type=Application\n"
        "Categories=Game;\n"
        "Keywords=games;launcher;nas;wine;library;\n"
        "StartupWMClass=VaultPlay\n"
        "Terminal=false\n"
        f"{_MARKER}\n"
    )


def _refresh_caches() -> None:
    """Best-effort, detached: nothing waits on these and a missing tool is fine."""
    apps_dir  = str(desktop_file_path().parent)
    icon_root = str(_data_home() / "icons" / "hicolor")
    cmds = [
        ["update-desktop-database", apps_dir],
        ["gtk-update-icon-cache", "-f", "-t", icon_root],
        ["kbuildsycoca6"],
        ["kbuildsycoca5"],
        ["xdg-desktop-menu", "forceupdate"],
    ]
    env = clean_subprocess_env()
    for cmd in cmds:
        if not shutil.which(cmd[0]):
            continue
        try:
            subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        except OSError as e:
            log.debug("cache refresh %s failed: %s", cmd[0], e)


def install() -> Tuple[bool, str]:
    """Create (or repair) the menu entry for the running AppImage."""
    appimage = current_appimage()
    if not appimage:
        return False, "Not running from an AppImage."
    if not os.path.isfile(appimage):
        return False, f"AppImage not found at {appimage}."

    copied = 0
    for size in ICON_SIZES:
        src = _bundled_icon(size)
        if not src:
            continue
        dest = _icon_dest(size)
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
            copied += 1
        except OSError as e:
            log.warning("Could not install %dpx icon: %s", size, e)

    path = desktop_file_path()
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(_desktop_text(appimage), encoding="utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)            # atomic: never a half-written entry
    except OSError as e:
        try:
            tmp.unlink()
        except OSError:
            pass
        return False, f"Could not write {path}: {e}"

    _refresh_caches()
    log.info("Desktop entry written: %s (Exec=%s, %d icon sizes)", path, appimage, copied)
    msg = "Added to your application menu."
    if not copied:
        msg += " (No bundled icon was found, so the entry may show a generic icon.)"
    return True, msg


def uninstall() -> Tuple[bool, str]:
    """Remove the menu entry and the icons this feature installs."""
    path = desktop_file_path()
    entry = _read_entry()
    # Only delete a vaultplay.desktop that is recognisably ours (written here,
    # by scripts/install_local.sh, or by an AppImage integrator for VaultPlay).
    if path.exists() and entry and entry.get("Name") != APP_NAME:
        return False, f"{path} doesn't look like a VaultPlay entry — left it alone."
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as e:
        return False, f"Could not remove {path}: {e}"
    for size in ICON_SIZES:
        try:
            _icon_dest(size).unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            log.debug("Could not remove %dpx icon: %s", size, e)
    _refresh_caches()
    log.info("Desktop entry removed: %s", path)
    return True, "Removed from your application menu."
