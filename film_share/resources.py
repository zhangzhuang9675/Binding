"""Persist resource evidence, draft tasks and explicitly submit safe transfers."""
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from urllib.parse import urlsplit

from .catalog import work_from_fields
from .episodes import MAX_EPISODES, missing_pattern, pattern_start_episode
from .models import Drive, TransferRequest, Work
from .resource_progress import analyze
from .cas_client import CasError
from .matching import resolve
from .workflow import execute_resource_transfer, task_payload


FIELDS = {'id', 'title', 'year', 'season', 'source_page', 'description', 'corrections',
          'source_links', 'baidu_save_path', 'quark_save_path',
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


def _target_path(value):
    if not isinstance(value, str) or len(value) > 1000:
        raise ValueError('目标目录格式不正确')
    if not value:
        return ''
    if (not value.startswith('/') or '\\' in value or '\x00' in value
            or any(part in ('.', '..') for part in value.split('/'))
            or any(ord(char) < 32 for char in value)):
        raise ValueError('目标目录必须是绝对路径，不能包含上级跳转')
    return re.sub(r'/+', '/', value).rstrip('/') or '/'


def _episode_filter(value):
    if value in (None, ''):
        return []
    if not isinstance(value, str) or len(value) > 500:
        raise ValueError('需要转存的集数格式不正确')
    numbers = set()
    for part in re.split(r'[,，、\s]+', value.strip()):
        if not part:
            continue
        match = re.fullmatch(r'(\d+)\s*[-~至到]\s*(\d+)', part)
        if match:
            first, last = int(match.group(1)), int(match.group(2))
            if first < 1 or last < first or last > MAX_EPISODES:
                raise ValueError('需要转存的集数格式不正确')
            numbers.update(range(first, last + 1))
            continue
        if not re.fullmatch(r'\d+', part):
            raise ValueError('需要转存的集数格式不正确')
        number = int(part)
        if not 1 <= number <= MAX_EPISODES:
            raise ValueError('需要转存的集数格式不正确')
        numbers.add(number)
    return sorted(numbers)


def _episode_pattern(numbers, season):
    if not numbers:
        return '.*'
    number = '(?:' + '|'.join(f'0*{item}(?!\\d)' for item in numbers) + ')'
    if season:
        episode = (rf'(?<![A-Za-z0-9])S0*{int(season)}E{number}'
                   rf'|(?<![A-Za-z0-9])EP?{number}|第{number}集')
    else:
        episode = rf'(?<![A-Za-z0-9])EP?{number}|第{number}集'
    return (rf'(?i)^(?!.*(?:预告|花絮|特辑|彩蛋|trailer|teaser|sample|extras|bonus|specials|幕后))'
            rf'(?:.*(?:{episode}).*|{number})\.(?:mp4|mkv|avi|mov|ts|m4v|wmv|flv|webm|m2ts)$')


def _source_links(payload, existing=None):
    raw = payload.get('source_links') if isinstance(payload, dict) else None
    if raw is None:
        raw = []
        previous = (existing or {}).get('source_links') or []
        for drive in ('baidu', 'quark'):
            url = payload.get(f'{drive}_url', '')
            if url:
                # A legacy editor only knows the first URL for a drive.
                old_links = [item for item in previous if item.get('drive') == drive]
                if old_links and old_links[0].get('url') == url:
                    raw.extend(old_links)
                else:
                    raw.append({'drive': drive, 'url': url, 'episodes': payload.get(f'{drive}_episodes', '')})
        if not raw and isinstance(existing, dict):
            raw = existing.get('source_links') or []
            if not raw:
                for drive in ('baidu', 'quark'):
                    url = existing.get(f'{drive}_url', '')
                    if url:
                        raw.append({'drive': drive, 'url': url, 'episodes': existing.get(f'{drive}_episodes', '')})
    if not isinstance(raw, list) or len(raw) > 50:
        raise ValueError('转存来源格式不正确')
    result = {}
    for item in raw:
        if not isinstance(item, dict) or set(item) - {'drive', 'url', 'episodes', 'start_episode'}:
            raise ValueError('转存来源格式不正确')
        drive = item.get('drive')
        if drive not in ('baidu', 'quark'):
            raise ValueError('转存来源网盘类型不正确')
        host = {'pan.baidu.com'} if drive == 'baidu' else {'pan.quark.cn'}
        url = _url(item.get('url', ''), host, share=True)
        if not url:
            continue
        start = item.get('start_episode')
        if start is not None and (type(start) is not int or not 1 <= start <= MAX_EPISODES):
            raise ValueError(f'起始集数须为 1 至 {MAX_EPISODES} 的整数')
        numbers = _episode_filter(item.get('episodes', ''))
        if start is not None and numbers:
            raise ValueError('请选择起始集数或原有的指定集数')
        source = {'drive': drive, 'url': url, 'episodes': ','.join(map(str, numbers))}
        if start is not None:
            source['start_episode'] = start
        key = drive, url
        if key in result and result[key] != source:
            raise ValueError('同一来源链接填写了不同的集数筛选，请合并为一条来源')
        result[key] = source
    return list(result.values())


def ordered_drive_sources(resource, drive):
    """Keep form positions for display and rank sources separately on each drive."""
    sources = []
    ranks = {}
    for position, source in enumerate(resource.get('source_links') or (), start=1):
        if not isinstance(source, dict) or source.get('drive') != drive or not source.get('url'):
            continue
        priority = ranks.setdefault(source['url'], len(ranks) + 1)
        sources.append({**source, '_order': position, 'source_priority': priority})
    if not sources and resource.get(drive + '_url'):
        sources.append({'drive': drive, 'url': resource[drive + '_url'],
                        'episodes': resource.get(drive + '_episodes', ''), '_order': 1, 'source_priority': 1})
    return sources


def _source_selection(resource):
    # The ordered list controls execution; changing only the preferred source
    # still refers to the same registration and its existing confirmed tasks.
    return tuple((resource.get(drive + '_save_path') or '',
                  sorted((s['url'], s.get('episodes') or '', s.get('start_episode') or 0)
                         for s in ordered_drive_sources(resource, drive))) for drive in ('baidu', 'quark'))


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

    def delete(self, identifier, *, db=None):
        if type(identifier) is not int or identifier < 1:
            raise ValueError('资源记录标识不正确')
        # Retain the identity so stale plans cannot target a new row with a
        # recycled SQLite ID. Execution history remains in its separate tables.
        if db is None:
            with closing(self.connect()) as connection, connection:
                return self.delete(identifier, db=connection)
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
                # Filling missing metadata on this exact registration keeps its
                # task links. Changing a known year or season selects a new work.
                old_year, old_season = existing_payload.get('year'), existing_payload.get('season')
                same_metadata = (old_year, old_season) == (proposed.year, proposed.season)
                fills_metadata = (not same_metadata and existing_payload.get('title') == proposed.title
                                  and old_year in (None, proposed.year) and old_season in (None, proposed.season))
                if fills_metadata:
                    conflicting = connection.execute("""SELECT 1 FROM discovered_resources
                        WHERE deleted_at IS NULL AND json_extract(payload,'$.work_key')=?
                          AND (json_extract(payload,'$.year')<>? OR json_extract(payload,'$.season')<>?) LIMIT 1""",
                        (existing_payload.get('work_key'), proposed.year, proposed.season)).fetchone()
                    fills_metadata = not conflicting
                if ((same_metadata or fills_metadata)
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
        sources = _source_links(payload, existing_payload)
        data['source_links'] = sources
        for drive, host in (('baidu', 'pan.baidu.com'), ('quark', 'pan.quark.cn')):
            links = [item['url'] for item in sources if item['drive'] == drive]
            data[drive+'_url'] = links[0] if links else ''
            folder_key = drive + '_folder'
            folder = payload[folder_key] if folder_key in payload else (existing_payload or {}).get(folder_key, '')
            if not isinstance(folder, str) or len(folder) > 255 or folder in ('.', '..') or any(c in folder for c in '/\\\x00\r\n'):
                raise ValueError('原文件夹名称不正确，请填写来源的单层文件夹原名')
            data[drive+'_folder'] = folder
            target_key = drive + '_save_path'
            target = payload[target_key] if target_key in payload else (existing_payload or {}).get(target_key, '')
            data[target_key] = _target_path(target)
        if not (data['baidu_url'] or data['quark_url']):
            raise ValueError('至少需要一个百度或夸克分享链接')
        identity_fields = [work.key, data['baidu_url'], data['quark_url']]
        if 'source_links' in payload or 'baidu_save_path' in payload or 'quark_save_path' in payload:
            identity_fields.extend([data['source_links'], data['baidu_save_path'], data['quark_save_path']])
        identity = hashlib.sha256(json.dumps(identity_fields, ensure_ascii=False).encode()).hexdigest()
        same_identity = existing_payload and all(existing_payload.get(key) == data[key]
                                                  for key in ('work_key', 'baidu_url', 'quark_url'))
        if same_identity and ('source_links' in payload or 'baidu_save_path' in payload or 'quark_save_path' in payload):
            same_identity = all(existing_payload.get(key) == data[key]
                                for key in ('source_links', 'baidu_save_path', 'quark_save_path'))
        if same_identity:
            identity = existing_identity
        if any(len(ordered_drive_sources(data, drive)) > 1 for drive in ('baidu', 'quark')):
            selection = _source_selection(data)
            if existing_payload and existing_payload.get('work_key') == work.key and _source_selection(existing_payload) == selection:
                identity = existing_identity
            elif identifier is None:
                matches = [row[0] for row in db.execute("""SELECT identity,payload FROM discovered_resources
                    WHERE deleted_at IS NULL AND json_extract(payload,'$.work_key')=?""", (work.key,))
                           if _source_selection(json.loads(row[1])) == selection]
                if len(matches) > 1:
                    raise ValueError('这个作品有多条相同来源的登记，请选择要编辑的记录')
                if matches:
                    identity = matches[0]
        # Timestamp the admin's publication decision independently of edits to folders,
        # priority or descriptions. Legacy registrations retain their last known edit time.
        if identifier is None:
            prior = db.execute('SELECT payload,updated_at FROM discovered_resources WHERE identity=? AND deleted_at IS NULL',
                               (identity,)).fetchone()
        else:
            prior = db.execute('SELECT payload,updated_at FROM discovered_resources WHERE id=? AND deleted_at IS NULL',
                               (identifier,)).fetchone()
        prior_payload = json.loads(prior[0]) if prior else {}
        status = data['corrections'].get('series_status')
        if status is not None:
            if prior and (prior_payload.get('corrections') or {}).get('series_status') == status:
                data['series_status_updated_at'] = prior_payload.get('series_status_updated_at') or prior[1]
            else:
                data['series_status_updated_at'] = db.execute("SELECT strftime('%Y-%m-%dT%H:%M:%fZ','now')").fetchone()[0]
        values = (identity, work.title, json.dumps(data, ensure_ascii=False), json.dumps(analysis, ensure_ascii=False))
        try:
            if identifier is not None:
                if db.execute("UPDATE discovered_resources SET identity=?,title=?,payload=?,analysis=?,updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=? AND deleted_at IS NULL", (*values, identifier)).rowcount != 1:
                    raise ValueError('资源记录不存在，请刷新页面')
            else:
                previous = db.execute('SELECT id FROM discovered_resources WHERE identity=? AND deleted_at IS NOT NULL',
                                      (identity,)).fetchone()
                if previous and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='transfer_task_links'").fetchone():
                    # Retirement removed the confirmed engine tasks. A deliberate new
                    # registration must confirm today's tasks and target accounts.
                    db.execute('DELETE FROM transfer_task_links WHERE resource_id=?', (previous[0],))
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

    def plan(self, identifier, settings, accounts, linked_tasks=(), saved_episodes=None, confirmed=(), formal_title=None,
             *, registration=False):
        """Build a transfer preview, reusing explicitly linked tasks.

        ``linked_tasks`` is a display-safe projection supplied by the Binding
        association store.  It is intentionally optional so callers using the
        legacy API retain the original draft behavior.
        """
        resource = self.get(identifier)
        analysis = resource['analysis']
        result = {'resource_id': identifier, 'mode': analysis['recommendation'], 'reason': analysis['reason'],
                  'submitted': False, 'tasks': [], 'existing': [], 'blocked': [], 'skipped_sources': [],
                  'completion_verified': False}
        if result['mode'] == 'review' and not registration:
            result['blocked'].append({'drive': None, 'reason': '更新信息不足或冲突，请先修正资源记录'})
            return result
        linked = tuple(item for item in (linked_tasks or ()) if isinstance(item, dict))
        saved_episodes = saved_episodes or {}
        for drive in Drive:
            sources = ordered_drive_sources(resource, drive.value)
            if not sources:
                continue
            source_urls = {source.get('url') for source in sources}
            existing = [item for item in linked
                        if item.get('drive') == drive.value
                        and (item.get('source_url') in source_urls or not item.get('source_url')
                             or item.get('review_reason') == 'start_episode_mismatch')]
            for index, task in enumerate(existing):
                matching = [source for source in sources if not task.get('source_url') or source['url'] == task['source_url']]
                task_start = task.get('start_episode') or pattern_start_episode(task.get('pattern'))
                if any(source.get('start_episode') != task_start for source in matching):
                    existing[index] = {**task, 'needs_review': True, 'review_reason': 'start_episode_mismatch'}
            if existing:
                # The association store has already validated the current task
                # key. Keep its redacted summary and only draft sources that
                # are not already associated.
                result['existing'].extend(existing)
                if any(item.get('review_reason') == 'start_episode_mismatch' for item in existing):
                    result['blocked'].append({'drive': drive.value,
                                              'reason': '已有任务的起始集数与本次登记不同，请先核对转存任务'})
                    continue
                elif any(item.get('needs_review') for item in existing):
                    result['blocked'].append({'drive': drive.value,
                                              'reason': '发现多个可能对应的转存任务，请先明确选择唯一任务'})
                if any(not item.get('source_url') for item in existing):
                    # Older association projections only carried the exact
                    # destination path. Preserve their existing reuse rule.
                    sources = []
                else:
                    matched_urls = {item.get('source_url') for item in existing}
                    sources = [source for source in sources if source.get('url') not in matched_urls]
                if not sources:
                    continue
            account = settings.get(drive.value+'_account', '')
            folder = resource[drive.value+'_folder']
            active = [a for a in accounts if a['drive'] == drive.value and a['account'] == account and a['enabled'] and a['linked']]
            reason = ''
            if len(active) != 1:
                reason = '请在基础配置选择已启用且已关联的网盘账号'
            elif not registration and 'status' in active[0] and active[0]['status'] != 'complete':
                reason = '仓库尚未完成完整同步，请先同步网盘后再提交，避免重复保存已有作品'
            if reason:
                result['blocked'].append({'drive': drive.value, 'reason': reason})
                continue
            base_path = settings.get(drive.value+'_save_path', '/影视').rstrip('/') or '/'
            configured_path = resource.get(drive.value + '_save_path') or ''
            if registration and not folder and not configured_path:
                folder = re.sub(r'[/\\\x00-\x1f]', '_', formal_title or resource['title'])
                if folder in ('.', '..'):
                    folder = '_'
            path = configured_path or ('/'.join((base_path.rstrip('/'), folder)) if folder else base_path)
            if (registration and not configured_path) or (not registration and result['mode'] == 'watch'):
                linked_folders = [f for f in confirmed if f.drive == drive and f.account == account]
                if len(linked_folders) == 1:
                    path = linked_folders[0].path
                elif registration and len({f.path for f in linked_folders}) > 1:
                    result['blocked'].append({'drive': drive.value, 'reason': '作品有多个已确认目录，请在登记中选择目标目录'})
                    continue
            if registration and path == '/':
                result['blocked'].append({'drive': drive.value, 'reason': '请填写作品的独立保存目录'})
                continue
            saved = set(saved_episodes.get((drive.value, account, path), ()))
            for source in sources:
                requested = _episode_filter(source.get('episodes', ''))
                start = source.get('start_episode')
                numbers = [number for number in requested if number not in saved]
                source_order = source['_order']
                if requested and not numbers:
                    result['skipped_sources'].append({'drive': drive.value, 'source_order': source_order,
                                                      'source_priority': source['source_priority'],
                                                      'episodes': sorted(saved.intersection(requested))})
                    continue
                pattern = '.*'
                if requested:
                    pattern = _episode_pattern(numbers, resource.get('season'))
                elif start is not None or saved:
                    pattern = missing_pattern(saved, resource.get('season') or 1, start)
                request = TransferRequest(resource['work_key'], drive, account, source['url'], path, pattern,
                                          start_episode=start, formal_title=formal_title or resource['title'])
                payload = task_payload(request)
                result['tasks'].append({'drive': drive.value, 'source_index': source_order,
                                        'source_order': source_order, 'source_priority': source['source_priority'],
                                        'start_episode': start,
                                        'requested_episodes': numbers,
                                        'skipped_episodes': sorted(saved.intersection(requested)),
                                        'execution': 'scheduled' if result['mode'] == 'watch' else 'run_once',
                                        'payload': payload})
        return result

    def submit(self, identifier, settings, accounts, store, client, *,
               folders=None, confirmed=None, service='', linked_tasks=(), run_store=None,
               saved_episodes=None, formal_title=None):
        """Submit eligible drives independently, keeping library matches explicit.

        Callers with a live index pass the current service's folder inventory and
        exact confirmed mappings. The local catalog is used by CLI callers.
        """
        resource = self.get(identifier)
        work = Work(resource['work_key'], resource['title'], resource['year'], resource['season'])
        store.upsert_work(work)
        inventory = tuple(store.all_folders() if folders is None else folders)
        mappings = tuple(store.folders_for(work.key) if confirmed is None else confirmed)
        plan = self.plan(identifier, settings, accounts, linked_tasks=linked_tasks,
                         saved_episodes=saved_episodes, confirmed=mappings, formal_title=formal_title)
        plan['results'] = []
        drafts = {}
        for draft in plan['tasks']:
            drafts.setdefault(draft['drive'], []).append(draft)
        for drive in Drive:
            if not ordered_drive_sources(resource, drive.value):
                continue
            linked_for_drive = [item for item in plan['existing'] if item.get('drive') == drive.value]
            drive_drafts = drafts.get(drive.value, [])
            account = settings.get(drive.value+'_account', '')
            item = {'drive': drive.value, 'account': account, 'status': 'blocked',
                    'execution': 'scheduled' if plan['mode'] == 'watch' else 'run_once',
                    'scheduled': False, 'completion_verified': False}
            if linked_for_drive and any(item.get('needs_review') for item in linked_for_drive):
                item['reason'] = next(entry['reason'] for entry in plan['blocked'] if entry['drive'] == drive.value)
                item['status'] = 'review'
                plan['results'].append(item)
                continue
            if not drive_drafts:
                if linked_for_drive:
                    linked = linked_for_drive[0]
                    item.update(status='existing', account=linked.get('account') or account,
                                path=linked.get('save_path', linked.get('path', '')),
                                reason='已找到精确匹配的现有转存任务，已跳过重复提交')
                elif any(entry.get('drive') == drive.value for entry in plan.get('skipped_sources', [])):
                    item.update(status='existing', path=(resource.get(drive.value + '_save_path') or ''),
                                reason='所选集数已在目标目录中存在，无需重复转存')
                else:
                    item['reason'] = next((entry['reason'] for entry in plan['blocked']
                                          if entry['drive'] in (None, drive.value)), '资源无法提交，请核对配置')
                plan['results'].append(item)
                continue
            payload = drive_drafts[0]['payload']
            item['path'] = payload['savepath']
            relevant = tuple(f for f in inventory if f.drive == drive and f.account == account)
            linked = tuple(f for f in mappings if f.drive == drive and f.account == account)
            if linked and plan['mode'] == 'watch':
                if len(linked) != 1:
                    item.update(status='review', reason='该作品对应多个已确认目录，请先明确唯一续更目录')
                else:
                    # Continue into the explicitly confirmed original directory;
                    # a partial library match must not disable ongoing tracking.
                    request = TransferRequest(work.key, drive, account, payload['shareurl'], payload['savepath'],
                                              payload['pattern'], start_episode=drive_drafts[0]['start_episode'],
                                              formal_title=payload['taskname'])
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
                source_results = []
                previous_source = ''
                for source_index, draft in enumerate(drive_drafts):
                    payload = draft['payload']
                    request = TransferRequest(work.key, drive, account, payload['shareurl'], payload['savepath'],
                                              payload['pattern'], start_episode=draft['start_episode'],
                                              formal_title=payload['taskname'])
                    if previous_source:
                        store.prepare_source_fallback(request, service, previous_source)
                    try:
                        outcome = execute_resource_transfer(store, client, request, plan['mode'], service=service,
                                                            run_store=run_store)
                    except (CasError, ValueError):
                        outcome = {'status': 'blocked', 'reason': '无法读取当前转存配置，请重新连接并核对账号',
                                   'scheduled': False, 'completion_verified': False}
                    source_order = draft.get('source_order', source_index + 1)
                    source_results.append({**outcome, 'source_index': source_order,
                                           'requested_episodes': draft.get('requested_episodes', [])})
                    item.update(outcome, path=payload['savepath'], source_index=source_order,
                                source_url=payload['shareurl'])
                    if outcome.get('status') in ('submitted', 'running', 'existing'):
                        break
                    if outcome.get('status') in ('unknown', 'reserved', 'review', 'blocked'):
                        break
                    previous_source = payload['shareurl']
                item['source_results'] = source_results
                if len(source_results) > 1 and item.get('status') in ('submitted', 'running'):
                    item['reason'] = f'第 {source_results[-1]["source_index"]} 个来源已接续提交，前面的来源未成功'
            if item['status'] in ('blocked', 'review'):
                plan['blocked'].append({'drive': drive.value, 'reason': item['reason']})
            plan['results'].append(item)
        plan['submitted'] = any(item['status'] in ('submitted', 'running') for item in plan['results'])
        return plan
