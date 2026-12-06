"""A game whose real title has a symbol you can't easily type ("1080°
Avalanche" for a folder "1080 avalanche") still matches: if the search site
doesn't return it for the number, VaultPlay searches the words and judges
the results against the full name — never accepting a different game."""
import os, sys, tempfile
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t)
sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")))
import db; db.init_db()
import gamematch as g, metadata as md
ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")

check("degree sign ignored when comparing", g.title_match_score("1080 Avalanche", "1080° Avalanche"), 1.0)
check("library search finds it typed plainly", g.search_matches("1080 avalanche", "1080° Avalanche"), True)

# a search site that treats "1080°" as a different word from "1080"
DB = [{"id": 1, "name": "1080° Avalanche"}, {"id": 2, "name": "1080°: TenEighty Snowboarding"},
      {"id": 3, "name": "Avalanche"}, {"id": 4, "name": "Avalanche Studios Collection"}]
asked = []
def autocomplete(q, key):
    asked.append(q)
    words = q.lower().split()
    return [r for r in DB if all(w in r["name"].lower().replace("°", "° ").split() for w in words)]
md._sgdb_autocomplete = autocomplete
best = md.sgdb_search("1080 Avalanche", "K")
check("SGDB: found 1080° Avalanche by searching the words", (best or {}).get("name"), "1080° Avalanche")
check("…after the plain search found nothing", asked, ["1080 Avalanche", "Avalanche"])

DB[:] = [{"id": 3, "name": "Avalanche"}, {"id": 4, "name": "Avalanche Studios Collection"}]
asked.clear()
check("a different game called just 'Avalanche' is never accepted", md.sgdb_search("1080 Avalanche", "K"), None)

DB[:] = [{"id": 5, "name": "Half-Life 2"}]
asked.clear()
md.sgdb_search("Half-Life 2", "K")
check("normal games: no extra search", asked, ["Half-Life 2"])

# IGDB: same fallback
calls = []
md._igdb_token = lambda a, b: "tok"
def igq(q, headers, platform_id):
    calls.append((q, platform_id))
    return [{"name": "1080° Avalanche"}] if q == "Avalanche" else []
md._igdb_query = igq
r = md.igdb_search("1080 Avalanche", "id", "secret", platform_id=21)
check("IGDB: found by the words", (r or {}).get("title") or (r or {}).get("name"), "1080° Avalanche")
check("…platform search first, each time", calls[:2], [("1080 Avalanche", 21), ("1080 Avalanche", None)])
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
