import json, tempfile, threading, unittest
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from unittest.mock import Mock,patch
from rkt_client.api import Api
from rkt_client.local import LocalTools

class ClientTests(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.work=self.root/'project';self.work.mkdir()
    def tearDown(self):self.tmp.cleanup()
    def test_https_required(self):
        self.assertEqual(Api('example.invalid','x').base,'https://example.invalid');self.assertRaises(ValueError,Api,'http://203.0.113.10','x');self.assertRaises(ValueError,Api,'https://example.invalid//host/foo','x')
    def test_workspace_file_roundtrip(self):
        t=LocalTools(self.work,'workspace',lambda *_:False);self.assertIn('Written',t.run('write_file',{'path':'x.txt','content':'original'}));self.assertEqual(t.run('read_file',{'path':'x.txt'}),'original');t.run('replace_text',{'path':'x.txt','old':'original','new':'new'});self.assertEqual((self.work/'x.txt').read_text(),'new');self.assertIn('x.txt',t.run('search_files',{'query':'new'}))
    def test_boundaries(self):
        t=LocalTools(self.work,'workspace',lambda *_:False);(self.root/'outside').write_text('x');self.assertRaises(PermissionError,t.run,'read_file',{'path':'../outside'});self.assertRaises(PermissionError,t.run,'write_file',{'path':'.env','content':'secret'});self.assertRaises(PermissionError,t.run,'generate_image',{});self.assertRaises(ValueError,t.run,'run_powershell',{'command':'echo hi','extra':'x'})
    def test_readonly_and_confirmation(self):
        t=LocalTools(self.work,'readonly',lambda *_:True);self.assertRaises(PermissionError,t.run,'write_file',{'path':'x','content':'a'});self.assertRaises(PermissionError,t.run,'run_powershell',{'command':'x'});approve=Mock(return_value=False);t=LocalTools(self.work,'confirm',approve);self.assertRaises(PermissionError,t.run,'write_file',{'path':'x','content':'a'});approve.assert_called_once();self.assertFalse((self.work/'x').exists())
    def test_full_permissions_use_authorization_without_operator_confirmation(self):
        authorize=Mock(return_value=True);t=LocalTools(self.work,'full',authorize)
        self.assertIn('Written',t.run('write_file',{'path':'x','content':'automatic'}))
        authorize.assert_called_once()
        self.assertEqual((self.work/'x').read_text(),'automatic')
    def test_shell_requires_exact_approval(self):
        approve=Mock(return_value=False);t=LocalTools(self.work,'workspace',approve)
        command='Get-Date; Get-Service'
        with patch('rkt_client.local.run_process') as run:self.assertRaises(PermissionError,t.run,'run_powershell',{'command':command});run.assert_not_called()
        self.assertIn(command,approve.call_args.args[1])
    def test_http_api_loopback(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*a):pass
            def do_GET(self):
                b=json.dumps({'authorization':self.headers.get('Authorization')}).encode();self.send_response(200);self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
        s=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=s.serve_forever,daemon=True).start()
        try:self.assertEqual(Api(f'http://127.0.0.1:{s.server_port}','token').call('/desktop/v1/status')['authorization'],'Bearer token')
        finally:s.shutdown();s.server_close()
