"""
steamdb.py — Redistributable detection for VaultPlay

Detection strategy (in priority order):
  1. redists.py       — writable ~/.config/vaultplay/redists.json, populated by SteamCMD
  2. appinfo.vdf      — opportunistic: Steam client cache for owned/browsed games
  3. pc_requirements  — Steam appdetails API, catches DirectX version etc.
  4. Engine hints     — fallback from short_description/genres (last resort)
  5. Baseline         — only when nothing found at all

The 'filters' param is intentionally omitted from the appdetails API call —
using it causes Steam to silently return empty fields for name, pc_requirements
etc. while still returning HTTP 200.
"""


from install.redist_depots import depot_verbs
import logging
import re
from pathlib import Path
from typing import Optional

from catalog import steam_store
from storage import network_cache

log = logging.getLogger(__name__)

# ── Text-based redistributable patterns ──────────────────────────────────────
# Applied against pc_requirements HTML.
# Ordered most-specific to least-specific so year-specific patterns fire
# before the generic catch-alls.
REDIST_TEXT_PATTERNS = [
    # Visual C++ — year-specific first.
    # Handles all common formats:
    #   "Visual C++ 2013"
    #   "Visual C++ Redistributable 2013"
    #   "Visual C++ Redistributable for Visual Studio 2013"
    #   "vcredist 2013"
    (re.compile(r"(?:visual c\+\+|vc ?redist)(?:[\w\s]*?)2005", re.I), ["vcrun2005"]),
    (re.compile(r"(?:visual c\+\+|vc ?redist)(?:[\w\s]*?)2008", re.I), ["vcrun2008"]),
    (re.compile(r"(?:visual c\+\+|vc ?redist)(?:[\w\s]*?)2010", re.I), ["vcrun2010"]),
    (re.compile(r"(?:visual c\+\+|vc ?redist)(?:[\w\s]*?)2012", re.I), ["vcrun2012"]),
    (re.compile(r"(?:visual c\+\+|vc ?redist)(?:[\w\s]*?)2013", re.I), ["vcrun2013"]),
    (re.compile(r"(?:visual c\+\+|vc ?redist)(?:[\w\s]*?)2015", re.I), ["vcrun2015"]),
    (re.compile(r"(?:visual c\+\+|vc ?redist)(?:[\w\s]*?)2017", re.I), ["vcrun2017"]),
    (re.compile(r"(?:visual c\+\+|vc ?redist)(?:[\w\s]*?)2019", re.I), ["vcrun2019"]),
    (re.compile(r"(?:visual c\+\+|vc ?redist)(?:[\w\s]*?)2022", re.I), ["vcrun2022"]),
    # Generic VC++ with no year in the next ~40 chars — only fires when no
    # year-specific pattern matched, suppressed otherwise by caller logic
    (re.compile(r"(?:visual c\+\+|vc ?redist)(?![\w\s]{0,40}20\d\d)", re.I),
     ["vcrun2019", "vcrun2022"]),
    # Match only an adjacent runtime version. Other numbers may be GPU or OS versions.
    *[(re.compile(r"(?:\.net|dotnet)\s*(?:framework|runtime)?\s*v?" + version
                  + r"(?!\d)", re.I), [verb])
      for version, verb in (
          (r"3\.?5", "dotnet35"), (r"4\.?0", "dotnet40"),
          (r"4\.?5\.?2", "dotnet452"), (r"4\.?5(?!\.2)", "dotnet45"),
          (r"4\.?6", "dotnet46"), (r"4\.?7", "dotnet471"), (r"4\.?8", "dotnet48"),
          (r"6", "dotnet6"), (r"7", "dotnet7"), (r"8", "dotnet8"))],
    # DirectX — handles both "DirectX 11" and "DirectX: Version 11"
    (re.compile(r"directx[\s:]*(?:version\s*)?9|dx\s*9|d3d\s*9",    re.I), ["d3dx9"]),
    (re.compile(r"directx[\s:]*(?:version\s*)?10|dx\s*10|d3d\s*10", re.I), ["d3dx10", "d3dcompiler_47"]),
    (re.compile(r"directx[\s:]*(?:version\s*)?11|dx\s*11|d3d\s*11", re.I), ["d3dx11_43", "d3dcompiler_47"]),
    (re.compile(r"directx[\s:]*(?:version\s*)?12|dx\s*12|d3d\s*12", re.I), ["d3dcompiler_47"]),
    # Generic DirectX — only when no version info follows
    (re.compile(r"directx(?![\s:]*(?:version\s*)?\d)", re.I),
     ["d3dx9", "d3dx11_43", "d3dcompiler_47"]),
    (re.compile(r"d3dcompiler", re.I),               ["d3dcompiler_47"]),
    (re.compile(r"\bxna\b(?:\s+(?:framework|game studio))?\s*3\.1", re.I), ["xna31"]),
    (re.compile(r"\bxna\b(?:\s+(?:framework|game studio))?\s*4\.0", re.I), ["xna40"]),
    (re.compile(r"\bxact\b", re.I),                  ["xact"]),
    (re.compile(r"physx|nvidia physx", re.I),        ["physx"]),
    (re.compile(r"openal", re.I),                    ["openal"]),
    (re.compile(r"microsoft.*?runtime|msvcr", re.I), ["vcrun2019"]),
]

# ── Engine hints ──────────────────────────────────────────────────────────────
# Only used when all other passes find nothing — weakest signal.
ENGINE_HINTS = [
    (re.compile(r"unreal engine|unreal 4|unreal 5|ue4|ue5", re.I),
     ["vcrun2019", "vcrun2022", "d3dcompiler_47"]),
    (re.compile(r"unity\b|unity engine", re.I),
     ["vcrun2019", "vcrun2022"]),
    (re.compile(r"cryengine|cry engine", re.I),
     ["vcrun2019", "d3dx11_43", "d3dcompiler_47"]),
    (re.compile(r"source engine|source 2", re.I),
     ["vcrun2019", "d3dcompiler_47"]),
    (re.compile(r"gamemaker|game maker studio", re.I),
     ["vcrun2019"]),
    (re.compile(r"rpg maker|rpgmaker", re.I),
     ["vcrun2019", "d3dx9"]),
    (re.compile(r"godot engine", re.I),
     ["vcrun2019"]),
]

# ── Known Steam Common Redist depot IDs ───────────────────────────────────────
# Used for opportunistic appinfo.vdf parsing.
# Source: SteamDB depot page titles, confirmed via SteamCMD output.

# ── Baseline ──────────────────────────────────────────────────────────────────
# Only added when ALL detection passes find nothing at all.
# Not unconditionally appended — if we have real data, we trust it.
BASELINE_REDISTS = ["vcrun2019", "vcrun2022", "d3dcompiler_47"]


# ── Pass 0: redists.py (writable config file, populated by SteamCMD) ─────────

def _lookup_redists(steam_app_id: int) -> Optional[list]:
    """
    Look up redistributables via the redists module.
    Returns list of verbs (may be empty = confirmed no redists),
    or None if the app ID is not in the file at all.
    """
    try:
        from install import redists as redists_mod
        return redists_mod.lookup(steam_app_id)
    except Exception as e:
        log.debug("steamdb: redists lookup failed: %s", e)
        return None


# ── Pass 1: appinfo.vdf ───────────────────────────────────────────────────────

def _find_appinfo_path() -> Optional[Path]:
    candidates = [
        Path.home() / ".steam" / "steam" / "appcache" / "appinfo.vdf",
        Path.home() / ".steam" / "root" / "appcache" / "appinfo.vdf",
        Path.home() / ".local" / "share" / "Steam" / "appcache" / "appinfo.vdf",
    ]
    for p in candidates:
        if p.exists():
            return p
    return None


def _lookup_appinfo_vdf(steam_app_id: int) -> Optional[list]:
    """
    Opportunistically check appinfo.vdf for depot data.
    Returns list of verbs if found, None if not present or parse fails.
    Uses steam.utils.appcache.parse_appinfo with mapper=dict
    (required for vdf 4.0 compatibility).
    """
    appinfo_path = _find_appinfo_path()
    if not appinfo_path:
        return None

    try:
        from steam.utils.appcache import parse_appinfo
    except ImportError:
        return None

    try:
        with open(appinfo_path, "rb") as f:
            _, apps_iter = parse_appinfo(f, mapper=dict)
            for app in apps_iter:
                if app.get("appid") != steam_app_id:
                    continue
                # Found our app — extract depot data
                data = app.get("data", {})
                appinfo_section = data.get("appinfo", {})
                depots = appinfo_section.get("depots", {})
                if not depots:
                    return None
                return depot_verbs(depots) or None
    except Exception as e:
        log.debug("steamdb: appinfo.vdf parse failed: %s", e)
    return None


# ── Pass 2: Steam appdetails API ──────────────────────────────────────────────
# Fetched via steam_store.get_app_details() — the shared, cached, rate-limit-aware call.

def _strip_html(html: str) -> str:
    return re.sub(r"<[^>]+>", " ", html or "")


def _match_patterns(text: str, patterns: list) -> list:
    found = []
    for pattern, verbs in patterns:
        if pattern.search(text):
            for v in verbs:
                if v not in found:
                    found.append(v)
    return found


def _detect_from_requirements(details: dict) -> list:
    pc_req = details.get("pc_requirements", {})
    text = ""
    if isinstance(pc_req, dict):
        text = _strip_html(pc_req.get("minimum", "") + " " + pc_req.get("recommended", ""))
    elif isinstance(pc_req, str):
        text = _strip_html(pc_req)
    if not text.strip():
        return []
    return _match_patterns(text, REDIST_TEXT_PATTERNS)


def _detect_from_engine_hints(details: dict) -> list:
    short_desc = details.get("short_description", "") or ""
    genres = " ".join(g.get("description", "") for g in details.get("genres", []))
    return _match_patterns(short_desc + " " + genres, ENGINE_HINTS)


# ── Public API ────────────────────────────────────────────────────────────────

def detect_redists_for_game(steam_app_id: int, game_title: str = "") -> dict:
    from install import redists
    allowed = redists.DEPOT_VERBS.union(BASELINE_REDISTS,
        (v for _, verbs in REDIST_TEXT_PATTERNS + ENGINE_HINTS for v in verbs))
    try:
        with network_cache.slot("dependencies", int(steam_app_id)) as record:
            if record is None:
                return _detect_redists(steam_app_id, game_title)
            if record.fresh():
                cached = record.data.get("verbs")
                if isinstance(cached, list) and all(isinstance(v, str) and v in allowed for v in cached):
                    return dict(verbs=cached, source="Shared dependency recommendations")
            depots = redists._shared_depots(record)
            result = _detect_redists(steam_app_id, game_title, depots)
            if depots is not None:
                result["source"] = result["source"].replace("redists.json", "Shared Steam depots")
            if (not result["source"].startswith("baseline")
                    and all(isinstance(v, str) and v in allowed for v in result["verbs"])):
                data = {"verbs": result["verbs"]}
                if depots is not None:
                    data["depots"] = depots
                    data["depot_stamp"] = record.data.get("depot_stamp", record.stamp)
                record.write(data)
            return result
    except (OSError, ValueError):
        log.warning("Shared recommendations unavailable", exc_info=True)
        return dict(verbs=list(BASELINE_REDISTS), source="baseline (shared library unavailable)")


def _detect_redists(steam_app_id: int, game_title: str, depots=None) -> dict:
    """
    Detect redistributables for a game using all available sources.

    Returns:
        {
          "verbs":  list[str]  — final verb list to pre-check in the dialog,
          "source": str        — human-readable description of which pass fired,
        }
    """
    # ── Pass 0: redists.py (SteamCMD-generated data) ─────────────────────────
    json_result = depots if depots is not None else _lookup_redists(steam_app_id)
    if json_result is not None:
        # Entry exists — may be empty list (confirmed no redists) or populated
        if json_result:
            log.info("steamdb: app %d — redists.json hit: %s", steam_app_id, json_result)
            return {
                "verbs":  list(json_result),
                "source": "redists.json (SteamCMD)",
            }
        else:
            # Confirmed no common redist depots — skip all other passes,
            # fall through to baseline at the end
            log.info("steamdb: app %d — redists.json: confirmed no common redists",
                     steam_app_id)
            # Still run pc_requirements for DirectX detection since that's
            # separate from the Common Redist system
            details = steam_store.get_app_details(steam_app_id)
            if details:
                req_verbs = _detect_from_requirements(details)
                if req_verbs:
                    log.info("steamdb: app %d — requirements text adds: %s",
                             steam_app_id, req_verbs)
                    return {
                        "verbs":  req_verbs,
                        "source": "redists.json + requirements text",
                    }
            return {
                "verbs":  [],
                "source": "redists.json (no common redists declared)",
            }

    # App not in redists.json at all — fall through to API-based detection

    # ── Pass 1: appinfo.vdf (opportunistic) ───────────────────────────────────
    vdf_verbs = _lookup_appinfo_vdf(steam_app_id)
    if vdf_verbs:
        log.info("steamdb: app %d — appinfo.vdf hit: %s", steam_app_id, vdf_verbs)
        # Also run requirements text to catch DirectX version
        details = steam_store.get_app_details(steam_app_id)
        req_verbs = _detect_from_requirements(details) if details else []
        combined = list(vdf_verbs)
        for v in req_verbs:
            if v not in combined:
                combined.append(v)
        return {
            "verbs":  combined,
            "source": "appinfo.vdf" + (" + requirements text" if req_verbs else ""),
        }

    # ── Pass 2: pc_requirements text ─────────────────────────────────────────
    details = steam_store.get_app_details(steam_app_id)
    if not details:
        log.info("steamdb: app %d — no Steam API data, using baseline", steam_app_id)
        return {
            "verbs":  list(BASELINE_REDISTS),
            "source": "baseline (no Steam API data)",
        }

    name = details.get("name", game_title)
    req_verbs = _detect_from_requirements(details)
    if req_verbs:
        log.info("steamdb: app %d ('%s') — requirements text: %s",
                 steam_app_id, name, req_verbs)
        return {
            "verbs":  req_verbs,
            "source": "requirements text (" + name + ")",
        }

    # ── Pass 3: engine hints ──────────────────────────────────────────────────
    engine_verbs = _detect_from_engine_hints(details)
    if engine_verbs:
        log.info("steamdb: app %d ('%s') — engine hints: %s",
                 steam_app_id, name, engine_verbs)
        return {
            "verbs":  engine_verbs,
            "source": "engine detection (" + name + ")",
        }

    # ── Pass 4: baseline (last resort) ───────────────────────────────────────
    log.info("steamdb: app %d ('%s') — no signals found, using baseline",
             steam_app_id, name)
    return {
        "verbs":  list(BASELINE_REDISTS),
        "source": "baseline (no redist signals for '" + name + "')",
    }


def get_redists_for_install(steam_app_id: Optional[int],
                             game_title: str = "",
                             auto_detect: bool = True) -> dict:
    """
    Main entry point for the install dialog.
    Returns dict with 'auto' (pre-checked verbs) and 'source' (label) keys.

    steam_app_id must be the real Steam App ID (from metadata.steam_app_id),
    NOT the SteamGridDB sgdb_id — completely different ID namespaces.
    """
    if not auto_detect or not steam_app_id:
        return {
            "auto":   list(BASELINE_REDISTS),
            "source": "baseline (auto-detect disabled or no Steam ID)",
        }

    result = detect_redists_for_game(steam_app_id, game_title)
    return {
        "auto":   result["verbs"],
        "source": result["source"],
    }
