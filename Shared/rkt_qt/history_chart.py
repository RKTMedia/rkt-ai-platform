"""Shared native Qt resource history graph."""
import math
from PySide6 import QtCore as C,QtGui as G,QtWidgets as W
from .theme import DARK
def number(value):
    try:
        v = float(value)
        return v if math.isfinite(v) else None
    except (ValueError, TypeError, OverflowError): return None


def pct(used, total):
    u, t = number(used), number(total)
    return None if u is None or t is None or t <= 0 else max(0, min(100, 100*u/t))


def fmt(value, unit='', digits=0):
    n = number(value)
    return '—' if n is None else f'{n:.{digits}f}{unit}'


def metric_values(d, gpu_index=0):
    gpu = d.get('gpu') or []; g = gpu[gpu_index] if 0 <= gpu_index < len(gpu) else {}
    r = d.get('ram') or {}; gen = (d.get('generation') or {}).get('last') or {}
    return [number((d.get('cpu') or {}).get('percent')), pct(r.get('used_mib'),r.get('total_mib')), number(g.get('utilization')), pct(g.get('used_mib'),g.get('total_mib')), number(gen.get('tokens_per_second',gen.get('effective_tokens_per_second')))]


class Chart(W.QWidget):
    def __init__(self):
        super().__init__();self.samples=[];self.points=[];self.times=[];self.p=DARK;self.setMinimumHeight(290);self.setSizePolicy(W.QSizePolicy.Policy.Expanding,W.QSizePolicy.Policy.Expanding)
        self.setAccessibleName('История нагрузки вычислителя')
        self.setMouseTracking(True)
        self.fit_font()

    def fit_font(self):
        self.setMinimumHeight(max(290,11*self.fontMetrics().height()+84))

    def changeEvent(self,event):
        super().changeEvent(event)
        if event.type()==C.QEvent.Type.FontChange:self.fit_font()

    names=('CPU %','RAM %','GPU %','VRAM %','ток/с')

    def axis(self):
        fm=self.fontMetrics()
        left=max(fm.horizontalAdvance(name) for name in self.names)+24
        return left,max(left+1,self.width()-16)

    @staticmethod
    def timestamp(value):
        if value is None or not 0<=value<253402300800:return '—'
        return C.QDateTime.fromSecsSinceEpoch(int(value)).toString('dd.MM HH:mm:ss')

    def sample_text(self,x):
        left,right=self.axis()
        if not left<=x<=right or not self.times:return ''
        valid=[(t,i) for i,t in enumerate(self.times) if t is not None]
        if not valid:return ''
        start=min(valid)[0]
        target=start+(x-left)*(max(valid)[0]-start)/(right-left)
        t,i=min(valid,key=lambda item:abs(item[0]-target))
        return '\n'.join([self.timestamp(t)]+[f'{name}: {fmt(value,digits=1)}' for name,value in zip(self.names,self.points[i])])

    def mouseMoveEvent(self,event):
        text=self.sample_text(event.position().x())
        if text:W.QToolTip.showText(event.globalPosition().toPoint(),text,self)
        else:W.QToolTip.hideText()
        super().mouseMoveEvent(event)

    def set_samples(self, samples):
        if self.samples == samples:return
        self.samples=list(samples);self.points=[metric_values(x) for x in self.samples];self.times=[number(x.get('at')) for x in self.samples];self.update()


    def paintEvent(self,event):
        q=G.QPainter(self)
        q.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        p=self.p
        q.fillRect(self.rect(),G.QColor(p['surface']))
        q.setPen(G.QColor(p['muted']))
        times=[t for t in self.times if t is not None]
        if not times or not any(t is not None and any(v is not None for v in row) for t,row in zip(self.times,self.points)):
            q.drawText(self.rect(),C.Qt.AlignmentFlag.AlignCenter,'Нет доступных замеров')
            q.end()
            return
        left,right=self.axis()
        fm=self.fontMetrics()
        start,end=min(times),max(times)
        span=end-start or 1
        height=(self.height()-fm.height()-12)/len(self.names)
        colors=('accent','success','warn','chart_vram','accent')
        for idx,name in enumerate(self.names):
            top=idx*height+8
            bottom=top+height-12
            vals=[r[idx] for r in self.points]
            hi=100 if idx<4 else max([1]+[x for x in vals if x is not None])
            q.setPen(G.QColor(p['muted']))
            q.drawText(C.QRectF(8,top,left-12,fm.height()+2),name)
            q.drawText(C.QRectF(8,top+fm.height(),left-12,fm.height()+2),'0–'+fmt(hi,digits=1 if hi%1 else 0))
            q.setPen(G.QColor(p['border']))
            for y in (top,bottom):q.drawLine(C.QPointF(left,y),C.QPointF(right,y))
            q.setPen(G.QPen(G.QColor(p[colors[idx]]),1.7))
            path=G.QPainterPath()
            gap=True
            for t,v in zip(self.times,vals):
                if t is None or v is None:
                    gap=True
                    continue
                point=C.QPointF(left+(right-left)*(t-start)/span,bottom-(bottom-top)*max(0,min(1,v/hi)))
                if gap:
                    path.moveTo(point)
                    q.drawEllipse(point,1.6,1.6)
                else:path.lineTo(point)
                gap=False
            q.drawPath(path)
        q.setPen(G.QColor(p['muted']))
        a,b=self.timestamp(start),self.timestamp(end)
        q.drawText(left,self.height()-fm.descent()-2,a)
        if end!=start and right-left>fm.horizontalAdvance(a+b)+8:
            q.drawText(right-fm.horizontalAdvance(b),self.height()-fm.descent()-2,b)
        q.end()
