"""Operator worktree management using the selected local repository only."""
import os,re,subprocess
from pathlib import Path
from .pro_tools import env_for,clean

def run(root,*args):
    p=subprocess.run(['git','-c','core.hooksPath='+os.devnull,'--no-pager',*args],cwd=root,env=env_for(),capture_output=True,timeout=60,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if p.returncode:raise RuntimeError(clean(p.stderr.decode('utf-8','replace') or p.stdout.decode('utf-8','replace')))
    return p.stdout.decode('utf-8','replace')

def list_trees(root):
    root=Path(root).resolve(strict=True);rows=[]
    # NUL-delimited porcelain supports spaces and quoted paths.
    raw=run(root,'worktree','list','--porcelain','-z')
    row={}
    for entry in raw.split('\0'):
        if not entry:
            if row:rows.append(row);row={}
            continue
        key,_,value=entry.partition(' ');row[key]=value or True
    if row:rows.append(row)
    return rows

def managed_path(root,name):
    root=Path(root).resolve(strict=True)
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,80}',name) or name in ('.','..'):raise ValueError('Некорректное имя рабочего дерева')
    base=root/'.rkt-worktrees';p=(base/name).resolve()
    if base.resolve()!=base or p.parent!=base:raise ValueError('Дерево должно находиться в .rkt-worktrees')
    return p

def create(root,name,branch):
    p=managed_path(root,name)
    if p.exists():raise FileExistsError(str(p))
    if not branch or branch.startswith('-'):raise ValueError('Укажите новую ветку')
    run(root,'check-ref-format','--branch',branch);p.parent.mkdir(exist_ok=True)
    return run(root,'worktree','add','-b',branch,str(p))

def remove(root,path):
    p=Path(path).resolve(strict=True);expected=managed_path(root,p.name)
    if p!=expected or not any(Path(x['worktree']).resolve()==p for x in list_trees(root)):raise ValueError('Выберите зарегистрированное локальное дерево .rkt-worktrees')
    return run(root,'worktree','remove',str(p)) # never force, preserves dirty trees

def inspect(root,path):
    p=Path(path).resolve(strict=True);r=Path(root).resolve(strict=True)
    if p!=r and p!=managed_path(r,p.name):raise ValueError('Дерево вне управляемого проекта')
    if not any(Path(x['worktree']).resolve()==p for x in list_trees(r)):raise ValueError('Дерево не зарегистрировано')
    return clean(run(p,'status','--short','--branch'),12000)
