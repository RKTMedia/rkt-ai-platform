"""Workspace dialog composition. No transport, persistence or permission logic."""
from rkt_qt.language import text as _ui
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from . import qt_theme as T

DESCRIPTIONS = {
    'Новый Assistant': (_ui('РАЗГОВОРЫ'), _ui('Создайте разговор на выбранном вычислителе.')),
    'Внешний вид': (_ui('НАСТРОЙКИ'), _ui('Тема, цветовой акцент и масштаб текста применяются сразу.')),
    'Модель чата': (_ui('МОДЕЛИ'), _ui('Выбор модели для текущего разговора без изменения конфигурации сервера.')),
    'Параметры чата': (_ui('РАЗГОВОРЫ'), _ui('Контекст, параметры исполнения и инструкции.')),
    'Голосовой ввод': (_ui('МУЛЬТИМЕДИА'), _ui('Запись и распознавание речи.')),
    'Озвучить ответ': (_ui('МУЛЬТИМЕДИА'), _ui('Подготовьте текст для синтеза речи.')),
    'Уведомления': (_ui('ЦЕНТР СОБЫТИЙ'), _ui('Сообщения о заданиях, подтверждениях и ошибках.')),
    'Задания вычислителей': (_ui('ВЫЧИСЛИТЕЛИ'), _ui('Состояние и управление заданиями выбранных серверов.')),
    'Git Diff': (_ui('ИНЖЕНЕРНЫЕ ИНСТРУМЕНТЫ'), _ui('Изменения файлов и действия Git.')),
    'Git Worktrees': (_ui('ИНЖЕНЕРНЫЕ ИНСТРУМЕНТЫ'), _ui('Управление рабочими деревьями проекта.')),
    'Новый локальный чат': (_ui('ПРОСТРАНСТВА'), _ui('Проект, вычислитель и параметры инженерной задачи.')),
    'Пространство': ('', _ui('Локальный проект, контур и доступные вычислители.')),
    'Вычислители и токены': (_ui('ПОДКЛЮЧЕНИЯ'), _ui('Настройте подключение к RKT AI Server или OpenAI API.')),
    'Модели': (_ui('ВЫЧИСЛИТЕЛИ'), _ui('Каталог, фактическое размещение и закрепление моделей.')),
    'Резидентность': (_ui('ВЫЧИСЛИТЕЛИ'), _ui('Профиль использования памяти и предварительной загрузки.')),
    'Возможности сервера': (_ui('ВЫЧИСЛИТЕЛИ'), _ui('Возможности текущего API.')),
    'Вложения сообщения': (_ui('РАЗГОВОРЫ'), _ui('Файлы текущего черновика.')),
    'Очередь сообщений': (_ui('РАЗГОВОРЫ'), _ui('Управление следующими запросами.')),
    'Мониторинг всех вычислителей': (_ui('МОНИТОРИНГ'), _ui('Текущая доступность, ресурсы и нагрузка серверов.')),
    'Учётные данные': (_ui('ИНФРАСТРУКТУРА'), _ui('Именованные ссылки на учётные данные.')),
    'Подключения к инфраструктуре': (_ui('ИНФРАСТРУКТУРА'), _ui('Реестр SSH, WinRM и HTTPS целей.')),
    'Подключение': (_ui('ИНФРАСТРУКТУРА'), _ui('Параметры подключения к узлу.')),
    'Ссылка учётных данных': (_ui('ИНФРАСТРУКТУРА'), _ui('Именованная ссылка на локальный файл, без чтения его содержимого.')),
    'Локальные сценарии': (_ui('АВТОМАТИЗАЦИЯ'), _ui('Зарегистрированные PowerShell сценарии и параметры.')),
    'Знания': (_ui('ПРОСТРАНСТВА'), _ui('Документация, поиск, факты и решения.')),
    'Факт с источником': (_ui('ЗНАНИЯ'), _ui('Добавьте или измените факт с привязкой к документу.')),
    'История нагрузки': (_ui('МОНИТОРИНГ'), _ui('Реальные замеры производительности во времени.')),
    'Мультимедиа': (_ui('СТУДИЯ'), _ui('Генерация, обработка и результаты медиа-заданий.')),
    'Обновление клиента': (_ui('НАСТРОЙКИ'), _ui('Версии, источник обновлений и установка пакета.')),
    'Полная история чата': (_ui('РАЗГОВОРЫ'), _ui('Сообщения, действия и события разговора.')),
    'Предпросмотр': (_ui('ФАЙЛЫ'), _ui('Просмотр локального файла.')),
    'Профессиональные инструменты': (_ui('АВТОМАТИЗАЦИЯ'), _ui('Реестр инструментов и расписаний проекта.')),
    'Подтверждение операции': (_ui('ПОЛНОМОЧИЯ'), _ui('Подтверждение конкретного действия.')),
    'Настройки': ('', _ui('Оформление, подключения, данные и управление проектами.')),
}
FORM_PAGES = {_ui('Новый Assistant'),_ui('Внешний вид'),_ui('Параметры чата'),_ui('Новый локальный чат'),_ui('Пространство'),_ui('Вычислители и токены'),_ui('Резидентность'),_ui('Подключение'),_ui('Ссылка учётных данных'),_ui('Локальные сценарии'),_ui('Факт с источником'),_ui('Обновление клиента')}


def label(value, role='', wrap=True):
    x=W.QLabel(str(value));x.setTextFormat(C.Qt.TextFormat.PlainText);x.setWordWrap(wrap)
    if role:x.setProperty('role',role)
    return x


def card(layout, title='', description=''):
    w=W.QFrame();w.setProperty('role','card');l=W.QVBoxLayout(w);l.setContentsMargins(16,14,16,14);l.setSpacing(10)
    if title:l.addWidget(label(title,'section'))
    if description:l.addWidget(label(description,'muted'))
    layout.addWidget(w);return l


def form_section(layout,title=_ui('Параметры'),description=''):
    l=card(layout,title,description);f=W.QFormLayout();f.setHorizontalSpacing(20);f.setVerticalSpacing(10);f.setLabelAlignment(C.Qt.AlignmentFlag.AlignLeft|C.Qt.AlignmentFlag.AlignVCenter);f.setFieldGrowthPolicy(W.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow);f.setRowWrapPolicy(W.QFormLayout.RowWrapPolicy.WrapLongRows);l.addLayout(f);return f

def scroll_page(body):
    scroll=W.QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(C.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setWidget(body)
    return scroll


def action_role(title):
    title=title.casefold()
    if title.startswith(('удалить','отозвать','отменить','отклонить','выгрузить')):return 'dangerAction','stop'
    if title.startswith(('сохранить','создать','применить','закрепить','загрузить','запустить','отправить','установить и','зарегистрировать','готово','озвучить','выбрать модель','разрешить')):return 'primary','check'
    if title.startswith(('обновить','проверить')):return '', 'refresh'
    if title.startswith(('добавить','новая')):return '', 'plus'
    if title.startswith(('выбрать файл','открыть','предпросмотр','скачать')):return '', 'file'
    return '',None


def decorate_button(b, title=None):
    role,ico=action_role(title or b.text())
    if role:b.setProperty('role',role)
    if ico:
        p=b.palette();col=p.color(G.QPalette.ColorRole.ButtonText).name()
        if role=='primary':
            app=W.QApplication.instance();col=app.property('rktOnAccent') or col
        b.setIcon(T.icon(ico,col));b.setIconSize(C.QSize(16,16));b.setProperty('rktIcon',ico)
    b.setCursor(C.Qt.CursorShape.PointingHandCursor)
    return b


class WorkspaceDialog(W.QDialog):
    def __init__(self,parent,title,size):
        super().__init__(parent);self.setAttribute(C.Qt.WidgetAttribute.WA_DeleteOnClose);self.setWindowTitle(title);self.setProperty('role','workspaceDialog')
        base=title.split(' · ',1)[0];section,desc=DESCRIPTIONS.get(base,('',''))
        self.preferred_size=C.QSize(*size);self.form_scroll=None;self._fitted=False
        self.resize(self.preferred_size);outer=W.QVBoxLayout(self);outer.setContentsMargins(0,0,0,0);outer.setSpacing(0)
        header=W.QFrame();header.setProperty('role','dialogHeader');h=W.QVBoxLayout(header);h.setContentsMargins(22,16,22,15);h.setSpacing(4)
        if section:h.addWidget(label(section,'eyebrow'))
        h.addWidget(label(title,'title'))
        if desc:h.addWidget(label(desc,'muted'))
        self.header=header;outer.addWidget(header)
        body=W.QWidget();body.setProperty('role','dialogBody');l=W.QVBoxLayout(body);l.setContentsMargins(22,16,22,16);l.setSpacing(12);self.content=l
        if base in FORM_PAGES:
            self.form_scroll=scroll_page(body);outer.addWidget(self.form_scroll,1)
        else:outer.addWidget(body,1)
        self.footer_frame=W.QFrame();self.footer_frame.setProperty('role','dialogFooter');self.footer=W.QVBoxLayout(self.footer_frame);self.footer.setContentsMargins(22,12,22,12);self.footer.setSpacing(8);outer.addWidget(self.footer_frame)
        self.actions=W.QHBoxLayout();self.actions.setSpacing(8);self.actions.addStretch(1);self.footer.addLayout(self.actions);self.footer_frame.hide()
        l._rkt_dialog=self

    def add_action(self,b):
        self.actions.addWidget(b);self.footer_frame.show()

    def action_row(self):
        row=W.QHBoxLayout();row.setSpacing(8);row.addStretch(1);self.footer.insertLayout(max(0,self.footer.count()-1),row);self.footer_frame.show();return row

    def showEvent(self,event):
        for form in self.findChildren(W.QFormLayout):
            for row in range(form.rowCount()):
                caption=form.itemAt(row,W.QFormLayout.ItemRole.LabelRole)
                field=form.itemAt(row,W.QFormLayout.ItemRole.FieldRole)
                if not caption or not field:continue
                label=caption.widget()
                editor=field.widget()
                if not isinstance(label,W.QLabel) or not editor:continue
                if editor.focusPolicy()==C.Qt.FocusPolicy.NoFocus:continue
                if label.buddy() is None:label.setBuddy(editor)
                if not editor.accessibleName():editor.setAccessibleName(label.text().rstrip(':'))
        # Shared tables created outside native_dialogs (registry, diff) get the
        # same row geometry, keyboard focus and read-only empty state treatment.
        for table in self.findChildren(W.QTableView):
            table.verticalHeader().hide();table.setShowGrid(False);table.verticalHeader().setDefaultSectionSize(38)
        super().showEvent(event)
        if not self._fitted:
            self._fitted=True
            self.fit_to_screen()

    def fit_to_screen(self):
        screen=self.parentWidget().screen() if self.parentWidget() else self.screen()
        if not screen:return
        area=screen.availableGeometry()
        max_width=max(1,area.width()-36)
        max_height=max(1,area.height()-52)
        width=min(self.preferred_size.width(),max_width)
        height=self.preferred_size.height()
        if self.form_scroll:
            header=self.header.sizeHint().height()
            footer=0 if self.footer_frame.isHidden() else self.footer_frame.sizeHint().height()
            content_height=max(self.content.sizeHint().height(),self.content.totalHeightForWidth(width))
            height=max(height,header+content_height+footer+4)
        self.resize(width,min(height,max_height))
        frame=self.frameGeometry()
        parent=self.parentWidget()
        center=parent.frameGeometry().center() if parent else area.center()
        x=max(area.left(),min(center.x()-frame.width()//2,area.right()-frame.width()+1))
        y=max(area.top(),min(center.y()-frame.height()//2,area.bottom()-frame.height()+1))
        self.move(x,y)


def dialog(parent,title,size=(640,440)):
    w=WorkspaceDialog(parent,title,size);return w,w.content


def action_row(layout):
    owner=getattr(layout,'_rkt_dialog',None)
    if owner:return owner.action_row()
    row=W.QHBoxLayout();layout.addLayout(row);return row


def table_search(layout,view,model,placeholder=_ui('Поиск по таблице…')):
    """Hide nonmatching rows without proxying stable RecordTable identifiers."""
    row=W.QHBoxLayout();q=W.QLineEdit();q.setAccessibleName(placeholder.rstrip("…"));q.setPlaceholderText(placeholder);q.setClearButtonEnabled(True);row.addWidget(q,1);count=label('','muted');row.addWidget(count);layout.addLayout(row)
    def apply(*_):
        terms=q.text().casefold().split();visible=0
        for i,(_,cells) in enumerate(model.rows):
            match=all(term in ' '.join(map(str,cells)).casefold() for term in terms);view.setRowHidden(i,not match);visible+=int(match)
        if view.currentIndex().isValid() and view.isRowHidden(view.currentIndex().row()):view.clearSelection();view.setCurrentIndex(C.QModelIndex())
        count.setText(_ui('Нет записей') if not model.rows else _ui('Ничего не найдено') if not visible else f'{visible} / {len(model.rows)}')
    q.textChanged.connect(apply)
    for signal in (model.rowsInserted,model.rowsRemoved,model.rowsMoved,model.dataChanged,model.modelReset):signal.connect(apply)
    apply();return q,count


class StatusDelegate(W.QStyledItemDelegate):
    COLORS={'Да':'success','Подключён':'success','Доступно':'success','Готово':'success','done':'success','running':'accent','queued':'warn','paused':'warn','interrupted':'warn','failed':'danger','cancelled':'muted','Нет связи':'danger','Вход нужен':'warn','Нет':'muted','Неизвестно':'muted','Заблокировано':'warn'}
    DISPLAY={'done':_ui('Готово'),'running':_ui('Выполняется'),'queued':_ui('В очереди'),'paused':_ui('Пауза'),'interrupted':_ui('Прервано'),'failed':_ui('Ошибка'),'cancelled':_ui('Отменено')}
    def paint(self,painter,option,index):
        value=str(index.data() or '');key=self.COLORS.get(value)
        if not key:return super().paint(painter,option,index)
        value=self.DISPLAY.get(value,value)
        opt=W.QStyleOptionViewItem(option);self.initStyleOption(opt,index);opt.text='';style=opt.widget.style() if opt.widget else W.QApplication.style();style.drawControl(W.QStyle.ControlElement.CE_ItemViewItem,opt,painter,opt.widget)
        app=W.QApplication.instance();pal=app.property('rktPalette') or T.DARK;color=G.QColor(pal[key]);bg=G.QColor(color);bg.setAlpha(32);painter.save();painter.setRenderHint(G.QPainter.RenderHint.Antialiasing);r=option.rect.adjusted(8,7,-8,-7);r.setWidth(min(r.width(),option.fontMetrics.horizontalAdvance(value)+22));painter.setPen(C.Qt.PenStyle.NoPen);painter.setBrush(bg);painter.drawRoundedRect(r,7,7);painter.setPen(color);painter.drawText(r,C.Qt.AlignmentFlag.AlignCenter,value);painter.restore()


class JobWatch(C.QObject):
    """Track an accepted operation until the server reports a terminal state.

    Never re-submit. A transient monitoring failure does not imply job failure.
    """
    def __init__(self,owner,window,api,message,done,buttons):
        super().__init__(window);self.owner=owner;self.window=window;self.api=api;self.message=message;self.done=done;self.buttons=buttons;self.ident=None;self.pending=False;self.failures=0;self.timer=C.QTimer(self);self.timer.setInterval(2500);self.timer.timeout.connect(self.poll)
    def start(self,job):
        self.ident=job['id'];self.failures=0;self.message.setText(_ui('Операция в очереди · ')+self.ident)
        for b in self.buttons:b.setEnabled(False)
        self.timer.start();self.poll()
    def poll(self):
        from .model_display import find_job,TERMINAL
        from shiboken6 import isValid
        if self.pending or not self.ident:return
        self.pending=True;ident=self.ident
        def loaded(j):
            if not isValid(self.window):return
            self.pending=False
            if not j:return fail(_ui('Задание не найдено в доступном списке'))
            self.failures=0
            state=j.get('state');names={'queued':_ui('В очереди'),'running':_ui('Выполняется'),'done':_ui('Выполнено'),'failed':_ui('Ошибка'),'cancelled':_ui('Отменено'),'interrupted':_ui('Прервано'),'paused':_ui('Пауза')}
            value=names.get(state,state or _ui('Неизвестно'))+' · '+str(j.get('error') or j.get('progress') or '')
            self.message.setText(value)
            if state in TERMINAL:
                self.timer.stop();self.ident=None
                for b in self.buttons:b.setEnabled(True)
                self.done(value)
        def fail(e):
            if not isValid(self.window):return
            self.pending=False;self.failures+=1
            self.message.setText(_ui('Статус недоступен, повторяем запрос · ')+str(e))
            if self.failures>=3:
                self.timer.stop();self.ident=None
                for b in self.buttons:b.setEnabled(True)
                self.message.setText(_ui('Операция принята; автоматическое отслеживание недоступно · ')+str(e)+_ui(' · проверьте задания сервера'))
        self.owner.async_call(lambda:find_job(self.api,ident),loaded,fail,guard=False)
