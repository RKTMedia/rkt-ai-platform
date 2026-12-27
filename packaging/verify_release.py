"""Verify component digests, test offline installation and package allowlisted sources."""
import json
from pathlib import Path
import sys
import tempfile
import zipfile

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from update_platform import digest, update

files = {'update_platform.py', 'upgrade/manifest.json', 'upgrade/baselines.zip',
         'packaging/Invoke-ComputeUpdate.ps1'}
with zipfile.ZipFile(root / 'upgrade/baselines.zip') as archive:
    for key in archive.namelist():
        if digest(archive.read(key)) != key:
            raise ValueError('Bad baseline digest')
manifest = json.loads((root / 'upgrade/manifest.json').read_text(encoding='utf8'))
for component in ('Server', 'Agent', 'Client'):
    prefix = 'Server/Agent' if component == 'Agent' else component
    for name, spec in manifest[component].items():
        rel = prefix + '/' + name
        if digest((root / rel).read_bytes()) != spec['release']:
            raise ValueError(rel)
        files.add(rel)
    with tempfile.TemporaryDirectory() as temp:
        target = Path(temp) / component
        if not update(component, target, True, root)['applied']:
            raise RuntimeError(component)
        plan = update(component, target, False, root)
        if plan['conflicts'] or plan['changed']:
            raise ValueError(component)
        print(component, len(plan['unchanged']))
if '--package' in sys.argv:
    with zipfile.ZipFile('RKT-AI.zip', 'w', zipfile.ZIP_DEFLATED) as out:
        for name in sorted(files):
            out.write(root / name, name)
