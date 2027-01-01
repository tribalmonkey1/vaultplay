"""Run a blocking operation off the event loop and deliver the result on the UI thread."""
from PyQt6.QtCore import QThread, pyqtSignal
from core.qt_threads import keep_until_finished


class Task(QThread):
    ready = pyqtSignal(object, str)

    def __init__(self, operation):
        super().__init__()
        self.operation = operation

    def run(self):
        try:
            value = self.operation()
        except Exception as exc:
            self.ready.emit(None, str(exc) or type(exc).__name__)
        else:
            self.ready.emit(value, "")


def submit(operation, receive):
    worker = Task(operation)
    worker.ready.connect(receive)
    keep_until_finished(worker)
    worker.start()
    return worker
