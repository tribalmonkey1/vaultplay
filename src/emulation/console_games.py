"""
console_games.py - install + launch for emulated (console) games

A console game is "installed" once its files are on this computer. There is no
Wine prefix, Proton, redistributables or desktop shortcut:

  install  = extract the NAS archive, or - when the game isn't an archive
             (a folder of ROM files, or a single .xci/.nsp/.nsz/.iso) - copy
             it as-is, into <install path>/<game name>, then record an
             installs row.
  launch   = <emulator command from Settings -> Emulation> + args_template
             with {rom} replaced by the launch file found in the install.
  uninstall = the normal uninstall dialog (no prefix to delete).
"""

import logging
import os
import shlex
import shutil
import tempfile
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import db
from emulation import emulators
from install.install_files import put_folder
from install.uninstall_guard import block_reason
from emulation import platforms

log = logging.getLogger(__name__)

EMULATOR_TAG = "emulator"

# Folder-style games: what to look for inside the install.
_NESTED = {
    "ps3":  {"names": ("eboot.bin",), "exts": ()},
    "wiiu": {"names": (), "exts": (".rpx",)},
}
# Several files could match; a playlist / cue sheet beats the raw track files.
_PREFER = (".m3u", ".cue", ".gdi", ".mdf", ".chd", ".rvz", ".wbfs", ".iso")


def is_console_game(game) -> bool:
    """True for a game row/dict that uses the emulator flow."""
    try:
        if (game["install_tag"] or "") == EMULATOR_TAG:
            return True
    except (KeyError, IndexError, TypeError):
        pass
    try:
        return (game["install_method"] or "") == EMULATOR_TAG
    except (KeyError, IndexError, TypeError):
        return False


# ── Finding the file to launch ────────────────────────────────────────────────

def find_launch_file(root, platform: str, rom_exts=None) -> Optional[Path]:
    """The file to hand to the emulator, searched inside `root` (or `root`
    itself if it is a file). None when nothing suitable is found."""
    root = Path(root)
    if root.is_file():
        return root
    if not root.is_dir():
        return None
    exts = tuple(x.lower() for x in (rom_exts or emulators.default_extensions(platform)))

    spec = _NESTED.get(platform)
    if spec:
        best = None
        for dirpath, dirnames, filenames in os.walk(root):
            depth = len(Path(dirpath).relative_to(root).parts)
            if depth > 6:
                dirnames[:] = []
                continue
            for f in filenames:
                n = f.lower()
                if n in spec["names"] or (spec["exts"] and n.endswith(spec["exts"])):
                    cand = Path(dirpath) / f
                    key = (depth, str(cand).lower())
                    if best is None or key < best[0]:
                        best = (key, cand)
        if best:
            return best[1]

    found: List[Tuple[Path, int]] = []
    for dirpath, dirs, filenames in os.walk(root):
        if Path(dirpath) == root:
            # DLC / updates installed with the game — never the file to launch
            dirs[:] = [d for d in dirs if d not in ADDON_DIRS.values()]
        for f in filenames:
            if exts and f.lower().endswith(exts):
                p = Path(dirpath) / f
                try:
                    found.append((p, p.stat().st_size))
                except OSError:
                    pass
    if not found:
        return None

    def rank(item):
        p, size = item
        n = p.name.lower()
        pref = next((i for i, x in enumerate(_PREFER) if n.endswith(x)), len(_PREFER))
        return (pref, len(p.relative_to(root).parts), -size, n)

    found.sort(key=rank)
    return found[0][0]


# ── Install ───────────────────────────────────────────────────────────────────

_CHUNK = 8 * 1024 * 1024


def _copy_files(files, target_for, progress_cb) -> None:
    """Copy [(source Path, size)] to target_for(source), reporting progress by
    bytes (a single .xci can be many GB, so per-file progress isn't enough).
    Raises OSError on a failure, including not enough free space."""
    total = sum(sz for _p, sz in files)
    first_target = target_for(files[0][0]) if files else None
    if first_target is not None and total:
        probe = first_target.parent
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        free = shutil.disk_usage(probe).free
        if free < total + (64 << 20):
            raise OSError(
                f"Not enough free space on {probe}: need "
                f"{total // 1048576} MB, only {free // 1048576} MB free.")
    done = 0
    last_pct = -1
    for src, _sz in files:
        target = target_for(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(src, "rb") as fi, open(target, "wb") as fo:
            while True:
                buf = fi.read(_CHUNK)
                if not buf:
                    break
                fo.write(buf)
                done += len(buf)
                if progress_cb and total:
                    pct = min(99, int(done * 100 / total))
                    if pct != last_pct:
                        last_pct = pct
                        progress_cb("Copying", pct,
                                    f"Copying {src.name}…  "
                                    f"{done // 1048576} / {total // 1048576} MB")
        try:
            shutil.copystat(src, target)
        except OSError:
            pass


def _copy_tree(src: Path, dest: Path, progress_cb) -> None:
    files = []
    for dirpath, _d, names in os.walk(src):
        for n in names:
            p = Path(dirpath) / n
            try:
                files.append((p, p.stat().st_size))
            except OSError:
                files.append((p, 0))
    dest.mkdir(parents=True, exist_ok=True)
    _copy_files(files, lambda p: dest / p.relative_to(src), progress_cb)


def _copy_single_file(src: Path, target: Path, progress_cb) -> None:
    """A game that is one file (.xci / .nsp / .nsz / .iso ...): copied as-is,
    never extracted, to exactly `target`. Written to a .part file first, so a
    cancelled/failed copy never leaves a broken game (or clobbers a good one)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".vaultplay-copy-", dir=target.parent) as tmp:
        part = Path(tmp) / "game.part"
        _copy_files([(src, src.stat().st_size)], lambda p: part, progress_cb)
        os.replace(part, target)


def _install_key(platform: str) -> str:
    return f"console_install_path.{platform}"


def get_platform_install_path(platform: str) -> str:
    """Where games for this console are copied to ('' = not set; the install
    paths from Settings -> Paths are used instead)."""
    try:
        return (db.get_setting(_install_key(platform), "") or "").strip()
    except Exception:
        return ""


def set_platform_install_path(platform: str, path: str) -> None:
    db.set_setting(_install_key(platform), (path or "").strip())


def default_install_root(platform: str) -> str:
    """The folder a console's games install into unless the user picks another
    in the install dialog: its own location, else the first install path."""
    own = get_platform_install_path(platform)
    if own:
        return os.path.expanduser(own)
    return (db.get_install_paths() or [str(Path.home() / "Games")])[0]


# Console games that are a FOLDER and the sub-folder that marks the game's root.
# The emulator only looks one level below the games folder:
#   <games folder>/<Game Name>/PS3_GAME/...
_GAME_ROOT_MARKER = {"ps3": "PS3_GAME"}

# Where add-ons are put inside a console game's install folder.
ADDON_DIRS = {"installable_dlc": "DLC", "update": "Updates"}


def _install_console_addons(game_id: int, dest: Path, prog) -> list:
    """Extract (or copy) the game's DLC and update add-ons from the NAS into
    <install>/DLC and <install>/Updates, and mark them installed. They go
    with the game: uninstalling deletes the install folder, add-ons included
    (db.remove_install resets their installed flags). Returns the names of
    any that failed."""
    from install import installer
    failed = []
    addons = [a for a in db.get_addons_for_game(game_id)
              if a["addon_type"] in ADDON_DIRS]
    for i, a in enumerate(addons):
        src = Path(a["nas_path"])
        name = a["archive_name"] or src.name
        target = dest / ADDON_DIRS[a["addon_type"]]
        folder = src if src.is_dir() else src.parent
        if not (folder / a["archive_name"] if a["archive_name"] else src).exists():
            log.warning("add-on %s is no longer on the NAS — skipped", name)
            failed.append(name)
            continue
        prog("Add-ons", int(100 * i / max(1, len(addons))), f"Adding {name}…")
        try:
            if a["archive_name"] and a["file_type"] in ("rar", "7zip", "zip"):
                ok = installer.extract_archive(str(folder), a["archive_name"],
                                               a["file_type"], target, prog)
            elif src.is_dir():
                _copy_tree(src, target / src.name, prog)
                ok = True
            elif src.is_file():
                target.mkdir(parents=True, exist_ok=True)
                _copy_single_file(src, target / src.name, prog)
                ok = True
            else:
                ok = False
        except OSError as e:
            log.warning("add-on %s: %s", name, e)
            ok = False
        if ok:
            db.mark_addon_installed(a["id"], True)
            log.info("Installed add-on with the game: %s", name)
        else:
            failed.append(name)
    return failed


def _find_marker_dir(root: Path, marker: str, max_depth: int = 5) -> Optional[Path]:
    """Shallowest directory called `marker` (any letter case) under root."""
    best = None
    for dirpath, dirnames, _files in os.walk(root):
        depth = len(Path(dirpath).relative_to(root).parts)
        if depth > max_depth:
            dirnames[:] = []
            continue
        for d in dirnames:
            if d.lower() == marker.lower():
                cand = Path(dirpath) / d
                key = (depth, str(cand).lower())
                if best is None or key < best[0]:
                    best = (key, cand)
    return best[1] if best else None


def _settle_game_folder(staging: Path, dest: Path, marker: str) -> None:
    """Move a freshly copied/extracted game from `staging` into `dest` so that
    dest/<marker>/ sits directly inside it - however many wrapper folders the
    NAS copy or the archive had (PS3_GAME, <Name>/PS3_GAME, <Name>/<Name>/...)."""
    found = _find_marker_dir(staging, marker)
    if found is not None:
        game_root = found.parent
    else:
        game_root = staging                      # no marker: drop plain wrapper folders
        while True:
            kids = list(game_root.iterdir())
            if len(kids) == 1 and kids[0].is_dir():
                game_root = kids[0]
            else:
                break
    dest.mkdir(parents=True, exist_ok=True)
    for child in list(game_root.iterdir()):
        target = dest / child.name
        if target.exists():
            raise OSError(f"{target} already exists")
        shutil.move(str(child), str(target))
    for child in dest.iterdir():                 # ps3_game -> PS3_GAME (Linux is case-sensitive)
        if child.is_dir() and child.name.lower() == marker.lower() and child.name != marker:
            child.rename(dest / marker)
    shutil.rmtree(staging, ignore_errors=True)


def _alt_3ds_name(name: str) -> str:
    """X.3ds -> X.cci (what an installed 3DS game is renamed to)."""
    return name[:-4] + ".cci" if name.lower().endswith(".3ds") else name


def _rename_3ds(path: Path) -> Path:
    """Azahar's launch formats don't list .3ds: the file is identical to a .cci,
    only the extension differs, so rename it (a single file or every .3ds in a
    game folder). Returns the (possibly new) install path."""
    try:
        if path.is_file():
            if path.suffix.lower() == ".3ds":
                new = path.with_name(_alt_3ds_name(path.name))
                if not new.exists():
                    path.rename(new)
                    return new
            return path
        for dp, _dn, files in os.walk(path):
            for f in files:
                if f.lower().endswith(".3ds"):
                    new = Path(dp) / _alt_3ds_name(f)
                    if not new.exists():
                        (Path(dp) / f).rename(new)
    except OSError as e:
        log.warning("could not rename .3ds to .cci: %s", e)
    return path


import re as _re

_ARCHIVE_FILE_RE = _re.compile(r"(\.(rar|zip|7z)|\.7z\.\d+)$", _re.IGNORECASE)


def _is_archive_file(path: Path) -> bool:
    """A single archive file that holds one game (GBA .zip, 3DS .rar, ...)."""
    return path.is_file() and bool(_ARCHIVE_FILE_RE.search(path.name))


def install_dest(game, game_path) -> Path:
    return Path(os.path.expanduser(str(game_path))) / game["folder_name"]


def _addon_warning(failed: list) -> str:
    return ("These add-ons couldn't be installed with the game: " + ", ".join(failed)
            if failed else "")


def _console_fail(msg: str) -> dict:
    return {"success": False, "error": msg, "install_path": "",
            "exe_path": "", "warning": ""}


def install_console_game(game_id: int, game_path: str = "",
                         progress_cb: Optional[Callable] = None) -> dict:
    """Put a console game on this computer and mark it installed.
    Returns {"success", "error", "install_path", "exe_path", "warning"}.

    Steps: work out where it goes → refuse unsafe folders →
    extract / copy → replace the previous install → DLC and updates → (3DS rename) → either
    hand over to the emulator (Azahar .cia, Vita3K .vpk) or record the
    launch file."""
    def prog(stage, pct, msg):
        if progress_cb:
            progress_cb(stage, pct, msg)
        log.info("[%s] %d%% - %s", stage, pct, msg)

    game = db.get_game(game_id)
    if not game:
        return _console_fail("Game not found")
    plat = db.get_game_platform(game_id)
    if platforms.is_pc(plat):
        return _console_fail("This game's category is set to PC, not a console.")

    title = game["title"] or game["display_name"] or game["folder_name"]
    t = _console_target(game, plat, game_path)

    err = _check_console_dest(t)
    if err:
        return _console_fail(err)
    if not t.nas.exists():
        return _console_fail(f"The game isn't reachable on the NAS:\n{t.nas}\n"
                             "Check that the NAS is mounted.")

    def populate(dest):
        return _put_console_files(t, dest, game["file_type"], game["archive_name"] or "", prog)

    try:
        t.dest.parent.mkdir(parents=True, exist_ok=True)
        if t.single:
            err = block_reason(str(t.dest), game_id) if t.dest.exists() else None
            err = err or populate(t.dest)
        else:
            if t.dest.exists():
                prog("Preparing", 0, f"Replacing existing files in {t.dest}…")
            err = put_folder(t.dest, game_id, populate)
    except OSError as e:
        err = f"Could not install to {t.dest}: {e}"
    if err:
        return _console_fail(err)

    # DLC / updates sitting beside the game on the NAS go with it.
    dest = t.dest
    addon_failed = _install_console_addons(game_id, dest, prog) if dest.is_dir() else []
    if plat == "3ds":
        dest = _rename_3ds(dest)

    cfg = db.get_emulator_config(plat) or {}
    res = _finish_via_emulator(game_id, plat, dest, cfg, title, addon_failed, prog)
    if res is not None:
        return res

    launch = find_launch_file(dest, plat, cfg.get("rom_extensions"))
    warning = _addon_warning(addon_failed)
    if launch is None:
        warning = ("Installed, but no game file was found to launch "
                   "(check the ROM file types in Settings → Emulation)."
                   + ("\n\n" + warning if warning else ""))
    _record_console_install(game_id, dest, launch)
    prog("Done", 100, f"'{title}' installed.")
    return {"success": True, "error": None, "install_path": str(dest),
            "exe_path": str(launch) if launch else "", "warning": warning}


# ── install_console_game() steps ──────────────────────────────────────────────

class _ConsoleTarget:
    """Where a console install comes from and goes to."""
    __slots__ = ("root_dir", "nas", "arch_file", "single", "dest", "marker")


def _console_target(game, plat: str, game_path: str) -> _ConsoleTarget:
    t = _ConsoleTarget()
    t.root_dir = game_path or default_install_root(plat)
    t.nas = Path(game["nas_path"])
    t.arch_file = _is_archive_file(t.nas)                 # one archive = one game
    t.single = t.nas.is_file() and not t.arch_file        # a lone .xci / .nsp / .iso ...
    # A single-file game is copied straight into the install folder (no
    # per-game subfolder); anything else gets <install folder>/<game name>/.
    t.dest = ((Path(os.path.expanduser(str(t.root_dir))) / t.nas.name) if t.single
              else install_dest(game, t.root_dir))
    t.marker = _GAME_ROOT_MARKER.get(plat)
    return t


def _check_console_dest(t: _ConsoleTarget) -> Optional[str]:
    """Refuse install folders that would wipe something important: home, /,
    the NAS itself, or the game's own NAS folder."""
    dest, nas = t.dest, t.nas
    try:
        root_res = Path(os.path.expanduser(str(t.root_dir))).resolve()
        if dest.is_symlink() or dest.resolve().parent != root_res:
            return f"Refusing to install outside {root_res}."
        if not t.single and dest.resolve() in (root_res, Path.home().resolve(), Path("/")):
            return f"Refusing to use {dest} as an install folder."
        if root_res in (Path.home().resolve(), Path("/")):
            return f"Refusing to use {root_res} as an install folder."
        if dest.resolve() in nas.resolve().parents:
            return "The install folder contains the source game."
        if nas.exists() and (dest.resolve() == nas.resolve()
                             or nas.resolve() in dest.resolve().parents):
            return ("The install folder can't be inside the NAS game folder, "
                    "or the same folder the game is already in.")
        nas_root = (db.get_setting("nas_path", "") or "").strip()
        if nas_root:
            nr = Path(nas_root).resolve()
            if root_res == nr or nr in root_res.parents:
                return ("The install folder can't be on the NAS "
                        f"({nas_root}). Pick a folder on this computer.")
    except (OSError, RuntimeError) as e:
        return f"Bad install location: {e}"
    return None


def _put_console_files(t: _ConsoleTarget, dest: Path, ftype: str, archive: str, prog) -> Optional[str]:
    """Extract the archive / copy the file or folder into place (via the
    staging folder for consoles whose game root must be found first, PS3)."""
    nas = t.nas
    staging = (Path(tempfile.mkdtemp(dir=dest.parent, prefix=".vaultplay-staging-"))
               if t.marker and not t.single else None)
    work = staging or dest
    if ftype in ("rar", "7zip", "zip") and archive and (nas.is_dir() or t.arch_file):
        from install import installer
        prog("Extracting", 0, f"Extracting {archive}…")
        if not installer.extract_archive(str(nas if nas.is_dir() else nas.parent),
                                         archive, ftype, work, prog):
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)
            return (f"Extraction failed for {archive}.\n"
                    "7z / unrar may be missing, or the archive is damaged.")
    elif nas.is_file():
        # Not an archive: copy it straight over (Switch .xci / .nsp / .nsz, a
        # single .iso, ...). Only this one file - never its neighbours.
        prog("Copying", 0, f"Copying {nas.name} to {dest.parent}…")
        try:
            _copy_single_file(nas, dest, prog)
        except OSError as e:
            return f"Copy failed: {e}"
    else:
        prog("Copying", 0, f"Copying {nas.name} to {t.dest}…")
        try:
            _copy_tree(nas, work, prog)
        except OSError as e:
            shutil.rmtree(work, ignore_errors=True)
            return f"Copy failed: {e}"

    if staging is not None:
        prog("Finishing", 99, "Arranging the game folder…")
        try:
            _settle_game_folder(staging, dest, t.marker)
        except OSError as e:
            shutil.rmtree(staging, ignore_errors=True)
            return f"Could not arrange the game folder: {e}"
    return None


def _record_console_install(game_id: int, dest: Path, launch):
    db.record_install(
        game_id=game_id,
        install_path=str(dest),
        wine_prefix="",
        install_method=EMULATOR_TAG,
        exe_path=str(launch) if launch else "",
        game_path=str(dest),
        launcher_type=EMULATOR_TAG,
    )
    db.seed_installed_from_nas(game_id)   # installed version = the NAS copy's


def _finish_via_emulator(game_id: int, plat: str, dest: Path, cfg: dict, title: str,
                         addon_failed: list, prog) -> Optional[dict]:
    """Azahar .cia / Vita3K .vpk: the game is installed INTO the emulator, not
    launched from a file. Returns the result for that case, or None when the
    normal launch-file install applies."""
    try:
        from emulation import console_assist
        assist = console_assist.prepare(plat, dest)
    except Exception as e:
        log.warning("emulator-side install check failed: %s", e)
        assist = None
    if not assist:
        return None
    main = console_assist.main_item(assist)
    if main is None:
        # Only extras need the emulator (a 3DS DLC .cia next to a .3ds/.cci
        # game): the game itself launches from its file, so record it now and
        # let the assist window walk through the DLC.
        launch = find_launch_file(dest, plat, cfg.get("rom_extensions"))
        if launch is not None and not console_assist.is_assist_file(plat, launch):
            assist["launch_file"] = str(launch)
            _record_console_install(game_id, dest, launch)
    elif main.get("target"):
        res = console_assist.complete(game_id, assist, dest)
        prog("Done", 100, f"'{title}' is already installed in the emulator.")
        return res
    prog("Done", 100, "Copied. Finish the install in the emulator.")
    return {"success": True, "error": None, "install_path": str(dest), "exe_path": "",
            "warning": _addon_warning(addon_failed), "assist": assist}


def picks_folder(platform: str) -> bool:
    """Consoles whose game is a FOLDER you launch from (PS3 -> EBOOT.BIN,
    Wii U -> .rpx); everywhere else a game is a single file."""
    return platform in _NESTED


def rom_filter(platform: str) -> str:
    """File-dialog filter for a console's game files."""
    cfg = db.get_emulator_config(platform) or {}
    exts = cfg.get("rom_extensions") or emulators.default_extensions(platform) or []
    pats = " ".join(f"*{e}" for e in exts if e)
    return (f"Game files ({pats});;All files (*)" if pats else "All files (*)")


def adopt_existing(game_id: int, path: str) -> dict:
    """'Already installed? Locate Game...': register an existing game file (or
    game folder) as the install without copying anything. The install IS the
    picked file/folder - uninstalling later removes only that."""
    game = db.get_game(game_id)
    if not game:
        return {"success": False, "error": "Game not found"}
    p = Path(os.path.expanduser(path))
    if not p.exists():
        return {"success": False, "error": f"Not found: {p}"}
    plat = db.get_game_platform(game_id)
    cfg = db.get_emulator_config(plat) or {}
    launch = find_launch_file(p, plat, cfg.get("rom_extensions"))
    db.record_install(
        game_id=game_id, install_path=str(p),
        wine_prefix="", install_method=EMULATOR_TAG,
        exe_path=str(launch) if launch else "",
        game_path=str(p), launcher_type=EMULATOR_TAG)
    db.seed_installed_from_nas(game_id)
    return {"success": True, "error": None, "exe_path": str(launch) if launch else ""}


def sync_installed() -> int:
    """After a scan: any console game whose file/folder is already in its
    console's install folder (Settings -> Emulation -> Copy games to, or an
    install path from Settings -> Paths) is registered as installed.
    Matches by file name (a copied game keeps its NAS file name). Returns how
    many games were newly marked installed."""
    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT g.id, g.folder_name, g.nas_path, c.platform_type "
            "FROM games g JOIN categories c ON c.folder_name = g.category "
            "WHERE g.install_tag = ? AND c.blacklisted = 0", (EMULATOR_TAG,)
        ).fetchall()
    if not rows:
        return 0

    def _real(p):
        try:
            return str(Path(os.path.expanduser(str(p))).resolve())
        except OSError:
            return str(p)

    # Install folders already owned by a NON-console game (a Windows install
    # under ~/Games, say). The general install paths are searched for console
    # games too, and matching is by name, so a PC "Final Fantasy IX" folder
    # used to be mistaken for the PS1 copy of the same game. A console game
    # must never claim a folder a PC game owns.
    with db.get_connection() as conn:
        owned = conn.execute(
            "SELECT i.game_id, i.install_path, g.install_tag FROM installs i "
            "JOIN games g ON g.id = i.game_id "
            "WHERE i.install_path IS NOT NULL AND i.install_path != ''"
        ).fetchall()
    pc_owned = {_real(r["install_path"]): r["game_id"]
                for r in owned if r["install_tag"] != EMULATOR_TAG}
    # Undo wrong matches recorded by earlier scans.
    for r in owned:
        if r["install_tag"] != EMULATOR_TAG:
            continue
        owner = pc_owned.get(_real(r["install_path"]))
        if owner is not None and owner != r["game_id"]:
            try:
                db.remove_install(r["game_id"])
                log.info("sync_installed: game %s is not installed at %s "
                         "(that folder belongs to game %s)",
                         r["game_id"], r["install_path"], owner)
            except Exception as e:
                log.warning("sync_installed: could not clear wrong install "
                            "for game %s: %s", r["game_id"], e)

    listings = {}

    def listing(root):
        if root not in listings:
            try:
                listings[root] = {e.name: Path(e.path) for e in os.scandir(root)}
            except OSError:
                listings[root] = {}
        return listings[root]

    marked = 0
    for gid, folder_name, nas_path, plat in rows:
        if not nas_path or not plat or platforms.is_pc(plat):
            continue
        roots = []
        own = get_platform_install_path(plat)
        for r in ([own] if own else []) + list(db.get_install_paths() or []):
            r = os.path.expanduser(r)
            if r and r not in roots and os.path.isdir(r):
                roots.append(r)
        base = Path(nas_path).name
        cfg = db.get_emulator_config(plat) or {}
        found = None          # (install path, launch file)
        for r in roots:
            ls = listing(r)
            hit = ls.get(base) or ls.get(_alt_3ds_name(base))
            if hit is not None and _real(hit) in pc_owned:
                hit = None                     # a PC game's install, not this one
            if hit is not None:
                launch = find_launch_file(hit, plat, cfg.get("rom_extensions"))
                from emulation import console_assist
                if launch is not None and console_assist.find_assist_files(plat, hit):
                    launch = None          # needs installing into the emulator first
                if launch is not None:
                    found = (hit, launch)
                    break
            sub = ls.get(folder_name)          # older layout: <root>/<name>/<file>
            if (sub is not None and sub.is_dir() and base != folder_name
                    and _real(sub) not in pc_owned):
                launch = find_launch_file(sub, plat, cfg.get("rom_extensions"))
                if launch is not None:
                    found = (sub, launch)
                    break
        if not found:
            continue
        try:
            g = db.get_game(gid)
            if g and g["is_installed"]:
                continue
            db.record_install(
                game_id=gid, install_path=str(found[0]), wine_prefix="",
                install_method=EMULATOR_TAG, exe_path=str(found[1]),
                game_path=str(found[0]), launcher_type=EMULATOR_TAG)
            db.seed_installed_from_nas(gid, only_if_empty=True)
            marked += 1
        except Exception as e:
            log.warning("sync_installed: could not register %s: %s", folder_name, e)
    return marked


# ── Launch ────────────────────────────────────────────────────────────────────

class LaunchError(Exception):
    """Message is shown to the user as-is."""


def launch_spec(game_id: int) -> Tuple[List[str], str]:
    """(argv, cwd) to start this console game. Raises LaunchError."""
    game = db.get_game(game_id)
    if not game:
        raise LaunchError("Game not found.")
    plat = db.get_game_platform(game_id)
    label = platforms.platform_label(plat)
    cfg = db.get_emulator_config(plat) or {}

    command = (cfg.get("emulator_path") or "").strip()
    if not command:
        raise LaunchError(f"No emulator is set for {label}.\n\n"
                          "Open Settings → Emulation, pick the emulator and "
                          "press Detect.")
    argv0 = emulators.split_command(command)
    if not argv0:
        raise LaunchError(f"The {label} emulator command is empty.")
    exe = argv0[0]
    if not (os.path.exists(exe) or shutil.which(exe)):
        raise LaunchError(f"The {label} emulator wasn't found:\n{exe}\n\n"
                          "Fix the path in Settings → Emulation.")

    rom = (game["exe_path"] or "").strip()
    if not rom or not Path(rom).exists():
        raise LaunchError("The game file for this install is missing:\n"
                          f"{rom or '(not set)'}\n\nReinstall it, or open the "
                          "game folder to check.")

    template = (cfg.get("args_template") or emulators.DEFAULT_ARGS).strip() \
        or emulators.DEFAULT_ARGS
    try:
        tokens = shlex.split(template)
    except ValueError:
        tokens = template.split()
    if not any("{rom}" in t for t in tokens):
        tokens.append("{rom}")
    args = [t.replace("{rom}", rom) for t in tokens]
    try:
        from emulation import console_assist
        _ov = console_assist.launch_args(plat, rom, tokens)
        if _ov is not None:
            args = _ov
    except Exception:
        log.warning("console_assist.launch_args failed; using default launch args", exc_info=True)

    # Fresh OS / fresh emulator install: point the emulator back at the
    # backed-up saves before the game starts. Never blocks the launch.
    try:
        from emulation import console_saves
        console_saves.ensure_linked(plat)
    except Exception:
        log.warning("console_saves.ensure_linked failed for %s", plat, exc_info=True)

    cwd = str(Path(rom).parent)
    return argv0 + args, cwd
