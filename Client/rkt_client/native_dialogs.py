"""Native Qt dialogs for common operator workflows. Service contracts remain unchanged."""
from rkt_qt.language import text as _ui
from .api import user_error
from pathlib import Path
import time,uuid,tempfile,shutil,json,sys
from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from shiboken6 import isValid
from . import assistant,git_ui,settings,update
from .compute import CHAT_CONTEXTS,Managed,check_scope,chat_contexts,compute_allowed,preferred_context
from .interaction import controls,ENUM_LABELS
from .ux_store import ACTIVE,rejected_chat_context
from .api import download_path
from rkt_qt.models import RecordTable, table as base_table
from .dialog_ui import dialog as make_dialog, form_section, card, action_row, decorate_button, table_search, StatusDelegate, scroll_page
Qt=C.Qt

def dialog(owner,title,size=(640,440)):
    return make_dialog(owner.window,title,size)

def text(value=''):
    l=W.QLabel(str(value));l.setTextFormat(Qt.TextFormat.PlainText);l.setWordWrap(True);return l

def status_text(value=''):
    l=text(value);l.setProperty('role','dialogStatus');return l

def combo(values,current=None):
    w=W.QComboBox()
    for key,label in values:w.addItem(str(label),key)
    i=w.findData(current)
    if i>=0:w.setCurrentIndex(i)
    return w

def button(layout,title,fn):
    b=decorate_button(W.QPushButton(title))
    def invoke(_=False):
        try:fn()
        except Exception as e:W.QMessageBox.critical(b.window(),_ui('Ошибка'),str(e))
    b.clicked.connect(invoke);owner=getattr(layout,"_rkt_dialog",None)
    if owner:owner.add_action(b)
    else:layout.addWidget(b)
    return b

def table(headers,parent):
    view=base_table(headers);view.setParent(parent);model=view.model()
    for i,name in enumerate(headers):
        if name in (_ui('Статус'),_ui('Состояние'),_ui('Связь'),_ui('В памяти'),_ui('Закреплена'),_ui('Тип')):
            view.setItemDelegateForColumn(i,StatusDelegate(view))
    view.horizontalHeader().setMinimumSectionSize(65)
    return view,model

def selected(view,model):
    i=view.currentIndex();return model.rows[i.row()][0] if i.isValid() and i.row()<len(model.rows) else None

class NativeDialogs:
    def request_totp(self, profile):
        window, content = dialog(self, _ui('Вход на ') + profile['label'], (460, 300))
        window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        content.addWidget(text(_ui('Введите шестизначный код из приложения-аутентификатора. Код обновляется каждые 30 секунд.')))
        code = W.QLineEdit()
        code.setAccessibleName(_ui('Код из приложения-аутентификатора'))
        code.setPlaceholderText('000000')
        code.setMaxLength(6)
        code.setAlignment(Qt.AlignmentFlag.AlignCenter)
        code.setValidator(G.QRegularExpressionValidator(C.QRegularExpression('[0-9]{6}'), code))
        font = code.font()
        font.setPointSize(21)
        font.setLetterSpacing(G.QFont.SpacingType.AbsoluteSpacing, 5)
        code.setFont(font)
        content.addWidget(code)

        from .edition import ENROLLMENT, ROOTS, CORPORATE

        files=ENROLLMENT.get((profile['id'],profile['address']))
        if files and all((settings.ROOT/name).is_file() for name in files):
            enrollment=settings.ROOT/files[0]
            setup = decorate_button(W.QPushButton(_ui('Настроить аутентификатор')))
            def open_setup():
                started, _ = C.QProcess.startDetached(sys.executable, [str(enrollment)])
                if not started:
                    W.QMessageBox.information(window, _ui('Настройка TOTP'), _ui('Не удалось открыть локальную настройку аутентификатора.'))
            setup.clicked.connect(open_setup)
            content.addWidget(setup, 0, Qt.AlignmentFlag.AlignLeft)
        else:
            help_text = text(_ui('Если устройство ещё не настроено, запросите ключ настройки у администратора вычислителя.'))
            help_text.setProperty('role', 'muted')
            content.addWidget(help_text)
        content.addStretch()
        button(content, _ui('Отмена'), window.reject)
        sign_in = button(content, _ui('Войти'), window.accept)
        sign_in.setProperty('role', 'primary')
        sign_in.setDefault(True)
        sign_in.setEnabled(False)
        def validate_code(value):
            valid=code.hasAcceptableInput()
            sign_in.setEnabled(valid)
            code.setAccessibleDescription(_ui('Введите шесть цифр') if not valid else _ui('Код заполнен'))
            code.setProperty('incomplete',bool(value) and not valid)
            code.style().unpolish(code)
            code.style().polish(code)
        code.textChanged.connect(validate_code)
        code.setFocus()
        result = window.exec()
        value = code.text() if result == W.QDialog.DialogCode.Accepted and code.hasAcceptableInput() else None
        window.deleteLater()
        return value

    def activate_new(self,c,task='',files=()):
        self.sid=c['space'];self.reload_spaces();self.archived.set(False);self.search.set('');self.filter_server.set(False);self.all_chats=True;self.refresh();self.listbox.selection_set(c['id']);self.select_chat();self.input.clear();self.input.setPlainText(task);self.files=list(files);self.update_files();self.cache_composer()
    def settings_panel(self):
        w,l=dialog(self,_ui('Настройки'),(780,630));tabs=W.QTabWidget();l.addWidget(tabs,1)
        def page(title):
            v=W.QWidget();vl=W.QVBoxLayout(v);vl.setContentsMargins(4,10,4,4);vl.setSpacing(8)
            tabs.addTab(scroll_page(v),title)
            return vl
        def link(layout,title,description,fn):
            container=W.QFrame();container.setProperty('role','card')
            row=W.QHBoxLayout(container);row.setContentsMargins(13,9,13,9)
            copy=W.QVBoxLayout();copy.setSpacing(3)
            name=text(title);name.setProperty('role','section');copy.addWidget(name)
            detail=text(description);detail.setProperty('role','muted');copy.addWidget(detail)
            row.addLayout(copy,1)
            action=button(row,_ui('Открыть'),fn);action.setAccessibleName(title)
            layout.addWidget(container)
        from .settings import client_lock
        a=page(_ui('Общие'))
        link(a,_ui('Блокировка клиента · TOTP'),_ui('По желанию. Запрашивать код при запуске на этом компьютере.'),lambda:client_lock(w,True))
        link(a,_ui('Внешний вид'),_ui('Тема, цветовой акцент и масштаб текста.'),self.appearance);flags=card(a,_ui('Уведомления и интерфейс'))
        for name,key in [(_ui('Звуковые уведомления'),'notify_sound'),(_ui('Системные уведомления Windows'),'notify_windows')]:
            b=W.QCheckBox(name);b.setChecked(self.settings.get(key,True));b.toggled.connect(lambda checked,key=key:(self.settings.__setitem__(key,checked),self.save_settings()));flags.addWidget(b)
        tray=W.QCheckBox(_ui('При сворачивании убирать в системный трей'))
        tray.setChecked(self.settings.get('qt_minimize_to_tray',False))
        tray.toggled.connect(lambda v:(self.settings.__setitem__('qt_minimize_to_tray',v),self.save_settings()))
        flags.addWidget(tray)
        from .tray_panel import startup_key
        if sys.platform=='win32':
            autostart=W.QCheckBox(_ui('Запускать вместе с Windows в трее'))
            try:autostart.setChecked(startup_key())
            except OSError:autostart.setEnabled(False)
            def toggle_startup(enabled):
                try:startup_key(enabled)
                except OSError as error:
                    with C.QSignalBlocker(autostart):autostart.setChecked(not enabled)
                    self.show_error(error,modal=True)
            autostart.toggled.connect(toggle_startup);flags.addWidget(autostart)
        b=W.QCheckBox(_ui('Показывать панель вычислителя'));b.setChecked(self._inspector_preferred);b.toggled.connect(self.set_inspector);flags.addWidget(b);a.addStretch()
        a=page(_ui('Подключения'));link(a,_ui('Вычислители и токены'),_ui('Адреса, модели, авторизация и параметры API.'),self.connect_dialog);link(a,_ui('Каталог моделей'),_ui('Фактическое состояние и управление моделями.'),self.model_catalog);link(a,_ui('Резидентность'),_ui('Профили использования памяти.'),self.models_panel);a.addStretch()
        a=page(_ui('Пространства'));link(a,_ui('Параметры пространства'),_ui('Проект и разрешённые вычислители.'),lambda:self.space_dialog(True));link(a,_ui('Новое пространство'),_ui('Создание рабочего проекта.'),lambda:self.space_dialog(False))
        c=card(a,_ui('Инфраструктура и автоматизация'))
        grid=W.QGridLayout();c.addLayout(grid)
        for i,(name,fn) in enumerate(((_ui('Подключения'),self.target_dialog),(_ui('Учётные данные'),self.credentials_dialog),(_ui('Инструменты и расписания'),self.professional_dialog),(_ui('Локальные сценарии'),self.script_dialog))):
            slot=W.QHBoxLayout();button(slot,name,fn);grid.addLayout(slot,i//2,i%2)
        a.addStretch()
        a=page(_ui('Данные'));link(a,_ui('Обновление клиента'),_ui('GitLab и локальный пакет обновления.'),self.update_client);link(a,_ui('Папка данных'),_ui('Локальные настройки и история.'),self.open_data);link(a,_ui('Последняя ошибка'),_ui('Диагностика последней ошибки.'),lambda:self.show_error(getattr(self,'last_error',_ui('Нет зарегистрированных ошибок')),modal=True));a.addStretch();button(l,_ui('Готово'),w.close);w.show()
    def appearance(self):
        w,l=dialog(self,_ui('Внешний вид'),(620,550));form=form_section(l,_ui('Персонализация'))
        for name,var,values in [(_ui('Тема'),self.theme,['Dark','Light','System']),(_ui('Акцент'),self.accent,['Blue','Indigo','Emerald','Violet','Amber','Rose','Teal']),(_ui('Размер текста'),self.font_size,list(range(9,18)))]:
            c=combo([(v,ENUM_LABELS.get(v,str(v))) for v in values],var.get());c.currentIndexChanged.connect(lambda _,c=c,var=var:var.set(c.currentData()));form.addRow(name,c)
            if var is self.accent:accent_combo=c
        from . import qt_theme as T
        demo=card(l,_ui('Предпросмотр'),_ui('Пример карточки и основного действия.'));headline=text('RKT AI · Workspace');headline.setProperty('role','heading');demo.addWidget(headline);progress=W.QProgressBar();progress.setRange(0,100);progress.setValue(66);progress.setTextVisible(False);demo.addWidget(progress);sample=W.QLabel(_ui('Текст второго уровня'));sample.setProperty('role','muted');demo.addWidget(sample);swatches=W.QHBoxLayout();demo.addLayout(swatches)
        for name,(dark,light) in T.ACCENTS.items():
            sw=W.QPushButton();sw.setFixedSize(30,30);sw.setAccessibleName(ENUM_LABELS.get(name,name));sw.setToolTip(ENUM_LABELS.get(name,name));sw.setStyleSheet('background: '+dark+'; border-radius: 15px; border: 1px solid '+light+';');sw.clicked.connect(lambda _,name=name:accent_combo.setCurrentIndex(accent_combo.findData(name)));swatches.addWidget(sw)
        swatches.addStretch();button(l,_ui('Готово'),lambda:(self.save_settings(),w.close()));w.show()
    def choose_chat_model(self):
        if not self.cid:return self.status.set(_ui('Выберите чат'))
        cid=self.cid;c=self.store.chat_summary(cid)
        if not controls(c,self.runs.active(cid),cid in self._sending)[3] or cid in self._model_loading:return self.status.set(_ui('Модель доступна после завершения или паузы'))
        try:p=self.profiles[c['compute']];check_scope(self.store.space(c['space']),p,c);b=self.backend_for(p)
        except Exception as e:return self.show_error(e)
        w,l=dialog(self,_ui('Модель чата'),(840,540));msg=status_text(_ui('Получение каталога…'));l.addWidget(msg);view,model=table([_ui('Модель'),_ui('Возможности'),_ui('Контекст')],w);table_search(l,view,model,_ui('Поиск модели…'));l.addWidget(view,1);self._model_loading.add(cid)
        def save():
            d=self.store.chat(cid)
            if d.get('compute')!=p['id'] or not controls(d,self.runs.active(cid),cid in self._sending)[3]:return msg.setText(_ui('Чат изменился или выполняется задача'))
            v=selected(view,model)
            if v is None:return
            if v:d['model']=v
            else:d.pop('model',None)
            self.store.save_chat(d);w.close();self.read_events()
        btn=button(l,_ui('Выбрать модель'),save);btn.setEnabled(False)
        def loaded(data):
            from .model_display import capabilities
            self._model_loading.discard(cid)
            if not isValid(w):return
            rows=[('',(_ui('По умолчанию · ')+str(data.get('configured') or p.get('model') or p['label']),'—',data.get('context','—')))];names=set()
            for x in data.get('models',[]):
                if not isinstance(x,dict) or x.get('backend') in ('comfy','supervisor'):continue
                name=str(x.get('id') or x.get('name') or '')
                if not name or name in names:continue
                names.add(name);rows.append((name,(name,capabilities(x.get('capabilities')),x.get('context_limit') or '—')))
            model.replace(rows);view.horizontalHeader().resizeSection(0,365);view.horizontalHeader().resizeSection(1,200);idx=next((i for i,(ident,_) in enumerate(rows) if ident==c.get('model','')),0);view.selectRow(idx);btn.setEnabled(True);msg.setText(_ui('Применяется только к этому чату'))
        def failed(e):
            loaded({})
            if isValid(w):msg.setText(_ui('Каталог недоступен: ')+str(e))
        view.selectionModel().currentChanged.connect(lambda *_:btn.setEnabled(selected(view,model) is not None));view.doubleClicked.connect(lambda *_:save());self.async_call(lambda:b.api.call('/desktop/v1/models') if isinstance(b,Managed) else b.status(),loaded,failed);w.show()
    def chat_settings(self):
        if not self.cid:return
        cid=self.cid;c=self.store.chat(cid);w,l=dialog(self,_ui('Параметры чата'),(650,550));form=form_section(l,_ui('Контекст и лимиты'))
        options=chat_contexts(self.profiles.get(c.get('compute'),{})) if c.get('compute') in self.profiles else CHAT_CONTEXTS
        if c['context'] not in options:options=tuple(sorted((*options,c['context'])))
        ctx=combo([(x,str(x)) for x in options],min(c['context'],max(options)))
        steps=W.QSpinBox();steps.setRange(1,5000);steps.setValue(c.get('limits',{}).get('steps',200));minutes=W.QSpinBox();minutes.setRange(1,1440);minutes.setValue(c.get('limits',{}).get('seconds',14400)//60);form.addRow(_ui('Контекст'),ctx);form.addRow(_ui('Шаги'),steps);form.addRow(_ui('Минуты'),minutes);ins=W.QPlainTextEdit();ins.setPlainText(c.get('assistant_instructions',''));default=W.QCheckBox(_ui('Использовать в новых разговорах'))
        auto_continue=W.QCheckBox(_ui('Переходить к следующему этапу автоматически'))
        auto_continue.setChecked(c.get('auto_continue',False))
        auto_continue.setToolTip(_ui('До 14 дней при открытом клиенте. Пауза при ошибке, неопределённом результате или отсутствии прогресса.'))
        if c['mode']=='professional' and c.get('execution','client')=='client':
            form.addRow(auto_continue)
        else:
            auto_continue.hide()
        if c['mode']=='assistant':
            instructions=form_section(l,_ui('Инструкции Assistant'));instructions.addRow(ins);instructions.addRow(default)
        rejected=rejected_chat_context(c)
        msg=status_text(_ui('Сервер отклонил запрошенный контекст. Сохраните меньший лимит, чтобы вернуть сообщение в черновик.') if rejected else '');l.addWidget(msg)
        if rejected:
            for field in (steps,minutes,ins,default,auto_continue):field.setEnabled(False)
        def save():
            try:
                d=self.store.chat(cid)
                if not self.runs.active(cid) and rejected_chat_context(d):
                    if ctx.currentData()>=d['pending_submission']['create']['context']:
                        raise ValueError(_ui('Выберите контекст ниже отклонённого значения'))
                    view=self.ux.restore_context_rejection(cid,ctx.currentData())
                    self.composer_cache.pop(cid,None)
                    if self.cid==cid:
                        self.input.setPlainText(view['draft']);self.files=list(view['files']);self.update_files();self.cache_composer()
                    w.close();self.read_events();self.status.set(_ui('Запрос возвращён в черновик'))
                    return
                from .turn_core import validated_limits
                d['context']=ctx.currentData();d['limits']=validated_limits({'steps':steps.value(),'seconds':minutes.value()*60})
                if d['mode']=='professional' and d.get('execution','client')=='client':
                    d['auto_continue']=auto_continue.isChecked()
                if d['mode']=='assistant':
                    d['assistant_instructions']=assistant.instructions(ins.toPlainText())
                    if default.isChecked():self.settings['assistant_default_instructions']=d['assistant_instructions'];self.save_settings()
                self.store.save_chat(d);self.sync_remote_chat_settings(d);w.close();self.read_events()
            except Exception as e:msg.setText(user_error(e))
        button(l,_ui('Сохранить'),save);w.show()
    def branch_assistant(self,seq=None,send=False):
        if not self.cid:return
        try:
            users=assistant.user_messages(self.store,self.cid)
            if not users:return self.status.set(_ui('Нет сообщений для ветвления'))
            c,task,files,note=assistant.fork(self.store,self.cid,seq if seq is not None else users[-1][0]);self.activate_new(c,task,files)
            if note:self.status.set(note)
            if send and not note:self.send()
        except Exception as e:self.show_error(e,modal=True)
    def regenerate_assistant(self,seq):
        if not self.cid:return
        users=[n for n,_ in assistant.user_messages(self.store,self.cid) if n<seq]
        if users:self.branch_assistant(users[-1],True)
    def edit_message(self,text=None):
        if text is None and self.cid and self.store.chat_summary(self.cid)['mode']=='assistant':return self.branch_assistant()
        return super().edit_message(text)
    def voice_backend(self):
        if not self.cid:raise ValueError(_ui('Выберите обычный разговор'))
        c=self.store.chat_summary(self.cid);p=self.profiles[c['compute']];check_scope(self.store.space(c['space']),p);b=self.backend_for(p)
        if c['mode']!='assistant' or not isinstance(b,Managed):raise ValueError(_ui('Голос требует Assistant и RKT AI Server с настроенными медиа-моделями'))
        return c,p,b.api
    def voice_input(self):
        try:c,p,api=self.voice_backend()
        except Exception as e:return self.show_error(e,modal=True)
        cid=c['id'];w,l=dialog(self,_ui('Голосовой ввод'),(460,220));msg=status_text(_ui('Запишите голос или выберите существующий аудиофайл. Текст будет добавлен в черновик.'));l.addWidget(msg);rec=[None];busy=[False];directory=Path(tempfile.mkdtemp(prefix='rkt-voice-'));capture=directory/'voice.wav'
        def submit(path):
            if busy[0]:return
            busy[0]=True;record.setEnabled(False);filebtn.setEnabled(False);stopbtn.setEnabled(False);msg.setText(_ui('Распознавание речи…'))
            def work():
                from .media_workspace import upload
                try:return assistant.voice_job(api,self.store,p['id'],'transcribe',{'source':upload(api,path)})
                finally:shutil.rmtree(directory,ignore_errors=True)
            def done(j):
                value=j.get('text','');old=self.ux.get(cid);draft=self.input.toPlainText() if self.cid==cid else old.get('draft','');value=(draft+'\n'+value).strip();files=self.files[:] if self.cid==cid else old.get('files',[]);self.ux.draft(cid,value,files);self.composer_cache[cid]=(value,files)
                if self.cid==cid:self.input.setPlainText(value)
                self.inbox.add(_ui('Голос'),_ui('Распознавание завершено'),cid)
                if isValid(w):w.close()
            def fail(e):
                if isValid(w):msg.setText(user_error(e));w.close()
                self.show_error(e)
            self.async_call(work,done,fail)
        def choose():
            path=W.QFileDialog.getOpenFileName(w,_ui('Аудиофайл'),'',_ui('Аудио (*.wav *.mp3 *.m4a *.ogg *.flac *.mp4)'))[0]
            if path:submit(path)
        def start():
            try:
                from PySide6.QtMultimedia import QAudioSource,QAudioFormat,QMediaDevices
                device=QMediaDevices.defaultAudioInput();fmt=QAudioFormat();fmt.setSampleRate(16000);fmt.setChannelCount(1);fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
                if not device.isFormatSupported(fmt):fmt=device.preferredFormat()
                if fmt.sampleFormat()!=QAudioFormat.SampleFormat.Int16:raise ValueError(_ui('Микрофон не поддерживает PCM16. Выберите аудиофайл.'))
                buf=C.QBuffer(w);buf.open(C.QIODevice.OpenModeFlag.ReadWrite);source=QAudioSource(device,fmt,w);rec[0]=(source,buf,fmt);source.start(buf);record.setEnabled(False);filebtn.setEnabled(False);stopbtn.setEnabled(True);msg.setText(_ui('Запись… максимум 120 секунд'));timer.start(120000)
            except Exception as e:msg.setText(user_error(e))
        def stop():
            if not rec[0]:return
            import wave
            timer.stop();source,buf,fmt=rec[0];source.stop();raw=bytes(buf.data());buf.close();rec[0]=None
            if not raw:msg.setText(_ui('Запись пуста'));record.setEnabled(True);filebtn.setEnabled(True);stopbtn.setEnabled(False);return
            with wave.open(str(capture),'wb') as f:f.setnchannels(fmt.channelCount());f.setsampwidth(2);f.setframerate(fmt.sampleRate());f.writeframes(raw)
            submit(capture)
        timer=C.QTimer(w);timer.setSingleShot(True);timer.timeout.connect(stop);record=button(l,_ui('Записать с микрофона'),start);stopbtn=button(l,_ui('Завершить запись'),stop);stopbtn.setEnabled(False);filebtn=button(l,_ui('Выбрать аудиофайл'),choose)
        def closed(*_):
            if rec[0]:rec[0][0].stop()
            if not busy[0]:shutil.rmtree(directory,ignore_errors=True)
        w.finished.connect(closed);w.show()
    def speak(self,value):
        try:c,p,api=self.voice_backend()
        except Exception as e:return self.show_error(e,modal=True)
        w,l=dialog(self,_ui('Озвучить ответ'),(550,320));input=W.QPlainTextEdit(value[:5000]);l.addWidget(text(_ui('Текст для озвучивания (до 5000 символов за запрос)')));l.addWidget(input);msg=status_text();l.addWidget(msg)
        def go():
            v=input.toPlainText().strip()
            if not 0<len(v)<=5000:return msg.setText(_ui('Введите до 5000 символов'))
            btn.setEnabled(False);msg.setText(_ui('Генерация аудио…'))
            def work():
                j=assistant.voice_job(api,self.store,p['id'],'speech',{'text':v});a=next((x for x in j.get('files',[]) if Path(x['name']).suffix.lower() in ('.wav','.mp3','.ogg','.flac','.m4a')),None)
                if not a:raise ValueError(_ui('Сервер не вернул аудиофайл'))
                folder=Path(tempfile.mkdtemp(prefix='rkt-voice-result-'));target=folder/Path(a['name']).name
                try:download_path(api,'/desktop/v1/media/jobs/'+j['id']+'/files/'+str(a['index']),target);return target
                except BaseException:shutil.rmtree(folder,ignore_errors=True);raise
            def done(path):
                from .qt_preview import show
                if isValid(w):w.close()
                show(self.window,path,cleanup=True)
            def fail(e):
                if isValid(w):msg.setText(user_error(e));btn.setEnabled(True)
                else:self.show_error(e)
            self.async_call(work,done,fail)
        btn=button(l,_ui('Озвучить'),go);w.show()
    def notification_center(self):
        w,l=dialog(self,_ui('Уведомления'),(850,500));view,model=table((_ui('Время'),_ui('Тип'),_ui('Сообщение'),_ui('Чат')),w);table_search(l,view,model);l.addWidget(view,1);rows={}
        def refresh():
            rows.clear();rows.update((x['id'],x) for x in self.inbox.list());model.replace([(x['id'],(time.strftime('%d.%m %H:%M',time.localtime(x['created'])),('● ' if not x['seen'] else '')+x['kind'],x['text'],x['chat'] or '')) for x in rows.values()])
        def open_item():
            x=rows.get(selected(view,model))
            if not x:return
            self.inbox.read(x['id']);cid=x['chat']
            if cid:
                try:c=self.store.chat_summary(cid);self.all_chats=True;self.archived.set(bool(self.ux.get(cid).get('archived')));self.search.set('');self.filter_server.set(False);self.refresh();self.listbox.selection_set(cid);self.select_chat()
                except KeyError:pass
            refresh()
        row=action_row(l);button(row,_ui('Открыть чат'),open_item);button(row,_ui('Прочитать все'),lambda:(self.inbox.read(),refresh()));button(row,_ui('Обновить'),refresh);view.doubleClicked.connect(lambda _:open_item());timer=C.QTimer(w);timer.timeout.connect(refresh);timer.start(2000);refresh();w.show()
    def notify_desktop(self,text,cid=None):
        self.inbox.add(_ui('Подтверждение') if text.startswith('Требуется подтверждение') else _ui('Задание'),text,cid);return super().notify_desktop(text,cid)
    def show_jobs(self):
        w,l=dialog(self,_ui('Задания вычислителей'),(1150,660));filters=W.QHBoxLayout();l.addLayout(filters);pick=combo([('', _ui('Все подключённые серверы'))]+[(p['id'],p['label']) for p in self.profiles.values() if p.get('kind')=='managed']);filters.addWidget(pick,1);state_filter=combo([('', _ui('Все состояния')),('queued',_ui('В очереди')),('running',_ui('Выполняется')),('paused',_ui('Пауза')),('done',_ui('Выполнено')),('failed',_ui('Ошибка')),('cancelled',_ui('Отменено')),('interrupted',_ui('Прервано'))]);filters.addWidget(state_filter,1);msg=status_text();l.addWidget(msg);view,model=table((_ui('Вычислитель'),_ui('Операция'),_ui('Состояние'),_ui('Приоритет'),_ui('Создано'),_ui('Прогресс')),w);table_search(l,view,model);l.addWidget(view,1);rows={};busy=[False];offset=[0]
        def load():
            if busy[0]:return
            busy[0]=True;choice=pick.currentData();state=state_filter.currentData();page=offset[0];msg.setText(_ui('Получение заданий…'));profiles=[p.copy() for p in self.profiles.values() if p.get('kind')=='managed' and (not choice or p['id']==choice)]
            # Resolve credentials on the GUI thread; network requests happen in worker.
            apis=[];errors=[]
            for p in profiles:
                try:apis.append((p,self.backend_for(p).api))
                except Exception as e:errors.append(p['label']+': '+str(e))
            def work():
                result=[];more=False;errs=list(errors)
                for p,api in apis:
                    try:
                        data=api.call('/desktop/v1/jobs?limit=100&offset='+str(page)+('&state='+state if state else ''));more=more or data.get('next_offset') is not None
                        result.extend((p,api,j) for j in data['jobs'])
                    except Exception as e:errs.append(p['label']+': '+str(e))
                return result,more,errs
            def done(res):
                busy[0]=False
                if not isValid(w):return
                result,more,errs=res;rows.clear();rows.update((p['id']+':'+j['id'],(p,api,j)) for p,api,j in result);model.replace([(k,(p['label'],j['operation'],j['state'],str(j.get('priority',0)),time.strftime('%d.%m %H:%M',time.localtime(j.get('created',0))),str(j.get('error') or j.get('progress',''))[:300])) for k,(p,api,j) in rows.items()]);nextbtn.setEnabled(more);prevbtn.setEnabled(page>0);msg.setText(_ui('Позиция ')+str(page+1)+' · '+('; '.join(errs) if errs else str(len(rows))+_ui(' заданий')));states()
            self.async_call(work,done,lambda e:(busy.__setitem__(0,False),self.show_error(e)))
        def states():
            item=rows.get(selected(view,model));j=item[2] if item else {};state=j.get('state');op=j.get('operation');media=op in ('image_create','image_edit','video_create','speech','clone_voice','transcribe','video_trim','video_voiceover');cancel.setEnabled(not busy[0] and state in ('queued','running','paused','stop_requested'));pause.setEnabled(not busy[0] and media and state in ('queued','running'));resume.setEnabled(not busy[0] and media and state=='paused')
        def action(a):
            item=rows.get(selected(view,model))
            if not item or busy[0]:return
            p,api,j=item;busy[0]=True;states();msg.setText(_ui('Отправка команды…'))
            def done(_):busy[0]=False;load() if isValid(w) else None
            def fail(e):
                busy[0]=False
                if isValid(w):msg.setText(user_error(e));states()
            self.async_call(lambda:api.call('/desktop/v1/jobs/'+j['id']+'/'+a,{}),done,fail)
        def change(n):offset[0]=max(0,offset[0]+n);load()
        row=action_row(l);cancel=button(row,_ui('Отменить'),lambda:action('cancel'));pause=button(row,_ui('Пауза'),lambda:action('pause'));resume=button(row,_ui('Продолжить'),lambda:action('resume'));prevbtn=button(row,_ui('Назад'),lambda:change(-100));nextbtn=button(row,_ui('Далее'),lambda:change(100));button(row,_ui('Обновить'),load);pick.currentIndexChanged.connect(lambda _:change(-offset[0]));state_filter.currentIndexChanged.connect(lambda _:change(-offset[0]));view.selectionModel().currentChanged.connect(lambda *_:states());timer=C.QTimer(w);timer.timeout.connect(load);timer.start(5000);states();load();w.show()
    def diff_panel(self):
        from .diff_rows import align
        from urllib.parse import urlencode
        if not self.cid:return
        cid=self.cid;c=self.store.chat(cid)
        if c['mode']=='assistant':return self.status.set(_ui('Обычный чат не имеет доступа к проекту'))
        remote=c.get('execution')=='server'
        try:
            if remote:
                if not c.get('remote_id'):raise ValueError(_ui('Сначала зарегистрируйте серверный чат'))
                p=self.profiles.get(c.get('remote_compute') or c.get('compute'))
                if not p:raise ValueError(_ui('Вычислитель серверного чата больше не зарегистрирован'))
                check_scope(self.store.space(c['space']),p);api=self.backend_for(p).api;route='/desktop/v1/chats/'+c['remote_id']+'/git'
            else:root=Path(c['project']).resolve(strict=True)
        except Exception as e:return self.show_error(e,modal=True)
        w,l=dialog(self,'Git Diff · '+c['title'],(1260,760));bar=W.QHBoxLayout();l.addLayout(bar);kind=combo([('worktree',_ui('Рабочее дерево')),('index',_ui('Индекс Git'))]);bar.addWidget(kind);msg=status_text();l.addWidget(msg);split=W.QSplitter();l.addWidget(split,1);view,model=table((_ui('Файл'),_ui('Строка')),w);split.addWidget(view)
        class DiffModel(C.QAbstractTableModel):
            def __init__(self):super().__init__(w);self.rows=[]
            def rowCount(self,parent=C.QModelIndex()):return len(self.rows) if not parent.isValid() else 0
            def columnCount(self,parent=C.QModelIndex()):return 4 if not parent.isValid() else 0
            def headerData(self,i,orientation,role=Qt.ItemDataRole.DisplayRole):return ('№',_ui('До'),'№',_ui('После'))[i] if orientation==Qt.Orientation.Horizontal and role==Qt.ItemDataRole.DisplayRole and 0<=i<4 else None
            def data(self,index,role=Qt.ItemDataRole.DisplayRole):
                if not index.isValid():return None
                r=self.rows[index.row()];col=index.column()
                if role in (Qt.ItemDataRole.DisplayRole,Qt.ItemDataRole.ToolTipRole):return r[col]
                if role==Qt.ItemDataRole.BackgroundRole and r[-1]=='change':return G.QColor('#542c32' if col<2 else '#234837')
                if role==Qt.ItemDataRole.ForegroundRole and r[-1]=='change':return G.QColor('#ffffff')
                if role==Qt.ItemDataRole.FontRole:return G.QFont('Consolas',10)
                return None
            def load(self,rows):self.beginResetModel();self.rows=rows;self.endResetModel()
        dm=DiffModel();diff=W.QTableView();diff.setModel(dm);diff.setWordWrap(False);diff.verticalHeader().hide();diff.horizontalHeader().setSectionResizeMode(1,W.QHeaderView.ResizeMode.Stretch);diff.horizontalHeader().setSectionResizeMode(3,W.QHeaderView.ResizeMode.Stretch);diff.setColumnWidth(0,52);diff.setColumnWidth(2,52);split.addWidget(diff);split.setSizes([280,900]);rows={};busy=[False];layer=['worktree'];btns={}
        def current():return rows.get(selected(view,model))
        def mutable():
            d=self.store.chat_summary(cid)
            if d['permissions']=='readonly' or self.runs.active(cid) or d['status'] in ACTIVE or d.get('pending_submission'):return False
            if not remote:
                for other in self.store.chat_summaries():
                    if other['id']==cid or other.get('execution')=='server' or not self.runs.active(other['id']):continue
                    p=Path(other['project']).resolve()
                    if p.is_relative_to(root) or root.is_relative_to(p):return False
            return True
        def states():
            if not isValid(w):return
            row=current();can=bool(row and row['editable'] and not busy[0] and mutable())
            for k,b in btns.items():b.setEnabled(not busy[0] and (k=='refresh' or k in ('line','copy') and bool(row) or k in ('stage','discard') and layer[0]=='worktree' and can or k=='unstage' and layer[0]=='index' and can))
            kind.setEnabled(not busy[0])
        def select():
            r=current();dm.load(align(r['patch']) if r else []);states()
        def fail(e):
            busy[0]=False
            if isValid(w):msg.setText(user_error(e));states()
        def done(data):
            busy[0]=False
            if not isValid(w):return
            prev=selected(view,model);layer[0]=data['kind'];rows.clear();rows.update((r['id'],r) for r in data['hunks']);model.replace([(i,(r['file'],r['line'])) for i,r in rows.items()]);msg.setText(data['branch']+' · '+str(len(rows))+_ui(' фрагментов · ')+(_ui('сервер') if remote else _ui('клиент')))
            if rows:view.setCurrentIndex(model.index(list(rows).index(prev) if prev in rows else 0,0))
            select()
        def refresh():
            if busy[0]:return
            busy[0]=True;k=kind.currentData();msg.setText(_ui('Получение изменений…'));states();self.async_call(lambda:api.call(route+'?'+urlencode({'kind':k}),timeout=60) if remote else git_ui.snapshot(root,k),done,fail)
        def action(a):
            r=current()
            if busy[0] or not r or not r['editable'] or not mutable():return
            if a=='discard' and W.QMessageBox.question(w,_ui('Отмена изменения'),_ui('Удалить выбранный незакоммиченный фрагмент?\n')+r['file'])!=W.QMessageBox.StandardButton.Yes:return
            if not mutable():return
            busy[0]=True;states();k=layer[0];ident=r['id'];self.async_call(lambda:api.call(route,{'kind':k,'id':ident,'action':a},timeout=60) if remote else git_ui.change(root,k,ident,a),done,fail)
        def line():
            r=current()
            if not r or busy[0]:return
            busy[0]=True;states();k=layer[0];path=r['file'];n=r['line']
            def loaded(data):
                busy[0]=False
                if not isValid(w):return
                v,vl=dialog(self,data['file']+_ui(' · строка ')+str(data['line']),(950,650));edit=W.QPlainTextEdit();edit.setReadOnly(True);edit.setFont(G.QFont('Consolas',10));edit.setPlainText(''.join(f'{x[0]:6d}  {x[1]}' for x in data['lines']));vl.addWidget(edit);cur=edit.textCursor();cur.movePosition(G.QTextCursor.MoveOperation.Start);cur.movePosition(G.QTextCursor.MoveOperation.Down,G.QTextCursor.MoveMode.MoveAnchor,max(0,data['line']-data['start']));edit.setTextCursor(cur);edit.centerCursor();v.show();states()
            self.async_call(lambda:api.call(route+'?'+urlencode({'file':path,'line':n,'kind':k}),timeout=30) if remote else git_ui.read_lines(root,path,n,k),loaded,fail)
        btns['refresh']=button(bar,_ui('Обновить'),refresh);bar.addStretch(1);row=action_row(l)
        for k,title,fn in [('line',_ui('К строке'),line),('copy',_ui('Копировать Diff'),lambda:self.copy_text(current()['patch']) if current() else None),('stage',_ui('В индекс'),lambda:action('stage')),('unstage',_ui('Снять с индекса'),lambda:action('unstage')),('discard',_ui('Отменить фрагмент'),lambda:action('discard'))]:btns[k]=button(row,title,fn)
        view.selectionModel().currentChanged.connect(lambda *_:select());kind.currentIndexChanged.connect(lambda _:refresh());timer=C.QTimer(w);timer.timeout.connect(states);timer.start(1000);refresh();w.show()
    def professional_dialog(self):
        try:
            from . import pro_tools
            from rkt_qt.registry_dialog import show
            if not self.cid:raise ValueError(_ui('Выберите инженерный чат'))
            c=self.store.chat(self.cid)
            if c['mode']=='assistant':raise ValueError(_ui('Assistant не использует профессиональные инструменты'))
            if c.get('execution')=='server':raise ValueError(_ui('Для серверного проекта откройте реестр инструментов в GUI сервера'))
            from . import dialog_ui
            show(self.window,pro_tools.config_path(),c['space'],c['project'],locked=True,presentation=dialog_ui)
        except Exception as e:self.show_error(e,modal=True)
    def quick_chat(self, key=None):
        from .presets import DEFAULT, PRESETS, install_spaces
        key=key or DEFAULT
        mode=PRESETS.get(key,('','','','','professional'))[-1]
        install_spaces(self.store,self.profiles)
        try:
            spaces=[s for s in self.store.spaces() if not s.get('assistant_only') and not s.get('hidden_navigation')]
            space=next((s for s in spaces if s['id']==self.sid),None) or next((s for s in spaces if s['domain']=='RKT'),None) or (spaces[0] if spaces else None)
            if not space:return self.space_dialog(False)
            if mode in ('quality','fast'):return self.new_chat(mode)
            context=space.get('default_context',65536)
            chat=self.store.create_chat(space['id'],_ui('Новый чат'),mode,'workspace',context,
                                        compute=None,limits=space.get('limits'),local_project=space['root'],
                                        auto_continue=mode=='professional',quick=True)
        except (OSError,ValueError,KeyError,PermissionError) as error:
            return self.send_feedback(str(error))
        self.activate_new(chat)
        self.input.setFocus()

    def quick_chat_in_context(self,space_id,project_path=None,mode='professional'):
        try:
            space=self.store.space(space_id)
            if space.get('assistant_only') or space.get('hidden_navigation'):
                raise ValueError(_ui('В этом пространстве нельзя создавать обычные чаты'))
            if mode in ('quality','fast'):
                self.sid=space_id
                return self.new_chat(mode,project_path=project_path)
            local_project=space['root']
            if project_path is not None:
                project=next((row for row in self.store.projects(space_id)
                              if row['root']==project_path),None)
                if project is None:
                    raise ValueError(_ui('Проект больше не существует. Обновите список пространств.'))
                local_project=project['root']
            context=space.get('default_context',65536)
            chat=self.store.create_chat(space_id,_ui('Новый чат'),'professional','workspace',context,
                                        compute=None,limits=space.get('limits'),local_project=local_project,
                                        auto_continue=True,quick=True)
        except (OSError,ValueError,KeyError,PermissionError) as error:
            return self.send_feedback(str(error))
        self.activate_new(chat)
        self.input.setFocus()

    def new_chat(self, initial_mode='professional',project_path=None,independent=False):
        spaces=[s for s in self.store.spaces() if not s.get('assistant_only') and not s.get('hidden_navigation')]
        if not spaces:return self.space_dialog(False)
        w,l=dialog(self,_ui('Новый чат') if not independent else _ui('Независимый чат'),(760,650))
        form=form_section(l,_ui('Рабочее окружение'))
        space=combo([(s['id'],s['title']+' · '+s['domain']) for s in spaces],self.sid)
        domain=combo([(s['domain'],s['title']+' · '+s['domain']) for s in spaces],spaces[0]['domain'])
        title=W.QLineEdit(_ui('Новый чат'));execution=combo([('client',_ui('Клиент — команды на этом ПК')),('server',_ui('Сервер — команды на вычислителе'))])
        local=W.QLineEdit();local.setAccessibleName(_ui('Локальный проект'));mode=combo([(x,ENUM_LABELS[x]) for x in ('assistant','professional','quality','fast')]);ctx=W.QComboBox()
        steps=W.QSpinBox();steps.setRange(1,5000);minutes=W.QSpinBox();minutes.setRange(1,1440)
        steps.setValue(200);minutes.setValue(240);row=W.QHBoxLayout();row.addWidget(local,1)
        mode.setCurrentIndex(mode.findData(initial_mode))
        if initial_mode in ('quality','fast'):
            title.setText(_ui('Чат для изображений'))
        personal=W.QCheckBox(_ui('Подтверждаю личное или исследовательское использование'))
        personal.setObjectName('mediaPurpose')
        auto_continue=W.QCheckBox(_ui('Переходить к следующему этапу автоматически'))
        auto_continue.setToolTip(_ui('До 14 дней при открытом клиенте. Пауза при ошибке, неопределённом результате или отсутствии прогресса.'))
        w.footer.insertWidget(0,auto_continue)
        project_only=W.QCheckBox(_ui('Только встроенные инструменты проекта'))
        project_only.setToolTip(_ui('Файловые операции внутри проекта, без произвольного shell, сети и удалённых инструментов.'))
        w.footer.insertWidget(0,project_only)
        note=text();note.setProperty('role','muted')
        msg=status_text();msg.hide()
        w.footer.insertWidget(0,personal)
        w.footer.insertWidget(1,note)
        w.footer.insertWidget(2,msg)

        def show_status(message):
            msg.setText(str(message));msg.setVisible(bool(message))

        def refresh_creation():
            media=mode.currentData() in ('quality','fast')
            personal.setVisible(media)
            auto_continue.setVisible(not media and mode.currentData()=='professional' and execution.currentData()=='client')
            project_only.setVisible(not media and mode.currentData()=='professional' and execution.currentData()=='client')
            note.setText(_ui('После создания выберите вычислитель и доступную модель под полем ввода.') if not media else
                         _ui('Qwen Image требует подтверждения личного или исследовательского назначения.'))
            note.setVisible(True)
            create_btn.setEnabled(not media or personal.isChecked())
        def browse():
            v=W.QFileDialog.getExistingDirectory(w,_ui('Локальный проект'),local.text())
            if v:local.setText(v)
        browse_btn=button(row,_ui('Выбрать'),browse)
        def refresh_context():
            selected_space=sp()
            preferred=ctx.currentData() or selected_space.get('default_context',65536)
            ctx.clear()
            for value in CHAT_CONTEXTS:ctx.addItem(str(value),value)
            ctx.setCurrentIndex(max(0,ctx.findData(preferred)))
        def sp():return self.store.space(space.currentData())
        def refresh():
            s=sp();local.setText((project_path or '') if independent else (project_path or s['root']));steps.setValue(s.get('limits',{}).get('steps',200));minutes.setValue(s.get('limits',{}).get('seconds',14400)//60);refresh_context();refresh_creation()
        def refresh_execution():
            on_server=execution.currentData()=='server'
            local.setEnabled(not on_server);browse_btn.setEnabled(not on_server)
            if independent:local.setEnabled(True);browse_btn.setEnabled(True)
            refresh_creation()
        if independent:
            form.addRow(_ui('Контур рабочего окружения'),domain)
            form.addRow(_ui('Название'),title);form.addRow(_ui('Рабочая папка (необязательно)'),row)
            form.addRow(_ui('Исполнение'),execution)
        else:
            form.addRow(_ui('Пространство'),space);form.addRow(_ui('Название'),title);form.addRow(_ui('Исполнение'),execution);form.addRow(_ui('Локальный проект'),row)
        form=form_section(l,_ui('Исполнение и полномочия'))
        for name,value in [(_ui('Режим'),mode),(_ui('Контекст'),ctx),(_ui('Шаги'),steps),(_ui('Минуты'),minutes)]:form.addRow(name,value)
        def create():
            try:
                s=sp()
                if independent:
                    from . import settings as app_settings
                    root=Path(local.text()).expanduser().resolve(strict=True) if local.text().strip() else app_settings.ROOT/'independent-workspaces'/uuid.uuid4().hex
                    root.mkdir(parents=True,exist_ok=True)
                    domain_id=domain.currentData()
                    ident='independent-'+uuid.uuid4().hex
                    s={'id':ident,'title':_ui('Независимый чат'),'root':str(root),'domain':domain_id,'allowed':[],
                       'scripts':{},'limits':{'steps':steps.value(),'seconds':minutes.value()*60},
                       'default_context':ctx.currentData(),'independent':True,'hidden_navigation':True}
                    self.store.save_space(s)
                on_server=execution.currentData()=='server'
                c=self.store.create_chat(s['id'],title.text(),mode.currentData(),'workspace',ctx.currentData(),personal.isChecked(),None,
                    execution.currentData(),'',{'steps':steps.value(),'seconds':minutes.value()*60},
                    local_project='.' if on_server or independent else local.text(),auto_continue=auto_continue.isChecked(),
                    project_only=project_only.isVisible() and project_only.isChecked())
                c['independent']=bool(independent);self.store.save_chat(c);w.close();self.activate_new(c)
            except Exception as e:show_status(e)
        def changed_compute(_):
            refresh_context();show_status('');refresh_creation()
        create_btn=button(l,_ui('Создать'),create)
        space.currentIndexChanged.connect(lambda _:refresh())
        domain.currentIndexChanged.connect(lambda _:refresh_context())
        execution.currentIndexChanged.connect(lambda _:refresh_execution())
        mode.currentIndexChanged.connect(lambda _:refresh_creation())
        personal.toggled.connect(lambda _:refresh_creation())
        refresh();refresh_execution()
        w.show()
    def delete_space(self,sid,parent=None):
        if sid in ('rkt-infra','external environment-infra'):
            self.show_error(_ui('Основные пространства external environment и external environment нельзя удалить'),modal=True)
            return False
        prompt=_ui('Удалить только настройки пустого пространства? Сначала переместите или удалите его чаты и проекты. Рабочая папка и файлы не удаляются.')
        if W.QMessageBox.question(parent or self.window,_ui('Удалить пространство'),prompt)!=W.QMessageBox.StandardButton.Yes:return False
        try:self.store.delete_space(sid)
        except (KeyError,ValueError,OSError) as error:
            self.show_error(error,modal=True)
            return False
        if self.sid==sid:self.sid=None
        self.reload_spaces();self.refresh();return True
    def space_dialog(self,edit=False,space_id=None):
        if self.active:return self.show_error(_ui('Настройки пространства доступны после завершения задачи'),modal=True)
        old=None
        if edit:
            spaces=[space for space in self.store.spaces() if not space.get('assistant_only') and not space.get('hidden_navigation')]
            if not spaces:return self.space_dialog(False)
            old=next((space for space in spaces if space['id']==(space_id or self.sid)),None)
            if old is None:
                labels=[f"{space['title']} · {space['domain']} · {space['id'][:6]}" for space in spaces]
                selected_space,ok=W.QInputDialog.getItem(self.window,_ui('Параметры пространства'),_ui('Выберите пространство'),labels,0,False)
                if not ok:return
                old=spaces[labels.index(selected_space)]
        w,l=dialog(self,_ui('Пространство'),(760,630));tabs=W.QTabWidget();l.addWidget(tabs,1)
        main=W.QWidget();main_layout=W.QVBoxLayout(main);main_layout.setSpacing(8);tabs.addTab(main,_ui('Основное'))
        from .edition import CORPORATE,ROOTS
        default_domain='external environment' if CORPORATE else 'RKT'
        form=form_section(main_layout,_ui('Проект'));title=W.QLineEdit((old or {}).get('title','RKT'));domain=W.QLineEdit((old or {}).get('domain',default_domain));path=W.QLineEdit((old or {}).get('root',ROOTS[default_domain]));domain.setReadOnly(edit);path.setReadOnly(edit);r=W.QHBoxLayout();r.addWidget(path,1)
        def choose():
            d=W.QFileDialog.getExistingDirectory(w,_ui('Рабочее пространство'),path.text())
            if d:path.setText(d)
        if not edit:button(r,_ui('Выбрать'),choose)
        form.addRow(_ui('Название'),title);form.addRow(_ui('Контур'),domain);form.addRow(_ui('Папка'),r)
        workspace_fallback=W.QCheckBox(_ui('Разрешить ограниченный поиск по проекту'))
        workspace_fallback.setChecked((old or {}).get('search_workspace_enabled',False))
        workspace_fallback.setToolTip(_ui('По умолчанию выключен. Включайте только для задач, где SQLite и известные источники не содержат нужного контекста. Поиск всё равно требует папку и причину и ограничен по времени и числу файлов.'))
        form.addRow(_ui('Резервный поиск'),workspace_fallback)
        default_ctx=combo([(0,_ui('По вычислителю')),*((value,f'{value:,}'.replace(',',' ')) for value in CHAT_CONTEXTS)],
                          (old or {}).get('default_context',65536))
        default_ctx.setToolTip(_ui('Для новых чатов. Если вычислитель поддерживает меньше, применяется его лимит.'))
        form.addRow(_ui('Контекст новых чатов'),default_ctx)
        limits=card(main_layout,_ui('Лимиты задачи'));limit_row=W.QHBoxLayout();limits.addLayout(limit_row)
        steps=W.QSpinBox();steps.setRange(1,5000);steps.setValue((old or {}).get('limits',{}).get('steps',200))
        minutes=W.QSpinBox();minutes.setRange(1,1440);minutes.setValue((old or {}).get('limits',{}).get('seconds',14400)//60)
        limit_row.addWidget(text(_ui('Шаги')));limit_row.addWidget(steps,1)
        limit_row.addWidget(text(_ui('Минуты')));limit_row.addWidget(minutes,1)
        commands=W.QWidget();commands_layout=W.QVBoxLayout(commands);tabs.addTab(commands,_ui('Доверенные команды'))
        commands_layout.addWidget(text(_ui('Эти точные команды могут выполняться без подтверждения.')))
        trusted=W.QPlainTextEdit(json.dumps((old or {}).get('trusted_commands',[]),ensure_ascii=False,indent=2))
        trusted.setAccessibleName(_ui('Доверенные точные команды'))
        commands_layout.addWidget(trusted,1)
        policies=W.QWidget();policy_layout=W.QVBoxLayout(policies);tabs.addTab(policies,'Permission Engine')
        policy_layout.addWidget(text(_ui('Области делегирования: profiles, tools, categories, resources, resource_groups. Аргументы необязательны: any / partial / pattern / exact.')))
        permissions=W.QPlainTextEdit(json.dumps((old or {}).get('permission_rules',[]),ensure_ascii=False,indent=2))
        permissions.setAccessibleName(_ui('Административные политики Permission Engine'))
        policy_layout.addWidget(permissions,1)
        assigned=list((old or {}).get('authority_profiles',[]))
        def construct_policy():
            from rkt_qt.permission_dialog import show
            from .permission_engine import resolve_rules
            bundle={'catalog':self.store.authority_catalog(),'scopes':[{'owner':(old or {}).get('id','new'),'project':path.text(),'rules':json.loads(permissions.toPlainText()),'authority_profiles':assigned[:]}]}
            def validate(data):
                scope=data['scopes'][0];resolve_rules(scope['rules'],data['catalog'],scope['authority_profiles'])
            def apply(data):
                self.store.save_authority_catalog(data['catalog']);scope=data['scopes'][0];assigned[:]=scope['authority_profiles'];permissions.setPlainText(json.dumps(scope['rules'],ensure_ascii=False,indent=2))
            show(w,bundle,validate,apply,client=True)
        button(policy_layout,_ui('Конструктор правил и глобальный реестр'),construct_policy)

        main_layout.addStretch()
        msg=status_text();msg.hide();l.addWidget(msg)
        def save():
            try:
                from .permission_engine import validate_rules
                d=domain.text().strip()
                rules=json.loads(trusted.toPlainText());root=Path(path.text()).resolve(strict=True)
                policy_rules=validate_rules(json.loads(permissions.toPlainText()))
                from .permission_engine import resolve_rules
                resolve_rules(policy_rules,self.store.authority_catalog(),assigned)
                if not isinstance(rules,list) or any(not isinstance(x,dict) or set(x)!={'cwd','command','enabled'} or not isinstance(x['cwd'],str) or not isinstance(x['command'],str) or type(x['enabled']) is not bool for x in rules):raise ValueError('Ожидается список {cwd, command, enabled}')
                if any(not Path(x['cwd']).resolve(strict=True).is_relative_to(root) for x in rules):raise ValueError(_ui('Доверенная команда вне рабочего пространства'))
                new_trust=rules!=(old or {}).get('trusted_commands',[]) and any(x['enabled'] for x in rules)
                new_policy=(policy_rules!=(old or {}).get('permission_rules',[]) or assigned!=(old or {}).get('authority_profiles',[])) and any(x['effect'] in ('allow','delegate') for x in policy_rules)
                if (new_trust or new_policy) and W.QMessageBox.question(w,_ui('Полномочия'),_ui('Сохранить полномочия для выполнения без ручного подтверждения в указанных правилах?'))!=W.QMessageBox.StandardButton.Yes:return
                if edit:
                    current=self.store.space(old['id']);current.update(title=title.text().strip() or current['title'])
                else:current=self.store.create_space(title.text(),str(root),d)
                current.update(limits={'steps':steps.value(),'seconds':minutes.value()*60},default_context=default_ctx.currentData(),trusted_commands=rules,permission_rules=policy_rules,authority_profiles=assigned,
                               search_workspace_enabled=workspace_fallback.isChecked())
                self.store.save_space(current);self.sid=current['id'];w.close();self.reload_spaces()
            except Exception as e:msg.setText(user_error(e));msg.show()
        button(l,_ui('Сохранить'),save)
        if edit:
            def delete_space():
                if self.delete_space(old['id'],w):w.close()
            button(l,_ui('Удалить пространство'),delete_space)
        w.show()
    def full_history(self):
        if self.cid:
            from .history_view import show
            return show(self,self.cid)
