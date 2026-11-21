"""Persist resource evidence, draft tasks and explicitly submit safe transfers."""
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from urllib.parse import urlsplit

from .catalog import work_from_fields
from .models import Drive, TransferRequest, Work
from .resource_progress import analyze
from .cas_client import CasError
from .matching import resolve
from .workflow import execute_resource_transfer, task_payload


FIELDS = {'id', 'title', 'year', 'season', 'source_page', 'description', 'corrections',
          'baidu_url', 'quark_url', 'baidu_folder', 'quark_folder', 'poster_url'}


def _url(value, host, *, share=False):
    if not isinstance(value, str) or len(value) > 4000 or any(c.isspace() or ord(c) < 32 for c in value):
        raise ValueError('资源链接格式不正确')
    if not value:
        return value
    parsed = urlsplit(value)
    if (parsed.scheme != 'https' or parsed.hostname not in host or parsed.username or parsed.password
            or parsed.port is not None or '\\' in value
            or (share and (not parsed.path.startswith('/s/') or not parsed.path[3:]))):
        raise ValueError('来源页面须为 swangpan.com，分享链接须为对应百度或夸克网盘的 HTTPS 地址')
    return value


class Resources:
    def __init__(self, path):
        self.path = path
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("""CREATE TABLE IF NOT EXISTS discovered_resources (
                id INTEGER PRIMARY KEY, identity TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL, payload TEXT NOT NULL, analysis TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                deleted_at TEXT
            )""")
            if 'deleted_at' not in {row['name'] for row in db.execute('PRAGMA table_info(discovered_resources)')}:
                db.execute('ALTER TABLE discovered_resources ADD COLUMN deleted_at TEXT')

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _row(row):
        return {**json.loads(row['payload']), 'id': row['id'], 'analysis': json.loads(row['analysis']),
                'created_at': row['created_at'], 'updated_at': row['updated_at']}

    def list(self, search='', page=1):
        if not isinstance(search, str) or len(search) > 200 or type(page) is not int or not 1 <= page <= 100000:
            raise ValueError('资源查询参数不正确')
        with closing(self.connect()) as db:
            count = db.execute('SELECT count(*) FROM discovered_resources WHERE deleted_at IS NULL AND instr(lower(title),lower(?))>0', (search,)).fetchone()[0]
            rows = db.execute('SELECT * FROM discovered_resources WHERE deleted_at IS NULL AND instr(lower(title),lower(?))>0 ORDER BY updated_at DESC,id DESC LIMIT 20 OFFSET ?', (search, (page-1)*20))
            return {'items': [self._row(row) for row in rows], 'total': count, 'page': page, 'page_size': 20}

    def all(self):
        """Return active records in the same order as the paged list."""
        with closing(self.connect()) as db:
            return [self._row(row) for row in db.execute(
                'SELECT * FROM discovered_resources WHERE deleted_at IS NULL ORDER BY updated_at DESC,id DESC')]

    def get(self, identifier):
        if type(identifier) is not int or identifier < 1:
            raise ValueError('资源记录标识不正确')
        with closing(self.connect()) as db:
            row = db.execute('SELECT * FROM discovered_resources WHERE id=? AND deleted_at IS NULL', (identifier,)).fetchone()
        if not row:
            raise ValueError('资源记录不存在，请刷新页面')
        return self._row(row)

    def delete(self, identifier):
        if type(identifier) is not int or identifier < 1:
            raise ValueError('资源记录标识不正确')
        # Retain the identity so stale plans cannot target a new row with a
        # recycled SQLite ID. Execution history remains in its separate tables.
        with closing(self.connect()) as db, db:
            if db.execute("""UPDATE discovered_resources
                    SET deleted_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'),
                        updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
                    WHERE id=? AND deleted_at IS NULL""", (identifier,)).rowcount != 1:
                raise ValueError('资源记录不存在，请刷新页面')
        return {'deleted': True, 'id': identifier}

    def candidates(self, work_key):
        """Exact identities only; source titles are never fuzzy matched for writes."""
        with closing(self.connect()) as db:
            return [item for row in db.execute('SELECT * FROM discovered_resources WHERE deleted_at IS NULL ORDER BY updated_at DESC,id DESC')
                    if (item := self._row(row))['work_key'] == work_key]

    @staticmethod
    def _valid_work_key(value):
        return isinstance(value, str) and re.fullmatch(r'work:[0-9a-f]{24}', value) is not None

    def save(self, payload, allowed_source_hosts=None, *, work_key=None, db=None):
        """Save resource evidence while keeping an explicitly selected work identity.

        ``work_key`` is an internal association supplied by the application when
        a catalog title has already been mapped to a work. It is deliberately
        separate from the user payload so an HTTP caller cannot choose arbitrary
        identities. When editing an existing row without an explicit key, a
        title-only edit with unchanged year/season keeps that row's key so its
        follow-up and notification records remain attached.

        A caller-supplied ``db`` participates in the caller's transaction and is
        never committed or closed here. The normal no-``db`` path retains the
        original connection and transaction behavior.
        """
        if not isinstance(payload, dict) or set(payload) - FIELDS:
            raise ValueError('资源记录字段不支持')
        if work_key is not None and not self._valid_work_key(work_key):
            raise ValueError('作品关联标识格式不正确')
        identifier = payload.get('id')
        if identifier is not None and (type(identifier) is not int or identifier < 1):
            raise ValueError('资源记录标识不正确')
        proposed = work_from_fields(payload.get('title'), payload.get('year'), payload.get('season'))
        if len(proposed.title) > 200:
            raise ValueError('作品名称不能超过 200 字')

        owns_db = db is None
        connection = self.connect() if owns_db else db
        try:
            existing_payload = None
            existing_identity = None
            if owns_db:
                connection.execute('BEGIN IMMEDIATE')
            if identifier is not None:
                row = connection.execute(
                    'SELECT identity,payload FROM discovered_resources WHERE id=? AND deleted_at IS NULL',
                    (identifier,)).fetchone()
                if row:
                    existing_identity, existing_payload = row[0], json.loads(row[1])
            stable_key = work_key
            if stable_key is None and existing_payload:
                # A display-title edit must not detach existing follow-up,
                # transfer, or notification rows. A year/season change is an
                # intentional new work identity and derives a new key below.
                if (existing_payload.get('year') == proposed.year
                        and existing_payload.get('season') == proposed.season
                        and self._valid_work_key(existing_payload.get('work_key'))):
                    stable_key = existing_payload['work_key']
            stable_key = stable_key or proposed.key
            work = Work(stable_key, proposed.title, proposed.year, proposed.season)

            return self._save_with_connection(connection, payload, allowed_source_hosts,
                                              identifier, work, existing_payload=existing_payload,
                                              existing_identity=existing_identity, commit=owns_db)
        finally:
            if owns_db:
                connection.close()

    def _save_with_connection(self, db, payload, allowed_source_hosts, identifier, work, *,
                              existing_payload, existing_identity, commit):
        analysis = analyze(payload.get('description'), payload.get('corrections'))
        poster = payload.get('poster_url', '')
        if not isinstance(poster, str) or len(poster) > 4000 or '\\' in poster or any(c.isspace() or ord(c) < 32 for c in poster):
            raise ValueError('海报地址必须是 HTTPS 地址')
        if poster:
            try:
                parsed_poster = urlsplit(poster)
                if parsed_poster.scheme != 'https' or not parsed_poster.hostname or parsed_poster.username or parsed_poster.password or parsed_poster.port not in (None, 443):
                    raise ValueError
            except ValueError:
                raise ValueError('海报地址必须是没有凭据的 HTTPS 地址') from None
        data = {'title': work.title, 'year': work.year, 'season': work.season, 'work_key': work.key,
                'description': analysis['evidence'], 'corrections': analysis['corrections'],
                'poster_url': poster,
                'source_page': self.source_url(payload.get('source_page', ''), allowed_source_hosts)}
        for drive, host in (('baidu', 'pan.baidu.com'), ('quark', 'pan.quark.cn')):
            data[drive+'_url'] = _url(payload.get(drive+'_url', ''), {host}, share=True)
            folder_key = drive + '_folder'
            folder = payload[folder_key] if folder_key in payload else (existing_payload or {}).get(folder_key, '')
            if not isinstance(folder, str) or len(folder) > 255 or folder in ('.', '..') or any(c in folder for c in '/\\\x00\r\n'):
                raise ValueError('原文件夹名称不正确，请填写来源的单层文件夹原名')
            data[drive+'_folder'] = folder
        if not (data['baidu_url'] or data['quark_url']):
            raise ValueError('至少需要一个百度或夸克分享链接')
        identity = hashlib.sha256(json.dumps([work.key, data['baidu_url'], data['quark_url']], ensure_ascii=False).encode()).hexdigest()
        if existing_payload and all(existing_payload.get(key) == data[key]
                                    for key in ('work_key', 'baidu_url', 'quark_url')):
            identity = existing_identity
        values = (identity, work.title, json.dumps(data, ensure_ascii=False), json.dumps(analysis, ensure_ascii=False))
        try:
            if identifier is not None:
                if db.execute("UPDATE discovered_resources SET identity=?,title=?,payload=?,analysis=?,updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=? AND deleted_at IS NULL", (*values, identifier)).rowcount != 1:
                    raise ValueError('资源记录不存在，请刷新页面')
            else:
                db.execute("""INSERT INTO discovered_resources(identity,title,payload,analysis) VALUES (?,?,?,?)
                    ON CONFLICT(identity) DO UPDATE SET title=excluded.title,payload=excluded.payload,analysis=excluded.analysis,
                    updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'),deleted_at=NULL""", values)
                identifier = db.execute('SELECT id FROM discovered_resources WHERE identity=?', (identity,)).fetchone()[0]
        except sqlite3.IntegrityError:
            raise ValueError('相同作品和来源已经存在，请编辑已有记录') from None
        if commit and db.in_transaction:
            db.commit()
        cursor = db.execute('SELECT * FROM discovered_resources WHERE id=? AND deleted_at IS NULL', (identifier,))
        row = cursor.fetchone()
        if not row:
            raise ValueError('资源记录不存在，请刷新页面')
        return self._row(dict(zip((column[0] for column in cursor.description), row)))

    @staticmethod
    def source_url(value, allowed_hosts=None):
        if not isinstance(value, str) or len(value) > 4000:
            raise ValueError('资源来源页面格式不正确')
        if not value:
            return ''
        parsed = urlsplit(value)
        hosts = {'swangpan.com', 'www.swangpan.com'} if allowed_hosts is None else allowed_hosts
        if parsed.scheme != 'https' or parsed.hostname not in hosts or parsed.username or parsed.password or any(c.isspace() or ord(c) < 32 for c in value):
            raise ValueError('资源来源页面必须是已配置来源的 HTTPS 地址')
        return value

    def plan(self, identifier, settings, accounts, linked_tasks=()):
        """Build a transfer preview, reusing explicitly linked tasks.

        ``linked_tasks`` is a display-safe projection supplied by the Binding
        association store.  It is intentionally optional so callers using the
        legacy API retain the original draft behavior.
        """
        resource = self.get(identifier)
        analysis = resource['analysis']
        result = {'resource_id': identifier, 'mode': analysis['recommendation'], 'reason': analysis['reason'],
                  'submitted': False, 'tasks': [], 'existing': [], 'blocked': [], 'completion_verified': False}
        if result['mode'] == 'review':
            result['blocked'].append({'drive': None, 'reason': '更新信息不足或冲突，请先修正资源记录'})
            return result
        linked = tuple(item for item in (linked_tasks or ()) if isinstance(item, dict))
        for drive in Drive:
            link = resource[drive.value+'_url']
            if not link:
                continue
            existing = [item for item in linked if item.get('drive') == drive.value]
            if existing:
                # The association store has already validated the current task
                # key. Keep only its redacted summary in the preview and never
                # create a duplicate draft for this drive.
                result['existing'].extend(existing)
                if any(item.get('needs_review') for item in existing):
                    result['blocked'].append({'drive': drive.value,
                                              'reason': '发现多个可能对应的转存任务，请先明确选择唯一任务'})
                continue
            account = settings.get(drive.value+'_account', '')
            folder = resource[drive.value+'_folder']
            active = [a for a in accounts if a['drive'] == drive.value and a['account'] == account and a['enabled'] and a['linked']]
            reason = ''
            if len(active) != 1:
                reason = '请在基础配置选择已启用且已关联的网盘账号'
            elif 'status' in active[0] and active[0]['status'] != 'complete':
                reason = '仓库尚未完成完整同步，请先同步网盘后再提交，避免重复保存已有作品'
            if reason:
                result['blocked'].append({'drive': drive.value, 'reason': reason})
                continue
            base_path = settings.get(drive.value+'_save_path', '/影视').rstrip('/') or '/'
            path = base_path if not folder else base_path + '/' + folder
            payload = task_payload(TransferRequest(resource['work_key'], drive, account, link, path))
            result['tasks'].append({'drive': drive.value, 'execution': 'scheduled' if result['mode'] == 'watch' else 'run_once', 'payload': payload})
        return result

    def submit(self, identifier, settings, accounts, store, client, *,
               folders=None, confirmed=None, service='', linked_tasks=(), run_store=None):
        """Submit eligible drives independently, keeping library matches explicit.

        Callers with a live index pass the current service's folder inventory and
        exact confirmed mappings. The local catalog is used by CLI callers.
        """
        resource = self.get(identifier)
        plan = self.plan(identifier, settings, accounts, linked_tasks=linked_tasks)
        plan['results'] = []
        work = Work(resource['work_key'], resource['title'], resource['year'], resource['season'])
        store.upsert_work(work)
        inventory = tuple(store.all_folders() if folders is None else folders)
        mappings = tuple(store.folders_for(work.key) if confirmed is None else confirmed)
        drafts = {item['drive']: item for item in plan['tasks']}
        for drive in Drive:
            if not resource[drive.value+'_url']:
                continue
            linked_for_drive = tuple(item for item in (linked_tasks or ())
                                     if isinstance(item, dict) and item.get('drive') == drive.value)
            draft = drafts.get(drive.value)
            account = settings.get(drive.value+'_account', '')
            item = {'drive': drive.value, 'account': account, 'status': 'blocked',
                    'execution': 'scheduled' if plan['mode'] == 'watch' else 'run_once',
                    'scheduled': False, 'completion_verified': False}
            if linked_for_drive:
                if any(item.get('needs_review') for item in linked_for_drive):
                    item['reason'] = '发现多个或已变化的转存任务，请先明确选择唯一任务'
                    item['status'] = 'review'
                else:
                    linked = linked_for_drive[0]
                    item.update(status='existing', account=linked.get('account') or account,
                                path=linked.get('save_path', linked.get('path', '')),
                                reason='已找到精确匹配的现有转存任务，已跳过重复提交')
                plan['results'].append(item)
                if item['status'] in ('blocked', 'review'):
                    plan['blocked'].append({'drive': drive.value, 'reason': item['reason']})
                continue
            if draft is None:
                item['reason'] = next((entry['reason'] for entry in plan['blocked']
                                      if entry['drive'] in (None, drive.value)), '资源无法提交，请核对配置')
                plan['results'].append(item)
                continue
            payload = draft['payload']
            item['path'] = payload['savepath']
            relevant = tuple(f for f in inventory if f.drive == drive and f.account == account)
            linked = tuple(f for f in mappings if f.drive == drive and f.account == account)
            if linked and plan['mode'] == 'watch':
                if len(linked) != 1:
                    item.update(status='review', reason='该作品对应多个已确认目录，请先明确唯一续更目录')
                else:
                    # Continue into the explicitly confirmed original directory;
                    # a partial library match must not disable ongoing tracking.
                    payload['savepath'] = linked[0].path
                    item['path'] = linked[0].path
                    request = TransferRequest(work.key, drive, account, payload['shareurl'], linked[0].path)
                    try:
                        item.update(execute_resource_transfer(store, client, request, 'watch', service=service,
                                                              run_store=run_store))
                    except (CasError, ValueError):
                        item.update(status='blocked', reason='无法核对原目录的续更任务，请重新连接并检查账号')
            elif linked:
                item.update(status='existing', reason='该作品已有已确认的仓库文件夹，已跳过重复转存',
                            folders=[{'folder_id': f.folder_id, 'path': f.path} for f in linked])
            elif resolve(work, relevant, ()).status == 'review' or any(f.path == payload['savepath'] for f in relevant):
                item.update(status='review', reason='仓库中存在可能对应的文件夹，请先确认作品映射，避免重复保存')
            else:
                request = TransferRequest(work.key, drive, account, payload['shareurl'], payload['savepath'])
                try:
                    item.update(execute_resource_transfer(store, client, request, plan['mode'], service=service,
                                                          run_store=run_store))
                except (CasError, ValueError):
                    item.update(status='blocked', reason='无法读取当前转存配置，请重新连接并核对账号')
            if item['status'] in ('blocked', 'review'):
                plan['blocked'].append({'drive': drive.value, 'reason': item['reason']})
            plan['results'].append(item)
        plan['submitted'] = any(item['status'] in ('submitted', 'running') for item in plan['results'])
        return plan
