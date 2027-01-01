import json,sys,tempfile,unittest
from pathlib import Path
from rkt_qt.registry import load,save,edit
class Registry(unittest.TestCase):
    def test_typed_update_and_concurrent_edit(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);project=root/'project';project.mkdir();path=root/'registry.json';data,rev=load(path);row={'owner':'one','root':str(project),'mcp':{'tool':{'custom':42}}};data['projects'].append(row);edit(row,'mcp','tool',{'transport':'stdio','argv':json.dumps([sys.executable,'-m','test']),'timeout':'30','tools':'["health"]'});self.assertEqual(row['mcp']['tool']['custom'],42);self.assertEqual(row['mcp']['tool']['timeout'],30);new=save(path,data,rev);self.assertNotEqual(new,rev);self.assertRaises(ValueError,save,path,data,rev);self.assertRaises(ValueError,edit,row,'mcp','bad',{'transport':'stdio','argv':'["relative"]'})
