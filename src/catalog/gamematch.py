"""
gamematch.py — shared helpers for matching a VaultPlay game to an entry in an
outside metadata database (IGDB, RAWG): title normalisation and the mapping
from a library category folder ("PS2", "3ds", "Switch"…) to each service's
notion of a platform.

Platform IDs / names below were written from memory of IGDB's and RAWG's
platform lists, NOT checked against the live APIs (no network access when
this was written). They are all in the one PLATFORMS table so a wrong entry
is a one-line fix — and every caller falls back to an unfiltered search when
a platform-filtered one finds nothing, so a wrong ID costs accuracy, never a
missing result. "PC" is intentionally not mapped: PC games are searched
unfiltered (Windows/DOS/Mac/Linux releases are too varied to filter on).
"""

import re
import unicodedata
from functools import lru_cache
from typing import Optional

# canonical key -> {"igdb": IGDB platform id, "rawg": [acceptable RAWG platform names]}
PLATFORMS = {
    "ps1":       {"igdb": 7,   "rawg": ["PlayStation"]},
    "ps2":       {"igdb": 8,   "rawg": ["PlayStation 2"]},
    "ps3":       {"igdb": 9,   "rawg": ["PlayStation 3"]},
    "ps4":       {"igdb": 48,  "rawg": ["PlayStation 4"]},
    "ps5":       {"igdb": 167, "rawg": ["PlayStation 5"]},
    "psp":       {"igdb": 38,  "rawg": ["PSP"]},
    "vita":      {"igdb": 46,  "rawg": ["PS Vita"]},
    "3ds":       {"igdb": 37,  "rawg": ["Nintendo 3DS"]},
    "nds":       {"igdb": 20,  "rawg": ["Nintendo DS"]},
    "switch":    {"igdb": 130, "rawg": ["Nintendo Switch"]},
    "gamecube":  {"igdb": 21,  "rawg": ["GameCube"]},
    "wii":       {"igdb": 5,   "rawg": ["Wii"]},
    "wiiu":      {"igdb": 41,  "rawg": ["Wii U"]},
    "n64":       {"igdb": 4,   "rawg": ["Nintendo 64"]},
    "snes":      {"igdb": 19,  "rawg": ["SNES"]},
    "nes":       {"igdb": 18,  "rawg": ["NES"]},
    "gba":       {"igdb": 24,  "rawg": ["Game Boy Advance"]},
    "gb":        {"igdb": 33,  "rawg": ["Game Boy"]},
    "gbc":       {"igdb": 22,  "rawg": ["Game Boy Color"]},
    "genesis":   {"igdb": 29,  "rawg": ["Genesis", "SEGA Genesis", "SEGA Mega Drive"]},
    "dreamcast": {"igdb": 23,  "rawg": ["Dreamcast", "SEGA Dreamcast"]},
    "saturn":    {"igdb": 32,  "rawg": ["SEGA Saturn", "Saturn"]},
    "xbox":      {"igdb": 11,  "rawg": ["Xbox"]},
    "x360":      {"igdb": 12,  "rawg": ["Xbox 360"]},
    "xone":      {"igdb": 49,  "rawg": ["Xbox One"]},
    "xseries":   {"igdb": 169, "rawg": ["Xbox Series S/X"]},
}

# normalised category-folder spellings -> canonical key
_ALIASES = {
    "ps1": "ps1", "psx": "ps1", "psone": "ps1", "playstation": "ps1", "playstation1": "ps1",
    "ps2": "ps2", "playstation2": "ps2",
    "ps3": "ps3", "playstation3": "ps3",
    "ps4": "ps4", "playstation4": "ps4",
    "ps5": "ps5", "playstation5": "ps5",
    "psp": "psp", "playstationportable": "psp",
    "vita": "vita", "psvita": "vita", "playstationvita": "vita",
    "3ds": "3ds", "n3ds": "3ds", "nintendo3ds": "3ds",
    "ds": "nds", "nds": "nds", "nintendods": "nds",
    "switch": "switch", "nsw": "switch", "nintendoswitch": "switch",
    "gamecube": "gamecube", "gc": "gamecube", "ngc": "gamecube", "nintendogamecube": "gamecube",
    "wii": "wii", "wiiu": "wiiu",
    "n64": "n64", "nintendo64": "n64",
    "snes": "snes", "sfc": "snes", "supernintendo": "snes",
    "nes": "nes", "famicom": "nes",
    "gba": "gba", "gameboyadvance": "gba",
    "gb": "gb", "gameboy": "gb",
    "gbc": "gbc", "gameboycolor": "gbc",
    "genesis": "genesis", "megadrive": "genesis", "segagenesis": "genesis",
    "dreamcast": "dreamcast", "dc": "dreamcast",
    "saturn": "saturn", "segasaturn": "saturn",
    "xbox": "xbox", "originalxbox": "xbox",
    "xbox360": "x360", "x360": "x360",
    "xboxone": "xone", "xone": "xone",
    "xboxseries": "xseries", "xboxseriesx": "xseries", "xboxseriess": "xseries",
    "xboxseriesxs": "xseries", "xboxseriessx": "xseries", "seriesx": "xseries",
    "seriesxs": "xseries", "xsx": "xseries", "xss": "xseries", "xbsx": "xseries",
}

_EDITION_WORDS = {
    "edition", "goty", "remastered", "remaster", "definitive", "complete",
    "deluxe", "ultimate", "enhanced", "gold", "anniversary", "hd",
}


def fold_accents(t: str) -> str:
    """"Pokémon" → "Pokemon": letters with accents compare as their plain
    letter (otherwise "é" splits the word in two)."""
    return "".join(c for c in unicodedata.normalize("NFD", t or "")
                   if not unicodedata.combining(c))


def norm_title(t: str, keep_editions: bool = False) -> str:
    """Loose comparison key: lowercase, accents folded, drop (..)/[..] tags,
    '&'→'and', punctuation out, leading 'the' and edition words ('GOTY',
    'Remastered'…) out unless keep_editions. Two titles that normalise equal
    are treated as the same game."""
    t = fold_accents(t).lower()
    t = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", t)
    t = t.replace("&", " and ").replace("game of the year", " ")
    t = re.sub(r"[^a-z0-9]+", " ", t).strip()
    words = [w for w in t.split() if keep_editions or w not in _EDITION_WORDS]
    if words and words[0] == "the":
        words = words[1:]
    return " ".join(words)


# Roman numerals → digits for cross-platform grouping, so "Final Fantasy IX",
# "Final Fantasy 9" and "Final Fantasy X"/"Final Fantasy 10" all line up.
# Any valid roman numeral (I … MMMCMXCIX), single letters included.
_ROMAN_RE = re.compile(
    r"(m{0,3})(cm|cd|d?c{0,3})(xc|xl|l?x{0,3})(ix|iv|v?i{0,3})")


def _roman_value(w: str) -> int:
    """Value of a roman-numeral token, or 0 if it isn't one."""
    m = _ROMAN_RE.fullmatch(w)
    if not w or not m:
        return 0
    thousands, hundreds, tens, ones = m.groups()
    def part(s, one, five, ten):
        if s == one + ten: return 9
        if s == one + five: return 4
        n = 5 if s.startswith(five) else 0
        return n + s.count(one)
    return (1000 * len(thousands) + 100 * part(hundreds, "c", "d", "m")
            + 10 * part(tens, "x", "l", "c") + part(ones, "i", "v", "x"))


# Games whose title really contains a roman numeral that is NOT a sequel
# number, so it must stay as the letter instead of becoming a digit
# ("Mega Man X" is the X series, not "Mega Man 10"). Normal behaviour is for
# roman and arabic numerals to group together; ADD A TITLE HERE ONLY when two
# genuinely different games would otherwise be merged. Matched anywhere in a
# title, ignoring case, punctuation and "(USA)"-style tags.
# ONLY USE ROMAN NUMERALS, NOT NUMERIC NUMBERS
ROMAN_EXCEPTIONS = [
    "Mega Man X",
]


def _exception_phrases() -> list:
    return [tuple(norm_title(p).split()) for p in ROMAN_EXCEPTIONS if p]


def group_key(t: str, keep_editions: bool = False) -> str:
    """Key used to recognise the SAME game on different platforms (the PC and
    PS1 copies of Final Fantasy IX). norm_title() plus roman→arabic numerals,
    except inside the titles listed in ROMAN_EXCEPTIONS."""
    words = norm_title(t, keep_editions).split()
    keep = set()                      # word positions inside an exception title
    for phrase in _exception_phrases():
        n = len(phrase)
        for i in range(len(words) - n + 1):
            if tuple(words[i:i + n]) == phrase:
                keep.update(range(i, i + n))
    return " ".join(w if i in keep else str(_roman_value(w) or w)
                    for i, w in enumerate(words))


def platform_key(category: Optional[str]) -> Optional[str]:
    """Library category folder name → canonical platform key, or None
    ("PC", unknown folders, blank)."""
    if not category:
        return None
    return _ALIASES.get(re.sub(r"[^a-z0-9]+", "", category.lower()))


def igdb_platform_id(category: Optional[str]) -> Optional[int]:
    key = platform_key(category)
    return PLATFORMS[key]["igdb"] if key else None


def rawg_platform_names(category: Optional[str]) -> list:
    key = platform_key(category)
    return list(PLATFORMS[key]["rawg"]) if key else []


# ── Picking the right search result ───────────────────────────────────────────
# SteamGridDB, Steam store search and IGDB all return several results for a
# name; taking the first one turned "Baldurs Gate Dark Alliance" into Dark
# Alliance II and "command and conquer generals" into "Command & Conquer and
# The Covert Operations". These score each result against the name instead.

MATCH_THRESHOLD = 0.75   # below this a result is treated as "no match"


# Words that label a release rather than name the game: ignored in one of the
# two comparisons title_match_score() makes ("Pokémon HeartGold Version").
_RELEASE_WORDS = _EDITION_WORDS | {"version"}


# Spelled-out sequel numbers: "Ys SEVEN" is "Ys VII" is "Ys 7".
_NUMBER_WORDS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve "
    "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
_NUMBER_NAMES = {v: k for k, v in _NUMBER_WORDS.items()}


def _match_tokens(t: str, keep_editions: bool = True) -> list:
    """group_key() words, with apostrophes removed first so "Baldur's"
    and "Baldurs" agree (group_key alone would make "baldur s"), and number
    words after the first as digits ("Ys Seven" → "ys 7", like "VII" → "7"). With keep_editions
    False, release words ("Gold Edition", "Version") go too."""
    t = re.sub(r"['’`]", "", t or "")
    words = group_key(t, keep_editions=True).split()
    # not the first word: "Two Worlds", "Seven Kingdoms" are names, not numbers
    words = words[:1] + [_NUMBER_WORDS.get(w, w) for w in words[1:]]
    if not keep_editions:
        words = [w for w in words if w not in _RELEASE_WORDS]
    return words


def _merge_compounds(a: list, b: list) -> list:
    """Join neighbouring words of `a` that form one word of `b`:
    ["heart", "gold"] vs ["heartgold"] → ["heartgold"]."""
    bs, out, i = set(b), [], 0
    while i < len(a):
        if i + 1 < len(a) and a[i] + a[i + 1] in bs and a[i] not in bs:
            out.append(a[i] + a[i + 1])
            i += 2
        else:
            out.append(a[i])
            i += 1
    return out


def _contains_run(c: list, q: list) -> bool:
    """True if q appears in c as consecutive words, in order."""
    n = len(q)
    return any(c[i:i + n] == q for i in range(len(c) - n + 1))


def _expand_acronyms(q: list, c: list) -> list:
    """Replace a query word that spells the initials of consecutive result
    words with those words: "gta 5" vs "grand theft auto 5"."""
    out = []
    for w in q:
        if len(w) >= 2 and w.isalpha() and w not in c:
            for i in range(len(c) - len(w) + 1):
                if "".join(x[0] for x in c[i:i + len(w)]) == w:
                    out.extend(c[i:i + len(w)])
                    break
            else:
                out.append(w)
        else:
            out.append(w)
    return out


def _token_score(q: list, c: list) -> float:
    if not q or not c:
        return 0.0
    q = _merge_compounds(q, c)
    c = _merge_compounds(c, q)
    if q == c:
        return 1.0
    q = _expand_acronyms(q, c)
    if q == c:
        return 1.0
    qs, cs = set(q), set(c)
    common = len(qs & cs)
    dice = 2 * common / (len(qs) + len(cs))
    if common == len(qs) and _contains_run(c, q):
        score = max(dice, 0.9)         # the name, plus a subtitle/edition around it
    elif common == len(qs):
        score = 0.85 * dice            # words inserted INTO the name: another game
    else:
        score = 0.85 * (common / len(qs)) * dice ** 0.5
        score = max(score, dice * 0.9)
    nums_q = {w for w in qs if w.isdigit()}
    nums_c = {w for w in cs if w.isdigit()}
    if nums_q != nums_c:
        score *= 0.3
    return score


def title_match_score(query: str, candidate: str) -> float:
    """0..1 — how well a search result's title fits the name searched for.
      1.0   same title (ignoring case, accents, punctuation, '&'/'and',
            III/3, "Heart Gold"/"HeartGold")
      0.95  same once release words are ignored ('Deluxe Edition',
            'Version', 'Gold')
      ~0.9  the name with a subtitle around it ("Witcher 3" → "The
            Witcher 3: Wild Hunt")
      lower partial overlap, or words inserted into the name ("Pokemon X"
            vs "Pokemon Ancestral X")
    A different sequel number on either side cuts the score hard, so
    "Dark Alliance" never picks "Dark Alliance II"."""
    qf, cf = _match_tokens(query), _match_tokens(candidate)
    full = _token_score(qf, cf)
    # Ignoring release words may not throw away a word that tells two games
    # apart: "Pokemon Gold" mustn't fit "Pokémon Silver Version". It counts
    # only if the name's release words are in the result too, or the result
    # adds nothing but release words ("… Deluxe Edition" → "…").
    q_rel = {w for w in qf if w in _RELEASE_WORDS}
    extra = set(_merge_compounds(cf, qf)) - set(_merge_compounds(qf, cf))
    if q_rel <= set(cf) or extra <= _RELEASE_WORDS:
        core = 0.95 * _token_score(_match_tokens(query, False),
                                   _match_tokens(candidate, False))
    else:
        core = 0.0
    return round(max(full, core), 3)


# ── Release year ──────────────────────────────────────────────────────────────
# "Dead Space (2008)" vs "Dead Space (2023)": same name, different games. A
# year in the folder/archive name picks between results that fit the name
# equally well.

_YEAR = r"(19[7-9]\d|20[0-4]\d)"
_PAREN_YEAR_RE = re.compile(r"[\(\[]\s*" + _YEAR + r"\s*[\)\]]")
_TRAILING_YEAR_RE = re.compile(r"(?:^|[\s._\-])" + _YEAR + r"\s*$")


def name_year(text: str) -> Optional[int]:
    """A release year written in a folder/file name: "Dead Space (2008)",
    "prey(2017)-(65935)", "Dead.Space.2008-RELOADED" → 2008 / 2017 / 2008.
    (A trailing number like "Battlefield 1942" is read too, but it's only
    ever a tie-breaker, so a title that merely ends in a number is safe.)"""
    if not text:
        return None
    m = _PAREN_YEAR_RE.search(text)
    if m:
        return int(m.group(1))
    try:
        from library import scanner
        cleaned = scanner.clean_folder_name(text)
    except Exception:
        cleaned = text
    m = _TRAILING_YEAR_RE.search(cleaned or "")
    return int(m.group(1)) if m else None


def _strip_paren_year(name: str) -> str:
    """"Dead Space (2008)" → "Dead Space" — a site's own disambiguation, not
    part of the title, so it doesn't count against the match."""
    return _PAREN_YEAR_RE.sub("", name or "").strip()


def _paren_year(name: str) -> Optional[int]:
    m = _PAREN_YEAR_RE.search(name or "")
    return int(m.group(1)) if m else None


_EXTRAS = re.compile(
    r"\b(soundtrack|original score|ost|demo|playtest|dedicated server|art ?book|"
    r"season pass|expansion pass|dlc|benchmark|test server|mod tools|level editor)\b", re.I)


def unexpected_extra(query, candidate):
    """A store supplement is only eligible when the requested title names it."""
    requested = set(_EXTRAS.findall((query or "").casefold()))
    return bool(set(_EXTRAS.findall((candidate or "").casefold())) - requested)


def year_conflict(hint, date, title=""):
    # A store can list the date of a much later PC port of an older edition.
    edition = _paren_year(title)
    if hint and edition:
        return abs(hint - edition) > 1
    match = re.search(r"\b" + _YEAR + r"\b", str(date or ""))
    return bool(hint and match and abs(hint - int(match[1])) > 1)


def best_title_match(query, items, name=lambda x: x, threshold: float = MATCH_THRESHOLD,
                     year: Optional[int] = None, year_of=None):
    """(item, score) for the item whose name(item) best fits `query` (a
    string, or several names to try — the highest score counts), or
    (None, best_score) if none reaches `threshold`. Ties keep the earlier
    item (the search service's own ranking) — unless `year` is given: then
    among the items that fit the name as well as the best one (within 0.02),
    prefer an exact year, then a regional release within one year. year_of(item)
    gives an item's release year; by default a "(2008)" in its name."""
    queries = [query] if isinstance(query, str) else [x for x in query if x]
    scored = []
    for it in items:
        nm = _strip_paren_year(name(it) or "")
        s = max((title_match_score(qq, nm) for qq in queries
                 if not unexpected_extra(qq, nm)), default=0.0)
        scored.append((s, it))
    best, best_score = None, 0.0
    for s, it in scored:
        if s > best_score:
            best, best_score = it, s
    if best_score < threshold:
        return None, best_score
    if year and sum(s >= max(threshold, best_score - 0.02) for s, _ in scored) > 1:
        get_year = year_of or (lambda it: _paren_year(name(it) or ""))
        regional = None
        for s, it in scored:
            if s < max(threshold, best_score - 0.02):
                continue
            try:
                y = _paren_year(name(it) or "") or get_year(it)
                delta = abs(int(y) - int(year))
            except (TypeError, ValueError, OverflowError, OSError):
                continue
            if delta == 0:
                return it, s
            if delta == 1 and regional is None:
                regional = it, s
        if regional:
            return regional
    return best, best_score


def search_name_variants(name: str) -> list:
    """Names to search for, most specific first: as cleaned, then without
    edition words ("... Deluxe Edition" → "..."), then with 'and' as '&'."""
    stripped = re.sub(r"\s*\bgame of the year\b", "", name or "", flags=re.I)
    # "Director's Cut" / "Final Cut" are editions too ("Assassin's Creed -
    # Directors Cut" → "Assassin's Creed")
    stripped = re.sub(r"\s*[-:\u2013]?\s*\b(?:director'?s|directors\u2019|final)\s+cut\b(?=\s*(?:edition)?\s*$)",
                      "", stripped, flags=re.I)
    stripped = re.sub(r"\s*[-:\u2013]\s*$", "", stripped).strip()
    stripped = " ".join(w for w in stripped.split()
                        if w.lower().strip(":-–") not in _EDITION_WORDS)
    out = [name]
    for v in (stripped, re.sub(r"\band\b", "&", stripped, flags=re.I)):
        if v and v not in out:
            out.append(v)
    # A sequel number written another way: "Ys VII" → "Ys 7", "Ys Seven"
    # (the store/database may only know one spelling).
    for v in _numeral_spellings(stripped):
        if v not in out:
            out.append(v)
    return out


def fallback_queries(name: str) -> list:
    """Last-resort searches when nothing matched: the name without its
    numbers ("1080 Avalanche" → "Avalanche"). A site's search may treat a
    number glued to a symbol ("1080°", "SimCity™ 4") as a different word, so
    the number can stop the real game from coming back at all. Whatever this
    finds is still scored against the FULL name, so a game called just
    "Avalanche" can never be accepted. Only when a distinctive word (4+
    letters) is left."""
    words = (name or "").split()
    rest = [w for w in words if not re.fullmatch(r"[\W\d]*\d[\W\d]*", w)]
    if len(rest) == len(words) or not any(len(re.sub(r"\W", "", w)) >= 4 for w in rest):
        return []
    return [" ".join(rest)]


def _numeral_spellings(name: str) -> list:
    """Other spellings of the LAST sequel number in a name (2–20):
    "Ys VII" → ["Ys 7", "Ys Seven"]; "Ys Seven" → ["Ys 7", "Ys VII"];
    "Ys 7" → nothing (digits are already the usual form). Single-letter romans ("Mega Man X", "Final Fantasy V") and
    ROMAN_EXCEPTIONS are left alone."""
    words = (name or "").split()
    for i in range(len(words) - 1, 0, -1):          # never the first word
        w = words[i]
        core = w.strip(":-–,")
        low = core.lower()
        n = 0
        if low.isdigit():
            n = int(low)
        elif low in _NUMBER_WORDS:
            n = int(_NUMBER_WORDS[low])
        elif len(low) > 1 and _roman_value(low):
            n = _roman_value(low)
            if any(tuple(norm_title(" ".join(words[:i + 1])).split()[-len(p):]) == p
                   for p in _exception_phrases()):
                n = 0
        if not 2 <= n <= 20:
            continue
        tail = w[len(w.rstrip(":-–,")):]
        # digits are what stores and databases mostly use; the word form only
        # for a roman numeral, roman only for a word ("Ys VII" ↔ "Ys Seven")
        forms = [str(n)]
        if not low.isdigit():
            forms.append(_to_roman(n) if low in _NUMBER_WORDS
                         else _NUMBER_NAMES[str(n)].capitalize())
        return [" ".join(words[:i] + [f + tail] + words[i + 1:])
                for f in forms if f.lower() != low]
    return []


def _to_roman(n: int) -> str:
    out = ""
    for v, r in ((10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        while n >= v:
            out += r
            n -= v
    return out


# ── Sorting ───────────────────────────────────────────────────────────────────

def _ends_number(s: str, pos: int) -> bool:
    """A subtitle or '&' follows at s[pos]: "Ys X: Nordics", "Ys I & II"."""
    rest = s[pos:].lstrip()
    return bool(rest) and rest[0] in ":-–&"


@lru_cache(maxsize=8192)
def sort_title(t: str) -> str:
    """A–Z sort key that puts sequels in number order whatever way the number
    is written: "Ys SEVEN" → "ys 0007", "Ys VIII: Lacrimosa" → "ys 0008:
    lacrimosa", "Ys IX" → "ys 0009", and "Ys 10" after "Ys 9" (all numbers
    zero-padded). Only clear sequel numbers change: romans up to XXX (a
    single-letter I/V/X only as the last word or before ":", "-" or "&" —
    "Final Fantasy V", "Ys X: Nordics", "Ys I & II" — while "Civ" and "Mix"
    stay words), number words two–twenty after the first
    word, and never inside a ROMAN_EXCEPTIONS title ("Mega Man X")."""
    s = fold_accents(t or "").lower()
    spans = list(re.finditer(r"[a-z0-9]+", s))
    words = [m.group() for m in spans]
    keep = set()
    for phrase in _exception_phrases():
        n = len(phrase)
        for i in range(len(words) - n + 1):
            if tuple(words[i:i + n]) == phrase:
                keep.update(range(i, i + n))
    out, last = [], 0
    for i, m in enumerate(spans):
        w = rep = m.group()
        if i > 0 and i not in keep:
            if w in _NUMBER_WORDS and 2 <= int(_NUMBER_WORDS[w]) <= 20:
                rep = _NUMBER_WORDS[w]
            elif ((len(w) > 1 or i == len(spans) - 1 or _ends_number(s, m.end()))
                  and 0 < _roman_value(w) <= 30):
                rep = str(_roman_value(w))
        if rep.isdigit():
            rep = rep.zfill(4)
        out.append(s[last:m.start()])
        out.append(rep)
        last = m.end()
    out.append(s[last:])
    return "".join(out)


# ── Is it a different sequel? ─────────────────────────────────────────────────

def _is_seq_num(w: str) -> bool:
    return w.isdigit() and len(w) <= 2          # 2–99, never a year


def sequel_mismatch(ours: str, text: str) -> bool:
    """True when `text` (a video title, a page's address, a store listing)
    names our game with a DIFFERENT sequel number: ours "Ys VII" vs
    "Ys VIII: Lacrimosa of DANA - Trailer" or ".../ys-viii-lacrimosa-of-dana/".
    Also when ours has no number and the text's has one ("Two Worlds" vs
    "Two Worlds II"). Roman, digit and word numbers all count ("Ys SEVEN" is
    fine for "Ys VII").

    Only the word right after our game's name is looked at, so "Trailer 2" or
    "PS5" elsewhere don't count; False when our name isn't found in the text
    at all (can't tell)."""
    q = _match_tokens(ours, keep_editions=False)
    t = _match_tokens(re.sub(r"[-_/+]", " ", text or ""), keep_editions=True)
    if not q or not t:
        return False
    idx = next((i for i in range(len(q) - 1, 0, -1) if _is_seq_num(q[i])), None)
    base, num = (q[:idx], q[idx]) if idx is not None else (q, None)
    n = len(base)
    for i in range(len(t) - n + 1):
        if t[i:i + n] == base:
            nxt = t[i + n] if i + n < len(t) else None
            if nxt is not None and _is_seq_num(nxt):
                return nxt != num
            return False
    return False


# Words a video title may put right after a game's name without it being a
# different game: trailer kinds, platforms, quality, regions.
_VIDEO_WORDS = {
    "trailer", "trailers", "official", "launch", "gameplay", "teaser", "reveal",
    "announcement", "announce", "e3", "gamescom", "tgs", "pax", "hd", "4k", "1080p",
    "720p", "60fps", "intro", "opening", "cinematic", "cgi", "cutscene", "demo",
    "video", "commercial", "ad", "tv", "spot", "promo", "story", "debut", "first",
    "look", "full", "game", "the", "a", "pc", "xbox", "360", "one", "ps1", "ps2",
    "ps3", "ps4", "ps5", "psp", "vita", "playstation", "gamecube", "gc", "wii",
    "switch", "nintendo", "ds", "3ds", "steam", "remastered", "remaster", "edition",
    "version", "original", "classic", "us", "usa", "na", "eu", "jp", "japan",
    "japanese", "english", "by", "from", "on", "for", "and", "with", "in", "of",
    "retro", "review", "walkthrough", "part", "longplay", "playthrough",
}


def different_title(ours: str, text: str) -> bool:
    """True when `text` (a video title) continues our game's name with a word
    that makes it another game: ours "Tom Clancy's Splinter Cell" vs "Splinter
    Cell Blacklist …", "… Splinter Cell: Conviction - E3 trailer", "… Splinter
    Cell: Deathwatch | Netflix". Trailer words, platforms, regions and years
    after the name don't count ("Splinter Cell (2002) Xbox Trailer", "Original
    Splinter Cell Intro HD"). Our full name is looked for first, then its last
    two words (videos often drop a prefix like "Tom Clancy's"). False when the
    name isn't found at all (can't tell)."""
    q = _match_tokens(ours, keep_editions=False)
    t = _match_tokens(re.sub(r"[-_/+|]", " ", text or ""), keep_editions=True)
    if not q or not t:
        return False
    for base in ([q] + ([q[-2:]] if len(q) > 2 else [])):
        n = len(base)
        for i in range(len(t) - n + 1):
            if t[i:i + n] == base:
                nxt = t[i + n] if i + n < len(t) else None
                if nxt is None or nxt in _VIDEO_WORDS or nxt.isdigit():
                    return False
                return True
    return False


# ── Library search ────────────────────────────────────────────────────────────

@lru_cache(maxsize=8192)
def search_keys(text: str) -> tuple:
    """(spaced, compact) forms of a title or a search query, so search
    ignores punctuation, accents and case: "F.E.A.R. 2" → ("fear 2",
    "fear2"), "Baldur's Gate" → ("baldurs gate", "baldursgate"),
    "Half-Life" → ("half life", "halflife"), "Pokémon" → "pokemon"."""
    t = fold_accents(text or "").lower().replace("&", " and ")
    t = re.sub(r"['’`.]", "", t)                 # dots/apostrophes join: F.E.A.R. → fear
    spaced = " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())
    return spaced, spaced.replace(" ", "")


def search_matches(query: str, text: str) -> bool:
    """True if `query` appears in `text`, ignoring punctuation, accents,
    case and spacing ("half life" finds "Half-Life", "fear" finds
    "F.E.A.R.")."""
    q_sp, q_c = search_keys(query)
    if not q_c:
        return False
    t_sp, t_c = search_keys(text)
    return q_sp in t_sp or q_c in t_c
