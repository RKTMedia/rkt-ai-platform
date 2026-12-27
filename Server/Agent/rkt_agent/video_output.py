"""CPU delivery conversion. Wan generates at 16 fps; output fps is not frame count."""
import os, subprocess, uuid
from pathlib import Path
from .media_dimensions import positive, delivery

def settings(args):
    resolution=args.get('resolution',720); fps=args.get('fps',30)
    positive(resolution, 'resolution')
    positive(fps, 'fps')
    delivery(args, video=True)
    return resolution,fps

def filters(args,width,height):
    resolution,fps=settings(args)
    w,h=delivery(args, video=True)
    pix='yuv420p' if w%2==0 and h%2==0 else 'yuv444p'
    return f'fps={fps},scale={w}:{h}:force_original_aspect_ratio=decrease:flags=bicubic,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format={pix}'

def finalize(c,path,args,width,height):
    from .av import executable
    path=Path(path); tmp=path.with_name(path.stem+'-'+uuid.uuid4().hex+'.tmp.mp4')
    try:
        subprocess.run([executable(c),'-nostdin','-v','error','-y','-i',str(path),'-vf',filters(args,width,height),
                        '-an','-c:v','libx264','-preset','veryfast','-crf','20','-movflags','+faststart',str(tmp)],
                       check=True,timeout=1800,capture_output=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if not tmp.is_file() or not tmp.stat().st_size:raise RuntimeError('No converted video')
        os.replace(tmp,path)
    finally:tmp.unlink(missing_ok=True)
