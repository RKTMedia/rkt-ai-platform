"""Read-only deployment readiness check. Never load a model or submit a job."""
import json,shutil,sys,subprocess
from pathlib import Path
from urllib.parse import urlsplit
from .service import config,Runtime,ROOT
from .settings_ui import validate_server

def report(rt,root=ROOT):
    c=rt.cfg();rows=[]
    def check(name,fn):
        try:detail=fn();rows.append({'name':name,'state':'ok','detail':detail})
        except Exception as e:rows.append({'name':name,'state':'check','detail':str(e)[:400]})
    def need(ok,message):
        if not ok:raise RuntimeError(message)
        return 'configured'
    check('server configuration',lambda:(validate_server(rt.settings),'valid')[1])
    check('server update journal',lambda:need(not (Path(root)/'.rkt-transaction').exists(),'Incomplete server update; verify recovery'))
    if getattr(rt,'agent',None):
        check('agent update journal',lambda:need(not (Path(rt.agent)/'.rkt-transaction').exists(),'Incomplete agent update; verify recovery'))
    check('local API origin',lambda:need(bool(rt.settings.get('local_api_url')) or (rt.settings.get('listen_host')=='127.0.0.1' and not rt.settings.get('tls',{}).get('cert')),'Set local_api_url to the certificate-matching local HTTPS origin for TLS/private binding'))
    from . import operations
    def models():
        catalog=operations.model_catalog(rt);need(any(m['configured'] for m in catalog['models']),'Configured model not in backend catalog');return {'configured':catalog['configured'],'count':len(catalog['models'])}
    check('LLM backend/catalog',models)
    if rt.settings.get('local_openai_gateway'):
        def gateway():
            import urllib.request
            token=(root/'runtime/inference.token').read_text(encoding='ascii').strip();port=rt.settings.get('local_openai_port',18766)
            request=urllib.request.Request(f'http://127.0.0.1:{port}/v1/openai/models',headers={'Authorization':'Bearer '+token})
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request,timeout=5) as r:data=json.load(r)
            return [x['id'] for x in data['data']]
        check('Open WebUI gateway',gateway)
    for name,spec in rt.settings.get('scripts',{}).items():
        def script(spec=spec):
            argv=spec['argv'];need(isinstance(argv,list) and argv and Path(argv[0]).is_absolute() and Path(argv[0]).is_file(),'Script executable missing');need(spec.get('resource','integrated') in ('cpu','integrated','gpu_media','gpu_llm'),'Invalid resource');return {'resource':spec.get('resource','integrated')}
        check('registered script: '+name,script)
    if c.get('media_enabled',True):
        from rkt_agent.media import Media
        from rkt_agent.av import executable
        from rkt_agent.wan import graph
        m=Media(c)
        check('ComfyUI queue',lambda:need(isinstance(m.api('/queue',timeout=5),dict),'Queue unavailable'))
        check('FFmpeg',lambda:need(bool(shutil.which(executable(c)) or Path(executable(c)).is_file()),'FFmpeg missing'))
        def snapshot():
            p=Path(c['paths']['tts_model_root']);ref=(p/'refs/main').read_text().strip();need(bool(ref) and all(ch in '0123456789abcdef' for ch in ref.lower()),'Invalid snapshot ref');need((p/'snapshots'/ref/'config.json').is_file(),'VoiceDesign snapshot missing');need(Path(c['paths']['tts_python']).is_file(),'TTS interpreter missing');
            if not c['media'].get('tts_persistent'):need(Path(c['paths']['tts_worker']).is_file(),'TTS script missing')
            else:
                test=subprocess.run([c['paths']['tts_python'],'-c',"import importlib.util as u; assert all(u.find_spec(n) for n in ('qwen_tts','torch','soundfile'))"],capture_output=True,timeout=10)
                need(test.returncode==0,'TTS interpreter lacks qwen_tts, torch or soundfile')
            return {'persistent_cpu':bool(c['media'].get('tts_persistent')),'device':c['media'].get('tts_device')}
        check('TTS configuration',snapshot)
        for name in ('clone_voice','transcribe'):
            def worker(name=name):
                spec=c.get('workers',{}).get(name,{})
                if not spec.get('enabled'):return 'disabled by operator'
                return need(bool(spec.get('argv')) and Path(spec['argv'][0]).is_file(),'Configured worker missing')
            check(name,worker)
        for mode in ('quality','fast'):
            for op in ('create','edit','video','video_reference'):
                def workflow(mode=mode,op=op):
                    profile=c['media'][mode];params={'prompt':'readiness check','negative':'','width':512,'height':512,'seed':1,'prefix':'rkt-preflight'}
                    if op.startswith('video'):
                        ref='rkt-preflight.png' if op=='video_reference' else None
                        if ref:params['reference']=ref
                        g=m.load_workflow(profile['video_workflow'],params) if profile.get('video_workflow') else graph('readiness check','',448,448,5,1,'rkt-preflight',reference=ref,quality=mode=='quality')
                    else:g=m.load_workflow(profile[op],params)
                    # No uploaded reference exists for a read-only check. Validate node/model choices only.
                    for node in g.values():
                        if node['class_type']=='LoadImage':node['inputs'].pop('image',None)
                    m.validate(g);return 'node/weight choices validated; generation not tested'
                check(f'workflow {mode}/{op}',workflow)
    return {'checks':rows,'generation_tested':False,'windows_lifecycle_tested':False}

def main():
    print(json.dumps(report(Runtime(config())),ensure_ascii=False,indent=2))
if __name__=='__main__':main()
