"""Opt-in resident CPU voice worker; serialized request protocol, no automatic replay."""
import atexit,json,os,queue,subprocess,threading,time,re
from pathlib import Path

LOCK=threading.RLock()
WORKER=None
KEY=None
LAST_USED=0

def close_all():
    global WORKER,KEY
    with LOCK:
        if WORKER is not None:WORKER.close()
        WORKER=KEY=None
atexit.register(close_all)

def close_idle(seconds):
    if LOCK.acquire(blocking=False):
        try:
            if WORKER is not None and time.monotonic()-LAST_USED>=seconds:
                close_all()
        finally:
            LOCK.release()

class Worker:
    def __init__(self,argv,env,log):
        self.log=open(log,'ab');self.messages=queue.Queue();self.closed=False
        try:self.process=subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=self.log,text=True,encoding='utf-8',bufsize=1,env=env,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        except BaseException:self.log.close();raise
        self.reader=threading.Thread(target=self.read,daemon=True);self.reader.start()
    def read(self):
        try:
            for line in self.process.stdout:
                self.messages.put(json.loads(line))
        except (ValueError,OSError) as e:self.messages.put({'error':'Invalid worker protocol: '+str(e)})
        finally:self.messages.put({'error':'Worker disconnected'})
    def call(self,spec,timeout):
        if self.process.poll() is not None:raise RuntimeError('Voice worker exited')
        self.process.stdin.write(json.dumps({'spec':str(spec)},ensure_ascii=False)+'\n');self.process.stdin.flush()
        try:r=self.messages.get(timeout=timeout)
        except queue.Empty:raise TimeoutError('Voice worker timed out; operation not replayed') from None
        if not isinstance(r,dict) or r.get('state')!='done':raise RuntimeError(str(r.get('error','Voice worker failed')) if isinstance(r,dict) else 'Invalid response')
        return r
    def close(self):
        if self.closed:return
        self.closed=True
        try:
            if self.process.poll() is None:
                try:self.process.stdin.close();self.process.wait(5)
                except (OSError,subprocess.TimeoutExpired):self.process.kill();self.process.wait(5)
        finally:
            if self.process.stdin and not self.process.stdin.closed:self.process.stdin.close()
            self.reader.join(1);self.process.stdout.close();self.log.close()

def speech(c,spec,env,notify):
    global WORKER,KEY,LAST_USED
    if c['media'].get('tts_device','cpu')!='cpu':raise ValueError('Persistent voice worker supports CPU only; GPU uses existing managed one-shot worker')
    script=Path(__file__).with_name('voice_worker.py');model=json.loads(Path(spec).read_text(encoding='utf-8'))['model'];argv=[c['paths']['tts_python'],'-u',str(script)]
    key=(tuple(argv),model,int(c['media'].get('tts_cpu_threads',4)))
    with LOCK:
        if KEY!=key or WORKER is None or WORKER.process.poll() is not None:
            close_all();env={k:v for k,v in env.items() if not re.search(r'(TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY|CREDENTIAL)',k,re.I)};env=dict(env,RKT_TTS_CPU_THREADS=str(key[-1]),CUDA_VISIBLE_DEVICES='');WORKER=Worker(argv,env,Path(spec).parent/'resident-worker.log');KEY=key
        try:
            result=WORKER.call(spec,1800);notify('Voice worker: '+('warm' if result.get('warm') else 'cold')+' · '+str(result.get('generation_seconds'))+' s');return result
        except BaseException:close_all();raise
        finally:LAST_USED=time.monotonic()
