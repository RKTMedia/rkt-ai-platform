"""Apply a verified staged client update after the current GUI exits."""
import argparse,json,os,subprocess,sys,time,shutil
from pathlib import Path
from . import settings
from .instance import acquire
from .upgrade_engine import update

def main():
    parser=argparse.ArgumentParser();parser.add_argument('stage',type=Path);args=parser.parse_args();target=Path(__file__).resolve().parents[1];stage=args.stage.resolve(strict=True)
    if stage.parent!=(settings.ROOT/'updates').resolve():raise ValueError('Unexpected update directory')
    lock=None;deadline=time.monotonic()+60
    while time.monotonic()<deadline:
        try:lock=acquire(settings.ROOT);break
        except RuntimeError:time.sleep(.25)
    if lock is None:
        (settings.ROOT/'update-result.json').write_text(json.dumps({'applied':False,'error':'Клиент не завершился'},ensure_ascii=False),encoding='utf-8');return 2
    report=settings.ROOT/'update-result.json'
    try:
        result=update('Client',target,True,stage)
    except Exception as e:result={'applied':False,'error':str(e)}
    finally:lock.close()
    report.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    if (target/'.rkt-transaction').exists():
        return 3
    if result.get('applied'):
        shutil.rmtree(stage,ignore_errors=True)
    subprocess.Popen([sys.executable,'-m','rkt_client.gui'],cwd=target,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    return 0 if result.get('applied') else 1
if __name__=='__main__':raise SystemExit(main())
