"""Desktop chat transport for the existing RKT Agent engine; no second agent loop."""
import base64, copy, json, os, re, secrets, shutil, threading, time, uuid
from .bridge import Bridge, LOCAL_TOOLS
from pathlib import Path
from .service import atomic, read, local_path
from .compute import CONTEXTS

ID = re.compile(r'[0-9a-f]{32}')
MODES = ('assistant', 'professional', 'quality', 'fast')
ACTIVE = ('queued', 'running','stop_requested','paused')
MEDIA_SUFFIXES={'.png','.jpg','.jpeg','.webp','.mp4','.webm','.mov','.mkv'}
MEDIA_REFERENCE=re.compile(r'предыдущ|последн|перв(?:ое|ый|ая|ую)?|втор(?:ое|ой|ая|ую)?|трет(?:ье|ий|ья|ью)?|референс|previous|latest|last|first|second|third|reference|that one|this one',re.I)
MEDIA_EDIT=re.compile(r'измен|сделай|поменя|поправ|редакт|корректир|упрост|компакт|светле|темнее|фон|change|make|edit|adjust|modify|lighter|darker|background',re.I)
MEDIA_NEW=re.compile(r'сгенер|создай|нарис|нов(?:ое|ый|ая|ую)|generate|create|draw|new\b',re.I)
MEDIA_NOUN=re.compile(r'изображ|картин|фото|видео|image|picture|video',re.I)
MEDIA_VARIANT=re.compile(r'вариант|верси|output|result',re.I)


def previous_media_reference(task,session,project,selected_kind=None):
    text=str(task or '');explicit=bool(MEDIA_REFERENCE.search(text))
    contextual=(selected_kind in ('image','video') or MEDIA_NOUN.search(text)) and bool(MEDIA_EDIT.search(text))
    if not explicit and (not contextual or MEDIA_NEW.search(text)):return None
    messages=session.get('messages',[]) if isinstance(session,dict) else []
    attachments=[]
    for message in messages if isinstance(messages,list) else []:
        if isinstance(message,dict) and message.get('role')=='user':attachments.extend(message.get('attachments',[]) if isinstance(message.get('attachments'),list) else [])
    artifacts=session.get('media_artifacts',[]) if isinstance(session,dict) else []
    outputs=artifacts if isinstance(artifacts,list) else []
    candidates=outputs if MEDIA_VARIANT.search(text) and outputs else attachments+outputs
    root=Path(project).resolve();found=[];seen=set()
    for value in candidates:
        if not isinstance(value,str):continue
        try:path=Path(value).resolve(strict=True)
        except OSError:continue
        if not path.is_file() or not path.is_relative_to(root) or path.suffix.lower() not in MEDIA_SUFFIXES or str(path) in seen:continue
        if selected_kind=='image' and path.suffix.lower() not in ('.png','.jpg','.jpeg','.webp') or selected_kind=='video' and path.suffix.lower() not in ('.mp4','.webm','.mov','.mkv'):continue
        seen.add(str(path));found.append(path)
    if not found:return None
    ordinal=next((index for pattern,index in ((r'\bfirst\b|перв',0),(r'\bsecond\b|втор',1),(r'\bthird\b|трет',2)) if re.search(pattern,text,re.I)),None)
    return found[ordinal] if ordinal is not None and ordinal<len(found) else found[-1]


def recoverable_inference(session, job, hint):
    task = session.data.get('task_state') or {}
    return (session.data.get('desktop_turn') == job['id']
            and session.data.get('resume_hint') == hint
            and session.data.get('status') == ('running' if hint == 'checkpoint' else 'paused' if hint in ('operator_pause','permission_wait') else 'interrupted')
            and bool(session.data.get('messages'))
            and not session.data.get('pending')
            and not task.get('uncertain'))


def display(text, limit=12000):
    """Best-effort redaction, not a substitute for keeping secrets out of commands."""
    text = str(text)
    text = re.sub(r'(?i)\bBearer\s+[^\s"\']+', 'Bearer [REDACTED]', text)
    text = re.sub(r'''(?im)(\b(?:password|passwd|secret|api[_-]?key|token|credential)\b[\s"']*[:=]\s*)(?:"[^"\n]*"|'[^'\n]*'|[^\s,;]+)''', r'\1[REDACTED]', text)
    return text[:limit]


def tool_detail(name, args):
    if name == 'run_powershell': return display(args.get('command', ''), 6000)
    if name in ('write_file', 'replace_text'): return display(args.get('path', ''))
    if name in ('read_file', 'list_dir', 'search_files', 'search_kb', 'git_diff'): return display(json.dumps({k:v for k,v in args.items() if k in ('path','query','subdir','offset')},ensure_ascii=False), 2000)
    if name in ('generate_image','edit_image','generate_video','synthesize_speech','clone_voice','transcribe','edit_video'): return display(json.dumps({k:v for k,v in args.items() if k not in ('text',)},ensure_ascii=False), 3000)
    return ''

class Desktop:
    def __init__(self, root, queue):
        self.root=Path(root); self.q=queue; self.rt=queue.rt
        self.root.mkdir(parents=True,exist_ok=True)
        self.lock=threading.RLock(); self.cv=threading.Condition(self.lock)
        self.approvals={}; self.stops=set(); self.bridge=Bridge()
        self.resume_owner_allowed=None
        self.approval_root=self.root/'approvals'
        self.approval_root.mkdir(exist_ok=True)
        for path in self.approval_root.glob('*.json'):
            record=read(path)
            if record.get('state')=='waiting' and record.get('identity'):
                self.approvals[record['id']]=record
            elif record.get('state')=='waiting':
                record.update(state='interrupted',ended=time.time());atomic(path,record)
    def meta(self, cid):
        if not isinstance(cid,str) or not ID.fullmatch(cid): raise KeyError('chat')
        path=self.root/(cid+'.json')
        if not path.is_file(): raise KeyError('chat')
        return read(path)
    def restore_after_restart(self, owner_allowed):
        from rkt_agent.session import Session
        self.resume_owner_allowed=owner_allowed
        with self.q.cv:
            for job in self.q.items.latest_chats():
                if job['state']=='paused' and job.get('result',{}).get('resume_hint')=='permission_wait':
                    if self.approvals_decided(job['id']) and owner_allowed(job.get('desktop_owner')):self.q.resume(job['id'])
                    continue
                if job['state'] != 'interrupted' or not job.get('restart_pending'):
                    continue
                job.pop('restart_pending',None)
                try:
                    meta = self.meta(job['params']['chat'])
                    if (meta.get('location') == 'server' and meta.get('owner') == job.get('desktop_owner')
                            and owner_allowed(meta['owner'])):
                        session = Session(name=meta['session'],project=meta['project'],mode=job['mode'])
                        hint=session.data.get('resume_hint')
                        if hint in ('checkpoint','transport','maintenance') and recoverable_inference(session,job,hint):
                            job.update(state='queued',auto_resume=hint,started=None)
                            job.pop('error',None)
                        elif hint in ('operator_pause','permission_wait') and recoverable_inference(session,job,hint):
                            job.update(state='paused',result={'resume_hint':hint})
                            job.pop('error',None)
                except (OSError,ValueError,TypeError,KeyError):
                    pass  # Keep the existing interrupted state when a checkpoint cannot be verified.
                self.q.save(job)
                if job['state']=='paused' and job.get('result',{}).get('resume_hint')=='permission_wait' and self.approvals_decided(job['id']):
                    self.q.resume(job['id'])
            self.q.cv.notify_all()
    def selected_media_model(self,value):
        if value is None:return None
        if isinstance(value,dict):value=value.get('id')
        if not isinstance(value,str) or not value or len(value)>250:raise ValueError('Invalid media model')
        from .operations import model_catalog
        catalog=model_catalog(self.rt);rows=catalog.get('models',[])+catalog.get('media_pipelines',[])
        row=next((item for item in rows if isinstance(item,dict) and item.get('id')==value),None)
        if not row or row.get('backend')!='comfy' or row.get('kind') not in ('image','video'):
            raise ValueError('Media model is not available on this compute')
        return {'id':value,'kind':row['kind']}
    def create(self,p,owner="local-admin",key=None):
        from .operations import fingerprint
        if key is not None and (not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9._:-]{1,128}',key)):raise ValueError('Invalid Idempotency-Key')
        digest=fingerprint(p)
        with self.lock:
            if key:
                for path in self.root.glob('*.json'):
                    if not ID.fullmatch(path.stem):continue
                    old=read(path)
                    if old.get('owner')==owner and old.get('create_key')==key:
                        if old.get('create_digest')!=digest:raise ValueError('Idempotency-Key reused with different request')
                        return old
            return self._create(p,owner,key,digest)
    def _create(self,p,owner,key,digest):
        from rkt_agent.turn_core import validated_limits, VERIFICATION_MODES
        supervisor_enabled=p.get('supervisor_enabled',True)
        verification=p.get('supervisor_verification','balanced')
        if type(supervisor_enabled) is not bool or verification not in VERIFICATION_MODES:
            raise ValueError('Invalid Supervisor options')
        mode=p.get('mode','professional'); permissions=p.get('permissions','workspace')
        if mode in ('quality','fast') and not self.rt.settings.get('media_enabled',True): raise ValueError('Media disabled on this server')
        if mode not in MODES or permissions not in ('readonly','workspace','confirm','full'): raise ValueError('Invalid desktop mode or permission')
        if type(p.get('personal',False)) is not bool: raise ValueError('personal must be boolean')
        if mode in ('quality','fast') and p.get('personal') is not True: raise ValueError('Media profiles require an explicit permitted personal/research purpose')
        if mode=='assistant': permissions='readonly'
        location=p.get('location','server')
        if location not in ('server','client') or (location=='client' and mode!='professional'): raise ValueError('Local execution is only available for Professional')
        cid=uuid.uuid4().hex; project=p.get('project') if location=='server' and mode!='assistant' else None
        if location=='client' and (not isinstance(p.get('local_project'),str) or not p['local_project'].strip()): raise ValueError('Local workspace label required')
        if project: project=local_path(project,self.rt.settings.get('allow_project_roots',[]))
        else:
            folder=self.rt.workspace/('chat-'+cid); folder.mkdir(exist_ok=True); project=str(folder.resolve())
        title=p.get('title','Новый чат')
        if not isinstance(title,str): raise ValueError('Invalid title')
        default_context=65536 if mode=='professional' else 32768
        if hasattr(self.rt,'cfg'):default_context=min(default_context,int(self.rt.cfg()['profiles']['professional']['context']))
        c={'id':cid,'session':'desktop-'+cid,'title':title.strip()[:100] or 'Новый чат','project':project,'mode':mode,'permissions':permissions,'personal':p.get('personal',False),'created':time.time(),'location':location,'owner':owner,'local_project':str(p.get('local_project',''))[:1024], 'context':p.get('context',default_context)}
        media_model=self.selected_media_model(p.get('media_model'))
        if media_model:
            if media_model['kind']=='image' and c['personal'] is not True:raise ValueError('Image model requires explicit personal/research purpose')
            c['media_model']=media_model
        c.update(supervisor_enabled=supervisor_enabled, supervisor_verification=verification)
        c['limits']=validated_limits(p.get('limits',{}),self.rt.cfg()['limits'] if hasattr(self.rt,'cfg') else None)
        if c['context'] not in CONTEXTS or c['context']==4096: raise ValueError('Invalid context')
        if hasattr(self.rt,'cfg') and c['context']>int(self.rt.cfg()['profiles']['professional']['context']):raise ValueError('Requested context exceeds server limit')
        if key:c.update(create_key=key,create_digest=digest)
        with self.lock: atomic(self.root/(cid+'.json'),c)
        return c
    def list(self):
        with self.lock: chats=[read(p) for p in self.root.glob('*.json') if ID.fullmatch(p.stem)]
        with self.q.cv:
            last={}
            for j in self.q.items.latest_chats():
                if j['operation']=='desktop_chat':
                    cid=j['params']['chat']; old=last.get(cid)
                    if old is None or old['created']<j['created']: last[cid]=j
            return [c|{'state':last[c['id']]['state'] if c['id'] in last else 'idle','updated':last[c['id']]['created'] if c['id'] in last else c['created']} for c in sorted(chats,key=lambda c:last.get(c['id'],{}).get('created',c['created']),reverse=True)]
    def submit(self,cid,p,owner="local-admin",key=None):
        from rkt_agent.turn_core import VERIFICATION_MODES
        c=self.meta(cid); task=p.get('task',''); resume=p.get('resume',False)
        supervisor_enabled=p.get('supervisor_enabled',c.get('supervisor_enabled',True))
        verification=p.get('supervisor_verification',c.get('supervisor_verification','balanced'))
        if c.get('owner')!=owner: raise PermissionError('Local chat belongs to another device')
        if type(resume) is not bool or not isinstance(task,str) or len(task)>64000 or (not resume and not task.strip()) or (resume and task.strip()): raise ValueError('Enter a task or resume an interrupted task')
        if type(supervisor_enabled) is not bool or verification not in VERIFICATION_MODES: raise ValueError('Invalid Supervisor options')
        media_model=self.selected_media_model(p.get('media_model',c.get('media_model')))
        personal=p.get('personal',c.get('personal',False))
        if type(personal) is not bool:raise ValueError('personal must be boolean')
        if media_model and media_model['kind']=='image' and personal is not True:raise ValueError('Image model requires explicit personal/research purpose')
        attachments=p.get('attachments',[])
        if not isinstance(attachments,list) or (resume and attachments): raise ValueError('Invalid attachments; none for resume')
        paths=[local_path(a,[Path(c['project']),self.rt.workspace/('upload-'+cid)],True) for a in attachments]
        if sum(Path(a).stat().st_size for a in paths)>50*1024*1024 or any(Path(a).suffix.lower() in ('.png','.jpg','.jpeg','.webp') and Path(a).stat().st_size>10*1024*1024 for a in paths): raise ValueError('Attachments too large (50 MiB total, 10 MiB per image)')
        history=p.get('history',[]);history_attachments=p.get('history_attachments',[])
        if (not isinstance(history,list) or len(history)>80 or
                any(not isinstance(item,dict) or set(item)!={'role','content'} or item.get('role') not in ('user','assistant') or not isinstance(item.get('content'),str) or len(item['content'])>120000 for item in history)):
            raise ValueError('Invalid conversation history seed')
        if sum(len(item['content']) for item in history)>180000:raise ValueError('Conversation history seed is too large')
        if not isinstance(history_attachments,list):raise ValueError('Invalid history attachments')
        history_paths=[local_path(a,[self.rt.workspace/('upload-'+cid)],True) for a in history_attachments]
        if sum(Path(a).stat().st_size for a in history_paths)>50*1024*1024:raise ValueError('History attachments exceed 50 MiB')
        # The single worker serializes all turns, and each chat has at most one outstanding turn.
        with self.q.cv:
            req={'operation':'desktop_chat','mode':'professional' if c['mode']=='assistant' else c['mode'],'params':{'chat':cid,'task':task.strip(),'resume':resume,'attachments':paths,'history':history,'history_attachments':history_paths},'desktop_owner':owner}
            if media_model:req['params'].update(media_model=media_model['id'],media_model_kind=media_model['kind'],personal=personal)
            if p.get('model'):
                if not isinstance(p['model'],str) or len(p['model'])>250:raise ValueError('Invalid model')
                req['params']['model']=p['model']
            if key and self.q.items.request(owner,key):return self.q.enqueue(req,key,owner)
            previous=[j for j in self.q.items.for_chat(cid)]
            if any(j['state'] in ACTIVE for j in previous): raise ValueError('This chat already has an active turn')
            if resume and (not previous or max(previous,key=lambda j:j['created'])['state'] not in ('paused','interrupted','failed')): raise ValueError('No interrupted turn to resume')
            c.update(supervisor_enabled=supervisor_enabled,supervisor_verification=verification,personal=personal)
            if media_model:c['media_model']=media_model
            else:c.pop('media_model',None)
            with self.lock:atomic(self.root/(cid+'.json'),c)
            return self.q.enqueue(req,key,owner)
    def update_chat_settings(self,cid,p,owner="local-admin"):
        from rkt_agent.turn_core import VERIFICATION_MODES
        c=self.meta(cid)
        if c.get('owner')!=owner:raise PermissionError('Local chat belongs to another device')
        allowed={'supervisor_enabled','supervisor_verification','permissions','context','limits'}
        if not isinstance(p,dict) or set(p)-allowed:raise ValueError('Invalid chat settings')
        updated=dict(c)
        if 'supervisor_enabled' in p:
            if type(p['supervisor_enabled']) is not bool:raise ValueError('Supervisor state must be boolean')
            updated['supervisor_enabled']=p['supervisor_enabled']
        if 'supervisor_verification' in p:
            if p['supervisor_verification'] not in VERIFICATION_MODES:raise ValueError('Invalid Supervisor mode')
            updated['supervisor_verification']=p['supervisor_verification']
        if 'permissions' in p:
            if p['permissions'] not in ('readonly','workspace','confirm','full'):raise ValueError('Invalid permission mode')
            if updated.get('mode')=='assistant' and p['permissions']!='readonly':raise ValueError('Assistant is read-only')
            updated['permissions']=p['permissions']
        if 'context' in p:
            if type(p['context']) is not int or p['context'] not in CONTEXTS or p['context']==4096:
                raise ValueError('Invalid context')
            ceiling=int(self.rt.cfg()['profiles']['professional']['context']) if hasattr(self.rt,'cfg') else max(CONTEXTS)
            if p['context']>ceiling:raise ValueError('Requested context exceeds server limit')
            updated['context']=p['context']
        if 'limits' in p:
            from rkt_agent.turn_core import validated_limits
            updated['limits']=validated_limits(p['limits'],self.rt.cfg()['limits'] if hasattr(self.rt,'cfg') else None)
        with self.lock:atomic(self.root/(cid+'.json'),updated)
        return updated
    def steer(self,cid,text,owner):
        c=self.meta(cid)
        if c.get('owner')!=owner: raise PermissionError('Chat belongs to another device')
        if not isinstance(text,str) or not text.strip() or len(text)>64000: raise ValueError('Enter an instruction (up to 64000 characters)')
        text=display(text.strip(),64000)
        with self.q.cv:
            active=[j for j in self.q.items.for_chat(cid) if j['state'] in ACTIVE]
            if not active: raise ValueError('No active turn; send a new message')
            jid=active[0]['id']
            with self.lock:
                path=self.root/'directions'/(cid+'.json')
                items=read(path) if path.exists() else []
                ident=uuid.uuid4().hex; items.append({'id':ident,'text':text,'at':time.time()}); atomic(path,items)
                self.append(cid,'user',jid,text=text,direction_id=ident)
            if active[0]['state']=='paused' and active[0].get('result',{}).get('resume_hint')=='permission_wait':
                self.q.resume(jid)
        return {'id':ident,'accepted':True,'state':'queued'}
    def directions(self,cid):
        with self.lock:
            path=self.root/'directions'/(cid+'.json')
            return read(path) if path.exists() else []

    def claim(self,owner,cid):
        c=self.meta(cid)
        if c.get('location')!='client' or c.get('owner')!=owner: raise PermissionError('Not this device’s workspace')
        return self.bridge.claim(owner,cid)
    def upload(self,cid,p):
        c=self.meta(cid); name=p.get('name',''); raw=p.get('data','')
        if not isinstance(name,str) or not re.fullmatch(r'[\w .()-]{1,160}',name) or name in ('.','..') or name.startswith('.') or name.endswith(('.', ' ')) or Path(name).suffix.lower() not in ('.png','.jpg','.jpeg','.webp','.txt','.md','.csv','.json','.pdf','.wav','.mp3','.mp4','.mov','.webm','.mkv','.py','.ps1','.zip','.docx','.xlsx'): raise ValueError('Unsupported attachment name/type')
        if not isinstance(raw,str): raise ValueError('Invalid data')
        b=base64.b64decode(raw,validate=True)
        if not 0<len(b)<=10*1024*1024: raise ValueError('Attachment size must be 1–10 MiB')
        root=self.rt.workspace/('upload-'+cid); root.mkdir(exist_ok=True)
        target=root/(uuid.uuid4().hex+'-'+name); target.write_bytes(b)
        return {'path':str(target.resolve()),'name':name}
    def register_artifacts(self,cid,jid,name,result):
        if name not in ('generate_image','edit_image','generate_video','synthesize_speech','clone_voice','transcribe','edit_video','browser_control','computer_use'): return
        try:
            value=json.loads(result);files=value.get('files',[])
            if name in ('browser_control','computer_use') and value.get('artifact'):files=[value['artifact']]
        except (ValueError,TypeError,AttributeError): return
        if not isinstance(files,list): return
        meta=self.meta(cid);root=Path(meta['project']).resolve();known=meta.setdefault('media_artifacts',[]);changed=False
        for f in files:
            if not isinstance(f,str): continue
            try:
                p=Path(f).resolve(strict=True)
                if not p.is_relative_to(root) or not p.is_file() or p.suffix.lower() not in ('.png','.jpg','.jpeg','.webp','.wav','.mp3','.mp4','.txt','.srt','.pdf','.csv','.json','.zip','.docx','.xlsx'): continue
                local_path(str(p),[root],True)
                aid=uuid.uuid4().hex; d={'id':aid,'chat':cid,'path':str(p),'name':p.name,'size':p.stat().st_size}
                atomic(self.root/'artifacts'/(aid+'.json'),d)
                self.append(cid,'artifact',jid,id=aid,name=p.name,size=d['size'])
                if str(p) not in known:known.append(str(p));changed=True
            except (OSError,ValueError,PermissionError): continue
        if changed:
            with self.lock:atomic(self.root/(cid+'.json'),meta)
    def artifact(self,cid,aid):
        if not ID.fullmatch(aid): raise KeyError('artifact')
        p=self.root/'artifacts'/(aid+'.json')
        if not p.is_file(): raise KeyError('artifact')
        d=read(p)
        if d['chat']!=cid: raise KeyError('artifact')
        return Path(local_path(d['path'],[self.meta(cid)['project']],True))
    def append(self,cid,kind,job,**fields):
        event={'at':time.time(),'kind':kind,'job':job,**fields}
        with self.lock, (self.root/(cid+'.jsonl')).open('a+b') as f:
            f.seek(0,os.SEEK_END)
            end=f.tell()
            if end:
                f.seek(end-1)
                if f.read(1)!=b'\n':
                    # A process killed during append can leave one incomplete JSONL record.
                    # Truncate it before appending, without shifting any previous cursor.
                    while end:
                        start=max(0,end-8192)
                        f.seek(start)
                        last_newline=f.read(end-start).rfind(b'\n')
                        if last_newline>=0:
                            end=start+last_newline+1
                            break
                        end=start
                    f.truncate(end)
            f.write((json.dumps(event,ensure_ascii=False)+'\n').encode('utf-8'))
    def snapshot(self,cid,after=0,*,compact=False):
        c=self.meta(cid); events=[]; next_cursor=after; path=self.root/(cid+'.jsonl')
        with self.lock:
            journal=None
            if after<0:raise ValueError('Invalid event cursor')
            if path.exists():
                with path.open('rb') as f:
                    stat=os.fstat(f.fileno())
                    journal=f'{stat.st_dev:x}:{stat.st_ino:x}'
                    if after:
                        if after>stat.st_size:raise ValueError('Remote event history truncated')
                        f.seek(after-1)
                        if f.read(1)!=b'\n':raise ValueError('Invalid event boundary')
                    f.seek(after); next_cursor=after
                    while len(events)<250 and f.tell()-after<256*1024:
                        line=f.readline()
                        if not line.endswith(b'\n'): break
                        events.append(json.loads(line)); next_cursor=f.tell()
            elif after:
                raise ValueError('Remote event history missing')
            approval=next((copy.deepcopy(a) for a in self.approvals.values() if a['chat']==cid and a['decision'] is None),None)
        with self.q.cv:
            turns=self.q.items.current_turns(cid) if compact else [{k:j[k] for k in ('id','state','created') if k in j}|{'error':j.get('error',''),'session_status':j.get('result',{}).get('session_status')} for j in self.q.items.for_chat(cid)]
        turns.sort(key=lambda j:(j['created'],j['id']))
        return {'chat':c,'events':events,'cursor':next_cursor,'from_cursor':after,'journal':journal,'turns':turns,'approval':approval}
    def approve(self,cid,aid,decision):
        if type(decision) is not bool: raise ValueError('Explicit boolean decision required')
        with self.cv:
            a=self.approvals.get(aid)
            if not a or a['chat']!=cid or a['decision'] is not None: raise KeyError('approval')
            a['decision']=decision
            if a.get('identity'):atomic(self.approval_root/(aid+'.json'),a)
            self.cv.notify_all()
        if a.get('identity'):
            try:
                job=self.q.get(a['job'])
                if job['state']=='paused' and job.get('result',{}).get('resume_hint')=='permission_wait':self.q.resume(a['job'])
            except (KeyError,ValueError):pass
        return {'accepted':True,'approved':decision}
    def finish_approval(self,aid,state):
        with self.cv:
            record=self.approvals.get(aid)
            if record and record.get('identity'):
                updated={**record,'state':state,'ended':time.time()}
                atomic(self.approval_root/(aid+'.json'),updated)
                self.approvals.pop(aid,None)
    def approvals_decided(self,jid):
        with self.cv:
            waiting=[record for record in self.approvals.values() if record.get('job')==jid]
            return bool(waiting) and all(record.get('decision') is not None for record in waiting)
    def stop(self,cid):
        self.meta(cid)
        with self.q.cv:
            jobs=[j for j in self.q.items.for_chat(cid) if j['state'] in ACTIVE]
            if not jobs: raise ValueError('No active turn')
            j=jobs[0]
            if j['state'] in ('queued','paused'): return self.q.cancel(j['id'])
            jid=j['id'];self.q.stopping.add(jid);j['state']='stop_requested';self.q.save(j);self.q.cv.notify_all()
        with self.cv: self.stops.add(jid); self.cv.notify_all()
        return {'id':jid,'state':'stop_requested','note':'Stops at the next safe point; active subprocess or generation is not killed.'}
    def execute(self,job,progress):
        from rkt_agent.engine import Engine
        from rkt_agent.session import Session
        p=job['params']; cid=p['chat']; jid=job['id']; meta=self.meta(cid); c=self.rt.cfg()
        if p.get('model'):
            from .compute import model_config
            c=model_config(self.rt,p['model'])
        if c['backend']['kind']=='ollama':
            # Keep the resident runner allocation identical to direct inference.
            # Individual chat limits still govern prompt compaction.
            c['backend'].setdefault('request_options',{})['num_ctx']=int(c['profiles']['professional']['context'])
        c['profiles'][job['mode']]['context']=meta.get('context',c['profiles'][job['mode']]['context'])
        session=Session(name=meta['session'],project=meta['project'],mode=job['mode'])
        if p.get('history') and not session.data.get('messages'):
            history=[dict(item) for item in p['history']]
            seed_paths=[]
            if p.get('history_attachments'):
                dst=Path(meta['project'])/'attachments';dst.mkdir(exist_ok=True)
                if not dst.resolve().is_relative_to(Path(meta['project']).resolve()):raise PermissionError('History attachment directory escapes workspace')
                for source in p['history_attachments']:
                    source=Path(local_path(source,[self.rt.workspace/('upload-'+cid)],True))
                    target=dst/(uuid.uuid4().hex[:8]+'-'+source.name);shutil.copy2(source,target);seed_paths.append(str(target.resolve()))
            if seed_paths:
                index=next((i for i in range(len(history)-1,-1,-1) if history[i].get('role')=='user'),None)
                if index is not None:history[index]['attachments']=seed_paths
            session.data['messages']=history;session.save()
        auto_resume=job.get('auto_resume')
        resume=p['resume'] or bool(auto_resume)
        session.data['supervisor_verification']=meta.get('supervisor_verification','balanced')
        from rkt_agent.turn_core import validated_limits, _failure, call_key, READ_TOOLS, CONTROL_TOOLS
        c['limits'].update(validated_limits(meta.get('limits',{}),c['limits']))
        session.data['memory_scope']='desktop:'+str(meta['owner'])+':'+meta.get('location','server')+':'+meta.get('local_project','')
        buffer=[]; last=time.monotonic(); streamed=[]
        def emit(kind,**fields):
            if kind=='inference_reset':
                flush()
                streamed.clear()
            self.append(cid,kind,jid,**fields)
        def flush():
            nonlocal last
            if buffer: emit('text',text=display(''.join(buffer),64000)); buffer.clear()
            last=time.monotonic()
        def stopped():
            with self.lock: return jid in self.stops
        def notify(text):
            flush(); text=str(text)
            # Engine notifies before a step; safe boundary for cooperative stop.
            if text.startswith('Step ') and stopped(): raise KeyboardInterrupt('Stop requested by operator')
            if text.startswith(('→ ','← ')): return  # structured tool events emitted below
            emit('activity',text=display(text,3500))
        def on_text(text):
            if stopped(): raise KeyboardInterrupt('Stop requested by operator')
            buffer.append(text); streamed.append(text)
            if time.monotonic()-last>.2 or sum(map(len,buffer))>=1000: flush()
        def approve(what,detail):
            from rkt_agent.turn_core import supervisor_permission_event
            from rkt_agent.turn_core import PermissionPending
            identity=getattr(eng,'_approval_identity',None)
            safe=display(detail,12000)
            if not identity or safe!=str(detail):return False
            aid=identity[:32]
            with self.cv:
                path=self.approval_root/(aid+'.json')
                record=read(path) if path.exists() else None
                if record and record.get('identity')==identity and record.get('chat')==cid and record.get('job')==jid:
                    if record.get('state')!='waiting':return False
                    if record.get('decision') is not None:
                        self.finish_approval(aid,'consumed')
                        return record['decision'] is True
                else:
                    record={'id':aid,'identity':identity,'chat':cid,'job':jid,'type':what,'detail':safe,'decision':None,'state':'waiting','created':time.time()}
                    atomic(path,record)
                self.approvals[aid]=record
            emit('activity',text='Ожидает подтверждения: '+what)
            raise PermissionPending()
        try:
            with self.rt.lease(session.lock,1):
                if auto_resume and (meta.get('owner') != job.get('desktop_owner')
                                    or (self.resume_owner_allowed and not self.resume_owner_allowed(meta['owner']))
                                    or not recoverable_inference(session,job,auto_resume)):
                    emit('terminal',status='interrupted',text='Сохранённая точка автоматического возобновления больше не применима.')
                    return {'session_status':'interrupted'}
                completed_calls = {key for key, attempt in session.data.get('task_state',{}).get('attempts',{}).items()
                                   if 'success_epoch' in attempt} if auto_resume else set()
                if not resume:
                    emit('user',text=display(p['task'],64000),attachments=[Path(a).name for a in p['attachments']]); paths=[]
                    if p['attachments']:
                        dst=Path(meta['project'])/'attachments'; dst.mkdir(exist_ok=True)
                        if not dst.resolve().is_relative_to(Path(meta['project']).resolve()): raise PermissionError('Attachment directory escapes workspace')
                        for a in p['attachments']:
                            source=Path(local_path(a,self.rt.roots(),True)); target=dst/(uuid.uuid4().hex[:8]+'-'+source.name); shutil.copy2(source,target); paths.append(str(target))
                else: emit('activity',text='Продолжение сохранённой задачи'); paths=[]
                selected=meta.get('media_model')
                if isinstance(selected,dict) and selected.get('kind') in ('image','video'):
                    session.data['media_model']={'id':selected['id'],'kind':selected['kind']}
                else:session.data.pop('media_model',None)
                session.data['chat_mode']=meta.get('mode','professional')
                session.data['personal']=bool(meta.get('personal'))
                session.data['media_artifacts']=list(dict.fromkeys(meta.get('media_artifacts',[])+session.data.get('media_artifacts',[])))
                if not resume and not paths:
                    reference=previous_media_reference(p.get('task',''),session.data,meta['project'],selected.get('kind') if isinstance(selected,dict) else None)
                    if reference:
                        paths=[str(reference)];emit('activity',text='Использую прежний медиа-референс: '+reference.name)
                eng=Engine(c,session,meta['permissions'],approve,notify,on_text)
                eng.tools.media_ready=lambda files:self.register_artifacts(cid,jid,'edit_image',json.dumps({'files':files},ensure_ascii=False))
                eng.recovery_enabled=meta.get('location')=='server'
                if meta.get('supervisor_enabled',True):
                    from .supervisor import service as supervisor
                    eng.supervise=lambda packet: supervisor.review(packet, owner=meta['owner'])
                eng.remote_bridge_execution=meta.get('location')=='client'
                eng.pause_requested=lambda:bool(self.q.get(jid).get('pause_requested'))
                eng.stopped=stopped;eng.core_event=emit;eng.tools.pro_event=emit;eng.tools.trusted_owner=meta['owner'] if meta.get('location')=='server' else None
                eng.take_directions=lambda:self.directions(cid)
                if eng.recovery_enabled:
                    from rkt_agent.turn_core import next_permission_call
                    def decision_for(identity):
                        with self.cv:
                            approval=self.approvals.get(identity[:32])
                            if approval and approval.get('identity')==identity and approval.get('chat')==cid and approval.get('job')==jid:
                                return approval.get('decision')
                    def close_request(identity,state):
                        self.finish_approval(identity[:32],state)
                    eng.permission_continuation=lambda:next_permission_call(eng,decision_for,close_request)
                    eng.permission_continuation_finished=lambda identity:close_request(identity,'closed')
                original_infer=eng.infer
                def measured(*a,**kw):
                    from . import metrics
                    active_sessions=metrics.begin();resource_start=metrics.resource_snapshot();started=time.perf_counter()
                    try:
                        msg,usage=original_infer(*a,**kw)
                        usage=dict(usage or {},model=c['backend']['model'],
                                   queue_seconds=job.get('queue_seconds',0),active_sessions=active_sessions,
                                   resource_start=resource_start,resource_end=metrics.resource_snapshot(),outcome='success')
                        metrics.record(usage);emit('usage',usage=usage);return msg,usage
                    except BaseException as error:
                        metrics.record({'model':c['backend']['model'],'queue_seconds':job.get('queue_seconds',0),
                                        'wall_seconds':round(time.perf_counter()-started,3),
                                        'active_sessions':active_sessions,'resource_start':resource_start,
                                        'resource_end':metrics.resource_snapshot(),
                                        'outcome':'cancelled' if isinstance(error,KeyboardInterrupt) else 'error',
                                        'error_type':type(error).__name__})
                        raise
                    finally:metrics.end()
                eng.infer=measured
                if not c.get('media_enabled',True):
                    old_schemas=eng.tools.schemas
                    eng.tools.schemas=lambda:[x for x in old_schemas() if x['function']['name'] not in ('generate_image','edit_image','generate_video','synthesize_speech','clone_voice','transcribe','edit_video')]
                if meta['mode']=='assistant' and not session.data.get('media_model'):
                    eng.tools.schemas=lambda:[]  # ordinary chat, same backend and engine, no tools
                    eng.prompt=lambda: 'You are RKT Assistant, a general conversational assistant. Reply naturally in the user’s language. Answer ordinary questions, explain and write. Use supplied time and public web evidence when present. No execution tools or project documentation. Do not claim to perform actions.'
                    def no_tools(*args): raise PermissionError('Assistant has no tools')
                    eng.tools.run=no_tools
                else:
                    if meta['mode']=='assistant':
                        def assistant_media_prompt():
                            selected=session.data.get('media_model') or {};kind=selected.get('kind','media')
                            messages=session.data.get('messages',[]);last=next((item for item in reversed(messages) if item.get('role')=='user'),{})
                            refs=last.get('attachments',[]) if isinstance(last,dict) else []
                            old=session.data.get('media_artifacts',[])[-20:]
                            return ('You are RKT Assistant. Reply naturally in the user’s language and preserve the conversation context. '
                                    'The user explicitly selected the '+kind+' generator '+str(selected.get('id',''))+'. Use only the selected media tools when asked to create or edit media; '
                                    'use every relevant attached reference in order, and call edit_images_batch for the same independent edit on multiple photos. '
                                    'Keep generated outputs available for later turns. Do not use project, shell, or infrastructure tools and do not claim visual fidelity without inspection.'
                                    +'\nCurrent attachments in order: '+json.dumps(refs,ensure_ascii=False)
                                    +'\nPreviously generated media in this chat: '+json.dumps(old,ensure_ascii=False))
                        eng.prompt=assistant_media_prompt
                    local=meta.get('location')=='client'
                    if local:
                        original_schemas=eng.tools.schemas
                        eng.tools.schemas=lambda:[x for x in original_schemas() if x['function']['name'] in LOCAL_TOOLS|{'checkpoint','finish'}]
                        orig_prompt=eng.prompt
                        eng.prompt=lambda:orig_prompt()+'\nEXECUTION TARGET: client workspace '+meta['local_project']+'. Use relative paths for client tools; attachments are on server and images are supplied in context. This overrides any earlier server path/execution wording. Read applicable project AGENTS.md with client tools before changing the project. No server filesystem tools in this session.'
                    original=eng.tools.run
                    def traced(name,args):
                        flush(); detail=tool_detail(name,args) if isinstance(args,dict) else ''
                        emit('tool_start',name=name,detail=detail)
                        try:
                            if stopped(): raise KeyboardInterrupt('Stop requested; tool not started')
                            if name not in {x['function']['name'] for x in eng.tools.schemas()}: raise PermissionError('Tool unavailable in this session')
                            if name not in READ_TOOLS|CONTROL_TOOLS and call_key(name,args) in completed_calls:
                                raise RuntimeError('Operation succeeded before automatic resume; inspect its result instead of repeating it')
                            try:
                                result=self.bridge.request(meta['owner'],cid,name,args,stopped) if local and name in LOCAL_TOOLS else original(name,args)
                            except TimeoutError as e:
                                if local and name in LOCAL_TOOLS: raise KeyboardInterrupt(str(e)) from e
                                raise
                            if not local: self.register_artifacts(cid,jid,name,result)
                            emit('tool_result',name=name,text=display(result,12000),ok=not _failure(result))
                            return result
                        except Exception as e:
                            emit('tool_result',name=name,text=display(e),ok=False); raise
                    eng.tools.run=traced
                task=p['task']
                from rkt_agent.web_context import turn_context
                public_context=turn_context(task if not resume else '',notify)
                base_prompt=eng.prompt
                eng.prompt=lambda:base_prompt()+public_context
                if meta['mode']=='assistant' and paths:
                    from rkt_agent.documents import attachment_context
                    data,paths,notes=attachment_context(paths,meta.get('context',32768))
                    task+=display(data,100000)
                    for note in notes:emit('activity',text=note)
                session.data['desktop_turn']=jid
                answer=eng.turn(None if resume else task,paths); session.save(); flush()
                status=session.data['status']
                if (eng.recovery_enabled and not stopped() and
                        recoverable_inference(session,job,'transport')):
                    emit('activity',text='Инференс недоступен. Контрольная точка сохранена, запланирован повтор с увеличиваемой задержкой.')
                    return {'retry_transport':True}
                # The stream is a draft. Publish the authoritative answer when
                # correction or a finish tool made it differ from streamed text.
                if answer and (resume or status!='responded' or answer!=''.join(streamed)):
                    emit('answer',text=display(answer,64000))
                emit('terminal',status=status)
                return {'session':session.name,'answer':answer,'session_status':status,'project':meta['project'],'resume_hint':session.data.get('resume_hint')}
        except KeyboardInterrupt:
            flush();emit('terminal',status='stopped',text='Остановлено пользователем');raise
        except Exception as e:
            flush(); emit('terminal',status='failed',text=display(e)); raise
        finally:
            with self.cv: self.stops.discard(jid)
