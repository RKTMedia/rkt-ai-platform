"""Client-side execution only in a user-selected workspace. No LLM loop here."""
import base64, difflib, os, re, subprocess, tempfile
from pathlib import Path
from urllib.parse import urlsplit
from .turn_core import run_process, trusted_command
from .infra import sensitive as protected_path, inside
from .project_ops import extract_zip, project_command, project_mutation
from .diagnostic_policy import diagnostic_invocation

def sensitive(p):
    return protected_path(p) or any(s.lower() in {'.git','.secrets','.ssh','.aws','.gnupg','.env','credentials','secrets','id_rsa','id_ed25519'} or s.lower().startswith('.env.') or s.lower().endswith(('.pem','.key','.pfx','.kdbx')) for s in p.parts)

class LocalTools:
    def __init__(self,root,permissions,approve,stopped=lambda:False,trusted=None,before_write=lambda _:None,project_only=False):
        self.root=Path(root).resolve(strict=True); self.permissions=permissions; self.approve=approve; self.stopped=stopped; self.trusted=trusted or []
        self.before_write=before_write
        self.review_document=None
        self.project_only=project_only
        if not self.root.is_dir(): raise ValueError('Workspace must be directory')
        if permissions not in ('readonly','workspace','confirm','full'): raise ValueError('Unknown permissions')
    def path(self,v='.'):
        if not isinstance(v,str) or not v or (os.name=='nt' and ':' in v[2:]): raise ValueError('Invalid path')
        p=inside(self.root,v)
        if not p.is_relative_to(self.root) or sensitive(p): raise PermissionError('Path outside workspace or sensitive')
        return p
    def check(self,kind,detail,document=None):
        if self.permissions=='readonly': raise PermissionError('ReadOnly')
        if self.permissions=='full':
            if not self.approve(kind,detail):raise PermissionError('Full access denied by the active authorization policy')
            return
        if kind=='shell' or self.permissions=='confirm':
            decision=self.review_document(*document) if document and self.review_document else None
            if decision is True:return
            if decision is False:raise PermissionError('Supervisor declined this delegated operation; do not bypass')
            if not self.approve(kind,detail): raise PermissionError('User denied; do not bypass')
    def run(self,name,args):
        if not isinstance(args,dict): raise ValueError('Invalid arguments')
        specs={'read_file':({'path'},{'offset'}),'list_dir':(set(),{'path'}),'search_files':({'query'},{'path'}),'write_file':({'path','content'},set()),'replace_text':({'path','old','new'},set()),'git_diff':(set(),set()),'run_powershell':({'command'},{'timeout_sec'})}
        specs['extract_zip']=({'archive','destination'},set())
        specs.update(move_path=({'path','destination'},set()),copy_path=({'path','destination'},set()),
                     delete_path=({'path'},{'recursive'}))
        if name not in specs: raise PermissionError('Tool unavailable')
        req,opt=specs[name]
        if not req<=args.keys() or args.keys()-(req|opt): raise ValueError('Invalid tool arguments')
        for k,v in args.items():
            if k in ('offset','timeout_sec'):
                if type(v) is not int: raise ValueError('Integer required')
            elif k=='recursive':
                if type(v) is not bool: raise ValueError('Boolean required')
            elif not isinstance(v,str): raise ValueError('String required')
        if name=='extract_zip':
            return extract_zip(self,args['archive'],args['destination'])
        if name in ('move_path','copy_path','delete_path'):
            return project_mutation(self,name,**args)
        if name=='read_file':
            p=self.path(args['path']); off=max(0,args.get('offset',0))
            meta=p.stat()
            if meta.st_size>8*1024*1024: raise ValueError('File exceeds 8 MiB')
            # One small file per local tool instance, never shared across workspaces.
            key=(p,meta.st_dev,meta.st_ino,meta.st_size,meta.st_mtime_ns,meta.st_ctime_ns)
            cached=getattr(self,'_last_read',None)
            if cached and cached[0]==key:
                return cached[1][off:off+12000]
            text=p.read_text(encoding='utf-8-sig',errors='replace')
            self._last_read=(key,text) if meta.st_size<=512*1024 else None
            return text[off:off+12000]
        if name=='list_dir': return '\n'.join(('[dir] ' if p.is_dir() else '')+p.name for p in sorted(self.path(args.get('path','.')).iterdir())[:300] if not sensitive(p))
        if name=='search_files':
            q=args['query'].casefold(); hits=[]; count=0
            if not q: raise ValueError('Empty search')
            for dp,dn,fn in os.walk(self.path(args.get('path','.')),followlinks=False):
                dn[:]=[d for d in dn if not sensitive(Path(d)) and d not in ('node_modules','.venv','__pycache__','dist','build') and not (Path(dp)/d).is_symlink()]
                for f in fn:
                    count+=1
                    if count>10000: return '\n'.join(hits)+'\n[scan limit]'
                    p=Path(dp)/f
                    if p.is_symlink() or sensitive(p) or p.suffix.lower() not in ('.py','.js','.ts','.tsx','.jsx','.md','.txt','.json','.yaml','.yml','.ps1','.sh','.html','.css','.sql','.ini','.cs','.go','.rs','.toml'): continue
                    try:
                        p=self.path(str(p))
                        if p.stat().st_size>2*1024*1024: continue
                        for i,line in enumerate(p.read_text(encoding='utf-8',errors='replace').splitlines(),1):
                            if q in line.casefold(): hits.append(f'{p.relative_to(self.root)}:{i}: {line[:400]}')
                            if len(hits)>=50: return '\n'.join(hits)
                    except OSError: continue
            return '\n'.join(hits) or 'No matches'
        if name in ('write_file','replace_text'):
            p=self.path(args['path']); existed=p.exists();old=p.read_text(encoding='utf-8-sig') if existed else ''
            if name=='replace_text':
                if not args['old'] or old.count(args['old'])!=1: raise ValueError('Expected exactly one match')
                new=old.replace(args['old'],args['new'],1)
            else: new=args['content']
            if existed and new==old:return 'Unchanged '+str(p.relative_to(self.root))
            diff=''.join(difflib.unified_diff(old.splitlines(True),new.splitlines(True),fromfile=str(p),tofile=str(p)))
            self.check('file',diff,document=(name,p,old,new,diff));
            if self.path(args['path'])!=p or p.exists()!=existed or (existed and p.read_text(encoding='utf-8-sig')!=old):
                raise RuntimeError('File changed during approval; no write performed')
            p.parent.mkdir(parents=True,exist_ok=True); fd,tmp=tempfile.mkstemp(dir=p.parent,prefix='.rkt-')
            try:
                with os.fdopen(fd,'w',encoding='utf-8',newline='') as f: f.write(new)
                if p.exists(): __import__('shutil').copymode(p,tmp)
                os.replace(tmp,p)
            finally:
                if os.path.exists(tmp): os.unlink(tmp)
            return 'Written '+str(p.relative_to(self.root))+'\n'+diff[:10000]
        env={k:v for k,v in os.environ.items() if not re.search(r'TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY|CREDENTIAL',k,re.I)}; env['PYTHONIOENCODING']='utf-8'
        def execute(argv,timeout):
            return run_process(argv,cwd=self.root,env=env,timeout=timeout,stopped=self.stopped,limit=11000)
        if name=='git_diff':
            if self.project_only:raise PermissionError('Process execution disabled in project-only mode')
            env['GIT_OPTIONAL_LOCKS']='0'; return execute(['git','--no-pager','status','--short'],30)+'\n'+execute(['git','--no-pager','diff','--no-ext-diff','--no-textconv','HEAD'],30)
        cmd=args['command']
        result=project_command(self,cmd)
        if result is not None:
            return result
        if self.project_only:
            raise PermissionError('Only built-in project operations are available; arbitrary shell is disabled')
        diagnostic=diagnostic_invocation(cmd)
        if diagnostic:
            argv,overrides=diagnostic
            env.update(overrides)
            return execute(argv,max(1,min(90,args.get('timeout_sec',60))))
        self.before_write(self.root)
        if self.permissions!='workspace' or not trusted_command(self.trusted,self.root,cmd):self.check('shell',f'Client: {os.environ.get("COMPUTERNAME","local")}\nWorkspace: {self.root}\n\n{cmd}')
        # Set UTF-8 before parsing the user command, including its syntax errors.
        wrapper=("[Console]::InputEncoding=[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); "
                 "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; "
                 "try { & ([ScriptBlock]::Create([Console]::In.ReadToEnd())); if (-not $?) { exit 1 }; exit 0 } "
                 "catch { [Console]::Error.WriteLine($_.Exception.Message); "
                 "[Console]::Error.WriteLine($_.FullyQualifiedErrorId); exit 1 }")
        # Standard input avoids Windows command-line size limits for long scripts.
        encoded=base64.b64encode(wrapper.encode('utf-16-le')).decode('ascii')
        return run_process(['powershell.exe','-NoProfile','-NonInteractive','-EncodedCommand',encoded],
                           cwd=self.root,env=env,timeout=max(1,min(600,args.get('timeout_sec',120))),
                           stopped=self.stopped,input=(cmd+'\nif (-not $?) { if ($LASTEXITCODE) { exit $LASTEXITCODE }; exit 1 }').encode('utf-8'),limit=11000)
