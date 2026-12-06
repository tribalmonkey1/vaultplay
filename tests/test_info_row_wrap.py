"""Info card rows: a value that wraps gets the height for all its lines
instead of being cut off top and bottom ("Platinum  (153 reports)")."""
import os, sys, tempfile
os.environ["QT_QPA_PLATFORM"] = "offscreen"
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t)
sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")))
from PyQt6.QtWidgets import QApplication, QWidget, QVBoxLayout
app = QApplication([])
from ui.detail_widgets import _InfoRow, _WrapLabel
ok = True
def check(label, cond):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + label)

def layout(width, value):
    card = QWidget(); lay = QVBoxLayout(card); card.setFixedWidth(width)
    row = _InfoRow("ProtonDB", value); lay.addWidget(row); card.show()
    for _ in range(5): app.processEvents()
    v = row.findChild(_WrapLabel)
    return card, v, v.height(), v.heightForWidth(v.width()), v.fontMetrics().height()

_c1, v, h, need, line = layout(250, "Platinum  (153 reports)")
check(f"narrow card: wraps to 2+ lines ({need}px vs {line}px a line)", need >= 2 * line)
check(f"narrow card: row is tall enough to show them ({h} >= {need})", h >= need)
_c2, v, h, need, line = layout(450, "Platinum  (153 reports)")
check(f"wide card: stays one line ({h}px)", h < 2 * line)
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
