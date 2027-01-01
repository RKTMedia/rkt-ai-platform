"""Virtualized complete conversation history using a Qt model and lazy SQLite pages."""
from rkt_qt.language import text as _ui
from PySide6 import QtCore as C,QtWidgets as W,QtGui as G
from .portable import clean
from .native_dialogs import dialog,button,text
from .dialog_ui import action_row
Qt=C.Qt

class HistoryModel(C.QAbstractListModel):
    def __init__(self,store,cid,parent=None):
        super().__init__(parent);self.store=store;self.cid=cid;self.rows=[];self.cursor=0;self.exhausted=False
    def rowCount(self,parent=C.QModelIndex()):return len(self.rows) if not parent.isValid() else 0
    def canFetchMore(self,parent=C.QModelIndex()):return not parent.isValid() and not self.exhausted
    def fetchMore(self,parent=C.QModelIndex()):
        if not self.canFetchMore(parent):return
        page=self.store.events_batch(self.cid,self.cursor,160)
        if not page:self.exhausted=True;return
        self.cursor=page[-1][0];n=len(self.rows);self.beginInsertRows(C.QModelIndex(),n,n+len(page)-1);self.rows.extend(page);self.endInsertRows()
        if len(page)<160:self.exhausted=True
    def data(self,index,role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0<=index.row()<len(self.rows):return None
        seq,e=self.rows[index.row()];kind=e.get('kind','');value=clean(str(e.get('text') or e.get('detail') or e.get('name') or e.get('status') or ''),64000)
        if role==Qt.ItemDataRole.DisplayRole:return {'user':_ui('Вы'),'answer':'RKT AI','tool_start':_ui('Инструмент'),'tool_result':_ui('Результат'),'activity':_ui('Действие'),'artifact':_ui('Файл'),'terminal':_ui('Завершение')}.get(kind,kind)+' · '+value[:240].replace('\n',' ')
        if role==Qt.ItemDataRole.UserRole:return (seq,kind,value)
        if role==Qt.ItemDataRole.ToolTipRole:return value[:500]
        return None

def show(owner,cid):
    from .qt_workspace import markdown_html,markdown_css,SafeBrowser
    w,l=dialog(owner,_ui('Полная история чата'),(1100,730));l.addWidget(text(_ui('История загружается порциями. Выберите сообщение или действие для полного просмотра.')));split=W.QSplitter();l.addWidget(split,1);view=W.QListView();view.setUniformItemSizes(True);model=HistoryModel(owner.store,cid,view);view.setModel(model);split.addWidget(view);detail=SafeBrowser();detail.setMinimumHeight(200);detail.setSizePolicy(W.QSizePolicy.Policy.Expanding,W.QSizePolicy.Policy.Expanding);split.addWidget(detail);split.setSizes([360,740]);current=['']
    def select(index,*_):
        data=index.data(Qt.ItemDataRole.UserRole) if index.isValid() else None
        if not data:return
        current[0]=data[2];body,_=markdown_html(data[2],owner.pal);detail.document().setDefaultStyleSheet(markdown_css(owner.pal,owner.font_size.get()));detail.setHtml(body)
    view.selectionModel().currentChanged.connect(select);row=action_row(l);button(row,_ui('Загрузить ещё'),lambda:model.fetchMore());button(row,_ui('Копировать'),lambda:owner.copy_text(current[0]));model.fetchMore();w.show();return w
