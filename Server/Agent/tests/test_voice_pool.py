import json,sys,tempfile,unittest
from pathlib import Path
from rkt_agent.voice_pool import Worker

class VoicePoolTests(unittest.TestCase):
    def test_worker_stays_alive_and_reports_protocol_error(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder);script=p/'worker.py';script.write_text('import sys,json\nn=0\nfor line in sys.stdin:\n n+=1\n d=json.loads(line)\n print(json.dumps({"state":"done","warm":n>1,"generation_seconds":0.01} if d["spec"]!="fail" else {"state":"failed","error":"failed"}),flush=True)\n');import os
            w=Worker([sys.executable,'-u',str(script)],os.environ.copy(),p/'log');pid=w.process.pid
            try:
                self.assertFalse(w.call('first',2)['warm']);self.assertTrue(w.call('second',2)['warm']);self.assertEqual(w.process.pid,pid)
                with self.assertRaises(RuntimeError):w.call('fail',2)
            finally:w.close()
            self.assertIsNotNone(w.process.poll())
    def test_voice_design_reuses_model_and_writes_wave(self):
        from rkt_agent.voice_worker import serve
        from unittest.mock import patch,Mock
        import io,types,wave
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);model=root/'snapshot';model.mkdir();specs=[]
            for i in range(2):
                out=root/str(i);out.mkdir();p=out/'spec.json';p.write_text(json.dumps({'model':str(model),'out':str(out),'instruct':'voice','lines':[{'id':'speech','text':'hello'}]}));specs.append(p)
            torch=types.ModuleType('torch');torch.set_num_threads=Mock();torch.manual_seed=Mock();torch.float32='float32'
            tts=types.ModuleType('qwen_tts');tts.Qwen3TTSModel=Mock();tts.Qwen3TTSModel.from_pretrained.return_value.generate_voice_design.return_value=([[0,1]],24000)
            sf=types.ModuleType('soundfile')
            def write(path,wav,sr):
                with wave.open(path,'wb') as f:f.setnchannels(1);f.setsampwidth(2);f.setframerate(sr);f.writeframes(b'\x00\x00'*100)
            sf.write=write;sink=io.StringIO()
            with patch.dict(sys.modules,{'torch':torch,'qwen_tts':tts,'soundfile':sf}):serve(io.StringIO(''.join(json.dumps({'spec':str(p)})+'\n' for p in specs)),sink)
            result=[json.loads(line) for line in sink.getvalue().splitlines()];self.assertEqual([x['warm'] for x in result],[False,True]);tts.Qwen3TTSModel.from_pretrained.assert_called_once();self.assertTrue(all((p.parent/'speech.wav').stat().st_size>44 for p in specs))
