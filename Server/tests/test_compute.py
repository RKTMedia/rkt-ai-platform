import json, tempfile, threading, unittest, urllib.request, urllib.error, base64, os, sys, types
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch,Mock
from rkt_control.service import Queue,Server,Runtime
from rkt_control.desktop import Desktop
from rkt_control.tokens import Tokens
from rkt_control import compute,metrics

class FakeRuntime:
    def __init__(self,root):self.workspace=root/'work';self.workspace.mkdir();self.settings={'queue_limit':10}
    def roots(self):return [self.workspace]
    def validate(self,req):return req
class ComputeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.q=Queue(self.root/'jobs',FakeRuntime(self.root));self.q.desktop=Desktop(self.root/'chats',self.q);self.tokens=Tokens(self.root/'devices.json');self.a=self.tokens.issue('Laptop');self.b=self.tokens.issue('Other');self.s=Server(('127.0.0.1',0),self.q,'automation',devices=self.tokens);threading.Thread(target=self.s.serve_forever,daemon=True).start();self.url=f'http://127.0.0.1:{self.s.server_port}'
    def tearDown(self):self.s.shutdown();self.s.server_close();self.tmp.cleanup()
    def req(self,path,body=None,tok=None):return urllib.request.urlopen(urllib.request.Request(self.url+'/desktop/v1/'+path,data=None if body is None else json.dumps(body).encode(),headers={'Authorization':'Bearer '+(tok or self.a),'Content-Type':'application/json'}),timeout=3)
    def test_inference_auth_and_stream(self):
        def fake(rt,data,emit):emit({'type':'text','text':'ok'});emit({'type':'result','message':{'role':'assistant','content':'ok','tool_calls':[]},'usage':{},'context':32768})
        with patch('rkt_control.compute.infer',side_effect=fake):
            data={'messages':[{'role':'user','content':'test'}],'context':32768};r=self.req('inference',data);events=[json.loads(line) for line in r];self.assertEqual(events[-1]['message']['content'],'ok');self.assertEqual(self.q.desktop.list(),[])
            with self.assertRaises(urllib.error.HTTPError) as e:self.req('inference',data,'automation')
            self.assertEqual(e.exception.code,401)
    def test_inference_stream_preserves_retryable_model_status(self):
        data={'messages':[{'role':'user','content':'test'}],'context':32768}
        agent=types.ModuleType('rkt_agent');agent.__path__=[]
        core=types.ModuleType('rkt_agent.turn_core');core.inference_http_status=lambda exc:exc.code;core.inference_retryable=lambda exc:exc.code>=500
        with patch.dict(sys.modules,{'rkt_agent':agent,'rkt_agent.turn_core':core}):
            for code,retryable in ((503,True),(401,False)):
                with self.subTest(code=code),patch('rkt_control.compute.infer',side_effect=
                        urllib.error.HTTPError('http://localhost',code,'test status',None,None)):
                    with self.req('inference',data) as response:
                        frames=[json.loads(line) for line in response]
                    self.assertEqual(frames[-1]['type'],'error')
                    self.assertEqual(frames[-1]['status'],code)
                    self.assertIs(frames[-1]['retryable'],retryable)

    def test_infer_records_backend_metrics_and_gpu_queue_wait(self):
        class FakeRuntime:
            def __init__(self):
                self.config={'backend':{'kind':'openai','model':'telemetry-test'},'profiles':{'professional':{'context':8192}},'limits':{'gpu_wait':1}}
                self.ac=Mock();self.ac.gpu_lock.return_value='gpu-lock';self.r=Mock();self.lease=lambda *args,**kwargs:nullcontext()
            def cfg(self):return self.config
        backend=types.ModuleType('rkt_agent.backend')
        class FakeBackend:
            def __init__(self,config):self.config=config
            def chat(self,messages,tools,context,on_text):
                on_text('ok')
                return {'role':'assistant','content':'ok','tool_calls':[]},{'prompt_tokens':12,'completion_tokens':2,'reasoning_tokens':1,'cached_prompt_tokens':4,'generation_seconds':1.0,'prompt_seconds':0.2,'load_seconds':0.3,'first_token_seconds':0.15,'wall_seconds':1.2,'tokens_per_second':2.0}
        backend.Backend=FakeBackend;agent=types.ModuleType('rkt_agent');agent.__path__=[];events=[]
        locking=types.ModuleType('rkt_agent.locking');locking.shared_lease=lambda *args,**kwargs:nullcontext()
        def emit(event):events.append(event)
        emit.stopped=lambda:False
        with patch.dict(sys.modules,{'rkt_agent':agent,'rkt_agent.backend':backend,'rkt_agent.locking':locking}),patch.object(metrics,'record') as record,patch('rkt_control.compute.time.monotonic',side_effect=[10.0,12.5,12.5,13.25]):
            compute.infer(FakeRuntime(),{'model':'telemetry-test','messages':[{'role':'user','content':'hello'}],'context':4096},emit)
        usage=record.call_args.args[0]
        self.assertEqual(usage['model'],'telemetry-test');self.assertEqual(usage['completion_tokens'],2);self.assertEqual(usage['queue_seconds'],2.5)
        self.assertEqual(usage['prepare_seconds'],.75);self.assertRegex(usage['correlation'],r'^[0-9a-f]{32}$')
        self.assertEqual((usage['prompt_seconds'],usage['load_seconds'],usage['first_token_seconds'],usage['reasoning_tokens'],usage['cached_prompt_tokens']),(0.2,0.3,0.15,1,4))
        self.assertEqual(usage['active_sessions'],1);self.assertIsInstance(usage['resource_start'],dict);self.assertIsInstance(usage['resource_end'],dict)
        self.assertEqual(events[-1]['type'],'result');self.assertEqual(events[-1]['usage']['tokens_per_second'],2.0)
    def test_inference_failure_is_recorded_and_active_session_closes(self):
        class FakeRuntime:
            def __init__(self):self.config={'backend':{'kind':'openai','model':'telemetry-test'},'profiles':{'professional':{'context':8192}},'limits':{'gpu_wait':1}};self.ac=Mock();self.r=Mock();self.lease=lambda *args,**kwargs:nullcontext()
            def cfg(self):return self.config
        backend=types.ModuleType('rkt_agent.backend')
        class FailedBackend:
            def __init__(self,config):pass
            def chat(self,*args):raise TimeoutError('backend fixture failure')
        backend.Backend=FailedBackend;agent=types.ModuleType('rkt_agent');agent.__path__=[];emit=Mock();emit.stopped=lambda:False
        locking=types.ModuleType('rkt_agent.locking');locking.shared_lease=lambda *args,**kwargs:nullcontext()
        before=metrics.snapshot()['active_sessions']
        with patch.dict(sys.modules,{'rkt_agent':agent,'rkt_agent.backend':backend,'rkt_agent.locking':locking}),patch.object(metrics,'record') as record:
            with self.assertRaises(TimeoutError):compute.infer(FakeRuntime(),{'messages':[{'role':'user','content':'hello'}],'context':4096},emit)
        self.assertEqual(record.call_args.args[0]['outcome'],'error');self.assertEqual(record.call_args.args[0]['error_type'],'TimeoutError')
        self.assertEqual(metrics.snapshot()['active_sessions'],before)
    def test_server_paths_never_allowed_in_inference(self):
        with self.assertRaises(urllib.error.HTTPError) as e:self.req('inference',{'messages':[{'role':'user','content':'x','attachments':['C:/secret.txt']} ]})
        self.assertEqual(e.exception.code,400)
    def test_media_owner_and_artifact(self):
        up=json.load(self.req('media/upload',{'name':'ref.png','data':base64.b64encode(b'abc').decode()}));j=json.load(self.req('media/jobs',{'operation':'image_edit','mode':'quality','params':{'prompt':'edit','reference':up['id'],'purpose':'personal_research'}}));self.assertEqual(j['state'],'queued');ident=j['id'];root=self.q.rt.workspace/ident;root.mkdir();out=root/'result.png';out.write_bytes(b'actual image');self.q.items[ident].update(state='done',result={'files':[str(out),str(self.root/'devices.json')]});r=json.load(self.req('media/jobs/'+ident));self.assertEqual(len(r['files']),1);self.assertEqual(self.req('media/jobs/'+ident+'/files/0').read(),b'actual image')
        with self.assertRaises(urllib.error.HTTPError) as e:self.req('media/jobs/'+ident,tok=self.b)
        self.assertEqual(e.exception.code,404)
        with self.assertRaises(urllib.error.HTTPError):self.req('media/jobs',{'operation':'image_edit','mode':'quality','params':{'prompt':'edit','reference':up['id']}},self.b)
    def test_media_no_arbitrary_scripts(self):
        with self.assertRaises(urllib.error.HTTPError):self.req('media/jobs',{'operation':'script','mode':'quality','params':{'id':'something'}})
    @unittest.skipUnless(os.getenv('RKT_TEST_AGENT_ROOT'),'installed agent test required')
    def test_inference_calls_real_backend_adapter_under_lock(self):
        root=Path(os.environ['RKT_TEST_AGENT_ROOT']);sys.path.insert(0,str(root));self.addCleanup(sys.path.pop,0)
        from rkt_agent.config import load
        from rkt_agent.locking import lease
        from rkt_agent import config,residency
        rt=Mock();c=load();c['paths']['gpu_lock']=str(self.root/'gpu.lock');rt.cfg.return_value=c;rt.lease=lease;rt.ac=config;rt.r=Mock();events=[]
        with patch('rkt_agent.backend.Backend.chat',return_value=({'role':'assistant','content':'verified','tool_calls':[]},{'completion_tokens':1})) as chat:
            compute.infer(rt,{'messages':[{'role':'user','content':'hello'}],'context':32768},events.append)
            self.assertEqual(chat.call_args.args[2],c['profiles']['professional']['context'] if c['backend']['kind']=='ollama' else 32768);rt.r.prepare_llm.assert_called_once();self.assertEqual(events[-1]['message']['content'],'verified')
class MetricsTests(unittest.TestCase):
    def test_resource_samples_are_redacted_numeric_and_durable(self):
        old=(metrics.ledger,metrics.generation_limit,metrics.last,metrics.models,metrics.totals,
             metrics.active_sessions,metrics.max_active_sessions,metrics.resources)
        try:
            with tempfile.TemporaryDirectory() as d:
                metrics.last={};metrics.models={};metrics.totals={'requests':0,'completion_tokens':0};metrics.resources={}
                metrics.configure(Path(d)/'generations.sqlite3')
                metrics.set_resources({'sampled_at':123.0,'cpu':{'percent':37.5},
                    'ram':{'used_mib':8192,'total_mib':16384},
                    'gpu':[{'utilization':'42','used_mib':'4000','total_mib':'10000','temperature':'51','power_w':'80'}],
                    'llm':{'kv_cache_bytes':1048576,'kv_used_tokens':512,'kv_reused_tokens_total':99},
                    'secret':'must not persist'})
                start=metrics.resource_snapshot();self.assertEqual(start['cpu_percent'],37.5)
                self.assertEqual(start['gpu'][0]['utilization_percent'],42.0);self.assertNotIn('secret',start)
                metrics.record({'model':'resource-test','active_sessions':2,'resource_start':start,
                                'resource_end':metrics.resource_snapshot(),'prompt':'must not persist'})
                row=metrics.history()[0]
                self.assertEqual(row['active_sessions'],2);self.assertEqual(row['resource_start']['ram_used_mib'],8192)
                self.assertEqual(row['resource_end']['kv_reused_tokens_total'],99);self.assertNotIn('prompt',row)
        finally:
            (metrics.ledger,metrics.generation_limit,metrics.last,metrics.models,metrics.totals,
             metrics.active_sessions,metrics.max_active_sessions,metrics.resources)=old

    def test_generation_history_is_bounded_and_sanitized(self):
        old=(metrics.ledger,metrics.generation_limit,metrics.last,metrics.models,metrics.totals,metrics.active_sessions,metrics.max_active_sessions,metrics.resources)
        try:
            with tempfile.TemporaryDirectory() as d:
                metrics.last={};metrics.models={};metrics.totals={'requests':0,'completion_tokens':0}
                metrics.configure(Path(d)/'generations.sqlite3',limit=2)
                metrics.record({'model':'telemetry-test','prompt':'must not persist','completion_tokens':20,'wall_seconds':2})
                metrics.record({'model':'telemetry-test','prompt_tokens':50,'prompt_seconds':0.5,'completion_tokens':10,'wall_seconds':1,'tokens_per_second':20,'reasoning_tokens':3,'cached_prompt_tokens':5})
                metrics.record({'model':'telemetry-test','prompt_tokens':float('inf'),'completion_tokens':-1,'wall_seconds':0.5,'tokens_per_second':float('nan')})
                rows=metrics.history(10000);snapshot=metrics.snapshot()
                self.assertEqual(len(rows),2);self.assertNotIn('prompt',rows[-1]);self.assertNotIn('prompt_tokens',rows[-1]);self.assertNotIn('completion_tokens',rows[-1]);self.assertNotIn('tokens_per_second',rows[-1])
                self.assertEqual(rows[0]['prompt_tokens_per_second'],100.0);self.assertEqual(rows[0]['tokens_per_second'],20);self.assertEqual(rows[0]['reasoning_tokens'],3);self.assertEqual(rows[0]['cached_prompt_tokens'],5);self.assertAlmostEqual(snapshot['models']['telemetry-test']['avg_tokens_per_second'],15)
                self.assertEqual(snapshot['since_start'],{'requests':3,'completion_tokens':30})
                metrics.begin();self.assertEqual(metrics.snapshot()['active_sessions'],1);metrics.end();self.assertEqual(metrics.snapshot()['active_sessions'],0)
        finally:
            metrics.ledger,metrics.generation_limit,metrics.last,metrics.models,metrics.totals,metrics.active_sessions,metrics.max_active_sessions,metrics.resources=old

if __name__=='__main__':unittest.main()

