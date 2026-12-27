import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from rkt_control.service import Queue
from rkt_control.job_store import JobStore
from rkt_control.supervisor import Supervisor


class PersistenceTests(unittest.TestCase):
    def test_failed_live_edit_preserves_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=JobStore(Path(tmp)/'jobs')
            store.save(dict(id='one',state='queued',operation='agent',created=1))
            row=store['one']
            row.update(state='running',started=2)
            with patch.object(store,'_write',side_effect=sqlite3.OperationalError('busy')):
                with self.assertRaises(sqlite3.OperationalError):
                    store.save(row)
            self.assertIs(row,store['one'])
            self.assertEqual(row,JobStore(store.root)['one'])
            self.assertNotIn('started',row)

    def test_worker_storage_failure(self):
        for lane,operation in [('cpu','video_trim'),('gpu','agent')]:
            for stage in ('running','progress','done','failed'):
                with self.subTest(lane=lane,stage=stage), tempfile.TemporaryDirectory() as tmp:
                    effects=[]
                    class Runtime:
                        settings={'queue_limit':4}
                        def validate(self,req):return dict(req,mode='fast',params={})
                        def execute(self,job,progress):
                            progress('working')
                            effects.append(job['id'])
                            if stage=='failed':raise ValueError('external failure')
                            return {'ok':True}
                    q=Queue(Path(tmp)/'jobs',Runtime())
                    ident=q.add({'operation':operation})['id']
                    original=q.items._write
                    def write(db,row):
                        if row['state']==stage or (stage=='progress' and row.get('progress')):
                            raise sqlite3.OperationalError('disk full')
                        original(db,row)
                    try:
                        with patch.object(q.items,'_write',side_effect=write):
                            q.start_worker(lane,1)
                            with q.cv:
                                self.assertTrue(q.cv.wait_for(lambda:q.storage_fault,timeout=4))
                            self.assertTrue(q.lifecycle()['workers'][lane+'-queue-1'])
                            self.assertTrue(q.draining)
                            with self.assertRaises(ValueError):q.drain(False)
                            self.assertEqual(effects,[ident] if stage in ('done','failed') else [])
                            self.assertEqual(q.get(ident)['state'],'queued' if stage=='running' else 'running')
                    finally:
                        q.close()
                        for worker in q.workers:worker.join(3)
                    self.assertEqual(JobStore(q.root)[ident]['state'],'queued' if stage=='running' else 'interrupted')


class ColdRunnerTests(unittest.TestCase):
    def test_fast_answer_only(self):
        role=Supervisor()
        packet={'trigger':'answer','task':'a','verification':'fast','draft':'2+2=5'}
        with patch.object(role,'config',return_value={'enabled':True}), patch.object(role,'prepare',side_effect=TimeoutError) as prepare, patch.object(role,'request') as request:
            self.assertEqual(role.review(packet)['action'],'verify')
            self.assertEqual(role.review(dict(packet,draft='2+2=4'))['action'],'pass')
            prepare.assert_not_called()
            self.assertEqual(role.completed,2)
            for trigger in ('completion','permission'):
                self.assertFalse(role.review(dict(packet,trigger=trigger))['available'])
            self.assertEqual(prepare.call_count,2)
            request.assert_not_called()
            self.assertFalse(any(role.queue_status()))
            role.halted=True
            self.assertFalse(role.review(packet)['available'])

class StreamTests(unittest.TestCase):
    def test_compact_snapshot_and_journal_loss(self):
        from rkt_control.desktop import Desktop
        from types import SimpleNamespace
        import json
        with tempfile.TemporaryDirectory() as tmp:
            q=Queue(Path(tmp)/'jobs',SimpleNamespace(settings={}))
            d=Desktop(Path(tmp)/'chats',q)
            cid='a'*32
            (d.root/(cid+'.json')).write_text('{}')
            self.assertEqual(d.snapshot(cid)['cursor'],0)
            for i in range(12):
                q.save(dict(id=str(i),operation='desktop_chat',created=i,params={'chat':cid},
                    state='running' if i==2 else 'done',result={'session_status':'done'}))
            self.assertEqual(len(d.snapshot(cid)['turns']),12)
            self.assertEqual(q.items.turn_page(cid,2,2)[0]['id'],'9')
            with patch.object(q.items,'for_chat',side_effect=AssertionError):
                self.assertEqual([r['id'] for r in d.snapshot(cid,compact=True)['turns']],['2','11'])
            with self.assertRaises(ValueError):d.snapshot(cid,900)
            path=d.root/(cid+'.jsonl')
            path.write_bytes(b'{}\n{')
            self.assertEqual(d.snapshot(cid)['cursor'],3)
            with self.assertRaises(ValueError):d.snapshot(cid,1)
            with self.assertRaises(ValueError):d.snapshot(cid,900)
            d.append(cid,'text','11',text='ok')
            page=d.snapshot(cid,3,compact=True)
            self.assertEqual(page['from_cursor'],3)
            self.assertEqual(len(page['events']),1)
            self.assertEqual(page['events'][0]['text'],'ok')

    def test_transport_retry_ceiling_and_manual_resume(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            q=Queue(Path(tmp)/'jobs',SimpleNamespace(settings={}))
            q.desktop=Mock()
            q.desktop.execute.return_value={'retry_transport':True}
            q.save(dict(id='x',operation='desktop_chat',created=1,params={'chat':'a'},
                        state='queued',transport_retries=6))
            try:
                q.start_worker('gpu',1)
                with q.cv:
                    self.assertTrue(q.cv.wait_for(lambda:q.get('x')['state']=='paused',timeout=4))
                    q.drain()
                    self.assertEqual(q.get('x')['result']['resume_hint'],'transport')
                    self.assertEqual(q.resume('x')['transport_retries'],0)
                    self.assertEqual(q.get('x')['auto_resume'],'transport')
                q.desktop.execute.assert_called_once()
            finally:
                q.close()
                for worker in q.workers:worker.join(3)

class ObserverTests(unittest.TestCase):
    def test_sampler_failure_preserves_previous_measurement(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            runtime=SimpleNamespace(settings={})
            q=Queue(Path(tmp)/'jobs',runtime)
            q.telemetry={'sampled_at':123,'cpu':{'percent':7}}
            def failed():
                q.closed.set()
                raise OSError('private diagnostic')
            runtime.status=failed
            q.monitor()
            self.assertEqual(q.telemetry['sampled_at'],123)
            self.assertEqual(q.telemetry['cpu']['percent'],7)
            self.assertEqual(q.telemetry['error'],'OSError')
            self.assertNotIn('private diagnostic',str(q.telemetry))

    def test_public_depth_includes_cpu_and_hides_other_owner(self):
        from types import SimpleNamespace
        import time
        with tempfile.TemporaryDirectory() as tmp:
            q=Queue(Path(tmp)/'jobs',SimpleNamespace(settings={}))
            q.save(dict(id='private-id',operation='video_trim',created=time.time()-15,
                        state='queued',desktop_owner='other'))
            summary=q.owner_queue('one')
            self.assertEqual(summary['queued'],1)
            self.assertGreaterEqual(summary['oldest_wait_seconds'],15)
            self.assertEqual(summary['own'],[])
            self.assertNotIn('private-id',str(summary))
