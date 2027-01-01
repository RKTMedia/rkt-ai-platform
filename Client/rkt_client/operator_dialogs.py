"""Direct Qt operator forms; business logic remains in the existing client services."""
from rkt_qt.language import text as _ui
from .api import user_error
import base64,hashlib,json,re,time,uuid
from pathlib import Path
from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from shiboken6 import isValid
from .native_dialogs import dialog,button,text,status_text,combo,table,selected
from .dialog_ui import form_section, card, action_row, table_search, JobWatch
from .model_display import model_row, gib
from . import settings,infra,qt_preview
from .api import Api,ApiError
from .compute import Managed,provider,CHAT_CONTEXTS
from .remote import validate_credentials,validate_targets,AUTH_TYPES
from .local import sensitive
from .ux import STATES
from .interaction import ENUM_LABELS
Qt=C.Qt
BASE='/desktop/v1/'

def check(label,value=False):
    w=W.QCheckBox(label);w.setChecked(bool(value));return w

def choices(vals,current=None):return combo([(x,ENUM_LABELS.get(x,str(x))) for x in vals],current)
def multiline(value='',readonly=False):
    w=W.QPlainTextEdit(str(value));w.setReadOnly(readonly);return w

def field(form,label,value='',secret=False):
    w=W.QLineEdit(str(value));w.setEchoMode(W.QLineEdit.EchoMode.Password if secret else W.QLineEdit.EchoMode.Normal);form.addRow(label,w);return w

def locked(owner,w,msg,buttons):
    """One operation per dialog, with guarded callback on the GUI thread."""
    busy=[False]
    def request(fn,done):
        if busy[0]:return
        busy[0]=True
        for b in buttons:b.setEnabled(False)
        msg.setText(_ui('Выполняется…'))
        def finish(value):
            busy[0]=False
            if not isValid(w):return
            for b in buttons:b.setEnabled(True)
            done(value)
        def fail(e):
            busy[0]=False
            if not isValid(w):return
            for b in buttons:b.setEnabled(True)
            msg.setText(user_error(e))
        owner.async_call(fn,finish,fail,guard=False)
    return request,busy

class OperatorDialogs:
    def connect_dialog(self):
        from .edition import CORPORATE,SHORTCUT_PRESETS
        w,l=dialog(self,_ui('Вычислители и токены'),(760,780));form=form_section(l,_ui('Подключение'));saved=combo([('', _ui('Новое подключение'))]+[(p['id'],p['label']+' · '+p['domain']) for p in self.profiles.values()],self.pid);form.addRow(_ui('Подключение'),saved);name=field(form,_ui('Название'));address=field(form,_ui('HTTPS адрес / OpenAI API base'));kind=choices(['managed','openai']);domain=field(form,_ui('Контур'));form.addRow(_ui('Тип API'),kind);form=form_section(l,_ui('Модель и исполнение'));model=field(form,_ui('ID модели'));ctx=choices(CHAT_CONTEXTS,65536);form.addRow(_ui('Контекст'),ctx);reason=choices(['default','high','medium','low']);form.addRow(_ui('Рассуждения'),reason);form=form_section(l,_ui('Авторизация и tokenizer'));tok=field(form,_ui('Токен / API key'),secret=True);otp=field(form,_ui('Код TOTP'),secret=True);otp.setMaxLength(6);tokenizer=field(form,_ui('Локальный tokenizer'));mfa=check(_ui('Серверный TOTP для прежних подключений'),False);stream=check(_ui('Потоковый OpenAI API'),True);vision=check('Vision',True);remember=check(_ui('Запомнить токен через DPAPI'),True);counter=check(_ui('Удалённая токенизация'))
        flags=card(l,_ui('Возможности подключения'))
        for b in (mfa,stream,vision,remember,counter):flags.addWidget(b)
        msg=status_text(_ui('Чаты остаются локально. При смене адреса или контура создаётся новое подключение.'));l.addWidget(msg);row=action_row(l);buttons=[];request,busy=locked(self,w,msg,buttons)
        def populate(p):
            name.setText(p.get('label',''));address.setText(p.get('address',''));kind.setCurrentIndex(kind.findData(p.get('kind','managed')));domain.setText(p.get('domain','external environment' if CORPORATE else 'RKT'));model.setText(p.get('model',''));i=ctx.findData(p.get('context',65536));ctx.setCurrentIndex(i if i>=0 else ctx.findData(65536));reason.setCurrentIndex(reason.findData(p.get('reasoning','default')));tok.setText(self.token(p) if p.get('id') else '');otp.clear();tokenizer.setText(p.get('tokenizer_path',''));mfa.setChecked(p.get('mfa',False));stream.setChecked(p.get('stream',True));vision.setChecked(p.get('vision',True));remember.setChecked(bool(p.get('token')) if p.get('id') else True);counter.setChecked(p.get('remote_tokenizer',False))
        def preset(p):
            saved.setCurrentIndex(0);populate(p)
        def save():
            try:
                ident=saved.currentData();candidate={'label':name.text().strip(),'address':address.text().strip().rstrip('/'),'kind':kind.currentData(),'domain':domain.text().strip(),'model':model.text().strip(),'tokenizer_path':tokenizer.text().strip(),'remote_tokenizer':counter.isChecked() and kind.currentData()=='managed','context':ctx.currentData(),'vision':vision.isChecked(),'stream':stream.isChecked(),'reasoning':reason.currentData(),'mfa':mfa.isChecked() and kind.currentData()=='managed'}
                if '://' not in candidate['address']:candidate['address']='https://'+candidate['address']
                if not candidate['label'] or not candidate['domain']:raise ValueError(_ui('Название и контур обязательны'))
                if ident and any(candidate[k]!=self.profiles[ident].get(k,'') for k in ('address','kind','domain')):ident=''
                if ident and any(self.runs.active(c['id']) for c in self.store.chats() if c.get('compute')==ident):raise ValueError(_ui('Вычислитель используется активной задачей'))
                ident=ident or uuid.uuid4().hex;candidate['id']=ident;key=tok.text().strip();provider(candidate,key);code=otp.text().strip();persist=remember.isChecked()
                def work():
                    if candidate['kind']!='managed':return False,None
                    api=Api(candidate['address'],key)
                    required=candidate['mfa']
                    try:
                        policy=api.call('/desktop/v1/auth/policy',timeout=6)
                    except ApiError as error:
                        # Old servers authenticate the route before returning 404 or 401.
                        # Verify the actual status/login below, never accept a token on this basis.
                        if error.status not in (401,404):raise
                    else:
                        if policy.get('domain') and policy['domain']!=candidate['domain']:raise PermissionError(_ui('Контур сервера не соответствует подключению'))
                        required=bool(policy['totp_required'])
                    if required:
                        if not re.fullmatch(r'\d{6}',code):
                            return True,None
                        r=api.login(code)
                        if r.get('domain') and r['domain']!=candidate['domain']:raise PermissionError(_ui('Контур сервера не соответствует подключению'))
                        return True,r
                    verified=api.call('/desktop/v1/capabilities',timeout=8)
                    if not verified.get('device'):raise PermissionError(_ui('Сервер не подтвердил устройство'))
                    return False,None
                def done(result):
                    required,session=result
                    if required and not session:
                        mfa.setChecked(True);otp.setFocus();msg.setText(_ui('Этот вычислитель требует шестизначный код TOTP.'));return
                    candidate['mfa']=required
                    if session:self.sessions[ident]=session['session_token'];self.monitoring.clear()
                    else:self.sessions.pop(ident,None)
                    self.tokens[ident]=key;warning=''
                    if persist:
                        try:candidate['token']=base64.b64encode(settings.crypt(key.encode(),True)).decode()
                        except Exception:warning=_ui(' · DPAPI недоступен, токен только в памяти')
                    self.profiles[ident]=candidate;self.pid=ident;self.settings['compute_id']=ident;self.save_settings()
                    if session and persist:
                        try:settings.remember_session(candidate,session)
                        except OSError:pass
                    self.reload_profiles();w.close();self.status.set(_ui('Подключение сохранено')+warning)
                request(work,done)
            except Exception as e:msg.setText(user_error(e))
        saved.currentIndexChanged.connect(lambda _:populate(self.profiles.get(saved.currentData(),{})));buttons.extend([button(row,p['label'],lambda p=p:preset(p)) for p in SHORTCUT_PRESETS.values()] + [button(row,_ui('Сохранить и подключить'),save)]);populate(self.profiles.get(saved.currentData(),{}));w.show()
    def model_catalog(self,backend=None,label=None):
        backend=backend or self.backend
        if not isinstance(backend,Managed):return self.status.set(_ui('Выберите RKT AI Server'))
        api=backend.api;w,l=dialog(self,_ui('Модели · ')+str(label or self.profiles[self.pid]['label']),(1240,670))
        overview=card(l,_ui('Состояние каталога'));summary=text(_ui('Получение данных…'));overview.addWidget(summary)
        view,model=table([_ui('Модель'),_ui('В памяти'),_ui('Закреплена'),'VRAM',_ui('Размер'),_ui('Архитектура'),_ui('Квантизация'),_ui('Контекст'),_ui('Возможности')],w)
        for i,width in enumerate((245,110,110,95,95,110,105,90,160)):view.horizontalHeader().resizeSection(i,width)
        search,count=table_search(l,view,model,_ui('Поиск модели, архитектуры, квантизации…'));l.addWidget(view,1)
        detail=card(l,_ui('Выбранная модель'));info=text(_ui('Выберите модель в каталоге.'));detail.addWidget(info)
        msg=status_text();l.addWidget(msg);row=action_row(l);buttons=[];request,busy=locked(self,w,msg,buttons);records={};details_enabled=[True];outcome=['']
        def selection(*_):
            name=selected(view,model);m=records.get(name)
            components='\n'.join(str(x.get('role'))+': '+str(x.get('file'))+' · '+gib(x.get('size_bytes')) for x in (m or {}).get('components',[]))
            info.setText((f'{name}' + ' · ' + f'{m.get('backend', '—')}' + ' · ' + f'{m.get('architecture') or '—'}' + ' / ' + f'{m.get('quantization') or '—'}' + _ui('\nВ памяти: ') + f'{model_row(m)[1]}' + _ui(' · Закреплена: ') + f'{model_row(m)[2]}' + ' · VRAM: ' + f'{gib(m.get('vram_bytes'))}' + _ui(' · Размер: ') + f'{gib(m.get('size_bytes'))}' + _ui(' · Контекст: ') + f'{m.get('context_limit') or '—'}' + _ui('\nПараметры движка: ') + f'{m.get('runtime_options') or '—'}')+('\n'+components if components else '') if m else _ui('Выберите модель в каталоге.'))
            if not busy[0] and not watcher.ident:
                controllable=bool(m and m.get('backend') not in ('comfy','supervisor'))
                load.setEnabled(controllable);unload.setEnabled(controllable)
        def refresh(details=False):
            if watcher.ident:return
            if details:details_enabled[0]=True
            def loaded(d):
                records.clear();records.update((m['id'],m) for m in d.get('models',[]));model.replace([(name,model_row(m)) for name,m in records.items()]);active=sum(m.get('resident') is True for m in records.values());pins=sum(bool(m.get('pinned')) for m in records.values());known=[m['vram_bytes'] for m in records.values() if m.get('resident') is True and isinstance(m.get('vram_bytes'),(float,int))];summary.setText((_ui('Моделей: ') + f'{len(records)}' + _ui('    ·    В памяти: ') + f'{active}' + _ui('    ·    Закреплено: ') + f'{pins}' + _ui('    ·    VRAM моделей: ') + f'{(gib(sum(known)) if known else '—')}' + _ui('\nПо умолчанию: ') + f'{d.get('configured', '—')}'));msg.setText(outcome[0] or _ui('Каталог обновлён'));selection()
            request(lambda:api.call(BASE+'models?details='+str(int(details_enabled[0])),timeout=120),loaded)
        def completed(value):
            outcome[0]=value;refresh()
        def action(a):
            name=selected(view,model)
            if name and not watcher.ident:
                outcome[0]='';request(lambda:api.call(BASE+'models',{'model':name,'action':a}),watcher.start)
        buttons.append(button(row,_ui('Обновить'),refresh));buttons.append(button(row,_ui('Подробности'),lambda:refresh(True)));load=button(row,_ui('Загрузить и закрепить'),lambda:action('load'));unload=button(row,_ui('Выгрузить'),lambda:action('unload'));buttons.extend([load,unload]);watcher=JobWatch(self,w,api,msg,completed,buttons);view.selectionModel().currentChanged.connect(selection)
        refresh();w.show()
    def models_panel(self):
        if not isinstance(self.backend,Managed):return self.status.set(_ui('Выберите RKT AI Server'))
        backend=self.backend;api=backend.api;label=self.profiles[self.pid]['label'];w,l=dialog(self,_ui('Резидентность · ')+label,(680,570));overview=card(l,_ui('Фактическое состояние'));actual=text(_ui('Получение состояния…'));overview.addWidget(actual);form=form_section(l,_ui('Профиль резидентности'),_ui('Закрепление — желаемое состояние. Фактическое размещение определяет backend.'));profile=choices(['auto','professional','quality','fast','off']);target=choices(['image','video','none']);form.addRow(_ui('Профиль'),profile);form.addRow(_ui('Медиа-цель'),target);flags=card(l,_ui('Применение'));warm=check(_ui('Прогреть сейчас'),True);restore=check(_ui('Восстановить при запуске'),True);flags.addWidget(warm);flags.addWidget(restore);msg=status_text();l.addWidget(msg);buttons=[];request,_=locked(self,w,msg,buttons);result=['']
        def loaded(d):
            p=d.get('profile',{});profile.setCurrentIndex(profile.findData(p.get('profile','auto')));target.setCurrentIndex(target.findData(p.get('target','image')));restore.setChecked(p.get('restore',True));llm=d.get('llm',{});resident=llm.get('resident') or [];names=[str(x.get('name',x.get('id',x.get('model','?')))) for x in resident if isinstance(x,dict)];actual.setText('LLM: '+str(llm.get('model','—'))+_ui('\nВ памяти: ')+(', '.join(names) if names else _ui('Нет подтверждённых моделей'))+_ui('\nЗакреплено: ')+(', '.join(map(str,p.get('pins') or [])) or '—'));msg.setText(result[0] or _ui('Настройки получены · ')+label)
        def refresh(value):
            result[0]=value;request(backend.status,loaded)
        def save():
            body={'profile':profile.currentData(),'target':target.currentData(),'warm':warm.isChecked(),'restore':restore.isChecked()};result[0]='';request(lambda:api.call(BASE+'profile',body),watcher.start)
        row=action_row(l);buttons.append(button(row,_ui('Обновить'),lambda:refresh('')));button(row,_ui('Каталог моделей'),lambda:self.model_catalog(backend,label));buttons.append(button(row,_ui('Применить профиль'),save));watcher=JobWatch(self,w,api,msg,refresh,buttons);request(backend.status,loaded);w.show()
    def capabilities_panel(self):
        if not isinstance(self.backend,Managed):return self.status.set(_ui('Выберите RKT AI Server'))
        api=self.backend.api;w,l=dialog(self,_ui('Возможности сервера'),(860,620));tabs=W.QTabWidget();l.addWidget(tabs,1);page=W.QWidget();pl=W.QVBoxLayout(page);view,model=table([_ui('Параметр'),_ui('Значение')],page);table_search(pl,view,model);pl.addWidget(view,1);tabs.addTab(page,_ui('Обзор'));v=multiline(_ui('Получение данных…'),True);tabs.addTab(v,_ui('Ответ API (JSON)'))
        def loaded(d):
            if not isValid(w):return
            def walk(obj,prefix=''):
                if isinstance(obj,dict):
                    for k,val in obj.items():yield from walk(val,prefix+'.'+k if prefix else k)
                else:yield prefix,json.dumps(obj,ensure_ascii=False) if isinstance(obj,(list,dict)) else str(obj)
            model.replace([(k,(k,val)) for k,val in walk(d)]);v.setPlainText(json.dumps(d,ensure_ascii=False,indent=2))
        self.async_call(lambda:api.call(BASE+'capabilities'),loaded,lambda e:v.setPlainText(str(e)) if isValid(w) else None);w.show()
    def attachment_panel(self):
        cid=self.cid
        if not cid:return self.status.set(_ui('Выберите чат'))
        w,l=dialog(self,_ui('Вложения сообщения'),(650,380));view,model=table([_ui('Файл'),_ui('Путь')],w);table_search(l,view,model);l.addWidget(view,1);row=action_row(l)
        def refresh():model.replace([(str(i),(Path(p).name,str(p))) for i,p in enumerate(self.files)] if self.cid==cid else [])
        def add():
            if self.cid==cid:self.add_files(W.QFileDialog.getOpenFileNames(w,_ui('Добавить вложения'))[0]);refresh()
        def remove():
            i=selected(view,model)
            if self.cid==cid and i is not None:self.files.pop(int(i));self.update_files();self.cache_composer();refresh()
        def preview():
            i=selected(view,model)
            if self.cid==cid and i is not None:qt_preview.show(w,self.files[int(i)])
        button(row,_ui('Добавить'),add);button(row,_ui('Удалить'),remove);button(row,_ui('Предпросмотр'),preview);refresh();w.show()
    def message_queue(self):
        if not self.cid:return
        from .checklist_queue import project_root, read_checklist
        cid=self.cid
        w,l=dialog(self,_ui('Очередь сообщений'),(820,460))
        l.addWidget(text(_ui('Включите «Следующее задание» в чате для последовательного запуска пунктов Markdown.')))
        view,model=table([_ui('Статус'),_ui('Сообщение или пункт чек-листа'),_ui('Вложения')],w)
        table_search(l,view,model)
        l.addWidget(view,1)
        feedback=text('')
        feedback.setWordWrap(True)
        l.addWidget(feedback)
        row=action_row(l)
        states={'pending':_ui('Ожидает'),'dispatching':_ui('Выполняется'),'attention':_ui('Требуется внимание')}
        def refresh():
            rows=self.ux.queued(cid)
            model.replace([(r['id'],(states[r['state']],(r.get('checklist') or {}).get('title',r['text'])[:250],len(r['files']))) for r in rows])
            if rows and rows[0].get('notice'):
                feedback.setText(rows[0]['notice'])
        def load():
            try:
                c=self.store.chat(cid)
                root=project_root(c,self.store.space(c['space']))
                filename=W.QFileDialog.getOpenFileName(w,_ui('Загрузить чек-лист'),str(root),'Markdown (*.md *.markdown)')[0]
                if not filename:
                    return
                count=self.ux.enqueue_checklist(cid,read_checklist(root,filename))
                if count:
                    armed=self.queue_mode.get() if self.cid==cid else self.ux.get(cid).get('checklist_armed',False)
                    self.ux.update(cid,checklist_armed=armed)
                    feedback.setText((_ui('Добавлено или обновлено: ') + f'{count}' + '. ')+(_ui('Автозапуск включён.') if armed else _ui('Включите «Следующее задание» в чате.')))
                else:
                    feedback.setText(_ui('Новых незакрытых пунктов нет.'))
                refresh()
            except (OSError,ValueError) as error:
                feedback.setText(user_error(error))
        def cancel():
            i=selected(view,model)
            if not i:
                return
            try:
                self.ux.cancel_queue(cid,i)
                feedback.clear()
                refresh()
            except ValueError as error:
                feedback.setText(user_error(error))
        def dispatch():
            c=self.store.chat(cid)
            if self.runs.active(cid) or c['status'] not in ('idle','done','responded'):
                feedback.setText(_ui('Завершите или продолжите текущую задачу.'))
                return
            self._session_queue.add(cid);self.dispatch_queued(cid,manual=True);refresh()
        button(row,_ui('Загрузить чек-лист…'),load)
        button(row,_ui('Отправить следующее'),dispatch)
        button(row,_ui('Удалить из очереди'),cancel)
        timer=C.QTimer(w)
        timer.timeout.connect(refresh)
        timer.start(1500)
        refresh()
        w.show()
    def all_servers(self):
        w,l=dialog(self,_ui('Мониторинг всех вычислителей'),(1240,670));summary=card(l,_ui('Состояние парка'));overview=text(_ui('Получение данных…'));summary.addWidget(overview);view,model=table([_ui('Сервер'),_ui('Связь'),'CPU %',_ui('RAM МиБ'),'GPU %',_ui('VRAM МиБ'),_ui('ток/с'),_ui('Очередь / работа')],w);table_search(l,view,model,_ui('Поиск вычислителя…'));l.addWidget(view,1);details=card(l,_ui('Выбранный вычислитель'));detail=text(_ui('Выберите сервер.'));details.addWidget(detail);row=action_row(l);pending=set();rows={};telemetry={};catalogs={};catalog_time={}
        def render(*_):
            if not isValid(w):return
            model.replace(list(rows.items()));online=sum(x[1]=='Подключён' for x in rows.values());offline=sum(x[1]=='Нет связи' for x in rows.values());overview.setText((_ui('Всего: ') + f'{len(rows)}' + _ui('    ·    Подключено: ') + f'{online}' + _ui('    ·    Нет связи: ') + f'{offline}' + _ui('    ·    Ожидают замера: ') + f'{len(pending)}'));pid=selected(view,model);d=telemetry.get(pid,{})
            if not pid:detail.setText(_ui('Выберите сервер.'));return
            g=d.get('gpu') or [];llm=d.get('llm') or {}
            gpu_lines=[(f'{v.get('name') or v.get('model') or 'GPU ' + str(i)}' + ' · ' + f'{v.get('temperature', '—')}' + ' °C · ' + f'{v.get('power_w', '—')}' + _ui(' Вт · ') + f'{v.get('used_mib', '—')}' + '/' + f'{v.get('total_mib', '—')}' + _ui(' МиБ')) for i,v in enumerate(g)]
            names=[str(x.get('name',x.get('id',x.get('model','?')))) for x in llm.get('resident',[]) if isinstance(x,dict)]
            lines=[str(rows.get(pid,('—',))[0])+' · '+str(llm.get('model','—')), _ui('В памяти: ')+(', '.join(names) or _ui('Нет подтверждённых моделей'))]
            for m in catalogs.get(pid,[]):
                if not m.get('configured') and m.get('role')!='supervisor':continue
                lines.append((_ui('Супервизор: ') if m.get('role')=='supervisor' else _ui('Модель: '))+str(m.get('id','—'))+' · '+str(m.get('architecture') or '—')+' · '+str(m.get('quantization') or '—')+' · '+gib(m.get('size_bytes')))
                lines.append(_ui('Контекст: ')+str(m.get('context_limit') or '—')+_ui(' · Параметры: ')+str(m.get('runtime_options') or '—')+' · LoRA: '+str(m.get('adapter') or '—'))
            detail.setText('\n'.join(lines+gpu_lines) if d else _ui('Нет доступной телеметрии'))
            if d and time.monotonic()-catalog_time.get(pid,-1000)>60:
                catalog_time[pid]=time.monotonic()
                try:b=self.backend_for(self.profiles[pid])
                except Exception:return
                if isinstance(b,Managed):
                    def loaded(result,pid=pid):
                        catalogs[pid]=result.get('models',[])
                        if isValid(w):render()
                    def failed(error,pid=pid):catalogs[pid]=[]
                    self.async_call(lambda b=b:b.api.call(BASE+'models?details=1',timeout=120),loaded,failed,guard=False)
        def refresh():
            for pid in list(rows):
                if pid not in self.profiles:rows.pop(pid,None);telemetry.pop(pid,None)
            for p in list(self.profiles.values()):
                pid=p['id'];name=p['label'];rows.setdefault(pid,(name,'—','—','—','—','—','—','—'))
                if pid in pending:continue
                try:b=self.backend_for(p)
                except Exception:rows[pid]=(name,_ui('Вход нужен'),'—','—','—','—','—','—');telemetry.pop(pid,None);continue
                pending.add(pid)
                def done(d,pid=pid,name=name):
                    pending.discard(pid)
                    if not isValid(w) or pid not in self.profiles:return
                    telemetry[pid]=d;g=(d.get('gpu') or [{}])[0];m=d.get('ram') or {};u=(d.get('generation') or {}).get('last') or {};q=d.get('queue_counts') or {};rows[pid]=(name,_ui('Подключён') if (d.get('llm') or {}).get('ok') else 'API / LLM ?', (d.get('cpu') or {}).get('percent','—'),f"{m.get('used_mib','—')}/{m.get('total_mib','—')}",g.get('utilization','—'),f"{g.get('used_mib','—')}/{g.get('total_mib','—')}",u.get('tokens_per_second',u.get('effective_tokens_per_second','—')),f"{q.get('queued','—')}/{q.get('running','—')}");render()
                def fail(e,pid=pid,name=name):
                    pending.discard(pid)
                    if not isValid(w):return
                    rows[pid]=(name,_ui('Нет связи'),'—','—','—','—','—','—');telemetry.pop(pid,None);render()
                self.async_call(b.status,done,fail,guard=False)
            render()
        def manage():
            pid=selected(view,model);value=next((k for k,v in self.profile_ids.items() if v==pid),'')
            if value:self.compute_label.set(value);self.select_compute();w.close()
        button(row,_ui('Управлять выбранным сервером'),manage);button(row,_ui('Обновить'),refresh);view.selectionModel().currentChanged.connect(lambda *_:C.QTimer.singleShot(0,lambda:render() if isValid(w) else None));view.doubleClicked.connect(lambda *_:manage());timer=C.QTimer(w);timer.timeout.connect(refresh);timer.start(3000);refresh();w.show()
    def _workspace_for_dialog(self):
        if not self.sid:raise ValueError(_ui('Выберите пространство'))
        s=self.store.space(self.sid)
        if s.get('assistant_only'):raise ValueError(_ui('Assistant не использует инфраструктурные инструменты'))
        return s
    def _registry_form(self,which):
        s=self._workspace_for_dialog();credentials=which=='credential_registry';title=_ui('Учётные данные') if credentials else _ui('Подключения к инфраструктуре');w,l=dialog(self,title+' · '+s['title'],(1040,650));l.addWidget(text(_ui('Редактируются именованные ссылки и настройки. Пароли в редактор не вводятся.')));tabs=W.QTabWidget();l.addWidget(tabs,1);page=W.QWidget();pl=W.QVBoxLayout(page);headers=[_ui('Имя'),_ui('Авторизация'),_ui('Путь')] if credentials else [_ui('Имя'),'DNS / IP',_ui('Авторизация'),_ui('Пользователь'),_ui('Описание')];view,model=table(headers,page);table_search(pl,view,model);pl.addWidget(view,1);tabs.addTab(page,_ui('Список'));v=multiline(json.dumps(s.get(which,{}),ensure_ascii=False,indent=2));tabs.addTab(v,_ui('JSON · расширенный режим'));msg=status_text();l.addWidget(msg);row=action_row(l)
        def read():
            raw=json.loads(v.toPlainText())
            if not isinstance(raw,dict) or not all(isinstance(x,dict) for x in raw.values()):raise ValueError(_ui('Ожидается объект именованных записей'))
            return raw
        def refresh(*_):
            if tabs.currentIndex()!=0:return
            try:
                raw=read();model.replace([(k,(k,x.get('auth',''),x.get('path','')) if credentials else (k,x.get('host',''),x.get('auth',''),x.get('user',''),x.get('description',''))) for k,x in raw.items()]);msg.setText((f'{len(raw)}' + _ui(' записей · сохраните изменения после редактирования')))
            except Exception as e:msg.setText(user_error(e));tabs.setCurrentWidget(v)
        def write(raw):v.setPlainText(json.dumps(raw,ensure_ascii=False,indent=2));tabs.setCurrentIndex(0);refresh()
        def validate(raw):
            current=self.store.space(s['id'])
            if credentials:
                raw=validate_credentials(current['root'],raw);validate_targets(current['root'],current.get('targets',{}),raw)
            else:validate_targets(current['root'],raw,current.get('credential_registry',{}))
            return raw
        def save():
            try:
                current=self.store.space(s['id']);current[which]=validate(read());self.store.save_space(current);w.close();self.status.set(_ui('Реестр сохранён'))
            except Exception as e:msg.setText(user_error(e))
        def edit(oldkey=None):
            raw=read();old=raw.get(oldkey,{}) if oldkey else {};d,dl=dialog(self,_ui('Ссылка учётных данных') if credentials else _ui('Подключение'),(760,650));f=form_section(dl,_ui('Идентификатор и авторизация'));n=field(f,_ui('Имя'),oldkey or '');n.setReadOnly(bool(oldkey));allowed=sorted(AUTH_TYPES-{'ssh_agent','winrm_current'}) if credentials else sorted(AUTH_TYPES);a=choices(allowed,old.get('auth'));f.addRow(_ui('Авторизация'),a)
            if credentials:
                path=field(f,_ui('Путь к файлу'),old.get('path',''));button(dl,_ui('Выбрать файл'),lambda:path.setText(W.QFileDialog.getOpenFileName(d,_ui('Файл учётных данных'),s['root'])[0] or path.text()))
            else:
                h=field(f,'DNS / IP',old.get('host',''));u=field(f,_ui('Пользователь'),old.get('user',''));port=field(f,_ui('Порт'),old.get('port',''));cref=choices(['']+list(self.store.space(s['id']).get('credential_registry',{})),old.get('credential_ref',''));f.addRow(_ui('Ссылка credentials'),cref);direct=field(f,_ui('Прямой путь credential'),old.get('credential','') if not old.get('credential_ref') else '');hk=field(f,_ui('Отпечаток PuTTY'),old.get('hostkey',''));desc=field(f,_ui('Описание'),old.get('description',''));ssl=check(_ui('TLS для WinRM'),old.get('ssl',True));dl.addWidget(ssl);ep=multiline(json.dumps(old.get('endpoints',{}),ensure_ascii=False,indent=2));f.addRow('HTTPS endpoints (JSON)',ep)
                via=field(f,_ui('WinRM через узел'),old.get('via',''));via.setToolTip(_ui('Необязательно: DNS/IP промежуточного узла, тот же доменный credential.'))
            error=status_text();dl.addWidget(error)
            def apply():
                try:
                    current=read();key=n.text().strip()
                    if credentials:value={'auth':a.currentData(),'path':path.text().strip()}
                    else:
                        value={k:x for k,x in {'host':h.text().strip(),'auth':a.currentData(),'user':u.text().strip(),'description':desc.text().strip(),'credential_ref':cref.currentData(),'hostkey':hk.text().strip()}.items() if x}
                        if direct.text().strip() and not value.get('credential_ref'):value['credential']=direct.text().strip()
                        if port.text().strip():value['port']=int(port.text())
                        if value['auth'].startswith('winrm'):
                            value['ssl']=ssl.isChecked()
                            if via.text().strip():value['via']=via.text().strip()
                        if value['auth'].startswith('https'):value['endpoints']=json.loads(ep.toPlainText())
                    if not oldkey and key in current and W.QMessageBox.question(d,_ui('Заменить'),_ui('Заменить существующую запись?'))!=W.QMessageBox.StandardButton.Yes:return
                    current[key]=value
                    # Preserve the existing save-time cross-reference validation;
                    # credentials can be staged before related targets are edited.
                    if credentials:validate_credentials(s['root'],current)
                    else:validate_targets(s['root'],current,self.store.space(s['id']).get('credential_registry',{}))
                    write(current);d.close()
                except Exception as e:error.setText(user_error(e))
            button(dl,_ui('Сохранить запись'),apply);d.show()
        def remove():
            key=selected(view,model)
            if key is not None:
                raw=read();raw.pop(key,None);write(raw)
        bar=W.QHBoxLayout();pl.addLayout(bar);button(bar,_ui('Добавить'),edit);button(bar,_ui('Изменить'),lambda:edit(selected(view,model)) if selected(view,model) else None);button(bar,_ui('Удалить'),remove);view.doubleClicked.connect(lambda *_:edit(selected(view,model)) if selected(view,model) else None)
        if not credentials:button(row,_ui('Учётные данные'),self.credentials_dialog);button(row,_ui('Знания'),self.knowledge_dialog)
        button(row,_ui('Сохранить реестр'),save);tabs.currentChanged.connect(refresh);refresh();w.show()
    def credentials_dialog(self):return self._registry_form('credential_registry')
    def target_dialog(self):return self._registry_form('targets')
    def script_dialog(self):
        s=self._workspace_for_dialog();w,l=dialog(self,_ui('Локальные сценарии · ')+s['title'],(720,550));form=form_section(l);existing=choices(['']+list(s.get('scripts',{})));form.addRow(_ui('Зарегистрированный сценарий'),existing);n=field(form,'ID');desc=field(form,_ui('Описание'));path=field(form,_ui('Путь к .ps1'));params=multiline('{}');form.addRow(_ui('Параметры JSON: имя → regex'),params);auto=check(_ui('Разрешить автоматический запуск'));l.addWidget(auto);msg=status_text();l.addWidget(msg);row=action_row(l)
        def pick():
            k=existing.currentData();v=s.get('scripts',{}).get(k,{});n.setText(k);desc.setText(v.get('description',''));path.setText(v.get('path',''));params.setPlainText(json.dumps(v.get('params',{}),ensure_ascii=False,indent=2));auto.setChecked(v.get('auto',False))
        existing.currentIndexChanged.connect(lambda _:pick())
        def browse():
            p=W.QFileDialog.getOpenFileName(w,_ui('Выбрать скрипт'),s['root'],'PowerShell (*.ps1)')[0]
            if p:path.setText(p)
        def save():
            try:
                key=n.text().strip();p=Path(path.text()).resolve(strict=True);data=json.loads(params.toPlainText());root=Path(s['root']).resolve()
                if not re.fullmatch(r'[A-Za-z0-9_-]{1,60}',key) or not p.is_relative_to(root) or p.suffix.lower()!='.ps1' or sensitive(p):raise ValueError(_ui('Некорректный ID или путь'))
                if not isinstance(data,dict) or not all(re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*',k) and isinstance(v,str) for k,v in data.items()):raise ValueError(_ui('Некорректные параметры'))
                for v in data.values():re.compile(v)
                if auto.isChecked() and W.QMessageBox.question(w,_ui('Автоматический запуск'),_ui('Разрешить этот проверенный сценарий без подтверждения каждой команды?'))!=W.QMessageBox.StandardButton.Yes:return
                current=self.store.space(s['id']);current.setdefault('scripts',{})[key]={'description':desc.text(),'path':str(p),'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'params':data,'required':list(data),'auto':auto.isChecked()};self.store.save_space(current);w.close()
            except Exception as e:msg.setText(user_error(e))
        def remove():
            current=self.store.space(s['id']);key=n.text().strip()
            if key in current.get('scripts',{}):del current['scripts'][key];self.store.save_space(current);w.close()
        button(row,_ui('Выбрать файл'),browse);button(row,_ui('Зарегистрировать'),save);button(row,_ui('Отозвать по ID'),remove);w.show()
    def knowledge_dialog(self):
        s=self._workspace_for_dialog();k=infra.Knowledge(s['root'],self.store.path.parent/'knowledge',s['id']);w,l=dialog(self,_ui('Знания · ')+s['title'],(980,650));row=W.QHBoxLayout();l.addLayout(row);q=W.QLineEdit();q.setPlaceholderText(_ui('Поиск в документации и памяти'));row.addWidget(q,1);tabs=W.QTabWidget();l.addWidget(tabs,1);out=multiline('',True);tabs.addTab(out,_ui('Документация'));f=W.QWidget();fl=W.QVBoxLayout(f);view,model=table([_ui('Тип'),_ui('Объект'),_ui('Источник'),_ui('Актуальность')],f);fl.addWidget(view,1);bar=W.QHBoxLayout();fl.addLayout(bar);tabs.addTab(f,_ui('Факты и решения'));msg=status_text(s['root']);l.addWidget(msg);rows={};buttons=[];request,_=locked(self,w,msg,buttons)
        def facts():
            rows.clear();rows.update((v['id'],v) for v in k.facts(q.text()));model.replace([(i,(v['kind'],v['subject'],v['source']+':'+str(v['line']),v['freshness'])) for i,v in rows.items()])
        def search():
            facts();value=q.text().strip()
            if value:
                from .infra_catalog import Catalog
                catalog=Catalog(s)
                request(lambda:(catalog.lookup(value),catalog.status()),lambda v:(
                    out.setPlainText(v[0] or _ui('Нет совпадений в каталоге')),msg.setText(_ui('Индекс: ')+v[1])))
        def edit(old=None):
            old=old or {};d,dl=dialog(self,_ui('Факт с источником'),(700,520));form=form_section(dl,_ui('Источник и содержание'));kind=choices(['server','network','project','repository','deployment','decision','note'],old.get('kind','note'));form.addRow(_ui('Тип'),kind);subject=field(form,_ui('Объект'),old.get('subject',''));value=multiline(old.get('value',''));form.addRow(_ui('Факт / решение'),value);source=field(form,_ui('Документ'),old.get('source',''));line=W.QSpinBox();line.setRange(1,10000000);line.setValue(old.get('line',1));form.addRow(_ui('Строка'),line);error=status_text();dl.addWidget(error)
            def save():
                try:k.put_fact(kind.currentData(),subject.text(),value.toPlainText(),source.text(),line.value(),old.get('id'));d.close();facts()
                except Exception as e:error.setText(user_error(e))
            button(dl,_ui('Выбрать документ'),lambda:source.setText(W.QFileDialog.getOpenFileName(d,_ui('Документ'),s['root'])[0] or source.text()));button(dl,_ui('Сохранить'),save);d.show()
        def remove():
            i=selected(view,model)
            if i and W.QMessageBox.question(w,_ui('Удаление'),_ui('Удалить выбранный факт?'))==W.QMessageBox.StandardButton.Yes:k.delete_fact(i);facts()
        from .infra_catalog import Catalog
        msg.setText(_ui('Индекс: ')+Catalog(s).status())
        buttons.append(button(row,_ui('Поиск'),search));button(bar,_ui('Добавить'),edit);button(bar,_ui('Изменить'),lambda:edit(rows[selected(view,model)]) if selected(view,model) else None);button(bar,_ui('Удалить'),remove);facts();w.show()
    def history_metrics(self):
        if not isinstance(self.backend,Managed):return self.status.set(_ui('Выберите RKT AI Server'))
        from .monitor_chart import MonitorChart
        api=self.backend.api;w,l=dialog(self,_ui('История нагрузки · ')+self.profiles[self.pid]['label'],(1100,700));tools=W.QHBoxLayout();l.addLayout(tools);tools.addWidget(text(_ui('Период')));period=combo([(900,_ui('15 минут')),(3600,_ui('1 час')),(21600,_ui('6 часов')),(86400,_ui('24 часа')),(0,_ui('Все доступные замеры'))],3600);tools.addWidget(period,1);tools.addWidget(text('GPU'));gpu=W.QComboBox();tools.addWidget(gpu,1);period.setAccessibleName(_ui('Период'));gpu.setAccessibleName(_ui('Видеокарта'));chart=MonitorChart();chart.p=self.pal;chart.period=3600;l.addWidget(chart,1);msg=status_text(_ui('Получение замеров…'));l.addWidget(msg);busy=[False];auto=check(_ui('Автообновление'),True);tools.addWidget(auto)
        def change(*_):
            chart.period=period.currentData() or 0;chart.gpu_index=max(0,gpu.currentIndex());chart.rebuild();msg.setText((f'{len(chart.visible_samples)}' + ' / ' + f'{len(chart.samples)}' + _ui(' замеров · наведите курсор или используйте стрелки')))
        def refresh():
            if busy[0]:return
            busy[0]=True
            def done(d):
                busy[0]=False
                if not isValid(w):return
                samples=[r for r in (d.get('samples') or []) if isinstance(r,dict)];names={}
                for x in samples:
                    for i,g in enumerate(x['gpu'] if isinstance(x.get('gpu'),list) else []):
                        if isinstance(g,dict):names[i]=str(g.get('name') or g.get('model') or f'GPU {i}')
                previous=gpu.currentIndex();block=C.QSignalBlocker(gpu);gpu.clear();gpu.addItems([names.get(i,f'GPU {i}') for i in range(max(names,default=-1)+1)] or [_ui('Нет данных GPU')]);gpu.setCurrentIndex(min(max(0,previous),gpu.count()-1));del block;chart.samples=list(samples);change()
            def fail(e):
                busy[0]=False
                if isValid(w):msg.setText(_ui('Не удалось обновить замеры. Нажмите «Обновить».'))
            self.async_call(lambda:api.call(BASE+'metrics/history?limit=2880'),done,fail,guard=False)
        period.currentIndexChanged.connect(change);gpu.currentIndexChanged.connect(change);button(tools,_ui('Обновить'),refresh);timer=C.QTimer(w);timer.timeout.connect(lambda:refresh() if w.isVisible() and not w.isMinimized() and auto.isChecked() else None);timer.start(5000);refresh();w.show()
