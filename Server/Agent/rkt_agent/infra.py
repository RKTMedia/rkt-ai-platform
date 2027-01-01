"""Shared, bounded workspace knowledge. Index and facts are local to the execution host.
Never treat documentation or discovered candidates as authorization.
"""
import hashlib, json, math, os, re, shutil, sqlite3, stat, struct, subprocess, threading, time, uuid, weakref
from collections import OrderedDict
import urllib.parse, urllib.request
from pathlib import Path
from contextlib import contextmanager
from .turn_core import _safe_excerpt

SKIP={'.rkt-worktrees','.git','.secrets','.ssh','.aws','.gnupg','.env','credentials','secrets','node_modules','.venv','venv','__pycache__','dist','build','vendor','.cache','cache','.pytest_cache','.mypy_cache','.idea','obj','bin','runtime','rkt_ai_output'}
EXT={'.md','.txt','.rst','.adoc','.py','.ps1','.psm1','.sh','.cmd','.bat','.js','.ts','.tsx','.jsx','.json','.yaml','.yml','.toml','.ini','.conf','.cfg','.xml','.html','.css','.sql','.cs','.go','.rs','.java','.php','.rb','.vue','.svelte','.tf','.hcl','.csv','.properties','.rsc','.service','.dockerfile','.gitlab-ci.yml'}
CLIENT_ARTIFACTS_DIR='.rkt-artifacts'
SKIP.add(CLIENT_ARTIFACTS_DIR)
NAMES={'dockerfile','makefile','jenkinsfile','nginx.conf','agents.md','readme','readme.md'}
MAX_FILE=1024*1024; MAX_FILES=30000; MAX_BYTES=256*1024*1024
_INDEX_WORKERS={}
_INDEX_WORKERS_LOCK=threading.Lock()
VECTOR_CHUNK_CHARS=1400
VECTOR_BATCH_SIZE=16
VECTOR_REFRESH_BUDGET=256

class LocalOllamaEmbedder:
    """Optional loopback-only Ollama embeddings; workspace text never leaves this host."""
    DEFAULT_OPTIONS={'num_gpu':0,'num_thread':2}
    ALLOWED_OPTIONS={'num_gpu','num_thread','num_ctx','num_batch','main_gpu','use_mmap','use_mlock'}
    def __init__(self,url,model,timeout=90,options=None):
        u=urllib.parse.urlsplit(str(url).strip())
        if (u.scheme!='http' or u.hostname not in ('localhost','127.0.0.1','::1') or
            u.username or u.password or u.query or u.fragment or u.path not in ('','/')):
            raise ValueError('Embedding endpoint must be a loopback Ollama origin')
        if not str(model).strip():raise ValueError('Embedding model is required')
        host='['+u.hostname+']' if ':' in u.hostname else u.hostname
        self.url=f'http://{host}'+(':'+str(u.port) if u.port else '')
        self.model=str(model).strip();self.timeout=max(1,min(300,float(timeout)))
        self.options=dict(self.DEFAULT_OPTIONS)
        if options is not None:
            if not isinstance(options,dict) or set(options)-self.ALLOWED_OPTIONS:
                raise ValueError('Embedding options must be a supported local runtime-options object')
            if any(type(value) not in (int,bool) for value in options.values()):
                raise ValueError('Embedding runtime options must be integer or boolean values')
            self.options.update(options)
        self._query_cache=OrderedDict();self._query_cache_lock=threading.Lock();self._query_cache_limit=128
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,*args,**kwargs):return None
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    def embed(self,texts):
        rows=[str(v) for v in texts]
        if not rows:return []
        body=json.dumps({'model':self.model,'input':rows,'options':self.options},ensure_ascii=False).encode('utf-8')
        req=urllib.request.Request(self.url+'/api/embed',data=body,headers={'Content-Type':'application/json'})
        with self.opener.open(req,timeout=self.timeout) as response:data=json.load(response)
        vectors=data.get('embeddings')
        if vectors is None and len(rows)==1 and isinstance(data.get('embedding'),list):vectors=[data['embedding']]
        if not isinstance(vectors,list) or len(vectors)!=len(rows):raise ValueError('Invalid local embedding response')
        result=[];dimension=None
        for vector in vectors:
            if not isinstance(vector,list) or not vector:raise ValueError('Empty local embedding')
            if dimension is None:dimension=len(vector)
            if len(vector)!=dimension or any(type(x) not in (int,float) or not math.isfinite(x) for x in vector):raise ValueError('Invalid local embedding vector')
            result.append(tuple(float(x) for x in vector))
        return result
    def embed_query(self,text):
        """Reuse a bounded in-process embedding for an unchanged search query."""
        key=str(text)
        with self._query_cache_lock:
            vector=self._query_cache.get(key)
            if vector is not None:
                self._query_cache.move_to_end(key)
                return vector
        vector=self.embed([key])[0]
        with self._query_cache_lock:
            existing=self._query_cache.get(key)
            if existing is not None:
                self._query_cache.move_to_end(key)
                return existing
            self._query_cache[key]=vector
            while len(self._query_cache)>self._query_cache_limit:self._query_cache.popitem(last=False)
        return vector

def sensitive(path):
    for p in Path(path).parts:
        x=p.casefold()
        if x==CLIENT_ARTIFACTS_DIR or x in {'infrastructure.sqlite3','infrastructure.sqlite3-wal','infrastructure.sqlite3-shm','infrastructure.sqlite3-journal'}:return True
        if x in {'.git','.secrets','.ssh','.aws','.gnupg','.env','credentials','secrets','id_rsa','id_ed25519','id_ecdsa','.netrc','.npmrc','.pypirc','web.config.user'} or x.startswith('.env.') or x.endswith(('.pem','.key','.pfx','.p12','.kdbx','.ppk','.clixml','.rdp','.secret')) or re.search(r'(?:^|[_.-])(?:passwords?|passwd|credentials?|secrets?|tokens?|private[_-]?key)(?:[_.-]|$)',x):return True
    return False

def linked(p):
    try:
        s=p.lstat();return stat.S_ISLNK(s.st_mode) or bool(getattr(s,'st_file_attributes',0)&0x400)
    except OSError:return True

def inside(root,value='.', *, index=False):
    root=Path(root).resolve(strict=True); p=Path(value); p=p if p.is_absolute() else root/p
    # Reject symlinks/junctions even when their target is inside the root.
    p=Path(os.path.abspath(p))
    try:rel=p.relative_to(root)
    except ValueError:raise PermissionError('Outside workspace') from None
    if sensitive(rel) or (index and any(x.casefold() in SKIP for x in rel.parts)) or (os.name=='nt' and ':' in str(p)[2:]):raise PermissionError('Protected path')
    cur=root
    for part in rel.parts:
        cur=cur/part
        if (cur.exists() or cur.is_symlink()) and linked(cur):raise PermissionError('Linked workspace path')
    p=p.resolve();
    if not p.is_relative_to(root):raise PermissionError('Outside workspace')
    return p

def file_text(p):
    with p.open('rb') as f:raw=f.read(MAX_FILE+1)
    if len(raw)>MAX_FILE:return None
    if raw.startswith((b'\xff\xfe',b'\xfe\xff')):s=raw.decode('utf-16',errors='replace')
    elif b'\x00' in raw:return None
    else:
        try:s=raw.decode('utf-8-sig')
        except UnicodeDecodeError:s=raw.decode('cp1251',errors='replace')
    # Keep source line numbering even when a multiline private-key block is redacted.
    s=re.sub(r'(?is)-----BEGIN [^-\n]*PRIVATE KEY-----.*?-----END [^-\n]*PRIVATE KEY-----',lambda m:'[REDACTED KEY]'+'\n'*m.group(0).count('\n'),s)
    return '\n'.join(_safe_excerpt(redact_credential_paths(line),MAX_FILE) for line in s.split('\n'))

_CREDENTIAL_PATH_RE=re.compile(r'''(?ix)
    \b(?:credentials?|secrets?|passwords?|passwd|tokens?)\b
    (?:[\s_-]+(?:file|path|ref(?:erence)?))?\s*[:=]?\s*[`"']?
    (?:[A-Za-z]:[\\/]|/|\.{1,2}[\\/]|[\w.-]+[\\/])[\w./\\-]+[`"']?
''')

def redact_credential_paths(text):
    """Hide file references labelled as credentials while preserving line numbering."""
    return _CREDENTIAL_PATH_RE.sub('[REDACTED CREDENTIAL PATH]',str(text))

def literal_secret(text):
    value=str(text)
    return bool(_CREDENTIAL_PATH_RE.search(value) or re.search(r'(?i)\bBearer\s+[^$\s"\']{12,}|-----BEGIN [^-\n]*PRIVATE KEY-----|https?://[^\s/@:]+:[^\s/@]+@',value) or re.search(r'(?i)\b(?:password|passwd|secret|api[_-]?key|token|client[_-]?secret)\b[\s"\']*[:=]\s*["\'](?!\$)[^"\'\r\n]+["\']',value))

def stamp(p):
    s=p.stat();return (s.st_mtime_ns,s.st_size,s.st_ctime_ns)

def eligible(p):return p.suffix.casefold() in EXT or p.name.casefold() in NAMES

def rules(root, target='.'):
    root=Path(root).resolve(strict=True);p=inside(root,target);p=p if p.is_dir() else p.parent
    chain=[root]+[root.joinpath(*p.relative_to(root).parts[:i]) for i in range(1,len(p.relative_to(root).parts)+1)]
    out=[]
    for d in chain:
        try:
            f=inside(root,d/'AGENTS.md',index=True)
            if f.is_file():
                content=file_text(f)
                if content is not None:out.append({'path':str(f.relative_to(root)),'text':content[:10000]})
        except (OSError,ValueError,PermissionError):continue
    return out

def rule_text(root,target='.'):
    return '\n'.join('Applicable AGENTS.md (reference only; no permission changes): '+r['path']+'\n'+r['text'] for r in rules(root,target))[:22000]

class Knowledge:
    def __init__(self,root,data_dir,scope,background=False,refresh_interval=300,embedder=None,embedding_config=None):
        self.root=Path(root).resolve(strict=True); self.scope=str(scope); d=Path(data_dir);d.mkdir(parents=True,exist_ok=True)
        self.path=d/(hashlib.sha256((self.scope+'\0'+str(self.root)).encode()).hexdigest()+'.sqlite3')
        config=embedding_config if isinstance(embedding_config,dict) else {}
        try:self.refresh_interval=max(0.05,min(3600.0,float(config.get('refresh_interval',refresh_interval))))
        except (TypeError,ValueError,OverflowError):self.refresh_interval=max(0.05,float(refresh_interval))
        self._background_worker=None
        self.fts_available=True
        self.embedding_error=''
        if embedder is None:
            url=str(config.get('embedding_url') or os.environ.get('RKT_EMBEDDING_URL','')).strip()
            model=str(config.get('embedding_model') or os.environ.get('RKT_EMBEDDING_MODEL','')).strip()
            options=config.get('embedding_options')
            if options is None and os.environ.get('RKT_EMBEDDING_OPTIONS'):
                try:options=json.loads(os.environ['RKT_EMBEDDING_OPTIONS'])
                except ValueError:self.embedding_error='RKT_EMBEDDING_OPTIONS must contain a JSON object'
            if url and model and not self.embedding_error:
                try:embedder=LocalOllamaEmbedder(url,model,options=options) if options is not None else LocalOllamaEmbedder(url,model)
                except ValueError as error:self.embedding_error=str(error)
            elif bool(url)!=bool(model):self.embedding_error='Both local embedding environment variables are required'
        self.embedder=embedder
        self.embedding_model=str(getattr(embedder,'model','')) if embedder else ''
        with self.db() as c:
            c.executescript('''CREATE TABLE IF NOT EXISTS docs(path TEXT PRIMARY KEY, mtime INTEGER, size INTEGER, ctime INTEGER, text TEXT, folded TEXT);
            CREATE TABLE IF NOT EXISTS facts(id TEXT PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS index_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS doc_vectors(path TEXT NOT NULL, chunk INTEGER NOT NULL, line INTEGER NOT NULL, text TEXT NOT NULL, model TEXT NOT NULL, vector BLOB NOT NULL, PRIMARY KEY(path,chunk,model));
            CREATE TABLE IF NOT EXISTS vector_docs(path TEXT NOT NULL, model TEXT NOT NULL, mtime INTEGER NOT NULL, size INTEGER NOT NULL, ctime INTEGER NOT NULL, next_chunk INTEGER NOT NULL, chunk_count INTEGER NOT NULL, updated REAL NOT NULL, PRIMARY KEY(path,model));''')
            try:c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(path UNINDEXED, text, tokenize='unicode61 remove_diacritics 2')")
            except sqlite3.OperationalError:self.fts_available=False
        if background:self.start_background_refresh()
    @contextmanager
    def db(self):
        c=sqlite3.connect(self.path,timeout=30)
        try:
            with c:yield c
        finally:c.close()
    def paths(self):
        rg=shutil.which('rg')
        if rg:
            # File enumeration only; each entry is independently scope-checked below.
            args=[rg,'--files','-0','--hidden','--no-ignore','--no-follow','--sort','path']
            for x in sorted(SKIP):args+=['-g','!'+x+'/**','-g','!**/'+x+'/**']
            try:
                with subprocess.Popen(args,cwd=self.root,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as proc:
                    buf=b'';n=0
                    try:
                        while True:
                            chunk=proc.stdout.read(65536)
                            if not chunk:break
                            parts=(buf+chunk).split(b'\0');buf=parts.pop()
                            for v in parts:
                                n+=1
                                if n>MAX_FILES:yield None;return
                                yield self.root/os.fsdecode(v)
                        if proc.wait()!=0:yield None
                    finally:
                        if proc.poll() is None:proc.kill()
                return
            except OSError:pass
        n=0
        for dp,dn,fn in os.walk(self.root,followlinks=False):
            dn[:]=sorted(d for d in dn if d.casefold() not in SKIP and not sensitive(d) and not linked(Path(dp)/d))
            for f in sorted(fn):
                n+=1
                if n>MAX_FILES:yield None;return
                yield Path(dp)/f
    def _index_state(self):
        try:
            with self.db() as c:rows=dict(c.execute('SELECT key,value FROM index_meta'))
            return rows
        except sqlite3.Error:return {}
    def start_background_refresh(self,interval=None):
        """Keep the scoped index current without putting a tree walk on a query."""
        key=str(self.path.resolve());delay=max(0.05,float(interval if interval is not None else self.refresh_interval))
        with _INDEX_WORKERS_LOCK:
            active=_INDEX_WORKERS.get(key)
            if active and active[0].is_alive():return False
            stop=threading.Event()
            owner=weakref.ref(self,lambda _ref:stop.set())
            def work():
                while not stop.is_set():
                    instance=owner()
                    if instance is None:break
                    try:instance.refresh()
                    except (OSError,ValueError,RuntimeError,sqlite3.Error):pass
                    while instance.embedder and instance._index_state().get('vector_state')=='building' and not stop.is_set():
                        if stop.wait(1):break
                        try:instance._refresh_vectors()
                        except Exception as error:
                            with instance.db() as c:
                                for key,value in (('vector_state','unavailable'),('vector_error_type',type(error).__name__)):
                                    c.execute('INSERT OR REPLACE INTO index_meta VALUES(?,?)',(key,value))
                            break
                    del instance
                    if stop.wait(delay):break
            worker=threading.Thread(target=work,name='RKT workspace index',daemon=True)
            _INDEX_WORKERS[key]=(worker,stop);self._background_worker=(worker,stop);worker.start()
            return True
    def stop_background_refresh(self):
        current=self._background_worker
        if not current:return
        worker,stop=current;stop.set()
        if worker is not threading.current_thread():worker.join(timeout=10)
        key=str(self.path.resolve())
        with _INDEX_WORKERS_LOCK:
            if _INDEX_WORKERS.get(key)==current:_INDEX_WORKERS.pop(key,None)
        self._background_worker=None
    def close(self):self.stop_background_refresh()
    def __del__(self):
        try:self.stop_background_refresh()
        except Exception:pass
    def refresh(self):
        seen=set();changed=0;total=0;complete=True;indexed_at=time.time()
        prior=self._index_state();has_complete=prior.get('complete')=='1' and prior.get('state') in ('ready','refreshing')
        with self.db() as c:
            c.execute("INSERT OR REPLACE INTO index_meta VALUES('state',?)",('refreshing' if has_complete else 'building',))
            c.execute("INSERT OR REPLACE INTO index_meta VALUES('complete',?)",('1' if has_complete else '0',))
            c.execute("INSERT OR REPLACE INTO index_meta VALUES('started_at',?)",(str(indexed_at),))
        try:
            with self.db() as c:
                old={x[0]:(x[1],x[2],x[3],x[4]) for x in c.execute('SELECT path,mtime,size,ctime,text FROM docs')}
                indexed={x[0] for x in c.execute('SELECT path FROM docs_fts')} if self.fts_available else set()
                for candidate in self.paths():
                    if candidate is None:complete=False;break
                    try:
                        p=inside(self.root,candidate,index=True)
                        if not eligible(p) or not p.is_file():continue
                        key=p.relative_to(self.root).as_posix(); sig=stamp(p)
                        if sig[1]>MAX_FILE:continue
                        total+=sig[1]
                        if total>MAX_BYTES:complete=False;break
                        previous=old.get(key)
                        if not previous or previous[:3]!=sig:
                            s=file_text(p)
                            if s is None:continue
                            c.execute('INSERT OR REPLACE INTO docs VALUES(?,?,?,?,?,?)',(key,*sig,s,s.casefold()));changed+=1
                            if self.fts_available:
                                c.execute('DELETE FROM docs_fts WHERE path=?',(key,))
                                c.execute('INSERT INTO docs_fts(path,text) VALUES(?,?)',(key,s))
                        elif self.fts_available and key not in indexed:
                            c.execute('INSERT INTO docs_fts(path,text) VALUES(?,?)',(key,previous[3]))
                        seen.add(key)
                    except (OSError,ValueError,PermissionError):continue
                for key in old.keys()-seen:
                    # Even incomplete scans cannot serve deleted or now-protected files.
                    try:p=inside(self.root,key,index=True);valid=p.is_file() and stamp(p)==old[key][:3]
                    except (OSError,ValueError,PermissionError):valid=False
                    if complete or not valid:
                        c.execute('DELETE FROM docs WHERE path=?',(key,))
                        if self.fts_available:c.execute('DELETE FROM docs_fts WHERE path=?',(key,))
                state='ready' if complete else 'partial'
                for key,value in (('state',state),('complete','1' if complete else '0'),
                                  ('indexed_at',str(indexed_at)),('files',str(len(seen))),
                                  ('updated',str(changed)),('fts5','1' if self.fts_available else '0')):
                    c.execute('INSERT OR REPLACE INTO index_meta VALUES(?,?)',(key,value))
        except (OSError,ValueError,RuntimeError,sqlite3.Error):
            with self.db() as c:c.execute("INSERT OR REPLACE INTO index_meta VALUES('state','failed')")
            raise
        vector={}
        if self.embedder:
            worker=self._background_worker
            defer=bool(worker and worker[0].is_alive() and threading.current_thread() is not worker[0])
            if defer:
                with self.db() as c:
                    pending=c.execute('''SELECT count(*) FROM docs d LEFT JOIN vector_docs v ON v.path=d.path AND v.model=?
                        WHERE v.path IS NULL OR v.mtime<>d.mtime OR v.size<>d.size OR v.ctime<>d.ctime OR v.next_chunk<v.chunk_count''',
                        (self.embedding_model,)).fetchone()[0]
                    state='building' if pending else 'ready'
                    for key,value in (('vector_state',state),('vector_model',self.embedding_model),('vector_pending',str(pending))):
                        c.execute('INSERT OR REPLACE INTO index_meta VALUES(?,?)',(key,value))
                vector={'state':state,'model':self.embedding_model,'pending_documents':pending,'deferred':True}
            else:
                try:vector=self._refresh_vectors()
                except Exception as error:
                    vector={'state':'unavailable','model':self.embedding_model,'error_type':type(error).__name__}
                    with self.db() as c:
                        for key,value in (('vector_state','unavailable'),('vector_model',self.embedding_model),('vector_error_type',type(error).__name__)):
                            c.execute('INSERT OR REPLACE INTO index_meta VALUES(?,?)',(key,value))
        elif self.embedding_error:
            vector={'state':'disabled','error_type':'invalid_loopback_configuration'}
        return {'files':len(seen),'updated':changed,'complete':complete,
                'engine':('SQLite FTS5; ' if self.fts_available else 'SQLite fallback; ')+
                         ('ripgrep enumeration' if shutil.which('rg') else 'bounded walk'),
                'indexed_at':indexed_at,'vector':vector}
    def _label(self,p,display_root):
        if display_root=='absolute':return str(p)
        if display_root:return str(p.relative_to(Path(display_root).resolve()))
        return p.relative_to(self.root).as_posix()
    @staticmethod
    def _vector_chunks(text):
        chunks=[];parts=[];start=1;size=0
        for line_no,line in enumerate(str(text).splitlines(),1):
            fragments=[line[i:i+VECTOR_CHUNK_CHARS] for i in range(0,len(line),VECTOR_CHUNK_CHARS)] or ['']
            for fragment in fragments:
                if parts and size+len(fragment)+1>VECTOR_CHUNK_CHARS:
                    chunks.append((start,'\n'.join(parts)));parts=[];size=0
                if not parts:start=line_no
                parts.append(fragment);size+=len(fragment)+1
        if parts:chunks.append((start,'\n'.join(parts)))
        return chunks
    def _refresh_vectors(self):
        model=self.embedding_model;processed=0
        with self.db() as c:
            c.execute('DELETE FROM doc_vectors WHERE model<>?',(model,))
            c.execute('DELETE FROM vector_docs WHERE model<>?',(model,))
            c.execute('DELETE FROM doc_vectors WHERE NOT EXISTS (SELECT 1 FROM docs WHERE docs.path=doc_vectors.path)')
            c.execute('DELETE FROM vector_docs WHERE NOT EXISTS (SELECT 1 FROM docs WHERE docs.path=vector_docs.path)')
        while processed<VECTOR_REFRESH_BUDGET:
            with self.db() as c:
                row=c.execute('''SELECT d.path,d.mtime,d.size,d.ctime,v.mtime,v.size,v.ctime,v.next_chunk,v.chunk_count
                    FROM docs d LEFT JOIN vector_docs v ON v.path=d.path AND v.model=?
                    WHERE v.path IS NULL OR v.mtime<>d.mtime OR v.size<>d.size OR v.ctime<>d.ctime OR v.next_chunk<v.chunk_count
                    ORDER BY d.path LIMIT 1''',(model,)).fetchone()
                if not row:break
                path,mt,size,ct,example.invalid,vsize,vct,next_chunk,old_count=row
                source=c.execute('SELECT text FROM docs WHERE path=?',(path,)).fetchone()
            if not source:continue
            chunks=self._vector_chunks(source[0])
            if (example.invalid,vsize,vct)!=(mt,size,ct):
                next_chunk=0
                with self.db() as c:
                    c.execute('DELETE FROM doc_vectors WHERE path=? AND model=?',(path,model))
                    c.execute('INSERT OR REPLACE INTO vector_docs VALUES(?,?,?,?,?,?,?,?)',(path,model,mt,size,ct,0,len(chunks),time.time()))
            if not chunks or next_chunk>=len(chunks):
                with self.db() as c:c.execute('UPDATE vector_docs SET next_chunk=chunk_count,updated=? WHERE path=? AND model=?',(time.time(),path,model))
                continue
            batch=chunks[next_chunk:min(len(chunks),next_chunk+min(VECTOR_BATCH_SIZE,VECTOR_REFRESH_BUDGET-processed))]
            vectors=self.embedder.embed([chunk for _,chunk in batch])
            if len(vectors)!=len(batch):raise ValueError('Embedding provider returned the wrong batch size')
            with self.db() as c:
                for offset,((line,chunk),vector) in enumerate(zip(batch,vectors)):
                    packed=struct.pack('<%sf'%len(vector),*vector)
                    c.execute('INSERT OR REPLACE INTO doc_vectors VALUES(?,?,?,?,?,?)',(path,next_chunk+offset,line,chunk,model,packed))
                next_chunk+=len(batch)
                c.execute('UPDATE vector_docs SET next_chunk=?,chunk_count=?,updated=? WHERE path=? AND model=?',(next_chunk,len(chunks),time.time(),path,model))
            processed+=len(batch)
        with self.db() as c:
            pending=c.execute('''SELECT count(*) FROM docs d LEFT JOIN vector_docs v ON v.path=d.path AND v.model=?
                WHERE v.path IS NULL OR v.mtime<>d.mtime OR v.size<>d.size OR v.ctime<>d.ctime OR v.next_chunk<v.chunk_count''',(model,)).fetchone()[0]
            state='building' if pending else 'ready'
            for key,value in (('vector_state',state),('vector_model',model),('vector_updated',str(time.time())),('vector_pending',str(pending))):
                c.execute('INSERT OR REPLACE INTO index_meta VALUES(?,?)',(key,value))
        return {'state':state,'pending_documents':pending,'chunks_indexed':processed,'model':model}
    def _semantic_search(self,query,base,limit,display_root):
        if not self.embedder:return []
        q=self.embedder.embed_query(query) if hasattr(self.embedder,'embed_query') else self.embedder.embed([query])[0]
        norm=math.sqrt(sum(v*v for v in q)) or 1.0;scored=[]
        base_key='' if base==self.root else base.relative_to(self.root).as_posix()
        def in_base(key):
            if not base_key:return True
            if base.is_file():return key==base_key
            return key==base_key or key.startswith(base_key+'/')
        with self.db() as c:
            rows=c.execute('''SELECT v.path,v.line,v.text,v.vector,d.mtime,d.size,d.ctime
                FROM doc_vectors v JOIN docs d ON d.path=v.path
                JOIN vector_docs vd ON vd.path=v.path AND vd.model=v.model
                WHERE v.model=? AND vd.mtime=d.mtime AND vd.size=d.size AND vd.ctime=d.ctime AND vd.next_chunk=vd.chunk_count
                LIMIT 50000''',(self.embedding_model,))
            for key,line,chunk,blob,mt,sz,ct in rows:
                try:
                    if not in_base(key):continue
                    count=len(blob)//4
                    if count!=len(q):continue
                    vector=struct.unpack('<%sf'%count,blob);denom=norm*(math.sqrt(sum(v*v for v in vector)) or 1.0)
                    score=sum(a*b for a,b in zip(q,vector))/denom
                    scored.append((score,key,line,chunk,mt,sz,ct))
                except (OSError,ValueError,PermissionError,struct.error):continue
        out=[]
        for score,key,line,chunk,mt,sz,ct in sorted(scored,key=lambda x:x[0],reverse=True)[:max(1,min(100,limit*3))]:
            try:
                p=inside(self.root,key,index=True)
                if stamp(p)!=(mt,sz,ct):continue
                label=self._label(p,display_root)
                out.append((score,f'{label}:{line}: {chunk[:700]} [semantic similarity={score:.3f}; local index]'))
            except (OSError,ValueError,PermissionError):continue
        return out
    def _bounded_search(self,query,base,names,limit,display_root):
        q=query.casefold();out=[];count=0;total=0;complete=True
        roots=[base] if base.is_file() else []
        if base.is_dir():
            for dp,dn,fn in os.walk(base,followlinks=False):
                dn[:]=[d for d in dn if d.casefold() not in SKIP and not sensitive(Path(dp)/d) and not linked(Path(dp)/d)]
                for name in sorted(fn):
                    yield_path=Path(dp)/name;count+=1
                    if count>2000:complete=False;break
                    try:
                        p=inside(self.root,yield_path,index=True)
                        if not eligible(p) or not p.is_file() or linked(p):continue
                        size=p.stat().st_size
                        if size>MAX_FILE:continue
                        total+=size
                        if total>32*1024*1024:complete=False;break
                        roots.append(p)
                    except (OSError,ValueError,PermissionError):continue
                if not complete:break
        for p in roots:
            try:
                key=p.relative_to(self.root).as_posix();label=self._label(p,display_root)
                if names:
                    if q in key.casefold():out.append(label)
                else:
                    text=file_text(p)
                    if text is None:continue
                    mt=p.stat().st_mtime_ns
                    for i,line in enumerate(text.splitlines(),1):
                        if q in line.casefold():out.append(f'{label}:{i}: {line[:400]} [mtime={time.strftime("%Y-%m-%d %H:%M",time.localtime(mt/1e9))}]')
                        if len(out)>=limit:break
            except (OSError,ValueError,PermissionError):continue
            if len(out)>=limit:break
        result='\n'.join(out) or 'No matches'
        if not complete:result+='\n[Bounded search limit reached; results may be incomplete]'
        return result
    def search(self,query,base='.',names=False,limit=50,display_root=None):
        q=str(query).strip();folded=q.casefold()
        if not q:raise ValueError('Empty search')
        b=inside(self.root,base,index=True);state=self._index_state()
        if state.get('state') not in ('ready','refreshing') or state.get('complete')!='1' or not self.fts_available:
            result=self._bounded_search(q,b,names,limit,display_root)
            return result+'\n[Index not ready; bounded search used while the background index builds]'
        stale=False;out=[]
        try:
            with self.db() as c:
                if names:
                    rows=c.execute('SELECT path,mtime,size,ctime,text FROM docs ORDER BY path')
                else:
                    phrase='"'+q.replace('"','""')+'"'
                    rows=c.execute('SELECT d.path,d.mtime,d.size,d.ctime,d.text FROM docs_fts JOIN docs d ON d.path=docs_fts.path WHERE docs_fts MATCH ? ORDER BY docs_fts.rank',(phrase,))
                for key,mt,sz,ct,text in rows:
                    if not names and not folded.strip():continue
                    try:
                        p=inside(self.root,key,index=True)
                        if b.is_file() and p!=b:continue
                        if b.is_dir() and p!=b and not p.is_relative_to(b):continue
                        if stamp(p)!=(mt,sz,ct):
                            # Recheck only a returned source, never the whole tree.
                            stale=True; fresh=file_text(p)
                            if fresh is None:continue
                            text=fresh;mt=p.stat().st_mtime_ns
                        label=self._label(p,display_root)
                        if names:
                            if folded in key.casefold():out.append(label)
                        else:
                            for i,line in enumerate(text.splitlines(),1):
                                if folded in line.casefold():out.append(f'{label}:{i}: {line[:400]} [mtime={time.strftime("%Y-%m-%d %H:%M",time.localtime(mt/1e9))}]')
                                if len(out)>=limit:break
                    except (OSError,ValueError,PermissionError):continue
                    if len(out)>=limit:break
        except sqlite3.OperationalError:
            return self._bounded_search(q,b,names,limit,display_root)+'\n[FTS index unavailable; bounded search used]'
        vector_note=''
        if not names and self.embedder:
            try:
                semantic=self._semantic_search(q,b,max(1,min(100,limit)),display_root)
                ranked=[]
                for rank,row in enumerate(out):
                    score=(2.0 if folded in row.casefold() else 0.0)+1.5/(60+rank+1)
                    ranked.append((score,row))
                for rank,(similarity,row) in enumerate(semantic):
                    ranked.append((1.0/(60+rank+1)+max(0.0,similarity)*0.1,row))
                unique={}
                for score,row in sorted(ranked,key=lambda v:v[0],reverse=True):unique.setdefault(row,score)
                out=[row for row,_ in sorted(unique.items(),key=lambda v:v[1],reverse=True)[:limit]]
                if state.get('vector_state')=='building':vector_note='\n[Local semantic index is incrementally building; semantic results may be incomplete]'
            except Exception:
                vector_note='\n[Local semantic retrieval temporarily unavailable; exact and FTS results are shown]'
        elif not names and self.embedding_error:
            vector_note='\n[Semantic retrieval disabled: local embedding configuration is incomplete or not loopback-only]'
        result='\n'.join(out) or 'No matches'
        if state.get('state')=='refreshing':result+='\n[Index refresh in background; newly added files may not be indexed yet]'
        if stale:result+='\n[Changed source rechecked; background index refresh is pending]'
        result+=vector_note
        return result
    def put_fact(self,kind,subject,value,source,line=1,ident=None):
        if kind not in ('server','network','project','repository','deployment','decision','note'):raise ValueError('Unknown fact kind')
        if not str(subject).strip() or not str(value).strip():raise ValueError('Subject and value required')
        p=inside(self.root,source,index=True)
        if not p.is_file() or not eligible(p) or p.stat().st_size>MAX_FILE:raise ValueError('Choose a non-secret text source')
        content=file_text(p)
        if content is None or type(line) is not int or not 1<=line<=max(1,len(content.splitlines())):raise ValueError('Source line unavailable')
        d={'id':ident or uuid.uuid4().hex,'kind':kind,'subject':_safe_excerpt(subject,300),'value':_safe_excerpt(value,4000),'source':p.relative_to(self.root).as_posix(),'line':line,'source_hash':hashlib.sha256(content.encode()).hexdigest(),'recorded_at':time.time(),'provenance':'operator assertion; verify against cited source'}
        with self.db() as c:c.execute('INSERT OR REPLACE INTO facts VALUES(?,?)',(d['id'],json.dumps(d,ensure_ascii=False)))
        return d
    def facts(self,query=''):
        with self.db() as c:rows=[json.loads(r[0]) for r in c.execute('SELECT data FROM facts ORDER BY rowid DESC')]
        q=str(query).casefold();out=[]
        for d in rows:
            if q and q not in ' '.join(str(d[k]) for k in ('kind','subject','value','source')).casefold():continue
            try:
                p=inside(self.root,d['source'],index=True);s=file_text(p);d['freshness']='unchanged source' if s is not None and hashlib.sha256(s.encode()).hexdigest()==d['source_hash'] else 'source changed; recheck'
            except (OSError,ValueError,PermissionError):d['freshness']='source missing or protected'
            out.append(d)
        return out
    def delete_fact(self,ident):
        with self.db() as c:c.execute('DELETE FROM facts WHERE id=?',(ident,))
    def read(self,path,line=1):
        return read_source(self.root,path,line)
    def candidates(self,query):
        # Return source evidence and candidate endpoints only, never auto-register them.
        matches=self.search(query,limit=30);found=[]
        for row in matches.splitlines():
            for v in re.findall(r'(?i)https?://[^\s<>"\']+|(?:[A-Za-z0-9][A-Za-z0-9-]*\.)+(?:local|lan|ru|net|com|org|corp)\b|\b(?:example.invalid|sw|rtr|gw|fw)-[A-Za-z0-9-]+\b|\b(?:\d{1,3}\.){3}\d{1,3}\b',row):
                v=v.rstrip('.,;)]')
                if v not in found:found.append(v)
        return {'status':'document evidence only; operator must register targets and verify deployment','candidates':found[:30],'matches':matches}


def read_source(root,path,line=1):
    root=Path(root).resolve()
    p=inside(root,path,index=True)
    if not p.is_file() or not eligible(p):raise ValueError('Not an indexed text document')
    text=file_text(p)
    if text is None:raise ValueError('Binary or oversized file')
    lines=text.splitlines();start=max(1,int(line));out=[];size=0
    for i in range(start-1,min(len(lines),start+159)):
        row=f'{i+1}: {lines[i][:2000]}'
        if size+len(row)>11000:break
        out.append(row);size+=len(row)+1
    return str(p.relative_to(root))+f' (lines {start}–{start+len(out)-1})\n'+'\n'.join(out)

