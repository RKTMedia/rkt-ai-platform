import sys,tempfile,unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from build_manifest import collect


class ReleaseManifestTests(unittest.TestCase):
    def test_auth_source_but_not_token_files(self):
        import shutil
        module=Path('rkt_control/tokens.py')
        with tempfile.TemporaryDirectory() as tmp:
            package=Path(tmp)/'Server'
            (package/module).parent.mkdir(parents=True)
            shutil.copyfile(ROOT/'Server'/module,package/module)
            for name in ('tokens.json','tokens.py.bak','tokens.py','api.token'):
                (package/name).write_text('fixture')
            self.assertEqual(set(collect(Path(tmp),'Server')),{'rkt_control/tokens.py'})
            (package/module).write_text('local variant')
            self.assertFalse(collect(Path(tmp),'Server'))

    def test_baseline_collector_excludes_runtime_data_and_secret_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            package=Path(tmp)/'release'/'Client'
            (package/'rkt_client').mkdir(parents=True)
            (package/'rkt_client'/'main.py').write_text('pass',encoding='utf-8')
            (package/'README.md').write_text('docs',encoding='utf-8')
            for rel in ('.secrets/key.txt','.env','.env.local','credentials.json','router-private-key.pem',
                        'service.token','settings.json','config.json','devices.json','data/state.db','works/output.txt'):
                path=package/rel;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('fixture-only',encoding='utf-8')
            files=collect(Path(tmp)/'release','Client')
            self.assertEqual(set(files),{'README.md','rkt_client/main.py'})


if __name__=='__main__':unittest.main()
