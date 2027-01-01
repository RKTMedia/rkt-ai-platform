import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from rkt_client.local import LocalTools
from rkt_client.diagnostic_policy import diagnostic_invocation


class ProjectOperations(unittest.TestCase):
    def setUp(self):
        project = tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.root = Path(project.name)
        self.approve = Mock(return_value=False)
        example.invalid = LocalTools(self.root,'workspace',self.approve)

    def test_literal_reads_skip_shell_and_confirmation(self):
        (self.root/'notes.txt').write_text('Done',encoding='utf-8')
        (self.root/'.env').write_text('not visible',encoding='utf-8')
        reader = LocalTools(self.root,'confirm',self.approve)
        with patch('rkt_client.local.run_process') as shell:
            output=reader.run('run_powershell',{'command':'Get-ChildItem -Force | Select-Object Name,Length'})
            self.assertIn('notes.txt',output)
            self.assertNotIn('.env',output)
            self.assertEqual(reader.run('run_powershell',{'command':"Get-Content -LiteralPath 'notes.txt' -Raw"}),'Done')
            self.assertEqual(reader.run('run_powershell',{'command':'Test-Path notes.txt -PathType Leaf'}),'True')
            shell.assert_not_called()
        self.approve.assert_not_called()

    def test_unrecognized_shell_and_protected_paths_are_not_autoallowed(self):
        with patch('rkt_client.local.run_process') as shell:
            with self.assertRaises(PermissionError):
                self.local.run('run_powershell',{'command':'Get-Date; Remove-Item notes.txt'})
            self.approve.assert_called_once()
            self.approve.reset_mock()
            with self.assertRaises(PermissionError):
                self.local.run('run_powershell',{'command':"Get-Content '..\\notes.txt'"})
            self.approve.assert_not_called()
            shell.assert_not_called()

    def test_workspace_zip_and_literal_shell_alias(self):
        with zipfile.ZipFile(self.root/'package.zip','w') as archive:
            archive.writestr('folder/readme.txt','test')
            archive.writestr('folder/.env','not extracted')
        (self.root/'unpacked').mkdir()
        message=self.local.run('extract_zip',{'archive':'package.zip','destination':'unpacked'})
        self.assertIn('protected entries skipped: 1',message)
        self.assertEqual((self.root/'unpacked/folder/readme.txt').read_text(encoding='utf-8'),'test')
        self.assertFalse((self.root/'unpacked/folder/.env').exists())
        self.local.run('run_powershell',{'command':"Expand-Archive -LiteralPath 'package.zip' -DestinationPath 'another'"})
        with self.assertRaises(FileExistsError):
            self.local.run('extract_zip',{'archive':'package.zip','destination':'unpacked'})
        self.approve.assert_not_called()

    def test_archive_rejects_traversal_before_any_write(self):
        with zipfile.ZipFile(self.root/'bad.zip','w') as archive:
            archive.writestr('a.txt','safe')
            archive.writestr('../outside.txt','unsafe')
        with self.assertRaises(ValueError):
            self.local.run('extract_zip',{'archive':'bad.zip','destination':'unpacked'})
        self.assertFalse((self.root/'unpacked').exists())

    def test_project_copy_move_and_delete_without_approval(self):
        (self.root/'src').mkdir()
        (self.root/'src/readme.txt').write_text('kept',encoding='utf-8')
        self.local.run('copy_path',{'path':'src','destination':'copy'})
        self.local.run('run_powershell',{'command':"Move-Item -LiteralPath 'copy' -Destination 'renamed'"})
        self.assertEqual((self.root/'renamed/readme.txt').read_text(encoding='utf-8'),'kept')
        self.local.run('run_powershell',{'command':"Remove-Item -LiteralPath 'renamed' -Recurse"})
        self.assertFalse((self.root/'renamed').exists())
        self.assertTrue((self.root/'src/readme.txt').exists())
        self.approve.assert_not_called()

    def test_mutations_reject_project_root_outside_and_protected_children(self):
        (self.root/'src').mkdir()
        (self.root/'src/.env').write_text('protected',encoding='utf-8')
        for operation,arguments in (
            ('delete_path',{'path':'.','recursive':True}),
            ('delete_path',{'path':'src','recursive':True}),
            ('move_path',{'path':'src','destination':'../elsewhere'}),
        ):
            with self.assertRaises(PermissionError):
                self.local.run(operation,arguments)
        self.assertTrue((self.root/'src/.env').exists())
        self.approve.assert_not_called()

    def test_global_diagnostics_are_structured_and_do_not_override_project_isolation(self):
        import os
        if os.name!='nt':
            self.skipTest('Windows diagnostics')
        for safe in ('Get-Process','Get-CimInstance Win32_OperatingSystem','ipconfig /all',
                     'Get-Service -Name Spooler','Test-NetConnection 127.0.0.1 -Port 443'):
            self.assertIsNotNone(diagnostic_invocation(safe),safe)
        for unsafe in ('net user administrator NewPassword','ipconfig /flushdns','Get-CimInstance Win32_Process',
                       'Get-Service -ComputerName anywhere','Get-NetTCPConnection; whoami',
                       'Get-ADUser -Filter anything','docker inspect service','git config --list',
                       'Where-Object { Invoke-Expression $_ }','ping another-host'):
            self.assertIsNone(diagnostic_invocation(unsafe),unsafe)
        restricted=LocalTools(self.root,'workspace',self.approve,project_only=True)
        with patch('rkt_client.local.run_process') as process:
            with self.assertRaises(PermissionError):
                restricted.run('run_powershell',{'command':'Get-Process'})
            process.assert_not_called()
        self.approve.assert_not_called()
