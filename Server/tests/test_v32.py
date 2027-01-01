import json,tempfile,time,unittest,urllib.error,threading,urllib.request
from pathlib import Path
from unittest.mock import patch,Mock
from rkt_agent import residency as r
from rkt_agent.config import load
from rkt_control import compute,metrics,openai_gateway
from rkt_control.service import Queue,Server
from rkt_control.desktop import Desktop
from rkt_control.tokens import Tokens

class V32(unittest.TestCase):
    def test_alternate_residency_and_offline(self):
        c=load();c['media_enabled']=True;c['backend']['kind']='ollama';c['backend']['model']='alternate'
        with tempfile.TemporaryDirectory() as d,patch.object(r,'STATE',Path(d)/'state.json'),patch.object(r,'MARK',Path(d)/'mark.json'),patch.object(r,'comfy',side_effect=urllib.error.URLError(ConnectionRefusedError(111,'refused'))):
            r.atomic(r.STATE,{'profile':'professional','pins':[]});r.prepare_llm(c);self.assertEqual(c['backend']['keep_alive'],-1)
            c['backend']['model']='configured';self.assertTrue(r.managed(c,'alternate:latest'));self.assertFalse(r.managed(c,'external'))
        with patch.object(r,'comfy',side_effect=TimeoutError('ambiguous')):
            with self.assertRaises(TimeoutError):r.wait_comfy(c,optional=True)
    def test_gateway_options_reach_payload(self):
        c=load();rt=Mock();rt.cfg.return_value=c
        model,payload,_,_=openai_gateway.normalize(rt,{'model':c['backend']['model'],'messages':[{'role':'user','content':'hello'}],'temperature':0.2,'top_p':0.9,'max_completion_tokens':77,'stop':['END'],'seed':3})
        self.assertEqual(payload['options'],{'temperature':.2,'top_p':.9,'max_tokens':77,'stop':['END'],'seed':3})
        with self.assertRaises(ValueError):compute.validate_options({'temperature':3})
    def test_durable_generation_ledger(self):
        old=metrics.ledger
        try:
            with tempfile.TemporaryDirectory() as d:
                metrics.configure(Path(d)/'ledger.sqlite3');metrics.record({'model':'v32-model','completion_tokens':20,'wall_seconds':2,'prompt':'not stored'});metrics.record({'model':'v32-model','completion_tokens':10,'wall_seconds':1});rows=metrics.history();self.assertEqual(len(rows),2);self.assertEqual(rows[0]['effective_tokens_per_second'],10);self.assertNotIn('prompt',rows[0]);metrics.configure(Path(d)/'ledger.sqlite3');self.assertEqual(len(metrics.history()),2)
        finally:metrics.ledger=old
    def test_operator_and_owner_http_routes(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);rt=Mock();rt.settings={'queue_limit':200,'domain':'RKT'};rt.cfg.return_value=load();rt.workspace=root/'work';rt.workspace.mkdir();q=Queue(root/'jobs',rt);q.desktop=Desktop(root/'chats',q);tokens=Tokens(root/'devices.json');a=tokens.issue('owner');b=tokens.issue('other');server=Server(('127.0.0.1',0),q,'admin',devices=tokens);threading.Thread(target=server.serve_forever,daemon=True).start();base=f'http://127.0.0.1:{server.server_port}'
            def call(path,token,body=None):
                with urllib.request.urlopen(urllib.request.Request(base+path,data=None if body is None else json.dumps(body).encode(),headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'}),timeout=5) as r:return json.load(r)
            try:
                for i in range(105):q.enqueue({'operation':'script','mode':'professional','params':{}})
                cid=call('/desktop/v1/chats',a,{'title':'test'})['id'];job=call('/desktop/v1/chats/'+cid+'/turn',a,{'task':'work'})
                page=call('/v1/jobs?all=1&limit=100','admin');self.assertEqual(page['total'],106);self.assertIn(job['id'],[x['id'] for x in page['jobs']]);self.assertEqual(len(call('/v1/jobs?all=1&offset=100','admin')['jobs']),6)
                owner=a.split('.')[0];self.assertEqual(next(x['owner'] for x in page['jobs'] if x['id']==job['id']),owner);self.assertEqual(next(x['owner'] for x in page['jobs'] if x['operation']=='script'),'automation')
                detail=call('/v1/operator/jobs/'+job['id'],'admin');self.assertNotIn('params',detail);self.assertEqual(detail['owner'],owner)
                with self.assertRaises(urllib.error.HTTPError):call('/v1/operator/jobs/'+job['id']+'/cancel',a,{})
                self.assertEqual(call('/v1/operator/jobs/'+job['id']+'/pause','admin',{})['state'],'paused')
                self.assertEqual(call('/v1/operator/jobs/'+job['id']+'/resume','admin',{})['state'],'queued')
                self.assertEqual(call('/v1/operator/jobs/'+job['id']+'/cancel','admin',{})['state'],'cancelled')
                # The actual authenticated owner id is the token prefix for legacy device tokens.
                ident='a'*32;event=q.start_direct(ident,owner)
                with self.assertRaises(urllib.error.HTTPError):call('/desktop/v1/inference/'+ident+'/cancel',b,{})
                self.assertFalse(event.is_set())
                direct=call('/v1/operator/jobs/'+ident,'admin');self.assertEqual(direct['owner'],owner)
                direct_row=next(x for x in call('/v1/jobs?all=1','admin')['jobs'] if x['id']==ident);self.assertEqual(direct_row['owner'],owner)
                self.assertNotIn('owner',call('/v1/status','admin')['jobs'][0])
                self.assertNotIn('owner',call('/desktop/v1/jobs',a)['jobs'][0])
                with self.assertRaises(urllib.error.HTTPError):call('/v1/operator/jobs/'+ident+'/pause','admin',{})
                with self.assertRaises(urllib.error.HTTPError):call('/v1/operator/jobs/'+ident+'/resume','admin',{})
                call('/desktop/v1/inference/'+ident+'/cancel',a,{});self.assertTrue(event.is_set());q.end_direct(ident)
                ident='b'*32;event=q.start_direct(ident,'gateway');self.assertEqual(call('/v1/operator/jobs/'+ident,'admin')['operation'],'inference');call('/v1/operator/jobs/'+ident+'/cancel','admin',{});self.assertTrue(event.is_set());q.end_direct(ident)
            finally:q.close();server.shutdown();server.server_close()
