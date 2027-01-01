"""Native Qt operator UI for local Git worktrees."""
from rkt_qt.language import text as _ui
from pathlib import Path
from PySide6 import QtWidgets as W
from shiboken6 import isValid
from .native_dialogs import dialog,button,text,table,selected
from .dialog_ui import table_search,action_row
from . import worktrees

def show(owner):
    if not owner.cid:return owner.status.set(_ui('Выберите инженерный чат'))
    c=owner.store.chat_summary(owner.cid);cid=c['id']
    if c['mode']=='assistant' or c.get('execution')=='server':return owner.status.set(_ui('Worktrees: выберите локальный инженерный проект; на сервере доступен git_worktree'))
    root=Path(c['project']).resolve(strict=True);w,l=dialog(owner,'Git Worktrees',(960,570));l.addWidget(text(str(root)));view,model=table([_ui('Путь'),_ui('Ветка'),'HEAD',_ui('Состояние')],w);table_search(l,view,model,_ui('Поиск дерева или ветки…'));l.addWidget(view,1);out=W.QPlainTextEdit();out.setReadOnly(True);out.setMaximumHeight(150);l.addWidget(out);row=action_row(l);busy=[False];buttons=[]
    def enabled():
        for b in buttons:b.setEnabled(not busy[0])
    def request(fn,done):
        if busy[0]:return
        busy[0]=True;enabled();out.setPlainText(_ui('Выполняется…'))
        def finish(v):
            busy[0]=False
            if isValid(w):enabled();done(v)
        def fail(e):
            busy[0]=False
            if isValid(w):enabled();out.setPlainText(str(e))
        owner.async_call(fn,finish,fail)
    def refresh():
        def loaded(rows):
            model.replace([(x['worktree'],(x['worktree'],str(x.get('branch','—')).removeprefix('refs/heads/'),str(x.get('HEAD',''))[:12],'Заблокировано' if x.get('locked') else 'Доступно')) for x in rows]);out.setPlainText(str(len(rows))+_ui(' рабочих деревьев'))
        request(lambda:worktrees.list_trees(root),loaded)
    def mutate(fn):
        if any(owner.runs.active(x['id']) for x in owner.store.chats() if x.get('project')==c['project']):return out.setPlainText(_ui('В этом проекте выполняется задача; завершите её перед изменением дерева'))
        request(fn,lambda _:refresh())
    def create():
        name,ok=W.QInputDialog.getText(w,_ui('Новое дерево'),_ui('Имя каталога'))
        if not ok or not name:return
        branch,ok=W.QInputDialog.getText(w,_ui('Новая ветка'),_ui('Имя ветки'))
        if ok and branch:mutate(lambda:worktrees.create(root,name,branch))
    def remove():
        path=selected(view,model)
        if path and W.QMessageBox.question(w,_ui('Удалить дерево'),str(path)+_ui('\nВетка сохранится. Git не удалит дерево с незакоммиченными изменениями.'))==W.QMessageBox.StandardButton.Yes:mutate(lambda:worktrees.remove(root,path))
    def status():
        path=selected(view,model)
        if path:request(lambda:worktrees.inspect(root,path),out.setPlainText)
    for title,fn in [(_ui('Обновить'),refresh),(_ui('Создать'),create),(_ui('Статус'),status),(_ui('Удалить'),remove)]:buttons.append(button(row,title,fn))
    refresh();w.show();return w
