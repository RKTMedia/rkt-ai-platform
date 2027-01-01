import tempfile,unittest
from pathlib import Path
from rkt_client.store import Store
from rkt_client.portable import LocalAgent

class Steering(unittest.TestCase):
    def test_persistent_local_inbox_and_workspace_limits(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);project=root/'project';project.mkdir();db=root/'data'/'db.sqlite'
            s=Store(db);sp=s.create_space('RKT',project,'RKT',['rkt']);sp['limits']={'steps':500,'seconds':14400};s.save_space(sp);chat=s.create_chat(sp['id'],'x','professional','workspace',32768)
            ident=s.queue_direction(chat['id'],'Use a different path');s.close();s=Store(db)
            self.assertEqual(s.directions(chat['id']),[{'id':ident,'text':'Use a different path'}]);self.assertEqual(len(s.events(chat['id'])),1)
            a=LocalAgent(s,chat['id'],{'id':'rkt','label':'RKT','domain':'RKT','context':65536},'',lambda *_:False,lambda *_a,**_k:None,backend=object());self.assertEqual(a.c['limits']['steps'],500);self.assertEqual(a.c['limits']['seconds'],14400);self.assertEqual(a.take_directions()[0]['id'],ident);s.close()
if __name__=='__main__':unittest.main()
