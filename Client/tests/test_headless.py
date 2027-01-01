import tempfile, unittest, hashlib
from threading import Event
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from rkt_client import checklist_worker, headless, settings
from rkt_client.checklist_queue import read_checklist
from rkt_client.portable import LocalAgent
from rkt_client.store import Store
from rkt_client.turn_core import PermissionPending, prepare_file_probe, reconcile_file_write
from rkt_client.workspace_data import can_reconnect
from rkt_client.ux_store import UXStore

class HeadlessTests(unittest.TestCase):
    def test_status_snapshot_only_lists_open_operations_of_selected_chat(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(settings,'ROOT',Path(directory)):
            self.assertEqual(headless.status_snapshot(settings.ROOT,'chat',set()),{})
            control=headless.Control()
            control.record_pass('finished')
            for identity,cid in (('visible','chat'),('stale','chat'),('other','other-chat'),('closed','chat')):
                with self.assertRaises(PermissionPending):control.approve(identity,cid,identity,'private details')
            control.close_request('closed','chat','superseded')
            snapshot=headless.status_snapshot(settings.ROOT,'chat',{'visible','other','closed'})
            self.assertEqual(snapshot['approvals'],['visible'])
            self.assertEqual(snapshot['last_pass'][0],'finished')
            self.assertNotIn('private details',str(snapshot))

    def test_scheduled_entrypoint_runs_one_headless_pass_for_existing_workspace(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(settings,'ROOT',Path(directory)):
            with patch.object(headless,'main') as execute:
                checklist_worker.main()
                execute.assert_not_called()
                (settings.ROOT/'workspace.sqlite3').touch()
                checklist_worker.main()
                execute.assert_called_once_with(['--once'])

    def test_armed_gui_checklist_executes_without_gui_and_checks_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);project=root/'project';project.mkdir()
            source=project/'CHECKLIST.md'
            source.write_text('- [ ] Second <!-- rkt: id=second; after=first -->\n- [ ] First <!-- rkt: id=first -->\n',encoding='utf-8')
            profile={'id':'local','label':'Test compute','domain':'RKT','context':65536,'kind':'openai'}
            store=Store(root/'data'/'workspace.sqlite3')
            try:
                space=store.create_space('RKT',project,'RKT',['local'])
                chat=store.create_chat(space['id'],'Checklist','professional','workspace',65536,compute='local')
                chat['supervisor_enabled']=False;store.save_chat(chat);cid=chat['id']
                queue=UXStore(store)
                queue.enqueue_checklist(cid,read_checklist(project,source))
                queue.update(cid,checklist_armed=True)
                inferred=[]
                def provider(*_):
                    count=0
                    def chat(*_):
                        nonlocal count
                        count+=1
                        if count==1:
                            node=store.chat(cid)['checklist_context']['node']
                            inferred.append(node)
                            if node=='first':
                                return {'role':'assistant','content':'','tool_calls':[{'id':'check-item',
                                    'function':{'name':'replace_text','arguments':{
                                        'path':'CHECKLIST.md','old':'[ ] First','new':'[x] First'}}}]},{}
                        return {'role':'assistant','content':'Reported complete','tool_calls':[]},{}
                    return SimpleNamespace(chat=chat)
                with patch.object(settings,'ROOT',root/'settings'),patch.object(settings,'load',return_value={}), \
                        patch.object(settings,'saved_token',return_value='test-token'), \
                        patch.object(headless,'install_compute_profiles',return_value={'local':profile}), \
                        patch.object(headless,'provider',side_effect=provider):
                    headless.run_once(store)
                    self.assertEqual(inferred,['first'])
                    self.assertIn('[x] First',source.read_text(encoding='utf-8'))
                    headless.run_once(store)
                    self.assertEqual(inferred,['first','second'])
                    self.assertEqual([row['state'] for row in queue.queued(cid)],['attention'])
                    self.assertIn('[ ] Second',source.read_text(encoding='utf-8'))
            finally:
                store.close()

    def test_independent_workspaces_progress_while_overlapping_workspace_waits(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);project=root/'project';nested=project/'nested';other=root/'other'
            nested.mkdir(parents=True);other.mkdir()
            started=Event();released=Event();completed=Event()
            observed=[]
            with patch.object(settings,'ROOT',root/'settings'),patch.object(settings,'load',return_value={}):
                store=Store(root/'data'/'workspace.sqlite3')
                try:
                    for location,compute in ((project,'first'),(nested,'overlap'),(other,'independent')):
                        space=store.create_space(compute,location,'RKT',[compute])
                        chat=store.create_chat(space['id'],compute,'professional','confirm',65536,
                                               compute=compute,auto_continue=True)
                        chat.update(status='interrupted',resume_hint='checkpoint')
                        store.save_chat(chat)
                    def execute(current,control,profiles,cid,dispatch):
                        compute=current.chat(cid)['compute']
                        if compute=='first':
                            started.set()
                            if not released.wait(3):raise AssertionError('Independent workspace did not start')
                            observed.append('first-finished')
                            completed.set()
                        elif compute=='independent':
                            try:
                                self.assertTrue(started.wait(3))
                                self.assertFalse(completed.is_set())
                                observed.append('independent')
                            finally:
                                released.set()
                        else:
                            self.assertTrue(completed.is_set())
                            observed.append('overlap')
                    with patch.object(headless,'install_compute_profiles',return_value={}), \
                            patch.object(headless,'run_chat',side_effect=execute):
                        headless.run_once(store)
                    self.assertEqual(observed,['independent','first-finished','overlap'])
                finally:
                    store.close()

    def test_interactive_dialog_is_recoverable_before_operator_answers(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);project=root/'project';project.mkdir()
            path=root/'data'/'workspace.sqlite3'
            profile={'id':'local','label':'Test compute','domain':'RKT','context':65536,'kind':'openai'}
            target=project/'draft.txt'
            call={'id':'write','function':{'name':'write_file','arguments':{'path':'draft.txt','content':'draft'}}}
            store=Store(path)
            space=store.create_space('RKT',project,'RKT',['local'])
            chat=store.create_chat(space['id'],'Approval','professional','confirm',65536,
                                   compute='local',auto_continue=True)
            chat['supervisor_enabled']=False;store.save_chat(chat);cid=chat['id']

            def execute(current,model,question,prompt,resume=False):
                control=headless.Control()
                def approval(kind,detail):
                    return control.approve(agent._approval_identity,cid,kind,detail)
                agent=LocalAgent(current,cid,profile,'test',approval,lambda *_,**__:None,
                                 backend=SimpleNamespace(chat=model))
                agent.supervise=lambda _:None
                return headless.interactive_turn(agent,control,cid,question,[],prompt,resume=resume)

            def interrupted_prompt(kind,detail):
                self.assertEqual(store.chat(cid)['resume_hint'],'permission_wait')
                self.assertTrue(can_reconnect(store.chat_summary(cid)))
                self.assertFalse(target.exists())
                raise TimeoutError('Dialog expired')

            def initial_model(*_):
                return {'role':'assistant','content':'','tool_calls':[call]},{}

            with patch.object(settings,'ROOT',root/'settings'):
                try:
                    execute(store,initial_model,'Save draft',interrupted_prompt)
                finally:
                    store.close()
                reopened=Store(path)
                try:
                    def operator(kind,detail):
                        self.assertEqual(reopened.chat(cid)['resume_hint'],'permission_wait')
                        self.assertFalse(target.exists())
                        return True
                    def final_model(*_):
                        self.assertEqual(target.read_text(encoding='utf-8'),'draft')
                        return {'role':'assistant','content':'Saved','tool_calls':[]},{}
                    self.assertEqual(execute(reopened,final_model,None,operator,resume=True),'Saved')
                finally:
                    reopened.close()

    def test_persistent_permission(self):
        with tempfile.TemporaryDirectory() as d, patch.object(settings,'ROOT',Path(d)):
            c=headless.Control()
            with self.assertRaises(PermissionPending):c.approve('identity','chat','shell','Get-Date')
            c=headless.Control();self.assertFalse(c.ready('chat'))
            with c.connect() as db:db.execute('UPDATE approvals SET decision=1 WHERE id=?',('identity',))
            self.assertTrue(headless.Control().approve('identity','chat','shell','Get-Date'))
            self.assertFalse(headless.Control().approve('identity','chat','shell','Get-Date'))
            with self.assertRaises(PermissionPending):c.approve('different','chat','shell','Get-Service')
    def test_worker_restarts_and_executes_full_access_without_operator_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);project=root/'project';project.mkdir()
            profile={'id':'local','label':'Test compute','domain':'RKT','context':65536,'kind':'openai'}
            target=project/'result.txt'
            function={'name':'write_file','arguments':{'path':'result.txt','content':'approved content'}}
            original={'role':'assistant','content':'','tool_calls':[{'id':'original','function':function}]}
            calls=[]
            def provider(*_):
                def chat(*_):
                    calls.append(target.exists())
                    return (original if len(calls)==1 else {'role':'assistant','content':'Saved','tool_calls':[]}),{}
                return SimpleNamespace(chat=chat)
            path=root/'data'/'workspace.sqlite3'
            with patch.object(settings,'ROOT',root/'settings'),patch.object(settings,'load',return_value={}), \
                    patch.object(settings,'saved_token',return_value='test-token'), \
                    patch.object(headless,'install_compute_profiles',return_value={'local':profile}), \
                    patch.object(headless,'provider',side_effect=provider):
                store=Store(path)
                try:
                    space=store.create_space('RKT',project,'RKT',['local'])
                    chat=store.create_chat(space['id'],'Full access','professional','full',65536,
                                           compute='local',auto_continue=True)
                    chat['supervisor_enabled']=False;store.save_chat(chat)
                    cid=chat['id']
                    chat.update(status='interrupted',resume_hint='checkpoint',goal='Save result',
                                messages=[{'role':'user','content':'Save result'}])
                    store.save_chat(chat)
                    headless.run_once(store)
                    saved=store.chat(cid)
                    self.assertEqual(saved['status'],'responded',list(store.events(cid)))
                    self.assertEqual(target.read_text(encoding='utf-8'),'approved content')
                finally:
                    store.close()
                control=headless.Control()
                self.assertEqual(calls,[False,True])
                self.assertTrue(control.ready(cid))
    def test_pause_persistence(self):
        with tempfile.TemporaryDirectory() as d, patch.object(settings,'ROOT',Path(d)):
            c=headless.Control()
            with c.connect() as db:db.execute('INSERT INTO pauses VALUES(?)',('chat',))
            self.assertTrue(headless.Control().paused('chat'))
    def test_reconcile(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'a';p.write_text('before')
            session=SimpleNamespace(data={'pending':{'id':'call','tool':'write_file','digest':'digest'},'messages':[],'task_state':{}},save=lambda:None)
            agent=SimpleNamespace(s=session,tools=SimpleNamespace(file=lambda _:p))
            prepare_file_probe(agent,'write_file',{'path':'a','content':'after'})
            self.assertFalse(reconcile_file_write(agent));p.write_text('after')
            self.assertTrue(reconcile_file_write(agent));self.assertIsNone(session.data['pending'])
    def test_eligibility(self):
        chat=dict(auto_continue=True,mode='professional',status='paused',resume_hint='permission_wait')
        self.assertTrue(headless.eligible(chat));chat['pending']={'id':'unknown'};self.assertFalse(headless.eligible(chat))
