"""
title: RKT Media
author: RKT
version: 1.1.0
description: Qwen Image 2.1 / Turbo, Wan and TTS through shared RKT runtime.
"""
import os,sys
from pathlib import Path
root=Path(os.environ.get('RKT_AGENT_ROOT',Path(__file__).resolve().parent)).resolve()
if str(root) not in sys.path:sys.path.insert(0,str(root))
from rkt_agent.webui import media_call
from rkt_agent.publish import publish_file
class Tools:
    async def generate_image(self,prompt:str,negative_prompt:str='',width:int=1024,height:int=1024,quality:str='quality',__user__:dict=None,__request__=None,__metadata__:dict=None,__event_emitter__=None)->str:
        """Generate an image using Qwen Image 2.1 or Turbo (quality='fast')."""
        return await media_call('fast' if quality=='fast' else 'quality','create',{'prompt':prompt,'negative':negative_prompt,'width':width,'height':height},__user__,emitter=__event_emitter__)
    async def edit_image(self,prompt:str,width:int=1024,height:int=1024,quality:str='quality',__files__:list=None,__user__:dict=None,__messages__:list=None,__event_emitter__=None)->str:
        """Edit an attached image using Qwen Image 2.1 / Turbo."""
        last=next((m for m in reversed(__messages__ or []) if m.get('role')=='user'),{})
        return await media_call('fast' if quality=='fast' else 'quality','edit',{'prompt':prompt,'width':width,'height':height},__user__,__files__,last.get('content'),__event_emitter__)
    async def animate_photo(self,scenario:str,seconds:int=5,quality:str='fast',__files__:list=None,__user__:dict=None,__event_emitter__=None,__request__=None,__metadata__:dict=None,__messages__:list=None)->str:
        """Animate an attached photo using Wan, 5–15 seconds."""
        last=next((m for m in reversed(__messages__ or []) if m.get('role')=='user'),{})
        return await media_call('fast' if quality=='fast' else 'quality','animate',{'prompt':scenario,'seconds':seconds},__user__,__files__,last.get('content'),__event_emitter__)
    async def synthesize_speech(self,text:str,voice_description:str='',__user__:dict=None,__event_emitter__=None)->str:
        """Use configured local TTS and return a private audio link."""
        return await media_call('quality','speech',{'text':text,'voice':voice_description},__user__,emitter=__event_emitter__)
