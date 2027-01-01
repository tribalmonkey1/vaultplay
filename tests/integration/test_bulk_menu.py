"""Library bulk-selection menu: for each mix of selected games (favorites,
hidden, collections, viewing a collection) the menu shows the same items,
and every item does the same thing, as the snapshot in
data/bulk_menu_snapshot.json. Regenerate only on purpose:
    python3 tests/integration/test_bulk_menu.py --update"""
from pathlib import Path
import sys
from _app_harness import errors, tmp, w
import db
import json, hashlib
from PyQt6.QtWidgets import QMenu, QInputDialog
lv = w.library_view
ids = [g["id"] for g in db.get_games_for_library()][:4]
LOG = []
# Game ids depend on the order the test scan found folders (differs between
# machines), so they're recorded as their position in `ids` instead.
def G(x):
    if isinstance(x, (set, list, tuple)):
        return sorted(f"g{ids.index(i)}" for i in x)
    return f"g{ids.index(x)}"
def rec(name, game_args=()):
    def f(*a, **k):
        a = [G(x) if i in game_args else str(x) for i, x in enumerate(a)]
        LOG.append((name, a, sorted((kk, str(v)) for kk, v in k.items())))
    return f
import ui.library.library_tools
ui.library.library_tools.verify_games = lambda _parent, game_ids: LOG.append(("verify_archives", G(game_ids), []))
db.add_game_to_collection = rec("add_game_to_collection", (1,))
db.remove_game_from_collection = rec("remove_game_from_collection", (1,))
db.set_completion_status = rec("set_completion_status", (0,))
db.create_collection = lambda name: (LOG.append(("create_collection", [name], [])), 7777)[1]
QInputDialog.getItem = staticmethod(lambda *a, **k: ("Weekend", True))
db.add_tag_to_game = rec("add_tag", (0,))
db.remove_tag_from_game = rec("remove_tag", (0,))
QInputDialog.getText = staticmethod(lambda *a, **k: ("  Road Trip  ", True))
lv._finish_bulk_action = rec("finish")
lv._bulk_add_favorites = rec("bulk_add_favorites", (0,))
lv._bulk_set_favorite = rec("bulk_set_favorite", (0,))
lv._bulk_set_hidden = rec("bulk_set_hidden", (0,))
lv._clear_selection = rec("clear_selection")
lv.bulk_metadata_refresh_requested.connect(lambda l: LOG.append(("refresh_emit", G(l), [])))

def structure(menu, depth=0):
    out = []
    for a in menu.actions():
        if a.isSeparator(): out.append("  " * depth + "---")
        else:
            out.append("  " * depth + a.text() + ("" if a.isEnabled() else " [disabled]"))
            if a.menu(): out += structure(a.menu(), depth + 1)
    return out
def leaves(menu):
    for a in menu.actions():
        if a.isSeparator(): continue
        if a.menu(): yield from leaves(a.menu())
        else: yield a

def run_case(case):
    out = []
    games = []
    for i, gid in enumerate(ids[:case["n"]]):
        games.append({"id": gid, "is_favorite": case["fav"][i], "is_hidden": case["hid"][i]})
    lv._all_games = games
    lv._selected_game_ids = set(g["id"] for g in games)
    member = case["member"]
    db.get_collections_for_tile_menu = lambda: [{"id": 1, "name": "RPGs"}, {"id": 2, "name": "Couch"}, {"id": 3, "name": "Empty"}]
    db.get_collection_ids_for_game = lambda gid: member.get(ids.index(gid), set())
    lv._filter_state.collection = case["viewing"]
    lv.page_title.setText("RPGs" if case["viewing"] else "Library")
    # 1. menu structure
    seen = {}
    def exec_capture(self, *a, **k):
        seen["s"] = structure(self); seen["n"] = len(list(leaves(self))); return None
    QMenu.exec = exec_capture
    lv._show_bulk_menu(None)
    out.append(seen.get("s"))
    # 2. click every item, one at a time
    for i in range(seen.get("n", 0)):
        LOG.clear()
        def exec_pick(self, *a, i=i, **k):
            return list(leaves(self))[i]
        QMenu.exec = exec_pick
        lv._selected_game_ids = set(g["id"] for g in games)
        lv._show_bulk_menu(None)
        # games are acted on in id order, and ids vary between runs (the
        # test scan is multi-threaded) — compare the calls, not their order
        out.append(sorted(LOG, key=repr))
    return out

cases = []
for n in (1, 3):
    for fav in ([0, 0, 0], [1, 1, 1], [1, 0, 0]):
        for hid in ([0, 0, 0], [1, 1, 1], [0, 1, 0]):
            for member in ({}, {0: {1}, 1: {1}, 2: {1}}, {0: {1, 2}}):
                for viewing in (None, 1):
                    cases.append(dict(n=n, fav=fav, hid=hid, member=member, viewing=viewing))
got = [hashlib.sha1(json.dumps(run_case(c), default=str).replace(str(tmp), "<TMP>").encode()).hexdigest() for c in cases]
snap = Path(__file__).resolve().parents[1] / "data" / "bulk_menu_snapshot.json"
if "--update" in sys.argv:
    json.dump(got, open(snap, "w"), indent=0); print("snapshot written:", len(got)); sys.exit(0)
want = json.load(open(snap))
bad = [i for i, (a, b) in enumerate(zip(got, want)) if a != b] + (["count"] if len(got) != len(want) else [])
for i in bad[:5]:
    print("FAIL case", i, cases[i] if isinstance(i, int) else "")
print(f"{len(cases)} cases, {len(bad)} differ from snapshot", "ERRORS:", len(errors))
print("ALL PASS" if not bad and not errors else "SOME FAILED")
sys.exit(1 if bad or errors else 0)
