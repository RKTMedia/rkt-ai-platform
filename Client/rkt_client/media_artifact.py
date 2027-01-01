"""Bounded metadata for an already authorized media result; never opens arbitrary paths."""
import struct
from pathlib import Path


def describe(path):
    p=Path(path)
    if not p.is_file():raise FileNotFoundError(p.name)
    result={'path':str(p),'name':p.name,'size_bytes':p.stat().st_size}
    with p.open('rb') as f:
        header=f.read(24)
    if header.startswith(b'\x89PNG\r\n\x1a\n') and len(header)>=24:
        result['width'],result['height']=struct.unpack('>II',header[16:24])
    else:
        try:
            from PIL import Image
            with Image.open(p) as im:result['width'],result['height']=im.size
        except (ImportError,OSError,ValueError):pass
    return result
