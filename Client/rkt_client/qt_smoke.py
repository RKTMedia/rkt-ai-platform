"""Local Qt acceptance smoke. Uses a temporary client database; no network or production data."""
from __future__ import annotations
import json, os, tempfile, time
from pathlib import Path
if os.name!='nt' and not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
    os.environ.setdefault('QT_QPA_PLATFORM','offscreen')


def main():
    from PySide6 import QtCore as C, QtGui as G, QtTest, QtWidgets as W
    from unittest.mock import patch
    from . import settings
    from .store import Store
    from .qt_workspace import QtWorkspace, markdown_html
    from .qt_theme import palette
    app=W.QApplication.instance() or W.QApplication([])
    old=settings.ROOT;ui=None
    def pump():
        app.processEvents();C.QCoreApplication.sendPostedEvents(None,C.QEvent.Type.DeferredDelete);app.processEvents()
    with tempfile.TemporaryDirectory(prefix='rkt-qt-smoke-') as td:
        base=Path(td);settings.ROOT=base/'data';project=base/'project';project.mkdir()
        p={'id':'one','label':'Test server','address':'https://example.invalid','kind':'managed','domain':'RKT','context':32768}
        settings.save({'theme':'Dark','compute_profiles':{'one':p},'notify_sound':False,'notify_windows':False})
        store=Store();space=store.create_space('RKT',project,'RKT',['one']);a=store.create_chat(space['id'],'First','professional','workspace',32768,compute='one');b=store.create_chat(space['id'],'Second','professional','workspace',32768,compute='one');store.emit(a['id'],'user',text='Question');store.emit(a['id'],'answer',text='## Answer\n\n**Result**\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n```python\nprint(42)\n```');store.emit(a['id'],'tool_result',name='git_diff',text='exit=0',ok=True);store.close()
        try:
            ui=QtWorkspace(app);pump();assert isinstance(ui.window,W.QMainWindow);assert isinstance(ui.listbox.widget,W.QTreeView);assert isinstance(ui.splitter,W.QSplitter)
            ui.listbox.selection_set(a['id']);ui.select_chat();pump()
            assert 'включён' in ui.supervisor_button.accessibleName() and ui.compute_button.text().startswith('Test server')
            ui.set_chat_permissions('full');pump();assert ui.store.chat(a['id'])['permissions']=='full' and ui.permission_caption.text()=='Полный доступ'
            empty=ui.store.create_space('Empty test space',str(project),'RKT')
            actions=ui.space_menu_entries(empty['id']);assert 'Удалить пространство' in [name for name,_ in actions]
            main_actions=ui.space_menu_entries('external environment-infra');assert 'Основное пространство удалить нельзя' in [name for name,_ in main_actions]
            popup=ui.menu(ui.listbox.widget,actions);ui.popup_menu(popup,C.QPoint(0,0));pump();assert popup.isVisible()
            popup.close();pump();assert ui._popup_menu is None
            ui.set_supervisor_enabled(False);pump()
            assert not ui.store.chat(a['id'])['supervisor_enabled'] and 'выключен' in ui.supervisor_button.accessibleName()
            ui.set_supervisor_enabled(True);pump()
            assert ui.store.chat(a['id'])['supervisor_enabled'] and 'включён' in ui.supervisor_button.accessibleName()
            ui.space_dialog(True,space['id']);pump()
            policy_dialog=next(w for w in app.topLevelWidgets()
                               if isinstance(w,W.QDialog) and w.windowTitle()=='Пространство')
            policy_editor=next(w for w in policy_dialog.findChildren(W.QPlainTextEdit)
                               if w.accessibleName()=='Административные политики Permission Engine')
            policy=[{'id':'sample-deny','effect':'deny','tool':'run_powershell','category':'shell',
                     'resource':str(project),'profiles':['confirm'],'arguments':{'command':'Get-Date'}}]
            policy_editor.setPlainText(json.dumps(policy))
            next(w for w in policy_dialog.findChildren(W.QPushButton) if w.text()=='Сохранить').click()
            pump()
            assert ui.store.space(space['id'])['permission_rules']==policy
            ui.listbox.selection_set(a['id']);ui.select_chat();pump();assert ui.cid==a['id'];assert any(x['kind']=='assistant' and 'Result' in x['text'] for x in ui.scroll.records.rows);assert ui.eventtree.model().rowCount();assert any(x['kind']=='action' for x in ui.scroll.records.rows)
            ui.input.setPlainText('saved draft');ui.listbox.selection_set(b['id']);ui.select_chat();ui.listbox.selection_set(a['id']);ui.select_chat();assert ui.input.toPlainText()=='saved draft'
            ui.set_chat_layout('assistant');assert not ui.tabs.isTabVisible(ui.tabs.indexOf(ui.logs_tab));ui.set_chat_layout('professional');assert ui.tabs.isTabVisible(ui.tabs.indexOf(ui.logs_tab))
            ui.theme.set('Light');pump();assert ui.pal['window']==palette('Light')['window']!=ui.pal['surface'];ui.theme.set('Dark');ui.window.resize(1000,680);pump();assert ui.send_button.isVisible();assert not ui.inspector.isVisible();ui.window.resize(1440,900);pump();assert not ui.inspector.isVisible();ui.toggle_inspector();pump();assert ui.inspector.isVisible()
            # New presentation remains responsive and consumes the original telemetry schema.
            ui.render_metrics({'cpu':{'percent':19,'logical':16},'ram':{'used_mib':8192,'total_mib':65536},'gpu':[{'utilization':'37','used_mib':'4000','total_mib':'10240','temperature':'42','power_w':'75'}],'generation':{'last':{'tokens_per_second':24.5}}});pump()
            assert ui.metric_labels['cpu'].text()=='19%' and ui.metric_details['cpu'].text()=='16 лог. ядер'
            assert ui.metric_labels['ram'].text()=='12%' and ui.metric_details['ram'].text()=='8.0 / 64.0 ГБ'
            assert ui.metric_labels['gpu'].text()=='37%' and '42 °C' in ui.metric_details['gpu'].text()
            assert ui.speed.text()=='24.5 ток/с'
            ui.render_metrics({});assert ui.metric_labels['gpu'].text()=='—'
            ui.input.clear();pump();assert ui.input.height()<=80
            assert ui.compose_column.width()<=960 and ui.compose_column.width()>300
            ui.set_chat_layout('assistant');pump();assert ui.tabs.tabBar().isHidden()
            ui.set_chat_layout('professional');pump();assert not ui.tabs.tabBar().isHidden()
            assert ui.scroll.delegate.card_width({'kind':'user'})<=ui.scroll.delegate.card_width({'kind':'assistant'})
            auth_profile=dict(p,mfa=True)
            input_states=[]
            def submit_totp():
                dialog=app.activeModalWidget()
                code=dialog.findChild(W.QLineEdit)
                submit=next(button for button in dialog.findChildren(W.QPushButton) if button.text()=='Войти')
                code.setText('12345');input_states.append(submit.isEnabled())
                code.setText('123456');input_states.append(submit.isEnabled())
                dialog.accept()
            C.QTimer.singleShot(0,submit_totp)
            assert ui.request_totp(auth_profile)=='123456' and input_states==[False,True]
            row={'kind':'activity','text':'{"prompt_tokens":42}'}
            ui.store.emit(a['id'],row['kind'],text=row['text'])
            ui.store.emit(a['id'],'tool_start',name='run_powershell',detail='private command detail',at=time.time()-65)
            ui.read_events()
            ui.update_progress(ui.store.chat_summary(a['id']),True)
            phase=ui.scroll.records.rows[-1]
            assert phase['kind']=='progress' and phase['title']=='Выполняется локальный PowerShell'
            assert phase['text'].startswith('1:0')
            tool_row=ui.scroll.records.rows[-2]
            index=ui.scroll.records.index(len(ui.scroll.records.rows)-2)
            assert tool_row['kind']=='action' and 'private command' not in index.data()
            ui.scroll.scrollToBottom();pump()
            QtTest.QTest.mouseClick(ui.scroll.viewport(),C.Qt.MouseButton.LeftButton,pos=ui.scroll.visualRect(index).center())
            pump()
            assert tool_row.get('expanded') and 'private command detail' in ui.scroll.delegate.doc(tool_row).toPlainText()
            ui.store.emit(a['id'],'tool_result',name='run_powershell',text='OS query result',ok=True)
            ui.read_events();pump()
            assert tool_row.get('expanded') and tool_row['command']=='private command detail'
            assert 'OS query result' in ui.scroll.delegate.doc(tool_row).toPlainText()
            QtTest.QTest.mouseClick(ui.scroll.viewport(),C.Qt.MouseButton.LeftButton,pos=ui.scroll.visualRect(index).topLeft()+C.QPoint(25,10))
            pump()
            assert not tool_row.get('expanded')
            ui.update_progress(ui.store.chat_summary(a['id']),False)
            def wait_for(predicate):
                end=time.monotonic()+3
                while not predicate() and time.monotonic()<end:
                    pump();QtTest.QTest.qWait(20)
                assert predicate()
            sent=[]
            ui.profiles['one']=auth_profile
            ui.tokens['one']='test-device-token'
            original_launch=ui.launch
            ui.launch=lambda cid,task,files,resume=False,watch=False:sent.append((cid,task))
            auth=type('Auth',(),{'login':lambda self,code:{'session_token':'test-session','domain':'RKT'}})
            with patch('rkt_client.controller.Api',lambda *_:auth()), patch('rkt_client.compute.Managed.status',lambda *_:{}):
                ui.input.setPlainText('Draft survives cancelled sign-in')
                C.QTimer.singleShot(0,lambda:app.activeModalWidget().reject())
                QtTest.QTest.mouseClick(ui.send_button,C.Qt.MouseButton.LeftButton)
                assert ui.input.toPlainText()=='Draft survives cancelled sign-in' and not sent
                QtTest.QTest.qWait(320)
                C.QTimer.singleShot(0,submit_totp)
                QtTest.QTest.mouseClick(ui.send_button,C.Qt.MouseButton.LeftButton)
                wait_for(lambda:len(sent)==1)
                assert sent[-1]==(a['id'],'Draft survives cancelled sign-in')
                ui.input.setPlainText('Sent by shortcut')
                QtTest.QTest.qWait(320)
                QtTest.QTest.keyClick(ui.input,C.Qt.Key.Key_Return,C.Qt.KeyboardModifier.ControlModifier)
                wait_for(lambda:len(sent)==2)
                assert sent[-1]==(a['id'],'Sent by shortcut')
                ui.sessions.clear();ui.profiles['one']=p;ui.tokens.clear();ui.select_compute()
            ui.launch=original_launch
            from .monitor_chart import MonitorChart
            graph=MonitorChart()
            graph.resize(570,370)
            graph.show()
            graph.set_samples([{'at':'101','cpu':{'percent':32}},None,{'at':'bad'},{'at':100},{'at':float('inf')}])
            assert graph.times==[100,101] and graph.points[1][0]==32
            QtTest.QTest.keyClick(graph,C.Qt.Key.Key_Home)
            assert graph.hover==0 and graph.accessibleDescription()
            graph.set_samples([{'at':99},{'at':100},{'at':102}])
            assert graph.hover==1 and not graph.grab().isNull()
            graph.set_samples([])
            assert graph.hover is None and 'Нет замеров' in graph.accessibleDescription()
            graph.close()
            ui.appearance();pump();dlg=next(w for w in ui.window.findChildren(W.QDialog) if w.isVisible() and w.windowTitle()=='Внешний вид');assert len(dlg.findChildren(W.QComboBox))==3
            assert all(box.accessibleName() for box in dlg.findChildren(W.QComboBox))
            assert 'QComboBox::down-arrow' in app.styleSheet()
            dlg.close();pump()
            # Exercise the remaining local operator pages using temporary data.
            from .dialog_ui import WorkspaceDialog
            for open_page,title in [(ui.settings_panel,'Настройки'),(ui.connect_dialog,'Вычислители и токены'),(ui.new_chat,'Новый чат'),(lambda:ui.space_dialog(True),'Пространство'),(ui.chat_settings,'Параметры чата'),(ui.attachment_panel,'Вложения сообщения'),(ui.message_queue,'Очередь сообщений'),(ui.notification_center,'Уведомления'),(ui.credentials_dialog,'Учётные данные'),(ui.target_dialog,'Подключения к инфраструктуре'),(ui.script_dialog,'Локальные сценарии'),(ui.full_history,'Полная история чата'),(ui.update_client,'Обновление клиента')]:
                open_page();pump();dlg=next(w for w in ui.window.findChildren(WorkspaceDialog) if w.isVisible() and w.windowTitle().startswith(title));assert not dlg.grab().isNull()
                if title=='Новый локальный чат':
                    contexts=next(box for box in dlg.findChildren(W.QComboBox) if box.findData(8192)>=0)
                    assert contexts.currentData()==65536 and contexts.findData(65536)>=0
                if title in ('Настройки','Пространство'):
                    tabs=dlg.findChild(W.QTabWidget)
                    for index in range(tabs.count()):
                        tabs.setCurrentIndex(index);pump()
                        for scroll in dlg.findChildren(W.QScrollArea):
                            if scroll.isVisible():assert scroll.verticalScrollBar().maximum()==0
                    assert dlg.footer_frame.isVisible()
                dlg.close();pump()
            from .ux_store import CONTEXT_REJECTION
            c=ui.store.chat(b['id']);c.update(context=65536,execution='server',status='disconnected',submission_attention=CONTEXT_REJECTION,pending_submission={'create':{'context':65536},'task':'Retained request','files':[]});ui.store.save_chat(c)
            repaired=ui.ux.restore_context_rejection(c['id'],32768,execution='client')
            assert repaired['draft']=='Retained request'
            fixed=ui.store.chat(c['id'])
            assert fixed['context']==32768 and fixed['execution']=='client' and fixed['status']=='idle' and 'pending_submission' not in fixed
            from .sidebar import ChatList
            for number in range(6):
                ui.store.create_chat(space['id'],f'Navigation example {number}','professional','workspace',32768,compute='one')
            ui.input.setPlainText('Draft stays in the opened chat')
            ui.refresh();pump()
            nav=ui.listbox
            group=nav.groups[space['id']]
            recent=nav.groups[ChatList.RECENT]
            assert recent.child(0).text()=='Navigation example 5'
            def click_sidebar(index):
                nav.widget.scrollTo(index);pump()
                QtTest.QTest.mouseClick(nav.widget.viewport(),C.Qt.MouseButton.LeftButton,pos=nav.widget.visualRect(index).center())
                pump()
            click_sidebar(group.index())
            assert not nav.widget.isExpanded(group.index())
            ui.refresh();pump();assert not nav.widget.isExpanded(group.index())
            ui.search.set('Navigation example 0');ui.refresh();pump()
            assert set(nav.groups)=={space['id']} and group.rowCount()==1 and group.child(0).text()=='Navigation example 0'
            assert nav.widget.isExpanded(group.index()) and ui.cid==a['id']
            ui.search.set('');ui.refresh();pump()
            assert not nav.widget.isExpanded(group.index())
            click_sidebar(group.index())
            click_sidebar(nav.items[space['id'],ChatList.MORE].index())
            assert group.rowCount()==8 and ui.cid==a['id']
            assert ui.input.toPlainText()=='Draft stays in the opened chat'
            click_sidebar(nav.items[ChatList.RECENT,b['id']].index())
            assert ui.cid==b['id']
            ui.profiles['shared']=dict(p,id='shared',label='Shared compute',domain='external environment')
            ui.new_chat();pump()
            dlg=next(w for w in ui.window.findChildren(WorkspaceDialog) if w.isVisible() and w.windowTitle()=='Новый чат')
            execution=next(box for box in dlg.findChildren(W.QComboBox) if box.findData('server')>=0)
            assert not any(box.findData('shared')>=0 or box.findData('one')>=0 for box in dlg.findChildren(W.QComboBox))
            execution.setCurrentIndex(execution.findData('server'));pump()
            assert execution.currentData()=='server'
            dlg.close();pump()
            for mode,theme in (('quality','Dark'),('quality','Light')):
                ui.theme.set(theme);pump()
                ui.new_chat('quality');pump()
                dlg=next(w for w in ui.window.findChildren(WorkspaceDialog) if w.isVisible() and w.windowTitle()=='Новый чат')
                modes=next(box for box in dlg.findChildren(W.QComboBox) if box.findData('professional')>=0)
                consent=dlg.findChild(W.QCheckBox,'mediaPurpose')
                create=next(button for button in dlg.footer_frame.findChildren(W.QPushButton) if button.text()=='Создать')
                assert modes.currentData()=='quality' and modes.findData('fast')>=0
                assert consent.isVisible() and not consent.isChecked() and not create.isEnabled()
                assert dlg.footer_frame.isAncestorOf(consent)
                option=W.QStyleOptionButton();consent.initStyleOption(option)
                indicator=consent.style().subElementRect(W.QStyle.SubElement.SE_CheckBoxIndicator,option,consent)
                unchecked=consent.grab(indicator).toImage()
                QtTest.QTest.mouseClick(consent,C.Qt.MouseButton.LeftButton,pos=indicator.center());pump()
                assert consent.isChecked() and create.isEnabled() and consent.grab(indicator).toImage()!=unchecked
                QtTest.QTest.mouseClick(create,C.Qt.MouseButton.LeftButton);pump()
                chat=ui.store.chat(ui.cid)
                assert chat['mode']==mode and chat['personal'] and chat.get('compute') is None
                ui.set_chat_compute_model('shared','dynamic-model-'+theme.lower())
                chat=ui.store.chat(ui.cid)
                assert (chat['compute'],chat['model'])==('shared','dynamic-model-'+theme.lower())
            ui.theme.set('Dark')
            ui.profiles['external environment-webui']=dict(p,id='external environment-webui',label='external environment AI',kind='openai',domain='external environment')
            external_environment=ui.store.create_space('ЕРЦ',project,'external environment',['external environment-webui','one'])
            ui.sid=external_environment['id'];ui.new_chat('quality');pump()
            dlg=next(w for w in ui.window.findChildren(WorkspaceDialog) if w.isVisible() and w.windowTitle()=='Новый чат')
            assert not any(box.findData('one')>=0 or box.findData('external environment-webui')>=0 for box in dlg.findChildren(W.QComboBox))
            consent=dlg.findChild(W.QCheckBox,'mediaPurpose')
            create=next(button for button in dlg.footer_frame.findChildren(W.QPushButton) if button.text()=='Создать')
            assert not create.isEnabled()
            consent.setChecked(True);pump();assert create.isEnabled()
            QtTest.QTest.mouseClick(create,C.Qt.MouseButton.LeftButton);pump()
            chat=ui.store.chat(ui.cid)
            assert chat['space']==external_environment['id'] and chat.get('compute') is None and chat['mode']=='quality' and chat['personal']
            from . import presets
            ui.profiles.update(**{'example.invalid':dict(p,id='example.invalid'), 'external environment-managed':dict(p,id='external environment-managed',domain='external environment',context=98304,media_enabled=False)})
            with patch.dict(presets.ROOTS,{'RKT':str(project),'external environment':str(project)}):
                presets.install_spaces(ui.store,ui.profiles);ui.refresh();pump()
                assert {item['id'] for item in ui.store.spaces() if item['id'] in ('rkt-infra','external environment-infra')}=={'rkt-infra','external environment-infra'}
                assert not any(item['id'] in ('rkt-pro','rkt-img','external environment-pro') for item in ui.store.spaces())
                ui.sid='external environment-infra';ui.refresh();pump()
                QtTest.QTest.mouseClick(ui.new_conversation,C.Qt.MouseButton.LeftButton);pump()
                chat=ui.store.chat(ui.cid)
                assert chat['space']=='external environment-infra' and chat['context']==65536 and chat['auto_continue'] and chat.get('compute') is None
                with patch.object(ui,'launch'):
                    ui.input.setPlainText('## Обнови зависимости\nПроверь тесты.')
                    ui.send()
                assert ui.store.chat(ui.cid)['title']=='Обнови зависимости'
            ui.remove_welcome()
            for number in range(12):
                ui.scroll.records.append(kind='assistant',title='RKT AI',text=f'Long message {number}\n\n'+'Line of output.\n\n'*18)
            pump()
            ui.scroll.scrollToBottom();pump()
            bar=ui.scroll.verticalScrollBar()
            bottom=bar.value()
            step=3*ui.scroll.fontMetrics().lineSpacing()
            assert bottom>step*3
            def wheel(pixel,angle):
                view=ui.scroll.viewport();pos=view.rect().center()
                event=G.QWheelEvent(C.QPointF(pos),C.QPointF(view.mapToGlobal(pos)),C.QPoint(0,pixel),C.QPoint(0,angle),
                                    C.Qt.MouseButton.NoButton,C.Qt.KeyboardModifier.NoModifier,C.Qt.ScrollPhase.NoScrollPhase,False)
                app.sendEvent(view,event)
            wheel(0,120)
            assert not ui.at_bottom()
            wait_for(lambda:bar.value()==bottom-step)
            wheel(19,120)
            assert bar.value()==bottom-step-19
            wheel(0,120);wheel(0,120)
            wait_for(lambda:bar.value()==bottom-step*3-19)
            old=bar.value()
            ui.scroll.records.append(kind='progress',title='Создание изображения',text='')
            ui.draft.set('На сервере выполняется генерация.\n\n'*15)
            ui.render_stream();pump();assert bar.value()==old and not ui.scroll.tail_pinned
            ui.scroll.scrollToBottom();pump()
            image=project/'test-media.png';pix=G.QImage(16,16,G.QImage.Format.Format_RGB32);pix.fill(G.QColor('white'));assert pix.save(str(image))
            original=ui.cid
            with patch('rkt_client.ux.preview_file') as opened, patch('rkt_client.qt_preview.show') as local:
                ui.store.emit(original,'user',text='Альбом')
                ui.store.emit(original,'answer',text='Страницы готовы')
                for n in range(12):
                    ui.store.emit(original,'tool_start',name='generate_image',detail='technical prompt')
                    ui.store.emit(original,'activity',text='Context compacted')
                    ui.store.emit(original,'tool_result',name='generate_image',ok=True,text='generated')
                    file=project/f'page-{n}.png'
                    assert pix.save(str(file))
                    ui.store.emit(original,'artifact',name=file.name,path=str(file),size=file.stat().st_size)
                ui.store.emit(original,'terminal',status='done')
                ui.read_events();pump()
                for chat in (b['id'] if original!=b['id'] else a['id'],original):
                    ui.listbox.selection_set(chat);ui.select_chat();pump()
                assert ui.cid==original
                wait_for(lambda:len(ui.artifacts)==12)
                assert not any(r.get('tool')=='generate_image' for r in ui.scroll.records.rows)
                assert any(e.get('name')=='generate_image' for e in ui.rendered_events.values())
                ui.window.resize(2408,1295);ui.update_controls_once();pump()
                assert ui.input.height()>=74 and ui.compose_column.width()>1100
                assert abs(ui.send_button.mapToGlobal(ui.send_button.rect().center()).y()-ui.compute_button.mapToGlobal(ui.compute_button.rect().center()).y())<=2
                assert not ui.resume_button.isVisible()
                ui.toggle_sidebar();pump()
                assert ui.reopen.isVisible() and ui.side.isHidden()
                ui.toggle_sidebar();pump()
                assert not ui.reopen.isVisible() and ui.side.isVisible()
                for width,height in ((940,620),(1366,768),(2408,1295)):
                    ui.window.resize(width,height);pump();ui.update_controls_once();pump()
                    assert ui.window.width()==width
                    assert ui.send_button.isVisible()
                    for widget in (ui.attach_btn,ui.compute_button,ui.supervisor_button,ui.more_message,ui.send_button):
                        assert ui.composer_frame.rect().contains(widget.geometry()),(width,widget.geometry(),ui.composer_frame.rect())
                ui.scroll.scrollToBottom();pump()
                for pos in (0,bar.maximum()//2,bar.maximum()):
                    bar.setValue(pos);pump();ui.scroll.viewport().repaint();pump()
                opened.assert_not_called();local.assert_not_called()
                groups=[r for r in ui.scroll.records.rows if r.get('tiles')]
                assert ui.export_results_button.isVisible() and '12' in ui.tabs.tabText(ui.tabs.indexOf(ui.arts_tab))
                assert len(groups)==4 and all(len(r['tiles'])==3 for r in groups)
                wait_for(lambda:all(t.get('thumbnail') is not None for r in groups for t in r['tiles']))
                wait_for(lambda:'16 × 16' in ui.results_info.text())
                assert any(row.get('completion','').startswith('Готово') for row in ui.scroll.records.rows)
                assert ui.window.findChild(W.QPushButton,'controlCenter').isVisible()
                assert not ui.attach_btn.icon().isNull() and not ui.export_results_button.icon().isNull()
                index=ui.scroll.records.index(ui.scroll.records.positions[groups[-1]['id']])
                ui.scroll.scrollTo(index);pump()
                rect=ui.scroll.visualRect(index)
                QtTest.QTest.mouseClick(ui.scroll.viewport(),C.Qt.MouseButton.LeftButton,pos=rect.center());pump()
                opened.assert_not_called()
                button=list(ui.scroll.delegate.file_actions(rect,ui.scroll.records.rows[index.row()]))[6][1]
                QtTest.QTest.mouseClick(ui.scroll.viewport(),C.Qt.MouseButton.LeftButton,pos=button.center());pump()
                opened.assert_called_once_with(ui.window,str(project/'page-11.png'))
                ui.scroll.setCurrentIndex(index)
                ui.scroll.keyPressEvent(G.QKeyEvent(C.QEvent.Type.KeyPress,C.Qt.Key.Key_Return,C.Qt.KeyboardModifier.NoModifier,'',True))
                opened.assert_called_once()
                QtTest.QTest.keyClick(ui.scroll,C.Qt.Key.Key_Return)
                assert opened.call_count==2
                QtTest.QTest.keyClick(ui.scroll,C.Qt.Key.Key_Left)
                QtTest.QTest.keyClick(ui.scroll,C.Qt.Key.Key_Return)
                opened.assert_called_with(ui.window,str(project/'page-10.png'))
            ui.scroll.scrollToBottom();pump()
            wait_for(lambda:bar.value()==bar.maximum())
            row=groups[0]
            assert row['save'] and row['open']
            with patch('rkt_client.qt_preview.reveal_parent',return_value=True) as reveal:
                ui.reveal_file(row['path']);reveal.assert_called_once_with(str(project/'page-0.png'))
            ui.copy_file_path(row['path']);assert app.clipboard().text()==str((project/'page-0.png').resolve())
            preview=ui.preview_local(image);pump()
            labels={button.text() for button in preview.findChildren(W.QPushButton)}
            assert {'Открыть папку','Копировать путь','Сохранить копию'}<=labels
            another=ui.preview_local(image)
            assert not preview.isVisible() and another.isVisible()
            another.close();pump()
            body,codes=markdown_html('**bold**\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n```python\nprint(42)\n```\n<img src="https://example.invalid/image">',palette());assert '<strong>bold</strong>' in body and '<table>' in body and codes==['print(42)\n'] and '<img src=' not in body
            print('Qt smoke: smooth timeline, sidebar, media chats, messages, actions, drafts, theme, layout, dialogs, Markdown — OK')
        finally:
            if ui:
                ui.close();pump();ui.store.close();ui.instance.close()
            settings.ROOT=old
    return 0

if __name__=='__main__':raise SystemExit(main())
