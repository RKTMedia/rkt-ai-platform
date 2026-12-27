"""Shared window, action and chat interaction policy (no extra agent engine)."""
import time
from pathlib import Path
from .compute import Managed,check_scope
from .ux_store import ACTIVE
from .portable import clean


def controls(chat,active,sending=False,stopping=False):
    if not chat:return False,False,False,False
    status=chat.get('status');remote=bool(chat.get('remote_id') or chat.get('pending_submission'))
    recover=remote and status in ACTIVE and not active
    return (not sending and not stopping and (active or recover or status not in ACTIVE),
            not stopping and (active or remote and status in ('running','queued','stop_requested')),
            not active and not sending and not stopping and not chat.get('pending_submission') and status in ('paused','interrupted','failed'),
            not active and not sending and status not in ACTIVE and not chat.get('pending_submission'))

class InteractionMixin:
    def release_action(self,key):
        if key in self._action_pending:
            n=self._action_pending[key]-1
            if n:self._action_pending[key]=n
            else:self._action_pending.pop(key,None)
    def edit_message(self,text=None):
        if not self.cid:return
        cid=self.cid;c=self.store.chat_summary(cid)
        if self.runs.active(cid) or c['status'] in ACTIVE:return self.status.set('Завершите текущую задачу перед повторной отправкой')
        if text is None:
            before=None
            while True:
                page=self.store.event_page(cid,before)
                if not page:return self.status.set('Нет сообщений для повторения')
                found=next((x.get('text','') for _,x in reversed(page) if x.get('kind')=='user'),None)
                if found is not None:text=found;break
                before=page[0][0]
        if self.input.toPlainText().strip() and not self.confirm('Черновик','Заменить текущий черновик выбранным сообщением?'):return
        self.input.clear();self.input.setPlainText(text);self.cache_composer();self.input.setFocus();self.status.set('Измените текст и отправьте как новый запрос. Исходная история сохранена.')
    def open_chat_artifact(self,ident):
        if self.select_artifact(ident):self.preview_artifact()

    def save_chat_artifact(self,ident):
        if self.select_artifact(ident):self.download()

# Human-facing enum labels are separate from stable API/config values.
ENUM_LABELS={'managed':'RKT AI Server','openai':'Совместимый OpenAI API','client':'Клиент','server':'Сервер','assistant':'Assistant · диалог','professional':'Professional · инженер','quality':'Media · качество','fast':'Media · скорость','readonly':'Только чтение','workspace':'В пределах проекта','confirm':'Подтверждать изменения','full':'Полный доступ','default':'По умолчанию','high':'Высокий','medium':'Средний','low':'Низкий','auto':'Автоматически','off':'Выключено','image':'Изображение','video':'Видео','none':'Нет','Dark':'Тёмная','Light':'Светлая','System':'Как в системе','Blue':'Синий','Indigo':'Индиго','Emerald':'Изумрудный','Violet':'Фиолетовый','Amber':'Янтарный','Rose':'Розовый','Teal':'Бирюзовый','network':'Сеть','project':'Проект','repository':'Репозиторий','deployment':'Развёртывание','decision':'Решение','note':'Заметка'}

