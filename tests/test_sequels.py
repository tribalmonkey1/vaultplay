"""Sequel numbers: "Ys VII" = "Ys 7" = "Ys SEVEN", but never "Ys VIII" —
in metadata matching, search spellings, trailer picks and tracker redirects."""
import os, sys
sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")))
import gamematch as g, version_check as vc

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
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
