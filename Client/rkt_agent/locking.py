"""OS advisory lock; only participating processes are serialized."""
import os,time
from pathlib import Path
from contextlib import contextmanager
@contextmanager
def lease(path, timeout=1800, notify=lambda s:None):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    f=open(path,'a+b'); f.seek(0,2)
    if f.tell()==0: f.write(b'0'); f.flush()
    start=time.monotonic(); announced=False; locked=False
    try:
        while not locked:
            try:
                f.seek(0)
                if os.name=='nt':
                    import msvcrt; msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
                else:
                    import fcntl; fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
                locked=True
            except OSError:
                if time.monotonic()-start>=timeout: raise TimeoutError('Resource busy: '+str(path))
                if not announced: notify('Ожидание ресурса: '+path.stem); announced=True
                time.sleep(.25)
        yield
    finally:
        if locked:
            f.seek(0)
            if os.name=='nt':
                import msvcrt; msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
            else:
                import fcntl; fcntl.flock(f,fcntl.LOCK_UN)
        f.close()


@contextmanager
def fair_lease(path, timeout=1800, notify=lambda s:None):
    """FIFO across participating processes, using crash-released OS ticket locks.
    Existing consumers of the original lock remain mutually exclusive, but aren't FIFO.
    All paths must refer to the same local filesystem; no network-share lock guarantee.
    """
    import uuid
    path=Path(path).resolve(); tickets=path.with_name(path.name+'.waiters'); tickets.mkdir(parents=True,exist_ok=True)
    gate=path.with_name(path.name+'.admission'); deadline=time.monotonic()+timeout
    def remaining():
        n=deadline-time.monotonic()
        if n<=0:raise TimeoutError('Resource busy: '+str(path))
        return n
    ticket=None; held=None
    try:
        with lease(gate,remaining()):
            # Gate serializes publication, so readers cannot mistake a new ticket for a dead process.
            entries=list(tickets.glob('*.ticket'))
            seq=max([time.time_ns(),*[int(x.name.split('-')[0])+1 for x in entries if x.name.split('-')[0].isdigit()]])
            ticket=tickets/(f'{seq:024d}-'+uuid.uuid4().hex+'.ticket')
            held=lease(ticket,remaining());held.__enter__()
        announced=False
        while True:
            with lease(gate,remaining()):
                for other in sorted(tickets.glob('*.ticket')):
                    if other==ticket:break
                    try:
                        with lease(other,0):pass
                    except TimeoutError:break
                    else:other.unlink(missing_ok=True)
                else:raise RuntimeError('GPU admission ticket disappeared')
                first=other==ticket
            if first:break
            if not announced:notify('Ожидание FIFO GPU');announced=True
            time.sleep(min(.15,remaining()))
        with lease(path,remaining(),notify):
            # Ticket remains live through execution. Next waiter cannot barge in.
            yield
    finally:
        if held is not None:
            held.__exit__(None,None,None)
            # Another waiter may already have reclaimed this stale ticket.
            try:
                with lease(gate,2):ticket.unlink(missing_ok=True)
            except (OSError,TimeoutError):pass


@contextmanager
def _shared_file_lease(path, timeout=1800, notify=lambda s:None):
    """Take a shared OS lock on the same byte used by legacy exclusive leases."""
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    f=open(path,'a+b'); f.seek(0,2)
    if f.tell()==0:f.write(b'0');f.flush()
    start=time.monotonic();announced=False;locked=False;overlapped=None
    try:
        while not locked:
            try:
                f.seek(0)
                if os.name=='nt':
                    import ctypes,msvcrt
                    from ctypes import wintypes
                    class OVERLAPPED(ctypes.Structure):
                        _fields_=[('Internal',ctypes.c_void_p),('InternalHigh',ctypes.c_void_p),
                                  ('Offset',wintypes.DWORD),('OffsetHigh',wintypes.DWORD),
                                  ('hEvent',wintypes.HANDLE)]
                    overlapped=OVERLAPPED()
                    kernel32=ctypes.WinDLL('kernel32',use_last_error=True)
                    kernel32.LockFileEx.argtypes=(wintypes.HANDLE,wintypes.DWORD,wintypes.DWORD,
                        wintypes.DWORD,wintypes.DWORD,ctypes.POINTER(OVERLAPPED))
                    kernel32.LockFileEx.restype=wintypes.BOOL
                    handle=wintypes.HANDLE(msvcrt.get_osfhandle(f.fileno()))
                    # No EXCLUSIVE flag: this is compatible with LockFile/msvcrt exclusive leases.
                    if not kernel32.LockFileEx(handle,0x1,0,1,0,ctypes.byref(overlapped)):
                        error=ctypes.get_last_error()
                        if error==33:raise BlockingIOError(error,'Resource busy')
                        raise ctypes.WinError(error)
                else:
                    import fcntl
                    fcntl.flock(f,fcntl.LOCK_SH|fcntl.LOCK_NB)
                locked=True
            except BlockingIOError:
                if time.monotonic()-start>=timeout:raise TimeoutError('Resource busy: '+str(path))
                if not announced:notify('Ожидание ресурса: '+path.stem);announced=True
                time.sleep(.25)
        yield
    finally:
        if locked:
            if os.name=='nt':
                import ctypes,msvcrt
                from ctypes import wintypes
                OVERLAPPED=type(overlapped)
                kernel32=ctypes.WinDLL('kernel32',use_last_error=True)
                kernel32.UnlockFileEx.argtypes=(wintypes.HANDLE,wintypes.DWORD,wintypes.DWORD,
                    wintypes.DWORD,ctypes.POINTER(OVERLAPPED))
                kernel32.UnlockFileEx.restype=wintypes.BOOL
                handle=wintypes.HANDLE(msvcrt.get_osfhandle(f.fileno()))
                if not kernel32.UnlockFileEx(handle,0,1,0,ctypes.byref(overlapped)):
                    raise ctypes.WinError(ctypes.get_last_error())
            else:
                import fcntl
                fcntl.flock(f,fcntl.LOCK_UN)
        f.close()


@contextmanager
def shared_lease(path, slots=1, timeout=1800, notify=lambda s:None):
    """FIFO admission to one-to-four shared inference slots on a local filesystem.

    The shared OS lock is held for the complete inference window, so legacy
    ``lease``/``fair_lease`` exclusive users of the same path remain excluded.
    Four stable per-slot OS locks bound concurrency; the kernel releases both
    kinds of lock when a process exits. Slot files are deliberately never deleted.
    """
    if type(slots) is not int or not 1<=slots<=4:
        raise ValueError('slots must be an integer from 1 to 4')
    import uuid
    path=Path(path).resolve();tickets=path.with_name(path.name+'.waiters');tickets.mkdir(parents=True,exist_ok=True)
    gate=path.with_name(path.name+'.admission');deadline=time.monotonic()+timeout
    def remaining():
        n=deadline-time.monotonic()
        if n<=0:raise TimeoutError('Resource busy: '+str(path))
        return n
    ticket=None;held=None
    try:
        with lease(gate,remaining()):
            entries=list(tickets.glob('*.ticket'))
            seq=max([time.time_ns(),*[int(x.name.split('-')[0])+1 for x in entries if x.name.split('-')[0].isdigit()]])
            ticket=tickets/(f'{seq:024d}-'+uuid.uuid4().hex+'.ticket')
            held=lease(ticket,remaining());held.__enter__()
        announced=False;slot_dir=path.with_name(path.name+'.slots')
        # ``slots`` is the configured capacity, not the number of locks a
        # request must acquire. Each inference owns one of the first N locks.
        slot_paths=[slot_dir/f'{i}.lock' for i in range(slots)]
        while True:
            with lease(gate,remaining()):
                for other in sorted(tickets.glob('*.ticket')):
                    if other==ticket:break
                    try:
                        with lease(other,0):pass
                    except TimeoutError:break
                    else:other.unlink(missing_ok=True)
                else:raise RuntimeError('Inference admission ticket disappeared')
                first=other==ticket
            if first:
                with _shared_file_lease(path,remaining(),notify):
                    from contextlib import ExitStack
                    with ExitStack() as stack:
                        acquired=False
                        for slot_path in slot_paths:
                            try:stack.enter_context(lease(slot_path,0))
                            except TimeoutError:continue
                            else:
                                acquired=True
                                break
                        if acquired:
                            held.__exit__(None,None,None);held=None
                            try:
                                with lease(gate,2):ticket.unlink(missing_ok=True)
                            except (OSError,TimeoutError):pass
                            ticket=None
                            yield
                            return
            if not announced:notify('Ожидание FIFO inference slots');announced=True
            time.sleep(min(.15,remaining()))
    finally:
        if held is not None:
            held.__exit__(None,None,None)
            try:
                with lease(gate,2):ticket.unlink(missing_ok=True)
            except (OSError,TimeoutError):pass
