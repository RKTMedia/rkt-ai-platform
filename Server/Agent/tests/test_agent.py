import json, tempfile, threading, unittest, os, shutil, subprocess, sys, queue
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from contextlib import contextmanager
from rkt_agent.config import load,atomic
from rkt_agent.backend import Backend,messages_for,normalize_call
from rkt_agent.engine import Engine,context_messages
from rkt_agent.session import Session
from rkt_agent.tools import Tools
from rkt_agent.media import Media
from rkt_agent.locking import lease, shared_lease
from rkt_agent.register_workflow import register

@contextmanager
def server(frames,kind='ollama'):
    seen=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*a): pass
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers['Content-Length']))); seen.append((self.path,body))
            self.send_response(200); self.send_header('Content-Type','text/event-stream' if kind=='openai' else 'application/x-ndjson'); self.end_headers()
            for f in frames:
                self.wfile.write(((('data: ' if kind=='openai' else '')+(f if isinstance(f,str) else json.dumps(f)))+'\n').encode()); self.wfile.flush()
    example.invalid=ThreadingHTTPServer(('127.0.0.1',0),Handler); t=threading.Thread(target=srv.serve_forever,daemon=True); t.start()
    try: yield f'http://127.0.0.1:{srv.server_port}',seen
    finally: srv.shutdown(); srv.server_close(); t.join()

class FakeBackend:
    def __init__(self,messages): self.m=iter(messages); self.requests=[]
    def chat(self,msgs,tools,context,on_text):
        self.requests.append(msgs); return next(self.m),{'completion_tokens':10}

def assistant(name=None,args=None,text=''):
    return {'role':'assistant','content':text,'tool_calls':[normalize_call(name,args)] if name else []}

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name); self.p=self.root/'project'; self.p.mkdir(); self.kb=self.root/'kb'; self.kb.mkdir(); self.c=load(); self.c['paths']['kb']=str(self.kb); self.c['limits']['steps']=5
        self.patches=[patch('rkt_agent.session.ROOT',self.root),patch('rkt_agent.engine.ROOT',self.root),patch('rkt_agent.media.ROOT',self.root),patch('rkt_agent.register_workflow.ROOT',self.root),patch('rkt_agent.engine.get_json',return_value={})]
        for p in self.patches:p.start()
        self.s=Session('test',self.p,'professional')
    def tearDown(self):
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()
    def tools(self,policy='workspace',approve=lambda *_:False): return Tools(self.c,self.s,policy,approve,lambda _:None)
    def test_write_and_replace(self):
        t=self.tools(); t.run('write_file',{'path':'main.py','content':'x=1\n'}); t.run('replace_text',{'path':'main.py','old':'x=1','new':'x=2'}); self.assertEqual((self.p/'main.py').read_text(),'x=2\n')
    def test_full_permission_runs_without_operator_callback(self):
        from unittest.mock import Mock
        approve=Mock(return_value=False);t=self.tools('full',approve)
        t.run('write_file',{'path':'automatic.txt','content':'full access'})
        approve.assert_not_called();self.assertEqual((self.p/'automatic.txt').read_text(),'full access')
    def test_path_escape(self):
        with self.assertRaises(PermissionError): self.tools().run('write_file',{'path':'../escape','content':'no'})
    def test_secret(self):
        (self.p/'.env').write_text('password');
        with self.assertRaises(PermissionError): self.tools().run('read_file',{'path':'.env'})
    def test_symlink_escape(self):
        outside=self.root/'outside'; outside.mkdir(); (outside/'test').write_text('secret'); 
        try: (self.p/'link').symlink_to(outside,target_is_directory=True)
        except OSError: self.skipTest('Creating symlink requires OS privileges')
        with self.assertRaises(PermissionError): self.tools().run('read_file',{'path':'link/test'})
    @unittest.skipUnless(os.name=='nt','Windows junction')
    def test_junction_escape(self):
        import _winapi
        outside=self.root/'external'
        outside.mkdir()
        (outside/'test').write_text('fixture')
        link=self.p/'junction'
        _winapi.CreateJunction(str(outside),str(link))
        try:
            with self.assertRaises(PermissionError):
                self.tools().run('read_file',{'path':'junction/test'})
        finally:
            link.rmdir()

    def test_kb_readonly(self):
        (self.kb/'doc.md').write_text('test example'); t=self.tools(); self.assertIn('test',t.run('search_kb',{'query':'example'}))
        with self.assertRaises(PermissionError): t.run('write_file',{'path':str(self.kb/'doc.md'),'content':'no'})
    def test_confirm_shell(self):
        with patch.object(Tools,'shell') as shell:
            with self.assertRaises(PermissionError): self.tools().run('run_powershell',{'command':'Get-Date'})
            shell.assert_not_called()
            self.tools('confirm',lambda *_:True).run('run_powershell',{'command':'Get-Date'}); shell.assert_called_once()
    def test_readonly(self):
        with self.assertRaises(PermissionError): self.tools('readonly').run('write_file',{'path':'x','content':'x'})
    def test_modes(self):
        self.assertNotIn('generate_image',[x['function']['name'] for x in self.tools().schemas()]); self.s.data['mode']='quality'; self.assertIn('generate_image',[x['function']['name'] for x in self.tools().schemas()])
    def test_engine_roundtrip(self):
        b=FakeBackend([assistant('write_file',{'path':'x.txt','content':'ok'}),assistant('read_file',{'path':'x.txt'}),assistant('finish',{'summary':'verified'})]); e=Engine(self.c,self.s,'workspace',notify=lambda _:None,backend=b)
        self.assertEqual(e.turn('Create file'),'verified'); self.assertEqual(self.s.data['status'],'done'); self.assertEqual((self.p/'x.txt').read_text(),'ok'); self.assertEqual(b.requests[2][-1]['role'],'tool'); self.assertTrue(self.s.path.exists())
    def test_interrupted_recovery_no_replay(self):
        m=assistant('write_file',{'path':'x','content':'x'}); self.s.data['messages']=[{'role':'user','content':'x'},m]; self.s.data['pending']={'id':m['tool_calls'][0]['id']}; self.s.save(); self.s.recover()
        self.assertIn('Interrupted',self.s.data['messages'][-1]['content']); self.assertFalse((self.p/'x').exists()); self.assertIsNone(self.s.data['pending']); self.s.recover(); self.assertEqual(len(self.s.data['messages']),3)
    def test_file_side_effect_is_reconciled_after_process_crash_without_replay(self):
        child='''
import os,sys
from pathlib import Path
import rkt_agent.session as session_module
import rkt_agent.engine as engine_module
base=Path(sys.argv[1]); project=Path(sys.argv[2])
session_module.ROOT=base; engine_module.ROOT=base
from rkt_agent.config import load
from rkt_agent.engine import Engine
from rkt_agent.session import Session
from rkt_agent.backend import normalize_call
class Backend:
    def chat(self,*args):
        return {'role':'assistant','content':'','tool_calls':[normalize_call('write_file',{'path':'recovery-marker.txt','content':'once'},'crash-call')]},{}
c=load();c['paths']['gpu_lock']=str(base/'gpu.lock');s=Session('crash-window',project,'professional');e=Engine(c,s,'workspace',notify=lambda _:None,backend=Backend())
original=e.tools.run
def crash_after_effect(name,args):
    result=original(name,args)
    if name=='write_file':os._exit(73)
    return result
e.tools.run=crash_after_effect
e.turn('Create recovery-marker.txt with the exact text once')
'''
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]))
        crashed=subprocess.run([sys.executable,'-c',child,str(self.root),str(self.p)],env=env,capture_output=True,timeout=30)
        self.assertEqual(crashed.returncode,73);marker=self.p/'recovery-marker.txt';self.assertEqual(marker.read_text(),'once')
        session=Session('crash-window',self.p,'professional')
        engine=Engine(self.c,session,'workspace',notify=lambda _:None,backend=FakeBackend([assistant('read_file',{'path':'recovery-marker.txt'}),assistant('finish',{'summary':'Verified recovered marker'})]))
        self.assertEqual(engine.turn(),'Verified recovered marker');self.assertEqual(marker.read_text(),'once')
        self.assertEqual(sum(m.get('tool_name')=='write_file' for m in session.data['messages']),1)
        self.assertTrue(session.data['task_state']['reconciled_operations'])
    def test_repeat_guard(self):
        calls=[assistant('write_file',{'path':'x','content':'same'}) for _ in range(3)]+[assistant('finish',{'summary':'done'})]; b=FakeBackend(calls); e=Engine(self.c,self.s,'workspace',notify=lambda _:None,backend=b); e.turn('task'); self.assertTrue(any('Repeated identical' in m.get('content','') for m in self.s.data['messages']))
    def test_budget_resume(self):
        self.c['limits']['steps']=1; b=FakeBackend([assistant('write_file',{'path':'x','content':'ok'}),assistant('finish',{'summary':'done'})]); e=Engine(self.c,self.s,'workspace',notify=lambda _:None,backend=b); self.assertIn('Budget',e.turn('task')); self.assertEqual(self.s.data['status'],'paused'); self.assertEqual(e.turn(),'done')
    def test_compact(self):
        b=FakeBackend([assistant(text='old summary')]); self.s.data['messages']=[{'role':'user','content':'x'}]; e=Engine(self.c,self.s,notify=lambda _:None,backend=b); e.compact(); self.assertEqual(self.s.data['compact_summary'],'old summary'); self.assertEqual(len(self.s.data['messages']),1)
    def test_lock(self):
        path=self.root/'test.lock'
        with lease(path):
            with self.assertRaises(TimeoutError):
                with lease(path,.05): pass
        with lease(path,.05): pass
    def test_shared_lease_validates_bounded_slot_count(self):
        path=self.root/'shared.lock'
        for slots in (0,5,True,1.5):
            with self.subTest(slots=slots),self.assertRaises(ValueError):
                with shared_lease(path,slots=slots,timeout=.1):pass
    def test_shared_lease_enforces_configured_capacity(self):
        path=self.root/'capacity.lock';entered=queue.Queue();release=threading.Event();errors=[]
        def hold(index):
            try:
                with shared_lease(path,slots=2,timeout=2):
                    entered.put(index);release.wait(3)
            except BaseException as exc:errors.append(exc)
        workers=[threading.Thread(target=hold,args=(i,),daemon=True) for i in range(3)]
        for worker in workers:worker.start()
        try:
            first={entered.get(timeout=1),entered.get(timeout=1)}
            self.assertEqual(len(first),2)
            with self.assertRaises(queue.Empty):entered.get(timeout=.15)
        finally:
            release.set()
            for worker in workers:worker.join(3)
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(errors,[])
        self.assertEqual(len(first|{entered.get_nowait()}),3)
    def test_workflow_registry(self):
        graph={'1':{'class_type':'Text','inputs':{'text':''}},'2':{'class_type':'Save','inputs':{'prefix':''}}}; mapping={'prompt':[['1','text']],'prefix':[['2','prefix']]}; register('test',graph,mapping,True)
        self.c['media']['allow_research_models']=False
        with self.assertRaises(PermissionError): Media(self.c).load_workflow('test',{'prompt':'x','prefix':'p'})
        self.c['media']['allow_research_models']=True; g=Media(self.c).load_workflow('test',{'prompt':'x','prefix':'p'}); self.assertEqual(g['1']['inputs']['text'],'x')
        with self.assertRaises(FileExistsError): register('test',graph,mapping)
        with self.assertRaises(ValueError): register('test-edit',graph,mapping)
    def test_workflow_missing_no_fallback(self):
        with self.assertRaises(RuntimeError): Media(self.c).load_workflow('not-configured',{})
    def test_media_result_copy(self):
        comfy=self.root/'comfy'; (comfy/'output').mkdir(parents=True); (comfy/'output'/'out.png').write_bytes(b'fake'); self.c['paths']['comfy_root']=str(comfy); media=Media(self.c); graph={'1':{'class_type':'Save','inputs':{}}}
        with patch.object(media,'api',side_effect=[{'Save':{}},{'prompt_id':'pid'},{'pid':{'outputs':{'1':{'images':[{'type':'output','filename':'out.png'}]}}}}]):
            files=media.execute(graph,self.p/'out'); self.assertEqual(Path(files[0]).read_bytes(),b'fake')
    def test_ollama_stream(self):
        frames=[{'message':{'content':'hello '}},{'message':{'content':'world','tool_calls':[{'function':{'name':'finish','arguments':{'summary':'ok'}}}]}},{'done':True,'eval_count':3,'eval_duration':1000000000}]
        with server(frames) as (url,seen):
            c=self.c['backend'].copy(); c.update(url=url,kind='ollama'); text=[]; m,u=Backend(c).chat([{'role':'user','content':'test'}],[],32768,text.append); self.assertEqual(''.join(text),'hello world'); self.assertEqual(m['tool_calls'][0]['function']['arguments']['summary'],'ok'); self.assertEqual(u['completion_tokens'],3); self.assertEqual(seen[0][1]['options']['num_ctx'],32768)
    def test_openai_stream(self):
        frames=[{'choices':[{'delta':{'tool_calls':[{'index':0,'id':'id','function':{'name':'finish','arguments':'{"sum'}}]}}]},{'choices':[{'delta':{'tool_calls':[{'index':0,'function':{'arguments':'mary":"ok"}'}}]},'finish_reason':'tool_calls'}]},'[DONE]']
        with server(frames,'openai') as (url,seen):
            c=self.c['backend'].copy(); c.update(url=url+'/v1',kind='openai'); m,u=Backend(c).chat([{'role':'user','content':'test'}],[],32768); self.assertEqual(m['tool_calls'][0]['function']['arguments'],{'summary':'ok'}); self.assertEqual(seen[0][0],'/v1/chat/completions')
    def test_incomplete_stream(self):
        with server([{'message':{'content':'partial'}}]) as (url,_):
            c=self.c['backend'].copy(); c['url']=url
            with self.assertRaises(ConnectionError): Backend(c).chat([{'role':'user','content':'test'}],[],32768)
    def test_protocol_tool_result(self):
        a=assistant('finish',{'summary':'ok'}); cid=a['tool_calls'][0]['id']; r={'role':'tool','tool_name':'finish','tool_call_id':cid,'content':'ok'}; self.assertEqual(messages_for([a,r],'openai')[-1]['tool_call_id'],cid); self.assertEqual(messages_for([a,r],'ollama')[-1]['tool_name'],'finish')
    def test_image_encoding(self):
        img=self.p/'test.png'; img.write_bytes(b'fake'); m={'role':'user','content':'look','attachments':[str(img)]}; self.assertTrue(messages_for([m],'ollama')[0]['images']); self.assertEqual(messages_for([m],'openai')[0]['content'][1]['type'],'image_url')
    def test_context_batch(self):
        a=assistant('finish',{'summary':'ok'}); self.s.data['messages']=[{'role':'user','content':'old'*10000},a,{'role':'tool','tool_name':'finish','tool_call_id':a['tool_calls'][0]['id'],'content':'ok'}]; msgs=context_messages(self.s,4096,'system'); self.assertEqual(msgs[-2]['role'],'assistant'); self.assertEqual(msgs[-1]['role'],'tool')
    @unittest.skipUnless(shutil.which('ffmpeg'),'ffmpeg not installed')
    def test_ffmpeg_trim(self):
        from rkt_agent.av import edit
        source=self.p/'source.mp4'; subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','color=blue:s=64x64:r=10','-t','2','-c:v','libx264',str(source)],check=True); result=edit(self.c,self.p,'trim',source,start=0,duration=1); self.assertGreater(Path(result).stat().st_size,0)

if __name__=='__main__': unittest.main()
