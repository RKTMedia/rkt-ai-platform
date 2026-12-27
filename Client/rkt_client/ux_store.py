"""Presentation state lives separately from agent checkpoints; workers cannot overwrite it."""
import json, time, uuid, shutil, sqlite3
from collections import Counter
from pathlib import Path

TERMINAL={'idle','done','responded','paused','failed','interrupted','cancelled','blocked','stopped'}
ACTIVE={'running','queued','submitting','disconnected','stop_requested'}
CONTEXT_REJECTION='Requested context exceeds server limit'

def rejected_chat_context(chat):
    pending=chat.get('pending_submission') or {}
    return (chat.get('submission_attention')==CONTEXT_REJECTION and bool(pending.get('create'))
            and not chat.get('remote_id') and not chat.get('remote_job') and 'body' not in pending)

class UXStore:
    def __init__(self,store):
        self.store=store; self.db=store.db; self.lock=store.lock; self._search_cache={}
        with self.lock,self.db:
            self.db.executescript('''CREATE TABLE IF NOT EXISTS ui_chats(chat TEXT PRIMARY KEY,data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS ui_queue(id TEXT PRIMARY KEY,chat TEXT NOT NULL,created REAL NOT NULL,state TEXT NOT NULL,data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS ui_queue_chat ON ui_queue(chat,state,created);''')
            # A new checklist claim is safe to return to the queue only if the
            # client never saved the handoff required before starting a tool.
            self.db.execute("""
                UPDATE ui_queue SET state=CASE
                    WHEN json_extract(data,'$.handoff_required')=1 AND EXISTS (
                        SELECT 1 FROM chats c WHERE c.id=ui_queue.chat
                        AND json_extract(c.data,'$.checklist_run') IS NOT ui_queue.id
                        AND json_type(c.data,'$.local_submission') IS NULL
                        AND json_extract(c.data,'$.status') IN ('idle','done','responded','paused')
                    )
                    THEN 'pending' ELSE 'attention' END,
                    data=json_remove(data,'$.handoff_required')
                WHERE state='dispatching'
            """)
            self.db.create_function('rkt_casefold',1,lambda v:str(v or '').casefold(),deterministic=True)
            self._fts=False
            try:
                first=self.db.execute("SELECT 1 FROM sqlite_master WHERE name='ui_search'").fetchone() is None
                self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS ui_search USING fts5(chat UNINDEXED, text, tokenize='trigram')")
                self.db.executescript("""CREATE TRIGGER IF NOT EXISTS ui_search_insert AFTER INSERT ON events BEGIN INSERT INTO ui_search(rowid,chat,text) VALUES(new.seq,new.chat,rkt_casefold(json_extract(new.data,'$.text'))); END;
                CREATE TRIGGER IF NOT EXISTS ui_search_delete AFTER DELETE ON events BEGIN DELETE FROM ui_search WHERE rowid=old.seq; END;
                CREATE TRIGGER IF NOT EXISTS ui_search_update AFTER UPDATE ON events BEGIN DELETE FROM ui_search WHERE rowid=old.seq; INSERT INTO ui_search(rowid,chat,text) VALUES(new.seq,new.chat,rkt_casefold(json_extract(new.data,'$.text'))); END;""")
                if first:self.db.execute("INSERT INTO ui_search(rowid,chat,text) SELECT seq,chat,rkt_casefold(json_extract(data,'$.text')) FROM events")
                self._fts=True
            except sqlite3.OperationalError:
                for name in ('ui_search_insert','ui_search_delete','ui_search_update'):self.db.execute('DROP TRIGGER IF EXISTS '+name)

    def get(self,cid):
        with self.lock:
            row=self.db.execute('SELECT data FROM ui_chats WHERE chat=?',(cid,)).fetchone()
            return json.loads(row[0]) if row else {}
    def update(self,cid,**fields):
        with self.lock,self.db:
            self.store.chat_summary(cid);d=self.get(cid)
            if all(d.get(k)==v for k,v in fields.items()):return d
            d.update(fields)
            self.db.execute('INSERT OR REPLACE INTO ui_chats VALUES(?,?)',(cid,json.dumps(d,ensure_ascii=False)));return d
    def list(self,sid=None,query='',archived=False,compute=None):
        q=query.strip().casefold();result=[]
        with self.lock:
            sql="SELECT json_remove(c.data,'$.messages','$.task_memory','$.notes','$.context_compaction','$.task_state','$.attachments_index'),u.data,COALESCE((SELECT max(seq) FROM events WHERE chat=c.id),0),c.updated FROM chats c LEFT JOIN ui_chats u ON u.chat=c.id"+(' WHERE c.space=?' if sid else '')+' ORDER BY c.updated DESC, c.rowid DESC'
            rows=self.db.execute(sql,(sid,) if sid else ()).fetchall()
            matches=None
            if q and self._fts and len(q)>=3:
                matches={r[0] for r in self.db.execute('SELECT DISTINCT chat FROM ui_search WHERE ui_search MATCH ?',('"'+q.replace('"','""')+'"',))}
            for raw,m,seq,updated in rows:
                c=json.loads(raw);meta=json.loads(m) if m else {};c.update(ui=meta,title=meta.get('title',c['title']),latest_seq=seq,updated=updated)
                if bool(meta.get('archived'))!=bool(archived) or compute and c.get('compute')!=compute:continue
                if q and q not in c['title'].casefold():
                    if matches is not None:
                        if c['id'] not in matches:continue
                    elif not any(q in str(json.loads(raw).get('text','')).casefold() for (raw,) in self.db.execute('SELECT data FROM events WHERE chat=?',(c['id'],))):continue
                result.append(c)
        return sorted(result,key=lambda c:not c['ui'].get('pinned',False))
    def latest_seq(self,cid):
        with self.lock:return self.db.execute('SELECT COALESCE(MAX(seq),0) FROM events WHERE chat=?',(cid,)).fetchone()[0]
    def draft(self,cid,text,files):
        return self.update(cid,draft=text,files=list(files))
    def restore_context_rejection(self,cid,context,execution=None):
        with self.lock,self.db:
            chat=self.store.chat(cid)
            if not rejected_chat_context(chat):
                raise ValueError('Не подтверждено, что запрос был отклонён до создания чата')
            pending=chat['pending_submission']
            view=self.get(cid)
            if (view.get('draft') and view['draft']!=pending['task']
                    or view.get('files') and view['files']!=pending['files']):
                raise ValueError('Сохраните текущий черновик отдельно: он отличается от отклонённого запроса')
            view.update(draft=pending['task'],files=pending['files'])
            chat.pop('pending_submission')
            chat.pop('submission_attention')
            chat.update(context=context,status='idle')
            if execution is not None:
                chat.update(execution=execution,server_project='')
            self.db.execute('INSERT OR REPLACE INTO ui_chats VALUES(?,?)',(cid,json.dumps(view,ensure_ascii=False)))
            self.db.execute('UPDATE chats SET data=?,updated=? WHERE id=?',(json.dumps(chat,ensure_ascii=False),time.time(),cid))
        self.store.changed(cid)
        return view
    def export(self,cid,path):
        from .portable import clean
        c=self.store.chat(cid);title=self.get(cid).get('title',c['title']);lines=['# '+clean(title),'', 'Mode: '+c['mode']+' | Execution: '+c.get('execution','client'), '']
        cursor=0
        while True:
            page=self.store.events(cid,cursor)
            if not page:break
            for cursor,e in page:
                if e['kind'] not in ('user','answer','text','tool_start','tool_result','terminal','activity','artifact','tool_evidence'):continue
                lines.append('## '+e['kind']+' · '+time.strftime('%Y-%m-%d %H:%M:%S',time.localtime(e.get('at',0))))
                lines.append(clean(str(e.get('text') or e.get('detail') or e.get('name') or e.get('evidence') or e.get('status') or ''),64000));lines.append('')
        Path(path).write_text('\n'.join(lines),encoding='utf-8')
    def delete(self,cid):
        with self.lock,self.db:
            c=self.store.chat(cid)
            if c.get('status') in ACTIVE or c.get('pending_submission') or self.queued(cid):raise ValueError('Chat has active or unresolved work')
            for table,column in [('events','chat'),('directions','chat'),('ui_queue','chat'),('ui_chats','chat'),('chats','id')]:self.db.execute('DELETE FROM '+table+' WHERE '+column+'=?',(cid,))
        # Only private copies, never user project originals.
        for folder in ('attachments','queued-attachments'):
            shutil.rmtree(self.store.path.parent/folder/cid,ignore_errors=True)
    def clear_local_chats_and_projects(self):
        chats=self.store.chats()
        if any(c.get('status') in ACTIVE or c.get('pending_submission') for c in chats):
            raise ValueError('Нельзя удалить историю, пока есть выполняющийся или неотправленный запрос')
        ids=[c['id'] for c in chats]
        for folder_name in ('attachments','queued-attachments'):
            root=(self.store.path.parent/folder_name).resolve()
            for cid in ids:
                if Path(cid).name!=cid:raise ValueError('Некорректный идентификатор чата')
                folder=root/cid
                if folder.exists():
                    if folder.resolve().parent!=root:raise ValueError('Папка вложений вышла за пределы данных клиента')
                    shutil.rmtree(folder)
        with self.lock,self.db:
            self.db.execute('DELETE FROM ui_queue')
            self.db.execute('DELETE FROM ui_chats')
            self.db.execute('DELETE FROM events')
            self.db.execute('DELETE FROM directions')
            self.db.execute('DELETE FROM chats')
            projects=self.db.execute('SELECT count(*) FROM projects').fetchone()[0]
            self.db.execute('DELETE FROM projects')
        return {'chats':len(ids),'projects':projects}
    def enqueue(self,cid,text,files):
        from .store import validate_attachment
        from .portable import clean
        chat=self.store.chat(cid)
        text=clean(text,64000).strip()
        if not text:raise ValueError('Введите сообщение')
        ident=uuid.uuid4().hex;folder=self.store.path.parent/'queued-attachments'/cid/ident;paths=[]
        try:
            for i,value in enumerate(files):
                p=validate_attachment(value,chat['mode']=='assistant' and not chat.get('media_model'))
                target=folder/(str(i)+'-'+p.name);target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(p,target);paths.append(str(target))
            with self.lock,self.db:self.db.execute('INSERT INTO ui_queue VALUES(?,?,?,?,?)',(ident,cid,time.time(),'pending',json.dumps({'text':text,'files':paths},ensure_ascii=False)))
        except BaseException:shutil.rmtree(folder,ignore_errors=True);raise
        return ident
    def enqueue_checklist(self,cid,items):
        from .checklist_queue import dependency_graph, graph_key, key, prompt
        pending=[item for item in items if not item['checked']]
        counts=Counter(map(key,items))
        for item in pending:
            if counts[key(item)]!=1:
                raise ValueError('Повторяющийся пункт в одном разделе: '+item['title'])
        with self.lock,self.db:
            self.store.chat_summary(cid)
            current=[row for row in self.queued(cid) if row.get('checklist')]
            existing={key(row['checklist']) for row in current}
            explicit={graph_key(row['checklist']):row for row in current if row['checklist'].get('node')}
            rows=[]
            updates=[]
            now=time.time()
            for item in pending:
                if key(item) in existing:
                    continue
                data={'text':prompt(item),'files':[],'checklist':item}
                old=explicit.get(graph_key(item))
                if old:
                    last=old['checklist']
                    if old['state']!='pending' or old.get('checkpoint'):
                        raise ValueError('Нельзя заменить пункт с активным или незавершённым исполнением: '+last['title'])
                    updates.append((json.dumps(data,ensure_ascii=False),old['id'],cid))
                else:
                    rows.append((uuid.uuid4().hex,cid,now,'pending',json.dumps(data,ensure_ascii=False)))
            if updates:
                replaced={ident for _,ident,_ in updates}
                imported={graph_key(item) for item in items if item.get('node')}
                overlays={row['checklist']['node']:row['queue_after'] for row in current
                          if row['id'] not in replaced and row.get('queue_after')
                          and graph_key(row['checklist']) in imported}
                dependency_graph(items,overlays)
                self.db.executemany("UPDATE ui_queue SET data=? WHERE id=? AND chat=? AND state='pending'",updates)
            self.db.executemany('INSERT INTO ui_queue VALUES(?,?,?,?,?)',rows)
        return len(rows)+len(updates)

    def armed_checklists(self):
        with self.lock:
            return {cid for (cid,) in self.db.execute("""
                SELECT DISTINCT q.chat FROM ui_queue q JOIN ui_chats u ON u.chat=q.chat
                WHERE q.state IN ('pending','attention') AND json_type(q.data,'$.checklist')='object'
                      AND json_extract(u.data,'$.checklist_armed')=1
            """)}

    def checklist_rows(self,cid,item):
        source = item.get('checklist', {})
        return [row for row in self.queued(cid) if (identity := row.get('checklist', {})).get('node')
                and (identity['root'],identity['file']) == (source.get('root'),source.get('file'))]

    def checklist_graph(self,cid,item):
        from .checklist_queue import project_root, read_checklist
        source = item.get('checklist', {})
        if not source.get('node'):
            return {}
        chat = self.store.chat(cid)
        try:
            root = project_root(chat,self.store.space(chat['space']))
            if Path(source['root']) != root:
                return {}
            items = read_checklist(root,source['file'])
        except (OSError,ValueError):
            return {}
        rows = {row['checklist']['node']:row for row in self.checklist_rows(cid,item)}
        ordered = sorted((entry for entry in items if entry.get('node')),
                         key=lambda entry: (entry['node'] != source['node'],entry['checked']))
        nodes = []
        for entry in ordered[:12]:
            node = entry['node']
            row = rows.get(node,{})
            nodes.append({'id':node,'after':sorted(set(entry['after'])|set(row.get('queue_after',[]))),
                          'state':'done' if entry['checked'] else row.get('state','not_queued'),
                          'priority':row.get('queue_priority',0)})
        return {'nodes':nodes,'total_nodes':len(ordered)}

    def apply_checklist_decision(self,cid,item,decision):
        from .checklist_queue import dependency_graph, locate, project_root, read_checklist
        change = decision.get('queue')
        if decision.get('action') not in ('reorder','defer') or not isinstance(change,dict):
            return False
        if change.keys()-{'node','after','priority'}:
            raise ValueError('Неизвестное поле решения Supervisor для очереди')
        node, after, priority = change.get('node'), change.get('after',[]), change.get('priority')
        if (not isinstance(node,str) or not isinstance(after,list) or len(after)>16 or
                any(not isinstance(ref,str) for ref in after) or
                (priority is not None and (type(priority) is not int or not -10<=priority<=10))):
            raise ValueError('Некорректное решение Supervisor о зависимостях или приоритете')
        if not after and priority is None:
            return False
        with self.lock,self.db:
            rows = self.checklist_rows(cid,item)
            source = next((row for row in rows if row['id']==item['id']),None)
            target = next((row for row in rows if row['checklist']['node']==node),None)
            if (not source or not target or source['state'] not in ('dispatching','attention') or
                    (target['state']=='dispatching' and target['id']!=source['id'])):
                return False
            chat = self.store.chat(cid)
            if chat.get('checklist_run') != source['id'] or chat.get('pending'):
                return False
            root = project_root(chat,self.store.space(chat['space']))
            identity = target['checklist']
            if Path(identity['root']) != root:
                raise ValueError('Проект чата изменился')
            items = read_checklist(root,identity['file'])
            current = locate(items,identity)
            if current['checked']:
                return False
            overlays = {row['checklist']['node']:row['queue_after'] for row in rows if row.get('queue_after')}
            new_after = sorted(set(overlays.get(node,[]))|set(after))
            if len(new_after)>16:
                raise ValueError('Слишком много дополнительных зависимостей')
            overlays[node] = new_after
            dependency_graph(items,overlays)
            new_priority = target.get('queue_priority',0) if priority is None else priority
            if (new_after,new_priority)==(target.get('queue_after',[]),target.get('queue_priority',0)):
                return False
            changed=self.db.execute('''UPDATE ui_queue SET data=json_set(data,'$.queue_after',json(?),'$.queue_priority',?)
                                      WHERE chat=? AND id=? AND state=?''',
                                    (json.dumps(new_after),new_priority,cid,target['id'],target['state'])).rowcount
            return bool(changed)

    def queued(self,cid):
        with self.lock:return [{'id':i,'state':s,**json.loads(d)} for i,s,d in self.db.execute("SELECT id,state,data FROM ui_queue WHERE chat=? AND state IN ('pending','dispatching','attention') ORDER BY created,rowid",(cid,))]
    def claim(self,cid,ident=None,retry=False):
        with self.lock,self.db:
            rows=self.queued(cid)
            r=next((x for x in rows if x['id']==ident),None) if ident else (rows[0] if rows else None)
            if not r or r['state']!=('attention' if retry else 'pending') or any(x['state']=='dispatching' for x in rows):return None
            handoff_required=int(bool(r.get('checklist')) and not retry)
            changed=self.db.execute("""
                UPDATE ui_queue SET state='dispatching',
                    data=json_set(data,'$.handoff_required',?)
                WHERE id=? AND chat=? AND state=?
                  AND NOT EXISTS (SELECT 1 FROM ui_queue WHERE chat=? AND state='dispatching')
            """,(handoff_required,r['id'],cid,r['state'],cid)).rowcount
            return r if changed else None
    def finish_queue(self,cid,ident,state,notice='',checkpoint=None):
        if state not in ('sent','pending','attention','cancelled'):raise ValueError('Invalid queue state')
        with self.lock,self.db:
            self.db.execute("UPDATE ui_queue SET state=?,data=json_set(json_remove(data,'$.handoff_required'),'$.notice',?) WHERE id=? AND chat=?",
                            (state,notice,ident,cid))
            if checkpoint is not None:
                self.db.execute("UPDATE ui_queue SET data=json_set(data,'$.checkpoint',json(?)) WHERE id=? AND chat=?",
                                (json.dumps(checkpoint,ensure_ascii=False),ident,cid))
        if state in ('sent','cancelled'):shutil.rmtree(self.store.path.parent/'queued-attachments'/cid/ident,ignore_errors=True)
    def cancel_queue(self,cid,ident):
        with self.lock:
            if not any(r['id']==ident and r['state'] in ('pending','attention') for r in self.queued(cid)):raise ValueError('Message is already being dispatched')
            self.finish_queue(cid,ident,'cancelled')
