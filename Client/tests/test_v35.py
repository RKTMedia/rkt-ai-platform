import importlib.util,os,unittest
from rkt_client.model_display import model_row,capabilities,gib,find_job


class ModelPresentation(unittest.TestCase):
    def test_unknown_is_not_unloaded(self):
        row=model_row({'id':'model','resident':None,'pinned':True,'size_bytes':2**30,'capabilities':{'vision_configured':False,'tools':True}})
        self.assertEqual(row,('model','Неизвестно','Да','—','1.00 ГБ','—','—','—','tools'))
    def test_details(self):
        row=model_row({'id':'m','resident':True,'pinned':False,'vram_bytes':3*2**30,'architecture':'qwen','quantization':'Q4','context_limit':32768,'capabilities':['vision','tools']})
        self.assertEqual(row[1:4],('Да','Нет','3.00 ГБ'));self.assertEqual(row[5:],('qwen','Q4',32768,'vision, tools'))
        self.assertEqual(gib(None),'—');self.assertEqual(capabilities([]),'—')
    def test_job_pagination(self):
        class Api:
            def __init__(self):self.paths=[]
            def call(self,path,**kwargs):
                self.paths.append(path)
                if path.endswith('offset=0'):return {'jobs':[{'id':'other'}],'next_offset':100}
                return {'jobs':[{'id':'wanted','state':'done'}],'next_offset':None}
        api=Api();self.assertEqual(find_job(api,'wanted')['state'],'done');self.assertEqual(len(api.paths),2);self.assertIsNone(find_job(api,'absent'))
    def test_job_invalid_cursor(self):
        class Api:
            def call(self,*args,**kwargs):return {'jobs':[],'next_offset':0}
        self.assertIsNone(find_job(Api(),'missing'))


@unittest.skipUnless(importlib.util.find_spec('PySide6'),'Qt runtime unavailable')
class RedesignedGUI(unittest.TestCase):
    def test_dialog_shell_and_search(self):
        os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
        from PySide6 import QtWidgets as W
        from rkt_client.dialog_ui import dialog,form_section,table_search,action_row,decorate_button
        from rkt_client.qt_theme import apply,palette
        from rkt_client.native_dialogs import table,selected
        app=W.QApplication.instance() or W.QApplication([]);apply(app,palette());parent=W.QWidget();w,l=dialog(parent,'Вычислители и токены',(780,720));form=form_section(l,'Параметры');form.addRow('Адрес',W.QLineEdit());view,model=table(['Модель','В памяти'],w);q,count=table_search(l,view,model);l.addWidget(view);row=action_row(l);row.addWidget(decorate_button(W.QPushButton('Сохранить')));model.replace([('a',('alpha','Да')),('b',('beta','Нет'))]);w.show();app.processEvents();q.setText('beta');self.assertTrue(view.isRowHidden(0));self.assertFalse(view.isRowHidden(1));view.selectRow(1);self.assertEqual(selected(view,model),'b');q.clear();self.assertFalse(view.isRowHidden(0));self.assertTrue(w.footer_frame.isVisible());apply(app,palette('Light','Rose'));app.processEvents();self.assertFalse(w.grab().isNull());w.close();parent.close()
    def test_model_operation_completion(self):
        os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
        from PySide6 import QtWidgets as W
        from rkt_client.compute import Managed
        from rkt_client.operator_dialogs import OperatorDialogs
        from rkt_client.qt_theme import apply,palette
        app=W.QApplication.instance() or W.QApplication([]);apply(app,palette())
        class Api:
            def __init__(self):self.loaded=False;self.posts=[]
            def call(self,path,body=None,**kwargs):
                if body:self.posts.append(body);self.loaded=body['action']=='load';return {'id':'job'}
                if '/jobs?' in path:return {'jobs':[{'id':'job','state':'done'}]}
                return {'models':[{'id':'m','resident':self.loaded,'pinned':self.loaded}], 'configured':'m'}
        class Owner(OperatorDialogs):
            def async_call(self,fn,done,fail,guard=False):done(fn())
        owner=Owner();owner.window=W.QWidget();owner.pid='test';owner.profiles={'test':{'label':'Test'}};owner.backend=object.__new__(Managed);owner.backend.api=Api();owner.model_catalog();app.processEvents();w=owner.window.findChild(W.QDialog);view=w.findChild(W.QTableView);view.selectRow(0);load=next(b for b in w.findChildren(W.QPushButton) if b.text()=='Загрузить и закрепить');load.click();app.processEvents();self.assertEqual(owner.backend.api.posts,[{'model':'m','action':'load'}]);self.assertEqual(view.model().rows[0][1][1],'Да');w.close();owner.window.close()
