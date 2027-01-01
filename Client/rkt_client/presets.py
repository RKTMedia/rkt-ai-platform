"""Canonical domain spaces and one-click chat defaults."""
import json,re
from pathlib import Path

from .edition import DEFAULT, PRESETS, ROOTS


def _merge_space_metadata(target, source):
    for key in ('scripts','trusted_commands','permission_rules','authority_profiles'):
        value=source.get(key)
        if not value:continue
        if isinstance(value,list):
            target[key]=list(dict.fromkeys([*(target.get(key) or []),*value]))
        elif isinstance(value,dict):
            target[key]={**(target.get(key) or {}),**value}
    for key in ('search_workspace_enabled',):
        target[key]=bool(target.get(key) or source.get(key))
    for key in ('limits','default_context'):
        if key not in target and key in source:target[key]=source[key]


def _move_space(store,source,target):
    """Move preset chat/project rows without rewriting event or attachment history."""
    with store.lock,store.db:
        for cid,raw in store.db.execute('SELECT id,data FROM chats WHERE space=?',(source['id'],)).fetchall():
            data=json.loads(raw)
            project=Path(data.get('project',target['root']))
            try:inside=project.resolve().is_relative_to(Path(target['root']).resolve())
            except OSError:inside=False
            if not inside:continue
            old_project=store.db.execute('SELECT data FROM projects WHERE space=? AND root=?',(source['id'],str(project))).fetchone()
            project_data=json.loads(old_project[0]) if old_project else {}
            for key,valid in (('supervisor_enabled',lambda value:type(value) is bool),
                              ('supervisor_verification',lambda value:value in ('fast','balanced','verified','deep'))):
                if key not in data:
                    value=next((row.get(key) for row in (source,project_data) if valid(row.get(key))),None)
                    if value is not None:data[key]=value
            data['space']=target['id']
            store.db.execute('UPDATE chats SET space=?,data=? WHERE id=?',(target['id'],json.dumps(data,ensure_ascii=False),cid))
        rows=store.db.execute('SELECT root,data FROM projects WHERE space=?',(source['id'],)).fetchall()
        for root,raw in rows:
            try:inside=Path(root).resolve().is_relative_to(Path(target['root']).resolve())
            except OSError:inside=False
            if not inside:continue
            old=json.loads(raw)
            row=store.db.execute('SELECT data FROM projects WHERE space=? AND root=?',(target['id'],root)).fetchone()
            if row:
                current=json.loads(row[0]);current.update({k:v for k,v in old.items() if k not in current})
                current['memory']={**old.get('memory',{}),**current.get('memory',{})}
                data=json.dumps(current,ensure_ascii=False)
            else:data=raw
            store.db.execute('INSERT OR REPLACE INTO projects VALUES(?,?,?)',(target['id'],root,data))
            store.db.execute('DELETE FROM projects WHERE space=? AND root=?',(source['id'],root))
        left=store.db.execute('SELECT 1 FROM chats WHERE space=? LIMIT 1',(source['id'],)).fetchone()
        projects=store.db.execute('SELECT 1 FROM projects WHERE space=? LIMIT 1',(source['id'],)).fetchone()
        if not left and not projects:store.db.execute('DELETE FROM spaces WHERE id=?',(source['id'],))


def install_spaces(store, profiles=None):
    """Keep the two domain spaces independent of the currently registered computes."""
    existing={s['id']:s for s in store.spaces()}
    for domain,title,ident in (('RKT','external environment','rkt-infra'),('external environment','external environment','external environment-infra')):
        configured=ROOTS.get(domain)
        if not configured:continue
        root=Path(configured).expanduser()
        root.mkdir(parents=True,exist_ok=True)
        root=root.resolve()
        target=existing.get(ident)
        candidates=[s for s in existing.values()
                    if s.get('domain')==domain and (s.get('preset') in PRESETS or s.get('id') in PRESETS)
                    and Path(s.get('root','')).resolve()==root and s.get('id')!=ident]
        if target is None:
            original=next(iter(candidates),None)
            target={**(original or {}),'id':ident,'title':title,'root':str(root),'domain':domain,
                    'preset':None}
            if not original:
                target.update(scripts={},limits={'steps':200,'seconds':14400},default_context=65536,
                              search_workspace_enabled=False)
            store.save_space(target);existing[ident]=target
        else:
            target.update(title=title,root=str(root),domain=domain)
            store.save_space(target)
        for source in candidates:
            if source['id']==target['id']:continue
            _merge_space_metadata(target,source)
            _move_space(store,source,target)
            existing.pop(source['id'],None)
        store.save_space(target)


def task_title(request):
    for line in request.splitlines():
        line = re.sub(r'^\s*(?:#{1,6}\s+|[-*>]\s+|\d+[.)]\s+)', '', line).strip()
        line = re.sub(r'\s+', ' ', line).strip(' `"«».:')
        if line:
            if len(line) > 66:
                prefix = line[:65].rsplit(' ', 1)[0]
                return (prefix if len(prefix) >= 38 else line[:65]).rstrip(' ,;:') + '…'
            return line
    return 'Новый чат'
