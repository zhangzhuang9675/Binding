"""Durable, read-only automatic selection of popular works and source candidates.

This module never registers a work, transfers a file or queues a message.  The
administrator reviews the selected source evidence through the existing draft
flow. Network callbacks run outside request threads and all accepted results
are guarded by the current configuration revision and a bounded database lease.
"""
import json
import queue
import re
import sqlite3
import threading
import time
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from urllib.parse import urlsplit

from .discovery_sources import DEFAULT_RESOURCE_SOURCES
from .matching import normalize_title
from .web_store import WebStore


DEFAULT_SETTINGS = {'enabled': True, 'daily_limit': 1, 'run_time': '09:00', 'kinds': ['movie', 'tv']}
SHANGHAI = timezone(timedelta(hours=8))
LEASE_SECONDS = 120
STEP_TIMEOUT = 90
HEARTBEAT_SECONDS = 5
POLL_SECONDS = 1
MAX_HOT_ITEMS = 60
MAX_CANDIDATES = 200


def _utcnow():
    return datetime.now(timezone.utc)


def _stamp(value=None):
    return (value or _utcnow()).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _next_time(now, run_time):
    hour, minute = map(int, run_time.split(':'))
    local = now.astimezone(SHANGHAI)
    planned = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if planned <= local:
        planned += timedelta(days=1)
    return _stamp(planned.astimezone(timezone.utc))


def _similar(title, names):
    return any(min(len(title), len(name)) >= 2 and
               (title in name or name in title or SequenceMatcher(None, title, name).ratio() >= .55)
               for name in names)


def _failure(label, exc):
    # Expected validation errors explain missing configuration. Unexpected
    # exceptions are represented by type, never by private response bodies.
    detail = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
    detail = re.sub(r'https?://\S+', '[地址]', detail)[:200]
    return f'{label}失败：{detail}'


def _safe_https(value):
    if not isinstance(value, str) or len(value) > 4000:
        return ''
    try:
        parsed = urlsplit(value)
        return value if parsed.scheme == 'https' and parsed.hostname and not parsed.username and not parsed.password and parsed.port in (None, 443) else ''
    except ValueError:
        return ''


class _Cancelled(Exception):
    pass


class _Blocked(Exception):
    pass


class AutoSelection:
    def __init__(self, path, hot_reader, searcher, library_reader):
        self.path = str(path)
        self.hot_reader, self.searcher, self.library_reader = hot_reader, searcher, library_reader
        self._owner = uuid.uuid4().hex
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._worker_issue = ''
        # A timed out callback may finish later; never accumulate unbounded
        # replacement network threads while that callback is still alive.
        self._callback_slot = threading.BoundedSemaphore(1)
        with WebStore(self.path):
            pass
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR IGNORE INTO auto_selection_control(id,settings,next_run_at) VALUES (1,?,?)',
                       (json.dumps(DEFAULT_SETTINGS), _next_time(_utcnow(), DEFAULT_SETTINGS['run_time'])))
            self._recover(db)

    @contextmanager
    def _db(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            with db:
                yield db

    @staticmethod
    def _recover(db):
        db.execute("""UPDATE auto_selection_runs SET status='interrupted',
            reason='上次运行租约已过期，已停止；下次运行重新核对',
            issues=?,ended_at=?,lease_until=NULL WHERE status IN ('queued','running')
            AND (lease_until IS NULL OR lease_until<=?)""",
                   (json.dumps(['上次运行已中断，未自动重放']), _stamp(), _stamp()))

    @staticmethod
    def _control(db):
        row = db.execute('SELECT * FROM auto_selection_control WHERE id=1').fetchone()
        return dict(row), json.loads(row['settings'])

    @staticmethod
    def _item(row):
        result = {key: row[key] for key in ('id', 'provider_key', 'title', 'media_type', 'poster_url',
                  'provider_url', 'rank', 'status', 'reason', 'day', 'selected_at', 'updated_at')}
        for field in ('candidate_ids', 'candidates', 'drives'):
            result[field] = json.loads(row[field])
        return result

    @staticmethod
    def _run(row):
        result = {key: row[key] for key in ('id', 'trigger', 'day', 'status', 'reason',
                  'created_at', 'started_at', 'ended_at')}
        result['issues'] = json.loads(row['issues'])
        return result

    def state(self):
        with self._db() as db:
            control, settings = self._control(db)
            runs = [self._run(row) for row in db.execute('SELECT * FROM auto_selection_runs ORDER BY id DESC LIMIT 20')]
            items = [self._item(row) for row in db.execute('SELECT * FROM auto_selection_items ORDER BY updated_at DESC,id DESC LIMIT 100')]
        last = runs[0] if runs else None
        return {'settings': settings, 'status': {'running': any(r['status'] in ('queued', 'running') for r in runs),
                'next_run_at': control['next_run_at'] if settings['enabled'] else None,
                'last_run': last, 'issues': (last['issues'] if last else []) + ([self._worker_issue] if self._worker_issue else [])}, 'items': items, 'runs': runs}

    def get_item(self, identifier):
        if type(identifier) is not int or identifier < 1:
            raise ValueError('选片记录编号不正确')
        with self._db() as db:
            row = db.execute('SELECT * FROM auto_selection_items WHERE id=?', (identifier,)).fetchone()
        if row is None:
            raise ValueError('选片记录不存在')
        return self._item(row)

    def configure(self, payload):
        if not isinstance(payload, dict) or set(payload) - set(DEFAULT_SETTINGS):
            raise ValueError('自动选片配置格式不正确')
        with self._lock, self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            control, current = self._control(db)
            settings = {**current, **payload}
            if type(settings['enabled']) is not bool:
                raise ValueError('启用状态必须为布尔值')
            if type(settings['daily_limit']) is not int or not 1 <= settings['daily_limit'] <= 10:
                raise ValueError('每日选片数量必须为1–10部')
            if not isinstance(settings['run_time'], str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', settings['run_time']):
                raise ValueError('运行时间须为上海时区的HH:MM')
            kinds = settings['kinds']
            if not isinstance(kinds, list) or not 1 <= len(kinds) <= 2 or any(k not in ('movie', 'tv') for k in kinds) or len(set(kinds)) != len(kinds):
                raise ValueError('作品类型请选择电影和/或剧集')
            if settings != current:
                next_run = _next_time(_utcnow(), settings['run_time']) if settings['enabled'] else None
                db.execute('UPDATE auto_selection_control SET settings=?,revision=revision+1,next_run_at=? WHERE id=1',
                           (json.dumps(settings), next_run))
                db.execute("UPDATE auto_selection_runs SET status='cancelled',reason='配置已改变，本次结果不再采用',issues=?,ended_at=?,lease_until=NULL WHERE status IN ('queued','running')",
                           (json.dumps(['配置已改变，本次结果不再采用']), _stamp()))
        self._wake.set()
        return self.state()

    def set_status(self, payload):
        if not isinstance(payload, dict) or type(payload.get('id')) is not int or payload.get('status') not in ('ignored', 'pending'):
            raise ValueError('请选择有效选片记录和状态')
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM auto_selection_items WHERE id=?', (payload['id'],)).fetchone()
            if row is None:
                raise ValueError('选片记录不存在')
            if payload['status'] == 'pending' and not row['selected_at']:
                raise ValueError('只有已入选记录可以恢复待核对状态，请重新运行核对其他记录')
            db.execute('UPDATE auto_selection_items SET status=?,updated_at=? WHERE id=?',
                       (payload['status'], _stamp(), payload['id']))
        return self.get_item(payload['id'])

    def _enqueue(self, trigger):
        now = _utcnow()
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            if trigger == 'scheduled' and self._stop.is_set():
                return None
            self._recover(db)
            control, settings = self._control(db)
            if not settings['enabled']:
                if trigger in ('manual', 'retry'):
                    raise ValueError('请先启用自动选片')
                return None
            if trigger == 'scheduled' and (not control['next_run_at'] or control['next_run_at'] > _stamp(now)):
                return None
            active = db.execute("SELECT id,status FROM auto_selection_runs WHERE status IN ('queued','running') LIMIT 1").fetchone()
            if active:
                return {'run_id': active['id'], 'status': active['status']}
            scheduled = f"{control['revision']}:{control['next_run_at']}" if trigger == 'scheduled' else None
            run_id = db.execute('''INSERT INTO auto_selection_runs
                (config_revision,trigger,schedule_key,day,status,owner_id,lease_until,created_at)
                VALUES (?,?,?,?,'queued',?,?,?)''',
                (control['revision'], trigger, scheduled, now.astimezone(SHANGHAI).date().isoformat(), self._owner,
                 _stamp(now + timedelta(seconds=LEASE_SECONDS)), _stamp(now))).lastrowid
            if trigger == 'scheduled':
                db.execute('UPDATE auto_selection_control SET next_run_at=? WHERE id=1', (_next_time(now, settings['run_time']),))
            return {'run_id': run_id, 'status': 'queued'}

    def request_run(self):
        with self._lock:
            result = self._enqueue('manual')
            self.start()
            self._wake.set()
            return result

    def request_retry_failed(self):
        with self._lock, self._db() as db:
            has_failed = db.execute("SELECT 1 FROM auto_selection_items WHERE status='error' LIMIT 1").fetchone() is not None
        if not has_failed:
            raise ValueError('当前没有可重试的失败选片记录')
        with self._lock:
            result = self._enqueue('retry')
            self.start()
            self._wake.set()
            return result

    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._worker, name='binding-auto-selection', daemon=True)
            self._thread.start()

    def stop(self):
        with self._lock:
            self._stop.set()
            self._wake.set()
            with self._db() as db:
                db.execute("UPDATE auto_selection_runs SET status='cancelled',reason='服务已停止，本次结果不再采用',issues=?,ended_at=?,lease_until=NULL WHERE owner_id=? AND status IN ('queued','running')",
                           (json.dumps(['服务已停止，本次结果不再采用']), _stamp(), self._owner))
            thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=2)

    def _claim(self):
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            if self._stop.is_set():
                return None
            self._recover(db)
            row = db.execute("SELECT * FROM auto_selection_runs WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
            if row is None:
                return None
            control, settings = self._control(db)
            if not settings['enabled'] or row['config_revision'] != control['revision']:
                db.execute("UPDATE auto_selection_runs SET status='cancelled',ended_at=?,lease_until=NULL WHERE id=?", (_stamp(), row['id']))
                return None
            db.execute("UPDATE auto_selection_runs SET status='running',owner_id=?,started_at=?,lease_until=? WHERE id=? AND status='queued'",
                       (self._owner, _stamp(), _stamp(_utcnow() + timedelta(seconds=LEASE_SECONDS)), row['id']))
            return {**dict(row), 'settings': settings}

    def _valid(self, db, run):
        if self._stop.is_set():
            return False
        row = db.execute('''SELECT r.status,r.owner_id,r.lease_until,c.revision FROM auto_selection_runs r
            JOIN auto_selection_control c ON c.id=1 WHERE r.id=?''', (run['id'],)).fetchone()
        return row and row['status'] == 'running' and row['owner_id'] == self._owner and row['revision'] == run['config_revision'] and row['lease_until'] > _stamp()

    def _renew(self, run):
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not self._valid(db, run):
                raise _Cancelled()
            db.execute('UPDATE auto_selection_runs SET lease_until=? WHERE id=?',
                       (_stamp(_utcnow() + timedelta(seconds=LEASE_SECONDS)), run['id']))

    def _call(self, run, label, callback, *args, **kwargs):
        self._renew(run)
        if not self._callback_slot.acquire(blocking=False):
            raise RuntimeError('上一请求尚未结束')
        output = queue.Queue(maxsize=1)
        def invoke():
            try:
                result = (True, callback(*args, **kwargs))
            except Exception as exc:
                result = (False, exc)
            finally:
                self._callback_slot.release()
            output.put(result)
        threading.Thread(target=invoke, name='binding-selection-fetch', daemon=True).start()
        deadline, heartbeat = time.monotonic() + STEP_TIMEOUT, time.monotonic() + HEARTBEAT_SECONDS
        while True:
            if self._stop.is_set():
                raise _Cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError(f'{label}超时，未采用迟到结果')
            try:
                success, value = output.get(timeout=min(.1, remaining))
                self._renew(run)
                if not success:
                    raise value
                return value
            except queue.Empty:
                if time.monotonic() >= heartbeat:
                    self._renew(run)
                    heartbeat = time.monotonic() + HEARTBEAT_SECONDS

    def _library(self, run, revision=None):
        value = self._call(run, '仓库核对', self.library_reader)
        if not isinstance(value, dict) or value.get('ready') is not True:
            raise _Blocked(str(value.get('reason') or '网盘仓库尚未准备完成') if isinstance(value, dict) else '仓库状态格式不正确')
        if revision is not None and value.get('revision') != revision:
            raise _Blocked('网盘账号或仓库扫描状态已改变，请重新运行核对')
        for field in ('titles', 'registered_titles'):
            if not isinstance(value.get(field), list) or any(not isinstance(t, str) for t in value[field]):
                raise _Blocked('仓库名称索引尚未准备完成')
        return value

    @staticmethod
    def _source_issues(rows, label):
        if not isinstance(rows, list):
            raise ValueError(f'{label}状态格式不正确')
        issues = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            media = {'movie':'电影','tv':'剧集'}.get(row.get('media_type'))
            name = str(row.get('id') or row.get('name') or row.get('provider') or media or '未知')[:100]
            if row.get('status') not in ('available', 'ok', 'success'):
                detail = str(row.get('error') or row.get('reason') or row.get('error_code') or row.get('status'))[:150]
                issues.append(f'{label} {name}：{detail}')
            elif row.get('fallback'):
                detail = str(row.get('primary_error') or row.get('primary_error_code') or '近期榜不可用')[:150]
                issues.append(f'{label} {name}：{detail}；本次已使用兼容热门榜')
        return issues

    @staticmethod
    def _sources(db):
        saved = db.execute("SELECT value FROM settings WHERE key='resource_sources'").fetchone()
        sources = json.loads(saved[0]) if saved else DEFAULT_RESOURCE_SOURCES
        return {s['id']: s for s in sources if isinstance(s, dict) and s.get('enabled') is True and isinstance(s.get('id'), str)}

    @staticmethod
    def _evidence_drives(detail):
        links, drives = detail.get('cloud_links', []), set()
        for link in links if isinstance(links, list) else []:
            safe = _safe_https(link)
            if not safe:
                continue
            parts = urlsplit(safe)
            if not re.fullmatch(r'/s/[^/]+/?', parts.path):
                continue
            if parts.hostname == 'pan.baidu.com':
                drives.add('baidu')
            elif parts.hostname == 'pan.quark.cn':
                drives.add('quark')
        return sorted(drives)

    @staticmethod
    def _current_evidence(row, detail, sources, norm):
        source = sources.get(row['source_id'])
        identity = [source.get('kind', 'html'), source.get('url', '').rstrip('/'), source.get('username', '')] if source else None
        return bool(source and detail.get('source_identity') == identity and normalize_title(str(detail.get('title', ''))) == norm)

    def _choices(self, title, result):
        if not isinstance(result, dict) or not isinstance(result.get('items'), list):
            raise ValueError('资源搜索返回格式不正确')
        options, mismatch, unsupported = [], False, False
        norm = normalize_title(title)
        with self._db() as db:
            sources = self._sources(db)
            for item in result['items'][:MAX_CANDIDATES]:
                if not isinstance(item, dict) or type(item.get('id')) is not int or item.get('status') in ('ignored', 'registered'):
                    continue
                stored = db.execute('SELECT status FROM resource_candidates WHERE id=?', (item['id'],)).fetchone()
                if stored is None or stored['status'] == 'ignored':
                    continue
                for row in db.execute('SELECT * FROM resource_candidate_evidence WHERE candidate_id=? ORDER BY id', (item['id'],)):
                    detail = json.loads(row['evidence'])
                    if not self._current_evidence(row, detail, sources, norm):
                        mismatch = True
                        continue
                    drives = self._evidence_drives(detail)
                    if not drives:
                        unsupported = True
                        continue
                    options.append({'id': item['id'], 'source_id': row['source_id'],
                                    'source_url': row['source_url'], 'drives': sorted(drives)})
        options.sort(key=lambda option: (-len(option['drives']), option['id'], option['source_id'], option['source_url']))
        if options:
            if len(options) > 1:
                return 'review', '找到多个有效来源候选，请选择后再登记', options
            return 'pending', '已找到同源双盘候选，请核对后登记' if len(options[0]['drives']) == 2 else '已找到单盘候选，请核对后登记', options
        if mismatch:
            return 'review', '候选片名或来源身份不一致，需要人工核对', []
        if unsupported:
            return 'unsupported', '仅找到其他网盘或未识别链接，保留为资源线索', []
        return 'no_result', '当前启用来源未找到可用候选', []

    def _save_item(self, run, hot, status, reason, candidates):
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not self._valid(db, run):
                raise _Cancelled()
            previous = db.execute('SELECT * FROM auto_selection_items WHERE provider_key=?', (hot['provider_key'],)).fetchone()
            if previous and (previous['selected_at'] or previous['status'] == 'ignored'):
                return False
            if status == 'pending':
                sources = self._sources(db)
                for candidate in candidates:
                    row = db.execute('''SELECT e.*,c.status AS candidate_status FROM resource_candidate_evidence e
                        JOIN resource_candidates c ON c.id=e.candidate_id WHERE candidate_id=? AND e.source_id=? AND e.source_url=?''',
                        (candidate['id'], candidate['source_id'], candidate['source_url'])).fetchone()
                    detail = json.loads(row['evidence']) if row else {}
                    if (not row or row['candidate_status'] == 'ignored' or
                            not self._current_evidence(row, detail, sources, normalize_title(hot['title'])) or
                            self._evidence_drives(detail) != candidate['drives']):
                        status, reason, candidates = 'review', '候选来源或链接已改变，需要重新核对', []
                        break
            if status == 'pending':
                day = _utcnow().astimezone(SHANGHAI).date().isoformat()
                count = db.execute('SELECT COUNT(*) FROM auto_selection_items WHERE selected_day=?', (day,)).fetchone()[0]
                if count >= run['settings']['daily_limit'] and run['trigger'] != 'retry':
                    return False
            else:
                day = _utcnow().astimezone(SHANGHAI).date().isoformat()
            now = _stamp()
            ids = list(dict.fromkeys(c['id'] for c in candidates))
            # Keep the summary tied to one candidate. Unioning drives from
            # separate source evidence would falsely claim a verified dual-
            # drive result; the full per-candidate drive sets remain visible.
            drives = sorted(candidates[0]['drives']) if candidates else []
            db.execute('''INSERT INTO auto_selection_items
                (provider_key,title,media_type,poster_url,provider_url,rank,status,reason,day,candidate_ids,candidates,drives,selected_at,selected_day,run_id,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(provider_key) DO UPDATE SET
                title=excluded.title,media_type=excluded.media_type,poster_url=excluded.poster_url,
                provider_url=excluded.provider_url,rank=excluded.rank,status=excluded.status,reason=excluded.reason,
                day=excluded.day,candidate_ids=excluded.candidate_ids,candidates=excluded.candidates,drives=excluded.drives,
                selected_at=excluded.selected_at,selected_day=excluded.selected_day,run_id=excluded.run_id,updated_at=excluded.updated_at''',
                       (hot['provider_key'], hot['title'], hot['media_type'], hot.get('poster_url', ''), hot.get('provider_url', ''),
                        hot.get('rank'), status, reason, day, json.dumps(ids), json.dumps(candidates), json.dumps(drives),
                        now if status == 'pending' else None, day if status == 'pending' else None, run['id'], now))
            return status == 'pending'

    def _finish(self, run, status, reason, issues):
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            if self._valid(db, run):
                db.execute('UPDATE auto_selection_runs SET status=?,reason=?,issues=?,ended_at=?,lease_until=NULL WHERE id=?',
                           (status, reason[:500], json.dumps(list(dict.fromkeys(issues))[:100], ensure_ascii=False), _stamp(), run['id']))

    def _process(self, run):
        issues = []
        try:
            retry_only = run['trigger'] == 'retry'
            library = self._library(run)
            revision = library.get('revision')
            with self._db() as db:
                if not self._sources(db):
                    raise _Blocked('尚无已启用的资源来源，请先配置来源')
                if retry_only:
                    retry_rows = list(db.execute("SELECT * FROM auto_selection_items WHERE status='error' ORDER BY updated_at,id"))
                else:
                    retry_rows = []
                    count = db.execute('SELECT COUNT(*) FROM auto_selection_items WHERE selected_day=?', (run['day'],)).fetchone()[0]
            if not retry_only and count >= run['settings']['daily_limit']:
                self._finish(run, 'completed', '今日选片额度已完成', [])
                return
            if retry_only:
                hot_result = {'items': [
                    {'provider_key': row['provider_key'], 'title': row['title'],
                     'media_type': row['media_type'], 'poster_url': row['poster_url'],
                     'provider_url': row['provider_url'], 'rank': row['rank']}
                    for row in retry_rows], 'providers': []}
            else:
                hot_result = self._call(run, '热门榜读取', self.hot_reader, run['settings']['kinds'], limit=30)
                if not isinstance(hot_result, dict) or not isinstance(hot_result.get('items'), list):
                    raise ValueError('热门榜返回格式不正确')
                issues.extend(self._source_issues(hot_result.get('providers', []), '热门榜'))
                if not hot_result['items'] and issues:
                    self._finish(run, 'failed', '热门榜查询失败，未创建模拟作品', issues)
                    return
            library = self._library(run, revision)
            seen = set()
            title_keys = {}
            for entry in hot_result['items'][:MAX_HOT_ITEMS]:
                if isinstance(entry, dict) and isinstance(entry.get('title'), str) and isinstance(entry.get('provider_key'), str):
                    title_keys.setdefault(normalize_title(entry['title']), set()).add(entry['provider_key'])
            for hot in hot_result['items'][:MAX_HOT_ITEMS]:
                if not isinstance(hot, dict) or not isinstance(hot.get('provider_key'), str) or not 1 <= len(hot['provider_key']) <= 200 or not isinstance(hot.get('title'), str) or not normalize_title(hot['title']) or len(hot['title']) > 300 or hot.get('media_type') not in run['settings']['kinds']:
                    issues.append('热门榜包含无效作品条目，已跳过')
                    continue
                if hot['provider_key'] in seen:
                    continue
                seen.add(hot['provider_key'])
                self._renew(run)
                with self._db() as db:
                    prior = db.execute('SELECT selected_at,status FROM auto_selection_items WHERE provider_key=?', (hot['provider_key'],)).fetchone()
                if prior and (prior['selected_at'] or prior['status'] == 'ignored'):
                    continue
                hot = {**hot, 'title': hot['title'].strip(), 'poster_url': _safe_https(hot.get('poster_url', '')),
                       'provider_url': _safe_https(hot.get('provider_url', '')),
                       'rank': hot.get('rank') if type(hot.get('rank')) is int and hot['rank'] > 0 else None}
                norm = normalize_title(hot['title'])
                titles = {normalize_title(t) for t in library['titles']}
                registered = {normalize_title(t) for t in library['registered_titles']}
                candidates = []
                if norm in titles:
                    status, reason = 'existing', '仓库已有同名作品，保守跳过；未创建作品关联'
                elif norm in registered:
                    status, reason = 'registered', '已有同名登记，保守跳过；未创建作品关联'
                elif len(title_keys.get(norm, ())) > 1:
                    status, reason = 'review', '热门榜存在同名但身份不同的作品，需要人工核对'
                elif _similar(norm, titles | registered):
                    status, reason = 'review', '仓库或登记存在相近名称，需要人工核对'
                else:
                    try:
                        result = self._call(run, '资源搜索', self.searcher, hot['title'])
                        source_issues = self._source_issues(result.get('sources', []), '来源') if isinstance(result, dict) else []
                        issues.extend(source_issues)
                        status, reason, candidates = self._choices(hot['title'], result)
                        if status == 'no_result' and result.get('sources') and all(s.get('status') not in ('available', 'ok', 'success') for s in result['sources'] if isinstance(s, dict)):
                            status, reason = 'error', '所有资源来源查询失败，未判定为无资源'
                    except (_Cancelled, _Blocked):
                        raise
                    except Exception as exc:
                        status, reason = 'error', _failure('资源搜索', exc)
                        issues.append(reason)
                    library = self._library(run, revision)
                    # A scan or registration may complete during a search even
                    # when the account identity itself did not change.
                    names = {normalize_title(t) for t in library['titles']}
                    registered_names = {normalize_title(t) for t in library['registered_titles']}
                    if norm in names:
                        status, reason, candidates = 'existing', '搜索期间仓库已出现同名作品，保守跳过', []
                    elif norm in registered_names:
                        status, reason, candidates = 'registered', '搜索期间已有同名登记，保守跳过', []
                    elif _similar(norm, names | registered_names):
                        status, reason, candidates = 'review', '搜索期间出现相近名称，需要人工核对', []
                if self._save_item(run, hot, status, reason, candidates):
                    with self._db() as db:
                        current_day = _utcnow().astimezone(SHANGHAI).date().isoformat()
                        selected_today = db.execute(
                            'SELECT COUNT(*) FROM auto_selection_items WHERE selected_day=?',
                            (current_day,)).fetchone()[0]
                    if not retry_only and selected_today >= run['settings']['daily_limit']:
                        break
            with self._db() as db:
                selected = db.execute('SELECT COUNT(*) FROM auto_selection_items WHERE run_id=? AND selected_at IS NOT NULL', (run['id'],)).fetchone()[0]
            if selected == 0 and issues:
                self._finish(run, 'blocked', '资源来源查询失败，未生成可核对候选', issues)
            else:
                partial = bool(selected and any(issue.startswith('来源 ') or issue.startswith('资源搜索失败') for issue in issues))
                status = 'partial' if partial else 'completed'
                reason = (f'本次重试完成，恢复{selected}部待核对作品' if retry_only
                          else f'本次入选{selected}部，均须核对后登记' if hot_result['items']
                          else '热门榜未返回作品')
                if partial:
                    reason = f'{reason}，部分来源失败，请重试失败条目'
                self._finish(run, status, reason, issues)
        except _Cancelled:
            return
        except _Blocked as exc:
            issues.append(str(exc))
            self._finish(run, 'blocked', str(exc), issues)
        except Exception as exc:
            reason = _failure('自动选片', exc)
            issues.append(reason)
            self._finish(run, 'failed', reason, issues)

    def _worker(self):
        while not self._stop.is_set():
            try:
                run = self._claim()
                self._worker_issue = ''
                if run:
                    self._process(run)
                else:
                    self._enqueue('scheduled')
            except Exception as exc:
                # A storage failure may prevent recording a run. Surface a
                # safe local issue; the lease is still finite on restart.
                self._worker_issue = _failure('选片执行端', exc)
            self._wake.wait(POLL_SECONDS)
            self._wake.clear()
