import tempfile
import unittest
from pathlib import Path
from rkt_control.qt_monitor import generation_stats, metric_values, service_rows, process_kind, tail_log

class TestQtMonitor(unittest.TestCase):
    def test_missing_and_multi_gpu(self):
        self.assertEqual(metric_values({}),[None]*5)
        d={'gpu':[{'utilization':'15'},{'utilization':'92','used_mib':'2048','total_mib':'4096'}]}
        self.assertEqual(metric_values(d,1)[2:4],[92.0,50.0])
    def test_telemetry_deduplicates(self):
        sample=lambda model,at,speed:{'generation':{'last':{'model':model,'at':at,'tokens_per_second':speed,'prompt_tokens_per_second':100,'queue_seconds':1,'load_seconds':2,'prompt_seconds':3,'first_token_seconds':.4,'generation_seconds':4,'reasoning_tokens':5,'cached_prompt_tokens':6,'outcome':'success'}}}
        rows=generation_stats([sample('a',1,20),sample('a',1,20),sample('a',2,40),sample('b',3,50),{}])
        self.assertEqual(rows[0][1][5],'100.0');self.assertEqual(rows[0][1][1],2);self.assertEqual(rows[1][1][1],1)
    def test_generation_resource_brief(self):
        g={'model':'a','at':1,'active_sessions':2,
           'resource_start':{'cpu_percent':20,'ram_used_mib':8000,'gpu':[{'utilization_percent':10,'used_mib':4000}]},
           'resource_end':{'cpu_percent':30,'ram_used_mib':8100,'gpu':[{'utilization_percent':40,'used_mib':4200}],'kv_cache_bytes':1048576}}
        result=generation_stats([{'generation':{'last':g}}])[0][1][-2]
        self.assertIn('CPU 20.0%→30.0%',result);self.assertIn('RAM 8000 МиБ→8100 МиБ',result)
        self.assertIn('GPU 10.0%→40.0%',result);self.assertIn('VRAM 4000 МиБ→4200 МиБ',result)
        self.assertIn('KV 1 МиБ',result);self.assertIn('сессий 2',result)
    def test_telemetry_counts_failed_requests(self):
        rows=generation_stats([{'generation':{'last':{'model':'a','at':1,'outcome':'error','error_type':'TimeoutError'}}}])
        self.assertEqual(rows[0][1][-1],1)
    def test_health(self):
        r=service_rows({'llm':{'ok':False,'error':'connection refused'},'media_enabled':False})
        self.assertEqual(r[1][1][1:3],['Недоступен','connection refused']);self.assertEqual(r[2][1][1],'Отключён')
    def test_process_classification(self):
        self.assertEqual(process_kind('python.exe',['python.exe','-m','rkt_control.service']),'RKT API')
        self.assertEqual(process_kind('python.exe',['python.exe',r'%PROGRAMDATA%\RKT AI\ComfyUI\main.py']),'ComfyUI')
        self.assertEqual(process_kind('ollama.exe',[]),'Ollama');self.assertIsNone(process_kind('python.exe',['ordinary.py']))
    def test_log(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);(root/'runtime').mkdir();p=root/'runtime/service.err.log';p.write_text('проверка\nошибка',encoding='utf-8');self.assertEqual(tail_log(root,p.name),'проверка\nошибка')
            p.write_bytes('проверка\r\nошибка\rфинал'.encode('utf-8'));self.assertEqual(tail_log(root,p.name),'проверка\nошибка\nфинал')
            p.write_text('строка\nвторая',encoding='utf-16');self.assertEqual(tail_log(root,p.name),'строка\nвторая')
            p.write_text('a\n'*2000+'marker');self.assertIn('marker',tail_log(root,p.name,100));self.assertIn('Показан конец',tail_log(root,p.name,100))
            with self.assertRaises(ValueError):tail_log(root,'../secrets')
