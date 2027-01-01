import json, ssl, urllib.request, urllib.error, urllib.parse
from .service import config,token_file

def _opener(c,scheme):
    handlers=[urllib.request.ProxyHandler({}),NoRedirect()]
    cert=c.get('tls',{}).get('cert')
    if scheme=='https' and cert:
        context=ssl.create_default_context()
        context.load_verify_locations(cafile=cert)
        handlers.append(urllib.request.HTTPSHandler(context=context))
    return urllib.request.build_opener(*handlers)

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a,**kw):return None

def call(path,body=None,timeout=8):
    c=config(); token=token_file().read_text(encoding='ascii').strip()
    port=c.get('local_control_port',18764)
    base=f"http://127.0.0.1:{int(port)}" if port else (c.get('local_api_url') or f"http://127.0.0.1:{c['port']}")
    url=base.rstrip('/')+path
    u=urllib.parse.urlsplit(base)
    if u.scheme not in ('http','https') or not u.hostname or u.username or u.password or u.query or u.fragment or u.path not in ('','/'):raise ValueError('Invalid local API origin')
    if u.scheme=='http' and u.hostname not in ('localhost','127.0.0.1','::1'):raise ValueError('Local API requires HTTPS for non-loopback')
    data=None if body is None else json.dumps(body,ensure_ascii=False).encode()
    req=urllib.request.Request(url,data=data,headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
    try:
        with _opener(c,u.scheme).open(req,timeout=timeout) as r: return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(json.loads(e.read()).get('error',str(e))) from None
