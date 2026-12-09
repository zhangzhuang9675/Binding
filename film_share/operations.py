"""Read-only, sanitized runtime diagnostics for the Binding workbench."""

from datetime import datetime, timezone
from contextlib import closing
import json
import logging
from pathlib import Path
import re
import sqlite3

from .cas_client import CasClient, CasError
from .followup import task_key


LOGGER = logging.getLogger(__name__)


_STATUSES = {'unknown', 'unconfigured', 'running', 'paused', 'stopped', 'online',
             'offline', 'idle', 'error', 'stale'}
_DRIVES = ('baidu', 'quark')
_ENGINE_DRIVES = ('quark', '115', 'baidu', 'xunlei', 'aliyun', 'uc', '123pan', 'cloud189')


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _error_code(error):
    # Error text from an engine is deliberately not part of the public model.
    if isinstance(error, CasError):
        return 'engine_rejected' if getattr(error, 'status', None) in (400, 401, 403, 404) else 'engine_unreachable'
    if isinstance(error, (OSError, TimeoutError)):
        return 'engine_unreachable'
    return 'engine_unknown'


def _safe_status(value, fallback='unknown'):
    return value if isinstance(value, str) and value in _STATUSES else fallback


def _worker(health, name):
    if health is None:
        return {'name': name, 'status': 'unknown', 'stage': 'unknown',
                'last_heartbeat_at': None, 'last_started_at': None,
                'last_completed_at': None, 'next_check_at': None,
                'error_code': 'worker_unregistered'}
    try:
        state = health.state(name)
    except Exception:
        LOGGER.debug('operations_worker_state_unavailable worker=%s', name)
        state = None
    if not isinstance(state, dict):
        return {'name': name, 'status': 'unknown', 'stage': 'unknown',
                'last_heartbeat_at': None, 'last_started_at': None,
                'last_completed_at': None, 'next_check_at': None,
                'error_code': 'worker_unknown'}
    return {
        'name': name, 'status': _safe_status(state.get('status')),
        'stage': state.get('stage') if isinstance(state.get('stage'), str) else 'unknown',
        'last_heartbeat_at': state.get('last_heartbeat_at'),
        'last_started_at': state.get('last_started_at'),
        'last_completed_at': state.get('last_completed_at'),
        'next_check_at': state.get('next_check_at'),
        'error_code': state.get('error_code') if isinstance(state.get('error_code'), str) else None,
    }


def _scheduler(raw):
    if not isinstance(raw, dict):
        return {'status': 'unknown', 'next_run_at': None, 'running': None, 'jobs': []}
    jobs = []
    for index, item in enumerate(raw.get('jobs', []) if isinstance(raw.get('jobs'), list) else []):
        if not isinstance(item, dict):
            continue
        kind = item.get('kind') if item.get('kind') in ('transfer', 'sync') else 'transfer'
        identifier = item.get('id')
        identifier = identifier if isinstance(identifier, str) and re.fullmatch(r'(transfer|sync):\d{1,6}', identifier) else f'{kind}:{index}'
        jobs.append({
            'id': identifier,
            'kind': kind,
            'next_run_at': item.get('next_run_at') if isinstance(item.get('next_run_at'), str) else None,
            'running': item.get('running') if isinstance(item.get('running'), bool) else None,
        })
    return {
        'status': _safe_status(raw.get('status')),
        'next_run_at': raw.get('next_run_at') if isinstance(raw.get('next_run_at'), str) else None,
        'running': raw.get('running') if isinstance(raw.get('running'), bool) else None,
        'jobs': jobs,
    }


def _week_plan(raw):
    result = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        runweek = item.get('runweek', [])
        if not isinstance(runweek, list):
            runweek = []
        runweek = sorted({day for day in runweek if type(day) is int and 1 <= day <= 7})
        result.append({
            'task_ref': str(item.get('task_ref', ''))[-128:],
            'title': item.get('title', '') if isinstance(item.get('title'), str) else '',
            'drive': item.get('drive') if item.get('drive') in _ENGINE_DRIVES else None,
            'runweek': runweek,
            'schedule': item.get('schedule') if isinstance(item.get('schedule'), str) else '',
            'work_key': item.get('work_key') if isinstance(item.get('work_key'), str) else None,
            'verified_episodes': sorted({n for n in item.get('verified_episodes', [])
                                         if type(n) is int and 1 <= n <= 10000}) if isinstance(item.get('verified_episodes'), list) else [],
            'verified_at': item.get('verified_at') if isinstance(item.get('verified_at'), str) else None,
        })
    return result


def _read_only(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=3)


def _setup(app, sender_state):
    statuses = {name: 'unknown' for name in ('accounts', 'library', 'sources', 'resources', 'groups', 'sender')}
    try:
        service = app.service_id()
        with closing(_read_only(app.web_path)) as db:
            enabled = db.execute('SELECT count(*) FROM remote_accounts WHERE service=? AND present=1 AND enabled=1 AND linked=1', (service,)).fetchone()[0]
            synced = db.execute("SELECT count(*) FROM remote_accounts WHERE service=? AND present=1 AND enabled=1 AND linked=1 AND status='complete'", (service,)).fetchone()[0]
            resources = db.execute('SELECT count(*) FROM discovered_resources WHERE deleted_at IS NULL').fetchone()[0]
            groups = db.execute("SELECT count(*) FROM groups WHERE enabled=1 AND channel='qq'").fetchone()[0]
            raw_sources = db.execute("SELECT value FROM settings WHERE key='resource_sources'").fetchone()
            sources = app.resource_sources({'resource_sources': json.loads(raw_sources[0])} if raw_sources else {})
            sender = db.execute("SELECT value FROM settings WHERE key='sender_token_hash'").fetchone()
            ready = {'accounts': bool(enabled), 'library': bool(synced),
                     'sources': any(isinstance(row, dict) and row.get('enabled', True) is True for row in sources),
                     'resources': bool(resources), 'groups': bool(groups),
                     'sender': sender_state.get('status') == 'online'}
            statuses.update({key: 'complete' if value else 'pending' for key, value in ready.items()})
    except Exception:
        LOGGER.debug('operations_setup_unavailable')
        pass
    hrefs = {'accounts': '#catalog/accounts', 'library': '#catalog', 'sources': '#settings/sources',
             'resources': '#resources/register', 'groups': '#groups', 'sender': '#groups/connections'}
    rows = [{'id': key, 'status': value, 'href': hrefs[key]} for key, value in statuses.items()]
    rows[-1]['paired'] = bool(sender and json.loads(sender[0])) if statuses['sender'] != 'unknown' else None
    return rows


def _drive_capabilities(engine_caps):
    engine_caps = engine_caps if isinstance(engine_caps, dict) else {}
    followup = engine_caps.get('followup_management') is True
    owned = engine_caps.get('owned_shares') is True
    return [{'drive': drive,
             'engine_transfer': drive in engine_caps.get('engine_drives', []),
             'binding_registration': drive in _DRIVES,
             'binding_owned_share': owned and drive in _DRIVES,
             'binding_followup': followup and drive in _DRIVES,
             'binding_notifications': owned and followup and drive in _DRIVES}
            for drive in _ENGINE_DRIVES]


def _verified_progress(app):
    """Project prior complete own-directory evidence, never expected airtimes."""
    try:
        service = app.service_id()
        with closing(_read_only(app.web_path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute('''SELECT f.id,f.work_key,f.account,f.path,f.payload,s.drive,s.task_key,
                    s.complete,s.episode_numbers,s.observed_at FROM followups f
                JOIN destination_snapshots s ON s.followup_id=f.id AND s.service=f.service
                    AND s.work_key=f.work_key AND s.account=f.account
                    AND s.account_fingerprint=f.account_fingerprint AND s.normalized_path=f.path
                WHERE f.service=?
                ORDER BY s.observed_at DESC,s.id DESC LIMIT 1000''', (service,)).fetchall()
            drives = {}
            for target in db.execute('SELECT work_key,account,path,payload FROM followups WHERE service=?', (service,)):
                payload = json.loads(target['payload'])
                drive = payload.get('drive')
                if drive in _DRIVES:
                    drives.setdefault(target['work_key'], []).append({'drive': drive, 'account': target['account'], 'path': target['path']})
            result, seen = [], set()
            resolver = getattr(getattr(app, 'followups', None), 'title_resolver', None)
            for row in rows:
                if row['id'] in seen:
                    continue
                seen.add(row['id'])
                payload = json.loads(row['payload'])
                if (not row['complete'] or not isinstance(payload.get('task'), dict)
                        or task_key(payload['task']) != row['task_key']):
                    continue
                title = payload.get('title', '') if isinstance(payload.get('title'), str) else ''
                title_status = 'snapshot'
                if resolver and drives.get(row['work_key']):
                    try:
                        title = resolver(service, row['work_key'], title, drives[row['work_key']], db)
                        title_status = 'current'
                    except ValueError:
                        LOGGER.debug('operations_title_resolution_needs_review')
                        title_status = 'needs_review'
                episodes = json.loads(row['episode_numbers'])
                result.append({'work_key': row['work_key'], 'title': title, 'title_status': title_status,
                               'drive': row['drive'] if row['drive'] in _DRIVES else None,
                               'episodes': sorted({n for n in episodes if type(n) is int and 1 <= n <= 10000}),
                               'verified_at': row['observed_at']})
        return result
    except Exception:
        LOGGER.debug('operations_verified_progress_unavailable')
        return []


def operations_state(app):
    """Build a browser-safe operations summary using only read-only sources."""
    engine = {'status': 'unconfigured', 'error_code': None, 'scheduler': _scheduler(None),
              'capabilities': {}, 'week_plan': []}
    try:
        credentials = app.credentials()
    except Exception:
        LOGGER.debug('operations_engine_credentials_unavailable')
        credentials = ()
    if (getattr(app, 'engine', None) is not None or
            isinstance(credentials, (tuple, list)) and len(credentials) == 2 and all(credentials)):
        try:
            if not isinstance(credentials, (tuple, list)) or len(credentials) != 2 or not all(isinstance(v, str) and v for v in credentials):
                raise ValueError('engine credentials unavailable')
            raw = CasClient(*credentials).operations_state()
            if not isinstance(raw, dict):
                raise ValueError('engine response invalid')
            engine = {
                'status': _safe_status(raw.get('status'), 'online'),
                'error_code': None,
                'scheduler': _scheduler(raw.get('scheduler')),
                'capabilities': raw.get('capabilities') if isinstance(raw.get('capabilities'), dict) else {},
                'week_plan': _week_plan(raw.get('week_plan')),
            }
        except Exception as error:
            LOGGER.debug('operations_engine_state_unavailable code=%s', _error_code(error))
            engine = {'status': 'unknown', 'error_code': _error_code(error),
                      'scheduler': _scheduler(None), 'capabilities': {}, 'week_plan': []}

    try:
        sender = app.agent_health.state()
    except Exception:
        LOGGER.debug('operations_sender_state_unavailable')
        sender = None
    sender = sender if isinstance(sender, dict) else {}
    sender_state = {
        'status': 'online' if sender.get('online') is True else ('offline' if 'online' in sender else 'unknown'),
        'state': sender.get('state') if sender.get('state') in ('idle', 'sending', 'error', 'offline') else 'unknown',
        'last_seen_at': sender.get('last_seen_at') if isinstance(sender.get('last_seen_at'), str) else None,
    }
    return {
        'checked_at': _now(),
        'components': {
            'web': {'status': 'running'},
            'engine': {'status': engine['status'], 'error_code': engine['error_code']},
            'followup': _worker(getattr(getattr(app, 'followups', None), 'health', None), 'followup'),
            'notifications': _worker(getattr(getattr(app, 'update_notifications', None), 'health', None), 'notifications'),
            'sender': sender_state,
        },
        'engine': {'status': engine['status'], 'error_code': engine['error_code']},
        'scheduler': engine['scheduler'],
        'setup': _setup(app, sender_state),
        'capabilities': {'drives': _drive_capabilities(engine['capabilities'])},
        'week_plan': engine['week_plan'],
        'verified_progress': _verified_progress(app),
    }

