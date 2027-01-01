import tempfile,unittest,subprocess,shutil,os,base64
from pathlib import Path
from rkt_client.store import Store
from rkt_client.interaction import controls
from rkt_client.media_workspace import fields_for,upload
from rkt_client.ux import markdown_parts
from rkt_client import git_ui
from rkt_client.media_preview import document_text,preview_kind
from unittest.mock import Mock

class V3(unittest.TestCase):
    def test_long_history(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);project=p/'project';project.mkdir();s=Store(p/'db'/'workspace.sqlite3');sp=s.create_space('RKT',project,'RKT',['rkt']);c=s.create_chat(sp['id'],'Large','professional','workspace',32768,compute='rkt');cid=c['id'];c['messages']=[{'content':'x'*100000}];s.save_chat(c)
            with s.lock,s.db:s.db.executemany('INSERT INTO events(chat,data) VALUES(?,?)',[(cid,'{"kind":"answer","text":"'+str(i)+'"}') for i in range(5000)])
            last=s.event_page(cid);previous=s.event_page(cid,last[0][0]);self.assertEqual(len(last),160);self.assertEqual(last[-1][1]['text'],'4999');self.assertEqual(previous[-1][0],last[0][0]-1);self.assertEqual(len(s.events_batch(cid,0,32)),32);self.assertNotIn('messages',s.chat_summary(cid));self.assertEqual(len(s.chat(cid)['messages'][0]['content']),100000);s.close()
    def test_button_states(self):
        c={'status':'running','remote_id':'x'};self.assertEqual(controls(c,True),(True,True,False,False));self.assertFalse(controls(c,True,stopping=True)[0]);self.assertFalse(controls(c,True,sending=True)[0]);self.assertEqual(controls({'status':'paused'},False),(True,False,True,True));self.assertEqual(controls(None,False),(False,False,False,False))
    def test_markdown_and_media_fields(self):
        out=list(markdown_parts('> Quote\n\n*italic* ~~strike~~ **bold**\n\n| A | B |\n|---|---|\n|1|2|\n\n```python\nreturn 1\n```'))
        tags={t for _,t in out};self.assertTrue({'quote','italic','strike','bold','code'}.issubset(tags));self.assertIn('│',''.join(v for v,_ in out));self.assertEqual(fields_for('video_trim'),{'priority','ref','start','duration'});self.assertNotIn('ref',fields_for('image_create'));self.assertIn('frames',fields_for('video_create'));self.assertIn('voice',fields_for('speech'))
    def test_markdown_without_optional_renderer(self):
        from unittest.mock import patch
        with patch.dict('sys.modules',{'rkt_client.render':None}):
            self.assertIn('fallback',''.join(v for v,_ in markdown_parts('**fallback**')))

    def test_upload_progress(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'a.wav';p.write_bytes(b'12345');api=Mock();api.call.side_effect=[{}, {'id':'done'}];progress=[];self.assertEqual(upload(api,p,lambda *a:progress.append(a)),'done');self.assertEqual(progress,[('Передача',0,5),('Передача',5,5)])
    @unittest.skipUnless(shutil.which('git'),'git unavailable')
    def test_hunk_actions_and_stale(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);sub=p/'project';sub.mkdir();f=sub/'code.txt';g=lambda *a:subprocess.check_output(['git',*a],cwd=p,stderr=subprocess.DEVNULL);g('init');g('config','user.name','Test');g('config','user.email','developer@example.invalid');old=''.join('line '+str(i)+'\n' for i in range(60));f.write_text(old);secret=sub/'.env';secret.write_text('old');g('add','.');g('commit','-m','initial');f.write_text(old.replace('line 1\n','one\n').replace('line 50\n','two\n'));secret.write_text('new');rows=git_ui.snapshot(sub)['hunks'];self.assertEqual(len(rows),2);self.assertIn('one',git_ui.read_lines(sub,'project/code.txt',2)['lines'][1][1]);h=rows[0]['id'];git_ui.change(sub,'worktree',h,'stage');self.assertEqual(len(git_ui.snapshot(sub,'index')['hunks']),1);self.assertRaises(ValueError,git_ui.change,sub,'worktree',h,'discard');idx=git_ui.snapshot(sub,'index')['hunks'][0]['id'];git_ui.change(sub,'index',idx,'unstage');rows=git_ui.snapshot(sub)['hunks'];git_ui.change(sub,'worktree',rows[0]['id'],'discard');self.assertNotIn('one\n',f.read_text());self.assertIn('two\n',f.read_text());self.assertEqual(secret.read_text(),'new')
    def test_office_preview(self):
        try:from docx import Document;from openpyxl import Workbook
        except ImportError:self.skipTest('Optional document dependencies missing')
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);doc=Document();doc.add_paragraph('Текст');doc.save(p/'a.docx');self.assertIn('Текст',document_text(p/'a.docx'));book=Workbook();book.active['A1']='Проверка';book.save(p/'a.xlsx');book.close();self.assertIn('Проверка',document_text(p/'a.xlsx'));self.assertEqual(preview_kind('.pdf'),'pdf')


@unittest.skipUnless(__import__('importlib.util').util.find_spec('PySide6'),'PySide6 not installed')
class V3GUI(unittest.TestCase):
    def test_qt_interaction(self):
        # Isolate the modal dialog event loop from other QApplication fixtures.
        import sys
        subprocess.run([sys.executable,'-B','-m','rkt_client.qt_smoke'],
                       cwd=Path(__file__).resolve().parents[1],check=True,timeout=90)
