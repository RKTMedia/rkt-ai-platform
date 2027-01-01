"""Canonical shared integration source; check/sync Client and Agent deployment copies."""
from pathlib import Path
import argparse, shutil
ROOT=Path(__file__).resolve().parent
NAMES=('turn_core.py','permission_engine.py','infra.py','remote.py','pro_tools.py','pro_admin.py','mcp_server.py','documents.py','media_artifact.py','winrm.ps1')
SERVER_ONLY=('locking.py','residency.py','gpu_exec.py','voice_pool.py','voice_worker.py','infra_admin.py')
def pairs():
    yield ROOT/'update_platform.py',ROOT/'Client/rkt_client/upgrade_engine.py'
    yield ROOT/'Server/Agent/rkt_agent/diagnostic_policy.py',ROOT/'Client/rkt_client/diagnostic_policy.py'
    for name in NAMES:
        src=ROOT/'Server/integration'/name
        yield src,ROOT/'Server/Agent/rkt_agent'/name
        yield src,ROOT/'Client/rkt_client'/name
    for name in SERVER_ONLY:
        src=ROOT/'Server/Agent/rkt_agent'/name
        yield src,ROOT/'Server/integration'/name
    for name in ('web.py','web_context.py'):
        yield ROOT/'Server/Agent/rkt_agent'/name,ROOT/'Client/rkt_client'/name
    for p in (ROOT/'Shared/rkt_qt').glob('*.py'):
        for name in ('Client','Server'):yield p,ROOT/name/'rkt_qt'/p.name
def main():
    parser=argparse.ArgumentParser();parser.add_argument('--write',action='store_true');args=parser.parse_args();different=[]
    for a,b in pairs():
        if not b.exists() or a.read_bytes()!=b.read_bytes():
            if args.write:b.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(a,b)
            else:different.append(str(b.relative_to(ROOT)))
    if different:raise SystemExit('Shared copies differ: '+', '.join(different))
    print('Shared sources synchronized')
if __name__=='__main__':main()
