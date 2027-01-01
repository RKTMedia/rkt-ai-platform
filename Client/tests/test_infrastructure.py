import json,tempfile,unittest,os,base64,threading
import time
from pathlib import Path
from unittest.mock import patch,MagicMock
from rkt_client.infra import Knowledge,LocalOllamaEmbedder,rules,inside,literal_secret
from rkt_client.store import Store
from rkt_client.portable import LocalAgent
from rkt_client import remote

class InfraTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.base=Path(self.tmp.name);self.root=self.base/'RKT';self.root.mkdir();self.proj=self.root/'sites'/'shop';self.proj.mkdir(parents=True);self.docs=self.root/'info';self.docs.mkdir();self.k=Knowledge(self.root,self.base/'index','rkt')
    def test_incremental_index_update_remove_and_scope(self):
        a=self.docs/'web.md';a.write_text('Платежи на example.invalid\nNginx')
        (self.proj/'code.py').write_text('payment=1');secret=self.docs/'.secrets';secret.mkdir();(secret/'s.json').write_text('"vault-hidden-value"');build=self.root/'build';build.mkdir();(build/'log.txt').write_text('build-hidden-value')
        f=self.k.refresh();self.assertEqual(f['updated'],2);self.assertEqual(self.k.refresh()['updated'],0);self.assertIn('info/web.md:1',self.k.search('ПЛАТЕЖИ'));self.assertNotIn('vault-hidden-value',self.k.search('vault-hidden-value'));self.assertEqual(self.k.search('build-hidden-value'),'No matches')
        a.write_text('payment new source');self.k.refresh();self.assertIn('info/web.md:1',self.k.search('payment'));self.assertEqual(self.k.search('Платежи'),'No matches');a.unlink();self.k.refresh();self.assertNotIn('info/web.md',self.k.search('payment'))
        external environment=self.base/'external environment';external environment.mkdir();(external environment/'x.txt').write_text('external environment-only');self.assertEqual(self.k.search('external environment-only'),'No matches')
    def test_index_fallback_and_links(self):
        p=self.docs/'guide.md';p.write_text('reference\nline two');outside=self.base/'outside.md';outside.write_text('outside-secret');
        try:(self.docs/'linked.md').symlink_to(outside)
        except OSError:pass
        with patch('rkt_client.infra.shutil.which',return_value=None):
            self.assertIn('bounded walk',self.k.refresh()['engine']);self.assertEqual(self.k.search('outside-secret'),'No matches');self.assertIn('2: line two',self.k.read('info/guide.md',2))
        with self.assertRaises(PermissionError):inside(self.root,outside)
    def test_search_reads_fts_without_refreshing_the_tree(self):
        source=self.docs/'fts.md';source.write_text('The indexed phrase is example.invalid')
        self.k.refresh()
        with patch.object(self.k,'refresh',side_effect=AssertionError('search must not refresh')):
            result=self.k.search('example.invalid')
        self.assertIn('info/fts.md:1',result)
        self.assertEqual(self.k._index_state().get('state'),'ready')
        with self.k.db() as c:self.assertGreater(c.execute('SELECT count(*) FROM docs_fts').fetchone()[0],0)
    def test_local_hybrid_index_returns_semantic_hits_and_reembeds_only_changes(self):
        class FakeEmbedder:
            model='fixture-local-v1'
            def __init__(self):self.calls=[]
            def embed(self,texts):
                self.calls.extend(texts)
                return [(1.0,0.0) if any(word in text.casefold() for word in ('postgres','database','relational','storage')) else (0.0,1.0) for text in texts]
        embedder=FakeEmbedder();knowledge=Knowledge(self.root,self.base/'hybrid','hybrid',embedder=embedder)
        source=self.docs/'database.md';source.write_text('PostgreSQL provides relational storage for billing.')
        unrelated=self.docs/'colors.md';unrelated.write_text('Blue and green colour palette.')
        result=knowledge.refresh();self.assertEqual(result['vector']['state'],'ready');initial=len(embedder.calls);self.assertGreater(initial,0)
        hit=knowledge.search('database engine',limit=5);self.assertIn('info/database.md:1',hit);self.assertIn('[semantic similarity=',hit);after_search=len(embedder.calls)
        knowledge.refresh();self.assertEqual(len(embedder.calls),after_search)
        unrelated.write_text('Yellow and violet palette.')
        knowledge.refresh();self.assertGreater(len(embedder.calls),initial)
        with self.assertRaises(ValueError):LocalOllamaEmbedder('http://embedding.example:11434','local-model')
    def test_ollama_embedding_defaults_to_cpu_and_accepts_bounded_runtime_options(self):
        embedder=LocalOllamaEmbedder('http://127.0.0.1:11434','fixture-local-v1')
        self.assertEqual(embedder.options,{'num_gpu':0,'num_thread':2})
        with self.assertRaises(ValueError):LocalOllamaEmbedder('http://127.0.0.1:11434','fixture-local-v1',options={'num_gpu':'0'})
        response=MagicMock();response.read.return_value=json.dumps({'embeddings':[[0.1,0.2]]}).encode()
        response.__enter__.return_value=response
        with patch.object(embedder.opener,'open',return_value=response) as opened:
            self.assertEqual(embedder.embed(['fixture']),[(0.1,0.2)])
        self.assertEqual(json.loads(opened.call_args.args[0].data)['options'],{'num_gpu':0,'num_thread':2})
    def test_unchanged_semantic_query_uses_bounded_embedding_cache(self):
        embedder=LocalOllamaEmbedder('http://127.0.0.1:11434','fixture-local-v1')
        response=MagicMock();response.read.return_value=json.dumps({'embeddings':[[0.1,0.2]]}).encode()
        response.__enter__.return_value=response
        with patch.object(embedder.opener,'open',return_value=response) as opened:
            self.assertEqual(embedder.embed_query('same query'),(0.1,0.2))
            self.assertEqual(embedder.embed_query('same query'),(0.1,0.2))
            self.assertEqual(opened.call_count,1)
            for i in range(140):embedder.embed_query(f'query {i}')
            self.assertLessEqual(len(embedder._query_cache),128)
            embedder.embed_query('same query')
            self.assertEqual(opened.call_count,142)
    def test_background_embedding_does_not_block_foreground_refresh(self):
        started=threading.Event();release=threading.Event()
        class SlowEmbedder:
            model='fixture-cpu-v1'
            def embed(self,texts):
                started.set();release.wait(3);return [(1.0,0.0) for _ in texts]
        (self.docs/'async.md').write_text('background embedding should not block inference')
        knowledge=Knowledge(self.root,self.base/'async-index','async',background=True,refresh_interval=.05,embedder=SlowEmbedder())
        self.addCleanup(knowledge.stop_background_refresh)
        self.assertTrue(started.wait(2))
        before=time.monotonic();result=knowledge.refresh();elapsed=time.monotonic()-before
        self.assertLess(elapsed,1.0)
        self.assertEqual(result['vector']['state'],'building')
        release.set()
        deadline=time.monotonic()+3
        while time.monotonic()<deadline and knowledge._index_state().get('vector_state')!='ready':time.sleep(.02)
        self.assertEqual(knowledge._index_state().get('vector_state'),'ready')
    def test_search_uses_bounded_subtree_while_background_index_builds(self):
        source=self.docs/'pending.md';source.write_text('exact pending index marker')
        result=self.k.search('pending index marker','info')
        self.assertIn('info/pending.md:1',result)
        self.assertIn('Index not ready; bounded search',result)
        self.assertEqual(self.k._index_state().get('state'),None)
    def test_background_index_picks_up_changed_sources(self):
        source=self.docs/'changing.md';source.write_text('index generation one')
        indexed=Knowledge(self.root,self.base/'background','background',background=True,refresh_interval=.05)
        self.addCleanup(indexed.stop_background_refresh)
        deadline=time.monotonic()+5
        while time.monotonic()<deadline and indexed._index_state().get('state')!='ready':time.sleep(.02)
        self.assertIn('info/changing.md:1',indexed.search('generation one'))
        source.write_text('index generation two')
        deadline=time.monotonic()+5
        while time.monotonic()<deadline and 'info/changing.md:1' not in indexed.search('generation two'):time.sleep(.02)
        self.assertIn('info/changing.md:1',indexed.search('generation two'))
    def test_embedding_config_controls_bounded_refresh_interval(self):
        class FakeEmbedder:
            model='fixture-local-v1'
            def embed(self,texts):return [(1.0,0.0) for _ in texts]
        knowledge=Knowledge(self.root,self.base/'configured-interval','interval',refresh_interval=300,
                            embedder=FakeEmbedder(),embedding_config={'refresh_interval':45})
        self.assertEqual(knowledge.refresh_interval,45)
        bounded=Knowledge(self.root,self.base/'bounded-interval','interval',refresh_interval=300,
                          embedder=FakeEmbedder(),embedding_config={'refresh_interval':99999})
        self.assertEqual(bounded.refresh_interval,3600)
    def test_facts_source_freshness_edit_remove(self):
        f=self.docs/'map.md';f.write_text('example.invalid -> deployment A');d=self.k.put_fact('deployment','web','deployment A','info/map.md');self.assertEqual(self.k.facts('web')[0]['freshness'],'unchanged source');self.assertEqual(Knowledge(self.root,self.base/'index','external environment').facts(),[]);f.write_text('example.invalid -> deployment B');self.assertEqual(self.k.facts()[0]['freshness'],'source changed; recheck');self.k.put_fact('deployment','web','deployment B','info/map.md',1,d['id']);self.assertEqual(len(self.k.facts()),1);self.k.delete_fact(d['id']);self.assertEqual(self.k.facts(),[])
    def test_candidates_and_secret_redaction(self):
        f=self.docs/'deploy.md';f.write_text('Payment server example.invalid, git https://git.example.com/rkt/shop\npassword="DO_NOT_INDEX"\n[REDACTED PRIVATE KEY]\nlast line')
        self.k.refresh();hits=self.k.candidates('Payment');self.assertIn('example.invalid',hits['candidates']);self.assertIn('document evidence only',hits['status']);self.assertEqual(self.k.search('DO_NOT_INDEX'),'No matches');self.assertEqual(self.k.search('PRIVATE_BODY'),'No matches');self.assertIn('6: last line',self.k.read('info/deploy.md',6))
        reference='credential ref `C:\\fixture\\test-key.bin`'
        self.assertTrue(literal_secret(reference))
        f.write_text(f.read_text(encoding='utf-8')+'\n'+reference,encoding='utf-8')
        self.k.refresh()
        self.assertEqual(self.k.search('test-key.bin'),'No matches')
        self.assertNotIn('test-key.bin',self.k.read('info/deploy.md',7))
    def test_selected_project_and_nested_rules(self):
        (self.root/'AGENTS.md').write_text('root-rule');(self.proj/'AGENTS.md').write_text('project-rule');nested=self.proj/'app';nested.mkdir();(nested/'AGENTS.md').write_text('nested-rule');(self.docs/'guide.md').write_text('Read deployment manual');(nested/'x.py').write_text('payment=1')
        st=Store(self.base/'data'/'db.sqlite3');self.addCleanup(st.close);sp=st.create_space('RKT',self.root,'RKT',['rkt']);sp['search_workspace_enabled']=True;st.save_space(sp);profile={'id':'rkt','label':'RKT','domain':'RKT','context':65536,'kind':'managed'}
        ch=st.create_chat(sp['id'],'x','professional','workspace',65536,compute='rkt',local_project=self.proj)
        a=LocalAgent(st,ch['id'],profile,'key',lambda *_:True,lambda *a,**k:None,backend=MagicMock());self.assertIn('project-rule',a.prompt());self.assertIn('root-rule',a.prompt());self.assertIn('app/x.py:1',a.tools.run('search_files',{'query':'payment'}).replace('\\','/'))
        self.assertRaises((ValueError,PermissionError),a.tools.run,'search_workspace',{'query':'deployment'})
        fallback=a.tools.run('search_workspace',{'query':'deployment','path':'info','reason':'Missing repository guide'})
        self.assertIn('info/guide.md',fallback.replace('\\','/'))
        self.assertIn('Read deployment manual',a.tools.run('read_workspace',{'path':'info/guide.md'}))
        with self.assertRaises(PermissionError):a.tools.run('write_file',{'path':str(self.docs/'guide.md'),'content':'bad'})
        with self.assertRaisesRegex(ValueError,'project_rules'):a.tools.run('write_file',{'path':'app/x.py','content':'payment=2'})
        self.assertIn('nested-rule',a.tools.run('project_rules',{'path':'app/x.py'}));a.tools.run('write_file',{'path':'app/x.py','content':'payment=2'});self.assertEqual((nested/'x.py').read_text(),'payment=2')
        (nested/'AGENTS.md').write_text('updated rule');self.assertRaises(ValueError,a.tools.run,'write_file',{'path':'app/x.py','content':'payment=3'})
    def test_named_api_credentials_approval_no_redirect_and_redaction(self):
        sec=self.docs/'.secrets';sec.mkdir();(sec/'router.txt').write_text('sample-token-not-for-model');refs={'router-key':{'auth':'https_bearer_file','path':'info/.secrets/router.txt'}};t={'router':{'host':'router.example.invalid','auth':'https_bearer_file','credential_ref':'router-key','endpoints':{'status':{'method':'GET','path':'/rest/interface'}}}}
        v=remote.validate_targets(self.root,t,refs)['router'];self.assertNotIn('router.txt',str(remote.metadata({'router':v})));self.assertNotIn('sample-token',str(refs))
        with patch('rkt_client.remote.urllib.request.build_opener') as build:
            with self.assertRaises(PermissionError):remote.api_request(self.root,v,'status','',lambda *_:False)
            build.assert_not_called();response=build.return_value.open.return_value.__enter__.return_value;response.status=200;response.read.return_value=b'{"echo":"sample-token-not-for-model","up":true}'
            out=remote.api_request(self.root,v,'status','',lambda *_:True);self.assertIn('HTTP 200',out);self.assertNotIn('sample-token-not-for-model',out);req=build.return_value.open.call_args.args[0];self.assertEqual(req.full_url,'https://router.example.invalid:443/rest/interface');self.assertTrue(any(isinstance(x,remote.NoRedirect) for x in build.call_args.args));self.assertRaises(PermissionError,remote.api_request,self.root,v,'unknown','',lambda *_:True)
        t['router']['endpoints']['status']['path']='//other.example.invalid/x';self.assertRaises(ValueError,remote.validate_targets,self.root,t,refs)
    def test_registry_rejects_mismatch_and_outside(self):
        sec=self.docs/'.secrets';sec.mkdir();(sec/'key').write_text('secret');refs={'key':{'auth':'ssh_key','path':'info/.secrets/key'}};target={'web':{'host':'example.invalid','user':'operator','auth':'ssh_key','credential_ref':'key'}};self.assertEqual(Path(remote.validate_targets(self.root,target,refs)['web']['credential']).as_posix(),'info/.secrets/key');target['web']['auth']='winrm_json';self.assertRaises(ValueError,remote.validate_targets,self.root,target,refs)

if __name__=='__main__':unittest.main()
