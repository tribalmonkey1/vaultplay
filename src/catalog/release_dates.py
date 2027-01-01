"""
release_dates.py — read a wishlist item's free-text release date.

The text is never rewritten; this only works out the earliest day the game
could be out, so wishlist tracker checks know when to start:

    "12/4/2026", "4/12/26"           month/day/year (US); day/month if the
                                      first number is over 12
    "2027-03-14"                      year-month-day
    "December 4, 2026", "Dec 4th 2026", "4th December, 2026",
    "4 of Dec 2026", "4-Dec-2026"     a day, month name either side
    "March 2027", "3/2027"            that month → its 1st
    "Summer 2029", "late summer 2029" season → its first day (spring Mar 20,
                                      summer Jun 21, fall/autumn Sep 22,
                                      winter Dec 21 — winter starts in
                                      December of that year)
    "Q3 2028", "3rd quarter 2028"     quarter → its first day
    "H2 2028", "second half of 2028"  half → its first day
    "early/mid/late/end 2027",
    "holiday 2027"                    Jan 1 / May 1 / Sep 1 / Oct 1 / Nov 1
    "2028"                            Jan 1
    "Out now", "Released"             already out
    "TBA", "TBD", "Coming soon"       not announced — never checked
    ""                                no date
    anything else                     can't be read — never checked

A vague date starts at the earliest day it could mean: checking a few weeks
early costs one request; checking late misses the release.
"""
import datetime
import re
from dataclasses import dataclass
from typing import Optional

BLANK, UNKNOWN, OUT, DAY, RANGE, BAD = "blank", "unknown", "out", "day", "range", "bad"

_MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July",
                "August", "September", "October", "November", "December"]
_SEASONS = {"spring": (3, 20), "summer": (6, 21), "fall": (9, 22), "autumn": (9, 22),
            "winter": (12, 21)}
_PARTS = {"early": 1, "mid": 5, "middle": 5, "late": 9, "end": 10, "holiday": 11,
          "holidays": 11}
_UNKNOWN_RE = re.compile(r"\b(tba|tbd|tbc|coming soon|announced|unannounced|unknown|"
                         r"to be announced|to be determined)\b")
_OUT_RE = re.compile(r"\b(out now|released|available now|out already)\b")


@dataclass
class Reading:
    kind: str                              # one of the constants above
    start: Optional[datetime.date] = None  # earliest day it could be out
    label: str = ""                        # "Dec 4, 2026" / "Summer 2029"
    note: str = ""                         # "read as month/day" for 4/12/26


def short_date(d: datetime.date) -> str:
    return f"{_MONTH_NAMES[d.month - 1][:3]} {d.day}, {d.year}"


def _month(word: str) -> Optional[int]:
    """'dec', 'December', 'sept' → 12 / 12 / 9; else None."""
    w = (word or "").lower()
    if w == "sept":
        return 9
    if len(w) < 3:
        return None
    for i, name in enumerate(_MONTH_NAMES):
        if name.lower().startswith(w):
            return i + 1
    return None


def _year(y: str) -> int:
    y = int(y)
    return 2000 + y if y < 100 else y


def _day(y: int, m: int, d: int) -> Optional[datetime.date]:
    try:
        out = datetime.date(y, m, d)
    except ValueError:
        return None
    return out if 1970 < y < 2100 else None


def _normalize(text: str) -> str:
    s = (text or "").lower().strip()
    s = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", s)        # 4th → 4
    s = re.sub(r"\b(of|the|in|on)\b", " ", s)              # "4th of December", "in 2027"
    s = re.sub(r"[,.]", " ", s)
    s = re.sub(r"\s*-\s*(?=[a-z])|(?<=[a-z])\s*-\s*", " ", s)   # 4-Dec-2026
    return re.sub(r"\s+", " ", s).strip()


def read(text: str) -> Reading:
    """What a typed release date means — see the module docstring."""
    raw = (text or "").strip()
    if not raw:
        return Reading(BLANK)
    low = raw.lower()
    if _UNKNOWN_RE.search(low):
        return Reading(UNKNOWN, label="Not announced")
    if _OUT_RE.search(low):
        return Reading(OUT, label="Out now")
    s = _normalize(raw)

    # 2027-03-14 / 2027/3/14
    m = re.fullmatch(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        d = _day(int(m[1]), int(m[2]), int(m[3]))
        if d:
            return Reading(DAY, d, short_date(d))
    # 12/4/2026, 4-12-26, 13.4.2026 (dots became spaces)
    m = re.fullmatch(r"(\d{1,2})[/\- ](\d{1,2})[/\- ](\d{2}|\d{4})", s)
    if m:
        a, b, y = int(m[1]), int(m[2]), _year(m[3])
        if a > 12:
            d, note = _day(y, b, a), "read as day/month"
        else:
            d, note = _day(y, a, b), ("read as month/day" if b <= 12 and a != b else "")
        if d:
            return Reading(DAY, d, short_date(d), note)
    # December 4 2026 / 4 December 2026
    m = re.fullmatch(r"([a-z]+) (\d{1,2}) (\d{4})", s)
    if m and _month(m[1]):
        d = _day(int(m[3]), _month(m[1]), int(m[2]))
        if d:
            return Reading(DAY, d, short_date(d))
    m = re.fullmatch(r"(\d{1,2}) ([a-z]+) (\d{4})", s)
    if m and _month(m[2]):
        d = _day(int(m[3]), _month(m[2]), int(m[1]))
        if d:
            return Reading(DAY, d, short_date(d))

    # early / mid / late before a month or season: the month/season's start
    s2 = re.sub(r"^(early|mid|middle|late|end) (?=[a-z])", "", s)
    # March 2027
    m = re.fullmatch(r"([a-z]+) (\d{4})", s2)
    if m and _month(m[1]):
        mo = _month(m[1])
        return Reading(RANGE, datetime.date(int(m[2]), mo, 1), f"{_MONTH_NAMES[mo - 1]} {m[2]}")
    # 3/2027
    m = re.fullmatch(r"(\d{1,2})[/\- ](\d{4})", s)
    if m and 1 <= int(m[1]) <= 12:
        mo = int(m[1])
        return Reading(RANGE, datetime.date(int(m[2]), mo, 1), f"{_MONTH_NAMES[mo - 1]} {m[2]}")
    # Summer 2029
    m = re.fullmatch(r"(spring|summer|fall|autumn|winter) (\d{4})", s2)
    if m:
        mo, dy = _SEASONS[m[1]]
        return Reading(RANGE, datetime.date(int(m[2]), mo, dy), f"{m[1].capitalize()} {m[2]}")
    # Q3 2028, 3 quarter 2028, 2028 Q3
    yq = None
    m = re.fullmatch(r"(?:q([1-4])|([1-4]) quarter) (\d{4})", s)
    if m:
        yq = (int(m[3]), int(m[1] or m[2]))
    m = re.fullmatch(r"(\d{4}) q([1-4])", s)
    if m:
        yq = (int(m[1]), int(m[2]))
    if yq:
        y, q = yq
        return Reading(RANGE, datetime.date(y, (q - 1) * 3 + 1, 1), f"Q{q} {y}")
    # H2 2028, second half 2028, 1 half 2028
    m = re.fullmatch(r"(?:h([12])|(first|second|1|2) half) (\d{4})", s)
    if m:
        h = int(m[1]) if m[1] else (1 if m[2] in ("first", "1") else 2)
        return Reading(RANGE, datetime.date(int(m[3]), 1 if h == 1 else 7, 1),
                       f"{'First' if h == 1 else 'Second'} half of {m[3]}")
    # early / mid / late / end / holiday 2027
    m = re.fullmatch(r"(early|mid|middle|late|end|holiday|holidays) (\d{4})", s)
    if m:
        word = {"end": "End of", "middle": "Mid", "holidays": "Holiday"}.get(m[1], m[1].capitalize())
        return Reading(RANGE, datetime.date(int(m[2]), _PARTS[m[1]], 1), f"{word} {m[2]}")
    # 2028
    m = re.fullmatch(r"(\d{4})", s)
    if m and 1970 < int(m[1]) < 2100:
        return Reading(RANGE, datetime.date(int(m[1]), 1, 1), f"Sometime in {m[1]}")
    return Reading(BAD)


def is_out(reading: Reading, today: Optional[datetime.date] = None) -> Optional[bool]:
    """True: out (or could be); False: not yet; None: never check (TBA /
    unreadable). A blank date counts as possibly out."""
    today = today or datetime.date.today()
    if reading.kind in (BLANK, OUT):
        return True
    if reading.kind in (UNKNOWN, BAD):
        return None
    return reading.start <= today


def describe(reading: Reading, today: Optional[datetime.date] = None) -> tuple:
    """(headline, detail, tone) for the edit dialog's live preview and the
    wishlist tile. tone: 'gold' waiting, 'green' out, 'blue' no date,
    'muted' TBA, 'red' unreadable."""
    today = today or datetime.date.today()
    k = reading.kind
    if k == BLANK:
        return ("No date", "Checked every 2 weeks, in case it's already out.", "blue")
    if k == UNKNOWN:
        return ("Not announced", "Not checked until you give it a date.", "muted")
    if k == OUT:
        return ("Already out", "Checked every 2 weeks from now on.", "green")
    if k == BAD:
        return ("Can't read this date",
                "Not checked until it's fixed. Try “June 2029”, "
                "“Q3 2029” or “summer 2029”.", "red")
    head = "Read as: " + reading.label + (f" ({reading.note})" if reading.note else "")
    if reading.start <= today:
        return (head, "Out already — checked every 2 weeks.", "green")
    tail = " (the earliest it could mean)" if k == RANGE else ""
    return (head, f"Tracker checks start {short_date(reading.start)}{tail}, "
                  "then every 2 weeks.", "gold")


def tile_chip(text: str, today: Optional[datetime.date] = None) -> tuple:
    """(chip text, tone) for a wishlist tile without a tracker hit — short,
    as the tile is 150 px wide; describe() has the full story (tooltip)."""
    r = read(text)
    today = today or datetime.date.today()
    if r.kind == BLANK:
        return ("No date · checking", "blue")
    if r.kind == UNKNOWN:
        return ((text.strip() or "TBA") + " · not checked", "muted")
    if r.kind == BAD:
        return ("Can't read date", "red")
    if r.kind == OUT or r.start <= today:
        return ("Out · checking", "blue")
    return (r.label, "muted")
