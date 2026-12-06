"""qt_threads — safe lifetime for background QThreads.

Most workers declare their own `finished`/`done` pyqtSignal and emit it as
the LAST line of run(). That signal reaches the main thread while run() is
still returning, so a handler that deletes the worker then (deleteLater,
or dropping the last Python reference to it) can destroy the QThread while
it is still running — an intermittent crash ("Segmentation fault" /
"QThread: Destroyed while thread is still running").

keep_until_finished(worker) instead keeps a reference until Qt's own
QThread.finished fires — after run() has really returned — and only then
deletes it. Qt's signal is reached through the class because the worker's
custom `finished` hides it.
"""
from PyQt6.QtCore import QThread

_live: set = set()


def keep_until_finished(worker: QThread) -> QThread:
    """Hold `worker` until its thread has fully stopped, then deleteLater
    it. Call before start(). Returns the worker."""
    _live.add(worker)

    def _gone(w=worker):
        _live.discard(w)
        w.deleteLater()
    QThread.finished.__get__(worker, QThread).connect(_gone)
    return worker


def live_count() -> int:
    """Workers still held (for tests)."""
    return len(_live)
