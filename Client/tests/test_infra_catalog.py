import json
import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rkt_client import infra_catalog
from rkt_client.portable import LocalAgent
from rkt_client.store import Store


class CatalogueTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base=Path(temp.name)
        self.root=self.base/'rkt'
        self.other=self.base/'external environment'
        self.data=self.base/'data'
        self.document=self.root/'servers'/'web2'/'README.md'
        self.document.parent.mkdir(parents=True)
        self.other.mkdir()
        self.data.mkdir()
        self.document.write_text('# example.invalid\n203.0.113.10 public service\nalpha routing policy\n',encoding='utf-8')
        (self.other/'README.md').write_text('# external environment only\n',encoding='utf-8')
        (self.data/infra_catalog.INVENTORY_FILE).write_text(json.dumps({
            'RKT':{'root':str(self.root),'objects':[{'kind':'server','name':'example.invalid',
                   'aliases':['web2'],'address':'203.0.113.10','source':'servers/web2/README.md'}]},
            'external environment':{'root':str(self.other),'objects':[{'kind':'service','name':'external environment only','source':'README.md'}]},
        }),encoding='utf-8')
        infra_catalog.import_inventory(self.data)
        self.catalog=infra_catalog.Catalog({'id':'rkt','domain':'RKT','root':str(self.root)},self.data)

    def test_exact_lookup_cold_and_fts_refresh(self):
        with patch.object(infra_catalog,'_paths',side_effect=AssertionError('query started a scan')):
            self.assertIn('README.md:2',self.catalog.lookup('web2'))
            self.assertIn('203.0.113.10',self.catalog.lookup('203.0.113.10'))
            self.assertIn('203.0.113.10',self.catalog.lookup('Please inspect SRV-WEB2.'))
            self.assertEqual(self.catalog.lookup('alpha routing policy'),'')
        self.assertIn('alpha routing policy',self.catalog.search_scope(
            self.root,self.document.parent,'alpha routing policy',lambda:False,self.root))
        infra_catalog.rebuild(self.data)
        self.assertIn('alpha routing policy',self.catalog.lookup('alpha routing policy'))
        self.document.write_text('# example.invalid\nbeta changed routing\n',encoding='utf-8')
        self.assertEqual(self.catalog.lookup('alpha routing policy'),'')
        infra_catalog.rebuild(self.data)
        self.assertIn('beta changed routing',self.catalog.lookup('beta changed routing'))
        wrong_scope=infra_catalog.Catalog({'id':'external environment','domain':'external environment','root':str(self.other)},self.data)
        self.assertEqual(wrong_scope.lookup('example.invalid'),'')
        with self.assertRaises(PermissionError):
            self.catalog.lookup('example.invalid',base=self.other)

    def test_host_ip_lookup_does_not_fan_out_to_services_on_same_host(self):
        inventory_path=self.data/infra_catalog.INVENTORY_FILE
        data=json.loads(inventory_path.read_text(encoding='utf-8'))
        for index in range(24):
            name=f'Hosted service {index:02d}'
            path=self.root/'services'/f'service-{index:02d}.md'
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(f'# {name}\nBound on host 203.0.113.10\n',encoding='utf-8')
            data['RKT']['objects'].append({'kind':'service','name':name,
                'address':'203.0.113.10','source':path.relative_to(self.root).as_posix()})
        inventory_path.write_text(json.dumps(data),encoding='utf-8')
        infra_catalog.import_inventory(self.data)
        result=self.catalog.lookup('203.0.113.10',limit=48)
        self.assertIn('example.invalid',result)
        self.assertNotIn('Hosted service',result)
        with infra_catalog.connection(self.data) as db:
            aliases=db.execute("select count(*) from aliases where domain='RKT' and alias='203.0.113.10'").fetchone()[0]
        self.assertEqual(aliases,1)

    def test_service_endpoint_ip_is_used_when_no_host_owns_address(self):
        service=self.root/'services'/'standalone.md'
        service.parent.mkdir(parents=True,exist_ok=True)
        service.write_text('# Standalone API\nListener 10.44.0.7:8080\n',encoding='utf-8')
        inventory_path=self.data/infra_catalog.INVENTORY_FILE
        data=json.loads(inventory_path.read_text(encoding='utf-8'))
        data['RKT']['objects'].append({'kind':'service','name':'Standalone API',
            'source':'services/standalone.md'})
        data['RKT']['service_endpoints']=[{'kind':'service','name':'Standalone API',
            'id':'api-listener','address':'203.0.113.10','port':8080,'protocol':'http',
            'role':'listener','source':'services/standalone.md','line':2}]
        inventory_path.write_text(json.dumps(data),encoding='utf-8')
        infra_catalog.import_inventory(self.data)
        self.assertIn('Standalone API',self.catalog.lookup('203.0.113.10'))

    def test_safe_output_drops_credential_file_references(self):
        reference='Credential ref `C:\\fixture\\test-key.bin`'
        self.assertTrue(infra_catalog.infra.literal_secret(reference))
        self.assertEqual(infra_catalog._safe_model_output('safe line\n'+reference+'\nnext line',()),
                         'safe line\nnext line')

    def test_exact_lookup_returns_credential_file_metadata_without_contents(self):
        reference='info/.secrets/example.invalid'
        with infra_catalog.connection(self.data,write=True) as db:
            db.execute('''INSERT INTO service_credentials
                (domain,kind,name,credential_id,credential_ref,credential_type,status,checked_at,
                 method,source,note,source_line)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
                ('RKT','server','example.invalid','web2-ssh',reference,'ssh_key','not_checked','',
                 'SSH key authentication','servers/web2/README.md','Fixture metadata',2))
            db.execute('''INSERT INTO access_routes
                (domain,kind,name,route_id,via,method,purpose,credential_refs,source,
                 credential_sources,verified_at,source_line)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
                ('RKT','server','example.invalid','ssh-main',json.dumps(['example.invalid']),'ssh',
                 'administration',json.dumps([reference]),'servers/web2/README.md',
                 json.dumps({reference:'servers/web2/README.md'}),'',3))
        result=self.catalog.lookup('example.invalid')
        self.assertIn(str(self.root/'info'/'.secrets'/'example.invalid'),result)
        self.assertIn('status=not_checked',result)
        self.assertIn('example.invalid',result)
        self.assertIn('path metadata only',result)
        self.assertNotIn('Fixture metadata',result)
        self.assertNotIn('sample-password',result)

    def test_device_identity_override_indexes_explicit_documents(self):
        inventory=self.root/'inventory'
        inventory.mkdir()
        devices=inventory/'devices.csv'
        with devices.open('w',encoding='utf-8',newline='') as file:
            writer=csv.DictWriter(file,fieldnames=['hostname','ip'])
            writer.writeheader()
            writer.writerow({'hostname':'unknown','ip':'203.0.113.10'})
        docs=self.root/'devices'
        docs.mkdir()
        readme=docs/'edge-99.md'
        agents=docs/'AGENTS.md'
        readme.write_text('# Observed edge device\n',encoding='utf-8')
        agents.write_text('# Device handling rules\n',encoding='utf-8')
        inventory_path=self.data/infra_catalog.INVENTORY_FILE
        data=json.loads(inventory_path.read_text(encoding='utf-8'))
        data['RKT']['devices']=[{'source':'inventory/devices.csv','identity_overrides':{
            '203.0.113.10':{'identity_status':'unresolved','readme':'devices/edge-99.md',
                         'agents':'devices/AGENTS.md'}}}]
        inventory_path.write_text(json.dumps(data),encoding='utf-8')

        infra_catalog.import_inventory(self.data)
        with infra_catalog.connection(self.data) as db:
            row=db.execute('''SELECT readme,agents FROM agent_object_directory
                WHERE domain='RKT' AND kind='device' AND address='203.0.113.10' ''').fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row['readme'],'devices/edge-99.md')
        self.assertEqual(row['agents'],'devices/AGENTS.md')

        infra_catalog.rebuild(self.data)
        with infra_catalog.connection(self.data) as db:
            indexed={row['path'] for row in db.execute(
                "SELECT path FROM sources WHERE domain='RKT'")}
        self.assertIn('devices/edge-99.md',indexed)
        self.assertIn('devices/AGENTS.md',indexed)

    def test_supervisor_and_executor_share_primary_evidence(self):
        from rkt_client.turn_core import prepare_infrastructure,supervisor_review,context_messages
        store=Store(self.base/'state'/'workspace.sqlite3')
        self.addCleanup(store.close)
        space=store.create_space('RKT',self.root,'RKT',['test'])
        chat=store.create_chat(space['id'],'Work','professional','workspace',32768,local_project=str(self.document.parent))
        packets=[]
        with patch.object(infra_catalog,'DATA',self.data):
            agent=LocalAgent(store,chat['id'],{'id':'test','label':'Test','domain':'RKT','kind':'managed'},
                             'token',lambda *_:True,lambda *a,**k:None,backend=object())
            task={'id':'catalogue-evidence','steps':0,'evidence':[],'criteria':{},'supervisor_sources':{},
                  'catalogue_sources':[],'context_sources':[],'supervisor_brief':{},'supervisor_decisions':[],
                  'supervisor_events':[],'supervisor_seen':[],'directives':[],'plan':{},'denied':[],
                  'uncertain':{},'deferred_items':{},'permission_decisions':{}}
            agent.s.data.update(goal='Find example.invalid',task_state=task,
                                messages=[{'role':'user','content':'Find example.invalid'}])
            prepare_infrastructure(agent,task,'Find example.invalid')
            def review(packet):
                packets.append(packet)
                return {'available':True,'action':'pass','task':packet['task'],'revision':packet['revision'],
                        'event_id':packet['event_id']}
            agent.supervise=review
            supervisor_review(agent,task,'start',lambda:False)
            prepared=next(packet for packet in packets if packet.get('catalogue_evidence'))
            item=next(row for row in prepared['catalogue_evidence'] if row.get('tool')=='read_workspace')
            inputs=context_messages(agent.s,32768,agent.prompt(),agent.tools.schemas(),1.0,agent.profile)
        self.assertIn('README.md',item['excerpt'])
        self.assertIn('203.0.113.10',item['excerpt'])
        self.assertTrue(any(item['id'] in str(msg.get('content','')) for msg in inputs))
        self.assertFalse(any('Local reference README.md' in str(msg.get('content','')) for msg in inputs))
        self.assertEqual(store.chat(chat['id'])['task_state']['supervisor_sources'][item['id']],item)

    def test_infrastructure_lookup_expands_only_typed_neighbors_with_exact_sources(self):
        from rkt_client.turn_core import prepare_infrastructure
        inventory_path=self.data/infra_catalog.INVENTORY_FILE
        inventory=json.loads(inventory_path.read_text(encoding='utf-8'))
        inventory['RKT']['objects'].extend([
            {'kind':'service','name':'reverse-proxy','address':'203.0.113.10','source':'servers/web2/README.md'},
            {'kind':'service','name':'app-backend','address':'203.0.113.10','source':'servers/web2/README.md'},
            {'kind':'service','name':'unrelated-sidecar','address':'203.0.113.10','source':'servers/web2/README.md'},
        ])
        relations=self.root/'infra'/'relationships.md'
        relations.parent.mkdir(parents=True,exist_ok=True)
        relations.write_text('Host and service placement\nSRV-WEB2 hosts reverse-proxy\n'
                             'reverse-proxy routes_to app-backend\n',encoding='utf-8')
        inventory['RKT']['relationships']=[
            {'source_kind':'server','source_name':'example.invalid','relation':'hosts',
             'target_domain':'RKT','target_kind':'service','target_name':'reverse-proxy',
             'status':'documented','detail':'Reverse proxy hosted on the server',
             'source':'infra/relationships.md','line':2},
            {'source_kind':'service','source_name':'reverse-proxy','relation':'routes_to',
             'target_domain':'RKT','target_kind':'service','target_name':'app-backend',
             'status':'documented','detail':'Application upstream',
             'source':'infra/relationships.md','line':3},
        ]
        inventory_path.write_text(json.dumps(inventory),encoding='utf-8')
        infra_catalog.import_inventory(self.data)
        store=Store(self.base/'state'/'graph-workspace.sqlite3')
        self.addCleanup(store.close)
        space=store.create_space('RKT',self.root,'RKT',['test'])
        chat=store.create_chat(space['id'],'Graph','professional','workspace',32768,
                               local_project=str(self.root))
        with patch.object(infra_catalog,'DATA',self.data):
            agent=LocalAgent(store,chat['id'],{'id':'test','label':'Test','domain':'RKT','kind':'managed'},
                             'token',lambda *_:True,lambda *a,**k:None,backend=object())
            task={'id':'graph-chain','steps':0,'evidence':[],'criteria':{},'supervisor_sources':{},
                  'catalogue_sources':[],'context_sources':[]}
            agent.s.data.update(goal='Inspect example.invalid reverse proxy and upstream',task_state=task,
                                messages=[{'role':'user','content':'Inspect example.invalid reverse proxy and upstream'}])
            prepare_infrastructure(agent,task,'example.invalid')
        evidence='\n'.join(task['supervisor_sources'][ref]['excerpt']
                           for ref in task['catalogue_sources'] if ref in task['supervisor_sources'])
        self.assertIn('RKT/server/example.invalid hosts RKT/service/reverse-proxy',evidence)
        self.assertIn('RKT/service/reverse-proxy routes_to RKT/service/app-backend',evidence)
        self.assertRegex(evidence,r'infra[\\/]relationships\.md:2')
        self.assertRegex(evidence,r'infra[\\/]relationships\.md:3')
        self.assertIn('2: example.invalid hosts reverse-proxy',evidence)
        self.assertNotIn('unrelated-sidecar',evidence)
