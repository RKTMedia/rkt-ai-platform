"""One independent worker per chat; no global compute or stop flag."""
import threading
class Runs:
    def __init__(self):self.lock=threading.RLock();self.items={}
    def begin(self,cid):
        with self.lock:
            if cid in self.items:raise RuntimeError('This chat already has an active turn')
            stop=threading.Event();self.items[cid]=stop;return stop
    def end(self,cid,stop):
        with self.lock:
            if self.items.get(cid) is stop:self.items.pop(cid,None)
    def active(self,cid=None):
        with self.lock:return bool(self.items) if cid is None else cid in self.items
    def stop(self,cid):
        with self.lock:
            if cid in self.items:self.items[cid].set()
    def stop_all(self,maintenance=False):
        with self.lock:
            for stop in self.items.values():
                if not stop.is_set():stop.maintenance=maintenance
                stop.set()
