import argparse,json,os,shutil,sys,uuid
from contextlib import ExitStack
from pathlib import Path
from .config import ROOT,load
VERSION=(ROOT/'VERSION').read_text().strip()
from .session import Session,new_id
from .locking import lease
from .engine import Engine
from .backend import get_json
MODES={'1':'professional','2':'quality','3':'fast','professional':'professional','quality':'quality','fast':'fast'}
HELP='''/help                   команды
/project PATH           сменить рабочий каталог
/attach PATH            копировать файл в workspace для следующей задачи
/sessions               список сессий
/resume [ID]            продолжить текущую или другую сохранённую задачу
/new                    новая сессия
/mode                   сменить режим
/permissions MODE       readonly | confirm | workspace | full
/context N              контекст (для Ollama; llama.cpp задаётся сервером)
/reasoning VALUE        параметр think/reasoning_effort (если поддерживается)
/compact                сохранить checkpoint и использовать ограниченный контекст
/status                 диагностика API, GPU, очередь
/jobs                   список сохранённых незавершённых сессий
/cancel ID              удалить собственную ожидающую задачу ComfyUI (не чужую)
/clear                  очистить экран
/exit                   выход
Ctrl+C                  прервать запрос; результат инструмента может остаться на диске
Enter                   отправить; Alt+Enter — новая строка (расширенный CLI)
'''
import locale
_EN = (os.getenv('RKT_UI_LANGUAGE') or locale.getlocale()[0] or 'en').lower()[:2] != 'ru'
if _EN:
    HELP = '''/help                   Show commands
/project PATH           Change working directory
/attach PATH            Copy a file to the workspace for the next task
/sessions               List sessions
/resume [ID]            Resume a saved task
/new                    Start a session
/mode                   Change mode
/permissions MODE       readonly | confirm | workspace | full
/context N              Set Ollama context size (llama.cpp uses server settings)
/reasoning VALUE        Set reasoning effort when supported
/compact                Save a checkpoint and limit context
/status                 Check API, GPU and queue
/jobs                   List unfinished sessions
/cancel ID              Cancel your own queued ComfyUI job
/clear                  Clear screen
/exit                   Exit
Ctrl+C                  Interrupt (tool output may remain on disk)
Enter                   Send; Alt+Enter inserts a newline in advanced CLI
'''

class UI:
    def __init__(self):
        self.rich=None; self.prompt=None
        try:
            from rich.console import Console
            self.rich=Console(highlight=False)
        except ImportError: pass
        if sys.stdin.isatty():
            try:
                from prompt_toolkit import PromptSession
                from prompt_toolkit.completion import WordCompleter
                from prompt_toolkit.history import InMemoryHistory
                from prompt_toolkit.key_binding import KeyBindings
                kb=KeyBindings()
                @kb.add('enter')
                def submit(event): event.current_buffer.validate_and_handle()
                @kb.add('escape','enter')
                def newline(event): event.current_buffer.insert_text('\n')
                self.prompt=PromptSession(history=InMemoryHistory(),completer=WordCompleter([x.split()[0] for x in HELP.splitlines() if x.startswith('/')]),multiline=True,key_bindings=kb,enable_history_search=True)
            except ImportError: pass
    def say(self,s):
        if self.rich:
            from rich.text import Text
            text=str(s); style='cyan' if text.startswith(('Step ','→ ','RKT Agent')) else 'dim' if text.startswith(('← ','Workspace:','Session:')) else 'yellow' if text.startswith(('ERROR','Interrupted','Ожидание')) else ''
            self.rich.print(Text(text,style=style),highlight=False)
        else: print(s,flush=True)
    def banner(self,s):
        if self.rich:
            from rich.panel import Panel
            from rich.text import Text
            self.rich.print(Panel(Text(str(s)),title='RKT Agent · Local AI',border_style='cyan',expand=False))
        else: self.say(s)
    def text(self,s): print(s,end='',flush=True)
    def input(self,p):
        if self.prompt: return self.prompt.prompt(p+' ')
        return input(p+' ')
    def mode(self):
        choices=[('1','Professional — Coder / SysAdmin / DevOps / QA'),('2','Media — Quality'),('3','Media — Fast')]
        if sys.stdin.isatty():
            try:
                from prompt_toolkit.shortcuts import radiolist_dialog
                value=radiolist_dialog(title='RKT Agent',text=('Choose mode' if _EN else 'Выберите режим'),values=choices).run()
                if value is None: raise KeyboardInterrupt
                return MODES[value]
            except ImportError: pass
        for k,v in choices: self.say(k+'. '+v)
        while True:
            value=input(('Mode [1]: ' if _EN else 'Режим [1]: ')).strip() or '1'
            if value in MODES:return MODES[value]
            self.say(('Choose 1, 2 or 3' if _EN else 'Выберите 1, 2 или 3'))
    def approve(self,kind,detail):
        self.say(f'\n{"Approval" if _EN else "Подтверждение"} {kind}:\n{detail}'); return input(('Allow? [y/N] ' if _EN else 'Разрешить? [y/N] ')).strip().lower() in ('y','yes','д','да')

def status(c):
    b=c['backend']; result={}
    for key,url in [('llm',b['url'].rstrip('/')+('/api/tags' if b['kind']=='ollama' else '/models')),('comfy',c['comfy_url'].rstrip('/')+'/queue')]:
        try:
            value=get_json(url,timeout=4,key=os.getenv(b.get('key_env','RKT_LLM_API_KEY')) if key=='llm' else None); result[key]={'ok':True,'models':[x.get('name') or x.get('id') for x in value.get('models',value.get('data',[]))],'configured_model':b['model'],'configured_available':b['model'] in [x.get('name') or x.get('id') for x in value.get('models',value.get('data',[]))] or b['model']+':latest' in [x.get('name') for x in value.get('models',[])]} if key=='llm' else {'ok':True,'running':len(value.get('queue_running',[])),'pending':len(value.get('queue_pending',[]))}
        except Exception as e: result[key]={'ok':False,'error':str(e)}
    try:
        import subprocess
        result['gpu']=subprocess.check_output(['nvidia-smi','--query-gpu=name,memory.used,memory.total,utilization.gpu','--format=csv,noheader'],timeout=4,text=True).strip()
    except Exception: result['gpu']='unavailable'
    if os.name=='nt':
        import ctypes
        class MEM(ctypes.Structure): _fields_=[('length',ctypes.c_ulong),('load',ctypes.c_ulong)]+[(x,ctypes.c_ulonglong) for x in ('total','avail','total_page','avail_page','total_virtual','avail_virtual','avail_extended')]
        m=MEM(); m.length=ctypes.sizeof(m)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)): result['ram']={'total_gib':round(m.total/2**30,1),'available_gib':round(m.avail/2**30,1)}
    from .media import Media
    result['workflows']={}
    for profile in (c['media']['quality'],c['media']['fast']):
        for op in ('create','edit'):
            name=profile[op]
            try:
                graph=Media(c).load_workflow(name,{}); Media(c).validate(graph)
                result['workflows'][name]='schema checked (not rendered)'
            except Exception as e: result['workflows'][name]=str(e)
    return result

def main(argv=None):
    ap=argparse.ArgumentParser(description='RKT Agent CLI'); ap.add_argument('--mode',choices=['professional','quality','fast']); ap.add_argument('--session'); ap.add_argument('--project','--workspace',dest='project'); ap.add_argument('--task'); ap.add_argument('--task-file'); ap.add_argument('--model'); ap.add_argument('--max-steps',type=int); ap.add_argument('--num-ctx',type=int); ap.add_argument('--config'); ap.add_argument('--permissions',choices=['readonly','confirm','workspace','full'],default='workspace'); ap.add_argument('--doctor',action='store_true'); ap.add_argument('--version',action='version',version=VERSION); ap.add_argument('--resume',action='store_true'); ap.add_argument('--env-file',help='Unsupported: use operator-managed credentials instead.'); a=ap.parse_args(argv)
    ui=UI(); c=load(a.config)
    if a.model: c['backend']['model']=a.model
    if a.max_steps: c['limits']['steps']=max(1,a.max_steps)
    if a.num_ctx:
        if not 4096<=a.num_ctx<=131072: ap.error('Context must be 4096–131072; verify RAM/VRAM')
        for p in c['profiles'].values(): p['context']=a.num_ctx
    if a.doctor:
        report=status(c); ui.say(json.dumps(report,ensure_ascii=False,indent=2)); return 0 if report['llm'].get('configured_available') and report['comfy'].get('ok') else 1
    if a.env_file: ap.error('--env-file not migrated; do not silently expose credentials. See docs/DEPLOYMENT.md.')
    if a.permissions=='full' and (not sys.stdin.isatty() or not ui.approve('FULL','Unrestricted shell executes under your OS account. No sandbox.')): return 2
    if a.task_file: a.task=Path(a.task_file).read_text(encoding='utf-8-sig')
    mode=a.mode or (None if a.session else ('professional' if a.task or a.resume or not sys.stdin.isatty() else ui.mode()))
    if not a.project and not a.session and not a.task and not a.resume and sys.stdin.isatty():
        a.project=input(('Project folder (Enter for a new workspace): ' if _EN else 'Папка проекта (Enter — новая рабочая папка): ')).strip().strip(chr(34)) or None
    if a.resume and not a.session: ap.error('Use --resume --session ID')
    if a.session and not __import__('re').fullmatch(r'[\w-]{1,100}',a.session): ap.error('Invalid session ID')
    if a.resume and not (ROOT/'sessions'/(a.session+'.json')).is_file(): ap.error('Unknown session ID')
    if a.project and not Path(a.project).is_dir(): ap.error('Project does not exist')
    name=a.session or new_id(); attachments=[]; permissions=a.permissions
    # Session lock covers all reading/writing and the entire interactive session.
    lock=ROOT/'sessions'/(name+'.lock')
    if not __import__('re').fullmatch(r'[\w-]{1,100}',name): ap.error('Invalid session ID')
    with ExitStack() as stack:
        stack.enter_context(lease(lock,1))
        s=Session(name,a.project,mode); s.save()
        def switch_session(sid=None):
            nonlocal s
            sid=sid or new_id()
            if not __import__('re').fullmatch(r'[\w-]{1,100}',sid): raise ValueError('Invalid session ID')
            if sid==s.name: return
            target=ROOT/'sessions'/(sid+'.json')
            new_lock=lease(target.with_suffix('.lock'),1)
            # Acquire the new lock before releasing current.
            with ExitStack() as temporary:
                temporary.enter_context(new_lock)
                next_session=Session(sid,mode=None if target.exists() else s.data['mode']); next_session.save()
                stack.close(); stack.enter_context(temporary.pop_all()); s=next_session; attachments.clear()
            ui.say('Session: '+s.name+' | '+s.data['project'])
        def make_engine(): return Engine(c,s,permissions,ui.approve if sys.stdin.isatty() else lambda *_:False,ui.say,ui.text)
        def run(question=None):
            eng=make_engine(); result=eng.turn(question,attachments.copy()); attachments.clear(); ui.say('\nRESULT: '+result if s.data['status']!='responded' else ''); ui.say('Workspace: '+s.data['project']+' | Session: '+s.name+' | '+s.data['status']); return 0 if s.data['status'] in ('done','responded') else 1
        ui.banner(f'RKT Agent {VERSION} | {s.data["mode"]} | {c["backend"]["model"]}\nHost: {os.environ.get("COMPUTERNAME","local")} | {s.data["project"]}\nSession: {s.name} | Permissions: {permissions}\n/help — {"help" if _EN else "помощь"}')
        if a.task or a.resume: return run(a.task)
        while True:
            try: line=ui.input('❯').strip()
            except (EOFError,KeyboardInterrupt): break
            if not line: continue
            if not line.startswith('/'):
                try: run(line)
                except Exception as e: ui.say('ERROR: '+str(e))
                continue
            cmd,_,value=line.partition(' '); value=value.strip().strip('"')
            try:
                if cmd in ('/exit','/quit'): break
                elif cmd=='/help': ui.say(HELP)
                elif cmd=='/project':
                    p=Path(value).expanduser().resolve(strict=True)
                    if not p.is_dir(): raise ValueError('Not directory')
                    if s.data.get('messages'): raise ValueError('Use a new session to change project after starting a task')
                    s.data['project']=str(p); s.save()
                elif cmd=='/attach':
                    p=Path(value).expanduser().resolve(strict=True)
                    if not p.is_file() or p.stat().st_size>20*1024*1024: raise ValueError('File required, max 20 MiB')
                    from .tools import secret
                    if secret(p): raise PermissionError('Sensitive path')
                    directory=Path(s.data['project'])/'attachments'; directory.mkdir(exist_ok=True)
                    if not directory.resolve().is_relative_to(Path(s.data['project']).resolve()): raise PermissionError('Attachment directory escapes project')
                    dest=directory/(uuid.uuid4().hex[:8]+'-'+p.name); shutil.copy2(p,dest); attachments.append(str(dest)); ui.say('Attached: '+str(dest))
                elif cmd in ('/sessions','/jobs'):
                    for p in sorted((ROOT/'sessions').glob('*.json'),reverse=True):
                        try: d=json.loads(p.read_text(encoding='utf-8-sig'))
                        except Exception: continue
                        if cmd=='/jobs' and d.get('status') not in ('running','paused','interrupted'): continue
                        ui.say(f'{p.stem} | {d.get("status","unknown")} | {d.get("mode","")} | {d.get("project","")}')
                elif cmd=='/resume':
                    if value:
                        if not __import__('re').fullmatch(r'[\w-]{1,100}',value) or not (ROOT/'sessions'/(value+'.json')).is_file(): raise ValueError('Unknown session')
                        switch_session(value)
                    run()
                elif cmd=='/new': switch_session()
                elif cmd=='/cancel':
                    from .media import Media
                    from .tools import Tools
                    from .locking import lease as gpu_lease
                    if not value: raise ValueError('Specify owned prompt ID from artifacts/status.json')
                    project=Path(s.data['project']).resolve(); statuses=[]
                    for f in (project/'artifacts').glob('*/status.json'):
                        if f.resolve().is_relative_to(project):
                            try:
                                d=json.loads(f.read_text(encoding='utf-8'));
                                if d.get('prompt_id')==value: statuses.append(f)
                            except (OSError,ValueError): pass
                    if not statuses: raise PermissionError('Not a prompt recorded in this workspace')
                    if not ui.approve('cancel',value): continue
                    media=Media(c,ui.say); q=media.api('/queue'); pending=q.get('queue_pending',[])
                    if not any(len(item)>1 and item[1]==value for item in pending): raise RuntimeError('Prompt is not pending; running prompt cannot be safely interrupted globally')
                    media.api('/queue',{'delete':[value]}); ui.say('Cancellation request sent; inspect queue for confirmation')
                elif cmd=='/mode': s.data['mode']=MODES[value] if value else ui.mode(); s.save()
                elif cmd=='/permissions':
                    if value not in ('readonly','confirm','workspace','full'): raise ValueError('Unknown permissions')
                    if value=='full' and not ui.approve('FULL','Unrestricted shell under your account, no sandbox'): continue
                    permissions=value
                elif cmd=='/context':
                    n=int(value)
                    if not 4096<=n<=131072: raise ValueError('4096–131072; validate runtime first')
                    c['profiles'][s.data['mode']]['context']=n
                    if c['backend']['kind']=='openai': ui.say('Client context budget only; change server context separately')
                elif cmd=='/reasoning':
                    if value not in ('low','medium','high','true','false'): raise ValueError('low / medium / high / true / false')
                    key='think' if c['backend']['kind']=='ollama' else 'reasoning_effort'; c['backend'][key]=value=='true' if value in ('true','false') else value
                elif cmd=='/compact': ui.say(make_engine().compact())
                elif cmd=='/status': ui.say(json.dumps(status(c),ensure_ascii=False,indent=2))
                elif cmd=='/clear': os.system('cls' if os.name=='nt' else 'clear')
                else: ui.say('Unknown command; /help')
            except Exception as e: ui.say('ERROR: '+str(e))
    return 0
