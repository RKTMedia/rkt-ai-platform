"""Ordinary-chat branching and explicit voice requests. No agent tools are exposed."""
from __future__ import annotations
import copy,json,shutil,time,uuid
from pathlib import Path
from .ux_store import ACTIVE
from .store import validate_attachment


def history(store,cid):
    cursor=0
    while True:
        page=store.events_batch(cid,cursor,500)
        if not page:return
        for cursor,event in page:yield cursor,event


def user_messages(store,cid):
    return [(seq,event) for seq,event in history(store,cid) if event['kind']=='user']


def instructions(value):
    if not isinstance(value,str) or len(value)>12000:raise ValueError('Инструкции Assistant: до 12 000 символов')
    return value.strip()


def fork(store,cid,seq):
    """Copy the conversation *before* a selected user message; never edit original history.
    Local branches copy private attachments; remote branches use only mirrored text.
    A selected message and its attachments become a new editable draft.
    """
    with store.lock:
        src=store.chat(cid)
        if src['mode']!='assistant' or src['status'] in ACTIVE or src.get('pending_submission'):
            raise ValueError('Ветвление доступно для завершённого обычного разговора')
        events=list(history(store,cid));users=[(n,e) for n,e in events if e['kind']=='user']
        index=next((i for i,(n,_) in enumerate(users) if n==seq),None)
        if index is None:raise ValueError('Сообщение не найдено')
        selected=users[index][1];prior=[e for n,e in events if n<seq and e['kind'] in ('user','answer','text')]
        local=src.get('execution','client')=='client';messages=src.get('messages',[]);useridx=[i for i,m in enumerate(messages) if m.get('role')=='user']
        exact=local and len(useridx)==len(users) and all(str(messages[pos].get('content','')).startswith(str(ev.get('text',''))) for pos,(_,ev) in zip(useridx,users))
        note=''
        if exact:
            prefix=copy.deepcopy(messages[:useridx[index]])
            if any(m.get('role') not in ('user','assistant') or m.get('tool_calls') for m in prefix):raise ValueError('История содержит агентные вызовы; ветвление невозможно')
        else:
            # Imported/remote history cannot reconstruct hidden document contents; preserve visible text.
            prefix=[];draft=''
            for e in prior:
                kind=e['kind']
                if kind=='text':draft+=str(e.get('text',''));continue
                if kind=='answer':draft='';prefix.append({'role':'assistant','content':str(e.get('text',''))});continue
                if draft:prefix.append({'role':'assistant','content':draft});draft=''
                prefix.append({'role':'user','content':str(e.get('text',''))})
            if draft:prefix.append({'role':'assistant','content':draft})
            note='Создана локальная ветка по видимой истории. Недоступные исходные вложения нужно приложить заново.'
        ident=uuid.uuid4().hex;folder=store.path.parent/'attachments'/ident;original=(store.path.parent/'attachments'/cid).resolve();mapping={}
        def copy_attachment(value):
            p=Path(value).resolve()
            if p in mapping:return mapping[p]
            if not p.is_relative_to(original):raise PermissionError('Вложение не принадлежит исходному чату')
            p=validate_attachment(p,True);folder.mkdir(parents=True,exist_ok=True);target=folder/(uuid.uuid4().hex[:8]+'-'+p.name.split('-',1)[-1]);shutil.copy2(p,target);mapping[p]=str(target);return str(target)
        try:
            for m in prefix:
                m.pop('direction_id',None)
                if m.get('attachments'):m['attachments']=[copy_attachment(v) for v in m['attachments']]
            files=[]
            if local:
                sources=selected.get('attachment_files',[])
                if not sources and selected.get('attachments'):
                    for name in selected['attachments']:
                        if original.is_dir():
                            hits=[p for p in original.iterdir() if p.name==name or p.name.endswith('-'+name)]
                            if len(hits)==1:sources.append(str(hits[0]))
                    if len(sources)!=len(selected['attachments']):note='Часть прежних вложений не определена однозначно; проверьте список файлов.'
                for v in sources:files.append(copy_attachment(v))
            for m in prefix:
                for old,new in mapping.items():m['content']=str(m.get('content','')).replace(str(old),new)
            title=(src['title']+' · ветка')[:120];d={k:copy.deepcopy(src[k]) for k in ('space','project','mode','context','personal','limits','compute','model','assistant_instructions') if k in src}
            d.update({k:src[k] for k in ('supervisor_enabled','supervisor_verification') if k in src})
            # Branching a server conversation uses the same authorized compute via direct inference.
            d.update(id=ident,title=title,execution='client',server_project='',permissions='readonly',messages=prefix,notes=[],goal='',pending=None,status='idle',created=time.time(),parent_chat=cid,parent_event=seq,attachments_index=list(mapping.values()))
            with store.db:
                store.db.execute('INSERT INTO chats VALUES(?,?,?,?)',(ident,d['space'],time.time(),json.dumps(d,ensure_ascii=False)))
                for e in prior:
                    e=copy.deepcopy(e);e.pop('attachment_files',None);store.db.execute('INSERT INTO events(chat,data) VALUES(?,?)',(ident,json.dumps(e,ensure_ascii=False)))
            store.changed(ident)
            return d,selected.get('text',''),files,note
        except BaseException:
            shutil.rmtree(folder,ignore_errors=True);raise


def voice_job(api,store,pid,operation,params,progress=lambda _:None,stop=lambda:False):
    from .media_workspace import send_media
    key=uuid.uuid4().hex
    mode='quality' if operation in ('image_create','image_edit') else 'fast'
    job=send_media(api,store,pid,{'operation':operation,'mode':mode,'params':params},key)
    ident=job['id'];deadline=time.monotonic()+1800
    while job['state'] in ('queued','running','stop_requested'):
        progress('Голосовая задача · '+ident[:8]+' · '+str(job.get('progress') or job['state']))
        if stop():raise RuntimeError('Ожидание остановлено; серверная задача '+ident+' доступна в очереди')
        if time.monotonic()>deadline:raise TimeoutError('Голосовая задача '+ident+' ещё выполняется; проверьте очередь')
        time.sleep(1);job=api.call('/desktop/v1/media/jobs/'+ident,timeout=20)
    if job['state']!='done':raise RuntimeError('Голосовая задача '+ident+': '+str(job.get('error') or job['state']))
    return job
