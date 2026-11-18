"""Durable, redacted records for the bundled engine's manual runs."""
import json
import re
from datetime import datetime, timedelta, timezone

from .web_store import WebStore


MAX_LOG = 100_000
_SECRET = re.compile(r'(?i)(token|cookie|password|passwd|secret|authorization|access[_-]?code)\s*[:=]\s*[^\s,;&]+')
_URL_SECRET = re.compile(r'(?i)([?&](?:token|cookie|password|pwd|code)=)[^&\s]+')


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _redact(value):
    text = str(value or '')
    text = _SECRET.sub(lambda match: f'{match.group(1)}=[redacted]', text)
    text = _URL_SECRET.sub(r'\1[redacted]', text)
    return text


class EngineRunStore:
    def __init__(self, path):
        self.path = path
        with WebStore(path):
            pass

    def start(self, *, task_count=0, task_context=None):
        if type(task_count) is not int or task_count < 0:
            raise ValueError('任务数量不正确')
        if task_context is None:
            task_context = []
        if not isinstance(task_context, list) or len(task_context) > 500:
            raise ValueError('任务上下文不正确')
        safe_context = []
        for item in task_context:
            if not isinstance(item, dict):
                continue
            row = {}
            for key in ('task_uid', 'taskname', 'account_name', 'drive_type', 'savepath'):
                value = item.get(key)
                if isinstance(value, str) and len(value) <= 500:
                    row[key] = value
            if row:
                safe_context.append(row)
        now = _now()
        with WebStore(self.path) as store, store.db:
            cursor = store.db.execute(
                '''INSERT INTO engine_runs(task_count,task_context,status,stage,started_at,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?)''',
                (task_count, json.dumps(safe_context, ensure_ascii=False, separators=(',', ':')), 'running', 'streaming', now, now, now))
            return cursor.lastrowid

    def append(self, run_id, text):
        if type(run_id) is not int or run_id < 1 or not isinstance(text, str):
            raise ValueError('运行输出格式不正确')
        with WebStore(self.path) as store, store.db:
            row = store.db.execute('SELECT log_tail FROM engine_runs WHERE id=?', (run_id,)).fetchone()
            if not row:
                raise ValueError('运行记录不存在')
            tail = (row['log_tail'] or '') + _redact(text)
            store.db.execute('UPDATE engine_runs SET log_tail=?,stage=?,updated_at=? WHERE id=? AND status=?',
                             (tail[-MAX_LOG:], 'streaming', _now(), run_id, 'running'))

    def finish(self, run_id, status, error=''):
        if type(run_id) is not int or run_id < 1 or status not in {'success', 'unknown', 'failed'} or not isinstance(error, str):
            raise ValueError('运行结束状态不正确')
        now = _now()
        with WebStore(self.path) as store, store.db:
            changed = store.db.execute(
                '''UPDATE engine_runs SET status=?,stage='finished',error_message=?,ended_at=?,updated_at=?
                   WHERE id=? AND status='running' ''',
                (status, _redact(error)[:2000], now, now, run_id)).rowcount
            if changed != 1:
                row = store.db.execute('SELECT status FROM engine_runs WHERE id=?', (run_id,)).fetchone()
                if not row:
                    raise ValueError('运行记录不存在')
            return self._row(store.db.execute('SELECT * FROM engine_runs WHERE id=?', (run_id,)).fetchone())

    @staticmethod
    def _row(row):
        if row is None:
            return None
        result = {key: row[key] for key in row.keys()}
        raw_context = result.get('task_context', '[]')
        try:
            context = json.loads(raw_context) if isinstance(raw_context, str) else raw_context
        except (TypeError, ValueError):
            context = []
        result['task_context'] = context if isinstance(context, list) else []
        return result

    def get(self, run_id):
        if type(run_id) is not int or run_id < 1:
            raise ValueError('运行记录标识不正确')
        with WebStore(self.path) as store:
            return self._row(store.db.execute('SELECT * FROM engine_runs WHERE id=?', (run_id,)).fetchone())

    def list(self, limit=20):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('运行记录数量不正确')
        with WebStore(self.path) as store:
            return [self._row(row) for row in store.db.execute(
                'SELECT * FROM engine_runs ORDER BY id DESC LIMIT ?', (limit,))]

    def recover_stale(self, max_age_seconds=120):
        """Mark runs left behind by a crashed/disconnected process as unknown.

        A running row is never silently changed to success.  Recovery only
        makes the uncertainty visible after a bounded grace period, so a
        restart cannot leave the UI showing an eternal "running" record.
        """
        if type(max_age_seconds) is not int or max_age_seconds < 1:
            raise ValueError('运行恢复时间不正确')
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=max_age_seconds)).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        now = _now()
        with WebStore(self.path) as store, store.db:
            changed = store.db.execute(
                '''UPDATE engine_runs
                   SET status='unknown', stage='recovered',
                       error_message=?, ended_at=?, updated_at=?
                   WHERE status='running' AND updated_at < ?''',
                ('服务重启或连接中断，运行结果待核对', now, now, cutoff)).rowcount
            return changed
