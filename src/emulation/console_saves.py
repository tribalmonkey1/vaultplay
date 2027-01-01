"""
console_saves.py - save backup for emulated (console) games.

PC games get a per-game save folder moved into the Save Backup location with a
symlink left behind. Consoles are different: an emulator keeps ALL its games'
saves in one folder (Switch: the emulator's "nand" folder), so the backup is
per console:

    <Save Backup location>/<Console>/<folder>      e.g. .../Game Saves/Switch/nand

and the emulator's own folder becomes a symlink to that backup, so the
emulator keeps reading and writing its saves exactly where it always did.

Where the emulator keeps its data is found from how it is installed, not
hardcoded: a portable `user` folder next to the emulator, the emulator's own
nand_directory setting, a Flatpak data folder, or the XDG data folder (what an
AppImage or a package install uses). A folder can always be set by hand.

Nothing is ever deleted before the copy is verified, and a folder that already
exists in both places is never merged or overwritten.
"""
import logging
import os
import shutil
import filecmp
import re
import time
from pathlib import Path
from typing import List, Optional, Tuple

import db
from emulation import emulators
from emulation import platforms

log = logging.getLogger(__name__)

SUPPORTED = {"switch", "ps3", "gamecube", "wii", "3ds", "gba", "ds", "ps1", "ps2", "xbox", "n64", "wiiu", "ps4", "psp", "vita", "xbox360"}

# emulator id -> how to find its save folder
#   kind "yuzu"    : <data dir>/nand            (Eden, Citron, yuzu)
#   kind "ryujinx" : <config dir>/bis/user      (Ryujinx, Ryubing)
#   kind "rpcs3"   : <config dir>/dev_hdd0/home/00000001   (RPCS3 user profile)
#   kind "dolphin" : <data dir>/dolphin-emu       (Dolphin; GameCube + Wii share it)
#   kind "redirect": mGBA, melonDS (saves next to each ROM), DuckStation and PCSX2 (memory
#                    cards and save states in their data folder) and xemu (one hard-disk image
#                    holds every game's saves; its config names the file): "backing up" moves the files to the backup
#                    folder and points the emulator's config file at it (no symlink). See _REDIRECT.
#   kind "cemu"    : <data dir>/Cemu/mlc01/usr/save   (Cemu, Wii U: every game's saves)
#   kind "shadps4" : <data dir>/shadPS4/savedata        (shadPS4, PS4: <user id>/<title id>/...)
#   kind "ppsspp"  : <config dir>/ppsspp/PSP/SAVEDATA  (PPSSPP, PSP)
#   kind "vita3k"  : <data dir>/Vita3K/Vita3K/ux0/user/00/savedata  (Vita3K, Vita)
#   kind "xenia"   : <storage root>/content            (Xenia Canary, Xbox 360: profiles, saves, DLC)
#   kind "citra"   : <data dir>/azahar-emu        (Azahar, Lime3DS, Citra: sdmc holds the saves)
SPECS = {
    "eden":    {"platforms": ("switch",), "kind": "yuzu",    "dirs": ("eden",),    "tokens": ("eden",)},
    "citron":  {"platforms": ("switch",), "kind": "yuzu",    "dirs": ("citron",),  "tokens": ("citron",)},
    "yuzu":    {"platforms": ("switch",), "kind": "yuzu",    "dirs": ("yuzu",),    "tokens": ("yuzu",)},
    "ryubing": {"platforms": ("switch",), "kind": "ryujinx", "dirs": ("Ryujinx",), "tokens": ("ryubing", "ryujinx")},
    "ryujinx": {"platforms": ("switch",), "kind": "ryujinx", "dirs": ("Ryujinx",), "tokens": ("ryujinx",)},
    "rpcs3":   {"platforms": ("ps3",), "kind": "rpcs3",   "dirs": ("rpcs3",),   "tokens": ("rpcs3",)},
    # token is "dolphin-emu": KDE's file manager is also called "dolphin".
    "dolphin": {"platforms": ("gamecube", "wii"), "kind": "dolphin", "dirs": ("dolphin-emu",),
                "tokens": ("dolphin-emu",)},
    "mgba":    {"platforms": ("gba",), "kind": "redirect", "dirs": ("mgba",), "tokens": ("mgba",)},
    "duckstation": {"platforms": ("ps1",), "kind": "redirect", "dirs": ("duckstation",), "tokens": ("duckstation",)},
    "pcsx2":   {"platforms": ("ps2",), "kind": "redirect", "dirs": ("PCSX2",), "tokens": ("pcsx2",)},
    "xemu":    {"platforms": ("xbox",), "kind": "redirect", "dirs": ("xemu",), "tokens": ("xemu",)},
    "cemu":    {"platforms": ("wiiu",), "kind": "cemu", "dirs": ("Cemu",), "tokens": ("cemu",)},
    "shadps4": {"platforms": ("ps4",), "kind": "shadps4", "dirs": ("shadPS4",), "tokens": ("shadps4",)},
    "ppsspp":  {"platforms": ("psp",), "kind": "ppsspp", "dirs": ("ppsspp",), "tokens": ("ppsspp",)},
    "vita3k":  {"platforms": ("vita",), "kind": "vita3k", "dirs": ("Vita3K",), "tokens": ("vita3k",)},
    "xenia_canary": {"platforms": ("xbox360",), "kind": "xenia", "dirs": ("Xenia",),
                     "tokens": ("xenia",)},
    "rmg":     {"platforms": ("n64",), "kind": "redirect", "dirs": ("RMG",), "tokens": ("rmg",)},
    "melonds": {"platforms": ("ds",), "kind": "redirect", "dirs": ("melonDS",), "tokens": ("melonds",)},
    "azahar":  {"platforms": ("3ds",), "kind": "citra", "dirs": ("azahar-emu",), "tokens": ("azahar",)},
    "lime3ds": {"platforms": ("3ds",), "kind": "citra", "dirs": ("lime3ds-emu",), "tokens": ("lime3ds",)},
    "citra":   {"platforms": ("3ds",), "kind": "citra", "dirs": ("citra-emu",), "tokens": ("citra",)},
}
BACKUP_NAME = {"redirect": "Saves", "yuzu": "nand", "ryujinx": "bis-user", "rpcs3": "00000001", "dolphin": "dolphin-emu", "cemu": "save", "shadps4": "savedata", "ppsspp": "SAVEDATA", "vita3k": "savedata", "xenia": "content"}


def supports(platform: str) -> bool:
    return platform in SUPPORTED


# ── settings ──────────────────────────────────────────────────────────────────

def _canon(platform: str) -> str:
    """GameCube and Wii are one emulator folder, so they share settings."""
    return "gamecube" if platform in ("gamecube", "wii") else platform


def _override_key(platform):
    return f"console_save_path.{_canon(platform)}"


def get_override(platform: str) -> str:
    try:
        return (db.get_setting(_override_key(platform), "") or "").strip()
    except Exception:
        return ""


def set_override(platform: str, path: str) -> None:
    db.set_setting(_override_key(platform), (path or "").strip())


def backup_root() -> Path:
    return Path(os.path.expanduser(
        db.get_setting("save_backup_root",
                       str(Path.home() / "Documents" / "Game Saves")) or
        str(Path.home() / "Documents" / "Game Saves")))


# ── finding the emulator's save folder ────────────────────────────────────────

def _emulator(platform: str) -> Tuple[Optional[str], str]:
    """(emulator id, command) for the console's configured emulator."""
    cfg = db.get_emulator_config(platform) or {}
    command = (cfg.get("emulator_path") or "").strip()
    eid = (cfg.get("emulator_id") or "").strip()
    if eid not in SPECS or platform not in SPECS[eid]["platforms"]:
        low = command.lower()
        eid = next((k for k, v in SPECS.items()
                    if platform in v["platforms"]
                    and any(t in low for t in v["tokens"])), None)
    return eid, command


def _xdg(var, default):
    v = os.environ.get(var, "").strip()
    return Path(v) if v else Path.home() / default


def _exe_dir(command: str) -> Optional[Path]:
    argv = emulators.split_command(command) if command else []
    if not argv or not os.path.isfile(argv[0]):
        return None
    if "/.mount_" in argv[0]:          # inside a running AppImage mount
        return None
    return Path(os.path.realpath(argv[0])).parent


def _qt_config_nand(names) -> Optional[Path]:
    """nand_directory from the emulator's qt-config.ini, when it isn't default."""
    for name in names:
        for cfg in (_xdg("XDG_CONFIG_HOME", ".config") / name / "qt-config.ini",
                    _xdg("XDG_DATA_HOME", ".local/share") / name / "config" / "qt-config.ini"):
            try:
                text = cfg.read_text(errors="replace")
            except OSError:
                continue
            is_default, value = True, ""
            for line in text.splitlines():
                line = line.strip()
                if line.startswith("nand_directory\\default="):
                    is_default = line.split("=", 1)[1].strip().lower() != "false"
                elif line.startswith("nand_directory="):
                    value = line.split("=", 1)[1].strip()
            if value and not is_default:
                return Path(os.path.expanduser(value))
    return None


_RPCS3_PROFILE = ("home", "00000001")


def _rpcs3_vfs_hdd0(config_dir: Path) -> Optional[Path]:
    """/dev_hdd0/ location from RPCS3's vfs.yml, when it isn't the default."""
    try:
        text = (config_dir / "vfs.yml").read_text(errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("/dev_hdd0/:"):
            val = line.split(":", 1)[1].strip().strip("\"'")
            if not val or val.rstrip("/") == "$(EmulatorDir)dev_hdd0":
                return None
            val = val.replace("$(EmulatorDir)", str(config_dir) + "/")
            return Path(os.path.expanduser(val.rstrip("/")))
    return None


def _cemu_mlc(flat: str) -> Optional[Path]:
    """mlc_path from Cemu's settings.xml, when it names a folder."""
    cfgs = [_xdg("XDG_CONFIG_HOME", ".config") / "Cemu" / "settings.xml"]
    if flat:
        cfgs.insert(0, Path.home() / ".var/app" / flat / "config" / "Cemu" / "settings.xml")
    for cfg in cfgs:
        try:
            m = re.search(r"<mlc_path>\s*([^<]*?)\s*</mlc_path>", cfg.read_text(errors="replace"))
        except OSError:
            continue
        if m and m.group(1):
            return Path(os.path.expanduser(m.group(1).replace("&amp;", "&")))
    return None


_XENIA_CFG = "xenia-canary.config.toml"


def _xenia_content_root(home: Path) -> Path:
    """<home>/content, or the content_root named in <home>/xenia-canary.config.toml."""
    try:
        text = (home / _XENIA_CFG).read_text(errors="replace")
    except OSError:
        return home / "content"
    m = re.search(r"(?m)^\s*content_root\s*=\s*[\"']([^\"'\n]*)[\"']", text)
    v = (m.group(1) if m else "").replace("\\\\", "/").strip()
    if not v:
        return home / "content"
    p = Path(os.path.expanduser(v))
    return p if p.is_absolute() else home / p


def _vita3k_pref(flat: str) -> Optional[Path]:
    """pref-path from Vita3K's config.yml, when it names a folder."""
    cfgs = [_xdg("XDG_CONFIG_HOME", ".config") / "Vita3K" / "config.yml",
            _xdg("XDG_DATA_HOME", ".local/share") / "Vita3K" / "Vita3K" / "config.yml"]
    if flat:
        cfgs.insert(0, Path.home() / ".var/app" / flat / "config" / "Vita3K" / "config.yml")
    for cfg in cfgs:
        try:
            text = cfg.read_text(errors="replace")
        except OSError:
            continue
        m = re.search(r"(?m)^pref-path:\s*(.+?)\s*$", text)
        if m:
            v = m.group(1).strip().strip("\"'")
            if v:
                return Path(os.path.expanduser(v))
    return None


def candidates(platform: str) -> List[Tuple[Path, str]]:
    """Possible save folders, most specific first, as (path, where from)."""
    eid, command = _emulator(platform)
    out: List[Tuple[Path, str]] = []
    custom = get_override(platform)
    if custom:
        out.append((Path(os.path.expanduser(custom)), "set by you"))
    spec = SPECS.get(eid or "")
    if not spec:
        return out
    flat = ((emulators.get_entry(platform, eid) or {}).get("flatpak") or "")
    exe_dir = _exe_dir(command)
    if spec["kind"] == "yuzu":
        if exe_dir:
            out.append((exe_dir / "user" / "nand", "portable folder next to the emulator"))
        cfg = _qt_config_nand(spec["dirs"])
        if cfg:
            out.append((cfg, "the emulator's own setting"))
        for d in spec["dirs"]:
            if flat:
                out.append((Path.home() / ".var/app" / flat / "data" / d / "nand", "Flatpak"))
            out.append((_xdg("XDG_DATA_HOME", ".local/share") / d / "nand", "default data folder"))
    elif spec["kind"] == "redirect":
        rd = _redir(platform)
        sp = _cfg_values(_cfg_path(platform), rd["section"]).get(rd["save_key"])
        if sp:
            out.append((Path(os.path.expanduser(sp)), "mGBA's own setting"))
        for r in _install_roots(platform):
            out.append((Path(r), "next to the games"))
    elif spec["kind"] == "cemu":
        tail = Path("usr") / "save"
        if exe_dir:
            out.append((exe_dir / "portable" / "mlc01" / tail, "portable folder next to the emulator"))
            out.append((exe_dir / "mlc01" / tail, "portable folder next to the emulator"))
        mlc = _cemu_mlc(flat)
        if mlc:
            out.append((mlc / tail, "the emulator's own setting"))
        if flat:
            out.append((Path.home() / ".var/app" / flat / "data" / "Cemu" / "mlc01" / tail, "Flatpak"))
        out.append((_xdg("XDG_DATA_HOME", ".local/share") / "Cemu" / "mlc01" / tail, "default data folder"))
    elif spec["kind"] == "shadps4":
        if exe_dir:
            out.append((exe_dir / "user" / "savedata", "portable folder next to the emulator"))
        if flat:
            out.append((Path.home() / ".var/app" / flat / "data" / "shadPS4" / "savedata", "Flatpak"))
        out.append((_xdg("XDG_DATA_HOME", ".local/share") / "shadPS4" / "savedata", "default data folder"))
    elif spec["kind"] == "ppsspp":
        tail = Path("PSP") / "SAVEDATA"
        if exe_dir:
            out.append((exe_dir / "memstick" / tail, "portable folder next to the emulator"))
        if flat:
            out.append((Path.home() / ".var/app" / flat / "config" / "ppsspp" / tail, "Flatpak"))
        out.append((_xdg("XDG_CONFIG_HOME", ".config") / "ppsspp" / tail, "default config folder"))
    elif spec["kind"] == "vita3k":
        tail = Path("ux0") / "user" / "00" / "savedata"
        if exe_dir:
            out.append((exe_dir / tail, "portable folder next to the emulator"))
        pref = _vita3k_pref(flat)
        if pref:
            out.append((pref / tail, "the emulator's own setting"))
        if flat:
            out.append((Path.home() / ".var/app" / flat / "data" / "Vita3K" / "Vita3K" / tail, "Flatpak"))
        out.append((_xdg("XDG_DATA_HOME", ".local/share") / "Vita3K" / "Vita3K" / tail, "default data folder"))
    elif spec["kind"] == "xenia":
        homes = [(_xdg("XDG_DATA_HOME", ".local/share") / "Xenia", "default data folder"),
                 (_xdg("XDG_CONFIG_HOME", ".config") / "Xenia", "default config folder")]
        if exe_dir and ((exe_dir / "portable.txt").exists() or (exe_dir / _XENIA_CFG).exists()):
            homes.insert(0, (exe_dir, "portable folder next to the emulator"))
        for home, why in homes:
            root = _xenia_content_root(home)
            out.append((root, "the emulator's own setting" if root != home / "content" else why))
    elif spec["kind"] == "citra":
        d = spec["dirs"][0]
        if exe_dir:
            out.append((exe_dir / "user", "portable folder next to the emulator"))
        if flat:
            out.append((Path.home() / ".var/app" / flat / "data" / d, "Flatpak"))
        out.append((_xdg("XDG_DATA_HOME", ".local/share") / d, "default data folder"))
    elif spec["kind"] == "dolphin":
        if exe_dir:
            out.append((exe_dir / "User", "portable folder next to the emulator"))
        if flat:
            out.append((Path.home() / ".var/app" / flat / "data" / "dolphin-emu", "Flatpak"))
        out.append((_xdg("XDG_DATA_HOME", ".local/share") / "dolphin-emu", "default data folder"))
    elif spec["kind"] == "rpcs3":
        if exe_dir:
            out.append((exe_dir / "dev_hdd0" / "home" / "00000001",
                    "portable folder next to the emulator"))
        cfg_default = _xdg("XDG_CONFIG_HOME", ".config") / "rpcs3"
        vfs = _rpcs3_vfs_hdd0(cfg_default)
        if vfs:
            out.append((vfs.joinpath(*_RPCS3_PROFILE), "the emulator's own setting"))
        if flat:
            out.append((Path.home() / ".var/app" / flat / "config" / "rpcs3" / "dev_hdd0"
                        / "home" / "00000001", "Flatpak"))
        out.append((cfg_default / "dev_hdd0" / "home" / "00000001", "default config folder"))
    else:
        if exe_dir:
            out.append((exe_dir / "portable" / "bis" / "user", "portable folder next to the emulator"))
        for d in spec["dirs"]:
            if flat:
                out.append((Path.home() / ".var/app" / flat / "config" / d / "bis" / "user", "Flatpak"))
            out.append((_xdg("XDG_CONFIG_HOME", ".config") / d / "bis" / "user", "default config folder"))
    return out


def _expected(platform: str) -> Optional[Path]:
    """Where the save folder should be even if it doesn't exist right now."""
    cands = candidates(platform)
    if not cands:
        return None
    custom = get_override(platform)
    if custom:
        return cands[0][0]
    eid, _ = _emulator(platform)
    for p, why in cands:
        if why in ("the emulator's own setting",):
            return p
    for p, why in cands:
        if why == "Flatpak":
            flat = ((emulators.get_entry(platform, eid) or {}).get("flatpak") or "")
            if flat and (Path.home() / ".var/app" / flat).exists():
                return p
    return cands[-1][0]


def find_save_dir(platform: str) -> Optional[Tuple[Path, str]]:
    for p, why in candidates(platform):
        if os.path.lexists(p):
            return p, why
    return None


def get_backup_override(platform: str) -> str:
    try:
        return (db.get_setting(f"console_backup_path.{_canon(platform)}", "") or "").strip()
    except Exception:
        return ""


def set_backup_override(platform: str, path: str) -> None:
    db.set_setting(f"console_backup_path.{_canon(platform)}", (path or "").strip())


def _backup_label(platform: str, spec: dict) -> str:
    """Folder name under the Save Backup location: the emulator's name."""
    eid, _ = _emulator(platform)
    e = emulators.get_entry(platform, eid) if eid else None
    if eid == "rmg":
        return "RMG"
    name = re.sub(r"\s*\(.*?\)", "", (e or {}).get("name") or "").strip()
    name = re.sub(r"[\\/:*?\"<>|]", "", name).strip()
    return name or platforms.platform_label(platform)


def default_backup_label(platform: str) -> str:
    eid, _ = _emulator(platform)
    return _backup_label(platform, SPECS.get(eid or "") or {})


def _backup_name(spec: dict) -> str:
    return BACKUP_NAME.get(spec["kind"]) or spec["dirs"][0]


def backup_dir(platform: str) -> Optional[Path]:
    """Where the backup lives: <folder>/<name>. The folder is the one set for
    this console in Settings, or <Save Backup location>/<Console>."""
    eid, _ = _emulator(platform)
    spec = SPECS.get(eid or "")
    if not spec:
        return None
    custom = get_backup_override(platform)
    base = (Path(os.path.expanduser(custom)) if custom
            else backup_root() / _backup_label(platform, spec))
    return base / _backup_name(spec)


# ── state ─────────────────────────────────────────────────────────────────────

def _migrate_backup_label(platform: str) -> None:
    """Backups used to live in <root>/<Console>/ (Switch, PS3). They now live
    in <root>/<Emulator>/. Move an old one across once and re-point the link."""
    try:
        eid, _ = _emulator(platform)
        spec = SPECS.get(eid or "")
        if not spec or get_backup_override(platform) or _running(platform):
            return
        new = backup_dir(platform)
        old = backup_root() / platforms.platform_label(platform) / _backup_name(spec)
        if new is None or old == new or not os.path.lexists(old) or os.path.lexists(new):
            return
        new.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.rename(old, new)
        except OSError:
            shutil.move(str(old), str(new))
        for p, _why in candidates(platform):
            if os.path.islink(p):
                tgt = os.readlink(p)
                if not os.path.isabs(tgt):
                    tgt = os.path.join(os.path.dirname(p), tgt)
                if os.path.normpath(tgt) == os.path.normpath(str(old)):
                    os.unlink(p)
                    os.symlink(str(new), str(p))
        try:
            old.parent.rmdir()               # only if now empty
        except OSError:
            pass
        log.info("[CONSOLE SAVES] moved backup %s -> %s", old, new)
    except Exception as e:
        log.warning("[CONSOLE SAVES] backup folder migration skipped: %s", e)


def _running(platform: str) -> bool:
    eid, _ = _emulator(platform)
    spec = SPECS.get(eid or "")
    if not spec:
        return False
    me = os.getpid()
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == me:
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                argv0 = f.read().split(b"\0")[0].decode(errors="replace")
        except OSError:
            continue
        base = os.path.basename(argv0).lower()
        if base and any(t in base for t in spec["tokens"]):
            return True
    return False


def status(platform: str) -> dict:
    """{"state", "message", "src", "dst"}.
    state: unsupported | no_emulator | not_found | ready | linked |
           missing_link | conflict | wrong_link"""
    if not supports(platform):
        return {"state": "unsupported", "message": "", "src": None, "dst": None}
    _migrate_backup_label(platform)
    eid, _command = _emulator(platform)
    if not eid:
        return {"state": "no_emulator", "src": None, "dst": None,
                "message": "Save backup supports " + ", ".join(
                    emulators.get_entry(platform, k)["name"] if emulators.get_entry(platform, k)
                    else k for k, v in SPECS.items() if platform in v["platforms"])
                           + ". Pick one above."}
    dst = backup_dir(platform)
    if SPECS[eid]["kind"] == "redirect":
        return _redirect_status(platform, dst)
    found = find_save_dir(platform)
    if found is None:
        exp = _expected(platform)
        if dst is not None and os.path.lexists(dst) and exp is not None:
            return {"state": "missing_link", "src": exp, "dst": dst,
                    "message": f"A backup exists at {dst} but the emulator's folder "
                               f"({exp}) isn't linked to it."}
        return {"state": "not_found", "src": None, "dst": dst,
                "message": "Save folder not found - run the emulator once, or set the "
                           "folder above."}
    src, why = found
    if os.path.islink(src):
        target = os.path.realpath(src)
        if dst is not None and target == os.path.realpath(dst):
            return {"state": "linked", "src": src, "dst": dst,
                    "message": f"✓ Backed up: {src} → {dst}"}
        return {"state": "wrong_link", "src": src, "dst": dst,
                "message": f"{src} is already a link, to {target}. Not touched."}
    if dst is not None and os.path.lexists(dst):
        return {"state": "conflict", "src": src, "dst": dst,
                "message": f"Found {src} ({why}), but a backup also exists at {dst}."}
    return {"state": "ready", "src": src, "dst": dst,
            "message": f"Found {src} ({why}). Not backed up yet."}


# ── link ──────────────────────────────────────────────────────────────────────

def _tree_sig(path: Path):
    files = size = 0
    for dp, _dn, fn in os.walk(path):
        for n in fn:
            files += 1
            try:
                size += os.lstat(os.path.join(dp, n)).st_size
            except OSError:
                pass
    return files, size


# ── Emulators that save next to the ROM (mGBA, melonDS) ───────────────────────
# Each game's .sav (and save states) sit beside its ROM unless the emulator's
# config file names a save folder. Instead of linking a folder, "backing up"
# points the emulator's save and save-state folders at the backup folder:
#     <backup folder>/Saves     <backup folder>/States
# and moves the existing files there. Restoring on a fresh install is just
# writing those two settings again - the files are already in the backup.

_REDIRECT = {
    # section None = keys at the top of the file (melonDS)
    # adjacent: saves also sit next to the ROMs (mGBA, melonDS); DuckStation keeps
    #           everything in its own folders (defaults, relative to the settings file)
    "mgba":    {"section": "ports.qt", "save_key": "savegamePath", "state_key": "savestatePath",
                "base": "config", "cfg_dir": "mgba", "files": ("config.ini",),
                "portable": ("portable.ini",), "adjacent": True,
                "save_re": r"\.sav$", "state_re": r"\.ss\d$"},
    "melonds": {"section": None, "save_key": "SaveFilePath", "state_key": "SavestatePath",
                "base": "config", "cfg_dir": "melonDS", "files": ("melonDS.toml", "melonDS.ini"),
                "portable": ("melonDS.toml", "melonDS.ini"), "adjacent": True,
                "save_re": r"\.sav$", "state_re": r"\.ml\d$"},
    "duckstation": {"section": "Folders", "save_key": "MemoryCards", "state_key": "SaveStates",
                    "base": "data", "cfg_dir": "duckstation", "files": ("settings.ini",),
                    "portable": ("settings.ini",), "portable_marker": "portable.txt",
                    "adjacent": False, "defaults": ("memcards", "savestates"),
                    "save_re": r"\.(mcd|mcr|mc)$", "state_re": r"\.sav$"},
    # xemu: every game's saves live inside ONE virtual hard disk image. "file" = this
    # setting names a FILE (not a folder) inside the backup's Saves folder.
    "xemu": {"section": "sys.files", "save_key": "hdd_path", "state_key": None,
             "base": "data", "cfg_dir": "xemu/xemu", "files": ("xemu.toml",), "portable": (),
             "adjacent": False, "file": "xbox_hdd.qcow2",
             "save_re": r"\.qcow2$", "state_re": r"^$"},
    # RMG (Rosalie's Mupen GUI): mupen64plus-style config; [Core] names the save and state
    # folders. Empty = RMG's own data folder (<data>/RMG/Save/Game and /Save/State).
    "rmg": {"section": "Core", "save_key": "SaveSRAMPath", "state_key": "SaveStatePath",
            "base": "config", "cfg_dir": "RMG", "files": ("mupen64plus.cfg",),
            "portable": ("Config/mupen64plus.cfg",), "portable_marker": "portable.txt",
            "adjacent": False, "defaults": ("{data}/Save/Game", "{data}/Save/State"),
            "save_re": r"\.(sra|eep|fla|mpk)$", "state_re": r"\.(st\d*|state\d*|pj\d*)$"},
    # PCSX2: <data root>/inis/PCSX2.ini; folders in [Folders] are relative to the data root
    # (one level above inis/). Memory cards can be files (Mcd001.ps2) or FOLDERS (folder cards).
    "pcsx2": {"section": "Folders", "save_key": "MemoryCards", "state_key": "Savestates",
              "base": "config", "cfg_dir": "PCSX2", "files": ("inis/PCSX2.ini",),
              "portable": ("inis/PCSX2.ini",), "portable_marker": "portable.ini",
              "root_up": 2, "dirs_ok": True,
              "adjacent": False, "defaults": ("memcards", "sstates"),
              "save_re": r"\.(ps2|mcd|mcr|mc2)$", "state_re": r"\.p2s(\.backup)?$"},
}


def _redir(platform: str) -> dict:
    eid, _ = _emulator(platform)
    r = dict(_REDIRECT[eid])
    r["state_re"] = re.compile(r["state_re"], re.IGNORECASE)
    r["save_re"] = re.compile(r["save_re"], re.IGNORECASE)
    return r


def _cfg_path(platform: str) -> Path:
    eid, command = _emulator(platform)
    r = _REDIRECT[eid]
    flat = ((emulators.get_entry(platform, eid) or {}).get("flatpak") or "")
    exe_dir = _exe_dir(command)
    marker = r.get("portable_marker")
    if exe_dir and (not marker or (exe_dir / marker).exists()):
        for n in r["portable"]:
            if (exe_dir / n).exists():
                return exe_dir / n
    dirs = []
    flat_dir = (Path.home() / ".var/app" / flat / ("data" if r["base"] == "data" else "config")
                / r["cfg_dir"]) if flat else None
    if flat_dir:
        dirs.append(flat_dir)
    dirs.append((_xdg("XDG_DATA_HOME", ".local/share") if r["base"] == "data"
                 else _xdg("XDG_CONFIG_HOME", ".config")) / r["cfg_dir"])
    for d in dirs:
        for n in r["files"]:
            if (d / n).exists():
                return d / n
    use = flat_dir if flat_dir and (Path.home() / ".var/app" / flat).exists() else dirs[-1]
    return use / r["files"][0]


def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
        if v and "\\" in v:
            v = v.replace("\\\\", "\\")
    return v


def _cfg_values(path: Path, section: Optional[str]) -> dict:
    out, inside = {}, section is None
    try:
        for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
            t = line.strip()
            if t.startswith("["):
                inside = section is not None and t.lower() == "[" + section.lower() + "]"
            elif inside and "=" in t and not t.startswith((";", "#")):
                k, v = t.split("=", 1)
                out[k.strip()] = _unquote(v)
    except OSError:
        pass
    return out


def _fmt_value(path: Path, value: str) -> str:
    if str(path).lower().endswith(".cfg"):
        return '"' + value + '"'                       # mupen64plus-style: strings are quoted
    if str(path).lower().endswith(".toml"):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return value


def _cfg_update(path: Path, values: dict, section: Optional[str]) -> None:
    """Set keys, leaving every other line of the file alone."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    first_header = next((i for i, l in enumerate(lines) if l.strip().startswith("[")), len(lines))
    if section is None:
        lo, hi = 0, first_header                       # top of the file, before any [table]
    else:
        head = next((i for i, l in enumerate(lines)
                     if l.strip().lower() == "[" + section.lower() + "]"), None)
        if head is None:
            if lines and lines[-1].strip():
                lines.append("\n")
            lines.append("[" + section + "]\n")
            head = len(lines) - 1
        lo = head + 1
        hi = next((i for i in range(lo, len(lines)) if lines[i].strip().startswith("[")), len(lines))
    pending = {k: _fmt_value(path, v) for k, v in values.items()}
    for i in range(lo, hi):
        k = lines[i].split("=", 1)[0].strip() if "=" in lines[i] else None
        if k in pending:
            eq = " = " if lines[i].split("=", 1)[0].endswith(" ") else "="
            lines[i] = f"{k}{eq}{pending.pop(k)}\n"
    at = hi
    while at > lo and not lines[at - 1].strip():
        at -= 1
    lines[at:at] = [f"{k} = {v}\n" if str(path).lower().endswith((".toml", ".cfg")) else f"{k}={v}\n"
                    for k, v in pending.items()]
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not os.path.lexists(str(path) + ".vaultplay-bak"):
        shutil.copy2(path, str(path) + ".vaultplay-bak")
    tmp = str(path) + ".vaultplay-tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write("".join(lines))
    os.replace(tmp, path)


def _same_dir(a, b) -> bool:
    if not a or not b:
        return False
    return os.path.normpath(os.path.expanduser(str(a))) == os.path.normpath(os.path.expanduser(str(b)))


def _install_roots(platform: str) -> List[str]:
    roots: List[str] = []
    try:
        from emulation import console_games
        for r in (console_games.get_platform_install_path(platform),
                  console_games.default_install_root(platform)):
            r = os.path.expanduser(r or "")
            if r and r not in roots and os.path.isdir(r):
                roots.append(r)
    except Exception:
        log.debug("_install_roots: ignored error", exc_info=True)
    return roots


def _same_item(a: Path, b: Path) -> bool:
    """Same file contents, or same folder contents."""
    try:
        if a.is_dir() != b.is_dir():
            return False
        if a.is_dir():
            return _tree_sig(a) == _tree_sig(b) and _tree_names(a) == _tree_names(b)
        return a.stat().st_size == b.stat().st_size and filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def _tree_names(path: Path):
    return sorted(os.path.relpath(os.path.join(dp, n), path)
                  for dp, _dn, fn in os.walk(path) for n in fn)


def _states_dir(dst: Path) -> Path:
    return Path(dst).parent / "States"


def _dir_has_files(d: Path) -> bool:
    try:
        return any(files for _dp, _dn, files in os.walk(d))
    except OSError:
        return False


def _expand_default(platform: str, d):
    """'{data}/x' -> the emulator's data folder (Flatpak or ~/.local/share) + x."""
    if not d or not d.startswith("{data}"):
        return d
    eid, _ = _emulator(platform)
    r = _REDIRECT[eid]
    flat = ((emulators.get_entry(platform, eid) or {}).get("flatpak") or "")
    base = _xdg("XDG_DATA_HOME", ".local/share") / r["cfg_dir"]
    if flat and (Path.home() / ".var/app" / flat).exists():
        base = Path.home() / ".var/app" / flat / "data" / r["cfg_dir"]
    return d.replace("{data}", str(base), 1)


def _redirect_sources(platform: str, dst: Path):
    """(saves, states): files outside the backup that belong in it."""
    r = _redir(platform)
    vals = _cfg_values(_cfg_path(platform), r["section"])
    states_dst = _states_dir(dst)
    is_sav = lambda n: bool(r["save_re"].search(n))
    is_state = lambda n: bool(r["state_re"].search(n))
    root = _cfg_path(platform)
    for _ in range(r.get("root_up", 1)):
        root = root.parent
    defaults = r.get("defaults") or (None, None)
    saves, states = [], []
    for d, bucket, want in ((vals.get(r["save_key"]) or defaults[0], saves, is_sav),
                            (get_override(platform), saves, is_sav),
                            (vals.get(r["state_key"]) or defaults[1], states, is_state)):
        d = os.path.expanduser(_expand_default(platform, d) or "")
        if d and not os.path.isabs(d):
            d = os.path.join(root, d)               # relative to the settings file's folder
        if not d or not os.path.isdir(d) or _same_dir(d, dst) or _same_dir(d, states_dst):
            continue
        for n in sorted(os.listdir(d)):
            p = os.path.join(d, n)
            if want(n) and (os.path.isfile(p) or (r.get("dirs_ok") and os.path.isdir(p))):
                bucket.append(Path(d) / n)
    if not r["adjacent"]:
        return saves, states
    # next to the ROMs in the console's install folders
    exts = tuple(x.lower() for x in (
        (db.get_emulator_config(platform) or {}).get("rom_extensions")
        or emulators.default_extensions(platform)))
    for root in _install_roots(platform):
        for dp, dn, files in os.walk(root):
            if len(Path(dp).relative_to(root).parts) > 4:
                dn[:] = []
                continue
            low = {f.lower() for f in files}
            for f in files:
                stem = os.path.splitext(f)[0]
                if is_sav(f) or is_state(f):
                    if any((stem + e).lower() in low for e in exts):
                        (saves if is_sav(f) else states).append(Path(dp) / f)
    return saves, states


def _file_source(platform: str) -> Path:
    """The hard-disk image xemu is using now (its setting, else the default)."""
    r = _redir(platform)
    cfg = _cfg_path(platform)
    cur = _cfg_values(cfg, r["section"]).get(r["save_key"])
    if cur:
        p = Path(os.path.expanduser(cur))
        return p if p.is_absolute() else cfg.parent / p
    return cfg.parent / r["file"]


def _file_status(platform: str, dst: Path) -> dict:
    r = _redir(platform)
    cfg = _cfg_path(platform)
    cur = _cfg_values(cfg, r["section"]).get(r["save_key"])
    target = Path(dst) / r["file"]
    src = _file_source(platform)
    if cur and _same_dir(cur, target) and target.exists():
        return {"state": "linked", "src": cfg, "dst": target,
                "message": f"✓ Backed up: xemu's hard disk is {target}"}
    if target.exists():
        return {"state": "missing_link", "src": cfg, "dst": target,
                "message": f"A backup of the hard disk exists at {target} but xemu isn't set "
                           "to use it (fresh install?). Click to restore."}
    if src.exists():
        mb = src.stat().st_size / 1048576
        return {"state": "ready", "src": src, "dst": target,
                "message": f"xemu's hard disk image: {src} ({mb:,.0f} MB). Not backed up yet - "
                           f"this moves it to {target} and points xemu at it."}
    return {"state": "not_found", "src": None, "dst": target,
            "message": "xemu's hard disk image wasn't found - run xemu once (it creates it), "
                       "or set the folder above."}


def _file_link(platform: str, dst: Path) -> dict:
    def res(ok, state, msg):
        return {"ok": ok, "state": state, "message": msg}
    r = _redir(platform)
    cfg = _cfg_path(platform)
    src = _file_source(platform)
    target = Path(dst) / r["file"]
    moved_by_copy = False
    try:
        dst.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        incoming = src if src.exists() and not _same_dir(src, target) else None
        note = ""
        if incoming is not None and target.exists():
            si, st_ = incoming.stat(), target.stat()
            if si.st_size == st_.st_size and int(si.st_mtime) == int(st_.st_mtime):
                incoming = None                          # same image already backed up
            else:                                        # keep both: the backup stays the active one
                keep = Path(dst) / f"{target.stem}.vaultplay-{stamp}{target.suffix}"
                try:
                    os.rename(incoming, keep)
                except OSError:
                    shutil.copy2(incoming, keep)
                    moved_by_copy = True
                note = f" Your previous image was kept as {keep.name} next to it."
                incoming = None if moved_by_copy is False else incoming
        elif incoming is not None:
            try:
                os.rename(incoming, target)              # same drive: instant
            except OSError:
                shutil.copy2(incoming, target)           # other drive: copy, then verify
                if target.stat().st_size != incoming.stat().st_size:
                    target.unlink()
                    return res(False, "ready", "The copy didn't match the original, so nothing was changed.")
                moved_by_copy = True
        if not target.exists():
            return res(False, "not_found", "There is no hard disk image to back up yet.")
        try:
            _cfg_update(cfg, {r["save_key"]: str(target)}, r["section"])
            if not _same_dir(_cfg_values(cfg, r["section"]).get(r["save_key"]), target):
                raise OSError(f"could not update {cfg}")
        except OSError:
            if not moved_by_copy and incoming is not None and not incoming.exists() and target.exists():
                os.rename(target, incoming)              # undo the move
            raise
        if moved_by_copy and incoming is not None:
            try:
                incoming.unlink()                        # only after xemu points at the copy
            except OSError:
                pass
        return res(True, "linked", f"Backed up. xemu's hard disk is now {target}.{note}")
    except OSError as e:
        log.warning("xemu hard disk backup failed: %s", e)
        return res(False, "ready", f"Could not back up xemu's hard disk: {e}")


def _redirect_status(platform: str, dst: Path) -> dict:
    r = _redir(platform)
    if r.get("file"):
        return _file_status(platform, dst)
    cfg = _cfg_path(platform)
    vals = _cfg_values(cfg, r["section"])
    states = _states_dir(dst)
    name = (emulators.get_entry(platform, _emulator(platform)[0]) or {}).get("name", "The emulator")
    if (_same_dir(vals.get(r["save_key"]), dst) and _same_dir(vals.get(r["state_key"]), states)):
        return {"state": "linked", "src": cfg, "dst": dst,
                "message": f"✓ Backed up: {name} saves to {dst}"}
    if _dir_has_files(dst) or _dir_has_files(states):
        return {"state": "missing_link", "src": cfg, "dst": dst,
                "message": f"A backup exists at {dst} but {name} isn't set to use it "
                           "(fresh install?). Click to restore."}
    cur = vals.get(r["save_key"]) or _expand_default(platform, (r.get("defaults") or (None,))[0])
    where = (f"in {cur}" if cur and not r["adjacent"] else
             f"in {cur}" if cur else "next to each game")
    return {"state": "ready", "src": cfg, "dst": dst,
            "message": f"{name} saves {where}. Not backed up yet - this moves the saves "
                       f"to {dst} and points {name} at it."}


def _redirect_link(platform: str, dst: Path) -> dict:
    def res(ok, state, msg):
        return {"ok": ok, "state": state, "message": msg}
    r = _redir(platform)
    if r.get("file"):
        return _file_link(platform, dst)
    cfg = _cfg_path(platform)
    states_dst = _states_dir(dst)
    name = (emulators.get_entry(platform, _emulator(platform)[0]) or {}).get("name", "The emulator")
    try:
        saves, states = _redirect_sources(platform, dst)
        dst.mkdir(parents=True, exist_ok=True)
        states_dst.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        done, duplicates, kept_both = [], 0, 0
        for files, target_dir in ((saves, dst), (states, states_dst)):
            for f in files:
                target = target_dir / f.name
                if target.exists():
                    if _same_item(f, target):
                        duplicates += 1
                        done.append(f)
                        continue
                    target = target_dir / f"{f.stem}.vaultplay-{stamp}{f.suffix}"
                    kept_both += 1
                if f.is_dir():                  # a folder memory card
                    shutil.copytree(f, target, symlinks=True)
                    ok = _tree_sig(f) == _tree_sig(target)
                else:
                    shutil.copy2(f, target)
                    ok = target.stat().st_size == f.stat().st_size
                if not ok:
                    shutil.rmtree(target, ignore_errors=True) if target.is_dir() else target.unlink()
                    return res(False, "ready", f"The copy of {f.name} didn't match, so nothing was changed.")
                done.append(f)
        _cfg_update(cfg, {r["save_key"]: str(dst), r["state_key"]: str(states_dst)}, r["section"])
        if not _same_dir(_cfg_values(cfg, r["section"]).get(r["save_key"]), dst):
            return res(False, "ready", f"Could not update {name}'s settings in {cfg}.")
        for f in done:                      # only after the config points at the copies
            try:
                shutil.rmtree(f) if f.is_dir() else f.unlink()
            except OSError:
                pass
        msg = f"Backed up {len(done)} file(s). {name} now saves to {dst}."
        if kept_both:
            msg += f" {kept_both} differing file(s) were kept next to the backup copy (…vaultplay-{stamp})."
        return res(True, "linked", msg)
    except OSError as e:
        log.warning("%s save backup failed: %s", name, e)
        return res(False, "ready", f"Could not back up {name}'s saves: {e}")


def link(platform: str, prefer: Optional[str] = None) -> dict:
    """Back the save folder up and link it. {"ok", "state", "message"}.
    prefer="backup" resolves a conflict by keeping the backup: the emulator's
    current folder is renamed <name>.vaultplay-old-<time> (kept, not deleted)."""
    def res(ok, state, msg):
        return {"ok": ok, "state": state, "message": msg}

    st = status(platform)
    state, src, dst = st["state"], st["src"], st["dst"]
    if state in ("unsupported", "no_emulator", "not_found", "wrong_link"):
        return res(False, state, st["message"])
    if state == "linked":
        return res(True, state, st["message"])
    if _running(platform):
        return res(False, "running",
                   "The emulator is running. Close it first, then try again.")
    if SPECS[_emulator(platform)[0]]["kind"] == "redirect":
        return _redirect_link(platform, backup_dir(platform))
    try:
        if state == "missing_link":
            src.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(dst, src)
            return res(True, "linked", f"Linked {src} → {dst}")

        if state == "conflict":
            if prefer != "backup":
                return res(False, "conflict", st["message"])
            keep = src.with_name(f"{src.name}.vaultplay-old-{time.strftime('%Y%m%d-%H%M%S')}")
            os.rename(src, keep)
            try:
                os.symlink(dst, src)
            except OSError:
                os.rename(keep, src)
                raise
            return res(True, "linked",
                       f"Linked {src} → {dst}. Your previous folder was kept as {keep}.")

        # state == "ready"
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            # Same drive: a rename is instant and moves everything exactly.
            os.rename(src, dst)
        except OSError:
            pass
        else:
            try:
                os.symlink(dst, src)
                os.listdir(src)
            except OSError:
                if os.path.islink(src):
                    os.unlink(src)
                os.rename(dst, src)
                raise
            return res(True, "linked", f"Backed up. {src} now links to {dst}.")
        # Different drive: copy, verify, then swap in the link.
        shutil.copytree(src, dst, symlinks=True)
        if _tree_sig(src) != _tree_sig(dst):
            shutil.rmtree(dst, ignore_errors=True)
            return res(False, "ready",
                       "The copy didn't match the original, so nothing was changed.")
        old = src.with_name(src.name + ".vaultplay-old")
        if os.path.lexists(old):
            return res(False, "ready",
                       f"{old} already exists - remove it and try again. "
                       "Nothing was changed.")
        os.rename(src, old)
        try:
            os.symlink(dst, src)
            os.listdir(src)
        except OSError:
            if os.path.islink(src):
                os.unlink(src)
            os.rename(old, src)
            raise
        shutil.rmtree(old, ignore_errors=True)
        return res(True, "linked", f"Backed up. {src} now links to {dst}.")
    except OSError as e:
        log.warning("console save link failed: %s", e)
        return res(False, state, f"Could not link the save folder: {e}")


# ── automatic restore before launching ────────────────────────────────────────

def _has_saves(src: Path) -> bool:
    """True if the emulator's folder holds real game saves (a fresh install's
    empty skeleton doesn't count)."""
    src = Path(src)
    dirs = [src / "user" / "save", src / "save",                  # Switch
            src / "savedata", src / "trophy",                     # PS3
            src / "GC", src / "Wii" / "title", src / "StateSaves",  # Dolphin
            src / "sdmc", src / "states",                           # 3DS (Azahar)
            src / "00050000", src / "00050002",
            src / "1"]                                              # Wii U (Cemu), PS4 (shadPS4)
    if src.name.lower() in ("savedata", "content"):
        dirs.append(src)                                       # PSP / Vita / PS4: src IS the saves folder
    for d in dirs:
        try:
            for _dp, _dn, files in os.walk(d):
                if files:
                    return True
        except OSError:
            pass
    return False


def ensure_linked(platform: str) -> dict:
    """Called just before a console game launches. If a backup exists but the
    emulator isn't pointed at it (fresh OS / fresh emulator install), link it.
    A fresh emulator folder with no saves is kept aside (renamed, not deleted).
    A folder that has real saves of its own is never touched - the user is told
    in the log and can resolve it in Settings. Never raises, never creates a
    first backup on its own. {"action": "none"|"linked"|"skipped", "message"}"""
    def out(action, msg=""):
        return {"action": action, "message": msg}
    try:
        if not supports(platform):
            return out("none")
        st = status(platform)
        state = st["state"]
        if state == "missing_link":
            if _running(platform):
                return out("skipped", "emulator already running")
            r = link(platform)
            return out("linked" if r["ok"] else "skipped", r["message"])
        if state == "conflict":
            if _running(platform):
                return out("skipped", "emulator already running")
            if _has_saves(st["src"]):
                msg = (f"{st['src']} has its own saves and a backup exists at "
                       f"{st['dst']}. Left alone - resolve it in Settings > Emulation.")
                log.warning("[CONSOLE SAVES] %s", msg)
                return out("skipped", msg)
            r = link(platform, prefer="backup")
            return out("linked" if r["ok"] else "skipped", r["message"])
        return out("none")
    except Exception as e:
        log.warning("[CONSOLE SAVES] ensure_linked failed: %s", e)
        return out("skipped", str(e))
