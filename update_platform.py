"""Cumulative source-only update. Does not stop services or change runtime data.
Known shipped versions are matched by normalized bytes. Local source edits are
three-way merged using Git when possible; ambiguous/conflicting files remain intact.
"""
from __future__ import annotations
import argparse, hashlib, json, os, shutil, subprocess, tempfile, zipfile
from pathlib import Path
ROOT=Path(__file__).resolve().parent


def normalized(data):
    if b'\x00' not in data:
        return data.replace(b'\r\n',b'\n')
    return data


def digest(data):return hashlib.sha256(normalized(data)).hexdigest()


def safe_join(root,rel):
    parts=Path(rel).parts
    if not parts or Path(rel).is_absolute() or any(p in ('..','.') for p in parts) or '\\' in rel or ':' in rel:raise ValueError('Unsafe release path '+rel)
    path=root.joinpath(*parts)
    if not path.resolve().is_relative_to(root.resolve()):raise ValueError('Target path escapes installation: '+rel)
    return path


def merge(current,base,new):
    if not shutil.which('git') or any(b'\0' in x for x in (current,base,new)):return None
    with tempfile.TemporaryDirectory() as d:
        d=Path(d)
        for name,value in [('current',current),('base',base),('new',new)]: (d/name).write_bytes(normalized(value))
        p=subprocess.run(['git','merge-file','-p',str(d/'current'),str(d/'base'),str(d/'new')],capture_output=True,timeout=30)
        return p.stdout if p.returncode==0 else None


def _replace(dest,data):
    dest.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix='.rkt-update-',dir=dest.parent)
    try:
        with os.fdopen(fd,'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name,dest)
    finally:
        Path(name).unlink(missing_ok=True)


def _hash(value):
    return None if value is None else hashlib.sha256(value).hexdigest()


def _read(dest):
    return dest.read_bytes() if dest.exists() else None


def recover_files(target):
    """Run offline with the installer stopped. Never overwrite another editor."""
    target=Path(target).resolve()
    journal=safe_join(target,'.rkt-transaction')
    if not journal.exists():return False
    if journal.is_symlink() or getattr(journal,'is_junction',lambda:False)():
        raise ValueError('Unsafe transaction directory')
    if (journal/'format').read_bytes()!=b'rkt-source-v1':
        raise ValueError('Unrecognized rollback directory')
    if not (journal/'committed').exists() and (journal/'plan.json').exists():
        rows=json.loads((journal/'plan.json').read_text(encoding='utf8'))
        for index in reversed(range(len(rows))):
            rel,old,new=rows[index]
            dest=safe_join(target,rel)
            actual=_hash(_read(dest))
            if actual==old:continue
            if actual!=new:raise RuntimeError('Local change during rollback: '+rel)
            if old is None:
                dest.unlink()
            else:
                backup=safe_join(journal,str(index))
                if backup.is_symlink() or not backup.is_file():
                    raise RuntimeError('Invalid rollback entry: '+rel)
                data=backup.read_bytes()
                if _hash(data)!=old:raise RuntimeError('Invalid rollback data: '+rel)
                # Journal is on the installation volume. Reuse its verified
                # file instead of allocating another copy on a full disk.
                os.replace(backup,dest)
            if _hash(_read(dest))!=old:raise RuntimeError('Rollback verification failed: '+rel)
    shutil.rmtree(journal)
    return True


def install_files(target,staged):
    journal=safe_join(target,'.rkt-transaction')
    journal.mkdir(parents=True,exist_ok=False)
    try:
        _replace(journal/'format',b'rkt-source-v1')
    except BaseException:
        journal.rmdir()
        raise
    try:
        rows=[]
        for index,(rel,old,new) in enumerate(staged):
            if old is not None:_replace(journal/str(index),old)
            rows.append((rel,_hash(old),_hash(new)))
        _replace(journal/'plan.json',json.dumps(rows).encode())
        for rel,old,new in staged:
            dest=safe_join(target,rel)
            if _read(dest)!=old:raise RuntimeError('Local change during update: '+rel)
            _replace(dest,new)
            if _read(dest)!=new:raise RuntimeError('Update verification failed: '+rel)
        _replace(journal/'committed',b'1')
    except BaseException:
        recover_files(target)
        raise
    shutil.rmtree(journal)


def update(component,target,apply=False,root=ROOT):
    """Returns a plan; all conflicts are identified before writing any file."""
    root=Path(root);target=Path(target).resolve();component=str(component)
    if component not in ('Client','Server','Agent'):raise ValueError('Unknown component')
    src=root/('Server/Agent' if component=='Agent' else component)
    manifest=json.loads((root/'upgrade/manifest.json').read_text(encoding='utf-8'))[component]
    result={'component':component,'target':str(target),'changed':[],'unchanged':[],'conflicts':[],'applied':False}; staged=[]
    with zipfile.ZipFile(root/'upgrade/baselines.zip') as archive:
        for rel,spec in manifest.items():
            original=safe_join(src,rel);dest=safe_join(target,rel);new=original.read_bytes()
            if digest(new)!=spec['release']:raise ValueError('Release file integrity mismatch: '+rel)
            current=None
            if rel.split('/')[0].casefold() in ('.rkt-transaction','data','works','runtime','.venv','.git','.secrets'):
                raise ValueError('Protected update path: '+rel)
            if not dest.exists():value=new
            else:
                current=dest.read_bytes();h=digest(current)
                if h==spec['release']:result['unchanged'].append(rel);continue
                if h in spec['bases']:value=new
                elif rel=='VERSION':
                    # An unknown version must never be treated as a local source edit.
                    result['conflicts'].append(rel)
                    continue
                else:
                    candidates=set()
                    for old in spec['bases']:
                        if old==spec['release']:
                            candidates.add(normalized(current));continue
                        merged=merge(current,archive.read(old),new)
                        if merged is not None:candidates.add(merged)
                    if len(candidates)!=1:
                        result['conflicts'].append(rel);continue
                    value=candidates.pop()
                    if digest(value)==h:result['unchanged'].append(rel);continue
            staged.append((rel,current,value));result['changed'].append(rel)
    # No forced backups and no overwrite of divergent local changes.
    if apply and (target/'.rkt-transaction').exists():
        raise RuntimeError('Unfinished transaction: stop updater and recover before applying')
    if apply and not result['conflicts']:
        if staged:
            install_files(target,staged)
        result['applied']=True
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--component',required=True,choices=('Client','Server','Agent'));p.add_argument('--target',type=Path,required=True);actions=p.add_mutually_exclusive_group();actions.add_argument('--apply',action='store_true');actions.add_argument('--recover',action='store_true');args=p.parse_args()
    if args.recover:
        print(json.dumps({'recovered':recover_files(args.target)}))
        return 0
    result=update(args.component,args.target,args.apply);print(json.dumps(result,ensure_ascii=False,indent=2));return 2 if result['conflicts'] else 0
if __name__=='__main__':raise SystemExit(main())
