"""Stage a verified client release into a new directory; never replace live code or data."""
import hashlib,re,zipfile,tempfile,shutil
from pathlib import Path

def stage_update(source,digest,destination):
    if not re.fullmatch(r'[0-9a-fA-F]{64}',digest):raise ValueError('Expected SHA-256 (64 hex characters)')
    source=Path(source);destination=Path(destination).resolve(strict=True)
    h=hashlib.sha256()
    with source.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    if h.hexdigest()!=digest.lower():raise ValueError('SHA-256 mismatch')
    with zipfile.ZipFile(source) as z:
        entries=[x for x in z.infolist() if x.filename.startswith('Client/') and not x.is_dir()]
        if not entries or sum(x.file_size for x in entries)>100*1024*1024:raise ValueError('Invalid client package')
        version=z.read('Client/VERSION').decode().strip()
        if not re.fullmatch(r'\d+\.\d+\.\d+',version):raise ValueError('Invalid version')
        from . import __version__
        if tuple(map(int,version.split('.')))<tuple(map(int,__version__.split('.'))):raise ValueError('Older release')
        target=destination/('RKT AI Client '+version)
        if target.exists():raise FileExistsError(str(target))
        temp=Path(tempfile.mkdtemp(prefix='.rkt-update-',dir=destination))
        try:
            for e in entries:
                rel=e.filename[len('Client/'):];parts=rel.split('/')
                if '\\' in rel or ':' in rel or any(x in ('','.','..') for x in parts) or (e.external_attr>>16)&0o170000==0o120000:raise ValueError('Unsafe archive member')
                p=temp.joinpath(*parts);p.parent.mkdir(parents=True,exist_ok=True)
                with z.open(e) as a,p.open('xb') as b:shutil.copyfileobj(a,b)
            if not (temp/'Start-Client.cmd').is_file() or not (temp/'rkt_client'/'gui.py').is_file():raise ValueError('Incomplete client package')
            temp.rename(target);return target
        finally:
            if temp.exists():shutil.rmtree(temp,ignore_errors=True)

# Release discovery is explicit and uses its own HTTPS origin, never an inference token.
def version_tuple(value):
    m=re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)',str(value))
    if not m:raise ValueError('Неподдерживаемый тег релиза')
    return tuple(map(int,m.groups()))

def gitlab_release(origin,project,token='REDACTED',current=None):
    import urllib.parse as u,urllib.request as req,json
    parsed=u.urlsplit(origin.rstrip('/'))
    if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password or parsed.path not in ('','/') or parsed.query or parsed.fragment:raise ValueError('Укажите HTTPS origin GitLab')
    if not project.strip():raise ValueError('Укажите ID или путь проекта GitLab')
    class NoRedirect(req.HTTPRedirectHandler):
        def redirect_request(self,*a,**kw):return None
    opener=req.build_opener(NoRedirect())
    headers={'Accept':'application/json'}
    if token:headers['PRIVATE-TOKEN']=token
    url=origin.rstrip('/')+'/api/v4/projects/'+u.quote(project.strip(),safe='')+'/releases/permalink/latest'
    with opener.open(req.Request(url,headers=headers),timeout=15) as r:data=json.loads(r.read(2*1024*1024))
    v=version_tuple(data['tag_name']);version='.'.join(map(str,v));name='RKT_AI_Platform_'+version+'.zip'
    if current is None:
        from . import __version__ as current
    links={}
    for x in data.get('assets',{}).get('links',[]):
        target=x.get('direct_asset_url') or x.get('url') or '';p=u.urlsplit(target)
        if (p.scheme,p.netloc)!=(parsed.scheme,parsed.netloc) or p.username or p.password:continue
        for candidate in (name,name+'.sha256'):
            if x.get('name')==candidate or u.unquote(p.path).endswith('/'+candidate):links[candidate]=target
    return {'version':version,'newer':v>version_tuple(current),'archive':links.get(name),'checksum':links.get(name+'.sha256'),'name':name,'origin':origin.rstrip('/')}

def download_release(release,destination,token='REDACTED'):
    import urllib.request as req, urllib.parse as u,os
    if not release.get('archive') or not release.get('checksum'):raise ValueError('Релиз не содержит ZIP и SHA-256 на выбранном GitLab')
    class NoRedirect(req.HTTPRedirectHandler):
        def redirect_request(self,*a,**kw):return None
    opener=req.build_opener(NoRedirect());origin=u.urlsplit(release['origin']);headers={'PRIVATE-TOKEN':token} if token else {}
    def opened(url):
        p=u.urlsplit(url)
        if p.scheme!='https' or (p.scheme,p.netloc)!=(origin.scheme,origin.netloc) or p.username or p.password:raise ValueError('Недоверенный адрес релиза')
        return opener.open(req.Request(url,headers=headers),timeout=60)
    with opened(release['checksum']) as r:
        raw=r.read(4096).decode('utf-8-sig');m=re.match(r'^([0-9a-fA-F]{64})(?:\s|$)',raw)
        if not m:raise ValueError('Некорректная SHA-256 релиза')
        digest=m[1].lower()
    dest=Path(destination).resolve(strict=True);name=release['name']
    if not re.fullmatch(r'RKT_AI_Platform_\d+\.\d+\.\d+\.zip',name):raise ValueError('Некорректное имя релиза')
    target=dest/name
    fd,tmp=tempfile.mkstemp(prefix='.rkt-release-',dir=dest);h=hashlib.sha256();size=0
    try:
        with os.fdopen(fd,'wb') as f,opened(release['archive']) as r:
            for b in iter(lambda:r.read(1024*1024),b''):
                size+=len(b)
                if size>512*1024*1024:raise ValueError('Архив превышает 512 МиБ')
                f.write(b);h.update(b)
        if h.hexdigest()!=digest:raise ValueError('SHA-256 не совпадает')
        if target.exists():raise FileExistsError(str(target))
        Path(tmp).rename(target);return target
    finally:Path(tmp).unlink(missing_ok=True)

def verify_archive(source,digest):
    if not re.fullmatch(r'[0-9a-fA-F]{64}',str(digest)):raise ValueError('Укажите SHA-256 (64 шестнадцатеричных символа)')
    h=hashlib.sha256()
    with Path(source).open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    if h.hexdigest()!=digest.lower():raise ValueError('SHA-256 не совпадает')


def prepare_install(source,destination,expected_version=None,digest=None,target=None):
    """Extract only client source and updater manifest to a private staging dir.
    Caller must already have verified the archive SHA-256 against its release.
    No archive-provided executable is run by the update worker.
    """
    source=Path(source);destination=Path(destination);destination.mkdir(parents=True,exist_ok=True)
    if digest is not None:verify_archive(source,digest)
    temp=Path(tempfile.mkdtemp(prefix='release-',dir=destination))
    try:
        with zipfile.ZipFile(source) as z:
            entries=[e for e in z.infolist() if not e.is_dir() and (e.filename.startswith('Client/') or e.filename in ('upgrade/manifest.json','upgrade/baselines.zip'))]
            if sum(e.file_size for e in entries)>256*1024*1024:raise ValueError('Слишком большой пакет')
            for e in entries:
                rel=e.filename;parts=rel.split('/')
                if '\\' in rel or ':' in rel or any(x in ('','.','..') for x in parts) or (e.external_attr>>16)&0o170000==0o120000:raise ValueError('Недопустимый путь в архиве')
                p=temp.joinpath(*parts);p.parent.mkdir(parents=True,exist_ok=True)
                with z.open(e) as a,p.open('xb') as b:shutil.copyfileobj(a,b)
        from . import __version__
        version=version_tuple((temp/'Client/VERSION').read_text().strip())
        if version<=version_tuple(__version__):raise ValueError('Требуется более новая версия')
        if expected_version and version!=version_tuple(expected_version):raise ValueError('Версия архива отличается от тега GitLab')
        import json
        manifest=json.loads((temp/'upgrade/manifest.json').read_text(encoding='utf-8'))['Client']
        if not {'VERSION','rkt_client/gui.py','Start-Client.cmd'}.issubset(manifest):raise ValueError('Неполный пакет обновления')
        for rel in manifest:
            parts=Path(rel).parts
            if set(parts)&{'runtime','__pycache__','.venv','.git','work','sessions','logs','updates','data'} or Path(rel).name in ('local.json','config.json','settings.json','devices.json','client.instance') or Path(rel).suffix in ('.sqlite3','.db','.log','.token'):
                raise ValueError('Пакет содержит пользовательские данные: '+rel)
        from .upgrade_engine import update as plan
        # All files in the manifest must match the verified extracted archive.
        target=Path(target) if target is not None else Path(__file__).resolve().parents[1]
        result=plan('Client',target,False,temp)
        if result['conflicts']:raise ValueError('Локальные изменения требуют объединения: '+', '.join(result['conflicts']))
        return temp
    except BaseException:
        shutil.rmtree(temp,ignore_errors=True);raise

def release_token(settings_data):
    import base64
    from .settings import crypt
    if not settings_data.get('gitlab_release_token'):return ''
    return crypt(base64.b64decode(settings_data['gitlab_release_token']),False).decode()
