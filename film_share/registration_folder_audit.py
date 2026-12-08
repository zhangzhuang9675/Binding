"""Reconcile generated default tasks with unique existing folders on their own account."""
import json
import re
from contextlib import closing

from .catalog_titles import auto_formal_title
from .followup import association_versions, task_key, task_path
from .incremental_journal import transfer_target
from .matching import normalize_title
from .registration_destinations import _overlap
from .remote_library import _path_in_root, account_summary
from .transfer_links import TransferLinks


def _candidates(db, service, row, drive, account, fingerprint):
    indexed = db.execute('''SELECT f.path,f.fid,f.name,CASE WHEN c.customized THEN c.title END,a.sync_root_path
        FROM remote_folders f JOIN remote_accounts a USING(service,drive,account)
        LEFT JOIN catalog_titles c ON c.service=f.service AND c.drive=f.drive AND c.account=f.account
          AND c.folder_id=f.fid AND c.path=f.path
        WHERE f.service=? AND f.drive=? AND f.account=? AND f.account_fingerprint=?
          AND a.account_fingerprint=f.account_fingerprint AND a.enabled=1 AND a.present=1 AND a.linked=1
          AND a.status='complete' AND a.generation=f.generation''', (service, drive, account, fingerprint))
    title = normalize_title(row['title'])
    found = [(path, fid) for path, fid, name, official, root in indexed
             if title and normalize_title(official or auto_formal_title(name) or name) == title and _path_in_root(path, root)]
    return found


def generated_default(db, row, drive, path):
    setting = db.execute('SELECT value FROM settings WHERE key=?', (drive + '_save_path',)).fetchone()
    base = json.loads(setting[0]) if setting else '/影视'
    folder = re.sub(r'[/\\\x00-\x1f]', '_', row['title'])
    return (not row.get(drive + '_folder') and path == base.rstrip('/') + '/' + folder
            and row.get(drive + '_save_path') in ('', None, path))


def _absent(client, account, drive, path):
    parent = '/' if drive == 'baidu' else '0'
    for name in path.strip('/').split('/'):
        listing = client.read_directory(account, drive, parent)
        if listing.get('complete') is not True:
            return False
        matches = [f for f in listing['folders'] if f['name'] == name]
        if not matches:
            return True
        if len(matches) != 1:
            return False
        parent = matches[0]['fid']
    return False


def _plan(db, service, row, drive, data):
    from .registration_run_guard import _uid

    old_links = db.execute('SELECT * FROM transfer_task_links WHERE service=? AND resource_id=? AND drive=?',
                           (service, row['id'], drive)).fetchall()
    if not old_links or len({(l['save_path'], l['account'], l['account_fingerprint']) for l in old_links}) != 1:
        return
    link = old_links[0]
    old, account, fingerprint = link['save_path'], link['account'], link['account_fingerprint']
    if (not generated_default(db, row, drive, old)
            or any(link['work_key'] != row['work_key'] for link in old_links)
            or TransferLinks._account_fingerprint(data, drive, account) != fingerprint):
        return
    candidates = _candidates(db, service, row, drive, account, fingerprint)
    if len(candidates) != 1:
        return
    candidate, = candidates
    if _overlap(old, candidate[0]):
        return
    path, fid = candidate
    work = row['work_key']
    if not any(a['account'] == account and a['drive'] == drive and a['enabled']
               and _path_in_root(path, a['sync_root_path']) for a in account_summary(data)):
        return
    if any(normalize_title(json.loads(raw)['title']) == normalize_title(row['title'])
           for (raw,) in db.execute("SELECT payload FROM discovered_resources WHERE deleted_at IS NULL AND id<>?", (row['id'],))):
        return
    claimed = db.execute('''SELECT l.work_key,f.path FROM remote_links l
        JOIN remote_folders f USING(service,drive,account,fid)
        WHERE l.service=? AND l.drive=? AND l.account=? AND f.account_fingerprint=?''',
        (service, drive, account, fingerprint))
    if any((key != work and _overlap(folder, path)) or (key == work and folder != path)
           for key, folder in claimed):
        return
    other = db.execute('''SELECT l.save_path FROM transfer_task_links l JOIN discovered_resources r ON r.id=l.resource_id
        WHERE l.service=? AND l.account=? AND l.resource_id<>? AND r.deleted_at IS NULL''', (service, account, row['id']))
    if any(_overlap(p, path) or _overlap(p, old) for (p,) in other):
        return
    if {l['share_url'] for l in old_links} != TransferLinks._resource_urls(row, drive):
        return
    changes = []
    moved = []
    for l in old_links:
        src = l['share_url']
        before = _uid(service, work, drive, fingerprint, src, old)
        after = _uid(service, work, drive, fingerprint, src, path)
        matches = [(i,t) for i,t in enumerate(data['tasklist']) if t.get('account_name') == account
                   and t.get('shareurl') == src and t.get('task_uid') in (before, after)]
        if len(matches) != 1:
            return
        i,t = matches[0]
        if (t.get('task_uid'), task_path(t)) not in ((before,old),(after,path)):
            return
        if l['task_key'] not in association_versions(dict(t, task_uid=before, savepath=old)):
            return
        moved.append(t['task_uid'] == after)
        changes.append((l['id'],i,dict(t, task_uid=after, savepath=path)))
    ours = {i for _,i,_ in changes}
    if len(set(moved)) != 1 or any(i not in ours and t.get('account_name') in (account,'auto','',None)
          and (p := task_path(t)) and (_overlap(p,path) or _overlap(p,old)) for i,t in enumerate(data['tasklist'])):
        return
    target = transfer_target(dict(service=service,drive=drive,account=account,path=old,
                                  account_fingerprint=fingerprint,resource=row))
    if db.execute('SELECT 1 FROM registration_file_transfers WHERE target=? LIMIT 1',(target,)).fetchone():
        return
    # An in-flight follow-up must finish reconciliation against its original target.
    for (raw,) in db.execute("SELECT payload FROM followups WHERE service=? AND account=? AND path=? AND work_key=?",
                             (service, account, old, work)):
        if json.loads(raw).get('pending'):
            return
    return old, account, path, fid, changes, moved[0]


def reconcile_folders(app, client, service, row, drive, data):
    with closing(app.resources.connect()) as db:
        plan = _plan(db, service, row, drive, data)
    if not plan:
        return False
    old, account, path, fid, changes, already_moved = plan
    if not _absent(client, account, drive, old):
        return False
    observed = client.followup_snapshot(account, path)
    if (observed.get('complete') is not True or observed.get('drive_type') != drive
            or observed.get('account_name') != account or observed.get('folder_id') != fid):
        return False
    if service != app.service_id():
        return False
    expected = list(data['tasklist'])
    for _, index, task in changes:
        expected[index] = task
    with app.remote.lock, app.followups.lock, closing(app.resources.connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        active = db.execute('SELECT updated_at,payload FROM discovered_resources WHERE id=? AND deleted_at IS NULL',
                            (row['id'],)).fetchone()
        if (not active or active[0] != row['updated_at']
                or _plan(db, service, row, drive, data) != plan):
            return False
        if not already_moved:
            client.relocate_registration_tasks(data, [i for _,i,_ in changes], path,
                                               [t['task_uid'] for _,_,t in changes])
        live = client.read_data()
        if live['accounts'] != data['accounts'] or live['tasklist'] != expected:
            return False
        for lid, _, t in changes:
            db.execute('UPDATE transfer_task_links SET task_key=?,fingerprint=?,save_path=? WHERE id=?',
                       (task_key(t), TransferLinks.fingerprint(drive,account,t['shareurl'],path), path,lid))
        db.execute('INSERT OR IGNORE INTO remote_links(service,work_key,drive,account,fid) VALUES(?,?,?,?,?)',
                   (service, row['work_key'], drive, account, fid))
        payload = json.loads(active[1])
        payload[drive + '_save_path'] = path
        db.execute("""UPDATE discovered_resources SET payload=?,updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
                      WHERE id=?""",(json.dumps(payload,ensure_ascii=False),row['id']))
        stopped = db.execute("""UPDATE followups SET status='stopped' WHERE service=? AND account=? AND path=?
                   AND work_key=? AND status NOT IN ('stopped','completed')""",(service,account,old,row['work_key']))
    if stopped.rowcount:
        from .registration_tasks import track_confirmed_tasks
        track_confirmed_tasks(app, app.resources.get(row['id']), client,
                              selected={task_key(t): drive for _, _, t in changes})
    return True
