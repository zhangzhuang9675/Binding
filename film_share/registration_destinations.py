"""Resolve the user's saved folders from current, work-scoped confirmations."""
import json
from collections import defaultdict
from contextlib import closing

from .remote_library import account_summary, _path_in_root
from .resources import Resources, _target_path
from .transfer_links import TransferLinks


def _folder_path(value):
    try:
        path = _target_path(value)
    except ValueError:
        return ''
    return path if path != '/' else ''


def _overlap(left, right):
    return left == right or left.startswith(right + '/') or right.startswith(left + '/')


def approve_folder_monitor(db, service, resource_id, drive, data, *, apply=False):
    """Resume reads only for the last verified directory of one missing task."""
    if (db.in_transaction or type(apply) is not bool or drive not in ('baidu', 'quark')
            or type(resource_id) is not int or resource_id < 1 or not isinstance(data, dict)
            or not all(isinstance(data.get(k), list) and all(isinstance(t, dict) for t in data[k])
                       for k in ('accounts', 'tasklist'))):
        raise ValueError('目录监测请求不正确')
    with db:
        db.execute('BEGIN IMMEDIATE')
        raw = db.execute('SELECT * FROM discovered_resources WHERE id=? AND deleted_at IS NULL',
                         (resource_id,)).fetchone()
        links = db.execute('SELECT * FROM transfer_task_links WHERE service=? AND resource_id=? AND drive=?',
                           (service, resource_id, drive)).fetchall()
        previous = db.execute('''SELECT target,resource_version FROM registration_owned_sync
            WHERE service=? AND resource_id=? AND drive=? AND observed_at IS NOT NULL''',
            (service, resource_id, drive)).fetchone()
        if not raw or len(links) != 1 or not previous or previous['resource_version'] != raw['updated_at']:
            raise ValueError('需要唯一的原任务关联和本次登记已核实的目录')
        stored = Resources._row(raw)
        link = links[0]
        old = json.loads(previous['target'] or '{}')
        if (not old.get('folder_id') or old.get('drive') != drive or old.get('path') != link['save_path']
                or old.get('account') != link['account'] or old.get('account_fingerprint') != link['account_fingerprint']
                or link['work_key'] != stored['work_key'] or drive in confirmed_destinations(db, service, stored, data)):
            raise ValueError('原目录身份不一致或任务仍然有效，请重新核对')
        db.execute('''INSERT OR REPLACE INTO registration_folder_monitors
            (service,resource_id,drive,resource_version,link_id,task_key,fingerprint,account_fingerprint,folder_id)
            VALUES (?,?,?,?,?,?,?,?,?)''', (service, resource_id, drive, stored['updated_at'], link['id'],
            link['task_key'], link['fingerprint'], link['account_fingerprint'], old['folder_id']))
        if confirmed_destinations(db, service, stored, data, monitoring=True).get(drive) != old:
            raise ValueError('当前任务、账号或仓库目录不能唯一核实，未恢复监测')
        if not apply:
            db.rollback()
            return
        db.execute('UPDATE registration_owned_sync SET next_check=0 WHERE service=? AND resource_id=? AND drive=?',
                   (service, resource_id, drive))
        db.execute('INSERT INTO activity(action,detail) VALUES (?,?)',
                   ('registration', f'登记 {resource_id} 已确认 {drive} 原目录监测，未重建转存任务'))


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
        return confirmed_destinations(db, service, stored, data, monitoring=True)


def confirmed_destinations(db, service, stored, data, *, retained_task=False, monitoring=False):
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

    # Only the inventory reader can use an explicitly approved folder after
    # a task disappears. Transfer authorization always requires a live task.
    if monitoring:
        for approval in db.execute('''SELECT * FROM registration_folder_monitors
                WHERE service=? AND resource_id=? AND resource_version=?''',
                (service, stored['id'], stored['updated_at'])):
            drive = approval['drive']
            if drive not in has_task or choices.get(drive):
                continue
            links = [l for l in work_links if l['drive'] == drive and l['resource_id'] == stored['id']]
            if len(links) != 1:
                continue
            link = links[0]
            key = drive, link['account']
            path = link['save_path']
            if (approval['link_id'] != link['id'] or key not in accounts
                    or any(approval[k] != link[k] for k in ('task_key', 'fingerprint', 'account_fingerprint'))
                    or link['account_fingerprint'] != accounts[key]['fingerprint']
                    or stored.get(drive + '_save_path') != path or sources[drive] != {link['share_url']}
                    or folder_ids[(*key, path)] != {approval['folder_id']}):
                continue
            if any(not isinstance(t, dict) or t.get('shareurl', t.get('share_url', t.get('source_url'))) == link['share_url']
                   for t in data['tasklist']):
                continue
            if not db.execute('''SELECT 1 FROM remote_folders f JOIN remote_accounts a USING(service,drive,account)
                    WHERE f.service=? AND f.drive=? AND f.account=? AND f.fid=? AND f.path=?
                      AND a.status='complete' AND a.generation=f.generation AND f.account_fingerprint=?''',
                    (service, *key, approval['folder_id'], path, link['account_fingerprint'])).fetchone():
                continue
            choices[drive].add((link['account'], path))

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
