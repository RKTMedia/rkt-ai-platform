import json, tempfile, time, threading, unittest, urllib.request, urllib.error, subprocess, sys, os, base64
from pathlib import Path
from unittest.mock import patch,Mock
from contextlib import nullcontext
from rkt_control.service import Queue,Server,Runtime
from rkt_control.desktop import Desktop
from rkt_control.tokens import Tokens
from rkt_control import operations as ops,compute
from rkt_agent import residency as r
from rkt_agent.locking import fair_lease,lease,shared_lease
from rkt_agent.config import load

class Fake:
    def __init__(self,root):self.workspace=root/'work';self.workspace.mkdir();self.settings={'queue_limit':20,'domain':'RKT'}
    def validate(self,req):return req|{'mode':req.get('mode','quality'),'params':req.get('params',{})}
    def cfg(self):return load()

class Completion(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.rt=Fake(self.root);self.q=Queue(self.root/'jobs',self.rt);self.q.desktop=Desktop(self.root/'chats',self.q);self.tokens=Tokens(self.root/'devices.json');self.a=self.tokens.issue('one');self.b=self.tokens.issue('two');self.srv=Server(('127.0.0.1',0),self.q,'admin',devices=self.tokens);self.srv.inference_token='only-inference';threading.Thread(target=self.srv.serve_forever,daemon=True).start();self.base=f'http://127.0.0.1:{self.srv.server_port}'
    def tearDown(self):self.q.close();self.srv.shutdown();self.srv.server_close();self.tmp.cleanup()
    def req(self,path,body=None,key=None,token=None):
        h={'Authorization':'Bearer '+(token or self.a),'Content-Type':'application/json'}
        if key:h['Idempotency-Key']=key
        return urllib.request.urlopen(urllib.request.Request(self.base+path,data=None if body is None else json.dumps(body).encode(),headers=h),timeout=5)
    def call(self,*a,**kw):
        with self.req(*a,**kw) as response:return json.load(response)
    def test_residency_state_updates_are_serialized_between_processes(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);mark=root/'residency-backend.json';state=root/'residency.json'
            code=('import sys;from pathlib import Path;from rkt_agent import residency as r;'
                  'r.MARK=Path(sys.argv[1]);r.STATE=Path(sys.argv[2]);'
                  'r.mark("llm",sys.argv[3]);'
                  'r.register_model({"backend":{"kind":"ollama","url":"http://127.0.0.1:11434","model":sys.argv[3]}})')
            env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]/'Agent'))
            children=[subprocess.Popen([sys.executable,'-c',code,str(mark),str(state),f'model-{i}'],env=env)
                      for i in range(12)]
            self.assertTrue(all(child.wait(timeout=15)==0 for child in children))
            self.assertEqual(json.loads(mark.read_text(encoding='utf-8'))['backend'],'llm')
            data=json.loads((root/'managed-models.json').read_text(encoding='utf-8'))
            self.assertEqual(set(data['ollama|http://127.0.0.1:11434']),{f'model-{i}' for i in range(12)})
            self.assertFalse(list(root.glob('.rkt-*')))
    def test_media_references_preserve_idempotency_key(self):
        ref=self.call('/desktop/v1/media/upload',{'name':'reference.png','data':base64.b64encode(b'test').decode()})['id'];body={'operation':'image_edit','mode':'quality','params':{'prompt':'edit','reference':ref}}
        a=self.call('/desktop/v1/media/jobs',body,'one');b=self.call('/desktop/v1/media/jobs',body,'one');c=self.call('/desktop/v1/media/jobs',body,'two');self.assertEqual(a['id'],b['id']);self.assertNotEqual(a['id'],c['id']);self.assertEqual(len(self.q.items),2)
    def test_create_and_turn_replay_after_restart(self):
        path='/desktop/v1/chats';body={'title':'x'};a=self.call(path,body,'create');b=self.call(path,body,'create');self.assertEqual(a['id'],b['id']);self.assertNotEqual(self.call(path,body,'create',self.b)['id'],a['id']);self.q.desktop=Desktop(self.root/'chats',self.q);self.assertEqual(self.call(path,body,'create')['id'],a['id']);route=path+'/'+a['id']+'/turn';x=self.call(route,{'task':'x'},'turn');y=self.call(route,{'task':'x'},'turn');self.assertEqual(x['id'],y['id']);self.assertEqual(len(self.q.items),1)
        with self.assertRaises(urllib.error.HTTPError):self.call(path,{'title':'different'},'create')
    def test_event_stream_real_http_and_owner(self):
        c=self.call('/desktop/v1/chats',{'title':'x'});cid=c['id'];self.q.desktop.append(cid,'text','job',text='hello');path='/desktop/v1/chats/'+cid+'/events?after=0&stream=1'
        with self.req(path) as response:
            self.assertEqual(response.headers.get_content_type(),'application/x-ndjson');frame=json.loads(response.readline());self.assertEqual(frame['snapshot']['events'][0]['text'],'hello');cursor=frame['snapshot']['cursor']
        with self.req('/desktop/v1/chats/'+cid+'/events?after='+str(cursor)+'&stream=1') as response:self.assertEqual(json.loads(response.readline())['snapshot']['events'],[])
        with self.assertRaises(urllib.error.HTTPError):self.req(path,token=self.b)
    def test_compact_events_http_history_and_owner(self):
        cid=self.call('/desktop/v1/chats',{'title':'fixture'})['id']
        route='/desktop/v1/chats/'+cid
        self.assertTrue(self.call('/desktop/v1/capabilities')['compact_events'])
        for index in range(3):
            self.q.save(dict(id=str(index),operation='desktop_chat',state='done',created=index,
                             params={'chat':cid},result={'session_status':'done'}))
        self.q.desktop.append(cid,'text','2',text='row')
        self.assertEqual(len(self.call(route)['turns']),3)
        self.assertEqual([x['id'] for x in self.call(route+'?turn_offset=1')['turns']],['1','0'])
        with self.assertRaises(urllib.error.HTTPError) as denied:self.req(route+'?turn_offset=0',token=self.b)
        self.assertEqual(denied.exception.code,400)
        self.assertEqual(set(json.load(denied.exception)),{'error'})
        page=self.call(route+'/events?wait=0&compact=1')
        self.assertEqual([x['id'] for x in page['turns']],['2'])
        self.assertEqual(page['from_cursor'],0)
        with self.req(route+'/events?stream=1&compact=1') as one,self.req(route+'/events?stream=1&compact=1') as two:
            for stream in (one,two):
                self.assertEqual(json.loads(stream.readline())['snapshot'],page)
        (self.q.desktop.root/(cid+'.jsonl')).unlink()
        with self.req(route+'/events?stream=1&compact=1&after='+str(page['cursor'])) as stream:
            self.assertEqual(json.loads(stream.readline())['type'],'error')
        with self.assertRaises(urllib.error.HTTPError):
            self.req(route+'/events?wait=0&compact=1&after='+str(page['cursor']))

    def test_gateway_separate_token_and_wire_formats(self):
        path='/v1/openai/chat/completions';model=self.rt.cfg()['backend']['model'];body={'model':model,'messages':[{'role':'user','content':'hello'}]}
        def fake(rt,data,emit):
            emit({'type':'text','text':'answer'});emit({'type':'result','message':{'content':'answer','tool_calls':[]},'usage':{'prompt_tokens':5,'completion_tokens':2}})
        with patch.object(compute,'infer',side_effect=fake):
            self.assertEqual(self.call('/v1/openai/models',token='REDACTED')['data'][0]['id'],model)
            result=self.call(path,body,token='REDACTED');self.assertEqual(result['choices'][0]['message']['content'],'answer');self.assertEqual(result['usage']['total_tokens'],7)
            with self.req(path,body|{'stream':True},token='REDACTED') as response:
                self.assertIn(b'data: [DONE]',response.read())
            self.assertEqual(self.q.direct,0)
        for path,token in [('/v1/status','only-inference'),('/v1/openai/models','admin'),('/desktop/v1/status','only-inference')]:
            with self.assertRaises(urllib.error.HTTPError):self.req(path,token=token)
    def test_model_pin_nonconfigured_and_runtime_report(self):
        c=load();c['media_enabled']=False;rt=Mock();rt.cfg.return_value=c;rt.lease=lambda *_:nullcontext();rt.ac.gpu_lock.return_value=self.root/'gpu.lock';state={'profile':'auto','pins':[]};active=[]
        rt.profile.side_effect=lambda:dict(state);rt.save_profile.side_effect=lambda x:state.update(x);rt.r.same.side_effect=r.same;rt.r.llm.return_value={'models':[{'name':c['backend']['model']},{'name':'other'}]};rt.r.ollama_models.side_effect=lambda _c:list(active);rt.r.warm_llm.side_effect=lambda cfg,name:active.append({'name':name,'size_vram':10})
        result=ops.model_action(rt,{'model':'other','action':'load'},lambda _:None);self.assertTrue(result['confirmed']);self.assertTrue(result['model']['pinned']);self.assertEqual(state['pins'],['other']);self.assertEqual(c['backend']['model'],load()['backend']['model']);self.assertEqual(state['profile'],'auto')
    def test_pins_handoff_releases_only_managed(self):
        c=load();c['media_enabled']=False;name=c['backend']['model'];state=self.root/'residency.json';r.atomic(state,{'profile':'professional','pins':['other']})
        with patch.object(r,'STATE',state),patch.object(r,'ollama_models',side_effect=[[{'name':name},{'name':'other'}],[]]),patch.object(r,'llm') as call:r.unload_llm(c);self.assertEqual([x.args[2]['model'] for x in call.call_args_list],[name,'other'])
        with patch.object(r,'STATE',state),patch.object(r,'ollama_models',return_value=[{'name':'foreign'}]),patch.object(r,'llm') as call:
            with self.assertRaises(RuntimeError):r.unload_llm(c)
            call.assert_not_called()
    def test_fifo_interprocess_and_stale_ticket(self):
        path=self.root/'gpu.lock';order=self.root/'order';waiters=path.with_name(path.name+'.waiters');waiters.mkdir();(waiters/'000000000000000000000001-stale.ticket').write_text('0')
        code='from rkt_agent.locking import fair_lease;from pathlib import Path;import sys,time\nwith fair_lease(Path(sys.argv[1]),8):\n with open(sys.argv[2],"a") as f:f.write(sys.argv[3]+"\\n")\n time.sleep(.15)'
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]/'Agent'));children=[]
        try:
            with fair_lease(path,8):
                for i in range(3):
                    children.append(subprocess.Popen([sys.executable,'-c',code,str(path),str(order),str(i)],env=env));deadline=time.monotonic()+3
                    while len(list(waiters.glob('*.ticket')))<i+2 and time.monotonic()<deadline:time.sleep(.02)
                    self.assertGreaterEqual(len(list(waiters.glob('*.ticket'))),i+2)
                self.assertFalse(order.exists())
            for child in children:self.assertEqual(child.wait(timeout=10),0)
            self.assertEqual(order.read_text().splitlines(),['0','1','2'])
        finally:
            for child in children:
                if child.poll() is None:child.kill();child.wait()
    def test_shared_slots_are_bounded_and_exclude_exclusive_lease(self):
        path=self.root/'shared-gpu.lock';waiters=path.with_name(path.name+'.waiters');env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]/'Agent'))
        code='from rkt_agent.locking import shared_lease;from pathlib import Path;import sys,time\nwith shared_lease(Path(sys.argv[1]),2,3):\n Path(sys.argv[2]).write_text("entered")\n deadline=time.monotonic()+15\n while not Path(sys.argv[3]).exists() and time.monotonic()<deadline:time.sleep(.02)'
        blocked='from rkt_agent.locking import shared_lease;from pathlib import Path;import sys\ntry:\n with shared_lease(Path(sys.argv[1]),2,.25):pass\nexcept TimeoutError:Path(sys.argv[2]).write_text("timeout")'
        exclusive='from rkt_agent.locking import lease;from pathlib import Path;import sys\ntry:\n with lease(Path(sys.argv[1]),.25):pass\nexcept TimeoutError:Path(sys.argv[2]).write_text("timeout")'
        child=None
        with shared_lease(path,2,3):
            marker=self.root/'shared-entered'
            release=self.root/'shared-release'
            child=subprocess.Popen([sys.executable,'-c',code,str(path),str(marker),str(release)],env=env)
            self.addCleanup(lambda:child.kill() if child and child.poll() is None else None)
            deadline=time.monotonic()+5
            while not marker.exists() and child.poll() is None and time.monotonic()<deadline:time.sleep(.02)
            self.assertTrue(marker.exists(),'second configured inference slot was not admitted')
            for name,script in (('shared-timeout',blocked),('exclusive-timeout',exclusive)):
                result=self.root/name;proc=subprocess.run([sys.executable,'-c',script,str(path),str(result)],env=env,timeout=5)
                self.assertEqual(proc.returncode,0);self.assertEqual(result.read_text(),'timeout')
            release.touch()
            self.assertEqual(child.wait(timeout=5),0);child=None
            self.assertFalse(list(waiters.glob('*.ticket')))
        with lease(path,.5):pass
    def test_shared_crash_releases_slots_and_keeps_fifo_fairness(self):
        path=self.root/'crash-gpu.lock';order=self.root/'lock-order';waiters=path.with_name(path.name+'.waiters');env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]/'Agent'))
        holder_code='from rkt_agent.locking import shared_lease;from pathlib import Path;import sys,time\nwith shared_lease(Path(sys.argv[1]),1,8):Path(sys.argv[2]).write_text("ready");time.sleep(30)'
        exclusive_code='from rkt_agent.locking import fair_lease;from pathlib import Path;import sys,time\nwith fair_lease(Path(sys.argv[1]),8):\n open(sys.argv[2],"a").write("exclusive\\n");time.sleep(.15)'
        shared_code='from rkt_agent.locking import shared_lease;from pathlib import Path;import sys\nwith shared_lease(Path(sys.argv[1]),1,8):open(sys.argv[2],"a").write("shared\\n")'
        holder=exclusive=shared=None
        try:
            ready=self.root/'holder-ready';holder=subprocess.Popen([sys.executable,'-c',holder_code,str(path),str(ready)],env=env);deadline=time.monotonic()+5
            while not ready.exists() and holder.poll() is None and time.monotonic()<deadline:time.sleep(.02)
            self.assertTrue(ready.exists(),'holder did not acquire slots')
            exclusive=subprocess.Popen([sys.executable,'-c',exclusive_code,str(path),str(order)],env=env);deadline=time.monotonic()+5
            while len(list(waiters.glob('*.ticket')))<1 and exclusive.poll() is None and time.monotonic()<deadline:time.sleep(.02)
            self.assertGreaterEqual(len(list(waiters.glob('*.ticket'))),1)
            shared=subprocess.Popen([sys.executable,'-c',shared_code,str(path),str(order)],env=env);deadline=time.monotonic()+5
            while len(list(waiters.glob('*.ticket')))<2 and shared.poll() is None and time.monotonic()<deadline:time.sleep(.02)
            self.assertGreaterEqual(len(list(waiters.glob('*.ticket'))),2)
            holder.kill();self.assertNotEqual(holder.wait(timeout=5),0);holder=None
            self.assertEqual(exclusive.wait(timeout=10),0);exclusive=None;self.assertEqual(shared.wait(timeout=10),0);shared=None
            self.assertEqual(order.read_text().splitlines(),['exclusive','shared'])
            self.assertFalse(list(waiters.glob('*.ticket')))
        finally:
            for child in (holder,exclusive,shared):
                if child is not None and child.poll() is None:child.kill();child.wait()
    def test_cpu_lane_and_close(self):
        rt=Runtime.__new__(Runtime);rt.settings={};c=load();c['media']['tts_device']='cpu';rt.cfg=lambda:c
        self.assertEqual(ops.lane(rt.validate({'operation':'speech','mode':'quality','params':{'text':'hello'}})),'cpu');c['media']['tts_device']='cuda';self.assertEqual(ops.lane(rt.validate({'operation':'speech','mode':'quality','params':{'text':'hello'}})),'gpu');t=threading.Thread(target=self.q.run,args=('cpu',),daemon=True);t.start();self.q.close();t.join(2);self.assertFalse(t.is_alive())

if __name__=='__main__':unittest.main()
