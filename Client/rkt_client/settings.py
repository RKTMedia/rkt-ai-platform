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

# Optional local UI lock, independent of server profiles.
def lock_counter(secret,code,previous=-1,now=None):
    import base64,hmac,struct,time
    if len(code)!=6 or not code.isascii() or not code.isdecimal():return None
    tick=int(time.time() if now is None else now)//30
    for counter in (tick,tick-1,tick+1):
        if counter<=previous:continue
        digest=hmac.digest(base64.b32decode(secret),struct.pack('>Q',counter),'sha1')
        off=digest[-1]&15
        value=int.from_bytes(digest[off:off+4],'big')&0x7fffffff
        if hmac.compare_digest(code,f'{value%1000000:06}'):return counter

def client_lock(parent=None,configure=False):
    from PySide6 import QtWidgets as W
    import base64,secrets,json
    path=ROOT/'client-lock.dpapi'
    enabled=path.exists()
    if not enabled and not configure:return True
    title='Блокировка клиента · TOTP'
    try:
        if enabled:
            state=json.loads(crypt(path.read_bytes(),False))
            if configure and W.QMessageBox.question(parent,title,'Отключить код при запуске этого клиента?')!=W.QMessageBox.StandardButton.Yes:return False
        else:
            state={'secret':base64.b32encode(secrets.token_bytes(20)).decode()}
        prompt='Введите код из приложения-аутентификатора.'
        if not enabled:prompt='Добавьте ключ в аутентификатор и введите код для включения блокировки.\n'+state['secret']
        for _ in range(3):
            code,ok=W.QInputDialog.getText(parent,title,prompt,W.QLineEdit.EchoMode.Password)
            if not ok:return False
            counter=lock_counter(state['secret'],code.strip(),state.get('counter',-1))
            if counter is None:
                W.QMessageBox.warning(parent,title,'Неверный или использованный код. Дождитесь нового кода.')
                continue
            if configure and enabled:path.unlink()
            else:
                state['counter']=counter
                temp=path.with_suffix('.tmp')
                temp.write_bytes(crypt(json.dumps(state).encode(),True))
                os.replace(temp,path)
            if configure:W.QMessageBox.information(parent,title,'Блокировка отключена.' if enabled else 'Код потребуется при следующем запуске.')
            return True
    except Exception:
        W.QMessageBox.critical(parent,title,'Не удалось прочитать или сохранить локальную блокировку.')
    return False
