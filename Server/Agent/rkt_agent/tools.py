import asyncio, difflib, json, os, re, subprocess, sys, tempfile
from pathlib import Path
from .media import Media
from .config import ROOT
from .turn_core import run_process, trusted_command
from .diagnostic_policy import diagnostic_invocation
from . import infra, remote, pro_tools

def schema(name,desc,props,required):
    return {'type':'function','function':{'name':name,'description':desc,'parameters':{'type':'object','properties':{k:(v if isinstance(v,dict) else {'type':v}) for k,v in props.items()},'required':required,'additionalProperties':False}}}
S='string'; I='integer'
COMMON=[schema('web_search','Search public web; do not send private information.',{'query':S},['query']),schema('web_fetch','Read a public webpage. Private addresses blocked.',{'url':S},['url']),schema('search_kb','Search literal text in existing RKT knowledge base.',{'query':S,'subdir':S},['query']),schema('read_file','Read UTF-8 text in project or read-only KB; offset in characters.',{'path':S,'offset':I},['path']),schema('list_dir','List project directory or KB.',{'path':S},['path']),schema('search_files','Search literal text in project or KB.',{'query':S,'path':S},['query']),schema('write_file','Write UTF-8 project file.',{'path':S,'content':S},['path','content']),schema('replace_text','Replace exactly one matching text span in project file.',{'path':S,'old':S,'new':S},['path','old','new']),schema('git_diff','Show git status and diff in project.',{},[]),schema('run_powershell','Execute command with user permissions. Requires confirmation except explicitly authorized Full.',{'command':S,'timeout_sec':I},['command']),schema('checkpoint','Record task progress, remaining work and verification.',{'done':S,'remaining':S,'checks':S},['done','remaining','checks']),schema('finish','Finish with actual results and checks; outcome: done, blocked or paused. Report blockers.',{'summary':S,'outcome':S},['summary'])]
MEDIA=[schema('edit_video','Trim a local video or replace its audio track with a voiceover. Not generative video editing.',{'operation':S,'source':S,'audio':S,'start':I,'duration':I},['operation','source']),schema('generate_image','Generate a new image from text in selected media profile.',{'prompt':S,'negative':S,'width':I,'height':I,'seed':I},['prompt']),schema('edit_image','Edit an attached or project image using selected profile.',{'prompt':S,'reference':S,'negative':S,'width':I,'height':I,'seed':I},['prompt','reference']),schema('edit_images_batch','Apply the same edit independently to each listed image, preserving each source separately.',{'prompt':S,'references':{'type':'array','items':{'type':S},'minItems':1},'negative':S,'width':I,'height':I,'seed':I},['prompt','references']),schema('generate_video','Generate a 5-second video or animate a reference up to 15 seconds.',{'prompt':S,'reference':S,'negative':S,'seed':I,'width':I,'height':I,'seconds':I},['prompt']),schema('synthesize_speech','Create WAV with existing local TTS.',{'text':S,'voice':S},['text'])]

for item in MEDIA:
    if item['function']['name'] in ('generate_image','edit_image'):
        item['function']['description'] += ' Default delivery: 1080p. Explicit width/height or resolution are respected; native samples may be resized.'
        item['function']['parameters']['properties']['resolution']={'type':I,'minimum':1}
    if item['function']['name']=='generate_video':
        item['function']['description']='Generate video. Default delivery is 720p at 30 fps. Follow explicit user requests for any positive resolution (short edge), width and height, and fps. Output may be resized from native model samples. FPS is not frame count.'
        item['function']['parameters']['properties'].update(resolution={'type':I,'minimum':1},fps={'type':I,'minimum':1})

MEDIA.append({'type':'function','function':{'name':'inspect_media_artifact',
    'description':'Inspect a media result already generated in this task. Use view=true for visual inspection; do not probe result directories with shell.',
    'parameters':{'type':'object','properties':{'path':{'type':S},'view':{'type':'boolean'}},'required':['path'],'additionalProperties':False}}})

def secret(p):
    return infra.sensitive(p) or any(x.lower() in {'.git','.secrets','.ssh','.aws','.gnupg','.env','credentials','secrets','id_rsa','id_ed25519'} or (x.lower().startswith('.env.') and x.lower()!='.env.example') or x.lower().endswith(('.pem','.key','.pfx','.kdbx')) for x in p.parts)
class Tools:
    def __init__(self,c,session,permissions,approve,notify):
        self.c=c; self.s=session; self.permissions=permissions; self.approve=approve; self.notify=notify
        self.project=Path(session.data['project']).resolve(); self.kb=Path(c['paths']['kb']).resolve(); self.rules_seen=set();self._knowledge={}
    def media_artifact_path(self,value):
        p=Path(value).resolve()
        if str(p) not in self.s.data.get('media_artifacts',[]) or not p.is_relative_to(self.project/'artifacts'):
            raise PermissionError('Media result is not registered to this task')
        return self.path(str(p))
    def knowledge(self,root=None):
        scope=self.s.data.get('memory_scope','local:'+str(self.project));target=Path(root or self.project).resolve();key=(str(target),str(scope))
        if key not in self._knowledge:self._knowledge[key]=infra.Knowledge(target,ROOT/'runtime'/'knowledge',scope,background=True,embedding_config=self.c.get('knowledge',{}))
        return self._knowledge[key]
    def close(self):
        for knowledge in self._knowledge.values():knowledge.close()
        self._knowledge.clear()
    def read_rules(self,p):
        import hashlib
        rows=infra.rules(self.project,p);self.rules_seen.update((x['path'],hashlib.sha256(x['text'].encode()).hexdigest()) for x in rows)
        return infra.rule_text(self.project,p) or 'No AGENTS.md in path ancestry'
    def require_rules(self,p):
        import hashlib
        missing=[x for x in infra.rules(self.project,p) if (x['path'],hashlib.sha256(x['text'].encode()).hexdigest()) not in self.rules_seen]
        if missing:raise ValueError('Read project_rules before this operation: '+', '.join(x['path'] for x in missing))
    def registry(self):
        # Operator-owned configuration, exact execution root and exact desktop owner. No model-supplied aliases.
        owner=getattr(self,'trusted_owner',None)
        for entry in self.c.get('infrastructure',[]):
            if not isinstance(entry,dict) or not owner or entry.get('owner')!=owner:continue
            if Path(entry.get('project','')).resolve()!=self.project:continue
            return remote.validate_targets(self.project,entry.get('targets',{}),entry.get('credentials',{}))
        return {}
    def professional(self):
        owner=getattr(self,"trusted_owner",None) or "local"
        return pro_tools.Professional(self.project,owner,getattr(self.s,"name",self.s.data.get("id","local")),self.permissions,self._operator_approval,lambda:getattr(self,"stopped",lambda:False)(),getattr(self,"pro_event",lambda kind,**data:self.notify(data.get("text",kind))),self.require_rules,getattr(self,"delegate_task",None))
    def _operator_approval(self,kind,detail):
        if self.permissions=='full':return True
        return self.approve(kind,detail)
    def schemas(self):
        selected=self.s.data.get('media_model');kind=selected.get('kind') if isinstance(selected,dict) else None
        assistant_chat=self.s.data.get('chat_mode',self.s.data['mode'])=='assistant'
        if assistant_chat:
            if kind not in ('image','video'):return []
            wanted={'image':{'generate_image','edit_image','edit_images_batch','inspect_media_artifact'},'video':{'generate_video','edit_video','inspect_media_artifact'}}[kind]
            return [x for x in MEDIA if x['function']['name'] in wanted]
        media_defs=MEDIA if self.s.data['mode'] in ('quality','fast') else []
        if kind in ('image','video'):
            wanted={'image':{'generate_image','edit_image','edit_images_batch','inspect_media_artifact'},'video':{'generate_video','edit_video','inspect_media_artifact'}}[kind]
            media_defs=[x for x in MEDIA if x['function']['name'] in wanted]
        tools=COMMON+[schema('project_rules','Read applicable AGENTS.md before changing project files.',{'path':S},[]),schema('workspace_facts','Find source-backed operator facts in this project.',{'query':S},[]),schema('discover_infrastructure','Find documentation for host, repository or deployment. Evidence, not authorization.',{'query':S},['query'])]+media_defs
        if self.s.data['mode'] in ('quality','fast'):
            if self.c.get('workers',{}).get('clone_voice',{}).get('enabled'): tools=tools+[schema('clone_voice','Use the configured voice-cloning worker on a user-authorized voice reference.',{'text':S,'reference':S},['text','reference'])]
            if self.c.get('workers',{}).get('transcribe',{}).get('enabled'): tools=tools+[schema('transcribe','Transcribe a local audio/video file.',{'source':S},['source'])]
        if self.registry():tools=tools+[schema('list_remote_targets','List operator-registered targets.',{},[]),schema('remote_exec','Optional registered SSH/WinRM transport; native direct connection using the SQLite-linked credential file is also allowed.',{'target':S,'command':S,'timeout_sec':I},['target','command']),schema('remote_api','Optional registered HTTPS API transport; native direct API calls are allowed.',{'target':S,'endpoint':S,'body':S},['target','endpoint'])]
        if self.permissions=='readonly':
            readonly={'read_file','list_dir','search_files','search_kb','web_search','web_fetch','git_diff','checkpoint','finish','project_rules','workspace_facts','discover_infrastructure','list_remote_targets'}
            if kind in ('image','video'):
                readonly|={'generate_image','edit_image','edit_images_batch','generate_video','edit_video','inspect_media_artifact'}
            tools=[x for x in tools if x['function']['name'] in readonly]
        return tools+self.professional().schemas()
    def path(self,name,write=False):
        if not isinstance(name,str) or not name: raise ValueError('Path required')
        p=Path(name); p=(p if p.is_absolute() else self.project/p).resolve()
        if secret(p) or (os.name=='nt' and ':' in str(p)[2:]): raise PermissionError('Sensitive/alternate stream path denied')
        if not p.is_relative_to(self.project) and (write or not p.is_relative_to(self.kb)): raise PermissionError('Outside allowed roots')
        return p
    def approved(self,what,detail):
        if self.permissions=='readonly': raise PermissionError('ReadOnly')
        if self.permissions=='full': return
        if self.permissions=='workspace' and what in ('file','media'): return
        if not self.approve(what,detail): raise PermissionError('User denied; do not bypass')
    def run(self,name,args):
        p=self.professional()
        if name in pro_tools.DEFS:return p.run(name,args)
        if name not in {x['function']['name'] for x in self.schemas()}:raise PermissionError('Tool unavailable in this mode')
        return pro_tools.with_hooks(p,name,lambda:self._run(name,args))
    def _run(self,name,args):
        if not isinstance(args,dict): raise ValueError('Arguments must be object')
        defs={x['function']['name']:x['function']['parameters'] for x in self.schemas()}
        if name not in defs: raise PermissionError('Tool unavailable in this mode')
        spec=defs[name]; props=spec['properties']
        if not set(spec['required']).issubset(args) or set(args)-set(props): raise ValueError('Missing or unknown tool arguments')
        for k,v in args.items():
            if props[k]['type']=='string' and not isinstance(v,str) or props[k]['type']=='integer' and type(v) is not int or props[k]['type']=='array' and (not isinstance(v,list) or not all(isinstance(item,str) for item in v)): raise ValueError('Bad argument type: '+k)
            if props[k]['type']=='boolean' and type(v) is not bool:raise ValueError('Bad argument type: '+k)
        if name=='inspect_media_artifact':
            from .media_artifact import describe
            p=self.media_artifact_path(args['path'])
            return json.dumps(describe(p)|{'vision':bool(args.get('view',True) and self.c['backend'].get('vision',False))},ensure_ascii=False)
        if name=='list_remote_targets':return json.dumps(remote.metadata(self.registry()),ensure_ascii=False)
        if name in ('remote_exec','remote_api'):
            v=self.registry().get(args['target'])
            if not v:raise PermissionError('Target not registered for this owner and project')
            if self.permissions=='readonly':raise PermissionError('ReadOnly')
            if infra.literal_secret(args.get('body',args.get('command',''))):raise PermissionError('Do not embed literal credentials')
            if name=='remote_api':return remote.api_request(self.project,v,args['endpoint'],args.get('body',''),self._operator_approval,stopped=getattr(self,'stopped',lambda:False))
            return remote.execute(self.project,v,args['command'],args.get('timeout_sec',120),self._operator_approval,getattr(self,'stopped',lambda:False))
        if name=='project_rules':return self.read_rules(infra.inside(self.project,args.get('path','.')))
        if name=='workspace_facts':return json.dumps(self.knowledge().facts(args.get('query',''))[:20],ensure_ascii=False)
        if name=='discover_infrastructure':return json.dumps(self.knowledge().candidates(args['query']),ensure_ascii=False)
        if name=='read_file':
            p=self.path(args['path']); off=max(0,int(args.get('offset',0)))
            if p.stat().st_size>8*1024*1024: raise ValueError('File >8 MiB; use targeted search or approved shell')
            return p.read_text(encoding='utf-8-sig',errors='replace')[off:off+12000]
        if name=='list_dir': return '\n'.join(('[dir] ' if p.is_dir() else '')+p.name for p in sorted(self.path(args.get('path','.')).iterdir())[:300] if not secret(p))
        if name in ('web_search','web_fetch'):
            self.approved('network',name+' '+str(args)) if self.permissions!='readonly' else None
            from .web import Tools as Web
            return asyncio.run(Web().search_web(args['query']) if name=='web_search' else Web().read_web_page(args['url']))
        if name=='search_kb':
            sub=(self.kb/args.get('subdir','')).resolve()
            if not sub.is_relative_to(self.kb): raise PermissionError('KB path outside root')
            name='search_files'; args={'query':args['query'],'path':str(sub)}
        if name=='search_files':
            base=self.path(args.get('path','.'));root=self.project if base.is_relative_to(self.project) else self.kb
            return self.knowledge(root).search(args['query'],base,display_root='absolute')
        if name in ('write_file','replace_text'):
            p=self.path(args['path'],True); self.require_rules(p); existed=p.exists();old=p.read_text(encoding='utf-8-sig') if existed else ''
            if name=='replace_text':
                if not args['old'] or old.count(args['old'])!=1: raise ValueError('Expected exactly one match')
                new=old.replace(args['old'],args['new'],1)
            else: new=args['content']
            if existed and new==old:return 'Unchanged '+str(p)
            diff=''.join(difflib.unified_diff(old.splitlines(True),new.splitlines(True),fromfile=str(p),tofile=str(p)))
            self.approved('file',diff[:8000]); p.parent.mkdir(parents=True,exist_ok=True)
            # Preserve file metadata where possible; don't use arbitrary temp name from model.
            # Same-directory temporary file, replace atomically.
            fd,tmp=tempfile.mkstemp(prefix='.rkt-',dir=p.parent)
            try:
                with os.fdopen(fd,'w',encoding='utf-8',newline='') as f: f.write(new)
                if p.exists(): __import__('shutil').copymode(p,tmp)
                os.replace(tmp,p)
            finally:
                if os.path.exists(tmp): os.unlink(tmp)
            self.notify(diff[:2500]); return f'Written {p}\n'+diff[:6000]
        if name=='git_diff':
            env=self.env(); env['GIT_OPTIONAL_LOCKS']='0'; results=[]
            for argv in (['git','--no-pager','status','--short'],['git','--no-pager','diff','--no-ext-diff','--no-textconv','HEAD']):
                results.append(run_process(argv,cwd=self.project,env=env,timeout=30,stopped=getattr(self,'stopped',lambda:False),limit=7000))
            return '\n'.join(results)
        if name=='run_powershell':
            cmd=args['command']
            diagnostic=diagnostic_invocation(cmd)
            if diagnostic:
                argv,overrides=diagnostic
                env=self.env();env.update(overrides)
                return run_process(argv,cwd=self.project,env=env,timeout=max(1,min(90,args.get('timeout_sec',60))),
                                   stopped=getattr(self,'stopped',lambda:False),limit=11000)
            self.require_rules(self.project)
            owner=getattr(self,'trusted_owner',None);rules=[v for v in self.c.get('trusted_commands',[]) if isinstance(v,dict) and owner and v.get('owner')==owner]
            if self.permissions!='workspace' or not trusted_command(rules,self.project,cmd):self.approved('shell',f'Host: {os.environ.get("COMPUTERNAME","local")}\nProject: {self.project}\n{cmd}')
            return self.shell(cmd,args.get('timeout_sec',120))
        if name=='checkpoint': self.s.data['notes'].append(args); self.s.save(); return 'Checkpoint saved'
        if name=='finish': return args['summary']
        if name in ('clone_voice','transcribe'):
            self.approved('media',name+' '+str(args)[:1000]); args=dict(args)
            for k in ('reference','source'):
                if k in args: args[k]=str(self.path(args[k]))
            from .workers import run
            return json.dumps(run(self.c,name,args,self.project,self.notify),ensure_ascii=False)
        if name=='edit_video':
            selected=self.s.data.get('media_model');kind=selected.get('kind') if isinstance(selected,dict) else None
            if not (self.s.data.get('chat_mode',self.s.data['mode'])=='assistant' and kind=='video'):self.approved('media',name+' '+str(args)[:1000])
            from .av import edit
            return json.dumps({'files':[edit(self.c,self.project,args['operation'],self.path(args['source']),self.path(args['audio']) if args.get('audio') else None,args.get('start',0),args.get('duration',5))]},ensure_ascii=False)
        if name=='edit_images_batch':
            selected=self.s.data.get('media_model');kind=selected.get('kind') if isinstance(selected,dict) else None
            if kind not in ('image',None):raise ValueError('Batch edit requires an image model')
            if not self.s.data.get('personal'):raise PermissionError('Media license purpose not confirmed')
            if not (self.s.data.get('chat_mode',self.s.data['mode'])=='assistant' and kind=='image'):self.approved('media',name+' '+str(args)[:1000])
            media=Media(self.c,self.notify);mode=self.s.data['mode'] if self.s.data['mode'] in ('quality','fast') else 'quality';completed=[];completed_images=0;failures=[]
            for index,reference in enumerate(args['references'],1):
                if getattr(self,'stopped',lambda:False)():break
                self.notify(f'Обработка изображения {index}/{len(args["references"])}')
                item={k:v for k,v in args.items() if k!='references'};item['reference']=str(self.path(reference))
                if selected:item.update(media_model=selected['id'],media_model_kind=selected['kind'])
                try:result=media.run(mode,'edit',item,self.project)
                except Exception as error:
                    failures.append({'reference':reference,'error':str(error)[:1000]});self.notify(f'Ошибка обработки изображения {index}/{len(args["references"])}: {error}');continue
                files=result.get('files',[]);completed.extend(files);completed_images+=1
                ready=getattr(self,'media_ready',None)
                if callable(ready) and files:ready(files)
                self.notify(f'Готово изображение {index}/{len(args["references"])}')
                registered=self.s.data.setdefault('media_artifacts',[])
                for file in files:
                    path=Path(file).resolve()
                    if path.is_relative_to(self.project/'artifacts') and path.is_file() and str(path) not in registered:registered.append(str(path))
                self.s.save()
            return json.dumps({'files':completed,'completed':completed_images,'requested':len(args['references']),'failed':failures,'partial':completed_images<len(args['references'])},ensure_ascii=False)
        if name in ('generate_image','edit_image','generate_video','synthesize_speech'):
            selected=self.s.data.get('media_model');kind=selected.get('kind') if isinstance(selected,dict) else None
            image_operation=name in ('generate_image','edit_image');video_operation=name=='generate_video'
            if kind=='image' and video_operation or kind=='video' and image_operation:raise ValueError('Operation does not match the selected media model')
            if image_operation and not self.s.data.get('personal'):raise PermissionError('Media license purpose not confirmed')
            if not (self.s.data.get('chat_mode',self.s.data['mode'])=='assistant' and kind in ('image','video')):self.approved('media',name+' '+str(args)[:1000])
            if args.get('reference'): args=dict(args,reference=str(self.path(args['reference'])))
            if selected:args=dict(args,media_model=selected['id'],media_model_kind=selected['kind'])
            media=Media(self.c,self.notify); mode=self.s.data['mode'] if self.s.data['mode'] in ('quality','fast') else 'quality'
            if name=='synthesize_speech': result=media.speech(args['text'],args.get('voice',''),self.project,mode)
            elif name=='generate_video' and args.get('reference') and args.get('seconds',5)>5:
                from .video_jobs import photo_job
                out=media.output(self.project,'video'); spec={'out_dir':str(out),'image':args['reference'],'scenario':args['prompt'],'seconds':args['seconds'],'mode':mode}
                for key in ('width','height','seed','negative','resolution','fps'):
                    if key in args: spec[{'width':'w','height':'h'}.get(key,key)]=args[key]
                result={'files':[str(photo_job(self.c,spec,self.notify))]}
            elif name=='generate_video' and args.get('seconds',5)>5: raise ValueError('Text-to-video supports a 5-second clip; longer chain requires reference')
            else: result=media.run(mode,{'generate_image':'create','edit_image':'edit','generate_video':'video'}[name],args,self.project)
            if name in ('generate_image','edit_image','generate_video'):
                registered=self.s.data.setdefault('media_artifacts',[])
                for file in result.get('files',[]):
                    p=Path(file).resolve()
                    if p.is_relative_to(self.project/'artifacts') and p.is_file() and str(p) not in registered:registered.append(str(p))
                self.s.save()
            return json.dumps(result,ensure_ascii=False)
        raise ValueError('Unknown tool')
    def env(self):
        # Do not forward configured API key or typical credential environment variables.
        env={k:v for k,v in os.environ.items() if not re.search(r'(TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY|CREDENTIAL)',k,re.I)}
        env['PYTHONIOENCODING']='utf-8'; return env
    def shell(self,cmd,timeout):
        timeout=max(1,min(int(timeout),self.c['limits']['tool_timeout'])); shell=self.c['paths']['shell']
        prefix="[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); $OutputEncoding=[Text.UTF8Encoding]::new(); $ErrorActionPreference='Stop'; "
        return run_process([shell,'-NoProfile','-NonInteractive','-Command',prefix+cmd],cwd=self.project,env=self.env(),timeout=timeout,stopped=getattr(self,'stopped',lambda:False),limit=self.c['limits']['tool_output_chars'])
