"""install_console_game: every platform shape (single file, folder, archive,
PS3 game root, emulator-installed .cia/.vpk) and every refusal / failure
gives the same result, files on disk, progress and recorded install as the
snapshot in data/console_install_snapshot.json. Regenerate only on purpose:
    python3 tests/emulation/test_console_install.py --update"""
import os, sys, tempfile, json, hashlib, shutil
from pathlib import Path
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + '/v.db', HOME=t)
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db; db.init_db()
from emulation import console_games as cg
from install import installer
from emulation import console_assist

CATS = {"switch": "switch", "ps1": "ps1", "3ds": "3ds", "ps3": "ps3", "vita": "vita", "PC": "pc"}
for folder, plat in CATS.items():
    db.upsert_category(folder, folder); db.set_category_platform(folder, plat)

def build(root, shape):
    nas = root / "nas"
    if shape == "switch_file":
        p = nas / "switch" / "Zelda [0100][v0].xci"; p.parent.mkdir(parents=True); p.write_bytes(b"x" * 10)
        return "switch", p, "Zelda [0100][v0]", None, None
    if shape == "ps1_folder":
        p = nas / "ps1" / "Crash"; p.mkdir(parents=True); (p / "Crash.chd").write_bytes(b"c"); (p / "notes.txt").write_text("n")
        return "ps1", p, "Crash", "folder", None
    if shape == "3ds_archive":
        p = nas / "3ds" / "Pokemon X (USA).7z"; p.parent.mkdir(parents=True); p.write_bytes(b"7z")
        return "3ds", p, "Pokemon X (USA)", "7zip", p.name
    if shape == "3ds_folder_archive":
        p = nas / "3ds" / "Mario"; p.mkdir(parents=True); (p / "Mario (USA).7z").write_bytes(b"7z")
        return "3ds", p, "Mario", "7zip", "Mario (USA).7z"
    if shape == "ps3_nested":
        p = nas / "ps3" / "Demons Souls"; (p / "BLUS30443" / "PS3_GAME" / "USRDIR").mkdir(parents=True)
        (p / "BLUS30443" / "PS3_GAME" / "USRDIR" / "EBOOT.BIN").write_bytes(b"e"); (p / "BLUS30443" / "PS3_DISC.SFB").write_bytes(b"s")
        return "ps3", p, "Demons Souls", "folder", None
    if shape == "vita_vpk":
        p = nas / "vita" / "Persona 4"; p.mkdir(parents=True); (p / "Persona 4.vpk").write_bytes(b"v")
        return "vita", p, "Persona 4", "folder", None
    if shape == "pc":
        p = nas / "PC" / "HL2"; p.mkdir(parents=True); (p / "setup.exe").write_bytes(b"x")
        return "PC", p, "HL2", "folder", None

def run(sc, out):
    root = Path(tempfile.mkdtemp(dir=t))
    cat, nas, folder, ftype, arch = build(root, sc["shape"])
    with db.get_connection() as c:
        c.execute("DELETE FROM games")
    gid = db.upsert_game(folder, str(nas), folder, ftype, arch, 10, "emulator", cat)
    calls, progs = [], []
    db.set_setting("nas_path", str(root / "nas") if sc["nasroot"] else "")
    db.record_install = lambda **k: calls.append(("record_install", sorted(k.items())))
    db.seed_installed_from_nas = lambda g: calls.append(("seed",))
    def extract(src, a, ft, work, prog):
        # Replacement files are extracted alongside the still-usable install.
        # Compare the logical destination, excluding the random staging name.
        target = Path(install_root) / folder
        if sc["preexist"] and not cg._GAME_ROOT_MARKER.get(CATS[cat]):
            assert (target / "old.bin").read_bytes() == b"o"
            assert work.parent.parent == target.parent and work.parent.name.startswith(".vaultplay-replace-")
        else:
            target = work
        calls.append(("extract", src, a, ft, str(target)))
        if sc["extractfail"]: return False
        Path(work).mkdir(parents=True, exist_ok=True)
        (Path(work) / (Path(a).stem + ".3ds")).write_bytes(b"rom")
        (Path(work) / "extra.cia").write_bytes(b"dlc") if sc["cia"] else None
        return True
    installer.extract_archive = extract
    cg._install_console_addons = lambda g, d, p: calls.append(("addons", str(d))) or sc["addonfail"]
    mode = sc["assist"]
    console_assist.prepare = (lambda plat, dest: None) if mode == "none" else \
        ((lambda plat, dest: (_ for _ in ()).throw(RuntimeError("boom"))) if mode == "raise" else
         (lambda plat, dest: {"items": [{"path": str(dest), "target": mode == "done"}]}))
    console_assist.main_item = lambda a: None if mode == "extras" else a["items"][0]
    console_assist.complete = lambda g, a, d: calls.append(("complete", str(d))) or {"success": True, "done": "emu"}
    install_root = {"normal": str(root / "games"), "home": t, "nas": str(root / "nas" / "x"),
                    "inside": str(nas) if nas.is_dir() else str(root / "games")}[sc["dest"]]
    if sc["preexist"]:
        (Path(install_root) / folder / "old.bin").parent.mkdir(parents=True, exist_ok=True)
        (Path(install_root) / folder / "old.bin").write_bytes(b"o")
    if sc["nasgone"]:
        shutil.rmtree(root / "nas")
    res = cg.install_console_game(gid, install_root, lambda s, p, m: progs.append((s, p, m)))
    files = sorted(str(p.relative_to(root)) for p in root.rglob("*")) if root.exists() else []
    # Per-file copy progress ("Copying <file>…  n / m MB") follows the order
    # the filesystem lists files in, which differs between machines — leave it
    # out; every other progress step is compared in order.
    progs = [p for p in progs if not (p[0] == "Copying" and p[2].endswith(" MB"))]
    blob = json.dumps([res, calls, progs, files], default=str, sort_keys=True)
    blob = blob.replace(str(root), "<ROOT>").replace(t, "<HOME>")
    out.append(blob)

base = dict(shape="switch_file", dest="normal", nasroot=0, nasgone=0, preexist=0, extractfail=0,
            addonfail=[], assist="none", cia=0)
axes = dict(shape=["switch_file", "ps1_folder", "3ds_archive", "3ds_folder_archive", "ps3_nested", "vita_vpk", "pc"],
            dest=["normal", "home", "nas", "inside"], nasroot=[0, 1], nasgone=[0, 1], preexist=[0, 1],
            extractfail=[0, 1], addonfail=[[], ["DLC 1"]], assist=["none", "raise", "extras", "done", "pending"], cia=[0, 1])
scen = []
for shape in axes["shape"]:
    for k, vals in axes.items():
        if k == "shape": continue
        for v in vals:
            scen.append({**base, "shape": shape, k: v})
    scen.append({**base, "shape": shape, "assist": "extras", "cia": 1, "addonfail": ["U"], "preexist": 1})
    scen.append({**base, "shape": shape, "dest": "nas", "nasroot": 1})
got = []
for s in scen:
    run(s, got)
got = [hashlib.sha1(b.encode()).hexdigest() for b in got]
snap = Path(__file__).resolve().parents[1] / "data" / "console_install_snapshot.json"
if "--update" in sys.argv:
    json.dump(got, open(snap, "w"), indent=0); print("snapshot written:", len(got)); sys.exit(0)
want = json.load(open(snap))
bad = [i for i, (a, b) in enumerate(zip(got, want)) if a != b] + (["count"] if len(got) != len(want) else [])
for i in bad[:5]:
    print("FAIL scenario", i, scen[i] if isinstance(i, int) else "")
print(f"{len(scen)} scenarios, {len(bad)} differ from snapshot")
print("ALL PASS" if not bad else "SOME FAILED")
sys.exit(1 if bad else 0)
