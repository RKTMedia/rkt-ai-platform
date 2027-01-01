"""WebUI bridge. All actions use shared engine/Media; no parallel GPU execution loop."""
import asyncio, inspect, mimetypes, shutil, uuid, os, base64, re
from pathlib import Path
from .config import load,ROOT
from .engine import Engine
from .session import Session
from .locking import lease
from .tools import Tools as AgentTools, secret
from .publish import publish_file
from .media import Media

async def resolved(value): return await value if inspect.isawaitable(value) else value

def authorize(c,user):
    uid=(user or {}).get('id'); w=c['webui']
    if not w['enabled'] or not uid or uid not in w['allowed_user_ids']: raise PermissionError('RKT Agent: access not granted')
    return uid

def workspace(c,user):
    authorize(c,user); base=Path(c['webui']['workspace_root']).resolve(); base.mkdir(parents=True,exist_ok=True)
    project=base/uuid.uuid4().hex; project.mkdir(); return project

async def attachments(files,user,project):
    if not files:return []
    from open_webui.models.files import Files
    out=[]
    for f in files[:10]:
        if not isinstance(f,dict):continue
        meta=f.get('file') if isinstance(f.get('file'),dict) else {}; fid=f.get('id') or meta.get('id')
        if not fid:continue
        rec=await resolved(Files.get_file_by_id_and_user_id(fid,user['id']))
        if not rec or not rec.path:continue
        src=Path(rec.path); suffix=src.suffix.lower()
        if src.is_file() and src.stat().st_size<=10*1024*1024 and not secret(src):
            dest=project/(uuid.uuid4().hex+suffix); shutil.copyfile(src,dest);out.append(str(dest))
    return out

async def inline_images(content,project):
    out=[]
    for part in content if isinstance(content,list) else []:
        if not isinstance(part,dict) or part.get('type')!='image_url':continue
        value=part.get('image_url',{}); url=value.get('url','') if isinstance(value,dict) else value
        m=re.fullmatch(r'data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)',str(url))
        if not m or len(m.group(2))>14_000_000:continue
        data=base64.b64decode(m.group(2),validate=True)
        if len(data)>10*1024*1024:continue
        f=project/(uuid.uuid4().hex+'.'+('jpg' if m.group(1)=='jpeg' else m.group(1)));f.write_bytes(data);out.append(str(f))
    return out

async def publish(paths,user,project):
    links=[]; base=Path(project).resolve()
    for value in paths:
        f=Path(value).resolve()
        if f.is_file() and f.is_relative_to(base) and f.suffix.lower() in ('.png','.jpg','.jpeg','.webp','.mp4','.wav','.pdf','.txt','.zip'):
            url=await publish_file(f,user,f.name,mimetypes.guess_type(f.name)[0] or 'application/octet-stream'); links.append(f'[{f.name}]({url})')
    return '\n'.join(links)

async def task(mode,text,user,files=None,content=None,emitter=None,max_steps=None):
    c=load(); project=workspace(c,user); attached=await attachments(files,user,project)
    if not attached: attached=await inline_images(content,project)
    if max_steps:c['limits']['steps']=min(max(1,int(max_steps)),500)
    loop=asyncio.get_running_loop()
    async def emit(msg,done=False):
        if emitter:await emitter({'type':'status','data':{'description':str(msg)[:200],'done':done}})
    def notify(msg):
        if str(msg).startswith(('Step ','→ ','ComfyUI job','Ожидание','Video segment')): asyncio.run_coroutine_threadsafe(emit(msg),loop)
    def run():
        s=Session(project=project,mode=mode)
        with lease(s.lock,1):
            # Browser profile is deliberately restricted to project files and media. No unrestricted shell through public UI.
            engine=Engine(c,s,'workspace',lambda *_:False,notify,lambda _:None)
            result=engine.turn(text,attached); return result,s.name,s.data['status']
    result,sid,state=await asyncio.to_thread(run)
    links=await publish((project/'artifacts').rglob('*'),user,project)
    await emit(f'Agent {state}: {sid}',True)
    return result+'\n\nSession: '+sid+('\n'+links if links else '')

async def media_call(mode,operation,params,user,files=None,content=None,emitter=None):
    c=load(); project=workspace(c,user); m=Media(c); params=dict(params)
    if operation in ('edit','animate'):
        attached=await attachments(files,user,project)
        if not attached:attached=await inline_images(content,project)
        ref=next((f for f in attached if Path(f).suffix.lower() in ('.png','.jpg','.jpeg','.webp')),None)
        if not ref:raise ValueError('Attach an image owned by the current user')
        params['reference']=ref
    if operation=='speech': result=await asyncio.to_thread(m.speech,params['text'],params.get('voice',''),project,mode)
    elif operation=='animate':
        from .video_jobs import photo_job
        out=m.output(project,'video'); spec={'out_dir':str(out),'image':params['reference'],'scenario':params['prompt'],'seconds':params.get('seconds',5),'mode':mode}
        f=await asyncio.to_thread(photo_job,c,spec); result={'files':[str(f)]}
    else:result=await asyncio.to_thread(m.run,mode,operation,params,project)
    return await publish(result['files'],user,project) or 'Generated file could not be published'

def kb_search(query,subdir,user):
    c=load(); project=workspace(c,user); s=Session(project=project,mode='professional')
    return AgentTools(c,s,'readonly',lambda *_:False,lambda _:None).run('search_kb',{'query':query,'subdir':subdir})
