"""Library search ignores punctuation: 'fear' finds F.E.A.R., 'baldurs' finds Baldur's Gate."""
import os, sys
sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")))
from gamematch import search_matches

ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")

cases = [
    ("fear", "F.E.A.R.", True),
    ("f.e.a.r", "F.E.A.R. 2: Project Origin", True),
    ("baldurs", "Baldur's Gate 3", True),
    ("baldurs gate", "Baldur’s Gate II: Enhanced Edition", True),
    ("baldursgate", "Baldur's Gate", True),
    ("half life", "Half-Life 2", True),
    ("halflife", "Half-Life 2", True),
    ("pokemon x", "Pokémon X", True),
    ("c&c", "C&C Red Alert", True),
    ("command and conquer", "Command & Conquer: Generals", True),
    ("fear", "Fearless Fighters", True),       # substring search, as before
    ("baldurs", "Dark Alliance", False),
    ("", "Anything", False),
    ("...", "Anything", False),
]
for q, title, want in cases:
    check(f"{q!r} in {title!r}", search_matches(q, title), want)
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
