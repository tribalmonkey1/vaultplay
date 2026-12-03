import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
import tempfile as _tf, pathlib as _pl
NAS3 = _tf.mkdtemp(prefix="vpnas3")
_d = _pl.Path(NAS3, "3ds", "7th Dragon III Code VFD"); _d.mkdir(parents=True)
_pl.Path(_d, "7th Dragon III Code - VFD (USA).7z").write_bytes(b"x" * 5_000_000)
_pl.Path(_d, "7th Dragon III Code - VFD - DLC (USA).7z").write_bytes(b"x" * 237_275)
import sys,os,tempfile; t=tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t,VAULTPLAY_DB_PATH=t+'/v.db',HOME=t)
sys.path.insert(0,_SRC); import db; db.init_db()
import logging; logging.basicConfig(level=logging.WARNING)
import scanner, scan_reconcile
ok=True
def check(label, got, want):
    global ok
    good = got==want; ok &= good
    print(("PASS " if good else "FAIL ")+label, "" if good else f"got={got!r} want={want!r}")
db.upsert_category("3ds","3ds"); db.set_category_platform("3ds","3ds")
# the user's library today: the old folder tile (with playtime) + the two per-archive tiles
old=db.upsert_game("7th Dragon III Code VFD",NAS3 + "/3ds/7th Dragon III Code VFD","7th Dragon III Code VFD","folder",None,5237275,"emulator","3ds")
a=db.upsert_game("7th Dragon III Code - VFD (USA)",NAS3 + "/3ds/7th Dragon III Code VFD/7th Dragon III Code - VFD (USA).7z","x","7zip","7th Dragon III Code - VFD (USA).7z",5000000,"emulator","3ds")
d=db.upsert_game("7th Dragon III Code - VFD - DLC (USA)",NAS3 + "/3ds/7th Dragon III Code VFD/7th Dragon III Code - VFD - DLC (USA).7z","x","7zip","7th Dragon III Code - VFD - DLC (USA).7z",237275,"emulator","3ds")
db.set_favorite(a, True)     # pretend the user favorited one of the split tiles
r=scanner.scan_nas(NAS3); rec=scan_reconcile.reconcile_missing(NAS3, r)
rows={x["id"]:dict(x) for x in db.get_connection().execute("SELECT id, folder_name, archive_name, COALESCE(missing_from_nas,0) AS missing FROM games")}
check("folder is the game again (old tile reused, same id)", rows.get(old,{}).get("archive_name"), "7th Dragon III Code - VFD (USA).7z")
check("DLC tile removed (no user data)", d in rows, False)
check("favorited split tile kept but flagged missing", rows.get(a,{}).get("missing"), 1)
check("one live tile", sum(1 for x in rows.values() if not x["missing"]), 1)
ad=db.get_addons_for_game(old)
check("DLC attached as installable add-on", [(x["addon_type"], x["archive_name"]) for x in ad], [("installable_dlc","7th Dragon III Code - VFD - DLC (USA).7z")])
# rescan is stable
r=scanner.scan_nas(NAS3); rec=scan_reconcile.reconcile_missing(NAS3, r)
check("second scan: nothing removed or re-flagged", (rec.get("superseded_removed"), len(db.get_addons_for_game(old))), (0,1))
# a real collection folder: two games + one game's DLC
import shutil, pathlib
col=pathlib.Path(NAS3 + "/3ds/Pokemon"); shutil.rmtree(col, ignore_errors=True); col.mkdir()
for n,sz in (("Pokemon X (USA).7z",3000),("Pokemon Y (USA).7z",3000),("Pokemon Y - DLC (USA).7z",200)): (col/n).write_bytes(os.urandom(sz))
r=scanner.scan_nas(NAS3); scan_reconcile.reconcile_missing(NAS3, r)
names={x["folder_name"]:x["id"] for x in db.get_connection().execute("SELECT id, folder_name FROM games WHERE nas_path LIKE '%Pokemon%'")}
check("collection: two game tiles, no DLC tile", sorted(names), ["Pokemon X (USA)","Pokemon Y (USA)"])
check("collection: DLC attached to Pokemon Y", [x["archive_name"] for x in db.get_addons_for_game(names["Pokemon Y (USA)"])], ["Pokemon Y - DLC (USA).7z"])
check("collection: Pokemon X has none", db.get_addons_for_game(names["Pokemon X (USA)"]), [])
shutil.rmtree(col)
print("ALL PASS" if ok else "SOME FAILED")
