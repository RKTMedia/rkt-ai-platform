"""Bounded Git review. Mutations use freshly generated patches, never client-supplied patch bytes."""
from rkt_qt.language import text as _ui
import hashlib, os, re, subprocess
from pathlib import Path

MAX_DIFF=2_000_000

def run(root,*args,patch=None):
    env={k:v for k,v in os.environ.items() if not re.search(r'TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY|CREDENTIAL|^GIT_',k,re.I)}
    env.update(GIT_OPTIONAL_LOCKS='0',GIT_TERMINAL_PROMPT='0',GIT_LITERAL_PATHSPECS='1')
    p=subprocess.run(['git','-c','core.quotepath=false','--no-pager',*args],cwd=root,input=patch,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=30,env=env,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if p.returncode:raise ValueError(p.stderr.decode('utf-8','replace')[:2000] or 'Git: '+str(p.returncode))
    return p.stdout

def allowed(name):
    parts=Path(name).parts
    return not any(x.lower() in ('.git','.ssh','.secrets','secrets','credentials','id_rsa','id_ed25519') or x.lower().startswith('.env') or Path(x).suffix.lower() in ('.pem','.key','.pfx','.kdbx','.p12') for x in parts)

def redact(text):
    text=re.sub(r'(?i)(https?://)[^\s/@:]+:[^\s/@]+@',r'\1[REDACTED]@',text)
    if 'PRIVATE KEY-----' in text:return _ui('[Закрытый ключ: предпросмотр скрыт]')
    text=re.sub(r'(?i)\bBearer\s+[^\s"\']+', 'Bearer [REDACTED]',text)
    return re.sub(r'''(?im)(\b(?:password|passwd|secret|api[_-]?key|token|credential)\b[\s"']*[:=]\s*)(?:"[^"\n]*"|'[^'\n]*'|[^\s,;]+)''',r'\1[REDACTED]',text)

def source(root,kind):
    root=Path(root).resolve(strict=True);repo=Path(run(root,'rev-parse','--show-toplevel').decode().strip()).resolve(strict=True)
    if kind not in ('worktree','index'):raise ValueError(_ui('Неизвестный слой Git'))
    opts=['diff','--no-ext-diff','--no-textconv','--no-renames','--no-color']+(['--cached'] if kind=='index' else [])
    names=run(root,*opts,'--name-only','-z','--','.').decode('utf-8','strict').split('\0')
    result=[]; total=0
    if len(names)>501:raise ValueError(_ui('Слишком много изменённых файлов. Выберите более узкий проект.'))
    for name in filter(None,names):
        original=repo/name;target=original.resolve()
        if not target.is_relative_to(root) or not allowed(name) or not target.is_relative_to(repo) or original.is_symlink():continue
        raw=run(repo,*opts,'--',name)
        total+=len(raw)
        if total>MAX_DIFF:raise ValueError(_ui('Diff больше 2 МиБ. Выберите более узкий проект или используйте Git CLI.'))
        # Split at actual unified diff hunk markers; binary and structural changes are read-only.
        chunks=re.split(rb'(?m)(?=^@@ -\d)',raw);head=chunks[0]
        if len(chunks)<2:
            result.append({'id':hashlib.sha256(raw).hexdigest(),'file':name,'line':1,'patch':redact(raw.decode('utf-8','replace')),'editable':False,'raw':raw});continue
        editable=not any(marker in head for marker in (b'new file mode',b'deleted file mode',b'old mode',b'new mode',b'GIT binary patch',b'160000',b'120000')) and target.is_file() and not target.is_symlink()
        for chunk in chunks[1:]:
            patch=head+chunk;decoded=patch.decode('utf-8','replace');safe=redact(decoded);match=re.match(rb'@@ -\d+(?:,\d+)? \+(\d+)',chunk);line=int(match[1]) if match else 1
            result.append({'id':hashlib.sha256(kind.encode()+b'\0'+patch).hexdigest(),'file':name,'line':max(1,line),'patch':safe,'editable':editable and safe==decoded and '\ufffd' not in decoded,'raw':patch})
    return repo,result

def snapshot(root,kind='worktree'):
    repo,rows=source(root,kind)
    return {'branch':run(repo,'branch','--show-current').decode('utf-8','replace').strip() or 'detached HEAD','kind':kind,'hunks':[{k:v for k,v in row.items() if k!='raw'} for row in rows]}

def change(root,kind,ident,action):
    repo,rows=source(root,kind); row=next((x for x in rows if x['id']==ident and x['editable']),None)
    if not row:raise ValueError(_ui('Изменение устарело или недоступно. Обновите Diff.'))
    args={('worktree','stage'):['--cached'],('worktree','discard'):['--reverse'],('index','unstage'):['--cached','--reverse']}.get((kind,action))
    if args is None:raise ValueError(_ui('Недопустимое действие Git'))
    run(repo,'apply','--check',*args,'-',patch=row['raw']);run(repo,'apply',*args,'-',patch=row['raw'])
    return snapshot(root,kind)


def read_lines(root,name,line,kind='worktree'):
    root=Path(root).resolve(strict=True);repo,rows=source(root,kind)
    if not isinstance(name,str) or not any(r['file']==name for r in rows) or not allowed(name):raise PermissionError(_ui('Файл не входит в текущий Diff'))
    p=repo/name;real=p.resolve(strict=True)
    if p.is_symlink() or not real.is_relative_to(root) or not real.is_file():raise PermissionError(_ui('Файл вне проекта'))
    if real.stat().st_size>MAX_DIFF:raise ValueError(_ui('Файл слишком большой для просмотра'))
    line=max(1,int(line));lines=(run(repo,'show',':'+name).decode('utf-8','replace') if kind=='index' else real.read_text(encoding='utf-8',errors='replace')).splitlines(True)
    if '\x00' in ''.join(lines):raise ValueError(_ui('Двоичный файл'))
    line=min(max(1,len(lines)),line);start=max(1,line-30);end=min(len(lines),line+40)
    return {'file':name,'line':line,'start':start,'lines':[[i,redact(lines[i-1])[:4000]+('\n' if not lines[i-1][:4000].endswith('\n') else '')] for i in range(start,end+1)]}
