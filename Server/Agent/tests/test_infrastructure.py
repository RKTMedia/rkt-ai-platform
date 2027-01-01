import tempfile,unittest,json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from rkt_agent.config import load
from rkt_agent.tools import Tools
from rkt_agent import tools
from rkt_agent.infra import Knowledge

class ServerInfrastructure(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.base=Path(self.tmp.name);self.root=self.base/'project';self.root.mkdir();self.c=load();self.c['paths']['kb']=str(self.base/'kb');self.c['infrastructure']=[];self.s=SimpleNamespace(data={'project':str(self.root),'mode':'professional','memory_scope':'desktop:owner:server:'});self.patch=patch.object(tools,'ROOT',self.base/'agent');self.patch.start();self.addCleanup(self.patch.stop)
    def make(self,owner='owner',permissions='workspace',approve=lambda *_:False):
        t=Tools(self.c,self.s,permissions,approve,lambda *_:None);self.addCleanup(t.close);t.trusted_owner=owner;return t
    def test_project_index_and_rule_gate(self):
        (self.root/'AGENTS.md').write_text('root-rule');nested=self.root/'src';nested.mkdir();(nested/'AGENTS.md').write_text('nested-rule');(nested/'a.py').write_text('value=1');t=self.make();t.read_rules(self.root)
        self.assertIn(str(nested/'a.py'),t.run('search_files',{'query':'value=1'}));self.assertRaises(ValueError,t.run,'write_file',{'path':'src/a.py','content':'value=2'});self.assertIn('nested-rule',t.run('project_rules',{'path':'src/a.py'}));t.run('write_file',{'path':'src/a.py','content':'value=2'});self.assertEqual((nested/'a.py').read_text(),'value=2')
    def test_server_owner_registry_isolation(self):
        sec=self.root/'.secrets';sec.mkdir();(sec/'router.txt').write_text('example-value');self.c['infrastructure']=[{'owner':'owner','project':str(self.root),'credentials':{'key':{'auth':'https_bearer_file','path':'.secrets/router.txt'}},'targets':{'router':{'host':'router.example.invalid','auth':'https_bearer_file','credential_ref':'key','endpoints':{'status':{'method':'GET','path':'/rest/interface'}}}}}]
        a=self.make();self.assertIn('router',a.run('list_remote_targets',{}));self.assertNotIn('router.txt',a.run('list_remote_targets',{}));self.assertRaises(PermissionError,self.make('another').run,'list_remote_targets',{});self.assertRaises(PermissionError,self.make(permissions='readonly').run,'remote_api',{'target':'router','endpoint':'status'});
        with patch('rkt_agent.remote.api_request',return_value='exit=0\nHTTP 200') as req:
            self.assertIn('HTTP 200',a.run('remote_api',{'target':'router','endpoint':'status'}));self.assertNotIn('example-value',str(req.call_args))
    def test_server_fact_storage_is_scoped(self):
        f=self.root/'guide.md';f.write_text('Project web deploy');a=self.make();a.knowledge().put_fact('project','web','deploy','guide.md');self.assertIn('unchanged source',a.run('workspace_facts',{'query':'web'}));self.s.data['memory_scope']='desktop:other:server:';self.assertEqual(a.run('workspace_facts',{'query':'web'}),'[]')

    def test_local_embedding_config_reaches_scoped_knowledge_index(self):
        self.c['knowledge']={'embedding_url':'http://127.0.0.1:11434','embedding_model':'bge-m3:latest'}
        with patch.dict('os.environ',{'RKT_EMBEDDING_URL':'','RKT_EMBEDDING_MODEL':''}):
            with patch('rkt_agent.infra.LocalOllamaEmbedder') as embedder:
                embedder.return_value.model='bge-m3:latest';t=self.make();self.assertIs(t.knowledge().embedder,embedder.return_value)
                embedder.assert_called_once_with('http://127.0.0.1:11434','bge-m3:latest')

if __name__=='__main__':unittest.main()
