import sys,os,tempfile; t=tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t,VAULTPLAY_DB_PATH=t+'/v.db',HOME=t)
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db
db.init_db()
ok=True
def check(label, got, want):
    global ok
    good = got==want; ok &= good
    print(("PASS " if good else "FAIL ")+label, "" if good else f"got={got} want={want}")
gid=db.upsert_game("HK","/nas/PC/HK","HK","folder",None,1,"portable","PC")
V=lambda: {k:v for k,v in db.get_nas_version_info(gid).items()}
db.record_scanned_nas_version(gid,"HK/hk v1.5 Build 100.rar","1.5","100",None,None)
check("scan stores pair", (V()["dotted"],V()["plain"],V()["manual"]), ("1.5","100",False))
db.set_nas_version_manual(gid,"1.5.1","105")
db.record_scanned_nas_version(gid,"HK/hk v1.5 Build 100.rar","1.5","100",None,None)
check("manual kept, same file", (V()["dotted"],V()["plain"],V()["manual"]), ("1.5.1","105",True))
db.record_scanned_nas_version(gid,"HK/hk.rar",None,None,None,None)
check("manual kept, new file w/o version", (V()["dotted"],V()["plain"],V()["manual"]), ("1.5.1","105",True))
db.record_scanned_nas_version(gid,"HK/hk v1.6 Build 120.rar","1.6","120",None,None)
check("new file with version replaces manual", (V()["dotted"],V()["plain"],V()["manual"]), ("1.6","120",False))
db.record_scanned_nas_version(gid,"HK/hk v1.7.rar","1.7",None,None,None)
check("new version-only file drops stale build", (V()["dotted"],V()["plain"]), ("1.7",None))
db.record_scanned_nas_version(gid,"HK/hk.rar",None,None,None,None)
check("auto value cleared when file loses version", (V()["dotted"],V()["plain"]), (None,None))
db.record_scanned_nas_version(gid,"HK/hk v2.0.rar","2.0",None,None,None)
db.record_scanned_nas_version(gid,"HK/hk v2.0.rar",None,None,None,None)
check("same file, nothing read this time: kept", V()["dotted"], "2.0")
# legacy row: value stored before source tracking, nothing readable now -> keep
g2=db.upsert_game("Old","/nas/PC/Old","Old","folder",None,1,"portable","PC"); db.set_nas_version(g2, dotted="2.0")
db.record_scanned_nas_version(g2,"Old/old.rar",None,None,None,None)
check("legacy value kept on first sourced scan", db.get_nas_version(g2)["dotted"], "2.0")
# install seeding + comparison + equivalence
db.record_scanned_nas_version(gid,"HK/hk v1.6 Build 120.rar","1.6","120",None,None)
db.record_install(gid,"/tmp/hk",None,"portable","","","native")
check("seed installed from NAS", (db.seed_installed_from_nas(gid), db.get_installed_version(gid)["dotted"], db.get_installed_version(gid)["plain"]), (True,"1.6","120"))
check("not newer when equal", db.nas_newer_than_installed(gid), False)
db.record_scanned_nas_version(gid,"HK/hk Build 130.rar",None,"130",None,None)
check("newer build only on NAS", db.nas_newer_than_installed(gid), True)
db.record_scanned_nas_version(gid,"HK/hk v1.6 Build 125.rar","1.6","125",None,None)
check("same version newer build", db.nas_newer_than_installed(gid), True)
db.set_installed_version_manual(gid,"1.7",None)
db.record_scanned_nas_version(gid,"HK/hk Build 140.rar",None,"140",None,None)
check("not comparable (dotted vs plain, no link)", db.nas_newer_than_installed(gid), False)
db.link_version_pair(gid,"1.8","140")
check("comparable via linked pair", db.nas_newer_than_installed(gid), True)
check("notify once", (db.mark_nas_update_notified(gid,"1.8"), db.mark_nas_update_notified(gid,"1.8")), (True,False))
# switch dlc
g3=db.upsert_game("MK8","/nas/Switch/MK8.xci","MK8","loose",None,1,"emulator","Switch")
db.record_scanned_nas_version(g3,"MK8 [x][v1966080] (1G+1U+48D).xci",None,"1966080",None,48)
check("switch update no + dlc", (db.get_nas_version_info(g3)["plain"], db.get_nas_version_info(g3)["dlc_count"]), ("1966080",48))
# site platforms
s=db.get_or_create_version_site_by_base_url("https://example.com/wiki", label="PCGW", auto_track=True)
s2=db.get_or_create_version_site_by_base_url("https://switchsite.example", label="SW", auto_track=True, platform="switch")
with db.get_connection() as c: c.execute("INSERT OR REPLACE INTO categories(folder_name, display_name, platform_type) VALUES('Switch','Switch','switch')")
check("site platforms", sorted((r["label"],r["platform"]) for r in db.get_version_sites()), [("PCGW","pc"),("SW","switch")])
check("PC game on PC site / not on Switch site", (db.game_on_site_platform(gid,s["id"]), db.game_on_site_platform(gid,s2["id"])), (True,False))
check("backfill filtered", ([r["id"] for r in db.get_backfill_candidates_for_site(s2["id"])]), [g3])
print("ALL PASS" if ok else "SOME FAILED")
