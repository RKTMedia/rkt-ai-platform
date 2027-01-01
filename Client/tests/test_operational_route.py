import unittest
from types import SimpleNamespace
from rkt_client.portable import operational_route, observed_host


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.task=dict(catalogue_sources=['ref'],supervisor_sources={'ref':dict(
            tool='infrastructure_lookup',excerpt='server · example.invalid · 192.0.2.1\nAccess route: example.invalid; native\nexecution_helper=ops/example.invalid/host.py')})
        self.chat=dict(goal='Проверь аптайм example.invalid',task_state=self.task)
        self.tools=SimpleNamespace(mode='professional',project_only=False,space={'domain':'RKT'},
                                   catalog=True,s=SimpleNamespace(data=self.chat))

    def test_exact_lookup(self):
        self.assertEqual(operational_route(self.tools),('example.invalid',0))
        self.task['progress_window']=[{'tool':'list_dir'},{'tool':'read_file'}]
        self.assertEqual(operational_route(self.tools),('example.invalid',2))
        self.task['epoch']=1
        self.assertIsNone(operational_route(self.tools))

    def test_http_code_is_not_source_code(self):
        for phrase in ('код ответа', 'HTTP-код', 'код HTTP'):
            self.chat['goal']='Проверь '+phrase+' с example.invalid'
            self.assertEqual(operational_route(self.tools),('example.invalid',0))
        self.chat['goal']='Проверь исходный код на example.invalid'
        self.assertIsNone(operational_route(self.tools))

    def test_scope(self):
        for goal in ['Проверь документацию example.invalid','Проверь example.invalid и example.invalid',
                     'Проверь example.invalid','Как подключиться к example.invalid?']:
            self.chat['goal']=goal
            self.assertIsNone(operational_route(self.tools))

    def test_redirect_and_error(self):
        for key,val in [('directives',['Новая задача']),('last_error',True),('catalogue_sources',[])]:
            self.task[key]=val
            self.assertIsNone(operational_route(self.tools))
            del self.task[key]

    def test_other_workspace(self):
        self.tools.space['domain']='external environment'
        self.assertIsNone(operational_route(self.tools))

    def test_ip_resolves_owner(self):
        self.chat['goal']='Проверь 192.0.2.1.'
        self.assertEqual(operational_route(self.tools),('example.invalid',0))

    def test_no_substring_or_linked_host(self):
        for goal in ['Не подключись к example.invalid','Проверь example.invalid','Проверь example.invalid']:
            self.chat['goal']=goal
            self.task['supervisor_sources']['ref']['excerpt']+='; linked=example.invalid'
            self.assertIsNone(operational_route(self.tools))

    def test_command_evidence(self):
        event=dict(tool='run_powershell',executed=True,outcome='ok',exit_codes=[0])
        self.task.update(epoch=1,evidence=[event])
        args={'command':'python ops/infra.py run RKT example.invalid uptime'}
        msgs=[dict(role='assistant',tool_calls=[dict(id='abc',function=dict(name='run_powershell',arguments=args))]),
              dict(role='tool',tool_call_id='abc')]
        self.assertEqual(observed_host(self.tools,msgs),'example.invalid')
        for change in (dict(exit_codes=[1]),dict(executed=False),dict(outcome='unknown')):
            self.task['evidence']=[dict(event,**change)]
            self.assertIsNone(observed_host(self.tools,msgs))
        self.task['evidence']=[event]
        self.task['directives']=['Проверь другой сервер']
        self.assertIsNone(observed_host(self.tools,msgs))
        self.task['directives']=[]
        args['command']='python ops/infra.py run RKT example.invalid uptime'
        self.assertIsNone(observed_host(self.tools,msgs))
