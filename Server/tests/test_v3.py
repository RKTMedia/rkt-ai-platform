import unittest,tempfile,subprocess,shutil
from pathlib import Path
from unittest.mock import patch,Mock
import test_desktop
from rkt_control.compute import model_config

class V3Model(unittest.TestCase):
    def test_model_selection_does_not_change_config(self):
        rt=Mock();cfg={'backend':{'kind':'ollama','model':'default','vision':True,'tokenizer_path':'default-tokenizer'}};rt.cfg.return_value=cfg
        with patch('rkt_control.operations.model_catalog',return_value={'models':[{'id':'chosen','capabilities':['completion']}]}) :
            result=model_config(rt,'chosen');self.assertEqual(result['backend']['model'],'chosen');self.assertFalse(result['backend']['vision']);self.assertEqual(result['backend']['tokenizer_path'],'');self.assertEqual(cfg['backend']['model'],'default');self.assertTrue(cfg['backend']['vision']);self.assertRaises(ValueError,model_config,rt,'unknown')

class V3Git(unittest.TestCase):
    setUp=test_desktop.DesktopTests.setUp;tearDown=test_desktop.DesktopTests.tearDown;call=test_desktop.DesktopTests.call;err=test_desktop.DesktopTests.err;create=test_desktop.DesktopTests.create
    @unittest.skipUnless(shutil.which('git'),'git unavailable')
    def test_remote_git_permission_and_change(self):
        p=self.root/'repo';p.mkdir();self.rt.settings['allow_project_roots']=[str(p)];g=lambda *a:subprocess.check_output(['git',*a],cwd=p,stderr=subprocess.DEVNULL);g('init');g('config','user.name','Test');g('config','user.email','developer@example.invalid');f=p/'a.txt';f.write_text('old\n');g('add','.');g('commit','-m','initial');f.write_text('new\n');cid=self.create(project=str(p),permissions='workspace')['id'];route='/desktop/v1/chats/'+cid+'/git';data=self.call(route);self.assertEqual(len(data['hunks']),1);h=data['hunks'][0]['id'];body={'kind':'worktree','id':h,'action':'stage'};self.err(400,route,body,self.b);r=self.create(project=str(p),permissions='readonly')['id'];self.err(400,'/desktop/v1/chats/'+r+'/git',body);self.call(route,body);self.assertIn(b'+new',g('diff','--cached'));self.assertEqual(self.call(route)['hunks'],[])
