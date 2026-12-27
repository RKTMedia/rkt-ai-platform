"""Local operator adapter for external GPU consumers not already using RKT Agent.
Do not wrap an RKT Agent command: it already takes the same non-reentrant lock.
"""
import argparse, subprocess
from .config import load,gpu_lock
from .locking import fair_lease
from . import residency

def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--kind',choices=['llm','media'],required=True);ap.add_argument('--timeout',type=int,default=7200);ap.add_argument('argv',nargs=argparse.REMAINDER);a=ap.parse_args()
    argv=a.argv[1:] if a.argv and a.argv[0]=='--' else a.argv
    if not argv or not 1<=a.timeout<=86400:ap.error('Command after -- and valid timeout required')
    c=load()
    with fair_lease(gpu_lock(c),c['limits']['gpu_wait'],print):
        if a.kind=='media':
            if not residency.prepare_media(c):raise RuntimeError('Start RKT Control Center to enable residency policy')
        else:residency.prepare_llm(c)
        return subprocess.run(argv,timeout=a.timeout,shell=False).returncode
if __name__=='__main__':raise SystemExit(main())
