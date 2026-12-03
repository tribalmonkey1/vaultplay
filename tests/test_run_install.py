"""run_install: every flow (portable / installer / ISO) and every failure
point makes the same calls, progress messages and result as the snapshot in
data/run_install_snapshot.json. Regenerate only on purpose:
    python3 tests/test_run_install.py --update"""
import sys, os, tempfile, importlib.util, itertools, subprocess
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t+'/v.db', HOME=t)
HERE = os.path.dirname(os.path.abspath(__file__)); SRC = os.path.normpath(os.path.join(HERE, '..', 'src')); sys.path.insert(0, SRC)
import db; db.init_db()
from pathlib import Path
def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path); m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m); return m
new = load(SRC + '/installer.py', 'inst_new')
db.set_setting("tmp_path", t + "/tmpbase"); db.add_install_path(t + "/games") if hasattr(db, "add_install_path") else None

STUBS = ["extract_archive", "tmp_has_contents", "_find_iso", "force_unmount_iso", "mount_iso", "unmount_iso",
         "find_installer_exe", "_prepare_prefix_baseline", "create_wine_prefix", "_resolve_actual_prefix",
         "map_all_drives", "install_redists", "_build_wine_env", "_snapshot_dir", "_wait_for_prefix_idle",
         "_detect_installed_exe", "extract_exe_icon", "_extract_launch_info", "create_direct_desktop",
         "_cleanup", "_store_redist_result", "_install_pending_addons", "_record_installed_version",
         "find_game_exe", "_resolve_wine_bin", "_game_engine"]
def run(mod, scenario):
    calls = []
    fails = scenario["fail"]
    def mk(name):
        def f(*a, **k):
            calls.append((name, tuple(("<Row>" if type(x).__name__ == "Row" else str(x)) for x in a if not callable(x)), tuple(sorted((kk, str(v)) for kk, v in k.items()))))
            r = {"extract_archive": name not in fails, "tmp_has_contents": scenario.get("tmp_has", False),
                 "_find_iso": None if name in fails else Path("/x/g.iso"),
                 "mount_iso": (None, None, None) if name in fails else ("/mnt/iso", "udisks", "/dev/loop0"),
                 "find_installer_exe": None if name in fails else Path("/x/setup.exe"),
                 "map_all_drives": {"d": Path("/mnt/nas")} if not scenario.get("nomap") else {},
                 "install_redists": ["vcrun"] if scenario.get("redfail") else [],
                 "_detect_installed_exe": (Path("/g/game.exe") if not scenario.get("noexe") else None, "/g", [Path("/g/game.exe")]),
                 "extract_exe_icon": "", "_extract_launch_info": ("cmd", "/g", "ico"),
                 "create_direct_desktop": "/d.desktop", "_install_pending_addons": {"failed": []},
                 "find_game_exe": None if name in fails else Path("/g/game.exe"),
                 "_resolve_wine_bin": "/proton/bin/wine", "_game_engine": None,
                 "_build_wine_env": {}, "_snapshot_dir": set(), "_resolve_actual_prefix": Path("/pfx")}.get(name)
            return r
        return f
    for n in STUBS: setattr(mod, n, mk(n))
    mod.db.record_install = lambda **k: calls.append(("record_install", (), tuple(sorted((a, str(b)) for a, b in k.items()))))
    def fake_run(cmd, **k):
        calls.append(("subprocess.run", tuple(cmd), ()))
        if "timeout" in fails: raise subprocess.TimeoutExpired(cmd, 1)
        if "nowine" in fails: raise FileNotFoundError()
    mod.subprocess.run = fake_run
    import protondb; protondb.get_version_path = lambda v: "/proton" if v else ""
    progs = []
    res = mod.run_install(scenario["gid"], dict(scenario["opts"]), lambda s, p, m: progs.append((s, p, m)))
    return calls, progs, res

def game(ft, tag, arch="g.rar"):
    return db.upsert_game(f"G-{ft}-{tag}", f"/nas/PC/G-{ft}-{tag}", "G", ft, arch, 100, tag, "PC")
db.upsert_category("PC", "PC")
scen = []
for ft, tag in [("rar", "portable"), ("folder", "portable"), ("rar", "installer"), ("folder", "installer"), ("rar", "iso"), ("7zip", "iso"), ("rar", "weird")]:
    gid = game(ft, tag)
    for fail in [set(), {"extract_archive"}, {"_find_iso"}, {"mount_iso"}, {"find_installer_exe"}, {"timeout"}, {"nowine"}, {"find_game_exe"}]:
        for extra in [{}, {"tmp_has": True}, {"redfail": True, "nomap": True}, {"noexe": True}]:
            for opts in [{}, {"redists": ["vcrun"], "proton_version": "GE-9", "cleanup_tmp": False, "selected_addon_ids": [1]}]:
                scen.append(dict(gid=gid, fail=fail, opts=opts, **extra))
import json, hashlib
def digest(r):
    calls, progs, res = r
    blob = json.dumps([calls, progs, sorted(res.items())], default=str).replace(t, "<TMP>")
    return hashlib.sha1(blob.encode()).hexdigest()
got = [digest(run(new, s)) for s in scen]
snap = os.path.join(HERE, "data", "run_install_snapshot.json")
if "--update" in sys.argv:
    json.dump(got, open(snap, "w"), indent=0); print("snapshot written:", len(got)); sys.exit(0)
want = json.load(open(snap))
bad = [i for i, (a, b) in enumerate(zip(got, want)) if a != b]
if len(got) != len(want): bad.append("count")
for i in bad[:5]:
    print("FAIL scenario", i, scen[i] if isinstance(i, int) else "")
print(f"{len(scen)} scenarios, {len(bad)} differ from snapshot")
print("ALL PASS" if not bad else "SOME FAILED")
sys.exit(1 if bad else 0)
