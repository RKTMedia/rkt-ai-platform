"""Authenticated inference-only transport. No server tool execution or chat persistence."""
import base64, json, re, tempfile, time, uuid
from pathlib import Path

CONTEXTS=(4096,8192,16384,32768,65536,98304,131072)
MEDIA={'image_create','image_edit','video_create','speech','clone_voice','transcribe','video_trim','video_voiceover'}
REFS={'image_edit':('reference',),'video_create':('reference',),'clone_voice':('reference',),'transcribe':('source',),'video_trim':('source',),'video_voiceover':('source','other')}
ID=re.compile(r'^[0-9a-f]{32}$')

def check_inference(data):
    if not isinstance(data,dict) or set(data)-{'messages','tools','context','images','model','options'}: raise ValueError('Unknown inference parameters')
    if data.get('model') is not None and (not isinstance(data['model'],str) or len(data['model'])>250):raise ValueError('Invalid model')
    validate_options(data.get('options',{}))
    msgs=data.get('messages'); tools=data.get('tools',[]); ctx=data.get('context',32768)
    if not isinstance(msgs,list) or not 1<=len(msgs)<=1000 or not isinstance(tools,list) or len(tools)>64 or ctx not in CONTEXTS: raise ValueError('Invalid inference payload')
    for m in msgs:
        if not isinstance(m,dict) or set(m)-{'role','content','tool_calls','tool_name','tool_call_id','thinking'} or m.get('role') not in ('system','user','assistant','tool') or not isinstance(m.get('content',''),str): raise ValueError('Invalid message; no server file paths/attachments accepted')
    images=data.get('images',[])
    if not isinstance(images,list) or len(images)>4: raise ValueError('At most four images')
    for i in images:
        if not isinstance(i,dict) or set(i)!={'index','extension','data'} or type(i['index']) is not int or not 0<=i['index']<len(msgs) or msgs[i['index']]['role']!='user' or i['extension'] not in ('.png','.jpg','.jpeg','.webp') or not isinstance(i['data'],str): raise ValueError('Invalid image attachment')
    return msgs,tools,ctx,images

def validate_options(opts):
    if not isinstance(opts,dict) or set(opts)-{'temperature','top_p','max_tokens','stop','seed','top_k','frequency_penalty','presence_penalty'}:raise ValueError('Unsupported inference options')
    ranges={'temperature':(0,2),'top_p':(0,1),'frequency_penalty':(-2,2),'presence_penalty':(-2,2)}
    for k,(lo,hi) in ranges.items():
        if k in opts and (type(opts[k]) not in (int,float) or not lo<=opts[k]<=hi):raise ValueError('Invalid '+k)
    for k,lo,hi in [('max_tokens',1,131072),('seed',0,2**32-1),('top_k',1,10000)]:
        if k in opts and (type(opts[k]) is not int or not lo<=opts[k]<=hi):raise ValueError('Invalid '+k)
    if 'stop' in opts:
        stops=[opts['stop']] if isinstance(opts['stop'],str) else opts['stop']
        if not isinstance(stops,list) or len(stops)>16 or not all(isinstance(s,str) and 0<len(s)<=256 for s in stops):raise ValueError('Invalid stop sequences')
    return dict(opts)

def model_config(rt,model=None):
    """Select an advertised model without rewriting operator configuration."""
    import copy
    c=copy.deepcopy(rt.cfg())
    from .operations import retired_model
    if retired_model(c,model or c['backend']['model']):raise ValueError('Model is retired')
    if model is None or model=='' or model==c['backend']['model']:return c
    if not isinstance(model,str) or len(model)>250:raise ValueError('Invalid model')
    from .operations import model_catalog
    row=next((x for x in model_catalog(rt)['models'] if x['id']==model),None)
    if not row or row.get('backend') in ('comfy','supervisor'):raise ValueError('LLM not available on selected server')
    b=c['backend'];b['model']=model
    for k in ('tokenizer_path','tokenizer_model','processor_path','processor_model','tokenizer_processor_path'):
        if k in b:b[k]=''
    # The configured model's vision capability is not inherited by an unrelated model.
    caps=row.get('capabilities')
    if b['kind']=='ollama' and caps is None:
        try:caps=rt.r.llm(c,'/api/show',{'model':model},timeout=5).get('capabilities')
        except Exception:pass
    b['vision']=isinstance(caps,list) and 'vision' in caps or isinstance(caps,dict) and bool(caps.get('vision'))
    return c

def tokenize(rt,data):
    from rkt_agent.turn_core import count_prompt
    msgs,tools,ctx,images=check_inference(data);c=model_config(rt,data.get('model'));cap=int(c['profiles']['professional']['context'])
    if ctx>cap:raise ValueError('Compute context exceeds server cap')
    with tempfile.TemporaryDirectory(prefix='rkt-tokenize-') as tmp:
        for n,i in enumerate(images):
            b=base64.b64decode(i['data'],validate=True)
            if len(b)>10*1024*1024:raise ValueError('Image exceeds 10 MiB')
            p=Path(tmp)/(str(n)+i['extension']);p.write_bytes(b);msgs[i['index']].setdefault('attachments',[]).append(str(p))
        count,method=count_prompt(msgs,tools,c['backend'])
    return {'tokens':count,'method':method,'model':c['backend']['model']}

def infer(rt,data,emit):
    from rkt_agent.backend import Backend
    msgs,tools,ctx,images=check_inference(data)
    c=model_config(rt,data.get('model')); cap=int(c.get('profiles',{}).get('professional',{}).get('context',65536))
    if ctx>cap: raise ValueError(f'Compute context limit is {cap}; lower client profile context')
    c['backend']['request_options']=validate_options(data.get('options',{}))
    # Use one configured runtime context to avoid Ollama reloads between client profiles.
    runtime_ctx=cap if c['backend']['kind']=='ollama' else ctx
    # Only model inference is performed here. Tools are descriptions passed to the model.
    with tempfile.TemporaryDirectory(prefix='rkt-infer-') as tmp:
        messages=[dict(m) for m in msgs]
        for n,i in enumerate(images):
            b=base64.b64decode(i['data'],validate=True)
            if not 0<len(b)<=10*1024*1024: raise ValueError('Invalid image size')
            p=Path(tmp)/(str(n)+i['extension']); p.write_bytes(b); messages[i['index']].setdefault('attachments',[]).append(str(p))
        queued=time.monotonic();stopped=getattr(emit,'stopped',lambda:False)
        if stopped():raise KeyboardInterrupt('Inference cancelled')
        lane=c['backend'].get('resource_lane','gpu');slots=c['backend'].get('parallel_sessions',1)
        if lane not in ('cpu','gpu') or type(slots) is not int or not 1<=slots<=4:raise ValueError('Invalid inference resource configuration')
        emit({'type':'activity','text':f'Waiting for {lane.upper()} inference slot'})
        from . import metrics
        correlation=uuid.uuid4().hex
        session_started=time.perf_counter();queue_seconds=None;active_sessions=metrics.begin();resource_start=metrics.resource_snapshot()
        try:
            from rkt_agent.locking import shared_lease
            lock=rt.ac.gpu_lock(c) if lane=='gpu' else Path(c.get('paths',{}).get('cpu_inference_lock') or rt.agent/'runtime/cpu-inference.lock')
            with shared_lease(lock,slots=slots,timeout=c['limits']['gpu_wait'],notify=lambda text:emit({'type':'activity','text':text})):
                if stopped():raise KeyboardInterrupt('Inference cancelled')
                queue_seconds=time.monotonic()-queued
                preparing=time.monotonic()
                rt.r.prepare_llm(c)
                prepare_seconds=time.monotonic()-preparing
                emit({'type':'activity','text':'LLM inference started'})
                backend=Backend(c['backend']);backend.stopped=stopped
                msg,usage=backend.chat(messages,tools,runtime_ctx,lambda s:emit({'type':'text','text':s}))
                usage=dict(usage or {},correlation=correlation,prepare_seconds=round(prepare_seconds,3),model=c['backend']['model'],queue_seconds=round(queue_seconds,3),
                           active_sessions=active_sessions,resource_start=resource_start,
                           resource_end=metrics.resource_snapshot(),outcome='success')
                metrics.record(usage)
        except BaseException as error:
            if queue_seconds is None:queue_seconds=time.monotonic()-queued
            metrics.record({'correlation':correlation,'model':c['backend']['model'],'queue_seconds':round(queue_seconds,3),
                            'wall_seconds':round(time.perf_counter()-session_started,3),
                            'active_sessions':active_sessions,'resource_start':resource_start,
                            'resource_end':metrics.resource_snapshot(),
                            'outcome':'cancelled' if isinstance(error,KeyboardInterrupt) else 'error',
                            'error_type':type(error).__name__})
            raise
        finally:metrics.end()
        emit({'type':'result','message':msg,'usage':usage,'context':ctx,'runtime_context':runtime_ctx})

def upload(root,owner,data):
    from .media_upload import valid_name
    name=valid_name(data.get('name')); raw=data.get('data','')
    b=base64.b64decode(raw,validate=True)
    if not 0<len(b)<=10*1024*1024: raise ValueError('Attachment size 1–10 MiB')
    ident=__import__('uuid').uuid4().hex; p=root/'desktop-media-input'/owner/ident; p.mkdir(parents=True,exist_ok=False); (p/name).write_bytes(b); return {'id':ident,'name':name}

def submit(q,owner,data,key=None):
    op=data.get('operation'); mode=data.get('mode'); p=dict(data.get('params',{}))
    if op not in MEDIA or mode not in ('quality','fast'): raise ValueError('Only media operations available')
    for field in REFS.get(op,()):
        if field not in p and op=='video_create': continue
        ident=p.get(field)
        if not isinstance(ident,str) or not ID.fullmatch(ident): raise ValueError('Use uploaded attachment ID, not server path')
        files=list((q.rt.workspace/'desktop-media-input'/owner/ident).glob('*'))
        if len(files)!=1 or not files[0].is_file(): raise ValueError('Unknown upload')
        p[field]=str(files[0].resolve())
    req=q.rt.validate({'operation':op,'mode':mode,'params':p}); req['desktop_owner']=owner
    req['priority']=data.get('priority',0);return q.enqueue(req,key,owner)

def owned(q,owner,ident):
    j=q.get(ident)
    if j.get('desktop_owner')!=owner or j.get('operation') not in MEDIA: raise KeyError('job')
    return j

def files(q,j):
    root=(q.rt.workspace/j['id']).resolve(); out=[]
    values=j.get('result',{}).get('files',[])
    if not values and j['state'] in ('failed','interrupted','cancelled'):
        try:values=json.loads((root/'partial.json').read_text(encoding='utf-8')).get('files',[])
        except (OSError,ValueError):pass
    for p in values:
        p=Path(p).resolve()
        if p.is_relative_to(root) and p.is_file(): out.append(p)
    return out

def public(q,j):
    return {k:j[k] for k in ('id','operation','state','created','started','finished','priority','progress','error') if k in j}|{'text':str(j.get('result',{}).get('text',''))[:12000],'voice_metrics':j.get('result',{}).get('voice_metrics',{}),'files':[{'index':i,'name':p.name,'size':p.stat().st_size} for i,p in enumerate(files(q,j))]}
