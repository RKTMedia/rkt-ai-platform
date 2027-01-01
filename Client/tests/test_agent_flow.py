import unittest
from rkt_client.turn_core import stalled_observations,source_report_ready,clock_reference,english_prose
from test_workspace import FakeModel,call,answer
import test_workspace


class Workflow(unittest.TestCase):
    def test_loops(self):
        def loop(data,outcome='ok'):
            return stalled_observations(dict(progress_window=[
                dict(tool='run_powershell',request=k,result=v,outcome=outcome)
                for k,v in data]),'Проверь узел')
        self.assertTrue(loop(['aa','bb','aa','bb']))
        self.assertTrue(loop(['aa','aa','aa']))
        self.assertTrue(loop(['ab','cb'],'error'))
        self.assertFalse(loop(['ab','cb']))
        self.assertFalse(loop(['aa','ab','ac']))
        self.assertFalse(loop(['ab','cb'],'unknown'))

    def test_scope_and_time(self):
        state=dict(read_ranges={'a.txt':dict(start=0,end=600)})
        self.assertTrue(source_report_ready(state,'Прочитай a.txt и ответь'))
        self.assertFalse(source_report_ready(state,'Прочитай a.txt и b.txt и ответь'))
        self.assertFalse(source_report_ready(state,'Прочитай a.txt и исправь, ответь'))
        self.assertIn('70 ч 24 мин',clock_reference('Сейчас 29 декабря 2026 года 01:36 UTC. Сколько до Нового года?'))
        self.assertTrue(english_prose("It is now 16:00 UTC","Который час UTC?"))
        self.assertFalse(english_prose("It is now 16:00 UTC","Answer in English"))

    def setUp(self):
        self.case=test_workspace.Workspaces()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)

    def test_full_report_no_extra_call(self):
        w=self.case
        w.chat['supervisor_enabled']=False
        w.s.save_chat(w.chat)
        (w.root/'a.txt').write_text('count=23')
        model=FakeModel([call('read_file',dict(path='a.txt')),answer('<tool_call>oops</tool_call>'),answer('Итого 23')])
        w.agent(model).turn('Прочитай a.txt и ответь')
        self.assertEqual(len(model.requests),3)
        self.assertEqual(model.requests[-1][1],[])
        self.assertIn('count=23',str(model.requests[-1]))
        self.assertEqual(w.s.chat(w.chat['id'])['messages'][-1]['content'],'Итого 23')

    def test_language_retry_cannot_dispatch(self):
        w=self.case
        model=FakeModel([answer('It is now 16:00 UTC'),call('run_powershell',dict(command='unused'))])
        w.agent(model).turn('Который час UTC?')
        self.assertEqual(model.requests[-1][1],[])
        self.assertEqual(w.s.chat(w.chat['id'])['messages'][-1]['content'],'It is now 16:00 UTC')

    def test_translation_keeps_numbers(self):
        w=self.case
        model=FakeModel([answer('It is now 16:00 UTC'),answer('Сейчас 16:00 UTC')])
        w.agent(model).turn('Который час UTC?')
        self.assertEqual(model.requests[-1][1],[])
        self.assertEqual(w.s.chat(w.chat['id'])['messages'][-1]['content'],'Сейчас 16:00 UTC')
