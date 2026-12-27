"""Single palette, typography, spacing and line-icon library for both Qt GUIs."""
from PySide6 import QtGui as G, QtCore as C, QtWidgets as W

SPACING = {"xs": 4, "sm": 8, "md": 12, "lg": 16, "xl": 24}
RADIUS = {"control": 8, "card": 12, "composer": 15, "table": 9,
          "menu": 6, "item": 7, "indicator": 4, "group": 10}
TYPE_PT = {"title": 19, "section": 13, "brand": 17, "metric": 22, "caption": 9}

def style_tokens(palette):
    return {**palette, **{'radius_'+k:v for k,v in RADIUS.items()},
            **{'pt_'+k:v for k,v in TYPE_PT.items()},
            **{'space_'+k:v for k,v in SPACING.items()}}

DARK={'chart_vram':'#bb9bea','window':'#181a1f','side':'#121418','surface':'#21242b','raised':'#292e38','hover':'#2b2d32','border':'#303239','text':'#f1f1f3','muted':'#afb6c3','faint':'#a2abba','accent':'#91b5ff','onaccent':'#111b30','selected':'#29364e','success':'#75c69d','warn':'#e9b86c','danger':'#ed9097','code':'#15171a'}
LIGHT={'chart_vram':'#7541ac','window':'#f6f7fa','side':'#ffffff','surface':'#ffffff','raised':'#eff1f4','hover':'#e7ebf0','border':'#dce0e6','text':'#20242c','muted':'#515d6b','faint':'#5c6572','accent':'#315ed3','onaccent':'#ffffff','selected':'#e5edfc','success':'#216e49','warn':'#895711','danger':'#b63843','code':'#f0f2f5'}
ACCENTS={'Blue':('#91b5ff','#315ed3'),'Indigo':('#b1adff','#5046bd'),'Emerald':('#79d6ac','#17784d'),'Violet':('#d0a6ff','#7541ac'),'Amber':('#f5c379','#925600'),'Rose':('#f7a4bc','#a62850'),'Teal':('#76d9d9','#126f76')}

SCROLL_MS=105
SCROLL_EASING=C.QEasingCurve.Type.OutCubic

def motion_enabled():
    app=W.QApplication.instance()
    if app is None or app.property('rktReduceMotion'):
        return False
    import sys
    if sys.platform=='win32':
        import ctypes
        enabled=ctypes.c_int()
        if ctypes.windll.user32.SystemParametersInfoW(0x1042,0,ctypes.byref(enabled),0):
            return bool(enabled.value)
    return True


def tabular_font(font):
    value=G.QFont(font)
    value.setFeature(G.QFont.Tag('tnum'),1)
    return value


def effective_theme(theme):
    if theme!='System':return theme
    app=G.QGuiApplication.instance()
    if app is None:return 'Dark'
    return 'Light' if app.styleHints().colorScheme()==C.Qt.ColorScheme.Light else 'Dark'


def palette(theme='Dark',accent='Blue'):
    dark=effective_theme(theme)!='Light';d=dict(DARK if dark else LIGHT);d['accent']=ACCENTS.get(accent,ACCENTS['Blue'])[0 if dark else 1]
    base=G.QColor(d['side']);a=G.QColor(d['accent']);weight=.21 if dark else .12
    def mix(first,second,amount):
        return G.QColor(*[round(x*(1-amount)+y*amount) for x,y in zip(first.getRgb()[:3],second.getRgb()[:3])]).name()
    d['selected']=mix(base,a,weight)
    d['accent_soft']=mix(base,a,weight/2)
    d['focus']=mix(a,G.QColor(d['text']),.25)
    edge=G.QColor('#ffffff' if dark else '#000000')
    d['accent_hover']=mix(a,edge,.10)
    d['accent_pressed']=mix(a,edge,.20)
    return d

def apply(app, p, size=11):
    app.setStyle('Fusion')
    font=G.QFont('Segoe UI',max(9,min(17,int(size))));app.setFont(font)
    c=G.QPalette()
    for key,value in [('Window','window'),('WindowText','text'),('Base','surface'),('AlternateBase','side'),('Text','text'),('Button','surface'),('ButtonText','text'),('Highlight','selected'),('HighlightedText','text'),('PlaceholderText','faint'),('ToolTipBase','raised'),('ToolTipText','text'),('Link','accent')]:c.setColor(getattr(G.QPalette.ColorRole,key),G.QColor(p[value]))
    c.setColor(G.QPalette.ColorGroup.Disabled,G.QPalette.ColorRole.Text,G.QColor(p['faint']));c.setColor(G.QPalette.ColorGroup.Disabled,G.QPalette.ColorRole.ButtonText,G.QColor(p['faint']));app.setPalette(c)
    app.setStyleSheet('''
    QWidget { color: %(text)s; }
    QMainWindow, QDialog { background: %(window)s; }
    QLabel#appBadge { font-size: 15pt; font-weight: 700; border-radius: 9px; background: %(accent)s; color: %(onaccent)s; }
    QListView#nav { background: %(side)s; border: 0; }
    QListView#nav::item:selected { background: %(selected)s; color: %(accent)s; font-weight: 600; border-radius: 9px; }
    QFrame#sidebar { background: %(side)s; border-right: 1px solid %(border)s; }
    QFrame#header { background: %(window)s; border-bottom: 1px solid %(border)s; }
    QLabel#heading { font-size: %(pt_title)dpt; font-weight: 650; }
    QLabel#section { font-size: %(pt_section)dpt; font-weight: 650; }
    QLabel#brand { font-size: %(pt_brand)dpt; font-weight: 700; }
    QLabel#value { font-size: %(pt_metric)dpt; font-weight: 650; }
    QLabel#muted { color: %(muted)s; }
    QLabel[health="ok"] { color: %(success)s; }
    QLabel[health="warn"] { color: %(warn)s; }
    QLabel[health="bad"] { color: %(danger)s; }
    QPushButton[danger="true"] { color: %(danger)s; }
    QTableView { background: %(surface)s; border: 1px solid %(border)s; border-radius: %(radius_table)dpx;  alternate-background-color: %(side)s; selection-background-color: %(selected)s; selection-color: %(text)s; }
    QTableView::item { padding: 5px %(space_sm)dpx; }
    QListView#nav::item { padding: 10px %(space_md)dpx; margin: 3px %(space_xs)dpx; }
    QDoubleSpinBox { background: %(surface)s; border: 1px solid %(border)s; border-radius: %(radius_control)dpx; padding: %(space_sm)dpx 10px; }

    QFrame[role="sidebar"], QWidget[role="sidebar"] { background: %(side)s; }
    QFrame[role="panel"], QWidget[role="panel"] { background: %(side)s; border-radius: %(radius_card)dpx; }
    QFrame[role="card"] { background: %(surface)s; border: 1px solid %(border)s; border-radius: %(radius_card)dpx; }
    QFrame[role="composer"] { background: %(surface)s; border: 1px solid %(border)s; border-radius: %(radius_composer)dpx; }
    QFrame[role="user"] { background: %(raised)s; border-radius: %(radius_composer)dpx; }
    QLabel { background: transparent; border: none; }
    QLabel[role="title"] { font-size: %(pt_title)dpt; font-weight: 650; }
    QLabel[role="heading"] { font-size: %(pt_section)dpt; font-weight: 650; }
    QLabel[role="muted"], QLabel[role="eyebrow"] { color: %(muted)s; font-size: %(pt_caption)dpt; }
    QLabel[role="eyebrow"] { font-weight: 650; }
    QLabel[role="success"] { color: %(success)s; }
    QLabel[role="danger"] { color: %(danger)s; }
    QPushButton, QToolButton { background: transparent; border: 1px solid %(border)s; border-radius: %(radius_control)dpx; padding: 7px %(space_md)dpx; min-height: 19px; font-weight: 500; }
    QPushButton:hover, QToolButton:hover { background: %(hover)s; }
    QPushButton:pressed, QToolButton:pressed { background: %(selected)s; }
    QPushButton:disabled, QToolButton:disabled { color: %(faint)s; border-color: %(border)s; background: transparent; }
    QPushButton[role="primary"] { background: %(accent)s; color: %(onaccent)s; border-color: %(accent)s; font-weight: 650; }
    QPushButton[role="primary"]:hover { background: %(accent_hover)s; border-color: %(text)s; }
    QPushButton[role="primary"]:pressed { background: %(accent_pressed)s; border-color: %(text)s; }
    QPushButton[role="primary"]:focus { border-color: %(onaccent)s; }
    QListView#nav::item:hover:!selected { background: %(accent_soft)s; }
    QPushButton[role="primary"]:disabled { background: %(raised)s; color: %(faint)s; border-color: %(raised)s; }
    QPushButton[role="ghost"], QToolButton[role="ghost"] { border: none; padding: 7px 9px; }
    QLineEdit, QComboBox, QTextEdit, QPlainTextEdit, QSpinBox { background: %(surface)s; border: 1px solid %(border)s; border-radius: %(radius_control)dpx; padding: %(space_sm)dpx 10px; selection-background-color: %(selected)s; }
    QLineEdit:focus, QComboBox:focus, QTextEdit:focus, QPlainTextEdit:focus { border-color: %(focus)s; }
    QTextEdit[role="body"], QTextBrowser[role="body"], QPlainTextEdit[role="composerInput"] { border: none; background: transparent; padding: 0px; }
    QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: top right; border: none; width: 22px; }
    QComboBox QAbstractItemView { background: %(surface)s; border: 1px solid %(border)s; selection-background-color: %(selected)s; padding: %(space_xs)dpx; }
    QMenu { background: %(surface)s; border: 1px solid %(border)s; padding: 5px; }
    QMenu::item { padding: %(space_sm)dpx %(space_xl)dpx %(space_sm)dpx %(space_md)dpx; border-radius: %(radius_menu)dpx; }
    QMenu::item:selected { background: %(selected)s; }
    QMenu::separator { height: 1px; background: %(border)s; margin: %(space_xs)dpx %(space_sm)dpx; }
    QListView, QTreeView { border: none; background: transparent;  alternate-background-color: %(side)s; selection-background-color: %(selected)s; selection-color: %(text)s; }
    QListView::item, QTreeView::item { border-radius: %(radius_item)dpx; padding: %(space_sm)dpx; }
    QTreeView::item:hover, QListView::item:hover { background: %(hover)s; }
    QHeaderView::section { border: none; border-bottom: 1px solid %(border)s; padding: %(space_sm)dpx; background: %(side)s; color: %(muted)s; }
    QTabWidget::pane { border: 0; }
    QTabBar::tab { background: transparent; color: %(muted)s; border: none; border-bottom: 2px solid transparent; padding: 10px 14px; }
    QTabBar::tab:selected { font-weight: 600; color: %(accent)s; border-bottom-color: %(accent)s; }
    QTabBar::tab:hover { color: %(text)s; }
    QScrollArea { border: none; background: transparent; }
    QScrollBar:vertical { width: 10px; background: transparent; margin: 3px 1px; }
    QScrollBar:horizontal { height: 10px; background: transparent; margin: 1px 3px; }
    QScrollBar::handle { background: %(border)s; border-radius: %(radius_indicator)dpx; min-height: 28px; min-width: 28px; }
    QScrollBar::handle:hover { background: %(faint)s; }
    QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
    QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
    QSplitter::handle { background: %(border)s; width: 1px; height: 1px; }
    QProgressBar { background: %(raised)s; border: none; border-radius: %(radius_indicator)dpx; min-height: 7px; max-height: 12px; text-align:center; }
    QProgressBar::chunk { background: %(accent)s; border-radius: %(radius_indicator)dpx; }
    QCheckBox::indicator { width: 16px; height: 16px; }
    QCheckBox::indicator:unchecked { border: 1px solid %(muted)s; border-radius: %(radius_indicator)dpx; background: %(surface)s; }
    QCheckBox::indicator:unchecked:focus { border: 1px solid %(focus)s; }
    QSpinBox:focus, QDoubleSpinBox:focus { border: 1px solid %(focus)s; }
    QCheckBox { spacing: 7px; background: transparent; }
    QGroupBox { border: 1px solid %(border)s; border-radius: %(radius_group)dpx; margin-top: 15px; padding: 9px; }
    QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 5px; color: %(muted)s; }
    QStatusBar { border-top: 1px solid %(border)s; color: %(muted)s; }
    QToolTip { color: %(text)s; background: %(raised)s; border: 1px solid %(border)s; padding: 5px; }
    QPushButton:focus, QToolButton:focus, QTableView:focus { border-color: %(focus)s; }
    QTreeView::item:focus, QListView::item:focus, QTableView::item:focus { border: 1px solid %(focus)s; }
    QTabBar::tab:focus { border-bottom-color: %(focus)s; }
    ''' % style_tokens(p))

# Drawn line icons, so appearance is independent of installed symbol fonts.
PATHS={
 'overview':[(2,2,7,2),(7,2,7,7),(7,7,2,7),(2,7,2,2),(9,2,14,2),(14,2,14,7),(14,7,9,7),(9,7,9,2),(2,9,7,9),(7,9,7,14),(7,14,2,14),(2,14,2,9),(9,9,14,9),(14,9,14,14),(14,14,9,14),(9,14,9,9)],
 'activity':[(1,8,4,8),(4,8,6,3),(6,3,9,13),(9,13,11,8),(11,8,15,8)],
 'list':[(2,4,14,4),(2,8,14,8),(2,12,14,12)],
 'chip':[(4,4,12,4),(12,4,12,12),(12,12,4,12),(4,12,4,4),(6,2,6,4),(10,2,10,4),(6,12,6,14),(10,12,10,14),(2,6,4,6),(2,10,4,10),(12,6,14,6),(12,10,14,10)],
 'shield':[(8,2,14,4),(14,4,13,10),(13,10,8,14),(8,14,3,10),(3,10,2,4),(2,4,8,2)],
 'settings':[(3,4,13,4),(3,8,13,8),(3,12,13,12),(6,2,6,6),(10,6,10,10),(7,10,7,14)],
 'file':[(4,2,10,2),(10,2,13,5),(13,5,13,14),(13,14,4,14),(4,14,4,2),(7,8,10,8),(7,11,10,11)],
 'plus':[(8,3,8,13),(3,8,13,8)], 'send':[(8,13,8,3),(4,7,8,3),(8,3,12,7)],
 'stop':[(4,4,12,4),(12,4,12,12),(12,12,4,12),(4,12,4,4)],
 'panel':[(2,3,14,3),(14,3,14,13),(14,13,2,13),(2,13,2,3),(10,3,10,13)],
 'search':[(11,11,14,14)],'folder':[(2,5,6,5),(6,5,8,7),(8,7,14,7),(14,7,14,13),(14,13,2,13),(2,13,2,5)],
 'chevron':[(5,6,8,9),(8,9,11,6)], 'more':[], 'clip':[(5,5,11,11),(11,11,13,9),(13,9,7,3),(7,3,3,7),(3,7,9,13),(9,13,13,13)],
 'server':[(2,3,14,3),(14,3,14,7),(14,7,2,7),(2,7,2,3),(2,9,14,9),(14,9,14,13),(14,13,2,13),(2,13,2,9)],
 'refresh':[(12,3,14,7),(14,7,10,7),(4,13,2,9),(2,9,6,9)], 'check':[(3,8,6,11),(6,11,13,4)]
}
def icon(name,color,size=18):
    ratio=max(1.0, W.QApplication.instance().devicePixelRatio()); pixels=round(size*ratio);pix=G.QPixmap(pixels,pixels);pix.setDevicePixelRatio(ratio);pix.fill(C.Qt.GlobalColor.transparent);p=G.QPainter(pix);p.setRenderHint(G.QPainter.RenderHint.Antialiasing);p.scale(size/16,size/16);pen=G.QPen(G.QColor(color),1.4);pen.setCapStyle(C.Qt.PenCapStyle.RoundCap);pen.setJoinStyle(C.Qt.PenJoinStyle.RoundJoin);p.setPen(pen)
    for x,y,a,b in PATHS.get(name,[]):p.drawLine(C.QPointF(x,y),C.QPointF(a,b))
    if name=='search':p.drawEllipse(C.QRectF(2.5,2.5,9,9))
    if name=='more':
        for x in (4,8,12):p.drawPoint(C.QPointF(x,8))
    if name=='refresh':p.drawArc(C.QRectF(2,2,12,12),35*16,130*16);p.drawArc(C.QRectF(2,2,12,12),215*16,130*16)
    p.end();return G.QIcon(pix)
