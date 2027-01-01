"""Build Windows online installers from committed public files only."""
from pathlib import Path
import hashlib, io, os, re, subprocess, zipfile

root = Path(__file__).resolve().parents[1]
os.chdir(root)
out = root / 'dist'
out.mkdir(exist_ok=True)
compiler = Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
snapshot = zipfile.ZipFile(io.BytesIO(subprocess.check_output(['git','archive','--format=zip','HEAD'])))
paths = snapshot.namelist()
if 'THIRD_PARTY_NOTICES.md' not in paths or '.gitlab-ci.yml' in paths:
    raise SystemExit('Build from public checkout only')
def read(name):
    return snapshot.read(name)

def allowed(name):
    if name in ('VERSION','Install.ps1','Start-Control.cmd','Start-Client.cmd','Start-RktAgent.cmd',
                'prompts/system.md','config.example.json','config/default.json','config/local.example.json',
                'professional.example.json','rkt_client/rkt-ai.ico','README.md'):
        return True
    if re.fullmatch(r'(requirements(-[a-z]+)?\.txt|[\w-]+\.ps1)',name):
        return True
    return bool(re.fullmatch(r'(rkt_client|rkt_qt|rkt_control|rkt_agent|integration|scripts)/[\w/-]+\.(py|ps1|vbs)',name))

checks = []
for part, prefix in [('Client','Client/'),('Server','Server/'),('Agent','Server/Agent/')]:
    version = read(prefix+'VERSION').decode('utf-8-sig').strip()
    assert re.fullmatch(r'\d+\.\d+\.\d+',version)
    name = 'RKT-AI-'+part+'-'+version+'-Setup'
    payload = out/(name+'.zip')
    exe = out/(name+'.exe')
    with zipfile.ZipFile(payload,'w',zipfile.ZIP_DEFLATED) as z:
        for path in paths:
            if not path.startswith(prefix): continue
            rel = path[len(prefix):]
            if not allowed(rel.removeprefix('Agent/') if part=='Server' else rel): continue
            data = read(path)
            if re.search(rb'(?i)-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|github_pat_|glpat-[a-z0-9_-]+|gh[pousr]_[a-z0-9]{25}|[a-z]:[\\/]+(?:users|tools)[\\/]+|[\w.%+-]+@[\w.-]+\.[a-z]{2,}',data):
                raise ValueError('Private marker in '+path)
            z.writestr(rel,data)
        for doc in ('LICENSE','THIRD_PARTY_NOTICES.md'): z.writestr(doc,read(doc))
    with zipfile.ZipFile(payload) as z:
        assert not z.testzip() and 'Install.ps1' in z.namelist()
        print(name,len(z.namelist()),'files',flush=True)
    subprocess.run([str(compiler),'/nologo','/optimize+','/debug-','/r:System.IO.Compression.dll',
                    '/resource:'+str(payload)+',payload','/out:'+str(exe),str(root/'packaging'/'WindowsSetup.cs')],check=True)
    checks.append(hashlib.sha256(exe.read_bytes()).hexdigest()+'  '+exe.name)
    payload.unlink()
(out/'SHA256SUMS.txt').write_text('\n'.join(checks)+'\n',encoding='ascii')
