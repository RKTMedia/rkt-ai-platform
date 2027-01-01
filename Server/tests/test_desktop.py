import base64, json, os, sys, tempfile, threading, time, unittest, urllib.request, urllib.error
from pathlib import Path
from unittest.mock import Mock, patch
from rkt_control.service import Queue,Server,atomic,read
from rkt_control.desktop import Desktop, previous_media_reference
from rkt_control.tokens import Tokens
from rkt_control.bridge import Bridge

class FakeRuntime:
    def __init__(self,root):
        self.workspace=root/'work'; self.workspace.mkdir(); self.settings={'queue_limit':10}; self.root=root
    def roots(self): return [self.workspace]
    def validate(self,req):
        if req.get('operation')!='profile': raise ValueError('Only test profile')
        return req|{'mode':'quality'}

class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.rt=FakeRuntime(self.root);self.q=Queue(self.root/'jobs',self.rt);self.desktop=Desktop(self.root/'chats',self.q); self.q.desktop=self.desktop;self.tokens=Tokens(self.root/'devices.json');self.a=self.tokens.issue('Laptop');self.b=self.tokens.issue('Workstation');self.aid=self.a.split('.')[0];self.bid=self.b.split('.')[0]
        self.server=Server(('127.0.0.1',0),self.q,'automation-test-token',devices=self.tokens);threading.Thread(target=self.server.serve_forever,daemon=True).start();self.base=f'http://127.0.0.1:{self.server.server_port}'
    def tearDown(self): self.server.shutdown();self.server.server_close();self.tmp.cleanup()
    def call(self,path,body=None,token=None):
        r=urllib.request.Request(self.base+path,data=None if body is None else json.dumps(body).encode(),headers={'Authorization':'Bearer '+(token or self.a),'Content-Type':'application/json'});return json.load(urllib.request.urlopen(r,timeout=3))
    def err(self,status,path,body=None,token=None):
        with self.assertRaises(urllib.error.HTTPError) as e:self.call(path,body,token)
        self.assertEqual(e.exception.code,status)
    def create(self,**params): return self.call('/desktop/v1/chats',{'mode':'professional',**params})
    def test_device_token_hash_revocation(self):
        self.assertEqual(self.call('/desktop/v1/status')['device'],self.aid);self.assertNotIn(self.a,(self.root/'devices.json').read_text());self.tokens.revoke(self.aid);self.err(401,'/desktop/v1/status');self.assertEqual(self.call('/desktop/v1/status',token=self.b)['device'],self.bid)
    def test_server_project_roots(self):
        project=self.root/'approved';project.mkdir();hidden=self.root/'.secrets';hidden.mkdir();self.rt.settings.update(allow_project_roots=[str(project),str(hidden),str(self.root/'missing')],domain='RKT');r=self.call('/desktop/v1/projects');self.assertEqual(r,{'roots':[str(project.resolve())],'domain':'RKT'});self.err(401,'/desktop/v1/projects',token='REDACTED');self.assertEqual(self.create(project=str(project))['project'],str(project.resolve()))
    def test_automation_and_desktop_separate(self):
        self.err(401,'/desktop/v1/status',token='REDACTED');self.err(401,'/v1/status');self.assertIn('jobs',self.call('/v1/status',token='REDACTED'))
    def test_create_modes_and_permissions(self):
        c=self.create(mode='assistant');self.assertEqual(c['permissions'],'readonly');self.err(400,'/desktop/v1/chats',{'mode':'quality'});self.assertEqual(self.create(mode='quality',personal=True)['mode'],'quality');self.assertEqual(self.create(permissions='full')['permissions'],'full');self.assertEqual(self.create(permissions='confirm')['permissions'],'confirm');self.err(400,'/desktop/v1/chats',{'location':'client','mode':'fast','personal':True,'local_project':'C:/tmp'})
    def test_selected_media_model_and_more_than_eight_attachments_reach_chat_job(self):
        from pathlib import Path
        catalog={'models':[],'media_pipelines':[{'id':'wan22-t2v','backend':'comfy','kind':'video'}]}
        with patch('rkt_control.operations.model_catalog',return_value=catalog):
            chat=self.desktop.create({'mode':'assistant','media_model':'wan22-t2v'},owner='local-admin')
            uploaded=self.desktop.upload(chat['id'],{'name':'reference.webm','data':base64.b64encode(b'webm').decode()})
            self.assertEqual(Path(uploaded['path']).suffix,'.webm')
            paths=[]
            for index in range(10):
                path=Path(chat['project'])/f'clip-{index}.mp4';path.write_bytes(b'video');paths.append(str(path))
            with patch.object(self.q,'enqueue',return_value={'id':'queued'}) as enqueue:
                self.desktop.submit(chat['id'],{'task':'Animate each attached clip','attachments':paths},owner='local-admin')
            request=enqueue.call_args.args[0]
            self.assertEqual(len(request['params']['attachments']),10)
            self.assertEqual(request['params']['media_model'],'wan22-t2v')
            self.assertEqual(request['params']['media_model_kind'],'video')
            self.assertEqual(self.desktop.meta(chat['id'])['media_model'],{'id':'wan22-t2v','kind':'video'})
    def test_previous_media_reference_resolves_ordinal_and_edit_context(self):
        root=self.rt.workspace/'references';root.mkdir();first=root/'first.png';second=root/'second.png';generated=root/'generated.png';variant=root/'variant-2.png'
        for path in (first,second,generated,variant):path.write_bytes(b'image')
        session={'messages':[{'role':'user','attachments':[str(first),str(second)]}],'media_artifacts':[str(generated),str(variant)]}
        self.assertEqual(previous_media_reference('изменить первое фото',session,root,'image'),first)
        self.assertEqual(previous_media_reference('Сделай фон светлее',session,root,'image'),variant)
        self.assertEqual(previous_media_reference('верни второй вариант',session,root,'image'),variant)
        self.assertIsNone(previous_media_reference('создай новую картинку',session,root,'image'))
    def test_supervisor_options_are_validated_and_persisted(self):
        chat=self.create(mode='assistant',supervisor_enabled=False,supervisor_verification='deep')
        meta=self.desktop.meta(chat['id'])
        self.assertFalse(meta['supervisor_enabled'])
        self.assertEqual(meta['supervisor_verification'],'deep')
        self.err(400,'/desktop/v1/chats',{'supervisor_verification':'unknown'})
        self.err(400,'/desktop/v1/chats',{'supervisor_enabled':'false'})
    def test_chat_settings_api_updates_supervisor_and_permission_modes(self):
        cid=self.create()['id'];route='/desktop/v1/chats/'+cid+'/settings'
        updated=self.call(route,{'supervisor_enabled':False,'supervisor_verification':'verified','permissions':'full'})
        self.assertFalse(updated['supervisor_enabled'])
        self.assertEqual((updated['supervisor_verification'],updated['permissions']),('verified','full'))
        self.call(route,{'permissions':'readonly'})
        self.call(route,{'permissions':'workspace'})
        legacy=self.call(route,{'permissions':'confirm'});self.assertEqual(legacy['permissions'],'confirm')
        self.err(400,route,{'supervisor_enabled':'false'})
        self.err(400,route,{'permissions':'readonly'},self.b)
    def test_persistent_chat_and_events(self):
        c=self.create(title='Persistent');cid=c['id'];self.desktop.append(cid,'text','job',text='привет');s=self.call('/desktop/v1/chats/'+cid);self.assertEqual(s['events'][0]['text'],'привет');self.desktop.append(cid,'text','job',text='мир');self.assertEqual(self.call('/desktop/v1/chats/'+cid+'?after='+str(s['cursor']))['events'][0]['text'],'мир');d=Desktop(self.root/'chats',self.q);self.assertEqual(d.meta(cid)['title'],'Persistent')
    def test_reconnect_after_truncated_event_keeps_previous_cursor(self):
        cid=self.create()['id']; route='/desktop/v1/chats/'+cid
        self.desktop.append(cid,'text','job',text='persisted')
        cursor=self.call(route)['cursor']
        with (self.root/'chats'/(cid+'.jsonl')).open('ab') as stream:
            stream.write(b'{"kind":"activity","text":"' + b'x'*10000 + b'\xf0')
        gap=self.call(route+'?after='+str(cursor))
        self.assertEqual((gap['events'],gap['cursor']),([],cursor))
        recovered=Desktop(self.root/'chats',self.q)
        recovered.append(cid,'answer','job',text='resumed')
        following=self.call(route+'?after='+str(cursor))
        self.assertEqual([row['text'] for row in following['events']],['resumed'])
        self.assertEqual([row['text'] for row in self.call(route)['events']],['persisted','resumed'])
    def test_one_active_turn_and_cancel(self):
        cid=self.create()['id'];p='/desktop/v1/chats/'+cid;self.call(p+'/turn',{'task':'test'});self.err(400,p+'/turn',{'task':'duplicate'});self.assertEqual(self.call(p+'/stop',{})['state'],'cancelled');self.call(p+'/turn',{'task':'next'})
    def test_supervisor_global_preference_is_applied_per_turn(self):
        cid=self.create(supervisor_enabled=True)['id'];route='/desktop/v1/chats/'+cid
        self.call(route+'/turn',{'task':'first','supervisor_enabled':False})
        self.assertFalse(self.desktop.meta(cid)['supervisor_enabled'])
        self.call(route+'/stop',{})
        self.call(route+'/turn',{'task':'next','supervisor_enabled':True})
        self.assertTrue(self.desktop.meta(cid)['supervisor_enabled'])
        self.err(400,route+'/turn',{'task':'invalid','supervisor_enabled':'false'})
        self.call(route+'/stop',{})
    def test_client_bound_to_origin(self):
        cid=self.create(location='client',local_project='C:/project')['id'];self.err(400,'/desktop/v1/chats/'+cid+'/turn',{'task':'test'},self.b);self.err(400,'/desktop/v1/client/claim',{'chat':cid},self.b);self.assertIsNone(self.call('/desktop/v1/client/claim',{'chat':cid})['tool'])
    def test_bridge_one_shot(self):
        cid=self.create(location='client',local_project='C:/project')['id'];out=[];t=threading.Thread(target=lambda:out.append(self.desktop.bridge.request(self.aid,cid,'read_file',{'path':'x'})));t.start();end=time.time()+2
        tool=None
        while not tool and time.time()<end:tool=self.call('/desktop/v1/client/claim',{'chat':cid})['tool'];time.sleep(.02)
        self.assertIsNotNone(tool);self.assertIsNone(self.call('/desktop/v1/client/claim',{'chat':cid})['tool']);self.err(404,'/desktop/v1/client/result',{'id':tool['id'],'result':'wrong'},self.b);self.call('/desktop/v1/client/result',{'id':tool['id'],'result':'actual'});t.join(2);self.assertEqual(out,['actual']);self.err(404,'/desktop/v1/client/result',{'id':tool['id'],'result':'replay'})
    def test_upload_and_artifact(self):
        cid=self.create()['id'];route='/desktop/v1/chats/'+cid;raw=base64.b64encode(b'abc').decode();self.err(400,route+'/upload',{'name':'../bad.png','data':raw});p=self.call(route+'/upload',{'name':'test.png','data':raw})['path'];self.assertEqual(Path(p).read_bytes(),b'abc');self.call(route+'/turn',{'task':'image','attachments':[p]});root=Path(self.desktop.meta(cid)['project']);out=root/'generated.png';out.write_bytes(b'output');self.desktop.register_artifacts(cid,'job','generate_image',json.dumps({'files':[str(out),str(self.root/'devices.json')]}));s=self.call(route);arts=[e for e in s['events'] if e['kind']=='artifact'];self.assertEqual(len(arts),1);r=urllib.request.Request(self.base+route+'/artifacts/'+arts[0]['id'],headers={'Authorization':'Bearer '+self.a});self.assertEqual(urllib.request.urlopen(r).read(),b'output');other=self.create()['id'];self.err(404,'/desktop/v1/chats/'+other+'/artifacts/'+arts[0]['id'])
    def test_profile_queue(self):
        j=self.call('/desktop/v1/profile',{'profile':'professional','warm':True});self.assertEqual(j['operation'],'profile');self.assertEqual(j['state'],'queued')
    def test_approval_scope(self):
        cid=self.create()['id'];other=self.create()['id'];self.desktop.approvals['sample']={'id':'sample','chat':cid,'decision':None};self.err(404,'/desktop/v1/chats/'+other+'/approval',{'id':'sample','approve':True});self.err(400,'/desktop/v1/chats/'+cid+'/approval',{'id':'sample','approve':'true'});self.assertTrue(self.call('/desktop/v1/chats/'+cid+'/approval',{'id':'sample','approve':True})['approved'])

@unittest.skipUnless(os.getenv('RKT_TEST_AGENT_ROOT'),'Set RKT_TEST_AGENT_ROOT to integrated test copy')
class EngineTransportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);sys.path.insert(0,os.environ['RKT_TEST_AGENT_ROOT']);self.addCleanup(sys.path.pop,0);from rkt_agent.config import load
        from rkt_agent.locking import lease
        from rkt_agent import session,engine
        self.sess=session;self.engine=engine;self.c=load();self.c['paths']['gpu_lock']=str(self.root/'gpu.lock');self.c['paths']['kb']=str(self.root/'kb');self.c['limits']['steps']=5;self.c['limits']['seconds']=10
        self.rt=FakeRuntime(self.root);self.rt.cfg=lambda:self.c;self.rt.lease=lease;self.q=Queue(self.root/'jobs',self.rt);self.d=Desktop(self.root/'chats',self.q);self.q.desktop=self.d
        self.stack=[patch.object(session,'ROOT',self.root),patch.object(engine,'get_json',return_value={}),patch.object(engine,'prepare_llm')]
        for p in self.stack:p.start();self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
    def chat(self,mode='professional',**p):return self.d.create({'mode':mode,**p},'owner')
    def job(self,c,task='task'):return self.d.submit(c['id'],{'task':task},'owner')
    def mock_chat(self,steps):
        def fn(_self,messages,tools,context,on_text):
            val=steps.pop(0)
            if callable(val):return val(messages,tools,context,on_text)
            if isinstance(val,str):on_text(val);return {'role':'assistant','content':val,'tool_calls':[]},{}
            name,args=val;return {'role':'assistant','content':'','tool_calls':[{'id':'call_'+name,'function':{'name':name,'arguments':args}}]},{}
        return patch('rkt_agent.backend.Backend.chat',new=fn)
    def test_repeated_restart_of_recovered_job(self):
        chat=self.chat();job=self.job(chat)
        job.update(state='running',auto_resume='transport',started=time.time())
        self.q.save(job)
        session=self.sess.Session(name=chat['session'],project=chat['project'])
        session.data.update(status='running',desktop_turn=job['id'],resume_hint='checkpoint',
                            messages=[{'role':'user','content':'test'}])
        session.save()
        queue=Queue(self.root/'jobs',self.rt)
        desktop=Desktop(self.root/'chats',queue)
        desktop.restore_after_restart(lambda _:True)
        self.assertEqual(queue.get(job['id'])['state'],'queued')
        self.assertEqual(queue.get(job['id'])['auto_resume'],'checkpoint')

    def test_queued_chat_pause_resume(self):
        chat=self.chat();job=self.job(chat)
        self.assertEqual(self.q.operator_action(job['id'],'pause')['state'],'paused')
        with self.assertRaises(ValueError):self.job(chat)
        self.assertEqual(self.q.operator_action(job['id'],'resume')['state'],'queued')

    def test_approval_record_survives_restart_without_replay(self):
        path=self.d.approval_root/'test.json'
        atomic(path,{'state':'waiting','id':'test'})
        desktop=Desktop(self.root/'chats',self.q)
        self.assertEqual(read(path)['state'],'interrupted')
        self.assertFalse(desktop.approvals)

    def test_server_write_and_continue(self):
        c=self.chat();j=self.job(c)
        with self.mock_chat([('write_file',{'path':'a.txt','content':'done'}),'completed']):r=self.d.execute(j,lambda _:None)
        self.assertEqual(r['session_status'],'responded');self.assertEqual((Path(c['project'])/'a.txt').read_text(),'done');events=self.d.snapshot(c['id'])['events'];self.assertTrue(any(x['kind']=='tool_start' for x in events));self.assertTrue(any(x['kind']=='text' and 'completed' in x['text'] for x in events));self.assertEqual(self.sess.Session(name=c['session']).data['status'],'responded')

    def test_restart_resumes_persisted_inference_without_replaying_a_write(self):
        class SimulatedExit(BaseException):
            pass

        chat = self.chat()
        job = self.job(chat)
        job.update(state='running',started=time.time())
        self.q.save(job)
        operation = ('write_file',{'path':'proof.txt','content':'written'})

        def exit_before_inference(*args):
            raise SimulatedExit

        second = ('write_file',{'path':'second.txt','content':'observed'})
        with self.mock_chat([operation,second,exit_before_inference]), self.assertRaises(SimulatedExit):
            self.d.execute(job,lambda _:None)
        self.assertEqual((Path(chat['project'])/'proof.txt').read_text(),'written')
        session = self.sess.Session(name=chat['session'])
        self.assertEqual(session.data['resume_hint'],'checkpoint')

        queue = Queue(self.root/'jobs',self.rt)
        desktop = Desktop(self.root/'chats',queue)
        self.assertEqual(queue.get(job['id'])['state'],'interrupted')
        desktop.restore_after_restart(lambda owner:owner=='owner')
        resumed = queue.get(job['id'])
        self.assertEqual(resumed['auto_resume'],'checkpoint')
        self.assertEqual(resumed['state'],'queued')
        with self.mock_chat([operation,'Inspected checkpoint','Finished from checkpoint']):
            desktop.execute(resumed,lambda _:None)
        events = desktop.snapshot(chat['id'])['events']
        self.assertTrue(any('succeeded before automatic resume' in row.get('text','') for row in events))
        self.assertEqual(sum(event['kind']=='user' for event in events),1)

    def test_restart_does_not_resume_unknown_effects_or_revoked_owners(self):
        for allowed, pending in [(True,{'tool':'write_file'}),(False,None)]:
            chat = self.chat()
            job = self.job(chat)
            job.update(state='running',started=time.time())
            self.q.save(job)
            session = self.sess.Session(name=chat['session'],project=chat['project'])
            session.data.update(status='running',desktop_turn=job['id'],resume_hint='checkpoint',
                                pending=pending,messages=[{'role':'user','content':'test'}])
            session.save()

            queue = Queue(self.root/'jobs',self.rt)
            desktop = Desktop(self.root/'chats',queue)
            desktop.restore_after_restart(lambda _:allowed)
            saved = queue.get(job['id'])
            self.assertEqual(saved['state'],'interrupted')
            self.assertNotIn('auto_resume',saved)

    def test_inference_transport_retry_keeps_job_and_allows_other_owner(self):
        first = self.chat()
        second = self.d.create({'mode':'professional'},'other')
        interrupted = self.job(first,'First owner')
        independent = self.d.submit(second['id'],{'task':'Other owner'},'other')
        attempts = []

        def inference(_backend,messages,_tools,_context,_on_text):
            user = next(row['content'] for row in reversed(messages) if row['role']=='user')
            attempts.append(user)
            if user=='First owner' and attempts.count(user)<=2:
                raise ConnectionError('temporary test disconnect')
            return {'role':'assistant','content':'Finished '+user,'tool_calls':[]}, {}

        worker = threading.Thread(target=self.q.run,daemon=True)
        with patch('rkt_agent.backend.Backend.chat',new=inference):
            worker.start()
            try:
                deadline = time.monotonic()+8
                while self.q.get(interrupted['id'])['state'] not in ('done','failed') and time.monotonic()<deadline:
                    time.sleep(.025)
            finally:
                self.q.close()
                worker.join(3)

        self.assertEqual(self.q.get(interrupted['id'])['state'],'done')
        self.assertEqual(self.q.get(independent['id'])['state'],'done')
        self.assertEqual(attempts,['First owner','First owner','Other owner','First owner'])
        events = self.d.snapshot(first['id'])['events']
        self.assertEqual(sum(event['kind']=='user' for event in events),1)
        self.assertTrue(all(event['job']==interrupted['id'] for event in events))
    def test_live_steering_prevents_stale_server_write(self):
        c=self.chat();j=self.job(c)
        def old(messages,tools,context,on_text):
            self.d.steer(c['id'],'Write b.txt instead','owner')
            return {'role':'assistant','content':'','tool_calls':[{'id':'old','function':{'name':'write_file','arguments':{'path':'a.txt','content':'obsolete'}}}]},{}
        def new(messages,tools,context,on_text):
            self.assertIn('Write b.txt instead',str(messages))
            return {'role':'assistant','content':'','tool_calls':[{'id':'new','function':{'name':'write_file','arguments':{'path':'b.txt','content':'current'}}}]},{}
        with self.mock_chat([old,new,('finish',{'summary':'written','outcome':'done'})]):r=self.d.execute(j,lambda _:None)
        self.assertEqual(r['session_status'],'done');self.assertFalse((Path(c['project'])/'a.txt').exists());self.assertEqual((Path(c['project'])/'b.txt').read_text(),'current')
        session=self.sess.Session(name=c['session']);self.assertEqual(len(session.data['applied_direction_ids']),1)

    def test_assistant_no_tools(self):
        c=self.chat('assistant');j=self.job(c)
        def check(messages,tools,context,on_text):self.assertEqual(tools,[]);on_text('hello');return {'role':'assistant','content':'hello','tool_calls':[]},{}
        with self.mock_chat([check]):self.assertEqual(self.d.execute(j,lambda _:None)['answer'],'hello')
    def test_assistant_selected_media_model_runs_only_media_tool_and_keeps_artifact(self):
        from pathlib import Path
        catalog={'models':[],'media_pipelines':[{'id':'qwen-image','backend':'comfy','kind':'image'}]}
        with patch('rkt_control.operations.model_catalog',return_value=catalog):
            chat=self.chat('assistant',media_model='qwen-image',personal=True);job=self.job(chat,'Create a portrait')
            output=Path(chat['project'])/'artifacts'/'portrait.png';output.parent.mkdir(exist_ok=True);output.write_bytes(b'image')
            media=Mock();media.run.return_value={'files':[str(output)]}
            def choose(messages,schemas,context,on_text):
                names={item['function']['name'] for item in schemas}
                self.assertTrue({'generate_image','edit_image','edit_images_batch','inspect_media_artifact'}<=names)
                self.assertFalse({'write_file','replace_text','run_powershell','remote_exec'}&names)
                return {'role':'assistant','content':'','tool_calls':[{'id':'image-1','function':{'name':'generate_image','arguments':{'prompt':'portrait'}}}]},{}
            with patch('rkt_agent.tools.Media',return_value=media),self.mock_chat([choose,'Finished']):
                result=self.d.execute(job,lambda _:None)
            self.assertEqual(result['answer'],'Finished')
            self.assertEqual(media.run.call_args.args[1:3],('create',{'prompt':'portrait','media_model':'qwen-image','media_model_kind':'image'}))
            self.assertIn(str(output),self.d.meta(chat['id'])['media_artifacts'])
            self.assertTrue(any(event['kind']=='artifact' for event in self.d.snapshot(chat['id'])['events']))
    def test_assistant_publishes_supervisor_replacement_over_streamed_draft(self):
        c=self.chat('assistant',supervisor_verification='verified');j=self.job(c)
        def review(packet, owner=None):
            if packet['trigger']!='answer':
                return {'available':False}
            self.assertEqual(packet['verification'],'verified')
            return {'available':True,'action':'replace_answer','task':packet['task'],
                    'revision':packet['revision'],'reason':'Supplied evidence contradicts draft',
                    'instruction':'Replace incorrect deadline','replacement':'The deadline is Friday.'}
        with self.mock_chat(['The deadline is Monday.']),patch('rkt_control.supervisor.service.review',side_effect=review):
            result=self.d.execute(j,lambda _:None)
        self.assertEqual(result['answer'],'The deadline is Friday.')
        texts=[e['text'] for e in self.d.snapshot(c['id'])['events'] if e['kind']=='answer']
        self.assertEqual(texts,['The deadline is Friday.'])
    def test_assistant_regenerates_and_rechecks_in_verified_mode(self):
        c=self.chat('assistant',supervisor_verification='verified');j=self.job(c)
        reviewed=[]
        def review(packet, owner=None):
            if packet['trigger']!='answer':
                return {'available':False}
            reviewed.append(packet['draft'])
            if len(reviewed)==1:
                return {'available':True,'action':'verify','task':packet['task'],
                        'revision':packet['revision'],'reason':'Incorrect tax total',
                        'instruction':'Calculate the tax on subtotal 150 at 19 percent.'}
            return {'available':True,'action':'pass','task':packet['task'],'revision':packet['revision']}
        def corrected(messages,tools,context,on_text):
            self.assertIn('Calculate the tax on subtotal 150',messages[0]['content'])
            text='150 * 0.19 = 28.5; 150 + 28.5 = 178.5'
            on_text(text)
            return {'role':'assistant','content':text,'tool_calls':[]},{}
        with self.mock_chat(['150 * 0.19 = 29',corrected]),patch('rkt_control.supervisor.service.review',side_effect=review):
            result=self.d.execute(j,lambda _:None)
        self.assertEqual(reviewed,['150 * 0.19 = 29','150 * 0.19 = 28.5; 150 + 28.5 = 178.5'])
        self.assertEqual(result['answer'],reviewed[-1])
        texts=[e['text'] for e in self.d.snapshot(c['id'])['events'] if e['kind']=='answer']
        self.assertEqual(texts,[reviewed[-1]])
    def test_assistant_stops_correcting_after_verification_budget(self):
        c=self.chat('assistant',supervisor_verification='verified');j=self.job(c)
        def review(packet, owner=None):
            if packet['trigger']!='answer':
                return {'available':False}
            return {'available':True,'action':'verify','task':packet['task'],
                    'revision':packet['revision'],'event_id':packet['event_id'],
                    'reason':'The arithmetic is still wrong.',
                    'instruction':'Recompute without reusing '+packet['draft']}
        with self.mock_chat(['2 + 3 = 6','2 + 3 = 7']),patch('rkt_control.supervisor.service.review',side_effect=review):
            result=self.d.execute(j,lambda _:None)
        self.assertEqual(result['session_status'],'paused')
        self.assertIn('The arithmetic is still wrong.',result['answer'])
        self.assertNotIn('2 + 3 = 7',result['answer'])
    def test_real_client_file_via_bridge(self):
        clientroot=Path(os.environ.get('RKT_TEST_CLIENT_ROOT',Path(__file__).resolve().parents[2]/'Client'))
        if not (clientroot/'rkt_client/local.py').is_file(): self.skipTest('Client package not installed on server; run combined distribution test')
        sys.path.insert(0,str(clientroot));self.addCleanup(sys.path.pop,0);from rkt_client.local import LocalTools
        local=self.root/'laptop';local.mkdir();c=self.chat(location='client',local_project=str(local));j=self.job(c);res=[];errors=[]
        def model(messages,tools,context,on_text):self.assertTrue(any(t['function']['name']=='write_file' for t in tools));self.assertFalse(any(t['function']['name']=='search_kb' for t in tools));return {'role':'assistant','content':'','tool_calls':[{'id':'call1','function':{'name':'write_file','arguments':{'path':'local.txt','content':'from laptop'}}}]},{}
        def work():
            try:res.append(self.d.execute(j,lambda _:None))
            except BaseException as e:errors.append(e)
        with self.mock_chat([model,'done']):
            t=threading.Thread(target=work,daemon=True);t.start();end=time.time()+3;tool=None
            while not tool and time.time()<end:tool=self.d.claim('owner',c['id']);time.sleep(.03)
            self.assertIsNotNone(tool);result=LocalTools(local,'workspace',lambda *_:False).run(tool['name'],tool['args']);self.d.bridge.complete('owner',tool['id'],result);t.join(3)
        self.assertFalse(errors);self.assertEqual(res[0]['session_status'],'responded');self.assertEqual((local/'local.txt').read_text(),'from laptop');self.assertFalse((Path(c['project'])/'local.txt').exists())
    def test_server_shell_approval(self):
        c=self.chat(supervisor_enabled=False);j=self.job(c)
        with self.mock_chat([('run_powershell',{'command':'Get-Date'}),'done']),patch('rkt_agent.tools.Tools.shell',return_value='exit=0\nactual') as sh:
            waiting=self.d.execute(j,lambda _:None)
            self.assertEqual(waiting['resume_hint'],'permission_wait')
            j.update(state='paused',started=time.time(),result=waiting);self.q.save(j)
            self.d=Desktop(self.root/'chats',self.q)
            approval=self.d.snapshot(c['id'])['approval']
            self.assertIn('Get-Date',approval['detail']);sh.assert_not_called()
            self.d.approve(c['id'],approval['id'],True)
            queued=self.q.get(j['id'])
            self.assertEqual(queued['auto_resume'],'permission_wait')
            result=self.d.execute(queued,lambda _:None)
            sh.assert_called_once()
        self.assertEqual(result['session_status'],'responded')
        self.assertEqual(read(self.d.approval_root/(approval['id']+'.json'))['state'],'consumed')

    def test_denial_and_new_direction_never_dispatch_pending_server_call(self):
        for supersede in (False,True):
            with self.subTest(supersede=supersede):
                chat=self.chat(supervisor_enabled=False);job=self.job(chat)
                with self.mock_chat([('run_powershell',{'command':'Get-Date'}),'No action taken']), \
                        patch('rkt_agent.tools.Tools.shell') as shell:
                    waiting=self.d.execute(job,lambda _:None)
                    self.assertEqual(waiting['resume_hint'],'permission_wait')
                    job.update(state='paused',started=time.time(),result=waiting);self.q.save(job)
                    approval=self.d.snapshot(chat['id'])['approval']
                    if supersede:
                        self.d.steer(chat['id'],'Do not run the pending command.','owner')
                    else:
                        self.d.approve(chat['id'],approval['id'],False)
                    result=self.d.execute(self.q.get(job['id']),lambda _:None)
                    self.assertEqual(result['session_status'],'responded')
                    shell.assert_not_called()
                    expected='superseded' if supersede else 'consumed'
                    self.assertEqual(read(self.d.approval_root/(approval['id']+'.json'))['state'],expected)

class TransferTests(unittest.TestCase):
    def test_file_changes_after_headers(self):
        from rkt_control.service import send_artifact
        from io import BytesIO
        for data in (b'abcdef',b'a'):
            with tempfile.TemporaryFile() as f:
                f.write(b'abc')
                f.seek(0)
                handler=Mock(close_connection=False,wfile=BytesIO())
                def change():
                    f.write(data)
                    f.truncate()
                    f.seek(0)
                handler.end_headers.side_effect=change
                send_artifact(handler,f)
                handler.send_header.assert_any_call('Content-Length','3')
                self.assertEqual(handler.wfile.getvalue(),data[:3])
                self.assertEqual(handler.close_connection,len(data)<3)
