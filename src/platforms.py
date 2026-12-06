"""
platforms.py — console/PC platform association for VaultPlay categories

Each category is associated with exactly one platform. PC categories use the
existing Wine/Proton install + save-backup flow. Every other platform is an
emulated console and skips the PC-only features (ProtonDB lookups,
redistributables, install type, Wine/Proton layer).

Platform ids are stable and stored in categories.platform; labels are for
display only.
"""

import re
from typing import Optional

PC = "pc"

# (id, display label) — order is the order shown in the Settings dropdown.
PLATFORMS = [
    ("pc",      "PC"),
    ("nes",     "NES"),
    ("snes",    "SNES"),
    ("n64",     "N64"),
    ("gamecube", "GameCube"),
    ("wii",     "Wii"),
    ("wiiu",    "Wii U"),
    ("switch",  "Switch"),
    ("switch2", "Switch 2"),
    ("gba",     "GBA"),
    ("ds",      "DS"),
    ("3ds",     "3DS"),
    ("atari2600", "Atari 2600"),
    ("genesis", "Genesis"),
    ("ps1",     "PS1"),
    ("ps2",     "PS2"),
    ("ps3",     "PS3"),
    ("ps4",     "PS4"),
    ("ps5",     "PS5"),
    ("psp",     "PSP"),
    ("vita",    "Vita"),
    ("xbox",    "Xbox"),
    ("xbox360", "Xbox 360"),
    ("xboxseries", "Xbox Series X/S"),
]

PLATFORM_IDS = frozenset(pid for pid, _ in PLATFORMS)
_LABELS = dict(PLATFORMS)

# Folder-name aliases (normalized: lowercase, letters/digits only) used ONLY to
# pre-select a platform when a category is first created. Never applied to a
# category that already exists, and always changeable in Settings → Categories.
_ALIASES = {
    "pc": "pc", "windows": "pc", "win": "pc",
    "nes": "nes", "nintendoentertainmentsystem": "nes", "famicom": "nes",
    "snes": "snes", "supernintendo": "snes", "sfc": "snes", "superfamicom": "snes",
    "gamecube": "gamecube", "gc": "gamecube", "ngc": "gamecube",
    "nintendogamecube": "gamecube",
    "wii": "wii", "nintendowii": "wii",
    "wiiu": "wiiu", "nintendowiiu": "wiiu",
    "switch": "switch", "nintendoswitch": "switch", "ns": "switch",
    "switch2": "switch2", "nintendoswitch2": "switch2", "ns2": "switch2",
    "n64": "n64", "nintendo64": "n64",
    # Game Boy / Game Boy Color have no platform of their own — they share GBA's
    "gba": "gba", "gameboyadvance": "gba",
    "gb": "gba", "gbc": "gba", "gameboy": "gba", "gameboycolor": "gba",
    "gbagb": "gba", "gbgbc": "gba",
    "ds": "ds", "nds": "ds", "nintendods": "ds",
    "3ds": "3ds", "n3ds": "3ds", "nintendo3ds": "3ds",
    "atari2600": "atari2600", "atari": "atari2600", "a2600": "atari2600", "atari26": "atari2600",
    "genesis": "genesis", "segagenesis": "genesis", "megadrive": "genesis",
    "segamegadrive": "genesis", "md": "genesis",
    "ps1": "ps1", "psx": "ps1", "psone": "ps1", "playstation": "ps1",
    "playstation1": "ps1", "sonyplaystation": "ps1",
    "ps2": "ps2", "playstation2": "ps2",
    "ps3": "ps3", "playstation3": "ps3",
    "ps4": "ps4", "playstation4": "ps4",
    "ps5": "ps5", "playstation5": "ps5",
    "psp": "psp", "playstationportable": "psp", "sonypsp": "psp",
    "vita": "vita", "psvita": "vita", "playstationvita": "vita",
    "xbox": "xbox", "originalxbox": "xbox", "xbox1": "xbox",
    "xbox360": "xbox360", "x360": "xbox360",
    "xboxseries": "xboxseries", "xboxseriesx": "xboxseries", "xboxseriess": "xboxseries",
    "xboxseriesxs": "xboxseries", "xboxseriessx": "xboxseries", "seriesx": "xboxseries",
    "seriesxs": "xboxseries", "xsx": "xboxseries", "xss": "xboxseries", "xbsx": "xboxseries",
}


def _normalize(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def guess_platform(folder_name: str) -> str:
    """Best-effort platform for a brand-new category from its folder name.
    Anything unrecognized defaults to PC (the app's existing behavior)."""
    return _ALIASES.get(_normalize(folder_name), PC)


def is_valid_platform(platform: Optional[str]) -> bool:
    return platform in PLATFORM_IDS


def platform_label(platform: Optional[str]) -> str:
    return _LABELS.get(platform or PC, _LABELS[PC])


def is_pc(platform: Optional[str]) -> bool:
    """True for PC. A missing/unknown value counts as PC so older rows and
    uncategorized games keep using the Wine/Proton flow."""
    return (platform or PC) == PC or platform not in PLATFORM_IDS


def is_console(platform: Optional[str]) -> bool:
    return not is_pc(platform)
