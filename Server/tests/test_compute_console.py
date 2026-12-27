import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


MODULE=Path(__file__).resolve().parents[1]/'compute_console.py'
spec=importlib.util.spec_from_file_location('compute_console',MODULE)
console=importlib.util.module_from_spec(spec)
spec.loader.exec_module(console)
DESKTOP_MODULE=MODULE.parents[1]/'packaging'/'Test-DesktopApi.py'
desktop_spec=importlib.util.spec_from_file_location('test_desktop_api_acceptance',DESKTOP_MODULE)
desktop_acceptance=importlib.util.module_from_spec(desktop_spec)
desktop_spec.loader.exec_module(desktop_acceptance)


class ComputeConsoleTests(unittest.TestCase):
    def test_totp_implementation_matches_rfc6238_sha1_vector(self):
        self.assertEqual(desktop_acceptance.totp_code('GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ',59,30,8,'sha1'),'94287082')

    def test_agent_smoke_uses_readonly_professional_job_and_checks_result(self):
        ident='a'*32
        calls=[]
        def fake_api(root,route,body=None,*,key=None,timeout=15):
            calls.append((route,body,key,timeout))
            if route=='/v1/status':
                return {'llm':{'ok':True},'lifecycle':{'active_jobs':0,'queued':0}}
            if route=='/v1/jobs':
                return {'id':ident,'state':'queued'}
            if route=='/v1/jobs/'+ident:
                return {'id':ident,'state':'done','result':{'answer':'RKT_AGENT_API_SMOKE_OK'}}
            if route=='/v1/supervisor':
                return {'enabled':True,'model':'test-supervisor'}
            raise AssertionError(route)
        with patch.object(console,'api',side_effect=fake_api):
            result=console.agent_smoke(Path('unused'),timeout=30)
        submission=next(c for c in calls if c[0]=='/v1/jobs')
        self.assertEqual(submission[1]['operation'],'agent')
        self.assertEqual(submission[1]['mode'],'professional')
        self.assertEqual(submission[1]['params']['permissions'],'readonly')
        self.assertNotIn('context',submission[1]['params'])
        self.assertTrue(submission[2].startswith('agent-smoke:'))
        self.assertTrue(result['answer_verified'])
        self.assertEqual(result['job_state'],'done')

    def test_agent_smoke_rejects_unhealthy_backend(self):
        with patch.object(console,'api',return_value={'llm':{'ok':False}}):
            with self.assertRaisesRegex(RuntimeError,'Main backend'):
                console.agent_smoke(Path('unused'),timeout=30)

    def test_agent_smoke_fails_when_job_does_not_return_marker(self):
        ident='b'*32
        def fake_api(root,route,body=None,*,key=None,timeout=15):
            if route=='/v1/status':return {'llm':{'ok':True},'lifecycle':{}}
            if route=='/v1/jobs':return {'id':ident,'state':'queued'}
            if route=='/v1/jobs/'+ident:return {'id':ident,'state':'done','result':{'answer':'wrong'}}
            if route=='/v1/supervisor':return {'enabled':True}
            raise AssertionError(route)
        with patch.object(console,'api',side_effect=fake_api):
            with self.assertRaisesRegex(RuntimeError,'answer_verified'):
                console.agent_smoke(Path('unused'),timeout=30)

    def test_agent_cancel_smoke_cancels_only_when_queue_is_idle(self):
        ident='c'*32
        calls=[]
        def fake_api(root,route,body=None,*,key=None,timeout=15):
            calls.append((route,body,key))
            if route=='/v1/status':
                return {'llm':{'ok':True},'lifecycle':{'active_jobs':0,'queued':0}}
            if route=='/v1/jobs':
                return {'id':ident,'state':'queued'}
            if route=='/v1/jobs/'+ident+'/cancel':
                return {'id':ident,'state':'cancelled'}
            if route=='/v1/jobs/'+ident:
                return {'id':ident,'state':'cancelled'}
            raise AssertionError(route)
        with patch.object(console,'api',side_effect=fake_api):
            result=console.agent_cancel_smoke(Path('unused'),timeout=30)
        submission=next(c for c in calls if c[0]=='/v1/jobs')
        self.assertEqual(submission[1]['params']['permissions'],'readonly')
        self.assertTrue(submission[2].startswith('agent-cancel-smoke:'))
        self.assertEqual(result['job_state'],'cancelled')

    def test_agent_cancel_smoke_refuses_to_interfere_with_busy_queue(self):
        with patch.object(console,'api',return_value={'llm':{'ok':True},'lifecycle':{'active_jobs':1,'queued':0}}):
            with self.assertRaisesRegex(RuntimeError,'queue is busy'):
                console.agent_cancel_smoke(Path('unused'),timeout=30)

    def test_agent_concurrency_smoke_verifies_isolated_jobs_and_empty_queue(self):
        ids=('d'*32,'e'*32)
        markers=('RKT_AGENT_CONCURRENCY_A_OK','RKT_AGENT_CONCURRENCY_B_OK')
        submitted=[]
        def fake_api(root,route,body=None,*,key=None,timeout=15):
            if route=='/v1/status':
                return {'llm':{'ok':True},'lifecycle':{'active_jobs':0,'queued':0}}
            if route=='/v1/jobs':
                index=len(submitted);submitted.append((body,key));return {'id':ids[index],'state':'queued'}
            if route in ('/v1/jobs/'+ids[0],'/v1/jobs/'+ids[1]):
                index=ids.index(route.rsplit('/',1)[1])
                return {'id':ids[index],'state':'done','result':{'answer':markers[index]}}
            raise AssertionError(route)
        with patch.object(console,'api',side_effect=fake_api):
            result=console.agent_concurrency_smoke(Path('unused'),timeout=30)
        self.assertEqual(len(submitted),2)
        self.assertTrue(all(x[0]['params']['permissions']=='readonly' for x in submitted))
        self.assertTrue(all(x[1].startswith('agent-concurrency-smoke:') for x in submitted))
        self.assertTrue(all(x['answer_verified'] for x in result['jobs']))

    def test_agent_concurrency_smoke_refuses_to_interfere_with_busy_queue(self):
        with patch.object(console,'api',return_value={'llm':{'ok':True},'lifecycle':{'active_jobs':0,'queued':1}}):
            with self.assertRaisesRegex(RuntimeError,'queue is busy'):
                console.agent_concurrency_smoke(Path('unused'),timeout=30)

    def test_agent_batch_smoke_verifies_all_readonly_markers_and_drains_queue(self):
        ids=tuple(f'{index:032x}' for index in range(1,5))
        submitted=[]
        def fake_api(root,route,body=None,*,key=None,timeout=15):
            if route=='/v1/status':
                return {'llm':{'ok':True},'lifecycle':{'active_jobs':0,'queued':0}}
            if route=='/v1/jobs':
                index=len(submitted);submitted.append((body,key));return {'id':ids[index],'state':'queued'}
            if route in tuple('/v1/jobs/'+ident for ident in ids):
                index=ids.index(route.rsplit('/',1)[1])
                prompt=submitted[index][0]['params']['task']
                marker=prompt.rsplit(' ',1)[-1]
                return {'id':ids[index],'state':'done','result':{'answer':marker}}
            raise AssertionError(route)
        with patch.object(console,'api',side_effect=fake_api):
            result=console.agent_batch_smoke(Path('unused'),count=4,timeout=30)
        self.assertEqual(len(submitted),4)
        self.assertTrue(all(x[0]['operation']=='agent' and x[0]['params']['permissions']=='readonly' for x in submitted))
        self.assertTrue(all(x[1].startswith('agent-batch-smoke:') for x in submitted))
        self.assertTrue(all(item['answer_verified'] for item in result['jobs']))
        self.assertEqual((result['active_jobs'],result['queued_jobs']),(0,0))

    def test_agent_batch_smoke_rejects_bad_count_and_busy_queue(self):
        with self.assertRaisesRegex(ValueError,'between 2 and 12'):
            console.agent_batch_smoke(Path('unused'),count=13)
        with patch.object(console,'api',return_value={'llm':{'ok':True},'lifecycle':{'active_jobs':1,'queued':0}}):
            with self.assertRaisesRegex(RuntimeError,'queue is busy'):
                console.agent_batch_smoke(Path('unused'),count=4)

    def test_agent_batch_smoke_rejects_marker_leakage(self):
        ids=('f'*32,'a'*31+'b')
        submitted=[]
        def fake_api(root,route,body=None,*,key=None,timeout=15):
            if route=='/v1/status':return {'llm':{'ok':True},'lifecycle':{'active_jobs':0,'queued':0}}
            if route=='/v1/jobs':
                index=len(submitted);submitted.append(body);return {'id':ids[index],'state':'queued'}
            if route in tuple('/v1/jobs/'+ident for ident in ids):
                index=ids.index(route.rsplit('/',1)[1])
                markers=[item['params']['task'].rsplit(' ',1)[-1] for item in submitted]
                answer=markers[index] if index else markers[index]+' '+markers[1]
                return {'id':ids[index],'state':'done','result':{'answer':answer}}
            raise AssertionError(route)
        with patch.object(console,'api',side_effect=fake_api):
            with self.assertRaisesRegex(RuntimeError,'cross_job_markers'):
                console.agent_batch_smoke(Path('unused'),count=2,timeout=30)


if __name__=='__main__':
    unittest.main()
