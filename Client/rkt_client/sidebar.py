"""Compact space and recent chat navigation for the workspace."""

from rkt_qt.language import text as _ui
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from . import qt_theme
from .presets import PRESETS

Qt = C.Qt
ROLE = Qt.ItemDataRole.UserRole


class ChatDelegate(W.QStyledItemDelegate):
    def __init__(self, owner, view):
        super().__init__(view)
        self.owner = owner

    def sizeHint(self, option, index):
        row = index.data(ROLE) or {}
        line = max(40, G.QFontMetrics(self.parent().font()).height() + 14)
        return C.QSize(215, line + 4 if row.get('kind') == 'group' else line)

    def paint(self, painter, option, index):
        row = index.data(ROLE)
        if not row:
            return
        p = self.owner.pal
        kind = row['kind']
        r = C.QRectF(option.rect).adjusted(0, 2, -3, -2)
        selected = bool(option.state & W.QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & W.QStyle.StateFlag.State_MouseOver)
        painter.save()
        painter.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        if selected or hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(G.QColor(p['selected'] if selected else p['hover']))
            painter.drawRoundedRect(r, 6, 6)

        font = G.QFont(self.parent().font())
        text_color = p['muted'] if kind == 'more' or row.get('recent') else p['text']
        if kind == 'group' or selected or row.get('unread'):
            font.setWeight(G.QFont.Weight.DemiBold)
        painter.setFont(font)
        metrics = G.QFontMetrics(font)
        left, right = r.left() + 10, r.right() - 9
        if row.get('quick'):
            right -= 32

        if kind == 'group' and not row.get('recent'):
            color = p['text'] if not row.get('assistant') else p['muted']
            icon = qt_theme.icon('folder', color, 18)
            icon.paint(painter, C.QRect(int(left), int(r.center().y()) - 9, 18, 18))
            left += 29
        elif kind == 'chat' and row.get('pinned'):
            painter.setPen(G.QColor(p['accent']))
            painter.drawText(C.QRectF(left,r.top(),14,r.height()),Qt.AlignmentFlag.AlignVCenter,'★')
            left += 18

        if kind=='chat' and not row.get('pinned'):
            painter.setPen(G.QPen(G.QColor(p['accent'] if selected else p['muted']),1.4))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            y=r.center().y()
            painter.drawRoundedRect(C.QRectF(left,y-7,15,12),2,2)
            painter.drawLine(C.QPointF(left+2,y+5),C.QPointF(left+2,y+8))
            painter.drawLine(C.QPointF(left+2,y+8),C.QPointF(left+6,y+5))
            left+=28
            if selected:text_color=p['accent']
        if row.get('count'):
            count = str(row['count'])
            badge_width = max(20, metrics.horizontalAdvance(count) + 10)
            badge = C.QRectF(right - badge_width, r.center().y() - 9, badge_width, 18)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(G.QColor(p['selected']))
            painter.drawRoundedRect(badge, 9, 9)
            painter.setPen(G.QColor(p['accent']))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, count)
            right -= badge_width + 7
        elif kind == 'chat':
            color = (p['accent'] if row['running'] or row['unread'] else
                     p['danger'] if row['error'] else None)
            if color:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(G.QColor(color))
                painter.drawEllipse(C.QPointF(right - 3, r.center().y()), 3, 3)
                right -= 13

        painter.setPen(G.QColor(text_color))
        width = max(0, int(right - left))
        title = metrics.elidedText(row['title'], Qt.TextElideMode.ElideRight, width)
        painter.drawText(C.QRectF(left, r.top(), width, r.height()), Qt.AlignmentFlag.AlignVCenter, title)
        painter.restore()


class ChatList:
    RECENT = '@recent'
    MORE = '@more'

    def __init__(self, owner):
        self.owner = owner
        self.widget = W.QTreeView()
        self.model = G.QStandardItemModel()
        self.model.setColumnCount(1)
        self.widget.setModel(self.model)
        self.widget.setHeaderHidden(True)
        self.widget.setIndentation(13)
        self.widget.setExpandsOnDoubleClick(False)
        self.widget.setMouseTracking(True)
        self.widget.setItemDelegate(ChatDelegate(owner, self.widget))
        self.widget.setVerticalScrollMode(W.QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.widget.setSelectionMode(W.QAbstractItemView.SelectionMode.SingleSelection)
        self.widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.groups = {}
        self.items = {}
        self.limits = {}
        self.collapsed = set(owner.settings.get('qt_collapsed_chat_groups', []))
        self.widget.clicked.connect(self.activate)
        self.widget.expanded.connect(lambda index:self.remember(index,False))
        self.widget.collapsed.connect(lambda index:self.remember(index,True))
        self.widget.selectionModel().currentChanged.connect(lambda *_:owner.invoke(owner.select_chat))
        self.widget.customContextMenuRequested.connect(owner.chat_menu)

    def update_icons(self):
        icon=qt_theme.icon('compose',self.owner.pal['text'],22)
        for button in self.widget.findChildren(W.QToolButton,'quickChatButton'):
            button.setIcon(icon)

    def quick_button(self,item,tooltip,callback):
        cell=item.index()
        actions=self.widget.indexWidget(cell)
        if actions is None:
            actions=W.QWidget()
            layout=W.QHBoxLayout(actions)
            layout.setContentsMargins(0,0,4,0)
            layout.addStretch()
            launch=W.QToolButton(actions)
            launch.setObjectName('quickChatButton')
            launch.setText('+')
            launch.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
            launch.setFixedSize(28,28)
            launch.setAutoRaise(True)
            launch.clicked.connect(lambda _,fn=callback:self.owner.invoke(fn))
            layout.addWidget(launch)
            self.widget.setIndexWidget(cell,actions)
        else:
            launch=actions.findChild(W.QToolButton,'quickChatButton')
        if launch:
            launch.setToolTip(tooltip)
            launch.setAccessibleName(tooltip)

    def activate(self, index):
        row = index.data(ROLE) or {}
        if row.get('kind') == 'group':
            self.widget.setExpanded(index, not self.widget.isExpanded(index))
        elif row.get('kind') == 'more':
            gid = row['group_id']
            self.limits[gid] = self.limits.get(gid, 12 if gid == self.RECENT else 5) + 10
            self.owner.refresh()

    def remember(self, index, collapsed):
        row = index.data(ROLE) or {}
        if row.get('kind') != 'group':
            return
        gid = row['group_id']
        if collapsed:self.collapsed.add(gid)
        else:self.collapsed.discard(gid)
        self.owner.settings['qt_collapsed_chat_groups'] = sorted(self.collapsed)
        self.owner.save_settings()

    def selection(self):
        row = self.widget.currentIndex().data(ROLE) or {}
        return (row['id'],) if row.get('kind') == 'chat' else ()

    def selection_set(self, cid, *, reveal=True):
        if not cid:
            return
        candidates = [item for (_,key),item in self.items.items() if key==cid]
        if candidates:
            item = next((item for item in candidates if self.widget.isExpanded(item.parent().index())), candidates[0])
            if reveal:
                ancestor=item.parent()
                while ancestor is not None:
                    self.widget.expand(ancestor.index())
                    ancestor=ancestor.parent()
            self.widget.setCurrentIndex(item.index())

    def update(self, rows, spaces, cid, show_recent=True, expand_matches=False, projects=None):
        projects=projects or {}
        grouped = {space['id']:[] for space in spaces}
        for row in rows:
            grouped.setdefault(row['space'],[]).append(row)
        specs = [(s['id'],s['title'],s.get('assistant_only',False),grouped[s['id']]) for s in spaces]
        if show_recent and rows:
            specs.append((self.RECENT,_ui('Недавние'),False,sorted(rows,key=lambda row:row['updated'],reverse=True)))

        selection = C.QSignalBlocker(self.widget.selectionModel())
        signals = C.QSignalBlocker(self.widget)
        scroll = self.widget.verticalScrollBar()
        old_scroll = scroll.value()
        current = self.widget.currentIndex().data(ROLE) or {}
        groups = {gid for gid,_,_,_ in specs}
        for gid in list(self.groups):
            if gid not in groups:
                self.model.removeRow(self.groups.pop(gid).row())
                for key in [key for key in self.items if key[0]==gid or key[0].startswith(gid+'|')]:
                    del self.items[key]

        for position,(gid,title,assistant,chats) in enumerate(specs):
            group = self.groups.get(gid)
            if group is None:
                group = G.QStandardItem()
                group.setEditable(False)
                group.setSelectable(False)
                self.groups[gid]=group
                self.model.insertRow(position,group)
            elif group.row()!=position:
                taken=self.model.takeRow(group.row())
                self.model.insertRow(position,taken)
            preset=PRESETS.get(gid)
            quick=gid!=self.RECENT and not assistant
            if preset:
                title+=' · '+preset[1]
            if quick:
                self.quick_button(group,_ui('Создать чат в пространстве «')+title+'»',
                                  lambda sid=gid:self.owner.quick_chat_in_context(sid))
            data={'kind':'group','group_id':gid,'title':title,'assistant':assistant,'recent':gid==self.RECENT,
                  'quick':quick,'count':sum(row['unread'] for row in chats) if gid!=self.RECENT else 0}
            if group.data(ROLE)!=data:
                group.setText(title)
                group.setData(data,ROLE)
            project_paths={entry['root'] for entry in projects.get(gid,())}
            direct=[row for row in chats if row.get('project') not in project_paths]
            wanted_projects={entry['root'] for entry in projects.get(gid,())}
            for index in reversed(range(group.rowCount())):
                child=group.child(index)
                project=child.data(ROLE) or {}
                if project.get('project_group') and project.get('root') not in wanted_projects:
                    self.drop_project(group,child,project['group_id'])
            self.update_group(gid,group,direct,cid)
            for project in projects.get(gid,()):
                self.update_project(group,gid,project,[row for row in chats if row.get('project')==project['root']],cid,expand_matches)
            self.widget.setExpanded(group.index(),expand_matches or gid not in self.collapsed)

        selected = self.items.get((current.get('group_id'),cid))
        if selected is not None:
            self.widget.setCurrentIndex(selected.index())
        elif cid:
            self.selection_set(cid, reveal=False)
        else:
            self.widget.setCurrentIndex(C.QModelIndex())
        scroll.setValue(old_scroll)
        del signals,selection

    def drop_project(self,parent,item,key):
        for ref in [ref for ref in self.items if ref[0]==key]:
            del self.items[ref]
        parent.removeRow(item.row())

    def update_project(self,parent,sid,project,chats,cid,expand_matches):
        key=sid+'|'+project['root']
        item=next((parent.child(i) for i in range(parent.rowCount())
                   if (parent.child(i).data(ROLE) or {}).get('group_id')==key),None)
        if item is None:
            item=G.QStandardItem(project['title'])
            item.setEditable(False);item.setSelectable(False)
            parent.appendRow(item)
        data={'kind':'group','project_group':True,'group_id':key,'space':sid,'root':project['root'],
              'title':project['title'],'quick':True,'count':sum(row['unread'] for row in chats)}
        if item.data(ROLE)!=data:
            item.setText(data['title']);item.setData(data,ROLE)
        self.quick_button(item,_ui('Создать чат в проекте «')+project['title']+'»',
                          lambda space_id=sid,root=project['root']:
                          self.owner.quick_chat_in_context(space_id,root))
        self.update_group(key,item,chats,cid)
        self.widget.setExpanded(item.index(),expand_matches or key not in self.collapsed)

    def update_group(self,gid,group,chats,cid):
        limit=self.limits.get(gid,12 if gid==self.RECENT else 5)
        visible=chats[:limit]
        if cid and any(row['id']==cid for row in chats[limit:]):
            visible=[*visible,next(row for row in chats[limit:] if row['id']==cid)]
        children=[(row['id'],dict(row,kind='chat',group_id=gid)) for row in visible]
        if len(visible)<len(chats):
            children.append((self.MORE,{'kind':'more','group_id':gid,'title':_ui('Показать ещё')}))
        wanted={key for key,_ in children}
        for key in [key for key in self.items if key[0]==gid and key[1] not in wanted]:
            group.removeRow(self.items.pop(key).row())
        for offset,(key,data) in enumerate(children):
            item=self.items.get((gid,key))
            if item is None:
                item=G.QStandardItem()
                item.setEditable(False)
                item.setSelectable(key!=self.MORE)
                self.items[gid,key]=item
                group.insertRow(offset,item)
            elif item.row()!=offset:
                taken=group.takeRow(item.row())
                group.insertRow(offset,taken)
            if item.data(ROLE)!=data:
                item.setText(data['title'])
                item.setToolTip(data['title']+'\n'+data['subtitle'] if data.get('subtitle') else data['title'])
                item.setData(data,ROLE)
