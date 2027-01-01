"""One-shot client tool dispatch. No automatic replay after disconnect."""
import copy, threading, time, uuid
LOCAL_TOOLS={'read_file','list_dir','search_files','write_file','replace_text','git_diff','run_powershell'}
class Bridge:
    def __init__(self, timeout=1000):
        self.cv=threading.Condition(); self.pending={}; self.timeout=timeout
    def request(self,owner,chat,name,args,stop=lambda:False):
        if name not in LOCAL_TOOLS: raise PermissionError('Tool not allowed on client')
        ident=uuid.uuid4().hex; item={'id':ident,'owner':owner,'chat':chat,'name':name,'args':copy.deepcopy(args),'claimed':False,'result':None}
        with self.cv:
            self.pending[ident]=item; deadline=time.monotonic()+self.timeout; claim_deadline=time.monotonic()+20
            try:
                while item['result'] is None and not stop() and time.monotonic()<deadline and (item['claimed'] or time.monotonic()<claim_deadline): self.cv.wait(1)
                if item['result'] is None: raise TimeoutError('Client unavailable or stopped; side effect may have occurred. Inspect state; do not replay automatically.')
                return item['result']
            finally: self.pending.pop(ident,None)
    def claim(self,owner,chat):
        with self.cv:
            for i in self.pending.values():
                if i['owner']==owner and i['chat']==chat and not i['claimed']:
                    i['claimed']=True; return {k:copy.deepcopy(i[k]) for k in ('id','chat','name','args')}
    def complete(self,owner,ident,result):
        if not isinstance(result,str) or len(result)>24000: raise ValueError('Invalid tool result')
        with self.cv:
            i=self.pending.get(ident)
            if not i or i['owner']!=owner or not i['claimed'] or i['result'] is not None: raise KeyError('Tool request expired or belongs to another device')
            i['result']=result; self.cv.notify_all()
