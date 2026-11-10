"""Read registration choices from exact catalog names and saved source evidence."""
from collections import defaultdict
from contextlib import closing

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


def registration_prefill(app, title):
    title = valid_title(title)
    service, groups = _snapshot(app)
    if title not in groups:
        raise ValueError('这个正式片名已不存在，请重新选择作品')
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
    return {'title': title, 'records': current[title]['records'], 'folders': folders,
            'warnings': list(dict.fromkeys(warnings))}
