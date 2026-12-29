from rkt_client.turn_core import _track_read, _project_reads,context_messages
from rkt_client.workspace_data import context_readout
from types import SimpleNamespace
import unittest,os,tempfile


class ContextWorkflow(unittest.TestCase):
    def test_overlap_and_changed_text(self):
        state={};messages=[]
        for start,value in [(1,'x'*12000),(200,'x'*12000),(220,'x'*12000),(220,'changed'*800)]:
            _track_read(state,messages,dict(path='test.md',offset=start),value)
            messages.append(dict(role='tool',tool_name='read_file',content=value))
            if len(messages)==3:self.assertEqual(state['redundant_reads'],2)
        projected=messages[:]
        _project_reads(projected,state,0)
        self.assertEqual(len(messages[2]['content']),12000)
        self.assertLess(len(projected[2]['content']),300)
        self.assertEqual(projected[3],messages[3])
        self.assertEqual(state['redundant_reads'],0)

    def test_long_context_keeps_command(self):
        messages=[dict(role='user',content='check server')]
        state={}
        data=dict(messages=messages,task_state=state,goal='check server')
        session=SimpleNamespace(data=data)
        cuts=[]
        for i in range(50):
            name='read_file' if i else 'run_powershell'
            messages.extend([dict(role='assistant',content='',tool_calls=[dict(id=str(i),function=dict(name=name,arguments={}))]),
                          dict(role='tool',tool_name=name,tool_call_id=str(i),content='exit=0\nUNIQUE_OBSERVATION' if not i else 'abc '*1000)])
            result=context_messages(session,32768,'system')
            self.assertIn('UNIQUE_OBSERVATION',str(result))
            self.assertLessEqual(data['context_status']['estimated_prompt_tokens'],32768*.90)
            cuts.append(data['context_status']['omitted_messages'])
        self.assertGreater(cuts[-1],0)
        self.assertLess(len(set(cuts)),12)
        self.assertEqual(len(messages),101)

    def test_readout(self):
        view=context_readout(dict(context=65536,context_status=dict(limit=32768,actual_prompt_tokens=16384)),{})
        self.assertEqual(view['percent'],50)

    @unittest.skipUnless(os.name=='nt','Windows PowerShell')
    def test_native_error(self):
        from rkt_client.local import LocalTools
        with tempfile.TemporaryDirectory() as td:
            tools=LocalTools(td,'full',lambda *args:True)
            for cmd,code in [('cmd.exe /c exit 7',7),('Write-Output ok',0)]:
                out=tools.run('run_powershell',{'command':cmd})
                self.assertEqual(out.strip(),'exit=7' if code else 'ok')

    def test_file_cache_is_validated(self):
        from rkt_client.local import LocalTools
        from pathlib import Path
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            tools=LocalTools(td,'full',lambda *args:True)
            path=Path(td)/'sample.md'
            path.write_text('a'*13000)
            with patch.object(Path,'read_text',autospec=True,side_effect=Path.read_text) as reader:
                for offset in (1,200,220):
                    self.assertEqual(len(tools.run('read_file',dict(path='sample.md',offset=offset))),12000)
                self.assertEqual(reader.call_count,1)
                path.write_text('changed')
                self.assertEqual(tools.run('read_file',dict(path='sample.md')),'changed')
                self.assertEqual(reader.call_count,2)
