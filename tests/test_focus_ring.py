import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
exec(open(_os.path.join(_HERE, "_app_harness.py")).read())
w._load_library(); pump(0.3)
cx=getattr(w,"_cx",None); print("controller ext:", cx is not None)
sb=w.sidebar
def ring(): return [k for k,i in sb.items.items() if i._focused]
cx.set_mode("pad"); w._ctrl_set_zone("sidebar"); pump(0.1)
print("pad, sidebar focus:", ring())
cx.set_mode("kbm"); pump(0.1)
print("after mouse/keyboard:", ring(), "| #sb_item border transparent:", all("transparent" in i.styleSheet().split("border:")[1] for i in sb.items.values() if "border:" in i.styleSheet()))
cx.set_mode("pad"); pump(0.1)
print("controller again (same row back):", ring())
# content zone
w._ctrl_set_zone("content"); pump(0.1)
cw=w._ctrl_content_widget(); print("content zone ring:", getattr(cw,"_ctrl_focus_visible",None) if hasattr(cw,"_ctrl_focus_visible") else "n/a", "| sidebar ring:", ring())
cx.set_mode("kbm"); pump(0.1); print("kbm, sidebar ring:", ring())
cx.set_mode("pad"); pump(0.1); print("pad, sidebar ring stays off in content zone:", ring())
print("ERRORS:", len(errors))
sys.stdout.flush(); os._exit(0)
