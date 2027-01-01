import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from rkt_control.supervisor import PROMPT, Supervisor, arithmetic


class SupervisorTests(unittest.TestCase):
    def test_skip_counts_exclude_observations_and_failed_reviews(self):
        role=Supervisor()
        packet={'trigger':'answer','task':'isolated','draft':'2+2=5','verification':'fast'}
        with patch.object(role,'config',return_value={'enabled':False}):
            role.review({'trigger':'observe'})
            role.review(packet)
            self.assertEqual(role.status()['skipped'],1)
        with patch.object(role,'config',return_value={'enabled':True,'idle_seconds':0}):
            with patch.object(role,'admit_review',return_value=None):
                role.review(packet)
            role.review(packet)
            with patch.object(role,'prepare',side_effect=RuntimeError('test')):
                role.review(dict(packet,verification='balanced'))
            state=role.status()
            self.assertEqual((state['skipped'],state['completed'],state['failed']),(2,1,1))

    def test_infrastructure_navigation_uses_direct_sqlite_and_lookup_is_optional(self):
        self.assertIn('query the navigation SQLite directly when available',PROMPT)
        self.assertIn('infrastructure_lookup is an optional shortcut',PROMPT)
        self.assertNotIn('use infrastructure_lookup first when supplied',PROMPT)

    def test_context_review_transports_research_and_engineering_brief(self):
        role=Supervisor()
        research=[{'tool':'read_file','arguments':{'path':'README.md'}}]
        brief={'assignment':'Reuse the existing scheduler','sources':['research_example']}
        replies=[{'action':'research','research':research},{'action':'pass','brief':brief}]
        outcomes=[{'choices':[{'message':{'content':json.dumps(reply)}}]} for reply in replies]
        packet={'trigger':'context','task':'example','revision':2,'event_id':'request',
                'research_tools':{'read_file':{'properties':{'path':{'type':'string'}}}}}
        with patch.object(role,'config',return_value={'enabled':True,'model':'test'}), \
                patch.object(role,'prepare'), patch.object(role,'request',side_effect=outcomes):
            self.assertEqual(role.review(packet)['research'],research)
            result=role.review({**packet,'research_rounds_left':0})
        role.cancel_idle()
        self.assertEqual(result['brief'],brief)
        self.assertEqual(result['event_id'],'request')

    def test_observation_batch_does_not_start_the_model(self):
        role = Supervisor()
        packet = {'trigger':'observe','task':'example','revision':1,'event_id':'batch',
                  'events':[{'id':'1','kind':'tool_result','outcome':'ok'}]}
        with patch.object(role,'config',return_value={'enabled':True}), \
                patch.object(role,'prepare') as prepare, patch.object(role,'request') as request:
            response = role.review(packet, owner='device-a')
        self.assertEqual((response['event_id'],response['action']), ('batch','pass'))
        prepare.assert_not_called()
        request.assert_not_called()
        self.assertEqual(role.observation_context('device-b','example'), [])
        self.assertEqual(role.observation_context('device-a','other'), [])
        self.assertEqual(role.observation_context('device-a','example')[0]['kind'], 'tool_result')

    def test_concurrent_users_wait_for_shared_runner(self):
        import threading
        role = Supervisor()
        entered, release = threading.Event(), threading.Event()
        replies, prompts = {}, []
        def request(port, path, body, **kwargs):
            prompts.append(json.loads(body['messages'][1]['content']))
            if len(prompts) == 1:
                entered.set()
                release.wait(3)
            return {'choices':[{'message':{'content':'{"action":"pass"}'}}]}
        def run(owner):
            replies[owner] = role.review({'trigger':'stall','task':'same','goal':owner}, owner=owner)
        with patch.object(role,'config',return_value={'enabled':True,'model':'test'}), patch.object(role,'prepare'), patch.object(role,'request',side_effect=request):
            a = threading.Thread(target=run,args=('a',)); b = threading.Thread(target=run,args=('b',))
            a.start(); self.assertTrue(entered.wait(2)); b.start(); release.set(); a.join(3); b.join(3)
        role.cancel_idle()
        self.assertEqual(set(replies), {'a','b'})
        self.assertTrue(all(r['available'] for r in replies.values()))
        self.assertEqual([p['goal'] for p in prompts], ['a','b'])

    def test_configured_slots_run_independent_owner_reviews_concurrently(self):
        import threading
        role=Supervisor()
        gate=threading.Event()
        entered=threading.Condition()
        active=maximum=0
        seen=[]; replies={}
        def inference(port,path,body,**kwargs):
            nonlocal active,maximum
            owner=json.loads(body['messages'][1]['content'])['owner']
            with entered:
                active+=1; maximum=max(maximum,active); seen.append(owner); entered.notify_all()
            if not gate.wait(4):raise RuntimeError('Test did not release concurrent reviews')
            with entered:
                active-=1; entered.notify_all()
            return {'choices':[{'message':{'content':'{"action":"pass"}'}}]}
        cfg={'enabled':True,'model':'test','parallel_sessions':2,'idle_seconds':0}
        def submit(owner):
            thread=threading.Thread(target=lambda:replies.update({owner:role.review(
                {'trigger':'stall','task':owner,'owner':owner},owner=owner)}),daemon=True)
            thread.start();return thread
        with patch.object(role,'config',return_value=cfg),patch.object(role,'prepare'),patch.object(role,'request',side_effect=inference):
            threads=[submit('a'),submit('b')]
            try:
                with entered:self.assertTrue(entered.wait_for(lambda:len(seen)==2,2))
                self.assertEqual(role.status()['active_sessions'],2)
                threads.append(submit('c'))
                with role.request_queue:
                    self.assertTrue(role.request_queue.wait_for(lambda:len(role.queued_reviews)==1,2))
                self.assertEqual(set(seen),{'a','b'})
            finally:
                gate.set()
                for thread in threads:thread.join(5)
        self.assertEqual(maximum,2)
        self.assertEqual(set(replies),{'a','b','c'})
        self.assertTrue(all(row['available'] for row in replies.values()))
        self.assertEqual(role.queue_status(),(0,0))

    def test_managed_runner_receives_configured_slot_count(self):
        role=Supervisor()
        with TemporaryDirectory() as temp:
            root=Path(temp);binary=root/'llama-server.exe';weights=root/'model.gguf'
            binary.touch();weights.touch()
            process=Mock(pid=321);process.poll.return_value=None
            psutil=SimpleNamespace(virtual_memory=lambda:SimpleNamespace(available=64*2**30))
            with patch.dict('sys.modules',{'psutil':psutil}),patch('rkt_control.supervisor.subprocess.Popen',return_value=process) as popen,\
                    patch('rkt_control.supervisor.ROOT',root):
                role.start_runner({'executable':str(binary),'weights':str(weights),'model':'test',
                                   'parallel_sessions':3},18196)
            args=popen.call_args.args[0]
            self.assertEqual(args[args.index('-np')+1],'3')

    def test_priority_and_owner_fairness_keep_following_reviews_running(self):
        import threading
        role=Supervisor()
        entered=threading.Event()
        release=threading.Event()
        order=[]; replies={}
        def inference(port,path,body,**kwargs):
            task=json.loads(body['messages'][1]['content'])['task']
            order.append(task)
            if task=='running':
                entered.set()
                if not release.wait(5):raise RuntimeError('Test did not release first review')
            if task=='urgent':raise ValueError('Simulated review failure')
            return {'choices':[{'message':{'content':'{"action":"pass"}'}}]}
        def submit(owner,task,trigger='start'):
            thread=threading.Thread(target=lambda:replies.update(
                {task:role.review({'task':task,'trigger':trigger},owner=owner)}),daemon=True)
            thread.start()
            return thread
        cfg={'enabled':True,'model':'test','urgent_priority':True}
        with patch.object(role,'config',return_value=cfg),patch.object(role,'prepare'),patch.object(role,'request',side_effect=inference):
            threads=[submit('owner-a','running')]
            try:
                self.assertTrue(entered.wait(2))
                for owner,task,trigger in (('owner-a','same-owner','start'),('owner-b','urgent','stall'),
                                           ('owner-c','different-owner','start'),('owner-b','second-urgent','stall')):
                    threads.append(submit(owner,task,trigger))
                    with role.request_queue:
                        self.assertTrue(role.request_queue.wait_for(lambda:len(role.queued_reviews)==len(threads)-1,2))
                self.assertEqual(role.queue_status(),(4,5))
            finally:
                release.set()
                for thread in threads:thread.join(5)
        role.cancel_idle()
        self.assertEqual(order,['running','urgent','same-owner','second-urgent','different-owner'])
        self.assertEqual(role.queue_status(),(0,0))
        self.assertFalse(replies['urgent']['available'])
        self.assertTrue(replies['different-owner']['available'])

    def test_queue_prefers_other_owner_over_a_second_request_from_last_owner(self):
        import threading
        import time
        role=Supervisor()
        self.assertIsNotNone(role.admit_review('a','active',False,time.monotonic()+2))
        queued=[]
        def admit(owner):
            if role.admit_review(owner,owner,False,time.monotonic()+3):
                queued.append(owner)
                role.release_review()
        threads=[threading.Thread(target=admit,args=(owner,),daemon=True) for owner in ('a','b')]
        try:
            for count,thread in enumerate(threads,1):
                thread.start()
                with role.request_queue:
                    self.assertTrue(role.request_queue.wait_for(lambda:len(role.queued_reviews)==count,1))
        finally:
            role.release_review()
            for thread in threads:
                if thread.ident:thread.join(3)
        self.assertEqual(queued,['b','a'])

    def test_expired_review_leaves_no_queue_entry(self):
        import time
        role=Supervisor()
        self.assertIsNotNone(role.admit_review('a','active',False,time.monotonic()+2))
        try:
            self.assertIsNone(role.admit_review('b','expired',True,time.monotonic()+0.02))
            self.assertEqual(role.queue_status(),(0,1))
        finally:
            role.release_review()

    def test_exact_arithmetic_does_not_execute_input(self):
        self.assertEqual(arithmetic('2 * (3 + 4) = 15')[-1]['exact'], '14')
        self.assertEqual(arithmetic('0.1 + 0.2 = 0.3'), [])
        self.assertEqual(arithmetic('call(2) = 2 or 9/0 = 0'), [])

    def test_an_incorrect_equation_overrides_pass_without_an_action(self):
        role = Supervisor()
        model = {'choices':[{'message':{'content':json.dumps({'action':'pass'})}}]}
        packet = {'trigger':'answer','task':'example','revision':1,'draft':'2 + 3 = 6'}
        with patch.object(role,'config',return_value={'enabled':True,'model':'test'}), \
                patch.object(role,'request',return_value=model):
            reply = role.review(packet)
        role.cancel_idle()
        self.assertEqual(reply['action'],'verify')
        self.assertEqual(reply['arithmetic_mismatches'][0]['exact'],'5')
        self.assertEqual(role.status()['completed'],1)

    def test_deep_review_allows_time_for_high_reasoning(self):
        role=Supervisor()
        model={'choices':[{'message':{'content':'{"action":"pass"}'}}]}
        packet={'trigger':'answer','task':'deep-review','revision':1,
                'draft':'Check this carefully.','verification':'deep'}
        # The request is capped at 220s, within a 230s total budget including preparation.
        for elapsed,expected in ((0,220),(25,205)):
            now=[1000.]
            def prepare(*args,**kwargs):
                now[0]+=elapsed
            with self.subTest(elapsed=elapsed), patch('rkt_control.supervisor.time.monotonic',side_effect=lambda:now[0]), patch.object(role,'prepare',side_effect=prepare), patch.object(role,'config',return_value={'enabled':True,'model':'test'}), patch.object(role,'request',return_value=model) as request:
                reply=role.review(dict(packet,revision=elapsed+1))
                role.cancel_idle()
                self.assertTrue(reply['available'])
                self.assertEqual(request.call_args.kwargs['timeout'],expected)
                self.assertEqual(request.call_args.args[2]['max_tokens'],2048)

    def test_access_loop_signal_requires_actionable_non_authorizing_correction(self):
        role=Supervisor();captured={}
        def inference(port,path,body,**kwargs):
            captured.update(body)
            return {'choices':[{'message':{'content':json.dumps({'action':'alternative',
                'reason':'The command needs interactive sudo authentication.',
                'instruction':'Use an unprivileged service status source; do not retry sudo.'})}}]}
        packet={'trigger':'stall','task':'access-loop','revision':3,'event_id':'access-event',
                'progress':json.dumps({'cause_hint':'access_denied','tool':'run_powershell'})}
        with patch.object(role,'config',return_value={'enabled':True,'model':'test'}), \
                patch.object(role,'prepare'),patch.object(role,'request',side_effect=inference):
            review=role.review(packet)
        role.cancel_idle()
        self.assertEqual(review['action'],'alternative')
        self.assertIn('never use a stall review to authorize',captured['messages'][0]['content'].lower())
        self.assertIn('progress.cause_hint',captured['messages'][0]['content'])
        self.assertEqual(json.loads(captured['messages'][1]['content'])['progress'],packet['progress'])

    def test_repeated_command_signal_requires_polling_decision_or_alternative(self):
        role=Supervisor();captured={}
        def inference(port,path,body,**kwargs):
            captured.update(body)
            return {'choices':[{'message':{'content':json.dumps({'action':'alternative',
                'reason':'The exact same read was issued twice with no state transition.',
                'instruction':'Inspect the service metadata instead of rereading the same file.'})}}]}
        packet={'trigger':'stall','task':'repeat-loop','revision':4,'event_id':'repeat-event',
                'progress':json.dumps({'cause_hint':'repeated_command','request':'fingerprint',
                                       'observations':[{'tool':'read_file','target':'same.log'}]})}
        with patch.object(role,'config',return_value={'enabled':True,'model':'test'}), \
                patch.object(role,'prepare'),patch.object(role,'request',side_effect=inference):
            review=role.review(packet)
        role.cancel_idle()
        prompt=captured['messages'][0]['content'].lower()
        self.assertEqual(review['action'],'alternative')
        self.assertIn('repeated_command',prompt)
        self.assertIn('bounded polling',prompt)
        self.assertIn('duplicate-guard rejection',prompt)

    def test_stall_guard_replaces_unactionable_pass_with_alternative(self):
        role=Supervisor()
        model={'choices':[{'message':{'content':'{"action":"pass","reason":"Nothing else to do."}'}}]}
        packet={'trigger':'stall','task':'repeated-failure','revision':1,'event_id':'stall-guard',
                'progress':json.dumps({'cause_hint':'repeated_errors','request':'health-check',
                    'observations':[{'result':'connection refused'},{'result':'connection refused'}]})}
        with patch.object(role,'config',return_value={'enabled':True,'model':'test'}), \
                patch.object(role,'prepare'),patch.object(role,'request',return_value=model):
            review=role.review(packet)
        role.cancel_idle()
        self.assertEqual(review['action'],'alternative')
        self.assertIn('Stop retrying',review['instruction'])

    def test_nonpermission_ask_becomes_safe_user_clarification(self):
        role=Supervisor()
        model={'choices':[{'message':{'content':'{"action":"ask"}'}}]}
        packet={'trigger':'stall','task':'denied-command','revision':1,'event_id':'ask-guard',
                'progress':json.dumps({'cause_hint':'access_denied','request':'restart-service'})}
        with patch.object(role,'config',return_value={'enabled':True,'model':'test'}), \
                patch.object(role,'prepare'),patch.object(role,'request',return_value=model):
            review=role.review(packet)
        role.cancel_idle()
        self.assertEqual(review['action'],'ask_user')
        self.assertIn('Do not repeat',review['instruction'])
        self.assertNotIn(review['action'],('approve','deny'))

    def test_model_cannot_authorize_an_operation(self):
        role = Supervisor()
        model = {'choices':[{'message':{'content':'{"action":"allow"}'}}]}
        with patch.object(role,'config',return_value={'enabled':True,'model':'test'}), \
                patch.object(role,'request',return_value=model):
            self.assertEqual(role.review({'trigger':'stall'}),{'available':False})
        role.cancel_idle()

    def test_operator_stop_holds_automatic_start_until_explicit_start(self):
        role = Supervisor()
        cfg = {'enabled': True, 'model': 'test', 'executable': 'runner', 'idle_seconds': 0}
        role.worker = Mock(pid=123)
        role.worker.poll.return_value = None
        role.worker.wait.side_effect = lambda **_: setattr(role.worker.poll, 'return_value', 0)
        with patch.object(role, 'config', return_value=cfg), \
                patch.object(role, 'start_runner') as start:
            stopped = role.control('stop')
            self.assertTrue(stopped['halted'])
            self.assertFalse(stopped['resident'])
            self.assertEqual(role.review({'trigger': 'stall'}), {'available': False})
            start.assert_not_called()
            started = role.control('start')
        self.assertFalse(started['halted'])
        start.assert_called_once_with(cfg, 18196)

    def test_operator_control_does_not_interrupt_review_or_external_runner(self):
        role = Supervisor()
        with patch.object(role, 'config', return_value={'enabled': True, 'model': 'test'}):
            with role.lock:
                with self.assertRaisesRegex(ValueError, 'review is in progress'):
                    role.control('stop')
            with self.assertRaisesRegex(ValueError, 'managed externally'):
                role.control('stop')

    def test_old_idle_callback_cannot_stop_new_runner(self):
        role = Supervisor()
        role.cancel_idle()
        with patch.object(role, 'stop_runner') as stop:
            role.stop_idle(0)
            stop.assert_not_called()
            role.running_review = ('owner','task',False)
            role.stop_idle(role.idle_generation)
            stop.assert_not_called()
            role.release_review()
            role.stop_idle(role.idle_generation)
            stop.assert_called_once_with()

    def test_idle_lease_is_owner_scoped_and_expires_without_end_event(self):
        role=Supervisor()
        cfg={'enabled':True,'idle_seconds':1}
        def observe(owner,event):
            return role.review({'trigger':'observe','task':'shared-id','events':[event]},owner=owner)
        with patch.object(role,'config',return_value=cfg),patch.object(role,'stop_runner') as stop, \
                patch.object(role,'schedule_idle') as rearm, \
                patch('rkt_control.supervisor.time.monotonic',return_value=100) as now:
            observe('owner-a',{'id':'10','kind':'turn_started','seconds':30})
            observe('owner-b',{'id':'20','kind':'turn_ended'})
            now.return_value=105
            role.stop_idle(role.idle_generation)
            stop.assert_not_called()
            rearm.assert_called_once_with(cfg,delay=25)
            observe('owner-a',{'id':'11','kind':'turn_ended'})
            observe('owner-a',{'id':'10','kind':'turn_started','seconds':30})
            self.assertEqual(role.turn_lease_remaining(),0)
            observe('owner-a',{'id':'12','kind':'turn_started','seconds':2})
            now.return_value=108
            role.stop_idle(role.idle_generation)
            stop.assert_called_once()

    def test_fast_check_does_not_call_inference_and_operator_prompt_stays_private(self):
        role = Supervisor()
        cfg = {'enabled': True, 'model': 'test', 'prompt': 'operator only'}
        with patch.object(role, 'config', return_value=cfg), patch.object(role, 'request') as request:
            result = role.review({'trigger': 'answer', 'verification': 'fast', 'draft': '21 * 4 = 90'})
            self.assertEqual(result['action'], 'verify')
            self.assertNotIn('prompt', role.status())
            request.assert_not_called()
            self.assertEqual(role.status(operator=True)['prompt'], cfg['prompt'])

    def test_operator_can_clear_prompt_without_replacing_runner_settings(self):
        role = Supervisor()
        cfg = {'enabled': False, 'model': 'cpu', 'executable': 'runner', 'weights': 'weights',
               'prompt': 'previous'}
        with TemporaryDirectory() as temp, patch('rkt_control.supervisor.ROOT', Path(temp)):
            path = Path(temp) / 'supervisor.json'
            path.write_text(json.dumps(cfg), encoding='utf-8')
            role.configure({'prompt': '', 'idle_seconds': 0})
            saved = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(saved, cfg | {'prompt': '', 'idle_seconds': 0})

    def test_urgent_priority_is_opt_in_and_restored_after_failure(self):
        role = Supervisor()
        role.worker = Mock(pid=42)
        role.worker.poll.return_value = None
        process = Mock()
        process.nice.return_value = 1
        psutil = SimpleNamespace(Process=Mock(return_value=process), Error=OSError,
                                 BELOW_NORMAL_PRIORITY_CLASS=1, IDLE_PRIORITY_CLASS=2,
                                 NORMAL_PRIORITY_CLASS=3)
        with patch('rkt_control.supervisor.os.name', 'nt'), patch.dict('sys.modules', {'psutil': psutil}):
            with role.request_priority({'executable': 'runner'}, 'permission'):
                process.nice.assert_not_called()
            with self.assertRaises(RuntimeError):
                with role.request_priority({'executable': 'runner', 'urgent_priority': True}, 'permission'):
                    raise RuntimeError('test review failure')
            self.assertEqual(process.nice.call_args_list, [call(), call(3), call(1)])
