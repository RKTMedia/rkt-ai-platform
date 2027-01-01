import os, subprocess
from pathlib import Path
from .media import Media

def executable(c):
    configured=c['paths'].get('ffmpeg','ffmpeg')
    if configured=='ffmpeg' and os.name=='nt':
        root=Path('%PROGRAMDATA%\RKT AI/ffmpeg')
        if root.exists():
            found=next(root.rglob('ffmpeg.exe'),None)
            if found: return str(found)
    return configured

def edit(c,project,operation,source,other=None,start=0,duration=5):
    p=Path(source)
    if not p.is_file(): raise FileNotFoundError(p)
    out=Media(c).output(project,'edit'); target=out/'video.mp4'
    argv=[executable(c),'-nostdin','-v','error','-y']
    if operation=='trim':
        if not 0<=start<=86400 or not 0<duration<=3600: raise ValueError('Invalid times')
        argv+=['-ss',str(start),'-i',str(p),'-t',str(duration),'-c:v','libx264','-c:a','aac']
    elif operation=='voiceover':
        if not other or not Path(other).is_file(): raise ValueError('Audio file required')
        argv+=['-i',str(p),'-i',str(other),'-map','0:v:0','-map','1:a:0','-c:v','copy','-c:a','aac','-shortest']
    else: raise ValueError('Unsupported edit operation')
    argv+=['-movflags','+faststart',str(target)]
    subprocess.run(argv,check=True,timeout=1800,capture_output=True)
    if not target.is_file() or target.stat().st_size==0: raise RuntimeError('No video output')
    return str(target)
