"""Durable, redacted records for transfer attempts.

The engine remains the source of truth for transfer execution.  This module
only records the local intent, lease and observed outcome so a restart cannot
silently issue the same remote write twice.
"""
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

from .web_store import WebStore
from .status_contract import attach


STATUSES = frozenset({'queued', 'running', 'success', 'failed', 'unknown', 'aborted', 'needs_review'})
TERMINAL_STATUSES = frozenset({'success', 'failed', 'unknown', 'aborted', 'needs_review'})
_SECRET_PATTERNS = (
    (re.compile(r'(?i)(bearer\s+)[^\s,;]+'), r'\1[redacted]'),
    (re.compile(r'(?i)(token|cookie|access[_ -]?code|password|secret)\s*[:=]\s*[^\s,;]+'), r'\1=[redacted]'),
    (re.compile(r'(?i)(https?://[^\s]+)[?&](?:token|cookie|pwd|password|code)=[^\s&]+'), r'\1?[redacted]'),
)
MAX_TEXT = 1000
MAX_JSON = 4000


class RunBusy(RuntimeError):
    """Another active run owns the same destination lease."""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _redact(value):
    text = str(value or '')
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text[:MAX_TEXT]


def _safe_json(value):
    if not isinstance(value, dict):
        return '{}'
    clean = {}
    for key, item in value.items():
        if not isinstance(key, str) or key.lower() in {'token', 'cookie', 'access_code', 'password', 'secret', 'raw_task'}:
            continue
        if isinstance(item, (str, int, float, bool)) or item is None:
            clean[key] = _redact(item) if isinstance(item, str) else item
    return json.dumps(clean, ensure_ascii=False, separators=(',', ':'))[:MAX_JSON]


def operation_key(*, service, work_key, drive, account_fingerprint, source_url, save_path, mode, action):
    raw = '\0'.join(str(item or '') for item in (
        service, work_key, drive, account_fingerprint, source_url, save_path, mode, action
    ))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


class TransferRunStore:
    def __init__(self, path):
        self.path = path
        # WebStore owns migrations; keeping this initialization explicit also
        # makes the class safe for callers that only have a database path.
        with WebStore(path):
            pass

    @staticmethod
    def _row(row, *, include_events=False):
        if row is None:
            return None
        allowed = {
            'id', 'service', 'work_key', 'resource_id', 'drive', 'account',
            'source_url', 'save_path', 'mode', 'run_type', 'action', 'attempt_no',
            'status', 'stage', 'started_at', 'heartbeat_at', 'ended_at',
            'error_code', 'error_message', 'stats', 'created_at', 'reused',
        }
        result = {key: row[key] for key in row.keys() if key in allowed}
        for key in ('source_url', 'error_message'):
            result[key] = _redact(result.get(key, ''))
        result['stats'] = json.loads(result.get('stats') or '{}')
        result['reused'] = False
        if include_events:
            result['events'] = []
        return result

    def start(self, *, service, work_key='', resource_id=None, drive='', account='',
              account_fingerprint='', source_url='', save_path='', mode='once',
              run_type='transfer', action='', task_summary_hash='', retry=False,
              operation_key_value=None):
        if not service:
            raise ValueError('转存服务标识不能为空')
        # A stale queued record can otherwise hold the destination lease
        # forever after a process dies before its first heartbeat.
        self.recover_stale()
        key = operation_key_value or operation_key(
            service=service, work_key=work_key, drive=drive,
            account_fingerprint=account_fingerprint, source_url=source_url,
            save_path=save_path, mode=mode, action=action)
        now = _now()
        with WebStore(self.path) as store, store.db:
            store.db.execute('BEGIN IMMEDIATE')
            latest = store.db.execute(
                'SELECT * FROM transfer_runs WHERE service=? AND operation_key=? ORDER BY attempt_no DESC LIMIT 1',
                (service, key)).fetchone()
            # An expired lease has been isolated by recover_stale and may be
            # safely superseded.  Unknown remains a normal reusable terminal
            # result and is never replayed implicitly.
            if latest is not None and not retry and latest['status'] != 'aborted':
                result = self._row(latest)
                result['reused'] = True
                return result
            if retry or (latest is not None and latest['status'] == 'aborted'):
                attempt_no = (latest['attempt_no'] + 1) if latest is not None else 1
            else:
                attempt_no = 1
            active = store.db.execute(
                """SELECT id FROM transfer_runs
                   WHERE service=? AND work_key=? AND drive=? AND account=? AND save_path=?
                     AND status IN ('queued','running') AND operation_key<>?
                   ORDER BY id DESC LIMIT 1""",
                (service, work_key, drive, account, save_path, key)).fetchone()
            if active:
                raise RunBusy('同一作品、账号和保存目录已有转存运行')
            cursor = store.db.execute(
                '''INSERT INTO transfer_runs(
                    service,work_key,resource_id,drive,account,account_fingerprint,
                    operation_key,task_summary_hash,source_url,save_path,mode,run_type,
                    action,attempt_no,status,stage,started_at,heartbeat_at,stats,created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'queued','queued',NULL,?,?,?)''',
                (service, work_key, resource_id, drive, account, account_fingerprint,
                 key, task_summary_hash, _redact(source_url), _redact(save_path), mode,
                 run_type, action, attempt_no, now, '{}', now))
            run_id = cursor.lastrowid
            store.db.execute(
                'INSERT INTO transfer_run_events(run_id,stage,message,data) VALUES (?,?,?,?)',
                (run_id, 'queued', '已建立转存运行记录', '{}'))
            row = store.db.execute('SELECT * FROM transfer_runs WHERE id=?', (run_id,)).fetchone()
        return attach(self._row(row), "transfer")

    def event(self, run_id, stage, message, data=None):
        if not isinstance(stage, str) or not stage.strip():
            raise ValueError('运行阶段不能为空')
        with WebStore(self.path) as store, store.db:
            row = store.db.execute('SELECT id FROM transfer_runs WHERE id=?', (run_id,)).fetchone()
            if row is None:
                raise ValueError('转存运行记录不存在')
            store.db.execute(
                'INSERT INTO transfer_run_events(run_id,stage,message,data) VALUES (?,?,?,?)',
                (run_id, _redact(stage)[:80], _redact(message), _safe_json(data)))

    def heartbeat(self, run_id):
        now = _now()
        with WebStore(self.path) as store, store.db:
            cursor = store.db.execute(
                "UPDATE transfer_runs SET heartbeat_at=?,stage=CASE WHEN status='queued' THEN 'running' ELSE stage END,status=CASE WHEN status='queued' THEN 'running' ELSE status END,started_at=COALESCE(started_at,?) WHERE id=? AND status IN ('queued','running')",
                (now, now, run_id))
            return bool(cursor.rowcount)

    def finish(self, run_id, status, *, stage=None, error_code='', error_message='', stats=None):
        if status not in STATUSES:
            raise ValueError('转存运行状态不正确')
        now = _now()
        with WebStore(self.path) as store, store.db:
            row = store.db.execute('SELECT * FROM transfer_runs WHERE id=?', (run_id,)).fetchone()
            if row is None:
                raise ValueError('转存运行记录不存在')
            if row['status'] in TERMINAL_STATUSES and row['status'] != status:
                raise ValueError('转存运行已结束，不能覆盖结果')
            store.db.execute(
                '''UPDATE transfer_runs SET status=?,stage=?,heartbeat_at=?,ended_at=?,
                   error_code=?,error_message=?,stats=?,started_at=COALESCE(started_at,?) WHERE id=?''',
                (status, _redact(stage or status)[:80], now, now if status in TERMINAL_STATUSES else None,
                 _redact(error_code)[:120], _redact(error_message), _safe_json(stats), now, run_id))
            store.db.execute(
                'INSERT INTO transfer_run_events(run_id,stage,message,data) VALUES (?,?,?,?)',
                (run_id, _redact(stage or status)[:80], _redact(error_message or ('运行状态：' + status)), _safe_json(stats)))
            result = store.db.execute('SELECT * FROM transfer_runs WHERE id=?', (run_id,)).fetchone()
        return attach(self._row(result), "transfer")

    def recover_stale(self, now=None, lease_seconds=120):
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        cutoff = (current - timedelta(seconds=lease_seconds)).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        stamp = current.isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        with WebStore(self.path) as store, store.db:
            rows = store.db.execute(
                "SELECT id FROM transfer_runs WHERE status IN ('queued','running') AND COALESCE(heartbeat_at,created_at)<?",
                (cutoff,)).fetchall()
            for row in rows:
                store.db.execute(
                    "UPDATE transfer_runs SET status='aborted',stage='recovery',ended_at=?,heartbeat_at=?,error_code='stale_lease',error_message='服务重启后发现过期运行租约' WHERE id=? AND status IN ('queued','running')",
                    (stamp, stamp, row['id']))
                store.db.execute(
                    'INSERT INTO transfer_run_events(run_id,stage,message,data) VALUES (?,?,?,?)',
                    (row['id'], 'recovery', '服务重启后隔离过期运行，未自动重放远程写操作', '{}'))
        return len(rows)

    def get(self, run_id, *, include_events=False):
        with WebStore(self.path) as store:
            row = store.db.execute('SELECT * FROM transfer_runs WHERE id=?', (run_id,)).fetchone()
            result = self._row(row, include_events=include_events)
            if result is not None:
                result = attach(result, "transfer")
            if result is not None and include_events:
                events = store.db.execute(
                    'SELECT id,stage,message,data,created_at FROM transfer_run_events WHERE run_id=? ORDER BY id',
                    (run_id,)).fetchall()
                result['events'] = [{**dict(event), 'message': _redact(event['message']),
                                     'data': json.loads(event['data'] or '{}')} for event in events]
            return result

    def list(self, work_key=None, limit=100):
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError('运行记录数量不正确')
        with WebStore(self.path) as store:
            if work_key is None:
                rows = store.db.execute(
                    'SELECT * FROM transfer_runs ORDER BY id DESC LIMIT ?', (limit,)).fetchall()
            else:
                rows = store.db.execute(
                    'SELECT * FROM transfer_runs WHERE work_key=? ORDER BY id DESC LIMIT ?',
                    (work_key, limit)).fetchall()
            return [attach(self._row(row), "transfer") for row in rows]
