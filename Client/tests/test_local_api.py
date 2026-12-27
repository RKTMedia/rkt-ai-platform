import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6 import QtCore as C, QtWidgets as W

from rkt_client.local_api import LocalApiServer, dispatch
from rkt_client.store import Store


class LocalApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Keep one real QApplication for the full suite. A QCoreApplication
        # created here prevents later QWidget/QtWorkspace tests from upgrading it.
        cls.app = W.QApplication.instance() or W.QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_dir = self.root / 'db'
        self.db_dir.mkdir()
        self.project = self.root / 'project'
        self.project.mkdir()
        self.store = Store(self.db_dir / 'workspace.sqlite3')
        self.space = self.store.create_space('RKT', self.project, 'RKT', ['compute'])
        self.chat = self.store.create_chat(self.space['id'], 'API test', 'professional', 'readonly', 32768, compute='compute')
        self.store.emit(self.chat['id'], 'activity', text='Reading a service runbook')
        self.store.emit(self.chat['id'], 'tool_start', name='run_powershell', detail='{"command":"ssh host systemctl status certbot"}')
        self.store.emit(self.chat['id'], 'tool_result', name='run_powershell', ok=True, text='token=must-not-be-exported\ncertbot.service: failed')
        self.workspace = SimpleNamespace(store=self.store, window=SimpleNamespace(restore_from_tray=lambda: None))

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_dispatch_is_read_only_and_returns_bounded_views(self):
        before = len(self.store.events(self.chat['id']))
        status = dispatch(self.workspace, {'method': 'status'})
        chats = dispatch(self.workspace, {'method': 'chats'})['chats']
        page = dispatch(self.workspace, {'method': 'events', 'chat': self.chat['id'], 'after': 0})
        self.assertEqual(status['chats'], 1)
        self.assertEqual(chats[0]['id'], self.chat['id'])
        self.assertEqual(page['cursor'], page['events'][-1]['seq'])
        self.assertEqual(page['events'][0]['text'], 'Reading a service runbook')
        self.assertIn('systemctl status certbot', page['events'][1]['detail'])
        self.assertIn('certbot.service: failed', page['events'][2]['output'])
        self.assertIn('token=[REDACTED]', page['events'][2]['output'])
        self.assertNotIn('must-not-be-exported', page['events'][2]['output'])
        self.assertEqual(before, len(self.store.events(self.chat['id'])))

    def test_chat_summary_exposes_bounded_task_progress(self):
        chat = self.store.chat(self.chat['id'])
        chat['task_state'] = {'steps': 12, 'started': 123.5, 'permission_continuations': {'call': {}}, 'uncertain': {}}
        self.store.save_chat(chat)
        item = dispatch(self.workspace, {'method': 'chats'})['chats'][0]
        self.assertEqual(item['progress']['steps'], 12)
        self.assertTrue(item['permission_pending'])
        self.assertFalse(item['uncertain'])

    def test_current_user_ipc_roundtrip(self):
        name = 'rkt-ai-test-' + uuid.uuid4().hex
        server = LocalApiServer(self.workspace, name)
        code = (
            'import json; from rkt_client.local_api import call; '
            f"print(json.dumps(call('events', chat={self.chat['id']!r}, name={name!r})))"
        )
        process = subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        timer = C.QTimer()
        timer.setInterval(10)
        timer.timeout.connect(lambda: self.app.quit() if process.poll() is not None else None)
        timer.start()
        C.QTimer.singleShot(5000, self.app.quit)
        self.app.exec()
        timer.stop()
        if process.poll() is None:
            process.kill()
        server.close()
        stdout, stderr = process.communicate(timeout=2)
        self.assertEqual(process.returncode, 0, stderr)
        result = json.loads(stdout)
        self.assertEqual(result['events'][-1]['name'], 'run_powershell')
        self.assertNotIn('must-not-be-exported', result['events'][-1]['output'])


if __name__ == '__main__':
    unittest.main()
