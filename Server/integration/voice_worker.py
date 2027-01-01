"""Qwen3-TTS VoiceDesign resident worker, launched by the existing TTS interpreter.
Only local CPU snapshots; existing one-shot worker remains the default.
"""
import contextlib,json,os,sys,time
from pathlib import Path

def serve(source=sys.stdin,sink=sys.stdout):
    model=None;loaded=None
    for line in source:
        try:
            with contextlib.redirect_stdout(sys.stderr):
                spec=json.loads(Path(json.loads(line)['spec']).read_text(encoding='utf-8'));out=Path(spec['out']);path=Path(spec['model']).resolve();warm=loaded==path;started=time.monotonic()
                import torch,soundfile as sf
                if not warm:
                    from qwen_tts import Qwen3TTSModel
                    torch.set_num_threads(max(1,min(32,int(os.environ.get('RKT_TTS_CPU_THREADS','4')))))
                    model=None;loaded=None
                    model=Qwen3TTSModel.from_pretrained(str(path),device_map='cpu',dtype=torch.float32,attn_implementation='eager',local_files_only=True);loaded=path
                load_seconds=time.monotonic()-started;started=time.monotonic()
                if len(spec['lines'])!=1 or spec['lines'][0]['id']!='speech':raise ValueError('Expected single speech line')
                torch.manual_seed(int(spec.get('seed',42)))
                wavs,sr=model.generate_voice_design(text=spec['lines'][0]['text'],language='Auto',instruct=spec['instruct'])
                target=out/'speech.wav';tmp=out/'speech.tmp.wav';sf.write(str(tmp),wavs[0],sr);tmp.replace(target)
                result={'state':'done','warm':warm,'load_seconds':round(load_seconds,3),'generation_seconds':round(time.monotonic()-started,3)}
                (out/'status.json').write_text(json.dumps(result),encoding='utf-8')
        except Exception as e:result={'state':'failed','error':str(e)[:1000]}
        sink.write(json.dumps(result,ensure_ascii=False)+'\n');sink.flush()
if __name__=='__main__':serve()
