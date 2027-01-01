import unittest
from rkt_client.permission_engine import organization_operation, organization_script, diagnostic_candidate
class OrganizationTests(unittest.TestCase):
    def test_smb(self):
        op=organization_operation(r"Move-Item -LiteralPath '\\example.invalid\e$\audit\Track.flac' -Destination '\\example.invalid\e$\audit\Кассета 1\Track.flac'")
        self.assertIsNotNone(op)
        self.assertIn('[IO.File]::Move',organization_script(op))
        self.assertTrue(diagnostic_candidate(r"Get-ChildItem -LiteralPath '\\example.invalid\e$\Music' -Recurse -File"))
    def test_reject(self):
        for cmd in [r'Move-Item -Path C:\Windows\a -Destination C:\temp\a',r'Move-Item -Path C:\audit\a -Destination D:\audit\a',r'Move-Item -Path C:\audit\* -Destination C:\other',r'Move-Item -Path C:\audit\a -Destination C:\other\a -Force']:
            self.assertIsNone(organization_operation(cmd),cmd)
    def test_mkdir(self):
        self.assertEqual(organization_operation(r'New-Item -Path "E:\audit\Кассета 1" -ItemType Directory')[0],'mkdir')
