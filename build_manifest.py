"""Build update manifest from actual earlier distributions. Usage: build_manifest.py BASE..."""
from pathlib import Path
import os
import sys,json,re,zipfile
from update_platform import ROOT,digest
SKIP={'runtime','__pycache__','.pytest_cache','.venv','.git','.secrets','.ssh','.aws','.gnupg','.env','credentials','secrets','work','works','data','sessions','node_modules','logs'}
SENSITIVE_NAME=re.compile(r'(?:^|[_.-])(?:credentials?|secrets?|passwords?|tokens?|private[_-]?key)(?:[_.-]|$)',re.I)
SENSITIVE_SUFFIX={'.pem','.key','.pfx','.p12','.kdbx','.ppk','.clixml','.rdp','.secret','.token'}

def excluded(root,rel,file):
    parts=tuple(x.casefold() for x in rel.parts);name=file.name.casefold()
    return (set(parts)&SKIP or file.suffix.casefold() in SENSITIVE_SUFFIX or
            name.startswith('.env.') or name in ('.env','local.json','config.json','settings.json','devices.json') or
            bool(SENSITIVE_NAME.search(name)) or file.suffix in ('.pyc','.sqlite3','.db','.log'))

def collect(root,component):
    p=root/('Server/Agent' if component=='Agent' else component)
    # Also accept an installed component directory as a baseline, not only a
    # platform checkout containing Client/, Server/ or Server/Agent/.
    if not p.exists():
        marker={'Client':'rkt_client','Server':'rkt_control','Agent':'rkt_agent'}[component]
        if (root/marker).is_dir():p=root
    if not p.exists():return {}
    result={}
    for current,dirs,files in os.walk(p,topdown=True,followlinks=False):
        base=Path(current)
        dirs[:]=[name for name in sorted(dirs)
                 if name.casefold() not in SKIP and not name.casefold().startswith('.env')
                 and not SENSITIVE_NAME.search(name)
                 and not (base/name).is_symlink()
                 and not getattr(base/name,'is_junction',lambda:False)()]
        for name in sorted(files):
            f=base/name
            if f.is_symlink() or getattr(f,'is_junction',lambda:False)():continue
            rel=f.relative_to(p)
            # The authentication module is code, not a device token store.
            # Do not archive arbitrary local variants from installed baselines.
            if component=='Server' and rel.as_posix()=='rkt_control/tokens.py':
                canonical=ROOT/'Server'/rel
                if f.read_bytes()!=canonical.read_bytes():continue
            elif excluded(p,rel,f):continue
            result[rel.as_posix()]=f.read_bytes()
    return result

def main():
    bases=[Path(x) for x in sys.argv[1:]];manifest={};blobs={}
    previous=ROOT/'upgrade/manifest.json';old_manifest=json.loads(previous.read_text(encoding='utf-8')) if previous.exists() else {}
    archive_path=ROOT/'upgrade/baselines.zip'
    old_blobs={}
    if archive_path.exists():
        with zipfile.ZipFile(archive_path) as z:old_blobs={key:z.read(key) for key in z.namelist()}
    for component in ('Client','Server','Agent'):
        dest=collect(ROOT,component);old=[collect(x,component) for x in bases];rows={}
        for rel,data in sorted(dest.items()):
            candidates={digest(m[rel]):m[rel] for m in old if rel in m};candidates.update((digest(old_blobs[key]),old_blobs[key]) for key in old_manifest.get(component,{}).get(rel,{}).get('bases',[]) if key in old_blobs);blobs.update(candidates);rows[rel]={'release':digest(data),'bases':sorted(candidates)}
        manifest[component]=rows
    out=ROOT/'upgrade';out.mkdir(exist_ok=True);(out/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    with zipfile.ZipFile(out/'baselines.zip','w',zipfile.ZIP_DEFLATED) as z:
        for key,value in sorted(blobs.items()):z.writestr(key,value)
    print({k:len(v) for k,v in manifest.items()},'baseline blobs',len(blobs))
if __name__=='__main__':main()
