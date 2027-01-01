"""Per-user Expert connector; dispatches on the desktop UI thread using the existing controller."""
import hashlib, json, os, re, threading, time, urllib.parse, urllib.request
from pathlib import Path
from rkt_client import settings,__version__
from rkt_client.store import DEFAULT_CONTEXT
from rkt_client.compute import provider
from rkt_client.portable import clean

ROOT=settings.ROOT/'expert'
def bridge_config():
    base=os.environ.get('RKT_EXPERT_API_BASE_URL','').strip().rstrip('/')
    node=os.environ.get('RKT_EXPERT_NODE_ID','').strip()
    try:
        parsed=urllib.parse.urlsplit(base)
    except ValueError:
        return None
    if (parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in ('','/') or parsed.query or parsed.fragment
            or not re.fullmatch(r'[A-Za-z0-9._-]{1,64}',node)):
        return None
    return base,node

def results(space,cid,events):
    from .artifacts import existing_artifact
    for m in events:
        if m.get('kind')!='artifact' or not m.get('path'):continue
        try:
            path=Path(m['path'])
            path=existing_artifact(space,cid,path.parent.name,path)
            stat=path.stat()
            digest=hashlib.sha256(f'{cid}:{path.name}:{stat.st_size}:{stat.st_mtime_ns}'.encode()).hexdigest()
            if 0<stat.st_size<=256*1024**2:
                yield dict(id=digest,size=stat.st_size,name=clean(path.name,150)),path
        except (OSError,ValueError,TypeError):continue

def upload_result(store,request,opener,key,node,base_url):
    cid=request['chat']
    chat=store.chat(cid)
    events=[e for _,e in store.event_page(cid,limit=500)]
    meta,path=next((m,p) for m,p in results(chat['space'],cid,events) if m['id']==request['artifact'])
    with path.open('rb') as src:
        for offset in range(0,meta['size'],524288):
            chunk=src.read(524288)
            url=f'{base_url}/api/expert-client/{node}/artifact/{cid}/{meta["id"]}/{offset}/'
            req=urllib.request.Request(url,chunk,{'Authorization':'Bearer '+key,'Content-Type':'application/octet-stream'})
            with opener.open(req,timeout=20) as res:
                if not json.load(res).get('ok'):raise ValueError()
    return cid

def progress(events):
    phases=[]
    step=0
    for m in events:
        k=m.get('kind')
        text=str(m.get('text',''))
        if k=='user':
            phases=[];step=0
        if k=='activity':
            match=re.match(r'Step (\d+)',text)
            if match:step=int(match[1])
            for prefix,label in [('Waiting for GPU','Ожидание GPU'),('LLM inference started','Модель формирует ответ'),('Server media job','Задание передано на генерацию'),('queued','В очереди генерации'),('running ComfyUI','Генерация в ComfyUI'),('Inference transport interrupted','Повторное подключение к модели'),('Interrupted:','Обработка прервана')]:
                if text.startswith(prefix):phases.append(label);break
        elif k=='artifact':phases.append('Файл сохранён')
        elif k=='tool_start':phases.append('Запуск инструмента')
        elif k=='tool_result':phases.append('Действие выполнено' if m.get('ok') else 'Ошибка действия')
        elif k=='answer':phases.append('Ответ получен')
    return step,phases[-6:]

def snapshot(store,active,runs,drafts=None):
    result=[]
    spaces={x['id']:x for x in store.spaces()}
    available=active
    for x in store.chat_summaries():
        if x['space'] not in spaces:continue
        cid=x['id']
        if not re.fullmatch('[a-f0-9]{32}',cid):continue
        events=[m for _,m in store.event_page(cid,limit=500)]
        actions=[clean(m.get('name') or 'Инструмент',60) for m in events if m.get('kind')=='tool_result'][-15:]
        files=[clean(Path(str(f)).name,80) for m in events if m.get('kind')=='user' for f in (m.get('attachments') or []) if isinstance(f,str)][-16:]
        changes=[n for n in actions if re.search('write|edit|apply|patch|create|move',n,re.I)]
        terminal=[n for n in actions if re.search('shell|execute|command|powershell|script|terminal',n,re.I)]
        ev=[dict(kind=m['kind'],text=clean(m['text'],8000),seq=i) for i,m in enumerate(events)
            if m.get('kind') in ('user','answer') and isinstance(m.get('text'),str) and not re.search(r'(?i)glpat-|BEGIN .*KEY|://[^ /]+:[^ /]+@|[a-z0-9_]{40,}',m['text'])][-60:]
        draft=(drafts or {}).get(cid,'') if runs.active(cid) else ''
        if draft and not re.search(r'(?i)glpat-|BEGIN .*KEY|://[^ /]+:[^ /]+@|[a-z0-9_]{40,}',draft):
            ev.append(dict(kind='answer',text=clean(draft,8000)))
        while len(ev)>2 and sum(len(msg['text']) for msg in ev)>42000:ev.pop(0)
        space=spaces[x['space']]
        info=x.get('context_status') or {}
        trace=[dict(seq=i,name=clean(m.get('name') or 'Инструмент',60),ok=m.get('ok') is True)
               for i,m in enumerate(events) if m.get('kind')=='tool_result' and (not ev or i>=ev[0].get('seq',0))][-80:]
        step,phases=progress(events)
        result.append(dict(phases=phases,artifacts=[meta for meta,_ in results(x['space'],cid,events)][-64:],
            media_id=(x.get('media_model') or {}).get('id',''),context=x.get('context'),trace=trace,space_id=x['space'],media=bool(x.get('media_model')),space=clean(space['title'],60),actions=actions,files=files,changes=changes,terminal=terminal,model=clean(x.get('model') or '',70),
            supervisor=bool(x.get('supervisor_enabled')),mode=x['mode'],access=x.get('permissions'),
            limit=info.get('limit') or x.get('context'),used=info.get('estimated_prompt_tokens'),id=cid,title=clean(x['title'],100),compute=x.get('compute') or '',status=x['status'],events=ev,
            running=runs.active(cid), steps=step or (x.get('task_progress') or {}).get('steps',0),
            writable=x.get('compute') in available and x['mode'] in ('professional','assistant')
                     and x['execution']=='client' and not x.get('pending') and not x.get('remote_id')))

    return dict(chats=result,profiles=sorted(active),labels={k:clean(v.get("label") or k,60) for k,v in active.items()},version=__version__,protocol=2,
                directory={k:clean(v['title'],64) for k,v in spaces.items()},
                spaces={k:clean(v['title'],64) for k,v in spaces.items() if not v.get('assistant_only') and Path(v['root']).is_dir()})

def models(backend,media=None):
    data=backend.api.call('/desktop/v1/models') if hasattr(backend,'api') else backend.status()
    if media is not None:
        for row in data.get('models',[])+data.get('media_pipelines',[]):
            if isinstance(row,dict) and row.get('backend')=='comfy' and row.get('kind') in ('image','video') and isinstance(row.get('id'),str):
                media[row['id']]=row['kind']
    return sorted({x['id'] for x in data.get('models',[]) if isinstance(x,dict)
                   and isinstance(x.get('id'),str) and 0<len(x['id'])<=150 and x.get('backend') not in ('comfy','supervisor')})

def apply_job(w,r):
    from .compute import chat_contexts
    store=w.store
    p=w.profiles[r['compute']]
    model=r.get('model','default')
    if model!='default' and model not in getattr(w,'expert_models',{}).get(r['compute'],[]):raise ValueError()
    action=r.get('action','send')
    text=r.get('prompt','').strip()
    if action not in ('send','stop','resume','steer','queue') or len(text)>4000:
        raise ValueError()
    if action in ('send','steer','queue') and not text:raise ValueError()
    medium=r.get('media','')
    kind=getattr(w,'expert_media',{}).get(p['id'],{}).get(medium)
    if medium and medium!='none' and (not kind or kind=='image' and r.get('purpose')!='personal_research'):raise ValueError()
    if r.get('context') and int(r['context']) not in chat_contexts(p):raise ValueError()
    if r['chat']=='new':
        if action!='send':raise ValueError()
        mode=r.get('mode','assistant')
        access=r.get('access','readonly')
        if mode not in ('professional','assistant') or access not in ('readonly','workspace','full'):raise ValueError()
        sp=store.space(r['space']) if mode=='professional' else store.assistant_space(p)
        if mode=='professional' and sp.get('assistant_only'):raise ValueError()
        ctx=int(r.get('context') or min(DEFAULT_CONTEXT,max(chat_contexts(p))))
        chat=store.create_chat(sp['id'],clean(text,60),mode,access,ctx,compute=p['id'])
        if sp.get('independent'):
            chat['independent']=True
            store.save_chat(chat)
        if model!='default':
            chat['model']=model
            store.save_chat(chat)
        if mode=='professional':
            chat['supervisor_enabled']=r.get('supervisor','on')=='on'
            store.save_chat(chat)
    else:
        chat=store.chat(r['chat'])
    cid=chat['id']
    if (chat.get('remote_id') or chat['compute']!=p['id'] or chat['execution']!='client'
        or chat['mode'] not in ('assistant','professional')):raise ValueError()
    if w.runs.active(cid):
        if action=='stop':w.runs.stop(cid)
        elif action=='steer':store.queue_direction(cid,text)
        elif action=='queue':
            w.ux.enqueue(cid,text,[]);w._session_queue.add(cid)
        else:raise ValueError()
    elif action in ('send','resume') and not chat.get('pending') and cid not in w._stopping:
        if action=='resume' and chat['status'] not in ('paused','interrupted','failed'):raise ValueError()
        if chat.get('pending_submission') or chat.get('submission_attention'):raise ValueError()
        if medium=='none':chat.pop('media_model',None)
        elif medium:
            chat['media_model']=dict(id=medium,kind=kind)
            if kind=='image':chat['personal']=True
        if r.get('context'):chat['context']=int(r['context'])
        if r.get('review') in ('on','off'):chat['supervisor_enabled']=r['review']=='on'
        if medium or r.get('context') or r.get('review'):store.save_chat(chat)
        if model!='default' and chat.get('model')!=model:
            chat['model']=model
            store.save_chat(chat)
        w.launch(cid,text,[],resume=action=='resume')
    else:raise ValueError()
    w.refresh()
    return cid

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):return None

def start_bridge(w):
    config=bridge_config()
    if not config or not (ROOT/'client.dpapi').is_file():return
    base_url,node=config
    def worker():
        import msvcrt
        with open(ROOT/'pull.lock','a+b') as lock:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
            key=settings.crypt((ROOT/'client.dpapi').read_bytes(),False).decode()
            opener=urllib.request.build_opener(NoRedirect)
            catalog={};updated={};media={}
            ack={};focus=None
            while not w._closing:
                try:
                    active={k:p for k,p in w.profiles.copy().items()
                            if (w.sessions.get(k) if p.get('mfa') else w.token(p))}
                    d=snapshot(w.store,active,w.runs,w.drafts.copy())
                    selected=w.cid
                    if any(c['id']==selected for c in d['chats']):d['selected']=selected
                    d.update(ack)
                    d['metrics']={}
                    for name in active:
                        try:
                            p=active[name]
                            backend=provider(p,w.sessions.get(name) if p.get('mfa') else w.token(p))
                            if time.monotonic()-updated.get(name,-1000)>60:
                                rows={}
                                catalog[name]=models(backend,rows)
                                media[name]=rows
                                updated[name]=time.monotonic()
                            st=backend.status()
                            ram=st['ram'];gpu=next(iter(st.get('gpu') or []),{})
                            q=st['queue_counts']
                            d['metrics'][name]=dict(cpu=st['cpu'].get('percent'),cores=st['cpu'].get('logical'),
                                ram=ram['used_mib'],total=ram['total_mib'],gpu=gpu.get('utilization'),gpu_name=gpu.get('name'),
                                vram=gpu.get('used_mib'),memory=gpu.get('total_mib'),queued=q.get('queued'),running=q.get('running'))
                        except Exception:continue
                    from .compute import chat_contexts
                    d['contexts']={name:list(chat_contexts(p)) for name,p in active.items()}
                    d['media']=w.expert_media={name:media.get(name,{}) for name in active}
                    d['models']=w.expert_models={name:catalog.get(name,[]) for name in active}
                    # Keep the entire directory when some transcripts need lazy loading.
                    size=len(json.dumps(d,ensure_ascii=False).encode())
                    if size>850000:
                        for item in reversed(d['chats']):
                            if item['id']==focus:continue
                            old=len(json.dumps(item,ensure_ascii=False).encode())
                            for k in ('events','trace','terminal','changes','actions','files'):item[k]=[]
                            item['deferred']=True
                            size+=len(json.dumps(item,ensure_ascii=False).encode())-old
                            if size<=850000:break
                    req=urllib.request.Request(base_url+'/api/expert-client/'+node+'/',
                        json.dumps(d,ensure_ascii=False).encode(),{'Authorization':'Bearer '+key,'Content-Type':'application/json'})
                    with opener.open(req,timeout=12) as res:reply=json.load(res)
                    focus=reply.get('focus',focus)
                    ack={}
                    if reply.get('job'):
                        event=threading.Event()
                        ack=dict(ack=reply['job'],result='error')
                        if reply['request'].get('action')=='artifact':
                            ack['cid']=upload_result(w.store,reply['request'],opener,key,node,base_url)
                            ack['result']='done'
                            continue
                        def handle(_,ack=ack,event=event,request=reply['request']):
                            if event.is_set():return
                            try:
                                ack['cid']=apply_job(w,request)
                                ack['result']='done'
                            except Exception as exc:
                                ack['error']=type(exc).__name__
                            finally:event.set()
                        w.q.put((w.generation,handle,None,None))
                        if not event.wait(20):event.set()
                    status='ok'
                except Exception as exc:status=type(exc).__name__+' '+str(getattr(exc,'code',''))
                (ROOT/'status.txt').write_text(str(int(time.time()))+' '+status)
                time.sleep(3)
    threading.Thread(target=worker,daemon=True,name='ExpertBridge').start()
