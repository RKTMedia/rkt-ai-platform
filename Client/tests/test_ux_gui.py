import importlib.util,unittest
@unittest.skipUnless(importlib.util.find_spec('PySide6'),'PySide6 not installed')
class WorkspaceGUI(unittest.TestCase):
    def test_attachment_rail_renders_many_files_and_reorders_or_removes(self):
        import tempfile
        from pathlib import Path
        from PySide6 import QtWidgets as W
        from rkt_client.ux import UXMixin
        app=W.QApplication.instance() or W.QApplication([])
        class Label:
            value=''
            def set(self,value):self.value=value
            def text(self):return self.value
        class Panel(UXMixin):
            def __init__(self,files):
                self.files=files;self.attach_label=Label();self.attachment_rail=W.QScrollArea()
                body=W.QWidget();self.attachment_layout=W.QHBoxLayout(body);self.attachment_rail.setWidget(body)
            def cache_composer(self):pass
        with tempfile.TemporaryDirectory() as folder:
            files=[]
            for index in range(10):
                path=Path(folder)/f'image-{index}.png';path.write_bytes(b'png');files.append(str(path))
            panel=Panel(files);panel.update_files();app.processEvents()
            self.assertEqual(panel.attachment_layout.count(),11)
            first=panel.attachment_layout.itemAt(0).widget()
            controls=first.layout().itemAt(2).layout()
            controls.itemAt(1).widget().click();app.processEvents()
            self.assertEqual(Path(panel.files[0]).name,'image-1.png')
            first=panel.attachment_layout.itemAt(0).widget();controls=first.layout().itemAt(2).layout()
            controls.itemAt(2).widget().click();app.processEvents()
            self.assertEqual(len(panel.files),9)
            self.assertIn('9',panel.attach_label.text())
    def test_task_panel_shows_persisted_wait_and_last_headless_pass(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        from PySide6 import QtWidgets as W
        from rkt_client import settings
        from rkt_client.headless import Control
        from rkt_client.project_ui import ProjectPanels
        from rkt_client.turn_core import PermissionPending
        app=W.QApplication.instance() or W.QApplication([])
        with tempfile.TemporaryDirectory() as directory,patch.object(settings,'ROOT',Path(directory)):
            control=Control()
            control.record_pass('finished')
            with self.assertRaises(PermissionPending):control.approve('request','chat','file','private detail')
            chat={'id':'chat','mode':'professional','execution':'client','project':directory,
                  'task_state':{'permission_continuations':{'digest':{'identity':'request'}},
                                'active_node':'working','plan':{
                                    'working':{'title':'Inspect','after':[],'status':'pending'},
                                    'waiting':{'title':'Deploy','after':[],'status':'blocked','reason':'Requires input'}}}}
            panel=SimpleNamespace(cid='chat',store=SimpleNamespace(chat=lambda _:chat),_task_items=[],
                                  task_executor=W.QLabel(),task_permissions=W.QLabel(),task_count=W.QLabel(),
                                  task_status=W.QLabel(),task_meter=W.QProgressBar(),task_list=W.QListWidget(),
                                  render_supervisor_connection=lambda _:None)
            ProjectPanels.render_task_panel(panel,chat,force=True)
            self.assertIn('завершён',panel.task_executor.text())
            self.assertEqual(panel.task_permissions.text(),'Ожидают решения: file')
            self.assertIn('Выбран исполнителем',panel.task_list.item(0).text())
            self.assertIn('Requires input',panel.task_list.item(1).text())
            self.assertTrue(control.decide('request','chat',True))
            ProjectPanels.render_task_panel(panel,chat,force=True)
            self.assertEqual(panel.task_permissions.text(),'')
        app.processEvents()

    def test_supervisor_probe_uses_authorized_compute_and_ignores_stale_reply(self):
        from types import SimpleNamespace
        from PySide6 import QtWidgets as W
        from rkt_client.project_ui import ProjectPanels
        app=W.QApplication.instance() or W.QApplication([])
        local={'id':'local','kind':'managed','label':'Primary','address':'https://primary.invalid','domain':'RKT'}
        foreign={'id':'foreign','kind':'managed','label':'Foreign','address':'https://foreign.invalid','domain':'external environment'}
        space={'domain':'RKT','allowed':['local','foreign']}
        coordination={'supervisor_enabled':True,'supervisor_verification':'balanced'}
        requests=[]
        panel=SimpleNamespace(cid='chat',task_supervisor=W.QLabel(),
                              profiles={'local':local,'foreign':foreign},
                              store=SimpleNamespace(space=lambda _:space,supervisor_settings=lambda *_:coordination),
                              backend_for=lambda profile:SimpleNamespace(supervisor_status=lambda:profile),
                              async_call=lambda fn,success,error,guard:requests.append((fn,success)))
        chat={'id':'chat','space':'space','project':'project','compute':'local','execution':'client'}
        ProjectPanels.render_supervisor_connection(panel,chat)
        probe,callback=requests.pop()
        self.assertEqual(probe()['id'],'local')
        chat['execution']='server'
        panel._supervisor_probe_key=None
        ProjectPanels.render_supervisor_connection(panel,chat)
        probe,callback=requests.pop()
        self.assertEqual(probe()['id'],'local')
        panel.cid='next'
        callback({'enabled':True,'model':'stale-model'})
        self.assertNotIn('stale-model',panel.task_supervisor.text())
        panel.cid='chat'
        callback({'enabled':True,'model':'reviewer'})
        self.assertIn('API доступен · модель reviewer',panel.task_supervisor.text())
        chat['compute']='foreign';panel._supervisor_probe_key=None
        ProjectPanels.render_supervisor_connection(panel,chat)
        probe,_=requests.pop()
        self.assertEqual(probe()['id'],'foreign')
        app.processEvents()

    def test_adjacent_identical_supervisor_cards_are_grouped_without_merging_tasks(self):
        from rkt_client.live_feed import Timeline
        timeline=Timeline()
        def append(task):
            key=(task,'verify','Supervisor')
            row=timeline.append(kind='action',title='Supervisor',text='Same check',supervisor_key=key)
            timeline.group_supervisor(row,key)
        append('task-one')
        append('task-one')
        append('task-two')
        self.assertEqual(timeline.rowCount(),2)
        self.assertEqual(timeline.rows[0]['title'],'Supervisor · 2')
        self.assertEqual(timeline.rows[1]['title'],'Supervisor')

    def test_native_workspace(self):
        import sys
        from rkt_client.qt_smoke import main
        self.assertEqual(main(),0)
        self.assertNotIn('tkinter',sys.modules)
