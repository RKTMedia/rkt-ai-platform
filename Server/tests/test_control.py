import json, os, sys, tempfile, threading, time, unittest, urllib.request, urllib.error, shutil
from pathlib import Path
from unittest.mock import patch, Mock
from rkt_control import metrics
from rkt_control.service import Queue,Server,Runtime,config,init_token,local_path,atomic
from integration.install_integration import transform,install

class FakeRuntime:
    settings={'queue_limit':3}
    def validate(self,req):
        if 'operation' not in req:raise ValueError('operation required')
        return {'operation':req['operation'],'mode':'fast','params':req.get('params',{})}
    def execute(self,j,progress):
        progress('step 1')
        if j['operation']=='fail':raise RuntimeError('simulated failure')
        return {'files':['example.png']}

class ControlTests(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
    def tearDown(self):self.tmp.cleanup()
    def test_token_stable(self):
        a=init_token(self.root);self.assertEqual(a,init_token(self.root));self.assertGreater(len(a),40)
    def test_recover_running_not_replayed(self):
        q=Queue(self.root,FakeRuntime()); j=q.add({'operation':'image'}); q.items[j['id']]['state']='running';q.save(q.items[j['id']]); b=Queue(self.root,FakeRuntime());self.assertEqual(b.get(j['id'])['state'],'interrupted')
    def test_pending_persist_and_cancel(self):
        q=Queue(self.root,FakeRuntime()); j=q.add({'operation':'image'}); self.assertEqual(Queue(self.root,FakeRuntime()).get(j['id'])['state'],'queued');q.cancel(j['id']);self.assertEqual(q.get(j['id'])['state'],'cancelled');self.assertRaises(ValueError,q.cancel,j['id'])
    def test_queue_limit(self):
        q=Queue(self.root,FakeRuntime());[q.add({'operation':'image'}) for _ in range(3)];self.assertRaises(ValueError,q.add,{'operation':'image'})
    def test_worker_fifo_and_failure(self):
        q=Queue(self.root,FakeRuntime()); a=q.add({'operation':'fail'});b=q.add({'operation':'image'});threading.Thread(target=q.run,daemon=True).start();end=time.time()+3
        while time.time()<end and q.get(b['id'])['state']!='done':time.sleep(.02)
        self.assertEqual(q.get(a['id'])['state'],'failed');self.assertEqual(q.get(b['id'])['result']['files'],['example.png']);self.assertLessEqual(q.get(a['id'])['finished'],q.get(b['id'])['started'])
    def test_api_roundtrip(self):
        q=Queue(self.root,FakeRuntime());server=Server(('127.0.0.1',0),q,'test-secret');threading.Thread(target=server.serve_forever,daemon=True).start();base=f'http://127.0.0.1:{server.server_port}'
        def req(path,body=None,token='REDACTED'):
            r=urllib.request.Request(base+path,data=None if body is None else json.dumps(body).encode(),headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'});return json.load(urllib.request.urlopen(r,timeout=3))
        try:
            with self.assertRaises(urllib.error.HTTPError) as e:req('/v1/status',token='REDACTED')
            self.assertEqual(e.exception.code,401)
            a=req('/v1/jobs',{'operation':'image'});self.assertEqual(req('/v1/jobs/'+a['id'])['state'],'queued');self.assertEqual(req('/v1/jobs/'+a['id']+'/cancel',{})['state'],'cancelled');self.assertEqual(len(req('/v1/status')['jobs']),1)
            with self.assertRaises(urllib.error.HTTPError) as e:req('/v1/jobs',{})
            self.assertEqual(e.exception.code,400)
        finally:server.shutdown();server.server_close()
    def test_metrics_history_api_returns_bounded_ordered_samples(self):
        q=Queue(self.root/'jobs',FakeRuntime());server=Server(('127.0.0.1',0),q,'test-secret');threading.Thread(target=server.serve_forever,daemon=True).start();base=f'http://127.0.0.1:{server.server_port}'
        try:
            for n in range(3):q.history.add({'cpu':{'percent':n},'private_field':'not exposed'},{'queued':n})
            req=urllib.request.Request(base+'/v1/metrics/history?limit=2',headers={'Authorization':'Bearer test-secret'})
            samples=json.load(urllib.request.urlopen(req,timeout=3))['samples']
            self.assertEqual([x['cpu']['percent'] for x in samples],[1,2]);self.assertEqual(samples[-1]['queue'],{'queued':2})
            self.assertNotIn('private_field',samples[-1])
        finally:server.shutdown();server.server_close()
    def test_generation_metrics_api_returns_recent_allowlisted_usage(self):
        old=(metrics.ledger,metrics.generation_limit,metrics.last,metrics.models,metrics.totals)
        server=None
        try:
            metrics.last={};metrics.models={};metrics.totals={'requests':0,'completion_tokens':0}
            metrics.configure(self.root/'generations.sqlite3',limit=2)
            metrics.record({'model':'api-metric-test','completion_tokens':1,'wall_seconds':1,'prompt':'not stored'})
            metrics.record({'model':'api-metric-test','completion_tokens':2,'wall_seconds':1,'private':'not stored'})
            q=Queue(self.root/'jobs',FakeRuntime());server=Server(('127.0.0.1',0),q,'test-secret');threading.Thread(target=server.serve_forever,daemon=True).start()
            req=urllib.request.Request(f'http://127.0.0.1:{server.server_port}/v1/metrics/generations?limit=1',headers={'Authorization':'Bearer test-secret'})
            rows=json.load(urllib.request.urlopen(req,timeout=3))['generations']
            self.assertEqual(len(rows),1);self.assertEqual(rows[0]['completion_tokens'],2);self.assertNotIn('private',rows[0]);self.assertNotIn('prompt',rows[0])
        finally:
            if server is not None:server.shutdown();server.server_close()
            metrics.ledger,metrics.generation_limit,metrics.last,metrics.models,metrics.totals=old
    def test_workspace_boundary(self):
        p=self.root/'allowed';p.mkdir();f=p/'a.txt';f.write_text('a');self.assertEqual(local_path(str(f),[p],True),str(f.resolve()));self.assertRaises(ValueError,local_path,str(self.root),[p])
    def test_no_arbitrary_shell(self):
        r=Runtime.__new__(Runtime);r.settings={'scripts':{'health':{'argv':['a']}}};r.workspace=self.root
        self.assertRaises(ValueError,r.validate,{'operation':'script','params':{'id':'powershell'}})
        self.assertRaises(ValueError,r.validate,{'operation':'script','params':{'id':'health','argv':['bad']}})
        self.assertRaises(ValueError,r.validate,{'operation':'agent','params':{'task':'x','permissions':'full'}})
        self.assertRaises(ValueError,r.validate,{'operation':'image_create','params':{'prompt':'x'}})
        self.assertEqual(r.validate({'operation':'image_create','mode':'quality','params':{'prompt':'x','purpose':'personal_research'}})['operation'],'image_create')
        with self.assertRaises(ValueError):r.validate({'operation':'image_create','mode':'fast','params':{'prompt':'x','purpose':'personal_research'}})

@unittest.skipUnless(os.getenv('RKT_TEST_AGENT_ROOT'),'Set RKT_TEST_AGENT_ROOT to integrated test copy')
class ResidencyTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0,os.environ['RKT_TEST_AGENT_ROOT']);from rkt_agent import residency as r;from rkt_agent.config import load
        self.r=r;self.c=load();self.tmp=tempfile.TemporaryDirectory();root=Path(self.tmp.name);self.p=patch.multiple(r,STATE=root/'policy.json',MARK=root/'mark.json');self.p.start();self.addCleanup(self.p.stop);self.addCleanup(self.tmp.cleanup);self.addCleanup(sys.path.pop,0)
    def setmode(self,p):self.r.atomic(self.r.STATE,{'profile':p})
    def test_profile_keep_alive(self):
        for mode,expected in [('professional',-1),('auto','15m'),('off',0),('fast',0)]:
            self.setmode(mode)
            with patch.object(self.r,'wait_comfy'),patch.object(self.r,'unload_comfy'):self.r.prepare_llm(self.c)
            self.assertEqual(self.c['backend']['keep_alive'],expected)
    def test_no_repeated_free_for_llm(self):
        self.setmode('professional')
        with patch.object(self.r,'wait_comfy'),patch.object(self.r,'unload_comfy') as free:
            self.r.prepare_llm(self.c);self.r.prepare_llm(self.c);self.assertEqual(free.call_count,1)
    def test_media_releases_llm_and_preserves_cache(self):
        self.setmode('fast')
        with patch.object(self.r,'wait_comfy'),patch.object(self.r,'unload_llm') as free:self.assertTrue(self.r.prepare_media(self.c));free.assert_called_once()
        self.assertTrue(self.r.finish_media(self.c));self.setmode('off');self.assertFalse(self.r.finish_media(self.c))
    def test_no_other_model_unload(self):
        with patch.object(self.r,'ollama_models',return_value=[{'name':'other'}]),patch.object(self.r,'llm') as call:
            with self.assertRaises(RuntimeError):self.r.unload_llm(self.c)
            call.assert_not_called()
    def test_ollama_preload_verified(self):
        self.setmode('professional')
        with patch.object(self.r,'prepare_llm'),patch.object(self.r,'llm') as call,patch.object(self.r,'ollama_models',return_value=[{'name':self.c['backend']['model']+':latest'}]):self.r.warm_llm(self.c)
        self.assertEqual(call.call_args.args[2]['keep_alive'],-1)
    def test_switch_unloads_correct_alias(self):
        name=self.c['backend']['model']+':latest'
        with patch.object(self.r,'ollama_models',side_effect=[[{'name':name}],[]]),patch.object(self.r,'llm') as call:self.r.unload_llm(self.c)
        self.assertEqual(call.call_args.args[2]['model'],name);self.assertEqual(call.call_args.args[2]['keep_alive'],0)
    def test_restore_pinned_only_after_mismatch(self):
        rt=Runtime.__new__(Runtime);rt.settings={};rt.r=self.r;rt.profile=lambda:{'profile':'professional','target':'image','warm':True,'restore':True}
        with patch.object(self.r,'current',return_value={'backend':'media'}):self.assertEqual(rt.restore_pinned_if_needed()['params']['profile'],'professional')
        with patch.object(self.r,'current',return_value={'backend':'llm'}):self.assertIsNone(rt.restore_pinned_if_needed())
        rt.settings={'restore_pinned_after_queue':False}
        with patch.object(self.r,'current',return_value={'backend':'media'}):self.assertIsNone(rt.restore_pinned_if_needed())
    def test_patch_idempotent(self):
        root=Path(os.environ['RKT_TEST_AGENT_ROOT']);changes=transform(root)
        for p,s in changes.items():self.assertEqual(p.read_text(encoding='utf-8-sig'),s)

if __name__=='__main__':unittest.main()
