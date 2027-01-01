import json,tempfile,unittest,threading
from unittest.mock import Mock,patch
from contextlib import nullcontext
from pathlib import Path
from rkt_client.store import Store
from rkt_client.server_chat import RemoteChat
from rkt_client.media_workspace import send_media,recover_media
from rkt_client.media_preview import preview_kind

class FakeApi:
    base='https://server.example'
    def __init__(self):self.calls=[];self.fail=True;self.device='owner';self.fail_create=False
    def call(self,path,body=None,timeout=20,key=None):
        self.calls.append((path,body,key))
        if path.endswith('/capabilities'):return {'device':self.device,'durable_submission':True}
        if path.endswith('/chats'):
            if self.fail_create:self.fail_create=False;raise OSError('lost create response')
            return {'id':'a'*32}
        if path.endswith('/turn') or path.endswith('/media/jobs'):
            if self.fail:self.fail=False;raise OSError('lost accepted response')
            return {'id':'b'*32,'state':'queued'}
        raise AssertionError(path)

class Recovery(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();p=Path(self.tmp.name);(p/'root').mkdir();self.store=Store(p/'data'/'db');self.sp=self.store.create_space('RKT',p/'root','RKT',['host']);self.c=self.store.create_chat(self.sp['id'],'x','professional','workspace',32768,compute='host',execution='server');self.api=FakeApi()
    def tearDown(self):self.store.close();self.tmp.cleanup()
    def test_event_stream_reconnects_at_last_complete_frame_without_new_turn(self):
        cid=self.c['id']
        self.store.save_chat(dict(self.c,remote_id='remote',status='running'))
        def frame(cursor,events,state):
            return (json.dumps({'snapshot':{'cursor':cursor,'events':events,
                                           'turns':[{'id':'job','state':state}]}})+'\n').encode()
        initial=frame(18,[{'kind':'text','text':'one'}],'running')
        complete=frame(42,[{'kind':'answer','text':'two'}],'done')
        cursors=[]
        def request(path,**kwargs):
            cursors.append(path)
            return nullcontext(iter((initial,b'{"partial"') if len(cursors)==1 else (complete,frame(42,[],'done'))))
        stop=Mock(spec=threading.Event)
        stop.is_set.return_value=False
        stop.wait.return_value=False
        with patch.object(self.api,'request',side_effect=request,create=True), \
                patch.object(self.api,'call',return_value={'event_stream':'ndjson'}) as call:
            result=RemoteChat(self.store,cid,self.api,lambda *_:self.fail('Unexpected approval'),stop).watch()
        self.assertEqual(result,'done')
        self.assertEqual([path.split('?')[1] for path in cursors],['after=0&stream=1','after=18&stream=1'])
        self.assertEqual([event['text'] for _,event in self.store.events(cid)],['one','two'])
        self.assertEqual(self.store.chat(cid)['remote_cursor'],42)
        self.assertTrue(all(args.args[0].endswith('/capabilities') for args in call.call_args_list))

    def test_approval_transport_loss_rechecks_server_before_resending_same_decision(self):
        cid=self.c['id']
        self.store.save_chat(dict(self.c,remote_id='remote',status='paused'))
        waiting={'cursor':0,'events':[],'approval':{'type':'shell','id':'request','detail':'details'},
                 'turns':[{'id':'job','state':'paused'}]}
        done={'cursor':0,'events':[],'approval':None,'turns':[{'id':'job','state':'done'}]}
        approvals=[]
        accepted_pages=[]
        def call(path,body=None,**kwargs):
            if path.endswith('/capabilities'):return {}
            if '/events?' in path:
                if len(approvals)<2:return waiting
                accepted_pages.append(path)
                return waiting if len(accepted_pages)==1 else done
            if path.endswith('/approval'):
                approvals.append(body)
                if len(approvals)==1:raise ConnectionError('lost response')
                return {'accepted':True}
            self.fail(path)
        stop=Mock(spec=threading.Event)
        stop.is_set.return_value=False
        stop.wait.return_value=False
        approve=Mock(return_value=True)
        with patch.object(self.api,'call',side_effect=call):
            self.assertEqual(RemoteChat(self.store,cid,self.api,approve,stop).watch(),'done')
        self.assertEqual(approvals,[{'id':'request','approve':True}]*2)
        approve.assert_called_once_with('shell','details')
    def test_remote_plan_never_shows_nodes_from_older_jobs(self):
        from rkt_client.workspace_data import task_panel_plan
        cid=self.c['id']
        node={'id':'item','title':'Review','state':'blocked','reason':'Operator input'}
        event={'kind':'task_plan','job':'older','nodes':[node]}
        snapshot=self.store.sync_remote(cid,{'cursor':10,'events':[event],'turns':[{'id':'older','state':'paused'}]})
        self.assertIn('Operator input',task_panel_plan(snapshot)[0][1])
        snapshot=self.store.sync_remote(cid,{'cursor':20,'events':[event],'turns':[{'id':'new','state':'running'}]})
        self.assertEqual(task_panel_plan(snapshot),[])
        snapshot=self.store.sync_remote(cid,{'cursor':30,'events':[dict(event,job='new')],
                                            'turns':[{'id':'new','state':'running'}]})
        self.assertIn('Review',task_panel_plan(snapshot)[0][1])
    def test_paused_remote_request_is_mirrored_and_monitoring_continues_after_decision(self):
        cid=self.c['id']
        self.store.save_chat(dict(self.c,remote_id='remote',status='paused'))
        pending={'cursor':0,'events':[],'approval':{'type':'shell','id':'request','detail':'private detail'},
                 'turns':[{'id':'job','state':'paused'}]}
        done={'cursor':0,'events':[],'approval':None,'turns':[{'id':'job','state':'done'}]}
        snapshots=iter((pending,done))
        submissions=[]
        def call(path,body=None,**kwargs):
            if path.endswith('/capabilities'):return {}
            if '/events?' in path:return next(snapshots)
            if path.endswith('/approval'):submissions.append(body);return {'accepted':True}
            self.fail(path)
        def approve(kind,detail):
            saved=self.store.chat(cid)
            self.assertEqual(saved['remote_approval'],{'kind':'shell'})
            self.assertNotIn(detail,str(saved))
            return True
        with patch.object(self.api,'call',side_effect=call):
            self.assertEqual(RemoteChat(self.store,cid,self.api,approve,threading.Event()).watch(),'done')
        self.assertEqual(submissions,[{'id':'request','approve':True}])
        self.assertNotIn('remote_approval',self.store.chat(cid))
    def test_chat_pending_turn_replayed_same_key_after_restart(self):
        def remote():return RemoteChat(self.store,self.c['id'],self.api,lambda *_:False,threading.Event())
        with self.assertRaises(OSError):remote().start('task',[])
        pending=self.store.chat(self.c['id'])['pending_submission'];path=self.store.path;self.store.close();self.store=Store(path);remote().recover();d=self.store.chat(self.c['id']);self.assertNotIn('pending_submission',d);self.assertEqual(d['remote_job'],'b'*32);turns=[x for x in self.api.calls if x[0].endswith('/turn')];self.assertEqual(turns[0],turns[1]);self.assertEqual(turns[0][2],pending['key'])
    def test_create_recovery_and_device_isolation(self):
        self.api.fail_create=True;self.api.fail=False;remote=RemoteChat(self.store,self.c['id'],self.api,lambda *_:False,threading.Event())
        with self.assertRaises(OSError):remote.start('task',[])
        self.api.device='other'
        with self.assertRaises(ValueError):remote.recover()
        self.assertTrue(self.store.chat(self.c['id'])['submission_attention']);self.api.device='owner';remote.recover();creates=[x for x in self.api.calls if x[0].endswith('/chats')];self.assertEqual(creates[0],creates[1]);self.assertNotIn('submission_attention',self.store.chat(self.c['id']))
    def test_server_chat_pins_per_chat_supervisor_settings_for_recovery(self):
        self.c.update(supervisor_verification='verified',supervisor_enabled=False)
        self.store.save_chat(self.c)
        self.api.fail_create=True
        remote=RemoteChat(self.store,self.c['id'],self.api,lambda *_:False,threading.Event())
        with self.assertRaises(OSError):
            remote.start('task',[])
        pending=self.store.chat(self.c['id'])['pending_submission']['create']
        self.assertEqual(pending['supervisor_verification'],'verified')
        self.assertFalse(pending['supervisor_enabled'])
        updated=self.store.chat(self.c['id']);updated.update(supervisor_enabled=True,supervisor_verification='fast');self.store.save_chat(updated)
        self.api.fail=False
        remote.recover()
        creates=[call[1] for call in self.api.calls if call[0].endswith('/chats')]
        self.assertEqual(creates,[pending,pending])

    def test_server_history_seed_uses_mirrored_events_when_local_messages_are_empty(self):
        cid=self.c['id']
        self.store.emit(cid,'user',text='First question')
        self.store.emit(cid,'answer',text='First answer')
        history=self.store.conversation_history(cid)
        self.assertEqual(history,[{'role':'user','content':'First question'},
                                  {'role':'assistant','content':'First answer'}])

    def test_switching_remote_compute_rehomes_history_and_resume_prompt(self):
        cid=self.c['id']
        chat=dict(self.c,remote_id='c'*32,remote_compute='host-one',remote_cursor=9,remote_job='d'*32)
        self.store.save_chat(chat)
        self.store.emit(cid,'user',text='Inspect the deployment')
        self.store.emit(cid,'answer',text='The rollout paused before verification')
        remote=RemoteChat(self.store,cid,self.api,lambda *_:False,threading.Event(),
                          compute_id='host-two',chat_config=dict(chat,compute='host-two'))
        with patch.object(remote,'watch',return_value='queued'):
            with self.assertRaises(OSError):remote.start('',[],resume=True)
        pending=self.store.chat(cid)['pending_submission']
        self.assertFalse(pending['resume'])
        self.assertIn('Продолжи',pending['task'])
        self.assertEqual(pending['history'],[{'role':'user','content':'Inspect the deployment'},
                                             {'role':'assistant','content':'The rollout paused before verification'}])
    def test_media_outbox_recovery(self):
        body={'operation':'image_edit','params':{'reference':'x'}}
        with self.assertRaises(OSError):send_media(self.api,self.store,'host',body,'k')
        self.api.device='wrong';self.assertTrue(recover_media(self.api,self.store,'host')['errors']);self.assertEqual(len(self.store.outbox('host')),1);self.api.device='owner';self.assertEqual(recover_media(self.api,self.store,'host')['recovered'],['b'*32]);self.assertFalse(self.store.outbox('host'));turns=[x for x in self.api.calls if x[0].endswith('/media/jobs')];self.assertEqual(turns[0],turns[1])
    def test_preview_formats(self):
        self.assertEqual(preview_kind('.PNG'),'image');self.assertEqual(preview_kind('.mp4'),'media');self.assertEqual(preview_kind('.wav'),'media');self.assertEqual(preview_kind('.srt'),'text');self.assertRaises(ValueError,preview_kind,'.exe')
if __name__=='__main__':unittest.main()
