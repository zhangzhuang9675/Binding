"""Resolve the user's saved folders from current, work-scoped confirmations."""
from collections import defaultdict
from contextlib import closing

from .remote_library import account_summary, _path_in_root
from .resources import _target_path
from .transfer_links import TransferLinks


def _folder_path(value):
    try:
        path = _target_path(value)
    except ValueError:
        return ''
    return path if path != '/' else ''


def _overlap(left, right):
    return left == right or left.startswith(right + '/') or right.startswith(left + '/')


def resolve_registration_destinations(app, service, resource, data):
    """Return at most one verified destination per drive from the supplied live account/task snapshot."""
    if not service or service != app.service_id() or not isinstance(data, dict):
        return {}
    if not isinstance(data.get('accounts'), list) or not isinstance(data.get('tasklist'), list):
        return {}
    if not all(isinstance(account, dict) for account in data['accounts']):
        return {}
    # Use the stored record, never a suggested task path projected for display.
    try:
        stored = app.resources.get(resource['id'])
    except ValueError:
        return {}
    if (not stored.get('work_key') or stored['work_key'] != resource.get('work_key')
            or stored['updated_at'] != resource.get('updated_at')):
        return {}
    with closing(app.resources.connect()) as db:
        return confirmed_destinations(db, service, stored, data)


def confirmed_destinations(db, service, stored, data, *, retained_task=False):
    """Resolve targets using one database snapshot and one full engine configuration."""
    work = stored['work_key']
    accounts = {(item['drive'], item['account']): item for item in account_summary(data) if item['enabled']}
    sources = {drive: TransferLinks._resource_urls(stored, drive) for drive in ('baidu', 'quark')}
    claims = defaultdict(list)
    choices = defaultdict(set)
    folder_ids = defaultdict(set)
    has_task = set()
    work_links = []
    # A stale confirmation cannot silently switch to an unrelated saved folder.
    for row in db.execute("""
        SELECT l.*,
               json_extract(r.payload,'$.work_key') AS registered_work
        FROM transfer_task_links l JOIN discovered_resources r ON r.id=l.resource_id
            WHERE l.service=? AND (r.deleted_at IS NULL OR r.id=?)
            """, (service, stored['id'] if retained_task else None)):
        account = accounts.get((row['drive'], row['account']))
        path = _folder_path(row['save_path'])
        if row['work_key'] == work and row['registered_work'] == work:
            work_links.append(row)
            if row['resource_id'] == stored['id']:
                has_task.add(row['drive'])
        elif account and row['account_fingerprint'] == account['fingerprint'] and path:
            claims[row['drive'], row['account']].append(path)
    for row in db.execute("""
        SELECT l.work_key,f.drive,f.account,f.fid,f.path,f.account_fingerprint,a.sync_root_path
        FROM remote_links l JOIN remote_folders f USING(service,drive,account,fid)
        JOIN remote_accounts a USING(service,drive,account)
        WHERE l.service=? AND a.present=1 AND a.enabled=1 AND a.linked=1
          AND a.account_fingerprint=f.account_fingerprint
        """, (service,)):
        key = row['drive'], row['account']
        account = accounts.get(key)
        path = _folder_path(row['path'])
        if not path or not account or row['account_fingerprint'] != account['fingerprint']:
            continue
        if row['work_key'] != work:
            claims[key].append(path)
        elif (_path_in_root(path, row['sync_root_path']) and _path_in_root(path, account['sync_root_path'])
              and row['fid'] and row['fid'] not in ('0', '/')):
            folder_ids[(*key, path)].add(row['fid'])
            if row['drive'] not in has_task:
                choices[row['drive']].add((row['account'], path))

    groups = {row['resource_id']: {'tasks': [], 'stale_count': 0} for row in work_links}
    groups.setdefault(stored['id'], {'tasks': [], 'stale_count': 0})
    verified = TransferLinks.project_confirmed_links(work_links, groups, data)
    # The association store matches legacy keys and returns today's exact task key.
    current = {item['task_key']: item['drive'] for item in verified[stored['id']]['tasks']}
    owned = {item['task_key'] for group in verified.values() for item in group['tasks']}
    account_drives = {account: drive for drive, account in accounts}
    writers = defaultdict(list)
    for task in data['tasklist']:
        if not isinstance(task, dict):
            continue
        account = task.get('account_name', task.get('account', ''))
        raw_path = task.get('savepath', task.get('save_path', task.get('path')))
        path = _folder_path(raw_path)
        if not isinstance(account, str) or not path:
            continue
        task_key = TransferLinks.task_key(task)
        source = task.get('shareurl', task.get('share_url', task.get('source_url')))
        if task_key not in owned:
            # Independent tasks can put unrelated files in a known target.
            if account in account_drives:
                writers[account_drives[account], account].append((path, source))
            elif account in ('', 'auto'):
                drive_hint = TransferLinks._infer_drive(source)
                for key in accounts:
                    if not drive_hint or key[0] == drive_hint:
                        claims[key].append(path)
            continue
        drive = current.get(task_key)
        if (drive, account) in accounts and isinstance(source, str) and source in sources[drive]:
            choices[drive].add((account, path))

    resolved = {}
    for drive, targets in choices.items():
        explicit = stored.get(drive + '_save_path') or stored.get(drive + '_path')
        if explicit:
            targets = {(account, path) for account, path in targets if path == _folder_path(explicit)}
        if len(targets) != 1:
            continue
        account, path = next(iter(targets))
        key = (drive, account)
        ids = folder_ids[(*key, path)]
        if len(ids) > 1 or any(_overlap(path, other) for other in claims[key]):
            continue
        if any(_overlap(path, other) and not (path == other and isinstance(url, str) and url in sources[drive])
               for other, url in writers[key]):
            continue
        resolved[drive] = {'drive': drive, 'account': account, 'account_fingerprint': accounts[key]['fingerprint'],
                          'path': path, 'folder_id': next(iter(ids), '')}
    return resolved
