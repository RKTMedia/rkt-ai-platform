"""Selectable inference providers; application state is never tied to a provider."""
import base64, http.client, json, ssl, urllib.request, urllib.error, urllib.parse, uuid, time, threading
from pathlib import Path
from .api import Api, ApiError

CHAT_CONTEXTS=(8192,16384,32768,65536,98304,131072)

def chat_contexts(profile):
    ceiling=profile.get('context')
    if not isinstance(ceiling,int) or ceiling<CHAT_CONTEXTS[0]:
        return CHAT_CONTEXTS
    return tuple(value for value in CHAT_CONTEXTS if value<=ceiling)


def preferred_context(profile,space,default):
    options=chat_contexts(profile)
    desired=space.get('default_context') or default
    return max((value for value in options if value<=desired),default=options[0])

class Managed:
    def __init__(self,p,token): self.p=p; self.api=Api(p['address'],token)
    def status(self): return self.api.call('/desktop/v1/status')
    def supervisor_status(self): return self.api.call('/desktop/v1/inference/supervisor',timeout=5)
    def review(self, packet):
        # Never persist an authorization failure across a role/session change.
        self.supervisor_unavailable=None
        try:
            timeout = 5 if packet.get('trigger') == 'observe' else (240 if packet.get('verification') == 'deep' else 170)
            return self.api.call('/desktop/v1/inference/supervisor',packet,timeout=timeout)
        except ApiError as error:
            if error.status in (403,404):
                self.supervisor_unavailable='forbidden' if error.status==403 else 'unsupported'
                return None
            raise
    def payload(self,messages,tools,context):
        payload=[]; images=[]
        for i,m in enumerate(messages):
            # Image bytes only, no arbitrary server path resolution.
            x={k:v for k,v in m.items() if k in ('role','content','tool_calls','tool_name','tool_call_id')}; payload.append(x)
            for a in m.get('attachments',[]):
                p=Path(a)
                if p.suffix.lower() not in ('.png','.jpg','.jpeg','.webp'):continue
                if p.stat().st_size>10*1024*1024: raise ValueError('Image exceeds 10 MiB')
                images.append({'index':i,'extension':p.suffix.lower(),'data':base64.b64encode(p.read_bytes()).decode()})
        if len(images)>4: images=images[-4:]  # recent visual context only; older files remain local
        return {'messages':payload,'tools':tools,'context':context,'images':images}|({'model':self.p['selected_model']} if self.p.get('selected_model') else {})
    def count_prompt(self,messages,tools,context):
        result=self.api.call('/desktop/v1/tokenize',self.payload(messages,tools,context),max(1,min(60,getattr(self,'deadline',time.monotonic()+60)-time.monotonic())))
        return result['tokens'],result['method']
    def chat(self,messages,tools,context,on_text):
        done=None;ident=uuid.uuid4().hex;finished=threading.Event();stopped=getattr(self,'stopped',lambda:False)
        def cancel():
            while not finished.wait(.15):
                if not stopped():continue
                try:self.api.call('/desktop/v1/inference/'+ident+'/cancel',{},timeout=3);return
                except Exception:
                    # Server may not yet have received the request, or may predate cancellation API.
                    if finished.wait(.5):return
        watcher=threading.Thread(target=cancel,daemon=True);watcher.start()
        try:
            with self.api.request('/desktop/v1/inference',self.payload(messages,tools,context),max(1,min(1800,getattr(self,'deadline',time.monotonic()+1800)-time.monotonic())),request_id=ident) as response:
                for line in response:
                    if stopped():raise KeyboardInterrupt('Inference cancelled')
                    try:event=json.loads(line)
                    except json.JSONDecodeError as error:
                        if not line.endswith(b'\n'):raise ConnectionError('Inference stream lost its final frame') from error
                        raise
                    if event['type']=='text': on_text(event['text'])
                    elif event['type']=='activity' and hasattr(self,'on_activity'):self.on_activity(event['text'])
                    elif event['type']=='error':
                        if type(event.get('status')) is int:
                            raise ApiError(event['status'],event['error'])
                        if event.get('retryable') is True or event['error']=='Stream interrupted; no tools executed from incomplete response':
                            raise ConnectionError(event['error'])
                        raise RuntimeError(event['error'])
                    elif event['type']=='result': done=event
            if stopped():raise KeyboardInterrupt('Inference cancelled')
            if done is None: raise ConnectionError('Inference interrupted; no tools executed from incomplete response')
            usage=dict(done.get('usage',{}),effective_context=done.get('context'))
            # Older gateway APIs echo the requested context, not the resident slot capacity.
            if done.get('runtime_context')!=done.get('context'):
                usage['runtime_context']=done.get('runtime_context')
            return done['message'],usage
        except http.client.HTTPException as error:
            raise ConnectionError('Inference stream disconnected') from error
        finally:finished.set()

class OpenAICompatible:
    """Existing external environment Open WebUI /api/chat/completions, or OpenAI compatible /v1 endpoint.
    No remote commands, no server session creation, no provider-specific history IDs."""
    def __init__(self,p,token):
        self.p=p; self.token=token; u=urllib.parse.urlsplit(p['address'].rstrip('/'))
        if u.scheme!='https' and not (u.scheme=='http' and u.hostname in ('localhost','127.0.0.1','::1')): raise ValueError('Remote inference requires HTTPS')
        if not u.hostname or u.username or u.password or u.query or u.fragment or u.path not in ('','/','/api','/v1'): raise ValueError('Enter HTTPS origin or /api or /v1 base')
        if not token or not p.get('model'): raise ValueError('Token and model required')
        self.base=p['address'].rstrip('/'); self.route=self.base+('/chat/completions' if u.path.rstrip('/') in ('/api','/v1') else '/api/chat/completions')
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,*a,**kw): return None
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect(),urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    def status(self):
        # Model listing is optional in existing gateways; do not make a new generation as a probe.
        route=self.route.rsplit('/chat/completions',1)[0]+'/models'; req=urllib.request.Request(route,headers={'Authorization':'Bearer '+self.token})
        with self.opener.open(req,timeout=10) as r: data=json.load(r)
        return {'llm':{'ok':True},'models':data.get('data',data.get('models',[])),'note':'Inference only; residency controlled by existing server gateway'}
    def chat(self,messages,tools,context,on_text):
        wire=[]
        for m in messages:
            x={'role':m['role'],'content':m.get('content','')}
            if m['role']=='assistant' and m.get('tool_calls'):
                x['tool_calls']=[{'id':c['id'],'type':'function','function':{'name':c['function']['name'],'arguments':json.dumps(c['function']['arguments'],ensure_ascii=False)}} for c in m['tool_calls']]
            if m['role']=='tool': x['tool_call_id']=m['tool_call_id']
            if m.get('attachments'):
                parts=[]
                for a in m['attachments']:
                    p=Path(a); ext=p.suffix.lower(); mime={'.png':'png','.jpg':'jpeg','.jpeg':'jpeg','.webp':'webp'}.get(ext)
                    if mime:
                        if not self.p.get('vision',False): raise ValueError('Vision not enabled for this compute profile')
                        if p.stat().st_size>10*1024*1024: raise ValueError('Image exceeds 10 MiB')
                        parts.append({'type':'image_url','image_url':{'url':f'data:image/{mime};base64,'+base64.b64encode(p.read_bytes()).decode()}})
                if parts:x['content']=[{'type':'text','text':x['content']}]+parts
            wire.append(x)
        body={'model':self.p['model'],'messages':wire,'temperature':0.6 if self.p.get('domain')=='external environment' else 0.2,'stream':self.p.get('stream',True),'max_tokens':min(16384,max(1024,context//4))}
        if tools: body['tools']=tools
        if self.p.get('reasoning') and self.p['reasoning']!='default': body['reasoning_effort']=self.p['reasoning']
        if self.p.get('domain')=='external environment' and self.p['model'].startswith('external environment-qwen'):
            body.update(top_p=0.95,top_k=20,chat_template_kwargs={'reasoning_effort':self.p.get('reasoning','high')})
        req=urllib.request.Request(self.route,data=json.dumps(body,ensure_ascii=False).encode(),headers={'Authorization':'Bearer '+self.token,'Content-Type':'application/json'})
        parts={}; text=''; done=False; usage={}
        def finish(reason):
            if reason in ('length','content_filter'): raise RuntimeError('Incomplete model response; no tools executed')
        def collect(raw):
            if raw.get('error'): raise RuntimeError(str(raw['error']))
            nonlocal done,text,usage
            usage=raw.get('usage') or usage
            for ch in raw.get('choices',[])[:1]:
                d=ch.get('delta') or ch.get('message') or {}; delta=d.get('content') or ''; text+=delta
                if delta:on_text(delta)
                for n,c in enumerate(d.get('tool_calls',[])):
                    f=c['function']; p=parts.setdefault(c.get('index',n),{'id':None,'name':'','args':''}); p['id']=c.get('id') or p['id']; p['name']+=f.get('name',''); a=f.get('arguments',''); p['args']+=json.dumps(a) if isinstance(a,dict) else a
                if ch.get('finish_reason'): finish(ch['finish_reason']); done=True
        with self.opener.open(req,timeout=max(1,min(1800,getattr(self,'deadline',time.monotonic()+1800)-time.monotonic()))) as r:
            if 'application/json' in r.headers.get('Content-Type',''): collect(json.load(r))
            else:
                for line in r:
                    if getattr(self,'stopped',lambda:False)():raise KeyboardInterrupt('Inference cancelled')
                    decoded=line.decode('utf-8').strip()
                    if not decoded.startswith('data:'):continue
                    data=decoded[5:].strip()
                    if data=='[DONE]':done=True;break
                    try:frame=json.loads(data)
                    except json.JSONDecodeError as error:
                        if not line.endswith(b'\n'):raise ConnectionError('Inference stream lost its final frame') from error
                        raise
                    collect(frame)
        if not done: raise ConnectionError('Incomplete inference stream; no tools executed')
        calls=[{'id':p['id'] or 'call_'+uuid.uuid4().hex,'function':{'name':p['name'],'arguments':json.loads(p['args'] or '{}')}} for _,p in sorted(parts.items())]
        return {'role':'assistant','content':text,'tool_calls':calls},usage

def provider(p,token):
    if p['kind']=='managed': return Managed(p,token)
    if p['kind']=='openai': return OpenAICompatible(p,token)
    raise ValueError('Unknown provider kind')

def compute_allowed(space,profile,chat=None):
    options=chat or {}
    execution=options.get('execution','client')
    mode=options.get('mode')
    media=mode in ('quality','fast')
    if media and profile.get('media_enabled') is False:
        return False
    if (execution=='server' or media) and profile['kind']!='managed':
        return False
    # A workspace describes local resources and execution context, not compute
    # placement. A remote execution target still applies its own registered-root
    # validation when the server chat is created or resumed.
    if execution=='server':
        return profile['kind']=='managed'
    return True


def check_scope(space,profile,chat=None):
    if not compute_allowed(space,profile,chat):
        raise PermissionError('This compute profile is not authorized for this workspace')


def supervisor_status_target(chat,coordination):
    # Supervisor is always provided by the compute currently selected for chat.
    return chat.get('compute')
