"""Wishlist safety net: one removed-items file, written only when items leave
(or come back), kept 30 days but always the 20 most recent; survives a wiped
or damaged wishlist and a damaged removed file; old snapshot backups are
folded in once and their folder deleted."""
import os, sys, tempfile, json, time
from pathlib import Path
t = Path(tempfile.mkdtemp())
os.environ.update(VAULTPLAY_CONFIG_DIR=str(t), VAULTPLAY_DB_PATH=str(t / "v.db"), HOME=str(t))
sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")))
import db; db.init_db()
import wishlist_store as ws
wl = t / "wl"; wl.mkdir(); db.set_setting("wishlist_path", str(wl))
removed_file = wl / "wishlist_removed.json"
ok = True
def check(label, cond):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + label)
def ids(): return [i["id"] for i in ws.load()["items"]]
def removed(): return [r["item"]["title"] for r in ws.get_removed_items()]

for n in ("Ys X", "Silksong", "Metroid Prime 4", "Hades II"):
    ws.add_item(n)
check("adding items writes no removed file", not removed_file.exists())
a, b, c, d = ids()
ws.reorder_items([d, c, b, a]); ws.update_item(a, notes="hype")
check("reorder + edit write no removed file", not removed_file.exists())
check("no old snapshot folder is created", not (wl / "wishlist_backups").exists())

ws.remove_item(b)
r = ws.get_removed_items()
check("removed item is listed", [x["item"]["title"] for x in r] == ["Silksong"])
check("…stamped now, kept 30 days", abs(r[0]["removed_at"] - time.time()) < 60
      and abs(r[0]["kept_until"] - r[0]["removed_at"] - 30 * 86400) < 1)
m = removed_file.stat().st_mtime_ns
ws.reorder_items([a, c, d]); ws.update_item(c, notes="x")
check("later reorder/edit don't rewrite it", removed_file.stat().st_mtime_ns == m)

ws.restore_items([r[0]["item"]])
check("restored item is back on the wishlist", b in ids())
check("…and no longer listed as removed", removed() == [])

# keep rule: 30 days, but always the 20 newest
now = time.time()
old = [{"item": {"id": f"old{i}", "title": f"Old {i}"}, "removed_at": now - (40 + i) * 86400} for i in range(25)]
new = [{"item": {"id": f"new{i}", "title": f"New {i}"}, "removed_at": now - i * 86400} for i in range(5)]
kept = ws._prune_removed(old + new, now)
check("all within 30 days kept + topped up to 20 with the newest older ones",
      len(kept) == 20 and all(e in kept for e in new) and kept[5]["item"]["id"] == "old0")
recent = [{"item": {"id": f"r{i}", "title": f"R {i}"}, "removed_at": now - i * 3600} for i in range(30)]
check("more than 20 within 30 days: all kept", len(ws._prune_removed(recent, now)) == 30)

# a wiped wishlist: everything recoverable
ws._read_modify_write(lambda data: data.__setitem__("items", []))
check("wiped wishlist: all 4 items restorable", sorted(removed()) == sorted(["Ys X", "Silksong", "Metroid Prime 4", "Hades II"]))
ws.restore_items([x["item"] for x in ws.get_removed_items()])
check("…and all 4 back", len(ids()) == 4 and removed() == [])

# damaged wishlist.json: no false "everything removed"
before = removed_file.read_text()
(wl / "wishlist.json").write_text("{broken")
check("damaged wishlist: write refused", ws.add_item("Should not save") is None or not (wl / "wishlist.json").read_text().startswith("{\""))
check("…and nothing recorded as removed", removed_file.read_text() == before)
ws._save({"version": 1, "items": [{"id": a, "title": "Ys X"}, {"id": b, "title": "Silksong"},
                                  {"id": c, "title": "Metroid Prime 4"}, {"id": d, "title": "Hades II"}]})

# damaged removed file: the previous copy is used
ws.remove_item(d)
ws.remove_item(c)
removed_file.write_text("{garbage")
check("damaged removed file: .prev copy used", "Hades II" in removed())

# moving over from the old snapshot folder
legacy = wl / "wishlist_backups"; legacy.mkdir()
snap = {"version": 1, "items": [{"id": a, "title": "Ys X"}, {"id": "gone1", "title": "Starfield"},
                                {"id": "gone2", "title": "Avowed"}]}
p = legacy / "wishlist-20261101-120000-000.json"; p.write_text(json.dumps(snap))
ts = time.time() - 5 * 86400; os.utime(p, (ts, ts))
got = {x["item"]["title"]: x for x in ws.get_removed_items()}
check("old backups: removed items carried over", {"Starfield", "Avowed"} <= set(got))
check("…dated by the snapshot", abs(got["Starfield"]["removed_at"] - ts) < 2)
check("…items still on the wishlist not listed", "Ys X" not in got)
check("…old folder deleted", not legacy.exists())
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
