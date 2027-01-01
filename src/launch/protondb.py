"""
protondb.py — ProtonDB integration + installed Proton version detection for VaultPlay

Data source for version recommendations:
  Live ProtonDB reports endpoint — fetches per-game community report data directly
  from protondb.com. No GitHub dump, no tier heuristic.

  Flow per game:
    1. GET protondb.com/api/v1/reports/summaries/{app_id}.json
       → tier, total reports, score
    2. Reuse the stored reports ID or fetch data/counts.json once per batch.
    3. Compute internal_id = _compute_hash(app_id, reports, timestamp)
       → cached in DB as protondb_internal_id (old hashes stay valid)
    4. GET protondb.com/data/reports/all-devices/app/{internal_id}.json
       → full report array, walk protonVersion fields, plurality-vote winner
    5. Store tier, recommended version, per-version counts in DB

  Error handling:
    Preserve the last usable summary and recommendation independently on
    network failures. An app ID change invalidates both.

  Version normalization:
    Report strings like "Proton 9.0-4" are normalized to "9.0" before counting.
    The -4 suffix is a patch revision within the 9.0 series and is stripped.
    "GE-Proton10-27" → "GE-Proton 10" (minor/patch stripped, major kept for matching).
    This means match_to_installed() will find "GE-Proton 10.27" in your installed
    list when the report says "GE-Proton 10" or "GE-Proton10-27".

GE-Proton download:
  GE-Proton versions can be downloaded and installed directly in-app.
  Releases fetched from: github.com/GloriousEggroll/proton-ge-custom/releases
  Installed to: ~/.steam/root/compatibilitytools.d/ (or equivalent Steam root)

Official Proton versions:
  Installed via Steam using steam:// URLs. A static lookup table maps version
  strings to Steam app IDs. Unknown versions fall back to the Steam tools page.
"""


import os
import json
import re
import logging
import time
import requests
import requests.adapters
from pathlib import Path
from typing import Optional

import db
from storage import network_cache

log = logging.getLogger(__name__)

# ── HTTP session ──────────────────────────────────────────────────────────────

SESSION = requests.Session()
# ProtonDB requires a browser-like UA; requests is blocked with generic UA strings
SESSION.headers.update({
    "User-Agent":  "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0",
    "Referer":     "https://www.protondb.com/",
    "Accept":      "application/json, */*",
    "Accept-Language": "en-US,en;q=0.5",
})
_adapter = requests.adapters.HTTPAdapter(pool_connections=2, pool_maxsize=4, max_retries=1)
SESSION.mount("https://", _adapter)
SESSION.mount("http://", _adapter)

# ── API endpoints ─────────────────────────────────────────────────────────────

_BASE              = "https://www.protondb.com"
SUMMARY_URL        = _BASE + "/api/v1/reports/summaries/{app_id}.json"
REPORTS_URL        = _BASE + "/data/reports/all-devices/app/{internal_id}.json"
COUNTS_URL         = _BASE + "/data/counts.json"   # global file, not per-game

# GE-Proton GitHub releases API
GE_RELEASES_API    = "https://api.github.com/repos/GloriousEggroll/proton-ge-custom/releases"
GE_DOWNLOAD_URL    = "https://github.com/GloriousEggroll/proton-ge-custom/releases/download/{tag}/{tag}.tar.gz"

# Steam install URL for official Proton versions (steam://install/<appid>)
# Unknown versions fall back to the Steam tools browsing page.
STEAM_PROTON_IDS = {
    "proton experimental":    1493710,
    "proton hotfix":          2180100,
    "proton 11.0":            4628710,
    "proton 10.0":            3658110,
    "proton 9.0":             2805730,
    "proton 8.0":             2348590,
    "proton 7.0":             1887720,
    "proton 6.3":             1580130,
    "proton 5.13":            1420170,
    "proton 5.0":             1245040,
}
STEAM_TOOLS_URL = "https://store.steampowered.com/search/?category1=993"

# ── Tier display info ─────────────────────────────────────────────────────────

TIER_INFO = {
    "platinum": ("Platinum", "#b4c7dc"),
    "gold":     ("Gold",     "#CFB53B"),
    "silver":   ("Silver",   "#A8A9AD"),
    "bronze":   ("Bronze",   "#CD7F32"),
    "borked":   ("Borked",   "#f87171"),
    "pending":  ("Pending",  "#6b7280"),
}

# ── Internal hash computation ─────────────────────────────────────────────────
# Fully reverse-engineered from the ProtonDB React bundle (modules 99273 + 83301).
# Documented in Notion: "ProtonDB Internal ID — Reverse Engineering Notes".
#
# counts.json is a GLOBAL file — one fetch per refresh cycle, fields:
#   {"reports": <total_reports_int>, "timestamp": <unix_ts_int>, ...}
# Use the same reports/timestamp to compute hashes for ALL games in a batch.
#
# Verified against:
#   AoE:DE      steam_app_id=1017900  → internal_id=1190953666
#   GTA V       steam_app_id=271590   → internal_id=371272058

def _vp(s: str) -> int:
    """
    JS-equivalent hash: Math.abs(str.concat('m').split('').reduce(...))
    Replicates the `zk` function from ProtonDB module 99273.
    """
    h = 0
    for c in (str(s) + 'm'):
        h = ((h << 5) - h + ord(c)) | 0
        h = h & 0xFFFFFFFF
        if h >= 0x80000000:
            h -= 0x100000000
    return abs(h)


def _R(e: int, t: int, n: int) -> str:
    """
    R(steamAppId, reports, timestamp) → '{reports}p{steamAppId * (reports % timestamp)}'
    e = steamAppId (the multiplier), t = reports (the prefix), n = timestamp (the modulus).
    """
    t, n = int(t), int(n)
    return str(t) + 'p' + str(e * (t % n))


def _compute_hash(app_id: int, reports: int, timestamp: int) -> int:
    """
    Compute the ProtonDB internal app ID used to build the reports JSON URL.

    Formula (from module 83301, function jM, calling zk from module 99273):
      s = 'p' + R(app_id, reports, timestamp) + '*vRT' + R(1, app_id, timestamp) + 'undefined'
      internal_id = _vp(s)

    The 'undefined' suffix is critical — it's JS undefined stringified in the concat.
    Old hashes remain valid even as counts.json changes, so we cache in DB.
    """
    s = ('p'
         + _R(app_id, reports, timestamp)
         + '*vRT'
         + _R(1, app_id, timestamp)
         + 'undefined')
    return _vp(s)


# ── Version normalization ─────────────────────────────────────────────────────

def _normalize_version(ver: str) -> str:
    """Normalize a directory name to a display label."""
    ver = ver.strip()
    m = re.match(r"(?:Lutris-)?GE-Proton(\d+)-(\d+)", ver, re.IGNORECASE)
    if m:
        return f"GE-Proton {m.group(1)}.{m.group(2)}"
    if re.search(r"proton.{0,4}experimental", ver, re.IGNORECASE):
        return "Proton Experimental"
    m = re.match(r"Proton[\s_-]+(\d+\.\d+)", ver, re.IGNORECASE)
    if m:
        rest = ver[m.end():].strip(" -_")
        if rest and not rest.startswith("("):
            rest = re.sub(r"^[-_\s]+", "", rest)
            return f"Proton {m.group(1)} {rest}".strip()
        return f"Proton {m.group(1)}"
    m = re.match(r"wine-ge-(\d+)-(\d+)", ver, re.IGNORECASE)
    if m:
        return f"Wine-GE {m.group(1)}.{m.group(2)}"
    if re.match(r"proton-experimental", ver, re.IGNORECASE):
        return "Proton Experimental"
    return ver


def _parse_report_version(ver_str: str) -> str:
    """
    Normalize a ProtonDB report protonVersion string to a canonical counting key.

    Examples:
      "Proton 9.0-4"        → "9.0"    (-4 is a patch rev within 9.0, stripped)
      "Proton Experimental" → "experimental"
      "GE-Proton10-27"      → "GE-Proton 10"  (minor stripped for grouping)
      "native"              → "native"   (excluded from recommendation)
      ""                    → ""
    """
    if not isinstance(ver_str, str):
        return ""
    s = re.sub(r"^custom proton:\s*", "", ver_str.strip().lower())
    s = re.sub(r"[-_]x86_64(?:[-_]v[234])?$", "", s)
    if s == "native":
        return s
    m = re.fullmatch(r"(?:proton[-_ ]*)?(experimental|hotfix)", s)
    if m:
        return m[1]
    m = re.fullmatch(r"(?:lutris-)?(ge-proton|wine-ge)[-_ ]*(\d+)(?:[. -]\d+)?", s)
    if m:
        family = "GE-Proton" if m[1] == "ge-proton" else "Wine-GE"
        return f"{family} {m[2]}"
    m = re.fullmatch(r"(?:proton[-_ ]*)?(\d+(?:\.\d+)?)(?:[- ]\d+)?(?: \(beta\))?", s)
    return m[1] if m else ""


# ── ProtonDB API calls ────────────────────────────────────────────────────────

def fetch_summary(steam_app_id: int) -> Optional[dict]:
    """
    Fetch tier/score/total from the ProtonDB summary API.
    Returns dict with 'tier', 'total_reports', 'score' or None.
    """
    url = SUMMARY_URL.format(app_id=steam_app_id)
    try:
        resp = SESSION.get(url, timeout=10)
        if resp.status_code == 404:
            resp.close()
            log.debug("ProtonDB: no summary for app_id=%d (404)", steam_app_id)
            return None
        resp.raise_for_status()
        data = resp.json()
        resp.close()
        if not isinstance(data, dict) or not data.get("tier"):
            return None
        return {
            "tier":          data["tier"],
            "score":         data.get("score", 0.0),
            "total_reports": data.get("total", 0),
        }
    except Exception as e:
        log.warning("[PROTONDB ERROR] Summary fetch failed for app_id=%d — %s: %s",
                    steam_app_id, url, e)
        return None


def fetch_counts(*, force=False) -> Optional[dict]:
    try:
        with network_cache.slot("counts", "protondb") as record:
            if record is not None and not force and record.fresh() and all(
                    type(record.data.get(k)) is int and record.data[k] > 0 for k in ("timestamp", "reports")):
                return record.data
            result = _fetch_counts()
            if record is not None and result:
                record.write(result)
            return result
    except (OSError, ValueError):
        log.warning("Shared ProtonDB counts unavailable", exc_info=True)
        return None


def _fetch_counts() -> Optional[dict]:
    """
    Fetch the global counts.json file from ProtonDB.
    Returns dict with 'reports' (int) and 'timestamp' (int), or None on failure.

    This is a GLOBAL file — one fetch gives you the salt values used to compute
    internal hashes for ALL games. Call once per refresh cycle, not per game.
    URL: https://www.protondb.com/data/counts.json
    Response: {"reports": 430668, "timestamp": 1780603361, ...}
    """
    url = COUNTS_URL
    try:
        resp = SESSION.get(url, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        resp.close()
        reports   = int(data.get("reports",   0))
        timestamp = int(data.get("timestamp", 0))
        if not reports or not timestamp:
            log.warning("[PROTONDB ERROR] counts.json missing expected fields: %s", data)
            return None
        log.debug("ProtonDB: counts.json → reports=%d, timestamp=%d",
                  reports, timestamp)
        return {"reports": reports, "timestamp": timestamp}
    except Exception as e:
        log.warning("[PROTONDB ERROR] counts.json fetch failed — %s: %s", url, e)
        return None


def fetch_reports(internal_id: int, steam_app_id: int) -> Optional[list]:
    """A missing endpoint (404) lets the caller refresh its cached reports ID."""
    url = REPORTS_URL.format(internal_id=internal_id)
    try:
        resp = SESSION.get(url, timeout=15)
        try:
            if resp.status_code == 404:
                raise FileNotFoundError(url)
            resp.raise_for_status()
            data = resp.json()
        finally:
            resp.close()
        reports = data.get("reports") if isinstance(data, dict) else data
        if not isinstance(reports, list):
            return None
        valid = []
        for r in reports:
            if not isinstance(r, dict):
                continue
            answers = r.get("responses", r)
            if isinstance(answers, dict) and all(
                    not value or str(value) == str(steam_app_id) for value in
                    (r.get("steamAppId"), r.get("appId"), answers.get("answerToWhatGame"))):
                valid.append(r)
        return valid if valid or not reports else None
    except (requests.exceptions.RequestException, ValueError) as exc:
        log.warning("ProtonDB reports for app %d unavailable: %s", steam_app_id, exc)
        return None


def _reports_for_app(app_id, cached_id, counts):
    """Retry an expired ID once and store only the ID we actually verified."""
    # A batch already knows the latest report snapshot. A stale endpoint
    # can still respond successfully, so prefer the current ID in that case.
    if counts:
        current = _compute_hash(app_id, counts["reports"], counts["timestamp"])
        if current != cached_id:
            try:
                reports = fetch_reports(current, app_id)
                if reports is not None:
                    return reports, current
            except FileNotFoundError:
                pass
            if not cached_id:
                return None, None
    if cached_id:
        try:
            return fetch_reports(cached_id, app_id), cached_id
        except FileNotFoundError:
            log.info("ProtonDB: refreshing expired reports ID for app %d", app_id)
    if counts is None:
        fresh = fetch_counts()
        if fresh and _compute_hash(app_id, fresh["reports"], fresh["timestamp"]) != cached_id:
            return _reports_for_app(app_id, None, fresh)
    return None, None


def _reported_layer(answers):
    """ProtonDB stores the default version even when the user chose a different build."""
    variant = str(answers.get("variant") or "").lower()
    if variant in ("experimental", "hotfix", "native"):
        return variant
    if variant in ("", "official", "older", "default"):
        return _parse_report_version(answers.get("protonVersion"))
    notes = answers.get("notes")
    custom = answers.get("customProtonVersion") or (
        notes.get("variant") if isinstance(notes, dict) else "")
    name = str(custom or "").lower()
    if "cachy" in name:
        return "CachyOS"
    if "wineland" in name:
        return "Wineland"
    return _parse_report_version(custom) or "Other custom"


def failed_report(report, answers):
    return any(str(row.get(field, "")).strip().lower() in
               {"no", "false", "borked", "failed", "broken"}
               for row in (report, answers)
               for field in ("isSuccess", "runs", "works", "starts", "verdict",
                             "opens", "startsPlay", "installs"))


def layer_counts(reports, max_reports=40):
    """Count the visible first page separately from successful runner votes."""
    reported, votes = {}, {}
    for report in reports[:max_reports]:
        if not isinstance(report, dict):
            continue
        answers = report.get("responses", report)
        if not isinstance(answers, dict):
            continue
        key = _reported_layer(answers)
        if not key:
            continue
        reported[key] = reported.get(key, 0) + 1
        if _parse_report_version(key) in ("", "native"):
            continue
        if failed_report(report, answers):
            continue
        votes[key] = votes.get(key, 0) + 1
    return reported, votes


def count_versions(reports: list, max_reports: int = 40) -> tuple[dict, int]:
    votes = layer_counts(reports, max_reports)[1]
    return votes, sum(votes.values())


def layer_summary(game):
    try:
        raw = json.loads(dict(game).get("protondb_version_counts") or "{}")
        seen = raw.get("__reported__", {})
        ordered = sorted(seen.items(), key=lambda pair: -pair[1])
    except (AttributeError, TypeError, ValueError):
        return ""
    if not ordered:
        return ""
    return ("Recent reports · " + "   ·   ".join(f"{key} × {n}" for key, n in ordered)
            + "\nRecommendations exclude failed runs and unrecognized runners.")


def top_version(counts: dict) -> Optional[str]:
    """Return the canonical version key with the highest count, or None."""
    usable = (key for key, n in counts.items() if isinstance(n, int) and n > 0
              and _parse_report_version(key) not in ("", "native"))
    return max(usable, key=counts.get, default=None)


# ── Steam library / installed version detection ───────────────────────────────

def _steam_roots() -> list[Path]:
    """Return all Steam library root paths, including extras from libraryfolders.vdf."""
    candidates = [
        Path.home() / ".steam" / "steam",
        Path.home() / ".steam" / "root",
        Path.home() / ".local" / "share" / "Steam",
    ]
    roots = []
    seen = set()
    for c in candidates:
        try:
            real = c.resolve()
            if real.exists() and str(real) not in seen:
                seen.add(str(real))
                roots.append(real)
        except OSError:
            pass

    for root in list(roots):
        vdf_path = root / "steamapps" / "libraryfolders.vdf"
        if not vdf_path.exists():
            continue
        try:
            text = vdf_path.read_text(errors="replace")
            for m in re.finditer(r'"path"\s+"([^"]+)"', text):
                extra = Path(m.group(1))
                try:
                    real = extra.resolve()
                    if real.exists() and str(real) not in seen:
                        seen.add(str(real))
                        roots.append(real)
                except OSError:
                    pass
        except Exception as e:
            log.debug("libraryfolders.vdf parse error: %s", e)
    return roots


def _build_scan_paths() -> list[Path]:
    paths = [
        Path.home() / ".local" / "share" / "lutris" / "runners" / "wine",
    ]
    for root in _steam_roots():
        paths.append(root / "compatibilitytools.d")
        paths.append(root / "steamapps" / "common")
    paths.extend([
        Path.home() / ".steam" / "root" / "compatibilitytools.d",
        Path.home() / ".steam" / "steam" / "compatibilitytools.d",
        Path.home() / ".local" / "share" / "Steam" / "compatibilitytools.d",
    ])
    return paths


def _get_compat_dirs() -> list[Path]:
    """Return all valid compatibilitytools.d directories."""
    dirs = []
    seen = set()
    for root in _steam_roots():
        p = root / "compatibilitytools.d"
        try:
            real = p.resolve()
            if real.exists() and str(real) not in seen:
                seen.add(str(real))
                dirs.append(real)
        except OSError:
            pass
    fallbacks = [
        Path.home() / ".steam" / "root" / "compatibilitytools.d",
        Path.home() / ".steam" / "steam" / "compatibilitytools.d",
        Path.home() / ".local" / "share" / "Steam" / "compatibilitytools.d",
    ]
    for p in fallbacks:
        try:
            real = p.resolve()
            if real.exists() and str(real) not in seen:
                seen.add(str(real))
                dirs.append(real)
        except OSError:
            pass
    return dirs


def runner_executable(path: Path) -> Optional[Path]:
    """Install and detection must agree on which executable a build can run."""
    candidates = [path / "proton"]
    for base in (path, path / "files", path / "dist"):
        candidates.extend(base / "bin" / exe for exe in ("wine64", "wine"))
    return next((exe for exe in candidates if exe.is_file() and os.access(exe, os.X_OK)), None)


def scan_installed_versions() -> list[dict]:
    found: dict[str, dict] = {}
    seen_dirs = set()

    for base in _build_scan_paths():
        try:
            real_base = base.resolve()
        except OSError:
            continue
        if not real_base.exists() or str(real_base) in seen_dirs:
            continue
        seen_dirs.add(str(real_base))

        try:
            entries = sorted(real_base.iterdir())
        except (PermissionError, OSError):
            continue

        for entry in entries:
            if not entry.is_dir():
                continue
            name = entry.name
            if "steamapps/common" in str(real_base) or "steamapps/common" in str(base):
                if not re.match(r"Proton", name, re.IGNORECASE):
                    continue
            if not runner_executable(entry):
                continue

            label = _normalize_version(name)
            value = label.lower().replace(" ", "-")

            if value not in found:
                found[value] = {"label": label, "value": value, "path": str(entry)}

    import shutil
    if shutil.which("wine"):
        import subprocess
        try:
            ver_out = subprocess.run(
                ["wine", "--version"], capture_output=True, text=True, timeout=5
            ).stdout.strip()
            sys_label = f"System Wine ({ver_out})" if ver_out else "System Wine"
        except Exception:
            sys_label = "System Wine"
        found["system-wine"] = {"label": sys_label, "value": "system-wine", "path": "wine"}

    return list(found.values())


# ── Installed version cache ───────────────────────────────────────────────────

_installed_cache: list[dict] = []
_installed_cache_ts: float = 0.0
_CACHE_TTL: float = 120.0


def _get_cached_installed() -> list[dict]:
    global _installed_cache, _installed_cache_ts
    if not _installed_cache_ts or (time.monotonic() - _installed_cache_ts) > _CACHE_TTL:
        _installed_cache = scan_installed_versions()
        _installed_cache_ts = time.monotonic()
    return _installed_cache


def invalidate_installed_cache():
    """Force a rescan of installed versions on next access. Call after a download."""
    global _installed_cache, _installed_cache_ts
    _installed_cache = []
    _installed_cache_ts = 0.0


def get_versions_for_ui() -> list[tuple[str, str]]:
    """Return (display_label, value) tuples for installed versions, sorted for UI."""
    versions = list(_get_cached_installed())

    def sort_key(v):
        label = v["label"].lower()
        if "ge-proton" in label:
            m = re.search(r"ge-proton\s*(\d+)\.(\d+)", label)
            if m:
                return (0, -int(m.group(1)), -int(m.group(2)))
            return (0, 0, 0)
        if "experimental" in label:
            return (1, 0, 0)
        if "proton" in label:
            m = re.search(r"(\d+)\.(\d+)", label)
            if m:
                return (2, -int(m.group(1)), -int(m.group(2)))
            return (2, 0, 0)
        if "wine-ge" in label:
            return (3, 0, 0)
        return (4, 0, 0)

    versions.sort(key=sort_key)
    return [(v["label"], v["value"]) for v in versions]


def get_version_path(value: str) -> Optional[str]:
    for v in _get_cached_installed():
        if v["value"] == value:
            return v["path"]
    return None


def uses_proton(value: str) -> bool:
    """Identify custom-named installations by the same executable used to launch."""
    if not value or value == "system-wine":
        return False
    path = get_version_path(value)
    runner = runner_executable(Path(path)) if path else None
    return runner.name == "proton" if runner else "proton" in value.lower()


def find_version_value_for_binary(wine_bin: str) -> Optional[str]:
    """
    Reverse lookup: given a resolved Wine/Proton binary path or bare command
    (as pulled from a stored launch_cmd — see installer.parse_wine_bin_from_cmd),
    return the installed version's 'value' key it belongs to, or None if it
    doesn't match anything currently detected.

    Used to default the Cogwheel Menu's Proton/Wine version picker to
    whatever a game is ACTUALLY running with right now, for installs made
    before installs.proton_version existed (so that column is blank) —
    without this, the picker has nothing to go on and silently defaults to
    whatever sorts first (System Wine), which is misleading since it looks
    like a real answer instead of "unknown".
    """
    if not wine_bin:
        return None
    if wine_bin == "wine":
        # Bare "wine" with no path at all — only meaningful match is the
        # system-wine entry scan_installed_versions() adds.
        for v in _get_cached_installed():
            if v["value"] == "system-wine":
                return "system-wine"
        return None
    try:
        target = Path(wine_bin).resolve()
    except OSError:
        target = Path(wine_bin)
    for v in _get_cached_installed():
        vp = Path(v["path"])
        try:
            vp = vp.resolve()
        except OSError:
            pass
        if target == vp or str(target).startswith(str(vp) + os.sep):
            return v["value"]
    return None


# ── Version matching ──────────────────────────────────────────────────────────

def match_to_installed(recommended_version: str,
                        installed: list[tuple[str, str]]) -> Optional[str]:
    """Require the reported family and series. Prefer the latest GE build."""
    rec = _parse_report_version(recommended_version)
    if rec in ("", "native"):
        return None
    best, best_build = None, -1
    for label, value in installed:
        candidate = _parse_report_version(label)
        if candidate != rec and not (rec.isdigit() and candidate.startswith(rec + ".")):
            continue
        build = 0
        if rec.startswith(("GE-Proton ", "Wine-GE ")):
            minor = re.search(r"\d+[. -](\d+)$", label)
            build = int(minor[1]) if minor else 0
        if build > best_build:
            best, best_build = value, build
    return best


def recommendations(game):
    """Validate legacy records and give every picker the same counts and winner."""
    game = dict(game)
    try:
        raw = json.loads(game.get("protondb_version_counts") or "{}")
    except (ValueError, TypeError):
        raw = {}
    counts = {}
    if isinstance(raw, dict):
        for key, votes in raw.items():
            version = _parse_report_version(key)
            if (version and version != "native" and type(votes) is int and votes > 0):
                counts[version] = counts.get(version, 0) + votes
    top = top_version(counts) or _parse_report_version(game.get("recommended_proton"))
    if top == "native":
        top = ""
    if top:
        counts.setdefault(top, 0)
    return counts, sum(counts.values()), top


def canonical_for_value(value, counts):
    return next((key for key in counts if match_to_installed(key, [(value, value)])), "")


def picker_items(installed, counts):
    """(label, value, series, installed, reports), installed builds first."""
    rows = []
    for label, value in installed:
        key = canonical_for_value(value, counts)
        rows.append((label, value, key, True, counts.get(key, 0)))
    rows.sort(key=lambda row: -row[4])
    for key, votes in sorted(counts.items(), key=lambda item: -item[1]):
        if not match_to_installed(key, installed):
            rows.append((key, key.lower().replace(" ", "-"), key, False, votes))
    return rows


def best_ge_release(canonical, releases):
    """Use the installed-version matcher for downloadable builds as well."""
    tags = {r["tag"]: r for r in releases or () if r.get("tag") and r.get("download_url")}
    tag = match_to_installed(canonical, [(tag, tag) for tag in tags])
    return tags.get(tag)


# ── Tier display helpers ──────────────────────────────────────────────────────

def tier_display(tier: str) -> tuple[str, str]:
    """Return (display_label, hex_color) for a tier string."""
    return TIER_INFO.get((tier or "").lower(), ("Unknown", "#6b7280"))


def proton_version_label(value: str) -> str:
    """Return the display label for an installed version value key."""
    for v in _get_cached_installed():
        if v["value"] == value:
            return v["label"]
    return value


# ── GE-Proton download ────────────────────────────────────────────────────────

def get_ge_releases(limit: int = 20) -> list[dict]:
    """
    Fetch the latest GE-Proton releases from GitHub.
    Returns list of {tag, name, download_url, size_bytes} dicts.
    """
    try:
        resp = requests.get(GE_RELEASES_API,
                            params={"per_page": limit},
                            headers={"User-Agent": "VaultPlay/1.0"},
                            timeout=15)
        resp.raise_for_status()
        releases = resp.json()
        resp.close()
        result = []
        for rel in releases:
            tag = rel.get("tag_name", "")
            if not tag or rel.get("draft") or rel.get("prerelease"):
                continue
            # Find the release archive for this tag.
            for asset in rel.get("assets", []):
                if asset.get("name") == tag + ".tar.gz":
                    result.append({
                        "tag":          tag,
                        "name":         rel.get("name", tag),
                        "download_url": asset["browser_download_url"],
                        "size_bytes":   asset.get("size", 0),
                    })
                    break
        return result
    except Exception as e:
        log.warning("[PROTONDB] Failed to fetch GE-Proton releases: %s", e)
        return []


def get_ge_install_dir() -> Optional[Path]:
    """Return the first valid compatibilitytools.d directory to install into."""
    dirs = _get_compat_dirs()
    if dirs:
        return dirs[0]
    # Try to create the default one
    default = Path.home() / ".steam" / "root" / "compatibilitytools.d"
    try:
        default.mkdir(parents=True, exist_ok=True)
        return default
    except OSError:
        return None


def download_ge_proton(tag: str, download_url: str,
                        progress_cb=None) -> tuple[bool, str]:
    """
    Download and install a GE-Proton release.

    progress_cb(stage: str, percent: int, message: str)
    Returns (success: bool, message: str)
    """
    import tarfile as _tarfile

    def prog(stage, pct, msg):
        if progress_cb:
            progress_cb(stage, pct, msg)
        log.info("[GE-Proton download] %s %d%% — %s", stage, pct, msg)

    install_dir = get_ge_install_dir()
    if not install_dir:
        return False, "Could not find or create compatibilitytools.d directory"

    dest = install_dir / tag
    if dest.exists():
        return True, f"{tag} is already installed"

    prog("Downloading", 0, f"Downloading {tag}…")

    try:
        resp = requests.get(download_url, stream=True,
                            headers={"User-Agent": "VaultPlay/1.0"},
                            timeout=120)
        resp.raise_for_status()

        total_size = int(resp.headers.get("content-length", 0))
        downloaded = 0
        chunks = []
        for chunk in resp.iter_content(chunk_size=65536):
            chunks.append(chunk)
            downloaded += len(chunk)
            if total_size:
                pct = int(downloaded / total_size * 60)
                prog("Downloading", pct,
                     f"{downloaded // 1024 // 1024} MB / {total_size // 1024 // 1024} MB")
        resp.close()
        raw = b"".join(chunks)
        prog("Downloading", 60, "Download complete — extracting…")
    except Exception as e:
        return False, f"Download failed: {e}"

    prog("Extracting", 62, f"Extracting {tag}…")
    try:
        with _tarfile.open(fileobj=__import__("io").BytesIO(raw), mode="r:gz") as tar:
            members = tar.getmembers()
            total_m = len(members)
            for i, member in enumerate(members):
                tar.extract(member, path=str(install_dir))
                if i % 50 == 0:
                    pct = 62 + int(i / total_m * 35)
                    prog("Extracting", pct, f"Extracting {member.name[:60]}…")
    except Exception as e:
        return False, f"Extraction failed: {e}"

    prog("Done", 100, f"{tag} installed to {install_dir}")

    # Invalidate the installed versions cache so the new version appears immediately
    invalidate_installed_cache()

    return True, f"✓ {tag} installed successfully"


# ── Official Proton Steam URL ─────────────────────────────────────────────────

def get_steam_install_url(canonical_key: str) -> tuple[str, bool]:
    """
    Return (url, is_direct) for installing an official Proton version via Steam.

    is_direct=True  → steam://install/<appid>  (known version, one-click)
    is_direct=False → Steam tools search page  (unknown version, manual browse)
    """
    key = _parse_report_version(canonical_key)
    app_id = STEAM_PROTON_IDS.get(f"proton {key}")
    if app_id:
        return f"steam://install/{app_id}", True
    return STEAM_TOOLS_URL, False


# ── Main fetch-and-store ──────────────────────────────────────────────────────

def fetch_and_store(game_id: int,
                    counts: Optional[dict] = None, *, force=False, max_age=86400) -> Optional[dict]:
    """
    Fetch ProtonDB data for a single game and write results to DB.

    counts: pre-fetched global counts dict {"reports": int, "timestamp": int}.
            If None, fetch_and_store will fetch counts.json itself (slower —
            prefer passing counts in from a batch loop via fetch_and_store_batch).

    Steps:
      1. Summary API → tier, total_reports
      2. Use cached internal_id if available, else use provided counts (or fetch
         counts.json) → compute hash
      3. Reports endpoint → per-version counts → plurality winner
      4. Store all of: tier, recommended_proton, protondb_reports,
         protondb_internal_id, protondb_version_counts

    Returns dict with results on success, None if game has no steam_app_id
    or if all API calls failed.
    """
    try:
        game = db.get_game(game_id)
        if not game:
            return None

        # ProtonDB is about running Windows games through Proton — PC only.
        # (A console copy can still carry a Steam App ID: SteamGridDB matches
        # look one up for every game.)
        from emulation import platforms
        if not platforms.is_pc(game["platform_type"]):
            log.debug("ProtonDB: game %d isn't a PC game — skipping", game_id)
            return None

        try:
            steam_app_id = game["steam_app_id"]
        except (IndexError, KeyError):
            steam_app_id = None

        if not steam_app_id:
            log.debug("ProtonDB: no steam_app_id for game %d — skipping", game_id)
            return None

        with network_cache.slot("protondb", int(steam_app_id)) as record:
            if record is not None and not force and record.fresh(max_age):
                data = _validated_report(record.data)
                if data:
                    return _save_reports(game_id, steam_app_id, stamp=record.stamp, **data)
            return _refresh_reports(game_id, game, steam_app_id, counts, record)

    except Exception as e:
        log.error("[PROTONDB ERROR] fetch_and_store failed for game %d: %s",
                  game_id, e, exc_info=True)
        return None


def _validated_report(data):
    """Accept only normalized layer votes and structured, anonymous community data."""
    from launch import compatibility
    tier, total = data.get("tier"), data.get("total_reports")
    if (tier not in ("platinum", "gold", "silver", "bronze", "borked", "pending", "native")
            or type(total) is not int or not 0 <= total < 2**31):
        return None
    versions = data.get("version_counts")
    if not isinstance(versions, dict) or len(versions) > 42:
        return None
    votes = {k: n for k, n in versions.items() if k not in ("__reported__", "__sample__")}
    seen = versions.get("__reported__", {})
    if (not isinstance(seen, dict) or len(seen) > 40
            or any(type(n) is not int or not 0 <= n <= 40 for n in [*votes.values(), *seen.values()])
            or any(not _parse_report_version(k) or len(k) > 50 for k in votes)
            or any(not _parse_report_version(k) and k not in ("CachyOS", "Wineland", "Other custom")
                   for k in seen)):
        return None
    rows = compatibility.shared_rows(data.get("sample_rows"))
    if rows is None:
        return None
    if seen:
        votes.update(__sample__=sum(votes.values()), __reported__=seen)
    return dict(tier=tier, total_reports=total, version_counts=votes, sample_rows=rows)


def sync_shared_reports(root):
    """On Connect, seed prior samples and import peer summaries without web requests."""
    games = db.get_games_for_protondb()
    existing = network_cache.existing(root, "protondb", (r["steam_app_id"] for r in games))
    with db.get_connection() as conn:
        samples = {r["game_id"]: r for r in conn.execute("""
            SELECT c.game_id, c.steam_app_id, c.reports, unixepoch(c.fetched_at) AS stamp,
                   m.protondb_tier, m.protondb_reports, m.protondb_version_counts
            FROM compatibility_samples c JOIN metadata m ON c.game_id=m.game_id
            WHERE c.steam_app_id=m.steam_app_id
        """)}
    errors = 0
    for game in games:
        app_id, gid = game["steam_app_id"], game["id"]
        sample = samples.get(gid)
        if not sample and app_id not in existing:
            continue
        try:
            with network_cache.slot("protondb", app_id) as record:
                if record is None:
                    break
                if (sample and sample["steam_app_id"] == app_id and sample["stamp"]
                        and sample["stamp"] > (record.stamp or 0)):
                    data = _validated_report(dict(tier=sample["protondb_tier"],
                        total_reports=sample["protondb_reports"],
                        version_counts=json.loads(sample["protondb_version_counts"] or "{}"),
                        sample_rows=json.loads(sample["reports"])))
                    if data:
                        record.write(data, sample["stamp"])
                report = record.data and _validated_report(record.data)
                if report:
                    checked = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(record.stamp))
                    if sample or not game["protondb_fetched_at"] or game["protondb_fetched_at"] < checked:
                        _save_reports(gid, app_id, stamp=record.stamp, **report)
        except (ValueError, TypeError, OSError, RecursionError):
            errors += 1
            log.warning("Could not sync ProtonDB for app %s", app_id, exc_info=True)
    return errors


def _refresh_reports(game_id, game, steam_app_id, counts, record):
    # ── Step 1: Summary (tier + total) ────────────────────────────────────
    summary = fetch_summary(steam_app_id)
    tier = summary["tier"] if summary else game["protondb_tier"]
    total_reports = summary["total_reports"] if summary else game["protondb_reports"]
    reports, internal_id = _reports_for_app(
        steam_app_id, game["protondb_internal_id"], counts)
    # A populated summary and an empty page disagree. Keep the last
    # usable runner counts and hardware sample until the next refresh.
    if reports == [] and total_reports:
        reports = None
        internal_id = None
    sample_rows = None
    if reports is None:
        if not summary:
            return None
        # The summary and reports endpoints can fail independently.
        version_counts, sample, recommended_proton = recommendations(game)
        if sample:
            version_counts["__sample__"] = sample
        try:
            prior = json.loads(game["protondb_version_counts"] or "{}")
            if isinstance(prior, dict) and prior.get("__reported__"):
                version_counts["__reported__"] = prior["__reported__"]
        except (TypeError, ValueError):
            pass
    else:
        from launch import compatibility
        sample_rows = compatibility.summarize(reports)
        reported, version_counts = layer_counts(reports)
        recommended_proton = top_version(version_counts)
        if reported:
            version_counts["__sample__"] = sum(version_counts.values())
            version_counts["__reported__"] = reported

    stamp = None
    if record is not None and sample_rows is not None and summary:
        data = _validated_report(dict(tier=tier, total_reports=total_reports,
                                      version_counts=version_counts, sample_rows=sample_rows))
        if data is not None:
            record.write(data)
            stamp = record.stamp
    return _save_reports(game_id, steam_app_id, tier, total_reports, version_counts, sample_rows,
                         internal_id=internal_id, stamp=stamp, recommended_proton=recommended_proton)


def _save_reports(game_id, steam_app_id, tier, total_reports, version_counts, sample_rows,
                  *, internal_id=None, stamp=None, recommended_proton=None):
    recommended_proton = recommended_proton or top_version(version_counts)
    saved = db.update_protondb(
        game_id=game_id, tier=tier, recommended_proton=recommended_proton or "",
        total_reports=total_reports, internal_id=internal_id,
        version_counts=version_counts, expected_app_id=steam_app_id,
        compatibility_sample=sample_rows if stamp is None else None, shared_stamp=stamp)
    if not saved:
        return None  # game removed or rematched while the request ran

    return {
        "tier":               tier,
        "total_reports":      total_reports,
        "recommended_proton": recommended_proton,
        "version_counts":     version_counts,
        "reports_updated":    sample_rows is not None,
    }


def fetch_and_store_batch(game_ids: list) -> int:
    """
    Fetch ProtonDB data for multiple games efficiently.
    Fetches counts.json ONCE and reuses it for all hash computations.
    Returns the number of games successfully updated.
    """
    counts = fetch_counts() or {}
    if not counts:
        log.warning("[PROTONDB ERROR] Could not fetch counts.json — "
                    "batch will use cached hashes only. "
                    "Games without a cached hash will be skipped.")

    updated = 0
    for game_id in game_ids:
        result = fetch_and_store(game_id, counts=counts)
        if result:
            updated += 1
        time.sleep(0.05)
    return updated
