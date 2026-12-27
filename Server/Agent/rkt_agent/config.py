import json, os, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]

def merge(a,b):
    for k,v in b.items():
        if isinstance(v,dict) and isinstance(a.get(k),dict): merge(a[k],v)
        else: a[k]=v
    return a

def load(path=None):
    c=json.loads((ROOT/'config/default.json').read_text(encoding='utf-8'))
    override=Path(path or os.environ.get('RKT_AGENT_CONFIG', ROOT/'config/local.json'))
    if (path or os.environ.get('RKT_AGENT_CONFIG')) and not override.is_file(): raise FileNotFoundError(override)
    if override.exists(): merge(c,json.loads(override.read_text(encoding='utf-8-sig')))
    if os.getenv('OLLAMA_URL') and c['backend']['kind']=='ollama': c['backend']['url']=os.environ['OLLAMA_URL']
    if os.getenv('RKT_AGENT_MODEL'): c['backend']['model']=os.environ['RKT_AGENT_MODEL']
    model=c['backend']['model'].casefold()
    if any(model==x.casefold() or model.startswith(x.casefold()+':')
           for x in c.get('residency',{}).get('retired_models',[]) if isinstance(x,str) and x):
        raise ValueError('Configured model is retired')
    if c['backend']['kind'] not in ('ollama','openai'): raise ValueError('Unknown backend')
    lane=c['backend'].get('resource_lane','gpu');slots=c['backend'].get('parallel_sessions',1)
    if lane not in ('cpu','gpu') or type(slots) is not int or not 1<=slots<=4:raise ValueError('Invalid backend inference resource configuration')
    if c['schema_version']!=1: raise ValueError('Unsupported config schema')
    return c

def atomic(path,obj):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix='.rkt-',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f: json.dump(obj,f,ensure_ascii=False,indent=2)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)


def gpu_lock(c, root=ROOT):
    """Set paths.gpu_lock to the same absolute path for every participating client."""
    return Path(os.getenv("RKT_AGENT_GPU_LOCK") or c.get("paths",{}).get("gpu_lock") or (root/"runtime/gpu.lock"))
