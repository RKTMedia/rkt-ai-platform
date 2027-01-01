"""Virtual live timeline. A model owns records, not child widgets per message."""
from collections import OrderedDict
import html,time
from .qt_theme import reading_width, BRAND_COLOR, PAPER_COLOR, AVATAR_RADIUS, GALLERY_GAP, RADIUS
from rkt_qt.theme import SCROLL_MS, SCROLL_EASING, motion_enabled
from .render import code_block_html
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
Qt=C.Qt

TOOL_LABELS={
    'run_powershell':'Локальный PowerShell',
    'remote_exec':'Команда на удалённом узле',
    'run_registered_script':'Сценарий проекта',
    'list_dir':'Просмотр папки',
    'read_file':'Чтение файла',
    'find_files':'Поиск файлов',
    'search_files':'Поиск по файлам',
    'search_workspace':'Поиск по проекту',
    'git_diff':'Проверка изменений Git',
    'generate_image':'Создание изображения',
    'edit_image':'Редактирование по референсу',
    'generate_video':'Создание видео',
}

def tool_label(name):
    return TOOL_LABELS.get(name,'Инструмент')

def action_details(row,palette,copy=False):
    if row.get('entries'):
        content=''.join('<p><b>'+str(index)+'.</b> '+html.escape(item['command'])+'</p><pre>'+
                        html.escape(item['text'][:600])+'</pre>' for index,item in enumerate(row['entries'],1))
        return content, []
    command=row.get('command',row.get('text','') if row.get('status')=='Выполняется' else '')
    output=row.get('text','') if row.get('status')!='Выполняется' else ''
    codes=[]
    blocks=[]
    for text,language,label in ((command,'powershell' if row.get('tool')=='run_powershell' else 'text','Команда'),
                                (output,'text','Результат')):
        if not text:continue
        blocks.append(code_block_html(text,palette=palette,language=language,label=label,index=len(codes) if copy else None))
        codes.append(text)
    return ''.join(blocks),codes

class Timeline(C.QAbstractListModel):
    def __init__(self,parent=None):
        super().__init__(parent);self.rows=[];self.serial=0;self.positions={}
    def rowCount(self,parent=C.QModelIndex()):return 0 if parent.isValid() else len(self.rows)
    def data(self,index,role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0<=index.row()<len(self.rows):return None
        r=self.rows[index.row()]
        if role==Qt.ItemDataRole.UserRole:return r
        if role==Qt.ItemDataRole.AccessibleDescriptionRole and r['kind']=='file':
            if r.get('tiles'):
                return 'Стрелки влево и вправо: выбрать файл, Enter: открыть, Ctrl+S: сохранить. '+', '.join(t['title']+(' (нет миниатюры)' if t.get('preview_failed') else '') for t in r['tiles'])
            return ('Нет миниатюры. ' if r.get('preview_failed') else '')+'Enter: открыть, Shift+F10: действия'+(', Ctrl+S: сохранить' if r.get('save') else '')
        if role==Qt.ItemDataRole.DisplayRole:
            detail=r.get('status','') if r['kind']=='action' and not r.get('expanded') else r.get('text','')
            return (r['title']+' '+detail).strip()
        if role==Qt.ItemDataRole.ToolTipRole:
            if r['kind']=='action':
                return 'Свернуть детали' if r.get('expanded') else 'Показать команду и результат'
            return r['title']
    def clear(self):
        self.beginResetModel();self.rows.clear();self.positions.clear();self.endResetModel()
    def append(self,**r):
        self.serial+=1;r['id']=self.serial;r['revision']=0
        n=len(self.rows)
        if r['kind']!='progress' and n and self.rows[n-1]['kind']=='progress':n-=1
        if r['kind'] not in ('progress','stream') and n and self.rows[n-1]['kind']=='stream':n-=1
        if r.get('preview') and n and self.rows[n-1].get('preview'):
            previous=self.rows[n-1]
            tiles=previous.get('tiles') or [dict(previous)]
            if len(tiles)<3:
                self.change(previous,tiles=[*tiles,r])
                return r
        self.beginInsertRows(C.QModelIndex(),n,n);self.rows.insert(n,r);self.positions.update((x['id'],i) for i,x in enumerate(self.rows[n:],n));self.endInsertRows();return r
    def change(self,r,**values):
        position=self.positions.get(r['id'])
        if position is None:return
        # Qt can return a copy of the row through UserRole. Update the record owned by the model.
        r=self.rows[position]
        if all(r.get(k)==v for k,v in values.items()):return
        resized=r['kind'] not in ('progress','file') and (r['kind']!='action' or r.get('expanded') or 'expanded' in values)
        r.update(values);r['revision']+=1;i=self.index(position)
        roles=[Qt.ItemDataRole.DisplayRole,Qt.ItemDataRole.UserRole]
        if resized:roles.append(Qt.ItemDataRole.SizeHintRole)
        self.dataChanged.emit(i,i,roles)
    def remove(self,r):
        if r['id'] not in self.positions:return
        n=self.positions.pop(r['id']);self.beginRemoveRows(C.QModelIndex(),n,n);self.rows.pop(n);self.positions.update((x['id'],i) for i,x in enumerate(self.rows[n:],n));self.endRemoveRows()
    def group_read(self,row):
        labels={'read_file':'Чтение файлов','list_dir':'Просмотр папок',
                'search_files':'Поиск по исходникам','search_workspace':'Поиск по проекту',
                'find_files':'Поиск файлов'}
        tool=row.get('tool')
        position=self.positions.get(row['id'],0)
        if tool not in labels or position<1 or row.get('status')!='Готово':
            return
        previous=self.rows[position-1]
        if previous.get('tool')!=tool or previous.get('status')!='Готово':
            return
        entries=previous.get('entries') or [dict(command=previous.get('command',''),text=previous.get('text',''))]
        if len(entries)>=100:return
        self.change(previous,title=f'{labels[tool]} · {len(entries)+1}',
                    entries=[*entries,dict(command=row.get('command',''),text=row.get('text',''))])
        self.remove(row)

    def group_supervisor(self,row,key):
        position=self.positions.get(row['id'],0)
        if position<1:return
        previous=self.rows[position-1]
        if previous.get('supervisor_key')!=key or previous.get('text')!=row.get('text'):return
        count=previous.get('count',1)+1
        self.change(previous,title=f"{row['title']} · {count}",count=count)
        self.remove(row)

class CardHandle:
    def __init__(self,model,row):self.model=model;self.row=row
    def complete(self,text,good):
        text=str(text)
        state='Готово' if good else 'Ошибка'
        if not good and text.startswith('User denied'):
            state='Не разрешено'
        elif not good and text.startswith('TIMEOUT;'):
            state='Лимит времени'
        self.model.change(self.row,command=self.row['text'],text=text,status=state)

class TimelineDelegate(W.QStyledItemDelegate):
    def __init__(self,owner,view):super().__init__(view);self.owner=owner;self.view=view;self.cache=OrderedDict();self.heights=OrderedDict()
    def clear(self):self.heights.clear();self.cache.clear();self.view.doItemsLayout();self.view.viewport().update()
    def width(self):
        win=self.view.window()
        return max(220,min(reading_width(win.width(),win.height()),self.view.viewport().width()-48))
    def card_width(self,r):
        width=self.width()
        if r.get('kind')!='user':return width
        max_width=min(width,max(190,int(width*.80)))
        # Size brief prompts to their content; cap longer ones before wrapping.
        measure_font=G.QFont(self.view.font());measure_font.setPointSize(measure_font.pointSize()+1)
        metrics=G.QFontMetrics(measure_font)
        text=str(r.get('text',''))
        if len(text)>300:return max_width
        measured=max((metrics.horizontalAdvance(line) for line in text.splitlines()),default=0)
        return min(max_width,max(158,measured+40))
    def doc(self,r):
        from .qt_workspace import markdown_html,markdown_css
        p=self.owner.pal;size=self.view.font().pointSize();width=self.card_width(r);key=(r['id'],r['revision'],width,size,p['window'],p['accent'])
        if key in self.cache:self.cache.move_to_end(key);return self.cache[key]
        d=G.QTextDocument();font=G.QFont(self.view.font());font.setPointSize(size+1)
        d.setDefaultFont(font);d.setDocumentMargin(0);d.setDefaultStyleSheet(markdown_css(p,size+1));d.setTextWidth(width-32)
        v=str(r.get('text',''))
        if r['kind']=='action':
            body,_=action_details(r,p)
        elif r['kind']=='user':body='<p>'+html.escape(v[:64000]).replace('\n','<br>')+'</p>'
        else:
            try:body,_=markdown_html(v[:64000],p)
            except Exception:body='<p>'+html.escape(v[:64000]).replace('\n','<br>')+'</p>'
        d.setHtml(body);self.cache[key]=d
        if len(self.cache)>80:self.cache.popitem(last=False)
        return d
    def sizeHint(self,option,index):
        r=index.data(Qt.ItemDataRole.UserRole) or {}
        if r.get('kind')=='file':return C.QSize(self.width(),self.image_height()+66 if r.get('preview') else 84)
        if r.get('kind')=='progress':return C.QSize(self.width(),32)
        if r.get('kind')=='action' and not r.get('expanded'):return C.QSize(self.width(),36)
        # A document is expensive; retain only geometry for offscreen rows.
        key=(r['id'],r['revision'],self.width(),self.owner.font_size.get(),self.owner.pal['window'])
        doc_height=self.heights.get(key)
        if doc_height is None:
            doc_height=int(self.doc(r).size().height())
            self.heights[key]=doc_height
            if len(self.heights)>4096:self.heights.popitem(last=False)
        extra=48 if r['kind']=='user' else 80 if r['kind']=='assistant' else 50
        return C.QSize(self.width(),min(780,max(62,doc_height+extra)))
    def image_height(self):
        return min(396,max(148,round((self.width()-24)*.317)))

    def tile_rects(self,rect,row):
        x=rect.x()+(rect.width()-self.width())//2
        tiles=row.get('tiles') or [row]
        width=(self.width()-GALLERY_GAP*(len(tiles)-1))//len(tiles)
        if len(tiles)==1:width=min(width,max(292,(self.width()-24)//3))
        for i,tile in enumerate(tiles):
            yield tile,C.QRect(x+i*(width+GALLERY_GAP),rect.y()+6,width,rect.height()-12)

    def tile_actions(self,frame,tile):
        # Only the named footer controls activate files, never the thumbnail body.
        left=frame.left()+6
        y=frame.bottom()-46
        width=max(24,frame.width()-86)
        yield 'Открыть',C.QRect(left,y,width,40),tile['open']
        if tile.get('save'):yield 'Сохранить',C.QRect(frame.right()-76,y,38,40),tile['save']
        yield 'Ещё',C.QRect(frame.right()-38,y,34,40),None

    def file_actions(self,rect,row):
        if row.get('preview'):
            for tile,frame in self.tile_rects(rect,row):
                yield from self.tile_actions(frame,tile)
            return
        x=rect.x()+(rect.width()-self.width())//2+16
        entries=[('Открыть',row['open'])]
        if row.get('save'):entries.append(('Сохранить…',row['save']))
        if row.get('path'):entries.append(('Ещё…',None))
        fm=self.view.fontMetrics()
        for label,action in entries:
            width=fm.horizontalAdvance(label)+16
            yield label,C.QRect(x,rect.bottom()-38,width,32),action
            x+=width+4

    def paint_gallery(self,painter,option,row):
        p=self.owner.pal
        fm=self.view.fontMetrics()
        selected=bool(option.state & W.QStyle.StateFlag.State_Selected)
        for i,(tile,frame) in enumerate(self.tile_rects(option.rect,row)):
            painter.save()
            painter.setClipRect(frame)
            painter.setBrush(G.QColor(p['surface']))
            active=selected and row.get('cursor',0)==i
            painter.setPen(G.QPen(G.QColor(p['accent'] if active else p['border']),2 if active else 1))
            painter.drawRoundedRect(frame.adjusted(1,1,-1,-1),RADIUS['card'],RADIUS['card'])
            area=frame.adjusted(2,2,-2,-52)
            painter.save()
            mask=G.QPainterPath()
            mask.addRoundedRect(C.QRectF(frame.adjusted(2,2,-2,-2)),11,11)
            painter.setClipPath(mask,Qt.ClipOperation.IntersectClip)
            painter.fillRect(area,G.QColor(PAPER_COLOR if tile.get('thumbnail') is not None else p['raised']))
            img=tile.get('thumbnail')
            if img is not None:
                size=img.size().scaled(area.size(),Qt.AspectRatioMode.KeepAspectRatio)
                target=C.QRect(C.QPoint(),size);target.moveCenter(area.center())
                painter.setRenderHint(G.QPainter.RenderHint.SmoothPixmapTransform)
                painter.drawImage(target,img)
            else:
                painter.setPen(G.QColor(p['muted']))
                label='Нет миниатюры' if tile.get('preview_failed') else 'Загрузка…'
                painter.drawText(area.adjusted(4,4,-4,-4),Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,label)
            painter.restore()
            for name,button,fn in self.tile_actions(frame,tile):
                painter.setPen(G.QColor(p['text'] if name=='Открыть' else p['muted']))
                if name=='Открыть':
                    painter.drawText(button.adjusted(7,0,0,0),Qt.AlignmentFlag.AlignVCenter,fm.elidedText(tile['title'],Qt.TextElideMode.ElideMiddle,button.width()-9))
                elif name=='Сохранить':
                    painter.save()
                    painter.translate(button.center())
                    painter.setPen(G.QPen(G.QColor(p['text']),1.7))
                    for line in ((0,-9,0,4),(-5,0,0,5),(5,0,0,5),(-8,4,-8,9),(-8,9,8,9),(8,9,8,4)):
                        painter.drawLine(*line)
                    painter.restore()
                else:painter.drawText(button,Qt.AlignmentFlag.AlignCenter,'•••')
            painter.restore()

    def paint_file(self,painter,option,row):
        if row.get("preview"):return self.paint_gallery(painter,option,row)
        rect=option.rect
        p=self.owner.pal
        x=rect.x()+(rect.width()-self.width())//2+16
        frame=C.QRect(x-16,rect.y()+4,self.width(),rect.height()-8)
        painter.setBrush(G.QColor(p['surface']))
        painter.setPen(G.QColor(p['accent'] if option.state & W.QStyle.StateFlag.State_Selected else p['border']))
        painter.drawRoundedRect(frame,12,12)
        painter.setFont(self.view.font())
        painter.setPen(G.QColor(p['text']))
        image=row.get('thumbnail')
        if image is not None:
            size=image.size().scaled(132,94,Qt.AspectRatioMode.KeepAspectRatio)
            painter.drawImage(C.QRect(C.QPoint(x,rect.y()+10),size),image)
        offset=144 if row.get('preview') else 0
        width=max(10,self.width()-32-offset)
        title=self.view.fontMetrics().elidedText(row['title'],Qt.TextElideMode.ElideMiddle,width)
        painter.drawText(C.QRect(x+offset,rect.y()+9,width,32),Qt.AlignmentFlag.AlignVCenter,title)
        painter.setPen(G.QColor(p['accent']))
        for label,button,_ in self.file_actions(rect,row):
            painter.setBrush(G.QColor(p['raised']))
            painter.setPen(G.QColor(p['border']))
            painter.drawRoundedRect(button.adjusted(0,0,0,-3),6,6)
            painter.setPen(G.QColor(p['accent']))
            painter.drawText(button.adjusted(0,0,0,-3),Qt.AlignmentFlag.AlignCenter,label)

    def paint(self,painter,option,index):
        r=index.data(Qt.ItemDataRole.UserRole);p=self.owner.pal
        if not r:return
        painter.save();painter.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        rect=option.rect;width=self.card_width(r);left=rect.x()+(rect.width()-self.width())//2
        x=left+self.width()-width if r['kind']=='user' else left
        card=C.QRect(x,rect.y()+4,width,rect.height()-8)
        selected=bool(option.state & W.QStyle.StateFlag.State_Selected)
        if r['kind']=='file':
            self.paint_file(painter,option,r)
            painter.restore()
            return
        action=r['kind']=='action'
        if r['kind']=='progress' or action and not r.get('expanded'):
            self.paint_summary(painter,card,r,p,selected)
            painter.restore()
            return
        if r['kind'] in ('user','action','file') or selected:
            painter.setPen(G.QColor(p['accent'] if selected else p['border']));painter.setBrush(G.QColor(p['surface'] if action else p['selected'] if r['kind']=='user' else p['surface']));painter.drawRoundedRect(card,12,12)
        if r['kind']=='user':
            painter.translate(card.x()+16,card.y()+14)
            painter.setClipRect(C.QRect(0,0,width-32,max(0,card.height()-20)))
            self.doc(r).drawContents(painter);painter.restore();return
        if r['kind']=='assistant':
            badge=C.QRect(card.x()+4,card.y()+8,34,34)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(G.QColor(BRAND_COLOR));painter.drawRoundedRect(badge,AVATAR_RADIUS,AVATAR_RADIUS)
            font=G.QFont(self.view.font());font.setWeight(G.QFont.Weight.Bold);font.setPointSize(15)
            painter.setFont(font);painter.setPen(G.QColor('white'))
            painter.drawText(badge,Qt.AlignmentFlag.AlignCenter,'R.')
            font.setPointSize(max(12,self.view.font().pointSize()))
            painter.setFont(font);painter.setPen(G.QColor(p['text']))
            painter.drawText(badge.adjusted(46,0,width-80,0),Qt.AlignmentFlag.AlignVCenter,'RKT AI')
            if r.get('completion'):
                start=badge.left()+58+painter.fontMetrics().horizontalAdvance('RKT AI')
                painter.setFont(self.view.font())
                painter.setPen(G.QColor(p['success']))
                area=C.QRect(start,badge.top(),max(0,card.right()-start),badge.height())
                if area.width()>50:
                    painter.save()
                    painter.setPen(G.QPen(G.QColor(p['success']),1.6))
                    x,y=area.left(),area.center().y()
                    painter.drawLine(x,y,x+4,y+4);painter.drawLine(x+4,y+4,x+12,y-5)
                    painter.restore()
                    painter.drawText(area.adjusted(20,0,0,0),Qt.AlignmentFlag.AlignVCenter,painter.fontMetrics().elidedText(r['completion'],Qt.TextElideMode.ElideRight,area.width()-20))
            painter.translate(card.x()+5,card.y()+55)
            painter.setClipRect(C.QRect(0,0,width-32,max(0,card.height()-57)))
            self.doc(r).drawContents(painter);painter.restore();return
        header_color=p['muted'] if action else p['text']
        if action:
            status=r.get('status','')
            if status in ('Ошибка','Прерван','Блокер','Нет связи'):header_color=p['danger']
            elif status in ('Готово','Ответ получен'):header_color=p['success']
            elif status in ('Выполняется','В работе','В очереди'):header_color=p['accent']
        painter.setPen(G.QColor(header_color));font=G.QFont(self.view.font());font.setPointSize(max(9,self.owner.font_size.get()-1));font.setWeight(G.QFont.Weight.DemiBold);painter.setFont(font)
        head=r['title']
        if action:head=('▾  ' if r.get('expanded') else '▸  ')+head
        elif r['kind']=='stream':head='RKT AI · Генерация'
        elif r['kind']=='assistant':head='RKT AI'
        stamp=time.strftime('%H:%M',time.localtime(r['at'])) if r.get('at') else ''
        fm=G.QFontMetrics(font);available=width-32-(fm.horizontalAdvance(stamp)+16 if stamp else 0)
        painter.drawText(C.QRect(card.x()+16,card.y()+7,max(10,available),24),Qt.AlignmentFlag.AlignVCenter|Qt.AlignmentFlag.AlignLeft,fm.elidedText(head,Qt.TextElideMode.ElideRight,max(10,available)))
        if stamp:
            painter.setPen(G.QColor(p['muted']));font.setPointSize(max(8,self.owner.font_size.get()-2));font.setWeight(G.QFont.Weight.Normal);painter.setFont(font);painter.drawText(C.QRect(card.x()+16,card.y()+7,width-32,24),Qt.AlignmentFlag.AlignVCenter|Qt.AlignmentFlag.AlignRight,stamp)
        painter.translate(card.x()+16,card.y()+32);painter.setClipRect(C.QRect(0,0,width-32,max(0,card.height()-35)));self.doc(r).drawContents(painter);painter.restore()
    def paint_summary(self,painter,rect,row,palette,selected):
        progress=row['kind']=='progress'
        status=row.get('status','')
        color=palette['muted']
        if status in ('Ошибка','Лимит времени','Прерван','Блокер','Нет связи'):color=palette['danger']
        elif status=='Не разрешено':color=palette['warn']
        if selected and not progress:
            painter.setBrush(G.QColor(palette['hover']))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect,6,6)
        font=G.QFont(self.view.font());font.setPointSize(max(9,self.owner.font_size.get()-1))
        painter.setFont(font);painter.setPen(G.QColor(color))
        if progress:
            painter.setBrush(G.QColor(palette['accent']))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(C.QPointF(rect.x()+20,rect.center().y()),3,3)
            painter.setPen(G.QColor(color))
        else:
            x=rect.x()+16;y=rect.center().y()
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(C.QRectF(x,y-4.5,12,9),2,2)
            painter.drawLine(C.QPointF(x+3,y-2),C.QPointF(x+5,y))
            painter.drawLine(C.QPointF(x+5,y),C.QPointF(x+3,y+2))
            painter.drawLine(C.QPointF(x+6,y+2),C.QPointF(x+9,y+2))
        meta=row.get('text','') if progress else status if status!=row['title'] else ''
        fm=G.QFontMetrics(font)
        title_width=max(16,rect.width()-60-fm.horizontalAdvance(meta))
        title_rect=C.QRect(rect.x()+33,rect.y(),title_width,rect.height())
        painter.drawText(title_rect,Qt.AlignmentFlag.AlignVCenter,fm.elidedText(row['title'],Qt.TextElideMode.ElideRight,title_width))
        painter.drawText(rect.adjusted(0,0,-16,0),Qt.AlignmentFlag.AlignVCenter|Qt.AlignmentFlag.AlignRight,meta)

from functools import lru_cache


@lru_cache(maxsize=32)
def _thumbnail(path, stamp, length, file_id, scale):
    # Only successful reads are cached. QImage is implicitly shared.
    reader=G.QImageReader(str(path))
    reader.setAutoTransform(True)
    size=reader.size()
    if size.isEmpty() or size.width()*size.height()>50000000:
        raise ValueError('Invalid image dimensions')
    if size.width()>320*scale or size.height()>220*scale:
        reader.setScaledSize(size.scaled(320*scale,220*scale,Qt.AspectRatioMode.KeepAspectRatio))
    image=reader.read()
    if image.isNull():
        raise ValueError('Image unavailable')
    if reader.transformation().value & 4:
        size.transpose()
    image.setText('rktOriginalSize',f'{size.width()} × {size.height()}')
    return image


class AttachmentPreview(C.QRunnable):
    def __init__(self,path,ident,signal,scale=1):
        self.scale=scale
        super().__init__()
        self.path,self.ident,self.signal=path,ident,signal

    def run(self):
        image=G.QImage()
        try:
            info=self.path.stat(follow_symlinks=False)
            if not self.path.is_symlink() and 0<info.st_size<=32*1024*1024:
                image=_thumbnail(self.path,info.st_mtime_ns,info.st_size,info.st_ino,self.scale)
        except (OSError,ValueError,RuntimeError):
            pass
        try:
            self.signal.emit(self.ident,image)
        except RuntimeError:
            pass  # The view was closed during decoding.


class TimelineView(W.QListView):
    preview_ready=C.Signal(int,G.QImage)
    dimensions_ready=C.Signal(str,str)
    tail_intent_changed=C.Signal(bool)

    def __init__(self,owner):
        super().__init__();self.owner=owner;self.records=Timeline(self);self.setModel(self.records);self.delegate=TimelineDelegate(owner,self);self.setItemDelegate(self.delegate);self.setVerticalScrollMode(W.QAbstractItemView.ScrollMode.ScrollPerPixel);self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff);self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu);self.customContextMenuRequested.connect(self.menu);self.setLayoutMode(W.QListView.LayoutMode.SinglePass)
        self.previews=C.QThreadPool(self)
        self.previews.setMaxThreadCount(2)
        self.preview_ready.connect(self.install_preview,Qt.ConnectionType.QueuedConnection)
        self.records.modelReset.connect(self.previews.clear)
        self.press_target=None
        self.release_pos=None
        quick_open=('action','file')
        self.clicked.connect(lambda index:self.activate_at(index) if (index.data(Qt.ItemDataRole.UserRole) or {}).get('kind') in quick_open else None)
        self.doubleClicked.connect(lambda index:self.open_row(index) if (index.data(Qt.ItemDataRole.UserRole) or {}).get('kind') not in quick_open else None)
        self.records.dataChanged.connect(lambda first,last,roles: self.delegate.sizeHintChanged.emit(first) if Qt.ItemDataRole.SizeHintRole in roles else None)
        self.setMouseTracking(True)
        self.tail_pinned=True
        self.setAccessibleName('Сообщения диалога')
        self.tail_epoch=0
        self.tail_sync_pending=False
        bar=self.verticalScrollBar()
        self.wheel_animation=C.QPropertyAnimation(bar,b'value',self)
        self.wheel_animation.setDuration(SCROLL_MS)
        self.wheel_animation.setEasingCurve(SCROLL_EASING)
        bar.actionTriggered.connect(self.wheel_animation.stop)
        bar.actionTriggered.connect(lambda _:self.note_scroll_position(bar.sliderPosition()))
        bar.sliderMoved.connect(self.note_scroll_position)
        bar.rangeChanged.connect(self.sync_tail)
        self.records.modelReset.connect(self.invalidate_tail)
        self.records.modelReset.connect(self.delegate.heights.clear)
        self.wheel_animation.finished.connect(self.sync_tail)
        bar.sliderPressed.connect(self.invalidate_tail)

    def install_preview(self,ident,image):
        result=dict(thumbnail=None if image.isNull() else image,preview_failed=image.isNull())
        pos=self.records.positions.get(ident)
        if pos is not None and not self.records.rows[pos].get('tiles'):
            item=self.records.rows[pos]
            self.records.change(item,**result)
            if not image.isNull():self.dimensions_ready.emit(str(item.get('path')),image.text('rktOriginalSize'))
            return
        for row in self.records.rows:
            tiles=row.get('tiles',())
            if any(t['id']==ident for t in tiles):
                item=next(t for t in tiles if t['id']==ident)
                if not image.isNull():self.dimensions_ready.emit(str(item.get('path')),image.text('rktOriginalSize'))
                self.records.change(row,tiles=[dict(t,**result) if t['id']==ident else t for t in tiles])
                return

    def file_target(self,index,pos):
        row=index.data(Qt.ItemDataRole.UserRole) or {}
        if row.get('preview'):
            for tile,frame in self.delegate.tile_rects(self.visualRect(index),row):
                for label,rect,action in self.delegate.tile_actions(frame,tile):
                    if rect.contains(pos):return tile['id'],label,action
            return None
        if row.get('kind')=='file':
            for label,rect,action in self.delegate.file_actions(self.visualRect(index),row):
                if rect.contains(pos):
                    return row['id'],label,action
        return None

    def mousePressEvent(self,event):
        self.press_target=None
        if event.button()==Qt.MouseButton.LeftButton:
            pos=event.position().toPoint()
            self.press_target=self.file_target(self.indexAt(pos),pos)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self,event):
        self.release_pos=event.position().toPoint() if event.button()==Qt.MouseButton.LeftButton else None
        try:super().mouseReleaseEvent(event)
        finally:self.release_pos=self.press_target=None

    def activate_at(self,index):
        row=index.data(Qt.ItemDataRole.UserRole) or {}
        if row.get('kind')!='file':
            return self.open_row(index)
        if not self.press_target or self.release_pos is None:return
        target=self.file_target(index,self.release_pos)
        if not target or target[:2]!=self.press_target[:2]:return
        self.press_target=None
        if row.get('tiles'):
            self.records.change(row,cursor=next(i for i,t in enumerate(row['tiles']) if t['id']==target[0]))
        if target[2] is None:self.menu(self.release_pos)
        else:target[2]()

    def invalidate_tail(self):
        self.tail_epoch+=1
        self.tail_sync_pending=False
        self.wheel_animation.stop()
        self.set_tail_pinned(False)

    def set_tail_pinned(self,pinned):
        if self.tail_pinned!=pinned:
            self.tail_pinned=pinned
            self.tail_intent_changed.emit(pinned)

    def note_scroll_position(self,position):
        bar=self.verticalScrollBar()
        self.set_tail_pinned(bar.maximum()-position<=2)

    def sync_tail(self,*_):
        if self.wheel_animation.state()==C.QAbstractAnimation.State.Running:return
        if self.tail_sync_pending or not self.tail_pinned or not self.owner.follow.get():return
        epoch=self.tail_epoch
        self.tail_sync_pending=True
        def place():
            if epoch!=self.tail_epoch:return
            self.tail_sync_pending=False
            if self.tail_pinned and self.owner.follow.get() and self.wheel_animation.state()!=C.QAbstractAnimation.State.Running:
                bar=self.verticalScrollBar()
                bar.setValue(bar.maximum())
        C.QTimer.singleShot(0,self,place)

    def wheelEvent(self,event):
        pixels=event.pixelDelta().y()
        angle=event.angleDelta().y()
        if not pixels and not angle:
            super().wheelEvent(event)
            return
        bar=self.verticalScrollBar()
        animation=self.wheel_animation
        if pixels:
            animation.stop()
            bar.setValue(bar.value()-pixels)
            self.note_scroll_position(bar.value())
        else:
            start=bar.value()
            target=animation.endValue() if animation.state()==C.QAbstractAnimation.State.Running else start
            if (target-start)*angle>0:target=start
            pixels_per_notch=3*self.fontMetrics().lineSpacing()
            target=max(bar.minimum(),min(bar.maximum(),target-round(angle*pixels_per_notch/120)))
            self.note_scroll_position(target)
            animation.stop()
            animation.setStartValue(start)
            animation.setEndValue(target)
            if target!=start:
                if motion_enabled():animation.start()
                else:bar.setValue(target)
        event.accept()

    def scrollToBottom(self):
        self.wheel_animation.stop()
        self.set_tail_pinned(True)
        super().scrollToBottom()

    def keyPressEvent(self,event):
        index=self.currentIndex()
        row=index.data(Qt.ItemDataRole.UserRole) or {}
        if row.get('kind')=='file':
            if row.get('tiles'):
                cursor=row.get('cursor',0)
                if event.key() in (Qt.Key.Key_Left,Qt.Key.Key_Right):
                    delta=1 if event.key()==Qt.Key.Key_Right else -1
                    self.records.change(row,cursor=(cursor+delta)%len(row['tiles']))
                    event.accept();return
                row=row['tiles'][cursor]
            if event.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter):
                event.accept()
                if not event.isAutoRepeat():row['open']()
                return
            if event.matches(G.QKeySequence.StandardKey.Save) and row.get('save'):
                row['save']();event.accept();return
            if event.key()==Qt.Key.Key_Menu or (event.key()==Qt.Key.Key_F10 and event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                self.menu(self.visualRect(index).center(),keyboard=True);event.accept();return
        if event.key() in (Qt.Key.Key_PageUp,Qt.Key.Key_PageDown,Qt.Key.Key_Home,Qt.Key.Key_End,Qt.Key.Key_Up,Qt.Key.Key_Down):
            self.invalidate_tail()
        bar=self.verticalScrollBar();before=bar.value()
        super().keyPressEvent(event)
        if bar.value()!=before or event.key()==Qt.Key.Key_End:
            self.wheel_animation.stop();self.note_scroll_position(bar.value())

    def mouseMoveEvent(self,event):
        row=self.indexAt(event.position().toPoint()).data(Qt.ItemDataRole.UserRole) or {}
        target=self.file_target(self.indexAt(event.position().toPoint()),event.position().toPoint()) if row.get('kind')=='file' else None
        cursor=Qt.CursorShape.PointingHandCursor if target or row.get('kind')=='action' else Qt.CursorShape.ArrowCursor
        if target:W.QToolTip.showText(event.globalPosition().toPoint(),target[1],self.viewport())
        self.viewport().setCursor(cursor)
        super().mouseMoveEvent(event)
    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,'delegate'):self.delegate.clear()
    def open_row(self,index):
        r=index.data(Qt.ItemDataRole.UserRole)
        if not r or r['kind']=='progress':return
        if r['kind']=='file':return
        if r['kind']=='action':
            self.wheel_animation.stop()
            expanded=not r.get('expanded',False)
            self.records.change(r,expanded=expanded)
            if expanded:
                row=C.QPersistentModelIndex(index)
                def reveal():
                    if not row.isValid():return
                    current=C.QModelIndex(row)
                    placement=self.visualRect(current)
                    if placement.bottom()>self.viewport().rect().bottom():
                        self.set_tail_pinned(False)
                        self.scrollTo(current,W.QAbstractItemView.ScrollHint.PositionAtTop)
                C.QTimer.singleShot(0,self,reveal)
            return
        self.detail(r)
    def detail(self,r):
        from .native_dialogs import dialog,button
        from .qt_workspace import SafeBrowser,markdown_html,markdown_css
        w,l=dialog(self.owner,r['title'],(920,660));v=SafeBrowser(auto_size=False);v.setMinimumHeight(200);v.setMaximumHeight(16777215);v.setSizePolicy(W.QSizePolicy.Policy.Expanding,W.QSizePolicy.Policy.Expanding)
        if r['kind']=='action':body,codes=action_details(r,self.owner.pal,copy=True)
        else:body,codes=markdown_html(r.get('text',''),self.owner.pal,limit=None)
        v.document().setDefaultStyleSheet(markdown_css(self.owner.pal,self.owner.font_size.get()));v.setHtml(body);l.addWidget(v,1)
        def anchor(url):
            if url.scheme()=='rktcopy':
                try:self.owner.copy_text(codes[int(url.path())])
                except (ValueError,IndexError):pass
            elif url.scheme() in ('https','http') and url.host() and not url.userInfo():G.QDesktopServices.openUrl(url)
        v.anchorClicked.connect(anchor);button(l,'Копировать',lambda:self.owner.copy_text(r.get('text','')));w.show()
    def menu(self,pos,keyboard=False):
        r=self.indexAt(pos).data(Qt.ItemDataRole.UserRole)
        if not r or r['kind']=='progress':return
        if r['kind']=='file':
            if r.get('tiles'):
                if keyboard:r=r['tiles'][r.get('cursor',0)]
                else:
                    r=next((t for t,frame in self.delegate.tile_rects(self.visualRect(self.indexAt(pos)),r) if frame.contains(pos)),None)
                    if r is None:return
            m=W.QMenu(self);m.addAction('Предпросмотр',r['open'])
            p=r.get('path')
            if p:
                m.addAction('Открыть папку',lambda:self.owner.reveal_file(p))
                m.addAction('Копировать путь',lambda:self.owner.copy_file_path(p))
            if r.get('save'):m.addAction('Сохранить…',r['save'])
            m.exec(self.viewport().mapToGlobal(pos));return
        o=self.owner;m=W.QMenu(self);m.addAction('Открыть',lambda:self.open_row(self.indexAt(pos)));m.addAction('Полный текст',lambda:self.detail(r));m.addAction('Копировать',lambda:o.copy_text(r.get('text','')))
        assistant=bool(o.cid and o.store.chat_summary(o.cid)['mode']=='assistant')
        if r['kind']=='user':m.addAction('Изменить',lambda:o.branch_assistant(r['seq']) if assistant and r.get('seq') else o.edit_message(r['text']))
        if assistant and r['kind']=='assistant' and r.get('seq'):m.addAction('Повторить',lambda:o.regenerate_assistant(r['seq']));m.addAction('Озвучить',lambda:o.speak(r['text']))
        m.exec(self.viewport().mapToGlobal(pos))

