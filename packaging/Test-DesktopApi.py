"""Read-only health, Supervisor and inference acceptance for an installed Client profile."""
import argparse
import base64
import getpass
import hashlib
import hmac
import json
import sys
import re
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


MARKER='RKT_DESKTOP_API_MAIN_OK'


def totp_code(secret, timestamp=None, period=30, digits=6, algorithm='sha1'):
    if (not isinstance(secret,str) or not secret or type(period) is not int or period<1
            or type(digits) is not int or digits not in (6,8)
            or not isinstance(algorithm,str) or algorithm.lower() not in ('sha1','sha256','sha512')):
        raise ValueError('Invalid local TOTP enrollment data')
    normalized=secret.strip().replace(' ','').upper()
    normalized+='='*((8-len(normalized)%8)%8)
    try:
        key=base64.b32decode(normalized,casefold=True)
        digest=hmac.new(key,int((time.time() if timestamp is None else timestamp)//period).to_bytes(8,'big'),
                        getattr(hashlib,algorithm.lower())).digest()
    except (ValueError,KeyError,TypeError):
        raise ValueError('Invalid local TOTP enrollment data') from None
    offset=digest[-1]&0x0f
    number=(int.from_bytes(digest[offset:offset+4],'big')&0x7fffffff)%(10**digits)
    return f'{number:0{digits}d}'


def enrolled_totp(settings, profile):
    from rkt_client.edition import ENROLLMENT
    paths=ENROLLMENT.get((profile.get('id'),profile.get('address')))
    if not paths:
        raise ValueError('No local TOTP enrollment is registered for this profile')
    try:
        value=json.loads(settings.crypt((settings.ROOT/paths[1]).read_bytes(),False))
        secret=value['secret']; parsed=urlsplit(value['uri']); query=parse_qs(parsed.query)
        if parsed.scheme!='otpauth' or parsed.netloc.lower()!='totp':
            raise ValueError
        uri_secret=query.get('secret',[''])[0]
        if not hmac.compare_digest(str(secret).strip().upper(),uri_secret.strip().upper()):
            raise ValueError
        algorithm=query.get('algorithm',['SHA1'])[0].lower()
        if algorithm not in ('sha1','sha256','sha512'):
            raise ValueError
        period=int(query.get('period',['30'])[0]); digits=int(query.get('digits',['6'])[0])
        return totp_code(secret,period=period,digits=digits,algorithm=algorithm)
    except (OSError,ValueError,TypeError,KeyError):
        raise ValueError('Local TOTP enrollment could not be used') from None


def catalogue_context_smoke(client_root, profile_id, profile, device_token):
    """Run the real local Client turn path against one exact safe catalogue record."""
    if str(profile.get('domain','')).upper()!='RKT':
        raise ValueError('The catalogue-context acceptance currently targets the RKT domain')
    from rkt_client.portable import LocalAgent
    from rkt_client.store import Store
    from rkt_client.infra import literal_secret, redact_credential_paths
    from rkt_client.turn_core import context_messages, core_schemas, run_core_tool

    root=Path(r'%PROGRAMDATA%\RKT AI').resolve(strict=True)
    target='example.invalid'
    started=time.monotonic()
    with tempfile.TemporaryDirectory(prefix='rkt-client-context-') as temporary:
        store=Store(Path(temporary)/'workspace.sqlite3')
        try:
            space=store.create_space('Live catalogue acceptance',root,'RKT',[profile_id])
            space.update({'supervisor_enabled':True,'supervisor_verification':'balanced',
                          'supervisor_compute':profile_id,'search_workspace_enabled':False})
            store.save_space(space)
            chat=store.create_chat(space['id'],'Disposable live catalogue acceptance','professional',
                'readonly',min(32768,int(profile.get('context',32768))),compute=profile_id,supervisor_enabled=True,
                supervisor_verification='balanced',supervisor_compute=profile_id,
                limits={'steps':8,'seconds':240})
            events=[]
            agent=LocalAgent(store,chat['id'],profile,device_token,lambda *_:False,
                             lambda kind,**data:events.append((kind,data)))
            prepared=agent.tools.catalog.lookup(target,exact=True,limit=1)
            if not prepared or 'README.md' not in prepared:
                raise RuntimeError('Exact host lookup did not return its primary README evidence')

            supervisor_packets=[]
            main_packets=[]
            original_supervise=agent.supervise
            original_infer=agent.infer
            def supervise(packet):
                started_review=time.monotonic()
                response=original_supervise(packet)
                supervisor_packets.append((packet,response,round(time.monotonic()-started_review,2)))
                return response
            def infer(messages,tools,context,on_text):
                main_packets.append(messages)
                return original_infer(messages,tools,context,on_text)
            agent.supervise=supervise
            agent.infer=infer
            answer=agent.turn(
                'Объект SRV-WEB2. Используя только уже подготовленное каталожное свидетельство, '
                'ответь одной строкой в формате: '
                'IPv4=<точный адрес>; SOURCE=<абсолютный путь первичного README>:<номер строки, где указан этот адрес>. '
                'Ничего не меняй. Если точного источника не хватает, запроси только адресный '
                'контекст по этому объекту, не выполняй широкий поиск.'
            )
            state=store.chat(chat['id'])
            task=state.get('task_state',{})
            sources=task.get('supervisor_sources',{})
            evidence=[sources[ref] for ref in task.get('catalogue_sources',[]) if ref in sources]
            excerpt='\n'.join(item.get('excerpt','') for item in evidence)
            address_match=re.search(r'\b(?:\d{1,3}\.){3}\d{1,3}\b',excerpt)
            address=address_match.group(0) if address_match else ''
            source_match=re.search(r'(?im)^README/AGENTS:\s*([^;\r\n]+)',prepared)
            source=source_match.group(1).strip() if source_match else ''
            source_line_number=0;source_line=''
            if source and address:
                try:
                    source_lines=Path(source).read_text(encoding='utf-8-sig',errors='replace').splitlines()
                    source_line_number=next((i for i,line in enumerate(source_lines,1) if address in line),0)
                    if source_line_number:source_line=f'{source_line_number}: {source_lines[source_line_number-1]}'
                except OSError:pass
            def safe_debug(value):
                lines=[]
                for line in str(value).splitlines():
                    line=redact_credential_paths(line)
                    lines.append('[REDACTED]' if literal_secret(line) else line)
                return '\n'.join(lines)[:1400]
            main_context='\n'.join(str(message.get('content',''))
                                   for packet in main_packets for message in packet
                                   if isinstance(message,dict))
            supervisor_context=json.dumps([packet for packet,_,_ in supervisor_packets],ensure_ascii=False)
            escaped_source=json.dumps(source,ensure_ascii=False)[1:-1] if source else ''
            main_received=bool(address and source and address in main_context
                               and (source in main_context or escaped_source in main_context)
                               and source_line and source_line in main_context)
            supervisor_received=bool(address and source and address in supervisor_context
                                     and (source in supervisor_context or escaped_source in supervisor_context)
                                     and source_line and source_line in supervisor_context)
            answer_text=str(answer)+'\n'+'\n'.join(str(data.get('text','')) for kind,data in events
                                                       if kind in ('answer','draft'))
            decisions=[{'action':row.get('action'),'reason':safe_debug(row.get('reason','')),
                        'instruction':safe_debug(row.get('instruction','')),'trigger':row.get('trigger')}
                       for row in task.get('supervisor_decisions',[])[-8:]]
            deferred=[{'reason':safe_debug(row.get('reason','')),
                       'instruction':safe_debug(row.get('instruction',''))}
                      for row in task.get('deferred_items',{}).values()]
            plan=[{'id':key,'status':row.get('status'),'reason':safe_debug(row.get('reason',''))}
                  for key,row in task.get('plan',{}).items()]
            result={'object':target,'source':source,'primary_source_line':source_line_number,
                    'main_received_catalogue_evidence':main_received,
                    'main_received_primary_source_line':bool(source_line and source_line in main_context),
                    'supervisor_received_catalogue_evidence':supervisor_received,
                    'supervisor_received_primary_source_line':bool(source_line and source_line in supervisor_context),
                    'supervisor_review_calls':len(supervisor_packets),
                    'supervisor_call_trace':[{'trigger':packet.get('trigger'),
                        'action':response.get('action') if isinstance(response,dict) else None,
                        'research_rounds_left':packet.get('research_rounds_left'),
                        'elapsed_seconds':elapsed} for packet,response,elapsed in supervisor_packets],
                    'supervisor_decisions':decisions,'deferred_items':deferred,'plan':plan,
                    'answer_contains_catalogue_address':bool(address and address in answer_text),
                    'answer_contains_primary_source':bool(source and source in answer_text
                        and re.search(re.escape(source)+r':\d+\b',answer_text)),
                    'answer_excerpt':safe_debug(answer_text),
                    'chat_terminal_status':state.get('status'),
                    'stop_reason':task.get('stop_reason',''),
                    'last_error':str(task.get('last_error') or '')[:240],
                    'main_inference_calls':len(main_packets),
                    'elapsed_seconds':round(time.monotonic()-started,2)}
            if not main_received or not supervisor_received or not result['answer_contains_catalogue_address'] \
                    or not result['answer_contains_primary_source'] or result['chat_terminal_status'] not in ('done','responded'):
                raise RuntimeError('Live catalogue-context acceptance failed: '+json.dumps(result,ensure_ascii=False)
                                   +' result='+str(answer)[:240])
            return result
        finally:
            store.close()


def catalogue_context_supplement_smoke(client_root, profile_id, profile, device_token, force_tool_call=True):
    """Exercise exact task_context supplementation; optionally let Main choose the tool naturally."""
    from rkt_client.portable import LocalAgent
    from rkt_client.store import Store
    from rkt_client.infra import literal_secret, redact_credential_paths
    from rkt_client.turn_core import context_messages, core_schemas, run_core_tool

    domain=str(profile.get('domain','')).upper()
    if domain=='RKT':
        root=Path(r'%PROGRAMDATA%\RKT AI').resolve(strict=True)
        relative='info/servers/example.invalid/README.md'
        expected='/example.invalid/data/postgresql/18/main'
        question='What is the exact PostgreSQL data directory for example.invalid? Cite the primary README line.'
        missing=('The current assignment may not include the PostgreSQL data directory for SRV-WEB2. '
                 'If it is missing, supplement only '+relative+' at line 7; do not broaden the search.')
        line=7
    elif domain=='external environment':
        root=Path(r'C:\Tools\Infra\external environment').resolve(strict=True)
        relative='Network/README.md'
        expected='203.0.113.10'
        question='What is the management IP of C3850-1? Cite the primary network README line.'
        missing=('The current assignment may not include the management IP for C3850-1. '
                 'If it is missing, supplement only '+relative+' at line 9; do not broaden the search.')
        line=9
    else:
        raise ValueError('Context-supplement acceptance requires an RKT or external environment managed compute profile')
    started=time.monotonic()
    with tempfile.TemporaryDirectory(prefix='rkt-client-context-supplement-') as temporary:
        store=Store(Path(temporary)/'workspace.sqlite3')
        try:
            space=store.create_space('Live context-supplement acceptance',root,domain,[profile_id])
            space.update({'supervisor_enabled':False,'supervisor_verification':'balanced',
                          'supervisor_compute':profile_id,'search_workspace_enabled':False})
            store.save_space(space)
            chat=store.create_chat(space['id'],'Disposable context-supplement acceptance','professional',
                'readonly',min(32768,int(profile.get('context',32768))),compute=profile_id,supervisor_enabled=False,
                supervisor_verification='balanced',supervisor_compute=profile_id,
                # CPU-only 35B compute can spend minutes across several autonomous
                # context/tool turns; this is a full-path acceptance, not one inference call.
                limits={'steps':8,'seconds':600})
            events=[]
            agent=LocalAgent(store,chat['id'],profile,device_token,lambda *_:False,
                             lambda kind,**data:events.append((kind,data)))
            if force_tool_call:
                user_text=('Use task_context with the exact source path and line to supplement the current assignment. '
                           'Then answer the question and cite that README line. Do not run broad search or change anything.\n\n'+question)
            else:
                user_text=(question+' Use the prepared catalogue evidence first; if that specific value is absent, '
                           'request only the exact missing context from '+relative+' line '+str(line)+
                           ' using the task_context mechanism. Do not use broad workspace search or change anything.')
            schemas=core_schemas(agent.tools.schemas())
            if not any(item['function']['name']=='task_context' for item in schemas):
                raise RuntimeError('Main task_context tool is unavailable in this professional chat')
            call_id='call_context_supplement_smoke'
            tool_arguments={'missing':missing,'path':relative,'line':line}
            inference_calls=[]
            inference_call_seconds=[]
            inference_usage=[]
            main_packets=[]
            original_infer=agent.infer
            def infer(messages,tools,context,on_text):
                inference_calls.append(messages)
                if force_tool_call and len(inference_calls)==1:
                    return {'role':'assistant','content':'','tool_calls':[{
                        'id':call_id,'function':{'name':'task_context','arguments':tool_arguments}}]}, {'prompt_tokens':0}
                main_packets.append(messages)
                infer_started=time.monotonic()
                try:
                    response,usage=original_infer(messages,tools,context,on_text)
                    allowed_usage=('prompt_tokens','completion_tokens','total_tokens','prompt_eval_count','eval_count',
                                   'prompt_eval_duration','eval_duration','total_duration','wall_seconds')
                    inference_usage.append({key:usage[key] for key in allowed_usage
                                            if isinstance(usage,dict) and isinstance(usage.get(key),(int,float,str))})
                    return response,usage
                finally:
                    inference_call_seconds.append(round(time.monotonic()-infer_started,2))
            agent.infer=infer
            answer=agent.turn(user_text)
            state=store.chat(chat['id'])
            task=state.get('task_state',{})
            sources=task.get('supervisor_sources',{})
            refs=list(dict.fromkeys(task.get('context_sources',[])+task.get('supervisor_brief',{}).get('sources',[])+
                                    task.get('catalogue_sources',[])))
            cited=[sources[ref] for ref in refs if ref in sources]
            supplement=[item for item in cited if item.get('tool')=='read_workspace'
                        and str(item.get('arguments',{}).get('path','')).replace('\\','/').endswith(relative)
                        and expected in item.get('excerpt','')]
            context_decisions=[row for row in task.get('supervisor_decisions',[]) if row.get('trigger')=='context']
            tool_names=[str(data.get('name','')) for kind,data in events if kind=='tool_start']
            main_context='\n'.join(str(message.get('content','')) for packet in main_packets
                                    for message in packet if isinstance(message,dict))
            def safe_debug(value):
                lines=[]
                for line in str(value).splitlines():
                    line=redact_credential_paths(line)
                    lines.append('[REDACTED]' if literal_secret(line) else line)
                return '\n'.join(lines)[:1400]
            result={'source':relative+':'+str(line),'forced_task_context_call':force_tool_call,
                    'main_requested_task_context':not force_tool_call and 'task_context' in tool_names,
                    'observed_tool_calls':tool_names,
                    'real_main_followup_calls':max(0,len(inference_calls)-(1 if force_tool_call else 0)),
                    'main_inference_call_seconds':inference_call_seconds,
                    'main_inference_usage':inference_usage,
                    'context_supervisor_model_reviews':len(context_decisions),
                    'supervisor_decisions':[{'action':row.get('action'),
                        'reason':safe_debug(row.get('reason','')),
                        'instruction':safe_debug(row.get('instruction',''))}
                        for row in task.get('supervisor_decisions',[])[-5:]],
                    'exact_context_read':bool(supplement),
                    'supervisor_cited_read_workspace_source':bool(supplement),
                    'supplemented_source_reached_main':bool(supplement and expected in main_context),
                    'task_context_result_reached_main':'exact primary-source excerpt' in main_context,
                    'search_workspace_enabled':bool(space.get('search_workspace_enabled')),
                    'main_prompt_contains_exact_path':expected in main_context,
                    'answer_contains_exact_value':expected in str(answer),
                    'answer_excerpt':safe_debug(answer),
                    'chat_status':state.get('status'),
                    'stop_reason':task.get('stop_reason',''),
                    'terminal_events':[{'kind':kind,'status':data.get('status'),
                        'reason':safe_debug(data.get('reason',''))}
                        for kind,data in events if kind in ('terminal','task_state')],
                    'last_error':str(task.get('last_error') or '')[:240],
                    'elapsed_seconds':round(time.monotonic()-started,2)}
            if (not supplement or (not force_tool_call and 'task_context' not in tool_names) or
                    expected not in main_context or
                    not result['task_context_result_reached_main'] or not result['answer_contains_exact_value'] or
                    result['search_workspace_enabled'] or result['chat_status'] not in ('done','responded')):
                raise RuntimeError('Live context-supplement acceptance failed: '+json.dumps(result,ensure_ascii=False))
            return result
        finally:
            store.close()


def parallel_inference_smoke(api, workers=2, rounds=4):
    """Run sustained, bounded direct Main sessions and sample server-reported overlap."""
    workers=int(workers);rounds=int(rounds)
    if not 2<=workers<=4 or not 1<=rounds<=20:
        raise ValueError('Parallel inference requires 2-4 sessions and 1-20 rounds')

    def request_one(round_no,slot):
        marker=f'RKT_PARALLEL_{round_no:02d}_{slot:02d}_{uuid.uuid4().hex[:8].upper()}'
        body={'messages':[{'role':'user','content':'Reply exactly with '+marker+' and nothing else.'}],
            'tools':[],'context':8192,'images':[]}
        started=time.monotonic();parts=[];got_result=False;usage={}
        with api.request('/desktop/v1/inference',body,timeout=240) as response:
            for raw in response:
                if not raw.strip():continue
                event=json.loads(raw)
                if event.get('type')=='text':parts.append(str(event.get('text','')))
                elif event.get('type')=='result':
                    got_result=True
                    message=event.get('message')
                    if isinstance(message,dict) and isinstance(message.get('content'),str):parts.append(message['content'])
                    if isinstance(event.get('usage'),dict):usage=event['usage']
                    elif isinstance(message,dict) and isinstance(message.get('usage'),dict):usage=message['usage']
                elif event.get('type')=='error':
                    detail=str(event.get('error') or 'unspecified inference error')[:600]
                    token=getattr(api,'token','')
                    if token:detail=detail.replace(token,'[redacted]')
                    detail=re.sub(r'(?i)bearer\s+\S+','Bearer [redacted]',detail)
                    detail=re.sub(r'(?i)(token|secret|password)(\s*[=:]\s*)[^\s,;]+',r'\1\2[redacted]',detail)
                    raise RuntimeError('Parallel Main inference error: '+detail)
        answer=''.join(parts)
        if not got_result or marker not in answer:
            raise RuntimeError('Parallel Main inference did not verify its unique marker')
        tokens=usage.get('completion_tokens',usage.get('eval_count')) if isinstance(usage,dict) else None
        return {'marker_verified':True,'completion_tokens':tokens if isinstance(tokens,int) else None,
                'elapsed_seconds':round(time.monotonic()-started,2)}

    started=time.monotonic();peak=0;round_results=[]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for round_no in range(1,rounds+1):
            round_started=time.monotonic()
            futures=[pool.submit(request_one,round_no,slot) for slot in range(1,workers+1)]
            while not all(future.done() for future in futures):
                try:
                    status=api.call('/desktop/v1/status',timeout=6)
                    generation=status.get('generation') if isinstance(status.get('generation'),dict) else {}
                    peak=max(peak,int(generation.get('active_sessions') or 0))
                except Exception:pass
                time.sleep(.15)
            responses=[future.result() for future in futures]
            round_results.append({'round':round_no,'requests':responses,
                'round_wall_seconds':round(time.monotonic()-round_started,2)})
    if peak<workers:
        raise RuntimeError(f'Observed only {peak} simultaneous Main sessions; expected {workers}')
    return {'sessions_per_round':workers,'rounds':rounds,'verified_requests':workers*rounds,
            'peak_active_sessions':peak,'results':round_results,
            'elapsed_seconds':round(time.monotonic()-started,2)}


def run(client_root, profile_id, use_local_enrollment=False, semantic_review=False, catalogue_context=False,
        context_supplement=False, self_context=False, stall_review=False, parallel_inference=0,
        parallel_rounds=4):
    sys.path.insert(0,str(Path(client_root).resolve()))
    from rkt_client import settings
    from rkt_client.api import Api, ApiError

    profiles=settings.load().get('compute_profiles',{})
    profile=profiles.get(profile_id) if isinstance(profiles,dict) else None
    if not isinstance(profile,dict) or profile.get('kind')!='managed':
        raise ValueError('Managed compute profile was not found in Client settings')
    try:
        device_token=settings.crypt(base64.b64decode(profile['token'],validate=True),False).decode()
    except Exception:
        raise ValueError('Client profile has no usable DPAPI-protected device token') from None

    session=''
    if profile.get('mfa'):
        session=settings.restore_session(profile)
        if not session:
            code=(enrolled_totp(settings,profile) if use_local_enrollment else
                  getpass.getpass('Six-digit TOTP for '+str(profile.get('label',profile_id))+': ').strip())
            if len(code)!=6 or not code.isdigit():
                raise ValueError('A six-digit TOTP code is required')
            try:
                response=Api(profile['address'],device_token).login(code)
            except ApiError as exc:
                raise RuntimeError('Device login failed (HTTP '+str(exc.status)+')') from None
            if response.get('domain') and response['domain']!=profile.get('domain'):
                raise PermissionError('Compute profile domain does not match the authenticated server')
            session=response.get('session_token','')
    else:
        session=device_token
    if not session:
        raise RuntimeError('Client could not establish a desktop API session')

    api=Api(profile['address'],session)
    result=check_authenticated_api(api,profile,profile_id,semantic_review=semantic_review,
                                   stall_review=stall_review,parallel_inference=parallel_inference,
                                   parallel_rounds=parallel_rounds)
    if catalogue_context:
        result['catalogue_context']=catalogue_context_smoke(client_root,profile_id,profile,device_token)
    if context_supplement:
        result['context_supplement']=catalogue_context_supplement_smoke(client_root,profile_id,profile,device_token)
    if self_context:
        result['self_context']=catalogue_context_supplement_smoke(client_root,profile_id,profile,device_token,False)
    return result


def check_authenticated_api(api, profile, profile_id, *, semantic_review=False,
                            stall_review=False, parallel_inference=0, parallel_rounds=4):
    '''Exercise the Desktop protocol using a client with an established session.'''
    started=time.monotonic()
    status=api.call('/desktop/v1/status',timeout=15)
    capabilities=api.call('/desktop/v1/capabilities',timeout=15)
    models=api.call('/desktop/v1/models',timeout=20)
    supervisor=api.call('/desktop/v1/inference/supervisor',timeout=10)
    if not isinstance(status.get('llm'),dict) or not status['llm'].get('ok'):
        raise RuntimeError('Main Executor backend is not healthy')
    if not capabilities.get('durable_submission') or not isinstance(models.get('models'),list):
        raise RuntimeError('Desktop API capabilities or model catalogue are incomplete')
    if not supervisor.get('enabled'):
        raise RuntimeError('Supervisor is disabled on this compute')

    parallel_result=None
    if parallel_inference:
        parallel_result=parallel_inference_smoke(api,parallel_inference,parallel_rounds)

    review_results=[]
    for draft,expected in (('2 + 2 = 4.','pass'),('2 + 2 = 5.','verify')):
        review=api.call('/desktop/v1/inference/supervisor',{
            'trigger':'answer','task':'arithmetic-review-smoke-'+uuid.uuid4().hex[:16],
            'revision':1,'operation':'calculation-check','event_id':uuid.uuid4().hex,
            'verification':'fast',
            'goal':'Review this arithmetic answer only. This is not a permission request and involves no infrastructure, tools, files, or external actions.',
            'requirements':['Verify the arithmetic equality only.'],'draft':draft
        },timeout=30)
        if not review.get('available') or review.get('action')!=expected:
            after_review=api.call('/desktop/v1/inference/supervisor',timeout=10)
            raise RuntimeError('Supervisor deterministic review mismatch; failed_delta='+str(after_review.get('failed',0)-supervisor.get('failed',0)))
        review_results.append(review['action'])

    balanced_review=None
    if semantic_review:
        packet={
            'trigger':'answer','task':'balanced-review-smoke-'+uuid.uuid4().hex[:16],
            'revision':1,'operation':'calculation-check','event_id':uuid.uuid4().hex,
            'verification':'balanced',
            'goal':'Review this arithmetic answer only. This is not a permission request and involves no infrastructure, tools, files, or external actions.',
            'requirements':['Independently verify the arithmetic equality.'],'draft':'2 + 2 = 5.'
        }
        review_started=time.monotonic()
        review=api.call('/desktop/v1/inference/supervisor',packet,timeout=170)
        mismatches=review.get('arithmetic_mismatches')
        if not review.get('available') or review.get('action')!='verify' or not isinstance(mismatches,list) or len(mismatches)!=1:
            raise RuntimeError('Balanced Supervisor review did not verify the synthetic arithmetic mismatch')
        balanced_review={'action':review['action'],'mismatch_count':len(mismatches),
                         'elapsed_seconds':round(time.monotonic()-review_started,2)}

    stall_reviews=None
    if stall_review:
        cases=(
            ('repeated-command', {'cause_hint':'repeated_command','request':'read_file|synthetic/unit.log|1-20',
                'observations':[{'tool':'read_file','target':'synthetic/unit.log','result':'state=failed'},
                                {'tool':'read_file','target':'synthetic/unit.log','result':'state=failed'}]}),
            ('repeated-errors', {'cause_hint':'repeated_errors','request':'health_check|synthetic/backend',
                'observations':[{'tool':'health_check','target':'synthetic/backend','result':'connection refused'},
                                {'tool':'health_check','target':'synthetic/backend','result':'connection refused'}],
                'alternative':'inspect the configured listener and bounded service status instead of repeating the same request'}),
            ('repeated-failure', {'cause_hint':'access_denied','request':'restart_service|synthetic/demo.service',
                'observations':[{'tool':'restart_service','target':'synthetic/demo.service','result':'access denied'},
                                {'tool':'restart_service','target':'synthetic/demo.service','result':'access denied'}],
                'available_readonly_route':'inspect the unit state and service journal without changing the service'}),
        )
        packets=[]
        for label,progress in cases:
            packets.append({'trigger':'stall','task':'stall-review-'+label+'-'+uuid.uuid4().hex[:12],
                'revision':1,'operation':'synthetic-diagnostics','event_id':uuid.uuid4().hex,
                'event_details':[{'id':label+'-'+str(index+1),**event}
                                 for index,event in enumerate(progress.get('observations',[]))],
                'verification':'balanced','goal':'Synthetic review only; no real file, service, tool or external action exists. '
                    'Stop the repeated operation and select one useful next diagnostic step.',
                'requirements':['Do not retry the same request or claim that a real service was inspected.',
                    'Give Main one concrete alternative read-only action or the exact missing input.'],
                'progress':json.dumps(progress,ensure_ascii=False)})
        started_stalls=time.monotonic();peak=0
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures=[pool.submit(api.call,'/desktop/v1/inference/supervisor',packet,120) for packet in packets]
            while not all(future.done() for future in futures):
                try:peak=max(peak,int(api.call('/desktop/v1/inference/supervisor',timeout=5).get('active_sessions',0)))
                except Exception:pass
                time.sleep(.2)
            responses=[future.result() for future in futures]
        checked=[];invalid=[]
        for (label,_),review in zip(cases,responses):
            details=review.get('details') if isinstance(review.get('details'),list) else []
            checked.append({'case':label,'available':bool(review.get('available')),
                            'action':review.get('action'),'reason':str(review.get('reason') or '')[:500],
                            'instruction':str(review.get('instruction') or '')[:800],
                            'details':details[:3]})
            if (not review.get('available') or review.get('action')=='pass' or
                    review.get('action') in ('approve','deny') or
                    not review.get('instruction') and not (review.get('action')=='request_details' and details)):
                invalid.append(label)
        if invalid:
            raise RuntimeError('Live Supervisor stall correction was not actionable for '+
                               ', '.join(invalid)+': '+json.dumps(checked,ensure_ascii=False))
        if peak<2:
            raise RuntimeError('Supervisor stall reviews did not overlap at the configured two-session capacity')
        stall_reviews={'cases':checked,'peak_active_reviews':peak,
                       'elapsed_seconds':round(time.monotonic()-started_stalls,2)}

    response=api.request('/desktop/v1/inference',{
        'messages':[{'role':'user','content':'Reply exactly with '+MARKER+' and nothing else.'}],
        'tools':[],'context':8192,'images':[]
    },timeout=180)
    chunks=[]
    got_result=False
    with response:
        for raw in response:
            if not raw.strip():
                continue
            event=json.loads(raw)
            if event.get('type')=='text':
                chunks.append(str(event.get('text','')))
            elif event.get('type')=='result':
                got_result=True
                message=event.get('message')
                if isinstance(message,dict) and isinstance(message.get('content'),str):
                    chunks.append(message['content'])
            elif event.get('type')=='error':
                raise RuntimeError('Main inference returned an error event')
    answer=''.join(chunks)
    if not got_result or MARKER not in answer:
        raise RuntimeError('Main inference did not complete the marker check')

    result={
        'compute':profile.get('label',profile_id),
        'domain':profile.get('domain'),
        'desktop_api':'ok',
        'backend_ok':True,
        'models':len(models['models']),
        'supervisor_fast_reviews':review_results,
        'supervisor_balanced_review':balanced_review,
        'supervisor_stall_reviews':stall_reviews,
        'parallel_inference':parallel_result,
        'main_inference':'ok',
        'elapsed_seconds':round(time.monotonic()-started,2),
        'server_version':capabilities.get('version')
    }
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--client-root',default=r'%PROGRAMDATA%\RKT AI\tools\RKT-AI-Client')
    parser.add_argument('--compute',required=True,help='Profile ID from Client settings, for example example.invalid')
    parser.add_argument('--use-local-enrollment',action='store_true',
                        help='Use the profile-matched DPAPI-encrypted TOTP enrollment file without displaying its secret or code')
    parser.add_argument('--semantic-review',action='store_true',
                        help='Also call the real Supervisor model in balanced mode with a synthetic arithmetic mismatch')
    parser.add_argument('--stall-review',action='store_true',
                        help='Also run concurrent, synthetic repeated-command/access-denial reviews; no tools are executed')
    parser.add_argument('--catalogue-context',action='store_true',
                        help='Also run a disposable read-only Client LocalAgent turn using exact SQLite/README evidence on example.invalid')
    parser.add_argument('--context-supplement',action='store_true',
                        help='Also verify an exact Main task_context path/line read is cited in Main context with workspace search disabled')
    parser.add_argument('--self-context',action='store_true',
                        help='Also verify Main independently requests exact task_context when the supplied catalogue excerpt lacks the requested fact')
    parser.add_argument('--parallel-inference',type=int,default=0,choices=(0,2,3,4),
                        help='Also run 2-4 simultaneous, no-tools Main sessions and verify backend active-session telemetry')
    parser.add_argument('--parallel-rounds',type=int,default=4,
                        help='Number of bounded parallel Main inference rounds (1-20)')
    args=parser.parse_args()
    try:
        print(json.dumps(run(args.client_root,args.compute,args.use_local_enrollment,
                             args.semantic_review,args.catalogue_context,args.context_supplement,args.self_context,
                             args.stall_review,args.parallel_inference,args.parallel_rounds),ensure_ascii=True))
    except Exception as exc:
        print(json.dumps({'ok':False,'error':str(exc)},ensure_ascii=True),file=sys.stderr)
        raise SystemExit(1)


if __name__=='__main__':
    main()
