"""
title: RKT Agent
version: 1.1.0
description: Three authorized RKT Agent profiles; shared local runtime.
"""
import os,sys
from pathlib import Path
class Pipe:
    def __init__(self): self.type='manifold'; self.name='RKT Agent: '
    def pipes(self): return [{'id':'professional','name':'Professional'},{'id':'quality','name':'Media Quality'},{'id':'fast','name':'Media Fast'}]
    async def pipe(self,body:dict,__user__:dict=None,__event_emitter__=None,__files__:list=None):
        root=Path(os.environ.get('RKT_AGENT_ROOT',Path(__file__).resolve().parents[1])).resolve()
        if str(root) not in sys.path:sys.path.insert(0,str(root))
        from rkt_agent.webui import task
        mode=str(body.get('model','')).split('.')[-1]
        if mode not in ('professional','quality','fast'):return 'Unknown RKT profile'
        last=next((m for m in reversed(body.get('messages',[])) if m.get('role')=='user'),{}); raw=last.get('content','')
        text=raw if isinstance(raw,str) else '\n'.join(str(p.get('text','')) for p in raw if isinstance(p,dict) and p.get('type')=='text')
        if not text.strip():return 'No task'
        try:return await task(mode,text,__user__,__files__,raw,__event_emitter__)
        except Exception as e:return 'RKT Agent: '+str(e)
