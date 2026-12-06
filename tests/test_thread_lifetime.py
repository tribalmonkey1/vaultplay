"""Background workers are deleted only after their thread has really
stopped. Workers emit their own finished signal as run()'s last line; a
handler that deleted the worker right then could destroy a still-running
QThread — the intermittent crash after a wishlist refresh. Here run() keeps
going a moment after emitting, which makes that race certain: the old way
crashes the process (checked in a child process), the new way doesn't."""
import os, sys, subprocess, textwrap
os.environ["QT_QPA_PLATFORM"] = "offscreen"
SRC = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")

prog = textwrap.dedent('''
    import sys, time
    sys.path.insert(0, %r)
    from PyQt6.QtCore import QCoreApplication, QThread, pyqtSignal, QTimer
    app = QCoreApplication([])
    class W(QThread):
        finished = pyqtSignal(int, int, int)
        def run(self):
            self.finished.emit(1, 1, 0)
            time.sleep(0.4)          # still returning when the handler runs
    w = W()
    if sys.argv[1] == "old":
        w.finished.connect(lambda f, c, e: w.deleteLater())
    else:
        from qt_threads import keep_until_finished, live_count
        keep_until_finished(w)
    w.finished.connect(lambda *a: None)
    w.start(); del w
    QTimer.singleShot(1500, app.quit)
    app.exec()
    if sys.argv[1] == "new":
        print("held after stop:", live_count())
    print("SURVIVED")
''' % SRC)
def run(mode):
    r = subprocess.run([sys.executable, "-c", prog, mode], capture_output=True, text=True, timeout=30)
    return r.returncode, r.stdout
rc_old, out_old = run("old")
check("old way (deleteLater from the worker's own finished): crashes", (rc_old != 0, "SURVIVED" in out_old), (True, False))
rc_new, out_new = run("new")
check("keep_until_finished: survives, and lets go once stopped",
      (rc_new, "held after stop: 0" in out_new, "SURVIVED" in out_new), (0, True, True))

src = open(os.path.join(SRC, "ui", "mw_updates.py")).read() + open(os.path.join(SRC, "wishlist_enrich.py")).read()
check("no worker deleted from its own finished handler any more",
      ("worker.deleteLater()" in src, "w.deleteLater()" in src), (False, False))
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
