import tempfile
import unittest
from pathlib import Path
from rkt_client.store import Store


class CursorTests(unittest.TestCase):
    def test_replay_overlap_replacement_and_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            store=Store(root/'db'/'workspace.sqlite3')
            try:
                (root/'project').mkdir()
                space=store.create_space('RKT',root/'project','RKT',['a'])
                cid=store.create_chat(space['id'],'chat','professional','workspace',32768,compute='a',execution='server')['id']
                frame=dict(cursor=3,from_cursor=0,journal='one',events=[{'kind':'text','text':'a'}],turns=[])
                store.sync_remote(cid,frame)
                store.sync_remote(cid,frame)
                for start,journal in ((1,'one'),(4,'one'),(3,'two')):
                    with self.assertRaises(RuntimeError):
                        store.sync_remote(cid,dict(frame,from_cursor=start,cursor=6,journal=journal))
                self.assertEqual(store.chat(cid)['remote_cursor'],3)
                self.assertEqual(len(store.events(cid)),1)
            finally:
                store.close()

