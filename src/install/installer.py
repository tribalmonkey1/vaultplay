"""
installer.py — Game installation engine for VaultPlay

Three install flows based on install_tag:
  'installer' — extract archive → run setup.exe via Wine prefix
  'iso'       — extract archive → mount ISO → run setup.exe via Wine prefix → unmount
  'portable'  — extract archive → move files to chosen game_path →
                create Wine prefix → generate .desktop (direct or script wrapper)

Wine prefix path: ~/.local/share/wineprefixes/<name>
"""


from core.utils import clean_subprocess_env as _clean_subprocess_env
import os
import re
import shlex
import shutil
import subprocess
import logging
import tempfile
import time
from pathlib import Path
from typing import Optional, Callable

import db
from install.install_files import put_folder
from library import scanner

log = logging.getLogger(__name__)

_WINE_PREFIX_ROOT_DEFAULT = Path.home() / ".local" / "share" / "wineprefixes"


def _build_wine_env(wine_bin: str, prefix_path: Path) -> dict:
    """
    Build the environment dict for a Wine/Proton subprocess call.
    For plain wine/wine64: just set WINEPREFIX.
    For Proton: set STEAM_COMPAT_DATA_PATH to prefix_path (Proton creates
    pfx/ inside it), and set WINEPREFIX to prefix_path/pfx/.
    """
    is_proton = Path(wine_bin).name == "proton"

    if is_proton:
        wineprefix = str(prefix_path / "pfx")
    else:
        wineprefix = str(prefix_path)

    env = {**os.environ, "WINEPREFIX": wineprefix}

    if is_proton:
        proton_dir = Path(wine_bin).parent
        env.update({
            "STEAM_COMPAT_DATA_PATH":           str(prefix_path),
            "STEAM_COMPAT_CLIENT_INSTALL_PATH": _find_steam_root(),
            "PROTON_LOG":                       "0",
            "PROTON_DIR":                       str(proton_dir),
        })
        log.info("Proton env: STEAM_COMPAT_DATA_PATH=%s  WINEPREFIX=%s",
                 prefix_path, wineprefix)

    return env


def _find_steam_root() -> str:
    """Return the Steam installation root, or a safe default."""
    candidates = [
        Path.home() / ".steam" / "steam",
        Path.home() / ".steam" / "root",
        Path.home() / ".local" / "share" / "Steam",
    ]
    for p in candidates:
        if p.exists():
            return str(p)
    return str(Path.home() / ".steam" / "steam")


def _resolve_wine_bin(version_path: str) -> str:
    """
    Given a Proton/Wine installation directory (as returned by
    protondb.get_version_path()), find the actual executable to invoke.

    Proton directories contain a 'proton' script at their root.
    GE-Proton and Lutris Wine builds expose wine/wine64 under bin/ or
    files/bin/ or dist/bin/. Falls back to system 'wine' if nothing found.
    """
    if not version_path or version_path == "wine":
        return "wine"
    from launch.protondb import runner_executable
    runner = runner_executable(Path(version_path))
    if runner:
        return str(runner)
    log.warning("Could not find executable in %s — falling back to system wine",
                version_path)
    return "wine"


def _wine_prefix_root() -> Path:
    """Read the wine prefix root from settings, falling back to the standard path."""
    try:
        s = db.get_setting("wine_prefix_root", "")
        if s:
            p = Path(s).expanduser()
            p.mkdir(parents=True, exist_ok=True)
            return p
    except Exception:
        log.debug("_wine_prefix_root: ignored error", exc_info=True)
    _WINE_PREFIX_ROOT_DEFAULT.mkdir(parents=True, exist_ok=True)
    return _WINE_PREFIX_ROOT_DEFAULT

COMMON_REDISTS = [
    "vcrun2005", "vcrun2008", "vcrun2010", "vcrun2012",
    "vcrun2013", "vcrun2015", "vcrun2017", "vcrun2019", "vcrun2022",
    "dotnet35", "dotnet40", "dotnet45", "dotnet452", "dotnet46", "dotnet471", "dotnet48",
    "dotnet6", "dotnet7", "dotnet8", "xna31", "xna40",
    "d3dx9", "d3dx10", "d3dx11_43", "d3dcompiler_47",
    "d3dcompiler_43", "d3dcompiler_46", "xaudio29", "xinput",
    "xact", "physx", "openal",
]


# Old verb names that never existed in winetricks -> the real ones. Applied
# when reading stored/detected redist lists so older records keep working.
REDIST_ALIASES = {"d3dx11": "d3dx11_43"}


def normalize_redists(verbs) -> list:
    out = []
    for v in verbs or []:
        v = REDIST_ALIASES.get(v, v)
        if v not in out:
            out.append(v)
    return out


def _winetricks_prefix(prefix_path: Path) -> Path:
    """The directory winetricks must target: Proton keeps its real Wine
    prefix in <prefix_path>/pfx, plain Wine uses prefix_path itself."""
    pfx = Path(prefix_path) / "pfx"
    return pfx if (pfx / "system.reg").exists() else Path(prefix_path)


def _store_redist_result(game_id: int, requested, failed):
    try:
        db.update_install_fields(
            game_id,
            redists=normalize_redists(requested),
            redists_failed=normalize_redists(failed))
    except Exception as e:
        log.warning("Could not store redist result for game %s: %s", game_id, e)


def _game_engine(game) -> Optional[str]:
    """Optional engine metadata. Per-game manual selections take precedence."""
    try:
        return game["engine"]
    except (IndexError, KeyError, TypeError):
        return None


def make_prefix_name(folder_name: str) -> str:
    name = folder_name.lower()
    name = re.sub(r"[^a-z0-9]+", "_", name)
    return name.strip("_")


# ── Extraction ────────────────────────────────────────────────────────────────

def _extract_7z(archive_path: Path, dest: Path, progress_cb=None) -> bool:
    """
    Extract a .7z archive.
    Tries the system 7z binary first (real progress bar, handles all methods).
    Falls back to py7zr if the binary isn't installed.
    """
    import shutil as _shutil
    binary = _shutil.which("7z") or _shutil.which("7za") or _shutil.which("7zz")
    if binary:
        return _extract_7z_binary(archive_path, dest, progress_cb, binary)

    # No system binary — fall back to py7zr (no progress, but works)
    log.warning("7z binary not found — falling back to py7zr (no progress bar). "
                "Install p7zip for progress: sudo pacman -S p7zip")
    return _extract_7z_py7zr(archive_path, dest, progress_cb)


def _extract_7z_binary(archive_path: Path, dest: Path,
                       progress_cb=None, binary: str = "7z") -> bool:
    """
    Extract using the system 7z binary.
    Progress is estimated by watching the output directory grow relative to
    the archive's uncompressed size (from 7z l), since piped -bsp1 output
    is unreliable in some terminal/pipe configurations.
    """
    import threading

    if progress_cb:
        progress_cb("Extracting", 0, f"Extracting {archive_path.name}…")

    # Get uncompressed size from 7z list output for progress estimation
    uncompressed_bytes = 0
    try:
        list_result = subprocess.run(
            [binary, "l", str(archive_path)],
            capture_output=True, text=True, timeout=30
        )
        # Last summary line looks like: "   123456789   87654321  12 files"
        import re as _re
        for line in reversed(list_result.stdout.splitlines()):
            m = _re.search(r"^\s+(\d+)\s+\d+\s+\d+", line)
            if m:
                uncompressed_bytes = int(m.group(1))
                break
    except Exception:
        log.debug("_extract_7z_binary: ignored error", exc_info=True)

    # Start extraction in subprocess
    proc = subprocess.Popen(
        [binary, "x", "-y", f"-o{dest}", str(archive_path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )

    # Poll output directory size in a background thread for progress
    stop_polling = threading.Event()

    def poll_progress():
        last_pct = 0
        while not stop_polling.is_set():
            if uncompressed_bytes > 0 and dest.exists():
                try:
                    current = sum(
                        f.stat().st_size
                        for f in dest.rglob("*") if f.is_file()
                    )
                    pct = min(99, int(current / uncompressed_bytes * 100))
                    if pct != last_pct and progress_cb:
                        last_pct = pct
                        mb_done = current // 1024 // 1024
                        mb_total = uncompressed_bytes // 1024 // 1024
                        progress_cb("Extracting", pct,
                                    f"Extracting… {mb_done} MB / {mb_total} MB")
                except Exception:
                    pass
            stop_polling.wait(timeout=0.5)

    poll_thread = threading.Thread(target=poll_progress, daemon=True)
    if uncompressed_bytes > 0:
        poll_thread.start()

    proc.wait()
    stop_polling.set()
    if uncompressed_bytes > 0:
        poll_thread.join(timeout=2)

    if proc.returncode == 0:
        if progress_cb:
            progress_cb("Extracting", 100, "Extraction complete.")
        return True

    stderr_out = proc.stderr.read() if proc.stderr else ""
    log.error("7z exited with code %d for %s: %s",
              proc.returncode, archive_path, stderr_out[:300])
    return False


def _extract_7z_py7zr(archive_path: Path, dest: Path, progress_cb=None) -> bool:
    """Extract using py7zr. No progress — just a spinner at 0% until done."""
    try:
        import py7zr
        if progress_cb:
            progress_cb("Extracting", 0, f"Extracting {archive_path.name}…")
        with py7zr.SevenZipFile(str(archive_path), mode="r") as z:
            z.extractall(path=str(dest))
        if progress_cb:
            progress_cb("Extracting", 100, "Extraction complete.")
        return True
    except Exception as e:
        log.error("py7zr extraction failed: %s", e)
        return False


def _extract_rar(archive_path: Path, dest: Path, progress_cb=None) -> bool:
    try:
        import rarfile
        with rarfile.RarFile(str(archive_path)) as rf:
            names = rf.namelist()
            for i, name in enumerate(names):
                rf.extract(name, str(dest))
                if progress_cb:
                    progress_cb("Extracting", int((i + 1) / len(names) * 100),
                                f"Extracting {name}…")
        return True
    except Exception:
        try:
            result = subprocess.run(
                ["unrar", "x", "-y", str(archive_path), str(dest)],
                capture_output=True
            )
            return result.returncode == 0
        except FileNotFoundError:
            log.error("unrar not found. Install with: sudo pacman -S unrar")
            return False


def _extract_zip(archive_path: Path, dest: Path, progress_cb=None) -> bool:
    try:
        import zipfile
        with zipfile.ZipFile(str(archive_path)) as z:
            names = z.namelist()
            for i, name in enumerate(names):
                z.extract(name, str(dest))
                if progress_cb:
                    progress_cb("Extracting", int((i + 1) / len(names) * 100),
                                f"Extracting {name}…")
        return True
    except Exception as e:
        log.error("ZIP extraction failed: %s", e)
        return False


def extract_archive(nas_path: str, archive_name: str, file_type: str,
                    dest: Path, progress_cb=None) -> bool:
    dest.mkdir(parents=True, exist_ok=True)
    archive_path = Path(nas_path) / archive_name
    if file_type == "7zip":
        return _extract_7z(archive_path, dest, progress_cb)
    elif file_type == "rar":
        return _extract_rar(archive_path, dest, progress_cb)
    elif file_type == "zip":
        return _extract_zip(archive_path, dest, progress_cb)
    return False


# ── ISO mounting ──────────────────────────────────────────────────────────────

def _find_iso(search_root: Path) -> Optional[Path]:
    for p in search_root.rglob("*.iso"):
        return p
    return None


def _find_existing_mount(iso_path: Path) -> tuple[Optional[Path], str]:
    """
    Check if this ISO is already mounted (leftover from a previous failed attempt).
    Returns (mount_point, loop_dev) if found, (None, "") otherwise.
    Parses /proc/mounts for a loop device backed by this file.
    """
    try:
        iso_str = str(iso_path.resolve())
        # Find loop device backed by this file
        loop_dev = None
        lo_dir = Path("/sys/block")
        for entry in lo_dir.iterdir():
            if not entry.name.startswith("loop"):
                continue
            backing = entry / "loop" / "backing_file"
            try:
                if backing.read_text().strip() == iso_str:
                    loop_dev = f"/dev/{entry.name}"
                    break
            except OSError:
                continue

        if not loop_dev:
            return None, ""

        # Find where it's mounted
        with open("/proc/mounts") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2 and parts[0] == loop_dev:
                    return Path(parts[1]), loop_dev
                # Also check partition suffixes (loop0p1 etc.)
                if len(parts) >= 2 and parts[0].startswith(loop_dev):
                    return Path(parts[1]), loop_dev
    except Exception as e:
        log.debug("_find_existing_mount error: %s", e)
    return None, ""


def mount_iso_udisks(iso_path: Path) -> tuple[Optional[Path], str]:
    """Returns (mount_point, loop_dev) or (None, "")."""
    # Reuse an existing mount if the ISO is already attached
    existing_mp, existing_loop = _find_existing_mount(iso_path)
    if existing_mp and existing_mp.exists():
        log.info("ISO already mounted at %s (loop %s) — reusing",
                 existing_mp, existing_loop)
        return existing_mp, existing_loop

    try:
        result = subprocess.run(
            ["udisksctl", "loop-setup", "-f", str(iso_path), "--no-user-interaction"],
            capture_output=True, text=True, timeout=30
        )
        if result.returncode != 0:
            log.warning("udisksctl loop-setup failed: %s", result.stderr.strip())
            return None, ""
        # Parse loop device from output: "Mapped file … as /dev/loop0."
        m = re.search(r"(/dev/loop\d+)", result.stdout + result.stderr)
        if not m:
            return None, ""
        loop_dev = m.group(1)

        mount_result = subprocess.run(
            ["udisksctl", "mount", "-b", loop_dev, "--no-user-interaction"],
            capture_output=True, text=True, timeout=30
        )
        if mount_result.returncode != 0:
            # If already mounted, parse the existing mount point from the error
            already = re.search(r"already mounted at `([^']+)'",
                                mount_result.stderr)
            if already:
                mp = Path(already.group(1))
                log.info("Loop %s was already mounted at %s — reusing",
                         loop_dev, mp)
                return mp, loop_dev
            log.warning("udisksctl mount failed: %s", mount_result.stderr.strip())
            _unmount_loop_udisks(loop_dev)
            return None, ""

        # Parse mount point: "Mounted /dev/loop0 at /run/media/user/LABEL."
        mp = re.search(r"at\s+(\S+?)\.?\s*$", mount_result.stdout.strip())
        if mp:
            return Path(mp.group(1)), loop_dev
        return None, ""
    except FileNotFoundError:
        log.warning("udisksctl not found, trying fuseiso")
        return None, ""
    except Exception as e:
        log.error("udisksctl mount error: %s", e)
        return None, ""


def _unmount_loop_udisks(loop_dev: str):
    try:
        subprocess.run(["udisksctl", "unmount", "-b", loop_dev,
                        "--no-user-interaction"], capture_output=True, timeout=15)
        subprocess.run(["udisksctl", "loop-delete", "-b", loop_dev,
                        "--no-user-interaction"], capture_output=True, timeout=15)
    except Exception:
        log.debug("_unmount_loop_udisks: ignored error", exc_info=True)


def mount_iso_fuse(iso_path: Path) -> Optional[Path]:
    mount_point = Path(tempfile.mkdtemp(prefix="vaultplay_iso_"))
    try:
        result = subprocess.run(
            ["fuseiso", str(iso_path), str(mount_point)],
            capture_output=True, timeout=30
        )
        if result.returncode == 0:
            return mount_point
        log.error("fuseiso failed: %s", result.stderr.decode())
        mount_point.rmdir()
        return None
    except FileNotFoundError:
        log.error("fuseiso not found. Install with: sudo pacman -S fuseiso")
        mount_point.rmdir()
        return None


def mount_iso(iso_path: Path) -> tuple[Optional[Path], str, str]:
    """
    Try udisksctl first, fall back to fuseiso.
    Returns (mount_point, method, loop_dev).
    loop_dev is only set for udisksctl mounts — needed for clean unmount.
    """
    mp, loop_dev = mount_iso_udisks(iso_path)
    if mp:
        return mp, "udisksctl", loop_dev
    mp = mount_iso_fuse(iso_path)
    if mp:
        return mp, "fuseiso", ""
    return None, "", ""


def unmount_iso(mount_point: Path, method: str, loop_dev: str = ""):
    try:
        if method == "udisksctl" and loop_dev:
            _unmount_loop_udisks(loop_dev)
        elif method == "fuseiso":
            subprocess.run(["fusermount", "-u", str(mount_point)],
                           capture_output=True, timeout=15)
            try:
                mount_point.rmdir()
            except Exception:
                log.debug("unmount_iso: ignored error", exc_info=True)
        else:
            # Best-effort generic unmount
            subprocess.run(["umount", str(mount_point)],
                           capture_output=True, timeout=15)
    except Exception as e:
        log.warning("Unmount error: %s", e)


def map_wine_drive(prefix_path: Path, drive_letter: str, target_path: Path):
    """
    Map a Linux path as a Wine drive letter by creating a symlink in
    the prefix's dosdevices directory.
    drive_letter: single letter, e.g. 'd'
    For Proton prefixes, pass the actual Wine prefix (pfx/ subdirectory),
    not the compat data directory.
    """
    try:
        dosdevices = prefix_path / "dosdevices"
        dosdevices.mkdir(parents=True, exist_ok=True)
        link = dosdevices / f"{drive_letter.lower()}:"
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to(target_path)
        log.info("Mapped Wine drive %s: → %s", drive_letter.upper(), target_path)
    except Exception as e:
        log.warning("map_wine_drive failed: %s", e)


def _resolve_actual_prefix(prefix_path: Path, wine_bin: str) -> Path:
    """
    Return the actual Wine prefix directory for dosdevices mapping etc.
    For Proton, the real prefix is at <prefix_path>/pfx/ after initialization.
    For plain Wine, it's prefix_path itself.
    """
    if Path(wine_bin).name == "proton":
        pfx = prefix_path / "pfx"
        if not pfx.exists():
            pfx.mkdir(parents=True, exist_ok=True)
            log.info("_resolve_actual_prefix: created pfx/ at %s", pfx)
        return pfx
    return prefix_path


def _discover_mount_points() -> list[Path]:
    """
    Discover user-accessible mounted drives/partitions.
    Scans locations based on settings:
      scan_run_media: /run/media/<user>/  (systemd/udisks automount — Arch default)
      scan_mnt:       /mnt/               (manual/NAS mounts)
    Also scans /media/<user>/ and /media/ unconditionally as legacy fallbacks.
    Skips virtual/system/optical filesystems and the configured NAS path.
    """
    import getpass
    username = getpass.getuser()

    scan_run_media = db.get_setting("wine_scan_run_media", "true") == "true"
    scan_mnt       = db.get_setting("wine_scan_mnt",       "false") == "true"

    scan_roots = []
    if scan_run_media:
        scan_roots.append(Path("/run/media") / username)
    if scan_mnt:
        scan_roots.append(Path("/mnt"))
    # Legacy automount locations — always included if they exist
    scan_roots += [
        Path("/media") / username,
        Path("/media"),
        Path("/run/mount"),
    ]

    SKIP_FS = {
        "tmpfs", "devtmpfs", "sysfs", "proc", "cgroup", "cgroup2",
        "pstore", "efivarfs", "bpf", "tracefs", "debugfs", "securityfs",
        "fusectl", "hugetlbfs", "mqueue", "configfs", "ramfs",
        "udf", "iso9660",
    }

    fs_by_path: dict[str, str] = {}
    try:
        with open("/proc/mounts") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 3:
                    fs_by_path[parts[1]] = parts[2]
    except Exception:
        log.debug("_discover_mount_points: ignored error", exc_info=True)

    # Build set of NAS roots to exclude
    nas_roots: set[str] = set()
    nas_path = db.get_setting("nas_path", "")
    if nas_path:
        try:
            p = Path(nas_path).resolve()
            for parent in [p] + list(p.parents):
                if parent.parent in [
                    Path("/mnt"),
                    Path("/run/media") / username,
                    Path("/media") / username,
                    Path("/media"),
                ]:
                    nas_roots.add(str(parent))
                    break
        except Exception:
            log.debug("_discover_mount_points: ignored error", exc_info=True)

    seen: set[str] = set()
    result: list[Path] = []

    for root in scan_roots:
        if not root.exists():
            continue
        try:
            entries = sorted(root.iterdir())
        except PermissionError:
            continue
        for entry in entries:
            if _is_drive_excluded(entry):
                log.info("Not mapping %s (excluded in Settings -> Wine)", entry)
                continue
            if not entry.is_dir():
                continue
            try:
                real = str(entry.resolve())
            except OSError:
                continue
            if real in seen:
                continue
            if any(real == nr or real.startswith(nr + "/") for nr in nas_roots):
                log.debug("Skipping NAS mount %s", entry)
                continue
            fstype = fs_by_path.get(real) or fs_by_path.get(str(entry)) or ""
            if fstype in SKIP_FS:
                log.debug("Skipping mount %s (fstype=%s)", entry, fstype)
                continue
            is_mount = (real in fs_by_path or str(entry) in fs_by_path)
            if not is_mount:
                try:
                    is_mount = entry.stat().st_dev != entry.parent.stat().st_dev
                except OSError:
                    pass
            if not is_mount:
                continue
            seen.add(real)
            result.append(entry)
            log.info("Discovered mount point: %s (fstype=%s)", entry, fstype)

    return result


# ── Wine drive exclusions ─────────────────────────────────────────────────────
# Mounted drives are mapped into new Wine prefixes as D:, E:, ... Wine reads
# every mapped drive when it starts, so a failing disk can make winetricks /
# installs hang. Drives listed in the "wine_excluded_mounts" setting (one mount
# path per line; managed in Settings -> Wine) are never mapped, and nothing here
# touches an excluded drive.

def excluded_mounts() -> list:
    raw = db.get_setting("wine_excluded_mounts", "") or ""
    return [l.strip().rstrip("/") for l in raw.splitlines() if l.strip()]


def set_excluded_mounts(paths) -> None:
    db.set_setting("wine_excluded_mounts",
                   "\n".join(sorted({str(p).rstrip("/") for p in paths if str(p).strip()})))


def _is_drive_excluded(entry) -> bool:
    ex = excluded_mounts()
    return bool(ex) and str(entry).rstrip("/") in ex


def list_candidate_mounts() -> list:
    """[(Path, fstype)] of user drives, read from /proc/mounts only - the
    drives themselves are never touched, so a dead disk can't hang this."""
    import getpass
    user = getpass.getuser()
    roots = {"/run/media/" + user, "/mnt", "/media/" + user, "/media", "/run/mount"}
    skip = {"tmpfs", "devtmpfs", "sysfs", "proc", "cgroup", "cgroup2", "pstore",
            "efivarfs", "bpf", "tracefs", "debugfs", "securityfs", "fusectl",
            "hugetlbfs", "mqueue", "configfs", "ramfs", "udf", "iso9660"}
    out = []
    try:
        with open("/proc/mounts") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 3:
                    continue
                mp = parts[1].replace("\\040", " ")
                if os.path.dirname(mp) in roots and parts[2] not in skip:
                    out.append((Path(mp), parts[2]))
    except OSError:
        pass
    return sorted(out)


def _unmap_in(dosdevices: Path, excluded: set) -> int:
    """Remove drive-letter links that point at an excluded drive."""
    n = 0
    try:
        links = list(dosdevices.iterdir())
    except OSError:
        return 0
    for link in links:
        if len(link.name) != 2 or not link.name.endswith(":") or not os.path.islink(link):
            continue
        try:
            target = os.readlink(link).rstrip("/")
        except OSError:
            continue
        if target in excluded:
            try:
                os.unlink(link)
                n += 1
                log.info("Removed Wine drive %s (%s is excluded)", link, target)
            except OSError as e:
                log.warning("Could not remove %s: %s", link, e)
    return n


def unmap_excluded_drives() -> int:
    """Drop links to excluded drives from every existing prefix."""
    ex = set(excluded_mounts())
    if not ex:
        return 0
    root = _wine_prefix_root()
    n = 0
    for dd in list(root.glob("*/dosdevices")) + list(root.glob("*/pfx/dosdevices")):
        n += _unmap_in(dd, ex)
    return n


def map_all_drives(prefix_path: Path) -> dict[str, Path]:
    """
    Map all discovered mount points as Wine drive letters (D: onward).
    C: and Z: are reserved by Wine (C: = drive_c, Z: = filesystem root).
    Returns dict of {letter: path} for all drives that were mapped.

    Drive letter assignment is stable across calls for the same set of mounts
    because we sort mount points before assigning letters.
    """
    _unmap_in(Path(prefix_path) / "dosdevices", set(excluded_mounts()))
    mounts = _discover_mount_points()
    if not mounts:
        log.info("map_all_drives: no mount points discovered")
        return {}

    # Letters available for mapping (skip A/B floppy, C drive_c, Z filesystem root)
    available = [chr(c) for c in range(ord('d'), ord('z')) if chr(c) not in ('z',)]
    mapped: dict[str, Path] = {}

    for letter, mount in zip(available, mounts):
        map_wine_drive(prefix_path, letter, mount)
        mapped[letter] = mount

    log.info("map_all_drives: mapped %d drives: %s",
             len(mapped),
             {k.upper() + ":": str(v) for k, v in mapped.items()})
    return mapped


# ── Wine prefix ───────────────────────────────────────────────────────────────

def create_wine_prefix(prefix_path: Path, progress_cb=None,
                       wine_bin: str = "wine") -> bool:
    """
    Create a Wine/Proton prefix at prefix_path if it doesn't already exist.
    For Proton, the actual prefix lands at prefix_path/pfx/ — we detect this
    by checking for prefix_path/pfx/system.reg.
    If the prefix already exists, skips creation entirely.
    """
    is_proton = Path(wine_bin).name == "proton"
    system_reg = (prefix_path / "pfx" / "system.reg") if is_proton \
                 else (prefix_path / "system.reg")

    if system_reg.exists():
        log.info("Wine prefix already exists at %s — skipping creation", prefix_path)
        if progress_cb:
            progress_cb("Wine Prefix", 100,
                        f"Prefix {prefix_path.name} already exists — skipping.")
        return True

    prefix_path.mkdir(parents=True, exist_ok=True)
    if progress_cb:
        progress_cb("Creating Wine prefix", 0, f"Initialising {prefix_path.name}…")
    try:
        if is_proton:
            # Use Proton to initialize so pfx/ is created with the correct
            # Proton runtime libraries. 'wineboot' is the verb that
            # initializes the prefix without running any exe.
            env = _build_wine_env(wine_bin, prefix_path)
            subprocess.run([wine_bin, "wineboot"], env=env,
                           capture_output=True, timeout=120)
        else:
            env = {**os.environ, "WINEPREFIX": str(prefix_path)}
            subprocess.run(["wineboot", "--init"], env=env,
                           capture_output=True, timeout=120)
        if progress_cb:
            progress_cb("Creating Wine prefix", 100, "Prefix ready.")
        return True
    except Exception as e:
        log.error("wineboot failed: %s", e)
        return False


def get_installed_redists(prefix_path: Path) -> set:
    """
    Return the set of winetricks verbs recorded as installed in this prefix
    (winetricks only appends a verb to winetricks.log on success).
    vcrun2022 is the same 14.x redistributable vcrun2019 installs, so it
    counts as satisfying vcrun2019 too.
    """
    log_path = _winetricks_prefix(Path(prefix_path)) / "winetricks.log"
    found = set()
    try:
        if log_path.exists():
            found = {line.strip() for line in log_path.read_text(errors="replace").splitlines()
                     if line.strip()}
    except Exception:
        log.debug("get_installed_redists: ignored error", exc_info=True)
    if "vcrun2022" in found:
        found.add("vcrun2019")
    return found


def _winetricks_env(prefix_path: Path, wine_bin: str) -> dict:
    """
    Environment for running winetricks against a prefix. For a Proton prefix
    this points winetricks at Proton's OWN wine (like protontricks does) --
    system wine against a Proton-created prefix makes installers die
    (e.g. vc_redist exiting with status 131).
    """
    env = _clean_subprocess_env()
    env["WINEPREFIX"] = str(_winetricks_prefix(prefix_path))
    env["WINEDEBUG"] = "-all"
    env["WINEDLLOVERRIDES"] = "mscoree,mshtml="      # no mono/gecko prompts
    env["WINETRICKS_LATEST_VERSION_CHECK"] = "disabled"

    if Path(wine_bin).name != "proton":
        return env

    base = Path(wine_bin).parent
    bindir = None
    for sub in ("files", "dist"):
        cand = base / sub / "bin"
        if (cand / "wine64").exists() or (cand / "wine").exists():
            bindir = cand
            break
    if bindir is None:
        log.warning("No wine binary found under %s -- winetricks will use system wine",
                    base)
        return env

    wine = bindir / "wine64" if (bindir / "wine64").exists() else bindir / "wine"
    root = bindir.parent
    env["WINE"] = str(wine)
    env["WINELOADER"] = str(wine)
    env["WINESERVER"] = str(bindir / "wineserver")
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    libs = [str(root / "lib64"), str(root / "lib")]
    if env.get("LD_LIBRARY_PATH"):
        libs.append(env["LD_LIBRARY_PATH"])
    env["LD_LIBRARY_PATH"] = os.pathsep.join(libs)
    return env


def install_redists(prefix_path: Path, redists: list, progress_cb=None,
                    force: bool = False, wine_bin: str = "wine") -> list:
    """
    Install winetricks verbs into the prefix, using wine_bin's wine (Proton's
    own wine for Proton prefixes). Skips verbs already recorded in
    winetricks.log unless force=True. A verb counts as installed if winetricks
    exited 0, OR it newly appeared in winetricks.log (covers installers that
    return non-zero for "already up to date"). Returns the list of failed verbs.
    """
    prefix_path = Path(prefix_path)
    redists = normalize_redists(redists)
    env = _winetricks_env(prefix_path, wine_bin)
    failed = []

    # vcrun2022 is the superset of vcrun2019 (same installer) -- running both
    # makes the second one report "newer version already installed".
    if "vcrun2022" in redists and "vcrun2019" in redists:
        redists = [v for v in redists if v != "vcrun2019"]

    already_installed = get_installed_redists(prefix_path)
    to_install = redists if force else [
        v for v in redists if v not in already_installed
    ]
    skipped = [v for v in redists if v in already_installed] if not force else []

    if skipped:
        log.info("Skipping already-installed redists: %s", skipped)

    if not to_install:
        log.info("All redists already installed -- skipping.")
        if progress_cb:
            progress_cb("Redistributables", 100,
                        "All redistributables already installed.")
        return []

    for i, verb in enumerate(to_install):
        if progress_cb:
            progress_cb("Redistributables",
                        int(i / len(to_install) * 100),
                        f"Installing {verb}\u2026")
        before = get_installed_redists(prefix_path)
        try:
            r = subprocess.run(["winetricks", "-q", verb], env=env,
                               stdin=subprocess.DEVNULL,
                               capture_output=True, text=True,
                               errors="replace", timeout=900)
        except subprocess.TimeoutExpired:
            log.warning("winetricks %s timed out after 900s (prefix %s)",
                        verb, env["WINEPREFIX"])
            failed.append(verb)
            continue
        except FileNotFoundError:
            log.error("winetricks not found")
            failed.append(verb)
            break

        after = get_installed_redists(prefix_path)
        ok = r.returncode == 0 or (verb not in before and verb in after)
        if ok:
            if r.returncode != 0:
                log.info("winetricks %s exited rc=%d but is recorded in "
                         "winetricks.log -- treating as installed",
                         verb, r.returncode)
        else:
            log.warning("winetricks %s failed (rc=%d, WINEPREFIX=%s, WINE=%s)\n"
                        "--- stderr tail ---\n%s\n--- stdout tail ---\n%s",
                        verb, r.returncode, env["WINEPREFIX"],
                        env.get("WINE", "system wine"),
                        (r.stderr or "")[-600:], (r.stdout or "")[-600:])
            failed.append(verb)

    if progress_cb and to_install:
        progress_cb("Redistributables", 100, "Redistributables complete.")

    return failed


# ── Executable finders ────────────────────────────────────────────────────────

# NOTE: scanner.INSTALLER_RE is deliberately a superset (it also matches
# "start*.exe" so NAS folders get tagged 'installer'); this one picks the
# actual installer exe to RUN, so it stays strict. Don't merge them.
#
# Matches setup/install/autorun/autoplay anywhere in the filename (e.g.
# "Gw2Setup-64.exe", "setup.exe", "install_game.exe"), but never uninstallers
# or DirectX/redistributable setups (unins*, dxsetup*, *redist*).
INSTALLER_RE = re.compile(
    r"(?:^|[\\/])(?![^\\/]*(?:unins|dxsetup|redist))"
    r"[^\\/]*(?:setup|install|autorun|autoplay)[^\\/]*\.exe$",
    re.IGNORECASE
)

# Folders never worth searching for the primary installer.
_INSTALLER_SKIP_DIR_RE = re.compile(
    r"(redist|directx|dotnet|prereq|physx)", re.IGNORECASE
)
# Same pattern the scanner uses to ignore non-game executables (single definition).
SKIP_EXE_RE = scanner.SKIP_EXE_RE


def find_installer_exe(search_root: Path, choose=None) -> Optional[Path]:
    """
    Find the primary installer exe under search_root. Collects every match
    (skipping redist/DirectX/.NET folders) and returns the SHALLOWEST one,
    so a bundled redistributable setup can't beat the real installer.
    Never choose an installer from a prerequisite directory.
    """
    def _search(prune: bool) -> list:
        found = []
        for root, dirs, files in os.walk(search_root):
            if prune:
                dirs[:] = [d for d in dirs if not _INSTALLER_SKIP_DIR_RE.search(d)]
            for f in files:
                if INSTALLER_RE.search(f):
                    found.append(Path(root) / f)
        return found

    candidates = [p for p in _search(prune=True) if not p.is_symlink()
                  and p.resolve().is_relative_to(search_root.resolve())]
    if not candidates:
        return None
    candidates.sort(key=lambda p: (len(p.parts), p.name.lower()))
    if choose and len(candidates) > 1:
        return choose(search_root, candidates)
    return candidates[0]


def _setup_choice(ctx, root):
    choose = ctx.options.get("choose_installer")
    return find_installer_exe(root, choose) if choose else find_installer_exe(root)


def find_game_exe(search_root: Path) -> Optional[Path]:
    candidates = []
    for root, dirs, files in os.walk(search_root):
        dirs[:] = [d for d in dirs if not SKIP_EXE_RE.search(d)]
        for f in files:
            if f.lower().endswith(".exe") and not SKIP_EXE_RE.search(f):
                candidates.append(Path(root) / f)
    if not candidates:
        return None
    candidates.sort(key=lambda p: (len(p.parts), p.name.lower()))
    return candidates[0]


def extract_exe_icon(exe_path: Path, output_dir: Path) -> Optional[str]:
    """
    Extract the largest icon from a Windows .exe using icoutils (wrestool + icotool).
    Returns the path to the extracted PNG, or None if extraction fails.
    icoutils: sudo pacman -S icoutils
    """
    import shutil as _shutil
    if not _shutil.which("wrestool") or not _shutil.which("icotool"):
        log.debug("icoutils not installed — skipping icon extraction")
        return None
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        # Extract the icon group resource from the exe into a .ico file
        ico_path = output_dir / f"{exe_path.stem}.ico"
        result = subprocess.run(
            ["wrestool", "-x", "--output", str(ico_path), "-t", "14", str(exe_path)],
            capture_output=True, timeout=15
        )
        if result.returncode != 0 or not ico_path.exists():
            log.debug("wrestool failed for %s: %s", exe_path, result.stderr)
            return None
        # Convert .ico to PNG(s) — icotool writes files like name_NxN.png
        result2 = subprocess.run(
            ["icotool", "-x", "--output", str(output_dir), str(ico_path)],
            capture_output=True, timeout=15
        )
        if result2.returncode != 0:
            log.debug("icotool failed: %s", result2.stderr)
            return None
        # Find the largest PNG extracted
        pngs = sorted(output_dir.glob(f"{exe_path.stem}*.png"),
                      key=lambda p: p.stat().st_size, reverse=True)
        if pngs:
            log.info("Extracted icon from %s → %s", exe_path.name, pngs[0].name)
            return str(pngs[0])
    except Exception as e:
        log.debug("extract_exe_icon failed: %s", e)
    return None


# ── Desktop / launcher generation ────────────────────────────────────────────

APPS_DIR = Path.home() / ".local" / "share" / "applications"


def _safe_name(title: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", title).strip("_").lower()


def _desktop_target(title, owner, game_id):
    """Reuse only a launcher belonging to this install, including unique pre-ID links."""
    from storage import dbsafety
    safe_title = re.sub(r"[/\x00\r\n]", "_", title).strip() or "Game"
    preferred = None
    if game_id is not None:
        with db.get_connection() as conn:
            row = conn.execute("SELECT desktop_path FROM installs WHERE game_id=?", (game_id,)).fetchone()
            if row and row[0]:
                candidate = Path(row[0])
                if (candidate.parent == APPS_DIR and candidate.suffix == ".desktop"
                        and not candidate.is_symlink() and candidate.is_file()):
                    owners = conn.execute("SELECT game_id FROM installs WHERE desktop_path=?", (row[0],)).fetchall()
                    entry = dbsafety.parse_desktop(candidate)
                    if (len(owners) == 1 and entry.get("X-VaultPlay") == "true"
                            and entry.get("X-VaultPlay-Owner", owner) == owner):
                        preferred = candidate
    if preferred:
        return preferred
    n = 0
    while True:
        suffix = "" if n == 0 else f" ({n})"
        path = APPS_DIR / f"{safe_title} (VaultPlay {owner}){suffix}.desktop"
        if not path.is_symlink():
            if not path.exists():
                return path
            if path.is_file():
                entry = dbsafety.parse_desktop(path)
                if entry.get("X-VaultPlay") == "true" and entry.get("X-VaultPlay-Owner") == owner:
                    return path
        n += 1


def create_direct_desktop(title: str, launch_cmd: str, launch_cwd: str = "",
                          icon_path: str = "", *, game_id=None, profile_token=None) -> str:
    """Write a launcher atomically. Callers without an install ID own only this exact command."""
    import hashlib
    APPS_DIR.mkdir(parents=True, exist_ok=True)
    owner = str(int(game_id)) if game_id is not None else hashlib.sha256(launch_cmd.encode()).hexdigest()[:16]
    title = title.replace("\n", " ").replace("\r", " ")
    desktop = _desktop_target(title, owner, game_id)
    if game_id is not None:
        with db.get_connection() as conn:
            duplicate = conn.execute("""SELECT 1 FROM installs i JOIN active_games g ON g.id=i.game_id
                LEFT JOIN metadata m ON m.game_id=i.game_id
                WHERE i.game_id<>? AND COALESCE(NULLIF(m.title,''),g.display_name,g.folder_name)=?
                LIMIT 1""", (game_id, title)).fetchone()
        if duplicate:
            title += f" (VaultPlay {owner})"
    from core.desktop_integration import game_exec_line
    if game_id is not None and profile_token is None:
        from launch.profile_shortcut import token_for
        profile_token = token_for(game_id)
    if profile_token:
        from launch.profile_shortcut import command
        launch_cmd = command(profile_token)
        launch_cwd = ""
    content = f"""[Desktop Entry]
Name={title}
Exec={game_exec_line(launch_cmd)}
X-VaultPlay-Owner={owner}
X-VaultPlay-ExecFormat=argv
Type=Application
Categories=Game;
StartupNotify=true
X-VaultPlay=true
"""
    if profile_token:
        content += "X-VaultPlay-Profile=true\n"
    if launch_cwd and Path(launch_cwd).exists():
        content += f"Path={launch_cwd}\n"
    if icon_path and Path(icon_path).exists():
        content += f"Icon={icon_path}\n"

    with tempfile.TemporaryDirectory(dir=APPS_DIR) as tmp:
        staged = Path(tmp) / "launcher"
        staged.write_text(content)
        if desktop.is_file():
            staged.chmod(desktop.stat().st_mode & 0o777)
        staged.replace(desktop)
    log.info("Wrote .desktop: %s", desktop)
    return str(desktop)


def _build_launch_cmd(prefix_path, wine_bin: str, exe_path: str,
                      is_proton: bool, steam_root: str = "") -> str:
    """The shell command that starts a Windows game. Every path goes through
    shlex.quote: the command is run with shell=True, and "double quotes" do
    not stop $, backticks or " in a folder name from being interpreted (a
    game folder called "Game $5 Edition" launched with part of its path
    missing)."""
    q = shlex.quote
    if is_proton:
        return (
            f'env WINEPREFIX={q(str(Path(prefix_path) / "pfx"))}'
            f' STEAM_COMPAT_DATA_PATH={q(str(prefix_path))}'
            f' STEAM_COMPAT_CLIENT_INSTALL_PATH={q(str(steam_root))}'
            f' {q(str(wine_bin))} run {q(str(exe_path))}'
        )
    return f'env WINEPREFIX={q(str(prefix_path))} {q(str(wine_bin))} {q(str(exe_path))}'


def _extract_launch_info(title: str, prefix_path: Path, exe_path: str,
                          wine_bin: str, game_dir: str,
                          game_id: Optional[int] = None,
                          engine: Optional[str] = None,
                          use_shortcuts: bool = True, launch_options=None) -> tuple:
    """
    Determine the best launch command, working directory, and icon for a game.

    Priority:
      1. If winemenubuilder created a .desktop for this game (after the Windows
         installer ran), parse its Exec= and Path= lines — these represent what
         the game's own installer decided was the correct launch target, which
         may be a .lnk shortcut rather than a raw .exe.
      2. Otherwise, construct the Exec= line from exe_path and wine_bin directly.

    game_id, if given, folds this game's Launch Options (see launch_options.py)
    into whichever launch_cmd was produced above — env vars, GameMode wrap,
    and appended args are applied identically regardless of which path built
    the base command, since both end in the exe invocation with nothing
    after it. game_id=None (e.g. called before a game_id exists yet) skips
    this entirely and returns the base command untouched.

    Returns (launch_cmd, launch_cwd, icon_path) — all strings, any may be "".
    """
    is_proton = Path(wine_bin).name == "proton"

    def _finalize(cmd: str, cwd: str, icon: str) -> tuple:
        if game_id is not None:
            try:
                from launch import launch_options as lo_mod
                options = (launch_options if launch_options is not None
                           else lo_mod.get_effective_options(game_id))
                cmd = lo_mod.apply_to_launch_cmd(
                    cmd, options, is_proton=is_proton,
                    engine=lo_mod.normalize_engine(engine))
            except Exception as e:
                if launch_options is not None:
                    raise
                log.warning("Launch Options: could not apply overrides for "
                           "game %s — launching with base command. %s",
                           game_id, e)
        return cmd, cwd, icon

    # Files VaultPlay wrote itself must never be mistaken for a third-party
    # (winemenubuilder) shortcut — reusing them just returns the old command.
    own_files = {str(APPS_DIR / (re.sub(r"[/\x00]", "_", title).strip() + ".desktop"))}
    if game_id is not None:
        try:
            _g = db.get_game(game_id)
            if _g and _g["desktop_path"]:
                own_files.add(str(_g["desktop_path"]))
        except Exception:
            log.debug("could not read desktop_path for game %s", game_id, exc_info=True)

    # Try to find a winemenubuilder .desktop first
    for f in (APPS_DIR.glob("*.desktop") if use_shortcuts else ()):
        try:
            if str(f) in own_files:
                continue
            text  = f.read_text(errors="replace")
            if "X-VaultPlay=true" in text:
                continue
            lines = {}
            for l in text.splitlines():
                if "=" in l:
                    k, _, v = l.partition("=")
                    lines[k.strip()] = v.strip()
            name  = lines.get("Name", "")
            exec_ = lines.get("Exec", "")
            path_ = lines.get("Path", "")
            # Must reference our prefix path
            if not name or str(prefix_path) not in exec_:
                continue
            # A stale Wine shortcut must not bypass the newly selected runner.
            if parse_wine_bin_from_cmd(exec_) != wine_bin:
                continue
            # Title must loosely match
            if (title.lower() not in name.lower() and
                    name.lower() not in title.lower()):
                continue
            # Found a match — use its Exec= and Path=.
            # Do NOT use its Icon= value — winemenubuilder Icon= fields are
            # bare icon names (e.g. "2035_DELTARUN-2.0"), not file paths.
            # Icon resolution is handled by the caller using SteamGridDB art.
            cwd = path_ if (path_ and Path(path_).exists()) else game_dir
            log.info("Using winemenubuilder Exec= for '%s': %s", title, exec_)
            return _finalize(exec_, cwd, "")   # icon always "" — caller fills it in
        except Exception:
            continue

    # No winemenubuilder match — construct from raw values
    launch_cmd = _build_launch_cmd(prefix_path, wine_bin, exe_path, is_proton,
                                   _find_steam_root() if is_proton else "")
    return _finalize(launch_cmd, game_dir, "")


# ── Pre-flight helpers ────────────────────────────────────────────────────────

def force_unmount_iso(iso_path: Path):
    """
    Forcibly detach any loop device backed by this ISO file.
    Called at the start of each install attempt so stale mounts from previous
    failed attempts don't block re-tries.
    """
    try:
        iso_str = str(iso_path.resolve())
        lo_dir = Path("/sys/block")
        for entry in lo_dir.iterdir():
            if not entry.name.startswith("loop"):
                continue
            backing = entry / "loop" / "backing_file"
            try:
                if backing.read_text().strip() != iso_str:
                    continue
            except OSError:
                continue
            loop_dev = f"/dev/{entry.name}"
            log.info("force_unmount_iso: detaching stale %s for %s",
                     loop_dev, iso_path.name)
            # Try udisks first, then fall back to losetup
            r = subprocess.run(
                ["udisksctl", "unmount", "-b", loop_dev, "--no-user-interaction"],
                capture_output=True, timeout=10
            )
            subprocess.run(
                ["udisksctl", "loop-delete", "-b", loop_dev, "--no-user-interaction"],
                capture_output=True, timeout=10
            )
            if r.returncode != 0:
                subprocess.run(
                    ["sudo", "losetup", "-d", loop_dev],
                    capture_output=True, timeout=10
                )
    except Exception as e:
        log.debug("force_unmount_iso error: %s", e)


def tmp_has_contents(tmp_path: Path, archive_name: str) -> bool:
    """
    Return True if tmp_path already contains extracted files from a previous
    attempt, so extraction can be skipped.
    We consider it populated if it exists, is a directory, and contains at
    least one file other than the archive itself.
    """
    if not tmp_path.exists() or not tmp_path.is_dir():
        return False
    for entry in tmp_path.rglob("*"):
        if entry.is_file() and entry.name.lower() != archive_name.lower():
            return True
    return False


def _snapshot_dir(path: Path) -> set:
    """
    Return a set of (relative_path_str, size) tuples for all files
    currently in path. Used to detect what's new after an install.
    """
    result = set()
    if not path.exists():
        return result
    try:
        for f in path.rglob("*"):
            if f.is_file():
                try:
                    result.add((str(f.relative_to(path)), f.stat().st_size))
                except (OSError, ValueError):
                    pass
    except Exception:
        log.debug("_snapshot_dir: ignored error", exc_info=True)
    return result


def _find_new_exe(install_path: Path, before: set) -> Optional[Path]:
    """
    Find a game exe that appeared in install_path after the install ran,
    by comparing against the before snapshot.
    Returns the most likely game exe (shallowest, non-skip).
    """
    candidates = []
    try:
        for f in install_path.rglob("*.exe"):
            if SKIP_EXE_RE.search(f.name):
                continue
            key = (str(f.relative_to(install_path)), f.stat().st_size)
            if key not in before:
                candidates.append(f)
    except Exception:
        log.debug("_find_new_exe: ignored error", exc_info=True)
    if not candidates:
        return None
    candidates.sort(key=lambda p: (len(p.parts), p.name.lower()))
    return candidates[0]


# ── Installed-exe detection (prefix delta) ────────────────────────────────────
# A Wine installer writes into <prefix>/drive_c/Program Files, which the
# install-path snapshots in run_install() don't watch. Instead: record every
# .exe in the prefix right after it's created (the "baseline" — stock Wine
# files like iexplore.exe are in it), then after the installer finishes the
# candidates are ONLY exes that weren't there before. The baseline is saved to
# disk so Cogwheel -> Detect Executable can re-diff later (e.g. after a
# downloader-style installer fetched the real client on a second run).

_SYSTEM_DIR_SKIP_RE = re.compile(
    r"^(internet explorer|windows nt|windows defender|windows media player"
    r"|windows mail|windows photo viewer|windows sidebar|common files"
    r"|reference assemblies|uninstall information|windowsapps)$",
    re.IGNORECASE
)


def _baseline_path(prefix_name: str) -> Path:
    d = db._resolve_config_dir() / "install_baselines"
    d.mkdir(parents=True, exist_ok=True)
    return d / (re.sub(r"[^a-zA-Z0-9_.-]", "_", prefix_name) + ".json")


def save_prefix_baseline(prefix_name: str, snapshot: dict):
    import json
    try:
        _baseline_path(prefix_name).write_text(json.dumps(snapshot))
    except OSError as e:
        log.warning("Could not save prefix baseline for %s: %s", prefix_name, e)


def load_prefix_baseline(prefix_name: str) -> Optional[dict]:
    import json
    p = _baseline_path(prefix_name)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text())
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def snapshot_prefix_exes(actual_prefix: Path) -> dict:
    """{path relative to drive_c: size} for every .exe under drive_c
    (top-level windows/ pruned — system32 is huge and never holds a game)."""
    drive_c = Path(actual_prefix) / "drive_c"
    out: dict = {}
    if not drive_c.exists():
        return out
    for root, dirs, files in os.walk(drive_c):
        if Path(root) == drive_c:
            dirs[:] = [d for d in dirs if d.lower() != "windows"]
        for f in files:
            if f.lower().endswith(".exe"):
                p = Path(root) / f
                try:
                    out[str(p.relative_to(drive_c))] = p.stat().st_size
                except (OSError, ValueError):
                    pass
    return out


def find_new_prefix_exes(actual_prefix: Path, baseline: dict) -> list:
    """Exes in the prefix that are NOT in `baseline`, minus setup/uninstall/
    redist-style files and system folders, largest first (the real client is
    almost always bigger than its launcher/helpers)."""
    drive_c = Path(actual_prefix) / "drive_c"
    now = snapshot_prefix_exes(actual_prefix)
    found = []
    for rel, size in now.items():
        if rel in baseline:
            continue
        rp = Path(rel)
        if SKIP_EXE_RE.search(rp.name):
            continue
        if any(_SYSTEM_DIR_SKIP_RE.match(part) or _INSTALLER_SKIP_DIR_RE.search(part)
               for part in rp.parts[:-1]):
            continue
        found.append((size, drive_c / rel))
    found.sort(key=lambda t: (-t[0], len(t[1].parts), t[1].name.lower()))
    return [p for _s, p in found]


def _prepare_prefix_baseline(prefix_path: Path, wine_bin: str, prefix_name: str,
                              prog: Callable) -> bool:
    """create_wine_prefix() + record the baseline. A baseline from an earlier
    attempt is kept (it's the oldest/cleanest) UNLESS the prefix folder didn't
    exist, in which case any old file belongs to a deleted prefix."""
    existed = prefix_path.exists()
    ok = create_wine_prefix(prefix_path, prog, wine_bin=wine_bin)
    try:
        actual = _resolve_actual_prefix(prefix_path, wine_bin)
        if not existed or load_prefix_baseline(prefix_name) is None:
            save_prefix_baseline(prefix_name, snapshot_prefix_exes(actual))
    except Exception as e:
        log.warning("Could not record prefix baseline: %s", e)
    return ok


def _any_process_in_compat_prefix(target: str) -> bool:
    try:
        pids = os.listdir("/proc")
    except OSError:
        return False
    for pid in pids:
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/environ", "rb") as f:
                raw = f.read()
        except (OSError, PermissionError):
            continue
        for entry in raw.split(b"\x00"):
            if entry.startswith(b"STEAM_COMPAT_DATA_PATH="):
                if entry.split(b"=", 1)[1].decode(errors="replace").rstrip("/") == target:
                    return True
                break
    return False


def _wait_for_prefix_idle(prefix_path: Path, wine_bin: str,
                           prog: Optional[Callable] = None, timeout: int = 600):
    """
    Block until nothing is still running in the prefix. Launcher-style
    installers start a child (downloader/updater) and the top-level setup exe
    returns early — diffing at that moment would find nothing. Capped so a
    lingering background process can't hang the install forever.
    """
    if prog:
        prog("Finishing install", 85,
             "Waiting for installer processes to exit — close any launcher "
             "window that opened…")
    deadline = time.monotonic() + timeout
    if Path(wine_bin).name == "proton":
        target = str(prefix_path).rstrip("/")
        time.sleep(2)
        while time.monotonic() < deadline:
            if not _any_process_in_compat_prefix(target):
                return
            time.sleep(2)
        log.warning("Prefix still busy after %ds — continuing with detection", timeout)
        return
    try:
        env = {**os.environ, "WINEPREFIX": str(prefix_path)}
        from core.utils import wineserver_for
        subprocess.run([wineserver_for(wine_bin), "--wait"], env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        log.warning("wineserver --wait timed out after %ds", timeout)
    except Exception as e:
        log.debug("wineserver --wait skipped: %s", e)


def _detect_installed_exe(prefix_path: Path, wine_bin: str, prefix_name: str,
                           before_snapshots: dict, prog: Callable,
                           wait: bool = True) -> tuple:
    """
    Returns (exe_path | None, install_dir | None, ambiguous_candidates).
      1. New exe in a watched install path (existing snapshot logic).
      2. Exactly one new exe in the prefix since the baseline -> use it.
      3. Several -> exe None, candidates returned for the picker.
      4. None -> nothing is guessed; install is recorded with a blank exe.
    """
    if wait:
        _wait_for_prefix_idle(prefix_path, wine_bin, prog)
    for watch_path, before in before_snapshots.items():
        found = _find_new_exe(watch_path, before)
        if found:
            log.info("Install detected in %s -> %s", watch_path, found)
            return found, str(found.parent), []

    baseline = load_prefix_baseline(prefix_name)
    if baseline is None:
        log.info("No prefix baseline for %s — not guessing an exe", prefix_name)
        return None, None, []
    actual = _resolve_actual_prefix(prefix_path, wine_bin)
    cands = find_new_prefix_exes(actual, baseline)
    if len(cands) == 1:
        log.info("Prefix delta found one new exe: %s", cands[0])
        return cands[0], str(cands[0].parent), []
    if cands:
        log.info("Prefix delta found %d candidates — asking user", len(cands))
        return None, None, cands
    log.info("Prefix delta found no new exe — leaving exe_path unset")
    return None, None, []


def apply_detected_exe(game_id: int, exe_path: str) -> dict:
    """Point an existing install at exe_path and rebuild launch_cmd/.desktop
    (ignoring any pre-existing shortcut files so the chosen exe really wins).
    Returns regenerate_launch()'s {"success", "error", "launch_cmd"}."""
    game = db.get_game(game_id)
    if not game or not game["is_installed"]:
        return {"success": False, "error": "Game is not installed", "launch_cmd": ""}
    exe = Path(exe_path)
    if not exe.exists():
        return {"success": False, "error": f"File not found: {exe_path}", "launch_cmd": ""}
    db.update_install_fields(game_id, exe_path=str(exe), install_path=str(exe.parent))
    version = (game["proton_version"] or "") or db.get_setting("default_proton_version", "")
    return regenerate_launch(game_id, version, ignore_shortcuts=True)


# ── Update & DLC Install Support — addon application ────────────────────────

def _addon_sort_key(addon_row) -> tuple:
    """
    Comparable sort key for ordering addon rows in ascending version order
    (used to apply updates in the correct sequence). Handles whichever of
    dotted/plain/date is populated on the row — per detect_version()'s
    contract, exactly one is. Rows with no detected version at all sort
    first (lowest), so an unversioned update still gets applied, just
    without a defined position relative to versioned siblings.
    """
    from tracking import version_check as vc
    try:
        if addon_row["detected_version_date"]:
            return (2, vc.date_sort_key(addon_row["detected_version_date"]))
    except (IndexError, KeyError):
        pass
    try:
        if addon_row["detected_version_dotted"]:
            return (1, vc.sort_key(addon_row["detected_version_dotted"]))
    except (IndexError, KeyError):
        pass
    try:
        if addon_row["detected_version_plain"]:
            return (1, vc.sort_key(addon_row["detected_version_plain"]))
    except (IndexError, KeyError):
        pass
    return (0, ())


def _addon_containing_dir(addon_row) -> Path:
    """
    Return the directory that actually contains addon_row's archive.
    nas_path means different things depending on how the addon was found —
    for a subfolder-style addon it's already a directory; for a loose
    sibling archive it's the archive file itself (see scanner.py's
    _scan_one_addon_item) — this normalizes both to "the directory to hand
    to extract_archive()".
    """
    p = Path(addon_row["nas_path"])
    return p if p.is_dir() else p.parent


def _run_addon_installer(addon_row, prefix_path: Path, wine_bin: str,
                         tmp_base: Path, progress_cb: Callable = None) -> bool:
    """
    Extract (if archived) one addon and run its installer/exe via Wine in
    the given, already-created prefix — the SAME prefix the base game was
    just installed into, never a new one. Returns True if the installer
    process completed without a timeout/missing-binary error.

    Like the base install flows, this can't reliably distinguish "the
    installer ran and genuinely succeeded" from "it ran and silently did
    nothing" for arbitrary third-party installers — this mirrors the same
    best-effort completion check the base flows already use.
    """
    archive_name = addon_row["archive_name"]
    file_type    = addon_row["file_type"]

    if archive_name and file_type in ("rar", "7zip", "zip"):
        containing_dir = _addon_containing_dir(addon_row)
        tmp_path = tmp_base / f"addon_{addon_row['id']}"
        ok = extract_archive(str(containing_dir), archive_name, file_type,
                             tmp_path, progress_cb)
        if not ok:
            log.error("Addon extraction failed: %s", archive_name)
            return False
        search_root = tmp_path
    else:
        # Loose exe(s) directly at nas_path, nothing to extract
        search_root = Path(addon_row["nas_path"])
        if search_root.is_file():
            search_root = search_root.parent

    installer_exe = find_installer_exe(search_root) or find_game_exe(search_root)
    if not installer_exe:
        log.warning("No installer/exe found for addon at %s", search_root)
        return False

    env = _build_wine_env(wine_bin, prefix_path)
    try:
        cmd = ([wine_bin, "run", str(installer_exe)]
               if Path(wine_bin).name == "proton"
               else [wine_bin, str(installer_exe)])
        subprocess.run(cmd, env=env, timeout=1800)
        return True
    except subprocess.TimeoutExpired:
        log.error("Addon installer timed out: %s", installer_exe)
        return False
    except FileNotFoundError:
        log.error("wine not found while installing addon: %s", installer_exe)
        return False



def _record_installed_version(game_id: int, addon_result: dict, archive_name,
                              exe_path, folder_name: str) -> None:
    """Installed version after an install: an applied update's version wins;
    otherwise it's the game's NAS version (version + build, including a manual
    edit); failing that, whatever the archive/exe/folder names carry."""
    applied = addon_result.get("installed_version") or {}
    if any(applied.get(k) for k in ("dotted", "plain", "date")):
        db.set_installed_version(game_id, **applied)
        return
    if db.seed_installed_from_nas(game_id):
        return
    v = scanner.detect_addon_version(
        archive_name, [exe_path.name] if exe_path else [], folder_name)
    if v["dotted"] or v["plain"] or v["date"]:
        db.set_installed_version(game_id, **v)

def _install_pending_addons(game_id: int, prefix_path: Path, wine_bin: str,
                            selected_addon_ids, tmp_base: Path,
                            progress_cb: Callable = None) -> dict:
    """
    Apply selected update/installable-DLC/crackfix addons, in the confirmed
    order: updates first (ascending version, respecting update_patch_mode),
    then installable DLC, then crackfix — all run via Wine in the SAME
    prefix the base game was just installed into.

    selected_addon_ids: set/list of game_addons.id the user left checked in
    the Install dialog's Updates & DLC section. Addons not in this set are
    skipped entirely — this is how unchecking a box in the UI takes effect.
    Pass None to apply every pending addon found (reserved for a future
    automatic "install all pending updates" action — not currently used by
    the Install dialog).

    Already-installed addons are always skipped regardless of selection, as
    a safety net against ever reapplying — matches the decision that DLC
    only installs if not already installed, extended defensively to
    updates/crackfix too.

    Bonus content is NEVER applied here regardless of selection — it has no
    install pipeline at all, only the separate manual extract action.

    Returns:
        {
            "failed": list[str],            -- addon display names that failed
            "installed_version": {           -- from the highest UPDATE applied,
                "dotted": str|None,           -- for seeding installs.installed_version_*
                "plain":  str|None,
                "date":   str|None,
            },
        }
    """
    def _selected(addon_row) -> bool:
        return selected_addon_ids is None or addon_row["id"] in selected_addon_ids

    failed: list = []
    installed_version = {"dotted": None, "plain": None, "date": None}

    # ── Updates — ascending version order ──────────────────────────────────
    updates = [a for a in db.get_addons_for_game(game_id, "update")
              if _selected(a) and not a["installed"]]
    updates.sort(key=_addon_sort_key)

    game = db.get_game(game_id)
    patch_mode = "incremental"
    if game and "update_patch_mode" in game.keys() and game["update_patch_mode"]:
        patch_mode = game["update_patch_mode"]
    if patch_mode == "cumulative" and updates:
        # Only the single highest pending update needs applying — it's a
        # full replacement patch, not a delta requiring the ones before it.
        updates = [updates[-1]]

    for addon in updates:
        label = addon["archive_name"] or Path(addon["nas_path"]).name
        if progress_cb:
            progress_cb("Installing updates", 0, f"Applying update: {label}…")
        ok = _run_addon_installer(addon, prefix_path, wine_bin, tmp_base, progress_cb)
        if ok:
            db.mark_addon_installed(addon["id"])
            if addon["detected_version_date"]:
                installed_version["date"] = addon["detected_version_date"]
            elif addon["detected_version_dotted"]:
                installed_version["dotted"] = addon["detected_version_dotted"]
            elif addon["detected_version_plain"]:
                installed_version["plain"] = addon["detected_version_plain"]
        else:
            failed.append(label)
            log.warning("Update failed to apply, continuing with remaining addons: %s", label)

    # ── Installable DLC — order doesn't matter between DLC items ──────────
    dlc_items = [a for a in db.get_addons_for_game(game_id, "installable_dlc")
                if _selected(a) and not a["installed"]]
    for addon in dlc_items:
        label = addon["archive_name"] or Path(addon["nas_path"]).name
        if progress_cb:
            progress_cb("Installing DLC", 0, f"Installing DLC: {label}…")
        ok = _run_addon_installer(addon, prefix_path, wine_bin, tmp_base, progress_cb)
        if ok:
            db.mark_addon_installed(addon["id"])
        else:
            failed.append(label)
            log.warning("DLC failed to install, continuing with remaining addons: %s", label)

    # ── Crackfix — always applies if selected, no version gating ──────────
    crackfixes = [a for a in db.get_addons_for_game(game_id, "crackfix")
                 if _selected(a) and not a["installed"]]
    for addon in crackfixes:
        label = addon["archive_name"] or Path(addon["nas_path"]).name
        if progress_cb:
            progress_cb("Applying crackfix", 0, f"Applying: {label}…")
        ok = _run_addon_installer(addon, prefix_path, wine_bin, tmp_base, progress_cb)
        if ok:
            db.mark_addon_installed(addon["id"])
        else:
            failed.append(label)
            log.warning("Crackfix failed to apply, continuing: %s", label)

    return {"failed": failed, "installed_version": installed_version}


class _InstallCtx:
    """Everything the install flows share, resolved once by run_install()."""

    def __init__(self, game_id: int, game, options: dict, progress_cb):
        self.game_id      = game_id
        self.game         = game
        self.options      = options
        self.launch_kwargs = ({"launch_options": options["launch_options"]}
                              if "launch_options" in options else {})
        self.progress_cb  = progress_cb
        self.title        = game["title"] or game["display_name"] or game["folder_name"]
        self.nas_path     = game["nas_path"]
        self.file_type    = game["file_type"]
        self.archive_name = game["archive_name"] or ""
        self.install_tag  = options.get("install_tag") or game["install_tag"]
        self.prefix_name  = (options.get("wine_prefix_name")
                             or make_prefix_name(game["folder_name"]))
        self.prefix_path  = _wine_prefix_root() / self.prefix_name
        self.tmp_base     = Path(db.get_setting("tmp_path",
                                                str(Path.home() / "Games" / ".tmp")))
        self.tmp_path     = self.tmp_base / game["folder_name"]
        install_paths     = db.get_install_paths()
        game_path         = Path(options.get("game_path") or
                                 (install_paths[0] if install_paths else
                                  str(Path.home() / "Games")))
        self.game_dest    = game_path / game["folder_name"]
        self.portable_direct = (self.install_tag == "portable"
                                and self.file_type in ("rar", "7zip", "zip"))
        self.proton_value = ""
        self.wine_bin     = "wine"
        self.source_path  = None

    def prog(self, stage, pct, msg):
        if self.progress_cb:
            self.progress_cb(stage, pct, msg)
        log.info("[%s] %d%% — %s", stage, pct, msg)

    def fail(self, error, cancelled=False, tmp_path=None):
        return {
            "success":   False,
            "error":     error,
            "tmp_path":  str(self.tmp_path if tmp_path is None else tmp_path),
            "cancelled": cancelled,
        }


def run_install(game_id: int, options: dict, progress_cb: Callable = None) -> dict:
    from library import library_tools
    return library_tools.tracked_install(_run_install, game_id, options, progress_cb)


def _run_install(game_id: int, options: dict, progress_cb: Callable = None) -> dict:
    """
    Full install pipeline.

    options = {
        'wine_prefix_name': str,
        'game_path':        str,
        'launcher_type':    str,
        'redists':          list[str],
        'cleanup_tmp':      bool,
        'proton_version':   str,
        'install_tag':      str,
    }

    All result dicts include 'tmp_path' so the caller can offer cleanup on
    failure, and 'cancelled' flag when Wine exited without installing anything.
    """
    game = db.get_game(game_id)
    if not game:
        return {"success": False, "error": "Game not found",
                "tmp_path": "", "cancelled": False}

    install_tag = options.get("install_tag") or game["install_tag"]
    if install_tag == "emulator":
        from emulation import console_games
        _res = console_games.install_console_game(
            game_id, options.get("game_path") or "", progress_cb)
        _res.setdefault("tmp_path", "")
        _res.setdefault("cancelled", False)
        return _res

    ctx = _InstallCtx(game_id, game, options, progress_cb)
    folder = game["folder_name"]
    if not folder or folder in (".", "..") or Path(folder).name != folder:
        return ctx.fail("Invalid game folder name.", tmp_path="")
    if install_tag == "portable":
        try:
            dest, source = ctx.game_dest.resolve(), Path(ctx.nas_path).resolve()
            if dest == source or source in dest.parents or dest in source.parents:
                return ctx.fail("The install and source folders overlap.", tmp_path="")
        except (OSError, RuntimeError) as e:
            return ctx.fail(f"Invalid install location: {e}", tmp_path="")
    _resolve_install_wine(ctx)

    err = _extract_install_source(ctx)
    if err:
        return err

    flow = {"iso": _install_iso_flow,
            "installer": _install_installer_flow,
            "portable": _install_portable_flow}.get(ctx.install_tag)
    if flow is None:
        return ctx.fail(f"Unknown install_tag: {ctx.install_tag}")
    return flow(ctx)


# ── run_install() steps ───────────────────────────────────────────────────────

def _resolve_install_wine(ctx: _InstallCtx):
    from launch import protondb as protondb_mod
    ctx.proton_value = ctx.options.get("proton_version", "")
    version_path = protondb_mod.get_version_path(ctx.proton_value)
    ctx.wine_bin = _resolve_wine_bin(version_path) if version_path else "wine"
    log.info("Using Wine/Proton binary: %s (version key: %s)",
             ctx.wine_bin, ctx.proton_value)


def _put_portable_files(ctx: _InstallCtx) -> Optional[dict]:
    replacing = ctx.game_dest.is_symlink() or ctx.game_dest.exists()

    def populate(folder):
        if ctx.portable_direct:
            if not extract_archive(ctx.nas_path, ctx.archive_name, ctx.file_type,
                                   folder, ctx.prog):
                return f"Extraction failed for {ctx.archive_name}"
        else:
            shutil.copytree(str(ctx.source_path), str(folder))
        if replacing and not find_game_exe(folder):
            return "No game executable found in game files"

    try:
        error = put_folder(ctx.game_dest, ctx.game_id, populate)
    except OSError as e:
        error = f"Copy failed: {e}"
    if error:
        # Only offer to clean up a *new* extraction, never a working install.
        if replacing:
            return ctx.fail(error, tmp_path="")
        return ctx.fail(error, tmp_path=ctx.game_dest if ctx.portable_direct else None)
    return None


def _extraction_stamp(ctx):
    """Keep completion local and tie it to this temp folder and every volume."""
    from library import archive_checks
    try:
        archive = Path(ctx.nas_path) / ctx.archive_name
        paths, missing = archive_checks.volumes(archive)
        if missing or ctx.tmp_path.is_symlink():
            return ""
        stat = ctx.tmp_path.stat()
        return f"{stat.st_dev}:{stat.st_ino}:{archive}:{archive_checks.signature(paths)}"
    except OSError:
        return ""


def _extract_install_source(ctx: _InstallCtx) -> Optional[dict]:
    """Sets ctx.source_path. Portable archives extract straight into the final
    install folder (no .tmp round trip); other archives extract to tmp
    (skipped if already populated from a previous attempt); loose folders
    install from the NAS directly. Returns a failure dict, or None."""
    if ctx.portable_direct:
        ctx.prog("Extracting", 0, f"Extracting {ctx.archive_name} to {ctx.game_dest}…")
        err = _put_portable_files(ctx)
        if err:
            return err
        ctx.source_path = ctx.game_dest
    elif ctx.file_type in ("rar", "7zip", "zip"):
        # A partial extraction can already have a setup.exe. Only trust a
        # completed run for this archive. Preserve any other files for review.
        marker = f"tmp_complete:{ctx.game_id}"
        if ctx.tmp_path.exists() or ctx.tmp_path.is_symlink():
            stamp = _extraction_stamp(ctx)
            if not stamp or stamp != db.get_setting(marker, ""):
                log.warning("Leaving previous extraction untouched at %s", ctx.tmp_path)
                ctx.tmp_path = Path(tempfile.mkdtemp(dir=ctx.tmp_base, prefix=".vaultplay-retry-"))
                with db.get_connection() as conn:
                    conn.execute("UPDATE install_jobs SET temp=? WHERE game_id=?",
                                 (str(ctx.tmp_path), ctx.game_id))
        if tmp_has_contents(ctx.tmp_path, ctx.archive_name):
            ctx.prog("Extracting", 100,
                     f"Using existing extracted files in {ctx.tmp_path.name} — skipping extraction.")
            log.info("Skipping extraction — tmp already populated: %s", ctx.tmp_path)
        else:
            db.set_setting(marker, "")
            ctx.prog("Extracting", 0, f"Extracting {ctx.archive_name}…")
            if not extract_archive(ctx.nas_path, ctx.archive_name, ctx.file_type,
                                   ctx.tmp_path, ctx.prog):
                return ctx.fail(f"Extraction failed for {ctx.archive_name}")
            db.set_setting(marker, _extraction_stamp(ctx))
        ctx.source_path = ctx.tmp_path
    else:
        ctx.source_path = Path(ctx.nas_path)
    return None


def _map_drives_if_auto(ctx: _InstallCtx, report_pct: Optional[int] = None):
    """Map external mounts as Wine drives unless the user chose to keep Wine's
    defaults (wine_drive_mapping = winetricks_default)."""
    if db.get_setting("wine_drive_mapping", "auto") != "auto":
        return
    mapped = map_all_drives(_resolve_actual_prefix(ctx.prefix_path, ctx.wine_bin))
    if report_pct is None:
        return
    if mapped:
        letters = ", ".join(f"{l.upper()}: → {p.name}" for l, p in mapped.items())
        ctx.prog("Mapping drives", report_pct, f"Mapped: {letters}")
    else:
        log.info("No external mount points found to map")


def _install_redists_if_any(ctx: _InstallCtx) -> list:
    if not ctx.options.get("redists"):
        return []
    return install_redists(ctx.prefix_path, ctx.options["redists"], ctx.prog,
                           force=ctx.options.get("force_redists", False),
                           wine_bin=ctx.wine_bin)


def _run_setup_exe(ctx: _InstallCtx, installer_exe: Path, pct: int):
    """Run a setup .exe under Wine, snapshotting every install path first so
    the new game folder can be found afterwards. Returns
    (before_snapshots, error_message_or_None)."""
    ctx.prog("Installing", pct, f"Running {installer_exe.name} via Wine…")
    env = _build_wine_env(ctx.wine_bin, ctx.prefix_path)
    all_install_paths = [Path(p) for p in db.get_install_paths()]
    before = {p: _snapshot_dir(p) for p in all_install_paths}
    log.info("Pre-install snapshot: watching %d install paths", len(all_install_paths))
    cmd = ([ctx.wine_bin, "run", str(installer_exe)]
           if Path(ctx.wine_bin).name == "proton"
           else [ctx.wine_bin, str(installer_exe)])
    try:
        subprocess.run(cmd, env=env, timeout=1800)
    except subprocess.TimeoutExpired:
        return before, "Installer timed out"
    except FileNotFoundError:
        return before, "wine not found"
    return before, None


def _resolve_install_icon(ctx: _InstallCtx, exe_path, fresh_game) -> str:
    """Icon priority: extracted from the exe (right aspect ratio, authentic),
    else the cached cover art."""
    icon_path = ""
    try:
        if exe_path and Path(str(exe_path)).exists():
            icon_cache = Path.home() / ".config" / "vaultplay" / "icons"
            safe = re.sub(r"[/\x00]", "_", ctx.title).strip()
            extracted = extract_exe_icon(Path(str(exe_path)), icon_cache / safe)
            if extracted:
                icon_path = extracted
        if not icon_path:
            icon_url = fresh_game["cover_url"] or ""
            if icon_url:
                cached = db.get_cached_art(icon_url)
                if cached:
                    icon_path = cached
    except Exception:
        log.debug("icon art cache lookup failed", exc_info=True)
    return icon_path


def _finish_install(ctx: _InstallCtx, exe_path, failed_redists: list,
                    record: dict, result: dict) -> dict:
    """Shared tail of every flow: tmp cleanup, the installs row, redist
    result, pending add-ons, installed version, and the success dict."""
    if ctx.options.get("cleanup_tmp", True) and ctx.source_path == ctx.tmp_path:
        _cleanup(ctx.tmp_path, True, ctx.prog)
    if ctx.launch_kwargs:
        from launch.launch_options import option_overrides
        record["launch_overrides"] = option_overrides(ctx.options["launch_options"])
    db.record_install(game_id=ctx.game_id, wine_prefix=str(ctx.prefix_path),
                      proton_version=ctx.proton_value, **record)
    _store_redist_result(ctx.game_id, ctx.options.get("redists"), failed_redists)

    # Update & DLC Install Support — apply pending updates/DLC/crackfix
    addon_result = _install_pending_addons(
        ctx.game_id, ctx.prefix_path, ctx.wine_bin,
        ctx.options.get("selected_addon_ids"), ctx.tmp_base, ctx.prog)
    _record_installed_version(ctx.game_id, addon_result, ctx.archive_name, exe_path,
                              ctx.game["folder_name"])

    ctx.prog("Done", 100, f"'{ctx.title}' installed!")
    out = {"success": True, "error": None,
           "tmp_path": str(ctx.tmp_path), "cancelled": False,
           "failed_redists": failed_redists,
           "failed_addons": addon_result["failed"]}
    out.update(result)
    return out


def _finish_setup_exe_install(ctx: _InstallCtx, before_snapshots, failed_redists,
                              wait: bool) -> dict:
    """After a setup .exe ran (ISO or installer flow): find what it installed,
    make the launcher, record it."""
    exe_path, actual_install_path, exe_candidates = _detect_installed_exe(
        ctx.prefix_path, ctx.wine_bin, ctx.prefix_name, before_snapshots, ctx.prog,
        wait=wait)

    # Re-fetch game row here — metadata may have arrived since install started
    fresh_game = db.get_game(ctx.game_id) or ctx.game
    icon_path = _resolve_install_icon(ctx, exe_path, fresh_game)

    launch_cmd = launch_cwd = launch_icon = ""
    if exe_path:
        game_dir = str(actual_install_path) if actual_install_path else ""
        launch_cmd, launch_cwd, _ = _extract_launch_info(
            ctx.title, ctx.prefix_path, str(exe_path), ctx.wine_bin, game_dir,
            game_id=ctx.game_id, engine=_game_engine(fresh_game), **ctx.launch_kwargs)
        launch_icon = icon_path   # our resolved icon, not _extract_launch_info's

    desktop_path = create_direct_desktop(ctx.title, launch_cmd, launch_cwd, launch_icon, game_id=ctx.game_id)
    return _finish_install(
        ctx, exe_path, failed_redists,
        record=dict(install_path=actual_install_path or str(ctx.prefix_path),
                    exe_path=str(exe_path) if exe_path else "",
                    desktop_path=desktop_path, launch_cmd=launch_cmd,
                    launch_cwd=launch_cwd, launch_icon=launch_icon),
        result={"exe_path": str(exe_path) if exe_path else "",
                "desktop_path": desktop_path,
                "exe_candidates": [str(c) for c in exe_candidates]})


# ── The three install flows ───────────────────────────────────────────────────

def _install_iso_flow(ctx: _InstallCtx) -> dict:
    ctx.prog("Finding ISO", 10, "Locating .iso file…")
    choose = ctx.options.get("choose_installer")
    if choose:
        images = sorted(p for p in ctx.source_path.rglob("*") if p.suffix.lower() == ".iso"
                        and p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(ctx.source_path.resolve()))
        iso_file = choose(ctx.source_path, images) if len(images) > 1 else next(iter(images), None)
    else:
        iso_file = _find_iso(ctx.source_path)
    if not iso_file:
        return ctx.fail("No .iso file found after extraction")

    # Forcibly detach any stale loop device from a previous failed attempt
    force_unmount_iso(iso_file)

    ctx.prog("Mounting ISO", 20, f"Mounting {iso_file.name}…")
    mount_point, mount_method, loop_dev = mount_iso(iso_file)
    if not mount_point:
        return ctx.fail("Could not mount ISO. Make sure udisksctl is available.")

    ctx.prog("Finding setup", 30, "Looking for installer in ISO…")
    installer_exe = _setup_choice(ctx, mount_point)
    if not installer_exe:
        unmount_iso(mount_point, mount_method, loop_dev)
        return ctx.fail("No installer .exe found in ISO")

    ctx.prog("Creating Wine prefix", 40, f"Prefix: {ctx.prefix_name}")
    _prepare_prefix_baseline(ctx.prefix_path, ctx.wine_bin, ctx.prefix_name, ctx.prog)
    _map_drives_if_auto(ctx, report_pct=42)
    failed_redists = _install_redists_if_any(ctx)

    before, err = _run_setup_exe(ctx, installer_exe, 60)
    if err:
        unmount_iso(mount_point, mount_method, loop_dev)
        return ctx.fail(err)

    _wait_for_prefix_idle(ctx.prefix_path, ctx.wine_bin, ctx.prog)
    ctx.prog("Unmounting ISO", 90, "Cleaning up ISO mount…")
    unmount_iso(mount_point, mount_method, loop_dev)
    return _finish_setup_exe_install(ctx, before, failed_redists, wait=False)


def _install_installer_flow(ctx: _InstallCtx) -> dict:
    ctx.prog("Finding installer", 10, "Locating setup .exe…")
    installer_exe = _setup_choice(ctx, ctx.source_path)
    if not installer_exe:
        return ctx.fail("No installer .exe found")

    ctx.prog("Creating Wine prefix", 20, f"Prefix: {ctx.prefix_name}")
    _prepare_prefix_baseline(ctx.prefix_path, ctx.wine_bin, ctx.prefix_name, ctx.prog)
    _map_drives_if_auto(ctx)
    failed_redists = _install_redists_if_any(ctx)

    before, err = _run_setup_exe(ctx, installer_exe, 50)
    if err:
        return ctx.fail(err)
    return _finish_setup_exe_install(ctx, before, failed_redists, wait=True)


def _install_portable_flow(ctx: _InstallCtx) -> dict:
    ctx.prog("Creating Wine prefix", 10, f"Prefix: {ctx.prefix_name}")
    create_wine_prefix(ctx.prefix_path, ctx.prog, wine_bin=ctx.wine_bin)
    _map_drives_if_auto(ctx)
    failed_redists = _install_redists_if_any(ctx)

    if not ctx.portable_direct:
        ctx.prog("Copying files", 40, f"Copying to {ctx.game_dest}…")
        err = _put_portable_files(ctx)
        if err:
            return err

    ctx.prog("Finding game exe", 70, "Locating launch executable…")
    exe_path = find_game_exe(ctx.game_dest)
    if not exe_path:
        return ctx.fail("No game executable found in game files")

    fresh_game = db.get_game(ctx.game_id) or ctx.game
    icon_path = _resolve_install_icon(ctx, exe_path, fresh_game)

    ctx.prog("Creating launcher", 85, "Generating .desktop launcher…")
    launch_cmd, launch_cwd, _ = _extract_launch_info(
        ctx.title, ctx.prefix_path, str(exe_path), ctx.wine_bin, str(ctx.game_dest),
        game_id=ctx.game_id, engine=_game_engine(fresh_game), **ctx.launch_kwargs)
    launch_icon = icon_path
    desktop_path = create_direct_desktop(ctx.title, launch_cmd, launch_cwd, launch_icon, game_id=ctx.game_id)

    return _finish_install(
        ctx, exe_path, failed_redists,
        record=dict(install_path=str(ctx.game_dest), exe_path=str(exe_path),
                    game_path=str(ctx.game_dest), launcher_type="direct",
                    desktop_path=desktop_path, script_path="",
                    launch_cmd=launch_cmd, launch_cwd=launch_cwd,
                    launch_icon=launch_icon),
        result={"exe_path": str(exe_path), "desktop_path": desktop_path,
                "script_path": ""})


# ── Cogwheel Menu actions ──────────────────────────────────────────────────
# Both of these operate on an EXISTING install — never create a new Wine
# prefix, never re-extract, never touch game files. They exist so the
# Cogwheel Menu (see game_detail.py) can change one thing about an install
# without re-running the full install pipeline.

def parse_wine_bin_from_cmd(launch_cmd: str) -> str:
    """
    Extract the Wine or Proton binary path/name from a launch command string
    like:
        env WINEPREFIX="..." STEAM_COMPAT_DATA_PATH="..." "/path/to/proton" run "game.exe"
        env WINEPREFIX="..." wine "game.exe"
        gamemoderun env WINEPREFIX="..." "/path/to/proton" run "game.exe"

    Scans tokens left-to-right, skips 'env', KEY=VALUE pairs, and known
    wrapper commands (see _LAUNCH_WRAPPERS below), returns the first
    remaining token. Falls back to "wine" if nothing recognisable is
    found. Centralized here (rather than duplicated) so both game_detail.py
    (deciding which PlaytimeWatcher wait strategy to use, and which
    directory Save Backup snapshots/diffs) and cogwheel_menu.py
    (defaulting the Proton/Wine version picker to what's actually in use)
    stay in sync — never hardcode "wine" at either call site.

    _LAUNCH_WRAPPERS must track every wrapper launch_options.py's
    apply_to_launch_cmd() can prepend to the FULL command (currently just
    "gamemoderun" — see its GameMode section). Missing a wrapper here
    doesn't just mislabel the binary: is_proton()/_resolve_actual_prefix()
    both key off this return value, so a wrapper leaking through silently
    breaks Proton detection — Save Backup snapshots/diffs the wrong
    directory (plain-Wine drive_c instead of Proton's pfx/drive_c) and
    PlaytimeWatcher picks the wrong wait strategy, both without raising
    any error.
    """
    if not launch_cmd:
        return "wine"
    import shlex
    try:
        tokens = shlex.split(launch_cmd)
    except ValueError:
        tokens = launch_cmd.split()

    _LAUNCH_WRAPPERS = {"gamemoderun"}

    for token in tokens:
        if token == "env" or token in _LAUNCH_WRAPPERS:
            continue
        if "=" in token and not token.startswith("/") and not token.startswith('"'):
            continue
        return token

    return "wine"


def regenerate_launch(game_id: int, proton_version: str,
                      ignore_shortcuts: bool = False, *, launch_options=None) -> dict:
    """
    Re-point an existing install at a different Proton/Wine version:
    resolves the new wine_bin, rebuilds launch_cmd/launch_cwd via
    _extract_launch_info() (same logic run_install() uses), rewrites the
    .desktop file in place, and stores the new proton_version + launch
    fields on the installs row.

    Does NOT create a new prefix, re-run redists, or touch game files —
    the existing Wine prefix at the stored wine_prefix path is reused as-is.
    If that prefix has never been initialized for the new version's Wine
    build, the next launch will show whatever Wine's own first-run behavior
    is; this function only changes what gets launched, not the prefix state.

    Returns {"success": bool, "error": str|None, "launch_cmd": str}.
    """
    game = db.get_game(game_id)
    if not game or not game["is_installed"]:
        return {"success": False, "error": "Game is not installed", "launch_cmd": ""}

    exe_path = (game["exe_path"] or "").strip()
    if not exe_path or not Path(exe_path).is_file():
        return {"success": False,
                "error": "No valid executable on record for this install — "
                         "set the executable path first.",
                "launch_cmd": ""}

    prefix_path = Path(game["wine_prefix"] or "")
    if not (game["wine_prefix"] or "").strip() or not prefix_path.is_dir():
        return {"success": False,
                "error": "Wine prefix not found on disk — set the prefix path first.",
                "launch_cmd": ""}

    from launch import protondb as protondb_mod
    version_path = protondb_mod.get_version_path(proton_version)
    if proton_version and proton_version != "system-wine" and (
            not version_path or not protondb_mod.runner_executable(Path(version_path))):
        return {"success": False, "error": "Selected runner is no longer installed.", "launch_cmd": ""}
    wine_bin = _resolve_wine_bin(version_path) if version_path else "wine"

    title = game["title"] or game["display_name"] or game["folder_name"]
    game_dir = str(Path(game["install_path"])) if game["install_path"] else str(Path(exe_path).parent)

    launch_cmd, launch_cwd, _ = _extract_launch_info(
        title, prefix_path, exe_path, wine_bin, game_dir,
        game_id=game_id, engine=_game_engine(game),
        use_shortcuts=not ignore_shortcuts, launch_options=launch_options)

    icon_path = game["launch_icon"] or ""
    if ignore_shortcuts:
        # Explicit exe change — the old icon belonged to the old exe.
        try:
            icon_cache = Path.home() / ".config" / "vaultplay" / "icons"
            safe = re.sub(r"[/\x00]", "_", title).strip()
            extracted = extract_exe_icon(Path(exe_path), icon_cache / safe)
            if extracted:
                icon_path = extracted
        except Exception:
            log.debug("exe icon extraction failed for %s", exe_path, exc_info=True)
    desktop_error = ""
    try:
        desktop_path = create_direct_desktop(title, launch_cmd, launch_cwd, icon_path, game_id=game_id)
    except Exception as e:
        desktop_error = f"Could not write the desktop launcher: {e}"
        log.error("regenerate_launch: failed to rewrite .desktop for game %d: %s", game_id, e)
        desktop_path = game["desktop_path"] or ""

    from launch.launch_options import option_overrides
    db.update_install_fields(
        game_id,
        launch_overrides=option_overrides(launch_options) if launch_options is not None else None,
        proton_version=proton_version,
        launch_cmd=launch_cmd,
        launch_cwd=launch_cwd,
        desktop_path=desktop_path,
        launch_icon=icon_path,
    )
    log.info("regenerate_launch: game %d now launches via %s (%s)",
             game_id, wine_bin, proton_version or "(default)")
    return {"success": True, "error": None, "launch_cmd": launch_cmd,
            "desktop_error": desktop_error}


def rerun_redists(game_id: int, redists: list, force: bool = True,
                  progress_cb: Optional[Callable] = None) -> dict:
    """
    Re-run winetricks against an existing install's Wine prefix with a
    (possibly edited) redist list, then persist that list on the installs
    row so the Cogwheel's "Edit Redistributables" dialog pre-checks the
    same set next time.

    force=True by default here (unlike the initial install flow) — this
    action exists specifically for the user to add a verb they realize is
    missing, or to force a clean reinstall of one that's misbehaving; a
    silent no-op skip on "already installed" would defeat the point of
    reaching for this action in the first place. Pass force=False to keep
    the normal skip-already-installed behavior instead.

    Returns {"success": bool, "error": str|None, "failed": list[str]}.
    Per the Cogwheel Menu spec, callers MUST check "failed" and show it —
    install_redists() already reports failures instead of swallowing them,
    and this call site needs to preserve that, not silently drop it.
    """
    game = db.get_game(game_id)
    if not game or not game["is_installed"]:
        return {"success": False, "error": "Game is not installed", "failed": []}

    prefix_path = Path(game["wine_prefix"] or "")
    if not (game["wine_prefix"] or "").strip() or not prefix_path.is_dir():
        return {"success": False,
                "error": "Wine prefix not found on disk — set the prefix path first.",
                "failed": []}

    redists = normalize_redists(redists)
    from launch import protondb as protondb_mod
    wine_bin = "wine"
    pv = (game["proton_version"] or "").strip()
    if pv:
        vp = protondb_mod.get_version_path(pv)
        if vp:
            wine_bin = _resolve_wine_bin(vp)
    if wine_bin == "wine":
        wine_bin = parse_wine_bin_from_cmd(game["launch_cmd"] or "")

    failed = install_redists(prefix_path, redists, progress_cb,
                             force=force, wine_bin=wine_bin)
    db.update_install_fields(game_id, redists=redists, redists_failed=failed)
    log.info("rerun_redists: game %d — %d requested, %d failed",
             game_id, len(redists), len(failed))
    return {"success": True, "error": None, "failed": failed}


def _cleanup(tmp_path: Path, do_cleanup: bool, prog: Callable):
    if do_cleanup and tmp_path.exists():
        prog("Cleanup", 95, "Removing temp files…")
        try:
            shutil.rmtree(tmp_path)
        except Exception as e:
            log.warning("Cleanup failed: %s", e)
