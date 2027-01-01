import hashlib,json,tempfile,unittest,zipfile,shutil,subprocess,os
from pathlib import Path
from rkt_client.store import Store
from rkt_client.ux_store import UXStore
from rkt_client.update import stage_update
from rkt_client.ux import markdown_parts,git_snapshot
from rkt_client.portable import LocalAgent
from rkt_client.instance import acquire

class UX(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.base=Path(self.tmp.name);self.root=self.base/'project';self.root.mkdir();self.s=Store(self.base/'data'/'db');self.u=UXStore(self.s);self.sp=self.s.create_space('RKT',self.root,'RKT',['rkt']);self.c=self.s.create_chat(self.sp['id'],'Original','professional','workspace',32768,compute='rkt')['id']
    def tearDown(self):self.s.close();self.tmp.cleanup()
    def test_metadata_persistence_and_search(self):
        self.u.update(self.c,title='Renamed',pinned=True);self.u.draft(self.c,'unfinished',[]);self.s.emit(self.c,'answer',text='unique search phrase');self.assertEqual(self.u.list(query='unique search')[0]['title'],'Renamed');self.u.update(self.c,archived=True);self.assertEqual(self.u.list(),[]);self.assertEqual(self.u.list(archived=True,compute='rkt')[0]['id'],self.c);self.s.close();self.s=Store(self.base/'data'/'db');self.u=UXStore(self.s);self.assertEqual(self.u.get(self.c)['draft'],'unfinished');self.assertEqual(self.s.chat(self.c)['title'],'Original')
    def test_queue_snapshot_and_crash(self):
        f=self.root/'note.txt';f.write_text('original');ident=self.u.enqueue(self.c,'next',[str(f)]);f.write_text('changed');item=self.u.claim(self.c);self.assertEqual(item['id'],ident);self.assertEqual(Path(item['files'][0]).read_text(),'original');self.assertIsNone(self.u.claim(self.c));self.u=UXStore(self.s);self.assertEqual(self.u.queued(self.c)[0]['state'],'attention');self.assertIsNone(self.u.claim(self.c));self.u.cancel_queue(self.c,ident);self.assertEqual(self.u.queued(self.c),[]);self.assertEqual(f.read_text(),'changed')
    def test_delete_guard_and_export(self):
        f=self.root/'file.txt';f.write_text('user data');self.s.attach(self.c,[f]);self.s.emit(self.c,'text',text='streamed answer');self.s.emit(self.c,'tool_result',text='exit=0');target=self.base/'chat.md';self.u.export(self.c,target);self.assertIn('streamed answer',target.read_text());self.assertIn('exit=0',target.read_text());i=self.u.enqueue(self.c,'next',[]);self.assertRaises(ValueError,self.u.delete,self.c);self.u.cancel_queue(self.c,i);self.u.delete(self.c);self.assertEqual(f.read_text(),'user data');self.assertRaises(KeyError,self.s.chat,self.c)
    def test_paused_remote_not_done(self):
        d=self.s.chat(self.c);d['execution']='server';self.s.save_chat(d);v=self.s.sync_remote(self.c,{'cursor':0,'events':[],'turns':[{'id':'j','state':'done','session_status':'paused'}]});self.assertEqual(v['status'],'paused')
    def test_assistant_isolated_and_attachment_validation(self):
        p={'id':'rkt','label':'example.invalid','domain':'RKT','context':65536,'kind':'managed'};a=self.s.assistant_space(p);b=self.s.assistant_space(dict(p,id='external environment',domain='external environment'));self.assertNotEqual(a['id'],b['id']);self.assertRaises(PermissionError,self.s.create_chat,a['id'],'no','professional','workspace',32768);c=self.s.create_chat(a['id'],'Assistant','assistant','readonly',32768,compute='rkt')['id'];(Path(a['root'])/'README.md').write_text('UNIQUE_PRIVATE_PROJECT_MARKER');f=self.root/'doc.txt';f.write_text('Document content');self.assertTrue(self.s.attach(c,[f]));self.assertTrue(self.u.enqueue(c,'next',[f]));
        class Backend:
            def chat(self,msgs,tools,context,on_text):
                self.msgs=msgs;self.tools=tools;return {'role':'assistant','content':'hello','tool_calls':[]},{}
        backend=Backend();agent=LocalAgent(self.s,c,p,'key',lambda *_:False,lambda *a,**k:None,backend=backend);agent.turn('ordinary question');self.assertEqual(backend.tools,[]);self.assertNotIn('UNIQUE_PRIVATE_PROJECT_MARKER',str(backend.msgs))
    def test_verified_update(self):
        source=self.base/'release.zip'
        with zipfile.ZipFile(source,'w') as z:
            z.writestr('Client/VERSION','9.0.0');z.writestr('Client/Start-Client.cmd','start');z.writestr('Client/rkt_client/gui.py','gui');z.writestr('Server/ignore','no')
        digest=hashlib.sha256(source.read_bytes()).hexdigest();self.assertRaises(ValueError,stage_update,source,'0'*64,self.base);dest=stage_update(source,digest,self.base);self.assertTrue((dest/'rkt_client/gui.py').is_file());self.assertFalse((dest/'Server').exists());self.assertRaises(FileExistsError,stage_update,source,digest,self.base)
    def test_update_reject_traversal(self):
        p=self.base/'unsafe.zip'
        with zipfile.ZipFile(p,'w') as z:z.writestr('Client/VERSION','9.0.0');z.writestr('Client/../escape','bad')
        self.assertRaises(ValueError,stage_update,p,hashlib.sha256(p.read_bytes()).hexdigest(),self.base);self.assertFalse((self.base/'escape').exists())
    def test_markdown_and_instance(self):
        out=list(markdown_parts('# Heading\n**bold** and `code`\n```python\nreturn 1\n```'));self.assertIn(('Heading\n','heading'),out);self.assertIn(('bold','bold'),out);self.assertIn('return 1',''.join(v for v,t in out));lock=acquire(self.base/'lock')
        try:self.assertRaises(RuntimeError,acquire,self.base/'lock')
        finally:lock.close()
    @unittest.skipUnless(shutil.which('git'),'git unavailable')
    def test_readonly_git_diff(self):
        def g(*a):subprocess.run(['git',*a],cwd=self.root,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        g('init');g('config','user.name','Test');g('config','user.email','developer@example.invalid');f=self.root/'code.py';f.write_text('x=1\n');g('add','.');g('commit','-m','initial');f.write_text('x=2\n');branch,status,diff=git_snapshot(self.root);self.assertIn('code.py',status);self.assertIn('+x=2',diff);self.assertEqual(f.read_text(),'x=2\n')
