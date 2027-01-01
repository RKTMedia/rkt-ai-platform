import base64,hashlib,importlib.util,json,sys,tempfile,threading,unittest,urllib.request,urllib.error,uuid
from pathlib import Path
from types import SimpleNamespace
from rkt_control.service import Runtime,Queue,Server
from rkt_control.desktop import Desktop
from rkt_control.tokens import Tokens
from rkt_control import compute
from unittest.mock import Mock,patch

class UploadGatewayTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        rt=Mock();rt.workspace=self.root/'work';rt.workspace.mkdir();rt.settings={'queue_limit':10,'media_enabled':True};rt.validate.side_effect=lambda r:r;rt.cfg.return_value={'backend':{'model':'test'}}
        self.q=Queue(self.root/'jobs',rt);self.q.desktop=Desktop(self.root/'chats',self.q);self.tokens=Tokens(self.root/'devices.json');self.a=self.tokens.issue('one');self.b=self.tokens.issue('two')
        self.s=Server(('127.0.0.1',0),self.q,'admin',devices=self.tokens);threading.Thread(target=self.s.serve_forever,daemon=True).start()
    def tearDown(self):self.s.shutdown();self.s.server_close();self.q.close();self.tmp.cleanup()
    def call(self,path,data=None,token=None,server=None):
        url=f'http://127.0.0.1:{(server or self.s).server_port}'+path
        req=urllib.request.Request(url,data=None if data is None else json.dumps(data).encode(),headers={'Authorization':'Bearer '+(token or self.a),'Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=10) as r:return json.load(r)
    def test_large_media_resume_commit_and_owner(self):
        route='/desktop/v1/media/upload/';data=b'x'*(11*1024*1024+15);ident=uuid.uuid4().hex;spec={'id':ident,'name':'video.mp4','size':len(data),'sha256':hashlib.sha256(data).hexdigest()};self.assertEqual(self.call(route+'begin',spec)['offset'],0)
        chunk={'id':ident,'offset':0,'data':base64.b64encode(data[:2*1024*1024]).decode()};self.call(route+'chunk',chunk);self.assertEqual(self.call(route+'chunk',chunk)['offset'],2*1024*1024)
        with self.assertRaises(urllib.error.HTTPError):self.call(route+'finish',{'id':ident},self.b)
        with self.assertRaises(urllib.error.HTTPError):self.call('/desktop/v1/media/jobs',{'operation':'video_trim','mode':'fast','params':{'source':ident}})
        offset=self.call(route+'begin',spec)['offset']
        while offset<len(data):offset=self.call(route+'chunk',{'id':ident,'offset':offset,'data':base64.b64encode(data[offset:offset+2*1024*1024]).decode()})['offset']
        self.assertEqual(self.call(route+'finish',{'id':ident})['id'],ident);self.assertTrue(self.call(route+'begin',spec)['complete']);self.assertEqual(self.call(route+'finish',{'id':ident})['id'],ident)
        result=self.call('/desktop/v1/media/jobs',{'operation':'video_trim','mode':'fast','params':{'source':ident}});self.assertEqual(result['state'],'queued');self.assertEqual(Path(self.q.get(result['id'])['params']['source']).read_bytes(),data)
    def test_wrong_hash_and_cancel(self):
        path='/desktop/v1/media/upload/';ident=uuid.uuid4().hex;self.call(path+'begin',{'id':ident,'name':'a.wav','size':3,'sha256':'0'*64});self.call(path+'chunk',{'id':ident,'offset':0,'data':'YWJj'});
        with self.assertRaises(urllib.error.HTTPError):self.call(path+'finish',{'id':ident})
        self.assertTrue(self.call(path+'cancel',{'id':ident})['cancelled'])
    def test_gateway_only_scope(self):
        g=Server(('127.0.0.1',0),self.q,'');g.gateway_only=True;g.inference_token='inference';threading.Thread(target=g.serve_forever,daemon=True).start()
        try:
            self.assertEqual(self.call('/v1/openai/models',token='REDACTED',server=g)['data'][0]['id'],'test')
            with self.assertRaises(urllib.error.HTTPError):self.call('/v1/status',token='REDACTED',server=g)
            with self.assertRaises(urllib.error.HTTPError):self.call('/v1/openai/models',token='REDACTED')
        finally:g.shutdown();g.server_close()
    def test_registered_factory_resource_lane(self):
        rt=Runtime.__new__(Runtime);rt.settings={'scripts':{'factory':{'resource':'cpu'}},'media_enabled':False};self.assertEqual(rt.validate({'operation':'script','params':{'id':'factory'}})['resource_lane'],'cpu');rt.settings['scripts']['factory']['resource']='gpu_media'
        with self.assertRaises(ValueError):rt.validate({'operation':'script','params':{'id':'factory'}})

    def test_scoped_skill_memory_persists_across_sessions(self):
        core_path=Path(__file__).resolve().parents[1]/'integration'/'turn_core.py'
        spec=importlib.util.spec_from_file_location('server_shared_turn_core',core_path)
        core=importlib.util.module_from_spec(spec);spec.loader.exec_module(core)
        agent_root=str(Path(__file__).resolve().parents[1]/'Agent');sys.path.insert(0,agent_root)
        try:
            from rkt_agent import session as session_module
        finally:sys.path.remove(agent_root)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);runtime=root/'runtime';project=root/'project';other_project=root/'other-project'
            project.mkdir();other_project.mkdir()
            with patch.object(session_module,'ROOT',runtime):
                def open_session(name,project_path,scope,space):
                    s=session_module.Session(name=name,project=str(project_path),mode='professional')
                    s.data.update(memory_scope=scope,space=space)
                    return s
                source=open_session('source',project,'owner-one','space-one')
                task={'id':'completed-backup-task','goal':'Review backup retention; command: Invoke-Command -ScriptBlock {Get-Service} password=secret-value',
                      'evidence':[core.evidence_of('read_file',{'path':'retention.yml'},'rotation=30','evidence-1')],
                      'criteria':{'verified':{'criterion':'run Invoke-Command with password=secret-value','kind':'text_observed','status':'satisfied','evidence':'evidence-1'}}}
                source.data['goal']=task['goal']
                memory=core.remember_task(SimpleNamespace(s=source),task,'done','Completed and verified.')
                source.save()
                procedure=memory['procedure'];serialized=json.dumps(procedure,ensure_ascii=False)
                self.assertNotIn('Invoke-Command',serialized);self.assertNotIn('secret-value',serialized)

                same_scope=open_session('same-scope',project,'owner-one','space-one')
                skills=json.loads(core.run_core_tool(SimpleNamespace(s=same_scope),'search_skills',{'query':'backup retention'},[],{}))
                self.assertEqual([skill['id'] for skill in skills],['completed-backup-task'])
                self.assertIsInstance(skills[0]['age_days'],int)

                isolated=[open_session('other-owner',project,'owner-two','space-one'),
                          open_session('other-space',project,'owner-one','space-two'),
                          open_session('other-project',other_project,'owner-one','space-one')]
                for session in isolated:
                    result=core.run_core_tool(SimpleNamespace(s=session),'search_skills',{'query':'backup retention'},[],{})
                    self.assertEqual(json.loads(result),[])
