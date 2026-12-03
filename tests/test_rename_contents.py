"""A renamed game folder/file whose NAME changed (typo fixed, retitled) is
still recognised as the same game by its unchanged contents — same main
archive + size, or for a lone file the same size + a similar name — and keeps
its id and user data. Different games are never merged."""
import os, sys, tempfile
from pathlib import Path
tmp = Path(tempfile.mkdtemp())
os.environ.update(HOME=str(tmp), VAULTPLAY_CONFIG_DIR=str(tmp / "cfg"), VAULTPLAY_DB_PATH=str(tmp / "cfg/v.db"))
(tmp / "cfg").mkdir()
sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")))
import db, scan_reconcile as sr
db.init_db()
nas = tmp / "nas"; pc = nas / "PC"; gba = nas / "GBA"
def mk(folder, files, size=50):
    d = pc / folder; d.mkdir(parents=True, exist_ok=True)
    for f in files: (d / f).write_bytes(b"x" * size)
def rom(name, size=4096):
    gba.mkdir(parents=True, exist_ok=True); (gba / name).write_bytes(b"r" * size)
mk("Ys IX Monstrum Pox-(56082)", ["game-ys.ix.monstrum.nox-(56082).rar", "extras-ys.ix.monstrum.nox.rar"], 70)
mk("BG3", ["baldurs.gate.3.rar"], 90)
mk("Doom", ["d.zip"], 50)
mk("Hades", ["h.zip"], 55)
rom("Pokemon Emerald (U).gba"); rom("Metroid Fusion (U).gba"); rom("Advance Wars (U).gba", 8192)
db.set_setting("nas_path", str(nas))
db.upsert_category("GBA", "GBA"); db.set_category_platform("GBA", "gba")
ok = True
def check(label, cond):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + label)
def gid(folder):
    return next((g["id"] for g in db.get_all_games() if g["folder_name"] == folder), None)
def names(): return sorted(g["folder_name"] for g in db.get_all_games())
r = sr.scan_and_reconcile(str(nas))
print("  first scan:", names())
ids = {n: gid(n) for n in names()}
for n, i in ids.items():
    db.set_favorite(i, True) if hasattr(db, "set_favorite") else None
    with db.get_connection() as c:
        c.execute("INSERT INTO game_state(game_id, playtime_minutes) VALUES(?, 30) "
                  "ON CONFLICT(game_id) DO UPDATE SET playtime_minutes = 30", (i,))

# renames whose name changed
(pc / "Ys IX Monstrum Pox-(56082)").rename(pc / "Ys IX Monstrum Nox-(56082)")
(pc / "BG3").rename(pc / "Baldur's Gate 3")
(gba / "Pokemon Emerald (U).gba").rename(gba / "Pokemon - Emerald Version (USA).gba")
# a different game replacing one: same size, different archive → NOT a rename
(pc / "Doom" / "d.zip").unlink(); (pc / "Doom").rmdir(); mk("Quake", ["q.zip"], 50)
# a different ROM of the same size replacing one → NOT a rename
(gba / "Metroid Fusion (U).gba").unlink(); rom("Golden Sun (U).gba")
r = sr.scan_and_reconcile(str(nas))
print("  second scan:", names(), "| new:", r.get("new"))
check("typo fix kept the game (same id)", gid("Ys IX Monstrum Nox-(56082)") == ids["Ys IX Monstrum Pox-(56082)"])
check("full rename kept the game", gid("Baldur's Gate 3") == ids["BG3"])
check("renamed ROM kept the game", gid("Pokemon - Emerald Version (USA)") == ids["Pokemon Emerald (U)"])
check("playtime kept on a rename", db.get_game(ids["BG3"])["playtime_minutes"] == 30)
check("no leftover old rows", not ({"Ys IX Monstrum Pox-(56082)", "BG3", "Pokemon Emerald (U)"} & set(names())))
check("Quake is a new game, Doom stays flagged missing",
      gid("Quake") not in ids.values() and db.get_game(ids["Doom"])["missing_from_nas"])
check("Golden Sun is a new game, Metroid stays flagged missing",
      gid("Golden Sun (U)") not in ids.values() and db.get_game(ids["Metroid Fusion (U)"])["missing_from_nas"])
check("only the 2 real new games counted as new", r.get("new") == 2)

# ambiguous: two folders with identical contents both renamed → left alone
mk("Twin A", ["game.rar"], 60); mk("Twin B", ["game.rar"], 60)
sr.scan_and_reconcile(str(nas)); ta, tb = gid("Twin A"), gid("Twin B")
(pc / "Twin A").rename(pc / "Pair One"); (pc / "Twin B").rename(pc / "Pair Two")
sr.scan_and_reconcile(str(nas))
check("ambiguous identical contents: not merged",
      gid("Pair One") not in (ta, tb) and gid("Pair Two") not in (ta, tb))

# duplicates left by renames made before contents were compared: old tile
# missing (with playtime), new tile present → merged into the old one
mk("Hollow Knight", ["hk.rar"], 77); sr.scan_and_reconcile(str(nas)); hk = gid("Hollow Knight")
with db.get_connection() as c:
    c.execute("INSERT INTO game_state(game_id, playtime_minutes) VALUES(?, 45) "
              "ON CONFLICT(game_id) DO UPDATE SET playtime_minutes = 45", (hk,))
(pc / "Hollow Knight").rename(pc / "HK Voidheart")
real = sr._renames_by_contents
sr._renames_by_contents = lambda *a: []          # behave like the old scanner
sr.scan_and_reconcile(str(nas)); sr._renames_by_contents = real
dup = gid("HK Voidheart")
check("old scanner left a duplicate", dup != hk and db.get_game(hk)["missing_from_nas"])
sr.scan_and_reconcile(str(nas))
check("next scan folds the duplicate into the original",
      gid("HK Voidheart") == hk and db.get_game(hk)["playtime_minutes"] == 45 and db.get_game(dup) is None)
# …but never when the newer tile has user data of its own
mk("Celeste", ["c.rar"], 88); sr.scan_and_reconcile(str(nas)); ce = gid("Celeste")
(pc / "Celeste").rename(pc / "Celeste Farewell")
sr._renames_by_contents = lambda *a: []
sr.scan_and_reconcile(str(nas)); sr._renames_by_contents = real
ce2 = gid("Celeste Farewell")
with db.get_connection() as c:
    c.execute("INSERT INTO game_state(game_id, playtime_minutes) VALUES(?, 5) "
              "ON CONFLICT(game_id) DO UPDATE SET playtime_minutes = 5", (ce2,))
sr.scan_and_reconcile(str(nas))
check("duplicate with its own user data is left alone", gid("Celeste Farewell") == ce2 and db.get_game(ce) is not None)

# a game that IS one archive file, renamed: "FF3_AFFEGD_00_trim.rar" → "Final Fantasy III.rar"
ds = nas / "DS"; ds.mkdir()
db.upsert_category("DS", "DS"); db.set_category_platform("DS", "ds")
(ds / "FF3_AFFEGD_00_trim.rar").write_bytes(b"f" * 3333)
(ds / "Mario Kart DS.rar").write_bytes(b"m" * 4444)
sr.scan_and_reconcile(str(nas)); ff = gid("FF3_AFFEGD_00_trim")
print("  DS nas_path:", db.get_game(ff)["nas_path"])
with db.get_connection() as c:
    c.execute("INSERT INTO game_state(game_id, playtime_minutes) VALUES(?, 12) "
              "ON CONFLICT(game_id) DO UPDATE SET playtime_minutes = 12", (ff,))
(ds / "FF3_AFFEGD_00_trim.rar").rename(ds / "Final Fantasy III.rar")
sr.scan_and_reconcile(str(nas))
check("renamed archive file keeps its tile", gid("Final Fantasy III") == ff and gid("FF3_AFFEGD_00_trim") is None)
check("…and its playtime", db.get_game(ff)["playtime_minutes"] == 12)
# a different archive game of another size replacing one is not merged
(ds / "Mario Kart DS.rar").unlink(); (ds / "Zelda Phantom Hourglass.rar").write_bytes(b"z" * 5555)
sr.scan_and_reconcile(str(nas))
check("different archive (other size) is a new game", gid("Zelda Phantom Hourglass") not in ids.values()
      and gid("Zelda Phantom Hourglass") != ff)

# earlier duplicate where only the NEW tile got metadata: the merge keeps it
(ds / "FF4_XYZ_trim.rar").write_bytes(b"4" * 6666)
sr.scan_and_reconcile(str(nas)); ff4 = gid("FF4_XYZ_trim")
(ds / "FF4_XYZ_trim.rar").rename(ds / "Final Fantasy IV.rar")
sr._renames_by_contents = lambda *a: []
sr.scan_and_reconcile(str(nas)); sr._renames_by_contents = real
dup = gid("Final Fantasy IV")
db.upsert_metadata(dup, {"title": "Final Fantasy IV", "sgdb_id": 4, "cover_url": "ff4.png", "genres": ["RPG"]})
db.upsert_metadata(ff4, {"title": "FF4 XYZ trim"})          # never matched anything
sr.scan_and_reconcile(str(nas))
g = db.get_game(ff4)
check("duplicate folded into the original", gid("Final Fantasy IV") == ff4 and db.get_game(dup) is None)
check("…keeping the renamed copy's metadata", (g["title"], g["cover_url"], g["sgdb_id"]) == ("Final Fantasy IV", "ff4.png", 4))
# but an original that DID match keeps its own metadata
(ds / "Chrono Trigger.rar").write_bytes(b"c" * 7777)
sr.scan_and_reconcile(str(nas)); ct = gid("Chrono Trigger")
db.upsert_metadata(ct, {"title": "Chrono Trigger", "sgdb_id": 7, "cover_url": "ct.png"})
(ds / "Chrono Trigger.rar").rename(ds / "Chrono Trigger (USA).rar")
sr.scan_and_reconcile(str(nas))
check("matched original keeps its own metadata", gid("Chrono Trigger (USA)") == ct and db.get_game(ct)["cover_url"] == "ct.png")

# A flat folder (every game loose in DS/, no subfolders), several renamed in
# one go while another game is added and one removed: each rename still
# finds its own original by size.
flat = {"FF4_A_trim": 11111, "CT_B_trim": 22222, "DQ4_C_trim": 33333, "DQ5_D_trim": 44444,
        "MK_E_trim": 55555, "NSMB_F_trim": 66666, "Zelda_G_trim": 77777, "Pkmn_H_trim": 88888}
for n, size in flat.items():
    (ds / f"{n}.rar").write_bytes(b"d" * size)
sr.scan_and_reconcile(str(nas)); before = {n: gid(n) for n in flat}
renames = {"FF4_A_trim": "Final Fantasy IV DS", "CT_B_trim": "Chrono Trigger DS",
           "DQ4_C_trim": "Dragon Quest IV", "DQ5_D_trim": "Dragon Quest V"}
for o, n in renames.items():
    (ds / f"{o}.rar").rename(ds / f"{n}.rar")
(ds / "Pkmn_H_trim.rar").unlink()                          # one removed
(ds / "Kirby Super Star.rar").write_bytes(b"k" * 99999)     # one added
r = sr.scan_and_reconcile(str(nas))
check("4 renames at once in a flat folder all kept their tiles",
      all(gid(n) == before[o] for o, n in renames.items()))
check("…and the old names are gone", not any(gid(o) for o in renames))
check("the added game is new, the removed one is flagged missing",
      gid("Kirby Super Star") not in before.values() and db.get_game(before["Pkmn_H_trim"])["missing_from_nas"])
check("untouched games unchanged", all(gid(n) == before[n] for n in ("MK_E_trim", "NSMB_F_trim", "Zelda_G_trim")))
# two renamed in one go with the exact same size: can't tell which is which → left alone
(ds / "Twin_1.rar").write_bytes(b"t" * 12345); (ds / "Twin_2.rar").write_bytes(b"u" * 12345)
sr.scan_and_reconcile(str(nas)); t1, t2 = gid("Twin_1"), gid("Twin_2")
(ds / "Twin_1.rar").rename(ds / "Game One.rar"); (ds / "Twin_2.rar").rename(ds / "Game Two.rar")
sr.scan_and_reconcile(str(nas))
check("identical sizes renamed together: left as new tiles (no guessing)",
      gid("Game One") not in (t1, t2) and gid("Game Two") not in (t1, t2))

# reorganising: a loose archive moved into its own folder AND renamed
(ds / "DQ6_X_trim.rar").write_bytes(b"q" * 13579)
sr.scan_and_reconcile(str(nas)); dq6 = gid("DQ6_X_trim")
(ds / "Dragon Quest" / "Dragon Quest VI").mkdir(parents=True)
(ds / "DQ6_X_trim.rar").rename(ds / "Dragon Quest" / "Dragon Quest VI" / "Dragon Quest VI.rar")
sr.scan_and_reconcile(str(nas))
check("moved into a series folder and renamed: same tile", gid("Dragon Quest VI") == dq6)
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
