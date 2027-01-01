"""Pure presentation adapters for the existing desktop models/jobs API."""


def gib(value):
    try:return f'{float(value)/2**30:.2f} ГБ' if value is not None else '—'
    except (ValueError,TypeError):return '—'


def capabilities(value):
    if isinstance(value,dict):return ', '.join(str(k) for k,v in value.items() if v) or '—'
    if isinstance(value,(list,tuple)):return ', '.join(map(str,value)) or '—'
    return '—' if not value else str(value)


def model_row(m):
    return (m['id'], 'Да' if m.get('resident') is True else 'Нет' if m.get('resident') is False else 'Неизвестно', 'Да' if m.get('pinned') else 'Нет', gib(m.get('vram_bytes')), gib(m.get('size_bytes')),m.get('architecture') or '—',m.get('quantization') or '—',m.get('context_limit') or '—','Supervisor' if m.get('role')=='supervisor' else capabilities(m.get('capabilities')))


TERMINAL={'done','failed','cancelled','interrupted'}


def find_job(api,ident):
    """Owner-scoped paging; the 3.4 server has no generic GET job-by-ID route."""
    offset=0
    while True:
        page=api.call('/desktop/v1/jobs?limit=100&offset='+str(offset),timeout=15)
        for row in page.get('jobs',[]):
            if row.get('id')==ident:return row
        nxt=page.get('next_offset')
        if nxt is None or int(nxt)<=offset:return None
        offset=int(nxt)
