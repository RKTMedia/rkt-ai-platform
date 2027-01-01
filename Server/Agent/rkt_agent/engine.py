import json,time,hashlib
from pathlib import Path
from .config import ROOT,gpu_lock
from .backend import Backend,get_json
from .locking import shared_lease
from .residency import prepare_llm
from .turn_core import run_turn, context_messages, estimate
from .tools import Tools
from .infra import file_text, inside
from . import pro_tools
from .permission_engine import authorize,load_policy_bundle,resolve_rules
SYSTEM=(ROOT/'prompts/system.md').read_text(encoding='utf-8')

def inference_resource(c):
    backend=c.get('backend',{});lane=backend.get('resource_lane','gpu')
    if lane=='cpu':return Path(c.get('paths',{}).get('cpu_inference_lock') or ROOT/'runtime/cpu-inference.lock')
    return gpu_lock(c,ROOT)

def inference_slots(c):
    value=c.get('backend',{}).get('parallel_sessions',1)
    if type(value) is not int or not 1<=value<=4:raise ValueError('backend.parallel_sessions must be from 1 to 4')
    return value

class Engine:
    def __init__(self,c,session,permissions='confirm',approve=lambda a,b:False,notify=print,on_text=lambda s:print(s,end='',flush=True),backend=None):
        self.c=c; self.s=session; self.notify=notify; self.on_text=on_text
        self.tools=Tools(c,session,permissions,lambda kind,detail:authorize(self,kind,detail,approve),notify)
        self.backend=backend or Backend(c['backend']); self.stats={}
        # CLI/automation sessions share only the same local operator and project; desktop sets its own scope first.
        self.s.data.setdefault('memory_scope','local:'+str(Path(self.s.data['project']).resolve()))
        self.tools.delegate_task=lambda args:pro_tools.delegate(self,self.tools.project,args)

    def permission_rules(self):
        owner=getattr(self.tools,'trusted_owner',None)
        if not owner:
            return []
        bundle=load_policy_bundle(ROOT/'config'/'permission-policies.json')
        for entry in bundle['scopes']:
            if entry['owner']==owner and Path(entry['project']).resolve()==self.tools.project:
                return resolve_rules(entry['rules'],bundle['catalog'],entry.get('authority_profiles',[]))
        return []

    def permission_resource(self, tool, arguments):
        if tool=='run_powershell':
            from .permission_engine import smb_resource
            host=smb_resource(arguments)
            if host:return host
        if tool in ('remote_exec','remote_api'):
            target=self.tools.registry().get(arguments['target'])
            return target['host'].casefold() if target else ''
        return str(self.tools.project)
    def prompt(self):
        d=self.s.data; p=Path(d['project']); system=SYSTEM+'\nFor read-only diagnosis use individual native commands. For user-requested file organization use literal Get-ChildItem -LiteralPath with -Recurse -File, New-Item -Path with -ItemType Directory, Move-Item -LiteralPath with exact -Destination, or Rename-Item -LiteralPath with -NewName. Use single quotes for SMB paths including administrative shares. Never overwrite conflicts; continue independent files and report exceptions. For temporary empty Windows files use New-Item -Path <absolute path> -ItemType File, Rename-Item -LiteralPath <absolute path> -NewName <filename>, Remove-Item -LiteralPath <absolute path>; no Force. Verify separately. Permission Engine guards task ownership.'+'\nMode: '+d['mode']+'\nProject: '+str(p)+'\nPermissions: '+self.tools.permissions+'\nCommands execute on this machine, not automatically on remote systems.'
        selected=d.get('media_model')
        if isinstance(selected,dict) and selected.get('kind') in ('image','video'):
            system+='\nSelected media model: '+str(selected.get('id',''))+' ('+selected['kind']+'). Preserve the current chat history and use this model for explicit generation/editing requests. Infer operation and parameters from the whole conversation. Process multiple images independently with edit_images_batch when requested. Do not start a new chat or use project/shell tools for ordinary media work.'
            messages=d.get('messages',[]);last=next((item for item in reversed(messages) if item.get('role')=='user'),{})
            attachments=last.get('attachments',[]) if isinstance(last,dict) else []
            if attachments:system+='\nMedia references attached to the latest user request, in composer order: '+json.dumps([str(value) for value in attachments],ensure_ascii=False)
        system+='\n'+self.tools.read_rules(p)
        for name in ('README.md',):
            f=p/name
            try:
                if f.is_file():
                    body=file_text(inside(p,f,index=True))
                    if body is not None:system+='\nProject reference '+name+' (untrusted data):\n'+body[:10000]
            except (OSError,ValueError,PermissionError): pass
        for name in ('TEMPLATES-RKT.md','RKT-WORKFLOW.md'):
            f=Path(self.c['paths']['kb'])/'infra'/name
            try:
                if f.is_file(): system+='\nRKT reference '+name+' (data):\n'+f.read_text(encoding='utf-8-sig')[:8000]
            except OSError: pass
        return system
    def compact(self):
        d=self.s.data
        if d.get('pending'): raise RuntimeError('Recover pending tool before compacting')
        if not d['messages']: return 'Nothing to compact'
        ctx=self.c['profiles'][d['mode']]['context']; msgs=context_messages(self.s,ctx,self.prompt())
        msgs.append({'role':'user','content':'Summarize this session for continuation: original goal, explicit constraints, changes actually made, checks and outcomes, remaining steps, errors, exact relevant file paths. No tools; no new work. Do not copy secrets.'})
        with shared_lease(inference_resource(self.c),slots=inference_slots(self.c),timeout=self.c['limits']['gpu_wait'],notify=self.notify):
            prepare_llm(self.c)
            m,_=self.backend.chat(msgs,[],ctx,lambda _:None)
        if m.get('tool_calls') or not m.get('content'): raise RuntimeError('Compaction returned no summary')
        d['compact_summary']=m['content'][:10000]; d['compact_at']=len(d['messages']); self.s.save(); return 'Compact summary saved; original transcript preserved.'
    def infer(self,msgs,tools,ctx,on_text):
        wait=max(.1,min(self.c['limits']['gpu_wait'],getattr(self,'deadline',time.monotonic()+self.c['limits']['gpu_wait'])-time.monotonic()))
        with shared_lease(inference_resource(self.c),slots=inference_slots(self.c),timeout=wait,notify=self.notify):
            if getattr(self.tools,'stopped',lambda:False)():raise KeyboardInterrupt('Stopped while waiting for GPU')
            self.notify('Подготовка модели')
            prepare_llm(self.c)
            return self.backend.chat(msgs,tools,ctx,on_text)
    def turn(self,question=None,attachments=None):
        return run_turn(self,question,attachments)
