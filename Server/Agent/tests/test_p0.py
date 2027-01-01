"""P0 regression tests: saved context, evidence, budget and permission boundaries.
No live models, no real credentials, no production operations."""
import copy, json, os, sys, tempfile, time, unittest
from pathlib import Path
from unittest.mock import patch
from test_reliability import Agent, Session, call, reply
from rkt_agent.turn_core import (context_messages, core_schemas, run_core_tool,
    recall_history, count_prompt, evidence_of, run_process, trusted_command,
    validated_limits, call_key, _state, memory_search, learned_procedure,
    automatic_skill_context)


class P0Context(unittest.TestCase):
    def test_find_old_detail_and_page_complete_source(self):
        a=Agent([]);s=a.s;value='x '*9000+'\ncredential=secret-demo-value\nunique_payment_timeout=30\n'+'y '*5000
        s.data['messages']=[{'role':'user','content':'old'},{'role':'tool','content':value},{'role':'assistant','content':'latest'}]
        # The full source can be retrieved even if manual compaction moved its cursor.
        s.data['compact_at']=2
        hit=recall_history(s.data['messages'],'unique_payment_timeout')
        self.assertEqual(hit[0]['index'],1);self.assertIn('unique_payment_timeout',hit[0]['excerpt'])
        page=json.loads(run_core_tool(a,'read_history',{'index':1,'offset':17000},[],{}))
        self.assertIn('unique_payment_timeout',page['content']);self.assertNotIn('secret-demo-value',page['content']);self.assertIsNotNone(page['next_offset'])
        self.assertEqual(s.data['messages'][1]['content'],value)
    def test_large_tool_arguments_and_result_are_projection_only(self):
        s=Session();s.data['goal']='write file';m=reply(call('write_file',{'path':'x','content':'A'*70000},'large'))
        s.data['messages']=[{'role':'user','content':'write file'},m,{'role':'tool','tool_name':'write_file','tool_call_id':'large','content':'Written x\n'+'B'*70000}]
        original=copy.deepcopy(s.data['messages']);msgs=context_messages(s,16384,'system',core_schemas([{'function':{'name':'write_file'}}]))
        self.assertEqual(s.data['messages'],original);self.assertEqual(msgs[-1]['tool_call_id'],'large');self.assertEqual(msgs[-2]['tool_calls'][0]['id'],'large')
        self.assertLess(len(msgs[-1]['content']),10000);self.assertLess(len(msgs[-2]['tool_calls'][0]['function']['arguments']['content']),10000)
    def test_local_tokenizer_uses_chat_template_and_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch('rkt_agent.turn_core.load_tokenizer') as load:
                load.return_value.apply_chat_template.return_value=list(range(73))
                msgs=[{'role':'user','content':'hello'}];schemas=[{'type':'function','function':{'name':'x'}}]
                n,method=count_prompt(msgs,schemas,{'tokenizer_path':tmp,'model':'test','tokenizer_model':'test'})
                self.assertEqual((n,method),(73,'local_chat_template'));self.assertEqual(load.return_value.apply_chat_template.call_args.kwargs['tools'],schemas)
                self.assertEqual(count_prompt(msgs,schemas,{'tokenizer_path':tmp,'model':'other','tokenizer_model':'test'})[1],'heuristic')
    def test_model_processor_counts_actual_image_input_ids(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/'img.png';Image.new('RGB',(16,16)).save(f)
            with patch('rkt_agent.turn_core.load_processor') as load:
                load.return_value.apply_chat_template.return_value='rendered';load.return_value.return_value={'input_ids':[list(range(99))]}
                n,m=count_prompt([{'role':'user','content':'image','attachments':[str(f)]}],[],{'processor_path':tmp})
                self.assertEqual((n,m),(99,'local_multimodal_template'));self.assertEqual(len(load.return_value.call_args.kwargs['images']),1)
    def test_remote_count_and_fallback_label(self):
        self.assertEqual(count_prompt([{'role':'user','content':'x'}],[],{'_count_remote':lambda *_:(456,'local_chat_template')}),(456,'local_chat_template'))
        self.assertEqual(count_prompt([{'role':'user','content':'x'}],[],{'tokenizer_path':'/missing'} )[1],'heuristic')


class P0Completion(unittest.TestCase):
    def test_false_changed_file_evidence_is_not_accepted(self):
        a=Agent([]);t=_state(a.s.data);t['evidence']=[evidence_of('read_file',{'path':'x'},'{"files":["x"]}','read')]
        with self.assertRaises(ValueError):run_core_tool(a,'task_criteria',{'criterion':'change x','status':'satisfied','kind':'file_changed','expected':'x','evidence':'read'},[],t)
        self.assertEqual(t['criteria']['change x']['status'],'pending')
    def test_verified_change_no_extra_model_review(self):
        a=Agent([reply(call('write_file',{'path':'x'},'write')),reply(call('task_criteria',{'criterion':'change x','status':'satisfied','kind':'file_changed','expected':'x','evidence':'write'},'criterion')),reply(call('finish',{'summary':'changed'},'finish'))]);a.tools.response['write_file']='Written x\n+new'
        self.assertEqual(a.turn('change x'),'changed');self.assertEqual(a.s.data['status'],'done');self.assertEqual(len(a.requests),3)
        evidence=a.s.data['task_state']['evidence'][0];self.assertEqual(evidence['files'],['x']);self.assertEqual(evidence['outcome'],'ok')
    def test_literal_observation_requires_real_result(self):
        a=Agent([]);t=_state(a.s.data);t['evidence']=[evidence_of('run_powershell',{},'exit=0\nSTATUS READY','probe')];a.s.data['messages']=[{'role':'tool','tool_call_id':'probe','content':'exit=0\nSTATUS READY'}]
        args={'criterion':'status ready','status':'satisfied','kind':'text_observed','expected':'STATUS READY','evidence':'probe'}
        self.assertEqual(run_core_tool(a,'task_criteria',args,[],t),'Criterion recorded');self.assertEqual(t['criteria']['status ready']['status'],'satisfied')
    def test_semantic_review_once_and_no_false_done(self):
        a=Agent([reply(call('read_file',{'path':'a'},'read')),reply(call('task_criteria',{'criterion':'payment service works','status':'satisfied','evidence':'read'},'criteria')),reply(call('finish',{'summary':'works'},'finish')),reply(text='{"verdict":"not_supported","reason":"source code does not establish live service"}'),reply(call('finish',{'summary':'works'},'finish2'))]);a.tools.response['read_file']='sample source'
        a.turn('check payment service');t=a.s.data['task_state'];self.assertEqual(a.s.data['status'],'paused');self.assertEqual(t['semantic_review']['verdict'],'not_supported');self.assertEqual(t['budget']['semantic_reviews'],1);self.assertEqual(len(a.requests),5)
    def test_no_tool_claim_is_report_not_done(self):
        a=Agent([reply(call('finish',{'summary':'done'},'f'))]);a.turn('claim work');self.assertEqual(a.s.data['status'],'responded');self.assertEqual(a.s.data['task_state']['stop_reason'],'unverified_model_report')
    def test_unknown_action_diagnosis_does_not_authorize_replay(self):
        a=Agent([]);t=_state(a.s.data);digest=call_key('write_file',{'path':'x'});t['uncertain'][digest]='write_file';t['evidence']=[evidence_of('read_file',{'path':'x'},'actual content','read')]
        run_core_tool(a,'resolve_uncertain',{'digest':digest,'evidence':'read','observation':'file exists'},[],t)
        self.assertIn(digest,t['uncertain']);self.assertIn(digest,t['resolved_uncertain'])
    def test_evidence_structures_exit_codes_and_artifacts(self):
        self.assertEqual(evidence_of('run_powershell',{},'exit=-1\nfailed','a')['outcome'],'error')
        self.assertEqual(evidence_of('git_diff',{},'exit=0\nOK\nexit=2\nfailed','b')['exit_codes'],[0,2])
        self.assertEqual(evidence_of('read_file',{},'exit=2\ntext','c')['outcome'],'ok')
        self.assertEqual(evidence_of('generate_image',{},'{"files":["a.png"]}','d')['files'],['a.png'])
    def test_memory_has_source_date_and_separates_reports(self):
        a=Agent([reply(call('read_file',{'path':'billing.py'},'read')),reply(text='Payment summary')]);a.s.data.update(project='C:/project',space='space',memory_scope='space:space');a.tools.response['read_file']='timeout=30';a.turn('diagnose payment')
        m=memory_search(a,'payment')[0];self.assertGreater(m['at'],0);self.assertIn('source',m);self.assertEqual(m['report_unverified'],'Payment summary');self.assertEqual(m['observations'][0]['tool'],'read_file')
    def test_completed_work_learns_scoped_non_authoritative_procedure(self):
        a=Agent([]);task={'id':'task-1','goal':'Restart backup service and verify it is active',
            'evidence':[evidence_of('run_powershell',{'command':'must not be stored','target':'backup-service','timeout_sec':20},'exit=0\nbackup service active; password="REDACTED"','run-1')],
            'criteria':{'active':{'criterion':'service active','kind':'text_observed','status':'satisfied','evidence':'run-1'}}}
        self.assertIsNone(learned_procedure(task,'RKT','paused'))
        procedure=learned_procedure(task,'RKT','done');self.assertEqual(procedure['status'],'candidate');self.assertEqual(procedure['authority'],'none')
        self.assertEqual(procedure['steps'][0]['tool'],'run_powershell');self.assertEqual(procedure['success_criteria'][0]['evidence_id'],'run-1')
        self.assertEqual(procedure['steps'][0]['parameters']['timeout_sec'],20);self.assertTrue(procedure['parameters']['captured'])
        serialized=json.dumps(procedure,ensure_ascii=False);self.assertNotIn('must not be stored',serialized);self.assertNotIn('private-value',serialized)
        a.s.data['task_memory']=[{'id':'task-1','at':time.time(),'goal':task['goal'],'status':'done','procedure':procedure}]
        skills=json.loads(run_core_tool(a,'search_skills',{'query':'backup service restart'},[],{}))
        self.assertEqual(len(skills),1);self.assertEqual(skills[0]['id'],'task-1')
    def test_scoped_skill_is_recalled_before_first_mutation_and_stale_or_foreign_candidates_are_excluded(self):
        now=time.time()
        def item(ident,project,space,scope,age,title):
            return {'id':ident,'at':now-age*86400,'project':project,'space':space,
                    'memory_scope':scope,'goal':'restart backup service',
                    'procedure':{'id':ident,'title':title,'purpose':'restart and verify backup service',
                        'tools':['read_file','run_powershell'],'steps':[
                            {'order':1,'tool':'read_file','target':'OLD-SERVER\\old-runbook.md',
                             'parameters':{'path':'OLD-SERVER\\old-runbook.md'}},
                            {'order':2,'tool':'run_powershell','target':'OLD-SERVER'}],
                        'learned_at':now-age*86400,'status':'candidate','authority':'none',
                        'requires_adaptation':True}}
        a=Agent([reply(call('write_file',{'path':'result.txt','content':'done'},'first-mutation')),
                 reply(text='The task was completed after checking the current target.')])
        a.s.data.update(project='RKT/project',space='space-rkt',memory_scope='space:space-rkt',
            task_memory=[item('fresh','RKT/project','space-rkt','space:space-rkt',3,'Backup restart procedure'),
                         item('stale','RKT/project','space-rkt','space:space-rkt',365,'Backup restart old procedure'),
                         item('foreign','external environment/project','space-external environment','space:space-external environment',1,'Backup restart procedure FOREIGN SCOPE')])
        context=automatic_skill_context(a,'restart backup service')
        self.assertIn('Backup restart procedure',context)
        self.assertNotIn('old procedure',context)
        self.assertNotIn('FOREIGN SCOPE',context)
        self.assertNotIn('OLD-SERVER',context)
        a.turn('Restart backup service using the current project instructions')
        first_system='\n'.join(str(message.get('content','')) for message in a.requests[0]
                               if message.get('role')=='system')
        self.assertIn('Backup restart procedure',first_system)
        self.assertIn('Before the first mutation',first_system)
        self.assertNotIn('OLD-SERVER',first_system)
        self.assertEqual(a.tools.calls[0][0],'write_file')


class P0Budgets(unittest.TestCase):
    def test_limits_strict_types_and_ceiling(self):
        self.assertEqual(validated_limits({'steps':10,'seconds':60},{'steps':20,'seconds':120}),{'steps':10,'seconds':60})
        for bad in ({'steps':True},{'seconds':0},{'steps':21},{'tool_timeout':100}):
            with self.assertRaises(ValueError):validated_limits(bad,{'steps':20,'seconds':120})
    def test_exact_trust_scope(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as other:
            rules=[{'cwd':tmp,'command':'Get-Date','enabled':True}]
            self.assertTrue(trusted_command(rules,tmp,'Get-Date'));self.assertFalse(trusted_command(rules,tmp,'Get-Date; Remove-Item x'));self.assertFalse(trusted_command(rules,other,'Get-Date'));self.assertFalse(trusted_command([dict(rules[0],enabled=False)],tmp,'Get-Date'))
    def test_process_exit_and_bounded_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            r=run_process([sys.executable,'-c','import sys;print("x"*200000);print("TAIL");sys.exit(7)'],cwd=tmp,env=os.environ.copy(),timeout=5,limit=500)
            self.assertTrue(r.startswith('exit=7'));self.assertTrue(r.replace('\r\n','\n').endswith('TAIL\n'));self.assertLess(len(r),600)
    def test_cancel_long_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            mark=Path(tmp)/'late';start=time.monotonic();r=run_process([sys.executable,'-c',f'import time;from pathlib import Path;time.sleep(2);Path({str(mark)!r}).touch()'],cwd=tmp,env=os.environ.copy(),timeout=5,stopped=lambda:time.monotonic()-start>.25)
            self.assertTrue(r.startswith('CANCELLED'));self.assertLess(time.monotonic()-start,2);self.assertFalse(mark.exists())
    def test_timeout_stops_local_descendant(self):
        with tempfile.TemporaryDirectory() as tmp:
            mark=Path(tmp)/'late';child=f'import time;from pathlib import Path;time.sleep(.8);Path({str(mark)!r}).touch()';parent=f'import subprocess,sys,time;subprocess.Popen([sys.executable,"-c",{child!r}]);time.sleep(5)'
            r=run_process([sys.executable,'-c',parent],cwd=tmp,env=os.environ.copy(),timeout=.3);time.sleep(.9)
            self.assertTrue(r.startswith('TIMEOUT'));self.assertFalse(mark.exists())

if __name__=='__main__':unittest.main()
