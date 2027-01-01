"""Indexed durable job records. Import legacy JSON exactly once; retain files for compatibility.
Queue's condition protects live mutable records; completed payloads are read on demand.
"""
import json, sqlite3, re, threading
from pathlib import Path
from contextlib import closing
from collections.abc import Mapping

LIVE=('queued','running','paused','stop_requested')

class JobStore(Mapping):
    def __init__(self,root):
        self._committed={}
        self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True)
        self.path=self.root.parent/(self.root.name+'-jobs.sqlite3');self.lock=threading.RLock();self.live={}
        with closing(self.connect()) as db,db:
            db.executescript('''CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,state TEXT NOT NULL,operation TEXT NOT NULL,created REAL NOT NULL,owner TEXT,request_owner TEXT,request_key TEXT,chat TEXT,lane TEXT NOT NULL,started REAL,finished REAL,data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS jobs_state_created ON jobs(state,created DESC);
            CREATE INDEX IF NOT EXISTS jobs_owner_created ON jobs(owner,created DESC);
            CREATE INDEX IF NOT EXISTS jobs_chat_latest ON jobs(chat,created DESC,id DESC);
            CREATE INDEX IF NOT EXISTS jobs_request ON jobs(request_owner,request_key);
            CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT);''')
            if not db.execute("SELECT 1 FROM metadata WHERE key='legacy_import_v1'").fetchone():
                for p in self.root.glob('*.json'):
                    try:
                        j=json.loads(p.read_text(encoding='utf-8-sig'))
                        if not isinstance(j,dict) or not re.fullmatch(r'[0-9a-f]{32}',j['id']) or p.stem!=j['id']:continue
                        self._write(db,j,replace=False)
                    except (OSError,ValueError,TypeError,KeyError):
                        import logging;logging.getLogger(__name__).exception('Unreadable legacy job: %s',p.name)
                db.execute("INSERT INTO metadata VALUES('legacy_import_v1','1')")
            for raw, in db.execute("SELECT data FROM jobs WHERE state IN ('queued','running','paused','stop_requested')").fetchall():
                j=json.loads(raw)
                if j['state'] in ('running','stop_requested'):
                    if j['state']=='running' and j['operation']=='desktop_chat':
                        j['restart_pending']=True
                    j.update(state='interrupted',error='Service restarted; inspect partial results before resubmitting');self._write(db,j)
                else:
                    self.live[j['id']]=j
                    self._committed[j['id']]=raw
    def connect(self):
        db=sqlite3.connect(self.path,timeout=15);db.execute('PRAGMA busy_timeout=15000');return db
    def _write(self,db,j,replace=True):
        from .operations import lane
        values=(j['id'],j['state'],j['operation'],j['created'],j.get('desktop_owner'),j.get('request_owner'),j.get('request_key'),j.get('params',{}).get('chat') if j['operation']=='desktop_chat' else None,lane(j),j.get('started'),j.get('finished'),json.dumps(j,ensure_ascii=False))
        db.execute(('INSERT OR REPLACE' if replace else 'INSERT OR IGNORE')+' INTO jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',values)
    def save(self,j):
        key=j['id']
        with self.lock:
            current=self.live.get(key)
            try:
                raw=json.dumps(j,ensure_ascii=False)
                with closing(self.connect()) as db,db:
                    self._write(db,j)
            except Exception:
                # Compatibility with existing callers editing a live record in place.
                if current is j:
                    current.clear()
                    current.update(json.loads(self._committed[key]))
                raise
            if current is not None and current is not j:
                current.clear()
                current.update(j)
            if j['state'] in LIVE:
                self.live[key]=current if current is not None else j
                self._committed[key]=raw
            else:
                self.live.pop(key,None)
                self._committed.pop(key,None)
    def __getitem__(self,k):
        if k in self.live:return self.live[k]
        with closing(self.connect()) as db:row=db.execute('SELECT data FROM jobs WHERE id=?',(k,)).fetchone()
        if row is None:raise KeyError(k)
        return json.loads(row[0])
    def __setitem__(self,k,j):
        if k!=j['id']:raise ValueError('Job identity mismatch')
        self.save(j)
    def __iter__(self):
        with closing(self.connect()) as db:return iter([r[0] for r in db.execute('SELECT id FROM jobs')])
    def __len__(self):
        with closing(self.connect()) as db:return db.execute('SELECT count(*) FROM jobs').fetchone()[0]
    def __contains__(self,k):
        if k in self.live:return True
        with closing(self.connect()) as db:return db.execute('SELECT 1 FROM jobs WHERE id=?',(k,)).fetchone() is not None
    def active(self):return list(self.live.values())
    def select(self,where='1',args=(),order='created DESC',limit=None,offset=0):
        sql='SELECT id,data FROM jobs WHERE '+where+' ORDER BY '+order
        if limit is not None:sql+=' LIMIT ? OFFSET ?';args=(*args,limit,offset)
        with closing(self.connect()) as db:rows=db.execute(sql,args).fetchall()
        return [self.live.get(i) or json.loads(raw) for i,raw in rows]
    def values(self):return self.select()
    def request(self,owner,key):
        rows=self.select('request_owner=? AND request_key=?',(owner,key),limit=1);return rows[0] if rows else None
    def for_chat(self,cid):
        return self.select('chat=?',(cid,),'created DESC,id DESC')

    def turn_page(self,cid,limit=1,offset=0):
        # The existing chat index bounds ordinary heartbeats to one latest row.
        # Archived payloads are not transferred into Python or decoded here.
        with closing(self.connect()) as db:
            rows=db.execute('''SELECT id,state,created,
                    coalesce(json_extract(data,'$.error'),''),
                    json_extract(data,'$.result.session_status')
                FROM jobs WHERE chat=? ORDER BY created DESC,id DESC LIMIT ? OFFSET ?''',
                (cid,min(100,max(1,limit)),max(0,offset))).fetchall()
        return [dict(id=i,state=s,created=c,error=e,session_status=status)
                for i,s,c,e,status in rows]

    def current_turns(self,cid):
        rows={row['id']:row for row in self.turn_page(cid)}
        for j in self.active():
            if j['operation']=='desktop_chat' and j.get('params',{}).get('chat')==cid:
                rows[j['id']]=dict(id=j['id'],state=j['state'],created=j['created'],
                    error=j.get('error',''),session_status=j.get('result',{}).get('session_status'))
        return sorted(rows.values(),key=lambda row:(row['created'],row['id']))

    def latest_chats(self):
        with closing(self.connect()) as db:
            rows=db.execute("SELECT id,data FROM (SELECT id,data,row_number() OVER (PARTITION BY chat ORDER BY created DESC,id) AS pos FROM jobs WHERE chat IS NOT NULL) WHERE pos=1").fetchall()
        return [self.live.get(i) or json.loads(raw) for i,raw in rows]
    def page(self,include_desktop,owner,state,limit,offset):
        parts=['1'];args=[]
        if not include_desktop:parts.append("operation!='desktop_chat'")
        if owner is not None:parts.append('owner=?');args.append(owner)
        if state:parts.append('state=?');args.append(state)
        where=' AND '.join(parts)
        with closing(self.connect()) as db:total=db.execute('SELECT count(*) FROM jobs WHERE '+where,args).fetchone()[0]
        return self.select(where,tuple(args),"CASE state WHEN 'running' THEN 0 WHEN 'stop_requested' THEN 0 WHEN 'queued' THEN 1 WHEN 'paused' THEN 1 ELSE 2 END, created DESC,id",limit,offset),total
    def stats(self):
        with closing(self.connect()) as db:
            count,failed,wait,run=db.execute("SELECT count(*),sum(state='failed'),avg(max(0,started-created)),avg(max(0,finished-started)) FROM jobs WHERE started IS NOT NULL AND finished IS NOT NULL").fetchone()
        return {'finished':count,'failed':failed or 0,'avg_queue_seconds':round(wait,2) if wait is not None else None,'avg_run_seconds':round(run,2) if run is not None else None}
