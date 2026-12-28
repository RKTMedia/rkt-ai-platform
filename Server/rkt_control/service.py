"""Local authenticated control API and durable FIFO. Uses existing RKT Agent engine."""
import argparse, copy, hmac, ipaddress, json, logging, os, re, secrets, ssl, subprocess, sys, threading, time, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
from . import __version__, operations as ops
ROOT=Path(__file__).resolve().parents[1]
MODES=('auto','professional','quality','fast','off')
OPERATIONS=('image_create','image_edit','video_create','video_trim','video_voiceover','speech','clone_voice','transcribe','agent','script','profile','model')

def send_artifact(handler,source):
    # Report the size of the open file, not a second lookup by name.
    remaining=os.fstat(source.fileno()).st_size
    handler.send_response(200)
    handler.send_header('Content-Type','application/octet-stream')
    handler.send_header('Content-Length',str(remaining))
    handler.send_header('Cache-Control','no-store')
    handler.end_headers()
    try:
        while remaining:
            block=source.read(min(remaining,256*1024))
            if not block:
                handler.close_connection=True
                return
            handler.wfile.write(block)
            remaining-=len(block)
    except OSError:
        # Headers have already gone out. Never append a JSON error to a file.
        handler.close_connection=True
        logging.warning('Artifact transfer interrupted')


def atomic(p,v):
    p.parent.mkdir(parents=True,exist_ok=True); t=p.with_name(p.name+'.'+uuid.uuid4().hex+'.tmp')
    try: t.write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf-8'); os.replace(t,p)
    finally: t.unlink(missing_ok=True)
def read(p): return json.loads(p.read_text(encoding='utf-8-sig'))
def config(root=ROOT):
    c=read(root/'config.example.json'); p=root/'config.json'
    if p.exists(): c.update(read(p))
    return c

def token_file(root=ROOT): return root/'runtime/api.token'
def desktop_token_file(root=ROOT): return root/'runtime/desktop.token'
def init_token(root=ROOT,desktop=False):
    p=desktop_token_file(root) if desktop else token_file(root); p.parent.mkdir(parents=True,exist_ok=True)
    try:
        with p.open('x',encoding='ascii') as f: f.write(secrets.token_urlsafe(48))
    except FileExistsError: pass
    return p.read_text(encoding='ascii').strip()
def local_path(value, roots, file=False):
    if not isinstance(value,str) or not value: raise ValueError('Path required')
    p=Path(value).resolve(strict=True)
    if not any(p.is_relative_to(Path(r).resolve()) for r in roots): raise ValueError('Path outside configured workspace roots')
    if any(x.lower() in ('.secrets','.ssh','.git','.env','credentials','secrets') or x.lower().startswith('.env.') or x.lower().endswith(('.pem','.key','.pfx','.kdbx')) for x in p.parts): raise ValueError('Sensitive path is not a job input')
    if file and not p.is_file(): raise ValueError('File required')
    if not file and not p.is_dir(): raise ValueError('Directory required')
    return str(p)

class Runtime:
    def __init__(self,c):
        self.settings=c; self.agent=Path(c['agent_root']).resolve(); sys.path.insert(0,str(self.agent))
        from rkt_agent import residency, config as ac
        from rkt_agent.locking import lease, fair_lease
        self.r=residency; self.ac=ac; self.lease=fair_lease; self.singleton_lease=lease
        self.workspace=self.agent/'work'/'control'; self.workspace.mkdir(parents=True,exist_ok=True)
    def cfg(self):
        c=self.ac.load(); c['media_enabled']=self.settings.get('media_enabled',True); return c
    def roots(self): return [self.workspace,*self.settings.get('allow_project_roots',[])]
    def profile(self): return self.r.policy() or {'profile':self.settings['default_profile'],'target':'image','restore':self.settings['restore_profile']}
    def save_profile(self,p): self.ac.atomic(self.r.STATE,p)
    def validate(self,req):
        op=req.get('operation'); mode=req.get('mode','quality'); p=req.get('params',{})
        if not isinstance(p,dict):raise ValueError('Invalid params')
        if not self.settings.get('media_enabled',True) and (op in ('image_create','image_edit','video_create','video_trim','video_voiceover','speech','clone_voice','transcribe') or mode in ('quality','fast') and op=='agent' or op=='profile' and p.get('profile') in ('quality','fast')): raise ValueError('Media disabled on this server')
        if op not in OPERATIONS or mode not in ('professional','quality','fast') or not isinstance(p,dict): raise ValueError('Invalid operation/mode/params')
        if op=='model':
            if set(p)!={'model','action'} or not isinstance(p['model'],str) or not p['model'] or len(p['model'])>256 or p['action'] not in ('load','unload'):raise ValueError('Invalid model request')
        if op=='profile':
            if p.get('profile') not in MODES or p.get('target','image') not in ('image','video','none'): raise ValueError('Invalid profile or target')
            if 'warm' in p and type(p['warm']) is not bool: raise ValueError('warm must be boolean')
            if 'restore' in p and type(p['restore']) is not bool: raise ValueError('restore must be boolean')
        if op in ('image_create','image_edit','video_create','speech','clone_voice','transcribe') and mode=='professional': raise ValueError('Use quality or fast for media')
        if op in ('image_create','image_edit') and mode!='quality': raise ValueError('Image generation is available only in Quality mode')
        if op in ('image_create','image_edit','video_create'):
            if 'media_model' in p:
                model=p.get('media_model');kind=p.get('media_model_kind')
                if not isinstance(model,str) or kind not in ('image','video'):raise ValueError('Invalid selected media model')
                from .operations import model_catalog
                catalog=model_catalog(self);rows=catalog.get('models',[])+catalog.get('media_pipelines',[])
                selected=next((row for row in rows if isinstance(row,dict) and row.get('id')==model),None)
                expected='video' if op=='video_create' else 'image'
                if not selected or selected.get('backend')!='comfy' or selected.get('kind')!=kind or kind!=expected:
                    raise ValueError('Selected media model is unavailable for this operation')
            from rkt_agent.media_dimensions import delivery
            delivery(p,video=op=='video_create')
            if 'frames' in p and (type(p['frames']) is not int or not 5<=p['frames']<=81 or (p['frames']-1)%4): raise ValueError('Invalid video frame count')
            if op=='video_create':
                from rkt_agent.video_output import settings as video_settings
                video_settings(p)
            if 'seed' in p and (type(p['seed']) is not int or not 0<=p['seed']<2**32): raise ValueError('Seed must be uint32')
            prompts=p.get('prompts',[p.get('prompt')]);
            if not isinstance(prompts,list) or not 1<=len(prompts)<=60 or not all(isinstance(s,str) and 0<len(s.strip())<=12000 for s in prompts): raise ValueError('1–60 nonempty prompts required')
            if op in ('image_create','image_edit') and p.get('purpose')!='personal_research': raise ValueError('Qwen Image requires explicit personal_research purpose; obey model license')
        if op in ('image_edit','clone_voice','transcribe','video_trim','video_voiceover') or (op=='video_create' and p.get('reference')):
            for k in {'image_edit':['reference'],'clone_voice':['reference'],'transcribe':['source'],'video_trim':['source'],'video_voiceover':['source','other'],'video_create':['reference']}[op]: p[k]=local_path(p.get(k),self.roots(),True)
        if op in ('speech','clone_voice') and (not isinstance(p.get('text'),str) or not 1<=len(p['text'].strip())<=5000): raise ValueError('Speech text must have 1–5000 characters')
        if op in ('clone_voice','transcribe') and set(p)-({'text','reference'} if op=='clone_voice' else {'source'}): raise ValueError('Unknown worker parameters')
        if op=='agent':
            if mode!='professional' and p.get('purpose')!='personal_research': raise ValueError('Media agent requires explicit personal_research purpose')
            if not isinstance(p.get('task'),str) or not 0<len(p['task'].strip())<=64000: raise ValueError('Task required')
            if p.get('permissions','workspace') not in ('readonly','workspace'): raise ValueError('API only supports readonly/workspace; use interactive CLI for elevated tools')
            if p.get('project'): p['project']=local_path(p['project'],self.roots())
            if 'context' in p and (type(p['context']) is not int or not 4096<=p['context']<=131072): raise ValueError('Invalid context')
        if op=='script':
            if p.get('id') not in self.settings.get('scripts',{}): raise ValueError('Script not registered by operator')
            if set(p)-{'id'}: raise ValueError('Script parameters are operator-configured, not arbitrary API commands')
        result={'operation':op,'mode':mode,'params':p,'priority':ops.priority(req)}
        if op=='script':
            resource=self.settings['scripts'][p['id']].get('resource','integrated')
            if resource not in ('integrated','cpu','gpu_media','gpu_llm'):raise ValueError('Invalid registered script resource')
            if resource=='gpu_media' and not self.settings.get('media_enabled',True):raise ValueError('Media disabled')
            if resource=='cpu':result['resource_lane']='cpu'
        if op in ('speech','clone_voice','transcribe'):
            c=self.cfg()
            if (op=='speech' and c['media'].get('tts_device','cpu')=='cpu') or (op!='speech' and c.get('workers',{}).get(op,{}).get('gpu') is False):result['resource_lane']='cpu'
        return result
    def execute(self,job,progress,stopped=lambda:False):
        from rkt_agent.media import Media
        from rkt_agent.engine import Engine
        from rkt_agent.session import Session
        from rkt_agent import av,workers
        c=self.cfg(); op=job['operation']; p=job['params']; mode=job['mode']; project=self.workspace/job['id']; project.mkdir(exist_ok=True)
        m=Media(c,progress)
        if op=='model':return ops.model_action(self,p,progress)
        if op=='profile':
            desired={'profile':p['profile'],'target':p.get('target','image'),'restore':p.get('restore',self.profile().get('restore',True)),'warm':p.get('warm',True)}
            desired['pins']=list(self.profile().get('pins',[]))
            if self.settings.get('managed_idle_lifecycle',False):
                desired.update(restore=False,pins=[])
            if desired['profile']=='off':
                from rkt_agent.voice_pool import close_all
                close_all()
            # Persist desired state only after acquiring shared GPU lock. No interruption of active work.
            with self.lease(self.ac.gpu_lock(c),c['limits']['gpu_wait'],progress):
                if desired['profile']=='off':
                    self.r.release_all(c); desired['pins']=[]; desired['warm']=False; self.save_profile(desired)
                else:self.save_profile(desired)
                if desired['profile']=='professional' and desired['warm'] or desired['profile']=='auto' and desired['pins']:
                    try:
                        if desired['profile']=='professional':self.r.warm_llm(c)
                        for name in desired['pins']:
                            if desired['profile']!='professional' or not (self.r.same(name,c['backend']['model']) if c['backend']['kind']=='ollama' else name==c['backend']['model']):self.r.warm_llm(c,name)
                    finally:
                        marker=self.r.current()
                        if marker.get('restore_pending'):self.r.mark(marker.get('backend','llm'),marker.get('target'),restore_pending=False)
                elif desired['profile'] in ('quality','fast') and desired['warm'] and desired['target']!='none':
                    # No dedicated model-only preload API for arbitrary Comfy workflows. One explicit warmup generation.
                    pass
                else: return {'profile':desired,'note':'Policy applied; loads on next request'}
            if desired['profile'] in ('quality','fast') and desired['warm'] and desired['target']!='none':
                a={'prompt':'A plain blue circle on a white background, simple clean geometric shape','width':384,'height':384,'seed':42,'frames':5}
                result=m.run(desired['profile'],'video' if desired['target']=='video' else 'create',a,project)
                return {'profile':desired,'warmup':result,'note':'Warmup generation completed; runtime may offload components as needed'}
            return {'profile':desired}
        if op in ('image_create','image_edit','video_create'):
            if op.startswith('image') and not c['media'].get('allow_research_models'): raise PermissionError('Research route disabled in agent config')
            prompts=p.get('prompts',[p.get('prompt')]); results=[]
            for i,text in enumerate(prompts):
                if stopped():return {'files':results,'partial':True,'completed':i}
                progress(f'{i+1}/{len(prompts)}'); a={k:v for k,v in p.items() if k in ('negative','seed','width','height','reference','frames','resolution','fps','media_model','media_model_kind')}; a['prompt']=text
                result=m.run(mode,{'image_create':'create','image_edit':'edit','video_create':'video'}[op],a,project); results+=result['files']
                atomic(project/'partial.json',{'files':results,'completed':i+1})
            return {'files':results}
        if op=='speech': return m.speech(p['text'],p.get('voice',''),project,mode)
        if op in ('clone_voice','transcribe'): return workers.run(c,op,p,project,progress)
        if op in ('video_trim','video_voiceover'):
            return {'files':[av.edit(c,project,'trim' if op=='video_trim' else 'voiceover',p['source'],p.get('other'),p.get('start',0),p.get('duration',5))]}
        if op=='agent':
            # Same engine and session store as CLI; no arbitrary shell through HTTP.
            s=Session(name='control-'+job['id'],project=p.get('project',project),mode=mode)
            if 'context' in p: c['profiles'][mode]['context']=p['context']
            with self.singleton_lease(s.lock,1):
                eng=Engine(c,s,p.get('permissions','workspace'),lambda *_:False,progress,lambda _:None)
                eng.stopped=stopped;eng.tools.stopped=stopped
                orig=eng.infer
                def measured(*a,**kw):
                    from . import metrics
                    started=time.perf_counter();metrics.begin()
                    try:
                        msg,usage=orig(*a,**kw)
                        usage=dict(usage or {},outcome='success');metrics.record(usage);return msg,usage
                    except BaseException as error:
                        metrics.record({'model':c['backend']['model'],'wall_seconds':round(time.perf_counter()-started,3),
                                        'outcome':'cancelled' if isinstance(error,KeyboardInterrupt) else 'error',
                                        'error_type':type(error).__name__})
                        raise
                    finally:metrics.end()
                eng.infer=measured
                answer=eng.turn(p['task']); s.save()
            if stopped():return {'session':s.name,'answer':answer,'partial':True}
            if s.data['status'] not in ('done','responded'): raise RuntimeError(f"Agent {s.data['status']}; session {s.name}; {answer[:500]}")
            return {'session':s.name,'answer':answer,'project':s.data['project']}
        if op=='script':
            spec=self.settings['scripts'][p['id']]; argv=spec['argv'];
            if not isinstance(argv,list) or not argv or not all(isinstance(a,str) for a in argv) or not Path(argv[0]).is_absolute(): raise ValueError('Script executable must be absolute')
            # Operator selects whether a script already participates in the shared guard.
            from contextlib import nullcontext
            resource=spec.get('resource','integrated')
            if resource not in ('integrated','cpu','gpu_media','gpu_llm'):raise ValueError('Invalid registered script resource')
            with (self.lease(self.ac.gpu_lock(c),c['limits']['gpu_wait'],progress) if resource.startswith('gpu_') else nullcontext()), (project/'script.log').open('wb') as log:
                if resource=='gpu_media':m.guard()
                elif resource=='gpu_llm':self.r.prepare_llm(c)
                subprocess.run(argv,cwd=spec.get('cwd',str(project)),stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,timeout=min(7200,max(1,int(spec.get('timeout',600)))),check=True,shell=False)
            return {'log':str(project/'script.log')}
        raise ValueError('Unknown operation')
    def restore_pinned_if_needed(self):
        if self.settings.get('managed_idle_lifecycle',False):return None
        p=self.profile(); mode=p.get('profile'); marker=self.r.current(); current=marker.get('backend')
        if not self.settings.get('restore_pinned_after_queue',True) or not (p.get('warm',False) or p.get('pins')): return None
        wanted='llm' if mode=='professional' or mode=='auto' and p.get('pins') else 'media' if mode in ('quality','fast') and p.get('target','image')!='none' else None
        if wanted and ((current and current!=wanted) or (wanted=='llm' and marker.get('restore_pending'))): return {'operation':'profile','params':p}
        return None
    def status(self):
        c=self.cfg(); d={'profile':self.profile(),'last_backend':self.r.current(),'llm':{},'comfy':{},'ram':{},'gpu':[],'agent_root':str(self.agent),'server':__import__('socket').gethostname(),'domain':self.settings.get('domain',''),'media_enabled':self.settings.get('media_enabled',True)}
        from .metrics import snapshot
        d['generation']=snapshot()
        try:
            if c['backend']['kind']=='ollama':
                resident=self.r.ollama_models(c); tags=self.r.llm(c,'/api/tags',timeout=5).get('models',[]); model=c['backend']['model']
                d['llm']={'ok':True,'kind':'ollama','resident':resident,'model':model,'registered':any(self.r.same(m.get('name',m.get('model','')),model) for m in tags)}
                from .kv_telemetry import ollama_sample
                d['llm'].update(ollama_sample(ROOT/'runtime'/'ollama-kv.log',resident,model,c['backend']['url']))
            else:
                model=c['backend']['model']; models=self.r.router_models(c) if c.get('residency',{}).get('llama_router',False) else self.r.llm(c,'/v1/models',timeout=5).get('data',[]); d['llm']={'ok':True,'kind':'router','resident':[m for m in models if m.get('status',{}).get('value') in ('loaded','loading','unloading')],'model':model,'registered':any(m.get('id')==model for m in models)}
                gateway=ops.gateway_residency(self,c)
                if gateway:
                    d['llm'].update(kind='gateway',pinned=gateway.get('home'),resident=[
                        {'name':slot['loaded']} for slot in gateway.get('slots',{}).values() if slot.get('loaded') and slot.get('ready')])
                    from .kv_telemetry import sample
                    d['llm'].update(sample(ROOT/'runtime'/'llama-kv.json',gateway,model))
        except Exception as e: d['llm']={'ok':False,'error':str(e),'model':c['backend']['model']}
        try:
            if not c['media_enabled']:raise RuntimeError('Media disabled')
            q=self.r.comfy(c,'/queue',timeout=3); d['comfy']={'ok':True,'running':len(q.get('queue_running',[])),'pending':len(q.get('queue_pending',[]))}
        except Exception as e: d['comfy']={'ok':False,'error':str(e)}
        try:
            import psutil
            d['cpu']={'percent':psutil.cpu_percent(interval=None),'logical':psutil.cpu_count(),'physical':psutil.cpu_count(logical=False)}
            d['uptime_seconds']=max(0,time.time()-psutil.boot_time())
            v=psutil.virtual_memory(); d['ram']={'total_mib':v.total//2**20,'available_mib':v.available//2**20,'used_mib':(v.total-v.available)//2**20}
        except Exception: pass
        try:
            s=subprocess.run(['nvidia-smi','--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu,power.draw','--format=csv,noheader,nounits'],capture_output=True,text=True,timeout=4,check=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            for line in s.stdout.splitlines():
                cols=[a.strip() for a in line.split(',')]; d['gpu'].append(dict(zip(('name','used_mib','total_mib','utilization','temperature','power_w'),cols)))
        except Exception: pass
        d['scripts']=list(self.settings.get('scripts',{})); return d

class JobPersistenceError(RuntimeError):
    pass


class Queue:
    def __init__(self,root,rt):
        self.root=root; self.rt=rt; self.cv=threading.Condition(); self.items={}; self.telemetry={}; self.desktop=None; self.draining=False; self.direct=0; self.direct_requests={}; self.stopping=set(); self.last_affinity={}; self.last_owner={}; self.closed=threading.Event(); self.last_restore_attempt=None; self.history=ops.History(root.parent/(root.name+'-metrics.sqlite3'),rt.settings.get('history_samples',2880)); root.mkdir(parents=True,exist_ok=True)
        from .job_store import JobStore
        self.items=JobStore(root)
        self.storage_fault=None
        self.workers=[]

    def save(self,j):
        with self.cv:
            try:
                self.items.save(j)
            except Exception as exc:
                # Latch drain until restart. A failed result commit must never
                # dispatch an already performed external operation again.
                self.storage_fault=type(exc).__name__
                self.draining=True
                self.cv.notify_all()
                logging.error('Job persistence failed (%s); dispatch suspended', self.storage_fault)
                raise JobPersistenceError('Job storage unavailable') from exc

    def transition(self,job,**changes):
        self.save(job | changes)

    def start_worker(self,lane,index):
        worker=threading.Thread(target=self.run,args=(lane,),daemon=True,name=f'{lane}-queue-{index}')
        self.workers.append(worker)
        worker.start()

    def add(self,req,key=None,owner='automation'):
        original=copy.deepcopy(req); req=self.rt.validate(copy.deepcopy(req)); req['priority']=ops.priority(original)
        return self.enqueue(req,key,owner)
    def enqueue(self,req,key=None,owner='automation'):
        if key is not None and (not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9._:-]{1,128}',key)):raise ValueError('Invalid Idempotency-Key')
        req=dict(req); req['priority']=ops.priority(req); digest=ops.fingerprint(req)
        with self.cv:
            if key:
                existing=self.items.request(owner,key)
                if existing:
                    if existing.get('request_digest')!=digest:raise ValueError('Idempotency-Key reused with different request')
                    return copy.deepcopy(existing)
            if self.draining:raise ValueError('Service is draining; new jobs disabled')
            if sum(j['state']=='queued' or (j['state']=='paused' and not j.get('started')) for j in self.items.active())+sum(d['state']=='queued' for d in self.direct_requests.values())>=self.rt.settings['queue_limit']: raise ValueError('Queue full')
            j=dict(req,id=uuid.uuid4().hex,state='queued',created=time.time());
            if key:j.update(request_key=key,request_owner=owner,request_digest=digest)
            self.save(j); self.cv.notify_all(); return copy.deepcopy(j)
    def get(self,id):
        with self.cv:
            if id not in self.items: raise KeyError(id)
            return copy.deepcopy(self.items[id])
    @staticmethod
    def operator_owner(job):
        return str(job.get('desktop_owner') or job.get('request_owner') or 'automation')
    def page(self,include_desktop=False,owner=None,limit=100,offset=0,state=None,include_owner=False):
        limit=max(1,min(500,int(limit)));offset=max(0,int(offset))
        with self.cv:
            # Direct inference is transient, merge its small active set with indexed records.
            direct=[self.operator_direct_row(ident,item) if include_owner else self.direct_row(ident,item) for ident,item in self.direct_requests.items() if owner is None or item['owner']==owner] if include_desktop else []
            direct=[j for j in direct if not state or j['state']==state]
            rows,total=self.items.page(include_desktop,owner,state,limit+offset if direct else limit,0 if direct else offset)
            if direct:
                rank={'running':0,'stop_requested':0,'queued':1,'paused':1}
                rows=sorted(rows+direct,key=lambda j:(rank.get(j['state'],2),-j['created'],j['id']))[offset:offset+limit];total+=len(direct)
            result=[]
            for j in rows:
                row={k:j[k] for k in ('id','operation','mode','state','created','priority','started','finished') if k in j}|{'progress':j.get('progress',''),'error':j.get('error','')}
                if include_owner:
                    row['owner']=str(j.get('owner') or self.operator_owner(j))
                    row['pause_requested']=bool(j.get('pause_requested'))
                    resume_hint=(j.get('result') or {}).get('resume_hint') if isinstance(j.get('result'),dict) else None
                    row['resumable']=j.get('state')=='paused' and (not j.get('started') or resume_hint in ('operator_pause','permission_wait'))
                result.append(row)
            return {'jobs':result,'total':total,'next_offset':offset+limit if offset+limit<total else None}
    def list(self,include_desktop=False,owner=None):
        return self.page(include_desktop,owner)['jobs']
    def operator_job(self,ident):
        with self.cv:
            if ident in self.direct_requests:
                return self.operator_direct_row(ident,self.direct_requests[ident])
        j=self.get(ident)
        if j['operation']!='desktop_chat':return j|{'owner':self.operator_owner(j)}
        # Operator view deliberately omits chat prompts, paths and credential material.
        return {k:v for k,v in j.items() if k not in ('params','result','request_digest','request_key')}|{'chat':j['params']['chat'],'session_status':j.get('result',{}).get('session_status'),'owner':self.operator_owner(j)}
    def operator_action(self,ident,action):
        with self.cv:
            if ident in self.direct_requests:
                if action!='cancel':raise ValueError('Direct inference can only be cancelled')
                self.direct_requests[ident]['stop'].set();self.cv.notify_all();return {'id':ident,'state':'stop_requested'}
        j=self.get(ident)
        if j['operation']=='desktop_chat':
            if action in ('pause','resume'):return getattr(self,action)(ident)
            if j['state'] in ('queued','paused'):return self.cancel(ident)
            if self.desktop is None:raise ValueError('Desktop transport unavailable')
            return self.desktop.stop(j['params']['chat'])
        return getattr(self,action)(ident)
    def set_priority(self,ident,data):
        priority=ops.priority(data)
        with self.cv:
            if ident in self.direct_requests:
                row=self.direct_requests[ident]
                if row['state']!='queued' or row['stop'].is_set():raise ValueError('Only queued jobs may be reprioritized')
                row['priority']=priority
            else:
                row=self.items[ident]
                if row['state']!='queued':raise ValueError('Only queued jobs may be reprioritized')
                row['priority']=priority;self.save(row)
            self.cv.notify_all()
        return {'id':ident,'priority':priority}
    def counts(self):
        with self.cv:return {state:sum(j['state']==state for j in self.items.active()) for state in ('queued','running','paused','stop_requested')}
    def owner_queue(self,owner):
        """Only aggregate occupancy and the requesting owner's positions are public."""
        with self.cv:
            now=time.time()
            rows={j['id']:j for j in self.items.active()}
            for ident,item in self.direct_requests.items():
                rows[ident]=dict(self.direct_row(ident,item),desktop_owner=item['owner'])
            pending=sorted(self.gpu_candidates(),key=lambda job:ops.queue_score(job,self.last_affinity.get('gpu',''),now,30),reverse=True)
            positions={row['id']:position for position,row in enumerate(pending,1)}
            active=[row for row in rows.values() if row['state'] in ('running','stop_requested')]
            own=[dict(id=row['id'],state=row['state'],position=positions.get(row['id']),
                      wait_seconds=int(max(0,now-row['created'])) if row['state']=='queued' else 0)
                 for row in rows.values() if row.get('desktop_owner')==owner]
            queued=[row for row in rows.values() if row['state']=='queued']
            return {'active':len(active),'queued':len(queued),'gpu_busy':self.gpu_busy(),
                    'oldest_wait_seconds':int(max([0]+[now-row['created'] for row in queued])),
                    'active_devices':len({row['desktop_owner'] for row in rows.values()
                                          if row.get('desktop_owner') and row['state'] in ('queued','running','stop_requested')}),
                    'own':own}
    def cancel(self,id):
        with self.cv:
            j=self.items[id]
            if j['state'] in ('queued','paused'): j.update(state='cancelled',finished=time.time())
            elif j['state']=='running' and j['operation'] in ('image_create','image_edit','video_create','agent'):
                j['state']='stop_requested'
            else: raise ValueError('Job cannot be cancelled at this stage; active indivisible operations finish normally')
            self.save(j)
            if j['state']=='stop_requested':self.stopping.add(id)
            self.cv.notify_all();return copy.deepcopy(j)
    def pause(self,id):
        with self.cv:
            j=self.items[id]
            if j['state']=='running' and j['operation']=='desktop_chat':
                j['pause_requested']=True;self.save(j);return copy.deepcopy(j)
            if j['state']!='queued':raise ValueError('Only queued jobs or running desktop chats can be paused')
            j['state']='paused';self.save(j);return copy.deepcopy(j)
    def resume(self,id):
        with self.cv:
            j=self.items[id]
            if j['state']!='paused':raise ValueError('Only paused jobs can resume')
            if j.get('started'):
                if j.get('result',{}).get('resume_hint') not in ('operator_pause','permission_wait','transport'):raise ValueError('No resumable checkpoint')
                if j['result']['resume_hint']=='transport':
                    j['transport_retries']=0
                    j.pop('error',None)
                j['auto_resume']=j['result']['resume_hint'];j['started']=None
            j.pop('pause_requested',None)
            j['state']='queued';self.save(j);self.cv.notify_all();return copy.deepcopy(j)
    def lifecycle(self):
        with self.cv:return {'draining':self.draining,'storage_fault':self.storage_fault,'workers':{w.name:w.is_alive() for w in self.workers},'direct_requests':self.direct,'active_jobs':sum(j['state'] in ('running','stop_requested') for j in self.items.active()),'queued':sum(j['state']=='queued' for j in self.items.active())}
    def drain(self,enabled=True):
        with self.cv:
            if not enabled and self.storage_fault:
                raise ValueError('Job storage failure; repair storage and restart service')
            self.draining=enabled
            self.cv.notify_all()
            return self.lifecycle()
    def start_direct(self,ident=None,owner=None):
        with self.cv:
            if self.draining:raise ValueError('Service is draining; new inference disabled')
            if ident is not None:
                if not re.fullmatch(r'[0-9a-f]{32}',ident):raise ValueError('Invalid inference request ID')
                if ident in self.direct_requests:raise ValueError('Inference request already active')
                if sum(j['state']=='queued' or (j['state']=='paused' and not j.get('started')) for j in self.items.active())+sum(d['state']=='queued' for d in self.direct_requests.values())>=self.rt.settings['queue_limit']:raise ValueError('Queue full')
                cfg=self.rt.cfg() if callable(getattr(self.rt,'cfg',None)) else {};cfg=cfg if isinstance(cfg,dict) else {};backend=cfg.get('backend',{});backend=backend if isinstance(backend,dict) else {}
                lane=backend.get('resource_lane','gpu');slots=backend.get('parallel_sessions',1)
                if lane not in ('cpu','gpu') or type(slots) is not int or not 1<=slots<=4:raise ValueError('Invalid inference resource configuration')
                self.direct_requests[ident]={'owner':owner,'stop':threading.Event(),'created':time.time(),'state':'queued','priority':0,'resource_lane':lane,'parallel_sessions':slots}
            self.direct+=1;self.cv.notify_all()
            return self.direct_requests[ident]['stop'] if ident else None
    def direct_row(self,ident,item):
        return {'id':ident,'operation':'inference','mode':'inference','state':'stop_requested' if item['stop'].is_set() else item['state'],'created':item['created'],'priority':item['priority'],'progress':'Ожидание GPU' if item['state']=='queued' else 'Прямой инференс'}
    def operator_direct_row(self,ident,item):
        row=self.direct_row(ident,item);row['owner']=item['owner'];row['resumable']=False;return row
    def scheduler_direct_row(self,ident,item):
        row=self.direct_row(ident,item);row['desktop_owner']=item.get('owner') or 'local-admin';return row
    @staticmethod
    def scheduler_owner(job):
        return str(job.get('desktop_owner') or job.get('request_owner') or job.get('owner') or 'automation')
    def choose_fair(self,candidates,lane):
        """Rotate equal-priority LLM work across owners without changing priority policy."""
        if not candidates:return None
        chosen=ops.choose(candidates,self.last_affinity.get(lane,''))
        last=self.last_owner.get(lane,'')
        if not last or self.scheduler_owner(chosen)!=last:return chosen
        priority=int(chosen.get('priority',0))
        peers=[job for job in candidates if int(job.get('priority',0))==priority
               and self.scheduler_owner(job)!=last]
        return ops.choose(peers,self.last_affinity.get(lane,'')) if peers else chosen
    def gpu_candidates(self):
        return [j for j in self.items.active() if j['state']=='queued' and ops.lane(j)=='gpu']+[self.scheduler_direct_row(i,d) for i,d in self.direct_requests.items() if d['state']=='queued' and d.get('resource_lane','gpu')=='gpu' and not d['stop'].is_set()]
    def gpu_busy(self):
        return any(d['state']=='running' and d.get('resource_lane','gpu')=='gpu' for d in self.direct_requests.values()) or any(j['state'] in ('running','stop_requested') and ops.lane(j)=='gpu' for j in self.items.active())
    def wait_direct(self,ident,notify=lambda:None):
        deadline=time.monotonic()+1800;last=0
        while True:
            with self.cv:
                item=self.direct_requests[ident]
                if item['stop'].is_set() or self.closed.is_set() or self.draining:raise KeyboardInterrupt('Inference cancelled before execution')
                lane=item.get('resource_lane','gpu');slots=item.get('parallel_sessions',1)
                rows=([j for j in self.items.active() if j['state']=='queued' and ops.lane(j)==lane]
                      +[self.scheduler_direct_row(i,d) for i,d in self.direct_requests.items() if d['state']=='queued' and d.get('resource_lane','gpu')==lane and not d['stop'].is_set()])
                active_direct=sum(d['state']=='running' and d.get('resource_lane','gpu')==lane for d in self.direct_requests.values())
                active_jobs=[j for j in self.items.active() if j['state'] in ('running','stop_requested') and ops.lane(j)==lane]
                shared_jobs=sum(j['operation'] in ('agent','desktop_chat') for j in active_jobs)
                exclusive_jobs=any(j['operation'] not in ('agent','desktop_chat') for j in active_jobs)
                if not exclusive_jobs and active_direct+shared_jobs<slots and rows and self.choose_fair(rows,lane)['id']==ident:
                    item['state']='running';self.last_owner[lane]=self.scheduler_owner(self.scheduler_direct_row(ident,item));self.cv.notify_all();return
                if time.monotonic()>=deadline:raise TimeoutError('Inference queue timeout')
                self.cv.wait(.25)
            if time.monotonic()-last>=3:notify();last=time.monotonic()
    def cancel_direct(self,ident,owner):
        with self.cv:
            item=self.direct_requests.get(ident)
            if not item or item['owner']!=owner:raise KeyError('inference request')
            item['stop'].set();self.cv.notify_all();return {'id':ident,'state':'stop_requested'}
    def end_direct(self,ident=None):
        with self.cv:
            if ident is not None:self.direct_requests.pop(ident,None)
            self.direct-=1;self.cv.notify_all()
    def run(self,worker=None):
        while not self.closed.is_set():
            with self.cv:
                if self.closed.is_set():return
                if self.draining:self.cv.wait(1);continue
                now=time.time()
                candidates=[j for j in self.items.active() if j['state']=='queued'
                            and j.get('retry_at',0)<=now and (worker is None or ops.lane(j)==worker)]
                if worker!='cpu':
                    gpu_active=[j for j in self.items.active() if j['state'] in ('running','stop_requested') and ops.lane(j)=='gpu']
                    shared_active=sum(j['operation'] in ('agent','desktop_chat') for j in gpu_active)+sum(d['state']=='running' and d.get('resource_lane','gpu')=='gpu' for d in self.direct_requests.values())
                    exclusive_active=any(j['operation'] not in ('agent','desktop_chat') for j in gpu_active)
                    try:slots=self.rt.cfg().get('backend',{}).get('parallel_sessions',1)
                    except Exception:slots=1
                    slots=slots if type(slots) is int and 1<=slots<=4 else 1
                    if exclusive_active or shared_active>=slots:candidates=[j for j in candidates if ops.lane(j)=='cpu']
                    else:
                        if shared_active:candidates=[j for j in candidates if j['operation'] in ('agent','desktop_chat')]
                        candidates += [self.direct_row(i,d) for i,d in self.direct_requests.items() if d['state']=='queued' and d.get('resource_lane','gpu')=='gpu' and not d['stop'].is_set()]
                elif any(d['state']=='running' and d.get('resource_lane')=='cpu' for d in self.direct_requests.values()):
                    candidates=[]
                if not candidates:self.cv.wait(.25);continue
                lane=worker or 'gpu';j=self.choose_fair(candidates,lane)
                if j['operation']=='inference':self.cv.notify_all();self.cv.wait(.25);continue
                try:
                    self.transition(j,state='running',started=time.time(),queue_seconds=max(0,time.time()-j['created']))
                except JobPersistenceError:
                    continue
                self.last_owner[lane]=self.scheduler_owner(j)
            def progress(text):
                with self.cv:
                    self.transition(j,progress=str(text)[:500])
            def stopped():
                with self.cv:return j['id'] in self.stopping
            try:
                if j['operation']=='desktop_chat':
                    if self.desktop is None:raise RuntimeError('Desktop transport unavailable')
                    result=self.desktop.execute(copy.deepcopy(j),progress)
                    if result.get('retry_transport'):
                        with self.cv:
                            if stopped():
                                j.update(state='cancelled',finished=time.time())
                            else:
                                attempt=j.get('transport_retries',0)+1
                                if attempt>6:
                                    j.update(state='paused',result={'resume_hint':'transport'},
                                             error='Transport retry limit reached; resume checkpoint manually.')
                                    j.pop('retry_at',None)
                                else:
                                    j.update(state='queued',auto_resume='transport',transport_retries=attempt,
                                             retry_at=time.time()+min(300,3*2**(attempt-1)),started=None)
                            self.save(j)
                        continue
                    state={'paused':'paused','interrupted':'interrupted','stopped':'cancelled','cancelled':'cancelled'}.get(result.get('session_status'),'done' if result.get('session_status') in ('done','responded') else 'failed')
                else:
                    import inspect
                    args=(copy.deepcopy(j),progress)
                    result=self.rt.execute(*args,stopped=stopped) if 'stopped' in inspect.signature(self.rt.execute).parameters else self.rt.execute(*args)
                    state='cancelled' if result.get('partial') else 'done'
                with self.cv:
                    self.transition(j,state=state,result=result,finished=time.time())
                    if state=='paused' and result.get('resume_hint')=='permission_wait' and self.desktop:
                        if self.desktop.approvals_decided(j['id']):self.resume(j['id'])
            except JobPersistenceError:
                continue
            except (Exception,KeyboardInterrupt) as e:
                with self.cv:
                    try:
                        self.transition(j,state='cancelled' if stopped() else 'failed',error=str(e)[:2000],finished=time.time())
                    except JobPersistenceError:
                        continue
            finally:
                with self.cv:self.stopping.discard(j['id']);self.last_affinity[worker]=ops.affinity(j);self.cv.notify_all()
            if worker!='cpu' and j['operation'] not in ('profile','model'):self.maybe_restore()
    def maybe_restore(self):
        if not hasattr(self.rt,'restore_pinned_if_needed'):return
        with self.cv:
            if self.draining or self.direct or any(x['state'] in ('queued','running','stop_requested') and ops.lane(x)=='gpu' for x in self.items.active()):return
            try:
                req=self.rt.restore_pinned_if_needed()
                if req:
                    marker=ops.fingerprint(self.rt.r.current())
                    if marker==self.last_restore_attempt:return
                    self.last_restore_attempt=marker;self.add(req)
            except Exception as e:self.telemetry=self.telemetry|{'restore_error':type(e).__name__}
    def close(self):
        with self.cv:self.closed.set();self.draining=True;self.cv.notify_all()
    def expire_media(self,c,seconds):
        from rkt_agent.voice_pool import close_idle
        close_idle(seconds)
        if not c.get('media_enabled',True):return
        now=time.monotonic()
        if now-getattr(self,'media_checked',0)<15:return
        self.media_checked=now
        comfy=self.rt.r.comfy(c,'/queue',timeout=3)
        history=self.rt.r.comfy(c,'/history?max_items=1',timeout=3)
        latest=next(iter(history),None)
        if latest!=getattr(self,'media_latest',None) or comfy.get('queue_running') or comfy.get('queue_pending'):
            self.media_latest=latest
            self.media_idle_since=now
        elif not hasattr(self,'media_idle_since'):
            self.media_idle_since=now
        if self.media_idle_since is None or now-self.media_idle_since<seconds:return
        with self.cv:
            if self.draining or self.gpu_busy() or self.gpu_candidates():return
            with self.rt.lease(self.rt.ac.gpu_lock(c),3,lambda _:None):
                queue=self.rt.r.comfy(c,'/queue',timeout=3)
                if queue.get('queue_running') or queue.get('queue_pending'):
                    self.media_idle_since=now
                    return
                self.rt.r.unload_comfy(c,optional=True)
                self.media_idle_since=None
    def monitor(self):
        while not self.closed.is_set():
            try:
                from . import metrics
                sample=self.rt.status()|{'sampled_at':time.time(),'service':self.telemetry.get('service',{})}
                with self.cv:sample['job_stats']=self.items.stats()
                metrics.set_resources(sample)
                self.history.add(sample,self.counts())
                self.telemetry=sample
            except Exception as e:
                # A failed poll is not a newer measurement. Retain the previous
                # sample with its original timestamp and a safe failure class.
                self.telemetry=self.telemetry | {'error':type(e).__name__,'failed_at':time.time()}
            if self.rt.settings.get('managed_idle_lifecycle',False):
                try:
                    c=self.rt.cfg();seconds=self.rt.r.idle_seconds(c)
                    if seconds:self.expire_media(c,seconds)
                except Exception as e:self.telemetry['idle_release_error']=type(e).__name__
            self.maybe_restore();self.closed.wait(3)

class Server(ThreadingHTTPServer):
    daemon_threads=True
    def __init__(self,address,q,token,desktop_token=None,devices=None):
        self.q=q; self.token=token; self.desktop_token=desktop_token; self.devices=devices; self.inference_token=None; self.gateway_only=False; self.control_only=False; self.allow_remote_automation=False; super().__init__(address,Handler)
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def reply(self,status,data):
        raw=json.dumps(data,ensure_ascii=False).encode(); self.send_response(status); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Cache-Control','no-store'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
    def handle_api(self,method):
        self.connection.settimeout(15)
        url=urlsplit(self.path); path=url.path; q=self.server.q; is_desktop=path.startswith('/desktop/v1/')
        if self.server.control_only and (is_desktop or path.startswith('/v1/openai/')):return self.reply(404,{'error':'Operator listener only'})
        if self.server.gateway_only and not path.startswith('/v1/openai/'):return self.reply(404,{'error':'Inference-only listener'})
        if path.startswith('/v1/openai/'):
            if not self.server.inference_token or not (ipaddress.ip_address(self.client_address[0]).is_loopback or self.client_address[0]==self.server.server_address[0]):return self.reply(403,{'error':'Local inference gateway disabled or not local'})
            if not hmac.compare_digest(self.headers.get('Authorization',''),'Bearer '+self.server.inference_token):return self.reply(401,{'error':'Unauthorized'})
            from .openai_gateway import route
            return route(self,method,path)
        if not is_desktop and not self.server.allow_remote_automation and not (ipaddress.ip_address(self.client_address[0]).is_loopback or self.client_address[0]==self.server.server_address[0]): return self.reply(403,{'error':'Automation API limited to local/WinRM access'})
        auth=self.headers.get('Authorization',''); owner=None
        if path=='/desktop/v1/auth/policy' and method=='GET':
            try:
                if not self.server.devices or not auth.startswith('Bearer '):raise PermissionError('Invalid credentials')
                policy=self.server.devices.device_policy(auth[7:])
                return self.reply(200,policy|{'domain':q.rt.settings.get('domain','')})
            except PermissionError:return self.reply(401,{'error':'Unauthorized'})
        if path=='/desktop/v1/auth/login' and method=='POST':
            try:
                size=int(self.headers.get('Content-Length','0'))
                if not 0<size<=4096 or not self.server.devices: raise ValueError('Invalid login')
                data=json.loads(self.rfile.read(size)); result=self.server.devices.login(data.get('token'),data.get('code'));result['domain']=q.rt.settings.get('domain','');return self.reply(200,result)
            except PermissionError as e:return self.reply(401,{'error':str(e)})
            except (ValueError,TypeError,AttributeError):return self.reply(400,{'error':'Invalid login'})
        if is_desktop and self.server.devices and auth.startswith('Bearer '): owner=self.server.devices.authenticate(auth[7:])
        token=self.server.desktop_token if is_desktop else self.server.token
        if not owner and (not token or not hmac.compare_digest(auth,'Bearer '+token)): return self.reply(401,{'error':'Unauthorized'})
        self.owner=owner or 'local-admin'
        if owner:
            from .tokens import scope_for
            scope=scope_for(path,method)
            if path!='/desktop/v1/capabilities' and not (method=='POST' and re.fullmatch(r'/desktop/v1/jobs/[0-9a-f]{32}/(?:cancel|pause|resume)',path)) and not self.server.devices.allowed(owner,scope):return self.reply(403,{'error':'Token scope denied'})
            if method=='POST' or scope=='inference':self.server.devices.audit(owner,method+' '+scope)
        self.request_key=self.headers.get('Idempotency-Key')
        try:
            if is_desktop:
                if q.desktop is None: return self.reply(503,{'error':'Desktop transport unavailable'})
                return self.desktop_route(method,path,url.query,q.desktop)
            if path=='/v1/supervisor':
                from .supervisor import operator_route
                return operator_route(self,method)
            if method=='GET':
                if path=='/v1/openapi.json':return self.reply(200,ops.openapi())
                if path=='/v1/models':return self.reply(200,ops.model_catalog(q.rt,parse_qs(url.query).get('details',['0'])[0]=='1'))
                if path=='/v1/metrics/history':return self.reply(200,{'samples':q.history.read(parse_qs(url.query).get('limit',['120'])[0])})
                if path=='/v1/metrics/generations':
                    from .metrics import history
                    return self.reply(200,{'generations':history(parse_qs(url.query).get('limit',['1000'])[0])})
                if path=='/v1/status': return self.reply(200,q.telemetry|{'jobs':q.list(include_desktop=True),'lifecycle':q.lifecycle()})
                if path=='/v1/jobs':
                    args=parse_qs(url.query);all_jobs=args.get('all',['0'])[0]=='1';return self.reply(200,q.page(all_jobs,limit=args.get('limit',['100'])[0],offset=args.get('offset',['0'])[0],state=args.get('state',[None])[0],include_owner=all_jobs))
                if re.fullmatch(r'/v1/operator/jobs/[0-9a-f]{32}',path):return self.reply(200,q.operator_job(path.split('/')[-1]))
                if re.fullmatch(r'/v1/jobs/[0-9a-f]{32}',path):
                    j=q.get(path.split('/')[-1]);
                    if j['operation']=='desktop_chat': raise KeyError('job')
                    return self.reply(200,j)
            if method=='POST':
                size=int(self.headers.get('Content-Length','0')); 
                if not 0<=size<=1024*1024: raise ValueError('Body too large')
                data=json.loads(self.rfile.read(size) or b'{}');
                if not isinstance(data,dict): raise ValueError('JSON object required')
                if path.startswith('/v1/service/'):
                    if not (ipaddress.ip_address(self.client_address[0]).is_loopback or self.client_address[0]==self.server.server_address[0]):return self.reply(403,{'error':'Local service control only'})
                    if path=='/v1/service/drain':return self.reply(200,q.drain(True))
                    if path=='/v1/service/undrain':
                        with q.cv:
                            if getattr(getattr(self.server,'primary',self.server),'shutting_down',False):raise ValueError('Service is stopping')
                            return self.reply(200,q.drain(False))
                    if path=='/v1/service/shutdown':
                        with q.cv:
                            state=q.lifecycle()
                            if not state['draining'] or state['active_jobs'] or state['direct_requests']:raise ValueError('Drain first; wait for active jobs and direct requests')
                            # Once committed, undrain cannot race with shutdown.
                            primary=getattr(self.server,'primary',self.server);primary.shutting_down=True
                        self.reply(200,{'state':'stopping','queued_preserved':state['queued']});threading.Thread(target=primary.shutdown,daemon=True).start();return
                if path=='/v1/jobs': return self.reply(202,q.add(data,self.headers.get('Idempotency-Key')))
                if re.fullmatch(r'/v1/operator/jobs/[0-9a-f]{32}/priority',path):
                    return self.reply(200,q.set_priority(path.split('/')[-2],data))
                if re.fullmatch(r'/v1/operator/jobs/[0-9a-f]{32}/(cancel|pause|resume)',path):
                    jid,action=path.split('/')[-2:];return self.reply(200,q.operator_action(jid,action))
                if path=='/v1/models':return self.reply(202,q.add({'operation':'model','params':data},self.request_key))
                if path=='/v1/profile': return self.reply(202,q.add({'operation':'profile','params':data},self.request_key))
                if re.fullmatch(r'/v1/jobs/[0-9a-f]{32}/(cancel|pause|resume)',path):
                    jid=path.split('/')[-2]
                    if q.get(jid)['operation']=='desktop_chat': raise KeyError('job')
                    return self.reply(200,getattr(q,path.rsplit('/',1)[-1])(jid))
            self.reply(404,{'error':'Unknown endpoint'})
        except KeyError: self.reply(404,{'error':'Not found'})
        except (ValueError,TypeError,PermissionError,OSError) as e: self.reply(400,{'error':str(e)})
        except Exception:
            ident=uuid.uuid4().hex[:12];typ,exc,tb=sys.exc_info();import traceback
            frames='; '.join(f'{Path(f.filename).name}:{f.lineno}:{f.name}' for f in traceback.extract_tb(tb))
            logging.getLogger(__name__).error('API error %s [%s %s] %s: %s',ident,method,path,typ.__name__,frames)
            self.reply(500,{'error':'Internal error; inspect service log','error_id':ident})
    def desktop_route(self,method,path,query,desktop):
        from . import compute
        # Every desktop chat operation is scoped to the authenticated device.
        m_owner=re.match(r'/desktop/v1/chats/([0-9a-f]{32})(?:/|$)',path)
        if m_owner and desktop.meta(m_owner[1]).get('owner')!=self.owner: raise PermissionError('Chat belongs to another device')
        git_route=re.fullmatch(r'/desktop/v1/chats/([0-9a-f]{32})/git',path)
        if git_route:
            from . import git_ui
            meta=desktop.meta(git_route[1]);root=meta['project']
            if meta['mode']=='assistant' or meta.get('location')!='server':raise PermissionError('Git review is only available for server projects')
            root=local_path(root,desktop.rt.settings.get('allow_project_roots',[]))
            if method=='GET':
                args=parse_qs(query);kind=args.get('kind',['worktree'])[0]
                if 'file' in args:return self.reply(200,git_ui.read_lines(root,args['file'][0],args.get('line',['1'])[0],kind))
                return self.reply(200,git_ui.snapshot(root,kind))
            if method=='POST':
                if meta['permissions']=='readonly':raise PermissionError('Read-only chat')
                size=int(self.headers.get('Content-Length','0'))
                if not 0<size<=4096:raise ValueError('Invalid Git request')
                data=json.loads(self.rfile.read(size))
                if set(data)!={'kind','id','action'}:raise ValueError('Invalid Git request')
                with desktop.q.cv:
                    for j in desktop.q.items.active():
                        if j['operation']!='desktop_chat' or j['state'] not in ('queued','running','stop_requested'):continue
                        other=Path(desktop.meta(j['params']['chat'])['project']).resolve()
                        if other.is_relative_to(Path(root)) or Path(root).is_relative_to(other):raise ValueError('Project has an active chat')
                    return self.reply(200,git_ui.change(root,data['kind'],data['id'],data['action']))
        if path=='/desktop/v1/tokenize' and method=='POST':
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=60*1024*1024:raise ValueError('Invalid tokenize body size')
            return self.reply(200,compute.tokenize(desktop.rt,json.loads(self.rfile.read(size))))
        if path=='/desktop/v1/inference/supervisor':
            from .supervisor import route
            return route(self,method)
        cancel_route=re.fullmatch(r'/desktop/v1/inference/([0-9a-f]{32})/cancel',path)
        if cancel_route and method=='POST':return self.reply(200,desktop.q.cancel_direct(cancel_route[1],self.owner))
        if path=='/desktop/v1/inference' and method=='POST':
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=60*1024*1024: raise ValueError('Invalid inference body size')
            data=json.loads(self.rfile.read(size)); compute.check_inference(data)
            ident=self.headers.get('X-Request-ID') or uuid.uuid4().hex
            stop=desktop.q.start_direct(ident,self.owner)
            try:
                self.connection.settimeout(1800); self.send_response(200); self.send_header('Content-Type','application/x-ndjson; charset=utf-8'); self.send_header('X-Request-ID',ident); self.send_header('Cache-Control','no-store'); self.send_header('Connection','close'); self.end_headers(); self.close_connection=True
                def emit(event):
                    self.wfile.write(json.dumps(event,ensure_ascii=False).encode()+b'\n'); self.wfile.flush()
                emit.stopped=stop.is_set
                try:
                    desktop.q.wait_direct(ident,lambda:emit({'type':'activity','text':'Waiting for GPU queue'}))
                    compute.infer(desktop.rt,data,emit)
                except KeyboardInterrupt:
                    try:emit({'type':'error','error':'Inference cancelled'})
                    except OSError:pass
                except (BrokenPipeError,ConnectionResetError): pass
                except Exception as e:
                    from rkt_agent.turn_core import inference_http_status, inference_retryable
                    try: emit({'type':'error','error':str(e)[:1500],
                               'retryable':inference_retryable(e),'status':inference_http_status(e)})
                    except OSError: pass
            finally:desktop.q.end_direct(ident)
            return
        if path=='/desktop/v1/jobs' and method=='GET':
            args=parse_qs(query)
            return self.reply(200,desktop.q.page(True,self.owner,args.get('limit',['100'])[0],args.get('offset',['0'])[0],args.get('state',[None])[0]))
        owned_route=re.fullmatch(r'/desktop/v1/jobs/([0-9a-f]{32})/(cancel|pause|resume)',path)
        if owned_route and method=='POST':
            ident,action=owned_route.groups();q=desktop.q
            with q.cv:
                direct=q.direct_requests.get(ident)
                if direct is not None:
                    if direct['owner']!=self.owner:raise KeyError('job')
                    scope='inference';op='inference'
                else:
                    job=q.get(ident)
                    if job.get('desktop_owner')!=self.owner:raise KeyError('job')
                    op=job['operation'];scope='chat' if op=='desktop_chat' else 'media' if op in compute.MEDIA else None
                if scope is None:raise PermissionError('Operation not available to desktop clients')
                if self.owner!='local-admin' and not self.server.devices.allowed(self.owner,scope):raise PermissionError('Token scope denied')
                if op=='inference' and action!='cancel':raise ValueError('Inference can only be cancelled')
                if op=='inference':return self.reply(200,q.cancel_direct(ident,self.owner))
                return self.reply(200,q.operator_action(ident,action) if op=='desktop_chat' else compute.public(q,getattr(q,action)(ident)))
        if path.startswith('/desktop/v1/media/'):
            if method=='POST' and path in tuple('/desktop/v1/media/upload/'+a for a in ('begin','chunk','finish','cancel')):
                from . import media_upload
                size=int(self.headers.get('Content-Length','0'))
                if not 0<size<=3*1024*1024:raise ValueError('Invalid upload request size')
                data=json.loads(self.rfile.read(size))
                if not isinstance(data,dict):raise ValueError('Object required')
                if not desktop.rt.settings.get('media_enabled',True):raise ValueError('Media disabled')
                return self.reply(200,media_upload.handle(desktop.rt.workspace,self.owner,desktop.rt.settings,path.rsplit('/',1)[1],data))
            if method=='GET' and path=='/desktop/v1/media/jobs':
                with desktop.q.cv:jobs=[compute.public(desktop.q,j) for j in desktop.q.items.select('owner=? AND operation IN ('+','.join('?' for _ in compute.MEDIA)+')',(self.owner,*sorted(compute.MEDIA)),limit=100)]
                return self.reply(200,{'jobs':jobs})
            if method=='POST' and path in ('/desktop/v1/media/upload','/desktop/v1/media/jobs'):
                size=int(self.headers.get('Content-Length','0'))
                if not 0<size<=(15*1024*1024 if path.endswith('/upload') else 1024*1024): raise ValueError('Invalid media request size')
                data=json.loads(self.rfile.read(size))
                if not isinstance(data,dict): raise ValueError('Object required')
                if path.endswith('/upload') and not desktop.rt.settings.get('media_enabled',True):raise ValueError('Media disabled')
                if path.endswith('/upload'): return self.reply(201,compute.upload(desktop.rt.workspace,self.owner,data))
                return self.reply(202,compute.public(desktop.q,compute.submit(desktop.q,self.owner,data,self.request_key)))
            m=re.fullmatch(r'/desktop/v1/media/jobs/([0-9a-f]{32})(?:/(files/([0-9]+)|cancel|pause|resume))?',path)
            if m:
                j=compute.owned(desktop.q,self.owner,m[1])
                if method=='POST' and m[2] in ('cancel','pause','resume'): return self.reply(200,compute.public(desktop.q,getattr(desktop.q,m[2])(m[1])))
                if method=='GET' and m[2] is None: return self.reply(200,compute.public(desktop.q,j))
                if method=='GET' and m[3] is not None:
                    import shutil
                    paths=compute.files(desktop.q,j); idx=int(m[3]); p=paths[idx] if idx<len(paths) else None
                    if p is None: raise KeyError('file')
                    self.send_response(200); self.send_header('Content-Type','application/octet-stream'); self.send_header('Content-Length',str(p.stat().st_size)); self.send_header('Cache-Control','no-store'); self.end_headers()
                    with p.open('rb') as f: shutil.copyfileobj(f,self.wfile)
                    return
            return self.reply(404,{'error':'Unknown media endpoint'})
        if method=='GET':
            if path=='/desktop/v1/professional/schedules':
                from rkt_agent.pro_tools import schedule_status,schedule_history
                after=max(0,int(parse_qs(query).get('after',['0'])[0]))
                return self.reply(200,{'schedules':schedule_status(self.owner),'history':schedule_history(self.owner,after=after)})
            if path=='/desktop/v1/models':return self.reply(200,ops.model_catalog(desktop.rt,parse_qs(query).get('details',['0'])[0]=='1'))
            if path=='/desktop/v1/metrics/history':return self.reply(200,{'samples':desktop.q.history.read(parse_qs(query).get('limit',['120'])[0])})
            if path=='/desktop/v1/status': return self.reply(200,{k:v for k,v in desktop.q.telemetry.items() if k not in ('agent_root','scripts')}|{'device':self.owner,'jobs':desktop.q.list(include_desktop=True,owner=self.owner),'queue_counts':desktop.q.counts(),'queue':desktop.q.owner_queue(self.owner),'lifecycle':desktop.q.lifecycle()})
            if path=='/desktop/v1/capabilities':return self.reply(200,{'chat_model_selection':True,'chat_media_model_selection':True,'owned_jobs':True,'git_review':True,'durable_submission':True,'event_stream':'ndjson','compact_events':True,'media_chunk_upload':True,'media_upload_mib':min(1024,max(10,int(desktop.rt.settings.get('media_upload_mib',256)))),'device':self.owner,'version':__version__})
            if path=='/desktop/v1/projects':
                # Expose only roots already explicitly allowed for desktop execution.
                roots=desktop.rt.settings.get('allow_project_roots',[]);projects=[]
                for root in roots:
                    try:p=Path(local_path(str(root),roots));projects.append(str(p))
                    except (OSError,ValueError):continue
                return self.reply(200,{'roots':list(dict.fromkeys(projects)),'domain':desktop.rt.settings.get('domain','')})
            if path=='/desktop/v1/chats': return self.reply(200,{'chats':[c for c in desktop.list() if c.get('owner')==self.owner]})
            a=re.fullmatch(r'/desktop/v1/chats/([0-9a-f]{32})/artifacts/([0-9a-f]{32})',path)
            if a:
                with desktop.artifact(a[1],a[2]).open('rb') as source:
                    send_artifact(self,source)
                return
            stream=re.fullmatch(r'/desktop/v1/chats/([0-9a-f]{32})/events',path)
            if stream:
                if parse_qs(query).get('stream',['0'])[0]=='1':return self.stream_events(desktop,stream[1],query)
                # Bounded long poll with cursor. No unbounded buffered events or replay of side effects.
                after=max(0,int(parse_qs(query).get('after',['0'])[0])); deadline=time.monotonic()+min(10,max(0,int(parse_qs(query).get('wait',['10'])[0])))
                while True:
                    if self.owner!='local-admin' and (self.server.devices.authenticate(self.headers.get('Authorization','')[7:])!=self.owner or not self.server.devices.allowed(self.owner,'chat')):return self.reply(403,{'error':'Token revoked or expired'})
                    snap=desktop.snapshot(stream[1],after,compact=parse_qs(query).get('compact')==['1'])
                    if snap['events'] or snap['approval'] or not any(x['state'] in ('running','queued') for x in snap['turns']) or time.monotonic()>=deadline:return self.reply(200,snap)
                    time.sleep(.25)
            m=re.fullmatch(r'/desktop/v1/chats/([0-9a-f]{32})',path)
            if m:
                after=int(parse_qs(query).get('after',['0'])[0])
                if after<0: raise ValueError('Invalid event cursor')
                params=parse_qs(query)
                if 'turn_offset' in params:
                    desktop.meta(m[1])
                    offset=max(0,int(params['turn_offset'][0]))
                    with desktop.q.cv:
                        rows=desktop.q.items.turn_page(m[1],100,offset)
                    return self.reply(200,{'turns':rows,'offset':offset})
                return self.reply(200,desktop.snapshot(m[1],after))
        if method=='POST':
            size=int(self.headers.get('Content-Length','0'))
            if not 0<=size<=(15*1024*1024 if path.endswith('/upload') else 1024*1024): raise ValueError('Body too large')
            data=json.loads(self.rfile.read(size) or b'{}')
            if not isinstance(data,dict): raise ValueError('JSON object required')
            if path=='/desktop/v1/chats': return self.reply(201,desktop.create(data,self.owner,self.request_key))
            if path=='/desktop/v1/models':
                req=desktop.rt.validate({'operation':'model','params':data});req['desktop_owner']=self.owner;return self.reply(202,desktop.q.enqueue(req,self.request_key,self.owner))
            if path=='/desktop/v1/profile': req=desktop.rt.validate({'operation':'profile','params':data});req['desktop_owner']=self.owner;return self.reply(202,desktop.q.enqueue(req,self.request_key,self.owner))
            if path=='/desktop/v1/client/claim': return self.reply(200,{'tool':desktop.claim(self.owner,data.get('chat'))})
            if path=='/desktop/v1/client/result':
                desktop.bridge.complete(self.owner,data.get('id'),data.get('result')); return self.reply(200,{'accepted':True})
            m=re.fullmatch(r'/desktop/v1/chats/([0-9a-f]{32})/upload',path)
            if m: return self.reply(201,desktop.upload(m[1],data))
            m=re.fullmatch(r'/desktop/v1/chats/([0-9a-f]{32})/(turn|stop|approval|steer|settings)',path)
            if m:
                if m[2]=='turn': return self.reply(202,desktop.submit(m[1],data,self.owner,self.request_key))
                if m[2]=='stop': return self.reply(200,desktop.stop(m[1]))
                if m[2]=='steer': return self.reply(202,desktop.steer(m[1],data.get('text'),self.owner))
                if m[2]=='settings': return self.reply(200,desktop.update_chat_settings(m[1],data,self.owner))
                return self.reply(200,desktop.approve(m[1],data.get('id'),data.get('approve')))
        return self.reply(404,{'error':'Unknown desktop endpoint'})
    def stream_events(self,desktop,cid,query):
        cursor=max(0,int(parse_qs(query).get('after',['0'])[0])); deadline=time.monotonic()+25
        # Validate before sending headers; one bounded response, no indefinite buffered stream.
        desktop.meta(cid)
        self.send_response(200);self.send_header('Content-Type','application/x-ndjson; charset=utf-8');self.send_header('Cache-Control','no-store');self.send_header('X-Accel-Buffering','no');self.send_header('Connection','close');self.end_headers();self.close_connection=True
        last=None;beat=0
        try:
            while time.monotonic()<deadline:
                if self.owner!='local-admin' and (self.server.devices.authenticate(self.headers.get('Authorization','')[7:])!=self.owner or not self.server.devices.allowed(self.owner,'chat')):
                    self.wfile.write(b'{"type":"error","error":"Token revoked or expired"}\n');self.wfile.flush();return
                snap=desktop.snapshot(cid,cursor,compact=parse_qs(query).get('compact')==['1']);state=(snap['cursor'],snap['turns'],snap['approval']);now=time.monotonic()
                if state!=last or now-beat>=5:
                    self.wfile.write(json.dumps({'type':'snapshot','snapshot':snap},ensure_ascii=False).encode()+b'\n');self.wfile.flush();cursor=snap['cursor'];last=state;beat=now
                if not any(t['state'] in ('running','queued','stop_requested') for t in snap['turns']) and not snap['events']:return
                time.sleep(.25)
        except (ValueError,FileNotFoundError):
            self.wfile.write(b'{"type":"error","error":"Invalid or missing event history"}\n')
            self.wfile.flush()
        except (BrokenPipeError,ConnectionResetError,TimeoutError):return
    def do_GET(self): self.handle_api('GET')
    def do_POST(self): self.handle_api('POST')

def main():
    c=config(); rt=Runtime(c); token=init_token()
    # Singleton before reading durable queue. Never mark another live worker interrupted.
    with rt.singleton_lease(ROOT/'runtime/controller.lock',1):
        from .settings_ui import apply_pending
        if apply_pending(ROOT):
            c=config();rt.settings=c
        from .metrics import configure
        configure(ROOT/'runtime/generations.sqlite3')
        q=Queue(ROOT/'runtime/jobs',rt)
        from .desktop import Desktop
        q.desktop=Desktop(ROOT/'runtime/chats',q)
        from .tokens import Tokens
        host=c.get('listen_host','127.0.0.1'); address=ipaddress.ip_address(host); tls=c.get('tls',{}); secure=bool(tls.get('cert') and tls.get('key'))
        if not address.is_loopback and (not address.is_private or address.is_unspecified or not secure): raise RuntimeError('Non-loopback listener requires explicit private IP and TLS certificate/key')
        server=Server((host,int(c['port'])),q,token,devices=Tokens(ROOT/'runtime/devices.json',allow_legacy=c.get('allow_legacy_device_tokens',False),session_seconds=int(c.get('session_seconds',43200)),single_factor_device_ids=c.get('single_factor_device_ids',[])))
        q.desktop.restore_after_restart(lambda owner:server.devices.allowed(owner,'chat'))
        server.allow_remote_automation=bool(c.get('allow_remote_automation',False))
        # Operator requests stay on loopback, with the same bearer authentication.
        control=None
        control_port=int(c.get('local_control_port',18764))
        if control_port:
            if not 1<=control_port<=65535 or control_port==int(c['port']):raise ValueError('Invalid local control port')
            control=Server(('127.0.0.1',control_port),q,token);control.control_only=True;control.primary=server
        gateway=None
        if c.get('local_openai_gateway',False):
            path=ROOT/'runtime/inference.token'
            try:
                with path.open('x',encoding='ascii') as f:f.write(secrets.token_urlsafe(48))
            except FileExistsError:pass
            # Separate loopback listener even when the main desktop API binds a private TLS IP.
            port=int(c.get('local_openai_port',18766))
            if not 1<=port<=65535 or port in (int(c['port']),control_port):raise ValueError('Inference listener requires a different valid port')
            gateway=Server(('127.0.0.1',port),q,'');gateway.gateway_only=True;gateway.inference_token=path.read_text(encoding='ascii').strip()
            # Keep the legacy endpoint on loopback-only main listeners.
            if address.is_loopback:server.inference_token=gateway.inference_token
        q.telemetry={'service':{'pid':os.getpid(),'started_at':time.time(),'version':__version__},'sampled_at':time.time()}
        if secure:
            ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.minimum_version=ssl.TLSVersion.TLSv1_2; ctx.load_cert_chain(tls['cert'],tls['key']); server.socket=ctx.wrap_socket(server.socket,server_side=True)
        p=rt.profile()
        if not rt.r.policy(): rt.save_profile(p)
        if c.get('managed_idle_lifecycle',False):
            runtime_config=rt.cfg()
            try:
                with rt.lease(rt.ac.gpu_lock(runtime_config),5,lambda _:None):
                    rt.r.release_all(runtime_config)
            except Exception as e:print('Startup residency release: '+str(e)[:500],flush=True)
        if not c.get('managed_idle_lifecycle',False) and p.get('restore') and (p['profile']!='auto' or p.get('pins')) and not any(j['state']=='queued' for j in q.items.active()):
            q.add({'operation':'profile','params':p})
        backend=rt.cfg().get('backend',{});gpu_workers=backend.get('parallel_sessions',1)
        gpu_workers=gpu_workers if type(gpu_workers) is int and 1<=gpu_workers<=4 else 1
        for index in range(gpu_workers):q.start_worker('gpu',index+1)
        q.start_worker('cpu',1)
        threading.Thread(target=q.monitor,daemon=True,name='service-monitor').start()
        if c.get('professional_scheduler',False):
            from rkt_agent.pro_tools import schedule_tick
            def authorized(owner,root):
                try: local_path(root,rt.roots())
                except (ValueError,OSError):return False
                if owner in ('local','local-admin'):return True
                return server.devices.allowed(owner,'schedules')
            def professional_worker():
                while not q.closed.is_set():
                    try:
                        q.start_direct()
                        try:schedule_tick(authorize=authorized)
                        finally:q.end_direct()
                    except ValueError:
                        if not q.draining:print('Professional scheduler configuration error',flush=True)
                    except Exception as e:print('Professional scheduler: '+str(e)[:500],flush=True)
                    q.closed.wait(10)
            threading.Thread(target=professional_worker,daemon=True).start()
        print(f'RKT AI Server {__version__} listening on {host}:{c["port"]}; domain {c.get("domain","")}',flush=True)
        # Signals request a drain instead of killing a job or losing its queue.
        import signal
        stopping=threading.Event()
        def stop_signal(*_):
            if stopping.is_set():return
            stopping.set()
            def drain_and_stop():
                with q.cv:
                    server.shutting_down=True;q.drain(True)
                    while q.lifecycle()['active_jobs'] or q.direct:q.cv.wait(1)
                server.shutdown()
            threading.Thread(target=drain_and_stop,daemon=True).start()
        for sig in (signal.SIGINT,signal.SIGTERM,getattr(signal,'SIGBREAK',None)):
            if sig is not None:signal.signal(sig,stop_signal)
        if control:threading.Thread(target=control.serve_forever,daemon=True,name='local-control').start()
        if gateway:threading.Thread(target=gateway.serve_forever,daemon=True,name='inference-gateway').start()
        try:server.serve_forever()
        finally:
            if control:control.shutdown();control.server_close()
            if gateway:gateway.shutdown();gateway.server_close()
            q.close();server.server_close()
            from .supervisor import service as supervisor
            try:supervisor.cancel_idle();supervisor.stop_runner()
            except (OSError,subprocess.SubprocessError) as e:print('Supervisor shutdown: '+type(e).__name__,flush=True)
            from rkt_agent.voice_pool import close_all
            close_all()
            if c.get('managed_idle_lifecycle',False):
                runtime_config=rt.cfg()
                try:
                    with rt.lease(rt.ac.gpu_lock(runtime_config),5,lambda _:None):
                        rt.r.release_all(runtime_config)
                except Exception as e:print('Shutdown residency release: '+str(e)[:500],flush=True)
if __name__=='__main__': main()
