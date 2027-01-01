"""Local project operations that need no shell or elevated privileges."""
import hashlib
import fnmatch
import os
import re
import stat
import tempfile
import zipfile
import shutil
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

TOKEN = re.compile(r"""'([^']*)'|"([^"]*)"|([^\s'"|]+)|(\|)""")
READ_OPTIONS = {
    'get-childitem': {'force','file','directory','name','recurse','depth','filter'},
    'get-item': {'force'},
    'get-itemproperty': set(),
    'get-itempropertyvalue': {'name'},
    'resolve-path': set(),
    'split-path': {'parent','leaf'},
    'join-path': {'childpath'},
    'import-csv': {'delimiter'},
    'get-content': {'raw','totalcount','head','tail'},
    'get-filehash': {'algorithm'},
    'test-path': {'pathtype'},
    'get-location': set(),
    'get-date': set(),
    'get-psdrive': {'psprovider','name'},
    'write-output': set(),
    'expand-archive': {'destinationpath'},
    'remove-item': {'recurse','force'},
    'move-item': {'destination'},
    'copy-item': {'destination','recurse'},
}
ALIASES={'dir':'get-childitem','ls':'get-childitem','gci':'get-childitem','type':'get-content',
         'cat':'get-content','gc':'get-content','pwd':'get-location','echo':'write-output'}


def project_command(tools, command):
    """Translate a deliberately small, literal syntax. Never execute it as PowerShell."""
    if any(c in command for c in ('\r','\n',';','`','$','&','>','<','{','}')):
        return None
    words=[next(x for x in m.groups() if x is not None) for m in TOKEN.finditer(command)]
    if not words or ''.join(command.split()).count('|')!=words.count('|'):
        return None
    if command.count('"')%2 or command.count("'")%2:
        return None
    selection=[]
    if '|' in words:
        at=words.index('|'); words,selection=words[:at],words[at+1:]
        if not words or not selection or selection[0].lower()!='select-object':
            return None
        selection=selection[1:]
        if any(not re.fullmatch(r'(?i)name|length|fullname|mode|lastwritetime|-first|[0-9]+|,',part)
               for part in re.split(r'[, ]+', ' '.join(selection)) if part):
            return None
    op=words.pop(0).lower()
    op=ALIASES.get(op,op)
    if op not in READ_OPTIONS:
        return None
    options={}; source=None
    while words:
        word=words.pop(0);key=word.lower().removeprefix('-')
        if word.startswith('-'):
            if key not in READ_OPTIONS[op] and key not in ('path','literalpath','erroraction'):
                return None
            if key in options:
                return None
            if key in ('force','file','directory','raw','recurse','parent','leaf') or (key=='name' and op=='get-childitem'):
                options[key]=True
                continue
            if not words or words[0].startswith('-'):
                return None
            value=words.pop(0)
            if key not in ('path','literalpath'):
                options[key]=value
                continue
        else:
            value=word
        if source is not None:
            return None
        source=value
    if op in ('get-date','get-location'):
        return (datetime.now().astimezone().isoformat() if op=='get-date' else str(tools.root)) if source is None and not selection else None
    if op=='write-output':
        return source if source is not None and not selection else None
    if op=='get-psdrive':
        if tools.project_only:
            raise PermissionError('Host drive inspection is unavailable in project-only mode')
        from shutil import disk_usage
        if source is not None or selection or options.get('psprovider','filesystem').lower()!='filesystem':
            return None
        rows=[]
        for root in getattr(os,'listdrives',lambda:[tools.root.anchor])():
            if options.get('name') and root[0].lower()!=options['name'].lower():
                continue
            try:
                used,free=disk_usage(root)[1:]
            except OSError:
                continue
            rows.append(f'{root}  Used {used/1024**3:.2f} GiB  Free {free/1024**3:.2f} GiB')
        return '\n'.join(rows) or 'No matching filesystem drives'
    if source and source.startswith('\\\\') and not tools.project_only:
        return None
    if source and any(c in source for c in ('*','?','[',']','\x00')):
        return None
    if op=='expand-archive':
        if selection or not source or not options.get('destinationpath'):
            return None
        return extract_zip(tools,source,options['destinationpath'])
    if op in ('remove-item','move-item','copy-item'):
        if selection or not source or (op!='remove-item' and not options.get('destination')):
            return None
        operation={'remove-item':'delete_path','move-item':'move_path','copy-item':'copy_path'}[op]
        return project_mutation(tools,operation,source,options.get('destination'),bool(options.get('recurse')))
    p=tools.path(source or '.')
    if op=='test-path':
        kind=options.get('pathtype','any').lower()
        return str({'any':p.exists,'leaf':p.is_file,'container':p.is_dir}[kind]()) if kind in ('any','leaf','container') else None
    if op=='resolve-path':
        return str(p.resolve(strict=True)) if not selection else None
    if op=='split-path':
        return (p.name if options.get('leaf') else str(tools.path(str(p.parent)))) if not selection else None
    if op=='join-path':
        child=options.get('childpath')
        return str(tools.path(str(p/child))) if child and not selection else None
    if op in ('get-itemproperty','get-itempropertyvalue'):
        values={'name':p.name,'fullname':str(p),'length':p.stat().st_size,
                'lastwritetime':datetime.fromtimestamp(p.stat().st_mtime).isoformat()}
        key=options.get('name','').lower()
        if selection or op=='get-itempropertyvalue' and key not in values:
            return None
        return str(values[key]) if key else '\n'.join(f'{k}: {v}' for k,v in values.items())
    if op=='import-csv':
        import csv
        from itertools import islice
        delimiter=options.get('delimiter',',')
        if selection or len(delimiter)!=1 or p.stat().st_size>8*1024*1024:
            return None
        with p.open(encoding='utf-8-sig',errors='replace',newline='') as csv_file:
            rows=list(islice(csv.DictReader(csv_file,delimiter=delimiter),100))
        return '\n'.join(str(row) for row in rows)[:12000]
    if op=='get-content':
        if selection or not p.is_file():
            return None
        if p.stat().st_size>8*1024*1024:
            raise ValueError('File exceeds 8 MiB')
        data=p.read_text(encoding='utf-8-sig',errors='replace')
        for key in ('totalcount','head','tail'):
            if key in options:
                count=int(options[key])
                if count<0:
                    return None
                lines=data.splitlines()
                data='\n'.join((lines[-count:] if count else []) if key=='tail' else lines[:count])
                break
        return data[:12000]
    if op=='get-filehash':
        if selection or options.get('algorithm','sha256').lower()!='sha256':
            return None
        digest=hashlib.sha256()
        with p.open('rb') as f:
            for block in iter(lambda:f.read(1024*1024),b''):
                if tools.stopped():
                    raise KeyboardInterrupt('Stopped while hashing')
                digest.update(block)
        return f'{digest.hexdigest()}  {p.name}'
    def visible_entries(directory):
        depth=max(0,min(8,int(options.get('depth',8 if options.get('recurse') else 0))))
        for base,dirs,files in os.walk(directory,followlinks=False):
            folder=Path(base)
            allowed=[]
            for name in sorted(dirs):
                try:
                    allowed.append(tools.path(str(folder/name)).name)
                except (OSError,ValueError,PermissionError):
                    continue
            dirs[:]=allowed if len(folder.relative_to(directory).parts)<depth else []
            yield from (folder/name for name in [*allowed,*sorted(files)])
    entries=[p] if op=='get-item' or p.is_file() else visible_entries(p)
    fields=[x.lower() for x in re.split(r'[, ]+', ' '.join(selection)) if x and not x.startswith('-') and not x.isdecimal()]
    limit=300
    for i,word in enumerate(selection):
        if word.lower()=='-first' and i+1<len(selection) and selection[i+1].isdecimal():
            limit=min(limit,int(selection[i+1]))
    rows=[]
    for item in entries:
        if tools.stopped():
            raise KeyboardInterrupt('Stopped while listing files')
        if len(rows)>=limit:
            break
        try:
            checked=tools.path(str(item))
            if item.is_symlink() or getattr(item,'is_junction',lambda:False)():
                continue
            directory=checked.is_dir()
            if options.get('file') and directory or options.get('directory') and not directory:
                continue
            if not fnmatch.fnmatch(item.name,options.get('filter','*')):
                continue
            meta=checked.stat()
        except (OSError,ValueError,PermissionError):
            continue
        values={'name':item.name,'fullname':str(item),'length':str(meta.st_size) if not directory else '',
                'mode':'directory' if directory else 'file','lastwritetime':datetime.fromtimestamp(meta.st_mtime).isoformat()}
        rows.append(item.name if options.get('name') else '  '.join(values[x] for x in fields or ['mode','length','name']))
    return '\n'.join(rows)[:12000] or 'No items'


def extract_zip(tools, archive, destination):
    source,target=tools.path(archive),tools.path(destination)
    if source.suffix.lower()!='.zip' or not source.is_file() or target==tools.root:
        raise ValueError('Provide a project ZIP and a destination below the project root')
    if tools.permissions=='readonly':
        raise PermissionError('ReadOnly')
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise FileExistsError('Archive destination is not empty; choose a fresh project subdirectory')
    with zipfile.ZipFile(source) as bundle:
        files=bundle.infolist()
        if len(files)>120000 or sum(item.file_size for item in files)>8*1024**3:
            raise ValueError('Unpacked archive exceeds safe size or entry count')
        members=[];seen=set();skipped=0
        for item in files:
            path=PurePosixPath(item.orig_filename.replace('\\','/'))
            if (path.is_absolute() or not path.parts or '..' in path.parts or
                any(re.search(r'[<>:"|?*\x00-\x1f]',part) or part.endswith((' ','.'))
                    or PureWindowsPath(part).is_reserved() for part in path.parts)):
                raise ValueError('Archive contains an unsafe path')
            kind=stat.S_IFMT(item.external_attr>>16)
            if kind not in (0,stat.S_IFDIR,stat.S_IFREG) or item.flag_bits&1:
                raise ValueError('Archive contains a link, special or encrypted entry')
            try:
                tools.path(str(target.joinpath(*path.parts)))
            except PermissionError:
                skipped+=1
                continue
            key=path.as_posix().casefold()
            if key in seen:
                raise ValueError('Archive contains colliding paths')
            seen.add(key);members.append((item,path))
        tools.before_write(target)
        tools.check('file',f'Extract {source.name} into {target}')
        target.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.rkt-unpack-',dir=target.parent) as temp:
            payload=Path(temp)/'result';payload.mkdir()
            for item,path in members:
                if tools.stopped():
                    raise KeyboardInterrupt('Stopped during archive extraction')
                output=payload.joinpath(*path.parts)
                if item.is_dir() or stat.S_ISDIR(item.external_attr>>16):
                    output.mkdir(parents=True,exist_ok=True)
                    continue
                output.parent.mkdir(parents=True,exist_ok=True)
                with bundle.open(item) as src, output.open('xb') as dst:
                    for block in iter(lambda:src.read(1024*1024),b''):
                        if tools.stopped():
                            raise KeyboardInterrupt('Stopped during archive extraction')
                        dst.write(block)
            if target.exists():
                target.rmdir()
            os.rename(payload,target)
    return f'Extracted {len(members)} entries to {target.relative_to(tools.root)}; protected entries skipped: {skipped}'


def project_mutation(tools, operation, path, destination=None, recursive=False):
    """Operate on literal, validated project paths; never follow links."""
    if tools.permissions=='readonly':
        raise PermissionError('ReadOnly')
    source=tools.path(path)
    if source==tools.root:
        raise PermissionError('The project root itself cannot be moved, copied or deleted')
    if not source.exists():
        raise FileNotFoundError(source.name)
    target=tools.path(destination) if destination is not None else None
    if target is not None and (target.exists() or target==tools.root or target.is_relative_to(source)):
        raise FileExistsError('Destination must be new and outside the source subtree')
    paths=[source]
    if source.is_dir():
        if operation=='delete_path' and not recursive and next(source.iterdir(),None) is not None:
            raise ValueError('Deleting a non-empty directory requires recursive=true')
        for folder,dirs,files in os.walk(source,followlinks=False):
            if tools.stopped():
                raise KeyboardInterrupt('Stopped while checking project paths')
            for name in (*dirs,*files):
                paths.append(tools.path(str(Path(folder)/name)))
    tools.before_write(source)
    if target is not None:
        tools.before_write(target)
    tools.check('file',f'{operation}: {source.relative_to(tools.root)}' +
                (f' → {target.relative_to(tools.root)}' if target is not None else ''))
    if operation=='delete_path':
        for path in reversed(paths):
            if tools.stopped():
                raise KeyboardInterrupt('Stopped during deletion')
            current=tools.path(str(path))
            if current.is_dir():
                current.rmdir()
            else:
                current.unlink()
        return f'Deleted {source.relative_to(tools.root)} ({len(paths)} entries)'
    target.parent.mkdir(parents=True,exist_ok=True)
    if operation=='move_path':
        os.rename(tools.path(str(source)),tools.path(str(target)))
    elif source.is_dir():
        with tempfile.TemporaryDirectory(prefix='.rkt-copy-',dir=target.parent) as temp:
            payload=Path(temp)/'result'
            payload.mkdir()
            for path in paths[1:]:
                if tools.stopped():
                    raise KeyboardInterrupt('Stopped during copy')
                checked=tools.path(str(path))
                child=payload/path.relative_to(source)
                if checked.is_dir():
                    child.mkdir()
                else:
                    shutil.copy2(checked,child,follow_symlinks=False)
            os.rename(payload,tools.path(str(target)))
    else:
        with tempfile.TemporaryDirectory(prefix='.rkt-copy-',dir=target.parent) as temp:
            payload=Path(temp)/'result'
            shutil.copy2(tools.path(str(source)),payload,follow_symlinks=False)
            os.rename(payload,tools.path(str(target)))
    return f'{"Moved" if operation=="move_path" else "Copied"} {source.relative_to(tools.root)} → {target.relative_to(tools.root)}'
