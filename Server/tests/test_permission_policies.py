import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from integration.permission_engine import load_scopes
from rkt_agent.engine import Engine
from rkt_control.settings_ui import save_permission_policies


class PermissionPolicyStorage(unittest.TestCase):
    def test_operator_settings_are_scoped_to_exact_device_and_project(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            project = root/'lab'
            rule = {'id':'status', 'effect':'delegate', 'profiles':['workspace'],
                    'tool':'remote_exec', 'category':'remote', 'resource':'lab.example.invalid',
                    'arguments':{'target':'lab','command':'Get-Date'}}
            original = [{'owner':'device-a','project':str(project),'rules':[rule]}]
            config = {'agent_root':str(root)}
            with patch('rkt_control.settings_ui.config',return_value=config), patch('rkt_agent.engine.ROOT',root):
                save_permission_policies(root,original,[])
                self.assertEqual(load_scopes(root/'config'/'permission-policies.json'),original)
                engine = Engine.__new__(Engine)
                engine.tools = SimpleNamespace(trusted_owner='device-b',project=project)
                self.assertEqual(engine.permission_rules(),[])
                engine.tools.trusted_owner = 'device-a'
                self.assertEqual(engine.permission_rules(),[rule])
                engine.tools.project = root/'other'
                self.assertEqual(engine.permission_rules(),[])
                with self.assertRaises(ValueError):
                    save_permission_policies(root,[],[])
                save_permission_policies(root,[],original)
                engine.tools.project = project
                self.assertEqual(engine.permission_rules(),[])
