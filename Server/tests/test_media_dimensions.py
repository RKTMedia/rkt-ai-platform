import sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Agent'))
from rkt_agent.media_dimensions import delivery, sampling


class DeliveryTests(unittest.TestCase):
    def test_defaults_and_explicit_sizes(self):
        self.assertEqual(delivery({}),(1920,1080))
        self.assertEqual(delivery({},True),(1280,720))
        self.assertEqual(delivery({'resolution':4320},True),(7680,4320))
        self.assertEqual(delivery({'width':320,'height':320}),(320,320))
        self.assertEqual(delivery({'width':2048}),(2048,1152))
        w,h=sampling(7680,4320,True)
        self.assertEqual((w%16,h%16),(0,0));self.assertLessEqual(w*h,960*544*1.04)

    def test_invalid_values(self):
        for value in (0,-1,True,'2160'):
            with self.assertRaises(ValueError):delivery({'resolution':value})


if __name__=='__main__':unittest.main()
