"""Presentation models for measured context and project-scoped memory."""
import math
import re
import time
from pathlib import Path

PROJECT_FIELDS={
    'architecture':'Архитектура','stack':'Технологии','layout':'Каталоги',
    'tools':'Инструменты','decisions':'Решения','rules':'Правила',
    'lessons':'Ошибки и решения','open':'Незавершённое','instructions':'Указания пользователя',
}


def can_reconnect(chat):
    task=chat.get('task_state') or chat.get('task_progress') or {}
    permission_wait=chat.get('resume_hint')=='permission_wait' and bool(task.get('permission_continuations'))
    return (chat.get('mode')=='professional' and chat.get('execution','client')=='client'
            and bool(chat.get('auto_continue') or chat.get('checklist_run'))
            and (chat.get('status')=='interrupted' or permission_wait and chat.get('status')=='paused')
            and not chat.get('pending') and not task.get('uncertain') and chat.get('resume_hint')!='manual'
            and (permission_wait or bool(chat.get('local_submission')) or
                 bool(chat.get('goal') and chat.get('resume_hint') in ('checkpoint','transport','maintenance'))))


def supervisor_details(event):
    detail=[text for key in ('reason','instruction','knowledge_observation')
            if isinstance(text:=event.get(key),str) and text]
    sources=[]
    for row in event.get('sources') or []:
        if not isinstance(row,dict):continue
        args=row.get('arguments')
        if not isinstance(args,dict):continue
        path=args.get('path') or args.get('subdir')
        address=str(path) if path else ''
        if address and type(args.get('line')) is int:address+=f":{args['line']}"
        if address and type(args.get('offset')) is int:address+=f" (смещение {args['offset']})"
        request=args.get('query')
        sources.append(' · '.join(str(value) for value in (row.get('tool'),address,request,row.get('id')) if value))
    if sources:detail.append('Источники:\n'+'\n'.join(sources))
    return '\n\n'.join(detail)


def supervisor_effect_details(effect):
    kind=effect.get('kind')
    step=str(effect.get('step','—'))
    if kind=='step_observed':
        outcome={'ok':'результат получен','error':'ошибка','unknown':'исход неизвестен'}.get(effect.get('outcome'),'исход не указан')
        return ('Наблюдение после указания Supervisor',
                f"Шаг {step} · {effect.get('tool','—')} · {outcome}\n"
                f"Указание: {effect.get('decision','—')} · вызов: {effect.get('call_id','—')}\n"
                'Это наблюдение шага, не подтверждение завершения задания.')
    if kind=='queue_changed':
        return ('Очередь обновлена',f"Шаг {step} · пункт {(effect.get('queue') or {}).get('node','—')}")
    if kind=='queue_rejected':
        return ('Очередь не изменена',f"Шаг {step} · {effect.get('reason','—')}")
    return ('Указание Supervisor применено',f'На шаге {step}. Результат проверяется отдельно.')


def task_panel_plan(chat):
    if chat.get('execution','client')=='server':
        snapshot=chat.get('remote_task_plan') or {}
        nodes=snapshot.get('nodes',[]) if snapshot.get('job')==chat.get('remote_job') else []
    else:
        from .turn_core import task_plan_view
        nodes=task_plan_view(chat.get('task_state') or {})
    labels={'active':'Выбран исполнителем','ready':'Готов к запуску','waiting':'Ждёт зависимости',
            'blocked':'Отложен','done':'Выполнен'}
    rows=[]
    for row in nodes:
        if not isinstance(row,dict) or not isinstance(row.get('title'),str):continue
        state=row.get('state')
        if not isinstance(state,str) or state not in labels:continue
        details=[labels[state],row['title']]
        if state=='blocked' and row.get('reason'):details.append(str(row['reason']))
        if state=='waiting' and isinstance(row.get('after'),list) and row['after']:
            details.append('после '+', '.join(map(str,row['after'])))
        rows.append((state=='done',' · '.join(details)))
    return rows


def number(value):
    return value if type(value) in (float,int) and math.isfinite(value) and value>=0 else None


def context_readout(chat,usage):
    info=chat.get('context_status') or {}
    limit=number(info.get('limit')) or number(usage.get('effective_context')) or number(chat.get('context'))
    actual=number(info.get('actual_prompt_tokens'))
    estimate=number(info.get('estimated_prompt_tokens'))
    occupied=actual if actual is not None else estimate
    percent=round(100*occupied/limit) if occupied is not None and limit else None
    prompt=number(usage.get('prompt_tokens'))
    seconds=number(usage.get('prompt_seconds'))
    processed=number(usage.get('processed_prompt_tokens'))
    processed=prompt if processed is None else processed
    return dict(limit=limit,used=occupied,estimated=actual is None,percent=percent,
                prompt=prompt,output=number(usage.get('completion_tokens')),
                compactions=number(chat.get('compaction_count')),
                prompt_rate=processed/seconds if processed is not None and seconds else None,
                generation_rate=number(usage.get('tokens_per_second')),
                first=number(usage.get('first_token_seconds')),
                kv=number(usage.get('kv_cache_bytes')),runtime_limit=number(usage.get('runtime_context')))


def project_name(path):
    return Path(path).name or str(path)


def relevant_memory(fields,goal,limit=2200):
    """Always include user instructions; select only relevant saved findings."""
    terms={word.casefold() for word in re.findall(r'\w{3,}',goal)}
    snippets=[]
    for key,text in fields.items():
        if key not in PROJECT_FIELDS or not text:
            continue
        if key=='instructions':
            continue
        for line in text.splitlines():
            score=len(terms.intersection(re.findall(r'\w{3,}',line.casefold())))
            if line.strip() and (score or key in ('architecture','rules')):
                snippets.append((score,PROJECT_FIELDS[key]+': '+line[:500]))
    return '\n'.join(line for _,line in sorted(snippets,reverse=True))[:limit]


def supervisor_context(store,chat,query,knowledge=None):
    """Return bounded source evidence for the current engineering chat only."""
    from .infra import inside,literal_secret,sensitive
    from .turn_core import _safe_excerpt

    if (chat.get('mode')!='professional' or chat.get('execution','client')!='client'
            or not isinstance(query,str) or not 1<=len(query.strip())<=160
            or literal_secret(query)):
        return ''
    try:
        space=store.space(chat['space'])
        if space.get('assistant_only'):
            return ''
        project=inside(space['root'],chat['project'])
    except (KeyError,ValueError,OSError):
        return ''
    fields,updated=store.project_memory_snapshot(chat['space'],str(project))
    project_source=_safe_excerpt(project.relative_to(Path(space['root']).resolve()).as_posix(),100)
    if number(updated) is None:
        recorded='date not recorded'
    else:
        try:
            recorded='saved '+time.strftime('%Y-%m-%d %H:%M UTC',time.gmtime(updated))
        except (OverflowError,ValueError,OSError):
            recorded='date not recorded'
    terms=set(re.findall(r'\w{2,}',query.casefold()))
    if not terms:
        return ''
    observations=[]
    for field,text in fields.items():
        if field not in PROJECT_FIELDS or field=='instructions' or not isinstance(text,str) or literal_secret(text):
            continue
        for line,value in enumerate(text.splitlines(),1):
            score=len(terms.intersection(re.findall(r'\w{2,}',value.casefold())))
            if score:
                source=f'Project notes {project_source}/{field}:{line} ({recorded}; operator note, verify before use)'
                observations.append((score,field=='decisions',line,source,_safe_excerpt(value,210)))
    observations.sort(key=lambda hit:(-hit[0],not hit[1],hit[2]))
    result=[f'{source}: {value}' for _,_,_,source,value in observations[:2]]
    if (knowledge is not None and not chat.get('project_only') and knowledge.scope==chat['space']
            and knowledge.root==Path(space['root']).resolve()):
        facts=[fact for fact in knowledge.facts(query.strip())
               if fact.get('freshness')!='source missing or protected'
               and not sensitive(fact['source']) and not literal_secret(fact['value'])]
        facts.sort(key=lambda fact: fact.get('freshness')!='unchanged source')
        for fact in facts[:2]:
            source=_safe_excerpt(fact['source'],110)
            value=_safe_excerpt(fact['value'],180)
            result.append(f'Workspace fact {source}:{fact["line"]} ({fact["freshness"]}; operator assertion): {value}')
    while sum(len(row)+1 for row in result)>1320:
        result.pop()
    return '\n'.join(result)
