"""Operator API on the compute host. TLS validates the configured certificate and hostname."""
import json
import argparse
import ssl
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def api(root, route, body=None, *, key=None, timeout=15):
    root = Path(root)
    config = json.loads((root / 'config.json').read_text(encoding='utf-8-sig'))
    origin = config.get('local_api_url') or f"http://127.0.0.1:{config.get('port', 18765)}"
    address = urlsplit(origin)
    if (address.scheme not in ('http', 'https') or not address.hostname or address.username
            or address.password or address.path not in ('', '/') or address.query or address.fragment):
        raise ValueError('Invalid configured local API origin')
    if address.scheme == 'http' and address.hostname not in ('127.0.0.1','localhost','::1'):
        raise ValueError('Remote transport requires HTTPS')
    context = ssl.create_default_context()
    cert = (config.get('tls') or {}).get('cert')
    if cert:
        context.load_verify_locations(cafile=str(root / cert))
    token = (root / 'runtime' / 'api.token').read_text(encoding='ascii').strip()
    headers={'Authorization': 'Bearer '+token, 'Content-Type': 'application/json'}
    if key is not None:
        headers['Idempotency-Key']=key
    request = Request(origin.rstrip('/') + route, data=None if body is None else json.dumps(body).encode(), headers=headers)
    with build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(context=context)).open(request, timeout=timeout) as result:
        return json.load(result)


def agent_smoke(root, timeout=300):
    """Exercise the real queue and Main Agent through the local operator API."""
    started=time.monotonic()
    initial=api(root,'/v1/status')
    if not isinstance(initial.get('llm'),dict) or not initial['llm'].get('ok'):
        raise RuntimeError('Main backend is not healthy')
    marker='RKT_AGENT_API_SMOKE_OK'
    key='agent-smoke:'+uuid.uuid4().hex
    job=api(root,'/v1/jobs',{'operation':'agent','mode':'professional','priority':-5,
        'params':{'task':'This is a read-only API acceptance probe. Do not call tools, read or write files, or use the network. Reply with exactly '+marker+'.',
                  'permissions':'readonly'}},key=key)
    ident=job.get('id')
    if not isinstance(ident,str) or len(ident)!=32 or any(ch not in '0123456789abcdef' for ch in ident):
        raise RuntimeError('The API did not return a valid job ID')
    deadline=started+max(30,min(1800,int(timeout)))
    terminal={'done','failed','cancelled','interrupted'}
    while time.monotonic()<deadline:
        job=api(root,'/v1/jobs/'+ident,timeout=15)
        if job.get('state') in terminal:
            break
        time.sleep(1)
    else:
        try:
            api(root,'/v1/jobs/'+ident+'/cancel',{},timeout=15)
        except Exception:
            pass
        raise TimeoutError('Agent API smoke timed out; cancellation was requested for job '+ident)
    result=job.get('result') if isinstance(job.get('result'),dict) else {}
    answer=result.get('answer','')
    verified=job.get('state')=='done' and isinstance(answer,str) and marker in answer
    final=api(root,'/v1/status')
    lifecycle=final.get('lifecycle') if isinstance(final.get('lifecycle'),dict) else {}
    supervisor=api(root,'/v1/supervisor')
    report={'api_authenticated':True,'backend_ok':bool(final.get('llm',{}).get('ok')),
            'supervisor_enabled':bool(supervisor.get('enabled')),'supervisor_model':supervisor.get('model',''),
            'job_id':ident,'job_state':job.get('state'),'answer_verified':verified,
            'job_error':str(job.get('error') or '')[:800],
            'elapsed_seconds':round(time.monotonic()-started,2),
            'active_jobs':lifecycle.get('active_jobs'),'queued_jobs':lifecycle.get('queued')}
    if not report['backend_ok'] or not verified:
        raise RuntimeError(json.dumps(report,ensure_ascii=False))
    return report


def agent_cancel_smoke(root, timeout=180):
    """Exercise cooperative cancellation without touching a user project."""
    started=time.monotonic()
    initial=api(root,'/v1/status')
    lifecycle=initial.get('lifecycle') if isinstance(initial.get('lifecycle'),dict) else {}
    if not isinstance(initial.get('llm'),dict) or not initial['llm'].get('ok'):
        raise RuntimeError('Main backend is not healthy')
    if lifecycle.get('active_jobs',0) or lifecycle.get('queued',0):
        raise RuntimeError('Compute queue is busy; cancellation probe was not submitted')
    key='agent-cancel-smoke:'+uuid.uuid4().hex
    job=api(root,'/v1/jobs',{'operation':'agent','mode':'professional','priority':-5,
        'params':{'task':'This is a disposable cooperative-cancellation API probe. Do not call tools, inspect or change files, use the network, or create outputs. Continue generating a long numbered list until the runtime stops this task.','permissions':'readonly'}},key=key)
    ident=job.get('id')
    if not isinstance(ident,str) or len(ident)!=32 or any(ch not in '0123456789abcdef' for ch in ident):
        raise RuntimeError('The API did not return a valid cancellation-probe job ID')
    cancelled=api(root,'/v1/jobs/'+ident+'/cancel',{},timeout=15)
    deadline=started+max(30,min(1800,int(timeout)))
    terminal={'done','failed','cancelled','interrupted'}
    while time.monotonic()<deadline:
        job=api(root,'/v1/jobs/'+ident,timeout=15)
        if job.get('state') in terminal:
            break
        time.sleep(1)
    else:
        raise TimeoutError('Agent cancellation probe did not reach a terminal state: '+ident)
    final=api(root,'/v1/status')
    lifecycle=final.get('lifecycle') if isinstance(final.get('lifecycle'),dict) else {}
    report={'api_authenticated':True,'backend_ok':bool(final.get('llm',{}).get('ok')),
            'job_id':ident,'cancel_api_state':cancelled.get('state'),'job_state':job.get('state'),
            'active_jobs':lifecycle.get('active_jobs'),'queued_jobs':lifecycle.get('queued'),
            'elapsed_seconds':round(time.monotonic()-started,2)}
    if (not report['backend_ok'] or report['job_state']!='cancelled'
            or report['active_jobs'] or report['queued_jobs']):
        raise RuntimeError(json.dumps(report,ensure_ascii=False))
    return report


def _cancel_jobs(root, identifiers):
    for ident in identifiers:
        try:
            api(root,'/v1/jobs/'+ident+'/cancel',{},timeout=15)
        except Exception:
            pass


def agent_concurrency_smoke(root, timeout=300):
    """Submit two isolated readonly tasks and verify independent results/queue drain."""
    started=time.monotonic()
    initial=api(root,'/v1/status')
    lifecycle=initial.get('lifecycle') if isinstance(initial.get('lifecycle'),dict) else {}
    if not isinstance(initial.get('llm'),dict) or not initial['llm'].get('ok'):
        raise RuntimeError('Main backend is not healthy')
    if lifecycle.get('active_jobs',0) or lifecycle.get('queued',0):
        raise RuntimeError('Compute queue is busy; concurrency probe was not submitted')
    markers=('RKT_AGENT_CONCURRENCY_A_OK','RKT_AGENT_CONCURRENCY_B_OK')
    jobs={}
    try:
        for marker in markers:
            key='agent-concurrency-smoke:'+uuid.uuid4().hex
            job=api(root,'/v1/jobs',{'operation':'agent','mode':'professional','priority':-5,
                'params':{'task':'This is one of two isolated readonly API probes. Do not call tools, inspect or change files, or use the network. Reply exactly with '+marker+'.','permissions':'readonly'}},key=key)
            ident=job.get('id')
            if not isinstance(ident,str) or len(ident)!=32 or any(ch not in '0123456789abcdef' for ch in ident):
                raise RuntimeError('The API did not return a valid concurrency-probe job ID')
            jobs[ident]=marker
    except Exception:
        _cancel_jobs(root,jobs)
        raise
    deadline=started+max(30,min(1800,int(timeout)))
    terminal={'done','failed','cancelled','interrupted'}
    states={};max_active=0
    while time.monotonic()<deadline:
        for ident in jobs:
            states[ident]=api(root,'/v1/jobs/'+ident,timeout=15)
        current=api(root,'/v1/status')
        current_lifecycle=current.get('lifecycle') if isinstance(current.get('lifecycle'),dict) else {}
        max_active=max(max_active,int(current_lifecycle.get('active_jobs') or 0))
        if all(states[ident].get('state') in terminal for ident in jobs):
            break
        time.sleep(1)
    else:
        _cancel_jobs(root,jobs)
        raise TimeoutError('Agent concurrency probe timed out; jobs='+','.join(jobs))
    final=api(root,'/v1/status')
    lifecycle=final.get('lifecycle') if isinstance(final.get('lifecycle'),dict) else {}
    checks=[]
    for ident,marker in jobs.items():
        result=states[ident].get('result') if isinstance(states[ident].get('result'),dict) else {}
        answer=result.get('answer','')
        other=next(value for value in markers if value!=marker)
        verified=(states[ident].get('state')=='done' and isinstance(answer,str)
                  and marker in answer and other not in answer)
        checks.append({'job_id':ident,'state':states[ident].get('state'),'answer_verified':verified})
    report={'api_authenticated':True,'backend_ok':bool(final.get('llm',{}).get('ok')),
            'jobs':checks,'max_active_jobs_observed':max_active,
            'active_jobs':lifecycle.get('active_jobs'),'queued_jobs':lifecycle.get('queued'),
            'elapsed_seconds':round(time.monotonic()-started,2)}
    if (not report['backend_ok'] or not all(item['answer_verified'] for item in checks)
            or report['active_jobs'] or report['queued_jobs']):
        raise RuntimeError(json.dumps(report,ensure_ascii=False))
    return report


def agent_batch_smoke(root, count=6, timeout=900):
    """Exercise queueing and result isolation with a bounded readonly batch."""
    count=int(count)
    if not 2 <= count <= 12:
        raise ValueError('Batch count must be between 2 and 12')
    started=time.monotonic()
    initial=api(root,'/v1/status')
    lifecycle=initial.get('lifecycle') if isinstance(initial.get('lifecycle'),dict) else {}
    if not isinstance(initial.get('llm'),dict) or not initial['llm'].get('ok'):
        raise RuntimeError('Main backend is not healthy')
    if lifecycle.get('active_jobs',0) or lifecycle.get('queued',0):
        raise RuntimeError('Compute queue is busy; batch probe was not submitted')
    batch_tag=uuid.uuid4().hex[:8].upper()
    markers=tuple(f'RKT_AGENT_BATCH_{batch_tag}_{index:02d}_OK' for index in range(1,count+1))
    jobs={}
    try:
        for marker in markers:
            key='agent-batch-smoke:'+uuid.uuid4().hex
            job=api(root,'/v1/jobs',{'operation':'agent','mode':'professional','priority':-5,
                'params':{'task':'This is one of a bounded set of isolated readonly API probes. Do not call tools, inspect or change files, use the network, or create outputs. Reply exactly with '+marker+'.','permissions':'readonly'}},key=key)
            ident=job.get('id')
            if not isinstance(ident,str) or len(ident)!=32 or any(ch not in '0123456789abcdef' for ch in ident):
                raise RuntimeError('The API did not return a valid batch-probe job ID')
            jobs[ident]=marker
    except Exception:
        _cancel_jobs(root,jobs)
        raise
    deadline=started+max(30,min(1800,int(timeout)))
    terminal={'done','failed','cancelled','interrupted'}
    states={};max_active=0;max_queued=0
    try:
        while time.monotonic()<deadline:
            for ident in jobs:
                states[ident]=api(root,'/v1/jobs/'+ident,timeout=15)
            current=api(root,'/v1/status')
            current_lifecycle=current.get('lifecycle') if isinstance(current.get('lifecycle'),dict) else {}
            max_active=max(max_active,int(current_lifecycle.get('active_jobs') or 0))
            max_queued=max(max_queued,int(current_lifecycle.get('queued') or 0))
            if all(states[ident].get('state') in terminal for ident in jobs):
                break
            time.sleep(1)
        else:
            raise TimeoutError('Agent API batch timed out; cancellation was requested for '+str(len(jobs))+' jobs')
    except Exception:
        _cancel_jobs(root,[ident for ident in jobs if states.get(ident,{}).get('state') not in terminal])
        raise
    final=api(root,'/v1/status')
    lifecycle=final.get('lifecycle') if isinstance(final.get('lifecycle'),dict) else {}
    checks=[]
    for ident,marker in jobs.items():
        result=states[ident].get('result') if isinstance(states[ident].get('result'),dict) else {}
        answer=result.get('answer','')
        leaked=[other for other in markers if other!=marker and isinstance(answer,str) and other in answer]
        verified=(states[ident].get('state')=='done' and isinstance(answer,str) and marker in answer and not leaked)
        checks.append({'job_id':ident,'state':states[ident].get('state'),'answer_verified':verified,
                       'cross_job_markers':len(leaked)})
    report={'api_authenticated':True,'backend_ok':bool(final.get('llm',{}).get('ok')),
            'requested_jobs':count,'jobs':checks,'max_active_jobs_observed':max_active,
            'max_queued_jobs_observed':max_queued,'active_jobs':lifecycle.get('active_jobs'),
            'queued_jobs':lifecycle.get('queued'),'elapsed_seconds':round(time.monotonic()-started,2)}
    if (not report['backend_ok'] or not all(item['answer_verified'] for item in checks)
            or report['active_jobs'] or report['queued_jobs']):
        raise RuntimeError(json.dumps(report,ensure_ascii=False))
    return report


def _main():
    parser=argparse.ArgumentParser(description='Local operator API checks for a Server installation.')
    parser.add_argument('root',type=Path,help='Server installation root on this compute host')
    parser.add_argument('action',choices=('status','supervisor','classifier-start','classifier-stop',
        'drain','undrain','shutdown','agent-smoke','agent-cancel-smoke','agent-concurrency-smoke','agent-batch-smoke','job-status'))
    parser.add_argument('argument',nargs='?',help='Smoke timeout, job ID, or batch job count')
    parser.add_argument('timeout_argument',nargs='?',help='Batch timeout seconds (agent-batch-smoke only)')
    args=parser.parse_args()
    root=args.root
    action=args.action
    if args.timeout_argument is not None and action!='agent-batch-smoke':
        parser.error('A second optional argument is only valid for agent-batch-smoke')
    if action == 'status':
        status = api(root, '/v1/status')
        print(json.dumps({'lifecycle':status.get('lifecycle'), 'backend_ok':status.get('llm',{}).get('ok')}))
    elif action in ('drain','undrain','shutdown'):
        api(root, '/v1/service/'+action, {})
        print(json.dumps({'accepted':action}))
    elif action in ('supervisor','classifier-start','classifier-stop'):
        body = None if action == 'supervisor' else {'command':action.split('-')[1]}
        status = api(root, '/v1/supervisor', body)
        print(json.dumps({key:status.get(key) for key in ('enabled','ready','resident','model','pid','last_error')}))
    elif action == 'agent-smoke':
        timeout=int(args.argument) if args.argument else 300
        print(json.dumps(agent_smoke(root,timeout),ensure_ascii=False))
    elif action == 'agent-cancel-smoke':
        timeout=int(args.argument) if args.argument else 180
        print(json.dumps(agent_cancel_smoke(root,timeout),ensure_ascii=False))
    elif action == 'agent-concurrency-smoke':
        timeout=int(args.argument) if args.argument else 300
        print(json.dumps(agent_concurrency_smoke(root,timeout),ensure_ascii=False))
    elif action == 'agent-batch-smoke':
        count=int(args.argument) if args.argument else 6
        timeout=int(args.timeout_argument) if args.timeout_argument else 900
        print(json.dumps(agent_batch_smoke(root,count,timeout),ensure_ascii=False))
    elif action == 'job-status':
        ident=args.argument or ''
        if len(ident)!=32 or any(ch not in '0123456789abcdef' for ch in ident):
            raise ValueError('A 32-character lowercase job ID is required')
        job=api(root,'/v1/jobs/'+ident)
        print(json.dumps({key:job.get(key) for key in ('id','operation','state','created','started','finished','progress','error')},ensure_ascii=False))
    else:
        raise ValueError('Unsupported operator action; use status, supervisor, classifier-start, classifier-stop, drain, undrain, shutdown, agent-smoke, agent-cancel-smoke, agent-concurrency-smoke, agent-batch-smoke, or job-status')


def main():
    try:
        _main()
    except Exception as exc:
        print(json.dumps({'ok':False,'error_type':type(exc).__name__,'error':str(exc)[:1200]},ensure_ascii=False),file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
