"""Protocol tests: MFA, ownership, two independent live server queues and local mirror."""
import os,sys,json,time,threading,unittest,tempfile,urllib.request,urllib.error
from pathlib import Path
from unittest.mock import patch
from rkt_control.service import Queue,Server,Runtime
from rkt_control.desktop import Desktop
from rkt_control.tokens import Tokens,totp
from rkt_control.metrics import record,snapshot

class FakeRuntime:
    def __init__(self,root,domain):
        self.workspace=root/'work';self.workspace.mkdir(parents=True);self.settings={'queue_limit':10,'domain':domain,'media_enabled':False,'allow_project_roots':[]}
    def roots(self):return [self.workspace]
    def validate(self,req):return req|{'mode':'professional'}

@unittest.skipUnless((Path(__file__).resolve().parents[2]/'Client/rkt_client/api.py').exists(),'Combined package Client required')
class MultiServer(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.servers=[]
        self.addCleanup(self.tmp.cleanup)
        client=Path(__file__).resolve().parents[2]/'Client';sys.path.insert(0,str(client));self.addCleanup(sys.path.pop,0)
    def make(self,name):
        root=self.root/name;root.mkdir();rt=FakeRuntime(root,name);q=Queue(root/'jobs',rt);q.desktop=Desktop(root/'chats',q);tokens=Tokens(root/'devices.json',allow_legacy=False);info=tokens.issue_mfa('operator',name);s=Server(('127.0.0.1',0),q,'local-automation',devices=tokens);threading.Thread(target=s.serve_forever,daemon=True).start();self.addCleanup(s.server_close);self.addCleanup(s.shutdown)
        from rkt_client.api import Api
        self.servers.append(s);address=f'http://127.0.0.1:{s.server_port}'; raw=Api(address,info['token']);login=raw.login(totp(info['secret'],int(time.time())//30));return q,tokens,info,raw,Api(address,login['session_token']),login
    def test_rfc_totp(self):
        import base64
        secret=base64.b32encode(b'12345678901234567890').decode();self.assertEqual(totp(secret,1),'287082')
    def test_login_scope_revoke_replay(self):
        q,t,info,raw,api,login=self.make('RKT');self.assertEqual(login['domain'],'RKT');self.assertEqual(api.call('/desktop/v1/status')['device'],login['device'])
        with self.assertRaises(RuntimeError):raw.call('/desktop/v1/status')
        with self.assertRaises(RuntimeError):raw.login(totp(info['secret'],int(time.time())//30))
        other=t.issue_mfa('second');from rkt_client.api import Api
        other_api=Api(raw.base,other['token']);session=other_api.login(totp(other['secret'],int(time.time())//30));other_api=Api(raw.base,session['session_token']);c=api.call('/desktop/v1/chats',{'mode':'professional'});self.assertEqual(other_api.call('/desktop/v1/chats')['chats'],[])
        for path,body in [(c['id'],None),(c['id']+'/turn',{'task':'foreign'}),(c['id']+'/stop',{}),(c['id']+'/upload',{'name':'x.txt','data':'YQ=='})]:
            with self.assertRaises(RuntimeError):other_api.call('/desktop/v1/chats/'+path,body)
        t.revoke(login['device'])
        with self.assertRaises(RuntimeError):api.call('/desktop/v1/status')
        self.assertIn('device',other_api.call('/desktop/v1/status'))
    def test_mfa_enrollment_upgrade_and_throttle(self):
        t=Tokens(self.root/'legacy.json',allow_legacy=False);raw=t.issue('legacy');self.assertIsNone(t.authenticate(raw));i=raw.split('.')[0];enrolled=t.upgrade_mfa(i);now=time.time()
        for _ in range(5):
            with self.assertRaises(PermissionError):t.login(raw,'bad',now)
        with self.assertRaises(PermissionError):t.login(raw,totp(enrolled['secret'],int(now)//30),now)
        self.assertEqual(t.login(raw,totp(enrolled['secret'],int(now+301)//30),now+301)['device'],i)
    def test_single_factor_allowlist_is_device_scoped(self):
        path=self.root/'single-factor.json';issued=Tokens(path,allow_legacy=False).issue_mfa('approved client');ident=issued['token'].split('.')[0]
        with self.assertRaises(PermissionError):Tokens(path,allow_legacy=False).reset_mfa(ident,False)
        tokens=Tokens(path,allow_legacy=False,single_factor_device_ids=[ident]);tokens.reset_mfa(ident,False)
        self.assertFalse(tokens.allow_legacy);self.assertNotIn('totp_secret',tokens.entries()[ident]);self.assertEqual(tokens.device_policy(issued['token']),{'totp_required':False});self.assertEqual(tokens.authenticate(issued['token']),ident)
        other=tokens.issue('unlisted client')
        self.assertIsNone(tokens.authenticate(other))
        with self.assertRaises(PermissionError):tokens.device_policy(other)
        root=self.root/'single-factor-server';root.mkdir();rt=FakeRuntime(root,'RKT');q=Queue(root/'jobs',rt);q.desktop=Desktop(root/'chats',q);server=Server(('127.0.0.1',0),q,'local-automation',devices=tokens);threading.Thread(target=server.serve_forever,daemon=True).start();self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        from rkt_client.api import Api
        self.assertEqual(Api(f'http://127.0.0.1:{server.server_port}',issued['token']).call('/desktop/v1/status')['device'],ident)
    def test_mirror_parallel_two_servers(self):
        from rkt_client.store import Store
        from rkt_client.server_chat import RemoteChat
        from rkt_client.runs import Runs
        a,*_,api_a,login_a=self.make('RKT');b,*_,api_b,login_b=self.make('external environment')
        store=Store(self.root/'client'/'workspace.sqlite3');self.addCleanup(store.close);local=self.root/'local';local.mkdir();r=store.create_space('RKT',local,'RKT',['rkt']);e=store.create_space('external environment',local,'external environment',['external environment']);c1=store.create_chat(r['id'],'bot','professional','workspace',32768,compute='rkt',execution='server');c2=store.create_chat(e['id'],'tech debt','professional','workspace',32768,compute='external environment',execution='server');runs=Runs();barrier=threading.Barrier(2);release=threading.Event();errors=[];results={}
        def executor(d):
            def run(j,progress):
                cid=j['params']['chat'];task=j['params']['task'];d.append(cid,'user',j['id'],text=task);d.append(cid,'text',j['id'],text='working '+task);barrier.wait(5);release.wait(5)
                (Path(d.meta(cid)['project'])/'result.txt').write_text(task);d.append(cid,'answer',j['id'],text='finished '+task);d.append(cid,'terminal',j['id'],status='done');return {'session_status':'done'}
            return run
        a.desktop.execute=executor(a.desktop);b.desktop.execute=executor(b.desktop)
        for q in (a,b):threading.Thread(target=q.run,daemon=True).start()
        def client(c,api,task):
            cid=c['id'];stop=runs.begin(cid)
            try:results[cid]=RemoteChat(store,cid,api,lambda *_:True,stop).start(task,[])
            except BaseException as ex:errors.append(str(ex))
            finally:runs.end(cid,stop)
        threads=[threading.Thread(target=client,args=(c1,api_a,'bot'),daemon=True),threading.Thread(target=client,args=(c2,api_b,'debt'),daemon=True)]
        for t in threads:t.start()
        try:
            end=time.time()+6
            while time.time()<end:
                if all(any(ev['kind']=='text' for _,ev in store.events(c['id'])) for c in (c1,c2)):break
                time.sleep(.05)
            self.assertTrue(all(any(ev['kind']=='text' for _,ev in store.events(c['id'])) for c in (c1,c2)))
            self.assertTrue(runs.active(c1['id']) and runs.active(c2['id']));self.assertIn('working bot',str(store.events(c1['id'])));self.assertNotIn('debt',str(store.events(c1['id'])))
            self.assertTrue(any(j['state']=='running' for j in a.list(include_desktop=True)));self.assertTrue(any(j['state']=='running' for j in b.list(include_desktop=True)))
        finally:
            release.set()
            for t in threads:t.join(8)
        self.assertEqual(errors,[]);self.assertEqual(results,{c1['id']:'done',c2['id']:'done'})
        for c,q,api,task in [(c1,a,api_a,'bot'),(c2,b,api_b,'debt')]:
            d=store.chat(c['id']);self.assertEqual((Path(q.desktop.meta(d['remote_id'])['project'])/'result.txt').read_text(),task);n=len(store.events(c['id']));RemoteChat(store,c['id'],api,lambda *_:True,threading.Event()).watch();self.assertEqual(n,len(store.events(c['id'])))
    def test_compute_outage_does_not_affect_other_server(self):
        _,_,_,_,api_a,_=self.make('RKT'); _,_,_,_,api_b,login_b=self.make('external environment')
        self.servers[0].shutdown(); self.servers[0].server_close()
        with self.assertRaises(urllib.error.URLError):api_a.call('/desktop/v1/status')
        self.assertEqual(api_b.call('/desktop/v1/status')['device'],login_b['device'])

    def test_steering_endpoint_is_owned_and_durable(self):
        q,t,info,raw,api,login=self.make('RKT')
        c=api.call('/desktop/v1/chats',{'mode':'professional'});route='/desktop/v1/chats/'+c['id']
        with self.assertRaises(RuntimeError):api.call(route+'/steer',{'text':'No active task'})
        api.call(route+'/turn',{'task':'first'});direction=api.call(route+'/steer',{'text':'Use updated requirements'})
        self.assertTrue(direction['accepted']);self.assertEqual(q.desktop.directions(c['id'])[0]['id'],direction['id']);self.assertIn('Use updated requirements',str(q.desktop.snapshot(c['id'])['events']))
        other=t.issue_mfa('second');from rkt_client.api import Api
        b=Api(raw.base,other['token']);b=Api(raw.base,b.login(totp(other['secret'],int(time.time())//30))['session_token'])
        with self.assertRaises(RuntimeError):b.call(route+'/steer',{'text':'foreign'})
        self.assertEqual(len(q.desktop.directions(c['id'])),1)

    def test_professional_schedule_endpoint_owner(self):
        from rkt_agent import pro_tools
        q,t,info,raw,api,login=self.make('RKT')
        with patch.dict(os.environ,{'RKT_PRO_CONFIG':str(self.root/'registry'/'professional.json')}):
            with pro_tools.state_db() as db:
                for owner in (login['device'],'foreign'):
                    db.execute('INSERT INTO schedules VALUES(?,?,?,?,?,?,?,?,?)',(owner,owner,str(self.root),'health',60,time.time(),'enabled','',time.time()))
                    db.execute('INSERT INTO schedule_runs(id,owner,root,task,state,result,at) VALUES(?,?,?,?,?,?,?)',(owner,owner,str(self.root),'health','done','OK',time.time()))
            data=api.call('/desktop/v1/professional/schedules');self.assertEqual(len(data['schedules']),1);self.assertEqual(data['schedules'][0]['owner'],login['device']);self.assertEqual(len(data['history']),1)
            self.assertEqual(api.call('/desktop/v1/professional/schedules?after='+str(data['history'][0]['seq']))['history'],[])
            with self.assertRaises(RuntimeError):raw.call('/desktop/v1/professional/schedules')

    def test_compute_only_and_metrics(self):
        rt=Runtime.__new__(Runtime);rt.settings={'media_enabled':False};self.assertRaises(ValueError,rt.validate,{'operation':'image_create','mode':'quality','params':{}});self.assertRaises(ValueError,rt.validate,{'operation':'profile','params':{'profile':'fast'}});self.assertEqual(rt.validate({'operation':'profile','params':{'profile':'professional'}})['operation'],'profile');record({'completion_tokens':20,'generation_seconds':2,'tokens_per_second':10,'wall_seconds':3});self.assertEqual(snapshot()['last']['tokens_per_second'],10)

if __name__=='__main__':unittest.main()
