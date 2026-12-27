"""Read a local llama.cpp runner without exposing its diagnostic ports or prompts."""
import hashlib
import http.client
import json
import re
from pathlib import Path
from urllib.parse import urlsplit


def runner_signature(pid):
    """Bind a measured allocation to the exact runner, arguments and model files."""
    import psutil
    process=psutil.Process(pid)
    args=process.cmdline()
    executable=Path(process.exe())
    model=Path(args[args.index('-m')+1])
    split=re.fullmatch(r'(.+)-\d{5}-of-\d{5}\.gguf',model.name)
    files=sorted(model.parent.glob(split[1]+'-?????-of-?????.gguf')) if split else [model]
    identity=[]
    for path in [executable,*files]:
        stat=path.stat()
        identity.append((str(path),stat.st_size,stat.st_mtime_ns))
    return hashlib.sha256(json.dumps([args,identity],ensure_ascii=False).encode()).hexdigest()


def fetch(port,path):
    connection=http.client.HTTPConnection('127.0.0.1',port,timeout=1.5)
    try:
        connection.request('GET',path)
        with connection.getresponse() as response:
            if response.status!=200:raise OSError(f'Runner returned {response.status}')
            return response.read(256*1024)
    finally:
        connection.close()


def slot_usage(port):
    """Report live cached sequence positions, not CPU/GPU bytes or a reuse counter."""
    try:
        rows=json.loads(fetch(port,'/slots'))
        if not isinstance(rows,list) or not rows:return {}
        used=capacity=0
        for row in rows:
            length=row.get('n_ctx')
            tokens=row.get('n_prompt_tokens',0 if not row.get('is_processing') and 'id_task' not in row else None)
            if type(length) is not int or type(tokens) is not int or not 0<=tokens<=length or length<=0:
                return {}
            used+=tokens
            capacity+=length
        return {'kv_used_tokens':used,'kv_capacity_tokens':capacity}
    except (OSError,ValueError,TypeError,AttributeError,http.client.HTTPException):
        return {}


def ollama_runner(pid):
    import psutil
    parent=psutil.Process(pid)
    if parent.name().lower() not in ('ollama','ollama.exe'):return None
    children=parent.children()
    runners=[proc for proc in children if proc.name().lower() in ('llama-server','llama-server.exe')]
    if len(runners)!=1:return None
    args=runners[0].cmdline()
    if args[args.index('--host')+1]!='127.0.0.1':return None
    port=int(args[args.index('--port')+1])
    return port if 1<=port<=65535 else None


def ollama_sample(log,resident,model,url):
    if not resident:return {'kv_cache_bytes':0,'kv_used_tokens':0,'kv_state':'unloaded'}
    if len(resident)!=1 or resident[0].get('name')!=model:return {}
    try:
        import psutil
        endpoint=urlsplit(url)
        if endpoint.hostname not in ('127.0.0.1','localhost','::1'):return {}
        found={sock.pid for sock in psutil.net_connections('tcp')
               if sock.status==psutil.CONN_LISTEN and sock.laddr.port==(endpoint.port or 11434) and sock.pid}
        port=ollama_runner(found.pop()) if len(found)==1 else None
    except Exception:return {}
    if not port:return {}
    result=slot_usage(port)
    if not result:return {}
    try:
        # The launcher emits only runner starts and measured allocations.
        with log.open('rb') as stream:
            stream.seek(max(0,log.stat().st_size-128*1024))
            tail=stream.read().decode('ascii',errors='ignore')
        launches=list(re.finditer(r'(?m)^runner (\d+)\s*$',tail))
        if launches and int(launches[-1][1])==port:
            buffers=re.findall(r'(?m)^kv (\d+(?:\.\d+)?)\s*$',tail[launches[-1].end():])
            if buffers:result.update(kv_cache_bytes=round(sum(map(float,buffers))*2**20),kv_measurement='llama.cpp allocation')
    except (OSError,ValueError,OverflowError):
        pass
    return result


def sample(path,gateway,model):
    try:
        record=json.loads(path.read_text(encoding='utf-8-sig'))
        if record['model']!=model:return {}
        slot=gateway['slots'][record['slot']]
        port=record['port']
        if not slot.get('ready') or slot.get('loaded')!=model or type(port) is not int or not 1<=port<=65535:
            return {}
        props=json.loads(fetch(port,'/props'))
        if props.get('model_alias')!=model:return {}
        context=props['default_generation_settings']['n_ctx']
        if type(context) is not int or context<=0:return {}
        result={'runtime_context':context}
    except (OSError,ValueError,TypeError,KeyError,http.client.HTTPException):
        return {}
    result.update(slot_usage(port))
    try:
        metrics=fetch(port,'/metrics').decode('ascii',errors='ignore')
        cached=re.search(r'(?m)^llamacpp:prompt_tokens_cached_total (\d+)\s*$',metrics)
        if cached:result['kv_reused_tokens_total']=int(cached[1])
    except (OSError,http.client.HTTPException):
        pass
    size=record.get('kv_cache_bytes')
    if type(size) is int and size>0 and record.get('context')==context:
        try:
            if runner_signature(slot['pid'])==record.get('runner_signature'):
                result.update(kv_cache_bytes=size,kv_measurement='llama.cpp allocation')
        except Exception:
            # Missing access or a runner changing PID must not affect status.
            pass
    return result
