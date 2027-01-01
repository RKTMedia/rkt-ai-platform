"""Professional tools tests: real isolated local processes, no production hosts or models."""
import json, os, shutil, subprocess, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest.mock import patch, MagicMock
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from rkt_agent import pro_tools as pro
from rkt_agent.turn_core import evidence_of

CHROMIUM = shutil.which('chrome-headless-shell') or shutil.which('chromium') or next((str(path) for path in (
    Path(os.getenv('PROGRAMFILES',''))/'Google/Chrome/Application/chrome.exe',
    Path(os.getenv('PROGRAMFILES(X86)',''))/'Microsoft/Edge/Application/msedge.exe'
) if os.name=='nt' and path.is_absolute() and path.is_file()),None)

class ProfessionalTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.base=Path(self.tmp.name);self.root=self.base/'project';self.root.mkdir();self.config=self.base/'registry'/'professional.json';self.config.parent.mkdir();self.events=[];self.approvals=[]
        self.env=patch.dict(os.environ,{'RKT_PRO_CONFIG':str(self.config)},clear=False);self.env.start();self.addCleanup(self.env.stop);self.addCleanup(self.tmp.cleanup)
        self.cfg={'root':str(self.root),'owner':'owner'};self.save()
        self.p=pro.Professional(self.root,'owner','chat','workspace',lambda *a:self.approvals.append(a) or True,lambda:False,lambda k,**v:self.events.append((k,v)))
    def save(self):self.config.write_text(json.dumps({'projects':[self.cfg]}))
    def add(self,k,v):self.cfg[k]=v;self.save()
    def run_tool(self,n,a):return json.loads(self.p.run(n,a))
    def test_scoped_registry_and_no_grant(self):
        self.add('terminals',{'test':{'argv':[sys.executable,'-c','print(1)']}})
        other=pro.Professional(self.root,'other','chat','workspace',lambda *a:True,lambda:False)
        self.assertNotIn('terminal_start',{x['function']['name'] for x in other.schemas()})
        self.p.approve=lambda *a:False
        with self.assertRaises(PermissionError):self.p.run('terminal_start',{'terminal':'test'})
        self.p.permissions='readonly'
        self.assertNotIn('terminal_start',{x['function']['name'] for x in self.p.schemas()})
        with self.assertRaises(PermissionError):self.p.run('git_worktree',{'operation':'create','path':'.rkt-worktrees/x','branch':'x'})
    def test_mcp_stdio_roundtrip_and_allowlist(self):
        (self.root/'doc.md').write_text('known document\n');(self.root/'.secrets').mkdir();(self.root/'.secrets'/'s.txt').write_text('private value')
        agent_path=Path(__file__).resolve().parents[1]
        with patch.dict(os.environ,{'PYTHONPATH':str(agent_path)}):
            self.add('mcp',{'docs':{'transport':'stdio','argv':[sys.executable,'-m','rkt_agent.mcp_server','--root',str(self.root)],'env_refs':['PYTHONPATH'],'tools':['project_read']}})
            rows=self.run_tool('mcp_list',{'server':'docs'});self.assertEqual([x['name'] for x in rows],['project_read'])
            v=self.run_tool('mcp_call',{'server':'docs','tool':'project_read','arguments':'{"path":"doc.md"}'});self.assertIn('known document',str(v))
            with self.assertRaises(PermissionError):self.p.run('mcp_call',{'server':'docs','tool':'project_list','arguments':'{}'})
        with self.assertRaises(PermissionError):self.p.run('mcp_call',{'server':'docs','tool':'project_read','arguments':'{"path":".secrets/s.txt"}'})
    def test_skill_and_hooks(self):
        skill=self.base/'skill.md';skill.write_text('Inspect logs before deployment.');marker=self.root/'hook.txt'
        self.add('skills',{'diag':{'path':str(skill)}});self.add('hooks',{'verify':{'argv':[sys.executable,'-c',f'from pathlib import Path;Path({str(marker)!r}).write_text("verified")'],'stages':['after'],'on_tools':['write_file']}})
        self.assertIn('Inspect logs',self.p.run('skill_read',{'skill':'diag'}));result=pro.with_hooks(self.p,'write_file',lambda:'Written a.txt');self.assertEqual(result,'Written a.txt');self.assertEqual(marker.read_text(),'verified')
        self.assertTrue(any('Hook' in v.get('text','') for _,v in self.events))
        self.cfg['hooks']['verify']['argv']=[sys.executable,'-c','import sys;sys.exit(2)'];self.save();result=pro.with_hooks(self.p,'write_file',lambda:'Written a.txt');self.assertTrue(result.startswith('PARTIAL:'));self.assertEqual(evidence_of('write_file',{},result,'x')['outcome'],'unknown')
    @unittest.skipUnless(shutil.which('git'),'Git required')
    def test_worktree_create_merge_remove(self):
        def git(*args,cwd=self.root):return subprocess.check_output(['git',*args],cwd=cwd,stderr=subprocess.STDOUT,text=True)
        git('init','-b','main');git('config','user.email','developer@example.invalid');git('config','user.name','Local test');(self.root/'a.txt').write_text('base\n');git('add','a.txt');git('commit','-m','base')
        w=self.root/'.rkt-worktrees'/'task';r=self.p.run('git_worktree',{'operation':'create','path':str(w),'branch':'rkt/task'});self.assertTrue(r.startswith('exit=0'),r);self.assertTrue((w/'a.txt').exists());(w/'a.txt').write_text('new\n');git('add','a.txt',cwd=w);git('commit','-m','change',cwd=w)
        self.assertIn('rkt/task',self.p.run('git_worktree',{'operation':'list'}));r=self.p.run('git_worktree',{'operation':'merge','branch':'rkt/task'});self.assertTrue(r.startswith('exit=0'),r);self.assertEqual((self.root/'a.txt').read_text(),'new\n');r=self.p.run('git_worktree',{'operation':'remove','path':str(w)});self.assertTrue(r.startswith('exit=0'),r);self.assertFalse(w.exists())
    def test_terminal_input_output_and_chat_isolation(self):
        self.add('terminals',{'echo':{'argv':[sys.executable,'-u','-c','import sys; print("READY",flush=True); print("GOT="+sys.stdin.readline().strip(),flush=True)'],'max_seconds':10}})
        v=self.run_tool('terminal_start',{'terminal':'echo'});ident=v['id'];other=pro.Professional(self.root,'owner','other','workspace',lambda *_:True,lambda:False)
        with self.assertRaises(KeyError):other.run('terminal_poll',{'id':ident})
        self.run_tool('terminal_send',{'id':ident,'text':'hello'});end=time.monotonic()+3
        while time.monotonic()<end:
            v=self.run_tool('terminal_poll',{'id':ident})
            if v['exit_code'] is not None and 'GOT=hello' in v['output']:break
            time.sleep(.05)
        self.assertEqual(v['exit_code'],0);self.assertIn('GOT=hello',v['output']);self.assertTrue(any(k=='terminal_output' for k,_ in self.events))
    def test_terminal_cancel_and_timeout(self):
        self.add('terminals',{'wait':{'argv':[sys.executable,'-c','import time;time.sleep(60)'],'max_seconds':10}})
        v=self.run_tool('terminal_start',{'terminal':'wait'});self.assertTrue(v['running']);v=self.run_tool('terminal_cancel',{'id':v['id']});self.assertFalse(v['running'])
    def test_schedule_durable_claim_history_and_revocation(self):
        out=self.root/'count.txt';self.add('scheduled',{'health':{'argv':[sys.executable,'-c',f'from pathlib import Path;p=Path({str(out)!r});p.write_text(p.read_text()+"x" if p.exists() else "x")'],'min_interval':60,'timeout':5}})
        a=self.run_tool('schedule_task',{'operation':'create','task':'health','interval':60});future=time.time()+61
        results=[];ts=[threading.Thread(target=lambda:results.extend(pro.schedule_tick(future))) for _ in range(2)]
        for t in ts:t.start()
        for t in ts:t.join(8)
        self.assertEqual(out.read_text(),'x');self.assertEqual(len(results),1);self.assertEqual(len(pro.schedule_history('owner')),1);self.assertEqual(pro.schedule_history('other'),[])
        # Force due after previous run, verify revoked auth does not launch program.
        with pro.state_db() as db:db.execute('UPDATE schedules SET next=0')
        pro.schedule_tick(authorize=lambda *_:False);self.assertEqual(out.read_text(),'x');self.assertEqual(pro.schedule_status('owner')[0]['state'],'failed')
        self.run_tool('schedule_task',{'operation':'disable','id':a['id']});self.assertEqual(pro.schedule_status('owner')[0]['state'],'disabled')
    def test_lsp_framing_and_scope(self):
        f=self.base/'lsp.py';f.write_text('''import json,sys
r=sys.stdin.buffer;w=sys.stdout.buffer
while True:
 h=r.readline()
 if not h:break
 n=int(h.split(b':')[1]);r.readline();m=json.loads(r.read(n))
 if 'id' not in m:
  if m['method']=='exit':break
  continue
 a={'capabilities':{}} if m['method']=='initialize' else [{'name':'hello','kind':12,'range':{'start':{'line':0,'character':0},'end':{'line':0,'character':5}}}] if m['method']=='textDocument/documentSymbol' else None
 b=json.dumps({'jsonrpc':'2.0','id':m['id'],'result':a}).encode();w.write(f'Content-Length: {len(b)}\\r\\n\\r\\n'.encode()+b);w.flush()
''')
        (self.root/'hello.py').write_text('def hello(): pass\n');self.add('lsp',{'py':{'argv':[sys.executable,str(f)],'language':'python','extensions':['.py']}})
        r=self.run_tool('lsp_query',{'server':'py','path':'hello.py','operation':'symbols'});self.assertEqual(r[0]['name'],'hello')
        with self.assertRaises(PermissionError):self.p.run('lsp_query',{'server':'py','path':'../lsp.py','operation':'symbols'})
    def test_delegate_batch_validates_entire_queue(self):
        called=[];self.p.delegate=lambda a:called.append(a) or {'status':'done'}
        with self.assertRaises(PermissionError):self.p.run('delegate_batch',{'tasks':json.dumps([{'task':'a'},{'task':'bad','path':'..'}])})
        self.assertEqual(called,[])
        r=self.run_tool('delegate_batch',{'tasks':json.dumps([{'task':'a'},{'task':'b','steps':2}])});self.assertEqual(r['completed'],2)
    @unittest.skipUnless(CHROMIUM and __import__('importlib').util.find_spec('playwright'),'Chromium and Playwright required')
    def test_real_browser_cdp(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                b=b'<html><title>Local test</title><body><label>Query<input id="query"></label><button id="button" onclick="document.getElementById(\'result\').textContent=document.getElementById(\'query\').value">Run</button><div id="result">ready</div></body></html>'
                self.send_response(200);self.send_header('Content-Type','text/html');self.end_headers();self.wfile.write(b)
            def log_message(self,*a):pass
        http=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=http.serve_forever,daemon=True).start();self.addCleanup(http.server_close);self.addCleanup(http.shutdown)
        profile=self.base/'browser'
        errors=tempfile.TemporaryFile()
        self.addCleanup(errors.close)
        p=pro.spawn([CHROMIUM,'--headless','--no-first-run','--disable-background-networking',
                     '--remote-debugging-address=127.0.0.1','--remote-debugging-port=0',
                     '--user-data-dir='+str(profile),'about:blank'],self.base,pro.env_for(),
                    stdout=subprocess.DEVNULL,stderr=errors)
        self.addCleanup(pro.stop_process,p)
        marker=profile/'DevToolsActivePort'
        end=time.monotonic()+20
        while p.poll() is None and time.monotonic()<end:
            try:
                port=int(marker.read_text().splitlines()[0])
                if 0<port<65536:break
            except (OSError,ValueError,IndexError):
                pass
            time.sleep(.1)
        else:
            errors.seek(0)
            diagnostic=errors.read(8192).lower()
            reason=next((x for x in (b'sandbox',b'permission denied',b'profile',b'policy') if x in diagnostic),b'unknown')
            self.fail(f'CDP startup failed: exit={p.poll()}, category={reason.decode()}')
        origin='http://127.0.0.1:'+str(http.server_port);self.add('browsers',{'test':{'cdp':f'http://127.0.0.1:{port}','origins':[origin],'vision':True}})
        def browser(op,**kw):return self.run_tool('browser_control',{'browser':'test','operation':op,**kw})
        try: result=browser('navigate',value=origin)
        except Exception as e:
            if 'ERR_BLOCKED_BY_ADMINISTRATOR' in str(e):self.skipTest('Sandbox browser navigation blocked by administrator')
            raise
        self.assertIn('ready',result['text']);browser('fill',selector='#query',value='worked');browser('click',selector='#button');self.assertIn('worked',browser('inspect')['text']);a=browser('screenshot');self.assertTrue(Path(a['artifact']).is_file());self.assertTrue(a['vision'])
        with self.assertRaises(PermissionError):browser('navigate',value='https://example.invalid')

    @unittest.skipUnless(__import__('importlib').util.find_spec('playwright'),'Optional Playwright required')
    def test_browser_adapter(self):
        self.add('browsers',{'test':{'cdp':'http://127.0.0.1:9222','origins':['https://example.test'],'vision':True}})
        pw=MagicMock();page=MagicMock();page.url='https://example.test';page.title.return_value='Test';loc=page.locator.return_value;loc.inner_text.return_value='ready';loc.aria_snapshot.return_value='button';loc.get_attribute.return_value=None
        pw.__enter__.return_value.chromium.connect_over_cdp.return_value.contexts=[MagicMock(pages=[page])]
        page.screenshot.side_effect=lambda path:Path(path).write_bytes(b'test')
        def browser(op,**kw):return self.run_tool('browser_control',{'browser':'test','operation':op,**kw})
        with patch('playwright.sync_api.sync_playwright',return_value=pw):
            self.assertEqual(browser('navigate',value=page.url)['text'],'ready');browser('fill',selector='#query',value='ok');loc.fill.assert_called_with('ok');browser('click',selector='#button');loc.click.assert_called();self.assertTrue(Path(browser('screenshot')['artifact']).exists())
            with self.assertRaises(PermissionError):browser('navigate',value='https://example.invalid')
            loc.get_attribute.return_value='password'
            with self.assertRaises(PermissionError):browser('fill',selector='#password',value='no')
    def test_computer_adapter_and_confirmation(self):
        self.add('computer',{'enabled':True,'vision':False});pg=MagicMock();pg.onScreen.return_value=True;pg.screenshot.return_value.save.side_effect=lambda p:Path(p).write_bytes(b'test')
        with patch.dict(sys.modules,{'pyautogui':pg}):
            self.assertTrue(Path(self.run_tool('computer_use',{'operation':'screenshot'})['artifact']).exists());self.run_tool('computer_use',{'operation':'click','x':10,'y':20});pg.click.assert_called_with(10,20)
            self.p.approve=lambda *a:False
            with self.assertRaises(PermissionError):self.p.run('computer_use',{'operation':'click','x':10,'y':20})

if __name__=='__main__':unittest.main()

