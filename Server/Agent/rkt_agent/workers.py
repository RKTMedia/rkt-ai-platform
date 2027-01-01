"""Adapt existing factory workers without encoding guessed CLI flags or granting arbitrary executable choice."""
import os,subprocess,json,re
from contextlib import nullcontext
from pathlib import Path
from .config import ROOT,atomic,gpu_lock
from .locking import fair_lease as lease
from .media import Media

def run(c,name,params,project,notify):
    spec=c.get('workers',{}).get(name)
    if not spec or not spec.get('enabled'): raise RuntimeError('Worker not configured')
    out=Media(c).output(project,name); inp=out/'request.json'; res=out/'result.json'
    atomic(inp,{'version':1,'operation':name,'params':params,'output_dir':str(out)})
    argv=[str(a).replace('{request}',str(inp)).replace('{result}',str(res)) for a in spec['argv']]
    if not argv or not Path(argv[0]).is_absolute(): raise ValueError('Worker executable must be an absolute operator-configured path')
    timeout=min(max(1,int(spec.get('timeout',1800))),7200)
    env={k:v for k,v in os.environ.items() if not re.search(r'(TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY|CREDENTIAL)',k,re.I)}; env['PYTHONIOENCODING']='utf-8'
    with (lease(gpu_lock(c,ROOT),c['limits']['gpu_wait'],notify) if spec.get('gpu',True) else nullcontext()), (out/'worker.log').open('wb') as log:
        if spec.get('gpu',True): Media(c,notify).guard()
        subprocess.run(argv,cwd=out,env=env,stdout=log,stderr=subprocess.STDOUT,timeout=timeout,check=True)
    result=json.loads(res.read_text(encoding='utf-8-sig'))
    if result.get('state')!='done': raise RuntimeError('Worker reported failure')
    files=[]
    for value in result.get('files',[]):
        p=(out/value).resolve()
        if not p.is_relative_to(out.resolve()) or not p.is_file(): raise ValueError('Invalid worker output path')
        files.append(str(p))
    return {'files':files,'text':str(result.get('text',''))[:12000]}
