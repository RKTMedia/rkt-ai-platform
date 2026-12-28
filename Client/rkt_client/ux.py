"""Single desktop presentation layer for the existing Store / Agent / API."""
from .api import user_error
import json, os, re, time, subprocess, shutil, tempfile, threading
from pathlib import Path
from . import settings
from .ux_store import UXStore, ACTIVE
from .checklist_queue import ChecklistDispatch
from .interaction import ENUM_LABELS
from .compute import Managed, check_scope
from .portable import clean
from .local import sensitive
from .api import download_path
from .media_preview import show as preview_file

MODES={'assistant':'Assistant','professional':'Professional','quality':'Media Quality','fast':'Media Fast'}
STATES={'idle':'Готов','running':'В работе','queued':'В очереди','submitting':'Отправка','disconnected':'Нет связи','stop_requested':'Остановка','paused':'Пауза','interrupted':'Прерван','done':'Готово','responded':'Ответ получен','failed':'Ошибка','cancelled':'Отменён','blocked':'Блокер','stopped':'Остановлен'}
PALETTES={'Dark':('#131820','#1c2430','#edf1f7','#a2afbf','#364353','#273343','#26374c','#86b7ff','#91d6ad','#f1a5a0','#f1c276'), 'Light':('#eff3f8','#ffffff','#192433','#5e6b7b','#d3dde8','#e5ebf3','#e6effc','#255fb8','#176f41','#a52e32','#8b5a11')}
ACCENTS={'Blue':('#86b7ff','#255fb8'),'Indigo':('#b1b5ff','#5148b5'),'Emerald':('#79d6ac','#176f49'),'Violet':('#d0a6ff','#7541ac'),'Amber':('#f5c379','#925600'),'Rose':('#f7a4bc','#a62850'),'Teal':('#76d9d9','#126f76')}
BASE='/desktop/v1/'

# Bounded plain text rendering. No HTML, URL execution, browser requests or evaluation.
def basic_markdown_parts(text):
    in_code=False; language=""
    for line in str(text).splitlines(keepends=True):
        if line.lstrip().startswith('```'):
            in_code=not in_code;language=line.strip()[3:].strip() if in_code else '';continue
        if in_code:
            try:
                from pygments import lex
                from pygments.lexers import get_lexer_by_name
                from pygments.token import Keyword, String, Comment, Number
                for token,value in lex(line,get_lexer_by_name(language,stripnl=False,ensurenl=False)):
                    yield value, 'syntax_keyword' if token in Keyword else 'syntax_string' if token in String else 'syntax_comment' if token in Comment else 'syntax_number' if token in Number else 'code'
            except Exception:yield line,'code'
            continue
        if re.match(r'^#{1,6}\s',line):yield re.sub(r'^#{1,6}\s+','',line),'heading';continue
        if line.lstrip().startswith('|'):
            if re.fullmatch(r'[\s|:\-]+',line):continue
            yield '  │  '.join(x.strip() for x in line.strip().strip('|').split('|'))+'\n','code';continue
        if re.match(r'^\s*[-*]\s+',line):line=re.sub(r'^\s*[-*]\s+','  •  ',line)
        for part in re.split(r'(\*\*[^*\n]+\*\*|`[^`\n]+`)',line):
            if part.startswith('**') and part.endswith('**') and len(part)>4:yield part[2:-2],'bold'
            elif part.startswith('`') and part.endswith('`') and len(part)>2:yield part[1:-1],'code'
            else:yield part,'body'

def markdown_parts(text):
    try:
        from .render import markdown_tokens
        last=None;buf=[]
        for value,tag in markdown_tokens(text):
            if last is not None and tag!=last:
                yield ''.join(buf),last;buf=[]
            buf.append(value);last=tag
        if buf:yield ''.join(buf),last
    except ImportError:
        yield from basic_markdown_parts(text)


def git_snapshot(root):
    root=Path(root).resolve(strict=True)
    def run(*argv):
        env={k:v for k,v in os.environ.items() if not re.search(r'TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY|CREDENTIAL',k,re.I)};env.update(GIT_OPTIONAL_LOCKS='0',GIT_TERMINAL_PROMPT='0')
        r=subprocess.run(['git','-c','core.quotepath=false','--no-pager',*argv],cwd=root,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=30,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if r.returncode:raise RuntimeError(clean(r.stderr.decode('utf-8','replace'),2000))
        return r.stdout.decode('utf-8','replace')
    branch=run('branch','--show-current').strip() or '(detached HEAD)'
    # Pathspec includes only project; explicit excludes prevent common secret paths.
    excludes=[':(exclude,glob)**/'+x for x in ('.secrets/**','.env*','*.pem','*.key','*.pfx','*.kdbx','credentials/**','secrets/**','id_rsa','id_ed25519')]
    status=run('status','--short','--','.');diff=run('diff','--no-ext-diff','--no-textconv','HEAD','--','.',*excludes)
    return branch,clean(status,10000),clean(diff,500000)

from .interaction import InteractionMixin

class UXMixin(InteractionMixin):
    def event_row(self,seq,e):
        payload=str(e.get('text') or e.get('detail') or e.get('evidence') or e.get('usage') or e.get('reason') or e.get('name') or '')
        if self.event_filter.get().casefold() not in (e['kind']+' '+e.get('name','')+' '+payload).casefold():return None
        return (str(seq),(time.strftime('%H:%M:%S',time.localtime(e.get('at',0))),e['kind'],(e.get('name','')+' '+payload.replace('\n',' '))[:220]))
    def insert_event(self,seq,e):
        row=self.event_row(seq,e)
        if row:self.append_table(self.eventtree,*row)
    def filter_events(self):
        if not hasattr(self,'eventtree'):return
        self.replace_table(self.eventtree,[r for seq,e in self.rendered_events.items() if e['kind'] not in ('user','answer','text','draft') and (r:=self.event_row(seq,e))])
    def event_selected(self,*_):
        ident=self.selected_row(self.eventtree)
        if ident is not None:self.log.setPlainText(json.dumps(self.rendered_events.get(ident,{}),ensure_ascii=False,indent=2)[:128000])
    def status_text(self,c):
        if self.approval_counts.get(c['id']):return 'Подтверждение'
        return STATES.get(c.get('status'),c.get('status','—'))
    def filter_changed(self):
        if self._filter_job:
            try:self.cancel_timer(self._filter_job)
            except RuntimeError:pass
        self._filter_job=self.schedule(250,self.refresh)
    def cache_composer(self):
        if self.cid:
            text=self.input.toPlainText();self.composer_cache[self.cid]=(text,self.files[:]);self.ux.draft(self.cid,text,self.files)
    def on_draft(self,_=None):
        if self.draft_job:self.cancel_timer(self.draft_job)
        self.draft_job=self.schedule(300,self.cache_composer)
    def chat_action(self,action):
        cid=self.cid
        if not cid:return self.status.set('Выберите чат')
        c=self.store.chat(cid);meta=self.ux.get(cid)
        try:
            if action=='rename':
                title=self.ask_text('Название','Название чата:',initial=meta.get('title',c['title']))
                if title and title.strip():self.ux.update(cid,title=title.strip()[:120]);self.info.set(title.strip()+' · '+MODES[c['mode']])
            elif action=='pin':self.ux.update(cid,pinned=not meta.get('pinned',False))
            elif action=='archive':
                if self.runs.active(cid) or c['status'] in ACTIVE:raise ValueError('Нельзя архивировать активный чат')
                self.ux.update(cid,archived=not meta.get('archived',False))
            elif action=='export':
                p=self.save_file('chat.md','Markdown (*.md)')
                if p:self.async_call(lambda:self.ux.export(cid,p),lambda _:self.status.set('История экспортирована'))
            elif action=='delete':
                if self.runs.active(cid):raise ValueError('Задание выполняется')
                if self.confirm('Удалить локальную историю','Локальный чат и копии вложений будут удалены. Серверный чат, проект и исходные файлы не удаляются.'):self.ux.delete(cid);self.cid=None;self.reset_view();self.input.clear();self.clear_files();self.info.set('Выберите чат');self.state.set('');self.chat_meta.set('')
            self.refresh()
        except Exception as e:self.status.set(user_error(e))
    def update_files(self):
        self.attach_label.set(('Вложения ('+str(len(self.files))+'): '+', '.join(Path(x).name for x in self.files)) if self.files else '')
        rail=getattr(self,'attachment_rail',None)
        layout=getattr(self,'attachment_layout',None)
        if rail is not None and layout is not None:
            from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
            while layout.count():
                item=layout.takeAt(0)
                if item.widget():item.widget().deleteLater()
            for index,value in enumerate(self.files):
                path=Path(value);card=W.QFrame();card.setProperty('role','attachmentCard')
                column=W.QVBoxLayout(card);column.setContentsMargins(6,5,6,5);column.setSpacing(3)
                preview=W.QLabel();preview.setFixedSize(72,58);preview.setAlignment(C.Qt.AlignmentFlag.AlignCenter)
                if path.suffix.lower() in ('.png','.jpg','.jpeg','.webp'):
                    pixmap=G.QPixmap(str(path))
                    if not pixmap.isNull():preview.setPixmap(pixmap.scaled(preview.size(),C.Qt.AspectRatioMode.KeepAspectRatio,C.Qt.TransformationMode.SmoothTransformation))
                    else:preview.setText('Изображение')
                else:
                    preview.setText('Видео' if path.suffix.lower() in ('.mp4','.mov','.webm','.mkv') else path.suffix.upper().lstrip('.') or 'Файл')
                column.addWidget(preview,0,C.Qt.AlignmentFlag.AlignHCenter)
                name=W.QLabel(path.name);name.setToolTip(str(path));name.setMaximumWidth(110);name.setTextInteractionFlags(C.Qt.TextInteractionFlag.NoTextInteraction)
                column.addWidget(name)
                controls=W.QHBoxLayout();controls.setSpacing(2)
                for text,tip,callback,enabled in (
                    ('↑','Переместить раньше',lambda _checked=False,i=index:self.move_file(i,-1),index>0),
                    ('↓','Переместить позже',lambda _checked=False,i=index:self.move_file(i,1),index+1<len(self.files)),
                    ('×','Удалить вложение',lambda _checked=False,i=index:self.remove_file(i),True)):
                    button=W.QToolButton();button.setText(text);button.setToolTip(tip);button.setEnabled(enabled);button.clicked.connect(callback);controls.addWidget(button)
                column.addLayout(controls);layout.addWidget(card)
            layout.addStretch(1);rail.setVisible(bool(self.files))
    def attach(self):
        files=self.pick_files()
        if files:self.add_files(files)
    def add_files(self,files):
        if not self.cid:return self.status.set('Сначала создайте чат')
        for v in files:
            try:
                from .store import validate_attachment
                chat=self.store.chat(self.cid);p=validate_attachment(v,chat['mode']=='assistant' and not chat.get('media_model'))
                if str(p) not in self.files:self.files.append(str(p))
            except Exception as e:self.status.set(user_error(e))
        self.update_files();self.cache_composer()
    def remove_file(self,index):
        if 0<=index<len(self.files):self.files.pop(index);self.update_files();self.cache_composer()
    def move_file(self,index,direction):
        target=index+direction
        if 0<=index<len(self.files) and 0<=target<len(self.files):self.files[index],self.files[target]=self.files[target],self.files[index];self.update_files();self.cache_composer()
    def clear_files(self):self.files=[];self.update_files()
    def copy_text(self,text):self.app.clipboard().setText(str(text));self.status.set('Скопировано')
    def preview_artifact(self):
        sel=self.selected_artifact()
        if not sel:return
        e=self.artifacts[sel];cid=self.cid
        self._preview_request=request=object()
        try:
            if e.get('path') and Path(e['path']).is_file():return preview_file(self.window,e['path'])
            c=self.store.chat(cid);api=self.backend_for(self.profiles[c['compute']]).api
            def work():
                folder=Path(tempfile.mkdtemp(prefix='rkt-preview-'));p=folder/Path(e['name']).name
                try:api.download(c['remote_id'],e['id'],p);return p
                except BaseException:shutil.rmtree(folder,ignore_errors=True);raise
            def done(p):
                if self.cid!=cid or self._preview_request is not request:
                    shutil.rmtree(p.parent,ignore_errors=True);return
                try:preview_file(self.window,p,cleanup=True)
                except Exception as ex:shutil.rmtree(p.parent,ignore_errors=True);self.status.set(str(ex))
            self.async_call(work,done)
        except Exception as ex:self.status.set(str(ex))
    def open_artifact_folder(self):
        sel=self.selected_artifact()
        if sel:self.reveal_file(self.artifacts[sel].get('path'))
    def copy_artifact_path(self):
        sel=self.selected_artifact()
        if sel:self.copy_file_path(self.artifacts[sel].get('path'))
    def reveal_file(self,path):
        if not path or not Path(path).is_file():return self.status.set('Сначала сохраните удалённый артефакт')
        from .qt_preview import reveal_parent
        if not reveal_parent(path):self.status.set('Не удалось открыть папку файла')
    def copy_file_path(self,path):
        if not path or not Path(path).is_file():return self.status.set('Сначала сохраните удалённый артефакт')
        self.copy_text(str(Path(path).resolve()))
    def open_data(self):
        if os.name=='nt':os.startfile(str(self.store.path.parent))
        else:self.status.set(str(self.store.path.parent))
    def finish_queued_turn(self,chat,item):
        ChecklistDispatch(self.store,self.ux).finish_queued_turn(chat,item)

    def dispatch_queued(self,cid,manual=False):
        if self._closing or self.runs.active(cid) or cid in self._sending or cid in self._stopping:
            return
        try:
            selected=ChecklistDispatch(self.store,self.ux).next_item(cid,manual)
        except (OSError,ValueError) as error:
            self.status.set(user_error(error))
            return
        if not selected:return
        item,resume_checkpoint=selected
        c=self.store.chat(cid)
        if item.get('checklist'):
            try:
                self.backend_for(self.profiles[c.get('compute') or self.pid])
            except (KeyError,ValueError,RuntimeError,PermissionError) as error:
                if manual:
                    self.status.set('Чек-лист ждёт подключения: '+str(error))
                return
        claimed=self.ux.claim(cid,item['id'],retry=resume_checkpoint)
        if not claimed:
            return
        try:
            if resume_checkpoint:
                self.launch(cid,None,[],resume=True,queue_item=claimed,queue_checkpoint=claimed['checkpoint'])
            else:
                self.launch(cid,claimed['text'],claimed['files'],queue_item=claimed)
        except Exception as error:
            self.ux.finish_queue(cid,claimed['id'],'attention' if resume_checkpoint else 'pending',str(error))
            if claimed.get('checklist'):
                self.ux.update(cid,checklist_armed=False)
            self.status.set(user_error(error))
            self._session_queue.discard(cid)
    def ux_tick(self):
        if self._closed:return
        try:
            for cid in self._session_queue | self.ux.armed_checklists():
                if not self.ux.queued(cid):self._session_queue.discard(cid)
                else:self.dispatch_queued(cid)
            for c in self.store.chat_summaries():
                cid=c['id'];old=self.notified.get(cid);now=c.get('status');self.notified[cid]=now
                if old in ACTIVE and now in ('done','responded','failed','paused','interrupted','blocked'):
                    notice=c['title']+' · '+STATES.get(now,now)
                    if hasattr(self,'inbox'):self.inbox.add('Задание',notice,cid)
                    window=getattr(self,'window',None)
                    if cid!=self.cid or window is not None and not window.isVisible():self.notify_desktop(notice,cid)
        except Exception as e:self.status.set(user_error(e))
        self.schedule(1500,self.ux_tick)
    def notify_desktop(self,text,cid=None):
        self.status.set(text)
        if self.settings.get('notify_sound',True):self.beep()
        # In-app status remains available on all platforms. Windows notification bridge optional.
        if os.name=='nt' and self.settings.get('notify_windows',True):
            try:
                import importlib.util
                if importlib.util.find_spec('winotify'):
                    from winotify import Notification
                    threading.Thread(target=lambda:Notification(app_id='RKT AI Workspace',title='RKT AI',msg=text).show(),daemon=True).start()
            except Exception:pass
