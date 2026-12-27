"""Operator CLI: inspect config/schedules; run host scheduler, not callable as an agent tool."""
import argparse,json,time,sys
from pathlib import Path
from .pro_tools import config_path,state_db,schedule_tick,configuration,clean

def main():
    p=argparse.ArgumentParser();sub=p.add_subparsers(dest='command',required=True)
    sub.add_parser('config');sub.add_parser('list');sub.add_parser('tick');sub.add_parser('worker')
    recover=sub.add_parser('recover');recover.add_argument('id');recover.add_argument('--confirmed-inspected',action='store_true',required=True)
    a=p.parse_args()
    if a.command=='config':
        target=config_path();target.parent.mkdir(parents=True,exist_ok=True)
        if not target.exists():
            with target.open('x',encoding='utf-8') as f:json.dump({'projects':[]},f,indent=2)
        print(target);return
    if a.command=='list':
        with state_db() as db:print(json.dumps([dict(x) for x in db.execute('SELECT * FROM schedules ORDER BY next')],ensure_ascii=False,indent=2));return
    if a.command=='recover':
        with state_db() as db:
            row=db.execute("SELECT * FROM schedules WHERE id=? AND state='running'",(a.id,)).fetchone()
            if not row:raise ValueError('Unknown interrupted running schedule')
            # Keep disabled after operator has verified worker no longer active and inspected external effects.
            db.execute("UPDATE schedules SET state='disabled',updated=?,result=? WHERE id=?",(time.time(),'Operator inspected interrupted execution',a.id));return
    if a.command=='tick':print(json.dumps(schedule_tick(),ensure_ascii=False));return
    try:
        while True:
            for row in schedule_tick():print(time.strftime('%Y-%m-%d %H:%M:%S'),clean(json.dumps(row,ensure_ascii=False)),flush=True)
            time.sleep(10)
    except KeyboardInterrupt:return

if __name__=='__main__':main()
