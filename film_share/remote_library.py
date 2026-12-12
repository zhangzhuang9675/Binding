"""Persistent, read-only directory index. Remote credentials never enter this cache."""
import hashlib
import json
import random
import threading
from collections import Counter
from datetime import datetime, timezone, timedelta

from .cas_client import CasError
from .models import Drive, Folder
from .web_store import WebStore


IDENTITY_CHANGED_ISSUE = '账号身份已变化，旧仓库已失效，正在重新同步'
SCAN_FAILURE_ISSUE = '目录读取失败，请检查账号登录状态和转存服务，再重试失败目录'
MAX_DIRECTORY_ATTEMPTS = 5
MIN_REQUEST_INTERVAL = 1.0


def _parse_time(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None


def _stamp(value=None):
    return (value or datetime.now(timezone.utc)).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _error_class(error):
    text = str(error or '').lower()
    if any(token in text for token in ('401', '403', 'unauthor', 'forbidden', '登录', '身份', '账号')):
        return 'auth_required'
    if 'timeout' in text or 'timed out' in text:
        return 'timeout'
    return 'network'


def service_identity(base, token):
    return hashlib.sha256((base.rstrip('/') + '\0' + token).encode()).hexdigest() if base and token else ''


def account_fingerprint(account):
    """Return an opaque version for account identity and credentials.

    The scan root is a Binding preference. It should trigger a rescan when it
    changes, but it must not look like a new login identity to follow-up and
    catalog associations.
    """
    account = dict(account or {})
    account.pop('sync_root_fid', None)
    account.pop('sync_root_path', None)
    return hashlib.sha256(json.dumps(
        account, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def account_summary(data):
    accounts = data['accounts']
    names = Counter(a.get('name') for a in accounts if isinstance(a.get('name'), str))
    result = {}
    for a in accounts:
        name, drive = a.get('name'), a.get('drive_type', 'quark')
        if not isinstance(name, str) or not name or len(name) > 200 or drive not in ('baidu', 'quark'):
            continue
        issue = '账号名称重复，请在转存服务中改为唯一名称' if names[name] > 1 else ('auto 是转存服务保留名称，请改为其他名称' if name == 'auto' else '')
        root_fid = a.get('sync_root_fid', '0')
        root_path = a.get('sync_root_path', '/')
        if (not isinstance(root_fid, str) or not root_fid or len(root_fid) > 500
                or any(char in root_fid for char in ('\x00', '\r', '\n'))):
            root_fid = '0'
        if (not isinstance(root_path, str) or not root_path.startswith('/') or len(root_path) > 2000
                or any(part in ('.', '..') for part in root_path.split('/'))
                or any(char in root_path for char in ('\x00', '\r', '\n'))
                or (root_path != '/' and (root_path.endswith('/') or '//' in root_path))):
            root_path = '/'
        result[drive, name] = {
            'drive': drive,
            'account': name,
            'enabled': bool(a.get('enabled', True)) and not issue,
            'issue': issue,
            'fingerprint': account_fingerprint(a),
            'sync_root_fid': root_fid,
            'sync_root_path': root_path,
        }
    return list(result.values())


def _path_in_root(path, root):
    """Return whether a cached folder belongs to the account's scan root."""
    if not isinstance(path, str) or not isinstance(root, str) or not root.startswith('/'):
        return False
    if root == '/':
        return path.startswith('/')
    return path == root or path.startswith(root.rstrip('/') + '/')


class RemoteLibrary:
    def __init__(self, path, credentials):
        self.path, self.credentials = path, credentials
        self.lock = threading.RLock()
        self.halt = threading.Event()
        self.thread = None
        with WebStore(path) as s:
            s.db.executescript('''
                CREATE TABLE IF NOT EXISTS remote_accounts (
                    service TEXT, drive TEXT, account TEXT, enabled INTEGER, present INTEGER,
                    linked INTEGER, status TEXT, generation INTEGER DEFAULT 0, issue TEXT DEFAULT '',
                    last_sync TEXT, scanned INTEGER DEFAULT 0, accessible INTEGER DEFAULT 0,
                    account_fingerprint TEXT NOT NULL DEFAULT '',
                    last_request_at TEXT, last_success_at TEXT, backoff_until TEXT,
                    consecutive_failures INTEGER NOT NULL DEFAULT 0,
                    last_error_code TEXT NOT NULL DEFAULT '',
                    sync_root_fid TEXT NOT NULL DEFAULT '0',
                    sync_root_path TEXT NOT NULL DEFAULT '/',
                    PRIMARY KEY(service,drive,account));
                CREATE TABLE IF NOT EXISTS remote_folders (
                    service TEXT, drive TEXT, account TEXT, fid TEXT, name TEXT, path TEXT, generation INTEGER,
                    account_fingerprint TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY(service,drive,account,fid));
                CREATE TABLE IF NOT EXISTS remote_queue (
                    service TEXT, drive TEXT, account TEXT, generation INTEGER, fid TEXT, path TEXT,
                    depth INTEGER, status TEXT, attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    next_retry_at TEXT,
                    PRIMARY KEY(service,drive,account,generation,fid));
                CREATE TABLE IF NOT EXISTS remote_links (
                    service TEXT, work_key TEXT, drive TEXT, account TEXT, fid TEXT,
                    PRIMARY KEY(service,work_key,drive,account,fid));
                CREATE TABLE IF NOT EXISTS remote_tasks (service TEXT PRIMARY KEY, data TEXT);
            ''')
            columns = {row['name'] for row in s.db.execute('PRAGMA table_info(remote_queue)')}
            if 'attempts' not in columns:
                s.db.execute("ALTER TABLE remote_queue ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
            if 'last_error' not in columns:
                s.db.execute("ALTER TABLE remote_queue ADD COLUMN last_error TEXT NOT NULL DEFAULT ''")
            for table in ('remote_accounts', 'remote_folders'):
                columns = {row['name'] for row in s.db.execute(f'PRAGMA table_info({table})')}
                if 'account_fingerprint' not in columns:
                    s.db.execute(f"ALTER TABLE {table} ADD COLUMN account_fingerprint TEXT NOT NULL DEFAULT ''")
            for column, definition in (
                ('last_request_at', 'TEXT'),
                ('last_success_at', 'TEXT'),
                ('backoff_until', 'TEXT'),
                ('consecutive_failures', 'INTEGER NOT NULL DEFAULT 0'),
                ('last_error_code', "TEXT NOT NULL DEFAULT ''"),
                ('sync_root_fid', "TEXT NOT NULL DEFAULT '0'"),
                ('sync_root_path', "TEXT NOT NULL DEFAULT '/'"),
            ):
                columns = {row['name'] for row in s.db.execute('PRAGMA table_info(remote_accounts)')}
                if column not in columns:
                    s.db.execute(f"ALTER TABLE remote_accounts ADD COLUMN {column} {definition}")
            columns = {row['name'] for row in s.db.execute('PRAGMA table_info(remote_queue)')}
            if 'next_retry_at' not in columns:
                s.db.execute("ALTER TABLE remote_queue ADD COLUMN next_retry_at TEXT")
            if 'latest_file_ms' not in columns:
                s.db.execute("ALTER TABLE remote_queue ADD COLUMN latest_file_ms INTEGER")
            with s.db:
                s.db.execute("UPDATE remote_queue SET status='pending' WHERE status='running'")

    def current(self):
        return service_identity(*self.credentials())

    def discover(self, service, data):
        if not service:
            raise ValueError('请先配置转存服务地址和令牌')
        summaries = account_summary(data)
        tasks = [{k: row[k] for k in ('taskname', 'account_name', 'savepath') if isinstance(row.get(k), str)} for row in data['tasklist'][:100]]
        with self.lock, WebStore(self.path) as s, s.db:
            if service != self.current():
                raise ValueError('连接配置已改变，请重新连接')
            previous = {(a['drive'], a['account']): a for a in s.db.execute('SELECT * FROM remote_accounts WHERE service=?', (service,))}
            s.db.execute('UPDATE remote_accounts SET present=0 WHERE service=?', (service,))
            for a in summaries:
                key = (service, a['drive'], a['account'])
                old = previous.get((a['drive'], a['account']))
                s.db.execute('''INSERT INTO remote_accounts(service,drive,account,enabled,present,linked,status,issue,account_fingerprint,sync_root_fid,sync_root_path)
                    VALUES (?,?,?,?,1,?,'idle',?,?,?,?) ON CONFLICT(service,drive,account) DO UPDATE SET
                    enabled=excluded.enabled,present=1,
                    account_fingerprint=excluded.account_fingerprint,
                    sync_root_fid=excluded.sync_root_fid,
                    sync_root_path=excluded.sync_root_path,
                    issue=CASE WHEN excluded.issue<>'' THEN excluded.issue ELSE remote_accounts.issue END''',
                    (*key, int(a['enabled']), int(a['enabled']), a['issue'], a['fingerprint'],
                     a['sync_root_fid'], a['sync_root_path']))
                identity_changed = old is not None and old['account_fingerprint'] != a['fingerprint']
                root_changed = old is not None and (
                    old['sync_root_fid'] != a['sync_root_fid'] or
                    old['sync_root_path'] != a['sync_root_path'])
                if identity_changed:
                    s.db.execute('DELETE FROM remote_links WHERE service=? AND drive=? AND account=?', key)
                    s.db.execute("UPDATE remote_accounts SET scanned=0,accessible=0,last_success_at=NULL,last_error_code='',status='stopped',issue=? WHERE service=? AND drive=? AND account=?",
                                 (IDENTITY_CHANGED_ISSUE, *key))
                if a['enabled'] and (old is None or identity_changed and old['linked'] or root_changed and old['linked'] or (old['linked'] and (not old['present'] or not old['enabled']))):
                    self._enqueue(s, key, IDENTITY_CHANGED_ISSUE if identity_changed else '')
            s.db.execute("UPDATE remote_accounts SET status='unavailable',generation=generation+1,accessible=0 WHERE service=? AND (present=0 OR enabled=0)", (service,))
            s.db.execute('INSERT OR REPLACE INTO remote_tasks VALUES (?,?)', (service, json.dumps(tasks, ensure_ascii=False)))
        return self.state(service)

    def _enqueue(self, s, key, issue=''):
        # Queue state describes directory indexing only. Keep the previous
        # access result so a verified token does not become abnormal while a
        # rescan is waiting or running.
        s.db.execute("UPDATE remote_accounts SET generation=generation+1,status='queued',scanned=0,issue=? WHERE service=? AND drive=? AND account=?", (issue, *key))
        generation = s.db.execute('SELECT generation FROM remote_accounts WHERE service=? AND drive=? AND account=?', key).fetchone()[0]
        s.db.execute('DELETE FROM remote_queue WHERE service=? AND drive=? AND account=?', key)
        account = s.db.execute(
            'SELECT sync_root_fid,sync_root_path FROM remote_accounts WHERE service=? AND drive=? AND account=?',
            key).fetchone()
        root_fid = account['sync_root_fid'] if account and account['sync_root_fid'] else '0'
        root_path = account['sync_root_path'] if account and account['sync_root_path'] else '/'
        s.db.execute("INSERT INTO remote_queue (service,drive,account,generation,fid,path,depth,status,attempts,last_error) VALUES (?,?,?,?,?,?,0,'pending',0,'')",
                     (*key, generation, root_fid, root_path))

    def sync(self, service, drive=None, account=None):
        with self.lock, WebStore(self.path) as s, s.db:
            rows = s.db.execute('SELECT * FROM remote_accounts WHERE service=? AND enabled=1 AND present=1 AND linked=1', (service,)).fetchall()
            rows = [a for a in rows if drive is None or (a['drive'] == drive and a['account'] == account)]
            if not rows:
                raise ValueError('没有可同步的已关联账号，请先连接服务')
            for a in rows:
                self._enqueue(s, (service, a['drive'], a['account']))
        return {'queued': len(rows)}

    def retry_failed(self, service, drive=None, account=None):
        """Requeue only failed directories in the current scan generation."""
        with self.lock, WebStore(self.path) as s, s.db:
            rows = s.db.execute(
                'SELECT drive,account,generation FROM remote_accounts '
                'WHERE service=? AND enabled=1 AND present=1 AND linked=1', (service,)).fetchall()
            rows = [row for row in rows if drive is None or (row['drive'] == drive and row['account'] == account)]
            if not rows:
                raise ValueError('没有可重试的已关联账号，请先连接服务')
            queued = 0
            for row in rows:
                cursor = s.db.execute(
                    "UPDATE remote_queue SET status='pending',last_error='',next_retry_at=NULL "
                    "WHERE service=? AND drive=? AND account=? AND generation=? AND status='failed'",
                    (service, row['drive'], row['account'], row['generation']))
                queued += cursor.rowcount
                if cursor.rowcount:
                    s.db.execute(
                        "UPDATE remote_accounts SET status='queued',issue='' "
                        "WHERE service=? AND drive=? AND account=? AND generation=?",
                        (service, row['drive'], row['account'], row['generation']))
        return {'queued': queued}

    def link(self, service, drive, account, linked):
        if type(linked) is not bool:
            raise ValueError('关联状态格式不正确')
        with self.lock, WebStore(self.path) as s, s.db:
            key = (service, drive, account)
            a = s.db.execute('SELECT * FROM remote_accounts WHERE service=? AND drive=? AND account=?', key).fetchone()
            if not a or not a['present'] or not a['enabled']:
                raise ValueError('账号不可用，请重新连接服务')
            s.db.execute("UPDATE remote_accounts SET linked=?,generation=generation+1,status='stopped' WHERE service=? AND drive=? AND account=?", (int(linked), *key))
            if linked:
                self._enqueue(s, key)
        return {'linked': linked}

    def cancel(self, service, drive=None, account=None):
        with self.lock, WebStore(self.path) as s, s.db:
            query = "UPDATE remote_accounts SET status='stopped',generation=generation+1 WHERE service=? AND status IN ('queued','running')"
            params = (service,)
            if drive is not None:
                query += ' AND drive=? AND account=?'
                params += (drive, account)
            s.db.execute(query, params)
        return {'stopped': True}

    def state(self, service):
        with self.lock, WebStore(self.path) as s:
            rows = s.db.execute('''SELECT a.*, (SELECT count(*) FROM remote_folders f WHERE f.service=a.service AND f.drive=a.drive AND f.account=a.account AND f.account_fingerprint=a.account_fingerprint
                    AND (a.sync_root_path='/' OR f.path=a.sync_root_path OR substr(f.path,1,length(a.sync_root_path)+1)=a.sync_root_path || '/')) AS folders,
                (SELECT count(*) FROM remote_queue q WHERE q.service=a.service AND q.drive=a.drive AND q.account=a.account AND q.generation=a.generation AND q.status='pending') AS pending,
                (SELECT count(*) FROM remote_queue q WHERE q.service=a.service AND q.drive=a.drive AND q.account=a.account AND q.generation=a.generation AND q.status='failed') AS failed
                FROM remote_accounts a WHERE service=? AND present=1 ORDER BY drive,account''', (service,)).fetchall()
            accounts = [{k: row[k] for k in ('drive','account','enabled','linked','status','issue','last_sync','last_request_at','last_success_at',
                                               'backoff_until','consecutive_failures','last_error_code','scanned','accessible','folders','pending','failed')} for row in rows]
            for account, row in zip(accounts, rows):
                account['sync_root_fid'] = row['sync_root_fid'] or '0'
                account['sync_root_path'] = row['sync_root_path'] or '/'
            for a in accounts:
                for k in ('enabled', 'linked', 'accessible'):
                    a[k] = bool(a[k])
                a['retryable'] = a['failed'] > 0
                if not a['enabled']:
                    a['health'] = 'unknown'
                elif a['last_error_code'] == 'auth_required':
                    a['health'] = 'auth_required'
                elif a['backoff_until']:
                    a['health'] = 'degraded'
                elif a['enabled'] and a['accessible']:
                    a['health'] = 'healthy'
                elif a['status'] in ('partial', 'unavailable'):
                    a['health'] = 'degraded'
                else:
                    a['health'] = 'unknown'
                a['last_probe_at'] = a.pop('last_request_at')
                a['cooldown_until'] = a.pop('backoff_until')
            taskrow = s.db.execute('SELECT data FROM remote_tasks WHERE service=?', (service,)).fetchone()
        return {'accounts': accounts, 'tasks': json.loads(taskrow[0]) if taskrow else [], 'active': any(a['status'] in ('queued','running') and a['linked'] and a['enabled'] for a in accounts)}

    def folders(self, service, work_key=None):
        with self.lock, WebStore(self.path) as s:
            query = '''SELECT f.drive,f.account,f.fid,f.name,f.path,a.sync_root_path,q.latest_file_ms FROM remote_folders f JOIN remote_accounts a
                ON (f.service=a.service AND f.drive=a.drive AND f.account=a.account AND f.account_fingerprint=a.account_fingerprint)
                LEFT JOIN remote_queue q ON q.service=f.service AND q.drive=f.drive AND q.account=f.account
                    AND q.fid=f.fid AND q.path=f.path AND q.generation=f.generation AND q.status='done'
                WHERE f.service=? AND a.present=1 AND a.enabled=1 AND a.linked=1'''
            args = (service,)
            if work_key is not None:
                query += ' AND EXISTS (SELECT 1 FROM remote_links l WHERE l.service=f.service AND l.work_key=? AND l.drive=f.drive AND l.account=f.account AND l.fid=f.fid)'
                args += (work_key,)
            rows = s.db.execute(query, args).fetchall()
            return [Folder(Drive(r['drive']), r['account'], r['fid'], r['name'], r['path'], r['latest_file_ms'])
                    for r in rows if _path_in_root(r['path'], r['sync_root_path'] or '/')]

    def confirm(self, service, work_key, folder):
        with self.lock, WebStore(self.path) as s, s.db:
            if service != self.current():
                raise ValueError('连接配置已改变，请刷新后重新确认')
            s.db.execute('INSERT OR IGNORE INTO remote_links VALUES (?,?,?,?,?)', (service, work_key, folder.drive.value, folder.account, folder.folder_id))

    def validate_account(self, client, drive, account):
        data = client.read_data()
        matches = [a for a in account_summary(data) if a['drive'] == drive and a['account'] == account and a['enabled']]
        if len(matches) != 1:
            raise CasError('账号已停用、移除或名称重复')
        # Only an opaque account-version digest leaves this validation method.
        # A renamed/replaced account or changed login cannot reuse old previews.
        raw = next(a for a in data['accounts'] if a.get('name') == account
                   and a.get('drive_type', 'quark') == drive)
        return account_fingerprint(raw)

    def process_next(self, service, client, *, respect_rate_limit=False):
        with self.lock, WebStore(self.path) as s, s.db:
            q = s.db.execute('''SELECT q.* FROM remote_queue q JOIN remote_accounts a
                ON(q.service=a.service AND q.drive=a.drive AND q.account=a.account AND q.generation=a.generation)
                WHERE q.service=? AND q.status='pending' AND a.present=1 AND a.enabled=1 AND a.linked=1
                AND a.status IN ('queued','running')
                AND (q.next_retry_at IS NULL OR q.next_retry_at<=?) ORDER BY q.rowid LIMIT 1''',
                (service, _stamp())).fetchone()
            if q is None:
                return False
            q = dict(q)
            key = (service, q['drive'], q['account'])
            job = (*key, q['generation'], q['fid'])
            account = s.db.execute('SELECT * FROM remote_accounts WHERE service=? AND drive=? AND account=?', key).fetchone()
            if respect_rate_limit:
                previous_request = _parse_time(account['last_request_at']) if account else None
                if previous_request is not None and (datetime.now(timezone.utc) - previous_request).total_seconds() < MIN_REQUEST_INTERVAL:
                    return False
            requested_at = _stamp()
            s.db.execute("UPDATE remote_queue SET status='running',attempts=attempts+1,last_error='' WHERE service=? AND drive=? AND account=? AND generation=? AND fid=?", job)
            s.db.execute("UPDATE remote_accounts SET status='running',last_request_at=? WHERE service=? AND drive=? AND account=?", (requested_at, *key))
        issue = ''
        error_code = ''
        fingerprint = None
        result = None
        try:
            fingerprint = self.validate_account(client, q['drive'], q['account'])
            with self.lock, WebStore(self.path) as s, s.db:
                current = s.db.execute(
                    'SELECT * FROM remote_accounts WHERE service=? AND drive=? AND account=?', key).fetchone()
                if (not current or current['generation'] != q['generation']
                        or not current['linked'] or not current['enabled'] or not current['present']):
                    return True
                if current['account_fingerprint'] != fingerprint:
                    self._invalidate_identity(s, key, fingerprint)
                    return True
            result = client.read_directory(q['account'], q['drive'], q['fid'])
            # Adapters are an external boundary.  Validate the shape before
            # entering the persistence phase so malformed responses become a
            # failed queue item instead of raising while the row is claimed.
            if not isinstance(result, dict) or not isinstance(result.get('folders'), list):
                raise ValueError('目录响应格式不正确')
            for folder in result['folders']:
                if not isinstance(folder, dict) or not isinstance(folder.get('fid'), str) or not isinstance(folder.get('name'), str):
                    raise ValueError('目录响应格式不正确')
            if not result['complete']:
                issue = '目录可能不完整：百度原接口每个目录最多 200 项，可安装只读兼容入口后重试'
        except (CasError, ValueError, TypeError, KeyError) as error:
            result = None
            issue = SCAN_FAILURE_ISSUE
            error_code = _error_class(error)
        except Exception as error:
            # Do not leave a claimed queue row running when an adapter or
            # database wrapper raises an unexpected exception.  The caller
            # only receives a stable, credential-free message.
            result = None
            issue = SCAN_FAILURE_ISSUE
            error_code = _error_class(error)
        with self.lock, WebStore(self.path) as s, s.db:
            a = s.db.execute('SELECT * FROM remote_accounts WHERE service=? AND drive=? AND account=?', key).fetchone()
            if service != self.current():
                s.db.execute("UPDATE remote_queue SET status='pending',last_error='' WHERE service=? AND drive=? AND account=? AND generation=? AND fid=? AND status='running'", job)
                return True
            if not a or a['generation'] != q['generation'] or not a['linked'] or not a['enabled'] or not a['present']:
                s.db.execute("UPDATE remote_queue SET status='cancelled',last_error='扫描已取消或账号状态已变化' WHERE service=? AND drive=? AND account=? AND generation=? AND fid=? AND status='running'", job)
                return True
            if self.halt.is_set():
                s.db.execute("UPDATE remote_queue SET status='pending',last_error='' WHERE service=? AND drive=? AND account=? AND generation=? AND fid=? AND status='running'", job)
                s.db.execute("UPDATE remote_accounts SET status='queued' WHERE service=? AND drive=? AND account=? AND status='running'", key)
                return True
            if result is not None and a['account_fingerprint'] != fingerprint:
                self._invalidate_identity(s, key, fingerprint)
                return True
            if result is not None:
                directory_count = s.db.execute('SELECT count(*) FROM remote_queue WHERE service=? AND drive=? AND account=? AND generation=?', (*key, q['generation'])).fetchone()[0]
                for f in result['folders']:
                    depth = q['depth'] + 1
                    path = q['path'].rstrip('/') + '/' + f['name']
                    exists = s.db.execute('SELECT 1 FROM remote_queue WHERE service=? AND drive=? AND account=? AND generation=? AND fid=?', (*key, q['generation'], f['fid'])).fetchone()
                    if exists:
                        issue = issue or '检测到重复目录或循环，已停止重复遍历'
                        continue
                    if depth > 128 or directory_count >= 100000:
                        issue = issue or '达到目录深度或数量上限，部分目录未读取'
                        continue
                    s.db.execute('INSERT OR REPLACE INTO remote_folders VALUES (?,?,?,?,?,?,?,?)',
                                 (*key, f['fid'], f['name'], path, q['generation'], a['account_fingerprint']))
                    s.db.execute("INSERT INTO remote_queue (service,drive,account,generation,fid,path,depth,status,attempts,last_error) VALUES (?,?,?,?,?,?,?,'pending',0,'')",
                                 (*key, q['generation'], f['fid'], path, depth))
                    directory_count += 1
            completed = result is not None
            retry_at = None
            if not completed and error_code != 'auth_required':
                failures = int(a['consecutive_failures'] or 0) + 1
                delay = min(900, 30 * (2 ** min(failures - 1, 5)))
                delay *= 1 + random.uniform(-0.2, 0.2)
                retry_at = _stamp(datetime.now(timezone.utc) + timedelta(seconds=delay))
            else:
                failures = 0 if completed else int(a['consecutive_failures'] or 0) + 1
            latest_file_ms = result.get('latest_file_ms') if completed else None
            s.db.execute("UPDATE remote_queue SET status=?,last_error=?,next_retry_at=?,latest_file_ms=? WHERE service=? AND drive=? AND account=? AND generation=? AND fid=?",
                         ('done' if completed else 'failed', issue if not completed else '', retry_at, latest_file_ms, *job))
            if completed:
                s.db.execute("UPDATE remote_accounts SET scanned=scanned+1,accessible=1,last_success_at=?,consecutive_failures=0,backoff_until=NULL,last_error_code='',issue=CASE WHEN ?<>'' THEN ? ELSE issue END WHERE service=? AND drive=? AND account=?",
                             (_stamp(), issue, issue, *key))
            else:
                account_status = 'stopped' if error_code == 'auth_required' else 'partial'
                if error_code == 'auth_required':
                    s.db.execute("UPDATE remote_accounts SET scanned=scanned+1,accessible=0,consecutive_failures=?,backoff_until=?,last_error_code=?,status=?,issue=CASE WHEN ?<>'' THEN ? ELSE issue END WHERE service=? AND drive=? AND account=?",
                                 (failures, retry_at, error_code, account_status, issue, issue, *key))
                else:
                    s.db.execute("UPDATE remote_accounts SET scanned=scanned+1,consecutive_failures=?,backoff_until=?,last_error_code=?,status=?,issue=CASE WHEN ?<>'' THEN ? ELSE issue END WHERE service=? AND drive=? AND account=?",
                                 (failures, retry_at, error_code, account_status, issue, issue, *key))
            pending = s.db.execute("SELECT count(*) FROM remote_queue WHERE service=? AND drive=? AND account=? AND generation=? AND status='pending'", (*key, q['generation'])).fetchone()[0]
            if not pending:
                account_row = s.db.execute('SELECT issue FROM remote_accounts WHERE service=? AND drive=? AND account=?', key).fetchone()
                incomplete = account_row['issue']
                failed_row = s.db.execute("SELECT count(*) AS count, max(last_error) AS error FROM remote_queue WHERE service=? AND drive=? AND account=? AND generation=? AND status='failed'", (*key, q['generation'])).fetchone()
                if failed_row['count']:
                    incomplete = failed_row['error'] or incomplete or SCAN_FAILURE_ISSUE
                if incomplete == IDENTITY_CHANGED_ISSUE and not issue:
                    incomplete = ''
                    s.db.execute('UPDATE remote_accounts SET issue=? WHERE service=? AND drive=? AND account=?', ('', *key))
                if not incomplete:
                    s.db.execute('''DELETE FROM registration_initial_scans WHERE service=? AND drive=? AND account=?
                        AND account_fingerprint=(SELECT account_fingerprint FROM remote_accounts
                        WHERE service=? AND drive=? AND account=?)''', (*key, *key))
                    s.db.execute('DELETE FROM remote_folders WHERE service=? AND drive=? AND account=? AND generation<>?', (*key, q['generation']))
                    s.db.execute('DELETE FROM remote_links WHERE service=? AND drive=? AND account=? AND fid NOT IN (SELECT fid FROM remote_folders WHERE service=? AND drive=? AND account=?)', (*key, *key))
                s.db.execute('UPDATE remote_accounts SET status=?,last_sync=? WHERE service=? AND drive=? AND account=?', ('partial' if incomplete else 'complete', datetime.now(timezone.utc).isoformat(), *key))
        return True

    def _invalidate_identity(self, s, key, fingerprint):
        """Drop links and queue a scan when the live engine account changed."""
        s.db.execute('DELETE FROM remote_links WHERE service=? AND drive=? AND account=?', key)
        s.db.execute("UPDATE remote_accounts SET account_fingerprint=?,generation=generation+1,status='queued',scanned=0,issue=?,accessible=0,last_success_at=NULL,last_error_code='' WHERE service=? AND drive=? AND account=?",
                     (fingerprint, IDENTITY_CHANGED_ISSUE, *key))
        generation = s.db.execute(
            'SELECT generation FROM remote_accounts WHERE service=? AND drive=? AND account=?', key).fetchone()[0]
        s.db.execute('DELETE FROM remote_queue WHERE service=? AND drive=? AND account=?', key)
        account = s.db.execute(
            'SELECT sync_root_fid,sync_root_path FROM remote_accounts WHERE service=? AND drive=? AND account=?',
            key).fetchone()
        root_fid = account['sync_root_fid'] if account and account['sync_root_fid'] else '0'
        root_path = account['sync_root_path'] if account and account['sync_root_path'] else '/'
        s.db.execute("INSERT INTO remote_queue (service,drive,account,generation,fid,path,depth,status,attempts,last_error) VALUES (?,?,?,?,?,?,0,'pending',0,'')",
                     (*key, generation, root_fid, root_path))

    def start(self):
        if self.thread:
            return
        self.thread = threading.Thread(target=self._work, name='binding-library', daemon=True)
        self.thread.start()

    def _work(self):
        from .cas_client import CasClient
        while not self.halt.is_set():
            try:
                base, token = self.credentials()
                service = service_identity(base, token)
                if service and self.state(service)['active']:
                    client = CasClient(base, token)
                    self.process_next(service, client, respect_rate_limit=True)
            except Exception:
                # No remote response, token, Cookie or traceback is logged.
                self.halt.wait(2)
            self.halt.wait(0.2)

    def stop(self):
        self.halt.set()
        if self.thread:
            self.thread.join(timeout=1)
