import hashlib,json,tempfile,unittest,subprocess,shutil,zipfile,importlib.util,os
from pathlib import Path
from rkt_client import update,worktrees
from rkt_client.upgrade_engine import digest,update as apply_update

class V34(unittest.TestCase):
    @unittest.skipUnless(shutil.which('git'),'Git required')
    def test_worktrees_real_git(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'repo with spaces';p.mkdir()
            def run(*a):return subprocess.check_output(['git',*a],cwd=p,stderr=subprocess.STDOUT)
            run('init','-b','main');run('config','user.name','RKT Test');run('config','user.email','developer@example.invalid');(p/'hello.txt').write_text('hello');run('add','.');run('commit','-m','initial')
            worktrees.create(p,'task','topic/task');tree=p/'.rkt-worktrees/task'
            self.assertTrue(tree.is_dir());self.assertEqual(len(worktrees.list_trees(p)),2);self.assertIn('topic/task',worktrees.inspect(p,tree))
            (tree/'hello.txt').write_text('modified');self.assertRaises(RuntimeError,worktrees.remove,p,tree);self.assertTrue(tree.is_dir())
            subprocess.check_call(['git','restore','hello.txt'],cwd=tree);worktrees.remove(p,tree);self.assertFalse(tree.exists());self.assertIn('topic/task',run('branch').decode())
            self.assertRaises(ValueError,worktrees.create,p,'../outside','x');self.assertRaises(ValueError,worktrees.remove,p,p)
    def archive(self,root,protected=False):
        zpath=root/'release.zip';payload={'VERSION':b'99.0.0\n','rkt_client/gui.py':b'# replacement\n','Start-Client.cmd':b'echo start\n'}
        if protected:payload['settings.json']=b'{"token":"bad"}'
        with zipfile.ZipFile(root/'baseline.zip','w'):pass
        with zipfile.ZipFile(zpath,'w') as z:
            for k,v in payload.items():z.writestr('Client/'+k,v)
            z.writestr('upgrade/manifest.json',json.dumps({'Client':{k:{'release':digest(v),'bases':[]} for k,v in payload.items()}}));z.write(root/'baseline.zip','upgrade/baselines.zip')
        return zpath,hashlib.sha256(zpath.read_bytes()).hexdigest()
    def test_verified_local_release_and_apply(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);target=p/'installed';target.mkdir();(target/'settings.json').write_text('preserve');archive,h=self.archive(p);stage=update.prepare_install(archive,p/'stages',expected_version='99.0.0',digest=h,target=target)
            r=apply_update('Client',target,True,stage);self.assertTrue(r['applied']);self.assertEqual((target/'settings.json').read_text(),'preserve');self.assertEqual((target/'VERSION').read_text(),'99.0.0\n');self.assertEqual(apply_update('Client',target,False,stage)['changed'],[])
    def test_bad_release_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);target=p/'installed';target.mkdir();archive,h=self.archive(p)
            self.assertRaises(ValueError,update.prepare_install,archive,p/'stages',digest='0'*64,target=target);self.assertRaises(ValueError,update.prepare_install,archive,p/'stages',expected_version='100.0.0',digest=h,target=target)
            archive,h=self.archive(p,True);self.assertRaises(ValueError,update.prepare_install,archive,p/'stages',digest=h,target=target);self.assertEqual(list(target.iterdir()),[])
    def test_native_source_imports(self):
        root=Path(__file__).resolve().parents[1]/'rkt_client'
        for n in ('qt_forms.py','form_bindings.py','review_ui.py'):self.assertFalse((root/n).exists())
        for n in ('qt_workspace.py','controller.py','ux.py','native_dialogs.py','operator_dialogs.py','interaction.py'):
            s=(root/n).read_text(encoding='utf-8');self.assertNotIn('from .form_bindings',s);self.assertNotIn('qt_forms',s);self.assertNotIn('import tkinter',s)
    @unittest.skipUnless(importlib.util.find_spec('PySide6'),'Qt runtime unavailable')
    def test_virtual_timeline(self):
        os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
        from PySide6 import QtCore as C,QtWidgets as W
        from rkt_client.live_feed import Timeline
        app=W.QApplication.instance() or W.QApplication([]);m=Timeline();first=m.append(kind='action',title='tool',text='running');live=m.append(kind='stream',title='stream',text='part')
        for i in range(5000):m.append(kind='assistant',title='Answer',text=str(i))
        self.assertEqual(m.rowCount(),5002);self.assertIs(m.rows[-1],live);events=[];m.dataChanged.connect(lambda a,b,*_:events.append((a.row(),b.row())));m.change(first,text='done');self.assertEqual(events,[(0,0)]);m.remove(live);self.assertEqual(m.rowCount(),5001)
