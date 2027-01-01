"""Opt-in local inference-only OpenAI-compatible bridge for Open WebUI.
All generations enter the same compute.infer path; tools are returned, never executed here.
"""
import json,re,time,uuid
from . import compute

def normalize(rt,body):
    if not isinstance(body,dict):raise ValueError('JSON object required')
    # Deliberately limited compatibility, rather than silently accepting unsupported controls.
    controls={'temperature','top_p','max_tokens','stop','seed','top_k','frequency_penalty','presence_penalty'}
    extra=set(body)-({'model','messages','tools','stream','stream_options','tool_choice','max_completion_tokens','n','user'}|controls)
    if extra:raise ValueError('Unsupported gateway options: '+', '.join(sorted(extra)))
    c=rt.cfg();model=c['backend']['model'];ctx=max((n for n in compute.CONTEXTS if n<=c['profiles']['professional']['context']),default=4096)
    model=body.get('model') or model
    compute.model_config(rt,model)
    if body.get('n',1)!=1:raise ValueError('Only n=1 is supported')
    opts={k:body[k] for k in controls if k in body and body[k] is not None}
    if 'max_completion_tokens' in body:
        if 'max_tokens' in opts and opts['max_tokens']!=body['max_completion_tokens']:raise ValueError('Conflicting output limits')
        opts['max_tokens']=body['max_completion_tokens']
    compute.validate_options(opts)
    if type(body.get('stream',False)) is not bool:raise ValueError('stream must be boolean')
    choice=body.get('tool_choice','auto')
    if choice not in ('auto','none'):raise ValueError('Gateway supports tool_choice auto/none')
    options=body.get('stream_options') or {}
    if not isinstance(options,dict) or set(options)-{'include_usage'}:raise ValueError('Unsupported stream options')
    msgs=body.get('messages');tools=body.get('tools',[]) if choice!='none' else []
    if not isinstance(msgs,list):raise ValueError('messages required')
    result=[];images=[];calls={}
    for i,m in enumerate(msgs):
        if not isinstance(m,dict):raise ValueError('Invalid message')
        role=m.get('role');content=m.get('content') or '';o={'role':role,'content':''}
        if isinstance(content,str):o['content']=content
        elif isinstance(content,list):
            for part in content:
                if part.get('type')=='text':o['content']+=part.get('text','')
                elif part.get('type')=='image_url' and role=='user':
                    url=part.get('image_url',{}).get('url','');match=re.fullmatch(r'data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)',url)
                    if not match:raise ValueError('Only inline image data; remote URLs are not fetched')
                    images.append({'index':i,'extension':'.'+match[1],'data':match[2]})
                else:raise ValueError('Unsupported message part')
        else:raise ValueError('Invalid message content')
        if role=='assistant' and m.get('tool_calls'):
            o['tool_calls']=[]
            for t in m['tool_calls']:
                f=t['function'];args=f['arguments'];args=json.loads(args) if isinstance(args,str) else args
                if not isinstance(args,dict) or not isinstance(t.get('id'),str) or not isinstance(f.get('name'),str):raise ValueError('Invalid tool call')
                calls[t['id']]=f['name'];o['tool_calls'].append({'id':t['id'],'function':{'name':f['name'],'arguments':args}})
        if role=='tool':
            ident=m.get('tool_call_id');name=calls.get(ident)
            if not name:raise ValueError('Unknown tool call ID')
            o.update(tool_call_id=ident,tool_name=name)
        result.append(o)
    payload={'messages':result,'tools':tools,'images':images,'context':ctx,'model':model,'options':opts};compute.check_inference(payload)
    return model,payload,body.get('stream',False),bool(options.get('include_usage'))

def completion_calls(msg):
    return [{'id':t['id'],'type':'function','function':{'name':t['function']['name'],'arguments':json.dumps(t['function']['arguments'],ensure_ascii=False)}} for t in msg.get('tool_calls',[])]

def usage_of(u):
    p=u.get('prompt_tokens');n=u.get('completion_tokens')
    return {'prompt_tokens':p,'completion_tokens':n,'total_tokens':p+n} if type(p) is int and type(n) is int else None

def route(handler,method,path):
    q=handler.server.q;rt=q.rt
    if method=='GET' and path=='/v1/openai/models':
        from .operations import model_catalog
        try:names=[m['id'] for m in model_catalog(rt)['models'] if m.get('backend') not in ('comfy','supervisor')]
        except Exception:names=[rt.cfg()['backend']['model']]
        return handler.reply(200,{'object':'list','data':[{'id':name,'object':'model','owned_by':'rkt'} for name in names]})
    if method!='POST' or path!='/v1/openai/chat/completions':return handler.reply(404,{'error':'Unknown inference gateway route'})
    try:
        size=int(handler.headers.get('Content-Length','0'))
        if not 0<size<=60*1024*1024:raise ValueError('Invalid body size')
        model,payload,stream,include_usage=normalize(rt,json.loads(handler.rfile.read(size)));request_id=uuid.uuid4().hex;stop=q.start_direct(request_id,'gateway')
    except (ValueError,TypeError,KeyError,AttributeError) as e:return handler.reply(400,{'error':str(e)})
    ident='chatcmpl-'+uuid.uuid4().hex;created=int(time.time());done={}
    def chunk(delta,finish=None):return {'id':ident,'object':'chat.completion.chunk','created':created,'model':model,'choices':[{'index':0,'delta':delta,'finish_reason':finish}]}
    def send(data):
        handler.wfile.write(('data: '+(data if isinstance(data,str) else json.dumps(data,ensure_ascii=False))+'\n\n').encode());handler.wfile.flush()
    def emit(event):
        if event['type']=='text' and stream:send(chunk({'content':event['text']}))
        if event['type']=='result':done.update(event)
    emit.stopped=stop.is_set
    try:
        if stream:
            handler.connection.settimeout(1800);handler.send_response(200);handler.send_header('Content-Type','text/event-stream; charset=utf-8');handler.send_header('Cache-Control','no-store');handler.send_header('X-Accel-Buffering','no');handler.send_header('Connection','close');handler.end_headers();handler.close_connection=True;send(chunk({'role':'assistant'}))
        q.wait_direct(request_id,lambda: (handler.wfile.write(b': waiting for GPU\n\n'),handler.wfile.flush()) if stream else None)
        compute.infer(rt,payload,emit)
        msg=done['message'];calls=completion_calls(msg);usage=usage_of(done.get('usage',{}));finish='tool_calls' if calls else 'stop'
        if stream:
            if calls:send(chunk({'tool_calls':[{'index':i,**t} for i,t in enumerate(calls)]}))
            send(chunk({},finish))
            if include_usage and usage:send({'id':ident,'object':'chat.completion.chunk','created':created,'model':model,'choices':[],'usage':usage})
            send('[DONE]')
        else:
            message={'role':'assistant','content':msg.get('content','')}
            if calls:message['tool_calls']=calls
            result={'id':ident,'object':'chat.completion','created':created,'model':model,'choices':[{'index':0,'message':message,'finish_reason':finish}]}
            if usage:result['usage']=usage
            handler.reply(200,result)
    except (BrokenPipeError,ConnectionResetError):pass
    except KeyboardInterrupt:
        if stream:
            try:send({'error':{'message':'Inference cancelled','type':'cancelled'}});send('[DONE]')
            except OSError:pass
        else:handler.reply(409,{'error':'Inference cancelled'})
    except Exception as e:
        if stream:
            try:send({'error':{'message':str(e)[:1000],'type':'backend_error'}})
            except OSError:pass
        else:handler.reply(502,{'error':str(e)[:1000]})
    finally:q.end_direct(request_id)
