"""Local-first desktop: workspaces and chat state belong to this client."""
from .api import user_error
import base64, hashlib, json, os, queue, re, shutil, threading, time, uuid
from collections import Counter
from pathlib import Path
from . import settings, infra, pro_tools
from .compute import provider, check_scope, Managed, chat_contexts
from .portable import LocalAgent, clean, image_generation_intent
from .store import Store
from .runs import Runs
from .server_chat import RemoteChat
from .api import Api,ApiError
from .workspace_data import can_reconnect
from .local import sensitive
from .remote import validate_targets, validate_credentials
BASE='/desktop/v1/'
MODES={'assistant':'Assistant','professional':'Professional','quality':'Media Quality','fast':'Media Fast'}
COLORS={'Dark':('#13161c','#1d222b','#e6e9ef','#a3afbf','#77aaff','#2d3542'), 'Light':('#f5f6f9','#ffffff','#172132','#526176','#245eb8','#e3e8ef')}
from .ux import UXMixin
class Controller(UXMixin):
    @property
    def active(self):return self.runs.active()
    def token(self,p):
        if p['id'] in self.tokens:return self.tokens[p['id']]
        if p.get('token'):
            try:return settings.crypt(base64.b64decode(p['token']),False).decode()
            except Exception:pass
        return ''
    def save_settings(self):
        try:settings.save(self.settings)
        except Exception as e:self.status.set(user_error(e))
    def set_supervisor_enabled(self,enabled):
        enabled=bool(enabled)
        if self.cid:
            chat=self.store.chat(self.cid)
            if chat.get('supervisor_enabled')==enabled:return
            chat['supervisor_enabled']=enabled;self.store.save_chat(chat)
            self.sync_remote_chat_settings(chat)
            self.status.set('Супервизор '+('включён' if enabled else 'выключен')+' для этого чата; текущий проход не изменён')
            self.update_controls_once()
            return
        self.settings['supervisor_enabled']=enabled;self.save_settings()
        self.update_controls_once()
    def sync_remote_chat_settings(self,chat):
        if chat.get('execution')!='server' or not chat.get('remote_id'):return
        profile=self.profiles.get(chat.get('remote_compute') or chat.get('compute'))
        if not profile:return
        try:backend=self.backend_for(profile)
        except Exception:return
        if not isinstance(backend,Managed):return
        body={key:chat[key] for key in ('supervisor_enabled','supervisor_verification','permissions','context','limits') if key in chat}
        self.async_call(lambda:backend.api.call(BASE+'chats/'+chat['remote_id']+'/settings',body),
                        lambda _:None,lambda error:self.status.set('Настройки сохранены локально; сервер применит их при следующем запросе: '+str(error)),guard=False)
    def set_chat_permissions(self,permissions):
        if not self.cid:return
        if permissions not in ('readonly','workspace','full'):raise ValueError('Недопустимый режим полномочий')
        chat=self.store.chat(self.cid)
        if chat.get('mode')=='assistant':permissions='readonly'
        if chat.get('permissions')==permissions:return
        chat['permissions']=permissions;self.store.save_chat(chat);self.sync_remote_chat_settings(chat)
        label={'readonly':'Только чтение','workspace':'Доступ в рамках проекта','full':'Полный доступ'}[permissions]
        self.status.set('Полномочия этого чата: '+label+'; текущий проход не изменён')
        self.update_controls_once()
    def set_chat_supervisor_verification(self,mode):
        from .turn_core import VERIFICATION_MODES
        if not self.cid or mode not in VERIFICATION_MODES:return
        chat=self.store.chat(self.cid);chat['supervisor_verification']=mode;self.store.save_chat(chat);self.sync_remote_chat_settings(chat)
        self.status.set('Режим проверки Supervisor сохранён для следующих запросов')
        self.update_controls_once()
    def set_chat_compute_model(self,profile_id,model=None):
        profile=self.profiles.get(profile_id)
        if not profile:raise ValueError('Вычислитель больше не зарегистрирован')
        if not self.cid:
            self.pid=profile_id;self.settings['compute_id']=profile_id;self.save_settings()
            self.compute_label.set(next((name for name,ident in self.profile_ids.items() if ident==profile_id),profile['label']))
            try:self.backend=self.backend_for(profile)
            except Exception as error:self.backend=None;self.conn.set(user_error(error))
            else:self.conn.set(profile['label']+' · выбран');self.last_poll=0
            return
        chat=self.store.chat(self.cid);space=self.store.space(chat['space'])
        check_scope(space,profile,chat)
        old_compute=chat.get('compute')
        if chat.get('execution')=='server' and chat.get('remote_id') and not chat.get('remote_compute'):
            chat['remote_compute']=old_compute
        chat['compute']=profile_id
        if old_compute!=profile_id:chat.pop('remote_supervisor_enabled',None)
        if model is not None or old_compute!=profile_id:chat.pop('media_model',None)
        if old_compute!=profile_id and model is None:chat.pop('model',None)
        elif model is not None:chat['model']=model or ''
        self.store.save_chat(chat)
        self.pid=profile_id;self.settings['compute_id']=profile_id;self.save_settings()
        try:self.backend=self.backend_for(profile)
        except Exception as error:self.backend=None;self.conn.set(user_error(error))
        else:self.conn.set(profile['label']+' · выбран для чата');self.last_poll=0
        self.last_status={};self.refresh();self.update_controls_once()
        return old_compute!=profile_id
    def set_chat_media_model(self,profile_id,model):
        if not self.cid:raise ValueError('Сначала создайте чат')
        profile=self.profiles.get(profile_id)
        if not profile:raise ValueError('Вычислитель больше не зарегистрирован')
        if not isinstance(model,dict) or model.get('backend')!='comfy' or model.get('kind') not in ('image','video') or not isinstance(model.get('id'),str):
            raise ValueError('Недопустимая генеративная модель')
        chat=self.store.chat(self.cid);check_scope(self.store.space(chat['space']),profile,chat)
        old_compute=chat.get('compute');chat['compute']=profile_id
        chat['media_model']={'id':model['id'],'kind':model['kind']}
        self.store.save_chat(chat);self.pid=profile_id;self.settings['compute_id']=profile_id;self.save_settings()
        try:self.backend=self.backend_for(profile)
        except Exception as error:self.backend=None;self.conn.set(user_error(error))
        else:self.conn.set(profile['label']+' · модель выбрана для чата');self.last_poll=0
        self.last_status={};self.refresh();self.update_controls_once()
        self.status.set('Генеративная модель сохранена для следующих ходов')
    def reload_profiles(self):
        labels=[(p['label']+' · '+p['domain'],p['id']) for p in self.profiles.values()]
        counts=Counter(label for label,_ in labels)
        values={(label if counts[label]==1 else label+' · '+ident[:5]):ident for label,ident in labels}
        self.profile_ids=values; preferred=self.pid or self.settings.get('compute_id')
        label=next((k for k,v in values.items() if v==preferred),next(iter(values),'')); self.compute_label.set(label)
        if label:self.select_compute()
    def backend_for(self,p):
        key=self.sessions.get(p['id']) if p.get('mfa') else self.token(p)
        if not key:raise RuntimeError('Требуется вход')
        return provider(p,key)
    def select_compute(self,e=None):
        ident=self.profile_ids.get(self.compute_label.get());self.pid=ident;self.backend=None
        if not ident:return
        p=self.profiles[ident];self.settings['compute_id']=ident;self.save_settings()
        try:self.backend=self.backend_for(p);self.conn.set(p['label']+' · проверка связи');self.last_poll=0
        except Exception as e:self.conn.set(user_error(e))
    def request_totp(self,p):
        return self.ask_text('Вход по TOTP',p['label']+' · код из приложения-аутентификатора',secret=True)
    def login_profile(self,p,code=None,on_success=None,on_error=None):
        key=self.token(p)
        if not key:raise ValueError('Введите токен устройства')
        if p.get('mfa'):
            if code is None:code=self.request_totp(p)
            if not code:return False
            if not re.fullmatch(r'\d{6}',code.strip()):raise ValueError('Введите шестизначный код')
            def work():
                r=Api(p['address'],key).login(code.strip())
                if r.get('domain') and r['domain']!=p['domain']:raise PermissionError('Контур сервера не соответствует подключению')
                return r
            def done(r):
                if self.profiles.get(p['id'])!=p:return
                self.sessions[p['id']]=r['session_token'];self.monitoring.clear()
                try:settings.remember_session(p,r)
                except (OSError,RuntimeError):pass
                if self.pid==p['id']:self.select_compute()
                self.status.set('Вход выполнен · '+p['label'])
                if on_success:on_success()
            self.status.set('Авторизация · '+p['label']);self.async_call(work,done,on_error);return True
        self.select_compute();return True

    def reload_spaces(self):
        spaces=[space for space in self.store.spaces() if not space.get('hidden_navigation')]
        preferred=self.sid or self.settings.get('space_id')
        selected=next((space for space in spaces if space['id']==preferred),spaces[0] if spaces else None)
        self.sid=selected['id'] if selected else None
    def poll_schedules(self):
        if not self.schedule_busy:
            self.schedule_busy=True
            spaces=self.store.spaces(); backends=[]
            for p in self.profiles.values():
                try:
                    b=self.backend_for(p)
                    if isinstance(b,Managed):backends.append((p['id'],p['label'],b))
                except Exception:pass
            def worker():
                records=[]
                for sp in spaces:
                    try:records.append(('local:'+sp['id'],sp['title'],pro_tools.schedule_status(sp['id']),pro_tools.schedule_history(sp['id'],after=self.schedule_seen.get('local:'+sp['id'],0))))
                    except Exception:pass
                for ident,label,b in backends:
                    key='remote:'+ident
                    try:
                        d=b.api.call(BASE+'professional/schedules?after='+str(self.schedule_seen.get(key,0)),timeout=4);records.append((key,label,d['schedules'],d['history']))
                    except Exception:pass
                self.q.put((self.generation,done,records,None))
            def done(records):
                self.schedule_busy=False;self.schedule_rows=[]
                for key,label,rows,history in records:
                    self.schedule_rows.extend((label,row) for row in rows)
                    fresh=key in self.schedule_seen
                    if history:self.schedule_seen[key]=max(int(x['seq']) for x in history)
                    else:self.schedule_seen.setdefault(key,0)
                    if fresh and history:
                        last=history[-1];self.schedule_notice.set('Планировщик · '+label+' · '+last['task']+' · '+last['state']);self.beep()
            threading.Thread(target=worker,daemon=True).start()
        self.schedule(15000,self.poll_schedules)
    def approve_for(self,cid,sp,stop,kind,detail):
        event=threading.Event();decision=[]
        def ask(_):
            if stop.is_set():event.set();return
            self.approval_counts[cid]=self.approval_counts.get(cid,0)+1;self.refresh();self.notify_desktop('Требуется подтверждение · '+self.store.chat(cid)['title'],cid)
            def answer(yes):
                self.approval_counts[cid]=max(0,self.approval_counts.get(cid,1)-1);decision.append(yes);event.set();self.refresh()
            self.approval_dialog('Операция · '+sp['title']+' · '+self.store.chat(cid)['title']+' · '+kind,detail,answer,stop=stop)
        self.q.put((self.generation,ask,None,None));deadline=time.monotonic()+300
        while not event.wait(.25):
            if stop.is_set():return False
            if time.monotonic()>deadline:raise TimeoutError('Approval timed out; command was not executed')
        if decision and decision[0] is None:raise TimeoutError('Approval timed out; command was not executed')
        return bool(decision and decision[0] and not stop.is_set())
    def launch(self,cid,task,files,resume=False,watch=False,queue_item=None,queue_checkpoint=None):
        if self._closing:raise RuntimeError('Клиент завершает работу')
        c=self.store.chat(cid);sp=self.store.space(c['space']);pid=c.get('compute') or self.pid
        if not pid or pid not in self.profiles:raise ValueError('Выберите вычислитель')
        p=dict(self.profiles[pid]);check_scope(sp,p,c)
        if not watch and not c.get('remote_id') and c['context'] not in chat_contexts(p):
            raise ValueError(f'В параметрах чата выберите контекст до {max(chat_contexts(p))} токенов. Это лимит вычислителя, а не длина сообщения.')
        if c.get('model'):
            if p['kind']=='managed':p['selected_model']=c['model']
            else:p['model']=c['model']
        backend=self.backend_for(p);token=backend.api.token if isinstance(backend,Managed) else self.token(p)
        if c.get('compute')!=pid:c['compute']=pid;self.store.save_chat(c)
        if not queue_item and (resume or c.get('local_submission')):
            queue_item=next((row for row in self.ux.queued(cid) if row['id']==c.get('checklist_run')),None)
        if queue_checkpoint:
            saved=queue_checkpoint['task']
            saved['supervisor_context_start']=len(c['messages'])
            identity=queue_item['checklist']
            c.update(checklist_context={k:identity[k] for k in ('node','after','file') if k in identity}
                                       | self.ux.checklist_graph(cid,queue_item),
                     checklist_run=queue_item['id'],goal=queue_checkpoint['goal'],task_state=saved,
                     status='interrupted',resume_hint='checkpoint',pending=None)
            c['messages'].append({'role':'user','content':'Возобнови только этот пункт: независимые пункты чек-листа изменились. Проверь новые результаты и продолжи с сохранённой контрольной точки.'})
            self.store.save_chat(c)
        stop=self.runs.begin(cid);last_draft=[0.]
        self.run_computes[cid]=pid
        if c.get('execution','client')=='client' and task:
            if queue_item and queue_item.get('checklist'):
                from .checklist_queue import ChecklistDispatch
                ChecklistDispatch(self.store,self.ux).bind_item(c,queue_item)
            elif c['status'] in ('idle','done','responded'):
                c.pop('checklist_run',None)
                c.pop('checklist_context',None)
            prior=(c.get('local_submission') or {}).get('prior_status',c['status'])
            if queue_item and queue_item.get('checklist'):
                prior='idle'
            c['local_submission']={'task':clean(task,64000),'files':list(map(str,files)),'prior_status':prior}
            try:self.store.save_chat(c)
            except BaseException:
                self.runs.end(cid,stop)
                raise
        def emit(kind,**data):
            if kind=='draft':
                now=time.monotonic()
                if now-last_draft[0]<.08:return
                last_draft[0]=now
                def draft(value):
                    self.drafts[cid]=value[-64000:]
                    if self.cid==cid:self.draft.set(self.drafts[cid])
                self.q.put((self.generation,draft,data['text'],None));return
            if kind in ('answer','tool_start','terminal'):
                self.q.put((self.generation,lambda _:self.drafts.pop(cid,None),None,None))
            if kind=='inference_reset':
                def clear(_):
                    self.drafts.pop(cid,None)
                    if self.cid==cid:self.draft.set('')
                self.q.put((self.generation,clear,None,None))
            self.store.emit(cid,kind,**data)
        def approve(kind,detail):return self.approve_for(cid,sp,stop,kind,detail)
        def run():
            try:
                if c.get('execution','client')=='server':
                    if not isinstance(backend,Managed):raise ValueError('Server mode requires managed API')
                    remote=RemoteChat(self.store,cid,backend.api,approve,stop,compute_id=pid,chat_config=dict(c))
                    return remote.watch() if watch else remote.start(task,files,resume)
                attachments=self.store.attach(cid,files) if files else []
                from .headless import Control, interactive_turn
                approval_control=Control()
                def approve_local(kind,detail):
                    identity=getattr(agent,'_approval_identity',None)
                    if identity:
                        return approval_control.approve(identity,cid,kind,detail)
                    return approve(kind,detail)
                agent=LocalAgent(self.store,cid,p,token,approve_local,emit,stop.is_set,backend=backend)
                coordination = agent.supervisor_settings()
                if coordination['supervisor_enabled'] and not isinstance(agent.supervisor_backend,Managed):
                    emit('activity',text='На выбранном вычислителе интерфейс Supervisor недоступен.')
                agent.recovery_enabled=c.get('mode')=='professional' and bool(c.get('auto_continue') or queue_item) and isinstance(backend,Managed)
                agent.maintenance_stop=lambda:getattr(stop,'maintenance',False)
                result=interactive_turn(agent,approval_control,cid,task,attachments,approve,resume=resume)
                if stop.is_set() and not getattr(stop,'maintenance',False) and agent.s.data.get('resume_hint')=='permission_wait':
                    agent.s.data['resume_hint']='manual'
                    agent.s.save()
                return result
            except BaseException as e:
                d=self.store.chat(cid)
                if stop.is_set() and not getattr(stop,'maintenance',False):
                    d['resume_hint']='manual'
                if d.get('submission_attention'):
                    d['status']='failed'
                else:
                    d['status']='disconnected' if d.get('remote_id') or d.get('pending_submission') else 'interrupted'
                self.store.save_chat(d);emit('activity',text=clean(e));return str(e)
        def done(_):
            self.runs.end(cid,stop)
            if self.run_computes.get(cid)==pid:self.run_computes.pop(cid,None)
            if queue_item:
                self.finish_queued_turn(self.store.chat(cid),queue_item)
            self.drafts.pop(cid,None)
            if self.cid==cid:self.draft.set('');self.read_events()
            self.refresh();self.status.set('Задача: '+self.store.chat(cid)['title']+' · '+self.store.chat(cid)['status'])
        self.async_call(run,done,done,guard=False)
    def forget_session(self,p):
        self.sessions.pop(p['id'],None)
        try:settings.session_file(p).unlink(missing_ok=True)
        except OSError:pass
        if self.pid==p['id']:self.select_compute()

    def reconnect_local(self):
        if self._recovery_probe or self._closing:
            return
        now=time.monotonic()
        for chat in self.store.chat_summaries():
            cid=chat['id'];p=self.profiles.get(chat.get('compute'))
            if not p or p.get('kind')!='managed' or self.runs.active(cid) or self._sending or not can_reconnect(chat):
                continue
            if now-self._recovery_checked.get(cid,-100)<15:
                continue
            self._recovery_checked[cid]=now
            try:b=self.backend_for(p)
            except (ValueError,RuntimeError):continue
            self._recovery_probe=True
            def available(_):
                self._recovery_probe=False
                try:current=self.store.chat(cid)
                except KeyError:return
                if self._closing or self.runs.active(cid) or not can_reconnect(current) or self.profiles.get(p['id'])!=p:
                    return
                draft=current.get('local_submission') or {}
                try:self.launch(cid,draft.get('task'),draft.get('files',[]),resume=not draft)
                except (ValueError,RuntimeError,PermissionError):return
                if current.get('resume_hint')=='permission_wait':self._recovery_checked[cid]=float('inf')
                self.status.set('Продолжаю с контрольной точки · '+current['title'])
            def failed(error):
                self._recovery_probe=False
                if isinstance(error,ApiError) and error.status==401:self.forget_session(p)
            self.async_call(lambda:b.api.call(BASE+'status',timeout=5),available,failed,guard=False)
            return
    def reconnect_remote(self):
        # Automatically reattach server-owned chats after login, including background chats.
        if self._closing:return
        now=time.monotonic()
        for c in self.store.chat_summaries():
            cid=c['id'];p=self.profiles.get(c.get('remote_compute') or c.get('compute'))
            attachable=c['status'] in ('queued','running','submitting','disconnected') or c['status']=='paused' and bool(c.get('remote_approval'))
            if not p or c.get('submission_attention') or not (c.get('remote_id') or c.get('pending_submission')) or self.runs.active(cid) or not attachable:continue
            if now-self.monitoring.get(cid,-100)<15:continue
            self.monitoring[cid]=now
            try:self.launch(cid,None,[],watch=True)
            except Exception:pass
    def prepare_image_model(self,cid,profile,task,resume=False):
        """Resolve an unambiguous image pipeline on the chosen compute before inference."""
        try:backend=self.backend_for(profile)
        except Exception as error:return self.send_feedback('Не удалось проверить модели '+profile['label']+': '+str(error))
        if not isinstance(backend,Managed):
            return self.send_feedback(profile['label']+' выбран, но этот вычислитель не публикует модели изображений.')
        if cid in self._sending:return self.status.set('Проверяю модели генерации на '+profile['label'])
        self._sending.add(cid)
        def failed(error):
            self._sending.discard(cid)
            if self.cid==cid:self.status.set('Не удалось получить каталог генерации '+profile['label']+': '+str(error))
        def loaded(data):
            self._sending.discard(cid)
            if self.cid!=cid:return
            chat=self.store.chat(cid)
            if chat.get('compute')!=profile['id']:
                self.status.set('Вычислитель чата изменился; запрос не отправлен')
                return
            if chat.get('media_model'):
                self.send(resume)
                return
            if not resume and self.input.toPlainText().strip()!=task:
                self.status.set('Черновик изменился; запрос не отправлен. Отправьте актуальный текст.')
                return
            source=(data.get('models',[]) if isinstance(data,dict) else [])+(data.get('media_pipelines',[]) if isinstance(data,dict) else [])
            rows={str(row.get('id') or row.get('name')):row for row in source
                  if isinstance(row,dict) and row.get('backend')=='comfy' and row.get('kind')=='image'
                  and isinstance(row.get('id') or row.get('name'),str)}
            if len(rows)==1:
                try:self.set_chat_media_model(profile['id'],next(iter(rows.values())))
                except Exception as error:return self.status.set('Не удалось выбрать модель изображений: '+str(error))
                self.send(resume)
            elif rows:
                self.status.set(f'{profile["label"]} выбран. Найдено моделей изображений: {len(rows)}. Выберите одну через «Модели · {profile["label"]}»; запрос не отправлен.')
            else:
                self.status.set(f'{profile["label"]} выбран, но сервер не опубликовал модель изображений. Настройте image pipeline на сервере; запрос не отправлен.')
        self.async_call(lambda:backend.api.call('/desktop/v1/models?details=1'),loaded,failed,guard=False)
    def send(self,resume=False):
        if not self.cid:return self.status.set('Выберите чат')
        c=self.store.chat(self.cid)
        if self.cid in self._sending or self.cid in self._stopping:return self.status.set('Отправка или остановка уже выполняется')
        if c.get('submission_attention') and c.get('pending_submission'):
            from .ux_store import rejected_chat_context
            if rejected_chat_context(c):return self.chat_settings()
            return self.status.set('Сервер отклонил запрос: '+c['submission_attention'])
        if self.runs.active(self.cid):
            if resume:return self.status.set('Задача уже выполняется')
            text=self.input.toPlainText().strip()
            if not text:return
            if self.queue_mode.get():
                try:
                    self.ux.enqueue(self.cid,text,self.files[:]);self._session_queue.add(self.cid);self.input.clear();self.clear_files();self.cache_composer();self.status.set('Следующее задание поставлено в очередь')
                except Exception as e:self.status.set(user_error(e))
                return
            if self.files:return self.status.set('Вложения можно отправить следующим отдельным сообщением после завершения текущего задания')
            cid=self.cid
            def clear_sent():
                if self.cid==cid and self.input.toPlainText().strip()==text:self.input.clear();self.composer_cache.pop(cid,None)
                elif self.composer_cache.get(cid,('',[]))[0].strip()==text:self.composer_cache.pop(cid,None)
                self._sending.discard(cid)
                if self.cid==cid:self.cache_composer()
                else:
                    meta=self.ux.get(cid)
                    if meta.get('draft','').strip()==text:self.ux.draft(cid,'',[])
                self.status.set('Указание добавлено; агент применит его на безопасной границе')
            try:
                if c.get('execution')=='server':
                    if not c.get('remote_id'):return self.status.set('Дождитесь создания серверного чата')
                    run_compute=self.run_computes.get(cid,c.get('remote_compute') or c.get('compute'))
                    api=self.backend_for(self.profiles[run_compute]).api
                    self._sending.add(cid)
                    def fail(e):self._sending.discard(cid);self.status.set(e)
                    self.async_call(lambda:api.call(BASE+'chats/'+c['remote_id']+'/steer',{'text':text}),lambda _:clear_sent(),fail)
                else:
                    self.store.queue_direction(cid,text);clear_sent()
            except Exception as e:self.status.set(user_error(e))
            return

        watch=bool(c.get('remote_id') or c.get('pending_submission')) and c['status'] in ('queued','running','submitting','disconnected')
        if not watch and resume and c['status'] not in ('paused','interrupted','failed'):
            return self.send_feedback('Нет прерванной задачи для продолжения')
        draft=self.input.toPlainText()
        submission=(c.get('local_submission') or {}) if resume and not watch else {}
        task=submission.get('task') if resume else None if watch else draft.strip()
        if not task and not resume and not watch:
            return self.send_feedback('Напишите сообщение')
        cid=self.cid
        files=self.files[:]
        profile=self.profiles.get(c.get('compute') or self.pid)
        if profile and profile.get('mfa') and not self.sessions.get(profile['id']):
            self.send_feedback('Для отправки войдите на '+profile['label'])
            def after_login():
                selected=self.store.chat_summary(cid)
                if (self.cid==cid and selected.get('compute')==c.get('compute')
                        and self.input.toPlainText()==draft and self.files==files):
                    self.send(resume)
            try:
                return self.login_profile(profile,on_success=after_login,
                                          on_error=lambda error:self.send_feedback('Вход не выполнен: '+str(error)))
            except Exception as e:
                return self.send_feedback(str(e))
        if task and not c.get('media_model') and image_generation_intent(task):
            if not profile:return self.send_feedback('Сначала выберите вычислитель для генерации изображений')
            return self.prepare_image_model(cid,profile,task,resume)
        try:
            media_model=c.get('media_model');image_model=isinstance(media_model,dict) and media_model.get('kind')=='image'
            if task and (c['mode']=='quality' or image_model) and not c.get('personal'):
                if not self.confirm('Использование медиа','Подтверждаете личное или исследовательское использование этого медиа-чата?'):
                    return
                c['personal']=True;self.store.save_chat(c)
            if task and c.get('auto_title') and c['title']=='Новый чат':
                from .presets import task_title
                title=task_title(task)
                if title!=c['title']:
                    c['title']=title;c.pop('auto_title',None);self.store.save_chat(c)
            self.launch(cid,task,submission.get('files',[]) if resume else [] if watch else files,resume,watch=watch)
        except Exception as e:
            return self.send_feedback(str(e))
        self.send_feedback('')
        if watch:return
        self.input.clear();self.clear_files();self.composer_cache.pop(self.cid,None);self.cache_composer();self.status.set('Задание запущено')
    def send_feedback(self,text):
        self.status.set(text)
    def stop(self):
        if not self.cid or self.cid in self._stopping:return
        cid=self.cid;c=self.store.chat(cid)
        if self.ux.get(cid).get('checklist_armed'):
            self.ux.update(cid,checklist_armed=False)
            self.queue_mode.set(False)
        if c.get('remote_id'):
            try:
                run_compute=self.run_computes.get(cid,c.get('remote_compute') or c.get('compute'))
                b=self.backend_for(self.profiles[run_compute]);self._stopping.add(cid)
                def done(_):self._stopping.discard(cid);self.status.set('Запрошена остановка на сервере')
                def failed(e):self._stopping.discard(cid);self.show_error(e)
                self.async_call(lambda:b.api.call(BASE+'chats/'+c['remote_id']+'/stop',{}),done,failed)
            except Exception as e:self._stopping.discard(cid);self.show_error(e)
        else:self.runs.stop(cid);self.status.set('Остановка на ближайшей безопасной границе')
    def rebind_chat(self):
        if not self.cid or self.runs.active(self.cid):return
        c=self.store.chat(self.cid)
        if c.get('execution')=='server':return self.status.set('Серверный чат закреплён за сервером; создайте новый чат')
        try:check_scope(self.store.space(c['space']),self.profiles[self.pid],c);c['compute']=self.pid;c.pop('model',None);self.store.save_chat(c);self.refresh();self.info.set(c['title']+' · '+self.profiles[self.pid]['label']+' · client')
        except Exception as e:self.status.set(user_error(e))

    def apply(self):
        if not isinstance(self.backend,Managed):return self.status.set('Этот вычислитель использует собственный шлюз; ручная резидентность через его штатное управление')
        api=self.backend.api;body={'profile':self.profile.get(),'target':self.target.get(),'warm':self.warm.get(),'restore':self.restore.get()};self.async_call(lambda:api.call(BASE+'profile',body),lambda d:self.status.set('Режим в очереди: '+d['id'][:8]))
    def login_selected(self):
        if not self.pid:return self.connect_dialog()
        try:self.login_profile(self.profiles[self.pid])
        except Exception as e:self.status.set(user_error(e))
    def telemetry(self,d):
        self.last_status=d;self.conn.set('Подключено · '+self.profiles[self.pid]['label']);g=(d.get('gpu') or [{}])[0];m=d.get('ram',{});llm=d.get('llm',{});p=d.get('profile',{});resident=llm.get('resident',[]);names=[x.get('name',x.get('id',x.get('model','?'))) for x in resident]
        if isinstance(self.backend,Managed):self.modelinfo.set(('LLM: '+(', '.join(names) if names else llm.get('model','нет данных')))+'\nComfy: '+str(d.get('comfy',{}).get('running','?'))+'/'+str(d.get('comfy',{}).get('pending','?')));self.metrics.set(f"VRAM {g.get('used_mib','—')}/{g.get('total_mib','—')} MiB | RAM {m.get('used_mib','—')}/{m.get('total_mib','—')} MiB | CPU {d.get('cpu',{}).get('percent','—')}% | {d.get('generation',{}).get('last',{}).get('tokens_per_second',d.get('generation',{}).get('last',{}).get('effective_tokens_per_second','—'))} tok/s (посл.) | {p.get('profile','—')}")
        else:self.modelinfo.set('Inference API · '+self.profiles[self.pid].get('model','')+'\nРезидентность: шлюз сервера');self.metrics.set('Вычислитель: '+self.profiles[self.pid]['label'])
    def download(self):
        sel=self.selected_artifact()
        if not sel:return
        from .artifacts import save_suggestion
        e=self.artifacts[sel];target=self.save_file(save_suggestion(e['name']))
        if target:
            try:
                if e.get('path'):shutil.copy2(e['path'],target);self.status.set('Файл скопирован')
                else:
                    c=self.store.chat(self.cid);b=self.backend_for(self.profiles[c.get('remote_compute') or c['compute']]);self.async_call(lambda:b.api.download(c['remote_id'],e['id'],target),lambda _:self.status.set('Файл скачан'))
            except Exception as x:self.status.set(str(x))





    def async_call(self,func,success=None,error=None,guard=True):
        gen=self.generation;key=getattr(self,'_action_context',None) if guard else None;self._ui_busy=getattr(self,'_ui_busy',0)+1
        if key:self._action_pending[key]=self._action_pending.get(key,0)+1
        def deliver(fn,data,err):
            self._ui_busy=max(0,self._ui_busy-1)
            if key:self.release_action(key)
            if fn:fn(err if err is not None else data)
            elif err:self.show_error(err)
        def run():
            try:
                result=func();self.q.put((gen,lambda _:deliver(success,result,None),None,None))
            except Exception as e:
                msg=str(e);self.q.put((gen,lambda _:deliver(error,None,msg),None,None))
        threading.Thread(target=run,daemon=True).start()

    def consume(self):
        until=time.monotonic()+.015
        try:
            while time.monotonic()<until:
                gen,fn,data,err=self.q.get_nowait()
                if gen!=self.generation: continue
                try:
                    if fn:fn(err if err is not None else data)
                    elif err:self.show_error(err)
                except Exception as e:self.show_error(e)
        except queue.Empty:pass
        self.schedule(40,self.consume)





