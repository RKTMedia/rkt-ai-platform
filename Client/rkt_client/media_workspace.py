"""Media jobs through the managed server; no local GPU or arbitrary server path."""
import base64, json, os, uuid, tempfile, subprocess, sys, shutil
from pathlib import Path
from .api import download_path, ApiError
from .compute import Managed,check_scope
from .local import sensitive
BASE='/desktop/v1/media/'

def make_params(op,text,batch,personal,reference='',other='',width='',height='',frames='',seed='',start='0',duration='5',voice='',resolution='',fps=''):
    p={}
    if op in ('image_create','image_edit','video_create'):
        prompts=[x.strip() for x in text.splitlines() if x.strip()] if batch else [text.strip()]
        if not 1<=len(prompts)<=60 or not all(prompts):raise ValueError('1–60 непустых промптов')
        p['prompts']=prompts
        if personal:p['purpose']='personal_research'
        for k,v in [('width',width),('height',height),('seed',seed)]+([('frames',frames)] if op=='video_create' else []):
            if v:p[k]=int(v)
        for k,v in [('resolution',resolution)]+([('fps',fps)] if op=='video_create' else []):
            if v:p[k]=int(v)
        if reference and op!='image_create':p['reference']=reference
        if op=='image_edit' and not reference:raise ValueError('Нужен референс')
    elif op in ('speech','clone_voice'):
        p['text']=text.strip()
        if op=='speech' and voice.strip():p['voice']=voice.strip()
        if op=='clone_voice':p['reference']=reference
    elif op in ('transcribe','video_trim','video_voiceover'):
        p['source']=reference
        if op=='video_voiceover':p['other']=other
        if op=='video_trim':p.update(start=float(start),duration=float(duration))
    if any(not v for k,v in p.items() if k in ('reference','source','other','text')):raise ValueError('Выберите исходные файлы или введите текст')
    return p

def upload(api,path,progress=None):
    import hashlib,time
    p=Path(path)
    if sensitive(p) or not p.is_file() or p.stat().st_size<=0:raise ValueError('Вложение должно быть обычным непустым файлом; секреты запрещены')
    size=p.stat().st_size;cap=capability(api)
    if not cap.get('media_chunk_upload'):
        if size>10*1024*1024:raise ValueError('Сервер поддерживает только файлы до 10 МиБ')
        if progress:progress('Передача',0,size)
        ident=api.call(BASE+'upload',{'name':p.name,'data':base64.b64encode(p.read_bytes()).decode()},90)['id']
        if progress:progress('Передача',size,size)
        return ident
    if size>int(cap.get('media_upload_mib',256))*1024*1024:raise ValueError('Файл превышает лимит сервера')
    h=hashlib.sha256();hashed=0
    with p.open('rb') as f:
        for b in iter(lambda:f.read(2*1024*1024),b''):
            h.update(b);hashed+=len(b)
            if progress:progress('Проверка SHA-256',hashed,size)
    # Stable ID for reconnect/retry of the same file within this owner.
    digest=h.hexdigest();ident=hashlib.sha256((p.name+'\0'+digest).encode()).hexdigest()[:32]
    def request(action,data):
        for attempt in range(3):
            try:return api.call(BASE+'upload/'+action,{'id':ident,**data},90)
            except ApiError:raise
            except (OSError,TimeoutError):
                if attempt==2:raise
                time.sleep(.5*(attempt+1))
    result=request('begin',{'name':p.name,'size':size,'sha256':digest})
    if result.get('complete'):
        if progress:progress('Передача',size,size)
        return ident
    offset=result['offset']
    if progress:progress('Передача',offset,size)
    with p.open('rb') as f:
        while offset<size:
            f.seek(offset);b=f.read(min(2*1024*1024,size-offset))
            if not b:raise IOError('File changed during upload')
            new=request('chunk',{'offset':offset,'data':base64.b64encode(b).decode()})['offset']
            if not offset<new<=size:raise IOError('Invalid upload acknowledgement')
            offset=new
            if progress:progress('Передача',offset,size)
    return request('finish',{})['id']

def capability(api):
    try:return api.call('/desktop/v1/capabilities',timeout=10)
    except ApiError as e:
        if e.status==404:return {}
        raise

def send_media(api,store,pid,body,key):
    operation=body.get('operation')
    mode=body.get('mode','quality')
    if mode not in {key for key,_ in mode_options(operation)}:
        raise ValueError('Для изображений доступен только режим Quality')
    cap=capability(api)
    if cap.get('durable_submission'):
        store.save_outbox(key,pid,{'origin':api.base,'device':cap['device'],'body':body})
    result=api.call(BASE+'jobs',body,timeout=30,key=key)
    store.clear_outbox(key);return result

def recover_media(api,store,pid):
    cap=capability(api);recovered=[];errors=[]
    if not cap.get('durable_submission'):raise RuntimeError('Update server to recover pending submissions')
    for key,p in store.outbox(pid):
        if p['origin']!=api.base or p['device']!=cap['device']:
            errors.append(key[:8]+': другой сервер или токен');continue
        try:
            result=api.call(BASE+'jobs',p['body'],timeout=30,key=key)
            store.clear_outbox(key);recovered.append(result['id'])
        except Exception as e:errors.append(key[:8]+': '+str(e))
    return {'recovered':recovered,'errors':errors}

OPS={'image_create':'Фото по тексту','image_edit':'Новое фото с референсом','video_create':'Новое видео','speech':'Озвучивание текста','clone_voice':'Клонирование разрешённого голоса','transcribe':'Распознавание речи','video_trim':'Обрезка видео','video_voiceover':'Замена звуковой дорожки'}

def mode_options(operation):
    modes=[('quality','Качество')]
    if operation not in ('image_create','image_edit'):
        modes.append(('fast','Скорость'))
    return tuple(modes)


def fields_for(op):
    if op not in OPS:raise ValueError('Неизвестная операция')
    common={'priority'}
    if op in ('image_create','image_edit','video_create'):
        return common|{'prompt','batch','personal','width','height','seed','resolution'}|({'ref'} if op!='image_create' else set())|({'frames','fps'} if op=='video_create' else set())
    if op=='speech':return common|{'prompt','voice'}
    if op=='clone_voice':return common|{'prompt','ref'}
    return common|{'ref'}|({'other'} if op=='video_voiceover' else {'start','duration'} if op=='video_trim' else set())


