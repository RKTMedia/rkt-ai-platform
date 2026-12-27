"""DPAPI per Windows account. No plaintext token persistence."""
import base64, ctypes, hashlib, json, os, tempfile, time
from pathlib import Path
from .edition import CORPORATE

ROOT=Path(os.getenv('LOCALAPPDATA') or Path.home()/'.local/share')/('RKT AI Corporate' if CORPORATE else 'RKT AI Client')

def crypt(data,protect):
    if os.name!='nt': raise RuntimeError('Token persistence available only via Windows DPAPI')
    from ctypes import wintypes
    class Blob(ctypes.Structure): _fields_=[('cbData',wintypes.DWORD),('pbData',ctypes.POINTER(ctypes.c_ubyte))]
    buf=ctypes.create_string_buffer(data); inp=Blob(len(data),ctypes.cast(buf,ctypes.POINTER(ctypes.c_ubyte))); out=Blob()
    fn=ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(inp),None,None,None,None,1,ctypes.byref(out)): raise ctypes.WinError()
    try: return ctypes.string_at(out.pbData,out.cbData)
    finally:
        free=ctypes.windll.kernel32.LocalFree;free.argtypes=[ctypes.c_void_p];free.restype=ctypes.c_void_p;free(ctypes.cast(out.pbData,ctypes.c_void_p))

def load():
    try: return json.loads((ROOT/'settings.json').read_text(encoding='utf-8'))
    except (OSError,ValueError): return {}

def save(d):
    ROOT.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(dir=ROOT)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f: json.dump(d,f,ensure_ascii=False,indent=2)
        os.replace(name,ROOT/'settings.json')
    finally:
        if os.path.exists(name): os.unlink(name)

def remember(d,token):
    d.pop('token',None)
    if token: d['token']=base64.b64encode(crypt(token.encode(),True)).decode()
    save(d)

def saved_token(d):
    try: return crypt(base64.b64decode(d['token']),False).decode()
    except Exception: return ''

def session_file(profile):
    source=json.dumps([profile['id'],profile.get('address'),profile.get('token')],ensure_ascii=False)
    return ROOT/('session-'+hashlib.sha256(source.encode()).hexdigest()[:32]+'.dpapi')

def restore_session(profile):
    if not profile.get('mfa'):
        return ''
    try:
        value=json.loads(crypt(session_file(profile).read_bytes(),False))
        return value['session_token'] if value['expires_at']>time.time() else ''
    except (OSError,ValueError,TypeError,KeyError,RuntimeError):
        return ''

def remember_session(profile,response):
    expiry=response.get('expires_at')
    if not isinstance(expiry,(int,float)) or expiry<=time.time():
        return
    with tempfile.NamedTemporaryFile(dir=ROOT,delete=False) as file:
        stage=Path(file.name)
    try:
        contents={'session_token':response['session_token'],'expires_at':expiry}
        stage.write_bytes(crypt(json.dumps(contents).encode(),True))
        os.replace(stage,session_file(profile))
    finally:
        stage.unlink(missing_ok=True)
