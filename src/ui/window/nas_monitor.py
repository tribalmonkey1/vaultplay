"""
ui.window.nas_monitor — live NAS connection status for the sidebar indicator.

Checks the NAS path every CHECK_INTERVAL_MS (and on demand) in a background
thread — a dropped CIFS/NFS mount can block a stat() for a long time, so the
UI thread never touches it. A check that hasn't answered after
CHECK_TIMEOUT_S counts as "not responding"; no second check starts while one
is still stuck.

States emitted with status_changed(state, path):
  "connected"      the path is a folder with something in it
  "disconnected"   missing, not a folder, or empty (an unmounted share
                   usually leaves its empty mount-point folder behind)
  "unresponsive"   the check hung (a dead network mount)
  "unconfigured"   no NAS path set
"""

import logging
import os
import threading
import time

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

import db

log = logging.getLogger(__name__)

CHECK_INTERVAL_MS = 10_000
CHECK_TIMEOUT_S = 5.0


def probe(path: str) -> str:
    """Blocking check of one path. Run it off the UI thread."""
    if not path or path.strip() in ("", "/"):
        return "unconfigured"
    try:
        if not os.path.isdir(path):
            return "disconnected"
        with os.scandir(path) as it:
            return "connected" if next(it, None) is not None else "disconnected"
    except OSError:
        return "disconnected"


class NasMonitor(QObject):
    status_changed = pyqtSignal(str, str)      # state, path
    _result = pyqtSignal(int, str, str)        # check id, state, path (worker → UI)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.state = None
        self.path = ""
        self.last_checked = None                # time.time() of the last answer
        self._seq = 0
        self._pending = None                    # (check id, started monotonic)
        self._result.connect(self._on_result)
        self._timer = QTimer(self)
        self._timer.setInterval(CHECK_INTERVAL_MS)
        self._timer.timeout.connect(self.check_now)
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(self._on_timeout)

    def start(self):
        self._timer.start()
        self.check_now()

    def stop(self):
        self._timer.stop()
        self._timeout.stop()

    def check_now(self):
        """Start a check unless one is still running (a hung mount must not
        pile up threads)."""
        if self._pending is not None:
            return
        path = db.get_setting("nas_path", "") or ""
        self._seq += 1
        seq = self._seq
        self._pending = (seq, time.monotonic())
        self._timeout.start(int(CHECK_TIMEOUT_S * 1000))

        def run():
            state = probe(path)
            try:
                self._result.emit(seq, state, path)
            except RuntimeError:
                pass                            # app closing: monitor deleted

        threading.Thread(target=run, name="nas-probe", daemon=True).start()

    def _on_timeout(self):
        if self._pending is None:
            return
        # Still stuck: report it, but keep _pending so no new thread starts
        # until this one finally returns.
        self._set("unresponsive", db.get_setting("nas_path", "") or "")

    def _on_result(self, seq: int, state: str, path: str):
        if self._pending is None or self._pending[0] != seq:
            return
        self._pending = None
        self._timeout.stop()
        self.last_checked = time.time()
        self._set(state, path)

    def _set(self, state: str, path: str):
        if state != self.state or path != self.path:
            if self.state is not None:
                log.info("NAS status: %s → %s (%s)", self.state, state, path)
            self.state, self.path = state, path
            self.status_changed.emit(state, path)
