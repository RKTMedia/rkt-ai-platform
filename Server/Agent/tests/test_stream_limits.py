import json
import time
import unittest
from unittest.mock import patch
from rkt_agent.backend import Backend
from test_backend_telemetry import Stream


class StreamLimits(unittest.TestCase):
    def setUp(self):
        self.backend=Backend(dict(kind='openai',model='fixture',url='https://example.invalid',
                                  temperature=.1,timeout=10))

    def run_frames(self,frames):
        with patch('rkt_agent.backend.request',return_value=Stream(frames)):
            return self.backend.chat([],[],4096)

    def test_recover_limit_without_replaying_partial_call(self):
        def stream(reason,delta):
            row=dict(choices=[dict(finish_reason=reason,delta=delta)])
            return Stream([b'data: '+json.dumps(row).encode()+b'\n'])
        messages=[dict(role='user',content='check')]
        tools=[dict(type='function',function=dict(name='check',parameters={}))]
        partial=dict(tool_calls=[dict(function=dict(name='check',arguments='{"x":'))])
        with patch('rkt_agent.backend.request',side_effect=[stream('length',partial),stream('stop',dict(content='OK'))]) as req:
            reply,usage=self.backend.chat(messages,tools,4096)
            self.assertEqual((req.call_count,reply['content'],reply['tool_calls'],usage['generation_retries']),(2,'OK',[],1))
            self.assertEqual(len(messages),1)
        for reason,delta,n in [('content_filter',{},1),('length',{},2),('length',dict(content='partial'),1)]:
            frames=[stream(None,delta),stream(reason,{})] if delta else [stream(reason,{}) for _ in range(n)]
            if delta:
                frames=[Stream([b'data: {"choices":[{"delta":{"content":"partial"}}]}\n',
                                b'data: {"choices":[{"finish_reason":"length"}]}\n'])]
            with patch('rkt_agent.backend.request',side_effect=frames) as req:
                with self.assertRaisesRegex(RuntimeError,reason):self.backend.chat(messages,tools,4096)
                self.assertEqual(req.call_count,n)

    def test_incomplete_tools(self):
        for args,finish,error in [('{}',None,ConnectionError),('{"a":','tool_calls',ValueError),
                                  ('{}','length',RuntimeError),('{}','error',RuntimeError)]:
            with self.subTest(finish=finish):
                choice={'delta':{'tool_calls':[{'function':{'name':'finish','arguments':args}}]},
                        'finish_reason':finish}
                row=b'data: '+json.dumps({'choices':[choice]}).encode()+b'\n'
                with self.assertRaises(error):self.run_frames([row,b'data: [DONE]\n'])

    def test_continuous_chunks_do_not_extend_deadline(self):
        self.backend.c['timeout']=.12
        def rows():
            for _ in range(20):
                time.sleep(.025)
                yield b'data: {"choices":[{"delta":{"content":"a"}}]}\n'
            yield b'data: [DONE]\n'
        with self.assertRaises(TimeoutError):self.run_frames(rows())

    def test_expired_before_request(self):
        self.backend.deadline=time.monotonic()-1
        with patch('rkt_agent.backend.request') as request:
            with self.assertRaises(TimeoutError):self.backend.chat([],[],4096)
            request.assert_not_called()
