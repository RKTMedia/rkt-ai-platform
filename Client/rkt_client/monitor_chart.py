"""Client resource chart: timestamp axis, GPU selection, hover values and gaps."""
import time
from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from rkt_qt.history_chart import number,metric_values,fmt
from . import qt_theme as T

NAMES=('CPU','RAM','GPU','VRAM','Генерация')

class MonitorChart(W.QWidget):
    def __init__(self):
        super().__init__();self.samples=[];self.visible_samples=[];self.points=[];self.gpu_index=0;self.period=0;self.hover=None;self.p=T.DARK;self.setMouseTracking(True);self.setMinimumHeight(340)
        self.setAccessibleName('История нагрузки')
        self.setFocusPolicy(C.Qt.FocusPolicy.StrongFocus)
        self.times=[]

    def axis_start(self):
        return max(102,self.fontMetrics().horizontalAdvance('9999.9 ток/с')+24,
                   self.fontMetrics().horizontalAdvance('Генерация')+24)

    def set_samples(self,samples):
        self.samples=list(samples)
        self.rebuild()

    def rebuild(self):
        selected=self.times[self.hover] if self.hover is not None else None
        rows=[]
        for item in self.samples:
            if not isinstance(item,dict):continue
            stamp=number(item.get('at'))
            if stamp is None or not 0<=stamp<32503593600:continue
            rows.append(dict(item,at=stamp))
        rows.sort(key=lambda r:r['at'])
        start=rows[-1]['at']-self.period if self.period and rows else 0
        self.visible_samples=[r for r in rows if r['at']>=start]
        self.times=[r['at'] for r in self.visible_samples]
        self._plot_key=None
        self.points=[]
        for row in self.visible_samples:
            try:self.points.append(metric_values(row,self.gpu_index))
            except (TypeError,AttributeError,KeyError,IndexError):self.points.append([None]*len(NAMES))
        self.select_point(self.times.index(selected) if selected in self.times else None)
        self.update()

    def select_point(self,index):
        self.hover=index
        message='Нет замеров за выбранный период'
        if self.times:
            i=-1 if index is None else index
            message=time.strftime('%d.%m.%Y %H:%M:%S',time.localtime(self.times[i]))
            for k,(name,value) in enumerate(zip(NAMES,self.points[i])):
                message+='\n'+name+': '+fmt(value,'%' if k<4 else ' ток/с',1)
        self.setToolTip(message)
        self.setAccessibleDescription(message)
        self.update()

    def keyPressEvent(self,event):
        key=C.Qt.Key
        if self.times:
            i=self.hover if self.hover is not None else len(self.times)-1
            targets={key.Key_Left:max(0,i-1),key.Key_Right:min(len(self.times)-1,i+1),
                     key.Key_Home:0,key.Key_End:len(self.times)-1}
            if event.key() in targets:
                self.select_point(targets[event.key()])
                event.accept()
                return
        super().keyPressEvent(event)

    def mouseMoveEvent(self,event):
        from bisect import bisect_left
        if not self.times:return
        left=self.axis_start()
        target=self.times[0]+(self.times[-1]-self.times[0])*max(0,min(1,(event.position().x()-left)/max(1,self.width()-24-left)))
        i=bisect_left(self.times,target)
        if i and (i==len(self.times) or target-self.times[i-1]<self.times[i]-target):i-=1
        if self.hover!=i:self.select_point(i)

    def leaveEvent(self,event):
        if not self.hasFocus():self.select_point(None)
        super().leaveEvent(event)

    def paintEvent(self,event):
        p=W.QApplication.instance().property('rktPalette') or self.p;q=G.QPainter(self);q.setRenderHint(G.QPainter.RenderHint.Antialiasing);q.fillRect(self.rect(),G.QColor(p['surface']));left=self.axis_start();right=max(left+1,self.width()-24);height=max(36,(self.height()-35)/5);samples=self.visible_samples
        if self.hasFocus():
            q.setPen(G.QPen(G.QColor(p['focus']),2))
            q.drawRoundedRect(self.rect().adjusted(1,1,-1,-1),8,8)
        if not samples:
            q.setPen(G.QColor(p['muted']));q.drawText(self.rect(),C.Qt.AlignmentFlag.AlignCenter,'Нет замеров за выбранный период');q.end();return
        a=samples[0]['at'];b=samples[-1]['at'];span=max(1,b-a);colors=[p['accent'],p['success'],p['warn'],p['chart_vram'],p['accent']]
        # Redraw the five series only when the data or presentation changes.
        ratio=self.devicePixelRatioF()
        key=(self.width(),self.height(),ratio,left,self.font().key(),tuple(colors),p['border'])
        if getattr(self,'_plot_key',None)!=key:
            layer=G.QPixmap(round(self.width()*ratio),round(self.height()*ratio))
            layer.setDevicePixelRatio(ratio)
            layer.fill(C.Qt.GlobalColor.transparent)
            plot=G.QPainter(layer)
            plot.setRenderHint(G.QPainter.RenderHint.Antialiasing)
            self.limits=[]
            for idx in range(len(NAMES)):
                top=idx*height+12;bottom=top+height-18
                values=[r[idx] for r in self.points]
                hi=100 if idx<4 else max([1]+[x for x in values if x is not None])
                self.limits.append(hi)
                plot.setPen(G.QColor(p['border']))
                for i in range(3):
                    y=top+(bottom-top)*i/2;plot.drawLine(C.QPointF(left,y),C.QPointF(right,y))
                for i in range(5):
                    x=left+(right-left)*i/4;plot.drawLine(C.QPointF(x,top),C.QPointF(x,bottom))
                path=G.QPainterPath();last=None;plot.setPen(G.QPen(G.QColor(colors[idx]),2))
                for sample,v in zip(samples,values):
                    if v is None:last=None;continue
                    point=C.QPointF(left+(right-left)*(sample['at']-a)/span,bottom-(bottom-top)*max(0,min(1,v/hi)))
                    if last is None:path.moveTo(point);plot.drawEllipse(point,1.8,1.8)
                    else:path.lineTo(point)
                    last=point
                plot.setBrush(C.Qt.BrushStyle.NoBrush);plot.drawPath(path)
            plot.end()
            self._plot_key,self._plot=key,layer
        q.drawPixmap(0,0,self._plot)
        for idx,name in enumerate(NAMES):
            top=idx*height+12;bottom=top+height-18
            hi=self.limits[idx]
            line=self.fontMetrics().height()
            q.setPen(G.QColor(p['text']))
            q.drawText(C.QRectF(12,top,left-14,line),name)
            value=self.points[-1 if self.hover is None else self.hover][idx]
            q.setPen(G.QColor(p['muted']))
            q.drawText(C.QRectF(12,top+line,left-14,line),fmt(value,'%' if idx<4 else ' ток/с',1))
            if self.hover is not None and self.hover<len(samples):
                x=left+(right-left)*(samples[self.hover]['at']-a)/span;q.setPen(G.QPen(G.QColor(p['muted']),1,C.Qt.PenStyle.DashLine));q.drawLine(C.QPointF(x,top),C.QPointF(x,bottom));v=value
                if v is not None:q.setPen(G.QColor(colors[idx]));q.setBrush(G.QColor(colors[idx]));q.drawEllipse(C.QPointF(x,bottom-(bottom-top)*max(0,min(1,v/hi))),3.5,3.5)
        q.setPen(G.QColor(p['muted']));fm=q.fontMetrics()
        steps=max(1,min(4,int((right-left)/(fm.horizontalAdvance('00.00 00:00')+24))))
        for i in range(steps+1):
            if a==b and i:break
            value=time.strftime('%d.%m %H:%M' if b-a>86400 else '%H:%M:%S',time.localtime(a+(b-a)*i/steps));x=left+(right-left)*i/steps-fm.horizontalAdvance(value)/2;q.drawText(C.QPointF(max(2,min(x,self.width()-fm.horizontalAdvance(value)-3)),self.height()-8),value)
        q.end()
