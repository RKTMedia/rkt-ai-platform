import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')

import shutil
import tempfile
import time
import unittest
from pathlib import Path

from PySide6 import QtCore as C, QtWidgets as W

from rkt_control.qt_gui import Window, job_permissions
from rkt_control.service import ROOT
from rkt_control.tokens import Tokens


class QtJobs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=W.QApplication.instance() or W.QApplication([])

    def pump_until(self,predicate,timeout=3):
        end=time.monotonic()+timeout
        while not predicate() and time.monotonic()<end:
            self.app.processEvents();time.sleep(.01)
        self.app.processEvents()
        self.assertTrue(predicate(),'Qt operation timed out')

    def test_operator_actions_match_queue_contract(self):
        self.assertTrue(job_permissions({'operation':'agent','state':'queued'},True,False)['pause'])
        self.assertFalse(job_permissions({'operation':'inference','state':'queued'},True,False)['pause'])
        chat=job_permissions({'operation':'desktop_chat','state':'running'},True,False)
        self.assertTrue(chat['pause']);self.assertTrue(chat['cancel'])
        paused=job_permissions({'operation':'desktop_chat','state':'paused','started':10,'resumable':True},True,False)
        self.assertTrue(paused['resume'])
        self.assertFalse(job_permissions({'operation':'desktop_chat','state':'paused','started':10,'resumable':False},True,False)['resume'])
        inference=job_permissions({'operation':'inference','state':'running'},True,False)
        self.assertFalse(inference['pause']);self.assertFalse(inference['resume']);self.assertTrue(inference['cancel'])
        self.assertFalse(job_permissions({'operation':'script','state':'running'},True,False)['cancel'])

    def test_queue_page_displays_owner_and_actions_call_operator_api(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            shutil.copyfile(ROOT/'config.example.json',root/'config.example.json')
            C.QSettings.setDefaultFormat(C.QSettings.Format.IniFormat)
            C.QSettings.setPath(C.QSettings.Format.IniFormat,C.QSettings.Scope.UserScope,str(root))
            ids={'chat':'a'*32,'paused':'b'*32,'inference':'c'*32}
            jobs=[
                {'id':ids['chat'],'owner':'device-chat','operation':'desktop_chat','mode':'professional','state':'running','priority':0,'progress':'Supervisor processing','resumable':False,'pause_requested':False},
                {'id':ids['paused'],'owner':'device-paused','operation':'desktop_chat','mode':'professional','state':'paused','priority':0,'progress':'Waiting for approval','started':10,'resumable':True,'pause_requested':False},
                {'id':ids['inference'],'owner':'device-inference','operation':'inference','mode':'inference','state':'running','priority':0,'progress':'Generating','resumable':False,'pause_requested':False},
            ]
            calls=[]
            status={'server':'QT-TEST','domain':'RKT','profile':{},'gpu':[],'ram':{},'cpu':{},'generation':{},'llm':{'ok':True,'resident':[]},'comfy':{},'jobs':[],'lifecycle':{'draining':False,'active_jobs':2,'direct_requests':1,'queued':0}}
            status['jobs']=[{key:value for key,value in job.items() if key not in ('owner','resumable','pause_requested')} for job in jobs]
            def api(path,body=None,timeout=8):
                calls.append((path,body))
                if path.startswith('/v1/jobs?all=1'):
                    return {'jobs':jobs,'total':len(jobs),'next_offset':None}
                if path=='/v1/status':return status
                if path.startswith('/v1/operator/jobs/') and body is not None:
                    return {'id':path.split('/')[-2],'state':'running' if path.endswith('/pause') else 'queued'}
                return {}
            window=Window(api=api,root=root,auto_poll=False,token_store=lambda:Tokens(root/'devices.json'))
            try:
                from rkt_control import __version__
                self.assertGreater(window.width(),0)
                self.assertGreater(window.height(),0)
                self.assertTrue(any(__version__ in label.text() for label in window.findChildren(W.QLabel)))
                window.online=True
                window.load_job_page()
                self.pump_until(lambda:window.job_table.model().rowCount()==3)
                model=window.job_table.model()
                headers=[model.headerData(i,C.Qt.Orientation.Horizontal) for i in range(model.columnCount())]
                self.assertIn('Владелец',headers)
                owner_col=headers.index('Владелец')
                progress_col=headers.index('Последнее событие')
                rendered={model.data(model.index(i,owner_col)):model.data(model.index(i,progress_col)) for i in range(model.rowCount())}
                self.assertEqual(rendered['device-chat'],'Supervisor processing')
                self.assertEqual(rendered['device-paused'],'Waiting for approval')
                self.assertEqual(rendered['device-inference'],'Generating')

                row=next(i for i,item in enumerate(model.rows) if item[0]==ids['chat'])
                window.job_table.selectRow(row);self.app.processEvents()
                self.assertTrue(window.pause_btn.isEnabled())
                window.pause_btn.click()
                self.pump_until(lambda:any(path.endswith('/pause') for path,_ in calls))
                self.pump_until(lambda:'mut:api' not in window.pending)

                row=next(i for i,item in enumerate(model.rows) if item[0]==ids['paused'])
                window.job_table.selectRow(row);self.app.processEvents()
                self.assertTrue(window.resume_btn.isEnabled())
                window.resume_btn.click()
                self.pump_until(lambda:any(path.endswith('/resume') for path,_ in calls))
                self.pump_until(lambda:'mut:api' not in window.pending)

                row=next(i for i,item in enumerate(model.rows) if item[0]==ids['inference'])
                window.job_table.selectRow(row);self.app.processEvents()
                self.assertFalse(window.pause_btn.isEnabled());self.assertTrue(window.cancel_btn.isEnabled())
                window.cancel_btn.click()
                self.pump_until(lambda:any(path.endswith('/cancel') for path,_ in calls))
                self.pump_until(lambda:'mut:api' not in window.pending)
                self.assertEqual([path.rsplit('/',1)[-1] for path,_ in calls if '/v1/operator/jobs/' in path and path.rsplit('/',1)[-1] in ('pause','resume','cancel')],['pause','resume','cancel'])
            finally:
                window.quit();self.app.processEvents()


if __name__=='__main__':unittest.main()
