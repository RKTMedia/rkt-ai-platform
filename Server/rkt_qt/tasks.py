"""Bounded native Qt completion signals, daemon workers, no result polling.
Workers run blocking existing APIs; callbacks run only on the GUI thread.
Closing the operator window never cancels a server-side operation.
"""
import queue
import threading
from PySide6 import QtCore as C

class TaskRunner(C.QObject):
    completed = C.Signal(object)
    def __init__(self, parent=None, workers=4):
        super().__init__(parent); self._queue = queue.Queue(); self._lock = threading.Lock(); self._closed = False
        self._threads = [threading.Thread(target=self._worker, name=f'rkt-qt-worker-{i}', daemon=True) for i in range(workers)]
        for thread in self._threads: thread.start()
    def submit(self, key, fn):
        with self._lock:
            if self._closed: return False
            self._queue.put((key, fn)); return True
    def _worker(self):
        while True:
            item = self._queue.get()
            if item is None: return
            with self._lock:
                if self._closed: return
            key, fn = item
            try: result = (key, True, fn())
            except Exception as exc: result = (key, False, str(exc))
            with self._lock:
                if not self._closed: self.completed.emit(result)
    def close(self):
        with self._lock:
            if self._closed: return
            self._closed = True
            while True:
                try: self._queue.get_nowait()
                except queue.Empty: break
            for _ in self._threads: self._queue.put(None)
