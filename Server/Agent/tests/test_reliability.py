"""Regression tests for the shared turn core, without a GPU or a remote host."""
import copy
import json
import threading
from urllib.error import HTTPError, URLError
from ssl import SSLCertVerificationError
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from rkt_agent.turn_core import run_turn, context_messages, recover_session, call_key, research_batch, run_core_tool, next_permission_call


def call(name, args, ident='call1'):
    return {'id':ident,'function':{'name':name,'arguments':args}}


def reply(*calls, text=''):
    return {'role':'assistant','content':text,'tool_calls':list(calls)}


class Session:
    def __init__(self):
        self.data={'mode':'professional','messages':[],'notes':[],'status':'idle','goal':'','pending':None}
        self.events=[];self.saved=[]
    def save(self): self.saved.append(copy.deepcopy(self.data))
    def event(self,kind,**data):self.events.append((kind,data))
    def recover(self):recover_session(self)


class Tools:
    def __init__(self):self.calls=[];self.response={}
    def schemas(self):return [{'type':'function','function':{'name':'write_file'}}]
    def path(self,name,write=False):return Path(name)
    def run(self,name,args):
        self.calls.append((name,args))
        if name=='finish':return args['summary']
        v=self.response.get(name,'OK')
        if isinstance(v,Exception):raise v
        return v


class Agent:
    def __init__(self,frames):
        self.s=Session();self.tools=Tools();self.frames=iter(frames);self.requests=[];self.events=[];self.directions=[];self.cancel=False
        self.c={'profiles':{'professional':{'context':32768}},'limits':{'steps':50,'seconds':100,'tool_output_chars':12000,'stall_steps':6}}
    def prompt(self):return 'Agent instructions'
    def notify(self,t):self.events.append(t)
    def stopped(self):return self.cancel
    def take_directions(self):return self.directions
    def on_text(self,t):pass
    def infer(self,m,t,c,o):
        self.requests.append(copy.deepcopy(m));v=next(self.frames)
        if isinstance(v,Exception):raise v
        if callable(v):v=v()
        return copy.deepcopy(v),{'prompt_tokens':200}
    def turn(self,q=None):return run_turn(self,q)


class Reliability(unittest.TestCase):
    def test_graph_events_track_node_selection_and_evidence_based_completion(self):
        agent=Agent([
            reply(call('task_node',{'node':'write','status':'active'},'select')),
            reply(call('write_file',{'path':'result','content':'observed'},'write-result')),
            reply(call('task_node',{'node':'write','status':'done','evidence':'write-result'},'close')),
            reply(text='First node finished')])
        snapshots=[]
        agent.core_event=lambda kind,**data:snapshots.append(data['nodes']) if kind=='task_plan' else None
        def review(packet):
            if packet['trigger']=='start':
                return {'available':True,'action':'split','reason':'Second node requires the first',
                        'plan':[{'id':'write','title':'Write'},{'id':'verify','title':'Verify','after':['write']}]}
        agent.supervise=review
        agent.turn('Write and verify')
        self.assertEqual([[row['state'] for row in nodes] for nodes in snapshots],
                         [[],['ready','waiting'],['active','waiting'],['done','ready']])

    def test_supervisor_receives_lifecycle_events_for_initial_and_resumed_turns(self):
        agent=Agent([reply(text='First answer'),reply(text='Resumed answer')])
        seen={}
        received=threading.Event()
        lock=threading.Lock()
        def review(packet):
            with lock:
                for event in packet.get('events',[]):
                    if event['kind'] in ('turn_started','turn_ended'):
                        seen[event['id']]=(packet['task'],event)
                if len(seen)==4:received.set()
        agent.supervise=review
        agent.turn('Inspect local project')
        agent.turn()
        self.assertTrue(received.wait(2))
        ordered=[seen[key] for key in sorted(seen,key=int)]
        self.assertEqual(len({task for task,_ in ordered}),1)
        self.assertEqual([event['kind'] for _,event in ordered],
                         ['turn_started','turn_ended','turn_started','turn_ended'])
        self.assertEqual([event['seconds'] for _,event in ordered if event['kind']=='turn_started'],[100,100])

    def test_supervisor_reads_real_project_without_acknowledging_executor_rules(self):
        from rkt_agent.tools import Tools as ProjectTools
        agent=Agent([])
        with TemporaryDirectory() as directory:
            root=Path(directory)
            project=root/'project'; project.mkdir()
            (project/'AGENTS.md').write_text('Run the scheduler tests.',encoding='utf-8')
            (root/'outside.txt').write_text('Not in project',encoding='utf-8')
            agent.s.data['project']=str(project)
            agent.tools=ProjectTools({'paths':{'kb':str(project)}},agent.s,'readonly',
                                     lambda *_:self.fail('Unexpected approval'),agent.notify)
            results=research_batch(agent,{},[
                {'tool':'project_rules','arguments':{}},
                {'tool':'read_file','arguments':{'path':'../outside.txt'}},
                {'tool':'run_powershell','arguments':{'command':'Get-Date'}}],agent.stopped)
            self.assertEqual(len(results),2)
            self.assertIn('Run the scheduler tests.',results[0]['excerpt'])
            self.assertEqual(results[1]['error'],'PermissionError')
            self.assertFalse(agent.tools.rules_seen)

    def test_supervisor_research_precedes_executor_and_supplements_same_task(self):
        agent=Agent([reply(call('task_context',{'missing':'Find the worker implementation.'})),reply(text='Done')])
        schemas=agent.tools.schemas()
        schemas.append({'type':'function','function':{'name':'read_file','parameters':{
            'properties':{'path':{'type':'string'}},'required':['path']}}})
        agent.tools.schemas=lambda:schemas
        def read(name,args):
            agent.tools.calls.append((name,args))
            return {'README.md':'Use the shared scheduler.', 'worker.py':'def run_worker(): return 42'}[args['path']]
        agent.tools.run=read
        def review(packet):
            identity={key:packet[key] for key in ('task','revision','event_id')}
            decision={**identity,'available':True,'action':'pass'}
            if packet['trigger'] not in ('start','context'):return decision
            files=['README.md'] if packet['trigger']=='start' else ['README.md','worker.py']
            if 'research_results' not in packet:
                return {**decision,'action':'research','research':[
                    {'tool':'write_file','arguments':{'path':'README.md','content':'not authorized for research'}},
                    *[{'tool':'read_file','arguments':{'path':path}} for path in files]]}
            sources=packet['research_results']
            if packet['trigger']=='start':
                decision['brief']={'assignment':'Reuse the existing scheduler', 'sources':[sources[0]['id'],'made-up']}
            else:
                decision['brief']={'components':'worker.py', 'sources':[sources[-1]['id']]}
            return decision
        agent.supervise=review
        self.assertEqual(agent.turn('Implement task dispatch'), 'Done')
        self.assertEqual(agent.tools.calls,[('read_file',{'path':'README.md'}),('read_file',{'path':'worker.py'})])
        first,second=[request[0]['content'] for request in agent.requests]
        self.assertIn('Reuse the existing scheduler',first)
        self.assertIn('Use the shared scheduler.',first)
        self.assertNotIn('def run_worker()',first)
        self.assertIn('def run_worker(): return 42',second)
        self.assertIn('Reuse the existing scheduler',second)
        self.assertNotIn('made-up',second)
        latest=agent.s.saved[-1]['task_state']
        self.assertEqual(len(latest['supervisor_sources']),2)
        citations=json.loads(run_core_tool(agent,'task_source',{},[],latest))
        self.assertEqual(citations[0]['arguments']['path'],'worker.py')
        source=json.loads(run_core_tool(agent,'task_source',{'id':citations[0]['id']},[],latest))
        self.assertEqual(source['excerpt'],'def run_worker(): return 42')
        with self.assertRaises(ValueError):
            run_core_tool(agent,'task_source',{'id':citations[0]['id']},[],{})

    def test_supervisor_research_refuses_stale_identity_and_withholds_secrets(self):
        agent=Agent([reply(text='Done')])
        agent.tools.schemas=lambda:[{'function':{'name':'read_file','parameters':{
            'properties':{'path':{'type':'string'}},'required':['path']}}}]
        agent.tools.response['read_file']='password = "REDACTED"'
        def review(packet):
            identity={key:packet[key] for key in ('task','revision','event_id')}
            result={**identity,'available':True,'action':'pass'}
            if packet['trigger']!='start':return result
            if 'research_results' in packet:
                self.assertEqual(packet['research_results'][0]['error'],'Sensitive content withheld')
                self.assertNotIn('synthetic-test-secret',str(packet))
                return {**result,'event_id':'stale','brief':{'assignment':'Stale assignment'}}
            return {**result,'action':'research','research':[{'tool':'read_file','arguments':{'path':'config.py'}}]}
        agent.supervise=review
        agent.turn('Inspect config')
        task=agent.s.data['task_state']
        self.assertFalse(task.get('supervisor_sources'))
        self.assertNotIn('supervisor_brief',task)

    def test_extract_context_retains_goal_and_tool_group(self):
        s=Session();s.data['goal']='Do not modify production; fix payment timeout.'
        s.data['messages']=[{'role':'user','content':'Old context '*2500}]
        for i in range(10):
            s.data['messages'] += [reply(call('read_file',{'path':f'file{i}.py'},str(i))),{'role':'tool','tool_name':'read_file','tool_call_id':str(i),'content':f'Observed fact {i}: '+('x'*1200)}]
        original=copy.deepcopy(s.data['messages']);msgs=context_messages(s,4096,'system')
        self.assertIn(s.data['goal'],msgs[0]['content']);self.assertGreater(s.data['context_compaction']['omitted_messages'],0);self.assertEqual(original,s.data['messages']);self.assertIn('Evidence extract',msgs[0]['content']);self.assertEqual(msgs[-1]['tool_call_id'],'9');self.assertEqual(msgs[-2]['tool_calls'][0]['id'],'9')

    def test_compaction_extract_distributes_evidence_and_keeps_history_indices(self):
        from rkt_agent.turn_core import _history_excerpt
        groups=[]
        for i in range(32):
            ident=str(i);marker=f'RKT_MARKER_{i:02d}_EXACT'
            groups.append([reply(call('read_file',{'path':f'page-{i:02d}.txt','offset':i*3000},ident)),
                           {'role':'tool','tool_name':'read_file','tool_call_id':ident,'content':marker+' source excerpt'}])
        excerpt=_history_excerpt(groups,3200,base_index=10)
        for i in range(32):
            self.assertIn(f'RKT_MARKER_{i:02d}_EXACT',excerpt)
            self.assertIn(f'History index {11+i*2}',excerpt)
        self.assertIn('read_file',excerpt)
    def test_incomplete_operation_not_replayed_after_resume(self):
        a=Agent([reply(call('write_file',{'path':'x'},'retry')),reply(call('finish',{'summary':'Needs verification','outcome':'blocked'},'finish'))]);s=a.s
        s.data.update(goal='create file',status='running',pending={'id':'old','tool':'write_file'},messages=[{'role':'user','content':'create file'},reply(call('write_file',{'path':'x'},'old'))]);s.recover()
        self.assertIn(call_key('write_file',{'path':'x'}),s.data['task_state']['uncertain']);a.turn();self.assertEqual([x[0] for x in a.tools.calls],['finish']);self.assertEqual(s.data['status'],'paused')
    def test_repair_legacy_out_of_order_results(self):
        s=Session();s.data['messages']=[{'role':'user','content':'a'},reply(call('read_file',{'path':'a'},'a')),{'role':'user','content':'b'},reply(call('read_file',{'path':'b'},'b')),{'role':'tool','tool_name':'read_file','tool_call_id':'b','content':'B'},{'role':'tool','tool_name':'read_file','tool_call_id':'a','content':'A'}];s.recover();self.assertEqual([m.get('tool_call_id') for m in s.data['messages'] if m['role']=='tool'],['a','b'])
    def test_denial_persists_across_resume(self):
        a=Agent([reply(call('write_file',{'path':'x'})),reply(call('write_file',{'path':'x'})),reply(call('finish',{'summary':'blocked','outcome':'blocked'}))]);a.tools.response['write_file']=PermissionError('User denied');a.c['limits']['steps']=1;a.turn('write');a.turn();a.turn();self.assertEqual([x[0] for x in a.tools.calls],['write_file','finish']);self.assertEqual(a.s.data['status'],'paused')
    def test_stalled_work_can_recover_without_a_supervisor(self):
        failures = [reply(call('write_file', {'path': str(i)}, str(i))) for i in range(6)]
        a = Agent(failures + [reply(call('read_file', {'path': 'notes.txt'}, 'diagnostic')),
                              {'role': 'assistant', 'content': 'Inspected the alternate source.'}])
        a.tools.response['write_file'] = ValueError('bad path')
        a.tools.response['read_file'] = 'observed'
        a.turn('write')
        self.assertEqual(len(a.requests), 8)
        self.assertIn('Repeated attempts established no new evidence',a.requests[6][0]['content'])
        self.assertNotIn('fallback_recovery',a.s.data['task_state'])
        self.assertEqual(a.s.data['task_state']['stop_reason'], 'model_report')

    def test_access_denial_is_reviewed_immediately_and_main_changes_route(self):
        a=Agent([reply(call('run_powershell',{'command':'sudo journalctl -u certbot.service'})),
                 reply(call('read_file',{'path':'service-status.txt'})),
                 reply(text='The service metadata gives the required diagnostic result.')])
        a.tools.response['run_powershell']=PermissionError('sudo: a password is required')
        a.tools.response['read_file']='service is failed; journal access is unavailable'
        reviewed=[]
        def supervise(packet):
            if packet['trigger']!='stall':return None
            reviewed.append(packet)
            return {'available':True,'action':'alternative','task':packet['task'],
                    'revision':packet['revision'],'event_id':packet['event_id'],
                    'reason':'The command requires interactive sudo authentication.',
                    'instruction':'Do not retry sudo. Read the available service metadata or report the journal privilege requirement.'}
        a.supervise=supervise
        self.assertIn('required diagnostic result',a.turn('Diagnose the failed service'))
        self.assertEqual(len(reviewed),1)
        self.assertEqual(json.loads(reviewed[0]['progress'])['cause_hint'],'access_denied')
        self.assertIn('Do not retry sudo',a.requests[1][0]['content'])
        self.assertEqual([name for name,_ in a.tools.calls],['run_powershell','read_file'])

    def test_two_consecutive_tool_errors_trigger_supervisor_before_stall_interval(self):
        a=Agent([reply(call('write_file',{'path':'bad-a','content':'x'})),
                 reply(call('write_file',{'path':'bad-b','content':'x'})),
                 reply(call('read_file',{'path':'known-good.txt'})),
                 reply(text='Used the alternate source.')])
        a.tools.response['write_file']=ValueError('path is not writable')
        a.tools.response['read_file']='alternate source inspected'
        reviews=[]
        def supervise(packet):
            if packet['trigger']!='stall':return None
            reviews.append(packet)
            return {'available':True,'action':'correct','task':packet['task'],
                    'revision':packet['revision'],'event_id':packet['event_id'],
                    'reason':'The same write class failed twice.',
                    'instruction':'Stop writing to those paths and inspect the existing authorized source instead.'}
        a.supervise=supervise
        self.assertEqual(a.turn('Complete the task'), 'Used the alternate source.')
        self.assertEqual(len(reviews),1)
        self.assertEqual(json.loads(reviews[0]['progress'])['cause_hint'],'repeated_errors')
        self.assertIn('inspect the existing authorized source',a.requests[2][0]['content'])
        self.assertEqual([name for name,_ in a.tools.calls],['write_file','write_file','read_file'])

    def test_repeated_exact_read_triggers_supervisor_immediately_and_changes_route(self):
        a=Agent([reply(call('read_file',{'path':'same.log'},'read-1')),
                 reply(call('read_file',{'path':'same.log'},'read-2')),
                 reply(call('read_file',{'path':'service-status.txt'},'read-3')),
                 reply(text='Used a different source with the needed evidence.')])
        a.tools.response['read_file']='No new state information.'
        reviews=[]
        def supervise(packet):
            if packet['trigger']!='stall':return None
            reviews.append(packet)
            return {'available':True,'action':'alternative','task':packet['task'],
                    'revision':packet['revision'],'event_id':packet['event_id'],
                    'reason':'The exact same file read was repeated without a state change.',
                    'instruction':'Stop rereading same.log; inspect the service status source for new evidence.'}
        a.supervise=supervise
        self.assertIn('different source',a.turn('Diagnose the service'))
        self.assertEqual(len(reviews),1)
        self.assertEqual(json.loads(reviews[0]['progress'])['cause_hint'],'repeated_command')
        self.assertIn('inspect the service status source',a.requests[2][0]['content'])
        self.assertEqual([args.get('path') for name,args in a.tools.calls if name=='read_file'],
                         ['same.log','same.log','service-status.txt'])

    def test_duplicate_guard_notifies_supervisor_and_does_not_execute_repeat(self):
        a=Agent([reply(call('write_file',{'path':'result.txt','content':'done'},'write-1')),
                 reply(call('write_file',{'path':'result.txt','content':'done'},'write-2')),
                 reply(call('read_file',{'path':'result.txt'},'read-1')),
                 reply(text='Inspected the existing result instead of repeating the write.')])
        a.tools.response['write_file']='created'
        a.tools.response['read_file']='existing result'
        reviews=[]
        def supervise(packet):
            if packet['trigger']!='stall':return None
            reviews.append(packet)
            return {'available':True,'action':'alternative','task':packet['task'],
                    'revision':packet['revision'],'event_id':packet['event_id'],
                    'reason':'The repeated write was blocked by the deterministic duplicate guard.',
                    'instruction':'Do not repeat the write. Read the existing result and verify it.'}
        a.supervise=supervise
        self.assertIn('existing result',a.turn('Write the result once'))
        self.assertEqual(len(reviews),1)
        progress=json.loads(reviews[0]['progress'])
        self.assertEqual(progress['cause_hint'],'repeated_command')
        self.assertTrue(progress['guarded_calls'])
        self.assertIn('Read the existing result',a.requests[2][0]['content'])
        self.assertEqual([name for name,_ in a.tools.calls],['write_file','read_file'])

    def test_persistent_same_command_is_rechecked_after_four_more_executions(self):
        frames=[reply(call('read_file',{'path':'status.log'},'read-'+str(i))) for i in range(1,7)]
        frames.append(reply(text='Stopped polling and returned the observed status.'))
        a=Agent(frames)
        a.tools.response['read_file']='still running'
        counts=[]
        def supervise(packet):
            if packet['trigger']!='stall':return None
            counts.append(json.loads(packet['progress']).get('repeat_count'))
            return {'available':True,'action':'alternative','task':packet['task'],
                    'revision':packet['revision'],'event_id':packet['event_id'],
                    'reason':'Repeated polling needs a bounded stopping condition.',
                    'instruction':'Set a stopping condition and use another status source if no transition occurs.'}
        a.supervise=supervise
        self.assertIn('Stopped polling',a.turn('Check service progress'))
        self.assertEqual(counts,[2,6])

    def test_operator_denial_gets_supervisor_correction_without_authorizing_retry(self):
        a=Agent([])
        operation=call('run_powershell',{'command':'sudo journalctl -u certbot.service'},'pending-call')
        digest=call_key('run_powershell',operation['function']['arguments'])
        task={'id':'permission-task','steps':2,'evidence':[],'directives':[],'criteria':{},'plan':{},
              'denied':{},'permission_continuations':{digest:{'id':'pending-call','identity':'approval-1','directives':[]}}}
        a.s.data.update(goal='Diagnose the service',task_state=task,
                        messages=[{'role':'user','content':'Diagnose the service'},reply(operation)])
        reviews=[]
        def supervise(packet):
            if packet['trigger']!='stall':return None
            reviews.append(packet)
            return {'available':True,'action':'alternative','task':packet['task'],
                    'revision':packet['revision'],'event_id':packet['event_id'],
                    'reason':'The operator denied sudo.',
                    'instruction':'Continue with unprivileged service metadata; do not retry sudo.'}
        a.supervise=supervise
        closed=[]
        self.assertIsNone(next_permission_call(a,lambda identity:False,lambda identity,state:closed.append((identity,state))))
        self.assertEqual(closed,[('approval-1','consumed')])
        self.assertIn('Continue with unprivileged service metadata',task['correction'])
        self.assertEqual(task['denied'][digest],'Operator rejected the pending operation')
        self.assertEqual(reviews[0]['permission_blocker'],{'tool':'run_powershell','outcome':'operator_denied'})
    def test_one_corrective_opportunity(self):
        a=Agent([reply(call('write_file',{'path':'x'})),reply(text='Cannot complete'),reply(text='Actual blocker')]);a.tools.response['write_file']=ValueError('bad path');self.assertEqual(a.turn('write'),'Actual blocker');self.assertEqual(a.s.data['status'],'paused');self.assertEqual(len(a.requests),3);self.assertEqual(sum(m['role']=='user' for m in a.s.data['messages']),1)
    def test_invalid_batch_never_executes_partial_calls(self):
        a=Agent([reply(call('write_file',{'path':'x'},'same'),call('write_file',{'path':'y'},'same'))]);a.turn('write');self.assertFalse(a.tools.calls);self.assertEqual(a.s.data['status'],'interrupted')
    def test_read_again_after_mutation(self):
        r=lambda:reply(call('read_file',{'path':'x'}));a=Agent([r(),r(),reply(call('write_file',{'path':'x'})),r(),reply(call('finish',{'summary':'ok'}))]);a.turn('check then change');self.assertEqual(sum(n=='read_file' for n,_ in a.tools.calls),3);self.assertEqual(a.s.data['status'],'done')
    def test_steering_supersedes_stale_tool_plan_and_persists_once(self):
        a=Agent([])
        def old():
            a.directions.append({'id':'direction-1','text':'Use file y instead'});return reply(call('write_file',{'path':'x'}))
        a.frames=iter([old,reply(call('write_file',{'path':'y'})),reply(call('finish',{'summary':'y written'}))]);a.turn('write x');self.assertEqual([args.get('path') for n,args in a.tools.calls if n=='write_file'],['y']);self.assertIn('Use file y instead',str(a.requests[1]));self.assertEqual(a.s.data['applied_direction_ids'],['direction-1']);a.frames=iter([reply(text='ok')]);a.turn('thanks');self.assertEqual(sum(m.get('direction_id')=='direction-1' for m in a.s.data['messages']),1)
    def test_transport_retry_no_tools_until_complete(self):
        a=Agent([OSError('connection reset'),reply(call('finish',{'summary':'ok'}))]);self.assertEqual(a.turn('task'),'ok');self.assertEqual(len(a.requests),2);self.assertEqual(len(a.tools.calls),1)
    def test_inference_status_distinguishes_unavailable_model_from_permanent_errors(self):
        for error,recoverable in ((HTTPError('http://localhost',503,'model warming up',None,None),True),
                                  (HTTPError('http://localhost',401,'unauthorized',None,None),False),
                                  (URLError(SSLCertVerificationError('untrusted certificate')),False)):
            with self.subTest(error=type(error).__name__,reason=str(error)):
                agent=Agent([error,reply(text='Ready')])
                agent.recovery_enabled=True
                effects=[]
                agent.core_event=lambda kind,**data:effects.append(kind)
                agent.turn('Inspect')
                self.assertEqual(len(agent.requests),1)
                self.assertFalse(agent.tools.calls)
                self.assertIn('inference_reset',effects)
                self.assertEqual(agent.s.data.get('resume_hint'),'transport' if recoverable else None)
                if recoverable:
                    self.assertEqual(agent.turn(),'Ready')
                    self.assertEqual(len(agent.requests),2)
    def test_cancellation_after_inference(self):
        a=Agent([])
        def frame():a.cancel=True;return reply(call('write_file',{'path':'x'}))
        a.frames=iter([frame]);a.turn('task');self.assertFalse(a.tools.calls);self.assertEqual(a.s.data['status'],'interrupted')

if __name__=='__main__':unittest.main()
