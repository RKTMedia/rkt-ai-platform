"""Read small GGUF header fields without loading model weights."""
import functools, re, struct
from pathlib import Path

def _string(f):
    n=struct.unpack('<Q',f.read(8))[0]
    if n>1024*1024:raise ValueError('GGUF string too large')
    return f.read(n).decode('utf-8')

def architecture(path):
    sizes={0:1,1:1,2:2,3:2,4:4,5:4,6:4,7:1,10:8,11:8,12:8}
    with path.open('rb') as f:
        if f.read(4)!=b'GGUF':return None
        version=struct.unpack('<I',f.read(4))[0]
        if version not in (2,3):return None
        _,count=struct.unpack('<QQ',f.read(16))
        for _ in range(min(count,256)):
            if f.tell()>1024*1024:return None
            key=_string(f);typ=struct.unpack('<I',f.read(4))[0]
            if typ==8:
                value=_string(f)
                if key=='general.architecture':return value
            elif typ in sizes:f.seek(sizes[typ],1)
            elif typ==9:
                elem,n=struct.unpack('<IQ',f.read(12))
                if elem not in sizes or n*sizes[elem]>1024*1024:return None
                f.seek(n*sizes[elem],1)
            else:return None
    return None

@functools.lru_cache(maxsize=64)
def _details(filename,stamp,size):
    p=Path(filename);out={'model_file':p.name}
    q=re.search(r'(?:^|[-_.])(MXFP\d|IQ\d(?:_[A-Z0-9]+)+|Q\d(?:_[A-Z0-9]+)+|BF16|F16|F32)(?=[-.]|$)',p.name,re.I)
    if q:out['quantization']=q.group(1).upper()
    try:
        arch=architecture(p)
        if arch:out['architecture']=arch
        shard=re.match(r'^(.*)-\d{5}-of-(\d{5})\.gguf$',p.name,re.I)
        if shard:
            count=int(shard.group(2))
            if 1<=count<=999:
                parts=[p.with_name(f'{shard.group(1)}-{i:05d}-of-{count:05d}.gguf') for i in range(1,count+1)]
                if all(x.is_file() for x in parts):out['size_bytes']=sum(x.stat().st_size for x in parts)
        else:out['size_bytes']=size
    except (OSError,ValueError,UnicodeError,struct.error):pass
    return out

def details(filename):
    try:
        p=Path(filename);st=p.stat()
        return dict(_details(str(p),st.st_mtime_ns,st.st_size))
    except (OSError,ValueError,TypeError):return {}
