import io,json,tempfile,unittest,urllib.request
from pathlib import Path
from unittest.mock import patch,Mock
from rkt_client.store import Store
from rkt_client.ux_store import UXStore
from rkt_client.portable import LocalAgent
from rkt_client import assistant,update
from rkt_client.diff_rows import align
from rkt_client.notifications import Inbox

class V33(unittest.TestCase):
    def test_assistant_branch_and_preferences(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td);s=Store(p/'db/workspace.sqlite3');UXStore(s);profile={'id':'one','label':'Test','domain':'RKT','context':32768,'kind':'managed'};space=s.assistant_space(profile);c=s.create_chat(space['id'],'Assistant','assistant','readonly',32768,compute='one');c['assistant_instructions']='CUSTOM-INSTRUCTION';s.save_chat(c);cid=c['id']
            class Backend:
                def chat(self,msgs,tools,context,on_text):
                    self.msgs=msgs;self.tools=tools;return {'role':'assistant','content':'answer','tool_calls':[]},{}
            b=Backend();agent=lambda:LocalAgent(s,cid,profile,'key',lambda *_:False,lambda kind,**data:s.emit(cid,kind,**data),backend=b)
            agent().turn('first question',[]);f=p/'note.txt';f.write_text('MARKER-33');paths=s.attach(cid,[f]);agent().turn('second question',paths)
            self.assertIn('CUSTOM-INSTRUCTION',str(b.msgs));self.assertEqual(b.tools,[]);old=s.chat(cid);events=assistant.user_messages(s,cid);branch,task,files,note=assistant.fork(s,cid,events[-1][0]);self.assertEqual(task,'second question');self.assertEqual(note,'');self.assertEqual(branch['parent_chat'],cid);self.assertEqual(branch['assistant_instructions'],'CUSTOM-INSTRUCTION');self.assertEqual([x['role'] for x in branch['messages']],['user','assistant']);self.assertEqual(Path(files[0]).read_text(),'MARKER-33');self.assertNotEqual(files,paths);self.assertEqual(old,s.chat(cid));self.assertEqual(len(assistant.user_messages(s,branch['id'])),1);s.close()
    def test_diff_alignment(self):
        rows=align('diff --git a/a b/a\n@@ -3,4 +8,3 @@\n same\n-old1\n-old2\n+new1\n tail\n');self.assertIn(('3','same','8','same','context'),rows);self.assertIn(('4','old1','9','new1','change'),rows);self.assertIn(('5','old2','','','change'),rows);self.assertIn(('6','tail','10','tail','context'),rows)
    def test_notification_persistence_and_signal(self):
        with tempfile.TemporaryDirectory() as td:
            s=Store(Path(td)/'db.sqlite3');events=[];unsub=s.subscribe(events.append);p={'id':'p','label':'P','domain':'RKT'};sp=s.assistant_space(p);c=s.create_chat(sp['id'],'Chat','assistant','readonly',32768,compute='p');s.emit(c['id'],'answer',text='x');self.assertIn(c['id'],events);unsub();n=Inbox(s);i=n.add('Ошибка','token=secretvalue',c['id']);self.assertEqual(n.add('Ошибка','token=secretvalue',c['id']),i);self.assertNotIn('secretvalue',n.list()[0]['text']);self.assertEqual(n.count(),1);n.read(i);self.assertEqual(n.count(),0);s.close()
            s=Store(Path(td)/'db.sqlite3');self.assertEqual(Inbox(s).list()[0]['seen'],1);s.close()
    def test_gitlab_release_origin_and_tag(self):
        raw={'tag_name':'v3.4.0','assets':{'links':[{'name':'RKT_AI_Platform_3.4.0.zip','url':'https://git.example/release/RKT_AI_Platform_3.4.0.zip'},{'name':'RKT_AI_Platform_3.4.0.zip.sha256','url':'https://other.example/checksum'}]}}
        opener=Mock();opener.open.return_value=io.BytesIO(json.dumps(raw).encode())
        with patch.object(urllib.request,'build_opener',return_value=opener):
            data=update.gitlab_release('https://git.example','group/project','secret',current='3.3.0');self.assertTrue(data['newer']);self.assertTrue(data['archive']);self.assertIsNone(data['checksum']);self.assertIn('group%2Fproject',opener.open.call_args.args[0].full_url)
        with self.assertRaises(ValueError):update.gitlab_release('http://git.example','p')
