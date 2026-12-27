"""One GUI per data directory; lock released by OS even on crash."""
import os
from pathlib import Path

def acquire(root):
    p=Path(root);p.mkdir(parents=True,exist_ok=True);f=(p/'client.instance').open('a+b')
    try:
        f.seek(0,2)
        if f.tell()==0:f.write(b'0');f.flush()
        f.seek(0)
        if os.name=='nt':
            import msvcrt;msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl;fcntl.flock(f.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        return f
    except OSError:
        f.close();raise RuntimeError('RKT AI Client уже запущен с этой папкой данных') from None
