import json,tempfile,time,threading,unittest,urllib.request,urllib.error
from pathlib import Path
from unittest.mock import Mock
from rkt_control.service import Queue,Server
from rkt_control.desktop import Desktop
from rkt_control.tokens import Tokens,totp
from rkt_control.job_store import JobStore

class V33(unittest.TestCase):
    def test_import_history_restart(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/'jobs';root.mkdir();j={'id':'a'*32,'operation':'desktop_chat','params':{'chat':'b'*32},'mode':'professional','created':1,'state':'running','desktop_owner':'owner','request_owner':'owner','request_key':'key'};(root/(j['id']+'.json')).write_text(json.dumps(j));s=JobStore(root);self.assertEqual(s[j['id']]['state'],'interrupted');self.assertEqual(s.request('owner','key')['id'],j['id']);self.assertEqual(s.for_chat('b'*32)[0]['id'],j['id']);self.assertEqual(s.latest_chats()[0]['id'],j['id']);self.assertEqual(s.page(True,'owner',None,10,0)[1],1);self.assertEqual(s.page(True,'other',None,10,0)[1],0)
            (root/(j['id']+'.json')).write_text(json.dumps(j|{'state':'done'}));self.assertEqual(JobStore(root)[j['id']]['state'],'interrupted')
    def test_priority_direct_cpu_and_cancel(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);rt=Mock();rt.settings={'queue_limit':20};rt.workspace=root/'work';rt.workspace.mkdir();q=Queue(root/'jobs',rt);high=q.enqueue({'operation':'image_create','mode':'quality','params':{},'priority':5});cpu=q.enqueue({'operation':'video_trim','mode':'quality','params':{}});direct='a'*32;q.start_direct(direct,'owner');order=[];gpu_enter=threading.Event();cpu_done=threading.Event();release=threading.Event();direct_enter=threading.Event()
            def run_job(job,progress,stopped=lambda:False):
                order.append(job['id'])
                if job['id']==high['id']:gpu_enter.set();release.wait(3)
                else:cpu_done.set()
                return {}
            rt.execute.side_effect=run_job
            def wait():q.wait_direct(direct);direct_enter.set();q.end_direct(direct)
            for fn,args in ((q.run,('gpu',)),(q.run,('cpu',)),(wait,())):threading.Thread(target=fn,args=args,daemon=True).start()
            try:
                self.assertTrue(gpu_enter.wait(2));self.assertTrue(cpu_done.wait(2));self.assertFalse(direct_enter.is_set());release.set();self.assertTrue(direct_enter.wait(3));other='c'*32;q.start_direct(other,'owner');q.cancel_direct(other,'owner');self.assertRaises(KeyboardInterrupt,q.wait_direct,other);q.end_direct(other)
            finally:release.set();q.close()
    def test_owned_jobs_permissions(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);rt=Mock();rt.settings={'queue_limit':20,'domain':'RKT'};rt.workspace=root/'work';rt.workspace.mkdir();q=Queue(root/'jobs',rt);q.desktop=Desktop(root/'chats',q);tokens=Tokens(root/'devices.json');a=tokens.issue('owner');b=tokens.issue('other');server=Server(('127.0.0.1',0),q,'admin',devices=tokens);threading.Thread(target=server.serve_forever,daemon=True).start();base=f'http://127.0.0.1:{server.server_port}';ident='a'*32;event=q.start_direct(ident,a.split('.')[0])
            def call(path,token,body=None):
                with urllib.request.urlopen(urllib.request.Request(base+path,data=None if body is None else json.dumps(body).encode(),headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'}),timeout=3) as r:return json.load(r)
            try:
                self.assertEqual(call('/desktop/v1/jobs',a)['jobs'][0]['id'],ident);self.assertEqual(call('/desktop/v1/jobs',b)['jobs'],[])
                with self.assertRaises(urllib.error.HTTPError):call('/desktop/v1/jobs/'+ident+'/cancel',b,{})
                self.assertFalse(event.is_set());call('/desktop/v1/jobs/'+ident+'/cancel',a,{});self.assertTrue(event.is_set())
            finally:q.end_direct(ident);q.close();server.shutdown();server.server_close()
