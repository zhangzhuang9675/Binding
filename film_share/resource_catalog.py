"""Read registration choices from exact catalog names and saved source evidence."""
from collections import defaultdict
from contextlib import closing
import re
import unicodedata

from .cas_client import CasClient, CasError
from .catalog_titles import valid_title
from .store import Store


def _known_title(value):
    try:
        title = valid_title(value)
        return title if title == value else None
    except ValueError:
        return None


def _real_folder(folder):
    return (str(folder.drive) in ('baidu', 'quark')
            and all(isinstance(value, str) and 0 < len(value) <= limit
                    and not any(ord(character) < 32 or ord(character) == 127 for character in value)
                    for value, limit in ((folder.account, 200), (folder.folder_id, 4096), (folder.path, 8192)))
            and folder.path.startswith('/') and folder.path != '/'
            and not folder.path.endswith('/') and '//' not in folder.path
            and '\\' not in folder.path and not any(part in ('.', '..') for part in folder.path.split('/')))


def _snapshot(app):
    """Local index only. Explicit work bindings can follow a display-title edit."""
    with app.remote.lock:
        service = app.service_id()
        with Store(app.core_path) as core:
            folders = [folder for folder in app._all_folders(core, service) if _real_folder(folder)]
            imported = list(core.db.execute('''SELECT w.work_key,f.drive,f.account,f.folder_id,f.path
                FROM work_folders w JOIN folders f USING(drive,account,folder_id)'''))
        metadata = app.catalog_titles.metadata_many(service, folders)
        live = {app.catalog_titles.identity(folder) for folder in app.remote.folders(service)}
        with closing(app.resources.connect()) as db:
            remote = list(db.execute('SELECT work_key,drive,account,fid FROM remote_links WHERE service=?', (service,)))
            records = [app.resources._row(row) for row in db.execute(
                'SELECT * FROM discovered_resources WHERE deleted_at IS NULL ORDER BY updated_at DESC,id DESC')]
        records = app._resource_target_path_fallback(records)
        bindings = defaultdict(set)
        exact = {app.catalog_titles.identity(folder) for folder in folders}
        live_by_id = {identity[:3]: identity for identity in live if identity in exact}
        for work_key, drive, account, fid, path in imported:
            identity = drive, account, fid, path
            if identity in exact and identity not in live:
                bindings[identity].add(work_key)
        for work_key, drive, account, fid in remote:
            if (identity := live_by_id.get((drive, account, fid))) is not None:
                bindings[identity].add(work_key)
        bound_titles = defaultdict(set)
        for identity, keys in bindings.items():
            for key in keys:
                bound_titles[key].add(metadata[identity]['formal_title'])
        groups = {}
        for folder in folders:
            identity = app.catalog_titles.identity(folder)
            title = _known_title(metadata[identity]['formal_title'])
            if title:
                groups.setdefault(title, {'folders': [], 'records': []})['folders'].append(folder)
        for resource in records:
            destinations = {_known_title(resource['title'])}
            destinations.update(bound_titles.get(resource['work_key'], ()))
            for title in destinations:
                if title and _known_title(title):
                    groups.setdefault(title, {'folders': [], 'records': []})['records'].append(resource)
        for group in groups.values():
            group['folders'].sort(key=app.catalog_titles.identity)
        if service != app.service_id():
            raise ValueError('网盘连接配置已变化，请重新选择作品')
        return service, groups


def registration_titles(app):
    _, groups = _snapshot(app)
    items = [{'title': title, 'folder_count': len(group['folders']), 'record_count': len(group['records'])}
             for title, group in sorted(groups.items())]
    return {'items': items, 'total': len(items)}


class _AccountSnapshot:
    """One private engine configuration read for all selected drive accounts."""
    def __init__(self, client):
        self.client, self.loaded, self.data, self.error = client, False, None, None

    def read_data(self):
        if not self.loaded:
            self.loaded = True
            try:
                self.data = self.client.read_data()
            except CasError as error:
                self.error = error
        if self.error is not None:
            raise self.error
        return self.data


def _linked(app, service):
    return {(row['drive'], row['account']) for row in app.remote.state(service)['accounts']
            if row['enabled'] and row['linked']}


def _task_title(value):
    """Return a conservative title extracted from a transfer task name."""
    if not isinstance(value, str):
        return ''
    text = unicodedata.normalize('NFKC', value).strip()
    # Task names commonly start with the drive label, e.g. “夸克--作品名”.
    text = re.sub(r'^(?:百度(?:网盘)?|夸克(?:网盘)?|网盘)\s*[-_—:：|]+\s*', '', text, count=1,
                  flags=re.IGNORECASE)
    return re.sub(r'\s+', ' ', text).strip()


def _new_task_candidates(app, title):
    """Find exact, display-safe task candidates for a brand-new title."""
    links = getattr(app, 'transfer_links', None)
    if links is None:
        return []
    try:
        reader = getattr(links, 'task_reader', None)
        data = reader() if callable(reader) else app._read_transfer_data()
        tasks = links._tasks(data) if hasattr(links, '_tasks') else data.get('tasklist', [])
        accounts = links._accounts(data) if hasattr(links, '_accounts') else {}
        candidates = []
        for index, task in enumerate(tasks):
            if not isinstance(task, dict) or _task_title(task.get('taskname', '')) != title:
                continue
            item = links._task_summary(task, index, accounts)
            if item.get('drive') not in ('baidu', 'quark') or not item.get('source_url') or not item.get('save_path'):
                continue
            account = accounts.get(item.get('account'), {})
            if account.get('enabled', True) is not True:
                continue
            candidates.append(item)
        for drive in ('baidu', 'quark'):
            same_drive = [item for item in candidates if item['drive'] == drive]
            ambiguous = len(same_drive) > 1
            for item in same_drive:
                item['needs_review'] = ambiguous
        return candidates
    except (AttributeError, KeyError, TypeError, ValueError, CasError):
        return []


def registration_prefill(app, title):
    title = valid_title(title)
    service, groups = _snapshot(app)
    if title not in groups:
        candidates = _new_task_candidates(app, title)
        if not candidates:
            raise ValueError('这个正式片名已不存在，请重新选择作品')
        return {'title': title, 'records': [], 'folders': [], 'warnings': [],
                'work_key': None, 'source_candidates': candidates, 'associations': list(candidates)}
    selected = groups[title]['folders']
    linked = _linked(app, service)
    generation = app.catalog_shares.generation()
    client = None
    fingerprints, folders, warnings = {}, [], []
    for folder in selected:
        drive, account = str(folder.drive), folder.account
        label = '百度网盘' if drive == 'baidu' else '夸克网盘'
        item = {'drive': drive, 'account': account, 'folder_id': folder.folder_id,
                'name': folder.name, 'path': folder.path, 'share_url': ''}
        if not service or (drive, account) not in linked:
            warnings.append(f'{label}（{account}）未关联，未显示自有分享链接')
        else:
            if (drive, account) not in fingerprints:
                try:
                    if client is None:
                        client = _AccountSnapshot(CasClient(*app.credentials()))
                    fingerprints[drive, account] = app.remote.validate_account(client, drive, account)
                except (CasError, ValueError, KeyError, TypeError):
                    fingerprints[drive, account] = None
            fingerprint = fingerprints[drive, account]
            if fingerprint is None:
                warnings.append(f'{label}（{account}）当前无法核实账号，未显示自有分享链接')
            else:
                key = app.catalog_shares.key(service, drive, account, fingerprint, folder.folder_id, folder.path)
                saved = app.catalog_shares.get(key, drive, generation=generation)
                if saved:
                    item['share_url'] = saved['url']
                else:
                    warnings.append(f'{label}的“{folder.name}”尚未保存自有永久分享链接，可到作品仓库获取')
        folders.append(item)
    # Account checks may contact the private transfer service. Never return a
    # selection whose service, title, directory or saved-share generation changed.
    current_service, current = _snapshot(app)
    signature = lambda rows: [(app.catalog_titles.identity(folder), folder.name) for folder in rows]
    if (service != current_service or title not in current
            or signature(selected) != signature(current[title]['folders'])
            or {pair for pair in linked if pair in fingerprints} !=
               {pair for pair in _linked(app, service) if pair in fingerprints}
            or generation != app.catalog_shares.generation()):
        raise ValueError('仓库信息已变化，请重新选择作品')
    records = current[title]['records']
    work_keys = {item.get('work_key') for item in records if item.get('work_key')}
    work_key = next(iter(work_keys), None) if len(work_keys) == 1 else None
    if work_key is None:
        # Catalog-only selections may not have a resource row yet. The
        # application adapter can resolve an exact formal title to its stable
        # identity without guessing from similar names.
        resolver = getattr(app, '_catalog_work_key', None)
        if resolver:
            work_key = resolver(title)
    result = {'title': title, 'records': records, 'folders': folders,
              'warnings': list(dict.fromkeys(warnings)), 'work_key': work_key,
              'source_candidates': [], 'associations': []}
    links = getattr(app, 'transfer_links', None)
    if links is None or not work_key:
        return result
    resource = next((item for item in records if item.get('work_key') == work_key), None)
    if resource is None:
        resource = {'work_key': work_key, 'title': title}
    try:
        reader = getattr(links, 'task_reader', None)
        if callable(reader):
            tasks = reader()
        else:
            if hasattr(app, '_read_transfer_data'):
                tasks = app._read_transfer_data()
            else:
                tasks = app.followups.tasks().get('tasks', []) if getattr(app, 'followups', None) else []
        submissions = []
        with closing(app.resources.connect()) as db:
            columns = {row['name'] for row in db.execute('PRAGMA table_info(discovered_resources)')}
            if 'work_key' in columns:
                for row in db.execute('SELECT * FROM discovered_resources WHERE deleted_at IS NULL ORDER BY updated_at DESC,id DESC'):
                    item = app.resources._row(row)
                    if item.get('work_key') == work_key:
                        submissions.append(item)
        # Historical submissions live in the core Store rather than the web
        # resource table. Include their exact source/path identity when the
        # application has that store available.
        if getattr(app, 'core_path', None):
            with Store(app.core_path) as core:
                cursor = core.db.execute(
                    'SELECT service,drive,account,save_path,work_key,source_url FROM resource_submissions WHERE service=? AND work_key=?',
                    (service, work_key))
                names = [column[0] for column in cursor.description]
                submissions.extend(dict(zip(names, row)) for row in cursor)
        candidates = links.candidates(work_key, resource, tasks=tasks, folders=folders,
                                      submissions=submissions)
    except (AttributeError, KeyError, TypeError, ValueError, CasError):
        # Association data is an enhancement; stale or unavailable task data
        # must leave the original manual fields usable.
        candidates = []
    result['source_candidates'] = list(candidates or [])
    # Keep the full projection, including ambiguous candidates, so callers can
    # explain why an explicit choice is required instead of silently dropping
    # the evidence.
    result['associations'] = list(result['source_candidates'])
    return result
