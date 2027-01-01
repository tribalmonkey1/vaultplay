import os, sys, tempfile, time, random, cProfile, pstats, io
t=tempfile.mkdtemp(); os.environ.update(QT_QPA_PLATFORM="offscreen", VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t+"/v.db", VAULTPLAY_CACHE_DIR=t+"/c", HOME=t)
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import requests; requests.Session.request=lambda *a,**k: (_ for _ in ()).throw(requests.ConnectionError())
import subprocess
class P:
    def __init__(s,*a,**k): s.returncode=0; s.pid=0
    def poll(s): return 0
    def wait(s,*a,**k): return 0
    def communicate(s,*a,**k): return (b"",b"")
subprocess.Popen=P
from PyQt6.QtWidgets import QApplication
app=QApplication(["vaultplay"])
import db
from core import thread_guard
thread_guard.install()
db.init_db()
db.set_setting("setup_complete","true"); db.set_setting("first_run_complete","true")
random.seed(0)
words="final fantasy dark souls halo doom quake mega man zelda metroid half life portal crash spyro tomb raider".split()


def seed_library(N):
    t0=time.perf_counter()
    cats=["PC","PS1","PS2","Switch","SNES"]
    with db.get_connection() as c:
        for cat in cats: c.execute("INSERT OR IGNORE INTO categories(folder_name, display_name) VALUES(?,?)",(cat,cat))
    for i in range(N):
        title=" ".join(random.sample(words,3))+f" {i%40}"
        cat=random.choice(cats)
        gid=db.upsert_game(f"{title}-{i}", f"/nas/{cat}/{title}", title, "folder", None, 1, "portable", cat)
    print(f"insert {N}: {time.perf_counter()-t0:.2f}s  ({(time.perf_counter()-t0)/N*1000:.2f} ms/game via upsert_game)")


if __name__ == "__main__":
    seed_library(int(sys.argv[1]) if len(sys.argv) > 1 else 3000)
    from ui.window.main_window import MainWindow
    w=MainWindow(); w.resize(1600,1000); w.show()
    for _ in range(10): app.processEvents()
    def timeit(label, fn, n=5):
        ts=[]
        for _ in range(n):
            a=time.perf_counter(); fn(); app.processEvents(); ts.append(time.perf_counter()-a)
        print(f"{label}: {min(ts)*1000:.0f} ms")
    timeit("db.get_games_for_library", db.get_games_for_library)
    timeit("MainWindow._load_library (full reload)", lambda: w._load_library(reset_scroll=False))
    lv=w.library_view
    timeit("library _rebuild (All Games, collapse)", lambda: lv._rebuild())
    pr=cProfile.Profile(); pr.enable(); w._load_library(reset_scroll=False); app.processEvents(); pr.disable()
    s=io.StringIO(); pstats.Stats(pr,stream=s).sort_stats("cumulative").print_stats(18); print(s.getvalue()[:4000])
    sys.stdout.flush(); os._exit(0)
