import unittest
from rkt_client.turn_core import install_plan,ready_nodes,completion_gap,update_plan_node
class GraphTests(unittest.TestCase):
    def test_independent(self):
        task={}
        self.assertTrue(install_plan(task,[{'id':'a','title':'A'},{'id':'b','title':'B','after':['a']},{'id':'c','title':'C'}]))
        self.assertEqual(ready_nodes(task),['a','c'])
        task['plan']['a']['status']='blocked'
        self.assertEqual(ready_nodes(task),['c'])
        self.assertTrue(completion_gap(task))
        task['plan']['a']['status']='done'
        self.assertEqual(ready_nodes(task),['b','c'])
    def test_invalid(self):
        for after in (['a'],['missing']):
            task={}
            self.assertFalse(install_plan(task,[{'id':'a','title':'A','after':after}]))
            self.assertNotIn('plan',task)

    def test_supervisor_priority_and_local_blocker_preserve_dependencies(self):
        task={}
        install_plan(task,[{'id':'a','title':'A'},{'id':'b','title':'B','after':['a']},
                           {'id':'c','title':'C'},{'id':'d','title':'D'}])
        self.assertFalse(update_plan_node(task,{'node':'a','after':['b'],'priority':10}))
        self.assertTrue(update_plan_node(task,{'node':'c','priority':5}))
        self.assertEqual(ready_nodes(task),['c','a','d'])
        self.assertTrue(update_plan_node(task,{'node':'a'},'Waiting for operator input'))
        self.assertEqual(ready_nodes(task),['c','d'])
        self.assertIn('incomplete',completion_gap(task))
