"""Sequel numbers: "Ys VII" = "Ys 7" = "Ys SEVEN", but never "Ys VIII" —
in metadata matching, search spellings, trailer picks and tracker redirects."""
import os, sys, tempfile
temp = tempfile.TemporaryDirectory()
os.environ.update(HOME=temp.name, VAULTPLAY_CONFIG_DIR=temp.name, VAULTPLAY_DB_PATH=temp.name+"/db")
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from catalog import gamematch as g
from tracking import version_check as vc

ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")

# matching: same game whatever the spelling, different sequels stay apart
for a, b, same in [("Ys VII", "Ys SEVEN", True), ("Ys Seven", "Ys 7", True), ("Persona 4", "Persona Four", True),
                   ("Ys VII", "Ys VIII: Lacrimosa of DANA", False), ("Two Worlds II", "Two Worlds", False),
                   ("Seven Kingdoms II", "Seven Kingdoms", False), ("Final Fantasy VII", "Final Fantasy VIII", False)]:
    check(f"match {a!r} ~ {b!r}", g.title_match_score(a, b) >= g.MATCH_THRESHOLD, same)

# search spellings
check("variants Ys VII", g.search_name_variants("Ys VII"), ["Ys VII", "Ys 7", "Ys Seven"])
check("variants Ys Seven", g.search_name_variants("Ys Seven"), ["Ys Seven", "Ys 7", "Ys VII"])
check("variants Half-Life 2", g.search_name_variants("Half-Life 2"), ["Half-Life 2"])
check("variants Mega Man X", g.search_name_variants("Mega Man X"), ["Mega Man X"])
check("variants Two Worlds", g.search_name_variants("Two Worlds"), ["Two Worlds"])

# different sequel in a video title / page address
for ours, text, want in [
        ("Ys VII", "Ys VIII: Lacrimosa of DANA - Announcement Trailer | PS5", True),
        ("Ys VII", "Ys Seven Launch Trailer", False), ("Ys SEVEN", "Ys VII trailer 2", False),
        ("Two Worlds", "Two Worlds II - Trailer", True), ("Crysis", "Crysis 2 Remastered", True),
        ("Crysis", "Crysis Remastered", False), ("Half-Life 2", "Half-Life 2 Trailer 2004", False),
        ("Persona 4 Golden", "Persona 4 Golden - PS5 trailer", False), ("Mega Man X", "Mega Man X2 trailer", False),
        ("Final Fantasy XV", "Final Fantasy 15 trailer", False), ("Hollow Knight", "Hollow Knight Silksong", False)]:
    check(f"other sequel {ours!r} / {text!r}", g.sequel_mismatch(ours, text), want)

# tracker redirects (WordPress guessing the closest page)
for asked, landed, want in [
        ("https://x.com/ys-vii", "https://x.com/ys-viii-lacrimosa-of-dana/", True),
        ("https://x.com/ys-vii", "https://x.com/ys-vii-pc-download/", False),
        ("https://x.com/ys-vii", "https://x.com/ys-vii-2/", False),
        ("https://x.com/crysis", "https://x.com/crysis-2-remastered/", True),
        ("https://x.com/half-life-2", "https://x.com/half-life-2-episode-two/", False)]:
    check(f"redirect {asked} -> {landed}", vc._redirected_to_other_sequel(asked, landed), want)

# end to end: check_tracker refuses the redirected page
class R:
    status_code = 200; encoding = "utf-8"
    def __init__(s, url): s.url = url; s.history = [object()]
    def iter_content(s, chunk_size): yield b"<p>Version 20.2</p>"
    def close(s): pass
vc.request_pacing.wait_turn = lambda u: None
vc.SESSION.get = lambda url, **k: R("https://x.com/ys-viii-lacrimosa-of-dana/")
r = vc.check_tracker({"id": None, "source_url": "https://x.com/ys-vii"}, is_formula_site=True)
check("formula site: redirected → no_match", r["status"], "no_match")
r = vc.check_tracker({"id": None, "source_url": "https://x.com/ys-vii"}, is_formula_site=False)
check("saved tracker: redirected → error", (r["status"], "different game" in (r["error_msg"] or "")), ("error", True))
vc.SESSION.get = lambda url, **k: R("https://x.com/ys-vii-pc/")
r = vc.check_tracker({"id": None, "source_url": "https://x.com/ys-vii"}, is_formula_site=True)
check("same game redirect still read", (r["status"], r["dotted_version"]), ("ok", "20.2"))
# A–Z sort: sequels in number order however they're written
titles = ["Ys X: Nordics", "Ys: Memories of Celceta", "Ys IX: Monstrum Nox", "Ys VIII: Lacrimosa of DANA",
          "Ys SEVEN", "Ys Origin", "Ys I & II Chronicles+", "Final Fantasy X-2", "Final Fantasy X",
          "Final Fantasy IX", "Final Fantasy V", "Mega Man X", "Mega Man 2", "Two Worlds II", "Two Worlds",
          "Civ II", "Half-Life 2", "Half-Life", "Grand Theft Auto V", "Grand Theft Auto IV"]
check("sort order", sorted(titles, key=g.sort_title), [
    "Civ II", "Final Fantasy V", "Final Fantasy IX", "Final Fantasy X", "Final Fantasy X-2",
    "Grand Theft Auto IV", "Grand Theft Auto V", "Half-Life", "Half-Life 2", "Mega Man 2", "Mega Man X",
    "Two Worlds", "Two Worlds II", "Ys I & II Chronicles+", "Ys SEVEN", "Ys VIII: Lacrimosa of DANA",
    "Ys IX: Monstrum Nox", "Ys X: Nordics", "Ys Origin", "Ys: Memories of Celceta"])
check("Civ stays a word", g.sort_title("Sid Meier's Civ VI"), "sid meier's civ 0006")
check("Mega Man X stays X", g.sort_title("Mega Man X: Command Mission"), "mega man x: command mission")

# metadata: a typo in the folder name, the archive has it right → search that too
import tempfile
_t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=_t, VAULTPLAY_DB_PATH=_t + "/v.db", HOME=_t)
import db; db.init_db()
from catalog import metadata as md
check("archive name used for a folder typo",
      md._archive_search_name({"archive_name": "game-ys.ix.monstrum.nox-(56082).rar"}, "Ys IX Monstrum Pox"),
      "ys ix monstrum nox")
check("archive name not used when it's the same", md._archive_search_name(
      {"archive_name": "game-ys.ix.monstrum.nox-(56082).rar"}, "Ys IX Monstrum Nox"), None)
check("generic archive name never used", md._archive_search_name({"archive_name": "data.rar"}, "Hollow Knight"), None)
db.upsert_category("PC", "PC")
gid = db.upsert_game("Ys IX Monstrum Pox-(56082)", "/nas/PC/Ys/Ys IX Monstrum Pox-(56082)", "Ys IX Monstrum Pox",
                     "rar", "game-ys.ix.monstrum.nox-(56082).rar", 1, "installer", "PC")
asked = []
md.sgdb_search = lambda name, key: (asked.append(name), {"id": 9, "name": "Ys IX: Monstrum Nox"} if "nox" in name.lower() else None)[1]
md.sgdb_get_art = lambda *a: {"cover_url": "c"}
md.steam_search_app_id = lambda *a, **k: None
db.set_setting("trailer_auto_fetch", "false"); db.set_setting("steam_store_auto_fill", "false")
check("fetch saved", md.fetch_metadata_for_game(gid, "K", "", "", "alternate"), True)
check("searched folder name first, then archive name", asked, ["Ys IX Monstrum Pox", "ys ix monstrum nox"])
check("matched Ys IX: Monstrum Nox", db.get_game(gid)["title"], "Ys IX: Monstrum Nox")

print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
