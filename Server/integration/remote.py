"""Optional registered-target executor. It consumes OS credential files locally and makes no LLM calls.
Direct native SSH/WinRM/API clients may be used instead when available.
"""
import json, os, re, subprocess, base64, urllib.request, urllib.error, ssl
from urllib.parse import urlsplit
from .infra import linked
from pathlib import Path

HOST=re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:-]{0,253}$')
USER=re.compile(r'^[A-Za-z0-9_.@\\-]{1,128}$')
ID=re.compile(r'^[A-Za-z0-9_-]{1,60}$')
AUTH_TYPES={'ssh_agent','ssh_key','plink_password_file','winrm_current','winrm_clixml','winrm_json','https_bearer_file','https_basic_json','https_dpapi_token'}

def auth_path(root,value):
    root=Path(root).resolve(strict=True)
    p=Path(value);p=Path(os.path.abspath(p if p.is_absolute() else root/p))
    if not p.is_relative_to(root):raise ValueError('Credential outside workspace')
    cur=root
    for part in p.relative_to(root).parts:
        cur=cur/part
        if linked(cur):raise ValueError('Credential path missing or linked')
    p=p.resolve(strict=True)
    if not p.is_relative_to(root) or not p.is_file() or linked(p):raise ValueError('Credential file must be inside the registered workspace')
    if not any(x.lower() in ('.secrets','.ssh','credentials','secrets') for x in p.relative_to(root).parts):raise ValueError('Credential must be in a dedicated local credential directory')
    return p

def validate_credentials(root,refs):
    if not isinstance(refs,dict) or len(refs)>200:raise ValueError('Credential references must be a named object')
    out={}
    for key,v in refs.items():
        if not ID.fullmatch(key) or not isinstance(v,dict) or set(v)!={'auth','path'} or v['auth'] not in {'ssh_key','plink_password_file','winrm_clixml','winrm_json','https_bearer_file','https_basic_json','https_dpapi_token'}:raise ValueError('Invalid credential reference: '+key)
        p=auth_path(root,v['path']);out[key]={'auth':v['auth'],'path':str(p.relative_to(Path(root).resolve()))}
    return out

def validate_targets(root,targets,refs=None):
    refs=validate_credentials(root,refs or {})
    if not isinstance(targets,dict) or len(targets)>200:raise ValueError('Targets must be an object with at most 200 named entries')
    result={}
    for key,v in targets.items():
        if not ID.fullmatch(key) or not isinstance(v,dict) or set(v)-{'host','auth','user','port','credential','hostkey','ssl','description','credential_ref','endpoints','via'}:raise ValueError('Invalid target entry: '+str(key))
        v=dict(v)
        if v.get('credential_ref'):
            ref=refs.get(v['credential_ref'])
            if not ref or ref['auth']!=v.get('auth'):raise ValueError('Unknown or mismatched credential reference: '+key)
            v['credential']=ref['path']
        auth=v.get('auth'); host=v.get('host',''); user=v.get('user','');
        if auth not in AUTH_TYPES or not isinstance(host,str) or not HOST.fullmatch(host) or not isinstance(user,str) or (user and not USER.fullmatch(user)):raise ValueError('Invalid host/user/auth for '+key)
        if 'via' in v:
            via=v['via']
            if auth not in ('winrm_clixml','winrm_json') or not isinstance(via,str) or not HOST.fullmatch(via) or via.casefold()==host.casefold():
                raise ValueError('WinRM hop must be a different host and use a registered credential: '+key)
        if auth.startswith('ssh') or auth.startswith('plink'):
            if not user:raise ValueError('SSH username required for '+key)
        port=v.get('port',5986 if v.get('ssl',False) else 5985) if auth.startswith('winrm') else v.get('port',443 if auth.startswith('https') else 22)
        if type(port) is not int or not 1<=port<=65535:raise ValueError('Invalid port')
        ssl=v.get('ssl',False)
        if type(ssl) is not bool:raise ValueError('ssl must be boolean')
        if auth in ('ssh_key','plink_password_file','winrm_clixml','winrm_json','https_bearer_file','https_basic_json','https_dpapi_token'):
            auth_path(root,v.get('credential',''))
        if auth=='plink_password_file' and not re.fullmatch(r'(?:SHA256:[A-Za-z0-9+/=]+|(?:[0-9a-fA-F]{2}:){15}[0-9a-fA-F]{2})',v.get('hostkey','')):raise ValueError('Pinned PuTTY host key fingerprint required')
        if auth.startswith('https'):
            eps=v.get('endpoints',{})
            if not isinstance(eps,dict) or not eps or len(eps)>100:raise ValueError('Register fixed HTTPS API endpoints')
            for eid,ep in eps.items():
                if not ID.fullmatch(eid) or not isinstance(ep,dict) or set(ep)-{'method','path','description'} or ep.get('method') not in ('GET','POST','PUT','PATCH','DELETE'):raise ValueError('Invalid API endpoint')
                path=ep.get('path','');u=urlsplit(path)
                if not path.startswith('/') or path.startswith('//') or u.netloc or u.scheme or u.fragment or u.query or '\\' in path or any(ord(x)<32 for x in path) or '%' in path or '..' in path.split('/'):raise ValueError('Endpoint must be a fixed local URL path, without query or traversal')
        elif 'endpoints' in v:raise ValueError('Endpoints require HTTPS authentication')
        result[key]=dict(v,host=host,auth=auth,port=port,ssl=ssl,user=user)
    return result

def metadata(targets):
    return {k:{'host':v['host'],'auth':v['auth'],'port':v.get('port'),'description':v.get('description',''),**({'via':v['via']} if v.get('via') else {}),**({'endpoints':v.get('endpoints',{})} if v['auth'].startswith('https') else {})} for k,v in targets.items()}

def credential_refs(root):
    root=Path(root).resolve();out=[]
    # Names only in the two documented credential locations, never contents.
    for base in (root/'.secrets',root/'info'/'.secrets'):
        if not base.is_dir() or not base.resolve().is_relative_to(root):continue
        for dp,dn,fn in os.walk(base,followlinks=False):
            dn[:]=[d for d in dn if not linked(Path(dp)/d)]
            for f in fn:
                p=Path(dp)/f
                if linked(p) or not p.resolve().is_relative_to(root):continue
                out.append(str(p.relative_to(root)))
                if len(out)>=200:return out
    return out

def execute(root,target,command,timeout,approve,stopped=lambda:False):
    if not isinstance(command,str) or not command.strip() or len(command)>32000:raise ValueError('Invalid remote command')
    v=target;auth=v['auth'];
    if auth.startswith('https'):raise ValueError('Use remote_api for registered HTTPS endpoints')
    host=v['host'];user=v.get('user','');port=v['port'];via=v.get('via');args=[];stdin=None
    timeout=max(1,min(600,timeout))
    # Show the exact command and destination. Connection/auth configuration cannot be supplied by the LLM.
    route=f"\nVia: {via}" if via else ''
    if not approve('remote',f"Target: {host}:{port}{route}\nAuthentication: {auth}\n\n{command}"):raise PermissionError('Remote command denied')
    if auth.startswith('ssh'):
        args=['ssh.exe','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-p',str(port)]
        if auth=='ssh_key':args+=['-i',str(auth_path(root,v['credential']))]
        args+=['-l',user,host,command]
    elif auth=='plink_password_file':
        args=['plink.exe','-ssh','-batch','-hostkey',v['hostkey'],'-P',str(port),'-l',user,'-pwfile',str(auth_path(root,v['credential'])),host,command]
    else:
        # Child PowerShell reads credential directly, never receives plaintext from model or parent.
        worker=Path(__file__).with_name('winrm.ps1');args=['powershell.exe','-NoProfile','-NonInteractive','-File',str(worker)]
        inp={'host':host,'port':port,'ssl':v['ssl'],'auth':auth,'command':command,'user':user}
        if auth!='winrm_current':inp['credential']=str(auth_path(root,v['credential']))
        if via:inp.update(via=via,seconds=max(1,timeout-5))
        stdin=json.dumps(inp,ensure_ascii=True).encode('ascii')
    env={k:x for k,x in os.environ.items() if not re.search(r'TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY|CREDENTIAL',k,re.I)};env['PYTHONIOENCODING']='utf-8'
    from .turn_core import run_process
    return run_process(args,cwd=root,env=env,input=stdin,timeout=timeout,stopped=stopped)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

def decrypt_dpapi(data):
    if os.name!='nt':raise RuntimeError('DPAPI requires Windows and the owning account')
    import ctypes
    from ctypes import wintypes
    class Blob(ctypes.Structure):_fields_=[('cbData',wintypes.DWORD),('pbData',ctypes.POINTER(ctypes.c_ubyte))]
    buf=ctypes.create_string_buffer(data);inp=Blob(len(data),ctypes.cast(buf,ctypes.POINTER(ctypes.c_ubyte)));out=Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(inp),None,None,None,None,1,ctypes.byref(out)):raise ctypes.WinError()
    try:return ctypes.string_at(out.pbData,out.cbData)
    finally:
        f=ctypes.windll.kernel32.LocalFree;f.argtypes=[ctypes.c_void_p];f.restype=ctypes.c_void_p;f(ctypes.cast(out.pbData,ctypes.c_void_p))

def api_request(root,target,endpoint,body,approve,timeout=60,stopped=lambda:False):
    from .turn_core import _safe_excerpt
    ep=target.get('endpoints',{}).get(endpoint)
    if not target['auth'].startswith('https') or not ep:raise PermissionError('Unregistered HTTPS endpoint')
    method=ep['method'];host=target['host'];url='https://'+('['+host+']' if ':' in host else host)+':'+str(target['port'])+ep['path']
    if not isinstance(body,str) or len(body)>32000:raise ValueError('Invalid JSON body')
    if body and method=='GET':raise ValueError('GET does not accept a body')
    data=None if not body else json.dumps(json.loads(body),ensure_ascii=False).encode()
    if not approve('remote',f'{method} {url}\n{body}'):raise PermissionError('Remote API request denied')
    if stopped():raise KeyboardInterrupt('Stopped before remote API')
    p=auth_path(root,target['credential']);raw=p.read_bytes()
    if len(raw)>65536:raise ValueError('Credential file too large')
    secrets=[]
    if target['auth']=='https_basic_json':
        obj=json.loads(raw.decode('utf-8-sig'));user=obj['username'];password=obj['password'];secret=base64.b64encode((user+':'+password).encode()).decode();header='Basic '+secret;secrets=[password,secret]
    else:
        secret=(decrypt_dpapi(base64.b64decode(raw,validate=True)).decode() if target['auth']=='https_dpapi_token' else raw.decode('utf-8-sig')).strip();header='Bearer '+secret;secrets=[secret]
    if not all(isinstance(s,str) and s and '\r' not in s and '\n' not in s for s in secrets):raise ValueError('Invalid credential format')
    req=urllib.request.Request(url,data=data,method=method,headers={'Authorization':header,'Content-Type':'application/json','Accept':'application/json'})
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect(),urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    try:
        with opener.open(req,timeout=max(1,min(120,timeout))) as r:status=r.status;result=r.read(65537).decode('utf-8','replace')
    except urllib.error.HTTPError as e:status=e.code;result=e.read(65537).decode('utf-8','replace')
    except (OSError,ValueError):raise RuntimeError('HTTPS API transport failed; result unknown') from None
    for secret in secrets:result=result.replace(secret,'[REDACTED]')
    return ('exit=0' if 200<=status<300 else 'exit=1')+'\nHTTP '+str(status)+'\n'+_safe_excerpt(result,11000)
