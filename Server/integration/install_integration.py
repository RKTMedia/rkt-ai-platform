"""Surgical, idempotent integration against the 1.1.0 clean source. No data replacement."""
import argparse, ast, shutil
from pathlib import Path

TELEMETRY_PATCHES=[("c=self.c; kind=c['kind']; start=time.monotonic(); text=''; reasoning=''; calls=[]; usage={}; done=False", "c=self.c; kind=c['kind']; start=time.monotonic(); text=''; reasoning=''; calls=[]; usage={}; done=False; first_token=None"), ("'generation_seconds':(data.get('eval_duration') or 0)/1e9}", "'generation_seconds':(data.get('eval_duration') or 0)/1e9,'load_seconds':(data['load_duration']/1e9 if isinstance(data.get('load_duration'),(int,float)) else None),'prompt_seconds':(data['prompt_eval_duration']/1e9 if isinstance(data.get('prompt_eval_duration'),(int,float)) else None)}"), ('                if delta: on_text(delta)', '                if delta:\n                    if first_token is None:first_token=time.monotonic()-start\n                    on_text(delta)'), ("        usage['model']=c['model']", "        if first_token is not None:usage['first_token_seconds']=round(first_token,3)\n        usage['model']=c['model']")]

def transform(root):
    p=root/'rkt_agent'; changes={}
    if 'from . import infra, remote' in (p/'tools.py').read_text(encoding='utf-8-sig') and 'self.tools.read_rules(p)' in (p/'engine.py').read_text(encoding='utf-8-sig'):
        return {q:q.read_text(encoding='utf-8-sig') for q in p.glob('*.py') if q.name in ('tools.py','engine.py')}

    def edit(name,replacements):
        path=p/name; source=changes.get(path,path.read_text(encoding='utf-8-sig')); new=source
        for old,repl in replacements:
            if repl in new: continue
            if new.count(old)!=1: raise RuntimeError(f'{path}: expected exact 1.1.0 insertion point not found; merge manually, no files changed')
            new=new.replace(old,repl,1)
        ast.parse(new); changes[path]=new
    if 'from .turn_core import run_turn' in (p/'engine.py').read_text(encoding='utf-8-sig'):
        changes[p/'engine.py']=(p/'engine.py').read_text(encoding='utf-8-sig')
    else: edit('engine.py', [
        ('from .locking import lease','from .locking import lease\nfrom .residency import prepare_llm'),
        ('            m,_=self.backend.chat(msgs,[],ctx,lambda _:None)','            prepare_llm(self.c)\n            m,_=self.backend.chat(msgs,[],ctx,lambda _:None)'),
        ('                    m,usage=self.backend.chat(msgs,self.tools.schemas(),ctx,self.on_text)','                    prepare_llm(self.c)\n                    m,usage=self.backend.chat(msgs,self.tools.schemas(),ctx,self.on_text)')])
    edit('media.py', [
        ('from .locking import lease','from .locking import lease\nfrom .residency import prepare_media, finish_media'),
        ('    def guard(self):\n        b=', '    def guard(self):\n        if prepare_media(self.c): return\n        b='),
        ("            if self.idle():\n                try: self.api('/free'", "            if not finish_media(self.c) and self.idle():\n                try: self.api('/free'")])
    edit('video_jobs.py',[
        ('from .media import Media','from .media import Media\nfrom .residency import finish_media'),
        ('def release(media):\n    if media.idle():','def release(media):\n    if not finish_media(media.c) and media.idle():')])
    # 2.3 shared recovery and finish outcome support; compatible with clean 1.1 and integrated 2.2.
    session_path=p/'session.py'; source=session_path.read_text(encoding='utf-8-sig')
    if 'from .turn_core import recover_session' not in source:
        tree=ast.parse(source); cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Session'); node=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='recover'); lines=source.splitlines(keepends=True)
        lines[node.lineno-1:node.end_lineno]=["    def recover(self):\n        from .turn_core import recover_session\n        return recover_session(self)\n"]; source=''.join(lines)
        ast.parse(source); changes[session_path]=source
    edit('tools.py',[("Finish with actual results and tests; report blockers.',{'summary':S}","Finish with actual results and checks; outcome: done, blocked or paused. Report blockers.',{'summary':S,'outcome':S}")])
    path=p/'engine.py'; source=changes[path]
    if 'from .turn_core import run_turn' not in source:
        start=source.index('    def turn(self,question=None,attachments=None):')
        body=source[start:]; a=body.index('                with lease('); b=body.index('                self.stats=usage;',a)
        import textwrap
        inference=textwrap.dedent(body[a:b]); inference=inference.replace('m,usage=self.backend.chat(msgs,self.tools.schemas(),ctx,self.on_text)','return self.backend.chat(msgs,tools,ctx,on_text)')
        source=source[:start]+'    def infer(self,msgs,tools,ctx,on_text):\n'+textwrap.indent(inference,'        ')+'    def turn(self,question=None,attachments=None):\n        return run_turn(self,question,attachments)\n'
        source=source.replace('from .residency import prepare_llm','from .residency import prepare_llm\nfrom .turn_core import run_turn, context_messages, estimate')
        source=source[:source.index('def estimate(')]+source[source.index('class Engine:'):] 
        ast.parse(source); changes[path]=source
    # 1.3: narrowly scoped source migration; no wholesale replacement of installed code.
    edit('engine.py', [("    def __init__(self,c,session,permissions='confirm',approve=lambda a,b:False,notify=print,on_text=lambda s:print(s,end='',flush=True),backend=None):\n        self.c=c; self.s=session; self.notify=notify; self.on_text=on_text; self.tools=Tools(c,session,permissions,approve,notify); self.backend=backend or Backend(c['backend']); self.stats={}\n    def prompt(self):\n        d=self.s.data; p=Path(d['project']); system=SYSTEM+'\\nMode: '+d['mode']+'\\nProject: '+str(p)+'\\nPermissions: '+self.tools.permissions+'\\nCommands execute on this machine, not automatically on remote systems.'\n", "    def __init__(self,c,session,permissions='confirm',approve=lambda a,b:False,notify=print,on_text=lambda s:print(s,end='',flush=True),backend=None):\n        self.c=c; self.s=session; self.notify=notify; self.on_text=on_text; self.tools=Tools(c,session,permissions,approve,notify); self.backend=backend or Backend(c['backend']); self.stats={}\n        # CLI/automation sessions share only the same local operator and project; desktop sets its own scope first.\n        self.s.data.setdefault('memory_scope','local:'+str(Path(self.s.data['project']).resolve()))\n    def prompt(self):\n        d=self.s.data; p=Path(d['project']); system=SYSTEM+'\\nMode: '+d['mode']+'\\nProject: '+str(p)+'\\nPermissions: '+self.tools.permissions+'\\nCommands execute on this machine, not automatically on remote systems.'\n"), ("        d['compact_summary']=m['content'][:10000]; d['compact_at']=len(d['messages']); self.s.save(); return 'Compact summary saved; original transcript preserved.'\n    def infer(self,msgs,tools,ctx,on_text):\n        with lease(gpu_lock(self.c,ROOT),self.c['limits']['gpu_wait'],self.notify):\n            # No LLM inference while a previous Comfy job is still active (including aborted client).\n            deadline=time.monotonic()+self.c['limits']['gpu_wait']; announced=False\n            while True:\n                try: q=get_json(self.c['comfy_url'].rstrip('/')+'/queue',timeout=2)\n                except OSError: q={}\n", "        d['compact_summary']=m['content'][:10000]; d['compact_at']=len(d['messages']); self.s.save(); return 'Compact summary saved; original transcript preserved.'\n    def infer(self,msgs,tools,ctx,on_text):\n        wait=max(.1,min(self.c['limits']['gpu_wait'],getattr(self,'deadline',time.monotonic()+self.c['limits']['gpu_wait'])-time.monotonic()))\n        with lease(gpu_lock(self.c,ROOT),wait,self.notify):\n            # No LLM inference while a previous Comfy job is still active (including aborted client).\n            deadline=min(time.monotonic()+self.c['limits']['gpu_wait'],getattr(self,'deadline',float('inf'))); announced=False\n            while True:\n                if getattr(self.tools,'stopped',lambda:False)():raise KeyboardInterrupt('Stopped while waiting for GPU')\n                try: q=get_json(self.c['comfy_url'].rstrip('/')+'/queue',timeout=2)\n                except OSError: q={}\n")])
    edit('session.py', [("        path=self.path.with_suffix('.jsonl'); path.parent.mkdir(parents=True,exist_ok=True)\n        with path.open('a',encoding='utf-8') as f: f.write(json.dumps({'at':time.time(),'event':kind,**fields},ensure_ascii=False)+'\\n')\n    def recover(self):\n        from .turn_core import recover_session\n", "        path=self.path.with_suffix('.jsonl'); path.parent.mkdir(parents=True,exist_ok=True)\n        with path.open('a',encoding='utf-8') as f: f.write(json.dumps({'at':time.time(),'event':kind,**fields},ensure_ascii=False)+'\\n')\n    def memory_sources(self):\n        # Never share memory across device owners, project roots or execution contours.\n        scope=self.data.get('memory_scope')\n        if not scope:return []\n        result=[]\n        for p in self.path.parent.glob('*.json'):\n            if p==self.path:continue\n            try:\n                if p.stat().st_size>64*1024*1024:continue\n                d=json.loads(p.read_text(encoding='utf-8-sig'))\n                if d.get('memory_scope')==scope and d.get('project')==self.data.get('project'):result.extend(d.get('task_memory',[]))\n            except (OSError,ValueError):continue\n        return result\n    def recover(self):\n        from .turn_core import recover_session\n")])
    edit('tools.py', [('from .media import Media\nfrom .config import ROOT\n\ndef schema(name,desc,props,required):\n', 'from .media import Media\nfrom .config import ROOT\nfrom .turn_core import run_process, trusted_command\n\ndef schema(name,desc,props,required):\n'), ("            return '\\n'.join(hits) or 'No matches'\n        if name in ('write_file','replace_text'):\n            p=self.path(args['path'],True); old=p.read_text(encoding='utf-8-sig') if p.exists() else ''\n            if name=='replace_text':\n                if not args['old'] or old.count(args['old'])!=1: raise ValueError('Expected exactly one match')\n                new=old.replace(args['old'],args['new'],1)\n            else: new=args['content']\n            diff=''.join(difflib.unified_diff(old.splitlines(True),new.splitlines(True),fromfile=str(p),tofile=str(p)))\n            self.approved('file',diff[:8000]); p.parent.mkdir(parents=True,exist_ok=True)\n", "            return '\\n'.join(hits) or 'No matches'\n        if name in ('write_file','replace_text'):\n            p=self.path(args['path'],True); existed=p.exists();old=p.read_text(encoding='utf-8-sig') if existed else ''\n            if name=='replace_text':\n                if not args['old'] or old.count(args['old'])!=1: raise ValueError('Expected exactly one match')\n                new=old.replace(args['old'],args['new'],1)\n            else: new=args['content']\n            if existed and new==old:return 'Unchanged '+str(p)\n            diff=''.join(difflib.unified_diff(old.splitlines(True),new.splitlines(True),fromfile=str(p),tofile=str(p)))\n            self.approved('file',diff[:8000]); p.parent.mkdir(parents=True,exist_ok=True)\n"), ('            env=self.env(); env[\'GIT_OPTIONAL_LOCKS\']=\'0\'; results=[]\n            for argv in ([\'git\',\'--no-pager\',\'status\',\'--short\'],[\'git\',\'--no-pager\',\'diff\',\'--no-ext-diff\',\'--no-textconv\',\'HEAD\']):\n                p=subprocess.run(argv,cwd=self.project,env=env,capture_output=True,timeout=30); results.append(f\'exit={p.returncode}\\n\'+(p.stdout+p.stderr).decode(\'utf-8\',\'replace\')[:7000])\n            return \'\\n\'.join(results)\n        if name==\'run_powershell\':\n            cmd=args[\'command\']; self.approved(\'shell\',f\'Host: {os.environ.get("COMPUTERNAME","local")}\\nProject: {self.project}\\n{cmd}\')\n            return self.shell(cmd,args.get(\'timeout_sec\',120))\n        if name==\'checkpoint\': self.s.data[\'notes\'].append(args); self.s.save(); return \'Checkpoint saved\'\n', '            env=self.env(); env[\'GIT_OPTIONAL_LOCKS\']=\'0\'; results=[]\n            for argv in ([\'git\',\'--no-pager\',\'status\',\'--short\'],[\'git\',\'--no-pager\',\'diff\',\'--no-ext-diff\',\'--no-textconv\',\'HEAD\']):\n                results.append(run_process(argv,cwd=self.project,env=env,timeout=30,stopped=getattr(self,\'stopped\',lambda:False),limit=7000))\n            return \'\\n\'.join(results)\n        if name==\'run_powershell\':\n            cmd=args[\'command\'];\n            owner=getattr(self,\'trusted_owner\',None);rules=[v for v in self.c.get(\'trusted_commands\',[]) if isinstance(v,dict) and owner and v.get(\'owner\')==owner]\n            if self.permissions!=\'workspace\' or not trusted_command(rules,self.project,cmd):self.approved(\'shell\',f\'Host: {os.environ.get("COMPUTERNAME","local")}\\nProject: {self.project}\\n{cmd}\')\n            return self.shell(cmd,args.get(\'timeout_sec\',120))\n        if name==\'checkpoint\': self.s.data[\'notes\'].append(args); self.s.save(); return \'Checkpoint saved\'\n'), ('        timeout=max(1,min(int(timeout),self.c[\'limits\'][\'tool_timeout\'])); shell=self.c[\'paths\'][\'shell\']\n        prefix="[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); $OutputEncoding=[Text.UTF8Encoding]::new(); $ErrorActionPreference=\'Stop\'; "\n        try:\n            p=subprocess.run([shell,\'-NoProfile\',\'-NonInteractive\',\'-Command\',prefix+cmd],cwd=self.project,env=self.env(),capture_output=True,timeout=timeout)\n            return f\'exit={p.returncode}\\n\'+(p.stdout+p.stderr).decode(\'utf-8\',\'replace\')[-self.c[\'limits\'][\'tool_output_chars\']:]\n        except subprocess.TimeoutExpired: return \'TIMEOUT; child processes may remain. Inspect state before retrying.\'\n', '        timeout=max(1,min(int(timeout),self.c[\'limits\'][\'tool_timeout\'])); shell=self.c[\'paths\'][\'shell\']\n        prefix="[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); $OutputEncoding=[Text.UTF8Encoding]::new(); $ErrorActionPreference=\'Stop\'; "\n        return run_process([shell,\'-NoProfile\',\'-NonInteractive\',\'-Command\',prefix+cmd],cwd=self.project,env=self.env(),timeout=timeout,stopped=getattr(self,\'stopped\',lambda:False),limit=self.c[\'limits\'][\'tool_output_chars\'])\n')])
    edit('backend.py', [("            if 'reasoning_effort' in c: body['reasoning_effort']=c['reasoning_effort']\n        key=os.getenv(c.get('key_env','RKT_LLM_API_KEY')); parts={}\n        with request(c['url'].rstrip('/')+route,body,c['timeout'],key) as r:\n            for raw in r:\n                line=raw.decode('utf-8').strip()\n                if not line: continue\n", "            if 'reasoning_effort' in c: body['reasoning_effort']=c['reasoning_effort']\n        key=os.getenv(c.get('key_env','RKT_LLM_API_KEY')); parts={}\n        timeout=max(1,min(c['timeout'],getattr(self,'deadline',time.monotonic()+c['timeout'])-time.monotonic()))\n        with request(c['url'].rstrip('/')+route,body,timeout,key) as r:\n            for raw in r:\n                if getattr(self,'stopped',lambda:False)():raise KeyboardInterrupt('Inference cancelled')\n                line=raw.decode('utf-8').strip()\n                if not line: continue\n"), ("        if not done: raise RuntimeError('Stream interrupted; no tools executed from incomplete response')\n        if kind=='openai': calls=[normalize_call(v['name'],v['args'],v['id']) for _,v in sorted(parts.items())]\n        usage['wall_seconds']=round(time.monotonic()-start,2)\n        if usage.get('completion_tokens') and usage.get('generation_seconds'): usage['tokens_per_second']=round(usage['completion_tokens']/usage['generation_seconds'],2)\n", "        if not done: raise RuntimeError('Stream interrupted; no tools executed from incomplete response')\n        if kind=='openai': calls=[normalize_call(v['name'],v['args'],v['id']) for _,v in sorted(parts.items())]\n        usage['model']=c['model']\n        usage['wall_seconds']=round(time.monotonic()-start,2)\n        if usage.get('completion_tokens') and usage.get('generation_seconds'): usage['tokens_per_second']=round(usage['completion_tokens']/usage['generation_seconds'],2)\n")])
    # Apply new code only after previous integrations have been staged successfully.
    try:from .infra_upgrade import PATCHES
    except ImportError:from infra_upgrade import PATCHES
    for name,pairs in PATCHES.items():edit(name,pairs)
    return changes

def install(root):
    changes=transform(root)
    try:from .pro_upgrade import PATCHES as PRO
    except ImportError:from pro_upgrade import PATCHES as PRO
    for name,pairs in PRO.items():
        path=root/"rkt_agent"/name;new=changes.get(path,path.read_text(encoding="utf-8-sig"))
        for old,repl in pairs:
            if repl in new:continue
            if new.count(old)!=1:raise RuntimeError(f"{path}: professional insertion point not found; no files changed")
            new=new.replace(old,repl,1)
        ast.parse(new);changes[path]=new
    path=root/'rkt_agent/backend.py';new=changes.get(path,path.read_text(encoding='utf-8-sig'))
    for old,repl in TELEMETRY_PATCHES:
        if repl in new:continue
        if new.count(old)!=1:raise RuntimeError(f'{path}: telemetry insertion point not found; no files changed')
        new=new.replace(old,repl,1)
    if "opts=c.get('request_options',{})" not in new:
        marker="        key=os.getenv(c.get('key_env','RKT_LLM_API_KEY')); parts={}"
        if new.count(marker)!=1:raise RuntimeError('Backend request options insertion point not found')
        new=new.replace(marker,"        opts=c.get('request_options',{})\n        if kind=='ollama':\n            for k,v in opts.items():\n                key={'max_tokens':'num_predict'}.get(k,k)\n                body['options'][key]=[v] if k=='stop' and isinstance(v,str) else v\n        else:body.update(opts)\n"+marker,1)
    if 'def cancellable_response(' not in new:
        canonical=(Path(__file__).resolve().parents[1]/'Agent'/'rkt_agent'/'backend.py').read_text(encoding='utf-8')
        helper=canonical[canonical.index('@contextmanager\ndef cancellable_response('):canonical.index('def get_json(')]
        new='import threading, socket\nfrom contextlib import contextmanager\n'+new
        new=new.replace('def get_json(',helper+'def get_json(',1)
        old="with request(c['url'].rstrip('/')+route,body,timeout,key) as r:"
        if new.count(old)!=1:raise RuntimeError('Backend cancellation insertion point not found')
        new=new.replace(old,"with request(c['url'].rstrip('/')+route,body,timeout,key) as r, cancellable_response(r,getattr(self,'stopped',lambda:False)):",1)
    ast.parse(new);changes[path]=new
    for name in ('engine.py','media.py','workers.py','video_jobs.py'):
        path=root/'rkt_agent'/name; new=changes.get(path,path.read_text(encoding='utf-8-sig'))
        new=new.replace('from .locking import lease\n','from .locking import fair_lease as lease\n')
        if name in ('media.py','workers.py') and 'from contextlib import nullcontext' not in new:
            new=new.replace('from .locking import fair_lease as lease\n','from .locking import fair_lease as lease\nfrom contextlib import nullcontext\n')
        if name=='workers.py':new=new.replace("with lease(gpu_lock(c,ROOT),c['limits']['gpu_wait'],notify),","with (lease(gpu_lock(c,ROOT),c['limits']['gpu_wait'],notify) if spec.get('gpu',True) else nullcontext()),")
        if name=='media.py':new=new.replace("with lease(gpu_lock(self.c,ROOT),self.c['limits']['gpu_wait'],self.notify), (out/'worker.log').open('wb') as log:","with (lease(gpu_lock(self.c,ROOT),self.c['limits']['gpu_wait'],self.notify) if self.c['media'].get('tts_device','cpu')!='cpu' else nullcontext()), (out/'worker.log').open('wb') as log:")
        if name=='media.py':
            old="            subprocess.run([p['tts_python'],'-X','utf8',p['tts_worker'],str(out/'spec.json')],env=env,stdout=log,stderr=subprocess.STDOUT,timeout=1800,check=True)"
            replacement="            if self.c['media'].get('tts_persistent',False) and self.c['media'].get('tts_device','cpu')=='cpu':\n                from .voice_pool import speech\n                speech(self.c,out/'spec.json',env,self.notify)\n            else:\n    "+old
            if replacement not in new:
                if new.count(old)!=1:raise RuntimeError('TTS integration insertion point not found')
                new=new.replace(old,replacement,1)
            new=new.replace("return {'files':[str(wav)],'mode':mode,'note':'Configured TTS worker; no separate quality weights'}", "return {'files':[str(wav)],'mode':mode,'voice_metrics':{k:status[k] for k in ('warm','load_seconds','generation_seconds') if k in status},'note':'Configured TTS worker; no separate quality weights'}")
        if name=='engine.py':
            comment='            # No LLM inference while a previous Comfy job is still active (including aborted client).'
            if comment in new:
                start=new.index(comment);end=new.index('            prepare_llm(self.c)',start)
                if 'get_json(' in new[start:end] and 'while True:' in new[start:end]:
                    new=new[:start]+"            if getattr(self.tools,'stopped',lambda:False)():raise KeyboardInterrupt('Stopped while waiting for GPU')\n            self.notify('Подготовка модели')\n"+new[end:]
        ast.parse(new);changes[path]=new
    for path,new in changes.items():
        if path.read_text(encoding='utf-8-sig')!=new: path.write_text(new,encoding='utf-8')
    for filename in ('locking.py','residency.py','gpu_exec.py','voice_pool.py','voice_worker.py','documents.py','permission_engine.py'):
        shutil.copyfile(Path(__file__).with_name(filename),root/'rkt_agent'/filename)
    shutil.copyfile(Path(__file__).with_name('turn_core.py'),root/'rkt_agent/turn_core.py')
    for name in ('infra.py','remote.py','winrm.ps1','pro_tools.py','pro_admin.py','mcp_server.py'):
        shutil.copyfile(Path(__file__).with_name(name),root/'rkt_agent'/name)
    shutil.copyfile(Path(__file__).with_name('infra_admin.py'),root/'rkt_agent/infra_admin.py')
    for name in ('web.py','web_context.py'):
        source=Path(__file__).resolve().parents[1]/'Agent'/'rkt_agent'/name
        target=root/'rkt_agent'/name
        if source != target.resolve(): shutil.copyfile(source,target)
    version=root/'VERSION'
    if version.exists() and version.read_text().strip() in ('1.1.0','1.2.0','1.3.0','1.4.0','1.5.0','1.5.1','1.5.2','1.5.3','1.6.0'):
        version.write_text('1.6.0\n',encoding='utf-8')
    print('Shared agent package 1.6.0 and professional tools installed; local config and factory data untouched.')

if __name__=='__main__':
    ap=argparse.ArgumentParser(); ap.add_argument('agent_root',type=Path); install(ap.parse_args().agent_root)
