"""Bounded, resumable media uploads. Only committed files become job inputs."""
import base64, hashlib, os, re, shutil, threading, time
from pathlib import Path
from .service import atomic,read

CHUNK=2*1024*1024
EXT={'.png','.jpg','.jpeg','.webp','.wav','.mp3','.mp4','.flac','.m4a','.ogg','.srt','.txt','.mov','.mkv','.webm','.aac','.avi'}
LOCK=threading.RLock()

def valid_name(name):
    if not isinstance(name,str) or not re.fullmatch(r'[\w .()-]{1,160}',name) or name.startswith('.') or name.endswith(('.',' ')) or Path(name).suffix.lower() not in EXT:raise ValueError('Unsupported attachment')
    if name.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*[f'COM{i}' for i in range(1,10)],*[f'LPT{i}' for i in range(1,10)]}:raise ValueError('Reserved filename')
    return name

def limit(settings):return min(1024,max(10,int(settings.get('media_upload_mib',256))))*1024*1024

def handle(root,owner,settings,action,data):
    base=root/'desktop-media-staging'/owner; dest=root/'desktop-media-input'/owner
    base.mkdir(parents=True,exist_ok=True);dest.mkdir(parents=True,exist_ok=True)
    with LOCK:
        if action=='begin':
            name=valid_name(data.get('name')); size=data.get('size'); digest=data.get('sha256'); ident=data.get('id')
            if type(size) is not int or not 0<size<=limit(settings) or not isinstance(digest,str) or not re.fullmatch('[0-9a-f]{64}',digest):raise ValueError('Invalid upload size or SHA256')
            if not isinstance(ident,str) or not re.fullmatch('[0-9a-f]{32}',ident):raise ValueError('Invalid upload ID')
            folder=base/ident;meta=folder/'meta.json';partial=folder/'data.part';expected={'name':name,'size':size,'sha256':digest}
            if (dest/ident).exists():
                p=dest/ident/name
                if p.is_file() and p.stat().st_size==size and digest_file(p)==digest:
                    if folder.exists():shutil.rmtree(folder)
                    return {'id':ident,'offset':size,'complete':True}
                raise ValueError('Upload ID already committed')
            elif folder.exists():
                # Interrupted initialization before metadata was saved cannot contain accepted chunks.
                if not meta.exists() and (not partial.exists() or partial.stat().st_size==0):
                    partial.touch();atomic(meta,expected)
                if read(meta)!=expected:raise ValueError('Upload ID already used for different content')
            else:
                # Clean only incomplete, expired uploads; committed job inputs are never removed here.
                for old in base.iterdir():
                    if old.is_dir() and time.time()-old.stat().st_mtime>86400:shutil.rmtree(old)
                active=list(base.glob('*/meta.json'))
                if len(active)>=4:raise ValueError('At most four incomplete uploads per device')
                reserved=sum(read(p)['size']-(p.parent/'data.part').stat().st_size for p in active)
                if shutil.disk_usage(base).free < size+reserved+64*1024*1024:raise ValueError('Insufficient disk space')
                folder.mkdir();partial.touch();atomic(meta,expected)
            os.utime(folder,None)
            return {'id':ident,'offset':partial.stat().st_size,'complete':False}
        ident=data.get('id')
        if not isinstance(ident,str) or not re.fullmatch('[0-9a-f]{32}',ident):raise ValueError('Invalid upload ID')
        folder=base/ident;partial=folder/'data.part';meta=folder/'meta.json'
        if not folder.is_dir() or (dest/ident).exists():
            files=list((dest/ident).glob('*'))
            if action=='finish' and len(files)==1 and files[0].is_file():return {'id':ident,'name':files[0].name}
            raise ValueError('Unknown incomplete upload')
        spec=read(meta);offset=partial.stat().st_size
        if action=='cancel':
            shutil.rmtree(base/(ident+'.ready'),ignore_errors=True);shutil.rmtree(folder);return {'cancelled':True}
        if action=='chunk':
            pos=data.get('offset');b=base64.b64decode(data.get('data',''),validate=True)
            if type(pos) is not int or pos<0 or not 0<len(b)<=CHUNK or pos+len(b)>spec['size']:raise ValueError('Invalid chunk')
            if pos<offset:
                with partial.open('rb') as f:f.seek(pos); existing=f.read(len(b))
                if existing!=b:raise ValueError('Conflicting retry')
            elif pos==offset:
                if shutil.disk_usage(base).free<len(b)+64*1024*1024:raise ValueError('Insufficient disk space')
                with partial.open('ab') as f:f.write(b);f.flush()
            else:raise ValueError('Unexpected chunk offset')
            os.utime(folder,None)
            return {'offset':partial.stat().st_size}
        if action=='finish':
            if offset!=spec['size'] or digest_file(partial)!=spec['sha256']:raise ValueError('Incomplete upload or checksum mismatch')
            # Atomic publication of entire directory on same filesystem; no partially visible input.
            ready=base/(ident+'.ready');ready.mkdir(exist_ok=True)
            target=ready/spec['name']
            # Re-create any link left by an interrupted publication.
            target.unlink(missing_ok=True);os.link(partial,target)
            ready.replace(dest/ident);shutil.rmtree(folder)
            return {'id':ident,'name':spec['name']}
        raise ValueError('Unknown upload operation')

def digest_file(p):
    h=hashlib.sha256()
    with p.open('rb') as f:
        for b in iter(lambda:f.read(CHUNK),b''):h.update(b)
    return h.hexdigest()
