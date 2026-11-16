"""Persistent health and evidence records for follow-up source links."""
import json
from datetime import datetime, timezone

from .web_store import WebStore


SOURCE_STATES = frozenset({'available', 'invalid', 'unavailable', 'auth_required', 'needs_review', 'unknown'})
REPAIR_STATES = frozenset({'pending', 'candidate_verified', 'reconciling', 'active', 'waiting_source',
                           'unavailable', 'needs_review', 'source_replaced', 'failed'})


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _json(value, limit=4000):
    if not isinstance(value, (dict, list)):
        value = {}
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    if len(encoded) <= limit:
        return encoded
    # Never cut a JSON document in the middle of a UTF-8/string token.  Repair
    # evidence is diagnostic, so a bounded marker is preferable to corrupting
    # the whole follow-up state row and making the status page unreadable.
    return json.dumps({'truncated': True}, ensure_ascii=False, separators=(',', ':'))


class SourceHealthStore:
    def __init__(self, path):
        self.path = path
        with WebStore(path):
            pass

    @staticmethod
    def _health(row):
        if row is None:
            return None
        result = dict(row)
        try:
            result['confirmed_progress'] = json.loads(result.get('confirmed_progress') or '{}')
        except (TypeError, ValueError):
            result['confirmed_progress'] = {}
        result['needs_review'] = bool(result.get('needs_review'))
        return result

    @staticmethod
    def _repair(row):
        if row is None:
            return None
        result = dict(row)
        try:
            result['candidate_summary'] = json.loads(result.get('candidate_summary') or '{}')
        except (TypeError, ValueError):
            # Older versions sliced long JSON strings and could leave an
            # incomplete document.  Keep the repair visible and retryable.
            result['candidate_summary'] = {'truncated': True}
        if not isinstance(result['candidate_summary'], dict):
            result['candidate_summary'] = {'truncated': True}
        return result

    def record(self, *, service, followup_id, work_key='', drive='', account='', account_fingerprint='',
               source_url='', status='unknown', error_code='', error='', confirmed_progress=None,
               attempts=None, next_check_at=None, needs_review=False):
        if status not in SOURCE_STATES:
            raise ValueError('来源健康状态不正确')
        now = _now()
        with WebStore(self.path) as store, store.db:
            store.db.execute('''
                INSERT INTO source_link_health(
                    service,followup_id,work_key,drive,account,account_fingerprint,source_url,status,
                    last_checked_at,last_error_code,last_error,confirmed_progress,attempts,next_check_at,
                    needs_review,updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(service,followup_id,drive,account) DO UPDATE SET
                    work_key=excluded.work_key,account_fingerprint=excluded.account_fingerprint,
                    source_url=excluded.source_url,status=excluded.status,last_checked_at=excluded.last_checked_at,
                    last_error_code=excluded.last_error_code,last_error=excluded.last_error,
                    confirmed_progress=excluded.confirmed_progress,
                    attempts=CASE WHEN ? IS NULL THEN source_link_health.attempts ELSE excluded.attempts END,
                    next_check_at=excluded.next_check_at,needs_review=excluded.needs_review,updated_at=excluded.updated_at
            ''', (service, followup_id, work_key, drive, account, account_fingerprint, source_url, status,
                  now, str(error_code or '')[:120], str(error or '')[:1000], _json(confirmed_progress or {}),
                  int(attempts or 0), next_check_at, int(bool(needs_review)), now,
                  attempts))
            row = store.db.execute(
                'SELECT * FROM source_link_health WHERE service=? AND followup_id=? AND drive=? AND account=?',
                (service, followup_id, drive, account)).fetchone()
        return self._health(row)

    def get(self, followup_id, *, service=None):
        with WebStore(self.path) as store:
            if service is None:
                row = store.db.execute(
                    'SELECT * FROM source_link_health WHERE followup_id=? ORDER BY updated_at DESC LIMIT 1',
                    (followup_id,)).fetchone()
            else:
                row = store.db.execute(
                    'SELECT * FROM source_link_health WHERE service=? AND followup_id=? ORDER BY updated_at DESC LIMIT 1',
                    (service, followup_id)).fetchone()
            return self._health(row)

    def start_repair(self, *, service, followup_id, work_key='', drive='', account='', account_fingerprint='',
                     old_task_key='', old_source_url=''):
        now = _now()
        with WebStore(self.path) as store, store.db:
            existing = store.db.execute(
                """SELECT * FROM source_repair_attempts
                   WHERE service=? AND followup_id=? AND old_task_key=?
                     AND result IN ('pending','candidate_verified','reconciling','waiting_source','needs_review')
                   ORDER BY id DESC LIMIT 1""",
                (service, followup_id, old_task_key)).fetchone()
            if existing:
                return self._repair(existing)
            cursor = store.db.execute('''
                INSERT INTO source_repair_attempts(
                    service,followup_id,work_key,drive,account,account_fingerprint,old_task_key,old_source_url,
                    result,created_at,updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ''', (service, followup_id, work_key, drive, account, account_fingerprint,
                  old_task_key, old_source_url, 'pending', now, now))
            row = store.db.execute('SELECT * FROM source_repair_attempts WHERE id=?', (cursor.lastrowid,)).fetchone()
        return self._repair(row)

    def record_candidate(self, repair_id, *, candidate_resource_id=None, candidate_source_url='',
                         candidate_task_key='', summary=None, result='candidate_verified',
                         failure_code='', failure_reason='', attempts=None, verified=False):
        if result not in REPAIR_STATES:
            raise ValueError('来源修复状态不正确')
        now = _now()
        with WebStore(self.path) as store, store.db:
            row = store.db.execute('SELECT id FROM source_repair_attempts WHERE id=?', (repair_id,)).fetchone()
            if row is None:
                raise ValueError('来源修复记录不存在')
            store.db.execute('''UPDATE source_repair_attempts SET candidate_resource_id=?,candidate_source_url=?,
                candidate_task_key=?,candidate_summary=?,result=?,failure_code=?,failure_reason=?,
                attempts=CASE WHEN ? IS NULL THEN attempts ELSE ? END,updated_at=?,verified_at=? WHERE id=?''',
                (candidate_resource_id, candidate_source_url, candidate_task_key, _json(summary or {}), result,
                 str(failure_code or '')[:120], str(failure_reason or '')[:1000], attempts, int(attempts or 0), now,
                 now if verified else None, repair_id))
            updated = store.db.execute('SELECT * FROM source_repair_attempts WHERE id=?', (repair_id,)).fetchone()
        return self._repair(updated)

    def repair_state(self, followup_id, *, service=None):
        with WebStore(self.path) as store:
            params = [followup_id]
            query = 'SELECT * FROM source_repair_attempts WHERE followup_id=?'
            if service is not None:
                query += ' AND service=?'
                params.append(service)
            query += ' ORDER BY id DESC LIMIT 100'
            rows = [self._repair(row) for row in store.db.execute(query, params)]
        return rows
