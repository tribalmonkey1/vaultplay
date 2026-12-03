import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
exec(open(_os.path.join(_HERE, "test_smoke_app.py")).read().split('step("library tile menus")')[0])
def T(label, fn):
    try: fn(); pump(0.15)
    except Exception: errors.append(f"[{label}]\n"+traceback.format_exc())
from PyQt6.QtCore import QPoint
lv=w.library_view; dv=w.detail_view if hasattr(w,"detail_view") else None
step("library: sort / filters / search")
for i in range(lv.sort_combo.count()): T(f"sort {i}", lambda i=i: lv.sort_combo.setCurrentIndex(i))
for key in ("installed","uninstalled","favorites","recent","hidden","all","cat:PC","cat:PS1","cat:"):
    T(f"filter {key}", lambda k=key: lv.apply_filter(k))
T("search", lambda: (lv.search_box.setText("final"), pump(0.3), lv.search_box.setText("")))
step("library: multi-select + bulk")
lv.apply_filter("all"); lv.apply_filter("cat:"); pump(0.3)
ids=[g["id"] for g in lv._filtered]; print("ids", len(ids))
T("enter multi", lambda: lv._enter_multi_select(ids[0]))
T("toggle", lambda: lv._toggle_selection(ids[1]))
T("range", lambda: lv._range_select(ids[-1]))
T("bulk menu", lambda: lv._show_bulk_menu(QPoint(10,10)))
T("bulk fav", lambda: (lv._bulk_set_favorite(set(ids[:2]), True), lv._finish_bulk_action()))
T("clear", lambda: lv._clear_selection())
step("library: controller")
T("focus default", lambda: lv.controller_focus_default())
for d in ("right","down","left","up","right"): T(f"move {d}", lambda d=d: lv.controller_move(d))
T("ctx menu", lambda: lv.controller_context_menu())
T("ctrl favorite", lambda: lv.controller_favorite())
T("ctrl collection", lambda: lv.controller_collection())
T("ctrl scroll", lambda: lv.controller_scroll(200))
for n in ("sort","search","bell","refresh"):
    T(f"header {n}", lambda n=n: (lv.controller_header_set_visible(True), lv.controller_header_focus_item(n)))
T("header move", lambda: lv.controller_header_move("right"))
step("collections")
import db as _db
T("create coll", lambda: _db.create_collection_with_game("Test", ids[0]))
colls=_db.get_collections_for_tile_menu()
if colls:
    T("open coll", lambda: lv.apply_filter(f"coll:{colls[0]['id']}"))
    T("coll header", lambda: lv._refresh_collection_header())
    T("lock toggle", lambda: lv._on_collection_lock_btn_clicked())
    T("drop idx", lambda: lv._drop_index_at(QPoint(50,50)))
T("back to all", lambda: lv.apply_filter("all"))
step("detail + controller + actions")
for g in games[:3]:
    T("show detail", lambda g=g: w._show_game_detail(g["id"]))
    d=w.stack.currentWidget()
    T("ctrl default", lambda d=d: d.controller_focus_default())
    for mv in ("down","right","down","up","left"): T(f"detail move {mv}", lambda d=d,mv=mv: d.controller_move(mv))
    T("detail fav", lambda d=d: d._on_favorite_clicked())
    T("detail hide", lambda d=d: (d._on_hide_clicked(), d._on_hide_clicked()))
    T("detail lib buttons", lambda d=d,g=g: d._update_library_buttons(db.get_game(g["id"])))
    T("detail playing", lambda d=d,g=g: (d.set_currently_playing(g["id"]), d.set_currently_playing(None)))
    T("detail tags", lambda d=d: d._refresh_tags_display())
    T("detail back", lambda d=d: d.controller_back())
step("main window paths")
T("load library", lambda: w._load_library(reset_scroll=False))
T("playing indicator", lambda: w._set_currently_playing(games[0]["id"]) if hasattr(w,"_set_currently_playing") else None)
for name in [n for n in dir(w) if n.startswith("_on_ctrl_") and n not in ("_on_ctrl_connected","_on_ctrl_disconnected")][:30]:
    f=getattr(w,name)
    import inspect
    try: npar=len(inspect.signature(f).parameters)
    except Exception: continue
    if npar==0: T(name, f)
T("version tracker", lambda: w._open_version_tracker(games[0]["id"]) if hasattr(w,"_open_version_tracker") else None)
pump(1); thread_guard.shutdown_all()
print("\n==== ERRORS:", len(errors)); seen=set()
for e in errors:
    k=e.strip().splitlines()[-1][:200]+e.strip().splitlines()[0][:40]
    if k in seen: continue
    seen.add(k); print("-"*60); print(e[-1800:])
sys.stdout.flush(); os._exit(0)
