"""Use Markdown checkboxes as durable completion markers for queued goals."""
import json
import re
from graphlib import TopologicalSorter
from pathlib import Path

from . import infra


BOX = re.compile(r'^\s*(?:[-+*]|\d+[.)])\s+\[([ xX])\]\s+(.+?)\s*$')
HEADING = re.compile(r'^ {0,3}(#{1,6})[ \t]+(.+?)\s*#*\s*$')
FENCE = re.compile(r'^\s*(`{3,}|~{3,})(.*)$')
DEPENDENCY = re.compile(r'\s*<!-- rkt: id=([\w.-]+)(?:; after=([\w., -]+))? -->$')
MAX_BYTES = 512 * 1024


def project_root(chat, space):
    if (chat['mode'] != 'professional' or chat.get('execution', 'client') != 'client'
            or chat.get('permissions') == 'readonly'):
        raise ValueError('Нужен инженерный чат с локальным исполнением и правом записи в проект.')
    return infra.inside(space['root'], chat.get('project') or space['root'])


def read_checklist(root, filename):
    file = infra.inside(root, filename)
    if file.suffix.lower() not in ('.md', '.markdown') or not file.is_file():
        raise ValueError('Выберите Markdown-чек-лист в папке проекта.')
    with file.open('rb') as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError('Чек-лист больше 512 КиБ.')
    headings = {}
    fence = None
    items = []
    relative = file.relative_to(root).as_posix()
    for line in raw.decode('utf-8-sig').splitlines():
        marker = FENCE.match(line)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            continue
        if marker:
            fence = marker[1]
            continue
        heading = HEADING.match(line)
        if heading:
            level = len(heading[1])
            headings = {depth: name for depth, name in headings.items() if depth < level}
            headings[level] = heading[2].strip()
            continue
        box = BOX.match(line)
        if box:
            item={'root':str(root),'file':relative,'sections':list(headings.values()),
                  'title':box[2],'checked':box[1]!=' '}
            match=DEPENDENCY.search(box[2])
            if '<!-- rkt:' in box[2] and not match:
                raise ValueError('Некорректная запись зависимости: '+box[2])
            if match:
                item['node']=match[1]
                item['after']=[x.strip() for x in (match[2] or '').split(',') if x.strip()]
            items.append(item)
    dependency_graph(items)
    return items


def dependency_graph(items, extra=None):
    nodes = [item for item in items if 'node' in item]
    dependencies = {item['node']:set(item['after']) for item in nodes}
    if len(dependencies)!=len(nodes):
        raise ValueError('Повторяющийся идентификатор пункта')
    for node, after in (extra or {}).items():
        if node not in dependencies:
            raise ValueError('Неизвестный пункт в чек-листе')
        dependencies[node].update(after)
    if any(not children<=dependencies.keys() for children in dependencies.values()):
        raise ValueError('Неизвестная зависимость в чек-листе')
    tuple(TopologicalSorter(dependencies).static_order())
    return dependencies


def key(item):
    return item['root'], item['file'], tuple(item['sections']), item['title']


def graph_key(item):
    return (item['root'],item['file'],item['node']) if item.get('node') else None


def locate(items, item):
    matches = [row for row in items if key(row) == key(item)]
    if len(matches) != 1:
        raise ValueError('Пункт исчез или повторяется в том же разделе: ' + item['title'])
    return matches[0]


def checked(root, item):
    if root != Path(item['root']):
        raise ValueError('Проект чата изменился. Верните исходную папку чек-листа.')
    return locate(read_checklist(root, item['file']), item)['checked']


def ready(root,item,extra=()):
    if root != Path(item['root']):
        raise ValueError('Проект чата изменился. Верните исходную папку чек-листа.')
    items=read_checklist(root,item['file'])
    current=locate(items,item)
    if current.get('after')!=item.get('after') or current.get('node')!=item.get('node'):
        raise ValueError('Зависимости изменились; импортируйте обновлённый чек-лист.')
    complete={row.get('node') for row in items if row['checked']}
    if not set(extra) <= {row.get('node') for row in items}:
        raise ValueError('Добавленная зависимость исчезла из чек-листа.')
    return (set(item.get('after',[])) | set(extra)) <= complete


def completion_basis(root,item):
    return sorted(row['node'] for row in read_checklist(root,item['file']) if row.get('node') and row['checked'])


def prompt(item):
    identity = {field: item[field] for field in ('file', 'sections', 'title')}
    return (
        'Выполни только этот пункт чек-листа: ' + json.dumps(identity, ensure_ascii=False) +
        '\nПроверь результат. Только если пункт выполнен, замени [ ] на [x] в его строке, '
        'сохрани текст пункта и заголовки разделов. Доказательство добавь отдельной строкой. '
        'Если есть блокер, оставь [ ] и объясни причину. Другие пункты не выполняй и не отмечай.'
    )


class ChecklistDispatch:
    def __init__(self,store,ux):
        self.store=store; self.ux=ux

    def bind_item(self,chat,item):
        source=item['checklist']
        chat['checklist_run']=item['id']
        chat['checklist_context']={key:source[key] for key in ('node','after','file') if key in source}
        chat['checklist_context'].update(self.ux.checklist_graph(chat['id'],item))

    def checklist_checked(self,chat,item):
        root=project_root(chat,self.store.space(chat['space']))
        return checked(root,item['checklist'])

    def finish_checklist(self,chat,item):
        from .portable import clean
        if (chat['status'] not in ('done','responded') or chat.get('local_submission')
                or chat.get('checklist_run')!=item['id'] or chat.get('goal')!=clean(item['text'],64000)):
            return False
        return self.checklist_checked(chat,item)

    def finish_queued_turn(self,chat,item):
        cid=chat['id']
        if not item.get('checklist'):
            state='attention' if chat['status'] in ('interrupted','disconnected','submitting') else 'sent'
            self.ux.finish_queue(cid,item['id'],state)
            return
        try:
            closed=self.finish_checklist(chat,item)
            notice='' if closed else 'Пункт не завершён или не отмечен в файле.'
        except (OSError,ValueError) as error:
            closed=False
            notice=str(error)
        task=chat.get('task_state',{})
        self.apply_checklist_directions(chat,item)
        checkpoint=None if closed else {'task':task,'notes':chat.get('notes',[]),'pending':chat.get('pending'),
                                        'goal':chat.get('goal'),'status':chat['status']}
        if checkpoint and item['checklist'].get('node'):
            try:
                root=project_root(chat,self.store.space(chat['space']))
                checkpoint['basis']=completion_basis(root,item['checklist'])
            except (OSError,ValueError):
                checkpoint['basis']=None
        self.ux.finish_queue(cid,item['id'],'sent' if closed else 'attention',notice,checkpoint)

    def apply_checklist_directions(self,chat,item):
        cid=chat['id']
        task=chat.get('task_state',{})
        if (item['checklist'].get('node') and chat.get('checklist_run')==item['id']
                and chat['status'] in ('done','responded','paused')
                and not chat.get('pending') and not task.get('uncertain')):
            previous_steps=(item.get('checkpoint') or {}).get('task',{}).get('steps',-1)
            for decision in task.get('supervisor_decisions',[]):
                if (decision.get('task')!=task.get('id') or not decision.get('event_id')
                        or decision.get('revision',-1)<=previous_steps
                        or not decision.get('queue')):
                    continue
                try:
                    changed=self.ux.apply_checklist_decision(cid,item,decision)
                except (OSError,ValueError) as error:
                    self.store.emit(cid,'supervisor_effect',effect={'kind':'queue_rejected',
                                     'step':decision['revision'],'decision':decision['event_id'],'reason':str(error)})
                else:
                    if changed:
                        self.store.emit(cid,'supervisor_effect',effect={'kind':'queue_changed',
                                         'step':decision['revision'],'decision':decision['event_id'],
                                         'queue':decision['queue']})

    def next_item(self,cid,manual=False,checklist_only=False):
        c=self.store.chat(cid)
        if c.get('local_submission') or c.get('pending_submission'):
            return
        rows=self.ux.queued(cid)
        if not rows:
            return
        item=rows[0]
        if any(row['state']=='dispatching' for row in rows):
            return
        safe_pause=(c['status']=='paused' and not c.get('pending')
                    and not c.get('task_state',{}).get('uncertain')
                    and c.get('task_state',{}).get('stop_reason') in ('no_progress','supervisor_deferred','reported_blocker','model_report_after_error'))
        if c['status'] not in ('idle','done','responded') and not safe_pause:
            return
        resume_checkpoint=False
        if checklist_only and not item.get('checklist'):
            return
        if item.get('checklist'):
            if not manual and not self.ux.get(cid).get('checklist_armed'):
                return
            if item['state']=='dispatching':
                return
            unavailable=False
            try:
                # Restart may have occurred after the goal and checkbox were saved.
                confirmed=(self.finish_checklist(c,item) if item['state']=='attention'
                           else self.checklist_checked(c,item))
            except (OSError,ValueError) as error:
                if item.get('notice')!=str(error):
                    self.ux.finish_queue(cid,item['id'],item['state'],str(error))
                # Only explicitly modelled nodes may be bypassed.
                if not item['checklist'].get('node'):
                    return
                unavailable=True
                confirmed=False
            if confirmed:
                if item['state']=='attention':
                    self.apply_checklist_directions(c,item)
                self.ux.finish_queue(cid,item['id'],'sent')
                return
            root=project_root(c,self.store.space(c['space']))
            if not item['checklist'].get('node'):
                if unavailable or item['state']=='attention' or safe_pause or not ready(root,item['checklist']):
                    return
            else:
                candidates=[]
                for row in self.ux.checklist_rows(cid,item):
                    try:
                        if ready(root,row['checklist'],row.get('queue_after',[])):
                            candidates.append(row)
                    except (OSError,ValueError) as error:
                        if row.get('notice')!=str(error):
                            self.ux.finish_queue(cid,row['id'],row['state'],str(error))
                candidates.sort(key=lambda row: row.get('queue_priority',0),reverse=True)
                item=next((row for row in candidates if row['state']=='pending'),None)
                if item and self.checklist_checked(c,item):
                    self.ux.finish_queue(cid,item['id'],'sent')
                    return
                if item is None:
                    for row in candidates:
                        cp=row.get('checkpoint') or {}
                        task=cp.get('task') or {}
                        if (row['checklist']['file']!=rows[0]['checklist']['file'] or
                                not cp.get('goal') or cp.get('pending') or task.get('uncertain') or
                                task.get('stop_reason') not in ('supervisor_deferred','no_progress','reported_blocker','model_report_after_error') or
                                cp.get('basis') is None or
                                not set(completion_basis(root,row['checklist']))-set(cp['basis'])):
                            continue
                        item=row
                        resume_checkpoint=True
                        break
                if item is None:return
        elif safe_pause:
            return
        return item,resume_checkpoint
