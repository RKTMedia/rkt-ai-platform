"""Shared Comfy API executor; exact workflow files are operator-owned, not model-generated."""
import json, os, random, shutil, subprocess, time, urllib.parse, urllib.request, uuid
from pathlib import Path
from .config import ROOT, atomic, gpu_lock
from .backend import get_json, request
from .locking import fair_lease as lease
from contextlib import nullcontext
from .residency import prepare_media, finish_media

class Media:
    def __init__(self,c,notify=lambda s:None): self.c=c; self.notify=notify
    def api(self,path,body=None,timeout=60): return get_json(self.c['comfy_url'].rstrip('/')+path,body,timeout)
    def idle(self):
        q=self.api('/queue'); return not(q.get('queue_running') or q.get('queue_pending'))
    def guard(self):
        if prepare_media(self.c): return
        b=self.c['backend']; end=time.monotonic()+self.c['limits']['gpu_wait']; announced=False
        if b['kind']=='openai' and not self.c['media'].get('openai_backend_gpu_release_verified',False):
            raise RuntimeError('OpenAI backend GPU release is not configured; verify runtime handoff first.')
        while True:
            idle=self.idle()
            loaded=get_json(b['url'].rstrip('/')+'/api/ps',timeout=10).get('models',[]) if b['kind']=='ollama' else []
            if idle and not loaded: return
            if time.monotonic()>=end: raise TimeoutError('GPU busy; existing jobs were not interrupted')
            if not announced: self.notify('Ожидание освобождения GPU'); announced=True
            time.sleep(2)
    def upload(self,p):
        p=Path(p); b=p.read_bytes()
        if len(b)>20*1024*1024: raise ValueError('Reference >20 MiB')
        if p.suffix.lower() not in ('.png','.jpg','.jpeg','.webp'): raise ValueError('Unsupported reference')
        boundary=uuid.uuid4().hex; name='rkt-'+uuid.uuid4().hex+p.suffix.lower()
        body=(f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{name}"\r\nContent-Type: application/octet-stream\r\n\r\n').encode()+b+f'\r\n--{boundary}--\r\n'.encode()
        req=urllib.request.Request(self.c['comfy_url'].rstrip('/')+'/upload/image',data=body,headers={'Content-Type':'multipart/form-data; boundary='+boundary})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=60) as r: v=json.load(r)
        return '/'.join(filter(None,[v.get('subfolder'),v['name']]))
    def load_workflow(self,name,params):
        # No arbitrary graph or path from LLM.
        if not name or Path(name).name!=name: raise ValueError('Invalid workflow name')
        spec=ROOT/'workflows'/(name+'.json')
        if spec.is_file(): s=json.loads(spec.read_text(encoding='utf-8-sig'))
        elif name in ('qwen-quality-create','qwen-quality-edit','qwen-fast-create','qwen-fast-edit'):
            from .qwen_image import specification
            m=self.c['media']['qwen']; fast=name.startswith('qwen-fast-')
            s=specification(
                m['turbo'] if fast else m['quality'], m['encoder'], m['vae'], fast, name.endswith('-edit'),
                family=m.get('family'), turbo_lora=m.get('turbo_lora'),
            )
        else: raise RuntimeError(f'Workflow {name} not configured. See workflows/README.md.')
        if s.get('research_only') and not self.c['media']['allow_research_models']: raise PermissionError('Research model disabled. Operator must confirm permitted use in config.')
        graph=s['graph']; mapping=s['map']
        for k,targets in mapping.items():
            if k not in params: continue
            for node,field in targets:
                if node not in graph or field not in graph[node]['inputs']: raise ValueError(f'Bad mapping {node}.{field}')
                value=params[k]
                if k=='negative' and not str(value).strip() and 'negative_default' in s: value=s['negative_default']
                graph[node]['inputs'][field]=value
        if params.get('reference') and 'reference' not in mapping: raise ValueError('Workflow has no reference input')
        return graph
    def validate(self,graph):
        obj=self.api('/object_info'); missing=sorted({v['class_type'] for v in graph.values()}-obj.keys())
        if missing: raise RuntimeError('Missing Comfy nodes: '+', '.join(missing))
        for node in graph.values():
            schema=obj[node['class_type']].get('input',{})
            fields={**schema.get('required',{}),**schema.get('optional',{})}
            for k,v in node['inputs'].items():
                d=fields.get(k)
                if d and isinstance(d[0],list) and isinstance(v,str) and v not in d[0]:
                    raise RuntimeError(f"{node['class_type']}.{k}: model or option not installed: {v}")
        return True
    def execute(self,graph,out,timeout=3600):
        out=Path(out); out.mkdir(parents=True,exist_ok=True)
        self.validate(graph)
        response=self.api('/prompt',{'prompt':graph,'client_id':uuid.uuid4().hex})
        pid=response.get('prompt_id')
        if not pid: raise RuntimeError('ComfyUI rejected prompt: '+str(response)[:500])
        status=out/'status.json'; atomic(status,{'state':'running','prompt_id':pid}); start=time.monotonic()
        self.notify('ComfyUI job '+pid)
        try:
            while time.monotonic()-start<timeout:
                h=self.api('/history/'+urllib.parse.quote(pid,safe='')).get(pid)
                if h is not None:
                    if h.get('status',{}).get('status_str')=='error': raise RuntimeError(str(h['status'])[:1500])
                    outputs=[]; base=(Path(self.c['paths']['comfy_root'])/'output').resolve()
                    for node in h.get('outputs',{}).values():
                        for k in ('images','videos','gifs','audio'):
                            for f in node.get(k,[]):
                                if f.get('type')!='output': continue
                                p=(base/f.get('subfolder','')/f['filename']).resolve()
                                if not p.is_relative_to(base) or not p.is_file(): continue
                                target=out/(str(len(outputs)+1)+'-'+p.name); shutil.copy2(p,target); outputs.append(str(target))
                    if not outputs: raise RuntimeError('No supported output files; inspect ComfyUI history')
                    atomic(status,{'state':'done','prompt_id':pid,'outputs':outputs}); return outputs
                time.sleep(2)
            raise TimeoutError('ComfyUI job may still be running; inspect '+pid)
        except BaseException:
            atomic(status,{'state':'unknown_or_failed','prompt_id':pid}); raise
    def output(self,project,prefix):
        base=Path(project).resolve(); folder=base/'artifacts'
        if not folder.resolve().is_relative_to(base): raise PermissionError('Artifact directory escapes project')
        out=folder/(prefix+'-'+uuid.uuid4().hex[:12]); out.mkdir(parents=True); return out
    def run(self,mode,operation,args,project):
        from .media_dimensions import delivery, sampling, resize_images
        out=self.output(project,'media')
        selected=args.get('media_model');selected_kind=args.get('media_model_kind')
        if selected is not None:
            if not isinstance(selected,str) or selected_kind not in ('image','video'):
                raise ValueError('Invalid selected media model')
            if (operation=='video') != (selected_kind=='video'):
                raise ValueError('Operation does not match the selected media model')
            if operation=='video' and 'i2v' in selected.casefold() and not args.get('reference'):
                raise ValueError('The selected image-to-video model needs an image reference')
            if operation=='video' and 't2v' in selected.casefold() and args.get('reference'):
                raise ValueError('The selected text-to-video model does not accept an image reference')
        target=delivery(args, video=operation=='video')
        w,h=sampling(*target,video=operation=='video')
        params={'prompt':args.get('prompt',''),'negative':args.get('negative',''),'seed':args.get('seed',random.randrange(2**32)), 'width':w,'height':h,'prefix':'rkt-agent/'+out.name}
        p=self.c['media'][mode]
        if not params['prompt'].strip(): raise ValueError('Prompt is required')
        with lease(gpu_lock(self.c,ROOT),self.c['limits']['gpu_wait'],self.notify):
            self.guard()
            if operation in ('create','edit'):
                if operation=='edit':
                    if not args.get('reference'): raise ValueError('Reference required')
                    params['reference']=self.upload(args['reference'])
                graph=self.load_workflow(p[operation],params)
            elif operation=='video':
                from .video_output import settings as video_settings
                video_settings(args)
                if args.get('reference'): params['reference']=self.upload(args['reference'])
                if p.get('video_workflow'):
                    graph=self.load_workflow(p['video_workflow'],params)
                else:
                    from .wan import graph as wan_graph
                    frames=args.get('frames',81)
                    if type(frames) is not int or not 5<=frames<=81 or (frames-1)%4: raise ValueError('Video frames must be 4n+1, 5–81')
                    graph=wan_graph(params['prompt'],params['negative'],w,h,frames,params['seed'],params['prefix'],params.get('reference'),mode=='quality')
            else: raise ValueError('Unknown media operation')
            atomic(out/'workflow.json',graph)
            files=self.execute(graph,out)
            if not finish_media(self.c) and self.idle():
                try: self.api('/free',{'unload_models':True,'free_memory':True})
                except Exception as e: self.notify('Output saved; Comfy free failed: '+str(e))
        if operation in ('create','edit'):
            resize_images(self.c,files,target)
        if operation=='video' and not p.get('video_workflow'):
            from .video_output import finalize
            for file in files:
                if Path(file).suffix.lower()=='.mp4':finalize(self.c,file,args,w,h)
        return {'files':files,'mode':mode,'operation':operation,**({'model':selected} if selected else {})}
    def speech(self,text,voice,project,mode):
        if not text.strip() or len(text)>5000: raise ValueError('Speech text must have 1–5000 chars')
        p=self.c['paths']; root=Path(p['tts_model_root']); ref=(root/'refs/main').read_text(encoding='ascii').strip()
        if not ref or any(c not in '0123456789abcdef' for c in ref.lower()): raise ValueError('Invalid snapshot')
        model=root/'snapshots'/ref
        if not (model/'config.json').is_file(): raise FileNotFoundError('TTS snapshot missing')
        out=self.output(project,'voice')
        spec={'out':str(out),'model':str(model),'instruct':voice or 'A clear neutral voice speaking Russian naturally.','seed':42,'lines':[{'id':'speech','text':text}],'limits':{'attempts':2,'line_budget_s':1500,'job_budget_s':1800}}
        atomic(out/'spec.json',spec)
        env=os.environ.copy(); env.update(HF_HOME=str(root.parents[1]),HF_HUB_OFFLINE='1',RKT_TTS_DEVICE=self.c['media'].get('tts_device','cpu'),PYTHONIOENCODING='utf-8')
        with (lease(gpu_lock(self.c,ROOT),self.c['limits']['gpu_wait'],self.notify) if self.c['media'].get('tts_device','cpu')!='cpu' else nullcontext()), (out/'worker.log').open('wb') as log:
            if self.c['media'].get('tts_device','cpu')!='cpu': self.guard()
            if self.c['media'].get('tts_persistent',False) and self.c['media'].get('tts_device','cpu')=='cpu':
                from .voice_pool import speech
                speech(self.c,out/'spec.json',env,self.notify)
            else:
                subprocess.run([p['tts_python'],'-X','utf8',p['tts_worker'],str(out/'spec.json')],env=env,stdout=log,stderr=subprocess.STDOUT,timeout=1800,check=True)
        status=json.loads((out/'status.json').read_text(encoding='utf-8')); wav=out/'speech.wav'
        if status.get('state')!='done' or not wav.is_file() or wav.stat().st_size<=44: raise RuntimeError('TTS did not create valid output')
        return {'files':[str(wav)],'mode':mode,'voice_metrics':{k:status[k] for k in ('warm','load_seconds','generation_seconds') if k in status},'note':'Configured TTS worker; no separate quality weights'}
