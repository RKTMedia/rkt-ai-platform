"""Read-only MCP stdio endpoint for Codex/Claude and other local MCP clients.
The operator supplies exact root; no credentials, arbitrary shell, network or job execution.
"""
import argparse,json,sys
from pathlib import Path
from . import infra
from .pro_tools import clean
TOOLS=[{'name':'project_read','description':'Read selected project source by line, excluding secrets and linked paths.','inputSchema':{'type':'object','properties':{'path':{'type':'string'},'line':{'type':'integer'}},'required':['path'],'additionalProperties':False}},{'name':'project_list','description':'List nonsecret entries in selected project directory.','inputSchema':{'type':'object','properties':{'path':{'type':'string'}},'additionalProperties':False}},{'name':'project_rules','description':'Applicable AGENTS.md as reference only.','inputSchema':{'type':'object','properties':{'path':{'type':'string'}},'additionalProperties':False}}]

def serve(root,inp=None,out=None):
    root=Path(root).resolve(strict=True)
    if not root.is_dir() or root==Path(root.anchor):raise ValueError('Select specific project directory')
    inp=inp or sys.stdin.buffer;out=out or sys.stdout.buffer;initialized=False;ready=False
    def reply(ident,result=None,error=None):
        value={'jsonrpc':'2.0','id':ident};value.update({'error':error} if error else {'result':result});out.write((json.dumps(value,ensure_ascii=False)+'\n').encode());out.flush()
    while True:
        raw=inp.readline(1024*1024+1)
        if not raw:return
        if len(raw)>1024*1024:return
        try:m=json.loads(raw);method=m.get('method');p=m.get('params',{});ident=m.get('id');has_id='id' in m
        except (ValueError,AttributeError):reply(None,error={'code':-32700,'message':'Parse error'});continue
        if not isinstance(p,dict):
            if has_id:reply(ident,error={'code':-32602,'message':'Invalid params'})
            continue
        if method=='notifications/initialized' and not has_id:ready=initialized;continue
        if not has_id:continue
        try:
            if method=='initialize':
                revision=p.get('protocolVersion');revision=revision if revision in ('2024-11-05','2025-03-26','2025-06-18','2025-11-25') else '2025-11-25';initialized=True
                reply(ident,{'protocolVersion':revision,'capabilities':{'tools':{'listChanged':False}},'serverInfo':{'name':'rkt-project','version':'2.6.0'}})
            elif method=='ping':reply(ident,{})
            elif not ready:reply(ident,error={'code':-32002,'message':'Not initialized'})
            elif method=='tools/list':reply(ident,{'tools':TOOLS})
            elif method=='tools/call':
                try:
                    name=p['name'];a=p.get('arguments',{});spec=next(x['inputSchema'] for x in TOOLS if x['name']==name)
                    if not isinstance(a,dict) or a.keys()-spec['properties'].keys() or not set(spec.get('required',[]))<=a.keys():raise ValueError('Invalid arguments')
                    for k,v in a.items():
                        if type(v) is not (int if k=='line' else str):raise ValueError('Invalid argument type')
                    path=infra.inside(root,a.get('path','.'),index=True)
                    if name=='project_read':
                        text=infra.file_text(path)
                        if text is None:raise ValueError('Unsupported file')
                        off=max(1,a.get('line',1));res='\n'.join(f'{i}: {s}' for i,s in enumerate(text.splitlines()[off-1:off+199],off))
                    elif name=='project_list':res='\n'.join(x.name for x in sorted(path.iterdir())[:300] if not infra.sensitive(x) and not infra.linked(x) and x.name.casefold() not in infra.SKIP)
                    else:res=infra.rule_text(root,path)
                    reply(ident,{'content':[{'type':'text','text':clean(res)}]})
                except Exception as e:reply(ident,{'isError':True,'content':[{'type':'text','text':clean(e)}]})
            else:reply(ident,error={'code':-32601,'message':'Method not found'})
        except Exception as e:reply(ident,error={'code':-32603,'message':clean(e,1000)})

if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--root',required=True);serve(ap.parse_args().root)
