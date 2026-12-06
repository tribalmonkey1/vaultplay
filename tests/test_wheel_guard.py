"""The mouse wheel over a dropdown / number box / slider scrolls the page
instead of changing the control."""
import os, sys
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")))
from PyQt6.QtWidgets import (QApplication, QScrollArea, QWidget, QVBoxLayout, QComboBox,
                             QSpinBox, QSlider, QLabel)
from PyQt6.QtCore import Qt, QPoint, QPointF
from PyQt6.QtGui import QWheelEvent
app = QApplication([])
from ui import wheel_guard
wheel_guard.install(app)
ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")

page = QWidget(); lay = QVBoxLayout(page)
combo = QComboBox(); combo.addItems(["DuckStation", "PCSX2", "RPCS3", "PPSSPP"]); combo.setCurrentIndex(1)
spin = QSpinBox(); spin.setRange(0, 100); spin.setValue(50)
slider = QSlider(Qt.Orientation.Horizontal); slider.setRange(0, 100); slider.setValue(50)
lay.addWidget(combo); lay.addWidget(spin); lay.addWidget(slider)
for i in range(60):
    lay.addWidget(QLabel(f"row {i}"))
area = QScrollArea(); area.setWidget(page); area.setWidgetResizable(True); area.resize(400, 300); area.show()
app.processEvents()
bar = area.verticalScrollBar()

def wheel(w, dy=-120):
    pos = QPointF(w.width() / 2, w.height() / 2)
    ev = QWheelEvent(pos, QPointF(w.mapToGlobal(pos.toPoint())), QPoint(0, 0), QPoint(0, dy),
                     Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                     Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(w, ev); app.processEvents()

for w, name, get, before in ((combo, "dropdown", combo.currentIndex, 1),
                             (spin, "number box", spin.value, 50),
                             (slider, "slider", slider.value, 50)):
    bar.setValue(0)
    wheel(w)
    check(f"{name} unchanged by the wheel", get(), before)
    check(f"…the page scrolled instead", bar.value() > 0, True)
# a dropdown outside any scrollable page: still unchanged
lone = QComboBox(); lone.addItems(["a", "b", "c"]); lone.setCurrentIndex(1); lone.show(); app.processEvents()
wheel(lone)
check("dropdown outside a page: unchanged", lone.currentIndex(), 1)
# choosing with the keyboard / clicking still works
combo.setCurrentIndex(2)
check("dropdown can still be changed normally", combo.currentText(), "RPCS3")
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
