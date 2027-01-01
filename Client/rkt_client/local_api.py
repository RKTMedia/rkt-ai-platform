"""Read-only local JSON API over the client's current-user Qt IPC socket."""
import argparse
import hashlib
import json
import os
import sys

from PySide6 import QtCore as C, QtNetwork as N

from . import __version__, settings
from .portable import clean

MAX_LINE = 16 * 1024
MAX_EVENTS = 200


def endpoint_name(root=None):
    root = root or settings.ROOT
    digest = hashlib.sha256(str(root.resolve()).casefold().encode()).hexdigest()[:26]
    return 'rkt-ai-' + digest


def _integer(value, default, low, high):
    if type(value) is not int:
        value = default
    return max(low, min(high, value))


def _event(seq, event):
    kind = event.get('kind')
    result = {'seq': seq, 'kind': kind, 'at': event.get('at')}
    if kind in ('activity', 'answer') and isinstance(event.get('text'), str):
        result['text'] = clean(event['text'], 4000)
    elif kind in ('tool_start', 'tool_result'):
        name = event.get('name') or event.get('tool')
        if isinstance(name, str):
            result['name'] = name[:120]
        detail = event.get('detail')
        if kind == 'tool_start' and isinstance(detail, str):
            result['detail'] = clean(detail, 4000)
        if kind == 'tool_result':
            if type(event.get('ok')) is bool:
                result['ok'] = event['ok']
            for key in ('exit_code', 'duration'):
                value = event.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    result[key] = value
            if isinstance(event.get('error'), str):
                result['error'] = clean(event['error'], 1000)
            if isinstance(event.get('text'), str):
                result['output'] = clean(event['text'], 4000)
    elif kind in ('terminal', 'task_state'):
        for key in ('status', 'reason', 'steps', 'budget'):
            value = event.get(key)
            if isinstance(value, str):
                result[key] = clean(value, 500)
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                result[key] = value
    elif kind == 'usage' and isinstance(event.get('usage'), dict):
        result['usage'] = {
            key: value for key, value in event['usage'].items()
            if key in ('prompt_tokens', 'completion_tokens', 'wall_seconds', 'tokens_per_second')
            and isinstance(value, (int, float)) and not isinstance(value, bool)
        }
    return result


def dispatch(workspace, request):
    """Handle a bounded read-only request against the live in-process Store."""
    if not isinstance(request, dict) or not isinstance(request.get('method'), str):
        raise ValueError('Expected a JSON object with a method')
    method = request['method']
    store = workspace.store
    if method == 'status':
        chats = store.chat_summaries()
        counts = {}
        for chat in chats:
            state = str(chat.get('status') or 'unknown')
            counts[state] = counts.get(state, 0) + 1
        return {'version': __version__, 'pid': os.getpid(), 'chats': len(chats), 'states': counts}
    if method == 'chats':
        limit = _integer(request.get('limit'), 50, 1, 200)
        rows = store.chat_summaries()[:limit]
        result = []
        for chat in rows:
            item = {key: chat.get(key) for key in ('id', 'title', 'mode', 'execution', 'status', 'compute', 'created')}
            progress = chat.get('task_progress')
            if isinstance(progress, dict):
                item['progress'] = {
                    key: progress[key] for key in ('steps', 'started')
                    if isinstance(progress.get(key), (int, float)) and not isinstance(progress.get(key), bool)
                }
                item['permission_pending'] = bool(progress.get('permission_continuations'))
                item['uncertain'] = bool(progress.get('uncertain'))
            if isinstance(chat.get('pending'), dict) and isinstance(chat['pending'].get('kind'), str):
                item['pending_kind'] = chat['pending']['kind']
            result.append(item)
        return {'chats': result}
    if method == 'events':
        chat_id = request.get('chat')
        if not isinstance(chat_id, str) or not chat_id or len(chat_id) > 128:
            raise ValueError('A chat id is required')
        store.chat_summary(chat_id)
        after = _integer(request.get('after'), 0, 0, 2**63 - 1)
        limit = _integer(request.get('limit'), 64, 1, MAX_EVENTS)
        rows = store.events_batch(chat_id, after, limit)
        events = [_event(seq, event) for seq, event in rows]
        return {'chat': chat_id, 'after': after, 'cursor': rows[-1][0] if rows else after, 'events': events}
    raise ValueError('Supported methods: status, chats, events')


class LocalApiServer:
    """Shares the existing single-instance pipe, restricted to this Windows user."""
    def __init__(self, workspace, name=None):
        self.workspace = workspace
        self.name = name or endpoint_name()
        self.server = N.QLocalServer()
        self.server.setSocketOptions(N.QLocalServer.SocketOption.UserAccessOption)
        N.QLocalServer.removeServer(self.name)
        self.server.newConnection.connect(self._accept)
        if not self.server.listen(self.name):
            raise RuntimeError(clean(self.server.errorString(), 500))

    def _accept(self):
        while self.server.hasPendingConnections():
            sock = self.server.nextPendingConnection()
            if sock is None:
                return
            sock._rkt_api_buffer = bytearray()
            sock.readyRead.connect(lambda s=sock: self._receive(s))
            sock.disconnected.connect(sock.deleteLater)
            if sock.bytesAvailable():
                self._receive(sock)

    def _receive(self, sock):
        buffer = sock._rkt_api_buffer
        buffer.extend(bytes(sock.readAll()))
        if bytes(buffer) == b'activate':
            self.workspace.window.restore_from_tray()
            sock.disconnectFromServer()
            return
        if len(buffer) > MAX_LINE:
            self._reply(sock, {'ok': False, 'error': 'Request too large'})
            return
        if b'\n' not in buffer:
            return
        line, extra = bytes(buffer).split(b'\n', 1)
        if extra.strip():
            self._reply(sock, {'ok': False, 'error': 'Only one request is accepted per connection'})
            return
        try:
            result = dispatch(self.workspace, json.loads(line.decode('utf-8')))
            self._reply(sock, {'ok': True, 'data': result})
        except Exception as exc:
            self._reply(sock, {'ok': False, 'error': clean(exc, 1000)})

    @staticmethod
    def _reply(sock, payload):
        sock.write(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n')
        sock.flush()
        sock.disconnectFromServer()

    def close(self):
        self.server.close()
        N.QLocalServer.removeServer(self.name)


def call(method, *, chat=None, after=0, limit=None, timeout_ms=5000, name=None):
    app = C.QCoreApplication.instance()
    if app is None:
        app = C.QCoreApplication([sys.argv[0]])
    sock = N.QLocalSocket()
    sock.connectToServer(name or endpoint_name())
    if not sock.waitForConnected(timeout_ms):
        raise ConnectionError('Client local API connection failed: ' + clean(sock.errorString(), 500))
    request = {'method': method}
    if chat is not None:
        request['chat'] = chat
    if after:
        request['after'] = after
    if limit is not None:
        request['limit'] = limit
    wire = json.dumps(request, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n'
    if sock.write(wire) != len(wire):
        raise ConnectionError('Client local API request write failed: ' + clean(sock.errorString(), 500))
    response = bytearray()
    while b'\n' not in response:
        if sock.bytesAvailable():
            response.extend(bytes(sock.readAll()))
        elif not sock.waitForReadyRead(timeout_ms):
            if sock.bytesAvailable():
                response.extend(bytes(sock.readAll()))
            else:
                raise TimeoutError('Client local API response timed out')
        else:
            response.extend(bytes(sock.readAll()))
        if len(response) > 1024 * 1024:
            raise ValueError('Client local API response too large')
    payload = json.loads(bytes(response).split(b'\n', 1)[0].decode('utf-8'))
    if not payload.get('ok'):
        raise RuntimeError(payload.get('error', 'Client local API request failed'))
    return payload['data']


def main(argv=None):
    parser = argparse.ArgumentParser(description='Read-only RKT AI Client local monitor API')
    parser.add_argument('method', choices=('status', 'chats', 'events'))
    parser.add_argument('--chat')
    parser.add_argument('--after', type=int, default=0)
    parser.add_argument('--limit', type=int)
    args = parser.parse_args(argv)
    try:
        if args.method == 'events' and not args.chat:
            parser.error('events requires --chat <id>')
        result = call(args.method, chat=args.chat, after=args.after, limit=args.limit)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(clean(exc, 1000), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
