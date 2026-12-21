"""Durable opt-in episode notifications, produced only from verified own files.

The event cursor and pending batches survive restarts. A batch is committed to
the delivery queue in the same SQLite transaction as its episode deduplication.
Remote verification is deliberately outside that transaction.
"""
import json
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone, timedelta
from urllib.parse import urlsplit

from .registration_notifications import RegistrationNotifications
from . import registration_notice_rechecks as rechecks
from .remote_library import service_identity
from .web_store import WebStore
from .destination_snapshots import DestinationSnapshotStore
from .worker_health import WorkerHealth
from .status_contract import attach


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def numbers(values):
    return sorted({n for n in values if type(n) is int and 1 <= n <= 10000})


def episode_text(values):
    return '、'.join(str(n) for n in numbers(values))


class UpdateNotifications:
    poll_seconds = 60

    def __init__(self, path, credentials, followups, deliveries, verified_links,
                 title_resolver=None, channel_ready=None, registration_inventories=None, registration_title_resolver=None,
                 registration_baseline=None):
        self.path, self.credentials = str(path), credentials
        self.followups, self.deliveries, self.verified_links = followups, deliveries, verified_links
        self.registrations = RegistrationNotifications(self, registration_inventories) if registration_inventories else None
        self.registration_baseline = registration_baseline
        self.title_resolver = registration_title_resolver if self.registrations else title_resolver
        self.channel_ready = channel_ready or (lambda _channel: False)
        self.destination_snapshots = DestinationSnapshotStore(path)
        self.lock = threading.RLock()
        self.halt, self.wake = threading.Event(), threading.Event()
        self.thread = None
        self.health = WorkerHealth(stale_after=max(180, self.poll_seconds * 3))
        self.health.register('notifications')
        with closing(self.connect()) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS update_subscriptions (
                    service TEXT NOT NULL, work_key TEXT NOT NULL, enabled INTEGER NOT NULL,
                    group_ids TEXT NOT NULL, urls TEXT NOT NULL, cursor INTEGER NOT NULL,
                    announced TEXT NOT NULL, status TEXT NOT NULL, message TEXT NOT NULL,
                    proofs TEXT NOT NULL DEFAULT '[]', baseline_pending TEXT NOT NULL DEFAULT '[]',
                    version INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(service,work_key));
                CREATE TABLE IF NOT EXISTS update_batches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, service TEXT NOT NULL, work_key TEXT NOT NULL,
                    title TEXT NOT NULL, episodes TEXT NOT NULL, status TEXT NOT NULL,
                    text TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')));
                CREATE TABLE IF NOT EXISTS update_batch_jobs (
                    batch_id INTEGER NOT NULL, job_id INTEGER NOT NULL UNIQUE,
                    PRIMARY KEY(batch_id,job_id));
                CREATE INDEX IF NOT EXISTS update_batches_service_work
                    ON update_batches(service, work_key, id DESC);
                CREATE INDEX IF NOT EXISTS update_batches_service_status
                    ON update_batches(service, status, id DESC);
            ''')
            with db:
                db.execute('BEGIN IMMEDIATE')
                if 'baseline_pending' not in {row['name'] for row in db.execute('PRAGMA table_info(update_subscriptions)')}:
                    db.execute("ALTER TABLE update_subscriptions ADD COLUMN baseline_pending TEXT NOT NULL DEFAULT '[]'")
                if 'version' not in {row['name'] for row in db.execute('PRAGMA table_info(update_subscriptions)')}:
                    db.execute("ALTER TABLE update_subscriptions ADD COLUMN version INTEGER NOT NULL DEFAULT 0")
                if 'instalments' not in {row['name'] for row in db.execute('PRAGMA table_info(update_batches)')}:
                    db.execute("ALTER TABLE update_batches ADD COLUMN instalments TEXT NOT NULL DEFAULT '[]'")
                if self.registrations:
                    self.registrations.prepare_db(db)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def service(self):
        return service_identity(*self.credentials())

    @staticmethod
    def subscription(row):
        return {**dict(row), 'enabled': bool(row['enabled']),
                'group_ids': json.loads(row['group_ids']), 'urls': json.loads(row['urls']),
                'announced': json.loads(row['announced']), 'drives': json.loads(row['proofs']),
                'baseline_pending': json.loads(row['baseline_pending'])}

    def allow_job(self, db, job):
        """Revalidate update jobs at claim time against the live subscription.

        Unknown/sending jobs can outlive a pause or target edit.  Once an
        operator reconciles and retries such a job, it must be cancelled rather
        than delivering an obsolete notification.
        """
        mapping = db.execute('''SELECT b.* FROM update_batch_jobs m
            JOIN update_batches b ON b.id=m.batch_id WHERE m.job_id=?''', (job['id'],)).fetchone()
        if not mapping:
            return True
        try:
            current_service = self.service()
        except Exception:
            current_service = None
        stored = db.execute('SELECT * FROM update_subscriptions WHERE service=? AND work_key=?',
                            (mapping['service'], mapping['work_key'])).fetchone()
        valid = bool(current_service and mapping['service'] == current_service and stored and stored['enabled'])
        if valid:
            group_ids = json.loads(stored['group_ids'])
            valid = job['group_id'] in group_ids
        job_version = str(job['subscription_version'] or '')
        if valid:
            # Jobs created before subscription revisions were introduced have
            # no safe version proof.  Cancel them instead of allowing an old
            # message body or share URL through after a later configuration.
            valid = bool(job_version) and job_version == str(stored['version'])
        if valid and self.registrations:
            rows = self.registrations.rows(mapping['work_key'], db)
            valid = bool(rows) and mapping['instalments'] != '[]'
            if valid and mapping['registration_scope'] != rechecks.registration_scope(
                    db, current_service, mapping['work_key'], rows):
                rechecks.cancel_for_recheck(db, current_service, mapping['work_key'], job, mapping['instalments'])
                self.wake.set()
                return False
        if not valid:
            db.execute("UPDATE delivery_jobs SET status='cancelled',last_error=?,updated_at=? WHERE id=? AND status IN ('pending','failed')",
                       ('作品通知已暂停、移除目标群或订阅版本已变化', datetime.now(timezone.utc).isoformat(timespec='seconds'), job['id']))
        return valid

    def tracked(self, service, work_key=None):
        with closing(self.connect()) as db:
            sql = 'SELECT * FROM followups WHERE service=?'
            args = [service]
            if work_key is not None:
                sql += ' AND work_key=?'
                args.append(work_key)
            return [self.followups.row(row) for row in db.execute(sql, args)]

    def state(self, work_key=None):
        service = self.service()
        works = self.registrations.works(service, work_key) if self.registrations else {}
        for row in ([] if self.registrations else self.tracked(service, work_key)):
            work = works.setdefault(row['work_key'], {key: row[key] for key in ('work_key', 'title', 'year', 'season')})
            drive = {key: row[key] for key in ('drive', 'account', 'path', 'episodes')}
            drive['snapshot'] = self.destination_snapshots.latest(
                row['work_key'], row['drive'], row['account'], service=service, path=row['path'])
            work.setdefault('drives', []).append(drive)
            work['drives'][-1]['baseline_ready'] = row['baseline'] is not None
        with closing(self.connect()) as db:
            if self.title_resolver:
                for work in works.values():
                    try:
                        work['title'] = self.title_resolver(service, work['work_key'], work['title'], work['drives'], db)
                    except (ValueError, KeyError, TypeError) as error:
                        work['title_error'] = str(error)
            subscriptions = []
            work_filter = ' AND work_key=?' if work_key is not None else ''
            arguments = (service, work_key) if work_key is not None else (service,)
            for stored in db.execute('SELECT * FROM update_subscriptions WHERE service=?' + work_filter, arguments):
                if self.registrations and stored['work_key'] not in works:
                    continue
                sub = self.subscription(stored)
                sub['drives'] = [{**row, 'status': row.get('state', 'unavailable'),
                                  'message': row.get('reason', '')} for row in sub['drives']]
                subscriptions.append(attach(
                    {key: sub[key] for key in ('work_key', 'enabled', 'group_ids', 'status', 'message', 'drives')} |
                    {drive + '_url': sub['urls'].get(drive, '') for drive in ('baidu', 'quark')},
                    'notification'))
            batches = []
            for row in db.execute('SELECT * FROM update_batches WHERE service=?' + work_filter + ' ORDER BY id DESC LIMIT 100', arguments):
                jobs = [attach(dict(job), 'delivery', message_key='last_error') for job in db.execute('''SELECT d.id,d.group_id,d.title,d.target_name,d.status,d.last_error,
                    d.created_at,d.updated_at FROM update_batch_jobs m JOIN delivery_jobs d ON d.id=m.job_id
                    WHERE m.batch_id=? ORDER BY d.id''', (row['id'],))]
                status = row['status']
                if jobs:
                    statuses = {job['status'] for job in jobs}
                    if len(statuses) == 1:
                        status = next(iter(statuses))
                    elif 'unknown' in statuses:
                        status = 'unknown'
                    elif 'sending' in statuses:
                        status = 'sending'
                    elif 'failed' in statuses:
                        status = 'failed'
                    else:
                        status = 'partial'
                item = attach({**dict(row), 'status': status, 'episodes': json.loads(row['episodes']), 'instalments': json.loads(row['instalments']), 'jobs': jobs}, 'notification')
                # Keep the stored title and message as historical snapshots.
                # The current formal title is a display-only projection of the
                # matching work and must never rewrite an already queued body.
                current = works.get(row['work_key'])
                item['current_title'] = current.get('title', row['title']) if current else row['title']
                if current and current.get('title_error'):
                    item['title_error'] = current['title_error']
                for job in jobs:
                    job['current_title'] = item['current_title']
                    if current and current.get('title_error'):
                        job['title_error'] = current['title_error']
                batches.append(item)
        return {'works': list(works.values()), 'subscriptions': subscriptions,
                'batches': batches, 'poll_seconds': self.poll_seconds}

    def configure(self, payload):
        required = {'work_key', 'enabled', 'group_ids', 'baidu_url', 'quark_url'}
        if not isinstance(payload, dict) or set(payload) - {'expected_targets'} != required:
            raise ValueError('请填写作品、通知群和自有分享配置')
        work_key, enabled, group_ids = payload['work_key'], payload['enabled'], payload['group_ids']
        if (not isinstance(work_key, str) or type(enabled) is not bool or not isinstance(group_ids, list)
                or any(type(value) is not int or value < 1 for value in group_ids) or len(group_ids) > 100):
            raise ValueError('作品或群通知配置不正确')
        group_ids = sorted(set(group_ids))
        if enabled and not group_ids:
            raise ValueError('启用自动通知前请选择目标群')
        urls = {}
        for drive, host in (('baidu', 'pan.baidu.com'), ('quark', 'pan.quark.cn')):
            value = payload[drive + '_url']
            if not isinstance(value, str) or len(value) > 8192:
                raise ValueError('自有分享链接不正确')
            value = value.strip()
            if value:
                try:
                    parsed = urlsplit(value)
                    if (parsed.scheme != 'https' or parsed.hostname != host or parsed.username or parsed.password
                            or parsed.port or not parsed.path.startswith('/s/') or not parsed.path[3:]):
                        raise ValueError
                except ValueError:
                    raise ValueError('自有分享链接必须是对应网盘的 HTTPS 分享地址') from None
            urls[drive] = value
        with self.lock:
            service = self.service()
            rows = self.registrations.rows(work_key) if self.registrations else self.tracked(service, work_key)
            if not service or not rows:
                raise ValueError('请先选择一部已登记的作品')
            with WebStore(self.path) as store:
                groups = {row['id']: row for row in store.groups()}
            if enabled:
                for identifier in group_ids:
                    group = groups.get(identifier)
                    if not group or not group['enabled'] or group['channel'] not in ('qq', 'xiaohongshu'):
                        raise ValueError('请选择已启用的 QQ 群或已校准的小红书群目标')
                    if group['channel'] == 'xiaohongshu' and not self.channel_ready('xiaohongshu'):
                        raise ValueError('小红书执行端尚未登录或校准完成')
            if self.registrations:
                from .transfer_links import TransferLinks
                bad_url = any(urls[d] in TransferLinks._resource_urls(row, d) for d in urls if urls[d] for row in rows)
            else:
                bad_url = any(urls[row['drive']] and urls[row['drive']] == row['resource'].get(row['drive'] + '_url') for row in rows)
            if bad_url:
                raise ValueError('通知不能直接使用转存来源链接，请填写自己的分享或留空自动创建')
            announced = [] if self.registrations else sorted({episode for row in rows for episode in row['episodes']})
            baseline_after = time.time()
            if self.registrations and enabled:
                with closing(self.connect()) as reader:
                    active = reader.execute('SELECT enabled FROM update_subscriptions WHERE service=? AND work_key=?',
                                            (service, work_key)).fetchone()
                # A cached inventory from before opt-in may omit a file that was
                # already present when the administrator enabled this subscription.
                inventory = {}
                if not active or not active['enabled']:
                    inventory = self.registrations.read(service, rows, self.registration_baseline)
                drives, inventory = self.registrations.targets(rows, inventory)
            with closing(self.connect()) as db, db:
                db.execute('BEGIN IMMEDIATE')
                if enabled:
                    current_groups = {g['id']: dict(g) for g in db.execute('SELECT * FROM groups')}
                    if 'expected_targets' in payload:
                        WebStore.check_targets([groups[key] for key in group_ids], payload['expected_targets'])
                    if any(current_groups.get(key) != groups[key] for key in group_ids):
                        raise ValueError('目标群已变化，请刷新后重新选择')
                if self.registrations and [(r['id'],r['updated_at']) for r in rows] != [
                        (r['id'],r['updated_at']) for r in self.registrations.rows(work_key, db)]:
                    raise ValueError('作品登记已变化，请刷新后选择')
                old = db.execute('SELECT * FROM update_subscriptions WHERE service=? AND work_key=?', (service, work_key)).fetchone()
                if (self.registrations and old and bool(old['enabled']) == enabled
                        and json.loads(old['group_ids']) == group_ids and json.loads(old['urls']) == urls):
                    return {'saved': True, 'enabled': enabled}
                version = (int(old['version']) if old and old['version'] is not None else 0) + 1
                if old:
                    announced = numbers([*announced, *json.loads(old['announced'])])
                cursor = db.execute('SELECT COALESCE(MAX(id),0) FROM followup_events WHERE service=?', (service,)).fetchone()[0]
                # An active edit must not acknowledge unsent episodes: fixing a
                # share URL should resume its waiting batch, not discard it.
                if old and old['enabled'] and enabled:
                    cursor, announced = old['cursor'], json.loads(old['announced'])
                    baseline_pending = json.loads(old['baseline_pending'])
                else:
                    baseline_pending = [row['id'] for row in rows] if enabled else []
                if self.registrations:
                    baseline_pending = []
                    if enabled and not (old and old['enabled']):
                        self.registrations.reset(db, service, work_key)
                        self.registrations._baseline(db, service, work_key, drives, inventory, baseline_after)
                if not enabled:
                    if self.registrations:
                        rechecks.clear(db, service, work_key)
                    db.execute('''UPDATE delivery_jobs SET status='cancelled',last_error='作品通知配置已暂停'
                        WHERE status IN ('pending','failed') AND id IN (SELECT m.job_id FROM update_batch_jobs m
                        JOIN update_batches b ON b.id=m.batch_id WHERE b.service=? AND b.work_key=?)''', (service, work_key))
                    db.execute("UPDATE update_batches SET status='cancelled' WHERE service=? AND work_key=? AND status='waiting_verification'", (service, work_key))
                elif self.registrations and old and old['enabled']:
                    rechecks.reconfigure(db, service, work_key, old, group_ids, urls, version)
                elif old and old['enabled'] and json.loads(old['group_ids']) != group_ids:
                    # Keep jobs still targeting selected groups; only removed
                    # targets lose their queued intent.
                    for job in db.execute('''SELECT d.id,d.group_id FROM delivery_jobs d
                        JOIN update_batch_jobs m ON m.job_id=d.id JOIN update_batches b ON b.id=m.batch_id
                        WHERE d.status IN ('pending','failed') AND b.service=? AND b.work_key=?''', (service, work_key)):
                        if job['group_id'] not in group_ids:
                            db.execute("UPDATE delivery_jobs SET status='cancelled',last_error='此群已移出作品通知目标' WHERE id=?", (job['id'],))
                db.execute('''INSERT INTO update_subscriptions(service,work_key,enabled,group_ids,urls,cursor,announced,status,message,baseline_pending,version)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(service,work_key) DO UPDATE SET enabled=excluded.enabled,
                    group_ids=excluded.group_ids,urls=excluded.urls,cursor=excluded.cursor,announced=excluded.announced,
                    status=excluded.status,message=excluded.message,proofs='[]',baseline_pending=excluded.baseline_pending,version=excluded.version ''',
                    (service, work_key, int(enabled), dump(group_ids), dump(urls), cursor, dump(announced),
                     'waiting_update' if enabled else 'disabled', '首次完整核对建立基线，此后通知网盘实际新增内容' if enabled else '已暂停，未领取的通知已取消', dump(baseline_pending), version))
                if service != self.service():
                    raise ValueError('转存服务连接已变化，请刷新后重新配置')
        self.wake.set()
        return {'saved': True, 'enabled': enabled}

    def consume(self, service, work_key, fresh_baselines=None):
        """Advance the cursor atomically with creation/merging of the durable batch."""
        if self.registrations:
            return
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            stored = db.execute('SELECT * FROM update_subscriptions WHERE service=? AND work_key=? AND enabled=1', (service, work_key)).fetchone()
            if not stored:
                return
            sub = self.subscription(stored)
            fresh_baselines = fresh_baselines or {}
            baseline_pending = set(sub['baseline_pending'])
            events = list(db.execute('''SELECT e.* FROM followup_events e JOIN followups f ON f.id=e.followup_id
                WHERE e.service=? AND f.service=? AND f.work_key=? AND e.id>? ORDER BY e.id''',
                (service, service, work_key, sub['cursor'])))
            announced, new, silent_baseline = set(sub['announced']), set(), set()
            for identifier, episodes in fresh_baselines.items():
                if identifier in baseline_pending:
                    silent_baseline.update(numbers(episodes))
            for event in events:
                detail = json.loads(event['detail'])
                if event['kind'] == 'baseline':
                    silent_baseline.update(numbers(detail.get('baseline_episodes', [])))
                elif event['kind'] == 'update' and event['followup_id'] not in baseline_pending:
                    new.update(numbers(detail.get('episodes', [])))
            baseline_pending.difference_update(fresh_baselines)
            pending = db.execute("SELECT * FROM update_batches WHERE service=? AND work_key=? AND status='waiting_verification' ORDER BY id LIMIT 1", (service, work_key)).fetchone()
            if pending:
                new.update(json.loads(pending['episodes']))
            # The first baseline of a newly registered second disk must not
            # swallow a real update from an already tracked disk, nor erase a
            # batch waiting for share verification.
            new.difference_update(announced)
            announced.update(silent_baseline - new)
            if pending:
                db.execute('UPDATE update_batches SET episodes=?,status=? WHERE id=?',
                           (dump(sorted(new)), 'waiting_verification' if new else 'cancelled', pending['id']))
            elif new:
                title = events[-1]['title']
                db.execute('INSERT INTO update_batches(service,work_key,title,episodes,status) VALUES (?,?,?,?,?)',
                           (service, work_key, title, dump(sorted(new)), 'waiting_verification'))
            cursor = events[-1]['id'] if events else sub['cursor']
            db.execute('UPDATE update_subscriptions SET cursor=?,announced=?,baseline_pending=? WHERE service=? AND work_key=?',
                       (cursor, dump(sorted(announced)), dump(sorted(baseline_pending)), service, work_key))

    def dispatch(self, service, work_key):
        if self.registrations:
            return self.registrations.process(service, work_key)
        with closing(self.connect()) as db:
            stored = db.execute('SELECT * FROM update_subscriptions WHERE service=? AND work_key=? AND enabled=1', (service, work_key)).fetchone()
            batch = db.execute("SELECT * FROM update_batches WHERE service=? AND work_key=? AND status='waiting_verification' ORDER BY id LIMIT 1", (service, work_key)).fetchone()
        if not stored or not batch:
            return 0
        sub = self.subscription(stored)
        episodes = json.loads(batch['episodes'])
        if not episodes:
            return 0
        proof = self.verified_links(work_key, episodes, sub)
        drives = proof.get('drives', [])
        usable = [row for row in drives if row.get('state') == 'verified' and row.get('url')]
        ready = sorted(set(episodes) & {n for row in usable for n in row.get('episodes', [])})
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('SELECT * FROM update_subscriptions WHERE service=? AND work_key=? AND enabled=1', (service, work_key)).fetchone()
            current_batch = db.execute('SELECT * FROM update_batches WHERE id=?', (batch['id'],)).fetchone()
            if (service != self.service() or not current or current['cursor'] != stored['cursor']
                    or current['urls'] != stored['urls'] or current['group_ids'] != stored['group_ids']
                    or current['version'] != stored['version']
                    or not current_batch or current_batch['status'] != 'waiting_verification'
                    or current_batch['episodes'] != batch['episodes']):
                return 0
            ready = sorted(set(ready) - set(json.loads(current['announced'])))
            if not ready:
                reason = '；'.join(row.get('reason', '') for row in drives if row.get('reason')) or '等待自己的网盘目录和分享链接完成验证'
                db.execute("UPDATE update_subscriptions SET status='waiting_verification',message=?,proofs=? WHERE service=? AND work_key=?",
                           (reason[:1000], dump(drives), service, work_key))
                return 0
            groups = [dict(row) for row in db.execute("SELECT * FROM groups WHERE enabled=1 AND channel IN ('qq','xiaohongshu')") if row['id'] in sub['group_ids']]
            if not groups:
                db.execute("UPDATE update_subscriptions SET status='needs_review',message='目标群已停用或删除，请重新选择' WHERE service=? AND work_key=?", (service, work_key))
                return 0
            title = batch['title']
            if self.title_resolver:
                # Use the same write transaction for title metadata and queue
                # insertion, so a concurrent edit cannot leave stale text.
                rows = [self.followups.row(row) for row in db.execute(
                    'SELECT * FROM followups WHERE service=? AND work_key=?', (service, work_key))]
                try:
                    title = self.title_resolver(service, work_key, title, rows, db)
                except ValueError as error:
                    db.execute("UPDATE update_subscriptions SET status='needs_review',message=? WHERE service=? AND work_key=?",
                               (str(error)[:1000], service, work_key))
                    return 0
            text = self.message(title, ready, usable)
            remaining = sorted(set(episodes) - set(ready))
            if remaining:
                queued_id = db.execute('INSERT INTO update_batches(service,work_key,title,episodes,status,text) VALUES (?,?,?,?,?,?)',
                    (service, work_key, title, dump(ready), 'queued', text)).lastrowid
                db.execute('UPDATE update_batches SET episodes=? WHERE id=?', (dump(remaining), batch['id']))
            else:
                queued_id = batch['id']
                db.execute("UPDATE update_batches SET status='queued',title=?,text=? WHERE id=?", (title, text, queued_id))
            jobs = self.deliveries.enqueue(groups, {'title': title, 'text': text}, f'update:{queued_id}',
                                           subscription_version=str(current['version']), db=db)
            db.executemany('INSERT OR IGNORE INTO update_batch_jobs(batch_id,job_id) VALUES (?,?)', ((queued_id, job['id']) for job in jobs))
            announced = numbers([*json.loads(current['announced']), *ready])
            db.execute('UPDATE update_subscriptions SET announced=?,status=?,message=?,proofs=? WHERE service=? AND work_key=?',
                (dump(announced), 'waiting_verification' if remaining else 'active',
                 '部分剧集已入队，其他剧集等待网盘核实' if remaining else f'已确认新增第 {episode_text(ready)} 集，为 {len(jobs)} 个群生成通知',
                 dump(drives), service, work_key))
        return len(jobs)

    @staticmethod
    def message(title, episodes, drives):
        lines = [f'《{title}》更新通知', f'自己的网盘已确认新增：第 {episode_text(episodes)} 集']
        for row in drives:
            available = sorted(set(episodes) & set(row.get('episodes', [])))
            if available:
                label = '百度网盘' if row['drive'] == 'baidu' else '夸克网盘'
                lines.append(f'{label}（本次已核实第 {episode_text(available)} 集）：{row["url"]}')
        lines.append('核对时间：' + datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S') + '（北京时间）')
        return '\n'.join(lines)

    def process(self):
        with self.lock:
            service = self.service()
            with closing(self.connect()) as db:
                keys = [row[0] for row in db.execute('SELECT work_key FROM update_subscriptions WHERE service=? AND enabled=1', (service,))]
            queued = 0
            for work_key in keys:
                if self.halt.is_set() or service != self.service():
                    break
                try:
                    if self.registrations:
                        queued += self.registrations.process(service, work_key)
                        continue
                    fresh_baselines = {}
                    identity_blocked = False
                    for row in self.tracked(service, work_key):
                        check_result = {}
                        if row['status'] != 'completed':
                            check_result = self.followups.check(row['id'])
                            identity_blocked = identity_blocked or check_result.get('identity_blocked') is True
                        current = next((item for item in self.tracked(service, work_key) if item['id'] == row['id']), None)
                        if current and current['baseline'] is not None and (current['status'] == 'completed' or
                                check_result.get('target_checked') is True):
                            fresh_baselines[row['id']] = current['episodes']
                    if identity_blocked:
                        with closing(self.connect()) as db, db:
                            db.execute("UPDATE update_subscriptions SET status='needs_review',message='网盘账号身份需要重新确认，已暂停本次更新通知' WHERE service=? AND work_key=?",
                                       (service, work_key))
                        continue
                    self.consume(service, work_key, fresh_baselines)
                    queued += self.dispatch(service, work_key)
                except (ValueError, OSError, sqlite3.Error, RuntimeError) as error:
                    self.health.error('notifications', error, stage='verify',
                                      next_check_at=time.time() + self.poll_seconds)
                    with closing(self.connect()) as db, db:
                        db.execute("UPDATE update_subscriptions SET status='needs_review',message='核对暂未完成，已保留待通知更新，稍后重试' WHERE service=? AND work_key=?", (service, work_key))
            return {'checked': True, 'queued': queued}

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.halt.clear()
        self.thread = threading.Thread(target=self.worker, daemon=True, name='binding-update-notifications')
        self.thread.start()

    def worker(self):
        while not self.halt.is_set():
            self.health.beat('notifications', stage='poll', status='running', started=True,
                             next_check_at=time.time() + self.poll_seconds)
            try:
                self.process()
            except (ValueError, OSError, sqlite3.Error, RuntimeError) as error:
                self.health.error('notifications', error, stage='poll',
                                  next_check_at=time.time() + self.poll_seconds)
            except Exception as error:
                self.health.error('notifications', error, stage='poll')
                raise
            else:
                if self.health.state('notifications')['status'] != 'error':
                    self.health.beat('notifications', stage='idle', status='idle',
                                     completed=True, next_check_at=time.time() + self.poll_seconds)
            self.wake.wait(self.poll_seconds)
            self.wake.clear()

    def stop(self):
        self.halt.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=2)
        if self.thread is None or not self.thread.is_alive():
            self.health.beat('notifications', stage='stopped', status='stopped')
