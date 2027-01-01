"""Operator-only registration: validate Comfy API graph and explicit parameter map."""
import argparse,json,re
from pathlib import Path
from .config import ROOT,atomic

def register(name,graph,mapping,research=False):
    if not re.fullmatch(r'[a-z0-9-]+',name): raise ValueError('Invalid workflow ID')
    if not isinstance(graph,dict) or not graph or any(not isinstance(n,dict) or 'class_type' not in n or not isinstance(n.get('inputs'),dict) for n in graph.values()): raise ValueError('Export API format, not UI graph')
    if not isinstance(mapping,dict) or not mapping.get('prompt') or not mapping.get('prefix'): raise ValueError('Map prompt and output prefix')
    for key,targets in mapping.items():
        if not isinstance(targets,list) or not targets: raise ValueError('Mapping list required')
        for node,field in targets:
            if node not in graph or field not in graph[node]['inputs']: raise ValueError(f'Bad mapping {node}.{field}')
    if name.endswith('-edit') and not mapping.get('reference'): raise ValueError('Edit requires reference mapping')
    path=ROOT/'workflows'/(name+'.json')
    if path.exists(): raise FileExistsError('Refusing to overwrite: '+str(path))
    atomic(path,{'research_only':research,'graph':graph,'map':mapping}); return path

def main():
    p=argparse.ArgumentParser(); p.add_argument('name'); p.add_argument('graph'); p.add_argument('mapping'); p.add_argument('--research',action='store_true'); a=p.parse_args()
    print(register(a.name,json.loads(Path(a.graph).read_text(encoding='utf-8-sig')),json.loads(Path(a.mapping).read_text(encoding='utf-8-sig')),a.research))
if __name__=='__main__': main()
