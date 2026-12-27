import json, re, time, uuid
from pathlib import Path
from .config import ROOT, atomic
from .locking import lease

def new_id(): return time.strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:8]
class Session:
    def __init__(self,name=None,project=None,mode=None):
        self.name=name or new_id()
        if not re.fullmatch(r'[\w-]{1,100}',self.name): raise ValueError('Invalid session ID')
        self.path=ROOT/'sessions'/(self.name+'.json')
        self.lock=self.path.with_suffix('.lock')
        if self.path.exists():
            self.data=json.loads(self.path.read_text(encoding='utf-8-sig'))
            self.data.setdefault('mode','professional'); self.data.setdefault('goal',''); self.data.setdefault('status','idle'); self.data.setdefault('pending',None); self.data.setdefault('notes',[])
        else:
            default=ROOT/'work'/self.name; default.mkdir(parents=True,exist_ok=True)
            self.data={'project':str(default),'mode':mode or 'professional','messages':[],'goal':'','status':'idle','pending':None,'notes':[]}
        # Legacy interactive history has no stable tool IDs. Preserve as separate file; start fresh protocol history.
        if any(m.get('role')=='tool' and not m.get('tool_call_id') or any(not x.get('id') for x in m.get('tool_calls',[])) for m in self.data.get('messages',[])):
            raise ValueError('Session uses an incompatible old tool protocol. Start a new session; existing history is unchanged.')
        if project:
            p=Path(project).expanduser().resolve(strict=True)
            if self.data.get('messages') and p != Path(self.data['project']).resolve(): raise ValueError('Cannot change workspace of existing conversation; use a new session')
            if not p.is_dir(): raise ValueError('Project must be directory')
            self.data['project']=str(p)
        if mode: self.data['mode']=mode
    def save(self): atomic(self.path,self.data)
    def event(self,kind,**fields):
        path=self.path.with_suffix('.jsonl'); path.parent.mkdir(parents=True,exist_ok=True)
        with path.open('a',encoding='utf-8') as f: f.write(json.dumps({'at':time.time(),'event':kind,**fields},ensure_ascii=False)+'\n')
    def memory_sources(self):
        # Never share memory across device owners, project roots or execution contours.
        scope=self.data.get('memory_scope')
        if not scope:return []
        result=[]
        for p in self.path.parent.glob('*.json'):
            if p==self.path:continue
            try:
                if p.stat().st_size>64*1024*1024:continue
                d=json.loads(p.read_text(encoding='utf-8-sig'))
                if d.get('memory_scope')==scope and d.get('project')==self.data.get('project'):result.extend(d.get('task_memory',[]))
            except (OSError,ValueError):continue
        return result
    def recover(self):
        from .turn_core import recover_session
        return recover_session(self)
