"""
scanner.py — NAS game folder scanner for VaultPlay

Structure:
  <nas_games_path>/
    <Category>/          ← direct subfolders = filter categories
      <Game>/            ← game folder (up to 3 levels deep)
        *.rar / *.7z / *.zip / loose files

Skips: update, dlc, patch, bonus, extras, soundtrack, manual, redist, etc.
Cleans folder names for display/search: strips -(12345), MULTiN-ElAmigos, etc.
"""


from core.utils import utcnow as _utcnow
import os, re, logging, datetime, time, subprocess
from pathlib import Path
from typing import Optional

import db
from emulation import platforms

log = logging.getLogger(__name__)

SKIP_FOLDER_RE = re.compile(
    r"^(update|updates|upd|upds|patch|patches|dlc|bonus|extras|extra|"
    r"soundtrack|ost|manual|manuals|doc|docs|readme|redist|"
    r"redistributable|redistributables|crack|fix|nfo|sample|"
    r"subs|subtitles|subtitle|bonus.content|tool|tools)$",
    re.IGNORECASE
)

# Keywords may appear anywhere in the filename (e.g. "Gw2Setup-64.exe");
# "start*.exe" is still only matched at the START of the name. Uninstallers
# and DirectX/redist setups are excluded so portable games that bundle them
# aren't misclassified as 'installer'.
INSTALLER_RE = re.compile(
    r"(?:^|[\\/])(?![^\\/]*(?:unins|dxsetup|redist))"
    r"(?:[^\\/]*(?:setup|install|autorun|autoplay)|start)[^\\/]*\.exe$",
    re.IGNORECASE
)
ISO_RE       = re.compile(r"\.iso$", re.IGNORECASE)
GAME_EXE_RE  = re.compile(r"\.exe$", re.IGNORECASE)
SKIP_EXE_RE  = re.compile(
    r"(setup|install|unins|uninstall|crash|report|redist|vcredist"
    r"|directx|dxsetup|ue4prereq|dotnet|oalinst|physx|browser"
    r"|helper|update|patch)",
    re.IGNORECASE
)
RAR_PART1_MIN_ENTRIES = 3

# ── Update & DLC Install Support — addon classification ────────────────────────
# Splits what SKIP_FOLDER_RE used to lump together as "ignore entirely" into
# two groups: things that genuinely are clutter (still fully ignored), and
# things that are real installable content VaultPlay should track as a
# game_addons row instead of silently dropping.
#
# Applied to BOTH subfolder names AND individual archive filenames sitting
# as loose siblings next to the base archive — confirmed necessary from real
# library data where update/DLC/crackfix content ships as a flat sibling
# file at least as often as a dedicated subfolder (e.g. breath.of.fire.iv's
# "extras-breath.of.fire.iv.rar" sits directly next to the base archive,
# no subfolder at all).

TRUE_SKIP_ADDON_RE = re.compile(
    r"(manual|manuals|doc|docs|readme|redist|redistributable|"
    r"redistributables|nfo|sample|subs|subtitles|subtitle|tool|tools)",
    re.IGNORECASE
)
UPDATE_ADDON_RE = re.compile(r"\bupdates?\b|\bupds?\b|\bpatch\b|\bpatches\b", re.IGNORECASE)
CRACKFIX_ADDON_RE = re.compile(r"crack.?fix|\bcrack\b|\bfix\b", re.IGNORECASE)
DLC_ADDON_RE = re.compile(
    r"\bdlc\b|\bbonus\b|\bextras?\b|soundtrack|\bost\b|artbook|"
    r"season.?pass|content.?pack",
    re.IGNORECASE
)

# Multi-part archive volumes — used to collapse a base archive's own
# continuation files ("game.part2.rar", "game.7z.002") so they're never
# mistaken for a separate addon sitting next to the base archive.
_PART_VOLUME_RE = re.compile(r"^(.*?)[\.\-_]?part0*\d+(\.rar)$", re.IGNORECASE)
_SEVENZ_VOLUME_RE = re.compile(r"^(.*)(\.7z)\.\d+$", re.IGNORECASE)


def _addon_role(name: str) -> Optional[str]:
    """
    Classify a folder or archive filename for addon purposes.
    Returns 'update' | 'crackfix' | 'dlc' | 'skip' | None.
    'dlc' is not yet split into installable_dlc vs bonus here — that split
    needs to know whether an exe was found, which happens after peeking
    the archive, so it's resolved later in _scan_addons_for_game().
    'skip' means genuinely irrelevant clutter (manuals, redists, etc.) —
    ignored entirely, same as SKIP_FOLDER_RE always did for these.
    None means no keyword matched at all — for folders, treated as skip;
    for archive filenames, means "this isn't obviously an addon by name"
    and it's left alone rather than guessed at.
    """
    if TRUE_SKIP_ADDON_RE.search(name):
        return "skip"
    if UPDATE_ADDON_RE.search(name):
        return "update"
    if CRACKFIX_ADDON_RE.search(name):
        return "crackfix"
    if DLC_ADDON_RE.search(name):
        return "dlc"
    return None


def _logical_archive_name(filename: str) -> str:
    """Collapse a multi-part volume filename to its logical archive identity."""
    m = _PART_VOLUME_RE.match(filename)
    if m:
        return (m.group(1) + m.group(2)).lower()
    m = _SEVENZ_VOLUME_RE.match(filename)
    if m:
        return (m.group(1) + m.group(2)).lower()
    return filename.lower()


def _base_archive_group(folder: Path, base_archive_name: Optional[str]) -> set:
    """
    Return the set of filenames (at folder's top level) that belong to the
    SAME logical archive as base_archive_name — i.e. its own continuation
    volumes. These must be excluded when scanning for sibling addon archives,
    or a base game's own multi-part volumes would be misdetected as addons.
    """
    if not base_archive_name:
        return set()
    base_logical = _logical_archive_name(base_archive_name)
    group = set()
    try:
        for e in folder.iterdir():
            if e.is_file() and _logical_archive_name(e.name) == base_logical:
                group.add(e.name)
    except OSError:
        pass
    return group


# ── Update & DLC Install Support — version detection ────────────────────────────
# detect_version() contract: at most ONE of dotted/plain/date is ever
# populated per string — these are different, non-comparable numbering
# schemes, never merged. Priority within one string matters: date must be
# checked before the general dotted pattern, or a date like "14.08.2023"
# gets misread as version 14.8.2023.
#
# Patterns and their priority order below are grounded in a real-data scan
# of a 698-game library (see Notion project log), not assumed conventions —
# the dash-range "update X.Y - A.B" pattern is by far the most common
# (144 hits), followed by the explicit "patch_..._to_..." pattern (50 hits),
# then bare date versioning (38 hits). A literal "build X to build Y"
# pattern — the originally-assumed convention — turned out to appear
# exactly once in the whole library and wasn't even a genuine range.

_DATE_VERSION_RE = re.compile(r"\b(\d{1,2}\.\d{1,2}\.\d{4})\b")
_PATCH_TO_RE = re.compile(
    r"patch_.*?_to_.*?(\d+\.\d+(?:\.\d+)*)", re.IGNORECASE
)
_DASH_RANGE_RE = re.compile(
    r"update\s+\d+(?:\.\d+)*\s*-\s*(\d+(?:\.\d+)*)", re.IGNORECASE
)
_BARE_UPDATE_DOTTED_RE = re.compile(
    r"update\s+(\d+\.\d+(?:\.\d+)*)", re.IGNORECASE
)
_BARE_BUILD_RE = re.compile(r"(?<![a-zA-Z])build\s*[:\-_]?\s*(\d{3,})(?!\d)", re.IGNORECASE)
# Generic bare "vX.Y[letter]" or "X.Y.Z" with no trigger keyword at all —
# lowest priority, only used as a last resort. Needed specifically for a
# BASE game's own embedded version tag (e.g. "Darksiders III Deluxe Edition
# v1.4a", "Forza Horizon 4 ... v1.465.282") which carries no "update"/
# "patch"/"build" keyword to anchor on — confirmed a real, common pattern
# for seeding installed_version from the base archive itself.
# Uses (?<![\d.]) / (?![\d.]) instead of \b — underscore is a "word"
# character in regex terms, so \b fails to match between "_" and a digit
# (confirmed missing "1.5.5" in a real GOG-style installer exe name like
# "setup_..._1.5.5_64517_gog_(90232).exe", a very common separator style
# for this kind of filename).
_GENERIC_BARE_DOTTED_RE = re.compile(
    r"(?<![\d.])v?(\d+\.\d+(?:\.\d+)*[a-z]?)(?![\d.])", re.IGNORECASE
)


def detect_version(text: str) -> dict:
    """
    Extract a version from a single filename/folder-name string.
    Returns {"dotted": str|None, "plain": str|None, "date": str|None} —
    at most one key is ever populated.
    """
    result = {"dotted": None, "plain": None, "date": None}
    if not text:
        return result

    m = _DATE_VERSION_RE.search(text)
    if m:
        result["date"] = m.group(1)
        return result

    m = _PATCH_TO_RE.search(text)
    if m:
        result["dotted"] = m.group(1)
        return result

    m = _DASH_RANGE_RE.search(text)
    if m:
        result["dotted"] = m.group(1)
        return result

    m = _BARE_UPDATE_DOTTED_RE.search(text)
    if m:
        result["dotted"] = m.group(1)
        return result

    m = _BARE_BUILD_RE.search(text)
    if m:
        result["plain"] = m.group(1)
        return result

    # Last resort — no trigger keyword at all, just a bare version-shaped
    # substring. Deliberately checked last since it's the least specific
    # and most prone to false positives on unrelated digit.digit patterns.
    m = _GENERIC_BARE_DOTTED_RE.search(text)
    if m:
        result["dotted"] = m.group(1)
        return result

    return result


# ── Base game version: version + build pairs, Switch tags, DLC count ─────────
# detect_version() above returns at most ONE of dotted/plain/date (the addon
# pipeline depends on that). The base game's own NAS version can carry a
# version AND a build together, and Switch dumps carry their own tags:
#   "Game - v1.6.23508 Build 28572959.rar"        -> dotted 1.6.23508, plain 28572959
#   "Game [0100…000] [v1966080] (1G+1U+3D).xci"   -> plain 1966080 (update no.), dlc 3
#   "Game [0100…000] [v1.6.0].nsp"                -> dotted 1.6.0
_ARCHIVE_EXT_RE = re.compile(
    r"(\.part\d+)?\.(zip|rar|7z|tar|gz|iso|chd|cso|xci|xcz|nsp|nsz|r\d\d)(\.\d{3})?$",
    re.IGNORECASE)
_SWITCH_UPDATE_NO_RE = re.compile(r"\[v(\d+)\]", re.IGNORECASE)
_SWITCH_DISPLAY_VER_RE = re.compile(r"\[v(\d+(?:\.\d+)+)\]", re.IGNORECASE)
_CONTENTS_RE = re.compile(r"\(\s*(\d+\s*[GUD](?:\s*\+\s*\d+\s*[GUD])*)\s*\)", re.IGNORECASE)
_V_PREFIXED_DOTTED_RE = re.compile(r"(?<![\w.])v(\d+(?:\.\d+)+[a-z]?)(?![\d.])", re.IGNORECASE)


def _strip_archive_ext(name: str) -> str:
    prev = None
    while prev != name:
        prev, name = name, _ARCHIVE_EXT_RE.sub("", name)
    return name


def _dlc_count(name: str) -> Optional[int]:
    """DLC count from a merged-dump contents tag like "(1G+1U+3D)"."""
    m = _CONTENTS_RE.search(name)
    if not m:
        return None
    parts = dict((k.upper(), int(n)) for n, k in
                 re.findall(r"(\d+)\s*([GUD])", m.group(1), re.IGNORECASE))
    if "G" not in parts:
        return None
    return parts.get("D", 0)


def detect_base_version(name: str) -> dict:
    """Version info from ONE file/folder name of a base game.
    Returns {"dotted", "plain", "date", "dlc_count"}; unlike detect_version(),
    dotted and plain can both be set (a version and its build)."""
    out = {"dotted": None, "plain": None, "date": None, "dlc_count": None}
    if not name:
        return out
    out["dlc_count"] = _dlc_count(name)
    s = _strip_archive_ext(name)
    m = _SWITCH_DISPLAY_VER_RE.search(s)
    if m:
        out["dotted"] = m.group(1)
        return out
    m = _SWITCH_UPDATE_NO_RE.search(s)
    if m:
        out["plain"] = m.group(1)
        return out
    build = _BARE_BUILD_RE.search(s)
    ver = _V_PREFIXED_DOTTED_RE.search(s)
    if build and ver:
        out["dotted"], out["plain"] = ver.group(1), build.group(1)
        return out
    single = detect_version(s)
    out.update(dotted=single["dotted"], plain=single["plain"], date=single["date"])
    return out


def _version_fields(v: dict) -> int:
    return sum(1 for k in ("dotted", "plain", "date") if v.get(k))


def detect_base_version_from(archive_name: Optional[str], folder_name: Optional[str],
                             exe_names: list = ()) -> dict:
    """Best base-game version across its names: the archive/file name and
    the folder name (a version+build pair beats a single value; on a tie the
    archive wins), then exe names inside the archive as a last resort. The
    DLC count comes from whichever name carries a (xG+yU+zD) tag."""
    cands = [detect_base_version(n) for n in (archive_name, folder_name) if n]
    best = max(cands, key=_version_fields, default=None) if cands else None
    if not best or not _version_fields(best):
        for exe in exe_names:
            v = detect_base_version(exe)
            if _version_fields(v):
                best = v
                break
    best = dict(best) if best else {"dotted": None, "plain": None, "date": None,
                                    "dlc_count": None}
    best["dlc_count"] = next((c["dlc_count"] for c in cands
                              if c["dlc_count"] is not None), None)
    return best


def record_nas_version(game_id: int, source: str, archive_name: Optional[str],
                       folder_name: Optional[str], exe_names: list = ()) -> None:
    """Detect and store the base game's NAS version. `source` identifies the
    exact file/folder it came from: a manual edit is kept until it changes."""
    v = detect_base_version_from(archive_name, folder_name, exe_names)
    try:
        db.record_scanned_nas_version(game_id, source, v["dotted"], v["plain"],
                                      v["date"], v["dlc_count"])
    except Exception as e:
        log.error("Error storing NAS version for game_id=%d: %s", game_id, e)


def detect_addon_version(archive_name: Optional[str], exe_names: list,
                         folder_name: Optional[str] = None) -> dict:
    """
    Detect a version for one addon, checking sources in priority order —
    archive filename first, then exe filenames inside it, then the
    containing folder name last. This order is confirmed from real library
    data: archive/exe filenames carry version info far more reliably than
    folder names (only 4 folder-level hits across 698 games scanned).
    Returns the FIRST non-empty detect_version() result — sources are never
    merged across each other.
    """
    if archive_name:
        result = detect_version(archive_name)
        if result["dotted"] or result["plain"] or result["date"]:
            return result
    for exe_name in exe_names:
        result = detect_version(exe_name)
        if result["dotted"] or result["plain"] or result["date"]:
            return result
    if folder_name:
        result = detect_version(folder_name)
        if result["dotted"] or result["plain"] or result["date"]:
            return result
    return {"dotted": None, "plain": None, "date": None}


# ── Folder name cleaning ───────────────────────────────────────────────────────

# Patterns to strip from folder names before using as display/search name
_CLEAN_PATTERNS = [
    # Switch dump tags: title ID "[0100152000022000]", version "[v1966080]" /
    # "[v1.6.0]", contents "(1G+1U+48D)". The version and DLC count are read
    # separately (detect_base_version); they don't belong in the title.
    re.compile(r"\s*\[[0-9A-Fa-f]{16}\]"),
    re.compile(r"\s*\[v\d+(?:\.\d+)*\]", re.IGNORECASE),
    re.compile(r"\s*\(\s*\d+\s*G(?:\s*\+\s*\d+\s*[GUD])*\s*\)", re.IGNORECASE),
    # DODI / FitGirl style: "– [DODI Repack]" or similar
    re.compile(r"\s*[-–]\s*\[.*?Repack.*?\]\s*$", re.IGNORECASE),
    # "(v12345 + All DLCs + MULTi6)" style blocks
    re.compile(r"\s*\(v[\d. ]+.*?\)\s*$", re.IGNORECASE),
    # MULTiN-ElAmigos / MULTiN-PLAZA etc
    re.compile(r"\s*MULTi\d+[-_]\w+\s*$", re.IGNORECASE),
    # Standalone MULTiN at end
    re.compile(r"\s*MULTi\d+\s*$", re.IGNORECASE),
    # Trailing release group after dash: -CODEX -PLAZA -RUNE -CPY -EMPRESS -FLT
    re.compile(r"\s*-(?:CODEX|PLAZA|RUNE|CPY|EMPRESS|FLT|RELOADED|SKIDROW|"
               r"PROPHET|TENOKE|elamigos|ElAmigos|GOG|DODI|TiNYiSO|GoldBerg|"
               r"HOODLUM|RAZOR|REPACK|PROPER|READNFO|DARKSiDERS)\s*$",
               re.IGNORECASE),
    # Repackers written with spaces: "- El Amigo(s)", "- ElAmigos",
    # "- FitGirl", "- FitGirl Repack"
    re.compile(r"\s*[-–]\s*(?:El\s*Amigos?|FitGirl(?:\s+Repack)?)\s*$", re.IGNORECASE),
    # -(12345) or (12345) GOG/store IDs
    re.compile(r"\s*-?\(\d{4,7}\)\s*$"),
    # [GoldBerg] [EMPRESS] [anything in brackets] at end
    re.compile(r"\s*\[.*?\]\s*$"),
    # version strings: v1.2.3 or v1 12 3
    re.compile(r"\s*v\d[\d.\s]*$", re.IGNORECASE),
    # Build NNNNN
    re.compile(r"\s*Build\s*\d+\s*$", re.IGNORECASE),
    # + Co-op
    re.compile(r"\s*\+\s*Co-op\s*$", re.IGNORECASE),
    # Trailing hyphen/dash left over after stripping
    re.compile(r"\s*[-–]\s*$"),
]

# Scene-style names ("game-baldurs.gate.iii-(89470)", "game-crysis.warhead-
# (2.0.0.5)"): a "game-" prefix, and a version in brackets that has to go
# BEFORE dots become spaces (afterwards it's "(2 0 0 5)" and stays).
_SCENE_PREFIX_RE = re.compile(r"^game[-_.](?P<rest>\S+)$", re.IGNORECASE)
# No-Intro style tags: "(USA)", "(Europe)", "(En,Fr,De)", "(Rev 1)", "(v1.1)"
_REGION_WORDS = (r"usa|europe|japan|world|asia|korea|china|taiwan|australia|"
                 r"canada|brazil|france|germany|spain|italy|uk|eur|jpn|us|eu|jp|"
                 r"en|fr|de|es|it|nl|pt|sv|no|da|fi|ru|ko|zh|ja|pl")
_REGION_TAGS_RE = re.compile(
    r"\s*\((?:(?:" + _REGION_WORDS + r")(?:\s*[,+]\s*(?:" + _REGION_WORDS + r"))*"
    r"|rev\s*\w+|v\d+(?:\.\d+)*|proto(?:type)?|beta|demo|sample|unl|virtual console)\)",
    re.IGNORECASE)

_PAREN_VERSION_RE = re.compile(r"\s*-?\(\s*v?\d+(?:\.\d+)+\s*\)\s*$", re.IGNORECASE)


def clean_folder_name(folder_name: str) -> str:
    """
    Convert a raw folder name into a clean display/search name.
    e.g. "Sons of the Forest MULTi16-ElAmigos" → "Sons of the Forest"
         "The Medium-(49745)"                  → "The Medium"
         "against the storm-(84925)"            → "against the storm"
         "Elden Ring Shadow of the Erdtree v1 12 3" → "Elden Ring Shadow of the Erdtree"
         "game-baldurs.gate.iii-(89470)"        → "baldurs gate iii"
         "game-crysis.warhead-(2.0.0.5)"        → "crysis warhead"
    """
    name = folder_name.strip()
    m = _SCENE_PREFIX_RE.match(name)
    # Only a scene-style name loses "game-": no spaces, and dotted words or a
    # "(12345)" ID — so "Game-of-Thrones" style names are left alone.
    if m and ("." in m.group("rest") or re.search(r"\(\d+\)$", m.group("rest"))):
        name = m.group("rest")
    name = _PAREN_VERSION_RE.sub("", name)
    name = _REGION_TAGS_RE.sub("", name)
    # "PokemonHeartGold" (no spaces at all) → "Pokemon Heart Gold"
    if not re.search(r"[\s._-]", name):
        name = re.sub(r"(?<=[a-z])(?=[A-Z][a-z])", " ", name)
    name = name.replace("_", " ").replace(".", " ")
    name = re.sub(r"\s+", " ", name).strip()
    # Run multiple passes since stacked suffixes need multiple strips
    for _ in range(4):
        prev = name
        for pat in _CLEAN_PATTERNS:
            name = pat.sub("", name).strip()
        if name == prev:
            break
    return name or folder_name


def folder_display_name(folder_name: str) -> str:
    return clean_folder_name(folder_name)


# ── File classification ────────────────────────────────────────────────────────

def _classify_file_list(names):
    # Bundled dependency installers do not make a portable game an installer.
    names = [n.replace("\\", "/") for n in names]
    names = [n for n in names if not re.search(
        r"(?i)(?:^|/)(?:_?commonredist|_?redists?|directx|support/redist|prerequisites?)(?:/|$)", n)]
    for n in names:
        if ISO_RE.search(n):
            return "iso"
    for n in names:
        if INSTALLER_RE.search(n) and not re.search(r"(?i)(dxsetup|vcredist|vc_redist|unins)", Path(n).name):
            return "installer"
    for n in names:
        if GAME_EXE_RE.search(n) and not SKIP_EXE_RE.search(os.path.basename(n)):
            return "portable"
    return "portable"


def _peek_7z(path):
    """
    List entries inside a .7z archive without extracting.

    Tries the system 7z binary first — confirmed necessary from real library
    data: py7zr's pure-Python parser fails with "invalid header data" on many
    multi-volume repack archives (.7z.001 etc.) that the system 7z binary
    reads without issue. This mirrors installer.py's _extract_7z(), which
    already prefers the system binary for the same reason. Falls back to
    py7zr if the binary isn't installed.
    """
    import shutil as _shutil
    binary = _shutil.which("7z") or _shutil.which("7za") or _shutil.which("7zz")
    if binary:
        try:
            result = subprocess.run(
                [binary, "l", "-slt", str(path)],
                capture_output=True, text=True, timeout=30
            )
            if result.returncode == 0:
                names = re.findall(r"^Path = (.+)$", result.stdout, re.MULTILINE)
                # First "Path =" entry in -slt output is the archive itself
                # when listing a single/first-volume file — drop it if so.
                if names and names[0] == path.name:
                    names = names[1:]
                if names:
                    return names
            log.debug("7z binary listing failed for %s (rc=%d): %s",
                      path, result.returncode, result.stderr[:300])
        except Exception as e:
            log.debug("7z binary listing error for %s: %s", path, e)

    try:
        import py7zr
        with py7zr.SevenZipFile(str(path), mode="r") as z:
            return z.getnames()
    except Exception as e:
        log.debug("7z peek failed %s: %s", path, e)
        return None


def _find_rar_part2(p1):
    m = re.match(r"^(.+\.part)0*1(\.rar)$", p1.name, re.IGNORECASE)
    if m:
        for cand in [f"{m.group(1)}2{m.group(2)}",
                     f"{m.group(1)}02{m.group(2)}",
                     f"{m.group(1)}002{m.group(2)}"]:
            p = p1.parent / cand
            if p.exists():
                return p
    return None


def _peek_rar(path):
    """
    List entries inside a .rar archive without extracting.

    Tries rarfile first, then falls back to the system unrar binary, then
    the system 7z binary — same rationale as _peek_7z(): the pure-Python
    path can silently fail to list some real-world RAR archives that the
    system tools read fine.
    """
    try:
        import rarfile
        with rarfile.RarFile(str(path)) as rf:
            names = rf.namelist()
        if len(names) < RAR_PART1_MIN_ENTRIES:
            p2 = _find_rar_part2(path)
            if p2:
                try:
                    with rarfile.RarFile(str(p2)) as rf2:
                        names = list(set(names) | set(rf2.namelist()))
                except Exception:
                    log.debug("could not read extra RAR volume %s", p2, exc_info=True)
        if names:
            return names
    except Exception as e:
        log.debug("RAR peek (rarfile) failed %s: %s", path, e)

    import shutil as _shutil
    unrar_bin = _shutil.which("unrar")
    if unrar_bin:
        try:
            result = subprocess.run(
                [unrar_bin, "lb", str(path)],
                capture_output=True, text=True, timeout=30
            )
            if result.returncode == 0:
                names = [l for l in result.stdout.splitlines() if l.strip()]
                if names:
                    return names
            log.debug("unrar listing failed for %s (rc=%d)", path, result.returncode)
        except Exception as e:
            log.debug("RAR peek (unrar) failed %s: %s", path, e)

    binary_7z = _shutil.which("7z") or _shutil.which("7za") or _shutil.which("7zz")
    if binary_7z:
        try:
            result = subprocess.run(
                [binary_7z, "l", "-slt", str(path)],
                capture_output=True, text=True, timeout=30
            )
            if result.returncode == 0:
                names = re.findall(r"^Path = (.+)$", result.stdout, re.MULTILINE)
                if names and names[0] == path.name:
                    names = names[1:]
                if names:
                    return names
        except Exception as e:
            log.debug("RAR peek (7z) failed %s: %s", path, e)

    log.debug("RAR peek: all methods failed for %s", path)
    return None


def _peek_zip(path):
    try:
        import zipfile
        with zipfile.ZipFile(str(path)) as z:
            return z.namelist()
    except Exception as e:
        log.debug("ZIP peek failed %s: %s", path, e)
        return None


# ── Archive listing: one tool, asked once ─────────────────────────────────────
# 7-Zip reads .7z, .rar (RAR4 and RAR5), .zip and multi-volume sets (start at
# the first volume), so a single `7z l` call replaces the old chain of rarfile
# -> unrar -> 7z (up to three attempts, each with its own timeout, per RAR).
# The old per-format readers above are only used when 7-Zip isn't installed.
# Results are cached for the length of one scan, so classifying a game and then
# reading its version doesn't open the same archive twice.
_PEEK_CACHE: dict = {}
_NO_7Z = object()
_7Z_TIMEOUT = 20


def _peek_with_7zip(path):
    """Entry names, None if unreadable, or _NO_7Z if 7-Zip isn't installed."""
    import shutil as _shutil
    binary = _shutil.which("7z") or _shutil.which("7zz") or _shutil.which("7za")
    if not binary:
        return _NO_7Z
    try:
        r = subprocess.run([binary, "l", "-slt", "-y", str(path)],
                           capture_output=True, text=True, timeout=_7Z_TIMEOUT,
                           stdin=subprocess.DEVNULL)
    except Exception as e:
        log.debug("7z listing error for %s: %s", path, e)
        return None
    if r.returncode not in (0, 1):
        log.debug("7z listing failed for %s (rc=%d): %s", path, r.returncode, r.stderr[:200])
        return None
    names = re.findall(r"^Path = (.+)$", r.stdout, re.MULTILINE)
    if names and names[0] in (str(path), Path(path).name):
        names = names[1:]          # the first "Path =" is the archive itself
    return names or None


def _make_cached_peek(legacy, legacy_first=False):
    def peek(path):
        try:
            stat = Path(path).stat()
            key = (str(path), stat.st_size, stat.st_mtime_ns)
        except OSError:
            key = None
        if key in _PEEK_CACHE:
            return _PEEK_CACHE[key]
        names = legacy(path) if legacy_first else None
        if not names:
            found = _peek_with_7zip(path)
            if found is _NO_7Z:                     # 7-Zip not installed
                names = names if legacy_first else legacy(path)
            else:
                names = found
        if key is not None and names:
            _PEEK_CACHE[key] = names
        return names
    return peek


_peek_7z = _make_cached_peek(_peek_7z)
_peek_rar = _make_cached_peek(_peek_rar)
_peek_zip = _make_cached_peek(_peek_zip, legacy_first=True)    # stdlib zipfile is local and instant


def _prefer_non_addon(paths: list) -> list:
    """
    Filter out files whose name matches an update/DLC/crackfix keyword
    before a primary-archive selection picks among them — otherwise an
    update or crackfix archive can get chosen as "the base game" whenever
    it happens to sort alphabetically first (a confirmed real collision,
    not just a theoretical one). Falls back to the unfiltered list if
    filtering would leave nothing at all, matching real library cases
    where only a patch archive exists with no separately-named base file.
    """
    filtered = [p for p in paths if _addon_role(p.name) is None]
    return filtered if filtered else paths


def _primary_archive(folder, kinds=("rar", "7zip", "zip")):
    """Rank all formats together. A RAR patch must not hide a ZIP base game."""
    candidates = []
    for p in folder.iterdir():
        kind = _archive_file_type(p)
        if kind not in kinds or p.is_symlink() or not p.is_file():
            continue
        part = re.search(r"(?i)(?:\.part(\d+)\.rar|\.7z\.(\d+))$", p.name)
        number = int(part[1] or part[2]) if part else 1
        candidates.append((bool(_addon_role(p.name)), number != 1, -p.stat().st_size,
                           p.name.casefold(), p.name, p))
    return min(candidates)[-1] if candidates else None


def _find_primary_rar(folder):
    return _primary_archive(folder, ("rar",))


def _find_primary_7z(folder):
    return _primary_archive(folder, ("7zip",))


def _find_primary_zip(folder):
    return _primary_archive(folder, ("zip",))


def _safe_scandir(path):
    """scandir that skips virtual/broken paths (e.g. /dev/fd inside AppImage)."""
    try:
        path = Path(path).resolve(strict=False)
        if not path.exists() or not path.is_dir():
            return []
        return [
            e for e in os.scandir(path)
            if _path_is_real(Path(e.path))
        ]
    except (PermissionError, FileNotFoundError, OSError):
        return []


def _path_is_real(p: Path) -> bool:
    """Return False for virtual/proc/dev paths that can appear in AppImage mounts."""
    try:
        s = str(p.resolve(strict=False))
        if s.startswith("/dev/") or s.startswith("/proc/") or s.startswith("/sys/"):
            return False
        return p.exists()
    except OSError:
        return False


def get_folder_size(path):
    total = 0
    try:
        for e in _safe_scandir(path):
            try:
                if e.is_file(follow_symlinks=False):
                    total += e.stat().st_size
                elif e.is_dir(follow_symlinks=False):
                    total += get_folder_size(Path(e.path))
            except OSError:
                pass
    except Exception:
        pass
    return total


def format_size(size_bytes):
    if size_bytes < 1024:        return f"{size_bytes} B"
    elif size_bytes < 1024**2:   return f"{size_bytes/1024:.1f} KB"
    elif size_bytes < 1024**3:   return f"{size_bytes/1024**2:.1f} MB"
    else:                        return f"{size_bytes/1024**3:.2f} GB"


# ── Game folder detection ──────────────────────────────────────────────────────

# ── Emulated (console) categories ─────────────────────────────────────────────
# A console category never peeks inside archives, never mounts an .iso and
# never looks for .exe files: a game folder is one that holds a ROM / disc
# image of a type configured for that platform (Settings -> Emulation), an
# archive, or - for platforms whose games are folders (PS3, Wii U) - a launch
# file nested somewhere inside.

_ARCHIVE_EXTS = (".rar", ".7z", ".zip")
_NESTED_LAUNCH_FILES = {
    "ps3":  {"names": ("eboot.bin",), "exts": ()},
    "wiiu": {"names": (), "exts": (".rpx",)},
}
_NESTED_MAX_DEPTH = 4


def _is_rom_file(name: str, rom_exts) -> bool:
    n = name.lower()
    return any(n.endswith(x) for x in (rom_exts or ()))


def _nested_launch_file(folder_path: Path, platform: Optional[str]) -> Optional[Path]:
    """Shallowest EBOOT.BIN / .rpx (etc.) inside folder_path, or None."""
    spec = _NESTED_LAUNCH_FILES.get(platform or "")
    if not spec:
        return None
    from collections import deque
    queue = deque([(folder_path, 0)])
    while queue:
        current, depth = queue.popleft()
        entries = _safe_scandir(current)
        for e in entries:
            try:
                if e.is_file(follow_symlinks=False):
                    n = e.name.lower()
                    if n in spec["names"] or (spec["exts"] and n.endswith(spec["exts"])):
                        return Path(e.path)
            except OSError:
                continue
        if depth < _NESTED_MAX_DEPTH:
            for e in entries:
                try:
                    if e.is_dir(follow_symlinks=False):
                        queue.append((Path(e.path), depth + 1))
                except OSError:
                    continue
    return None


def _has_console_game_files(folder_path: Path, platform: str, rom_exts) -> bool:
    try:
        for e in _safe_scandir(folder_path):
            if not e.is_file(follow_symlinks=False):
                continue
            n = e.name.lower()
            if (_is_rom_file(n, rom_exts) or n.endswith(_ARCHIVE_EXTS)
                    or re.search(r"\.7z\.\d+$", n)):
                return True
    except OSError:
        pass
    return _nested_launch_file(folder_path, platform) is not None


def _has_game_files(folder_path: Path, platform: Optional[str] = None,
                    rom_exts=None) -> bool:
    """True if this folder directly contains archives, ISOs, or game EXEs.
    For a console platform: ROMs of the configured types, archives, or a
    nested launch file instead (see above)."""
    if platform and not platforms.is_pc(platform):
        return _has_console_game_files(folder_path, platform, rom_exts)
    try:
        for e in _safe_scandir(folder_path):
            if not e.is_file(follow_symlinks=False):
                continue
            n = e.name.lower()
            if (n.endswith(".rar") or n.endswith(".7z") or n.endswith(".zip")
                    or n.endswith(".iso") or n.endswith(".exe")
                    or re.search(r"\.7z\.\d+$", n)):
                return True
    except OSError:
        pass
    return False


def _classify_emulated_folder(folder_path: Path, platform: str, rom_exts) -> dict:
    """Console game folder: install_tag is always "emulator". Nothing is peeked
    or mounted, so it can never be flagged corrupted."""
    info = {"file_type": "loose", "install_tag": "emulator",
            "archive_name": None, "size_bytes": 0, "corrupted": False}
    if not _path_is_real(folder_path):
        return info
    try:
        has_rom = any(
            e.is_file(follow_symlinks=False) and _is_rom_file(e.name, rom_exts)
            for e in _safe_scandir(folder_path))
        if not has_rom and _nested_launch_file(folder_path, platform) is None:
            arc = _primary_archive(folder_path)
            if arc:
                info["file_type"] = _archive_file_type(arc)
                info["archive_name"] = arc.name
        info["size_bytes"] = get_folder_size(folder_path)
    except Exception as e:
        log.debug("_classify_emulated_folder error %s: %s", folder_path, e)
    return info


def classify_folder(folder_path: Path, platform: Optional[str] = None,
                    rom_exts=None) -> dict:
    """Classify a game folder → file_type, install_tag, archive_name, size_bytes.
    A console platform takes the emulator path instead (no archive peeking)."""
    if platform and not platforms.is_pc(platform):
        return _classify_emulated_folder(folder_path, platform, rom_exts or [])
    if not _path_is_real(folder_path):
        return {"file_type": "loose", "install_tag": "portable",
                "archive_name": None, "size_bytes": 0}

    try:
        primary = _primary_archive(folder_path)
        if primary:
            kind = _archive_file_type(primary)
            names = {"rar": _peek_rar, "7zip": _peek_7z, "zip": _peek_zip}[kind](primary)
            return {"file_type": kind, "install_tag": _classify_file_list(names or []),
                    "archive_name": primary.name, "size_bytes": get_folder_size(folder_path),
                    "corrupted": names is None}

        # Loose files — nothing to peek, so never "corrupted" by this definition
        names = [e.name for e in _safe_scandir(folder_path) if e.is_file()]
        return {"file_type": "loose",
                "install_tag": _classify_file_list(names),
                "archive_name": None,
                "size_bytes": get_folder_size(folder_path),
                "corrupted": False}
    except Exception as e:
        log.warning("Could not classify %s: %s", folder_path, e)
        raise


# ── Update & DLC Install Support — addon scanning ────────────────────────────────

def _peek_archive_exes(path: Path) -> list:
    """Return .exe entry names found inside an archive, without extracting."""
    suffix = ".7z" if _archive_file_type(path) == "7zip" else path.suffix.lower()
    names = None
    if suffix == ".rar":
        names = _peek_rar(path)
    elif suffix == ".7z":
        names = _peek_7z(path)
    elif suffix == ".zip":
        names = _peek_zip(path)
    if not names:
        return []
    return [Path(n).name for n in names if n.lower().endswith(".exe")]


def _archive_file_type(path: Path) -> str:
    if re.search(r"(?i)\.7z\.\d+$", path.name):
        return "7zip"
    return {".rar": "rar", ".7z": "7zip", ".zip": "zip"}.get(path.suffix.lower(), "loose")


def _scan_one_addon_item(game_id: int, addon_type: str, item_path: Path,
                         archive_path: Optional[Path], folder_name_for_version: Optional[str],
                         console: bool = False, collect=None):
    """
    Peek an addon's archive (if any) for exe names, resolve 'dlc' into
    'installable_dlc' or 'bonus' based on whether an exe was found, detect
    its version, and upsert the game_addons row. Console DLC (a 3DS .cia,
    a Switch .nsp, ...) never has an exe, so on consoles 'dlc' is always
    installable.
    """
    exe_names: list = []
    file_type = None
    size_bytes = 0
    archive_name = None

    if archive_path is not None:
        exe_names = [] if console else _peek_archive_exes(archive_path)
        file_type = _archive_file_type(archive_path)
        archive_name = archive_path.name
        try:
            size_bytes = archive_path.stat().st_size
        except OSError:
            size_bytes = 0
    elif item_path.is_dir():
        # Loose exe(s) directly in the addon folder, no archive at all
        try:
            exe_names = [e.name for e in item_path.iterdir()
                        if e.is_file() and e.name.lower().endswith(".exe")]
        except OSError:
            pass
        file_type = "loose"
        size_bytes = get_folder_size(item_path)

    if addon_type == "dlc":
        addon_type = "installable_dlc" if (exe_names or console) else "bonus"

    version = detect_addon_version(archive_name, exe_names, folder_name_for_version)

    if collect is not None:
        collect.append(dict(path=str(item_path), archive=archive_name, kind=file_type,
                            size=size_bytes, role=addon_type, version=version))
        return
    try:
        db.upsert_addon(
            game_id=game_id,
            addon_type=addon_type,
            nas_path=str(item_path),
            archive_name=archive_name,
            file_type=file_type,
            size_bytes=size_bytes,
            detected_version_dotted=version["dotted"],
            detected_version_plain=version["plain"],
            detected_version_date=version["date"],
        )
        log.info("Addon found: [%s] %s (version: %s)",
                 addon_type, item_path.name,
                 version["dotted"] or version["plain"] or version["date"] or "unknown")
    except Exception as e:
        log.error("Error registering addon %s: %s", item_path, e)


def _scan_addons_for_game(game_folder: Path, game_id: int,
                          base_archive_name: Optional[str], console: bool = False, collect=None):
    """
    Scan a game's own folder for update/installable-DLC/bonus/crackfix
    content — both loose sibling archives sitting next to the base archive
    (confirmed common in real library data) AND dedicated subfolders (the
    older, also-still-real convention). Anything genuinely irrelevant
    (manuals, redists, nfo, etc.) is still fully ignored, same as before.

    Called once per game, right after the base game itself is registered.
    Prunes any previously-registered addon whose backing file/folder is no
    longer present on this scan pass.
    """
    def add(*args):
        _scan_one_addon_item(*args, collect=collect)

    scan_started_at = _utcnow().isoformat(sep=" ", timespec="seconds")
    exclude_files = _base_archive_group(game_folder, base_archive_name)

    try:
        entries = list(_safe_scandir(game_folder))
    except Exception:
        entries = []

    for e in entries:
        name = e.name
        path = Path(e.path)

        if e.is_file(follow_symlinks=False):
            if name in exclude_files:
                continue
            if _archive_file_type(path) == "loose":
                continue
            if re.search(r"(?i)\.7z\.\d+$", name) and not re.search(r"\.0*1$", name):
                continue
            if re.search(r"(?i)\.part\d+\.rar$", name) and not re.search(r"(?i)\.part0*1\.rar$", name):
                continue
            role = _addon_role(name)
            if role in (None, "skip"):
                continue
            add(game_id, role, path, path, None, console)

        elif e.is_dir(follow_symlinks=False):
            role = _addon_role(name)
            if role in (None, "skip"):
                continue
            if console:
                # Console DLC often comes as several packs: every archive in
                # the folder (DLC/, UPD/, …) is an add-on of its own. A folder
                # of loose files (.cia, .nsp, …) is one add-on, copied whole.
                units = _console_archive_units(path)
                for _n, first, _ft, _sz in units:
                    add(game_id, role, first, first, None, console)
                if not units:
                    add(game_id, role, path, None, name, console)
                continue
            # This subfolder IS the addon — find its primary archive inside
            # (reusing the same primary-archive-selection logic as the base
            # game itself), or fall back to loose exe(s) directly inside it.
            archive_path = _primary_archive(path)
            add(game_id, role, path, archive_path, name, console)

    if collect is not None:
        return
    db.prune_stale_addons(game_id, scan_started_at)

    # The base game's own NAS version is recorded in _register_game_full()
    # (record_nas_version) for every platform, not only PC games with addons.


# ── Recursive game finder (up to 3 levels inside a category) ──────────────────

# ── Skip games that haven't changed ───────────────────────────────────────────
# A game folder's fingerprint is a hash of the names, sizes and modified times
# of everything in it, plus the classification rules and platform settings.
# Manual full rescans explicitly bypass both the local and shared cache.
SCAN_FP_VERSION = "5"
_FP = {"old": {}, "new": {}, "full": True, "skipped": 0}


def _fp_begin():
    full = db.get_setting("scan_force_full", "false") == "true"
    old = {}
    try:
        with db.get_connection() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS scan_fingerprints "
                         "(nas_path TEXT PRIMARY KEY, sig TEXT NOT NULL)")
            if not full:
                old = {r[0]: r[1] for r in
                       conn.execute("SELECT nas_path, sig FROM scan_fingerprints")}
    except Exception as e:
        log.warning("[SCAN] fingerprints unavailable, doing a full scan: %s", e)
        full = True
    _FP.update(old=old, new={}, full=full, skipped=0)
    _PEEK_CACHE.clear()
    _pool_shutdown()
    log.info("[SCAN] %s scan (%d fingerprints loaded), up to %d workers",
             "full" if full else "incremental", len(old), _scan_workers())


def _fp_end(partial=False):
    try:
        with db.get_connection() as conn:
            if not partial:
                conn.execute("DELETE FROM scan_fingerprints")
            conn.executemany("INSERT OR REPLACE INTO scan_fingerprints (nas_path, sig) VALUES (?, ?)",
                             list(_FP["new"].items()))
        if _FP["full"]:
            db.set_setting("scan_last_full", datetime.datetime.now().isoformat())
            db.set_setting("scan_force_full", "false")
        log.info("[SCAN] %d unchanged games skipped, %d fingerprints saved",
                 _FP["skipped"], len(_FP["new"]))
    except Exception as e:
        log.warning("[SCAN] could not save fingerprints: %s", e)
    _pool_shutdown()
    _PEEK_CACHE.clear()


def _fp_signature(folder_path: Path, counters: dict, depth=None) -> str:
    """Mount-independent tree signature. Never trust an incomplete listing."""
    import hashlib
    h = hashlib.sha256()
    h.update(repr((SCAN_FP_VERSION, counters.get("platform"),
                   sorted(counters.get("rom_exts") or []))).encode())

    def walk(p):
        with os.scandir(p) as it:
            entries = sorted(it, key=lambda e: e.name)
        for e in entries:
            st = e.stat(follow_symlinks=False)
            directory = e.is_dir(follow_symlinks=False)
            h.update(os.fsencode(e.name) + b"\0")
            if directory:
                h.update(b"{")
                walk(e.path)
                h.update(b"}")
            else:
                h.update(f"{e.is_symlink()}:{st.st_size}:{st.st_mtime_ns};".encode())

    try:
        walk(folder_path)
        return h.hexdigest()
    except (OSError, RecursionError):
        return ""


# ── Parallel scanning ─────────────────────────────────────────────────────────
# Game folders directly inside a category are scanned by a small thread pool: the work is
# almost all waiting (NAS listings, archive peeks), so threads overlap it. Each job gets its
# own counters (merged afterwards); the database layer opens a fresh connection per call.
import threading as _threading
from concurrent.futures import ThreadPoolExecutor as _TPE

_CTR_LOCK = _threading.Lock()
_TL = _threading.local()
_POOL = {"pool": None, "workers": 0}
_ACCUMULATORS = ("new", "updated", "errors", "new_game_ids", "corrupted_games")


def _scan_workers() -> int:
    try:
        n = int((db.get_setting("scan_workers", "8") or "8").strip())
    except (ValueError, TypeError):
        n = 8
    return max(1, min(16, n))


def _scan_pool():
    """The shared pool, or None when running one at a time (or inside a worker)."""
    if getattr(_TL, "busy", False):
        return None
    if _POOL["pool"] is None:
        n = _scan_workers()
        if n <= 1:
            return None
        _POOL["pool"] = _TPE(max_workers=n, thread_name_prefix="vp-scan")
        _POOL["workers"] = n
    return _POOL["pool"]


def _pool_shutdown():
    p, _POOL["pool"] = _POOL["pool"], None
    if p is not None:
        p.shutdown(wait=True)


def _entry_job(path, category, depth, new_set, existing, counters):
    """One game folder (or IP-group folder) with its own counters. Returns them."""
    _TL.busy = True
    local = {k: v for k, v in counters.items() if k not in _ACCUMULATORS}
    local.update(new=0, updated=0, errors=[])
    try:
        if _has_game_files(path, local.get("platform"), local.get("rom_exts")):
            _register_console_folder(path, category, new_set, existing, local)
        elif depth > 0:
            _find_games_in(path, category, depth - 1, new_set, existing, local)
    except Exception as e:
        log.error("Error scanning %s: %s", path, e)
        local["errors"].append(f"{path.name}: {e}")
    finally:
        _TL.busy = False
    return local


def _merge_counters(dst: dict, src: dict) -> None:
    dst["new"] += src["new"]
    dst["updated"] += src["updated"]
    dst["errors"].extend(src["errors"])
    for k in ("new_game_ids", "corrupted_games"):
        if src.get(k):
            dst.setdefault(k, []).extend(src[k])


def _find_games_in(folder_path: Path, category: str, depth: int,
                   new_set: set, existing: set, counters: dict):
    """
    Recursively find game folders inside folder_path (up to depth levels).
    If a folder directly contains game files → register it as a game.
    Otherwise recurse one level deeper (if depth > 0).
    Skip folders matching SKIP_FOLDER_RE.
    """
    try:
        entries = sorted(
            [e for e in _safe_scandir(folder_path) if e.name != ".vaultplay-library-v1"
             and e.is_dir(follow_symlinks=False) and not _excluded(e.path, counters)],
            key=lambda e: e.name.lower()
        )
    except Exception:
        return

    # Console categories: ROM / disc-image files directly in this folder are
    # games too (not just subfolders).
    _loose_found = False
    if counters.get("rom_exts") and platforms.is_console(counters.get("platform")):
        try:
            _files = sorted(
                (e for e in _safe_scandir(folder_path)
                 if e.is_file(follow_symlinks=False)),
                key=lambda e: e.name.lower())
        except Exception:
            _files = []
        for _f in _files:
            if _is_rom_file(_f.name, counters["rom_exts"]):
                _register_rom_file(Path(_f.path), category, new_set, existing, counters)
                _loose_found = True

    _arch_found = False
    if platforms.is_console(counters.get("platform")):
        for _name, _first, _ftype, _size in _console_archive_units(folder_path):
            _register_archive_file(_name, _first, _ftype, _size, category,
                                   new_set, existing, counters)
            _arch_found = True

    found_any = _loose_found or _arch_found
    _par_jobs = []
    _par_pool = _scan_pool() if depth > 0 and not counters.get("preview") else None
    for entry in entries:
        name = entry.name
        path = Path(entry.path)

        if SKIP_FOLDER_RE.match(name):
            log.debug("Skipping: %s", path)
            continue

        if _par_pool is not None:
            _par_jobs.append(_par_pool.submit(_entry_job, path, category, depth,
                                              new_set, existing, counters))
            found_any = True
            continue

        if _has_game_files(path, counters.get("platform"), counters.get("rom_exts")):
            _register_console_folder(path, category, new_set, existing, counters)
            found_any = True
        elif depth > 0:
            # Recurse deeper (e.g. /Baldur's Gate/BG3/)
            _find_games_in(path, category, depth - 1, new_set, existing, counters)
            found_any = True

    for _f in _par_jobs:
        try:
            _merge_counters(counters, _f.result())
        except Exception as e:
            log.error("Scan worker failed: %s", e)
            counters["errors"].append(str(e))

    # If nothing game-like found at any depth, register the folder itself
    # (handles loose-file games with no recognised extensions)
    if not found_any and depth == 0:
        if not SKIP_FOLDER_RE.match(folder_path.name):
            _register_game(folder_path, category, new_set, existing, counters)


# ── Console archives: one archive file = one game ────────────────────────────
# A console games folder often holds many games as separate archives
# (GBA/Pokemon Emerald.zip, 3ds/Pokemon/Pokemon X.rar, ...). PC games are one
# folder per game; console ones are not, so each archive is its own game.
_ARCHIVE_PART_RE = re.compile(r"^(.*?)[.\-_ ]?part0*(\d+)\.rar$", re.IGNORECASE)
_ARCHIVE_7Z_VOL_RE = re.compile(r"^(.*)\.7z\.(\d+)$", re.IGNORECASE)


def _archive_unit(name: str):
    """(game name, is first volume, file type) for an archive file name, or None."""
    low = name.lower()
    m = _ARCHIVE_PART_RE.match(name)
    if m:
        return m.group(1), int(m.group(2)) == 1, "rar"
    m = _ARCHIVE_7Z_VOL_RE.match(name)
    if m:
        return m.group(1), int(m.group(2)) == 1, "7zip"
    for ext, ftype in ((".rar", "rar"), (".7z", "7zip"), (".zip", "zip")):
        if low.endswith(ext):
            return name[:-len(ext)], True, ftype
    return None


def _console_archive_units(folder_path: Path) -> list:
    """[(game name, first-volume Path, file type, total size)] - multi-part
    archives count once."""
    groups = {}
    try:
        for e in _safe_scandir(folder_path):
            if not e.is_file(follow_symlinks=False):
                continue
            unit = _archive_unit(e.name)
            if not unit:
                continue
            stem, first, ftype = unit
            g = groups.setdefault(stem, {"first": None, "type": ftype, "size": 0, "any": None})
            try:
                g["size"] += e.stat().st_size
            except OSError:
                pass
            g["any"] = g["any"] or Path(e.path)
            if first:
                g["first"] = Path(e.path)
    except OSError:
        return []
    out = []
    for stem in sorted(groups, key=str.lower):
        g = groups[stem]
        out.append((stem, g["first"] or g["any"], g["type"], g["size"]))
    return out


def _excluded(path, counters):
    import fnmatch
    path = Path(path)
    excluded = (any(fnmatch.fnmatchcase(path.name.casefold(), pattern)
                    for pattern in counters.get("exclude", ())) or
                (path.is_dir() and ((path / ".vaultplayignore").exists() or
                                    (path / ".gamevaultignore").exists())))
    if excluded:
        counters.setdefault("skipped", set()).add(str(path))
    return excluded


def _skip_registration(counters, key, path):
    if (key in counters.get("ignored", ()) or
            (counters.get("selected") is not None and key not in counters["selected"])):
        counters.setdefault("skipped", set()).add(str(path))
        return True
    if counters.get("preview"):
        try:
            files = [path] if path.is_file() else [p for p in path.iterdir() if not p.is_symlink() and p.is_file()]
            largest = max(files, key=lambda f: f.stat().st_size, default=None)
            counters.setdefault("details", {})[key] = (largest.name if largest else "",
                                                       sum(f.stat().st_size for f in files))
        except OSError:
            pass
    return False


def _register_archive_file(name: str, path: Path, ftype: str, size: int,
                           category: str, new_set: set, existing: set, counters: dict):
    """An archive holding one console game. nas_path points at the archive.
    Returns the game id, or None on error."""
    game_id = None
    if (category or "", name) in counters.get("removed", ()):
        return
    if _skip_registration(counters, (category or "", name), path):
        return
    if counters.get("preview"):
        new_set.add((category or "", name))
        return
    try:
        game_id = db.upsert_game(
            folder_name  = name,
            nas_path     = str(path),
            display_name = folder_display_name(name),
            file_type    = ftype,
            archive_name = path.name,
            size_bytes   = size,
            install_tag  = "emulator",
            category     = category,
        )
        new_set.add((category or "", name))
        record_nas_version(game_id, path.name, path.name, None)
        if (category or "", name) in existing:
            counters["updated"] += 1
        else:
            counters["new"] += 1
            counters.setdefault("new_game_ids", []).append(game_id)
            log.info("New game (archive): %s in %s", name, category)
    except Exception as e:
        log.error("Error registering %s: %s", path, e)
        counters["errors"].append(f"{name}: {e}")
    return game_id


_ADDON_WORDS_RE = re.compile(
    r"\b(dlc|update|updates|patch|patches|bonus|season.?pass|content.?pack)\b",
    re.IGNORECASE)


def _attach_console_addons(addon_units: list, games: list) -> list:
    """Attach DLC / update archives in a folder of console games to the game
    whose name each one best matches ("X - DLC (USA)" → "X (USA)").
    games: [(name, game_id)]. Returns the addon units no game matched."""
    from catalog import gamematch
    scan_started_at = _utcnow().isoformat(sep=" ", timespec="seconds")
    touched, unmatched = set(), []
    for name, first, ftype, size in addon_units:
        base = folder_display_name(_ADDON_WORDS_RE.sub(" ", name))
        best = max(((gamematch.title_match_score(base, folder_display_name(g)), gid)
                    for g, gid in games if gid), default=(0.0, None))
        if best[1] is None or best[0] < 0.5:
            unmatched.append((name, first, ftype, size))
            continue
        role = _addon_role(name)
        _scan_one_addon_item(best[1], role, first, first, None, console=True)
        touched.add(best[1])
    for gid in touched:
        db.prune_stale_addons(gid, scan_started_at)
    return unmatched


def _register_console_folder(path: Path, category: str,
                             new_set: set, existing: set, counters: dict):
    """A folder that directly holds game files. One game archive (or none) =
    the folder is the game, as before. Several game archives = a folder of
    games (an IP folder like 3ds/Pokemon/): each archive is its own game.
    DLC / update archives ("… - DLC (USA).7z") never count as games here:
    beside one game they're its add-ons (scanned with the folder game), and
    in a folder of games each is attached to the game it names."""
    if platforms.is_console(counters.get("platform")):
        units = _console_archive_units(path)
        addon_units = [u for u in units if _addon_role(u[0]) in ("dlc", "update")]
        game_units = [u for u in units if u not in addon_units]
        if len(game_units) >= 2:
            registered = []
            for name, first, ftype, size in game_units:
                gid = _register_archive_file(name, first, ftype, size, category,
                                             new_set, existing, counters)
                registered.append((name, gid))
            if counters.get("preview"):
                return
            for name, first, ftype, size in _attach_console_addons(addon_units, registered):
                # DLC that matches no game here: keep it visible as before
                _register_archive_file(name, first, ftype, size, category,
                                       new_set, existing, counters)
            for e in sorted(_safe_scandir(path), key=lambda e: e.name.lower()):
                if (e.is_file(follow_symlinks=False)
                        and _is_rom_file(e.name, counters.get("rom_exts"))):
                    _register_rom_file(Path(e.path), category, new_set, existing, counters)
            return
    _register_game(path, category, new_set, existing, counters)


def _register_rom_file(file_path: Path, category: str,
                       new_set: set, existing: set, counters: dict):
    """A ROM / disc image sitting loose in a console games folder is a game on
    its own (Switch .xci / .nsp / .nsz files in Switch/titles, for example).
    The game's name is the file name without its extension and nas_path points
    at the file itself. Install copies just that file."""
    name = file_path.stem
    if (category or "", name) in counters.get("removed", ()):
        return
    if _skip_registration(counters, (category or "", name), file_path):
        return
    if counters.get("preview"):
        new_set.add((category or "", name))
        return
    try:
        size = file_path.stat().st_size
    except OSError:
        size = 0
    try:
        game_id = db.upsert_game(
            folder_name  = name,
            nas_path     = str(file_path),
            display_name = folder_display_name(name),
            file_type    = "loose",
            archive_name = None,
            size_bytes   = size,
            install_tag  = "emulator",
            category     = category,
        )
        new_set.add((category or "", name))
        record_nas_version(game_id, file_path.name, file_path.name, None)
        if (category or "", name) in existing:
            counters["updated"] += 1
        else:
            counters["new"] += 1
            counters.setdefault("new_game_ids", []).append(game_id)
            log.info("New game (single file): %s in %s", name, category)
    except Exception as e:
        log.error("Error registering %s: %s", file_path, e)
        counters["errors"].append(f"{name}: {e}")


def _register_game(folder_path: Path, category: str,
                   new_set: set, existing: set, counters: dict):
    """Register a game folder - or, if nothing in it changed since the last
    scan, just mark it as seen."""
    name = folder_path.name
    gkey = (category or "", name)
    if gkey in counters.get("removed", ()):
        return
    if _skip_registration(counters, (category or "", name), folder_path):
        return
    if counters.get("preview"):
        new_set.add(gkey)
        return
    sig = _fp_signature(folder_path, counters)
    if not sig:
        counters["errors"].append(f"{name}: incomplete directory listing")
        return
    key = str(folder_path)
    if (sig and not _FP["full"] and gkey in existing and _FP["old"].get(key) == sig):
        new_set.add(gkey)
        counters["updated"] += 1
        with _CTR_LOCK:
            _FP["skipped"] += 1
        _FP["new"][key] = sig
        return
    errors_before = len(counters["errors"])
    reusable = _register_game_full(folder_path, category, new_set, existing, counters, sig)
    if reusable and sig and len(counters["errors"]) == errors_before:
        _FP["new"][key] = sig


def _register_game_full(folder_path: Path, category: str,
                        new_set: set, existing: set, counters: dict, sig=""):
    folder_name  = folder_path.name
    display_name = folder_display_name(folder_name)
    try:
        from library import scan_records
        facts = scan_records.describe(folder_path, category, counters, sig, _FP["full"])
        info = facts["info"]
        game_id = db.upsert_game(
            folder_name  = folder_name,
            nas_path     = str(folder_path),
            display_name = display_name,
            file_type    = info["file_type"],
            archive_name = info["archive_name"],
            size_bytes   = info["size_bytes"],
            install_tag  = info["install_tag"],
            category     = category,
        )
        new_set.add((category or "", folder_name))
        if (category or "", folder_name) in existing:
            counters["updated"] += 1
        else:
            counters["new"] += 1
            # Track the game_id so the caller can pass newly-discovered games
            # to the version auto-track worker after the scan completes.
            # Blacklisted games are never registered (scanner skips those
            # categories entirely), so no blacklist filter needed here.
            counters.setdefault("new_game_ids", []).append(game_id)
            log.info("New game: %s [%s] in %s",
                     display_name, info["install_tag"], category)

        # Notifications — corrupted_archive: an archive is present but every
        # peek method failed on it (see classify_folder() above). Collected
        # here regardless of new-vs-updated so a corrupted archive is
        # flagged on every scan pass that still finds it broken, not just
        # the first. db.add_notification()'s own dedup (skip if an unread
        # corrupted_archive notification already exists for this game)
        # keeps a rescan from spamming duplicates while it stays unread.
        if info.get("corrupted"):
            counters.setdefault("corrupted_games", []).append({
                "game_id":     game_id,
                "folder_name": folder_name,
                "nas_path":    str(folder_path),
            })

        scan_records.apply(game_id, folder_path, facts, sig, counters.get("platform"))
        return not info.get("corrupted")
    except Exception as e:
        log.error("Error registering %s: %s", folder_path, e)
        counters["errors"].append(f"{folder_name}: {e}")


def reclassify_category(folder_name: str, should_stop=None) -> int:
    """
    Re-classify every game already in a category using the category's CURRENT
    platform - called when the user changes a category's platform in Settings,
    so existing games get the right install_tag immediately instead of waiting
    for the next scan. Only file_type / archive_name / size / install_tag are
    rewritten; metadata, installs, addons and user state are untouched.
    should_stop: optional callable returning True to bail out early.
    Returns how many games were updated.
    """
    plat = db.get_category_platform(folder_name)
    rom_exts = db.get_rom_extensions(plat) if platforms.is_console(plat) else []
    updated = 0
    for g in db.get_games_in_category(folder_name):
        if should_stop is not None and should_stop():
            break
        path = Path(g["nas_path"])
        if not path.is_dir():
            continue
        from storage import network_cache
        from library import scan_records
        context = dict(platform=plat, rom_exts=rom_exts, network=network_cache.configured())
        info = scan_records.describe(path, folder_name, context, _fp_signature(path, context), False)["info"]
        db.update_game_classification(
            g["id"], info["file_type"], info["archive_name"],
            info["size_bytes"], info["install_tag"])
        updated += 1
    return updated


# ── Public scan API ────────────────────────────────────────────────────────────

def scan_nas(nas_path: str, progress_callback=None, target=None, *, preview=False, selected=None) -> dict:
    """
    Walk nas_path. Each immediate subfolder = a category.
    Games found recursively up to 3 levels deep inside each category.
    Blacklisted categories skipped entirely.
    """
    _scan_t0 = time.monotonic()
    log.info("[SCAN] Starting scan of: %s", nas_path)
    if not preview:
        _fp_begin()
    if not nas_path or nas_path.strip() in ("", "/"):
        log.warning("scan_nas called with empty or root path — refusing to scan")
        return {"total": 0, "new": 0, "updated": 0,
                "errors": ["NAS path is not configured or is set to root (/)."],
                "categories": []}

    root = Path(nas_path)
    if not root.exists() or not root.is_dir():
        return {"total": 0, "new": 0, "updated": 0,
                "errors": [f"Path not found: {nas_path}"], "categories": []}

    try:
        cat_dirs = sorted(
            [e for e in os.scandir(root) if e.name != ".vaultplay-library-v1" and e.is_dir(follow_symlinks=False)
             and _path_is_real(Path(e.path))],
            key=lambda e: e.name.lower()
        )
    except Exception as e:
        return {"total": 0, "new": 0, "updated": 0,
                "errors": [str(e)], "categories": []}

    # Additional game directories are categories with an explicit absolute path.
    # A category name gives every PC the same identity even with different mounts.
    from library import games_roots
    folders = {e.name: Path(e.path) for e in cat_dirs}
    for entry in games_roots.list_categories():
        name = entry["folder_name"]
        if (Path(entry["games_path"]).is_absolute() and Path(name).name == name
                and name not in ("", ".", "..")):
            folders.setdefault(name, root / name)
    if target:
        chosen = Path(target).resolve()
        if not chosen.is_dir() or chosen in (root.resolve(), Path("/")):
            raise ValueError("Select a category or game directory.")
        candidates = {}
        for name, folder in folders.items():
            base, _ = games_roots.resolve_root(folder, name, db.get_category_platform(name))
            if base and base.resolve() != Path("/") and (
                    chosen.is_relative_to(base.resolve()) or chosen == folder.resolve()):
                candidates[name] = folder
        if len(candidates) != 1:
            raise ValueError("Select a folder belonging to exactly one configured category.")
        folders = candidates
    blacklisted = db.get_blacklisted_categories()
    # A game is identified by (platform folder, folder name): the same title
    # in two platform folders is two games.
    existing    = {(g["category"] or "", g["folder_name"]) for g in db.get_all_games()}
    with db.get_connection() as conn:
        removed = {(r[0] or "", r[1]) for r in conn.execute(
            "SELECT category,folder_name FROM games WHERE removed_at IS NOT NULL")}
    import json
    from storage import network_cache
    ignored = {tuple(x) for x in json.loads(db.get_setting("scan_ignored", "[]"))}
    depth = max(1, min(10, int(db.get_setting("scan_levels", "3"))))
    exclude = [p.strip().casefold() for p in db.get_setting("scan_exclude", "").split(",") if p.strip()]
    counters = {"exclude": exclude, "selected": selected, "ignored": ignored, "skipped": set(), "new": 0, "updated": 0, "errors": [], "network": network_cache.configured(),
                "removed": removed, "preview": preview}
    new_set     = set()
    cats_found  = []

    for i, (cat_name, cat_path) in enumerate(folders.items()):

        if cat_name in blacklisted:
            log.info("Skipping blacklisted category: %s", cat_name)
            # Still register in DB as blacklisted so it shows in settings UI
            # but don't overwrite blacklisted=1 flag
            if not preview and not target:
                db.upsert_category_safe(cat_name, sort_order=i)
            continue

        if progress_callback:
            progress_callback(i + 1, len(folders), cat_name)

        if not preview and (not target or not any(r["folder_name"] == cat_name for r in db.get_categories())):
            db.upsert_category(cat_name, sort_order=i)
        cats_found.append(cat_name)

        # Which platform is this category? Console categories are walked with
        # that platform's ROM file types instead of the PC archive/exe rules.
        plat = db.get_category_platform(cat_name)
        counters["platform"] = plat
        counters["rom_exts"] = (db.get_rom_extensions(plat)
                                if platforms.is_console(plat) else [])

        # Where this category's games actually live: its own folder, a
        # platform default (Switch -> "titles"), or the path set in
        # Settings -> Games Folders.
        _scan_root, _root_note = games_roots.resolve_root(cat_path, cat_name, plat)
        if _scan_root is None:
            counters["errors"].append(_root_note)
            log.warning("[SCAN] %s", _root_note)
            continue
        if _root_note:
            log.info("[SCAN] %s", _root_note)

        if _scan_root.resolve() == Path("/"):
            counters["errors"].append(f"{cat_name}: refusing to scan the filesystem root")
            continue
        if _excluded(_scan_root, counters):
            continue
        if target and _excluded(chosen, counters):
            continue
        if target and chosen not in (cat_path.resolve(), _scan_root.resolve()):
            if not chosen.is_relative_to(_scan_root.resolve()):
                raise ValueError("Select a folder under this category's games folder.")
            _scan_root = chosen
            if _has_game_files(chosen, plat, counters["rom_exts"]):
                _register_console_folder(chosen, cat_name, new_set, existing, counters)
                continue
        elif target:
            chosen = _scan_root.resolve()
        # Search up to 3 levels deep inside the category for game folders
        _find_games_in(_scan_root, cat_name, depth=depth-1,
                       new_set=new_set, existing=existing, counters=counters)

    if preview:
        return {"details": counters.get("details", {}), "new": sorted(new_set - existing), "existing": sorted(new_set & existing),
                "errors": counters["errors"]}
    # Console games already copied into their console's install folder count
    # as installed (so they show up under the Installed filter).
    try:
        from emulation import console_games
        _n = 0 if target else console_games.sync_installed()
        if _n:
            log.info("[SCAN] %d console game(s) already on this computer "
                     "marked installed", _n)
    except Exception as e:
        log.warning("[SCAN] console install sync failed: %s", e)

    _fp_end(partial=bool(target or counters["errors"]))
    total = counters["new"] + counters["updated"]
    db.set_setting("last_scan_result",
                   f"{total} games, {counters['new']} new, {counters['updated']} updated")
    db.set_setting("last_scan_time", datetime.datetime.now().isoformat())
    log.info("[SCAN] Complete: %d total, %d new, %d updated, %d errors in %.1f s",
             total, counters["new"], counters["updated"], len(counters["errors"]),
             time.monotonic() - _scan_t0)

    return {
        "total":        total,
        "new":          counters["new"],
        "updated":      counters["updated"],
        "errors":       counters["errors"],
        "categories":   cats_found,
        "target": str(chosen) if target else None,
        # List of game IDs for games first seen in this scan.
        # Used by VersionAutoTrackWorker to run the auto-track pass against
        # only the genuinely new games, not the whole library.
        # NOTE: blacklisted categories are already excluded here passively —
        # scanner.py never walks their folders, so no games from blacklisted
        # categories ever appear in this list. If scanner.py's blacklist
        # handling ever changes, revisit this assumption.
        "new_game_ids": counters.get("new_game_ids", []),
        # Every (category, folder_name) this scan registered or confirmed —
        # scan_reconcile uses it to retire tiles the scan no longer produces
        # though their file/folder still exists (e.g. a folder that used to
        # be one game and is now split, or the other way round).
        "seen": sorted(new_set),
        "skipped": sorted(counters["skipped"]),
        "selection": sorted(selected) if selected is not None else None,
        # Games found this scan whose primary archive exists but couldn't be
        # read by any peek method — see classify_folder()/_register_game()
        # above. Used by MainWindow to fire Notifications' corrupted_archive
        # entries after the scan completes.
        "corrupted_games": counters.get("corrupted_games", []),
    }
