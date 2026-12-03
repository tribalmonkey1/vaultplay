import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
exec(open(_os.path.join(_HERE, "_bench_harness.py")).read().split("from ui.main_window import MainWindow")[0].replace("N=int(sys.argv[1]) if len(sys.argv)>1 else 3000","N=400"))
from ui.main_window import MainWindow
w=MainWindow(); w.resize(1600,1000); w.show()
for _ in range(10): app.processEvents()
lv=w.library_view
# mark a few installed so the Installed filter has tiles
with db.get_connection() as c:
    ids=[r[0] for r in c.execute("SELECT id FROM games LIMIT 17")]
for g in ids: db.record_install(g, "/tmp/x%d"%g, None, "portable", "", "", "native")
w._load_library(reset_scroll=False); app.processEvents()
bad_total=0
def check(label):
    global bad_total
    app.processEvents()
    widths={t.width() for t in lv._tiles.values()}
    bad=[t for t in lv._tiles.values() if t.width()!=lv._tile_w or t.tile_width!=lv._tile_w]
    bad_total+=len(bad)
    print(f"{label:34s} tile_w={lv._tile_w} live={len(lv._tiles)} widths={sorted(widths)} wrong={len(bad)}")
check("medium start")
for size in ("large","medium","small","large"):
    db.set_setting("tile_size", size); lv._rebuild(); check(f"tile_size -> {size}")
    for k in ("installed","all","installed","all","uninstalled","cat:PC","cat:"):
        lv.apply_filter(k); check(f"   filter {k}")
print("TOTAL WRONG:", bad_total); sys.stdout.flush(); os._exit(0)
