import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
import sys,os,tempfile,struct,shutil; t=tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t,VAULTPLAY_DB_PATH=t+'/v.db',HOME=t)
sys.path.insert(0,_SRC); import db; db.init_db()
import logging; logging.basicConfig(level=logging.WARNING)
import py7zr, scanner, scan_reconcile, console_games, console_assist
from pathlib import Path
ok=True
def check(label, got, want):
    global ok
    good = got==want; ok &= good
    print(("PASS " if good else "FAIL ")+label, "" if good else f"got={got!r} want={want!r}")
def align(n,a=64): return (n+a-1)//a*a
def fake_cia(path, tid):
    hdr, cert, tik, tmd = 0x2020, 0xA00, 0x350, 0xB34
    tmd_off = align(align(align(hdr)+cert)+tik)
    b = bytearray(tmd_off + 0x400)
    b[0:20] = struct.pack("<IHHIII", hdr, 0, 0, cert, tik, tmd)
    b[tmd_off:tmd_off+4] = struct.pack(">I", 0x10004)
    base = tmd_off + 4 + 0x100 + 0x3C
    b[base+0x4C:base+0x54] = struct.pack(">Q", tid)
    Path(path).write_bytes(bytes(b))
nas=Path(t)/"nas"/"3ds"/"7th Dragon III Code VFD"; nas.mkdir(parents=True)
work=Path(t)/"w"; work.mkdir()
(work/"7th Dragon III Code - VFD (USA).3ds").write_bytes(os.urandom(4096))
fake_cia(work/"7th Dragon III Code - VFD DLC (USA).cia", 0x0004008C00155400)
with py7zr.SevenZipFile(nas/"7th Dragon III Code - VFD (USA).7z","w") as z: z.write(work/"7th Dragon III Code - VFD (USA).3ds", "7th Dragon III Code - VFD (USA).3ds")
with py7zr.SevenZipFile(nas/"7th Dragon III Code - VFD - DLC (USA).7z","w") as z: z.write(work/"7th Dragon III Code - VFD DLC (USA).cia", "7th Dragon III Code - VFD DLC (USA).cia")
db.upsert_category("3ds","3ds"); db.set_category_platform("3ds","3ds")
db.set_setting("nas_path", str(Path(t)/"nas"))
r=scanner.scan_nas(str(Path(t)/"nas")); scan_reconcile.reconcile_missing(str(Path(t)/"nas"), r)
games=list(db.get_connection().execute("SELECT id, folder_name FROM games"))
check("one tile", [g["folder_name"] for g in games], ["7th Dragon III Code VFD"])
gid=games[0]["id"]
root=Path(t)/"roms"; root.mkdir()
res=console_games.install_console_game(gid, str(root))
dest=Path(res["install_path"])
check("install ok", (res["success"], res.get("error")), (True, None))
check("game file renamed .3ds -> .cci at top", sorted(p.name for p in dest.iterdir() if p.is_file()), ["7th Dragon III Code - VFD (USA).cci"])
check("DLC extracted into DLC/", sorted(p.name for p in (dest/"DLC").iterdir()), ["7th Dragon III Code - VFD DLC (USA).cia"])
inst=db.get_connection().execute("SELECT exe_path FROM installs WHERE game_id=?",(gid,)).fetchone()
check("game recorded installed, launches the .cci (not the DLC)", inst and Path(inst["exe_path"]).name, "7th Dragon III Code - VFD (USA).cci")
a=res.get("assist")
check("assist lists the DLC as extra", a and [(i["role"], "DLC" in i["label"]) for i in a["items"]], [("extra", True)])
check("add-on marked installed", [x["installed"] for x in db.get_addons_for_game(gid)], [1])
done=console_assist.complete(gid, a, dest)
check("assist Continue works (game launch from file)", (done["success"], Path(done["exe_path"]).name), (True, "7th Dragon III Code - VFD (USA).cci"))
check("warns DLC not yet in emulator", "Not found in the emulator yet" in done["warning"], True)
# uninstall: dialog deletes the folder, then remove_install
shutil.rmtree(dest); db.remove_install(gid)
check("uninstall: DLC files gone with the folder", dest.exists(), False)
check("uninstall: add-on marked not installed", [x["installed"] for x in db.get_addons_for_game(gid)], [0])
# a game without DLC still installs exactly as before
(nas/"7th Dragon III Code - VFD - DLC (USA).7z").unlink()
import time; time.sleep(1.1)
r=scanner.scan_nas(str(Path(t)/"nas")); scan_reconcile.reconcile_missing(str(Path(t)/"nas"), r)
res=console_games.install_console_game(gid, str(root))
check("no-DLC install: plain path, no assist, no DLC folder", (res["success"], "assist" in res, (Path(res["install_path"])/"DLC").exists()), (True, False, False))
print("ALL PASS" if ok else "SOME FAILED")

# add-on row whose file vanished between scan and install: skipped and reported, no empty folder
db.upsert_addon(game_id=gid, addon_type="installable_dlc", nas_path=str(nas/"gone.7z"), archive_name="gone.7z", file_type="7zip", size_bytes=1)
res=console_games.install_console_game(gid, str(root))
check("vanished add-on: install ok, warned, no DLC folder", (res["success"], "gone.7z" in res["warning"], (Path(res["install_path"])/"DLC").exists()), (True, True, False))
print("ALL PASS" if ok else "SOME FAILED")
