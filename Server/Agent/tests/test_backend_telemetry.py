import json
from unittest.mock import patch

from rkt_agent.backend import Backend


class Stream:
    def __init__(self, rows):
        self.rows=rows
    def __enter__(self):return self
    def __exit__(self,*_):return False
    def __iter__(self):return iter(self.rows)


def test_openai_stream_reports_provider_reasoning_and_prompt_cache_counts():
    rows=[
        b'data: '+json.dumps({'choices':[{'delta':{'content':'answer'},'finish_reason':None}]}).encode()+b'\n',
        b'data: '+json.dumps({'usage':{'prompt_tokens':30,'completion_tokens':9,
          'prompt_tokens_details':{'cached_tokens':12},
          'completion_tokens_details':{'reasoning_tokens':4}},
          'choices':[{'delta':{},'finish_reason':'stop'}]}).encode()+b'\n',
        b'data: [DONE]\n',
    ]
    config={'kind':'openai','model':'fixture-model','url':'http://127.0.0.1:1234/v1',
            'temperature':0.2,'timeout':10,'stream_usage':True}
    with patch('rkt_agent.backend.request',return_value=Stream(rows)):
        message,usage=Backend(config).chat([{'role':'user','content':'test'}],[],4096)
    assert message['content']=='answer'
    assert usage['prompt_tokens']==30
    assert usage['completion_tokens']==9
    assert usage['reasoning_tokens']==4
    assert usage['cached_prompt_tokens']==12
