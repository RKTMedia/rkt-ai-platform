import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6 import QtWidgets as W
from rkt_qt.registry_dialog import show
from rkt_qt import registry


class QtRegistry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = W.QApplication.instance() or W.QApplication([])

    def test_mcp_lsp_skills_and_hooks_editors_persist_registered_configuration(self):
        with tempfile.TemporaryDirectory() as temp:
            base=Path(temp);root=base/'project';root.mkdir();skill=root/'deploy.md';skill.write_text('runbook',encoding='utf-8')
            path=base/'professional.json'
            dialog=show(None,path)
            try:
                dialog.findChild(W.QLineEdit,'registry-owner').setText('device-owner')
                dialog.findChild(W.QLineEdit,'registry-root').setText(str(root))
                dialog.findChild(W.QPushButton,'registry-add-project').click();self.app.processEvents()
                tabs=dialog.findChild(W.QTabWidget,'registry-tabs')
                self.assertEqual({tabs.tabText(i).lower() for i in range(tabs.count())},set(registry.FIELDS))
                samples={
                    'mcp':{'name':'project-mcp','values':{'transport':'stdio','argv':[sys.executable,'-m','mcp_server'],'tools':['lookup'],'env_refs':['MCP_TOKEN']}},
                    'lsp':{'name':'python','values':{'argv':[sys.executable,'-m','pyright'],'extensions':['.py'],'language':'python'}},
                    'skills':{'name':'deploy','values':{'path':str(skill)}},
                    'hooks':{'name':'format','values':{'argv':[sys.executable,'-m','ruff','check','.'],'cwd':'.','stages':['after'],'on_tools':['write_file'],'timeout':30,'env_refs':['LINT_TOKEN']}},
                }
                for group,sample in samples.items():
                    index=next(i for i in range(tabs.count()) if tabs.tabText(i).lower()==group)
                    tabs.setCurrentIndex(index)
                    dialog.findChild(W.QPushButton,'registry-new-'+group).click()
                    dialog.findChild(W.QLineEdit,'registry-name-'+group).setText(sample['name'])
                    for key,value in sample['values'].items():
                        widget=dialog.findChild(W.QWidget,'registry-'+group+'-'+key)
                        if isinstance(value,list):widget.setPlainText(json.dumps(value))
                        else:widget.setText(str(value))
                    dialog.findChild(W.QPushButton,'registry-apply-'+group).click();self.app.processEvents()
                    note=next((x for x in dialog.findChildren(W.QLabel) if 'подготовлено' in x.text().lower()),None)
                    self.assertIsNotNone(note,group)
                dialog.findChild(W.QPushButton,'registry-save').click();self.app.processEvents()
                stored,_=registry.load(path)
                project=next(p for p in stored['projects'] if p['owner']=='device-owner')
                for group,sample in samples.items():
                    actual=project[group][sample['name']] if group!='computer' else project[group]
                    for key,value in sample['values'].items():self.assertEqual(actual[key],value,(group,key))
            finally:
                dialog.close();self.app.processEvents()


if __name__=='__main__':
    unittest.main()
