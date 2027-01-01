"""
version_check.py — Version tracking fetch-and-parse logic for VaultPlay

Answers one question per tracker: "what is the newest version of this game
according to this web page?"  Nothing is compared to an installed version here.

Public API
----------
slugify_game_name(name)          str  → URL slug for formula sites
build_url(base_url, path, suffix) str  → full URL to fetch
split_url_into_base_and_rest(url) (base_url, rest)  → for paste-a-URL flow
find_versions(html_text)         [(raw_str, format)]  → all version strings found
highest_per_format(matches)      {format: raw_str}   → best per bucket
classify(raw)                    "dotted" | "plain"
sort_key(raw)                    comparable key for sorting
check_tracker(tracker_row)       CheckResult

CheckResult is a dict:
    {
        "status":         "ok" | "no_match" | "error",
        "dotted_version": str | None,
        "plain_version":  str | None,
        "error_msg":      str | None,
        "source_url":     str,
    }

Design notes
------------
- Browser-like User-Agent by default (some sites block the requests default UA).
- 15-second timeout, matching the timeouts used in protondb.py / steamdb.py.
- Response body is capped at MAX_RESPONSE_BYTES before parsing — avoid reading
  an unbounded page into memory when the user pastes a misconfigured URL.
- Tracker pages and site feeds share request_pacing across worker threads.
- Uses BeautifulSoup to strip HTML before regex matching, so patterns don't
  accidentally match version numbers embedded inside tag attributes or JS code.
- EXCLUDE_KEYWORDS: lines that contain these tokens are stripped before matching
  to avoid common false positives (e.g. "DirectX version 12 required").
"""


import logging
import re
from typing import Optional
from urllib.parse import urlparse

import requests

from tracking import request_pacing
import requests.adapters

log = logging.getLogger(__name__)

# ── HTTP session ──────────────────────────────────────────────────────────────
# Browser-like UA: some wiki/info sites block the default 'python-requests/x.y'
# UA — same lesson learned from protondb.py.

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent":      "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0",
    "Accept":          "text/html,application/xhtml+xml,*/*;q=0.9",
    "Accept-Language": "en-US,en;q=0.5",
})
# One retry for connection problems only. A 429/503 comes straight back as an
# error instead of urllib3 sleeping for the server's Retry-After (which can
# be an hour) with the check stuck on one page.
from urllib3.util.retry import Retry as _Retry
_adapter = requests.adapters.HTTPAdapter(
    pool_connections=2, pool_maxsize=4,
    max_retries=_Retry(total=1, connect=1, read=1, status=0, redirect=5,
                       respect_retry_after_header=False, raise_on_status=False),
)
SESSION.mount("https://", _adapter)
SESSION.mount("http://",  _adapter)

TIMEOUT_SECONDS  = 15
MAX_RESPONSE_BYTES = 4 * 1024 * 1024   # 4 MB cap — exceeding this → error status

# ── Version patterns ──────────────────────────────────────────────────────────
# Ordered most-specific to least-specific.
# Each entry: (compiled_regex, format_bucket)
# format_bucket: "dotted" for semantic versions, "plain" for build/revision
# numbers, "date" for calendar-date-based versioning.
#
# "dotted" bucket — canonical form: one or more numeric segments separated by dots,
# optionally prefixed with 'v', optionally suffixed with a short label.
# Examples: "1.0.4", "v2.11.0", "1.0.0-rc1", "Version 3.5.2"
#
# "plain" bucket — long numeric build IDs with no dots.
# Examples: "Build 11442480", "build 2024031501"
#
# "date" bucket — DD.MM.YYYY calendar-date versioning, confirmed common in
# real NAS release naming (see scanner.py's detect_version() for the same
# pattern applied to filenames). Kept as a genuinely separate bucket from
# "dotted" rather than folded in — a date like "14.08.2023" would otherwise
# get misread as semantic version 14.8.2023 and sort in the wrong order
# entirely (day-first instead of chronological). See date_sort_key() below.
#
# Patterns are applied to individual text lines AFTER HTML stripping and AFTER
# EXCLUDE_KEYWORDS filtering — see find_versions() for the pipeline.

VERSION_PATTERNS = [
    # DD.MM.YYYY date-based versioning — checked before the generic dotted
    # pattern below, since a date is shaped like a 3-segment dotted version
    # and find_versions() explicitly excludes date-shaped matches from the
    # dotted bucket (see _looks_like_date()) to avoid double-counting the
    # same substring into both buckets.
    (re.compile(r"\b(\d{1,2}\.\d{1,2}\.\d{4})\b"), "date"),

    # "updated to version X.Y.Z" / "updated to X.Y.Z"
    (re.compile(
        r"updated\s+to\s+(?:version\s+)?v?(\d+\.\d+(?:\.\d+)*(?:-[a-zA-Z0-9]+)?)(?!\d)(?![.\d])",
        re.IGNORECASE
    ), "dotted"),

    # "version X.Y.Z" / "Version: X.Y.Z" (colon optional)
    (re.compile(
        r"\bversion\s*[:\-]?\s*v?(\d+\.\d+(?:\.\d+)*(?:-[a-zA-Z0-9]+)?)(?!\d)(?![.\d])",
        re.IGNORECASE
    ), "dotted"),

    # "Update 1.0.1" / "Patch 1.2" / "Hotfix Update 1.0.3" — Switch posts and
    # patch titles label versions this way without a "v"
    (re.compile(
        r"\b(?:update|patch|hotfix)\s*[:\-#]?\s*v?(\d+\.\d+(?:\.\d+)*(?:-[a-zA-Z0-9]+)?)(?!\d)(?![.\d])",
        re.IGNORECASE
    ), "dotted"),

    # Bare "vX.Y.Z" with word-boundary — common on wikis ("v1.0.4 (2024-...)")
    (re.compile(
        r"\bv(\d+\.\d+(?:\.\d+)*(?:-[a-zA-Z0-9]+)?)(?!\d)(?![.\d])\b",
        re.IGNORECASE
    ), "dotted"),

    # Bare "X.Y.Z" with at least two segments and word-boundary on both sides
    # Requires at least major.minor to avoid matching lone integers.
    # Negative lookahead/behind on \d prevents matching inside longer numbers.
    # Weak evidence: find_versions() drops these when the page also has a
    # version written as "v2.5" / "Version 2.5" (prose like "compressed from
    # 140.3 to 49.5~112.2 GB" otherwise outranks the real header version).
    (_BARE_DOTTED_RE := re.compile(
        r"(?<!\d)(\d+\.\d+(?:\.\d+)*(?:-[a-zA-Z0-9]+)?)(?!\d)(?![.\d])",
    ), "dotted"),

    # Build NNNNN — GOG-style long build numbers (3 or more digits, no dots)
    # "Build 11442480", "build: 2024031501"
    (re.compile(
        r"\bbuild\s*[:\-]?\s*(\d{3,})\b",
        re.IGNORECASE
    ), "plain"),

    # Switch update number "v65536" (as in "Update 1.0.1 (v65536)") — the
    # same plain bucket the NAS scan fills from "[v65536]" in filenames.
    # find_versions() keeps only multiples of 65536, which is what Switch
    # update numbers always are, so other "v12345"-style text is ignored.
    (_SWITCH_UPDATE_RE := re.compile(r"\bv(\d{5,})\b", re.IGNORECASE), "plain"),
]

# Lines containing any of these tokens (case-insensitive, word-boundary match)
# are stripped before pattern matching — common sources of false positives.
EXCLUDE_KEYWORDS = [
    "directx",
    "opengl",
    "openal",
    "requires",
    "minimum",
    "recommended",
    "system requirements",
    "operating system",
    "os:",
    "windows ",
    "processor",
    "memory",
    "storage",
    "graphics",
    "copyright",
    "engine version",
    "unity",
    "unreal",
    "dx11",
    "dx12",
    "build tools",
    "sdk",
    "api",
    "python",
    "java",
    "framework",
    ".net",
    "visual c++",
    "vcredist",
    "patch notes",    # suppress lines that say "patch notes for version X" (list headers)
    "firmware",       # Switch "Required Firmware: Base game – v22.1.0 | Update – v22.5.0"
]

# Page elements removed before any text is read (CSS selectors). User
# comments mention versions that don't exist yet ("hope v1.3 fixes this").
EXCLUDE_SELECTORS = [
    "div.wpd-comment-text",     # wpDiscuz comment bodies
    "div.wpd-post-rating",      # wpDiscuz article rating ("4.7 / 3 votes")
    "div#wpdcom",               # wpDiscuz comment section (headers, dates, replies)
    '[class^="app-comment"]',   # "app-comments …", "app-comment", "app-comment__text", ...
    '[class*=" app-comment"]',  # ...and the same classes when not listed first
    # "Previous Post / Next Post" links under an article: their text is the
    # neighbouring post's title, with that game's version in it
    'a[rel~="prev"]', 'a[rel~="next"]',
    ".nav-links", ".post-navigation", ".nav-previous", ".nav-next",
]

# Lines mentioning firmware are removed in the HTML too, because pages often
# put the label and the value in separate tags ("<strong>Required
# Firmware:</strong> v22.1.0"), which come out as separate text lines.
_FIRMWARE_RE = re.compile(r"firmware", re.IGNORECASE)
_INLINE_TAGS = {"a", "abbr", "b", "bdi", "cite", "code", "em", "font", "i",
                "kbd", "label", "mark", "s", "small", "span", "strong",
                "sub", "sup", "time", "u"}

# A number followed by a size or clock-speed unit is never a version:
# "144.5 GB" (install size), "3.5 GHz". Checked right after each match, so
# "v2.5" elsewhere on the same line still counts.
# A version that belongs to a bundled tool, not the game: "VBS.cmd script
# v1.9 added", "Launcher v2.3", "unlocker.exe v1.4" — the word or file name
# right before it (at most one word between).
_TOOL_BEFORE_RE = re.compile(
    r"(?:\.(?:cmd|bat|vbs|exe|dll|ps1|sh|py|reg)\b|\b(?:script|scripts|tool|tools|launcher|"
    r"patcher|unlocker|installer|loader|utility|injector|updater|unpacker|redist|"
    r"wrapper|proxy|trainer|configurator|crack|emulator|reshade|dxvk|vkd3d))"
    r"[\s:\-]*(?:[\w.\-]+[\s:]+)?(?:version\s*|ver\.?\s*)?v?$", re.I)

_UNITS = r"(?:[KMGT]i?B|bytes|[KMG]Hz|[KMG]bps)"
_UNIT_AFTER_RE = re.compile(r"\s*" + _UNITS + r"\b", re.IGNORECASE)
# ...and so is the first number of a size range: the 21.1 of "from 21.1 to
# 15.5 GB" / "21.1 – 15.5 GB" / "21.1-15.5GB". Only for bare numbers — a
# labelled "v1.2 – 4.5 GB" is still version 1.2.
_RANGE_UNIT_AFTER_RE = re.compile(
    r"(?:\s*(?:to|–|—|~)|[ \t]*[-/])\s*\d[\d.,]*\s*" + _UNITS + r"\b", re.IGNORECASE)
# A unit or range word that markup put on a line of its own
# ("<strong>21.5</strong><br>GB" → "21.5\nGB") is joined back onto the number
# before lines are read, so the checks above see it.
_SPLIT_UNIT_RE = re.compile(r"(\d)[ \t]*\n\s*(?=" + _UNITS + r"\b)", re.IGNORECASE)
_SPLIT_RANGE_RE = re.compile(r"(\d)[ \t]*\n\s*(to|–|—|~)\s*(?:\n\s*)?(?=\d)", re.IGNORECASE)

_EXCLUDE_RE = re.compile(
    "|".join(re.escape(kw) for kw in EXCLUDE_KEYWORDS),
    re.IGNORECASE
)


# ── Slugify ───────────────────────────────────────────────────────────────────

def slugify_game_name(name: str) -> str:
    """
    Convert a cleaned display_name to a URL slug for formula sites.

    Rules (from spec worked examples):
      - Lowercase
      - Spaces → dashes
      - STRIP (don't dash) punctuation: apostrophes, colons, periods, commas,
        exclamation marks, question marks, ampersands
      - Multiple consecutive dashes → single dash
      - Strip leading/trailing dashes

    Examples:
      "Baldur's Gate 3"               → "baldurs-gate-3"
      "Tom Clancy's Splinter Cell"     → "tom-clancys-splinter-cell"
      "Resident Evil: Village"         → "resident-evil-village"
      "Sons of the Forest"             → "sons-of-the-forest"
    """
    from catalog import gamematch
    s = gamematch.fold_accents(name).lower()        # "Pokémon" → "pokemon"
    # Strip punctuation that should disappear entirely (not become a dash) —
    # straight and curly apostrophes alike ("Baldur’s" → "baldurs")
    s = re.sub(r"['’‘`´:.,!?&™®©]", "", s)
    # Replace remaining non-alphanumeric runs with a single dash
    s = re.sub(r"[^a-z0-9]+", "-", s)
    return s.strip("-")


# ── Roman / arabic numeral slug variants ──────────────────────────────────────
# Sites disagree on sequel numbers: one uses "dawn-of-war-4" for Dawn of War
# IV, another "final-fantasy-ix" for Final Fantasy IX. Formula sites try the
# slug as written first, then with the numerals swapped; whichever page exists
# becomes the tracker's stored path, and the site remembers which style
# worked so the next game tries that one first.

_MAX_SEQUEL_NUMBER = 50      # "1".."50" and I..L only — not years, not "Mix" (1009)


def _int_to_roman(n: int) -> str:
    out = []
    for val, sym in ((40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):
        while n >= val:
            out.append(sym)
            n -= val
    return "".join(out)


def numeral_slugs(name: str) -> dict:
    """{"as_is", "arabic", "roman"} slugs for a game name. "arabic"/"roman"
    equal "as_is" when there's nothing to swap. The first word is never
    swapped ("I Am Bread"), nor titles in gamematch.ROMAN_EXCEPTIONS."""
    from catalog import gamematch
    as_is = slugify_game_name(name)
    words = as_is.split("-")
    keep = {0}
    for phrase in gamematch._exception_phrases():
        n = len(phrase)
        for i in range(len(words) - n + 1):
            if tuple(words[i:i + n]) == phrase:
                keep.update(range(i, i + n))
    arabic, roman = [], []
    for i, w in enumerate(words):
        rv = 0 if (i in keep or w.isdigit()) else gamematch._roman_value(w)
        arabic.append(str(rv) if 0 < rv <= _MAX_SEQUEL_NUMBER else w)
        n = int(w) if (w.isdigit() and i not in keep and not w.startswith("0")) else 0
        roman.append(_int_to_roman(n) if 0 < n <= _MAX_SEQUEL_NUMBER else w)
    return {"as_is": as_is, "arabic": "-".join(arabic), "roman": "-".join(roman)}


# ── Title without its subtitle ────────────────────────────────────────────────
# Sites often list a game under its main title only: "Atelier Ryza 2: Lost
# Legends & the Secret Fairy" lives at /atelier-ryza-2/. Tried after the full
# name, and only accepted when the page mentions the subtitle.

_SUBTITLE_SEP = re.compile(r"\s*:\s+|\s+[-\u2013\u2014]\s+")
_STOP = {"the", "of", "a", "an", "and", "to", "in", "on", "for", "at", "by"}


def subtitle_split(name: str):
    """(main title, subtitle) when the name has a subtitle and the main title
    is specific enough to stand alone — ends in a sequel number ("Atelier
    Ryza 2") or has 3+ words. Otherwise None ("Ys: Memories of Celceta" —
    a page called just "Ys" could be anything)."""
    parts = _SUBTITLE_SEP.split(name or "", maxsplit=1)
    if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
        return None
    base, sub = parts[0].strip(), parts[1].strip()
    words = slugify_game_name(base).split("-")
    if len(words) < 2:
        return None
    last = words[-1]
    from catalog import gamematch
    numbered = last.isdigit() or 0 < gamematch._roman_value(last) <= _MAX_SEQUEL_NUMBER
    if not numbered and len(words) < 3:
        return None
    return base, sub


def _plain_words(text: str) -> str:
    from catalog import gamematch
    t = gamematch.fold_accents(text).lower().replace("&", " and ")
    t = re.sub(r"['\u2019\u2018`.]", "", t)
    return " " + " ".join(re.sub(r"[^a-z0-9]+", " ", t).split()) + " "


_HEAD_ZONES = re.compile(
    r"<title[^>]*>(.*?)</title>|<h[1-3][^>]*>(.*?)</h[1-3]>"
    r"|<meta[^>]+content=[\"']([^\"']*)[\"']", re.I | re.S)
_MAIN_START = re.compile(r"<(?:article|main)\b|class=[\"'][^\"']*entry-content", re.I)


def _page_self_text(html_text: str) -> str:
    """Where a page names itself: <title>, headings, meta tags, and the start
    of its main article — not sidebars, menus or related-posts lists (which
    can name other games of the series)."""
    import html as _html
    h = re.sub(r"<(script|style)\b.*?</\1>", " ", html_text or "", flags=re.I | re.S)
    zones = [" ".join(g for g in m.groups() if g) for m in _HEAD_ZONES.finditer(h)]
    m = _MAIN_START.search(h)
    if m:
        chunk = h[m.start():m.start() + 6000]
        end = re.search(r"</(?:article|main)>|<(?:aside|footer)\b|rel=[\"'](?:prev|next)\b"
                        r"|class=[\"'][^\"']*(?:sidebar|related|comments?|nav-links|post-navigation)",
                        chunk, re.I)
        if end:
            chunk = chunk[:end.start()]
        zones.append(re.sub(r"<[^>]+>", " ", chunk)[:2500])
    return _html.unescape(re.sub(r"<[^>]+>", " ", " ".join(zones)))


# "#6615 Updated  HYPERVISOR  Crimson Desert …": the label, in capitals,
# within a few words after the site's post number
_HYPERVISOR_RE = re.compile(r"#\d{2,7}\b(?:\W+\w+){0,6}?\W+HYPERVISOR\b")


# <h1 class="post-title entry-title">Game (Hypervisor …)</h1>
_TITLE_H1_RE = re.compile(
    r"<h1\b[^>]*class=[\"'][^\"']*\b(?:post-title|entry-title)\b[^\"']*[\"'][^>]*>(.*?)</h1>",
    re.I | re.S)
_PAREN_HV_RE = re.compile(r"\(\s*hypervisor\b[^)]*\)?", re.I)


def title_versions(html_text: str) -> dict:
    """{bucket: highest version} named in the post's own title: its
    <h1 class="…post-title|entry-title…"> heading, else the page <title>
    (the tab title, minus the site name). Empty when neither gives one."""
    import html as _html
    titles = [_html.unescape(re.sub(r"<[^>]+>", " ", m.group(1)))
              for m in _TITLE_H1_RE.finditer(html_text or "")]
    if not titles:
        m = re.search(r"<title[^>]*>(.*?)</title>", html_text or "", re.S | re.I)
        if m:
            t = _html.unescape(re.sub(r"<[^>]+>", " ", m.group(1)))
            # "Game v1.2 Free Download - Site" / "Game v1.2 | Site"
            titles = [re.split(r"\s[|–—-]\s(?=[^|–—-]*$)", t)[0]]
    found = {}
    for t in titles:
        for raw, fmt in find_versions(f"<p>{_html.escape(t)}</p>"):
            if fmt in ("dotted", "plain"):
                cur = found.get(fmt)
                if cur is None or sort_key(raw) > sort_key(cur):
                    found[fmt] = raw
    return found


def detect_hypervisor(html_text: str) -> bool:
    """Does the page flag this release as needing HYPERVISOR privileges?
    Either way a tracker site marks it:
      • the capitalised label within a few words after its "#1234" post
        number ("#6615 Updated  HYPERVISOR  Crimson Desert …") — where the
        page describes itself, not a sidebar listing other games, and not
        the word in passing;
      • "(Hypervisor …)" in the post's own title heading
        (<h1 class="post-title entry-title">Game (Hypervisor Bypass)</h1>).
    Only PC trackers' flags are kept (db.update_version_tracker_result,
    wishlist_tracking.apply_results)."""
    import html as _html
    if _HYPERVISOR_RE.search(" ".join(_page_self_text(html_text).split())):
        return True
    for m in _TITLE_H1_RE.finditer(html_text or ""):
        title = _html.unescape(re.sub(r"<[^>]+>", " ", m.group(1)))
        if _PAREN_HV_RE.search(title):
            return True
    return False


def page_mentions(html_text: str, subtitle: str) -> bool:
    """Does the page call itself this game? The subtitle — whole phrase, or
    at least two thirds of its meaningful words (punctuation, case and
    "&"/"and" ignored) — must appear in the page's title, headings, meta tags
    or the start of its main article."""
    text = _plain_words(_page_self_text(html_text))
    phrase = _plain_words(subtitle)
    if phrase.strip() and phrase in text:
        return True
    words = [w for w in phrase.split() if len(w) >= 3 and w not in _STOP]
    if not words:
        return False
    hits = sum(1 for w in words if f" {w} " in text)
    return hits * 3 >= len(words) * 2


def tracking_names(game) -> list:
    """The names a game is looked up by on formula sites: its matched title
    ("Baldur's Gate 3") and its cleaned folder name ("baldurs gate iii"),
    without duplicates (same slug). The raw folder name only if neither
    exists."""
    out, seen = [], set()
    for key in ("title", "display_name", "folder_name"):
        if key == "folder_name" and out:
            break
        try:
            n = (game[key] or "").strip()
        except (KeyError, IndexError):
            n = ""
        s = slugify_game_name(n) if n else ""
        if s and s not in seen:
            seen.add(s)
            out.append(n)
    return out


# Bump when the way games are looked up changes, so earlier misses are
# retried with the new lookups (2: main title without its subtitle).
TRACKING_LOOKUP_VERSION = 2


def tracking_key(game) -> str:
    """What a "not on this site" result was based on: when this changes (the
    game got matched, renamed, cleaned up better, or the lookups improved)
    it's worth asking again."""
    names = "|".join(sorted(slugify_game_name(n) for n in tracking_names(game)))
    return f"v{TRACKING_LOOKUP_VERSION}:{names}"


def slug_attempts(name: str, preferred: str = "") -> list:
    """Ordered [(slug, style)] to try: the site's preferred numeral style
    first (if it changes anything), then the name as written, then the other
    style. style is "roman"/"arabic" when that slug is a numeral variant."""
    v = numeral_slugs(name)
    order = ([preferred] if preferred in ("roman", "arabic") else []) + ["as_is", "arabic", "roman"]
    out, seen = [], set()
    for style in order:
        slug = v[style]
        if slug and slug not in seen:
            seen.add(slug)
            if slug == v["arabic"] != v["as_is"]:
                tag = "arabic"
            elif slug == v["roman"] != v["as_is"]:
                tag = "roman"
            else:
                # as written: remember its style only if it has numerals at all
                tag = ("roman" if v["arabic"] != v["as_is"]
                       else "arabic" if v["roman"] != v["as_is"] else "")
            out.append((slug, tag))
    return out


# ── URL helpers ───────────────────────────────────────────────────────────────

def build_url(base_url: str, path: str, suffix: str) -> str:
    """
    Construct the full URL to fetch for a tracker.
    Never stores the result — always computed on the fly.
    """
    # base_url has already had its trailing slash stripped at creation time.
    # path may or may not start with '/'; suffix may or may not start with '/'.
    return base_url.rstrip("/") + path + (suffix or "")


def split_url_into_base_and_rest(pasted_url: str) -> tuple[str, str]:
    """
    Split a user-pasted URL into (base_url, rest) for the paste-a-URL flow.

    base_url = scheme + host (no trailing slash, no www.)
    rest     = everything after the host, starting with '/'

    Examples:
      "https://www.pcgamingwiki.com/wiki/Cyberpunk_2077"
        → ("https://pcgamingwiki.com", "/wiki/Cyberpunk_2077")
      "https://steamdb.info/app/730/info/"
        → ("https://steamdb.info", "/app/730/info/")
      "not a url"
        → raises ValueError

    The returned base_url strips 'www.' so it matches the normalization
    used by db._normalize_base_url() and db.get_or_create_version_site_by_base_url().
    """
    pasted_url = pasted_url.strip()
    if not pasted_url:
        raise ValueError("URL is empty")
    parsed = urlparse(pasted_url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(
            f"Not a valid absolute URL: {pasted_url!r} "
            "(must start with http:// or https://)"
        )
    if not parsed.netloc:
        raise ValueError(f"No host found in URL: {pasted_url!r}")

    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]

    base_url = f"{parsed.scheme.lower()}://{host}"
    # rest = path + query + fragment
    rest = parsed.path
    if parsed.query:
        rest += "?" + parsed.query
    if parsed.fragment:
        rest += "#" + parsed.fragment

    if not rest:
        rest = "/"

    return base_url, rest


def validate_url(url: str) -> Optional[str]:
    """
    Return None if url is a valid absolute HTTP/HTTPS URL, else return
    a human-readable error string.  Used by VersionTrackerDialog before
    attempting to parse/create a site from pasted input.
    """
    if not url or not url.strip():
        return "URL is empty"
    try:
        parsed = urlparse(url.strip())
        if parsed.scheme not in ("http", "https"):
            return f"URL must start with http:// or https:// (got {parsed.scheme!r})"
        if not parsed.netloc:
            return "URL has no host"
        return None
    except Exception as e:
        return str(e)


# ── Version extraction ────────────────────────────────────────────────────────

def _strip_html(html: str) -> str:
    """
    Use BeautifulSoup to extract visible text from HTML.
    Falls back to a simple regex strip if bs4 isn't available.
    """
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")
        # Remove script and style tags entirely (their content isn't visible text)
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        for sel in EXCLUDE_SELECTORS:
            for tag in soup.select(sel):
                tag.decompose()
        _drop_firmware_lines(soup)
        return soup.get_text(separator="\n")
    except ImportError:
        log.debug("beautifulsoup4 not installed — falling back to regex HTML strip")
        return re.sub(r"<[^>]+>", " ", html)


def _drop_firmware_lines(soup) -> None:
    """Remove each visual line that mentions firmware: the text from the
    line's start to its end, where a line ends at a <br>, a block element or
    a newline — so "Required Firmware: Base game – v22.1.0" goes even when
    the label is wrapped in <strong>, while the "Update 1.0.1 (v65536)" line
    after the <br> stays."""
    from bs4 import NavigableString

    def cut_string(s, keep_before: bool) -> bool:
        # Trim a text node to the part outside the firmware line. Returns
        # True if the line ended inside this node (stop walking).
        text = str(s)
        if "\n" not in text:
            s.extract()
            return False
        head, _, tail = (text.partition("\n") if not keep_before
                         else text.rpartition("\n"))
        s.replace_with(("\n" + tail) if not keep_before else (head + "\n"))
        return True

    for s in list(soup.find_all(string=_FIRMWARE_RE)):
        if s.parent is None:            # already removed with an earlier line
            continue
        text = str(s)
        lines = text.split("\n")
        hit = [i for i, ln in enumerate(lines) if _FIRMWARE_RE.search(ln)]
        first, last = hit[0], hit[-1]
        before = "\n".join(lines[:first])
        after = "\n".join(lines[last + 1:])
        # Climb out of inline wrappers so siblings of <strong>Firmware:</strong>
        # (the value text) are on the same line.
        node = s
        while node.parent is not None and node.parent.name in _INLINE_TAGS:
            node = node.parent
        starts_line = first > 0
        ends_line = last < len(lines) - 1
        # Walk backwards to the line start
        if not starts_line:
            prev = node.previous_sibling
            while prev is not None:
                p = prev.previous_sibling
                if isinstance(prev, NavigableString):
                    if cut_string(prev, keep_before=True):
                        break
                elif prev.name in _INLINE_TAGS:
                    prev.extract()
                else:
                    break
                prev = p
        # ...and forwards to the line end
        if not ends_line:
            nxt = node.next_sibling
            while nxt is not None:
                n = nxt.next_sibling
                if isinstance(nxt, NavigableString):
                    if cut_string(nxt, keep_before=False):
                        break
                elif nxt.name in _INLINE_TAGS:
                    nxt.extract()
                else:
                    break
                nxt = n
        rest = (before + "\n" if starts_line else "") + ("\n" + after if ends_line else "")
        if node is s:
            s.replace_with(rest) if rest else s.extract()
        else:
            node.replace_with(rest) if rest else node.extract()


def _filter_lines(text: str) -> list[str]:
    """
    Split text into lines, strip each, and remove lines that contain
    EXCLUDE_KEYWORDS — the primary false-positive suppression mechanism.
    Also strips lines that are pure whitespace or very short (< 3 chars).
    """
    lines = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if len(line) < 3:
            continue
        if _EXCLUDE_RE.search(line):
            continue
        lines.append(line)
    return lines


def _looks_like_date(raw: str) -> bool:
    """
    True if a dotted-shaped 3-segment string is actually a plausible
    DD.MM.YYYY calendar date rather than a semantic version — e.g.
    "21.08.2023" (a date) vs "2.11.0" (a version). Used to keep the
    generic bare-dotted pattern from double-counting a date match into
    the "dotted" bucket when the dedicated date pattern already claims it.
    """
    parts = raw.split(".")
    if len(parts) != 3:
        return False
    day, month, year = parts
    if not (day.isdigit() and month.isdigit() and year.isdigit()):
        return False
    if len(year) != 4:
        return False
    d, m, y = int(day), int(month), int(year)
    return 1 <= d <= 31 and 1 <= m <= 12 and 1900 <= y <= 2099


def find_versions(html_text: str) -> list[tuple[str, str]]:
    """
    Extract all version strings from an HTML page.

    Pipeline:
      1. Strip HTML → visible text (BeautifulSoup if available, regex fallback)
      2. Split into lines, filter EXCLUDE_KEYWORDS lines
      3. Apply VERSION_PATTERNS to each line
      4. Deduplicate (preserve first occurrence of each raw string)

    A date-shaped 3-segment match (see _looks_like_date()) is excluded from
    the "dotted" bucket even if the generic bare-dotted pattern would also
    match it — it belongs in "date" only, never both, since the two buckets
    use incompatible comparison logic (semver-style vs. chronological).

    Returns list of (raw_version_string, format_bucket) tuples,
    in order of first appearance.
    """
    text  = _strip_html(html_text)
    text  = _SPLIT_RANGE_RE.sub(r"\1 \2 ", _SPLIT_UNIT_RE.sub(r"\1 ", text))
    lines = _filter_lines(text)
    seen: set[str] = set()
    results: list[tuple[str, str]] = []
    codes: list[str] = []
    weak: set[str] = set()       # dotted values only ever seen as bare numbers
    has_strong = False

    for line in lines:
        for pattern, fmt in VERSION_PATTERNS:
            for m in pattern.finditer(line):
                raw = m.group(1).strip()
                if not raw:
                    continue
                if fmt == "dotted" and _looks_like_date(raw):
                    continue
                if fmt == "dotted" and _UNIT_AFTER_RE.match(line, m.end(1)):
                    continue
                if (pattern is _BARE_DOTTED_RE
                        and _RANGE_UNIT_AFTER_RE.match(line, m.end(1))):
                    continue
                if fmt in ("dotted", "plain") and _TOOL_BEFORE_RE.search(
                        line[max(0, m.start(1) - 60):m.start(1)]):
                    continue
                if fmt == "dotted" and pattern is not _BARE_DOTTED_RE:
                    has_strong = True
                    weak.discard(raw)    # seen bare earlier, labelled now
                if raw in seen:
                    continue
                if pattern is _BARE_DOTTED_RE:
                    weak.add(raw)
                if pattern is _SWITCH_UPDATE_RE:
                    # Any "v" + 5+ digits may also be a release code — some
                    # sites write "v302256-17280" for Steam version
                    # 1.0302256. db.resolve_version_code() matches these
                    # against the game's SteamDB-linked versions later.
                    if raw not in codes:
                        codes.append(raw)
                    if int(raw) % 65536:
                        continue
                seen.add(raw)
                results.append((raw, fmt))

    if has_strong and weak:
        results = [r for r in results if not (r[1] == "dotted" and r[0] in weak)]
    results.extend((c, "code") for c in codes)
    return results


def classify(raw: str) -> str:
    """
    Return "dotted" or "plain" for a version string.
    "dotted" = contains at least one dot (semantic version shape).
    "plain"  = no dots (build number / long integer shape).
    """
    return "dotted" if "." in raw else "plain"


def sort_key(raw: str) -> tuple:
    """
    Return a comparable tuple for ordering version strings within their bucket.

    For dotted versions:  each segment as an integer, with non-numeric segments
      converted to 0 and appended at the end as a string for tie-breaking.
      "1.0.4"   → (1, 0, 4)
      "1.0.4-rc1" → (1, 0, 4)   (suffix stripped for numeric comparison)
      "2.11.0"  → (2, 11, 0)
      "v1.2"    → (1, 2)

    For plain versions: the string as a zero-padded integer (if numeric) so
      "Build 11442480" and "11442480" both sort as integers.
      Non-numeric plain versions sort lexicographically.

    Deliberately avoids cross-bucket comparison — callers always compare
    within one bucket, never dotted vs. plain.
    """
    if not raw:
        return (0,)

    # Strip leading 'v' prefix
    s = raw.lstrip("vV")

    if "." in s:
        # Dotted: split on dots, strip trailing label suffix
        # "1.0.4-rc1" → ["1", "0", "4-rc1"] → strip after dash/space
        parts = re.split(r"\.", s)
        nums = []
        for part in parts:
            # Take only the numeric prefix of each segment
            m = re.match(r"(\d+)", part)
            nums.append(int(m.group(1)) if m else 0)
        return tuple(nums)
    else:
        # Plain: try pure integer
        m = re.match(r"(\d+)", s)
        if m:
            return (int(m.group(1)),)
        return (s,)


def date_sort_key(raw: str) -> tuple:
    """
    Return a comparable (year, month, day) tuple for a DD.MM.YYYY date
    version string — chronological ordering, deliberately NOT the same
    logic as sort_key(). A plain numeric-tuple compare of "14.08.2023" as
    if it were dotted would sort by day first (14 vs 21) and get the order
    completely wrong; this reorders to (year, month, day) so comparisons
    are actually chronological.
    Returns (0, 0, 0) for anything that doesn't parse as DD.MM.YYYY, so a
    malformed value always sorts lowest rather than raising.
    """
    parts = raw.split(".")
    if len(parts) != 3:
        return (0, 0, 0)
    day, month, year = parts
    if not (day.isdigit() and month.isdigit() and year.isdigit()):
        return (0, 0, 0)
    return (int(year), int(month), int(day))


def highest_per_format(matches: list[tuple[str, str]]) -> dict[str, str]:
    """
    Given a list of (raw_str, format_bucket) tuples from find_versions(),
    return the highest version per bucket.

    Returns dict with keys "dotted", "plain", and "date" (any may be None
    if no match of that type was found):
        {"dotted": "2.11.0", "plain": None, "date": None}

    "date" is compared using date_sort_key() (chronological), not sort_key()
    (which "dotted" and "plain" use) — the two are intentionally different,
    non-interchangeable comparison schemes.
    """
    best: dict[str, Optional[str]] = {"dotted": None, "plain": None, "date": None}

    for raw, fmt in matches:
        if fmt not in best:
            continue
        current_best = best[fmt]
        if current_best is None:
            best[fmt] = raw
        else:
            try:
                key_fn = date_sort_key if fmt == "date" else sort_key
                if key_fn(raw) > key_fn(current_best):
                    best[fmt] = raw
            except TypeError:
                # Incomparable types (mixed str/int tuple) — keep current
                pass

    return best


# ── Main check function ───────────────────────────────────────────────────────

def _page_slug(url: str) -> str:
    """Last part of a page address, as words: ".../ys-viii-lacrimosa-of-dana/"
    → "ys viii lacrimosa of dana" (query, fragment and .html dropped)."""
    from urllib.parse import urlsplit
    path = urlsplit(url or "").path.rstrip("/")
    last = path.rsplit("/", 1)[-1]
    last = re.sub(r"\.(html?|php|aspx?)$", "", last, flags=re.I)
    return re.sub(r"[-_+]+", " ", last)


def _redirected_to_other_sequel(asked: str, landed: str) -> bool:
    """The page asked for named one game, the page landed on names another
    sequel of it (different or added number)."""
    want, got = _page_slug(asked), _page_slug(landed)
    if not want or not got or want == got:
        return False
    from catalog import gamematch
    return gamematch.sequel_mismatch(want, got)


# Words a site tacks onto the END of its page addresses that aren't part of
# the game's name: "/thief-the-dark-project-remastered-download-free/"
_SLUG_FILLER = frozenset({
    "download", "downloads", "free", "full", "version", "pc", "game", "games",
    "torrent", "repack", "crack", "cracked", "iso", "windows", "win", "for",
    "latest", "setup", "direct", "link", "links", "gog", "steam", "rip",
    "multi", "multi2", "multi3", "multi4", "multi5", "multi6", "multi7", "multi8",
    "multi9", "multi10", "multi11", "multi12", "dlc", "dlcs", "all", "and",
    "with", "plus", "updates", "update", "online", "offline", "highly",
    "compressed", "portable", "fitgirl", "dodi", "elamigos"})


def _redirected_to_other_title(asked: str, landed: str) -> bool:
    """The page landed on names a different title than the one asked for —
    any extra or different words, not just another sequel number
    ("/divinity" → "/divinity-original-sin-enhanced-edition/"). Edition words
    and numeral spelling don't count ("-deluxe-edition", ii = 2), nor do
    download-site words added after the full title ("-download-free")."""
    want, got = _page_slug(asked), _page_slug(landed)
    if not want or not got or want == got:
        return False
    from catalog import gamematch
    target = gamematch._match_tokens(want, False)
    words = got.split()
    # drop trailing filler words one at a time; the same title at any point
    # means it's this game. Only filler is ever dropped, never a title word.
    while True:
        if gamematch._match_tokens(" ".join(words), False) == target:
            return False
        if len(words) > 1 and words[-1].lower() in _SLUG_FILLER:
            words.pop()
            continue
        return True


def read_response(resp) -> bytes:
    """Bound the decompressed body of a streaming tracker or feed response."""
    body = bytearray()
    try:
        for chunk in resp.iter_content(chunk_size=65536):
            if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                raise ValueError(f"Response exceeded {MAX_RESPONSE_BYTES // 1024 // 1024} MB cap")
            body.extend(chunk)
        return bytes(body)
    finally:
        resp.close()


def _shared_result(data, url):
    """Persist only parsed version fields. No addresses, response bodies or redirect errors."""
    if data.get("status") not in ("ok", "no_match"):
        return None
    versions = {k: data.get(k) for k in ("dotted_version", "plain_version", "date_version")}
    codes = data.get("version_codes", [])
    if (not isinstance(codes, list) or len(codes) > 1000
            or any(v is not None and (not isinstance(v, str) or len(v) > 128)
                   for v in (*versions.values(), *codes))):
        return None
    result = dict(versions, status=data["status"], source_url=url, error_msg=None)
    for field in ("hypervisor", "page_found"):
        if field in data:
            result[field] = data[field] is True
    if "version_codes" in data:
        result["version_codes"] = codes
    return result


def check_tracker(tracker_row, is_formula_site: bool = False,
                  must_mention: Optional[str] = None, strict: bool = False) -> dict:
    import db
    from storage import network_cache
    try:
        url = tracker_row["source_url"]
    except (KeyError, TypeError):
        return _check_tracker(tracker_row, is_formula_site, must_mention, strict)
    try:
        with network_cache.slot("trackers", [url, is_formula_site, must_mention, strict]) as record:
            if record is not None:
                try:
                    hours = max(1, int(db.get_setting("version_check_interval_hours", "24")))
                except ValueError:
                    hours = 24
                if record.fresh(min(24, hours) * 3600):
                    cached = _shared_result(record.data, url)
                    if cached:
                        return cached
            result = _check_tracker(tracker_row, is_formula_site, must_mention, strict)
            if record is not None and (public := _shared_result(result, url)):
                public.pop("source_url")
                record.write(public)
            return result
    except (OSError, ValueError):
        return dict(status="error", source_url=url, error_msg="Shared tracker cache unavailable",
                    dotted_version=None, plain_version=None, date_version=None)


def _check_tracker(tracker_row, is_formula_site: bool = False,
                  must_mention: Optional[str] = None, strict: bool = False) -> dict:
    """
    Fetch the tracker's source URL and extract the current version.

    strict: a redirect to ANY differently named page counts as a different
    game (wishlist lookups — the title is typed in full, so the site's
    closest guess is never right), not only one to another sequel.

    must_mention: a page found by a shortened name (subtitle dropped, see
    subtitle_split) only counts if it mentions that subtitle — otherwise it's
    'no_match' (it may be a different game: "Final Fantasy VII" for
    "Final Fantasy VII: Remake").

    tracker_row must expose: source_url (precomputed), id, last_status.
    Compute source_url as base_url + path + suffix — pass the joined row
    from db.get_trackers_for_game() or db.get_all_trackers(), which already
    includes this as a computed column.

    is_formula_site:
        True  → a 404 is treated as 'no_match' (auto-guessed slug may not exist)
        False → a 404 is treated as 'error' (user confirmed the URL at some point)

    Returns CheckResult dict:
        {
            "status":         "ok" | "no_match" | "error",
            "dotted_version": str | None,
            "plain_version":  str | None,
            "date_version":   str | None,
            "error_msg":      str | None,
            "source_url":     str,
        }
    """
    try:
        source_url = tracker_row["source_url"]
    except (KeyError, TypeError) as e:
        return {
            "status":         "error",
            "dotted_version": None,
            "plain_version":  None,
            "date_version":   None,
            "error_msg":      f"tracker_row missing source_url: {e}",
            "source_url":     "",
        }

    result_base = {
        "dotted_version": None,
        "plain_version":  None,
        "date_version":   None,
        "source_url":     source_url,
    }

    # ── Fetch ─────────────────────────────────────────────────────────────────
    try:
        request_pacing.wait_turn(source_url)     # per-website gap, all threads
        resp = SESSION.get(source_url, timeout=TIMEOUT_SECONDS, stream=True)
    except requests.exceptions.Timeout:
        log.warning("[VERSION] Timeout fetching %s", source_url)
        return {**result_base, "status": "error",
                "error_msg": "Request timed out"}
    except requests.exceptions.RequestException as e:
        log.warning("[VERSION] Network error fetching %s: %s", source_url, e)
        return {**result_base, "status": "error",
                "error_msg": f"Network error: {e}"}

    # ── HTTP status classification ────────────────────────────────────────────
    if resp.status_code == 404:
        resp.close()
        status = "no_match" if is_formula_site else "error"
        log.info("[VERSION] 404 for %s → %s", source_url, status)
        return {**result_base, "status": status,
                "error_msg": "HTTP 404 Not Found"}

    if resp.status_code != 200:
        resp.close()
        log.warning("[VERSION] HTTP %d for %s", resp.status_code, source_url)
        return {**result_base, "status": "error",
                "error_msg": f"HTTP {resp.status_code}"}

    # ── Redirected to a different game? ───────────────────────────────────────
    # WordPress sites answer a missing page by redirecting to their closest
    # guess, so /ys-vii lands on /ys-viii-lacrimosa-of-dana/ — that page's
    # version is not this game's.
    if resp.history and (_redirected_to_other_sequel(source_url, resp.url)
                         or (strict and _redirected_to_other_title(source_url, resp.url))):
        resp.close()
        status = "no_match" if is_formula_site else "error"
        log.info("[VERSION] %s redirected to %s — a different game → %s",
                 source_url, resp.url, status)
        return {**result_base, "status": status,
                "error_msg": f"The site sent this to a different game's page: {resp.url}"}

    # ── Read with size cap ────────────────────────────────────────────────────
    try:
        body_bytes = read_response(resp)
    except (requests.exceptions.RequestException, ValueError) as e:
        log.warning("[VERSION] Read error for %s: %s", source_url, e)
        return {**result_base, "status": "error",
                "error_msg": f"Read error: {e}"}

    # ── Decode ────────────────────────────────────────────────────────────────
    try:
        encoding = resp.encoding or "utf-8"
        html_text = body_bytes.decode(encoding, errors="replace")
    except Exception as e:
        log.warning("[VERSION] Decode error for %s: %s", source_url, e)
        return {**result_base, "status": "error",
                "error_msg": f"Decode error: {e}"}

    if must_mention and not page_mentions(html_text, must_mention):
        log.info("[VERSION] %s doesn't mention '%s' — not this game (no_match)",
                 source_url, must_mention)
        return {**result_base, "status": "no_match", "error_msg": None}

    # ── Parse ─────────────────────────────────────────────────────────────────
    matches = find_versions(html_text)
    best    = highest_per_format(matches)
    # The post's own title names the release ("#7266 HYPERVISOR Game v1.0.1.0
    # + 3 DLCs"): where it gives a version, that's the one — a higher number
    # elsewhere on the page belongs to something else (a bundled script, an
    # old update note).
    titled = title_versions(html_text)
    for fmt in ("dotted", "plain"):
        if titled.get(fmt) and titled[fmt] != best.get(fmt):
            log.info("[VERSION] %s → %s from the post title: %s (page's highest: %s)",
                     source_url, fmt, titled[fmt], best.get(fmt))
            best[fmt] = titled[fmt]

    dotted = best.get("dotted")
    plain  = best.get("plain")
    date   = best.get("date")
    codes  = [raw for raw, fmt in matches if fmt == "code"]

    if dotted or plain or date or codes:
        log.info("[VERSION] %s → dotted=%s plain=%s date=%s codes=%s",
                 source_url, dotted, plain, date, codes or "-")
        hv = detect_hypervisor(html_text)
        if hv:
            log.info("[VERSION] %s → HYPERVISOR", source_url)
        return {
            **result_base,
            "status":         "ok",
            "dotted_version": dotted,
            "plain_version":  plain,
            "date_version":   date,
            "version_codes":  codes,
            "hypervisor":     hv,
            "error_msg":      None,
        }
    else:
        # The game's page is there (it passed the title/redirect checks),
        # it just doesn't say which version. Still no_match for library
        # trackers (stored versions are kept); page_found lets the wishlist
        # list the page anyway, as "?".
        log.info("[VERSION] %s → no version found (no_match, page found)", source_url)
        return {**result_base, "status": "no_match", "error_msg": None,
                "page_found": True, "hypervisor": detect_hypervisor(html_text)}


