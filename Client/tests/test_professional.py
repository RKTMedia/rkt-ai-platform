import io, json, os, tempfile, threading, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from rkt_client.store import Store
from rkt_client.portable import LocalAgent
from rkt_client import artifacts, infra, pro_tools

def call(n,a):return {'role':'assistant','content':'','tool_calls':[{'id':'call_'+n,'function':{'name':n,'arguments':a}}]}
def answer(s):return {'role':'assistant','content':s,'tool_calls':[]}
class Model:
    def __init__(self,steps):self.steps=iter(steps);self.seen=[]
    def chat(self,m,t,c,on_text):self.seen.append((m,t));return next(self.steps),{}

class ClientPro(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.base=Path(self.tmp.name);self.root=self.base/'project';self.root.mkdir();self.store=Store(self.base/'data'/'db.sqlite3');self.sp=self.store.create_space('RKT',self.root,'RKT',['id']);self.chat=self.store.create_chat(self.sp['id'],'Work','professional','workspace',65536);self.profile={'id':'id','label':'Test','domain':'RKT','context':65536,'kind':'managed','vision':True};self.events=[]
        self.cfg=self.base/'pro'/'professional.json';self.cfg.parent.mkdir();self.cfg.write_text('{"projects":[]}');self.env=patch.dict(os.environ,{'RKT_PRO_CONFIG':str(self.cfg)});self.env.start();self.addCleanup(self.env.stop);self.addCleanup(self.tmp.cleanup);self.addCleanup(self.store.close)
    def agent(self,b):return LocalAgent(self.store,self.chat['id'],self.profile,'x',lambda *a:True,lambda k,**v:self.events.append((k,v)),backend=b)
    def test_delegate_uses_same_loop_and_read_only_scope(self):
        p=self.root/'sub';p.mkdir();(p/'README.md').write_text('unique child observation');m=Model([call('delegate',{'task':'Read sub docs','path':'sub','steps':4}),call('read_file',{'path':'README.md'}),answer('Child report'),answer('Parent report')]);a=self.agent(m);r=a.turn('Inspect subproject');self.assertEqual(r,'Parent report');self.assertEqual(len(m.seen),4)
        self.assertNotIn('write_file',{x['function']['name'] for x in m.seen[1][1]});self.assertNotIn('delegate',{x['function']['name'] for x in m.seen[1][1]});self.assertIn('unique child observation',str(m.seen[2][0]));self.assertIn('Child report',str(m.seen[3][0]));data=self.store.chat(self.chat['id']);self.assertEqual(len(data['subagents']),1);self.assertEqual(next(iter(data['subagents'].values()))['status'],'responded');self.assertEqual([x['text'] for k,x in self.events if k=='answer'],['Parent report'])
    def test_delegate_batch_runs_independent_tasks_concurrently_and_keeps_failures_local(self):
        barrier=threading.Barrier(2)
        def delegate(args):
            if args['task'] in ('alpha','beta'):barrier.wait(timeout=3)
            if args['task']=='failed task':raise RuntimeError('subtask unavailable')
            return {'status':'responded','summary':args['task']}
        professional=pro_tools.Professional(self.root,self.sp['id'],self.chat['id'],'workspace',lambda *_:True,lambda:False,delegate=delegate)
        tasks=[{'task':'alpha','path':'.'},{'task':'beta','path':'.'},{'task':'failed task','path':'.'}]
        result=professional._run('delegate_batch',{'tasks':json.dumps(tasks)})
        self.assertEqual(result['parallelism'],3)
        self.assertEqual(result['completed'],3)
        self.assertEqual(result['succeeded'],2)
        self.assertEqual(result['status'],'partial')
        self.assertEqual([row.get('summary',row.get('task')) for row in result['results']],['alpha','beta','failed task'])
    def test_visual_observation_after_tool_group(self):
        from PIL import Image
        self.cfg.write_text(json.dumps({'projects':[{'root':str(self.root),'owner':self.sp['id'],'computer':{'enabled':True,'vision':True}}]}));m=Model([call('computer_use',{'operation':'screenshot'}),answer('Observed screenshot')]);a=self.agent(m)
        def capture(tool, _):
            image=tool.artifact('.png')
            Image.new('RGB',(16,16)).save(image)
            return {'artifact':str(image),'vision':True}
        with patch.object(artifacts,'CLIENT_ROOT',self.base), patch.object(pro_tools.Professional,'computer',capture):
            a.turn('See screen')
        image=next((self.base/'works'/infra.CLIENT_ARTIFACTS_DIR/self.sp['id']/self.chat['id']/'tools').glob('*.png'))
        self.assertFalse((self.root/'rkt_ai_output').exists())
        self.assertTrue(any(x.get('attachments')==[str(image)] for x in m.seen[1][0]));self.assertTrue(any(k=='artifact' for k,v in self.events))
    def test_collected_media_is_scoped_to_client_and_chat(self):
        response=io.BytesIO(b'result')
        response.headers={'Content-Length':'6'}
        backend=SimpleNamespace(api=SimpleNamespace(request=lambda *args,**kwargs:response))
        agent=self.agent(backend)
        with patch.object(artifacts,'CLIENT_ROOT',self.base):
            job={'id':'job1','files':[{'index':0,'name':'result.txt'}]}
            result=json.loads(agent.tools.collect(job))
            root=self.base/'works'/infra.CLIENT_ARTIFACTS_DIR/self.sp['id']/self.chat['id']
            path=root/'media-job1'/'result.txt'
            self.assertEqual(result['files'],[str(path)])
            self.assertEqual(path.read_bytes(),b'result')
            self.assertFalse((self.root/'RKT_AI_Output').exists())
            with self.assertRaises(PermissionError):infra.inside(self.base,path)
            with self.assertRaises(PermissionError):
                artifacts.existing_artifact(self.sp['id'],'other','media-job1',path)
            with self.assertRaises(ValueError):
                artifacts.artifact_path(self.sp['id'],self.chat['id'],'media-job1','../outside.txt')
    def test_readonly_and_assistant_tools(self):
        d=self.store.chat(self.chat['id']);d['mode']='assistant';d['permissions']='readonly';self.store.save_chat(d);a=self.agent(Model([]));self.assertEqual(a.tools.schemas(),[])
if __name__=='__main__':unittest.main()
