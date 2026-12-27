"""Local operator-owned professional tool registry. Never executes registered commands."""
import hashlib,json,os,tempfile,re
from pathlib import Path
# field types describe the existing professional tool configuration contract.
FIELDS={
 'mcp':{'transport':'str','argv':'list','url':'str','token_env':'str','tools':'list','timeout':'int','env_refs':'list'},
 'skills':{'path':'str'},
 'hooks':{'argv':'list','cwd':'str','stages':'list','on_tools':'list','timeout':'int','env_refs':'list'},
 'lsp':{'argv':'list','extensions':'list','language':'str','timeout':'int','env_refs':'list'},
 'browsers':{'cdp':'str','origins':'list','vision':'bool'},
 'terminals':{'argv':'list','cwd':'str','max_seconds':'int','env_refs':'list'},
 'scheduled':{'argv':'list','cwd':'str','min_interval':'int','timeout':'int','env_refs':'list'},
 'computer':{'enabled':'bool','vision':'bool'},
}

def load(path):
    p=Path(path);raw=p.read_bytes() if p.exists() else b'';data=json.loads(raw.decode('utf-8-sig')) if raw else {'projects':[]}
    if not isinstance(data,dict) or not isinstance(data.get('projects'),list):raise ValueError('Некорректный реестр')
    return data,hashlib.sha256(raw).hexdigest()

def save(path,data,digest):
    p=Path(path);current,actual=load(p)
    if actual!=digest:raise ValueError('Реестр изменён другой программой. Перечитайте его.')
    seen=set()
    for project in data['projects']:
        owner=project.get('owner');root=Path(project.get('root','')).resolve(strict=True)
        if not isinstance(owner,str) or not owner.strip() or not root.is_dir() or p.resolve().is_relative_to(root):raise ValueError('Укажите владельца и корень проекта; реестр должен находиться вне проекта')
        key=(owner,str(root))
        if key in seen:raise ValueError('Повторная запись проекта')
        seen.add(key)
    p.parent.mkdir(parents=True,exist_ok=True);fd,tmp=tempfile.mkstemp(dir=p.parent,prefix='.rkt-registry-')
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:json.dump(data,f,ensure_ascii=False,indent=2)
        os.replace(tmp,p)
    finally:Path(tmp).unlink(missing_ok=True)
    return load(p)[1]

def edit(project,group,name,values):
    if group not in FIELDS or not re.fullmatch(r'[\w.-]{1,100}',name):raise ValueError('Недопустимое имя инструмента')
    spec=dict(project.get(group,{}) if group=='computer' else project.get(group,{}).get(name,{}))
    for k,v in values.items():
        typ=FIELDS[group].get(k)
        if typ=='str':v=str(v).strip()
        elif typ=='list':
            v=json.loads(v) if isinstance(v,str) else v
            if not isinstance(v,list) or not all(isinstance(x,str) for x in v):raise ValueError(k+': требуется JSON-массив строк')
        elif typ=='int':
            if v in ('',None):spec.pop(k,None);continue
            v=int(v)
            if v<=0:raise ValueError(k+': положительное число')
        elif typ=='bool':v=bool(v)
        else:continue
        if v=='' or v==[]:spec.pop(k,None)
        else:spec[k]=v
    if group in ('hooks','lsp','terminals','scheduled') or group=='mcp' and spec.get('transport','stdio')=='stdio':
        argv=spec.get('argv',[])
        if not argv or not Path(argv[0]).is_absolute() or Path(argv[0]).suffix.lower() in ('.bat','.cmd'):raise ValueError('Укажите абсолютный путь к исполняемому файлу в argv')
    if group=='mcp' and spec.get('transport','stdio') not in ('stdio','streamable-http'):raise ValueError('MCP transport: stdio или streamable-http')
    if group=='mcp' and spec.get('transport')=='streamable-http' and not spec.get('url','').startswith('https://'):raise ValueError('MCP HTTP требует HTTPS')
    if group=='skills' and not spec.get('path'):raise ValueError('Укажите путь Skill')
    if group=='computer':project[group]=spec
    else:project.setdefault(group,{})[name]=spec
    return spec
