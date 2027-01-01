import base64, json, os, time, urllib.request, uuid, threading, socket
from contextlib import contextmanager
from pathlib import Path

def request(url,body=None,timeout=30,key=None):
    headers={'Content-Type':'application/json'}
    if key: headers['Authorization']='Bearer '+key
    req=urllib.request.Request(url, data=None if body is None else json.dumps(body,ensure_ascii=False).encode(), headers=headers)
    # Never use proxy env for local services.
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=timeout)

@contextmanager
def cancellable_response(response,stopped,deadline=None):
    """Shutdown only this request's socket; never kill shared backend process."""
    done=threading.Event()
    def monitor():
        while not done.wait(.1):
            if not stopped() and (deadline is None or time.monotonic()<deadline):continue
            try:
                sock=response.fp.raw._sock
                sock.shutdown(socket.SHUT_RDWR)
            except (OSError,AttributeError):pass
            return
    worker=threading.Thread(target=monitor,daemon=True);worker.start()
    try:
        yield response
    except (OSError,ValueError) as exc:
        if stopped():raise KeyboardInterrupt('Inference cancelled') from exc
        if deadline is not None and time.monotonic()>=deadline:
            raise TimeoutError('Inference deadline exceeded') from exc
        raise
    finally:done.set()
    if stopped():raise KeyboardInterrupt('Inference cancelled')
    if deadline is not None and time.monotonic()>=deadline:
        raise TimeoutError('Inference deadline exceeded')

def get_json(url,body=None,timeout=30,key=None):
    with request(url,body,timeout,key) as r: return json.load(r)

def imgdata(path):
    p=Path(path); b=p.read_bytes()
    if len(b)>10*1024*1024: raise ValueError('Image >10 MiB')
    typ={'.jpg':'jpeg','.jpeg':'jpeg','.png':'png','.webp':'webp'}.get(p.suffix.lower())
    if not typ: raise ValueError('Unsupported image')
    return typ,base64.b64encode(b).decode()

def messages_for(messages,kind):
    result=[]
    for m in messages:
        role=m['role']; o={'role':role,'content':m.get('content','')}
        if m.get('attachments'):
            images=[imgdata(p) for p in m['attachments'] if Path(p).suffix.lower() in ('.png','.jpg','.jpeg','.webp')]
            if kind=='ollama': o['images']=[b for _,b in images]
            elif images: o['content']=[{'type':'text','text':o['content']}]+[{'type':'image_url','image_url':{'url':f'data:image/{t};base64,{b}'}} for t,b in images]
        if role=='assistant' and m.get('thinking'):
            if kind=='ollama': o['thinking']=m['thinking']
            else: o['reasoning_content']=m['thinking']
        if role=='assistant' and m.get('tool_calls'):
            o['tool_calls']=[]
            for call in m['tool_calls']:
                f=call['function']; a=f['arguments']
                if kind=='ollama': o['tool_calls'].append({'function':{'name':f['name'],'arguments':a}})
                else: o['tool_calls'].append({'id':call['id'],'type':'function','function':{'name':f['name'],'arguments':json.dumps(a,ensure_ascii=False)}})
        if role=='tool':
            if kind=='ollama': o['tool_name']=m['tool_name']
            else: o['tool_call_id']=m['tool_call_id']
        result.append(o)
    return result

def normalize_call(name,args,id=None):
    if isinstance(args,str):
        try: args=json.loads(args)
        except ValueError: args={'__invalid_arguments__':args}
    return {'id':id or 'call_'+uuid.uuid4().hex,'function':{'name':name,'arguments':args}}

def optional_count(container,*keys):
    if not isinstance(container,dict):return None
    for key in keys:
        value=container.get(key)
        if type(value) is int and value>=0:return value
    return None

class GenerationLimit(RuntimeError):
    """No command in an unfinished frame may reach the dispatcher."""


class Backend:
    def __init__(self,config): self.c=config
    def chat(self,messages,tools,context,on_text=lambda s:None):
        started=time.monotonic()
        delivered=False
        def forward(delta):
            nonlocal delivered
            delivered=True
            on_text(delta)
        try:
            return self._chat(messages,tools,context,forward)
        except GenerationLimit:
            # Retry inference only, never replay a tool or duplicate visible output.
            if not tools or not messages or delivered:raise
            if getattr(self,'stopped',lambda:False)():raise KeyboardInterrupt('Inference cancelled')
            deadline=min(started+self.c['timeout'],getattr(self,'deadline',float('inf')))
            if time.monotonic()>=deadline:raise
            note=('Generation limit reached. The incomplete response was discarded; no tools ran from it. '
                  'Use prior results. Return a concise conclusion or ONE small complete tool call. '
                  'Avoid long output, repeated checks and large embedded scripts.')
            retry=list(messages)
            if retry[0].get('role')=='system' and isinstance(retry[0].get('content'),str):
                retry[0]=dict(retry[0],content=retry[0]['content']+'\n'+note)
            else:retry.insert(0,dict(role='system',content=note))
            backend=Backend(self.c)
            backend.stopped=getattr(self,'stopped',lambda:False)
            backend.deadline=deadline
            answer,usage=backend._chat(retry,tools,context,on_text)
            usage.update(generation_retries=1,wall_seconds=round(time.monotonic()-started,2))
            return answer,usage

    def _chat(self,messages,tools,context,on_text):
        c=self.c; kind=c['kind']; start=time.monotonic(); text=''; reasoning=''; calls=[]; usage={}; done=False; first_token=None
        body={'model':c['model'],'messages':messages_for(messages,kind),'stream':True}
        if tools: body['tools']=tools
        if kind=='ollama':
            body.update(options={'num_ctx':context,'temperature':c['temperature']},keep_alive=c['keep_alive']); route='/api/chat'
            if 'think' in c: body['think']=c['think']
        else:
            route='/chat/completions'; body['temperature']=c['temperature']
            if 'reasoning_effort' in c: body['reasoning_effort']=c['reasoning_effort']
            # OpenAI-compatible servers send token counts in the final
            # stream frame only when explicitly requested.
            if c.get('stream_usage') is not False:
                body['stream_options']={'include_usage':True}
        opts=c.get('request_options',{})
        if kind=='ollama':
            for k,v in opts.items():
                key={'max_tokens':'num_predict'}.get(k,k)
                body['options'][key]=[v] if k=='stop' and isinstance(v,str) else v
        else:
            body.update(opts)
        key=os.getenv(c.get('key_env','RKT_LLM_API_KEY')); parts={}
        deadline=min(start+c['timeout'],getattr(self,'deadline',float('inf')))
        timeout=deadline-time.monotonic()
        if timeout<=0:raise TimeoutError('Inference deadline exceeded')
        stopped=getattr(self,'stopped',lambda:False)
        if stopped():raise KeyboardInterrupt('Inference cancelled')
        with request(c['url'].rstrip('/')+route,body,timeout,key) as r, cancellable_response(r,stopped,deadline):
            for raw in r:
                if time.monotonic()>=deadline:raise TimeoutError('Inference deadline exceeded')
                if getattr(self,'stopped',lambda:False)():raise KeyboardInterrupt('Inference cancelled')
                line=raw.decode('utf-8').strip()
                if not line: continue
                if kind=='openai':
                    if not line.startswith('data:'): continue
                    line=line[5:].strip()
                    if line=='[DONE]':
                        if parts and not done:
                            raise ConnectionError('Missing tool finish frame')
                        done=True
                        break
                try:data=json.loads(line)
                except json.JSONDecodeError as error:
                    if not raw.endswith(b'\n'):raise ConnectionError('Inference stream lost its final frame') from error
                    raise
                if data.get('error'): raise RuntimeError(str(data['error']))
                if kind=='ollama':
                    m=data.get('message',{}); delta=m.get('content') or ''; reasoning+=m.get('thinking') or ''
                    for x in m.get('tool_calls',[]):
                        f=x['function']; calls.append(normalize_call(f['name'],f.get('arguments',{})))
                    if data.get('done'):
                        if data.get('done_reason')=='length': raise GenerationLimit('Model generation limit (length); incomplete turn not executed')
                        done=True; usage={'prompt_tokens':data.get('prompt_eval_count'), 'completion_tokens':data.get('eval_count'), 'generation_seconds':(data.get('eval_duration') or 0)/1e9,'load_seconds':(data['load_duration']/1e9 if isinstance(data.get('load_duration'),(int,float)) else None),'prompt_seconds':(data['prompt_eval_duration']/1e9 if isinstance(data.get('prompt_eval_duration'),(int,float)) else None)}
                        reasoning_tokens=optional_count(data,'reasoning_tokens','thinking_tokens')
                        cached_prompt_tokens=optional_count(data,'cached_prompt_tokens','prompt_cache_hit_tokens')
                        if reasoning_tokens is not None:usage['reasoning_tokens']=reasoning_tokens
                        if cached_prompt_tokens is not None:usage['cached_prompt_tokens']=cached_prompt_tokens
                else:
                    if isinstance(data.get('usage'),dict):
                        provider_usage=data['usage'];usage.update(provider_usage)
                        reasoning_tokens=optional_count(provider_usage.get('completion_tokens_details',{}),'reasoning_tokens')
                        cached_prompt_tokens=optional_count(provider_usage.get('prompt_tokens_details',{}),'cached_tokens','cache_read_tokens')
                        if reasoning_tokens is None:reasoning_tokens=optional_count(provider_usage,'reasoning_tokens','thinking_tokens')
                        if cached_prompt_tokens is None:cached_prompt_tokens=optional_count(provider_usage,'cached_prompt_tokens','prompt_cache_hit_tokens')
                        if reasoning_tokens is not None:usage['reasoning_tokens']=reasoning_tokens
                        if cached_prompt_tokens is not None:usage['cached_prompt_tokens']=cached_prompt_tokens
                    timings=data.get('timings')
                    if isinstance(timings,dict):
                        if type(timings.get('prompt_n')) is int and timings['prompt_n']>=0:
                            usage['processed_prompt_tokens']=timings['prompt_n']
                        for source,target in (('predicted_ms','generation_seconds'),('prompt_ms','prompt_seconds')):
                            value=timings.get(source)
                            if type(value) in (int,float) and value>=0:
                                usage[target]=value/1000
                    choices=data.get('choices') or []; ch=choices[0] if choices else {}; d=ch.get('delta',{}); delta=d.get('content') or ''; reasoning+=d.get('reasoning_content') or d.get('reasoning') or ''
                    if done and (delta or d.get('tool_calls')):
                        raise ConnectionError('Unexpected data after finish')
                    for x in d.get('tool_calls',[]):
                        p=parts.setdefault(x.get('index',0),{'id':None,'name':'','args':''}); f=x.get('function',{})
                        if x.get('id'): p['id']=x['id']
                        p['name']+=f.get('name') or ''; p['args']+=f.get('arguments') or ''
                    if ch.get('finish_reason')=='content_filter':raise RuntimeError('Model content_filter; no tool calls executed')
                    if ch.get('finish_reason')=='length':raise GenerationLimit('Model generation limit (length); incomplete response discarded; no tool calls executed')
                    if ch.get('finish_reason'):
                        if ch['finish_reason'] not in ('stop','tool_calls','function_call'):
                            raise RuntimeError('Unexpected inference finish reason')
                        done=True
                text+=delta
                if delta:
                    if first_token is None:first_token=time.monotonic()-start
                    on_text(delta)
        if not done: raise ConnectionError('Stream interrupted; no tools executed from incomplete response')
        if kind=='openai': calls=[normalize_call(v['name'],v['args'],v['id']) for _,v in sorted(parts.items())]
        for call in calls:
            fn=call['function']
            if not fn['name'] or not isinstance(fn['arguments'],dict) or '__invalid_arguments__' in fn['arguments']:
                raise ValueError('Malformed tool call; no tools executed')
        if first_token is not None:usage['first_token_seconds']=round(first_token,3)
        usage['model']=c['model']
        usage['wall_seconds']=round(time.monotonic()-start,2)
        if usage.get('completion_tokens') and usage.get('generation_seconds'): usage['tokens_per_second']=round(usage['completion_tokens']/usage['generation_seconds'],2)
        message={'role':'assistant','content':text,'tool_calls':calls}
        if reasoning and calls: message['thinking']=reasoning
        return message,usage
