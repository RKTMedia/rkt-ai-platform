import unittest
from rkt_client.permission_engine import resolve_rules,matching_rule,validate_bundle
class CatalogTests(unittest.TestCase):
    def test_assignment_and_live_group(self):
        catalog={'groups':{'servers':['a']},'profiles':{'sysadmin':'confirm'}}
        rules=[{'id':'admin','effect':'delegate','profiles':['sysadmin'],'group_ids':['servers']}]
        req={'profile':'confirm','resource':'a','registered':True,'arguments':{'command':'Get-Date'}}
        self.assertIsNone(matching_rule(resolve_rules(rules,catalog,[]),req))
        self.assertEqual(matching_rule(resolve_rules(rules,catalog,['sysadmin']),req)['id'],'admin')
        self.assertIsNone(matching_rule(resolve_rules(rules,catalog,['sysadmin']),dict(req,registered=False)))
        catalog['groups']['servers']=['b']
        self.assertIsNone(matching_rule(resolve_rules(rules,catalog,['sysadmin']),req))
        self.assertIsNotNone(matching_rule(resolve_rules(rules,catalog,['sysadmin']),dict(req,resource='b')))
    def test_unknown_reference(self):
        with self.assertRaises(ValueError):resolve_rules([{'id':'x','effect':'allow','group_ids':['missing']}],{'groups':{},'profiles':{}},[])
