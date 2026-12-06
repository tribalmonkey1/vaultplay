"""ProtonDB is PC-only: console games (even with a Steam App ID, e.g. the PC
version's) are never looked up, never listed for batch fetches, and any
ProtonDB data they already have is cleared at start-up."""
import os, sys, tempfile
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t)
sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")))
import db; db.init_db()
import protondb
ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")

db.upsert_category("PC", "PC"); db.set_category_platform("PC", "pc")
db.upsert_category("PSP", "PSP"); db.set_category_platform("PSP", "psp")
db.upsert_category("Misc", "Misc")                       # no platform set → treated as PC
pc   = db.upsert_game("Ys SEVEN", "/nas/PC/Ys", "Ys SEVEN", "folder", None, 1, "installer", "PC")
psp  = db.upsert_game("Ys Seven", "/nas/PSP/Ys Seven.iso", "Ys Seven", "iso", None, 1, "emulator", "PSP")
misc = db.upsert_game("Tool", "/nas/Misc/Tool", "Tool", "folder", None, 1, "portable", "Misc")
for g in (pc, psp, misc):
    db.upsert_metadata(g, {"title": "x", "steam_app_id": 587100})

check("batch list: PC games only (incl. uncategorised)", sorted(r["id"] for r in db.get_games_missing_protondb()), sorted([pc, misc]))
asked = []
protondb.fetch_summary = lambda app_id: asked.append(app_id) or None
protondb.fetch_counts = lambda: None                       # never go online in tests
protondb.fetch_and_store(psp)
check("console game: no ProtonDB request", asked, [])
protondb.fetch_and_store(pc)
check("PC game: looked up", asked, [587100])

with db.get_connection() as c:
    c.execute("UPDATE metadata SET protondb_tier='gold', protondb_reports=22, recommended_proton='GE-Proton9-4'")
db.init_db()          # start-up clears console ProtonDB data
g_psp, g_pc = db.get_game(psp), db.get_game(pc)
check("console game's old ProtonDB data cleared", (g_psp["protondb_tier"], g_psp["recommended_proton"]), (None, None))
check("PC game keeps its ProtonDB data", (g_pc["protondb_tier"], g_pc["protondb_reports"]), ("gold", 22))
check("cleared console game isn't queued again", psp in [r["id"] for r in db.get_games_missing_protondb()], False)
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
