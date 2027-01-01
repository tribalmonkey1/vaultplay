"""Personal data export/import: every section round-trips into a fresh
database (games matched by category + folder, added if the library doesn't
have them yet), merging keeps the larger playtime / later last-played, and
restore_installs re-creates a missing Wine prefix, rebuilds the launcher,
restores saves — and drops an install whose game files aren't on this PC."""
import os, sys, tempfile, json, shutil
from pathlib import Path
t = Path(tempfile.mkdtemp())
os.environ.update(VAULTPLAY_CONFIG_DIR=str(t / "cfg"), VAULTPLAY_DB_PATH=str(t / "a.db"),
                  HOME=str(t))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db; db.init_db()
from storage import personal_data as pd
ok = True
def check(label, cond):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + label)

def add_game(folder, cat="PC"):
    with db.get_connection() as c:
        c.execute("INSERT OR IGNORE INTO categories (folder_name, display_name) VALUES (?, ?)", (cat, cat))
        return c.execute("INSERT INTO games (folder_name, nas_path, display_name, category) "
                         "VALUES (?, ?, ?, ?)", (folder, f"/nas/{cat}/{folder}", folder, cat)).lastrowid

# ── source library ──
g1, g2, g3 = add_game("Hades"), add_game("Celeste"), add_game("Zelda", "Switch")
with db.get_connection() as c:
    c.execute("INSERT INTO game_state (game_id, is_favorite, completion_status, playtime_minutes, "
              "last_played, notes) VALUES (?, 1, 'completed', 600, '2026-11-01 10:00:00', 'great')", (g1,))
    c.execute("INSERT INTO game_state (game_id, is_hidden, playtime_minutes) VALUES (?, 1, 30)", (g2,))
    c.execute("INSERT INTO metadata (game_id, title, user_edited) VALUES (?, 'Hades (Edited)', 1)", (g1,))
    c.execute("INSERT INTO metadata (game_id, title) VALUES (?, 'Celeste')", (g2,))
    tid = c.execute("INSERT INTO tags (name) VALUES ('roguelike')").lastrowid
    c.execute("INSERT INTO game_tags(game_id,tag_id) VALUES (?, ?)", (g1, tid))
    cid = c.execute("INSERT INTO collections (name) VALUES ('Couch')").lastrowid
    c.execute("INSERT INTO collection_games VALUES (?, ?, 0)", (cid, g2))
    c.execute("INSERT INTO collection_games VALUES (?, ?, 1)", (cid, g1))
    c.execute("UPDATE categories SET blacklisted=1, display_name='Nintendo' WHERE folder_name='Switch'")
    sid = c.execute("INSERT INTO version_sites (label, base_url) VALUES ('Site', 'https://x/')").lastrowid
    c.execute("INSERT INTO version_trackers (game_id, site_id, path, dotted_version) VALUES (?, ?, 'hades', '1.38')", (g1, sid))
    c.execute("INSERT INTO version_equivalences (game_id, plain_value, dotted_value) VALUES (?, '123', '1.38')", (g1,))
db.set_setting("sgdb_api_key", "SECRET")
db.set_setting("accent_color", "#5b8dee")
db.set_setting("version_check_last_run_at", "2026-12-01")

# installs: g1 portable (files outside prefix, prefix gone), g2 files missing
games_dir = t / "Games" / "Hades"; games_dir.mkdir(parents=True)
(games_dir / "Hades.exe").write_text("x")
pfx = t / "prefixes" / "hades"
with db.get_connection() as c:
    c.execute("INSERT INTO installs (game_id, install_path, wine_prefix, exe_path, game_path, "
              "proton_version, redists) VALUES (?, ?, ?, ?, ?, '', '[\"vcrun2019\"]')",
              (g1, str(games_dir), str(pfx), str(games_dir / "Hades.exe"), str(games_dir)))
    c.execute("INSERT INTO installs (game_id, install_path, wine_prefix, exe_path) "
              "VALUES (?, ?, ?, ?)", (g2, str(t / "gone"), str(t / "prefixes" / "celeste"),
                                      str(t / "gone" / "Celeste.exe")))

out = t / "mine.json"
summ = pd.write_export(out)
data = json.loads(out.read_text())
check("export has all four sections", data["sections"] == list(pd.SECTIONS))
check("settings include API keys", data["settings"].get("sgdb_api_key") == "SECRET")
check("…but not this run's timestamps", "version_check_last_run_at" not in data["settings"])
check("only manually edited metadata is exported",
      [g["key"] for g in data["library"]["games"] if g.get("metadata")] == [["PC", "Hades"]])
check("summary counts", summ["library"]["games"] == 2 and summ["trackers"]["trackers"] == 1
      and summ["installs"]["installs"] == 2)

# ── fresh PC: empty DB, nothing scanned; one game already there with more playtime
os.environ["VAULTPLAY_DB_PATH"] = str(t / "b.db")
import importlib, db.core as core
importlib.reload(core)
db.init_db()
pre = add_game("Celeste")
with db.get_connection() as c:
    c.execute("INSERT INTO game_state (game_id, playtime_minutes, last_played) VALUES (?, 90, '2026-12-05 09:00:00')", (pre,))

rep = pd.import_data(pd.read_file(out))
ids = {(r["category"], r["folder_name"]): r["id"] for r in db.get_all_games()} \
    if db.get_all_games() else {}
with db.get_connection() as c:
    rows = {(r["category"], r["folder_name"]): r["id"] for r in c.execute("SELECT * FROM games")}
    h, ce, z = rows[("PC", "Hades")], rows[("PC", "Celeste")], rows[("Switch", "Zelda")]
    st_h = dict(c.execute("SELECT * FROM game_state WHERE game_id=?", (h,)).fetchone())
    st_c = dict(c.execute("SELECT * FROM game_state WHERE game_id=?", (ce,)).fetchone())
    title = c.execute("SELECT title FROM metadata WHERE game_id=?", (h,)).fetchone()["title"]
    tags = [r[0] for r in c.execute("SELECT t.name FROM game_tags gt JOIN tags t ON t.id=gt.tag_id WHERE gt.game_id=?", (h,))]
    coll = [r[0] for r in c.execute("SELECT game_id FROM collection_games ORDER BY sort_order")]
    cat = dict(c.execute("SELECT * FROM categories WHERE folder_name='Switch'").fetchone())
    tr = c.execute("SELECT dotted_version FROM version_trackers WHERE game_id=?", (h,)).fetchone()
    eq = c.execute("SELECT dotted_value FROM version_equivalences WHERE game_id=?", (h,)).fetchone()
check("games the library didn't have are added", rep["games_added"] == 2 and z)
check("state imported", st_h["is_favorite"] == 1 and st_h["completion_status"] == "completed"
      and st_h["notes"] == "great" and st_h["playtime_minutes"] == 600)
check("merge keeps the larger playtime and later last-played",
      st_c["playtime_minutes"] == 90 and st_c["last_played"].startswith("2026-12-05")
      and st_c["is_hidden"] == 1)
check("manual metadata edit imported", title == "Hades (Edited)")
check("tags + collection order imported", tags == ["roguelike"] and coll == [ce, h])
check("category name / blacklist imported", cat["display_name"] == "Nintendo" and cat["blacklisted"] == 1)
check("tracker + equivalence imported", tr and tr[0] == "1.38" and eq and eq[0] == "1.38")
check("settings imported", db.get_setting("sgdb_api_key") == "SECRET"
      and db.get_setting("accent_color") == "#5b8dee")
check("installs imported", sorted(rep["installs"]) == sorted([h, ce]))

# second import is idempotent (no duplicate collections/tags)
pd.import_data(pd.read_file(out))
with db.get_connection() as c:
    check("re-import adds no duplicates",
          c.execute("SELECT COUNT(*) FROM collections").fetchone()[0] == 1
          and c.execute("SELECT COUNT(*) FROM tags").fetchone()[0] == 1
          and c.execute("SELECT COUNT(*) FROM version_sites").fetchone()[0] == 1)

# ── restore_installs with the heavy parts stubbed
from install import installer
from saves import save_restore
made, redists, regen = [], [], []
def fake_create(path, progress_cb=None, wine_bin="wine"):
    Path(path).mkdir(parents=True, exist_ok=True); (Path(path) / "system.reg").write_text("")
    made.append(Path(path).name); return True
installer.create_wine_prefix = fake_create
installer.map_all_drives = lambda p: {}
installer.rerun_redists = lambda gid, r, force=True, progress_cb=None: redists.append((gid, r)) or {}
installer.regenerate_launch = lambda gid, pv, ignore_shortcuts=False: regen.append(gid) or {"success": True}
save_restore.auto_restore_after_install = lambda gid, **kwargs: {"status": "restored", "errors": []}
seen = []
r = pd.restore_installs(rep["installs"], progress=lambda d, n, txt: seen.append(d))
check("missing prefix re-created", made == ["hades"] and "Hades" in r["prefixes_created"][0])
check("…with its redistributables", redists == [(h, ["vcrun2019"])])
check("launcher rebuilt, saves restored", regen == [h] and r["saves"])
check("install whose files are missing is dropped",
      r["missing_files"] and db.get_game(ce)["is_installed"] in (0, None, False))
r2 = pd.restore_installs([h])
check("existing prefix isn't re-created", made == ["hades"] and not r2["prefixes_created"])

bad = t / "bad.json"; bad.write_text('{"x": 1}')
try:
    pd.read_file(bad); check("foreign file rejected", False)
except ValueError:
    check("foreign file rejected", True)

shutil.rmtree(t, ignore_errors=True)
print("ALL PASSED" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
