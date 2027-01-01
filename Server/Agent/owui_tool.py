"""
title: RKT Studio
author: RKT
version: 1.1.0
description: Shared RKT coding, video and knowledge-base tools.
"""
import os,sys,asyncio
from pathlib import Path
root=Path(os.environ.get('RKT_AGENT_ROOT',Path(__file__).resolve().parent)).resolve()
if str(root) not in sys.path:sys.path.insert(0,str(root))
from rkt_agent.webui import task,media_call,kb_search
class Tools:
    async def generate_video_from_photo(self,scenario:str='',seconds:int=10,quality:str='standard',__files__:list=None,__event_emitter__=None,__request__=None,__user__:dict=None)->str:
        """Animate an owned attached photo using Wan. Describe motion explicitly."""
        return await media_call('fast' if quality=='fast' else 'quality','animate',{'prompt':scenario,'seconds':seconds},__user__,__files__,emitter=__event_emitter__)
    async def run_coding_agent(self,task:str,max_steps:int=160,__event_emitter__=None,__user__:dict=None)->str:
        """Run the shared professional agent in a private WebUI workspace; shell requires separate host authorization."""
        from rkt_agent.webui import task as run
        return await run('professional',task,__user__,emitter=__event_emitter__,max_steps=max_steps)
    async def search_knowledge_base(self,query:str,subdir:str='',__user__:dict=None)->str:
        """Search the local read-only RKT knowledge base."""
        return await asyncio.to_thread(kb_search,query,subdir,__user__)
