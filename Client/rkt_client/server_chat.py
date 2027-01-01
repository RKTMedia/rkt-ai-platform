"""Server-owned execution and durable local outbox, scoped to the same device/server."""
import json, time, uuid
from http.client import IncompleteRead
from .local import sensitive
from .api import ApiError
from pathlib import Path
BASE='/desktop/v1/chats/'
class RemoteChat:
    def __init__(self,store,cid,api,approve,stop,compute_id=None,chat_config=None):
        self.store=store;self.cid=cid;self.api=api;self.approve=approve;self.stop=stop
        self.compute_id=compute_id;self.chat_config=dict(chat_config or {})
    def capabilities(self):
        try:return self.api.call('/desktop/v1/capabilities',timeout=10)
        except RuntimeError as e:
            if 'Unknown desktop endpoint' in str(e):return {}
            raise
    def create_body(self,c):
        body={k:c[k] for k in ('title','mode','permissions','personal','context')}
        body.update(location='server',limits=c.get('limits',{}))
        body.update(self.turn_options(c))
        if c.get('server_project'):body['project']=c['server_project']
        return body
    def turn_options(self,c):
        supervision=self.store.supervisor_settings(c['space'],c['project'],c)
        value=c.get('media_model')
        media_model=value.get('id') if isinstance(value,dict) else value if isinstance(value,str) else None
        return {k:supervision[k] for k in ('supervisor_enabled','supervisor_verification')}|{
            'media_model':media_model,'personal':bool(c.get('personal'))}
    def start(self,task,files,resume=False):
        c=self.store.chat(self.cid)
        if c.get('pending_submission'):raise RuntimeError('Recover pending submission first')
        compute_id=self.compute_id or c.get('compute')
        sessions=c.get('remote_sessions',{});saved=sessions.get(compute_id)
        current_seq=self.store.events(self.cid)[-1][0] if self.store.events(self.cid) else 0
        restored=False
        if resume and not c.get('remote_id') and saved and saved.get('history_seq')==current_seq:
            c['remote_id']=saved['id'];c['remote_cursor']=saved.get('cursor',0);c['remote_job']=saved.get('job')
            c['remote_compute']=compute_id;c['status']='interrupted';self.store.save_chat(c);restored=True
        rehome=bool(sessions) and not c.get('remote_id')
        if c.get('remote_id') and c.get('remote_compute') and c.get('remote_compute')!=compute_id:
            rehome=True
            old=c['remote_compute'];sessions=c.setdefault('remote_sessions',{})
            sessions[old]={'id':c['remote_id'],'cursor':c.get('remote_cursor',0),
                           'job':c.get('remote_job'),'archived_at':time.time(),'history_seq':current_seq}
            c.pop('remote_id',None);c.pop('remote_cursor',None);c.pop('remote_job',None)
            c.pop('remote_approval',None);c['status']='idle';self.store.save_chat(c)
        cap=self.capabilities()
        if c.get('model') and not cap.get('chat_model_selection'):raise ValueError('Выбор отдельной модели требует RKT AI Server 3.0 или новее')
        if c.get('media_model') and not cap.get('chat_media_model_selection'):
            raise ValueError('Выбор генеративной модели требует обновлённого RKT AI Server')
        if not cap.get('durable_submission'):return self.legacy_start(task,files,resume)
        history_seed=self.store.conversation_history(self.cid) if rehome and not restored else None
        if resume and not c.get('remote_id'):
            if not rehome:raise ValueError('No server chat to resume')
            original=next((item['content'] for item in reversed(history_seed or []) if item['role']=='user'),'')
            task='Продолжи прерванную задачу в новом вычислительном сеансе. Используй сохранённую историю и вложения.\n\nИсходный запрос:\n'+original
            resume=False
        for path in files:
            if sensitive(Path(path)):raise PermissionError('Sensitive attachment is not transferable')
        if files:
            files=self.store.attach(self.cid,files);c=self.store.chat(self.cid)
        config=self.chat_config or c
        create=self.create_body(config)
        pending={'create_key':uuid.uuid4().hex,'key':uuid.uuid4().hex,'create':create,'files':list(map(str,files)),
                 'task':task or '', 'resume':resume,'device':cap['device'],'origin':self.api.base,
                 'compute':compute_id,'model':config.get('model','')}
        if rehome and not restored:
            pending['history']=history_seed or []
            pending['seed_files']=[path for path in c.get('attachments_index',[]) if Path(path).is_file()]
        c['pending_submission']=pending
        c['status']='submitting';self.store.save_chat(c)
        self.recover();return self.watch()
    def recover(self):
        try:return self._recover()
        except (ApiError,ValueError,FileNotFoundError,PermissionError) as e:
            if not isinstance(e,ApiError) or 400<=e.status<500 and e.status not in (401,408,429):
                c=self.store.chat(self.cid);c['submission_attention']=str(e);self.store.save_chat(c)
            raise
    def _recover(self):
        c=self.store.chat(self.cid);p=c.get('pending_submission')
        if not p:return
        cap=self.capabilities()
        if not cap.get('durable_submission') or cap.get('device')!=p['device'] or self.api.base!=p['origin'] or self.compute_id and self.compute_id!=p['compute']:raise ValueError('Pending request belongs to a different device/server or unsupported version')
        if not c.get('remote_id'):
            r=self.api.call(BASE.rstrip('/'),p['create'],key=p['create_key']);c['remote_id']=r['id'];c['remote_cursor']=0;c['remote_compute']=p['compute'];self.store.save_chat(c)
        if 'body' not in p:
            if any(sensitive(Path(path)) for path in p['files']):raise PermissionError('Sensitive attachment is not transferable')
            paths=[self.api.upload(c['remote_id'],path) for path in p['files']]
            body={'task':p['task'],'resume':p['resume'],'attachments':paths}|self.turn_options(self.chat_config or c)|({'model':p['model']} if p.get('model') else {})
            if p.get('history') or p.get('seed_files'):
                if any(sensitive(Path(path)) for path in p.get('seed_files',[])):raise PermissionError('Sensitive history attachment is not transferable')
                body['history']=p.get('history',[])
                body['history_attachments']=[self.api.upload(c['remote_id'],path) for path in p.get('seed_files',[])]
            p['body']=body;self.store.save_chat(c)
        # On ambiguous transport failure, retain exactly the same body and key across restart.
        j=self.api.call(BASE+c['remote_id']+'/turn',p['body'],key=p['key'])
        c=self.store.chat(self.cid);c.pop('pending_submission',None);c.pop('submission_attention',None);c['remote_job']=j['id'];c['status']=j['state'];self.store.save_chat(c)
    def legacy_start(self,task,files,resume):
        c=self.store.chat(self.cid)
        if not c.get('remote_id'):
            if resume:raise ValueError('No server chat to resume')
            body=self.create_body(c)
            r=self.api.call(BASE.rstrip('/'),body);c['remote_id']=r['id'];c['remote_cursor']=0;self.store.save_chat(c)
        paths=[]
        for path in files:
            if sensitive(Path(path)):raise PermissionError('Sensitive attachment is not transferable')
            paths.append(self.api.upload(c['remote_id'],path))
        c['status']='submitting';self.store.save_chat(c)
        config=self.chat_config or c
        body={'task':task or '', 'resume':resume,'attachments':paths}|self.turn_options(config)|({'model':config['model']} if config.get('model') else {})
        j=self.api.call(BASE+c['remote_id']+'/turn',body,key=uuid.uuid4().hex)
        c=self.store.chat(self.cid);c['remote_job']=j['id'];c['status']=j['state'];self.store.save_chat(c)
        return self.watch()
    def watch(self):
        self.recover();c=self.store.chat(self.cid);route=BASE+c['remote_id'];decisions={};uncertain=set();sent=set();cap=self.capabilities()
        def consume(snap):
            d=self.store.sync_remote(self.cid,snap);a=snap.get('approval')
            if a:
                aid=a['id']
                if aid not in sent:
                    if aid not in decisions:
                        try:yes=self.approve(a['type'],a['detail'])
                        except TimeoutError as error:raise RuntimeError('Operator decision was not received') from error
                        if self.stop.is_set():return d
                        decisions[aid]=bool(yes)
                    if self.stop.is_set():return d
                    try:self.api.call(route+'/approval',{'id':aid,'approve':decisions[aid]})
                    except (OSError,IncompleteRead):
                        uncertain.add(aid)
                        raise
                    except ApiError as error:
                        if error.status!=404 or aid not in uncertain:
                            if error.status in (408,429,500,502,503,504):uncertain.add(aid)
                            raise
                    sent.add(aid)
                return d|{'status':'queued'}
            return d
        active=('running','queued','submitting','disconnected','stop_requested')
        retries=0
        compact='&compact=1' if cap.get('compact_events') else ''
        def watch_page(cursor):
            nonlocal retries
            if cap.get('event_stream')=='ndjson':
                received=False
                with self.api.request(route+'/events?after='+str(cursor)+'&stream=1'+compact,timeout=20) as response:
                    for raw in response:
                        if self.stop.is_set():return 'detached'
                        if not raw.endswith(b'\n'):raise IncompleteRead(raw)
                        frame=json.loads(raw)
                        if frame.get('type')=='error':raise RuntimeError(frame['error'])
                        snap=frame['snapshot'];d=consume(snap)
                        received=True;retries=0
                        if not snap['events'] and d['status'] not in active:return d['status']
                if not received:raise ConnectionError('Empty server event stream')
                return None
            try:snap=self.api.call(route+'/events?after='+str(cursor)+'&wait=5'+compact,timeout=15)
            except RuntimeError as e:
                if 'Unknown desktop endpoint' not in str(e):raise
                snap=self.api.call(route+'?after='+str(cursor),timeout=15)
            d=consume(snap)
            retries=0
            if snap['cursor']!=cursor:return None
            if d['status'] not in active:return d['status']
            if not snap.get('turns'):return 'idle'
            self.stop.wait(.5)
        while not self.stop.is_set():
            cursor=self.store.chat(self.cid).get('remote_cursor',0)
            try:
                status=watch_page(cursor)
                if status is not None:return status
            except (OSError,IncompleteRead,ApiError) as error:
                if isinstance(error,ApiError) and error.status not in (408,429,500,502,503,504):raise
                if retries>=3:raise
                retries+=1
                if self.stop.wait(min(8,2**(retries-1))):return 'detached'
        return 'detached'
