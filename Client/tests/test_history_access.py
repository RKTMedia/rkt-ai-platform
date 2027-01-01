import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from rkt_client.compute import Managed
from rkt_client.controller import Controller
from rkt_client.portable import image_generation_intent
from rkt_client.turn_core import (core_schemas, history_access_allowed, memory_access_allowed,
                                  research_schemas)


class HistoryAccessTests(unittest.TestCase):
    def test_new_standalone_task_does_not_expose_transcript_tools(self):
        data={'messages':[{'role':'user','content':'Сгенерируй 20 отдельных PNG-страниц, референсы прикрепил'}]}
        self.assertFalse(history_access_allowed(data,{'steps':0}))
        self.assertFalse(memory_access_allowed(data,{'steps':0}))
        schemas=core_schemas([{'type':'function','function':{'name':'finish','parameters':{}}}])
        self.assertNotIn('search_history',{x['function']['name'] for x in schemas})
        self.assertNotIn('read_history',{x['function']['name'] for x in schemas})
        self.assertNotIn('search_memory',{x['function']['name'] for x in schemas})

    def test_history_tools_are_available_for_an_explicit_history_request(self):
        data={'messages':[{'role':'user','content':'Поищи в истории чата, какую модель изображений мы выбрали'}]}
        self.assertTrue(history_access_allowed(data,{'steps':0}))
        tools=SimpleNamespace(schemas=lambda:[{'type':'function','function':{'name':'read_file','parameters':{}}}])
        agent=SimpleNamespace(tools=tools,s=SimpleNamespace(data={**data,'task_state':{'steps':0}}))
        self.assertIn('search_history',research_schemas(agent))

    def test_compacted_continuation_can_recover_its_omitted_context(self):
        data={'messages':[{'role':'user','content':'Продолжай незавершённую задачу'}],
              'context_compaction':{'omitted_messages':4}}
        self.assertFalse(history_access_allowed(data,{'steps':0}))
        self.assertTrue(history_access_allowed(data,{'steps':2}))
        self.assertTrue(memory_access_allowed(data,{'steps':2}))

    def test_workspace_memory_is_available_only_when_the_user_asks_for_prior_work(self):
        data={'messages':[{'role':'user','content':'Найди в памяти отчёт по прошлой задаче о деплое'}]}
        self.assertTrue(memory_access_allowed(data,{'steps':0}))
        tools=SimpleNamespace(schemas=lambda:[{'type':'function','function':{'name':'read_file','parameters':{}}}])
        agent=SimpleNamespace(tools=tools,s=SimpleNamespace(data={**data,'task_state':{'steps':0}}))
        self.assertIn('search_memory',research_schemas(agent))

    def test_image_creation_intent_is_recognized_before_model_inference(self):
        prompt='Сгенерируй 20 отдельных PNG-страниц, не коллаж. В тематике мультфильма.'
        self.assertTrue(image_generation_intent(prompt))
        self.assertFalse(image_generation_intent('Почему клиент подключает search_history?'))
        self.assertFalse(image_generation_intent('Найди изображения в проекте и перечисли их'))

    def test_single_image_pipeline_is_selected_on_the_chosen_compute(self):
        backend=object.__new__(Managed)
        backend.api=SimpleNamespace(call=lambda path:{'media_pipelines':[{
            'id':'comfy-image-default','kind':'image','backend':'comfy'}]})
        widget=SimpleNamespace(cid='chat',_sending=set(),backend_for=lambda _profile:backend,
            store=SimpleNamespace(chat=lambda _cid:{'compute':'example.invalid'}),
            input=SimpleNamespace(toPlainText=lambda:'Сгенерируй PNG'),
            async_call=lambda fn,success,error,guard=False:success(fn()),
            set_chat_media_model=Mock(),send=Mock(),status=SimpleNamespace(set=Mock()))
        Controller.prepare_image_model(widget,'chat',{'id':'example.invalid','label':'example.invalid'},
                                       'Сгенерируй PNG')
        widget.set_chat_media_model.assert_called_once_with('example.invalid',{
            'id':'comfy-image-default','kind':'image','backend':'comfy'})
        widget.send.assert_called_once_with(False)

    def test_ambiguous_image_pipelines_are_not_chosen_silently(self):
        backend=object.__new__(Managed)
        backend.api=SimpleNamespace(call=lambda path:{'media_pipelines':[
            {'id':'image-one','kind':'image','backend':'comfy'},
            {'id':'image-two','kind':'image','backend':'comfy'}]})
        widget=SimpleNamespace(cid='chat',_sending=set(),backend_for=lambda _profile:backend,
            store=SimpleNamespace(chat=lambda _cid:{'compute':'example.invalid'}),
            input=SimpleNamespace(toPlainText=lambda:'Сгенерируй PNG'),
            async_call=lambda fn,success,error,guard=False:success(fn()),
            set_chat_media_model=Mock(),send=Mock(),status=SimpleNamespace(set=Mock()))
        Controller.prepare_image_model(widget,'chat',{'id':'example.invalid','label':'example.invalid'},
                                       'Сгенерируй PNG')
        widget.set_chat_media_model.assert_not_called()
        widget.send.assert_not_called()
        self.assertIn('Найдено моделей изображений: 2',widget.status.set.call_args.args[0])


if __name__=='__main__':
    unittest.main()
