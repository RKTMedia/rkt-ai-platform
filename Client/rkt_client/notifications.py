"""Persistent local notification inbox; does not store raw commands or secrets."""
import time,uuid
class Inbox:
    def __init__(self,store):
        self.store=store;self.db=store.db;self.lock=store.lock
        with self.lock,self.db:self.db.execute('CREATE TABLE IF NOT EXISTS ui_notifications(id TEXT PRIMARY KEY, created REAL NOT NULL, chat TEXT, kind TEXT, text TEXT, seen INTEGER NOT NULL DEFAULT 0)')
    def add(self,kind,text,chat=None):
        from .portable import clean
        text=clean(str(text),1000);now=time.time()
        with self.lock,self.db:
            last=self.db.execute('SELECT id FROM ui_notifications WHERE kind=? AND text=? AND chat IS ? AND created>? ORDER BY created DESC LIMIT 1',(kind,text,chat,now-30)).fetchone()
            if last:return last[0]
            ident=uuid.uuid4().hex;self.db.execute('INSERT INTO ui_notifications VALUES(?,?,?,?,?,0)',(ident,now,chat,kind,text));return ident
    def list(self,limit=300):
        with self.lock:return [dict(zip(('id','created','chat','kind','text','seen'),r)) for r in self.db.execute('SELECT * FROM ui_notifications ORDER BY created DESC LIMIT ?',(min(1000,max(1,int(limit))),))]
    def count(self):
        with self.lock:return self.db.execute('SELECT count(*) FROM ui_notifications WHERE seen=0').fetchone()[0]
    def read(self,ident=None):
        with self.lock,self.db:
            if ident:self.db.execute('UPDATE ui_notifications SET seen=1 WHERE id=?',(ident,))
            else:self.db.execute('UPDATE ui_notifications SET seen=1')
