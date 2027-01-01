import tempfile,unittest,threading
from pathlib import Path
from rkt_client.runs import Runs
from rkt_client.store import Store
class Concurrent(unittest.TestCase):
    def test_run_registry_isolation(self):
        r=Runs();a=r.begin('a');b=r.begin('b');self.assertRaises(RuntimeError,r.begin,'a');r.stop('a');self.assertTrue(a.is_set());self.assertFalse(b.is_set());r.end('a',a);self.assertTrue(r.active('b'));r.end('b',b);self.assertFalse(r.active())
    def test_chat_binding_mirror_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);(p/'root').mkdir();s=Store(p/'data'/'db');sp=s.create_space('RKT',p/'root','RKT',['a','b']);c=s.create_chat(sp['id'],'chat','professional','workspace',32768,compute='a',execution='server');c.update(remote_id='abc',remote_cursor=0,status='running');s.save_chat(c);s.sync_remote(c['id'],{'cursor':32,'events':[{'kind':'text','text':'hello'}],'turns':[{'id':'j','state':'running'}]});s.close();s=Store(p/'data'/'db');self.assertEqual(s.chat(c['id'])['status'],'running');self.assertEqual(s.chat(c['id'])['compute'],'a');s.sync_remote(c['id'],{'cursor':32,'events':[{'kind':'text','text':'hello'}],'turns':[{'id':'j','state':'done'}]});self.assertEqual(len(s.events(c['id'])),1);self.assertEqual(s.chat(c['id'])['status'],'done');s.close()
