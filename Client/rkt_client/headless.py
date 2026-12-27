"""Opt-in unattended executor, using the existing account and agent engine."""
import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
import time
from . import settings
from .instance import acquire
from .store import Store
from .edition import install_compute_profiles
from .compute import provider
from .portable import LocalAgent, clean
from .checklist_queue import ChecklistDispatch
from .ux_store import UXStore


class Control:
    def __init__(self):
        settings.ROOT.mkdir(parents=True,exist_ok=True)
        self.path=settings.ROOT/'headless.sqlite3'
        with self.connect() as db:
            db.executescript('CREATE TABLE IF NOT EXISTS approvals(id TEXT PRIMARY KEY,chat TEXT,kind TEXT,detail TEXT,decision INTEGER); CREATE TABLE IF NOT EXISTS pauses(chat TEXT PRIMARY KEY); CREATE TABLE IF NOT EXISTS closed_approvals(id TEXT PRIMARY KEY,chat TEXT,state TEXT); CREATE TABLE IF NOT EXISTS worker_pass(id INTEGER PRIMARY KEY,state TEXT,at REAL);')
    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path,timeout=10)) as db, db:
            yield db
    def approve(self,identity,cid,kind,detail):
        from .turn_core import PermissionPending
        if not identity:raise PermissionPending()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM closed_approvals WHERE id=?',(identity,)).fetchone():return False
            db.execute('INSERT OR IGNORE INTO approvals VALUES(?,?,?,?,NULL)',(identity,cid,kind,clean(detail,12000)))
            row=db.execute('SELECT decision FROM approvals WHERE id=? AND chat=?',(identity,cid)).fetchone()
            if row and row[0] is not None:
                db.execute('INSERT INTO closed_approvals VALUES(?,?,?)',(identity,cid,'consumed'))
                return bool(row[0])
        raise PermissionPending()
    def request(self,identity,cid):
        with self.connect() as db:
            return db.execute('SELECT kind,detail,decision FROM approvals WHERE id=? AND chat=? AND id NOT IN (SELECT id FROM closed_approvals)',(identity,cid)).fetchone()
    def decide(self,identity,cid,decision):
        with self.connect() as db:
            return db.execute('UPDATE approvals SET decision=? WHERE id=? AND chat=? AND decision IS NULL AND id NOT IN (SELECT id FROM closed_approvals)',(int(decision),identity,cid)).rowcount==1
    def close_request(self,identity,cid,state):
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO closed_approvals SELECT id,chat,? FROM approvals WHERE id=? AND chat=?',(state,identity,cid))
    def bind(self,agent,cid,prompt=None):
        from .turn_core import next_permission_call
        def decision_for(identity):
            row=self.request(identity,cid)
            if row and row[2] is None and prompt is not None:
                decision=prompt(row[0],row[1])
                if type(decision) is bool:self.decide(identity,cid,decision)
                row=self.request(identity,cid)
            if row and row[2] is not None:return bool(row[2])
        def close_request(identity,state):
            self.close_request(identity,cid,state)
        agent.permission_continuation=lambda:next_permission_call(agent,decision_for,close_request)
        agent.permission_continuation_finished=lambda identity:close_request(identity,'closed')
    def paused(self,cid):
        with self.connect() as db:return bool(db.execute('SELECT 1 FROM pauses WHERE chat=?',(cid,)).fetchone())
    def ready(self,cid,entries=()):
        if entries:
            return any(row and row[2] is not None for row in (self.request(entry['identity'],cid) for entry in entries))
        with self.connect() as db:return not db.execute('SELECT 1 FROM approvals WHERE chat=? AND decision IS NULL AND id NOT IN (SELECT id FROM closed_approvals)',(cid,)).fetchone()

    def record_pass(self,state):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO worker_pass VALUES(1,?,?)',(state,time.time()))


def status_snapshot(root,cid,identities):
    path=root/'headless.sqlite3'
    if not path.is_file():return {}
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=.05)) as db:
        paused=bool(db.execute('SELECT 1 FROM pauses WHERE chat=?',(cid,)).fetchone())
        approvals=[kind for identity,kind in db.execute(
            'SELECT id,kind FROM approvals WHERE chat=? AND decision IS NULL AND id NOT IN (SELECT id FROM closed_approvals) ORDER BY rowid',
            (cid,)) if identity in identities]
        available=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='worker_pass'").fetchone()
        latest=db.execute('SELECT state,at FROM worker_pass WHERE id=1').fetchone() if available else None
    return {'paused':paused,'approvals':approvals,'last_pass':latest}


def interactive_turn(agent,control,cid,task,attachments,prompt,*,resume=False):
    def ask(kind,detail):
        try:
            answer=prompt(kind,detail)
        except TimeoutError:
            return None
        return None if agent.stopped() else answer

    offered=set()
    def run(question,files,show):
        control.bind(agent,cid,ask if show else None)
        if show:offered.update(agent.s.data.get('task_state',{}).get('permission_continuations',{}))
        return agent.turn(question,files)

    result=run(task,attachments,resume)
    while not agent.stopped() and agent.s.data.get('resume_hint')=='permission_wait':
        waiting=agent.s.data.get('task_state',{}).get('permission_continuations',{})
        if not waiting.keys()-offered:break
        result=run(None,None,True)
    return result


def eligible(chat,armed=False):
    return ((chat.get('auto_continue') or armed) and chat.get('mode') == 'professional'
            and chat.get('execution','client') == 'client'
            and chat.get('status') in ('running','interrupted','paused')
            and chat.get('resume_hint') in ('checkpoint','transport','maintenance','permission_wait','operator_pause')
            and (not chat.get('pending') or chat['pending'].get('file_probe')) and not chat.get('task_state',{}).get('uncertain'))


def runnable(chat,control,armed=False):
    if not eligible(chat,armed) or control.paused(chat['id']):return False
    entries=chat.get('task_state',{}).get('permission_continuations',{}).values()
    return chat.get('resume_hint')!='permission_wait' or control.ready(chat['id'],entries)


def run_chat(store,control,profiles,cid,dispatch):
    def emit(kind, **data):
        store.emit(cid, kind, **data)
    try:
        chat=store.chat(cid)
        if control.paused(cid) or chat.get('resume_hint')=='manual':return
        armed=dispatch.ux.get(cid).get('checklist_armed')
        selection=None
        queue_items=dispatch.ux.queued(cid) if armed else []
        item=next((row for row in queue_items if row['id']==chat.get('checklist_run')),None)
        if not runnable(chat,control,bool(item)):
            if not armed:return
            selection=dispatch.next_item(cid,checklist_only=True)
            if not selection:return
        profile=dict(profiles[chat['compute']])
        if chat.get('model'):
            profile['selected_model' if profile['kind']=='managed' else 'model']=chat['model']
        token=settings.restore_session(profile) if profile.get('mfa') else settings.saved_token(profile)
        if not token:return
        backend=provider(profile,token)
        if selection:
            selected,retry=selection
            item=dispatch.ux.claim(cid,selected['id'],retry=retry)
            if not item:return
            dispatch.bind_item(chat,item)
            if retry:
                checkpoint=item['checkpoint']
                task=checkpoint['task']
                task['supervisor_context_start']=len(chat['messages'])
                chat.update(task_state=task,goal=checkpoint['goal'],pending=None)
                chat['messages'].append({'role':'user','content':'Continue this checklist item from its saved checkpoint. Verify the new dependency results first.'})
            else:
                chat['local_submission']={'task':clean(item['text'],64000),'files':item['files'],'prior_status':'idle'}
            chat.update(status='interrupted',resume_hint='checkpoint')
            store.save_chat(chat)
        submission=chat.get('local_submission') or {}
        attachments=store.attach(cid,submission.get('files',[])) if submission.get('files') else None
        def approve(kind,detail):
            return control.approve(getattr(agent,'_approval_identity',None),cid,kind,detail)
        agent=LocalAgent(store,cid,profile,token,approve,emit,backend=backend)
        control.bind(agent,cid)
        original_schemas=agent.tools.schemas
        agent.tools.schemas=lambda:[entry for entry in original_schemas() if entry['function']['name'] not in ('computer_use','browser_control')]
        agent.recovery_enabled=True
        agent.pause_requested=lambda:control.paused(cid)
        if chat.get('pending'):
            from .turn_core import reconcile_file_write
            if not reconcile_file_write(agent):return
        agent.turn(submission.get('task'),attachments)
        if item:dispatch.finish_queued_turn(store.chat(cid),item)
    except Exception as exc:
        emit('activity',text=clean(exc))


def run_once(store):
    control=Control()
    control.record_pass('started')
    try:
        dispatch_pass(store,control)
    except Exception:
        control.record_pass('error')
        raise
    else:
        control.record_pass('finished')


def dispatch_pass(store,control):
    profiles=install_compute_profiles(settings.load())
    dispatch=ChecklistDispatch(store,UXStore(store))
    armed=dispatch.ux.armed_checklists()
    waiting=[]
    for chat in reversed(store.chats()):
        if not runnable(chat,control) and chat['id'] not in armed:continue
        try:
            root=Path(store.space(chat['space'])['root']).resolve(strict=True)
        except (OSError,ValueError,KeyError) as error:
            store.emit(chat['id'],'activity',text=clean(error))
            continue
        waiting.append((chat['id'],root))
    with ThreadPoolExecutor(thread_name_prefix='RKT headless') as workers:
        active={}
        while waiting:
            deferred=[]
            for cid,root in waiting:
                if any(root.is_relative_to(other) or other.is_relative_to(root) for other in active.values()):
                    deferred.append((cid,root))
                    continue
                active[workers.submit(run_chat,store,control,profiles,cid,dispatch)]=root
            waiting=deferred
            if waiting:
                finished,_=wait(active,return_when=FIRST_COMPLETED)
                for future in finished:
                    del active[future]
                    future.result()
        for future in active:future.result()


def main(argv=None):
    parser=argparse.ArgumentParser();parser.add_argument('--once',action='store_true')
    parser.add_argument('--list-approvals',action='store_true');parser.add_argument('--decide',nargs=2,metavar=('ID','allow|deny'));parser.add_argument('--pause');parser.add_argument('--resume');args=parser.parse_args(argv)
    if args.list_approvals or args.decide or args.pause or args.resume:
        control=Control()
        with control.connect() as db:
            if args.list_approvals:
                for row in db.execute('SELECT id,chat,kind,detail FROM approvals WHERE decision IS NULL AND id NOT IN (SELECT id FROM closed_approvals)'):print(*row,sep=' | ')
            elif args.decide:
                ident,decision=args.decide
                if decision not in ('allow','deny'):parser.error('Use allow or deny')
                if db.execute('UPDATE approvals SET decision=? WHERE id=? AND decision IS NULL AND id NOT IN (SELECT id FROM closed_approvals)',(int(decision=='allow'),ident)).rowcount!=1:parser.error('Unknown or decided approval')
            elif args.pause:db.execute('INSERT OR IGNORE INTO pauses VALUES(?)',(args.pause,))
            elif args.resume:db.execute('DELETE FROM pauses WHERE chat=?',(args.resume,))
        return
    while True:
        try:
            lock=acquire(settings.ROOT)
        except RuntimeError:
            if args.once:return
        else:
            try:
                store=Store()
                try:run_once(store)
                finally:store.close()
            finally:lock.close()
        if args.once:return
        time.sleep(30)

if __name__=='__main__':main()
