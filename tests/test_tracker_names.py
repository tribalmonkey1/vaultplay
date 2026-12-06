"""Formula-site tracking looks a game up by its matched title AND its folder
name (punctuation-free, curly apostrophes too, both numeral styles), and a
"not on this site" is retried once those names change or after 30 days."""
import os, sys, tempfile
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t)
sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")))
import db; db.init_db()
import version_check as vc, version_checker as vk
ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")

# slugs
check("straight apostrophe", vc.slugify_game_name("Baldur's Gate 3"), "baldurs-gate-3")
check("curly apostrophe", vc.slugify_game_name("Baldur’s Gate 3"), "baldurs-gate-3")
check("accents and ™", vc.slugify_game_name("Pokémon™ X"), "pokemon-x")
check("colon, ampersand", vc.slugify_game_name("Command & Conquer: Red Alert"), "command-conquer-red-alert")

# names tried
g = {"title": "Baldur's Gate 3", "display_name": "baldurs gate iii", "folder_name": "game-baldurs.gate.iii-(89470)"}
check("both names", vc.tracking_names(g), ["Baldur's Gate 3", "baldurs gate iii"])
check("unmatched: folder-derived name only", vc.tracking_names({"title": None, "display_name": "Hades", "folder_name": "Hades"}), ["Hades"])

db.upsert_category("PC", "PC")
gid = db.upsert_game("game-baldurs.gate.iii-(89470)", "/nas/PC/BG/game-baldurs.gate.iii-(89470)",
                     "baldurs gate iii", "rar", "game-baldurs.gate.iii-(89470).rar", 1, "installer", "PC")
site = db.get_or_create_version_site_by_base_url("https://website.com", label="Site", auto_track=True)
with db.get_connection() as c:
    c.execute("UPDATE version_sites SET suffix='/' WHERE id=?", (site["id"],))
site = next(s for s in db.get_version_sites() if s["id"] == site["id"])
def cands(): return [r["id"] for r in db.get_backfill_candidates_for_site(site["id"])]

asked = []
REAL_CHECK = vc.check_tracker
def fake_check(row, is_formula_site=False, must_mention=None):
    asked.append(row["source_url"])
    if row["source_url"].endswith("/baldurs-gate-3/"):
        return {"status": "ok", "dotted_version": "4.1.1", "plain_version": None, "date_version": None,
                "version_codes": None, "error_msg": None}
    return {"status": "no_match", "dotted_version": None, "plain_version": None, "date_version": None,
            "error_msg": None}
vc.check_tracker = fake_check

# unmatched game: the folder name's roman spelling, then its digit spelling
w = vk.VersionBackfillWorker(site["id"]); w.run()
check("unmatched game: folder name tried as roman, then digits (found)",
      asked, ["https://website.com/baldurs-gate-iii/", "https://website.com/baldurs-gate-3/"])
with db.get_connection() as c:
    c.execute("DELETE FROM version_trackers WHERE game_id=?", (gid,))
asked.clear()
# simulate the old behaviour: a stale no_match from a name that came out wrong
db.log_autotrack_attempt(gid, site["id"], "no_match", "game-baldurs-gate-iii-89470")
check("miss based on an old (wrong) name: asked again", cands(), [gid])
db.log_autotrack_attempt(gid, site["id"], "no_match", None)
check("miss from before this change (no names recorded): asked again", cands(), [gid])
db.log_autotrack_attempt(gid, site["id"], "no_match", vc.tracking_key(db.get_game(gid)))
check("miss with the current names, recent: not asked", cands(), [])
with db.get_connection() as c:
    c.execute("UPDATE version_autotrack_log SET last_attempted_at = datetime('now','-31 days')")
check("same miss after 31 days: asked again", cands(), [gid])
db.log_autotrack_attempt(gid, site["id"], "no_match", vc.tracking_key(db.get_game(gid)))
db.upsert_metadata(gid, {"title": "Baldur's Gate 3"})
check("game got matched since the miss: asked again", cands(), [gid])

# full backfill now finds /baldurs-gate-3/
w = vk.VersionBackfillWorker(site["id"]); w.run()
tr = db.get_version_trackers_for_game(gid) if hasattr(db, "get_version_trackers_for_game") else None
with db.get_connection() as c:
    row = c.execute("SELECT path, dotted_version FROM version_trackers WHERE game_id=?", (gid,)).fetchone()
check("tracker created at /baldurs-gate-3 with its version", (row["path"], row["dotted_version"]) if row else None,
      ("/baldurs-gate-3", "4.1.1"))
check("title's spelling tried first", asked[0], "https://website.com/baldurs-gate-3/")
check("now tracked: no longer a candidate", cands(), [])

# title without its subtitle: /atelier-ryza-2/ for "Atelier Ryza 2: Lost Legends & the Secret Fairy"
check("subtitle split", vc.subtitle_split("Atelier Ryza 2: Lost Legends & the Secret Fairy"),
      ("Atelier Ryza 2", "Lost Legends & the Secret Fairy"))
check("vague main titles never tried alone",
      [vc.subtitle_split(n) for n in ("Ys: Memories of Celceta", "Resident Evil: Village", "Star Wars: Jedi Survivor")],
      [None, None, None])
pages = {
    "/atelier-ryza-2/": "<title>Atelier Ryza 2: Lost Legends &amp; the Secret Fairy</title><article><p>Version 1.0.4</p></article>",
    "/final-fantasy-vii/": "<title>Final Fantasy VII</title><article><p>Version 1.0.9</p></article><aside>Final Fantasy VII Remake</aside>",
}
class Resp:
    status_code = 200; encoding = "utf-8"; history = []
    def __init__(s, url, body): s.url = url; s.body = body
    def iter_content(s, chunk_size): yield s.body.encode()
    def close(s): pass
class R404(Resp):
    status_code = 404
vc.check_tracker = REAL_CHECK
vc2 = vc
vc2.request_pacing.wait_turn = lambda u: None
got_urls = []
def fake_get(url, **k):
    got_urls.append(url)
    for path, body in pages.items():
        if url.endswith(path):
            return Resp(url, body)
    return R404(url, "")
vc2.SESSION.get = fake_get
site2 = {"id": 999, "base_url": "https://website.com", "suffix": "/"}
db.set_setting(vk._numeral_pref_key(999), "")
res, path = vk.check_formula_site(["Atelier Ryza 2: Lost Legends & the Secret Fairy"], site2)
check("Ryza: full name tried first, then the main title",
      got_urls, ["https://website.com/atelier-ryza-2-lost-legends-the-secret-fairy/",
                 "https://website.com/atelier-ryza-ii-lost-legends-the-secret-fairy/",
                 "https://website.com/atelier-ryza-2/"])
check("Ryza: found at /atelier-ryza-2 with its version", (res["status"], path, res["dotted_version"]),
      ("ok", "/atelier-ryza-2", "1.0.4"))
got_urls.clear()
res, path = vk.check_formula_site(["Final Fantasy VII: Remake"], site2)
check("FF7 Remake: the original FF7 page (Remake only in its sidebar) is NOT accepted", res["status"], "no_match")
# misses recorded under the previous lookups (round 42 keys) are retried
gid2 = db.upsert_game("Atelier Ryza 2", "/nas/PC/Ryza2", "Atelier Ryza 2", "folder", None, 1, "portable", "PC")
db.upsert_metadata(gid2, {"title": "Atelier Ryza 2: Lost Legends & the Secret Fairy"})
old_key = vc.tracking_key(db.get_game(gid2)).split(":", 1)[1]          # no version marker
db.log_autotrack_attempt(gid2, site["id"], "no_match", old_key)
check("miss from the previous lookups: asked again", gid2 in cands(), True)
db.log_autotrack_attempt(gid2, site["id"], "no_match", vc.tracking_key(db.get_game(gid2)))
check("miss with the current lookups: not asked", gid2 in cands(), False)
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
