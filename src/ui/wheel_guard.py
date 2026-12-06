"""
wheel_guard.py — the mouse wheel scrolls the page, never a control under it.

Qt lets a dropdown, number box or slider take the wheel whenever the pointer
is over it, so scrolling down a settings page silently changes whichever
emulator/value the pointer happens to pass. One app-wide filter stops that:
a wheel event over one of those controls is handed to the nearest scrollable
area around it (the page) instead. An open dropdown list still scrolls
normally — that's its popup, not the control itself.

    install(app)   # once, right after QApplication is created
"""
from PyQt6.QtCore import QObject, QEvent
from PyQt6.QtWidgets import (QApplication, QComboBox, QAbstractSpinBox, QSlider,
                             QAbstractScrollArea)

_GUARDED = (QComboBox, QAbstractSpinBox, QSlider)


class _WheelGuard(QObject):
    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Wheel and isinstance(obj, _GUARDED):
            area = obj.parentWidget()
            while area is not None and not isinstance(area, QAbstractScrollArea):
                area = area.parentWidget()
            if area is not None:
                QApplication.sendEvent(area.viewport(), event)
            return True              # the control itself never sees it
        return False


def install(app: QApplication):
    guard = _WheelGuard(app)
    app.installEventFilter(guard)
    app._wheel_guard = guard          # keep a reference
    return guard
