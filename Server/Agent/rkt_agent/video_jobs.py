"""One video executor for agent, original factory job JSON and WebUI."""
import json, random, re, subprocess, time, uuid, shutil
from pathlib import Path
from .config import load,atomic,gpu_lock,ROOT
from .locking import fair_lease as lease
from .media import Media
from .residency import finish_media
from .wan import graph
from .av import executable
from .video_output import finalize, filters as output_filters, settings as video_settings
from .media_dimensions import delivery, sampling

def release(media):
    if not finish_media(media.c) and media.idle():
        try: media.api('/free',{'unload_models':True,'free_memory':True})
        except Exception as e: media.notify('ComfyUI release: '+str(e))

def text_job(spec_path):
    source=Path(spec_path); job=json.loads(source.read_text(encoding='utf-8-sig')); status=source.with_suffix('.status.json')
    c=load(); media=Media(c,print); done=[]; mode=job.get('mode','fast')
    try:
        for clip in job['clips']:
            name=clip['name']
            if not re.fullmatch(r'[\w.-]{1,120}',name) or name in ('.','..'): raise ValueError('Invalid clip name')
            atomic(status,{'state':'running','clip':name,'done':done}); t=time.monotonic()
            output=dict(job)
            if 'w' in job:output['width']=job['w']
            if 'h' in job:output['height']=job['h']
            video_settings(output);w,h=sampling(*delivery(output,video=True),video=True)
            g=graph(clip['prompt'],clip.get('neg',''),w,h,job.get('frames',81),clip.get('seed',random.randrange(2**32)),'video/'+name,quality=mode=='quality')
            with lease(gpu_lock(c),c['limits']['gpu_wait'],print):
                media.guard(); files=media.execute(g,source.parent/(source.stem+'-outputs')/name); release(media)
            for file in files:
                if Path(file).suffix.lower()=='.mp4':finalize(c,file,output,w,h)
            done.append({'name':name,'seconds':round(time.monotonic()-t),'files':files})
        atomic(status,{'state':'done','done':done}); return 0
    except Exception as e:
        atomic(status,{'state':'error','done':done,'error':str(e)}); return 1

def photo_job(c,spec,notify=print):
    media=Media(c,notify); out=Path(spec['out_dir']).resolve(); out.mkdir(parents=True,exist_ok=True)
    status=out/'status.json'; start=time.monotonic(); parts=[]; mode=spec.get('mode','fast'); ff=executable(c)
    output=dict(spec)
    if 'w' in spec:output['width']=spec['w']
    if 'h' in spec:output['height']=spec['h']
    video_settings(output)
    seconds=float(spec.get('seconds',5)); frames=int(spec.get('frames',81))
    if not 0<seconds<=15 or frames!=81: raise ValueError('I2V supports 5-second segments, maximum 15 seconds')
    n=max(1,__import__('math').ceil(seconds/5)); prompts=spec.get('prompts') or [x.strip() for x in re.split(r'\s*-{3,}\s*',spec.get('scenario','')) if x.strip()]
    if not prompts: raise ValueError('Describe the requested motion; no generic personal scenario')
    prompts=(list(prompts)+[prompts[-1]]*n)[:n]; current=Path(spec['image']).resolve(strict=True)
    w,h=sampling(*delivery(output,video=True),video=True)
    seed=spec.get('seed',random.randrange(2**32)); state={'state':'running','segments_total':n,'segments_done':0}
    def save(): state['elapsed']=round(time.monotonic()-start); atomic(status,state)
    save()
    try:
        with lease(gpu_lock(c),c['limits']['gpu_wait'],notify):
            media.guard()
            for i,prompt in enumerate(prompts):
                notify(f'Video segment {i+1}/{n}')
                ref=media.upload(current); g=graph(prompt,spec.get('negative',''),w,h,frames,seed+i,'video/rkt-'+uuid.uuid4().hex,ref,mode=='quality')
                files=media.execute(g,out/f'segment-{i+1:02d}')
                video=next((Path(f) for f in files if Path(f).suffix.lower()=='.mp4'),None)
                if video is None: raise RuntimeError('No MP4 in ComfyUI result')
                parts.append(video); state['segments_done']=i+1; save()
                if i+1<n:
                    current=out/f'frame-{i+1:02d}.png'
                    subprocess.run([ff,'-nostdin','-v','error','-y','-sseof','-0.2','-i',str(video),'-frames:v','1','-update','1',str(current)],check=True,timeout=90,capture_output=True)
            release(media)
        target=out/f'video_{int(seconds)}s.mp4'; argv=[ff,'-nostdin','-v','error','-y']; filters=[]
        for i,v in enumerate(parts):
            argv+=['-i',str(v)]; filters.append(f'[{i}:v]'+("select='gte(n,1)'," if i else '')+f'setpts=PTS-STARTPTS[v{i}]')
        filters.append(''.join(f'[v{i}]' for i in range(len(parts)))+f'concat=n={len(parts)}:v=1:a=0[c]')
        filters.append('[c]'+output_filters(output,w,h)+'[o]')
        argv+=['-filter_complex',';'.join(filters),'-map','[o]','-t',str(seconds),'-c:v','libx264','-crf','20','-preset','veryfast','-movflags','+faststart',str(target)]
        subprocess.run(argv,check=True,timeout=1800,capture_output=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if not target.is_file() or target.stat().st_size==0: raise RuntimeError('No final MP4')
        state.update(state='done',result=str(target)); save(); return target
    except BaseException as e:
        state.update(state='error',error=str(e)); save(); raise

def photo_job_file(spec_path):
    spec=json.loads(Path(spec_path).read_text(encoding='utf-8-sig'))
    try: photo_job(load(),spec); return 0
    except Exception as e: print('ERROR:',e); return 1
