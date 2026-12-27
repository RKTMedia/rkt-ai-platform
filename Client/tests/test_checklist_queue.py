import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from rkt_client.checklist_queue import read_checklist
from rkt_client.runs import Runs
from rkt_client.store import Store
from rkt_client.turn_core import context_messages
from rkt_client.ux import UXMixin
from rkt_client.ux_store import UXStore


class Workspace(UXMixin):
    def __init__(self, path):
        self.store = Store(path)
        self.ux = UXStore(self.store)
        self.runs = Runs()
        self._closing = False
        self._session_queue = set()
        self._sending = set()
        self._stopping = set()
        self.profiles = {'compute': {}}
        self.status = SimpleNamespace(set=lambda _: None)
        self.launched = []

    def backend_for(self, profile):
        return object()

    def launch(self, cid, task, files, queue_item, resume=False, queue_checkpoint=None):
        self.launched.append(queue_item)
        self.resumed=queue_checkpoint
        self.stop_event = self.runs.begin(cid)
        chat = self.store.chat(cid)
        self.store.save_chat(dict(chat, goal=task, checklist_run=queue_item['id'], status='running'))

    def complete(self, cid, status='done'):
        self.runs.end(cid, self.stop_event)
        chat = dict(self.store.chat(cid), status=status)
        self.store.save_chat(chat)
        self.finish_queued_turn(chat, self.launched[-1])


class ChecklistQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / 'project'
        self.project.mkdir()
        self.file = self.project / 'CHECKLIST.md'
        self.database = self.root / 'data' / 'workspace.sqlite3'
        self.workspace = Workspace(self.database)
        self.addCleanup(lambda: self.workspace.store.close())
        space = self.workspace.store.create_space('Project', self.project, 'TEST', ['compute'])
        self.cid = self.workspace.store.create_chat(
            space['id'], 'Test', 'professional', 'workspace', 8192, compute='compute',
        )['id']

    def load(self, source):
        self.file.write_text(source, encoding='utf-8')
        return self.workspace.ux.enqueue_checklist(self.cid, read_checklist(self.project, self.file))

    def test_order_and_verified_completion(self):
        source = '# Stage\n- [x] Already done\n- [ ] First\n- [ ] Second\n- [ ] Third\n'
        self.assertEqual(self.load(source), 3)
        self.assertEqual(self.load(source), 0)
        w = self.workspace
        w.dispatch_queued(self.cid)
        self.assertEqual(w.launched, [])
        w.ux.update(self.cid, checklist_armed=True)
        w.dispatch_queued(self.cid)
        w.dispatch_queued(self.cid)
        self.assertEqual([r['checklist']['title'] for r in w.launched], ['First'])
        self.file.write_text(source.replace('[ ] First', '[x] First') + '\nEvidence: unit test\n', encoding='utf-8')
        w.complete(self.cid)
        w.dispatch_queued(self.cid)
        self.assertEqual([r['checklist']['title'] for r in w.launched], ['First','Second'])
        # A success claim without the exact checkbox (even with another one marked) is insufficient.
        self.file.write_text(source.replace('[ ] First', '[x] First').replace('[ ] Third','[x] Third'), encoding='utf-8')
        w.complete(self.cid)
        w.dispatch_queued(self.cid)
        self.assertEqual(len(w.launched), 2)
        self.assertEqual(w.ux.queued(self.cid)[0]['state'], 'attention')

    def test_restart_reconciles_verified_work_without_repeating_it(self):
        source = '- [ ] First\n- [ ] Second\n'
        self.load(source)
        w = self.workspace
        w.ux.update(self.cid, checklist_armed=True)
        w.dispatch_queued(self.cid)
        self.file.write_text(source.replace('[ ] First', '[x] First'), encoding='utf-8')
        w.store.save_chat(dict(w.store.chat(self.cid), status='done'))
        w.store.close()
        self.workspace = w = Workspace(self.database)
        self.assertEqual(w.ux.armed_checklists(), {self.cid})
        self.assertEqual(w.ux.queued(self.cid)[0]['state'], 'attention')
        w.dispatch_queued(self.cid)
        w.dispatch_queued(self.cid)
        self.assertEqual([r['checklist']['title'] for r in w.launched], ['Second'])

    def test_uncertain_work_is_not_replayed_or_skipped(self):
        self.load('- [ ] First\n- [ ] Second\n')
        w = self.workspace
        w.ux.update(self.cid, checklist_armed=True)
        w.dispatch_queued(self.cid)
        w.store.close()
        self.workspace = w = Workspace(self.database)
        w.dispatch_queued(self.cid)
        self.assertEqual(w.ux.queued(self.cid)[0]['state'], 'attention')
        self.assertFalse(w.launched)

    def test_restart_requeues_claim_that_did_not_reach_client(self):
        self.load('- [ ] First\n- [ ] Second\n')
        w = self.workspace
        w.ux.update(self.cid, checklist_armed=True)
        first = w.ux.queued(self.cid)[0]['id']
        self.assertEqual(w.ux.claim(self.cid, first)['id'], first)
        # A crash after claiming but before saving checklist_run starts no tool.
        w.store.close()
        self.workspace = w = Workspace(self.database)
        self.assertEqual(w.ux.queued(self.cid)[0]['state'], 'pending')
        w.dispatch_queued(self.cid)
        self.assertEqual([x['id'] for x in w.launched], [first])

    def test_restart_does_not_requeue_old_claim_without_handoff_marker(self):
        self.load('- [ ] First\n')
        w = self.workspace
        w.ux.update(self.cid, checklist_armed=True)
        with w.store.db:
            w.store.db.execute("UPDATE ui_queue SET state='dispatching'")
        w.store.close()
        self.workspace = w = Workspace(self.database)
        w.dispatch_queued(self.cid)
        self.assertEqual(w.ux.queued(self.cid)[0]['state'], 'attention')
        self.assertFalse(w.launched)

    def test_independent_marked_item_is_not_dispatched(self):
        source = ('- [ ] Dependent <!-- rkt: id=dependent; after=first -->\n'
                  '- [ ] Externally done <!-- rkt: id=already -->\n'
                  '- [ ] First <!-- rkt: id=first -->\n')
        self.assertEqual(self.load(source), 3)
        self.file.write_text(source.replace('[ ] Externally done', '[x] Externally done'), encoding='utf-8')
        w = self.workspace
        w.ux.update(self.cid, checklist_armed=True)
        w.dispatch_queued(self.cid)
        w.dispatch_queued(self.cid)
        self.assertEqual([x['checklist']['node'] for x in w.launched], ['first'])

    def test_removed_explicit_node_does_not_block_independent_item(self):
        source = ('- [ ] Removed <!-- rkt: id=removed -->\n'
                  '- [ ] Valid <!-- rkt: id=valid -->\n')
        self.assertEqual(self.load(source), 2)
        self.file.write_text(source.split('\n', 1)[1], encoding='utf-8')
        w = self.workspace
        w.ux.update(self.cid, checklist_armed=True)
        w.dispatch_queued(self.cid)
        self.assertEqual(w.ux.queued(self.cid)[0]['state'], 'pending')
        self.assertIn('Пункт исчез', w.ux.queued(self.cid)[0]['notice'])
        self.assertEqual([x['checklist']['node'] for x in w.launched], ['valid'])
        self.file.write_text(source.replace('[ ] Valid', '[x] Valid'), encoding='utf-8')
        w.complete(self.cid)
        w.dispatch_queued(self.cid)
        self.assertEqual([x['checklist']['node'] for x in w.launched], ['valid', 'removed'])

    def test_hundred_item_queue_survives_multiple_executors(self):
        labels = [f'Item {number:03d}' for number in range(100)]
        self.assertEqual(self.load(''.join(f'- [ ] {label}\n' for label in labels)), 100)
        w = self.workspace
        w.ux.update(self.cid, checklist_armed=True)
        observed = []
        for index, label in enumerate(labels):
            w.dispatch_queued(self.cid)
            self.assertEqual(w.launched[-1]['checklist']['title'], label)
            observed.append(w.launched[-1]['id'])
            source = self.file.read_text(encoding='utf-8')
            self.file.write_text(source.replace(f'[ ] {label}', f'[x] {label}'), encoding='utf-8')
            if index in (29, 59, 89):
                # Restart between the durable chat result and queue finalization.
                w.store.save_chat(dict(w.store.chat(self.cid), status='done'))
                w.store.close()
                self.workspace = w = Workspace(self.database)
                w.dispatch_queued(self.cid)
                self.assertFalse(w.launched)
            else:
                w.complete(self.cid)
        self.assertEqual(len(set(observed)), 100)
        self.assertFalse(w.ux.queued(self.cid))
        self.assertFalse(w.ux.armed_checklists())

    def test_runs_independent_node_and_retries_only_after_new_evidence(self):
        source=('- [ ] First <!-- rkt: id=first -->\n'
                '- [ ] Dependent <!-- rkt: id=dependent; after=first -->\n'
                '- [ ] Independent <!-- rkt: id=other -->\n')
        self.assertEqual(self.load(source),3)
        w=self.workspace
        w.ux.update(self.cid,checklist_armed=True)
        w.dispatch_queued(self.cid)
        chat=w.store.chat(self.cid)
        chat['task_state']={'id':'saved-goal','stop_reason':'supervisor_deferred'}
        w.store.save_chat(chat)
        w.complete(self.cid,'paused')
        w.dispatch_queued(self.cid)
        self.assertEqual([x['checklist']['node'] for x in w.launched],['first','other'])
        self.file.write_text(source.replace('[ ] Independent','[x] Independent'),encoding='utf-8')
        w.complete(self.cid)
        w.dispatch_queued(self.cid)
        self.assertEqual([x['checklist']['node'] for x in w.launched],['first','other','first'])
        self.assertEqual(w.resumed['task']['id'],'saved-goal')

    def test_rejects_dependency_cycle(self):
        with self.assertRaises(ValueError):
            self.load('- [ ] First <!-- rkt: id=one; after=two -->\n'
                      '- [ ] Second <!-- rkt: id=two; after=one -->\n')
        self.assertFalse(self.workspace.ux.queued(self.cid))

    def test_supervisor_can_defer_an_explicit_node_until_its_new_dependency_is_verified(self):
        source=('- [ ] First <!-- rkt: id=first -->\n'
                '- [ ] Dependency <!-- rkt: id=dep -->\n'
                '- [ ] Other <!-- rkt: id=other -->\n')
        self.load(source)
        w=self.workspace
        w.ux.update(self.cid,checklist_armed=True)
        w.dispatch_queued(self.cid)
        chat=w.store.chat(self.cid)
        chat['task_state']={'id':'saved-goal','steps':2,'stop_reason':'supervisor_deferred',
                            'supervisor_decisions':[{'task':'saved-goal','event_id':'e1','revision':2,
                                                     'action':'defer','queue':{'node':'first','after':['dep']}}]}
        w.store.save_chat(chat)
        w.complete(self.cid,'paused')
        self.assertEqual(self.file.read_text(encoding='utf-8'),source)
        first=w.ux.queued(self.cid)[0]
        self.assertEqual(first['queue_after'],['dep'])
        self.assertEqual(w.ux.checklist_graph(self.cid,first)['nodes'][0]['after'],['dep'])
        w.dispatch_queued(self.cid)
        self.assertEqual(w.launched[-1]['checklist']['node'],'dep')
        self.file.write_text(source.replace('[ ] Dependency','[x] Dependency'),encoding='utf-8')
        w.complete(self.cid)
        w.dispatch_queued(self.cid)
        self.assertEqual(w.launched[-1]['checklist']['node'],'other')
        self.file.write_text(source.replace('[ ] Dependency','[x] Dependency').replace('[ ] Other','[x] Other'),encoding='utf-8')
        w.complete(self.cid)
        w.dispatch_queued(self.cid)
        self.assertEqual(w.launched[-1]['checklist']['node'],'first')
        self.assertEqual(w.resumed['goal'],first['text'])

    def test_supervisor_prioritizes_ready_nodes_but_cannot_introduce_a_cycle(self):
        source=('- [ ] Start <!-- rkt: id=start -->\n'
                '- [ ] First <!-- rkt: id=first -->\n'
                '- [ ] Child <!-- rkt: id=child; after=first -->\n'
                '- [ ] Urgent <!-- rkt: id=urgent -->\n')
        self.load(source)
        w=self.workspace
        w.ux.update(self.cid,checklist_armed=True)
        w.dispatch_queued(self.cid)
        active=w.launched[-1]
        with self.assertRaises(ValueError):
            w.ux.apply_checklist_decision(self.cid,active,
                                         {'action':'defer','queue':{'node':'first','after':['child']}})
        self.assertTrue(w.ux.apply_checklist_decision(self.cid,active,
                                                    {'action':'reorder','queue':{'node':'urgent','priority':5}}))
        self.assertTrue(w.ux.apply_checklist_decision(self.cid,active,
                                                    {'action':'reorder','queue':{'node':'child','priority':10}}))
        self.file.write_text(source.replace('[ ] Start','[x] Start'),encoding='utf-8')
        w.complete(self.cid)
        w.dispatch_queued(self.cid)
        self.assertEqual(w.launched[-1]['checklist']['node'],'urgent')

    def test_operator_reimport_updates_pending_explicit_id_without_duplicating_it(self):
        source=('- [ ] First <!-- rkt: id=first -->\n'
                '- [ ] Dependency <!-- rkt: id=dep -->\n')
        self.assertEqual(self.load(source),2)
        w=self.workspace
        old_id=w.ux.queued(self.cid)[0]['id']
        revised=source.replace('id=first','id=first; after=dep')
        self.assertEqual(self.load(revised),1)
        rows=w.ux.queued(self.cid)
        self.assertEqual([row['checklist']['node'] for row in rows],['first','dep'])
        self.assertEqual(rows[0]['id'],old_id)
        self.assertEqual(rows[0]['checklist']['after'],['dep'])
        w.ux.update(self.cid,checklist_armed=True)
        w.dispatch_queued(self.cid)
        self.assertEqual(w.launched[-1]['checklist']['node'],'dep')
        with self.assertRaisesRegex(ValueError,'активным'):
            self.load(revised.replace('Dependency','Changed label'))

    def test_graph_decision_is_applied_when_a_completed_turn_is_reconciled_after_restart(self):
        source=('- [ ] Start <!-- rkt: id=start -->\n'
                '- [ ] First <!-- rkt: id=first -->\n'
                '- [ ] Urgent <!-- rkt: id=urgent -->\n')
        self.load(source)
        w=self.workspace
        w.ux.update(self.cid,checklist_armed=True)
        w.dispatch_queued(self.cid)
        self.file.write_text(source.replace('[ ] Start','[x] Start'),encoding='utf-8')
        chat=dict(w.store.chat(self.cid),status='done')
        chat['task_state']={'id':'completed','steps':2,
                            'supervisor_decisions':[{'task':'completed','event_id':'e1','revision':2,
                                                     'action':'reorder','queue':{'node':'urgent','priority':5}}]}
        w.store.save_chat(chat)
        w.store.close()
        self.workspace=w=Workspace(self.database)
        w.dispatch_queued(self.cid)
        w.dispatch_queued(self.cid)
        self.assertEqual(w.launched[-1]['checklist']['node'],'urgent')

    def test_headings_fences_and_project_scope(self):
        self.assertEqual(self.load('# A\n\x60\x60\x60md\n- [ ] example\n\x60\x60\x60\n'
                                   '- [ ] Item\n# B\n  1. [ ] Item\n'), 2)
        with self.assertRaisesRegex(ValueError, 'Повторяющийся'):
            self.load('# A\n- [ ] Repeated\n- [ ] Repeated\n')
        with self.assertRaises(PermissionError):
            read_checklist(self.project, self.root / 'outside.md')

    def test_model_history_is_scoped_to_the_current_item(self):
        messages = [{'role':'user','content':'Previous item'},
                    {'role':'assistant','content':'Previous result'},
                    {'role':'user','content':'Current item'}]
        data = {'messages':messages, 'checklist_run':'id', 'goal':'Current item',
                'task_state':{'message_start':2}}
        projected = context_messages(SimpleNamespace(data=data), 8192, 'System')
        self.assertEqual(projected[1:], messages[2:])
        self.assertEqual(len(data['messages']), 3)
