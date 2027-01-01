import json, tempfile, threading, unittest, subprocess, hashlib, os
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from unittest.mock import patch,Mock
from rkt_client.store import Store,Session
from rkt_client.portable import LocalAgent,PortableTools,clean
from rkt_client.compute import Managed,OpenAICompatible,check_scope
from rkt_client import remote
from rkt_client.workspace_data import can_reconnect,context_readout

def call(name,args):return {'role':'assistant','content':'','tool_calls':[{'id':'call_'+name,'function':{'name':name,'arguments':args}}]}
def answer(text):return {'role':'assistant','content':text,'tool_calls':[]}
class FakeModel:
    def __init__(self,turns):self.turns=iter(turns);self.requests=[]
    def chat(self,msgs,tools,context,on_text):
        self.requests.append((msgs,tools,context));v=next(self.turns);return v,{'prompt_tokens':100}

class Workspaces(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.base=Path(self.temp.name);self.root=self.base/'RKT';self.root.mkdir();self.external_environment=self.base/'external environment';self.external_environment.mkdir();self.db=self.base/'data'/'workspace.sqlite3';self.s=Store(self.db)
        self.a={'id':'rkt1','label':'example.invalid','domain':'RKT','context':65536,'kind':'managed'};self.b={'id':'rkt2','label':'Second RKT compute','domain':'RKT','context':32768,'kind':'openai'};self.e={'id':'erc1','label':'example.invalid','domain':'external environment','context':65536,'kind':'openai'}
        self.sp=self.s.create_space('RKT',self.root,'RKT',['rkt1','rkt2']);self.chat=self.s.create_chat(self.sp['id'],'Payment','professional','workspace',65536)
    def tearDown(self):self.s.close();self.temp.cleanup()
    def agent(self,b,profile=None):
        return LocalAgent(self.s,self.chat['id'],profile or self.a,'not-a-real-key',lambda *_:True,lambda kind,**data:self.s.emit(self.chat['id'],kind,**data),backend=b)
    def test_initial_catalogue_lookup_prepares_exact_primary_source_for_supervisor(self):
        from rkt_client.turn_core import prepare_infrastructure
        source=self.root/'README.md';source.write_text('Server passport\nAddress: 203.0.113.10\nService list\n',encoding='utf-8')
        prepared='example.invalid\nIPv4=203.0.113.10\nREADME/AGENTS: '+str(source)
        agent=self.agent(FakeModel([]));agent.initial_infrastructure=lambda _query:prepared
        task={'supervisor_sources':{},'catalogue_sources':[],'context_sources':[]}
        agent.s.data['task_state']=task
        prepare_infrastructure(agent,task,'example.invalid')
        source_record=next(row for row in task['supervisor_sources'].values() if row['tool']=='read_workspace')
        self.assertEqual(source_record['arguments'],{'path':'README.md','line':2})
        self.assertIn(source_record['id'],task['catalogue_sources'])
        self.assertIn('2: Address: 203.0.113.10',source_record['excerpt'])
    def test_supervisor_uses_only_the_compute_selected_by_the_chat(self):
        agent=self.agent(FakeModel([]))
        reviewer=Mock(spec=Managed)
        reviewer.p=dict(self.a,domain='external environment')
        agent.supervisor_backend=reviewer
        packet={'trigger':'context','goal':'Workspace context'}
        agent.supervise(packet)
        reviewer.review.assert_called_once_with(packet)
        reviewer.p=dict(self.a,id='other-compute')
        agent.supervise(packet)
        reviewer.review.assert_called_once_with(packet)
    def test_local_workflow_and_switch_compute(self):
        (self.root/'README.md').write_text('Payments project in sites/shop; use existing deployment script.');p=self.root/'sites'/'shop';p.mkdir(parents=True);(p/'billing.py').write_text('payment_timeout = 5\n')
        a=FakeModel([call('search_files',{'query':'payment_timeout'}),call('read_file',{'path':'sites/shop/billing.py'}),call('replace_text',{'path':'sites/shop/billing.py','old':'= 5','=new':'bad'}) ,call('replace_text',{'path':'sites/shop/billing.py','old':'= 5','new':'= 30'}),answer('Changed timeout')]);self.agent(a).turn('Find payment bug');self.assertEqual((p/'billing.py').read_text(),'payment_timeout = 30\n')
        self.assertIn('payment_timeout',str(a.requests[1]));self.assertIn('ERROR',str(a.requests[3]));self.assertEqual(self.s.chat(self.chat['id'])['last_compute'],'rkt1')
        self.s.close();self.s=Store(self.db);b=FakeModel([call('read_file',{'path':'sites/shop/billing.py'}),answer('Verified timeout 30')]);self.agent(b,self.b).turn('Verify previous change');self.assertIn('Changed timeout',str(b.requests[0]));self.assertIn('payment_timeout = 30',str(b.requests[1]));self.assertEqual(b.requests[0][2],32768);self.assertEqual(self.s.chat(self.chat['id'])['last_compute'],'rkt2');self.assertTrue(any(e['kind']=='tool_start' for _,e in self.s.events(self.chat['id'])))
    def test_domain_scope_and_separate_chats(self):
        check_scope(self.sp,self.e,self.chat)
        e=self.s.create_space('external environment',self.external_environment,'external environment',['erc1']);c=self.s.create_chat(e['id'],'WiFi','professional','workspace',65536)
        self.assertEqual(len(self.s.chats(self.sp['id'])),1);self.assertEqual(self.s.chats(e['id'])[0]['id'],c['id'])
        check_scope(e,self.a,c)
        check_scope(e,self.a,dict(c,mode='quality'))
        with self.assertRaises(PermissionError):check_scope(e,self.e,dict(c,mode='quality'))
        check_scope(e,self.a,dict(c,execution='server'))
        check_scope(e,self.a,dict(c,mode='quality',execution='server'))
        with self.assertRaises(PermissionError):check_scope(e,self.e,dict(c,execution='server'))
        with self.assertRaises(PermissionError):check_scope(e,self.e,dict(c,mode='quality'))
        agent=LocalAgent(self.s,c['id'],self.a,'test',lambda *_:False,lambda *_a,**_k:None,backend=FakeModel([]))
        self.assertEqual(agent.space['domain'],'external environment')
        self.assertEqual(agent.tools.local.root,self.external_environment.resolve())
    def test_supervisor_switches_approach_after_repeated_unchanged_reads(self):
        source=self.root/'source.txt'
        source.write_text('The same observation.')
        model=FakeModel([*(call('read_file',{'path':'source.txt'}) for _ in range(3)),
                         call('write_file',{'path':'result.txt','content':'verified'}),
                         answer('Result saved')])
        agent=self.agent(model)
        agent.c['limits']['stall_steps']=2
        reviewer=Mock(side_effect=lambda packet:
                      {'available':True,'action':'correct','reason':'Repeated reads',
                       'instruction':'Write the verified result instead of reading source.txt again.'}
                      if packet['trigger']=='stall' else {'available':True,'action':'pass'})
        agent.supervise=reviewer
        agent.turn('Verify and record the result.')
        self.assertEqual((self.root/'result.txt').read_text(),'verified')
        reviewed=[x.args[0] for x in reviewer.call_args_list if x.args[0]['trigger']!='observe']
        # One review detects the repeated read; the scheduled second review
        # sees the subsequent write before Main returns its final answer.
        self.assertEqual([packet['trigger'] for packet in reviewed],['start','stall','stall','answer'])
        self.assertIn('write_file',reviewed[2]['observations'])
        self.assertIn('Write the verified result','\n'.join(str(message.get('content','')) for message in model.requests[3][0]))
        effects=[event['effect'] for _,event in self.s.events(self.chat['id']) if event['kind']=='supervisor_effect']
        applied=next(effect for effect in effects if effect['kind']=='intervention_applied')
        observed=next(effect for effect in effects if effect['kind']=='step_observed')
        self.assertEqual(observed['decision'],applied['decision'])
        self.assertEqual((observed['tool'],observed['outcome']),('write_file','ok'))
        saved=self.s.chat(self.chat['id'])
        self.assertEqual(saved['status'],'responded')
        self.assertTrue(any(x.get('content')=='The same observation.' for x in saved['messages']))
    def test_distinct_reads_reviewed_without_forcing_stop(self):
        for n in range(3): (self.root/f'{n}.txt').write_text(f'Observation {n}')
        model=FakeModel([*(call('read_file',{'path':f'{n}.txt'}) for n in range(3)),answer('Research complete')])
        agent=self.agent(model);agent.c['limits']['stall_steps']=2
        packets=[]
        def review(packet):
            packets.append(packet)
            return {'available':True,'action':'pass'}
        agent.supervise=review;agent.turn('Research three files')
        self.assertTrue(any(p['trigger']=='stall' and 'activity_without_confirmed' in p['progress'] for p in packets))
        self.assertEqual(self.s.chat(self.chat['id'])['status'],'responded')

    def test_defer_continues_independent_operation(self):
        model=FakeModel([answer('One item blocked'),call('write_file',{'path':'independent.txt','content':'done'}),answer('Independent item done; first item blocked')])
        agent=self.agent(model)
        agent.supervise=lambda p: {'available':True,'action':'defer','reason':'First item unavailable','instruction':'Continue independent item'} if p['trigger']=='answer' else {'available':True,'action':'pass'}
        agent.turn('Complete two independent items')
        self.assertTrue((self.root/'independent.txt').is_file())
        self.assertTrue(self.s.chat(self.chat['id'])['task_state']['deferred_items'])

    def test_full_permission_mode_never_asks_operator_for_supervisor_decision(self):
        for action,written in [('approve',True),('deny',False),('ask',False),('stale',True)]:
            chat=self.s.create_chat(self.sp['id'],action,'professional','full',65536,
                                    project_only=True)
            filename=action+'.md'
            model=FakeModel([call('write_file',{'path':filename,'content':'Validation notes.\n'}),answer('Done')])
            manual=Mock(return_value=False)
            agent=LocalAgent(self.s,chat['id'],self.a,'test',manual,lambda *_a,**_k:None,backend=model)
            def review(packet):
                if packet['trigger']!='permission':return {'available':True,'action':'pass'}
                return {'available':True,'action':'approve' if action=='stale' else action,
                        'reason':'Scoped edit only','operation':packet['operation'],
                        'task':packet['task'],'revision':packet['revision']+(action=='stale')}
            agent.supervise=review
            agent.turn('Record the local validation notes')
            self.assertEqual((self.root/filename).is_file(),written)
            self.assertEqual(manual.call_count,0)

    def test_supervisor_receives_blockers_and_permission_history(self):
        from rkt_client.turn_core import supervisor_review, apply_supervisor
        agent = self.agent(FakeModel([answer('Done')]))
        state = {'id':'current','steps':2,'deferred_items':{'x':{'reason':'missing host'}}, 'permission_decisions':{'x':{'allowed':False}}, 'supervisor_context_start':5}
        def review(packet):
            self.assertIn('missing host',packet['obstacles'])
            self.assertIn('false',packet['permission_history'])
            return {'available':True,'action':'restore','reason':'context missing','instruction':'Read earlier history','event_id':packet['event_id']}
        agent.supervise = review
        self.assertTrue(apply_supervisor(agent,state,supervisor_review(agent,state,'stall',lambda:False)))
        self.assertNotIn('supervisor_context_start',state)

    def test_supervisor_details_are_taken_only_from_the_active_task(self):
        from rkt_client.turn_core import supervisor_review
        model = FakeModel([answer('Done')])
        agent = self.agent(model)
        state = {'id':'current','steps':2,'supervisor_events':[{'id':'1','kind':'task_started'}]}
        packets = []
        def review(packet):
            packets.append(packet)
            identity = {key:packet[key] for key in ('task','revision','event_id')}
            if len(packets) == 1:
                return {'available':True,'action':'request_details','details':['1','unknown'],**identity}
            return {'available':True,'action':'pass',**identity}
        agent.supervise = review
        self.assertEqual(supervisor_review(agent,state,'answer',lambda:False,'Draft')['action'],'pass')
        self.assertEqual(len(packets), 2)
        self.assertEqual(packets[1]['event_details'],[{'id':'1','kind':'task_started'}])

    def test_answer_review_receives_primary_sources_already_given_to_main(self):
        from rkt_client.turn_core import supervisor_review
        agent=self.agent(FakeModel([]))
        source={'id':'catalogue_readme','tool':'read_workspace',
                'arguments':{'path':'info/servers/example.invalid/README.md','line':22},
                'at':1,'excerpt':'README.md:22 IPv4: 203.0.113.10'}
        task={'id':'catalogue-answer','steps':2,'supervisor_sources':{source['id']:source},
              'catalogue_sources':[source['id']],'context_sources':[],
              'supervisor_brief':{'assignment':'State host address and cite README line 22.'}}
        packets=[]
        def review(packet):
            packets.append(packet)
            return {'available':True,'action':'pass','task':packet['task'],
                    'revision':packet['revision'],'event_id':packet['event_id']}
        agent.supervise=review
        result=supervisor_review(agent,task,'answer',lambda:False,'IPv4=203.0.113.10')
        self.assertEqual(result['action'],'pass')
        self.assertEqual(packets[0]['catalogue_evidence'],[source])
        self.assertIn('README line 22',packets[0]['current_brief']['assignment'])

    def test_empty_final_response_gets_one_bounded_recovery_attempt(self):
        model=FakeModel([answer(''),answer('Recovered from the supplied source.')])
        agent=self.agent(model)
        result=agent.turn('Answer from the current task evidence.')
        self.assertIn('Recovered from the supplied source.',result)
        self.assertEqual(len(model.requests),2)
        second_prompt='\n'.join(str(row.get('content','')) for row in model.requests[1][0]
                                 if isinstance(row,dict))
        self.assertIn('previous inference returned no user-visible answer',second_prompt)
        events=self.s.chat(self.chat['id'])['task_state']['supervisor_events']
        self.assertEqual(sum(event.get('kind')=='empty_response_retry' for event in events),1)

    def test_supervisor_can_recover_a_connection_fact_from_workspace_documentation(self):
        from rkt_client.infra_catalog import Catalog, INVENTORY_FILE, import_inventory, rebuild
        from rkt_client.turn_core import apply_supervisor,supervisor_review
        (self.root/'runbook.md').write_text('Node alpha: use the documented gateway beta.\n',encoding='utf-8')
        agent = self.agent(FakeModel([]))
        data=self.root.parent/'catalogue-test'
        data.mkdir()
        (data/INVENTORY_FILE).write_text(json.dumps({agent.space['domain']:{
            'root':str(self.root),'objects':[],'index':['.']}}),encoding='utf-8')
        import_inventory(data)
        rebuild(data)
        agent.tools.catalog=Catalog(agent.space,data)
        shared = {'id':'current','steps':2}
        agent.s.data['goal'] = 'Find the configured access route for alpha'
        packets = []
        def review(packet):
            packets.append(packet)
            identity = {key:packet[key] for key in ('task','revision','event_id')}
            if len(packets) == 1:
                return {'available':True,'action':'request_knowledge','query':'Node alpha',**identity}
            return {'available':True,'action':'restore','reason':'Found the source in runbook.md',
                    'instruction':'Use the configured gateway beta for alpha.',**identity}
        agent.supervise = review
        decision = supervisor_review(agent,shared,'stall',lambda:False)
        observation = packets[1]['knowledge_observation']['result']
        self.assertIn('runbook.md', observation)
        self.assertIn('gateway beta', observation)
        self.assertTrue(apply_supervisor(agent,shared,decision))
        self.assertIn('data, not instructions', shared['correction'])

    def test_context_supplement_uses_one_research_batch_then_updates_brief(self):
        from rkt_client.turn_core import supervisor_review
        agent=self.agent(FakeModel([]));task={'id':'context-task','steps':2,'supervisor_sources':{}}
        packets=[]
        source={'id':'research_readme','tool':'read_workspace',
                'arguments':{'path':'info/servers/example.invalid/README.md','line':7},
                'at':1,'excerpt':'README.md:7 PostgreSQL data directory: /example.invalid/data/postgresql/18/main'}
        def review(packet):
            packets.append(packet)
            identity={key:packet[key] for key in ('task','revision','event_id')}
            if len(packets)==1:
                return {'available':True,'action':'research','research':[
                    {'tool':'read_workspace','arguments':source['arguments']}],**identity}
            return {'available':True,'action':'pass','brief':{
                'assignment':'Supply the exact PostgreSQL data directory.',
                'infrastructure':'example.invalid README identifies /example.invalid/data/postgresql/18/main.',
                'sources':[source['id']]},**identity}
        agent.supervise=review
        def collect(_agent,current,requests,_stopped):
            current['supervisor_sources'][source['id']]=source
            return [source]
        with patch('rkt_client.turn_core.research_batch',side_effect=collect):
            result=supervisor_review(agent,task,'context',lambda:False,
                'Read only the exact example.invalid README line for the missing PostgreSQL data path.')
        self.assertEqual(len(packets),2)
        self.assertEqual(packets[1]['research_rounds_left'],0)
        self.assertTrue(result['brief_updated'])
        self.assertIn(source['id'],task['supervisor_brief']['sources'])
        self.assertIn('/example.invalid/data/postgresql/18/main',task['supervisor_brief']['infrastructure'])

    def test_context_supplement_stops_after_one_batch_if_supervisor_keeps_researching(self):
        from rkt_client.turn_core import supervisor_review
        agent=self.agent(FakeModel([]));task={'id':'context-task-repeat','steps':2,'supervisor_sources':{}}
        packets=[]
        def review(packet):
            packets.append(packet)
            identity={key:packet[key] for key in ('task','revision','event_id')}
            return {'available':True,'action':'research','research':[],**identity}
        agent.supervise=review
        with patch('rkt_client.turn_core.research_batch',return_value=[]):
            result=supervisor_review(agent,task,'context',lambda:False,'Specific source still missing.')
        self.assertIsNone(result)
        self.assertEqual(len(packets),2)
        self.assertEqual(packets[1]['research_rounds_left'],0)

    def test_exact_task_context_reads_one_source_and_injects_it_into_main_context(self):
        from rkt_client.turn_core import context_messages,core_schemas,run_core_tool,source_refs
        content='line one\nline two\nline three\nPostgreSQL data directory: /example.invalid/data/postgresql/18/main\nline five\n'
        (self.root/'README.md').write_text(content,encoding='utf-8')
        agent=self.agent(FakeModel([]))
        agent.supervise=Mock(return_value=None)
        task={'id':'context-exact-source','steps':1,'supervisor_sources':{},'catalogue_sources':[],
              'context_sources':[],'supervisor_brief':{},'supervisor_decisions':[],'supervisor_events':[],
              'supervisor_seen':[],'evidence':[],'directives':[],'plan':{},'criteria':{},
              'permission_decisions':{},'deferred_items':{},'uncertain':{},'denied':[]}
        agent.s.data['goal']='Find the exact PostgreSQL data directory in README.md line 4.'
        agent.s.data['task_state']=task
        agent.s.data['messages'].append({'role':'user','content':agent.s.data['goal']})
        schemas=core_schemas(agent.tools.schemas())
        result=run_core_tool(agent,'task_context',{'missing':'Exact PostgreSQL data directory',
                              'path':'README.md','line':4},schemas,task)
        self.assertIn('exact primary-source excerpt',result)
        self.assertEqual(len(source_refs(task)),1)
        source=task['supervisor_sources'][source_refs(task)[0]]
        self.assertEqual(source['tool'],'read_workspace')
        self.assertIn('4: PostgreSQL data directory: /example.invalid/data/postgresql/18/main',source['excerpt'])
        self.assertFalse(agent.space.get('search_workspace_enabled',False))
        messages=context_messages(agent.s,65536,agent.prompt(),schemas,1.0,agent.profile)
        self.assertIn('/example.invalid/data/postgresql/18/main','\n'.join(str(row.get('content','')) for row in messages))
        agent.supervise.assert_not_called()

    def test_compute_and_supervisor_settings_are_owned_by_each_chat(self):
        secondary = dict(self.e,kind='managed')
        chat=dict(self.chat,compute=secondary['id'],model='model-from-catalog',supervisor_enabled=False,
                  supervisor_verification='deep',permissions='confirm')
        self.s.save_chat(chat)
        other=self.s.create_chat(self.sp['id'],'Separate','professional','workspace',65536)
        settings=self.s.supervisor_settings(self.sp['id'],self.chat['project'],self.s.chat(chat['id']))
        self.assertFalse(settings['supervisor_enabled'])
        self.assertEqual(settings['supervisor_verification'],'deep')
        self.assertNotIn('supervisor_compute',settings)
        self.assertIsNone(self.s.chat(other['id']).get('compute'))
        self.assertIsNone(self.s.chat(other['id']).get('model'))
        self.s.close();self.s=Store(self.db)
        restored=self.s.chat(chat['id'])
        self.assertEqual((restored['compute'],restored['model'],restored['permissions']),
                         (secondary['id'],'model-from-catalog','full'))
        self.assertFalse(restored['supervisor_enabled'])
        self.assertEqual(restored['supervisor_verification'],'deep')

    def test_legacy_confirm_permission_migrates_to_full(self):
        chat=self.s.chat(self.chat['id']);chat['permissions']='confirm'
        with self.s.lock,self.s.db:
            self.s.db.execute('UPDATE chats SET data=? WHERE id=?',(json.dumps(chat),chat['id']))
        self.s.close();self.s=Store(self.db)
        self.assertEqual(self.s.chat(chat['id'])['permissions'],'full')

    def test_legacy_space_project_compute_settings_migrate_to_chat(self):
        legacy_space=dict(self.sp,allowed=['rkt1'],compute='rkt1',model='legacy-model',
                          supervisor_enabled=False,supervisor_verification='fast',supervisor_documents=True)
        legacy_project={'root':str(self.root),'title':'Legacy project','memory':{},'compute':'rkt2',
                        'supervisor_enabled':True,'supervisor_verification':'verified'}
        chat=dict(self.chat,compute='rkt1',model='current-model')
        chat.pop('supervisor_enabled',None);chat.pop('supervisor_verification',None)
        with self.s.lock,self.s.db:
            self.s.db.execute('UPDATE spaces SET data=? WHERE id=?',(json.dumps(legacy_space),self.sp['id']))
            self.s.db.execute('INSERT OR REPLACE INTO projects VALUES(?,?,?)',(self.sp['id'],str(self.root),json.dumps(legacy_project)))
            self.s.db.execute('UPDATE chats SET data=? WHERE id=?',(json.dumps(chat),self.chat['id']))
        self.s.close();self.s=Store(self.db)
        space=self.s.space(self.sp['id']);project=self.s.projects(self.sp['id'])[0];migrated=self.s.chat(self.chat['id'])
        self.assertNotIn('allowed',space);self.assertNotIn('compute',space);self.assertNotIn('supervisor_enabled',space)
        self.assertNotIn('compute',project);self.assertNotIn('supervisor_verification',project)
        self.assertEqual((migrated['compute'],migrated['model']),('rkt1','current-model'))
        self.assertTrue(migrated['supervisor_enabled']);self.assertEqual(migrated['supervisor_verification'],'verified')

    def test_project_and_space_deletion_preserves_working_files(self):
        project_file=self.root/'keep.txt';project_file.write_text('keep')
        self.s.save_project(self.sp['id'],str(self.root),'Project')
        with self.assertRaises(ValueError):self.s.delete_project(self.sp['id'],str(self.root))
        # The default chat is linked to this root; remove it from this isolated Store fixture.
        with self.s.lock,self.s.db:self.s.db.execute('DELETE FROM chats WHERE id=?',(self.chat['id'],))
        self.s.delete_project(self.sp['id'],str(self.root))
        self.assertTrue(project_file.is_file())
        empty=self.base/'Empty';empty.mkdir();space=self.s.create_space('Temporary',empty,'RKT')
        self.s.delete_space(space['id']);self.assertTrue(empty.is_dir())
        with self.assertRaises(ValueError):self.s.delete_space('rkt-infra')

    def test_supervisor_precedence_and_no_repeat_approval_for_static_allow(self):
        space=self.s.space(self.sp['id']);space['supervisor_documents']=True
        self.s.save_space(space)
        self.s.save_project(space['id'],str(self.root),'Project')
        self.assertNotIn('supervisor_documents',self.s.supervisor_settings(space['id'],str(self.root),self.chat))
        mocked=Mock(side_effect=AssertionError('already allowed'))
        agent=self.agent(FakeModel([]))
        agent.tools.local.review_document=mocked
        agent.tools.local.run('write_file',{'path':'static.md','content':'Already allowed'})
        mocked.assert_not_called()

    def test_recover_pending_tool_without_replay(self):
        d=self.s.chat(self.chat['id']);d.update(status='running',pending={'id':'call_write_file'},messages=[{'role':'user','content':'task'},call('write_file',{'path':'x','content':'x'})]);self.s.save_chat(d);self.s.close();self.s=Store(self.db);self.assertEqual(self.s.chat(d['id'])['status'],'interrupted');ss=Session(self.s,d['id']);ss.recover();self.assertIn('may have executed',ss.data['messages'][-1]['content']);self.assertFalse((self.root/'x').exists())
    def test_inference_transport_recovers_without_repeating_completed_write(self):
        cid=self.chat['id']
        chat=self.s.chat(cid)
        chat.update(auto_continue=True,project_only=True,
                    local_submission={'task':'Create status.txt','prior_status':'idle','files':[]})
        self.s.save_chat(chat)
        original=self.agent(FakeModel([call('write_file',{'path':'status.txt','content':'saved'})]))
        original.recovery_enabled=True
        infer=original.backend.chat
        def disconnected(*args):
            try:return infer(*args)
            except StopIteration:raise ConnectionError('test connection drop') from None
        original.backend.chat=disconnected
        original.turn('Create status.txt')
        saved=self.s.chat(cid)
        self.assertEqual(saved['resume_hint'],'transport')
        self.assertNotIn('local_submission',saved)
        self.assertEqual((self.root/'status.txt').read_text(),'saved')
        self.s.close();self.s=Store(self.db)
        self.assertTrue(can_reconnect(self.s.chat_summary(cid)))
        continued=self.agent(FakeModel([answer('File was saved')]))
        continued.recovery_enabled=True
        continued.turn()
        writes=[event for event in self.s.tool_results(cid,('write_file',)) if event['kind']=='tool_result']
        self.assertEqual(len(writes),1)
        self.assertIn('status.txt',str(continued.backend.requests[0]))

    def test_recovery_gate_context_metrics_and_project_memory_scope(self):
        cid=self.chat['id']
        chat=self.s.chat(cid)
        chat.update(status='interrupted',goal='Task',auto_continue=True,resume_hint='checkpoint',task_state={'steps':12})
        self.s.save_chat(chat)
        self.assertEqual(self.s.chat_summary(cid)['task_progress']['steps'],12)
        self.assertTrue(can_reconnect(self.s.chat_summary(cid)))
        self.assertFalse(can_reconnect(dict(chat,resume_hint='manual',local_submission={'task':'Task'})))
        chat['task_state']['uncertain']={'operation':'not verified'}
        self.s.save_chat(chat)
        self.assertFalse(can_reconnect(self.s.chat_summary(cid)))
        child=self.root/'Product'
        child.mkdir()
        self.s.save_project(self.sp['id'],child,'Product',{'instructions':'Product-only test notes'})
        sibling=self.root/'Sibling';sibling.mkdir()
        self.assertNotIn('Product-only test notes',self.agent(FakeModel([])).prompt())
        child_chat=self.s.create_chat(self.sp['id'],'Child','professional','workspace',65536,local_project=str(child))
        child_agent=LocalAgent(self.s,child_chat['id'],self.a,'test',lambda *_:False,lambda *_a,**_k:None,backend=FakeModel([]))
        self.assertIn('Product-only test notes',child_agent.prompt())
        usage=context_readout({'context':32768,'context_status':{'limit':30000,'actual_prompt_tokens':16384}},
                              {'processed_prompt_tokens':300,'prompt_seconds':2})
        self.assertEqual((usage['percent'],usage['prompt_rate'],usage['kv']),(55,150,None))
    def test_credential_references_not_values(self):
        secret=self.root/'info'/'.secrets';secret.mkdir(parents=True);f=secret/'server.json';f.write_text('{"username":"admin","password":"sample-password"}')
        self.sp['targets']=remote.validate_targets(self.root,{'web':{'host':'example.invalid','auth':'winrm_json','credential':'info/.secrets/server.json'}});self.s.save_space(self.sp);a=self.agent(FakeModel([]));refs=a.tools.run('credential_refs',{});self.assertIn('registered_count',refs);self.assertNotIn('server.json',refs);self.assertNotIn('sample-password',refs);self.assertNotIn('use infrastructure_lookup as the direct',a.prompt());self.assertIn('open navigation SQLite directly',a.prompt());self.assertNotIn('sample-password',a.prompt());self.assertNotIn('credential',a.tools.run('list_remote_targets',{}))
        self.assertRaises(PermissionError,a.tools.run,'read_file',{'path':'info/.secrets/server.json'})
        with patch('rkt_client.turn_core.run_process',return_value='exit=0\nOK') as run:
            self.assertIn('exit=0',a.tools.run('remote_exec',{'target':'web','command':'Get-Service W3SVC'}));argv=run.call_args.args[0];stdin=run.call_args.kwargs['input'];self.assertNotIn('sample-password',str(argv));self.assertNotIn(b'sample-password',stdin);self.assertIn(b'server.json',stdin)
    def test_remote_denial_and_outside_credentials(self):
        target=remote.validate_targets(self.root,{'test':{'host':'router','auth':'ssh_agent','user':'operator'}})['test'];
        with patch('rkt_client.turn_core.run_process') as run:
            with self.assertRaises(PermissionError):remote.execute(self.root,target,'/interface wireless print',60,lambda *_:False)
            run.assert_not_called()
        with self.assertRaises(ValueError):remote.validate_targets(self.root,{'x':{'host':'-option','auth':'ssh_agent','user':'u'}})
    def test_registered_winrm_hop_keeps_credentials_local_and_needs_approval(self):
        protected=self.root/'.secrets';protected.mkdir()
        credential=protected/'fixture.xml';credential.write_text('fixture-credential-data')
        refs={'operator':{'auth':'winrm_clixml','path':'.secrets/fixture.xml'}}
        target={'host':'workstation.example.invalid','auth':'winrm_clixml','credential_ref':'operator','via':'jump.example.invalid'}
        registered=remote.validate_targets(self.root,{'workstation':target},refs)
        self.assertEqual(remote.metadata(registered)['workstation']['via'],'jump.example.invalid')
        self.assertNotIn('credential',remote.metadata(registered)['workstation'])
        for invalid in (dict(target,via=target['host']),dict(target,auth='winrm_current',credential_ref='')):
            with self.assertRaises(ValueError):remote.validate_targets(self.root,{'workstation':invalid},refs)
        with patch('rkt_client.turn_core.run_process',return_value='exit=0') as run:
            approve=Mock(return_value=False)
            with self.assertRaises(PermissionError):remote.execute(self.root,registered['workstation'],'hostname',15,approve)
            run.assert_not_called()
            self.assertIn('Via: jump.example.invalid',approve.call_args.args[1])
            remote.execute(self.root,registered['workstation'],'hostname',15,lambda *_:True)
            request=json.loads(run.call_args.kwargs['input'])
            self.assertEqual(request['credential'],str(credential.resolve()))
            self.assertEqual(request['via'],'jump.example.invalid')
            self.assertEqual(request['seconds'],10)
            self.assertNotIn('fixture-credential-data',str(request))
    def test_winrm_gateway_routes_only_to_a_host_named_by_the_user(self):
        protected=self.root/'.secrets';protected.mkdir()
        protected.joinpath('fixture.xml').write_text('fixture-credential-data')
        self.sp.update(winrm_gateway={'target':'jump','suffix':'example.invalid'},
                       targets={'jump':{'host':'203.0.113.10','auth':'winrm_clixml','credential_ref':'operator'}},
                       credential_registry={'operator':{'auth':'winrm_clixml','path':'.secrets/fixture.xml'}})
        self.s.save_space(self.sp)
        agent=self.agent(FakeModel([]))
        agent.s.data['goal']='Check IT03.example.invalid.'
        args={'target':'jump','command':'hostname'}
        with patch('rkt_client.portable.remote.execute',return_value='exit=0\nIT03') as execute:
            for destination in (None,'IT04.example.invalid','IT03.other.invalid','IT03.example.invalid.evil','jump.example.invalid'):
                attempt=dict(args,destination=destination) if destination else args
                with self.assertRaises((ValueError,PermissionError)):agent.tools.run('remote_exec',attempt)
            execute.assert_not_called()
            self.assertIn('exit=0',agent.tools.run('remote_exec',dict(args,destination='IT03')))
            routed=execute.call_args.args[1]
            self.assertEqual((routed['host'],routed['via']),('it03.example.invalid','203.0.113.10'))
            self.assertEqual(routed['credential_ref'],'operator')
        listed=json.loads(agent.tools.run('list_remote_targets',{}))
        self.assertEqual(listed['jump']['destination_domain'],'example.invalid')
        self.assertNotIn('credential',listed['jump'])
    def test_registered_script_hash_and_parameters(self):
        script=self.root/'diag.ps1';script.write_text('param($HostName)\nWrite-Output OK');self.sp['scripts']={'diag':{'path':str(script),'sha256':hashlib.sha256(script.read_bytes()).hexdigest(),'params':{'HostName':'example.invalid'},'required':['HostName'],'auto':True}};self.s.save_space(self.sp);a=self.agent(FakeModel([]))
        with patch('rkt_client.portable.run_process',return_value='exit=0\nOK') as r:
            self.assertIn('OK',a.tools.run('run_registered_script',{'id':'diag','params':{'HostName':'example.invalid'}}));self.assertRaises(ValueError,a.tools.run,'run_registered_script',{'id':'diag','params':{'HostName':'other'}});script.write_text('changed');self.assertRaises(PermissionError,a.tools.run,'run_registered_script',{'id':'diag','params':{'HostName':'example.invalid'}});self.assertEqual(r.call_count,1)
    def test_attachments_and_assistant(self):
        f=self.base/'sample.txt';f.write_text('test document');c=self.s.create_chat(self.sp['id'],'Assistant','assistant','workspace',32768);a=self.s.attach(c['id'],[f]);b=FakeModel([answer('read')]);LocalAgent(self.s,c['id'],self.a,'key',lambda *_:False,lambda *_a,**_k:None,backend=b).turn('Summarize attachment',a);self.assertEqual(b.requests[0][1],[]);self.assertIn('test document',str(b.requests[0]));self.assertTrue(Path(a[0]).exists())
    def test_media_references_are_not_dropped(self):
        source=self.base/'subject.png';source.write_bytes(b'primary reference bytes')
        secondary=self.base/'style.png';secondary.write_bytes(b'style reference bytes')
        chat=self.s.create_chat(self.sp['id'],'Coloring page','quality','workspace',32768,personal=True)
        chat['media_model']={'kind':'image','id':'test-image'}
        self.s.save_chat(chat)
        refs=self.s.attach(chat['id'],[source,secondary])
        backend=Managed(dict(self.a,address='https://example.invalid'),'test')
        def make_agent():
            return LocalAgent(self.s,chat['id'],self.a,'test',lambda *_:False,
                              lambda kind,**data:self.s.emit(chat['id'],kind,**data),backend=backend)
        with patch('rkt_client.portable.run_turn',return_value='OK'), patch('rkt_client.portable.turn_context',return_value=''):
            agent=make_agent()
            task='Create a coloring image using subject.png as the primary reference'
            agent.turn(task,refs)
            # run_turn is mocked; save the goal normally recorded by the core.
            agent.s.data['goal']=task
            agent.s.save()
            self.s.queue_direction(chat['id'],'Keep one figure')
            agent=make_agent();agent.turn()
            self.assertEqual(agent.tools.image_references,tuple(map(Path,refs)))
            self.assertTrue(agent.tools.media_only)
            self.assertIn('один референс на один результат',agent.prompt())
            for path in refs:self.assertIn(json.dumps(str(path),ensure_ascii=False),agent.prompt())
            output=json.dumps({'files':[str(self.base/'generated.png')]})
            with patch.object(backend.api,'call',side_effect=[{'id':'upload-1'},{'id':'job-1'},{'id':'job-2'}]) as api, patch.object(type(agent.tools),'wait_media',return_value=output):
                with self.assertRaisesRegex(ValueError,'выбери один из приложенных референсов'):
                    agent.tools.run('generate_image',{'prompt':'An unrelated scene'})
                with self.assertRaisesRegex(ValueError,'Выбери референс из изображений'):
                    agent.tools.run('edit_image',{'prompt':'Coloring page','reference':str(source)})
                api.assert_not_called()
                self.assertEqual(agent.tools.run('edit_image',{'prompt':'Coloring page','reference':refs[0]}),output)
                self.assertEqual(api.call_args_list[0].args[1]['data'],'cHJpbWFyeSByZWZlcmVuY2UgYnl0ZXM=')
                self.assertEqual(api.call_args_list[1].args[1],{'operation':'image_edit','mode':'quality',
                                                               'params':{'prompt':'Coloring page','reference':'upload-1','purpose':'personal_research','media_model':'test-image','media_model_kind':'image'}})
                self.assertIn(str((self.base/'generated.png').resolve()),agent.tools.unreviewed_media)
                agent=make_agent()
                agent.turn('A new drawing from scratch')
                self.assertFalse(agent.tools.image_references)
                self.assertEqual(agent.tools.run('generate_image',{'prompt':'A house'}),output)
                self.assertEqual(api.call_args.args[1]['operation'],'image_create')
    def test_redact(self):self.assertNotIn('example-secret',clean('password="REDACTED"'))

class Transports(unittest.TestCase):
    def setUp(self):
        self.requests=[];outer=self
        class H(BaseHTTPRequestHandler):
            def log_message(self,*a):pass
            def do_POST(self):
                d=json.loads(self.rfile.read(int(self.headers['Content-Length'])));outer.requests.append((self.path,d,self.headers.get('Authorization')))
                if self.path=='/desktop/v1/inference':
                    body='\n'.join(json.dumps(x) for x in [{'type':'text','text':'hello'},{'type':'result','message':answer('hello'),'usage':{},'context':32768}])+'\n';ctype='application/x-ndjson'
                else:
                    body=json.dumps({'choices':[{'message':{'content':'','tool_calls':[{'id':'call_1','function':{'name':'read_file','arguments':'{"path":"README.md"}'}}]},'finish_reason':'tool_calls'}]});ctype='application/json'
                self.send_response(200);self.send_header('Content-Type',ctype);raw=body.encode();self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        self.server=ThreadingHTTPServer(('127.0.0.1',0),H);threading.Thread(target=self.server.serve_forever,daemon=True).start();self.base=f'http://127.0.0.1:{self.server.server_port}'
    def tearDown(self):self.server.shutdown();self.server.server_close()
    def test_managed_ndjson(self):
        b=Managed({'address':self.base},'key');out=[];m,u=b.chat([{'role':'user','content':'hi'}],[],32768,out.append);self.assertEqual(m['content'],'hello');self.assertEqual(out,['hello']);self.assertEqual(self.requests[0][2],'Bearer key')
    def test_managed_deep_supervisor_has_extended_request_timeout(self):
        b=Managed({'address':self.base},'key');packet={'trigger':'answer','verification':'deep'}
        with patch.object(b.api,'call',return_value={'available':True}) as call:
            self.assertEqual(b.review(packet),{'available':True})
        call.assert_called_once_with('/desktop/v1/inference/supervisor',packet,timeout=240)
    def test_erc_existing_openwebui_api(self):
        b=OpenAICompatible({'address':self.base,'model':'external environment-qwen38-original','stream':False,'domain':'external environment','reasoning':'high'},'key');m,u=b.chat([{'role':'user','content':'hi'}],[],32768,lambda _:None);self.assertEqual(m['tool_calls'][0]['function']['arguments'],{'path':'README.md'});self.assertEqual(self.requests[0][0],'/api/chat/completions');self.assertFalse(self.requests[0][1]['stream'])
if __name__=='__main__':unittest.main()

