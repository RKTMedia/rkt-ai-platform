import random
import unittest
from rkt_qt.reconcile import plan

class TestReconcile(unittest.TestCase):
    def apply(self,old,new):
        rows=list(old)
        for op,i,x in plan(old,new,lambda v:v[0]):
            if op=='remove':rows.pop(i)
            elif op=='insert':rows.insert(i,x)
            elif op=='move':rows.insert(x,rows.pop(i))
            else:rows[i]=x
        self.assertEqual(rows,new)
    def test_equal(self):
        old=[('a','1'),('b','2')];self.assertEqual(list(plan(old,old,lambda x:x[0])),[])
    def test_single_change(self):
        self.assertEqual(list(plan([('a',1),('b',2)],[('a',1),('b',3)],lambda r:r[0])),[('change',1,('b',3))])
    def test_add_and_move(self):self.apply([('a',1),('b',2),('c',3)],[('c',4),('z',0),('a',1)])
    def test_random_sequences(self):
        r=random.Random(310)
        for _ in range(250):
            a=[(x,r.randrange(10)) for x in r.sample(range(100),r.randrange(50))]
            b=[(x,r.randrange(10)) for x in r.sample(range(100),r.randrange(50))]
            self.apply(a,b)
    def test_large_unchanged(self):
        a=[(i,str(i)) for i in range(5000)];b=a.copy();b[2000]=(2000,'done')
        self.assertEqual(list(plan(a,b,lambda x:x[0])),[('change',2000,b[2000])])
    def test_duplicate(self):
        with self.assertRaises(ValueError):list(plan([],[(1,0),(1,1)],lambda x:x[0]))
