"""One residency policy for participating RKT clients. Call handoff under existing GPU lease."""
import json, os, time, urllib.error, errno, threading
from pathlib import Path
from .config import ROOT, atomic
from .backend import get_json, request
from .locking import lease

STATE = ROOT/'runtime'/'residency.json'
MARK = ROOT/'runtime'/'residency-backend.json'
PROFILES = ('auto','professional','quality','fast','off')
_STATE_GUARD=threading.Lock()

def policy():
    try: return json.loads(STATE.read_text(encoding='utf-8-sig'))
    except FileNotFoundError: return None

def current():
    try: return json.loads(MARK.read_text(encoding='utf-8'))
    except FileNotFoundError: return {}

def mark(kind, target=None, restore_pending=None):
    # Multiple configured inference slots call prepare_llm concurrently in
    # separate desktop/agent processes. Serialize the read-modify-atomic-write
    # metadata transition without taking the exclusive GPU lease itself.
    with _STATE_GUARD:
        with lease(MARK.with_name('residency-state.lock'),120):
            previous=current()
            if restore_pending is None:restore_pending=bool(previous.get('restore_pending')) if kind=='llm' else bool(pins()) if kind=='media' else False
            atomic(MARK, {'backend':kind,'target':target,'at':time.time(),'restore_pending':restore_pending})
def comfy(c, route, body=None, timeout=15): return get_json(c['comfy_url'].rstrip('/')+route,body,timeout)
def llm(c, route, body=None, timeout=60):
    b=c['backend']; url=b['url'].rstrip('/')
    if b['kind']=='openai' and url.endswith('/v1'): url=url[:-3]
    return get_json(url+route,body,timeout,os.getenv(b.get('key_env','RKT_LLM_API_KEY')))

def _offline(exc):
    reason=getattr(exc,'reason',exc)
    return isinstance(reason,ConnectionRefusedError) or getattr(reason,'errno',None) in (errno.ECONNREFUSED,10061)

def wait_comfy(c, optional=False):
    if not c.get('media_enabled',True): return
    end=time.monotonic()+c['limits']['gpu_wait']
    while True:
        try:q=comfy(c,'/queue',timeout=5)
        except (OSError,urllib.error.URLError) as exc:
            # Refused TCP connections mean the service is not accepting work. A timeout
            # is ambiguous and must not be interpreted as an idle active backend.
            if optional and _offline(exc):return False
            raise
        if not (q.get('queue_running') or q.get('queue_pending')): return True
        if time.monotonic()>=end: raise TimeoutError('ComfyUI busy; no jobs interrupted')
        time.sleep(2)

def same(a,b):
    return a.removesuffix(':latest')==b.removesuffix(':latest')

def pins():
    return list(dict.fromkeys((policy() or {}).get('pins',[])))

def idle_seconds(c):
    return max(0,int(c.get('residency',{}).get('idle_seconds',0)))

def owned_models(c):
    b=c['backend'];path=STATE.with_name('managed-models.json')
    try:data=json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError,ValueError):return []
    return data.get(b['kind']+'|'+b['url'].rstrip('/'),[])

def register_model(c):
    b=c['backend'];path=STATE.with_name('managed-models.json')
    with _STATE_GUARD:
        with lease(MARK.with_name('residency-state.lock'),120):
            try:data=json.loads(path.read_text(encoding='utf-8-sig'))
            except (OSError,ValueError):data={}
            key=b['kind']+'|'+b['url'].rstrip('/');names=data.setdefault(key,[])
            if b['model'] not in names:
                names.append(b['model']);atomic(path,data)

def managed(c,name):
    names=[c['backend']['model'],*pins(),*owned_models(c)]
    return any(same(name,n) if c['backend']['kind']=='ollama' else name==n for n in names)

def ollama_models(c): return llm(c,'/api/ps',timeout=10).get('models',[])

def router_models(c):
    if not c.get('residency',{}).get('llama_router',False):
        raise RuntimeError('OpenAI backend: enable residency.llama_router only for a verified llama.cpp router with /models/load and /models/unload')
    return llm(c,'/models',timeout=10)['data']

def unload_llm(c):
    b=c['backend']; model=b['model']
    if b['kind']=='ollama':
        models=ollama_models(c)
        other=[m.get('name',m.get('model','')) for m in models if not managed(c,m.get('name',m.get('model','')))]
        if other: raise RuntimeError('Other Ollama models resident: '+', '.join(other))
        for m in models:
            name=m.get('name',m.get('model',''))
            llm(c,'/api/generate',{'model':name,'prompt':'','stream':False,'keep_alive':0},timeout=120)
        end=time.monotonic()+min(120,c['limits']['gpu_wait'])
        while ollama_models(c):
            if time.monotonic()>=end: raise TimeoutError('Ollama did not release model')
            time.sleep(1)
    else:
        models=router_models(c)
        active=[m for m in models if m.get('status',{}).get('value') in ('loaded','loading','sleeping','unloading')]
        if any(not managed(c,m['id']) for m in active): raise RuntimeError('Other router model active; release via its owner')
        for item in active:
            name=item['id']
            r=llm(c,'/models/unload?wait=1',{'model':name},timeout=120)
            if not r.get('success'): raise RuntimeError('Router unload not confirmed')
            if any(m['id']==name and m.get('status',{}).get('value') not in ('unloaded','cached') for m in router_models(c)): raise RuntimeError('Router release not confirmed')

def unload_comfy(c, optional=False):
    if not c.get('media_enabled',True): return
    if wait_comfy(c,optional=optional) is False:return
    try:
        # ComfyUI acknowledges /free with an empty HTTP body.
        with request(c['comfy_url'].rstrip('/')+'/free',{'unload_models':True,'free_memory':True},15):
            pass
    except (OSError,urllib.error.URLError) as exc:
        if optional and _offline(exc):return
        raise
    # /free queues release, not a synchronous guarantee. Give executor a chance to process it.
    time.sleep(1)

def prepare_llm(c):
    p=policy()
    available=wait_comfy(c,optional=True)
    if not p: return
    if available is not False and current().get('backend')!='llm': unload_comfy(c,optional=True)
    b=c['backend'];register_model(c)
    if b['kind']=='ollama':
        b['keep_alive']=idle_seconds(c) or (-1 if p['profile']=='professional' or any(same(b['model'],n) for n in pins()) else ('15m' if p['profile']=='auto' else 0))
        # Avoid context resizing for routine chat/coding and orchestration. Configured context is the upper working profile.
    mark('llm',b['model'])

def prepare_media(c):
    if not c.get('media_enabled',True): raise RuntimeError('Media disabled on this server')
    if not policy(): return False
    wait_comfy(c)
    unload_llm(c)
    mark('media')
    return True

def finish_media(c):
    p=policy()
    if p and p['profile']!='off': return True
    return False

def warm_llm(c,model=None):
    import copy
    c=copy.deepcopy(c)
    if model is not None:c['backend']['model']=model
    prepare_llm(c); b=c['backend']; model=b['model']
    if b['kind']=='ollama':
        llm(c,'/api/generate',{'model':model,'prompt':'','stream':False,'keep_alive':idle_seconds(c) or -1,'options':{'num_ctx':c['profiles']['professional']['context']}},timeout=b['timeout'])
        if not any(same(m.get('name',m.get('model','')),model) for m in ollama_models(c)): raise RuntimeError('Warmup returned but model is not resident')
    else:
        router_models(c)
        r=llm(c,'/models/load',{'model':model},timeout=b['timeout'])
        if not r.get('success'): raise RuntimeError('Router load not confirmed')
        end=time.monotonic()+b['timeout']
        while not any(m['id']==model and m.get('status',{}).get('value')=='loaded' for m in router_models(c)):
            if time.monotonic()>=end: raise TimeoutError('Router load not confirmed')
            time.sleep(2)
    mark('llm',model)

def release_all(c):
    wait_comfy(c,optional=True); unload_llm(c); unload_comfy(c,optional=True); mark('none')
