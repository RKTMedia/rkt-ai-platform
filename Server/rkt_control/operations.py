"""Server scheduling, bounded telemetry and operator-only configuration helpers."""
import json, time, threading, sqlite3, hashlib
from contextlib import closing
from pathlib import Path
from . import __version__

CPU_OPERATIONS={'video_trim','video_voiceover'}
ACTIVE={'queued','running','paused','stop_requested'}

def priority(req):
    p=req.get('priority',0)
    if type(p) is not int or not -5<=p<=5: raise ValueError('Priority must be integer -5..5')
    return p

def lane(job): return 'cpu' if job['operation'] in CPU_OPERATIONS or job.get('resource_lane')=='cpu' else 'gpu'
def affinity(job):
    op=job['operation']
    if op in ('desktop_chat','agent','inference'):return 'llm'
    if op in ('image_create','image_edit','video_create'):return job.get('mode','quality')+':'+('video' if op=='video_create' else 'image')
    return op

def queue_score(job,last,now,aging):
    # Aging is unbounded, affinity is only a small bounded bonus.
    return (job.get('priority',0)+max(0,now-job['created'])/aging+(0.5 if affinity(job)==last else 0),-job['created'])

def choose(candidates,last='',now=None,aging=30):
    now=time.time() if now is None else now
    return max(candidates,key=lambda job:queue_score(job,last,now,aging))

def fingerprint(req):return hashlib.sha256(json.dumps(req,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()

class History:
    def __init__(self,path,limit=2880):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True);self.limit=max(60,min(int(limit),86400));self.lock=threading.Lock()
        with closing(sqlite3.connect(self.path)) as db,db:db.execute('CREATE TABLE IF NOT EXISTS samples(id INTEGER PRIMARY KEY, at REAL, data TEXT)')
    def add(self,status,counts):
        sample={k:status[k] for k in ('cpu','ram','gpu','generation','uptime_seconds') if k in status};sample['queue']=counts
        with self.lock,closing(sqlite3.connect(self.path)) as db,db:
            db.execute('INSERT INTO samples(at,data) VALUES(?,?)',(time.time(),json.dumps(sample)));db.execute('DELETE FROM samples WHERE id <= (SELECT max(id) FROM samples)-?',(self.limit,))
    def read(self,limit=120):
        with self.lock,closing(sqlite3.connect(self.path)) as db,db:rows=db.execute('SELECT at,data FROM samples ORDER BY id DESC LIMIT ?',(max(1,min(int(limit),self.limit,2880)),)).fetchall()
        return [{'at':at,**json.loads(data)} for at,data in reversed(rows)]

def job_stats(jobs):
    done=[j for j in jobs if j.get('finished') and j.get('started')]; waits=[max(0,j['started']-j['created']) for j in done]; durations=[max(0,j['finished']-j['started']) for j in done]
    return {'finished':len(done),'failed':sum(j.get('state')=='failed' for j in done),'avg_queue_seconds':round(sum(waits)/len(waits),2) if waits else None,'avg_run_seconds':round(sum(durations)/len(durations),2) if durations else None}

def gateway_residency(rt,c):
    if not c['backend'].get('gateway_manages_residency',False):return {}
    return rt.r.llm(c,'/gateway/status',timeout=5)

def retired_model(c,name):
    if not isinstance(name,str):return False
    retired=c.get('residency',{}).get('retired_models',[])
    return any(name.casefold()==x.casefold() or name.casefold().startswith(x.casefold()+':')
               for x in retired if isinstance(x,str) and x)


def model_catalog(rt,details=False):
    c=rt.cfg(); b=c['backend']; rows=[]
    if b['kind']=='ollama':
        tags=rt.r.llm(c,'/api/tags',timeout=5).get('models',[]); active=rt.r.ollama_models(c)
        for m in tags:
            name=m.get('name',m.get('model','')); found=next((x for x in active if rt.r.same(x.get('name',x.get('model','')),name)),None)
            rows.append({'id':name,'backend':'ollama','resident':found is not None,'size_bytes':m.get('size'),'vram_bytes':found.get('size_vram') if found else None,'configured':rt.r.same(name,b['model']),'capabilities':{'vision_configured':bool(b.get('vision'))} if rt.r.same(name,b['model']) else None})
    else:
        router=c.get('residency',{}).get('llama_router',False); models=rt.r.router_models(c) if router else rt.r.llm(c,'/v1/models',timeout=5).get('data',[])
        gateway=gateway_residency(rt,c)
        loaded={slot['loaded'] for slot in gateway.get('slots',{}).values() if slot.get('loaded') and slot.get('ready')}
        for m in models:
            state=m.get('status',{}).get('value')
            row={'id':m['id'],'backend':'router' if router else 'openai','resident':state=='loaded' if router else None,'state':state,'configured':m['id']==b['model'],'capabilities':m.get('capabilities')}
            if details:
                meta=m.get('meta') or {}
                row.update(architecture=meta.get('architecture') or meta.get('arch'),
                           quantization=meta.get('ftype'),size_bytes=meta.get('size'),
                           context_limit=meta.get('n_ctx') or m.get('context_length'))
                args=(m.get('status') or {}).get('args') or []
                row['runtime_options']={arg[2:]:args[i+1] for i,arg in enumerate(args[:-1])
                    if arg in ('--ctx-size','--parallel','--n-gpu-layers','--cache-type-k','--cache-type-v')}
                opts=row['runtime_options']
                if '--model' in args and args.index('--model')+1<len(args):
                    from .gguf_metadata import details as gguf_details
                    for key,value in gguf_details(args[args.index('--model')+1]).items():
                        if not row.get(key):row[key]=value
                if '--lora' in args and args.index('--lora')+1<len(args):row['adapter']=Path(args[args.index('--lora')+1]).name
                if str(opts.get('ctx-size','')).isdigit():row['context_limit']=int(opts['ctx-size'])
                row['modalities']=m.get('architecture') if isinstance(m.get('architecture'),dict) else None
            if gateway:
                row.update(resident=m['id'] in loaded,gateway_pinned=m['id']==gateway.get('home'))
                if row['configured']:row['context_limit']=c['profiles']['professional']['context']
            rows.append(row)
    rows=[r for r in rows if not retired_model(c,r['id'])]
    pinned=(rt.profile() or {}).get('pins',[]) if hasattr(rt,'profile') else []
    if not isinstance(pinned,list):pinned=[]
    for row in rows:
        row['pinned']=row.pop('gateway_pinned',False) or any((row['id']==name or b['kind']=='ollama' and rt.r.same(row['id'],name)) for name in pinned)
        if details and b['kind']=='ollama':
            try:
                info=rt.r.llm(c,'/api/show',{'model':row['id']},timeout=5)
                caps=info.get('capabilities'); row['capabilities']=caps if isinstance(caps,list) else row['capabilities']
                row['architecture']=info.get('details',{}).get('family')
                row['quantization']=info.get('details',{}).get('quantization_level')
                row['context_limit']=next((v for k,v in info.get('model_info',{}).items() if k.endswith('.context_length') and isinstance(v,int)),None)
            except Exception:pass
    pipelines=[]
    if c.get('media_enabled',True) and c.get('paths',{}).get('comfy_root'):
        from .media_catalog import catalog
        pipelines=catalog(c,details)
        rows.extend(p for p in pipelines if p['kind']=='image')
    from .supervisor import service as supervisor
    status=supervisor.status(); cfg=supervisor.config()
    if status.get('enabled') and status.get('model'):
        auxiliary={'id':status['model'],'backend':'supervisor','role':'supervisor','configured':False,
                   'resident':status.get('resident'),'context_limit':status.get('context'),
                   'runtime_options':{'threads':status.get('threads'),'parallel_sessions':status.get('parallel_sessions')},
                   'state':'resident' if status.get('resident') else 'on_demand'}
        if details and cfg.get('weights'):
            from .gguf_metadata import details as gguf_details
            auxiliary.update(gguf_details(cfg['weights']))
        rows.append(auxiliary)
    return {'models':rows,'media_pipelines':pipelines,'configured':b['model'],'context':c['profiles']['professional']['context'],'media_enabled':c.get('media_enabled',True)}

def model_action(rt,p,progress):
    c=rt.cfg(); b=c['backend']; name=p['model']; action=p['action']
    with rt.lease(rt.ac.gpu_lock(c),c['limits']['gpu_wait'],progress):
        catalog=model_catalog(rt); row=next((m for m in catalog['models'] if m['id']==name),None)
        if row is None:raise ValueError('Model not registered')
        if row['backend'] in ('comfy','supervisor'):raise ValueError('Use the media or Supervisor controls for this model')
        profile=rt.profile(); pins=list(profile.get('pins',[])); same=lambda a,b:rt.r.same(a,b) if b and c['backend']['kind']=='ollama' else a==b
        if action=='load':
            rt.r.warm_llm(c,name)
            if not any(same(name,x) for x in pins):pins.append(name)
            if row['configured']:profile.update(profile='professional',warm=True)
            elif profile.get('profile')=='off':profile.update(profile='auto',warm=False)
            rt.save_profile(profile|{'pins':pins})
        elif action=='unload':
            if b['kind']=='ollama':rt.r.llm(c,'/api/generate',{'model':name,'prompt':'','stream':False,'keep_alive':0},timeout=120)
            elif c.get('residency',{}).get('llama_router',False):
                result=rt.r.llm(c,'/models/unload?wait=1',{'model':name},timeout=120)
                if not result.get('success'):raise RuntimeError('Unload not confirmed')
            else:raise ValueError('Backend does not expose residency control')
            if row['configured']:profile.update(warm=False,profile='auto' if profile.get('profile')=='professional' else profile.get('profile','auto'))
            rt.save_profile(profile|{'pins':[x for x in pins if not same(name,x)]})
        else:raise ValueError('Unknown model action')
        updated_catalog=model_catalog(rt)['models'];updated=next((m for m in updated_catalog if m['id']==name),None)
        missing=[m['id'] for m in updated_catalog if m.get('pinned') and m['resident'] is False]
        return {'model':updated,'action':action,'confirmed':bool(updated and updated['resident']==(action=='load')),'missing_pins':missing,'note':'Runtime may evict weights when capacity is insufficient; no repeated reload loop.' if missing else ''}

# Explicitly documented automation surface; older desktop routes are preserved.
def openapi():
    paths={}
    routes={'/v1/status':['get'],'/v1/jobs':['get','post'],'/v1/jobs/{id}':['get'],'/v1/jobs/{id}/cancel':['post'],'/v1/jobs/{id}/pause':['post'],'/v1/jobs/{id}/resume':['post'],'/v1/profile':['post'],'/v1/models':['get','post'],'/v1/metrics/history':['get'],'/v1/metrics/generations':['get'],'/v1/openapi.json':['get'],'/v1/service/drain':['post'],'/v1/service/undrain':['post'],'/v1/service/shutdown':['post'],'/desktop/v1/auth/login':['post'],'/desktop/v1/status':['get'],'/desktop/v1/models':['get','post'],'/desktop/v1/metrics/history':['get'],'/desktop/v1/chats':['get','post'],'/desktop/v1/chats/{id}':['get'],'/desktop/v1/chats/{id}/turn':['post'],'/desktop/v1/chats/{id}/events':['get'],'/desktop/v1/media/jobs':['get','post'],'/desktop/v1/media/jobs/{id}':['get'],'/desktop/v1/media/upload':['post'],'/desktop/v1/media/jobs/{id}/files/{index}':['get']}
    routes.update({
        '/v1/openai/models':['get'], '/v1/openai/chat/completions':['post'], '/desktop/v1/capabilities':['get'], '/desktop/v1/tokenize':['post'], '/desktop/v1/inference':['post'], '/desktop/v1/projects':['get'],
        '/desktop/v1/profile':['post'], '/desktop/v1/professional/schedules':['get'], '/desktop/v1/jobs':['get'],
        **{'/desktop/v1/jobs/{id}/'+a:['post'] for a in ('cancel','pause','resume')},
        '/desktop/v1/client/claim':['post'], '/desktop/v1/client/result':['post'],
        '/desktop/v1/chats/{id}/git':['get','post'], '/desktop/v1/chats/{id}/artifacts/{artifact_id}':['get'], '/desktop/v1/chats/{id}/upload':['post'],
        **{'/desktop/v1/chats/{id}/'+a:['post'] for a in ('stop','approval','steer')},
        **{'/desktop/v1/media/jobs/{id}/'+a:['post'] for a in ('cancel','pause','resume')},
    })
    routes.update({'/desktop/v1/media/upload/'+a:['post'] for a in ('begin','chunk','finish','cancel')})
    routes.update({'/desktop/v1/inference/{id}/cancel':['post'],'/v1/operator/jobs/{id}':['get'],**{'/v1/operator/jobs/{id}/'+a:['post'] for a in ('cancel','pause','resume')}})
    for path,methods in routes.items():
        paths[path]={}
        for method in methods:
            entry={'operationId':method+'_'+path.strip('/').replace('/','_').replace('{','').replace('}',''),'responses':{'200':{'description':'Success'},'202':{'description':'Accepted'},'400':{'description':'Invalid request'},'401':{'description':'Unauthorized'},'403':{'description':'Forbidden'},'404':{'description':'Not found'}},'security':[{'bearer':[]}]}
            import re
            entry['parameters']=[{'name':x,'in':'path','required':True,'schema':{'type':'string'}} for x in re.findall(r'\{(\w+)\}',path)]
            if method=='post':entry['requestBody']={'content':{'application/json':{'schema':{'type':'object'}}}}
            if method=='post' and path=='/v1/jobs':entry['requestBody']['content']['application/json']['schema']={'type':'object','required':['operation'],'properties':{'operation':{'type':'string'},'mode':{'enum':['professional','quality','fast']},'priority':{'type':'integer','minimum':-5,'maximum':5},'params':{'type':'object'}}}
            if method=='post' and path in ('/v1/jobs','/v1/models','/v1/profile','/desktop/v1/models','/desktop/v1/profile','/desktop/v1/chats','/desktop/v1/chats/{id}/turn','/desktop/v1/media/jobs'):
                entry['parameters'].append({'name':'Idempotency-Key','in':'header','schema':{'type':'string','maxLength':128}})
            if method=='get':
                query_params=[]
                if path=='/v1/jobs':query_params=['all','limit','offset']
                if path=='/desktop/v1/jobs':query_params=['limit','offset']
                if path in ('/v1/jobs','/desktop/v1/jobs'):entry['parameters'].append({'name':'state','in':'query','schema':{'type':'string'}})
                if path.endswith(('/metrics/history','/metrics/generations')):query_params=['limit']
                if path.endswith('/models'):query_params=['details']
                if path.endswith('/events'):query_params=['after','wait','stream']
                if path.endswith('/chats/{id}') or path.endswith('/professional/schedules'):query_params=['after']
                entry['parameters'] += [{'name':x,'in':'query','schema':{'type':'integer','minimum':0}} for x in query_params]
            if path.endswith('/auth/login'):
                entry['security']=[]
                entry['requestBody']={'required':True,'content':{'application/json':{'schema':{'type':'object','required':['token'],'properties':{'token':{'type':'string'},'code':{'type':'string'}}}}}}
            if method=='post' and path.endswith('/models'):
                entry['requestBody']={'required':True,'content':{'application/json':{'schema':{'type':'object','required':['model','action'],'properties':{'model':{'type':'string'},'action':{'type':'string','enum':['load','unload']}}}}}}
            if path.endswith('/events'):
                entry['parameters'] += [{'name':'after','in':'query','schema':{'type':'integer'}},{'name':'stream','in':'query','schema':{'type':'integer','enum':[0,1]}}]
                entry['responses']['200']['content']={'application/json':{'schema':{'type':'object'}},'application/x-ndjson':{'schema':{'type':'string'}}}
            if path=='/v1/openai/chat/completions':entry['responses']['200']['content']={'application/json':{'schema':{'type':'object'}},'text/event-stream':{'schema':{'type':'string'}}}
            if path.endswith('/inference'):entry['responses']['200']['content']={'application/x-ndjson':{'schema':{'type':'string'}}}
            if '/artifacts/' in path or '/files/' in path:entry['responses']['200']['content']={'application/octet-stream':{'schema':{'type':'string','format':'binary'}}}
            entry['responses']['201']={'description':'Created'}
            entry['responses']['503']={'description':'Service unavailable'}
            paths[path][method]=entry
    return {'openapi':'3.0.3','info':{'title':'RKT AI Server','version':__version__},'paths':paths,'components':{'securitySchemes':{'bearer':{'type':'http','scheme':'bearer'}}}}
