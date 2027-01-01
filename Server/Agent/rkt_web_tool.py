"""
title: RKT Web
version: 1.1.0
description: Authorized public web search and fetch.
"""
import os,sys
from pathlib import Path
root=Path(os.environ.get('RKT_AGENT_ROOT',Path(__file__).resolve().parent)).resolve()
if str(root) not in sys.path:sys.path.insert(0,str(root))
from rkt_agent.web import Tools as Web
from rkt_agent.webui import authorize
from rkt_agent.config import load
class Tools:
    async def read_web_page(self,url:str,__user__:dict=None)->str:
        """Fetch a public web page."""
        authorize(load(),__user__); return await Web().read_web_page(url)
    async def search_web(self,query:str,__user__:dict=None)->str:
        """Search public web."""
        authorize(load(),__user__); return await Web().search_web(query)
