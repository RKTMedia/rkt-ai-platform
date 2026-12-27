"""Client presentation rules layered over the shared Server design system.

The shared palette, typography, icons and standard controls remain canonical.
Only Workspace-specific roles are defined here; Server is not affected.
"""
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from rkt_qt.theme import DARK, LIGHT, ACCENTS, SPACING, RADIUS, palette as shared_palette, icon as shared_icon
from rkt_qt.theme import apply as apply_shared, effective_theme

READING_WIDTH = 870

def reading_width(width,height):
    return min(1270,round(width*.54)) if width>=1820 and height>=920 else READING_WIDTH


def icon(name,color,size=18):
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
    return colors


def apply(app, p, size=11):
    apply_shared(app, p, size)
    app.setProperty("rktPalette",dict(p));app.setProperty("rktOnAccent",p["onaccent"])
    app.setStyleSheet(app.styleSheet() + ('''
    QLabel#appBadge { font-weight: 700; color: white; background: #356be5; border-radius: 9px; }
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
    QFrame#workspaceNav QPushButton[role="nav"] { padding: 5px 8px; }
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
    QTabWidget#workspaceTabs QTabBar::tab { padding: 12px 14px; }
    QFrame#workspaceNav QPushButton[role="nav"] { padding: 9px 10px; }
    QTreeView#workspaceHistory { background: %(side)s; border: 0; }
    QProgressBar[role="loadMeter"] { min-height: 4px; max-height: 4px; border-radius: 2px; }
    QProgressBar[role="loadMeter"]::chunk { border-radius: 2px; }
    QPlainTextEdit[role="composerInput"] { selection-background-color: %(selected)s; }
    QTabWidget#workspaceTabs::pane { border: 0; border-top: 1px solid %(border)s; }
    QFrame#messageBox { background: %(surface)s; border-radius: 20px; border: 1px solid %(border)s; }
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
    QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled { color: %(faint)s; }
    QPlainTextEdit[readOnly="true"], QTextEdit[readOnly="true"] { background: %(code)s; }
    QSlider::groove:horizontal { height: 5px; border-radius: 2px; background: %(raised)s; }
    QSlider::handle:horizontal { width: 14px; margin: -5px 0; border-radius: 7px; background: %(accent)s; }
    QProgressBar[textVisible="true"] { min-height: 18px; max-height: 20px; }
    QDialogButtonBox QPushButton { min-width: 76px; }
    QTabWidget[role="studio"]::pane { border: 1px solid %(border)s; border-radius: 10px; background: %(window)s; }

    ''' % p))

    # Dialog buttons created before a theme change keep their original action.
    from PySide6 import QtWidgets as W
    for w in app.allWidgets():
        name=w.property('rktIcon') if isinstance(w,W.QAbstractButton) else None
        if name:w.setIcon(icon(name,p['onaccent'] if w.property('role')=='primary' else p['danger'] if w.property('role')=='dangerAction' else p['muted']))
