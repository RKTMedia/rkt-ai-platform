"""Local operator settings. Agent settings are staged until the next controller start."""
from rkt_qt.language import text as _ui
from pathlib import Path
from urllib.parse import urlsplit
import ipaddress, json, re
from .service import ROOT, config, atomic, read

FIELDS={'local_openai_port':int,'media_upload_mib':int,'local_openai_gateway':bool,'domain':str,'listen_host':str,'port':int,'queue_limit':int,'session_seconds':int,'history_samples':int,'allow_project_roots':list,'single_factor_device_ids':list,'media_enabled':bool,'restore_pinned_after_queue':bool,'professional_scheduler':bool,'allow_legacy_device_tokens':bool,'allow_remote_automation':bool,'local_api_url':str,'tls':dict}

def permission_policy_path(root):
    return Path(config(root)['agent_root'])/'config'/'permission-policies.json'


def save_permission_policies(root, scopes, baseline):
    from integration.permission_engine import load_policy_bundle,validate_bundle
    path=permission_policy_path(root)
    bundle=load_policy_bundle(path)
    if bundle['scopes']!=baseline:
        raise ValueError(_ui('Политики изменились после открытия редактора. Откройте редактор заново.'))
    bundle['scopes']=scopes
    atomic(path,validate_bundle(bundle))

SERVER_LIMITS={'port':(1,65535),'queue_limit':(1,10000),'session_seconds':(60,604800),
               'history_samples':(60,86400),'media_upload_mib':(10,1024)}


def validate_server(c):
    host=ipaddress.ip_address(c['listen_host']);tls=c.get('tls',{})
    single_factor_ids=c.get('single_factor_device_ids',[])
    if not isinstance(single_factor_ids,list) or len(single_factor_ids)>200 or any(not isinstance(x,str) or not re.fullmatch(r'[0-9a-f]{32}',x) for x in single_factor_ids) or len(set(single_factor_ids))!=len(single_factor_ids):raise ValueError('Invalid single-factor device IDs')
    for key,(low,high) in SERVER_LIMITS.items():
        value=c.get(key,{'history_samples':2880,'media_upload_mib':256}.get(key))
        if value is None or not low<=int(value)<=high:
            raise ValueError((f'{key}' + _ui(': допустимый диапазон ') + f'{low}' + '–' + f'{high}'))
    if c.get('local_openai_gateway') and (not 1<=int(c.get('local_openai_port',18766))<=65535 or int(c.get('local_openai_port',18766))==int(c['port'])):raise ValueError('Inference port must differ from main API port')
    if c.get('domain') not in ('RKT','external environment'):raise ValueError('Select RKT or external environment')
    if bool(tls.get('cert'))!=bool(tls.get('key')):raise ValueError('Both certificate and key required')
    if not host.is_loopback and (not host.is_private or host.is_unspecified or not tls.get('cert') or not tls.get('key')):raise ValueError('Private explicit IP and TLS required for remote listener')
    if tls.get('cert'):
        import ssl
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(tls['cert'],tls['key'])
    if any(not Path(p).is_dir() or not Path(p).is_absolute() for p in c.get('allow_project_roots',[])):raise ValueError('Workspace roots must be existing absolute directories')
    if c.get('local_api_url'):
        u=urlsplit(c['local_api_url']);
        if u.scheme not in ('https','http') or not u.hostname or u.username or u.password or u.query or u.fragment or u.path not in ('','/'):raise ValueError('Invalid local API origin')
        if u.scheme=='http' and u.hostname not in ('localhost','127.0.0.1','::1'):raise ValueError('Non-loopback API requires HTTPS')
    return c

def validate_agent(a):
    b=a['backend'];u=urlsplit(b['url'])
    if b['kind'] not in ('ollama','openai') or u.scheme not in ('http','https') or not u.hostname or u.username or u.password or u.query or u.fragment or not b['model'].strip():raise ValueError('Invalid backend settings')
    lane=a.get('resource_lane',b.get('resource_lane','gpu'));slots=a.get('parallel_sessions',b.get('parallel_sessions',1))
    if lane not in ('cpu','gpu') or type(slots) is not int or not 1<=slots<=4:raise ValueError('Invalid inference resource lane or parallel session capacity')
    if not 4096<=int(a['context'])<=131072 or not 1<=int(a['steps'])<=5000 or not 60<=int(a['seconds'])<=86400 or not 1<=int(a['gpu_wait'])<=86400:raise ValueError('Invalid agent limits')
    if type(a.get('tts_persistent',False)) is not bool or not 1<=int(a.get('tts_cpu_threads',4))<=32:raise ValueError('Invalid persistent TTS settings')
    if a.get('tts_persistent',False) and a['tts_device']!='cpu':raise ValueError('Persistent voice worker requires CPU')
    if a['tts_device'] not in ('cpu','cuda'):raise ValueError('Invalid TTS device')
    u=urlsplit(a['comfy_url'])
    if u.scheme not in ('http','https') or not u.hostname or u.username or u.password or u.query or u.fragment:raise ValueError('Invalid ComfyUI URL')
    return a

def stage(root,settings,agent):
    current=config(root)
    if set(settings)-set(FIELDS):raise ValueError('Unknown server settings')
    for key,value in settings.items():
        if type(value) is not FIELDS[key]:raise ValueError('Invalid type: '+key)
    if settings.get('domain',current['domain'])!=current['domain'] and ((root/'runtime/devices.sqlite3').exists() or any((root/'runtime/chats').glob('*.json'))):raise ValueError('Existing server domain is immutable; use separate installation for another contour')
    current.update(settings);validate_server(current);validate_agent(agent)
    # One atomic pending file, not live mutation. Local ACL protects it.
    atomic(root/'runtime/pending-settings.json',{'server':settings,'agent':agent,'agent_root':current['agent_root']})

def apply_pending(root):
    p=root/'runtime/pending-settings.json'
    if not p.exists():return False
    data=read(p); c=config(root)
    if data['agent_root']!=c['agent_root']:raise ValueError('Agent root changed since staging')
    c.update(data['server']);validate_server(c);a=validate_agent(data['agent'])
    path=Path(c['agent_root'])/'config/local.json';local=read(path) if path.exists() else {}
    local.setdefault('backend',{}).update(a['backend']);local['backend'].update(resource_lane=a.get('resource_lane','gpu'),parallel_sessions=a.get('parallel_sessions',1));local.setdefault('profiles',{}).setdefault('professional',{})['context']=a['context'];local.setdefault('limits',{}).update({k:a[k] for k in ('steps','seconds','gpu_wait')});local.setdefault('residency',{})['llama_router']=a['router'];local.setdefault('media',{}).update(tts_device=a['tts_device'],allow_research_models=a['allow_research_models']);local['comfy_url']=a['comfy_url']
    for key in ('tts_persistent','tts_cpu_threads'):
        if key in a:local['media'][key]=a[key]
    atomic(path,local);atomic(root/'config.json',c);p.unlink();return True
