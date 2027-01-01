"""Read-only operator diagnostics. Uses existing status/telemetry contracts.
No process control, no secret/config exports, no direct GPU operations.
"""
from rkt_qt.language import text as _ui
from collections import defaultdict
from pathlib import Path
import math
import os
import threading
import time


def number(value):
    try:
        v = float(value)
        return v if math.isfinite(v) else None
    except (ValueError, TypeError): return None


def pct(used, total):
    u, t = number(used), number(total)
    return None if u is None or t is None or t <= 0 else max(0, min(100, 100*u/t))


def fmt(value, unit='', digits=0):
    n = number(value)
    return '—' if n is None else f'{n:.{digits}f}{unit}'


def metric_values(d, gpu_index=0):
    gpu = d.get('gpu') or []; g = gpu[gpu_index] if 0 <= gpu_index < len(gpu) else {}
    r = d.get('ram') or {}; gen = (d.get('generation') or {}).get('last') or {}
    return [number((d.get('cpu') or {}).get('percent')), pct(r.get('used_mib'),r.get('total_mib')), number(g.get('utilization')), pct(g.get('used_mib'),g.get('total_mib')), number(gen.get('tokens_per_second',gen.get('effective_tokens_per_second')))]


def generation_stats(samples):
    """Deduplicate repeated last-generation snapshots. Not a complete request ledger."""
    seen=set(); buckets=defaultdict(list)
    for s in samples:
        g=(s.get('generation') or {}).get('last') or {}; at=number(g.get('at')); model=g.get('model')
        if at is None or not model or (model,at) in seen: continue
        seen.add((model,at)); buckets[model].append(g)
    def avg(rows,key):
        values=[number(r.get(key)) for r in rows]; values=[x for x in values if x is not None]
        return sum(values)/len(values) if values else None
    def resources(row):
        start=row.get('resource_start') or {};end=row.get('resource_end') or {}
        parts=[]
        def pair(label,key,unit='',digits=0):
            a=number(start.get(key));b=number(end.get(key))
            if a is None and b is None:return
            left=fmt(a,unit,digits) if a is not None else '—'
            right=fmt(b,unit,digits) if b is not None else '—'
            parts.append(label+' '+left+'→'+right)
        pair('CPU','cpu_percent','%',1);pair('RAM','ram_used_mib',_ui(' МиБ'))
        start_gpu=(start.get('gpu') or [{}])[0];end_gpu=(end.get('gpu') or [{}])[0]
        gpu=number(start_gpu.get('utilization_percent'));gpu_end=number(end_gpu.get('utilization_percent'))
        vram=number(start_gpu.get('used_mib'));vram_end=number(end_gpu.get('used_mib'))
        if any(value is not None for value in (gpu,gpu_end,vram,vram_end)):
            parts.append('GPU '+(fmt(gpu,'%',1) if gpu is not None else '—')+'→'+(fmt(gpu_end,'%',1) if gpu_end is not None else '—')+
                         ' / VRAM '+(fmt(vram,_ui(' МиБ')) if vram is not None else '—')+'→'+(fmt(vram_end,_ui(' МиБ')) if vram_end is not None else '—'))
        kv=number(end.get('kv_cache_bytes'))
        if kv is not None:parts.append('KV '+fmt(kv/2**20,_ui(' МиБ')))
        sessions=number(row.get('active_sessions'))
        if sessions is not None:parts.append(_ui('сессий ')+fmt(sessions))
        return ' · '.join(parts) if parts else '—'
    out=[]
    for model, rows in sorted(buckets.items()):
        prompt_speed=[number(r.get('prompt_tokens_per_second')) for r in rows];prompt_speed=[x for x in prompt_speed if x is not None]
        speed=[number(r.get('tokens_per_second',r.get('effective_tokens_per_second'))) for r in rows]; speed=[x for x in speed if x is not None]
        reasoning=[number(r.get('reasoning_tokens')) for r in rows];reasoning=[x for x in reasoning if x is not None]
        cached=[number(r.get('cached_prompt_tokens')) for r in rows];cached=[x for x in cached if x is not None]
        failed=sum(r.get('outcome') in ('error','cancelled') for r in rows)
        out.append((model,[model,len(rows),fmt(avg(rows,'queue_seconds'),_ui(' с'),2),fmt(avg(rows,'load_seconds'),_ui(' с'),2),fmt(avg(rows,'prompt_seconds'),_ui(' с'),2),fmt(sum(prompt_speed)/len(prompt_speed) if prompt_speed else None,'',1),fmt(avg(rows,'first_token_seconds'),_ui(' с'),2),fmt(avg(rows,'generation_seconds'),_ui(' с'),2),fmt(sum(speed)/len(speed) if speed else None,'',1),fmt(sum(reasoning) if reasoning else None,'',0),fmt(sum(cached) if cached else None,'',0),resources(rows[-1]),failed]))
    return out


def service_rows(status):
    llm=status.get('llm') or {}; comfy=status.get('comfy') or {}; lifecycle=status.get('lifecycle') or {}; service=status.get('service') or {}
    def health(v):return _ui('Доступен') if v.get('ok') is True else _ui('Недоступен') if v.get('ok') is False else _ui('Нет данных')
    return [('api',['API',_ui('Доступен') if lifecycle else _ui('Нет данных'),f"PID {service.get('pid','—')} · v{service.get('version','—')}"]),
            ('llm',['LLM · '+str(llm.get('kind') or '—'),health(llm),str(llm.get('error') or llm.get('model') or '—')]),
            ('comfy',['ComfyUI',_ui('Отключён') if status.get('media_enabled') is False else health(comfy),str(comfy.get('error') or (_ui('В работе: ') + f'{comfy.get('running', '—')}' + _ui(' · ожидание: ') + f'{comfy.get('pending', '—')}'))]),
            ('restore',[_ui('Резидентность'),_ui('Ошибка') if status.get('restore_error') else _ui('Нет ошибки в последнем замере'),str(status.get('restore_error') or '—')])]


def process_kind(name, argv):
    # Arguments are used only for local classification; never returned or persisted.
    n=(name or '').casefold(); args=' '.join(argv or []).casefold().replace('\\','/')
    if n.startswith('ollama'): return 'Ollama'
    if n.startswith(('llama-server','llama-cli','llama-run')): return 'llama.cpp'
    if n.startswith('ffmpeg'): return 'FFmpeg'
    if 'rkt_control.service' in args: return 'RKT API'
    if 'rkt_control.gui' in args or 'rkt_control.qt_gui' in args: return 'RKT GUI'
    if 'comfyui' in args and 'main.py' in args: return 'ComfyUI'
    if any(x in args for x in ('qsay.py','qclone.py','qwen_tts','tts_worker','voice_worker','say.py')): return 'TTS'
    if any(x in args for x in ('faster_whisper','transcribe.py','voice_check.py')): return 'STT'
    if 'rkt_agent' in args: return 'Agent'
    return None


class ProcessSampler:
    def __init__(self):self.previous={}; self.lock=threading.Lock()
    def sample(self):
        import psutil
        with self.lock:
            result=[]; live={}
            for p in psutil.process_iter(['pid','name','cmdline','create_time','memory_info'],ad_value=None):
                try:
                    info=p.info; kind=process_kind(info['name'],info['cmdline'])
                    if not kind: continue
                    ident=(info['pid'],info['create_time']); previous=self.previous.get(ident)
                    proc=previous or p; cpu=proc.cpu_percent(interval=None); live[ident]=proc
                    ram=info['memory_info']; rss=ram.rss/2**20 if ram else None
                    result.append((str(ident),[kind,str(info['pid']),info['name'] or '—',fmt(cpu if previous else None,'%',1),fmt(rss,_ui(' МиБ')),date(info.get('create_time'))]))
                except (psutil.NoSuchProcess,psutil.AccessDenied,psutil.ZombieProcess): continue
            self.previous=live
            return sorted(result,key=lambda r:(r[1][0],int(r[1][1])))


def date(ts): return time.strftime('%d.%m.%Y %H:%M:%S', time.localtime(ts)) if ts else '—'


def tail_log(root, name, maximum=256*1024):
    if name not in ('service.out.log','service.err.log'): raise ValueError(_ui('Неизвестный журнал'))
    root=Path(root); p=root/'runtime'/name
    if not p.is_file():return _ui('Журнал пока отсутствует: ')+name
    with p.open('rb') as f:
        f.seek(0,os.SEEK_END); size=f.tell(); f.seek(max(0,size-maximum)); raw=f.read(maximum)
    # Windows PowerShell may redirect as UTF-16LE; handle BOM and common NUL pattern.
    if raw.startswith((b'\xff\xfe',b'\xfe\xff')):text=raw.decode('utf-16',errors='replace')
    elif raw[:512].count(b'\x00')>len(raw[:512])//4:text=raw.decode('utf-16-le',errors='replace')
    else:
        try:text=raw.decode('utf-8-sig')
        except UnicodeDecodeError:text=raw.decode('utf-8',errors='replace')
    text=text.replace('\r\n','\n').replace('\r','\n')
    if size>maximum: text=_ui('[Показан конец журнала; полная версия в файле]\n')+text.partition('\n')[2]
    return text or _ui('Журнал пуст')
