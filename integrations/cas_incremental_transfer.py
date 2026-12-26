"""Execute a registered task from two complete listings, submitting only verified leaf IDs."""
import math
import re
from collections import defaultdict
from time import monotonic, sleep

from treelib import Tree

from film_share.incremental_journal import incremental_run
from film_share.incremental_selection import owned_instalments, select_missing_files
from .cas_followup_bridge import _Listing, _share_parts, destination_snapshot
from .cas_registration_source import SCAN_SECONDS, _baidu, _quark


PREFLIGHT_ATTEMPTS = 3
PREFLIGHT_BACKOFF = (0.1, 0.25)


class PreflightUnavailable(ValueError):
    """A read-only source or destination check needs a later retry."""

    def __init__(self, phase, message):
        self.phase = phase
        self.retryable = True
        super().__init__(message)


def _retryable_preflight(error):
    if isinstance(error, (TimeoutError, OSError)):
        return True
    message = str(error or '')
    return any(marker in message for marker in (
        '来源目录未能完整核对', '来源目录未读完整',
        '目标目录未能完整核对', '目标目录未读完整', '目标目录未核实',
        '响应不完整', '暂不可用', '请求超时', '读取失败',
    ))


def _preflight(phase, operation):
    last = None
    for attempt in range(PREFLIGHT_ATTEMPTS):
        try:
            return operation()
        except Exception as error:
            if not _retryable_preflight(error):
                raise
            last = error
            if attempt < PREFLIGHT_ATTEMPTS - 1:
                sleep(PREFLIGHT_BACKOFF[min(attempt, len(PREFLIGHT_BACKOFF) - 1)])
    # Keep the stable marker used by the engine run classifier.  The detail is
    # intentionally generic so a provider response, URL or credential never
    # leaks into the operator-facing retry state.
    raise PreflightUnavailable(phase, f'{phase}未能完整核对，暂时无法核实，请稍后重试') from last


def _members(adapter, drive, folder_id):
    listing = _Listing(adapter, drive, deadline=monotonic() + SCAN_SECONDS)
    entries = listing.directory(folder_id)
    if not listing.complete:
        raise ValueError('目标目录未读完整')
    return {entry['name']: (entry, folder) for entry, folder in entries}


def _folder(adapter, drive, folder_id, base, components, *, create=None):
    """Walk exact directory entries. A missing entry is meaningful only in a complete parent."""
    for component in components:
        if not component or component in ('.', '..') or any(c in component for c in '/\\\0'):
            raise ValueError('目标子目录不正确')
        base = base.rstrip('/') + '/' + component
        entries = _members(adapter, drive, folder_id)
        if component not in entries:
            if create is None:
                return None
            create()
            if adapter.mkdir(base).get('code') != 0:
                raise ValueError('无法建立目标子目录')
            entries = _members(adapter, drive, folder_id)
        entry, directory = entries.get(component, ({}, False))
        if not directory or not entry.get('fid'):
            raise ValueError('目标目录未能核实')
        folder_id = entry['fid']
    return folder_id


def _owned(adapter, scope):
    drive, root = scope['drive'], scope['path']
    try:
        snapshot = destination_snapshot(adapter, drive, root)
        if snapshot['complete']:
            if scope.get('folder_id') and scope['folder_id'] != snapshot['folder_id']:
                raise ValueError('目标目录身份已变化')
            return snapshot
    except (ValueError, OSError):
        pass
    top = '/' if drive == 'baidu' else '0'
    if not scope.get('folder_id') and _folder(adapter, drive, top, '/', root.strip('/').split('/')) is None:
        return {'complete': True, 'files': [], 'folder_id': None}
    raise ValueError('目标目录未能完整核对')


def read_transfer_source(adapter, drive, url):
    parts, issue = _share_parts(url)
    if issue or parts[0] != drive:
        raise ValueError('登记来源与网盘不匹配')
    _, share_id, passcode, fragment = parts
    handles = {}
    read = _baidu if drive == 'baidu' else _quark
    snapshot = read(adapter, share_id, passcode, fragment, monotonic() + SCAN_SECONDS, transfer=handles)
    if snapshot['state'] not in ('available', 'empty') or not snapshot['complete']:
        raise ValueError('来源目录未能完整核对')
    fids = [row['save_fid'] for row in snapshot['files'] if row.get('save_fid')]
    if len(fids) != len(set(fids)):
        raise ValueError('来源文件标识不唯一')
    return snapshot, share_id, handles['stoken']


def _relative_directory(row, wrapper):
    directories = row['path'].split('/')[:-1]
    # A single enclosing share folder is normally unwrapped by the engine.
    # Keep a season, episode or issue directory when it is the file's identity.
    if directories and directories[0] == wrapper and not re.search(
            r'第.+?[季集期]|(?:^|[ ._-])(?:S|Season[ ._-]*)\d+', wrapper, re.I):
        directories = directories[1:]
    return directories


def _eligible(task, scope, source, rename):
    pattern, replacement = rename.magic_regex_conv(task.get('pattern', ''), task.get('replace', ''))
    if scope.get('managed_pattern'):
        pattern = ''
    include = re.compile(pattern)
    folder_filter = task.get('update_subdir')
    directory = re.compile(folder_filter) if folder_filter and not scope.get('managed_pattern') else None
    if replacement and re.search(r'\{I+\}', replacement):
        raise ValueError('自定义连续编号重命名无法安全核对集期')
    anchor_id = str(task.get('startfid') or '').strip()
    anchor = None
    if anchor_id:
        rows = [row for row in source['files'] if row.get('save_fid') == anchor_id]
        if len(rows) != 1 or not _timestamp(rows[0].get('source_mtime')):
            raise ValueError('起始文件无法核对')
        anchor = rows[0]['source_mtime']
    def accept(row):
        if anchor is not None and (not _timestamp(row.get('source_mtime')) or row['source_mtime'] <= anchor):
            return False
        if directory and any(not directory.search(name) for name in _relative_directory(row, source.get('wrapper'))):
            return False
        return bool(row.get('save_fid') and row.get('save_token') and include.search(row['name']))
    return accept, pattern, replacement


def _timestamp(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _plan(task, scope, source, owned, rename):
    accept, pattern, replacement = _eligible(task, scope, source, rename)
    selected = select_missing_files(scope['resource'], source, owned, scope['path'],
                                    start_episode=scope.get('start_episode'), episodes=scope.get('episodes') or None,
                                    total=scope.get('total'), source_filter=accept,
                                    trusted_registration_source=True)
    groups = defaultdict(list)
    for row in selected:
        parent = tuple(_relative_directory(row, source.get('wrapper')))
        original_parent = tuple(row['path'].split('/')[:-1])
        target_name = rename.sub(pattern, replacement, row['name']) if replacement and not parent else row['name']
        if not isinstance(target_name, str) or not target_name or target_name in ('.', '..') or any(
                c in target_name for c in '/\\\0'):
            continue
        if target_name != row['name'] or parent != original_parent:
            # Unwrapping a share or applying a rename must preserve the identity
            # needed to recognize this instalment on the next inventory scan.
            for placement in dict.fromkeys((parent, original_parent)):
                output = {'name': target_name, 'size': row['size'],
                          'path': '/'.join((scope['path'], *placement, target_name))}
                observed = owned_instalments(scope['resource'], {'complete': True, 'files': [output]}, scope['path'])
                if observed and row['instalment'] in observed:
                    parent = placement
                    break
            else:
                continue
        groups[parent].append({**row, 'target_name': target_name})
    return groups


def _acknowledged_ids(adapter, task_id, deadline):
    # Only status requests may repeat. A timeout keeps the submitted instalments pending.
    while monotonic() < deadline:
        result = adapter._send_request('GET', adapter.BASE_URL + '/1/clouddrive/task', params={
            'pr': 'ucpro', 'fr': 'pc', 'task_id': task_id}, timeout=10).json()
        data = result.get('data', {})
        if result.get('code') != 0 or result.get('status', 200) != 200 or data.get('status') not in (0, 1, 2):
            break
        if data.get('status') == 2:
            return data.get('save_as', {}).get('save_as_top_fids', [])
        sleep(.5)
    return []


def _submit(adapter, scope, rows, directory_id, share_id, token):
    fids = [row['save_fid'] for row in rows]
    tokens = [row['save_token'] for row in rows]
    extra = {'file_names': [row['name'] for row in rows]} if scope['drive'] == 'baidu' else {}
    result = adapter.save_file(fids, tokens, directory_id, share_id, token, **extra)
    if scope['drive'] == 'baidu' and isinstance(result, dict) and result.get('_not_submitted') is True:
        raise _NotSubmitted('百度网盘在提交前未能确认来源')
    if not isinstance(result, dict) or result.get('code') != 0:
        raise ValueError('网盘未确认转存结果')
    data = result.get('data') or {}
    ids = data.get('save_as_top_fids') if data.get('_sync') else (
        _acknowledged_ids(adapter, data['task_id'], monotonic() + 25) if data.get('task_id') else [])
    if not isinstance(ids, list) or len(ids) != len(rows) or not all(ids) or len(set(ids)) != len(ids):
        raise ValueError('网盘尚未确认全部文件，等待核对')
    return ids


class _NotSubmitted(ValueError):
    """The local adapter stopped before issuing any transfer request."""


def _all_requested_saved(scope, inventory):
    numbers = scope.get('episodes')
    if not numbers:
        total = scope.get('total')
        if not total:
            return False
        numbers = range(scope.get('start_episode') or 1, total + 1)
    # A single part cannot rule out a new part on a backup source.
    parts_by_number = defaultdict(set)
    for _, _, number, parts in inventory:
        parts_by_number[number].update(parts or ['*'])
    return all('*' in parts_by_number[n] or parts_by_number[n] == {'上', '中', '下'} for n in numbers)


def execute_registered(adapter, task, scope, rename, recheck):
    drive, root, resource = scope['drive'], scope['path'], scope['resource']
    if drive not in ('baidu', 'quark') or not root.startswith('/') or root == '/':
        raise ValueError('无法核实独立的保存目录')
    def check():
        if recheck() != scope:
            raise ValueError('作品、账号或保存目录已变化')
    def reconcile(journal, snapshot):
        full = []
        inventory = owned_instalments(resource, snapshot, root, full_editions=full)
        journal.reconcile(inventory, full_editions=full)
        return inventory
    tree = Tree()
    tree.create_node(root, 'destination', data={'is_dir': True})
    with incremental_run(scope) as journal:
        check()
        owned = _preflight('目标目录', lambda: _owned(adapter, scope))
        if scope.get('alternate_folder') and owned['folder_id'] is None:
            raise ValueError('仓库已有同片名目录，等待登记后台核对后再转存')
        inventory = reconcile(journal, owned)
        if _all_requested_saved(scope, inventory):
            print('本盘已存齐该来源范围内的集期，跳过来源。')
            return False
        source, share_id, token = _preflight(
            '来源目录', lambda: read_transfer_source(adapter, drive, task['shareurl']))
        groups = _plan(task, scope, source, owned, rename)
        needed = sum(map(len, groups.values()))
        groups = {parent: possible for parent, rows in groups.items() if (possible := journal.eligible(rows))}
        if sum(map(len, groups.values())) != needed:
            print('部分集期已有提交或完成记录，本轮跳过重复转存。')
        if not needed:
            print('来源与本盘目录已核对，没有需要补存的明确集期。')
        if groups and owned['folder_id'] is None:
            _folder(adapter, drive, '/' if drive == 'baidu' else '0', '/', root.strip('/').split('/'), create=check)
            owned = _preflight('目标目录', lambda: _owned(adapter, scope))
            if owned['folder_id'] is None:
                raise ValueError('新建目标目录未能核实')
            reconcile(journal, owned)
            groups = _plan(task, scope, source, owned, rename)
        for parent, files in groups.items():
            files = journal.eligible(files)
            if not files:
                continue
            if len({n for row in files for n in (row['name'], row['target_name'])}) != sum(
                    len({row['name'], row['target_name']}) for row in files):
                raise ValueError('目标文件名发生冲突')
            directory = root + ''.join('/' + p for p in parent)
            folder_id = _folder(adapter, drive, owned['folder_id'], root, parent, create=check)
            def submit_batch(batch):
                """Submit a batch, splitting only when the provider confirms no write occurred."""
                try:
                    return list(zip(batch, _submit(adapter, scope, batch, folder_id, share_id, token)))
                except _NotSubmitted:
                    journal.reject(batch)
                    if len(batch) <= 1:
                        raise
                    midpoint = max(1, len(batch) // 2)
                    pairs = []
                    for part in (batch[:midpoint], batch[midpoint:]):
                        reserved = journal.reserve(part)
                        if reserved:
                            pairs.extend(submit_batch(reserved))
                    return pairs

            for offset in range(0, len(files), 100):
                present = _members(adapter, drive, folder_id)
                current = _owned(adapter, scope)
                if not current['folder_id'] or current['folder_id'] != owned['folder_id']:
                    raise ValueError('目标目录身份已变化')
                if _folder(adapter, drive, current['folder_id'], root, parent) != folder_id:
                    raise ValueError('目标子目录身份已变化')
                still_missing = {f['save_fid'] for f in _plan(task, scope, source, current, rename).get(parent, ())}
                candidates = [f for f in files[offset:offset + 100] if f['save_fid'] in still_missing and f['name'] not in present
                              and f['target_name'] not in present]
                check()
                batch = journal.reserve(candidates)
                if not batch:
                    continue
                try:
                    submitted = submit_batch(batch)
                except _NotSubmitted:
                    print('网盘未发送本批转存请求，后续运行会继续补缺。')
                    raise
                except Exception:
                    print('本批集期已登记为待核对。网盘尚未确认结果，后续运行会核查目标目录。')
                    raise
                for row, saved_id in submitted:
                    name = row['name']
                    if row['target_name'] != name:
                        check()
                        present = _members(adapter, drive, folder_id)
                        item, is_dir = present.get(name, ({}, True))
                        if is_dir or item.get('size') != row['size'] or row['target_name'] in present:
                            raise ValueError('转存后的文件无法安全重命名')
                        if drive == 'quark' and str(item['fid']) != str(saved_id):
                            raise ValueError('网盘返回的文件标识已变化')
                        if adapter.rename(item['fid'], row['target_name']).get('code') != 0:
                            raise ValueError('网盘未确认重命名')
                        name = row['target_name']
                    tree.create_node(name, row['save_fid'], parent='destination', data={
                        'file_name': row['name'], 'file_name_re': name, 'fid': str(saved_id),
                        'path': directory + '/' + name, 'is_dir': False, 'obj_category': 'video'})
    return tree if tree.size(1) else False
