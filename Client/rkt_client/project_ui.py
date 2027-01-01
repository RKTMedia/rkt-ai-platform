"""Project memory, task evidence and Git changes for the workspace."""
from rkt_qt.language import text as _ui
from .api import user_error
from pathlib import Path
import re
import sqlite3
import time
from shiboken6 import isValid
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from . import infra, git_ui
from .dialog_ui import dialog, form_section
from .workspace_data import PROJECT_FIELDS,project_name,task_panel_plan
from .api import ApiError
from .compute import supervisor_status_target
from .headless import status_snapshot
from . import settings
from rkt_qt.models import table,selected


def checklist(root):
    p=infra.inside(root,'CHECKLIST.md')
    if not p.is_file() or p.stat().st_size>512*1024:
        return []
    return [(mark.casefold()=='x',title) for mark,title in
            re.findall(r'(?m)^\s*[-*+]\s+\[([ xX])\]\s+(.+)$',p.read_text(encoding='utf-8-sig',errors='replace'))]


def changed_files(hunks):
    groups={}
    for row in hunks:
        groups.setdefault(row['file'],[]).append(row)
    result={}
    for name,rows in groups.items():
        patches=[row['patch'] for row in rows if 'patch' in row]
        count=lambda prefix,header:sum(line.startswith(prefix) and not line.startswith(header)
                                      for patch in patches for line in patch.splitlines())
        notes=[row['note'] for row in rows if 'note' in row]
        result[name]=(count('+','+++') if patches else None,
                      count('-','---') if patches else None,'\n'.join([*notes,*patches]))
    return result


def journal_changes(events):
    hunks=[]
    for event in events:
        if event['kind']!='tool_result' or not event.get('ok'):continue
        line,_,patch=event.get('text','').partition('\n')
        if line.startswith('Written ') and patch:
            hunks.append({'file':line[8:],'patch':patch})
        elif line.startswith(('Moved ','Copied ')) and ' → ' in line:
            source,destination=line.split(' ',1)[1].split(' → ',1)
            if line.startswith('Moved '):hunks.append({'file':source,'note':(_ui('Перемещён → ') + f'{destination}')})
            hunks.append({'file':destination,'note':(f'{('Перемещён' if line.startswith('Moved ') else 'Скопирован')}' + _ui(' из ') + f'{source}')})
        elif line.startswith('Deleted '):
            name,_,_=line[8:].rpartition(' (')
            if name:hunks.append({'file':name,'note':_ui('Удалён')})
    return hunks


class ProjectPanels:
    def project_dialog(self,sid=None,entry=None):
        sid=sid or self.sid
        if not sid:return self.show_error(_ui('Выберите пространство'),modal=True)
        space=self.store.space(sid)
        if space.get('assistant_only'):return
        w,l=dialog(self.window,_ui('Проект · ')+space['title'],(780,680))
        form=form_section(l,_ui('Проект'))
        name=W.QLineEdit(entry['title'] if entry else '')
        root=W.QLineEdit(entry['root'] if entry else '')
        root.setReadOnly(bool(entry))
        row=W.QHBoxLayout();row.addWidget(root,1)
        choose=W.QPushButton(_ui('Выбрать'))
        def choose_folder():
            path=W.QFileDialog.getExistingDirectory(w,_ui('Локальный проект'),space['root'])
            if path:
                root.setText(path)
                if not name.text():name.setText(project_name(path))
        choose.clicked.connect(choose_folder)
        if not entry:row.addWidget(choose)
        form.addRow(_ui('Название'),name);form.addRow(_ui('Папка'),row)
        tabs=W.QTabWidget();l.addWidget(tabs,1)
        memory=W.QWidget();ml=W.QVBoxLayout(memory)
        selector=W.QComboBox()
        for key,title in PROJECT_FIELDS.items():selector.addItem(title,key)
        notes=W.QPlainTextEdit();ml.addWidget(selector);ml.addWidget(notes,1);tabs.addTab(memory,_ui('Постоянная память'))
        values=dict((entry or {}).get('memory',{}))
        selected_key=selector.currentData()
        notes.setPlainText(values.get(selected_key,''))
        def switch(_):
            nonlocal selected_key
            values[selected_key]=notes.toPlainText()
            selected_key=selector.currentData();notes.setPlainText(values.get(selected_key,''))
        selector.currentIndexChanged.connect(switch)
        indexed=W.QWidget();il=W.QVBoxLayout(indexed)
        query=W.QLineEdit();query.setPlaceholderText(_ui('Поиск по исходникам проекта'))
        hits=W.QPlainTextEdit();hits.setReadOnly(True);il.addWidget(query);il.addWidget(hits,1)
        tabs.addTab(indexed,_ui('Индекс исходников'))
        def search():
            try:project=infra.inside(space['root'],root.text() or '.')
            except (OSError,ValueError,PermissionError) as error:return status.setText(user_error(error))
            if not query.text().strip():return
            needle=query.text().strip()
            from .infra_catalog import Catalog, bounded_search
            catalog=Catalog(space)
            self.async_call(lambda:catalog.lookup(needle,project) or bounded_search(project,'.',needle),
                            lambda value:hits.setPlainText(value) if isValid(hits) else None)
        query.returnPressed.connect(search)
        find=W.QPushButton(_ui('Найти'));find.clicked.connect(search);il.addWidget(find)
        status=W.QLabel();status.setWordWrap(True);l.addWidget(status)
        save=W.QPushButton(_ui('Сохранить'))
        def commit():
            values[selected_key]=notes.toPlainText()
            try:self.store.save_project(sid,root.text(),name.text(),values)
            except (OSError,ValueError,PermissionError) as error:return status.setText(user_error(error))
            w.close();self.refresh()
        save.clicked.connect(commit);w.action_row().addWidget(save)
        if entry:
            remove=W.QPushButton(_ui('Удалить проект'))
            def delete_project():
                if W.QMessageBox.question(w,_ui('Удалить проект'),_ui('Удалить настройки проекта? Папка и файлы не будут удалены.'))!=W.QMessageBox.StandardButton.Yes:return
                try:self.store.delete_project(sid,entry['root'])
                except (KeyError,ValueError,OSError) as error:return status.setText(user_error(error))
                w.close();self.refresh()
            remove.clicked.connect(delete_project);w.action_row().addWidget(remove)
        w.show()

    def setup_project_panels(self,box):
        self.changes_tab,layout=box('',12,8)
        self.tabs.addTab(self.changes_tab,_ui('Изменения'))
        row=W.QHBoxLayout();layout.addLayout(row)
        self.change_status=W.QLabel('');self.change_status.setWordWrap(True);row.addWidget(self.change_status,1)
        row.addWidget(self.newbtn(_ui('Обновить'),self.reload_changes,'compact'))
        split=W.QSplitter();layout.addWidget(split,1)
        self.change_view=table([_ui('Файл'),'+','−'],numeric=(1, 2));split.addWidget(self.change_view)
        self.change_diff=W.QPlainTextEdit();self.change_diff.setReadOnly(True);self.change_diff.setFont(G.QFont('Consolas',10))
        split.addWidget(self.change_diff);split.setSizes([280,560])
        self.change_rows={}
        self.change_view.selectionModel().currentChanged.connect(self.change_selected)
        self.tasks_tab,tasks=box('',12,8);self.tabs.addTab(self.tasks_tab,_ui('Задачи'))
        self.task_status=W.QLabel('');tasks.addWidget(self.task_status)
        self.task_executor=W.QLabel('');tasks.addWidget(self.task_executor)
        self.task_supervisor=W.QLabel('');self.task_supervisor.setTextFormat(C.Qt.TextFormat.PlainText);tasks.addWidget(self.task_supervisor)
        self.task_permissions=W.QLabel('');self.task_permissions.setWordWrap(True);tasks.addWidget(self.task_permissions)
        self.task_permissions.setTextFormat(C.Qt.TextFormat.PlainText)
        self.task_list=W.QListWidget();tasks.addWidget(self.task_list,1)
        self.terminal_tab,terminal=box('',12,8);self.tabs.addTab(self.terminal_tab,_ui('Терминал'))
        header=W.QHBoxLayout();terminal.addLayout(header)
        header.addWidget(W.QLabel(_ui('Журнал команд · только просмотр')),1)
        header.addWidget(self.newbtn(_ui('Обновить'),self.reload_terminal,'compact'))
        self.terminal_output=W.QPlainTextEdit();self.terminal_output.setReadOnly(True)
        self.terminal_output.setFont(G.QFont('Consolas',10));terminal.addWidget(self.terminal_output,1)
        self.tabs.currentChanged.connect(self.refresh_project_panels)
        self._task_items=None

    def change_selected(self,*_):
        name=selected(self.change_view)
        self.change_diff.setPlainText(self.change_rows.get(name,(0,0,''))[2])

    def reload_changes(self):
        if not self.cid:return
        chat=self.store.chat_summary(self.cid);cid=self.cid
        self.change_status.setText(_ui('Читаю изменения…'))
        self.change_rows={};self.change_diff.clear();self.replace_table(self.change_view,[])
        def load():
            if chat.get('execution')=='server':
                if not chat.get('remote_id'):return {'message':_ui('Чат ещё не создан на сервере')}
                backend=self.backend_for(self.profiles[chat['compute']])
                return backend.api.call('/desktop/v1/chats/'+chat['remote_id']+'/git')
            result=self.local_changes(chat['project'])
            if 'branch' not in result:
                tools=('write_file','replace_text','move_path','copy_path','delete_path')
                hunks=journal_changes(self.store.tool_results(cid,tools,500))
                return {'branch':_ui('из журнала чата'),'hunks':hunks}
            return result
        def show(result):
            if self.cid!=cid:return
            self.change_rows=changed_files(result.get('hunks',[]))
            self.replace_table(self.change_view,[(name,(name,'+%s'%added if added is not None else '—',
                                                        '−%s'%removed if removed is not None else '—'))
                                                 for name,(added,removed,_) in self.change_rows.items()])
            self.change_status.setText(result.get('message') or (f'{len(self.change_rows)}' + _ui(' файлов · ') + f'{result.get('branch', 'Git')}'))
        self.async_call(load,show,lambda e:self.change_status.setText(user_error(e)) if self.cid==cid else None)

    @staticmethod
    def local_changes(root):
        try:
            results=[git_ui.snapshot(root,kind) for kind in ('index','worktree')]
        except (OSError,ValueError):
            return {'message':_ui('Git Diff недоступен для этой папки. Журнал файловых операций остаётся во вкладке «Действия».')}
        return {'branch':results[0]['branch'],'hunks':[row for data in results for row in data['hunks']]}

    def refresh_project_panels(self,*_):
        current=self.tabs.currentWidget()
        if current==self.changes_tab:self.reload_changes()
        if current==self.tasks_tab and self.cid:self.render_task_panel(self.store.chat_summary(self.cid),force=True)
        if current==self.terminal_tab:self.reload_terminal()

    def reload_terminal(self):
        if not self.cid:
            self.terminal_output.clear();return
        names=('run_powershell','run_process','run_command','shell','remote_exec','run_registered_script',
               'terminal_start','terminal_poll','terminal_output','terminal_send','terminal_cancel')
        events=self.store.tool_results(self.cid,names,100)
        lines=[]
        for event in events:
            stamp=time.strftime('%H:%M:%S',time.localtime(event['at']))
            heading=event['name'] if event['kind']=='tool_start' else (_ui('Готово') if event.get('ok') else _ui('Ошибка'))
            value=event.get('text') or event.get('detail') or ''
            lines.append(f'[{stamp}] {heading}\n{value}')
        self.terminal_output.setPlainText('\n\n'.join(lines) or _ui('В этом чате ещё не выполнялись команды.'))
        self.terminal_output.moveCursor(G.QTextCursor.MoveOperation.End)

    def render_task_panel(self,chat,force=False):
        if not chat or chat.get('mode')=='assistant':
            return
        now=time.monotonic()
        key=(self.cid,chat.get('project'),chat.get('execution'))
        if force or getattr(self,'_task_key',None)!=key or now-getattr(self,'_task_at',0)>=3:
            self._task_key=key;self._task_at=now
            current=self.store.chat(self.cid)
            self.render_supervisor_connection(current)
            if chat.get('execution','client')=='server':
                approval=current.get('remote_approval') or {}
                kinds=[approval['kind']] if approval.get('kind') else []
                executor=_ui('Исполнение на сервере')
            else:
                pending=current.get('task_state',{}).get('permission_continuations',{})
                identities={row['identity'] for row in pending.values()}
                try:
                    worker=status_snapshot(settings.ROOT,self.cid,identities)
                except (OSError,sqlite3.Error):
                    worker={}
                latest=worker.get('last_pass')
                if latest:
                    phase={'started':_ui('начат, завершение не зафиксировано'),'finished':_ui('завершён'),'error':_ui('ошибка диспетчера')}.get(latest[0],_ui('неизвестно'))
                    stamp=time.strftime('%d.%m %H:%M',time.localtime(latest[1]))
                    executor=(_ui('Headless · последний проход ') + f'{stamp}' + ': ' + f'{phase}')
                else:
                    executor=_ui('Headless · нет записи о последнем проходе')
                if worker.get('paused'):executor+=_ui(' · чат приостановлен')
                kinds=worker.get('approvals',[])
            self.task_executor.setText(executor)
            self.task_permissions.setText(_ui('Ожидают решения: ')+', '.join(kinds) if kinds else '')
            items=task_panel_plan(current)
            source=_ui('План выполнения') if items else 'CHECKLIST.md'
            if not items:
                try:items=checklist(chat['project']) if chat.get('execution','client')=='client' else []
                except (ValueError,OSError,PermissionError):items=[]
            if self._task_items!=items or getattr(self,'_task_source',None)!=source:
                self._task_source=source
                self._task_items=items;self.task_list.clear()
                for done,title in items:self.task_list.addItem(('✓  ' if done else '○  ')+title)
        items=self._task_items or []
        done=sum(item[0] for item in items)
        self.task_status.setText(f'{done} / {len(items)} · {self._task_source}' if items else _ui('Нет плана или измеримого чек-листа'))
        self.task_count.setText(f'{done} / {len(items)}' if items else _ui('Без чек-листа'))
        self.task_meter.setVisible(bool(items))
        if items:self.task_meter.setValue(round(done*100/len(items)))

    def render_supervisor_connection(self,chat):
        label=self.task_supervisor
        coordination=self.store.supervisor_settings(chat['space'],chat['project'],chat)
        ident=supervisor_status_target(chat,coordination)
        profile=self.profiles.get(ident)
        key=(chat['id'],ident,profile.get('address') if profile else None)
        enabled=chat.get('remote_supervisor_enabled',coordination['supervisor_enabled']) if chat.get('execution')=='server' else coordination['supervisor_enabled']
        if not enabled:
            self._supervisor_probe_key=None
            label.setText(_ui('Supervisor · выключен в настройках'))
            return
        expected=chat.get('compute')
        if not profile or profile.get('kind')!='managed' or ident!=expected:
            self._supervisor_probe_key=None
            label.setText(_ui('Supervisor · недоступен на выбранном вычислителе'))
            return
        now=time.monotonic()
        if getattr(self,'_supervisor_probe_key',None)==key and now-self._supervisor_probe_at<10:
            return
        self._supervisor_probe_key=key;self._supervisor_probe_at=now
        label.setText('Supervisor · '+profile['label']+_ui(' · проверка API'))
        def display(text):
            if self.cid==chat['id'] and self._supervisor_probe_key==key and self._supervisor_probe_at==now:
                label.setText('Supervisor · '+profile['label']+' · '+text)
        try:
            backend=self.backend_for(profile)
        except (OSError,ValueError,RuntimeError,PermissionError):
            display(_ui('нет авторизованного подключения'))
            return
        def failed(error):
            code=error.status if isinstance(error,ApiError) else None
            display({401:_ui('требуется вход'),403:_ui('доступ отклонён'),404:_ui('API Supervisor недоступен')}.get(code,_ui('нет ответа от API')))
        def result(status):
            if not isinstance(status,dict) or type(status.get('enabled')) is not bool:
                display(_ui('API вернул неизвестное состояние'))
            elif not status['enabled']:
                display(_ui('API доступен · Supervisor выключен на сервере'))
            else:
                model=status.get('model')
                display(_ui('API доступен')+(_ui(' · модель ')+model if isinstance(model,str) and model else ''))
        self.async_call(backend.supervisor_status,result,failed,guard=False)
