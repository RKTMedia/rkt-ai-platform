import json, ssl, urllib.request, urllib.error, urllib.parse, base64, tempfile, os
from pathlib import Path

class ApiError(RuntimeError):
    def __init__(self,status,message):super().__init__(message);self.status=status

class Api:
    def __init__(self,address,token):
        address=address.strip().rstrip('/')
        if '://' not in address: address='https://'+address
        u=urllib.parse.urlsplit(address)
        if u.scheme!='https' and not (u.scheme=='http' and u.hostname in ('localhost','127.0.0.1','::1')): raise ValueError('Remote connections require HTTPS')
        if not u.hostname or u.username or u.password or u.query or u.fragment or u.path not in ('','/'): raise ValueError('Enter the HTTPS server origin')
        if not token.strip(): raise ValueError('Enter device token')
        self.base=address; self.token=token.strip()
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,*a,**kw): return None
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect(),urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    def request(self,path,body=None,timeout=20,key=None,request_id=None):
        if not path.startswith('/desktop/v1/'): raise ValueError('Invalid desktop API path')
        req=urllib.request.Request(self.base+path,data=None if body is None else json.dumps(body,ensure_ascii=False).encode(),headers={'Authorization':'Bearer '+self.token,'Content-Type':'application/json'})
        if key:req.add_header('Idempotency-Key',key)
        if request_id:req.add_header('X-Request-ID',request_id)
        try: return self.opener.open(req,timeout=timeout)
        except urllib.error.HTTPError as e:
            try: msg=json.loads(e.read(65536)).get('error',str(e))
            except Exception: msg=str(e)
            raise ApiError(e.code,msg) from None
    def call(self,path,body=None,timeout=20,key=None):
        with self.request(path,body,timeout,key) as r: return json.load(r)
    def login(self,code):
        return self.call('/desktop/v1/auth/login',{'token':self.token,'code':code})
    def upload(self,cid,path):
        p=Path(path)
        if not 0<p.stat().st_size<=10*1024*1024: raise ValueError('Attachment must be 1–10 MiB')
        return self.call(f'/desktop/v1/chats/{cid}/upload',{'name':p.name,'data':base64.b64encode(p.read_bytes()).decode()},90)['path']
    def download(self,cid,aid,path):
        return download_path(self,f'/desktop/v1/chats/{cid}/artifacts/{aid}',path)

def download_path(api,route,path,progress=None):
    p=Path(path); fd,name=tempfile.mkstemp(dir=p.parent,prefix='.rkt-download-'); os.close(fd); tmp=Path(name)
    try:
        with api.request(route,timeout=120) as r, tmp.open('wb') as f:
            raw=r.headers.get('Content-Length','')
            if not raw.isascii() or not raw.isdecimal() or len(raw)>19:
                raise IOError('Сервер не сообщил корректный размер файла. Повторите скачивание.')
            length=int(raw); received=0
            if progress:progress(received,length)
            while True:
                b=r.read(1024*1024)
                if not b: break
                if received+len(b)>length:
                    raise IOError('Размер файла изменился. Повторите скачивание.')
                f.write(b); received+=len(b)
                if progress:progress(received,length)
            if received!=length: raise IOError('Файл получен не полностью. Повторите скачивание.')
        tmp.replace(p)
    finally:
        if tmp.exists(): tmp.unlink()

def user_error(error):
    """Short, text-only summaries; raw service diagnostics do not belong in labels."""
    from .portable import clean
    if isinstance(error,(TimeoutError,ConnectionError,urllib.error.URLError)):
        return 'Нет ответа от сервера. Проверьте подключение и повторите попытку.'
    if isinstance(error,PermissionError):
        return 'Недостаточно прав. Проверьте доступ к файлу или папке.'
    if isinstance(error,FileNotFoundError):
        return 'Файл не найден. Проверьте путь и повторите попытку.'
    if isinstance(error,ApiError):
        if error.status in (401,403):return 'Проверьте авторизацию и права на эту операцию.'
        if error.status==429:return 'Слишком много запросов. Повторите попытку позже.'
        if error.status>=500:return 'Сервер не смог обработать запрос. Повторите попытку позже.'
    text=clean(error,200).strip()
    if not text or len(text)>160 or any(x in text for x in ('Traceback','\n','<','>','[REDACTED','://')):
        return 'Операция не выполнена. Проверьте параметры и повторите попытку.'
    return text
