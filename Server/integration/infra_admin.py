"""Local operator only. Manage source-backed project facts; no credential content."""
import argparse,json
from pathlib import Path
from .infra import Knowledge
from .config import ROOT

def main():
 p=argparse.ArgumentParser();p.add_argument('project');p.add_argument('--owner',help='Desktop device ID; omit for local CLI');p.add_argument('action',choices=['refresh','search','facts','put','delete']);p.add_argument('--query',default='');p.add_argument('--id');p.add_argument('--kind',default='note');p.add_argument('--subject');p.add_argument('--value');p.add_argument('--source');p.add_argument('--line',type=int,default=1);a=p.parse_args();root=Path(a.project).resolve(strict=True);scope='desktop:'+a.owner+':server:' if a.owner else 'local:'+str(root);k=Knowledge(root,ROOT/'runtime'/'knowledge',scope)
 if a.action=='refresh':r=k.refresh()
 elif a.action=='search':r=k.search(a.query)
 elif a.action=='facts':r=k.facts(a.query)
 elif a.action=='put':r=k.put_fact(a.kind,a.subject,a.value,a.source,a.line,a.id)
 else:
  if not a.id:p.error('--id required')
  k.delete_fact(a.id);r={'deleted':a.id}
 print(json.dumps(r,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
