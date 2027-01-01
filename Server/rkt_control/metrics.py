"""Process-local, thread-safe inference telemetry; no prompt or credential storage."""
import threading,time,sqlite3,json,math
from pathlib import Path
from contextlib import closing
MAX_GENERATIONS=10000
lock=threading.Lock(); ledger=None; generation_limit=MAX_GENERATIONS; last={}; models={}; totals={'requests':0,'completion_tokens':0}; active_sessions=0; max_active_sessions=0; resources={}
def configure(path,limit=MAX_GENERATIONS):
    global ledger,generation_limit
    with lock:
        ledger=Path(path);generation_limit=max(1,min(int(limit),MAX_GENERATIONS));ledger.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(ledger)) as db,db:
            db.execute('CREATE TABLE IF NOT EXISTS generations(id INTEGER PRIMARY KEY, at REAL, model TEXT, data TEXT)')
            db.execute('CREATE INDEX IF NOT EXISTS generations_at ON generations(at)')
            db.execute('DELETE FROM generations WHERE id NOT IN (SELECT id FROM generations ORDER BY id DESC LIMIT ?)',(generation_limit,))

def history(limit=1000):
    limit=max(1,min(MAX_GENERATIONS,generation_limit,int(limit)))
    with lock:
        if ledger is None:return []
        with closing(sqlite3.connect(ledger)) as db,db:return [json.loads(v) for (v,) in reversed(db.execute('SELECT data FROM generations ORDER BY id DESC LIMIT ?',(limit,)).fetchall())]

def begin():
    global active_sessions,max_active_sessions
    with lock:
        active_sessions+=1;max_active_sessions=max(max_active_sessions,active_sessions)
        return active_sessions

def end():
    global active_sessions
    with lock:active_sessions=max(0,active_sessions-1)

def set_resources(status):
    """Keep the most recent low-cost runtime sample for per-inference correlation."""
    global resources
    cpu=status.get('cpu') or {};ram=status.get('ram') or {};llm=status.get('llm') or {}
    def numeric(value):
        return value if isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value) and value>=0 else None
    sample={'sampled_at':numeric(status.get('sampled_at')) or time.time()}
    for source,field,target in ((cpu,'percent','cpu_percent'),(ram,'used_mib','ram_used_mib'),
                                (ram,'total_mib','ram_total_mib'),(llm,'kv_cache_bytes','kv_cache_bytes'),
                                (llm,'kv_used_tokens','kv_used_tokens'),
                                (llm,'kv_reused_tokens_total','kv_reused_tokens_total')):
        value=numeric(source.get(field))
        if value is not None:sample[target]=value
    gpu=[]
    for row in status.get('gpu') or []:
        if not isinstance(row,dict):continue
        item={}
        for source,target in (('utilization','utilization_percent'),('used_mib','used_mib'),('total_mib','total_mib'),('temperature','temperature_c'),('power_w','power_w')):
            value=row.get(source)
            try:value=numeric(float(value)) if value is not None else None
            except (TypeError,ValueError):value=None
            if value is not None:item[target]=value
        if item:gpu.append(item)
    if gpu:sample['gpu']=gpu
    with lock:resources=sample

def resource_snapshot():
    with lock:return dict(resources)

def record(usage):
    global last
    with lock:
        last={}
        correlation=usage.get('correlation')
        if isinstance(correlation,str) and len(correlation)==32 and all(ch in '0123456789abcdef' for ch in correlation):
            last['correlation']=correlation
        for k in ('prepare_seconds','prompt_tokens','completion_tokens','reasoning_tokens','cached_prompt_tokens','generation_seconds','wall_seconds','tokens_per_second','prompt_tokens_per_second','load_seconds','prompt_seconds','first_token_seconds','queue_seconds','active_sessions'):
            v=usage.get(k)
            if isinstance(v,(int,float)) and not isinstance(v,bool):
                try:
                    if math.isfinite(v) and v>=0:last[k]=v
                except (OverflowError,TypeError):pass
        if ('prompt_tokens_per_second' not in last and last.get('prompt_tokens') is not None
                and last.get('prompt_seconds',0)>0):
            last['prompt_tokens_per_second']=round(last['prompt_tokens']/last['prompt_seconds'],2)
        for key in ('resource_start','resource_end'):
            value=usage.get(key)
            if isinstance(value,dict):last[key]=value
        last['at']=time.time();last['model']=str(usage.get('model',''))[:256]
        outcome=usage.get('outcome','success')
        last['outcome']=outcome if outcome in ('success','error','cancelled') else 'success'
        error_type=usage.get('error_type')
        if isinstance(error_type,str) and error_type.isidentifier():last['error_type']=error_type[:128]
        totals['requests']+=1;totals['completion_tokens']+=last.get('completion_tokens',0)
        model=models.setdefault(last['model'],{'requests':0,'completion_tokens':0,'wall_seconds':0.0,'load_seconds':0.0,'speed_samples':0,'speed_total':0.0})
        model['requests']+=1;model['completion_tokens']+=last.get('completion_tokens',0);model['wall_seconds']+=last.get('wall_seconds',0);model['load_seconds']+=last.get('load_seconds',0)
        if 'tokens_per_second' not in last and last.get('wall_seconds',0)>0 and 'completion_tokens' in last:last['effective_tokens_per_second']=round(last['completion_tokens']/last['wall_seconds'],2)
        speed=last.get('tokens_per_second',last.get('effective_tokens_per_second'))
        if speed is not None:model['speed_samples']+=1;model['speed_total']+=speed
        if ledger is not None:
            try:
                with closing(sqlite3.connect(ledger)) as db,db:
                    db.execute('INSERT INTO generations(at,model,data) VALUES(?,?,?)',(last['at'],last['model'],json.dumps(last)))
                    db.execute('DELETE FROM generations WHERE id NOT IN (SELECT id FROM generations ORDER BY id DESC LIMIT ?)',(generation_limit,))
            except sqlite3.Error:
                import logging
                logging.getLogger(__name__).warning('Generation metrics database unavailable')
def snapshot():
    with lock:return {'last':dict(last),'since_start':dict(totals),'active_sessions':active_sessions,'max_active_sessions':max_active_sessions,'models':{k:dict(v,avg_tokens_per_second=round(v['speed_total']/v['speed_samples'],2) if v['speed_samples'] else None) for k,v in models.items()}}
