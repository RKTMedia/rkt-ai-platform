import os, subprocess, sys, unittest
from pathlib import Path


class TrayExit(unittest.TestCase):
    def test_hidden_window_exit_and_cancel(self):
        code = '''
from types import SimpleNamespace
from unittest.mock import Mock, patch
from rkt_client.qt_workspace import Window, Tray, W, C
app=W.QApplication([])
owner=SimpleNamespace(shutdown=Mock(side_effect=[False,True]))
window=Window(owner)
with patch.object(Tray,'refresh',lambda self:None), patch.object(W.QSystemTrayIcon,'isSystemTrayAvailable',return_value=True):
    window.show()
    def exercise():
        window.close()
        assert not window.isVisible() and not owner.shutdown.called
        action=window.tray.menu.actions()[-1]
        action.trigger()
        assert not window.exiting and window.tray.icon.isVisible()
        action.trigger()
    C.QTimer.singleShot(0,exercise)
    C.QTimer.singleShot(1000,lambda:app.exit(7))
    rc=app.exec()
    assert owner.shutdown.call_count==2
    raise SystemExit(rc)
'''
        subprocess.run([sys.executable,'-B','-c',code],check=True,timeout=12,
                       cwd=Path(__file__).resolve().parents[1],env=dict(os.environ,QT_QPA_PLATFORM='offscreen'))
