import json, tempfile, time, threading, unittest, urllib.request, urllib.error, shutil, subprocess, queue
from pathlib import Path
from unittest.mock import Mock,patch
from rkt_control.service import Queue,Server,Runtime,atomic
from rkt_control import operations as ops,compute
from rkt_control.tokens import Tokens,totp
from rkt_control.settings_ui import stage,apply_pending

class Fake:
    def __init__(self,root):self.workspace=root/'work';self.workspace.mkdir(exist_ok=True);self.settings={'queue_limit':20,'domain':'RKT'}
    def validate(self,r):return r|{'mode':r.get('mode','quality'),'params':r.get('params',{})}
    def execute(self,j,progress,stopped=lambda:False):return {'files':[]}

class Optimization(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.rt=Fake(self.root);self.q=Queue(self.root/'jobs',self.rt)
    def tearDown(self):self.tmp.cleanup()
    def test_priority_aging_and_affinity(self):
        now=1000;a={'operation':'image_create','created':600,'priority':-5};b={'operation':'video_create','created':999,'priority':5};self.assertIs(ops.choose([a,b],'quality:video',now),a)
        c={'operation':'video_create','created':1000};d={'operation':'image_edit','created':1000};self.assertIs(ops.choose([c,d],'quality:image',now),d)
    def test_durable_idempotency_owner_and_payload(self):
        req={'operation':'image_create','params':{'prompt':'x'}};a=self.q.add(req,'same','one');b=Queue(self.root/'jobs',self.rt).add(req,'same','one');self.assertEqual(a['id'],b['id']);self.assertNotEqual(self.q.add(req,'same','two')['id'],a['id']);self.assertRaises(ValueError,self.q.add,req|{'params':{'prompt':'y'}},'same','one')
    def test_pause_resume_and_drain(self):
        j=self.q.add({'operation':'image_create'});self.assertEqual(self.q.pause(j['id'])['state'],'paused');self.assertEqual(Queue(self.root/'jobs',self.rt).get(j['id'])['state'],'paused');self.assertEqual(self.q.resume(j['id'])['state'],'queued');self.q.start_direct();self.q.drain();self.assertEqual(self.q.lifecycle()['direct_requests'],1);self.assertRaises(ValueError,self.q.start_direct);self.assertRaises(ValueError,self.q.add,{'operation':'image_create'});self.q.end_direct();self.q.drain(False);self.assertEqual(self.q.lifecycle()['direct_requests'],0)
    def test_parallel_cpu_and_gpu_and_cooperative_cancel(self):
        entered=threading.Event();cpu=threading.Event();released=threading.Event()
        def execute(j,progress,stopped):
            if j['operation']=='video_trim':cpu.set();return {'files':[]}
            entered.set();released.wait(3);return {'partial':stopped(),'files':[]}
        self.rt.execute=execute;g=self.q.add({'operation':'image_create'});c=self.q.add({'operation':'video_trim'});
        for lane in ('gpu','cpu'):threading.Thread(target=self.q.run,args=(lane,),daemon=True).start()
        try:
            self.assertTrue(entered.wait(2));self.assertTrue(cpu.wait(2));self.assertEqual(self.q.cancel(g['id'])['state'],'stop_requested');released.set();end=time.time()+2
            while time.time()<end and self.q.get(g['id'])['state']=='stop_requested':time.sleep(.02)
            self.assertEqual(self.q.get(g['id'])['state'],'cancelled');self.assertEqual(self.q.get(c['id'])['state'],'done')
        finally:released.set();self.q.drain()
    def test_direct_inference_parallel_capacity_and_owner_fairness(self):
        self.rt.cfg=lambda:{'backend':{'resource_lane':'gpu','parallel_sessions':2}}
        ids=['a'*32,'b'*32,'c'*32];owners=['owner-a','owner-b','owner-c'];entered=queue.Queue();release={ident:threading.Event() for ident in ids};errors=[]
        for ident,owner in zip(ids,owners):self.q.start_direct(ident,owner)
        def wait(ident):
            try:
                self.q.wait_direct(ident);entered.put(ident);release[ident].wait(3)
            except BaseException as exc:errors.append(exc)
            finally:self.q.end_direct(ident)
        threads=[threading.Thread(target=wait,args=(ident,),daemon=True) for ident in ids]
        for thread in threads:thread.start()
        try:
            first={entered.get(timeout=1),entered.get(timeout=1)}
            self.assertEqual(first,set(ids[:2]))
            with self.assertRaises(queue.Empty):entered.get(timeout=.15)
            release[ids[0]].set()
            self.assertEqual(entered.get(timeout=1),ids[2])
        finally:
            for event in release.values():event.set()
            for thread in threads:thread.join(2)
        self.assertTrue(all(not thread.is_alive() for thread in threads));self.assertEqual(errors,[])
        self.assertEqual(self.q.lifecycle()['direct_requests'],0)
    def test_owner_jobs_run_in_parallel_up_to_local_capacity(self):
        self.rt.cfg=lambda:{'backend':{'resource_lane':'cpu','parallel_sessions':2}}
        entered=queue.Queue();release=threading.Event();guard=threading.Lock();active=0;maximum=0
        def execute(job,progress,stopped):
            nonlocal active,maximum
            with guard:active+=1;maximum=max(maximum,active)
            entered.put(job['request_owner']);release.wait(3)
            with guard:active-=1
            return {'result':job['request_owner']}
        self.rt.execute=execute
        jobs=[self.q.enqueue({'operation':'agent','mode':'professional','params':{'task':owner}},key='task-'+owner,owner=owner) for owner in ('owner-a','owner-b','owner-c')]
        workers=[threading.Thread(target=self.q.run,args=('gpu',),daemon=True) for _ in range(2)]
        for worker in workers:worker.start()
        try:
            first={entered.get(timeout=1),entered.get(timeout=1)}
            self.assertEqual(first,{'owner-a','owner-b'})
            self.assertEqual(maximum,2)
            with self.assertRaises(queue.Empty):entered.get(timeout=.15)
            release.set()
            self.assertEqual(entered.get(timeout=1),'owner-c')
        finally:
            release.set();self.q.close()
            for worker in workers:worker.join(2)
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertTrue(all(self.q.get(job['id'])['state']=='done' for job in jobs))
    def test_owner_fairness_prevents_backlog_starvation(self):
        self.rt.cfg=lambda:{'backend':{'resource_lane':'gpu','parallel_sessions':2}}
        entered=queue.Queue();release=threading.Event();guard=threading.Lock();active=0
        def execute(job,progress,stopped):
            nonlocal active
            with guard:active+=1
            entered.put((job['request_owner'],job['params']['task']))
            release.wait(3)
            with guard:active-=1
            return {'result':job['params']['task']}
        self.rt.execute=execute
        def add(owner,task):
            return self.q.enqueue({'operation':'agent','mode':'professional','params':{'task':task}},key=task,owner=owner)
        first=[add('owner-a',f'a{i}') for i in (1,2,3)]
        workers=[threading.Thread(target=self.q.run,args=('gpu',),daemon=True) for _ in range(2)]
        for worker in workers:worker.start()
        try:
            self.assertEqual({entered.get(timeout=1)[1],entered.get(timeout=1)[1]},{'a1','a2'})
            b=add('owner-b','b1')
            release.set()
            observed=[entered.get(timeout=1),entered.get(timeout=1)]
            self.assertEqual(observed[0],('owner-b','b1'))
            self.assertEqual(self.q.get(b['id'])['state'],'done')
        finally:
            release.set();self.q.close()
            for worker in workers:worker.join(2)
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertTrue(all(self.q.get(job['id'])['state']=='done' for job in first+[b]))
    def test_owner_rotation_does_not_bypass_priority_policy(self):
        self.q.last_owner['gpu']='owner-a'
        a={'id':'a','operation':'agent','priority':0,'created':time.time(),'request_owner':'owner-a'}
        b={'id':'b','operation':'agent','priority':5,'created':time.time(),'request_owner':'owner-b'}
        self.assertIs(self.q.choose_fair([a,b],'gpu'),b)
    def test_history_retention_and_stats(self):
        h=ops.History(self.root/'hist.sqlite3',60)
        for i in range(65):h.add({'cpu':{'percent':i},'secret':'not saved'},{'queued':0})
        rows=h.read(100);self.assertEqual(len(rows),60);self.assertEqual(rows[0]['cpu']['percent'],5);self.assertNotIn('secret',rows[0]);self.assertEqual(ops.job_stats([{'created':1,'started':3,'finished':7,'state':'done'}])['avg_queue_seconds'],2)
    def test_partial_artifacts_after_interruption(self):
        j=self.q.add({'operation':'image_create'});folder=self.rt.workspace/j['id'];folder.mkdir();out=folder/'image.png';out.write_bytes(b'actual');outside=self.root/'outside.png';outside.write_bytes(b'x');atomic(folder/'partial.json',{'files':[str(out),str(outside)]});j['state']='interrupted';self.assertEqual(compute.files(self.q,j),[out])
    def test_model_catalog_marks_actual_resident(self):
        rt=Mock();rt.cfg.return_value={'backend':{'kind':'ollama','model':'q','vision':True},'profiles':{'professional':{'context':65536}}};rt.r.llm.return_value={'models':[{'name':'q:latest','size':20},{'name':'other'}]};rt.r.ollama_models.return_value=[{'name':'q:latest','size_vram':10}];rt.r.same.side_effect=lambda a,b:a.removesuffix(':latest')==b.removesuffix(':latest');d=ops.model_catalog(rt);self.assertTrue(d['models'][0]['resident']);self.assertFalse(d['models'][1]['resident']);self.assertEqual(d['models'][0]['vram_bytes'],10)
    def test_settings_staged_preserve_local(self):
        agent=self.root/'agent';(agent/'config').mkdir(parents=True);atomic(agent/'config/local.json',{'backend':{'key_env':'KEEP'},'custom':{'x':1}});c={'agent_root':str(agent),'listen_host':'127.0.0.1','port':18765,'queue_limit':10,'session_seconds':43200,'domain':'RKT','tls':{},'allow_project_roots':[]};atomic(self.root/'config.example.json',c)
        a={'backend':{'kind':'ollama','url':'http://localhost:11434','model':'q','vision':True},'context':32768,'steps':20,'seconds':600,'gpu_wait':60,'router':False,'tts_device':'cpu','allow_research_models':False,'comfy_url':'http://localhost:8188'};stage(self.root,{'queue_limit':30},a);self.assertFalse((self.root/'config.json').exists());self.assertTrue(apply_pending(self.root));self.assertEqual(json.loads((agent/'config/local.json').read_text())['backend']['key_env'],'KEEP');self.assertEqual(json.loads((self.root/'config.json').read_text())['queue_limit'],30);self.assertRaises(ValueError,stage,self.root,{'listen_host':'0.0.0.0'},a)
    def test_scoped_tokens_rotation_expiry(self):
        t=Tokens(self.root/'devices.json',allow_legacy=False);now=time.time();x=t.issue_mfa('monitor',scopes=['monitor'],expires_at=now+3600);code=totp(x['secret'],int(now)//30);session=t.login(x['token'],code)['session_token'];ident=t.authenticate(session);self.assertTrue(t.allowed(ident,'monitor'));self.assertFalse(t.allowed(ident,'models'));new=t.rotate(ident);self.assertTrue(new.startswith(ident+'.'));self.assertIsNone(t.authenticate(session));self.assertIn('rotate',[r['action'] for r in t.recent()]);self.assertRaises(ValueError,t.issue_mfa,'expired',expires_at=now-1)
    def test_single_factor_config_ids_are_validated(self):
        from rkt_control.settings_ui import validate_server
        c={'listen_host':'127.0.0.1','port':18765,'queue_limit':10,'session_seconds':43200,'history_samples':60,'media_upload_mib':256,'domain':'RKT','tls':{},'allow_project_roots':[],'single_factor_device_ids':['a'*32]}
        self.assertIs(validate_server(c),c)
        c['single_factor_device_ids']=['invalid']
        with self.assertRaises(ValueError):validate_server(c)
    def test_operator_https_client_trusts_only_configured_server_certificate(self):
        from unittest.mock import Mock,patch
        from rkt_control.client import _opener
        context=Mock()
        with patch('rkt_control.client.ssl.create_default_context',return_value=context),patch('rkt_control.client.urllib.request.build_opener') as build:
            _opener({'tls':{'cert':'C:/server/public-cert.pem'}},'https')
        context.load_verify_locations.assert_called_once_with(cafile='C:/server/public-cert.pem')
        handlers=build.call_args.args
        self.assertTrue(any(isinstance(x,__import__('urllib.request').request.HTTPSHandler) for x in handlers))
    def test_api_schema_scope_idempotency_and_drain(self):
        from rkt_control.desktop import Desktop
        self.q.desktop=Desktop(self.root/'chats',self.q);store=Tokens(self.root/'devices.json');x=store.issue_mfa('monitor',scopes=['monitor']);now=time.time();token=store.login(x['token'],totp(x['secret'],int(now)//30))['session_token'];example.invalid=Server(('127.0.0.1',0),self.q,'admin',devices=store);threading.Thread(target=srv.serve_forever,daemon=True).start();base=f'http://127.0.0.1:{srv.server_port}'
        def req(path,body=None,tok='admin',key=None):
            h={'Authorization':'Bearer '+tok,'Content-Type':'application/json'}
            if key:h['Idempotency-Key']=key
            with urllib.request.urlopen(urllib.request.Request(base+path,data=None if body is None else json.dumps(body).encode(),headers=h),timeout=3) as r:return json.load(r)
        try:
            self.assertEqual(req('/v1/openapi.json')['openapi'],'3.0.3');self.assertEqual(req('/desktop/v1/status',tok=token)['device'],x['token'].split('.')[0]);
            with self.assertRaises(urllib.error.HTTPError) as e:req('/desktop/v1/profile',{'profile':'professional'},token)
            self.assertEqual(e.exception.code,403);a=req('/v1/jobs',{'operation':'image_create'},key='once');b=req('/v1/jobs',{'operation':'image_create'},key='once');self.assertEqual(a['id'],b['id']);self.assertTrue(req('/v1/service/drain',{})['draining']);self.assertEqual(req('/v1/service/shutdown',{})['queued_preserved'],1)
        finally:srv.shutdown();srv.server_close()
    @unittest.skipUnless(shutil.which('ffmpeg'),'ffmpeg not installed')
    def test_real_cpu_video_trim(self):
        from rkt_agent import av
        src=self.root/'source.mp4';subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i','color=c=blue:s=64x64:r=10:d=2','-c:v','libx264',str(src)],check=True,timeout=20);out=Path(av.edit({'paths':{'ffmpeg':'ffmpeg'}},self.root,'trim',src,start=0,duration=1));self.assertGreater(out.stat().st_size,100)

if __name__=='__main__':unittest.main()
