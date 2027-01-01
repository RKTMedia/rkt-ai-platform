"""Client-owned workspaces and conversations. No compute-host IDs in session keys."""
import json, os, re, sqlite3, threading, time, uuid, shutil
from pathlib import Path
from . import settings
from .edition import MEDIA_PRESET

ATTACHMENT_TYPES={'.png','.jpg','.jpeg','.webp','.txt','.md','.csv','.json','.pdf','.wav','.mp3','.mp4','.mov','.webm','.mkv','.flac','.m4a','.ogg','.py','.ps1','.zip','.docx','.xlsx','.srt','.log'}
from .documents import ASSISTANT_DOCUMENTS,IMAGES
from .compute import CHAT_CONTEXTS
ASSISTANT_TYPES=ASSISTANT_DOCUMENTS|IMAGES
def validate_attachment(value,assistant=False):
    from .local import sensitive
    p=Path(value).resolve(strict=True)
    if sensitive(p) or not p.is_file() or p.suffix.lower() not in ATTACHMENT_TYPES or not 0<p.stat().st_size<=10*1024*1024:raise ValueError('Недопустимое или чувствительное вложение: '+p.name)
    if assistant and p.suffix.lower() not in ASSISTANT_TYPES:raise ValueError('Assistant: формат не поддерживается: '+p.name)
    return p

_UNCHANGED = object()
DEFAULT_LIMITS={'steps':200,'seconds':14400}
DEFAULT_CONTEXT=65536

PERMISSIONS={'readonly','workspace','full'}
LEGACY_PERMISSIONS={'confirm':'full'}

def normalize_permissions(value):
    value=LEGACY_PERMISSIONS.get(value,value)
    return value if value in PERMISSIONS else 'workspace'


class Store:
    def __init__(self,path=None):
        self.path=Path(path or settings.ROOT/'workspace.sqlite3'); self.path.parent.mkdir(parents=True,exist_ok=True)
        self.lock=threading.RLock(); self._listeners=[]; self.db=sqlite3.connect(self.path,check_same_thread=False);self.db.create_function("rkt_casefold",1,lambda v:str(v or "").casefold(),deterministic=True)
        with self.db:
            self.db.executescript('''CREATE TABLE IF NOT EXISTS spaces(id TEXT PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS chats(id TEXT PRIMARY KEY, space TEXT NOT NULL, updated REAL NOT NULL, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, chat TEXT NOT NULL, data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS events_chat ON events(chat,seq);
            CREATE TABLE IF NOT EXISTS directions(id TEXT PRIMARY KEY, chat TEXT NOT NULL, created REAL NOT NULL, text TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS directions_chat ON directions(chat,created);
            CREATE TABLE IF NOT EXISTS outbox(id TEXT PRIMARY KEY, compute TEXT NOT NULL, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS projects(space TEXT NOT NULL, root TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(space,root));''')
            # Never auto-resume a side effect after an application crash.
            for cid,raw in self.db.execute('SELECT id,data FROM chats').fetchall():
                d=json.loads(raw)
                if (d.get('status')=='running' or d.get('local_submission')) and d.get('execution','client')!='server':
                    d['status']='interrupted'; self.db.execute('UPDATE chats SET data=? WHERE id=?',(json.dumps(d,ensure_ascii=False),cid))
        self._migrate_chat_coordination()
    def _migrate_chat_coordination(self):
        """Materialize old inherited Supervisor settings onto each chat once."""
        with self.lock,self.db:
            spaces={ident:json.loads(raw) for ident,raw in self.db.execute('SELECT id,data FROM spaces')}
            projects={(sid,root):json.loads(raw) for sid,root,raw in self.db.execute('SELECT space,root,data FROM projects')}
            for cid,sid,raw in self.db.execute('SELECT id,space,data FROM chats').fetchall():
                chat=json.loads(raw);source=projects.get((sid,chat.get('project','')),{})
                changed=False
                permissions='readonly' if chat.get('mode')=='assistant' else normalize_permissions(chat.get('permissions'))
                if chat.get('permissions')!=permissions:chat['permissions']=permissions;changed=True
                for key,default,valid in (
                    ('supervisor_enabled',self.global_supervisor_enabled(),lambda value:type(value) is bool),
                    ('supervisor_verification','balanced',lambda value:value in ('fast','balanced','verified','deep'))):
                    if not valid(chat.get(key)):
                        value=next((row.get(key) for row in (source,spaces.get(sid,{})) if valid(row.get(key))),default)
                        chat[key]=value;changed=True
                if 'supervisor_compute' in chat:chat.pop('supervisor_compute',None);changed=True
                if 'supervisor_documents' in chat:chat.pop('supervisor_documents',None);changed=True
                if changed:self.db.execute('UPDATE chats SET data=? WHERE id=?',(json.dumps(chat,ensure_ascii=False),cid))
            for table,ident_col,query in (
                ('spaces','id','SELECT id,data FROM spaces'),('projects','rowid','SELECT rowid,data FROM projects')):
                for ident,raw in self.db.execute(query).fetchall():
                    data=json.loads(raw);changed=False
                    for key in ('supervisor_enabled','supervisor_documents','supervisor_verification','supervisor_compute',
                                'auxiliary_model','allowed','compute','compute_id','model'):
                        if key in data:data.pop(key,None);changed=True
                    if changed:self.db.execute(f'UPDATE {table} SET data=? WHERE {ident_col}=?',(json.dumps(data,ensure_ascii=False),ident))
    def authority_catalog(self):
        from .permission_engine import empty_catalog,validate_catalog
        with self.lock:
            self.db.execute('CREATE TABLE IF NOT EXISTS authority_catalog (id INTEGER PRIMARY KEY, data TEXT NOT NULL)')
            row=self.db.execute('SELECT data FROM authority_catalog WHERE id=1').fetchone()
        return validate_catalog(json.loads(row[0])) if row else empty_catalog()
    def save_authority_catalog(self,catalog):
        from .permission_engine import validate_catalog,resolve_rules
        validate_catalog(catalog)
        with self.lock,self.db:
            for space in self.spaces(): resolve_rules(space.get('permission_rules',[]),catalog,space.get('authority_profiles',[]))
            self.db.execute('CREATE TABLE IF NOT EXISTS authority_catalog (id INTEGER PRIMARY KEY, data TEXT NOT NULL)')
            self.db.execute('INSERT OR REPLACE INTO authority_catalog VALUES(1,?)',(json.dumps(catalog),))
        self.changed()
    def subscribe(self,callback):
        with self.lock:self._listeners.append(callback)
        return lambda:self.unsubscribe(callback)
    def unsubscribe(self,callback):
        with self.lock:
            if callback in self._listeners:self._listeners.remove(callback)
    def changed(self,cid=None):
        with self.lock:callbacks=tuple(self._listeners)
        for callback in callbacks:
            try:callback(cid)
            except Exception:pass
    def close(self):
        with self.lock: self.db.close()
    def create_space(self,title,root,domain,allowed=None):
        p=Path(root).expanduser().resolve(strict=True)
        if not p.is_dir() or p==Path(p.anchor) or self.path.parent.resolve().is_relative_to(p) or p.is_relative_to(self.path.parent.resolve()): raise ValueError('Select a specific workspace directory')
        if not title.strip() or not domain.strip(): raise ValueError('Name and domain required')
        d={'id':uuid.uuid4().hex,'title':title.strip(),'root':str(p),'domain':domain.strip(),'scripts':{},'limits':dict(DEFAULT_LIMITS),'default_context':DEFAULT_CONTEXT,'search_workspace_enabled':False}
        self.save_space(d); return d
    def assistant_space(self,profile):
        """Dedicated conversation-only space. No infrastructure path or shared domain memory."""
        import hashlib
        ident='assistant-'+hashlib.sha256(profile['id'].encode()).hexdigest()[:24]
        with self.lock:
            try:return self.space(ident)
            except KeyError:pass
            root=self.path.parent/'assistant'/ident;root.mkdir(parents=True,exist_ok=True)
            d={'id':ident,'title':'Assistant · '+profile['label'],'root':str(root.resolve()),'domain':profile['domain'],'assistant_only':True,'scripts':{},'limits':{'steps':16,'seconds':1800}}
            self.save_space(d);return d
    def save_space(self,d):
        for key in ('allowed','compute','compute_id','model','supervisor_enabled','supervisor_documents','supervisor_verification','supervisor_compute','auxiliary_model'):
            d.pop(key,None)
        with self.lock,self.db: self.db.execute('INSERT OR REPLACE INTO spaces VALUES(?,?)',(d['id'],json.dumps(d,ensure_ascii=False)))
        self.changed()
    def spaces(self):
        with self.lock: return [json.loads(x[0]) for x in self.db.execute('SELECT data FROM spaces ORDER BY rowid')]
    def space(self,sid):
        with self.lock: row=self.db.execute('SELECT data FROM spaces WHERE id=?',(sid,)).fetchone()
        if not row: raise KeyError('Workspace not found')
        return json.loads(row[0])
    def projects(self,sid):
        space=self.space(sid)
        if space.get('assistant_only'):return []
        from .workspace_data import project_name
        with self.lock:
            explicit=self.db.execute('SELECT root,data FROM projects WHERE space=?',(sid,)).fetchall()
            discovered=self.db.execute("""SELECT DISTINCT json_extract(data,'$.project')
                FROM chats WHERE space=? AND json_extract(data,'$.execution') IS NOT 'server'""",(sid,)).fetchall()
        rows={path:json.loads(raw) for path,raw in explicit}
        for (path,) in discovered:
            if path and path!=space['root']:
                rows.setdefault(path,{'title':project_name(path),'root':path,'memory':{}})
        return sorted(rows.values(),key=lambda row:row['title'].casefold())
    def project_memory(self,sid,root):
        return self.project_memory_snapshot(sid,root)[0]
    def project_memory_snapshot(self,sid,root):
        with self.lock:
            raw=self.db.execute('SELECT data FROM projects WHERE space=? AND root=?',(sid,root)).fetchone()
        data=json.loads(raw[0]) if raw else {}
        return data.get('memory',{}),data.get('memory_updated_at')
    def supervisor_settings(self,sid,root,chat=None):
        from .turn_core import VERIFICATION_MODES
        row=chat or {}
        mode=row.get('supervisor_verification','balanced')
        return {'supervisor_enabled':row.get('supervisor_enabled',self.global_supervisor_enabled()),
                'supervisor_verification':mode if mode in VERIFICATION_MODES else 'balanced'}

    @staticmethod
    def global_supervisor_enabled():
        from . import settings as app_settings
        try:value=app_settings.load().get('supervisor_enabled',True)
        except (OSError,TypeError,ValueError):return True
        return value if type(value) is bool else True

    def save_project(self,sid,root,title,memory=None):
        from .infra import inside
        from .workspace_data import PROJECT_FIELDS
        space=self.space(sid)
        path=inside(space['root'],root)
        if space.get('assistant_only') or not path.is_dir() or not title.strip():
            raise ValueError('Выберите папку проекта и укажите название')
        data={'root':str(path),'title':title.strip()[:120],
              'memory':{k:str(v)[:16000] for k,v in (memory or {}).items() if k in PROJECT_FIELDS}}
        with self.lock,self.db:
            old=self.db.execute('SELECT data FROM projects WHERE space=? AND root=?',(sid,str(path))).fetchone()
            previous=json.loads(old[0]) if old else {}
            if data['memory']!=previous.get('memory',{}):
                data['memory_updated_at']=time.time()
            elif 'memory_updated_at' in previous:
                data['memory_updated_at']=previous['memory_updated_at']
            self.db.execute('INSERT OR REPLACE INTO projects VALUES(?,?,?)',(sid,str(path),json.dumps(data,ensure_ascii=False)))
        self.changed()
        return data
    def delete_project(self,sid,root):
        from .infra import inside
        space=self.space(sid);path=inside(space['root'],root)
        with self.lock,self.db:
            row=self.db.execute('SELECT 1 FROM projects WHERE space=? AND root=?',(sid,str(path))).fetchone()
            if not row:raise KeyError('Project metadata not found')
            linked=[json.loads(raw).get('project','') for (raw,) in self.db.execute('SELECT data FROM chats WHERE space=?',(sid,))]
            if any(value and Path(value).resolve().is_relative_to(path) for value in linked):
                raise ValueError('Сначала удалите или переместите чаты проекта')
            self.db.execute('DELETE FROM projects WHERE space=? AND root=?',(sid,str(path)))
        self.changed()
    def delete_space(self,sid):
        if sid in ('rkt-infra','external environment-infra'):raise ValueError('Основные пространства external environment и external environment нельзя удалить')
        with self.lock,self.db:
            if not self.db.execute('SELECT 1 FROM spaces WHERE id=?',(sid,)).fetchone():raise KeyError('Workspace not found')
            if self.db.execute('SELECT 1 FROM chats WHERE space=? LIMIT 1',(sid,)).fetchone():
                raise ValueError('Сначала переместите или удалите чаты пространства')
            if self.db.execute('SELECT 1 FROM projects WHERE space=? LIMIT 1',(sid,)).fetchone():
                raise ValueError('Сначала удалите проекты пространства')
            self.db.execute('DELETE FROM spaces WHERE id=?',(sid,))
        self.changed()
    def create_chat(self,sid,title,mode,permissions,context,personal=False,compute=None,execution="client",server_project="",limits=None,local_project=None,auto_continue=False,quick=False,project_only=False):
        if execution not in ("client","server"):raise ValueError("Invalid execution target")
        sp=self.space(sid)
        permissions=normalize_permissions(permissions)
        if sp.get('assistant_only') and mode!='assistant':raise PermissionError('Assistant space is conversation-only')
        from .infra import inside
        project=inside(sp['root'],local_project or '.')
        if not project.is_dir():raise ValueError('Project must be a directory')
        if mode not in ('assistant','professional','quality','fast') or permissions not in PERMISSIONS or context not in CHAT_CONTEXTS: raise ValueError('Invalid chat options')
        if mode in ('quality','fast') and not personal and not (quick and mode=='quality' and MEDIA_PRESET and sp.get('preset')==MEDIA_PRESET): raise ValueError('Media use requires permitted personal/research purpose for configured Qwen Image')
        from .turn_core import validated_limits
        limits=validated_limits(limits or sp.get('limits') or DEFAULT_LIMITS)
        d={'limits':limits,'compute':compute,'execution':execution,'server_project':server_project,'id':uuid.uuid4().hex,'space':sid,'title':title.strip() or 'Новый чат','project':str(project),'mode':mode,'permissions':'readonly' if mode=='assistant' else permissions,'context':context,'personal':bool(personal),'messages':[],'notes':[],'goal':'','pending':None,'status':'idle','created':time.time()}
        d['supervisor_enabled']=self.global_supervisor_enabled()
        d['supervisor_verification']='balanced'
        if auto_continue and execution=='client' and mode=='professional':
            d['auto_continue']=True
        if project_only:
            if execution!='client' or mode!='professional':
                raise ValueError('Project-only tools require a local engineering chat')
            d['project_only']=True
        if quick:
            d['auto_title']=True
        self.save_chat(d); return d
    def save_chat(self,d):
        d=dict(d);d['permissions']='readonly' if d.get('mode')=='assistant' else normalize_permissions(d.get('permissions'))
        with self.lock,self.db: self.db.execute('INSERT OR REPLACE INTO chats VALUES(?,?,?,?)',(d['id'],d['space'],time.time(),json.dumps(d,ensure_ascii=False)))
        self.changed(d['id'])
    def chats(self,sid=None):
        with self.lock:
            q='SELECT data FROM chats'+(' WHERE space=?' if sid else '')+' ORDER BY updated DESC,rowid DESC'
            return [json.loads(x[0]) for x in self.db.execute(q,(sid,) if sid else ())]
    def chat(self,cid):
        with self.lock: row=self.db.execute('SELECT data FROM chats WHERE id=?',(cid,)).fetchone()
        if not row: raise KeyError('Chat not found')
        return json.loads(row[0])
    def emit(self,cid,kind,**data):
        event={'kind':kind,'at':time.time(),**data}
        with self.lock,self.db: self.db.execute('INSERT INTO events(chat,data) VALUES(?,?)',(cid,json.dumps(event,ensure_ascii=False)))
        self.changed(cid);return event
    def events(self,cid,after=0):
        with self.lock: return [(seq,json.loads(raw)) for seq,raw in self.db.execute('SELECT seq,data FROM events WHERE chat=? AND seq>? ORDER BY seq LIMIT 2000',(cid,after))]

    def last_turn_attachments(self,cid):
        with self.lock:
            row=self.db.execute("SELECT data FROM events WHERE chat=? AND json_extract(data,'$.kind')='user' AND json_type(data,'$.direction_id') IS NULL ORDER BY seq DESC LIMIT 1",(cid,)).fetchone()
        return json.loads(row[0]).get('attachment_files',[]) if row else []

    def conversation_history(self,cid,max_messages=80,max_chars=120000):
        """Return a bounded plain-text seed for a chat moved to another compute host."""
        chat=self.chat(cid);history=[]
        messages=chat.get('messages')
        if isinstance(messages,list):
            for item in messages:
                if not isinstance(item,dict) or item.get('role') not in ('user','assistant'):continue
                content=item.get('content','')
                if isinstance(content,str) and content.strip():history.append({'role':item['role'],'content':content})
        if not history:
            streamed={}
            for _,event in self.events(cid):
                kind=event.get('kind')
                if kind=='user' and not event.get('direction_id'):
                    value=event.get('text','')
                    if isinstance(value,str) and value.strip():history.append({'role':'user','content':value})
                elif kind=='answer':
                    value=event.get('text','')
                    if isinstance(value,str) and value.strip():history.append({'role':'assistant','content':value})
                elif kind=='text' and isinstance(event.get('text'),str):
                    streamed[event.get('job','')]=streamed.get(event.get('job',''))+event['text']
                elif kind=='terminal':
                    value=streamed.pop(event.get('job',''),'')
                    if value.strip():history.append({'role':'assistant','content':value})
        clipped=[];used=0
        for item in reversed(history):
            content=item['content']
            if used+len(content)>max_chars:
                if not clipped:
                    content=content[-max_chars:];item={**item,'content':content}
                else:break
            clipped.append(item);used+=len(content)
            if len(clipped)>=max_messages:break
        return list(reversed(clipped))

    def event_page(self,cid,before=None,limit=160):
        limit=max(1,min(500,int(limit)))
        with self.lock:
            sql='SELECT seq,data FROM events WHERE chat=?'+(' AND seq<?' if before is not None else '')+' ORDER BY seq DESC LIMIT ?'
            args=(cid,before,limit) if before is not None else (cid,limit)
            return [(seq,json.loads(raw)) for seq,raw in reversed(self.db.execute(sql,args).fetchall())]
    def events_batch(self,cid,after=0,limit=64):
        with self.lock:return [(seq,json.loads(raw)) for seq,raw in self.db.execute('SELECT seq,data FROM events WHERE chat=? AND seq>? ORDER BY seq LIMIT ?',(cid,after,max(1,min(500,int(limit)))))]
    def tool_results(self,cid,names,limit=250):
        names=list(names)
        if not names:return []
        with self.lock:
            sql=("SELECT data FROM events WHERE chat=? AND json_extract(data,'$.kind') IN ('tool_start','tool_result') "
                 "AND json_extract(data,'$.name') IN ("+','.join('?' for _ in names)+") ORDER BY seq DESC LIMIT ?")
            return [json.loads(row[0]) for row in reversed(self.db.execute(sql,(cid,*names,limit)).fetchall())]

    _brief=("json_set(json_remove(data,'$.messages','$.task_memory','$.notes','$.context_compaction','$.task_state','$.attachments_index'),"
            "'$.task_progress',json_object('steps',json_extract(data,'$.task_state.steps'),"
            "'started',json_extract(data,'$.task_state.started'),"
            "'permission_continuations',coalesce(json_extract(data,'$.task_state.permission_continuations')!='{}',0),"
            "'uncertain',coalesce(json_extract(data,'$.task_state.uncertain')!='{}',0)))")
    def chat_summary(self,cid):
        with self.lock:
            try:row=self.db.execute("SELECT "+self._brief+" FROM chats WHERE id=?",(cid,)).fetchone()
            except sqlite3.OperationalError:return self.chat(cid)
        if not row:raise KeyError('Chat not found')
        return json.loads(row[0])
    def chat_summaries(self,sid=None):
        with self.lock:
            try:
                q="SELECT "+self._brief+" FROM chats"+(' WHERE space=?' if sid else '')+' ORDER BY updated DESC'
                return [json.loads(x[0]) for x in self.db.execute(q,(sid,) if sid else ())]
            except sqlite3.OperationalError:return self.chats(sid)

    def queue_direction(self,cid,text):
        if not isinstance(text,str) or not text.strip() or len(text)>64000: raise ValueError('Enter an instruction (up to 64000 characters)')
        from .portable import clean
        text=clean(text,64000).strip(); ident=uuid.uuid4().hex; now=time.time()
        with self.lock,self.db:
            if self.chat(cid).get('execution')=='server': raise ValueError('Use server inbox for remote execution')
            self.db.execute('INSERT INTO directions VALUES(?,?,?,?)',(ident,cid,now,text))
            self.db.execute('INSERT INTO events(chat,data) VALUES(?,?)',(cid,json.dumps({'kind':'user','at':now,'text':text,'direction_id':ident},ensure_ascii=False)))
        self.changed(cid);return ident
    def directions(self,cid):
        with self.lock:
            return [{'id':i,'text':t} for i,t in self.db.execute('SELECT id,text FROM directions WHERE chat=? ORDER BY created,rowid',(cid,))]

    def save_outbox(self,key,compute,data):
        with self.lock,self.db:self.db.execute('INSERT OR REPLACE INTO outbox VALUES(?,?,?)',(key,compute,json.dumps(data,ensure_ascii=False)))
    def outbox(self,compute):
        with self.lock:return [(key,json.loads(raw)) for key,raw in self.db.execute('SELECT id,data FROM outbox WHERE compute=? ORDER BY rowid',(compute,))]
    def clear_outbox(self,key):
        with self.lock,self.db:self.db.execute('DELETE FROM outbox WHERE id=?',(key,))

    def sync_remote(self,cid,snapshot):
        """Atomically mirror one server event page and cursor. Safe to retry."""
        with self.lock,self.db:
            d=self.chat(cid); previous=d.get('remote_cursor',0); cursor=snapshot['cursor']; before=json.dumps(d,ensure_ascii=False)
            if type(cursor) is not int or cursor<previous:
                raise RuntimeError('Remote event history was reset; manual recovery required')
            journal=snapshot.get('journal')
            if previous and journal and d.get('remote_journal') not in (None,journal):
                raise RuntimeError('Remote event history replaced; manual recovery required')
            if 'from_cursor' in snapshot:
                start=snapshot['from_cursor']
                if type(start) is not int or start<0 or start>cursor:
                    raise RuntimeError('Invalid remote event range')
                if start!=previous:
                    if cursor==previous:return d
                    raise RuntimeError('Overlapping or missing remote events')
                if bool(snapshot.get('events'))!=(cursor>previous):
                    raise RuntimeError('Inconsistent remote event range')
            if journal:d['remote_journal']=journal
            elif not previous:d.pop('remote_journal',None)
            turns=snapshot.get('turns',[])
            current_job=turns[-1]['id'] if turns else d.get('remote_job')
            if cursor>previous:
                for event in snapshot['events']:
                    self.db.execute('INSERT INTO events(chat,data) VALUES(?,?)',(cid,json.dumps(event,ensure_ascii=False)))
                    if event.get('kind')=='usage' and isinstance(event.get('usage'),dict):
                        d['last_usage']=event['usage']
                    if event.get('kind')=='task_memory' and isinstance(event.get('memory'),dict) and isinstance(event['memory'].get('id'),str):
                        memory=dict(event['memory'],execution='server',source_compute=d.get('compute'),source_chat=cid);rows=d.setdefault('task_memory',[]);rows[:]=[v for v in rows if v.get('id')!=memory['id']]+[memory];del rows[:-100]
                    if (event.get('kind')=='task_plan' and current_job and event.get('job')==current_job
                            and isinstance(event.get('nodes'),list)):
                        d['remote_task_plan']={'job':current_job,'nodes':event['nodes'][:40]}
                d['remote_cursor']=cursor
            if (d.get('remote_task_plan') or {}).get('job')!=current_job:
                d.pop('remote_task_plan',None)
            approval=snapshot.get('approval')
            if isinstance(approval,dict) and isinstance(approval.get('type'),str):
                d['remote_approval']={'kind':approval['type'][:100]}
            else:
                d.pop('remote_approval',None)
            remote_chat=snapshot.get('chat') or {}
            if isinstance(remote_chat,dict) and type(remote_chat.get('supervisor_enabled')) is bool:
                d['remote_supervisor_enabled']=remote_chat['supervisor_enabled']
            if turns:
                last=turns[-1];d['status']=last['state'];d['remote_job']=last['id']
                if last['state']=='done' and last.get('session_status') in ('paused','blocked','interrupted','cancelled','failed','stopped','responded','done'):d['status']=last['session_status']
            elif d.get('status') in ('submitting','disconnected') and not d.get('remote_job'):d['status']='idle'
            after=json.dumps(d,ensure_ascii=False)
            if before!=after:self.db.execute('UPDATE chats SET data=?,updated=? WHERE id=?',(after,time.time(),cid))
        if before!=after or cursor>previous:self.changed(cid)
        return d

    def attach(self,cid,paths):
        d=self.chat(cid); result=[]; folder=self.path.parent/'attachments'/cid
        validated=[validate_attachment(value,d['mode']=='assistant' and not d.get('media_model')) for value in paths]
        folder.mkdir(parents=True,exist_ok=True)
        try:
            for p in validated:
                target=folder/(uuid.uuid4().hex[:8]+'-'+p.name);shutil.copy2(p,target);result.append(str(target))
            d.setdefault('attachments_index',[]).extend(result);self.save_chat(d);return result
        except BaseException:
            for p in result:Path(p).unlink(missing_ok=True)
            raise

class Session:
    def __init__(self,store,cid): self.store=store; self.data=store.chat(cid)
    def save(self): self.store.save_chat(self.data)
    def event(self,kind,**data): self.store.emit(self.data['id'],kind,**data)
    def memory_sources(self):
        rows=[]
        try:
            with self.store.lock:
                raw=self.store.db.execute("SELECT json_extract(data,'$.task_memory') FROM chats WHERE space=? AND id<>? AND json_extract(data,'$.project')=?",(self.data['space'],self.data['id'],self.data['project'])).fetchall()
            for (record,) in raw:
                if record:rows.extend(json.loads(record))
            return rows
        except sqlite3.OperationalError:pass
        for chat in self.store.chats(self.data['space']):
            if chat['id']!=self.data['id'] and chat.get('project')==self.data.get('project'):rows.extend(chat.get('task_memory',[]))
        return rows
    def recover(self):
        from .turn_core import recover_session
        return recover_session(self)
