"""Durable, explicitly opted-in follow-up lifecycle; never deletes drive files."""
import copy
import hashlib
import json
import math
import re
import sqlite3
import threading
import time
from contextlib import closing
from urllib.parse import urlsplit

from .cas_client import CasClient, CasError, UnknownOutcome
from .episodes import MAX_EPISODES, episode_number, file_episode, pattern_start_episode, source_pattern, start_episode_marker
from .remote_library import account_fingerprint, service_identity
from .share_identity import share_identity
from .source_health import SourceHealthStore
from .destination_snapshots import DestinationSnapshotStore
from .incremental_selection import select_missing_files
from .worker_health import WorkerHealth
from .matching import normalize_title
from .status_contract import attach


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def task_key(task):
    return hashlib.sha256(canonical(task).encode()).hexdigest()


LEGACY_EMPTY_SOURCE = '分享为空，文件已被分享者删除'


def schedule_identity(task):
    protected = {k: v for k, v in task.items() if k not in ('runweek', 'enddate')}
    if protected.get('shareurl_ban') == LEGACY_EMPTY_SOURCE:
        del protected['shareurl_ban']
    return task_key({'registration_schedule_identity': protected})


def association_versions(task):
    """Full task version, known engine pause variants, and a verified schedule-edit identity."""
    yield task_key(task)
    yield schedule_identity(task)
    marker = LEGACY_EMPTY_SOURCE
    if task.get('shareurl_ban') == marker:
        yield task_key({key: value for key, value in task.items() if key != 'shareurl_ban'})
    elif 'shareurl_ban' not in task:
        yield task_key({**task, 'shareurl_ban': marker})


def task_path(task):
    value = task.get('savepath')
    return re.sub('/+', '/', value).rstrip('/') or '/' if isinstance(value, str) else ''


def quality(resource, drive):
    if not isinstance(resource, dict):
        return set()
    text = str(resource.get('description', '') or '') + ' ' + str(resource.get(drive + '_folder', '') or '')
    tags = set(re.findall(r'(?i)(?:2160p|1080p|720p|480p|4k|hdr|杜比|国语|粤语|中字|无字幕)', text))
    normalized = {tag.lower().replace('2160p', '4k') for tag in tags}
    if len(normalized & {'4k', '1080p', '720p', '480p'}) > 1:
        return set()
    return normalized


def valid_file_size(entry):
    """Only a finite, positive byte size is usable as full-file evidence."""
    size = entry.get('size') if isinstance(entry, dict) else None
    return (isinstance(size, (int, float)) and not isinstance(size, bool)
            and math.isfinite(size) and size > 0)


def verified_source_pattern(entries, saved, season, total=None, start_episode=None):
    """Build a source pattern only from positively sized episode files."""
    if not isinstance(entries, list):
        return None
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        number = episode_number(entry.get('name'), season)
        if (number is not None and number >= (start_episode or 1) and number not in saved
                and (total is None or number <= total)
                and not valid_file_size(entry)):
            return None
    return source_pattern(entries, saved, season, total, start_episode)


def missing_episodes(start_episode, total, saved):
    return sorted(set(range(start_episode or 1, total + 1)) - set(saved)) if total else []


def _new_instalment_files(row, previous, current):
    """Compare the same destination before/after by episode, issue and part."""
    if previous is None or previous == current:
        return []
    root = row['path'].rstrip('/')
    before = [{'path': path if path.startswith('/') else root + '/' + path, **file}
              for path, file in previous.items()]
    after = []
    for path, file in current.items():
        if path.startswith('/') and not path.startswith(root + '/'):
            return []
        after.append({**file, 'path': path.removeprefix(root + '/')})
    return select_missing_files(row['resource'],
        {'state': 'available', 'complete': True, 'labels': [row['title']], 'files': after},
        {'complete': True, 'files': before}, root,
        start_episode=row.get('start_episode'), total=row.get('total_episodes'))


def source_start_episodes(resource, drive, url):
    starts = {source.get('start_episode') for source in resource.get('source_links') or ()
              if isinstance(source, dict) and source.get('drive') == drive and source.get('url') == url}
    if not starts and url and url == resource.get(drive + '_url'):
        return {None}
    return starts


class Followups:
    def __init__(self, path, credentials, resources, client_factory=CasClient,
                 title_resolver=None, replacement_searcher=None, registration_managed=False):
        self.path, self.credentials, self.resources, self.client_factory = path, credentials, resources, client_factory
        self.registration_managed = registration_managed
        # Resolve the current formal title for display and source matching. It
        # is kept out of registration, reconciliation, and persistence so a
        # formal title edit cannot change task identity.
        self.title_resolver = title_resolver
        # Optional read-only adapter supplied by the web application.  It
        # searches configured discovery sources but never creates a resource or
        # a transfer task.  Keeping it injectable makes the reconciliation core
        # safe for the standalone engine and easy to exercise with fixtures.
        self.replacement_searcher = replacement_searcher
        self.lock = threading.RLock()
        self.source_health = SourceHealthStore(path)
        self.destination_snapshots = DestinationSnapshotStore(path)
        self.halt, self.wake = threading.Event(), threading.Event()
        self.thread = None
        self.health = WorkerHealth(stale_after=360)
        self.health.register('followup')
        with closing(self.connect()) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS followups (
                    id INTEGER PRIMARY KEY, service TEXT NOT NULL, account TEXT NOT NULL,
                    account_fingerprint TEXT NOT NULL DEFAULT '', path TEXT NOT NULL,
                    work_key TEXT NOT NULL, status TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    UNIQUE(service,account,path));
                CREATE TABLE IF NOT EXISTS followup_events (
                    id INTEGER PRIMARY KEY, service TEXT NOT NULL, followup_id INTEGER NOT NULL,
                    kind TEXT NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')));
                CREATE INDEX IF NOT EXISTS followups_service_work
                    ON followups(service, work_key, id DESC);
                CREATE INDEX IF NOT EXISTS followups_service_status
                    ON followups(service, status, id DESC);
                CREATE INDEX IF NOT EXISTS followup_events_service_id
                    ON followup_events(service, id DESC);
                CREATE INDEX IF NOT EXISTS followup_events_followup_id
                    ON followup_events(followup_id, id DESC);
            ''')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(followups)')}
            if 'account_fingerprint' not in columns:
                db.execute("ALTER TABLE followups ADD COLUMN account_fingerprint TEXT NOT NULL DEFAULT ''")

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def service(self):
        return service_identity(*self.credentials())

    def client(self):
        credentials = self.credentials()
        if not service_identity(*credentials):
            raise ValueError('请先连接转存服务')
        return self.client_factory(*credentials)

    def _registered_source_group(self, occupants, service, resource, drive, account, fingerprint, path):
        """Allow a shared directory only when every writer is a confirmed source of this registration."""
        if not self.registration_managed or len(occupants) < 2:
            return False
        urls = [task.get('shareurl') for task in occupants]
        if (not all(isinstance(url, str) and source_start_episodes(resource, drive, url) for url in urls)
                or len(set(urls)) != len(urls)):
            return False
        with closing(self.connect()) as db:
            rows = db.execute('''SELECT share_url,task_key FROM transfer_task_links
                WHERE resource_id=? AND work_key=? AND service=? AND drive=? AND account=?
                  AND account_fingerprint=? AND save_path=?''',
                (resource['id'], resource['work_key'], service, drive, account, fingerprint, path))
            confirmed = {(row['share_url'], row['task_key']) for row in rows}
        return all(any((task['shareurl'], key) in confirmed for key in association_versions(task))
                   for task in occupants)

    @staticmethod
    def row(row):
        return {**json.loads(row['payload']), 'id': row['id'], 'status': row['status']}

    def state(self, work_key=None):
        service = self.service()
        with closing(self.connect()) as db:
            scope = ' AND work_key=?' if work_key is not None else ''
            arguments = (service, work_key) if work_key is not None else (service,)
            rows = [self.row(row) for row in db.execute('SELECT * FROM followups WHERE service=?' + scope + ' ORDER BY id DESC', arguments)]
            event_scope = ' AND followup_id IN (SELECT id FROM followups WHERE service=? AND work_key=?)' if work_key is not None else ''
            event_args = (service, service, work_key) if work_key is not None else (service,)
            events = [{**dict(row), 'detail': json.loads(row['detail'])} for row in db.execute(
                'SELECT id,followup_id,kind,title,detail,created_at FROM followup_events WHERE service=?' + event_scope + ' ORDER BY id DESC LIMIT 300', event_args)]
            current_titles = {}
            title_errors = {}
            if self.title_resolver:
                drives_by_work = {}
                for row in rows:
                    drives_by_work.setdefault(row['work_key'], []).append({
                        'drive': row['drive'], 'account': row['account'], 'path': row['path']})
                for work_key, drives in drives_by_work.items():
                    fallback = next(row['title'] for row in rows if row['work_key'] == work_key)
                    try:
                        current_titles[work_key] = self.title_resolver(
                            service, work_key, fallback, drives, db)
                    except (ValueError, KeyError, TypeError) as error:
                        current_titles[work_key] = fallback
                        title_errors[work_key] = str(error)
        # Engine task dictionaries/share credentials are only for reconciliation, never presentation.
        visible = []
        for row in rows:
            item = {k: v for k, v in row.items() if k not in ('task', 'pending', 'baseline', 'resource', 'attempts',
                                                               'archived_task', 'account_fingerprint', 'total_from_registration')}
            item['snapshot_title'] = row['title']
            item['resource_id'] = (row.get('resource') or {}).get('id')
            item['baseline_ready'] = row.get('baseline') is not None
            item['title'] = current_titles.get(row['work_key'], row['title'])
            if row['work_key'] in title_errors:
                item['title_error'] = title_errors[row['work_key']]
            health = self.source_health.get(row['id'], service=service)
            item['source_health'] = ({k: v for k, v in health.items() if k != 'account_fingerprint'}
                                     if health else None)
            item['source_repairs'] = [
                {k: v for k, v in repair.items() if k != 'account_fingerprint'}
                for repair in self.source_health.repair_state(row['id'], service=service)
            ]
            item['destination_snapshot'] = self.destination_snapshots.latest(
                row['work_key'], row['drive'], row['account'], service=service, path=row['path'])
            visible.append(attach(item, 'followup'))
        current_by_followup = {row['id']: current_titles.get(row['work_key'], row['title']) for row in rows}
        resource_by_followup = {row['id']: (row.get('resource') or {}).get('id') for row in rows}
        error_by_followup = {row['id']: title_errors[row['work_key']] for row in rows if row['work_key'] in title_errors}
        for event in events:
            # Keep `title` as the immutable event snapshot. `current_title` is
            # the display projection for the current formal title.
            event['current_title'] = current_by_followup.get(event['followup_id'], event['title'])
            event['resource_id'] = resource_by_followup.get(event['followup_id'])
            if event['followup_id'] in error_by_followup:
                event['title_error'] = error_by_followup[event['followup_id']]
        return {'active': [row for row in visible if row['status'] not in ('completed', 'stopped')],
                'completed': [row for row in visible if row['status'] == 'completed'], 'events': events,
                'poll_seconds': 300, 'live_search': False}

    def tasks(self):
        client = self.client()
        if not client.followup_capabilities():
            return {'supported': False, 'tasks': [], 'reason': '当前转存服务不支持追更管理，请使用包含追更接口的一体化部署'}
        data = client.read_data()
        accounts = {a.get('name'): a for a in data['accounts']}
        result = []
        for index, task in enumerate(data['tasklist']):
            account = accounts.get(task.get('account_name'), {})
            result.append({'index': index, 'task_key': task_key(task), 'name': task.get('taskname', ''), 'account': task.get('account_name', ''),
                           'start_episode': pattern_start_episode(task.get('pattern')),
                           'path': task.get('savepath', ''), 'drive': account.get('drive_type', 'quark')})
        return {'supported': True, 'tasks': result}

    def registration_progress(self, service, resources):
        """Read per-registration counts without loading directory snapshots or task credentials."""
        owners = {item['id']: item['work_key'] for item in resources}
        if not owners:
            return {}
        progress = {}
        with closing(self.connect()) as db:
            for row in db.execute("""SELECT id, status, work_key,
                    json_extract(payload,'$.resource.id') AS resource_id,
                    json_extract(payload,'$.drive') AS drive,
                    json_array_length(payload,'$.episodes') AS saved_count,
                    json_type(payload,'$.baseline') AS baseline_type,
                    json_extract(payload,'$.total_episodes') AS total_episodes
                FROM followups WHERE service=? AND json_extract(payload,'$.resource.id')
                    IN (SELECT value FROM json_each(?)) ORDER BY id""", (service, json.dumps(list(owners)))):
                if owners[row['resource_id']] == row['work_key']:
                    progress.setdefault(row['resource_id'], []).append({
                        'id': row['id'], 'drive': row['drive'], 'status': row['status'],
                        'saved_count': row['saved_count'] or 0, 'total_episodes': row['total_episodes'],
                        'baseline_ready': row['baseline_type'] not in (None, 'null')})
        return progress

    def register(self, payload, *, confirmed_identity=None, client=None, use_registration_total=False):
        if not isinstance(payload, dict) or set(payload) - {'resource_id', 'task_index', 'task_key', 'series_completed', 'total_episodes'}:
            raise ValueError('追更登记字段不支持')
        resource = self.resources.get(payload.get('resource_id'))
        index, completed, total = payload.get('task_index'), payload.get('series_completed', False), payload.get('total_episodes')
        if use_registration_total:
            total = resource['analysis']['total_episodes']
        if (type(index) is not int or index < 0 or type(completed) is not bool
                or (total is not None and (type(total) is not int or not 1 <= total <= MAX_EPISODES)) or (completed and not total)):
            raise ValueError(f'请选择任务；总集数需为 1–{MAX_EPISODES}，确认完结时必须填写')
        if resource['season'] is None:
            raise ValueError('请在作品登记中填写季数，以便核对实际集数')
        if resource['year'] is None and not confirmed_identity:
            raise ValueError('请在作品登记中确认任务关联，或补全年份后选择任务')
        with self.lock:
            credentials = self.credentials()
            service = service_identity(*credentials)
            client = client or self.client_factory(*credentials)
            if not client.followup_capabilities():
                raise ValueError('转存服务尚未提供追更接口，请使用一体化部署')
            data = client.read_data()
            if index >= len(data['tasklist']):
                raise ValueError('任务已变化，请刷新后重新选择')
            task = data['tasklist'][index]
            if payload.get('task_key') != task_key(task):
                raise ValueError('任务已变化，请刷新任务列表后重新选择')
            accounts = [a for a in data['accounts'] if a.get('name') == task.get('account_name')]
            if len(accounts) != 1 or accounts[0].get('enabled', True) is not True:
                raise ValueError('任务账号未启用或不唯一')
            drive = accounts[0].get('drive_type', 'quark')
            account_identity = account_fingerprint(accounts[0])
            if confirmed_identity:
                if confirmed_identity != (service, resource['work_key'], account_identity):
                    raise ValueError('服务、作品或网盘账号已变化，请重新核对')
                runweek = task.get('runweek', list(range(1, 8)))
                if (task.get('enabled', True) is not True or not isinstance(runweek, list) or not runweek
                        or any(type(day) is not int or not 1 <= day <= 7 for day in runweek)):
                    raise ValueError('该转存任务已暂停定时执行，请先核对任务计划')
            path, account = task_path(task), task.get('account_name')
            selected_path = resource.get(drive + '_save_path')
            if confirmed_identity and selected_path and path != task_path({'savepath': selected_path}):
                raise ValueError('任务目录与登记选择的目标目录不一致，请核对任务关联')
            expected_starts = source_start_episodes(resource, drive, task.get('shareurl')) if drive in ('quark', 'baidu') else set()
            if not expected_starts:
                raise ValueError('任务来源与所选资源的网盘分享链接不一致')
            start_episode = pattern_start_episode(task.get('pattern'))
            if expected_starts != {start_episode}:
                raise ValueError('转存任务与登记来源的起始集数不一致，请核对任务筛选')
            if not isinstance(path, str) or not path.startswith('/') or path == '/' or '..' in path.split('/'):
                raise ValueError('请为作品使用独立的绝对保存目录')
            occupants = [t for t in data['tasklist'] if t.get('account_name') == account and task_path(t) == path]
            grouped = confirmed_identity and self._registered_source_group(
                occupants, service, resource, drive, account, account_identity, path)
            if len(occupants) != 1 and not grouped:
                raise ValueError('同一账号目录有多个转存任务，请先整理为唯一任务')
            row = {'resource': resource, 'title': resource['title'], 'year': resource['year'], 'season': resource['season'],
                   'work_key': resource['work_key'], 'drive': drive, 'account': account, 'path': path,
                   'task': copy.deepcopy(task), 'series_completed': completed, 'total_episodes': total,
                   'total_from_registration': use_registration_total,
                   'start_episode': start_episode, 'episodes': [], 'missing_episodes': missing_episodes(start_episode, total, ()),
                   'baseline': None, 'pending': None, 'attempts': [], 'managed_pattern': False,
                   'message': '已登记，等待首次完整目录核对', 'last_checked': None}
            if service != self.service():
                raise ValueError('服务连接已变化，请刷新后重试')
            with closing(self.connect()) as db, db:
                if confirmed_identity:
                    # Confirm local ownership in the same write transaction.
                    # Another registration must not claim the same live task.
                    db.execute('BEGIN IMMEDIATE')
                    owners = db.execute("""SELECT l.resource_id,l.work_key,l.task_key,r.updated_at FROM transfer_task_links l
                        JOIN discovered_resources r ON r.id=l.resource_id AND r.deleted_at IS NULL
                            AND json_extract(r.payload,'$.work_key')=l.work_key
                        WHERE l.service=? AND l.drive=? AND l.account=? AND l.account_fingerprint=?
                            AND l.share_url=? AND l.save_path=?""",
                        (service, drive, account, account_identity, task['shareurl'], path)).fetchall()
                    if {(r['resource_id'], r['work_key']) for r in owners} != {(resource['id'], resource['work_key'])}:
                        raise ValueError('任务与作品登记的关联不唯一，请核对归属')
                    versions = set(association_versions(task))
                    if len(owners) != 1 or owners[0]['task_key'] not in versions:
                        raise ValueError('关联的转存任务版本已变化，请重新核对')
                    if owners[0]['updated_at'] != resource['updated_at']:
                        raise ValueError('作品登记已更新，请按最新资料重新核对')
                try:
                    identifier = db.execute('INSERT INTO followups(service,account,account_fingerprint,path,work_key,status,payload) VALUES (?,?,?,?,?,?,?)',
                        (service, account, account_identity, path, resource['work_key'], 'active', canonical(row))).lastrowid
                except sqlite3.IntegrityError:
                    existing = db.execute('SELECT * FROM followups WHERE service=? AND account=? AND path=?',
                                          (service, account, path)).fetchone()
                    if not confirmed_identity or not existing:
                        raise ValueError('这个账号和目录已经登记追更') from None
                    previous = self.row(existing)
                    if (previous['status'] == 'stopped' and previous.get('registration_source_removed')
                            and existing['account_fingerprint'] == account_identity and previous['drive'] == drive
                            and previous['work_key'] == resource['work_key'] and previous['resource'].get('id') == resource['id']
                            and not previous.get('pending')):
                        # This registration changed source, keeping its verified account and destination.
                        # Start a fresh inventory baseline while retaining the previous run/event history.
                        row['attempts'] = previous.get('attempts', [])
                        db.execute("UPDATE followups SET status='active',payload=? WHERE id=?", (canonical(row), existing['id']))
                        self.event(db, service, existing['id'], 'registered', row, {'message': row['message']})
                        self.wake.set()
                        return {'id': existing['id'], 'registered': True}
                    same_group = grouped and any(schedule_identity(previous['task']) in association_versions(t)
                                                 for t in occupants)
                    if (existing['account_fingerprint'] != account_identity or previous['work_key'] != resource['work_key']
                            or previous['resource'].get('id') != resource['id'] or previous['drive'] != drive
                            or previous['status'] == 'completed' or previous.get('pending')
                            or (not same_group and (previous.get('start_episode') != start_episode
                                                    or schedule_identity(previous['task']) not in versions))):
                        raise ValueError('目录已有其他追更或任务版本已变化，请在作品登记中核对') from None
                    if previous.get('year') is None and resource['year'] is not None:
                        db.execute("""UPDATE followups SET payload=json_set(payload,'$.year',?,'$.resource.year',?)
                                      WHERE id=?""", (resource['year'], resource['year'], existing['id']))
                        self.wake.set()
                    if (use_registration_total and previous.get('total_from_registration') and not previous['series_completed']
                            and total is not None and total != previous['total_episodes']):
                        missing = missing_episodes(previous.get('start_episode'), total, previous['episodes'])
                        db.execute("""UPDATE followups SET payload=json_set(payload,'$.total_episodes',?,
                            '$.resource.analysis.total_episodes',?,'$.missing_episodes',json(?)) WHERE id=?""",
                            (total, total, json.dumps(missing), existing['id']))
                        self.wake.set()
                    return {'id': existing['id'], 'registered': True}
                self.event(db, service, identifier, 'registered', row, {'message': row['message']})
            self.wake.set()
            return {'id': identifier, 'registered': True}

    def configure(self, payload):
        if not isinstance(payload, dict) or set(payload) != {'id', 'series_completed', 'total_episodes'}:
            raise ValueError('请填写追更标识、总集数和完结确认')
        identifier, completed, total = payload['id'], payload['series_completed'], payload['total_episodes']
        if (type(identifier) is not int or type(completed) is not bool or
                (total is not None and (type(total) is not int or not 1 <= total <= MAX_EPISODES)) or (completed and not total)):
            raise ValueError('完结确认或总集数不正确')
        with self.lock, closing(self.connect()) as db:
            service = self.service()
            stored = db.execute('SELECT * FROM followups WHERE id=? AND service=?', (identifier, service)).fetchone()
            if not stored or stored['status'] in ('completed', 'stopped'):
                raise ValueError('这条追更不存在或已经归档')
            row = self.row(stored)
            if row['pending']:
                raise ValueError('任务正在核对配置变更，请先处理变更结果')
            # Changing completion metadata must never be a back door around an
            # account identity stop.  Recovery requires the explicit rebind
            # flow, which verifies the live account and exact engine task.
            credentials = self.credentials()
            current_service = service_identity(*credentials)
            if current_service != service:
                raise ValueError('转存服务连接已变化，请刷新后重试')
            client = self.client_factory(*credentials)
            data = client.read_data()
            accounts = [a for a in data.get('accounts', []) if isinstance(a, dict)
                        and a.get('name') == row['account']
                        and a.get('drive_type', 'quark') == row['drive']
                        and a.get('enabled', True) is True]
            if len(accounts) != 1 or not stored['account_fingerprint'] \
                    or account_fingerprint(accounts[0]) != stored['account_fingerprint']:
                raise ValueError('网盘账号身份已变化，请使用明确的账号重绑定恢复追更')
            row.update(series_completed=completed, total_episodes=total, total_from_registration=False)
            row['missing_episodes'] = missing_episodes(row.get('start_episode'), total, row['episodes'])
            if service != self.service():
                raise ValueError('转存服务连接已变化，请刷新后重试')
            self.persist(service, identifier, row, 'active', '已更新完结信息，下次核对实际网盘内容', event='configured',
                         detail={'series_completed': completed, 'total_episodes': total})
        self.wake.set()
        return {'saved': True}

    def rebind(self, payload):
        """Explicitly bind a blocked follow-up to a verified account/task.

        A changed episode boundary also requires the matching source in the
        current registration. The destination baseline and history stay intact.
        """
        if (not isinstance(payload, dict) or set(payload) != {'id', 'task_key'}
                or type(payload.get('id')) is not int or payload['id'] < 1
                or not isinstance(payload.get('task_key'), str)
                or not re.fullmatch(r'[0-9a-f]{64}', payload['task_key'])):
            raise ValueError('请提供追更标识和当前转存任务指纹')
        identifier, expected_key = payload['id'], payload['task_key']
        with self.lock:
            credentials = self.credentials()
            service = service_identity(*credentials)
            if not service:
                raise ValueError('转存服务连接不可用，请先连接服务')
            with closing(self.connect()) as db:
                stored = db.execute('SELECT * FROM followups WHERE id=? AND service=?',
                                    (identifier, service)).fetchone()
            if not stored or stored['status'] in ('completed', 'stopped'):
                raise ValueError('这条追更不存在或已经归档')
            row = self.row(stored)
            if row['pending']:
                raise ValueError('任务正在核对配置变更，请先处理变更结果')
            client = self.client_factory(*credentials)
            if not client.followup_capabilities():
                raise ValueError('转存服务尚未提供追更接口，请使用一体化部署')
            data = client.read_data()
            accounts = [a for a in data.get('accounts', []) if isinstance(a, dict)
                        and a.get('name') == row['account']
                        and a.get('drive_type', 'quark') == row['drive']
                        and a.get('enabled', True) is True]
            if len(accounts) != 1:
                raise ValueError('当前账号未启用、移除或名称不唯一')
            tasks = data.get('tasklist')
            if not isinstance(tasks, list):
                raise ValueError('当前转存任务列表不可用')
            matches = [task for task in tasks if isinstance(task, dict)
                       and task_key(task) == expected_key]
            if len(matches) != 1:
                raise ValueError('请明确选择一个当前转存任务，任务已变化请刷新')
            task = matches[0]
            if (task.get('account_name') != row['account']
                    or task_path(task) != row['path']):
                raise ValueError('当前任务账号或保存目录与追更记录不一致')
            task_drive = task.get('drive_type') or task.get('drive')
            if ((task_drive and task_drive != row['drive'])
                    or not self._candidate_url(
                        {row['drive'] + '_url': task.get('shareurl', '')}, row['drive'])):
                raise ValueError('当前任务网盘类型或来源与追更记录不一致')
            start_episode = pattern_start_episode(task.get('pattern'))
            if start_episode != row.get('start_episode'):
                resource = self.resources.get(row['resource']['id'])
                expected_starts = source_start_episodes(resource, row['drive'], task.get('shareurl'))
                if resource['work_key'] != row['work_key'] or expected_starts != {start_episode}:
                    raise ValueError('当前任务的起始集数与登记来源不一致，请核对任务筛选')
                row.update(start_episode=start_episode,
                           missing_episodes=missing_episodes(start_episode, row['total_episodes'], row['episodes']))
            if service != self.service():
                raise ValueError('转存服务连接已变化，请刷新后重试')
            row['task'] = copy.deepcopy(task)
            row['pending'] = None
            current_identity = account_fingerprint(accounts[0])
            self.persist(service, identifier, row, 'active',
                         '已核对当前账号和精确转存任务，恢复追更核对',
                         event='identity_rebound',
                         detail={'task_key': expected_key, 'message': '管理员已明确核对账号和任务'},
                         account_fingerprint=current_identity)
            self.wake.set()
            return {'rebound': True, 'id': identifier, 'task_key': expected_key,
                    'account': row['account'], 'path': row['path'],
                    'account_fingerprint_changed': current_identity != stored['account_fingerprint']}

    # Keep the intent discoverable to callers that use the recovery wording.
    recover_identity = rebind
    rebind_identity = rebind

    @staticmethod
    def event(db, service, identifier, kind, row, detail):
        db.execute('INSERT INTO followup_events(service,followup_id,kind,title,detail) VALUES (?,?,?,?,?)',
                   (service, identifier, kind, row['title'], canonical({'drive': row['drive'], 'account': row['account'], **detail})))

    def persist(self, service, identifier, row, status, message, *, event=None, detail=None,
                account_fingerprint=None, previous_filter_task=None):
        row['message'] = message
        with closing(self.connect()) as db, db:
            if account_fingerprint is None:
                updated = db.execute(
                    'UPDATE followups SET status=?,payload=? WHERE id=? AND service=?',
                    (status, canonical(row), identifier, service))
            else:
                updated = db.execute(
                    'UPDATE followups SET status=?,account_fingerprint=?,payload=? WHERE id=? AND service=?',
                    (status, account_fingerprint, canonical(row), identifier, service))
            if updated.rowcount != 1:
                raise ValueError('追更记录或服务身份已变化，请刷新后重试')
            if previous_filter_task is not None:
                versions = list(association_versions(previous_filter_task))
                marks = ','.join('?' for _ in versions)
                db.execute(f"""UPDATE transfer_task_links SET task_key=?
                    WHERE service=? AND resource_id=? AND work_key=? AND account=? AND save_path=?
                    AND share_url=? AND task_key IN ({marks}) AND account_fingerprint=(
                        SELECT account_fingerprint FROM followups WHERE id=? AND service=?)""",
                    (task_key(row['task']), service, row['resource']['id'], row['work_key'], row['account'],
                     row['path'], row['task']['shareurl'], *versions, identifier, service))
            if event:
                self.event(db, service, identifier, event, row, detail or {'message': message})

    def replacement_title(self, service, row):
        """Read the current formal title without putting it in task payloads."""
        fallback = str(row.get('title', '') or '')
        if not self.title_resolver:
            return fallback
        try:
            with closing(self.connect()) as db:
                title = self.title_resolver(
                    service, row.get('work_key', ''), fallback,
                    [{'drive': row.get('drive', ''), 'account': row.get('account', ''),
                      'path': row.get('path', '')}], db)
            return title.strip() if isinstance(title, str) and title.strip() else fallback
        except (ValueError, KeyError, TypeError, sqlite3.Error):
            return fallback

    @staticmethod
    def exact(tasks, expected):
        return sum(canonical(task) == canonical(expected) for task in tasks) == 1

    def mutate(self, service, identifier, row, client, action, replacement=None):
        if service != self.service():
            raise ValueError('转存服务连接已变化，已停止操作')
        expected = copy.deepcopy(row['task'])
        target = {**expected, **(replacement or {})}
        if action == 'replace':
            target.pop('shareurl_ban', None)
        row['pending'] = {'action': action, 'expected': expected, 'target': target,
                          'managed': row['managed_pattern'] or bool(replacement and replacement.get('update_subdir') == r'(?!)')}
        self.persist(service, identifier, row, 'reconciling', '正在核对任务配置变更')
        try:
            client.followup_mutate(expected, action, replacement)
        except UnknownOutcome:
            self.persist(service, identifier, row, 'reconciling', '任务写入结果尚未确认，下次只核对结果，不重复提交')
            return False
        except CasError:
            row['pending'] = None
            self.persist(service, identifier, row, 'needs_review', '任务配置有变化或引擎正在运行，请核对后重试')
            return False
        return self.reconcile(service, identifier, row, client.read_data()['tasklist'])

    def reconcile(self, service, identifier, row, tasks):
        if service != self.service():
            raise ValueError('转存服务连接已变化，不能确认变更结果')
        pending = row['pending']
        matched_target = None
        if pending['action'] == 'replace':
            without_ban = lambda task: {key: value for key, value in task.items() if key != 'shareurl_ban'}
            substantive = without_ban(pending['target']) != without_ban(pending['expected'])
            targets = [task for task in tasks if task == pending['target'] or
                       (substantive and without_ban(task) == without_ban(pending['target']))]
            if len(targets) == 1:
                matched_target = targets[0]
        if pending['action'] == 'remove':
            occupying = [t for t in tasks if t.get('account_name') == row['account'] and task_path(t) == row['path']]
            if not occupying:
                row['pending'] = None
                row['archived_task'] = pending['expected']
                self.persist(service, identifier, row, 'completed', '已确认全集齐全，已移除追更任务并归档', event='completed',
                             detail={'episodes': row['episodes'], 'total': row['total_episodes']})
                return True
        elif matched_target is not None:
            previous_task = row['task']
            previous_source = previous_task['shareurl']
            managed = pending.get('managed', row['managed_pattern'])
            row['task'], row['pending'], row['managed_pattern'] = matched_target, None, managed
            changed_source = previous_source != row['task']['shareurl']
            self.persist(service, identifier, row, 'active', '已接续到原保存目录，等待转存引擎下次定时执行' if changed_source else '已更新缺集过滤规则',
                         event='source_replaced' if changed_source else None,
                         previous_filter_task=None if changed_source else previous_task)
            return True
        self.persist(service, identifier, row, 'reconciling', '远程变更尚未核实，请核对转存任务；不会重复提交')
        return False

    def check(self, identifier, *, force_repair=False):
        if type(identifier) is not int or identifier < 1:
            raise ValueError('追更标识不正确')
        if type(force_repair) is not bool:
            raise ValueError('补源重试标识不正确')
        with self.lock:
            credentials = self.credentials()
            service = service_identity(*credentials)
            with closing(self.connect()) as db:
                stored = db.execute('SELECT * FROM followups WHERE id=? AND service=?', (identifier, service)).fetchone()
            if stored is None:
                raise ValueError('当前服务没有这条追更任务')
            row = self.row(stored)
            if row['status'] in ('completed', 'stopped'):
                return {'checked': True, 'status': row['status']}
            if self.registration_managed:
                try:
                    registration = self.resources.get(row['resource']['id'])
                except ValueError:
                    return {'checked': True, 'status': 'stopped'}
            client = self.client_factory(*credentials)
            target_checked = False
            try:
                data = client.read_data()
                tasks = data['tasklist']
                accounts = [a for a in data.get('accounts', []) if isinstance(a, dict)
                            and a.get('name') == row['account']
                            and a.get('drive_type', 'quark') == row['drive']]
                if len(accounts) != 1 or accounts[0].get('enabled', True) is not True:
                    self.source_health.record(service=service, followup_id=identifier, work_key=row['work_key'],
                                              drive=row['drive'], account=row['account'], source_url=row['task'].get('shareurl', ''),
                                              status='auth_required', error_code='account_unavailable',
                                              error='网盘账号已停用、移除或身份无法核实', needs_review=True)
                    self.persist(service, identifier, row, 'needs_review', '网盘账号已停用、移除或身份无法核实，已暂停追更，请重新确认账号和目录')
                    return {'checked': True, 'status': 'needs_review', 'identity_blocked': True}
                current_identity = account_fingerprint(accounts[0])
                stored_identity = stored['account_fingerprint']
                if not stored_identity:
                    self.persist(service, identifier, row, 'needs_review', '旧追更任务缺少账号身份基线，请重新确认账号和目录')
                    return {'checked': True, 'status': 'needs_review', 'identity_blocked': True}
                if stored_identity != current_identity:
                    self.source_health.record(service=service, followup_id=identifier, work_key=row['work_key'],
                                              drive=row['drive'], account=row['account'], account_fingerprint=current_identity,
                                              source_url=row['task'].get('shareurl', ''), status='auth_required',
                                              error_code='identity_changed', error='网盘账号登录身份已变化', needs_review=True)
                    self.persist(service, identifier, row, 'needs_review', '网盘账号登录身份已变化，已暂停追更，请重新确认账号和目录')
                    return {'checked': True, 'status': 'needs_review', 'identity_blocked': True}
                if row['pending']:
                    self.reconcile(service, identifier, row, tasks)
                    return {'checked': True}
                occupants = [t for t in tasks if t.get('account_name') == row['account'] and task_path(t) == row['path']]
                grouped = self.registration_managed and self._registered_source_group(
                    occupants, service, registration, row['drive'], row['account'], current_identity, row['path'])
                if len(occupants) != 1 and not grouped:
                    self.persist(service, identifier, row, 'needs_review', '保存目录的任务数量有变化，请核对，不会混用多个任务')
                    return {'checked': True}
                if not self.exact(tasks, row['task']):
                    if self.registration_managed:
                        matches = [t for t in tasks if schedule_identity(t) == schedule_identity(row['task'])]
                    else:
                        # Standalone legacy watchers accept the engine's provider-specific failure reason.
                        def without_ban(task):
                            return {k: v for k, v in task.items() if k != 'shareurl_ban'}
                        matches = [t for t in tasks if without_ban(t) == without_ban(row['task'])]
                    if len(matches) != 1:
                        self.persist(service, identifier, row, 'needs_review', '原转存任务已被编辑或移除，请核对，不会操作其他任务')
                        return {'checked': True}
                    row['task'] = matches[0]
                snapshot = client.followup_snapshot(row['account'], row['path'])
                snapshot_files = snapshot.get('files', []) if isinstance(snapshot, dict) else []
                if snapshot.get('complete') is not True:
                    self.destination_snapshots.capture(
                        service=service, work_key=row['work_key'], followup_id=identifier,
                        drive=row['drive'], account=row['account'], account_fingerprint=current_identity,
                        directory_id=str(snapshot.get('folder_id', '')), normalized_path=row['path'],
                        task_key=task_key(row['task']), entries=snapshot_files, complete=False,
                        reason='目录读取不完整')
                    self.persist(service, identifier, row, 'unavailable', '保存目录尚未完整读取，保留上次进度，稍后重试')
                    return {'checked': True}
                if snapshot.get('account_name') != row['account'] or snapshot.get('drive_type') != row['drive']:
                    raise CasError('目录账号不符')
                entries = snapshot['files']
                episodes = sorted({n for f in entries if valid_file_size(f)
                                   and (n := file_episode(f, row['season'], row['path'])) is not None
                                   and (row['total_episodes'] is None or n <= row['total_episodes'])})
                snapshot_entries = []
                for entry in entries:
                    item = dict(entry)
                    item['episode'] = file_episode(entry, row['season'], row['path'])
                    item['season'] = row['season']
                    snapshot_entries.append(item)
                self.destination_snapshots.capture(
                    service=service, work_key=row['work_key'], followup_id=identifier,
                    drive=row['drive'], account=row['account'], account_fingerprint=current_identity,
                    directory_id=str(snapshot.get('folder_id', '')), normalized_path=row['path'],
                    task_key=task_key(row['task']), entries=snapshot_entries, complete=True,
                    latest_season=row['season'], latest_episode=max(episodes) if episodes else None,
                    episode_numbers=episodes)
                baseline = {f['path']: {'fid': f['fid'], 'size': f.get('size', 0), 'name': f['name']} for f in entries}
                previous = row['baseline']
                additions = _new_instalment_files(row, previous, baseline)
                added = [file['name'] for file in additions]
                identities = [file['instalment'] for file in additions]
                new_episodes = sorted({number for _, unit, number, _ in identities if unit == '集'} - set(row['episodes']))
                start_episode = row.get('start_episode')
                row.update(baseline=baseline, episodes=episodes,
                           missing_episodes=missing_episodes(start_episode, row['total_episodes'], episodes))
                with closing(self.connect()) as db:
                    row['last_checked'] = db.execute("SELECT strftime('%Y-%m-%dT%H:%M:%fZ','now')").fetchone()[0]
                self.persist(service, identifier, row, 'active', '目录核对完成', event='update' if (added or new_episodes) else ('baseline' if previous is None else None),
                             detail={'files': added[:500], 'file_count': len(added), 'episodes': new_episodes,
                                     'baseline_episodes': episodes if previous is None else []})
                target_checked = True
                if grouped:
                    # Registered sources keep their own filters and priorities. This legacy
                    # progress record observes the shared folder without replacing either task.
                    return {'checked': True, 'target_checked': True}
                source = client.followup_source(row['account'], row['task']['shareurl'])
                source_state = source.get('state')
                self.source_health.record(
                    service=service, followup_id=identifier, work_key=row['work_key'], drive=row['drive'],
                    account=row['account'], account_fingerprint=current_identity,
                    source_url=row['task']['shareurl'],
                    status=source_state if source_state in ('available', 'invalid', 'unavailable') else 'unknown',
                    error_code='source_unavailable' if source_state == 'unavailable' else '',
                    error='来源暂时无法核对' if source_state == 'unavailable' else '',
                    confirmed_progress={'episodes': episodes, 'complete': source.get('complete') is True})
                if source.get('state') == 'unavailable':
                    self.persist(service, identifier, row, 'unavailable', '来源暂时无法核对，稍后重试，不视为链接失效')
                elif source.get('state') == 'invalid':
                    if row.get('year') is None:
                        self.persist(service, identifier, row, 'needs_review', '来源已失效，请在作品登记补全年份后核对补源与归档')
                    elif row['series_completed'] and row['total_episodes'] and len(episodes) == row['total_episodes']:
                        if self.registration_managed:
                            self.persist(service, identifier, row, 'active', '本盘正片已存齐，请在作品登记核对所有网盘后手动删除')
                        else:
                            self.mutate(service, identifier, row, client, 'remove')
                    elif (row['series_completed'] and row['total_episodes'] and
                          start_episode and not row['missing_episodes']):
                        self.persist(service, identifier, row, 'waiting_source',
                                     '转存范围内已无缺集，目标目录尚未存齐全季，已保留追更任务')
                    elif any(((number := file_episode(entry, row['season'], row['path'])) is not None
                              and number >= (start_episode or 1)
                              and not valid_file_size(entry)) for entry in entries):
                        self.persist(service, identifier, row, 'needs_review',
                                     '来源已失效，但正片文件大小缺失或为零，无法确认全集；已保留原任务')
                    else:
                        self.find_replacement(
                            service, identifier, row, client,
                            force_repair=force_repair,
                            replacement_title=self.replacement_title(service, row))
                elif source.get('state') == 'available':
                    # The registration worker verifies the actual programme files before restoring this pause.
                    if self.registration_managed and row['task'].get('shareurl_ban'):
                        return {'checked': True, 'target_checked': target_checked}
                    if row['managed_pattern']:
                        if source.get('complete') is not True:
                            self.persist(service, identifier, row, 'unavailable', '新来源目录未读完整，保留当前过滤规则，稍后重试')
                            return {'checked': True, 'target_checked': target_checked}
                        pattern = verified_source_pattern(source['files'], set(episodes), row['season'],
                                                          row['total_episodes'], start_episode) or start_episode_marker(start_episode) + r'(?!)'
                        if row['task'].get('pattern') != pattern or row['task'].get('shareurl_ban'):
                            self.mutate(service, identifier, row, client, 'replace',
                                        {'shareurl': row['task']['shareurl'], 'pattern': pattern, 'update_subdir': r'(?!)'})
                    elif row['task'].get('shareurl_ban'):
                        self.mutate(service, identifier, row, client, 'replace',
                                    {'shareurl': row['task']['shareurl'], 'pattern': row['task'].get('pattern') or '.*'})
                else:
                    raise CasError('来源响应异常')
            except (CasError, ValueError, KeyError, TypeError):
                self.persist(service, identifier, row, 'reconciling' if row['pending'] else 'unavailable',
                             '接口暂时无法核对，保留任务和已知进度，稍后重试')
            return {'checked': True, 'target_checked': target_checked}

    @staticmethod
    def _candidate_url(candidate, drive):
        """Return one strictly scoped share URL for the active drive.

        Discovery adapters are untrusted input.  In particular, never hand a
        service URL, an arbitrary host, or a URL for the other drive to the
        transfer engine's source probe.
        """
        values = []
        direct = candidate.get(drive + '_url') if isinstance(candidate, dict) else None
        if direct:
            values.append(direct)
        links = candidate.get('cloud_links', []) if isinstance(candidate, dict) else []
        if isinstance(links, list):
            values.extend(links[:20])
        expected = {'baidu': 'pan.baidu.com', 'quark': 'pan.quark.cn'}.get(drive)
        for value in values:
            if not isinstance(value, str) or len(value) > 4000 or any(
                    char.isspace() or ord(char) < 32 for char in value):
                continue
            try:
                parsed = urlsplit(value)
                host = parsed.hostname
                port = parsed.port
                fragment = parsed.fragment
                safe_fragment = (not fragment or bool(re.fullmatch(
                    r'/?list/share(?:/[A-Za-z0-9._~!$&\'()*+,;=:@%/-]+)?', fragment)))
                valid = (parsed.scheme == 'https' and host == expected
                         and not parsed.username and not parsed.password and port is None
                         and safe_fragment and re.fullmatch(r'/s/[^/]+/?', parsed.path or '')
                         and '\\' not in value)
            except (TypeError, ValueError):
                continue
            if not valid:
                continue
            return value
        return ''

    @staticmethod
    def _candidate_matches(row, candidate):
        """Require a conservative identity match before probing a URL."""
        if not isinstance(candidate, dict):
            return False
        expected = normalize_title(str(row.get('title', '') or ''))
        actual = normalize_title(str(candidate.get('title') or candidate.get('candidate_title') or ''))
        if not expected or not actual:
            return False
        if actual != expected:
            # Search services commonly append a season/year/quality token.  A
            # free-form suffix such as another title is ambiguous and must be
            # reviewed instead of being silently merged.
            suffix = actual[len(expected):] if actual.startswith(expected) else ''
            if not suffix or not re.fullmatch(
                    r'(?:s\d{1,3}e\d{1,5}|ep?\d{1,5}|e\d{1,5}|s\d{1,3}|season\d{1,3}|第\d{1,3}季|第\d{1,3}集|(?:19|20)\d{2}|'
                    r'4k|2160p|1080p|720p|480p|hdr|杜比|国语|粤语|中字)+', suffix, re.I):
                return False
        text = ' '.join(str(candidate.get(key, '') or '')
                        for key in ('title', 'candidate_title', 'description'))
        year = row.get('year')
        years = {int(value) for value in re.findall(r'(?<!\d)((?:19|20)\d{2})(?!\d)', text)}
        if year is not None and years and year not in years:
            return False
        season = row.get('season')
        seasons = {int(first or second) for first, second in re.findall(
            r'(?i)(?:\bS|\bSeason\s*|第)(\d{1,3})(?!\d)|第(\d{1,3})季', text)}
        return not seasons or season in seasons

    @staticmethod
    def _candidate_id(candidate):
        value = candidate.get('id') if isinstance(candidate, dict) else None
        return value if type(value) is int and value > 0 else None

    @staticmethod
    def _candidate_identity(url):
        """Deduplicate one source while retaining its selected folder."""
        return share_identity(url, include_fragment=True)

    @staticmethod
    def _repair_summary(search_summary, candidates):
        """Keep repair evidence valid, useful, and below the SQLite JSON cap."""
        result = {}
        for key in ('search_attempted_at', 'search_keyword', 'failure_code', 'failure_reason'):
            if key in search_summary:
                value = search_summary[key]
                result[key] = value if key == 'search_attempted_at' else str(value)[:300]
        if isinstance(search_summary.get('source_failures'), list):
            result['source_failures'] = [
                {'source_id': str(item.get('source_id', ''))[:60],
                 'error': str(item.get('error', ''))[:80]}
                for item in search_summary['source_failures'][:3]
                if isinstance(item, dict)]
        compact = []
        for item in candidates:
            if not isinstance(item, dict):
                continue
            compact.append({
                'candidate_resource_id': item.get('candidate_resource_id'),
                'candidate_source_url': str(item.get('candidate_source_url', ''))[:120],
                'result': str(item.get('result', ''))[:60],
                'failure_code': str(item.get('failure_code', ''))[:80],
                'failure_reason': str(item.get('failure_reason', ''))[:100],
                **({'candidate_title': str(item['candidate_title'])[:80]} if item.get('candidate_title') else {}),
            })
        prior_count = search_summary.get('candidate_count')
        result['candidate_count'] = max(
            len(compact), prior_count if type(prior_count) is int and prior_count >= 0 else 0)
        # Keep as many compact records as the 4 KiB storage budget allows. The
        # count and omission marker make a large ambiguous result auditable
        # even when the complete candidate list cannot fit in one row.
        result['candidates'] = []
        for item in compact:
            trial = {**result, 'candidates': [*result['candidates'], item]}
            if len(json.dumps(trial, ensure_ascii=False, separators=(',', ':'))) > 3600:
                break
            result['candidates'].append(item)
        if len(result['candidates']) < len(compact):
            result['candidates_truncated'] = True
            result['omitted_candidate_count'] = len(compact) - len(result['candidates'])
        elif search_summary.get('candidates_truncated'):
            result['candidates_truncated'] = True
            result['omitted_candidate_count'] = max(
                0, int(search_summary.get('omitted_candidate_count') or 0))
        return result

    def find_replacement(self, service, identifier, row, client, *, force_repair=False,
                         replacement_title=None):
        task = row['task']
        start_episode = row.get('start_episode')
        managed_filter = row['managed_pattern'] or (start_episode and pattern_start_episode(task.get('pattern')) == start_episode)
        if task.get('replace') or task.get('update_subdir_resave_mode') or (not managed_filter and task.get('pattern', '.*') not in ('', '.*')):
            self.persist(service, identifier, row, 'needs_review', '任务有自定义重命名、过滤或覆盖目录规则，需要先人工核对换源')
            self.source_health.start_repair(service=service, followup_id=identifier, work_key=row['work_key'],
                                            drive=row['drive'], account=row['account'],
                                            old_task_key=task_key(task), old_source_url=task.get('shareurl', ''))
            return
        repair = self.source_health.start_repair(
            service=service, followup_id=identifier, work_key=row['work_key'], drive=row['drive'],
            account=row['account'], old_task_key=task_key(task), old_source_url=task.get('shareurl', ''))
        review_pending = repair.get('result') == 'needs_review' and not force_repair
        search_title = replacement_title or row.get('title', '')
        match_row = {**row, 'title': search_title}
        candidates = self.resources.candidates(row['work_key'])
        # A different registration may allow saving from its share only at a
        # later episode. Rediscovering the same share must respect that limit.
        later_start_sources = {
            self._candidate_identity(source['url'])
            for candidate in candidates for source in candidate.get('source_links') or ()
            if source['drive'] == row['drive'] and (source.get('start_episode') or 1) > (start_episode or 1)
        }
        saved = set(row['episodes'])
        candidate_results = []
        verified = []
        verified_identities = set()

        def record(candidate, *, result, url='', failure_code='', failure_reason='', summary=None, verified_flag=False):
            summary = dict(summary or {})
            candidate_results.append({
                'candidate_resource_id': self._candidate_id(candidate),
                'candidate_source_url': url[:4000] if isinstance(url, str) else '',
                'result': result, 'failure_code': failure_code,
                'failure_reason': failure_reason,
                **summary,
            })
            return self.source_health.record_candidate(
                repair['id'], candidate_resource_id=self._candidate_id(candidate),
                candidate_source_url=url, summary={
                    'episodes': summary.get('episodes', [])[:100] if isinstance(summary.get('episodes'), list) else [],
                    'pattern': str(summary.get('pattern', ''))[:500],
                    'candidate_title': str(summary.get('candidate_title', ''))[:300],
                }, result=result,
                failure_code=failure_code, failure_reason=failure_reason,
                verified=verified_flag)

        for candidate in candidates:
            url = self._candidate_url(candidate, row['drive'])
            if not url or url == task['shareurl']:
                if url != task['shareurl']:
                    record(candidate, result='needs_review', url=url,
                           failure_code='invalid_candidate', failure_reason='候选未提供当前网盘的有效分享链接')
                continue
            if (candidate.get('year') != row['year'] or candidate.get('season') != row['season']
                    or not self._candidate_matches(match_row, candidate)):
                record(candidate, result='needs_review', url=url,
                       failure_code='identity_mismatch', failure_reason='候选片名、年份或季数无法与登记作品严格对应')
                continue
            if self._candidate_identity(url) in later_start_sources:
                record(candidate, result='needs_review', url=url, failure_code='start_episode_mismatch',
                       failure_reason='候选来源的起始集数晚于当前任务')
                continue
            if not quality(row['resource'], row['drive']) or quality(row['resource'], row['drive']) != quality(candidate, row['drive']):
                record(candidate, result='needs_review', url=url,
                       failure_code='quality_mismatch', failure_reason='候选清晰度或版本标签与原任务不一致')
                continue
            source = client.followup_source(row['account'], url)
            if source.get('state') != 'available' or source.get('complete') is not True:
                record(candidate, result='unavailable', url=url,
                       failure_code='candidate_unavailable', failure_reason='候选来源不可用')
                continue
            pattern = verified_source_pattern(source['files'], saved, row['season'], row['total_episodes'], start_episode)
            if not pattern:
                record(candidate, result='needs_review', url=url,
                       failure_code='candidate_progress_unclear', failure_reason='候选来源集数不足或无法确认')
                continue
            identity = self._candidate_identity(url)
            if identity in verified_identities:
                continue
            summary = {'episodes': sorted(saved), 'pattern': pattern,
                       'candidate_title': str(candidate.get('title') or candidate.get('candidate_title') or '')[:300]}
            record(candidate, result='candidate_verified', url=url, summary=summary, verified_flag=True)
            verified.append((candidate, url, pattern, summary))
            verified_identities.add(identity)

        # Local registrations are preferred, but an invalid source may have no
        # usable registration.  Search configured discovery adapters only after
        # those candidates have been checked.
        search_summary = dict(repair.get('candidate_summary') or {})
        last_attempt = repair.get('candidate_summary', {}).get('search_attempted_at')
        cooldown = (not force_repair and isinstance(last_attempt, (int, float))
                    and time.time() - last_attempt < 300)
        if cooldown and isinstance(search_summary.get('candidates'), list):
            # Preserve the last search evidence while the retry window is
            # active; a second check must not erase the reason shown to the
            # administrator just because it deliberately skipped the network.
            candidate_results.extend(search_summary['candidates'][:50])
        if not verified and self.replacement_searcher and not cooldown and not review_pending:
            search_summary = {'search_attempted_at': time.time(), 'search_keyword': str(search_title)[:200]}
            try:
                search_row = copy.deepcopy(row)
                search_row['_replacement_title'] = search_title
                result = self.replacement_searcher(search_row)
                online = result.get('items', []) if isinstance(result, dict) else result
                if not isinstance(online, list):
                    raise ValueError('搜索结果格式不正确')
                for candidate in online[:50]:
                    if not isinstance(candidate, dict):
                        record({}, result='needs_review', failure_code='invalid_candidate', failure_reason='搜索候选格式不正确')
                        continue
                    url = self._candidate_url(candidate, row['drive'])
                    if not url or url == task['shareurl']:
                        if url != task['shareurl']:
                            record(candidate, result='needs_review', url=url,
                                   failure_code='invalid_candidate', failure_reason='候选未提供当前网盘的有效分享链接')
                        continue
                    if self._candidate_identity(url) in verified_identities:
                        continue
                    if self._candidate_identity(url) in later_start_sources:
                        record(candidate, result='needs_review', url=url, failure_code='start_episode_mismatch',
                               failure_reason='候选来源的起始集数晚于当前任务')
                        continue
                    if not self._candidate_matches(match_row, candidate):
                        record(candidate, result='needs_review', url=url,
                               failure_code='identity_mismatch', failure_reason='候选片名、年份或季数无法与登记作品严格对应')
                        continue
                    if not quality(row['resource'], row['drive']) or quality(row['resource'], row['drive']) != quality(candidate, row['drive']):
                        record(candidate, result='needs_review', url=url,
                               failure_code='quality_mismatch', failure_reason='候选清晰度或版本标签与原任务不一致')
                        continue
                    source = client.followup_source(row['account'], url)
                    if source.get('state') != 'available' or source.get('complete') is not True:
                        record(candidate, result='unavailable', url=url,
                               failure_code='candidate_unavailable', failure_reason='候选来源不可用')
                        continue
                    pattern = verified_source_pattern(source['files'], saved, row['season'], row['total_episodes'], start_episode)
                    if not pattern:
                        record(candidate, result='needs_review', url=url,
                               failure_code='candidate_progress_unclear', failure_reason='候选来源集数不足或无法确认')
                        continue
                    summary = {'episodes': sorted(saved), 'pattern': pattern,
                               'candidate_title': str(candidate.get('title') or candidate.get('candidate_title') or '')[:300]}
                    record(candidate, result='candidate_verified', url=url, summary=summary, verified_flag=True)
                    verified.append((candidate, url, pattern, summary))
                if isinstance(result, dict):
                    if result.get('failure_code') and not search_summary.get('failure_code'):
                        search_summary['failure_code'] = str(result.get('failure_code'))[:120]
                        search_summary['failure_reason'] = str(result.get('failure_reason') or '已启用资源来源暂时无法搜索')[:1000]
                    failures = [item for item in result.get('sources', [])
                                if isinstance(item, dict) and item.get('status') == 'error']
                    if failures:
                        search_summary['source_failures'] = [
                            {'source_id': str(item.get('source_id', ''))[:100],
                             'error': str(item.get('error', 'unavailable'))[:120]}
                            for item in failures[:20]]
            except Exception:
                search_summary['failure_code'] = 'resource_search_unavailable'
                search_summary['failure_reason'] = '已启用资源来源暂时无法搜索'

        if len(verified) == 1:
            candidate, url, pattern, summary = verified[0]
            replaced = self.mutate(service, identifier, row, client, 'replace',
                                   {'shareurl': url, 'pattern': pattern, 'update_subdir': r'(?!)'})
            safe_summary = {'episodes': summary.get('episodes', [])[:100],
                            'pattern': str(summary.get('pattern', ''))[:500],
                            'candidate_title': str(summary.get('candidate_title', ''))[:300]}
            self.source_health.record_candidate(
                repair['id'], candidate_resource_id=self._candidate_id(candidate), candidate_source_url=url,
                candidate_task_key=task_key(row['task']), summary={**safe_summary, **self._repair_summary(search_summary, candidate_results)},
                result='source_replaced' if replaced else 'reconciling', verified=replaced)
            return
        if len(verified) > 1:
            self.persist(service, identifier, row, 'needs_review',
                         '找到多个可接续来源，无法安全判断唯一版本，请人工核对')
            self.source_health.record_candidate(
                repair['id'], summary=self._repair_summary(search_summary, candidate_results),
                result='needs_review', failure_code='multiple_candidates',
                failure_reason='存在多个满足片名、版本和进度条件的来源')
            return
        if review_pending:
            # A previous ambiguous result stays reviewable without repeatedly
            # searching every configured source. Newly registered local
            # candidates were still checked above and can resolve it.
            self.persist(service, identifier, row, 'needs_review',
                         row.get('message') or '来源修复需要人工核对')
            self.source_health.record_candidate(
                repair['id'], summary=self._repair_summary(search_summary, candidate_results),
                result='needs_review',
                failure_code=repair.get('failure_code') or 'needs_review',
                failure_reason=repair.get('failure_reason') or '来源修复仍需人工核对')
            return
        self.persist(service, identifier, row, 'waiting_source',
                     '来源已失效，尚无可接续的同作品同季同版本来源；保留原目录，收集新来源后自动重试')
        self.source_health.record_candidate(repair['id'], summary=self._repair_summary(search_summary, candidate_results),
                                            result='waiting_source',
                                            failure_code=search_summary.get('failure_code', 'no_candidate'),
                                            failure_reason=search_summary.get('failure_reason', '没有满足身份、完整性和进度条件的候选来源'))

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.halt.clear()
        self.thread = threading.Thread(target=self.worker, daemon=True, name='binding-followups')
        self.thread.start()

    def worker(self):
        while not self.halt.is_set():
            cycle_error = None
            self.health.beat('followup', stage='scan', status='running', started=True,
                             next_check_at=time.time() + 300)
            try:
                with closing(self.connect()) as db:
                    identifiers = [row[0] for row in db.execute("SELECT id FROM followups WHERE service=? AND status NOT IN ('completed','stopped')", (self.service(),))]
                for identifier in identifiers:
                    if self.halt.is_set():
                        break
                    self.health.beat('followup', stage='check', status='running',
                                     next_check_at=time.time() + 300)
                    try:
                        self.check(identifier)
                    except (ValueError, CasError, OSError, sqlite3.Error) as error:
                        cycle_error = error
                        self.health.error('followup', error, stage='check',
                                          next_check_at=time.time() + 300)
                    except Exception as error:
                        self.health.error('followup', error, stage='check',
                                          next_check_at=time.time() + 300)
                        raise
                if not self.halt.is_set():
                    self.health.beat('followup', stage='check' if cycle_error else 'idle',
                                     status='error' if cycle_error else 'idle', error=cycle_error,
                                     completed=True, next_check_at=time.time() + 300)
            except (OSError, sqlite3.Error) as error:
                self.health.error('followup', error, stage='scan',
                                  next_check_at=time.time() + 300)
            except Exception as error:
                self.health.error('followup', error, stage='scan')
                raise
            self.wake.wait(300)
            self.wake.clear()

    def stop(self):
        self.halt.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=2)
        if self.thread is None or not self.thread.is_alive():
            self.health.beat('followup', stage='stopped', status='stopped')
