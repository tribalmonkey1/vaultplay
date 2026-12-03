import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
exec(open(_os.path.join(_HERE, "_app_harness.py")).read())
import db, shutil, threading, time as _t, tempfile, os
from ui import nas_monitor as nm
mon=w.nas_monitor; lbl=w.sidebar.nas_status
d=tempfile.mkdtemp(); open(os.path.join(d,"x"),"w").close()
db.set_setting("nas_path", d)
def step(label):
    mon.check_now(); pump(0.4)
    print(f"{label:34} state={mon.state:12} text={lbl.text()!r}")
step("NAS present")
shutil.rmtree(d); step("folder gone")
os.makedirs(d); step("empty folder (unmounted share)")
open(os.path.join(d,"x"),"w").close(); step("back again")
# hung mount: the check blocks for 7 s
real=nm.probe; gate=threading.Event()
nm.probe=lambda p: (gate.wait(7), real(p))[1]
mon.check_now(); t0=_t.time()
while mon.state!="unresponsive" and _t.time()-t0<8: pump(0.2)
print(f"{'hung mount':34} state={mon.state:12} after {_t.time()-t0:.1f}s text={lbl.text()!r}")
before=threading.active_count()
for _ in range(5): mon.check_now(); pump(0.1)
print("no extra threads while stuck:", threading.active_count()==before)
gate.set(); nm.probe=real; pump(0.6)
print(f"{'mount answers again':34} state={mon.state}")
mon.check_now(); pump(0.4); print(f"{'next check':34} state={mon.state:12} tooltip={lbl.toolTip()!r}")
db.set_setting("nas_path",""); step("no NAS path set")
print("ERRORS:", len(errors))
sys.stdout.flush(); os._exit(0)
