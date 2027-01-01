import unittest
from types import SimpleNamespace
from rkt_client.portable import slot_budget

class RouterTests(unittest.TestCase):
    def test_slot(self):
        opts={'ctx-size':'65536','parallel':'2'}
        backend=SimpleNamespace(api=SimpleNamespace(call=lambda *a,**kw:dict(models=[dict(id='small',runtime_options=opts)])))
        profile=dict(kind='managed',selected_model='small')
        self.assertEqual(slot_budget(backend,profile,65536),32768)
        self.assertEqual(slot_budget(backend,profile,16384),16384)
        opts['parallel']='0'
        self.assertEqual(slot_budget(backend,profile,65536),65536)
