"""
emulators.py — per-platform emulator catalog, defaults and auto-detection

Source of truth for the defaults is the "Emulation Support" spec (Notion →
Project Log → Features → Fully Planned). This module is fixed-in-code, not
data-driven: it supplies
  * DEFAULTS  - the platform facts that seed the emulator_config table (see
                db._migrate_db): ROM extensions, launch classes, notes;
  * CATALOG   - the emulators the user can CHOOSE between for each platform
                (several for Switch, etc. - emulators get abandoned and
                replaced, so the choice is the user's, not hardcoded);
  * detect_emulator() - finds where a catalog emulator is installed.
What the user actually configures - chosen emulator, path, args, ROM
extensions - lives in emulator_config and is never overwritten by anything
here after seeding.

Platform keys are the ids from platforms.py. PC has no emulator row.
"""

import os
import re
import shlex
import shutil
import subprocess
from functools import lru_cache
from typing import Dict, List, Optional

from emulation import platforms

# Every platform that gets an emulator_config row (everything except PC),
# in the same order as the Settings dropdown.
EMULATOR_PLATFORMS = [pid for pid, _ in platforms.PLATFORMS if pid != platforms.PC]

DEFAULT_ARGS = "{rom}"

# launch_classes — which of the spec's six launch-target classes apply:
#   1 prefer .m3u else single disc image   2 single file by extension
#   3 nested file search (EBOOT.BIN / .rpx) 4 PKG extractor then folder launch
#   5 manual GUI install then NAND-path launch (3DS .cia)
#   6 direct file launch, .3ds auto-renamed to .cci
# Not used yet — recorded here so the install step doesn't have to re-derive it.
DEFAULTS = {
    "nes":       {"emulator": "",                       "launch_classes": (2,),
                  "extensions": [".nes", ".fds"],
                  "note": ""},
    "snes":      {"emulator": "",                       "launch_classes": (2,),
                  "extensions": [".sfc", ".smc", ".bml"],
                  "note": ""},
    "n64":       {"emulator": "Rosalie's Mupen GUI (RMG)", "launch_classes": (2,),
                  "extensions": [".z64", ".n64", ".v64"], "note": ""},
    "gamecube":  {"emulator": "Dolphin",                "launch_classes": (2,),
                  "extensions": [".iso", ".rvz", ".wbfs", ".gcz", ".nfs"], "note": ""},
    "wii":       {"emulator": "Dolphin",                "launch_classes": (2,),
                  "extensions": [".iso", ".rvz", ".wbfs", ".gcz", ".nfs"], "note": ""},
    "wiiu":      {"emulator": "Cemu",                   "launch_classes": (3,),
                  "extensions": [".rpx", ".wud", ".wux", ".wua", ".iso"],
                  "note": "Folder games are launched via the .rpx found inside them."},
    "switch":    {"emulator": "Eden",                   "launch_classes": (2,),
                  "extensions": [".nsp", ".xci", ".nsz"],
                  "note": ".nsz requires Eden Nightly — stable Eden does not support .nsz."},
    "switch2":   {"emulator": "",                       "launch_classes": (),
                  "extensions": [],
                  "note": ""},
    "gba":       {"emulator": "mGBA",                   "launch_classes": (2,),
                  "extensions": [".gb", ".gbc", ".gba"],
                  "note": "Also covers Game Boy and Game Boy Color."},
    "ds":        {"emulator": "melonDS",                "launch_classes": (2,),
                  "extensions": [".nds", ".dsi"], "note": ""},
    "3ds":       {"emulator": "Azahar",                 "launch_classes": (6, 5),
                  "extensions": [".cci", ".cxi", ".app", ".3dsx", ".elf", ".axf",
                                 ".z3dsx", ".zcci", ".zcxi"],
                  "note": ".cia is intentionally not listed: Azahar can't install it from "
                          "the command line, so it gets its own install step later. "
                          ".3ds files are renamed to .cci automatically."},
    "atari2600": {"emulator": "",                       "launch_classes": (2,),
                  "extensions": [".a26", ".bin"],
                  "note": ""},
    "genesis":   {"emulator": "",                       "launch_classes": (2,),
                  "extensions": [".md", ".bin", ".smd", ".gen"],
                  "note": ""},
    "ps1":       {"emulator": "DuckStation",            "launch_classes": (1,),
                  "extensions": [".bin", ".cue", ".iso", ".chd", ".m3u", ".pbp"], "note": ""},
    "ps2":       {"emulator": "PCSX2-Qt",               "launch_classes": (1,),
                  "extensions": [".iso", ".bin", ".cue", ".chd", ".m3u", ".mdf"], "note": ""},
    "ps3":       {"emulator": "RPCS3",                  "launch_classes": (3,),
                  "extensions": [".iso"],
                  "note": "Folder games are detected by the EBOOT.BIN inside them; "
                          "a standalone .iso is the fallback."},
    "ps4":       {"emulator": "ShadPS4",                "launch_classes": (4,),
                  "extensions": [".pkg"],
                  "note": "Needs ShadPs4Plus PKG Extractor (set its path below) to unpack .pkg files."},
    "ps5":       {"emulator": "",                       "launch_classes": (),
                  "extensions": [],
                  "note": "No PS5 emulator exists yet, so this row stays inert until one does."},
    "psp":       {"emulator": "PPSSPP",                 "launch_classes": (1,),
                  "extensions": [".iso", ".cso", ".chd", ".pbp"], "note": ""},
    "vita":      {"emulator": "Vita3K",                 "launch_classes": (5,),
                  "extensions": [".vpk"],
                  "note": ".vpk installs into Vita3K itself — that install step isn't designed yet."},
    "xbox":      {"emulator": "xemu",                   "launch_classes": (2,),
                  "extensions": [".iso", ".xiso"], "note": ""},
    "xbox360":   {"emulator": "Xenia Canary",           "launch_classes": (2,),
                  "extensions": [".iso", ".xex", ".zar"], "note": ""},
    # Ready for when an emulator exists: the category, wishlist platform and
    # this row are in place; pick Custom… and set its path, arguments and
    # file types. No catalog entry or launch rules yet.
    "xboxseries": {"emulator": "",                      "launch_classes": (),
                   "extensions": [],
                   "note": "No Xbox Series X/S emulator exists yet. When one does, choose "
                           "Custom… and set its path, arguments and file types here."},
}

# Rows with no emulator that can ever be configured.
_INERT = frozenset({"ps5"})

# Safety net: if a platform is added to platforms.py without an entry above,
# it still gets a (blank) row instead of crashing the Settings page.
for _pid in EMULATOR_PLATFORMS:
    DEFAULTS.setdefault(_pid, {"emulator": "", "launch_classes": (),
                               "extensions": [], "note": ""})


def default_extensions(platform: str) -> List[str]:
    return list(DEFAULTS.get(platform, {}).get("extensions", []))


# File types the scan should find as games although the emulator can't open them directly
# (they are installed INTO the emulator, see console_assist.py).
INSTALL_ONLY = {"3ds": [".cia"]}


def install_only_extensions(platform: str) -> List[str]:
    return list(INSTALL_ONLY.get(platform, []))


def platform_note(platform: str) -> str:
    return DEFAULTS.get(platform, {}).get("note", "")


def is_inert(platform: str) -> bool:
    """True for a row that can never be configured (PS5 today)."""
    return platform in _INERT


def parse_extensions(text) -> List[str]:
    """Normalize user input ('.GBA, gb  .gbc') or a list into a clean list:
    lowercase, leading dot, de-duplicated, original order kept. Anything that
    isn't plain letters/digits after the dot is dropped."""
    if text is None:
        return []
    if isinstance(text, (list, tuple)):
        parts = [str(t) for t in text]
    else:
        parts = re.split(r"[,\s;]+", str(text))
    out = []
    for part in parts:
        ext = part.strip().lower().lstrip(".")
        if not ext or not re.fullmatch(r"[a-z0-9]+", ext):
            continue
        ext = "." + ext
        if ext not in out:
            out.append(ext)
    return out


def format_extensions(exts) -> str:
    """List -> the comma-separated text shown in the Settings field."""
    return ", ".join(parse_extensions(exts))


# ─────────────────────────────────────────────────────────────────────────────
# Emulator catalog — what the user can choose between, per platform
# ─────────────────────────────────────────────────────────────────────────────
# Entry fields:
#   id       stable key stored in emulator_config.emulator_id
#   name     label shown in the dropdown
#   bins     executable names to look for on PATH / in common folders
#   flatpak  Flathub app id ("" if none) - detected via `flatpak info`
#   tokens   lowercase words that identify its binary or AppImage file name
#            (matched against whole words of the file name, so "eden" never
#            matches "hidden")
#   note     optional line shown under the dropdown
# The first entry for a platform is the spec's default. "custom" and "none"
# are added automatically by choices_for().

CUSTOM = "custom"
NONE = ""          # nothing chosen yet

_E = lambda id, name, bins=(), flatpak="", tokens=(), note="": {
    "id": id, "name": name, "bins": tuple(bins), "flatpak": flatpak,
    "tokens": tuple(tokens), "note": note}

_RETROARCH = _E("retroarch", "RetroArch", ["retroarch"], "org.libretro.RetroArch",
                ["retroarch"],
                "RetroArch needs a core chosen on the command line, e.g. "
                "-L /path/to/core.so {rom}, set in the arguments below.")
_DOLPHIN = [
    _E("dolphin", "Dolphin", ["dolphin-emu", "dolphin-emu-nogui"],
       "org.DolphinEmu.dolphin-emu", ["dolphin"]),
]

CATALOG: Dict[str, List[dict]] = {
    "nes": [
        _E("mesen", "Mesen", ["mesen", "Mesen"], "io.github.SourMesen.Mesen2", ["mesen", "mesen2"]),
        _E("fceux", "FCEUX", ["fceux"], "net.fceux.fceux", ["fceux"]),
        _E("nestopia", "Nestopia UE", ["nestopia"], "ca._0ldsk00l.Nestopia", ["nestopia"]),
        _RETROARCH,
    ],
    "snes": [
        _E("snes9x", "Snes9x", ["snes9x-gtk", "snes9x"], "com.snes9x.Snes9x", ["snes9x"]),
        _E("bsnes", "bsnes", ["bsnes"], "dev.bsnes.bsnes", ["bsnes"]),
        _E("mesen", "Mesen", ["mesen", "Mesen"], "io.github.SourMesen.Mesen2", ["mesen", "mesen2"]),
        _RETROARCH,
    ],
    "n64": [
        _E("rmg", "Rosalie's Mupen GUI (RMG)", ["RMG", "rmg"], "com.github.Rosalie241.RMG", ["rmg"]),
        _E("mupen64plus", "Mupen64Plus", ["mupen64plus"], "", ["mupen64plus"]),
        _RETROARCH,
    ],
    "gamecube": list(_DOLPHIN),
    "wii": list(_DOLPHIN),
    "wiiu": [
        _E("cemu", "Cemu", ["cemu", "Cemu"], "info.cemu.Cemu", ["cemu"]),
    ],
    "switch": [
        _E("eden", "Eden", ["eden"], "dev.eden_emu.eden", ["eden"],
           ".nsz requires Eden Nightly - stable Eden does not support .nsz."),
        _E("citron", "Citron", ["citron"], "", ["citron"]),
        _E("ryubing", "Ryubing (Ryujinx fork)", ["Ryujinx", "ryujinx", "ryubing"], "",
           ["ryujinx", "ryubing"]),
        _E("ryujinx", "Ryujinx (original, discontinued)", ["Ryujinx", "ryujinx"], "",
           ["ryujinx"], "The original Ryujinx project was discontinued."),
        _E("yuzu", "yuzu (discontinued)", ["yuzu"], "org.yuzu_emu.yuzu", ["yuzu"],
           "yuzu was discontinued; kept only for existing setups."),
    ],
    "switch2": [],
    "gba": [
        _E("mgba", "mGBA", ["mgba-qt", "mgba"], "io.mgba.mGBA", ["mgba"]),
        _E("visualboyadvance", "VisualBoyAdvance-M", ["visualboyadvance-m", "vbam"],
           "com.vba_m.visualboyadvance-m", ["visualboyadvance", "vbam"]),
        _RETROARCH,
    ],
    "ds": [
        _E("melonds", "melonDS", ["melonDS", "melonds"], "net.kuribo64.melonDS", ["melonds"]),
        _E("desmume", "DeSmuME", ["desmume"], "org.desmume.DeSmuME", ["desmume"]),
        _RETROARCH,
    ],
    "3ds": [
        _E("azahar", "Azahar", ["azahar", "azahar-qt"], "org.azahar_emu.Azahar", ["azahar"]),
        _E("lime3ds", "Lime3DS", ["lime3ds", "lime3ds-gui"], "io.github.lime3ds.Lime3DS",
           ["lime3ds"], "Lime3DS is no longer developed; Azahar continues it."),
        _E("citra", "Citra (discontinued)", ["citra", "citra-qt"], "org.citra_emu.citra",
           ["citra"], "Citra was discontinued."),
    ],
    "atari2600": [
        _E("stella", "Stella", ["stella"], "io.github.stella_emu.Stella", ["stella"]),
        _RETROARCH,
    ],
    "genesis": [
        _E("blastem", "BlastEm", ["blastem"], "", ["blastem"]),
        _E("kegafusion", "Kega Fusion", ["kega-fusion", "fusion"], "", ["kega", "fusion"]),
        _RETROARCH,
    ],
    "ps1": [
        _E("duckstation", "DuckStation", ["duckstation-qt", "duckstation"],
           "org.duckstation.DuckStation", ["duckstation"]),
        _E("mednafen", "Mednafen", ["mednafen"], "", ["mednafen"]),
        _RETROARCH,
    ],
    "ps2": [
        _E("pcsx2", "PCSX2-Qt", ["pcsx2-qt", "pcsx2"], "net.pcsx2.PCSX2", ["pcsx2"]),
        _RETROARCH,
    ],
    "ps3": [
        _E("rpcs3", "RPCS3", ["rpcs3"], "net.rpcs3.RPCS3", ["rpcs3"]),
    ],
    "ps4": [
        _E("shadps4", "ShadPS4", ["shadps4", "shadPS4"], "net.shadps4.shadPS4", ["shadps4"],
           "Needs ShadPs4Plus PKG Extractor (set its path below) to unpack .pkg files."),
    ],
    "ps5": [],
    "psp": [
        _E("ppsspp", "PPSSPP", ["PPSSPPSDL", "PPSSPPQt", "ppsspp"], "org.ppsspp.PPSSPP",
           ["ppsspp", "ppssppsdl", "ppssppqt"]),
        _RETROARCH,
    ],
    "vita": [
        _E("vita3k", "Vita3K", ["Vita3K", "vita3k"], "org.vita3k.Vita3K", ["vita3k"],
           ".vpk installs into Vita3K itself - that install step isn't designed yet."),
    ],
    "xbox": [
        _E("xemu", "xemu", ["xemu"], "app.xemu.xemu", ["xemu"]),
    ],
    "xbox360": [
        _E("xenia_canary", "Xenia Canary", ["xenia_canary", "xenia-canary", "xenia"], "",
           ["xenia", "xenia_canary"]),
    ],
    "xboxseries": [],
}

# Anything missing from the table above still works (just custom/none).
for _pid in EMULATOR_PLATFORMS:
    CATALOG.setdefault(_pid, [])


def choices_for(platform: str) -> List[tuple]:
    """[(emulator_id, label), ...] for the dropdown: a 'not chosen' row, every
    catalog emulator, then 'Custom...'."""
    if is_inert(platform):
        return [(NONE, "No emulator exists yet")]
    out = [(NONE, "Not chosen")]
    out += [(e["id"], e["name"]) for e in CATALOG.get(platform, [])]
    out.append((CUSTOM, "Custom\u2026"))
    return out


def get_entry(platform: str, emulator_id: Optional[str]) -> Optional[dict]:
    for e in CATALOG.get(platform, []):
        if e["id"] == emulator_id:
            return e
    return None


def is_valid_choice(platform: str, emulator_id: Optional[str]) -> bool:
    if emulator_id in (NONE, None, CUSTOM):
        return True
    return get_entry(platform, emulator_id) is not None


def default_emulator_id(platform: str) -> str:
    """Catalog id of the spec's default emulator for this platform ('' if none).
    Used to seed new rows and to backfill rows made before choices existed."""
    name = DEFAULTS.get(platform, {}).get("emulator", "")
    for e in CATALOG.get(platform, []):
        if e["name"] == name:
            return e["id"]
    return NONE


def choice_note(platform: str, emulator_id: Optional[str]) -> str:
    e = get_entry(platform, emulator_id)
    return e["note"] if e else ""


# ─────────────────────────────────────────────────────────────────────────────
# Detection
# ─────────────────────────────────────────────────────────────────────────────
# A "command" is what gets stored in emulator_config.emulator_path: either a
# file path, or `flatpak run <app-id>`. Use split_command() to turn it into an
# argv list when launching.

FLATPAK_PREFIX = "flatpak run "

# Folders worth searching for downloaded emulators / AppImages. Searched only
# to a small depth and a hard entry cap, so this never walks a huge tree.
_SEARCH_DIRS = [
    "~/Applications", "~/applications", "~/AppImages", "~/Appimages",
    "~/Emulators", "~/emulators", "~/Emulation", "~/emulation",
    "~/Games", "~/games", "~/Downloads", "~/Desktop",
    "~/.local/bin", "~/bin", "~/.local/share/applications",
    "/opt", "/usr/local/bin",
]
_MAX_DEPTH = 3
_MAX_ENTRIES = 6000


def split_command(command: str) -> List[str]:
    """Emulator command -> argv list ('flatpak run x' or '/path/with spaces'
    both work). A bare path containing spaces is kept whole when it exists."""
    command = (command or "").strip()
    if not command:
        return []
    expanded = os.path.expanduser(command)
    if os.path.exists(expanded):
        return [expanded]
    try:
        parts = shlex.split(command)
    except ValueError:
        parts = command.split()
    if parts:
        parts[0] = os.path.expanduser(parts[0])
    return parts


def flatpak_command(app_id: str) -> str:
    return FLATPAK_PREFIX + app_id


def _flatpak_app_id(command: str) -> Optional[str]:
    parts = split_command(command)
    if len(parts) >= 3 and os.path.basename(parts[0]) == "flatpak" and parts[1] == "run":
        return parts[-1]
    return None


@lru_cache(maxsize=64)
def _flatpak_installed(app_id: str, _stamp: int = 0) -> bool:
    exe = shutil.which("flatpak")
    if not exe or not app_id:
        return False
    try:
        r = subprocess.run([exe, "info", app_id], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=6)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def clear_detection_cache():
    _flatpak_installed.cache_clear()


def _is_exec(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def _name_matches(filename: str, tokens) -> bool:
    low = filename.lower()
    stem = re.sub(r"\.(appimage|exe|sh)$", "", low)
    words = [w for w in re.split(r"[^a-z0-9]+", stem) if w]
    return any(t in words for t in tokens)


def _walk_for(entry: dict, extra_dirs=()):
    """Yield candidate files for an emulator from the search folders."""
    tokens = entry["tokens"]
    if not tokens:
        return
    seen = 0
    for base in list(_SEARCH_DIRS) + list(extra_dirs):
        base = os.path.expanduser(base)
        if not os.path.isdir(base):
            continue
        base_depth = base.rstrip(os.sep).count(os.sep)
        for dirpath, dirnames, filenames in os.walk(base):
            if dirpath.count(os.sep) - base_depth >= _MAX_DEPTH:
                dirnames[:] = []
            dirnames[:] = [d for d in dirnames if not d.startswith(".")
                           or d in (".local",)]
            for fn in filenames:
                seen += 1
                if seen > _MAX_ENTRIES:
                    return
                if not _name_matches(fn, tokens):
                    continue
                full = os.path.join(dirpath, fn)
                low = fn.lower()
                if low.endswith((".appimage", ".sh")) or _is_exec(full):
                    # skip obvious non-programs that share the name
                    if low.endswith((".desktop", ".png", ".svg", ".txt", ".md",
                                     ".json", ".zip", ".7z", ".tar", ".gz", ".xz")):
                        continue
                    yield full


def detect_emulator(platform: str, emulator_id: str, extra_dirs=()) -> Optional[dict]:
    """
    Find a catalog emulator on this machine. Returns
        {"command": str, "kind": "path"|"flatpak", "source": str}
    or None. Order: PATH, Flatpak, then a bounded search of common folders
    (AppImages in ~/Applications, ~/Downloads, /opt, ...). Never raises.
    """
    entry = get_entry(platform, emulator_id)
    if entry is None:
        return None
    try:
        for b in entry["bins"]:
            hit = shutil.which(b)
            if hit:
                return {"command": hit, "kind": "path", "source": "PATH"}
        if entry["flatpak"] and _flatpak_installed(entry["flatpak"]):
            return {"command": flatpak_command(entry["flatpak"]),
                    "kind": "flatpak", "source": "Flatpak"}
        found = []
        for p in _walk_for(entry, extra_dirs):
            found.append(p)
        if found:
            # prefer executable files, then the most recently modified
            found.sort(key=lambda p: (not _is_exec(p), -os.path.getmtime(p)))
            return {"command": found[0], "kind": "path",
                    "source": os.path.dirname(found[0])}
    except Exception:
        return None
    return None


def command_status(command: str, inert: bool = False) -> tuple:
    """(text, level) for the status badge. level: ok | warn | bad | muted."""
    if inert:
        return "inert", "muted"
    command = (command or "").strip()
    if not command:
        return "not set", "muted"
    app_id = _flatpak_app_id(command)
    if app_id:
        if not shutil.which("flatpak"):
            return "\u26a0 flatpak not installed", "bad"
        if _flatpak_installed(app_id):
            return "\u2713 Flatpak found", "ok"
        return "\u26a0 Flatpak app not installed", "bad"
    parts = split_command(command)
    first = parts[0] if parts else command
    if os.sep in first or first.startswith("~"):
        p = os.path.expanduser(first)
        if _is_exec(p):
            return "\u2713 found", "ok"
        if os.path.isfile(p):
            return "\u26a0 not executable", "warn"
        return "\u26a0 not found", "bad"
    if shutil.which(first):
        return "\u2713 found", "ok"
    return "\u26a0 not found", "bad"
