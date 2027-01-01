"""Native Qt 6 RKT workspace. Reuses the deployed agent, Store and desktop API.

Native Qt widgets and signals; controller contains independent task and storage logic.
"""
from __future__ import annotations
from rkt_qt.language import text as _ui, english, language_menu
from .api import user_error
import base64, html, json, os, queue, re, threading, time, uuid
from pathlib import Path
from PySide6 import QtCore as C, QtGui as G, QtNetwork as N, QtWidgets as W
from . import __version__, settings, qt_theme as T
from shiboken6 import isValid
from rkt_qt.widgets import error_dialog, error_summary
from rkt_qt.models import table,selected,fill
from .controller import Controller
from .native_dialogs import NativeDialogs
from .dialog_ui import dialog as make_dialog, action_role, decorate_button, card
from .live_feed import TimelineView, CardHandle, tool_label
from .sidebar import ChatList
from .update_dialog import Updates
from .operator_dialogs import OperatorDialogs
from .notifications import Inbox
from .compute import Managed, check_scope
from .presets import DEFAULT, install_spaces
from .edition import CORPORATE, CHANNEL, MEDIA_PRESET, PRESETS, PRODUCT, install_compute_profiles
from .project_ui import ProjectPanels
from .workspace_data import context_readout, supervisor_details, supervisor_effect_details
from .tray_panel import Tray
from .api import ApiError
from .store import Store
from .runs import Runs
from .ux_store import UXStore, ACTIVE, rejected_chat_context
from .interaction import controls, ENUM_LABELS
from .portable import clean
from . import qt_preview
from .ux import STATES, MODES

Qt=C.Qt


def label(text='',role='',wrap=False):
    w=W.QLabel(str(text));w.setTextFormat(Qt.TextFormat.PlainText);w.setWordWrap(wrap)
    if role:w.setProperty('role',role)
    return w

def box(role='',margin=0,spacing=8,horizontal=False):
    w=W.QFrame();w.setFrameShape(W.QFrame.Shape.NoFrame)
    if role:w.setProperty('role',role)
    l=W.QHBoxLayout(w) if horizontal else W.QVBoxLayout(w);l.setContentsMargins(margin,margin,margin,margin);l.setSpacing(spacing);return w,l

class Value(C.QObject):
    changed=C.Signal(object)
    def __init__(self,value):super().__init__();self.value=value
    def get(self):return self.value
    def set(self,value):
        if value!=self.value:self.value=value;self.changed.emit(value)

class ChatTitle(W.QLabel):
    def __init__(self, value):
        super().__init__()
        self.setProperty('role','chatTitle')
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(W.QSizePolicy.Policy.Ignored,W.QSizePolicy.Policy.Preferred)
        self.set_title(value.get())
        value.changed.connect(self.set_title)

    def set_title(self, text):
        self.full_title=str(text)
        self.setAccessibleName(self.full_title)
        self.setToolTip('<qt>'+html.escape(self.full_title)+'</qt>')
        self.fit_title()

    def fit_title(self):
        line=' '.join(self.full_title.split())
        self.setText(self.fontMetrics().elidedText(line,Qt.TextElideMode.ElideRight,max(0,self.contentsRect().width()-2)))

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.fit_title()

    def changeEvent(self,event):
        super().changeEvent(event)
        if event.type()==C.QEvent.Type.FontChange and hasattr(self,'full_title'):
            self.fit_title()


def bound_label(var,role='',wrap=False):
    w=label(var.get(),role,wrap);var.changed.connect(w.setText);return w

def bound_entry(var):
    w=W.QLineEdit(str(var.get()));w.textChanged.connect(var.set);var.changed.connect(w.setText);return w

def bound_check(text,var,callback=None):
    w=W.QCheckBox(text);w.setChecked(var.get());w.toggled.connect(var.set);var.changed.connect(w.setChecked)
    if callback:w.toggled.connect(lambda _:callback())
    return w

class Window(W.QMainWindow):
    def __init__(self,owner):
        super().__init__();self.owner=owner;self.tray=None;self.exiting=False
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    def follow_system_theme(self):
        if self.owner.theme.get()=='System' and not self.owner._closed:
            self.owner.paint()

    def changeEvent(self,event):
        super().changeEvent(event)
        if (event.type()==C.QEvent.Type.WindowStateChange and self.isMinimized()
                and self.owner.settings.get('qt_minimize_to_tray') and W.QSystemTrayIcon.isSystemTrayAvailable()):
            C.QTimer.singleShot(0,self,self.minimize_to_tray)
    def minimize_to_tray(self):
        if not self.isMinimized():
            return
        self.hide_to_tray()
    def hide_to_tray(self):
        if not W.QSystemTrayIcon.isSystemTrayAvailable():
            return False
        if self.tray is None:self.tray=Tray(self)
        self.tray.icon.show()
        self.hide()
        return True
    def restore_from_tray(self):
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show();self.raise_();self.activateWindow()
        if self.tray:self.tray.icon.hide()
    def exit_application(self):
        self.exiting=True
        if not self.close():self.exiting=False
    def closeEvent(self,event):
        if not self.exiting and self.hide_to_tray():
            event.ignore()
            return
        if self.owner.shutdown():
            if self.tray:self.tray.icon.hide()
            event.accept()
            # A hidden tray window does not emit lastWindowClosed.
            if self.exiting:C.QCoreApplication.exit(0)
        else:event.ignore()
    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self.owner,'splitter'):self.owner.adapt_layout()

class ReadingColumn(W.QFrame):
    """Centred, maximum-width column that can shrink without changing the window minimum."""
    def sizeHint(self):
        hint=super().sizeHint();hint.setWidth(self.maximumWidth());return hint

class Composer(W.QPlainTextEdit):
    submit=C.Signal();files_dropped=C.Signal(list)
    def __init__(self,owner):
        super().__init__();self.owner=owner;self.setAcceptDrops(True);self.setPlaceholderText(_ui('Напишите сообщение…'));self.setProperty('role','composerInput');self.setMinimumHeight(44);self.setMaximumHeight(200);self.setTabChangesFocus(False);self.document().blockCountChanged.connect(self.resize_composer);self.textChanged.connect(self.resize_composer);self.resize_composer()
    def _focus_ring(self,active):
        frame=self.parentWidget()
        if frame and frame.property('role')=='composer':
            frame.setProperty('editing',active)
            frame.style().unpolish(frame);frame.style().polish(frame);frame.update()
    def focusInEvent(self,event):
        super().focusInEvent(event);self._focus_ring(True)
    def focusOutEvent(self,event):
        super().focusOutEvent(event);self._focus_ring(False)
    def resize_composer(self,*_):
        height=int(self.document().size().height()*self.fontMetrics().lineSpacing()+22)
        self.setFixedHeight(max(91 if self.window().height()>=1100 else 56 if self.window().height()>=730 else 40,min(200,height)))
    def resizeEvent(self,event):
        super().resizeEvent(event)
        if event.size().width()!=event.oldSize().width():self.resize_composer()
    def keyPressEvent(self,event):
        if event.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter) and event.modifiers() & Qt.KeyboardModifier.ControlModifier:self.submit.emit();return
        super().keyPressEvent(event)
    def insertFromMimeData(self,source):
        if source.hasUrls():
            paths=[u.toLocalFile() for u in source.urls() if u.isLocalFile()]
            if paths:self.files_dropped.emit(paths);return
        if source.hasImage() and self.owner.cid:
            image=source.imageData()
            if isinstance(image,G.QPixmap):image=image.toImage()
            if isinstance(image,G.QImage) and not image.isNull():
                folder=self.owner.store.path.parent/'clipboard';folder.mkdir(exist_ok=True);p=folder/('clipboard-'+str(time.time_ns())+'.png')
                if image.save(str(p)):self.files_dropped.emit([str(p)]);return
        super().insertFromMimeData(source)


class SafeBrowser(W.QTextBrowser):
    """Rich text with no remote image/resource fetch or automatic link opening."""
    def __init__(self,auto_size=True):
        super().__init__();self.auto_size=auto_size;self.setProperty('role','body');self.setOpenLinks(False);self.setOpenExternalLinks(False);self.setFrameShape(W.QFrame.Shape.NoFrame);self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded);self.document().setDocumentMargin(0);self.setSizePolicy(W.QSizePolicy.Policy.Expanding,W.QSizePolicy.Policy.Fixed);self.document().documentLayout().documentSizeChanged.connect(self.resize_body)
    def loadResource(self,kind,name):return None
    def resize_body(self,*_):
        if self.auto_size:
            height=max(26,min(760,int(self.document().size().height())+12));self.setFixedHeight(height)
    def resizeEvent(self,e):
        super().resizeEvent(e);self.resize_body()

def markdown_html(text,p,limit=64000):
    from markdown_it import MarkdownIt
    from .render import code_block_html
    md=MarkdownIt('commonmark',{'html':False,'linkify':False}).enable('table').enable('strikethrough');codes=[]
    def image(tokens,idx,options,env):return '<span>[Изображение: '+html.escape(tokens[idx].content)+']</span>'
    def fence(tokens,idx,options,env):
        t=tokens[idx];code=t.content;language=t.info.strip().split()[0] if t.info.strip() else 'text';n=len(codes);codes.append(code)
        return code_block_html(code,language,p,index=n)
    md.renderer.rules['image']=image;md.renderer.rules['fence']=fence;md.renderer.rules['code_block']=fence
    body=md.render(str(text)[:limit]);return body,codes

def markdown_css(p,size):
    return f"body {{color:{p['text']};font-size:{size}pt;line-height:145%;}} p {{margin:5px 0 11px 0;}} h1,h2,h3 {{margin-top:14px;margin-bottom:8px;font-weight:650;}} a {{color:{p['accent']};}} pre,code {{font-family:Consolas;background:{p['code']};}} blockquote {{margin-left:14px;color:{p['muted']};}} table {{border-collapse:collapse;}} th,td {{border:1px solid {p['border']};padding:6px;}} th {{background:{p['raised']};}}"



class StoreSignals(C.QObject):
    changed=C.Signal(object)

class QtWorkspace(ProjectPanels,Updates,OperatorDialogs,NativeDialogs,Controller):
    def __init__(self,app):
        from .instance import acquire
        self.app=app;self.instance=acquire(settings.ROOT);self.settings=settings.load();self.store=Store();self.ux=UXStore(self.store);self.inbox=Inbox(self.store);self.profiles=install_compute_profiles(self.settings);self.tokens={};self.cid=None;self.sid=None;self.pid=None;self.backend=None;self.generation=0;self.cursor=0;self.chats={};self.files=[];self.artifacts={};self.runs=Runs();self.run_computes={};self.sessions={};self.drafts={};self.composer_cache={};self.all_chats=True;self.monitoring={};self.loading=False;self.polling=False;self.q=queue.Queue();self.last_poll=0;self.draft_cache={};self.profile_ids={};self.last_status={}
        if not CORPORATE and not self.profiles and self.settings.get('address'):
            ident=uuid.uuid4().hex;self.profiles[ident]={'id':ident,'label':_ui('Вычислитель'),'address':self.settings['address'],'kind':'managed','domain':'RKT','context':65536,'vision':True,'token':self.settings.get('token','')};self.settings['compute_id']=ident
        install_spaces(self.store,self.profiles)
        self.sessions={key:value for key,p in self.profiles.items() if (value:=settings.restore_session(p))}
        self._closing=False;self._recovery_probe=False;self._recovery_checked={}
        for name,value in {'theme':self.settings.get('theme','Dark'),'accent':self.settings.get('accent','Blue'),'conn':_ui('Нет подключения'),'metrics':'VRAM — | RAM —','info':_ui('Начните новый разговор'),'status':'','profile':'auto','target':'image','state':'','attach_label':'','modelinfo':_ui('Ожидает подключения'),'compute_label':'','schedule_notice':_ui('Планировщик'),'search':'','queue_notice':'','chat_meta':'','event_filter':'','draft':''}.items():setattr(self,name,Value(value))
        self.font_size=Value(self.settings.get('font_size',11));self.warm=Value(True);self.restore=Value(True);self.follow=Value(True);self.archived=Value(False);self.filter_server=Value(False);self.queue_mode=Value(False)
        self.schedule_seen={};self.schedule_busy=False;self.schedule_rows=[];self.approval_counts={};self.notified={};self.draft_job=None;self.rendered_events={};self._filter_job=None;self._session_queue=set();self._closed=False;self._rendering=False;self._sending=set();self._stopping=set();self._model_loading=set();self.remote_text='';self.last_list_poll=0;self._list_revision=-1;self._feed_revision=-1;self._history_end=None;self._first_seq=0;self._stream_after=None;self._ui_busy=0;self._action_pending={};self._action_last={};self._action_context=None;self._icons=[];self._tool_cards={};self._local_links={};self._last_rendered='';self._program_select=False
        self._inspector_preferred=self.settings.get('qt_layout_revision')==4 and bool(self.settings.get('qt_inspector'))
        self.pal=T.palette(self.theme.get(),self.accent.get());self.colors=self.compat_colors();self.window=Window(self);language_menu(self.window);self.app.styleHints().colorSchemeChanged.connect(self.window.follow_system_theme);self.window.setWindowTitle('RKT AI Workspace '+__version__);self.window.setMinimumSize(940,620);self.window.resize(1440,900);self.build();self.store_signals=StoreSignals(self.window);self.store_signals.changed.connect(self.store_changed,Qt.ConnectionType.QueuedConnection);self._store_listener=self.store_signals.changed.emit;self.store.subscribe(self._store_listener);self._store_dirty=False;self._list_dirty=False;self._store_timer=C.QTimer(self.window);self._store_timer.setSingleShot(True);self._store_timer.timeout.connect(self.flush_store);self.paint();self.reload_spaces();self.all_chats=True;self.refresh();self.reload_profiles();self.restore_layout();self.window.show();self.schedule(70,self.consume);self.schedule(250,self.poll);self.schedule(2000,self.poll_schedules);self.schedule(1500,self.ux_tick);self.schedule(250,self.update_controls);self.start_updates()
    def worktrees_dialog(self):
        from .worktree_dialog import show
        return show(self)
    def compat_colors(self):
        p=self.pal;return (p['window'],p['surface'],p['text'],p['muted'],p['border'],p['hover'],p['selected'],p['accent'],p['success'],p['danger'],p['warn'])
    def menu(self,widget,entries):
        menu=W.QMenu(widget)
        for name,fn in entries:
            if name is None:menu.addSeparator();continue
            action=menu.addAction(name);role,ico=action_role(name);action.setIcon(T.icon(ico,self.pal['danger'] if role=='dangerAction' else self.pal['muted'])) if ico else None
            if fn is None:action.setEnabled(False);continue
            key='main-menu:'+name+':'+str(id(action));action.triggered.connect(lambda _,fn=fn,key=key:self.invoke(fn,key=key))
        return menu
    def popup_menu(self,menu,point):
        previous=getattr(self,'_popup_menu',None)
        if previous is not None and previous is not menu and isValid(previous):previous.close()
        self._popup_menu=menu
        def dispose():
            if getattr(self,'_popup_menu',None) is menu:self._popup_menu=None
            if isValid(menu):menu.deleteLater()
        menu.aboutToHide.connect(dispose)
        menu.popup(point)
    def menu_btn(self,title,entries,icon_name=None):
        role='menuIcon' if title in ('⋯','⌄') else 'ghost'
        symbol={'⋯':'more','⌄':'chevron'}.get(title)
        w=self.newbtn('' if symbol else title,None,role,icon_name or symbol)
        if symbol:
            name=_ui('Действия чата') if title=='⋯' else _ui('Тип нового чата')
            w.setAccessibleName(name)
            w.setToolTip(name)
        w.setMenu(self.menu(w,entries))
        return w
    def newbtn(self,text,fn,role='',icon_name=None):
        w=W.QPushButton(text);w._key='button:'+str(id(w))
        if role:w.setProperty('role',role)
        if icon_name:w.setIcon(T.icon(icon_name,self.pal['onaccent'] if role=='primary' else self.pal['muted']));self._icons.append((w,icon_name,role))
        if fn:w.clicked.connect(lambda _:self.invoke(fn,key=w._key))
        return w
    def invoke(self,fn,*args,key=None):
        if not fn:return
        old=self._action_context
        if key is not None:
            now=time.monotonic()
            if key in self._action_pending or now-self._action_last.get(key,-10)<.3:return
            self._action_pending[key]=1;self._action_last[key]=now;self._action_context=key
        try:return fn(*args)
        except Exception as e:self.show_error(e)
        finally:
            if key is not None:self._action_context=old;self.release_action(key)
    def schedule(self,delay,fn):
        timer=C.QTimer(self.window);timer.setSingleShot(True)
        def run():
            timer.deleteLater()
            if not self._closed:fn()
        timer.timeout.connect(run);timer.start(delay);return timer
    def cancel_timer(self,timer):
        if timer is not None and isValid(timer):timer.stop();timer.deleteLater()
    def beep(self):self.app.beep()
    def ask_text(self,title,prompt,initial='',secret=False):
        value,ok=W.QInputDialog.getText(self.window,title,prompt,W.QLineEdit.EchoMode.Password if secret else W.QLineEdit.EchoMode.Normal,str(initial));return value if ok else None
    def confirm(self,title,prompt):return W.QMessageBox.question(self.window,title,prompt)==W.QMessageBox.StandardButton.Yes
    def save_file(self,name,pattern=_ui('Все файлы (*)')):return W.QFileDialog.getSaveFileName(self.window,_ui('Сохранить'),name,pattern)[0]
    def pick_files(self):return W.QFileDialog.getOpenFileNames(self.window,_ui('Добавить вложения'))[0]
    def combo(self,var,callback):
        w=W.QComboBox();w._value=var
        def update(value):
            blocker=C.QSignalBlocker(w);w.setCurrentIndex(w.findText(str(value)));del blocker
        var.changed.connect(update)
        w.activated.connect(lambda _: (var.set(w.currentText()),self.invoke(callback)))
        return w
    def set_choices(self,w,values):
        blocker=C.QSignalBlocker(w);w.clear();w.addItems(list(values));w.setCurrentIndex(w.findText(str(w._value.get())));del blocker
    def append_table(self,view,ident,cells):
        m=view.model();n=len(m.rows);m.beginInsertRows(C.QModelIndex(),n,n);m.rows.append((ident,tuple(map(str,cells))));m.endInsertRows()
    def replace_table(self,view,rows):
        m=view.model();m.beginResetModel();m.rows=list(rows);m.endResetModel()
    def selected_row(self,view):return selected(view)
    def export_local_results(self):
        from .artifacts import export_results
        cid=self.cid
        space=self.store.chat_summary(cid)['space']
        files=tuple(dict(e) for e in self.artifacts.values() if e.get('path'))
        if not files:return
        directory=W.QFileDialog.getExistingDirectory(self.window,_ui('Сохранить результаты в новую папку'))
        if not directory:return
        self.async_call(lambda:export_results(directory,space,cid,files),
                        lambda path:self.status.set(_ui('Результаты сохранены: ')+str(path)))

    def remember_dimensions(self,path,value):
        if value and any(str(e.get('path'))==path for e in self.artifacts.values()):
            self._dimensions[path]=value
            self.refresh_art_actions()

    def refresh_art_actions(self,*_):
        if hasattr(self,'results_strip'):
            count=len(self.artifacts)
            local=sum(bool(e.get('path')) for e in self.artifacts.values())
            self.tabs.setTabText(self.tabs.indexOf(self.arts_tab),_ui('Артефакты')+(f'  {count}' if count else ''))
            self.export_results_button.setText(_ui('Скачать все') if local==count else _ui('Сохранить локальные'))
            extensions={Path(e.get('name','')).suffix.lstrip('.').upper() for e in self.artifacts.values()}
            fmt=next(iter(extensions)) if len(extensions)==1 else ''
            noun=_ui('файл') if count%10==1 and count%100!=11 else _ui('файла') if count%10 in (2,3,4) and count%100 not in (12,13,14) else _ui('файлов')
            sizes={getattr(self,'_dimensions',{}).get(str(e.get('path'))) for e in self.artifacts.values()}
            dimensions=next(iter(sizes)) if len(sizes)==1 else ''
            self.results_info.setText('   ·   '.join(filter(None,(f'{count} {noun}',fmt,dimensions,(_ui('Локально: ') + f'{local}') if local!=count else ''))))
            self.export_results_button.setVisible(local>1)
            self.results_strip.setVisible(local>1 and self.tabs.currentWidget()==self.chat_tab)
        available=self.arttree.model().rowCount()>0
        active=available and self.selected_artifact() is not None
        self.art_hint.setText(_ui('Выберите файл в таблице.') if available else _ui('Здесь появятся файлы из текущей истории диалога.'))
        self.art_hint.setVisible(not active)
        for button in self.art_buttons:
            button.setEnabled(active)

    def selected_artifact(self):return selected(self.arttree)
    def select_artifact(self,ident):
        for i,row in enumerate(self.arttree.model().rows):
            if row[0]==ident:self.arttree.selectRow(i);return True
        return False
    def shortcut(self,key,fn):
        sh=G.QShortcut(G.QKeySequence(key),self.window);sh.activated.connect(lambda:self.invoke(fn,key='shortcut:'+key));return sh
    def build(self):
        body=W.QWidget()
        outer=W.QVBoxLayout(body);outer.setContentsMargins(0,0,0,0);outer.setSpacing(0)
        self.window.setCentralWidget(body)
        self.splitter=W.QSplitter(Qt.Orientation.Horizontal);self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(1);outer.addWidget(self.splitter,1)

        side,sl=box('sidebar',15,6);side.setObjectName('workspaceNav');side.setMinimumWidth(236);side.setMaximumWidth(390)
        self.splitter.addWidget(side)
        brand=W.QHBoxLayout();brand.setSpacing(6)
        mark=label('R.');mark.setObjectName('appBadge');mark.setAlignment(Qt.AlignmentFlag.AlignCenter);mark.setFixedSize(34,34);brand.addWidget(mark)
        brand.addWidget(label('RKT AI','brand'),1)
        tools=self.newbtn(_ui('Настройки'),self.settings_panel,'nav','settings')
        tools.setToolTip(_ui('Настройки'));tools.setAccessibleName(_ui('Настройки'));brand.addStretch()
        self.side=side
        collapse=self.newbtn('',self.toggle_sidebar,'compact','panel')
        collapse.setAccessibleName(_ui('Свернуть навигацию'));collapse.setToolTip(_ui('Свернуть навигацию · Ctrl+B'))
        brand.addWidget(collapse)
        sl.addLayout(brand);sl.addSpacing(17)
        row=W.QHBoxLayout();row.setSpacing(5)
        self.new_conversation=self.newbtn(_ui('Новый чат'),lambda:self.quick_chat(DEFAULT),'newChat','plus')
        self.new_conversation.setAccessibleName(_ui('Новый чат'))
        self.new_conversation.setToolTip(_ui('Новый чат · Ctrl+N'))
        key_hint=label('Ctrl N','muted')
        key_hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        new_layout=W.QHBoxLayout(self.new_conversation)
        new_layout.setContentsMargins(0,0,14,0);new_layout.addStretch();new_layout.addWidget(key_hint)
        self.new_hint=key_hint
        row.addWidget(self.new_conversation,1)
        create=self.menu_btn('⌄',[(entry[0],lambda k=k:self.quick_chat(k)) for k,entry in PRESETS.items()]+
                             [(None,None),(_ui('Независимый чат'),lambda:self.new_chat(independent=True)),
                              (_ui('Расширенные настройки'),self.new_chat)])
        create.setToolTip(_ui('Тип нового чата'));create.setAccessibleName(_ui('Тип нового чата'))
        row.addWidget(create);sl.addLayout(row)
        search=bound_entry(self.search);search.setProperty('role','sidebarSearch');search.setAccessibleName(_ui('Поиск по чатам'));search.setPlaceholderText(_ui('Поиск по чатам'));search.addAction(T.icon('search',self.pal['muted']),W.QLineEdit.ActionPosition.LeadingPosition);sl.addWidget(search);self.search.changed.connect(lambda *_:self.filter_changed());self.search_widget=search
        sl.addSpacing(5)
        row=W.QHBoxLayout();row.addWidget(label(_ui('Пространства'),'eyebrow'));row.addStretch(1)
        space_tools=self.menu_btn('⋯',[(_ui('Новый проект'),self.project_dialog),(_ui('Новое пространство'),lambda:self.space_dialog(False)),(_ui('Параметры пространства'),lambda:self.space_dialog(True)),(None,None),(_ui('Знания и индекс'),self.knowledge_dialog),(_ui('Подключения SSH / WinRM / API'),self.target_dialog),(_ui('Учётные данные'),self.credentials_dialog),(None,None),(_ui('Скрипты'),self.script_dialog),(_ui('Инструменты и расписания'),self.professional_dialog),('Git Worktrees',self.worktrees_dialog)])
        space_tools.setAccessibleName(_ui('Действия пространства'));space_tools.setToolTip(_ui('Действия пространства'))
        filters=self.menu_btn(_ui('Фильтр'),[(_ui('Все пространства'),self.show_all_spaces),(_ui('Только текущее пространство'),self.show_current_space),(_ui('Только выбранный сервер'),lambda:self.set_filter('server')),(_ui('Архив'),lambda:self.set_filter('archive')),(_ui('Сбросить фильтры'),lambda:self.set_filter('reset'))])
        row.addWidget(filters);row.addWidget(space_tools);sl.addLayout(row)
        self.filter_caption=label('','muted',True);self.filter_caption.hide();sl.addWidget(self.filter_caption)
        self.listbox=ChatList(self);self.listbox.widget.setObjectName('workspaceHistory');sl.addWidget(self.listbox.widget,1)
        sl.addWidget(self.divider())
        sl.addWidget(self.newbtn(_ui('Очередь сообщений'),self.message_queue,'nav','list'))
        sl.addWidget(tools)
        sl.addWidget(self.divider())
        center=self.newbtn(_ui('Центр управления'),self.toggle_inspector,'nav','server')
        center.setObjectName('controlCenter')
        center.setToolTip(_ui('Вычислители, модели, нагрузка и задания'))
        sl.addWidget(center)
        schedule_status=bound_label(self.schedule_notice,'muted',True)
        schedule_status.setVisible(self.schedule_notice.get()!='Планировщик')
        self.schedule_notice.changed.connect(lambda value:schedule_status.setVisible(value!='Планировщик'))
        sl.addWidget(schedule_status)

        # The conversation is the primary content, not a second control panel.
        central,cl=box('',0,0);central.setObjectName('workspaceCentral');central.setMinimumWidth(480);self.splitter.addWidget(central)
        header,hl=box('workspaceHeader',12,0);top=W.QHBoxLayout();top.setSpacing(10)
        hl.setContentsMargins(28,15,20,15)
        self.reopen=self.newbtn('',self.toggle_sidebar,'compact','panel')
        self.reopen.setAccessibleName(_ui('Показать навигацию'));self.reopen.hide();top.addWidget(self.reopen)
        self.breadcrumb=label('','muted')
        self.breadcrumb.setTextFormat(Qt.TextFormat.PlainText)
        top.addWidget(self.breadcrumb)
        self.head_title=ChatTitle(self.info)
        top.addWidget(self.head_title,1)
        self.header_connection=self.newbtn(_ui('Войти'),self.open_connection,'connection')
        top.addWidget(self.header_connection)
        theme=self.newbtn('',self.switch_theme,'compact','sun');theme.setIconSize(C.QSize(21,21))
        theme.setAccessibleName(_ui('Сменить тему'));theme.setToolTip(_ui('Сменить тему'))
        top.addWidget(theme)
        top.addWidget(self.menu_btn('⋯',[(_ui('Параметры задачи'),self.chat_settings),(_ui('Изменить / повторить запрос'),self.edit_message),(None,None),('Git Diff',self.diff_panel),('Git Worktrees',self.worktrees_dialog),(None,None),(_ui('Вложения'),self.attachment_panel),(_ui('Очередь сообщений'),self.message_queue),(_ui('Полная история'),self.full_history),(_ui('Экспорт Markdown'),lambda:self.chat_action('export')),(_ui('Сменить вычислитель'),self.rebind_chat),(_ui('О программе'),self.about)]))
        toggle=self.newbtn('',self.toggle_inspector,'ghost','panel');toggle.setToolTip(_ui('Показать / скрыть вычислитель'));top.addWidget(toggle);hl.addLayout(top)
        self.head_meta=bound_label(self.chat_meta,'muted',True)
        self.head_meta.hide();hl.addWidget(self.head_meta)
        self.chat_meta.changed.connect(lambda text:self.head_title.setToolTip(self.head_title.full_title+' · '+text))
        cl.addWidget(header)
        self.tabs=W.QTabWidget();self.tabs.setObjectName('workspaceTabs');self.tabs.setDocumentMode(False);self.tabs.tabBar().setExpanding(False);self.tabs.tabBar().setDrawBase(False);cl.addWidget(self.tabs,1)
        chat_page,chatlay=box('',0,0);self.chat_tab=chat_page;self.tabs.addTab(chat_page,_ui('Диалог'))
        self.history_row_widget,self.history_row=box('historyTools',8,3,True)
        self.history_row.setContentsMargins(20,2,20,2)
        self.history_row.addStretch(1)
        history=self.menu_btn(_ui('История'),[(_ui('Ранее'),self.older_history),(_ui('Последние'),self.latest_history),
                                          (_ui('В конец'),self.to_bottom),(_ui('Полная история'),self.full_history)])
        auto=history.menu().addAction(_ui('Следить за ответом'))
        auto.setCheckable(True);auto.setChecked(self.follow.get())
        auto.toggled.connect(self.follow.set);self.follow.changed.connect(auto.setChecked)
        self.follow.changed.connect(lambda value:self.to_bottom() if value else None)
        jump=self.newbtn(_ui('↓ К последнему'),lambda:self.latest_history() if self._history_end is not None else self.to_bottom(),'compact')
        jump.hide();self.history_row.addWidget(jump)
        self.history_row.addWidget(history);chatlay.addWidget(self.history_row_widget)
        self.feed_stack=W.QStackedWidget();self.scroll=TimelineView(self);self.scroll.dimensions_ready.connect(self.remember_dimensions);self.scroll.setObjectName('workspaceTimeline');self.feed_stack.addWidget(self.scroll);self.welcome_page,self.welcome_layout=box('',26,12);self.feed_stack.addWidget(self.welcome_page);chatlay.addWidget(self.feed_stack,1)
        def show_jump(*_):jump.setVisible(not self.scroll.tail_pinned and self.scroll.verticalScrollBar().maximum()>0)
        self.scroll.tail_intent_changed.connect(show_jump);self.scroll.verticalScrollBar().rangeChanged.connect(show_jump)
        self.logs_tab,logs=box('',12,8);self.tabs.addTab(self.logs_tab,_ui('Действия'));lf=W.QHBoxLayout();filt=bound_entry(self.event_filter);filt.setPlaceholderText(_ui('Поиск по командам и событиям'));lf.addWidget(filt,1);lf.addWidget(self.newbtn(_ui('Копировать вывод'),lambda:self.copy_text(self.log.toPlainText()),'ghost'));logs.addLayout(lf);self.event_filter.changed.connect(lambda *_:self.filter_events());split=W.QSplitter(Qt.Orientation.Vertical);self.eventtree=table([_ui('Время'),_ui('Тип'),_ui('Действие / результат')]);self.eventtree.setColumnWidth(0,80);self.eventtree.setColumnWidth(1,140);self.eventtree.selectionModel().currentChanged.connect(self.event_selected);split.addWidget(self.eventtree);self.log=W.QPlainTextEdit();self.log.setReadOnly(True);self.log.setLineWrapMode(W.QPlainTextEdit.LineWrapMode.NoWrap);self.log.setFont(G.QFont('Consolas',10));split.addWidget(self.log);split.setSizes([220,400]);logs.addWidget(split,1)
        self.arts_tab,arts=box('',12,8);self.tabs.addTab(self.arts_tab,_ui('Артефакты'));self.arttree=table([_ui('Файл'),_ui('Размер')],numeric=(1,));self.arttree.setColumnWidth(0,420);arts.addWidget(self.arttree,1);self.arttree.doubleClicked.connect(lambda _:self.preview_artifact())
        self.art_hint=label('','muted',True)
        arts.addWidget(self.art_hint)
        actions=W.QHBoxLayout()
        self.export_results_button=self.newbtn(_ui('Скачать все'),self.export_local_results,'secondary','download')
        self.export_results_button.setObjectName('exportGallery')
        self.export_results_button.setToolTip(_ui('Сохранить локальные результаты текущей страницы в новую папку'))
        self.export_results_button.hide()
        self.art_buttons=[]
        for caption,callback in [(_ui('Предпросмотр'),self.preview_artifact),(_ui('Сохранить…'),self.download),
                                 (_ui('Открыть папку'),self.open_artifact_folder),(_ui('Копировать путь'),self.copy_artifact_path)]:
            button=self.newbtn(caption,callback)
            self.art_buttons.append(button)
            actions.addWidget(button)
        actions.addStretch(1)
        arts.addLayout(actions)
        model=self.arttree.model()
        for signal in (model.rowsInserted,model.rowsRemoved,model.modelReset,self.arttree.selectionModel().currentChanged):
            signal.connect(self.refresh_art_actions)
        self.refresh_art_actions()
        self.setup_project_panels(box)

        # One compact composer, centred on the same reading column as the feed.
        compose_wrap,cw=box('',0,5);cw.setContentsMargins(24,8,24,18);self.compose_wrap=compose_wrap
        compose_column=ReadingColumn();cc=W.QVBoxLayout(compose_column);cc.setContentsMargins(0,0,0,0);cc.setSpacing(5);self.compose_column=compose_column;compose_column.setMaximumWidth(T.READING_WIDTH);cw.addWidget(compose_column,0,Qt.AlignmentFlag.AlignHCenter)
        compose_column.setSizePolicy(W.QSizePolicy.Policy.Expanding,W.QSizePolicy.Policy.Preferred)
        results,results_layout=box('',0,8,True)
        self.results_info=label('','muted',True)
        results_layout.addWidget(self.export_results_button)
        results_layout.addWidget(self.results_info,1)
        self.results_strip=results;results.hide();cc.addWidget(results)
        # Reclaim any unused space below a short gallery for the export row.
        # The editor stays pinned while the file count follows the last tile.
        self.results_gap=W.QSpacerItem(0,0,W.QSizePolicy.Policy.Minimum,W.QSizePolicy.Policy.Fixed)
        cc.addItem(self.results_gap)
        self.result_layout=cc
        self.gap_timer=C.QTimer(self.window)
        self.gap_timer.setSingleShot(True)
        self.gap_timer.timeout.connect(self.align_results)
        for signal in (self.scroll.records.rowsInserted,self.scroll.records.rowsRemoved,self.scroll.records.modelReset,
                       self.scroll.records.dataChanged,self.scroll.verticalScrollBar().rangeChanged,self.tabs.currentChanged):
            signal.connect(lambda *_:self.gap_timer.start(0))
        self.send_message=label('','composerNotice',True);self.send_message.hide();cc.addWidget(self.send_message)
        self.composer_frame,co=box('composer',14,5);self.input=Composer(self);self.input.setAccessibleName(_ui('Сообщение'));self.input.submit.connect(lambda:self.invoke(self.send,key=self.send_button._key));self.input.files_dropped.connect(lambda files:self.invoke(self.add_files,files));self.input.textChanged.connect(self.on_draft);co.addWidget(self.input)
        self.tabs.currentChanged.connect(self.refresh_art_actions)
        self.attachment_caption=bound_label(self.attach_label,'muted',True);self.attachment_caption.setVisible(bool(self.attach_label.get()));self.attach_label.changed.connect(lambda text:self.attachment_caption.setVisible(bool(text)));co.addWidget(self.attachment_caption)
        self.attachment_rail=W.QScrollArea();self.attachment_rail.setObjectName('composerAttachments');self.attachment_rail.setWidgetResizable(True);self.attachment_rail.setFixedHeight(112);self.attachment_rail.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded);self.attachment_rail.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        attachment_body=W.QWidget();self.attachment_layout=W.QHBoxLayout(attachment_body);self.attachment_layout.setContentsMargins(2,2,2,2);self.attachment_layout.setSpacing(5);self.attachment_rail.setWidget(attachment_body);self.attachment_rail.setVisible(False);co.addWidget(self.attachment_rail)
        self.composer_frame.setObjectName('messageBox')
        self.input.setObjectName('messageEditor')
        self.input.setFrameShape(W.QFrame.Shape.NoFrame)
        self.input.document().setDocumentMargin(4)
        self.input.setPlaceholderText(_ui('Напишите сообщение…'))
        co.setContentsMargins(18,14,14,12)
        co.setSpacing(8)
        row=W.QHBoxLayout();row.setSpacing(6)
        self.attach_btn=self.newbtn('',self.attach,'compact','attachment')
        self.attach_btn.setToolTip(_ui('Вложить файл · Ctrl+O'))
        self.attach_btn.setAccessibleName(_ui('Вложить файл'))
        self.attach_btn.setIconSize(C.QSize(24,24))
        self.files_button=self.newbtn(_ui('Файлы'),self.attachment_panel,'compact')
        self.voice_button=self.newbtn(_ui('Голос'),self.voice_input,'compact')
        self.compute_button=self.newbtn(_ui('Вычислитель'),self.compute_menu,'compact')
        self.compute_button.setMaximumWidth(244)
        self.compute_button.setAccessibleName(_ui('Выбрать модель и вычислитель'))
        self.supervisor_button=self.newbtn(_ui('Супервизор'),self.supervisor_menu,'compact','shield')
        self.supervisor_button.setAccessibleName(_ui('Супервизор и разрешения'))
        self.permission_caption=label('','muted',True)
        self.permission_caption.setMinimumWidth(0)
        self.resume_button=self.newbtn(_ui('Продолжить'),lambda:self.send(True),'compact')
        self.resume_button.setParent(self.composer_frame);self.resume_button.hide()
        self.stop_button=self.newbtn(_ui('Стоп'),self.stop,'compact','stop')
        self.send_button=self.newbtn(_ui('Отправить'),self.send,'primary','send')
        self.send_button.setObjectName('sendMessage')
        self.send_button.setToolTip(_ui('Отправить · Ctrl+Enter'))
        self.more_message=self.newbtn('•••',self.message_options,'compact')
        self.more_message.setAccessibleName(_ui('Другие действия с сообщением'))
        self.more_message.setToolTip(_ui('Продолжить задачу, вложения и настройки'))
        row.addWidget(self.attach_btn)
        for option in (self.compute_button,self.supervisor_button):
            sep=W.QFrame();sep.setObjectName('toolbarDivider');sep.setFixedSize(1,21)
            row.addWidget(sep);row.addWidget(option)
        row.addStretch(1)
        row.addWidget(self.more_message)
        row.addWidget(self.stop_button)
        row.addWidget(self.send_button)
        co.addLayout(row)
        cc.addWidget(self.composer_frame)
        self.aux_bar,foot=box('',0,6,True)
        foot.addWidget(self.files_button);foot.addWidget(self.voice_button)
        foot.addWidget(self.permission_caption,1)
        self.queue_check=bound_check(_ui('Следующее задание'),self.queue_mode)
        self.queue_check.clicked.connect(self.toggle_checklist)
        self.queue_check.setToolTip(_ui('Ставить сообщения в очередь и автоматически запускать пункты загруженного чек-листа'))
        foot.addWidget(self.queue_check);foot.addWidget(bound_label(self.queue_notice,'muted'))
        cc.addWidget(self.aux_bar)
        cl.addWidget(compose_wrap)

        inspector_body,il=box('sidebar',16,12);inspector_body.setObjectName('workspaceInspectorBody')
        self.inspector=W.QScrollArea();self.inspector.setObjectName('workspaceInspector');self.inspector.setProperty('role','sidebar');self.inspector.setWidgetResizable(True);self.inspector.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff);self.inspector.setWidget(inspector_body);self.inspector.setMinimumWidth(290);self.inspector.setMaximumWidth(440);self.splitter.addWidget(self.inspector)
        right_header=W.QHBoxLayout()
        right_header.addWidget(label(_ui('Вычислитель'),'heading'),1)
        configure=self.newbtn('',self.connect_dialog,'compact','settings')
        configure.setAccessibleName(_ui('Подключения'));configure.setToolTip(_ui('Подключения'))
        right_header.addWidget(configure);il.addLayout(right_header)
        self.connection_label=bound_label(self.conn,'muted',True);il.addWidget(self.connection_label)
        self.login_card,lc=box('card',13,8);il.addWidget(self.login_card)
        self.login_hint=label('','muted',True);lc.addWidget(self.login_hint)
        self.login_button=self.newbtn(_ui('Войти'),self.open_connection,'primary');lc.addWidget(self.login_button)

        self.connected_details,connected=box('',0,12);il.addWidget(self.connected_details)
        self.server_queue,queue_layout=box('card',13,7);connected.addWidget(self.server_queue)
        queue_layout.addWidget(label(_ui('Очередь вычислителя'),'section'))
        self.queue_summary=label('','metricDetail',True);queue_layout.addWidget(self.queue_summary)
        self.queue_position=label('','metricValue',True);queue_layout.addWidget(self.queue_position)
        queue_layout.addWidget(self.newbtn(_ui('Открыть очередь'),self.show_jobs,'ghost'))
        self.server_queue.hide()
        self.task_card,tr=box('card',13,8);connected.addWidget(self.task_card)
        self.task_header=self.newbtn(_ui('Текущее задание'),lambda:self.task_body.setVisible(not self.task_body.isVisible()),'nav')
        tr.addWidget(self.task_header)
        self.task_body,tb=box('',0,5);tr.addWidget(self.task_body)
        self.task_title=label('','section',True);tb.addWidget(self.task_title)
        self.task_phase=label('','muted',True);tb.addWidget(self.task_phase)
        self.task_count=label('','metricDetail');tb.addWidget(self.task_count)
        self.task_meter=W.QProgressBar();self.task_meter.setTextVisible(False);tb.addWidget(self.task_meter)
        tb.addWidget(self.newbtn(_ui('Открыть задачи'),lambda:self.tabs.setCurrentWidget(self.tasks_tab),'ghost'))
        self.task_card.hide()
        self.gpu_picker=W.QComboBox();self.gpu_picker.hide()
        self.gpu_picker.currentIndexChanged.connect(lambda *_:self.render_metrics(self.last_status or getattr(self,'_stale_status',{})))
        self.metric_labels={};self.metric_bars={};self.metric_details={}
        metrics_card,metrics=box('card',13,9);connected.addWidget(metrics_card)
        metrics.addWidget(label(_ui('Нагрузка'),'section'));metrics.addWidget(self.gpu_picker)
        for key,title in [('cpu','CPU'),('ram','RAM'),('gpu','GPU'),('vram','VRAM')]:
            line=W.QHBoxLayout();line.setSpacing(6);line.addWidget(label(title,'metricName'))
            detail=label('—','metricDetail');line.addWidget(detail,1);self.metric_details[key]=detail
            value=label('—','metricValue');line.addWidget(value);self.metric_labels[key]=value
            metrics.addLayout(line)
            bar=W.QProgressBar();bar.setRange(0,100);bar.setTextVisible(False)
            bar.setProperty('role','loadMeter');bar.setFixedHeight(4);metrics.addWidget(bar);self.metric_bars[key]=bar
        summary,summary_layout=box('card',12,4)
        counts=W.QGridLayout();counts.setHorizontalSpacing(8);counts.setVerticalSpacing(4)
        self.speed=label('—','metricValue');self.prompt_speed=label('—','metricValue');self.jobs_value=label('—','metricValue')
        for col,(caption,value) in enumerate(((_ui('Генерация'),self.speed),(_ui('Промпт'),self.prompt_speed),(_ui('Задания'),self.jobs_value))):
            title=label(caption,'muted')
            if value is self.jobs_value:title.setToolTip(_ui('Задания на сервере'))
            counts.addWidget(title,0,col);counts.addWidget(value,1,col);counts.setColumnStretch(col,1)
        summary_layout.addLayout(counts);connected.addWidget(summary)
        ctx,context=box('card',13,7);connected.addWidget(ctx)
        context.addWidget(label(_ui('Контекст'),'section'))
        self.context_usage=label('—','metricValue',True);context.addWidget(self.context_usage)
        self.context_meter=W.QProgressBar();self.context_meter.setTextVisible(False);self.context_meter.hide();context.addWidget(self.context_meter)
        self.context_tokens=label('','metricDetail',True);context.addWidget(self.context_tokens)
        self.context_cache=label('','metricDetail',True);context.addWidget(self.context_cache)
        modelcard,mod=box('card',13,8);mod.addWidget(label(_ui('Модели'),'section'))
        mod.addWidget(bound_label(self.modelinfo,'muted',True))
        model_actions=W.QHBoxLayout()
        model_actions.addWidget(self.newbtn(_ui('Каталог'),self.model_catalog,'compact'))
        model_actions.addWidget(self.newbtn(_ui('Резидентность'),self.models_panel,'compact'))
        mod.addLayout(model_actions);connected.addWidget(modelcard)
        for title,fn,icon in [(_ui('Все вычислители'),self.all_servers,'server'),(_ui('История нагрузки'),self.history_metrics,'activity'),(_ui('Задания'),self.show_jobs,'list')]:
            connected.addWidget(self.newbtn(title,fn,'nav',icon))
        il.addStretch(1)
        il.addWidget(self.menu_btn(_ui('Управление'),[(_ui('Все вычислители'),self.all_servers),(_ui('Задания сервера'),self.show_jobs),(_ui('История нагрузки'),self.history_metrics),(_ui('Возможности API'),self.capabilities_panel),(_ui('Уведомления'),self.notification_center)]))
        self.conn.changed.connect(self.refresh_connection)
        self.refresh_connection(self.conn.get())
        self.splitter.setStretchFactor(0,0);self.splitter.setStretchFactor(1,1);self.splitter.setStretchFactor(2,0);self.splitter.setSizes([274,890,292])
        self.statusbar=W.QStatusBar();self.window.setStatusBar(self.statusbar);self.statusbar.addWidget(bound_label(self.status,'muted'),1);self.busy_bar=W.QProgressBar();self.busy_bar.setRange(0,0);self.busy_bar.setTextVisible(False);self.busy_bar.setFixedWidth(75);self.busy_bar.hide();self.statusbar.addPermanentWidget(self.busy_bar)
        for var in (self.theme,self.accent,self.font_size):var.changed.connect(lambda *_:self.paint())
        self.draft.changed.connect(lambda *_:self.stream_changed());self._shortcuts=[self.shortcut(k,fn) for k,fn in [('Ctrl+B',self.toggle_sidebar),('Ctrl+N',lambda:self.quick_chat(DEFAULT)),('Ctrl+Shift+N',self.new_chat),('Ctrl+F',self.search_widget.setFocus),('Ctrl+L',self.connect_dialog),('Ctrl+O',self.attach),('Ctrl+Shift+D',self.diff_panel),('F5',self.refresh),('F2',lambda:self.chat_action('rename'))]]
        self.tabs.tabBar().hide();self.reset_view();self.update_controls_once()

    def divider(self):
        line=W.QFrame();line.setProperty('role','divider');line.setFixedHeight(1);return line

    def display_size(self):
        return min(17,self.font_size.get()+(3 if getattr(self,'_wide',False) else 0))
    def paint(self):
        self.pal=T.palette(self.theme.get(),self.accent.get());self.colors=self.compat_colors();T.apply(self.app,self.pal,self.display_size());self.settings.update(theme=self.theme.get(),accent=self.accent.get(),font_size=self.font_size.get())
        self._icons=[(w,n,r) for w,n,r in self._icons if isValid(w)]
        for w,name,role in self._icons:
            if isValid(w):w.setIcon(T.icon(name,self.pal['onaccent'] if role=='primary' else self.pal['muted']))
        self.listbox.update_icons();self.listbox.widget.viewport().update();self.listbox.widget.doItemsLayout();self.scroll.delegate.clear();self.input.resize_composer()
    def restore_layout(self):
        geometry=self.settings.get('qt_geometry')
        if geometry:
            try:self.window.restoreGeometry(C.QByteArray.fromBase64(geometry.encode()))
            except Exception:pass
        else:
            m=re.match(r'(\d+)x(\d+)',str(self.settings.get('window_geometry','')))
            if m:self.window.resize(max(940,int(m[1])),max(620,int(m[2])))
        sizes=self.settings.get('qt_splitter_sizes') if self.settings.get('qt_layout_revision') in (3,4) else None
        if isinstance(sizes,list) and len(sizes)==3 and all(isinstance(v,int) for v in sizes):self.splitter.setSizes([max(236,sizes[0]),max(480,sizes[1]),max(290,sizes[2])])
        self.adapt_layout()
    def align_results(self):
        if not hasattr(self,'results_gap'):return
        gap=0
        view=self.scroll
        if self.results_strip.isVisible() and view.isVisible() and view.records.rowCount():
            last=view.visualRect(view.records.index(view.records.rowCount()-1))
            if last.isValid():
                total=view.viewport().height()+self.results_gap.sizeHint().height()
                content=last.bottom()+1+view.verticalScrollBar().value()
                gap=max(0,total-max(160,content+8))
        if self.results_gap.sizeHint().height()!=gap:
            self.results_gap.changeSize(0,gap,W.QSizePolicy.Policy.Minimum,W.QSizePolicy.Policy.Fixed)
            self.result_layout.invalidate()

    def message_options(self):
        menu=self.menu(self.window,[(_ui('Продолжить задачу'),lambda:self.send(True)),(_ui('Вложения'),self.attachment_panel),
            (_ui('Параметры задачи'),self.chat_settings),(_ui('Супервизор и разрешения'),self.supervisor_menu),
            (_ui('Очередь сообщений'),self.message_queue)])
        menu.actions()[0].setEnabled(self.resume_button.isEnabled())
        self.popup_menu(menu,self.more_message.mapToGlobal(self.more_message.rect().topRight()))

    def toggle_sidebar(self):
        visible=self.side.isHidden()
        self.side.setVisible(visible);self.reopen.setVisible(not visible)
        self.adapt_layout()

    def switch_theme(self):
        self.theme.set('Light' if T.effective_theme(self.theme.get())=='Dark' else 'Dark')
        self.save_settings()

    def adapt_layout(self):
        if not hasattr(self,'inspector'):return
        self.inspector.setVisible(self._inspector_preferred and self.window.width()>=1160)
        wide=self.window.width()>=1820 and self.window.height()>=920
        self.side.setMaximumWidth(420 if wide else 390)
        self.side.setMinimumWidth(400 if wide else 236)
        self.new_hint.setVisible(wide or self.side.width()>=265 and self.font_size.get()<=11)
        width=T.reading_width(self.window.width(),self.window.height())
        self.compose_column.setMaximumWidth(width)
        self.compose_column.updateGeometry()
        self.breadcrumb.setVisible(self.window.width()>=1120)
        self.input.resize_composer()
        self.gap_timer.start(0)
        if getattr(self,'_wide',None)!=wide:
            self._wide=wide
            if hasattr(self,'scroll'):self.paint()
    def open_connection(self):
        if self.backend:
            self.toggle_inspector()
        else:
            self.login_selected()
    def refresh_connection(self, status):
        profile=self.profiles.get(self.pid)
        online=bool(self.last_status)
        stale=bool(getattr(self,'_stale_status',None)) and not online
        self.connected_details.setVisible(online or stale)
        self.login_card.setVisible(not online)
        if not profile:
            action=_ui('Подключить')
            hint=_ui('Добавьте вычислитель для новых чатов и генерации.')
        elif not self.backend:
            action=_ui('Войти')
            hint=(_ui('Для входа нужен шестизначный код из приложения-аутентификатора.')
                  if profile.get('mfa') else _ui('Проверьте параметры подключения и токен.'))
        else:
            action=profile['label']
            hint=_ui('Проверяем связь. Состояние обновится автоматически.')
        if stale:action=_ui('Нет связи · ')+action
        self.header_connection.setText((_ui('Войти · ') + f'{profile['label']}') if profile and not self.backend else (action+'  ⌄' if online else action))
        self.header_connection.setToolTip(status)
        self.header_connection.setAccessibleName(action+' · '+status)
        if self.header_connection.property('online')!=online or self.header_connection.property('tone')!=self.pal['success']:
            self.header_connection.setIcon(T.icon('connected',self.pal['success']) if online else G.QIcon())
            self.header_connection.setProperty('tone',self.pal['success'])
            self.header_connection.setProperty('online', online)
            style=self.header_connection.style()
            style.unpolish(self.header_connection);style.polish(self.header_connection)
        self.login_hint.setText(hint)
        self.login_button.setText(action)
        self.login_button.setVisible(not self.backend)
    def set_inspector(self,visible):
        self._inspector_preferred=bool(visible)
        self.settings.update(qt_layout_revision=4,qt_inspector=self._inspector_preferred)
        self.adapt_layout()
        self.save_settings()
    def toggle_inspector(self):
        if self.window.width()<1160:
            # Keep controls available on small windows instead of squashing the composer.
            m=self.menu(self.window,[(_ui('Подключения'),self.connect_dialog),(_ui('Авторизация'),self.login_selected),(_ui('Все вычислители'),self.all_servers),(_ui('Резидентность'),self.models_panel),(_ui('Каталог моделей'),self.model_catalog),(_ui('История нагрузки'),self.history_metrics),(_ui('Задания'),self.show_jobs),(_ui('Выбрать сервер'),self.pick_server)]);m.exec(G.QCursor.pos());return
        self.set_inspector(not self._inspector_preferred)
    def pick_server(self):
        labels=list(self.profile_ids);v,ok=W.QInputDialog.getItem(self.window,_ui('Управляемый вычислитель'),_ui('Сервер'),labels,0,False)
        if ok:self.compute_label.set(v);self.select_compute()
    def select_compute(self,e=None):
        self._stale_status={};self.last_status={};self.last_poll=0;self.connection_label.setProperty('role','muted');self.connection_label.style().unpolish(self.connection_label);self.connection_label.style().polish(self.connection_label);self.modelinfo.set(_ui('Ожидает подключения'));self.metrics.set('VRAM — | RAM —');self.render_metrics({});Controller.select_compute(self,e)
        if not self.pid:self.conn.set(_ui('Нет подключения'))
        self.refresh_connection(self.conn.get())
        self.refresh()
    def store_changed(self,cid):
        if self._closed:return
        if cid is None or cid==self.cid:self._store_dirty=True
        self._list_dirty=True
        if not self._store_timer.isActive():self._store_timer.start(100)
    def flush_store(self):
        if self._closed:return
        if self._store_dirty:
            self._store_dirty=False;self.read_events()
        if self._list_dirty:
            self._list_dirty=False;self.refresh()
    def poll(self):
        if self._closed:return
        try:
            now=time.monotonic()
            if now-self.last_list_poll>2:
                self.last_list_poll=now
                revision=(self.store.db.total_changes,self.store.db.execute('PRAGMA data_version').fetchone()[0])
                if revision!=self._list_revision:
                    self._list_revision=revision;self.store_changed(None)
                self.reconnect_remote()
                self.reconnect_local()
            if self.backend and not self.polling and now-self.last_poll>8:
                self.polling=True;self.last_poll=now;b=self.backend
                profile=self.profiles[self.pid]
                def read_status():
                    try:return b.status()
                    except ApiError as e:
                        if e.status==401 and profile.get('mfa'):return None
                        raise
                def done(d):
                    self.polling=False
                    if self.backend is not b:return
                    if d is None:
                        self.forget_session(profile)
                    else:self.telemetry(d)
                def fail(e):
                    self.polling=False
                    if self.backend is b:
                        if self.last_status:
                            self._stale_status=dict(self.last_status,failed_at=time.time())
                            self.last_status={}
                        if getattr(self,'_stale_status',None):
                            self.render_metrics(self._stale_status)
                            self.modelinfo.set(_ui('Последний замер · нет связи'))
                        else:
                            self.render_metrics({})
                            self.modelinfo.set(_ui('Нет данных'))
                        self.conn.set(_ui('Нет связи · повтор через 8 с · ')+user_error(e));self.connection_label.setProperty('role','danger');self.connection_label.style().unpolish(self.connection_label);self.connection_label.style().polish(self.connection_label)
                self.async_call(read_status,done,fail)
        except Exception as e:self.show_error(e)
        self.schedule(1000,self.poll)
    def telemetry(self,d):
        self._stale_status={};Controller.telemetry(self,d);self.render_metrics(d)
        self.refresh_connection(self.conn.get())
        self.connection_label.setProperty('role','success' if d.get('llm',{}).get('ok') else 'muted');self.connection_label.style().unpolish(self.connection_label);self.connection_label.style().polish(self.connection_label)
    def render_metrics(self,d):
        if not hasattr(self,'metric_bars'):return
        q=d.get('queue',{})
        self.server_queue.setVisible(bool(q))
        if q:
            self.queue_summary.setText((_ui('Ресурс занят') if q.get('gpu_busy') else _ui('Ресурс свободен'))+
                                       (_ui(' · в очереди ') + f'{q.get('queued', 0)}' + _ui(' · в работе ') + f'{q.get('active', 0)}' + _ui('\nАктивные устройства: ') + f'{q.get('active_devices', 0)}'))
            lifecycle=d.get('lifecycle') or {}
            if lifecycle.get('storage_fault') or False in (lifecycle.get('workers') or {}).values():
                self.queue_summary.setText(_ui('Сбой очереди. Нужна проверка сервера.'))
            elif d.get('failed_at'):
                self.queue_summary.setText(_ui('Замер не получен. Показаны последние доступные данные.'))
            elif q.get('queued') and 'oldest_wait_seconds' in q:
                self.queue_summary.setText(self.queue_summary.text()+(_ui(' · ожидание до ') + f'{q['oldest_wait_seconds']}' + _ui(' с')))
            previous=getattr(self,'_queue_view',None)
            if previous and previous[0]==self.pid:
                for item in q.get('own',[]):
                    if previous[1].get(item['id'])=='queued' and item['state']=='running':
                        self.notify_desktop(_ui('Задание начало выполняться'))
            self._queue_view=(self.pid,{item['id']:item['state'] for item in q.get('own',[])})
            waiting=min((x for x in q.get('own',[]) if x.get('position')),key=lambda x:x['position'],default=None)
            self.queue_position.setVisible(bool(waiting))
            if waiting:
                pos=waiting['position']
                self.queue_position.setText((_ui('Задание принято · место ') + f'{pos}' + _ui('\nПеред вами: ') + f'{pos - 1}' + _ui(' · ожидание ') + f'{waiting['wait_seconds']}' + _ui(' с')))
        gpu=d.get('gpu') or [];previous=self.gpu_picker.currentIndex();names=[str(x.get('name') or x.get('model') or f'GPU {i}') for i,x in enumerate(gpu)];block=C.QSignalBlocker(self.gpu_picker)
        if [self.gpu_picker.itemText(i) for i in range(self.gpu_picker.count())]!=names:
            self.gpu_picker.clear();self.gpu_picker.addItems(names);self.gpu_picker.setCurrentIndex(min(max(0,previous),len(names)-1))
        del block;self.gpu_picker.setVisible(bool(names));idx=self.gpu_picker.currentIndex();g=gpu[idx] if 0<=idx<len(gpu) else {};r=d.get('ram') or {};cpu=d.get('cpu') or {};u=(d.get('generation') or {}).get('last') or {}
        def pct(a,b):
            try:return 100*float(a)/float(b)
            except (TypeError,ValueError,ZeroDivisionError):return None
        def gb(a,b):
            try:return (f'{float(a) / 1024:.1f}' + ' / ' + f'{float(b) / 1024:.1f}' + _ui(' ГБ'))
            except (TypeError,ValueError):return '—'
        cpu_count=cpu.get('logical',cpu.get('logical_cores',cpu.get('count')))
        gpu_extra=' · '.join(str(g[key])+suffix for key,suffix in [('temperature',' °C'),('power_w',_ui(' Вт'))] if g.get(key) is not None)
        for k,v,txt in [('cpu',cpu.get('percent'),str(cpu_count)+_ui(' лог. ядер') if cpu_count is not None else _ui('Загрузка')),('gpu',g.get('utilization'),gpu_extra or _ui('Загрузка')),('ram',pct(r.get('used_mib'),r.get('total_mib')),gb(r.get('used_mib'),r.get('total_mib'))),('vram',pct(g.get('used_mib'),g.get('total_mib')),gb(g.get('used_mib'),g.get('total_mib')))]:
            try:
                v=float(v);self.metric_bars[k].setValue(int(max(0,min(100,v))));self.metric_labels[k].setText(f'{v:.0f}%')
            except (ValueError,TypeError):self.metric_bars[k].setValue(0);self.metric_labels[k].setText('—')
            self.metric_details[k].setText(txt or '—')
        rate=u.get('tokens_per_second',u.get('effective_tokens_per_second'))
        try:self.speed.setText((f'{float(rate):.1f}' + _ui(' ток/с')))
        except (ValueError,TypeError):self.speed.setText('—')
        stamp=u.get('at',u.get('finished',u.get('timestamp')));parts=[str(u['model'])] if u.get('model') else []
        if isinstance(stamp,(int,float)) and stamp>0:parts.append(time.strftime('%d.%m %H:%M',time.localtime(stamp)))
        self.speed.setToolTip(' · '.join(parts) or _ui('Последний замер · токенов/с'))
        measured=context_readout({},u)['prompt_rate']
        self.prompt_speed.setText((f'{measured:.1f}' + _ui(' ток/с')) if measured is not None else '—')
        q=d.get('queue_counts') or {};running=q.get('running');queued=q.get('queued')
        self.jobs_value.setText(str(running) if running is not None else '—')
        self.jobs_value.setToolTip(_ui('В очереди: ')+str(queued if queued is not None else '—'))
        self.render_context(self.chats.get(self.cid),d)
    def render_context(self,chat,status=None):
        status=self.last_status if status is None else status
        receiver=(status.get('llm') or {})
        profile=self.profiles.get(self.pid or '',{})
        active_chat=chat if chat and chat.get('compute')==self.pid else {}
        usage=active_chat.get('last_usage',{})
        view=context_readout(active_chat,usage)
        used,limit,percent=view['used'],view['limit'],view['percent']
        mark='≈' if view['estimated'] and used is not None else ''
        if limit:
            left=f'{mark}{int(used):,}'.replace(',',' ') if used is not None else '—'
            self.context_usage.setText(f'{left} / {int(limit):,}'.replace(',',' ')+(f' · {percent}%' if percent is not None else ''))
        else:self.context_usage.setText(_ui('Нет замеров для выбранного чата'))
        self.context_meter.setVisible(percent is not None)
        self.context_meter.setValue(min(percent or 0,100))
        def display(n):return f'{int(n):,}'.replace(',',' ') if n is not None else '—'
        first=view['first']
        prompt_rate=view['prompt_rate']
        rates=((f'{view['generation_rate']:.1f}' + _ui(' ток/с')) if view['generation_rate'] is not None else '—')+' · '+((_ui('промпт ') + f'{prompt_rate:.1f}' + _ui(' ток/с')) if prompt_rate is not None else _ui('промпт —'))
        self.context_tokens.setText((_ui('Вход ') + f'{display(view['prompt'])}' + _ui(' · выход ') + f'{display(view['output'])}' + _ui('\nГенерация ') + f'{rates}' + _ui('\nСжатия ') + f'{display(view['compactions'])}' + _ui(' · первый видимый токен '))
                                    +((f'{first:.2f}' + _ui(' с')) if first is not None else '—'))
        resident=next((row for row in receiver.get('resident',[]) if row.get('name')==receiver.get('model')),{})
        runtime=receiver.get('runtime_context') or resident.get('context_length') or view['runtime_limit']
        configured=receiver.get('context_limit') or profile.get('context')
        allocated=receiver.get('kv_cache_bytes',view['kv'])
        cache=f'{allocated/2**20:,.0f} МиБ выделено'.replace(',',' ') if isinstance(allocated,(int,float)) and allocated>=0 else _ui('нет замера объёма')
        occupied=receiver.get('kv_used_bytes')
        if isinstance(occupied,(int,float)) and occupied>=0:
            cache+=(_ui(' · занято ') + f'{occupied / 2 ** 20:.0f}' + _ui(' МиБ'))
        caption=(_ui('Окно движка ')+display(runtime)) if runtime else (_ui('Лимит профиля ')+display(configured))
        reused=receiver.get('kv_reused_tokens_total')
        used_tokens,capacity=receiver.get('kv_used_tokens'),receiver.get('kv_capacity_tokens')
        if receiver.get('kv_state')=='unloaded':
            cache=_ui('модель выгружена · 0 МиБ')
        extra=''
        if type(used_tokens) is int and type(capacity) is int and capacity>0:
            extra=(_ui('\nЗанято сейчас: ') + f'{display(used_tokens)}' + ' / ' + f'{display(capacity)}' + _ui(' ток. · ') + f'{100 * used_tokens / capacity:.1f}' + '%')
        elif type(reused) is int:
            extra=_ui('\nИз кэша с запуска: ')+display(reused)+_ui(' ток.')
        self.context_cache.setToolTip(_ui('Занятость в токенах берётся из живых слотов движка. Это не объём в байтах.'))
        self.context_cache.setText(caption+'\nKV Cache: '+cache+extra)
    def set_filter(self,which):
        if which=='server':self.filter_server.set(not self.filter_server.get())
        elif which=='archive':self.archived.set(not self.archived.get())
        else:self.filter_server.set(False);self.archived.set(False);self.all_chats=True;self.search.set('')
        self.refresh()
    def refresh(self):
        self._filter_job=None
        narrowed=bool(self.search.get().strip() or self.archived.get() or self.filter_server.get())
        rows=self.ux.list(None if self.all_chats else self.sid,self.search.get(),self.archived.get(),self.pid if self.filter_server.get() else None) if self.sid or self.all_chats else []
        self.chats={c['id']:c for c in rows}
        display=[]
        independent_rows=[c for c in rows if c.get('independent')]
        known_spaces={c['space'] for c in rows if not c.get('independent')}
        spaces=[s for s in self.store.spaces() if (not s.get('hidden_navigation') or s['id'] in known_spaces) and (self.all_chats or s['id']==self.sid)
                and (s['id'] in known_spaces or not narrowed and not s.get('assistant_only'))]
        if independent_rows and (self.all_chats or any(c['space']==self.sid for c in independent_rows)):
            spaces.append({'id':'@independent','title':_ui('Независимые чаты'),'independent_group':True})
        for c in rows:
            ident=c['id'];meta=c['ui'];state=c.get('status');compute=self.profiles.get(c.get('compute'),{}).get('label','—')
            display.append({'id':ident,'space':'@independent' if c.get('independent') else c['space'],'title':c['title'],'updated':c['updated'],
                            'project':c.get('project') if not c.get('independent') and c.get('mode')!='assistant' and c.get('execution','client')=='client' else None,
                            'subtitle':compute+' · '+self.status_text(c),
                            'running':state in ACTIVE or self.runs.active(ident),'error':state in ('failed','blocked','disconnected'),
                            'pinned':bool(meta.get('pinned')),'unread':ident!=self.cid and c.get('latest_seq',0)>meta.get('seen',0)})
        projects={s['id']:[] if s.get('independent_group') else [p for p in self.store.projects(s['id']) if not narrowed or
                  any(row['space']==s['id'] and row['project']==p['root'] for row in display)] for s in spaces}
        self.listbox.update(display,spaces,self.cid,show_recent=self.all_chats and not narrowed,
                            expand_matches=bool(self.search.get().strip()),projects=projects)
        filters=[]
        if self.archived.get():filters.append(_ui('Архив'))
        if self.filter_server.get():filters.append(_ui('Только выбранный сервер'))
        if not self.all_chats and self.sid:filters.append(self.store.space(self.sid)['title'])
        if narrowed and not rows:filters.append(_ui('Ничего не найдено'))
        self.filter_caption.setText(' · '.join(filters));self.filter_caption.setVisible(bool(filters))
    def show_all_spaces(self):
        self.all_chats=True
        self.refresh()
    def show_current_space(self,space_id=None):
        if space_id:
            self.sid=space_id
            self.settings['space_id']=space_id
            self.save_settings()
        if self.sid:
            self.all_chats=False
            self.refresh()
    def compute_menu(self):
        menu=W.QMenu(self.compute_button)
        current=self.store.chat(self.cid) if self.cid else None
        for profile in self.profiles.values():
            action=menu.addAction(profile['label']+' · '+profile.get('domain',''))
            action.setCheckable(True);action.setChecked(bool(current and current.get('compute')==profile['id']) or not current and self.pid==profile['id'])
            def choose_compute(ident=profile['id']):
                try:self.set_chat_compute_model(ident)
                except Exception as error:self.status.set(user_error(error))
            action.triggered.connect(lambda _,fn=choose_compute:fn())
            models=menu.addMenu(_ui('Модели · ')+profile['label'])
            models.setProperty('computeId',profile['id'])
            models.aboutToShow.connect(lambda m=models,p=dict(profile):self.load_compute_models(m,p))
        if not self.profiles:
            action=menu.addAction(_ui('Добавить вычислитель…'));action.triggered.connect(self.connect_dialog)
        self.popup_menu(menu,self.compute_button.mapToGlobal(self.compute_button.rect().bottomLeft()))
    def load_compute_models(self,menu,profile,force=False):
        ident=profile['id'];chat=self.store.chat(self.cid) if self.cid else None
        if menu.property('loaded') and not force:return
        menu.clear();menu.setProperty('loaded',False)
        default=menu.addAction(_ui('Модель сервера по умолчанию'))
        default.setCheckable(True);default.setChecked(not chat or chat.get('compute')!=ident or not chat.get('model'))
        default.triggered.connect(lambda: self.set_chat_compute_model(ident,''))
        menu.addSeparator();waiting=menu.addAction(_ui('Получение списка моделей…'));waiting.setEnabled(False)
        try:backend=self.backend_for(profile)
        except Exception as error:
            menu.clear();menu.addAction(_ui('Вход требуется: ')+profile['label']).setEnabled(False)
            login=menu.addAction(_ui('Войти…'));login.triggered.connect(lambda: self.login_profile(profile))
            menu.addAction(_ui('Модель сервера по умолчанию')).triggered.connect(lambda: self.set_chat_compute_model(ident,''))
            return
        def loaded(data):
            if not isValid(menu):return
            menu.clear();menu.setProperty('loaded',True)
            default=menu.addAction(_ui('Модель сервера по умолчанию'));default.setCheckable(True)
            active=self.store.chat(self.cid) if self.cid else None
            default.setChecked(not active or active.get('compute')!=ident or not active.get('model') and not active.get('media_model'))
            default.triggered.connect(lambda:self.set_chat_compute_model(ident,''))
            names=[];seen=set();media={}
            source=(data.get('models',[]) if isinstance(data,dict) else [])+(data.get('media_pipelines',[]) if isinstance(data,dict) else [])
            for entry in source:
                if not isinstance(entry,dict):continue
                name=str(entry.get('id') or entry.get('name') or '').strip()
                if not name:continue
                if entry.get('backend')=='comfy' and entry.get('kind') in ('image','video'):media[name]=entry
                elif entry.get('backend')!='supervisor' and name not in seen:seen.add(name);names.append(name)
            configured=profile.get('model')
            if configured and configured not in seen:names.insert(0,str(configured));seen.add(str(configured))
            if names:
                text_menu=menu.addMenu(_ui('Текстовые модели'))
                for name in names:
                    item=text_menu.addAction(name);item.setCheckable(True)
                    item.setChecked(bool(active and active.get('compute')==ident and active.get('model')==name))
                    item.triggered.connect(lambda _,value=name:self.set_chat_compute_model(ident,value))
            selected=active.get('media_model') if active and active.get('compute')==ident else None
            for kind,title in (('image',_ui('Генерация изображений')),('video',_ui('Генерация видео'))):
                rows=[row for row in media.values() if row.get('kind')==kind]
                if not rows:continue
                submenu=menu.addMenu(title)
                for row in rows:
                    name=row['id'];item=submenu.addAction(name);item.setCheckable(True)
                    item.setChecked(bool(selected and selected.get('id')==name))
                    item.triggered.connect(lambda _,value=dict(row):self.set_chat_media_model(ident,value))
            if not names and not media:
                empty=menu.addAction(_ui('Список моделей пуст или не опубликован'));empty.setEnabled(False)
            refresh=menu.addAction(_ui('Обновить список'));refresh.triggered.connect(lambda:self.load_compute_models(menu,profile,True))
        def failed(error):
            if isValid(menu):
                menu.clear();menu.addAction(_ui('Каталог моделей недоступен')).setEnabled(False)
                detail=menu.addAction(str(error)[:160]);detail.setEnabled(False)
                retry=menu.addAction(_ui('Повторить'));retry.triggered.connect(lambda:self.load_compute_models(menu,profile,True))
        self.async_call(lambda:backend.api.call('/desktop/v1/models?details=1') if isinstance(backend,Managed) else backend.status(),loaded,failed,guard=False)
    def supervisor_menu(self):
        if not self.cid:
            self.set_supervisor_enabled(not bool(self.settings.get('supervisor_enabled',True)));return
        chat=self.store.chat(self.cid);menu=W.QMenu(self.supervisor_button)
        enabled=bool(chat.get('supervisor_enabled',self.store.global_supervisor_enabled()))
        toggle=menu.addAction(_ui('Супервизор включён') if enabled else _ui('Супервизор выключен'))
        toggle.setCheckable(True);toggle.setChecked(enabled)
        toggle.triggered.connect(lambda checked:self.set_supervisor_enabled(checked))
        permissions=menu.addMenu(_ui('Режим полномочий'))
        labels={'readonly':_ui('Только чтение'),'workspace':_ui('Доступ в рамках проекта'),'full':_ui('Полный доступ')}
        for ident,title in labels.items():
            item=permissions.addAction(title);item.setCheckable(True);item.setChecked(chat.get('permissions')==ident)
            item.triggered.connect(lambda _,mode=ident:self.set_chat_permissions(mode))
        verification=menu.addMenu(_ui('Режим проверки ответа'))
        from .turn_core import VERIFICATION_MODES
        names={'fast':'Fast','balanced':'Balanced','verified':'Verified','deep':'Deep Verification'}
        for mode in VERIFICATION_MODES:
            item=verification.addAction(names.get(mode,mode));item.setCheckable(True);item.setChecked(chat.get('supervisor_verification','balanced')==mode)
            item.triggered.connect(lambda _,value=mode:self.set_chat_supervisor_verification(value))
        self.popup_menu(menu,self.supervisor_button.mapToGlobal(self.supervisor_button.rect().bottomLeft()))
    def select_chat(self,e=None):
        sel=self.listbox.selection()
        if not sel or sel[0]==self.cid:return
        if self.cid and self.ux.get(self.cid).get('checklist_armed') is not None:
            self.queue_mode.set(False)
        self._preview_request=None
        self.cache_composer();self.cid=sel[0];c=self.store.chat(self.cid);self.sid=c['space'];self.settings['space_id']=self.sid;self.save_settings();meta=self.ux.get(self.cid);text,files=self.composer_cache.get(self.cid,(meta.get('draft',''),meta.get('files',[])));self.input.setPlainText(text);self.files=files[:];self.update_files();self.info.set(meta.get('title',c['title']));self.set_chat_layout(c['mode']);self.latest_history();self.draft.set(self.drafts.get(self.cid,''));self.input.setFocus()
        if c.get('compute') in self.profiles:
            self.pid=c['compute'];self.compute_label.set(next((name for name,ident in self.profile_ids.items() if ident==self.pid),self.profiles[self.pid]['label']))
            try:self.backend=self.backend_for(self.profiles[self.pid]);self.conn.set(self.profiles[self.pid]['label']+_ui(' · выбран для чата'))
            except Exception as error:self.backend=None;self.conn.set(user_error(error))
            self.last_poll=0;self._stale_status={};self.last_status={}
        self.sync_remote_chat_settings(c)
        self.update_controls_once()
    def set_chat_layout(self,mode):
        for w in (self.logs_tab,self.arts_tab,self.changes_tab,self.tasks_tab,self.terminal_tab):
            idx=self.tabs.indexOf(w)
            if mode=='assistant' and idx>=0:self.tabs.setTabVisible(idx,False)
            elif idx>=0:self.tabs.setTabVisible(idx,True)
        self.tabs.setCurrentWidget(self.chat_tab);self.tabs.tabBar().setVisible(mode!='assistant');self.voice_button.setVisible(mode=='assistant')
    def chat_menu(self,pos):
        idx=self.listbox.widget.indexAt(pos)
        row=idx.data(Qt.ItemDataRole.UserRole) or {}
        if row.get('kind')=='group' and not row.get('recent'):
            sid=row['group_id']
            if sid=='@independent':
                self.popup_menu(self.menu(self.listbox.widget,[(_ui('Независимый чат'),lambda:self.new_chat(independent=True))]),self.listbox.widget.mapToGlobal(pos))
                return
            if row.get('project_group'):
                sid=row['space'];root=row['root']
                def create_for_project():
                    self.quick_chat_in_context(sid,root)
                def configure_for_project():
                    self.sid=sid
                    self.new_chat(project_path=root)
                def edit_project():
                    project=next((x for x in self.store.projects(sid) if x['root']==root),None)
                    self.project_dialog(sid,project)
                self.popup_menu(self.menu(self.listbox.widget,[(_ui('Быстрый чат в проекте'),create_for_project),
                          (_ui('Настроить новый чат в проекте…'),configure_for_project),
                          (_ui('Память и индекс проекта'),edit_project)]),self.listbox.widget.mapToGlobal(pos))
                return
            entries=self.space_menu_entries(sid,row)
            self.popup_menu(self.menu(self.listbox.widget,entries),self.listbox.widget.mapToGlobal(pos))
            return
        if row.get('kind')!='chat':return
        self.listbox.widget.setCurrentIndex(idx)
        self.popup_menu(self.menu(self.listbox.widget,[(_ui('Переименовать'),lambda:self.chat_action('rename')),(_ui('Закрепить / открепить'),lambda:self.chat_action('pin')),(_ui('Архив / вернуть'),lambda:self.chat_action('archive')),(_ui('Экспорт Markdown'),lambda:self.chat_action('export')),(_ui('Удалить локальную историю'),lambda:self.chat_action('delete')),(_ui('Сменить вычислитель'),self.rebind_chat),(_ui('О программе'),self.about)]),self.listbox.widget.mapToGlobal(pos))
    def space_menu_entries(self,sid,row=None):
        row=row or {}
        entries=[(_ui('Показать только это пространство'),lambda:self.show_current_space(sid))]
        if not row.get('assistant'):
            entries.extend([(_ui('Быстрый чат в пространстве'),lambda:self.quick_chat_in_context(sid)),
                            (_ui('Новый проект'),lambda:self.project_dialog(sid)),
                            (_ui('Параметры пространства'),lambda:self.space_dialog(True,space_id=sid))])
            preset=PRESETS.get(sid)
            if preset and preset[-1] in ('quality','fast'):
                entries.insert(1,(_ui('Создать по шаблону «')+preset[0]+'»',
                                  lambda:self.quick_chat_in_context(sid,mode=preset[-1])))
            if sid in ('rkt-infra','external environment-infra'):
                entries.append((_ui('Основное пространство удалить нельзя'),None))
            else:
                entries.append((None,None));entries.append((_ui('Удалить пространство'),lambda:self.delete_space(sid)))
        return entries
    def reset_view(self):
        self.scroll.invalidate_tail()
        self._dimensions={}
        self._reply_row=None
        self._turn_started=None
        self.send_message.hide()
        self._phase=None;self._progress_row=None;self._phase_clock=None
        self._media_turn=False
        self.scroll.records.clear();self.scroll.delegate.cache.clear();self._tool_cards={};self._live=None;self.cursor=0;self._first_seq=0;self._history_end=None;self.artifacts={};self.rendered_events={};self.replace_table(self.arttree,[]);self.refresh_art_actions();self.replace_table(self.eventtree,[]);self.log.clear();self.remote_text='';self.draft.set('');self._last_rendered='';self.stream_job=None;self.prompted=set();self._local_links={};self.show_welcome()
    def show_welcome(self):
        if not self.welcome_layout.count():
            outer=self.welcome_layout;outer.addStretch(1)
            panel=ReadingColumn();panel.setMaximumWidth(500)
            l=W.QVBoxLayout(panel);l.setContentsMargins(0,0,0,0);l.setSpacing(13)
            title=label(_ui('Что хотите сделать?'),'welcomeTitle',True)
            title.setAlignment(Qt.AlignmentFlag.AlignCenter);l.addWidget(title)
            choices=W.QHBoxLayout();choices.setSpacing(10);l.addLayout(choices)
            cards=[(_ui('Новый чат'),PRESETS[DEFAULT][0]+_ui(' · разработка'),lambda:self.quick_chat(DEFAULT),'compose')] if DEFAULT in PRESETS else [(_ui('Создать пространство'),_ui('Локальный проект'),lambda:self.space_dialog(False),'compose')]
            if MEDIA_PRESET:
                cards.append((PRESETS[MEDIA_PRESET][0],_ui('Изображения, видео и голос'),lambda:self.quick_chat(MEDIA_PRESET),'image'))
            for name,description,fn,icon in cards:
                tile,content=box('card',10,5)
                action=self.newbtn(name,fn,'nav',icon);content.addWidget(action)
                subtitle=label(description,'muted',True)
                subtitle.setContentsMargins(10,0,6,3);content.addWidget(subtitle)
                choices.addWidget(tile,1)
            outer.addWidget(panel,0,Qt.AlignmentFlag.AlignHCenter);outer.addStretch(1)
        self.feed_stack.setCurrentWidget(self.welcome_page)
    def remove_welcome(self):self.feed_stack.setCurrentWidget(self.scroll)
    def at_bottom(self):
        bar=self.scroll.verticalScrollBar();animation=self.scroll.wheel_animation
        position=animation.endValue() if animation.state()==C.QAbstractAnimation.State.Running else bar.value()
        return bar.maximum()-position<40
    def to_bottom(self):
        if not self._closed and self._history_end is None:
            self.scroll.wheel_animation.stop()
            self.scroll.set_tail_pinned(True)
            self.scroll.sync_tail()
    def message(self,text,who,at=0,seq=None):
        self.remove_welcome();return self.scroll.records.append(kind=who,title=_ui('Вы') if who=='user' else 'RKT AI',text=str(text),at=at,seq=seq)
    def card(self,seq,title,detail,tag='card',status=None,tool=None):
        self.remove_welcome()
        r=self.scroll.records.append(kind='action',title=str(title),text=str(detail),seq=seq,tool=tool,status=status or (_ui('Готово') if tag=='ok' else _ui('Ошибка') if tag=='error' else _ui('Выполняется')))
        return CardHandle(self.scroll.records,r)
    def attachment_links(self,seq,event):
        names=event.get('attachments',[]);folder=self.store.path.parent/'attachments'/self.cid
        for name in names:
            name=Path(str(name)).name;matches=[p for p in folder.glob('*') if p.is_file() and (p.name==name or p.name.endswith('-'+name))] if folder.is_dir() else []
            if len(matches)==1:self.file_card(name,lambda p=matches[0]:self.preview_local(p),matches[0],attachment=True)
    def file_card(self,name,fn,path=None,save=None,*,attachment=False):
        from .live_feed import AttachmentPreview
        self.remove_welcome()
        if attachment and path and save is None:
            save=lambda:qt_preview.save_copy(self.window,Path(path))
        preview=bool(path and Path(path).is_absolute() and not str(path).startswith(("\\\\","//")) and Path(path).suffix.lower() in ('.png','.jpg','.jpeg','.webp','.bmp'))
        row=self.scroll.records.append(kind='file',title=str(name),text=str(name),open=fn,path=path,save=save,preview=preview)
        if preview:self.scroll.previews.start(AttachmentPreview(Path(path),row['id'],self.scroll.preview_ready,2 if self.window.devicePixelRatioF()>1 else 1))
    def latest_history(self):
        if not self.cid:return
        self.reset_view();page=self.store.event_page(self.cid)
        if page:self.cursor=page[0][0]-1
        self.read_events();self.draft.set(self.drafts.get(self.cid,self.remote_text[-16000:]));self.to_bottom()
    def older_history(self):
        if not self.cid or not self._first_seq:return
        page=self.store.event_page(self.cid,self._first_seq)
        if not page:return self.status.set(_ui('Начало истории'))
        self.scroll.set_tail_pinned(False)
        self.reset_view();self.cursor=page[0][0]-1;self._history_end=page[-1][0];self.read_events();self.scroll.verticalScrollBar().setValue(0);self.status.set(_ui('Предыдущая страница. «Последние» возвращает к текущей работе.'))
    def update_progress(self,chat,active):
        state=chat.get('status') if chat else None
        show=self._history_end is None and (active or state in ('queued','running','submitting','stop_requested'))
        self.task_card.setVisible(bool(show and chat and chat.get('mode')!='assistant'))
        if not show:
            self._phase_clock=None
            if self._progress_row:
                self.scroll.records.remove(self._progress_row);self._progress_row=None
            return
        phase,started=self._phase or (_ui('Готовлю запрос'),None)
        if self.cid in self._stopping or state=='stop_requested':
            phase,started=_ui('Останавливаю задание'),None
        elif self.approval_counts.get(self.cid):
            phase,started=_ui('Ожидает подтверждения'),None
        elif state in ('queued','submitting'):
            phase,started=(_ui('Задание в очереди') if state=='queued' else _ui('Отправляю запрос')),None
        elif self._live:
            phase=_ui('Генерирую ответ')
        # Without an event timestamp report only time observed in this phase.
        now=time.monotonic()
        key=(self.cid,phase)
        if not self._phase_clock or self._phase_clock[0]!=key:
            self._phase_clock=(key,now)
        observed=not (isinstance(started,(int,float)) and 0<started<=time.time())
        elapsed=int(now-self._phase_clock[1] if observed else time.time()-started)
        detail=('≥ ' if observed else '')+f'{elapsed//60}:{elapsed%60:02d}'
        if chat.get('mode')!='assistant':
            self.task_title.setText(chat['title'])
            steps=(chat.get('task_progress') or chat.get('task_state') or {}).get('steps')
            self.task_phase.setText(phase+(' · '+detail if detail else '')+(_ui(' · шаг ')+str(steps+1) if steps is not None else ''))
            self.render_task_panel(chat)
        if self._progress_row:
            self.scroll.records.change(self._progress_row,title=phase,text=detail)
        else:
            self.remove_welcome()
            self._progress_row=self.scroll.records.append(kind='progress',title=phase,text=detail)
    def read_events(self):
        if not self.cid:return
        c=self.store.chat_summary(self.cid)
        prior=self.cursor
        rows=[] if self._history_end is not None and self.cursor>=self._history_end else self.store.events_batch(self.cid,self.cursor,32);deadline=time.monotonic()+.045
        for seq,e in rows:
            if self._history_end is not None and seq>self._history_end:break
            if self.cursor!=prior and time.monotonic()>deadline:break
            if not self._first_seq:self._first_seq=seq
            self.cursor=seq;kind=e['kind'];text=e.get('text','');self.rendered_events[str(seq)]=e
            # Keep machine events in the Actions tab. Only results, failures and
            # decisions requiring attention belong in a media conversation.
            if kind=='user':self._media_turn=False
            if kind in ('tool_start','tool_result') and e.get('name') in ('generate_image','edit_image','generate_video'):
                self._media_turn=True
            media=bool(c.get('media_model') or self._media_turn)
            if media and kind=='tool_start':
                self._phase=(tool_label(e.get('name','')),e.get('at'))
                self.insert_event(seq,e)
                continue
            if media and ((kind=='tool_result' and e.get('ok')) or
                          (kind=='supervisor' and e.get('action')=='pass') or
                          (kind=='permission_decision' and e.get('allowed'))):
                if kind=='tool_result':self._phase=(_ui('Обрабатываю результат'),e.get('at'))
                self.insert_event(seq,e)
                continue
            if kind=='user':
                self._turn_started=e.get('at')
                self._reply_row=None
            if kind=='answer':self.remote_text=''
            if kind=='inference_reset':
                self.remote_text=''
                self.draft.set('')
            if kind!='text' and self.remote_text and kind in ('user','tool_start','terminal'):
                self.draft.set('');self.message(self.remote_text,'assistant',e.get('at',0));self.remote_text=''
            if kind=='user':
                self._phase=(_ui('Готовлю запрос'),e.get('at'))
                self.message(text,'user',e.get('at',0),seq);self.attachment_links(seq,e)
            elif kind=='answer':self.draft.set('');self._reply_row=self.message(text,'assistant',e.get('at',0),seq)
            elif kind=='text':self.remote_text=(self.remote_text+text)[-64000:];self.draft.set(self.remote_text[-16000:])
            elif kind=='tool_start':
                name=e.get('name','')
                self._phase=(_ui('Выполняется локальный PowerShell') if name=='run_powershell' else tool_label(name),e.get('at'))
                self.draft.set('')
                self._tool_cards.setdefault(name,[]).append(self.card(seq,tool_label(name),e.get('detail',''),tool=name))
            elif kind=='tool_result':
                name=e.get('name','')
                self._phase=(_ui('Обрабатываю результат'),e.get('at'))
                pending=self._tool_cards.get(name,[])
                if pending:
                    handle=pending.pop(0);handle.complete(text,bool(e.get('ok')))
                    if e.get('ok'):self.scroll.records.group_read(handle.row)
                else:self.card(seq,tool_label(name),'',tool=name).complete(text,bool(e.get('ok')))
            elif kind=='supervisor':
                labels={'correct':_ui('изменил подход'),'verify':_ui('запросил проверку'),'defer':_ui('отметил блокер'),
                        'replace_answer':_ui('исправил ответ'),'ask_user':_ui('запросил уточнение'),
                        'restore':_ui('восстановил контекст'),'alternative':_ui('предложил альтернативу'),
                        'reorder':_ui('изменил порядок действий'),'split':_ui('предложил разбить задачу'),
                        'retry':_ui('предложил исправленный повтор')}
                title=_ui('Supervisor подготовил сводку') if e.get('brief_updated') and e.get('action')=='pass' else 'Supervisor '+labels.get(e.get('action'),_ui('проверил результат'))
                handle=self.card(seq,title,supervisor_details(e),tag='ok')
                key=(e.get('task'),e.get('action'),title)
                self.scroll.records.change(handle.row,supervisor_key=key)
                self.scroll.records.group_supervisor(handle.row,key)
            elif kind=='supervisor_effect':
                title,detail=supervisor_effect_details(e.get('effect') or {})
                self.card(seq,title,detail,tag='ok')
            elif kind=='permission_decision':
                sources={'operator':_ui('оператор'),'supervisor':'Supervisor','policy':_ui('политика'),
                         'prior_permission':_ui('ранее предоставленное разрешение')}
                verdict=_ui('разрешено') if e.get('allowed') else _ui('не разрешено')
                detail='\n'.join(filter(None,(e.get('tool'),e.get('resource'),e.get('rule'),e.get('reason'))))
                self.card(seq,'Permission Engine: '+verdict+' · '+sources.get(e.get('source'),'—'),detail,
                          tag='ok' if e.get('allowed') else 'warn')
            elif kind=='activity':
                phases={'Waiting for GPU':_ui('Ожидаю вычислитель'),'LLM inference started':_ui('Запрос у модели · жду вывод'),
                        'Подготовка модели':_ui('Подготовка модели'),'Продолжение с сохранённого состояния':_ui('Возобновляю задачу'),
                        'Ищу в интернете':_ui('Ищу в интернете'),'Читаю публичную страницу':_ui('Читаю публичную страницу')}
                phase=phases.get(text)
                if phase:self._phase=(phase,e.get('at'))
                elif text.startswith('Step '):self._phase=(_ui('Готовлю следующий шаг'),e.get('at'))
                elif not media and text.startswith(('Применены дополнительные','Previous inference superseded','Context compacted','Inference transport interrupted')):
                    self.card(seq,_ui('Состояние задачи'),text)
            elif kind=='terminal':
                self._phase=None
                self.draft.set('')
                terminal=e.get('status')
                success=terminal in ('done','responded')
                if success and getattr(self,'_reply_row',None) is not None:
                    caption=_ui('Готово')
                    start=getattr(self,'_turn_started',None)
                    end=e.get('at')
                    if isinstance(start,(int,float)) and isinstance(end,(int,float)) and 0<end-start<86400:
                        minutes,seconds=divmod(max(1,round(end-start)),60)
                        caption+=_ui(' за ')+((f'{minutes}' + _ui(' мин ')) if minutes else '')+(f'{seconds}' + _ui(' с'))
                    self.scroll.records.change(self._reply_row,completion=caption)
                    self._reply_row=None
                if (not media and c['mode']!='assistant') or not success or text:
                    self.card(seq,STATES.get(terminal,terminal or _ui('Задача')),text,'ok' if success else 'card',status=STATES.get(terminal,terminal or _ui('Завершено')))
            elif kind=='artifact':
                ident=str(seq);self.artifacts[ident]=e;self.append_table(self.arttree,ident,(e['name'],(f'{e.get('size', 0) / 1024:.1f}' + _ui(' КиБ'))))
                self.file_card(e['name'],lambda i=ident:self.open_chat_artifact(i),e.get('path'),lambda i=ident:self.save_chat_artifact(i))
            if kind not in ('user','answer','text','draft'):self.insert_event(seq,e)
        ctx=c.get('context_status',{})
        obs=ctx.get('actual_prompt_tokens');est=ctx.get('estimated_prompt_tokens')
        profile=self.profiles.get(c.get('compute'),{}).get('label','—')
        mode=_ui('Обычный чат') if c['mode']=='assistant' else _ui('Инженерный чат') if c['mode']=='professional' else MODES.get(c['mode'],c['mode'])
        location=ENUM_LABELS.get(c.get('execution','client'),_ui('Клиент'))
        self.chat_meta.set(' · '.join((mode,profile,location)))
        self.render_context(c)
        context_used=obs if obs is not None else '≈'+str(est) if est is not None else '—'
        project=_ui('Без доступа к проекту') if c['mode']=='assistant' else c.get('server_project') or c.get('project','')
        self.state.set((f'{project}' + ' · ' + f'{self.status_text(c)}' + _ui(' · Контекст ') + f'{context_used}' + ' / ' + f'{ctx.get('limit') or c['context']}'))
        queued=len(self.ux.queued(self.cid))
        self.queue_notice.set((_ui('В очереди: ') + f'{queued}') if queued else '')
        if self.tabs.currentWidget()==self.tasks_tab:self.render_task_panel(c)
        if self.cursor!=prior:
            target=self._history_end
            if target is None:
                self.ux.update(self.cid,seen=self.cursor)
                target=self.ux.latest_seq(self.cid)
            if self.cursor<target:
                # The single timer always reads the current view, never a captured chat.
                self._store_dirty=True
                self._store_timer.start(16)
    def stream_changed(self):
        if not getattr(self,'_stream_after',None):self._stream_after=self.schedule(110,self.render_stream)
    def render_stream(self):
        self._stream_after=None;value=self.draft.get()[-16000:] if self._history_end is None else ''
        if not value:
            if self._live:self.scroll.records.remove(self._live);self._live=None
            self._last_rendered='';return
        if value==self._last_rendered:return
        self._last_rendered=value
        if self._live:self.scroll.records.change(self._live,text=value)
        else:self.remove_welcome();self._live=self.scroll.records.append(kind='stream',title=_ui('Выполняется'),text=value)
    def toggle_checklist(self,armed):
        if self.cid and any(row.get('checklist') for row in self.ux.queued(self.cid)):
            self.ux.update(self.cid,checklist_armed=armed)

    def update_controls_once(self):
        c=self.store.chat_summary(self.cid) if self.cid else None;active=bool(self.cid and self.runs.active(self.cid));send,stop,resume,_model=controls(c,active,self.cid in self._sending,self.cid in self._stopping)
        for widget,enabled in ((self.send_button,send),(self.stop_button,stop),(self.resume_button,resume)):widget.setEnabled(enabled)
        self.compose_wrap.setVisible(bool(c))
        self.update_progress(c,active)
        self.files_button.setVisible(bool(self.files))
        self.history_row_widget.setVisible(bool(c))
        queued=self.ux.queued(self.cid) if c else []
        checklist=[row for row in queued if row.get('checklist')]
        if checklist:
            armed=bool(self.ux.get(self.cid).get('checklist_armed'))
            self.queue_mode.set(armed)
            waiting=(queued[0]['state']=='attention' or bool(queued[0].get('notice'))
                     or c['status'] not in ('idle','done','responded') and not active)
            self.queue_notice.set((_ui('Чек-лист: ') + f'{len(checklist)}')+(_ui(' · на паузе') if waiting or not armed else ''))
        else:
            self.queue_notice.set((_ui('В очереди: ') + f'{len(queued)}') if queued else '')
        self.queue_check.setVisible(active or bool(checklist) or self.queue_mode.get())
        profile=self.profiles.get(c.get('compute') or self.pid,{}) if c else self.profiles.get(self.pid or self.settings.get('compute_id'),{})
        space=self.store.space(c['space']) if c else (self.store.space(self.sid) if self.sid else {})
        selected_media=c.get('media_model') if c else None
        model_name=(selected_media.get('id') if isinstance(selected_media,dict) else None) or (c.get('model') if c else None) or (self.last_status.get('llm') or {}).get('model') or profile.get('model') or _ui('Модель сервера')
        crumb=str(space.get('title') or '') if space else ''
        self.breadcrumb.setText(self.breadcrumb.fontMetrics().elidedText(crumb,Qt.TextElideMode.ElideRight,180)+'    /' if crumb else '')
        self.breadcrumb.setToolTip(crumb)
        compute_name=profile.get('label') or _ui('Вычислитель')
        if isinstance(selected_media,dict):
            kind_label=_ui('модель изображений') if selected_media.get('kind')=='image' else _ui('модель видео')
            media_name=selected_media.get('label') or selected_media.get('name') or selected_media.get('id') or _ui('выбрана')
            choice=str(media_name)
            compute_detail=f'{kind_label}: {media_name}'
        else:
            choice=compute_name+_ui(' · медиа не выбрано')
            compute_detail=_ui('Модель изображений/видео: не выбрана. Для генерации откройте «Модели · ')+compute_name+_ui('» и выберите image pipeline.')
        text_model=(c.get('model') if c else None) or profile.get('model') or _ui('модель сервера по умолчанию')
        tight=self.compose_column.width()<710
        self.supervisor_button.setMaximumWidth(54 if tight else 330)
        self.supervisor_button.setIconSize(C.QSize(20,20))
        self.compute_button.setMaximumWidth(144 if tight else 300)
        self.compute_button.setText(self.compute_button.fontMetrics().elidedText(str(choice),Qt.TextElideMode.ElideRight,82 if tight else 232)+' ▾')
        description=_ui('Вычислитель: ')+compute_name+_ui('\nТекстовая модель: ')+str(text_model)+'\n'+compute_detail
        self.compute_button.setToolTip(description)
        self.compute_button.setAccessibleName(description.replace('\n','. '))
        enabled=bool(c.get('supervisor_enabled',self.store.global_supervisor_enabled())) if c else bool(self.settings.get('supervisor_enabled',True))
        self.supervisor_button.setText(_ui('Супервизор ')+(_ui('включён') if enabled else _ui('выключен')) if not tight else '')
        self.supervisor_button.setAccessibleName(_ui('Супервизор ')+(_ui('включён') if enabled else _ui('выключен')))
        permission_names={'readonly':_ui('Только чтение'),'workspace':_ui('Доступ в рамках проекта'),'full':_ui('Полный доступ')}
        self.permission_caption.setText(permission_names.get(c.get('permissions'),_ui('Доступ в рамках проекта')) if c else '')
        self.permission_caption.setVisible(bool(c) and (active or bool(self.files) or bool(checklist)))
        self.aux_bar.setVisible(bool(c) and (active or bool(queued) or bool(self.files) or c.get('mode')=='assistant' or self.queue_mode.get()))
        self.supervisor_button.setToolTip(self.supervisor_button.accessibleName()+' · '+self.permission_caption.text())
        self.chat_meta.set(' · '.join(v for v in (space.get('title'),profile.get('label'),str(model_name),
                                                  (MODES.get(c.get('mode'),c.get('mode')) if c else None),
                                                  (ENUM_LABELS.get(c.get('execution','client'),_ui('Клиент')) if c else None)) if v))
        if c and rejected_chat_context(c) and not active:caption=_ui('Исправить контекст')
        elif active:caption=_ui('В очередь') if self.queue_mode.get() else _ui('Уточнить')
        elif profile.get('mfa') and not self.sessions.get(profile['id']):caption=_ui('Войти и отправить')
        elif c and c.get('status')=='disconnected':caption=_ui('Переподключиться')
        else:caption=_ui('Отправить')
        self.send_button.setText(caption);self.stop_button.setVisible(stop);self.more_message.setToolTip(_ui('Продолжить задачу, вложения и настройки') if resume else _ui('Вложения и настройки'));self.input.setEnabled(bool(c));self.attach_btn.setEnabled(bool(c));self.queue_check.setEnabled(bool(c));self.compute_button.setEnabled(bool(self.profiles));self.supervisor_button.setEnabled(bool(c) or bool(self.profiles));self.busy_bar.setVisible(bool(self._ui_busy and not active))
    def update_controls(self):
        if self._closed:return
        try:self.update_controls_once()
        except Exception as e:self.show_error(e)
        self.schedule(300,self.update_controls)
    def send_feedback(self,text):
        super().send_feedback(text)
        self.send_message.setText(text)
        self.send_message.setVisible(bool(text))
    def show_error(self,error,parent=None,modal=False):
        msg=clean(str(error),4000).strip()
        self.last_error=msg
        self.status.set(_ui('Ошибка · ')+user_error(error))
        self.inbox.add(_ui('Ошибка'),msg or error_summary(msg),self.cid)
        if modal and not self._closed:error_dialog(parent or self.window,_ui('RKT AI · Ошибка'),msg)

    def preview_local(self,p):
        try:return qt_preview.show(self.window,p)
        except Exception as e:self.show_error(e,modal=True)
    def approval_dialog(self,title,detail,callback,stop=None):
        # Non-modal per chat so concurrent jobs can keep progressing.
        self.inbox.add(_ui('Подтверждение'),title,None)
        dlg,l=make_dialog(self.window,_ui('Подтверждение операции'),(780,540));l.addWidget(label(title,'heading',True));l.addWidget(label(_ui('Проверьте команду и место исполнения.'),'muted'));v=W.QPlainTextEdit();v.setReadOnly(True);v.setPlainText(str(detail));l.addWidget(v,1);row=dlg.action_row();no=decorate_button(W.QPushButton(_ui('Отклонить')));yes=decorate_button(W.QPushButton(_ui('Разрешить один раз')));row.addWidget(no);row.addWidget(yes);deadline=time.monotonic()+300;answered=[False]
        def done(allowed):
            if answered[0]:return
            answered[0]=True
            callback(False if stop and stop.is_set() else None if time.monotonic()>=deadline else allowed)
            dlg.close()
        yes.clicked.connect(lambda:done(True));no.clicked.connect(lambda:done(False));dlg.rejected.connect(lambda:done(False));timer=C.QTimer(dlg);timer.timeout.connect(lambda:done(None) if time.monotonic()>=deadline or stop and stop.is_set() else None);timer.start(500);dlg.show()
    # Compatibility hooks for the optional previous Tk chrome patch; not used by Qt.
    def update_workspace_chrome(self,*_):pass
    def update_connection_chrome(self,*_):pass
    def update_metrics_chrome(self,*_):pass
    def show_current_tasks(self):
        w,l=make_dialog(self.window,_ui('Текущие задания'),(650,480))
        view=W.QListWidget();l.addWidget(view,1)
        for chat in self.store.chat_summaries():
            if self.runs.active(chat['id']) or chat['status'] in ('queued','running','paused','interrupted'):
                view.addItem(chat['title']+' · '+STATES.get(chat['status'],chat['status']))
        if not view.count():l.addWidget(label(_ui('Нет активных или приостановленных заданий'),'muted'))
        w.action_row().addWidget(self.newbtn(_ui('Очередь вычислителя'),self.show_jobs,'ghost'));w.show()

    def about(self):
        w,l=make_dialog(self.window,_ui('О программе'),(440,380))
        l.addWidget(label('RKT AI Workspace','heading'))
        l.addWidget(label(__version__+' · '+PRODUCT,'muted'))
        l.addWidget(label(_ui('Разработано Пономарев Павел'),'section'))
        site=W.QLabel('<a href="https://rktsocial.com/">https://rktsocial.com/</a>')
        site.setOpenExternalLinks(True);l.addWidget(site)
        l.addWidget(label(_ui('© 2026 RKT. Все права защищены.'),'muted'))
        l.addWidget(label(_ui('Канал обновлений: ')+CHANNEL,'metricDetail'))
        l.addWidget(label(_ui('Вычислитель: ')+self.profiles.get(self.pid,{}).get('label','—'),'metricDetail'))
        if CORPORATE:l.addWidget(label(_ui('Лицензия: не проверена в тестовой сборке'),'metricDetail'))
        w.action_row().addWidget(self.newbtn(_ui('Закрыть'),w.close,'ghost'));w.show()

    def shutdown(self):
        if self._closed:return True
        if self.active:
            if not self._closing:
                if not self.confirm(_ui('Закрыть'),_ui('Остановить локальные задания на безопасной границе и сохранить контрольные точки?')):return False
                self._closing=True
                self.cache_composer();self.runs.stop_all(maintenance=True)
                self.status.set(_ui('Сохраняю контрольные точки перед выходом…'))
                self.schedule(250,self.finish_close)
            return False
        self.cache_composer();self.runs.stop_all();self._closed=True;self.store.unsubscribe(self._store_listener);
        for timer in self.window.findChildren(C.QTimer):timer.stop()
        self.settings['qt_geometry']=bytes(self.window.saveGeometry().toBase64()).decode();self.settings['qt_splitter_sizes']=self.splitter.sizes();self.settings['qt_layout_revision']=4;self.settings['qt_inspector']=self._inspector_preferred;self.save_settings();return True
    def finish_close(self):
        if self.active:self.schedule(250,self.finish_close)
        else:self.window.exit_application()
    def close(self):self.window.exit_application()


def main():
    import sys
    app=W.QApplication.instance() or W.QApplication([]);app.setApplicationName('RKT AI Workspace');app.setOrganizationName('RKT');app.setQuitOnLastWindowClosed(True)
    app.setWindowIcon(G.QIcon(str(Path(__file__).with_name('rkt-ai.ico'))))
    from .local_api import LocalApiServer, endpoint_name
    name=endpoint_name()
    client=N.QLocalSocket()
    client.connectToServer(name)
    if client.waitForConnected(250):
        if '--tray' not in sys.argv:
            client.write(b'activate');client.flush();client.waitForBytesWritten(300)
        return 0
    # Qt translations, where installed, are applied to standard file dialogs and buttons.
    translator=C.QTranslator(app)
    try:
        if not english() and translator.load('qtbase_ru',C.QLibraryInfo.path(C.QLibraryInfo.LibraryPath.TranslationsPath)):app.installTranslator(translator)
    except Exception:pass
    from .settings import client_lock
    if not client_lock():return 1
    try:workspace=QtWorkspace(app)
    except Exception as e:
        W.QMessageBox.critical(None,_ui('RKT AI · Запуск'),clean(e,4000));return 1
    server=LocalApiServer(workspace,name)
    from .expert_bridge import start_bridge
    start_bridge(workspace)
    from .infra_catalog import start_worker
    start_worker()
    if '--tray' in sys.argv:workspace.window.hide_to_tray()
    rc=app.exec()
    server.close()
    try:workspace.instance.close()
    except Exception:pass
    return rc

if __name__=='__main__':raise SystemExit(main())
