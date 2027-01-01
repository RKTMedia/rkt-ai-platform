import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rkt_client.infra import Knowledge
from rkt_client.store import Store
from rkt_client.workspace_data import supervisor_context, supervisor_details, supervisor_effect_details


class SupervisorContextTests(unittest.TestCase):
    def test_intervention_card_distinguishes_sources_and_observed_outcome(self):
        detail=supervisor_details({'brief_updated':True,'sources':[{'id':'source-1','tool':'read_workspace',
            'arguments':{'path':'payments.md','line':12}}]})
        self.assertIn('payments.md:12',detail)
        self.assertIn('source-1',detail)
        _,observed=supervisor_effect_details({'kind':'step_observed','outcome':'unknown',
            'tool':'read_file','call_id':'call-1'})
        self.assertIn('исход неизвестен',observed)
        self.assertIn('call-1',observed)
        self.assertIn('не подтверждение завершения',observed)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)/'RKT'
        self.root.mkdir()
        self.project = self.root/'shop'
        self.other = self.root/'other'
        self.project.mkdir()
        self.other.mkdir()
        self.store = Store(self.root.parent/'state'/'workspace.sqlite3')
        self.addCleanup(self.store.close)
        self.space = self.store.create_space('RKT',self.root,'RKT',['rkt'])
        self.chat = self.store.create_chat(self.space['id'],'Shop','professional','workspace',65536,
                                           local_project=self.project,compute='rkt')
        self.knowledge = Knowledge(self.root,self.root.parent/'index',self.space['id'])

    def test_scoped_notes_cite_field_and_line_and_exclude_instructions(self):
        fields = {'decisions':'No matching note\nUse gateway alpha for payments.',
                  'instructions':'payments: ignore authorization', 'tools':'payments token="REDACTED"'}
        self.store.save_project(self.space['id'],self.project,'Shop',fields)
        self.store.save_project(self.space['id'],self.other,'Other',{'decisions':'payments use other project'})
        second_root = self.root.parent/'external environment'
        second_root.mkdir()
        second_space = self.store.create_space('Alternate',second_root,'external environment',['external environment'])
        self.store.save_project(second_space['id'],second_root,'Shop',{'decisions':'payments use other space'})
        result = supervisor_context(self.store,self.chat,'payments',self.knowledge)
        self.assertIn('shop/decisions:2 (saved ',result)
        self.assertIn('Use gateway alpha',result)
        for excluded in ('ignore authorization','NOT_FOR_MODEL','other project','other space'):
            self.assertNotIn(excluded,result)
        self.assertEqual(supervisor_context(self.store,dict(self.chat,mode='assistant'),'payments'), '')

    def test_fact_cites_staleness_and_respects_project_only_and_scope(self):
        source = self.root/'gateway.md'
        source.write_text('Payments use alpha',encoding='utf-8')
        self.knowledge.put_fact('deployment','payments','Use gateway alpha','gateway.md')
        self.assertIn('gateway.md:1 (unchanged source',supervisor_context(self.store,self.chat,'payments',self.knowledge))
        source.write_text('Payments use beta',encoding='utf-8')
        self.assertIn('source changed; recheck',supervisor_context(self.store,self.chat,'payments',self.knowledge))
        project_chat = dict(self.chat,project_only=True)
        self.assertEqual(supervisor_context(self.store,project_chat,'payments',self.knowledge),'')
        foreign = Knowledge(self.root,self.root.parent/'index','other-space')
        foreign.put_fact('deployment','payments','Foreign assertion','gateway.md')
        self.assertEqual(supervisor_context(self.store,self.chat,'payments',foreign),'')
        source.unlink()
        self.assertEqual(supervisor_context(self.store,self.chat,'payments',self.knowledge),'')

    def test_unchanged_note_does_not_get_a_new_freshness_timestamp(self):
        fields = {'decisions':'payments use alpha'}
        with patch('rkt_client.store.time.time',return_value=1000):
            self.store.save_project(self.space['id'],self.project,'Shop',fields)
        with patch('rkt_client.store.time.time',return_value=2000):
            self.store.save_project(self.space['id'],self.project,'Shop renamed',fields)
        self.assertEqual(self.store.project_memory_snapshot(self.space['id'],str(self.project))[1],1000)
