"""Client presentation rules layered over the shared Server design system.

The shared palette, typography, icons and standard controls remain canonical.
Only Workspace-specific roles are defined here; Server is not affected.
"""
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from rkt_qt.theme import DARK, LIGHT, ACCENTS, SPACING, RADIUS, palette as shared_palette, icon as shared_icon
from rkt_qt.theme import apply as apply_shared, effective_theme

READING_WIDTH = 870
BRAND_COLOR = '#356be5'
PAPER_COLOR = '#e5e6e9'
AVATAR_RADIUS = RADIUS['table']
COMPOSER_RADIUS = RADIUS['card'] + SPACING['sm']
GALLERY_GAP = SPACING['md']

def reading_width(width,height):
    return min(1270,round(width*.54)) if width>=1820 and height>=920 else READING_WIDTH


def icon(name,color,size=18):
    if name in ('download','attachment','sun','connected'):
        ratio=W.QApplication.instance().devicePixelRatio()
        pixmap=G.QPixmap(round(size*ratio),round(size*ratio))
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(C.Qt.GlobalColor.transparent)
        painter=G.QPainter(pixmap)
        painter.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        painter.scale(size/24,size/24)
        painter.setPen(G.QPen(G.QColor(color),1.7,C.Qt.PenStyle.SolidLine,C.Qt.PenCapStyle.RoundCap,C.Qt.PenJoinStyle.RoundJoin))
        if name=='connected':
            painter.setBrush(G.QColor(color))
            painter.drawEllipse(C.QPointF(12,12),5,5)
        elif name=='download':
            for segment in [(12,3,12,16),(7,11,12,16),(17,11,12,16),(4,16,4,21),(4,21,20,21),(20,21,20,16)]:
                painter.drawLine(*segment)
        elif name=='sun':
            painter.drawEllipse(C.QPointF(12,12),5,5)
            painter.translate(12,12)
            for _ in range(8):
                painter.drawLine(0,8,0,11)
                painter.rotate(45)
        else:
            path=G.QPainterPath(C.QPointF(19,12))
            path.lineTo(11,20);path.cubicTo(5,26,-2,17,4,11)
            path.lineTo(13,2);path.cubicTo(17,-2,23,4,19,8)
            path.lineTo(10,17);path.cubicTo(8,19,5,16,7,14);path.lineTo(15,6)
            painter.drawPath(path)
        painter.end()
        return G.QIcon(pixmap)
    if name!='compose':
        return shared_icon(name,color,size)
    ratio=W.QApplication.instance().devicePixelRatio()
    pixels=round(size*ratio)
    pixmap=G.QPixmap(pixels,pixels)
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(C.Qt.GlobalColor.transparent)
    painter=G.QPainter(pixmap)
    painter.setRenderHint(G.QPainter.RenderHint.Antialiasing)
    painter.scale(size/24,size/24)
    pen=G.QPen(G.QColor(color),1.6,C.Qt.PenStyle.SolidLine,C.Qt.PenCapStyle.RoundCap,C.Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    outline=G.QPainterPath(C.QPointF(11,4.5))
    outline.lineTo(6,4.5);outline.quadTo(4,4.5,4,6.5)
    outline.lineTo(4,18);outline.quadTo(4,20,6,20)
    outline.lineTo(17.5,20);outline.quadTo(19.5,20,19.5,18)
    outline.lineTo(19.5,13)
    painter.drawPath(outline)
    pencil=G.QPainterPath(C.QPointF(8,16))
    pencil.lineTo(9,12.5);pencil.lineTo(17.5,4);pencil.quadTo(19,2.5,20.5,4)
    pencil.quadTo(22,5.5,20.5,7);pencil.lineTo(12,15.5);pencil.closeSubpath()
    painter.drawPath(pencil)
    painter.end()
    return G.QIcon(pixmap)


def palette(theme='Dark', accent='Blue'):
    theme=effective_theme(theme)
    colors=shared_palette(theme,accent)
    if theme=='Light':
        colors['side']='#f0f3f8'
    return colors


def _control_icons(app,p):
    # QSS image selectors take URLs. Keep vector assets scoped to the Qt process.
    from pathlib import Path
    if not hasattr(app,'_rkt_control_dir'):
        app._rkt_control_dir=C.QTemporaryDir()
    directory=app._rkt_control_dir
    if not directory.isValid():return {}
    paths={}
    for key,stroke,color in (
        ('down','M4 6 L8 10 L12 6',p['text']),
        ('up','M4 10 L8 6 L12 10',p['text']),
        ('tick','M3 8 L6.5 11.5 L13 4.5',p['onaccent'])):
        path=Path(directory.path())/(key+color[1:]+'.svg')
        if not path.exists():
            try:
                path.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 16 16"><path d="{stroke}" stroke="{color}" stroke-width="1.7" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>',encoding='utf8')
            except OSError:
                return {}
        paths[key]=path.as_posix()
    return paths


def apply(app, p, size=11):
    apply_shared(app, p, size)
    p=dict(p,brand=BRAND_COLOR,badgeRadius=AVATAR_RADIUS,composerRadius=COMPOSER_RADIUS,editorSize=max(12,size+1),tabSize=max(11,size))
    app.setProperty("rktPalette",dict(p));app.setProperty("rktOnAccent",p["onaccent"])
    sheet=app.styleSheet() + ('''
    QLabel#appBadge { font-weight: 700; color: white; background: %(brand)s; border-radius: %(badgeRadius)dpx; }
    QFrame[role="workspaceHeader"] {
        background: %(window)s;
        border-bottom: 1px solid %(border)s;
    }
    QFrame[role="historyTools"] { background: %(window)s; }
    QFrame[role="historyTools"] QPushButton { border-color: transparent; padding: 3px 7px; color: %(muted)s; }
    QFrame[role="historyTools"] QCheckBox { color: %(muted)s; }
    QFrame[role="divider"] { background: %(border)s; border: 0; }
    QScrollArea#workspaceInspector, QFrame#workspaceInspectorBody {
        background: %(side)s;
    }
    QLabel[role="brand"] { font-size: 14pt; font-weight: 700; }
    QLabel[role="brandMark"] { color: %(accent)s; background: %(selected)s; border-radius: 8px; font-size: 12pt; font-weight: 750; }
    QLabel[role="chatTitle"] { font-size: 13pt; font-weight: 650; }
    QLabel[role="welcomeTitle"] { font-size: 26pt; font-weight: 650; }
    QLabel[role="section"] { font-size: 11pt; font-weight: 650; }
    QLabel[role="metricValue"] { font-size: 11pt; font-weight: 650; }
    QLabel[role="metricName"] { font-size: 10pt; font-weight: 600; min-width: 40px; }
    QLabel[role="metricDetail"] { font-size: 9pt; color: %(muted)s; }
    QLabel[role="composerNotice"] { color: %(warn)s; }
    QPushButton[role="newChat"] {
        text-align: left; background: %(surface)s; border: 1px solid %(border)s;
        padding: 9px 11px; font-weight: 600;
    }
    QPushButton[role="newChat"]:hover { background: %(hover)s; }
    QLineEdit[role="sidebarSearch"] { background: transparent; border: 1px solid transparent; padding: 5px 7px; color: %(text)s; }
    QLineEdit[role="sidebarSearch"]:hover { background: %(surface)s; }
    QLineEdit[role="sidebarSearch"]:focus { background: %(surface)s; border-color: %(focus)s; }
    QPushButton[role="connection"] { background: transparent; border: 1px solid transparent; padding: 5px 10px; }
    QPushButton[role="connection"][online="true"] { color: %(text)s; }
    QPushButton[role="connection"]:hover { background: %(hover)s; }
    QPushButton[role="menuIcon"] { border-color: transparent; padding: 5px 9px; }
    QPushButton[role="menuIcon"]::menu-indicator { image: none; width: 0px; }
    QPushButton[role="nav"] {
        border: 1px solid transparent; text-align: left;
        padding: 8px 10px; min-height: 18px; border-radius: 7px;
    }
    QPushButton[role="nav"]:hover { background: %(hover)s; }
    QPushButton[role="nav"]:pressed { background: %(selected)s; }
    QPushButton[role="compact"] {
        border: 1px solid transparent; padding: 4px 7px; min-height: 18px;
    }
    QPushButton[role="compact"]:hover { background: %(hover)s; }
    QPushButton[role="compact"]:pressed { background: %(selected)s; }
    QPushButton:focus, QToolButton:focus { border-color: %(focus)s; }
    QToolButton#quickChatButton {
        padding: 1px; min-width: 0; min-height: 0;
        border: 1px solid transparent; border-radius: 6px;
    }
    QToolButton#quickChatButton:focus { border-color: %(focus)s; }
    QTreeView#workspaceHistory::item, QListView#workspaceTimeline::item {
        background: transparent; padding: 0; border: 0;
    }
    QTreeView#workspaceHistory::item:selected, QListView#workspaceTimeline::item:selected {
        background: transparent;
    }
    QTreeView#workspaceHistory::branch:selected { background: %(side)s; }
    QTreeView#workspaceHistory { show-decoration-selected: 0; }
    QListView#workspaceTimeline { background: %(window)s; }
    QFrame[role="composer"] { background: %(surface)s; border: 1px solid %(border)s; border-radius: 18px; }
    QFrame[role="composer"][editing="true"] { border-color: %(focus)s; }
    QTabWidget#workspaceTabs::tab-bar { left: 18px; }
    QTabWidget#workspaceTabs QTabBar::tab { padding: 15px 14px; font-size: %(tabSize)dpt; font-weight: 600; }
    QFrame#workspaceNav QPushButton#controlCenter { color: %(text)s; text-align: left; }
    QPlainTextEdit#messageEditor, QTextEdit#messageEditor { font-size: %(editorSize)dpt; }
    QPushButton#exportGallery { background: %(surface)s; padding: 8px 13px; font-weight: 600; }
    QPushButton#exportGallery:hover { background: %(hover)s; }
    QFrame#workspaceNav QPushButton[role="nav"] { padding: 9px 10px; }
    QTreeView#workspaceHistory { background: %(side)s; border: 0; }
    QProgressBar[role="loadMeter"] { min-height: 4px; max-height: 4px; border-radius: 2px; }
    QProgressBar[role="loadMeter"]::chunk { border-radius: 2px; }
    QPlainTextEdit[role="composerInput"] { selection-background-color: %(selected)s; }
    QTabWidget#workspaceTabs::pane { border: 0; border-top: 1px solid %(border)s; }
    QFrame#messageBox { background: %(surface)s; border-radius: %(composerRadius)dpx; border: 1px solid %(border)s; }
    QFrame#messageBox[editing="true"] { border-color: %(focus)s; }
    QPlainTextEdit#messageEditor, QPlainTextEdit#messageEditor:focus {
        color: %(text)s; background: transparent; padding: 0; border: none;
    }
    QFrame#workspaceNav QPushButton[role="newChat"] { min-height: 23px; }
    QFrame#toolbarDivider { background: %(border)s; border: none; }
    QPushButton#sendMessage { padding: 10px 17px; border-radius: 10px; }
    QPushButton#sendMessage:focus { border-color: %(text)s; }
    QFrame#messageBox QPushButton[role="compact"] { padding: 7px; color: %(muted)s; }
    QFrame#messageBox QPushButton[role="compact"]:hover { color: %(text)s; background: %(hover)s; }
    QStatusBar::item { border: 0; }
    QFrame[role="dialogHeader"] { background: %(side)s; border-bottom: 1px solid %(border)s; }
    QFrame[role="dialogFooter"] { background: %(side)s; border-top: 1px solid %(border)s; }
    QWidget[role="dialogBody"] { background: %(window)s; }
    QLabel[role="dialogStatus"] { background: %(surface)s; border: 1px solid %(border)s; border-radius: 8px; padding: 9px 12px; color: %(muted)s; }
    QPushButton[role="dangerAction"] { color: %(danger)s; }
    QPushButton[role="dangerAction"]:hover { border-color: %(danger)s; }
    QPushButton[role="dangerAction"]:disabled { color: %(faint)s; border-color: %(border)s; }
    QTableView { gridline-color: %(border)s; selection-background-color: %(selected)s; }
    QTableView::item:hover { background: %(hover)s; }
    QTableView::item:selected { background: %(selected)s; }
    QHeaderView::section { font-weight: 600; padding: 10px 8px; }
    QMenu::item:disabled { color: %(faint)s; }
    QMenu::item { padding: 9px 26px 9px 10px; }
    QMenu::icon { padding-left: 5px; }
    QCheckBox, QRadioButton { min-height: 25px; spacing: 9px; }
    QCheckBox::indicator { width: 15px; height: 15px; border: 1px solid %(muted)s; border-radius: 4px; background: %(surface)s; }
    QCheckBox:hover::indicator, QCheckBox:focus::indicator { border-color: %(focus)s; }
    QCheckBox::indicator:checked { border-color: %(accent)s; background: qradialgradient(cx: 0.5, cy: 0.5, radius: 0.5, stop: 0.55 %(accent)s, stop: 0.6 %(surface)s); }
    QCheckBox::indicator:disabled { border-color: %(border)s; }
    QCheckBox:disabled, QRadioButton:disabled { color: %(faint)s; }
    QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit { min-height: 20px; }
    QDialog QLineEdit, QDialog QComboBox, QDialog QSpinBox, QDialog QDoubleSpinBox { border-color: %(faint)s; }
    QDialog QLineEdit[readOnly="true"] { background: %(code)s; }
    QDialog QLineEdit[incomplete="true"]:focus { border-color: %(warn)s; }
    QDialog QLineEdit:focus, QDialog QComboBox:focus, QDialog QSpinBox:focus, QDialog QDoubleSpinBox:focus { border-color: %(focus)s; background: %(raised)s; }
    QAbstractItemView:focus { selection-background-color: %(selected)s; }
    QPushButton[role="connection"]:focus, QPushButton[role="menuIcon"]:focus, QPushButton#controlCenter:focus { border-color: %(focus)s; }
    QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled { color: %(faint)s; }
    QPlainTextEdit[readOnly="true"], QTextEdit[readOnly="true"] { background: %(code)s; }
    QSlider::groove:horizontal { height: 5px; border-radius: 2px; background: %(raised)s; }
    QSlider::handle:horizontal { width: 14px; margin: -5px 0; border-radius: 7px; background: %(accent)s; }
    QProgressBar[textVisible="true"] { min-height: 18px; max-height: 20px; }
    QDialogButtonBox QPushButton { min-width: 76px; }
    QTabWidget[role="studio"]::pane { border: 1px solid %(border)s; border-radius: 10px; background: %(window)s; }

    ''' % p)

    symbols=_control_icons(app,p)
    if symbols:
        sheet+=("""
        QComboBox { padding-right: 28px; }
        QComboBox::drop-down { width: 26px; }
        QComboBox::down-arrow { image: url("%(down)s"); width: 16px; height: 16px; }
        QSpinBox, QDoubleSpinBox { padding-right: 26px; }
        QSpinBox::up-button, QDoubleSpinBox::up-button { subcontrol-origin: border; subcontrol-position: top right; width: 25px; border: 0; }
        QSpinBox::down-button, QDoubleSpinBox::down-button { subcontrol-origin: border; subcontrol-position: bottom right; width: 25px; border: 0; }
        QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { image: url("%(down)s"); width: 14px; height: 14px; }
        QSpinBox::up-arrow, QDoubleSpinBox::up-arrow { image: url("%(up)s"); width: 14px; height: 14px; }
        QCheckBox::indicator:checked { image: url("%(tick)s"); background: %(accent)s; border-color: %(accent)s; }
        QCheckBox::indicator:checked:focus { border-color: %(text)s; }
        QCheckBox::indicator:checked:disabled { background: %(faint)s; }
        """ % dict(p,**symbols))
    app.setStyleSheet(sheet)
    # Dialog buttons created before a theme change keep their original action.
    from PySide6 import QtWidgets as W
    for w in app.allWidgets():
        name=w.property('rktIcon') if isinstance(w,W.QAbstractButton) else None
        if name:w.setIcon(icon(name,p['onaccent'] if w.property('role')=='primary' else p['danger'] if w.property('role')=='dangerAction' else p['muted']))
