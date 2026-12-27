"""Opt-in native Qt smoke test. Uses only synthetic data and a temporary token DB.
Run from Server with its Python: python -m rkt_control.qt_smoke
No requests to the deployed service, no changes to its settings, tokens or jobs.
"""
import os
import tempfile
import time
import sys
import threading
import json
from pathlib import Path


def main():
    os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
    from PySide6 import QtCore as C, QtWidgets as W, QtTest
    from .qt_gui import Window, select, selected, metric_values
    from rkt_qt.models import RecordTable, RecordList, fill, table
    from rkt_qt.tasks import TaskRunner
    from .tokens import Tokens
    app=W.QApplication([])
    with tempfile.TemporaryDirectory() as temp:
        root=Path(temp)
        (root/"config.example.json").write_bytes((Path(__file__).resolve().parents[1]/"config.example.json").read_bytes())
        C.QSettings.setDefaultFormat(C.QSettings.Format.IniFormat)
        C.QSettings.setPath(C.QSettings.Format.IniFormat,C.QSettings.Scope.UserScope,str(root))
        calls=[];jid='a'*32;desktop='b'*32
        status={'server':'SMOKE','domain':'RKT','profile':{'profile':'professional','target':'image','warm':True,'restore':True},'gpu':[{'name':'TEST GPU','used_mib':'4000','total_mib':'10240','utilization':'37','temperature':'42','power_w':'75'}],'ram':{'used_mib':8192,'total_mib':65536},'cpu':{'percent':19,'logical':16},'generation':{'last':{'tokens_per_second':24.5,'at':time.time(),'model':'test'}},'llm':{'ok':True,'model':'test','resident':[{'name':'test'}]},'comfy':{'ok':True,'running':0,'pending':0},'scripts':['demo'],'jobs':[{'id':jid,'operation':'agent','state':'queued','mode':'professional','priority':0},{'id':desktop,'operation':'desktop_chat','state':'running','mode':'professional'}],'lifecycle':{'draining':False,'active_jobs':1,'direct_requests':0,'queued':1}}
        def api(path,body=None,timeout=8):
            calls.append((path,body))
            if path=='/v1/status':return status
            if path.startswith('/v1/metrics/history'):
                samples=[dict(status,at=time.time()-60),dict(status,at=time.time())]
                if path.endswith('limit=2880'):samples[:0]=[dict(status,at=time.time()-8000),dict(status,at=time.time()-3500)]
                return {'samples':samples}
            if path=='/v1/models?details=1' and body is None:return {'models':[{'id':'test','backend':'ollama','resident':True,'configured':True,'pinned':True,'vram_bytes':100*2**20}], 'configured':'test','context':65536}
            return {'id':jid,'state':'queued'}
        store=Tokens(root/'devices.json');store.issue_mfa('Тестовое устройство')
        w=Window(api=api,root=root,auto_poll=False,token_store=lambda:store)
        def pump():app.processEvents();time.sleep(.01)
        def wait(pred):
            end=time.monotonic()+3
            while not pred() and time.monotonic()<end:pump()
            assert pred(),'Timed out waiting for Qt UI'
        assert 'tkinter' not in sys.modules, 'Server GUI imported Tkinter'
        w.show();pump()
        for view in w.saved_tables().values():assert isinstance(view.model(),RecordTable)
        testers=[QtTest.QAbstractItemModelTester(view.model(),QtTest.QAbstractItemModelTester.FailureReportingMode.Fatal,w) for view in w.saved_tables().values()]
        # A separate native model exercises real inserts, updates, moves, removals and selection identity.
        view=table(['Название','Состояние']);tester=QtTest.QAbstractItemModelTester(view.model(),QtTest.QAbstractItemModelTester.FailureReportingMode.Fatal,view)
        fill(view,[('a',['A','queued']),('b',['B','running'])]);view.selectRow(1);assert selected(view)=='b'
        reset=QtTest.QSignalSpy(view.model().modelReset);changed=QtTest.QSignalSpy(view.model().dataChanged)
        assert not fill(view,[('a',['A','queued']),('b',['B','running'])]);assert changed.count()==0
        fill(view,[('b',['B','done']),('c',['C','queued'])]);assert selected(view)=='b' and changed.count()==1 and reset.count()==0
        fill(view,[('c',['C','queued']),('b',['B','done'])]);assert selected(view)=='b' and reset.count()==0
        fill(view,[('c',['C','queued'])]);assert selected(view) is None
        # A worker may block without blocking the Qt event loop. Same key is not enqueued twice.
        release=threading.Event();delivered=[];ping=[]
        assert w.dispatch('test-blocked',lambda:release.wait(2),lambda r:delivered.append(r))
        assert not w.dispatch('test-blocked',lambda:False)
        C.QTimer.singleShot(0,lambda:ping.append(True));wait(lambda:bool(ping));release.set();wait(lambda:bool(delivered));assert delivered==[True]
        w.poll();wait(lambda:w.online);assert metric_values(status)[4]==24.5
        w.set_page(0)
        w.resize(1366,768);pump()
        assert w.metric_columns==4
        wait(lambda:len(w.overview_chart.samples)==3)
        assert w.overview_chart.timestamp(w.overview_chart.times[0]) in w.period_note.text()
        select(w.span,900);wait(lambda:len(w.overview_chart.samples)==2)
        select(w.span,86400);wait(lambda:len(w.overview_chart.samples)==4)
        assert w.overview_chart.timestamp(w.overview_chart.times[-1]) in w.period_note.text()
        assert w.queue_preview.model().rowCount()==2
        w.overview_chart.grab()
        from PySide6 import QtGui as G
        for metric,_,_ in w.metric_widgets:
            assert metric.font().featureValue(G.QFont.Tag('tnum'))==1
        w.resize(940,720);pump()
        assert w.metric_columns<=2
        field=w.sfields['port'][0]
        old_port=field.text()
        field.setText('65536')
        assert not w.validate_numbers() and not field.validation.isHidden()
        assert '65535' in field.validation.text()
        field.setText(old_port)
        assert field.validation.isHidden()
        w.error('Traceback (fixture)\nBearer synthetic_value')
        assert 'Traceback' not in w.footer.text() and 'synthetic_value' not in w.last_error
        assert 'Traceback' in w.last_error and w.error_btn.isEnabled()
        w.offline('fixture')
        assert 'fixture' not in w.footer.text() and w.last_error=='fixture'
        w.update_status({'server':'TEST','error':'partial'})
        assert 'Ошибка телеметрии' in w.footer.text()
        assert 'LLM: нет данных' in w.runtime_label.text()
        assert w.metric_widgets[0][2].value()<0
        w.update_status(dict(status,cpu={'percent':0}))
        assert w.metric_widgets[0][2].value()==0
        assert 'Ошибка телеметрии' not in w.footer.text()
        w.notify('fixture')
        w.update_status(status)
        assert w.footer.text()=='fixture'
        assert w.metric_widgets[0][0].text()=='19%'
        w.set_page(1);wait(lambda:'test' in w.models);w.model_table.selectRow(0);pump();assert w.model_load.isEnabled();w.model_load.click();wait(lambda:any(p=='/v1/models' and b=={'model':'test','action':'load'} for p,b in calls));wait(lambda:'mut:api' not in w.pending)
        w.set_page(2);w.job_table.selectRow(0);pump();assert selected(w.job_table)==jid and w.pause_btn.isEnabled();w.job_table.selectRow(1);pump();assert selected(w.job_table)==desktop and w.cancel_btn.isEnabled()
        w.set_page(3);select(w.op,'video_trim');pump();assert w.source.isVisible() and w.duration.isVisible() and not w.prompt.isVisible();w.source.setText('test.mp4');w.submit_btn.click();wait(lambda:any(p=='/v1/jobs' and b and b.get('operation')=='video_trim' for p,b in calls));wait(lambda:'mut:api' not in w.pending)
        w.set_page(4);wait(lambda:len(w.chart.samples)==2);w.chart.grab()
        old=w.chart.samples
        w.chart.set_samples([{'at':1,'cpu':{'percent':0}},{'at':2},{'at':3,'cpu':{'percent':100}}])
        left,right=w.chart.axis()
        assert 'CPU %: 0.0' in w.chart.sample_text(left)
        assert w.chart.sample_text((left+right)/2).count('—')==5
        assert 'CPU %: 100.0' in w.chart.sample_text(right)
        w.chart.set_samples(old)
        w.set_page(5);wait(lambda:w.device_table.model().rowCount()==1);assert 'Тестовое устройство'==w.device_table.model().index(0,0).data()
        # Diagnostic pages do not execute external commands in this smoke test.
        w.process_sampler.sample=lambda:[('pid-1',['Ollama','1','ollama.exe','3.0%','240 МиБ','—'])]
        w.set_page(8);wait(lambda:w.process_table.model().rowCount()==1);assert w.gpu_table.model().rowCount()==1
        (root/'runtime').mkdir(exist_ok=True);(root/'runtime/service.err.log').write_text('ordinary line\nERROR test marker',encoding='utf-8')
        w.set_page(9);wait(lambda:'ERROR test marker' in w.log_text.toPlainText());w.log_filter.setText('ERROR');assert w.log_text.toPlainText()=='ERROR test marker'
        # Theme and compact layout: no production screenshots or settings.
        for theme in ('Light','Dark'):
            w.theme=theme;w.apply_theme();w.resize(900,650);w.set_page(0);pump();assert w.apply_btn.isVisible();w.grab()
        w.offline('test disconnect');assert not w.apply_btn.isEnabled() and w.metric_widgets[0][0].text()=='—';w.update_status(status);assert w.apply_btn.isEnabled()
        w.quit();pump()
    print('Qt server GUI smoke: OK (synthetic API, temporary token DB)')


if __name__=='__main__':main()


