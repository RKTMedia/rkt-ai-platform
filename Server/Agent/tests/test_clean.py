"""Clean release regression tests. No network or GPU needed."""
import asyncio, json, os, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock
from rkt_agent.config import ROOT,load
from rkt_agent.media import Media
from rkt_agent.qwen_image import specification
from rkt_agent.wan import graph
from rkt_agent.webui import authorize, media_call, kb_search
from rkt_agent.session import Session

class CleanRelease(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name)
        self.c=load(); self.c['media']['allow_research_models']=True
    def tearDown(self): self.tmp.cleanup()
    def test_all_qwen_routes(self):
        c=self.c; m=Media(c)
        for mode,steps in [('quality',25),('fast',8)]:
            for op in ('create','edit'):
                args=dict(prompt='Test',negative='bad',width=768,height=1024,seed=3,prefix='test')
                if op=='edit':args['reference']='owned.png'
                g=m.load_workflow(c['media'][mode][op],args)
                self.assertEqual(g['1']['inputs']['unet_name'],c['media']['qwen']['turbo' if mode=='fast' else 'quality'])
                self.assertEqual(g['2']['inputs']['clip_name'],c['media']['qwen']['encoder'])
                self.assertEqual(g['6']['inputs']['steps'],steps)
                self.assertEqual(g['4']['inputs']['prompt'],'Test')
                self.assertEqual(g['5']['inputs']['width'],768)
                if op=='edit':self.assertEqual(g['9']['inputs']['image'],'owned.png');self.assertEqual(g['4']['inputs']['images.image_1'],['9',0])
                else:self.assertNotIn('9',g)
    def test_qwen_license(self):
        self.c['media']['allow_research_models']=False
        with self.assertRaises(PermissionError):Media(self.c).load_workflow('qwen-fast-create',{})
    def test_validate_missing_model(self):
        g=Media(self.c).load_workflow('qwen-quality-create',{})
        obj={n['class_type']:{} for n in g.values()};obj['UNETLoader']={'input':{'required':{'unet_name':[['wrong.safetensors']]}}}
        with patch.object(Media,'api',return_value=obj):
            with self.assertRaisesRegex(RuntimeError,'model or option not installed'):Media(self.c).validate(g)
    def test_quality_wan_no_fast_lora(self):
        for ref in (None,'reference.png'):
            fast=graph('x','',576,1024,81,1,'rkt',ref,False)
            quality=graph('x','',576,1024,81,1,'rkt',ref,True)
            self.assertEqual(fast['11']['inputs']['steps'],4)
            self.assertEqual(quality['11']['inputs']['steps'],20)
            self.assertNotIn('LoraLoaderModelOnly',{n['class_type'] for n in quality.values()})
            self.assertEqual(quality['5']['inputs']['model'],['1',0])
            self.assertEqual(quality['12']['inputs']['start_at_step'],10)
    def test_gpu_guard_waits_without_unload(self):
        media=Media(self.c)
        with patch.object(media,'idle',side_effect=[False,True]),patch('rkt_agent.media.get_json',side_effect=[{'models':[{'name':'active'}]},{'models':[]}]) as get,patch('rkt_agent.media.time.sleep'):
            media.guard();self.assertEqual(get.call_count,2)
            self.assertTrue(all(call.args[0].endswith('/api/ps') for call in get.call_args_list))
    def test_webui_authorization(self):
        with self.assertRaises(PermissionError):authorize(self.c,{'id':'a'})
        self.c['webui'].update(enabled=True,allowed_user_ids=['a'])
        self.assertEqual(authorize(self.c,{'id':'a'}),'a')
        with self.assertRaises(PermissionError):authorize(self.c,{'id':'b'})
    def test_webui_media_route(self):
        self.c['webui'].update(enabled=True,allowed_user_ids=['a'],workspace_root=str(self.root))
        with patch('rkt_agent.webui.load',return_value=self.c),patch('rkt_agent.media.Media.run',return_value={'files':[]}) as run,patch('rkt_agent.webui.publish',new_callable=AsyncMock,return_value='private link'):
            result=asyncio.run(media_call('fast','create',{'prompt':'x'}, {'id':'a'}))
            self.assertEqual(result,'private link');self.assertEqual(run.call_args.args[0:2],('fast','create'))
    def test_webui_coder_wrapper(self):
        import owui_tool
        with patch('rkt_agent.webui.task',new_callable=AsyncMock,return_value='done') as run:
            self.assertEqual(asyncio.run(owui_tool.Tools().run_coding_agent('x',__user__={'id':'a'})),'done')
            self.assertEqual(run.call_args.args[:2],('professional','x'))
    def test_existing_factory_names_use_core(self):
        import t2v,i2v
        from rkt_agent import wan
        self.assertIs(t2v.workflow,wan.t2v_graph);self.assertIs(i2v.workflow,wan.i2v_graph)
    def test_config_error(self):
        with self.assertRaises(FileNotFoundError):load(self.root/'doesnotexist.json')
    def test_launch_from_another_directory(self):
        proc=subprocess.run([sys.executable,str(ROOT/'rktagent.py'),'--version'],cwd=self.root,capture_output=True,text=True,timeout=10)
        self.assertEqual(proc.returncode,0,proc.stderr);self.assertEqual(proc.stdout.strip(),(ROOT/'VERSION').read_text().strip())
    def test_no_old_distribution(self):
        for name in ('legacy','rkt_chat.py','Start-RktChat.cmd','Start-RktChat.ps1','workflows/sdxl-create.json','system_prompt.md','docs/INVENTORY.md'):
            self.assertFalse((ROOT/name).exists(),name)
        preset=json.loads((ROOT/'config/default.json').read_text(encoding='utf-8'))
        self.assertEqual(preset['backend']['model'],'atomicchat')
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{},clear=True):
            config=Path(tmp)/'override.json'
            config.write_text('{}')
            self.assertEqual(load(config)['backend']['model'],preset['backend']['model'])
            os.environ['RKT_AGENT_MODEL']='test-override'
            self.assertEqual(load(config)['backend']['model'],'test-override')

if __name__=='__main__':unittest.main()
