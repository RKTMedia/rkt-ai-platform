"""Live, no-side-effect Desktop API restart-recovery acceptance.

Run `prepare`, restart the selected compute service while its disposable chat is
running, then run `verify`. Authentication is read from the selected Client's
DPAPI profile; this script never prints or stores credential material.
"""
import argparse
import base64
import json
import sys
import tempfile
import time
from pathlib import Path


def connect(client_root, profile_id):
    sys.path.insert(0, str(Path(client_root).resolve()))
    from rkt_client import settings
    from rkt_client.api import Api

    profiles = settings.load().get('compute_profiles', {})
    profile = profiles.get(profile_id) if isinstance(profiles, dict) else None
    if not isinstance(profile, dict) or profile.get('kind') != 'managed':
        raise ValueError('Managed compute profile was not found in Client settings')
    try:
        device_token = settings.crypt(base64.b64decode(profile['token'], validate=True), False).decode()
    except Exception:
        raise ValueError('Client profile has no usable DPAPI-protected device token') from None

    session = settings.restore_session(profile) if profile.get('mfa') else device_token
    if not session and profile.get('mfa'):
        import importlib.util
        helper = Path(__file__).with_name('Test-DesktopApi.py')
        spec = importlib.util.spec_from_file_location('rkt_desktop_api_acceptance', helper)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        session = Api(profile['address'], device_token).login(
            module.enrolled_totp(settings, profile)
        ).get('session_token', '')
    if not session:
        raise RuntimeError('Client could not establish a Desktop API session')
    return Api(profile['address'], session), profile


def state_path(profile_id, supplied):
    if supplied:
        return Path(supplied).resolve()
    return Path(tempfile.gettempdir()) / ('rkt-desktop-recovery-' + profile_id + '.json')


def prepare(api, profile, path, words):
    status = api.call('/desktop/v1/status', timeout=20)
    lifecycle = status.get('lifecycle') or {}
    if any(lifecycle.get(key, 0) for key in ('active_jobs', 'queued', 'direct_requests')):
        raise RuntimeError('Compute queue is occupied; no recovery job was submitted')

    chat = api.call('/desktop/v1/chats', {
        'title': 'Disposable restart-recovery acceptance',
        'mode': 'assistant',
        'permissions': 'readonly',
        'context': 32768,
        'supervisor_enabled': False,
        'limits': {'steps': 8, 'seconds': 1800},
    }, timeout=30)
    task = (
        'This is a no-tools recovery acceptance. Do not use any tools, create files, or claim to have changed anything. '
        'Write a detailed, coherent technical explanation of how an operator should diagnose a slow software service. '
        f'Use about {words} words with numbered sections, concrete diagnostic reasoning, and a concise final summary. '
        'Keep the full answer in this chat; do not ask questions or stop after an outline. '
        'Include this exact marker in both the first sentence and final line: RKT_DESKTOP_RESTART_RECOVERY_6E3A91.'
    )
    job = api.call('/desktop/v1/chats/' + chat['id'] + '/turn', {'task': task}, timeout=30)
    record = {
        'compute': profile.get('label', profile.get('id')),
        'address': profile.get('address'),
        'domain': profile.get('domain'),
        'chat_id': chat['id'],
        'job_id': job['id'],
        'created_at': time.time(),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
    deadline = time.monotonic() + 15
    latest = None
    while time.monotonic() < deadline:
        current = api.call('/desktop/v1/status', timeout=20)
        latest = next((row for row in current.get('jobs', []) if row.get('id') == job['id']), None)
        if latest and latest.get('state') == 'running':
            # A turn can finish, fail or be stopped while its checkpoint settles.
            time.sleep(2)
            current = api.call('/desktop/v1/status', timeout=20)
            latest = next((row for row in current.get('jobs', []) if row.get('id') == job['id']), None)
            if not latest or latest.get('state') != 'running':
                break
            return {'phase': 'prepared', 'state_file': str(path), 'chat_id': chat['id'],
                    'job_id': job['id'], 'job_state': latest.get('state'),
                    'queue': current.get('lifecycle')}
        if latest and latest.get('state') in ('done', 'failed', 'cancelled', 'interrupted', 'stop_requested'):
            break
        time.sleep(.2)
    return {'phase': 'not_running', 'state_file': str(path), 'chat_id': chat['id'],
            'job_id': job['id'], 'job_state': (latest or {}).get('state', 'unknown'),
            'queue': (current.get('lifecycle') if 'current' in locals() else {})}


def verify(api, path, timeout):
    record = json.loads(path.read_text(encoding='utf-8'))
    deadline = time.monotonic() + timeout
    job = None
    snapshot = None
    while time.monotonic() < deadline:
        status = api.call('/desktop/v1/status', timeout=20)
        job = next((row for row in status.get('jobs', []) if row.get('id') == record['job_id']), None)
        snapshot = api.call('/desktop/v1/chats/' + record['chat_id'] + '?after=0', timeout=20)
        if job and job.get('state') in ('done', 'failed', 'cancelled', 'interrupted'):
            break
        time.sleep(2)
    if not job:
        raise RuntimeError('Restart-recovery job is not visible to its original owner')
    events = snapshot.get('events', [])
    user_turns = [event for event in events if event.get('kind') == 'user'
                  and event.get('job') == record['job_id']]
    turn = next((row for row in snapshot.get('turns', []) if row.get('id') == record['job_id']), {})
    session_status = turn.get('session_status')
    answer_text = ''.join(str(event.get('text', '')) for event in events
                          if event.get('kind') in ('answer', 'text'))
    has_marker = 'RKT_DESKTOP_RESTART_RECOVERY_6E3A91' in answer_text
    report = {
        'phase': 'verified', 'compute': record['compute'], 'domain': record['domain'],
        'chat_id': record['chat_id'], 'job_id': record['job_id'], 'job_state': job.get('state'),
        'session_status': session_status, 'user_turn_count': len(user_turns),
        'answer_marker_present': has_marker, 'answer_chars': len(answer_text), 'queue': status.get('lifecycle'),
        'elapsed_seconds': round(time.time() - record['created_at'], 2),
    }
    if (job.get('state') != 'done' or session_status not in ('done', 'responded')
            or len(user_turns) != 1 or not has_marker):
        raise RuntimeError('Restart-recovery acceptance failed: ' + json.dumps(report, ensure_ascii=False))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('prepare', 'verify'))
    parser.add_argument('--client-root', default=r'%PROGRAMDATA%\RKT AI\tools\RKT-AI-Client')
    parser.add_argument('--compute', required=True)
    parser.add_argument('--state-file')
    parser.add_argument('--timeout', type=int, default=1800)
    parser.add_argument('--response-words', type=int, default=2200)
    args = parser.parse_args()
    if not 30 <= args.timeout <= 3600:
        parser.error('--timeout must be 30–3600 seconds')
    if not 250 <= args.response_words <= 2800:
        parser.error('--response-words must be 250–2800')
    try:
        api, profile = connect(args.client_root, args.compute)
        path = state_path(args.compute, args.state_file)
        result = prepare(api, profile, path, args.response_words) if args.phase == 'prepare' else verify(api, path, args.timeout)
        print(json.dumps(result, ensure_ascii=False))
        if result.get('phase') not in ('prepared', 'verified'):
            raise SystemExit(2)
    except Exception as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)


if __name__ == '__main__':
    main()
