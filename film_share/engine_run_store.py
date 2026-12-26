"""Durable, redacted records for the bundled engine's manual runs."""
import json
import re
from datetime import datetime, timedelta, timezone

from .web_store import WebStore


MAX_LOG = 100_000
_SECRET = re.compile(r'(?i)(token|cookie|password|passwd|secret|authorization|access[_-]?code)\s*[:=]\s*[^\s,;&]+')
_URL_SECRET = re.compile(r'(?i)([?&](?:token|cookie|password|pwd|code)=)[^&\s]+')
_TASK_FAILURE = re.compile(r'《(?P<name>[^》\r\n]{1,500})》执行异常[：:]\s*(?P<message>[^\r\n]*)')
_TASK_SKIP = re.compile(r'(?:无法找到匹配的账户(?:，|,)?跳过任务|任务不在运行周期内，跳过|定时运行跳过|来源已暂停|分享链接.*失效.*跳过|已跳过\s*\d+\s*条来源已失效的任务)')

# Provider listings are read-only preflight work.  A transient or incomplete
# listing must be recoverable and must never be reported as a failed transfer.
# Keep this mapping deliberately narrow so invalid/expired shares remain hard
# failures and do not get retried forever.
_RECOVERABLE_ERRORS = (
    ('destination_unverified', '目标目录未核实', 'destination_scan', '刷新网盘目录后重试'),
    ('destination_unverified', '目标目录未能完整核对', 'destination_scan', '刷新网盘目录后重试'),
    ('destination_unverified', '目标目录身份已变化', 'destination_scan', '刷新网盘目录后重试'),
    ('destination_unverified', '目标目录未读完整', 'destination_scan', '刷新网盘目录后重试'),
    ('source_unverified', '来源目录未能完整核对', 'source_scan', '重新核对来源后重试'),
    ('source_unverified', '来源目录未读完整', 'source_scan', '重新核对来源后重试'),
    ('registration_unverified', '无法核对作品登记', 'registration_check', '刷新作品登记后重试'),
    ('registration_unverified', '登记任务的来源、账号、版本或目标目录已变化', 'registration_check', '刷新任务关联后重试'),
    ('registration_unverified', '作品、账号或保存目录已变化', 'registration_check', '刷新任务关联后重试'),
    ('scan_incomplete', '目录正在核对或转存', 'destination_scan', '等待当前核对完成后重试'),
)


def classify_engine_error(error):
    """Classify a sanitized engine failure for a resumable operator state."""
    text = str(error or '')
    for code, marker, phase, action in _RECOVERABLE_ERRORS:
        if marker in text:
            return {
                'status': 'waiting_verification',
                'phase': phase,
                'error_code': code,
                'retryable': True,
                'next_action': action,
            }
    return {
        'status': 'failed',
        'phase': 'execution',
        'error_code': 'engine_task_failed',
        'retryable': False,
        'next_action': '核对任务错误后再重试',
    }


def _task_result_rows(context, log_tail, overall_status, error, error_code,
                      retryable, next_action):
    """Build redacted per-task results from the bounded engine output.

    The bundled engine writes human-readable task names rather than a private
    task payload.  We only use the explicit ``《name》执行异常`` marker when it
    exists.  An unscoped failure is kept as ``unknown`` for a multi-task run so
    one task is never blamed for another task's provider response.
    """
    if not isinstance(context, list):
        return []
    output = str(log_tail or '')
    failures = list(_TASK_FAILURE.finditer(output))
    has_unscoped_issue = bool(_TASK_SKIP.search(output) or ('任务执行异常' in output and not failures))
    names = [item.get('taskname') for item in context if isinstance(item, dict)]

    def safe_message(value):
        return _redact(value)[:500]

    def row_for(item, *, status, phase, code, message, can_retry, action):
        row = {'status': status, 'phase': phase, 'error_code': code,
               'message': safe_message(message), 'retryable': bool(can_retry),
               'next_action': safe_message(action)}
        for key in ('task_uid', 'taskname'):
            value = item.get(key) if isinstance(item, dict) else None
            if isinstance(value, str) and value:
                row[key] = value[:500]
        return row

    rows = []
    for item in context:
        if not isinstance(item, dict):
            continue
        name = item.get('taskname') if isinstance(item.get('taskname'), str) else ''
        match = None if names.count(name) != 1 else next((candidate for candidate in reversed(failures)
                      if candidate.group('name') == name), None)
        if match:
            message = match.group('message') or error or '引擎报告任务失败'
            classified = classify_engine_error(message)
            rows.append(row_for(item, status=classified['status'],
                                phase=classified['phase'],
                                code=classified['error_code'],
                                message=message,
                                can_retry=classified['retryable'],
                                action=classified['next_action']))
            continue

        if overall_status == 'success' and has_unscoped_issue:
            rows.append(row_for(item, status='unknown', phase='reconcile',
                                code='task_result_unmatched',
                                message='批次输出包含跳过或未归属异常，无法安全确认此任务结果',
                                can_retry=True, action='核对该任务目录后再决定是否重试'))
        elif overall_status == 'success':
            rows.append(row_for(item, status='success', phase='execution',
                                code='', message='引擎输出已结束，仍需核对网盘实际新增内容',
                                can_retry=False, action='核对网盘目录'))
        elif overall_status == 'waiting_verification':
            rows.append(row_for(item, status='waiting_verification',
                                phase='reconcile', code=error_code or 'preflight_unverified',
                                message=error or '前置核验未完成', can_retry=True,
                                action=next_action or '完成目录核验后重试'))
        elif overall_status == 'failed' and len(context) == 1:
            classified = classify_engine_error(error)
            rows.append(row_for(item, status=classified['status'],
                                phase=classified['phase'],
                                code=classified['error_code'],
                                message=error or '引擎任务失败',
                                can_retry=classified['retryable'],
                                action=classified['next_action']))
        else:
            rows.append(row_for(item, status='unknown', phase='reconcile',
                                code=error_code or 'task_result_unmatched',
                                message=(error or '运行结果未能安全对应到单个任务'),
                                can_retry=True,
                                action=next_action or '核对各任务后再决定是否重试'))
    return rows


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
                '''INSERT INTO engine_runs(task_count,task_context,status,stage,phase,error_code,retryable,next_action,task_results,started_at,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                (task_count, json.dumps(safe_context, ensure_ascii=False, separators=(',', ':')), 'running', 'streaming',
                 'preflight', '', 0, '等待引擎返回运行结果', '[]', now, now, now))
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

    def finish(self, run_id, status, error='', *, phase=None, error_code='', retryable=False,
               next_action='', task_results=None):
        if (type(run_id) is not int or run_id < 1
                or status not in {'success', 'unknown', 'failed', 'waiting_verification', 'partial_failed'}
                or not isinstance(error, str)):
            raise ValueError('运行结束状态不正确')
        if phase is not None and (not isinstance(phase, str) or len(phase) > 80):
            raise ValueError('运行阶段不正确')
        if not isinstance(error_code, str) or len(error_code) > 120:
            raise ValueError('运行错误码不正确')
        if type(retryable) is not bool:
            raise ValueError('运行重试标记不正确')
        if not isinstance(next_action, str) or len(next_action) > 240:
            raise ValueError('运行下一步不正确')
        if task_results is not None and (not isinstance(task_results, list) or len(task_results) > 500):
            raise ValueError('任务结果不正确')
        now = _now()
        with WebStore(self.path) as store, store.db:
            row = store.db.execute(
                'SELECT log_tail,task_context FROM engine_runs WHERE id=?', (run_id,)).fetchone()
            if not row:
                raise ValueError('运行记录不存在')
            try:
                context = json.loads(row['task_context'] or '[]')
            except (TypeError, ValueError):
                context = []
            if task_results is None:
                safe_results = _task_result_rows(
                    context if isinstance(context, list) else [], row['log_tail'],
                    status, error, error_code, retryable, next_action)
            else:
                safe_results = []
                for item in task_results:
                    if isinstance(item, dict):
                        clean = {}
                        for key in ('task_uid', 'taskname', 'status', 'phase',
                                    'error_code', 'message', 'next_action'):
                            value = item.get(key)
                            if isinstance(value, str):
                                clean[key] = _redact(value)[:500]
                        if 'retryable' in item:
                            clean['retryable'] = bool(item['retryable'])
                        safe_results.append(clean)
            effective_status = status
            if status == 'success' and safe_results:
                result_statuses = {item.get('status') for item in safe_results if isinstance(item, dict)}
                if 'waiting_verification' in result_statuses:
                    effective_status = 'waiting_verification'
                elif 'failed' in result_statuses or 'partial_failed' in result_statuses:
                    effective_status = 'partial_failed'
                elif 'unknown' in result_statuses:
                    effective_status = 'unknown'
            changed = store.db.execute(
                '''UPDATE engine_runs SET status=?,stage='finished',phase=?,error_code=?,retryable=?,next_action=?,task_results=?,error_message=?,ended_at=?,updated_at=?
                   WHERE id=? AND status='running' ''',
                (effective_status, phase or ('finished' if effective_status in ('success', 'failed', 'partial_failed') else 'reconcile'),
                 _redact(error_code)[:120], int(retryable), _redact(next_action)[:240],
                 json.dumps(safe_results, ensure_ascii=False, separators=(',', ':')),
                 _redact(error)[:2000], now, now, run_id)).rowcount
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
        raw_results = result.get('task_results', '[]')
        try:
            task_results = json.loads(raw_results) if isinstance(raw_results, str) else raw_results
        except (TypeError, ValueError):
            task_results = []
        result['task_results'] = task_results if isinstance(task_results, list) else []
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
                       error_message=?, phase='reconcile', error_code='run_interrupted', retryable=1,
                       next_action='核对网盘和运行状态后再决定是否重试', ended_at=?, updated_at=?
                   WHERE status='running' AND updated_at < ?''',
                ('服务重启或连接中断，运行结果待核对', now, now, cutoff)).rowcount
            return changed
