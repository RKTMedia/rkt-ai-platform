import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from rkt_client.permission_engine import authorize, validate_rules
from rkt_client.portable import LocalAgent
from rkt_client.store import Store
from test_workspace import FakeModel, answer, call


class PermissionEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.store = Store(root/'data'/'workspace.sqlite3')
        self.addCleanup(self.store.close)
        project = root/'lab'
        project.mkdir()
        self.space = self.store.create_space('Lab',project,'RKT',['model'])
        self.space['targets'] = {'test': {'host':'lab.example.invalid', 'auth':'winrm_current'}}
        self.arguments = {'target':'test','command':'Get-Service -Name Spooler'}
        self.rule = {'id':'lab-service-status','effect':'delegate','tool':'remote_exec',
                     'category':'remote','profiles':['full'],'resource':'lab.example.invalid',
                     'arguments':self.arguments}
        self.space['permission_rules'] = [self.rule]
        self.store.save_space(self.space)
        self.chat = self.store.create_chat(self.space['id'],'Service status','professional','full',65536)
        self.profile = {'id':'model','domain':'RKT','kind':'managed','label':'Test'}
        self.manual = Mock(return_value=False)
        self.calls = []
        self.asked = []

    def agent(self, model):
        return LocalAgent(self.store,self.chat['id'],self.profile,'unused',self.manual,
                          lambda kind,**data:self.calls.append((kind,data)),backend=model)

    def reviewer(self, packet):
        if packet['trigger']!='permission':
            return None
        self.asked.append(packet)
        return {key:packet[key] for key in ('operation','task','revision','event_id')} | {
            'available':True,'action':'approve','reason':'This is the registered service status query.'}

    def run_query(self, arguments=None, reviewer=None):
        model = FakeModel([call('remote_exec', arguments or self.arguments), answer('Observed status.'),
                           answer('Recorded outcome.')])
        agent = self.agent(model)
        agent.supervise = reviewer or self.reviewer
        with patch('rkt_client.turn_core.run_process',return_value='exit=0\nRunning') as process:
            agent.turn('Report the status of the named service on lab.example.invalid.')
        return process

    def test_scoped_supervisor_decision_reaches_real_remote_tool_entry_point(self):
        process = self.run_query()
        process.assert_called_once()
        self.manual.assert_not_called()
        request = self.asked[0]['requested_operation']
        self.assertEqual(request['arguments'],self.arguments)
        self.assertEqual(request['profile'],'full')
        self.assertEqual(request['resource'],'lab.example.invalid')
        self.assertEqual(request['delegation']['rule'],self.rule['id'])
        decision = next(data for kind,data in self.calls if kind=='permission_decision')
        self.assertEqual((decision['source'],decision['allowed']),('supervisor',True))

    def test_changed_safe_command_uses_default_policy(self):
        self.run_query(dict(self.arguments,command='Get-Service -Name LanmanServer')).assert_called_once()
        self.manual.assert_not_called()
        self.assertTrue(self.asked[0]['requested_operation']['delegation']['safe_auto'])

    def test_unfamiliar_command_reaches_semantic_reviewer(self):
        from rkt_client.permission_engine import safe_candidate
        args=dict(self.arguments,command='Get-Uptime')
        self.assertFalse(safe_candidate(dict(tool='remote_exec',registered=True,arguments=args)))
        self.run_query(args).assert_called_once()
        self.manual.assert_not_called()
        self.assertFalse(self.asked[0]['requested_operation']['risk_context']['known_diagnostic_or_guarded_form'])

    def test_supervisor_rejection_stops_full_mode_without_operator_prompt(self):
        self.space['permission_rules'] = [{'id':'wide','effect':'delegate'}]
        self.store.save_space(self.space)
        def reviewer(packet):
            result=self.reviewer(packet)
            if result: result.update(action='ask',reason='Service restart affects infrastructure.')
            return result
        self.run_query(dict(self.arguments,command='Restart-Service -Name DNS'),reviewer).assert_not_called()
        self.manual.assert_not_called()

    def test_full_mode_without_reviewer_never_prompts_operator(self):
        self.run_query(dict(self.arguments,command='Get-Uptime'),lambda packet:None).assert_called_once()
        self.manual.assert_not_called()

    def test_explicit_delegation_fails_closed_when_reviewer_is_unavailable(self):
        self.run_query(reviewer=lambda packet:None).assert_not_called()
        self.manual.assert_not_called()

    def test_classifier_denial_stops_without_operator_prompt(self):
        def reviewer(packet):
            result=self.reviewer(packet)
            if result: result['action']='deny'
            return result
        self.run_query(reviewer=reviewer).assert_not_called()
        self.manual.assert_not_called()

    def test_safe_candidate_rejects_shell_composition(self):
        from rkt_client.permission_engine import safe_candidate
        for command in ('Get-Service; Restart-Service DNS', 'Get-Service | Invoke-Expression', 'Get-Service -ComputerName other', 'ipconfig /release', 'Get-Service $(whoami)'):
            self.assertFalse(safe_candidate(dict(tool='remote_exec',registered=True,arguments={'command':command})))

    def test_explicit_deny_overrides_delegation(self):
        self.space['permission_rules'] += [dict(self.rule,id='deny-status',effect='deny')]
        self.store.save_space(self.space)
        self.run_query().assert_not_called()
        self.manual.assert_not_called()
        self.assertEqual(self.asked,[])
        decision = next(data for kind,data in self.calls if kind=='permission_decision')
        self.assertFalse(decision['allowed'])
        self.assertEqual(decision['rule'],'deny-status')

    def test_policy_change_during_review_cannot_grant_permission(self):
        def changed(packet):
            decision = self.reviewer(packet)
            if decision:
                self.space['permission_rules'] = []
                self.store.save_space(self.space)
            return decision
        self.run_query(reviewer=changed).assert_not_called()
        decision = next(data for kind,data in self.calls if kind=='permission_decision')
        self.assertFalse(decision['allowed'])

    def test_prior_operator_decision_is_scoped_to_same_task_and_operation(self):
        self.space['permission_rules'] = []
        self.store.save_space(self.space)
        agent = self.agent(FakeModel([]))
        agent.tools.permissions='confirm'
        agent.s.data['task_state'] = {'id':'current','steps':2}
        agent._permission_call = {'tool':'remote_exec','arguments':self.arguments}
        prompt = Mock(return_value=True)
        self.assertTrue(authorize(agent,'remote','exact details',prompt))
        self.assertTrue(authorize(agent,'remote','exact details',prompt))
        self.assertEqual(prompt.call_count,1)
        self.assertTrue(authorize(agent,'remote','changed details',prompt))
        self.assertEqual(prompt.call_count,2)

    def test_scope_accepts_new_commands(self):
        self.space['permission_rules'] = [{'id':'admin','effect':'delegate','profiles':['full'], 'categories':['remote'], 'resource_groups':{'windows':['lab.example.invalid']}}]
        self.store.save_space(self.space)
        self.run_query(dict(self.arguments,command='Get-Service -Name DNS')).assert_called_once()
        self.manual.assert_not_called()

    def test_argument_modes(self):
        from rkt_client.permission_engine import matching_rule
        request=dict(tool='remote_exec',category='remote',profile='full',resource='lab.example.invalid',registered=True,arguments=self.arguments)
        for mode,args,expected in [('partial',{'target':'test'},True),('pattern',{'command':'Get-Service *'},True),('exact',{'target':'test'},False),('pattern',{'command':'Restart-*'},False)]:
            rule=dict(id='test',effect='delegate',argument_match={'mode':mode},arguments=args)
            self.assertEqual(bool(matching_rule(validate_rules([rule]),request)),expected)
        rule=dict(id='group',effect='delegate',resource_groups={'windows':['lab.example.invalid']})
        self.assertIsNone(matching_rule([rule],dict(request,registered=False)))

    def test_contextual_diagnostics(self):
        from rkt_client.permission_engine import safe_candidate
        for command in ('stat /etc/passwd','sha256sum /etc/passwd','getent passwd','cat /etc/passwd','journalctl --since "2026-12-16 15:00:00" --until "2026-12-16 15:30:00"','ausearch -f /etc/passwd -i','systemctl status zabbix-agent --no-pager','ip route show','ss -tulpn','grep -n user /etc/passwd'):
            self.assertTrue(safe_candidate(dict(tool='remote_exec',registered=True,auth='ssh_key',arguments={'command':command})),command)
        for command in ('cat /etc/shadow','systemctl restart zabbix-agent','journalctl --vacuum-time=1d','journalctl --vac=1d','ip route flush','ss -K','find /tmp -delete','rm /etc/passwd','curl https://example.com','sudo usermod test','cat /etc/passwd > /tmp/out'):
            self.assertFalse(safe_candidate(dict(tool='remote_exec',registered=True,auth='ssh_key',arguments={'command':command})),command)

    def test_smb_organization_supervisor(self):
        self.space['permission_rules']=[];self.store.save_space(self.space)
        args={'command':r"Move-Item -LiteralPath '\\example.invalid\e$\audit\Track.flac' -Destination '\\example.invalid\e$\audit\Кассета 1\Track.flac'"}
        agent=self.agent(FakeModel([call('run_powershell',args),answer('Moved.'),answer('Recorded.')]))
        agent.supervise=self.reviewer
        with patch('rkt_client.local.run_process',return_value='exit=0\nRKT_ORGANIZATION_OK') as process:
            agent.turn('Organize existing user music files on example.invalid audit without overwrite.')
        process.assert_called_once();self.manual.assert_not_called()
        req=self.asked[0]['requested_operation']
        self.assertEqual(req['resource'],'example.invalid')
        self.assertEqual(req['risk_context']['organization_operation']['action'],'move')

    def test_guarded_file_lifecycle(self):
        from rkt_client.permission_engine import prepare_contextual_file, record_contextual_file
        agent=self.agent(FakeModel([]));task={}
        def plan(command):return prepare_contextual_file(agent,'remote_exec',dict(self.arguments,command=command),task)
        create=r'New-Item -Path "C:\147\Hello World.txt" -ItemType File'
        rename=r'Rename-Item -LiteralPath "C:\147\Hello World.txt" -NewName HelloWorld.txt'
        delete=r'Remove-Item -LiteralPath C:\147\HelloWorld.txt'
        self.assertTrue(plan(rename)[1]['organization']);self.assertIsNone(plan(delete)[1])
        dispatch,p=plan(create);self.assertIn('CreateNew',dispatch['command']);self.assertIsNotNone(p)
        record_contextual_file(task,p,'exit=1\nerror');self.assertTrue(plan(rename)[1]['organization'])
        record_contextual_file(task,p,'exit=0\nRKT_FILE_OK_'+p['token'])
        dispatch,p=plan(rename);self.assertIn('[IO.File]::Move',dispatch['command']);self.assertIn('Ownership not verified',dispatch['command'])
        record_contextual_file(task,p,'exit=0\nRKT_FILE_OK_'+p['token'])
        self.assertTrue(plan(rename)[1]['organization']);dispatch,p=plan(delete);self.assertIn('[IO.File]::Delete',dispatch['command'])
        record_contextual_file(task,p,'exit=0\nRKT_FILE_OK_'+p['token']);self.assertIsNone(plan(delete)[1])

    def test_file_lifecycle_through_agent(self):
        import re
        self.space['permission_rules']=[];self.store.save_space(self.space)
        commands=[r'New-Item -Path "C:\147\Hello World.txt" -ItemType File',r'Test-Path -LiteralPath "C:\147\Hello World.txt"',r'Rename-Item -LiteralPath "C:\147\Hello World.txt" -NewName HelloWorld.txt',r'Test-Path -LiteralPath C:\147\HelloWorld.txt',r'Remove-Item -LiteralPath C:\147\HelloWorld.txt']
        agent=self.agent(FakeModel([*[call('remote_exec',dict(self.arguments,command=c)) for c in commands],answer('Done.'),answer('Done.')]))
        agent.supervise=self.reviewer
        def execute(*a,**kw):
            import json
            command=json.loads(kw['input'])['command']
            marker=re.search(r'RKT_FILE_OK_[0-9a-f]{48}',command)
            return 'exit=0\n'+(marker.group() if marker else 'True')
        with patch('rkt_client.turn_core.run_process',side_effect=execute) as process:
            agent.turn('Create, verify, rename and delete the temporary empty file on lab.example.invalid.')
        self.assertEqual(process.call_count,5);self.manual.assert_not_called()
        self.assertEqual(sum(bool(x['requested_operation']['risk_context']['owned_file_operation']) for x in self.asked),3)
