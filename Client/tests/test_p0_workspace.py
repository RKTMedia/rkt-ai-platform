import tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from rkt_client.store import Store,Session
from rkt_client.local import LocalTools

class P0Workspace(unittest.TestCase):
    def test_memory_between_chats_not_between_spaces(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'RKT').mkdir();(root/'external environment').mkdir();store=Store(root/'db'/'workspace.sqlite3')
            try:
                a=store.create_space('RKT',root/'RKT','RKT',['rkt']);b=store.create_space('external environment',root/'external environment','external environment',['external environment']);c=store.create_chat(a['id'],'old','professional','workspace',8192);c['task_memory']=[{'id':'one','goal':'RKT billing'}];store.save_chat(c)
                d=store.create_chat(a['id'],'new','professional','workspace',8192,limits={'steps':5,'seconds':120});e=store.create_chat(b['id'],'new','professional','workspace',8192)
                self.assertEqual(Session(store,d['id']).memory_sources()[0]['goal'],'RKT billing');self.assertEqual(Session(store,e['id']).memory_sources(),[]);self.assertEqual(d['limits'],{'steps':5,'seconds':120})
            finally:store.close()
    def test_exact_trust_does_not_bypass_confirm_or_readonly(self):
        with tempfile.TemporaryDirectory() as tmp:
            rules=[{'cwd':tmp,'command':'Get-Date; Get-Service','enabled':True}]
            with patch('rkt_client.local.run_process',return_value='exit=0\nOK') as run:
                t=LocalTools(tmp,'workspace',lambda *_:False,trusted=rules);self.assertIn('OK',t.run('run_powershell',{'command':'Get-Date; Get-Service'}))
                with self.assertRaises(PermissionError):t.run('run_powershell',{'command':'Get-Date; Get-Service; Get-Process'})
                for perm in ('confirm','readonly'):
                    with self.assertRaises(PermissionError):LocalTools(tmp,perm,lambda *_:False,trusted=rules).run('run_powershell',{'command':'Get-Date; Get-Service'})
                self.assertEqual(run.call_count,1)
    def test_remote_memory_mirrored_idempotently(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'RKT').mkdir();store=Store(root/'db'/'workspace.sqlite3')
            try:
                a=store.create_space('RKT',root/'RKT','RKT',['rkt']);c=store.create_chat(a['id'],'remote','professional','workspace',8192,compute='rkt',execution='server');snap={'cursor':1,'events':[{'kind':'task_memory','memory':{'id':'abc','goal':'remote billing','at':1}}],'turns':[]}
                store.sync_remote(c['id'],snap);store.sync_remote(c['id'],snap)
                d=store.create_chat(a['id'],'next','professional','workspace',8192);items=Session(store,d['id']).memory_sources();self.assertEqual(len(items),1);self.assertEqual(items[0]['source_compute'],'rkt');self.assertEqual(items[0]['goal'],'remote billing')
            finally:store.close()
if __name__=='__main__':unittest.main()
