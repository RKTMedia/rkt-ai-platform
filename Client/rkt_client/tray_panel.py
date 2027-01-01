"""Windows tray controls driven by observed client and server task states."""
from rkt_qt.language import text as _ui
import os
import subprocess
import sys
import time
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from .edition import CORPORATE


COLORS={'Отдыхает':'#9ca8b7','Работает':'#55c294','Ожидает':'#e5b858',
        'Требуется внимание':'#ee7783','Доступно обновление':'#669dff'}


def startup_key(enabled=None):
    if os.name!='nt':return False
    import winreg
    name='RKT AI Corporate' if CORPORATE else 'RKT AI Workspace'
    path=r'Software\Microsoft\Windows\CurrentVersion\Run'
    access=winreg.KEY_QUERY_VALUE if enabled is None else winreg.KEY_SET_VALUE
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,path,0,access) as key:
        if enabled:
            argv=[sys.executable] if getattr(sys,'frozen',False) else [sys.executable,'-m','rkt_client.gui']
            winreg.SetValueEx(key,name,0,winreg.REG_SZ,subprocess.list2cmdline([*argv,'--tray']))
        else:
            try:
                if enabled is False:winreg.DeleteValue(key,name)
                else:return bool(winreg.QueryValueEx(key,name)[0])
            except FileNotFoundError:pass
    return bool(enabled)


class Tray:
    def __init__(self,window):
        self.window=window;self.ui=window.owner;self.last=None;self.icons={}
        self.icon=W.QSystemTrayIcon(window)
        self.menu=W.QMenu(window)
        self.head=self.menu.addAction('RKT AI Workspace');self.head.setEnabled(False)
        self.menu.addSeparator()
        self.menu.addAction(_ui('Открыть RKT AI Workspace'),window.restore_from_tray)
        self.menu.addAction(_ui('Текущие задания'),lambda:self.show(self.ui.show_current_tasks))
        self.menu.addAction(_ui('Очередь вычислителя'),lambda:self.show(self.ui.show_jobs))
        self.pause=self.menu.addAction(_ui('Остановить локальное задание'),lambda:self.show(self.pause_or_continue))
        self.menu.addAction(_ui('Уведомления'),lambda:self.show(self.ui.notification_center))
        self.menu.addAction(_ui('Проверить обновления'),lambda:self.show(self.ui.update_client))
        self.menu.addAction(_ui('Настройки'),lambda:self.show(self.ui.settings_panel))
        self.menu.addSeparator();self.menu.addAction(_ui('Выйти из приложения'),window.exit_application)
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(lambda reason:window.restore_from_tray() if reason in (
            W.QSystemTrayIcon.ActivationReason.Trigger,W.QSystemTrayIcon.ActivationReason.DoubleClick) else None)
        self.timer=C.QTimer(window);self.timer.timeout.connect(self.refresh);self.timer.start(1500)
        self.refresh()

    def show(self,callback):
        self.window.restore_from_tray();callback()

    def pause_or_continue(self):
        cid=self.ui.cid
        if not cid:return
        chat=self.ui.store.chat_summary(cid)
        if chat.get('execution')=='server':return self.ui.show_jobs()
        if self.ui.runs.active(cid):self.ui.stop()
        elif chat['status'] in ('paused','interrupted'):self.ui.send(True)

    def icon_for(self,state,update):
        key=state,update
        if key not in self.icons:
            pixmap=self.window.windowIcon().pixmap(32,32)
            if pixmap.isNull():
                pixmap=G.QPixmap(32,32);pixmap.fill(C.Qt.GlobalColor.transparent)
            painter=G.QPainter(pixmap)
            painter.setRenderHint(G.QPainter.RenderHint.Antialiasing)
            painter.setPen(G.QPen(G.QColor('#12161e'),1))
            painter.setBrush(G.QColor(COLORS[state]));painter.drawEllipse(19,19,12,12)
            if update and state!='Доступно обновление':
                painter.setBrush(G.QColor(COLORS['Доступно обновление']));painter.drawEllipse(24,0,8,8)
            painter.end()
            self.icons[key]=G.QIcon(pixmap)
        return self.icons[key]

    def refresh(self):
        ui=self.ui
        if ui._closed:return
        jobs=ui.last_status.get('queue',{}).get('own',[])
        waiting=next((x for x in jobs if x.get('position')),None)
        active=next((c for c in ui.store.chat_summaries() if ui.runs.active(c['id']) or c['status'] in ('running','queued')),None)
        title=active['title'] if active else ''
        release=getattr(ui,'_release',None) or {}
        update=bool(release.get('newer') and release.get('archive') and release.get('checksum'))
        if any(ui.approval_counts.values()):state=_ui('Требуется внимание')
        elif waiting:state=_ui('Ожидает')
        elif active:state=_ui('Работает')
        elif update:state=_ui('Доступно обновление')
        else:state=_ui('Отдыхает')
        tooltip=[ui.profiles.get(ui.pid,{}).get('label','RKT AI Workspace'),state]
        if title:tooltip.append(title)
        if waiting:tooltip.append((_ui('Очередь: ') + f'{waiting['position']}' + _ui(' · ожидание ') + f'{waiting['wait_seconds']}' + _ui(' с')))
        elif active and (started:=(active.get('task_progress') or {}).get('started')):
            tooltip.append((_ui('В работе ') + f'{int(max(0, time.time() - started)) // 60}' + _ui(' мин')))
        if update and state!='Доступно обновление':tooltip.append(_ui('Доступно обновление'))
        value=state,update,'\n'.join(tooltip)
        if value!=self.last:
            self.icon.setIcon(self.icon_for(state,update));self.icon.setToolTip(value[2])
            self.head.setText(tooltip[0]+' · '+state);self.last=value
        current=ui.store.chat_summary(ui.cid) if ui.cid else {}
        running=ui.runs.active(ui.cid) if ui.cid else False
        self.pause.setEnabled(bool(current and (running or current['status'] in ('paused','interrupted'))))
        self.pause.setText(_ui('Остановить локальное задание') if running else _ui('Продолжить задание'))
