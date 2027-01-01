"""Native Qt operator UI. No service startup, GPU operations or authorization logic duplicated.
All runtime mutations are delegated to the existing local API or operator helpers.
"""
from __future__ import annotations

from rkt_qt.language import text as _ui, english, language_menu
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from . import __version__
from .client import call
from .service import ROOT, config, read
from .tokens import Tokens, SCOPES
from .settings_ui import stage, SERVER_LIMITS

from rkt_qt.theme import DARK, LIGHT, ACCENTS, palette, apply as style, icon, SPACING, tabular_font
from rkt_qt.widgets import error_dialog, error_summary, label, box, button, combo, select, row, text_if_changed
from rkt_qt.models import table, selected, fill
from rkt_qt.tasks import TaskRunner
from .qt_monitor import number, pct, fmt, metric_values, generation_stats, service_rows, ProcessSampler, tail_log

ACCENT_LABELS = {'Blue':_ui('Синий'),'Indigo':_ui('Индиго'),'Emerald':_ui('Зелёный'),'Violet':_ui('Фиолетовый'),'Amber':_ui('Янтарный'),'Rose':_ui('Розовый'),'Teal':_ui('Бирюзовый')}
NAV_ICONS = ('overview','chip','list','plus','activity','shield','settings','server','activity','file')

PROFILES = {'auto':_ui('Автоматический'),'professional':'Professional','quality':'Media Quality','fast':'Media Fast','off':_ui('Освободить память')}
TARGETS = {'image':_ui('Изображения'),'video':_ui('Видео'),'none':_ui('Без прогрева')}
OPS = {'inference':_ui('Инференс LLM'),'agent':_ui('Агентное задание'),'desktop_chat':_ui('Агентный чат'),'script':_ui('Зарегистрированный скрипт'),'profile':_ui('Смена профиля'),'model':_ui('Управление моделью'),'image_create':_ui('Создание изображения'),'image_edit':_ui('Редактирование изображения'),'video_create':_ui('Генерация видео'),'speech':_ui('Озвучивание'),'clone_voice':_ui('Клонирование голоса'),'transcribe':_ui('Распознавание речи'),'video_trim':_ui('Обрезка видео'),'video_voiceover':_ui('Замена звуковой дорожки')}
STATES = {'queued':_ui('В очереди'),'running':_ui('Выполняется'),'paused':_ui('Пауза'),'stop_requested':_ui('Остановка'),'cancelled':_ui('Отменено'),'interrupted':_ui('Прервано'),'done':_ui('Готово'),'failed':_ui('Ошибка')}


def job_permissions(j,online,busy):
    ok=online and not busy and bool(j)
    state=j.get('state'); op=j.get('operation')
    pause=state=='queued' and op!='inference' or state=='running' and op=='desktop_chat' and not j.get('pause_requested')
    resumable=j.get('resumable',state=='paused' and not j.get('started'))
    cancel=state in ('queued','paused') or state=='running' and op in ('image_create','image_edit','video_create','agent','desktop_chat','inference')
    return dict(details=ok,pause=ok and pause,resume=ok and state=='paused' and bool(resumable),cancel=ok and cancel)


def token_rows(store):
    # Never transfer hashes or TOTP seeds to the table model.
    out=[];recent={}
    for entry in store.recent(1000):recent.setdefault(entry['device'],entry['at'])
    for ident,v in store.entries().items():
        expired=bool(v.get('expires_at') and v['expires_at']<=time.time())
        state=_ui('Отозван') if v.get('revoked') else _ui('Истёк') if expired else _ui('TOTP · действителен') if v.get('mfa') else _ui('Токен устройства')
        out.append((ident,[v['label'],state,', '.join(sorted(v.get('scopes',SCOPES))),date(v.get('expires_at')),date(v.get('last_login')),date(recent.get(ident))],bool(v.get('revoked')),bool(v.get('mfa')),expired))
    return out


def date(ts):
    return time.strftime('%d.%m.%Y %H:%M',time.localtime(ts)) if ts else '—'


from rkt_qt.history_chart import Chart

class LoadOverview(Chart):
    """Two percentage series on the same timeline; missing measurements break the line."""
    def fit_font(self):
        self.setMinimumHeight(max(165,self.fontMetrics().height()*8))

    def axis(self):
        return self.fontMetrics().horizontalAdvance('100 %')+10,self.width()-24

    def paintEvent(self,event):
        q=G.QPainter(self)
        q.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        left,right=self.axis()
        fm=self.fontMetrics()
        top=fm.height()
        bottom=self.height()-2*top
        valid=[(t,v) for t,v in zip(self.times,self.points) if t is not None]
        if right<=left or not valid:
            q.setPen(G.QColor(self.p['muted']))
            q.drawText(self.rect(),C.Qt.AlignmentFlag.AlignCenter,_ui('Нет замеров за период'))
            return
        start,end=valid[0][0],valid[-1][0]
        for pct in (0,25,50,75,100):
            y=round(bottom-(bottom-top)*pct/100)
            q.setPen(G.QColor(self.p['border']));q.drawLine(left,y,right,y)
            q.setPen(G.QColor(self.p['muted']));q.drawText(0,y+fm.ascent()//2,f'{pct}%')
        ticks=max(1,(right-left)//95) if end>start else 0
        for i in range(ticks+1):
            t=start+(end-start)*i/max(1,ticks)
            x=round(left+(right-left)*i/max(1,ticks))
            q.drawText(x-fm.horizontalAdvance('00:00')//2,self.height()-6,self.timestamp(t)[-8:] if end-start<600 else self.timestamp(t)[-8:-3])
        for column,token in ((2,'accent'),(0,'muted')):
            pen=G.QPen(G.QColor(self.p[token]),2)
            if column==0:pen.setStyle(C.Qt.PenStyle.DashLine)
            q.setPen(pen);prev=None
            for t,values in valid:
                value=values[column]
                if value is None:
                    prev=None;continue
                point=C.QPointF(left+(right-left)*(t-start)/max(.001,end-start),bottom-(bottom-top)*min(100,max(0,value))/100)
                if prev is None:q.drawEllipse(point,1.5,1.5)
                else:q.drawLine(prev,point)
                prev=point


class Window(W.QMainWindow):
    def __init__(self,api=call,root=ROOT,auto_poll=True,token_store=None):
        super().__init__();self.api=api;self.root=Path(root);self.server_config=config(self.root);self.single_factor_device_ids=frozenset(self.server_config.get('single_factor_device_ids',[]));self.allow_legacy_device_tokens=bool(self.server_config.get('allow_legacy_device_tokens',False));self.token_store=token_store or (lambda:Tokens(self.root/'runtime/devices.json',allow_legacy=self.allow_legacy_device_tokens,single_factor_device_ids=self.single_factor_device_ids));self.online=False;self.snapshot={};self.jobs={};self.models={};self.devices_data={};self.pending=set();self.callbacks={};self.process_sampler=ProcessSampler();self.last_history_poll=0;self.last_process_poll=0;self.last_model_poll=0;self.last_log_poll=0;self.initialized=False;self.quitting=False;self.tray=None;self.last_error='';self.auto_poll=auto_poll;self.model_signature=None;self.settings_loaded=False
        self.settings=C.QSettings('RKT','AI Server Qt');self.theme=self.settings.value('theme','Light');self.accent=self.settings.value('accent','Blue');self.accent=next((k for k,v in ACCENT_LABELS.items() if v==self.accent),self.accent);self.fontsize=max(9,min(14,int(self.settings.value('fontSize',10))));self.p=palette(self.theme,self.accent)
        self.setWindowTitle('RKT AI Server · '+socket.gethostname());self.setMinimumSize(880,620);self.resize(1260,820)
        self.model_filter_timer=C.QTimer(self);self.model_filter_timer.setSingleShot(True);self.model_filter_timer.timeout.connect(self.render_models);self.job_filter_timer=C.QTimer(self);self.job_filter_timer.setSingleShot(True);self.job_filter_timer.timeout.connect(self.render_jobs)
        self.build();language_menu(self);self.menuBar().addAction('Supervisor',self.supervisor_settings);self.apply_theme();W.QApplication.instance().styleHints().colorSchemeChanged.connect(self.follow_system_theme);g=self.settings.value('geometry')
        if g:self.restoreGeometry(g)
        saved_splitter=self.settings.value('splitter')
        if saved_splitter:self.splitter.restoreState(saved_splitter)
        for name,view in self.saved_tables().items():
            state=self.settings.value('columns/'+name)
            if state:view.horizontalHeader().restoreState(state)
        self.runner=TaskRunner(self);self.runner.completed.connect(self.consume,C.Qt.ConnectionType.QueuedConnection)
        self.poll_timer=C.QTimer(self);self.poll_timer.timeout.connect(self.poll)
        if auto_poll:self.poll_timer.start(3000);C.QTimer.singleShot(0,self.poll);self.setup_tray()
        self.stack.setCurrentIndex(0)
        self.enable_actions()

    def build(self):
        central=W.QWidget();outer=W.QHBoxLayout(central);outer.setContentsMargins(0,0,0,0);outer.setSpacing(0);self.setCentralWidget(central);self.splitter=W.QSplitter(C.Qt.Orientation.Horizontal);self.splitter.setChildrenCollapsible(False);self.splitter.setHandleWidth(5);outer.addWidget(self.splitter,1)
        side=W.QFrame();side.setObjectName('sidebar');side.setMinimumWidth(248);side.setMaximumWidth(300);sl=W.QVBoxLayout(side);sl.setContentsMargins(14,24,14,16);sl.setSpacing(10)
        badge=label('R');badge.setObjectName('appBadge');badge.setAlignment(C.Qt.AlignmentFlag.AlignCenter);badge.setFixedSize(34,34)
        sl.addLayout(row(badge,label('RKT AI','brand'),None))
        sl.addWidget(label(_ui('Центр управления  ·  ')+__version__,'muted'));sl.addSpacing(12)
        self.nav=W.QListView();self.nav.setAccessibleName(_ui('Разделы сервера'));self.nav.setObjectName('nav');self.nav.setSpacing(1);self.nav.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers);self.nav.setUniformItemSizes(True);self.nav.setIconSize(C.QSize(18,18));self.nav_model=G.QStandardItemModel(self.nav);self.nav.setModel(self.nav_model);sl.addWidget(self.nav,1)
        self.side_status=label(_ui('Нет подключения'),wrap=True);sl.addWidget(self.side_status);sl.addWidget(label(socket.gethostname(),'muted',True));self.splitter.addWidget(side)
        main=W.QWidget();ml=W.QVBoxLayout(main);ml.setContentsMargins(0,0,0,0);ml.setSpacing(0);self.splitter.addWidget(main);self.splitter.setStretchFactor(0,0);self.splitter.setStretchFactor(1,1);self.splitter.setSizes([274,986])
        header=W.QFrame();header.setObjectName('header');h=W.QHBoxLayout(header);h.setContentsMargins(24,16,24,16);self.heading=label(_ui('Обзор'),'heading');h.addWidget(self.heading);h.addStretch(1);self.connection=label(_ui('Подключение…'));h.addWidget(self.connection);self.refresh_btn=button(_ui('Обновить'),self.refresh);h.addWidget(self.refresh_btn);h.addWidget(button(_ui('Оформление'),self.appearance));ml.addWidget(header)
        self.stack=W.QStackedWidget();ml.addWidget(self.stack,1)
        self.footer=label(_ui('Ожидание данных сервера'),'muted',True);self.footer.setMinimumHeight(32);self.footer.setMaximumHeight(54);self.footer.setContentsMargins(20,4,12,4);footer=W.QWidget();fl=W.QHBoxLayout(footer);fl.setContentsMargins(0,0,16,0);fl.addWidget(self.footer,1);self.busy_label=label('','muted');fl.addWidget(self.busy_label);self.busy=W.QProgressBar();self.busy.setRange(0,0);self.busy.setTextVisible(False);self.busy.setFixedWidth(70);self.busy.hide();fl.addWidget(self.busy);self.error_btn=button(_ui('Последняя ошибка'),lambda:self.text_dialog(_ui('Последняя ошибка'),self.last_error));self.error_btn.setEnabled(False);fl.addWidget(self.error_btn);ml.addWidget(footer)
        self.pages=[(_ui('Обзор'),self.overview),(_ui('Модели'),self.model_page),(_ui('Очередь'),self.queue_page),(_ui('Новое задание'),self.new_page),(_ui('Производительность'),self.history_page),(_ui('Доступ и токены'),self.token_page),(_ui('Настройки'),self.settings_page),(_ui('Служба и API'),self.service_page),(_ui('Диагностика'),self.diagnostics_page),(_ui('Журналы'),self.logs_page)]
        for name,f in self.pages:
            item=G.QStandardItem(name)
            item.setToolTip(name)
            self.nav_model.appendRow(item)
            self.stack.addWidget(f())
        self.nav.selectionModel().currentChanged.connect(lambda index,_:self.navigate(index.row()));self.set_page(0)

    def set_page(self,index):
        self.nav.setCurrentIndex(self.nav_model.index(index,0))

    def supervisor_settings(self):
        def loaded(data):
            dialog = W.QDialog(self)
            dialog.setWindowTitle('Supervisor')
            dialog.resize(560, 500)
            outer = W.QVBoxLayout(dialog)
            fields = W.QFormLayout()
            outer.addLayout(fields)
            enabled = W.QCheckBox(_ui('Включён'))
            enabled.setChecked(data['enabled'])
            fields.addRow(enabled)
            model = W.QLineEdit(data['model'])
            fields.addRow(_ui('Модель CPU / API'), model)
            threads = W.QSpinBox()
            threads.setRange(1, 16)
            threads.setValue(data['threads'])
            fields.addRow(_ui('Потоки CPU'), threads)
            parallel = W.QSpinBox()
            parallel.setRange(1, 4)
            parallel.setValue(data.get('parallel_sessions', 1))
            parallel.setToolTip(_ui('Ограничение локальных Supervisor inference-сессий; llama.cpp запускается с тем же числом слотов.'))
            fields.addRow(_ui('Параллельные сессии'), parallel)
            context = W.QSpinBox()
            context.setRange(2048, 16384)
            context.setValue(data['context'])
            fields.addRow(_ui('Контекст'), context)
            idle = W.QSpinBox()
            idle.setRange(0, 604800)
            idle.setSpecialValueText(_ui('Не выгружать'))
            idle.setValue(data.get('idle_seconds', 3600))
            fields.addRow(_ui('Выгрузка при простое, сек'), idle)
            priority = W.QCheckBox(_ui('Приоритет срочных проверок в очереди'))
            priority.setChecked(data.get('urgent_priority', False))
            fields.addRow(priority)
            for spin in (threads,parallel,context,idle):
                spin.setButtonSymbols(W.QAbstractSpinBox.ButtonSymbols.PlusMinus)
                buddy = fields.labelForField(spin)
                if buddy:
                    buddy.setBuddy(spin)
                    spin.setAccessibleName(buddy.text())
            role = W.QPlainTextEdit(data.get('prompt', ''))
            fields.addRow(_ui('Дополнение к промпту'), role)
            details = label('', 'muted', True)
            outer.addWidget(details)
            policies = W.QPushButton(_ui('Политики разрешений и делегирование'))
            policies.clicked.connect(self.permission_policies)
            outer.addWidget(policies)

            def save():
                body = {'enabled': enabled.isChecked(), 'model': model.text().strip(),
                        'threads': threads.value(), 'parallel_sessions': parallel.value(),
                        'context': context.value(),
                        'idle_seconds': idle.value(), 'prompt': role.toPlainText().strip()}
                if data.get('supports_urgent_priority'):
                    body['urgent_priority'] = priority.isChecked()
                self.dispatch('supervisor-save', lambda: self.api('/v1/supervisor', body),
                              lambda _: (dialog.accept(), self.notify(_ui('Параметры Supervisor применены'))))

            def control(command):
                self.dispatch('supervisor-control',
                              lambda: self.api('/v1/supervisor', {'command': command}), render)

            def render(status):
                if not dialog.isVisible():
                    return
                managed = status.get('managed', False)
                ready = status.get('ready', False)
                resident = status.get('resident', False)
                active = status.get('active', False)
                halted = status.get('halted', False)
                if not status['enabled']:
                    state = _ui('Выключен')
                elif ready:
                    state = _ui('Выполняет проверку') if active else _ui('Готов')
                elif not managed:
                    state = _ui('Нет ответа от внешнего API')
                elif halted:
                    state = _ui('Остановлен оператором')
                elif resident:
                    state = _ui('Процесс работает, модель пока не готова')
                else:
                    state = _ui('Модель не загружена')
                process = f"PID {status['pid']}" if status.get('pid') else '—'
                cpu = status.get('cpu_percent')
                rss = status.get('rss_bytes')
                cpu_text = f'{cpu:.1f}%' if cpu is not None else '—'
                ram_text = (f'{rss / 2 ** 20:.0f}' + _ui(' МиБ')) if rss is not None else '—'
                availability = _ui('да') if ready else _ui('нет')
                loaded = (_ui('да') if resident and ready else _ui('не подтверждено') if resident else _ui('нет')) if managed else _ui('внешняя модель')
                enabled_text = _ui('да') if status['enabled'] else _ui('нет')
                lines = [state, (_ui('Включён: ') + f'{enabled_text}' + _ui(' · API доступен: ') + f'{availability}' + _ui(' · Модель загружена: ') + f'{loaded}'),
                         (_ui('Процесс: ') + f'{process}' + ' · CPU: ' + f'{cpu_text}' + ' · RAM: ' + f'{ram_text}'),
                         (_ui('Сессий: ') + f'{status.get('sessions', 0)}' + _ui(' · Выполняется: ') + f'{status.get('active_sessions', int(active))}' + _ui(' · В очереди: ') + f'{status['queued']}'),
                         (_ui('Событий: ') + f'{status.get('observed_events', 0)}' + _ui(' · Проверено: ') + f'{status['completed']}' + _ui(' · Пропущено: ') + f'{status.get('skipped', '—')}' + _ui(' · Коррекций: ') + f'{status.get('interventions', 0)}' + _ui(' · Ошибок: ') + f'{status['failed']}')]
                if status.get('last_error'):
                    lines.append(_ui('Последняя ошибка: ') + status['last_error'])
                details.setText('\n'.join(lines))
                start.setEnabled(managed and status['enabled'] and not active and not resident)
                stop.setEnabled(managed and status['enabled'] and not active and not halted)
                for field in (threads, context, idle):
                    field.setEnabled(managed)
                priority.setVisible(status.get('supports_urgent_priority', False))

            def refresh():
                if 'supervisor-control' not in self.pending:
                    self.dispatch('supervisor-refresh', lambda: self.api('/v1/supervisor'), render,
                                  lambda _: details.setText(_ui('Нет связи с оснасткой Supervisor')) if dialog.isVisible() else None)

            start = button(_ui('Запустить'), lambda: control('start'))
            stop = button(_ui('Остановить'), lambda: control('stop'))
            outer.addLayout(row(start, stop, None, button(_ui('Сохранить'), save, True)))
            timer = C.QTimer(dialog)
            timer.timeout.connect(refresh)
            C.QTimer.singleShot(0, dialog, lambda: render(data))
            timer.start(3000)
            dialog.exec()
            timer.stop()
        self.dispatch('supervisor-status',lambda:self.api('/v1/supervisor'),loaded)

    def saved_tables(self):
        return {'models':self.model_table,'jobs':self.job_table,'devices':self.device_table,'backend':self.backend_table,'gpu':self.gpu_table,'process':self.process_table,'stats':self.stats_table}

    def page(self,scroll=False):
        w=W.QWidget();v=W.QVBoxLayout(w);v.setContentsMargins(24,22,24,22);v.setSpacing(16)
        if scroll:
            s=W.QScrollArea();s.setWidgetResizable(True);s.setWidget(w);return s,v
        return w,v

    def overview(self):
        w,v=self.page(True);self.host_info=label(_ui('Состояние локального API, моделей и очереди.'),'muted',True);v.addLayout(row(self.host_info,None,button(_ui('+  Новое задание'),lambda:self.set_page(3),True)))
        strip,strip_layout=box(margin=6,spacing=0)
        grid=W.QGridLayout();grid.setSpacing(4);strip_layout.addLayout(grid);self.metric_widgets=[];self.metric_grid=grid;self.metric_cards=[];self.metric_columns=4
        for i,title in enumerate((_ui('Загрузка CPU'),_ui('Оперативная память'),_ui('Загрузка GPU 0'),_ui('Видеопамять GPU 0'),_ui('Скорость генерации'),_ui('Активные задания'))):
            card,l=box(margin=12,spacing=5)
            if i<4:card.setObjectName('stripMetric');card.setProperty('role','metric')
            l.addWidget(label(title,'muted'));val=label('—','value');val.setFont(tabular_font(val.font()));l.addWidget(val);sub=label(_ui('Нет данных'),'muted',True);l.addWidget(sub);bar=W.QProgressBar();bar.setRange(0,100);bar.setTextVisible(False);bar.reset();bar.setVisible(i<4);l.addWidget(bar);self.metric_widgets.append((val,sub,bar));self.metric_cards.append(card)
        self.strip_cards=[self.metric_cards[i] for i in (2,3,0,1)]
        for i,card in enumerate(self.strip_cards):
            grid.addWidget(card,0,i);grid.setColumnStretch(i,1)
        v.addWidget(strip)
        self.overview_layout=W.QGridLayout();self.overview_layout.setSpacing(16)
        self.load_card,plot=box(margin=16,spacing=8)
        self.span=combo({900:_ui('15 мин'),3600:_ui('1 час'),86400:_ui('До 24 ч')})
        select(self.span,3600)
        self.overview_chart=LoadOverview()
        self.supervisor_state=label(_ui('Нет данных'),'muted',True)
        self.span.currentIndexChanged.connect(lambda _:self.fetch_load())
        plot.addLayout(row(label(_ui('Нагрузка'),'section'),None,self.span))
        self.period_note=label(_ui('Нет замеров'),'muted',True)
        plot.addLayout(row(label('━━  GPU     ┄┄  CPU','muted'),None,self.period_note))
        plot.addWidget(self.overview_chart,1)
        self.components,components=box(margin=16,spacing=10)
        components.addWidget(label(_ui('Компоненты'),'section'))
        self.component_values=[]
        for name in (_ui('Основная модель'),'ComfyUI',_ui('Очередь CPU'),_ui('Очередь GPU')):
            value=label(_ui('Нет данных'),'muted',True)
            self.component_values.append(value)
            components.addLayout(row(label(name),None,value))
        components.addLayout(row(label(_ui('Супервизор')),None,self.supervisor_state))
        components.addStretch()
        components.addWidget(button(_ui('Диагностика'),lambda:self.set_page(8)))
        self.overview_layout.addWidget(self.load_card,0,0)
        self.overview_layout.addWidget(self.components,0,1)
        self.overview_layout.setColumnStretch(0,2);self.overview_layout.setColumnStretch(1,1)
        v.addLayout(self.overview_layout)
        recent,queue=box(margin=16,spacing=8)
        queue.addLayout(row(label(_ui('Очередь заданий'),'section'),None,button(_ui('Вся очередь  →'),lambda:self.set_page(2))))
        self.queue_preview=table([_ui('Задание'),_ui('Режим'),_ui('Статус'),_ui('Приоритет')],numeric=(3,))
        self.queue_preview.setAccessibleName(_ui('Активные и ожидающие задания'))
        self.queue_preview.horizontalHeader().setSectionResizeMode(W.QHeaderView.ResizeMode.Stretch)
        self.queue_preview.setMinimumHeight(144)
        self.queue_preview.setMaximumHeight(190)
        self.queue_preview.doubleClicked.connect(lambda _:self.set_page(2))
        queue.addWidget(self.queue_preview)
        self.queue_empty=label(_ui('Ожидание данных очереди'),'muted',True)
        queue.addWidget(self.queue_empty);self.queue_preview.hide()
        v.addWidget(recent)
        v.addLayout(row(*self.metric_cards[4:]))
        self.metric_view=w.viewport()
        self.metric_view.installEventFilter(self)
        self.job_stats_label=label(_ui('Нет актуальных данных очереди'),'muted',True);v.addWidget(self.job_stats_label);card,l=box();l.addWidget(label(_ui('Резидентность моделей'),'section'));self.runtime_label=label(_ui('Нет данных runtime.'),'muted',True);self.runtime_label.setTextInteractionFlags(C.Qt.TextInteractionFlag.TextSelectableByMouse);l.addWidget(self.runtime_label);self.profile=combo(PROFILES);self.target=combo(TARGETS);self.warm=W.QCheckBox(_ui('Прогреть сейчас'));self.warm.setChecked(True);self.restore=W.QCheckBox(_ui('Восстановить при запуске'));self.restore.setChecked(True);form=W.QFormLayout();form.addRow(_ui('Режим'),self.profile);form.addRow('Media',self.target);form.addRow('',self.warm);form.addRow('',self.restore);l.addLayout(form);self.apply_btn=button(_ui('Применить профиль'),self.apply_profile,True);l.addLayout(row(None,self.apply_btn));l.addWidget(label(_ui('Закрепление — желаемое состояние. Фактическое размещение весов определяет backend. Прогрев media выполняет пробную генерацию.'),'muted',True));v.addWidget(card);v.addStretch(1);return w

    def eventFilter(self,watched,event):
        if watched is getattr(self,'metric_view',None) and event.type()==C.QEvent.Type.Resize:
            self.reflow_metrics()
        return super().eventFilter(watched,event)

    def reflow_metrics(self):
        # The splitter and the width of the current font both affect how many
        # columns fit even when the main window itself has not changed size.
        available=self.metric_view.width()-2*SPACING['xl']
        column=max(215,max(card.minimumSizeHint().width() for card in self.strip_cards))
        gap=self.metric_grid.spacing()
        cols=4 if available>=4*column+3*gap else 2 if available>=2*column+gap else 1
        if cols==self.metric_columns:return
        self.metric_columns=cols
        for i,card in enumerate(self.strip_cards):self.metric_grid.removeWidget(card);self.metric_grid.addWidget(card,i//cols,i%cols)
        for i in range(4):self.metric_grid.setColumnStretch(i,1 if i<cols else 0)
        self.overview_layout.removeWidget(self.components)
        self.overview_layout.addWidget(self.components,0 if cols==4 else 1,1 if cols==4 else 0)
        self.overview_layout.setColumnStretch(1,1 if cols==4 else 0)

    def fetch_load(self):
        if not self.online:return
        self.last_load=time.monotonic()
        def render_review(state):
            if not self.online:return
            if not state.get('enabled'):text=_ui('Выключен')
            elif state.get('active'):text=_ui('Проверяет')
            elif state.get('ready'):text=_ui('Готов')
            elif state.get('halted'):text=_ui('Остановлен')
            else:text=_ui('Не загружен')
            self.health(self.supervisor_state,text,'ok' if state.get('ready') else 'muted')
        self.dispatch('overview_review',lambda:self.api('/v1/supervisor',timeout=10),render_review,
                      lambda _:self.health(self.supervisor_state,_ui('Нет данных'),'muted'))
        seconds=self.span.currentData()
        self.period_note.setText(_ui('Загрузка…'))
        def render(data):
            if not self.online:return
            if seconds!=self.span.currentData():self.fetch_load();return
            cutoff=time.time()-seconds
            samples=sorted((r for r in data.get('samples',[]) if isinstance(r,dict) and isinstance(r.get('at'),(int,float)) and r['at']>=cutoff),key=lambda r:r['at'])
            self.overview_chart.set_samples(samples)
            if samples:
                first,last=samples[0]['at'],samples[-1]['at']
                stamp=self.overview_chart.timestamp
                period=stamp(first)+' – '+stamp(last)
                self.period_note.setText(period)
                self.period_note.setToolTip((f'{len(samples)}' + _ui(' замеров. Интервал ограничен доступной историей сервера.')))
            else:
                self.period_note.setText(_ui('Нет замеров'))
                self.period_note.setToolTip('')
            self.overview_chart.setAccessibleDescription(str(len(samples))+_ui(' замеров за выбранный период'))
        def failed(message):
            self.overview_chart.set_samples([])
            self.period_note.setText(_ui('Нет связи') if not self.online else _ui('Ошибка загрузки'))
            self.period_note.setToolTip('')
            if self.online and seconds!=self.span.currentData():self.fetch_load();return
            self.notify(_ui('История нагрузки недоступна: ')+message)
        self.dispatch('overview_load',lambda:self.api('/v1/metrics/history?limit=2880',timeout=15),render,failed)


    def model_page(self):
        w,v=self.page();v.addWidget(label(_ui('Каталог моделей'),'section'));self.model_note=label(_ui('Выберите модель для загрузки, закрепления или выгрузки.'),'muted',True);v.addWidget(self.model_note);self.model_search=W.QLineEdit();self.model_search.setPlaceholderText(_ui('Поиск модели…'));self.model_search.textChanged.connect(lambda _:self.model_filter_timer.start(160));v.addWidget(self.model_search);self.model_table=table([_ui('Модель'),_ui('Движок'),_ui('В памяти'),_ui('VRAM, МиБ'),_ui('Основная'),_ui('Закреплена')],numeric=(3,));self.model_table.horizontalHeader().setStretchLastSection(False);self.model_table.horizontalHeader().setSectionResizeMode(0,W.QHeaderView.ResizeMode.Stretch);self.model_table.setColumnWidth(1,95);self.model_table.setColumnWidth(2,110);self.model_table.setColumnWidth(3,105);self.model_table.setColumnWidth(4,90);self.model_table.setColumnWidth(5,105);self.model_table.selectionModel().selectionChanged.connect(self.enable_actions);v.addWidget(self.model_table,1);self.model_reload=button(_ui('Обновить каталог'),self.load_models);self.model_info_btn=button(_ui('Свойства'),self.model_details);self.model_load=button(_ui('Загрузить / закрепить'),lambda:self.model_action('load'),True);self.model_unload=button(_ui('Выгрузить'),lambda:self.model_action('unload'));v.addLayout(row(self.model_reload,self.model_info_btn,None,self.model_load,self.model_unload));return w

    def queue_page(self):
        w,v=self.page();v.addWidget(label(_ui('Задания сервера'),'section'));v.addWidget(label(_ui('Активные задания показаны первыми. Инженерный чат можно остановить здесь и продолжить из клиента владельца.'),'muted',True));self.job_filter=combo({'all':_ui('Все статусы'),**STATES});self.job_filter.currentIndexChanged.connect(self.render_jobs);self.job_search=W.QLineEdit();self.job_search.setPlaceholderText(_ui('Поиск по задаче, ID или событию…'));self.job_search.textChanged.connect(lambda _:self.job_filter_timer.start(160));v.addLayout(row(self.job_search,self.job_filter));self.job_table=table([_ui('Задание'),_ui('Владелец'),_ui('Режим'),_ui('Статус'),_ui('Приоритет'),_ui('Последнее событие')]);self.job_table.setColumnWidth(0,165);self.job_table.setColumnWidth(1,150);self.job_table.setColumnWidth(2,105);self.job_table.setColumnWidth(3,115);self.job_table.setColumnWidth(4,80);self.job_table.horizontalHeader().setSectionResizeMode(5,W.QHeaderView.ResizeMode.Stretch);self.job_table.selectionModel().selectionChanged.connect(self.enable_actions);self.job_table.doubleClicked.connect(lambda *_:self.job_details() if self.details_btn.isEnabled() else None);v.addWidget(self.job_table,1);self.details_btn=button(_ui('Подробнее'),self.job_details);self.pause_btn=button(_ui('Пауза'),lambda:self.job_action('pause'));self.resume_btn=button(_ui('Продолжить'),lambda:self.job_action('resume'));self.cancel_btn=button(_ui('Отменить'),lambda:self.job_action('cancel'),danger=True);v.addLayout(row(self.details_btn,None,self.pause_btn,self.resume_btn,self.cancel_btn));self.jobs_offset=0;self.jobs_pager=label(_ui('Первые 100 заданий'),'muted');self.jobs_prev=button(_ui('← Назад'),lambda:self.load_job_page(max(0,self.jobs_offset-100)));self.jobs_next=button(_ui('Далее →'),lambda:self.load_job_page(self.jobs_offset+100));self.jobs_prev.setEnabled(False);self.jobs_next.setEnabled(False);v.addLayout(row(self.jobs_prev,self.jobs_pager,self.jobs_next));return w

    def new_page(self):
        w,v=self.page(True);v.addWidget(label(_ui('Поставить задание'),'section'));v.addWidget(label(_ui('Операция передаётся существующему диспетчеру CPU/GPU. Используются пути на этом сервере.'),'muted',True));card,l=box();self.op=combo({k:OPS[k] for k in ('agent','script','image_create','image_edit','video_create','speech','clone_voice','transcribe','video_trim','video_voiceover')});self.jobmode=combo({'professional':'Professional','quality':'Media Quality','fast':'Media Fast'});self.priority=W.QSpinBox();self.priority.setRange(-5,5);self.priority.setValue(0);self.prompt=W.QPlainTextEdit();self.prompt.setPlaceholderText(_ui('Опишите задачу…'));self.prompt.setMinimumHeight(105);self.script=combo({});self.reference=W.QLineEdit();self.source=W.QLineEdit();self.other=W.QLineEdit();self.project=W.QLineEdit();self.job_width=W.QLineEdit();self.job_height=W.QLineEdit();self.frames=W.QSpinBox();self.frames.setRange(5,81);self.frames.setSingleStep(4);self.frames.setValue(81);self.seed=W.QLineEdit();self.start=W.QDoubleSpinBox();self.start.setRange(0,86400);self.duration=W.QDoubleSpinBox();self.duration.setRange(.1,86400);self.duration.setValue(5);self.personal=W.QCheckBox(_ui('Личное / исследовательское использование (если требуется лицензией модели)'));self.personal.setChecked(False)
        for field,directory in ((self.reference,False),(self.source,False),(self.other,False),(self.project,True)):
            action=field.addAction(icon('folder',self.p['muted']),W.QLineEdit.ActionPosition.TrailingPosition);action.setToolTip(_ui('Выбрать локальный каталог') if directory else _ui('Выбрать локальный файл'));action.triggered.connect(lambda checked=False,f=field,d=directory:self.browse(f,d))
        self.new_form=W.QFormLayout();self.new_form.setFieldGrowthPolicy(W.QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        for name,field in [(_ui('Операция'),self.op),(_ui('Режим'),self.jobmode),(_ui('Приоритет'),self.priority),(_ui('Задание / текст'),self.prompt),(_ui('Скрипт'),self.script),(_ui('Референс'),self.reference),(_ui('Исходный файл'),self.source),(_ui('Звуковая дорожка'),self.other),(_ui('Проект'),self.project),(_ui('Ширина (необязательно)'),self.job_width),(_ui('Высота (необязательно)'),self.job_height),(_ui('Кадры'),self.frames),(_ui('Seed (зерно, необязательно)'),self.seed),(_ui('Начало, сек'),self.start),(_ui('Длительность, сек'),self.duration),('',self.personal)]:self.new_form.addRow(name,field)
        self.video_resolution=W.QLineEdit();self.video_resolution.setPlaceholderText(_ui('1080 фото / 720 видео'));self.video_fps=W.QLineEdit();self.video_fps.setPlaceholderText('30');self.new_form.addRow(_ui('Разрешение выхода'),self.video_resolution);self.new_form.addRow(_ui('Частота выхода'),self.video_fps);l.addLayout(self.new_form);self.submit_btn=button(_ui('Добавить в очередь'),self.submit,True);l.addLayout(row(None,self.submit_btn));v.addWidget(card);v.addStretch(1);self.op.currentIndexChanged.connect(self.update_form);self.update_form();return w

    def history_page(self):
        w,v=self.page(True);v.addWidget(label(_ui('История нагрузки'),'section'));self.history_note=label(_ui('CPU, RAM, GPU, VRAM, KV cache, активные сессии и измеренные параметры inference.'),'muted',True);v.addWidget(self.history_note);self.chart=Chart();v.addWidget(self.chart,1);self.history_limit=combo({120:_ui('120 замеров'),600:_ui('600 замеров'),1440:_ui('1 440 замеров'),2880:_ui('2 880 замеров')});select(self.history_limit,600);self.history_refresh=button(_ui('Обновить историю'),self.load_history);self.history_limit.currentIndexChanged.connect(lambda _:self.load_history() if self.online else None);v.addLayout(row(self.history_limit,None,self.history_refresh));v.addWidget(label(_ui('Измеренные генерации по моделям'),'section'));self.stats_table=table([_ui('Модель'),_ui('Замеров'),_ui('Очередь'),_ui('Загрузка'),'Prompt','Prompt tok/s',_ui('Первый токен'),'Generation',_ui('Ток/с'),'Reasoning tok','Cached prompt',_ui('Ресурсы'),_ui('Ошибки')],numeric=(1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12));self.stats_table.horizontalHeader().setSectionResizeMode(0,W.QHeaderView.ResizeMode.Stretch);self.stats_table.horizontalHeader().setSectionResizeMode(11,W.QHeaderView.ResizeMode.Stretch);self.stats_table.setMinimumHeight(125);v.addWidget(self.stats_table);v.addWidget(label(_ui('Reasoning и prompt-cache показываются, только если backend передал эти значения. Ресурсы генерации: CPU/RAM/GPU/VRAM на ближайших периодических снимках до и после вызова; KV может отсутствовать, если backend его не раскрывает.'),'muted',True));return w

    def token_page(self):
        w,v=self.page();v.addWidget(label(_ui('Доступ клиентских устройств'),'section'));v.addWidget(label(_ui('Персональные токены и TOTP. Секреты показываются только при выпуске, ротации или подключении второго фактора. Однофакторный вход задаётся отдельно по ID устройства.'),'muted',True));self.device_note=label(_ui('Нет данных об устройствах.'),'muted',True);v.addWidget(self.device_note);self.device_table=table([_ui('Устройство'),_ui('Состояние токена'),_ui('Права API'),_ui('Истекает'),_ui('Последний вход'),_ui('Последняя активность')]);self.device_table.horizontalHeader().setSectionResizeMode(2,W.QHeaderView.ResizeMode.Stretch);self.device_table.selectionModel().selectionChanged.connect(self.enable_actions);v.addWidget(self.device_table,1);self.issue_btn=button(_ui('Создать токен'),self.issue,True);self.enroll_btn=button(_ui('Добавить TOTP'),self.enroll);self.reset_mfa_btn=button(_ui('Сброс TOTP'),self.reset_mfa);self.disable_mfa_btn=button(_ui('Отключить TOTP'),self.disable_mfa,danger=True);self.rotate_btn=button(_ui('Ротация'),self.rotate);self.revoke_btn=button(_ui('Отозвать'),self.revoke,danger=True);self.audit_btn=button(_ui('Журнал доступа'),self.audit);v.addLayout(row(self.issue_btn,self.enroll_btn,self.reset_mfa_btn,self.disable_mfa_btn));v.addLayout(row(button(_ui('Обновить список'),self.load_devices),self.audit_btn,self.rotate_btn,self.revoke_btn));return w

    def settings_page(self):
        w,v=self.page(True);v.addWidget(label(_ui('Конфигурация сервера'),'section'));self.settings_note=label(_ui('Изменения применяются при следующем запуске. Активная конфигурация не изменяется во время работы.'),'muted',True);v.addWidget(self.settings_note);tabs=W.QTabWidget();v.addWidget(tabs);self.sfields={};self.afields={};
        for title,fields in [(_ui('Сеть и доступ'), [('domain',_ui('Контур'),['RKT','external environment']),('listen_host',_ui('IP слушателя'),None),('port',_ui('Порт'),int),('local_api_url',_ui('Локальный API URL'),None),('tls_cert',_ui('TLS сертификат'),None),('tls_key',_ui('TLS ключ'),None),('allow_legacy_device_tokens',_ui('Разрешить legacy-токены'),bool),('single_factor_device_ids',_ui('ID устройств для однофакторного входа (через ;)'),None),('allow_remote_automation',_ui('Удалённый automation API'),bool),('session_seconds',_ui('Срок сессии, сек'),int),('roots',_ui('Корни проектов (через ;)'),None)]),(_ui('Диспетчеризация'),[('queue_limit',_ui('Размер очереди'),int),('history_samples',_ui('История, замеров'),int),('restore_pinned_after_queue',_ui('Восстанавливать закреплённые модели'),bool),('professional_scheduler',_ui('Планировщик'),bool),('media_enabled',_ui('Мультимедиа включено'),bool),('media_upload_mib',_ui('Лимит вложений, МиБ'),int),('local_openai_gateway',_ui('Локальный inference API'),bool),('local_openai_port',_ui('Inference порт (loopback)'),int)])]:
            t=W.QWidget();f=W.QFormLayout(t);f.setContentsMargins(18,18,18,18);f.setVerticalSpacing(10)
            for k,name,typ in fields:self.sfields[k]=self.field(f,name,typ)
            tabs.addTab(t,title)
        t=W.QWidget();f=W.QFormLayout(t);f.setContentsMargins(18,18,18,18);f.setVerticalSpacing(10)
        for k,name,typ in [('kind',_ui('Движок LLM'),['ollama','openai']),('url','Backend URL',None),('model',_ui('Имя модели'),None),('temperature',_ui('Температура генерации'),float),('vision',_ui('Анализ изображений'),bool),('resource_lane',_ui('Ресурс inference'),['cpu','gpu']),('parallel_sessions',_ui('Параллельные inference-сессии (1–4)'),int),('context',_ui('Контекст'),int),('steps',_ui('Шаги'),int),('seconds',_ui('Бюджет, сек'),int),('gpu_wait',_ui('Ожидание GPU, сек'),int),('router','llama.cpp router',bool),('comfy_url','ComfyUI URL',None),('tts_device',_ui('TTS устройство'),['cpu','cuda']),('tts_persistent',_ui('Резидентный TTS (CPU)'),bool),('tts_cpu_threads',_ui('Потоки TTS CPU'),int),('allow_research_models',_ui('Research-модели (лицензия)'),bool)]:self.afields[k]=self.field(f,name,typ)
        tabs.addTab(t,_ui('LLM и мультимедиа'));self.settings_scroll=w;self.settings_tabs=tabs;self.save_btn=button(_ui('Сохранить для следующего запуска'),self.save_settings,True);self.save_btn.setEnabled(False);self.reload_settings_btn=button(_ui('Перечитать настройки'),self.load_settings);v.addLayout(row(self.reload_settings_btn,None,self.save_btn));v.addWidget(button(_ui('Реестр профессиональных инструментов'),self.professional_registry));v.addStretch(1);return w

    def professional_registry(self):
        try:
            import os
            from rkt_qt.registry_dialog import show
            p=Path(os.environ.get('RKT_PRO_CONFIG',str(Path.home()/'.rkt-ai'/'professional.json'))).expanduser()
            chosen=W.QFileDialog.getSaveFileName(self,_ui('Реестр на исполняющем хосте'),str(p),'JSON (*.json)')[0]
            if chosen:show(self,chosen)
        except Exception as e:self.notify(str(e))

    def permission_policies(self):
        from .settings_ui import permission_policy_path
        from .service import atomic
        from integration.permission_engine import load_policy_bundle,validate_bundle
        from rkt_qt.permission_dialog import show
        path=permission_policy_path(self.root)
        current=load_policy_bundle(path)
        def save(data):
            if load_policy_bundle(path)!=current:raise ValueError(_ui('Политики изменились; откройте редактор заново'))
            atomic(path,validate_bundle(data))
        show(self,current,validate_bundle,save)

    @staticmethod
    def field(form,name,typ):
        if typ is bool:w=W.QCheckBox()
        elif typ is float:w=W.QDoubleSpinBox();w.setRange(0,2);w.setDecimals(2);w.setSingleStep(.05)
        elif isinstance(typ,list):w=combo({x:x for x in typ})
        else:
            w=W.QLineEdit()
            if typ is int:w.setValidator(G.QIntValidator(0,2147483647,w))
        w.setAccessibleName(name)
        form.setRowWrapPolicy(W.QFormLayout.RowWrapPolicy.WrapLongRows)
        caption=label(name)
        caption.setBuddy(w)
        if typ is int:
            w.setMaximumWidth(max(180,w.fontMetrics().horizontalAdvance('0000000000')+42))
            w.setMinimumHeight(w.sizeHint().height())
            group=W.QVBoxLayout()
            group.setSpacing(SPACING['xs'])
            group.addWidget(w)
            w.validation=label('')
            w.validation.setProperty('health','bad')
            w.validation.hide()
            group.addWidget(w.validation)
            w.textChanged.connect(lambda *_:w.validation.hide())
            form.addRow(caption,group)
        else:
            form.addRow(caption,w)
        return w,typ

    def service_page(self):
        w,v=self.page(True);c,l=box();l.addWidget(label(_ui('Жизненный цикл службы'),'section'));self.lifecycle_note=label(_ui('Нет данных'),'muted',True);l.addWidget(self.lifecycle_note);self.drain_btn=button(_ui('Приостановить приём задач'),lambda:self.lifecycle('drain'));self.undrain_btn=button(_ui('Возобновить приём'),lambda:self.lifecycle('undrain'));self.shutdown_btn=button(_ui('Остановить после Drain'),lambda:self.lifecycle('shutdown'),danger=True);l.addLayout(row(self.drain_btn,self.undrain_btn));l.addLayout(row(self.shutdown_btn,None));l.addWidget(label(_ui('Drain сохраняет очередь и позволяет активным операциям завершиться. Закрытие GUI не останавливает API.'),'muted',True))
        if os.name=='nt':
            self.start_btn=button(_ui('Запустить службу'),lambda:self.manage('Start'));self.restart_btn=button(_ui('Штатный перезапуск'),lambda:self.manage('Restart'));l.addLayout(row(self.start_btn,self.restart_btn));l.addLayout(row(button(_ui('Автозапуск GUI: включить'),lambda:self.autostart(True)),button(_ui('Выключить'),lambda:self.autostart(False))))
        v.addWidget(c);c,l=box();l.addWidget(label(_ui('API и интеграции'),'section'));self.api_note=label(_ui('Локальный API · Bearer token\n/v1/status  ·  /v1/jobs  ·  /v1/models\n/v1/openapi.json\nТокен хранится в runtime/api.token.'),'muted',True);self.api_note.setTextInteractionFlags(C.Qt.TextInteractionFlag.TextSelectableByMouse);l.addWidget(self.api_note);l.addLayout(row(button('OpenAPI',self.openapi),button(_ui('Папка сервера'),lambda:self.open_path(self.root)),button(_ui('Папка журналов'),lambda:self.open_path(self.root/'runtime'))));v.addWidget(c);v.addStretch(1);return w

    def diagnostics_page(self):
        w,v=self.page(True);self.diagnostic_note=label(_ui('Проверка локальных backend и процессов. Нет данных API.'),'muted',True);v.addWidget(self.diagnostic_note)
        v.addWidget(label(_ui('Состояние компонентов'),'section'));self.backend_table=table([_ui('Компонент'),_ui('Состояние'),_ui('Диагностика')]);self.backend_table.horizontalHeader().setSectionResizeMode(2,W.QHeaderView.ResizeMode.Stretch);self.backend_table.setMinimumHeight(155);v.addWidget(self.backend_table,1)
        v.addWidget(label(_ui('Все видеокарты'),'section'));self.gpu_table=table(['GPU',_ui('Модель'),_ui('Загрузка'),_ui('VRAM занято'),_ui('VRAM всего'),_ui('Температура'),_ui('Мощность')],numeric=(2, 3, 4, 5, 6));self.gpu_table.horizontalHeader().setSectionResizeMode(1,W.QHeaderView.ResizeMode.Stretch);self.gpu_table.setMinimumHeight(95);v.addWidget(self.gpu_table,1)
        v.addWidget(label(_ui('Процессы на этом компьютере'),'section'));self.process_table=table(['Backend','PID',_ui('Процесс'),'CPU','RAM (RSS)',_ui('Запущен')],numeric=(3, 4));self.process_table.horizontalHeader().setSectionResizeMode(2,W.QHeaderView.ResizeMode.Stretch);self.process_table.setMinimumHeight(160);v.addWidget(self.process_table,2)
        self.process_note=label(_ui('CPU процесса: 100% на одно логическое ядро; первый замер не показывает скорость. RSS не равен эксклюзивно занятой памяти.'),'muted',True);self.process_refresh=button(_ui('Обновить процессы'),self.load_processes);self.readiness_btn=button(_ui('Проверить компоненты'),self.readiness);v.addWidget(self.process_note);v.addLayout(row(self.readiness_btn,None,self.process_refresh));return w

    def readiness(self):
        def work():
            exe=Path(sys.executable);exe=exe.with_name('python.exe') if exe.name.lower()=='pythonw.exe' and exe.with_name('python.exe').is_file() else exe
            result=subprocess.run([str(exe),'-m','rkt_control.preflight'],cwd=str(self.root),capture_output=True,timeout=180,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if result.returncode:raise RuntimeError(result.stderr.decode(errors='replace')[-3000:] or _ui('Проверка компонентов завершилась ошибкой'))
            return json.loads(result.stdout.decode('utf-8-sig'))
        def done(data):
            dialog=W.QDialog(self);dialog.setWindowTitle(_ui('Готовность компонентов'));dialog.resize(900,600);layout=W.QVBoxLayout(dialog);layout.addWidget(label(_ui('Проверка конфигурации и доступности. Генерация не запускалась.'),'muted',True));view=table([_ui('Компонент'),_ui('Результат'),_ui('Подробности')]);view.horizontalHeader().setSectionResizeMode(2,W.QHeaderView.ResizeMode.Stretch);layout.addWidget(view,1)
            fill(view,[(i,[str(x.get('name')), _ui('Готов') if x.get('state')=='ok' else _ui('Требует внимания'), str(x.get('detail',''))]) for i,x in enumerate(data.get('checks',[]))]);layout.addLayout(row(button(_ui('Копировать отчёт'),lambda:W.QApplication.clipboard().setText(json.dumps(data,ensure_ascii=False,indent=2))),None,button(_ui('Закрыть'),dialog.accept)));dialog.exec()
        self.dispatch('readiness',work,done)

    def render_diagnostics(self,d):
        service=d.get('service') or {};uptime=number(d.get('uptime_seconds'));age=number(d.get('sampled_at'))
        text_if_changed(self.diagnostic_note,(_ui('PID службы: ') + f'{service.get('pid', '—')}' + ' · API ' + f'{service.get('version', '—')}' + _ui(' · время работы ОС: ') + f'{fmt(uptime / 3600 if uptime is not None else None, ' ч', 1)}' + _ui(' · замер: ') + f'{date(age)}'))
        fill(self.backend_table,service_rows(d));gpu=[]
        for i,g in enumerate(d.get('gpu') or []):
            gpu.append((i,[i,g.get('name','—'),fmt(g.get('utilization'),'%'),fmt(g.get('used_mib'),_ui(' МиБ')),fmt(g.get('total_mib'),_ui(' МиБ')),fmt(g.get('temperature'),' °C'),fmt(g.get('power_w'),_ui(' Вт'))]))
        fill(self.gpu_table,gpu)

    def load_processes(self):
        self.last_process_poll=time.monotonic()
        if self.online:self.render_diagnostics(self.snapshot)
        def done(rows):
            fill(self.process_table,rows)
            text_if_changed(self.process_note,(_ui('Найдено: ') + f'{len(rows)}' + _ui(' · CPU: 100% на одно логическое ядро · RAM: RSS · процессы классифицированы локально по имени и аргументам запуска.')))
        self.dispatch('processes',self.process_sampler.sample,done,lambda e:text_if_changed(self.process_note,_ui('Не удалось получить процессы: ')+e))

    def logs_page(self):
        w,v=self.page();v.addWidget(label(_ui('Журнал вычислительной службы'),'section'));self.log_note=label(_ui('Локальные журналы stdout/stderr. Полные файлы остаются на диске.'),'muted',True);v.addWidget(self.log_note)
        self.log_source=combo({'service.err.log':_ui('Ошибки службы'),'service.out.log':_ui('Вывод службы')});self.log_filter=W.QLineEdit();self.log_filter.setPlaceholderText(_ui('Фильтр по тексту…'));self.log_follow=W.QCheckBox(_ui('Обновлять автоматически'));self.log_follow.setChecked(True);self.log_refresh=button(_ui('Обновить'),self.load_log);v.addLayout(row(self.log_source,self.log_filter,self.log_refresh));v.addWidget(self.log_follow)
        self.log_text=W.QPlainTextEdit();self.log_text.setReadOnly(True);self.log_text.setMaximumBlockCount(4000);self.log_text.setLineWrapMode(W.QPlainTextEdit.LineWrapMode.NoWrap);self.log_text.setFont(G.QFontDatabase.systemFont(G.QFontDatabase.SystemFont.FixedFont));v.addWidget(self.log_text,1)
        self.log_raw='';self.log_display='';self.log_filter.textChanged.connect(self.render_log);self.log_source.currentIndexChanged.connect(lambda _:self.load_log());v.addLayout(row(button(_ui('Копировать видимый текст'),lambda:W.QApplication.clipboard().setText(self.log_text.toPlainText())),None,button(_ui('Открыть папку журналов'),lambda:self.open_path(self.root/'runtime'))));return w

    def render_log(self,*_):
        query=self.log_filter.text().casefold();lines=self.log_raw.splitlines();filtered=[line for line in lines if query in line.casefold()] if query else lines
        text='\n'.join(filtered[-4000:])
        if self.log_display==text:return
        bar=self.log_text.verticalScrollBar();pos=bar.value();at_end=pos>=bar.maximum()-2
        if self.log_display and text.startswith(self.log_display+'\n'):
            self.log_text.appendPlainText(text[len(self.log_display)+1:])
        else:self.log_text.setPlainText(text)
        self.log_display=text;bar.setValue(bar.maximum() if at_end else pos)
        text_if_changed(self.log_note,(_ui('Показано строк: ') + f'{min(len(filtered), 4000)}' + ' / ' + f'{len(lines)}' + _ui(' · конец локального журнала (до 256 КиБ).')))

    def load_log(self):
        self.last_log_poll=time.monotonic();name=self.log_source.currentData()
        def done(text):
            if self.log_source.currentData()!=name:
                self.load_log();return
            self.log_raw=text;self.render_log()
        self.dispatch('log',lambda:tail_log(self.root,name),done,lambda e:text_if_changed(self.log_note,_ui('Ошибка чтения журнала: ')+e))

    def follow_system_theme(self):
        if self.theme=='System':self.apply_theme()

    def apply_theme(self):
        self.p=palette(self.theme,self.accent);style(W.QApplication.instance(),self.p,self.fontsize);self.overview_chart.p=self.p;self.overview_chart.update();self.chart.p=self.p;self.chart.update();self.reflow_metrics()
        for i,name in enumerate(NAV_ICONS):self.nav_model.item(i).setIcon(icon(name,self.p['muted']))

    def appearance(self):
        d=W.QDialog(self);d.setWindowTitle(_ui('Оформление'));f=W.QFormLayout(d);theme=combo({'Dark':_ui('Тёмная'),'Light':_ui('Светлая'),'System':_ui('Как в системе')});select(theme,self.theme);accent=combo(ACCENT_LABELS);select(accent,self.accent);sz=W.QSpinBox();sz.setRange(9,14);sz.setValue(self.fontsize);f.addRow(_ui('Тема'),theme);f.addRow(_ui('Акцент'),accent);f.addRow(_ui('Шрифт, pt'),sz);b=W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Ok|W.QDialogButtonBox.StandardButton.Cancel);b.accepted.connect(d.accept);b.rejected.connect(d.reject);f.addRow(b)
        if d.exec():
            self.theme=theme.currentData();self.accent=accent.currentData();self.fontsize=sz.value();self.settings.setValue('theme',self.theme);self.settings.setValue('accent',self.accent);self.settings.setValue('fontSize',self.fontsize);self.apply_theme()

    def notify(self,msg):
        text_if_changed(self.footer,str(msg)[:220]);self.footer.setToolTip(str(msg))

    def record_error(self,err):
        from .git_ui import redact
        self.last_error=redact(str(err)).strip()
        self.error_btn.setEnabled(bool(self.last_error))

    def error(self,err,modal=False):
        self.record_error(err)
        self.notify(_ui('Ошибка: ')+error_summary(self.last_error))
        if modal:error_dialog(self,'RKT AI Server',self.last_error)

    def dispatch(self,key,fn,done=None,onerror=None):
        if key in self.pending or self.quitting:return False
        self.pending.add(key);self.callbacks[key]=(done,onerror)
        if not self.runner.submit(key,fn):
            self.pending.discard(key);self.callbacks.pop(key,None);return False
        self.enable_actions();return True

    @C.Slot(object)
    def consume(self,result):
        key,ok,value=result;self.pending.discard(key);done,fail=self.callbacks.pop(key,(None,None))
        if self.quitting:return
        try:
            if ok:
                if done:done(value)
            elif fail:fail(value)
            else:self.error(value,True)
        except Exception as e:self.error(e,True)
        finally:self.enable_actions()

    def navigate(self,i):
        if i<0:return
        self.stack.setCurrentIndex(i);self.heading.setText(self.pages[i][0]);self.refresh_page(i)

    def refresh_page(self,i):
        if i==0 and self.online:self.fetch_load()
        elif i==1:self.load_models()
        elif i==2:self.load_job_page(self.jobs_offset)
        elif i==4:self.load_history()
        elif i==5:self.load_devices()
        elif i==6 and not self.settings_loaded:self.load_settings()
        elif i==8:self.load_processes()
        elif i==9:self.load_log()

    def refresh(self):
        self.poll();self.refresh_page(self.stack.currentIndex())

    def poll(self):
        self.dispatch('poll',lambda:self.api('/v1/status',timeout=12),self.update_status,self.offline)
        if not self.isVisible():return
        now=time.monotonic();page=self.stack.currentIndex()
        if page==0 and self.online and now-getattr(self,'last_load',0)>=30:self.fetch_load()
        if page==2 and self.online:self.load_job_page(self.jobs_offset)
        if page==4 and self.online and now-self.last_history_poll>=15:self.load_history()
        if page==8 and now-self.last_process_poll>=6:self.load_processes()
        if page==9 and self.log_follow.isChecked() and now-self.last_log_poll>=5:self.load_log()

    def health(self,w,txt,kind):
        text_if_changed(w,txt)
        if w.property('health')!=kind:w.setProperty('health',kind);w.style().unpolish(w);w.style().polish(w)

    def offline(self,err):
        self.overview_chart.set_samples([])
        self.period_note.setText(_ui('Нет связи'));self.period_note.setToolTip('')
        for value in [*self.component_values,self.supervisor_state]:self.health(value,_ui('Нет данных'),'muted')
        self.queue_preview.hide();fill(self.queue_preview,[])
        self.queue_empty.setText(_ui('Нет соединения'));self.queue_empty.show()
        was=self.online;self.online=False;self.snapshot={};self.health(self.connection,_ui('Нет соединения'),'bad');self.health(self.side_status,_ui('API недоступен'),'bad');text_if_changed(self.host_info,_ui('Соединение с локальным API потеряно. Повторный опрос автоматически.'));self.runtime_label.setText(_ui('Фактическая резидентность неизвестна'));self.lifecycle_note.setText(_ui('Нет актуальных данных службы'));self.model_note.setText(_ui('Нет соединения. Каталог может содержать устаревшие данные.'));self.history_note.setText(_ui('Нет соединения. Показаны последние полученные замеры.'));
        for val,sub,bar in self.metric_widgets:val.setText('—');sub.setText(_ui('Нет данных'));bar.reset();bar.setAccessibleDescription(_ui('Нет данных'))
        self.diagnostic_note.setText(_ui('API недоступен. Таблица процессов относится к локальному компьютеру.'));fill(self.backend_table,[]);fill(self.gpu_table,[]);self.job_stats_label.setText(_ui('Нет актуальных данных очереди'));self.record_error(err)
        self.notify((_ui('Соединение потеряно. ') if was else _ui('API недоступен. '))+_ui('Повторный опрос автоматически. Подробности: «Последняя ошибка».'))
        self.enable_actions()

    def update_status(self,d):
        was=self.online;self.online=True;self.snapshot=d;self.health(self.side_status,_ui('● API работает'),'ok');g=(d.get('gpu') or [{}])[0];r=d.get('ram') or {};cpu=d.get('cpu') or {};llm=d.get('llm') or {};comfy=d.get('comfy') or {};lc=d.get('lifecycle') or {};profile=d.get('profile') or {};generation=(d.get('generation') or {}).get('last') or {};names=[str(x.get('name',x.get('id',x.get('model','?')))) for x in llm.get('resident',[]) if isinstance(x,dict)]
        sampled=d.get('sampled_at'); age=max(0,time.time()-sampled) if isinstance(sampled,(int,float)) else None
        text_if_changed(self.host_info,f"{d.get('server') or socket.gethostname()}  ·  {d.get('domain') or '—'}  ·  {g.get('name','GPU не обнаружен')}" + ((_ui(' · замер ') + f'{int(age)}' + _ui(' с назад')) if age is not None else ''))
        if lc.get('storage_fault') or False in (lc.get('workers') or {}).values():
            self.health(self.connection,_ui('Сбой очереди'),'bad')
            self.connection.setToolTip(_ui('Ошибка хранилища или остановлен обработчик очереди'))
        elif d.get('error'):self.health(self.connection,_ui('Ошибка телеметрии'),'warn');self.connection.setToolTip(str(d['error']))
        elif age is not None and age>30:self.health(self.connection,_ui('Устаревший замер'),'warn');self.connection.setToolTip((_ui('Возраст последнего замера: ') + f'{int(age)}' + _ui(' с')))
        else:self.health(self.connection,_ui('● Подключено'),'ok');self.connection.setToolTip(_ui('Локальный API доступен'))
        stats=d.get('job_stats') or {}; text_if_changed(self.job_stats_label,(_ui('Завершено: ') + f'{stats.get('finished', '—')}' + _ui(' · ошибок: ') + f'{stats.get('failed', '—')}' + _ui(' · среднее ожидание: ') + f'{fmt(stats.get('avg_queue_seconds'), ' с', 1)}' + _ui(' · выполнение: ') + f'{fmt(stats.get('avg_run_seconds'), ' с', 1)}'))
        if self.stack.currentIndex()==8 or not was:self.render_diagnostics(d)
        vals=metric_values(d);subs=[(_ui('Логических ядер: ') + f'{cpu.get('logical', '—')}'),(f'{fmt(r.get('used_mib'))}' + ' / ' + f'{fmt(r.get('total_mib'))}' + _ui(' МиБ')),f"{fmt(g.get('temperature'),' °C')}  ·  {fmt(g.get('power_w'),' Вт')}",(f'{fmt(g.get('used_mib'))}' + ' / ' + f'{fmt(g.get('total_mib'))}' + _ui(' МиБ')),str(generation.get('model') or _ui('Последняя генерация'))+' · '+date(generation.get('at')),(_ui('В очереди: ') + f'{lc.get('queued', '—')}' + _ui('  ·  Прямые запросы: ') + f'{lc.get('direct_requests', '—')}')]
        for i,(val,sub,bar) in enumerate(self.metric_widgets):
            n=vals[i] if i<5 else lc.get('active_jobs');text_if_changed(val,fmt(n,'%' if i<4 else _ui(' ток/с') if i==4 else '',1 if i==4 else 0));text_if_changed(sub,subs[i])
            if number(n) is None:
                bar.reset()
                bar.setAccessibleDescription(_ui('Нет данных'))
            else:
                bar.setValue(int(max(0,min(100,number(n)))))
                bar.setAccessibleDescription(val.text())
        def availability(component):
            if component.get('ok') is None:return _ui('нет данных')
            return _ui('доступен') if component['ok'] else _ui('недоступен')
        text_if_changed(self.runtime_label,_ui('Профиль: ')+PROFILES.get(profile.get('profile'),'—')+'\nLLM: '+availability(llm)+' · '+str(llm.get('model') or '—')+_ui('\nВ памяти: ')+(', '.join(names) if names else _ui('нет подтверждённых моделей'))+'\nComfyUI: '+availability(comfy)+_ui(' · очередь ')+str(comfy.get('running','—'))+'/'+str(comfy.get('pending','—')))
        if profile and not self.initialized:
            select(self.profile,profile.get('profile'));select(self.target,profile.get('target','image'));self.restore.setChecked(bool(profile.get('restore',True)));self.warm.setChecked(bool(profile.get('warm',True)));self.initialized=True
        text_if_changed(self.lifecycle_note,(_ui('Приём задач приостановлен (Drain)') if lc.get('draining') else _ui('Приём задач открыт'))+(_ui('\nАктивные: ') + f'{lc.get('active_jobs', '—')}' + _ui('  ·  Прямые запросы: ') + f'{lc.get('direct_requests', '—')}' + _ui('  ·  В очереди: ') + f'{lc.get('queued', '—')}'))
        # Status may seed the table, but it is redacted. Preserve operator-only
        # fields already learned from /v1/jobs?all=1 and refresh that page normally.
        jobs={j['id']:j for j in d.get('jobs',[]) if isinstance(j,dict) and 'id' in j}
        if not was and self.stack.currentIndex()==0:self.fetch_load()
        workers=lc.get('workers') or {}
        def worker_health(prefix):
            flags=[v for k,v in workers.items() if k.lower().startswith(prefix)]
            return all(flags) if flags else None
        for widget,flag in zip(self.component_values,(llm.get('ok'),comfy.get('ok'),worker_health('cpu'),worker_health('gpu'))):
            self.health(widget,_ui('В норме') if flag else _ui('Сбой') if flag is False else _ui('Нет данных'),'ok' if flag else 'bad' if flag is False else 'muted')
        self.component_values[0].setToolTip(str(llm.get('model') or ''))
        active=[(key,[OPS.get(j.get('operation'),j.get('operation','—')),PROFILES.get(j.get('mode'),j.get('mode','—')),STATES.get(j.get('state'),j.get('state','—')),j.get('priority','—')]) for key,j in jobs.items() if j.get('state') in ('running','queued','stop_requested','paused')]
        fill(self.queue_preview,active[:4])
        self.queue_preview.setVisible(bool(active))
        self.queue_empty.setVisible(not active)
        self.queue_empty.setText(_ui('Нет активных заданий') if not lc.get('queued') and not lc.get('active_jobs') and 'jobs' in d else _ui('Список заданий недоступен'))
        if self.jobs_offset==0 and jobs!=self.jobs:
            for ident,job in jobs.items():
                previous=self.jobs.get(ident,{})
                for key in ('owner','resumable','pause_requested'):
                    if key in previous:job[key]=previous[key]
            self.jobs=jobs;self.render_jobs()
        prev=self.script.currentData();scripts=list(d.get('scripts',[]));
        if [self.script.itemData(i) for i in range(self.script.count())]!=scripts:
            self.script.clear()
            for k in scripts:self.script.addItem(k,k)
            select(self.script,prev)
        signature=(tuple((j['id'],j['state']) for j in self.jobs.values() if j.get('operation') in ('model','profile')),tuple(names),tuple(profile.get('pins') or []))
        if self.isVisible() and self.stack.currentIndex()==1 and (not was or signature!=self.model_signature or time.monotonic()-self.last_model_poll>30):self.load_models()
        elif self.isVisible() and self.stack.currentIndex()==4 and not was:self.load_history()
        self.model_signature=signature
        message=(_ui('Соединение установлено. Данные обновлены.') if self.connection.property('health')=='ok'
                 else _ui('API доступен. ')+self.connection.text()+'.')
        if not was or self.footer.text()==getattr(self,'_connection_notice',None):
            self.notify(message)
        self._connection_notice=message
        self.enable_actions()

    def enable_actions(self,*_):
        # Called on every result/selection; status polls never disable unrelated local forms.
        if not hasattr(self,'save_btn') or not hasattr(self,'drain_btn'):return
        online=self.online;lc=self.snapshot.get('lifecycle',{});drain=bool(lc.get('draining'));mutating='service' in self.pending or any(k.startswith('mut:') for k in self.pending);allowed=online and not drain and not mutating
        controllable=selected(self.model_table) in self.models and self.models[selected(self.model_table)].get('backend') not in ('comfy','supervisor')
        self.apply_btn.setEnabled(allowed);self.submit_btn.setEnabled(allowed);self.model_load.setEnabled(allowed and controllable);self.model_unload.setEnabled(allowed and controllable);self.model_reload.setEnabled(online and 'models' not in self.pending);self.model_info_btn.setEnabled(online and selected(self.model_table) in self.models and 'model-details' not in self.pending);self.history_refresh.setEnabled(online and 'history' not in self.pending)
        perms=job_permissions(self.jobs.get(selected(self.job_table),{}),online,mutating);perms['resume']=perms['resume'] and not drain
        for b,k in [(self.details_btn,'details'),(self.pause_btn,'pause'),(self.resume_btn,'resume'),(self.cancel_btn,'cancel')]:b.setEnabled(perms[k])
        lifecycle_busy=mutating or 'service' in self.pending;self.drain_btn.setEnabled(online and not drain and not lifecycle_busy);self.undrain_btn.setEnabled(online and drain and not lifecycle_busy);self.shutdown_btn.setEnabled(online and drain and lc.get('active_jobs')==0 and lc.get('direct_requests')==0 and not lifecycle_busy)
        if hasattr(self,'start_btn'):self.start_btn.setEnabled(not online and not lifecycle_busy);self.restart_btn.setEnabled(online and not lifecycle_busy)
        token_busy='devices' in self.pending or 'token' in self.pending;item=self.devices_data.get(selected(self.device_table));self.issue_btn.setEnabled(not token_busy);self.audit_btn.setEnabled(not token_busy);self.enroll_btn.setEnabled(bool(item and not item[2] and not item[3] and not item[4]) and not token_busy);self.reset_mfa_btn.setEnabled(bool(item and not item[2] and item[3] and not item[4]) and not token_busy);allowed_single_factor=self.allow_legacy_device_tokens or bool(item and item[0] in self.single_factor_device_ids);self.disable_mfa_btn.setEnabled(bool(item and not item[2] and item[3] and not item[4] and allowed_single_factor) and not token_busy);self.rotate_btn.setEnabled(bool(item and not item[2] and not item[4]) and not token_busy);self.revoke_btn.setEnabled(bool(item and not item[2]) and not token_busy)
        if hasattr(self,'reload_settings_btn'):
            self.reload_settings_btn.setEnabled('settings' not in self.pending and 'save-settings' not in self.pending)
            self.save_btn.setEnabled(self.settings_loaded and 'settings' not in self.pending and 'save-settings' not in self.pending)
        self.refresh_btn.setEnabled('poll' not in self.pending)
        active=self.pending-{'poll'};self.busy.setVisible(bool(active));text_if_changed(self.busy_label,_ui('Выполняется запрос…') if active else '')
        if self.tray is not None:
            for action in self.tray_actions:action.setEnabled(allowed)
        if hasattr(self,'process_refresh'):self.process_refresh.setEnabled('processes' not in self.pending);self.readiness_btn.setEnabled('readiness' not in self.pending)
        if hasattr(self,'log_refresh'):self.log_refresh.setEnabled('log' not in self.pending)

    def mutate(self,path,body,callback=None):
        if not self.online or 'service' in self.pending or any(k.startswith('mut:') for k in self.pending):return
        def done(d):
            self.notify(_ui('Принято сервером')+(' · '+str(d.get('id'))[:12] if d.get('id') else ''));self.poll()
            if callback:callback(d)
        self.dispatch('mut:api',lambda:self.api(path,body,timeout=30),done,lambda e:(self.error(e,True),self.poll()))

    def apply_profile(self):
        self.mutate('/v1/profile',{'profile':self.profile.currentData(),'target':self.target.currentData(),'warm':self.warm.isChecked(),'restore':self.restore.isChecked()})

    def render_models(self,*_):
        if not hasattr(self,'model_table'):return
        query=self.model_search.text().casefold();rows=[]
        for ident,m in self.models.items():
            if query not in ident.casefold():continue
            b=number(m.get('vram_bytes'));v='—' if b is None else fmt(b/2**20);resident=m.get('resident');rows.append((ident,[ident,str(m.get('backend','—'))+(' · '+str(m['quantization']) if m.get('quantization') else ''),_ui('Да') if resident is True else _ui('Нет') if resident is False else _ui('Неизвестно'),v,_ui('Да') if m.get('configured') else '—',_ui('Да') if m.get('pinned') else '—']))
        fill(self.model_table,rows);self.enable_actions()

    def load_models(self,details=False):
        self.last_model_poll=time.monotonic()
        def done(d):
            self.models={m['id']:m for m in d.get('models',[]) if m.get('id')};self.model_note.setText(_ui('Основная модель: ')+str(d.get('configured','—'))+_ui(' · контекст ')+str(d.get('context','—')));self.render_models()
        self.dispatch('models',lambda:self.api('/v1/models?details=1',timeout=120),done,lambda e:text_if_changed(self.model_note,_ui('Не удалось получить каталог: ')+str(e)))

    def model_details(self):
        name=selected(self.model_table)
        if name not in self.models:return
        def done(d):
            info=next((m for m in d.get('models',[]) if m.get('id')==name),None)
            if info is None:self.error(_ui('Модель больше не присутствует в каталоге'),True);return
            self.text_dialog(_ui('Свойства · ')+name,json.dumps(info,ensure_ascii=False,indent=2))
        self.dispatch('model-details',lambda:self.api('/v1/models?details=1',timeout=120),done)

    def model_action(self,action):
        name=selected(self.model_table)
        if name in self.models:self.mutate('/v1/models',{'model':name,'action':action},lambda _:self.load_models())

    def load_job_page(self,offset=0):
        def done(data):
            if 'jobs' not in data:return  # older servers: keep status view
            self.jobs_offset=offset;self.jobs={j['id']:j for j in data['jobs']};self.render_jobs();total=data.get('total',len(self.jobs));self.jobs_pager.setText((f'{(offset + 1 if total else 0)}' + '–' + f'{offset + len(self.jobs)}' + _ui(' из ') + f'{total}'));self.jobs_prev.setEnabled(offset>0);self.jobs_next.setEnabled(data.get('next_offset') is not None)
        self.dispatch('jobs-page',lambda:self.api('/v1/jobs?all=1&limit=100&offset='+str(offset)),done)
    def render_jobs(self,*_):
        if not hasattr(self,'job_table'):return
        q=self.job_search.text().casefold();state=self.job_filter.currentData();rows=[]
        for ident,j in self.jobs.items():
            cells=[OPS.get(j['operation'],j['operation']),str(j.get('owner') or _ui('неизвестен')),PROFILES.get(j.get('mode'),j.get('mode','—')),STATES.get(j['state'],j['state']),j.get('priority',0),str(j.get('error') or j.get('progress') or '—')]
            if state not in ('all',j['state']) or q not in (' '.join(map(str,cells))+' '+ident).casefold():continue
            rows.append((ident,cells))
        fill(self.job_table,rows);self.enable_actions()

    def job_action(self,action):
        ident=selected(self.job_table)
        if ident and job_permissions(self.jobs.get(ident,{}),self.online,False).get(action):self.mutate('/v1/operator/jobs/'+ident+'/'+action,{})

    def text_dialog(self,title,text):
        d=W.QDialog(self);d.setWindowTitle(title);d.resize(850,570);v=W.QVBoxLayout(d);t=W.QPlainTextEdit();t.setReadOnly(True);t.setPlainText(str(text));t.setLineWrapMode(W.QPlainTextEdit.LineWrapMode.WidgetWidth);v.addWidget(t,1);v.addLayout(row(button(_ui('Копировать'),lambda:W.QApplication.clipboard().setText(t.toPlainText())),None,button(_ui('Закрыть'),d.accept)));d.exec()

    def job_details(self):
        ident=selected(self.job_table)
        if ident:self.dispatch('details',lambda:self.api('/v1/operator/jobs/'+ident),lambda d:self.text_dialog(_ui('Задание · ')+ident[:12],json.dumps(d,ensure_ascii=False,indent=2)))

    def browse(self,field,directory):
        if directory:value=W.QFileDialog.getExistingDirectory(self,_ui('Выберите проект'),field.text())
        else:value,_=W.QFileDialog.getOpenFileName(self,_ui('Выберите локальный файл'),field.text())
        if value:field.setText(value)

    def update_form(self,*_):
        op=self.op.currentData();visible={self.op,self.jobmode,self.priority}
        if op=='script':visible.add(self.script)
        if op in ('agent','image_create','image_edit','video_create','speech','clone_voice'):visible.add(self.prompt)
        if op=='agent':visible.add(self.project)
        if op in ('image_edit','video_create','clone_voice'):visible.add(self.reference)
        if op in ('transcribe','video_trim','video_voiceover'):visible.add(self.source)
        if op=='video_voiceover':visible.add(self.other)
        if op=='video_trim':visible.update((self.start,self.duration))
        if op in ('image_create','image_edit','video_create'):visible.update((self.job_width,self.job_height,self.seed,self.video_resolution))
        if op=='video_create':visible.update((self.frames,self.video_resolution,self.video_fps));select(self.jobmode,'fast')
        if op in ('image_create','image_edit','agent'):visible.add(self.personal)
        for i in range(self.new_form.rowCount()):
            item=self.new_form.itemAt(i,W.QFormLayout.ItemRole.FieldRole);field=item.widget() if item else None
            if field:
                field.setVisible(field in visible);lab=self.new_form.labelForField(field)
                if lab:lab.setVisible(field in visible)
        if op=='agent':select(self.jobmode,'professional')
        elif op!='script' and self.jobmode.currentData()=='professional':select(self.jobmode,'quality')

    def submit(self):
        try:
            op=self.op.currentData();mode=self.jobmode.currentData();txt=self.prompt.toPlainText().strip();p={}
            if op=='agent':
                p['task']=txt
                if self.project.text().strip():p['project']=self.project.text().strip()
            elif op=='script':p['id']=self.script.currentData()
            elif op in ('speech','clone_voice'):p['text']=txt
            elif op in ('image_create','image_edit','video_create'):
                p['prompt']=txt
                for key,w in [('width',self.job_width),('height',self.job_height),('seed',self.seed)]:
                    if w.text().strip():p[key]=int(w.text())
                if self.video_resolution.text().strip():p['resolution']=int(self.video_resolution.text())
                if op=='video_create':
                    p['frames']=self.frames.value()
                    if self.video_fps.text().strip():p['fps']=int(self.video_fps.text())
            if op in ('image_edit','clone_voice') or op=='video_create' and self.reference.text().strip():p['reference']=self.reference.text().strip()
            if op in ('transcribe','video_trim','video_voiceover'):p['source']=self.source.text().strip()
            if op=='video_trim':p.update(start=self.start.value(),duration=self.duration.value())
            if op=='video_voiceover':p['other']=self.other.text().strip()
            if op in ('image_create','image_edit','agent') and self.personal.isChecked():p['purpose']='personal_research'
            self.mutate('/v1/jobs',{'operation':op,'mode':mode,'params':p,'priority':self.priority.value()},lambda _:self.set_page(2))
        except Exception as e:self.error(e,True)

    def load_history(self):
        limit=self.history_limit.currentData();self.last_history_poll=time.monotonic()
        def done(d):
            if self.history_limit.currentData()!=limit:self.load_history();return
            s=d.get('samples',[]);self.chart.set_samples(s);generations=d.get('generations');fill(self.stats_table,generation_stats([{'generation':{'last':g}} for g in generations] if generations is not None else s));live=d.get('live_status') or {};active=(live.get('generation') or {}).get('active_sessions');llm=live.get('llm') or {};kv=llm.get('kv_used_tokens');cache=llm.get('kv_cache_bytes');extra=(f' · active inference: {active}' if active is not None else '')+(f' · KV: {kv} tok' if kv is not None else '')+(f' / {cache/2**20:.0f} MiB' if isinstance(cache,(int,float)) else '');self.history_note.setText((f'{len(s)}' + _ui(' замеров · '))+(date(s[0].get('at'))+' — '+date(s[-1].get('at')) if s else _ui('нет данных'))+_ui(' · tok/s: последний фактический замер')+extra)
        def load():
            data=self.api('/v1/metrics/history?limit='+str(limit),timeout=15)
            try:data.update(self.api('/v1/metrics/generations?limit='+str(limit),timeout=15))
            except Exception:pass
            try:data['live_status']=self.api('/v1/status',timeout=15)
            except Exception:pass
            return data
        self.dispatch('history',load,done,lambda e:text_if_changed(self.history_note,_ui('Не удалось получить историю: ')+e))

    def load_devices(self):
        def done(rows):
            self.devices_data={r[0]:r for r in rows};fill(self.device_table,[(r[0],r[1]) for r in rows]);text_if_changed(self.device_note,(_ui('Устройств: ') + f'{len(rows)}' + _ui(' · действительных токенов: ') + f'{sum((not r[2] and (not r[4]) for r in rows))}' + _ui('. Последняя активность — по журналу API, не число открытых соединений.')));self.enable_actions()
        self.dispatch('devices',lambda:token_rows(self.token_store()),done)

    def show_enrollment(self,info):
        self.load_devices();d=W.QDialog(self);d.setWindowTitle(_ui('Данные подключения'));d.resize(720,300);v=W.QVBoxLayout(d);v.addWidget(label(_ui('Сохраните токен в клиенте. Не отправляйте токен и ключ TOTP в чат.'),'muted',True))
        for title,k in [(_ui('Токен устройства'),'token'),(_ui('Ключ TOTP (Base32)'),'secret'),(_ui('URI аутентификатора'),'uri')]:
            if k not in info:continue
            v.addWidget(label(title));edit=W.QLineEdit(str(info[k]));edit.setReadOnly(True);v.addLayout(row(edit,button(_ui('Копировать'),lambda k=k:W.QApplication.clipboard().setText(str(info[k])))))
        if info.get('uri'):
            try:import qrcode
            except ImportError:v.addWidget(label(_ui('QR-код недоступен. Используйте ключ Base32.'),'muted'))
            else:
                qr=qrcode.QRCode(border=4);qr.add_data(info['uri']);qr.make(fit=True)
                matrix=qr.get_matrix();scale=max(3,256//len(matrix))
                pix=G.QPixmap(len(matrix)*scale,len(matrix)*scale);pix.fill(C.Qt.GlobalColor.white)
                painter=G.QPainter(pix)
                for y,line in enumerate(matrix):
                    for x,cell in enumerate(line):
                        if cell:painter.fillRect(x*scale,y*scale,scale,scale,C.Qt.GlobalColor.black)
                painter.end()
                picture=W.QLabel();picture.setPixmap(pix);picture.setAlignment(C.Qt.AlignmentFlag.AlignCenter);v.addWidget(picture)
        v.addLayout(row(None,button(_ui('Готово'),d.accept,True)));d.exec()

    def issue(self):
        if 'token' in self.pending:return
        d=W.QDialog(self);d.setWindowTitle(_ui('Новый токен устройства'));d.resize(480,380);v=W.QVBoxLayout(d);name=W.QLineEdit();name.setPlaceholderText(_ui('Например: Рабочий ноутбук'));v.addWidget(label(_ui('Название')));v.addWidget(name);days=W.QSpinBox();days.setRange(0,3650);days.setValue(90);days.setSpecialValueText(_ui('Бессрочно'));v.addWidget(label(_ui('Срок действия, дней')));v.addWidget(days);v.addWidget(label(_ui('Разрешения API'),'section'));checks={}
        for k in sorted(SCOPES):
            c=W.QCheckBox({'monitor':_ui('Мониторинг'),'inference':_ui('Инференс'),'chat':_ui('Чаты'),'media':_ui('Мультимедиа'),'models':_ui('Модели'),'schedules':_ui('Планировщик')}[k]);c.setChecked(True);checks[k]=c;v.addWidget(c)
        b=W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Ok|W.QDialogButtonBox.StandardButton.Cancel);b.button(W.QDialogButtonBox.StandardButton.Ok).setEnabled(False);name.textChanged.connect(lambda t:b.button(W.QDialogButtonBox.StandardButton.Ok).setEnabled(bool(t.strip())));b.accepted.connect(d.accept);b.rejected.connect(d.reject);v.addWidget(b)
        if d.exec():
            title=name.text().strip();scopes=[k for k,c in checks.items() if c.isChecked()];expiry=time.time()+days.value()*86400 if days.value() else None
            self.dispatch('token',lambda:self.token_store().issue_device(title,scopes=scopes,expires_at=expiry),self.show_enrollment)

    def enroll(self):
        ident=selected(self.device_table)
        if ident:self.dispatch('token',lambda:self.token_store().upgrade_mfa(ident,issuer='RKT AI '+socket.gethostname()),self.show_enrollment)

    def reset_mfa(self):
        ident=selected(self.device_table)
        if ident and W.QMessageBox.question(self,_ui('Сброс TOTP'),_ui('Действующие сессии устройства будут закрыты. Продолжить?'))==W.QMessageBox.StandardButton.Yes:
            self.dispatch('token',lambda:self.token_store().reset_mfa(ident,issuer='RKT AI '+socket.gethostname()),self.show_enrollment)

    def disable_mfa(self):
        ident=selected(self.device_table)
        if ident and W.QMessageBox.question(self,_ui('Отключить TOTP'),_ui('Только для явно разрешённого ID устройства. TOTP seed будет удалён, действующие сессии закрыты, а вход продолжится по device token. Продолжить?'))==W.QMessageBox.StandardButton.Yes:
            self.dispatch('token',lambda:self.token_store().reset_mfa(ident,False),lambda _:self.load_devices())

    def rotate(self):
        ident=selected(self.device_table)
        if ident and W.QMessageBox.question(self,_ui('Ротация'),_ui('Старые сессии устройства будут закрыты, история сохранится. Продолжить?'))==W.QMessageBox.StandardButton.Yes:self.dispatch('token',lambda:self.token_store().rotate(ident),lambda t:self.show_enrollment({'token':t}))

    def revoke(self):
        ident=selected(self.device_table)
        if ident and W.QMessageBox.question(self,_ui('Отзыв токена'),_ui('Запретить последующие запросы устройства?'))==W.QMessageBox.StandardButton.Yes:self.dispatch('token',lambda:self.token_store().revoke(ident),lambda _:self.load_devices())

    def audit(self):
        self.dispatch('token',lambda:self.token_store().recent(),lambda rows:self.text_dialog(_ui('Журнал доступа'),'\n'.join(date(a['at'])+' · '+a['device'][:10]+' · '+a['action'] for a in rows)))

    @staticmethod
    def set_field(spec,value):
        w,typ=spec
        if typ is bool:w.setChecked(bool(value))
        elif typ is float:w.setValue(float(value))
        elif isinstance(typ,list):select(w,value)
        else:w.setText(str(value if value is not None else ''))

    @staticmethod
    def get_field(spec):
        w,typ=spec
        if typ is bool:return w.isChecked()
        if typ is float:return w.value()
        if isinstance(typ,list):return w.currentData()
        return int(w.text()) if typ is int else w.text()

    def load_settings(self):
        if 'settings' in self.pending or 'save-settings' in self.pending:return
        def work():
            c=config(self.root);root=Path(c['agent_root']);a=read(root/'config/default.json')
            def merge(x,y):
                for k,v in y.items():
                    if isinstance(v,dict) and isinstance(x.get(k),dict):merge(x[k],v)
                    else:x[k]=v
            if (root/'config/local.json').exists():merge(a,read(root/'config/local.json'))
            b=a['backend'];m=a['media'];ag={'kind':b['kind'],'url':b['url'],'model':b['model'],'temperature':b.get('temperature',.2),'vision':b.get('vision',True),'resource_lane':b.get('resource_lane','gpu'),'parallel_sessions':b.get('parallel_sessions',1),'context':a['profiles']['professional']['context'],'steps':a['limits']['steps'],'seconds':a['limits']['seconds'],'gpu_wait':a['limits']['gpu_wait'],'router':a.get('residency',{}).get('llama_router',False),'tts_device':m.get('tts_device','cpu'),'tts_persistent':m.get('tts_persistent',False),'tts_cpu_threads':m.get('tts_cpu_threads',4),'allow_research_models':m.get('allow_research_models',False),'comfy_url':a['comfy_url']}
            pending=self.root/'runtime/pending-settings.json';staged=pending.exists()
            if staged:
                p=read(pending);c.update(p['server']);ag.update(p['agent']['backend']);ag.update({k:v for k,v in p['agent'].items() if k!='backend'})
            c.update(tls_cert=c.get('tls',{}).get('cert',''),tls_key=c.get('tls',{}).get('key',''),roots=';'.join(c.get('allow_project_roots',[])),single_factor_device_ids=';'.join(c.get('single_factor_device_ids',[])))
            return c,ag,staged
        def done(res):
            c,a,staged=res
            for k,s in self.sfields.items():self.set_field(s,c.get(k,''))
            for k,s in self.afields.items():self.set_field(s,a[k])
            self.settings_note.setText(_ui('Есть отложенные изменения, ожидающие запуска службы.') if staged else _ui('Изменения применяются при следующем запуске. Активная конфигурация не изменяется во время работы.'));self.settings_loaded=True;self.save_btn.setEnabled(True)
        self.save_btn.setEnabled(False);self.dispatch('settings',work,done)

    def validate_numbers(self):
        for fields in (self.sfields,self.afields):
            for key,(field,typ) in fields.items():
                if typ is not int:continue
                lo,hi=SERVER_LIMITS.get(key,(0,2147483647)) if fields is self.sfields else (0,2147483647)
                try:valid=lo<=int(field.text())<=hi
                except ValueError:valid=False
                if valid:continue
                for index in range(self.settings_tabs.count()):
                    if self.settings_tabs.widget(index).isAncestorOf(field):
                        self.settings_tabs.setCurrentIndex(index)
                        break
                field.validation.setText((_ui('Целое число: ') + f'{lo}' + '–' + f'{hi}'))
                field.validation.show()
                field.setFocus()
                field.selectAll()
                C.QTimer.singleShot(0,field,lambda:self.settings_scroll.ensureWidgetVisible(field.validation,16,80))
                self.notify(field.accessibleName()+': '+field.validation.text())
                return False
        return True

    def save_settings(self):
        if 'save-settings' in self.pending or 'settings' in self.pending or not self.settings_loaded:return
        try:
            if not self.validate_numbers():return
            vals={k:self.get_field(s) for k,s in self.sfields.items()};vals['tls']={k:vals.pop('tls_'+k) for k in ('cert','key')};vals['allow_project_roots']=[x.strip() for x in vals.pop('roots').split(';') if x.strip()];vals['single_factor_device_ids']=[x.strip() for x in vals['single_factor_device_ids'].split(';') if x.strip()];ag={k:self.get_field(s) for k,s in self.afields.items()};ag['backend']={k:ag.pop(k) for k in ('kind','url','model','temperature','vision')}
            def done(_):self.settings_note.setText(_ui('Настройки сохранены. Будут применены при следующем запуске.'));self.notify(_ui('Конфигурация отложена до перезапуска.'));self.save_btn.setEnabled(True)
            def fail(e):self.save_btn.setEnabled(True);self.error(e,True)
            self.save_btn.setEnabled(False);self.dispatch('save-settings',lambda:stage(self.root,vals,ag),done,fail)
        except Exception as e:self.error(e,True)

    def lifecycle(self,action):
        if action=='shutdown' and W.QMessageBox.question(self,_ui('Остановить сервер'),_ui('Остановить API? Очередь будет сохранена.'))!=W.QMessageBox.StandardButton.Yes:return
        self.mutate('/v1/service/'+action,{})

    def powershell(self,script,args,timeout):
        result=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-File',str(self.root/script),*args],cwd=str(self.root),capture_output=True,timeout=timeout,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if result.returncode:raise RuntimeError(result.stderr.decode(errors='replace')[-3000:] or 'PowerShell: '+str(result.returncode))
        return True

    def manage(self,action):
        if 'service' in self.pending:return
        if action=='Restart' and W.QMessageBox.question(self,_ui('Перезапуск'),_ui('Выполнить штатный Drain и перезапуск сервера?'))!=W.QMessageBox.StandardButton.Yes:return
        self.dispatch('service',lambda:self.powershell('Manage-Service.ps1',['-Action',action],720),lambda _:(self.notify(_ui('Операция службы завершена')),self.poll()))

    def autostart(self,enabled):
        # Use the deployed helper, preserving the existing task identity and permissions.
        def work():
            script=str(self.root/'Set-Autostart.ps1').replace("'","''");command="& '"+script+"' -Enabled $"+('true' if enabled else 'false')
            r=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',command],capture_output=True,cwd=str(self.root),timeout=30,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if r.returncode:raise RuntimeError(r.stderr.decode(errors='replace')[-3000:])
        self.dispatch('autostart',work,lambda _:self.notify(_ui('Автозапуск ')+(_ui('включён') if enabled else _ui('выключен'))))

    def openapi(self):
        self.dispatch('openapi',lambda:self.api('/v1/openapi.json'),lambda d:self.text_dialog('OpenAPI',json.dumps(d,ensure_ascii=False,indent=2)))

    def open_path(self,p):
        if not p.exists():self.error(_ui('Папка не существует: ')+str(p),True);return
        if not G.QDesktopServices.openUrl(C.QUrl.fromLocalFile(str(p))):self.error(_ui('Не удалось открыть папку'),True)

    def setup_tray(self):
        if not W.QSystemTrayIcon.isSystemTrayAvailable():return
        pix=G.QPixmap(64,64);pix.fill(C.Qt.GlobalColor.transparent);p=G.QPainter(pix);p.setRenderHint(G.QPainter.RenderHint.Antialiasing);p.setBrush(G.QColor('#29364e'));p.setPen(C.Qt.PenStyle.NoPen);p.drawRoundedRect(C.QRectF(3,3,58,58),13,13);p.setPen(G.QPen(G.QColor('#91b5ff'),4));p.drawRoundedRect(C.QRectF(17,17,30,30),5,5);p.drawLine(23,32,29,39);p.drawLine(29,39,42,25);p.end();icon=G.QIcon(pix);self.setWindowIcon(icon);self.tray=W.QSystemTrayIcon(icon,self);menu=W.QMenu(self);menu.addAction(_ui('Открыть RKT AI Server'),self.show_window);menu.addSeparator();self.tray_actions=[]
        for k,name in PROFILES.items():self.tray_actions.append(menu.addAction(name,lambda checked=False,k=k:self.quick(k)))
        menu.addSeparator();menu.addAction(_ui('Закрыть GUI (сервер продолжит работу)'),self.quit);self.tray.setContextMenu(menu);self.tray.setToolTip('RKT AI Server');self.tray.activated.connect(lambda why:self.show_window() if why==W.QSystemTrayIcon.ActivationReason.Trigger else None);self.tray.show()

    def quick(self,k):
        if not self.apply_btn.isEnabled():self.show_window();self.notify(_ui('Смена профиля сейчас недоступна'));return
        select(self.profile,k);self.apply_profile()

    def show_window(self):self.showNormal();self.raise_();self.activateWindow();self.poll_timer.setInterval(3000);self.poll()

    def closeEvent(self,event):
        self.settings.setValue('geometry',self.saveGeometry());self.settings.setValue('splitter',self.splitter.saveState())
        for name,view in self.saved_tables().items():self.settings.setValue('columns/'+name,view.horizontalHeader().saveState())
        self.settings.sync()
        if self.tray is not None and not self.quitting:event.ignore();self.hide();self.poll_timer.setInterval(15000)
        else:self.quitting=True;self.runner.close();self.poll_timer.stop();event.accept()

    def quit(self):
        self.quitting=True
        if self.tray:self.tray.hide()
        self.close();W.QApplication.instance().quit()


def main():
    # Preserve the deployed GUI mutex/name; the background service has its own lock.
    handle=None
    if os.name=='nt':
        import ctypes
        k=ctypes.WinDLL('kernel32',use_last_error=True);k.CreateMutexW.restype=ctypes.c_void_p;k.CreateMutexW.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_wchar_p];handle=k.CreateMutexW(None,False,'Local\\RktAiControlCenterGui')
        if handle and ctypes.get_last_error()==183:
            user=ctypes.windll.user32;user.FindWindowW.restype=ctypes.c_void_p;user.FindWindowW.argtypes=[ctypes.c_wchar_p,ctypes.c_wchar_p];hwnd=user.FindWindowW(None,'RKT AI Server · '+socket.gethostname())
            if hwnd:user.ShowWindow(ctypes.c_void_p(hwnd),9);user.SetForegroundWindow(ctypes.c_void_p(hwnd))
            k.CloseHandle(ctypes.c_void_p(handle));return 0
    try:
        app=W.QApplication(sys.argv);app.setApplicationName('RKT AI Server');translator=C.QTranslator(app)
        if not english() and translator.load('qtbase_ru',C.QLibraryInfo.path(C.QLibraryInfo.LibraryPath.TranslationsPath)):app.installTranslator(translator)
        w=Window();w.show();return app.exec()
    finally:
        if handle:k.CloseHandle(ctypes.c_void_p(handle))
