import tempfile,unittest,json,sys
from pathlib import Path
from rkt_client.store import Store
from rkt_client.ux_store import UXStore
from rkt_client.documents import attachment_context
from rkt_client.portable import LocalAgent

class V32(unittest.TestCase):
    def test_search_migration_and_other_store_writes(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);project=root/'project';project.mkdir();s=Store(root/'db'/'workspace.sqlite3');sp=s.create_space('RKT',project,'RKT',['rkt']);chat=s.create_chat(sp['id'],'Chat','professional','workspace',32768,compute='rkt')['id'];s.emit(chat,'answer',text='Первый документ');u=UXStore(s);self.assertEqual(u.list(query='ДОКУМЕНТ')[0]['id'],chat)
            s2=Store(s.path);s2.emit(chat,'answer',text='Следующая строка');s2.close();self.assertEqual(u.list(query='следующая')[0]['id'],chat);self.assertGreater(u.list()[0]['latest_seq'],0);u.delete(chat);self.assertEqual(u.list(query='строка'),[]);s.close()
    def test_assistant_document_context(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);doc=root/'data.txt';doc.write_text('MARKER-321',encoding='utf-8');s=Store(root/'db'/'workspace.sqlite3');p={'id':'one','label':'Test','domain':'RKT','context':32768,'kind':'managed'};sp=s.assistant_space(p);c=s.create_chat(sp['id'],'Test','assistant','readonly',32768,compute='one')['id'];paths=s.attach(c,[doc]);text,images,notes=attachment_context(paths,32768);self.assertIn('MARKER-321',text);self.assertEqual(images,[])
            class Backend:
                def chat(self,msgs,tools,context,on_text):
                    self.msgs=msgs;self.tools=tools;return {'role':'assistant','content':'ok','tool_calls':[]},{}
            b=Backend();LocalAgent(s,c,p,'key',lambda *_:False,lambda *a,**k:None,backend=b).turn('Read attachment',paths);self.assertIn('MARKER-321',str(b.msgs));self.assertEqual(b.tools,[]);s.close()
    def test_headless_imports_without_tk(self):
        import subprocess
        result=subprocess.run([sys.executable,'-c','import sys; import rkt_client.controller, rkt_client.gui; assert "tkinter" not in sys.modules'],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
