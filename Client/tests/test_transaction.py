import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch,Mock
from rkt_client import upgrade_engine as engine
from rkt_client.compute import Managed
from rkt_client.api import ApiError


class InstallTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        (self.root/'a').write_bytes(b'old')
        (self.root/'data').mkdir()
        (self.root/'data/user').write_bytes(b'untouched')
        self.rows=[('a',b'old',b'new'),('b',None,b'new')]

    def test_client_version_matches_installation(self):
        import rkt_client
        self.assertEqual(rkt_client.__version__,(Path(rkt_client.__file__).resolve().parents[1]/'VERSION').read_text().strip())

    @unittest.skipUnless(os.name=='nt','Windows sharing semantics')
    def test_windows_open_handle_rollback(self):
        target=self.root/'b'
        target.write_bytes(b'original')
        with target.open('rb') as handle:
            with self.assertRaises(PermissionError):
                engine.install_files(self.root,[self.rows[0],('b',b'original',b'updated')])
            self.assertEqual(handle.read(),b'original')
        self.assertEqual((self.root/'a').read_bytes(),b'old')
        self.assertFalse((self.root/'.rkt-transaction').exists())

    def test_disk_full_does_not_allocate_another_backup(self):
        import errno
        write=engine._replace
        exhausted=False
        def constrained(dest,data):
            nonlocal exhausted
            if dest==self.root/'b':exhausted=True
            if exhausted:raise OSError(errno.ENOSPC,'full')
            write(dest,data)
        with patch.object(engine,'_replace',side_effect=constrained):
            with self.assertRaises(OSError) as exc:engine.install_files(self.root,self.rows)
        self.assertEqual(exc.exception.errno,errno.ENOSPC)
        self.assertEqual((self.root/'a').read_bytes(),b'old')
        self.assertFalse((self.root/'.rkt-transaction').exists())
        self.assertEqual((self.root/'data/user').read_bytes(),b'untouched')

    def test_unknown_version_cannot_silently_survive_source_update(self):
        import json,zipfile
        bundle=self.root/'fixture'
        (bundle/'Client').mkdir(parents=True)
        (bundle/'upgrade').mkdir()
        (bundle/'Client/VERSION').write_bytes(b'3.6.49')
        new=engine.digest(b'3.6.49')
        spec={'Client':{'VERSION':{'release':new,'bases':[new]}}}
        (bundle/'upgrade/manifest.json').write_text(json.dumps(spec))
        with zipfile.ZipFile(bundle/'upgrade/baselines.zip','w') as archive:
            archive.writestr(new,b'3.6.49')
        (self.root/'VERSION').write_bytes(b'3.6.50')
        plan=engine.update('Client',self.root,True,bundle)
        self.assertEqual(plan['conflicts'],['VERSION'])
        self.assertFalse(plan['applied'])
        self.assertEqual((self.root/'VERSION').read_bytes(),b'3.6.50')

    def test_locked_second_file(self):
        replace=os.replace
        def fail(src,dst):
            if dst==self.root/'b':raise PermissionError('locked')
            replace(src,dst)
        with patch.object(engine.os,'replace',side_effect=fail):
            with self.assertRaises(PermissionError):engine.install_files(self.root,self.rows)
        self.assertEqual((self.root/'a').read_bytes(),b'old')
        self.assertFalse((self.root/'b').exists())
        self.assertFalse((self.root/'.rkt-transaction').exists())
        self.assertEqual((self.root/'data/user').read_bytes(),b'untouched')

    def test_crash_recover_preserves_local_edits(self):
        code="""import os,sys
from pathlib import Path
from rkt_client import upgrade_engine as u
root=Path(sys.argv[1])
replace=os.replace
def stop(src,dst):
    if dst==root/'b':os._exit(47)
    replace(src,dst)
os.replace=stop
u.install_files(root,[('a',b'old',b'new'),('b',None,b'new')])"""
        result=subprocess.run([sys.executable,'-B','-c',code,str(self.root)],
                              cwd=Path(__file__).resolve().parents[1],timeout=15)
        self.assertEqual(result.returncode,47)
        self.assertEqual((self.root/'a').read_bytes(),b'new')
        (self.root/'a').write_bytes(b'edited')
        with self.assertRaises(RuntimeError):engine.recover_files(self.root)
        self.assertEqual((self.root/'a').read_bytes(),b'edited')
        (self.root/'a').write_bytes(b'new')
        self.assertTrue(engine.recover_files(self.root))
        self.assertFalse(engine.recover_files(self.root))
        self.assertEqual((self.root/'a').read_bytes(),b'old')

    def test_supervisor_recovers_after_scope_or_capability_change(self):
        m=Managed({'address':'https://example.invalid'},'test')
        m.api.call=Mock(side_effect=[ApiError(403,'denied'),ApiError(404,'missing'),{'available':True}])
        for reason in ('forbidden','unsupported'):
            self.assertIsNone(m.review({'trigger':'observe'}))
            self.assertEqual(m.supervisor_unavailable,reason)
        self.assertTrue(m.review({'trigger':'observe'})['available'])
        self.assertIsNone(m.supervisor_unavailable)
