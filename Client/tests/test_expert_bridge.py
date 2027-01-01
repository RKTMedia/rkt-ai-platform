import unittest,tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from rkt_client.expert_bridge import apply_job,snapshot
from rkt_client.runs import Runs
from rkt_client.store import Store

class Bridge(unittest.TestCase):
    def test_controller(self):
        with tempfile.TemporaryDirectory() as td,tempfile.TemporaryDirectory() as work,tempfile.TemporaryDirectory() as second:
            store=Store(Path(td)/'test.sqlite')
            try:
                sp=store.create_space('RKT',work,'RKT')
                w=SimpleNamespace(store=store,profiles={'test':dict(id='test',kind='managed',context=65536)},
                    runs=Runs(),launch=Mock(),refresh=Mock(),_stopping=set(),ux=Mock(),_session_queue=set())
                req=dict(chat='new',space=sp['id'],compute='test',mode='professional',access='full',supervisor='off',prompt='test')
                with self.assertRaises(ValueError):apply_job(w,dict(req,model='unknown'))
                w.expert_models={'test':['model-a']}
                cid=apply_job(w,dict(req,model='model-a'))
                self.assertEqual(store.chat(cid)['model'],'model-a')
                w.launch.assert_called_once_with(cid,'test',[],resume=False)
                row=snapshot(store,w.profiles,w.runs)['chats'][0]
                self.assertEqual((row['id'],row['mode'],row['access'],row['supervisor']),(cid,'professional','full',False))
                alt=store.create_space('external environment',second,'external environment')
                self.assertIn(alt['id'],snapshot(store,{},w.runs)['directory'])
                other=apply_job(w,dict(req,space=alt['id']))
                chat=store.chat(other)
                chat['personal']=True
                store.save_chat(chat)
                rows=snapshot(store,{},w.runs)['chats']
                self.assertEqual({r['id'] for r in rows},{cid,other})
                self.assertFalse(any(r['writable'] for r in rows))
                self.assertEqual(other,apply_job(w,dict(req,chat=other)))
                w.expert_media={'test':{'pic':'image'}}
                with self.assertRaises(ValueError):apply_job(w,dict(req,media='pic'))
                cid2=apply_job(w,dict(req,media='pic',purpose='personal_research',context='65536'))
                self.assertEqual(store.chat(cid2)['media_model']['id'],'pic')
                self.assertTrue(store.chat(cid2)['personal'])
                with self.assertRaises(ValueError):apply_job(w,dict(req,chat=cid2,context='999999'))
                apply_job(w,dict(req,chat=cid2,media='none',review='on'))
                self.assertNotIn('media_model',store.chat(cid2))
                self.assertTrue(store.chat(cid2)['supervisor_enabled'])
                req['chat']=cid
                stop=w.runs.begin(cid)
                apply_job(w,dict(req,action='queue'))
                self.assertIn(cid,w._session_queue)
                apply_job(w,dict(req,action='stop'))
                self.assertTrue(stop.is_set())
            finally:store.close()

class Live(unittest.TestCase):
    def test_progress(self):
        from rkt_client.expert_bridge import progress
        events=[dict(kind='activity',text=t) for t in ('Step 2 | budget','running ComfyUI job private-id')]
        self.assertEqual(progress(events),(2,['Генерация в ComfyUI']))
        self.assertEqual(progress(events+[dict(kind='user')]),(0,[]))

    def test_optional_lock(self):
        from rkt_client.settings import lock_counter
        secret='REDACTED'
        self.assertEqual(lock_counter(secret,'287082',now=59),1)
        self.assertIsNone(lock_counter(secret,'287082',1,59))
        self.assertIsNone(lock_counter(secret,'bad',now=59))
